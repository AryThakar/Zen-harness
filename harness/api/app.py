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
from pydantic import BaseModel, Field

from harness.agents.events import EventBus
from harness.agents.main import MAX_PINS, Main
from harness.api import page as page_api
from harness.config import settings
from harness.model import (ContextTooLong, Endpoint, Level, ModelClient, ModelUnavailable, check, estimate_tokens, load,
                           parse_code, save)
from harness.rag.embed import kaggle_embedder
from harness.rag.index import SearchIndex
from harness.rag.ingest import remove as unindex
from harness.rag.indexer import indexer_for, indexer_of
from harness.store import Store
from harness.rag import search as rag_search
from harness.tools import console, registry
from harness.tools import files as files_tool
from harness.tools.core import ToolError, jsonable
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
            files_tool.ensure_agent_md(ws)  # the project's memory, in the drawer's Memory section from the start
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


class Version(BaseModel):
    version: str = Field(max_length=80)


class Text(BaseModel):
    text: str = Field(max_length=2_000_000)


class Line(BaseModel):
    line: str = Field(max_length=2_000)


class Run(BaseModel):
    path: str


class Theme(BaseModel):
    theme: str = Field(pattern="^(dark|light)$")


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
    app.include_router(page_api.router)  # the page's own contract (v1's /assistant routes): api/page.py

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

    @app.get("/api/tools", tags=["model"])
    def tool_labels() -> dict:
        """How the page names each step ('Reading a page' / 'Read a page')."""
        return registry.labels()

    @app.put("/api/window-theme", status_code=204, tags=["model"])
    def window_theme(body: Theme) -> Response:
        """The desktop app's own window takes the page's theme for its title bar (desktop/Zen.cs reads it)."""
        path = Path(settings.data_dir) / "window-theme"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body.theme, encoding="utf-8")
        return Response(status_code=204)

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

    @app.patch("/api/workspaces/{ws_id}", tags=["chats"])
    def rename_workspace(ws_id: str, body: Named, request: Request) -> dict:
        ws_or_404(request, ws_id)
        P(request).store.rename_workspace(ws_id, body.name.strip() or "Project")
        return P(request).store.workspace(ws_id)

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
        if len(wanted) > MAX_PINS:
            raise HTTPException(409, f"At most {MAX_PINS} files can be pinned to a chat: unpin one first.")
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

    @app.get("/api/workspaces/{ws_id}/find", tags=["files"])
    def find(ws_id: str, q: str, request: Request) -> dict:
        """The files drawer's search: the agent's own search, each matching file once - by name, what is in it and
        its meaning."""
        ws, index = P(request).workspace(ws_id)
        try:
            out = rag_search.search_knowledge(index, q, "files", results="files", ws=ws)
        except ToolError as exc:
            raise HTTPException(422, exc.message) from exc
        named = [p for p in ws.paths() if q.casefold() in p.casefold()]  # a name that holds the words, first
        found = {f["path"]: f for f in out.result.get("files", [])}
        return {"files": [{"path": p, **({k: v for k, v in found[p].items() if k != "path"} if p in found else {})}
                          for p in dict.fromkeys([*named, *found])]}

    @app.get("/api/workspaces/{ws_id}/versions/{path:path}", tags=["files"])
    def versions(ws_id: str, path: str, request: Request) -> list[dict]:
        """A file's earlier versions, newest first (kept before each change, the last 10)."""
        try:
            return ws_or_404(request, ws_id).versions(path)
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc

    @app.post("/api/workspaces/{ws_id}/restore/{path:path}", tags=["files"])
    def restore(ws_id: str, path: str, body: Version, request: Request) -> dict:
        """An earlier version made the current one; the current one is kept as a version (a restore can be undone)."""
        ws = ws_or_404(request, ws_id)
        try:
            real = ws.restore(path, body.version)
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        indexer_for(ws, P(request).workspace(ws_id)[1]).request()
        return {"path": real, "versions": len(ws.versions(real))}

    @app.get("/api/workspaces/{ws_id}/rows/{path:path}", tags=["files"])
    def rows(ws_id: str, path: str, request: Request, limit: int = 50) -> dict:
        """A table's first rows, for the file panel's grid."""
        import pandas as pd
        ws = ws_or_404(request, ws_id)
        try:
            real = ws.resolve(path)
            disk = ws.disk_path(real)
            ext = disk.suffix.lower()
            df = (pd.read_parquet(disk) if ext == ".parquet" else pd.read_excel(disk) if ext in (".xlsx", ".xlsm", ".xls")
                  else pd.read_csv(disk, sep=None, engine="python"))
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        except Exception as exc:  # noqa: BLE001 - not a table pandas reads
            raise HTTPException(422, f"{path} can't be read as a table: {exc}") from exc
        head = df.head(max(1, min(limit, 500)))
        return jsonable({"columns": [str(c) for c in df.columns],
                         "rows": head.astype(object).where(head.notna(), None).values.tolist(), "total_rows": len(df)})

    @app.put("/api/workspaces/{ws_id}/text/{path:path}", tags=["files"])
    def save_text(ws_id: str, path: str, body: Text, request: Request) -> dict:
        """The user's own edit of a text file, from the file panel: saved as it is (the version before is kept)."""
        ws = ws_or_404(request, ws_id)
        try:
            real = ws.resolve(path)
            data = files_tool.render(ws, real, body.text)
            ws.put(real, data, by="user")
        except ToolError as exc:
            raise HTTPException(422, exc.message) from exc
        indexer_for(ws, P(request).workspace(ws_id)[1]).request()
        return {"path": real, "bytes": len(data)}

    @app.get("/api/workspaces/{ws_id}/preview/{path:path}", tags=["files"])
    def preview(ws_id: str, path: str, request: Request) -> Response:
        """A page Zen wrote, as it opened when it was tried in the browser - its card in the chat shows it. None for a
        page changed since (its next try takes a new one)."""
        ws = ws_or_404(request, ws_id)
        try:
            real = ws.resolve(path)
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc
        shot = files_tool.preview_path(ws, real)
        if not shot.is_file() or shot.stat().st_mtime < ws.disk_path(real).stat().st_mtime:
            raise HTTPException(404, "No picture of this page.")
        return FileResponse(shot, media_type="image/png", headers={**SAFE, "Cache-Control": "no-cache"})

    # ------------------------------------------------------------------ the console: a Python file run by the user
    @app.post("/api/workspaces/{ws_id}/console", tags=["files"])
    def console_start(ws_id: str, body: Run, request: Request) -> dict:
        ws = ws_or_404(request, ws_id)
        try:
            session = console.start(ws, body.path)
        except ToolError as exc:
            raise HTTPException(422, exc.message) from exc
        return {"session": session.id, "path": session.path}

    @app.get("/api/workspaces/{ws_id}/console/{session_id}", tags=["files"])
    async def console_follow(ws_id: str, session_id: str, request: Request, start: int = 0) -> StreamingResponse:
        session = _console(request, ws_id, session_id)
        events = session.follow(start)

        async def stream():
            while not await request.is_disconnected():
                event = await asyncio.to_thread(next, events, "done")
                if event == "done":
                    return
                yield ": alive\n\n" if event is None else f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/workspaces/{ws_id}/console/{session_id}/input", tags=["files"])
    def console_input(ws_id: str, session_id: str, body: Line, request: Request) -> dict:
        try:
            _console(request, ws_id, session_id).type(body.line)
        except ToolError as exc:
            raise HTTPException(409, exc.message) from exc
        return {"typed": True}

    @app.post("/api/workspaces/{ws_id}/console/{session_id}/stop", tags=["files"])
    def console_stop(ws_id: str, session_id: str, request: Request) -> dict:
        _console(request, ws_id, session_id).stop()
        return {"stopping": True}

    def _console(request: Request, ws_id: str, session_id: str) -> console.Session:
        try:
            return console.get(session_id, ws_or_404(request, ws_id))
        except ToolError as exc:
            raise HTTPException(404, exc.message) from exc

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
