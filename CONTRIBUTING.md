# Contributing to Zen harness

Thanks for your interest in Zen harness. This covers setting it up, verifying a change and submitting it.

## Prerequisites

- **Windows 10 or 11** (the sandbox and the Windows app are written for it; most of the code is portable)
- **Python 3.11+** (tested on 3.13)
- For the browser tool and the page checks: **Node.js 22+** and Playwright MCP, driving the installed
  Microsoft Edge (see the README's *Run it*)
- For anything the model does: Qwen 4 35B-A3B on the Kaggle notebook in [`kaggle/`](kaggle/) (one slot of 168,448
  tokens), connected with its Zen code in Zen's Model settings

## Setting up

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock -e ".[dev]"
copy .env.example .env
```

## Verifying a change

These run without the model, and are what CI runs:

```powershell
.venv\Scripts\python.exe -m pytest -q
```

No test needs Node, Edge or the network: a test that needs the headless browser's verdict gives its own
(`tests/conftest.py`).

The tests prove the tools, the contracts and the checks with fixed inputs - they say nothing about how the model
uses them. For a change to a prompt, a tool's description or a check, also run the evals on the real model (with
the notebook connected) and put their reports in the pull request:

```powershell
.venv\Scripts\python.exe -m evals.run decisions|analysis|rag|rag_answers|speed|all
```

Each report names the prompt version it measured (a hash of the prompt and the tool specs), so a result is tied to
the change. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) explains every guard and limit with the reason behind it;
[`docs/EVALS.md`](docs/EVALS.md) how the evals grade, and the last results.

## How the code is written

- **Tools are plain functions** with direct tests and no model inside; the model reaches them through fixed
  contracts, and a call that breaks one is refused with a clear reason, never repaired.
- **Reply checks put right only what they can check exactly** (a link to a missing file, a web picture no tool
  returned), in place - never a rewrite, and the words are never judged.
- **A grader is code too**: a change to one comes with a test in `tests/test_evals.py` that holds the case it fixes.
- Each module opens with a docstring explaining its role and why it is built that way; comments explain **why**,
  often with the measured failure that made a rule necessary.
- Prefer a clearer name or structure over a comment that restates the code; named constants over magic numbers.
- What the model reads - its prompt and tool descriptions - names only tools and fields it has; every spec is valid
  tool JSON with each field described (`tests/test_registry.py`).

## Submitting changes

1. Fork the repository and create a branch.
2. Keep commits focused, with messages that say why.
3. Run the tests above, and try the change on the model where it matters.
4. Open a pull request describing the change, its motivation and how you verified it.

## License

Zen harness is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE). By contributing, you agree
that your contribution is licensed under those same terms, and that AryThakar may also license it, as part of
Zen harness, under other terms, including for commercial use.
