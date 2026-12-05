# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What the app adds to the user's messages, so the model never has to ask for it - and the prompt cache still holds.

Nothing here goes in the system prompt (v1 measured it: a minute that changed early in the prompt made llama.cpp read
5,673 of 5,878 tokens again). It rides on the user's messages, append-only, and is stored with them, so an earlier
message never changes and the cached prompt matches up to the newest one.

    the workspace   the chat's first message: the newest files, one line each; later messages only what changed
                    since the one before (+ added, ~ changed, - removed) - most carry nothing
    after a cut     when the window drops old turns (context.py), the turn's own message gets: how many turns are
                    out of view and when the chat began (search_knowledge in="chats" still finds them), the user's
                    standing instructions from those turns ("always ...", "from now on ..."), and the workspace now

    agent.md        changed since the model last saw it (the system prompt keeps the text from the window's start,
                    so the cache holds): its whole text now, once

Scratch files (work/) aren't listed: they are the agent's drafts; nor is agent.md: it has its own note. A small model
copies such notes into its reply (v1: "[Workspace now: ..." at the end of an answer, and the time stamp at its start):
without_notes takes them out.
"""

from __future__ import annotations

import re

from harness.tools.workspace import AGENT_FILE, WORK

NEWEST = 10          # files a workspace note lists (read '' lists all)
MAX_STANDING = 5     # standing instructions carried past a cut, the newest
STANDING_CHARS = 200
STANDING = re.compile(r"\b(always|never(?! mind)|from now on|every time|whenever|each time|don'?t ever|do not ever|"
                      r"in (?:all|every) (?:future )?(?:answers?|repl(?:y|ies)|responses?))\b", re.I)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
STAMP = re.compile(r"^\[[A-Z][a-z]{2} \d{2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2}(?: UTC[+-]\d{2}:\d{2})?\]")
NOTE = re.compile(r"\[(?:Workspace now:|Workspace changes since the last message:|The user's standing instructions|"
                  r"\d+ earlier turns? of this chat|Files with this message:|"
                  r"Pinned files and files with this message|agent\.md was changed).*?\](?=[ \t]*(?:\n|$))\s*", re.S)


def seen(ws) -> dict[str, str]:
    """What the workspace holds, as a message records it (never sent): path -> content hash."""
    return {p: ws.entry(p).get("sha", "") for p in ws.paths()
            if not p.casefold().startswith(WORK + "/") and p.casefold() != AGENT_FILE}


def workspace_note(ws, before: dict | None) -> tuple[str, dict]:
    """(the note for the newest message - '' when nothing changed; what it reflects). ``before``: what the message
    before reflected; None for a full view (the chat's first message, or after a cut)."""
    now = seen(ws)
    if before is None:
        if not now:
            return "[Workspace now: empty - no files yet]", now
        newest = sorted(now, key=lambda p: ws.entry(p).get("updated", ""), reverse=True)
        more = f"\n({len(now) - NEWEST} more: read '' lists them all)" if len(now) > NEWEST else ""
        return "[Workspace now:\n" + "\n".join(ws.line(p) for p in newest[:NEWEST]) + more + "]", now
    changes = [f"+ {ws.line(p)}" for p in now if p not in before]
    changes += [f"~ {ws.line(p)}" for p in now if p in before and before[p] != now[p]]
    changes += [f"- {p} (removed)" for p in before if p not in now]
    return ("[Workspace changes since the last message:\n" + "\n".join(changes) + "]" if changes else ""), now


def memory_note(text: str) -> str:
    """agent.md's new text, for the first message after it changed (the user's edit, or the agent's own)."""
    return f"[agent.md was changed since you last saw it - its text now:\n{text}]"


def cut_note(ws, dropped: list[dict], turns: int, started: str | None) -> tuple[str, dict]:
    """The note for the turn's message when ``turns`` earlier turns (their messages: ``dropped``) left the window."""
    began = f" This chat started {started}." if started else ""
    parts = [f"[{turns} earlier turn{'s' if turns > 1 else ''} of this chat {'are' if turns > 1 else 'is'} out of "
             f"view; search_knowledge in=\"chats\" finds {'them' if turns > 1 else 'it'}.{began}]"]
    standing = standing_instructions(dropped)
    if standing:
        parts.append("[The user's standing instructions from those turns: " + "; ".join(f'"{s}"' for s in standing)
                     + "]")
    note, now = workspace_note(ws, None)
    return "\n".join([*parts, note]), now


def standing_instructions(messages: list[dict]) -> list[str]:
    """The user's standing instructions ("always ...", "from now on ...") among these messages, the newest kept
    (Unsloth's instruction-pin idea, as v1 had it)."""
    found = []
    for m in messages:
        if m.get("kind") not in ("user", "steer"):
            continue
        # the sentences that hold the instruction, not the whole message (a long request around it isn't one)
        sentences = [" ".join(x.split()) for x in SENTENCE.split(str(m.get("text") or ""))]
        said = " ".join(x for x in sentences if x and STANDING.search(x))
        if said:
            found.append(said if len(said) <= STANDING_CHARS else said[:STANDING_CHARS] + " ...")
    return found[-MAX_STANDING:]


def started(messages: list[dict]) -> str | None:
    """When the chat began: its first message's time stamp."""
    first = next((m for m in messages if m.get("kind") == "user"), None)
    match = STAMP.match(str(first.get("content") or "")) if first else None
    return match.group(0).strip("[]") if match else None


def without_notes(text: str) -> str:
    """A reply without copies of the app's notes or of a time stamp at its start."""
    if "[" not in text:
        return text
    return NOTE.sub("", STAMP.sub("", text.lstrip(), count=1)).strip()
