// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Zen v2's page. One event stream per chat carries everything - the reply as it is written, its thinking and tools,
// the questions and approvals it waits on, and what the user typed while it worked.
// The page renders; it never adds content of its own: only what a reply places is shown (render.js).

import { redrawCharts } from "./charts.js";
import { $, confirmDialog, copyText, fileSize, h, load, promptDialog, save, svg, toast } from "./util.js";
import { wireViewer } from "./viewer.js";
import { fileUrl, redrawDiagrams, renderReply } from "./render.js";
import { hooks as mentionHooks, wireMention } from "./mention.js";
import { hooks as pinHooks, isPinned, pinsChanged, renderPins, togglePin } from "./pins.js";

const S = { ws: null, chat: null, source: null, busy: false, attached: [], pointed: [], files: [], turns: new Map(),
            chips: new Map(), live: null, levels: [], cardEls: new Map() };
const thread = $("#thread"), scroller = $("#scroller"), input = $("#input");

// ---------------------------------------------------------------- the server
async function api(path, options = {}) {
  const r = await fetch(path, options);
  if (!r.ok) {
    let said = `${r.status} ${r.statusText}`;
    try { said = (await r.json()).detail || said; } catch {}
    throw new Error(said);
  }
  return r.status === 204 ? null : r.json();
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" },
                                         body: JSON.stringify(body ?? {}) });

// ---------------------------------------------------------------- start
async function boot() {
  wireViewer();
  wireComposer();
  wireFiles();
  wireMention();
  mentionHooks.files = () => S.files.filter(f => !f.path.startsWith("work/"));
  mentionHooks.point = path => { if (!S.pointed.includes(path)) S.pointed.push(path); showTray(); };
  pinHooks.chat = () => S.chat;
  pinHooks.put = pins => api(`/api/chats/${S.chat.id}/pins`, { method: "PUT", headers: { "Content-Type": "application/json" },
                                                              body: JSON.stringify({ pins }) });
  pinHooks.open = path => window.open(fileUrl(S.ws.id, path), "_blank", "noopener");
  $("#themeBtn").onclick = toggleTheme;
  $("#newChat").onclick = () => newChat();
  $("#modelState").onclick = connect;
  await status();
  let spaces = await api("/api/workspaces");
  if (!spaces.length) spaces = [await post("/api/workspaces", { name: "My project" })];
  S.ws = spaces.find(w => w.id === load("zen2.ws")) || spaces[0];
  save("zen2.ws", S.ws.id);
  $("#projectName").textContent = S.ws.name;
  $("#projectTile").textContent = S.ws.name[0].toUpperCase();
  const chats = await loadChats();
  const last = chats.find(c => c.id === load("zen2.chat")) || chats[0];
  refreshFiles();
  last ? openChat(last.id) : newChat();
}

async function status() {
  try {
    const s = await api("/api/status");
    S.levels = s.levels;
    const pill = $("#modelState");
    pill.textContent = s.model === "ready" ? s.message.replace(/-00001-of-\d+$/, "").replace(/-UD-.*$/, "")
      : s.model === "loading" ? "Model loading…"
      : "Connect the model";
    pill.classList.toggle("down", s.model !== "ready");
    $("#helloNotice").hidden = s.model === "ready";
    $("#helloNotice").textContent = s.model === "ready" ? "" : s.message;
    fillLevels();
  } catch (e) { toast(`Status: ${e.message}`, true); }
}

async function connect() {
  const code = await promptDialog("Connect the model", "Paste the Zen code the Kaggle notebook printed in its last cell.", "", "Connect");
  if (!code) return;
  try {
    const out = await post("/api/zen-code", { code });
    toast(`Connected: ${out.model}`);
    status();
  } catch (e) { toast(e.message, true); }
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  save("zen.theme", next);
  redrawCharts();
  redrawDiagrams();
}

// ---------------------------------------------------------------- the thinking level: the user's choice
function fillLevels() {
  const select = $("#level");
  if (select.options.length) return;
  for (const l of S.levels) select.append(h("option", { value: l.value, title: l.hint }, l.label));
  select.value = load("zen2.level") || "low";
  select.onchange = () => {
    save("zen2.level", select.value);
    const l = S.levels.find(x => x.value === select.value);
    $("#levelHint").textContent = `${l?.label}: ${l?.hint}. Changing the level makes Zen re-read this chat once.`;
  };
}

