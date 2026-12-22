# Zen-harness v2: code map (2026-12-09)

A working map of the whole codebase, read file by file: what each part does, the approach behind it, what an
interviewer would ask about, and what the review found - each finding with what became of it.

## 1. The system in one picture

```
 Browser page (web/, no build step)                 Desktop launcher (desktop/Zen.cs, optional)
   app.js  assistantView ── SSE ──┐                   starts uvicorn + opens a WebView2 window
                                  │
 FastAPI (harness/api)            ▼
   page.py  /assistant/...  ── the page's contract: replay a chat, translate live events, files as items
   app.py   wiring: ModelHub (the Zen code), Parts (store + workspaces + indexes), safety middleware
                                  │
 Agent (harness/agents)           ▼
   main.py  an inbox per chat (actor) ─► LangGraph turn: agent ⇄ tools ─► human (interrupt) ─► validate
            context.py (the window) · notes.py · snapshot.py (pins) · permissions.py · validation.py · prompts.py
                │                         │
 Model          ▼                         ▼  Tools (harness/tools, 14 for the model)
   client.py ─► Kaggle notebook        read write edit move delete download run_python search_knowledge pin
   (OpenAI SDK, llama-server extras)   web_search web_fetch weather generate_image ask_user
   Qwen 4 35B-A3B + EmbeddingGemma 2     │ sandbox (audit hook) · workspace (files + versions) · web engine
   behind one router + Cloudflare tunnel │ browser (Playwright over MCP)
                                         ▼
 RAG (harness/rag): extract ─► chunk ─► index (SQLite FTS5 + vectors, RRF) ◄─ indexer thread per workspace
 Store (harness/store): SQLite - workspaces, chats, messages (OpenAI JSON), traces
```

## 2. Size

