# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""python -m evals.run decisions|analysis|rag|rag_answers|speed|all [--repeats N] [--level low|high|max]

Runs on the model the app is connected to (or ZEN_CODE in the environment) and writes evals/results/<suite>-<when>.md.
"""

from __future__ import annotations

import argparse

from . import analysis, decisions, rag, rag_answers, speed
from .common import endpoint, report

SUITES = {"decisions": (decisions, 3, "low"), "analysis": (analysis, 2, "high"), "rag": (rag, 1, ""), "rag_answers": (rag_answers, 2, "low"),
          "speed": (speed, 1, "low")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=[*SUITES, "all"])
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--level")
    args = parser.parse_args()
    end = endpoint()
    for name in SUITES if args.suite == "all" else [args.suite]:
        module, repeats, level = SUITES[name]
        runs, meta = module.run(args.repeats or repeats, args.level or level, endpoint=end)
        print(f"\n{name}: report written to {report(name, runs, meta)}\n", flush=True)


if __name__ == "__main__":
    main()
