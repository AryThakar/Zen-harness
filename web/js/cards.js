// SPDX-License-Identifier: Apache-2.0
// What a reply shows besides its words: its diagrams drawn, its code blocks finished, its sources under it, tables in
// "How this answer ran". What an answer places is laid out in answer.js; charts are drawn in charts.js.

import { iconUrl } from "./api.js";
import { itemNamed, openItem } from "./files.js";
import { cell, codeBlocks, css, h, host, svg } from "./util.js";

const stickHooks = [];
export const onDrawn = fn => stickHooks.push(fn);  // the thread keeps to the bottom as late drawings land
export const drawnLate = () => stickHooks.forEach(fn => fn());

/* ═══ Tables ════════════════════════════════════════════════════════════ */
export function tableEl(columns, rows, limit) {
  const numeric = columns.map((_, i) => rows.length > 0 && rows.every(r => r[i] == null || typeof r[i] === "number"));
  const long = columns.map((_, i) => rows.some(r => typeof r[i] === "string" && r[i].length > 60));
  const body = rows.slice(0, limit ?? rows.length).map(r => h("tr", {}, r.map((v, i) => h("td", { class: numeric[i] ? "num" : long[i] ? "wrap" : null }, cell(v)))));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, columns.map((c, i) => h("th", { class: numeric[i] ? "num" : null }, c)))), h("tbody", {}, body)));
}
/* ═══ Pictures and diagrams ═════════════════════════════════════════════ */
let mermaid = null, seq = 0;
const diagrams = [];  // each one drawn, so a theme change can draw it again
// Mermaid's one-file build (web/vendor), loaded the first time a diagram is drawn: 3.5 MB no answer without one pays for
let loading = null;
const loadMermaid = () => loading ??= new Promise((done, failed) => document.head.append(h("script",
  { src: "/static/vendor/mermaid/mermaid.min.js", onload: () => done(window.mermaid), onerror: () => { loading = null; failed(new Error("The diagram library didn't load.")); } })));
