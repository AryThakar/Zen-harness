# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The store: workspaces, chats, messages, task records and traces in one SQLite file.

    workspaces  id, name, times
    chats       id, workspace, title, times, window (the context's sticky cut, JSON), level (the last thinking
                level), pending (a turn waiting for the user's answer: its id and card, JSON)
    messages    id, chat, turn, kind, body (an OpenAI chat message, JSON), time
                kind: user (the user's words) · event (a task event, sent as a user message) · check (the app's note
                after a reply, sent, not shown) · picture (pictures a tool showed, sent as a user message) ·
                assistant · tool · card (a question or approval shown on the page: never sent)
    tasks       the A2A-style task record (agents/tasks.py)
    traces      one per turn or task: steps, tokens, times, tool calls, checks (JSON) - for evals, never sent

The chat's messages are the conversation's long-term history; LangGraph's checkpointer holds only the turn or task
in flight (agents/main.py, rule R2: the whole chat in the graph's state grew to 108.9 MB in 40 turns).
A workspace's files and search index live in its own folder: <root>/workspaces/<id>/.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL,
    updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, workspace TEXT NOT NULL REFERENCES workspaces(id)
    ON DELETE CASCADE, title TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    window TEXT NOT NULL DEFAULT '{}', level TEXT NOT NULL DEFAULT 'low', pending TEXT);
CREATE INDEX IF NOT EXISTS chats_workspace ON chats (workspace, updated);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, chat TEXT NOT NULL REFERENCES chats(id)
    ON DELETE CASCADE, turn TEXT, kind TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_chat ON messages (chat, id);
CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, chat TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    title TEXT NOT NULL, brief TEXT NOT NULL, level TEXT NOT NULL, status TEXT NOT NULL, step INTEGER NOT NULL DEFAULT 0,
    last_step TEXT, question TEXT, result TEXT, files_held TEXT NOT NULL DEFAULT '[]', error TEXT,
    window TEXT NOT NULL DEFAULT '{}',
    created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS tasks_chat ON tasks (chat, id);
CREATE TABLE IF NOT EXISTS traces (id INTEGER PRIMARY KEY, chat TEXT NOT NULL, ref TEXT NOT NULL, lane TEXT NOT NULL,
    body TEXT NOT NULL, created TEXT NOT NULL);
"""
SENT = ("user", "event", "check", "picture", "assistant", "tool")  # kinds main reads
# The worker's messages are kept in the same table under their task ("task-<id>"), with kinds of their own, so main
# never reads them and the page can show the worker's steps on the task's card.
WORKER_KINDS = ("w-user", "w-update", "w-check", "w-picture", "w-assistant", "w-tool")
NEW_CHAT = "New chat"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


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
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def _run(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._db.execute(sql, args)
            rows = cur.fetchall()
            self._db.commit()
            self.lastrowid = cur.lastrowid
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

    def folder(self, ws_id: str) -> Path:
        return self.root / "workspaces" / ws_id

    def delete_workspace(self, ws_id: str) -> bool:
        if not self.workspace(ws_id):
            return False
        self._run("DELETE FROM workspaces WHERE id = ?", (ws_id,))
        folder = self.folder(ws_id).resolve()
        if (self.root / "workspaces").resolve() in folder.parents:  # only ever inside the data folder
            shutil.rmtree(folder, ignore_errors=True)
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
        return out

    def update_chat(self, chat_id: str, **fields) -> None:
        for key in ("window", "pending"):
            if key in fields and fields[key] is not None and not isinstance(fields[key], str):
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        fields["updated"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._run(f"UPDATE chats SET {sets} WHERE id = ?", (*fields.values(), chat_id))

    def delete_chat(self, chat_id: str) -> bool:
        return bool(self._run("DELETE FROM chats WHERE id = ? RETURNING id", (chat_id,)))

    # ------------------------------------------------------------------ messages
    def append(self, chat_id: str, kind: str, body: dict, turn: str | None = None) -> int:
        self._run("INSERT INTO messages (chat, turn, kind, body, created) VALUES (?, ?, ?, ?, ?)",
                  (chat_id, turn, kind, json.dumps(body, ensure_ascii=False), now()))
        return self.lastrowid

    def messages(self, chat_id: str, sent_only: bool = False) -> list[dict]:
        """Every message, oldest first: {id, turn, kind, created, **the OpenAI message}. ``sent_only``: what the
        model reads (no cards)."""
        rows = self._run("SELECT * FROM messages WHERE chat = ? ORDER BY id", (chat_id,))
        out = [{"id": r["id"], "turn": r["turn"], "kind": r["kind"], "created": r["created"], **json.loads(r["body"])}
               for r in rows]
        return [m for m in out if m["kind"] in SENT] if sent_only else out

    def task_messages(self, task_id: int) -> list[dict]:
        """The worker's conversation for one task, oldest first."""
        rows = self._run("SELECT * FROM messages WHERE turn = ? ORDER BY id", (f"task-{int(task_id)}",))
        return [{"id": r["id"], "kind": r["kind"], "created": r["created"], **json.loads(r["body"])} for r in rows
                if r["kind"] in WORKER_KINDS]

    def update_message(self, message_id: int, body: dict) -> None:
        self._run("UPDATE messages SET body = ? WHERE id = ?", (json.dumps(body, ensure_ascii=False), message_id))

    # ------------------------------------------------------------------ tasks
    def create_task(self, chat_id: str, title: str, brief: str, level: str) -> dict:
        self._run("INSERT INTO tasks (chat, title, brief, level, status, created, updated) "
                  "VALUES (?, ?, ?, ?, 'submitted', ?, ?)", (chat_id, title, brief, level, now(), now()))
        return self.task(self.lastrowid)

    def task(self, task_id: int) -> dict | None:
        rows = self._run("SELECT * FROM tasks WHERE id = ?", (int(task_id),))
        return self._task(rows[0]) if rows else None

    def tasks(self, chat_id: str) -> list[dict]:
        return [self._task(r) for r in self._run("SELECT * FROM tasks WHERE chat = ? ORDER BY id", (chat_id,))]

    def active_task(self, statuses: tuple[str, ...]) -> dict | None:
        rows = self._run(f"SELECT * FROM tasks WHERE status IN ({', '.join('?' * len(statuses))}) ORDER BY id LIMIT 1",
                         statuses)
        return self._task(rows[0]) if rows else None

    def update_task(self, task_id: int, **fields) -> dict:
        for key in ("question", "result", "files_held", "window"):
            if key in fields and not isinstance(fields[key], str) and fields[key] is not None:
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        fields["updated"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._run(f"UPDATE tasks SET {sets} WHERE id = ?", (*fields.values(), int(task_id)))
        return self.task(task_id)

    @staticmethod
    def _task(row) -> dict:
        out = dict(row)
        for key in ("question", "result"):
            out[key] = json.loads(out[key]) if out[key] else None
        out["files_held"] = json.loads(out["files_held"] or "[]")
        out["window"] = json.loads(out.get("window") or "{}")
        return out

    # ------------------------------------------------------------------ traces
    def add_trace(self, chat_id: str, ref: str, lane: str, body: dict) -> None:
        self._run("INSERT INTO traces (chat, ref, lane, body, created) VALUES (?, ?, ?, ?, ?)",
                  (chat_id, ref, lane, json.dumps(body, ensure_ascii=False, default=str), now()))

    def traces(self, chat_id: str | None = None) -> list[dict]:
        rows = self._run("SELECT * FROM traces" + (" WHERE chat = ?" if chat_id else "") + " ORDER BY id",
                         (chat_id,) if chat_id else ())
        return [{**dict(r), "body": json.loads(r["body"])} for r in rows]
