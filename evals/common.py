# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What every eval suite shares: the model endpoint, pass rates with confidence intervals, and the report.

A pass rate from a few repeats is not a number on its own: each is reported with its 95% Wilson interval
(e.g. 3/3 is 0.44-1.00), so a reader sees how much the sample supports.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from harness.agents import prompts
from harness.config import settings
from harness.model import Endpoint, load, parse_code
from harness.tools import registry

RESULTS = Path(__file__).resolve().parent / "results"


def endpoint() -> Endpoint:
    """The model to evaluate: ZEN_CODE in the environment, else the app's saved endpoint."""
    code = os.environ.get("ZEN_CODE")
    found = parse_code(code) if code else load(settings.model_settings)
    if found is None:
        raise SystemExit("No model: set ZEN_CODE to the notebook's Zen code, or connect the app first.")
    return found


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% Wilson score interval of a pass rate k/n."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass
class Run:
    case: str
    passed: bool
    note: str = ""
    seconds: float = 0.0
    details: dict = field(default_factory=dict)


def summary(runs: list[Run]) -> list[dict]:
    """Per case: passes, runs, rate, interval, mean seconds - in the order the cases first ran."""
    out = []
    for case in dict.fromkeys(r.case for r in runs):
        mine = [r for r in runs if r.case == case]
        k, n = sum(r.passed for r in mine), len(mine)
        lo, hi = wilson(k, n)
        out.append({"case": case, "passed": k, "runs": n, "rate": k / n, "ci": [round(lo, 2), round(hi, 2)],
                    "seconds": round(sum(r.seconds for r in mine) / n, 1)})
    return out


def report(suite: str, runs: list[Run], meta: dict) -> Path:
    """evals/results/<suite>-<when>.md and .json: the table, the total, every run's note - and the prompt version the
    runs used (prompts.version), so a result is tied to the exact prompt and tools it measured."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    meta = {"prompt": prompts.version(registry.specs()), **meta}
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    rows = summary(runs)
    k, n = sum(r.passed for r in runs), len(runs)
    lo, hi = wilson(k, n)
    lines = [f"# Eval: {suite}", "", f"{datetime.now():%Y-%m-%d %H:%M} · " + " · ".join(f"{a}: {b}" for a, b in meta.items()), "",
             "| case | passed | rate | 95% CI | s per run |", "|---|---|---|---|---|"]
    lines += [f"| {r['case']} | {r['passed']}/{r['runs']} | {r['rate']:.0%} | {r['ci'][0]:.2f}-{r['ci'][1]:.2f} | {r['seconds']} |"
              for r in rows]
    lines += ["", f"**Total: {k}/{n} = {k / n:.0%} (95% CI {lo:.2f}-{hi:.2f})**", "", "## Runs", ""]
    lines += [f"- {'PASS' if r.passed else 'FAIL'} **{r.case}** ({r.seconds:.1f} s): {r.note}" for r in runs]
    md = RESULTS / f"{suite}-{stamp}.md"
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (RESULTS / f"{suite}-{stamp}.json").write_text(json.dumps(
        {"suite": suite, "meta": meta, "summary": rows, "total": [k, n], "runs": [asdict(r) for r in runs]},
        indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return md


class Timer:
    def __enter__(self):
        self.start = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.seconds = time.monotonic() - self.start
