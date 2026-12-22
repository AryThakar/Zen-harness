// SPDX-License-Identifier: Apache-2.0
// The project's files: the Files & data panel (everything in the project), the file panel beside the chat
// (code like an editor, Markdown as a page, text, tables as a grid, HTML running in a sealed frame - a page or
// game the coder made can be played - PDFs in the browser's viewer), the sandbox in it (a text file edited
// and saved by the user, a Python file run with typed input, its output and the files it made shown below)
// and uploads (drop, paste or pick), each showing its progress.

import { api, itemUrl, KEYS, pngUrl, rowsUrl, send, state, textOf, uploadFile } from "./api.js";
import { chartCard } from "./charts.js";
import { consoleEl, consoles, onConsoles } from "./console.js";
import { diffView } from "./diff.js";
import { isPinned, togglePin } from "./pins.js";
import { openViewer, viewerOpen } from "./viewer.js";
import { $, confirmDialog, count, ext, escapeHtml, fileSize, fileTile, h, isPicture, load, markdown, noteTile, plural, polish, save, svg, codeBlocks, copyText, toast } from "./util.js";
import { pdfView } from "./pdf.js";

export const hooks = { thread: null, stick: () => {}, loadItems: async () => {}, submit: () => {}, hideHello: () => {}, updateComposer: () => {} };

/* ═══ What a file is, and whether it can be viewed here ═════════════════ */
const CODE = { py: "python", js: "javascript", mjs: "javascript", ts: "typescript", sql: "sql", json: "json", css: "css", sh: "bash",
  ps1: "powershell", yaml: "yaml", yml: "yaml", toml: "ini", ini: "ini", xml: "xml", r: "r", java: "java", c: "c", cpp: "cpp", h: "c",
  go: "go", rs: "rust", rb: "ruby", ipynb: "json" };
const TEXT = new Set(["txt", "log", "csv", "tsv", "rst", "tex"]);
const VIDEO = new Set(["mp4", "webm", "mov", "m4v", "ogv"]);
const LANG = { python: "Python", javascript: "JavaScript", typescript: "TypeScript", sql: "SQL", json: "JSON", css: "CSS", bash: "Shell",
  powershell: "PowerShell", yaml: "YAML", ini: "TOML", xml: "XML", r: "R", java: "Java", c: "C", cpp: "C++", go: "Go", rust: "Rust", ruby: "Ruby",
  markdown: "Markdown", plaintext: "Plain text" };
const DOT = { python: "#3b7ddd", javascript: "#e5c07b", typescript: "#3b7ddd", sql: "#c678dd", json: "#d19a66", markdown: "#8e8e8e", plaintext: "#8e8e8e", xml: "#e8784a" };
function shape(item) {
  if (item.kind === "table") return "table";
  if (/\.chart\.json$/i.test(item.name || "")) return "chart";
  if (item.kind === "image") return "image";
  const e = ext(item.name || item.id);
  if (CODE[e]) return "code";
  if (e === "md" || e === "markdown") return "md";
  if (e === "html" || e === "htm") return "html";
  if (e === "pdf") return "pdf";
  if (VIDEO.has(e)) return "video";
  if (TEXT.has(e)) return "text";
  return null;
}
export const canView = item => !!shape(item);
const LIMIT = 4 << 20;  // larger text files are downloaded, not shown
// An HTML file runs - its scripts, styles and inline pictures - in a frame sealed two ways: the sandbox gives it
// an origin of its own (no access to this app, its storage or its API), and this policy, read before anything
// in the file, lets it load nothing from anywhere (no network, no other pages).
const SEALED = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; ` +
  `script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; ` +
  `font-src data:; connect-src 'none'; form-action 'none'; frame-src 'none'">`;

// The page around the HTML a model writes: the head, a base style and Zen's own colours as CSS variables - so the
// model writes only what is on the page (its HTML, <style> and <script>) and it looks like Zen in either theme. A
// whole document keeps its own head, the base first so its own styles win. (The contract, for the model: the write
// tool's description in harness/tools/registry.py.)
const TOKENS = { bg: "--surface", ink: "--ink", muted: "--muted", line: "--line", accent: "--accent", "on-accent": "--on-accent",
  green: "--k-green", blue: "--k-blue", red: "--k-red", orange: "--k-orange", yellow: "--k-yellow", purple: "--k-purple" };
// store: the page's own storage, from before (the sealed frame has none - localStorage threw, and a 2048 game was
// edited twice to catch it, measured 2026-10-17): its localStorage stands in, kept by this app for that file
const pageStore = store => `zen.page.${store}`;
function zenHead(store) {
  const css = getComputedStyle(document.documentElement);
  const vars = Object.entries(TOKENS).map(([k, v]) => `--zen-${k}:${css.getPropertyValue(v).trim()}`).join(";");
  const scheme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
  let saved = "{}";
  try { const raw = store && localStorage.getItem(pageStore(store)); if (raw && JSON.parse(raw)) saved = raw; } catch {}
  return `<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">` +
    `<style>:root{${vars};color-scheme:${scheme};scrollbar-width:thin;scrollbar-color:rgba(127,127,127,.4) transparent}` +
    `*,*::before,*::after{box-sizing:border-box}::-webkit-scrollbar{width:10px;height:10px}` +
    `::-webkit-scrollbar-track{background:transparent}::-webkit-scrollbar-thumb{background:rgba(127,127,127,.4);` +
    `border-radius:8px;border:2px solid transparent;background-clip:padding-box}` +
    `html,body{margin:0}body{background:var(--zen-bg);color:var(--zen-ink);` +
    `font:16px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif}img,video{max-width:100%;height:auto}` +
    `button,input,select,textarea{font:inherit}html{touch-action:pan-x pan-y}</style>` +
    // a pinch over the page (Ctrl + wheel, or two fingers on a touch screen) doesn't zoom the whole app around it
    `<script>addEventListener("wheel",e=>{if(e.ctrlKey)e.preventDefault()},{passive:false})</script>` +
    `<script>(()=>{try{localStorage.length;return}catch(e){}const d=Object.assign(Object.create(null),` +
    `${saved.replace(/</g, "\\u003c")}),keep=()=>parent.postMessage({zenStore:{...d}},"*"),` +
    `s={getItem:k=>k in d?d[k]:null,setItem:(k,v)=>{d[k]=String(v);keep()},removeItem:k=>{delete d[k];keep()},` +
    `clear:()=>{for(const k in d)delete d[k];keep()},key:i=>Object.keys(d)[i]??null,get length(){return Object.keys(d).length}};` +
    `try{Object.defineProperty(window,"localStorage",{value:s,configurable:true})}catch(e){}})()</script>`;
}
function pageOf(text, store = null) {
  const head = zenHead(store);
  if (/<head[\s>]/i.test(text)) return text.replace(/<head(\s[^>]*)?>/i, m => m + head);
  if (/<html[\s>]/i.test(text)) return text.replace(/<html(\s[^>]*)?>/i, m => `${m}<head>${head}</head>`);
  return `<html><head>${head}</head><body>${text}</body></html>`;
}
// The narrowest a page is laid out: in a narrower card it is shown scaled down, whole - never cut (measured: a cup
// game's side cups cut off in a 419 px chat)
const DESIGN_W = 720;

// An HTML file running in the sealed frame, with a full-screen button (the file panel); store: whose page storage
// it keeps (zenHead)
function htmlFrame(text, title, store = null) {
  const frame = h("iframe", { class: "html-view", sandbox: "allow-scripts allow-modals allow-pointer-lock",
    srcdoc: SEALED + pageOf(text, store), title: title || "HTML preview" });
  const full = h("button", { class: "frame-full", type: "button", title: "Full screen", "aria-label": `Show ${title || "the page"} full screen`,
    html: svg("expand") });
  const wrap = h("div", { class: "html-frame" }, frame, full);
  const fit = () => {
    const w = wrap.clientWidth, ht = wrap.clientHeight, s = Math.min(1, w / DESIGN_W);
    if (!w || !ht) return;
    Object.assign(frame.style, s < 1 ? { width: `${w / s}px`, height: `${ht / s}px`, transform: `scale(${s})` }
      : { width: "", height: "", transform: "" });
  };
  new ResizeObserver(fit).observe(wrap);
  // what the page keeps in its storage, kept here for it (until its frame is gone)
  if (store) addEventListener("message", function kept(e) {
    if (!wrap.isConnected && wrap.dataset.shown) return removeEventListener("message", kept);
    if (wrap.isConnected) wrap.dataset.shown = "1";
    if (e.source !== frame.contentWindow || !e.data?.zenStore) return;
    const kept = JSON.stringify(e.data.zenStore);  // past the limit the last whole one stays: a cut one couldn't be read
    if (kept.length <= 200_000) try { localStorage.setItem(pageStore(store), kept); } catch {}
  });
  // Where the browser refuses full screen (an embedded browser: "Permissions check failed"), the page fills the
  // window instead; the button or Esc puts it back
  const fill = on => {
    wrap.classList.toggle("max", on);
    full.innerHTML = svg(on ? "cross" : "expand");
    full.setAttribute("aria-label", on ? "Back to the chat" : `Show ${title || "the page"} full screen`);
    if (on) addEventListener("keydown", esc); else removeEventListener("keydown", esc);
  };
  const esc = e => { if (e.key === "Escape") fill(false); };
  full.addEventListener("click", () => {
    if (wrap.classList.contains("max")) return fill(false);
    frame.requestFullscreen?.()?.catch(() => {});  // granted, refused, or neither (measured): filled unless granted
    setTimeout(() => { if (!document.fullscreenElement) fill(true); }, 300);
  });
  return wrap;
}

