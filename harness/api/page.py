# SPDX-License-Identifier: Apache-2.0
"""The app's API (/assistant/...): what the page, the desktop launcher and the tests use - the one API.

The page (web/js/*.js) began as v1's - a working app's page, ported whole (zen-v2/07) - so this module speaks the
contract it was written against (v1's shapes: its rows, its server events, its items), on v2's agent, store and tools.
Three translations do the work:

    display     a chat as the page replays it: the user's words (not the time stamp and notes the model reads), the
                replies with their tool calls, each tool's result as a short summary, what a result showed (the step's
                evidence, the sources), the questions and approvals, and each turn's trace
    events      a live turn as the page follows it: v2's event bus (text, tool, card, turn ...) turned into v1's server
                events (text, tool_start, tool_end, artifact, writing, stats, checking, question, done, stopped, error)
    items       the workspace's files as v1's items: an item's id is its path (v2 has no other key)

What a tool result showed is derived here, the same way live and replayed (artifacts()): a search's links and
pictures, a page read (and its card for the Sources list), a run's code and output, a file written. They go into the
step that made them; only what the reply places is shown as the answer's content (one writer).
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from harness.agents.main import MAX_PINS
from harness.agents.notes import STAMP
from harness.config import settings
from harness.model import Level, parse_code
from harness.model.endpoint import save_values
from harness.rag import search as rag_search
from harness.rag.indexer import indexer_for
from harness.rag.ingest import remove as unindex
from harness.tools import console, image_gen, registry, tables
from harness.tools import files as files_tool
from harness.tools.core import ToolError, file_size, jsonable
from harness.tools.filetypes import IMAGE, suffix
from harness.tools.textfile import as_it_was, text_of
from harness.tools.workspace import AGENT_FILE, WORK, kind_of

router = APIRouter(prefix="/assistant", tags=["assistant"])
SAFE = {"Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"}
SUMMARY_CHARS = 300  # a tool result as the page's step shows it
HEARTBEAT = 15
# A call being written: the file its arguments name, and the field being written now (its last string key so far)
CALL_FILE = re.compile(r'"(?:path|name)"\s*:\s*"([^"\\]{1,200})"')
CALL_FIELD = re.compile(r'"(\w+)"\s*:\s*"')
READING_SHOWN = 1500  # prompt tokens to read before the page says it reads (fewer pass in a blink)
ALLOW, DONT = "Allow", "Don't allow"


def P(request: Request):
    return request.app.state.parts


# ---------------------------------------------------------------- bodies
class Named(BaseModel):
    name: str = Field(min_length=1, max_length=80)


MAX_MESSAGE = 60_000  # characters a message may have - an article, a long log: about 15,000 tokens, and it stays in the
#                       chat whole. web/js/app.js says the same before it sends


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE)
    files: list[str] = Field(default_factory=list, max_length=20)
    level: str = "low"


class AnswerIn(BaseModel):
    answer: str | None = Field(None, max_length=MAX_MESSAGE)


class PinsIn(BaseModel):
    pins: list[str] = Field(max_length=20)


class CodeIn(BaseModel):
    code: str = Field(max_length=4000)


class KeyIn(BaseModel):
    key: str = Field(max_length=300)


class Version(BaseModel):
    version: str = Field(max_length=80)


class TextBody(BaseModel):
    text: str = Field(max_length=2_000_000)


class Line(BaseModel):
    line: str = Field(max_length=console.MAX_LINE)


class Theme(BaseModel):
    theme: str = Field(pattern="^(dark|light)$")


# ---------------------------------------------------------------- the model
@router.get("/status")
def status(request: Request) -> dict:
    hub = request.app.state.hub
    who = {"assistant": settings.assistant_name, "user": settings.user_name or None,
           "pictures": bool(image_gen.pictures_key())}  # whether a Pollinations key is set: never the key itself
    if hub is None or hub.endpoint is None:
        return {"ready": False, "state": "down", "model": None, "connected": False, **who,
                "message": "Zen isn't connected to its model: run the Kaggle notebook and paste its Zen code."}
    state, message = hub.model_for(None).health()
    return {"ready": state == "ready", "state": state, "message": message if state != "ready" else "",
            "model": message if state == "ready" else None, "where": "on Kaggle", "connected": True, **who}


@router.post("/zen-code")
def zen_code(body: CodeIn, request: Request) -> dict:
    from harness.model import check
    endpoint = parse_code(body.code)
    if endpoint is None:
        raise HTTPException(400, "That isn't a Zen code: copy the whole line from the notebook's last cell.")
    good, said = check(endpoint)
    if not good:
        raise HTTPException(400, said)
    request.app.state.hub.connect(endpoint)
    return {"model": said}


@router.put("/pictures-key")
def pictures_key(body: KeyIn) -> dict:
    """The Pollinations key, saved from Model settings into the settings file (the Zen code's own file), in use at once;
    an empty one takes it out. The page is told only whether one is set."""
    key = body.key.strip()
    if key and (len(key) < 8 or any(c.isspace() for c in key)):
        raise HTTPException(400, "That doesn't look like a Pollinations key: copy it again from enter.pollinations.ai/keys.")
    save_values(settings.model_settings, {"POLLINATIONS_KEY": key or None})
    if not key:  # taken out: the one the app started with goes too
        for name in ("POLLINATIONS_KEY", "POLLINATIONS_TOKEN"):
            os.environ.pop(name, None)
    return {"pictures": bool(image_gen.pictures_key())}


@router.get("/tools")
def tools() -> dict:
    return registry.labels()


@router.put("/window-theme", status_code=204)
def window_theme(body: Theme) -> Response:
    path = Path(settings.data_dir) / "window-theme"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.theme, encoding="utf-8")
    return Response(status_code=204)


# ---------------------------------------------------------------- projects and chats
def _ws_row(request: Request, ws_id: str) -> dict:
    row = P(request).store.workspace(ws_id)
    if row is None:
        raise HTTPException(404, "No such project.")
    return row


def _chat_row(request: Request, chat_id: str) -> dict:
    row = P(request).store.chat(chat_id)
    if row is None:
        raise HTTPException(404, "No such chat.")
    return row


@router.get("/workspaces")
def workspaces(request: Request) -> list[dict]:
    """Each project with its chat count, the last used first. Used = its newest chat's last change: the project's own
    row changes only when it's made or renamed (a project chatted in today read "used 2 days ago")."""
    store = P(request).store
    out = []
    for w in store.workspaces():
        chats = store.chats(w["id"])  # newest first
        out.append({**w, "updated_at": max([w["updated"], *(c["updated"] for c in chats[:1])]), "chats": len(chats)})
    return sorted(out, key=lambda w: w["updated_at"], reverse=True)


@router.post("/workspaces", status_code=201)
def new_workspace(body: Named, request: Request) -> dict:
    w = P(request).store.create_workspace(body.name.strip())
    return {**w, "updated_at": w["updated"], "chats": 0}


@router.patch("/workspaces/{ws_id}")
def rename_workspace(ws_id: str, body: Named, request: Request) -> dict:
    _ws_row(request, ws_id)
    P(request).store.rename_workspace(ws_id, body.name.strip())
    w = P(request).store.workspace(ws_id)
    return {**w, "updated_at": w["updated"]}


@router.delete("/workspaces/{ws_id}", status_code=204)
def delete_workspace(ws_id: str, request: Request) -> Response:
    _ws_row(request, ws_id)
    for c in P(request).store.chats(ws_id):
        P(request).main.stop(c["id"])
    P(request).store.delete_workspace(ws_id)
    return Response(status_code=204)


def _chat(parts, c: dict) -> dict:
    """A chat as the page lists it: its live dot, its waiting card (v1's shape) and its pins (by path)."""
    waiting = parts.main.waiting(c["id"]) or c.get("pending")
    pins = c.get("pins") or []
    if pins:  # where the files are now: one that was moved stays pinned
        ws, _ = parts.workspace(c["workspace"])
        pins = list(dict.fromkeys(ws.now_at(p) or p for p in pins))
    return {**c, "updated_at": c["updated"], "running": parts.main.running(c["id"]), "queued": parts.main.queued(c["id"]),
            "pending": card_v1(waiting["card"]) if waiting else None, "pins": pins}


@router.get("/workspaces/{ws_id}/chats")
def chats(ws_id: str, request: Request) -> list[dict]:
    _ws_row(request, ws_id)
    return [_chat(P(request), c) for c in P(request).store.chats(ws_id)]


@router.post("/workspaces/{ws_id}/chats", status_code=201)
def new_chat(ws_id: str, request: Request) -> dict:
    _ws_row(request, ws_id)
    return _chat(P(request), P(request).store.create_chat(ws_id))


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: str, request: Request) -> Response:
    chat = _chat_row(request, chat_id)
    P(request).main.stop(chat_id)
    P(request).workspace(chat["workspace"])[1].remove("chat", chat_id)
    P(request).store.delete_chat(chat_id)
    return Response(status_code=204)


