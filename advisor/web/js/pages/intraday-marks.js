import { html, language, t } from "../i18n.js";
import { markStudy } from "../intraday-marks.js";
import { useMemo } from "../lib.js";
import { Grid } from "./local.js";

const words = (v) => language === "en" ? v.en : v.zh;
const amount = (n) => n == null ? "—" : n.toLocaleString(language, { style: "currency", currency: "USD" });

export function saveCsv(lines, name) {
  const a = document.createElement("a");
  a.download = name;
  a.href = URL.createObjectURL(new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv" }));
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function daily(cases) {
  const lines = ["basis,date_et,complete,net_usd,trades"];
  for (const c of cases) for (const d of c.daily) lines.push([c.basis, d.date, +d.complete, d.net, d.fills].join(","));
  saveCsv(lines, "intraday-research.csv");
}

function tickets(rows) {
  const lines = ["basis,date_et,symbol,status,quantity,entry_sec,entry_wait_us,buy_microusd,exit_sec,exit_wait_us,sell_microusd,fees_usd,slip_usd,net_usd"];
  for (const d of rows) for (const v of d.tickets) {
    lines.push(["mark", d.date, v.symbol, v.state, v.qty, v.at, v.entry?.[0], v.entry?.[2],
      v.end, v.exit?.[0], v.exit?.[1], v.fees, v.slip, v.net].join(","));
  }
  saveCsv(lines, "intraday-marks.csv");
}

export function MarkStudy({ data, profile, snapshot }) {
  const result = useMemo(() => {
    try { return markStudy(data, snapshot); } catch (error) { return { error }; }
  }, [data, snapshot]);
  const { cases, error, bound } = result;
  if (error) return html`<div class="note" role="alert">${error.message === "mark_capital" ?
    t("按全天预留核算，模拟本金不足，未合并标价研究。") : error.message === "mark_symbol" ?
    t("两组策略同一天涉及同一标的，无法确定先后，未合并标价研究。") :
    t("标价研究的交易日或版本不符，未计算研究结果。")}</div>`;
  return html`<div class="stack tight day-mark-study">
    <div class="parallel-bar"><b>${words(profile.name)} · ${t("同期标价研究")}</b>
      <button class="btn small day-mark-export" onClick=${() => daily(cases)}>导出研究对照</button></div>
    <div class="small">首份有效报价同时用于定量和标价，不含传输延迟。含此策略的合计仅供研究，不代表可成交收益。</div>
    <${Grid} headers=${[t("研究口径"), t("净损益"), t("年化夏普"), t("最大回撤"), t("笔数"), t("缺失天数")]}
      rows=${cases.map((r) => [r.basis === "mark" ? t("同期标价") : t("快照与标价合计"), amount(r.net),
        r.days >= 100 && r.sr != null ? r.sr.toFixed(3) : "—", amount(r.draw), r.fills, r.missing])} />
    ${cases.some((c) => c.missing) && html`<div role="alert" class="note">报价缺失、深度不足或日期不完整，受影响的区间统计留空。</div>`}
    <details class="small muted">
      <summary>核对标价依据和逐笔记录</summary>
      <div class="stack tight">
        <p>${profile.start} – ${profile.through} · ${profile.history.slice(0, 12)} · ${words(profile.limitations)}</p>
        <div>${t`单笔上限 ${amount(profile.groups[0].limit)}、${data.shares} 股。每边滑点 1 bp，另计费用。`}</div>
        <div>${t`全天候选预算之和最高 ${amount(bound)}，模拟本金 ${amount(data.capital)}。`}</div>
        ${snapshot && html`<div>已确认两组在同一交易日没有同股冲突，逐日合并后重算区间统计。</div>`}
        <div><button class="btn small day-mark-tickets" onClick=${() => tickets(cases[0].daily)}>导出逐笔标价</button></div>
      </div>
    </details>
    ${snapshot && html`<b>快照自身的结果</b>`}
  </div>`;
}
