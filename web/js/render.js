// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// A reply as the user sees it - one writer: only what the reply places is shown, where it places it.
//   ![caption](charts/x.chart.json)  a chart, drawn live in the app's theme (Chart.js, its colours from the tokens)
//   ![caption](game.html)            the page, in the sealed frame (no network, Zen's colours as --zen-* variables)
//   ![caption](picture.png)          the picture
//   ```mermaid                       the diagram, in the theme
//   [name](report.docx)              the file, opened from the workspace

import { chartCard } from "./charts.js";
import { codeBlocks, css, escapeHtml, h, markdown, polish, svg } from "./util.js";
import { htmlFrame } from "./frame.js";

export const fileUrl = (wsId, path) =>
  `/api/workspaces/${encodeURIComponent(wsId)}/files/${path.split("/").map(encodeURIComponent).join("/")}`;
const PICTURE = /\.(png|jpe?g|gif|webp|svg)$/i;

export function renderReply(text, wsId) {
  const el = h("div", { class: "answer md" });
  // a line that is only a number and a full stop ("36.") is an answer, not an empty numbered list (Markdown's reading)
  el.innerHTML = markdown(String(text || "").replace(/^(\s*\d+)\.(\s*)$/gm, "$1\\.$2"));
  el.querySelectorAll("pre > code.language-mermaid").forEach(block => {
    const box = h("div", { class: "diagram" }, h("p", { class: "muted" }, "Drawing…"));
    block.parentElement.replaceWith(box);
    drawMermaid(box, block.textContent);
  });
  codeBlocks(el);
  polish(el);
  el.querySelectorAll("img[data-item]").forEach(img => place(img, img.dataset.item, img.getAttribute("alt") || "", wsId));
  el.querySelectorAll("a[href]").forEach(a => {
    const href = a.getAttribute("href") || "";
    // a workspace file's path becomes its address; an address (a web link, /api/... of a placed file) stays as it is
    if (!/^(?:[a-z][a-z0-9+.-]*:|\/|#)/i.test(href)) a.href = fileUrl(wsId, decodeURI(href));
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  });
  return el;
}

async function place(img, path, caption, wsId) {
  const spot = img.closest("p") && img.closest("p").textContent.trim() === "" ? img.closest("p") : img;
  const url = fileUrl(wsId, path);
  try {
    if (/\.chart\.json$/i.test(path)) {
      const spec = await (await fetch(url)).json();
      spot.replaceWith(chartCard({ type: "chart", ...spec, title: spec.title || caption }));
    } else if (/\.html?$/i.test(path)) {
      const page = await (await fetch(url)).text();
      spot.replaceWith(h("div", { class: "card page-card" }, h("div", { class: "card-head" }, h("h4", {}, caption || path)),
        htmlFrame(page, caption || path, path)));
    } else if (PICTURE.test(path)) {
      const pic = h("img", { class: "placed", src: url, alt: caption, loading: "lazy", title: caption });
      pic.addEventListener("error", () => pic.replaceWith(missing(path)), { once: true });
      spot.replaceWith(h("figure", { class: "placed-figure" }, pic, caption ? h("figcaption", {}, caption) : null));
    } else {
      spot.replaceWith(h("a", { class: "file-chip", href: url, target: "_blank", rel: "noopener" },
        h("span", { html: svg("doc") }), caption || path));
    }
  } catch {
    spot.replaceWith(missing(path));
  }
}

const missing = path => h("span", { class: "missing" }, `${path} isn't in the workspace`);

// ---------------------------------------------------------------- Mermaid, in the theme (kept from v1's cards.js)
let mermaid = null, seq = 0;
const diagrams = [];
export async function drawMermaid(box, code) {
  try {
    mermaid ??= (await import("https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.esm.min.mjs")).default;
    const dark = document.documentElement.dataset.theme !== "light";
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, theme: "base",
      flowchart: { curve: "basis", padding: 14, useMaxWidth: false },
      themeVariables: { darkMode: dark, fontFamily: css("--font"), fontSize: "14px", primaryColor: css("--bubble"),
        primaryTextColor: css("--ink"), primaryBorderColor: css("--data"), lineColor: css("--soft"),
        secondaryColor: css("--surface"), tertiaryColor: css("--surface"), edgeLabelBackground: css("--surface") } });
    await mermaid.parse(code);
    const { svg: drawing } = await mermaid.render(`mmd-${++seq}`, code);
    box.innerHTML = drawing;
    if (!diagrams.some(d => d.box === box)) diagrams.push({ box, code });
  } catch (e) {
    box.replaceChildren(h("div", { class: "diagram-fail" }, h("b", {}, "This diagram couldn't be drawn"),
      h("pre", { class: "code" }, escapeHtml(String(e?.message || e).split("\n")[0]))));
  }
}
export function redrawDiagrams() {
  for (let i = diagrams.length - 1; i >= 0; i--) {
    if (!diagrams[i].box.isConnected) diagrams.splice(i, 1);
    else drawMermaid(diagrams[i].box, diagrams[i].code);
  }
}
