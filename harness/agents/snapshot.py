# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The snapshot: what the files the user pinned to the chat, or sent with this message (uploaded, or pointed at with
@), hold for the message being answered - retrieved fresh each turn and attached to that turn only (v1's design,
docs/history/REBUILD_PLAN.md 2.2, scaled to the one 168k slot).

For each file: what it is, its coordinates - a document's outline (its headings with their pages), a program's
functions with their lines, a table's columns - and the parts that match the user's message: a document's passages
(page, section), a program's lines, a table's matching rows. So the model talks about the file with it in view, and
knows where to read more (read with page= or start=), instead of searching blind.

It is never stored: the agent adds it to the turn's message while the prompt is built, and the next turn builds its
own - the history keeps only what the user said and which files they meant (like thinking, gone after the turn). It
is built once a turn, so every step of the turn sends the same prompt; the price is the cached prompt from that
message on, once a turn - the cost of a view that follows the conversation. Within BUDGET characters, shared by the
files.
"""

from __future__ import annotations

import json
import re

from harness.rag.index import STOPWORDS
from harness.tools.filetypes import is_code, is_document, suffix
from harness.tools.workspace import kind_of

BUDGET = 16_000   # characters, about 4,000 tokens (v1: 6,000 on a 16k slot)
PASSAGES = 5      # matching passages per document or program
ROWS = 8          # matching rows per table
OUTLINE = 30      # headings or functions listed
PASSAGE_CHARS = 1_200
DEF = re.compile(r"^[ \t]*(?:async[ \t]+)?(?:def|class|function)[ \t]+(\w+)", re.M)
HEAD = ("[Pinned files and files with this message - matched to this message by the app, for this turn only; read "
        "more with read (page= for a document's page, start= for a line):")


def build(ws, index, pinned: list[str], pointed: list[str], message: str) -> str:
    """The snapshot for this message ('' when no file is pinned or sent with it)."""
    paths = [p for p in dict.fromkeys([*pointed, *pinned]) if ws.exists(p)]
    if not paths:
        return ""
    share = max(1_200, BUDGET // len(paths))
    parts = [HEAD]
    for path in paths:
        why = "pinned" if path in pinned else "with this message"
        body = view(ws, index, path, message)
        block = f"- {ws.line(path)} ({why})" + ("\n" + body if body else "")
        parts.append(block if len(block) <= share else block[:share].rsplit(" ", 1)[0] + " ...")
    return "\n".join(parts) + "]"


def view(ws, index, path: str, message: str) -> str:
    kind = kind_of(path)
    if kind == "image":
        caption = (ws.entry(path).get("meta") or {}).get("caption")
        return f"  Shows: {caption}" if caption else "  A picture: read it to see it."
    if kind == "table":
        return _table(ws, path, message)
    if path.lower().endswith(".chart.json"):
        return ""  # its line says what it is; the page draws it
    if is_document(path):
        return _passages(index, "document", path, message, _outline(ws, path))
    if is_code(path):
        return _passages(index, "code", path, message, _functions(ws, path))
    return ""


def _outline(ws, path: str) -> str:
    """A document's headings with the pages they start on (kept when it was indexed: ingest.outline)."""
    heads = (ws.entry(path).get("meta") or {}).get("outline") or []
    out = [f"{h} (p.{page})" if page else str(h) for h, page in heads]
    shown = " · ".join(out[:OUTLINE]) + (f" · ... {len(out) - OUTLINE} more" if len(out) > OUTLINE else "")
    return f"  Outline: {shown}" if out else ""


def _functions(ws, path: str) -> str:
    """A program's functions and classes with their lines."""
    try:
        text = ws.read_bytes(path).decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return ""
    found = [(m.group(1), text.count("\n", 0, m.start()) + 1) for m in DEF.finditer(text)]
    total = text.count("\n") + 1
    shown = ", ".join(f"{n} (line {at})" for n, at in found[:OUTLINE])
    return f"  {total} lines" + (f"; defines {shown}" if found else "")


def _passages(index, source: str, path: str, message: str, head: str) -> str:
    """The passages of this file that match the message - or its start, when none does (a 'summarise this')."""
    if index is None:
        return head
    hits, _ = index.search(message, (source,), PASSAGES, refs=(path,))
    label = "Matching this message"
    if not hits:
        hits, label = index.first(source, path, 1), "Its start (nothing in it matched the message)"
    quoted = []
    for h in hits:
        where = ", ".join(x for x in (f"p.{h.page}" if h.page else "", f'"{h.section}"' if h.section else "") if x)
        text = " ".join(h.text.split())
        quoted.append(f"  - {where + ': ' if where else ''}{text[:PASSAGE_CHARS]}{' ...' if len(text) > PASSAGE_CHARS else ''}")
    return "\n".join(x for x in (head, f"  {label}:" if quoted else "", *quoted) if x)


def _table(ws, path: str, message: str) -> str:
    """A table's columns, and the rows that hold the message's words - or its first rows, when none does."""
    import pandas as pd
    disk = ws.disk_path(path)
    try:
        ext = suffix(path)
        if ext == ".parquet":
            df = pd.read_parquet(disk)
        elif ext in (".xlsx", ".xlsm", ".xls"):
            df = pd.read_excel(disk)
        else:
            df = pd.read_csv(disk, sep=None, engine="python", nrows=200_000)
    except Exception:  # noqa: BLE001 - an unreadable table still gets its line
        return ""
    columns = ", ".join(str(c) for c in df.columns[:60]) + (" ..." if len(df.columns) > 60 else "")
    words = [w for w in re.findall(r"\w+", message.casefold()) if w not in STOPWORDS and len(w) > 2]
    text = df.select_dtypes(include="object")
    hit = None
    if words and not text.empty:
        joined = text.fillna("").astype(str).agg(" ".join, axis=1).str.casefold()
        hit = joined.apply(lambda row: any(w in row for w in words))
    if hit is not None and hit.any():
        rows, label = df[hit.values].head(ROWS), f"Rows matching this message ({min(int(hit.sum()), ROWS)} shown of {int(hit.sum()):,})"
    else:
        rows, label = df.head(3), f"Its first rows (3 of {len(df):,})"
    shown = [" | ".join(f"{c}={_cell(v)}" for c, v in r.items()) for _, r in rows.iterrows()]
    # v1 measured why the label: shown 3 of 400 rows, the model answered "132 passengers survived" (145) with no tool
    return (f"  {len(df):,} rows; columns: {columns}\n  {label} - a sample to see what the table holds, not its "
            f"numbers: any count, total or average comes from run_python, which reads every row:\n"
            + "\n".join(f"  - {s}" for s in shown))


def _cell(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= 40 else text[:40] + "..."
