# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Speed eval: how fast the one slot writes and reads as the prompt grows - the measurement behind the window's cap
(agents/context.py WINDOW = 90,000).

For each prompt size: a prompt of that many tokens (counted exactly by the server: model.count_tokens), cold - so
the server reads all of it - then the same prompt with one more line, warm - the cache holds all but that line, as in
a chat's next turn. Each answer writes ~360 tokens. Recorded: the time to the first token, writing speed (tokens a
second), reading speed and the seconds a full re-read costs. Measured, not graded: the report is a table.
"""

from __future__ import annotations

import uuid

from harness.model import Level, ModelClient

from .common import Run, Timer, model_name

SIZES = (4_000, 16_000, 32_000, 64_000, 90_000)
FILLER = ("The quarterly report covers revenue by region, the cost of shipping, staff numbers and the results of the "
          "customer survey, with notes on what changed since the last quarter and why. ")
ASK = "Write the numbers from 1 to 120, separated by spaces, and nothing else."


def run(repeats: int = 1, level: str = "low", endpoint=None) -> tuple[list[Run], dict]:
    client = ModelClient(endpoint, slot=0)
    runs = []
    for size in SIZES:
        if size + 16_384 > client.slot_tokens:
            continue
        # its own first line, so a cold read is cold: with one shared start each size reused the last one's prefix
        # (measured 2026-12-05: the 90k "cold" prompt read 27,186 new tokens and took 61,562 from the cache)
        system = {"role": "system", "content": f"You are a careful assistant. Run {uuid.uuid4().hex[:12]}."}
        filler = _filler(client, system, size)
        for warm in (False, True):
            messages = [system, {"role": "user", "content": filler}, {"role": "assistant", "content": "Noted."},
                        {"role": "user", "content": ASK + (" Then stop." if warm else "")}]
            with Timer() as t:
                reply = client.complete(messages, None, Level.parse(level))
            u = reply.usage
            reading = (u.prompt_tokens / u.prompt_seconds) if u.prompt_seconds else 0.0
            note = (f"{size:,}-token prompt ({'warm: cache held' if warm else 'cold: read whole'}): wrote "
                    f"{u.output_tokens} tokens at {u.tokens_per_second:.1f}/s; read {u.prompt_tokens:,} new tokens in "
                    f"{u.prompt_seconds:.1f} s ({reading:,.0f}/s); {u.cached_tokens:,} from the cache; first token "
                    f"after {u.first_token_seconds:.1f} s")
            runs.append(Run(f"{size // 1000}k {'warm' if warm else 'cold'}", True, note, t.seconds,
                            {"prompt": size, "warm": warm, "write_tps": round(u.tokens_per_second, 1),
                             "read_tokens": u.prompt_tokens, "read_seconds": round(u.prompt_seconds, 2),
                             "cached": u.cached_tokens, "first_token": round(u.first_token_seconds, 2)}))
            print(note, flush=True)
    return runs, {"model": model_name(client), "thinking": level, "slot": client.slot_tokens, "table": table(runs)}


def table(runs: list[Run]) -> list[str]:
    """One row a prompt size: what a cold read costs (a chat's first turn, or after a cut) and what a warm turn feels
    like (the cache holds the prompt: the time to the first token, then the writing speed)."""
    lines = ["| prompt | cold: tokens read | cold: reading | cold: first token | warm: first token | warm: writing |",
             "|---|---|---|---|---|---|"]
    for cold, warm in zip(runs[::2], runs[1::2]):
        c, w = cold.details, warm.details
        speed = c["read_tokens"] / c["read_seconds"] if c["read_seconds"] else 0
        lines.append(f"| {c['prompt'] // 1000}k | {c['read_tokens']:,} | {c['read_seconds']:.1f} s ({speed:,.0f}/s) | "
                     f"{c['first_token']:.1f} s | {w['first_token']:.1f} s | {w['write_tps']:.1f} tokens/s |")
    return lines


def _filler(client: ModelClient, system: dict, size: int) -> str:
    """Text that makes the whole prompt about ``size`` tokens, counted by the server; numbered, so no two lines are
    the same (a repeated block could be cached as one)."""
    lines, n = [], 0
    probe = [system, {"role": "user", "content": ""}]
    while True:
        chunk = [f"{n + i}. {FILLER}" for i in range(200)]
        lines += chunk
        n += 200
        probe[1]["content"] = "\n".join(lines)
        if client.count_tokens(probe) >= size:
            break
    while len(lines) > 1 and client.count_tokens(probe) > size:
        lines = lines[: int(len(lines) * 0.97)]
        probe[1]["content"] = "\n".join(lines)
    return probe[1]["content"]
