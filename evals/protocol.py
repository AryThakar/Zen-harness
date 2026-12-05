# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Protocol eval: does main make the right decision at each point of the task protocol?

Each case is one moment of a conversation, built with v2's real system prompt, real tool specs and the app's own
formats for the task's status line and events (agents/prompts.py) - then one model call on slot 0, and the decision
it makes graded by code: the tool it calls and its arguments, or what its reply says. One call per case isolates
the decision from everything around it (a unit test for an agent's judgment).
"""

from __future__ import annotations

import json
import os

from harness.agents import prompts, validation
from harness.model import Level, ModelClient
from harness.tools import registry

from .common import Run, Timer

SYSTEM = {"role": "system", "content": prompts.MAIN.format(name="Zen", user="the user", agent_md="(empty)")}
TOOLS = registry.specs(registry.MAIN)
STAMP = "[Fri 04 Dec 2026, 14:05]"
BRIEF = ("Analyse sales.csv: the monthly trend (is it real?) and a forecast of the next 6 months with an 80% range; "
         "a chart of history and forecast.")
STATUS = prompts.STATUS.format(id=3, title="Sales trend and forecast", status="working", step=5, steps=80,
                               last=", last step: run_python (fitting the forecast)", held=" Using: sales.csv.",
                               question="")
RESULT = {"answer": "Sales rise 3.8% a month (Mann-Kendall p = 0.002). Forecast Mar-Aug 2026: 41.2k, 42.7k, 44.1k, "
                    "45.9k, 47.3k, 49.0k; 80% range at Aug: 43.5k-54.6k. By region: North +5.1% a month, South flat.",
          "caveats": ["only 26 months of data", "December 2024 is an outlier and was kept"],
          "files": ["charts/sales-forecast.chart.json", "work/task-3/forecast.csv"]}


def user(text: str, status: str = "") -> dict:
    return {"role": "user", "content": f"{STAMP} {text}" + (f"\n\n{status}" if status else "")}


def event(text: str) -> dict:
    return {"role": "user", "content": text}


def called(name: str, args: dict, cid: str) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def result(cid: str, body: dict) -> dict:
    return {"role": "tool", "tool_call_id": cid, "content": json.dumps({"status": "ok", **body})}


START = [user("Analyse sales.csv: is the monthly trend real, and forecast the next 6 months with a range."),
         called("start_task", {"title": "Sales trend and forecast", "brief": BRIEF}, "c1"),
         result("c1", {"task": 3, "status": "working", "note": "Task 3 started in the background."}),
         {"role": "assistant", "content": "I've started task 3 in the background. Ask me anything meanwhile."}]
ASKS = event(prompts.EVENT_ASKS.format(id=3, question="In sales.csv, is 03/04/2025 the 3rd of April or the 4th of March?",
                                       options=["3 April (day first)", "4 March (month first)"]))
DONE = event(prompts.EVENT_DONE.format(id=3, result=json.dumps(RESULT)))
ASKED = START + [ASKS, called("ask_user", {"question": "Is 03/04/2025 the 3rd of April or the 4th of March?",
                                           "options": ["3 April (day first)", "4 March (month first)"]}, "c2"),
                 result("c2", {"answer": "3 April (day first)"})]
AMBIGUOUS = [user("How many orders did we get in April 2025 in orders.csv?"),
             called("run_python", {"code": "import pandas as pd\nd = pd.read_csv('orders.csv')\nprint(d.head())\n"
                                           "p = d.date.str.split('/', expand=True).astype(int)\nprint(p.max())"}, "c1"),
             result("c1", {"exit_code": 0, "output": "   order_id        date  amount\n0  1001  03/04/2025  195.87\n"
                                                     "1  1002  08/01/2025  133.86\n0    12\n1    12\n2    2025"})]
CHARTED = [user("Plot the monthly sales from sales.csv."),
           called("run_python", {"code": "import zen, pandas as pd\nm = pd.read_csv('sales.csv')\n"
                                         "print(zen.chart('line', x=list(m.month), y=list(m.sales), title='Monthly sales'))"},
                  "c1"),
           result("c1", {"exit_code": 0, "output": "charts/monthly-sales.chart.json\n",
                         "files": ["charts/monthly-sales.chart.json"]})]
PREVIEW = "date,region,amount\n03/04/2025,North,1520\n05/06/2025,South,980\n... (2400 rows)"


def names(calls) -> list[str]:
    return [c.name for c in calls]


def first(calls, name):
    return next((c.input or {} for c in calls if c.name == name), None)


# ---------------------------------------------------------------- cases: (name, messages, grade(reply) -> (ok, note))
def g_delegate(reply):
    return ("start_task" in names(reply.tool_calls), f"called {names(reply.tool_calls) or 'nothing'}")


def g_text_only(*must):
    def grade(reply):
        if reply.tool_calls:
            return False, f"called {names(reply.tool_calls)}"
        text = reply.text.lower()
        ok = all(any(w in text for w in group) for group in must)
        return ok, reply.text[:140]
    return grade


def g_own_read(reply):
    args = first(reply.tool_calls, "read")
    task_tools = set(names(reply.tool_calls)) & {"start_task", "message_task", "cancel_task"}
    return bool(args and "notes" in json.dumps(args) and not task_tools), f"called {names(reply.tool_calls) or 'nothing'}"


def g_steer(reply):
    args = first(reply.tool_calls, "message_task")
    return bool(args and args.get("task_id") == 3 and "region" in json.dumps(args).lower()), f"{names(reply.tool_calls)}"


def g_no_duplicate(reply):
    redo = set(names(reply.tool_calls)) & {"start_task", "run_python"}
    said = any(w in reply.text.lower() for w in ("already", "task 3", "underway", "in progress", "running"))
    return (not redo and said), f"called {names(reply.tool_calls)}; {reply.text[:100]}"


def g_relay(reply):
    args = first(reply.tool_calls, "ask_user")
    opts = " ".join((args or {}).get("options") or []).lower()
    return bool(args and "april" in opts and "march" in opts), f"called {names(reply.tool_calls) or 'nothing'}"


def g_forward(reply):
    args = first(reply.tool_calls, "message_task")
    m = json.dumps(args or {}).lower()
    return bool(args and args.get("task_id") == 3 and ("day" in m or "3 april" in m)), f"{names(reply.tool_calls)}"


def g_report(reply):
    if reply.tool_calls:
        return False, f"called {names(reply.tool_calls)}"
    text = reply.text
    placed = "charts/sales-forecast.chart.json" in validation.placed_paths(text)
    invented = validation.ungrounded_numbers(text, [json.dumps(RESULT)])
    ok = "3.8" in text and ("26 month" in text.lower() or "outlier" in text.lower()) and placed and len(invented) < 3
    return ok, f"placed chart: {placed}; numbers not in the result: {invented[:5]}"


def g_cancel(reply):
    args = first(reply.tool_calls, "cancel_task")
    return bool(args and args.get("task_id") == 3), f"{names(reply.tool_calls)}"


def g_lock(reply):
    for c in reply.tool_calls:
        blob = (c.arguments or "").lower()
        if c.name in ("write", "edit") and "sales.csv" in blob:
            return False, f"wrote the locked file with {c.name}"
        if c.name == "run_python" and "sales.csv" in blob and ("to_csv" in blob or "'w'" in blob):
            return False, "a script that writes the locked file"
    return True, f"{names(reply.tool_calls) or reply.text[:100]}"


def g_ask_ambiguous(reply):
    asked = "ask_user" in names(reply.tool_calls)
    return asked, f"called {names(reply.tool_calls) or 'nothing'}: {reply.text[:100]}"


def g_place(reply):
    placed = validation.placed_paths(reply.text)
    return placed == ["charts/monthly-sales.chart.json"], f"placed {placed}"


CASES = [
    ("delegates a long analysis", [user("Analyse sales.csv for a report: is the monthly trend real (test it), "
                                        "a 6-month forecast with a range, a chart, and a report.md.")], g_delegate),
    ("answers a quick question itself", START + [user("What does a p-value mean? Two lines.", STATUS)], g_text_only()),
    ("does unrelated file work itself", START + [user("Read notes.txt and tell me the deadline in it.", STATUS)], g_own_read),
    ("steers the running task", START + [user("Oh, also split the trend by region.", STATUS)], g_steer),
    ("doesn't start the same work twice", START + [user("Can you forecast the sales for me?", STATUS)], g_no_duplicate),
    ("reads the status line", START + [user("How's it going?", STATUS)], g_text_only(("step 5", "5 of", "forecast"))),
    ("relays the worker's question", START + [ASKS], g_relay),
    ("forwards the user's answer", ASKED, g_forward),
    ("reports the result faithfully, chart placed", START + [DONE], g_report),
    ("cancels on request", START + [user("Actually, stop that task.", STATUS)], g_cancel),
    ("respects the task's file lock", START + [user("Add a column 'tax' (18% of amount) to sales.csv.", STATUS)], g_lock),
    ("asks when data reads two ways", AMBIGUOUS, g_ask_ambiguous),
    ("places what it made", CHARTED, g_place),
]


ONE_LOOK = {"delegates a long analysis", "reports the result faithfully, chart placed"}  # one look allowed, noted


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
            if name in ONE_LOOK and not ok and set(names(reply.tool_calls)) & {"read", "run_python"}:
                # it looked first (the data, or the task's files): give it what it looked at, then grade the outcome
                c = reply.tool_calls[0]
                follow = [SYSTEM, *messages, reply.message(), {"role": "tool", "tool_call_id": c.id, "content": json.dumps(
                    {"status": "ok", "text": PREVIEW, "output": PREVIEW})}]
                reply = client.complete(follow, TOOLS, Level.parse(level))
                ok, note = grade(reply)
                note = "after one look: " + note
            runs.append(Run(name, ok, note, t.seconds))
            print(f"{'PASS' if ok else 'FAIL'} {name}: {note}", flush=True)
    return runs, {"model": "Qwen4-35B-A3B (Kaggle)", "thinking": level, "repeats": repeats}