@router.put("/chats/{chat_id}/pins")
def pins(chat_id: str, body: PinsIn, request: Request) -> dict:
    chat = _chat_row(request, chat_id)
    ws, _ = P(request).workspace(chat["workspace"])
    try:
        wanted = list(dict.fromkeys(ws.resolve(p) for p in body.pins))
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc
    if len(wanted) > MAX_PINS:
        raise HTTPException(409, f"At most {MAX_PINS} files can be pinned to a chat: unpin one first.")
    main = P(request).main
    for path in chat["pins"]:
        if path not in wanted:
            main.set_pin(chat_id, path, False)
    for path in wanted:
        if path not in P(request).store.chat(chat_id)["pins"]:
            main.set_pin(chat_id, path, True)
    return {"pins": [{"id": p, "name": p} for p in P(request).store.chat(chat_id)["pins"]]}


@router.post("/chats/{chat_id}/stop")
def stop(chat_id: str, request: Request) -> dict:
    _chat_row(request, chat_id)
    return {"stopped": True, "kept": P(request).main.stop(chat_id)}  # kept: a waiting message's words, back


# ---------------------------------------------------------------- a chat, replayed
@router.get("/chats/{chat_id}/messages")
def messages(chat_id: str, request: Request) -> dict:
    parts = P(request)
    chat = _chat_row(request, chat_id)
    ws, _ = parts.workspace(chat["workspace"])
    return {"chat": _chat(parts, chat), "messages": display(parts.store, chat_id, ws),
            "running": parts.main.running(chat_id), "running_for": parts.main.running_for(chat_id)}


