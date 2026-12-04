# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Main: the agent that talks with the user - a LangGraph graph per turn, and an inbox per chat.

The graph (a ReAct loop with a human step and an output check):

    START -> agent ⇄ tools -(a question or an approval)-> human -> agent ... -> validate -> END
                                                                     (one retry with the check's note)

LangGraph does three jobs here that would otherwise be hand-written (zen-v2/04-lean-plan.md, section 4):
- the **checkpointer** (SQLite) holds the turn in flight, so a turn paused for the user survives a restart;
- **interrupt() / Command(resume=...)** pause the turn for a question or an approval and resume it with the answer -
  in a node of its own (rule R1: on resume a node runs again from its start, measured);
- the **custom stream** carries the model's thinking, text and progress to the page.
The graph's state is small (the turn's counters and its waiting card): the conversation itself is in the store (rule
R2: the whole chat in the state grew to 108.9 MB in 40 turns). A turn's thread is deleted when it ends.

The inbox (the actor model): the user's messages and the task's events wait in one queue per chat and are handled
one at a time. An event arriving while main is idle starts a turn of its own - main tells the user. While a turn
waits for an answer, a typed message answers its question (or declines its approval and is handled next).
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from harness.config import settings
from harness.model import Cancelled, Level, ModelError
from harness.rag.memory import remember_turn
from harness.tools import registry
from harness.tools.core import ToolResult, failed, ok
from harness.tools.workspace import AGENT_FILE

from . import context, permissions, prompts, validation
from .events import EventBus

LANE = registry.MAIN
MAX_ROUNDS = 25  # a safety cap only: long work goes to the worker because start_task's description says so
TITLE_CHARS = 60


class Tasks(Protocol):
    """What main needs of the task protocol (agents/tasks.py)."""

    def start(self, chat_id: str, title: str, brief: str, level: str) -> ToolResult: ...
    def message(self, chat_id: str, task_id: int, text: str) -> ToolResult: ...
    def cancel(self, chat_id: str, task_id: int) -> ToolResult: ...
    def status_line(self, chat_id: str) -> str: ...
    def locked(self, chat_id: str) -> set: ...


class NoTasks:
    def start(self, chat_id, title, brief, level):
        return failed("The background worker isn't available: do the work yourself, step by step.")

    message = cancel = lambda self, chat_id, task_id, text=None: failed("There is no running task.")

    def status_line(self, chat_id):
        return ""

    def locked(self, chat_id):
        return set()


class TurnState(TypedDict):
    chat_id: str
    turn: str
    level: str
    steps: int
    checked: bool
    retry: bool
    status: str   # the task's status line as of the user's message (fixed for the turn: the cache holds)
    card: dict | None


