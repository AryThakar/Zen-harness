# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The indexer: one background thread per workspace keeps the search index in step with the files.

Why a thread of its own: indexing a document means embedding every passage on the search model - a 300-page PDF is
~1,000 passages, ~60 calls - and an upload that waited for it held the server's request (and in v2's first API, every
chat's event stream) until it ended. Now an upload returns at once and the page reads the progress (state).

Every way a file arrives goes through this one thread, so two passes never index the same file twice:
- an upload or a cleared folder asks (request) and doesn't wait;
- the agent's own tool calls wait (sync_now, up to a limit): a file it just wrote is searchable at its next step;
- a search waits for a pass already running (wait, up to WAIT seconds), then says what is still being indexed.

Each pass also fills in what an earlier one couldn't: passages stored while the search model was off (keyword search
only) get their vectors once it answers again (SearchIndex.reindex) - after any pass, and when the model is
reconnected (ModelHub asks every indexer).
"""

from __future__ import annotations

import logging
import threading

from .ingest import sync

log = logging.getLogger(__name__)
WAIT = 30          # seconds a search waits for a running pass
AGENT_WAIT = 120   # seconds the agent waits for its own new files to be indexed

_INDEXERS: dict[int, Indexer] = {}
_GUARD = threading.Lock()


def indexer_for(ws, index) -> Indexer:
    """The one indexer of this index (made on first use)."""
    with _GUARD:
        if id(index) not in _INDEXERS:
            _INDEXERS[id(index)] = Indexer(ws, index)
        return _INDEXERS[id(index)]


def indexer_of(index) -> Indexer | None:
    with _GUARD:
        return _INDEXERS.get(id(index))


class Indexer:
    def __init__(self, ws, index):
        self.ws, self.index = ws, index
        self.state = {"running": False, "file": None, "done": 0, "total": 0, "keyword_only": 0, "error": None}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._pending = False
        threading.Thread(target=self._run, daemon=True, name="indexer").start()

    # ------------------------------------------------------------------ asking
    def request(self) -> None:
        """A pass soon; returns at once."""
        with self._lock:
            self._pending = True
            self._idle.clear()
            self._wake.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Until no pass runs or is asked for; whether that happened within ``timeout``."""
        return self._idle.wait(timeout)

    def sync_now(self, timeout: float | None = AGENT_WAIT) -> bool:
        self.request()
        return self.wait(timeout)

    def busy_note(self) -> str | None:
        """For a search made while a pass runs: what it may not find yet."""
        s = self.state
        if not s["running"] and self._idle.is_set():
            return None
        what = f"{s['file']} ({s['done'] + 1} of {s['total']})" if s["file"] else "new files"
        return f"Still indexing {what}: results may miss it - search again in a moment."

    # ------------------------------------------------------------------ the thread
    def _run(self) -> None:
        while True:
            self._wake.wait()
            with self._lock:
                self._wake.clear()
                self._pending = False
            self.state.update(running=True, error=None, done=0, total=0)
            try:
                sync(self.ws, self.index, progress=self._progress)
                self.index.reindex()  # vectors for passages stored while the search model was off
                self.state["keyword_only"] = self.index.stale()
            except Exception as exc:  # noqa: BLE001 - the thread must outlive any one file
                log.exception("indexing failed")
                self.state["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                self.state.update(running=False, file=None)
                with self._lock:
                    if not self._pending:
                        self._idle.set()

    def _progress(self, path: str, done: int, total: int) -> None:
        self.state.update(file=path, done=done, total=total)