@router.get("/chats/{chat_id}/traces")
def traces(chat_id: str, request: Request) -> list[dict]:
    _chat_row(request, chat_id)
    return [trace_v1(t["body"]) for t in P(request).store.traces(chat_id)]


def display(store, chat_id: str, ws) -> list[dict]:
    """The chat as the page replays it (v1's rows): user, steer, assistant, tool, artifact and trace rows, in order."""
    stored = store.messages(chat_id)
    traces = {t["ref"]: t["body"] for t in store.traces(chat_id)}
    calls: dict[str, dict] = {}
    approvals: set[str] = set()
    out: list[dict] = []
    turn = None
    for i, m in enumerate(stored):
        if m["turn"] != turn:
            if turn in traces:
                out.append({"role": "trace", "trace": trace_v1(traces[turn])})
            turn = m["turn"]
        kind = m["kind"]
        if kind == "user":
            out.append({"role": "user", "text": said(m), "at": m["created"],
                        "files": [item(ws, now) for now in map(ws.now_at, m.get("attached") or []) if now]})
        elif kind == "steer":
            out.append({"role": "steer", "text": said(m), "at": m["created"]})
        elif kind == "assistant":
            tools = []
            for c in m.get("tool_calls") or []:
                call = {"id": c["id"], "name": c["function"]["name"], "input": _args(c["function"]["arguments"])}
                calls[c["id"]] = call
                tools.append(call)
            sent_back = any(n["kind"] == "check" and str(n.get("content", "")).startswith("[App check]")
                            for n in stored[i + 1:i + 2])
            out.append({"role": "assistant", "text": str(m.get("content") or ""), "at": m["created"], "tools": tools,
                        **({"sent_back": True} if sent_back else {})})
        elif kind == "card":
            card = m["card"]
            if card["type"] == "approval":
                approvals.update(i["call_id"] for i in approval_items(card))
            out.append({"role": "artifact", "artifact": {"type": "question", **card_v1(card)}, "at": m["created"]})
        elif kind == "tool":
            call = calls.get(m["tool_call_id"], {"id": m["tool_call_id"], "name": "tool", "input": {}})
            result = _json(m.get("content"))
            out.append(tool_row(call, result, m["tool_call_id"] in approvals))
            out += [{"role": "artifact", "artifact": a} for a in artifacts(call, result)]
    if turn in traces:
        out.append({"role": "trace", "trace": trace_v1(traces[turn])})
    return out


def said(m: dict) -> str:
    """What the user typed: kept on the message (v2), else its text without the time stamp."""
    if m.get("text") is not None:
        return str(m["text"])
    return STAMP.sub("", str(m.get("content") or "")).strip()


def tool_row(call: dict, result: dict, approval: bool) -> dict:
    status = str(result.get("status") or "ok")
    row = {"role": "tool", "id": call["id"], "name": call["name"],
           "is_error": status in ("failed", "invalid"), "summary": json.dumps(result, ensure_ascii=False)[:SUMMARY_CHARS]}
    if approval:  # the page's decision line reads "allowed" from the summary
        row["summary"] = json.dumps({"allowed": result.get("done") != "nothing"})
    if call["name"] == "ask_user":
        row.update({"answer": None, "skipped": True} if result.get("answer") is None else {"answer": result["answer"]})
    return row


