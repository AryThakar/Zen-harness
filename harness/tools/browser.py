# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A real browser for the pages a plain read can't get - a page drawn by JavaScript, or one a site shows only
to browsers - through Playwright MCP (Microsoft's MCP server for Playwright, Apache 2.0) and the official
MCP Python SDK.

    McpServer   one MCP server run over stdio: started on first use, closed when idle, one call at a time.
                Generic - another MCP server later is a setting, not code.
    page(url)   the browser's reading of one page: (final address, title, HTML). web_fetch puts the HTML
                through the same extraction as a plain read (webpage.py), so the browser changes how a page is
                fetched, never what the model reads - no accessibility snapshot, no screenshot.
    try_page    a page Zen wrote, opened and used: its errors, and its picture for the model and the chat's card.

The browser: the installed Edge (settings.browser_channel), headless, an in-memory profile (no cookies or
logins kept), its own user agent (it says it is headless: no stealth, no proxy - a site that refuses it is
reported as blocked). Only public addresses: the address is checked before the browser opens it and the page
it ends on after (a redirect to this computer is refused, and its HTML never read); this computer's own
services are also blocked inside the browser, though Playwright says that list is no security boundary.
Nothing it downloads is kept: its output folder is emptied after every page.
Settings: ASSISTANT_PLAYWRIGHT_MCP, the folder Playwright MCP is installed in (npm install @playwright/mcp; run
by node), or its cli.js; empty, there is no browser, and such pages are reported as before.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import json
import logging
import shutil
import tempfile
import threading
from pathlib import Path

from harness.config import settings

log = logging.getLogger(__name__)

IDLE = 300  # seconds without a call before the server (and its browser) is closed
CALL_TIMEOUT = 60  # seconds for one tool call
APP_PORTS = (8000, 8001, 8002)  # the desktop app's port and the development ones
START_TIMEOUT = 60
SETTLE_MS = 1200  # a page drawn by JavaScript gets this long after it loads, before its HTML is taken
READ_HTML = (f"async () => {{ await new Promise(r => setTimeout(r, {SETTLE_MS})); "
             "return document.documentElement.outerHTML; }")


class McpError(RuntimeError):
    """The MCP server could not do it; the message says why."""


class McpServer:
    """One MCP server over stdio, owned by a thread of its own: an asyncio task enters the SDK's client and
    session and serves calls from a queue until it has been idle for ``idle`` seconds (the SDK's task groups
    must be left by the task that entered them, so one task does it all)."""

    def __init__(self, name: str, command: str, args: list[str], idle: float = IDLE):
        self.name, self.command, self.args, self.idle = name, command, args, idle
        self._lock = threading.Lock()  # one call at a time: one browser, one page
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._thread: threading.Thread | None = None
        self._error: Exception | None = None

    def call(self, tool: str, arguments: dict, timeout: float = CALL_TIMEOUT) -> str:
        """The tool's text result; McpError when it fails or the server can't run."""
        with self._lock:
            for attempt in (1, 2):  # the server may have closed itself (idle) just now: start it once more
                self._start()
                future: concurrent.futures.Future = concurrent.futures.Future()
                self._loop.call_soon_threadsafe(self._queue.put_nowait, (tool, arguments, timeout, future))
                try:
                    return future.result(timeout + 5)
                except _Closed:
                    if attempt == 2:
                        raise McpError(f"{self.name} closed before it answered.") from None
                except concurrent.futures.TimeoutError:
                    self._stop()
                    raise McpError(f"{self.name} did not answer within {timeout:g} s.") from None
        raise AssertionError("unreachable")

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        ready = threading.Event()
        self._error = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._own(ready),),
                                        name=f"mcp-{self.name}", daemon=True)
        self._thread.start()
        if not ready.wait(START_TIMEOUT) or self._error is not None:
            self._stop()
            raise McpError(f"{self.name} could not start: {self._error or 'no answer'}")

    def _stop(self) -> None:
        if self._thread is not None and self._thread.is_alive() and self._loop is not None:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
            self._thread.join(15)
        self._thread = None

    async def _own(self, ready: threading.Event) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._queue = asyncio.Queue()
        try:
            async with stdio_client(StdioServerParameters(command=self.command, args=self.args)) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    ready.set()
                    while True:
                        try:
                            item = await asyncio.wait_for(self._queue.get(), self.idle)
                        except asyncio.TimeoutError:
                            break  # idle: close the server and its browser; the next call starts them again
                        if item is None:
                            break
                        tool, arguments, timeout, future = item
                        try:
                            result = await asyncio.wait_for(session.call_tool(tool, arguments), timeout)
                            text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
                            if getattr(result, "is_error", False):
                                future.set_exception(McpError(text.strip() or f"{tool} failed"))
                            else:
                                future.set_result(text)
                        except Exception as exc:  # noqa: BLE001 - the caller gets it
                            future.set_exception(McpError(f"{tool}: {exc}") if not isinstance(exc, McpError) else exc)
        except Exception as exc:  # noqa: BLE001 - starting failed, or the server went away
            self._error = exc
            log.warning("MCP server %s stopped: %s", self.name, exc)
        finally:
            ready.set()
            while not self._queue.empty():  # calls that came in as it closed: their callers start it again
                item = self._queue.get_nowait()
                if item is not None:
                    item[3].set_exception(_Closed())


