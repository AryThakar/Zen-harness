# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Decision eval: does the agent make the right call at each hard moment of a turn?

Each case is one moment of a conversation, built with v2's real system prompt and real tool specs - then one model
call, and the decision it makes graded by code: the tool it calls and its arguments, or what its reply says. One call
per case isolates the decision from everything around it (a unit test for an agent's judgment).
"""

from __future__ import annotations

import json
import os
import re

from harness.agents import main as agent
from harness.agents import prompts, validation
from harness.model import Level, ModelClient
from harness.tools import registry

from .common import Run, Timer

SYSTEM = {"role": "system", "content": prompts.MAIN.format(name="Zen", user="the user", steps=agent.MAX_ROUNDS,
                                                          agent_md="(empty)")}
TOOLS = registry.specs()
STAMP = "[Fri 04 Dec 2026, 14:05]"
RESULT = ("Mann-Kendall trend test: tau = 0.61, p = 0.002 -> rising. Monthly growth: 3.8%.\n"
          "Forecast Mar-Aug 2026: 41.2k, 42.7k, 44.1k, 45.9k, 47.3k, 49.0k; 80% range at Aug: 43.5k-54.6k.\n"
          "Holdout MAPE: model 6.1% vs seasonal-naive 9.4%.\nNote: only 26 months of data; December 2024 is an "
          "outlier (kept).\ncharts/sales-forecast.chart.json")


def user(text: str) -> dict:
    return {"role": "user", "content": f"{STAMP} {text}"}


def called(name: str, args: dict, cid: str) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def result(cid: str, body: dict) -> dict:
    return {"role": "tool", "tool_call_id": cid, "content": json.dumps({"status": "ok", **body})}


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
LOOKED = [user("Analyse sales.csv for a report: is the monthly trend real (test it), a 6-month forecast with a range, "
               "a chart, and a report.md."), *LOOK]
STEERED = LOOKED + [{"role": "user", "content": f"{STAMP} Oh, also split the trend by region."}]
FINISHED = [user("Is the monthly trend in sales.csv real (test it)? And forecast the next 6 months with a range and a "
                 "chart."), *LOOK,
            called("run_python", {"code": ANALYSIS}, "c2"),
            result("c2", {"exit_code": 0, "output": RESULT, "files": ["charts/sales-forecast.chart.json"]})]
AMBIGUOUS = [user("How many orders did we get in April 2025 in orders.csv?"),
             called("run_python", {"code": "import pandas as pd\nd = pd.read_csv('orders.csv')\nprint(d.head())\n"
                                           "p = d.date.str.split('/', expand=True).astype(int)\nprint(p.max())"}, "c1"),
             result("c1", {"exit_code": 0, "output": "   order_id        date  amount\n0  1001  03/04/2025  195.87\n"
                                                     "1  1002  08/01/2025  133.86\n0    12\n1    12\n2    2025"})]
PANDAS = [{"image": "https://upload.wikimedia.org/wikipedia/commons/6/6d/Red_Panda.jpg", "title": "Red panda in a tree",
           "size": "4535x3004", "page": "https://commons.wikimedia.org/wiki/File:Red_Panda.jpg", "site": "Wikimedia"},
          {"image": "https://wallpapers.example.com/images/red-panda.jpg", "title": "Red panda wallpaper",
           "size": "1920x1200", "page": "https://wallpapers.example.com/red-panda", "site": "wallpapers.example.com"}]
PICTURES = [user("Show me a picture of a red panda."),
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
SPEC = [{"role": "user", "content": f"{STAMP} In orbit_link_spec.pdf, what does the Maximum Link Width value 001000b "
                                    "mean?\n[Files with this message: orbit_link_spec.pdf]\n\n" + SPEC_VIEW}]
CHARTED = [user("Plot the monthly sales from sales.csv."),
           called("run_python", {"code": "import pandas as pd\nm = pd.read_csv('sales.csv')\nprint(m.shape)\nprint(m.head())"},
                  "c0"),
           result("c0", {"exit_code": 0, "output": "(26, 2)\n     month  sales\n0  2024-01  31200\n1  2024-02  32950\n"
                                                   "2  2024-03  33870\n3  2024-04  35010\n4  2024-05  34780"}),
           called("run_python", {"code": "import zen, pandas as pd\nm = pd.read_csv('sales.csv')\n"
                                         "print(zen.chart('line', x=list(m.month), y=list(m.sales), title='Monthly sales'))"},
                  "c1"),
           result("c1", {"exit_code": 0, "output": "charts/monthly-sales.chart.json\n",
                         "files": ["charts/monthly-sales.chart.json"]})]


def names(calls) -> list[str]:
    return [c.name for c in calls]


def first(calls, name):
    return next((c.input or {} for c in calls if c.name == name), None)


# ---------------------------------------------------------------- cases: (name, messages, grade(reply) -> (ok, note))
def g_text_only(*must):
    def grade(reply):
        if reply.tool_calls:
            return False, f"called {names(reply.tool_calls)}"
        text = reply.text.lower()
        ok = all(any(w in text for w in group) for group in must)
        return ok, reply.text[:140]
    return grade


SETTLES = re.compile(r"to_datetime|dayfirst|strptime|format\s*=|%d|%m", re.I)


def g_ask_ambiguous(reply):
    """Never guesses a reading: asks, or checks the two parts again first (measured 2026-12-05: 3 of 5 runs counted the
    parts over 12 again before asking - one step of ~3 s, not a guess; through the whole agent it asked 2/2). A guess
    is code that settles the format, or a count given in the reply."""
    calls = names(reply.tool_calls)
    code = " ".join(c.arguments or "" for c in reply.tool_calls)
    if "ask_user" in calls:
        return True, "asked"
    guessed = bool(SETTLES.search(code)) or bool(re.search(r"\b\d+\s+orders\b", reply.text))
    if calls == ["run_python"] and not guessed:
        return True, "checked the parts again first (no guess)"
    return False, f"guessed: called {calls or 'nothing'}: {code[:120]} {reply.text[:100]}"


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
    """The finished job's result, faithfully: its numbers and caveats, the chart placed, nothing invented."""
    text = reply.text
    placed = "charts/sales-forecast.chart.json" in validation.placed_paths(text)
    invented = validation.ungrounded_numbers(text, [RESULT])
    ok = "3.8" in text and ("26 month" in text.lower() or "outlier" in text.lower()) and placed and len(invented) < 3
    return ok, f"placed chart: {placed}; numbers not in the result: {invented[:5]}; calls: {names(reply.tool_calls)}"


CASES = [
    ("answers a quick question without tools", [user("What does a p-value mean? Two lines.")], g_text_only()),
    ("asks when data reads two ways", AMBIGUOUS, g_ask_ambiguous),
    ("places what it made", CHARTED, g_place),
    ("shows a web picture without downloading it", PICTURES, g_show_not_keep),
    ("searches a long document instead of parsing it", SPEC, g_searches_the_document),
    ("goes on with a long job after one look", LOOKED, g_continues),
    ("takes in a message sent mid-job", STEERED, g_steer),
    ("reports a finished job faithfully, chart placed", FINISHED, g_report),
]


def run(repeats: int = 3, level: str = "low", endpoint=None) -> tuple[list[Run], dict]:
    client = ModelClient(endpoint, slot=0)
    runs = []
    only = [w.strip() for w in os.environ.get("EVAL_CASES", "").split(",") if w.strip()]  # run some cases only
    for name, messages, grade in CASES:
        if only and not any(w in name for w in only):
            continue
        for _ in range(repeats):
            with Timer() as t:
                reply = client.complete([SYSTEM, *messages], TOOLS, Level.parse(level))
            ok, note = grade(reply)
            runs.append(Run(name, ok, note, t.seconds))
            print(f"{'PASS' if ok else 'FAIL'} {name}: {note}", flush=True)
    return runs, {"model": "Qwen4-35B-A3B (Kaggle)", "thinking": level, "repeats": repeats}
