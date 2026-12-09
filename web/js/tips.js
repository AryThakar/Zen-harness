// SPDX-License-Identifier: Apache-2.0
// Hints in the app's own style. Every element with a title shows it as the app's tooltip, not the browser's plain box
// (2026-12-06: "PCI-Express-Base-Specification-Revision-6.0.pdf (page 1210)" in a grey system box): while the pointer
// is on it, its title moves to data-tip, so the browser has nothing of its own to show. One tooltip for the page,
// placed above the element (below when there is no room), after a short pause; gone on a click, a key or a scroll.

let tip = null, on = null, timer = 0, watch = 0;
const PAUSE = 380;  // ms on an element before its hint shows - a pointer passing over shows nothing
const FRAMES = "iframe, embed, object";

export function wireTips() {
  tip = document.createElement("div");
  tip.className = "zen-tip";
  tip.setAttribute("role", "tooltip");
  document.body.append(tip);
  document.addEventListener("pointerover", e => {
    if (e.pointerType && e.pointerType !== "mouse") return;  // touch: no hover
    // a page inside a frame (a game, a PDF, a video) is another document: the pointer in it is never seen here, so a
    // hint shown over it would stay while the user plays (2026-12-08: "samurai.html" over the game). Its title stays
    // its name for a screen reader; no hint, and any hint showing goes
    if (e.target.closest?.(FRAMES)) return hide();
    const el = e.target.closest?.("[title], [data-tip]");
    if (!el || el === on) return;
    const said = el.getAttribute("title");
    if (said != null) {
      el.removeAttribute("title");
      if (said) {
        el.dataset.tip = said;
        // an icon button named only by its title keeps its name for a screen reader
        if (!el.hasAttribute("aria-label") && !el.textContent.trim()) el.setAttribute("aria-label", said);
      }
    }
    hide();
    if (!el.dataset.tip || big(el)) return;
    on = el;
    timer = setTimeout(() => show(el), PAUSE);
  });
  document.addEventListener("pointerout", e => { if (on && !on.contains(e.relatedTarget)) hide(); });
  for (const name of ["pointerdown", "keydown", "wheel", "scroll"]) document.addEventListener(name, hide, true);
  addEventListener("blur", hide);  // a click into a frame, another window: this page no longer has the pointer's events
}

// A hint is for a control or a name. Over a big area - a diagram, a picture, a page's preview - it would lie on what the
// user is reading for as long as the pointer rests there (the pointer's shape says it opens); its words stay its name
const BIG = 60000;  // px²: about 400 x 150
const MEDIA = "img, svg, canvas, video, iframe";
const big = el => {
  const r = el.getBoundingClientRect();
  if (r.width * r.height > BIG) return true;
  // what holds a picture, a diagram or a page's preview is that thing, at any size (a small window draws a diagram small)
  return [...el.querySelectorAll(MEDIA)].some(m => { const b = m.getBoundingClientRect(); return b.width > 120 && b.height > 80; });
};

// A hint that only repeats words already in full view says nothing (a project's name over its own name; a number tile's
// note under its number): it shows only when they are cut short - the element's own text or a part of it that hides
// what overflows (a note of 3 lines at most)
const cut = n => n.scrollWidth > n.clientWidth + 1 || n.scrollHeight > n.clientHeight + 1;
const hides = n => getComputedStyle(n).overflow !== "visible";
const repeats = el => el.textContent.includes(el.dataset.tip.trim())
  && !cut(el) && ![...el.querySelectorAll("*")].some(n => hides(n) && cut(n));

// The element as drawn: its box, and any part of it reaching outside that box - a file chip's remove button on its
// corner - so the hint never covers a piece of what it names (2026-12-08: a picture's name lay over the top of its ✕)
function drawn(el) {
  const r = el.getBoundingClientRect();
  let top = r.top, bottom = r.bottom;
  for (const part of el.children) {
    const p = part.getBoundingClientRect();
    if (p.width && p.height) { top = Math.min(top, p.top); bottom = Math.max(bottom, p.bottom); }
  }
  return { left: r.left, width: r.width, top, bottom };
}

function show(el) {
  if (!el.isConnected || on !== el || repeats(el)) return;
  tip.textContent = el.dataset.tip;
  // a heading line above it, as a chart's hover card has: a number tile's number over its note
  if (el.dataset.tipHead) tip.prepend(Object.assign(document.createElement("b"), { textContent: el.dataset.tipHead }));
  tip.style.left = "0px";
  tip.style.top = "0px";
  tip.classList.add("on");
  const r = drawn(el), w = tip.offsetWidth, ht = tip.offsetHeight;
  const top = r.top - ht - 8 >= 6 ? r.top - ht - 8 : r.bottom + 8;
  tip.style.left = `${Math.round(Math.min(Math.max(6, r.left + r.width / 2 - w / 2), innerWidth - w - 6))}px`;
  tip.style.top = `${Math.round(top)}px`;
  // what it names can go while it shows - a Stop button when the answer ends, a card redrawn - with the pointer still:
  // the hint goes with it, not at the pointer's next move
  clearInterval(watch);
  watch = setInterval(() => { if (!on || !on.isConnected || !on.getClientRects().length) hide(); }, 250);
}

function hide() {
  clearTimeout(timer);
  clearInterval(watch);
  on = null;
  tip?.classList.remove("on");
}