class _Closed(Exception):
    pass


# ---------------------------------------------------------------- the browser

_browser: McpServer | None = None
_output: Path | None = None
_made = threading.Lock()


def _cli() -> Path | None:
    """Playwright MCP's cli.js: the setting names it, or the folder it was installed in (npm install @playwright/mcp)."""
    path = Path(settings.playwright_mcp) if settings.playwright_mcp else None
    if path is not None and path.is_dir():
        path = path / "node_modules" / "@playwright" / "mcp" / "cli.js"
    return path if path is not None and path.is_file() else None


def available() -> bool:
    return _cli() is not None and shutil.which("node") is not None


def _server() -> McpServer:
    global _browser, _output
    with _made:
        if _browser is None:
            _output = Path(tempfile.mkdtemp(prefix="zen-browser-"))
            # this app's own addresses (the desktop app's port, and the development ones): a page can't reach Zen
            local = sorted(f"http://{host}:{port}" for host in ("127.0.0.1", "localhost") for port in APP_PORTS)
            _browser = McpServer("the browser", "node", [
                str(_cli()), "--headless", "--browser", settings.browser_channel, "--isolated",
                "--snapshot-mode", "none", "--image-responses", "omit", "--block-service-workers",
                "--timeout-navigation", "30000", "--output-dir", str(_output), "--blocked-origins", ";".join(local)])
            atexit.register(_browser.close)
        return _browser


def page(url: str, check) -> tuple[str, str | None, str]:
    """(final address, title, HTML) of one page as the browser shows it. ``check(url)`` refuses an address
    that isn't public (web._check_public): before the browser opens it, and the page it ends on."""
    check(url)
    browser = _server()
    try:
        opened = browser.call("browser_navigate", {"url": url})
        final = _field(opened, "Page URL") or url
        check(final)
        html = _result(browser.call("browser_evaluate", {"function": READ_HTML}))
        return final, _field(opened, "Page Title"), html
    finally:
        _empty(_output)  # nothing it downloaded or saved is kept


