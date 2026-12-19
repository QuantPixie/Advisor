// What a holding risks against the reader's own limit, and the uses of options the plan allows: a
// put under the holding, a call sold at a target, a put sold at a tranche's price, a call bought in
// place of the shares. Each is shown beside the plain way of doing the same thing, with the order
// spelt out. Which way a step is carried out is the reader's to choose, in the window that compares
// the two (`WaysWindow` in plan.js): the card lists every use there is and leads there, and the
// order for the way chosen is sent from the plan itself, where the step is. What the account holds
// in the stock's options is closed from here. Where the reader has switched option orders on, the
// server checks an order against the account as it is, the reader confirms it, and only then does
// it go - at once, or, confirmed in advance, once when the regular session is next on. Nothing here
// sends an order the reader did not confirm.

import { api } from "./api.js";
import { Cited } from "./cite.js";
import { dateTime, day, integer, plain, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { Confirm, StandingConfirm, StandingRow, STATUS, copy } from "./ticket.js";
import { Chip, Icon, toast } from "./ui.js";

const GROUPS = [
  ["position", t("给已有持仓加保护"), t("止损单挡不住跳空：下面几种做法到期前都把卖出价保在行权价上。")],
  ["covered_call", t("代替止盈挂单：卖出备兑看涨"), t("先收一笔权利金；到期时高于行权价，就按行权价卖出。")],
  ["cash_secured_put", t("代替买入挂单：卖出现金担保看跌"), t("先收一笔权利金；到期时低于行权价，就按行权价买入。")],
  ["long_call", t("代替现在买入正股：买入看涨"), t("付一笔权利金：涨了照样赚，跌了最多亏掉这笔权利金；到期前行情没有来，权利金就没了。")],
];
// In a table of dollars the unit is said once, under it: bare figures line up and fit a phone.
const signed = (value) => value == null ? "—" : `${value < 0 ? "−" : "+"}${integer(Math.abs(value))}`;
// What the two columns of a comparison count, and what a figure at expiry cannot show.
const COUNTED = {
  position: () => t("整笔持仓到期时的盈亏（美元），相对现在的价格。"),
  covered_call: (play) => t`两种做法都按 ${integer(play.shares)} 股算，是到期时相对现在价格的盈亏（美元）。中途涨到 ${money(play.instead_of)} 又回落的话，原来的挂单已经卖出，这种做法却没有：这种情形表里没有算。`,
  cash_secured_put: (play) => t`两种做法都按 ${integer(play.shares)} 股算，是买到之后到期时的盈亏（美元），没买到就是 0。中途跌到 ${money(play.instead_of)} 又涨回去的话，原来的挂单已经买到，这种做法却只收到权利金：这种情形表里没有算。`,
  long_call: (play) => t`两种做法都按 ${integer(play.shares)} 股算，是到期时相对现在价格的盈亏（美元）。到期时股价要高于 ${money(play.breakeven)}，这一笔才不亏；付出的权利金里约 ${usd(play.for_time)} 是为时间和保底付的，股价不动也会花掉。`,
};
// What the market's own prices put on the thing each use turns on, at `odds` percent; a yardstick beside the analyst's view.
const ODDS = {
  position: (play, odds) => t`按期权市场的定价，到期时跌破 ${money(play.floor)}的可能约 ${odds}%。`,
  covered_call: (play, odds) => t`按期权市场的定价，到期时涨过 ${money(play.sells_at)}、股票按行权价被买走的可能约 ${odds}%。`,
  cash_secured_put: (play, odds) => t`按期权市场的定价，到期时跌破 ${money(play.buys_at)}、要按行权价买入的可能约 ${odds}%。`,
  long_call: (play, odds) => t`按期权市场的定价，到期时高于行权价 ${money(play.strike)}的可能约 ${odds}%。`,
};
export const groupOf = (play) => (play.step === "position" ? "position" : play.kind);
/** What the market's own prices put on the thing a use turns on, in a sentence; empty where the chain gave no delta. */
export const oddsOf = (play) => (play.legs[0].odds_pct == null ? "" : ODDS[groupOf(play)](play, play.legs[0].odds_pct));
/** What an order for a play is asked at: one leg at its own price; two at their net, what is paid (negative: received). */
export const askedAt = (play) => {
  const each = Math.round((play.cash / (play.contracts * 100)) * 100) / 100;
  return play.legs.length === 1 ? Math.abs(each) : -each;
};

/** One use of options in a line: what is traded, what it costs or pays, what it gets the reader. */
export function summary(play) {
  const paid = play.cash < 0 ? t`付出 ${usd(-play.cash)}` : t`先收 ${usd(play.cash)}`;
  if (play.kind === "protective_put") return t`${paid} · 保住 ${integer(play.shares)} 股在 ${money(play.floor)} 以上`;
  if (play.kind === "put_spread") return t`${paid} · 保护 ${money(play.floor)} 到 ${money(play.protects_down_to)} 这一段`;
  if (play.kind === "collar") return t`${paid} · 保在 ${money(play.floor)} 以上，涨过 ${money(play.cap)} 的部分让出`;
  if (play.kind === "covered_call") return t`${paid} · 到期高于 ${money(play.sells_at)} 就按它卖出 ${integer(play.shares)} 股`;
  if (play.kind === "long_call") return t`${paid} · 代替买入 ${integer(play.shares)} 股，最多亏掉这笔权利金`;
  return t`${paid} · 到期低于 ${money(play.buys_at)} 就按它买入 ${integer(play.shares)} 股`;
}

/**
 * The two figures of an option order and the button that has the server check it (`verb`: what the
 * button says before the account). What comes back is for `Confirm` to show: nothing is sent until the
 * reader confirms it there. `use` ({ step, kind }) is the step of the plan the order is for and the
 * use it is: the server takes it as that step's order, and writes it down with the step. Where
 * orders may be confirmed in advance, such an order has a second button, which has it checked as one
 * the system sends when the regular session is next on - the limit typed is then the worst price it
 * may go at. `onSubmitted`, where given, is told of an order sent now (not of one confirmed in advance).
 */
export function Send({ symbol, legs, most, price, trading, verb = t("核对并下单"), use = null, onDone, onSubmitted = null }) {
  // Until the reader types a figure of their own, each field follows what the card says now: the
  // quotes move while the page is open, and a limit left from a minute ago would be a stale one.
  const [own, setOwn] = useState({});
  const contracts = "contracts" in own ? own.contracts : most;
  const limit = "limit" in own ? own.limit : price;
  const [prepared, setPrepared] = useState(null);  // checked, to be sent now
  const [advance, setAdvance] = useState(null);  // checked, to be sent when the session is next on
  const [checking, setChecking] = useState(false);
  const paired = legs.length > 1;
  const typed = (field) => (event) => setOwn({ ...own, [field]: event.target.value === "" ? null : Number(event.target.value) });
  const ready = Number.isInteger(contracts) && contracts >= 1 && limit != null && (paired || limit > 0);
  const ticket = { legs, contracts, limit_price: limit };
  const check = (door, body, checked, refused) => async () => {
    setChecking(true);
    await api.post(`/stocks/${symbol}/options/${door}`, body).then(checked,
      (failure) => toast({ title: refused, body: failure.message, icon: "alert", tone: "serious", sticky: true }));
    setChecking(false);
  };
  const ahead = use && trading.standing;
  return html`<div class="working-edit">
    <label><span class="small muted">张数（最多 ${most}）</span>
      <input class="input" type="number" min="1" max=${most} step="1" inputmode="numeric" value=${contracts ?? ""} onInput=${typed("contracts")} /></label>
    <label><span class="small muted">${paired ? t("每股净付出（净收入填负数）") : t("限价（每股）")}</span>
      <input class="input" type="number" step="0.01" inputmode="decimal" value=${limit ?? ""} onInput=${typed("limit")} /></label>
    <button type="button" class="btn small primary" disabled=${!ready || checking}
      onClick=${check("orders/confirmation", { ...(use || {}), ...ticket }, setPrepared, t("这笔期权委托没有通过核对"))}>
      ${checking ? t("正在核对账户…") : `${verb} · ${trading.broker} ${trading.paper ? t("模拟盘") : t("实盘")}`}</button>
    ${ahead && html`<button type="button" class="btn small" disabled=${!ready || checking}
      onClick=${check("standing/confirmation", { ...use, ...ticket }, setAdvance, t("这条期权预授权没有通过核对"))}>
      <${Icon} name="clock" size=${13} />预授权：开盘后自动提交</button>`}
    ${ahead && html`<div class="small muted" style="flex: 1 1 100%">现在下单只在常规交易时段内能用。预授权的委托等常规交易时段开盘后由看板提交一次，价格取那时的报价，不会比这里填的限价差：想留些余地，可以把限价放宽一点。</div>`}
    ${prepared && html`<${Confirm} symbol=${symbol} prepared=${prepared} option onClose=${() => setPrepared(null)}
      onSubmitted=${async (placed) => { setPrepared(null); if (placed.status !== "awaiting_approval") await onSubmitted?.(); onDone(); }} />`}
    ${advance && html`<${StandingConfirm} symbol=${symbol} prepared=${advance} onClose=${() => setAdvance(null)}
      onDone=${() => { setAdvance(null); onDone(); }} />`}
  </div>`;
}

/**
 * Protection weighed by the outcomes of the event it is bought for: what each way comes to on
 * average, at worst, and what is gained for each dollar lost. The likelihoods and prices are the
 * analyst's own, so the market's odds for the same floor stand beside them.
 */
function Weighed({ play, covered }) {
  const { weighed } = play;
  const each = (value) => (value == null ? t("没有会亏的结果") : plain(value, 2));
  const apart = weighed.market_odds_pct == null ? 0 : weighed.analyst_odds_pct - weighed.market_odds_pct;
  // The table in a sentence: what the protection costs or adds on average, and what it takes off the worst case.
  const dearer = Math.round(weighed.expected.plain - weighed.expected.with);
  const spared = Math.round(weighed.worst.with - weighed.worst.plain);
  const reading = dearer > 0
    ? (spared > 0 ? t`平均下来这个做法是净支出，约 ${usd(dearer)}；换来的是最坏的一种少亏约 ${usd(spared)}。保险通常如此：买的是不出大事，不是多赚。`
      : t`平均下来这个做法是净支出，约 ${usd(dearer)}。保险通常如此：买的是不出大事，不是多赚。`)
    : spared > 0 ? t`按这些估计，这个做法平均下来还多出约 ${usd(-dearer)}，最坏的一种也少亏约 ${usd(spared)}。`
    : t`按这些估计，这个做法平均下来还多出约 ${usd(-dearer)}。`;
  return html`<div class="overlay-ticket">
    <div class="small"><b>按“${weighed.event}”各个结果的可能性来算</b></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th></th><th class="right">${covered ? t("保持现在这样") : t("不加保护")}</th><th class="right">用这个做法</th></tr></thead>
      <tbody>
        <tr><td>平均盈亏</td><td class="right num">${signed(weighed.expected.plain)}</td><td class="right num">${signed(weighed.expected.with)}</td></tr>
        <tr><td>最坏的一种</td><td class="right num">${signed(weighed.worst.plain)}</td><td class="right num">${signed(weighed.worst.with)}</td></tr>
        <tr><td>平均每亏 1 美元能赚</td><td class="right num">${each(weighed.gain_per_loss.plain)}</td><td class="right num">${each(weighed.gain_per_loss.with)}</td></tr>
      </tbody></table></div>
    <div class="small">${reading}</div>
    <div class="small muted">可能性和价位是分析师自己的估计，不是事实；这张期权在这件事之后不久到期，所以才用得上它们。 ${weighed.market_odds_pct != null
      ? t`到期时跌破 ${money(play.floor)} 的可能：按分析师给的结果是 ${weighed.analyst_odds_pct}%，期权市场的定价隐含约 ${weighed.market_odds_pct}%。`
      : t`到期时跌破 ${money(play.floor)} 的可能：按分析师给的结果是 ${weighed.analyst_odds_pct}%。`}${apart >= 10
        ? t("分析师比市场悲观，保护在这张表里显得划算正是因为这一点：先想想它凭什么比市场更有把握。")
        : apart <= -10 ? t("分析师比市场乐观：按它的看法，这份保护偏贵。") : ""}</div>
  </div>`;
}

/**
 * A use of options beside the plain way of doing the same thing, row by row at expiry: the table, what
 * its figures count and what they cannot show, and - for protection bought to get past an event -
 * the same weighed by that event's outcomes. `covered`: some of the holding is protected already.
 */
export function Compared({ play, covered }) {
  const odds = oddsOf(play);
  return html`<div class="table-wrap"><table class=${`data ${play.weighed ? "by-event" : ""}`}>
      <thead><tr><th>${play.weighed ? t("这件事的结果") : t("到期时股价在")}</th>
        <th class="right">${play.step === "position" ? (covered ? t("保持现在这样") : t("不加保护")) : play.kind === "long_call" ? t("现在买入正股") : t("照原来的挂单")}</th>
        <th class="right">用这个做法</th><th class="right">差多少</th></tr></thead>
      <tbody>${play.outcomes.map((row) => html`<tr key=${row.label}>
        <td>${row.probability != null
          ? html`<span>${row.label}</span> <span class="num muted"><span class="nowrap">${row.probability}% ·</span> <span class="nowrap">${money(row.price_low)}–${money(row.price_high)}</span></span>`
          : html`<span class="nowrap">${row.label}</span> <span class="nowrap num muted">${money(row.price)}</span>`}</td>
        <td class="right num">${signed(row.plain)}</td><td class="right num">${signed(row.with)}</td>
        <td class="right num">${signed(row.difference ?? (row.with == null || row.plain == null ? null : row.with - row.plain))}</td></tr>`)}
      </tbody></table></div>
    <div class="small muted">${play.weighed
      ? t`${COUNTED[groupOf(play)](play)}每个结果后面是分析师估的、它出现后的股价区间；盈亏按区间里各个价位平均来算，因为期权的收益在行权价上下不是一条直线，不能只取中点。`
      : t`${COUNTED[groupOf(play)](play)}情景的价位是研判对未来一到三个月的看法；这里只算到期那天股价若在这些价位，两种做法各是多少，不代表到期时会走到那里。${odds}`}</div>
    ${play.valuation_issue && html`<div class="small muted">${valuationIssue(play.valuation_issue)} ${t("差额只算这个新方案本身的到期收益及权利金。")}</div>`}
    ${play.weighed && html`<${Weighed} play=${play} covered=${covered} />`}`;
}

/**
 * One use of options, opened: the order it is, beside the plain way of doing the same thing. Which
 * way its step is carried out is chosen in the window that compares the two (`onDecide`), and the
 * order for the way chosen is sent from the plan: here the use is laid out, and can be copied.
 */
function Play({ play, covered, onDecide }) {
  const copied = () => copy(play.ticket).then(
    () => toast({ title: t("委托单已复制"), body: t("到券商粘贴核对后再下单。"), icon: "check", tone: "good" }));
  return html`<details class=${`overlay ${play.eligible ? "" : "barred"}`}>
    <summary>
      <span class="overlay-name"><b>${play.name}</b>
        ${play.advised && html`<${Chip} icon="spark">分析师建议<//>`}
        ${play.taken && html`<${Chip} icon="check">你选的做法<//>`}
        ${!play.eligible && html`<${Chip} outline icon="alert">这个账户现在做不了<//>`}</span>
      <span class="small muted">${play.expiry} 到期（${play.days} 天后）· ${summary(play)}</span>
    </summary>
    <div class="overlay-body">
      ${!play.eligible && html`<div class="note"><${Icon} name="alert" /><div>${play.why_not}</div></div>`}
      <div class="overlay-ticket">
        <div class="small muted">这张委托单（限价按现在的报价：买入取卖价，卖出取买价）</div>
        <div class="row between wrap" style="gap: 6px 12px"><span>${play.ticket}</span>
          <button type="button" class="btn small" onClick=${copied}><${Icon} name="doc" size=${13} />复制</button></div>
        ${play.taken
          ? html`<div class="small muted">这一步现在用的就是这种做法：到上面计划图的“现在”里核对下单，或者预授权。</div>`
          : play.eligible && onDecide && html`<div class="row wrap"><button type="button" class="btn small" onClick=${() => onDecide(groupOf(play))}>
            <${Icon} name="layers" size=${13} />和正股做法比一比，再决定</button></div>`}
      </div>
      ${play.step === "position" && html`<div class="small muted">${coverageText(play)}</div>`}
      ${play.needs.buying_power > 0 && html`<div class="small muted">需要约 ${usd(play.needs.buying_power)} 的期权购买力，期权权限 ${play.needs.level} 级以上。</div>`}
      <${Compared} play=${play} covered=${covered} />
      ${play.cautions.map((line) => html`<div class="note" key=${line}><${Icon} name="info" /><div>${line}</div></div>`)}
    </div>
  </details>`;
}

/** One option the account holds, and, where option orders are on, the way out of it. */
function Held({ row, symbol, trading, onChanged }) {
  const [closing, setClosing] = useState(false);
  const long = row.contracts > 0, put = row.kind === "put", count = Math.abs(row.contracts);
  const most = Math.abs(row.available ?? row.contracts);
  // Held or sold, a put or a call: each said whole.
  const what = long
    ? (put ? t`持有 ${count} 张 ${row.expiry} 到期、行权价 ${row.strike} 的看跌期权` : t`持有 ${count} 张 ${row.expiry} 到期、行权价 ${row.strike} 的看涨期权`)
    : put ? t`卖出 ${count} 张 ${row.expiry} 到期、行权价 ${row.strike} 的看跌期权` : t`卖出 ${count} 张 ${row.expiry} 到期、行权价 ${row.strike} 的看涨期权`;
  return html`<div class="working">
    <div class="grow">${what}
      ${row.price != null && html`<span class="small muted">　现价 ${money(row.price)}${row.unrealised_pl != null ? t` · 浮动盈亏 ${row.unrealised_pl < 0 ? "−" : "+"}${usd(Math.abs(row.unrealised_pl))}` : ""}</span>`}</div>
    ${trading?.options && most > 0 && html`<button type="button" class="btn small" onClick=${() => setClosing(!closing)}>${long ? t("卖出平仓") : t("买回平仓")}</button>`}
    ${closing && html`<${Send} symbol=${symbol} trading=${trading} most=${most} verb="核对并平仓" price=${(long ? row.bid : row.ask) ?? row.price}
      legs=${[{ contract: row.contract, side: long ? "sell" : "buy", intent: "close" }]}
      onDone=${() => { setClosing(false); onChanged(); }} />`}
  </div>`;
}

/** An order in the stock's options that is still working at the broker. */
function Resting({ order, canCancel, onChanged }) {
  const cancel = async () => {
    if (!confirm(`${t("撤销这笔期权委托？")}\n${order.summary}`)) return;
    await api.del(`/orders/${order.id}`).then(() => toast({ title: t("已请求撤单"), icon: "check", tone: "good" }),
      (failure) => toast({ title: failure.message, icon: "alert", tone: "serious", sticky: true }));
    onChanged();
  };
  return html`<div class="working">
    <div class="grow"><div>${order.summary}</div>
      <div class="small muted">${STATUS[order.status] || order.status}${order.filled ? t` · 已成交 ${integer(order.filled)} 张` : ""}</div></div>
    ${canCancel && html`<button type="button" class="btn small" onClick=${cancel}>撤单</button>`}
  </div>`;
}

export function coverageText(play) {
  return t`在当前止损位，已有期权替 ${integer(play.already_covered ?? 0)} 股承担止损；这个方案另涉及 ${integer(play.shares)} 股，剩余 ${plain(play.left_out, 2)} 股。各期权的保护范围和到期日分别计算。`;
}

function valuationIssue(issue) {
  if (issue === "settlement") return t("看跌期权交割待核实；确认剩余持股前，不估算组合盈亏或建议新增期权。");
  if (issue === "mark") return t("缺少已有期权的当前市值，无法估算整笔持仓的盈亏。");
  if (issue === "terms") return t("已有期权的合约条款不适用标准合约算法，无法估算整笔持仓的盈亏。");
  return t("已有期权没有可用于本情景的共同到期日，单凭一个股价无法估算整笔持仓的盈亏。");
}

function lossAtStop(risk) {
  if (risk.stop == null) return t("这份计划没有止损位。");
  if (risk.valuation_issue) return valuationIssue(risk.valuation_issue);
  if (risk.loss_at_stop == null) return t("暂时无法估算这笔持仓的盈亏。");
  const stop = money(risk.stop), pnl = signed(risk.loss_at_stop);
  const scenario = risk.valuation_expiry
    ? t`假设 ${day(risk.valuation_expiry)} 到期时股价为 ${stop}，整笔持仓相对当前市值的盈亏约为 ${pnl} 美元。提前触价时的期权市值可能不同。`
    : t`假设股价为 ${stop}，正股相对当前市值的盈亏约为 ${pnl} 美元。`;
  if (risk.loss_at_stop_pct == null) return scenario;
  const share = plain(risk.loss_at_stop_pct, 1), budget = plain(risk.budget_pct, 1);
  return html`${scenario} ${risk.over_budget ? t`情景盈亏占净值 ${share}%，亏损超过风险预算 ${budget}%。`
    : t`情景盈亏占净值 ${share}%，在风险预算 ${budget}% 以内。`}`;
}

// This is the comparison made for the advisory, not the plan's editable choice of way.
function Replacement({ comparison, review }) {
  const { coverage = {}, candidates = [], spot, qualified } = comparison;
  const preferred = review?.preferred;
  const options = [
    ["shares", t("正股（100 股）")],
    ...candidates.map(c => [c.contract, t`看涨 · ${c.expiry} · ${money(c.strike)}`]),
    ["wait", t("等待")],
  ];
  const matches = id => options.some(([key]) => key === id);
  const [inspecting, setInspecting] = useState(null);
  const selected = matches(inspecting) ? inspecting : matches(preferred) ? preferred : "shares";
  const candidate = candidates.find(c => c.contract === selected);
  const named = options.find(([key]) => key === preferred)?.[1];
  const issues = coverage.issues || [];
  const full = coverage.complete === true;
  const reasons = {
    no_price: t("缺少正股价格"), timeout: t("读取超时"), no_full_chain_source: t("行情源不提供完整期权链"),
    snapshot_page_limit: t("报价分页未读完"),
    terms_page_limit: t("合约条款分页未读完"),
    terms_failed: t("合约条款读取失败"),
    lot_or_stance: t("已有可用股数或本次计划不足以替代一整手"),
    other_options_or_orders: t("现有期权、委托或结算情况需要先核对"),
    account: t("账户读数、权限、资金或单笔上限未通过核对"),
    quotes: t("行情不完整、不是实盘报价或已不够新"),
    exposure: t("替代后的方向敞口超限或无法核实"),
    risk_budget: t("权利金可能损失超过预算或无法核实"),
    unknown_contract: t("研判指定的合约无法核实"),
    expiry_page_limit: t("到期日分页未读完"),
    expiry_page_failed: t("部分到期日读取失败"),
    snapshot_budget: t("部分合约未查询报价"),
    snapshot_failed: t("部分报价读取失败"),
    snapshot_refused: t("行情源拒绝提供部分报价"),
    terms_unavailable: t("无法核实合约条款"),
    indicative_quotes: t("包含延迟的参考报价"),
    unreadable_contracts: t("部分合约无法识别"),
    unquoted: t("部分合约没有买卖报价"),
    greeks_partial: t("部分报价缺少 Delta"),
    greeks_unavailable: t("所有已报价合约均缺少 Delta"),
    open_interest_partial: t("部分报价缺少未平仓量"),
    open_interest_unavailable: t("所有已报价合约均缺少未平仓量"),
    simulated: t("模拟行情，仅供演示"),
    source_changed: t("读取期间行情源已切换"),
  };
  const issueText = issue => reasons[issue] || (String(issue).startsWith("source_error:") ? t("行情源读取失败") : String(issue));
  const label = t("查看比较方案");
  return html`<section class="overlay overlay-body replacement-review" aria-label=${t("股票替代策略比较")}>
    <div class="stack tight"><div class="overlay-name"><b>股票替代策略比较</b><${Chip} outline>只读研判<//></div>
      <div>${named ? t`研判首选：${named}` : preferred === "compare" ? t("研判建议并列比较，未指定首选。")
        : review?.conditional_only ? t("候选仅供有条件地比较，研判未确认首选。") : t("这次研判没有确定首选。")}</div>
      ${review?.limitations?.length > 0 && html`<div class="small muted">${t`仅作比较的原因：${review.limitations.map(issueText).join(" / ")}`}</div>`}
      ${review?.basis === "existing_shares" ? html`<div class="small">比较基准：替代已持有的 100 股。保留原股再买看涨是加仓。</div>`
        : review?.basis === "new_tranche" ? html`<div class="small">比较基准：用一张看涨代替计划新买的 100 股。</div>` : ""}
      ${review?.whole_tranche === false && review?.basis !== "existing_shares" && html`<div class="small muted">当前计划没有可由一张合约完整替代的到价买入批次。</div>`}
    </div>
    <label class="field"><span class="label">${label}</span><select class="select" aria-label=${label} value=${selected}
      onChange=${e => setInspecting(e.currentTarget.value)}>${options.map(([key, text]) => html`<option key=${key} value=${key}>${text}</option>`)}</select></label>
    <div class="small muted">切换只改变此处展示，不改变计划或订单。</div>
    ${candidate ? html`<div class="stack tight">
      <b>${candidate.contract}</b>
      <div class="small">${t`到期 ${candidate.expiry} · 行权价 ${money(candidate.strike)} · 买价 / 卖价 ${money(candidate.bid)} / ${money(candidate.ask)}`}</div>
      <div class="minis">
        <div class="mini"><span>权利金／最大亏损</span><b>${usd(candidate.premium_max_loss)}</b></div>
        <div class="mini"><span>到期保本股价</span><b>${money(candidate.expiry_breakeven)}</b></div>
        <div class="mini"><span>比 100 股少占资金</span><b>${usd(candidate.cash_retained_vs_100)}</b></div>
      </div>
      <div class="small">${t`Delta ${plain(candidate.delta, 2)}，现时约相当于 ${plain(candidate.delta_shares)} 股；实际杠杆约 ${plain(candidate.local_leverage)} 倍。时间价值共 ${usd(candidate.time_value)}，行权另需 ${usd(candidate.exercise_cash)}。`}</div>
      <div class="small">${t`单张最多损失净值的 ${plain(candidate.premium_pct_equity, 2, "%")}。若保留全部原股再买入，原股与这张看涨的合计 Delta 敞口为净值的 ${plain(candidate.shares_plus_call_pct_equity, 2, "%")}（不含其他期权）。`}</div>
      ${candidate.after_replacing_100_pct_equity != null && html`<div class="small">${t`若先卖出已有的 100 股再买这张看涨，剩余正股与看涨的合计 Delta 敞口为净值的 ${plain(candidate.after_replacing_100_pct_equity, 2, "%")}。这些敞口衡量价格敏感度，不代表最大亏损。`}</div>`}
      <div class="small muted">看涨不领取股息，会到期；到期前平仓的价格还会受波动率、剩余期限和买卖价差影响。</div>
      <b class="small">到期比较 · 每张与 100 股，美元</b>
      <div class="table-wrap"><table class="data"><thead><tr><th>到期股价</th><th class="right">正股盈亏</th><th class="right">看涨盈亏</th></tr></thead>
        <tbody>${(candidate.expiry_cases || []).map(row => html`<tr key=${row.stock_price}><td>${money(row.stock_price)}</td><td class="right num">${signed(row.shares_pl)}</td><td class="right num">${signed(row.call_pl)}</td></tr>`)}</tbody></table></div>
      <div class="small muted">从研判时的股价和期权卖价算起，不含股息、费用和税。到期盈亏不能代替提前触及止损位时的盈亏。</div>
      <div class="small muted">${t`合约报价：${candidate.feed || "—"} · ${dateTime(candidate.quote_at)}`}</div>
    </div>` : selected === "wait" ? html`<div class="overlay-ticket small">暂缓这笔新交易，保留现金，也可能错过上涨。已有持仓仍随市场变化。</div>`
      : html`<div class="overlay-ticket small"><b>${t`100 股按研判时股价计值：${usd(spot == null ? null : 100 * spot)}`}</b>
        <div>正股没有到期日，享有适用的股息；占用全部股款。如果股价归零，最多损失这 100 股当前的全部价值。</div></div>`}
    ${!candidates.length && html`<div class="small">${full ? t("已读合约中没有符合筛选条件的候选。") : t("本次读取不足，无法判断是否有合适的挂牌合约。")}</div>`}
    <div class="small muted"><div>${full ? t("行情源报告已读完整期权链。") : t("期权链覆盖不完整。")}</div>
      <div>${t`来源 ${coverage.source || "—"} · 行情 ${coverage.feed || "—"} · 读取于 ${dateTime(coverage.read_at)}。`}</div>
      <div>${t`读取 ${integer(coverage.contracts_read)} 张、${integer(coverage.expiry_count)} 个到期日（${coverage.first_expiry || "—"} 至 ${coverage.last_expiry || "—"}），符合条件 ${integer(qualified)} 张。`}</div>
      ${coverage.fields_present && html`<div>${t`有有效双边报价 ${integer(coverage.two_sided_quotes)} 张，有 Delta ${integer(coverage.fields_present.delta)} 张，有未平仓量 ${integer(coverage.fields_present.open_interest)} 张。`}</div>`}
      ${issues.length > 0 && t`读取限制：${issues.map(issueText).join(" / ")}`}</div>
  </section>`;
}

/**
 * The section of the plan card. `overlays` is what the planner worked out and `working` the stock's
 * option orders still at the broker; `trading.options` says whether an order may be sent from the
 * dashboard. `onDecide(group)` opens the window in which a use is compared with the plain way and
 * chosen for its step.
 */
export function Overlays({ overlays, symbol, trading, working = [], onChanged, folded = false, onDecide = null }) {
  if (!overlays) return null;
  const { risk, held, plays, advice, spans, chosen, standing = [], short = [] } = overlays;
  // Why protection expires when it does: the analyst chose that expiry, or it is the first past the next event.
  const lasting = chosen ? t("到期日是分析师选的那一档。") : spans ? t`到期日选在“${spans.what}”（${day(spans.day)}）之后。` : "";
  if (!overlays.replacement && !risk && !held.length && !plays.length && !advice?.why && !working.length && !standing.length) return null;
  const covered = held.some((row) => row.kind === "put" && row.contracts > 0);  // some of it is protected already
  const advised = plays.filter((play) => play.advised).length;
  // The ways of using options, with what the analyst said of them: the part a reader may leave folded.
  const ways = html`
    ${advice?.why && html`<div class="small" style="color: var(--ink-2)"><b>分析师对期权的取舍：</b><${Cited} text=${advice.why} /></div>`}
    ${short.length > 0 && html`<div class="stack tight">
      <div class="small"><b>分析师建议、现在用不上的做法</b></div>
      ${[...new Map(short.map((row) => [`${row.kind}:${row.why}`, row])).values()].map((row) => html`<div class="note" key=${`${row.kind}:${row.step}`}>
        <${Icon} name="info" /><div><b>${row.name}</b>${t`：${row.why}`}</div></div>`)}
    </div>`}
    ${GROUPS.map(([key, title, about]) => {
      const rows = plays.filter((play) => groupOf(play) === key);
      return rows.length > 0 && html`<div class="stack tight" key=${key}>
        <div class="small"><b>${title}</b><span class="muted">　${about}${key === "position" ? lasting : ""}</span></div>
        ${rows.map((play) => html`<${Play} key=${play.key} play=${play} covered=${covered} onDecide=${onDecide} />`)}
      </div>`;
    })}
    ${plays.length > 0 && html`<div class="small muted">${overlays.feed === "indicative" ? t`期权报价读取于 ${dateTime(overlays.as_of)}，是参考报价而不是实时买卖价。`
      : t`期权报价读取于 ${dateTime(overlays.as_of)}。`}数字没有计入佣金和税。
      ${trading?.options && trading.standing ? t("从看板提交的期权委托都是限价单、当日有效，每一笔都要你确认：当场确认的，服务端按此刻的账户和报价核对后提交；预授权的，等常规交易时段开盘后按那时的账户和报价再核对一遍，提交一次。你没有确认过的期权单，看板不会发。")
        : trading?.options ? t("从看板提交的期权委托都是限价单、当日有效：提交前服务端会按此刻的账户和报价再核对一遍，并且每一笔都要你确认。看板不会自己下期权单。")
        : html`现在看板不提交期权单，这些做法只供比较，下单请到券商。${trading?.options_reason && trading.enabled ? html`${trading.options_reason} <a href="#/settings?group=trading">去设置</a>` : ""}`}</div>`}
    ${!plays.length && !short.length && risk?.valuation_issue !== "settlement" && (risk || advice?.why) && html`<div class="small muted">${overlays.as_of
      ? t("按现在的持仓和计划，没有用得上的期权做法：保护至少要持有 100 股、并且还有没被保护的整手，代替挂单的做法要求那一步接近 100 股。")
      : t("还没有读到这只股票的期权报价。")}</div>`}
  `;
  return html`<div class="plan-overlays stack tight">
    <div class="label">风险与期权做法</div>
    ${overlays.replacement && html`<${Replacement} key=${symbol + (overlays.replacement.coverage?.read_at || "")} comparison=${overlays.replacement} review=${overlays.replacement_review} />`}
    ${risk && html`<div class=${risk.over_budget ? "note serious" : risk.valuation_issue ? "note" : "risk"}><${Icon} name=${risk.over_budget ? "alert" : risk.valuation_issue ? "info" : "shield"} /><div>
      ${risk.weight_pct != null ? html`持有 ${plain(risk.shares, 0)} 股，约 ${usd(risk.value)}，相当于账户净值的 ${plain(risk.weight_pct, 1)}%。${lossAtStop(risk)}`
        : html`持有 ${plain(risk.shares, 0)} 股，约 ${usd(risk.value)}。${lossAtStop(risk)}`}
    </div></div>`}
    ${held.length > 0 && html`<div class="stack tight">
      <div class="small"><b>账户里这只股票的期权</b>${risk?.valuation_expiry && risk.loss_at_stop != null ? html`<span class="muted">　以上盈亏包括持有和卖出的期权。</span>` : ""}</div>
      ${held.map((row) => html`<${Held} key=${row.contract} row=${row} symbol=${symbol} trading=${trading} onChanged=${onChanged} />`)}
    </div>`}
    ${standing.length > 0 && html`<div class="stack tight">
      <div class="small"><b>预授权的期权委托</b><span class="muted">　常规交易时段开盘后由看板提交一次，当日有效；提交前再按那时的账户和报价核对。</span></div>
      ${standing.map((row) => html`<${StandingRow} key=${row.id} symbol=${symbol} row=${row} onChanged=${onChanged} />`)}
    </div>`}
    ${working.length > 0 && html`<div class="stack tight">
      <div class="small"><b>未成交的期权委托</b><span class="muted">　当日有效：收盘前没有成交就自动作废。</span></div>
      ${working.map((order) => html`<${Resting} key=${order.id} order=${order} canCancel=${trading?.enabled} onChanged=${onChanged} />`)}
    </div>`}
    ${folded ? html`<details class="plan-more"><summary>${!plays.length ? t("分析师对期权的看法")
      : advised ? t`用期权的做法：${plays.length} 种，分析师建议其中 ${advised} 种` : t`用期权的做法：${plays.length} 种`}</summary>
      <div class="stack tight">${ways}</div></details>` : ways}
  </div>`;
}
