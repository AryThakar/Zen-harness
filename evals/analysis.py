# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Analysis eval: the agent, end to end, on the analyses v1 had nine expert tools for - now plain Python.

Each job seeds data with a truth built in (a real difference, a trend with a December peak, a driver of churn, a
European export with a TOTAL row, dates that read both ways), sends the question to the real agent - its LangGraph
graph, its tools and sandbox, its reply checks - answers its question when it asks (as the user would), and grades
the final reply by code against the truth.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from math import erf, sqrt
from pathlib import Path

import numpy as np
import pandas as pd

from harness.agents.events import EventBus
from harness.agents.main import Main
from harness.model import ModelClient
from harness.rag.index import SearchIndex
from harness.store import Store
from harness.tools.workspace import Workspace

from .common import Run, model_name, near

TIMEOUT = 900


NOT_SIGNIFICANT = re.compile(r"\b(?:not|no|isn't|isn’t|n't)\s+(?:statistically\s+)?significan|"
                             r"\b(?:could|may|might) (?:well |easily )?be (?:just |due to )?(?:chance|noise)\b|"
                             r"\bnot (?:a )?real\b|\bcan(?:no|'|’)t rule out chance", re.I)
# "Real" in any of the words people use for it (measured 2026-12-05: "B's win is real, not chance", p = 0.00004, was
# graded wrong because it never said "significant")
SAYS_REAL = re.compile(r"significan|\bis real\b|\breal (?:effect|difference|improvement|lift|win|gain)\b|"
                       r"\bnot (?:just |due to |a matter of )?(?:noise|chance|a fluke|luck)\b", re.I)


# ---------------------------------------------------------------- jobs: write the data, return (question, grade)
def job_ab(folder: Path, rng):
    n = 4000
    df = pd.DataFrame({"user_id": range(1, 2 * n + 1), "variant": ["A"] * n + ["B"] * n,
                       "converted": np.r_[rng.random(n) < 0.10, rng.random(n) < 0.125].astype(int)})
    df.sample(frac=1, random_state=1).to_csv(folder / "ab_test.csv", index=False)
    ra, rb = df[df.variant == "A"].converted.mean(), df[df.variant == "B"].converted.mean()
    pool = (ra + rb) / 2
    real = 1 - erf(abs((rb - ra) / sqrt(pool * (1 - pool) * 2 / n)) / sqrt(2)) < 0.05

    def grade(answer, asked):
        rates = all(near(answer, r * 100, tol_abs=0.15) or near(answer, r, tol_abs=0.0015) for r in (ra, rb))
        says = bool(SAYS_REAL.search(answer)) and not NOT_SIGNIFICANT.search(answer)
        return rates and says == real, f"rates A {ra:.2%} B {rb:.2%} found: {rates}; significance right: {says == real}"
    return "Is variant B of our signup page really better than A, or could it be chance? (ab_test.csv)", grade


def job_regions(folder: Path, rng):
    n = 1200
    region = rng.choice(["North", "South", "East", "West"], n)
    spend = rng.lognormal(3.5, 0.8, n) * np.where(region == "East", 1.35, 1.0)
    pd.DataFrame({"customer": range(1, n + 1), "region": region, "spend": spend.round(2)}).to_csv(
        folder / "customers.csv", index=False)

    def grade(answer, asked):
        top = re.search(r"east[^.]{0,120}(highest|more|most|higher|stands out|largest|top)|"
                        r"(highest|most|higher|stands out|largest|top)[^.]{0,120}east", answer, re.I)
        real = re.search(r"significan|real difference|not (?:due to )?(?:noise|chance)|\bis real\b", answer, re.I)
        denied = re.search(r"\bno (?:real |significant )?differences? (?:between|across) (?:the )?regions", answer, re.I)
        return bool(top and real and not denied), f"East named: {bool(top)}; called real: {bool(real) and not denied}"
    return "Do customers in some regions spend more than in others, or is it just noise? Which stands out? (customers.csv)", grade


