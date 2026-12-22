// SPDX-License-Identifier: Apache-2.0
// Zen's page: the intro, the theme, projects and their chats, the start screen, the message box, and a
// reply as it streams (or as a saved chat replays through the same calls).

import { api, detail, KEYS, send, serverEvents, state, API } from "./api.js";
import { closeAsk, decision, openAsk } from "./ask.js";
import { arrange, openFence, readyText } from "./answer.js";
import { finishAnswer, onDrawn, passagesEl, redrawDiagrams, webSourcesEl } from "./cards.js";
import { forgetCharts, redrawCharts } from "./charts.js";
import { consoles } from "./console.js";
import { attachedCount, closeAsked, closeDrawer, closeFile, drawerOpen, fileOpen, fillDrawer, forgetSent, hooks, offerFollowUps, openDrawer, openItem, point, reattachConsoles, refreshOpen, runsChanged, sendFiles, sentFiles, takeSent, unsaved, wireFiles } from "./files.js";
import { hooks as mentionHooks, wireMention } from "./mention.js";
import { hooks as pinHooks, pinsFromZen, renderPins } from "./pins.js";
import { LOADER, activityEl, loadTools, traceEl } from "./steps.js";
import { $, addCaret, age, cap, closeDialog, confirmDialog, dialogOpen, h, host, load, markdown, plural, polish, prettyModel, promptDialog, save, showDialog, svg, toast, copyText, projectHue } from "./util.js";
import { wireViewer } from "./viewer.js";
import { wireLevel } from "./level.js";
import { wireTips } from "./tips.js";

const thread = $("#thread"), scroller = $("#scroller"), input = $("#input"), composer = $("#composer");

/* ═══ Theme: dark until the user picks one ════════ */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  // an installed app's title bar takes the page's colour: one surface (Zen-harness.exe's window is told below instead)
  let bar = document.querySelector('meta[name="theme-color"]');
  if (!bar) document.head.append(bar = h("meta", { name: "theme-color" }));
  bar.content = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  window.chrome?.webview?.postMessage("theme:" + bar.content);  // Zen-harness.exe's own window, behind the page
  if (window.Chart) redrawCharts();
  redrawDiagrams();
}
// Zen-harness.exe's Edge window draws its own title bar, dark or light as it opens: the server keeps the pick for it
const tellWindow = theme => send("PUT", "/window-theme", { theme }).catch(() => {});
applyTheme(load(KEYS.theme) || "dark");
if (load(KEYS.theme)) tellWindow(load(KEYS.theme));
// The switch as one change: the page fades from one theme to the other, and nothing animates its own colours meanwhile
// (2026-12-06: for half a second, some parts had switched and others were still sliding over - the page looked broken)
$("#themeBtn").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  save(KEYS.theme, next);
  const root = document.documentElement;
  const swap = () => {
    root.classList.add("theme-swap");
    applyTheme(next);
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-swap")));
  };
  if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(swap);
  else swap();
  tellWindow(next);
});

/* ═══ Zen-harness.exe's own window: the page is its title bar (index.html's .winbar). Its buttons and its top edge ask
   the window; it says back whether it is maximized (the middle button restores then) and active. ═══ */
const zenWindow = window.chrome?.webview;
if (zenWindow) {
  const root = document.documentElement, max = $("#winMax");
  $("#winMin").addEventListener("click", () => zenWindow.postMessage("minimize"));
  max.addEventListener("click", () => zenWindow.postMessage("maximize"));
  $("#winClose").addEventListener("click", () => zenWindow.postMessage("close"));
  for (const edge of document.querySelectorAll(".win-edge"))
    edge.addEventListener("pointerdown", e => { if (e.button === 0) zenWindow.postMessage("size:" + edge.dataset.edge); });
  zenWindow.addEventListener("message", e => {
    const [what, on] = String(e.data).split(":");
    if (what === "maximized") {
      root.classList.toggle("win-max", on === "1");
      max.title = on === "1" ? "Restore" : "Maximize";
      max.setAttribute("aria-label", max.title);
    }
    if (what === "active") root.classList.toggle("win-inactive", on === "0");
    if (what === "quit?") askQuit(on === "1");
  });
  // Closing asks first, whatever asked for it - the ✕, Alt + F4, the taskbar: the window asks the page ("quit?"), which
  // says it is asking (a frozen page says nothing: the window closes without it, Zen.cs) and, on a yes, "quit". What
  // quitting would cost is said as it is now. last: this window runs Zen, closing it ends everything - a second
  // window's closing ends nothing but unsaved edits.
  const quit = $("#quit");
  function askQuit(last) {
    zenWindow.postMessage("asking");
    if (quit.open) return;
    const file = unsaved(), programs = [...consoles].filter(el => el.run?.state === "running").length;
    const costs = [
      last && (state.busy && !state.pending || state.chats.some(c => c.running)) && "Zen is still working on an answer: quitting stops it.",
      last && programs && (programs === 1 ? "A program is still running in the console: quitting stops it."
        : `${programs} programs are still running in the console: quitting stops them.`),
      file && `${file} has changes that aren't saved.`,
    ].filter(Boolean);
    $("#quitTitle").textContent = last ? "Quit Zen?" : "Close this window?";
    $("#quitYes").textContent = last ? "Quit" : "Close";
    $("#quitText").textContent = costs.join(" ") || (last ? "Your chats and files are saved." : "Zen stays open in its other window.");
    quit.returnValue = "";
    quit.showModal();
    $("#quitNo").focus();  // Enter, pressed without looking, keeps Zen open
  }
  quit.addEventListener("close", () => { if (quit.returnValue === "quit") zenWindow.postMessage("quit"); });
  quit.addEventListener("pointerdown", e => { if (e.target === quit) quit.close(); });  // beside it: not now
  // its keys are its own: Esc answers it, and doesn't also stop the answer or close a panel behind it
  addEventListener("keydown", e => {
    if (!quit.open) return;
    e.stopImmediatePropagation();
    if (e.key === "Escape") { e.preventDefault(); quit.close(); }
  }, true);
  document.addEventListener("fullscreenchange", () => root.classList.toggle("win-full", !!document.fullscreenElement));
}

/* ═══ The intro: once a session, its picture and its sound started together; a click or a key skips it ═══ */
// The animation waits on its first frame (black) for the sound to be decoded and the font loaded - at most HOLD_MS -
// then both start in the same frame. A sound not ready by then (or a window that may not play it) leaves the intro silent
// rather than late: 2026-12-08, in the Windows app the sound sometimes trailed the picture, or the picture ran ahead.
const HOLD_MS = 900;
function playIntro() {
  const intro = $(".intro");
  let seen = false;
  try { seen = sessionStorage.getItem("zen.intro") === "1"; sessionStorage.setItem("zen.intro", "1"); } catch {}
  if (!intro || seen || matchMedia("(prefers-reduced-motion: reduce)").matches) { intro?.remove(); document.body.classList.add("landed"); return; }
  intro.hidden = false;
  let sound = null, gone = false, shift = [];
  const ready = (async () => {  // the sound, decoded and able to play; null if it can't
    try {
      const context = new AudioContext();
      const [buffer] = await Promise.all([
        fetch("/static/sounds/startup.ogg").then(r => r.arrayBuffer()).then(data => context.decodeAudioData(data)),
        document.fonts?.ready]);
      await context.resume().catch(() => {});
      if (context.state === "running") return { context, buffer };
      await context.close();
    } catch { /* a silent intro is still an intro */ }
    return null;
  })();
  const late = new Promise(done => setTimeout(() => done("late"), HOLD_MS));
  Promise.race([ready, late]).then(got => requestAnimationFrame(() => {
    if (gone) { if (got && got !== "late") got.context.close().catch(() => {}); return; }  // skipped while it waited
    if (got && got !== "late") {
      const source = got.context.createBufferSource(), gain = got.context.createGain();
      source.buffer = got.buffer;
      source.connect(gain).connect(got.context.destination);
      source.onended = () => got.context.close();
      source.start();
      sound = { context: got.context, gain };
    } else ready.then(r => r?.context.close().catch(() => {}));  // too late to be in time: the picture goes on alone
    intro.classList.remove("hold");  // the same frame as the sound's start
    // and the page, whichever is under it, shifts up into place as the intro fades (its last 0.67 s, app.css)
    shift = [...document.querySelectorAll(".side, .main, .projects")].map(el => el.animate([{ transform: "translateY(16px)" }, { transform: "none" }],
      { delay: 2530, duration: 670, easing: "cubic-bezier(.2, .7, .2, 1)", fill: "backwards" }));
  }));
  const done = () => { gone = true; intro.remove(); removeEventListener("pointerdown", skip, true); removeEventListener("keydown", skip, true); };
  const skip = () => {
    document.body.classList.add("landed");
    shift.forEach(a => a.cancel());
    if (sound) { sound.gain.gain.setTargetAtTime(0, sound.context.currentTime, .04); setTimeout(() => sound.context.close().catch(() => {}), 300); }
    done();
  };
  addEventListener("pointerdown", skip, true);
  addEventListener("keydown", skip, true);
  intro.addEventListener("animationend", e => { if (e.target === intro) { document.body.classList.add("landed"); done(); } });
}