// ---------------------------------------------------------------- chats
async function loadChats() {
  const chats = await api(`/api/workspaces/${S.ws.id}/chats`);
  const list = $("#chatList");
  list.replaceChildren(...chats.map(c => {
    const row = h("div", { class: `chat-row${S.chat?.id === c.id ? " active" : ""}`, role: "button", tabindex: "0" },
      h("span", { class: "chat-name" }, c.title));
    const del = h("button", { class: "icon-btn chat-del", type: "button", title: "Delete chat", html: svg("trash") });
    del.onclick = async e => {
      e.stopPropagation();
      if (!await confirmDialog("Delete this chat?", "Its messages go, and it leaves Zen's search.", "Delete")) return;
      await api(`/api/chats/${c.id}`, { method: "DELETE" });
      if (S.chat?.id === c.id) newChat(); else loadChats();
    };
    row.append(del);
    row.onclick = () => openChat(c.id);
    return row;
  }));
  return chats;
}

async function newChat() {
  const chat = await post(`/api/workspaces/${S.ws.id}/chats`);
  await openChat(chat.id);
}

async function openChat(id) {
  S.source?.close();
  S.turns.clear(); S.chips.clear(); S.cardEls.clear(); S.live = null;
  thread.replaceChildren();
  const { chat, messages } = await api(`/api/chats/${id}/messages`);
  S.chat = chat;
  renderPins();
  save("zen2.chat", id);
  $("#chatTitle").textContent = chat.title;
  document.body.classList.toggle("empty", messages.length === 0);
  const answered = new Set(messages.filter(m => m.kind === "tool").map(m => m.tool_call_id));
  for (const m of messages) show(m, { replay: true, answered });
  setBusy(false);
  follow(id);
  loadChats();
  stick(true);
}

function follow(id) {
  const source = new EventSource(`/api/chats/${id}/stream`);
  source.onmessage = e => { try { onEvent(JSON.parse(e.data)); } catch (err) { console.error(err); } };
  S.source = source;
}

// ---------------------------------------------------------------- what the stream says
function onEvent(e) {
  switch (e.type) {
    case "message": return show({ ...e.message, kind: e.kind, turn: e.turn, id: e.id });
    case "turn":
      if (e.state === "running") { liveOf(e.turn); setBusy(true); }
      else { endLive(e.turn); setBusy(false); if (e.state === "stopped") note(e.turn, "Stopped."); loadChats(); refreshFiles(); }
      return;
    case "progress": return e.total > 2000 && liveSay(`Reading the conversation… ${Math.round(100 * e.done / e.total)}%`);
    case "thinking": return liveThink(e.text);
    case "text": return liveText(e.text);
    case "tool": return e.status === "running" && liveSay(`Using ${e.name}…`);
    case "call": return liveSay(`Writing ${e.name} (${fileSize(e.chars)})…`);
    case "card":
      if (e.state === "waiting") cardEl(e.card, null, false);
      else S.cardEls.get(e.id)?.classList.add("answered");
      return;
    case "pins": return pinsChanged(e.pins);
    case "error": return toast(e.message, true);
  }
}

// ---------------------------------------------------------------- messages
function turnEl(turn) {
  if (!S.turns.has(turn)) {
    const el = h("div", { class: "reply turn" }, h("div", { class: "steps-line" }), h("div", { class: "flow" }));
    thread.append(el);
    S.turns.set(turn, el);
  }
  return S.turns.get(turn);
}

function show(m, { replay = false, answered = new Set() } = {}) {
  document.body.classList.remove("empty");
  if (m.kind === "user" || m.kind === "steer") {
    // what the user typed (the message the model reads also carries the app's notes: the workspace, a cut)
    const said = m.text ?? String(m.content).replace(/^\[[^\]]+\]\s*/, "").split(/\n\[Attached: /)[0];
    const attached = m.attached || [];
    const el = h("div", { class: `user enter${m.kind === "steer" ? " steer" : ""}` }, h("p", {}, said));
    if (attached.length) el.prepend(h("div", { class: "user-files" }, ...attached.map(p =>
      h("a", { class: "chip", href: fileUrl(S.ws.id, p), target: "_blank" }, p))));
    if (m.kind === "user") { thread.append(el); turnEl(m.turn); }
    else {  // sent while the turn ran: it joined the turn between two steps, so it shows there
      const flow = turnEl(m.turn).querySelector(".flow");
      flow.insertBefore(el, S.live?.turn === m.turn ? S.live.el : null);
    }
  } else if (m.kind === "assistant") {
    const turn = turnEl(m.turn);
    for (const c of m.tool_calls || []) {
      const chip = h("span", { class: "step-chip", title: c.function.arguments.slice(0, 400) }, stepName(c));
      if (replay && !answered.has(c.id) && c.function.name !== "ask_user") chip.classList.add("failed");
      turn.querySelector(".steps-line").append(chip);
      S.chips.set(c.id, chip);
    }
    if (m.content) {  // words before a tool call are part of the reply too (a diagram, a table): rendered the same
      endLive(m.turn);
      const answer = renderReply(m.content, S.ws.id);
      turn.querySelector(".flow").append(answer);
      if (!(m.tool_calls || []).length) {
        const copy = h("button", { class: "icon-btn", type: "button", title: "Copy", html: svg("copy") });
        copy.onclick = () => copyText(m.content, copy);
        turn.querySelector(".flow").append(h("div", { class: "meta" }, copy));
      } else if (S.busy) {
        liveOf(m.turn);  // the turn goes on: its live line comes back under what was written
      }
    }
  } else if (m.kind === "tool") {
    const chip = S.chips.get(m.tool_call_id);
    if (chip && /"status": "(failed|invalid)"/.test(m.content)) chip.classList.add("failed");
  } else if (m.kind === "card") {
    cardEl(m.card, m.turn, answered.has(m.card.call_id));
  }
  if (!replay) stick();
}

