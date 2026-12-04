# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Long-term memory of conversations: every finished turn indexed, so a turn the rolling window dropped is still
found by search_knowledge(in="chats").

A turn is one unit - the user's words, the tools called (arguments cut short) and the answer - so a search returns
the question with its answer, not a fragment. Tool results are left out (large, and their numbers can be computed
again), and nothing is summarised by a model: what comes back is what was said.
"""

from __future__ import annotations

import json

from .chunking import _split_long
from .index import Passage, SearchIndex

CHAT = "chat"
MAX_ARGS = 300


def remember_turn(index: SearchIndex, chat_id: str, user: str, answer: str, calls: list[dict] | None = None,
                  when: str | None = None) -> None:
    """Index one finished turn. ``calls``: [{"name", "arguments"}]; search calls are left out, so what was found
    never feeds back into memory."""
    lines = [f"user: {user.strip()}"] if user.strip() else []
    for c in calls or []:
        if c.get("name") == "search_knowledge":
            continue
        args = c.get("arguments") if isinstance(c.get("arguments"), str) else json.dumps(c.get("arguments") or {},
                                                                                         ensure_ascii=False)
        lines.append(f"assistant called {c.get('name')}: " + (args if len(args) <= MAX_ARGS else args[:MAX_ARGS] + " ..."))
    if answer.strip():
        lines.append(f"assistant: {answer.strip()}")
    text = "\n".join(lines)
    if not text:
        return
    head = lines[0] if lines[0].startswith("user:") and len(text.split()) > 300 else None
    parts = _split_long(text) if len(text.split()) > 300 else [text]
    passages = [Passage(p if head is None or p.startswith("user:") else f"{head[:300]}\n...\n{p}") for p in parts]
    index.add(CHAT, chat_id, None, passages, meta=chat_id, created=when)
