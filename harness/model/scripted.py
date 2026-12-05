# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A scripted model for tests: the same interface as ModelClient, with replies given in advance - so the agents,
the protocol and the tools are tested without the model (CI has none)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable

from .client import Cancelled, EventCallback, Reply, ToolCall, Usage, estimate_tokens
from .levels import DEFAULT, Level

Step = Reply | str | dict | Callable[[list[dict]], "Reply | str | dict"]


def call(name: str, **arguments) -> dict:
    """A scripted tool call: call("read", path="a.txt")."""
    return {"call": name, "arguments": arguments}


def to_reply(step, messages: list[dict], n: int) -> Reply:
    """A reply from a script step: text, one call ({"call", "arguments"}), several ({"calls": [...]}), a Reply,
    or a function of the messages that returns one of those."""
    if callable(step) and not isinstance(step, Reply):
        step = step(messages)
    if isinstance(step, Reply):
        return step
    if isinstance(step, str):
        return Reply(text=step, usage=Usage(output_tokens=len(step) // 4))
    calls = step.get("calls") or ([step] if "call" in step else [])
    tool_calls = [ToolCall(f"call_{n}_{i}", c["call"], json.dumps(c.get("arguments", {})))
                  for i, c in enumerate(calls)]
    return Reply(text=step.get("text", ""), thinking=step.get("thinking", ""), tool_calls=tool_calls,
                 finish="tool_calls" if tool_calls else "stop")


class ScriptedModel:
    def __init__(self, steps: list[Step] | None = None, slot_tokens: int = 84_224,
                 cancel: threading.Event | None = None):
        self.steps = list(steps or [])
        self.requests: list[dict] = []  # what each call was sent
        self.cancel = cancel
        self._slot_tokens = slot_tokens
        self.slot = None
        self.names_chats = False  # its replies are the script's: no extra call to name a chat (a test sets it on)

    @property
    def slot_tokens(self) -> int:
        return self._slot_tokens

    def health(self) -> tuple[str, str]:
        return "ready", "scripted"

    def props(self) -> dict:
        return {"default_generation_settings": {"n_ctx": self._slot_tokens}, "model_path": "scripted.gguf"}

    def count_tokens(self, messages: list[dict], tools: list[dict] | None = None, level: Level = DEFAULT) -> int:
        return estimate_tokens(messages, tools)

    def complete(self, messages: list[dict], tools: list[dict] | None = None, level: Level = DEFAULT, *,
                 on_event: EventCallback | None = None, prompt_tokens: int | None = None,
                 tool_choice: str = "auto", max_tokens: int | None = None, think: bool = True) -> Reply:
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools, "level": level,
                              "tool_choice": tool_choice})
        if not self.steps:
            raise AssertionError("the script has no reply left for this call")
        reply = to_reply(self.steps.pop(0), messages, len(self.requests))
        if on_event and reply.text:
            on_event("text", {"text": reply.text})
        return reply