/* ═══ The file panel ════════════════════════════════════════════════════ */
const fv = { item: null, mode: "preview", text: null, table: null, blob: null, editing: false, draft: "", output: null, versions: [],
  stamp: null, notice: null, gone: false, pick: null, read: new Map(), verShow: "changes" };  // stamp: the file's time when shown;
// notice: a line over it; read: the versions' texts read so far (a version never changes)
export const fileOpen = () => document.body.classList.contains("viewing");
// The sandbox: a text file the user can change and save, and a Python file they can run
const editable = item => item?.kind === "file" && ["code", "text", "md", "html"].includes(shape(item));
const runnable = item => item?.kind === "file" && ext(item.name) === "py";
const dirty = () => fv.editing && fv.draft !== fv.text;
export const unsaved = () => dirty() ? fv.item.name : null;  // the open file's name, while it has edits not saved
const keepOrDrop = async () => !dirty() || await confirmDialog("Discard your changes?", `${fv.item.name} has changes that aren't saved.`, "Discard");

// A file of the project by the name an answer gave it: its path, its name, or a name it had before a move
export function itemNamed(name) {
  const want = String(name || "").toLowerCase(), items = state.items || [];
  return items.find(i => i.id === name) || items.find(i => (i.name || "").toLowerCase() === want)
    || items.find(i => (i.was || []).some(w => w.toLowerCase() === want));
}

// keep: the same file again, as it is now (it changed while open) - its mode, editing and place stay, no "Loading…"
export async function openItem(item, from, { page = null, keep = false } = {}) {  // page: where a PDF opens (a source tag's)
  const kind = shape(item);
  if (!keep && kind !== "image" && kind !== "video" && fileOpen() && !await keepOrDrop()) return;
  if (kind === "video") return openViewer(from || null, "video", { src: itemUrl(item.id), name: item.name, title: item.name });
  if (kind === "image") {  // pictures open in the viewer
    const img = from?.tagName === "IMG" ? from : Object.assign(new Image(), { src: itemUrl(item.id), alt: item.name || item.id });
    if (!from) { await img.decode().catch(() => {}); }
    return openViewer(img, "image");
  }
  if (!kind) { location.href = itemUrl(item.id); return; }
  // opened from the files list: its close is a way back to that list, not out to the chat (2026-12-06)
  const fromDrawer = drawerOpen();
  closeDrawer();
  fv.fromDrawer = fromDrawer;
  const close = $("#fvClose");
  close.innerHTML = fromDrawer ? BACK : CROSS;
  close.title = fromDrawer ? "Back to the files (Esc)" : "Close (Esc)";
  close.setAttribute("aria-label", fromDrawer ? "Back to the files" : "Close the file");
  const was = keep ? { mode: fv.mode, editing: fv.editing && !dirty(), output: fv.output, scroll: $("#fvBody").scrollTop } : null;
  fv.item = item; fv.mode = was?.mode || "preview"; fv.text = fv.table = null; fv.editing = false;  // fv.output: the dock's console stays
  fv.versions = []; fv.notice = null; fv.gone = false; fv.pick = null;
  if (!keep) fv.read = new Map();
  fv.stamp = (state.items || []).find(i => i.id === item.id)?.updated_at ?? item.updated_at ?? null;
  fv.page = page;
  if (fv.blob) { URL.revokeObjectURL(fv.blob); fv.blob = null; }
  const name = item.name || item.title || item.id;
  const icon = fileTile(item.kind === "table" ? `${name}.csv`.replace(/\.csv\.csv$/, ".csv") : name);
  $("#fvIcon").replaceWith(Object.assign(icon, { id: "fvIcon" }));
  $("#fvName").textContent = name;
  $("#fvDelete").hidden = !!item.memory;  // agent.md is the project's memory: its text is cleared, not the file
  $("#fvDownload").hidden = false;
  if (!keep) {
    $("#fvMeta").textContent = "Loading…";
    $("#fvModes").hidden = !(kind === "md" || kind === "html");
    $("#fvActions").hidden = true;
    $("#fvVersions").hidden = true;
    $("#fvBody").replaceChildren(h("p", { class: "muted", style: "padding:20px" }, "Loading…"));
    $("#fvStatus").replaceChildren();
    $("#fvTabs").hidden = true;
  }
  document.body.classList.add("viewing");
  if (!keep) consoleFor(item);  // the dock shows this file's console, if it has one - never another file's
  runsChanged();  // the dock's console is in sight again
  try {
    if (kind === "table") {
      fv.table = await api(rowsUrl(item.id));
    } else if (kind === "chart") {
      fv.chart = await (await fetch(itemUrl(item.id))).json();
    } else {
      const r = await fetch(kind === "pdf" ? itemUrl(item.id) : textOf(itemUrl(item.id)));
      if (!r.ok) throw new Error("Couldn't open the file");
      if (kind === "pdf") fv.blob = URL.createObjectURL(new Blob([await r.arrayBuffer()], { type: "application/pdf" }));
      else {
        const size = Number(r.headers.get("content-length")) || item.bytes || 0;
        if (size > LIMIT) throw new Error(`It's ${fileSize(size)}: download it to read it`);
        fv.text = await r.text();
      }
    }
  } catch (e) {
    $("#fvBody").replaceChildren(h("p", { class: "muted", style: "padding:20px" }, e.message));
    $("#fvMeta").textContent = whose(item);
    return;
  }
  if (fv.item !== item) return;  // another file was opened meanwhile
  const bytes = fv.text != null ? new Blob([fv.text]).size : item.bytes;
  $("#fvMeta").textContent = [whose(item), bytes ? fileSize(bytes) : null].filter(Boolean).join(" · ");  // the rest: the status line
  download(item);
  await loadVersions(item);
  if (fv.item !== item) return;
  $("#fvActions").hidden = !editable(item);
  if (was?.editing && editable(item)) { fv.editing = true; fv.draft = fv.text ?? ""; }
  show();
  if (was) $("#fvBody").scrollTop = was.scroll;
}

// The Download button: the file itself (a table: its CSV or Excel file, every row; a chart: its picture), or in
// Versions the version shown
function download(item, version = null) {
  const link = $("#fvDownload"), kind = shape(item), base = (item.name || "").split("/").pop() || item.id;
  link.href = version ? versionUrl(item.id, version) : kind === "chart" ? pngUrl(item.id) : itemUrl(item.id);
  link.download = kind === "chart" && !version ? base.replace(/\.chart\.json$/i, ".png") : base;
  link.title = version ? "Download this version" : "Download";
  link.setAttribute("aria-label", version ? "Download this version" : "Download the file");
}

