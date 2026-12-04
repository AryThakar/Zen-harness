# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The background worker: one task from its brief to a checked result, on slot 1, while main keeps talking.

    START -> agent ⇄ tools -(ask_main)-> ask [interrupt] -> agent ... -(finish passes its checks)-> END

- **Context isolation**: the worker sees its brief and agent.md, never main's conversation; it returns a short result
  and the files it made.
- **Steering**: before each model call the worker reads its inbox - main's message_task - as <update_from_main>.
- **Human in the loop**: ask_main pauses the task (input-required) in a node of its own; the user's answer resumes
  it from its checkpoint - after a restart too.
- **Structured output**: finish's answer is checked by code (numbers grounded in what the tools returned, the files
  it names exist); a failed check is the result of that call, once, so the worker fixes it.
- **Budget awareness**: MAX_STEPS steps; at STEPS_WARN it is told to finish with what it has.
Its messages are stored under the task (kinds w-*): main never reads them; the page shows them on the task's card.
"""

from __future__ import annotations

import json
import queue
import time
from typing import TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from harness.config import settings
from harness.model import Cancelled, Level
from harness.tools import registry
from harness.tools.core import failed, ok

from . import context, permissions, prompts, validation
from .main import _agent_md, _arguments, picture_message

LANE = registry.WORKER
MAX_STEPS = 80
STEPS_WARN = 70


class WorkerState(TypedDict):
    task_id: int
    steps: int
    checked: bool
    done: bool
    card: dict | None


def work_folder(task_id: int) -> str:
    return f"work/task-{task_id}"


class Worker:
    """The worker's graph; ``tasks`` (the TaskManager) supplies the store, workspaces, the model and the inbox."""

    def __init__(self, tasks):
        self.tasks = tasks
        g = StateGraph(WorkerState)
        g.add_node("agent", self._agent)
        g.add_node("tools", self._tools)
        g.add_node("ask", self._ask)
        g.add_edge(START, "agent")
        g.add_conditional_edges("agent", self._after_agent, ["tools", "agent"])
        g.add_conditional_edges("tools", lambda s: END if s.get("done") else "ask" if s.get("card") else "agent",
                                ["ask", "agent", END])
        g.add_edge("ask", "agent")
        self.graph = g.compile(checkpointer=tasks.saver)
        self._failed: dict[int, dict] = {}

    # ------------------------------------------------------------------ nodes
    def _agent(self, state: WorkerState) -> dict:
        tid = state["task_id"]
        store = self.tasks.store
        task = store.task(tid)
        self._read_inbox(task)
        ws, _ = self.tasks.workspace_of(task["chat"])
        model = self.tasks.model(tid)
        level = Level.parse(task["level"])
        last = state["steps"] >= MAX_STEPS
        tools = [registry.TOOLS["finish"].spec()] if last else registry.specs(LANE)
        system = [{"role": "system", "content": prompts.WORKER.format(
            name=settings.assistant_name, steps=MAX_STEPS, work=work_folder(tid), agent_md=_agent_md(ws))}]
        messages = [{**m, "kind": m["kind"].removeprefix("w-")} for m in store.task_messages(tid)]
        if state["steps"] >= STEPS_WARN:
            messages.append({"role": "user", "kind": "check",
                             "content": prompts.STEPS_LEFT.format(left=max(0, MAX_STEPS - state["steps"]))})
        count = lambda m: model.count_tokens(m, tools, level)  # noqa: E731
        sent, window = context.fit(system, messages, context.cap(model.slot_tokens), count,
                                   context.Window.load(task["window"]))
        store.update_task(tid, window=window.dump())
        writer = get_stream_writer()
        started = time.monotonic()
        reply = model.complete(sent, tools, level, prompt_tokens=count(sent),
                               tool_choice="required" if last else "auto",
                               on_event=lambda kind, data: writer({"type": kind, "lane": LANE, "task": tid, **data}))
        self.tasks.trace_step(tid, reply, time.monotonic() - started)
        self.tasks.say(tid, "w-assistant", reply.message())
        if reply.cut_call:
            self.tasks.say(tid, "w-check", {"role": "user", "content": (
                f"[App check] Your {reply.cut_call['name']} call was cut off by the length limit after "
                f"{reply.cut_call['chars']:,} characters: write it in smaller parts.")})
        elif not reply.tool_calls:  # the worker acts or finishes: prose alone reaches no one
            self.tasks.say(tid, "w-check", {"role": "user", "content": "[App] Continue with a tool call; end the task "
                                                                       "with finish (or ask_main for a decision)."})
        return {"steps": state["steps"] + 1}

    def _after_agent(self, state: WorkerState) -> str:
        last = next((m for m in reversed(self.tasks.store.task_messages(state["task_id"]))
                     if m["role"] in ("assistant", "user")), {})
        return "tools" if last.get("role") == "assistant" and last.get("tool_calls") else "agent"

    def _tools(self, state: WorkerState) -> dict:
        tid = state["task_id"]
        store = self.tasks.store
        task = store.task(tid)
        ws, index = self.tasks.workspace_of(task["chat"])
        ctx = registry.Context(ws, index, LANE, work_folder(tid), task["chat"])
        last = next(m for m in reversed(store.task_messages(tid)) if m["role"] == "assistant")
        writer = get_stream_writer()
        card, pictures, held, done, checked = None, [], set(task["files_held"]), False, state["checked"]
        for call in last["tool_calls"]:
            name, call_id = call["function"]["name"], call["id"]
            args = _arguments(call["function"]["arguments"])
            if self.tasks.cancelled(tid):
                raise Cancelled
            if name == "ask_main" and args is not None and not card:
                problem = registry.check_arguments(registry.TOOLS["ask_main"], args)
                if not problem:
                    card = {"type": "question", "call_id": call_id, "question": str(args["question"]),
                            "options": list(args.get("options") or [])[:6]}
                    continue
                result = failed(problem, invalid=True)
            elif name == "ask_main":
                result = failed("One question at a time: ask again after the answer.", invalid=True)
            elif name == "finish" and args is not None:
                problems = self._check_finish(tid, args, ws)
                if problems and not checked:
                    result, checked = failed(" ".join(problems) + " Fix it, then finish again.", invalid=True), True
                else:
                    self.tasks.finished(tid, {**args, **({"unchecked": problems} if problems else {})})
                    result, done = ok({"done": "The task is finished; main tells the user."}), True
            else:
                writer({"type": "tool", "lane": LANE, "task": tid, "name": name, "status": "running"})
                result = permissions.run(ctx, name, args, self._failed.setdefault(tid, {}))
                if result.status == "needs_approval":  # approvals belong to main and the user
                    result = failed("That needs the user's approval, which only main can ask for: say in your "
                                    "finish what should be done (e.g. delete X), or ask_main.", invalid=True)
                held |= set(result.files)
                if name in ("read", "edit") and args and args.get("path") and result.ok:
                    held.add(str(result.result.get("path") or args["path"]))
            self.tasks.say(tid, "w-tool", {"role": "tool", "tool_call_id": call_id, "content": result.for_model()})
            pictures += result.pictures
            self.tasks.progress(tid, _step_line(name, args, result), sorted(held))
        if pictures:
            self.tasks.say(tid, "w-picture", picture_message(pictures))
        return {"card": card, "done": done, "checked": checked}

    def _ask(self, state: WorkerState) -> dict:
        """Waits for the user's answer through main (interrupt); nothing before interrupt() has an effect (R1)."""
        card = state["card"]
        answer = interrupt(card)
        self.tasks.say(state["task_id"], "w-tool", {"role": "tool", "tool_call_id": card["call_id"],
                                                    "content": ok({"answer": answer}).for_model()})
        return {"card": None}

    # ------------------------------------------------------------------ helpers
    def _read_inbox(self, task: dict) -> None:
        box = self.tasks.inbox(task["id"])
        while True:
            try:
                text = box.get_nowait()
            except queue.Empty:
                return
            self.tasks.say(task["id"], "w-update", {"role": "user", "content": prompts.UPDATE.format(message=text)})

    def _check_finish(self, tid: int, args: dict, ws) -> list[str]:
        problems = []
        if not str(args.get("answer") or "").strip():
            problems.append("The answer is empty: say what you found or made.")
        missing = [p for p in args.get("files") or [] if not ws.exists(str(p))]
        if missing:
            problems.append(f"These files aren't in the workspace: {', '.join(missing)}.")
        messages = self.tasks.store.task_messages(tid)
        evidence = [str(m.get("content")) for m in messages if m["role"] in ("tool", "user")]
        evidence += [c["function"]["arguments"] for m in messages if m["role"] == "assistant"
                     for c in m.get("tool_calls") or [] if c["function"]["name"] == "run_python"]
        said = " ".join([str(args.get("answer") or ""), *map(str, args.get("caveats") or [])])
        return problems + validation.grounding(said, evidence)


def _step_line(name: str, args: dict | None, result) -> str:
    """What a step did, in a few words, for the status line and the card: 'run_python (failed)', 'read sales.csv'."""
    target = (args or {}).get("path") or (args or {}).get("url") or (args or {}).get("query") or ""
    target = str(target)[:60]
    status = "" if result.ok else f" ({result.status})"
    return f"{name} {target}".strip() + status


def finish_summary(result: dict) -> str:
    """The task's result as main reads it in the event."""
    return json.dumps({k: result[k] for k in ("answer", "caveats", "files", "sources") if result.get(k)},
                      ensure_ascii=False)
