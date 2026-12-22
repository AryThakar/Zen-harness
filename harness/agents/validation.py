# SPDX-License-Identifier: Apache-2.0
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
The same rules as an eval grader went too (2026-12-06): it needed a tolerance of "fewer than 3 unbacked numbers" to
pass faithful replies, so the evals check the facts a reply must carry instead.
"""

from __future__ import annotations

import re

# ![caption](path) or [name](path) - with where it goes as its title (![caption](https://... "side")), and an address
# with brackets in it ("..._Tesla_(1856-1943)_....jpg") read whole
_DEST = r'\(\s*<?((?:[^()\s<>]|\([^()\s]*\))+)>?(?:\s+"[^"]*")?\s*\)'
PLACED = re.compile(r"(!?)\[[^\]]*\]" + _DEST)
LINK = re.compile(r"(!?)\[([^\]]*)\]" + _DEST)
APP_PLACES = {"weather"}  # placed by name and drawn by the app from a tool's result (web/js/answer.js): not a file
PICTURE_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|bmp|svg)$", re.I)
URL = re.compile(r"https?://[^\s\"'<>()\\]+")
EMPTY = "Your reply was empty: answer the user."
# code in a reply - a fenced block (one still open too) or `a few words` - is shown as it is: nothing in it is a link
CODE = re.compile(r"(^ {0,3}(?P<fence>`{3,}|~{3,})[^\n]*(?:\n.*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)|\Z)"
                  r"|(?<!`)(?P<tick>`+)(?!`)[^\n]*?(?<!`)(?P=tick)(?!`))", re.M | re.S)


def outside_code(text: str, change) -> str:
    """``change`` applied to the reply's words, its code left exactly as written (2026-12-22: ``handlers[name](event)``
    in an answer's code was taken for a link and became ``handlersname``)."""
    out, at = [], 0
    for m in CODE.finditer(text):
        out += [change(text[at:m.start()]), m.group(0)]
        at = m.end()
    return "".join([*out, change(text[at:])])


def words(text: str) -> str:
    """The reply without its code."""
    return CODE.sub(" ", text)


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

    fixed = outside_code(text, lambda part: LINK.sub(fix, part))
    placed = placed_paths(fixed)
    for path, why in (broken or {}).items():
        if path in placed:
            said = why.split(". ")[0].rstrip(".")
            fixed = fixed.rstrip() + f"\n\n> **Note:** {said} - it may not work yet."
            did.append(f"noted that {path} failed its test")
    if fixed != text:
        fixed = outside_code(fixed, lambda part: re.sub(r"\n{3,}", "\n\n", part)).strip()
    return fixed, did


def shown_from_web(text: str) -> list[str]:
    """Web addresses the reply shows as pictures or videos (![...](https://...)): display only, from the web."""
    return list(dict.fromkeys(p for bang, p in PLACED.findall(words(text)) if bang and re.match(r"^https?://", p)))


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
    return list(dict.fromkeys(p for _, p in PLACED.findall(words(text))
                              if not re.match(r"^(https?:|mailto:|#|data:)", p) and p not in APP_PLACES))