// The file's earlier versions, as they are now (after a save, a restore, a change by Zen) - the count on its name line;
// the newest is read ahead, so Versions opens on it at once
async function loadVersions(item = fv.item) {
  const got = await api(`/workspaces/${state.ws.id}/items/${encodeURIComponent(item.id)}/versions`).catch(() => null);
  if (!got || fv.item !== item) return;
  fv.versions = got;
  if (fv.mode === "versions" && !got.length) fv.mode = "preview";
  versionsButton();
  if (got[0]) readVersion(item, got[0]);
}
const READ_AHEAD = 512 << 10;  // a version this big or smaller is read before it is asked for
async function readVersion(item, v, ahead = true) {
  const key = v.version;
  if (fv.read.has(key)) return fv.read.get(key);
  if (!versionTextual(item) || (ahead && v.bytes > READ_AHEAD)) return null;
  const r = await fetch(textOf(versionUrl(item.id, key))).catch(() => null);
  const text = r?.ok ? await r.text() : null;
  if (text != null && fv.item === item) fv.read.set(key, text);
  return text;
}
const versionTextual = item => TEXTUAL.has(shape(item)) || /\.(csv|tsv|json)$/i.test(item.name || "");
function versionsButton() {
  const b = $("#fvVersions"), n = fv.versions.length;
  b.hidden = !n || fv.gone;
  b.classList.toggle("on", fv.mode === "versions");
  b.querySelector(".n").textContent = n;
  b.title = fv.mode === "versions" ? "Back to the file" : `${plural(n, "earlier version")} - see them, restore one`;
  b.setAttribute("aria-label", b.title);
}

// The open file changed while it was shown - Zen wrote or edited it, a program changed it, it was moved or deleted
// (app.js calls this whenever the files are loaded again: after a step that changed files, at a turn's end). It shows
// what is there now; over the user's own unsaved edits it asks first; moved, it follows; deleted, it says so.
let checking = null;
export function refreshOpen() {
  if (!fileOpen() || !fv.item || fv.gone) return Promise.resolve();
  checking ??= recheck().finally(() => { checking = null; });
  return checking;
}
async function recheck() {
  const was = fv.item, items = state.items || [];
  const now = items.find(i => i.id === was.id) || items.find(i => (i.was || []).includes(was.id));
  if (!now) {  // deleted (with its versions), or moved somewhere this list can't tell
    fv.gone = true;
    fv.notice = noticeEl("This file is no longer in the project: it was deleted or moved. What it held is shown as it was.");
    $("#fvActions").hidden = $("#fvDownload").hidden = $("#fvDelete").hidden = true;
    show();
    return;
  }
  if (now.id !== was.id) {  // moved: the same file under its new name
    if (dirty()) {  // the edits go on - and save to its new place
      fv.item = { ...was, ...now };
      $("#fvName").textContent = now.name;
      fv.notice = noticeEl(`Zen moved this file to ${now.name}: your changes will be saved there.`);
      show();
      return;
    }
    return openItem(now, null, { keep: true });
  }
  if (now.updated_at && now.updated_at === fv.stamp) return;
  fv.stamp = now.updated_at;
  if (fv.text != null) {  // a text: what it holds now - unchanged (the user's own save) is left as it is
    const r = await fetch(textOf(itemUrl(was.id))).catch(() => null);
    const text = r?.ok ? await r.text() : null;
    if (text == null || fv.item !== was || text === fv.text) return loadVersions(was);
    if (dirty()) {
      fv.notice = noticeEl("Zen changed this file while you were editing it.",
        ["Show Zen's version", () => { fv.editing = false; openItem(now, null, { keep: true }); }],
        ["Keep mine", () => { fv.notice = null; show(); }]);
      loadVersions(was);
      show();
      return;
    }
  }
  await openItem(now, null, { keep: true });
  if (fv.item !== now) return;
  const meta = $("#fvMeta"), plain = meta.textContent;
  meta.textContent = `${plain} · just changed`;
  setTimeout(() => { if (fv.item === now && meta.textContent.endsWith("just changed")) meta.textContent = plain; }, 8000);
}
// A line over the file: what happened to it, and what can be done (buttons: [label, action])
const noticeEl = (text, ...acts) => h("div", { class: "fv-notice", role: "status" }, h("span", {}, text),
  acts.length ? h("div", { class: "acts" }, acts.map(([label, act]) => h("button", { class: "btn-s", type: "button", onclick: act }, label))) : null);

// The user deletes a file themselves (before, only asking Zen could), after saying yes
async function deleteOpen() {
  const item = fv.item;
  if (!item || !await confirmDialog(`Delete ${item.name}?`, "It is removed from the project with its earlier versions, "
      + "and Zen can no longer find it. This can't be undone.", "Delete")) return;
  try { await api(`/workspaces/${state.ws.id}/items/${encodeURIComponent(item.id)}`, { method: "DELETE" }); }
  catch (e) { toast(e.message, true); return; }
  closeFile();
  toast(`Deleted ${item.name}`);
  await hooks.loadItems();
}

function show() {
  const item = fv.item, kind = shape(item), body = $("#fvBody");
  const lang = kind === "code" ? CODE[ext(item.name)] : kind === "md" ? "markdown" : kind === "html" ? "xml" : "plaintext";
  const source = fv.editing || kind === "code" || kind === "text" || (fv.mode === "source" && (kind === "md" || kind === "html"));
  const versions = fv.mode === "versions" && !fv.editing && fv.versions.length > 0;
  document.querySelectorAll("#fvModes button").forEach(b => b.classList.toggle("on", b.dataset.mode === fv.mode));
  $("#fvModes").hidden = fv.editing || versions || !(kind === "md" || kind === "html");
  // in Versions the buttons act on the version shown - Copy, Download, Back; Edit, Run and Delete are the current file's
  $("#fvActions").hidden = !versions && (!editable(item) || fv.gone);
  $("#fvBack").hidden = !versions;
  $("#fvDelete").hidden = versions || fv.gone || !!item.memory;
  if (!versions && !fv.gone) download(item);
  $("#fvEdit").textContent = fv.editing ? "Done" : "Edit";
  $("#fvEdit").title = fv.editing ? "Back to the view" : "Change this file here";
  $("#fvSave").hidden = !fv.editing;
  $("#fvSave").disabled = !dirty();
  $("#fvRun").hidden = !runnable(item) || versions;
  $("#fvTabs").hidden = !source || versions;
  $("#fvEdit").hidden = fv.gone || versions;
  versionsButton();
  $("#fvTabName").textContent = item.name || item.title || item.id;
  $("#fvDot").style.background = DOT[lang] || "#8e8e8e";
  body.replaceChildren();
  body.scrollTop = 0;
  let status;
  if (fv.notice) body.append(fv.notice);
  if (versions) {
    body.append(versionsPane(item));
    status = ["Versions", plural(fv.versions.length, "earlier version")];  // each as it was until it changed; the last 10
  } else if (kind === "table") {
    const t = fv.table;
    body.append(gridView(t.columns, t.rows));
    status = [t.sheets ? `Sheet “${t.sheets[0]}”, the first of ${t.sheets.length}` : "Table", `${count(t.total_rows)} row${t.total_rows === 1 ? "" : "s"}`, plural(t.columns.length, "column"), t.rows.length < t.total_rows ? `first ${count(t.rows.length)} shown` : null];
  } else if (kind === "chart") {
    body.append(h("div", { class: "chart-view" }, chartCard({ type: "chart", ...fv.chart, id: item.id })));
    status = ["Chart", fv.chart.chart, "drawn live"];
  } else if (kind === "pdf") {  // drawn in the app's colours (pdf.js); the page in view on the status line
    body.append(pdfView(fv.blob, { page: fv.page, name: item.name, onPage: (n, of) => {
      const first = $("#fvStatus").firstElementChild;
      if (first && fv.item === item) first.textContent = `PDF · page ${n} of ${of}`;
    } }));
    status = ["PDF"];
  } else if (fv.editing) {
    body.append(editPane());
    status = [LANG[lang], plural(fv.draft.replace(/\n$/, "").split("\n").length, "line"), dirty() ? "not saved" : "saved"];
  } else if (source) {
    body.append(editorView(fv.text, lang));
    status = [LANG[lang], plural(fv.text.replace(/\n$/, "").split("\n").length, "line"), fileSize(new Blob([fv.text]).size), "UTF-8"];
  } else if (kind === "md") {
    const page = h("div", { class: "md-view", html: markdown(fv.text) });
    polish(page);
    codeBlocks(page);
    body.append(page);
    status = ["Markdown", "preview"];
  } else {
    body.append(htmlFrame(fv.text, item.name, `${state.ws.id}:${item.id}`));
    status = ["HTML", "runs here", "no network"];
  }
  const mode = versions ? "Restore can be undone" : fv.editing ? "Editing" : editable(item) && !fv.gone ? "Edit to change it" : "View only";
  $("#fvStatus").innerHTML = status.filter(Boolean).map(s => `<span>${escapeHtml(s)}</span>`).join("") + `<span>${mode}</span>`;
  fitHead();
}