/* ═══ The model's state ═════════════════════════════════════════════════ */
// The dot in the header is always there: green ready, amber loading, red when the model or this app's server can't
// be reached - its words beside it only when it isn't ready; checked often until it is, then now and then (a tunnel
// can drop at any time), and again right after a reply failed.
const STATE_WORDS = { loading: "Model loading", down: "Model unreachable", offline: "Server offline" };
async function refreshStatus() {
  let s;
  try { s = await api("/status"); }
  catch { s = { ready: false, state: "offline", reachable: false, message: "This app's server isn't running. Start it, then reload this page." }; }
  s.reachable ??= true;
  s.state ??= s.ready ? "ready" : "down";
  state.status = s;
  const chip = $("#modelState");
  chip.hidden = false;
  chip.className = `model-state ${s.state}`;
  chip.textContent = STATE_WORDS[s.state] || "";
  chip.title = s.ready ? `${prettyModel(s.model)} - ready` : s.message || "";
  chip.setAttribute("aria-label", s.ready ? `Model ready: ${prettyModel(s.model)}` : `${STATE_WORDS[s.state]}: ${s.message || ""}`);
  // the model's state is the header dot's hint, not the project's (2026-12-06: the project's corner said "Qwen4 35B A3B
  // UD, running on Kaggle" when pointed at): where it runs joins the dot's words
  if (s.ready) chip.title = `${prettyModel(s.model)} - ready, running ${s.where || "on its server"}`;
  renderHello();
  clearTimeout(state.poll);
  state.poll = setTimeout(refreshStatus, s.ready ? 30000 : 5000);
  updateComposer();
  offerSettings(s);
}

/* ═══ The model: Qwen 4 on the Kaggle notebook ═══════════════════════════ */
// v2 runs on one endpoint (zen-v2/04): the notebook's last cell prints a Zen code - its address and password in one
// line - and Zen tries it before saving it; the chat carries on, no restart. (v1 chose between Kaggle, this PC and a
// cloud here.)
// The dialog says first how things are now (2026-12-06: it always showed an empty field and "Connect", even while
// connected): connected - the model and where it runs, Done, and a new code only to switch notebooks; not connected -
// why, and the code to paste.
async function openSettings(error = "") {
  settingsOffered = true;  // opened now: the first-run offer (offerSettings, from refreshStatus) mustn't open a second
  await refreshStatus().catch(() => {});
  const s = state.status || {}, on = !!s.ready;
  const NOW = { ready: ["ok", "Connected"], loading: ["wait", "Model loading"], down: ["off", "Not connected"],
    offline: ["off", "This app's server is off"] };
  const [tone, said] = NOW[s.state] || NOW.down;
  const now = h("div", { class: `model-now ${tone}` }, h("span", { class: "dot" }), h("div", {},
    h("b", {}, said), h("small", {}, on ? `${prettyModel(s.model)} · running ${s.where || "on its server"}` : s.message || "")));
  const field = h("input", { spellcheck: "false", autocomplete: "off",
    placeholder: on ? "Paste a new Zen code to switch notebooks" : "zen1.… from the notebook's last cell" });
  const err = h("p", { class: "settings-error", role: "alert", hidden: !error }, error);
  // Pictures: the free Pollinations key generate_image needs, saved here into the same settings file and used at once
  // (2026-12-08: the Windows app had no way to give it but editing settings.env by hand). The page only learns
  // whether one is set, never the key.
  const pics = !!s.pictures;
  const keyField = h("input", { type: "password", spellcheck: "false", autocomplete: "off",
    placeholder: pics ? "Saved - paste a new key to change it" : "sk_… from enter.pollinations.ai/keys" });
  const form = h("div", { class: "settings" }, now,
    h("p", { class: "pane-lede" }, on
      ? "To move Zen to a new notebook session, paste the Zen code it prints. Your chats carry on."
      : "Start the notebook kaggle/zen-qwen4-server.ipynb on Kaggle. Its last cell prints a Zen code: paste it here."),
    h("label", { class: "field" }, h("span", {}, "Zen code"), field,
      h("small", {}, "Zen tests it before saving. The password inside stays on this computer.")),
    h("label", { class: "field" }, h("span", {}, "Pictures key"), keyField,
      h("small", {}, pics ? "On: Zen can make pictures. The key stays on this computer."
        : "Off: a free key from enter.pollinations.ai/keys lets Zen make pictures. It stays on this computer.")), err);
  for (const f of [field, keyField]) f.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("#dialogOk").click(); } });
  const ok = $("#dialogOk");
  const typed = () => [field.value.trim(), keyField.value.trim()];
  const idle = () => { const [code, key] = typed(); return on && !code && !key; };  // connected, nothing pasted: the button closes
  const label = () => {
    const [code, key] = typed();
    ok.textContent = idle() ? "Done" : code ? (on ? "Switch" : "Connect") : key ? "Save" : "Connect";
    $("#dialogCancel").hidden = idle();  // Done closes it already
  };
  field.addEventListener("input", label);
  keyField.addEventListener("input", label);
  const closed = showDialog({ title: "Model settings", text: "", ok: "Connect", extra: form });
  label();
  setTimeout(() => field.focus(), 30);
  ok.onclick = async () => {
    if (idle()) { $("#dialogCancel").onclick?.(); return; }  // closes it (closeDialog would click this very button)
    const [code, key] = typed();
    if (!code && !key) { err.textContent = "Paste the Zen code first."; err.hidden = false; return; }
    ok.disabled = true;
    ok.textContent = code ? "Connecting…" : "Saving…";
    err.hidden = true;
    try {
      if (key) await send("PUT", "/pictures-key", { key });
      const r = code ? await send("POST", "/zen-code", { code }) : null;
      ok.disabled = false;
      closeDialog();
      toast(r ? `Connected: ${prettyModel(r.model)}` + (key ? " · pictures on" : "") : "Pictures key saved: Zen can make pictures");
      refreshStatus();
    } catch (e) {
      ok.disabled = false;
      label();
      err.textContent = e.message;
      err.hidden = false;
    }
  };
  await closed;
  ok.disabled = false;
}
$("#modelState").addEventListener("click", () => openSettings());
$("#settingsBtn").addEventListener("click", () => openSettings());

// The first run (no Zen code saved yet): Settings opens by itself, once, after the intro. A notebook that is only asleep
// says so on the dot and the start screen instead (v1 asked once, too: a dialog at every load was in the way).
let settingsOffered = false;
async function offerSettings(s) {
  if (settingsOffered || s.ready || s.connected || s.state !== "down") return;
  settingsOffered = true;
  while (!document.body.classList.contains("landed")) await new Promise(r => setTimeout(r, 200));
  if (!dialogOpen()) openSettings();
}

$("#level")?.addEventListener("change", e => save("zen.level", e.target.value));
if ($("#level") && load("zen.level")) $("#level").value = load("zen.level");

