// Two things the account's figures add up to that no single plan shows. `Stress`: what the whole
// account loses if every stop is reached at once, part by part, beside the reader's budgets.
// `AfterEvent`: one stock the morning after its next event - the holding as it is, and the ways of
// being there that risk the same money, side by side. Both are read from the server as estimates
// and say what they assume. Nothing here drafts, changes or sends an order, and no button does.

import { api } from "./api.js";
import { dateTime, day, integer, plain, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useEffect, useState } from "./lib.js";
import { Card, Icon, useAsync } from "./ui.js";

// In a table of dollars the unit is said once: bare figures line up and fit a phone.
const signed = (value) => value == null ? "—" : `${value < 0 ? "−" : value > 0 ? "+" : ""}${integer(Math.abs(value))}`;
const share = (value) => value == null ? "—" : `${value < 0 ? "−" : ""}${plain(Math.abs(value), 1)}%`;

/** Why a plan's size costs more at its stop than the reader's budget for one stock, in a sentence. */
export function overBudget(risk) {
  const said = t`按现在的仓位，跌到止损位约亏 ${usd(-risk.at_stop)}（净值的 ${plain(-risk.pct_of_equity, 1)}%），超过单只股票的风险预算 ${plain(risk.budget_pct, 1)}%（${usd(risk.budget)}），多出 ${usd(risk.excess)}。`;
  const why = risk.excess > risk.rule_excess + 0.5 ? t("多出的部分来自你选的倍数或手数：这是你自己定的，计划和订单都不会因此被改动。")
    : risk.held_excess > 0 ? t("现有持仓本身已经超出预算：没有订单因此被改动，要不要减仓或加保护由你定。")
    : t("这份计划的仓位上限算在预算封顶之前，或者行情已经变了：下一次研判会按预算收紧，已经确认的订单不会被改动。");
  return `${said}${why}`;
}