// The file's name keeps room to be read: when the bar can't hold it (NAME_MIN at least) beside everything else on one
// line, Preview/Source and the actions go to a second line. Measured, not a fixed width: it holds whatever buttons
// show (Run, Save, Back) and, in the Windows app, the window's own buttons beside them (2026-12-08: a panel 560-700px
// wide there squeezed the name to nothing - the bar wrapped only under 560px)
const NAME_MIN = 140;
function fitHead() {
  const head = document.querySelector(".fv-head");
  if (!head || !fileOpen()) return;
  head.classList.remove("two-rows");  // measured as one row, whichever it shows now (two rows move the window's room)
  const cs = getComputedStyle(head), gap = parseFloat(cs.columnGap) || 0;
  const shown = [...head.children].filter(el => !el.hidden && getComputedStyle(el).display !== "none");
  const beside = shown.filter(el => !el.classList.contains("fv-title")).reduce((sum, el) => sum + el.getBoundingClientRect().width, 0);
  const need = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + NAME_MIN + beside + gap * (shown.length - 1);
  head.classList.toggle("two-rows", head.clientWidth < need);
}
new ResizeObserver(() => fitHead()).observe(document.querySelector(".fv-inner"));

// Who brought the file, as its meta line says it (keys stay inside the app)
const whose = item => item.by === "user" ? "Yours" : "Made by Zen";

// Versions (the clock on the file's name line): its earlier versions, newest first - each kept when the file changed,
// the last 10 - and the one picked, as it was, below them (a text's words; other files download); Restore brings it
// back and keeps the current one as a version too
const versionUrl = (id, v) => `${itemUrl(id).replace(/\/file$/, "")}/versions/${encodeURIComponent(v)}`;
const TEXTUAL = new Set(["code", "text", "md", "html"]);
// (2026-12-07: each pick swapped in "Loading…" and then the text - the panel jumped twice a click)
function versionsPane(item) {
  const when = s => { const d = new Date(s); return Number.isNaN(d.getTime()) ? s : d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); };
  const kind = shape(item), textual = versionTextual(item);
  const lang = kind === "code" ? CODE[ext(item.name)] : kind === "md" ? "markdown" : kind === "html" ? "xml" : "plaintext";
  const view = h("div", { class: "ver-view" });
  const list = h("div", { class: "ver-list", role: "listbox", "aria-label": "Earlier versions" });
  const draw = text => view.replaceChildren(text == null ? h("p", { class: "muted ver-none" }, "Couldn't read this version.") : editorView(text, lang));
  // Changes: what the change at that time did - this version against the next one (the file as it is now, for the
  // newest), removed lines red, added green, as git shows them; Whole version: the file as it was
  const said = h("span", { class: "ver-said" });
  const modes = [["changes", "Changes"], ["file", "Whole version"]].map(([m, label]) => {
    const b = h("button", { type: "button", "data-m": m }, label);
    b.addEventListener("click", () => { fv.verShow = m; if (shown) pick(shown); });
    return b;
  });
  const bar = h("div", { class: "ver-bar" }, h("div", { class: "ver-seg", role: "group", "aria-label": "Show" }, modes), said);
  const after = v => { const i = fv.versions.indexOf(v); return i > 0 ? fv.versions[i - 1] : null; };  // null: the file now
  const now = () => fv.text != null ? Promise.resolve(fv.text)
    : fetch(textOf(itemUrl(item.id))).then(r => r.ok ? r.text() : null).catch(() => null);
  const render = (v, text, next) => {
    if (text == null) { said.textContent = ""; draw(null); return; }
    if (fv.verShow === "changes" && next != null) {
      const d = diffView(text, next);
      if (d.el) {
        said.replaceChildren(`Changed ${when(v.saved)} `, h("b", { class: "add" }, `+${d.added}`), " ", h("b", { class: "del" }, `−${d.removed}`));
        view.replaceChildren(d.el);
        return;
      }
      said.textContent = "Too many changes to show line by line: the whole version";
    } else said.textContent = `As it was until ${when(v.saved)}`;
    draw(text);
  };
  let shown = null;
  const pick = v => {
    shown = v;
    fv.pick = v.version;
    for (const row of list.children) row.classList.toggle("on", row.dataset.v === v.version);
    for (const b of modes) b.classList.toggle("on", b.dataset.m === fv.verShow);
    download(item, v.version);
    bar.hidden = !textual;
    if (!textual) {
      view.replaceChildren(h("p", { class: "muted ver-none" }, "No preview for this kind of file: ",
        h("a", { href: versionUrl(item.id, v.version), download: item.name.split("/").pop() }, "download this version")));
      return;
    }
    const changes = fv.verShow === "changes", next = after(v);
    const nextText = !changes ? null : next ? fv.read.get(next.version) : fv.text;
    if (fv.read.has(v.version) && (!changes || nextText != null)) { render(v, fv.read.get(v.version), nextText); return; }  // at once, no jump
    view.classList.add("reading");  // the one shown stays, dimmed, till this one is read
    Promise.all([readVersion(item, v, false), !changes ? null : next ? readVersion(item, next, false) : now()]).then(([text, then]) => {
      if (fv.pick !== v.version || !view.isConnected) return;
      view.classList.remove("reading");
      render(v, text, then);
    });
  };
  // the file as it is now heads the list, so the rows under it read as what came before - none of them is the current
  // file; one that holds exactly what it holds now says so instead of offering a Restore that would change nothing
  // (2026-12-08: the newest earlier version looked like the latest, and after a restore its twin still said Restore)
  const cur = (state.items || []).find(i => i.id === item.id) || item;  // as the list has it now (after a save, a restore)
  list.append(h("div", { class: "ver-row ver-now", role: "presentation" },
    h("span", { class: "ver-when" }, "Now ", h("span", { class: "muted" }, cur.updated_at ? `· since ${when(cur.updated_at)}` : "")),
    h("span", { class: "muted" }, cur.bytes != null ? fileSize(cur.bytes) : ""), h("span", { class: "ver-tag" }, "Current")));  // three cells, as every row
  for (const v of fv.versions) {
    const row = h("div", { class: "ver-row", role: "option", tabindex: "0", "data-v": v.version },
      h("span", { class: "ver-when" }, h("span", { class: "muted" }, "until "), when(v.saved)), h("span", { class: "muted" }, fileSize(v.bytes)),
      v.same ? h("span", { class: "ver-tag" }, "Same as now")
        : h("button", { class: "btn-s", type: "button", onclick: e => { e.stopPropagation(); restore(item, v); } }, "Restore"));
    row.addEventListener("click", () => pick(v));
    row.addEventListener("pointerenter", () => { readVersion(item, v); if (after(v)) readVersion(item, after(v)); });  // read ahead: likely the next pick
    row.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(v); } });
    list.append(row);
  }
  pick(fv.versions.find(v => v.version === fv.pick) || fv.versions[0]);
  return h("div", { class: "versions-pane" }, list, bar, view);
}

async function restore(item, v) {
  if (!await confirmDialog(`Restore this version of ${item.name}?`, "The current version is kept as well, so you can come back to it.", "Restore")) return;
  try { await send("POST", `/workspaces/${state.ws.id}/items/${encodeURIComponent(item.id)}/restore`, { version: v.version }); }
  catch (e) { toast(`Couldn't restore: ${e.message}`, true); return; }
  toast(`Restored ${item.name}`);
  fv.mode = "preview";
  await hooks.loadItems();
  openItem(state.items.find(i => i.id === item.id) || item, null, { keep: true });
}

// Editing: the file's text in a plain editor (Tab indents, Ctrl+S saves); a Python file's console stays below
function editPane() {
  const area = h("textarea", { class: "edit-area", spellcheck: "false", autocapitalize: "off", "aria-label": `Edit ${fv.item.name}` });
  area.value = fv.draft;
  area.addEventListener("input", () => {
    fv.draft = area.value;
    $("#fvSave").disabled = !dirty();
    const [, lines, saved] = $("#fvStatus").children;
    if (lines) lines.textContent = plural(fv.draft.replace(/\n$/, "").split("\n").length, "line");
    if (saved) saved.textContent = dirty() ? "not saved" : "saved";
  });
  area.addEventListener("keydown", e => {
    if (e.key === "Tab" && !e.shiftKey && !e.ctrlKey) {
      e.preventDefault();
      area.setRangeText("    ", area.selectionStart, area.selectionEnd, "end");
      area.dispatchEvent(new Event("input"));
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); saveEdit(); }
  });
  setTimeout(() => area.focus({ preventScroll: true }));
  return h("div", { class: "edit-pane" }, area);
}