/* ═══ Projects (workspaces on the server) ═══════════════════════════════ */
const initial = name => (name.trim()[0] || "P").toUpperCase();
// The address keeps the open project and chat (#project=…&chat=…): a reload or a saved link lands there
const place = () => new URLSearchParams(location.hash.slice(1));
function mark() {
  const at = state.ws ? `#project=${state.ws.id}${state.chat ? `&chat=${state.chat.id}` : ""}` : " ";
  if (location.hash !== at.trim()) history.replaceState(null, "", at.trim() || location.pathname);
}
// A link pasted or an address edited in this tab goes there (the page's own moves replace the address: no event)
// (a project or chat made since the page loaded - in another tab, by a script - is looked up first: before, its link
// did nothing, and the old project stayed open)
addEventListener("hashchange", async () => {
  const p = place(), project = p.get("project"), chat = p.get("chat");
  if (project && project !== state.ws?.id) {
    if (!state.workspaces?.some(w => w.id === project)) state.workspaces = await api("/workspaces").catch(() => state.workspaces);
    if (state.workspaces?.some(w => w.id === project)) await selectWorkspace(project);
  } else if (chat && chat !== state.chat?.id) {
    if (!state.chats?.some(c => c.id === chat)) await loadChats();
    if (state.chats?.some(c => c.id === chat)) await openChat(chat);
  }
});
async function loadWorkspaces(prefer) {
  state.workspaces = await api("/workspaces");
  const id = [prefer, place().get("project"), load(KEYS.ws)].find(w => w && state.workspaces.some(x => x.id === w));
  if (id) await selectWorkspace(id);
  else showProjects();
}

