# SPDX-License-Identifier: Apache-2.0
"""generate_image: an image from a description, saved in the workspace (v1's tool, kept as it was measured).

Ported from the Zen Rust image tool (native_tools/image_generation.rs). The image comes from
Pollinations' API (gen.pollinations.ai, the Z-Image Turbo model, 0.004 Pollen an image) and needs
the user's key: POLLINATIONS_KEY (or POLLINATIONS_TOKEN), an sk_ key from enter.pollinations.ai.
Pollen is the service's credit; new accounts earn free Pollen from one-time quests. Their old
keyless endpoint (image.pollinations.ai) now asks anonymous callers for a crypto micropayment
(HTTP 402, x402) - it is not used. Whatever comes back is checked to be a real PNG / JPEG / WebP
image before it is saved: an error page is never stored or shown as a picture. The model gets the
image's path and size, and the picture itself (Qwen 4 sees pictures) - so it can check the request was met
before saying so: an image model often misspells or leaves out requested text and gets counts wrong. v1 asked a
separate vision call for that; here the picture is in the turn, at no extra call.
"""

from __future__ import annotations

import io
import os
import re
from contextlib import nullcontext
from typing import Literal
from urllib.parse import quote

import httpx
from PIL import Image, UnidentifiedImageError

from . import net
from .core import ToolError, ToolResult, model_picture, ok, tool
from .filetypes import IMAGE_FORMATS as FORMATS
from .workspace import Workspace

ENDPOINT = "https://gen.pollinations.ai/image"
# Z-Image Turbo: 8-11 s an image, measured (FLUX.1-schnell, half the price, took 43, 50 and 9 s).
# POLLINATIONS_MODEL picks another one.
MODEL = "zimage"
KEYS_PAGE = "https://enter.pollinations.ai/keys"


def pictures_key() -> str:
    """The user's Pollinations key: the one saved from Model settings in the settings file first - read at each call,
    so a key pasted there works at once, no restart, over one the app got when it started - else the environment's
    (a .env). (2026-12-08: the Windows app had no way to give one but editing settings.env by hand.)"""
    from harness.config import settings
    from harness.model.endpoint import read_value
    return (read_value(settings.model_settings, "POLLINATIONS_KEY")
            or os.environ.get("POLLINATIONS_KEY") or os.environ.get("POLLINATIONS_TOKEN") or "")
SIZES = {"square": (1024, 1024), "wide": (1344, 768), "tall": (768, 1344)}
MAX_PROMPT = 4000
NAME_CHARS = 40  # of the file name made from the prompt
MAX_BYTES = 25 * 1024 * 1024
SHOWN_SIDE = 1_536  # the picture's long side as the model sees it
CHECK = ("The picture is shown to you below: compare it with what the user asked for. If a requested detail (text, "
         "how many things, a colour) is missing or wrong, say so plainly - or generate it once more with a clearer "
         "prompt. Place it in your reply to show it: ![caption](path).")


@tool
def generate_image(ws: Workspace, prompt: str, size: Literal["square", "wide", "tall"] = "square", *,
                   http: httpx.Client | None = None) -> ToolResult:
    """Generate one image from a detailed visual description."""
    prompt = " ".join(str(prompt).split())
    if not prompt:
        raise ToolError("prompt is empty; describe the image.", field="prompt")
    if len(prompt) > MAX_PROMPT:
        raise ToolError(f"prompt is longer than {MAX_PROMPT} characters.", field="prompt")
    width, height = SIZES[size]
    endpoint = os.environ.get("POLLINATIONS_ENDPOINT", ENDPOINT).rstrip("/")
    key = pictures_key()
    if not key:
        raise ToolError("Image generation is not set up: it needs a Pollinations key (free to get at "
                        f"{KEYS_PAGE}). Tell the user: they paste it under Pictures in Model settings (the sliders "
                        "button at the top), and it works at once.", invalid=False)
    url = f"{endpoint}/{quote(prompt, safe='')}"
    model = os.environ.get("POLLINATIONS_MODEL", MODEL)
    params = {"model": model, "width": width, "height": height, "seed": -1}  # -1: a new image every time
    try:
        with (net.client(timeout=90.0) if http is None else nullcontext(http)) as client:
            r = net.get(client, url, params=params, attempts=3, headers={"Authorization": f"Bearer {key}"})
    except net.NetError as exc:
        why = {401: f"the Pollinations key was refused - check POLLINATIONS_KEY ({KEYS_PAGE})",
               402: "the Pollinations account has no Pollen left - claim free Pollen or top up at "
                    "enter.pollinations.ai",
               403: "the Pollinations key is not allowed to use this model"}.get(exc.status, exc.message)
        raise ToolError(f"The image service failed: {why}." + (" Try again in a minute." if exc.retryable else "")
                        + (" Tell the user." if exc.status in (401, 402, 403) else ""), invalid=False) from exc
    data = r.content
    if len(data) > MAX_BYTES:
        raise ToolError("The image service sent a file larger than 25 MB.", invalid=False)
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt, (w, h) = img.format, img.size
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ToolError("The image service sent something that is not a valid image.", invalid=False) from exc
    if fmt not in FORMATS:
        raise ToolError(f"The image service sent an unsupported format ({fmt}).", invalid=False)
    path = ws.put(file_name(prompt, FORMATS[fmt][0]), data, by="assistant", strict=False, unique=True)
    ws.set_meta(path, prompt=prompt, provider=f"pollinations/{model}")
    shown, _ = model_picture(data, path, side=SHOWN_SIDE)  # smaller for the model; the file keeps every pixel
    return ok({"path": path, "width": w, "height": h, "check": CHECK}, files=[path], pictures=[shown])


def file_name(prompt: str, ext: str) -> str:
    """A short file name from the prompt's first words, with its extension: 'a-teal-square.png'. Measured:
    named after the prompt itself, with no extension, a script couldn't open the picture by its name."""
    words = re.findall(r"[a-z0-9]+", prompt.lower())
    stem = ""
    for word in words:
        if len(stem) + len(word) + 1 > NAME_CHARS:
            break
        stem = f"{stem}-{word}" if stem else word
    return f"{stem or 'image'}.{ext}"

