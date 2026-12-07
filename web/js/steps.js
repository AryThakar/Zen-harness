// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// The work behind a reply, in the reply's own order: each run of tool steps is a short list where it happened,
// between the model's words (nothing moves later), each step with what it found (search results, pages read, code). The reply's head, on top, says how the turn is and for how long, and
// shows or hides the work; when the turn is done each step folds to its line, and a click opens it again.

import { api, imageUrl } from "./api.js";
import { favicon, tableEl } from "./cards.js";
import { cap, errorText, h, host, plural, svg } from "./util.js";

// How each tool is named while it works ("Reading a page" / "Read a page"): defined with the tools on the server and
// loaded once at start (GET /assistant/tools), so the page keeps no list of its own.
const TOOLS = {};
export async function loadTools() { try { Object.assign(TOOLS, await api("/tools")); } catch {} }
export function stepLabel(name, done, input) {
  const t = TOOLS[name], pair = t && [t.doing, t.done];
  const label = (pair || [name.replace(/_/g, " "), name.replace(/_/g, " ")])[done ? 1 : 0];
  // the file it is about, by name ("Read titanic.csv", not "Read a file" four times over); the place of the weather
  const named = [input?.name, input?.path].find(v => typeof v === "string" && v.trim());
  const file = named && named.trim().split("/").pop();
  if (file && /\ba file\b/.test(label)) return label.replace(/\ba file\b/, file);
  if (name === "read" && input && !named) return done ? "Looked through the files" : "Looking through the files";  // no path: the list
  if (name === "weather" && typeof input?.place === "string" && input.place.trim()) return `${label} · ${input.place.trim()}`;
  return label;
}

export const LOADER = '<svg class="loader" viewBox="0 0 24 24" aria-hidden="true"><use href="#phase"/></svg>';
// A call being written (the model writes a whole file into it - a long one takes minutes; the timer shows it goes on)
const size = n => n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
// the file it writes by name, or code, and how far it got (lines; characters for one long line); a call with nothing
// long in it - a search - is the model still thinking, as far as the user can tell
// - by the field being written now: a file's words, an edit's, code (2026-12-07: a read naming a chart file showed
// "Writing" it)
const composing = d => {
  const far = d.lines > 1 ? ` · ${plural(d.lines, "line")}` : d.chars > 400 ? ` · ${size(d.chars)} characters` : "";
  const file = d.file?.split("/").pop();
  if (d.field === "content" && file) return `Writing ${file}${far}…`;
  if (["old_text", "new_text"].includes(d.field) && file) return `Editing ${file}${far}…`;
  if (d.field === "code") return `Writing code${far}…`;
  return "Thinking…";
};
// What the model is about to do, in a few words, from its thinking: the last thing it says it will do ("Let me check
// the CSV columns first" - "Checking the CSV columns"), else nothing (the head stays "Thinking…"). Not its thoughts
// themselves (2026-12-07: the raw thinking under the head was too much to read; "Thinking…" alone, too little).
const INTENT = /(?:^|[.!?:]\s+|\n)\s*(?:(?:ok(?:ay)?|so|now|first|next|then|alright|right|great|good)[,.]?\s+)*(?:let me|let's|i(?:'ll| will| need to| should| want to| have to| must|'m going to| am going to)|we(?:'ll| need to| should))\s+(?:also\s+|now\s+|first\s+|quickly\s+|just\s+|then\s+)?([a-z]+(?:-[a-z]+)?)\b((?:[^.!?\n]|\.(?=\S))*)(?=[.!?](?:\s|$)|\n)/gi;  // whole sentences only, not one half-written
const SKIP = new Set(["be", "do", "say", "answer", "respond", "reply", "go", "keep", "try", "start"]);  // say nothing of what's next
const IRREGULAR = { see: "seeing", use: "using", make: "making", write: "writing", take: "taking", give: "giving", have: "having",
  compare: "comparing", combine: "combining", create: "creating", update: "updating", calculate: "calculating", die: "dying" };
const ing = v => IRREGULAR[v] || (v.endsWith("ie") ? `${v.slice(0, -2)}ying`
  : /[^aeiouy]e$/.test(v) ? `${v.slice(0, -1)}ing`
  : /^[^aeiou]*[aeiou][bdgmnprt]$/.test(v) && v.length <= 4 ? `${v}${v.at(-1)}ing` : `${v}ing`);
