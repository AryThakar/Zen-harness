# SPDX-License-Identifier: Apache-2.0
"""Context engineering: what each model call sees, and how a long conversation fits a slot.

Sizes are counted, never guessed: the server renders the prompt with the model's own template and tokenizes it
(model.count_tokens). The cap is the smaller of WINDOW and the slot less the reply's room (16,384) - a reply is never
squeezed; the prompt is. WINDOW, not the whole slot: writing slows as the prompt grows (the speed eval, 2026-12-06:
38 tokens/s at 4k, 28 at 64k, 24 at 90k - evals/results/speed-20261206-2144.md), and a full re-read after a cut costs
about a second per 1,000 tokens - so on the one 168k slot the prompt stops at 90k, and everything past it goes to the
reply's room (thinking at Max).

After the turn, its bulk goes - once, when the next turn starts (v1 measured why: a 15-turn chat carried two whole
games and a 747-line program, 57k of its 64k tokens, and every cut then re-read 41k tokens, 58 s for one step):

    1. its thinking                            (Qwen 4's template keeps every turn's by default)
    2. its tool results -> their first STUB_RESULT characters   (the file or page still has them: read it again)
    3. its long call arguments -> cut          (a written file's whole text: the file has it)

So the prompt changes only at the turn just ended - the server re-reads that much, never the whole chat. Its answer
and the user's words stay whole. Then, only when the prompt passes the cap:

    4. the oldest whole turns, down to 75% of the cap - sticky (the chat's ``window``): the cut stays where it is until
       the prompt outgrows the cap again, so the prompt's beginning stays the same for many turns and the cache works

A turn that alone outgrows the cap (a long job) shortens its own older results, newest kept whole. Dropped turns stay
findable: every turn is indexed (search_knowledge in="chats"), and the turn's message says how many left (notes.py).
Pictures: the newest PICTURES stay attached, whichever turn they are in.

How much to cut is found by binary search over exact counts (a few calls, only when the cap is passed).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace

REPLY_ROOM = 16_384
WINDOW = 90_000       # the prompt's cap in tokens, whatever the slot (see above)
HEADROOM = 0.25
PICTURES = 6
STUB_RESULT = 3_000   # characters an earlier turn's tool result keeps
STUB_ARG = 400        # characters an earlier long argument keeps
KEEP_WHOLE = 2        # inside one turn, the newest results kept whole

Count = Callable[[list[dict]], int]


@dataclass
class Window:
    """The sticky cut of one conversation (kept on the chat)."""
    leaned: int = 0    # turns from the start with their bulk gone (1-3): every turn before the current one
    dropped: int = 0   # turns from the start dropped (rung 4)
    inner: int = 0     # inside the current turn: older results shortened
    # agent.md as the system prompt carries it: the text when the conversation began, renewed only at a cut - a
    # change in between rides on the next message (measured 2026-12-05: one line saved to agent.md changed the system
    # prompt and the server read the whole 31,613-token chat again, 62 s)
    memory: str = ""
    memory_seen: str = ""  # its latest text the model was shown (the system prompt's, or a note's)

    @classmethod
    def load(cls, data: dict | None) -> Window:
        fields = cls.__dataclass_fields__
        return cls(**{k: type(fields[k].default)(v) for k, v in (data or {}).items() if k in fields})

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
    w = replace(window, leaned=min(window.leaned, current), dropped=min(window.dropped, current),
                # the shortening belongs to the turn it was made in - the one whose earlier turns are leaned (2026-12-22:
                # kept on, it cut every later turn's first results to 3,000 characters, however much room there was)
                inner=window.inner if window.leaned == current else 0)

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

    w.leaned = current  # 1-3: every turn before the current one, after it ended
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
    """An earlier turn's message without its bulk (1-3). Pictures the tools showed become a line - a page's try, a
    picture made or read: they were for that turn's work, and kept they pushed the user's own pictures out (measured
    2026-12-05: 8 tries of one page in a step, and the cap that followed rewrote the chat's first message - 41,000
    tokens read again, 125 s). Pictures the user sent stay: fewer_pictures keeps the newest."""
    m = {k: v for k, v in m.items() if k != "reasoning_content"}
    if m.get("kind") == "picture" and m.get("by", "tools") == "tools" and isinstance(m.get("content"), list):
        return {**m, "content": _picture_text(m) + " [an earlier turn's picture, no longer shown: read it again to see it]"}
    if m["role"] == "tool" and len(str(m.get("content") or "")) > STUB_RESULT:
        m["content"] = str(m["content"])[:STUB_RESULT] + " ... [an earlier result, shortened: read the file or page again]"
    elif m["role"] == "assistant" and m.get("tool_calls"):
        m["tool_calls"] = [_short_call(c) for c in m["tool_calls"]]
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
    """Only the newest ``keep`` pictures stay attached (each ~300-520 tokens); older ones become a line. A message
    with more than the room left keeps its newest (its last): before, 8 in one message dropped all 8 - and every
    picture before them."""
    seen, out = 0, list(messages)
    for i in range(len(out) - 1, -1, -1):
        content = out[i].get("content")
        if not isinstance(content, list):
            continue
        shown = [j for j, p in enumerate(content) if isinstance(p, dict) and p.get("type") == "image_url"]
        room = max(0, keep - seen)
        if len(shown) > room:
            gone = set(shown[:len(shown) - room])
            parts = [p for j, p in enumerate(content) if j not in gone]
            note = {"type": "text", "text": f"[{len(gone)} older picture{'s' if len(gone) > 1 else ''} here no longer "
                                            "shown: read again to see]"}
            out[i] = ({**out[i], "content": [*parts, note]} if room else
                      {**out[i], "content": _picture_text(out[i]) + " [no longer shown: read it again to see it]"})
        seen += len(shown)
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