async function drawMermaid(box, code, failed) {
  try {
    mermaid ??= await loadMermaid();
    const dark = document.documentElement.dataset.theme !== "light";
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, theme: "base",
      flowchart: { curve: "basis", padding: 14, useMaxWidth: false },  // its own size; the card fits it (app.css .diagram)
      // the boxes' borders a little firmer than Mermaid's 1px (in the headings' moon colour, below)
      themeCSS: ".node rect, .node circle, .node ellipse, .node polygon, .node path, rect.actor, .cluster rect, .stateGroup rect, "
        + ".mindmap-node rect, .mindmap-node path, .mindmap-node circle { stroke-width: 1.6px; }",
      themeVariables: { darkMode: dark, fontFamily: css("--font"), fontSize: "14px", primaryColor: css("--bubble"), primaryTextColor: css("--ink"),
        primaryBorderColor: css("--head"), lineColor: css("--soft"), secondaryColor: css("--surface"), tertiaryColor: css("--surface"),
        edgeLabelBackground: css("--surface") } });
    await mermaid.parse(code);  // first: a failed render leaves Mermaid's error picture in the page
    const { svg: drawing } = await mermaid.render(`mmd-${++seq}`, code);
    box.innerHTML = drawing;  // strict mode sanitises it - whole, fitted to the answer's width; larger with a click
    readableNodes(box);
    const kept = diagrams.find(d => d.box === box);
    if (kept) kept.code = code; else diagrams.push({ box, code });  // a theme change draws it again as it is now
    drawnLate();
  } catch (e) {
    const why = String(e?.message || e || "").split("\n").filter(Boolean).slice(0, 3).join("\n");
    box.replaceChildren(h("div", { class: "diagram-fail" }, h("span", { class: "df-ic", html: svg("alert") }),
      h("div", { class: "df-text" }, h("b", {}, "This diagram couldn't be drawn"), h("small", {}, "Its code has a mistake; the code is just below."),
        why ? h("pre", { class: "code" }, why) : null)));
    failed?.();
  }
}
// A node the model filled with its own colour keeps its words readable: dark on a light fill, light on a dark one, unless
// it set their colour too (measured 2026-10-21: a start box styled #e1f5fe, its words the dark theme's white - gone)
function rgbOf(color) {
  const c = (color || "").trim();
  let m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(c);
  if (m) { const s = m[1].length === 3 ? [...m[1]].map(x => x + x).join("") : m[1]; return [0, 2, 4].map(i => parseInt(s.slice(i, i + 2), 16)); }
  m = /^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i.exec(c);
  return m ? m.slice(1, 4).map(Number) : null;
}
function readableNodes(box) {
  for (const node of box.querySelectorAll("g.node")) {
    const shape = node.querySelector("rect, polygon, path, circle, ellipse");
    const rgb = rgbOf(/fill:\s*([^;!]+)/.exec(shape?.getAttribute("style") || "")?.[1]);
    const words = [...node.querySelectorAll(".nodeLabel, text")];
    if (!rgb || words.some(w => /(^|;)\s*(color|fill)\s*:/.test(w.getAttribute("style") || ""))) continue;
    const light = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
    const ink = light > 0.6 ? "#1d1d1f" : light < 0.35 ? "#f5f5f7" : null;
    if (ink) words.forEach(w => { w.style.color = ink; w.style.fill = ink; });
  }
}
export function redrawDiagrams() {
  for (let i = diagrams.length - 1; i >= 0; i--) {
    if (!diagrams[i].box.isConnected) diagrams.splice(i, 1);
    else drawMermaid(diagrams[i].box, diagrams[i].code);
  }
}
// A diagram an answer placed: the drawing and its code - no heading of its own (the answer's heading says what it is),
// no card around it; its code opens by itself when it can't be drawn
export function diagramParts(source) {
  // no hint of its own: it would lie over the drawing - its corner's button says it opens larger. Until it is drawn:
  // the box it waited in while its code was written (answer.js), so nothing changes shape before the drawing comes
  const box = h("div", { class: "diagram zoomable" }, h("div", { class: "piece-wait draw-wait" }, "Drawing a diagram…"));
  const code = h("details", { class: "fold" }, h("summary", {}, "Mermaid code"), h("pre", { class: "code" }, source));
  // a wide diagram fitted to the answer draws its words small: its corner's button says it opens larger (the click on
  // the drawing does the same) - 2026-12-08, horizontal kept as it takes less room
  const larger = h("button", { class: "diagram-larger", type: "button", title: "Open larger", "aria-label": "Open the diagram larger",
    html: svg("expand"), onclick: e => { e.stopPropagation(); box.click(); } });
  drawMermaid(box, source, () => code.setAttribute("open", ""));
  return h("div", { class: "diagram-spot" }, h("div", { class: "diagram-frame" }, box, larger), code);
}

// A finished answer: ```mermaid is drawn, other code blocks get colours and a copy button. What the answer places -
// pictures, videos, the weather, charts, pages, files - is laid out as it streams (answer.js arrange).
export function finishAnswer(root) {
  root.querySelectorAll("pre > code.language-mermaid").forEach(block => block.parentElement.replaceWith(diagramParts(block.textContent)));
  codeBlocks(root);
}