// "used today", "used yesterday", "used 3 days ago", then the date
function used(iso) {
  const t = Date.parse(iso || "");
  if (Number.isNaN(t)) return "";
  const days = Math.floor((new Date().setHours(0, 0, 0, 0) - new Date(t).setHours(0, 0, 0, 0)) / 864e5);
  return days <= 0 ? "used today" : days === 1 ? "used yesterday" : days < 7 ? `used ${days} days ago`
    : `used ${new Date(t).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}

function showProjects() {
  detach();
  closeAsk(true);
  closeFile();
  closeDrawer();
  document.title = "Zen";  // no chat open here (the last one's name stayed on the tab)
  document.body.classList.add("picking");
  const list = $("#projectList");
  const card = w => {
    const open = () => selectWorkspace(w.id);
    const more = h("button", { class: "icon-btn p-more", type: "button", title: "More", "aria-label": `More for ${w.name}`, html: svg("more") });
    more.addEventListener("click", e => { e.stopPropagation(); projectMenu(more, w); });
    const stats = h("div", { class: "p-stats" }, w.chats ? plural(w.chats, "chat") : "No chats yet");
    const last = h("div", { class: "p-last" });
    const el = h("div", { class: "project", role: "button", tabindex: "0", onclick: open, onkeydown: e => { if (e.key === "Enter" && e.target === el) open(); } },
      h("div", { class: "p-top" }, h("span", { class: "tile", style: `--hue: ${projectHue(w.id)}` }, initial(w.name)), more),
      h("div", { class: "p-name", title: w.name }, w.name), stats, last,
      h("div", { class: "p-used" }, cap(used(w.updated_at))));
    // what's inside: its files and its latest chat, filled in once they arrive (its own notes, agent.md, aren't counted:
    // a new project read "1 file")
    Promise.all([api(`/workspaces/${w.id}/items`).catch(() => null), api(`/workspaces/${w.id}/chats`).catch(() => null)]).then(([items, chats]) => {
      const files = items?.filter(i => !i.memory).length;
      if (items) stats.textContent = [w.chats ? plural(w.chats, "chat") : "No chats yet", files ? plural(files, "file") : ""].filter(Boolean).join(" · ");
      if (chats?.length) last.replaceChildren(h("span", { html: svg("chat") }), h("span", { class: "t" }, chats[0].title));
    });
    return el;
  };
  const add = h("button", { class: "project new", type: "button", onclick: newProject },
    h("span", { class: "p-plus", html: svg("plus") }), h("div", { class: "p-name" }, "New project"),
    h("div", { class: "p-stats" }, "Its own chats, files and notes"));
  list.replaceChildren(...state.workspaces.map(card), add);
  $("#projectsLede").textContent = state.workspaces.length ? "Pick up where you left off, or start something new." : "Start your first project: its chats, files and notes stay together.";
  setTimeout(() => (list.querySelector(".project") || add).focus({ preventScroll: true }), 50);
}
// A project's menu: rename, delete (the card itself opens it)
let menuEl = null;
function closeMenu() { menuEl?.remove(); menuEl = null; document.removeEventListener("pointerdown", outsideMenu, true); }
function outsideMenu(e) { if (!menuEl?.contains(e.target)) closeMenu(); }
function projectMenu(button, w) {
  if (menuEl) { closeMenu(); return; }
  const item = (icon, label, run, cls = "") => h("button", { class: `menu-item ${cls}`, type: "button", role: "menuitem",
    onclick: () => { closeMenu(); run(); } }, h("span", { html: svg(icon) }), label);
  menuEl = h("div", { class: "menu", role: "menu" }, item("pencil", "Rename", () => renameWorkspace(w)), item("trash", "Delete project", () => deleteWorkspace(w), "danger"));
  document.body.append(menuEl);
  const r = button.getBoundingClientRect();
  menuEl.style.top = `${Math.min(r.bottom + 6, innerHeight - menuEl.offsetHeight - 8)}px`;
  menuEl.style.left = `${Math.max(8, r.right - menuEl.offsetWidth)}px`;
  setTimeout(() => document.addEventListener("pointerdown", outsideMenu, true));
}
async function newProject() {
  const asked = promptDialog("New project", "A project keeps its own chats, files, tables and notes together.", "", "Create");
  $("#dialogInput").placeholder = "Project name, like Q4 sales review";
  const name = await asked;
  $("#dialogInput").placeholder = "";
  if (name?.trim()) createProject(name.trim());
}
async function createProject(name) {
  try { const ws = await send("POST", "/workspaces", { name }); await loadWorkspaces(ws.id); }
  catch (e) { toast(e.message, true); }
}
async function renameWorkspace(w) {
  const name = await promptDialog("Rename project", "", w.name);
  if (!name || name === w.name) return;
  try { await send("PATCH", `/workspaces/${w.id}`, { name }); state.workspaces = await api("/workspaces"); showProjects(); }
  catch (e) { toast(e.message, true); }
}
async function deleteWorkspace(w) {
  if (!await confirmDialog(`Delete “${w.name}”?`, "All its chats, files, tables, notes and images are removed. This can't be undone.", "Delete")) return;
  try { await api(`/workspaces/${w.id}`, { method: "DELETE" }); } catch (e) { toast(e.message, true); return; }
  if (load(KEYS.ws) === w.id) save(KEYS.ws, null);
  toast(`Deleted ${w.name}`);
  state.workspaces = await api("/workspaces");
  showProjects();
}

async function selectWorkspace(id) {
  detach();
  state.ws = state.workspaces.find(w => w.id === id);
  save(KEYS.ws, id);
  document.body.classList.remove("picking");
  $("#projectTile").textContent = initial(state.ws.name);
  $("#projectTile").style.setProperty("--hue", projectHue(state.ws.id));
  $("#projectName").textContent = state.ws.name;
  closeFile();
  await Promise.all([loadChats(), loadItems()]);
  reattachConsoles();  // its programs still running (the page reloaded, or the app reopened): back as pills
  const saved = [place().get("chat"), load(KEYS.chat)].find(c => c && state.chats.some(x => x.id === c));
  if (saved) await openChat(saved);
  else newChat();
}
function leaveProject() {
  save(KEYS.ws, null);
  save(KEYS.chat, null);
  state.ws = null; state.chat = null; state.pending = null;
  mark();
  api("/workspaces").then(list => { state.workspaces = list; showProjects(); }).catch(e => toast(e.message, true));
}

/* ═══ Chats ═════════════════════════════════════════════════════════════ */
let query = "";
async function loadChats() {
  try { state.chats = await api(`/workspaces/${state.ws.id}/chats`); } catch (e) { toast(e.message, true); }
  if (!state.chats.some(c => c.id === state.stopping && c.running)) state.stopping = null;  // its stop has gone through
  renderChats();
  clearTimeout(state.chatPoll);  // a turn running in a chat this page is not following: notice when it ends
  if (state.chats.some(c => c.running && !(state.busy && c.id === state.chat?.id))) state.chatPoll = setTimeout(loadChats, 3000);
}

function renderChats() {
  const list = $("#chatList"), shown = state.chats.filter(c => !query || c.title.toLowerCase().includes(query));
  if (!shown.length) { list.replaceChildren(h("div", { class: "chat-empty" }, query ? "No chats match" : "No chats yet")); return; }
  const groups = new Map();
  for (const c of shown) { const g = age(c.updated_at); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(c); }
  list.replaceChildren(...[...groups].flatMap(([group, chats]) => [h("div", { class: "label" }, group), ...chats.map(c => {
    const del = h("button", { class: "del", type: "button", title: "Delete chat", "aria-label": `Delete chat ${c.title}`, html: svg("trash") });
    del.addEventListener("click", e => { e.stopPropagation(); deleteChat(c); });
    return h("div", { class: `row chat-row${state.chat?.id === c.id ? " on" : ""}`, role: "button", tabindex: "0", title: c.title,
      onclick: () => openChat(c.id), onkeydown: e => { if (e.key === "Enter" && e.target === e.currentTarget) openChat(c.id); } },
      h("span", { class: "t" }, c.title),
      c.running && c.id !== state.stopping ? h("span", { class: "live", title: "Answering…", "aria-label": "Answering", html: LOADER }) : c.pending ? h("span", { class: "needs", title: "Waiting for your answer" }, "?") : null, del);
  })]));
}

function setTitle() {
  $("#chatTitle").textContent = state.chat?.title || "New chat";
  document.title = state.chat ? `${state.chat.title} · Zen` : "Zen";
  mark();
}

function newChat() {
  detach();
  closeAsk(true);
  state.chat = null;
  state.pending = null;
  save(KEYS.chat, null);
  clearThread();
  renderPins();
  showHello(true);
  renderChats();
  setTitle();
  updateComposer();
  closeSide();
  input.focus();
}

async function openChat(id, again = false) {
  if (!again && state.chat?.id === id && !document.body.classList.contains("empty")) { closeSide(); return; }  // already open
  detach();
  closeAsk(true);
  const ticket = ++state.opening;  // a newer click wins
  let data;
  try { data = await api(`/chats/${id}/messages`); }
  catch (e) { toast(e.message, true); await loadChats(); return; }
  if (ticket !== state.opening) return;
  state.chat = data.chat;
  const pins = data.chat.pins || [];  // as stored: a replayed "pins" card says what they were then
  state.pending = null;
  state.queued = data.chat.queued?.length ? { chatId: id, text: data.chat.queued.at(-1) } : null;
  save(KEYS.chat, id);
  clearThread();
  const rows = data.messages;
  showHello(!rows.length);
  if (rows.length) {
    // A turn still running (the page reloaded, or the chat was left mid-answer): all it did so far is stored, so the
    // chat is drawn as saved with its last reply kept open, and the turn's stream goes on in it
    const view = replay(rows, data.chat, data.running);
    if (data.running && view) {
      view.follow(data.running_for);
      run(`/chats/${id}/stream`, null, view);
    }
  }
  state.chat.pins = pins;
  renderPins();
  renderChats();
  setTitle();
  updateComposer();
  closeSide();
  requestAnimationFrame(() => stick(true));
}

async function deleteChat(c) {
  if (!await confirmDialog(`Delete “${c.title}”?`, "Its messages are removed and it is no longer found by recall. This can't be undone.", "Delete")) return;
  try { await api(`/chats/${c.id}`, { method: "DELETE" }); } catch (e) { toast(e.message, true); return; }
  if (state.chat?.id === c.id) newChat();
  await loadChats();
}

// Search: the row becomes a field that filters the list as you type
function openSearch() {
  $("#searchRow").hidden = true;
  $("#searchBox").hidden = false;
  $("#searchInput").focus();
}
function closeSearch() {
  query = "";
  $("#searchInput").value = "";
  $("#searchBox").hidden = true;
  $("#searchRow").hidden = false;
  renderChats();
}
const searching = () => !$("#searchBox").hidden;

/* ═══ The project's items ═══════════════════════════════════════════════ */
async function loadItems() {
  try { state.items = await api(`/workspaces/${state.ws.id}/items`); } catch { state.items = []; }
  const n = state.items.filter(i => !i.memory).length;  // what you and Zen added: the project's memory note isn't counted
  $("#filesBadge").hidden = !n;
  $("#filesBadge").textContent = n > 99 ? "99+" : n;
  $("#filesCount").textContent = n || "";
  renderHello();
  renderPins();  // their names, as the files are now
  if (drawerOpen()) fillDrawer();
  refreshOpen();  // the file open beside the chat, as it is now (Zen may have changed, moved or deleted it)
}

/* ═══ The start screen ══════════════════════════════════════════════════ */
function showHello(on) { document.body.classList.toggle("empty", on); if (on) renderHello(); }
const hideHello = () => document.body.classList.remove("empty");
function renderHello() {
  const s = state.status, user = s?.user;
  $("#helloText").textContent = `What can I help with${user ? `, ${user}` : ""}?`;
  const notice = $("#helloNotice");
  notice.hidden = !s || s.ready;
  notice.className = `notice ${s?.state || ""}`;  // its dot: amber loading, red down (as Model settings)
  if (s && !s.ready) notice.replaceChildren(h("b", {}, { loading: "The model is still loading", down: "The model can't be reached",
    offline: "This app's server isn't running" }[s.state] || "The model isn't ready"), s.message || "",
    s.state === "down" ? h("button", { class: "btn-s link-btn", type: "button", onclick: () => openSettings() }, "Model settings") : "");
  const mine = i => !/^work\//.test(i.name || "");  // not one of Zen's working files (work/)
  const tables = state.items.filter(i => i.kind === "table" && !i.parent && mine(i));
  // a document to summarise - not a page, a program or a chart (v2: an item's kind "file" covers them all)
  const files = state.items.filter(i => i.kind === "file" && !i.memory && mine(i) && /\.(pdf|docx|pptx|md|txt)$/i.test(i.name || ""));
  const ideas = [];
  if (tables[0]) ideas.push(["chart", `What stands out in ${tables[0].name}? Show a chart`]);
  if (files[0]) ideas.push(["doc", `Summarise ${files[0].name}`]);
  ideas.push(["chart", "Analyse a table"], ["globe", "What's new in the latest llama.cpp release?"], ["sun", "What's the weather like this week?"],
             ["image", "Create an image of a cosy reading corner"], ["flow", "Draw a flowchart of how a web request is served"]);
  $("#starters").replaceChildren(...ideas.filter(([, t]) => t !== "Analyse a table" || !tables.length).slice(0, 4).map(([icon, text]) =>
    h("button", { class: "starter", type: "button", onclick: () => text === "Analyse a table" ? $("#fileInput").click() : submit(text) },
      h("span", { class: "starter-ic", html: svg(icon) }), h("span", {}, text.split("_").map((part, i) => i ? ["_", h("wbr"), part] : part)))));  // a long file name breaks at its _
}

/* ═══ The thread ════════════════════════════════════════════════════════ */
function clearThread() { forgetCharts(); forgetSent(); thread.replaceChildren(); runsChanged(); }  // its consoles' programs go on: pills
const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
function stick(force = false) { if (force || state.stick) scroller.scrollTop = scroller.scrollHeight; }
scroller.addEventListener("scroll", () => {
  state.stick = nearBottom();
  $("#jump").classList.toggle("show", !state.stick && !document.body.classList.contains("empty"));
}, { passive: true });
$("#jump").addEventListener("click", () => { scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" }); state.stick = true; });
// v2: the jump button rides just above the message box, however tall it grows (files in it, several lines, or the words
// on a row of their own when the box is narrow) - app.css reads --dock-h
new ResizeObserver(([e]) => $(".main").style.setProperty("--dock-h", `${Math.round(e.target.offsetHeight)}px`)).observe($(".dock"));
onDrawn(() => stick());
// whatever makes the thread taller - the "Thinking…" line under a message just sent, a step, a picture loading - keeps
// it at the bottom while the user is there (2026-12-06: the thinking line sat at the bottom edge until the first words)
new ResizeObserver(() => stick()).observe(thread);

function addUser(text, files = null) {  // files: those a saved message was sent with
  hideHello();
  const el = h("div", { class: "user enter" }, files?.length ? sentFiles(files) : null, text ? h("p", {}, text) : null);
  thread.append(el);
  return el;
}

// The line under a reply: copy and how it ran - one line at any width (measured: "Stopped · Worked for 7m 55s · 6 steps
// · 1 didn't work · first word 94.2 s · 47 tok/s" over two lines on a phone). How long it took is in the reply's head
// when it took steps (else here); the rest - first word, speed - is on hover and in "how this answer ran". worked: {said, more, shown} (steps.js finish); answer: the words to copy.
function metaEl({ seconds, first, stats, answer, stopped, worked }) {
  const tokens = stats.reduce((n, s) => n + (s.output_tokens || 0), 0);
  const gen = stats.reduce((t, s) => t + (s.tokens_per_second ? (s.output_tokens || 0) / s.tokens_per_second : 0), 0);
  // how long and how many steps: here only when the reply has no head to say it (a plain answer)
  const said = worked?.shown ? "" : worked?.said?.replace(/^Worked for /, "") || (seconds ? `${seconds.toFixed(1)} s` : "");
  const more = [worked?.more, first != null ? `first word after ${first.toFixed(1)} s` : null,
    tokens && gen ? `${(tokens / gen).toFixed(0)} tokens a second (${tokens} written)` : null].filter(Boolean).join(" · ");
  const el = h("div", { class: "meta enter", title: more || null });
  if (answer) {
    const copy = h("button", { class: "icon-btn", type: "button", title: "Copy", "aria-label": "Copy the answer", html: svg("copy") });
    copy.addEventListener("click", () => copyText(answer, copy));
    el.append(copy);
  }
  if (stopped) el.append(h("span", { class: "stopped" }, "Stopped"));
  if (said) el.append(h("span", { class: "stats" }, said));
  return el;
}

// "[Source: ComicBook.com]" as the model writes it: shown as a small source pill
const SOURCE_TAG = /\[(?:Source|Sources):\s*([^\]\n]{1,80})\]/gi;
// A source the answer names ("Britannica", "en.wikipedia.org", "CBS News") and the page it means: one of the pages read
// or the search results of this reply - by its site or its title
const bare = s => String(s || "").toLowerCase().replace(/[^a-z0-9]/g, "");
function sourceFor(name, pages) {
  const n = bare(name);
  if (n.length < 3 || /\b\d{4}\b/.test(name)) return null;  // a date ("Nov 17 2026") names no page
  return pages.find(p => bare(host(p.url)).includes(n) || bare(p.site).includes(n)) ||
    (n.length >= 5 ? pages.find(p => bare(p.title).includes(n)) : null);
}
// "[Source: Wikipedia; iplt20.com, Nov 17 2026]": the names it gives, each to its page
const sourcesNamed = (text, pages) => [...String(text).matchAll(SOURCE_TAG)]
  .flatMap(m => m[1].split(/[;,]/)).map(s => sourceFor(s.trim(), pages)).filter(Boolean);
// A source tag opens what it names: a file of the project ("[Source: notes.pdf, p. 24]" - a PDF at its page), else the
// web page it means (2026-12-06: a click on "Wikipedia" did nothing)
document.addEventListener("click", e => {
  const tag = e.target.closest?.(".answer .cite");
  if (!tag) return;
  const said = tag.textContent.trim().toLowerCase();
  const item = (state.items || []).filter(i => i.name && said.includes(i.name.toLowerCase()))
    .sort((a, b) => b.name.length - a.name.length)[0];
  if (item) {
    const page = Number((said.match(/\bp(?:age|\.|g\.?)?\s*(\d+)/) || [])[1]) || null;
    openItem(item, null, { page });
    return;
  }
  const page = sourcesNamed(`[Source: ${tag.textContent}]`, tag.closest(".reply")?.pages?.() || [])[0];
  if (page) window.open(page.url, "_blank", "noopener,noreferrer");
});

// One reply, built from the stream (or from a saved chat, through the same calls). Its blocks keep the order things
// happened in - the model's words, the steps it took, the cards they made - and nothing is moved or replaced later:
// words a step wrote before its call stay where they were, quieter once the call follows, and the last words are
// the answer (measured 2026-10-17: words that jumped from the answer into the steps read as a reply replaced). One
// status line at the end says what is going on now.
// A message the user sent while the turn worked splits it: the work before it and the work after it are parts, each
// with its own head (how long, how many steps) that shows or hides its own work (2026-12-07: the steps after a
// mid-turn message were folded and timed by the head above it).
function assistantView() {
  const root = h("div", { class: "reply" }), foot = h("div", { class: "foot" });
  let flow, activity, parts = 0, before = 0, clocked = false;  // before: a saved turn's seconds ahead of this part
  const newPart = () => {
    flow = h("div", { class: "flow" });
    activity = activityEl(flow);
    root.insertBefore(h("div", { class: "part" }, activity.head, flow, activity.tail), foot);
    parts++;
  };
  root.append(foot);
  newPart();
  thread.append(root);
  // the last part's time: live, its own clock; a saved turn's, what its trace leaves after the parts before it
  const partSeconds = total => parts < 2 ? total : clocked ? activity.elapsed() : total != null ? Math.max(0, total - before) : null;
  const blocks = [];  // the model's words: {el, text}, one block for each stretch between steps or cards
  let block = null, frame = 0, streaming = true, flowing = false, question = null, fresh = false;
  const latest = () => block && flow.lastElementChild === block.el ? block : null;  // words nothing came after yet
  const pause = () => { flowing = false; activity.words(false); repaint(); };  // the words stopped: the caret goes
  const stats = [], web = new Map(), passages = [], traces = [];
  const searched = new Map();  // this reply's search results: a source its words name joins the Sources row
  root.pages = () => [...web.values(), ...searched.values()];
  const weathers = [];  // the weather tool's readings: shown where the answer places them (![..](weather))
  let finished = false, traceBtn = null, followed = false;  // followed: a turn the page came to in the middle
  // How the reply ran (the server's trace of each part of the turn): one small button beside the answer's
  // copy and read-aloud, opening the developer's view
  const traceButton = () => {
    if (!finished || !traces.length || traceBtn) return;
    traceBtn = h("button", { class: "icon-btn", type: "button", title: "How this answer ran: steps, times, tools, checks",
      "aria-label": "How this answer ran", html: svg("trace") });
    traceBtn.addEventListener("click", () => showDialog({ title: "How this answer ran", extra: traceEl(traces), ok: "Close", cancel: null, wide: true }));
    const meta = foot.querySelector(".meta");
    if (meta) meta.insertBefore(traceBtn, meta.querySelector(".stats, .stopped"));
    else foot.append(h("div", { class: "meta" }, traceBtn));
  };
  // Each repaint draws the block's Markdown again and lays out what it places (answer.js): live, a piece shows as soon
  // as its line is whole, and the same element comes back on every repaint
  const paint = (b = block) => {
    frame = 0;
    if (!b) return;
    const live = streaming && b === block;
    b.el.innerHTML = markdown(readyText(b.text, live).replace(SOURCE_TAG, (_, s) => `<span class="cite">${s.replace(/[<>&"]/g, "")}</span>`), { html: false })
      .replace(/(<img\b[^>]*?)\bsrc="(https?:[^"]+)"/g, '$1data-web="$2"')  // a picture or video from the web (answer.js)
      .replace(/(<img\b[^>]*?)\bsrc="(?!data:|\/)([^"]+)"/g, '$1data-item="$2"');  // a file of the workspace, by its path
    polish(b.el);
    arrange(b.el, b.kept, { weathers, live, open: live && openFence(b.text) });
    if (streaming && flowing && b === block && b.text) addCaret(b.el);
    stick();
  };
  const repaint = () => { if (!frame) frame = requestAnimationFrame(() => paint()); };
  // A whole reply the app's check sent back (it claimed what no tool did, or broke a rule): it fades while the model
  // writes it again, and the rewrite takes its place - the user reads one answer (2026-12-06: the folded "first answer"
  // read as noise); what the check found stays in "How this answer ran"
  let replaced = null;
  const sentBack = () => {
    const b = latest();
    if (!b || !b.text.trim()) return;
    cancelAnimationFrame(frame);
    flowing = false;  // drawn once more without the caret
    paint(b);
    b.el.classList.add("checked");
    blocks.splice(blocks.indexOf(b), 1);
    replaced = b;
    block = null;
  };
  const replace = () => { replaced?.el.remove(); replaced = null; };  // the rewrite began: one answer
  const keepReplaced = () => {  // no rewrite came (stopped, failed): the first answer is the answer
    if (!replaced) return;
    replaced.el.classList.remove("checked");
    blocks.push(replaced);
    replaced = null;
  };
  // A question: asked in the message box; where it was asked, the chat keeps the decision's line
  const ask = card => {
    const q = { card, slot: h("div", { class: "q-slot" }), decided: false };
    q.decide = (said, allowed) => {
      if (q.decided) return;
      q.decided = true;
      q.slot.replaceWith(decision(q.card, said, allowed));
    };
    flow.append(q.slot);
    stick();
    return q;
  };

  const view = {
    get question() { return question; },
    text(chunk) {
      if (!latest()) {  // the first words, or words after steps or a card: a block of their own, below them
        replace();
        block = { el: h("div", { class: "answer" }), text: "", kept: new Map() };
        blocks.push(block);
        flow.append(block.el);
      } else if (fresh && block.text.trim()) block.text = block.text.trimEnd() + "\n\n";  // a next step's words (a reply cut off at the length limit) go on as a paragraph
      fresh = false;
      if (!flowing) activity.writing();
      block.text += chunk;
      flowing = true;
      if (block.text.length > 160) activity.answering();  // past a step's short lead-in ("Let me search…"): the answer
      repaint();
    },
    // A saved chat's next model step (it replays a stored turn, step by step)
    round() { fresh = true; pause(); },
    checking() { sentBack(); fresh = true; activity.checking(); pause(); },
    // words the user sent while the turn worked (v2): they joined it here, between two steps - the part before them
    // ends (seconds: a saved chat's, from the messages' times) and the work after them is a part of its own
    steer(text, seconds) {
      pause();
      if (seconds != null) before += seconds;
      else clocked = true;  // live: each part times itself
      activity.part(seconds);
      root.insertBefore(h("div", { class: "user steer enter" }, h("p", {}, text)), foot);
      newPart();
      if (streaming) activity.running("Thinking…");
      fresh = true;
      stick();
    },
    thought(text) { activity.thought(text); },  // the model's thinking, live: what it is about to do, in the head
    reading(d) { activity.reading(d); },  // a long prompt being read
    composing(d) { activity.composing(d); },  // a call being written: its size grows on the status line
    toolStart(d) {
      replace();
      pause();
      latest()?.el.classList.add("said");  // words before a step: part of the work, quieter, folded with it
      activity.start(d);
    },
    toolEnd(d) {
      const step = activity.steps.get(d.id);
      if ("answer" in d || d.skipped) {  // a saved chat: this result is the user's answer to a question
        question?.decide(d.skipped ? null : d.answer);
        if (step) activity.answered(d.id);
      } else {
        if (question && !question.decided && question.card.approval) {  // a saved permission: allowed or not
          const m = /"allowed":\s*(true|false)/.exec(d.summary || "");
          question.decide(null, m ? m[1] === "true" : false);
        }
        activity.end(d);
      }
    },
    artifact(a) {
      if (a.type === "weather") weathers.push(a);  // shown only where the answer places it
      if (a.type === "links") for (const r of a.items || []) if (r.url && !searched.has(r.url)) searched.set(r.url, r);
      // v2: what a tool showed is its step's (its links, its page, its run); nothing shows in the answer by itself -
      // only what the answer places (answer.js). A step's sources also make the Sources rows under the reply.
      if (a.step) {
        const step = activity.steps.get(a.step);
        if (step) activity.evidence(step, a);
      }
      if (a.type === "question") question = ask(a);
      else if (a.type === "pins") pinsFromZen(a.pins);  // Zen pinned or unpinned a file
      else if (a.type === "sources") for (const item of a.items || []) item.url ? web.set(item.url, item) : passages.push(item);
    },
    trace(t) { if (t) { traces.push(t); traceButton(); } },
    stats(s) { stats.push(s); fresh = true; },
    ask(pending) {  // the turn pauses here until the user answers, in the message box
      streaming = false;
      pause();
      cancelAnimationFrame(frame);
      paint();
      if (!question || question.decided) question = ask(pending);
      Object.assign(question.card, pending);
      openAsk(question.card, { onChoose: said => giveAnswer(said) });
      activity.wait(pending.call_id);
      stick();
    },
    resume(said, callId = state.pending?.call_id) {
      question?.decide(said);
      closeAsk();
      activity.answered(callId);
      view.follow();
    },
    // a saved reply whose turn still runs: it goes on live from here (opened mid-answer, or after an answer)
    follow(seconds) {  // seconds: how long the turn has worked already (the page came in the middle)
      streaming = true;
      followed = true;
      activity.since(seconds);
      activity.running("Thinking…");
    },
    finish(final, timing) {
      end();
      keepReplaced();
      // the server's own copy of the last words (cleaned of what the model shouldn't have written): it stands in
      // for them when nothing came after them; a turn that ended on steps keeps its words as they were
      if (final) {
        if (latest()) latest().text = final;
        else if (!blocks.length) { text(final); end(); }
      }
      const answer = latest();
      blocks.forEach(b => { paint(b); finishAnswer(b.el); });  // only once finished: a half-written diagram would fail to draw
      // its time: the live run's, a saved turn's (its trace), or - followed from the middle - its own clock
      const worked = activity.finish(partSeconds(timing?.seconds ?? traceSeconds() ?? (followed ? activity.elapsed() : null)), !!answer);
      // the Sources row: the pages read, and the search results the answer names as its sources (2026-12-06: an answer
      // from search results alone - "[Source: Britannica]" - had no Sources row, and read as if the AI forgot it)
      const named = sourcesNamed(words(), [...searched.values()]).filter(p => !web.has(p.url));
      const listed = [...web.values(), ...new Map(named.map(p => [p.url, p])).values()];
      if (listed.length) foot.append(webSourcesEl(listed));
      for (const tag of flow.querySelectorAll(".answer .cite")) {  // its page's title on hover
        const page = sourcesNamed(`[Source: ${tag.textContent}]`, root.pages())[0];
        if (page?.title) tag.title = page.title;
      }
      if (passages.length) foot.append(passagesEl(passages));
      if (timing || worked.said || answer) foot.append(metaEl({ ...(timing || {}), worked, stats, answer: answer?.text.trim() }));
      finished = true;
      traceButton();
      stick();
    },
    // failed or stopped: its words stay, its running steps say so, and the line under it still copies what was written
    error(message) {
      end();
      keepReplaced();
      refreshStatus();  // a failed reply may mean the model went down: the dot says so at once
      blocks.forEach(b => paint(b));
      const worked = activity.stop(partSeconds(undefined), "didn't finish");
      foot.append(h("div", { class: "callout" }, h("b", {}, "This reply didn't finish."), message));
      foot.append(metaEl({ worked, stats, answer: words() }));
      finished = true;
      traceButton();
      stick();
    },
    stop(timing) {
      end();
      keepReplaced();
      blocks.forEach(b => paint(b));
      const worked = activity.stop(partSeconds(timing?.seconds));
      foot.append(metaEl({ ...timing, worked, stats, stopped: true, answer: words() }));
      finished = true;
      traceButton();
    },
  };
  const end = () => { streaming = false; flowing = false; cancelAnimationFrame(frame); frame = 0; };
  const words = () => blocks.map(b => b.text.trim()).filter(Boolean).join("\n\n");
  const text = chunk => view.text(chunk);
  const traceSeconds = () => traces.reduce((s, t) => s + (t.seconds || 0), 0) || null;  // a saved turn's length
  return view;
}

