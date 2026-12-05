# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The file tools: read, write, edit, delete. (download is a web tool: web.py.)

    read    one reader for everything: a file's text a page at a time (code with line numbers, a document with its
            [page N] markers), a folder's listing, a table's first lines, a picture shown to the model itself
    write   a new file, or a file's whole new text (the version before kept); .docx and .pptx built from Markdown
    edit    one exact passage replaced - or lines start..end, as read numbered them
    delete  a file, after the user's approval

A file the user brought (an upload, a download) is changed only after they approve it. agent.md is the project's
memory (at most AGENT_MD_CHARS), made the first time the project opens (v1's), in two parts: "Your instructions",
the user's - the agent follows them and code refuses any change to them - and "What Zen remembers", the agent's own,
changed without asking. Written code is checked without running it: Python must parse, a page's scripts must parse
(node --check) - the result says so, so a broken file is never called ready.
"""

from __future__ import annotations

import base64
import difflib
import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from . import documents
from .core import PAGE_CHARS, Picture, ToolError, needs_approval, ok
from .filetypes import BINARY, CODE, FROM_MARKDOWN, IMAGE, TABLE, is_document, suffix
from .workspace import AGENT_FILE, Workspace, clean_path

MAX_WRITE = 1_000_000
AGENT_MD_CHARS = 4_000
AGENT_USER = "## Your instructions"
AGENT_ZEN = "## What Zen remembers"
AGENT_TEMPLATE = (
    "# agent.md\n\n"
    f"{AGENT_USER}\n"
    "_Yours: Zen follows these in every chat of this project and never changes them - how you like answers, what to "
    "always or never do._\n\n"
    f"{AGENT_ZEN}\n"
    "_Zen's notes: facts about you and your work, and what you ask it to remember. You can edit them too._\n")
LIST_PAGE = 100
PICTURE_SIDE = 2_048  # bigger pictures are shrunk before sending: the server reads at most ~560 tokens of one
TABLE_ROWS = 50
SHOWN_AROUND = 2
GUTTER = re.compile(r"^\s*\d+\| ?", re.M)  # the line numbers read shows
PLACE = "It shows in the chat only where your reply places it: ![caption]({path})."


# ---------------------------------------------------------------- read
def read(ws: Workspace, path: str = "", start: int = 1, page: int | None = None):
    """``page``: a document's page (or slide) to start at - the coordinate search results and pinned files give."""
    start = max(1, int(start or 1))
    if str(path).strip() in ("", ".", "/") or _is_folder(ws, path):
        return _listing(ws, str(path).strip().strip("/").strip("."), start)
    path = ws.resolve(path)
    data = ws.read_bytes(path)
    ext = suffix(path)
    if ext in IMAGE:
        return _picture(path, data)
    if is_document(path) and ext not in (".txt", ".md", ".markdown"):
        from harness.rag.extract import DocumentError, extract, lines
        try:
            text_lines = lines(extract(path, data))
        except DocumentError as exc:
            if ext == ".pdf" and "No text found" in str(exc):
                return _scanned(path, data, start)
            raise ToolError(f"{path} can't be read: {exc}", invalid=False) from exc
        if page:
            start = _page_start(path, text_lines, int(page))
        return _page_lines(path, text_lines, start)
    if ext in (".xlsx", ".xlsm", ".xls", ".parquet"):
        return _sheet(ws, path)
    if ext in BINARY:
        return ok({"path": path, "note": f"{path} isn't text ({ext}). A script can open it: run_python."})
    text = data.decode("utf-8", errors="replace")
    numbered = ext in CODE
    return _page_lines(path, text.splitlines(), start, numbered)


def _page_start(path: str, text_lines: list[str], page: int) -> int:
    """The line where a document's page (or slide) begins."""
    marks = {f"[page {page}]", f"[slide {page}]"}
    at = next((n for n, line in enumerate(text_lines, start=1) if line in marks), None)
    if at is None:
        pages = sum(1 for line in text_lines if line.startswith(("[page ", "[slide ")))
        raise ToolError(f"{path} has no page {page}" + (f" (it has {pages})." if pages else " (it has no pages)."),
                        field="page")
    return at


def _is_folder(ws: Workspace, path: str) -> bool:
    p = str(path).strip().strip("/")
    return bool(p) and not ws.exists(p) and any(x.casefold().startswith(p.casefold() + "/") for x in ws.paths())


def _listing(ws: Workspace, folder: str, start: int):
    paths = ws.paths(folder)
    if not paths:
        return ok({"folder": folder or "/", "files": [], "note": "No files here yet."})
    shown = paths[start - 1:start - 1 + LIST_PAGE]
    out = {"folder": folder or "/", "count": len(paths), "files": [ws.line(p) for p in shown]}
    if start - 1 + LIST_PAGE < len(paths):
        out["next"] = f"read again with start={start + LIST_PAGE} for the rest"
    return ok(out)


def _page_lines(path: str, lines: list[str], start: int, numbered: bool = False):
    if not lines:
        return ok({"path": path, "text": "", "note": "The file is empty."})
    if start > len(lines):
        raise ToolError(f"{path} has {len(lines)} lines; start must be 1 to {len(lines)}.", field="start")
    width = len(str(len(lines)))
    shown, size, end = [], 0, start - 1
    for n in range(start, len(lines) + 1):
        line = f"{n:>{width}}| {lines[n - 1]}" if numbered else lines[n - 1]
        if shown and size + len(line) + 1 > PAGE_CHARS:
            break
        shown.append(line[:PAGE_CHARS])
        size, end = size + len(line) + 1, n
    out = {"path": path, "lines": f"{start}-{end} of {len(lines)}", "text": "\n".join(shown)}
    if end < len(lines):
        out["next"] = f"read again with start={end + 1} for the rest"
    return ok(out)


def _picture(path: str, data: bytes):
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            size = im.size
            if max(size) > PICTURE_SIDE or im.format not in ("PNG", "JPEG"):
                im = im.convert("RGB")
                im.thumbnail((PICTURE_SIDE, PICTURE_SIDE))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=90)
                data, mime = out.getvalue(), "image/jpeg"
            else:
                mime = "image/png" if im.format == "PNG" else "image/jpeg"
    except (OSError, ValueError) as exc:
        raise ToolError(f"{path} is not a readable picture.", invalid=False) from exc
    return ok({"path": path, "picture": f"{size[0]}x{size[1]}", "note": "The picture is shown to you below."},
              pictures=[Picture(mime, base64.b64encode(data).decode("ascii"), path)])


