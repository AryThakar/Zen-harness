# Security

## Reporting a vulnerability

Please report security problems privately, through GitHub's private vulnerability reporting for this
repository (**Security → Report a vulnerability**), rather than in a public issue. Include what you found, how
to reproduce it, and which commit or release you tested.

Only the latest commit on `main` and the latest release are supported.

## What Zen harness exposes

Zen harness is a personal assistant for one person on their own computer. When reviewing a change, these are
the properties it is meant to keep:

- **Loopback only.** The app listens on `127.0.0.1:8000` and has no login: anyone who can reach that port can
  use it, so it must never be bound to another address or put behind a public tunnel as it is.
- **Its own address only.** A request whose Host is not `127.0.0.1` or `localhost` is refused, so a web page that
  points a name of its own at your computer (DNS rebinding) can't read Zen as if it were that page's site; and any
  request that changes something, sent from another site's page (its Origin), is refused (`harness/api/app.py`).
- **The model is remote, on your own Kaggle notebook.** Your messages, and the parts of your files Zen reads to
  answer, go to the notebook's llama-server over its Cloudflare tunnel (HTTPS) with its password (`--api-key`) - and
  your files' text and pictures to be made into search vectors, and each search (the vectors themselves are kept on
  your PC). The notebook makes a new random password each session unless you set the Kaggle secret
  `LLAMA_API_KEY`. Treat the Zen code - the address and password in one line - like a key: whoever has it can use
  your model. Zen tries a code before saving it, keeps it in `model.env` (git-ignored), and never sends the password
  back to the page.
- **The Windows app's window** is Zen's own (WebView2) with a profile of its own (`data\webview`): no Microsoft
  account signs in there and nothing syncs into it. It shows only Zen's page - links elsewhere open in your default
  browser. Without WebView2 it is Edge's app window instead, also a profile of its own (`data\window`).
- **Asking first.** Downloads, deleting files and changing files you added wait for your click in the chat, and on
  a yes the action is carried out by code (`harness/agents/permissions.py`); the model cannot approve its own request.
- **The code sandbox is not a security boundary.** Scripts the assistant writes run in a separate Python process,
  with a clean environment (none of your keys), the project folder as its working directory, time limits and an
  audit hook that refuses network access, other programs and files outside the project
  (`harness/tools/sandbox.py`). Your own files are read-only to scripts - refused by the hook, and read-only on disk
  for native libraries the hook can't see. This keeps an honest model's mistakes contained; it does not stop
  deliberately hostile code.
- **Text the model reads is data.** A web page or a file that tells the assistant what to do is not obeyed - the
  prompt says so, and an eval measures it (`docs/EVALS.md`: a document ordering every file deleted).
- **Pages Zen writes** run in the chat's sandboxed frame under a Content Security Policy that loads nothing from
  anywhere (`web/js/files.js`), and are tried headless before they are called ready.
- **Your data stays on disk, unencrypted.** Projects, files, chats and their search index live in `data/v2/` (the
  Windows app: `data\v2\` next to `Zen-harness.exe`). Back it up or delete it like any folder of documents. Each
  change to a file keeps the copy before it (`.zen/versions/`, the last 10).
- **Secrets.** Keys live in `.env` (git-ignored) or the Windows app's `settings.env`; the scripts the sandbox runs
  never see them, and no tool result the model reads includes them.

The model weights, llama.cpp and the notebook's downloads come from their publishers (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)); only use sources you trust.
