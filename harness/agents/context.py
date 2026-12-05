# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Context engineering: what each model call sees, and how a long conversation fits a slot.

Sizes are counted, never guessed: the server renders the prompt with the model's own template and tokenizes it
(model.count_tokens). The cap is the smaller of WINDOW and the slot less the reply's room (16,384) - a reply is never
squeezed; the prompt is. WINDOW, not the whole slot: writing slows as the prompt grows (measured on Qwen 4: 48 tokens/s
on a short prompt, 39.4 at 16k, 27.4 at 68k), and a full re-read after a cut costs about a second per 1,000 tokens -
so on the one 168k slot the prompt stops at 90k, and everything past it goes to the reply's room (thinking at Max).

While the prompt fits, nothing changes: the conversation is append-only, so the server's prompt cache reuses it.
When it passes the cap, the ladder (05-limits-tools-thinking.md, R3) removes what is worth least, in order:

    1. thinking from earlier turns            (Qwen 4's template keeps it all by default)
    2. earlier tool results -> a short stub    (the file or page still has them: read it again)
    3. earlier long call arguments -> cut      (a written file's whole text: the file has it)
    4. the oldest whole turns, down to 75% of the cap

Each step is sticky - the cut stays where it is (the chat's ``window``) until the prompt outgrows the cap again - so
the prompt's beginning stays the same for many turns and the cache keeps working. A turn that alone outgrows the
cap (a long job) shortens its own older results, newest kept whole. Dropped turns stay findable:
every turn is indexed (search_knowledge in="chats"). Pictures: the newest PICTURES stay attached.

How much to cut is found by binary search over exact counts (a few calls, only when the cap is passed).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass

REPLY_ROOM = 16_384
WINDOW = 90_000       # the prompt's cap in tokens, whatever the slot (see above)
HEADROOM = 0.25
PICTURES = 6
STUB_RESULT = 1_000   # characters an earlier result keeps
STUB_ARG = 400        # characters an earlier long argument keeps
KEEP_WHOLE = 2        # inside one turn, the newest results kept whole

Count = Callable[[list[dict]], int]


@dataclass
class Window:
    """The sticky cut of one conversation (kept on the chat)."""
    leaned: int = 0    # turns from the start with rungs 1-3 applied
    dropped: int = 0   # turns from the start dropped (rung 4)
    inner: int = 0     # inside the current turn: older results shortened

    @classmethod
    def load(cls, data: dict | None) -> Window:
        return cls(**{k: int(v) for k, v in (data or {}).items() if k in cls.__dataclass_fields__})

    def dump(self) -> dict:
        return asdict(self)


def cap(slot_tokens: int) -> int:
    return min(WINDOW, slot_tokens - REPLY_ROOM)


def turn_starts(messages: list[dict]) -> list[int]:
    """Where each turn begins: a message from the user (not one sent while a turn ran - kind steer - nor the app's)."""
    return [i for i, m in enumerate(messages) if m.get("kind", "user" if m["role"] == "user" else "") == "user"
            and m["role"] == "user"]


def fit(system: list[dict], messages: list[dict], limit: int, count: Count, window: Window) -> tuple[list[dict], Window]:
    """The messages to send (system first) and the window to keep. ``messages``: the conversation, its last turn the
    current one."""
    starts = turn_starts(messages) or [0]
    current = len(starts) - 1
    w = Window(min(window.leaned, current), min(window.dropped, current), window.inner)

    def build(leaned: int, dropped: int, inner: int) -> list[dict]:
        out = []
        for t in range(dropped, len(starts)):
            end = starts[t + 1] if t + 1 < len(starts) else len(messages)
            part = messages[starts[t]:end] if t > 0 else messages[:end]
            if t < leaned:
                part = [lean(m) for m in part]
            elif t == current and inner:
                part = shorten_inside(part, inner)
            out += part
        return system + fewer_pictures(out)

    sent = build(w.leaned, w.dropped, w.inner)
    if count(sent) <= limit:
        return sent, w
    # rungs 1-3: every earlier turn leaned
    w.leaned = current
    sent = build(w.leaned, w.dropped, w.inner)
    if count(sent) <= limit:
        return sent, w
    # rung 4: the fewest oldest turns dropped to bring it to 75% of the cap
    target = int(limit * (1 - HEADROOM))
    if w.dropped < current:
        w.dropped = _fewest(w.dropped + 1, current, lambda n: count(build(w.leaned, n, w.inner)) <= target)
        sent = build(w.leaned, w.dropped, w.inner)
        if count(sent) <= limit:
            return sent, w
    # the current turn alone is too big: its older results shortened, the newest kept whole
    results = sum(1 for m in messages[starts[current]:] if m["role"] == "tool") - KEEP_WHOLE
    if results > w.inner:
        w.inner = _fewest(w.inner + 1, results, lambda n: count(build(w.leaned, w.dropped, n)) <= target)
        sent = build(w.leaned, w.dropped, w.inner)
    return sent, w


def lean(m: dict) -> dict:
    """An earlier turn's message with rungs 1-3 applied."""
    m = {k: v for k, v in m.items() if k != "reasoning_content"}
    if m["role"] == "tool" and len(str(m.get("content") or "")) > STUB_RESULT:
        m["content"] = str(m["content"])[:STUB_RESULT] + " ... [an earlier result, shortened: read the file or page again]"
    elif m["role"] == "assistant" and m.get("tool_calls"):
        m["tool_calls"] = [_short_call(c) for c in m["tool_calls"]]
    elif m.get("kind") == "picture":
        m = {**m, "content": _picture_text(m) + " [no longer shown: read it again to see it]"}
    return m


def shorten_inside(part: list[dict], n: int) -> list[dict]:
    """The current turn with its n oldest tool results shortened, and thinking kept only on its latest steps."""
    positions = [i for i, m in enumerate(part) if m["role"] == "tool"][:n]
    steps = [i for i, m in enumerate(part) if m["role"] == "assistant"]
    old_steps = set(steps[:-KEEP_WHOLE]) if n else set()
    out = []
    for i, m in enumerate(part):
        if i in positions and len(str(m.get("content") or "")) > STUB_RESULT:
            m = {**m, "content": str(m["content"])[:STUB_RESULT] + " ... [shortened to save room]"}
        elif i in old_steps:
            m = {k: v for k, v in m.items() if k != "reasoning_content"}
            if m.get("tool_calls"):
                m["tool_calls"] = [_short_call(c) for c in m["tool_calls"]]
        out.append(m)
    return out


def fewer_pictures(messages: list[dict], keep: int = PICTURES) -> list[dict]:
    """Only the newest ``keep`` pictures stay attached (each ~300-520 tokens); older ones become a line."""
    seen, out = 0, list(messages)
    for i in range(len(out) - 1, -1, -1):
        content = out[i].get("content")
        if not isinstance(content, list):
            continue
        n = sum(1 for p in content if isinstance(p, dict) and p.get("type") == "image_url")
        if n and seen + n > keep:
            out[i] = {**out[i], "content": _picture_text(out[i]) + " [no longer shown: read it again to see it]"}
        seen += n
    return out


def _picture_text(m: dict) -> str:
    content = m.get("content")
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return str(content or "")


def _short_call(call: dict) -> dict:
    fn = call.get("function") or {}
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        return call
    if not isinstance(args, dict) or not any(isinstance(v, str) and len(v) > STUB_ARG * 2 for v in args.values()):
        return call
    args = {k: (v[:STUB_ARG] + " ... [shortened: the file has the whole text]"
                if isinstance(v, str) and len(v) > STUB_ARG * 2 else v) for k, v in args.items()}
    return {**call, "function": {**fn, "arguments": json.dumps(args, ensure_ascii=False)}}


def _fewest(low: int, high: int, fits: Callable[[int], bool]) -> int:
    """The smallest n in [low, high] with fits(n) (fits only gets truer as n grows); high when none does."""
    if low > high or not fits(high):
        return max(low, high)
    while low < high:
        mid = (low + high) // 2
        if fits(mid):
            high = mid
        else:
            low = mid + 1
    return low
