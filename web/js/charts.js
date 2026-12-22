// SPDX-License-Identifier: Apache-2.0
// Charts: the chart files zen.chart() makes (line, area, bar, scatter, histogram, pie, forecast), drawn in the
// answer itself (no boxes). One series takes the data colour; groups take the series colours. Each chart can open
// larger in the viewer.

import { csvUrl, pngUrl } from "./api.js";
import { addExpand } from "./viewer.js";
import { css, formatter, h, nf2, plural, xLabels, cap, escapeHtml, svg } from "./util.js";

export function rgba(color, alpha) {
  const hex = color.replace("#", "");
  const n = parseInt(hex.length === 3 ? hex.replace(/./g, c => c + c) : hex, 16);
  return `rgba(${n >> 16 & 255}, ${n >> 8 & 255}, ${n & 255}, ${alpha})`;
}
const SERIES = () => [1, 2, 3, 4, 5, 6].map(i => css(`--s${i}`));
const DATA = () => css("--data");
// What a forecast says is ahead, its colour: the model says which way is good for the number (good: "up" for sales,
// "down" for costs) and the app reads which way the forecast heads from the last actual value - the good way green,
// the bad way red, flat (under 2%) or not said the headings' neutral lavender. The meaning is the model's, the colours
// stay the app's (agreed 2026-12-07; direction alone colours costs going up green)
const FLAT = 0.02;
function aheadVar(a) {
  const last = Number((a.y || []).at(-1)), end = Number((a.forecast || []).at(-1));
  if (!["up", "down"].includes(a.good) || !Number.isFinite(last) || !Number.isFinite(end)) return "--head";
  const change = (end - last) / (Math.abs(last) || 1);
  if (Math.abs(change) < FLAT) return "--head";
  return (change > 0) === (a.good === "up") ? "--ok" : "--red";
}
// an area under a line: its colour at the top, fading to nothing at the bottom
const fade = (color, top) => ({ chart }) => {
  const { ctx, chartArea } = chart;
  if (!chartArea) return "transparent";
  const g = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
  g.addColorStop(0, rgba(color, top)); g.addColorStop(1, rgba(color, 0));
  return g;
};
const dots = (n, color) => ({ pointRadius: n > 40 ? 0 : 2.5, pointHoverRadius: 5, pointBackgroundColor: color, pointBorderWidth: 0 });

export function card(title, sub, legend) {
  const el = h("div", { class: "card enter" },
    h("div", { class: "card-head" }, h("div", {}, h("h4", {}, cap(title || "Chart")), sub ? h("div", { class: "sub-t" }, sub) : null), legend));
  return { el, body: el };
}
function legendFor(names, colors) {
  return h("div", { class: "legend", html: names.map((n, i) =>
    `<span><i style="background:${colors[i % colors.length]}"></i>${escapeHtml(String(n))}</span>`).join("") });
}

function chartOptions(fmt, { xNumeric = false, xTitle, yTitle, stacked = false } = {}) {
  const soft = css("--soft"), line = css("--line");
  const title = text => text ? { display: true, text, color: soft, font: { size: 11 } } : undefined;
  return {
    responsive: true, maintainAspectRatio: false, animation: { duration: 600, easing: "easeOutQuart" },
    interaction: { mode: xNumeric ? "nearest" : "index", intersect: false },
    layout: { padding: { top: 6, right: 4 } },
    scales: {
      x: { ...(xNumeric ? { type: "linear" } : {}), stacked, grid: { display: xNumeric, color: line }, border: { color: line }, title: title(xTitle),
           ticks: { color: soft, maxRotation: 0, autoSkipPadding: 18, font: { size: 11 }, ...(xNumeric ? { callback: v => nf2.format(v) } : {}) } },
      y: { stacked, grid: { color: line, drawTicks: false }, border: { display: false }, title: title(yTitle),
           ticks: { color: soft, padding: 8, maxTicksLimit: 6, font: { size: 11 }, callback: v => fmt.axis(v) } },
    },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: css("--surface"), titleColor: css("--ink"), bodyColor: css("--muted"),
        borderColor: css("--line"), borderWidth: 1, padding: 10, cornerRadius: 10, displayColors: false, boxPadding: 4,
        titleFont: { weight: "600", size: 12.5 }, bodyFont: { size: 12.5 },
        callbacks: { label: c => c.raw == null ? null : `${c.dataset.label}: ${fmt.full(typeof c.raw === "object" ? c.raw.y : c.raw)}` },
        filter: c => c.raw != null && !c.dataset.hideInTooltip,
      },
    },
  };
}