# A page Zen wrote, tried before it is called ready (measured 2026-10-17: a cup game parsed but its Start button died on
# 'sleep is not defined', and Zen said "Click Start Game"). It runs under the chat frame's own policy (web/js/files.js,
# SEALED: nothing loads from anywhere) and a head like the one the chat gives it (zenHead there: the theme's colours and
# a page storage; PAGE_HEAD here, the dark theme's), with dialogs answered so none can stop the try. Its picture is
# taken as it opens (the card in the chat shows it, and the model sees it); then its controls are clicked and the keys
# a game is played with pressed, for TRY_SECONDS at most, and its errors kept - thrown, or a promise that failed. Only
# what holds for any page is judged: an error is an error. Whether it looks or plays right is for the model to see in
# its picture - guesses about games (words like "Game Over" on show, a canvas of one colour, tiles by their class
# names) were dropped 2026-12-06: each fitted one game, and their false alarms sent Zen fixing code that worked.
PAGE_POLICY = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
               "img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; "
               "frame-src 'none'")
CATCH = ("<script>window.__errs=[];addEventListener('error',e=>__errs.push(String(e.message)+(e.lineno?' (line '+e.lineno"
         "+')':'')));addEventListener('unhandledrejection',e=>__errs.push(String(e.reason&&e.reason.message||e.reason)));"
         "window.alert=()=>{};window.confirm=()=>true;window.prompt=()=>'';</script>")
# the dark theme's colours (web/app.css, :root and its black block), as zenHead gives a page in the chat
PAGE_HEAD = ("<style>:root{--zen-bg:#0f0f0f;--zen-ink:#ececec;--zen-muted:#b4b4b4;--zen-line:rgba(255,255,255,.11);"
             "--zen-accent:#ececec;--zen-on-accent:#0d0d0d;--zen-green:#30d158;--zen-blue:#409cff;--zen-red:#ff6961;"
             "--zen-orange:#ffb340;--zen-yellow:#ffd60a;--zen-purple:#da8fff;color-scheme:dark}"
             "*,*::before,*::after{box-sizing:border-box}html,body{margin:0}body{background:var(--zen-bg);"
             "color:var(--zen-ink);font:16px/1.5 'Segoe UI',system-ui,sans-serif}</style>"
             "<script>(()=>{const d={},s={getItem:k=>k in d?d[k]:null,setItem:(k,v)=>{d[k]=String(v)},"
             "removeItem:k=>{delete d[k]},clear:()=>{for(const k in d)delete d[k]},key:i=>Object.keys(d)[i]??null,"
             "get length(){return Object.keys(d).length}};try{localStorage.length}catch(e){"
             "Object.defineProperty(window,'localStorage',{value:s,configurable:true})}})()</script>")
TRY_SECONDS = 10
VIEW = {"width": 720, "height": 450}  # the chat lays a page out at least this wide (files.js DESIGN_W)
TALLEST = 1_200  # the picture as it opens: the page's whole height, up to this (measured 2026-12-05: a 720x450
                 # picture cut a tall card off, and the model spent three rounds shrinking it to fit the picture);
                 # not more: the server reads a picture in at most 560 tokens, so a taller one loses detail
HEIGHT = ("() => String(Math.ceil(Math.max(document.documentElement.scrollHeight, "
          "document.body ? document.body.scrollHeight : 0)))")
CLICK_THROUGH = """async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), end = Date.now() + %d;
  const clicked = [], seen = {};
  await wait(500);
  const keys = ['Enter', ' ', 'ArrowUp', 'ArrowRight', 'ArrowLeft', 'ArrowDown', 'w', 'a', 'd'];
  for (let round = 0; round < 2 && !window.__errs.length && Date.now() < end; round++) {
    const targets = [...document.querySelectorAll('button, input[type=button], input[type=submit], [onclick], '
      + '[role=button], canvas')].filter(e => e.offsetParent !== null && !e.disabled);
    // many controls of one kind (a grid's cells) are one control many times over: three of each are clicked
    for (const el of targets) {
      if (Date.now() > end) break;
      const kind = el.tagName + '.' + el.className;
      if ((seen[kind] = (seen[kind] || 0) + 1) > 3 && el.tagName !== 'BUTTON') continue;
      el.click();
      clicked.push((el.textContent || el.getAttribute('aria-label') || el.className || el.tagName).trim().slice(0, 30));
      await wait(300);
      if (window.__errs.length) break;
    }
    for (const key of keys) {
      if (window.__errs.length || Date.now() > end) break;
      for (const type of ['keydown', 'keyup']) {
        const e = new KeyboardEvent(type, {key, code: key === ' ' ? 'Space' : key.length > 1 ? key : 'Key' + key.toUpperCase(), bubbles: true});
        (document.activeElement || document.body).dispatchEvent(e);
      }
      await wait(150);
    }
  }
  await wait(600);
  return JSON.stringify({errors: window.__errs.slice(0, 5), clicked});
}""" % (TRY_SECONDS * 1000)


