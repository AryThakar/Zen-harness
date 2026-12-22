# SPDX-License-Identifier: Apache-2.0
"""The workspace: one folder of real files, where a file's path is its only name - for the user, the agent, a
script (its working folder) and the search index.

    files/                  every file at its path: 'sales.csv', 'charts/revenue.chart.json', 'work/fit.py'
    .zen/registry.json      per path: who brought it (user | assistant), size, hash, times, small facts
    .zen/versions/<name>/   the last VERSIONS_KEPT versions of a file, kept before each change (version_dir: one
                            folder per path, never shared)

One write path: put() - and adopt(), for a file a script wrote in place - is the only way a file arrives or changes.
It writes atomically and keeps the version before a change; the same bytes again change nothing and keep no version
(a re-run that rewrites its outputs as they were would push real versions out). Everything else reads.

Conventions: scratch work in ``work/``, results at the top level. Files the user brought - uploads, downloads they
approved - change only with their approval; agent.md is the standing memory. Those are read-only on disk too, so a
script's native library (DuckDB, Polars, OpenCV - code the sandbox's audit hook can't see) can't write over them
either: measured 2026-12-06, DuckDB's COPY and Polars' write_csv replaced a user's file with no refusal.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import os
import re
import shutil
import stat
import threading
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

from rapidfuzz import fuzz, process

from .core import ToolError
from .filetypes import IMAGE, IMAGE_FORMATS, TABLE

FILES, ZEN = "files", ".zen"
AGENT_FILE = "agent.md"
WORK = "work"
VERSIONS_KEPT = 10
MOVES_KEPT = 5  # a moved file's old names kept on it
MAX_PATH = 150
REPLACE_TRIES = 5
BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')  # not allowed in a Windows file name
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
PATH_RULE = ("a path inside the workspace, like 'report.md' or 'charts/sales.png' - no '..', no part starting "
             "with '.', none of < > : \" | ? *")


def _locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            try:
                return method(self, *args, **kwargs)
            except PermissionError as exc:  # Windows: a file another program has open can't be replaced or deleted
                name = next((Path(f).name for f in (exc.filename, exc.filename2) if f and not str(f).endswith(".part")), "The file")
                raise ToolError(f"{name} is open in another program (Excel or Word, for example), so it can't be "
                                "changed: close it there, then try again.", invalid=False) from exc
    return wrapper


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.files = self.root / FILES
        self.zen = self.root / ZEN
        for d in (self.files, self.zen / "versions"):
            d.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._registry = self.zen / "registry.json"
        self._reg: dict[str, dict] = json.loads(self._registry.read_text("utf-8")) if self._registry.exists() else {}
        self._settle()

    # ------------------------------------------------------------------ the one write path
    @_locked
    def put(self, path: str, data: bytes, *, by: str = "assistant", strict: bool = True, unique: bool = False,
            meta: dict | None = None) -> str:
        """Write a file - new, or a new version of the file at that path (the old one kept) - and register it;
        returns its path. ``strict``: the path came from the model, so a bad one is refused with the rule rather
        than tidied. ``unique``: an upload whose name is taken gets 'name (2).ext' (identical content: that
        file)."""
        path = clean_path(path, strict=strict)
        sha = hashlib.sha256(data).hexdigest()
        if unique:
            same = next((p for p, e in self._reg.items() if e.get("sha") == sha), None)
            if same:
                return same
            path = self._free(path)
        known = self._key(path)
        if known and self._reg[known].get("sha") == sha and (self.files / known).exists():
            if meta:  # the same bytes again: nothing to write, no version to keep - only new facts
                self._reg[known]["meta"] = {**self._reg[known].get("meta", {}), **meta}
                self._save()
            return known
        info = image_info(data, path) if kind_of(path) == "image" else {}
        target = self.files / (known or path)
        if known:
            self._keep_version(known)
            path = known
        try:
            _write_atomic(target, data)
        except PermissionError:  # not changed: no version to keep, and as read-only as it was
            if known:
                self._drop_copy_of(known, target.read_bytes())
                self._lock_if_protected(known)
            raise
        entry = self._reg.get(path, {"by": by, "created": _now()})
        entry.update(sha=sha, bytes=len(data), updated=_now(), meta={**entry.get("meta", {}), **(meta or {}), **info})
        self._reg[path] = entry
        self._save()
        self._lock_if_protected(path)
        return path

    @_locked
    def adopt(self, path: str, *, by: str = "assistant") -> str:
        """Register a file a script wrote in the folder: a new one, or a new content of one already here (the
        sandbox kept its version before the script changed it)."""
        path = self._key(path) or clean_path(path, strict=False)
        data = (self.files / path).read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        entry = self._reg.get(path, {"by": by, "created": _now()})
        if entry.get("sha") == sha:  # rewritten as it was: the copy the sandbox kept before isn't a version
            self._drop_copy_of(path, data)
            return path
        meta = dict(entry.get("meta", {}))
        if kind_of(path) == "image":
            try:
                meta.update(image_info(data, path))
            except ToolError:
                pass  # not a readable picture: kept as a plain file
        entry.update(sha=sha, bytes=len(data), updated=_now(), meta=meta)
        self._reg[path] = entry
        self._save()
        self._prune(path)  # the sandbox keeps a version a run, outside this lock: the cap is kept here
        self._lock_if_protected(path)
        return path

    @_locked
    def delete(self, path: str) -> None:
        """Remove a file and its versions - only ever after the user approved it (the permission layer)."""
        path = self.resolve(path)
        if (self.files / path).exists():
            _writable(self.files / path)
        (self.files / path).unlink(missing_ok=True)  # the file first: one that can't go stays listed
        del self._reg[path]
        self._save()
        shutil.rmtree(self._versions(path), ignore_errors=True)

    @_locked
    def move(self, path: str, to: str) -> str:
        """A file moved or renamed: its content, versions, owner and facts go with it."""
        path = self.resolve(path)
        if self._key(to):
            raise ToolError(f"{to} is already a file: choose another name, or delete that one first.", field="to")
        (self.files / to).parent.mkdir(parents=True, exist_ok=True)
        (self.files / path).replace(self.files / to)
        old_versions = self._versions(path)
        if old_versions.exists():
            shutil.rmtree(self._versions(to), ignore_errors=True)  # a stale folder by that name would stop the move
            old_versions.replace(self._versions(to))
        moved = self._reg.pop(path)  # its old names go with it: an answer that linked the file finds it still
        self._reg[to] = {**moved, "updated": _now(), "was": [*(moved.get("was") or []), path][-MOVES_KEPT:]}
        self._save()
        return to

    @_locked
    def set_meta(self, path: str, **facts) -> None:
        """Small facts kept on a file (a document's pages and words, from indexing)."""
        e = self.entry(path)
        e["meta"] = {**e.get("meta", {}), **facts}
        self._save()

    # ------------------------------------------------------------------ reading
    def exists(self, path: str) -> bool:
        return self._key(path) is not None

    @_locked
    def now_at(self, path: str) -> str | None:
        """Where a file is now, by its path or one it had before a move (a pin, an old message's file); None: gone."""
        want = str(path).casefold()
        return self._key(path) or max((p for p, e in self._reg.items() if want in map(str.casefold, e.get("was") or [])),
                                      key=lambda p: self._reg[p].get("updated", ""), default=None)

    @_locked
    def entry(self, path: str) -> dict:
        key = self._key(path)
        if key is None:
            raise ToolError(f"There is no file '{path}'.")
        return self._reg[key]

    def disk_path(self, path: str) -> Path:
        """Where the file is on disk (for code that reads it; never shown to the model)."""
        return self.files / self.resolve(path)

    def read_bytes(self, path: str) -> bytes:
        return self.disk_path(path).read_bytes()

    def by_user(self, path: str) -> bool:
        return self.entry(path).get("by") == "user"

    @_locked
    def paths(self, folder: str = "") -> list[str]:
        """Every file's path (in a folder and below it), sorted."""
        prefix = folder.strip("/").casefold()
        return sorted(p for p in self._reg if not prefix or p.casefold().startswith(prefix + "/"))

    @_locked
    def protected(self) -> list[Path]:
        """Files a script may read but never change: the user's own, and agent.md."""
        return [self.files / p for p, e in self._reg.items() if e.get("by") == "user" or p.casefold() == AGENT_FILE]

    def line(self, path: str) -> str:
        """One line about a file: 'sales.csv: table, 120,431 bytes, yours'."""
        e = self.entry(path)
        meta = e.get("meta", {})
        kind = kind_of(path)
        if kind == "image" and meta.get("width"):
            what = f"picture {meta['width']}x{meta['height']}"
        elif meta.get("pages"):
            what = f"document, {meta['pages']} pages"
        elif meta.get("words"):
            what = f"document, {meta['words']:,} words"
        else:
            what = {"table": "table", "image": "picture"}.get(kind, "file")
        return f"{self._key(path)}: {what}, {e.get('bytes', 0):,} bytes" + (", yours" if e.get("by") == "user" else "")

    # ------------------------------------------------------------------ versions
    def versions(self, path: str, same: bool = False) -> list[dict]:
        """The file's earlier versions, newest first. ``same``: mark one that holds exactly what the file holds now
        ("same": True) - after a restore, the version brought back is one; restoring it would change nothing. Only a
        version of the same size is read to compare."""
        path = self.resolve(path)
        folder = self._versions(path)
        found = sorted(folder.iterdir(), reverse=True) if folder.exists() else []
        now = self.entry(path) if same else {}
        out = []
        for p in found:
            if not p.is_file():
                continue
            size = p.stat().st_size
            v = {"version": p.name, "saved": _saved(p.name), "bytes": size}
            if same and size == now.get("bytes") and hashlib.sha256(p.read_bytes()).hexdigest() == now.get("sha"):
                v["same"] = True
            out.append(v)
        return out

    def version(self, path: str, version: str) -> bytes:
        """An earlier version's content (the viewer's Versions shows it before a restore)."""
        source = self._versions(self.resolve(path)) / Path(version).name
        if not source.is_file():
            raise ToolError(f"No version {version} of {path}.")
        return source.read_bytes()

    @_locked
    def restore(self, path: str, version: str) -> str:
        path = self.resolve(path)
        source = self._versions(path) / Path(version).name
        if not source.is_file():
            raise ToolError(f"No version {version} of {path}.")
        return self.put(path, source.read_bytes(), strict=False)

    @_locked
    def keep_version(self, path: str) -> None:
        """Keep the file as it is now - a script is about to change it (the sandbox calls this)."""
        key = self._key(path)
        if key:
            self._keep_version(key)

    # ------------------------------------------------------------------ names: one resolver for every tool
    @_locked
    def resolve(self, ref: str) -> str:
        """The file meant: its path in any case, or its bare name when one file has it; else a ToolError with
        the closest paths, so a wrong name is fixed in one step."""
        text = " ".join(str(ref).split()).strip("'\"`").replace("\\", "/").strip().strip("/")
        key = self._key(text)
        if key:
            return key
        if "/" not in text:
            base = [p for p in self._reg if p.rsplit("/", 1)[-1].casefold() == text.casefold()]
            if len(base) == 1:
                return base[0]
        if not self._reg:
            raise ToolError(f"No file '{ref}': the workspace is empty.")
        close = [m for m, _, _ in process.extract(text, list(self._reg), scorer=fuzz.WRatio, limit=3, score_cutoff=60)]
        names = ", ".join(close or self.paths()[-8:])
        raise ToolError(f"No file '{ref}'. " + (f"Did you mean: {names}?" if close else f"Files here: {names}."))

    @_locked
    def _key(self, path: str) -> str | None:
        want = str(path).replace("\\", "/").strip().strip("/").casefold()
        return next((p for p in self._reg if p.casefold() == want), None)

    # ------------------------------------------------------------------ internals
    @_locked
    def _free(self, path: str) -> str:
        p, candidate, n = PurePosixPath(path), path, 1
        while self._key(candidate) or (self.files / candidate).exists():
            n += 1
            stem = f"{p.stem} ({n}){p.suffix}"
            candidate = stem if str(p.parent) in ("", ".") else f"{p.parent}/{stem}"
        return candidate

    def _versions(self, path: str) -> Path:
        return self.zen / "versions" / version_dir(path)

    def _keep_version(self, path: str) -> None:
        current = self.files / path
        if not current.exists():
            return
        folder = self._versions(path)
        folder.mkdir(parents=True, exist_ok=True)
        # copyfile, not copy2: a copy of a read-only file must not be read-only (it couldn't be pruned)
        shutil.copyfile(current, folder / f"{datetime.now():%Y%m%d-%H%M%S-%f}{current.suffix}")
        self._prune(path)

    def _prune(self, path: str) -> None:
        folder = self._versions(path)
        if folder.is_dir():
            for old in sorted(p for p in folder.iterdir() if p.is_file())[:-VERSIONS_KEPT]:
                old.unlink(missing_ok=True)

    def _drop_copy_of(self, path: str, data: bytes) -> None:
        """Take out the newest version when it holds these very bytes."""
        folder = self._versions(path)
        kept = sorted(p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []
        if kept and kept[-1].stat().st_size == len(data) and kept[-1].read_bytes() == data:
            kept[-1].unlink()

    def _lock_if_protected(self, path: str) -> None:
        """The user's files and agent.md: read-only on disk (put() lifts it for a change they approved)."""
        entry, file = self._reg.get(path) or {}, self.files / path
        if (entry.get("by") == "user" or path.casefold() == AGENT_FILE) and file.exists():
            os.chmod(file, file.stat().st_mode & ~(stat.S_IWRITE | stat.S_IWGRP | stat.S_IWOTH))

    def _settle(self) -> None:
        """A workspace from before 2026-12-06 brought up to date: its version folders under their new names (a path's
        '/' and ' ' both became '_', so 'a/b.csv', 'a b.csv' and 'a_b.csv' shared one), its protected files read-only."""
        for path in self._reg:
            old, new = self.zen / "versions" / re.sub(r"[^\w.-]+", "_", path), self._versions(path)
            if old.is_dir() and not new.exists():
                old.rename(new)
            self._lock_if_protected(path)

    @_locked
    def _save(self) -> None:
        tmp = self._registry.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._reg, indent=1, ensure_ascii=False), "utf-8")
        os.replace(tmp, self._registry)