const stepName = c => {
  let a = {};
  try { a = JSON.parse(c.function.arguments || "{}"); } catch {}
  const what = a.path || a.url || a.query || a.title || "";
  return `${c.function.name}${what ? " · " + String(what).slice(0, 40) : ""}`;
};

function note(turn, text) { turnEl(turn).querySelector(".flow").append(h("p", { class: "muted" }, text)); }

// ---------------------------------------------------------------- the reply being written
function liveOf(turn) {
  if (S.live?.turn === turn) return S.live;
  endLive();
  const el = h("div", { class: "live" }, h("div", { class: "live-head" },
    h("svg", { class: "loader", viewBox: "0 0 24 24", html: '<use href="#phase"/>' }), h("span", { class: "live-say" }, "Thinking…")),
    h("details", { class: "live-think" }, h("summary", {}, "Thinking"), h("pre", {})), h("div", { class: "live-text answer md" }));
  turnEl(turn).querySelector(".flow").append(el);
  S.live = { turn, el, text: "", timer: null };
  return S.live;
}
const liveSay = text => S.live && (S.live.el.querySelector(".live-say").textContent = text);
function liveThink(text) {
  if (!S.live) return;
  liveSay("Thinking…");
  S.live.el.querySelector(".live-think pre").textContent += text;
}
function liveText(text) {
  if (!S.live) return;
  S.live.text += text;
  liveSay("Writing…");
  clearTimeout(S.live.timer);
  S.live.timer = setTimeout(() => {
    if (!S.live) return;
    S.live.el.querySelector(".live-text").replaceChildren(renderReply(S.live.text, S.ws.id));
    stick();
  }, 120);
}
function endLive(turn = null) {
  if (!S.live || (turn && S.live.turn !== turn)) return;
  clearTimeout(S.live.timer);
  S.live.el.remove();
  S.live = null;
}

// ---------------------------------------------------------------- questions and approvals
function cardEl(card, turn, answered) {
  if (S.cardEls.has(card.id)) return;
  const el = h("div", { class: `card ask-card${answered ? " answered" : ""}` });
  const answer = async body => {
    el.classList.add("answered");
    try { await post(`/api/chats/${S.chat.id}/answer`, body); } catch (e) { toast(e.message, true); el.classList.remove("answered"); }
  };
  if (card.type === "approval") {
    const yes = h("button", { type: "button", class: "primary" }, "Allow");
    const no = h("button", { type: "button" }, "Don't");
    yes.onclick = () => answer({ approved: true });
    no.onclick = () => answer({ approved: false });
    el.append(h("p", {}, h("b", {}, "Zen asks: "), card.summary), h("div", { class: "card-buttons" }, yes, no));
  } else {
    el.append(h("p", {}, card.question), h("div", { class: "card-buttons" }, ...(card.options || []).map(o => {
      const b = h("button", { type: "button" }, o);
      b.onclick = () => answer({ choice: o });
      return b;
    })), h("small", { class: "muted" }, "Or type your own answer below."));
  }
  (turn ? turnEl(turn).querySelector(".flow") : (S.live?.el.parentElement || thread)).append(el);
  S.cardEls.set(card.id, el);
  stick();
}