class Main:
    def __init__(self, store, open_workspace: Callable, model_for: Callable, bus: EventBus | None = None,
                 tasks: Tasks | None = None, checkpoints: str | Path | None = None):
        """``open_workspace(chat) -> (Workspace, SearchIndex)``; ``model_for(lane, cancel) -> model``."""
        self.store, self.open_workspace, self.model_for = store, open_workspace, model_for
        self.bus = bus or EventBus()
        self.tasks = tasks or NoTasks()
        path = str(checkpoints or Path(settings.data_dir) / "checkpoints.db")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.saver = SqliteSaver(sqlite3.connect(path, check_same_thread=False))
        self.graph = self._build().compile(checkpointer=self.saver)
        self._loops: dict[str, _ChatLoop] = {}
        self._failed: dict[str, dict] = {}  # turn -> failed calls (loop detection)
        self._traces: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ the inbox (what the API calls)
    def send(self, chat_id: str, text: str, level: str | Level = "low", attached: list[str] | None = None) -> None:
        self._loop(chat_id).put(("user", {"text": text, "level": Level.parse(level).value, "attached": attached or []}))

    def event(self, chat_id: str, text: str) -> None:
        """A task event (agents/tasks.py): a turn of its own, in order with the user's messages."""
        self._loop(chat_id).put(("event", {"text": text}))

    def answer(self, chat_id: str, answer: dict) -> None:
        """The user's answer to the waiting card: {"approved": bool} or {"choice": str} / {"text": str}."""
        self._loop(chat_id).put(("answer", answer))

    def stop(self, chat_id: str) -> None:
        self._loop(chat_id).cancel.set()

    def idle(self, chat_id: str, timeout: float = 30) -> bool:
        """Wait until the chat's inbox is empty and no turn runs (tests, shutdown)."""
        return self._loop(chat_id).wait_idle(timeout)

    def restore(self) -> int:
        """After a restart: chats whose turn was waiting for the user wait again (their checkpoint holds the turn)."""
        n = 0
        for ws in self.store.workspaces():
            for chat in self.store.chats(ws["id"]):
                if chat.get("pending"):
                    self._loop(chat["id"]).waiting = chat["pending"]
                    n += 1
        return n

    def _loop(self, chat_id: str) -> _ChatLoop:
        with self._lock:
            if chat_id not in self._loops:
                self._loops[chat_id] = _ChatLoop(self, chat_id)
            return self._loops[chat_id]

    # ------------------------------------------------------------------ the graph
    def _build(self) -> StateGraph:
        g = StateGraph(TurnState)
        g.add_node("agent", self._agent)
        g.add_node("tools", self._tools)
        g.add_node("human", self._human)
        g.add_node("validate", self._validate)
        g.add_edge(START, "agent")
        g.add_conditional_edges("agent", self._after_agent, ["tools", "validate", "agent"])
        g.add_conditional_edges("tools", lambda s: "human" if s.get("card") else "agent", ["human", "agent"])
        g.add_edge("human", "agent")
        g.add_conditional_edges("validate", lambda s: "agent" if s.get("retry") else END, ["agent", END])
        return g

    def _agent(self, state: TurnState) -> dict:
        chat_id, level = state["chat_id"], Level.parse(state["level"])
        chat = self.store.chat(chat_id)
        ws, _ = self.open_workspace(chat)
        model = self._model(chat_id)
        tools = registry.specs(LANE)
        system = [{"role": "system", "content": prompts.MAIN.format(
            name=settings.assistant_name, user=settings.user_name or "the user", agent_md=_agent_md(ws))}]
        history = with_status(self.store.messages(chat_id, sent_only=True), state["status"])
        count = lambda m: model.count_tokens(m, tools, level)  # noqa: E731
        sent, window = context.fit(system, history, context.cap(model.slot_tokens), count,
                                   context.Window.load(chat["window"]))
        self.store.update_chat(chat_id, window=window.dump())
        last_round = state["steps"] >= MAX_ROUNDS
        if last_round:
            sent = sent + [{"role": "user", "content": prompts.NO_TOOLS_LEFT}]
        writer = get_stream_writer()
        started = time.monotonic()
        reply = model.complete(sent, tools, level, prompt_tokens=count(sent),
                               tool_choice="none" if last_round else "auto",
                               on_event=lambda kind, data: writer({"type": kind, "lane": LANE, **data}))
        self._step(state["turn"], reply, time.monotonic() - started)
        msg = reply.message()
        if reply.cut_call:
            self._store(chat_id, state["turn"], "assistant", msg)
            self._store(chat_id, state["turn"], "check", {"role": "user", "content": (
                f"[App check] Your {reply.cut_call['name']} call was cut off by the length limit after "
                f"{reply.cut_call['chars']:,} characters, so it didn't run. Write it in smaller parts (a shorter file, "
                "then edit to add the rest).")})
            return {"steps": state["steps"] + 1, "retry": True}
        self._store(chat_id, state["turn"], "assistant", msg)
        return {"steps": state["steps"] + 1, "retry": False}

    def _after_agent(self, state: TurnState) -> str:
        if state.get("retry"):
            return "agent"
        last = self._last(state["chat_id"], "assistant")
        return "tools" if last and last.get("tool_calls") else "validate"

    def _tools(self, state: TurnState) -> dict:
        chat_id, turn = state["chat_id"], state["turn"]
        chat = self.store.chat(chat_id)
        ws, index = self.open_workspace(chat)
        ctx = registry.Context(ws, index, LANE, "work", chat_id, _since(self.store, chat_id, chat["window"]),
                               locked=self.tasks.locked(chat_id))
        writer = get_stream_writer()
        card, pictures = None, []
        for call in self._last(chat_id, "assistant")["tool_calls"]:
            name, call_id = call["function"]["name"], call["id"]
            args = _arguments(call["function"]["arguments"])
            tool = registry.TOOLS.get(name)
            writer({"type": "tool", "lane": LANE, "name": name, "status": "running"})
            started = time.monotonic()
            if tool is not None and tool.kind == "human" and args:
                if card:
                    result = failed("Not asked: one question or approval at a time - ask again after the answer.")
                else:
                    card = {"type": "question", "id": uuid.uuid4().hex[:8], "call_id": call_id,
                            "question": str(args.get("question", "")), "options": list(args.get("options") or [])[:6]}
                    continue
            elif tool is not None and tool.kind == "task" and args is not None:
                result = self._task_tool(chat_id, name, args, state["level"])
            else:
                result = permissions.run(ctx, name, args, self._failed.setdefault(turn, {}))
                if result.status == "needs_approval":
                    if card:
                        result = failed("Not done: one question or approval at a time - ask again after the answer.")
                    else:
                        card = {"type": "approval", "id": uuid.uuid4().hex[:8], "call_id": call_id,
                                "summary": result.approval["summary"], "approval": result.approval}
                        continue
            self._tool_done(chat_id, turn, call_id, name, result, time.monotonic() - started, writer)
            pictures += result.pictures
        if pictures:
            self._store(chat_id, turn, "picture", picture_message(pictures))
        if card:
            self._store(chat_id, turn, "card", {"role": "card", "card": card})
        return {"card": card}

    def _human(self, state: TurnState) -> dict:
        """Waits for the user (interrupt); on resume, carries out an approval or returns the answer. Nothing before
        interrupt() has an effect: on resume this node runs again from its start (rule R1)."""
        card = state["card"]
        answer = interrupt(card)
        chat_id, turn = state["chat_id"], state["turn"]
        if card["type"] == "approval":
            chat = self.store.chat(chat_id)
            ws, index = self.open_workspace(chat)
            ctx = registry.Context(ws, index, LANE, "work", chat_id, locked=self.tasks.locked(chat_id))
            result = permissions.carry_out(ctx, card["approval"], bool(answer.get("approved")))
        elif answer.get("skipped"):
            result = ok({"answer": None, "note": "The user skipped the question: go on with the most likely reading "
                                                 "and say which you chose."})
        else:
            result = ok({"answer": answer.get("choice") or answer.get("text") or ""})
        self._tool_done(chat_id, turn, card["call_id"], "ask_user" if card["type"] == "question" else "approval",
                        result, 0.0, get_stream_writer())
        return {"card": None}

    def _validate(self, state: TurnState) -> dict:
        chat_id, turn = state["chat_id"], state["turn"]
        messages = [m for m in self.store.messages(chat_id, sent_only=True) if m.get("turn") == turn]
        reply = next((m for m in reversed(messages) if m["role"] == "assistant"), {})
        chat = self.store.chat(chat_id)
        ws, _ = self.open_workspace(chat)
        evidence = [str(m.get("content")) for m in self.store.messages(chat_id, sent_only=True)
                    if m["role"] in ("tool", "user")]
        problems = validation.check_reply(str(reply.get("content") or ""), exists=ws.exists, evidence=evidence,
                                          used_tools=any(m["role"] == "tool" for m in messages))
        self._traces.setdefault(turn, {}).setdefault("checks", []).extend(problems)
        if problems and not state["checked"]:
            self._store(chat_id, turn, "check", {"role": "user", "content": "[App check] " + " ".join(problems)})
            return {"checked": True, "retry": True}
        return {"retry": False}

    # ------------------------------------------------------------------ helpers
    def _task_tool(self, chat_id: str, name: str, args: dict, level: str) -> ToolResult:
        problem = registry.check_arguments(registry.TOOLS[name], args)
        if problem:
            return failed(problem, invalid=True)
        if name == "start_task":
            return self.tasks.start(chat_id, args["title"], args["brief"], level)
        if name == "message_task":
            return self.tasks.message(chat_id, args["task_id"], args["message"])
        return self.tasks.cancel(chat_id, args["task_id"])

    def _tool_done(self, chat_id, turn, call_id, name, result: ToolResult, seconds: float, writer) -> None:
        self._store(chat_id, turn, "tool", {"role": "tool", "tool_call_id": call_id, "content": result.for_model()})
        writer({"type": "tool", "lane": LANE, "name": name, "status": result.status, "files": result.files})
        self._traces.setdefault(turn, {}).setdefault("tools", []).append(
            {"name": name, "status": result.status, "seconds": round(seconds, 2)})

    def _step(self, turn: str, reply, seconds: float) -> None:
        u = reply.usage
        self._traces.setdefault(turn, {}).setdefault("steps", []).append(
            {"seconds": round(seconds, 2), "prompt_tokens": u.prompt_tokens, "cached_tokens": u.cached_tokens,
             "output_tokens": u.output_tokens, "tokens_per_second": round(u.tokens_per_second, 1),
             "thinking_chars": len(reply.thinking), "calls": [c.name for c in reply.tool_calls],
             "finish": reply.finish})

    def _store(self, chat_id: str, turn: str, kind: str, body: dict) -> int:
        mid = self.store.append(chat_id, kind, body, turn)
        self.bus.publish(chat_id, {"type": "message", "id": mid, "kind": kind, "turn": turn, "message": body})
        return mid

    def _last(self, chat_id: str, role: str) -> dict | None:
        return next((m for m in reversed(self.store.messages(chat_id, sent_only=True)) if m["role"] == role), None)

    def _model(self, chat_id: str):
        return self.model_for(LANE, self._loop(chat_id).cancel)