# ---------------------------------------------------------------- paths and kinds
def clean_path(name: str, *, strict: bool) -> str:
    """A workspace path: '/' between parts, no '..', no part starting with '.', no character Windows forbids, no
    reserved device name. ``strict`` (a path from the model): refused with how to write one; else tidied."""
    raw = " ".join(str(name).replace("\\", "/").split()).strip().strip("/")
    parts = [p.strip() for p in raw.split("/") if p.strip() not in ("", ".")]
    bad = (not parts or any(p == ".." or p.startswith(".") or BAD_CHARS.search(p)
                            or PurePosixPath(p).stem.lower() in RESERVED for p in parts)
           or len("/".join(parts)) > MAX_PATH)
    if bad and strict:
        raise ToolError(f"path must be {PATH_RULE}.", field="path")
    if bad:
        parts = [BAD_CHARS.sub("-", p).lstrip(".") or "file" for p in parts if p != ".."] or ["file"]
        parts = [f"_{p}" if PurePosixPath(p).stem.lower() in RESERVED else p for p in parts]
        joined = "/".join(parts)
        if len(joined) > MAX_PATH:
            p = PurePosixPath(joined)
            joined = joined[:MAX_PATH - len(p.suffix)].rstrip() + p.suffix
        return joined
    return "/".join(parts)