/** The account under stress. `stamp` changes when the page's own figures were read again. */
export function Stress({ stamp }) {
  const [stress, setStress] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/portfolio/stress").then((answer) => live && setStress(answer.stress), () => {});
    return () => { live = false; };
  }, [stamp]);
  if (!stress || !stress.by_symbol.length) return null;
  const { total, budget, planned, with_planned: finished } = stress;
  const grouped = stress.by_group.filter((group) => group.group && group.symbols.length > 1);
  const summary = total.pct_of_equity == null ? t`所有止损同时触发约 ${signed(total.amount)} 美元`
    : t`所有止损同时触发约 ${signed(total.amount)} 美元，净值的 ${share(total.pct_of_equity)}`;
  return html`<${Card} flush title="组合压力" icon="shield" class="stress-card" fold="stress" summary=${summary}
    sub=${stress.simulated ? t("按演示用的模拟持仓估算") : t("所有持仓同一天出事会亏多少：是压力情景，不是预测，也不会改动任何订单")}>
    <div class="portfolio-body stack">
      ${budget.excess > 0 && html`<div class="note serious" role="status"><${Icon} name="alert" /><div>
        ${t`合计亏损超过你给整个账户定的风险预算 ${plain(budget.pct, 1)}%（${usd(budget.amount)}），多出 ${usd(budget.excess)}。已有的持仓和订单不会被改动；新写的计划在预算用完之后不再给买入仓位。`}</div></div>`}
      ${stress.over.length > 0 && html`<div class="note" role="status"><${Icon} name="alert" /><div>
        ${t`这些股票各自跌到止损位的亏损超过单只股票的风险预算 ${plain(budget.per_stock_pct, 1)}%：${stress.over.join(t("、"))}。`}</div></div>`}
      <div class="table-wrap"><table class="data">
        <thead><tr><th>假设</th><th class="right">金额（美元）</th><th class="right">占净值</th></tr></thead>
        <tbody>
          ${stress.components.map((part) => html`<tr key=${part.key}>
            <td><b>${part.name}</b><div class="small muted">${part.assumption}</div></td>
            <td class="right num">${signed(part.amount)}</td><td class="right num">${share(part.pct_of_equity)}</td></tr>`)}
          <tr><td><b>合计</b></td><td class="right num"><b>${signed(total.amount)}</b></td><td class="right num"><b>${share(total.pct_of_equity)}</b></td></tr>
          ${planned.amount !== 0 && html`<tr><td>计划买完之后<div class="small muted">只在计划里、还没下单也没预授权的买入全部成交再同跌：不是承诺，单列。</div></td>
            <td class="right num">${signed(finished.amount)}</td><td class="right num">${share(finished.pct_of_equity)}</td></tr>`}
        </tbody>
      </table></div>
      <div class="small muted">${budget.pct && budget.incomplete
        ? t("部分风险无法估算，计算新计划的可用预算时，其他持仓或订单缺少数据会按零余额处理。")
        : budget.amount == null
        ? t("没有设整个账户的风险预算：只给出金额。可以在设置的高级设置“仓位计算”里设，设了之后新计划的仓位上限会受它约束。")
        : budget.excess > 0 ? "" : t`整个账户的风险预算 ${plain(budget.pct, 1)}%（${usd(budget.amount)}），还剩净值的 ${plain(budget.room_pct, 1)}% 可以给新的计划。`}</div>
      <details class="plan-more"><summary>每只股票各占多少</summary>
        <div class="table-wrap"><table class="data wider-table">
          <thead><tr><th>股票</th><th class="right">止损位</th><th class="right">到止损</th><th class="right">跳空</th><th class="right">滑点</th>
            <th class="right">买单</th><th class="right">卖出的看跌</th><th class="right">合计</th><th class="right">占净值</th></tr></thead>
          <tbody>${stress.by_symbol.map((row) => html`<tr key=${row.symbol} class=${row.watched ? "link" : ""}
            onClick=${() => row.watched && (location.hash = `#/stock/${row.symbol}`)}>
            <td><span class="symbol">${row.symbol}</span>${row.over_budget ? html` <span class="small">超预算</span>` : ""}</td>
            <td class="right num">${row.level == null ? "—" : row.assumed_stop ? t`${money(row.level)}（假设）` : money(row.level)}</td>
            <td class="right num">${signed(row.stop_loss)}</td><td class="right num">${signed(row.gap)}</td>
            <td class="right num">${signed(row.slippage)}</td><td class="right num">${signed(row.pending_buys)}</td>
            <td class="right num">${signed(row.assignment)}</td><td class="right num"><b>${signed(row.total)}</b></td>
            <td class="right num">${share(row.total_pct)}</td></tr>`)}</tbody>
        </table></div>
        ${grouped.length > 0 && html`<div class="stack tight small" style="margin-top: 8px"><b>一起涨跌的股票</b>
          ${grouped.map((group) => html`<div key=${group.group}>${t`和 ${group.group} 同一板块的 ${group.symbols.join(t("、"))}：合计 ${signed(group.amount)} 美元（净值的 ${share(group.pct_of_equity)}）。同业往往一起跌，这几只的止损很可能同一天到。`}</div>`)}</div>`}
      </details>
      ${stress.missing.length > 0 && html`<div class="note"><${Icon} name="info" /><div class="stack tight">
        <b>没有算进去或按假设算的</b>${stress.missing.map((gap) => html`<div class="small" key=${`${gap.symbol}:${gap.what}`}>${gap.said}</div>`)}</div></div>`}
      <details class="plan-more"><summary>这些数字的假设</summary>
        <ul class="plan-outcome small">${stress.assumptions.map((line) => html`<li key=${line}>${line}</li>`)}</ul>
        ${stress.as_of && html`<div class="small muted">${t`账户读取于 ${dateTime(stress.as_of)}。`}</div>`}</details>
    </div>
  <//>`;
}

// The three ways every case is worked out, in the order the columns stand.
const COLUMNS = [["total", t("波动率回落")], ["total_iv_unchanged", t("波动率不变")], ["total_wide_spread", t("回落且价差扩大")]];
const ISSUES = {
  terms: () => t("合约条款读不出"),
  expires_first: () => t("在事件之前到期"),
  mark: () => t("读不到现在的价格"),
  volatility: () => t("没有报价也没有隐含波动率"),
};

