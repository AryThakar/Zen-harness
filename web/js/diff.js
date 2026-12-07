// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// What changed between two versions of a file, as git shows it: removed lines red, added lines green, each with its
// line number before and after; long unchanged stretches fold to a line that opens them. The line diff is Myers' (the
// fewest lines removed and added), on what lies between the common start and end.

import { h, plural } from "./util.js";

const CONTEXT = 3;        // unchanged lines kept around a change
const MAX_CELLS = 2e7;    // the diff's work (lines x changes): past this, too many changes to show line by line

// The steps from a to b: [kind, line in a, line in b] - kind "=" (both), "-" (a only), "+" (b only); null: too many
export function diffLines(a, b) {
  let pre = 0, suf = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
  const x0 = a.slice(pre, a.length - suf), y0 = b.slice(pre, b.length - suf);
  const middle = myers(x0, y0);
  if (!middle) return null;
  const out = [];
  for (let i = 0; i < pre; i++) out.push(["=", i, i]);
  for (const [k, i, j] of middle) out.push([k, i < 0 ? -1 : i + pre, j < 0 ? -1 : j + pre]);
  for (let i = 0; i < suf; i++) out.push(["=", a.length - suf + i, b.length - suf + i]);
  return out;
}

function myers(a, b) {
  const n = a.length, m = b.length, max = n + m, off = max + 1;
  if (!n && !m) return [];
  const v = new Int32Array(2 * max + 3), trace = [];
  for (let d = 0; d <= max; d++) {
    if ((d + 1) * (2 * max + 3) > MAX_CELLS) return null;
    trace.push(v.slice());
    for (let k = -d; k <= d; k += 2) {
      let x = k === -d || (k !== d && v[off + k - 1] < v[off + k + 1]) ? v[off + k + 1] : v[off + k - 1] + 1;
      let y = x - k;
      while (x < n && y < m && a[x] === b[y]) { x++; y++; }
      v[off + k] = x;
      if (x >= n && y >= m) return back(trace, n, m, off);
    }
  }
  return null;
}

function back(trace, n, m, off) {
  const out = [];
  let x = n, y = m;
  for (let d = trace.length - 1; d >= 0; d--) {
    const v = trace[d], k = x - y;
    const prev = k === -d || (k !== d && v[off + k - 1] < v[off + k + 1]) ? k + 1 : k - 1;
    const px = v[off + prev], py = px - prev;
    while (x > px && y > py) { out.push(["=", x - 1, y - 1]); x--; y--; }
    if (d > 0) out.push(x === px ? ["+", -1, y - 1] : ["-", x - 1, -1]);
    x = px; y = py;
  }
  return out.reverse();
}

const lines = text => { const l = String(text).replace(/\r\n?/g, "\n").split("\n"); if (l.at(-1) === "") l.pop(); return l; };

// The view: {el, added, removed} - el null when there are too many changes to show line by line
export function diffView(before, after) {
  const a = lines(before), b = lines(after), steps = diffLines(a, b);
  if (!steps) return { el: null, added: 0, removed: 0 };
  const added = steps.filter(s => s[0] === "+").length, removed = steps.filter(s => s[0] === "-").length;
  if (!added && !removed) return { el: h("p", { class: "muted ver-none" }, "No change in the text."), added, removed };
  const row = ([k, i, j]) => h("div", { class: `dl ${k === "+" ? "add" : k === "-" ? "del" : "ctx"}` },
    h("span", { class: "dn" }, i >= 0 ? i + 1 : ""), h("span", { class: "dn" }, j >= 0 ? j + 1 : ""),
    h("span", { class: "ds" }, k === "=" ? " " : k === "+" ? "+" : "−"), h("span", { class: "dt" }, (k === "+" ? b[j] : a[i]) || " "));
  // unchanged lines farther than CONTEXT from a change fold into one line that opens them
  const near = steps.map(() => false);
  steps.forEach((s, n) => { if (s[0] !== "=") for (let t = Math.max(0, n - CONTEXT); t <= Math.min(steps.length - 1, n + CONTEXT); t++) near[t] = true; });
  const rows = [];
  for (let n = 0; n < steps.length;) {
    if (near[n]) { rows.push(row(steps[n])); n++; continue; }
    const start = n;
    while (n < steps.length && !near[n]) n++;
    const hidden = steps.slice(start, n);
    const gap = h("button", { class: "dl gap", type: "button", title: "Show these lines" }, `⋯ ${plural(hidden.length, "unchanged line")}`);
    gap.addEventListener("click", () => gap.replaceWith(...hidden.map(row)));
    rows.push(gap);
  }
  return { el: h("div", { class: "diff", role: "table", "aria-label": `${added} lines added, ${removed} removed` }, rows), added, removed };
}
