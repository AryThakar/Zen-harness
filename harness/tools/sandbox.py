# SPDX-License-Identifier: Apache-2.0
"""run_python: the universal tool. The model's code runs in a separate Python process, in the workspace's folder, so
it opens files by their paths (pd.read_csv('sales.csv')), with the data libraries installed (INSTALLED).

The rules, enforced by an audit hook inside the process (kept from v1):
- the network is refused (data comes in through web_fetch and download, which the user approves);
- reading outside the workspace and Python's own installation, writing anywhere but the workspace, listing other
  folders, starting programs - refused;
- the user's own files and agent.md are read-only (changing them is write/edit, which asks the user) - refused by
  the hook for Python's own writers, and read-only on disk for native ones (workspace.py);
- deleting or moving a workspace file is refused (delete asks the user);
- a file about to change keeps its version before (once a run).
The hook sees what Python opens, not what a library's native code opens: DuckDB, Polars or OpenCV writing over the
agent's own file is found by the scan after the run, but its version before isn't kept (the user's files can't be
written that way at all: read-only on disk).
A clean environment (no keys), a time limit that kills the whole process tree, matplotlib off-screen.
This is process isolation for one user's own assistant, not a security boundary against hostile code.

v2 upgrades (05-limits-tools-thinking.md):
- **Runs can overlap** (two chats of one workspace): every run has its own folder, and the audit hook records each
  file opened for writing - so no lock and no before/after scan of the whole workspace decide what a run made (a scan
  stays as the fallback for native writers the hook can't see, such as pyarrow's).
- **Time**: 120 s by default, up to 600 for long work (a model fit, a simulation) - the user sees it running and can
  stop it.
- **Output kept, not cut**: a long printout is saved whole in ``work/`` and shown by its start and its end.
- ``zen.chart()`` writes a chart file the page draws live in the app's theme; plain matplotlib gets Zen's style.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from harness.config import settings

from .core import PAGE_CHARS, ToolError, ToolResult, failed, ok
from .workspace import Workspace, version_dir

TIME = (120, 600)  # seconds: (default, most)
WORK_DIR = "work"
MAX_CODE = 50_000
MAX_NEW_FILES = 50
MAX_FILE_BYTES = settings.max_upload_mb * 1024 * 1024
HEAD_TAIL = PAGE_CHARS // 2
MPL_CACHE = Path(tempfile.gettempdir()) / "zen-harness-matplotlib"
MPL_NOTICE = re.compile(r"^Matplotlib is building the font cache; this may take a moment\.\r?\n?", re.M)
LIBRARIES = ("numpy", "pandas", "scipy", "sklearn", "statsmodels", "matplotlib", "seaborn", "sympy", "networkx",
             "polars", "xgboost", "lightgbm", "imblearn", "cv2", "skimage", "PIL", "nltk",
             "openpyxl", "xlrd", "xlsxwriter", "docx", "pptx", "pypdf", "duckdb", "pyarrow", "tabulate")
INSTALLED = tuple(name for name in LIBRARIES if importlib.util.find_spec(name))
# Mid-tone colours that read on the dark and the light theme alike (pictures can't follow a theme switch; charts
# made with zen.chart() do).
PALETTE = ["#5a8dee", "#e0913a", "#2fa98c", "#e05a87", "#9a7ef0", "#3fa7d6"]
NO_INTERNET = ("Scripts have no internet: nothing can be fetched from a script. A web page is read with web_fetch, "
               "a file comes in with download (the user approves it); then a script opens it by its path.")

PRELUDE = r'''# --- set up by run_python ---
import json as _json, os as _os, sys as _sys, shutil as _shutil, datetime as _dt, atexit as _atexit
_WS = {ws!r}
_FILES = _os.path.join(_WS, "files")
def _norm(p):
    return _os.path.normcase(_os.path.realpath(p))
_HERE = _norm(_os.getcwd())
_WRITABLE = [_HERE, _norm(_os.environ.get("TEMP") or _os.getcwd()), _norm({mpl!r})]
_READ = [_norm(p) for p in {{_WS, _os.getcwd(), _sys.prefix, _sys.base_prefix, _sys.exec_prefix, {mpl!r},
                             _os.path.join(_os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")}}]
_TRACKED = {{_norm(_os.path.join(_FILES, p)): slug for p, slug in {tracked!r}.items()}}
_PROTECTED = {{_norm(_os.path.join(_FILES, p)) for p in {protected!r}}}
_kept, _written = set(), set()
_WRITE_FLAGS = _os.O_WRONLY | _os.O_RDWR | _os.O_APPEND | _os.O_CREAT | _os.O_TRUNC
_CHANGE = {{"os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.chmod", "os.truncate", "os.utime", "os.link",
           "os.symlink", "shutil.rmtree"}}
_GONE = {{"os.remove", "os.rmdir", "os.link", "os.symlink", "shutil.rmtree"}}
_PROGRAMS = {{"subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.spawn", "os.posix_spawn",
             "_winapi.CreateProcess", "os.listdrives", "os.listvolumes", "os.listmounts"}}
_NET = {{"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.sendto",
        "socket.sendmsg"}}
_LOOPBACK = {{"127.0.0.1", "::1", "localhost"}}
_checking = False

def _local_pair(event, args):
    # a socket pair inside this process (an event loop on Windows), not the network
    if event == "socket.getaddrinfo":
        return str(args[0]) in _LOOPBACK
    address = args[1] if len(args) > 1 else None
    return (isinstance(address, tuple) and len(address) >= 2 and str(address[0]) in _LOOPBACK
            and isinstance(address[1], int) and address[1] >= 49152)

def _path(p):
    if isinstance(p, int) or p is None:
        return None
    try:
        return _norm(_os.fsdecode(_os.fspath(p)))
    except (TypeError, ValueError, OSError):
        return None

def _inside(p, roots):
    p = _path(p)
    return p is None or any(p == r or p.startswith(r.rstrip(_os.sep) + _os.sep) for r in roots)

def _refuse(what):
    _sys.stderr.write(f"[refused] {{what}}\n")
    raise PermissionError(f"{{what}}: files on the user's computer are off limits. Use the workspace's files by "
                          "their paths (pd.read_csv('sales.csv')) and files this script writes.")

def _not_here(why):
    _sys.stderr.write(f"[not allowed] {{why}}\n")
    raise PermissionError(why)

def _keep(p):
    # a file about to change: its version before is kept, once per run
    if p in _kept or not _os.path.exists(p):
        return
    _kept.add(p)
    folder = _os.path.join(_WS, ".zen", "versions", _TRACKED[p])
    _os.makedirs(folder, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    _shutil.copyfile(p, _os.path.join(folder, stamp + _os.path.splitext(p)[1]))

def _guard(event, args):
    global _checking
    if _checking or not (event == "open" or event in _CHANGE or event in _PROGRAMS or event in _NET
                         or event in ("os.listdir", "os.scandir")):
        return
    _checking = True
    try:
        if event in _PROGRAMS:
            _refuse("Starting programs is not allowed")
        if event in _NET and not _local_pair(event, args):
            _sys.stderr.write("[refused] the internet\n")
            raise PermissionError("Scripts have no internet access.")
        if event == "open":
            path, mode, flags = (tuple(args) + (None, None))[:3]
            writes = bool(mode and any(c in str(mode) for c in "wax+")) or bool((flags or 0) & _WRITE_FLAGS)
            if not _inside(path, _WRITABLE if writes else _READ):
                _refuse(f"{{'Writing' if writes else 'Reading'}} {{path}}")
            p = _path(path)
            if writes and p in _PROTECTED:
                _not_here(f"{{_os.path.basename(p)}} is the user's own file: a script never changes it - write the "
                          "result to a new file (changing theirs is write or edit, which asks them).")
            if writes and p in _TRACKED:
                _keep(p)
            if writes and p and p.startswith(_norm(_FILES) + _os.sep):
                _written.add(p)
        elif event in ("os.listdir", "os.scandir"):
            if args and not _inside(args[0], _READ):
                _refuse(f"Listing {{args[0]}}")
        else:
            paths = [a for a in args if isinstance(a, (str, bytes, _os.PathLike))]
            for a in paths:
                if not _inside(a, _WRITABLE):
                    _refuse(f"Changing {{a}}")
            norm = [_path(a) for a in paths]
            if any(p in _PROTECTED for p in norm):
                _not_here("The user's own files are read-only to scripts.")
            if event in _GONE or (event == "os.rename" and norm and norm[0] in _TRACKED):
                if any(p in _TRACKED for p in norm):
                    _not_here("Deleting or moving a workspace file is not done by a script: delete asks the user.")
            for p in norm:
                if p in _TRACKED:
                    _keep(p)
            if event == "os.rename" and len(norm) > 1 and norm[1]:
                _written.add(norm[1])
    finally:
        _checking = False

def _report_written():
    global _checking
    _checking = True  # the sandbox's own record of what the script wrote, outside the script's reach
    with open({written!r}, "w", encoding="utf-8") as f:
        _json.dump(sorted(_written), f)
_atexit.register(_report_written)
_sys.addaudithook(_guard)

import builtins as _builtins, types as _types
_open = _builtins.open

def path(name):
    """Where a workspace file is, by its path in any case: open(zen.path('Notes.md'))."""
    want = str(name).replace("\\", "/").strip().strip("/").casefold()
    for p in {tracked!r}:
        if p.casefold() == want or p.rsplit("/", 1)[-1].casefold() == want:
            return _os.path.join(_FILES, p)
    raise FileNotFoundError(f"No file {{name!r}} in the workspace.")

_CHARTS = ("line", "area", "bar", "scatter", "histogram", "pie", "forecast")

def chart(type, x, y=None, series=None, title=None, x_label=None, y_label=None, forecast_x=None, forecast=None,
          low=None, high=None, good=None):
    """A chart the page draws live in the app's theme: chart('line', x=[...], y=[...], title='...'), or several
    lines or bars with series=[{{'name': 'A', 'y': [...]}}, ...]. A forecast: chart('forecast', x=past periods,
    y=their values, forecast_x=the periods ahead, forecast=the predictions, low=..., high=... - its 80% range), and
    good='up' or 'down': which way is good for this number (sales up, costs down) - the app colours the forecast by it.
    Saved as charts/<title>.chart.json; returns its path - place it in your reply with ![caption](that path). Data
    only: the app chooses the colours."""
    import re as _re
    if type not in _CHARTS:
        raise ValueError(f"chart type must be one of {{', '.join(_CHARTS)}}")
    tolist = lambda v: v.tolist() if hasattr(v, "tolist") else list(v)
    spec = {{"chart": type, "title": str(title or y_label or "chart"), "x": tolist(x), "x_label": x_label,
            "y_label": y_label}}
    if type == "forecast":
        if y is None or forecast_x is None or forecast is None:
            raise ValueError("a forecast needs x and y (the history) and forecast_x and forecast (what is ahead)")
        if (low is None) != (high is None):
            raise ValueError("give low and high together (the range), or neither")
        if good not in (None, "up", "down"):
            raise ValueError("good is 'up' (more is better: sales) or 'down' (less is better: costs), or left out")
        spec.update(y=tolist(y), forecast_x=tolist(forecast_x), forecast=tolist(forecast))
        if good:
            spec["good"] = good
        if low is not None:
            spec.update(low=tolist(low), high=tolist(high))
        for name in ("forecast", "low", "high"):
            if name in spec and len(spec[name]) != len(spec["forecast_x"]):
                raise ValueError(f"forecast_x has {{len(spec['forecast_x'])}} periods but {{name}} has {{len(spec[name])}}")
    elif series is not None:
        spec["series"] = [{{"name": str(s["name"]), "y": tolist(s["y"])}} for s in series]
    elif y is not None:
        spec["y"] = tolist(y)
    else:
        raise ValueError("chart needs y (the values) or series")
    for s in spec.get("series") or [{{"y": spec.get("y")}}]:
        if len(s["y"]) != len(spec["x"]):
            raise ValueError(f"x has {{len(spec['x'])}} values but y has {{len(s['y'])}}")
    slug = "-".join(_re.findall(r"[a-z0-9]+", spec["title"].lower()))[:40].strip("-") or "chart"
    _os.makedirs("charts", exist_ok=True)
    name = f"charts/{{slug}}.chart.json"
    with _open(name, "w", encoding="utf-8") as f:
        _json.dump(spec, f, default=str)
    return name

_zen = _types.ModuleType("zen", "Zen's two helpers: chart(...) for a themed live chart, path(name) for a file.")
_zen.chart, _zen.path = chart, path
_sys.modules["zen"] = _zen

try:  # Zen's style for plain matplotlib: colours that read on both themes, a transparent background
    import matplotlib as _mpl
    _mpl.rcParams.update({{"axes.prop_cycle": _mpl.cycler(color={palette!r}), "figure.facecolor": "none",
                          "axes.facecolor": "none", "savefig.transparent": True, "text.color": "#808080",
                          "axes.labelcolor": "#808080", "xtick.color": "#808080", "ytick.color": "#808080",
                          "axes.edgecolor": "#a0a0a0", "axes.spines.top": False, "axes.spines.right": False,
                          "axes.grid": True, "grid.color": "#80808033", "figure.dpi": 110}})
except ImportError:
    pass
try:
    import pandas as _pd_display
    _pd_display.set_option("display.width", 250)
    _pd_display.set_option("display.max_columns", 50)
    _pd_display.set_option("display.max_colwidth", 80)
except ImportError:
    pass
import warnings as _warnings
_warnings.filterwarnings("ignore", message=".*non-interactive, and thus cannot be shown")

def _save_figures():
    # figures left open (plt.show() draws nothing here) are saved, unless the script saved pictures itself
    plt = _sys.modules.get("matplotlib.pyplot")
    if plt is None or any(p.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".webp")) for p in _written):
        return
    folder = {figures!r}
    _os.makedirs(folder, exist_ok=True)
    for n in plt.get_fignums():
        plt.figure(n).savefig(_os.path.join(folder, f"figure_{{n}}.png"), bbox_inches="tight")

# the project's own modules import as in plain Python (main.py's "import helper"): its folder and the script's, after
# the libraries - -I leaves both out, and a project file named like a library never hides it
for _dir in (_os.getcwd(), _os.path.join(_os.getcwd(), _os.path.dirname({name!r}))):
    if _dir not in _sys.path:
        _sys.path.append(_dir)

try:
    with _open({script!r}, encoding="utf-8") as _f:
        _code = compile(_f.read(), {name!r}, "exec")
    exec(_code, {{"__name__": "__main__"}})
except SystemExit as _exit:
    if _exit.code in (None, 0):
        _save_figures()
    raise
else:
    _save_figures()
'''


def run_python(ws: Workspace, code: str | None = None, *, file: str | None = None, input: str | None = None,
               timeout: int | None = None, work: str = "work", protected=()):
    """Run Python - ``code``, or a workspace .py ``file`` - and report what it printed, its errors and the files it
    wrote. ``input``: what a person would type, one line per input() call. ``work``: the scratch folder, where a
    long printout is saved whole. ``protected``: more paths the script may read but not change."""
    name = None
    if file:
        name = ws.resolve(file)
        code = ws.read_bytes(name).decode("utf-8", errors="replace")
    code = str(code or "")
    if not code.strip():
        raise ToolError("run_python needs code (or file: a .py file in the workspace).", field="code")
    if len(code) > MAX_CODE:
        raise ToolError(f"code is longer than {MAX_CODE:,} characters: write it to a .py file and run the file.",
                        field="code")
    default, most = TIME
    timeout = max(1, min(int(timeout or default), most))
    (ws.files / work).mkdir(parents=True, exist_ok=True)  # the scratch folder is always there
    run_dir = ws.zen / "runs" / uuid.uuid4().hex[:12]
    argv = _prepare(ws, code, name, run_dir, work, protected)
    before = _snapshot(ws.files)
    run = _Run(ws.root, work)
    started_wall = time.time()
    started = time.perf_counter()
    typed = bool(input)
    proc = subprocess.Popen(argv, cwd=ws.files, env=_env(run_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.PIPE if typed else subprocess.DEVNULL, **_new_group())
    timed_out = False
    try:
        out, err = proc.communicate(input=(input if input.endswith("\n") else input + "\n").encode("utf-8")
                                    if typed else None, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, err = proc.communicate()
    seconds = round(time.perf_counter() - started, 2)
    others = run.end()
    files, notes = _register(ws, run_dir, before, started_wall, (work, others) if others else None)
    output = out.decode("utf-8", "replace")
    errors = _own_errors(err.decode("utf-8", "replace"), ws, run_dir)
    result: dict = {"exit_code": proc.returncode, "seconds": seconds, "output": _shown(ws, output, work, "output")}
    if errors.strip():
        result["errors"] = _shown(ws, errors, work, "errors")
    if files:
        result["files"] = files
    if notes:
        result["not_kept"] = notes
    _cleanup(run_dir)
    if timed_out:
        return failed(f"Stopped after {timeout} s (the time limit). Make the script faster or smaller"
                      + (f", or run it with a longer timeout (up to {most} s)." if timeout < most else "."), **result)
    if proc.returncode != 0:
        result["error"] = "The script raised an error (see errors): fix the code and run it again." + _hint(errors, ws, code)
        return _error_result(result)
    if "[refused] the internet" in errors:
        result["note"] = NO_INTERNET
    return ok(result, files=files)


def start(ws: Workspace, code: str, name: str, run_dir: Path) -> tuple[subprocess.Popen, dict, float]:
    """A program started for the console (console.py): the same set-up and rules as a run, its output unbuffered (each
    print and input() prompt comes as it is written) and its input open for the lines the user types. Returns the
    process, the folder as it was and when it started - for finish() when it ends."""
    argv = _prepare(ws, code, name, run_dir, WORK_DIR)
    before, wall = _snapshot(ws.files), time.time()
    proc = subprocess.Popen([argv[0], "-u", *argv[1:]], cwd=ws.files, env=_env(run_dir), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_new_group())
    return proc, before, wall


def finish(ws: Workspace, run_dir: Path, before: dict, started: float) -> list[str]:
    """What a console's program wrote, registered as a run's files are; its folder cleared."""
    files, _ = _register(ws, run_dir, before, started)
    _cleanup(run_dir)
    return files


def stop(proc: subprocess.Popen) -> None:
    _kill_tree(proc)


def own_errors(errors: str, ws: Workspace, run_dir: Path) -> str:
    return _own_errors(errors, ws, run_dir)


def _error_result(result: dict):
    return ToolResult("failed", result, list(result.get("files") or []))


def _prepare(ws: Workspace, code: str, name: str | None, run_dir: Path, work: str, extra=()) -> list[str]:
    (run_dir / "tmp").mkdir(parents=True, exist_ok=True)
    MPL_CACHE.mkdir(parents=True, exist_ok=True)
    tracked = {p: version_dir(p) for p in ws.paths()}  # each file's version folder, named as the workspace names it
    protected = [str(p.relative_to(ws.files)).replace("\\", "/") for p in ws.protected()] + list(extra)
    script = str((run_dir / "script.py").resolve())
    (run_dir / "_cell.py").write_text(PRELUDE.format(
        ws=str(ws.root.resolve()), script=script, name=name or "script.py", tracked=tracked, protected=protected,
        mpl=str(MPL_CACHE.resolve()), written=str((run_dir / "written.json").resolve()), palette=PALETTE,
        figures=work), encoding="utf-8")
    # as it is (newline=""): a file saved on Windows has "\r\n", which Windows' text mode would write as "\r\r\n" - two
    # line ends to Python, every line number doubled (2026-12-08: an error on line 6 was shown on line 11, and Ask Zen
    # to fix sent that line)
    (run_dir / "script.py").write_text(code, encoding="utf-8", newline="")
    # -B: no bytecode written - -I (isolated) ignores PYTHONDONTWRITEBYTECODE, and a library without its cache (the
    # Windows app ships none) would try to write one beside itself on every import, refused by the guard each time
    return [sys.executable, "-I", "-B", "-X", "utf8", str((run_dir / "_cell.py").resolve())]


class _Run:
    """Which runs of a workspace overlapped: while two chats' scripts run at once, a file changed during the run is
    not necessarily this run's, so the fallback scan keeps to this run's work folder, less the other runs' ones."""
    _active: dict[str, set] = {}
    _guard = threading.Lock()

    def __init__(self, root: Path, work: str):
        self.key, self.work, self.others = str(root.resolve()), work, set()
        with self._guard:
            active = self._active.setdefault(self.key, set())
            for other in active:
                other.others.add(work)
                self.others.add(other.work)
            active.add(self)

    def end(self) -> set:
        with self._guard:
            self._active[self.key].discard(self)
        return self.others


