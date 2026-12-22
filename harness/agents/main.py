# SPDX-License-Identifier: Apache-2.0
"""The agent: one model that talks with the user and does the work - a LangGraph graph per turn, an inbox per chat.

The graph (a ReAct loop with a human step and an output check):

    START -> agent ⇄ tools -(a question or an approval)-> human -> agent ... -> validate -> END
                                                                     (code puts the reply right in place;
                                                                      an empty one is written again)

LangGraph does three jobs here that would otherwise be hand-written (zen-v2/04-lean-plan.md, section 4):
- the **checkpointer** (SQLite) holds the turn in flight, so a turn paused for the user survives a restart;
- **interrupt() / Command(resume=...)** pause the turn for a question or an approval and resume it with the answer -
  in a node of its own (rule R1: on resume a node runs again from its start, measured);
- the **custom stream** carries the model's thinking, text and progress to the page.
The graph's state is small (the turn's counters and its waiting card): the conversation itself is in the store (rule
R2: the whole chat in the state grew to 108.9 MB in 40 turns). A turn's thread is deleted when it ends.

The inbox (the actor model): the user's messages wait in one queue per chat. A message that arrives while a turn runs
is not held until the turn ends: it joins the turn before its next step (kind "steer"), so the user can correct or
add to a long job as it runs. While a turn waits for an answer, a typed message answers its question (or declines its
approval and is handled next).

One agent, not two (zen-v2/07): a background worker kept the chat free during long jobs, but it halved each agent's
context (two slots of 84k instead of one of 168k), added a delegation decision that failed until three prompt fixes,
and relayed every question through main. The same model did the same analyses alone.
"""

from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from harness.config import settings
from harness.model import Cancelled, Level, ModelError
from harness.rag.memory import remember_turn
from harness.tools import files, registry
from harness.tools.core import ToolError, ToolResult, failed, ok
from harness.tools.workspace import AGENT_FILE

from . import context, notes, permissions, prompts, snapshot, validation
from .events import EventBus

log = logging.getLogger(__name__)
MAX_ROUNDS = 60  # model steps a turn: a long analysis took 9-20, building and testing a program up to ~30
STEPS_WARN = MAX_ROUNDS - 5  # from here each step is told how many are left
PROMPT = prompts.version(registry.specs())  # this build's prompt version: on every turn's trace (prompts.version)
TITLE_CHARS = 60
TITLE_TOKENS = 40
NAME_TRIES = 3     # messages a chat may wait for a subject to be named by ("hi" has none)
STOP_WAIT = 3  # seconds a tool has to end by itself after the user's Stop (a script is killed at it)
MAX_PINS = 5  # files pinned to a chat: the turn's view (snapshot.BUDGET, 16,000 characters) shared, ~3,200 each
# The page shows only the reply written after a check (the first one is replaced), so it must be whole (measured
# 2026-12-05: three rewrites were one-line fixes - "The app flagged ..." - and hid a chapter recap, a menu with its
# pictures and a worked solution from the user)
RETRY = (" Write your whole reply again with this fixed: the user sees only the new reply, in place of the one "
         "above, so it must be complete on its own. Don't mention this check.")


class TurnState(TypedDict):
    chat_id: str
    turn: str
    level: str
    steps: int
    checked: bool
    retry: bool
    card: dict | None


