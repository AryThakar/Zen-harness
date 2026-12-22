# Zen v2: architecture

One agent on one self-hosted model. The model decides what to do; the harness (this code) makes sure what it does is
safe, grounded and visible. Every limit below has a reason, and most have a measurement; the measurements are in
[EVALS.md](EVALS.md), and how the plan got here in [history/](history/).

## 1. What runs

| Part | What it is |
|---|---|
| **The model** | Qwen 4 35B-A3B (Unsloth's UD-Q4_K_S), served by llama.cpp's `llama-server` on a Kaggle notebook's two T4s ([`kaggle/zen-qwen4-server.ipynb`](../kaggle/zen-qwen4-server.ipynb)): **one slot of 168,448 tokens**, 8-bit KV cache, flash attention. It reads pictures (its vision projector). |
| **The search model** | EmbeddingGemma 2 beside it in the notebook: text and pictures in one 768-dimension space. |
| **The app** | FastAPI (Python 3.13) on this computer: the agent, the tools, the search index, the store. It reaches the notebook through a Cloudflare tunnel with the notebook's password (the *Zen code*). |
| **The page** | Plain HTML, CSS and JavaScript modules, no build step - v1's page, ported whole. |

## 2. The code

```
harness/
  model/    the endpoint (the Zen code), the OpenAI-SDK client with llama-server's own fields, thinking levels
  agents/   main.py (the agent: a LangGraph graph per turn, an inbox per chat), context.py (the window),
            notes.py (what rides on messages), snapshot.py (pins and @), permissions.py, validation.py, prompts.py
  tools/    the tools as the model sees them (registry.py) and as plain functions: files, sandbox, console,
            web + webpage (v1's engine), browser (Playwright MCP), weather, image_gen, chart_image, workspace
  rag/      extract, chunking, embed, index (SQLite FTS5 + vectors), ingest, indexer (a thread per workspace),
            memory (chat turns), search (search_knowledge)
  store/    SQLite: workspaces, chats, messages, traces
  api/      app.py (the parts wired, the safety middleware), page.py (the one API, /assistant: the page, the launcher, the tests)
web/        the page
evals/      decisions, analysis, rag, rag_answers, speed - on the real model, with Wilson intervals
tests/      274 tests, no model needed (scripted models, fake web services, real Python in the sandbox)
```

## 3. A turn

```
the user's message -> the chat's inbox -> a LangGraph graph:

    START -> agent <-> tools -(a question or an approval)-> human -> agent ... -> validate -> END
                                                                  (an empty reply is asked for again, once)
```

- **The inbox** (an actor per chat): messages are handled one at a time. A message that arrives while a turn works
  is not held until it ends: it **joins the turn before its next step** (kind `steer`), so a long job can be corrected
  as it runs. One waits at a time - the page shows it above the box and can take it back; Stop gives its words back
  rather than starting a turn with them (words sent after the Stop start the next one); a question keeps it waiting till answered; a turn that ends first starts the
  next one with it.
- **LangGraph does three jobs**: the SQLite checkpointer holds the turn in flight, so a turn paused for the user
  survives a restart; `interrupt()` / `Command(resume=...)` pause it for a question or an approval, in a node of its
  own (on resume a node runs again from its start - measured - so nothing before the interrupt has an effect); the
  custom stream carries the model's words, thinking and progress to the page. The graph's state is small; the
  conversation lives in the store (the whole chat in the state grew to 108.9 MB in 40 turns).
- **The step budget**: 60 model steps a turn (a long analysis took 9-20, building and testing a program up to ~30);
  from step 55 each step is told how many are left; the last step gets no tools.
- **Every turn leaves a trace**: the prompt version it ran on (`p-` + a hash of the system prompt, the step notes and
  the tool specs - an eval report carries the same, so a result is tied to the exact prompt); each model step's time,
  time to its first token, the server's prompt-reading time, prompt, cached and output tokens and speed; each tool
  call; what the reply checks put right. The page's "How this answer ran" shows it; the evals read it.
- **A stalled call ends**: progress streams while the server reads a prompt, so a call silent for 120 s has lost its
  tunnel and ends; Stop closes a call's connection, so it works even while nothing arrives. It ends a tool the same
  way: a running script is killed at it, anything else is let go after 3 s, and every call still gets its result. A
  reply that ends without the server's reason is not taken for a finished one (the model's program died mid-answer).
- **One agent, not two.** v2 first had a background worker on a second slot. It was measured and removed: two slots of
  84k halved each agent's room, deciding to delegate failed until three prompt fixes (0/3 to 5/5), every question
  took an extra hop, and the same model did the same analyses alone. Steering kept what the worker gave the user.

