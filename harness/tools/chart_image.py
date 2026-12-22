# SPDX-License-Identifier: Apache-2.0
"""Charts as files: a chart a script made with zen.chart() (sandbox.py) is a chart file - charts/<its title>.chart.json,
the data and how to draw it: line, area, bar, scatter, histogram, pie, or forecast (history, the forecast and its 80%
range). The page draws it live (Chart.js: animated, values on hover); where a picture is needed - a Word document or a
slide deck (write: ![caption](charts/sales.chart.json)), a download - it is drawn from that same file by matplotlib,
and kept only as a cache beside it; its numbers download as a CSV (table_of). Measured before: every chart was also
kept as a PNG item (10 of a workspace's 39 pictures), and answers showed the chart twice.

The same chart made again from the same table (the same title) is the same file, its new version.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
from pathlib import Path

from .core import jsonable
from .workspace import Workspace

log = logging.getLogger(__name__)
SUFFIX = ".chart.json"
DRAWING = 5  # raised when the drawing changes: every cached picture is drawn again (5: a histogram's bars as wide as its bins)

SERIES = ["#5a51c7", "#e07b26", "#1f9e74", "#d9468f", "#1f8fcf", "#d64545"]
DATA, SOFT, INK, LINE = "#5a51c7", "#8f8f8f", "#1d1d1f", "#e3e3e8"
MAX_TICKS = 12


def is_chart(name: str) -> bool:
    return str(name).lower().endswith(SUFFIX)


def spec_of(ws: Workspace, path: str) -> dict:
    """A chart file's chart, as the page draws it: its data, named by its path. Its values are numbers or gaps, whoever
    wrote the file: JSON has no NaN (the page couldn't read the file at all), and a number written as text was added up
    as text - every slice of a pie at 0% (2026-12-22)."""
    spec = jsonable(json.loads(ws.read_bytes(path).decode("utf-8")))
    if not isinstance(spec, dict):
        raise ValueError(f"{path} isn't a chart")
    for holder in (spec, *(s for s in spec.get("series") or [] if isinstance(s, dict))):
        for key in ("y", "forecast", "low", "high"):
            if isinstance(holder.get(key), list):
                holder[key] = [_number(v) for v in holder[key]]
    return {"type": "chart", **spec, "id": path}


def _number(v):
    if isinstance(v, str):
        try:
            v = float(v.replace(",", ""))
        except ValueError:
            return None
        v = (int(v) if v == int(v) else v) if math.isfinite(v) else None
    return v


def picture_of(ws: Workspace, path: str) -> Path | None:
    """The chart file drawn as a PNG (for a download, a document or a slide), cached until the chart changes; None
    when it can't be drawn."""
    source = ws.disk_path(path)
    cached = ws.zen / "cache" / f"{re.sub(r'[^\w.-]+', '_', path)}.v{DRAWING}.png"
    if cached.exists() and cached.stat().st_mtime >= source.stat().st_mtime:
        return cached
    try:
        png = draw(spec_of(ws, path))
    except Exception:  # noqa: BLE001 - a chart without its picture is still a chart
        log.exception("chart %s could not be drawn as a picture", path)
        return None
    if png is None:
        return None
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)
    return cached


def table_of(a: dict) -> tuple[list[str], list[list]]:
    """A chart's numbers as a table - (columns, rows) - for its CSV download: what each kind draws, one row a point
    (a category, a period, a bin)."""
    kind, x = a.get("chart"), a.get("x") or []
    first = str(a.get("x_label") or ("period" if kind == "forecast" else "x"))
    value = str(a.get("y_label") or "value") + (f" ({a['unit']})" if a.get("unit") else "")
    series = a.get("series") or []
    if kind == "forecast":  # each period once: its actual value, else its forecast and range
        ahead = a.get("forecast_x") or []
        low, high = a.get("low") or [None] * len(ahead), a.get("high") or [None] * len(ahead)
        ranged = bool(a.get("low"))
        rows = [[d, v, None] + ([None, None] if ranged else []) for d, v in zip(x, a.get("y") or [])]
        rows += [[d, None, f] + ([lo, hi] if ranged else []) for d, f, lo, hi in zip(ahead, a.get("forecast") or [], low, high)]
        return [first, value, "forecast"] + (["low (80%)", "high (80%)"] if ranged else []), rows
    if series:  # line, area, bar, histogram with groups: one column a group
        return [first, *(str(s.get("name")) for s in series)], [[d, *((s.get("y") or [None] * len(x))[i] for s in series)]
                                                              for i, d in enumerate(x)]
    return [first, value], [list(p) for p in zip(x, a.get("y") or [])]