async function saveEdit() {
  if (!fv.editing || !dirty()) return true;
  const item = fv.item, text = fv.draft;
  try { await send("PUT", `/workspaces/${state.ws.id}/items/${encodeURIComponent(item.id)}/text`, { text }); }
  catch (e) { toast(`Couldn't save: ${e.message}`, true); return false; }
  if (fv.item !== item) return true;
  fv.text = text;
  fv.notice = null;
  $("#fvMeta").textContent = [whose(item), fileSize(new Blob([text]).size)].join(" · ");
  show();
  toast(`Saved ${item.name}`);
  loadVersions(item);  // the save kept the one before it: the count and the list show it now (2026-12-07: only after a reload)
  hooks.loadItems();
  return true;
}

// Run: the program in a console docked at the panel's foot - it slides up, the code stays in view above it (its
// edge drags to size it; ✕ closes it and stops the program) - its output as it comes, the user typing its input()
// (console.js). A program that ends with an error offers "Ask Zen to fix": its error goes to the chat as a message, or,
// while Zen works, as the one message waiting to join (2026-12-07: the console opened under the code, scrolling the
// file away)
async function runFile() {
  const item = fv.item;
  if (fv.editing && !await saveEdit()) return;
  fv.output?.close();  // the dock holds this file's console only: its run before ends (the server ends it too)
  const el = consoleEl(item, { openFile: f => openItem({ id: f.id, name: f.path, kind: madeKind(f) }),
    onEnd: files => { if (files.length) hooks.loadItems(); },
    onFix: text => hooks.submit(text) });
  dockConsole(el);
}
// The dock holds the open file's console only (2026-12-07: a program's console stayed under another file opened after
// it): another file's goes out of sight - its program runs on, a pill says so - and this file's comes back if it has one
// (the newest; one shown in a chat's card stays there)
function consoleFor(item) {
  const dock = $("#fvDock");
  if (fv.output && fv.output.run?.item.id !== item.id) { fv.output.remove(); fv.output = null; }
  if (fv.output) return;
  const mine = [...consoles].filter(el => el.run.ws === state.ws?.id && el.run.item.id === item.id
    && (!el.isConnected || dock.contains(el))).at(-1);
  if (mine) { fv.output = mine; dock.append(mine); }
  dock.hidden = !fv.output;
}
// A console into the panel's dock (it slides up when the dock was closed)
function dockConsole(el) {
  const dock = $("#fvDock");
  if (fv.output && fv.output !== el) fv.output.remove();  // still in the list of consoles: out of sight, not stopped
  fv.output = el;
  dock.append(el);
  if (dock.hidden) { dock.hidden = false; dock.classList.remove("up"); void dock.offsetWidth; dock.classList.add("up"); }
  runsChanged();
}

// Programs out of sight - the panel closed, another file's run, the chat left - each a pill above the message box:
// its file, running for how long or how it ended; a click brings its console back into the dock, ✕ closes it (a
// running program stops). One that ended and was seen again leaves the pills. (2026-12-07: closing the panel stopped
// the program; leaving a chat left one running with nothing to say so)
const seen = el => el.isConnected && (!$("#fvDock").contains(el) || fileOpen());
// After a reload or the app reopened: the project's programs still running come back - pills, their consoles
// following each from its start (the server keeps what they printed) (2026-12-07: a reload lost them, running on)
export async function reattachConsoles() {
  const ws = state.ws?.id;
  if (!ws) return;
  const live = await api(`/workspaces/${ws}/consoles`).catch(() => []);
  if (state.ws?.id !== ws) return;
  const known = new Set([...consoles].map(el => el.run?.session));
  for (const s of live) {
    if (known.has(s.session)) continue;
    const item = (state.items || []).find(i => i.id === s.path) || { id: s.path, name: s.path, kind: "file" };
    consoleEl(item, { attach: s, openFile: f => openItem({ id: f.id, name: f.path, kind: madeKind(f) }),
      onEnd: files => { if (files.length) hooks.loadItems(); }, onFix: text => hooks.submit(text) });
  }
}
let runsTick = null, runsOpen = false;
const pills = new Map();  // console -> its pill
const group = h("button", { class: "run-pill group", type: "button" }, h("span", { class: "run-pill-open" },
  h("span", { class: "con-dot", "aria-hidden": "true" }), h("b", {}), h("span", { class: "run-said" })));
group.addEventListener("click", () => { runsOpen = !runsOpen; runsChanged(); });
export function runsChanged() {
  if (fv.output && !consoles.has(fv.output)) fv.output = null;  // closed with its own ✕
  $("#fvDock").hidden = !$("#fvDock > .console");
  for (const el of consoles) {
    if (seen(el) && el.run.state !== "running") el.run.noticed = true;  // how it ended was seen
    else if (!el.isConnected && el.run.noticed) consoles.delete(el);  // ended, seen, left behind (a chat left): let go
  }
  const box = $("#runs"), out = [...consoles].filter(el => el.run.ws === state.ws?.id && !seen(el)
    && (el.run.state === "running" || !el.run.noticed));
  box.hidden = !out.length;
  // each pill made once and kept - only its words change as its clock runs (2026-12-07: made again every second, its
  // rise played again: the pill shook)
  for (const [el, pill] of pills) if (!out.includes(el)) { pill.remove(); pills.delete(el); }
  for (const el of out) {
    const { item, state, t0 } = el.run;
    if (!pills.has(el)) {
      const said = h("span", { class: "run-said" });
      const open = h("button", { class: "run-pill-open", type: "button" },
        h("span", { class: "con-dot", "aria-hidden": "true" }), h("b", {}, (item.name || item.id).split("/").pop()), said);
      open.addEventListener("click", () => showConsole(el));
      const x = h("button", { class: "run-pill-x", type: "button", "aria-label": `Close the console of ${item.name}`, html: svg("cross") });
      x.addEventListener("click", () => el.close());
      const pill = Object.assign(h("div", { class: "run-pill new" }, open, x), { said, x });
      pill.addEventListener("animationend", () => pill.classList.remove("new"), { once: true });  // its rise plays once
      pills.set(el, pill);
    }
    const pill = pills.get(el);
    for (const s of ["running", "finished", "failed", "stopped"]) pill.classList.toggle(s, s === state);
    // short, so several keep to one row: the clock while it runs (the dot pulses), else how it ended; the rest on hover
    const took = clock((performance.now() - t0) / 1000);
    pill.said.textContent = state === "running" ? took : state === "failed" ? "error" : state === "stopped" ? "stopped" : "done";
    pill.firstChild.title = `${item.name}: ${state === "running" ? `running for ${took}` : state === "failed" ? "ended with an error"
      : state === "stopped" ? "stopped" : "finished"} - show its console`;
    pill.x.title = state === "running" ? "Stop it and close its console" : "Close its console";
  }
  // three or more: one pill for them all - how many, and the longest running clock - that opens the list (folds it
  // again), so the box keeps a line however many programs run
  const many = out.length >= 3;
  if (!many) runsOpen = false;
  const longest = out.filter(el => el.run.state === "running").map(el => performance.now() - el.run.t0).sort((x, y) => y - x)[0];
  group.querySelector(".run-said").textContent = longest != null ? clock(longest / 1000) : "ended";
  group.querySelector("b").textContent = `${out.length} programs`;
  const groupState = longest != null ? "running" : out.some(el => el.run.state === "failed") ? "failed" : "finished";
  for (const s of ["running", "finished", "failed"]) group.classList.toggle(s, s === groupState);
  group.title = runsOpen ? "Fold the list" : out.map(el => (el.run.item.name || "").split("/").pop()).join(", ");
  box.classList.toggle("open", many && runsOpen);
  const shown = !many ? out.map(el => pills.get(el)) : runsOpen ? [...out.map(el => pills.get(el)), group] : [group];
  if (shown.length !== box.children.length || shown.some((el, n) => box.children[n] !== el)) box.replaceChildren(...shown);
  const running = out.some(el => el.run.state === "running");
  if (running && !runsTick) runsTick = setInterval(runsChanged, 1000);
  if (!running && runsTick) { clearInterval(runsTick); runsTick = null; }
}
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
async function showConsole(el) {
  if (fv.output !== el || !fileOpen()) await openItem(el.run.item);
  dockConsole(el);
  el.querySelector(".con-field")?.focus({ preventScroll: true });
}
onConsoles(runsChanged);
// the console's height: its top edge drags (the code keeps 140px, the console 120px), double-click resets; kept
function wireDock() {
  const grip = $("#fvDockGrip"), inner = $(".fv-inner"), KEY = "zen.console-h";
  const set = (px, remember = true) => {
    if (px == null) { inner.style.removeProperty("--con-h"); save(KEY, null); return; }
    const max = Math.max(120, inner.getBoundingClientRect().height - 220);
    px = Math.round(Math.min(max, Math.max(120, px)));
    inner.style.setProperty("--con-h", `${px}px`);
    if (remember) save(KEY, px);
  };
  let from = null;
  grip.addEventListener("pointerdown", e => {
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    from = { y: e.clientY, h: $("#fvDock").getBoundingClientRect().height };
    document.body.classList.add("resizing-con");
  });
  grip.addEventListener("pointermove", e => { if (from) set(from.h + (from.y - e.clientY), false); });
  const done = () => { if (!from) return; from = null; document.body.classList.remove("resizing-con"); set($("#fvDock").getBoundingClientRect().height); };
  grip.addEventListener("pointerup", done);
  grip.addEventListener("pointercancel", done);
  grip.addEventListener("dblclick", () => set(null));
  grip.addEventListener("keydown", e => {
    const now = $("#fvDock").getBoundingClientRect().height;
    if (e.key === "ArrowUp") { e.preventDefault(); set(now + 24); }
    else if (e.key === "ArrowDown") { e.preventDefault(); set(now - 24); }
  });
  const kept = Number(load(KEY));
  if (kept) set(kept, false);
}

