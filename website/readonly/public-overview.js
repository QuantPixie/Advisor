// Adapt only the slots whose source data cannot appear on a public dashboard.
import { html } from "./i18n.js";
import { useState } from "./lib.js";
import { dateTime, integer } from "./format.js";
import { Card, Delta, Empty, Icon, Segmented, Sparkline, useAsync } from "./ui.js";
import { localized } from "./documents.js";
import { actions, date, iso, names, reasons, share, status, tr, tutorial } from "./market.js";
import { atOnce, eventDay, eventState, inOrder, lineWhen, outcomeCalls, priceLines, stepDoes } from "./plangraph.js";

export const held = tr("Paper holdings", "模拟持仓");
export function PaperPosition({row}) {
  return row.paperHolding ? html`${tr("Paper", "模拟")} <${Delta} value=${row.paperGain} digits=${1} />`
    : tr("Paper · —", "模拟 · —");
}

/**
 * What the public record says of an account that holds nothing: its state first, then the last decision
 * and the target weights. A weight of zero can have several causes (`paper_demo/model.py`) and the record
 * does not tell which, so none is given.
 */
export function whyFlat(paper, state) {
  if (state === "paused") return tr("The operator has paused orders, so no position can be opened for now.", "模拟盘已暂停下单，现在不会建仓。");
  if (state === "pending") return tr("An order is still waiting for its receipt.", "有一笔订单还在等回报。");
  const [at, action, , , reason] = paper.decisions?.[0] || [];
  if (!at) return tr("The operator has not made a decision yet.", "启用以来还没有做过决策。");
  const picks = paper.picks || [];
  const when = dateTime(iso(at));
  const empty = picks.length > 0 && picks.every(([, weight]) => !weight);
  if (action === "hold") return empty
    ? tr(`Last decision ${when}: wait. Every published target weight is 0%.`, `最近一次决策（${when}）是观望，公开的目标仓位都是 0%。`)
    : tr(`Last decision ${when}: wait.`, `最近一次决策（${when}）是观望。`);
  const said = [actions[action], reasons[reason]].filter(Boolean).join(" · ");
  return tr(`Last decision ${when}: ${said}.`, `最近一次决策（${when}）是${said}。`);
}

const some = (rows) => rows || [];
/** What an outcome has the reader do, each a line; none where it asks for nothing. Older documents lack some lists. */
function doing(outcome) {
  const acts = some(outcome.acts), lines = some(outcome.lines), drops = some(outcome.drops);
  return [
    ...(acts.length ? [outcomeCalls({ acts, lines: [], drops: [] })] : []),
    ...lines.map((line) => tr(`${lineWhen(line)}: ${stepDoes(line)}`, `${lineWhen(line)}：${stepDoes(line)}`)),
    ...(drops.length ? [outcomeCalls({ acts: [], lines: [], drops })] : []),
  ];
}
const trades = (outcome) => some(outcome.acts).length + some(outcome.lines).length > 0;

/** The part of a plan worth showing first: the event with a trade in one of its outcomes, or else the next event. */
function highlight(symbol, plan) {
  if (!plan) return null;
  const events = inOrder(some(plan.graph?.events).map((event) => ({ ...event, outcomes: some(event.outcomes), after: some(event.after) })))
    .filter((event) => ["due", "awaited", "later"].includes(eventState(event)));
  const acting = events.find((event) => event.outcomes.some(trades));
  const table = { ...plan, targets: some(plan.targets), entries: some(plan.entries), sells: some(plan.sells) };
  const lines = [...atOnce(table), ...priceLines(table)].filter((line) => !["done", "skipped"].includes(line.status));
  const next = events.find((event) => eventState(event) !== "later");
  return { symbol, event: acting || next, acts: Boolean(acting), lines };
}

/** The plans with something to do under one of their outcomes, or, with none, what is waited for next. */
export function Plans({ data }) {
  const { data: plans } = useAsync(() => Promise.all(data.watchlist.map((row) => localized("stock-" + row.symbol)
    .then((view) => highlight(row.symbol, view.plan), () => null))), [data]);
  const found = (plans || []).filter(Boolean);
  const soonest = (left, right) => (left.event?.due || "9999").localeCompare(right.event?.due || "9999");
  const acting = found.filter((row) => row.acts || row.lines.length)
    .sort((left, right) => Number(right.acts) - Number(left.acts) || soonest(left, right));
  const shown = acting.length ? acting : found.filter((row) => row.event).sort(soonest);
  if (!shown.length) return null;
  return html`<div class="public-plans"><${Card} flush icon="target" title=${acting.length ? tr("Plans with a trade in them", "有动作的计划") : tr("What the plans wait for next", "最近要等的事件")}
    sub=${acting.length ? tr("Each result is tied to its action before the news arrives.", "消息还没出，每种结果该怎么做已经写好。") : tr("No plan calls for a trade right now.", "目前没有计划需要买卖。")}>
    <div class="public-plan-list">${shown.map(({ symbol, event, acts, lines }) => html`<a class="public-plan" key=${symbol} href=${`#/stock/${symbol}?see=plan`}>
      <span class="public-plan-head"><b>${symbol} <span class="muted">${names[symbol]}</span></b>
        <span class="public-plan-open">${tr("Open plan", "看计划")}<${Icon} name="chevron" size=${13} /></span></span>
      ${event && (acts || !lines.length) ? html`
        <span class="public-plan-event">${event.what}<span class="muted"> · ${eventDay(event)}</span></span>
        ${event.outcomes.map((outcome) => { const steps = doing(outcome); return html`<span class=${`public-outcome${trades(outcome) ? " act" : ""}`} key=${outcome.ref || outcome.key}>
          <span class="public-odds num">${outcome.probability == null ? "" : outcome.probability + "%"}</span>
          <span><span>${outcome.label}</span><b>${steps.length ? steps.map((step) => html`<span key=${step}>${step}</span>`) : tr("Nothing to do", "不用动")}</b></span></span>`; })}`
      : lines.map((line) => html`<span class="public-outcome act" key=${line.id}><span class="public-odds"></span>
          <span><span>${lineWhen(line)}</span><b>${stepDoes(line)}</b></span></span>`)}
    </a>`)}</div>
  <//></div>`;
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
        ${!positions.length ? html`<${Empty} icon="wallet" title=${tr("No stocks held in the paper account", "模拟账户里没有股票持仓")}>${whyFlat(paper, state)}<//>`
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
  return html`${data.publicNotice && html`<div class="banner info"><${Icon} name="info" />${data.publicNotice}</div>`}
    <a class="banner info public-tutorial" href=${tutorial}><${Icon} name="target" />
      <span class="grow"><b>${tr("Tutorial", "新手教程")}</b> ${tr(
        "Approve a plan and confirm an order yourself, with NVIDIA’s historical prices. Nothing to install.",
        "用英伟达的历史行情，亲手批准计划、确认订单，不用安装。"
      )}</span>
      <span class="public-plan-open">${tr("Start", "开始练习")}<${Icon} name="chevron" size=${13} /></span></a>`;
}
