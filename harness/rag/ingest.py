# SPDX-License-Identifier: Apache-2.0
"""Ingestion: the search index kept the same as the workspace, and pages read on the web added to it.

One sync for every way a file arrives or changes (an upload, a download, a write, a script's output): a new or
changed file is indexed, a deleted one removed. Each file is recorded with a stamp (size and modification time),
so an unchanged file costs nothing. What a file becomes in the index:

    document   PDF, Word, PowerPoint, text, Markdown: ~250-word passages with a 40-word overlap that never cross
               a page or a heading (chunking.py), each with its page and section
    code       blocks of CODE_LINES lines ("lines 41-80")
    picture    its name for keywords, and the picture itself for meaning (one vector space with text)
    table      its name, columns and a few example values - a question finds the table, a script reads it
    chart      a .chart.json: its title, kind and axes
    web        a page read with web_fetch, for WEB_DAYS days (old web text must not pass as current)
"""

from __future__ import annotations

import io
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from harness.tools import filetypes, tables
from harness.tools.textfile import text_of
from harness.tools.core import ToolError
from harness.tools.workspace import AGENT_FILE, WORK, Workspace, kind_of

from .chunking import _split_long, chunk
from .extract import DocumentError, extract
from .index import PICTURE, TABLE, WEB, Passage, SearchIndex

log = logging.getLogger(__name__)
DOCUMENT, CODE, CHART = "document", "code", "chart"
FILE_SOURCES = (DOCUMENT, CODE, CHART, PICTURE, TABLE)
CODE_LINES = 40
PICTURE_SIDE = 1024  # a picture is shrunk to this before it is embedded
WEB_DAYS = 30
TABLE_EXAMPLES, TABLE_TEXT_COLUMNS = 3, 8
TABLE_ROWS, TABLE_SHEETS = 200, 20  # rows read for the examples; an Excel file's sheets described
OUTLINE_KEPT = 60  # headings kept of a document's outline


def source_of(path: str) -> str | None:
    """Which kind of passage a file becomes, or None (not searchable: a binary file)."""
    if path.lower().endswith(".chart.json"):
        return CHART
    if kind_of(path) == "image":
        return PICTURE
    if kind_of(path) == "table":
        return TABLE
    if filetypes.is_document(path):
        return DOCUMENT
    if filetypes.is_code(path) or path.lower().endswith((".json", ".yaml", ".yml", ".toml", ".ini", ".xml")):
        return CODE
    return None


def sync(ws: Workspace, index: SearchIndex, progress=None, vectors: bool = True) -> int:
    """Bring the index in step with the workspace; returns how many files were (re)indexed. ``progress(path, done,
    total)`` is told before each file. Scratch files (work/) stay out: they are the agent's drafts, and they crowded
    the user's documents out of the results.

    Each file's text is stored first, without vectors - searchable by keywords at once - and the vectors come after
    (``vectors``: here, at the end; the indexer does it itself, a batch at a time). Before, a document was stored only
    once every passage had its vector (measured 2026-12-05: a 1,923-page PDF, 3,750 passages, was found by nothing
    for 19 minutes, and the agent read it with Python three times instead, 45-55 s each).

    One file never keeps the others out: a damaged one is marked and skipped until it changes, one that can't be opened
    now (another program holds it) is left for the next pass (2026-12-22: a broken Word file stopped every pass, and
    nothing sorted after it was found)."""
    expire_web(index)
    model = index.embedder.name if getattr(index.embedder, "images", False) else None
    current = {p: source_of(p) for p in ws.paths() if not scratch(p) and p.casefold() != AGENT_FILE}  # agent.md: always in view
    todo = []
    for source in FILE_SOURCES:
        have = index.stamps(source)
        mine = {p for p, s in current.items() if s == source}
        for ref in set(have) - mine:
            index.remove(source, ref)
        for path in sorted(mine):
            try:
                stat = ws.disk_path(path).stat()
            except OSError:
                continue
            stamp = f"{stat.st_size}:{stat.st_mtime_ns}"
            old = have.get(path)
            if old and old[0] == stamp and (source != PICTURE or model is None or old[1] == model):
                continue
            if ws.entry(path).get("meta", {}).get("unreadable") == stamp:
                continue  # a document that doesn't read: tried again only when it changes
            todo.append((path, source, stamp))
    for done, (path, source, stamp) in enumerate(todo):
        if progress:
            progress(path, done, len(todo))
        try:
            index_file(ws, index, path, source, stamp)
        except (OSError, ToolError) as exc:
            log.warning("%s is left for the next pass: %s", path, exc)
    if vectors:
        index.reindex()
    return len(todo)


def scratch(path: str) -> bool:
    return path.casefold().startswith(WORK + "/")


def index_file(ws: Workspace, index: SearchIndex, path: str, source: str, stamp: str) -> None:
    disk = ws.disk_path(path)
    try:
        content, facts = _content(path, source, disk)
    except OSError:
        raise  # not the file's fault: it can't be opened now
    except Exception as exc:  # noqa: BLE001 - what it holds can't be read: marked, and the others go on
        if not isinstance(exc, DocumentError):
            log.warning("%s can't be read into the index", path, exc_info=True)
        index.remove(source, path)
        ws.set_meta(path, unreadable=stamp)
        return
    if source == PICTURE:
        index.add_picture(path, path, path, content, stamp)
    else:
        index.replace(source, path, path, content, meta=stamp, embed=False)
    if facts:
        ws.set_meta(path, **facts)