function Cases({ rows, stopped = [] }) {
  return html`<div class="table-wrap"><table class="data wider-table">
    <thead><tr><th>情景</th><th class="right">股价</th>${COLUMNS.map(([key, label]) => html`<th class="right" key=${key}>${label}</th>`)}</tr></thead>
    <tbody>${rows.map((row) => html`<tr key=${row.key}>
      <td>${row.label}${row.probability != null ? t`（分析师估 ${row.probability}%）` : ""}${stopped.includes(row.key) ? html`<div class="small muted">止损被触发，按卖出计算</div>` : ""}</td>
      <td class="right num">${money(row.price)}</td>
      ${COLUMNS.map(([key]) => html`<td class="right num" key=${key}>${signed(row[key] ?? (row.options == null && row.total == null ? row.stock : null))}</td>`)}</tr>`)}</tbody>
  </table></div>`;
}

const missingSaid = (missing) => missing.map((leg) => t`${leg.contract || `${leg.expiry} ${leg.strike}`}：${(ISSUES[leg.issue] || ISSUES.terms)()}`).join(t("；"));

function Way({ way, cases }) {
  const short = way.short;
  const sized = way.key === "cash" || short ? "" : way.shares && way.contracts ? t`${integer(way.shares)} 股加 ${integer(way.contracts)} 张` : way.contracts ? t`${integer(way.contracts)} 张` : t`${integer(way.shares)} 股`;
  return html`<div class="stack tight way-row">
    <div class="small"><b>${way.name}</b>${sized && html`<span class="num">　${sized}</span>`}
      ${way.order === "research" && html`<span class="muted">　只作比较，看板不发这种单</span>`}</div>
    <div class="small muted">${way.sized_by}${short ? t`这笔预算不够一张：一张要 ${usd(way.one_takes)}。` : ""}${!short && way.key !== "cash"
      ? way.bounded === false ? t`占用资金约 ${usd(way.outlay)}；跌到比较价位亏 ${usd(way.max_loss)}，再往下还会更多。`
        : t`占用资金约 ${usd(way.outlay)}；最多亏 ${usd(way.max_loss)}，预算还剩 ${usd(way.unused)} 没用上。` : ""}</div>
    ${way.eligible === false && html`<div class="small">${way.why_not}</div>`}
    ${way.missing.length > 0 ? html`<div class="small">${t`估不出来：${missingSaid(way.missing)}。`}</div>`
      : !short && way.key !== "cash" && html`<${Cases} rows=${way.after} stopped=${way.stopped_in} />`}
    ${!short && way.expiry && html`<details class="plan-more"><summary>拿到到期日（${day(way.legs[0].expiry)}），不用模型</summary>
      <div class="table-wrap"><table class="data"><thead><tr><th>情景</th><th class="right">到期股价</th><th class="right">盈亏（美元）</th></tr></thead>
        <tbody>${way.expiry.map((row, index) => html`<tr key=${row.key}><td>${cases[index].label}</td><td class="right num">${money(row.price)}</td><td class="right num">${signed(row.total)}</td></tr>`)}</tbody>
      </table></div></details>`}
  </div>`;
}