SCAN_PAGES = 3      # scanned pages shown a read (each a picture: ~500-1,500 tokens)
SCAN_SIDE = 1_600   # pixels on a scan's long side: small print stays legible


def _scanned(path: str, data: bytes, start: int):
    """A PDF with no text layer - pictures of pages, a scan: its pages are shown to the model, which reads them
    (Qwen 4 sees pictures). No hidden model call reads them at upload: the agent reads what it needs, when it needs
    it, and can write a transcript to make the document searchable."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    total = len(reader.pages)
    if start > total:
        raise ToolError(f"{path} has {total} pages; start is past the end.", field="start")
    pictures, shown = [], []
    for n in range(start, min(total, start + SCAN_PAGES - 1) + 1):
        try:
            images = list(reader.pages[n - 1].images)
        except Exception:  # noqa: BLE001 - a page whose picture can't be decoded is skipped, and said
            images = []
        if not images:
            continue
        with max(images, key=lambda im: len(im.data)).image as im:  # the scan: the page's largest picture
            page = im.convert("RGB")
            page.thumbnail((SCAN_SIDE, SCAN_SIDE))
            out = io.BytesIO()
            page.save(out, "JPEG", quality=85)
        pictures.append(Picture("image/jpeg", base64.b64encode(out.getvalue()).decode("ascii"), f"{path} page {n}"))
        shown.append(n)
    if not pictures:
        raise ToolError(f"{path} has no text and no page pictures to show: it can't be read.", invalid=False)
    result = {"path": path, "pages": total, "shown": f"pages {shown[0]}-{shown[-1]} of {total}",
              "note": ("A scanned PDF (pictures of pages, no text layer): the pages are shown to you below - read "
                       "them. Search can't find what is in it; to make it searchable, write what it says to a .md "
                       "file.")}
    if start + SCAN_PAGES <= total:
        result["next"] = f"read again with start={start + SCAN_PAGES} for the next pages"
    return ok(result, pictures=pictures)


def _sheet(ws: Workspace, path: str):
    import pandas as pd
    disk = ws.disk_path(path)
    try:
        frame = pd.read_parquet(disk) if suffix(path) == ".parquet" else pd.read_excel(disk)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"{path} can't be read as a table: {exc}", invalid=False) from exc
    return ok({"path": path, "rows": len(frame), "columns": {str(c): str(t) for c, t in frame.dtypes.items()},
               "first_rows": frame.head(TABLE_ROWS).to_string(max_colwidth=40)[:PAGE_CHARS],
               "note": "A script reads it all: run_python with pandas."})


# ---------------------------------------------------------------- write and edit
def write(ws: Workspace, path: str, content: str, try_it: bool = True):
    if content is None:
        raise ToolError("write needs content: the file's whole text.", field="content")
    if len(content) > MAX_WRITE:
        raise ToolError(f"content is longer than {MAX_WRITE:,} characters.", field="content")
    path = clean_path(path, strict=True)
    if not PurePosixPath(path).suffix:
        path += ".md"
    existing = ws.resolve(path) if ws.exists(path) else None
    target = existing or path
    data = render(ws, target, content)
    if is_agent_md(target):
        keeps_users_part(ws, content)
    elif existing and ws.by_user(existing):
        return needs_approval("write", f"Replace the text of your file {existing}?", path=existing, content=content)
    return save(ws, target, data, content, "replaced" if existing else "created", try_it)


def edit(ws: Workspace, path: str, new_text: str, old_text: str | None = None, start: int | None = None,
         end: int | None = None, try_it: bool = True):
    if new_text is None:
        raise ToolError("edit needs new_text: what replaces the passage ('' removes it).", field="new_text")
    path = ws.resolve(path)
    if suffix(path) in FROM_MARKDOWN or suffix(path) in BINARY or suffix(path) in IMAGE:
        raise ToolError(f"{path} isn't edited in place: write its whole new text with write.", field="path")
    text = ws.read_bytes(path).decode("utf-8", errors="replace")
    if old_text is None:
        if start is None or end is None:
            raise ToolError("edit needs old_text (the passage, exactly as in the file) - or start and end, the lines "
                            "to replace as read numbered them.", field="old_text")
        content, changed = _by_lines(path, text, int(start), int(end), new_text)
    else:
        content, changed = _by_passage(path, text, old_text, new_text), "1 passage"
    if is_agent_md(path):
        keeps_users_part(ws, content)
    elif ws.by_user(path):
        return needs_approval("write", f"Change your file {path} ({changed})?", path=path, content=content)
    result = save(ws, path, render(ws, path, content), content, f"edited ({changed})", try_it)
    if start is not None and old_text is None and result.ok:
        now = content.splitlines()
        last = int(start) - 1 + len(new_text.splitlines())
        lo, hi = max(1, int(start) - SHOWN_AROUND), min(len(now), max(last, int(start)) + SHOWN_AROUND)
        result.result["now"] = "\n".join(f"{i:>{len(str(hi))}}| {now[i - 1]}" for i in range(lo, hi + 1))
    return result


def _by_passage(path: str, text: str, old: str, new: str) -> str:
    if text.count(old) == 0 and all(GUTTER.match(ln) for ln in old.splitlines() if ln.strip()):
        old, new = GUTTER.sub("", old), GUTTER.sub("", new)  # copied from read, line numbers and all
    found = text.count(old)
    if found == 0:
        first = old.splitlines()[0] if old.strip() else old
        close = difflib.get_close_matches(first, text.splitlines(), n=3, cutoff=0.5)
        near = (" The closest lines: " + " | ".join(c.strip() for c in close) + ".") if close else ""
        raise ToolError(f"old_text is not in {path}: copy it exactly as it is in the file (read it), spaces and line "
                        f"breaks included - or give start and end, the lines to replace.{near}", field="old_text")
    if found > 1:
        raise ToolError(f"old_text is in {path} {found} times: give more of the lines around it, so it is found once.",
                        field="old_text")
    return text.replace(old, new, 1)


def _by_lines(path: str, text: str, start: int, end: int, new: str) -> tuple[str, str]:
    lines = text.splitlines(keepends=True)
    if not 1 <= start <= end <= len(lines):
        raise ToolError(f"start and end are lines of {path}: 1 to {len(lines)}, start not after end.", field="start")
    ending = "\n" if lines[end - 1].endswith("\n") else ""
    put = new if not new or new.endswith("\n") else new + ending
    return "".join(lines[:start - 1]) + put + "".join(lines[end:]), f"lines {start}-{end}"


def is_agent_md(path: str) -> bool:
    return str(path).replace("\\", "/").strip("/").casefold() == AGENT_FILE


def users_part(text: str) -> str:
    """agent.md's part the user keeps: all before "What Zen remembers" (all of it, when that heading is gone)."""
    return " ".join(text.split(AGENT_ZEN, 1)[0].split())