def kind_of(path: str) -> str:
    suffix = PurePosixPath(str(path)).suffix.lower()
    return "table" if suffix in (*TABLE, ".parquet") else "image" if suffix in IMAGE else "file"


def image_info(data: bytes, name: str) -> dict:
    """{width, height, mime} of picture bytes; ToolError when they aren't a PNG, JPEG, WebP or GIF picture."""
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt, (width, height) = img.format, img.size
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ToolError(f"{name} is not a readable picture.", invalid=False) from exc
    if fmt not in IMAGE_FORMATS:
        raise ToolError(f"{name} is a {fmt} picture; pictures are kept as PNG, JPEG, WebP or GIF.", invalid=False)
    return {"width": width, "height": height, "mime": IMAGE_FORMATS[fmt][1]}


def version_dir(path: str) -> str:
    """A file's version folder: its path as one safe name, and a hash of the path - so no two files share a folder."""
    readable = re.sub(r"[^\w.-]+", "_", path)[:60]
    return f"{readable}-{hashlib.sha1(path.casefold().encode('utf-8')).hexdigest()[:10]}"


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.part")
    tmp.write_bytes(data)
    if target.exists():
        _writable(target)  # a read-only file (the user's) can't be replaced until it's writable
    for tries_left in range(REPLACE_TRIES - 1, -1, -1):
        try:
            return os.replace(tmp, target)
        except PermissionError:  # a virus scanner holds a new file for a moment; Excel holds one until it is closed
            if not tries_left:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)


def _writable(file: Path) -> None:
    os.chmod(file, file.stat().st_mode | stat.S_IWRITE)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _saved(version: str) -> str:
    try:
        return datetime.strptime(version[:22], "%Y%m%d-%H%M%S-%f").isoformat(timespec="seconds")
    except ValueError:
        return ""
