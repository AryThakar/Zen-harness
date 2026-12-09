<div align="center">

<img src="docs/images/logo.png" width="84" alt="">

# Zen harness · v2

**One agent, one self-hosted model, and a harness that makes its work safe, grounded and visible.**

[![CI](https://github.com/AryThakar/Zen-harness/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/AryThakar/Zen-harness/actions/workflows/ci.yml)
![Platform: Windows 10 | 11](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB)
![Model: Qwen 4 35B-A3B](https://img.shields.io/badge/model-Qwen%204%2035B--A3B-8E7DF5)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

[How it works](docs/ARCHITECTURE.md) · [Evals](docs/EVALS.md) · [The model on Kaggle](kaggle/)

<a href="docs/demo.mp4"><img src="docs/images/teaser.webp" width="880" alt="Zen at work: an analysis whose charts draw themselves, a dashboard opening, a poster made, a game played"></a>

<sub><a href="docs/demo.mp4">The 90-second film</a> · <a href="https://github.com/AryThakar/Zen-harness/releases/latest">Download for Windows</a></sub>

</div>

Zen is a personal assistant on an open model you run yourself - **Qwen 4 35B-A3B** on a free Kaggle notebook. It
talks with you and does the work itself: analyses your tables with real statistics, researches the web and cites
what it read, finds things in your documents by meaning, writes and runs programs, builds pages and games that run
in the chat. The model decides what to do; **the harness makes sure it is done safely and correctly** - and every
claim about how well it works is measured.

## What it does

- **Works in steps** - a long job (an analysis with a test and a forecast, a program built and tested, research
  across sources) takes as many steps as it needs, up to 60 a turn, and its status says what it is doing now - what
  it is about to do in a few words, the file it reads, the file it writes and how far. **You can write while it
  works**: your message waits above the box (one at a time, and you can take it back) and joins the job before its
  next step.
- **Your files, found by meaning** - documents, code, tables, pictures, earlier chats and pages read, searched by
  keywords and by meaning together, each passage with its page and section. Pin a file, or point at one with `@`, and
  what in it matches each message comes with it.
- **Data analysed in real code** - the model writes and runs Python (pandas, scipy, statsmodels, scikit-learn) in a
  sandbox, and its answers are checked against truths built into test data: an A/B test's significance, a seasonal
  forecast, a churn driver, a messy European export's total ([the analysis eval](docs/EVALS.md)). Charts are drawn
  live in the app's theme. When data reads two ways (03/04 - March or April?), it asks.
- **The web, shown or kept** - search pages, pictures or videos; read pages, PDFs, GitHub, wikis. A picture from the web
  is **shown** in the chat through the app (never saved, no approval); a file you want **kept** is downloaded only after
  you approve.
- **Builds things that run** - with Playwright MCP installed, every page or game it writes is tried in a headless
  browser (opened, clicked, keys pressed) and it sees its screenshot before calling it ready; you can run a Python
  program yourself and type into it, in a console docked under the file - it keeps running while you look elsewhere,
  and a program that fails offers "Ask Zen to fix".
- **Understands pictures** - send a photo (a receipt, a chart, a screenshot) and ask about it.
- **Reports you can hand on** - Word documents and slides built from its findings, charts included.
- **Remembers you** - your standing wishes and what it learns go in a memory file (`agent.md`) that every chat of the
  project reads; you can open and edit it.
- **Weather and pictures** - weather and air quality for a place; pictures made from a description.
- **Asks before acting** - deleting, downloading and changing your own files wait for your click; when data reads
  two ways, it asks which, with what each reading gives.
- **Every change can be undone** - each change to a file (the agent's, yours, a script's) keeps the copy before it;
  see what each one changed, red and green as in git, and restore any of the last 10 from the file viewer. A file
  open beside the chat follows Zen's changes as they happen (asking first over edits you haven't saved).
- **Shows how every answer ran** - its steps, each one's time and time to first token, the tokens, how much of the
  prompt came from the cache, and the prompt version it ran on.
- **You choose how hard it thinks** - Low, High or Max, per message.

## See it work

The app in use, in its dark theme.

| | | |
|---|---|---|
| ![A café's year of sales: four key numbers, revenue a day by season and category, and the regression behind it](docs/images/data.webp) **Ask your data** - what drives a year of sales, in real statistics, and a forecast with its range | ![A second message waiting above the box while the analysis runs: "Joins at the next step"](docs/images/steering.webp) **Write while it works** - your message waits, then joins the job before its next step | ![An answer about a 522-page handbook, its source tag opening the PDF at the page beside it](docs/images/documents.webp) **Answers say the page** - a source tag opens the PDF there |
| ![A dashboard page Zen wrote, open beside the chat: key numbers, monthly revenue, the share by category](docs/images/dashboard.webp) **Builds pages** - a live dashboard from the analysis, in Zen's colours | ![Samurai, a duel game Qwen 4 wrote in a real Zen chat, mid-fight](docs/images/game.webp) **Builds games** - written, tried in a headless browser, played | ![A web research answer: the trends, latte-art pictures, a video and the sites it read](docs/images/research.webp) **Researches the web** - pictures, a video and the sources it read |
| ![A winter menu poster made from a description, shown in the chat](docs/images/poster.webp) **Makes pictures** - from a description | ![A program that failed, Zen's fix and the file changed beside it, the console ready to run it again](docs/images/fix.webp) **Fixes its own code** - "Ask Zen to fix" on a failed run, the file changing as you watch | ![A permission card: delete old_menu.md? Allow or Don't allow](docs/images/approval.webp) **Asks before acting** - a delete waits for your click |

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
- **Hybrid retrieval with coordinates.** BM25 and EmbeddingGemma vectors fused by reciprocal rank - a question asked
  in other words is found first 67% of the time, against 17% for keywords alone; passages that never cross a page or
  heading; a background indexer; pinned files bring their matching parts into the turn.
- **Guardrails by code, not by prompt.** Approvals carried out by code, never the model's choice; a sandbox with no
  internet, where the user's files are read-only to Python and, on disk, to native libraries too (an audit hook in the
  script's own process: isolation for your own assistant, not a wall against hostile code); a reply's link to a
  missing file, web picture no tool returned or still-broken page put right in place. Documents that try to give
  orders are an eval case: the model refused all six.
- **Every turn traced and tied to its prompt.** Each step's time to first token, prompt-reading time, cache reuse and
  speed; each turn and each eval report carries the prompt's version (a hash of the prompt and tool specs), so a
  result is tied to the exact prompt it measured.
- **The page is v1's, whole** - a working app's page, on an API that speaks its contract (`harness/api/page.py`).

## Evals

Measured on the real model (Qwen 4 35B-A3B on Kaggle), graded by code - no model grades a model - with 95% Wilson
intervals; run 2026-12-06 on prompt `p-fb159d38f9`. Methods, every case and every run in [docs/EVALS.md](docs/EVALS.md).
The prompt now, `p-a94c9f5b89`, adds three lines to it (the app's notes on a message; build big things in steps; keep a
saved instruction's conditions), sharpens one (a number credited to a page is one that page gave; a failure is said as
the tool said it), two notes to `run_python`'s description (programs run without a terminal; a forecast says which way
is good) and a chat-naming line that names a chat after the user's words; its re-run is next.

| Suite | What it measures | Result |
|---|---|---|
| Decisions | one hard moment of a turn (search a 1,412-page PDF instead of parsing it; take in a message sent mid-job; report a finished job faithfully ...), sent exactly as the app sends it | 33/35 (0.81-0.98) |
| Analysis | the whole agent on six jobs with the truth built into the data | 18/18 (0.82-1.00) |
| RAG answers | cited answers, "not in your documents", two prompt injections, a pinned file | 21/21 (0.85-1.00) |
| Retrieval | a question in other words, found first: hybrid vs keywords | 67% vs 17% |
| Speed | first token on a cached turn; writing speed from a 4k to a 90k prompt | 0.7-1.7 s; 38 → 24 tokens/s |

The one miss is the model's: twice it checked the data once more before reporting a finished job. The run also found
four faults - three in the evals, one in the app - each fixed and listed in EVALS.md.

## Download for Windows

**[Zen-harness 2.0.1 for Windows](https://github.com/AryThakar/Zen-harness/releases/latest)** (64-bit zip): unzip it
anywhere, run `Zen-harness.exe`, and paste the Zen code your Kaggle notebook prints. Python, its libraries and the
browser engine are inside; nothing is installed.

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

236 tests, no model needed: the agent and the page's API with scripted models, the tools against fake web
services, the sandbox and the console with real Python, and the evals' own graders (so a grader's error can't pass
for the model's). The evals on the real model: `python -m evals.run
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

v1 - three helpers on Qwen 3.6, released as Zen harness 1.3 - is tagged [`v1.3.0`](https://github.com/AryThakar/Zen-harness/releases/tag/v1.3.0).

## License

Open source under the [Apache License 2.0](LICENSE) ([NOTICE](NOTICE)), from v2.0.0 on (the 1.x releases were under
the PolyForm Noncommercial License 1.0.0). The model, llama.cpp and the libraries are separate works under their own
licenses ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