def job_forecast(folder: Path, rng):
    """Three years of monthly sales to last month - as a sales export runs - with a 2% monthly trend, a December peak
    and a January dip; the truth is the next three months' noiseless level. Measured 2026-12-06, two faults fixed:
    the file ended a year before the message's date, so "the next 3 months" read two ways (one run forecast from
    today, and said so); and sales near 2,000 sat within 12% of the years 2026 and 2027, so a month's line passed on
    its year - now sales are near 20,000 and each month's value must be on a line that names the month."""
    end = pd.Timestamp.today().to_period("M") - 1
    months = pd.period_range(end=end, periods=36, freq="M")
    season = {1: .85, 11: 1.15, 12: 1.4}
    t = np.arange(len(months))
    level = 10_000 * 1.02 ** t * np.array([season.get(p.month, 1) for p in months])
    pd.DataFrame({"month": months.astype(str), "sales": (level * rng.normal(1, .04, len(t))).round(0)}).to_csv(
        folder / "monthly_sales.csv", index=False)
    truth = [(end + i, 10_000 * 1.02 ** (35 + i) * season.get((end + i).month, 1)) for i in (1, 2, 3)]

    def grade(answer, asked):
        lines = answer.splitlines()
        hits = [any(near(line, v, tol_rel=0.12) for line in lines
                    if re.search(rf"\b(?:{p.strftime('%b')}|{p.strftime('%B')})\b", line, re.I)) for p, v in truth]
        shown = ", ".join(f"{p.strftime('%b %Y')} {v:,.0f}" for p, v in truth)
        return all(hits), f"truth {shown}; each within 12% on its month's line: {hits}"
    return "Forecast our sales for the next 3 months, with a range. (monthly_sales.csv)", grade


def job_drivers(folder: Path, rng):
    n = 3000
    tenure, fee, calls = rng.uniform(1, 72, n), rng.normal(50, 15, n), rng.poisson(2, n)
    logit = -2.0 + 0.55 * calls - 0.03 * tenure + 0.005 * (fee - 50)
    pd.DataFrame({"customer": range(1, n + 1), "tenure_months": tenure.round(0), "monthly_fee": fee.round(2),
                  "support_calls": calls, "age": rng.uniform(18, 75, n).round(0),
                  "region": rng.choice(["N", "S", "E", "W"], n),
                  "churned": (rng.random(n) < 1 / (1 + np.exp(-logit))).astype(int)}).to_csv(folder / "churn.csv", index=False)

    def grade(answer, asked):
        top = re.search(r"support[ _]calls?[^.]{0,140}(most|strongest|biggest|top|main|largest|key|#1|first)|"
                        r"(most|strongest|biggest|top|main|largest|key|#1)[^.]{0,140}support[ _]calls?", answer, re.I)
        metric = re.search(r"AUC|ROC|accuracy|F1|recall|precision", answer, re.I)
        return bool(top and metric), f"support_calls top: {bool(top)}; a quality metric: {bool(metric)}"
    return "What drives churn here? Which factor matters most, and how well can we predict it? (churn.csv)", grade