def trace_v1(t: dict) -> dict:
    """v2's trace in the page's words: how it ended, its model steps (with their tokens) and tool calls."""
    return {"ended": t.get("how"), "seconds": t.get("seconds"), "error": t.get("error"), "checks": t.get("checks") or [],
            "prompt": t.get("prompt"),
            "steps": [{"seconds": s.get("seconds"), "stop": s.get("finish"), "calls": s.get("calls") or [],
                       "usage": {k: s.get(k) for k in ("output_tokens", "prompt_tokens", "cached_tokens", "tokens_per_second",
                                                       "first_token_seconds", "prompt_seconds")}}
                      for s in t.get("steps") or []],
            "tools": [{"name": c.get("name"), "status": c.get("status"), "seconds": c.get("seconds")}
                      for c in t.get("tools") or []]}


def card_v1(card: dict) -> dict:
    """A waiting question or approval as the page asks it, in the message box."""
    if card["type"] == "question":
        return {"question": card.get("question", ""), "options": card.get("options") or [], "call_id": card["call_id"]}
    items = approval_items(card)
    first = items[0] if items else {"call_id": card.get("id"), "approval": {}}
    approval = dict(first.get("approval") or {})
    action = approval.get("action")
    if action == "delete":
        approval = {"action": "delete_files", "named": [i["approval"].get("path") for i in items]}
    elif action == "write":
        approval = {"action": "replace_file", "name": approval.get("path")}
    elif action == "download":
        approval = {"action": "download", "name": ", ".join(i["approval"].get("name", "") for i in items),
                    "host": approval.get("host"), "url": approval.get("url"),
                    **({"size": file_size(approval["bytes"])} if approval.get("bytes") else {})}
    return {"question": card.get("summary", ""), "options": [ALLOW, DONT], "approval": approval,
            "call_id": first["call_id"]}


def approval_items(card: dict) -> list[dict]:
    """An approval card's actions: one card may carry several (asked in one step); a card from before that, one."""
    if card.get("items"):
        return card["items"]
    return [{"call_id": card["call_id"], "summary": card.get("summary", ""), "approval": card.get("approval") or {}}]


def artifacts(call: dict, result: dict) -> list[dict]:
    """What a tool's result showed, for the page: the step's evidence (step: the call's id) and the Sources list."""
    name, args, step = call["name"], call.get("input") or {}, call["id"]
    if str(result.get("status")) in ("failed", "invalid", "needs_approval"):
        return []
    if name == "web_search":
        if result.get("images"):
            return [{"type": "images", "query": result.get("query"), "step": step,
                     "items": [{"url": i["page"], "image": i["image"], "title": i.get("title")} for i in result["images"]]}]
        found = result.get("results") or result.get("videos") or []
        return [{"type": "links", "query": result.get("query") or args.get("query"), "step": step,
                 "items": [{"url": r["url"], "title": r.get("title"), "favicon": r.get("favicon")} for r in found]}]
    if name == "web_fetch" and result.get("url"):
        page = {"url": result["url"], "title": result.get("title"), "site": result.get("site"),
                "published": result.get("published"), "description": result.get("description")}
        return [{"type": "webpage", **page, "step": step}, {"type": "sources", "items": [page]}]
    if name == "run_python":
        return [{"type": "code", "code": args.get("code") or "", "output": result.get("output") or "",
                 "errors": result.get("errors") or "", "files": [made(f) for f in result.get("files") or []], "step": step}]
    if name == "search_knowledge":
        found = [{"source": p["source"], "text": p.get("text")} for p in result.get("passages") or []]
        found += [{"source": f["path"], "text": f.get("matched")} for f in result.get("files") or []]
        return [{"type": "sources", "query": result.get("query"), "items": found, "step": step}] if found else []
    if name in ("write", "edit", "move") and result.get("path"):
        return [{"type": "file", "action": "updated" if name == "edit" else "saved", "name": result["path"],
                 "step": step}]
    if name == "weather" and (result.get("current") or result.get("daily")):  # shown where the answer places it
        return [{"type": "weather", **{k: v for k, v in result.items() if k not in ("status", "summary", "show")},
                 "step": step}]
    return []


def made(path: str) -> dict:
    """A file a run made, as the page's cards take it: its id (the path) and its kind."""
    return {"id": path, "path": path, "kind": {"table": "table", "image": "image"}.get(kind_of(path), "file")}


def _args(raw) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _json(raw) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {"status": "ok", "text": str(raw)}
    return value if isinstance(value, dict) else {"status": "ok", "value": value}


