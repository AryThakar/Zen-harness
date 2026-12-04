# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The task protocol: how main and the background worker stay connected (A2A's task model, inside the app).

The record (store: tasks) is the shared ground - id, title, brief, level, status, step, last step, the files it
holds, its question, its result. Its status moves only along these lines (a finite state machine):

    submitted -> working <-> input-required -> completed | failed | canceled

    main   start_task -> the record, the worker started (returns at once)
           message_task -> the worker's inbox (read before its next step) - or, when it waits, the answer
           cancel_task -> canceled at its next step
    worker each step -> step and last step on the record (the page's card updates live)
           ask_main -> input-required, and an event to main;  finish -> completed, and an event to main
    record events only when main must act: input-required, completed, failed - into main's inbox, where an event
           while main is idle starts a turn of its own (main tells the user)

main sees the record without asking: a status line on the user's newest message (status_line). Files the task
holds are read-only to main until it ends (locked). One task runs at a time across the app: the worker has one
slot (slot 1) of the model server.
"""

from __future__ import annotations

import queue
import threading
import time

from harness.model import Cancelled, Level, ModelError
from harness.tools import registry
from harness.tools.core import ToolResult, failed, ok

from . import prompts
from .worker import MAX_STEPS, Worker, finish_summary

ACTIVE = ("submitted", "working", "input-required")
MOVES = {"submitted": {"working", "failed", "canceled"},
         "working": {"input-required", "completed", "failed", "canceled"},
         "input-required": {"working", "canceled", "failed"},
         "completed": set(), "failed": set(), "canceled": set()}


class TaskError(RuntimeError):
    pass


class TaskManager:
    def __init__(self, store, open_workspace, model_for, bus, saver):
        self.store, self.open_workspace, self.model_for, self.bus, self.saver = (store, open_workspace, model_for,
                                                                                   bus, saver)
        self.main = None  # set by the app: main.event() receives the task's events
        self.worker = Worker(self)
        self._inboxes: dict[int, queue.Queue] = {}
        self._cancels: dict[int, threading.Event] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._traces: dict[int, dict] = {}
        self._lock = threading.RLock()  # start() moves a status while it holds the lock

    # ------------------------------------------------------------------ main's side (the Tasks protocol)
    def start(self, chat_id: str, title: str, brief: str, level: str) -> ToolResult:
        with self._lock:
            running = self.active()
            if running is not None:
                where = "in this chat" if running["chat"] == chat_id else "in another chat"
                return failed(f"Task {running['id']} \"{running['title']}\" is still running {where} ({running['status']}, "
                              f"step {running['step']}). One task at a time: message it, or cancel it first.")
            task = self.store.create_task(chat_id, title.strip()[:80] or "Task", brief, Level.parse(level).value)
            self._inboxes[task["id"]] = queue.Queue()
            self._cancels[task["id"]] = threading.Event()
            self.store.append(chat_id, "w-user", {"role": "user", "content": f"<task id={task['id']}>\n{brief}\n</task>"},
                              f"task-{task['id']}")
            self._move(task["id"], "working")
            self._traces[task["id"]] = {"started": time.time(), "level": task["level"], "steps": []}
        self._spawn(task["id"], {"task_id": task["id"], "steps": 0, "checked": False, "done": False, "card": None})
        return ok({"task": task["id"], "status": "working",
                   "note": f"Task {task['id']} started in the background. You'll get an event if it needs an answer, "
                           "when it finishes, or if it fails; meanwhile keep talking with the user."})

    def message(self, chat_id: str, task_id: int, text: str) -> ToolResult:
        task = self._own(chat_id, task_id)
        if isinstance(task, ToolResult):
            return task
        if task["status"] == "input-required":  # the user's answer to its question
            self.store.update_task(task_id, question=None)
            self._move(task_id, "working")
            self._spawn(task_id, _resume(text))
            return ok({"sent": "the answer", "note": f"Task {task_id} goes on with the answer."})
        self._inboxes.setdefault(task_id, queue.Queue()).put(text)
        return ok({"sent": "an update", "note": f"Task {task_id} reads it at its next step."})

    def cancel(self, chat_id: str, task_id: int) -> ToolResult:
        task = self._own(chat_id, task_id)
        if isinstance(task, ToolResult):
            return task
        self._cancels.setdefault(task_id, threading.Event()).set()
        if task["status"] == "input-required" or task_id not in self._threads:  # nothing runs: canceled now
            self._move(task_id, "canceled")
            self._end(task_id, "canceled")
        return ok({"status": "canceled", "note": f"Task {task_id} stops at its next step."})

    def status_line(self, chat_id: str) -> str:
        task = self.active()
        if task is None or task["chat"] != chat_id:
            return ""
        question = (f' Waiting for the user\'s answer to: "{task["question"]["question"]}"'
                    if task["status"] == "input-required" and task.get("question") else "")
        return prompts.STATUS.format(
            id=task["id"], title=task["title"], status=task["status"], step=task["step"], steps=MAX_STEPS,
            last=f", last step: {task['last_step']}" if task.get("last_step") else "",
            held=f" Using: {', '.join(task['files_held'][:8])}." if task["files_held"] else "", question=question)

    def locked(self, chat_id: str) -> set:
        task = self.active()
        return set(task["files_held"]) if task and task["chat"] == chat_id else set()

    def set_level(self, task_id: int, level: str) -> dict:
        """The user changed a running task's thinking level on its card: from its next step."""
        return self.store.update_task(task_id, level=Level.parse(level).value)

    def active(self) -> dict | None:
        """The running task, across the app (one slot, one task), or None."""
        return self.store.active_task(ACTIVE)

    def restore(self) -> int:
        """After a restart: a task that was working goes on from its last checkpoint (durable execution); one that
        waited for an answer waits again."""
        task = self.active()
        if task is None:
            return 0
        self._inboxes.setdefault(task["id"], queue.Queue())
        self._cancels.setdefault(task["id"], threading.Event())
        self._traces.setdefault(task["id"], {"started": time.time(), "level": task["level"], "steps": []})
        if task["status"] == "working":
            self._spawn(task["id"], None)
        return 1

    # ------------------------------------------------------------------ the worker's side
    def workspace_of(self, chat_id: str):
        return self.open_workspace(self.store.chat(chat_id))

    def model(self, task_id: int):
        return self.model_for(registry.WORKER, self._cancels.setdefault(task_id, threading.Event()))

    def inbox(self, task_id: int) -> queue.Queue:
        return self._inboxes.setdefault(task_id, queue.Queue())

    def cancelled(self, task_id: int) -> bool:
        return self._cancels.setdefault(task_id, threading.Event()).is_set()

    def say(self, task_id: int, kind: str, body: dict) -> None:
        task = self.store.task(task_id)
        mid = self.store.append(task["chat"], kind, body, f"task-{task_id}")
        self.bus.publish(task["chat"], {"type": "worker", "task": task_id, "id": mid, "kind": kind, "message": body})

    def progress(self, task_id: int, last_step: str, held: list[str]) -> None:
        task = self.store.task(task_id)
        self._publish(self.store.update_task(task_id, step=task["step"] + 1, last_step=last_step, files_held=held))

    def finished(self, task_id: int, result: dict) -> None:
        self.store.update_task(task_id, result=result)
        self._move(task_id, "completed")

    def trace_step(self, task_id: int, reply, seconds: float) -> None:
        u = reply.usage
        self._traces.setdefault(task_id, {"steps": []}).setdefault("steps", []).append(
            {"seconds": round(seconds, 2), "prompt_tokens": u.prompt_tokens, "cached_tokens": u.cached_tokens,
             "output_tokens": u.output_tokens, "tokens_per_second": round(u.tokens_per_second, 1),
             "calls": [c.name for c in reply.tool_calls]})

    # ------------------------------------------------------------------ running
    def _spawn(self, task_id: int, value) -> None:
        thread = threading.Thread(target=self._run, args=(task_id, value), daemon=True, name=f"worker-{task_id}")
        self._threads[task_id] = thread
        thread.start()

    def _run(self, task_id: int, value) -> None:
        task = self.store.task(task_id)
        config = {"configurable": {"thread_id": f"task-{task_id}"}, "recursion_limit": 4 * MAX_STEPS + 40}
        try:
            for event in self.worker.graph.stream(value, config, stream_mode="custom"):
                self.bus.publish(task["chat"], event)
        except Cancelled:
            if self.store.task(task_id)["status"] in ACTIVE:
                self._move(task_id, "canceled")
            return self._end(task_id, "canceled")
        except (ModelError, TaskError, Exception) as exc:  # noqa: BLE001 - any failure ends the task, said plainly
            self.store.update_task(task_id, error=f"{type(exc).__name__}: {exc}" if not isinstance(exc, ModelError)
                                   else str(exc))
            if self.store.task(task_id)["status"] in ACTIVE:
                self._move(task_id, "failed")
            self._notify(task_id, prompts.EVENT_FAILED.format(id=task_id, error=self.store.task(task_id)["error"]))
            return self._end(task_id, "failed")
        finally:
            self._threads.pop(task_id, None)
        snapshot = self.worker.graph.get_state(config)
        if snapshot.next:  # waiting for the user (interrupt)
            card = snapshot.values.get("card") or {}
            self.store.update_task(task_id, question={"question": card.get("question"), "options": card.get("options")})
            self._move(task_id, "input-required")
            self._notify(task_id, prompts.EVENT_ASKS.format(id=task_id, question=card.get("question"),
                                                            options=card.get("options")))
            return None
        done = self.store.task(task_id)
        if done["status"] == "completed":
            self._notify(task_id, prompts.EVENT_DONE.format(id=task_id, result=finish_summary(done["result"] or {})))
            return self._end(task_id, "completed")
        if done["status"] in ACTIVE:  # the graph ended without a finish (it shouldn't)
            self.store.update_task(task_id, error="The worker stopped without finishing.")
            self._move(task_id, "failed")
            self._notify(task_id, prompts.EVENT_FAILED.format(id=task_id, error="it stopped without finishing"))
        return self._end(task_id, done["status"])

    def _move(self, task_id: int, status: str, **fields) -> dict:
        """The one way a task's status changes: only along the state machine's lines."""
        with self._lock:
            current = self.store.task(task_id)["status"]
            if status not in MOVES[current]:
                raise TaskError(f"Task {task_id} can't go from {current} to {status}.")
            task = self.store.update_task(task_id, status=status, **fields)
        self._publish(task)
        return task

    def _publish(self, task: dict) -> None:
        self.bus.publish(task["chat"], {"type": "task", "task": task})

    def _notify(self, task_id: int, text: str) -> None:
        if self.main is not None:
            self.main.event(self.store.task(task_id)["chat"], text)

    def _end(self, task_id: int, how: str) -> None:
        task = self.store.task(task_id)
        trace = self._traces.pop(task_id, {})
        trace.update(how=how, seconds=round(time.time() - trace.get("started", time.time()), 2), steps_taken=task["step"])
        self.store.add_trace(task["chat"], f"task-{task_id}", registry.WORKER, trace)
        self.saver.delete_thread(f"task-{task_id}")
        self._inboxes.pop(task_id, None)

    def _own(self, chat_id: str, task_id) -> dict | ToolResult:
        try:
            task = self.store.task(int(task_id))
        except (TypeError, ValueError):
            task = None
        if task is None or task["chat"] != chat_id:
            return failed(f"There is no task {task_id} in this chat.", invalid=True)
        if task["status"] not in ACTIVE:
            return failed(f"Task {task_id} has already ended ({task['status']}).")
        return task


def _resume(answer: str):
    from langgraph.types import Command
    return Command(resume=answer)
