# SPDX-License-Identifier: Apache-2.0
"""The console: a Python file of the workspace run with the user at the keyboard (v1's console, REBUILD_PLAN 2.12) - a
game, a menu, a quiz. The program's output streams to the page as it is written; each line the user types goes to
its input(). The same sandbox as a run (sandbox.start: the audit hook, the clean environment, no internet), started by
the user from the file in the file panel.

A session ends when the program does, when the user stops it, or at a limit: MAX_SECONDS in all, IDLE_SECONDS with
nothing typed, MAX_PRINTED characters printed (a loop that never stops). One session per file at a time (starting it again ends the one before). What it wrote is registered
like a run's files, and the session as it went is kept on the file (meta "console"), so Zen can read it when asked
("what did I score?").
"""

from __future__ import annotations

import codecs
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field

from . import sandbox
from .core import ToolError
from .filetypes import suffix
from .textfile import text_of
from .workspace import Workspace

MAX_SECONDS = 15 * 60  # a session ends after this, typed or not
IDLE_SECONDS = 5 * 60  # ... or after this long with nothing typed
MAX_LINE = 2_000  # characters a typed line may have
MAX_PRINTED = 20_000_000  # characters a session may print: they are kept while it runs, for a page that reconnects
KEPT = 4_000  # characters of the session kept on the file (its end, when longer)
PROMPT = "› "  # how a typed line shows in the kept session


@dataclass
class Session:
    id: str
    ws: Workspace
    path: str
    code: str
    proc: subprocess.Popen | None = None
    before: dict = field(default_factory=dict)
    wall: float = 0.0
    started: float = 0.0
    typed_at: float = 0.0
    events: list[dict] = field(default_factory=list)  # out, err, in, end - in order; a page that reconnects replays them
    ended: dict | None = None
    printed: int = 0
    stopped: str | None = None  # why it ended before the program did (a Stop, a limit)
    _said: threading.Condition = field(default_factory=threading.Condition)

    # ------------------------------------------------------------- what the page calls
    def type(self, line: str) -> None:
        """One line the user typed, to the program's input()."""
        if self.ended or self.proc is None or self.proc.stdin is None:
            raise ToolError("The program has ended; start it again to type more.", invalid=False)
        line = str(line).replace("\r", "").split("\n")[0][:MAX_LINE]
        self.typed_at = time.monotonic()
        self._add({"type": "in", "text": line})
        try:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError:  # it ended between the check and the write
            pass

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.stopped = "stopped"
            sandbox.stop(self.proc)

    def follow(self, start: int = 0, wait: float = 15.0):
        """The session's events from index start, then each new one as it comes, until it has ended; None when
        nothing came for `wait` seconds (the page's stream sends a keep-alive)."""
        n = start
        while True:
            with self._said:
                if n >= len(self.events) and not self.ended:
                    self._said.wait(wait)
                fresh = self.events[n:]
                done = self.ended is not None
            if fresh:
                yield from fresh
                n += len(fresh)
            elif done:
                return
            else:
                yield None

    # ------------------------------------------------------------- inside
    @property
    def run_dir(self):
        return self.ws.zen / "console" / self.id

    def _add(self, event: dict) -> None:
        with self._said:
            self.events.append(event)
            self._said.notify_all()

    def _pump(self, stream, kind: str) -> None:
        """The program's output as it is written: each chunk an event (an input() prompt has no line end)."""
        decode = codecs.getincrementaldecoder("utf-8")("replace")
        held = ""  # a chunk's last "\r": its "\n" may come in the next one (Windows writes "\r\n")
        while True:
            chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
            if not chunk:
                break
            text = held + decode.decode(chunk)
            held = "\r" if text.endswith("\r") else ""
            text = (text[:-1] if held else text).replace("\r\n", "\n")
            if kind == "err":
                text = sandbox.own_errors(text, self.ws, self.run_dir)
            self.printed += len(text)
            if text and self.printed <= MAX_PRINTED:  # past it: read on, so the program isn't stuck till it is ended
                self._add({"type": kind, "text": text})
        rest = decode.decode(b"", final=True)
        if rest:
            self._add({"type": kind, "text": rest})

    def _watch(self, pumps: list[threading.Thread]) -> None:
        """Wait for the end - the program's, a Stop, or a limit - then keep what happened."""
        while self.proc.poll() is None:
            now = time.monotonic()
            if now - self.started > MAX_SECONDS:
                self.stopped = f"stopped after {MAX_SECONDS // 60} minutes (the console's limit)"
                sandbox.stop(self.proc)
            elif now - self.typed_at > IDLE_SECONDS:
                self.stopped = f"stopped after {IDLE_SECONDS // 60} minutes with nothing typed"
                sandbox.stop(self.proc)
            elif self.printed > MAX_PRINTED:
                self.stopped = f"stopped after printing {MAX_PRINTED // 1_000_000} million characters"
                sandbox.stop(self.proc)
            time.sleep(0.2)
        for p in pumps:
            p.join(timeout=5)
        made = sandbox.finish(self.ws, self.run_dir, self.before, self.wall)
        seconds = round(time.monotonic() - self.started, 1)
        if self.ws.exists(self.path):
            self.ws.set_meta(self.path, console={"when": time.strftime("%Y-%m-%d %H:%M"), "seconds": seconds,
                                                  "exit_code": self.proc.returncode, "files": made,
                                                  "session": self.transcript(),
                                                  **({"stopped": self.stopped} if self.stopped else {})})
        end = {"type": "end", "exit_code": self.proc.returncode, "seconds": seconds, "files": made,
               **({"stopped": self.stopped} if self.stopped else {})}
        with self._said:
            self.ended = end
            self.events.append(end)
            self._said.notify_all()

    def transcript(self) -> str:
        """The session as it went - what the program printed, each typed line after its prompt - its end kept."""
        text = "".join(e["text"] if e["type"] != "in" else f"{PROMPT}{e['text']}\n"
                       for e in self.events if e["type"] in ("out", "err", "in"))
        return text if len(text) <= KEPT else "... " + text[-KEPT:]