def keeps_users_part(ws: Workspace, content: str) -> None:
    """The agent changes agent.md only below "What Zen remembers": the user's instructions stay exactly theirs."""
    before = ws.read_bytes(AGENT_FILE).decode("utf-8", errors="replace") if ws.exists(AGENT_FILE) else AGENT_TEMPLATE
    if users_part(content) != users_part(before):
        raise ToolError(f"agent.md's '{AGENT_USER[3:]}' part is the user's: only they change it, in the file panel. "
                        f"Change only what is under '{AGENT_ZEN}' and keep everything above it exactly as it is - with "
                        f"edit, old_text a line of your part (or the heading '{AGENT_ZEN}' itself).", field="content")


def ensure_agent_md(ws: Workspace) -> None:
    """agent.md, made the first time a project opens (v1's agent_md.ensure) - in the drawer's Memory section. One from
    before the two parts gets them, its text kept as Zen's notes (the agent wrote it)."""
    if not ws.exists(AGENT_FILE):
        ws.put(AGENT_FILE, AGENT_TEMPLATE.encode("utf-8"), by="assistant")
        return
    text = ws.read_bytes(AGENT_FILE).decode("utf-8", errors="replace")
    if AGENT_ZEN not in text:
        kept = re.sub(r"^#[^\n]*\n", "", text.strip() + "\n").strip()
        ws.put(AGENT_FILE, (AGENT_TEMPLATE + (f"\n{kept}\n" if kept else "")).encode("utf-8"), by="assistant")


