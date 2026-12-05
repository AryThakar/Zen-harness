# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The event bus: what the page sees live, per chat - the agent publishes, the page's event stream subscribes.

    message   a message stored (the user's, a reply, a tool's result, a message sent while the turn ran)
    progress  the model reading its prompt {done, total}
    thinking  / text   the model's thinking / reply as it is written {text}
    call      a long tool call being written {name, chars}
    tool      a tool started or ended {name, status}
    stats     a model step's numbers {seconds, prompt_tokens, cached_tokens, output_tokens, tokens_per_second}
    pins      the chat's pinned files changed {pins}
    card      a question or an approval waiting for the user {card}
    turn      the turn: started, waiting, done, stopped, failed {turn, state}
"""

from __future__ import annotations

import queue
import threading


class EventBus:
    def __init__(self):
        self._subscribers: dict[str, list[queue.Queue]] = {}
        self._lock = threading.Lock()
        self.log: list[tuple[str, dict]] = []  # kept for tests and traces (bounded)

    def subscribe(self, chat_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=10_000)
        with self._lock:
            self._subscribers.setdefault(chat_id, []).append(q)
        return q

    def unsubscribe(self, chat_id: str, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers.get(chat_id, []):
                self._subscribers[chat_id].remove(q)

    def publish(self, chat_id: str, event: dict) -> None:
        with self._lock:
            self.log.append((chat_id, event))
            del self.log[:-2_000]
            subscribers = list(self._subscribers.get(chat_id, []))
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass  # a page that stopped reading misses events; it reloads the chat from the store

    def of(self, chat_id: str, kind: str | None = None) -> list[dict]:
        with self._lock:
            return [e for c, e in self.log if c == chat_id and (kind is None or e.get("type") == kind)]