// A saved chat, through the same view calls the live stream uses
function replay(messages, chat, keepOpen = false) {  // returns the last reply's view
  let view = null, last = "", ended = null;  // ended: how the reply's turn ended, from its trace ("done", "stopped")
  let since = null;  // when the reply's current part began (its message's time): a part's length, for its head
  const close = () => {
    if (!view) return;
    if (ended?.ended === "stopped") view.stop({ seconds: ended.seconds });  // marked as stopped, as it was live
    else view.finish(last);
    ended = null;
  };
  for (const m of messages) {
    if (m.role === "user") {
      close();
      addUser(m.text, m.files);
      view = assistantView();
      last = "";
      since = Date.parse(m.at) || null;
      continue;
    }
    if (!view) continue;
    if (m.role === "steer") {
      const at = Date.parse(m.at) || null;
      view.steer(m.text, since && at ? Math.max(0, (at - since) / 1000) : null);
      since = at;
      continue;
    }
    if (m.role === "assistant") {
      view.round();
      if (m.text) { view.text(m.text); last = m.text; }
      for (const t of m.tools || []) view.toolStart(t);
      if (m.sent_back) view.checking();  // the app's check sent this reply back: it was a first draft
    } else if (m.role === "tool") {
      // a call the user stopped: its result says so (it is not an error, and it didn't finish)
      const stopped = !m.is_error && /^\{"status": "stopped"/.test(m.summary || "");
      view.toolEnd({ id: m.id, name: m.name, status: m.is_error ? "failed" : stopped ? "stopped" : "ok", summary: m.summary,
        ...("answer" in m ? { answer: m.answer } : {}), ...(m.skipped ? { skipped: true } : {}) });
    } else if (m.role === "artifact") {
      view.artifact(m.artifact);
    } else if (m.role === "trace") {
      view.trace(m.trace);
      ended = m.trace;
    }
  }
  if (keepOpen) return view;  // the running turn goes on in it
  if (view && chat.pending) {
    state.pending = { ...chat.pending, view };
    view.ask(chat.pending);
  } else close();
  return view;
}

/* ═══ Talking ═══════════════════════════════════════════════════════════ */
// Says whether the message was taken (false: refused - nothing to send, the model not ready, one already waiting), so
// a caller that offered it once can offer it again (2026-12-08: "Ask Zen to fix" hid itself though nothing was sent)
const MAX_MESSAGE = 60000;  // characters, as the server takes them (api/page.py MAX_MESSAGE)
async function submit(text) {
  text = text.trim();
  const files = attachedCount();
  if (text.length > MAX_MESSAGE) {  // said before it goes, with the words still in the box
    toast(`That's ${text.length.toLocaleString()} characters; a message holds ${MAX_MESSAGE.toLocaleString()}. Put it in a file and attach it.`, true);
    return false;
  }
  if (state.busy && !state.pending && text && !files) return steerTurn(text);  // v2: it joins the turn at its next step
  if ((!text && !files) || state.uploading || state.busy && !state.pending) return false;
  if (state.pending) { if (!text) return false; giveAnswer(text); return true; }
  if (text && state.status && !state.status.ready) { toast(state.status.message || "The model isn't ready yet.", true); return false; }
  if (files) {  // the attached files go first, shown on the message as they upload
    input.value = "";
    autosize();
    const bubble = addUser(text);
    stick(true);
    state.uploading = true;
    updateComposer();
    const follow = await sendFiles(bubble).finally(() => { state.uploading = false; updateComposer(); });
    if (!text) { offerFollowUps(bubble, follow); return true; }
    talk(text, bubble);
    return true;
  }
  talk(text);
  return true;
}
// Words sent while the turn works (v2): they wait above the box and join the turn before its next step - the turn's
// stream shows them there (steer). One at a time (2026-12-07: a second and a third piled up unseen); ✕ takes it back.
const WAITS = "A message is already waiting to join - delete it (✕) to send another.";
async function steerTurn(text) {
  if (queuedHere()) { toast(WAITS); return false; }
  const chatId = state.chat.id, q = { chatId, text };
  input.value = "";
  autosize();
  state.queued = q;  // shown before the server answers: the turn may take it in at once
  updateComposer();
  try { await send("POST", `/chats/${chatId}/steer`, { text, level: level() }); }
  catch (e) {
    toast(e.message, true);
    if (state.queued === q) state.queued = null;
    if (!input.value) { input.value = text; autosize(); }
    updateComposer();
    return false;
  }
  return true;
}
function queuedHere() { return state.queued && state.queued.chatId === state.chat?.id ? state.queued : null; }
function showQueued() {
  const el = $("#queued"), q = queuedHere();
  el.hidden = !q;
  if (!q) { el.replaceChildren(); return; }
  if (el.dataset.text === q.text && el.children.length) return;
  el.dataset.text = q.text;
  const del = h("button", { class: "icon-btn", type: "button", title: "Delete it - it won't be sent",
    "aria-label": "Delete the waiting message", html: svg("cross") });
  del.addEventListener("click", unqueue);
  el.replaceChildren(h("span", { class: "queued-tag" }, "Joins at the next step"), h("span", { class: "queued-text", title: q.text }, q.text), del);
}
async function unqueue() {
  const q = queuedHere();
  if (!q) return;
  try { await send("DELETE", `/chats/${q.chatId}/steer`); }  // removed nothing: the turn took it in just now
  catch (e) { toast(e.message, true); return; }
  if (state.queued === q) { state.queued = null; updateComposer(); }
}
function queuedJoined(chatId) {  // the turn took it in: the reply shows it now
  if (state.queued?.chatId === chatId) { state.queued = null; updateComposer(); }
}
// The thinking level the user chose (v2: Low, High or Max), kept between visits
const level = () => $("#level")?.value || "low";

// The open chat - made now when there is none yet (a first message, or a first pin)
async function ensureChat() {
  if (state.chat) return state.chat;
  try { state.chat = await send("POST", `/workspaces/${state.ws.id}/chats`); }
  catch (e) { toast(e.message, true); return null; }
  save(KEYS.chat, state.chat.id);
  state.chats.unshift(state.chat);
  renderChats();
  return state.chat;
}
// Sends the words (the user's message already shown when files went first)
async function talk(text, shown = null) {
  if (!await ensureChat()) return;
  if (!shown) {
    input.value = "";
    autosize();
    addUser(text);
  }
  stick(true);
  const files = takeSent();  // uploaded for this message, or alone just before it
  await run(`/chats/${state.chat.id}/messages`, { text, level: level(), ...(files.length ? { files } : {}) }, assistantView());
}

async function giveAnswer(said) {  // the waiting question's answer (null: skipped)
  const pending = state.pending;
  if (!pending || state.busy) return;
  pending.view.resume(said);
  state.pending = null;
  input.value = "";
  autosize();
  await run(`/chats/${state.chat.id}/answer`, { answer: said }, pending.view);
}

// Sends a message or an answer (body), or follows the chat's running turn (body null), into view
async function run(path, body, view) {
  const chatId = state.chat.id;
  setBusy(true);
  // the chat answering shows its live dot in the list now (before, the list learned it only when the turn had ended)
  const listed = state.chats?.find(c => c.id === chatId);
  if (state.stopping === chatId) state.stopping = null;
  if (listed && !listed.running) { listed.running = true; renderChats(); }
  const controller = new AbortController();
  state.controller = controller;
  const started = performance.now();
  let first = null, ended = false, seen = false, closedBy = null;
  const timing = () => ({ seconds: (performance.now() - started) / 1000, first: first && (first - started) / 1000 });
  try {
    const r = await fetch(API + path, body === null ? { signal: controller.signal }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: controller.signal });
    if (!r.ok) throw new Error(await detail(r));
    for await (const [event, data] of serverEvents(r)) {
      if (!seen) named(chatId);  // the server named a new chat after its first message: the list and title say so now
      seen = true;
      if (event === "text") { first ??= performance.now(); view.text(data.text); }
      else if (event === "tool_start") view.toolStart(data);
      else if (event === "tool_end") { view.toolEnd(data); if (data.files?.length) loadItems(); }  // a file it changed may be open
      else if (event === "artifact") view.artifact(data.artifact);
      else if (event === "steer") { view.steer(data.text); queuedJoined(chatId); }
      else if (event === "thought") view.thought(data.text);
      else if (event === "reading") view.reading(data);
      else if (event === "writing") { try { view.composing(JSON.parse(data.text)); } catch {} }
      else if (event === "stats") view.stats(data);
      else if (event === "checking") view.checking();
      else if (event === "question") { ended = true; closedBy = event; state.pending = { ...data, view }; view.ask(data); }  // the stream ends here; the answer's request streams the rest
      else if (event === "done") { ended = true; closedBy = event; view.finish(data.answer, body === null ? null : timing()); }  // followed: its own clock
      else if (event === "stopped") { ended = true; closedBy = event; view.stop(body === null ? null : timing()); }
      else if (event === "error") { ended = true; closedBy = event; view.error(data.message); }
    }
    // the part of the turn that just ended has its trace stored by now
    if (closedBy) api(`/chats/${chatId}/traces`).then(all => view.trace(all.at(-1))).catch(() => {});
    if (!ended && body === null && !seen) {  // the turn ended meanwhile: show the chat as stored
      controller.detached = true;
      state.controller = null;
      setBusy(false);
      return openChat(chatId, true);
    }
    if (!ended) view.error("The connection closed before the answer finished. Please try again.");
  } catch (e) {
    if (controller.detached) return;  // the page moved on; the turn goes on without it
    if (e.name === "AbortError") view.stop(timing());
    else view.error(e.message === "Failed to fetch" ? "Lost the connection to the server." : e.message);
  } finally {
    if (!controller.detached) {  // a detached run must not touch what the page shows now
      if (state.controller === controller) state.controller = null;
      setBusy(false);
      await loadChats();
      if (state.chat?.id === chatId && !state.controller) {  // checked after the wait: the page may have moved on
        state.chat = state.chats.find(c => c.id === chatId) || state.chat;
        setTitle();
        updateComposer();
        // the turn ended before it took in the message waiting to join: the server starts the next turn with it
        const q = queuedHere();
        if (q && ["done", "error"].includes(closedBy)) {
          state.queued = null;
          updateComposer();
          addUser(q.text);
          stick(true);
          run(`/chats/${chatId}/stream`, null, assistantView());
        }
      }
      loadItems();
    }
  }
}

