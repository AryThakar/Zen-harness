# SPDX-License-Identifier: Apache-2.0
"""What every tool returns, the paging rule, and how errors become results.

Two rules every tool follows (05-limits-tools-thinking.md, R1 and R2):
- **Page, never cut.** A long output is kept whole and served in pages of PAGE_CHARS (~8,000 tokens): the result
  says where it stopped and how to go on (``start``). Nothing is thrown away.
- **One output budget** for every tool: a result is at most a page.

A result is JSON for the model (``status`` first, then the tool's fields). Pictures can't go in a tool message,
so a result carries them apart and the agent shows them in a user message right after the tool results.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime

PAGE_TOKENS = 8_000
CHARS_PER_TOKEN = 3.5
PAGE_CHARS = int(PAGE_TOKENS * CHARS_PER_TOKEN)  # 28,000


class ToolError(Exception):
    """A tool could not do what was asked. ``invalid``: the arguments were wrong (the model can fix them); else
    the data or a service did not allow it. The message says what to do next."""

    def __init__(self, message: str, invalid: bool = True, field: str | None = None, reason: str | None = None):
        super().__init__(message)
        self.message, self.invalid, self.field, self.reason = message, invalid, field, reason


@dataclass
class Picture:
    mime: str
    data: str  # base64
    label: str  # what it is, e.g. the file's path

    def part(self) -> dict:
        return {"type": "image_url", "image_url": {"url": f"data:{self.mime};base64,{self.data}"}}


MODEL_SIDE = 2_048  # pixels: a picture's long side as the model is shown it (the server reads one in ~560 tokens at most)


def model_picture(data: bytes, label: str, side: int = MODEL_SIDE) -> tuple[Picture, tuple[int, int]]:
    """A picture as the model is shown it - a PNG or JPEG that fits as it is, else a JPEG at most ``side`` pixels on its
    long side - and its own size. OSError or ValueError when the bytes aren't a picture."""
    import base64
    import io

    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        size = im.size
        if max(size) > side or im.format not in ("PNG", "JPEG"):
            im = im.convert("RGB")
            im.thumbnail((side, side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=90)
            data, mime = out.getvalue(), "image/jpeg"
        else:
            mime = "image/png" if im.format == "PNG" else "image/jpeg"
    return Picture(mime, base64.b64encode(data).decode("ascii"), label), size


@dataclass
class ToolResult:
    status: str  # ok | partial | failed | invalid | needs_approval | stopped (by the user)
    result: dict = field(default_factory=dict)  # the model's JSON (beside status)
    files: list[str] = field(default_factory=list)  # paths made or changed - checked when a reply places them
    pictures: list[Picture] = field(default_factory=list)
    approval: dict | None = None  # needs_approval: what to ask the user (the agent's human step asks)

    def for_model(self) -> str:
        return json.dumps({"status": self.status, **jsonable(self.result)}, ensure_ascii=False)

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "partial")


def ok(result: dict | None = None, *, files: list[str] | None = None, pictures: list[Picture] | None = None,
       partial: bool = False) -> ToolResult:
    """A success: the model's JSON, the files made or changed, the pictures to show the model."""
    return ToolResult("partial" if partial else "ok", result or {}, list(files or []), list(pictures or []))


def tool(fn):
    """A ToolError raised inside becomes a failed (or invalid) result instead of an exception."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs) -> ToolResult:
        try:
            return fn(*args, **kwargs)
        except ToolError as exc:
            return failed(exc.message, invalid=exc.invalid, **({"field": exc.field} if exc.field else {}),
                          **({"reason": exc.reason} if exc.reason else {}))
    return wrapper


def failed(message: str, invalid: bool = False, **extra) -> ToolResult:
    return ToolResult("invalid" if invalid else "failed", {"error": message, **extra})


def needs_approval(action: str, summary: str, **details) -> ToolResult:
    """The action waits for the user: the agent's human step shows the card; the action runs by code on a yes."""
    return ToolResult("needs_approval", {"waiting": f"Asked the user: {summary}"},
                      approval={"action": action, "summary": summary, **details})


def page(text: str, start: int = 0, size: int = PAGE_CHARS) -> tuple[str, dict]:
    """One page of a long text, cut at a line or word end, and where it is: {"chars": total, "shown": [a, b],
    "next": b or None}. ``start`` past the end gives the last page."""
    total = len(text)
    start = max(0, min(int(start or 0), max(0, total - 1)))
    end = min(total, start + size)
    if end < total:  # end at a line, else a word, in the page's last fifth
        low = start + size * 4 // 5
        cut = text.rfind("\n", low, end)
        if cut <= start:
            cut = text.rfind(" ", low, end)
        end = cut + 1 if cut > start else end
    where = {"chars": total, "shown": [start, end], "next": end if end < total else None}
    return text[start:end], where


def paging_note(where: dict, how: str = "call again with start={next}") -> str | None:
    """What the model is told when a result is one page of more ("showing 0-28,000 of 91,204 characters")."""
    if where["next"] is None and where["shown"][0] == 0:
        return None
    a, b = where["shown"]
    more = f"; {how.format(next=where['next'])} for the rest" if where["next"] is not None else " (the end)"
    return f"Showing characters {a:,}-{b:,} of {where['chars']:,}{more}."


def file_size(n: int) -> str:
    """A size as people read it: 512 bytes, 1.2 KB, 3.4 MB (2026-12-08: a 1 KB download was offered as "0.0 MB")."""
    if n < 1024:
        return f"{n} bytes"
    if n < 2 ** 20:
        return f"{n / 1024:.1f} KB"
    return f"{n / 2 ** 20:.1f} MB"


def jsonable(v):
    """A JSON-safe copy: no NaN or infinity, no numpy or pandas types, dates as ISO text."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if hasattr(v, "item") and callable(v.item) and type(v).__module__.startswith("numpy"):
        v = v.item()
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if v is None or isinstance(v, (str, int, bool)):
        return v
    return str(v)