| Part | Lines |
|---|---|
| Backend `harness/` | 10,124 - tools 5,158 · agents 1,611 · rag 1,415 · api 1,096 · model 583 · store 198 · config 51 |
| Frontend `web/` | 7,273 - JS 5,242 · CSS 1,815 · HTML 216 (+ `web/vendor/`: 7 libraries, 6.1 MB, from npm) |
| Desktop launcher | 1,289 (C# + build scripts) |
| Kaggle notebook | 331 (code cells) |
| Tests / evals | 3,878 (274 tests) / 1,047 |

Physical lines, comments included (the code is heavily commented: "measured on ..." notes); counted 2026-12-22
(the page, the launcher and the notebook: 2026-12-09).

## 3. Layer by layer

### Model (`harness/model`, 561)
- `client.py` - the OpenAI SDK against llama-server, every call streamed, llama.cpp's own fields in `extra_body`
  (`id_slot`, `return_progress`, `top_k`, `min_p`, the thinking level). **Exact token counts**: the prompt rendered
  with the model's own chat template (`/apply-template`) and tokenized (`/tokenize`); an estimate only if the server
  can't say. Typed errors with messages safe to show (gateway pages never shown raw); a tool call cut by the length
  limit is caught (`cut_call`) and never run.
- `endpoint.py` - the *Zen code*: `zen1.` + base64("address\npassword") - packaging, not encryption; checked
  against `/props` (which needs the password) before it is saved to `model.env` (git-ignored).
- `levels.py` - Low / High / Max → Qwen's `reasoning_effort`; sampling from the model card.
- `scripted.py` - a scripted model with the same interface: the agent is tested end to end with no model.

### Agent (`harness/agents`, 1,499)
- `main.py` - **an inbox per chat** (actor model, one thread each). A message sent while a turn runs **steers** it:
  it joins before the next model step. A turn is a **LangGraph graph** - `agent ⇄ tools → human → validate`:
  the SQLite checkpointer holds the turn in flight, `interrupt()` / `Command(resume=)` pause it for a question or an
  approval (a paused turn survives a restart: `restore()`), the custom stream carries thinking, text and progress.
  The graph state is tiny; the conversation lives in the store (the whole chat in state grew to 108.9 MB in 40 turns).
  60 model steps a turn (told how many are left from 55; the last gets no tools). Every turn leaves a **trace**
  (each step's time, tokens, cache; each tool; the checks) - the page's "How this answer ran" and the evals read it.
  A new chat is named by the same cached prompt plus one line, without thinking.
- `context.py` - **context engineering**: the window's cap is min(90k, slot − 16,384) - speed falls as the prompt
  grows (the speed eval: 38 tok/s at 4k, 24 at 90k). After a turn: its thinking goes, tool results shrink to 3,000 characters, long
  arguments to 400 - once, so only the turn just ended is re-read. Past the cap, the oldest whole turns drop to 75%
  of it, **sticky**, so the prompt's start - and the server's cache - holds for many turns. Binary search over exact
  counts. `agent.md` is frozen in the system prompt until a cut (a change rides on the next message instead).
- `notes.py` - what rides on user messages (never the system prompt, for the cache): the time, the workspace's
  changes (+ ~ -), the cut's note with the user's standing instructions ("always…", "from now on…").
- `snapshot.py` - **pinned and @ files**: each turn, what in them matches the message (a document's outline with
  pages and matching passages, a program's functions, a table's columns and matching rows - labelled "a sample, not
  its numbers"), within 16,000 characters, never stored.
- `permissions.py` - one layer before every tool: loop detection (the same failed call refused, until a file
  changes or the user says something), approvals
  (delete, download, changing the user's file) carried out **by code** on a yes. `validation.py` - the reply put right
  in place without a model call (unfound web media out, missing file links as text, a broken page noted); an empty
  reply retried once. `prompts.py` - the system prompt, including the answer-style guide. `events.py` - the bus.

### Tools (`harness/tools`, 4,628) - audited and cleaned this week
- `registry.py` - the 14 tools as the model sees them: descriptions as the agent-computer interface, a schema check,
  every error returned as a result the model can act on. `core.py` - one result shape, "page, never cut".
- `files.py` + `workspace.py` + `documents.py` - one write path (atomic, 10 versions kept), fuzzy name resolution
  with suggestions, Word/PowerPoint from Markdown, code syntax-checked, a written page **tried in a headless browser**
  (errors caught, its picture shown to the model).
- `sandbox.py` - `run_python` in a separate process: a Python **audit hook** refuses the network, other programs,
  writing outside the workspace, changing the user's files; versions kept before a script changes a file; time limit
  kills the process tree; output kept whole in `work/`; `zen.chart()` (line … pie, forecast with its 80% range).
  Honest limit, in its docstring: isolation for one user's assistant, not a security boundary.
- `web.py` + `webpage.py` (1,155) - search: ddgs engines in parallel, in tiers and rounds within a deadline, Wikipedia's
  API alongside, results re-ranked by meaning with RRF. Reading: **SSRF-safe** (public addresses only, every
  redirect re-checked), per-site pacing, an hour's cache, refusal memory, main-text extraction, GitHub / YouTube /
  MediaWiki adapters, a real browser when needed. `browser.py` - a generic **MCP client** (Playwright MCP over stdio).
- `weather.py`, `image_gen.py`, `chart_image.py`, `console.py` (a Python file run with the user at the keyboard).
- `filetypes.py` - what kind of file a name is (table, document, picture, page, code), one definition for every part
  of the app: uploads, downloads, the reader, the index, the file panel.
- `textfile.py` - text as it really comes: UTF-8, Excel's Windows code page, PowerShell's UTF-16, Windows line ends;
  a change is saved the way the file was. `tables.py` - one table reader (CSV of any delimiter and encoding, Excel with
  its sheets' names, Parquet) for the read tool, the pinned file's view, the file panel and the index.

### RAG (`harness/rag`, 1,373)
- `extract.py` - PDF, Word, PowerPoint, text, Markdown → blocks with page and heading. `chunking.py` - ~250-word
  passages, 40-word overlap, never across a page or a heading.
- `index.py` - **hybrid search** in one SQLite file: FTS5 BM25 (Porter) and cosine over EmbeddingGemma vectors
  (brute force over a cached matrix), fused by **reciprocal rank fusion** (k = 60), a similarity floor so an unrelated
  question finds nothing, ties taken from both ends, user words quoted (no FTS syntax), each vector tagged with its
  model. Next step past ~100k passages: an ANN index (HNSW / sqlite-vec).
- `ingest.py` + `indexer.py` - one sync for every way a file arrives; **text first** (keyword search at once), vectors
  after in batches that yield to a new file (measured: vectors-first left a 1,923-page PDF unfindable for 19 minutes);
  one background thread per workspace; stale vectors retried every 90 s. `memory.py` - every finished turn indexed
  (chat memory past the window). `embed.py` - the notebook's EmbeddingGemma (text and pictures, one space).

### Store (`harness/store`, 195)
SQLite (WAL, foreign keys): workspaces, chats (window, level, pending card, pins), messages (the OpenAI message as
JSON, with its kind and turn), traces. LangGraph's checkpointer is a separate file holding only the turn in flight.

### API (`harness/api`, 1,040)
- `app.py` - the wiring (`ModelHub`: the endpoint, one client per chat; `Parts`: store, workspaces, indexes, agent),
  middleware: **own address only** (DNS rebinding) and **same-site only** (CSRF); scripts served as scripts whatever
  the Windows file-type table says.
- `page.py` - **the one API** (`/assistant/...`, documented at `/docs`), used by the page, the launcher and the tests:
  a chat **replayed** as the page draws it, a live turn **translated** from the bus into the page's server-sent
  events, files as items, the console's stream, the web picture and icon proxies.

### Page (`web/`, 6,808)
No build step, ES modules. `app.js` - the shell, projects and chats, the reply view (`assistantView`: words, steps,
artifacts, one writer; a reply split into parts where a message joined it), replay of a saved chat through the same
calls, the event stream, the message waiting to join. `answer.js` - the answer's layout from Markdown placement lines.
`steps.js` - the work, its live status (the step by name, what the model is about to do from its thinking) and "How
this answer ran". `files.js` - the drawer and the file panel (editor, grid, PDF.js, a **sealed frame** for
model-written pages: sandboxed iframe without same-origin, a CSP with no network; the open file following changes;
Versions; the console's dock and the pills of programs out of sight). `diff.js` - a line diff (Myers) and its view.
`console.js` - a program with the user at the keyboard, and the list of consoles open. `charts.js` - the chart files
`zen.chart()` makes, drawn in the answer (Chart.js) and larger in the viewer. `viewer.js`, `ask.js`, `pins.js`,
`mention.js`, `pdf.js`, `level.js`, `tips.js` (the app's own hover card: a hint shows only when what it names is cut
short).

### Evals (`evals/`, 1,047)
`run.py` runs a suite (`decisions`, `analysis`, `rag`, `rag_answers`, `speed`, `all`) on the real model; `common.py`
holds what they share - the endpoint, 95% Wilson intervals, number matching for graders, the report stamped with the
prompt's version. Every grader is code (no model grades a model) and has tests of its own (`tests/test_evals.py`).

### Kaggle notebook (332) · Desktop launcher (1,168)
- The notebook: llama.cpp release builds, Qwen 4 on the two T4s (one slot of 168,448 tokens), EmbeddingGemma on the
  second GPU, a small router for both behind one Cloudflare quick tunnel, every request password-checked.
- The launcher: a C# WinForms app with WebView2 that starts the server and opens a window; its server runs in a
  Windows job object, so it ends with the window however the window ends; full screen in one move, as Chromium does
  it. `build.py` packages a portable folder; `make_fonts.py` makes the launcher's own fonts from the page's.

## 4. What an interviewer will dig into (the strong parts)

1. **Context engineering under a real cache**: sticky cuts, lean-after-turn, notes on messages not the system
   prompt, exact token counts - each with a measurement.
2. **Durable human-in-the-loop**: LangGraph interrupt/resume with a SQLite checkpointer; approvals carried out by code.
3. **Steering**: an actor inbox per chat, messages joining a running turn between steps.
4. **Hybrid RAG**: FTS5 BM25 + embeddings, RRF, similarity floor, text-first indexing, chat memory, pinned-file views.
5. **Tool design**: descriptions as the interface, errors as results, loop detection, paging, a sandbox by audit hook.
6. **Security**: SSRF-safe fetching, DNS-rebinding and CSRF middleware, a sealed frame for generated pages, a clean
   environment for scripts, prompt-injection notes on all external text.
7. **Self-hosting**: a 35B MoE on two free T4s, measured speed vs prompt length, one slot instead of two (measured).
8. **Evals**: graded by code, 95% Wilson intervals, synthetic data with the truth built in.
9. **Prompt versioning and latency metrics**: every turn's trace and every eval report carries the prompt's version
   (a hash of the system prompt, the step notes and the tool specs - `prompts.version`), so a result is tied to the
   exact prompt; each model step records time to first token, the server's prompt-reading time, and the prompt-cache
   reuse ("How this answer ran": e.g. "context 52k · cache 99% of the prompt").

## 5. Findings from the review, and what became of them

### Bugs - all fixed 2026-12-06, each with a test (206 pass)
1. ~~**A turn that fails unexpectedly never ends**~~ - `_stream` now ends the turn on any error: the chat stops
   "running", the error is said, the trace is saved, the checkpoint deleted (`test_a_fault_in_the_app_still_ends_...`).
2. ~~**Message ids can cross between chats**~~ - `append` takes the id inside the lock
   (`test_each_message_gets_its_own_id_while_chats_store_at_once`).
3. ~~**Desktop launcher not updated for v2**~~ - it sets `ZEN_DATA_DIR` = `data\v2` (the theme file in the same place),
   v1's model options gone from its comments and from `settings.env`'s template, the splash in the black theme;
   `Zen.cs` compiles with the build's own compiler. A full package build is for the ship phase.
4. ~~**Undeclared dependency**~~ - `httpx2` is in the project's dependencies (and the project's description no longer
   says "two agents").

### Duplication and clutter - done 2026-12-06
5. ~~**Two APIs for one page**~~ - the 38 `/api/...` routes are gone (`app.py` 610 → 193 lines); `tests/test_api.py`
   tests `/assistant/...`, the API the app uses, and checks it stays the only one.
6. ~~**v1 leftovers**~~ - `NoEmbedder`, `unsure_gap` and the local-server restart path gone from `embed.py`; the
   `traces.lane` column dropped (a migration for existing stores, tested); `openChat`'s `live` branch replaced by
   what v2 does (replay, keep the last reply open, follow). Kept on purpose: the reply's "sent back" fade - still
   reached by an empty reply or a tool call cut by the length limit.
7. ~~**Stale comments**~~ naming v1 parts: `index.py`, `embed.py`, `extract.py`, the notebook, `store/__init__`,
   `page.py`.

### Security gap - done 2026-12-06
8. ~~**CDN scripts without integrity hashes**~~ - the seven libraries are in `web/vendor/`, taken from their npm
   packages by `scripts/vendor_web.py` after checking each package against the registry's SHA-512; each file's SHA-256
   is in `VERSIONS.json` and checked by `tests/test_vendor.py`, which also fails if the page loads anything from a CDN.
   Found on the way: Windows served `.mjs` as `text/plain`, so PDF.js fell back to the browser's viewer - the app now
   registers script types itself.

### Performance (fine at one user; worth knowing)
9. The chat's messages are read from SQLite and decoded several times per model step; the file panel reads a whole
   table to show 50 rows. (Fixed: the prompt was counted twice per step - two extra round trips to the notebook; now
   once, `test_a_step_counts_its_prompt_once`.)

### Versions and the sandbox - done 2026-12-06
10. ~~**A script's native library could overwrite the user's own file**~~ - DuckDB's `COPY` and Polars' `write_csv`
    open files from native code, which the audit hook never sees: measured, both replaced a user's file with no
    refusal and no copy kept. The user's files and `agent.md` are now read-only on disk as well, so they fail - and
    the model is told why (`test_a_native_library_cannot_write_over_the_users_file`).
11. ~~**Version folders shared between files**~~ - a path's `/` and ` ` both became `_`, so `a/b.csv` and `a b.csv`
    shared one history and deleting one wiped the other's; now a folder per path (its name and a hash), old
    workspaces moved over when opened. The same bytes written again keep no version; a script's versions are capped.
12. ~~**Eval-only grounding regexes**~~ (currency words, old years, maths) - used by no live code and by one grader
    that needed "fewer than 3 wrong numbers" to pass faithful replies: removed, the grader checks the report's facts.

### Found by the eval run - done 2026-12-06 (EVALS.md lists them)
13. ~~**Stop couldn't end a stalled model call**~~ - Stop was checked only when a piece arrived, and a silent call
    waited 600 s a try, retried: a turn hung 16 minutes. Now a call silent for 120 s ends, and Stop closes its
    connection (`test_stop_ends_a_call_the_server_has_gone_silent_on`).
14. ~~**Three eval faults**~~ - repeats sharing one search index; a forecast question that read two ways; a forecast
    grader that took a year for a sales figure. Each fixed, each with a grader test.

### Found by doing every README claim through the page - done 2026-12-07
15. ~~**A message sent while the agent worked stopped the job**~~ - the README's headline feature. The server's
    steering was tested and the eval measured the model taking a steer in, but both inject the message directly; the
    page kept v1's rule that Enter while busy means Stop, so the steering path in `submit()` was never reached. Now
    words in the box are sent (they join the job) and an empty box's button stops; the button shows which.
16. ~~**A running program's code went out of view**~~ - the editor filled the panel, so as the console opened below
    it a short file scrolled away: the program ran with no code to be seen. A running file's code is now only as tall
    as it is.
17. ~~**An answer's key number was cut off**~~ - a stat tile clipped a long value ("$43,016 – $..."): values now
    wrap, like their labels.
How they were found: a headless browser driven over the DevTools protocol did each claim as a user would - typing,
clicking cards, choosing files - and each check read its verdict from the server's data. 11 of 11 pass; the rest of
that pass's failures were the checking script's own.

### Found by the second app test, a UI stress test and the 360 test's rehearsal - done 2026-12-08/09
18. ~~**The server outlived a frozen window**~~ - when Windows closed a hung window, the launcher's cleanup never ran,
    and every later start found the old server still answering (with the old code). Now a job object ends it with the
    launcher, and a start stops a leftover first (tested by force-killing the launcher).
19. ~~**Line numbers doubled in the console**~~ - a script saved with Windows line ends was written in text mode
    ("

"), so an error on line 6 was reported on line 11, and "Ask Zen to fix" sent the wrong line.
20. ~~**A 1 KB download offered as "0.0 MB"**~~ - one size helper for the card and the question.
21. ~~**A laptop's touchpad couldn't zoom the PDF or a picture**~~ - WebView2 dropped pinches (measured: 0 events);
    now they reach the page, and two fingers move a zoomed picture. **Full screen jittered** (three resizes each way) -
    now one.
22. ~~**Diagrams changed shape while drawn**~~ (a slim line, a bare square, the drawing) - now the chart's box from
    the first line until the drawing replaces it.
23. ~~**Number tiles ran uneven**~~ - numbers at different heights, 6 tiles as 4 + 2, a long note stretching its row.
    Now rows fill evenly, numbers sit on one line at the top, a note stops at 3 lines and shows whole on hover.
24. From the UI stress test (17 answer shapes at 7 window setups): whole pictures, galleries that fit, readable
    diagrams, light-theme contrast, forecasts coloured by what is good for that number.

### Found by a full read of the code - done 2026-12-22, each proved by a script first, then fixed with a test
25. ~~**A script that failed couldn't run again after its fix**~~ - loop detection remembered the call for the whole
    turn; now a changed file or the user's words clear it.
26. ~~**Stop left a running script going**~~ (up to 10 minutes), and a message sent meanwhile joined the stopped turn and
    was never answered. Now every tool ends at the Stop, and the message starts the next turn.
27. ~~**The link check changed code in an answer**~~ - `handlers[name](event)` became `handlersname`; code is left alone.
28. ~~**One damaged Word file kept a whole project out of the search**~~ - it is marked and skipped; the others go on.
29. ~~**One long turn shortened every later turn's results**~~ - the shortening ends with its turn.
30. ~~**Half an answer passed for a whole one**~~ when the model's program died behind the notebook's router.
31. ~~**An approved action that failed ended the reply**~~ - now the model hears why and goes on.
32. ~~**Charts**~~: a missing value made the file unreadable to the page, numpy integers were saved as text (a pie's
    slices all 0%), a loss was drawn like a gain, and titles alike in their first 40 letters - or not in Latin letters -
    shared one file.
33. ~~**Slides and Word files**~~: "3.5 million" lost its "3.", "-5%" its minus; tables, code, quotes and links came out
    as Markdown; a second numbered list counted on from the first; titles stood left of the middle.
34. ~~**Editing files made on Windows**~~: a passage of several lines was never found, and "Café" from Excel was saved
    damaged. Encodings and line ends are kept.
35. Also: messages up to 60,000 characters (8,000 before), a moved file keeps its pin, an Excel file's other sheets are
    named and searchable, a big table's true row count, a print without end is stopped (it held 1.4 GB in 5 s), a file
    open in Excel is said plainly, a deleted chat leaves no trace behind, a project is opened once.

### Verified
- The fixes of 2026-12-22 on the real page, with a stand-in for the model's server that speaks its HTTP (streams, tool
  calls, a death in the middle of an answer): ten scenes, played in a browser; the slides and the Word file opened in
  Office. Not on the real model: no prompt or tool description changed (`p-a94c9f5b89` still).
- The tools and the agent on the real model: the eval run of 2026-12-06 ([EVALS.md](EVALS.md)), every report tied to
  prompt version `p-fb159d38f9`. v1's search re-ranking figure (its script not here) is not quoted; v2 measures its
  own: hybrid vs keywords on the same index.

### Not yet verified
- The prompt now (`p-a94c9f5b89`) adds a few lines to the one the evals ran on (`p-fb159d38f9`); its re-run on the
  real model is next.
- No JavaScript unit tests: the page is checked in a real browser instead - a headless-browser stress test (17 answer
  shapes at 7 window setups, with a layout checker) and recorded real runs replayed in the app, both outside the repo.

## 6. Known limits (say them before they're asked)
- **One user, one machine.** One model slot, one agent; chats and projects are a single person's. Scaling to many
  users would need a model server per user or batching, and a real database - not the design goal.
- **The model lives on a free Kaggle notebook**: a session lasts hours, and each one has a new tunnel address (a new
  Zen code to paste). Speed is two T4s': 38 tokens/s on a short prompt, 24 at the 90k cap.
- **The sandbox is isolation, not a boundary** (see `sandbox.py`): an audit hook sees what Python does, not native
  code; the user's files are also read-only on disk.
- **Windows only** for the packaged app (WebView2 launcher); the server and page are plain Python and HTML.
- **Evals are small** (35 + 18 + 21 cases, with Wilson intervals to say so) and synthetic where the truth must be
  known; they measure the agent's decisions and analyses, not open-ended chat quality.