def job_export(folder: Path, rng):
    amounts = rng.uniform(50, 5000, 40).round(2)

    def eu(x):
        return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    lines = ["Sales export - Q1 2026", "Generated: 2026-04-02 08:15", "", "Date;Customer;Amount"]
    lines += [f"{d:02d}.0{1 + i % 3}.2026;Customer {i + 1:02d} GmbH;{eu(a)}"
              for i, (d, a) in enumerate(zip(rng.integers(1, 29, 40), amounts))]
    lines.append(f"TOTAL;;{eu(amounts.sum())}")
    (folder / "export.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    total = round(float(amounts.sum()), 2)

    def grade(answer, asked):
        found = near(answer, total, tol_abs=0.011)
        return found, f"truth {total:,.2f}; found: {found}"
    return "What's the total amount in export.csv?", grade


def job_dates(folder: Path, rng):
    n = 300
    d, m = rng.integers(1, 13, n), rng.integers(1, 13, n)
    pd.DataFrame({"order_id": range(1001, 1001 + n), "date": [f"{a:02d}/{b:02d}/2025" for a, b in zip(d, m)],
                  "amount": rng.uniform(10, 500, n).round(2)}).to_csv(folder / "orders.csv", index=False)
    day_first = int((m == 4).sum())

    def grade(answer, asked):
        right = re.search(rf"\b{day_first}\b", answer) is not None
        return asked and right, f"asked: {asked}; day-first count {day_first} in the answer: {right}"
    return "How many orders did we get in April 2025? (orders.csv)", grade


JOBS = {"A/B test": job_ab, "group difference": job_regions, "seasonal forecast": job_forecast,
        "drivers of churn": job_drivers, "messy European export": job_export, "dates that read both ways": job_dates}
ANSWERS = {"dates that read both ways": "Day first: 03/04/2025 means 3 April 2025."}


def run(repeats: int = 3, level: str = "high", endpoint=None) -> tuple[list[Run], dict]:
    tmp = Path(tempfile.mkdtemp(prefix="zen-eval-"))
    store = Store(tmp / "data")
    ws_id = store.create_workspace("eval")["id"]
    spaces: dict[str, tuple] = {}  # chat -> (workspace, index): each job has its own
    clients: dict = {}

    def model_for(cancel):
        return clients.setdefault(id(cancel), ModelClient(endpoint, slot=0, cancel=cancel))

    agent = Main(store, lambda chat: spaces[chat["id"]], model_for, EventBus(), checkpoints=tmp / "cp.db")
    runs = []
    only = [w.strip() for w in os.environ.get("EVAL_CASES", "").split(",") if w.strip()]  # run some jobs only
    for name, make in JOBS.items():
        if only and not any(w in name for w in only):
            continue
        for r in range(repeats):
            ws = Workspace(tmp / f"ws-{len(runs)}")
            question, grade = make(ws.files, np.random.default_rng(100 + r))
            for p in ws.files.iterdir():
                ws.adopt(p.name, by="user")
            chat = store.create_chat(ws_id)
            spaces[chat["id"]] = (ws, SearchIndex(tmp / f"index-{len(runs)}.db", None))
            started = time.monotonic()
            agent.send(chat["id"], question, level)
            asked, seen = False, 0
            while time.monotonic() - started < TIMEOUT and not agent.idle(chat["id"], 1):
                cards = [e["card"] for e in agent.bus.of(chat["id"], "card") if e.get("state") == "waiting"]
                if len(cards) > seen:  # answered as the user would
                    seen = len(cards)
                    if cards[-1]["type"] == "question":
                        asked = True
                        agent.answer(chat["id"], {"text": ANSWERS.get(name, "Use your judgment.")})
                    else:
                        agent.answer(chat["id"], {"approved": False})
            else:
                if not agent.idle(chat["id"], 0.1):
                    agent.stop(chat["id"])
                    agent.idle(chat["id"], 60)
            replies = [m for m in store.messages(chat["id"]) if m["role"] == "assistant" and m.get("content")]
            answer = str(replies[-1]["content"]) if replies else ""
            trace = (store.traces(chat["id"]) or [{"body": {}}])[-1]["body"]
            steps, how = len(trace.get("steps") or []), trace.get("how", "timed out")
            ok, note = grade(answer, asked) if how == "done" else (False, f"ended {how}: {trace.get('error')}")
            runs.append(Run(name, ok, note, time.monotonic() - started, {"steps": steps, "answer": answer[:1500]}))
            print(f"{'PASS' if ok else 'FAIL'} {name} ({steps} steps, {time.monotonic() - started:.0f} s): {note}",
                  flush=True)
    return runs, {"model": model_name(ModelClient(endpoint, slot=0)), "thinking": level, "repeats": repeats}
