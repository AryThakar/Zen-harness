# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Output validation, reshaped 2026-12-06: the app puts right what it can check exactly, in the reply itself, with no
second model call - and it never judges the words.

Live, on every reply (agents/main.py _validate - no rewrite, no "sent back"):
    web media         a picture or video shown by its web address that no search or page read returned is taken out
                      (a made-up address shows nothing, or the wrong picture - 2026-12-06: an invented Getty Images link)
    placed files      a link to a file that isn't in the workspace becomes its plain name; a picture of one is taken
                      out (the app's own places aside: ![..](weather))
    still broken      a file this turn wrote whose last test failed (a page that threw in the browser, code that
                      doesn't parse) gets a note under the reply that says so (v1: "Here's your game!" for a game whose
                      script failed on line 478)
    empty             an empty reply is the one case written again - once
Why no rewrite: in the user's real chats (48 replies) the old checks sent 5 back for a whole rewrite of 20-60 s, and 4
of the 5 were false alarms - rules on free-written words (numbers, currency signs) grow an exception for every case.

For the evals only, measured offline and never live (evals/decisions.py): grounding - numbers a reply states that no
tool result or the user's words hold, and currency signs the data never had.
"""

from __future__ import annotations

import re

# ![caption](path) or [name](path) - with where it goes as its title (![caption](https://... "side")), and an address
# with brackets in it ("..._Tesla_(1856-1943)_....jpg") read whole
_DEST = r'\(\s*<?((?:[^()\s<>]|\([^()\s]*\))+)>?(?:\s+"[^"]*")?\s*\)'
PLACED = re.compile(r"(!?)\[[^\]]*\]" + _DEST)
LINK = re.compile(r"(!?)\[([^\]]*)\]" + _DEST)
APP_PLACES = {"weather"}  # placed by name and drawn by the app from a tool's result (web/js/answer.js): not a file
NUMBER = re.compile(r"(?<![\w.])([-+]?\d[\d,]*(?:\.\d+)?)(\s?%|\s?(?i:k|m|bn|b|thousand|million|billion)\b)?")
SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
CONVENTIONS = (0.001, 0.01, 0.05, 0.1, 0.5, 0.9, 0.95, 0.99, 80.0, 90.0, 95.0, 99.0)  # numbers of method, not data
JSON_BREAKS = re.compile(r"\\[nrt]")
MONEY = re.compile(r"[$€£¥₹]")
# The same currency in words: a page that says "Rs. 99" backs a reply's "₹99" (measured 2026-12-05)
MONEY_WORDS = {"₹": r"\bRs\.?|\bINR\b|rupee", "$": r"\bUSD\b|US\$|dollar", "€": r"\bEUR\b|euro",
               "£": r"\bGBP\b|pound|sterling", "¥": r"\bJPY\b|\bCNY\b|\bRMB\b|\byen\b|yuan"}
# Maths as the page draws it (web/js/util.js: pandoc's rule): $$...$$, \[...\], \(...\), and $...$ with no space after
# the opening $, none before the closing one and no digit after it - so "$5 and $10" stays money
MATH = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|(?<![\\$])\$(?=\S)[^$\n]+?(?<=\S)\$(?!\d)", re.S)
CODE = re.compile(r"```(?!stats\b).*?```|`[^`\n]+`", re.S)  # a ```stats block holds the answer's numbers: measured
PICTURE_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|bmp|svg)$", re.I)
URL = re.compile(r"https?://[^\s\"'<>()\\]+")
MIN_UNGROUNDED = 3
EMPTY = "Your reply was empty: answer the user."


def repair(text: str, *, exists, evidence: list[str], broken: dict[str, str] | None = None) -> tuple[str, list[str]]:
    """(the reply with what the app can put right itself, what it did - for the trace). Nothing is asked of the model."""
    did = []
    unknown = set(unfound_media(text, evidence))

    def fix(m: re.Match) -> str:
        bang, label, path = m.group(1), m.group(2), m.group(3)
        if bang and path in unknown:
            did.append(f"took out a picture no search or page returned: {path}")
            return ""
        if not re.match(r"^(https?:|mailto:|#|data:)", path) and path not in APP_PLACES and not exists(path):
            did.append(f"{path} isn't in the workspace: its {'picture' if bang else 'link'} was taken out")
            return "" if bang else label
        return m.group(0)

    fixed = LINK.sub(fix, text)
    placed = placed_paths(fixed)
    for path, why in (broken or {}).items():
        if path in placed:
            said = why.split(". ")[0].rstrip(".")
            fixed = fixed.rstrip() + f"\n\n> **Note:** {said} - it may not work yet."
            did.append(f"noted that {path} failed its test")
    if fixed != text:
        fixed = re.sub(r"\n{3,}", "\n\n", fixed).strip()
    return fixed, did


def shown_from_web(text: str) -> list[str]:
    """Web addresses the reply shows as pictures or videos (![...](https://...)): display only, from the web."""
    return list(dict.fromkeys(p for bang, p in PLACED.findall(text) if bang and re.match(r"^https?://", p)))


def unfound_media(text: str, evidence: list[str]) -> list[str]:
    """Web pictures and videos the reply shows that no tool returned. A picture file's address counts as found with
    other query parameters - a CDN's size and quality settings (measured 2026-12-05: an image at ?w=825 instead of the
    page's ?w=480); any other address must match whole (a video's id is in its query)."""
    seen = " ".join(evidence)
    files = {_without_query(u) for u in URL.findall(seen) if PICTURE_FILE.search(_without_query(u))}
    return [u for u in shown_from_web(text)
            if u not in seen and not (PICTURE_FILE.search(_without_query(u)) and _without_query(u) in files)]


def _without_query(url: str) -> str:
    return url.split("#", 1)[0].split("?", 1)[0]


YEAR = re.compile(r"(?<![\d.,])1[0-8]\d{2}(s?)(?![\d%]|[.,]\d)")  # "in 1895." is a year; 1895.5 and 1,895 aren't
YEAR_CUE = re.compile(r"(?:\b(?:in|since|from|until|till|around|circa|c\.|ca\.|born|died|founded|built|between|early|late|"
                      r"mid|year)|[(–—-]|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:\s+\d{1,2},?)?)\s*$",
                      re.I)


def without_years(text: str) -> str:
    """The reply with years before 1900 taken out where it says them as years - "in 1884", "(1856–1943)", "10 July
    1856", "the 1880s": dates, not data (measured 2026-12-06: "Who was Nikola Tesla?" flagged for 1884 and 1895; years
    from 1900 always passed). A bare 1500 stays a number to check."""
    return YEAR.sub(lambda m: " " if m.group(1) or YEAR_CUE.search(text[max(0, m.start() - 24):m.start()]) else m.group(0),
                    text)


def without_math(text: str) -> str:
    """The reply with its maths and code taken out: a $ there is a symbol, not money."""
    return MATH.sub(" ", CODE.sub(" ", text))


def still_broken(turn: list[dict]) -> dict[str, str]:
    """path -> why, for each file this turn wrote whose latest write or edit was checked broken."""
    import json
    latest: dict[str, str | None] = {}
    for m in turn:
        if m.get("role") != "tool":
            continue
        try:
            result = json.loads(m.get("content") or "{}")
        except ValueError:
            continue
        if isinstance(result, dict) and result.get("path") and "done" in result:
            check = str(result.get("check") or "")
            latest[result["path"]] = check.removeprefix("broken: ") if check.startswith("broken") else None
    return {p: why for p, why in latest.items() if why}


def placed_paths(text: str) -> list[str]:
    """Workspace paths the reply places or links (web addresses aside)."""
    return list(dict.fromkeys(p for _, p in PLACED.findall(text)
                              if not re.match(r"^(https?:|mailto:|#|data:)", p) and p not in APP_PLACES))


def grounding(text: str, evidence: list[str]) -> list[str]:
    """For the evals: numbers and currency signs in the reply's prose that the evidence doesn't hold - maths and code
    aside (a derivation's 12 in 12·ln 2, or a command's port, is working, not data), and old years said as years."""
    problems = []
    missing = ungrounded_numbers(without_years(without_math(text)), evidence)
    if len(missing) >= MIN_UNGROUNDED:
        problems.append(f"These numbers aren't in any tool result or the user's words: {', '.join(missing[:8])}.")
    seen = " ".join(evidence)
    signs = [s for s in dict.fromkeys(MONEY.findall(without_math(text)))
             if s not in seen and not re.search(MONEY_WORDS[s], seen, re.I)]
    if signs:
        problems.append(f"The reply puts {signs[0]} on numbers, but nothing the tools returned or the user wrote uses "
                        f"{signs[0]}.")
    return problems


def numbers_in(text: str) -> list[tuple[str, float, float, bool]]:
    """(as written, value, rounding tolerance, is a percentage): '1,200.50' -> 1200.5 (+-0.005); '41.2k' -> 41,200
    (+-50); '30%' -> 30 (+-0.5)."""
    out = []
    for digits, suffix in NUMBER.findall(text):
        suffix = (suffix or "").strip()
        try:
            base = float(digits.replace(",", ""))
        except ValueError:
            continue
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        scale = SCALE.get(suffix.lower(), 1.0)
        out.append((digits + suffix, base * scale, 0.5 * 10 ** -decimals * scale + 1e-9, suffix == "%"))
    return out


def ungrounded_numbers(answer: str, evidence: list[str]) -> list[str]:
    """Numbers in the answer that no evidence holds - allowing for the rounding the answer shows, shares written as
    percentages (0.3003 -> 30%), and sizes rather than signs ("fell 2,220" for -2220). Small whole numbers (up to 10),
    years and the conventions of method (0.05, 95%) pass."""
    pool_tol = [(abs(v), t) for text in evidence for _, v, t, _ in numbers_in(JSON_BREAKS.sub(" ", text))]
    missing = []
    for raw, value, tol, percent in numbers_in(answer):
        value = abs(value)
        if value == int(value) and (value <= 10 or 1900 <= value <= 2100) or any(abs(value - c) < 1e-9 for c in CONVENTIONS):
            continue
        if any(abs(v - value) <= max(tol, t) or (percent and abs(v * 100 - value) <= tol) for v, t in pool_tol):
            continue
        missing.append(raw)
    return list(dict.fromkeys(missing))
