# SPDX-License-Identifier: Apache-2.0
"""The app: the parts wired together, the safety middleware, and the page with its API (api/page.py).

    uvicorn harness.api.app:app          then open http://127.0.0.1:8000

The page sends and the server answers at once: the reply as it is written, its steps and the cards that wait for the
user reach the page as server-sent events (the event bus, translated in api/page.py). One API, /assistant/..., is
what the page, the desktop launcher and the tests use.

Safety (kept from v1): requests only at this computer's own names (DNS rebinding), changes only from this app's own
page (another site can't upload or delete here), files served with a sandboxing Content-Security-Policy.
"""

from __future__ import annotations

import mimetypes
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from harness.agents.events import EventBus
from harness.agents.main import Main
from harness.api import page as page_api
from harness.config import settings
from harness.model import Endpoint, ModelClient, ModelUnavailable, estimate_tokens, load, save
from harness.rag.embed import kaggle_embedder
from harness.rag.index import SearchIndex
from harness.rag.indexer import indexer_for, indexer_of
from harness.store import Store
from harness.tools import files as files_tool
from harness.tools.core import ToolError
from harness.tools.workspace import Workspace

# Scripts as scripts, whatever this Windows says: its file-type table (the registry, which Python's mimetypes reads)
# often lacks .mjs and on some machines gives .js as text/plain - and a module served as text/plain is refused
# (measured 2026-12-06: PDF.js's pdf.min.mjs, so PDFs fell back to the browser's own viewer)
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")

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
        self._opening = threading.Lock()  # a project is opened once: two copies would each keep a file list of their own
        self._embedder_for = embedder_for or (lambda: None)
        self.main = Main(store, self.open_workspace, model_for, self.bus, checkpoints=checkpoints)
        self.indexes: list[SearchIndex] = []

    def open_workspace(self, chat: dict) -> tuple[Workspace, SearchIndex]:
        return self.workspace(chat["workspace"])

    def workspace(self, ws_id: str) -> tuple[Workspace, SearchIndex]:
        with self._opening:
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


def create_app(parts: Parts | None = None, hub: ModelHub | None = None) -> FastAPI:
    """The app: the page, its API (api/page.py, /assistant/...) and the safety middleware. Tests pass their own parts
    (a store in a temporary folder, scripted models)."""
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

    app = FastAPI(title=f"{settings.assistant_name} v2", version="2.0.1", lifespan=lifespan,
                  description="One agent on one self-hosted model, with retrieval, a Python sandbox and the web.")
    app.add_middleware(SameSiteOnly)
    app.add_middleware(OwnAddressOnly, testing=testing)
    if WEB.exists():
        app.mount("/static", PageFiles(directory=WEB), name="static")

    @app.exception_handler(ToolError)
    def not_done(request, exc: ToolError) -> JSONResponse:
        """What a tool would say - a file open in another program, a name that is taken - said by the page."""
        return JSONResponse({"detail": exc.message}, status_code=409)

    app.include_router(page_api.router)  # the one API: what the page, the desktop launcher and the tests use

    @app.get("/", include_in_schema=False)
    def page() -> Response:
        if not PAGE.exists():
            return JSONResponse({"detail": "The page isn't built yet."}, status_code=404)
        return FileResponse(PAGE, media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok"}

    return app


app = create_app()
