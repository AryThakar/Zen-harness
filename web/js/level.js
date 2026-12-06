// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// The thinking level as the app's own menu (2026-12-06: the browser's own select looked foreign beside the message box):
// a small button with the level and a chevron; its menu opens above it and says what each level does. The native select
// stays, hidden, as the value the rest of the page reads (app.js level()) - a pick sets it and sends its change event.

import { $, h, svg } from "./util.js";

const ABOUT = { low: "Answers quickly", high: "Thinks before it answers", max: "Thinks longest, for hard problems" };
const CHEV = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg>';

export function wireLevel() {
  const select = $("#level");
  if (!select) return;
  const now = h("span", { class: "level-now" });
  // the word and the level in one pill, one height and one line (2026-12-06: "Thinking" beside a pill read as two things)
  const button = h("button", { class: "level-btn", type: "button", "aria-haspopup": "menu", "aria-expanded": "false",
    "aria-label": "Thinking level" }, h("span", { class: "level-word" }, "Thinking"), now, h("span", { class: "level-chev", html: CHEV }));
  select.classList.add("level-native");
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  select.after(button);
  const say = () => { now.textContent = select.selectedOptions[0]?.textContent || ""; };
  say();
  select.addEventListener("change", say);

  let menu = null;
  const close = () => {
    menu?.remove();
    menu = null;
    button.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", keys, true);
  };
  const outside = e => { if (!menu?.contains(e.target) && !button.contains(e.target)) close(); };
  const keys = e => { if (e.key === "Escape") { e.preventDefault(); close(); button.focus(); } };
  const pick = value => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    close();
    button.focus();
  };
  button.addEventListener("click", e => {
    e.preventDefault();  // it sits in a <label>: the click is the menu's, not the hidden select's
    if (menu) { close(); return; }
    menu = h("div", { class: "menu level-menu", role: "menu" }, h("div", { class: "menu-head" }, "How much Zen thinks"),
      [...select.options].map(o => {
        const chosen = o.value === select.value;
        return h("button", { class: `menu-item${chosen ? " on" : ""}`, type: "button", role: "menuitemradio",
          "aria-checked": String(chosen), onclick: () => pick(o.value) },
          h("span", { class: "lv-text" }, h("b", {}, o.textContent), h("small", {}, ABOUT[o.value] || "")),
          chosen ? h("span", { class: "lv-check", html: svg("check") }) : null);
      }));
    document.body.append(menu);
    const r = button.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(r.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, r.top - menu.offsetHeight - 8)}px`;  // above it: the button sits at the bottom
    button.setAttribute("aria-expanded", "true");
    // the chosen level takes the focus (a selector list would give the first in the page, Low); its ring only when the
    // menu was opened from the keyboard (a click's detail is 0 then)
    (menu.querySelector(".menu-item.on") || menu.querySelector(".menu-item"))?.focus({ focusVisible: e.detail === 0 });
    setTimeout(() => {
      document.addEventListener("pointerdown", outside, true);
      document.addEventListener("keydown", keys, true);
    });
  });
}
