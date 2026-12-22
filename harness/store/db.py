# SPDX-License-Identifier: Apache-2.0
"""The store: workspaces, chats, messages and traces in one SQLite file.

    workspaces  id, name, times
    chats       id, workspace, title, times, window (the context's sticky cut, JSON), level (the last thinking
                level), pending (a turn waiting for the user's answer: its id and card, JSON), pins (the files
                pinned to the chat, JSON)
    messages    id, chat, turn, kind, body (an OpenAI chat message, JSON), time
                kind: user (the user's words: a turn starts) · steer (words the user sent while a turn ran: sent
                inside that turn, between its steps) · check (the app's note after a reply, sent, not shown) ·
                picture (pictures a tool showed, sent as a user message) · assistant · tool · card (a question or
                approval shown on the page: never sent)
    traces      one per turn: steps, tokens, times, tool calls, checks (JSON) - for evals, never sent

The chat's messages are the conversation's long-term history; LangGraph's checkpointer holds only the turn in
flight (agents/main.py, rule R2: the whole chat in the graph's state grew to 108.9 MB in 40 turns).
A workspace's files and search index live in its own folder: <root>/workspaces/<id>/.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL,
    updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, workspace TEXT NOT NULL REFERENCES workspaces(id)
    ON DELETE CASCADE, title TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    window TEXT NOT NULL DEFAULT '{}', level TEXT NOT NULL DEFAULT 'low', pending TEXT, pins TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS chats_workspace ON chats (workspace, updated);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, chat TEXT NOT NULL REFERENCES chats(id)
    ON DELETE CASCADE, turn TEXT, kind TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_chat ON messages (chat, id);
CREATE TABLE IF NOT EXISTS traces (id INTEGER PRIMARY KEY, chat TEXT NOT NULL, ref TEXT NOT NULL, body TEXT NOT NULL,
    created TEXT NOT NULL);
"""
SENT = ("user", "steer", "check", "picture", "assistant", "tool")  # kinds the model reads
NEW_CHAT = "New chat"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def remove_tree(folder: Path) -> None:
    """A folder and everything in it - the user's files too, which are read-only on disk (workspace.py): each one is
    made writable as the delete reaches it (2026-12-07: a plain rmtree skipped them, so a deleted project left the
    user's files and its memory behind)."""
    def writable_then_again(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            func(path)
        except OSError:
            pass  # gone already, or held open: what can go, goes

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=writable_then_again)
    else:
        shutil.rmtree(folder, onerror=writable_then_again)


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "zen.db"
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        if "pins" not in {r[1] for r in self._db.execute("PRAGMA table_info(chats)")}:  # a store made before pins
            self._db.execute("ALTER TABLE chats ADD COLUMN pins TEXT NOT NULL DEFAULT '[]'")
        if "lane" in {r[1] for r in self._db.execute("PRAGMA table_info(traces)")}:  # the two-agent design's: always main
            self._db.execute("ALTER TABLE traces DROP COLUMN lane")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def _run(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._db.execute(sql, args)
            rows = cur.fetchall()
            self._db.commit()
            return rows

    # ------------------------------------------------------------------ workspaces
    def create_workspace(self, name: str) -> dict:
        ws = {"id": uuid.uuid4().hex[:12], "name": name, "created": now(), "updated": now()}
        self._run("INSERT INTO workspaces VALUES (?, ?, ?, ?)", tuple(ws.values()))
        return ws

    def workspaces(self) -> list[dict]:
        return [dict(r) for r in self._run("SELECT * FROM workspaces ORDER BY updated DESC")]

    def workspace(self, ws_id: str) -> dict | None:
        rows = self._run("SELECT * FROM workspaces WHERE id = ?", (ws_id,))
        return dict(rows[0]) if rows else None

    def rename_workspace(self, ws_id: str, name: str) -> None:
        self._run("UPDATE workspaces SET name = ?, updated = ? WHERE id = ?", (name, now(), ws_id))

    def folder(self, ws_id: str) -> Path:
        return self.root / "workspaces" / ws_id

    def delete_workspace(self, ws_id: str) -> bool:
        if not self.workspace(ws_id):
            return False
        self._run("DELETE FROM traces WHERE chat IN (SELECT id FROM chats WHERE workspace = ?)", (ws_id,))
        self._run("DELETE FROM workspaces WHERE id = ?", (ws_id,))
        folder = self.folder(ws_id).resolve()
        if (self.root / "workspaces").resolve() in folder.parents:  # only ever inside the data folder
            remove_tree(folder)
        return True

    # ------------------------------------------------------------------ chats
    def create_chat(self, ws_id: str, title: str = NEW_CHAT) -> dict:
        chat = {"id": uuid.uuid4().hex[:12], "workspace": ws_id, "title": title, "created": now(), "updated": now()}
        self._run("INSERT INTO chats (id, workspace, title, created, updated) VALUES (?, ?, ?, ?, ?)",
                  tuple(chat.values()))
        return self.chat(chat["id"])

    def chats(self, ws_id: str) -> list[dict]:
        return [self._chat(r) for r in self._run("SELECT * FROM chats WHERE workspace = ? ORDER BY updated DESC",
                                                 (ws_id,))]

    def chat(self, chat_id: str) -> dict | None:
        rows = self._run("SELECT * FROM chats WHERE id = ?", (chat_id,))
        return self._chat(rows[0]) if rows else None

    @staticmethod
    def _chat(row) -> dict:
        out = dict(row)
        out["window"] = json.loads(out["window"] or "{}")
        out["pending"] = json.loads(out["pending"]) if out.get("pending") else None
        out["pins"] = json.loads(out.get("pins") or "[]")
        return out

    def update_chat(self, chat_id: str, **fields) -> None:
        for key in ("window", "pending", "pins"):
            if key in fields and fields[key] is not None and not isinstance(fields[key], str):
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        fields["updated"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._run(f"UPDATE chats SET {sets} WHERE id = ?", (*fields.values(), chat_id))

    def delete_chat(self, chat_id: str) -> bool:
        """The chat, its messages (the table's own rule) and its traces - what the user asked is in them too."""
        self._run("DELETE FROM traces WHERE chat = ?", (chat_id,))
        return bool(self._run("DELETE FROM chats WHERE id = ? RETURNING id", (chat_id,)))

    # ------------------------------------------------------------------ messages
    def append(self, chat_id: str, kind: str, body: dict, turn: str | None = None) -> int:
        """Store a message; its id. The id is taken inside the lock: read after it, two chats storing at once could
        each get the other's (it was a shared attribute)."""
        with self._lock:
            cur = self._db.execute("INSERT INTO messages (chat, turn, kind, body, created) VALUES (?, ?, ?, ?, ?)",
                                   (chat_id, turn, kind, json.dumps(body, ensure_ascii=False), now()))
            self._db.commit()
            return cur.lastrowid

    def messages(self, chat_id: str, sent_only: bool = False) -> list[dict]:
        """Every message, oldest first: {id, turn, kind, created, **the OpenAI message}. ``sent_only``: what the
        model reads (no cards)."""
        rows = self._run("SELECT * FROM messages WHERE chat = ? ORDER BY id", (chat_id,))
        out = [{"id": r["id"], "turn": r["turn"], "kind": r["kind"], "created": r["created"], **json.loads(r["body"])}
               for r in rows]
        return [m for m in out if m["kind"] in SENT] if sent_only else out

    def update_message(self, message_id: int, body: dict) -> None:
        self._run("UPDATE messages SET body = ? WHERE id = ?", (json.dumps(body, ensure_ascii=False), message_id))

    # ------------------------------------------------------------------ traces
    def add_trace(self, chat_id: str, ref: str, body: dict) -> None:
        self._run("INSERT INTO traces (chat, ref, body, created) VALUES (?, ?, ?, ?)",
                  (chat_id, ref, json.dumps(body, ensure_ascii=False, default=str), now()))

    def traces(self, chat_id: str | None = None) -> list[dict]:
        rows = self._run("SELECT * FROM traces" + (" WHERE chat = ?" if chat_id else "") + " ORDER BY id",
                         (chat_id,) if chat_id else ())
        return [{**dict(r), "body": json.loads(r["body"])} for r in rows]