class Main:
    def __init__(self, store, open_workspace: Callable, model_for: Callable, bus: EventBus | None = None,
                 checkpoints: str | Path | None = None):
        """``open_workspace(chat) -> (Workspace, SearchIndex)``; ``model_for(cancel) -> model``."""
        self.store, self.open_workspace, self.model_for = store, open_workspace, model_for
        self.bus = bus or EventBus()
        path = str(checkpoints or Path(settings.data_dir) / "checkpoints.db")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.saver = SqliteSaver(sqlite3.connect(path, check_same_thread=False))
        self.graph = self._build().compile(checkpointer=self.saver)
        self._loops: dict[str, _ChatLoop] = {}
        self._failed: dict[str, dict] = {}  # turn -> failed calls (loop detection)
        self._traces: dict[str, dict] = {}
        self._snapshots: dict[str, str] = {}  # turn -> the pinned and sent files' view, made once a turn
        self._sent: dict[str, list[dict]] = {}  # turn -> what its last step sent (a chat's title reuses its cache)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ the inbox (what the API calls)
    def send(self, chat_id: str, text: str, level: str | Level = "low", attached: list[str] | None = None) -> None:
        self._loop(chat_id).put(("user", {"text": text, "level": Level.parse(level).value, "attached": attached or [],
                                          "at": time.monotonic()}))

    def steer(self, chat_id: str, text: str, level: str | Level = "low") -> bool:
        """Words the user sent while a turn works: they wait - one message at a time, so the page's chip can show it
        and take it back - and join the turn before its next step; a turn that ends first starts the next one with
        them. False: a message waits already."""
        return self._loop(chat_id).queue_steer({"text": text, "level": Level.parse(level).value, "attached": [],
                                                "at": time.monotonic()})

    def unsteer(self, chat_id: str) -> list[str]:
        """The message waiting to join the turn, taken back by the user: its words (none: it joined already)."""
        return self._loop(chat_id).unqueue()

    def queued(self, chat_id: str) -> list[str]:
        """The words of the message waiting to join the turn (the page's chip, after a reload)."""
        loop = self._loops.get(chat_id)
        return loop.queued() if loop else []

    def answer(self, chat_id: str, answer: dict) -> None:
        """The user's answer to the waiting card: {"approved": bool} or {"choice": str} / {"text": str}."""
        self._loop(chat_id).put(("answer", answer))

    def stop(self, chat_id: str) -> list[str]:
        """Stop the turn at its next token, or in the middle of a tool (_run_tool). A message waiting to join it goes
        with it - it was meant for this work, and must not start a turn the user just stopped: its words come back (the
        page puts them in the box). One sent after the Stop starts the next turn."""
        loop = self._loop(chat_id)
        kept = loop.unqueue()
        loop.stopped_at = time.monotonic()
        loop.cancel.set()
        return kept

    def running(self, chat_id: str) -> bool:
        """Whether a turn of this chat is working now (not waiting for the user) - the page's live dot."""
        loop = self._loops.get(chat_id)
        return bool(loop and loop.active and not loop.waiting)

    def running_for(self, chat_id: str) -> float | None:
        """How long the chat's running turn has worked so far, in seconds (a page that follows it from now on)."""
        loop = self._loops.get(chat_id)
        started = self._traces.get(loop.active, {}).get("started") if loop and loop.active else None
        return round(time.time() - started, 1) if started else None

    def waiting(self, chat_id: str) -> dict | None:
        """The card a paused turn waits on ({turn, card}), or None."""
        loop = self._loops.get(chat_id)
        return loop.waiting if loop else None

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
        ws, index = self.open_workspace(chat)
        if self._loop(chat_id).cancel.is_set():  # before the inbox is read: a message sent after the Stop isn't this turn's
            raise Cancelled
        self._steer(chat_id, state["turn"])
        model = self._model(chat_id)
        tools = registry.specs()
        before = context.Window.load(chat["window"])
        memory = _agent_md(ws)
        if not before.memory:  # the conversation's first step: agent.md as it is now, kept until a cut
            before.memory = before.memory_seen = memory
        history = self._with_snapshot(chat, ws, index, state["turn"], self.store.messages(chat_id, sent_only=True))
        last_round = state["steps"] >= MAX_ROUNDS
        if last_round or state["steps"] >= STEPS_WARN:  # the app's note to this step only: never stored
            history = history + [{"role": "user", "kind": "check", "content": prompts.NO_TOOLS_LEFT if last_round else
                                  prompts.STEPS_LEFT.format(left=MAX_ROUNDS - state["steps"])}]
        counted: dict[int, tuple[list, int]] = {}

        def count(messages: list[dict]) -> int:
            """The prompt's exact size, asked of the server once per prompt: fit() counts the prompt it settles on,
            and the step's numbers reuse that count (before: counted again - two more round trips to the notebook
            every step). Kept by identity, with the list held, so a list freed and another made never shares an id."""
            hit = counted.get(id(messages))
            if hit is None or hit[0] is not messages:
                hit = counted[id(messages)] = (messages, model.count_tokens(messages, tools, level))
            return hit[1]
        sent, window = context.fit(system_prompt(before.memory), history, context.cap(model.slot_tokens), count, before)
        if window.dropped > before.dropped:  # old turns just left the window: the turn's message says so, once - and
            window.memory = window.memory_seen = memory  # the prompt's start changes anyway: agent.md as it is now
            history = self._with_snapshot(chat, ws, index, state["turn"], self._note_cut(ws, history, window.dropped))
            sent, window = context.fit(system_prompt(memory), history, context.cap(model.slot_tokens), count, window)
        self.store.update_chat(chat_id, window=window.dump())
        self._sent[state["turn"]] = sent
        writer = get_stream_writer()
        started = time.monotonic()
        live = self._traces.setdefault(state["turn"], {})["live"] = {  # the step in progress: a stopped turn says
            "step": state["steps"] + 1, "prompt_tokens": count(sent), "read": 0, "thinking": 0, "text": 0}  # where

        def on_event(kind: str, data: dict) -> None:
            if kind == "progress":
                live["read"] = data.get("done", 0)
            elif kind in ("thinking", "text"):
                live[kind] += len(data.get("text") or "")
            writer({"type": kind, **data})

        live["started"] = started
        reply = model.complete(sent, tools, level, prompt_tokens=live["prompt_tokens"],
                               tool_choice="none" if last_round else "auto", on_event=on_event)
        self._traces[state["turn"]].pop("live", None)
        self._step(state["turn"], reply, time.monotonic() - started)
        u = reply.usage  # how the step ran, for the page's line under the reply
        writer({"type": "stats", "seconds": round(time.monotonic() - started, 2), "prompt_tokens": u.prompt_tokens,
                "cached_tokens": u.cached_tokens, "output_tokens": u.output_tokens,
                "tokens_per_second": round(u.tokens_per_second, 1)})
        msg = reply.message()
        if msg.get("content"):
            msg["content"] = notes.without_notes(msg["content"])  # the app's notes, copied: out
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
        cancel = self._loop(chat_id).cancel
        ctx = registry.Context(ws, index, chat_id, _since(self.store, chat_id, chat["window"]),
                               set_pin=lambda path, on: self.set_pin(chat_id, path, on), cancel=cancel)
        writer = get_stream_writer()
        card, pictures = None, []
        calls = self._last(chat_id, "assistant")["tool_calls"]
        changes = [_page_changed(c) for c in calls]  # a page changed several times in one step is tried once, last
        for at, call in enumerate(calls):
            name, call_id = call["function"]["name"], call["id"]
            args = _arguments(call["function"]["arguments"])
            ctx.later = frozenset(p for p in changes[at + 1:] if p)
            tool = registry.TOOLS.get(name)
            writer({"type": "tool", "id": call_id, "name": name, "input": args, "status": "running"})
            started = time.monotonic()
            wrong = registry.check_arguments(tool, args) if tool is not None and tool.kind == "human" and args else None
            if cancel.is_set():
                result = _stopped()
            elif wrong:  # (2026-12-22: options given as one text became a button for each letter)
                result = failed(wrong, invalid=True)
            elif tool is not None and tool.kind == "human" and args:
                if card:
                    result = failed("Not asked: one question at a time, and not with approvals waiting - ask again "
                                    "after the answer.")
                else:
                    card = {"type": "question", "id": uuid.uuid4().hex[:8], "call_id": call_id,
                            "question": str(args.get("question", "")), "options": list(args.get("options") or [])[:6]}
                    continue
            else:
                result = self._run_tool(ctx, name, args, self._failed.setdefault(turn, {}))
                if result.status == "needs_approval":
                    if card and card["type"] == "question":
                        result = failed("Not done: a question is waiting - ask for this after the answer.")
                    else:  # approvals asked in one step go on one card: the user answers them together
                        card = card or {"type": "approval", "id": uuid.uuid4().hex[:8], "items": []}
                        card["items"].append({"call_id": call_id, "summary": result.approval["summary"],
                                              "approval": result.approval})
                        card["summary"] = " · ".join(i["summary"] for i in card["items"])
                        continue
            self._tool_done(chat_id, turn, call_id, name, result, time.monotonic() - started, writer)
            pictures += result.pictures
        if pictures:
            self._store(chat_id, turn, "picture", picture_message(pictures))
        if cancel.is_set():  # every call gets its result, so the chat stays whole; nothing is asked any more
            asked = {i["call_id"] for i in (card or {}).get("items", [card] if card else [])}
            for call in calls:
                if call["id"] in asked:
                    self._tool_done(chat_id, turn, call["id"], call["function"]["name"], _stopped(), 0.0, writer)
            raise Cancelled
        if card:
            self._store(chat_id, turn, "card", {"role": "card", "card": card})
        return {"card": card}

    def _run_tool(self, ctx: registry.Context, name: str, args: dict | None, failed_before: dict) -> ToolResult:
        """A tool call that the user's Stop ends at once, whatever it is doing: a script is killed (sandbox.py) and says
        what it had printed; anything else - a page being read, a picture being made - is let go after STOP_WAIT.
        (2026-12-22: Stop was looked at only between steps, so a script ran on for up to 10 minutes.)"""
        done, out = threading.Event(), {}

        def work() -> None:
            try:
                out["result"] = permissions.run(ctx, name, args, failed_before)
            except Exception as exc:  # noqa: BLE001 - raised again below, in the turn's own thread
                out["error"] = exc
            finally:
                done.set()
        threading.Thread(target=work, daemon=True, name=f"tool-{name}").start()
        while not done.wait(0.05):
            if ctx.cancel.is_set():
                done.wait(STOP_WAIT)
                break
        if "error" in out:
            raise out["error"]
        return out.get("result") or _stopped()

    def _human(self, state: TurnState) -> dict:
        """Waits for the user (interrupt); on resume, carries out an approval or returns the answer. Nothing before
        interrupt() has an effect: on resume this node runs again from its start (rule R1)."""
        card = state["card"]
        answer = interrupt(card)
        chat_id, turn = state["chat_id"], state["turn"]
        self._failed.pop(turn, None)  # the user did something: what failed before may work now
        if card["type"] == "approval":
            chat = self.store.chat(chat_id)
            ws, index = self.open_workspace(chat)
            ctx = registry.Context(ws, index, chat_id)
            for item in card["items"]:  # one answer for the card: each action carried out (or not) by code
                result = permissions.carry_out(ctx, item["approval"], bool(answer.get("approved")))
                self._tool_done(chat_id, turn, item["call_id"], "approval", result, 0.0, get_stream_writer())
            return {"card": None}
        if answer.get("skipped"):
            result = ok({"answer": None, "note": "The user skipped the question: go on with the most likely reading "
                                                 "and say which you chose."})
        else:
            result = ok({"answer": answer.get("choice") or answer.get("text") or ""})
        self._tool_done(chat_id, turn, card["call_id"], "ask_user", result, 0.0, get_stream_writer())
        return {"card": None}

    def _validate(self, state: TurnState) -> dict:
        """The reply, checked by code before it is final (validation.py): an empty one is written again, once; what the
        app can check exactly - a picture no search returned, a link to a file that isn't there, work presented as
        working whose test failed - is put right in the reply itself, with no second model call. Whether the words
        are true is measured by the evals, not policed here (2026-12-06: 4 of the 5 rewrites in real chats were false
        alarms, each 20-60 s)."""
        chat_id, turn = state["chat_id"], state["turn"]
        messages = [m for m in self.store.messages(chat_id, sent_only=True) if m.get("turn") == turn]
        reply = next((m for m in reversed(messages) if m["role"] == "assistant"), {})
        text = str(reply.get("content") or "")
        if not text.strip():
            self._traces.setdefault(turn, {}).setdefault("checks", []).append(validation.EMPTY)
            if not state["checked"]:
                self._store(chat_id, turn, "check", {"role": "user", "content": "[App check] " + validation.EMPTY + RETRY})
                return {"checked": True, "retry": True}
            return {"retry": False}
        ws, _ = self.open_workspace(self.store.chat(chat_id))
        history = self.store.messages(chat_id, sent_only=True)
        evidence = [str(m.get("content")) for m in history if m["role"] in ("tool", "user")]
        fixed, did = validation.repair(text, exists=ws.exists, evidence=evidence, broken=validation.still_broken(messages))
        if did:
            self._traces.setdefault(turn, {}).setdefault("checks", []).extend(did)
        if fixed != text and reply.get("id"):  # the stored reply and the page's final copy (the "done" event) both
            body = {k: v for k, v in reply.items() if k not in ("id", "turn", "kind", "created")}
            body["content"] = fixed
            self.store.update_message(reply["id"], body)
            self.bus.publish(chat_id, {"type": "message", "id": reply["id"], "kind": reply.get("kind", "assistant"),
                                       "turn": turn, "message": body})
        return {"retry": False}

    # ------------------------------------------------------------------ helpers
    def _steer(self, chat_id: str, turn: str) -> None:
        """Messages the user sent while this turn ran join it here, before the model's next step."""
        for payload in self._loop(chat_id).steers():
            self._failed.pop(turn, None)  # their words may change what failed ("I put the file in now")
            self._store(chat_id, turn, "steer", {"role": "user", "content": user_content(payload),
                                                 "text": payload["text"], "attached": payload.get("attached") or []})
            self._show_sent(chat_id, turn, self.open_workspace(self.store.chat(chat_id))[0],
                            payload.get("attached") or [])

    def _show_sent(self, chat_id: str, turn: str, ws, attached: list[str]) -> None:
        """Pictures sent with a message go to the model with it, as the user sent them - no tool call first."""
        pictures = files.pictures_of(ws, attached)
        if pictures:
            self._store(chat_id, turn, "picture", picture_message(pictures, by="user"))

    def set_pin(self, chat_id: str, path: str, on: bool) -> list[str]:
        """Pin a file to the chat, or unpin it (the user from the page, or the agent's pin tool) - at most MAX_PINS."""
        now = self.store.chat(chat_id)["pins"]
        if on and path not in now and len(now) >= MAX_PINS:
            raise ToolError(f"{MAX_PINS} files are pinned to this chat already - the most, so each keeps room in the "
                            "turn's view. Unpin one first (pin with on=false), or ask the user which.")
        pins = [p for p in now if p != path] + ([path] if on else [])
        self.store.update_chat(chat_id, pins=pins)
        self.bus.publish(chat_id, {"type": "pins", "pins": pins})
        return pins

    def _pins_now(self, chat: dict, ws) -> list[str]:
        """The chat's pins where their files are now: one that was moved or renamed stays pinned (2026-12-22: it kept
        the old path, and the pin silently went out of view)."""
        pins = list(dict.fromkeys(ws.now_at(p) or p for p in chat.get("pins") or []))
        if pins != (chat.get("pins") or []):
            self.store.update_chat(chat["id"], pins=pins)
            self.bus.publish(chat["id"], {"type": "pins", "pins": pins})
        return pins

    def _with_snapshot(self, chat: dict, ws, index, turn: str, history: list[dict]) -> list[dict]:
        """The turn's message with what the pinned files and the files sent with it hold for it (snapshot.py) - made
        once a turn, never stored."""
        at = next((i for i in range(len(history) - 1, -1, -1) if history[i].get("kind") == "user"), None)
        if at is None:
            return history
        message = history[at]
        pins = self._pins_now(chat, ws)  # each step: a file the last one moved keeps its chip in the page
        if turn not in self._snapshots:
            self._snapshots[turn] = snapshot.build(ws, index, pins,
                                                   [ws.now_at(p) or p for p in message.get("attached") or []],
                                                   str(message.get("text") or message.get("content") or ""))
        view = self._snapshots[turn]
        if not view:
            return history
        return [*history[:at], {**message, "content": f"{message['content']}\n\n{view}"}, *history[at + 1:]]

    def _note_cut(self, ws, history: list[dict], dropped: int) -> list[dict]:
        """The turn's own message gets the cut's note (notes.cut_note) - stored, so the prompt stays the same from
        here until the next cut. Returns the history with it."""
        starts = context.turn_starts(history)
        at = starts[-1]
        message = history[at]
        note, now = notes.cut_note(ws, history[:starts[dropped]], dropped, notes.started(history))
        body = {k: v for k, v in message.items() if k not in ("id", "turn", "kind", "created")}
        body.update(content=f"{body.get('base') or body['content']}\n\n{note}", seen=now)
        self.store.update_message(message["id"], body)
        return [*history[:at], {**message, **body}, *history[at + 1:]]

    def _tool_done(self, chat_id, turn, call_id, name, result: ToolResult, seconds: float, writer) -> None:
        self._store(chat_id, turn, "tool", {"role": "tool", "tool_call_id": call_id, "content": result.for_model()})
        writer({"type": "tool", "id": call_id, "name": name, "status": result.status, "files": result.files})
        self._traces.setdefault(turn, {}).setdefault("tools", []).append(
            {"name": name, "status": result.status, "seconds": round(seconds, 2)})

    def _step(self, turn: str, reply, seconds: float) -> None:
        u = reply.usage
        self._traces.setdefault(turn, {}).setdefault("steps", []).append(
            {"seconds": round(seconds, 2), "prompt_tokens": u.prompt_tokens, "cached_tokens": u.cached_tokens,
             "output_tokens": u.output_tokens, "tokens_per_second": round(u.tokens_per_second, 1),
             "first_token_seconds": round(u.first_token_seconds, 2), "prompt_seconds": round(u.prompt_seconds, 2),
             "thinking_chars": len(reply.thinking), "calls": [c.name for c in reply.tool_calls],
             "finish": reply.finish})

    def _store(self, chat_id: str, turn: str, kind: str, body: dict) -> int:
        mid = self.store.append(chat_id, kind, body, turn)
        self.bus.publish(chat_id, {"type": "message", "id": mid, "kind": kind, "turn": turn, "message": body})
        return mid

    def _last(self, chat_id: str, role: str) -> dict | None:
        return next((m for m in reversed(self.store.messages(chat_id, sent_only=True)) if m["role"] == role), None)

    def _model(self, chat_id: str):
        return self.model_for(self._loop(chat_id).cancel)

    def _unnamed(self, chat_id: str) -> bool:
        """Still under its first words - not named yet (the first message had no subject: "hi"), nor renamed by the
        user - within its first NAME_TRIES messages. (2026-12-08: a chat that began "hi" was named once, after it, from
        the app's own note - "New conversation with empty workspace" - and never again.)"""
        users = [m for m in self.store.messages(chat_id, sent_only=True) if m["kind"] == "user"]
        if not users or len(users) > NAME_TRIES:
            return False
        return self.store.chat(chat_id)["title"] == str(users[0].get("text") or "")[:TITLE_CHARS]

    def _name(self, chat_id: str, turn: str) -> None:
        """A new chat's title, 5 to 8 words, once its first answer is done: the same prompt the last step sent, its
        answer and one line more - so the server reads only that line (one slot: a separate prompt would replace the
        chat's cached one) - with no thinking and a few tokens. Any failure keeps the first words as the title."""
        sent, model = self._sent.get(turn), self._model(chat_id)
        if not sent or not getattr(model, "names_chats", True):
            return
        answer = self._last(chat_id, "assistant")
        try:
            reply = model.complete([*sent, answer, {"role": "user", "content": prompts.TITLE}], registry.specs(),
                                   Level.parse("low"), tool_choice="none", max_tokens=TITLE_TOKENS, think=False)
        except Exception:  # noqa: BLE001 - a title is a nicety
            return
        title = prompts.clean_title(reply.text)
        if title:
            self.store.update_chat(chat_id, title=title)
            self.bus.publish(chat_id, {"type": "title", "title": title})