function editorView(text, lang) {
  const content = text.replace(/\n$/, ""), lines = content.split("\n"), LH = 13 * 1.7, TOP = 12;
  const code = h("code"), cur = h("div", { class: "cur-line" });
  if (lang !== "plaintext" && window.hljs && content.length < 400_000 && hljs.getLanguage(lang)) {
    code.innerHTML = hljs.highlight(content, { language: lang, ignoreIllegals: true }).value;
  } else code.textContent = content;
  const ed = h("div", { class: "editor" }, cur, h("div", { class: "gutter" }, lines.map((_, i) => i + 1).join("\n")), h("pre", {}, code));
  ed.addEventListener("mousemove", e => {  // the line under the pointer, lit
    const i = Math.max(0, Math.min(lines.length - 1, Math.floor((e.clientY - ed.getBoundingClientRect().top - TOP) / LH)));
    cur.style.top = `${TOP + i * LH}px`;
  });
  return ed;
}

function gridView(columns, rows) {
  const id = columns.map(c => /(^|_)id$/i.test(c));  // ids stay as written; other numbers line up right, one count of decimals each
  const num = columns.map((_, j) => !id[j] && rows.length && rows.every(r => r[j] == null || typeof r[j] === "number"));
  const dec = columns.map((_, j) => Math.min(4, Math.max(0, ...rows.map(r => typeof r[j] === "number" ? (String(r[j]).split(".")[1] || "").length : 0))));
  const show = (v, j) => v == null ? "" : typeof v !== "number" || id[j] ? String(v)
    : v.toLocaleString(undefined, { minimumFractionDigits: dec[j], maximumFractionDigits: dec[j] });
  return h("table", { class: "grid-view" },
    h("thead", {}, h("tr", {}, h("th", { class: "rn" }, "#"), columns.map((c, j) => h("th", { class: num[j] ? "num" : null }, c)))),
    h("tbody", {}, rows.map((r, i) => h("tr", {}, h("td", { class: "rn" }, i + 1), r.map((v, j) => h("td", { class: num[j] ? "num" : null }, show(v, j)))))));
}
const toCsv = t => [t.columns, ...t.rows].map(r => r.map(v => v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : v).join(",")).join("\n") + "\n";

export function closeFile() {
  queueMicrotask(runsChanged);  // its console's program goes on: the pill above the message box says so
  fv.editing = false; fv.fromDrawer = false; document.body.classList.remove("viewing", "fv-full");
}
export async function closeAsked() {  // unsaved edits are asked about first; a file opened from the list goes back to it
  if (!await keepOrDrop()) return;
  const back = fv.fromDrawer;
  closeFile();
  if (back) openDrawer();
}
const CROSS = '<svg class="i" viewBox="0 0 24 24"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></svg>';
const BACK = '<svg class="i" viewBox="0 0 24 24"><path d="M14.5 6 8.5 12l6 6"/></svg>';

function wireFilePanel() {
  wireDock();
  $("#fvClose").addEventListener("click", closeAsked);
  $("#fvDelete").addEventListener("click", deleteOpen);
  $("#fvEdit").addEventListener("click", async () => {
    if (fv.editing && !await keepOrDrop()) return;
    fv.editing = !fv.editing;
    fv.draft = fv.text ?? "";
    if (fv.mode === "versions") fv.mode = "preview";  // editing the file as it is now
    show();
  });
  $("#fvSave").addEventListener("click", saveEdit);
  $("#fvVersions").addEventListener("click", async () => {
    if (fv.editing) {  // from editing: unsaved changes are asked about first
      if (!await keepOrDrop()) return;
      fv.editing = false;
      fv.mode = "versions";
    } else fv.mode = fv.mode === "versions" ? "preview" : "versions";
    show();
  });
  $("#fvRun").addEventListener("click", runFile);
  $("#fvWide").addEventListener("click", e => {
    const wide = document.body.classList.toggle("fv-full");
    e.currentTarget.title = wide ? "Back to the side" : "Full width";
    e.currentTarget.setAttribute("aria-label", e.currentTarget.title);
  });
  $("#fvCopy").addEventListener("click", e => copyText(fv.mode === "versions" && fv.read.has(fv.pick) ? fv.read.get(fv.pick)
    : fv.table ? toCsv(fv.table) : fv.editing ? fv.draft : fv.text ?? "", e.currentTarget));
  $("#fvBack").addEventListener("click", () => { fv.mode = "preview"; show(); });
  document.querySelectorAll("#fvModes button").forEach(b => b.addEventListener("click", () => { fv.mode = b.dataset.mode; show(); }));
  // its width: drag the left edge (the chat keeps 380px, the panel 360px), arrows nudge, double-click resets
  const MIN = 360, CHAT = 380, handle = $(".fv-resize");
  const width = (w, remember = true) => {
    const side = Math.max(0, $(".side").getBoundingClientRect().right), max = Math.max(MIN, innerWidth - side - CHAT);
    if (w == null) { document.body.style.removeProperty("--fv-w"); save(KEYS.fileWidth, null); return; }
    w = Math.round(Math.min(max, Math.max(MIN, w)));
    document.body.style.setProperty("--fv-w", `${w}px`);
    handle.setAttribute("aria-valuenow", w);
    if (remember) save(KEYS.fileWidth, w);
  };
  let from = null;
  handle.addEventListener("pointerdown", e => {
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    from = { x: e.clientX, w: $(".fileview").getBoundingClientRect().width };
    document.body.classList.add("resizing");
  });
  handle.addEventListener("pointermove", e => { if (from) width(from.w + (from.x - e.clientX), false); });
  const done = () => { if (!from) return; from = null; document.body.classList.remove("resizing"); width($(".fileview").getBoundingClientRect().width); };
  handle.addEventListener("pointerup", done);
  handle.addEventListener("pointercancel", done);
  handle.addEventListener("dblclick", () => width(null));
  handle.addEventListener("keydown", e => {
    const now = $(".fileview").getBoundingClientRect().width;
    if (e.key === "ArrowLeft") { e.preventDefault(); width(now + 24); }
    else if (e.key === "ArrowRight") { e.preventDefault(); width(now - 24); }
    else if (e.key === "Home" || e.key === "Enter") { e.preventDefault(); width(null); }
  });
  const saved = Number(load(KEYS.fileWidth));
  if (saved) width(saved, false);
  addEventListener("resize", () => { const w = parseFloat(document.body.style.getPropertyValue("--fv-w")); if (w) width(w, false); });
}

/* ═══ The Files & data panel ════════════════════════════════════════════ */
export const drawerOpen = () => document.body.classList.contains("drawer-open");
export function openDrawer() { closeSide(); fillDrawer(); document.body.classList.add("drawer-open"); $("#drawerClose").focus(); }
export function closeDrawer() { document.body.classList.remove("drawer-open"); }
const closeSide = () => document.body.classList.remove("side-open");
// work/: what Zen made only to get an answer (its scripts, in-between tables) - kept, but out of the way
// A file a program made, as the file panel knows it: the server says its kind (a chart is a file drawn live); a run
// stored before it did is read from its key
export const madeKind = f => f.kind === "chart" ? "file"
  : f.kind || (f.id.startsWith("data_") ? "table" : f.id.startsWith("image_") ? "image" : "file");