// A chat's name and live sign as the server has them now, while its turn runs
async function named(chatId) {
  await loadChats();
  const c = state.chats?.find(x => x.id === chatId);
  if (c && state.chat?.id === chatId && state.chat.title !== c.title) { state.chat.title = c.title; setTitle(); }
}

function stopTurn() {  // Stop: the server stops the turn (at its next token), then the stream is let go
  if (!state.controller) return;
  if (state.chat) {
    state.stopping = state.chat.id;  // its live sign goes now, not when the server has wound down
    renderChats();
    // a message waiting to join goes with the work it was for: its words come back to the box, not into a new turn
    const q = queuedHere();
    if (q) { state.queued = null; updateComposer(); }
    fetch(`${API}/chats/${state.chat.id}/stop`, { method: "POST" }).then(r => r.json()).then(({ kept }) => {
      if (q && kept?.includes(q.text) && !input.value.trim()) { input.value = q.text; autosize(); updateComposer(); }
    }).catch(() => {});
  }
  state.controller.abort();
  closeAsk();
}
function detach() {  // leaving the chat: its turn goes on, and opening the chat again follows it
  if (!state.controller) return;
  state.controller.detached = true;
  state.controller.abort();
  state.controller = null;
  setBusy(false);
}

function setBusy(busy) {
  state.busy = busy;
  document.body.classList.toggle("busy", busy);
  updateComposer();
}
function updateComposer() {
  const btn = $("#sendBtn"), joins = state.busy && !state.pending && !!input.value.trim(), waits = joins && !!queuedHere();
  btn.disabled = state.uploading || waits || (!state.busy && !input.value.trim() && !attachedCount());
  btn.classList.toggle("joins", joins);  // busy with words typed: the send arrow, not stop
  btn.title = !state.busy ? "Send" : waits ? WAITS : joins ? "Send - it joins the work in progress" : "Stop";
  showQueued();
  btn.setAttribute("aria-label", btn.title);
}
function autosize() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 200)}px`;
  input.style.overflowY = input.scrollHeight > 200 ? "auto" : "hidden";  // a scrollbar only when it really overflows
}
// While a turn works, words in the box are sent - they join the turn (steer) - and an empty box's button stops it
// (2026-12-06: Enter stopped the turn whatever the box held, so a message sent mid-job never reached it)
composer.addEventListener("submit", e => {
  e.preventDefault();
  if (input.value.trim() && (state.pending || state.busy)) submit(input.value);
  else if (state.busy) stopTurn();
  else submit(input.value);
});
input.addEventListener("input", () => { autosize(); updateComposer(); });
input.addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); composer.requestSubmit(); }
});

/* ═══ The shell ═════════════════════════════════════════════════════════ */
function closeSide() { document.body.classList.remove("side-open"); }
$("#collapseBtn").addEventListener("click", () => document.body.classList.add("collapsed"));
$("#showSideBtn").addEventListener("click", () => { document.body.classList.remove("collapsed"); document.body.classList.toggle("side-open"); });
$("#sideScrim").addEventListener("click", closeSide);
$("#newChatSide").addEventListener("click", newChat);
$("#newChatTop").addEventListener("click", newChat);
$("#filesSide").addEventListener("click", openDrawer);
$("#filesTop").addEventListener("click", openDrawer);
$("#searchRow").addEventListener("click", openSearch);
$("#searchInput").addEventListener("input", e => { query = e.target.value.trim().toLowerCase(); renderChats(); });
$("#searchClose").addEventListener("click", closeSearch);
$("#leaveBtn").addEventListener("click", leaveProject);
$("#newProjectBtn").addEventListener("click", newProject);

// A touchpad's pinch comes as Ctrl + wheel: what zooms itself (a picture in the viewer, a PDF) takes it; anywhere else it
// zooms nothing - not the whole app (Zen-harness.exe lets pinches reach the page, so the PDF and the viewer get them).
// Only the first wheel event of a scroll waits for this; the rest scroll as before.
document.addEventListener("wheel", e => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });

// Esc, from the top layer down (the viewer and a question in the box take theirs first)
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  if (menuEl) closeMenu();
  else if (dialogOpen()) closeDialog();
  else if (drawerOpen()) closeDrawer();
  else if (fileOpen()) closeAsked();
  else if (searching()) closeSearch();
  else if (document.body.classList.contains("side-open")) closeSide();
  else if (state.busy) stopTurn();
});
setInterval(() => { if (!state.busy && state.ws) renderChats(); }, 60_000);  // "Today" turns into "Yesterday"

Object.assign(hooks, { thread, stick, loadItems, submit, hideHello, updateComposer });
wireViewer();
wireFiles();
wireMention();
wireTips();
wireLevel();
mentionHooks.point = point;
Object.assign(pinHooks, { open: openItem, ensureChat, changed: () => { if (drawerOpen()) fillDrawer(); } });
playIntro();
(async () => {
  updateComposer();
  await Promise.all([refreshStatus(), loadTools()]);  // the tools' names before any chat is drawn
  try { await loadWorkspaces(); }
  catch (e) { showProjects(); toast(e.message, true); }
})();