# ---------------------------------------------------------------- a turn, live
class Turn:
    """v2's bus events for one chat, in the page's words (v1's server events), until the turn ends or waits."""

    def __init__(self, parts, chat_id: str):
        self.parts, self.chat_id = parts, chat_id
        self.calls: dict[str, dict] = {}
        self.results: dict[str, dict] = {}
        self.answer = ""
        self.started = False

    def translate(self, e: dict) -> tuple[list[tuple[str, dict]], bool]:
        """(the page's events for this bus event, whether the turn's stream ends here)."""
        kind = e.get("type")
        if not self.started and kind not in ("turn", "error"):
            return [], False  # the end of an earlier turn - one just stopped - isn't part of this reply
        if kind == "turn":
            if e["state"] == "running":
                self.started = True
                return [], False
            if not self.started and e["state"] not in ("waiting",):
                return [], False  # an earlier turn ending, before ours began
            if e["state"] == "done":
                return [("done", {"answer": self.answer})], True
            if e["state"] == "stopped":
                return [("stopped", {})], True
            if e["state"] == "failed":
                return [("error", {"message": "This reply didn't finish: the model failed. Try again."})], True
            return [], False
        if kind == "text":
            return [("text", {"text": e["text"]})], False
        if kind == "call":  # the step's row comes when it runs: till then the head says what is being written
            start = str(e.get("start") or "")
            path, field = CALL_FILE.search(start), CALL_FIELD.findall(start)
            writing = {"chars": e.get("chars", 0), "name": e.get("name", ""), "lines": e.get("lines", 0),
                       **({"file": path.group(1)} if path else {}), **({"field": field[-1]} if field else {})}
            return [("writing", {"text": json.dumps(writing)})], False
        if kind == "thinking":  # the page reads it for the head's few words of what the model is about to do
            return [("thought", {"text": e.get("text", "")})], False
        if kind == "progress":  # a long prompt being read (new tool results, a big file): how far
            new = (e.get("total") or 0) - (e.get("cached") or 0)
            if new < READING_SHOWN:
                return [], False
            return [("reading", {"done": max(0, (e.get("done") or 0) - (e.get("cached") or 0)), "total": new})], False
        if kind == "stats":
            return [("stats", {k: v for k, v in e.items() if k != "type"})], False
        if kind == "tool":
            if e.get("status") == "running":
                call = {"id": e["id"], "name": e["name"], "input": e.get("input") or {}}
                self.calls[e["id"]] = call
                return [("tool_start", call)], False
            call = self.calls.get(e["id"], {"id": e["id"], "name": e["name"], "input": {}})
            result = self.results.get(e["id"], {"status": e.get("status")})
            out = [("tool_end", {"id": e["id"], "name": e["name"], "status": e.get("status"),
                                 "summary": json.dumps(result, ensure_ascii=False)[:SUMMARY_CHARS],
                                 "files": e.get("files") or []})]  # what it changed: an open file shows it now
            return out + [("artifact", {"artifact": a}) for a in artifacts(call, result)], False
        if kind == "card" and e.get("state") == "waiting":
            return [("question", card_v1(e["card"]))], True
        if kind == "pins":
            return [("artifact", {"artifact": {"type": "pins", "pins": [{"id": p, "name": p} for p in e["pins"]]}})], False
        if kind == "error":
            return [("error", {"message": e.get("message", "Something went wrong.")})], True
        if kind == "message":
            m, mk = e.get("message") or {}, e.get("kind")
            if mk == "tool":
                self.results[m.get("tool_call_id")] = _json(m.get("content"))
            elif mk == "assistant" and m.get("content"):
                self.answer = str(m["content"])
            elif mk == "check" and str(m.get("content", "")).startswith("[App check]"):
                return [("checking", {})], False
            elif mk == "steer":
                return [("steer", {"text": said(m)})], False
        return [], False


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(jsonable(data), ensure_ascii=False)}\n\n"


def _follow(request: Request, chat_id: str, start=None, already: bool = False) -> StreamingResponse:
    """The chat's turn as server events: ``start()`` (the message sent, the answer given) runs once subscribed, so no
    event is missed; ``already``: a turn is running now (following it from here)."""
    parts = P(request)
    q = parts.bus.subscribe(chat_id)
    turn = Turn(parts, chat_id)
    turn.started = already
    if start is not None:
        start()

    async def events():
        try:
            while not await request.is_disconnected():
                try:
                    e = await asyncio.to_thread(q.get, True, HEARTBEAT)
                except Exception:  # noqa: BLE001 - the queue's Empty: a keep-alive (and a turn that ended unseen)
                    if not turn.started and not parts.main.running(chat_id):
                        return
                    yield ": alive\n\n"
                    continue
                said_events, ended = turn.translate(e)
                for name, data in said_events:
                    yield _sse(name, data)
                if ended:
                    return
        finally:
            parts.bus.unsubscribe(chat_id, q)
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/chats/{chat_id}/messages")
def send(chat_id: str, body: TextIn, request: Request) -> StreamingResponse:
    chat = _chat_row(request, chat_id)
    ws, _ = P(request).workspace(chat["workspace"])
    attached = [ws.resolve(p) for p in body.files if ws.exists(p)]
    level = Level.parse(body.level).value
    return _follow(request, chat_id, lambda: P(request).main.send(chat_id, body.text.strip(), level, attached))