const isWorking = name => /^work\//i.test(name || "");
const itemsOf = kind => state.items.filter(i => i.kind === kind && !isWorking(i.name));

// The search box: the model's own find (names, what is in them, meaning), so the user finds what Zen would
let finding = 0;
async function findFiles() {
  const q = $("#drawerFind").value.trim(), mine = ++finding, body = $("#drawerBody");
  if (q.length < 2) return fillDrawer();
  let r;
  try { r = await api(`/workspaces/${state.ws.id}/find?q=${encodeURIComponent(q)}`); }
  catch (e) { if (mine === finding) body.replaceChildren(h("div", { class: "drawer-empty" }, e.message)); return; }
  if (mine !== finding) return;  // a newer search is on its way
  const rows = r.files.map(f => {
    const item = state.items.find(i => i.id === f.id) || { id: f.id, name: f.path, kind: "file" };
    const icon = item.kind === "image" ? h("img", { class: "zoomable", src: itemUrl(item.id), alt: f.path, loading: "lazy" })
      : item.memory ? noteTile() : fileTile(item.kind === "table" && !/\.(csv|tsv|xlsx?|xlsm)$/i.test(f.path) ? "table.csv" : f.path);
    return h("div", { class: "item found" }, icon, h("div", {}, h("div", { class: "nm", title: f.path }, f.path),
      h("div", { class: "mt", title: f.match || f.about }, f.match ? `Matched ${f.match}` : f.about)),
      h("button", { class: "act", type: "button", onclick: () => item.kind === "image" ? openViewer(icon, "image") : openItem(item) },
        item.memory ? "Open" : "View"));
  });
  body.replaceChildren(h("div", { class: "sec" }, h("span", {}, r.found ? `Matching “${q}”` : `Nothing matches “${q}”`),
    h("span", {}, String(r.found))), ...rows, ...(r.more ? [h("div", { class: "drawer-empty" }, r.more)] : []));
}

// "charts/median-fare-paid-by-class.chart.json" -> "Median fare paid by class" (a chart's file is named from its title)
const chartName = path => {
  const words = (path || "").split("/").pop().replace(/\.chart\.json$|\.json$/i, "").replace(/[-_]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : path;
};

export function fillDrawer() {
  $("#drawerSub").textContent = state.ws ? `In ${state.ws.name} · ${plural(state.items.filter(i => !i.memory).length, "file")}` : "";  // as the badge and the project card count
  if ($("#drawerFind").value.trim().length >= 2) return findFiles();  // a search stays until it is cleared
  const body = $("#drawerBody");
  if (!state.items.length) {
    body.replaceChildren(h("div", { class: "drawer-empty" }, "Nothing here yet. Add spreadsheets, documents or any file, or ask Zen for charts, pictures and notes."));
    return;
  }
  const act = (label, onclick, title) => h("button", { class: "act", type: "button", title, onclick }, label);
  // Pinned to the open chat (or to a new one): what in it matches each message goes with every turn
  const pin = i => h("button", { class: `act pin-act${isPinned(i.id) ? " on" : ""}`, type: "button", html: svg("pin"),
    title: isPinned(i.id) ? "Unpin from this chat" : "Pin to this chat: what in it matches each message goes with it",
    "aria-label": `${isPinned(i.id) ? "Unpin" : "Pin"} ${i.name}`, onclick: () => togglePin(i) });
  const row = (icon, name, meta, ...actions) => h("div", { class: "item" }, icon, h("div", {}, h("div", { class: "nm", title: name }, name), h("div", { class: "mt", title: meta }, meta)), ...actions);
  const named = id => state.items.find(i => i.id === id)?.name;  // a file's source, by its name
  const from = i => i.parent && named(i.parent) ? ` · from ${named(i.parent)}` : "";
  const kept = i => i.versions ? ` · ${plural(i.versions, "earlier version")}` : "";
  const sections = [
    ["Memory", state.items.filter(i => i.memory), i => row(noteTile(), i.name, "What Zen keeps in mind in every chat · you and Zen edit it",
      act("Open", () => openItem(i)))],
    ["Tables", itemsOf("table"), i => row(fileTile(/\.(csv|tsv|xlsx?|xlsm)$/i.test(i.name || "") ? i.name : "table.csv"), i.name, `${i.rows != null && i.columns != null ? `${count(i.rows)} rows × ${i.columns} columns` : `Table · ${fileSize(i.bytes || 0)}`}${from(i)}${kept(i)}`,
      pin(i), act("View", () => openItem(i)))],
    ["Charts", itemsOf("file").filter(i => shape(i) === "chart"), i => row(fileTile(i.name), i.title || chartName(i.name),
      `Chart · drawn live${from(i)}${kept(i)}`, act("View", () => openItem(i)))],
    ["Documents & files", itemsOf("file").filter(i => shape(i) !== "chart" && !i.memory), i => row(isPicture(i.name) ? h("img", { class: "zoomable", src: itemUrl(i.id), alt: i.name, loading: "lazy" }) : fileTile(i.name || ""), i.name,
      `${i.passages != null ? `${i.pages ? plural(i.pages, "page") : plural(i.words || 0, "word")} · searchable` : fileSize(i.bytes)}${kept(i)}${i.report ? ` · ${i.report}` : ""}`,
      pin(i), canView(i) ? act("View", () => openItem(i)) : h("a", { class: "act", href: itemUrl(i.id), download: i.name || "" }, "Download"))],
    ["Images", itemsOf("image"), i => {
      const thumb = h("img", { class: "zoomable", src: itemUrl(i.id), alt: i.name || i.id, loading: "lazy" });
      return row(thumb, i.name || i.id, `${i.caption || (i.width ? `${i.width}×${i.height}` : "image")}${from(i)}${kept(i)}`,
                 pin(i), act("View", () => openViewer(thumb, "image")));
    }],
  ];
  const working = state.items.filter(i => isWorking(i.name));
  const generic = i => row(i.kind === "image" ? h("img", { src: itemUrl(i.id), alt: i.name, loading: "lazy" }) : fileTile(i.name || ""),
    i.name, i.kind === "table" ? `${count(i.rows)} rows × ${i.columns} columns` : fileSize(i.bytes),
    canView(i) ? act("View", () => openItem(i)) : h("a", { class: "act", href: itemUrl(i.id), download: i.name || "" }, "Download"));
  body.replaceChildren(...sections.filter(([, list]) => list.length).flatMap(([title, list, make]) => [
    h("div", { class: "sec" }, h("span", {}, title), h("span", {}, String(list.length))), ...list.map(make)]),
    ...(working.length ? [h("details", { class: "work-sec" },  // closed until opened: the answers are above
      h("summary", { class: "sec", title: "What Zen made along the way to its answers: scripts and in-between tables" },
        h("span", {}, "Zen's working files"), h("span", { class: "work-count" }, String(working.length),
          h("button", { class: "work-clear", type: "button", title: "Delete Zen's working files", onclick: clearWorking },
            "Clear"))), ...working.map(generic))] : []));
}

// Zen's working files deleted at once, after the user says yes (the scripts and in-between tables piled up)
async function clearWorking(e) {
  e.preventDefault(); e.stopPropagation();  // a button in the summary: not a toggle of the section
  const n = state.items.filter(i => isWorking(i.name)).length;
  if (!await confirmDialog(`Delete Zen's ${plural(n, "working file")}?`, "The scripts and in-between tables Zen "
      + "made along the way (work/). Your own files and the results stay; a picture an earlier answer showed from them "
      + "won't show any more. This can't be undone.", "Delete")) return;
  let r;
  try { r = await api(`/workspaces/${state.ws.id}/working`, { method: "DELETE" }); } catch (err) { toast(err.message, true); return; }
  toast(`Deleted ${plural(r.deleted, "working file")}`);
  await hooks.loadItems();
}

/* ═══ Attachments ═══════════════════════════════════════════════════════ */
// Files wait in the message box until the message is sent (removable till then); on sending they go into
// the project, their progress shown on the message, and the message keeps them, so they show on it again.
const waiting = [];
const pointed = [];  // files of the project pointed at with @: they go with the message, nothing is uploaded
let sent = [];  // ids uploaded and not yet sent with a message (files alone go with the next one)
export const attachedCount = () => waiting.length + pointed.length;
export function point(item) {  // a file picked in the @ menu
  if (!pointed.some(p => p.id === item.id)) pointed.push(item);
  renderTray();
  $("#input").focus();
}
const pointedChip = (item, remove) => chip({ name: item.name, line: "In this project",
  url: item.kind === "image" ? itemUrl(item.id) : null }, remove);
export const takeSent = () => sent.splice(0);
export const forgetSent = () => { sent = []; };
const typeLine = (name, size) => `${(ext(name) || "file").toUpperCase()} · ${size}`;
// A file as a chip: a picture's thumbnail, or its icon, name and type (as a picture no longer there is shown)
function chip({ name, line, url }, remove) {
  const text = () => h("div", { class: "chip-text" }, h("b", {}, name), h("small", {}, line));
  const thumb = url && h("img", { class: "chip-thumb", src: url, alt: "", onerror: () => {
    el.classList.remove("is-pic");
    thumb.replaceWith(fileTile(name), text());
  } });
  const el = h("div", { class: `chip${url ? " is-pic" : ""}`, title: name }, thumb || fileTile(name), url ? null : text());
  if (remove) {
    el.append(h("button", { class: "chip-x", type: "button", title: "Remove", "aria-label": `Remove ${name}`, html: svg("cross"), onclick: remove }));
    // a picture waiting to be sent opens big, as a sent one does (2026-12-08: a click on it did nothing)
    if (thumb) {
      const open = () => { if (thumb.isConnected) openViewer(thumb, "image"); };
      thumb.alt = name;  // the viewer's title
      thumb.classList.add("opens");
      thumb.tabIndex = 0;
      thumb.setAttribute("role", "button");
      thumb.setAttribute("aria-label", `Open ${name}`);
      thumb.addEventListener("click", open);
      thumb.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    }
  }
  return el;
}
const waitingChip = ({ file, url }, remove) => chip({ name: file.name, line: typeLine(file.name, fileSize(file.size)), url }, remove);
// A sent file's chip opens it, as the Files panel would
function opens(el, item) {
  if (!canView(item)) return el;
  el.setAttribute("role", "button");
  el.tabIndex = 0;
  el.addEventListener("click", () => openItem(item, el.querySelector("img.chip-thumb")));
  el.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.click(); } });
  return el;
}
// The files a saved message was sent with, as they were then
export const sentFiles = files => h("div", { class: "user-files" }, files.map(f => opens(chip({
  name: f.name || f.id, url: f.kind === "image" ? itemUrl(f.id) : null,
  line: typeLine(f.name, f.rows != null ? plural(f.rows, "row") : f.bytes != null ? fileSize(f.bytes) : f.kind) }), f)));
