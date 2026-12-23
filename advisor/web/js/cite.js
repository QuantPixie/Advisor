// Where a statement came from: the small labelled marks an analysis carries, and the drawer they open.
// The server has already dropped every mark that pointed at nothing, so each one shown leads somewhere:
// a news item the analyst was shown, a fact it found on the web, or a section of the measured data.

import { ago, dateTime } from "./format.js";
import { html, t } from "./i18n.js";
import { createContext, useContext } from "./lib.js";
import { Drawer, Icon } from "./ui.js";

/** `{ sources, open(ref, source) }` for the advisory whose text is being rendered underneath. */
export const Sources = createContext({ sources: {}, open: () => {} });

const MARK = /\[(n\d+|r\d+|d:[a-z_]+)\]/;
const ICON = { news: "news", web: "external", data: "chart" };
const name = (source) => (source.kind === "news" ? source.publisher || t("新闻") : source.kind === "web" ? source.source || t("联网查证") : source.label);
const about = (source) => (source.kind === "news" ? source.title : source.kind === "web" ? source.claim : source.origin) || "";
/** A name short enough to sit inside a sentence: "彭博社（Yahoo Finance 转载）" reads as "彭博社". */
const brief = (source) => {
  const short = name(source).split(/[（(]/)[0].trim() || name(source);
  return short.length > 14 ? `${short.slice(0, 13)}…` : short;
};

/** A piece of the analyst's prose with its marks turned into buttons. Text without marks passes through. */
export function Cited({ text }) {
  const { sources, open } = useContext(Sources);
  if (typeof text !== "string" || !MARK.test(text)) return text ?? null;
  return text.split(new RegExp(MARK.source, "g")).map((part, index) => {
    if (index % 2 === 0) return part;
    const source = sources?.[part];
    if (!source) return null;  // nothing on file behind it: say nothing rather than show a dead mark
    const pick = (event) => { event.preventDefault(); event.stopPropagation(); open(part, source); };
    return html`<button type="button" key=${index} class="cite" title=${t`${name(source)}：${about(source)}（点开看出处）`} onClick=${pick}>
      <${Icon} name=${ICON[source.kind]} size=${11} />${brief(source)}</button>`;
  });
}

const simple = (item) => item == null || typeof item !== "object";
const figure = (item) => (item == null ? "—" : typeof item === "number" ? item.toLocaleString("en-US", { maximumFractionDigits: 3 })
  : simple(item) ? String(item) : JSON.stringify(item));
const records = (value) => value.length > 0 && !value.some((item) => simple(item) || Array.isArray(item));

/** Every figure in a section of the data, named by its path (`trend.ma20`); a list of records is kept whole. */
const figures = (value, path = "") => (simple(value) ? [[path, figure(value)]]
  : Array.isArray(value) ? [[path, records(value) ? value : value.map(figure).join(t("、")) || "—"]]
  : Object.entries(value).flatMap(([key, item]) => figures(item, path ? `${path}.${key}` : key)));

/** A section of the measured data exactly as the analyst was given it, under the names it was given. */
function Raw({ value }) {
  return html`<table class="kv raw"><tbody>${figures(value).map(([path, found]) => (typeof found === "string"
    ? html`<tr key=${path}><td><code>${path}</code></td><td>${found}</td></tr>`
    : html`<tr key=${path}><td colspan="2"><code>${path}</code><${Records} items=${found} /></td></tr>`))}</tbody></table>`;
}

function Records({ items }) {
  const columns = [...new Set(items.flatMap((item) => Object.keys(item)))];
  return html`<div class="table-wrap"><table class="records">
    <thead><tr>${columns.map((column) => html`<th key=${column}><code>${column}</code></th>`)}</tr></thead>
    <tbody>${items.map((item, index) => html`<tr key=${index}>${columns.map((column) => html`<td key=${column}>${figure(item[column])}</td>`)}</tr>`)}</tbody>
  </table></div>`;
}

const UNMATCHED = {
  unfetched: t("没取到这个网页。"),
  partial: t("网页只取到一部分，取到的部分里没有这段摘录。"),
  different: t("取到了网页，但摘录和网页文字对不上。"),
};

/** Whether the passage was found on the page itself, as the dashboard fetched it. Analyses from before
 *  that was looked at have no answer, and say so. */
function PageCheck({ check }) {
  if (check?.status === "page") return html`<div class="note good"><${Icon} name="check" /><div class="stack tight"><b>已和原网页核对</b>
    <div class="small">${t`${dateTime(check.at)} 取到的网页里有这段原文。只核对文字，不判断说法是否属实。`}</div></div></div>`;
  if (UNMATCHED[check?.status]) return html`<div class="note"><${Icon} name="alert" /><div class="stack tight"><b>没能和原网页核对</b>
    <div class="small">${UNMATCHED[check.status]}</div></div></div>`;
  return html`<div class="note"><${Icon} name="info" /><div><b>未核对</b></div></div>`;
}

/** A matched passage supports only a transcription check. Older reports have no such receipt. */
export function Excerpt({ source }) {
  const status = source.quote_status, check = html`<${PageCheck} check=${source.quote && source.page_check} />`;
  if (!source.quote) return html`${check}${status === "mismatch"
    ? html`<div class="small muted">摘录或出处与材料不符，已隐去摘录。请核对原文。</div>`
    : html`<div class="small muted">没有可核对的摘录，请查阅原文。</div>`}`;
  return html`${check}<details class="ticket-basis"><summary>${status === "memo"
    ? source.page_check ? t("模型摘录，和同一出处的备忘一致") : t("模型摘录与同一出处的备忘一致，未核对网页")
    : t("模型摘录待核实，未与同一出处的备忘核对")}</summary>
    <blockquote class="excerpt">${source.quote}</blockquote>
  </details>`;
}

/**
 * The drawer for a fact found on the web or a section of the data. `children` is the panel that
 * draws that section on the page; `evidence` is the same section exactly as the analyst was given it.
 */
export function SourceDrawer({ source, writtenAt, evidence, onClose, children }) {
  if (source.kind === "web") {
    return html`<${Drawer} title="出处：联网查到的事实" onClose=${onClose}>
      <div class="advice" style="line-height: 1.7">${source.claim}</div>
      <${Excerpt} source=${source} />
      <div class="stack tight">
        <div class="label">来源</div>
        <div>${source.source || t("模型没有写明来源名称")}</div>
        ${source.url
          ? html`<a class="btn" href=${source.url} target="_blank" rel="noopener noreferrer" style="align-self:flex-start"><${Icon} name="external" size=${14} />打开原文核对</a>
              <div class="small muted" style="overflow-wrap:anywhere">${source.url}</div>`
          : html`<div class="note"><${Icon} name="alert" /><div>模型没有给出链接：这条只能当线索，核实之前不要当作事实。</div></div>`}
      </div>
      <div class="small muted">这是分析师联网检索时查到并写进研判的；链接是它给出的出处，内容以原文为准。</div>
    <//>`;
  }
  return html`<${Drawer} title=${t`出处：${source.label}`} onClose=${onClose} wide>
    <div class="stack tight">
      <div style="line-height: 1.7">${source.origin}。</div>
      <div class="small muted">${writtenAt ? t`下面是看板此刻的这部分数据；研判写于 ${ago(writtenAt)}（${dateTime(writtenAt)}），当时的数字见最下方。`
        : t("下面是看板此刻的这部分数据。")}</div>
    </div>
    ${children}
    ${evidence != null && html`<details class="ticket-basis"><summary>研判时分析师看到的原始数据</summary>
      <div style="margin-top: 10px"><${Raw} value=${evidence} /></div></details>`}
  <//>`;
}