@router.post("/chats/{chat_id}/steer", status_code=202)
def steer(chat_id: str, body: TextIn, request: Request) -> dict:
    """Words the user sent while a turn works: they wait above the message box and join the turn before its next
    step (the turn's stream says so) - one message at a time."""
    _chat_row(request, chat_id)
    if not P(request).main.steer(chat_id, body.text.strip(), Level.parse(body.level).value):
        raise HTTPException(409, "A message is already waiting to join this work: delete it to send another.")
    return {"queued": True}


@router.delete("/chats/{chat_id}/steer")
def unsteer(chat_id: str, request: Request) -> dict:
    """The waiting message, taken back before the turn took it in (removed: [] - it had joined already)."""
    _chat_row(request, chat_id)
    return {"removed": P(request).main.unsteer(chat_id)}


@router.post("/chats/{chat_id}/answer")
def answer(chat_id: str, body: AnswerIn, request: Request) -> StreamingResponse:
    _chat_row(request, chat_id)
    main = P(request).main
    waiting = main.waiting(chat_id)
    if waiting is None:
        raise HTTPException(409, "No question is waiting for an answer.")
    card = waiting["card"]
    if card["type"] == "approval":
        given = {"approved": body.answer is not None and body.answer.strip().lower() == ALLOW.lower()}
    else:
        given = {"skipped": True} if body.answer is None else {"text": body.answer}
    return _follow(request, chat_id, lambda: main.answer(chat_id, given), already=True)


@router.get("/chats/{chat_id}/stream")
def follow(chat_id: str, request: Request) -> StreamingResponse:
    _chat_row(request, chat_id)
    return _follow(request, chat_id, already=P(request).main.running(chat_id))


# ---------------------------------------------------------------- files (v1's items: the id is the path)
def item(ws, path: str) -> dict:
    e = ws.entry(path)
    meta = e.get("meta") or {}
    kind = {"table": "table", "image": "image"}.get(kind_of(path), "file")
    keep = {k: meta[k] for k in ("pages", "words", "passages", "width", "height", "caption") if meta.get(k)}
    return {"id": path, "name": path, "kind": kind, "by": e.get("by"), "bytes": e.get("bytes"),
            "updated_at": e.get("updated"), "versions": len(ws.versions(path)), **keep,
            **({"was": e["was"]} if e.get("was") else {}),  # its names before a move: old answers' links find it
            **({"memory": True} if path.casefold() == AGENT_FILE else {})}


def _ws(request: Request, ws_id: str):
    _ws_row(request, ws_id)
    return P(request).workspace(ws_id)


def _real(ws, path: str) -> str:
    try:
        return ws.resolve(path)
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc


@router.get("/workspaces/{ws_id}/items")
def items(ws_id: str, request: Request) -> list[dict]:
    ws, _ = _ws(request, ws_id)
    paths = sorted(ws.paths(), key=lambda p: p.casefold() != AGENT_FILE)  # agent.md first: the project's memory
    return [item(ws, p) for p in paths]


@router.get("/workspaces/{ws_id}/find")
def find(ws_id: str, q: str, request: Request) -> dict:
    ws, index = _ws(request, ws_id)
    try:
        out = rag_search.search_knowledge(index, q, "files", results="files", ws=ws).result
    except ToolError as exc:
        raise HTTPException(422, exc.message) from exc
    named = [p for p in ws.paths() if q.casefold() in p.casefold()]
    found = {f["path"]: f for f in out.get("files", [])}
    files = [{"id": p, "path": p, **({"line": found[p].get("matched")} if p in found else {})}
             for p in dict.fromkeys([*named, *found])]
    return {"found": len(files), "files": files}


@router.post("/workspaces/{ws_id}/files", status_code=201)
async def upload(ws_id: str, file: UploadFile, request: Request) -> dict:
    ws, index = _ws(request, ws_id)
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {settings.max_upload_mb} MB.")
    try:
        path = ws.put(Path(file.filename or "upload").name, data, by="user", strict=False, unique=True)
    except ToolError as exc:
        raise HTTPException(422, exc.message) from exc
    indexer_for(ws, index).request()  # in the background: the upload returns at once
    return item(ws, path)


@router.delete("/workspaces/{ws_id}/items/{path:path}", status_code=204)
def delete_item(ws_id: str, path: str, request: Request) -> Response:
    ws, index = _ws(request, ws_id)
    real = _real(ws, path)
    if real.casefold() == AGENT_FILE:
        raise HTTPException(409, "agent.md is Zen's memory: clear its text instead.")
    ws.delete(real)
    unindex(index, real)
    return Response(status_code=204)