def render(ws: Workspace, path: str, content: str) -> bytes:
    """The bytes a file's text becomes: a Word or slide file built from Markdown, else the text itself."""
    ext = suffix(path)
    if path.casefold() == AGENT_FILE and len(content) > AGENT_MD_CHARS:
        raise ToolError(f"agent.md holds at most {AGENT_MD_CHARS:,} characters (it is in every prompt): keep standing "
                        "instructions and facts short; longer notes go in notes/ as ordinary files.", field="content")
    if ext in BINARY or ext in TABLE[2:]:
        raise ToolError(f"A {ext} file isn't text, so it can't be written here. Write .md, .txt, .csv, code, a page "
                        f"(.html), or .docx / .pptx (built from Markdown); a script makes a {ext} file.", field="path")
    if ext == ".docx":
        return documents.markdown_docx(content, _picture_for(ws))
    if ext == ".pptx":
        return documents.markdown_pptx(content, _picture_for(ws))
    return content.encode("utf-8")


def _picture_for(ws: Workspace):
    def find(ref: str):
        if ref.lower().endswith(".chart.json"):
            raise ToolError(f"{ref} is drawn by the page, not a picture: for a document, save the chart as a PNG with "
                            "matplotlib in run_python (plt.savefig) and place that.", field="content")
        if not ws.exists(ref) or suffix(ref) not in IMAGE:
            pictures = [p for p in ws.paths() if suffix(p) in IMAGE][-10:]
            raise ToolError(f"No picture {ref} in the workspace, so nothing was written. Pictures: "
                            f"{', '.join(pictures) or 'none'}.", field="content")
        return ws.disk_path(ref)
    return find


