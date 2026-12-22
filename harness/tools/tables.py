# SPDX-License-Identifier: Apache-2.0
"""A table file as pandas reads it - CSV (any delimiter, any encoding: textfile.py), Excel, Parquet - for every place
that shows one: read, the pinned file's view, the file panel, the index."""

from __future__ import annotations

import csv
from pathlib import Path

from .textfile import decode, text_of

EXCEL = (".xlsx", ".xlsm", ".xls")
SNIFFED = 64 * 1024  # bytes a CSV's delimiter and encoding are read from first
DELIMITERS = ",;\t|"


def read_table(disk: Path, rows: int | None = None):
    """The table as a DataFrame (its first ``rows``); an Excel file's first sheet."""
    import pandas as pd
    ext = disk.suffix.lower()
    if ext == ".parquet":
        frame = pd.read_parquet(disk)
        return frame if rows is None else frame.head(rows)
    if ext in EXCEL:
        return pd.read_excel(disk, nrows=rows)
    encoding = decode(disk.read_bytes())[1]
    how = {"nrows": rows, "encoding": {"utf-16-le": "utf-16", "utf-16-be": "utf-16"}.get(encoding, encoding),
           "encoding_errors": "replace"}
    try:
        return pd.read_csv(disk, sep=delimiter(disk), low_memory=False, **how)
    except Exception:  # noqa: BLE001 - not what the start promised: pandas' own slower reader finds out
        return pd.read_csv(disk, sep=None, engine="python", **how)


def delimiter(disk: Path) -> str:
    with open(disk, "rb") as f:
        start = text_of(f.read(SNIFFED)[:SNIFFED // 2 * 2])
    lines = start.splitlines()
    if len(lines) > 1 and len(start) >= SNIFFED // 4:
        lines = lines[:-1]  # cut in the middle
    try:
        return csv.Sniffer().sniff("\n".join(lines[:50]), delimiters=DELIMITERS).delimiter
    except csv.Error:
        return ","


def row_count(disk: Path) -> int:
    """All its rows, without holding them all."""
    import pandas as pd
    if disk.suffix.lower() == ".parquet" or disk.suffix.lower() in EXCEL:
        return len(read_table(disk))
    encoding = decode(disk.read_bytes())[1]
    chunks = pd.read_csv(disk, sep=delimiter(disk), usecols=[0], chunksize=500_000, encoding_errors="replace",
                         encoding={"utf-16-le": "utf-16", "utf-16-be": "utf-16"}.get(encoding, encoding))
    return sum(len(c) for c in chunks)


def sheets(disk: Path) -> list[str]:
    """An Excel file's sheets, in order ([] for any other table)."""
    if disk.suffix.lower() not in EXCEL:
        return []
    import pandas as pd
    with pd.ExcelFile(disk) as book:
        return [str(s) for s in book.sheet_names]


def other_sheets(names: list[str]) -> str:
    """What to say when an Excel file has more than the sheet shown ('' when it hasn't)."""
    if len(names) < 2:
        return ""
    return (f"This is its first sheet, '{names[0]}'. It has {len(names) - 1} more: "
            + ", ".join(f"'{n}'" for n in names[1:21]) + (" ..." if len(names) > 21 else "")
            + f" - read one with pd.read_excel(path, sheet_name='{names[1]}').")