@router.delete("/workspaces/{ws_id}/working")
def clear_working(ws_id: str, request: Request) -> dict:
    ws, index = _ws(request, ws_id)
    gone = ws.paths(WORK)
    for p in gone:
        ws.delete(p)
    shutil.rmtree(ws.files / WORK, ignore_errors=True)
    indexer_for(ws, index).request()
    return {"deleted": len(gone)}


# the item routes: GET .../items/<path>/<what> - the path may hold slashes (charts/sales.chart.json)
@router.get("/workspaces/{ws_id}/items/{path:path}/file")
def item_file(ws_id: str, path: str, request: Request, text: bool = False) -> Response:
    """The file as it is - or ``text``: its words for the page to show and edit, whatever its encoding (textfile.py)."""
    ws, _ = _ws(request, ws_id)
    disk = ws.disk_path(_real(ws, path))
    if text:
        return _as_text(disk.read_bytes())
    mime = mimetypes.guess_type(disk.name)[0] or "application/octet-stream"
    if path.lower().endswith(".chart.json"):
        from harness.tools import chart_image
        try:
            return JSONResponse(chart_image.spec_of(ws, disk.relative_to(ws.files).as_posix()),
                                headers={"Cache-Control": "no-cache", **SAFE})
        except ValueError:
            mime = "application/json"
    picture = suffix(path) in IMAGE
    return FileResponse(disk, media_type=mime, headers={"Cache-Control": "no-cache", **({} if picture else SAFE)})


