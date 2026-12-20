// Adapt only the slots whose source data cannot appear on a public dashboard.
import { html } from "./i18n.js";
import { useState } from "./lib.js";
import { dateTime, integer, pct } from "./format.js";
import { Card, Delta, Empty, Icon, Segmented, Sparkline } from "./ui.js";
import { actions, date, home, iso, reasons, share, status, tr } from "./market.js";

const portfolio = tr("Paper portfolio", "模拟盘");
const since = tr("Return since launch", "启用以来收益");
const volume = tr("Articles by day", "每日收录新闻");
const archived = tr("Saved research", "存档研判");
const offline = tr("Research temporarily unavailable", "暂时没有可展示的研判");
export const potential = tr("Growth", "成长潜力");

export function Status({data: {paper, state}}) {
  const at = paper?.state === "paused" ? paper.curve.at(-1)[0] : paper?.asof;
  return html`<span class=${"status-dot" + (state === "open" ? "" : " closed")}></span>
    <span id="status" data-state=${state}>${status[state]}</span>
    ${paper && html`<span title=${iso(at)}>Alpaca Paper · ${dateTime(iso(at))}</span>`}`;
}

export function Banner({data}) {
  const synced = data.synced && data.watchlist.length > 0;
  return html`<div class="banner demo"><${Icon} name="info" />
    <div class="grow"><b>${tr("Read-only demo", "只读演示")}</b> · ${synced
      ? tr("Saved research on selected stocks. Only the agent’s paper account is shown.", "自选股展示已完成的研判，持仓和成交仅来自 Agent 模拟盘。")
      : offline}</div>
    <a class="btn small" href=${home + "open-source/"}>${tr("Download & try", "下载并尝试")}</a>
  </div>`;
}

export function NoResearch() {
  return html`<${Empty} icon="clock" title=${offline}>${tr("This page refreshes automatically.", "页面将自动刷新。")}<//>`;
}

export function Stats({data: {watchlist, paper, synced}, Kpi}) {
  return html`<div class="grid kpis section-gap">
    <${Kpi} label=${tr("Watchlist", "自选股")} icon="layers" value=${watchlist.length} note=${archived} />
    <${Kpi} label=${tr("News · 30 days", "近 30 日新闻")} icon="news" value=${synced ? integer(watchlist.reduce((n,r) => n+r.total,0)) : "—"}
      note=${tr("Counted by stock", "按股票分别计数")} />
    <${Kpi} label=${tr("Research · 30 days", "近 30 日研判")} icon="spark"
      value=${synced ? watchlist.reduce((n,r) => n + r.history.length,0) : "—"}
      note=${tr("Latest per stock per day", "每只股票每天保留最新一份")} />
    <${Kpi} label=${tr("Paper positions", "模拟持仓")} icon="wallet" value=${paper?.holdings.length ?? "—"}
      note=${paper ? tr("Cash ", "现金 ") + share(paper.cash) : status.offline} />
  </div>`;
}

export function Headings() {
  return html`<th class="right">${tr("Range", "预期波动")}</th><th class="right">${tr("Articles", "收录量")}</th>
    <th>${tr("News · 30d", "近 30 日新闻")}</th><th>${tr("Outlook", "短期倾向")}</th>`;
}

export function Metrics({row}) {
  const days = row.advisory.analysis.short_term.window_days;
  return html`<td class="right num">
    <div class="price-main">±${row.advisory.range_pct}%</div>
    <div class="price-pnl nowrap">${days}${tr(" sessions", " 个交易日")}</div></td>
    <td class="right day-chg num" title=${tr("Articles · 30 days", "近 30 日新闻收录量")}>${integer(row.total)}${tr(" articles"," 条")}</td>`;
}

export const sort = key => key === "range" ? row => row.advisory.range_pct : row => row.advisory.conviction;
export function SortOptions() {
  return html`<option value="range">${tr("Widest range", "波动优先")}</option>
    <option value="confidence">${tr("Highest conviction", "把握优先")}</option>`;
}

