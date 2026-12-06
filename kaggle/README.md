# The model on Kaggle

Zen v2 thinks with **Qwen 4 35B-A3B** and searches by meaning with **EmbeddingGemma 2**. With no big GPU of your own,
Kaggle runs both free on two T4s: [`zen-qwen4-server.ipynb`](zen-qwen4-server.ipynb) starts a llama-server for each
there and opens one password-protected address that Zen on your PC talks to - your PC then runs no model at all.

What it runs:
- **Qwen 4** (Unsloth's UD-Q4_K_S: 22.7 GB on the GPUs, and its engram - a 20-billion-value n-gram table, 11.5 GB -
  kept in RAM) in **one slot of 168,448 tokens**: Zen is one agent, and the slot is all its room (the window's cap is
  90,000 tokens; the rest is room for the reply). 8-bit KV cache, flash attention, llama.cpp b12969 or newer.
  Measured ([speed](../docs/EVALS.md)): the first token 0.7-1.7 s on a chat's next turn, writing 38 tokens/s at a 4k
  prompt and 24 at 90k. Multi-token prediction is off: slower on the T4s, and with it the search model doesn't fit.
- **EmbeddingGemma 2** with its picture projector, for search by meaning across files, chats and pictures.
- A small router (`/embed/...` to the search model, the rest to Qwen) behind a Cloudflare quick tunnel.

## Start it

1. On [kaggle.com](https://www.kaggle.com/), *Create → New Notebook*, then *File → Import notebook* and pick
   `zen-qwen4-server.ipynb`.
2. In the right-hand panel: *Accelerator* `GPU T4 x2`, *Internet* `On` (Kaggle asks for a phone-verified account),
   *Persistence* `No persistence`.
3. *Run All*. After several minutes (the downloads) the last cell prints a **Zen code**: the address and password in
   one line.
4. In Zen, click the model's name at the top of a chat (or *Model settings*) and paste it. Zen tries it first, then
   saves it; a chat carries on, no restart.

Keep the notebook's tab open while you use Zen. A session lasts up to 12 hours, and Kaggle gives about 30 GPU hours a
week. Each session gets a new address, so a new Zen code; with the Kaggle secret `LLAMA_API_KEY` set
(*Add-ons → Secrets*), the password stays the same.

**Search.** Zen finds the search model by itself. Your files' search vectors are kept on your PC; the model only makes
them, and turns each search into one. While the notebook is off, Zen searches by keywords, and passages stored
meanwhile get their vectors once it is back.

## Privacy

Your messages, and the parts of your files Zen reads to answer, go to your own notebook over HTTPS - and for search,
your files' text and pictures, and what you search for. Nothing is kept there after the session ends. Treat the Zen
code (or the address and password) like a key: whoever has it can use your models.
