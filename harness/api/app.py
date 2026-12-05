# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The app: FastAPI routes, the event stream the page reads, and the wiring of the parts.

    uvicorn harness.api.app:app          then open http://127.0.0.1:8000

The page sends and the server answers at once: the reply as it is written, its steps and the cards that wait for the
user reach the page through one server-sent event stream per chat (the event bus).

Safety (kept from v1): requests only at this computer's own names (DNS rebinding), changes only from this app's own
page (another site can't upload or delete here), files served with a sandboxing Content-Security-Policy.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from harness.agents.events import EventBus
from harness.agents.main import Main
from harness.config import settings
from harness.model import (ContextTooLong, Endpoint, Level, ModelClient, ModelUnavailable, check, estimate_tokens, load,
                           parse_code, save)
from harness.rag.embed import kaggle_embedder
from harness.rag.index import SearchIndex
from harness.rag.ingest import remove as unindex
from harness.rag.indexer import indexer_for, indexer_of
from harness.store import Store
from harness.tools.core import ToolError
from harness.tools.workspace import WORK, Workspace

WEB = Path(__file__).resolve().parent.parent.parent / "web"
PAGE = WEB / "index.html"
SAFE = {"Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"}
HEARTBEAT = 15  # seconds: a quiet stream says it is alive


# ---------------------------------------------------------------- the model: one endpoint, one client per chat's stop
class NoModel:
    """Before a Zen code is pasted: every call says how to connect."""
    slot_tokens = 168_448
    cancel = None

    def complete(self, *a, **k):
        raise ModelUnavailable("Zen isn't connected to its model: paste the Kaggle notebook's Zen code (Settings).")

    def count_tokens(self, messages, tools=None, level=None):
        return estimate_tokens(messages, tools)


class ModelHub:
    def __init__(self, settings_file: str):
        self.settings_file = settings_file
        self.endpoint: Endpoint | None = load(settings_file)
        self._clients: dict = {}
        self._lock = threading.Lock()
        self.indexes: list[SearchIndex] = []

    def model_for(self, cancel):
        if self.endpoint is None:
            return NoModel()
        with self._lock:
            if id(cancel) not in self._clients:
                self._clients[id(cancel)] = ModelClient(self.endpoint, slot=0, cancel=cancel)
            return self._clients[id(cancel)]

    def embedder(self):
        return kaggle_embedder(self.endpoint) if self.endpoint else None

    def connect(self, endpoint: Endpoint) -> None:
        save(self.settings_file, endpoint)
        with self._lock:
            self.endpoint, self._clients = endpoint, {}
        for index in self.indexes:
            index.embedder = self.embedder()
            indexer = indexer_of(index)
            if indexer is not None:
                indexer.request()  # passages stored while the search model was off get their vectors


# ---------------------------------------------------------------- the parts, wired
class Parts:
    def __init__(self, store: Store, model_for, embedder_for=None, checkpoints: str | Path | None = None):
        self.store, self.bus = store, EventBus()
        self._workspaces: dict[str, tuple[Workspace, SearchIndex]] = {}
        self._embedder_for = embedder_for or (lambda: None)
        self.main = Main(store, self.open_workspace, model_for, self.bus, checkpoints=checkpoints)
        self.indexes: list[SearchIndex] = []

    def open_workspace(self, chat: dict) -> tuple[Workspace, SearchIndex]:
        return self.workspace(chat["workspace"])

    def workspace(self, ws_id: str) -> tuple[Workspace, SearchIndex]:
        if ws_id not in self._workspaces:
            folder = self.store.folder(ws_id)
            ws = Workspace(folder)
            index = SearchIndex(folder / "index.db", self._embedder_for())
            self.indexes.append(index)
            indexer_for(ws, index).request()  # in the background: opening a workspace never waits on it
            self._workspaces[ws_id] = (ws, index)
        return self._workspaces[ws_id]


# ---------------------------------------------------------------- safety middleware (v1's)
class OwnAddressOnly:
    def __init__(self, app, testing: bool = False):
        self.app, self.names = app, {"127.0.0.1", "localhost"} | ({"testserver"} if testing else set())

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            host = dict(scope["headers"]).get(b"host", b"").decode("latin-1")
            if urlsplit(f"//{host}").hostname not in self.names:
                await JSONResponse({"detail": "Zen answers only at its own address (127.0.0.1 or localhost)."},
                                   status_code=400)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class SameSiteOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):
            headers = dict(scope["headers"])
            origin = headers.get(b"origin", b"").decode("latin-1")
            if origin and urlsplit(origin).netloc != headers.get(b"host", b"").decode("latin-1"):
                await JSONResponse({"detail": "Requests from another site are refused."}, status_code=403)(
                    scope, receive, send)
                return
        await self.app(scope, receive, send)


class PageFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# ---------------------------------------------------------------- bodies
class Named(BaseModel):
    name: str


class Message(BaseModel):
    text: str
    level: str = "low"
    attached: list[str] = []


class Pins(BaseModel):
    pins: list[str]


class Answer(BaseModel):
    approved: bool | None = None
    choice: str | None = None
    text: str | None = None
    skipped: bool = False


class Code(BaseModel):
    code: str


def create_app(parts: Parts | None = None, hub: ModelHub | None = None) -> FastAPI:
    """The app. Tests pass their own parts (a store in a temporary folder, scripted models)."""
    testing = parts is not None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if parts is None:
            the_hub = hub or ModelHub(settings.model_settings)
            app.state.hub = the_hub
            app.state.parts = Parts(Store(settings.data_dir), the_hub.model_for, the_hub.embedder)
            the_hub.indexes = app.state.parts.indexes
            app.state.parts.main.restore()
        else:
            app.state.parts, app.state.hub = parts, hub
        yield

    app = FastAPI(title=f"{settings.assistant_name} v2", version="2.0.0", lifespan=lifespan,
                  description="One agent on one self-hosted model, with retrieval, a Python sandbox and the web.")
    app.add_middleware(SameSiteOnly)
    app.add_middleware(OwnAddressOnly, testing=testing)
    if WEB.exists():
        app.mount("/static", PageFiles(directory=WEB), name="static")

    P = lambda request: request.app.state.parts  # noqa: E731

    def chat_or_404(request: Request, chat_id: str) -> dict:
        chat = P(request).store.chat(chat_id)
        if chat is None:
            raise HTTPException(404, "No such chat.")
        return chat

    def ws_or_404(request: Request, ws_id: str) -> Workspace:
        if P(request).store.workspace(ws_id) is None:
            raise HTTPException(404, "No such workspace.")
        return P(request).workspace(ws_id)[0]

    @app.get("/", include_in_schema=False)
    def page() -> Response:
        if not PAGE.exists():
            return JSONResponse({"detail": "The page isn't built yet."}, status_code=404)
        return FileResponse(PAGE, media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok"}

    # ------------------------------------------------------------------ the model
    @app.get("/api/status", tags=["model"])
    def status(request: Request) -> dict:
        hub_ = request.app.state.hub
        if hub_ is None or hub_.endpoint is None:
            return {"model": "not connected", "message": "Paste the Kaggle notebook's Zen code.", "levels": LEVELS}
        model = hub_.model_for(None)
        state, message = model.health()
        return {"model": state, "message": message, "slot_tokens": model.slot_tokens, "levels": LEVELS}

    @app.post("/api/zen-code", tags=["model"])
    def zen_code(body: Code, request: Request) -> dict:
        endpoint = parse_code(body.code)
        if endpoint is None:
            raise HTTPException(400, "That isn't a Zen code: copy the whole line from the notebook's last cell.")
        good, said = check(endpoint)
        if not good:
            raise HTTPException(400, said)
        request.app.state.hub.connect(endpoint)
        return {"model": said}

    # ------------------------------------------------------------------ workspaces and chats
    @app.get("/api/workspaces", tags=["chats"])
    def workspaces(request: Request) -> list[dict]:
        return P(request).store.workspaces()

    @app.post("/api/workspaces", status_code=201, tags=["chats"])
    def new_workspace(body: Named, request: Request) -> dict:
        return P(request).store.create_workspace(body.name.strip()[:80] or "Project")

    @app.delete("/api/workspaces/{ws_id}", status_code=204, tags=["chats"])
    def delete_workspace(ws_id: str, request: Request) -> Response:
        P(request)._workspaces.pop(ws_id, None)
        if not P(request).store.delete_workspace(ws_id):
            raise HTTPException(404, "No such workspace.")
        return Response(status_code=204)

    @app.get("/api/workspaces/{ws_id}/chats", tags=["chats"])
    def chats(ws_id: str, request: Request) -> list[dict]:
        ws_or_404(request, ws_id)
        return P(request).store.chats(ws_id)

    @app.post("/api/workspaces/{ws_id}/chats", status_code=201, tags=["chats"])
    def new_chat(ws_id: str, request: Request) -> dict:
        ws_or_404(request, ws_id)
        return P(request).store.create_chat(ws_id)

    @app.delete("/api/chats/{chat_id}", status_code=204, tags=["chats"])
    def delete_chat(chat_id: str, request: Request) -> Response:
        chat = chat_or_404(request, chat_id)
        _, index = P(request).workspace(chat["workspace"])
        index.remove("chat", chat_id)
        P(request).store.delete_chat(chat_id)
        return Response(status_code=204)

    @app.get("/api/chats/{chat_id}/messages", tags=["chats"])
    def messages(chat_id: str, request: Request) -> dict:
        chat = chat_or_404(request, chat_id)
        return {"chat": chat, "messages": P(request).store.messages(chat_id)}

    @app.post("/api/chats/{chat_id}/messages", status_code=202, tags=["chats"])
    def send(chat_id: str, body: Message, request: Request) -> dict:
        chat_or_404(request, chat_id)
        if not body.text.strip():
            raise HTTPException(400, "The message is empty.")
        P(request).main.send(chat_id, body.text, Level.parse(body.level).value, body.attached)
        return {"queued": True}

    @app.post("/api/chats/{chat_id}/answer", status_code=202, tags=["chats"])
    def answer(chat_id: str, body: Answer, request: Request) -> dict:
        chat_or_404(request, chat_id)
        P(request).main.answer(chat_id, body.model_dump(exclude_none=True))
        return {"queued": True}

    @app.put("/api/chats/{chat_id}/pins", tags=["chats"])
    def pins(chat_id: str, body: Pins, request: Request) -> dict:
        """The files pinned to the chat: what in them matches each message goes with every turn (agents/snapshot.py)."""
        chat = chat_or_404(request, chat_id)
        ws, _ = P(request).workspace(chat["workspace"])
        try:
            wanted = list(dict.fromkeys(ws.resolve(p) for p in body.pins))
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        main = P(request).main
        for path in chat["pins"]:
            if path not in wanted:
                main.set_pin(chat_id, path, False)
        for path in wanted:
            if path not in P(request).store.chat(chat_id)["pins"]:
                main.set_pin(chat_id, path, True)
        return {"pins": P(request).store.chat(chat_id)["pins"]}

    @app.post("/api/chats/{chat_id}/stop", status_code=202, tags=["chats"])
    def stop(chat_id: str, request: Request) -> dict:
        chat_or_404(request, chat_id)
        P(request).main.stop(chat_id)
        return {"stopping": True}

    @app.get("/api/chats/{chat_id}/stream", tags=["chats"])
    async def stream(chat_id: str, request: Request) -> StreamingResponse:
        chat_or_404(request, chat_id)
        bus = P(request).bus
        q = bus.subscribe(chat_id)

        async def events():
            try:
                yield "retry: 2000\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.to_thread(q.get, True, HEARTBEAT)
                        yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                    except Exception:  # noqa: BLE001 - the queue's Empty: a heartbeat
                        yield ": alive\n\n"
            finally:
                bus.unsubscribe(chat_id, q)
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ files
    @app.get("/api/workspaces/{ws_id}/files", tags=["files"])
    def files(ws_id: str, request: Request) -> list[dict]:
        ws = ws_or_404(request, ws_id)
        return [{"path": p, **{k: ws.entry(p).get(k) for k in ("by", "bytes", "updated", "created")},
                 **ws.entry(p).get("meta", {})} for p in ws.paths()]

    @app.post("/api/workspaces/{ws_id}/files", status_code=201, tags=["files"])
    async def upload(ws_id: str, file: UploadFile, request: Request) -> dict:
        ws = ws_or_404(request, ws_id)
        data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
        if len(data) > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"Files up to {settings.max_upload_mb} MB.")
        try:
            path = ws.put(file.filename or "upload", data, by="user", strict=False, unique=True)
        except ToolError as exc:
            raise HTTPException(400, exc.message) from exc
        indexer_for(ws, P(request).workspace(ws_id)[1]).request()  # returns at once; GET .../index shows progress
        return {"path": path, "bytes": len(data)}

    @app.get("/api/workspaces/{ws_id}/files/{path:path}", tags=["files"])
    def file(ws_id: str, path: str, request: Request) -> Response:
        ws = ws_or_404(request, ws_id)
        try:
            disk = ws.disk_path(path)
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        mime = mimetypes.guess_type(disk.name)[0] or "application/octet-stream"
        headers = {"Cache-Control": "no-cache", **({} if mime.startswith("image/") else SAFE)}
        if path.lower().endswith(".chart.json"):
            mime = "application/json"
        return FileResponse(disk, media_type=mime, headers=headers)

    @app.delete("/api/workspaces/{ws_id}/files/{path:path}", status_code=204, tags=["files"])
    def delete_file(ws_id: str, path: str, request: Request) -> Response:
        """The user deletes a file from the file panel (their own action: no approval)."""
        ws = ws_or_404(request, ws_id)
        try:
            real = ws.resolve(path)
            ws.delete(real)
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        unindex(P(request).workspace(ws_id)[1], real)
        return Response(status_code=204)

    @app.delete("/api/workspaces/{ws_id}/working", tags=["files"])
    def clear_working(ws_id: str, request: Request) -> dict:
        """Zen's scratch files (work/) - deleted at once; the page asks first."""
        ws = ws_or_404(request, ws_id)
        gone = [p for p in ws.paths(WORK)]
        for p in gone:
            ws.delete(p)
        shutil.rmtree(ws.files / WORK, ignore_errors=True)
        indexer_for(ws, P(request).workspace(ws_id)[1]).request()
        return {"deleted": len(gone)}

    @app.get("/api/workspaces/{ws_id}/index", tags=["files"])
    def index_state(ws_id: str, request: Request) -> dict:
        """The search index: what is being indexed now, and how many passages each kind of source has."""
        ws = ws_or_404(request, ws_id)
        index = P(request).workspace(ws_id)[1]
        sources = ("document", "code", "chart", "image", "table", "chat", "web")
        return {**indexer_for(ws, index).state, "passages": {s: index.count((s,)) for s in sources}}

    # ------------------------------------------------------------------ the web, shown (display only, never saved)
    @app.get("/api/web/image", tags=["web"])
    def web_image(url: str) -> Response:
        """A picture from the web that a reply shows by its address: fetched by this server (public addresses only,
        every redirect checked, at most 10 MB, PNG/JPEG/WebP/GIF), served sealed, never kept in the workspace."""
        from harness.tools import web, webpage
        found = webpage._fetch_image(url, web.PICTURE_BYTES, None, None, allow_svg=False)
        if not found:
            raise HTTPException(404, "No picture there.")
        data, mime = found
        return Response(data, media_type=mime, headers={**SAFE, "Cache-Control": "max-age=86400"})

    @app.get("/api/web/icon", tags=["web"])
    def web_icon(page: str, favicon: str | None = None) -> Response:
        """A site's icon, for a source the reply cites."""
        from harness.tools import webpage
        found = webpage.fetch_icon(page, favicon)
        if not found:
            raise HTTPException(404, "No icon.")
        data, mime = found
        return Response(data, media_type=mime, headers={**SAFE, "Cache-Control": "max-age=86400"})

    # ------------------------------------------------------------------ traces (evals, a developer's view)
    @app.get("/api/chats/{chat_id}/traces", tags=["evals"])
    def traces(chat_id: str, request: Request) -> list[dict]:
        chat_or_404(request, chat_id)
        return P(request).store.traces(chat_id)

    return app


LEVELS = [{"value": "low", "label": "Low", "hint": "quick replies and most everyday work"},
          {"value": "high", "label": "High", "hint": "deeper thinking: analyses, programs, research"},
          {"value": "max", "label": "Max", "hint": "the hardest problems; slowest"}]

app = create_app()