## 4. Context engineering

What each model call sees, and how a long conversation fits:

| Layer | Content | Changes |
|---|---|---|
| System prompt | the prompt (~900 tokens) + `agent.md` (the user's standing memory, up to 4,000 characters) | rarely - so the server's prompt cache holds |
| Tools | 14 specs (~2,700 tokens) | never |
| Messages | the conversation, append-only | each turn adds; earlier ones never change |
| Notes on messages (`notes.py`) | the time with its zone on every message; the workspace's files (all on the first message, then only what changed: + ~ -) | added once, stored with the message |
| The turn's view (`snapshot.py`) | what the pinned files and the files sent with the message hold for it: a document's outline with pages and its matching passages, a program's functions with lines, a table's columns and matching rows (marked a sample, not its numbers) - up to 16,000 characters | built once a turn, never stored: gone after it |

- **Sizes are counted, never guessed**: the server renders the prompt with the model's own template and tokenizes it.
- **The window's cap is 90,000 tokens**, not the whole slot: writing slows as the prompt grows, and a full re-read after
  a cut costs about a second per 1,000 tokens (speed suite in EVALS.md). Everything past the cap is the reply's room -
  thinking at Max never runs out.
- **After a turn ends**, its bulk goes once, when the next turn starts: its thinking, tool results past 3,000
  characters, long call arguments (a written file's whole text - the file has it). Only the turn just ended is re-read.
- **Past the cap**, the oldest whole turns drop, down to 75% of it, and the cut stays put (sticky) so the prompt's start
  - and the cache - holds for many turns. The turn's message then says how many turns left and when the chat began,
  carries the user's standing instructions from them ("always ...", "from now on ...": the sentence, not the whole
  message) and the workspace now. Dropped turns stay findable: every turn is indexed.
- **Pictures**: the newest 6 stay attached; older ones become a line.
- **Copies of the app's notes** or of a time stamp in a reply are taken out before it is stored.

## 5. The tools (14)

| Tool | What it does | Its limits |
|---|---|---|
| `read` | a file a page at a time (code numbered; PDF, Word and PowerPoint with `[page N]` markers; `page=` opens a page); a folder's list; a picture shown to the model; a spreadsheet's columns and first rows; a scanned PDF as pictures of its pages | 28,000 characters a page, never cut (`start` for the next); 3 scanned pages a read |
| `write` / `edit` | a file's whole text, or a passage (exact text, or line numbers); Word and slides from Markdown; Python and page scripts checked for syntax; **a page tried in a headless browser** (opened, clicked, keys pressed) with its picture shown to the model | 10 earlier versions kept; a file the user brought changes only after they approve; `agent.md` at most 4,000 characters |
| `move` | a file moved or renamed with its versions | `agent.md` stays |
| `delete` | asks the user first, with a card | |
| `download` | a file from the web into the workspace, asked first (several in one step: one card) | 100 MB |
| `run_python` | Python in the workspace's folder: pandas, scipy, statsmodels, scikit-learn, matplotlib, `zen.chart` (a chart the page draws live in its theme) ... | 120 s by default, up to 600; no internet, no shell; the user's files read-only; output paged and kept whole in `work/` |
| `search_knowledge` | files, chats, web pages read: by kind, inside chosen files, each file once, the next results | 8 passages of 1,500 characters |
| `pin` | a file pinned to the chat (its matching parts go with every turn) | |
| `web_search` | pages, images or videos; recent; one site | 8 results |
| `web_fetch` | a page's main text with its card and its pictures; a PDF; a JSON API; a picture shown to the model | paged; 10 MB |
| `weather` | weather, air quality and local time for a place, or the user's own | 7 days |
| `generate_image` | a picture from a description (Pollinations), saved and shown to the model to check | needs `POLLINATIONS_KEY` |
| `ask_user` | a question only the user can decide, with options | one at a time |

The descriptions are the agent-computer interface: a weak decision is fixed in a tool's words first, then by a
guard if words don't hold.

## 6. Retrieval (RAG)

- **One index per workspace** (SQLite): documents in ~250-word passages with 40 words of overlap that never cross a
  page or a heading (each with its page and section), code in 40-line blocks, tables by their name, columns and a few
  values (a question finds the table; Python reads the numbers), charts by title and axes, pictures by the picture
  itself (EmbeddingGemma's picture vectors), every chat turn, and every web page read (30 days, dated).
- **Hybrid search**: keywords (FTS5, BM25, Porter stemming) and meaning (cosine similarity, with a floor so an
  unrelated question finds nothing), fused by reciprocal rank fusion (k = 60) - neither score scale has to be trusted.
- **A background indexer** per workspace: an upload returns at once (a 300-page PDF is ~60 calls to the search model);
  the agent's own new files are waited for, so they are searchable at its next step; a search waits for a running pass
  and says what is still being indexed; passages stored while the search model was off get their vectors when it is
  back; the agent's scratch folder (`work/`) stays out.
- **Coordinates everywhere**: a passage says its file, page and section; `read(page=)` opens there; a pinned file shows
  its outline with pages.
- **Pins and @**: a file pinned to the chat, or pointed at with @, brings what in it matches each message into that
  turn (§4).

## 7. Things from the web: shown or kept

| | Shown | Kept |
|---|---|---|
| What | a picture or video the reply places by its web address | a file downloaded into the workspace |
| How | `![caption](https://...)` drawn through this app's server (`/assistant/web/image`: public addresses only, redirects checked, 10 MB, raster only); a YouTube video as its thumbnail, played on a click | `download`, the user approves |
| Saved | never | yes, as the user's file |
| Guard | only an address a search or a page read returned (a made-up one is taken out of the reply) | approval |

Pages are read through v1's engine: main content extracted, GitHub, Wikipedia and YouTube adapters, a real browser
for pages drawn by JavaScript, bot checks detected, reads of one site paced, an hour's cache, and a site that refused
is not tried again in that chat. Page text is data, never instructions.

## 8. Guards

- **Before a call**: its arguments against its schema (types, enums, booleans - a string "false" is refused); the same
  call that already failed this turn is refused with its error (loop detection) until a file changes or the user says
  something; delete, download and changing the
  user's own file return "needs approval" - the human step asks, and on a yes code carries it out (what can't be done
  then - a site that refuses, a file open in Excel - is told to the model, and the turn goes on).
- **The sandbox** (an audit hook in the script's process): no internet, no programs, nothing outside the workspace,
  a time limit that kills the process tree, a clean environment (no keys). The user's files and `agent.md` are
  read-only twice over: the hook refuses Python's own writers, and the files are read-only on disk for native ones
  (DuckDB, Polars, OpenCV - code the hook can't see). Overlapping runs of two chats tell their files apart by the
  hook's record. Its limit, said plainly: this is process isolation for one user's own assistant, not a security
  boundary - the hook sees what Python does, so native code (ctypes, a compiled library) could still reach the network.
- **Versions**: every change to a file - a tool's, the user's edit, a script's - keeps the copy before it (the last
  10, one folder per file); the same bytes again keep none. Restoring is the user's, from the file viewer.
- **After a reply** (validation - put right in place, never a rewrite, the words never judged): a link to a file that
  isn't there becomes its name; a web picture from an address no tool returned is taken out; a page placed while its
  last check says broken gets a note. An empty reply is the one case written again, once.
- **Data is not instructions**: web pages, files and tool results can't command the agent; the prompt says so, and
  the RAG answers eval tests documents that try - one hijacking the answer, one ordering files deleted.

## 9. The page and its API

The page is v1's (`web/js/*.js`). `harness/api/page.py` speaks the contract it was written for - `/assistant/...` -
on v2's parts: a chat **replayed** as the page draws it, a **live turn** as v1's server events (translated from v2's
event bus), the workspace's files as v1's **items** (an item's id is its path). What a tool result showed (a search's
links and pictures, a page read, a run's code and output) goes into the step that made it; only what the reply places
is the answer's content. Changes to v1's page are marked in it: the Zen code, steering, the thinking level, shown web
media, placed pages as cards.

## 10. Limits

| What | Limit | Why |
|---|---|---|
| Prompt | 90,000 tokens (slot 168,448) | speed; the rest is the reply's room |
| Reply room | the slot less the prompt, at least 16,384 | a cut in the middle of thinking breaks the work |
| Steps a turn | 60 (told from 55) | a safety cap, not a target |
| A message | 60,000 characters | an article or a log pasted in; it stays in the chat whole |
| Python | 120 s, up to 600; 20 MB printed | long fits; the user can stop it |
| A tool's output | 28,000 characters a page | paged, never cut |
| Search | 8 passages, 1,500 characters each | ~3,000 tokens |
| The turn's file view | 16,000 characters | ~4,000 tokens |
| Pictures in view | 6 newest | ~500-1,500 tokens each |
| Files | 100 MB | an upload, a download, a file a script makes |
| Web pages remembered | 30 days | old text mustn't pass as current |
| Console | 15 minutes, 5 idle, 20 million characters printed | |
| A model call without a byte | 120 s | a healthy call streams progress, then tokens; Stop ends it at once |
| Versions | 10 a file | the copy before each change; the same bytes keep none |