def _as_text(data: bytes) -> Response:
    return Response(text_of(data).replace("\r\n", "\n"), media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-cache", **SAFE})


@router.get("/workspaces/{ws_id}/items/{path:path}/preview")
def item_preview(ws_id: str, path: str, request: Request) -> Response:
    ws, _ = _ws(request, ws_id)
    real = _real(ws, path)
    shot = files_tool.preview_path(ws, real)
    if not shot.is_file() or shot.stat().st_mtime < ws.disk_path(real).stat().st_mtime:
        raise HTTPException(404, "No picture of this page.")
    return FileResponse(shot, media_type="image/png", headers={**SAFE, "Cache-Control": "no-cache"})


@router.get("/workspaces/{ws_id}/items/{path:path}/png")
def item_png(ws_id: str, path: str, request: Request) -> Response:
    """A chart file drawn as a picture, to download (the page draws the chart itself; chart_image.py the picture)."""
    from harness.tools import chart_image
    ws, _ = _ws(request, ws_id)
    real = _real(ws, path)
    if not chart_image.is_chart(real):
        raise HTTPException(404, "Not a chart.")
    png = chart_image.picture_of(ws, real)
    if png is None:
        raise HTTPException(422, "This chart can't be drawn as a picture.")
    return FileResponse(png, media_type="image/png", filename=Path(real).name.removesuffix(".chart.json") + ".png",
                        headers=SAFE)


@router.get("/workspaces/{ws_id}/items/{path:path}/csv")
def item_csv(ws_id: str, path: str, request: Request) -> Response:
    """A chart file's numbers as a table, to download: what each kind draws, one row a point (chart_image.table_of)."""
    import csv
    import io
    from urllib.parse import quote

    from harness.tools import chart_image
    ws, _ = _ws(request, ws_id)
    real = _real(ws, path)
    try:
        columns, rows = chart_image.table_of(chart_image.spec_of(ws, real))
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(422, "Not a chart file.") from exc
    out = io.StringIO()
    csv.writer(out).writerows([columns, *rows])
    name = Path(real).name.removesuffix(".chart.json") + ".csv"
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={**SAFE, "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@router.get("/workspaces/{ws_id}/items/{path:path}/rows")
def item_rows(ws_id: str, path: str, request: Request, limit: int = 50) -> dict:
    ws, _ = _ws(request, ws_id)
    disk = ws.disk_path(_real(ws, path))
    try:
        df, sheets = tables.read_table(disk), tables.sheets(disk)
    except Exception as exc:  # noqa: BLE001 - not a table pandas reads
        raise HTTPException(422, f"{path} can't be read as a table: {exc}") from exc
    head = df.head(max(1, min(limit, 500)))
    return jsonable({"columns": [str(c) for c in df.columns],
                     "rows": head.astype(object).where(head.notna(), None).values.tolist(), "total_rows": len(df),
                     **({"sheets": sheets} if len(sheets) > 1 else {})})  # an Excel file's: the first is shown


@router.get("/workspaces/{ws_id}/items/{path:path}/versions")
def item_versions(ws_id: str, path: str, request: Request) -> list[dict]:
    ws, _ = _ws(request, ws_id)
    return ws.versions(_real(ws, path), same=True)


@router.get("/workspaces/{ws_id}/items/{path:path}/versions/{version}")
def item_version(ws_id: str, path: str, version: str, request: Request, text: bool = False) -> Response:
    """An earlier version's content, as the file itself is served (shown in the viewer's Versions, never run)."""
    ws, _ = _ws(request, ws_id)
    real = _real(ws, path)
    try:
        data = ws.version(real, version)
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc
    if text:
        return _as_text(data)
    mime = mimetypes.guess_type(real)[0] or "application/octet-stream"
    return Response(data, media_type=mime, headers={"Cache-Control": "no-cache", **SAFE})


@router.post("/workspaces/{ws_id}/items/{path:path}/restore")
def item_restore(ws_id: str, path: str, body: Version, request: Request) -> dict:
    ws, index = _ws(request, ws_id)
    try:
        real = ws.restore(_real(ws, path), body.version)
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc
    indexer_for(ws, index).request()
    return {"id": real, "name": real, "versions": len(ws.versions(real))}


@router.put("/workspaces/{ws_id}/items/{path:path}/text")
def item_text(ws_id: str, path: str, body: TextBody, request: Request) -> dict:
    ws, index = _ws(request, ws_id)
    real = _real(ws, path)
    try:
        data = files_tool.render(ws, real, body.text)
        if data == body.text.encode("utf-8"):  # a text (not a Word file built from it): in the file's own encoding
            data = as_it_was(ws.read_bytes(real), body.text)  # and line ends
        ws.put(real, data, by="user")
    except ToolError as exc:
        raise HTTPException(422, exc.message) from exc
    indexer_for(ws, index).request()
    return {"file": real, "bytes": len(data)}


@router.post("/workspaces/{ws_id}/items/{path:path}/console")
def item_console(ws_id: str, path: str, request: Request) -> dict:
    ws, _ = _ws(request, ws_id)
    try:
        session = console.start(ws, _real(ws, path))
    except ToolError as exc:
        raise HTTPException(422, exc.message) from exc
    return {"session": session.id, "name": session.path}


@router.get("/workspaces/{ws_id}/consoles")
def consoles(ws_id: str, request: Request) -> list[dict]:
    """The programs running in the project now, for a page that reloaded (or the app, reopened): each one's session,
    its file and how long it has run."""
    ws, _ = _ws(request, ws_id)
    now = time.monotonic()
    return [{"session": s.id, "path": s.path, "seconds": round(now - s.started, 1)} for s in console.running(ws)]


def _session(request: Request, ws_id: str, session_id: str) -> console.Session:
    ws, _ = _ws(request, ws_id)
    try:
        return console.get(session_id, ws)
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc


@router.get("/workspaces/{ws_id}/console/{session_id}")
def console_follow(ws_id: str, session_id: str, request: Request, start: int = 0) -> StreamingResponse:
    """The session's events from ``start`` (a page that reconnects gets the rest): out, err, in, end."""
    session = _session(request, ws_id, session_id)

    def body():
        for event in session.follow(max(0, start)):
            if event is None:
                yield ": still running\n\n"
                continue
            e = dict(event)
            if e["type"] == "end":
                e["files"] = [made(f) for f in e.get("files") or []]
            yield _sse(e.pop("type"), e)
    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/workspaces/{ws_id}/console/{session_id}/input")
def console_input(ws_id: str, session_id: str, body: Line, request: Request) -> dict:
    try:
        _session(request, ws_id, session_id).type(body.line)
    except ToolError as exc:
        raise HTTPException(409, exc.message) from exc
    return {"ok": True}


@router.post("/workspaces/{ws_id}/console/{session_id}/stop")
def console_stop(ws_id: str, session_id: str, request: Request) -> dict:
    _session(request, ws_id, session_id).stop()
    return {"ok": True}


# ---------------------------------------------------------------- the web, shown (display only)
@router.get("/web/image")
def web_image(url: str) -> Response:
    from harness.tools import web, webpage
    found = webpage._fetch_image(url, web.PICTURE_BYTES, None, None, allow_svg=False)
    if not found:
        raise HTTPException(404, "No picture there.")
    return Response(found[0], media_type=found[1], headers={**SAFE, "Cache-Control": "max-age=86400"})


@router.get("/web/icon")
def web_icon(page: str, favicon: str | None = None) -> Response:
    from harness.tools import webpage
    found = webpage.fetch_icon(page, favicon)
    if not found:
        raise HTTPException(404, "No icon.")
    return Response(found[0], media_type=found[1], headers={**SAFE, "Cache-Control": "max-age=86400"})