/** One stock the morning after its next event. Read when the reader opens it, and again on demand. */
export function AfterEvent({ symbol }) {
  const [open, setOpen] = useState(false);
  const [unit, setUnit] = useState("pct");
  const [own, setOwn] = useState("");
  const [asked, setAsked] = useState("");
  const { data: view, error, loading, reload } = useAsync(
    () => open ? api.get(`/stocks/${symbol}/options/after-event${asked}`) : Promise.resolve(null),
    [open, symbol, asked],
  );
  const compare = () => {
    const query = own ? `?budget_${unit}=${encodeURIComponent(own)}` : "";
    if (query === asked) reload();
    else setAsked(query);
  };
  const body = () => {
    if (!view) return null;
    if (!view.available) return html`<div class="small muted">${view.why}</div>`;
    const { event, holding, comparison, premium, move } = view;
    return html`<div class="stack">
      <div class="small">${event.from === "plan" ? t`按计划里等的事件“${event.what}”（${day(event.day)}）估算，估值日是 ${day(event.horizon)}。`
        : t`计划里没有带日期的事件，按财报日历（${event.source}）列出的下一次财报 ${day(event.day)} 估算，估值日是 ${day(event.horizon)}。`}
        ${move.from === "event" ? t`期权市场给这次事件单独定的波动约 ±${plain(move.pct, 1)}%，事后隐含波动率从约 ${plain(premium.front_iv_pct, 1)}% 回到约 ${plain(premium.base_iv_pct, 1)}%。`
          : move.from === "expiry" ? t`期权市场到 ${day(move.expiry)} 到期前定价的波动约 ±${plain(move.pct, 1)}%，里面分不出这次事件单独占多少。`
          : t`读不到期权市场的定价，涨跌两种情景按 ±${plain(move.pct, 1)}% 假设。`}</div>
      ${holding && html`<div class="stack tight">
        <div class="small"><b>你现在的持仓</b><span class="muted">　${holding.legs.length + holding.missing.length
          ? t`${integer(holding.shares)} 股，连同账户里这只股票的期权；相对现在市值的变化（美元）。`
          : t`${integer(holding.shares)} 股；相对现在市值的变化（美元）。`}</span></div>
        ${holding.missing.length > 0 && html`<div class="note"><${Icon} name="info" /><div>${t`有期权估不出来，下面只是正股的数字：${missingSaid(holding.missing)}。`}</div></div>`}
        <${Cases} rows=${holding.cases} stopped=${holding.stopped_in} />
      </div>`}
      ${comparison ? html`<div class="stack">
        <div class="small"><b>同样的风险预算，换一种做法</b><span class="muted">　${t`风险预算 ${usd(comparison.budget)}（净值的 ${plain(view.budget.pct, 1)}%），正股按跌到 ${money(comparison.level)} 估算，跳空可能超出预算。`}</span></div>
        <div class="row wrap small" style="gap: 8px"><label for=${`after-budget-${symbol}`}>换一个预算</label>
          <select aria-label=${t("风险预算单位")} value=${unit} onChange=${(event) => { setUnit(event.currentTarget.value); setOwn(""); }}>
            <option value="pct">净值的 %</option><option value="usd">美元</option>
          </select>
          <span class="ticket-input"><input id=${`after-budget-${symbol}`} type="number" min="0.01" max=${unit === "pct" ? 100 : null} step="0.01" inputmode="decimal" style="width: 90px"
            value=${own} placeholder=${unit === "pct" ? plain(view.budget.pct, 1) : plain(view.budget.amount, 2)} onInput=${(event) => setOwn(event.currentTarget.value)} /></span>
          <button type="button" class="btn small" disabled=${loading} onClick=${compare}>重新比较</button></div>
        ${comparison.unlisted.map((line) => html`<div class="small muted" key=${line}>${line}</div>`)}
        ${comparison.ways.map((way) => html`<${Way} key=${way.key} way=${way} cases=${view.cases} />`)}
        <details class="plan-more"><summary>这张比较表和实际下单差在哪里</summary>
          <ul class="plan-outcome small">${comparison.differences.map((line) => html`<li key=${line}>${line}</li>`)}</ul></details>
      </div>` : html`<div class="small muted">${view.no_comparison}</div>`}
      <details class="plan-more"><summary>这些数字的假设</summary>
        <ul class="plan-outcome small">${view.assumptions.map((line) => html`<li key=${line}>${line}</li>`)}</ul>
        ${view.chain_at && html`<div class="small muted">${t`期权报价读取于 ${dateTime(view.chain_at)}。`}</div>`}</details>
    </div>`;
  };
  return html`<details class="plan-more after-event" onToggle=${(event) => { setOpen(event.target.open); if (!event.target.open && error) setAsked(""); }}>
    <summary>事件之后会剩下什么：按同样的风险预算比较几种做法</summary>
    ${open && loading && html`<div class="small muted" role="status">正在估算…</div>`}
    ${open && !loading && error && html`<div class="note" role="alert"><${Icon} name="alert" /><div>${error.message}</div></div>`}
    ${open && body()}
  </details>`;
}