const gerund = v => v.includes("-") ? v.replace(/[a-z]+$/, ing) : ing(v);  // double-check: double-checking
const DANGLING = /\s+(?:the|a|an|to|and|or|of|in|on|for|with|that|this|if|whether|from|by|at|as|it|its|my|our|your|first|second|next|last|latest|new|other|both|each|some|all|more)$/i;
export function intent(thinking) {
  let found = null;
  for (const m of thinking.replace(/[*_`#>|"“”]+/g, "").matchAll(INTENT)) found = m;
  if (!found) return "";
  const verb = found[1].toLowerCase();
  if (SKIP.has(verb)) return "";
  // its first action only, to where the sentence turns (and, a colon, before, which...)
  let rest = found[2].split(/,|;|:| - | — |\(| and | so | because | since | before | after | while | when | which | to make sure| to see| to check/)[0]
    .replace(/\bthe user's\b/gi, "your").replace(/\bthe user\b/gi, "you").replace(/\s+/g, " ").trim();
  rest = rest.split(" ").slice(0, 6).join(" ");
  while (DANGLING.test(` ${rest}`) && rest) rest = rest.replace(/\s*\S+$/, "");
  const said = `${gerund(verb)}${rest ? ` ${rest}` : ""}`;
  return said.length > 52 ? `${said.slice(0, 51).replace(/\s+\S*$/, "")}` : said.charAt(0).toUpperCase() + said.slice(1);
}
const SAY_EVERY = 1800;  // ms: a new phrase at most this often - read, not flickered
// rounded first: 239.6 s is "4m 00s", not "3m 60s"
const clock = t => { const s = Math.round(t); return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`; };
const timer = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

function code(text, lang) {
  const block = h("code", { class: lang ? `language-${lang}` : null }, text);
  if (lang && window.hljs) try { hljs.highlightElement(block); } catch {}
  return h("pre", { class: "code" }, block);
}
const fold = (title, body) => h("details", { class: "fold" }, h("summary", {}, title), body);

const SHORT_TAG = 28;  // a tag this short keeps to one line; a longer one flows on as words do
// What the step was asked: a run's code (folded), a page's site, a picture's prompt; the rest as tags
function inputDetail(name, input) {
  if (!input || typeof input !== "object") return null;
  if (name === "run_python" && input.code) return fold(`Code · ${plural(input.code.split("\n").length, "line")}`, code(input.code, "python"));
  if (name === "web_fetch" && input.url) {
    return h("div", { class: "tags" }, h("span", { class: "tag", title: input.url }, host(input.url)), input.find ? h("span", { class: "tag" }, `looking for: ${input.find}`) : null);
  }
  if (name === "generate_image" && input.prompt) return h("div", { class: "quote" }, input.prompt);
  const tags = Object.entries(input).filter(([k, v]) => v != null && v !== "" && v !== false && !["title", "content", "mermaid", "options", "allow_text"].includes(k))
    .map(([k, v]) => {
      const text = Array.isArray(v) ? plural(v.length, k.replace(/s$/, "")) : typeof v === "object" ? JSON.stringify(v) : String(v);
      const said = `${k.replace(/_/g, " ")}: ${text.length > 220 ? text.slice(0, 220) + "…" : text}`;  // a long one flows on
      return h("span", { class: said.length <= SHORT_TAG ? "tag short" : "tag", title: text }, said);
    });
  return tags.length ? h("div", { class: "tags" }, tags) : null;
}

// What a step's tool showed, under it (shown: the code its step already shows, not repeated)
function evidenceEl(a, titled, shown) {
  const title = text => titled ? h("div", { class: "step-title" }, text) : null;
  const link = (url, text, fav) => h("a", { class: "link", href: url, target: "_blank", rel: "noopener noreferrer", title: text },
    favicon(url, fav), h("span", {}, text || url), h("span", { class: "host" }, host(url)));
  if (a.type === "links") {
    return h("div", {}, title(`Searched the web: “${a.query}”`), h("div", { class: "links" }, (a.items || []).slice(0, 5).map(r => link(r.url, r.title, r.favicon))));
  }
  if (a.type === "webpage") return h("div", {}, title("Read a page"), h("div", { class: "links" }, link(a.url, a.title, a.favicon)));
  if (a.type === "images") {  // v2: an image search - its pictures, through the server (shown, never saved)
    return h("div", {}, title(`Searched for pictures: “${a.query}”`), h("div", { class: "pics" }, (a.items || []).slice(0, 8).map(p =>
      h("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", title: p.title || p.url },
        h("img", { src: imageUrl(p.image), alt: p.title || "", loading: "lazy", onerror: e => e.target.parentElement.remove() })))));
  }
  if (a.type === "file") return h("div", {}, title(`${a.action === "updated" ? "Changed" : "Wrote"} ${a.name}`));
  if (a.type === "code") {
    return h("div", {}, title("Ran Python"), a.code === shown ? null : fold(`Code · ${plural(a.code.split("\n").length, "line")}`, code(a.code, "python")),
      a.output ? code(a.output.length > 1500 ? a.output.slice(0, 1500) + "\n…" : a.output) : null,
      a.errors ? h("div", { class: "step-note err" }, a.errors.trim().split("\n").at(-1)) : null);
  }
  if (a.type === "sources") {  // one capsule a file, its pages together ("handbook.pdf · p. 100 · 122"), not one a page
    const files = new Map();
    for (const i of a.items || []) {
      const said = i.source || i.title || host(i.url || ""), m = /^(.*?) \((?:page|p\.)\s*(\d+)[^)]*\)$/i.exec(said);
      const name = m ? m[1] : said;
      if (!files.has(name)) files.set(name, new Set());
      if (m) files.get(name).add(Number(m[2]));
    }
    return h("div", {}, title(a.query ? `Searched for “${a.query}”` : "Found sources"),
      h("div", { class: "tags" }, [...files].slice(0, 6).map(([name, pages]) => {
        const said = pages.size ? `${name} · p. ${[...pages].sort((x, y) => x - y).join(" · ")}` : name;
        return h("span", { class: said.length <= SHORT_TAG ? "tag short" : "tag", title: name }, said);
      })));
  }
  return null;
}

// How a reply ran, for a developer: the server's trace of each part of the turn (a question to the user ends a
// part) - the model's steps with their tokens, every tool call, what the app put right in the reply and the error,
// if any. Facts measured by the server, not the model's account.
export function traceEl(traces) {
  const secs = v => v == null ? "" : `${Number(v).toFixed(1)} s`;
  const usage = u => [u?.first_token_seconds ? secs(u.first_token_seconds) : null, u?.output_tokens, u?.prompt_tokens,
    u?.cached_tokens, u?.tokens_per_second ? Math.round(u.tokens_per_second) : null];
  const USAGE = ["1st token", "tokens out", "prompt", "cached", "tok/s"];
  // a column no row fills (v2's trace has no "at") is left out
  const table = (columns, rows) => {
    const keep = columns.map((_, i) => rows.some(r => r[i] !== "" && r[i] != null));
    const t = tableEl(columns.filter((_, i) => keep[i]), rows.map(r => r.filter((_, i) => keep[i])));
    t.classList.add("mini-wrap");
    return t;
  };
  // where the time went, how much was written, how full the context was at the last step (the slot holds 168k), how
  // much of the prompts the server's cache already held (it reads only the rest), and the first token's wait
  const summary = t => {
    const steps = t.steps || [], tools = t.tools || [];
    const model = steps.reduce((a, s) => a + (s.seconds || 0), 0), used = tools.reduce((a, c) => a + (c.seconds || 0), 0);
    const out = steps.reduce((a, s) => a + (s.usage?.output_tokens || 0), 0), last = steps.at(-1)?.usage;
    const context = last ? (last.prompt_tokens || 0) + (last.cached_tokens || 0) : 0;
    const cached = steps.reduce((a, s) => a + (s.usage?.cached_tokens || 0), 0);
    const read = steps.reduce((a, s) => a + (s.usage?.prompt_tokens || 0), 0);
    const first = steps[0]?.usage?.first_token_seconds;
    return [steps.length && `model ${secs(model)}`, tools.length && `tools ${secs(used)}`, out && `${out.toLocaleString()} tokens written`,
      context && `context ${Math.round(context / 1000)}k at the last step`,
      cached + read && `cache ${Math.round(100 * cached / (cached + read))}% of the prompt`,
      first && `first token ${secs(first)}`].filter(Boolean).join(" · ");
  };
  const title = text => h("div", { class: "trace-title" }, text);
  return h("div", { class: "trace" }, traces.map((t, i) => {
    const steps = t.steps || [], tools = t.tools || [];
    const head = [`${cap(t.ended || "ran")} after ${secs(t.seconds)}`, plural(steps.length, "model step"), plural(tools.length, "tool call")]
      .join(" · ");
    return h("div", { class: "trace-part" },
      h("div", { class: "trace-head" }, traces.length > 1 ? `Part ${i + 1}: ${head}` : head),
      summary(t) ? h("div", { class: "step-note" }, summary(t)) : null,
      t.error ? h("div", { class: "step-note err" }, t.error) : null,
      steps.length ? [title("Main model"), table(["#", "at", "took", "stop", "calls", ...USAGE],
        steps.map((s, j) => [j + 1, secs(s.at), secs(s.seconds), s.stop, (s.calls || []).join(", ") || "—", ...usage(s.usage)]))] : null,
      tools.length ? [title("Tool calls"), table(["at", "tool", "status", "took"],
        tools.map(c => [secs(c.at), c.name, c.refused ? `refused: ${String(c.refused).slice(0, 90)}` : c.status, secs(c.seconds)]))] : null,
      t.checks?.length ? [title("What the app put right"), h("ul", { class: "notes" }, t.checks.map(c => h("li", {}, c)))] : null,
      t.prompt ? h("div", { class: "step-note" }, `Prompt version ${t.prompt}`) : null);
  }));
}

// flow: the reply's blocks in order (app.js) - a step goes into the list of steps just above, or starts a new list
// after the model's words or a card.
// The reply's head, on top, is the turn's one status: while it works, the moon, what it does now and a timer - Thinking
// (or what it is about to do, in a few words: Checking the CSV columns), Reading the context, the step by name (Reading titanic.csv, Searching the
// web), Writing dino.py · 120 lines while a call is written, Writing (the answer), Waiting for your answer - and when it
// is done, "Worked for 2m 26s · 6 steps" (2026-12-07: "Thinking…"/"Working…" for minutes read as stuck). A click on it
// shows or hides the work - the steps and the words written between them - in place; what the turn made (files,
// pictures, pages) and its answer always stay. The work is open while it runs and folds when the answer is done; a
// stopped or failed turn stays open. Each step's own row keeps what it did; only while the model thinks, with nothing
// else moving and the head out of view, a small moon at the end says it is still at work. When the turn ends, every
// step still running is settled (stopped, or didn't finish): nothing stays live after Stop.
export function activityEl(flow) {
  const say = h("span", { class: "say shimmer" }, "Thinking…");
  const time = h("span", { class: "timer" }, "0:00");
  const head = h("button", { class: "act-head live", type: "button", "aria-expanded": "true" },
    h("span", { class: "spin", html: LOADER }), say, time, h("span", { class: "chev-wrap", html: svg("chev", "i chev") }));
  const tail = h("div", { class: "tail", hidden: true, html: LOADER, "aria-hidden": "true" });
  // while the model thinks, what it is about to do (intent): the head's words, a new phrase at most every SAY_EVERY
  let thinking = "", thinkingNow = true, phrase = "", phraseAt = 0, phraseTimer = 0;  // the head begins at "Thinking…"
  const sayIntent = () => {
    phraseTimer = 0;
    if (!live || !thinkingNow || waitStart != null) return;
    const now = intent(thinking.slice(-900));
    if (!now || now === phrase) return;
    phrase = now;
    phraseAt = performance.now();
    tell(`${now}…`, true);
  };
  // the timer stands still while the turn waits for the user's answer: only Zen's working time counts
  let t0 = performance.now();
  let waited = 0, waitStart = null, words = false, live = true, touched = false;
  const unpause = () => { if (waitStart != null) { waited += performance.now() - waitStart; waitStart = null; } };
  const tick = setInterval(() => { time.textContent = timer(((waitStart ?? performance.now()) - t0 - waited) / 1000); }, 1000);
  const tell = (text, musing = false) => {  // the head's words slide to their next state (musing: still thinking)
    const nowThinking = musing || text === "Thinking…";
    if (nowThinking !== thinkingNow || (!musing && nowThinking && phrase)) {  // thinking afresh: what it said before is old
      thinkingNow = nowThinking; thinking = ""; phrase = "";
      clearTimeout(phraseTimer); phraseTimer = 0;
    }
    if (say.textContent === text) return;
    // a new state slides in; the same one with a new count ("· 36 lines", "· 43%") just changes its words
    const stem = t => t.split(" · ")[0];
    const same = stem(say.textContent) === stem(text);
    say.textContent = text;
    if (!same) { say.classList.remove("swap"); void say.offsetWidth; say.classList.add("swap"); }
  };
  const steps = new Map(), lists = [];
  let list = null, composed = null;  // composed: the call main was writing when the turn ended without steps
  const place = el => {
    if (!list || flow.lastElementChild !== list) { list = h("div", { class: "steps enter" }); lists.push(list); flow.append(list); }
    list.append(el);
  };
  const row = (step, cls, label) => { step.el.className = `step ${cls}`; step.label.textContent = label; };
  const busy = () => [...steps.values()].some(s => !s.done);
  // the head is there from the turn's start to its end - never hidden and shown again, which pushed the words below it
  // (measured: gone at the first word, back at the first step); the moon at the end only while nothing else moves
  // the moon at the end: only while the model thinks with nothing else moving, and only where the head can't be seen -
  // never a second moon right under the first (measured: "Thinking… 0:04" with a lone moon below it)
  let headSeen = true;
  const sync = () => {
    head.classList.toggle("has-steps", steps.size > 0);
    tail.hidden = !live || words || busy() || waitStart != null || headSeen || !flow.children.length;
  };
  if ("IntersectionObserver" in window) {
    const seen = new IntersectionObserver(([e]) => {
      headSeen = e.isIntersecting;
      if (!live) seen.disconnect();
      sync();
    }, { rootMargin: "-56px 0px 0px 0px" });  // under the glass top bar counts as out of view
    seen.observe(head);
  }
  const fold = open => {
    const reply = flow.parentElement;
    reply?.classList.toggle("folded", !open);
    head.setAttribute("aria-expanded", String(open));
  };
  head.addEventListener("click", () => {
    if (!steps.size) return;
    touched = true;
    fold(flow.parentElement?.classList.contains("folded"));
  });
  // a done step opens and folds on its line (its code, tags, what it found); a failed step's reason stays in view
  flow.addEventListener("click", e => {
    const title = e.target.closest(".steps.done .step > .step-title");
    if (title && !e.target.closest("a")) title.parentElement.classList.toggle("open");
  });
  const summary = (seconds, stopped) => {
    const all = [...steps.values()], failed = all.filter(s => s.el.classList.contains("err")).length;
    // a plain answer "thought"; a turn that took steps "worked"
    const did = all.length ? "Worked" : "Thought";
    const took = seconds ? (stopped ? `Stopped after ${clock(seconds)}` : `${did} for ${clock(seconds)}`) : stopped ? "Stopped" : did;
    return { said: [took, all.length ? plural(all.length, "step") : null].filter(Boolean).join(" · "),
      more: [took, all.length ? plural(all.length, "step") : null,
        failed ? `${failed} didn't work` : null].filter(Boolean).join(" · ") };
  };
  // the turn's end: what still runs is settled (how: "stopped" or "didn't finish"), and the head says how it went
  const settle = (how, out) => {
    clearInterval(tick);
    live = false;
    for (const step of steps.values()) {
      if (!step.done) { step.done = true; row(step, "off", `${stepLabel(step.name, false, step.input)} · ${how}`); }
    }
    for (const l of lists) {
      l.classList.add("done");
      for (const s of l.querySelectorAll(":scope > .step")) {
        if ([...s.children].some(c => !c.matches(".step-title, .step-note.err") && !(c.matches(".subs") && !c.children.length))) s.classList.add("more");
      }
    }
    head.classList.remove("live", "waiting");
    say.classList.remove("shimmer");
    thinkingNow = false;
    clearTimeout(phraseTimer);
    say.textContent = out.said;
    head.title = out.more;
    sync();
  };

  const view = {
    head, tail, steps,
    // how long this part has worked (the waits for the user's answers left out)
    elapsed: () => ((waitStart ?? performance.now()) - t0 - waited) / 1000,
    // a turn followed from the middle (the page reloaded): its clock from when it began, not from now
    since(seconds) { if (seconds > 0) t0 = performance.now() - seconds * 1000; },
    // the model's thinking as it comes: what it is about to do, a few words in the head
    thought(text) {
      if (!thinkingNow) return;
      thinking = (thinking + text).slice(-1200);
      if (!phraseTimer) phraseTimer = setTimeout(sayIntent, Math.max(250, SAY_EVERY - (performance.now() - phraseAt)));
    },
    // a long prompt being read before the model can go on (new tool results, a big file)
    reading(d) {
      if (!live || waitStart != null || words || busy() || !d.total) return;
      view.running(d.done >= d.total ? "Thinking…" : `Reading the context · ${Math.floor(100 * d.done / d.total)}%`);
    },
    running(text) { unpause(); head.classList.remove("waiting"); say.classList.add("shimmer"); tell(text); sync(); },
    checking() { view.running("Checking the answer…"); },  // a hidden check sent the model back: say so, not a stuck reply
    // the model's words: flowing (the caret shows the work) or stopped (thinking again)
    words(on) { words = on; if (on) view.running("Writing…"); else if (live && waitStart == null && !busy()) view.running("Thinking…"); else sync(); },
    writing() { view.words(true); },
    // the answer's own words are flowing (app.js: long enough not to be a step's lead-in): the work folds away now, not
    // only when the reply ends (2026-12-06: the steps stayed open over the answer as it was written)
    answering() {
      if (live && steps.size && !busy() && !touched && !flow.parentElement?.classList.contains("folded")) fold(false);
    },
    // main writing a call: the file it writes, and how far it got (a long one takes minutes - no row shows it yet)
    composing(d) { composed = d; words = false; view.running(composing(d)); },
    start(d) {
      if (d.name === "ask_user") return null;  // its question is asked in the message box
      if (!touched && flow.parentElement?.classList.contains("folded")) fold(true);  // more work after all: show it
      const step = { id: d.id, name: d.name, done: false, input: d.input };
      step.label = h("span", { class: "step-label" }, `${stepLabel(d.name, false, d.input)}…`);
      step.title = h("div", { class: "step-title" }, step.label);
      step.subs = h("div", { class: "subs" });
      step.el = h("div", { class: "step run enter" }, step.title, inputDetail(d.name, d.input), step.subs);
      steps.set(d.id, step);
      place(step.el);
      words = false;
      view.running(`${stepLabel(d.name, false, d.input)}…`);  // what it does now, by name: the head is the turn's one status
      return step;
    },
    end(d) {
      const step = steps.get(d.id) || view.start({ id: d.id, name: d.name, input: {} });
      if (!step) return;
      if (d.status === "stopped") {  // the user stopped it (a saved chat): still, not failed
        step.done = true;
        row(step, "off", `${stepLabel(d.name, false, step.input)} · stopped`);
        sync();
        return;
      }
      const failed = !["ok", "partial"].includes(d.status);
      step.done = true;
      row(step, failed ? "err" : "ok pop", failed ? `${stepLabel(d.name, true, step.input)} · didn't work` : stepLabel(d.name, true, step.input));
      if (failed) step.el.insertBefore(h("div", { class: "step-note err" }, errorText(d.summary)), step.subs);
      if (!busy()) view.running("Thinking…");  // the model reads the results next
      sync();
    },
    wait(id) {
      const step = steps.get(id);
      if (step) row(step, "run", `${stepLabel(step.name, false)} · waiting for your answer`);
      head.classList.add("waiting");
      say.classList.remove("shimmer");
      waitStart ??= performance.now();
      tell("Waiting for your answer, in the message box");
      sync();
    },
    answered(id) {
      const step = steps.get(id);
      if (step) { step.done = true; row(step, "ok pop", `${stepLabel(step.name, false)} · you answered`); }
      sync();
    },
    evidence(step, a) {  // what the step's tool showed, under it (a run's code: already shown with its step)
      const node = evidenceEl(a, true, step.input?.code);
      if (node) step.subs.append(h("div", { class: "sub ok enter" }, node));
    },
    // The turn is done: the head says how it went and the work folds away (unless the user opened or closed it, or
    // nothing came after the steps to read). seconds: a live turn's length, or its trace's for a saved chat.
    // Returns {said, more, shown}: shown - the head says it, so the line under the reply doesn't again.
    finish(seconds, answered = true) {
      const out = summary(seconds, false);
      settle("didn't finish", out);
      head.hidden = !seconds && !steps.size;  // an old saved answer with no trace: nothing to say
      if (steps.size && answered && !touched) fold(false);
      return { ...out, shown: true };
    },
    // The part before a message the user sent while the turn worked (app.js): it ends here as a turn does - its head
    // says how long it worked and its steps fold - and the work after the message gets a head of its own.
    // seconds: a saved chat's (from the messages' times); live, its own clock.
    part(seconds) {
      const out = summary(seconds ?? view.elapsed(), false);
      settle("didn't finish", out);
      if (steps.size && !touched) fold(false);
      return out;
    },
    // stopped, or failed: it stays open; with no step, a call it was writing says how far it got
    stop(seconds, how = "stopped") {
      const worked = seconds ?? ((waitStart ?? performance.now()) - t0 - waited) / 1000;
      const out = summary(worked, how === "stopped");
      if (!steps.size && composed?.file) out.more = `${out.more} · ${composing(composed).replace(/…$/, "")} didn't finish`;
      settle(how, out);
      return { ...out, shown: true };
    },
  };
  sync();
  return view;
}