export function Trend({rows, paper, Plot}) {
  const [symbol, choose] = useState("");
  const [span, period] = useState(30);
  const [point, setPoint] = useState(null);
  const series = [...rows];
  if (paper?.curve.length > 1) {
    const returns = { symbol: "Alpaca Paper", curve: paper.curve, sparkline: paper.curve.map(([,v]) => v/100) };
    if (returns.sparkline.some(n => n !== 0)) series.unshift(returns);
    else series.push(returns);
  }
  const row = series.find(r => r.symbol === symbol) || series[0];
  if (!row) return null;
  const values = row.sparkline.slice(-span);
  const last = values.length - 1;
  const at = point == null ? last : Math.min(last, point);
  const index = row.sparkline.length - values.length + at;
  const time = row.curve ? date(row.curve[index][0]) : date(row.firstDay + index*86400);
  const value = row.curve ? pct(values[at]) : integer(values[at]);
  const label = row.curve ? since : volume;
  return html`<section class="closes" aria-label=${label}>
    <div class="row between">
      ${series.length > 1 ? html`<div class="row ticker-select">
        <select aria-label=${tr("Select a series", "切换走势")} value=${row.symbol} onChange=${e => { choose(e.target.value); setPoint(null); }}>
          ${series.map(r => html`<option key=${r.symbol} value=${r.symbol}>${r.symbol}</option>`)}
        </select><${Icon} name="chevron" rotate=${90} size=${14} /></div>` : html`<b>${row.symbol}</b>`}
      <div class="row periods" role="group" aria-label=${tr("Period", "时间范围")}>
        ${[7,14,30].map(n => html`<button key=${n} aria-pressed=${span === n}
          disabled=${n !== 30 && row.sparkline.length < n} onClick=${() => { period(n); setPoint(null); }}>${n}${tr("D", " 日")}</button>`)}
      </div>
    </div>
    <div class="close-price num"><strong>${value}</strong><div><div>${time} UTC</div><span>${label}</span></div></div>
    <${Plot} values=${values} at=${at} setPoint=${setPoint} label=${label} text=${time + " · " + value} />
    <div class="row between close-foot">
      <span>${row.curve ? tr("Live paper account", "专用模拟盘") : tr(`${span}-day total · ${integer(values.reduce((s,n)=>s+n,0))}`, `近 ${span} 日共 ${integer(values.reduce((s,n)=>s+n,0))} 条`)}</span>
      <a href=${row.curve ? "#/activity" : rows.length > 1 ? "#/stock/" + row.symbol : "#/news?symbol=" + row.symbol}>
        ${row.curve ? tr("Activity", "日志") : rows.length > 1 ? tr("View stock", "查看个股") : tr("News", "新闻库")}
        <${Icon} name="chevron" size=${13} /></a>
    </div>
  </section>`;
}

export function Board({data: {watchlist, paper, state}, Plot}) {
  return html`<${Card} flush class="attention" title=${tr("Agent · Target weights", "Agent 目标仓位")} icon="target"
      sub=${paper ? tr("Zero means watch only", "0% 表示仅观察") : status[state]}
      actions=${html`<a class="btn small" href="#/activity">${tr("Decisions", "决策记录")}<${Icon} name="chevron" size=${13} /></a>`}>
    ${paper?.picks.length ? html`<div class="feed">
      ${paper.picks.map(([symbol, weight]) => html`<div class="feed-item" key=${symbol}>
        <div class="row between wrap">
          <span class="attention-decision"><b>${symbol}</b> · ${weight ? tr("Target", "目标仓位") : tr("Watching", "观察中")}</span>
          <b class="num">${share(weight)}</b>
        </div></div>`)}
    </div>` : html`<${Empty} icon="target" title=${paper ? tr("No current targets", "暂无目标股票") : status[state]} />`}
  <//>
  <${Trend} rows=${watchlist} paper=${paper} Plot=${Plot} />`;
}

export function Portfolio({data: {paper, state, watchlist}, full}) {
  const positions = paper?.holdings || [];
  const title = tr("Holdings", "持仓");
  const quantity = tr("Shares", "数量"), weight = tr("Weight", "占净值"), gain = tr("Unrealized P&L", "浮动盈亏");
  return html`<${Card} flush title=${title} icon="wallet" class="portfolio-card"
    sub=${"Alpaca Paper · " + (paper ? tr("Since ", "启用于 ") + date(paper.start) + " UTC" : status[state])}>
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
  <//>`;
}

export function Records({data: {paper, state}}) {
  const [tab, setTab] = useState("decisions");
  const decisions = tab === "decisions";
  const options = [["decisions", tr("Decisions", "决策")], ["fills", tr("Fills", "成交")]];
  return html`<${Card} flush title=${portfolio} icon="clock"
    actions=${html`<${Segmented} options=${options} value=${tab} onChange=${setTab} name=${portfolio} />`}>
    ${!paper?.[tab].length ? html`<${Empty} icon="clock" title=${!paper ? status[state] : decisions
      ? tr("No decisions yet", "启用以来暂无决策") : tr("No paper fills since launch", "启用以来暂无模拟成交")} />`
      : html`<div class="feed">${paper[tab].map(([time, a, b, n, reason]) => html`
        <div class="feed-item"><div class="row between wrap"><b>${actions[decisions ? a : b]} ${decisions ? b : a}</b>
          <span class="small muted">${dateTime(iso(time))}</span></div>
          <div class="meta">${decisions ? [reasons[reason], b && share(n)].filter(Boolean).join(" · ") : n + tr(" shares", " 股")}</div></div>`)}</div>`}
  <//>`;
}
