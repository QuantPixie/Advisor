// How far one story can be trusted, and what was looked up about it. Both belong to a story and to the
// analysis it set off, so that is where they are shown: in the story's own drawer, in the analysis's,
// and behind a mark in the text that leans on them. What a stock's news has been worth as a whole is
// another thing, and the stock page's own to show.

import { Cited, Excerpt } from "./cite.js";
import { dateTime } from "./format.js";
import { html, t } from "./i18n.js";
import { Card, Chip, Delta, Icon, RiskMeter } from "./ui.js";

const PRICED = { not_yet: t("尚未反映"), partly: t("部分反映"), mostly: t("基本反映"), unclear: t("看不清") };

export function Kv({ rows }) {
  return html`<table class="kv"><tbody>
    ${rows.filter(Boolean).map(([label, value, hint]) => html`<tr><td title=${hint}>${label}</td><td>${value ?? "—"}</td></tr>`)}
  </tbody></table>`;
}

export function Bullets({ items, icon = "chevron", tone }) {
  if (!items?.length) return null;
  return html`<ul class="bullets">${items.map((item) => html`<li>
    <span class=${tone ? `sev-icon sev-${tone}` : "muted"}><${Icon} name=${icon} size=${13} /></span><span>${item}</span></li>`)}</ul>`;
}

const sourceName = (source) => (source || "").replace(/^\[(.+?)\]\(\S+\)$/, "$1");  // advisories stored before the server tidied this

/**
 * How far one story can be trusted. `signals` is what the rules measured: who reported it, whether a
 * filing backs it, what the price did before it. `manipulation` and `event` are the analyst's own
 * reading, where the story was analysed; `measured` is when that was. A story nobody analysed has the
 * rules' signals alone, taken as the market and the filings stand now.
 */
export function Trust({ signals, manipulation, event, measured }) {
  if (!signals && !manipulation) return html`<div class="muted">这条消息涉及的股票不在自选里，没有行情和申报可以拿来对照。</div>`;
  return html`<div class="stack">
    <${RiskMeter} label="操纵风险" score=${manipulation ? manipulation.risk : signals.score} level=${manipulation ? manipulation.level : signals.level} />
    <div class="small muted">${!manipulation ? t("只有规则信号：这条消息没有触发研判，模型没有评过它；行情和申报按现在的情况对照。")
      : measured ? t`规则信号 ${manipulation.rule_score} · 模型判断 ${manipulation.model_risk}（两者取平均） · 研判于 ${dateTime(measured)}`
      : t`规则信号 ${manipulation.rule_score} · 模型判断 ${manipulation.model_risk}（两者取平均）`}</div>
    ${manipulation && html`<div style="line-height:1.65"><${Cited} text=${manipulation.verdict} /></div>`}
    <${Kv} rows=${[
      event && [t("是否为新信息"), event.new_information ? t("是") : t("否")],
      event && [t("股价是否已反映"), PRICED[event.priced_in]],
      signals && [t("报道媒体数"), signals.publishers || "—"],
      signals?.origin_groups != null && [t("按来源合并后的报道数"), signals.origin_groups],
      signals && [t("SEC 文件印证"), signals.filing_backed ? t("有", "yes") : t("无", "no")],
      signals?.run_up && [t("消息前 3 日股价"), html`<${Delta} value=${signals.run_up.return_pct} digits=${1} />`],
    ]} />
    <${Bullets} items=${[...(signals?.red_flags || []).map((flag) => flag.label), ...(manipulation?.red_flags || [])]} icon="alert" tone="serious" />
    <${Bullets} items=${(signals?.green_flags || []).map((flag) => flag.label)} icon="check" tone="good" />
    ${manipulation && html`<div class="advice"><div class="label small"><${Icon} name="search" size=${13} />如何验证</div>
      <${Cited} text=${manipulation.confirm_by} /></div>`}
  </div>`;
}

/** What an analysis looked up on the web and leaned on, and the searches it actually ran. */
const unfinished = log => ["failed","interrupted"].includes(log?.state);
export function Findings({ findings = [], log, coverage }) {
  if (!log?.available) return html`<div class="muted">这次研判没有联网检索：当前模型通道不支持，或已在设置里关闭。结论只依据采集到的新闻、公告和行情。</div>`;
  return html`<div class="stack">
    ${!coverage && unfinished(log) && html`<b class="note">检索未完成，线索待核实</b>`}
    ${!coverage && log.document_count != null && findings.length > 0 && html`<div class="small muted">
      ${t`这版列出 ${findings.length} 条线索，可识别 ${log.document_count} 份来源文档。链接数量不能证明已核对原文。`}
    </div>`}
    ${coverage && html`<div class="advice stack tight">
      <b>${coverage.reused ? t("沿用此前查证") : coverage.incomplete ? t("检索未完成，线索待核实")
        : coverage.fresh ? t("已核对原文片段") : t("没有新增的原文核对记录")}</b>
      <div class="small">${t`允许联网 · 记录到 ${coverage.searches} 次检索 · 列出 ${coverage.findings} 条线索 · 原文匹配 ${coverage.verified} 条 · 合并后 ${coverage.documents} 份文档`}</div>
      <div class="small muted">同一份披露的多个链接只算一份文档。核对到原句不代表各来源独立。</div>
    </div>`}
    ${log.reused_from && html`<div class="muted">${t`这次沿用了 ${log.reused_hours} 小时前的联网查证，没有重新上网。`}</div>`}
    ${!log.reused_from && findings.length === 0 && html`<div class="muted">模型没有报告联网查到的新事实。</div>`}
    <ul class="bullets">${findings.map((item) => html`<li key=${item.claim}>
      <span class="sev-icon"><${Icon} name="search" size=${13} /></span>
      <span>${item.claim} ${item.url ? html`<a class="small" href=${item.url} target="_blank" rel="noopener noreferrer">${sourceName(item.source) || t("来源")}</a>`
        : html`<span class="small muted">${sourceName(item.source)}</span>`}
        <${Excerpt} source=${item} /></span></li>`)}</ul>
    ${log.searches.length > 0 && html`<details class="ticket-basis"><summary>${log.model ? t`${log.model} 查了什么` : t("它搜了什么")}</summary>
      <ul>${log.searches.map((query) => html`<li key=${query}>${query}</li>`)}</ul></details>`}
  </div>`;
}

/** The two as cards, for the drawer of the analysis they belong to and for a mark that leans on them. */
export function Credibility({ advisory }) {
  if (!advisory) return html`<${Card} title="消息可信度" icon="shield"><div class="muted">首份研判生成后显示。</div><//>`;
  const { manipulation, event } = advisory.analysis;
  return html`<${Card} title="消息可信度" icon="shield" sub="触发这次研判的消息有没有可能是为了影响股价而放出来的">
    <${Trust} signals=${advisory.context.signals} manipulation=${manipulation} event=${event} /><//>`;
}

export function Research({ advisory }) {
  if (!advisory) return html`<${Card} title="联网查证" icon="search"><div class="muted">首份研判生成后显示。</div><//>`;
  const log = advisory.context.research;
  const reuse = log?.reused_from || advisory.context.study?.web?.reused;
  return html`<${Card} title="联网查证" icon="search" sub=${reuse
    ? t("这次研判采用的已有查证结果") : t("核对检索记录、引用和原文证据")}
    actions=${log?.searches.length > 0 && html`<${Chip} icon="search">检索 ${log.searches.length} 次<//>`}>
    <${Findings} findings=${advisory.analysis.research || []} log=${log} coverage=${advisory.context.study?.web} /><//>`;
}
