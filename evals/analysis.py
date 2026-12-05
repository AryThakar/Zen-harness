# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Analysis eval: the worker, end to end, on the analyses v1 had nine expert tools for - now plain Python.

Each job seeds data with a truth built in (a real difference, a trend with a December peak, a driver of churn, a
European export with a TOTAL row, dates that read both ways), starts a real task through v2's TaskManager - the
worker's LangGraph graph, its tools and sandbox, its finish checks - answers its question when it asks (as the user
would, through main), and grades the finished answer by code against the truth.
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
import time
from math import erf, sqrt
from pathlib import Path

import numpy as np
import pandas as pd
from langgraph.checkpoint.sqlite import SqliteSaver

from harness.agents.events import EventBus
from harness.agents.tasks import TaskManager
from harness.model import ModelClient
from harness.rag.index import SearchIndex
from harness.store import Store
from harness.tools.workspace import Workspace

from .common import Run

TIMEOUT = 900


def numbers(text: str) -> list[float]:
    """Every number, read both ways where separators are ambiguous (1,234.5 / 1.234,5); k = thousand."""
    out = []
    for raw, k in re.findall(r"(-?\d[\d.,]*\d|\d)\s*(k|K)?\b", text):
        for c in {raw.replace(",", ""), raw.replace(".", "").replace(",", ".")}:
            try:
                out.append(float(c) * (1000 if k else 1))
            except ValueError:
                pass
    return out


def near(text: str, target: float, tol_abs: float | None = None, tol_rel: float | None = None) -> bool:
    return any((tol_abs is not None and abs(v - target) <= tol_abs)
               or (tol_rel is not None and target and abs(v - target) / abs(target) <= tol_rel) for v in numbers(text))


NOT_SIGNIFICANT = re.compile(r"\b(?:not|no|isn't|isn’t|n't)\s+(?:statistically\s+)?significan", re.I)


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
        says = bool(re.search(r"significan", answer, re.I)) and not NOT_SIGNIFICANT.search(answer)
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
    months = pd.period_range("2023-01", "2025-12", freq="M")
    season = {1: .85, 11: 1.15, 12: 1.4}
    t = np.arange(len(months))
    level = 1000 * 1.02 ** t * np.array([season.get(p.month, 1) for p in months])
    pd.DataFrame({"month": months.astype(str), "sales": (level * rng.normal(1, .04, len(t))).round(0)}).to_csv(
        folder / "monthly_sales.csv", index=False)
    truth = [1000 * 1.02 ** (36 + i) * season.get(m, 1) for i, m in enumerate((1, 2, 3))]

    def grade(answer, asked):
        hits = [near(answer, v, tol_rel=0.12) for v in truth]
        return all(hits), f"truth Jan-Mar {[round(v) for v in truth]} within 12%: {hits}"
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


def run(repeats: int = 2, level: str = "high", endpoint=None) -> tuple[list[Run], dict]:
    tmp = Path(tempfile.mkdtemp(prefix="zen-eval-"))
    store = Store(tmp / "data")
    chat = store.create_chat(store.create_workspace("eval")["id"])
    saver = SqliteSaver(sqlite3.connect(tmp / "cp.db", check_same_thread=False))
    bus = EventBus()
    clients: dict = {}

    def model_for(lane, cancel):
        return clients.setdefault(id(cancel), ModelClient(endpoint, slot=1, cancel=cancel))

    runs = []
    for name, make in JOBS.items():
        for r in range(repeats):
            ws = Workspace(tmp / f"ws-{len(runs)}")
            question, grade = make(ws.files, np.random.default_rng(100 + r))
            for p in ws.files.iterdir():
                ws.adopt(p.name, by="user")
            index = SearchIndex(tmp / f"index-{len(runs)}.db", None)
            tasks = TaskManager(store, lambda c, ws=ws, index=index: (ws, index), model_for, bus, saver)
            started = time.monotonic()
            out = tasks.start(chat["id"], name, question, level)
            task_id, asked = out.result["task"], False
            while time.monotonic() - started < TIMEOUT:
                task = store.task(task_id)
                if task["status"] == "input-required":
                    asked = True
                    tasks.message(chat["id"], task_id, ANSWERS.get(name, "Use your judgment."))
                elif task["status"] in ("completed", "failed", "canceled"):
                    break
                time.sleep(1)
            task = store.task(task_id)
            if task["status"] in ("submitted", "working", "input-required"):
                tasks.cancel(chat["id"], task_id)
            answer = " ".join([str((task["result"] or {}).get("answer") or ""),
                               *map(str, (task["result"] or {}).get("caveats") or [])])
            ok, note = grade(answer, asked) if task["status"] == "completed" else (False, f"ended {task['status']}: {task['error']}")
            runs.append(Run(name, ok, note, time.monotonic() - started, {"steps": task["step"], "answer": answer[:1500]}))
            print(f"{'PASS' if ok else 'FAIL'} {name} ({task['step']} steps, {time.monotonic() - started:.0f} s): {note}",
                  flush=True)
    return runs, {"model": "Qwen4-35B-A3B (Kaggle)", "thinking": level, "repeats": repeats, "lane": "worker (slot 1)"}
