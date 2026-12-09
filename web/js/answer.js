// SPDX-License-Identifier: Apache-2.0
// An answer, laid out (the design agreed 2026-12-05): the model writes Markdown and places each thing
// with one line - ![caption](address "side") - and this turns those lines into the answer's pieces: a picture beside
// the words, wide or mid; several in a row as a gallery; a video as a row, several as a list; the weather; a chart; a
// page; a file; stat tiles from a ```stats block; a tip. Nothing shows in an answer unless the answer places it.
//
// It runs on every repaint while the answer streams (app.js paint): a piece shows as soon as its line is whole, and is
// built once - the same element is put back on each repaint, so a picture never loads twice or flickers. A line still
// being written is held back until it is whole (readyText), so no half-written ![... shows.

import { api, imageUrl, itemUrl, state } from "./api.js";
import { diagramParts, drawnLate, fileTag } from "./cards.js";
import { chartCard } from "./charts.js";
import { consoleEl } from "./console.js";
import { canView, hooks, itemNamed, madeKind, openItem } from "./files.js";
import { openViewer } from "./viewer.js";
import { fileSize, fileTile, h, nf0, svg, toast } from "./util.js";

const YOUTUBE = /(?:youtube\.com\/(?:watch\?(?:.*&)?v=|shorts\/|embed\/)|youtu\.be\/)([\w-]{11})/;
const PICTURE = /\.(?:png|jpe?g|gif|webp|avif|bmp|svg)$/i;
const HINTS = new Set(["side", "wide", "mid"]);
const PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l12-7z"/></svg>';
const WORDS = new Set(["P", "UL", "OL", "TABLE", "BLOCKQUOTE", "H2", "H3", "H4", "DIV"]);  // what a side picture sits beside