class _ChatLoop:
    """One chat's inbox and the thread that handles it, one item at a time."""

    def __init__(self, main: Main, chat_id: str):
        self.main, self.chat_id = main, chat_id
        self.inbox: queue.Queue = queue.Queue()
        self.later: list = []  # items that arrived while a turn waited for the user
        self.cancel = threading.Event()
        self.stopped_at = 0.0  # when the user last pressed Stop
        self.waiting: dict | None = None  # {"turn", "card"} while a turn waits for an answer
        self.active: str | None = None  # the turn working now (from its start to its end, waits included)
        self._busy = threading.Event()
        self._lock = threading.Lock()  # a waiting message: taken in by the turn (steers) or back by the user (unqueue)
        threading.Thread(target=self._run, daemon=True, name=f"main-{chat_id}").start()

    def put(self, item) -> None:
        self._busy.set()
        self.inbox.put(item)

    def steers(self) -> list[dict]:
        """The user's messages waiting in the inbox, taken out (a running turn takes them in: Main._steer), and one
        sent before the turn stopped to ask the user (kept in later till the answer). An answer with no question
        waiting is dropped, as when idle."""
        out = []
        with self._lock:
            out += [p for k, p in self.later if k == "steer"]
            self.later = [i for i in self.later if i[0] != "steer"]
            while True:
                try:
                    kind, payload = self.inbox.get_nowait()
                except queue.Empty:
                    return out
                if kind in ("user", "steer"):
                    out.append(payload)
                elif kind != "answer":
                    self.later.append((kind, payload))

    def queue_steer(self, payload: dict) -> bool:
        with self._lock:
            if self._steers():
                return False
            self.put(("steer", payload))
            return True

    def queued(self) -> list[str]:
        with self._lock:
            return [p["text"] for p in self._steers()]

    def unqueue(self) -> list[str]:
        with self._lock:
            taken = self._steers()
            with self.inbox.mutex:
                kept = [i for i in self.inbox.queue if i[0] != "steer"]
                self.inbox.queue.clear()
                self.inbox.queue.extend(kept)
            self.later = [i for i in self.later if i[0] != "steer"]
            if taken and not self.active and not self.waiting and self.inbox.empty():
                self._busy.clear()  # it was all the loop had to do
        return [p["text"] for p in taken]

    def _steers(self) -> list[dict]:
        """The messages waiting to join the turn (under the lock)."""
        with self.inbox.mutex:
            queued = [p for k, p in self.inbox.queue if k == "steer"]
        return [p for k, p in self.later if k == "steer"] + queued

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
            with self._lock:
                if self.inbox.empty() and not self.waiting:
                    if self.later:
                        for item in self.later:
                            self.inbox.put(item)
                        self.later = []
                    else:
                        self._busy.clear()

    def _handle(self, kind: str, payload: dict) -> None:
        main, chat_id = self.main, self.chat_id
        if payload.get("at", time.monotonic()) >= self.stopped_at:  # a Stop before this isn't for it; one pressed after
            self.cancel.clear()  # it was sent, though its turn hasn't begun, is
        if self.waiting:
            card = self.waiting["card"]
            if kind == "answer":
                return self._resume(payload)
            if kind == "steer":  # sent while the turn worked, before it asked: it joins the turn after the answer
                with self._lock:
                    self.later.append((kind, payload))
                return None
            if kind == "user" and card["type"] == "question":  # a typed message answers the question
                return self._resume({"text": payload["text"]})
            with self._lock:
                self.later.append((kind, payload))
            if kind == "user":  # an approval is declined by a new message, which comes next
                return self._resume({"approved": False})
            return None
        if kind == "answer":
            return None  # no question is waiting: nothing to answer
        chat = main.store.chat(chat_id)
        turn = uuid.uuid4().hex[:12]
        ws, _ = main.open_workspace(chat)
        before = next((m["seen"] for m in reversed(main.store.messages(chat_id, sent_only=True))
                       if m["kind"] == "user" and m.get("seen") is not None), None)
        note, now = notes.workspace_note(ws, before)  # the files: all of them first, then only what changed
        window, memory = context.Window.load(chat["window"]), _agent_md(ws)
        memo = ""
        if window.memory_seen and memory != window.memory_seen:  # agent.md changed: its new text rides here, once
            memo, window.memory_seen = notes.memory_note(memory), memory
            main.store.update_chat(chat_id, window=window.dump())
        base = "\n\n".join(x for x in (user_content(payload), note, memo) if x)
        main._store(chat_id, turn, "user", {"role": "user", "content": base, "base": base, "text": payload["text"],
                                            "attached": payload.get("attached") or [], "seen": now})
        main._show_sent(chat_id, turn, ws, payload.get("attached") or [])
        main.store.update_chat(chat_id, level=payload["level"],
                               **({"title": payload["text"][:TITLE_CHARS]} if chat["title"] == "New chat" else {}))
        level = payload["level"]
        start: TurnState = {"chat_id": chat_id, "turn": turn, "level": level, "steps": 0, "checked": False,
                            "retry": False, "card": None}
        main._traces[turn] = {"level": level, "started": time.time(), "by": kind, "prompt": PROMPT}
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
        self.active = turn
        main.bus.publish(chat_id, {"type": "turn", "turn": turn, "state": "running"})
        try:
            for event in main.graph.stream(value, config, stream_mode="custom"):
                main.bus.publish(chat_id, event)
        except Cancelled:
            if main.store.chat(chat_id) is not None:  # deleted while it worked: there is nothing to add to
                main._store(chat_id, turn, "check", {"role": "user", "content": "[App] The user stopped this turn."})
            return self._end(turn, config, "stopped")
        except ModelError as exc:
            main.bus.publish(chat_id, {"type": "error", "message": str(exc)})
            return self._end(turn, config, "failed", str(exc))
        except Exception as exc:  # noqa: BLE001 - a fault in the app itself: the turn still ends, and says why
            # (before, only the two above ended it: anything else left the chat "running" - its live dot on, a reopened
            # chat following a stream of keep-alives, no trace - until the next message)
            log.exception("turn %s of chat %s failed", turn, chat_id)
            said = f"Something went wrong in the app ({type(exc).__name__}: {exc}). Try again."
            main.bus.publish(chat_id, {"type": "error", "message": said})
            return self._end(turn, config, "failed", said)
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
        asked = "\n".join(str(m.get("text") or m.get("content") or "") for m in messages if m["kind"] in ("user", "steer"))
        answer = next((m for m in reversed(messages) if m["role"] == "assistant"), {})
        calls = [{"name": c["function"]["name"], "arguments": c["function"]["arguments"]}
                 for m in messages if m["role"] == "assistant" for c in m.get("tool_calls") or []]
        if how == "done" and main._unnamed(chat_id):
            main._name(chat_id, turn)  # before "done": the page reloads the chat list as the answer ends
        main._sent.pop(turn, None)
        trace = main._traces.pop(turn, {})
        live = trace.pop("live", None)
        if live:  # stopped or failed in the middle of a model step: how far it got (the steps list has only whole ones)
            trace["stopped_in"] = {"step": live["step"], "seconds": round(time.monotonic() - live.get("started", 0), 1),
                                   "prompt_tokens": live["prompt_tokens"], "prompt_read": live["read"],
                                   "thinking_chars": live["thinking"], "text_chars": live["text"]}
        trace.update(how=how, error=error, seconds=round(time.time() - trace.get("started", time.time()), 2))
        if main.store.chat(chat_id) is not None:  # a chat deleted while its turn worked leaves no trace behind
            main.store.add_trace(chat_id, turn, trace)
        main._failed.pop(turn, None)
        main._snapshots.pop(turn, None)
        main.saver.delete_thread(config["configurable"]["thread_id"])
        self.active = None
        main.bus.publish(chat_id, {"type": "turn", "turn": turn, "state": how})  # the user's reply is done: say so first
        # then the turn goes into chat memory (search_knowledge in="chats") - an embedding on the search model, which
        # can wait behind an index filling in vectors (measured: the reply's "done" came ~50 s after its last word
        # when memory came first)
        if how == "done":
            _, index = main.open_workspace(main.store.chat(chat_id))
            if index is not None:
                remember_turn(index, chat_id, asked, str(answer.get("content") or ""), calls,
                              messages[0]["created"] if messages else None)


