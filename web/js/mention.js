// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// @ in the message box (v1's design, docs/history/REBUILD_PLAN.md 2.2): a file of the workspace pointed at, so it goes
// with this message without being uploaded again - typed "@sal" lists the files whose names hold it; the one picked
// becomes a chip in the message box, like an attachment, and is sent with the message (the model is told which files,
// and gets what in them matches: agents/snapshot.py). Each row can also pin its file to the chat.

import { isPinned, togglePin } from "./pins.js";
import { $, fileTile, h, plural, svg } from "./util.js";

export const hooks = { files: () => [], point: () => {} };
const SHOWN = 8;
let menu = null, hits = [], at = 0, range = null;

// The "@word" just before the caret: where it starts and ends, and the word
function word() {
  const el = $("#input"), before = el.value.slice(0, el.selectionStart);
  const m = /(^|\s)@([^\s@]*)$/.exec(before);
  return m ? { start: el.selectionStart - m[2].length - 1, end: el.selectionStart, text: m[2].toLowerCase() } : null;
}

const rank = (f, q) => {
  const name = f.path.toLowerCase(), base = name.split("/").pop();
  return name === "agent.md" ? 3 : name.startsWith(q) ? 0 : base.startsWith(q) ? 1 : 2;  // agent.md last: always in view
};

function about(f) {
  if (f.path.toLowerCase() === "agent.md") return "Zen's memory · always in view";
  if (/\.chart\.json$/i.test(f.path)) return "Chart";
  if (/\.(csv|tsv|xlsx|xlsm|xls|parquet)$/i.test(f.path)) return "Table";
  if (f.width) return `Picture · ${f.width}×${f.height}`;
  if (f.pages) return `Document · ${plural(f.pages, "page")}`;
  return f.by === "user" ? "Yours" : "File";
}

function update() {
  range = word();
  if (!range) return close();
  const q = range.text, files = hooks.files();
  hits = files.filter(f => !q || f.path.toLowerCase().includes(q)).sort((a, b) => rank(a, q) - rank(b, q)).slice(0, SHOWN);
  at = Math.min(at, Math.max(0, hits.length - 1));
  render(files.length);
}

function render(total) {
  if (!menu) {
    menu = h("div", { class: "mention", role: "listbox", "aria-label": "Files of this workspace" });
    $("#composer").append(menu);
  }
  if (!hits.length) {
    menu.replaceChildren(h("div", { class: "mention-empty" }, total ? "No file's name has that in it" : "No files here yet"));
    return;
  }
  menu.replaceChildren(h("div", { class: "mention-head" }, "Point at a file: it goes with this message"), ...hits.map((f, n) => {
    const pinnedNow = isPinned(f.path);
    return h("div", { class: `mention-row${n === at ? " on" : ""}`, role: "option", "aria-selected": String(n === at),
                      onmousedown: e => { e.preventDefault(); choose(f); }, onmousemove: () => { if (at !== n) { at = n; render(total); } } },
      fileTile(f.path),
      h("div", { class: "mention-text" }, h("b", {}, f.path), h("small", {}, about(f))),
      h("button", { class: `mention-pin${pinnedNow ? " on" : ""}`, type: "button", html: svg("pin"),
                    title: pinnedNow ? "Unpin from this chat" : "Pin to this chat: what in it matches each message goes with it",
                    "aria-label": `${pinnedNow ? "Unpin" : "Pin"} ${f.path}`,
                    onmousedown: e => { e.preventDefault(); e.stopPropagation(); togglePin(f.path).then(() => menu && render(total)); } }));
  }));
}

function choose(f) {
  const el = $("#input");
  let before = el.value.slice(0, range.start);
  const after = el.value.slice(range.end);
  if (/^\s/.test(after)) before = before.replace(/\s+$/, "");  // no double space where the @word was
  el.value = before + after;  // the @word goes: the file is a chip now
  el.setSelectionRange(before.length, before.length);
  close();
  hooks.point(f.path);
  el.dispatchEvent(new Event("input"));  // the message box resizes
}

function close() { menu?.remove(); menu = null; hits = []; at = 0; }

export const mentionOpen = () => !!menu;

export function wireMention() {
  const el = $("#input");
  el.addEventListener("input", update);
  el.addEventListener("click", update);
  el.addEventListener("blur", () => setTimeout(close, 120));
  el.addEventListener("keydown", e => {  // capture: before the message box's Enter sends
    if (!menu) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); e.stopImmediatePropagation();
      at = (at + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % Math.max(1, hits.length);
      render(hooks.files().length);
    } else if ((e.key === "Enter" || e.key === "Tab") && hits.length) {
      e.preventDefault(); e.stopImmediatePropagation();
      choose(hits[at]);
    } else if (e.key === "Escape") {
      e.preventDefault(); e.stopImmediatePropagation();
      close();
    }
  }, true);
}