def draw(a: dict) -> bytes | None:
    """PNG bytes of a chart artifact, or None for a kind this doesn't know."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    kind = a.get("chart")
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=120)
    try:
        drawn = {"line": _line, "area": _area, "bar": _bar, "scatter": _scatter, "histogram": _histogram, "pie": _pie,
                 "forecast": _forecast}.get(kind)
        if drawn is None:
            return None
        drawn(ax, a)
        ax.set_title(str(a.get("title") or ""), loc="left", fontsize=12, color=INK, pad=12)
        if kind != "pie":
            _style(ax, a)
        fig.tight_layout()
        out = io.BytesIO()
        fig.savefig(out, format="png", facecolor="white")
        return out.getvalue()
    finally:
        plt.close(fig)


def _style(ax, a: dict) -> None:
    ax.spines[["top", "right"]].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(LINE)
    ax.tick_params(colors=SOFT, labelsize=8)
    ax.grid(axis="y", color=LINE, linewidth=0.8)
    ax.set_axisbelow(True)
    if a.get("x_label"):
        ax.set_xlabel(str(a["x_label"]), color=SOFT, fontsize=9)
    if a.get("y_label"):
        ax.set_ylabel(str(a["y_label"]) + (f" ({a['unit']})" if a.get("unit") else ""), color=SOFT, fontsize=9)
    if len(ax.get_legend_handles_labels()[0]) > 1:
        ax.legend(frameon=False, fontsize=8)


def _labels(ax, labels: list) -> None:
    """Category or date labels, thinned to at most MAX_TICKS."""
    step = max(1, -(-len(labels) // MAX_TICKS))
    ax.set_xticks(range(0, len(labels), step), [str(v)[:16] for v in labels[::step]],
                  rotation=30 if len(labels) > 6 else 0, ha="right" if len(labels) > 6 else "center")


def _values(v: list) -> list[float]:
    return [float("nan") if x is None else x for x in v]


def _line(ax, a):
    x = a.get("x") or []
    for i, s in enumerate(a.get("series") or [{"name": a.get("y_label") or "value", "y": a.get("y") or []}]):
        ax.plot(range(len(x)), _values(s["y"]), color=SERIES[i % 6] if a.get("series") else DATA, linewidth=2,
                label=str(s["name"]))
    _labels(ax, x)


def _bar(ax, a):
    x = a.get("x") or []
    series = a.get("series")
    if not series:
        ax.bar(range(len(x)), _values(a.get("y") or []), color=DATA, width=0.7)
    else:
        bottom = [0.0] * len(x)
        width = 0.8 / (1 if a.get("stacked") else len(series))
        for i, s in enumerate(series):
            y = [0.0 if v is None else v for v in s["y"]]
            if a.get("stacked"):
                ax.bar(range(len(x)), y, bottom=bottom, color=SERIES[i % 6], width=0.7, label=str(s["name"]))
                bottom = [b + v for b, v in zip(bottom, y)]
            else:
                ax.bar([k - 0.4 + width * (i + 0.5) for k in range(len(x))], y, width=width, color=SERIES[i % 6],
                       label=str(s["name"]))
    _labels(ax, x)


def _scatter(ax, a):
    ax.scatter(a.get("x") or [], a.get("y") or [], s=12, alpha=0.7, color=DATA)


def _area(ax, a):
    x = a.get("x") or []
    series = a.get("series") or [{"name": a.get("y_label") or "value", "y": a.get("y") or []}]
    ys = [[0.0 if v is None else v for v in s["y"]] for s in series]
    if a.get("series"):
        ax.stackplot(range(len(x)), *ys, labels=[str(s["name"]) for s in series], colors=SERIES[:len(ys)], alpha=0.8)
    else:
        ax.fill_between(range(len(x)), ys[0], color=DATA, alpha=0.3)
        ax.plot(range(len(x)), ys[0], color=DATA, linewidth=2)
    _labels(ax, x)


def _histogram(ax, a):
    edges = a.get("x") or []
    try:  # its bins as wide as they are apart
        width = a.get("bin_width") or min(b - c for b, c in zip(edges[1:], edges))
    except (TypeError, ValueError):  # one bin, or bins named in words ("20-30")
        edges, width = list(range(len(edges))), 1
        _labels(ax, a.get("x") or [])
    if a.get("series"):  # one spread per group, the same bins, drawn over each other
        for i, s in enumerate(a["series"]):
            ax.bar(edges, s["y"], width=width, align="edge", color=SERIES[i % 6], alpha=0.55, label=str(s["name"]),
                   edgecolor="white", linewidth=0.5)
        return
    ax.bar(edges, a.get("y") or [], width=width, align="edge", color=DATA, edgecolor="white", linewidth=0.5)


def _pie(ax, a):
    x, y = a.get("x") or [], a.get("y") or []
    colors = [SOFT if n == "other" else SERIES[i % 6] for i, n in enumerate(x)]
    ax.pie(y, labels=[str(n)[:20] for n in x], colors=colors, autopct="%1.0f%%", startangle=90,
           wedgeprops={"width": 0.4, "edgecolor": "white"}, textprops={"fontsize": 8})
    ax.axis("equal")


GOOD, BAD = "#1a9f63", "#d64545"  # the light theme's --ok and --red: a forecast heading the good way, the bad way


def ahead_colour(a: dict) -> str:
    """A forecast's colour, as the page draws it (web/js/charts.js aheadVar): the good way green, the bad way red,
    flat (under 2%) or with no ``good`` the data colour."""
    hy, fy = a.get("y") or [], a.get("forecast") or []
    if a.get("good") not in ("up", "down") or not hy or not fy or not all(isinstance(v, (int, float)) for v in (hy[-1], fy[-1])):
        return DATA
    change = (fy[-1] - hy[-1]) / (abs(hy[-1]) or 1)
    if abs(change) < 0.02:
        return DATA
    return GOOD if (change > 0) == (a["good"] == "up") else BAD


def _forecast(ax, a):
    hx, hy, fx = a.get("x") or [], _values(a.get("y") or []), a.get("forecast_x") or []
    tone = ahead_colour(a)
    ax.plot(range(len(hx)), hy, color=SOFT, linewidth=1.6, label="actual")
    if fx:
        ahead = range(len(hx), len(hx) + len(fx))
        joined = ([len(hx) - 1] if hx else []) + list(ahead)
        ax.plot(joined, (hy[-1:] if hx else []) + _values(a.get("forecast") or []), color=tone, linestyle="--",
                linewidth=2, label="forecast")
        if a.get("low") and a.get("high"):
            ax.fill_between(ahead, _values(a["low"]), _values(a["high"]), color=tone, alpha=0.15, linewidth=0,
                            label="80% range")
    _labels(ax, [*hx, *fx])