def _content(path: str, source: str, disk: Path) -> tuple[list[Passage] | bytes, dict]:
    """(what the index keeps of a file - its passages, or a picture's bytes - and the facts kept on the file)."""
    if source == DOCUMENT:
        doc = extract(path, disk.read_bytes())
        passages = [Passage(c.text, c.page, c.section) for c in chunk(doc.blocks)]
        return passages, {"pages": doc.pages, "words": doc.words, "passages": len(passages), "outline": outline(doc.blocks)}
    if source == PICTURE:
        return _picture_bytes(disk), {}
    if source == CODE:
        return _code_passages(disk), {}
    return [Passage(_chart_text(path, disk) if source == CHART else _table_text(path, disk))], {}


def outline(blocks) -> list[list]:
    """A document's headings with the page each starts on - its coordinates, for a pinned file's view."""
    out, seen = [], set()
    for b in blocks:
        if b.section and b.section not in seen:
            seen.add(b.section)
            out.append([b.section, b.page])
            if len(out) == OUTLINE_KEPT:
                break
    return out


def remove(index: SearchIndex, path: str) -> None:
    """A deleted file's passages, gone at once (sync would also find it)."""
    source = source_of(path)
    if source:
        index.remove(source, path)


def index_webpage(index: SearchIndex, url: str, title: str, text: str) -> None:
    """A page read with web_fetch, searchable for WEB_DAYS days under its address (a later read replaces it)."""
    if not text.strip():
        return
    parts = _split_long(text) if len(text.split()) > 300 else [text]
    index.replace(WEB, url, title or url, [Passage(p) for p in parts], json.dumps({"url": url}))


def expire_web(index: SearchIndex, now: datetime | None = None) -> int:
    before = (now or datetime.now()) - timedelta(days=WEB_DAYS)
    return index.expire(WEB, before.isoformat(timespec="seconds"))


def _code_passages(path: Path) -> list[Passage]:
    lines = text_of(path.read_bytes()).splitlines()
    return [Passage("\n".join(lines[i:i + CODE_LINES]), section=f"lines {i + 1}-{min(i + CODE_LINES, len(lines))}")
            for i in range(0, len(lines), CODE_LINES)]


def _table_text(name: str, path: Path) -> str:
    """A table in the words a question would use: its name, its columns and a few values of its text columns - each
    sheet's, for an Excel file."""
    try:
        sheets = tables.sheets(path)
        if len(sheets) < 2:
            return "\n".join([f"{name}: a table.", *_columns_text(tables.read_table(path, TABLE_ROWS))])
        import pandas as pd
        lines = [f"{name}: a table with {len(sheets)} sheets."]
        for sheet, frame in pd.read_excel(path, sheet_name=sheets[:TABLE_SHEETS], nrows=TABLE_ROWS).items():
            lines += [f"Sheet '{sheet}'.", *_columns_text(frame)]
        return "\n".join(lines)
    except OSError:
        raise
    except Exception:  # noqa: BLE001 - an unreadable table is still found by its name
        return f"{name}: a table."


def _columns_text(frame) -> list[str]:
    header, body = [str(c) for c in frame.columns], frame.astype(object).where(frame.notna(), "").astype(str).values.tolist()
    if not header:
        return []
    lines = ["Columns: " + ", ".join(header[:80]) + (" ..." if len(header) > 80 else "") + "."]
    shown = []
    for i, column in enumerate(header):
        values = list(dict.fromkeys(r[i] for r in body if i < len(r) and r[i] and not _number(r[i])))[:TABLE_EXAMPLES]
        if values:
            shown.append(f"{column}: {', '.join(v[:40] for v in values)}")
        if len(shown) == TABLE_TEXT_COLUMNS:
            break
    if shown:
        lines.append("Examples - " + "; ".join(shown) + ".")
    return lines


def _chart_text(name: str, path: Path) -> str:
    try:
        spec = json.loads(path.read_text("utf-8"))
    except ValueError:
        return name
    if not isinstance(spec, dict):
        return name
    parts = [str(spec.get("title") or name), f"a {spec.get('chart', '')} chart"]
    parts += [str(spec[k]) for k in ("x_label", "y_label") if spec.get(k)]
    groups = [str(s.get("name")) for s in spec.get("series") or [] if isinstance(s, dict) and s.get("name")]
    if groups:
        parts.append("groups: " + ", ".join(groups[:12]))
    return ". ".join(parts)


def _picture_bytes(path: Path) -> bytes:
    """A PNG the embedding server reads (not WebP), no larger than PICTURE_SIDE on its long side."""
    from PIL import Image
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((PICTURE_SIDE, PICTURE_SIDE))
            out = io.BytesIO()
            im.save(out, "PNG")
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return path.read_bytes()  # (raises again when the file itself can't be opened)


def _number(text: str) -> bool:
    try:
        float(text.replace(",", "").strip())
        return True
    except ValueError:
        return False
