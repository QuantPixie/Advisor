// Adapt only the slots whose source data cannot appear on a public dashboard.
import { html } from "./i18n.js";
import { useState } from "./lib.js";
import { dateTime, integer } from "./format.js";
import { Card, Delta, Empty, Icon, Segmented, Sparkline } from "./ui.js";
import { actions, date, iso, reasons, share, status, tr } from "./market.js";

export const held = tr("Paper holdings", "模拟持仓");
export function PaperPosition({row}) {
  return row.paperHolding ? html`${tr("Paper", "模拟")} <${Delta} value=${row.paperGain} digits=${1} />`
    : tr("Paper · —", "模拟 · —");
}
const portfolio = tr("Paper portfolio", "模拟盘");
const since = tr("Return since launch", "启用以来收益");
export function Portfolio({data: {paper, state, watchlist}, full}) {
  const positions = paper?.holdings || [];
  const title = tr("Paper holdings", "模拟盘持仓");
  const quantity = tr("Shares", "数量"), weight = tr("Weight", "占净值"), gain = tr("Unrealized P&L", "浮动盈亏");
  return html`<div id="status" data-state=${state}><${Card} flush title=${title} icon="wallet" class="portfolio-card"
    sub=${["Alpaca Paper",status[state],paper && tr("Since ", "启用于 ") + date(paper.start) + " UTC"].filter(Boolean).join(" · ")}>
    <div class=${"portfolio-body " + (full ? "full" : "compact")}>
      ${!paper ? html`<${Empty} icon="wallet" title=${status.offline} />` : html`
        <div class="minis">
          <div class="mini"><span>${since}</span><b class="num"><${Delta} value=${paper.gain/100} /></b></div>
          <div class="mini"><span>${tr("Cash", "现金")}</span><b class="num">${share(paper.cash)}</b></div>
          <div class="mini"><span>${tr("Stocks held", "持仓只数")}</span><b class="num">${positions.length}</b></div>
          <div class="mini"><span>${tr("Paper return", "模拟收益走势")}</span><${Sparkline} values=${paper.curve.map(([,n]) => n)} height=${24} /></div>
        </div>
        ${!positions.length ? html`<${Empty} icon="wallet" title=${tr("No stocks held in the paper account", "模拟账户里没有股票持仓")} />`
        : html`<div class="table-wrap"><table class="holdings-table">
          <thead><tr><th>${tr("Stock", "股票")}</th><th class="right">${quantity}</th><th class="right">${gain}</th><th class="right">${weight}</th></tr></thead>
          <tbody>${positions.map(([symbol,n,w,r]) => html`<tr key=${symbol}>
            <td>${watchlist.some(x=>x.symbol===symbol) ? html`<a class="symbol" href=${"#/stock/" + symbol}>${symbol}</a>` : html`<span class="symbol">${symbol}</span>`}</td>
            <td class="right num" data-caption=${quantity}>${integer(n)}</td>
            <td class="right num" data-caption=${gain}><${Delta} value=${r/100} /></td>
            <td class="right num" data-caption=${weight}>${share(w)}</td></tr>`)}</tbody></table></div>`}`}
    </div>
  <//></div>
  ${full && html`<${Records} data=${{paper, state}} />`}`;
}

export function Records({data: {paper, state}}) {
  const [tab, setTab] = useState("decisions");
  const decisions = tab === "decisions";
  const picks = tab === "picks";
  const options = [["picks",tr("Targets", "目标仓位")], ["decisions", tr("Decisions", "决策")], ["fills", tr("Fills", "成交")]];
  return html`<${Card} flush title=${portfolio} icon="clock"
    actions=${html`<${Segmented} options=${options} value=${tab} onChange=${setTab} name=${portfolio} />`}>
    ${!paper?.[tab].length ? html`<${Empty} icon="clock" title=${!paper ? status[state] : picks ? tr("No selections yet", "启用以来暂无选股") : decisions
      ? tr("No decisions yet", "启用以来暂无决策") : tr("No paper fills since launch", "启用以来暂无模拟成交")} />`
      : picks ? html`<div class="feed">${paper.picks.map(([symbol,weight]) => html`
        <div class="feed-item"><div class="row between"><b>${symbol}</b><span class="num">${share(weight)}</span></div></div>`)}</div>`
      : html`<div class="feed">${paper[tab].map(([time, a, b, n, reason]) => html`
        <div class="feed-item"><div class="row between wrap"><b>${actions[decisions ? a : b]} ${decisions ? b : a}</b>
          <span class="small muted">${dateTime(iso(time))}</span></div>
          <div class="meta">${decisions ? [reasons[reason], b && share(n)].filter(Boolean).join(" · ") : n + tr(" shares", " 股")}</div></div>`)}</div>`}
  <//>`;
}

export function Notice({data}) {
  return data.publicNotice ? html`<div class="banner info"><${Icon} name="info" />${data.publicNotice}</div>` : null;
}
