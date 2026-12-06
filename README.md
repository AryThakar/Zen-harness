<div align="center">

<img src="docs/images/logo.png" width="84" alt="">

# Zen harness · v2

**One agent, one self-hosted model, and a harness that makes its work safe, grounded and visible.**

![Platform: Windows 10 | 11](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB)
![Model: Qwen 4 35B-A3B](https://img.shields.io/badge/model-Qwen%204%2035B--A3B-8E7DF5)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-orange)](LICENSE)

[How it works](docs/ARCHITECTURE.md) · [Evals](docs/EVALS.md) · [The model on Kaggle](kaggle/)

</div>

Zen is a personal assistant on an open model you run yourself - **Qwen 4 35B-A3B** on a free Kaggle notebook. It
talks with you and does the work itself: analyses your tables with real statistics, researches the web and cites
what it read, finds things in your documents by meaning, writes and runs programs, builds pages and games that run
in the chat. The model decides what to do; **the harness makes sure it is done safely and correctly** - and every
claim about how well it works is measured.

## What it does

- **Works in steps** - a long job (an analysis with a test and a forecast, a program built and tested, research
  across sources) takes as many steps as it needs, up to 60 a turn. **You can write while it works**: your message
  joins the job before its next step.
- **Your files, found by meaning** - documents, code, tables, pictures, earlier chats and pages read, searched by
  keywords and by meaning together, each passage with its page and section. Pin a file, or point at one with `@`, and
  what in it matches each message comes with it.
- **Data with real statistics** - Python in a sandbox: tests chosen from the data with effect sizes, forecasts checked
  against a baseline on held-out months, drivers ranked by permutation importance; live charts in the app's theme.
  When data reads two ways (03/04 - March or April?), it asks.
- **The web, shown or kept** - search pages, pictures or videos; read pages, PDFs, GitHub, wikis. A picture from the web
  is **shown** in the chat through the app (never saved, no approval); a file you want **kept** is downloaded only after
  you approve.
- **Builds things that run** - with Playwright MCP installed, every page or game it writes is tried in a headless
  browser (opened, clicked, keys pressed) and it sees its screenshot before calling it ready; you can run a Python
  program yourself and type into it.
- **Weather and pictures** - weather and air quality for a place; pictures made from a description.
- **Asks before acting** - deleting, downloading and changing your own files wait for your click.
- **You choose how hard it thinks** - Low, High or Max, per message.

## How it works

```
the page (web/)  --HTTP + server-sent events-->  FastAPI (harness/api)
                                                     |
                     the agent: a LangGraph graph per turn, an inbox per chat
                     agent <-> tools -> (question / approval) -> human -> ... -> validate
                       |            |                                   |
           Qwen 4, one 168k slot    14 tools, through one permission layer     checks on the reply
           (Kaggle, llama.cpp)      files · sandbox · search · web · weather · pictures
                                            |
                 workspace (files by path, 10 versions) + search index (FTS5 + EmbeddingGemma) + store
```

The decisions behind it, each measured (details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):

- **One agent, not two.** v2 first had a background worker on a second slot. Two slots of 84k halved each agent's
  room, deciding to delegate failed until three prompt fixes, and the same model did the same analyses alone - so it
  went. The agent now has the whole 168k slot, and steering kept what the worker gave the user.
- **Context engineering for one cached slot.** A fixed system prompt; what changes (the time, the files) rides on the
  newest message, append-only; a turn's bulk (thinking, long results) goes once it ends; the window stops at 90k
  tokens because writing slows as the prompt grows; a cut leaves a note with your standing instructions, and dropped
  turns stay searchable.
- **Hybrid retrieval with coordinates.** BM25 and EmbeddingGemma vectors fused by reciprocal rank; passages that never
  cross a page or heading; a background indexer; pinned files bring their matching parts into the turn.
- **Guardrails by code, not by prompt.** Approvals carried out by code; a sandbox with no internet and read-only user
  files; replies checked for files that don't exist, numbers no tool returned, web addresses no tool found and pages
  that are still broken.
- **The page is v1's, whole** - a working app's page, on an API that speaks its contract (`harness/api/page.py`).

## Evals

Measured on the real model (Qwen 4 35B-A3B on Kaggle), graded by code, with 95% Wilson intervals - methods and every
run in [docs/EVALS.md](docs/EVALS.md).

<!-- EVALS-TABLE -->

## Run it

**The model**: open [`kaggle/zen-qwen4-server.ipynb`](kaggle/zen-qwen4-server.ipynb) on Kaggle (GPU T4 x2, Internet
on) and *Run All*; it prints a **Zen code** ([details](kaggle/)).

**The app** (Python 3.11+, tested on 3.13, on Windows):

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.lock -e .
copy .env.example .env
.venv/Scripts/python.exe -m uvicorn harness.api.app:app
```

Open http://localhost:8000, paste the Zen code in **Model settings** (they open by themselves the first time; the code
is kept in `model.env`, git-ignored), make a project and ask.

**Optional**: [Playwright MCP](https://github.com/microsoft/playwright-mcp) with Node and Microsoft Edge
(`ASSISTANT_PLAYWRIGHT_MCP`) - pages drawn by JavaScript, and the page check; a Pollinations key
(`POLLINATIONS_KEY`) for pictures.

| Setting | What it is |
|---|---|
| `ZEN_DATA_DIR` | projects, chats and files (default `data/v2`) |
| `ZEN_MODEL_SETTINGS` | where the Zen code is kept (default `model.env`) |
| `ZEN_MAX_UPLOAD_MB` | the largest file (default 100) |
| `ASSISTANT_NAME`, `ASSISTANT_USER_NAME` | the assistant's name and yours |
| `ASSISTANT_HOME_LOCATION` | your place, for the weather (else found from your internet address, city level) |
| `ASSISTANT_PLAYWRIGHT_MCP`, `ASSISTANT_BROWSER` | Playwright MCP's folder; the browser it drives (default `msedge`) |
| `POLLINATIONS_KEY` | for pictures |

## Tests

```bash
.venv/Scripts/python.exe -m pytest
```

About 170 tests, no model needed: the agent and the page's API with scripted models, the tools against fake web
services, the sandbox and the console with real Python. The evals on the real model: `python -m evals.run
decisions|analysis|rag|rag_answers|speed|all`.

## Layout

```
harness/   model · agents (the turn, context, notes, snapshot, guards, validation, prompts) · tools · rag · store · api
web/       the page (v1's): plain HTML, CSS and JavaScript modules, no build step
evals/     the evals and their reports (evals/results/)
tests/     tests, no model needed
kaggle/    the notebook that serves Qwen 4 and EmbeddingGemma 2
desktop/   the Windows app's source
docs/      architecture, evals, history
```

v1 - three helpers on Qwen 3.6, released as Zen harness 1.3 - is on the `main` branch.

## License

Source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE): free for noncommercial use; commercial use
needs a license from [AryThakar](https://github.com/AryThakar). The model, llama.cpp and the libraries are separate
works under their own licenses ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
