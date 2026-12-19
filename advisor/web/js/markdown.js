// Markdown, as far as the assistant writes it: headings, lists, tables, quotes, code, emphasis and
// links. It is turned into elements, never into markup, so nothing a model wrote (or read on the web
// and repeated) can run in the page; a link opens only if it is an http(s) address.

import { html } from "./i18n.js";

const INLINE = /(`[^`\n]+`)|(\*\*[^\n]+?\*\*)|(\*[^*\s][^*\n]*?\*)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"'）】》，。；、]+)/g;
const BULLET = /^(\s*)(?:[-*+]|(\d+)[.)])\s+(.*)$/;
const HEADING = /^(#{1,4})\s+(.+?)\s*#*$/;
const RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
const FENCE = /^\s*```/;
const DIVIDER = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

const outside = (href, words) => html`<a href=${href} target="_blank" rel="noopener noreferrer">${words}</a>`;

/** The emphasis, code and links inside one run of text. */
function inline(text) {
  const parts = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    const [whole, code, bold, italic, label, href, bare] = match;
    if (match.index > last) parts.push(text.slice(last, match.index));
    parts.push(code ? html`<code>${code.slice(1, -1)}</code>`
      : bold ? html`<strong>${inline(bold.slice(2, -2))}</strong>`
      : italic ? html`<em>${inline(italic.slice(1, -1))}</em>`
      : label ? outside(href, inline(label)) : outside(bare, bare));
    last = match.index + whole.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

/** Lines of one paragraph: a line break the writer made is a line break the reader sees. */
const flowing = (lines) => lines.flatMap((line, index) => (index ? [html`<br />`, ...inline(line)] : inline(line)));
const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
const indent = (line) => line.match(/^\s*/)[0].length;

/** A list and whatever is nested under its items, from the lines that make it up. */
function list(lines) {
  const depth = indent(lines[0]);
  const items = [];
  for (const line of lines) {
    const bullet = line.match(BULLET);
    if (bullet && indent(line) <= depth) items.push({ words: [bullet[3]], under: [], numbered: bullet[2] != null });
    else if (bullet) items.at(-1).under.push(line);
    else if (items.at(-1).under.length) items.at(-1).under.push(line);
    else items.at(-1).words.push(line.trim());
  }
  const rows = items.map((item) => html`<li>${flowing(item.words)}${item.under.length > 0 && list(item.under)}</li>`);
  return items[0].numbered ? html`<ol>${rows}</ol>` : html`<ul>${rows}</ul>`;
}

/** Text written in Markdown, as elements. */
export function Markdown({ text }) {
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  const starts = (line) => HEADING.test(line) || BULLET.test(line) || FENCE.test(line) || RULE.test(line) || /^\s*>/.test(line);
  for (let at = 0; at < lines.length;) {
    const line = lines[at];
    const take = (belongs) => { const taken = []; while (at < lines.length && belongs(lines[at], taken)) taken.push(lines[at++]); return taken; };
    if (!line.trim()) { at++; continue; }
    if (FENCE.test(line)) {
      at++;
      blocks.push(html`<pre><code>${take((next) => !FENCE.test(next)).join("\n")}</code></pre>`);
      at++;
    } else if (HEADING.test(line)) {
      const [, marks, words] = line.match(HEADING);
      blocks.push(html`<div class=${`md-h md-h${marks.length}`} role="heading" aria-level=${marks.length + 2}>${inline(words)}</div>`);
      at++;
    } else if (RULE.test(line)) {
      blocks.push(html`<hr class="divider" />`);
      at++;
    } else if (line.includes("|") && DIVIDER.test(lines[at + 1] || "")) {
      const head = cells(line);
      const side = cells(lines[at + 1]).map((rule) => (/-:$/.test(rule) ? "right" : ""));  // numbers, usually
      at += 2;
      const rows = take((next) => next.includes("|") && next.trim()).map(cells);
      blocks.push(html`<div class="table-wrap"><table class="data md-table">
        <thead><tr>${head.map((cell, column) => html`<th class=${side[column]}>${inline(cell)}</th>`)}</tr></thead>
        <tbody>${rows.map((row) => html`<tr>${head.map((_, column) => html`<td class=${`${side[column] || ""} num`}>${inline(row[column] || "")}</td>`)}</tr>`)}</tbody>
      </table></div>`);
    } else if (/^\s*>/.test(line)) {
      blocks.push(html`<blockquote class="excerpt">${flowing(take((next) => /^\s*>/.test(next)).map((quoted) => quoted.replace(/^\s*>\s?/, "")))}</blockquote>`);
    } else if (BULLET.test(line)) {
      // An item's own continuation lines and whatever is nested under it are indented; a blank line ends the list.
      blocks.push(list(take((next, taken) => next.trim() && (BULLET.test(next) || (taken.length > 0 && indent(next) > 0)))));
    } else {
      blocks.push(html`<p>${flowing(take((next, taken) => next.trim() && !(taken.length && starts(next))).map((words) => words.trim()))}</p>`);
    }
  }
  return html`<div class="md">${blocks}</div>`;
}
