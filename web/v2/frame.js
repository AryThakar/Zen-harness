// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// The sealed frame an HTML file runs in (kept from v1's files.js): its own origin, no network, Zen's colours as
// CSS variables (--zen-*) so a page the model wrote looks like Zen in either theme.

import { h, svg } from "../js/util.js";

// An HTML file runs - its scripts, styles and inline pictures - in a frame sealed two ways: the sandbox gives it
// an origin of its own (no access to this app, its storage or its API), and this policy, read before anything
// in the file, lets it load nothing from anywhere (no network, no other pages).
const SEALED = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; ` +
  `script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; ` +
  `font-src data:; connect-src 'none'; form-action 'none'; frame-src 'none'">`;

// The page around the HTML a model writes: the head, a base style and Zen's own colours as CSS variables - so the
// model writes only what is on the page (its HTML, <style> and <script>) and it looks like Zen in either theme. A
// whole document keeps its own head, the base first so its own styles win. (The contract, for the model: the files
// tool's HTML_PAGE in registry.py.)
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
    `button,input,select,textarea{font:inherit}</style>` +
    `<script>(()=>{try{localStorage.length;return}catch(e){}const d=Object.assign(Object.create(null),` +
    `${saved.replace(/</g, "\\u003c")}),keep=()=>parent.postMessage({zenStore:{...d}},"*"),` +
    `s={getItem:k=>k in d?d[k]:null,setItem:(k,v)=>{d[k]=String(v);keep()},removeItem:k=>{delete d[k];keep()},` +
    `clear:()=>{for(const k in d)delete d[k];keep()},key:i=>Object.keys(d)[i]??null,get length(){return Object.keys(d).length}};` +
    `try{Object.defineProperty(window,"localStorage",{value:s,configurable:true})}catch(e){}})()</script>`;
}
export function pageOf(text, store = null) {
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
export function htmlFrame(text, title, store = null) {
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
    try { localStorage.setItem(pageStore(store), JSON.stringify(e.data.zenStore).slice(0, 200_000)); } catch {}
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

