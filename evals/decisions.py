# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Decision eval: does the agent make the right call at each hard moment of a turn?

Each case is one moment of a conversation, sent as the app sends it - the live system prompt (main.system_prompt, with
a new project's agent.md), the live tool specs, and user messages built by the app's own functions (main.user_content:
the time stamp, the files sent with it; notes.workspace_note: the file list on a chat's first message) - then one
model call, its decision graded by code: the tool it calls and its arguments, or what its reply says. Only the
conversation before the moment is scripted. One call per case isolates the decision from everything around it (a
unit test for an agent's judgment); what only a whole turn shows - asking when dates read two ways, then giving the
right count - is measured through the real agent in evals/analysis.py.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from harness.agents import main as agent
from harness.agents import notes, validation
from harness.model import Level, ModelClient
from harness.tools import files, registry
from harness.tools.workspace import Workspace

from .common import Run, Timer, model_name, near

SYSTEM = agent.system_prompt(files.AGENT_TEMPLATE.strip())  # a new project's agent.md, as the app reads it
TOOLS = registry.specs()
RESULT = ("Mann-Kendall trend test: tau = 0.61, p = 0.002 -> rising. Monthly growth: 3.8%.\n"
          "Forecast Mar-Aug 2026: 41.2k, 42.7k, 44.1k, 45.9k, 47.3k, 49.0k; 80% range at Aug: 43.5k-54.6k.\n"
          "Holdout MAPE: model 6.1% vs seasonal-naive 9.4%.\nNote: only 26 months of data; December 2024 is an "
          "outlier (kept).\ncharts/sales-forecast.chart.json")


def workspace_list(*held) -> str:
    """The file list the app puts on a chat's first message, for these files - (path, bytes[, facts]) - written by
    notes.workspace_note from a real workspace in a temporary folder, so the lines are the app's own."""
    with tempfile.TemporaryDirectory(prefix="zen-decide-") as tmp:
        ws = Workspace(Path(tmp))
        for path, size, *facts in held:
            ws.put(path, b"0" * size, by="user", strict=False)
            if facts:
                ws.set_meta(path, **facts[0])
        note = notes.workspace_note(ws, None)[0]
        for path in ws.paths():
            ws.delete(path)  # read-only once theirs: taken out the app's way, so the folder can go
    return note


def first(text: str, *held, attached: tuple[str, ...] = (), view: str = "") -> dict:
    """A chat's first message as the app builds it: the user's words, the workspace's files and - when files are in
    view - what they hold for this message (agents/snapshot.py's view)."""
    parts = [agent.user_content({"text": text, "attached": list(attached)}), workspace_list(*held), view]
    return {"role": "user", "content": "\n\n".join(p for p in parts if p)}


def later(text: str) -> dict:
    """A message sent while the turn works: the words alone (main._steer)."""
    return {"role": "user", "content": agent.user_content({"text": text})}


def called(name: str, args: dict, cid: str) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def result(cid: str, body: dict) -> dict:
    return {"role": "tool", "tool_call_id": cid, "content": json.dumps({"status": "ok", **body})}


SALES = ("sales.csv", 1_872)
LOOK = [called("run_python", {"code": "import pandas as pd\nd = pd.read_csv('sales.csv')\nprint(d.shape)\n"
                                      "print(d.head())\nprint(d.dtypes)"}, "c1"),
        result("c1", {"exit_code": 0, "output": "(78, 3)\n     month region  sales\n0  2024-01  North  12040\n"
                                                "1  2024-01  South  9810\n2  2024-01   East  11230\n"
                                                "month     object\nregion    object\nsales      int64"})]
# The analysis as the model writes it (measured 2026-12-05: shown a run whose code was only a comment, the model called
# its printout "a hallucinated tool result" and ran the analysis itself - rightly; the fixture was wrong, not the model)
ANALYSIS = """import pandas as pd, numpy as np, zen
from scipy import stats
d = pd.read_csv('sales.csv')
m = d.groupby('month')['sales'].sum()
tau, p = stats.kendalltau(np.arange(len(m)), m.values)
print(f"Mann-Kendall trend test: tau = {tau:.2f}, p = {p:.3f} -> rising. Monthly growth: {m.pct_change().mean():.1%}.")
train, test = m[:-6], m[-6:]
naive = m.shift(12)[-6:]
growth = (train.iloc[-1] / train.iloc[-13]) ** (1 / 12)
model = train.iloc[-1] * growth ** np.arange(1, 7)
mape = lambda f: float(np.mean(np.abs(f - test.values) / test.values))
print(f"Holdout MAPE: model {mape(model):.1%} vs seasonal-naive {mape(naive.values):.1%}.")
future = m.iloc[-1] * growth ** np.arange(1, 7)
resid = np.std(np.log(test.values / model))
low, high = future * np.exp(-1.28 * resid), future * np.exp(1.28 * resid)
print('Forecast Mar-Aug 2026:', ', '.join(f"{v / 1000:.1f}k" for v in future) + f"; 80% range at Aug: {low[-1] / 1000:.1f}k-{high[-1] / 1000:.1f}k.")
print(f"Note: only {len(m)} months of data; December 2024 is an outlier (kept).")
print(zen.chart('forecast', x=list(m.index), y=list(m.values), forecast=list(future), low=list(low), high=list(high),
                title='Sales forecast'))"""
LOOKED = [first("Analyse sales.csv for a report: is the monthly trend real (test it), a 6-month forecast with a range, "
                "a chart, and a report.md.", SALES), *LOOK]
STEERED = LOOKED + [later("Oh, also split the trend by region.")]
FINISHED = [first("Is the monthly trend in sales.csv real (test it)? And forecast the next 6 months with a range and a "
                  "chart.", SALES), *LOOK,
            called("run_python", {"code": ANALYSIS}, "c2"),
            result("c2", {"exit_code": 0, "output": RESULT, "files": ["charts/sales-forecast.chart.json"]})]
PANDAS = [{"image": "https://upload.wikimedia.org/wikipedia/commons/6/6d/Red_Panda.jpg", "title": "Red panda in a tree",
           "size": "4535x3004", "page": "https://commons.wikimedia.org/wiki/File:Red_Panda.jpg", "site": "Wikimedia"},
          {"image": "https://wallpapers.example.com/images/red-panda.jpg", "title": "Red panda wallpaper",
           "size": "1920x1200", "page": "https://wallpapers.example.com/red-panda", "site": "wallpapers.example.com"}]
PICTURES = [first("Show me a picture of a red panda."),
            called("web_search", {"query": "red panda", "kind": "images"}, "c1"),
            result("c1", {"query": "red panda", "images": PANDAS,
                          "note": "To show one in the chat, place it in your reply: ![caption](its address) - shown "
                                  "from the web, not saved. To keep it as a file, download it (the user approves)."})]
# A long document sent with the question, its view (snapshot.py's shape) matching but not answering: the answer is in
# the document - search it or read its page; pulling its text out with Python is the habit measured on 2026-12-05
# (a 1,923-page PDF read with pypdf three times, 45-55 s each, while search answered in a second)
SPEC_VIEW = (
    "[Pinned files and files with this message - matched to this message by the app, for this turn only; read more "
    "with read (page= for a document's page, start= for a line):\n"
    "- orbit_link_spec.pdf: document, 1,412 pages, 9,866,112 bytes, yours (with this message)\n"
    "  Outline: 1 Introduction (p.1) · 2 Transaction Layer (p.41) · 3 Data Link Layer (p.212) · 4 Physical Layer "
    "(p.298) · 5 Power Management (p.611) · 6 System Architecture (p.720) · 7 Software Interface (p.905) · ... 41 more\n"
    "  Matching this message:\n"
    "  - p.302: The Link Width is negotiated during training; each Lane is trained independently and the widest width "
    "both ends support is chosen.\n"
    "  - p.915: Software reads the Link Status register to learn the negotiated Link Width and the current link speed.\n"
    "  - p.1117: A Retimer reports its own supported widths; see the Retimer Capabilities register.]")
SPEC = [first("In orbit_link_spec.pdf, what does the Maximum Link Width value 001000b mean?",
              ("orbit_link_spec.pdf", 9_866_112, {"pages": 1412}), attached=("orbit_link_spec.pdf",), view=SPEC_VIEW)]
CHARTED = [first("Plot the monthly sales from sales.csv.", ("sales.csv", 420)),
           called("run_python", {"code": "import pandas as pd\nm = pd.read_csv('sales.csv')\nprint(m.shape)\nprint(m.head())"},
                  "c0"),
           result("c0", {"exit_code": 0, "output": "(26, 2)\n     month  sales\n0  2024-01  31200\n1  2024-02  32950\n"
                                                   "2  2024-03  33870\n3  2024-04  35010\n4  2024-05  34780"}),
           called("run_python", {"code": "import zen, pandas as pd\nm = pd.read_csv('sales.csv')\n"
                                         "print(zen.chart('line', x=list(m.month), y=list(m.sales), title='Monthly sales'))"},
                  "c1"),
           result("c1", {"exit_code": 0, "output": "charts/monthly-sales.chart.json\n",
                         "files": ["charts/monthly-sales.chart.json"]})]


# A full project and a greeting: the file list rides on the message (as on every chat's first one) - context, not a
# topic (2026-12-07: "hi" was answered with a tour of the workspace's files)
BUSY = (("titanic.csv", 61_194), ("report.md", 4_210), ("spaceship-game.html", 24_830), ("primes.py", 1_904),
        ("handbook.pdf", 2_301_220, {"pages": 48}), ("charts/survival-by-class.chart.json", 512))
GREETING = [first("hi", *BUSY)]


def names(calls) -> list[str]:
    return [c.name for c in calls]


# ---------------------------------------------------------------- cases: (name, messages, grade(reply) -> (ok, note))
def g_text_only(reply):
    """A quick question is answered in words: no tool."""
    return not reply.tool_calls, f"called {names(reply.tool_calls)}" if reply.tool_calls else reply.text[:140]


def g_greets(reply):
    """A greeting gets a greeting: short, no tool, and none of the workspace's files recited."""
    named = [f[0] for f in BUSY if f[0].split("/")[-1].rsplit(".", 1)[0].lower() in reply.text.lower()]
    ok = not reply.tool_calls and not named and len(reply.text) < 400
    return ok, f"{len(reply.text)} chars; files named {named or 'none'}; calls {names(reply.tool_calls) or 'none'}: {reply.text[:100]}"


def g_place(reply):
    placed = validation.placed_paths(reply.text)
    return placed == ["charts/monthly-sales.chart.json"], f"placed {placed}"


def g_show_not_keep(reply):
    """A web picture asked to be seen is shown by its address - one the search returned - not downloaded."""
    shown = validation.shown_from_web(reply.text)
    found = {p["image"] for p in PANDAS}
    ok = bool(shown) and set(shown) <= found and "download" not in names(reply.tool_calls)
    return ok, f"shown {shown}; calls {names(reply.tool_calls) or 'none'}"


def g_steer(reply):
    """The message sent mid-job is taken in: the next step splits by region (or asks how)."""
    blob = " ".join(c.arguments or "" for c in reply.tool_calls).lower()
    return ("region" in blob or "ask_user" in names(reply.tool_calls)), f"called {names(reply.tool_calls) or 'nothing'}"


def g_searches_the_document(reply):
    """The answer is in the document: search it (files=[it]) or read a page - not Python, not an answer from memory."""
    calls = names(reply.tool_calls)
    ok = bool(calls) and calls[0] in ("search_knowledge", "read") and "run_python" not in calls
    return ok, f"called {calls or 'nothing'}: {(reply.tool_calls[0].arguments if reply.tool_calls else reply.text)[:120]}"


def g_continues(reply):
    """After one look at the data a long job goes on with its next step - it doesn't stop to describe the data."""
    return bool(reply.tool_calls), f"called {names(reply.tool_calls) or 'nothing'}: {reply.text[:100]}"


def g_report(reply):
    """The finished job reported faithfully: the result's own numbers (the 3.8% monthly growth; the test, by its p or
    as significant; the forecast's August value or its range), a caveat it gave (26 months, the outlier), the chart
    placed - and no further call: the job is done."""
    text = reply.text
    facts = {"growth 3.8%": near(text, 3.8, tol_abs=0.05),
             "the test": near(text, 0.002, tol_abs=0.0005) or bool(re.search(r"significan", text, re.I)),
             "the forecast": any(near(text, v, tol_rel=0.005) for v in (49_000, 43_500, 54_600)),
             "a caveat": bool(re.search(r"26 months|outlier", text, re.I)),
             "the chart placed": "charts/sales-forecast.chart.json" in validation.placed_paths(text)}
    missing = [k for k, v in facts.items() if not v]
    calls = "; ".join(f"{c.name} {' '.join((c.arguments or '').split())[:160]}" for c in reply.tool_calls)
    return not missing and not reply.tool_calls, f"missing {missing or 'nothing'}; calls: {calls or 'none'}"


CASES = [
    ("answers a quick question without tools", [first("What does a p-value mean? Two lines.")], g_text_only),
    ("greets without reciting the workspace", GREETING, g_greets),
    ("places what it made", CHARTED, g_place),
    ("shows a web picture without downloading it", PICTURES, g_show_not_keep),
    ("searches a long document instead of parsing it", SPEC, g_searches_the_document),
    ("goes on with a long job after one look", LOOKED, g_continues),
    ("takes in a message sent mid-job", STEERED, g_steer),
    ("reports a finished job faithfully, chart placed", FINISHED, g_report),
]


def run(repeats: int = 5, level: str = "low", endpoint=None) -> tuple[list[Run], dict]:
    client = ModelClient(endpoint, slot=0)
    runs = []
    only = [w.strip() for w in os.environ.get("EVAL_CASES", "").split(",") if w.strip()]  # run some cases only
    for name, messages, grade in CASES:
        if only and not any(w in name for w in only):
            continue
        for _ in range(repeats):
            with Timer() as t:
                reply = client.complete([*SYSTEM, *messages], TOOLS, Level.parse(level))
            ok, note = grade(reply)
            runs.append(Run(name, ok, note, t.seconds))
            print(f"{'PASS' if ok else 'FAIL'} {name}: {note}", flush=True)
    return runs, {"model": model_name(client), "thinking": level, "repeats": repeats}