// Every drawn chart, so a theme change can draw it again in the new colours
const drawn = [];
export function plot(host, make) {
  if (!window.Chart) { host.replaceWith(h("p", { class: "muted" }, "Charts need an internet connection to load the first time.")); return; }
  host._make = make;  // the viewer draws it again, larger, from this
  const canvas = h("canvas", { role: "img", "aria-label": make().label || "Chart" });
  host.append(canvas);
  requestAnimationFrame(() => {
    Chart.defaults.font.family = css("--font");
    drawn.push({ host, chart: new Chart(canvas, make()) });
  });
  addExpand(host);
}
export function redrawCharts() {
  for (let i = drawn.length - 1; i >= 0; i--) {
    const d = drawn[i];
    d.chart.destroy();
    if (!d.host.isConnected) { drawn.splice(i, 1); continue; }
    const canvas = d.host.querySelector("canvas");
    d.chart = new Chart(canvas, { ...d.host._make(), options: { ...d.host._make().options, animation: false } });
  }
}
export function forgetCharts() {  // the thread was cleared
  for (const d of drawn.splice(0)) d.chart.destroy();
}
const plotHost = (cls = "") => h("div", { class: `plot ${cls}`.trim() });

// A chart kept as a chart file (a.id): the card says which file it is (an answer naming it then shows it once),
// and its picture downloads - drawn by the server from the same file.
export function chartCard(a) {
  const el = drawChart(a);
  if (!el) return el;
  const acts = h("div", { class: "card-acts" });
  if (a.id) {
    el.dataset.item = a.id;
    acts.append(h("a", { class: "card-act", href: pngUrl(a.id), download: "", title: "Download as a picture (PNG)",
      "aria-label": "Download the chart as a picture", html: svg("download") }),
    h("a", { class: "card-act", href: csvUrl(a.id), download: "", title: "Download its numbers (CSV)",
      "aria-label": "Download the chart's numbers as a table", html: svg("table") }));
  }
  const open = el.querySelector(".expand");  // addExpand's button joins the cluster instead of floating on the plot
  if (open) {
    open.closest(".has-expand")?.classList.remove("has-expand");
    open.classList.add("card-act");
    acts.append(open);
  }
  if (acts.children.length) el.append(acts), el.classList.add("has-acts");
  return el;
}

function drawChart(a) {
  if (a.chart === "forecast") return forecastCard(a);
  if (a.chart === "pie") return pieCard(a);
  if (a.series) return seriesCard(a);
  const fmt = formatter(a.unit), x = a.x || [], y = a.y || [];
  if (a.chart === "bar" && x.length <= 24) return barsCard(a.title, x.map((label, i) => ({ label: String(label), value: y[i] })), fmt, a.y_label);
  const { el, body } = card(a.title, a.chart === "histogram" ? `${plural(y.reduce((s, v) => s + v, 0), "row")} in ${plural(y.length, "bin")}` : plural(x.length, "point"));
  const host = plotHost();
  body.append(host);
  plot(host, () => {
    const c = DATA();
    if (a.chart === "scatter") {
      return { type: "scatter", label: a.title, data: { datasets: [{ label: a.y_label || "y", data: x.map((v, i) => ({ x: v, y: y[i] })),
               pointRadius: x.length > 300 ? 2 : 3.5, backgroundColor: rgba(c, .78) }] },
               options: chartOptions(fmt, { xNumeric: true, xTitle: a.x_label, yTitle: a.y_label }) };
    }
    if (a.chart === "histogram" || a.chart === "bar") {
      const labels = a.chart === "histogram" ? x.map(v => nf2.format(v)) : xLabels(x);
      return { type: "bar", label: a.title, data: { labels, datasets: [{ label: a.y_label || "rows", data: y, backgroundColor: rgba(c, .8), borderRadius: 4,
               categoryPercentage: a.chart === "histogram" ? 1 : .8, barPercentage: a.chart === "histogram" ? .94 : .9 }] },
               options: chartOptions(a.chart === "histogram" ? formatter() : fmt, { xTitle: a.x_label, yTitle: a.y_label }) };
    }
    return { type: "line", label: a.title, data: { labels: xLabels(x), datasets: [{ label: a.y_label || a.title, data: y, borderColor: c, borderWidth: 2.2,
             tension: .3, spanGaps: false, ...dots(y.length, c), fill: true, backgroundColor: fade(c, .26) }] },
             options: chartOptions(fmt, { yTitle: a.y_label }) };
  });
  return el;
}

function seriesCard(a) {
  const fmt = formatter(a.unit), series = a.series || [], names = series.map(s => s.name);
  const line = a.chart === "line" || a.chart === "area", area = a.chart === "area", spread = a.chart === "histogram";
  const { el, body } = card(a.title, plural(names.length, "group"), legendFor(names, SERIES()));
  const host = plotHost();
  body.append(host);
  plot(host, () => {
    const colors = SERIES(), shaded = !area && series.length <= 3;  // a few lines: each with a faint area of its own colour
    const datasets = series.map((s, i) => line
      ? { label: s.name, data: s.y, borderColor: colors[i % 6], backgroundColor: area ? rgba(colors[i % 6], .35) : shaded ? fade(colors[i % 6], .14) : colors[i % 6],
          borderWidth: 2, tension: .3, ...dots(s.y.length, colors[i % 6]), fill: area ? (i ? "-1" : "origin") : shaded ? "start" : false }
      : spread  // one spread per group, the same bins, drawn over each other
        ? { label: s.name, data: s.y, backgroundColor: rgba(colors[i % 6], .5), grouped: false, categoryPercentage: 1, barPercentage: .96 }
        : { label: s.name, data: s.y, backgroundColor: rgba(colors[i % 6], .85), borderRadius: 3 });
    const options = chartOptions(spread ? formatter() : fmt, { xTitle: line ? undefined : a.x_label, yTitle: a.y_label,
                                                              stacked: !!a.stacked || area });
    options.plugins.tooltip.displayColors = true;
    const labels = spread ? (a.x || []).map(v => nf2.format(v)) : xLabels(a.x || []);
    return { type: line ? "line" : "bar", label: a.title, data: { labels, datasets }, options };
  });
  return el;
}