# ---------------------------------------------------------------- message shapes
def user_content(payload: dict) -> str:
    """A user's message as the model reads it: its local time first, then the words and any files sent with it."""
    content = f"{prompts.stamp()} {payload['text']}"
    if payload.get("attached"):
        content += f"\n[Files with this message: {', '.join(payload['attached'])}]"
    return content


def picture_message(pictures, by: str = "tools") -> dict:
    """Pictures a tool showed, as a user message right after the tool results (a tool message can't hold them) - or
    the pictures the user sent with a message (``by`` "user": they stay after the turn; the tools' become a line)."""
    names = ", ".join(p.label for p in pictures)
    said = f"[Shown by your tools: {names}]" if by == "tools" else f"[Pictures the user sent: {names}]"
    return {"role": "user", "by": by, "content": [{"type": "text", "text": said}, *[p.part() for p in pictures]]}


def _stopped() -> ToolResult:
    return ToolResult("stopped", {"note": "The user stopped the turn before this was done."})


def _page_changed(call: dict) -> str | None:
    """The page (.html) a write or edit call changes, as registry.page_key names it."""
    if call["function"]["name"] not in ("write", "edit"):
        return None
    path = (_arguments(call["function"]["arguments"]) or {}).get("path")
    key = registry.page_key(path)
    return key if key.endswith((".html", ".htm")) else None


def _arguments(raw: str) -> dict | None:
    try:
        value = json.loads(raw) if raw and raw.strip() else {}
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def system_prompt(memory: str) -> list[dict]:
    return [{"role": "system", "content": prompts.MAIN.format(
        name=settings.assistant_name, user=settings.user_name or "the user", steps=MAX_ROUNDS, agent_md=memory)}]


def _agent_md(ws) -> str:
    """agent.md's whole text, as it is in the file - so an edit can quote it exactly (v1 measured it)."""
    try:
        return ws.read_bytes(AGENT_FILE).decode("utf-8", errors="replace").strip() or files.AGENT_TEMPLATE.strip()
    except Exception:  # noqa: BLE001 - no agent.md (a project made outside the app)
        return files.AGENT_TEMPLATE.strip()


def _since(store, chat_id: str, window: dict) -> str | None:
    """When the turns still in view begin: search leaves this chat's turns from then on out (they're in front)."""
    dropped = int((window or {}).get("dropped", 0))
    starts = [m for m in store.messages(chat_id, sent_only=True) if m["kind"] == "user"]
    return starts[dropped]["created"] if dropped < len(starts) else None