def _register(ws: Workspace, run_dir: Path, before: dict, started: float,
              only: tuple[str, set] | None = None) -> tuple[list[str], list[str]]:
    """The files this run wrote - the audit hook's record, plus (the fallback) files changed during the run that
    the hook couldn't see (native writers) - adopted through the workspace's one write path. ``only``: the run
    overlapped others - (this run's work folder, the others' work folders): the fallback keeps to its own."""
    try:
        recorded = json.loads((run_dir / "written.json").read_text("utf-8"))
    except (OSError, ValueError):
        recorded = []
    after = _snapshot(ws.files)
    real = {os.path.normcase(str(p)): p for p in after}  # the hook records paths in normal case; files keep theirs
    hooked = {real[os.path.normcase(r)] for r in recorded if os.path.normcase(r) in real}
    native = {p for p, sig in after.items() if before.get(p) != sig and sig[1] / 1e9 >= started - 1}
    if only is not None:
        mine = (ws.files / only[0]).resolve()
        theirs = [(ws.files / w).resolve() for w in only[1] if w != only[0]]
        native = {p for p in native if mine in p.parents and not any(t in p.parents for t in theirs)}
        if only[0] in only[1]:  # another run shared this folder: a changed file can't be told apart - the hook's own
            native = set()      # record (exact) is all that counts

    found = sorted(hooked | native)
    files, notes = [], []
    root = ws.files.resolve()
    for p in found:
        try:
            rel = p.relative_to(root).as_posix()
        except ValueError:
            continue
        if any(part.startswith(".") or part == "__pycache__" for part in rel.split("/")):
            continue
        new = not ws.exists(rel)
        if new and (len(files) >= MAX_NEW_FILES or p.stat().st_size > MAX_FILE_BYTES):
            p.unlink(missing_ok=True)
            notes.append(f"{rel}: not kept (at most {MAX_NEW_FILES} new files a run, {settings.max_upload_mb} MB each)")
            continue
        try:
            files.append(ws.adopt(rel, by="assistant"))
        except (ToolError, OSError) as exc:
            notes.append(f"{rel}: not kept ({exc})")
    return files, notes