def try_page(html: str, shot: Path | None = None, card: Path | None = None) -> dict | None:
    """{errors, clicked}: the page opened headless, its controls clicked and keys pressed, the errors it threw.
    shot: where its picture as it opens is saved, at its whole height (the model sees all of it); card: where its first
    screen is saved, at the window's own size - the chat's card (measured 2026-12-06: a game centred in its window,
    taken at its whole height, came out with its title cut off at the top). None without a browser, or when the try
    itself failed (then nothing is claimed either way)."""
    if not available():
        return None
    import base64
    page = f'<meta http-equiv="Content-Security-Policy" content="{PAGE_POLICY}">{CATCH}{PAGE_HEAD}{html}'
    url = "data:text/html;base64," + base64.b64encode(page.encode("utf-8")).decode("ascii")
    browser = _server()
    try:
        browser.call("browser_resize", VIEW)
        browser.call("browser_navigate", {"url": url})
        if card is not None:
            _picture(browser, card)
        tall = _height(browser)
        if tall > VIEW["height"]:
            browser.call("browser_resize", {"width": VIEW["width"], "height": tall})
        if shot is not None:
            _picture(browser, shot, 0.3 if card is not None else 0.8)  # its first frames are drawn already
        return json.loads(_result(browser.call("browser_evaluate", {"function": CLICK_THROUGH},
                                               timeout=TRY_SECONDS + 15)))
    except (McpError, ValueError, TypeError):
        return None
    finally:
        try:  # web pages are read at the browser's usual size
            browser.call("browser_resize", {"width": 1280, "height": 720})
        except McpError:
            pass
        _empty(_output)


def _height(browser: McpServer) -> int:
    """The page's whole height at 720 px wide, up to TALLEST (VIEW's when it can't be read)."""
    try:
        return max(VIEW["height"], min(int(float(_result(browser.call("browser_evaluate", {"function": HEIGHT})))),
                                       TALLEST))
    except (McpError, ValueError, TypeError):
        return VIEW["height"]


def _picture(browser: McpServer, shot: Path, wait: float = 0.8) -> None:
    """The page as it opens, a moment after (its first frames drawn), saved to shot; nothing when it can't be taken."""
    taken = _output / "page.png"
    try:
        browser.call("browser_wait_for", {"time": wait})
        browser.call("browser_take_screenshot", {"type": "png", "filename": str(taken)})
        if taken.is_file():
            shot.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(taken, shot)
    except (McpError, OSError):
        pass


def _field(text: str, name: str) -> str | None:
    line = next((ln for ln in text.splitlines() if ln.strip().startswith(f"- {name}:")), None)
    value = line.split(":", 1)[1].strip() if line else ""
    return value or None


def _result(text: str) -> str:
    """The value browser_evaluate returned: the JSON after its '### Result' heading."""
    at = text.find("### Result")
    if at < 0:
        raise McpError("The browser gave no page.")
    start = text.find('"', at)
    try:
        value, _ = json.JSONDecoder().raw_decode(text, start)
    except (ValueError, IndexError) as exc:
        raise McpError("The browser's page could not be read.") from exc
    return str(value)


def _empty(folder: Path | None) -> None:
    if folder is None or not folder.is_dir():
        return
    for item in folder.iterdir():
        shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