// The text a streaming answer shows: a placing line or link still being written waits until it is whole, and so does
// an open ```stats block (its tiles appear at once, not as code first)
export function readyText(text, live) {
  if (!live) return text;
  let t = text;
  const open = t.lastIndexOf("["), line = t.lastIndexOf("\n") + 1;
  if (open >= line && !whole(t, open)) t = t.slice(0, t[open - 1] === "!" ? open - 1 : open);
  const fences = [...t.matchAll(/^ {0,3}```(\w*)/gm)];
  if (fences.length % 2) {  // a block still open: numbers for tiles wait until it is whole
    const last = fences.at(-1), body = t.slice(last.index + last[0].length + 1);
    const done = body.split("\n").slice(0, -1);  // its lines so far, the one being written aside
    if (last[1] === "stats" || (!last[1] && done.length && statsLike(done))) t = t.slice(0, last.index);
  }
  return t;
}
// "38.4% | overall survival rate" a line: numbers for tiles, written in a ``` block with no language too (measured
// 2026-12-06: the model left out "stats" twice, and the numbers showed as code)
// A value may be a name ("RCB | won their 2nd straight title"), so one number among them is enough; values that look
// like code ("cat log.txt | grep 1") keep the block code
const STAT_LINE = /^([^|]{1,24})\|\s*\S/;
const CODEY = /[=;{}()<>$`\\/]|^\s*(?:cd|ls|cat|echo|git|npm|pip|python|grep|curl|sudo|docker)\b/;
const statsLike = lines => {
  const real = lines.map(l => l.trim()).filter(Boolean), values = real.map(l => l.split("|")[0]);
  return real.length > 0 && real.length <= 8 && real.every(l => STAT_LINE.test(l))
    && values.some(v => /\d/.test(v)) && !values.some(v => CODEY.test(v));
};
// "[..](address)" from i is whole: its ] came, and its ( ... ) closed - counting brackets, as addresses have them
// (measured 2026-12-06: "..._Tesla_(1856-1943)_(Nikolaj)_....jpg" - the first ")" isn't its end; a cut address was
// drawn, failed, and was drawn again)
function whole(t, i) {
  const end = t.indexOf("]", i);
  if (end < 0 || end === t.length - 1) return false;
  if (t[end + 1] !== "(") return true;
  for (let j = end + 2, depth = 1; j < t.length; j++) {
    if (t[j] === "(") depth++;
    else if (t[j] === ")" && --depth === 0) return true;
  }
  return false;
}
export const openFence = text => ((text || "").match(/^ {0,3}```/gm) || []).length % 2 === 1;

// root: one block of the answer, just drawn from Markdown. kept: the block's pieces, built once (key -> element).
// weathers: the reply's weather readings (the weather tool's results), for ![..](weather).
export function arrange(root, kept, { weathers = [], live = false, open = false } = {}) {
  const met = new Map();
  const take = (key, make) => {  // the same line met again (the next repaint) gets the same element
    const n = met.get(key) || 0;
    met.set(key, n + 1);
    let el = kept.get(`${key}#${n}`);
    if (!el) { el = make(); if (el) kept.set(`${key}#${n}`, el); }
    return el && !el.dead ? el : null;
  };
  tiles(root, open);
  // A diagram is drawn as soon as its code is whole - its closing ``` came - while the answer goes on; it is built once
  // and the same drawing comes back on every repaint. One still being written shows the box a chart waits in, not its
  // code - and that box stays until the drawing takes its place (2026-12-08: every diagram waited for the whole answer
  // to end; 2026-12-09: it went from a slim line to a bare square to the drawing)
  const mermaids = [...root.querySelectorAll("pre > code.language-mermaid")];
  mermaids.forEach((code, i) => {
    if (live && open && i === mermaids.length - 1) {
      code.parentElement.replaceWith(h("div", { class: "piece-wait draw-wait" }, "Drawing a diagram…"));
      return;
    }
    const source = code.textContent;
    const spot = take(`diagram|${source}`, () => diagramParts(source));
    if (spot) code.parentElement.replaceWith(spot);
  });
  const used = new Set();
  for (const img of [...root.querySelectorAll("img[data-web], img[data-item]")]) {
    const kind = kindOf(img), web = img.dataset.web, item = (img.dataset.item || "").trim(), alt = img.getAttribute("alt") || "";
    const hint = (img.dataset.hint || img.getAttribute("title") || "").trim().toLowerCase();
    let piece = null;
    if (kind === "weather") {
      const a = pickWeather(weathers, alt, used);
      if (a) { used.add(a); piece = take(`weather|${weathers.indexOf(a)}`, () => weatherCard(a)); }
    } else if (kind) {
      piece = take(`${kind}|${web || item}|${alt}`, () => build(kind, web || item, alt));
    }
    if (!piece) { img.remove(); continue; }
    piece.dataset.piece = kind;
    piece.hint = HINTS.has(hint) ? hint : "";
    img.replaceWith(piece);
  }
  links(root, take);
  for (const p of [...root.querySelectorAll("p")]) if (p.querySelector(":scope > [data-piece]")) split(p);
  marks(root);  // after the split: "*its line*" and a picture under it are one paragraph until then
  group(root, live);
  root.querySelectorAll("li").forEach(stop);
  root.querySelectorAll("ul, ol").forEach(list => {
    if (list.children.length && [...list.children].every(li => li.classList.contains("stop"))) list.classList.add("stops");
  });
  if (!live) root.querySelectorAll(".chart-spot").forEach(spot => spot.draw?.());  // where it will stay
}

function kindOf(img) {
  const web = img.dataset.web, item = (img.dataset.item || "").trim();
  if (web) return YOUTUBE.test(web) ? "video" : "picture";
  if (/^weather$/i.test(item)) return "weather";
  if (/\.chart\.json$/i.test(item)) return "chart";
  if (/\.html?$/i.test(item)) return "page";
  if (/^image_\d+$/.test(item) || PICTURE.test(item)) return "picture";
  return item ? "file" : null;
}

function build(kind, where, alt) {
  if (kind === "picture") return /^https?:/i.test(where) ? figure(imageUrl(where), alt) : projectFigure(where, alt);
  if (kind === "video") return video(where, alt);
  if (kind === "chart") return chartSpot(where);
  if (kind === "page") return pageHero(where);
  if (kind === "file") return fileRow(where);
  return null;
}

/* ═══ The title, its line, tips, quotes ══════════════════════════════════ */
function marks(root) {
  const title = [...root.children].slice(0, 2).find(el => el.tagName === "H1");
  if (title) {
    title.classList.add("title");
    const next = title.nextElementSibling;  // "*Inventor and engineer · 1856 - 1943*" under it: its line
    if (next?.tagName === "P" && next.childNodes.length === 1 && next.firstChild.nodeName === "EM") next.classList.add("sub-line");
  }
  for (const q of root.querySelectorAll("blockquote")) {
    const lead = q.querySelector(":scope > p:first-child > strong:first-child");
    if (lead && /^(tip|note|good to know)\b/i.test(lead.textContent.trim())) q.classList.add("tip");
    else if (q.querySelector(".cite")) q.classList.add("doc");  // a quote from a document, with its page
  }
}

// ```stats: one tile a line - "74% | women survived" (or "women survived: 74%"). Whatever comes - how many, how long a
// number or a note - the tiles stay even: rows filled evenly (6 as 3 + 3, not 4 + 2), every number on one line at the
// top (a long one a size smaller), a note of 3 lines at most; one cut short shows whole in the hover card, under its
// number (tips.js). 2026-12-09: numbers sat at different heights, rows ran ragged, a long note stretched its row
const across = n => n <= 4 ? n : [4, 3].reduce((best, c) => (c - n % c) % c < (best - n % best) % best ? c : best);
function tiles(root, open) {
  const blocks = [...root.querySelectorAll("pre > code")].filter(code => code.classList.contains("language-stats")
    || (!/language-/.test(code.className) && code.textContent.trim().split("\n").length >= 2 && statsLike(code.textContent.split("\n"))));
  if (open && blocks.length && root.lastElementChild === blocks.at(-1).parentElement) blocks.pop();  // still being written
  for (const code of blocks) {
    const items = code.textContent.split("\n").map(l => l.trim()).filter(Boolean).map(line => {
      let [value, ...rest] = line.split("|").map(s => s.trim());
      let label = rest.filter(Boolean).join(" · ");
      const named = !rest.length && /^(.+?):\s+(.+)$/.exec(line);
      if (named) [label, value] = [named[1], named[2]];
      value = value.replace(/\*\*/g, "");
      return h("div", { class: "stat", title: label || null, "data-tip-head": label ? value : null },
        h("b", { style: `--chars: ${[...value].length}` }, value), label ? h("span", {}, label) : null);
    });
    code.parentElement.replaceWith(h("div", { class: "stats", style: `--across: ${across(items.length)}` }, items));
  }
}

/* ═══ A paragraph with pieces: split into its words and its pieces ═══════ */
// "![a](u1)\n![b](u2)" is one paragraph of two pictures (a gallery); "![video](yt)\nWhy it's the one" a video and its
// description; words before a picture stay before it.
function split(p) {
  if (p.closest("li, td, th")) return;  // a picture in a list item is a stop (stop()); in a table, a small picture
  const out = [];
  let words = [];
  const flush = () => {
    while (words.length && blank(words[0])) words.shift();
    while (words.length && blank(words.at(-1))) words.pop();
    if (words.length) out.push({ words });
    words = [];
  };
  for (const node of [...p.childNodes]) {
    if (node.nodeType === 1 && node.dataset.piece) { flush(); out.push({ piece: node }); }
    else words.push(node);
  }
  flush();
  const els = [];
  out.forEach((part, i) => {
    if (part.piece) {
      const next = out[i + 1];
      if (part.piece.dataset.piece === "video") {  // the words right after a video, in its paragraph: what it is
        part.piece.about.replaceChildren(...(next?.words || []));
        if (next?.words) next.used = true;
      }
      els.push(part.piece);
    } else if (!part.used) els.push(h("p", {}, part.words));
  });
  p.replaceWith(...els);
}
const blank = node => node.nodeName === "BR" || (node.nodeType === 3 && !node.textContent.trim());

// Pictures side by side become one: two or more a gallery; videos two or more a list. A single picture: as its line
// says (side, wide, mid) - beside the words by default, beside the title when it follows it.
function group(root, live) {
  const kids = [...root.children];
  for (let i = 0; i < kids.length; i++) {
    const kind = kids[i].dataset?.piece;
    if (kind !== "picture" && kind !== "video") continue;
    let j = i;
    while (j + 1 < kids.length && kids[j + 1].dataset?.piece === kind) j++;
    const run = kids.slice(i, j + 1);
    if (kind === "video") {
      run.forEach(v => { v.className = `vid ${run.length > 1 ? "vli" : "vrow"}`; });
      if (run.length > 1) { const list = h("div", { class: "vlist" }); run[0].before(list); list.append(...run); }
    } else if (run.length > 1) {
      const gal = h("div", { class: "gal" });
      run[0].before(gal);
      run.forEach(f => { f.className = "pic"; shaped(f); gal.append(f); });
      tidy(gal);
    } else place(run[0], root, live);
    i = j;
  }
}
function place(fig, root, live) {
  let how = fig.hint || (fig.made ? "mid" : "side");  // a picture made here is the result: whole, not cropped beside
  if (how === "side" && fig.shape > SIDE_MAX) how = "wide";  // a panorama beside the words would be a sliver or a crop
  let after = fig.nextElementSibling;
  // A picture to sit beside the words, left at the end where there are none (measured 2026-12-06: "Who was Nikola
  // Tesla? Keep it short, with a picture" - one long paragraph, then ![..](.. "side") under it, shown full width on its
  // own): beside the opening words, as the design has it - unless the words just before it lead into it ("Here it is:")
  if (how === "side" && !after) {
    const lead = fig.previousElementSibling;
    const first = [...root.children].find(e => e !== fig && ["P", "UL", "OL"].includes(e.tagName) && !e.classList.contains("sub-line"));
    if (first && !(lead?.tagName === "P" && /:\s*$/.test(lead.textContent))) { first.before(fig); after = first; }
  }
  if (how === "side" && !live && !(after && WORDS.has(after.tagName))) how = "mid";  // nothing to sit beside: on its own
  fig.className = `pic at-${how}`;  // at-: the app's own .side is the side bar
  shaped(fig);
  if (how !== "side") return;
  let before = fig.previousElementSibling;
  if (before?.classList.contains("sub-line")) before = before.previousElementSibling;
  if (before?.classList.contains("title")) { before.before(fig); fig.classList.add("by-title"); }  // level with the title
  else if (!before && after?.classList.contains("title")) fig.classList.add("by-title");
}
function tidy(gal) {
  if (!gal?.classList.contains("gal")) return;
  const n = gal.children.length;
  if (!n) { gal.remove(); return; }
  if (n === 1) { gal.replaceWith(gal.firstElementChild); return; }
  gal.dataset.n = n > 5 ? "many" : n;
  justify(gal);
}
// A gallery in justified rows: each picture whole at its own shape, the pictures of a row one height and the row the
// answer's width (2026-12-08: every tile was cut to one box - up to 71% of a tall picture hidden). Widths are shares
// of the gallery's width, so it needs no measuring and follows any window. Rows are packed for the answer's 720 px.
const GAP = 6, ROW_W = 720;
// A tile keeps its picture's shape between 2:3 upright and 2.4:1 wide - nearly every photo, whole. Past that it is
// trimmed to the bound (a 1:3 poster would be a sliver beside its row - 2026-12-08, first try), and opens whole.
const TILE = [0.66, 2.4];
const tileOf = f => Math.min(TILE[1], Math.max(TILE[0], f.shape || 1.5));
// The mosaic (app.css .gal.mosaic: a big first picture and smaller ones, for 2 to 5): a gallery takes it when, at its
// width now, it cuts little of any picture - else justified rows (2026-12-08: the mosaic looks better for pictures
// alike; for shapes that differ, or in a narrow window, it hid up to 71% of one). A resized window decides again.
// The tiles' shapes at the gallery's own width (app.css: rows of 160 px, 110 on a small screen; 220 for two)
function mosaicTiles(n, w) {
  const row = innerWidth <= 640 ? 110 : 160, two = 220, unit = (w - 12) / 4, tall = 2 * row + 6;
  if (n === 2) return [(w - 6) / 2 / two, (w - 6) / 2 / two];
  if (n === 3) return [(w - 6) * 2 / 3 / tall, (w - 6) / 3 / row, (w - 6) / 3 / row];
  if (n === 4) return [2 * unit / tall, unit / row, unit / row, (2 * unit + 6) / row];
  if (n === 5) return [2 * unit / tall, unit / row, unit / row, unit / row, unit / row];
  return null;
}
function suitsMosaic(figs, gal) {
  const tiles = mosaicTiles(figs.length, gal.clientWidth || ROW_W);
  if (!tiles) return false;
  const cut = figs.map((f, i) => { const s = f.shape || 1.5; return 1 - Math.min(s / tiles[i], tiles[i] / s); });
  return Math.max(...cut) <= 0.42 && cut.reduce((a, b) => a + b, 0) / cut.length <= 0.25;
}
let resized = 0;
addEventListener("resize", () => {
  clearTimeout(resized);
  resized = setTimeout(() => document.querySelectorAll(".answer .gal").forEach(justify), 150);
});
function justify(gal) {
  const figs = [...gal.children];
  if (figs.length < 2) return;
  const mosaic = suitsMosaic(figs, gal);
  gal.classList.toggle("mosaic", mosaic);
  if (mosaic) return;
  const target = figs.length > 5 ? 170 : figs.length > 2 ? 230 : 300;
  figs.forEach(f => f.style.setProperty("--tile", tileOf(f).toFixed(3)));
  const shape = tileOf, sum = r => r.reduce((t, f) => t + shape(f), 0);
  const height = r => (ROW_W - GAP * (r.length - 1)) / sum(r);  // a row drawn the answer's width
  rowsOf(figs, target).forEach((r, i, rows) => {
    const fill = i < rows.length - 1 || height(r) <= target * TALLEST;  // a short last row keeps the rows' height
    const gaps = GAP * (r.length - 1);
    for (const f of r) {
      const share = fill ? shape(f) / sum(r) : shape(f) * target / ROW_W;
      f.style.width = `calc((100% - ${gaps}px - 0.5px) * ${share.toFixed(5)})`;  // half a pixel spare: never wraps on a rounding
    }
  });
}
// The pictures split into rows, in order: of every split, the one whose rows come nearest the height wanted (a dozen
// pictures have 2,048 splits - nothing to a computer); a last row too short to fill the width keeps that height, and
// the room left beside it counts against it. Past a dozen, rows filled one after another.
const TALLEST = 1.6;
function rowsOf(figs, target) {
  const n = figs.length, s = figs.map(tileOf);
  const cost = rows => rows.reduce((c, r, k) => {
    const w = r.reduce((t, i) => t + s[i], 0), h = (ROW_W - GAP * (r.length - 1)) / w;
    if (h <= target * TALLEST) return c + Math.log(h / target) ** 2;
    return c + (k === rows.length - 1 ? 0.2 + 4 * (1 - w * target / ROW_W) ** 2 : 100);
  }, 0);
  let best = null;
  if (n <= 12) {
    for (let mask = 0; mask < 1 << (n - 1); mask++) {
      const rows = [[0]];
      for (let i = 1; i < n; i++) (mask & (1 << (i - 1)) ? rows.push([i]) : rows.at(-1).push(i));
      const c = cost(rows);
      if (!best || c < best.c) best = { rows, c };
    }
  } else {
    const rows = [[]];
    s.forEach((x, i) => {
      const r = rows.at(-1);
      r.push(i);
      if (r.reduce((t, j) => t + s[j], 0) * target + GAP * (r.length - 1) >= ROW_W && i < n - 1) rows.push([]);
    });
    best = { rows };
  }
  return best.rows.map(r => r.map(i => figs[i]));
}

// A list item that starts with a picture: a stop - its picture small at the left, its words beside it
function stop(li) {
  const pic = li.querySelector("[data-piece='picture']");
  if (!pic || pic.closest("li") !== li) return;
  const holder = pic.parentElement;  // the item itself, or its first paragraph (a loose list)
  if (holder !== li && !(holder.tagName === "P" && holder === li.firstElementChild)) return;
  for (let n = holder.firstChild; n && n !== pic; n = n.nextSibling) if (!blank(n)) return;  // it must come first
  pic.className = "pic stop-pic";
  shaped(pic);
  pic.remove();
  while (holder.firstChild && blank(holder.firstChild)) holder.firstChild.remove();
  li.replaceChildren(pic, h("div", { class: "stop-words" }, [...li.childNodes]));
  li.classList.add("stop");
}

/* ═══ Pictures ═══════════════════════════════════════════════════════════ */
function figure(src, alt) {
  const img = h("img", { class: "zoomable", src, alt, loading: "lazy" });
  const fig = h("figure", { class: "pic" }, img, alt ? h("figcaption", {}, alt) : null);
  img.addEventListener("load", drawnLate, { once: true });
  // its own shape, for the frame it is shown in (app.css: beside the words or across the answer, the frame follows
  // it within bounds - 2026-12-08: a wide photo forced into a tall frame lost the front and back of the bike in it)
  img.addEventListener("load", () => {
    if (!img.naturalWidth || !img.naturalHeight) return;
    know(fig, img.naturalWidth, img.naturalHeight);
    // a panorama placed beside the words, found wide only now it has loaded: across the answer, under the title
    if (fig.classList.contains("at-side") && fig.shape > SIDE_MAX) {
      const title = fig.classList.contains("by-title") ? fig.nextElementSibling : null;
      fig.classList.replace("at-side", "at-wide");
      fig.classList.remove("by-title");
      if (title?.classList.contains("title")) (title.nextElementSibling?.classList.contains("sub-line") ? title.nextElementSibling : title).after(fig);
    }
    const gal = fig.parentElement;
    if (gal?.classList.contains("gal")) justify(gal);
  }, { once: true });
  img.addEventListener("error", () => drop(fig), { once: true });  // a picture that doesn't load leaves no gap
  return fig;
}
// Its shape and size, known: the frame follows the shape within bounds (app.css), and past them it shows whole; a small
// picture is never drawn past twice its pixels (2026-12-08: a 160 px picture across the answer, 5.6 times blown up)
const SIDE_MAX = 2;  // wider than 2:1 doesn't sit beside the words
function know(fig, w, h) {
  fig.shape = w / h;
  fig.natw = w;
  fig.style.setProperty("--shape", fig.shape.toFixed(3));
  fig.style.setProperty("--natw", `${w}px`);
  shaped(fig);
}
// the classes that come from its shape, put back whenever its place sets its class again (2026-12-08: a repaint reset
// them, and a tall picture across the answer was cut to a strip after all)
function shaped(fig) {
  if (!fig.shape) return;
  fig.classList.toggle("tall", fig.shape < 1.2);
  fig.classList.toggle("poster", fig.shape < 0.6);
  fig.classList.toggle("pano", fig.shape > 3);
  fig.classList.toggle("small", fig.natw < 360);
}
function drop(el) {
  el.dead = true;
  const holder = el.parentElement;
  el.remove();
  tidy(holder);
}
// A picture of the project, by its path or id: shown once it is found (made this turn: the list is asked again)
function projectFigure(name, alt) {
  const fig = figure("", alt && alt !== name ? alt : "");
  const img = fig.querySelector("img");
  fig.made = true;
  img.removeAttribute("src");
  img.alt = alt || name;
  findItem(name).then(item => {
    if (item?.kind !== "image") { drop(fig); return; }
    if (item.width && item.height) {  // its room kept while it loads, its shape known for its frame
      Object.assign(img, { width: item.width, height: item.height });
      know(fig, item.width, item.height);
    }
    img.src = itemUrl(item.id);
  });
  return fig;
}
let asking = null;
async function findItem(name) {
  const find = () => itemNamed(name);  // its name now, or one it had before a move
  if (find()) return find();
  asking ??= api(`/workspaces/${state.ws.id}/items`).then(items => { state.items = items; }).catch(() => {})
    .finally(() => setTimeout(() => { asking = null; }, 1500));
  await asking;
  return find();
}

/* ═══ Videos ═════════════════════════════════════════════════════════════ */
function video(url, title) {
  const id = YOUTUBE.exec(url)[1];
  const thumb = h("img", { src: imageUrl(`https://i.ytimg.com/vi/${id}/hqdefault.jpg`), alt: "", loading: "lazy" });
  thumb.addEventListener("load", drawnLate, { once: true });
  const pic = h("button", { class: "vpic", type: "button", "aria-label": `Play ${title || "the video"}` }, thumb,
    h("span", { class: "play", html: PLAY }));
  pic.addEventListener("click", () => openViewer(pic, "video", { embed: `https://www.youtube-nocookie.com/embed/${id}`, title }));
  const about = h("p", {});
  const el = h("div", { class: "vid" }, pic, h("div", { class: "vinfo" },
    h("a", { class: "vt", href: url, target: "_blank", rel: "noopener noreferrer" }, title || "Video"), h("div", { class: "vm" }, "YouTube"), about));
  el.about = about;
  return el;
}

/* ═══ The weather ════════════════════════════════════════════════════════ */
function pickWeather(weathers, caption, used) {
  const free = weathers.filter(a => !used.has(a));
  const words = caption.toLowerCase();
  return free.find(a => (a.place || "").split(",")[0].trim().toLowerCase() && words.includes((a.place || "").split(",")[0].trim().toLowerCase())) || free[0];
}
const WX = {
  sun: '<circle cx="12" cy="12" r="4.5" fill="var(--sun)"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4" stroke="var(--sun)" stroke-width="1.6" stroke-linecap="round"/>',
  partly: '<circle cx="9" cy="9" r="4" fill="var(--sun)"/><path d="M8 19h9.5a3.5 3.5 0 0 0 .4-6.98A5 5 0 0 0 8.3 11.6 3.7 3.7 0 0 0 8 19z" fill="var(--muted)"/>',
  cloud: '<path d="M7 18h10a4 4 0 0 0 .5-7.97A5.5 5.5 0 0 0 6.6 11 3.5 3.5 0 0 0 7 18z" fill="var(--muted)"/>',
  rain: '<path d="M7 15h10a3.5 3.5 0 0 0 .4-6.98A5 5 0 0 0 7.3 7.6 3.7 3.7 0 0 0 7 15z" fill="var(--muted)"/><path d="M9 17.5 8 20M13 17.5 12 20M17 17.5 16 20" stroke="var(--rain)" stroke-width="1.6" stroke-linecap="round"/>',
  storm: '<path d="M7 14h10a3.5 3.5 0 0 0 .4-6.98A5 5 0 0 0 7.3 6.6 3.7 3.7 0 0 0 7 14z" fill="var(--muted)"/><path d="m12.5 14-2 4h3l-1.5 3.5" stroke="var(--sun)" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round"/>',
  snow: '<path d="M7 15h10a3.5 3.5 0 0 0 .4-6.98A5 5 0 0 0 7.3 7.6 3.7 3.7 0 0 0 7 15z" fill="var(--muted)"/><circle cx="9" cy="18.5" r="1.1" fill="var(--rain)"/><circle cx="13" cy="20" r="1.1" fill="var(--rain)"/><circle cx="17" cy="18.5" r="1.1" fill="var(--rain)"/>',
  fog: '<path d="M4 9h16M6 13h14M4 17h12" stroke="var(--muted)" stroke-width="1.8" stroke-linecap="round"/>',
  moon: '<path d="M19.5 14.6A8 8 0 1 1 9.4 4.5a6.4 6.4 0 0 0 10.1 10.1z" fill="var(--moon-sky, #e8e4c9)"/>',
  moonpartly: '<path d="M14.5 10.4A5.6 5.6 0 1 1 7.6 3.5a4.5 4.5 0 0 0 6.9 6.9z" fill="var(--moon-sky, #e8e4c9)"/><path d="M8 19h9.5a3.5 3.5 0 0 0 .4-6.98A5 5 0 0 0 8.3 11.6 3.7 3.7 0 0 0 8 19z" fill="var(--muted)"/>',
};
function wxIcon(condition = "", night = false) {
  const c = condition.toLowerCase();
  let key = /thunder|storm/.test(c) ? "storm" : /snow|sleet|ice/.test(c) ? "snow" : /rain|shower|drizzle/.test(c) ? "rain"
    : /fog|mist|haze/.test(c) ? "fog" : /partly|mostly sunny|few|scattered|mainly clear/.test(c) ? "partly" : /cloud|overcast/.test(c) ? "cloud" : "sun";
  if (night && key === "sun") key = "moon";  // a clear night: the moon, not the sun
  else if (night && key === "partly") key = "moonpartly";
  return `<svg viewBox="0 0 24 24" aria-hidden="true">${WX[key]}</svg>`;
}
// night at the place: its local time ("..., 00:36") before 6 or from 19
const isNight = local => { const hour = Number(/(\d{1,2}):\d{2}(?!.*\d{1,2}:\d{2})/.exec(local || "")?.[1]); return hour < 6 || hour >= 19; };
// "Saturday, 05 December 2026, 16:43" -> "Sat 5 Dec, 16:43"
function shortTime(local = "") {
  const [day, date, time] = local.replace(/\s*\(.*\)\s*$/, "").split(", ");
  const [d, month] = (date || "").split(" ");
  return day && month && time ? `${day.slice(0, 3)} ${Number(d)} ${month.slice(0, 3)}, ${time}` : local;
}
// Now on top, then five readings; the air's reading tinted when it is poor; the days below, when asked for
function weatherCard(a) {
  const c = a.current || {}, air = a.air_quality || {};
  const n = v => nf0.format(v);
  const readings = [
    c.feels_like_c != null && ["Feels like", `${n(c.feels_like_c)}°`],
    c.humidity_pct != null && ["Humidity", `${n(c.humidity_pct)}%`],
    c.wind_kmh != null && ["Wind", `${n(c.wind_kmh)} km/h`],
    c.uv_index != null && ["UV", `${n(c.uv_index)}${c.uv ? ` · ${c.uv}` : ""}`],
    air.us_aqi != null && ["Air quality", `${n(air.us_aqi)} · ${air.us_aqi > 100 ? "poor" : air.category || ""}`, air.us_aqi > 100, air.category],
  ].filter(Boolean);
  const el = h("div", { class: "wxc" });
  if (c.temperature_c != null || c.condition) {
    el.append(h("div", { class: "wxc-top" }, h("span", { class: "wxc-ic", html: wxIcon(c.condition, isNight(a.local_time)) }),
      c.temperature_c != null ? h("div", { class: "wxc-t" }, `${n(c.temperature_c)}°`) : null,
      h("div", { class: "wxc-c" }, h("b", {}, c.condition || ""), h("span", {}, [a.place, shortTime(a.local_time)].filter(Boolean).join(" · ")))));
  } else el.append(h("div", { class: "wxc-c" }, h("b", {}, a.place || "Weather"), h("span", {}, shortTime(a.local_time))));
  if (readings.length) {
    el.append(h("div", { class: "wxc-grid" }, readings.map(([label, value, warn, why]) =>
      h("div", { class: warn ? "warn" : null, title: why || null }, h("span", {}, label), h("b", {}, value)))));
  }
  if (a.daily?.length) {
    el.append(h("div", { class: "wx-days" }, a.daily.map(d => h("div", { class: "wx-day" },
      h("span", {}, new Date(`${d.date}T12:00`).toLocaleDateString(undefined, { weekday: "short" })),
      h("span", { html: wxIcon(d.condition) }), h("span", {}, d.condition || ""),
      h("span", { class: "rain" }, d.rain_chance_pct != null ? `${n(d.rain_chance_pct)}%` : ""),
      h("span", { class: "rng", html: d.min_c != null && d.max_c != null ? `${n(d.min_c)}° – <b>${n(d.max_c)}°</b>` : "" })))));
  }
  if (a.warnings?.length) el.append(h("p", { class: "muted" }, a.warnings.join(" ")));
  return el;
}

/* ═══ Charts, pages, files ═══════════════════════════════════════════════ */
// A chart file the answer places (![caption](charts/sales.chart.json)): drawn live there, in the app's theme
// Drawn once the answer is done, where it will stay: a chart's canvas moved on every repaint of a streaming answer lost
// its size and stayed blank (measured 2026-12-06: the Titanic charts) - until then, its place and a quiet line
function chartSpot(name) {
  const spot = h("div", { class: "chart-spot" }, h("div", { class: "piece-wait draw-wait" }, "Drawing the chart…"));
  spot.draw = () => {
    if (spot.drawn) return;
    spot.drawn = true;
    findItem(name).then(async item => {
      if (!item) { drop(spot); return; }
      try {
        const spec = await (await fetch(itemUrl(item.id))).json();
        spot.replaceChildren(chartCard({ type: "chart", ...spec, id: item.id }));
        drawnLate();
      } catch { drop(spot); }
    });
  };
  return spot;
}

const btn = (tag, icon, label, props, on = false) => h(tag, { class: `btn-s${on ? " on" : ""}`, title: label, "aria-label": label, ...props },
  h("span", { class: "btn-ic", html: svg(icon) }), h("span", { class: "btn-lbl" }, label));

// A page the answer places (![caption](game.html)): a big picture of it as it opened (taken when it was tried), then its
// title, Open (it runs in the file panel at a real window's size) and Download
function pageHero(name) {
  const known = itemNamed(name);
  const item = { id: known?.id || name, kind: "file", name: known?.name || name, bytes: known?.bytes };
  const open = () => openItem(item);
  const shot = h("button", { class: "shot", type: "button", title: `Open ${item.name}`, "aria-label": `Open ${item.name}` });
  const pic = h("img", { alt: "", loading: "lazy", src: `${itemUrl(item.id).replace(/\/file$/, "/preview")}?v=${item.bytes ?? ""}` });
  pic.addEventListener("load", drawnLate, { once: true });
  pic.addEventListener("error", () => { pic.remove(); shot.classList.add("none"); shot.innerHTML = svg("globe"); }, { once: true });
  shot.append(pic);
  shot.addEventListener("click", open);
  const title = h("b", {}, item.name), small = h("small", {}, ["Page", item.bytes != null ? fileSize(item.bytes) : null].filter(Boolean).join(" · "));
  fetch(itemUrl(item.id)).then(r => r.ok ? r.text() : "").then(text => {  // its own title, from the page
    const named = /<title[^>]*>([^<]{1,80})<\/title>/i.exec(text)?.[1]?.trim();
    if (named) { title.textContent = named; title.title = item.name; }
  }).catch(() => {});
  const hero = h("div", { class: "page-hero" }, shot, h("div", { class: "bar" }, fileTile(item.name), h("div", { class: "what" }, title, small),
    h("div", { class: "acts" }, btn("button", "play", "Open", { type: "button", onclick: open }, true),  // one group: they wrap together
      btn("a", "download", "Download", { href: itemUrl(item.id), download: item.name }))));
  if (!known) findItem(name).then(found => { if (!found && state.items) goneCard(hero, small); });
  return hero;
}
// A file an older answer placed that the project no longer has (deleted, or moved and not followed): its card stays,
// greyed, and says so - nothing opens or downloads (2026-12-07: a click opened an error)
function goneCard(card, line) {
  card.classList.add("gone");
  card.querySelectorAll("button, a").forEach(el => { if (!el.closest(".what")) el.remove(); });
  line.textContent = "Not in this project now";
}

const KINDS = { py: "Python", js: "JavaScript", ts: "TypeScript", csv: "Table", tsv: "Table", xlsx: "Spreadsheet", xls: "Spreadsheet",
  pdf: "PDF", docx: "Word document", md: "Text", txt: "Text", json: "JSON", sql: "SQL", ipynb: "Notebook", zip: "Archive" };
const extOf = name => (/\.([a-z0-9]+)$/i.exec(name || "")?.[1] || "").toLowerCase();
// A file the answer places on a line of its own ([report.pdf](report.pdf)): its card - icon, name, kind and size, and
// what can be done with it (a program runs here)
function fileRow(name) {
  const row = h("div", { class: "file-row" });
  const fill = known => {
    const item = { id: known?.id || name, kind: known?.kind || "file", name: known?.name || name, bytes: known?.bytes };
    const acts = h("div", { class: "acts" });
    if (/\.py$/i.test(item.name)) {
      acts.append(btn("button", "play", "Run", { type: "button", onclick: () => {
        row.querySelector(".console")?.close();  // the run before: stopped and let go (not left as a pill)
        below.append(consoleEl(item, { openFile: f => openItem({ id: f.id, name: f.path, kind: madeKind(f) }),
          onFix: text => hooks.submit(text) }));
      } }, true));
    }
    if (canView(item)) acts.append(btn("button", "eye", "Open", { type: "button", onclick: () => openItem(item) }));
    acts.append(btn("a", "download", "Download", { href: itemUrl(item.id), download: item.name }));
    const below = h("div", { class: "below" });
    row.replaceChildren(h("div", { class: "file-top" }, fileTile(item.name), h("div", { class: "what" }, h("b", {}, item.name),
      h("small", {}, [KINDS[extOf(item.name)] || extOf(item.name).toUpperCase() || "File", item.bytes != null ? fileSize(item.bytes) : null].filter(Boolean).join(" · "))), acts), below);
  };
  fill(null);
  findItem(name).then(item => { if (item) fill(item); else if (state.items) goneCard(row, row.querySelector(".what small")); });
  return row;
}

// Links to the workspace's files: a link on a line of its own is the file's card; in words, a badge before its name.
// Either opens the file in the panel.
function links(root, take) {
  for (const a of [...root.querySelectorAll("a[href]")]) {
    let href = a.getAttribute("href") || "";
    try { href = decodeURI(href); } catch {}
    if (/^(?:[a-z][a-z0-9+.-]*:|\/|#)/i.test(href) || a.closest(".file-row, .page-hero, .vid")) continue;
    const p = a.parentElement;
    if (p?.tagName === "P" && !p.closest("li, td, th") && [...p.childNodes].every(n => n === a || blank(n))) {
      const kind = /\.html?$/i.test(href) ? "page" : "file";
      const piece = take(`${kind}|${href}|`, () => kind === "page" ? pageHero(href) : fileRow(href));
      if (piece) { piece.dataset.piece = kind; p.replaceWith(piece); }
      continue;
    }
    a.addEventListener("click", async e => {
      e.preventDefault();  // a project's file, never the page's own address
      const item = await findItem(href);
      if (item) openItem(item);
      else toast(`${href} is not in this project now`);
    });
    if (!a.parentElement?.classList.contains("inline-file")) {
      const wrap = h("span", { class: "inline-file" });
      a.replaceWith(wrap);
      wrap.append(fileTag(href), a);
    }
  }
}
