// SPDX-License-Identifier: Apache-2.0
// Hints in the app's own style. Every element with a title shows it as the app's tooltip, not the browser's plain box
// (2026-12-06: "PCI-Express-Base-Specification-Revision-6.0.pdf (page 1210)" in a grey system box): while the pointer
// is on it, its title moves to data-tip, so the browser has nothing of its own to show. One tooltip for the page,
// placed above the element (below when there is no room), after a short pause; gone on a click, a key or a scroll.

let tip = null, on = null, timer = 0;
const PAUSE = 380;  // ms on an element before its hint shows - a pointer passing over shows nothing

export function wireTips() {
  tip = document.createElement("div");
  tip.className = "zen-tip";
  tip.setAttribute("role", "tooltip");
  document.body.append(tip);
  document.addEventListener("pointerover", e => {
    if (e.pointerType && e.pointerType !== "mouse") return;  // touch: no hover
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
    if (!el.dataset.tip) return;
    on = el;
    timer = setTimeout(() => show(el), PAUSE);
  });
  document.addEventListener("pointerout", e => { if (on && !on.contains(e.relatedTarget)) hide(); });
  for (const name of ["pointerdown", "keydown", "wheel", "scroll"]) document.addEventListener(name, hide, true);
}

// A hint that only repeats words already in full view says nothing (a project's name over its own name): it shows
// only when they are cut short
const repeats = el => el.dataset.tip.trim() === el.textContent.trim()
  && el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight;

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
  tip.style.left = "0px";
  tip.style.top = "0px";
  tip.classList.add("on");
  const r = drawn(el), w = tip.offsetWidth, ht = tip.offsetHeight;
  const top = r.top - ht - 8 >= 6 ? r.top - ht - 8 : r.bottom + 8;
  tip.style.left = `${Math.round(Math.min(Math.max(6, r.left + r.width / 2 - w / 2), innerWidth - w - 6))}px`;
  tip.style.top = `${Math.round(top)}px`;
}

function hide() {
  clearTimeout(timer);
  on = null;
  tip?.classList.remove("on");
}