def _shown(ws: Workspace, text: str, work: str, what: str) -> str:
    """A printout as the model reads it: whole when it fits a page; else its start and its end, and the whole saved
    in the work folder (rule R1: page, never cut)."""
    text = MPL_NOTICE.sub("", text)
    if len(text) <= PAGE_CHARS:
        return text
    path = ws.put(f"{work}/runs/{datetime.now():%Y%m%d-%H%M%S}-{what}.txt", text.encode("utf-8"), strict=False)
    return (f"{text[:HEAD_TAIL]}\n... [{len(text) - 2 * HEAD_TAIL:,} characters in between - the whole {what} is "
            f"saved in {path}: read it with read] ...\n{text[-HEAD_TAIL:]}")


def _own_errors(errors: str, ws: Workspace, run_dir: Path) -> str:
    errors = re.sub(r'^  File "[^"\n]*_cell\.py", line \d+, in [^\n]*\n(?:    [^\n]*\n)*', "", MPL_NOTICE.sub("", errors),
                    flags=re.M)
    return errors.replace(str(ws.files.resolve()) + os.sep, "").replace(str(run_dir.resolve()) + os.sep, "")


MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '(\w+)")
NO_SUCH_FILE = re.compile(r"(?:FileNotFoundError|No such file or directory)[^\n]*?'([^'\n]+)'")


