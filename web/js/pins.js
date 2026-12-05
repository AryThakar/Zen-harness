// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Files pinned to the chat (v1's design, docs/history/REBUILD_PLAN.md 2.2): what in them matches each message goes with
// every turn - the server builds that view for the turn and keeps none of it (agents/snapshot.py). Shown as chips beside
// the chat's title (on a phone in a row of their own above the message box); pinned and unpinned there, in the files
// drawer and in the @ menu - and by Zen (its pin tool), whose change arrives on the chat's event stream.

import { $, fileTile, h, svg, toast } from "./util.js";

export const hooks = { chat: () => null, put: async pins => ({ pins }), open: () => {} };
export const pinned = () => hooks.chat()?.pins || [];
export const isPinned = path => pinned().includes(path);

export async function setPins(paths) {
  const chat = hooks.chat();
  if (!chat) return;
  try { chat.pins = (await hooks.put(paths)).pins; } catch (e) { toast(e.message, true); }
  renderPins();
}

export const togglePin = path => setPins(isPinned(path) ? pinned().filter(p => p !== path) : [...pinned(), path]);

export function pinsChanged(pins) {  // Zen pinned or unpinned a file
  const chat = hooks.chat();
  if (!chat) return;
  chat.pins = pins || [];
  renderPins();
}

export function renderPins() {
  const chip = path => h("span", { class: "pin-chip" },
    h("button", { class: "pin-open", type: "button", title: `${path} is pinned: what in it matches each message goes with it`,
                  onclick: () => hooks.open(path) }, fileTile(path), h("span", { class: "pin-name" }, path.split("/").pop())),
    h("button", { class: "pin-x", type: "button", title: "Unpin", "aria-label": `Unpin ${path}`, html: svg("cross"),
                  onclick: () => togglePin(path) }));
  for (const box of [$("#pins"), $("#pinsDock")]) {
    if (!box) continue;
    box.replaceChildren(...pinned().map(chip));
    box.hidden = !pinned().length;
  }
}