/* ═══ Sources ═══════════════════════════════════════════════════════════ */
function favicon(page, fav, cls = "fav") {
  const img = h("img", { class: cls, src: iconUrl(page, fav), alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(h("span", { class: `${cls} letter` }, (host(page)[0] || "?").toUpperCase())), { once: true });
  return img;
}
export { favicon };

// "2026-06-28T02:06:28+00:00" -> "28 Jun 2026"; anything else as it came
const day = s => { const t = Date.parse(s); return s && /^\d{4}-\d{2}-\d{2}/.test(s) && !Number.isNaN(t) ? new Date(t).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : s; };

// The pages the answer read, under it: one slim row of chips - the site's icon and name; its title and date on hover.
// Two pages of one site are one chip.
export function webSourcesEl(items) {
  const sites = new Map();
  for (const p of items) {
    const site = host(p.url);
    if (!sites.has(site)) sites.set(site, []);
    sites.get(site).push(p);
  }
  return h("div", { class: "srcs" }, h("span", { class: "srcs-l" }, "Sources"), [...sites].map(([site, pages]) =>
    h("a", { class: "src", href: pages[0].url, target: "_blank", rel: "noopener noreferrer",
      title: pages.map(p => [p.title, day(p.published)].filter(Boolean).join(" · ")).join("\n") },
      favicon(pages[0].url, pages[0].favicon), h("span", { class: "nm" }, site),
      pages.length > 1 ? h("span", { class: "pg" }, String(pages.length)) : null)));
}

// "pcie_spec.pdf (page 318, 4.2.2 Encoding)" -> the file and its page; a web page or a chat read from the index, as such
function passageOf(item) {
  const s = item.source || "";
  let m = /^web page '(.*)' \((\S+)\), read/.exec(s);
  if (m) return { name: host(m[2]) || m[1], tag: "WEB", title: m[1], page: null, url: m[2] };
  m = /^conversation (\S+)/.exec(s);
  if (m) return { name: "Earlier chat", tag: "CHAT", title: s, page: null };
  m = /^(.*?)(?: \((.*)\))?$/.exec(s);
  const page = /\bpage (\d+)/.exec(m[2] || "")?.[1] || null;
  return { name: m[1], title: s, page };
}
// The passages of your files the answer used, under it: a chip a file with its pages ("pcie_spec.pdf p. 312 · 318");
// a click shows what those passages say, and the file's name opens it at the first page
export function passagesEl(items) {
  const files = new Map();
  for (const item of items) {
    const p = passageOf(item);
    if (!files.has(p.name)) files.set(p.name, { ...p, pages: [], texts: [] });
    const f = files.get(p.name);
    if (p.page && !f.pages.includes(p.page)) f.pages.push(p.page);
    f.texts.push({ page: p.page, text: item.text });
  }
  const wrap = h("div", { class: "passages" }), row = h("div", { class: "srcs" }, h("span", { class: "srcs-l" }, "From your files"));
  let open = null;
  for (const f of [...files.values()].slice(0, 6)) {
    f.pages.sort((a, b) => a - b);
    const badge = f.tag ? h("span", { class: "ftag k-md" }, f.tag) : fileTag(f.name);
    const chip = h("button", { class: "src", type: "button", "aria-expanded": "false", title: f.title }, badge, h("span", { class: "nm" }, f.name),
      f.pages.length ? h("span", { class: "pg" }, `p. ${f.pages.slice(0, 4).join(" · ")}${f.pages.length > 4 ? " …" : ""}`) : null);
    chip.addEventListener("click", () => {
      const was = open?.chip === chip;
      open?.panel.remove(); open?.chip.classList.remove("on"); open?.chip.setAttribute("aria-expanded", "false"); open = null;
      if (was) return;
      const item = itemNamed(f.name);
      const name = item ? h("button", { class: "passage-file", type: "button", onclick: () => openItem(item, null, { page: Number(f.pages[0]) || null }) }, f.name)
        : h("b", {}, f.name);
      // each passage in 3 lines; a click shows the rest (2026-12-07: whole paragraphs of a PDF filled the reply)
      const panel = h("div", { class: "passage" }, name, f.texts.slice(0, 4).map(t => {
        const p = h("p", { class: "clamp" }, t.page ? h("span", { class: "pg" }, `p. ${t.page}`) : null, t.text || "");
        p.addEventListener("click", () => { if (p.classList.contains("long")) p.classList.toggle("clamp"); });
        return p;
      }));
      wrap.append(panel);
      requestAnimationFrame(() => panel.querySelectorAll("p.clamp").forEach(p => {
        if (p.scrollHeight > p.clientHeight + 2) { p.classList.add("long"); p.title = "Show all of it"; }
      }));
      chip.classList.add("on");
      chip.setAttribute("aria-expanded", "true");
      open = { chip, panel };
    });
    row.append(chip);
  }
  wrap.prepend(row);
  return wrap;
}
const TAGS = { csv: "csv", tsv: "csv", xlsx: "csv", xls: "csv", pdf: "pdf", py: "py", js: "py", ts: "py", json: "py", sql: "py",
  html: "doc", htm: "doc", docx: "doc", md: "md", txt: "md", png: "img", jpg: "img", jpeg: "img", webp: "img", gif: "img" };
// A file in a line of words or a chip: a small badge in its kind's colour (the drawer's icon blurs that small)
export function fileTag(name) {
  const ext = (/\.([a-z0-9]+)$/i.exec(name || "")?.[1] || "").toLowerCase();
  return h("span", { class: `ftag k-${TAGS[ext] || "md"}` }, (ext || "file").slice(0, 4).toUpperCase());
}