function pieCard(a) {
  const fmt = formatter(a.unit), x = a.x || [], y = a.y || [], total = y.reduce((s, v) => s + (v || 0), 0) || 1;
  const shades = () => x.map((n, i) => n === "other" ? css("--soft") : SERIES()[i % 6]);
  const { el, body } = card(a.title, a.y_label, legendFor(x.map((n, i) => `${n} ${Math.round(100 * y[i] / total)}%`), shades()));
  const host = plotHost("pie");
  body.append(host);
  plot(host, () => ({ type: "doughnut", label: a.title,
    data: { labels: x.map(String), datasets: [{ data: y, backgroundColor: shades(), borderColor: css("--bg"), borderWidth: 3 }] },
    options: { responsive: true, maintainAspectRatio: false, cutout: "62%", animation: { duration: 600 }, plugins: { legend: { display: false },
      tooltip: { callbacks: { label: c => `${c.label}: ${fmt.full(c.raw)} (${Math.round(100 * c.raw / total)}%)` } } } } }));
  return el;
}

// Bars from one baseline; with values below zero the baseline moves in from the left as far as the lowest one needs, and
// those bars run left from it (2026-12-22: a loss was drawn like a profit, only its number said so)
function barsCard(title, items, fmt, sub) {
  const values = items.map(i => Number(i.value) || 0);
  const low = Math.min(0, ...values), span = Math.max(0, ...values) - low || 1;
  const { el, body } = card(title, sub);
  const visual = h("div", { class: `hbars${low < 0 ? " signed" : ""}`, style: low < 0 ? `--zero: ${(-low / span).toFixed(4)}` : null }, items.flatMap((i, n) => {
    const bar = h("i"), under = values[n] < 0;
    requestAnimationFrame(() => requestAnimationFrame(() => bar.style.setProperty("--p", Math.max(.006, Math.abs(values[n]) / span))));
    return [h("span", { class: "nm", title: i.label }, i.label),
      h("div", { class: `lane${under ? " under" : ""}` }, bar, h("span", { class: "val" }, fmt.full(i.value)))];
  }));
  body.append(visual);
  addExpand(visual);
  return el;
}

function forecastCard(a) {
  const fmt = formatter(a.unit), hx = a.x || [], hy = a.y || [], fx = a.forecast_x || [], fy = a.forecast || [];
  const n = hx.length, pad = k => Array(Math.max(0, k)).fill(null);
  // what happened in the data colour, with its dots and an area under it; what is ahead and its range in its colour
  const ahead = aheadVar(a);
  const legend = h("div", { class: "legend", html:
    `<span><i style="background:var(--data)"></i>Actual</span><span><i class="dash" style="color:var(${ahead})"></i>Forecast</span>` +
    `<span><i style="background:color-mix(in srgb,var(${ahead}) 30%,transparent)"></i>80% range</span>` });
  const { el, body } = card(a.title || "Forecast", `${plural(fx.length, a.x_label || "period")} ahead`, legend);
  const host = plotHost();
  body.append(host);
  plot(host, () => {
    const c = DATA(), g = css(ahead);
    return { type: "line", label: a.title, data: { labels: xLabels([...hx, ...fx].map(String)), datasets: [
      { label: "Low", data: [...pad(n), ...(a.low || [])], borderWidth: 0, pointRadius: 0, fill: false, hideInTooltip: true },
      { label: "Range", data: [...pad(n), ...(a.high || [])], borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: rgba(g, .2), hideInTooltip: true },
      { label: "Actual", data: [...hy, ...pad(fx.length)], borderColor: c, borderWidth: 2, tension: .3, ...dots(hy.length, c),
        fill: "start", backgroundColor: fade(c, .2) },
      { label: "Forecast", data: [...pad(n - 1), ...(n ? [hy[n - 1]] : []), ...fy], borderColor: g, borderWidth: 2.2, borderDash: [6, 4],
        tension: .3, ...dots(fy.length, g), pointRadius: ctx => ctx.dataIndex < n ? 0 : (fy.length > 40 ? 0 : 3) },
    ] }, options: chartOptions(fmt, { yTitle: a.y_label }) };
  });
  return el;
}