def save(ws: Workspace, path: str, data: bytes, content: str, action: str, try_it: bool = True):
    """Write through the workspace's one write path, then say what the user sees and whether code parses - and a
    page, tried in a browser, with its picture as it opens: once a step, after its last change (``try_it`` False
    for the ones before - measured 2026-12-05: 8 edits in one step were 8 tries, ~12 s each, and 8 pictures)."""
    path = ws.put(path, data, by="assistant")
    out = {"path": path, "bytes": len(data), "done": action}
    check = check_code(path, content)
    if check:
        out["check"] = check
    pictures = []
    if suffix(path) in (".html", ".htm") and not (check or "").startswith("broken"):
        if try_it:
            tried, pictures = try_page(path, content, preview_path(ws, path))
            out.update(tried)
        else:
            out["tried"] = "Not tried yet: your last change to this page in this step is tried, with its picture."
    if suffix(path) in (".html", ".htm") or suffix(path) in IMAGE:
        out["show"] = PLACE.format(path=path)
    return ok(out, files=[path], pictures=pictures)


def preview_path(ws: Workspace, path: str) -> Path:
    """Where a page's picture as it opened is kept (its card in the chat shows it)."""
    return ws.zen / "previews" / (re.sub(r"[^\w.-]+", "_", path) + ".png")


def try_page(path: str, content: str, keep: Path | None = None) -> tuple[dict, list[Picture]]:
    """A page tried in a headless browser (browser.try_page): opened, its controls clicked and keys pressed - its
    errors, a game that is over before any key, a canvas that draws nothing - and its picture as it opens, shown to
    the model, so it sees what it made. v1 measured why: a cup game whose script failed on line 478 was answered with
    "Here's your game!", and a racing game's Start button stayed hidden through three fixes."""
    from . import browser
    with tempfile.TemporaryDirectory() as tmp:
        shot = Path(tmp) / "page.png"
        tried = browser.try_page(content, shot)
        pictures = ([Picture("image/png", base64.b64encode(shot.read_bytes()).decode("ascii"), f"{path} as it opens")]
                    if shot.is_file() else [])
        if keep is not None and shot.is_file():
            keep.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shot, keep)
    if tried is None:
        return {"tried": "Not tried (no browser here): you haven't seen it run - don't say how it behaves."}, []
    if tried.get("errors"):
        last = (tried.get("clicked") or ["opening it"])[-1]
        return {"check": f"broken: {path} fails when used: {tried['errors'][0]} (tried in a browser, after '{last}'). "
                         "Fix it before saying it works."}, pictures
    if tried.get("over_at_start"):
        return {"check": f"broken: {path} shows '{tried['over_at_start']}' within three seconds of opening, before any "
                         "key or click: the game ends by itself before the player can start. Fix it before saying it "
                         "works."}, pictures
    if tried.get("flat"):
        return {"check": f"broken: {path} opens without errors, but its canvas ({tried['flat'][0]}) still shows one "
                         "flat colour after its controls were clicked and keys pressed: nothing is drawn on it. Fix it "
                         "before saying it works."}, pictures
    clicked = len(tried.get("clicked") or [])
    return {"tried": f"Tried in a browser: opened, {clicked} controls clicked and keys pressed, no errors. Its picture "
                     "as it opens is shown to you; how it plays beyond that is not known."}, pictures