def _hint(errors: str, ws: Workspace, code: str = "") -> str:
    """The way out of a mistake the error alone doesn't show."""
    if "EOFError" in errors and "input(" in errors:
        return " The program waits for typed input: run it again with input = what a person would type, a line per input()."
    if "[refused] the internet" in errors:
        return " " + NO_INTERNET
    if "files on the user's computer are off limits" in errors:
        return " Only the workspace's files can be used - tell the user rather than trying again."
    if re.search(r"denied|permission", errors, re.I):  # a native writer stopped by a read-only file of the user's
        mine = next((p for p in ws.paths() if ws.by_user(p) and p.rsplit("/", 1)[-1] in errors + code), None)
        if mine:
            return (f" {mine} is the user's own file: a script never changes it - write the result to a new file "
                    "(changing theirs is write or edit, which asks them).")
    m = MISSING_MODULE.search(errors)
    if m and m[1] not in INSTALLED:
        return f" {m[1]} isn't installed and nothing can be installed: use the standard library or {', '.join(INSTALLED)}."
    m = NO_SUCH_FILE.search(errors)
    if m and not os.path.isabs(m[1]):
        try:
            ws.resolve(m[1])
        except ToolError as missing:
            return f" {missing.message}"
    return ""


def _snapshot(folder: Path) -> dict[Path, tuple[int, int]]:
    out = {}
    for p in folder.rglob("*"):
        rel = p.relative_to(folder).parts
        if p.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in rel):
            st = p.stat()
            out[p.resolve()] = (st.st_size, st.st_mtime_ns)
    return out


def _env(run_dir: Path) -> dict:
    """Only what Python needs: nothing from the app's environment (keys, tokens) reaches the script."""
    tmp = run_dir / "tmp"
    env = {"PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("SystemRoot", r"C:\Windows")]),
           "HOME": str(run_dir), "USERPROFILE": str(run_dir), "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp),
           "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(MPL_CACHE), "LANG": "C.UTF-8", "JOBLIB_MULTIPROCESSING": "0"}
    # (no PYTHON* settings: the script runs with -I, which ignores them - its switches are on the command line)
    if sys.platform == "win32":
        env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
        env["WINDIR"] = os.environ.get("WINDIR", env["SystemRoot"])
    return env


def _new_group() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()


def _cleanup(run_dir: Path) -> None:
    shutil.rmtree(run_dir, ignore_errors=True)
