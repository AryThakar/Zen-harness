# SPDX-License-Identifier: Apache-2.0
"""Text files as they really come: UTF-8, but also Excel's "CSV" (Windows' own code page), PowerShell's ">" (UTF-16)
and Windows line ends. One reader for every place that shows, searches or changes a text, and one writer that puts a
change back the way the file was.

(2026-12-22: every place decoded UTF-8 and replaced what didn't fit, so "Café" from Excel was read as "Caf\ufffd" - and an
edit of another line saved it that way; a passage of several lines was never found in a file with Windows line ends.)
"""

from __future__ import annotations

import codecs
import re

BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
_BOM = {"utf-16-le": codecs.BOM_UTF16_LE, "utf-16-be": codecs.BOM_UTF16_BE}
_OTHER = re.compile(r"[^\x00-\x7f\ufffd]")


def decode(data: bytes) -> tuple[str, str]:
    """(the text, its encoding). UTF-8 unless the bytes say otherwise: a byte-order mark, or bytes that aren't UTF-8 -
    then Windows' Western code page, as Excel saves a CSV - except in a text that is plainly UTF-8 with a few damaged
    bytes, which stay marked as such (\ufffd)."""
    for bom, encoding in BOMS:
        if data.startswith(bom):
            return data[0 if encoding == "utf-8-sig" else len(bom):].decode(encoding, errors="replace"), encoding
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        damaged = data.decode("utf-8", errors="replace")
    if damaged.count("\ufffd") <= len(_OTHER.findall(damaged)):
        return damaged, "utf-8"
    try:
        return data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        return damaged, "utf-8"


def text_of(data: bytes) -> str:
    return decode(data)[0]


def encode(text: str, encoding: str = "utf-8") -> bytes:
    """The text in that encoding, its mark in front; UTF-8 when it holds a character the encoding hasn't."""
    try:
        return _BOM.get(encoding, b"") + text.encode(encoding)
    except UnicodeEncodeError:
        return text.encode("utf-8")


def windows_lines(text: str) -> bool:
    """Whether the text's lines end as Windows ends them (most of them, when they are mixed)."""
    return text.count("\r\n") * 2 > text.count("\n")


def with_lines_of(text: str, new: str) -> str:
    """``new`` with the line ends ``text`` has."""
    new = new.replace("\r\n", "\n")
    return new.replace("\n", "\r\n") if windows_lines(text) else new


def as_it_was(before: bytes, new: str) -> bytes:
    """A file's whole new text, in the encoding and with the line ends the file had."""
    text, encoding = decode(before)
    return encode(with_lines_of(text, new), encoding)