def pictures_of(ws: Workspace, paths: list[str]) -> list[Picture]:
    """The pictures among these files (sent with a message), ready to show the model."""
    out = []
    for path in paths:
        if ws.exists(path) and suffix(path) in IMAGE:
            try:
                out += _picture(ws.resolve(path), ws.read_bytes(path)).pictures
            except ToolError:
                continue
    return out


def move(ws: Workspace, path: str, to: str):
    """A file moved or renamed - its content, versions and owner go with it."""
    real = ws.resolve(path)
    if real.casefold() == AGENT_FILE:
        raise ToolError("agent.md stays where it is: it is your memory, read from that path.", field="path")
    new = ws.move(real, clean_path(to, strict=True))
    return ok({"done": f"moved {real} to {new}", "path": new}, files=[new])


# ---------------------------------------------------------------- written code, checked without running it
SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
JS_TYPES = re.compile(r"""type\s*=\s*["']?(?:text/javascript|application/javascript|module)\b""", re.I)


def check_code(path: str, content: str) -> str | None:
    """Python that doesn't parse, or a page whose script doesn't (or loads one from the internet, which the chat's
    sealed frame never does) - in words the model acts on. None when it parses, or isn't code."""
    ext = suffix(path)
    if ext == ".py":
        try:
            compile(content, path, "exec")
        except SyntaxError as exc:
            return f"broken: {path} does not parse - {exc.msg} at line {exc.lineno}. Fix it before saying it works."
        return "Python parses (not run yet)."
    if ext not in (".html", ".htm"):
        return None
    for match in SCRIPT.finditer(content):
        attrs, code = match.group(1), match.group(2)
        if re.search(r"\bsrc\s*=", attrs, re.I):
            return (f"broken: {path} loads a script from a link, which never loads in the chat (no internet there): "
                    "put the code in the page itself.")
        if (re.search(r"\btype\s*=", attrs, re.I) and not JS_TYPES.search(attrs)) or not code.strip():
            continue
        problem = _node_check(code, "module" in attrs.lower())
        if problem:
            at = content[:match.start(2)].count("\n") + problem[1] if problem[1] else None
            return (f"broken: {path}'s script does not parse - {problem[0]}" + (f" (line {at})" if at else "")
                    + ". Nothing on the page works until it does: fix it before saying it is ready.")
    return None


def _node_check(code: str, module: bool) -> tuple[str, int | None] | None:
    node = shutil.which("node")
    if node is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / ("page.mjs" if module else "page.js")
        file.write_text(code, encoding="utf-8")
        try:
            done = subprocess.run([node, "--check", str(file)], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
    if done.returncode == 0:
        return None
    line = re.search(r":(\d+)\r?\n", done.stderr)
    error = next((ln.strip() for ln in done.stderr.splitlines() if re.match(r"\s*\w*Error\b", ln)), "a syntax error")
    return error, int(line.group(1)) if line else None


# ---------------------------------------------------------------- delete (approval first)
def delete(ws: Workspace, path: str):
    path = ws.resolve(path)
    if path.casefold() == AGENT_FILE:
        raise ToolError("agent.md is the standing memory: it can't be deleted (edit it instead).", field="path")
    return needs_approval("delete", f"Delete {path} ({ws.entry(path).get('bytes', 0):,} bytes)? Its versions go too.",
                          path=path)
