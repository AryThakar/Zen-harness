// SPDX-License-Identifier: Apache-2.0
// The console: a Python file of the workspace running with the user at the keyboard (REBUILD_PLAN 2.12). What it
// prints streams in as it is written; a line typed here goes to its input(). Started from the file - its card in the
// chat or the file panel - it keeps to one block: a head (what runs, for how long, Stop or Run again), the session,
// and the line to type in. What happened is kept with the file on the server, so Zen can read it when asked.

import { send, state } from "./api.js";
import { h, svg } from "./util.js";

const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

// Every console open now, wherever it is - the file panel's dock, a file's card in the chat - with how it is
// (el.run: {item, state: running | finished | failed | stopped, t0}). One out of sight keeps its program running (the
// panel closed, the chat left; the server ends a session after 15 minutes): files.js shows those above the message box.
export const consoles = new Set();
const watchers = new Set();
export const onConsoles = fn => watchers.add(fn);
const changed = () => watchers.forEach(fn => fn());

// item: the Python file ({id, name}); onEnd(files): what it made or changed, once it ends; onClose(): the console was
// closed (a program still running is stopped first); onFix(text): a program that ended with an error offers "Ask Zen
// to fix" - text: the message, the error's last lines in it. el.close() closes it as its ✕ does.
const SHOWN = 300_000;  // characters of output kept on the page: a program that prints on and on would slow it to a halt
const FIX_CHARS = 1800;  // the end of what went wrong: the traceback's last lines, where the error is
// attach: {session, seconds} - a program already running (the page reloaded): follow it from its start, not run it
export function consoleEl(item, { onEnd = () => {}, openFile = null, onClose = () => {}, onFix = null, attach = null } = {}) {
  const base = `/workspaces/${state.ws.id}`;
  const said = h("span", { class: "con-state" }, "Starting…");
  const time = h("span", { class: "con-time" });
  // a card's button: its word, or on a phone its icon (as cards.js's)
  const button = (icon, label, title) => h("button", { class: "btn-s", type: "button", title, "aria-label": label },
    h("span", { class: "btn-ic", html: svg(icon) }), h("span", { class: "btn-lbl" }, label));
  const stop = button("stop", "Stop", "Stop the program");
  const again = button("play", "Run again", "Run it again from the start");
  again.hidden = true;
  const fix = button("chat", "Ask Zen to fix", "Send Zen the error, to fix the program");
  fix.hidden = true;
  const close = h("button", { class: "icon-btn con-close", type: "button", title: "Close the console",
    "aria-label": `Close the console for ${item.name}`, html: svg("cross") });
  const out = h("pre", { class: "con-out", role: "log", "aria-live": "polite", "aria-label": `${item.name}: what it prints` });
  const field = h("input", { class: "con-field", type: "text", spellcheck: "false", autocomplete: "off", disabled: true,
    placeholder: "Type here, then Enter", "aria-label": `Type a line for ${item.name}` });
  const form = h("form", { class: "con-in" }, h("span", { class: "con-prompt", "aria-hidden": "true" }, "›"), field);
  const made = h("div", { class: "tags con-files", hidden: true });
  const el = h("div", { class: "console running" },
    h("div", { class: "con-head" }, h("span", { class: "con-dot", "aria-hidden": "true" }), h("b", {}, item.name), said, time,
      h("span", { class: "con-acts" }, fix, stop, again, close)),
    out, form, made);

  let session = null, seen = 0, events = null, tick = null, t0 = 0, ended = false, errs = "", printed = "", shown = 0;
  const write = (text, cls) => {
    const stick = out.scrollHeight - out.scrollTop - out.clientHeight < 24;  // keep to the bottom unless scrolled up
    const last = out.lastChild;
    if (last && last.className === (cls || "") && !cls) last.textContent += text;  // a print keeps to its own run of text
    else out.append(h("span", { class: cls || "" }, text));
    shown += text.length;
    if (shown > 1.2 * SHOWN) {  // the oldest goes, a good piece at a time
      let over = shown - SHOWN;
      while (over > 0 && out.firstChild) {
        const first = out.firstChild, n = first.textContent.length;
        if (n > over) first.textContent = first.textContent.slice(over); else first.remove();
        over -= n;
      }
      shown = out.textContent.length;
    }
    if (stick) out.scrollTop = out.scrollHeight;
    if (document.activeElement === field) form.scrollIntoView({ block: "nearest" });  // typing: its line stays in view
  };
  const follow = () => {
    events = new EventSource(`/assistant${base}/console/${session}?start=${seen}`);
    const on = (type, fn) => events.addEventListener(type, e => { seen++; fn(JSON.parse(e.data)); });
    on("out", d => { printed = (printed + d.text).slice(-FIX_CHARS); write(d.text); });
    on("err", d => { errs = (errs + d.text).slice(-FIX_CHARS); write(d.text, "con-err"); });
    on("in", d => write(`› ${d.text}\n`, "con-typed"));
    on("end", finish);
    events.onerror = () => {  // the stream dropped: follow again from where it was, unless it has ended
      events.close();
      if (!ended) setTimeout(follow, 1000);
    };
  };
  function finish(d) {
    ended = true;
    events?.close();
    clearInterval(tick);
    el.classList.remove("running");
    el.classList.toggle("failed", !d.stopped && d.exit_code !== 0);
    el.run.state = d.stopped ? "stopped" : d.exit_code === 0 ? "finished" : "failed";
    changed();
    said.textContent = d.stopped ? `Stopped${d.stopped === "stopped" ? "" : ` - ${d.stopped.replace(/^stopped /, "")}`}`
      : d.exit_code === 0 ? "Finished" : `Ended with an error (exit ${d.exit_code})`;
    time.textContent = `${d.seconds} s`;
    field.disabled = true;
    field.placeholder = "It has ended";
    stop.hidden = true;
    again.hidden = false;
    fix.hidden = !onFix || !!d.stopped || d.exit_code === 0;
    const files = (d.files || []).filter(f => f.id);
    made.hidden = !files.length;
    made.replaceChildren(...files.map(f => openFile
      ? h("button", { class: "tag", type: "button", onclick: () => openFile(f) }, `${f.path}${f.updated ? " (updated)" : ""}`)
      : h("span", { class: "tag" }, f.path)));
    if (!out.textContent) write("It printed nothing.", "con-note");
    onEnd(files);
  }
  async function start() {
    ended = false; seen = shown = 0; errs = printed = "";
    out.replaceChildren(); made.hidden = true; fix.hidden = true;
    el.className = "console running";
    const was = attach ? attach.seconds * 1000 : 0;
    el.run = { item, state: "running", t0: performance.now() - was, ws: state.ws.id, session: attach?.session || null };
    consoles.add(el);
    changed();
    said.textContent = "Running";
    stop.hidden = false; again.hidden = true;
    field.disabled = false; field.placeholder = "Type here, then Enter"; field.value = "";
    if (attach) { session = attach.session; attach = null; }  // already running: followed from its start
    else {
      try { session = (await send("POST", `${base}/items/${encodeURIComponent(item.id)}/console`)).session; }
      catch (e) { finish({ exit_code: 1, seconds: 0, stopped: null }); said.textContent = "Couldn't start"; write(e.message, "con-err"); return; }
    }
    el.run.session = session;
    t0 = el.run.t0;
    time.textContent = "0:00";
    tick = setInterval(() => { time.textContent = clock((performance.now() - t0) / 1000); }, 1000);
    follow();
    field.focus({ preventScroll: true });
  }
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (!session || ended) return;
    const line = field.value;
    field.value = "";
    try { await send("POST", `${base}/console/${session}/input`, { line }); }
    catch (err) { write(`${err.message}\n`, "con-err"); }
  });
  stop.addEventListener("click", () => session && send("POST", `${base}/console/${session}/stop`).catch(() => {}));
  again.addEventListener("click", start);
  // what went wrong, as the user would paste it: the error's last lines (what it printed, when it wrote no error)
  fix.addEventListener("click", async () => {
    const tail = (errs.trim() || printed.trim()).split("\n").slice(-30).join("\n");
    fix.disabled = true;
    const taken = await onFix(`Running ${item.name} ended with an error:\n\n${tail}\n\nPlease fix it.`);
    fix.disabled = false;
    // asked once; Run again offers it again if it fails again - but one that wasn't sent (no model connected) stays
    // (2026-12-08: it hid itself though nothing was sent)
    if (taken !== false) fix.hidden = true;
  });
  el.close = () => {  // closing never leaves a program running unseen
    if (session && !ended) send("POST", `${base}/console/${session}/stop`).catch(() => {});
    ended = true;
    events?.close();
    clearInterval(tick);
    el.remove();
    consoles.delete(el);
    onClose();
    changed();
  };
  close.addEventListener("click", () => el.close());
  start();
  return el;
}