class _ChatLoop:
    """One chat's inbox and the thread that handles it, one item at a time."""

    def __init__(self, main: Main, chat_id: str):
        self.main, self.chat_id = main, chat_id
        self.inbox: queue.Queue = queue.Queue()
        self.later: list = []  # items that arrived while a turn waited for the user
        self.cancel = threading.Event()
        self.waiting: dict | None = None  # {"turn", "card"} while a turn waits for an answer
        self._busy = threading.Event()
        threading.Thread(target=self._run, daemon=True, name=f"main-{chat_id}").start()

    def put(self, item) -> None:
        self._busy.set()
        self.inbox.put(item)

    def wait_idle(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self._busy.is_set() and self.inbox.empty():
                return True
            time.sleep(0.02)
        return False

    def _run(self) -> None:
        while True:
            kind, payload = self.inbox.get()
            try:
                self._handle(kind, payload)
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                self.main.bus.publish(self.chat_id, {"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            if self.inbox.empty() and not self.waiting:
                if self.later:
                    for item in self.later:
                        self.inbox.put(item)
                    self.later = []
                else:
                    self._busy.clear()

    def _handle(self, kind: str, payload: dict) -> None:
        main, chat_id = self.main, self.chat_id
        if self.waiting:
            card = self.waiting["card"]
            if kind == "answer":
                return self._resume(payload)
            if kind == "user" and card["type"] == "question":  # a typed message answers the question
                return self._resume({"text": payload["text"]})
            if kind == "user":  # an approval is declined by a new message, which comes next
                self.later.append((kind, payload))
                return self._resume({"approved": False})
            self.later.append((kind, payload))
            return None
        if kind == "answer":
            return None  # no question is waiting: nothing to answer
        chat = main.store.chat(chat_id)
        turn = uuid.uuid4().hex[:12]
        if kind == "user":
            content = f"{prompts.stamp()} {payload['text']}"
            if payload["attached"]:
                content += f"\n[Attached: {', '.join(payload['attached'])}]"
            main._store(chat_id, turn, "user", {"role": "user", "content": content})
            main.store.update_chat(chat_id, level=payload["level"],
                                   **({"title": payload["text"][:TITLE_CHARS]} if chat["title"] == "New chat" else {}))
            level = payload["level"]
        else:
            main._store(chat_id, turn, "event", {"role": "user", "content": payload["text"]})
            level = chat["level"]
        self.cancel.clear()
        start: TurnState = {"chat_id": chat_id, "turn": turn, "level": level, "steps": 0, "checked": False,
                            "retry": False, "status": main.tasks.status_line(chat_id), "card": None}
        main._traces[turn] = {"level": level, "started": time.time(), "by": kind}
        self._stream(turn, start)

    def _resume(self, answer: dict) -> None:
        turn = self.waiting["turn"]
        card_id = self.waiting["card"]["id"]
        self.waiting = None
        self.main.store.update_chat(self.chat_id, pending=None)
        self.main.bus.publish(self.chat_id, {"type": "card", "state": "answered", "id": card_id, "answer": answer})
        self._stream(turn, Command(resume=answer))

    def _stream(self, turn: str, value) -> None:
        main, chat_id = self.main, self.chat_id
        config = {"configurable": {"thread_id": f"turn-{turn}"}, "recursion_limit": 4 * MAX_ROUNDS + 20}
        main.bus.publish(chat_id, {"type": "turn", "turn": turn, "state": "running"})
        try:
            for event in main.graph.stream(value, config, stream_mode="custom"):
                main.bus.publish(chat_id, event)
        except Cancelled:
            main._store(chat_id, turn, "check", {"role": "user", "content": "[App] The user stopped this turn."})
            return self._end(turn, config, "stopped")
        except ModelError as exc:
            main.bus.publish(chat_id, {"type": "error", "message": str(exc)})
            return self._end(turn, config, "failed", str(exc))
        snapshot = main.graph.get_state(config)
        if snapshot.next:  # waiting for the user (interrupt)
            card = snapshot.values.get("card")
            self.waiting = {"turn": turn, "card": card}
            main.store.update_chat(chat_id, pending=self.waiting)
            main.bus.publish(chat_id, {"type": "card", "state": "waiting", "card": card})
            main.bus.publish(chat_id, {"type": "turn", "turn": turn, "state": "waiting"})
            return None
        return self._end(turn, config, "done")

    def _end(self, turn: str, config: dict, how: str, error: str | None = None) -> None:
        main, chat_id = self.main, self.chat_id
        messages = [m for m in main.store.messages(chat_id, sent_only=True) if m.get("turn") == turn]
        asked = next((m for m in messages if m["kind"] in ("user", "event")), {})
        answer = next((m for m in reversed(messages) if m["role"] == "assistant"), {})
        calls = [{"name": c["function"]["name"], "arguments": c["function"]["arguments"]}
                 for m in messages if m["role"] == "assistant" for c in m.get("tool_calls") or []]
        chat = main.store.chat(chat_id)
        try:
            _, index = main.open_workspace(chat)
            if index is not None and how == "done":
                remember_turn(index, chat_id, str(asked.get("content") or ""), str(answer.get("content") or ""), calls,
                              asked.get("created"))
        finally:
            trace = main._traces.pop(turn, {})
            trace.update(how=how, error=error, seconds=round(time.time() - trace.get("started", time.time()), 2))
            main.store.add_trace(chat_id, turn, LANE, trace)
            main._failed.pop(turn, None)
            main.saver.delete_thread(config["configurable"]["thread_id"])
            main.bus.publish(chat_id, {"type": "turn", "turn": turn, "state": how})


# ---------------------------------------------------------------- message shapes
def with_status(messages: list[dict], status: str) -> list[dict]:
    """The task's status, on the newest user message (the turn's own) - at the prompt's end, so the cache holds."""
    if not status:
        return messages
    at = max((i for i, m in enumerate(messages) if m.get("kind") in ("user", "event")), default=None)
    if at is None:
        return messages
    out = list(messages)
    out[at] = {**out[at], "content": f"{out[at]['content']}\n\n{status}"}
    return out


def picture_message(pictures) -> dict:
    """Pictures a tool showed, as a user message right after the tool results (a tool message can't hold them)."""
    names = ", ".join(p.label for p in pictures)
    return {"role": "user", "content": [{"type": "text", "text": f"[Shown by your tools: {names}]"},
                                        *[p.part() for p in pictures]]}


def _arguments(raw: str) -> dict | None:
    try:
        value = json.loads(raw) if raw and raw.strip() else {}
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _agent_md(ws) -> str:
    try:
        return ws.read_bytes(AGENT_FILE).decode("utf-8", errors="replace").strip() or "(empty)"
    except Exception:  # noqa: BLE001 - no agent.md yet
        return "(empty - nothing to remember yet)"


def _since(store, chat_id: str, window: dict) -> str | None:
    """When the turns still in view begin: search leaves this chat's turns from then on out (they're in front)."""
    dropped = int((window or {}).get("dropped", 0))
    starts = [m for m in store.messages(chat_id, sent_only=True) if m["kind"] in ("user", "event")]
    return starts[dropped]["created"] if dropped < len(starts) else None