_sessions: dict[str, Session] = {}
_guard = threading.Lock()


def start(ws: Workspace, path: str) -> Session:
    """Run a Python file of the workspace in a console; the session (its id for typing, following and stopping)."""
    path = ws.resolve(path)
    if suffix(path) != ".py":
        raise ToolError(f"{path} isn't Python: only a Python file runs in the console.", field="path")
    code = text_of(ws.read_bytes(path))
    if not code.strip():
        raise ToolError(f"{path} is empty.", field="path")
    with _guard:
        for old in [s for s in _sessions.values() if s.ws.root == ws.root and s.path == path and not s.ended]:
            old.stop()  # the same file again: the run before ends
        session = Session(secrets.token_hex(8), ws, path, code)
        _sessions[session.id] = session
        for done in [k for k, s in _sessions.items() if s.ended and time.monotonic() - s.started > MAX_SECONDS]:
            del _sessions[done]  # finished long ago: nobody follows them any more
    session.proc, session.before, session.wall = sandbox.start(ws, code, path, session.run_dir)
    session.started = session.typed_at = time.monotonic()
    pumps = [threading.Thread(target=session._pump, args=(session.proc.stdout, "out"), daemon=True),
             threading.Thread(target=session._pump, args=(session.proc.stderr, "err"), daemon=True)]
    for p in pumps:
        p.start()
    threading.Thread(target=session._watch, args=(pumps,), daemon=True).start()
    return session


def running(ws: Workspace) -> list[Session]:
    """The workspace's programs running now, oldest first: a page that reloaded follows them again."""
    with _guard:
        return sorted((s for s in _sessions.values() if s.ws.root == ws.root and not s.ended and s.proc is not None),
                      key=lambda s: s.started)


def get(session_id: str, ws: Workspace) -> Session:
    session = _sessions.get(session_id)
    if session is None or session.ws.root != ws.root:
        raise ToolError("No such console session; start the program again.", invalid=False)
    return session