function renderTray() {
  const tray = $("#tray");
  tray.replaceChildren(...waiting.map(entry => waitingChip(entry, () => {
    waiting.splice(waiting.indexOf(entry), 1);
    if (entry.url) URL.revokeObjectURL(entry.url);
    renderTray();
    $("#input").focus();
  })), ...pointed.map(item => pointedChip(item, () => {
    pointed.splice(pointed.indexOf(item), 1);
    renderTray();
    $("#input").focus();
  })));
  tray.hidden = !attachedCount();
  $("#composer").classList.toggle("has-files", attachedCount() > 0);
  hooks.updateComposer();
}
// The same file again - dragged twice, picked twice, pasted twice - is one chip: what it holds decides, not its name
// (the server keeps one copy of identical content anyway). Only files of the same size are read to compare.
// (2026-12-08: a picture dragged in twice showed twice, and went with the message twice)
const digest = async entry => entry.sha ??= [...new Uint8Array(await crypto.subtle.digest("SHA-256", await entry.file.arrayBuffer()))]
  .map(b => b.toString(16).padStart(2, "0")).join("");
const same = async (a, b) => {
  try { return await digest(a) === await digest(b); }
  catch { return a.file.name === b.file.name && a.file.lastModified === b.file.lastModified; }  // no hashing here: its name and date
};
async function addFiles(files) {
  if (!state.ws || !files.length) return;
  closeDrawer();
  const again = [];
  for (const file of files) {
    const entry = { file, url: null };
    let twin = null;
    for (const w of waiting) {
      if (w.file.size === file.size && (w.file === file || await same(w, entry))) { twin = w; break; }
    }
    if (twin) { again.push(file.name); continue; }
    entry.url = isPicture(file.name) ? URL.createObjectURL(file) : null;
    waiting.push(entry);
  }
  if (again.length) toast(again.length === 1 ? `${again[0]} is already attached` : `${plural(again.length, "file")} already attached`);
  renderTray();
  $("#input").focus();
}
// On sending: each waiting file uploads into the project, its progress on the message (bubble); returns
// what came of each - and the follow-ups worth offering when the message had no words
export async function sendFiles(bubble) {
  const entries = waiting.splice(0), named = pointed.splice(0);
  renderTray();
  const row = h("div", { class: "user-files" });
  bubble.prepend(row);
  for (const item of named) {  // already in the project: shown as sent at once
    row.append(opens(pointedChip(item), item));
    sent.push(item.id);
  }
  const marks = entries.map(entry => {
    const c = waitingChip(entry), mark = h("span", { class: "chip-state" });
    c.classList.add("sending");
    c.style.setProperty("--p", "0");
    c.append(mark);
    row.append(c);
    return { c, mark };
  });
  hooks.stick(true);
  const follow = [];
  for (const [i, entry] of entries.entries()) {
    const { c, mark } = marks[i];
    try {
      const r = await uploadFile(`/workspaces/${state.ws.id}/files`, entry.file, p => {
        c.style.setProperty("--p", String(p));
        c.classList.toggle("reading", p >= 1);  // uploaded; the server is reading it
      });
      c.classList.remove("sending", "reading");
      c.classList.add("done");
      mark.innerHTML = svg("check");
      const id = r.id ?? r.file;  // a document answers with its id as "file"
      sent.push(id);
      opens(c, { id, kind: r.kind === "document" ? "file" : r.kind, name: r.name });
      c.title = r.kind === "table" ? `${r.name}: ${count(r.rows)} rows`
        : r.kind === "document" ? `${r.name}: ${plural(r.passages, "passage")} searchable` : r.name;
      if (r.kind === "table") follow.push(`Give me an overview of ${r.name}`);
      else if (r.kind === "document") follow.push(`Summarise ${r.name}`);
      if (r.note) bubble.after(h("div", { class: "user-note" }, r.note));
    } catch (e) {
      c.classList.remove("sending", "reading");
      c.classList.add("failed");
      mark.innerHTML = svg("cross");
      c.title = e.message;
      bubble.after(h("div", { class: "user-note err" }, `Couldn't add ${entry.file.name}: ${e.message}`));
    }
  }
  hooks.loadItems();
  return follow;
}
// A message that was only files: the next steps worth a click, under it
export function offerFollowUps(bubble, follow) {
  if (!follow.length) return;
  bubble.after(h("div", { class: "user-follow" }, follow.map(q => h("button", { class: "btn-s", type: "button", onclick: () => hooks.submit(q) }, q))));
  hooks.stick();
}

export function wireFiles() {
  wireFilePanel();
  $("#drawerClose").addEventListener("click", closeDrawer);
  let pause = 0;  // search once the typing pauses; Esc clears the box first, then closes the panel
  $("#drawerFind").addEventListener("input", () => { clearTimeout(pause); pause = setTimeout(findFiles, 280); });
  $("#drawerFind").addEventListener("keydown", e => {
    if (e.key === "Escape" && e.target.value) { e.stopPropagation(); e.target.value = ""; fillDrawer(); }
  });
  $("#drawerScrim").addEventListener("click", closeDrawer);
  $("#drawerAdd").addEventListener("click", () => $("#fileInput").click());
  $("#attachBtn").addEventListener("click", () => $("#fileInput").click());
  $("#fileInput").addEventListener("change", e => { addFiles([...e.target.files]); e.target.value = ""; });
  let depth = 0;
  const hasFiles = e => [...(e.dataTransfer?.types || [])].includes("Files");
  addEventListener("dragenter", e => { if (!hasFiles(e) || !state.ws) return; e.preventDefault(); depth++; $("#drop").classList.add("show"); });
  addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
  addEventListener("dragleave", e => { if (!hasFiles(e)) return; if (--depth <= 0) { depth = 0; $("#drop").classList.remove("show"); } });
  addEventListener("drop", e => {
    if (!hasFiles(e)) return;
    e.preventDefault(); depth = 0; $("#drop").classList.remove("show");
    addFiles([...e.dataTransfer.files]);
  });
  $("#input").addEventListener("paste", e => {
    const files = [...(e.clipboardData?.files || [])];
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
}

export { viewerOpen };
