# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Output validation: checks a reply passes before it is final - each by code, each with one retry and a note that
says what to fix. (Guardrails as named techniques: zen-v2/03-blueprint.md, section 10.)

    placed files      every ![..](path) and [..](path) in the reply names a file that exists (one writer)
    diagrams          a ```mermaid block starts with a diagram type Mermaid knows
    grounding         numbers in the reply come from a tool result or the user (allowing for rounding, percentages
                      and k/M/bn) - checked when the turn used tools, from MIN_UNGROUNDED numbers up
    currency          no currency sign the data never had (measured: "$" added to a cafe's sales in v1, and once in
                      v2's placement test)
    web media         a picture or video shown by its web address (display only, not saved) is one a search or a
                      page read returned - a made-up address looks right and shows nothing
    still broken      a file this turn wrote whose latest check says broken (a page that failed in the browser, code
                      that doesn't parse) isn't placed as if it worked (v1: "Here's your game!" for a game whose script
                      failed on line 478)
    empty             a reply with nothing in it

The worker's finish gets the same grounding and file checks (worker.py).
"""

from __future__ import annotations

import re

PLACED = re.compile(r"(!?)\[[^\]]*\]\(\s*<?([^)\s>]+)>?\s*\)")
MERMAID = re.compile(r"```mermaid\s*\n(.*?)```", re.S)
MERMAID_TYPES = ("flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram", "stateDiagram-v2",
                 "erDiagram", "gantt", "pie", "mindmap", "timeline", "journey", "gitGraph", "quadrantChart",
                 "xychart-beta", "sankey-beta", "block-beta", "requirementDiagram", "C4Context")
NUMBER = re.compile(r"(?<![\w.])([-+]?\d[\d,]*(?:\.\d+)?)(\s?%|\s?(?i:k|m|bn|b|thousand|million|billion)\b)?")
SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
CONVENTIONS = (0.001, 0.01, 0.05, 0.1, 0.5, 0.9, 0.95, 0.99, 80.0, 90.0, 95.0, 99.0)  # numbers of method, not data
JSON_BREAKS = re.compile(r"\\[nrt]")
MONEY = re.compile(r"[$€£¥₹]")
# The same currency in words: a page that says "Rs. 99" backs a reply's "₹99" (measured 2026-12-05: a Domino's menu
# answer was sent back for ₹, and its rewrite hid the answer's pictures from the user)
MONEY_WORDS = {"₹": r"\bRs\.?|\bINR\b|rupee", "$": r"\bUSD\b|US\$|dollar", "€": r"\bEUR\b|euro",
               "£": r"\bGBP\b|pound|sterling", "¥": r"\bJPY\b|\bCNY\b|\bRMB\b|\byen\b|yuan"}
# Maths as the page draws it (web/js/util.js: pandoc's rule): $$...$$, \[...\], \(...\), and $...$ with no space after
# the opening $, none before the closing one and no digit after it - so "$5 and $10" stays money (measured 2026-12-05:
# a correct answer in maths was sent back for "$" and rewritten in plain text)
MATH = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|(?<![\\$])\$(?=\S)[^$\n]+?(?<=\S)\$(?!\d)", re.S)
CODE = re.compile(r"```.*?```|`[^`\n]+`", re.S)
PICTURE_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|bmp|svg)$", re.I)
URL = re.compile(r"https?://[^\s\"'<>()\\]+")
MIN_UNGROUNDED = 3


def check_reply(text: str, *, exists, evidence: list[str], used_tools: bool,
                broken: dict[str, str] | None = None) -> list[str]:
    """What is wrong with a reply, in words for the model; [] when nothing is."""
    if not text.strip():
        return ["Your reply was empty: answer the user."]
    problems = []
    unknown = unfound_media(text, evidence)
    if unknown:
        problems.append(f"Your reply shows {unknown[0]}, an address no search or page you read returned: show only "
                        "pictures and videos your tools found (a made-up address looks right and shows nothing).")
    for path, why in (broken or {}).items():
        if path in placed_paths(text):
            problems.append(f"You place {path}, but its last check says: {why} Fix it first, or say plainly that it "
                            "doesn't work yet.")
    missing = [p for p in placed_paths(text) if not exists(p)]
    if missing:
        problems.append(f"Your reply places {', '.join(missing)}, which isn't in the workspace: place only files that "
                        "exist (check the paths your tools returned), or say it wasn't made.")
    bad = bad_diagrams(text)
    if bad:
        problems.append(f"A ```mermaid block starts with '{bad[0]}', which isn't a Mermaid diagram type: start it with "
                        "one (flowchart TD, sequenceDiagram, classDiagram, stateDiagram-v2, erDiagram, gantt, pie, "
                        "mindmap, timeline).")
    if used_tools:
        problems += grounding(text, evidence)
    return problems


def shown_from_web(text: str) -> list[str]:
    """Web addresses the reply shows as pictures or videos (![...](https://...)): display only, from the web."""
    return list(dict.fromkeys(p for bang, p in PLACED.findall(text) if bang and re.match(r"^https?://", p)))


def unfound_media(text: str, evidence: list[str]) -> list[str]:
    """Web pictures and videos the reply shows that no tool returned. A picture file's address counts as found with
    other query parameters - a CDN's size and quality settings (measured 2026-12-05: an image at ?w=825 instead of the
    page's ?w=480 was sent back, and the rewrite hid the whole answer); any other address must match whole (a video's
    id is in its query)."""
    seen = " ".join(evidence)
    files = {_without_query(u) for u in URL.findall(seen) if PICTURE_FILE.search(_without_query(u))}
    return [u for u in shown_from_web(text)
            if u not in seen and not (PICTURE_FILE.search(_without_query(u)) and _without_query(u) in files)]


def _without_query(url: str) -> str:
    return url.split("#", 1)[0].split("?", 1)[0]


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
    return list(dict.fromkeys(p for _, p in PLACED.findall(text) if not re.match(r"^(https?:|mailto:|#|data:)", p)))


def bad_diagrams(text: str) -> list[str]:
    out = []
    for block in MERMAID.findall(text):
        first = next((ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("%%")), "")
        word = first.split()[0] if first else "(nothing)"
        if word not in MERMAID_TYPES:
            out.append(word)
    return out


def grounding(text: str, evidence: list[str]) -> list[str]:
    """Numbers and currency signs in the reply's prose - maths and code aside: a derivation's 12 in 12·ln 2, or a
    command's port, is working, not data."""
    problems = []
    missing = ungrounded_numbers(without_math(text), evidence)
    if len(missing) >= MIN_UNGROUNDED:
        problems.append(f"These numbers aren't in any tool result or the user's words: {', '.join(missing[:8])}. Use "
                        "numbers exactly as your tools returned them, or compute them with a tool; say plainly what "
                        "is an estimate.")
    seen = " ".join(evidence)
    signs = [s for s in dict.fromkeys(MONEY.findall(without_math(text)))
             if s not in seen and not re.search(MONEY_WORDS[s], seen, re.I)]
    if signs:
        problems.append(f"Your reply puts {signs[0]} on numbers, but nothing the tools returned or the user wrote uses "
                        f"{signs[0]}: write the numbers as the data has them.")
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