// ---------------------------------------------------------------- the composer
function wireComposer() {
  const form = $("#composer");
  form.onsubmit = async e => {
    e.preventDefault();
    const text = input.value.trim();
    if (S.busy && !text) return post(`/api/chats/${S.chat.id}/stop`);
    if (!text) return;
    input.value = "";
    autosize();
    try {
      const attached = [...await uploadAttached(), ...S.pointed.splice(0)];  // uploaded now, and pointed at with @
      showTray();
      await post(`/api/chats/${S.chat.id}/messages`, { text, level: $("#level").value, attached });
    } catch (err) { toast(err.message, true); input.value = text; }
  };
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } });
  input.addEventListener("input", autosize);
  $("#attachBtn").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = e => { S.attached.push(...e.target.files); e.target.value = ""; showTray(); };
}

function showTray() {
  const tray = $("#tray");
  tray.hidden = !S.attached.length && !S.pointed.length;
  $("#composer").classList.toggle("has-files", !tray.hidden);  // the chips get their own row (v1's layout)
  tray.replaceChildren(...S.pointed.map((p, i) => {
    const x = h("button", { type: "button", class: "chip-x", html: svg("cross") });
    x.onclick = () => { S.pointed.splice(i, 1); showTray(); };
    return h("span", { class: "chip pointed", title: `${p}: already here - it goes with this message` }, `@${p}`, x);
  }), ...S.attached.map((f, i) => {
    const x = h("button", { type: "button", class: "chip-x", html: svg("cross") });
    x.onclick = () => { S.attached.splice(i, 1); showTray(); };
    return h("span", { class: "chip" }, f.name, x);
  }));
}

async function uploadAttached() {
  const paths = [];
  for (const f of S.attached.splice(0)) paths.push((await upload(f)).path);
  showTray();
  return paths;
}

async function upload(file) {
  const body = new FormData();
  body.append("file", file);
  return api(`/api/workspaces/${S.ws.id}/files`, { method: "POST", body });
}

function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 220) + "px"; }
function setBusy(busy) { S.busy = busy; document.body.classList.toggle("busy", busy); $("#sendBtn").classList.toggle("stop", busy); }
function stick(force = false) {
  const near = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 160;
  if (force || near) scroller.scrollTop = scroller.scrollHeight;
}

// ---------------------------------------------------------------- files
function wireFiles() {
  const open = () => { document.body.classList.add("drawer-open"); fillFiles(); };
  const close = () => document.body.classList.remove("drawer-open");
  $("#filesBtn").onclick = open;
  $("#drawerClose").onclick = close;
  $("#drawerScrim").onclick = close;
  $("#drawerAdd").onclick = () => {
    const pick = h("input", { type: "file", multiple: true });
    pick.onchange = async () => { for (const f of pick.files) { try { await upload(f); } catch (e) { toast(e.message, true); } } fillFiles(); };
    pick.click();
  };
  $("#clearWork").onclick = async () => {
    if (!await confirmDialog("Delete Zen's scratch files?", "Everything in work/ goes. Your files and the results stay.", "Delete")) return;
    const out = await api(`/api/workspaces/${S.ws.id}/working`, { method: "DELETE" });
    toast(`${out.deleted} scratch files deleted`);
    fillFiles();
  };
}

async function refreshFiles() {  // the @ menu's list, kept current
  try { S.files = await api(`/api/workspaces/${S.ws.id}/files`); } catch { /* the next refresh tries again */ }
  return S.files;
}

async function fillFiles() {
  const files = await refreshFiles();
  $("#drawerSub").textContent = `${files.length} files`;
  $("#drawerBody").replaceChildren(...files.map(f => {
    const del = h("button", { class: "icon-btn", type: "button", title: "Delete", html: svg("trash") });
    del.onclick = async () => {
      if (!await confirmDialog(`Delete ${f.path}?`, "It can't be undone.", "Delete")) return;
      await api(`/api/workspaces/${S.ws.id}/files/${f.path.split("/").map(encodeURIComponent).join("/")}`, { method: "DELETE" });
      fillFiles();
    };
    const pin = h("button", { class: `icon-btn pin-act${isPinned(f.path) ? " on" : ""}`, type: "button", html: svg("pin"),
                              title: isPinned(f.path) ? "Unpin from this chat" : "Pin to this chat: what in it matches each message goes with it" });
    pin.onclick = () => togglePin(f.path).then(fillFiles);
    return h("div", { class: `file-row${f.path.startsWith("work/") ? " scratch" : ""}` },
      h("a", { href: fileUrl(S.ws.id, f.path), target: "_blank" }, f.path),
      h("small", { class: "muted" }, `${fileSize(f.bytes || 0)}${f.by === "user" ? " · yours" : ""}`),
      f.path.startsWith("work/") ? null : pin, del);
  }));
}

boot();
