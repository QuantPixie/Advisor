// The operating plan as one figure: now, the prices being watched for, the events ahead and their
// outcomes. Every line of it is an "if" that ends in one order, or in nothing to do; picking one
// shows that order beside the figure, with the one button that sends it or confirms it in advance.

import { BuyRange, TargetSize } from "./allocation.js";
import { api } from "./api.js";
import { Cited } from "./cite.js";
import { ago, dateTime, integer, plain, price as money, usd } from "./format.js";
import { html, language, t } from "./i18n.js";
import { useEffect, useMemo, useRef, useState } from "./lib.js";
import { itemKey, kept as leftForLater, offerAgain, openLongCard, putOff } from "./long-actions.js";
import { Overlays } from "./overlays.js";
import { PlanShare } from "./plan-share.js";
import { AfterEvent, overBudget } from "./risk.js";
import { asksNow, atOnce, choiceOf, eventDay, eventStands, eventState, eventWhen, inOptions, inOrder, lineAt, lineIf, lineState, lineWhen, PlanGraph, reviewTime, playDoes, playOf, priceLines, stepDoes, UNWATCHED } from "./plangraph.js";
import { Account, Confirm, Notes, Prepared, PreparedStanding, SIDE, StandingConfirm, StandingRow, TYPE, useAuthorise, useSubmit } from "./ticket.js";
import { Chip, Icon, Modal, Term, toast, useLive } from "./ui.js";
import { OptionOrder, prepareTogether, Slip, TogetherConfirm, topicAsks, topicBrief, topicOf, topics, unarranged, WaysWindow } from "./ways.js";

const SENT = { submitted: t("已提交到券商"), refused: t("没有提交"), awaiting_approval: t("等待券商 App 审批"), unknown: t("结果未知"), not_sent: t("没有发出") };
const TONE = { buy: "--accent-mark", target: "--up", stop: "--down", now: "--ink" };
const TIF = { day: t("当日有效", "choice"), gtc: t("撤销前有效", "choice"), day_ext: t("当日含盘前盘后"), gtc_ext: t("撤销前有效，含盘前盘后") };
const sum = (values) => values.reduce((total, value) => total + value, 0);
const failed = (title) => (failure) => toast({ title, body: failure.message, icon: "alert", tone: "serious", sticky: true });

/** Every live step of a plan as one list: buys, the stop, targets, sales an outcome called for, then events. */
export const planSteps = (plan) => (plan ? [...plan.entries, plan.stop, ...plan.targets, ...(plan.sells || []), ...plan.checkpoints].filter(Boolean) : []);
/** What the reader calls a tranche: its place among those live now. */
const nth = (entry) => entry.n ?? entry.id.slice(1);

/**
 * Whether a step's order, sent now, is a sale left resting at the broker: a stop or a target whose
 * price has not come. Placing it does not carry the step out - the order waits as the line does - so
 * the step stays as it is and its price coming is still told (a stop still calls for a fresh analysis).
 * A buy, or anything sent to be filled now, deals with its step once it is sent.
 */
export const restsAsSale = (step) => step.kind !== "buy" && step.price != null && step.status !== "due";

/** The other line a step's order carries out, when that order is two lines at once: a target and the stop under it. */
const partnerOf = (plan, step) => (step.order?.steps ? planSteps(plan).find((row) => row.id !== step.id && step.order.steps.includes(row.id)) : null);

/**
 * Which working orders stand for which steps of the plan: an order on a step's side, at its price,
 * is that step's. `byStep` has them by step id; `loose` are the orders that belong to no step.
 * `resting`: the working orders, each with the legs attached to it. A holding's two exits sent as
 * one order (a target with the stop as its leg) stand for two steps; each is marked `paired`.
 */
export function restingFor(plan, resting) {
  const near = (left, right) => Math.abs(left - right) <= Math.max(0.011, right * 0.0005);
  const orders = (resting || []).flatMap((order) => [order, ...(order.legs || [])].map((row) => ({ ...row, paired: order.order_class === "oco" })))
    .map((order) => ({ ...order, price: (order.type || "").startsWith("stop") ? order.stop_price || order.limit_price : order.limit_price || order.stop_price }))
    .filter((order) => order.price > 0);
  const byStep = new Map();
  // A tranche bought at the market has no level of its own for an order to rest at.
  for (const step of plan ? [...plan.targets, ...plan.entries, plan.stop].filter((item) => item?.price != null) : []) {
    const mine = orders.filter((order) => !order.taken && order.side === (step.kind === "buy" ? "buy" : "sell") && near(order.price, step.price));
    mine.forEach((order) => { order.taken = true; });
    byStep.set(step.id, mine);
  }
  return { byStep, loose: orders.filter((order) => !order.taken) };
}

/**
 * The plan's prices as marks for the price chart, each said once. A step whose order already rests
 * at the broker is one mark for both (a solid line, where a step without an order is dashed) rather
 * than a plan line and an order line on top of each other; a step that is dealt with and has no
 * order left is not marked at all; an order that belongs to no step is marked as an order.
 *   `resting`: the working orders (`restingFor`). `drafting`: the steps whose order is now in the ticket.
 *   `onMove(order, prices)` and `onCancel(order)`, where orders can be changed from here, let a
 *   resting order be dragged or typed to another price and cancelled from its mark.
 */
export function planMarks(plan, resting, { drafting, onDraft, onOrders, onMove, onCancel } = {}) {
  const cents = (value) => Math.round(value * 100) / 100;
  const { byStep, loose } = restingFor(plan, resting);
  const name = (step) => (step.kind === "buy" ? t`第${nth(step)}批 ${step.weight_pct}%` : step.kind === "stop" ? t("止损") : t`止盈 ${step.sell_pct}%`);
  const said = (order) => (order.paired
    ? t`${SIDE[order.side] || order.side} ${integer(order.shares)} 股 · ${TYPE[order.type] || order.type}（止盈和止损是同一张单）`
    : t`${SIDE[order.side] || order.side} ${integer(order.shares)} 股 · ${TYPE[order.type] || order.type}`);
  // A mark that stands for one order at the broker can take that order to another price, or cancel it.
  const handled = (order) => ({
    ...(onMove ? { drag: "drop", move: (price) => onMove(order, order.type === "stop_limit"  // a stop-limit keeps the distance between its two prices
      ? { stop_price: price, limit_price: cents(order.limit_price + price - order.stop_price) }
      : { [(order.type || "").startsWith("stop") ? "stop_price" : "limit_price"]: price }) } : {}),
    ...(onCancel ? { close: () => onCancel(order) } : {}),
  });
  const marks = [];
  for (const line of plan?.price_checks || []) {
    if (["done", "skipped"].includes(line.status)) continue;
    marks.push({ key: `review-${line.id}`, price: line.price, tag: t("到价核对"), title: line.label,
      tone: "--accent-mark", layer: "plan", style: 2,
      detail: [line.result?.advice || t("到价后系统核对账户与执行条件，不能预授权。")], actions: [] });
  }
  for (const [id, mine] of byStep) {
    const step = planSteps(plan).find((row) => row.id === id);
    const settled = step.status === "done" || step.status === "skipped";
    if ((settled && !mine.length) || (!mine.length && drafting?.includes(step.id))) continue;
    const armed = (step.standing || []).some((row) => row.status === "armed");
    marks.push({ key: `plan-${step.id}`, price: mine.length === 1 ? mine[0].price : step.price, tag: name(step), title: t`计划 · ${name(step)}`,
      tone: TONE[step.kind], layer: "plan", style: mine.length ? 0 : 2,
      detail: [...mine.map((order) => t`已挂单：${said(order)}`), ...(step.standing || []).filter((row) => row.status === "armed").map((row) => t`已预授权：${row.summary}`),
        !mine.length && step.kind === "buy" && step.order?.shares != null && t`计划买入 ${integer(step.order.shares)} 股`,
        !mine.length && step.status === "due" && t("到价了，等你处理。"), !mine.length && !armed && step.status !== "due" && t("计划里的一步，还没有挂单。")].filter(Boolean),
      actions: [!mine.length && step.order && onDraft && { label: t("按这一步拟单"), run: () => onDraft(step) },
        mine.length > 0 && onOrders && { label: t("看挂单"), run: onOrders }].filter(Boolean),
      ...(mine.length === 1 ? handled(mine[0]) : {}) });
  }
  for (const order of loose) {
    marks.push({ key: `working-${order.id}`, price: order.price, tag: order.side === "buy" ? t`买 ${integer(order.shares)}` : t`卖 ${integer(order.shares)}`,
      title: t`挂单 · ${SIDE[order.side] || order.side}`, tone: "--ink-2", style: 0, layer: "orders", detail: [said(order)],
      actions: onOrders ? [{ label: t("看挂单"), run: onOrders }] : [], ...handled(order) });
  }
  return marks;
}


// The same four states as Planner.STANDING_OPEN. A pending receipt still occupies its step.
export const standingOpen = (row) => ["armed", "firing", "unknown", "awaiting_approval"].includes(row.status);

const coming = (step) => step.status !== "done" && step.status !== "skipped";

/**
 * The lines nothing stands ready for - no order resting, none confirmed in advance, and for the stop
 * no puts held in its place for every share however far the price falls (a spread ends at a price:
 * `covered.down_to`) - where something can be done about it in shares from here: a line that can
 * rest, or one to confirm where that is switched on. A step an option order stands for is attended
 * to, and one the reader chose to carry out with options is no line to arrange in shares: its order
 * is the one in options (`plan.ways.arrange`). `resting`: the working orders by step (`restingFor`).
 */
export const looseLines = (plan, resting, trading) => new Set(priceLines(plan).filter((line) => coming(line) && line.status !== "due" && line.order?.shares >= 1
  && !(resting.get(line.id) || []).length && !(line.standing || []).some(standingOpen) && !(line.covered && !line.covered.left_out && line.covered.down_to == null) && !line.stopped
  && !line.in_options && !(line.way && line.way !== "stock")
  && (line.how === "rest" || (line.how === "watch" && trading?.standing))).map((line) => line.id));

/**
 * The plan re-sized for an amount the reader typed, in place of the one the rules worked out: the
 * tranches still to come share that amount in their proportions, and the exits follow from them.
 */
function resized(plan, amount) {
  const weight = sum(plan.entries.filter(coming).map((entry) => entry.weight_pct)) || 1;
  let shares = plan.budget.held_shares;
  let spent = shares * (plan.budget.held_cost || 0);
  const entries = plan.entries.map((entry) => {
    const level = entry.price ?? plan.price;  // bought at the market: today's price stands in
    if (!coming(entry) || !level) return entry;
    const count = Math.floor((amount * entry.weight_pct) / weight / level);
    shares += count;
    spent += count * level;
    return { ...entry, shares: count, value: count * level, total_shares: shares, average_cost: shares ? spent / shares : null,
      order: entry.order && { ...entry.order, shares: count } };
  });
  const average = shares ? spent / shares : null;
  const equity = plan.budget.equity;
  const loss = plan.stop && average ? (plan.stop.price - average) * shares : null;
  let left = shares;
  const targets = plan.targets.map((target) => {
    const selling = left >= 1 ? Math.min(Math.max(Math.floor((left * target.sell_pct) / 100), 1), left) : 0;
    left -= selling;
    return { ...target, shares: selling || null, gain: average && selling ? (target.price - average) * selling : null };
  });
  return { ...plan, entries, targets, total_shares: shares || null, average_cost: average,
    stop: plan.stop && { ...plan.stop, projected_stock_only: { shares: shares || null, loss, loss_pct_of_equity: loss != null && equity ? (loss / equity) * 100 : null } } };
}


/** What the reader could do this minute, given where the price is and what they have dealt with. */
function nowLine(plan) {
  const due = planSteps(plan).filter((step) => step.status === "due");
  if (due.length) return t`有 ${due.length} 步等你处理`;
  if (plan.short_shares > 0) return t`持有 ${integer(plan.short_shares)} 股空头，没有多头持股可卖`;
  const held = plan.budget.held_shares > 0;
  const watched = priceLines(plan).filter(coming).length;
  if (watched) return held ? t`持有 ${integer(plan.budget.held_shares)} 股，盯着 ${watched} 个价位` : t`盯着 ${watched} 个价位`;
  if (plan.holding === "flat") {
    const next = inOrder(plan.graph?.events || []).find((event) => eventState(event) === "awaited");
    return next ? t`当前空仓，等待：${next.what}` : t("当前空仓");
  }
  return held ? t`持有 ${integer(plan.budget.held_shares)} 股` : t("没有需要动手的步骤");
}

/**
 * One confirmation for all the resting buy orders of the plan. They are sent one after another;
 * the dialog stays until the server has said what became of each.
 */
function PlanOrdersConfirm({ symbol, prepared, steps, onClose, onDone }) {
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [outcome, setOutcome] = useState(null);
  const submit = async () => {
    setSending(true);
    setError("");
    try {
      setOutcome(await api.post(`/stocks/${symbol}/plan/orders`, { confirmation: prepared.confirmation, confirmed: true, steps }));
    } catch (failure) {
      // No status: the request got no answer. Asking again with the same confirmation sends nothing twice.
      setError(failure.status ? failure.message : t("没有连上看板服务。可以再点一次“确认提交”：同一次确认不会重复下单。"));
      if (failure.status) setOutcome({ orders: [] });
    } finally {
      setSending(false);
    }
  };
  const close = sending ? () => {} : outcome ? onDone : onClose;
  return html`<${Modal} title=${t`确认一次挂出 ${prepared.orders.length} 笔买单`} onClose=${close}>
    <${Account} prepared=${prepared} />
    <div class="stack tight">${prepared.orders.map((line, index) => {
      const result = outcome?.orders[index] || (outcome?.orders.length > 0 ? { status: "not_sent" } : null);
      return html`<div class="advice" key=${line} style="line-height: 1.7">${line}
        ${result && html`<div class="small" style="margin-top: 2px"><span class=${`plan-status ${result.status === "submitted" ? "done" : "due"}`}>${SENT[result.status]}</span>
          ${result.detail ? html` <span class="muted">${result.detail}</span>` : ""}</div>`}</div>`;
    })}</div>
    ${!outcome && !prepared.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户，订单一旦成交用的是真钱。</div></div>`}
    ${!outcome && html`<${Notes} lines=${prepared.cautions} />`}
    ${error && html`<div class="note"><${Icon} name="alert" /><div>${error}</div></div>`}
    ${!outcome && !error && html`<div class="small muted">逐笔复核后依次提交，任一笔未成功即停止。${Math.round(prepared.expires_in / 60)} 分钟内确认有效。</div>`}
    <div class="row" style="justify-content:flex-end">
      <button type="button" class="btn" disabled=${sending} onClick=${close}>${outcome ? t("关闭") : t("取消")}</button>
      ${!outcome && html`<button type="button" class="btn primary" disabled=${sending} onClick=${submit}>
        ${sending && html`<span class="spinner"></span>`}确认提交 ${prepared.orders.length} 笔</button>`}
    </div>
  <//>`;
}


/** Whether the page is too narrow for anything to stand beside the graph. */
function useNarrow() {
  const media = useMemo(() => window.matchMedia?.("(max-width: 820px)"), []);
  const [narrow, setNarrow] = useState(Boolean(media?.matches));
  useEffect(() => {
    const heard = () => setNarrow(media.matches);
    media?.addEventListener("change", heard);
    return () => media?.removeEventListener("change", heard);
  }, [media]);
  return narrow;
}

/** What the graph's selection is: an event of the plan, or one outcome of one. */
function pickedOn(graph, picked) {
  for (const event of graph?.events || []) {
    if (event.id === picked) return { event };
    const outcome = event.outcomes.find((row) => row.ref === picked);
    if (outcome) return { event, outcome };
  }
  return {};
}


/** Where the analyst put the price in the week after an outcome, when it said: the range, for a sentence to hold. */
const priceAfter = (outcome) => (outcome.price_low && outcome.price_high ? `${money(outcome.price_low)}–${money(outcome.price_high)}` : "");

/**
 * An order as it would be sent now, in a ticket's words. A sale with a stop under its limit is a
 * holding's two exits as one order: each end is named for what it does.
 */
function orderRows(order) {
  if (order.side === "sell" && order.stop_loss != null) {
    return [
      [SIDE.sell, t`${integer(order.shares)} 股`, t("现在持有的全部")],
      [t("止盈"), t`限价 ${money(order.limit_price)}`, t("涨到这里卖出")],
      [t("止损"), t`跌破 ${money(order.stop_loss)} 时按市价`],
      [t("有效期"), TIF[order.time_in_force] || order.time_in_force],
    ];
  }
  const how = order.type === "market" ? t("市价") : order.type === "stop" ? t`跌破 ${money(order.stop_price)} 时按市价` : t`限价 ${money(order.limit_price)}`;
  const exits = [order.stop_loss != null && t`止损 ${money(order.stop_loss)}`, order.take_profit != null && t`止盈 ${money(order.take_profit)}`].filter(Boolean);
  return [
    // No shares may mean two things: the tranche comes to less than one, or the account could not be read.
    [SIDE[order.side], order.shares ? t`${integer(order.shares)} 股` : t("数量待定"),
      order.shares ? "" : order.shares === 0 ? t("按计划仓位算下来不足 1 股，要买请在拟单区里填") : t("读不到账户净值，请在拟单区里填")],
    [t("价格"), how, order.type === "limit" && order.time_in_force === "day" ? t("取当前报价，避免成交价滑出预期") : ""],
    exits.length > 0 && [t("随单挂出"), exits.join(" · "), t("成交后由券商盯着")],
    [t("有效期"), TIF[order.time_in_force] || order.time_in_force],
  ];
}

/**
 * An order that is sent when its moment comes, in a ticket's words: a sale is a share of what is held
 * then, with what that would be by the plan's own count (`estimate`) beside it. `early`, where the
 * line can come before the open or after the close, has the last row say what is sent there: a limit
 * order good till cancelled (`plan.EXTENDED_TIF` on the server: change both), its limit a little past
 * the price at that moment - or nothing, if the reader keeps the order to the regular session.
 */
function advanceRows(advance, estimate, auto, early, stop, reserved) {
  const atMarket = auto ? t("按触发时的市场价成交")
    : advance.side === "buy" ? t("届时取卖一价作限价，免得成交价滑出预期") : t("届时取买一价作限价，免得成交价滑出预期");
  const past = advance.extended_pct;
  return [
    [SIDE[advance.side], advance.side === "buy" ? t`${integer(advance.shares)} 股` : stop ? t`届时未受保护可卖股数的 ${advance.sell_pct}%` : reserved ? t`届时可卖股数的 ${advance.sell_pct}%` : t`当时持仓的 ${advance.sell_pct}%`,
      advance.side === "sell" && estimate != null ? t`按计划约 ${integer(estimate)} 股` : ""],
    [t("价格"), advance.type === "market" ? t("市价") : t`限价 ${money(advance.limit_price)}`, advance.type === "market" ? atMarket : ""],
    advance.stop_loss != null && [t("随单挂出"), t`止损 ${money(advance.stop_loss)}`],
    [t("有效期"), TIF[advance.time_in_force], t("指订单提交之后")],
    auto && early != null && [t("盘前盘后"), past == null ? t("不执行") : advance.side === "buy" ? t`限价单，比当时价格高 ${past}%` : t`限价单，比当时价格低 ${past}%`,
      past == null ? t("到价也等常规交易时段") : t("到价就发，撤销前有效")],
  ];
}

/**
 * A check the server made of one order, kept beside the ticket it is of, for a place that shows it
 * without a dialog. `ask(ticket)` asks the server; `on` has it asked once without the reader asking.
 * The check is `fresh` only while it is of the ticket as it now stands and has not grown old: a
 * ticket the reader changed, or a check past its time, has to be asked for again before anything
 * can be confirmed. Nothing is saved or sent by a check.
 */
function usePreview(ask, ticket, on) {
  const [state, setState] = useState({ prepared: null, refusal: "", of: "", until: 0, busy: false });
  const [, tick] = useState(0);
  const turn = useRef(0);
  const wanted = JSON.stringify(ticket);
  const check = async () => {
    const mine = ++turn.current;
    setState((current) => ({ ...current, busy: true, refusal: "" }));
    try {
      const prepared = await ask(ticket);
      if (mine === turn.current) setState({ prepared, refusal: "", of: wanted, until: Date.now() + prepared.expires_in * 1000, busy: false });
    } catch (failure) {
      if (mine === turn.current) setState({ prepared: null, refusal: failure.message || t("没有连上看板服务，请再试一次。"), of: wanted, until: 0, busy: false });
    }
  };
  useEffect(() => { if (on) check(); }, [on]);
  useEffect(() => {
    if (!state.prepared) return undefined;
    const timer = setTimeout(() => tick((count) => count + 1), Math.max(0, state.until - Date.now()) + 100);
    return () => clearTimeout(timer);
  }, [state.prepared]);
  const expired = Boolean(state.prepared) && Date.now() >= state.until;
  const stale = Boolean(state.of) && state.of !== wanted;
  return { ...state, expired, stale, fresh: state.prepared && !expired && !stale ? state.prepared : null, check };
}

/** Why a check shown in place cannot be confirmed as it stands, in the reader's words; nothing while it can. */
const previewSays = (preview) => (preview.busy ? html`<div class="small muted row" role="status"><span class="spinner"></span>${api.history ? t("正在核对练习单…") : t("正在按当前账户核对…")}</div>`
  : preview.refusal ? html`<div class="note" role="alert"><${Icon} name="alert" /><div><b>没有通过核对：</b>${preview.refusal}</div></div>`
  : preview.stale ? html`<div class="note" role="status"><${Icon} name="info" /><div>你改了这张单，需要重新核对后才能确认。</div></div>`
  : preview.expired ? html`<div class="note" role="status"><${Icon} name="clock" /><div>这次核对已经过了有效时间，需要重新核对后才能确认。</div></div>`
  : null);

/** The one button that sends a checked order, under the order as the server checked it. */
function SendChecked({ symbol, prepared, order, after, onSubmitted, onRecheck, children }) {
  const { sending, error, settled, submit } = useSubmit({ symbol, prepared, order, onSubmitted });
  return html`<${Prepared} prepared=${prepared} error=${error} />
    <div class="row wrap long-confirm">
      ${settled
        ? html`<button type="button" class="btn primary" onClick=${onRecheck}><${Icon} name="refresh" size=${14} />重新核对</button>`
        : html`<button type="button" data-confirm-now class="btn primary" disabled=${sending} onClick=${submit}>
          ${sending ? html`<span class="spinner"></span>` : html`<${Icon} name="check" size=${14} />`}${t("确认提交")}</button>`}
      ${!sending && children}
    </div>
    ${!error && html`<div class="small muted long-after">${api.history ? t("仅核对练习单的填写内容，未核验账户。点击确认也不会发单。") : html`<span>已按当前账户核对，${Math.round(prepared.expires_in / 60)} 分钟内确认有效。</span><span>${after}</span>`}</div>`}`;
}

/**
 * A step's order for now, checked as soon as it is shown and confirmed with one click: the server's
 * check stands where the dialog would. The reader may change how many and at what price; a changed
 * order is checked again before it can be confirmed. The order is the one the plan gave when this
 * was opened: a price the market has moved since is offered, never slipped in under a check.
 */
function SendInline({ symbol, step, order, onSubmitted, onDraft, onDecline }) {
  const ticketOf = (from) => ({ side: from.side, type: from.type, shares: from.shares, time_in_force: from.time_in_force, limit_price: from.limit_price,
    stop_price: from.stop_price, take_profit: from.take_profit, stop_loss: from.stop_loss, plan_stop: from.plan_stop });
  const [draft, setDraft] = useState(() => ticketOf(order));
  const [base, setBase] = useState(() => JSON.stringify(ticketOf(order)));  // the plan's order as it was when taken
  const [tuning, setTuning] = useState(false);
  const preview = usePreview((ticket) => api.post(`/stocks/${symbol}/orders/confirmation`, ticket), draft, base);
  const set = (key) => (event) => setDraft({ ...draft, [key]: event.target.value === "" ? null : Number(event.target.value) });
  const moved = JSON.stringify(ticketOf(order)) !== base;
  const adopt = () => { setDraft(ticketOf(order)); setBase(JSON.stringify(ticketOf(order))); };
  const after = api.history ? t("本页练习，未连接券商。")
    : restsAsSale(step) ? t("确认后订单挂到券商，这条线继续等待。") : t("确认后提交到券商，成交以券商回执为准。");
  const tune = html`<button type="button" class="ticket-link" onClick=${() => setTuning(!tuning)}>${tuning ? t("收起调整") : t("微调数量和价格")}</button>
    <button type="button" class="ticket-link" onClick=${onDecline}>否决这一步</button>`;
  return html`<div class="stack tight long-inline">
    ${draft.stop_loss != null && html`<div class="small">${t`本单另附止损委托 · ${money(draft.stop_loss)}。`}</div>`}
    ${preview.fresh
      ? html`<${SendChecked} key=${preview.fresh.confirmation} symbol=${symbol} prepared=${preview.fresh} order=${draft} after=${after}
          onSubmitted=${onSubmitted} onRecheck=${preview.check}>${tune}<//>`
      : html`<${Slip} rows=${orderRows({ ...order, ...draft })} />
        ${previewSays(preview)}
        <div class="row wrap long-confirm">
          <button type="button" data-recheck class="btn primary" disabled=${preview.busy || !(draft.shares >= 1)} onClick=${preview.check}>
            <${Icon} name="refresh" size=${14} />重新核对</button>${tune}</div>`}
    ${tuning && html`<div class="advance-form">
      <label class="ticket-field"><span class="head">${draft.side === "buy" ? t("买入股数") : t("卖出股数")}</span>
        <span class="ticket-input"><input type="number" min="1" step="1" inputmode="numeric" value=${draft.shares ?? ""} onInput=${set("shares")} /><span class="aside">股</span></span></label>
      ${draft.type.includes("limit") && html`<label class="ticket-field"><span class="head">限价</span>
        <span class="ticket-input"><input type="number" min="0" step="0.01" inputmode="decimal" value=${draft.limit_price ?? ""} onInput=${set("limit_price")} /></span></label>`}
      ${draft.type.startsWith("stop") && html`<label class="ticket-field"><span class="head">触发价</span>
        <span class="ticket-input"><input type="number" min="0" step="0.01" inputmode="decimal" value=${draft.stop_price ?? ""} onInput=${set("stop_price")} /></span></label>`}
      ${onDraft && html`<div class="ticket-field"><span class="head">其他项目</span>
        <button data-try type="button" class="ticket-link" onClick=${() => onDraft(draft)}>更多订单参数</button></div>`}
    </div>`}
    ${moved && html`<div class="small muted">计划按最新行情给出的是 ${orderRows(order).slice(0, 2).map((row) => row[1]).join(" · ")}。
      <button type="button" class="ticket-link" onClick=${adopt}>改用它并重新核对</button></div>`}
  </div>`;
}

/** The one button that puts a checked order on file to be sent later, under the order as the server checked it. */
function AuthoriseChecked({ symbol, prepared, onDone, children }) {
  const { busy, error, confirm } = useAuthorise({ symbol, prepared, onDone });
  return html`<${PreparedStanding} prepared=${prepared} error=${error} />
    <div class="row wrap long-confirm">
      <button type="button" data-authorise class="btn primary" disabled=${busy} onClick=${confirm}>
        ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="clock" size=${14} />`}确认预授权</button>
      ${!busy && children}
    </div>`;
}

/**
 * The order a moment that has not come yet calls for, laid out as a ticket: what will be put before
 * the reader then, and - where orders may be confirmed in advance - the few things about it that can
 * be changed and the button that confirms it now, so that the system sends it by itself.
 * `target` is the step it is filed under and `branch` which of its conditions; `standing` are that
 * step's confirmations; `when` says the condition in the reader's words; `estimate` is how many
 * shares a sale would come to by the plan's own count. `early`: the step can come before the open or
 * after the close, and this is how far past the price the plan would set the limit of an order sent
 * there, in percent; the reader says whether it is sent there at all, and how far.
 */
export function Advance({ symbol, advisoryId, target, branch, template, standing, when, estimate, reference, stop = false, eventDays, lineEditor, reserved = false, early = null, trading, inline = false, onLater, onChanged }) {
  const local = useState(null);
  const [changes, edit] = lineEditor || local;
  const key = JSON.stringify([advisoryId, target, branch, template]);
  const { draft, tuning } = changes?.key === key ? changes : { draft: template, tuning: false };
  const [prepared, setPrepared] = useState(null);
  const [busy, setBusy] = useState(false);
  const mine = (standing || []).filter((row) => row.branch === branch);
  const occupied = mine.some(standingOpen);
  // Shown in place (`inline`), the order is checked as soon as it is shown and confirmed with one click.
  const ticketOf = (from) => (from ? { ...from, limit_price: from.type === "limit" ? from.limit_price : null } : null);
  const placed = inline && Boolean(trading?.standing) && Boolean(draft) && !occupied;
  const preview = usePreview((ticket) => api.post(`/stocks/${symbol}/standing/confirmation`, { step: target, branch, ticket, advisory_id: advisoryId }), ticketOf(draft), placed && key);
  const set = (patch) => edit({ key, draft: { ...draft, ...patch }, tuning });
  const number = (key) => (event) => set({ [key]: event.target.value === "" ? null : Number(event.target.value) });
  const prepare = async () => {
    setBusy(true);
    const ticket = { ...draft, limit_price: draft.type === "limit" ? draft.limit_price : null };
    await api.post(`/stocks/${symbol}/standing/confirmation`, { step: target, branch, ticket, advisory_id: advisoryId }).then((result) => setPrepared({ key, draft: JSON.stringify(ticket), result }), failed(t("这条预授权没有通过核对")));
    setBusy(false);
  };
  const filed = mine.map((row) => html`<${StandingRow} key=${row.id} symbol=${symbol} row=${row} onChanged=${onChanged} />`);
  if (!draft || occupied) return filed;
  const selling = draft.side === "sell", auto = Boolean(trading?.standing);
  const controls = html`<button type="button" data-adjust class="ticket-link" onClick=${() => edit({ key, draft, tuning: !tuning })}>${tuning ? t("收起") : t("调整这张单")}</button>
    ${onLater && html`<button type="button" data-remind class="ticket-link" onClick=${onLater}>暂不授权，到价只提醒</button>`}`;
  return html`${filed}<div class="advance">
    ${inline && draft.stop_loss != null && html`<div class="small">${draft.extended_pct
      ? t("常规时段随单挂止损，盘前盘后提交时不附止损。") : t`本单另附止损委托 · ${money(draft.stop_loss)}。`}</div>`}
    ${!(inline && preview.fresh) && html`<div class="advance-head"><${Icon} name="clock" size=${14} /><b>${when}</b>
      <span class="muted">${selling && estimate === 0 ? t("当前没有可卖股数。届时有可卖持股，这一步才会执行。") : auto ? t("预授权后，满足条件时自动提交") : t("届时提醒你，确认后才会提交")}</span></div>`}
    ${!(inline && preview.fresh) && html`<${Slip} rows=${advanceRows(draft, (stop || reserved) && estimate != null ? Math.floor(estimate * draft.sell_pct / 100) : estimate, auto, early, stop, reserved)} />`}
    ${auto && eventDays && html`<div class="stack tight event-stop">
      <label class="row wrap"><input type="checkbox" checked=${draft.event_day != null}
        onChange=${(e) => set({ event_day: e.target.checked ? eventDays.today : null })} />
        <b>${t("仅在指定日期启用事件止损")}</b></label>
      ${draft.event_day != null && html`<div class="row wrap">
        <label class="row wrap">${t("事件日期（美东）")}
          <input type="date" min=${eventDays.today} value=${draft.event_day}
            onInput=${(e) => set({ event_day: e.target.value })} /></label>
        ${Object.entries(eventDays.dates).map(([day, kind]) => html`<button type="button" class="btn small"
          onClick=${() => set({ event_day: day })}>${kind === "next_estimate" ? t("估算财报日") : kind === "next_scheduled" ? t("财报日历") : t("计划事件")} ${day}</button>`)}
      </div><div class="small muted">${t("触线时提醒并暂停本股自动加仓。连续触线 60 秒，或跌至有效止损价的 95% 及以下持续 3 秒，再复核成交和盘口。等待可能扩大亏损。")}</div>
      ${!draft.extended_pct && html`<div class="small">${t("仅常规时段。盘后财报需要在“调整这张单”中另选盘前盘后执行。")}</div>`}`}
    </div>`}
    ${!auto && trading?.enabled && html`<div class="small muted">想让它届时自动提交？在${html`<a href="#/settings?group=trading">设置</a>`}的“访问与下单”里开启“预授权”。</div>`}
    ${auto && tuning && html`<div class="advance-form">
      <label class="ticket-field"><span class="head">${selling ? (stop ? t("未受保护可卖股数的百分比") : t("卖出持仓的百分比")) : t("买入股数")}</span>
        <span class="ticket-input"><input type="number" min="1" max=${selling ? 100 : null} step="1" inputmode="numeric"
          value=${(selling ? draft.sell_pct : draft.shares) ?? ""} onInput=${number(selling ? "sell_pct" : "shares")} /><span class="aside">${selling ? "%" : t("股")}</span></span></label>
      ${!selling && html`<${BuyRange} draft=${draft} original=${template.shares} reference=${reference} onChange=${number("shares")} />`}
      <div class="ticket-field"><span class="head">怎么成交</span>
        <div class="segmented">${[["limit", t("限价")], ["market", t("市价")]].map(([key, label]) => html`<button type="button" key=${key}
          class=${draft.type === key ? "on" : ""} onClick=${() => set({ type: key, limit_price: draft.limit_price ?? template.limit_price ?? null })}>${label}</button>`)}</div></div>
      ${draft.type === "limit" && html`<label class="ticket-field"><span class="head">限价</span>
        <span class="ticket-input"><input type="number" min="0" step="0.01" inputmode="decimal" value=${draft.limit_price ?? ""} onInput=${number("limit_price")} /></span></label>`}
      ${!selling && html`<label class="ticket-field"><span class="head">随单挂出的止损（可不填）</span>
        <span class="ticket-input"><input type="number" min="0" step="0.01" inputmode="decimal" value=${draft.stop_loss ?? ""} onInput=${number("stop_loss")} /></span></label>`}
      <div class="ticket-field"><span class="head">提交后的有效期</span>
        <div class="segmented">${[["gtc", t("撤销前有效", "choice")], ["day", t("当日有效", "choice")]].map(([key, label]) => html`<button type="button" key=${key}
          data-term=${key} class=${draft.time_in_force === key ? "on" : ""} onClick=${() => set({ time_in_force: key })}>${label}</button>`)}</div></div>
      ${early != null && html`<div class="ticket-field"><span class="head">盘前盘后到价</span>
        <div class="segmented">${[[true, t("也执行")], [false, t("不执行")]].map(([on, label]) => html`<button type="button" key=${label}
          class=${(draft.extended_pct != null) === on ? "on" : ""} onClick=${() => set({ extended_pct: on ? draft.extended_pct ?? early : null })}>${label}</button>`)}</div></div>`}
      ${early != null && draft.extended_pct != null && html`<label class="ticket-field"><span class="head">${selling ? t("盘前盘后的限价比当时价格低") : t("盘前盘后的限价比当时价格高")}</span>
        <span class="ticket-input"><input type="number" min="0.05" max="2" step="0.05" inputmode="decimal" value=${draft.extended_pct || ""}
          onInput=${(event) => set({ extended_pct: Number(event.target.value) || 0 })} /><span class="aside">%</span></span></label>`}
      ${early != null && html`<div class="small muted">${draft.extended_pct != null
        ? t("盘前盘后（美东时间 4:00–9:30、16:00–20:00）只有限价单能成交：到价时发出含盘前盘后的限价单，撤销前有效，没成交就一直挂在券商，直到成交或你撤掉。")
        : t("不执行的话，盘前盘后到价不发单，等常规交易时段再判断。")}${draft.extended_pct != null && trading?.overnight
        ? (trading.night ? t("这家券商的这类限价单在夜盘（20:00 到次日 4:00）也能成交；你开启了“夜盘里也执行预授权”，买入和止盈的线在夜盘到价时也会发单，止损线不会。")
          : t("这家券商的这类限价单在夜盘（20:00 到次日 4:00）也能成交；夜盘里到价看板不发单，除非在设置里开启“夜盘里也执行预授权”。"))
        : ""}</div>`}
    </div>`}
    ${auto && !inline && html`<div class="row between wrap">
      <button type="button" class="ticket-link" onClick=${() => edit({ key, draft, tuning: !tuning })}>${tuning ? t("收起") : t("调整这张单")}</button>
      <button type="button" class="btn small" disabled=${busy} onClick=${prepare}>
        ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="clock" size=${13} />`}预授权：届时自动提交</button>
    </div>
    <div class="small muted">下一步会让你核对并确认；确认之前什么都不会保存。</div>`}
    ${auto && inline && html`<div class="stack tight long-inline">
      ${preview.fresh
        ? html`<${AuthoriseChecked} key=${preview.fresh.confirmation} symbol=${symbol} prepared=${preview.fresh} onDone=${() => onChanged({ status: "armed" })}>
            ${controls}<//>`
        : html`${previewSays(preview)}
          <div class="row wrap long-confirm">
            <button type="button" class="btn primary" data-recheck disabled=${preview.busy} onClick=${preview.check}><${Icon} name="refresh" size=${14} />重新核对</button>
            ${controls}</div>`}
      <div class="small muted">${api.history ? t("本页只记录你的选择，不监控或提交订单。正式预授权在触发前可以撤销。")
        : t("确认后条件满足时，系统按当时的账户再核对一次并提交。触发前可以撤销。")}</div>
    </div>`}
  </div>
  ${prepared?.key === key && prepared.draft === JSON.stringify(ticketOf(draft)) && html`<${StandingConfirm} symbol=${symbol} prepared=${prepared.result} onClose=${() => setPrepared(null)}
    onDone=${() => { setPrepared(null); onChanged(); }} />`}`;
}

/** Why a line is watched for here and not left with the broker, said once, in the reader's words. */
const WATCHED = t("提前挂单会占用其他卖出计划所需的股票。看板会跟踪价位，只有已预授权的订单才会自动提交。");
const RESTS = t("现在可向券商挂单。能否成交以券商回报为准。");
/**
 * What resting an order at the broker gives and what it does not, beside confirming it in advance.
 * A plain limit order rests marked for the hours before the open and after the close as well
 * (`plan.RESTING_TIF`); one that carries a stop cannot be, and fills in the regular session only.
 */
const resting = (order, overnight) => (order.time_in_force === "gtc_ext"
  ? overnight
    ? t("挂在券商的单到价由券商成交，看板不在线也有效；这张限价单撤销前有效，盘前盘后和夜盘（20:00 到次日 4:00）到价也能成交。它现在就占用购买力或要卖的股票。")
    : t("挂在券商的单到价由券商成交，看板不在线也有效；这张限价单撤销前有效，盘前盘后到价也能成交。它现在就占用购买力或要卖的股票。")
  : t("挂在券商的单到价由券商成交，看板不在线也有效；但带着止损的单只在常规交易时段成交，盘前盘后到价成交不了。"));

/** The puts that stand in for a stop, in a sentence: how many, struck where, for how many shares, until when. */
const coveredBy = (cover) => t`持有 ${cover.contracts} 张行权价 ${money(cover.strike)} 的看跌期权，保护 ${integer(cover.shares)} 股到 ${cover.until}`;

/**
 * One step as the one order it is: what would be sent, why, and the button that sends it. A step
 * whose moment has come is sent now; one that can rest goes to the broker now; one that is watched
 * for can be confirmed in advance. `orders` are the orders already working for it at the broker.
 * A target and the stop under it that can rest together are one order, shown the same under either
 * line and sent once for both. A sale left resting leaves its line waiting: the order is in place,
 * the step is not yet carried out, and nothing more is offered for it while the order stands.
 *
 * Where orders may be confirmed in advance, that is what a line that waits for a price is offered
 * first, one that could rest at the broker too: confirmed in advance it lays claim to nothing until
 * its price comes, can go out before the open and after the close as well, and waits for as many
 * days as the reader gives it. Resting it is the second choice, under the first.
 */
export function Act({ symbol, step, plan, orders = [], lineEditor, trading, inline = false, onDraft, onOrders, onChanged, onDecide, onLater }) {
  const [prepared, setPrepared] = useState(null);
  const [busy, setBusy] = useState(false);
  const order = step.order;
  // How this step is carried out is the reader's to choose, where it has a counterpart in options:
  // `topic` is the choice it belongs to, `play` the order in options it is once they chose that.
  const topic = step.kind === "buy" || step.kind === "target" ? topicOf(plan, step.id) : null;
  const optioned = Boolean(step.way && step.way !== "stock");
  const play = playOf(plan, step);
  const partner = partnerOf(plan, step);  // the line at the other end of this same order, when it has two
  const settled = step.status === "done" || step.status === "skipped";
  const due = step.status === "due";
  const mark = (status) => api.post(`/stocks/${symbol}/plan/steps/${step.id}`, { status, advisory_id: plan.advisory_id })
    .then(({ voided }) => onChanged({ status, voided, step: step.id }), failed(t("没有记上")));
  const open = (step.standing || []).filter(standingOpen);
  const effects = html`<div class="small muted step-effects">
    ${!settled && open.some((row) => row.status === "armed") && html`<b>跳过或标记自行处理会作废这一步尚未执行的预授权。</b>`}
    ${!settled && (orders.length > 0 || open.some((row) => row.status !== "armed")) && html`<b>这一步有挂单或在途订单，请先核对回执。</b>`}
    ${t("恢复等待不会恢复预授权。更改步骤不会撤单，在途订单仍可能成交。")}
  </div>`;
  const decline = () => mark("skipped");
  const dealt = html`${effects}<div class="row wrap">
      ${settled
        ? html`<button data-try type="button" class="btn small" onClick=${() => mark("waiting")}>恢复为等待</button>`
        : html`<button data-try type="button" class="btn small" onClick=${() => mark("done")}><${Icon} name="check" size=${13} />我已经自己处理了</button>
            <button data-try data-decline type="button" class="btn small" onClick=${decline}>${inline ? t("否决这一步") : t("跳过这一步")}</button>`}
    </div>`;
  // The way of this step, said in a line, with the door to the window that compares the two.
  const way = topic && !settled && html`<div class="row between wrap way-line">
    <span class="small">${optioned ? t`做法：${play?.name || t("期权")}` : step.way === "stock" ? t("做法：正股") : choiceOf(plan, step) === "asked" ? t("做法：等你决定") : t("做法：正股（计划原来的做法）")}</span>
    <button type="button" class="ticket-link" onClick=${() => onDecide(topic)}>${choiceOf(plan, step) === "asked" ? t("比较两种做法并决定") : t("比较两种做法")}</button></div>`;
  // An option order stands for the step, or is the step's order now: the order in shares is not offered beside it.
  const standingIn = step.in_options;
  const filedInOptions = (plan.overlays?.standing || []).filter((row) => row.step === step.id && (row.status === "armed" || row.id === standingIn?.standing_id));
  if (!settled && standingIn) {
    return html`<div class="stack tight">
      ${way}
      <div class="risk"><${Icon} name="shield" /><div class="stack tight"><b>${inOptions(standingIn)}</b>
        <span class="small">${step.kind === "buy" ? t("一批只用一种做法买：这笔期权单结束之前，看板不为这一批提交正股订单，到价也不再提醒买入。")
          : t("卖出的看涨期权占着对应的股票：到期或买回之前，这些股票卖不出去。")}</span></div></div>
      ${filedInOptions.map((row) => html`<${StandingRow} key=${row.id} symbol=${symbol} row=${row} onChanged=${onChanged} />`)}
      ${standingIn.state === "unresolved" && html`<div class="note"><${Icon} name="alert" /><div>这笔期权委托发出后没有得到明确的答复：先到券商核对它在不在，不要重复下单。</div></div>`}
      ${standingIn.state === "held" && step.kind === "buy" && html`<div class="small muted">到期时股价低于行权价，账户会按行权价买入股票；高于行权价，期权作废，这一批恢复等待，到时可以再卖一张。想提前改回买正股，先在下面“风险与期权做法”里把它买回平仓。</div>`}
      ${dealt}
    </div>`;
  }
  if (!settled && optioned && play && (!due || step.way === "long_call")) {
    return html`<div class="stack tight">
      ${way}
      <${OptionOrder} symbol=${symbol} play=${play} trading=${trading} onChanged=${onChanged}
        onSubmitted=${due ? () => mark("done") : null} />
      ${orders.length > 0 && html`<div class="note"><${Icon} name="alert" /><div class="stack tight"><span>这一步在券商还挂着正股的单：两样都留着，到价会成交两份。先撤掉它，期权单才能提交。</span>
        ${onOrders && html`<span><button type="button" class="ticket-link" onClick=${onOrders}>看挂单</button></span>`}</div></div>`}
      ${step.why && html`<details class="ticket-basis"><summary>为什么是这一步、这个价位</summary><ul><li><${Cited} text=${step.why} /></li></ul></details>`}
      ${dealt}
    </div>`;
  }
  const check = async () => {
    setBusy(true);
    const ticket = { side: order.side, type: order.type, shares: order.shares, time_in_force: order.time_in_force, limit_price: order.limit_price,
      stop_price: order.stop_price, take_profit: order.take_profit, stop_loss: order.stop_loss, plan_stop: order.plan_stop };
    await api.post(`/stocks/${symbol}/orders/confirmation`, ticket).then(setPrepared, failed(t("这张单没有通过核对")));
    setBusy(false);
  };
  const submitted = async (placed) => {
    setPrepared(null);
    // A sale left resting is not carried out yet: its line (both lines, where it is the two ends of one order) stays.
    if (placed && placed.status !== "awaiting_approval" && !restsAsSale(step)) {
      await api.post(`/stocks/${symbol}/plan/steps/${step.id}`, { status: "done", advisory_id: plan.advisory_id }).catch(failed(t("没有记上")));
    }
    onChanged(placed);
  };
  const sendable = order && order.shares >= 1 && !settled && !orders.length;
  const advanced = Boolean(trading?.standing) && step.how === "rest" && step.advance != null;  // could rest; confirmed in advance first
  // Sent when its price comes, not before - unless the reader has left an order for it with the broker all the same.
  const watched = !settled && !due && (step.how === "watch" || advanced) && !orders.length;
  const now = due || step.how === "now" || (step.how === "rest" && !advanced);  // an order that can leave this minute
  const filed = (step.standing || []).some((row) => row.branch === "due");
  const armed = (step.standing || []).some((row) => row.branch === "due" && row.status === "armed");
  const spared = step.covered?.left_out || 0;  // puts answer for a part of the holding: the stop is for these shares alone
  // Once the stop has spoken the plan buys nothing more, also where the stop waits again under puts (`plan.spoken`).
  const stopped = Boolean(step.stopped) && !settled;
  const inAdvance = !settled && !due && !optioned && step.price != null && (step.advance != null || filed) && html`<${Advance} symbol=${symbol} advisoryId=${plan.advisory_id} reference=${plan.price} target=${step.id} branch="due" template=${step.advance}
    standing=${step.standing} when=${lineAt(step)} stop=${step.kind === "stop"} eventDays=${step.event_days} lineEditor=${lineEditor} reserved=${step.settlement_sellable != null} estimate=${step.settlement_sellable ?? step.action?.shares ?? step.shares} early=${step.early} trading=${trading} inline=${inline && watched} onLater=${onLater} onChanged=${onChanged} />`;
  // In place (`inline`), an order that can leave this minute is checked as it is shown and confirmed with one click.
  const direct = inline && sendable && now && Boolean(trading?.enabled);
  return html`<div class="stack tight">
    ${way}
    ${step.observing && html`<div class="risk"><${Icon} name="alert" /><div>${t("事件止损观察中，已暂停本股自动加仓。")}</div></div>`}
    ${step.kind === "stop" && (step.standing || []).filter((row) => row.status === "armed").map((row) => html`<div key=${row.id} class="small muted">${row.condition}</div>`)}
    ${optioned && !settled && html`<div class="note"><${Icon} name="info" /><div>${due
      ? t("已到价，所选期权策略暂无合约。可改用正股或跳过。")
      : t("按当前持仓和报价，所选期权策略暂无合约。可在“比较两种做法”中改用正股。")}</div></div>`}
    ${stopped && html`<div class="note"><${Icon} name="alert" /><div><b>已触及止损，暂停自动买入。</b>这批股票到价不提醒，也不执行预授权，直至新研判调整止损位。仍可手动挂单。</div></div>`}
    ${step.covered && !step.covered.settling && !settled && (spared
      ? html`<div class="risk"><${Icon} name="shield" /><div>${coveredBy(step.covered)}：这部分跌破止损位的损失由期权承担，止损只对没有被保护的 ${integer(spared)} 股生效。${armed
        ? t("已经预授权的止损到价时只卖出没有被保护的部分，这条预授权随之用掉：保护结束之后其余的还要止损的话，要重新预授权。")
        : inAdvance && !orders.length ? t("为这条止损线预授权的话，到价时只卖出没有被保护的部分。") : ""}</div></div>`
      : step.covered.down_to != null
        ? html`<div class="risk"><${Icon} name="shield" /><div>${coveredBy(step.covered)}：其中有看跌价差，下面卖出的那张行权价 ${money(step.covered.down_to)}，保护只到那里。价格在 ${money(step.covered.down_to)} 以上时，跌破止损位的损失由期权承担，到价也不发止损单；跌到 ${money(step.covered.down_to)} 或以下，止损对 ${integer(step.covered.shares - step.covered.below)} 股重新生效，不等期权到期。${armed
          ? t("已经预授权的止损到那时发出，只卖出那时没有被保护的股票。")
          : t("现在就可以为这条止损线预授权，到那时由系统提交；不预授权的话，到那时只提醒你。")}</div></div>`
        : html`<div class="risk"><${Icon} name="shield" /><div>${coveredBy(step.covered)}：这段时间跌破止损位的损失由期权承担，到价也不发止损单。${armed
        ? t("已经预授权的止损留着：保护到期或平掉之后，价格还在止损位或以下，它才发出；到时只有一部分持仓还被保护的话，它只卖出没有被保护的部分。")
        : t("现在就可以为这条止损线预授权：它在保护期间不执行，保护不在了才生效。不预授权的话，保护不在之后这条线会重新标成“只提醒”。")}</div></div>`)}
    ${spared > 0 && step.covered?.down_to != null && !settled && html`<div class="note"><${Icon} name="alert" /><div>其中有看跌价差，下面卖出的那张行权价 ${money(step.covered.down_to)}，保护只到那里：价格跌到 ${money(step.covered.down_to)} 或以下，止损对另外 ${integer(step.covered.shares - step.covered.below)} 股也重新生效，不等期权到期。</div></div>`}
    ${step.used_up && !settled && html`<div class="note"><${Icon} name="alert" /><div>账户里有 ${step.used_up.contracts} 张看跌期权是价差，下面卖出的那张行权价 ${money(step.used_up.down_to)}，保护只到那里：价格在 ${money(step.used_up.down_to)} 或以下时它们不算保护，止损对它们名下的股票照常生效。</div></div>`}
    ${orders.length > 0 && html`<div class="working"><div class="grow"><b>已挂在券商</b>
      <div class="small muted">${orders.map((row) => t`${SIDE[row.side] || row.side} ${integer(row.shares)} 股 · ${TYPE[row.type] || row.type}`).join(t("；"))}
        ${orders.some((row) => row.paired) ? t("。止盈和止损是同一张单的两头：一头成交，另一头由券商撤销。") : ""}</div>
      ${step.covered && html`<div class="small">${spared
        ? t`券商挂单不识别期权保护，到价按挂单数量卖出。超过 ${integer(spared)} 股将卖出受保护的股票，请调低数量或撤单后改用预授权。`
        : t("券商挂单不识别期权保护，到价仍会卖出。如需保留受保护的股票，请撤单后改用预授权。")}</div>`}</div>
      ${onOrders && html`<button type="button" class="btn small" onClick=${onOrders}>看挂单</button>`}</div>`}
    ${watched && inAdvance}
    ${order && !orders.length && !watched && !direct && html`<${Slip} rows=${orderRows(order)} />`}
    ${partner && !orders.length && !watched && html`<div class="small muted">这条线和“${lineWhen(partner)} · ${stepDoes(partner)}”是同一张单的两头：一头成交，另一头由券商撤销。在哪一条上挂出都一样，只挂一次。</div>`}
    ${!orders.length && !watched && order?.warnings.map((line) => html`<div class="note" key=${line}><${Icon} name="alert" /><div>${line}</div></div>`)}
    ${direct && effects}
    ${direct && html`<${SendInline} key=${step.id} symbol=${symbol} step=${step} order=${order} onSubmitted=${submitted} onDecline=${decline} onDraft=${(draft) => onDraft({ ...step, order: { ...step.order, ...draft } })} />`}
    ${sendable && now && !direct && html`<div class="row wrap">
      ${trading?.enabled
        ? html`<button type="button" class="btn primary" disabled=${busy} onClick=${check}>
            ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="check" size=${14} />`}${due || step.how === "now" ? t("核对并提交") : t("挂到券商")}</button>`
        : html`<button data-try type="button" class="btn primary" onClick=${() => onDraft(step)}><${Icon} name="doc" size=${14} />${inline ? t("编辑或复制订单") : t("放进拟单区")}</button>`}
      ${!inline && trading?.enabled && html`<button data-try type="button" class="ticket-link" onClick=${() => onDraft(step)}>先到拟单区里调整</button>`}
    </div>`}
    ${sendable && now && !trading?.enabled && html`<div class="small muted">${inline ? trading?.reason || t("下单未开启，仅供试算") : trading?.reason
      ? t`看板现在不提交订单：${trading.reason}拟单区里可以复制这张单，拿到券商去下。` : t("看板现在不提交订单。拟单区里可以复制这张单，拿到券商去下。")}</div>`}
    ${!api.history && sendable && !due && step.how === "rest" && trading?.enabled && html`<div class="small muted">${RESTS}</div>`}
    ${watched && !inline && !advanced && html`<details class="ticket-basis"><summary>为什么不现在就挂到券商</summary>
      <div class="stack tight" style="margin-top: 8px">
        <div>${WATCHED}</div>
        ${sendable && html`<div>仍然想现在就挂：按现在的持仓，这张单是 ${SIDE[order.side]} ${integer(order.shares)} 股。挂出之后，别的卖出线到价时要先把它撤掉。</div>
          <div><button data-try type="button" class="btn small" onClick=${() => onDraft(step)}>放进拟单区</button></div>`}
      </div></details>`}
    ${watched && !inline && advanced && sendable && html`<details class="ticket-basis"><summary>或者现在就挂到券商</summary>
      <div class="stack tight" style="margin-top: 8px">
        <div>${resting(order, trading?.overnight)}</div>
        <${Slip} rows=${orderRows(order)} />
        ${partner && html`<div class="small muted">这条线和“${lineWhen(partner)} · ${stepDoes(partner)}”是同一张单的两头：一头成交，另一头由券商撤销。在哪一条上挂出都一样，只挂一次。</div>`}
        ${order.warnings.map((line) => html`<div class="note" key=${line}><${Icon} name="alert" /><div>${line}</div></div>`)}
        <div class="row wrap">
          ${trading?.enabled && html`<button type="button" class="btn small" disabled=${busy} onClick=${check}>
            ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="check" size=${13} />`}挂到券商</button>`}
          <button data-try type="button" class="ticket-link" onClick=${() => onDraft(step)}>先到拟单区里调整</button>
        </div>
      </div></details>`}
    ${!watched && inAdvance && (filed ? inAdvance : !orders.length && trading?.standing && html`<details class="ticket-basis"><summary>${step.kind === "buy"
      ? t("或者预授权：到价时由系统提交，不先占用购买力") : t("或者预授权：到价时由系统提交，不先占住要卖的股票")}</summary>
      <div style="margin-top: 8px">${inAdvance}</div></details>`)}
    ${(step.why || order?.basis.length > 0) && html`<details class="ticket-basis"><summary>为什么是这一步、这个数</summary>
      <ul>${step.why && html`<li><${Cited} text=${step.why} /></li>`}${(order?.basis || []).map((line) => html`<li key=${line}>${line}</li>`)}</ul></details>`}
    ${direct ? html`<div><button data-try type="button" class="ticket-link" onClick=${() => mark("done")}>我已经自己处理了</button></div>`
      : inline && watched && trading?.standing && step.advance ? html`<details class="ticket-basis"><summary data-decide>已自行处理或不再执行这一步</summary>${dealt}</details>` : dealt}
    ${prepared && html`<${Confirm} symbol=${symbol} prepared=${prepared} order=${order} onClose=${() => setPrepared(null)} onSubmitted=${submitted} />`}
  </div>`;
}

/** What selling at the stop comes to at the cost as it stands, and how much of the account that is, where known. */
function lossAtStop(step) {
  const amount = usd(Math.abs(step.loss));
  const share = step.loss_pct_of_equity != null ? plain(Math.abs(step.loss_pct_of_equity), 2) : null;
  if (step.loss === 0) return t("相对买入成本持平");
  if (step.loss < 0) return share != null ? t`按现在的成本，约亏 ${amount}，是账户净值的 ${share}%` : t`按现在的成本，约亏 ${amount}`;
  return share != null ? t`按现在的成本，约赚 ${amount}，是账户净值的 ${share}%` : t`按现在的成本，约赚 ${amount}`;
}

/** A step, opened beside the figure: the condition, what it does, and the order it is. */
function StepPanel({ step, orders, ...rest }) {
  const [tone, word] = lineState(step, orders, false, choiceOf(rest.plan, step));
  const play = step.status === "due" && step.way !== "long_call" ? null : playOf(rest.plan, step);
  return html`<div class="plan-detail">
    <div class="row between wrap"><span class="small muted">${lineIf(step, rest.plan.price)}</span>
      ${word && html`<span class=${`plan-status ${tone === "due" ? "due" : tone === "done" ? "done" : tone === "loose" ? "loose" : ""}`}>${word}</span>`}</div>
    <b style="font-size: 15px">${stepDoes(step, play)}</b>
    ${step.gain != null && html`<div class="small muted">按现在的成本，这一步约赚 ${usd(step.gain)}</div>`}
    ${step.action?.shares > 0 && html`<div class="small muted">${step.action.loss == null ? t("缺少正股成本，无法估算这一步的损益。")
      : t`若这 ${integer(step.action.shares)} 股按止损价成交：${lossAtStop(step.action)}。实际成交价可能不同。`}</div>`}
    <${Act} step=${step} orders=${orders} ...${rest} />
  </div>`;
}

/**
 * Nothing picked: what there is to do this minute. A step whose moment has come is first, each with
 * its order; with none, what is being watched for and what could be left with the broker meanwhile.
 */
function NowPanel({ plan, resting, loose, checking, onPlaceAll, onPick, onDecide, onTogether, items, ...rest }) {
  const steps = planSteps(plan).filter((step) => step.kind !== "checkpoint");
  const due = steps.filter((step) => step.status === "due");
  const lines = priceLines(plan).filter(coming);
  // The lines nothing stands ready for. Where orders may be confirmed in advance, each is offered that;
  // where they may not, those that could rest at the broker are offered that.
  const advanced = Boolean(rest.trading?.standing);
  const restable = advanced ? [] : lines.filter((step) => loose.has(step.id) && step.how === "rest");
  const undecided = new Set(plan.ways?.asked || []);  // their way is asked first: no order in shares is pressed for meanwhile
  const confirmable = advanced ? lines.filter((step) => loose.has(step.id) && !undecided.has(step.id)) : [];
  // How a step is carried out is the reader's choice: what is asked of them, what the analyst advised
  // that cannot be done, and the orders in options their choice has yet to be arranged for. Such an
  // order waits for no price: it is for now, or - confirmed in advance - for when the session is next on.
  const choices = topics(plan);
  const asked = choices.filter((choice) => choice.asked.length > 0);
  const noted = choices.filter((choice) => !choice.asked.length);
  const plays = plan.overlays?.plays || [];
  const arrange = (plan.ways?.arrange || []).map((row) => ({ ...row, play: plays.find((play) => play.key === row.play) })).filter((row) => row.play);
  const [opened, setOpened] = useState(null);  // the holding's protection, to be arranged: it is no line of the graph
  const ahead = Boolean(rest.trading?.standing && rest.trading?.options);
  // Two lines that are one order are offered once, under the line the order's own price stands for.
  const offers = restable.filter((step) => !step.order.steps || step.order.steps[0] === step.id);
  const buys = restable.filter((step) => step.kind === "buy");
  // Where orders are confirmed in advance first, the plan's buys can still be left with the broker in one go.
  const restBuys = advanced ? confirmable.filter((step) => step.kind === "buy" && step.how === "rest") : [];
  const pick = (step) => {
    const other = partnerOf(plan, step);
    const said = other ? t`${lineWhen(step, plan.price)}，或${lineWhen(other, plan.price)} · ${stepDoes(other)}（同一张单）` : `${lineWhen(step, plan.price)} · ${stepDoes(step)}`;
    return html`<button type="button" class="plan-pick" key=${step.id} onClick=${() => onPick(step.id)}>
      <span>${said}</span><${Icon} name="chevron" size=${13} /></button>`;
  };
  const events = plan.graph?.events || [];
  const waiting = events.filter((event) => eventState(event) === "awaited");
  const questions = events.filter((event) => eventState(event) === "due");
  // What the choice of way asks of the reader, and what it has yet to be arranged for: before the lines.
  const ways = html`
    ${asked.map((choice) => html`<div class="way-ask" key=${choice.topic}>
      <div><${Chip} icon="spark">分析师建议用期权<//></div>
      <b>${topicAsks(choice.topic)}</b>
      <div class="small" style="color: var(--ink-2)">${t`${choice.asked.length} 步可选正股或期权。先比较订单、成本和风险。`}</div>
      <div><button type="button" class="btn primary small" onClick=${() => onDecide(choice.topic)}><${Icon} name="layers" size=${13} />比较并决定</button></div>
    </div>`)}
    ${noted.map((choice) => html`<div class="note" key=${choice.topic}><${Icon} name="info" /><div class="stack tight">
      <span>${t`分析师建议${topicBrief(choice.topic)}。当前条件不满足，仍按正股执行。`}</span>
      <span><button type="button" class="ticket-link" onClick=${() => onDecide(choice.topic)}>查看原因与对比</button></span></div></div>`)}
    ${arrange.length > 0 && html`<div class="stack tight">
      <div class="small muted">${ahead
        ? t`按你选的做法，有 ${arrange.length} 张期权单还没有下。期权单不等价位：交易时段内现在核对、确认，或者预授权，开盘后由看板提交一次。`
        : t`按你选的做法，有 ${arrange.length} 张期权单还没有下。期权单不等价位，是现在核对、确认的单。`}</div>
      ${arrange.map(({ step, play }) => (step === "position"
        ? html`<div class="stack tight" key=${play.key}>
            <button type="button" class="plan-pick" aria-expanded=${opened === play.key} onClick=${() => setOpened(opened === play.key ? null : play.key)}>
              <span>${playDoes(play)}</span><${Icon} name="chevron" size=${13} rotate=${opened === play.key ? 90 : 0} /></button>
            ${opened === play.key && html`<${OptionOrder} symbol=${rest.symbol} play=${play} trading=${rest.trading} onChanged=${rest.onChanged} />`}</div>`
        : html`<button type="button" class="plan-pick" key=${play.key} onClick=${() => onPick(step)}>
            <span>${playDoes(play)}</span><${Icon} name="chevron" size=${13} /></button>`))}
    </div>`}`;
  const together = items.length > 1 && html`<div class="stack tight way-together">
    <div><button type="button" class="btn small primary" disabled=${checking} onClick=${onTogether}>
      ${checking ? html`<span class="spinner"></span>` : html`<${Icon} name="layers" size=${13} />`}${t`核对这 ${items.length} 张单，一次预授权`}</button></div>
    <div class="small muted">${asked.length > 0
      ? t("先核对，再由你确认：每一张都会列出来。还等你决定做法的那几步不在里面。")
      : t("先核对，再由你确认：每一张都会列出来，确认之前什么都不会保存。")}</div>
    ${restBuys.length > 1 && rest.trading?.enabled && html`<div class="row wrap" style="gap: 4px 10px">
      <button type="button" class="ticket-link" disabled=${checking} onClick=${() => onPlaceAll(restBuys)}>或者现在就把 ${restBuys.length} 笔买单挂到券商</button>
      <span class="small muted">到价由券商成交，现在就占用购买力。</span></div>`}
  </div>`;
  if (due.length || questions.length) {
    return html`<div class="plan-detail">
      <div class="row between wrap"><b style="font-size: 15px">现在要做的</b><span class="plan-status due">${due.length + questions.length} 步</span></div>
      ${questions.map((event) => html`<button type="button" class="plan-pick" key=${event.id} onClick=${() => onPick(event.id)}>
        <span>${event.what} · ${event.question}</span><${Icon} name="chevron" size=${13} /></button>`)}
      ${due.map((step) => html`<div class="stack tight plan-act" key=${step.id}>
        <div><span class="small muted">${lineWhen(step, plan.price)}：</span><b>${stepDoes(step, step.way === "long_call" ? playOf(plan, step) : null)}</b></div>
        <${Act} step=${step} plan=${plan} orders=${resting.get(step.id) || []} onDecide=${onDecide} ...${rest} /></div>`)}
      ${(asked.length > 0 || noted.length > 0 || arrange.length > 0) && html`<div class="stack tight plan-act">${ways}</div>`}
    </div>`;
  }
  const todo = asked.length > 0 || arrange.length > 0;
  const tracking = lines.length + (plan.price_checks || []).filter(coming).length;
  const allocation = plan.price_checks?.some((row) => row.result?.phase === "ready");
  return html`<div class="plan-detail">
    <div class="row between wrap"><b style="font-size: 15px">${asked.length > 0 ? t("选择执行方式") : arrange.length > 0 ? t("核对期权订单")
      : loose.size ? t("有价位线尚未安排") : allocation ? t("分仓建议待批准") : t("暂无待办")}</b>
      ${!todo && loose.size > 0 && html`<span class="plan-status loose">${loose.size} 条只提醒</span>`}</div>
    ${ways}
    <div class="small" style="color: var(--ink-2); line-height: 1.7">
      ${tracking > 0
        ? (waiting.length > 0 ? t`跟踪 ${tracking} 个价位和 ${waiting.length} 个待定事件，到价后自动核对。` : t`跟踪 ${tracking} 个价位，到价后自动核对。`)
        : waiting.length > 0 ? t`待定事件 ${waiting.length} 件，暂无跟踪价位。` : t("暂无跟踪价位。")}</div>
    ${restable.length > 0 && html`<div class="stack tight">
      <div class="small muted">${restable.length} 条可现在提交挂单</div>
      ${offers.map(pick)}
      ${rest.trading?.enabled && buys.length > 1 && html`<div><button type="button" class="btn small" disabled=${checking} onClick=${() => onPlaceAll(buys)}>
        ${checking ? html`<span class="spinner"></span>` : html`<${Icon} name="layers" size=${13} />`}一次挂出 ${buys.length} 笔买单</button></div>`}
    </div>`}
    ${confirmable.length > 0 && html`<div class="stack tight">
      <div class="small muted">${confirmable.length} 条仅提醒。逐条或批量预授权后，可跨日等待，到价自动提交。盘前盘后是否执行以确认单为准。</div>
      ${confirmable.map(pick)}
    </div>`}
    ${together}
  </div>`;
}

const olderCheck = (text) => /(?:人工|手动)(?:核实|核对|复核|查证|判断|核查)|manual (?:verification|review)/i.test(text || "");

/** Separate the current work from a previous writer's instructions. Keep the full original. */
export function LiveInstructions({ plan, text }) {
  const lines = plan?.price_checks || [];
  const events = (plan?.graph?.events || []).filter((event) => event.awaited && (event.evidence_review || event.followup));
  const checks = lines.filter((line) => ["waiting", "due"].includes(line.status));
  if (!olderCheck(text) || !checks.length && !events.length) return html`<${Cited} text=${text} />`;
  const sale = checks.find((line) => line.result?.phase === "ready");
  const event = events.find((row) => row.proposed_outcome);
  const asked = events.find(asksNow);
  const action = event?.outcomes.find((o) => o.key === event.proposed_outcome);
  const watched = checks.map((line) => `${line.kind === "review_up" ? "≥" : "≤"} ${money(line.price)}`).join(" · ");
  const reading = events.find((row) => row.review?.next_check || row.followup?.next || row.review?.status === "reading");
  return html`<div class="stack tight">
    ${action ? html`<b>${event.what} · ${action.label}</b>
      <div><${Cited} text=${action.review_response || action.then || t("按原计划继续")} /></div>`
    : asked ? html`<b>${asked.what} · ${eventWhen(asked)}</b>`
    : sale ? html`<b>${sale.result.advice}</b>` : html`
      ${reading && html`<div>${reading.what} · ${eventWhen(reading)}</div>`}
      ${watched && html`<div>${t`自动核对价位 · ${watched}`}</div>`}
      ${!reading && !watched && html`<div>${events[0].what} · ${eventWhen(events[0])}</div>`}`}
    <details class="ticket-basis"><summary>原计划说明与操作限制</summary>
      <div><${Cited} text=${text} /></div>
    </details>
  </div>`;
}

export function ReviewInventory({ plan, outcome }) {
  const book = plan?.review_inventory;
  if (!book) return null;
  const amount = (n) => Number(n).toLocaleString("en-US", { maximumFractionDigits: 6 });
  return html`<div class="stack tight small">
    <div class="row wrap between">
      <b>${t`持仓 ${amount(book.held)} 股 · 正股挂单 ${book.orders} 笔 · 看跌期权 ${book.puts} 张`}</b>
      <span class="muted">${dateTime(book.as_of)}</span>
    </div>
    ${book.unresolved ? html`<div>订单回执未明，建议等待回执。</div>`
      : book.settling ? html`<div>${t`有 ${amount(book.settling)} 股待交割，暂缓卖出。`}</div>`
      : book.held > 0 && html`<div class="muted">${t`卖单占用 ${amount(book.committed)} 股 · 备兑占用 ${amount(book.covered_calls)} 股 · 估计可卖 ${amount(book.sellable)} 股`}</div>`}
    ${book.buys?.count > 0 && html`<div>${book.buys.remaining == null
      ? t`有 ${book.buys.count} 笔买单，剩余股数暂时无法确认。`
      : t`${book.buys.count} 笔买单还有 ${amount(book.buys.remaining)} 股未成交。`}</div>`}
    ${book.orders > 0 && html`<div class="muted">更新计划不会撤销券商挂单。</div>`}
    ${!book.unresolved && !book.settling && outcome?.acts?.filter((a) => a.kind === "sell").map((step) => html`<div key=${step.id}>
      ${!book.held ? t("当前没有多头持股，不执行这笔卖出。")
        : step.shares > book.sellable ? t`计划拟卖 ${amount(step.shares)} 股，可卖数量不足，建议等原有占用解除后再定。`
        : step.shares && t`按当前持仓估算 · ${stepDoes(step)}`}
    </div>`)}
  </div>`;
}

/** Approving a recommendation changes the plan, never an order. Bind it to this particular reading. */
export function EventDecision({ event, plan, symbol, onAnswered }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const proposed = event.outcomes.find((o) => o.key === event.proposed_outcome);
  if (!proposed || !event.review?.fingerprint) return null;
  const decide = async (keep) => {
    if (busy) return;
    setBusy(keep ? "keep" : "adopt");
    setError("");
    try {
      const result = await api.post(`/stocks/${symbol}/plan/events/${event.id}`, {
        advisory_id: plan.advisory_id, outcome: proposed.key, review_fingerprint: event.review.fingerprint, keep_plan: keep,
      });
      onAnswered(event, keep ? null : proposed, result.changes);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };
  return html`<div class="stack tight">
    <${ReviewInventory} plan=${plan} outcome=${proposed} />
    ${proposed.adds?.map((text) => html`<div class="small" key=${text}>${t`新增 · ${text}`}</div>`)}
    ${proposed.drops?.map((text) => html`<div class="small" key=${text}>${t`移除 · ${text}`}</div>`)}
    <div class="review-action">
    <button data-try type="button" class="btn primary" data-review="adopt" disabled=${!!busy} onClick=${() => decide(false)}>
      ${busy === "adopt" && html`<span class="spinner"></span>`}按建议更新计划</button>
    <button data-try type="button" class="btn" data-review="keep" disabled=${!!busy} onClick=${() => decide(true)}>
      ${busy === "keep" && html`<span class="spinner"></span>`}维持原计划</button>
    <span class="small muted">只更新计划，订单另行确认。</span>
    ${error && html`<div class="note" role="alert">${error}</div>`}
    </div>
  </div>`;
}

/** The allocation shown here is calculated from live totals. The browser never sends a quantity. */
export function PositionCheck({ symbol, plan, line, trading, onChanged, onDraft, compact = false }) {
  const count = (n) => Number(n).toLocaleString("en-US", { maximumFractionDigits: 6 });
  const [prepared, setPrepared] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const r = line.result;
  useEffect(() => { setError(""); setPrepared(null); }, [plan.advisory_id, line.id, r?.token]);
  const ready = r?.phase === "ready";
  const threshold = `${line.kind === "review_up" ? "≥" : "≤"} ${money(line.price)}`;
  const basis = line.basis === "close" ? t("正式收盘") : t("盘中触及");
  const decided = ["filled", "partial", "partial_end", "submitted", "ended", "dismissed", "original_account", "skipped", "changed", "flat", "blocked_prior", "observed"].includes(r?.phase);
  const act = async (action) => {
    if (busy || !r) return;
    setBusy(action);
    setError("");
    try {
      const reply = await api.post(`/stocks/${symbol}/plan/position-checks/${line.id}`, {
        action, token: r.token, advisory_id: plan.advisory_id,
      });
      if (action === "approve") setPrepared(reply);
      else onChanged(action === "skip" ? { status: "skipped" } : null);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy("");
    }
  };
  const denom = line.denominator === "initial" ? t("首笔减仓前持仓") : t("届时持仓");
  const next = ready && plan.price_checks.filter((other) => other.sell_pct && other.price > line.price)
    .sort((a, b) => a.price - b.price)[0];
  if (!r) return html`<div class="review-line">
    <b>${threshold}</b><span>${basis}</span>
    <span class="muted">${line.sell_pct ? t`核对${denom}的 ${line.sell_pct}%` : t("仅核对，不拟单")}</span>
  </div>`;
  const amounts = ready && [
    [t("本次拟卖"), r.shares], [t("后续档位"), r.remaining - r.core], [t("预计底仓"), r.core],
  ];
  return html`<section class=${`review-panel${ready ? " actionable" : ""}`}>
    <div class="row between wrap small">
      <b>${basis} ${threshold}</b>
      <span class="muted">${r.checked_at ? t`核对于 ${dateTime(r.checked_at)}` : dateTime(r.trigger_at)}</span>
    </div>
    <div role="status" class="review-finding">${r.advice}</div>
    ${amounts && html`<div class="review-split">
      <div class="review-bar" aria-hidden="true">${amounts.map(([name, n]) =>
        html`<span key=${name} style=${`flex:${n}`}></span>`)}</div>
      <div class="review-amounts">${amounts.map(([name, n]) => html`<div key=${name}>
        <span class="muted">${name}</span><b>${count(n)}</b></div>`)}</div>
    </div>`}
    ${r.held != null && html`<div class="small">${t`持有 ${count(r.held)} 股 · 可卖 ${count(r.sellable)} 股`}
      ${ready && html`<span> · ${t`当日限价 ${money(r.limit)}`}</span>`}</div>`}
    ${r.unmatched_puts > 0 && (ready || r.phase === "filled") && html`<div class="note"><${Icon} name="info" />
      <div>${t`成交后有 ${r.unmatched_puts} 张看跌期权没有对应的整手正股，本单不处理期权。`}</div></div>`}
    ${ready && html`<div class="small muted">分仓按计划推算，券商只提供总持仓。批准后先预览订单。</div>`}
    ${error && html`<div class="note" role="alert">${error}</div>`}
    ${!decided && r.phase !== "checking" && html`<div class="review-action">
      ${ready && (trading?.enabled
        ? html`<button data-try type="button" class="btn primary" disabled=${!!busy} onClick=${() => act("approve")}>
            ${busy === "approve" && html`<span class="spinner"></span>`}批准分仓并预览订单</button>`
        : html`<span class="small muted">下单未开启，仅显示建议。</span>`)}
      <button data-try type="button" class="btn small" disabled=${!!busy} onClick=${() => act("refresh")}>
        <${Icon} name="refresh" size=${13} />${busy === "refresh" ? t("核对中") : t("重新核对")}</button>
      ${ready && html`<button data-try type="button" class="ticket-link" disabled=${!!busy} onClick=${() => act("skip")}>跳过本档</button>`}
    </div>`}
    ${onDraft && r.phase === "observed" && line.kind === "review_down" && r.sellable >= 1 && html`<div class="review-action">
      <button data-try type="button" class="btn small" onClick=${onDraft}><${Icon} name="doc" size=${13} />拟一张卖出单</button>
      <span class="small muted">股数由你填写，核对后提交。</span></div>`}
    <details class="ticket-basis"><summary>核对明细</summary>
      <div>${t`触发价 ${money(r.trigger_price)} · ${dateTime(r.trigger_at)}`}</div>
      ${r.price != null && html`<div>${t`核对时报价 ${money(r.price)}`} ${r.as_of && dateTime(r.as_of)}</div>`}
      ${r.bid != null && html`<div>${t`买一价 ${money(r.bid)}，拟卖限价不低于触发价。买一价显著变化时重新核对。`}</div>`}
      ${r.held != null && html`<div>${t`卖单占用 ${count(r.committed)} 股 · 备兑占用 ${count(r.covered_calls)} 股 · 持有看跌 ${r.puts} 张`}
        ${r.put_expiry && html`<span> · ${t`最近到期 ${r.put_expiry}`}</span>`}</div>`}
      ${r.basis_shares != null && html`<div>${t`按${denom} ${count(r.basis_shares)} 股的 ${line.sell_pct}% 向下取整。`}</div>`}
      ${line.legacy ? t("从已保存计划的明确价位识别。") : html`<${Cited} text=${line.why} />`}
    </details>
    ${!compact && next && html`<div class="small muted">
      ${next.result?.phase === "prior" ? t`${money(next.price)} 美元也已触及。` : t`下一档为 ${money(next.price)} 美元。`}
      下一档等本档全部成交后重新计算。跳过本档会暂停后续减仓。</div>`}
    ${prepared && html`<${Confirm} symbol=${symbol} prepared=${prepared} onClose=${() => setPrepared(null)}
      onSubmitted=${(order) => { setPrepared(null); onChanged(order); }} />`}
  </section>`;
}

function QuarterProof({ data }) {
  if (!data?.companies?.length) return null;
  const number = (x) => x.toLocaleString("en-US", { maximumFractionDigits: 6 });
  const pair = (q, field) => `${number(q[field + "_prior"])} → ${number(q[field])}`;
  return html`<div class="review-quarters">
    <div class="muted">${t("SEC 单季数据 · 美元 · 上年同期 → 本期")}</div>
    ${data.companies.map((company) => html`<div key=${company.cik} class="review-company">
      <b>${company.symbol}</b>
      ${company.quarters.map((q) => html`<div key=${q.end} class="stack tight">
        <div class="row wrap between"><b>${q.end} ${q.period}</b>
          ${q.url?.startsWith("https://www.sec.gov/") && html`<a class="ticket-link" href=${q.url}
            target="_blank" rel="noopener noreferrer">${q.form} ↗</a>`}</div>
        ${data.metric === "constituents" ? html`<div>
          ${t("净利润")} ${pair(q, "net_income")}<br/>
          ${t("经营现金流")} ${pair(q, "operating_cash_flow")}<br/>
          ${t("营业利润")} ${pair(q, "operating_income")}
        </div>` : html`<div>
          ${t("营收")} ${q.revenue_prior == null ? number(q.revenue) : pair(q, "revenue")}<br/>
          ${data.metric === "operating_margin" ? t("营业利润率") : t("毛利率")} ${number(q.margin_pct)}%
          ${q.below ? " < " : " ≥ "}${data.threshold}%
        </div>`}
      </div>`)}
    </div>`)}
  </div>`;
}

export function ClosingStop({ row }) {
  const item = row?.closing_stop;
  if (!item) return null;
  const caution = ["hit", "spoken", "missing"].includes(item.status);
  const later = row.checked_at && item.checked_at > row.checked_at;
  return html`<div class="closing-proof small" data-caution=${caution ? "yes" : "no"}>
    <div class="row wrap" style="gap: 2px 8px">
      <b>${later ? t("后续核对 · 收盘止损") : t("收盘止损核对")}</b>
      <span class="muted">${item.source} ${reviewTime(item.checked_at)}</span>
    </div>
    <div>${item.detail}</div>
  </div>`;
}

export function ReviewInfo({ event }) {
  if (event.followup && !event.evidence_review) return html`<div class="review-panel small">
    <b>${event.verdict?.reasoning || t("判断依据不足，暂缓操作。")}</b>
    <div class="muted">${event.followup.next ? t`下次检查 ${reviewTime(event.followup.next)}` : t("本轮核对结束，未改变计划。")}</div>
  </div>`;
  const entry = event.entry_list;
  const entryList = entry && html`<details class="ticket-basis">
      <summary>${t("首笔成交时的基金持仓")} · ${dateTime(entry.filled_at)}</summary>
      ${entry.snapshot ? html`<div>moomoo · ${dateTime(entry.snapshot.as_of)}</div>
        <div>${entry.snapshot.holdings.map((h) => h.code || h.name).join(" · ")}</div>
        <span class="muted">${t("按证券列出，多个类别可能来自同一家公司。")}</span>`
        : t("未取得首笔成交前的名单，不能用当前持仓补录。")}
    </details>`;
  if (!event.evidence_review) return entryList || null;
  const row = event.review;
  const report = row?.review || event.preview;
  const outcome = event.outcomes.find((o) => o.key === report?.verdict?.answer);
  const documents = report?.documents || [];
  const transcript = documents.find((d) => d.third_party && d.kind === "call" && !d.clipped);
  const documentName = {
    call: t("主场实录"), analyst_call: t("会后分析师专场"), translated_call: t("电话会译稿"),
    partial_call: t("电话会节选"), announcement: t("公司新闻稿"), release: t("业绩稿"),
    remarks: t("预备讲稿"), presentation: t("演示材料"), filing: t("申报文件"),
  };
  const gap = report?.gaps?.find((g) => !report.verdict?.reasoning?.includes(g)
    && !(transcript && g.startsWith("IR ")));
  const state = {
    reading: t("正在核对原文"), retry: t("稍后重试"), waiting_evidence: t("等待补充材料"),
    paused: t("复核已暂停"), failed: t("复核未完成，暂缓操作"),
    complete: t("已复核"), expired: t("复核窗口已结束"), superseded: t("已停止复核"),
  }[row?.status] || (asksNow(event) ? eventWhen(event) : event.recurring) || (event.due ? t("已安排复核") : t("等待正式披露"));
  const said = event.asks && !event.verdict?.answer && event.verdict?.reasoning;  // the price that came, or their last answer
  const scheduled = ["waiting_evidence", "paused", "retry"].includes(row?.status);
  const when = scheduled ? row.next_check : row?.checked_at;
  const conclusive = row?.status === "complete" && (event.proposed_outcome || outcome?.happened);
  return html`<div class="review-panel small">
    ${conclusive && outcome && html`<div class="review-finding">${outcome.label} · <${Cited} text=${outcome.review_response || outcome.then || t("按原计划继续")} /></div>`}
    ${report?.declined_at && html`<div class="review-finding">已维持原计划。</div>`}
    <div class="row wrap" style="gap:4px 8px"><b>${state}</b>
      <span class="muted">${row?.issuer || event.issuer} ${row?.fiscal_period || report?.fiscal_period || event.fiscal_period || ""}</span>
      ${when && html`<span class="muted">${scheduled ? t("下次检查") : ""} ${reviewTime(when)}</span>`}
    </div>
    ${said && html`<div>${said}</div>`}
    ${event.observation && !row && html`<div>${event.observation.detail} <span class="muted">${reviewTime(event.observation.at)}</span></div>`}
    ${report?.verdict && html`<div>${report.verdict.reasoning}</div>`}
    <${ClosingStop} row=${row} />
    ${transcript && html`<div class="review-transcript">
      <b>${t`主场问答 · ${transcript.qa_rounds} 轮`}</b>
      <span class="muted">${transcript.day} · ${t("第三方实录")}</span>
      ${transcript.url?.startsWith("https://") && html`<a class="ticket-link" href=${transcript.url}
        target="_blank" rel="noopener noreferrer">${transcript.source} ↗</a>`}
    </div>`}
    ${!conclusive && gap && html`<div class="review-gap">${gap}</div>`}
    ${!conclusive && event.review_sources?.length > 0 && html`<div class="muted">${t`计划查阅 · ${event.review_sources.join(" / ")}`}</div>`}
    ${!conclusive && event.calendar_days?.length > 0 && html`<div class="muted">${t`预计披露日 ${event.calendar_days.join(" / ")}。届时加密查询，以正式原文为准。`}</div>`}
    ${event.preview && !row?.review && html`<span class="muted">${t("材料预查，尚未判定")} · ${reviewTime(event.preview.observed_at)}</span>`}
    ${entryList}
    ${report && html`<details class="ticket-basis">
      <summary>${t("复核依据")}${documents.length ? ` · ${documents.length}` : ""}</summary>
      ${documents.map((d) => html`<div key=${d.ref} class="row wrap" style="gap:2px 6px">
        <b>${d.ref}</b><span>${d.source} ${d.form || ""} ${d.exhibit || d.case || documentName[d.kind] || d.kind}</span>
        ${d.matched_by === "caption_and_order" && html`<span class="muted">${t("按当事方和裁定正文匹配")}</span>`}
        <span class="muted">${d.published_at ? reviewTime(d.published_at) : d.day || d.feed_date || ""} ${d.clipped ? t("节选") : ""}</span>
        ${d.url?.startsWith("https://") && html`<a class="ticket-link" href=${d.url} target="_blank" rel="noopener noreferrer">${d.third_party ? t("第三方实录") : t("查看原文")}</a>`}</div>`)}
      ${report.readings?.gaap && html`<div>GAAP · ${t("毛利率")} ${report.readings.gaap.actual_gaap_margin_pct}% → ${report.readings.gaap.guidance_gaap_margin_mid_pct}% <span style="white-space:nowrap">(${report.readings.gaap.margin_change_pp} ${t("个百分点")})</span></div>`}
      ${report.readings?.market_check?.map((q) => html`<div>${q.source} · ${q.date || reviewTime(q.as_of)} · ${money(q.price)}</div>`)}
      ${report.readings?.release_clock && html`<div>
        ${t("实际财报发布时间")} ${reviewTime(report.readings.release_clock.published_at)}
        · ${t`满 ${report.readings.release_clock.days} 个自然日后按交易日历核对`}
      </div>`}
      ${report.readings?.moving_average && html`<div>
        ${report.readings.moving_average.source} · ${reviewTime(report.readings.moving_average.as_of)} · ${money(report.readings.moving_average.price)}
        <div>${report.readings.moving_average.history} · ${t`前 ${report.readings.moving_average.sessions - 1} 个交易日的复权收盘价与指定分钟股价计算的均线`}
          ${money(report.readings.moving_average.average)} · ${report.readings.moving_average.from} → ${report.readings.moving_average.through}</div>
      </div>`}
      ${report.readings?.conditions?.buy_receipts?.map((r) => html`<div>
        ${t`买单 ${money(r.price)} 美元 · 已成交 ${r.filled} 股`} ${r.observed_at && reviewTime(r.observed_at)}
      </div>`)}
      ${report.readings?.quarter_checks && html`<${QuarterProof} data=${report.readings.quarter_checks} />`}
      ${report.readings?.official_close && !report.readings.market_check && html`<div>${report.readings.official_close.source} · ${report.readings.official_close.date} · ${report.readings.official_close.price}</div>`}
      ${report.readings?.core_mom_pct && html`<div>${t("核心月率")} · ${report.readings.core_mom_pct.actual}%</div>`}
      ${report.readings?.fed_rates_bp?.change != null && html`<div>${t("目标利率区间变动")} · ${report.readings.fed_rates_bp.change} bp</div>`}
      ${report.readings?.flow_cutoff?.checked_at && html`<div>
        <b>${t("到点核对记录")} · ${reviewTime(report.readings.flow_cutoff.checked_at)}</b>
        ${report.readings.flow_cutoff.gaps?.map((gap) => html`<div class="muted">${gap}</div>`)}
        ${report.readings?.fund_flows && html`<div>${t("以下净申赎数据在核对后取得")}</div>`}
      </div>`}
      ${report.readings?.fund_flows?.days?.map((day) => html`<div>${report.readings.fund_flows.source} · ${day.date} · ${day.net_flow} ${t("百万美元")}</div>`)}
      ${report.verdict?.quotations?.map((q) => html`<div>
        <b>${q.ref}${q.speaker && ` · ${q.speaker}`}</b> · ${q.quote}</div>`)}
      ${report.gaps?.map((gap) => html`<div class="muted">${gap}</div>`)}
    </details>`}
    ${!event.proposed_outcome && !event.ended && html`<span class="muted">${scheduled && row.next_check
      ? t("系统会继续查证，暂时无需操作。") : event.asks ? t("到价只提醒你决定，系统不会替你下单。") : t("这次复核不会提交订单。")}</span>`}
  </div>`;
}

/** The server binds a cross-stock event to the named issuer, never to the affected stock's filing. */
export const announceable = (event) => Boolean(event.awaited && !event.asks && !event.unwatched && !event.by_indicator && !event.advisory && !event.verdict?.answer && !event.verdict?.held &&
  event.outcomes.length >= 2 && event.outcomes.length <= 3 &&
  event.outcomes.every((row) => ["a", "b", "c"].includes(row.key) && row.label?.trim() && (row.evidence || row.then)?.trim()) &&
  !["due", "done", "skipped"].includes(event.status));

/** What the plan says tells the outcomes apart, open where the price that came is only a part of it. */
export const Conditions = ({ event }) => html`<details class="ticket-basis" open=${event.partial}><summary>计划写的判断条件</summary>
  ${event.when && html`<div>${event.when}</div>`}
  ${event.outcomes.filter((row) => row.evidence).map((row) => html`<div key=${row.ref}><b>${row.label}</b> · <${Cited} text=${row.evidence} /></div>`)}</details>`;

/** The sale the reader has to check and send once they choose an outcome, or why there is none. */
export function Follows({ outcome: { exit, unsold } }) {
  if (!exit) return unsold ? html`<div class="small muted">${unsold}</div>` : null;
  return html`<div class="small muted">${exit.shares && exit.limit_price != null
    ? t`选定后带出卖出单：限价 ${money(exit.limit_price)}，${integer(exit.shares)} 股，由你核对后提交。`
    : t("选定后带出卖出单，由你补全并核对后提交。")}</div>`;
}

/**
 * An event or one of its outcomes, opened: what is asked and when; for an outcome, what it calls for -
 * one order at once, lines that come into force, or nothing - and the two things the reader can do
 * about it here: say that this is how it turned out, and confirm its order in advance.
 */
function EventPanel({ symbol, plan, picked, resting, trading, onDraft, onOrders, onChanged, onDecide }) {
  const [busy, setBusy] = useState(false);
  const { event, outcome } = pickedOn(plan.graph, picked);
  const step = plan.checkpoints.find((point) => point.id === event.id);  // the event as a live step, while it is awaited
  const state = eventState(event);
  const settledAs = (key, changes) => {
    onChanged();
    if (!key) return;
    offerAgain(symbol, plan.advisory_id, event.id);
    openLongCard({ symbol, planId: plan.advisory_id, answered: { event: event.id, key, changes } });
  };
  const say = async (key) => {
    setBusy(true);
    await api.post(`/stocks/${symbol}/plan/events/${event.id}`, {
      outcome: key, advisory_id: plan.advisory_id, expected_status: key && ["waiting", "due"].includes(event.status) ? event.status : undefined,
    }).then((result) => settledAs(key, result.changes), failed(t("没有记上")));
    setBusy(false);
  };
  const verdict = event.verdict?.answer ? event.verdict : null;
  const concluded = verdict && event.outcomes.find((row) => row.key === verdict.answer);

  const draftOnAnnouncement = announceable(event) && html`<button type="button" class="btn small" aria-controls="event-watch"
    onClick=${() => window.dispatchEvent(new CustomEvent("qp:open-event-watch", { detail: { symbol, id: event.id } }))}>起草事件狙击订单</button>`;
  if (outcome) {
    const live = (row) => planSteps(plan).find((candidate) => candidate.id === row.id) || row;  // as the plan has it now, once it has happened
    const quiet = outcome.acts.length + outcome.lines.length + outcome.drops.length === 0;
    const choosing = event.asks && event.awaited && outcome.open && !outcome.happened;
    const toSale = () => {
      offerAgain(symbol, plan.advisory_id, event.id);
      openLongCard({ symbol, planId: plan.advisory_id, focus: itemKey("exit", event.id) });
    };
    return html`<div class="plan-detail">
      <div class="small muted">如果“${event.what}”（${eventWhen(event)}）的结果是</div>
      <div class="row between wrap"><b style="font-size: 15px">${outcome.label}</b>
        ${outcome.probability != null && html`<span class="small muted">${priceAfter(outcome)
          ? t`研判时估计 ${outcome.probability}% · 之后一周股价预计 ${priceAfter(outcome)}` : t`研判时估计 ${outcome.probability}%`}</span>`}</div>
      ${choosing && html`<div class="small"><${Cited} text=${event.question} /></div>
        ${asksNow(event) && html`<div class="small">${event.verdict?.reasoning}</div>`}`}
      ${outcome.then && html`<div style="line-height: 1.6"><${Cited} text=${outcome.then} /></div>`}
      ${outcome.acts.map((act) => html`<div class="stack tight plan-act" key=${act.id}>
        <div><span class="small muted">${act.kind === "sell" && plan.holding === "flat" ? t("持有正股时：") : outcome.happened ? t("现在要做的：") : t("到时立刻要做的：")}</span><b>${stepDoes(act)}</b></div>
        ${act.kind === "sell" && plan.holding === "flat" ? html`<div class="small muted">当前没有多头持股，不执行这笔卖出。</div>` : outcome.happened
          ? html`<${Act} symbol=${symbol} step=${live(act)} plan=${plan} orders=${[]} trading=${trading} onDraft=${onDraft} onOrders=${onOrders} onChanged=${onChanged} onDecide=${onDecide} />`
          : html`${act.why && html`<div class="small" style="color: var(--ink-2)"><${Cited} text=${act.why} /></div>`}
            ${step && outcome.open && (event.advisory
              ? html`<div class="small muted">这件事按趋势类指标判断，只用来提醒你：不能为它的结果预授权订单，到时由你确认后下单。</div>`
              : event.route && !["indicator", "model"].includes(event.route) && !step.standing?.some((row) => row.branch === outcome.key && standingOpen(row))
                ? html`<div class="small muted">${event.evidence_review ? t("这项复核只提供判断和依据，不会触发预授权。") : event.route === "review" ? t("模型可以核对消息。当前设置下，模型的判断不能触发订单，还需要你确认。")
                  : t("当前设置保留由你决定的方式，操作前请先查看计划建议。")}</div>`
              : html`<${Advance} symbol=${symbol} advisoryId=${plan.advisory_id} reference=${plan.price} target=${event.id} branch=${outcome.key} template=${act.advance}
                standing=${step.standing} when=${t`结果是“${outcome.label}”时`} estimate=${act.shares} trading=${trading} onChanged=${onChanged} />`)}`}
      </div>`)}
      ${outcome.lines.length > 0 && html`<div><div class="label small">${outcome.happened ? t("已经生效的价位线") : t("这个结果出现后生效的价位线")}</div>
        <ul class="plan-outcome">${outcome.lines.map((row) => html`<li key=${row.id}>${lineIf(row)}：${stepDoes(row)}</li>`)}</ul>
        ${!outcome.happened && html`<div class="small muted">结果出现之后，它们会出现在图上“现在”的下面，每一条都是一张可以直接提交的单。</div>`}</div>`}
      ${outcome.drops.length > 0 && html`<div><div class="label small">这个结果出现后撤下</div>
        <ul class="plan-outcome">${outcome.drops.map((line) => html`<li key=${line}>${line}</li>`)}</ul></div>`}
      ${choosing && html`<${Follows} outcome=${outcome} /><${Conditions} event=${event} />`}
      ${quiet && !outcome.sells && (outcome.open || outcome.happened) && html`<div class="small muted">这个结果不需要动作：按原来的计划继续。</div>`}
      ${outcome.happened && verdict && html`<div class="small" style="color: var(--ink-2)">${event.asks ? html`<b>你已选定</b>` : html`<b>已经发生</b>（${verdict.by}的判断）`}${verdict.reasoning || ""}</div>`}
      ${outcome.happened && outcome.exit && html`<div><button type="button" class="btn primary small" onClick=${toSale}>核对卖出单</button></div>`}
      ${!outcome.open && !outcome.happened && html`<div class="small muted">${event.ended ? t("计划里的结束条件已出现，不再询问这个价位。")
        : event.asks ? t("你选了另一个结果。想改选，先撤回那个结果。") : t("这条路已经走不到了。")}</div>`}
      <div class="row wrap">
        ${event.awaited && !outcome.happened && html`<button data-try type="button" class="btn small" disabled=${busy} onClick=${() => say(outcome.key)}>
          <${Icon} name="check" size=${13} />${event.asks ? t("选定这个结果") : event.evidence_review || event.followup ? t("手动更正为此结果") : t("结果就是这个")}</button>`}
        ${draftOnAnnouncement}
        ${outcome.happened && html`<button data-try type="button" class="btn small" disabled=${busy} onClick=${() => say(null)}>撤回这个结果</button>`}
      </div>
      ${event.awaited && !outcome.happened && html`<div class="small muted">选定结果会更新计划，并使该事件尚未提交的预授权失效。需要下单时，再由你确认。</div>`}
    </div>`;
  }
  const judged = event.verdict?.held ? t("你已撤回结果。请在本计划中手动确认这件事。")
    : event.unwatched ? UNWATCHED
    : !event.due ? t("日期待定，相关消息到达后系统会对照计划。")
    : event.advisory && !event.by_indicator ? t("趋势条件缺少明确阈值或唯一结果，暂缓操作。模型不会代猜，也不会触发预授权。")
    : event.advisory ? t("到点由指标直接判断。这是趋势类指标（相对均线、大盘、行业或同行）：只把结论和计划里的做法告诉你，不触发预授权，订单由你到时确认。")
    : event.by_indicator ? t("到点由指标直接判断。")
    : event.route === "manual" ? t("当前设置保留由你决定的方式，操作前请先查看计划建议。")
    : t("系统到点判断结果并列出建议。你可以在“计划与节点”调整处理方式。");
  return html`<div class="plan-detail">
    <div class="row between wrap"><b style="font-size: 15px">${event.what}</b><span class=${`plan-status ${state === "due" ? "due" : event.unwatched ? "loose" : ""}`}>${eventStands(event)}</span></div>
    <div class="small muted">${eventWhen(event)}${event.due && event.when && !(event.evidence_review && olderCheck(event.when)) ? ` · ${event.when}` : ""}</div>
    ${event.evidence_review && olderCheck(event.when) && html`<details class="ticket-basis"><summary>原计划的核对条件</summary><div>${event.when}</div></details>`}
    <div style="line-height: 1.6"><${Cited} text=${event.question} /></div>
    <${ReviewInfo} event=${event} />
    <${EventDecision} event=${event} plan=${plan} symbol=${symbol} onAnswered=${(_, selected, changes) => settledAs(selected?.key, changes)} />
    ${event.asks && event.awaited && html`<${Conditions} event=${event} />`}
    <ul class="plan-outcome">${event.outcomes.map((row) => html`<li key=${row.ref}><b>${row.label}</b>${row.probability == null ? ""
      : priceAfter(row) ? t`（${row.probability}%，股价预计 ${priceAfter(row)}）` : t`（${row.probability}%）`}：<${Cited} text=${row.then || t("按原计划继续")} /></li>`)}</ul>
    ${verdict && !verdict.held && !event.followup && !event.evidence_review && html`<div class="small" style="color: var(--ink-2)"><b>结论：${concluded?.label || t("系统判断不了")}</b>（${verdict.by}）${verdict.reasoning || ""}</div>`}
    ${state !== "closed" && state !== "resolved" && !event.evidence_review && !event.followup && html`<div class="small muted">${judged}</div>`}
    ${state === "resolved" && html`<div class="small muted">结论不对的话，点图上实际出现的那个结果改过来。</div>`}
    ${draftOnAnnouncement && html`<div>${draftOnAnnouncement}</div>`}
    <div class="small muted">点图上的一个结果，看它对应的操作。</div>
  </div>`;
}

/**
 * The graph and its order dialogs share one set of quantities. Replacing this component on a size
 * change also discards outstanding previews for the old quantities.
 */
function PlanActions({ symbol, plan, trading, working, onDraft, onOrders, onChanged, picked, onPick, onDecide, onTogether, items, preparing }) {
  const [together, setTogether] = useState(null);  // the plan's buy orders, checked and awaiting one confirmation
  const [checking, setChecking] = useState(false);
  const graph = plan.graph;
  const resting = useMemo(() => restingFor(plan, working).byStep, [plan, working]);
  const loose = useMemo(() => looseLines(plan, resting, trading), [plan, resting, trading?.standing]);
  const step = planSteps(plan).find((row) => row.id === picked && row.kind !== "checkpoint");
  const onGraph = pickedOn(graph, picked).event;
  useEffect(() => { if (picked && !step && !onGraph) onPick(null); }, [picked, Boolean(step), Boolean(onGraph)]);
  // Moving a line between the graph and its side panel remounts the editor.
  // Carry the draft across that move, never the confirmation or another line's edits.
  const [lineDraft, setLineDraft] = useState(null);
  useEffect(() => { setLineDraft(null); }, [picked, trading?.standing, JSON.stringify(step?.advance)]);
  const narrow = useNarrow();  // no room beside the graph: what is picked opens right under it
  const placeAll = async (buys) => {
    setChecking(true);
    const tickets = buys.map(({ order }) => ({ side: order.side, type: order.type, shares: order.shares,
      limit_price: order.limit_price, stop_loss: order.stop_loss, time_in_force: order.time_in_force }));
    await api.post(`/stocks/${symbol}/plan/orders/confirmation`, { tickets }).then(
      (prepared) => setTogether({ prepared, steps: buys.map((entry) => entry.id) }), failed(t("这几笔订单没有通过核对")));
    setChecking(false);
  };
  const shared = { symbol, plan, trading, onDraft, onOrders, onChanged, onDecide };
  // On a phone what is picked opens inside the graph. With nothing picked and nothing asked of the reader,
  // the panel follows the graph, so that the outcomes come first.
  const after = narrow && !step && !onGraph && !toDecide(symbol, plan).length;
  const empty = !priceLines(plan).length && !atOnce(plan).length && !graph?.events.length;
  const opened = step ? html`<${StepPanel} step=${step} lineEditor=${[lineDraft, setLineDraft]} orders=${resting.get(step.id) || []} ...${shared} />`
    : onGraph ? html`<${EventPanel} picked=${picked} resting=${resting} ...${shared} />`
    : html`<${NowPanel} resting=${resting} loose=${loose} checking=${checking || preparing} onPlaceAll=${placeAll} onPick=${onPick}
        onTogether=${onTogether} items=${items} ...${shared} />`;

  if (empty && plan.short_shares > 0) return html`<div class="muted">${nowLine(plan)}</div>`;
  if (empty && plan.holding === "flat") return html`<div class="muted">当前空仓，没有待执行的计划步骤。</div>`;
  if (empty) {
    return html`<div class="muted">${plan.stance === "watch" ? t("这份计划眼下没有需要动手的步骤：先观望，等研判里说的条件出现。")
      : t("这份计划眼下没有需要动手的步骤：按上面的建议继续持有即可。")}</div>`;
  }
  return html`<div class=${`plan-ahead-grid ${narrow ? "" : "open"}`}>
    <${PlanGraph} plan=${plan} now=${nowLine(plan)} resting=${resting} loose=${loose} picked=${picked} onPick=${onPick}
      detail=${narrow && !after ? opened : null} />
    ${(!narrow || after) && opened}
  </div>
  ${together && html`<${PlanOrdersConfirm} symbol=${symbol} prepared=${together.prepared} steps=${together.steps}
    onClose=${() => setTogether(null)} onDone=${() => { setTogether(null); onChanged(); }} />`}`;
}

const PLAN_MULTIPLIERS = [1, 2, 5, 10];
const MAX_LOTS = 100;  // as many whole lots as one plan may be brought to (plan.MAX_LOTS)
// The whole lots offered once the plan is carried out with options: the fewest that take it past the
// rule's size, and a few more.
const lotSteps = (first) => [...new Set([first, first + 1, first + 2, first * 2])].filter((lots) => lots <= MAX_LOTS);

function PlanSizing({ symbol, written, plan, amount, onAmount, sizing, onMultiplier, onRetry }) {
  const [custom, setCustom] = useState("");
  const budget = written.budget;
  const multiplier = budget.multiplier ?? 1;
  const target = budget.target_shares || 0;
  const lots = budget.lots ?? 0;  // the position brought to whole lots, at the reader's own wish
  const lot = budget.lot;  // what the next whole lot above the rule's size would take
  // Carried out with options, the plan is counted in whole lots: a contract stands for a hundred shares.
  const byLots = lots > 0;
  const first = lots || lot?.lots || 0;
  const busy = Boolean(sizing && sizing.phase !== "failed");
  const pending = plan.entries.filter((entry) => coming(entry) && (!target || !written.reserved_steps?.includes(entry.id)));
  const known = pending.every((entry) => entry.shares != null && entry.value != null);
  const shares = known ? sum(pending.map((entry) => entry.shares)) : null;
  const deployed = known ? sum(pending.map((entry) => entry.value)) : null;
  const value = Number(custom);
  const valid = Number.isSafeInteger(value) && value >= 1 && (!byLots || value <= MAX_LOTS);
  const apply = async (factor, whole = 0, shares = 0) => {
    if (await onMultiplier(factor, amount != null, whole, shares)) {
      onAmount(null);
      setCustom("");
    }
  };
  const exposure = lot?.position_pct == null ? "" : budget.cap_pct != null && lot.position_pct > budget.cap_pct
    ? t`买齐后约占净值 ${lot.position_pct}%，超过规则给的单只仓位上限 ${budget.cap_pct}%。`
    : t`买齐后约占净值 ${lot.position_pct}%。`;
  return html`<div class="plan-budget">
    <div class="row wrap plan-multiplier">
      <b>执行方式</b>
      <div class="row plan-multiplier-presets" role="group" aria-label="执行方式">
        <button type="button" data-size-by="stock" class=${`btn small${byLots ? "" : " primary"}`} aria-pressed=${!byLots} disabled=${busy}
          onClick=${() => byLots && apply(1)}>${target ? t("正股，按股数") : t("正股，按倍数")}</button>
        <button type="button" data-size-by="lots" class=${`btn small${byLots ? " primary" : ""}`} aria-pressed=${byLots} disabled=${busy || !first}
          title=${first ? "" : t("现价或账户净值暂缺，算不出整手")} onClick=${() => !byLots && apply(1, first)}>期权，按手</button>
      </div>
    </div>
    <div class="row wrap plan-multiplier">
      <b>${byLots ? t("计划手数") : t("计划倍数")}</b>
      <div class="row plan-multiplier-presets" role="group" aria-label=${byLots ? t("计划手数") : t("计划倍数")}>
        ${byLots ? lotSteps(first).map((count) => {
          const active = amount == null && count === lots;
          return html`<button type="button" key=${count} class=${`btn small${active ? " primary" : ""}`}
            aria-pressed=${active} disabled=${busy} onClick=${() => apply(1, count)}>${t`${count} 手`}</button>`;
        }) : PLAN_MULTIPLIERS.map((factor) => {
          const active = amount == null && !target && factor === multiplier;
          return html`<button type="button" key=${factor} data-factor=${factor} class=${`btn small${active ? " primary" : ""}`}
            aria-pressed=${active} disabled=${busy} onClick=${() => apply(factor)}>${factor} 倍</button>`;
        })}
      </div>
      <form class="row plan-multiplier-custom" onSubmit=${(event) => { event.preventDefault(); if (valid && !busy) apply(byLots ? 1 : value, byLots ? value : 0); }}>
        <label class="ticket-input"><input type="number" min="1" step="1" max=${byLots ? MAX_LOTS : Number.MAX_SAFE_INTEGER} inputmode="numeric"
          aria-label=${byLots ? t("自定义手数") : t("自定义倍数")} placeholder=${t("自定义")} value=${custom} disabled=${busy}
          onInput=${(event) => setCustom(event.currentTarget.value)} /></label>
        <button type="submit" class="btn small" disabled=${busy || !valid}>应用</button>
      </form>
    </div>
    ${pending.length > 0 && !byLots && html`<${TargetSize}
      key=${JSON.stringify([written.advisory_id, target, multiplier, written.reserved_shares, budget.held_shares])}
      symbol=${symbol} plan=${written} busy=${busy} apply=${apply} />`}
    ${pending.length > 0 && html`<div class="row wrap plan-quantities" aria-live="polite">
      <span>${amount != null ? t("按手填金额") : target ? t`目标持股 ${integer(target)} 股` : lots ? t`凑成 ${lots} 手` : t`${multiplier} 倍`} · 计划买入 ${html`<b>${shares == null ? t("股数待定") : t`${integer(shares)} 股`}</b>`}</span>
      ${deployed != null && html`<span>预计投入 ${html`<b>${usd(deployed)}</b>`}</span>`}
      ${amount == null && multiplier !== 1 && budget.base_buy_shares != null && html`<span>放大前 ${integer(budget.base_buy_shares)} 股</span>`}
    </div>`}
    ${lot && !lots && html`<div class="small muted">
      ${t`如改按 ${lot.lots} 手（${integer(lot.lots * 100)} 股）计算，还需买入 ${integer(lot.buy_shares)} 股，约 ${usd(lot.value)}。`} ${exposure}
      <details class="plan-more"><summary>为什么按手计算？</summary>
        一张期权合约对应 100 股。选“期权，按手”后，可查看保护、备兑和替代挂单的期权方案。
      </details>
    </div>`}
    ${lots > 0 && html`<div class="small muted">${t`当前按 ${lots} 手计算。`} ${exposure}
      ${t("止损损失见计划图。选“正股，按倍数”可恢复规则仓位。")}</div>`}
    ${written.committed_buys?.length > 0 && html`<div class="small muted">已有挂单和预授权按原确认数量执行，点对应价位可查看。</div>`}
    ${custom && !valid && html`<div class="small muted">${byLots ? t`请输入 1 到 ${MAX_LOTS} 之间的整数手数。` : t("请输入大于等于 1 的整数倍数。")}</div>`}
    ${sizing?.phase === "failed" && html`<div class="note" role="alert">${sizing.message}</div>`}
    ${busy && html`<div class="small" role="status">${sizing.phase === "retry"
      ? html`股数暂时无法核实。<button type="button" class="ticket-link" onClick=${onRetry}>重新读取计划</button>`
      : sizing.message || t("正在更新计划股数…")}</div>`}
    ${budget.unsafe_size && html`<div class="note" role="alert">当前股数超出可计算范围，请调低倍数。</div>`}
    ${budget.risk?.over && html`<div class="note" role="status"><${Icon} name="alert" /><div>${overBudget(budget.risk)}</div></div>`}
    ${plan.entries.length > 0 && html`<details class="plan-more"><summary>按金额试算</summary>
      <div class="stack tight">
        <label class="row wrap"><span>剩余买入预算</span>
          <span class="ticket-input plan-manual-amount"><input type="number" min="0" step="any" inputmode="decimal"
            value=${amount ?? (budget.deploying != null ? Math.round(budget.deploying) : "")} placeholder="金额（美元）" disabled=${busy}
            onInput=${(event) => { const value = event.currentTarget.valueAsNumber; onAmount(Number.isFinite(value) ? Math.max(0, value) : null); }} />
            <span class="aside">美元</span></span></label>
        ${amount != null && html`<div><button type="button" class="ticket-link" disabled=${busy} onClick=${() => apply(multiplier, lots, target)}>${target ? t`恢复 ${integer(target)} 股目标` : lots ? t`恢复凑成 ${lots} 手的计划` : t`恢复 ${multiplier} 倍计划`}</button></div>`}
        <div class="small muted">${budget.target_value == null
          ? t("账户净值暂缺，可填写预算估算各档股数。")
          : t`1 倍仓位按净值 ${usd(budget.equity)} × 单只仓位上限 ${budget.cap_pct}% ×（主观把握分 ${budget.conviction} ÷ 100）计算。${budget.held_value > 0 ? t`当前持有 ${usd(budget.held_value)}。` : ""}`}${budget.target_value != null && multiplier !== 1
          ? t("倍数放大的是金额：每一批的金额乘以倍数，再按它自己的价位取整股。") : ""}</div>
        ${budget.to_buy === 0 && budget.held_value > 0 && amount == null && html`<div class="small muted">现有持仓已达到计划仓位。可以填入追加预算，查看各档股数。</div>`}
      </div></details>`}
  </div>`;
}

/** Broker orders and earlier authorizations have a record separate from the current plan. */
function FlatExitRecords({ plan, working, unsettled, symbol, onOrders, onChanged }) {
  const rows = (plan.unheld || []).flatMap((line) => (line.standing || []).map((row) => ({ ...row, condition: row.condition || line.label })));
  const brokerSales = (working || []).some((row) => row.side === "sell" || row.legs?.some((leg) => leg.side === "sell"));
  return html`${(brokerSales || unsettled?.length > 0) && html`<div class="working"><span class="grow">${brokerSales
    ? t("券商仍有卖出委托或附带的卖出单。") : t("有委托仍在等待券商回执。")}</span>
    <button type="button" class="btn small" onClick=${onOrders}>看挂单</button></div>`}
    ${rows.length > 0 && html`<details class="plan-more"><summary>卖出预授权记录</summary>
      ${rows.map((row) => html`<div class="stack tight" key=${row.id}><span class="small muted">${row.condition}</span>
        <${StandingRow} symbol=${symbol} row=${row} onChanged=${onChanged} /></div>`)}</details>`}`;
}


export function SettlementCheck({ symbol, plan, onChanged }) {
  return plan.settling && html`<div class="note" role="status"><${Icon} name="clock" /><div class="stack tight">
      <b>看跌期权交割待核实</b>
      <div>${t`${plan.settling.day} 到期的看跌期权涉及当前持仓中的 ${integer(plan.settling.shares)} 股。在券商确认交割之前，计划止损不卖这部分。`}</div>
      <div>${plan.settlement_tracking
        ? t("系统在查交割记录和剩余股数，确认后自动解除相应预留。建议先等回执。")
        : t("当前券商不提供自动交割查询。建议保留预留，直到有明确的交割凭证。")}</div>
      ${plan.settling.token && html`<details class="ticket-basis"><summary>已有交割凭证</summary>
        <button type="button" class="btn small" onClick=${async () => {
        if (confirm(t("请先在券商核对这批期权已全部结算且剩余正股数量已更新。确认后会解除这些股票的交割预留，已预授权的订单可能恢复执行。继续吗？"))) {
          await api.post(`/stocks/${symbol}/plan/settlement`, {token: plan.settling.token}).then(onChanged, failed(t("交割记录已变化，请刷新后重新核对。")));
        }
      }}>已在券商核实交割</button></details>`}
    </div></div>`;
}

/**
 * What waits for the reader now: a check of a price ready to approve, an event whose time has come or
 * whose outcome is proposed, a sale they decided on and have not sent or put off, a step that is due, a
 * way of carrying out a step still to choose, and an option order they chose and have not placed. `pick`
 * is what the graph opens for it, `topic` the choice.
 */
function toDecide(symbol, plan) {
  const arrange = (plan.ways?.arrange || []).length, left = leftForLater(symbol, plan.advisory_id);
  return [
    ...(plan.price_checks || []).filter((line) => coming(line) && line.result?.phase === "ready")
      .map((line) => ({ key: `check-${line.id}`, state: t("待批准"), label: line.result.advice || line.label, check: true })),
    ...inOrder(plan.graph?.events || []).filter((event) => eventState(event) === "due" || (event.awaited && event.proposed_outcome))
      .map((event) => ({ key: event.id, state: event.proposed_outcome ? t("待批准") : t("待决定"), label: event.what, pick: event.id })),
    ...inOrder(plan.graph?.events || []).filter((event) => !left.has(putOff(event.id, event.answered_at)))
      .flatMap((event) => event.outcomes.filter((outcome) => outcome.happened && outcome.exit)
        .map((outcome) => ({ key: `exit-${event.id}`, state: t("待下单"), label: t`按你的决定卖出 · ${event.what}`, pick: outcome.ref }))),
    ...planSteps(plan).filter((step) => step.kind !== "checkpoint" && step.status === "due")
      .map((step) => ({ key: step.id, state: step.price == null ? t("该处理了") : t("到价了"), label: stepDoes(step), pick: step.id })),
    ...topics(plan).filter((choice) => choice.asked.length > 0)
      .map((choice) => ({ key: `way-${choice.topic}`, state: t("待你选做法"), label: topicAsks(choice.topic), topic: choice.topic })),
    ...(arrange ? [{ key: "arrange", state: t("期权单待下"), label: t`${arrange} 张期权单还没有下`, pick: null }] : []),
  ];
}

/**
 * The prices waited for, as the service judges them (`brief.watching`: a tranche an option order stands for
 * is not among them, and a stop under a spread waits at the lower strike). A public edition from before
 * the service said so is read off its lines.
 */
const watched = (plan) => plan.brief?.watching || [...priceLines(plan), ...(plan.price_checks || [])]
  .filter((line) => coming(line) && line.status !== "due" && line.price != null && !line.stopped && !line.in_options)
  .map((line) => (line.kind === "stop" && line.covered && !line.covered.left_out && line.covered.down_to != null ? { ...line, price: line.covered.down_to } : line));

/** The next thing the plan waits for, in a sentence: an event and its day, or else the nearest price. */
function waitsFor(plan) {
  const lines = watched(plan);
  const event = inOrder(plan.graph?.events || []).find((row) => eventState(row) === "awaited" && !row.proposed_outcome);
  if (event) {
    const when = eventDay(event);
    return lines.length ? t`${event.what}（${when}）。同时盯着 ${lines.length} 个价位。` : t`${event.what}（${when}）。`;
  }
  if (!lines.length) return t("没有在等的事件，也没有盯着的价位。");
  const next = plan.price == null ? lines[0] : lines.reduce((best, line) => (Math.abs(line.price - plan.price) < Math.abs(best.price - plan.price) ? line : best));
  const said = next.kind === "review_up" ? t`涨到 ${money(next.price)}` : next.kind === "review_down" ? t`跌到 ${money(next.price)}` : lineWhen(next, plan.price);
  return lines.length > 1 ? t`${said}。这是最近的一个价位，一共盯着 ${lines.length} 个。` : t`${said}。`;
}

/** An estimated loss, with how much of the account it is where the account's worth is known. */
const lossOf = ({ loss, loss_pct_of_equity: pct }) => (pct == null
  ? t`约亏 ${usd(-loss)}（没读到账户净值，算不出占比）` : t`约亏 ${usd(-loss)}，占账户净值的 ${plain(Math.abs(pct), 2)}%`);

/**
 * What falling to the stop costs, each figure with what it is counted from: the cost of the shares it
 * would sell, the price now, and the plan's own prices for what is still to be bought. The service works out
 * the price the stop comes into effect at, the shares and both losses (`brief.stop`). What is not known is
 * said and never filled in. A list, each a sentence.
 */
function atTheStop(plan) {
  const gap = t("跳空低开时可能亏得更多。");
  if (plan.short_shares > 0) return [t("你持有的是空头，这份计划的止损只管多头持股。")];
  if (plan.holding === "flat") {
    const barrier = plan.invalidation;
    if (!barrier) return plan.entries.some(coming) ? [t("你还没有持仓。这份计划没有止损，买入后会亏多少无法估算。")] : [t("你还没有持仓，没有股票需要止损。")];
    const level = lineWhen({ ...barrier, kind: "stop" });
    const loss = barrier.projected?.loss;
    if (loss == null) return [t`你还没有持仓。止损线是${level}，缺少账户净值或股数，算不出会亏多少美元。`];
    return loss < 0 ? [t`你还没有持仓。如果按计划价位买齐，之后${level}，${lossOf(barrier.projected)}。`, gap] : [t`你还没有持仓。如果按计划价位买齐，之后${level}，预计不亏。`, gap];
  }
  const stop = plan.stop;
  if (!stop) return [t("这份计划没有止损，继续下跌会亏多少无法估算。")];
  if (!coming(stop)) return [t("止损这一步已经处理过了。")];
  if (plan.holding !== "held") return [t`止损线是${lineWhen(stop)}。没有你的持仓数据，算不出会亏多少美元。`];
  const now = plan.brief?.stop, level = lineWhen({ ...stop, price: now?.price ?? stop.price });
  if (!(now?.shares > 0)) return [t`止损线是${level}。${stepDoes(stop)}。`];
  const { from_cost: cost, from_now: ahead } = now;
  const filled = stop.projected_stock_only;
  return [
    now.protected_to != null && t`看跌期权保护到 ${money(now.protected_to)}，跌破那里止损才生效。`,
    cost == null ? t`止损线是${level}。缺少买入成本，算不出相对成本的盈亏。`
      : cost.loss < 0 ? t`${level}，按买入成本算，${lossOf(cost)}。`
        : cost.loss > 0 ? t`${level}，按买入成本算，仍约赚 ${usd(cost.loss)}。` : t`${level}，按买入成本算，不赚不亏。`,
    ahead?.loss < 0 && t`从现价跌到止损，${lossOf(ahead)}。`,
    now.held > now.shares && t`只算止损会卖的 ${integer(now.shares)} 股，你共持有 ${integer(now.held)} 股。`,
    now.protected_to != null && t("没有计入期权本身的盈亏。"),
    now.protected_to == null && filled?.loss < 0 && filled.shares > now.held && t`如果按计划价位买齐，按平均成本算，${lossOf(filled)}。`,
    cost?.loss >= 0 ? t("跳空低开时成交价会更低。") : gap,
  ].filter(Boolean);
}

/**
 * The three things a reader asks of a plan before anything else, beside the price now: whether there is
 * something to do, what is waited for, and what the stop would cost. Worked out from the plan by rule,
 * never from a model's words, and never folded.
 */
function PlanBrief({ symbol, plan, loose, onSee }) {
  const asked = toDecide(symbol, plan);
  return html`<dl class="plan-brief">
    <div class="plan-brief-price"><dt>${api.history ? t("收盘") : t("现价")}</dt><dd class="num">${plan.price == null ? t("暂无报价") : money(plan.price)}</dd></div>
    <div><dt>要不要动</dt><dd>${asked.length ? html`<b>${t`有 ${asked.length} 件事等你处理。`}</b>
      <span class="plan-brief-asks">${asked.map((item) => html`<button type="button" class="ticket-link" key=${item.key} onClick=${() => onSee(item)}>
        ${item.state} · ${item.label}<${Icon} name="chevron" size=${12} /></button>`)}</span>`
      : html`<b>现在不用动。</b>${loose > 0 && html` ${t`有 ${loose} 个价位到了只提醒你，不会自动下单。`} <${Term} name="standing">什么是预授权<//>`}`}</dd></div>
    <div><dt>在等什么</dt><dd>${waitsFor(plan)}</dd></div>
    <div><dt>跌到止损</dt><dd>${atTheStop(plan).join(language === "en" ? " " : "")}</dd></div>
  </dl>`;
}

export function PlanCard({ symbol, analysis, plan: written, trading, working, unsettled, optionOrders, onDraft, onOrders, onChanged, sizing, onMultiplier, onRetrySizing }) {
  const [amount, setAmount] = useState(null);
  useEffect(() => { setAmount(null); setTogether(null); }, [written.budget.multiplier, written.budget.lots, written.budget.target_shares]);
  const [picked, setPicked] = useState(() => written.graph?.events.find((event) => eventState(event) === "due")?.id ?? null);
  const [deciding, setDeciding] = useState(null);  // the choice of way the window is open on: its group of uses
  const [together, setTogether] = useState(null);  // the orders checked together, awaiting one confirmation
  const [preparing, setPreparing] = useState(false);
  const plan = useMemo(() => (amount == null ? written : resized(written, amount)), [written, amount]);
  // Every order of the plan, as the reader chose to carry it out, that nothing stands ready for yet.
  const [preferences, setPreferences] = useState(0);
  useLive(["kept"], () => { setTogether(null); setPreferences((count) => count + 1); }, 0);
  const items = useMemo(() => unarranged(written, looseLines(written, restingFor(written, working).byStep, trading), trading,
    leftForLater(symbol, written.advisory_id)), [symbol, written, working, trading?.standing, trading?.options, preferences]);
  const checkTogether = async () => {
    setPreparing(true);
    await prepareTogether(symbol, items, written.advisory_id).then((prepared) => { setDeciding(null); setTogether(prepared); }, failed(t("这几张单没有通过核对")));
    setPreparing(false);
  };
  const sizingPanel = html`<${PlanSizing} symbol=${symbol} written=${written} plan=${plan} amount=${amount} onAmount=${setAmount}
      sizing=${sizing} onMultiplier=${onMultiplier} onRetry=${onRetrySizing} />`;
  const reasked = written.ways?.dropped || [];
  const hasBuys = plan.entries.length > 0 || Object.values(plan.graph?.previews || {}).some((preview) => preview.entries.length > 0);
  const busy = Boolean(sizing && sizing.phase !== "failed");
  // What this version did to the orders confirmed in advance for the one before it.
  const kept = written.inherited?.kept || [], voided = written.inherited?.void || [];
  // Carried out with options (sized in whole lots), the uses of options are the plan's own way of doing
  // its steps: open, right under the sizing. Otherwise they are an alternative, folded there.
  const byLots = (written.budget.lots ?? 0) > 0;
  const loose = useMemo(() => looseLines(written, restingFor(written, working).byStep, trading).size, [written, working, trading?.standing]);
  const card = useRef(null);
  /** Take the reader to what waits for them: the choice of way opens, a step is picked in the graph. */
  const see = (item) => {
    if (item.topic) return setDeciding(item.topic);
    if (!item.check) setPicked(item.pick);
    return setTimeout(() => card.current?.querySelector(item.check ? ".review-panel.actionable" : '.pg [aria-pressed="true"]')
      ?.scrollIntoView({ behavior: "smooth", block: "center" }), 0);
  };
  // A check of a price that has found something comes before the graph; those only followed come after it.
  const found = (plan.price_checks || []).filter((line) => line.result), followed = (plan.price_checks || []).filter((line) => !line.result);
  const checks = (lines) => lines.length > 0 && html`<div class="review-list">
      <div class="row between wrap"><b>到价核对</b><span class="small muted">自动跟踪 · 操作前请你批准</span></div>
      ${lines.map((line) => html`<${PositionCheck} key=${line.id} symbol=${symbol} plan=${plan} line=${line}
        trading=${trading} onChanged=${onChanged} />`)}
    </div>`;
  const options = html`<${Overlays} overlays=${written.overlays} symbol=${symbol} trading=${trading} working=${optionOrders}
    onChanged=${onChanged} folded=${!byLots} onDecide=${setDeciding} />`;

  return html`<div class="stack loose" ref=${card}>
    <${PlanBrief} symbol=${symbol} plan=${written} loose=${loose} onSee=${see} />
    <${ClosingStop} row=${plan.graph?.events.find((e) => e.review?.closing_stop && e.outcomes.some((o) => o.happened))?.review} />
    ${checks(found)}
    ${voided.length > 0 && html`<div class="note" role="status"><${Icon} name="alert" /><div class="stack tight">
      <div>${html`<b>这一版让 ${voided.length} 条预授权作废了</b>`}：它们对应的步骤被改了或撤了，不会再自动提交。还需要的话，点对应的价位线或结果，按新计划重新预授权。</div>
      <ul class="plan-outcome">${voided.map((row) => html`<li key=${row.id}>${row.condition} → ${row.summary}<div class="small muted">作废原因：${row.why}</div></li>`)}</ul>
    </div></div>`}
    ${reasked.length > 0 && html`<div class="note" role="status"><${Icon} name="info" /><div class="stack tight">
      <div>${html`<b>这一版有 ${reasked.length} 步的做法要你重新决定</b>`}：你上次选的做法，新计划不再照原样给出。</div>
      <ul class="plan-outcome">${reasked.map((row) => html`<li key=${row.step}>${row.step}<div class="small muted">${row.why}</div></li>`)}</ul>
    </div></div>`}
    <${SettlementCheck} symbol=${symbol} plan=${plan} onChanged=${onChanged} />
    ${plan.holding === "flat" && html`<${FlatExitRecords} plan=${plan} working=${working} unsettled=${unsettled} symbol=${symbol} onOrders=${onOrders} onChanged=${onChanged} />`}
    <div inert=${busy} aria-busy=${busy}>
      <${PlanActions} key=${`${written.budget.multiplier}:${written.budget.lots}:${written.budget.target_shares}:${amount}:${busy}`} symbol=${symbol} plan=${plan} trading=${trading}
        working=${working} onDraft=${onDraft} onOrders=${onOrders} onChanged=${onChanged} picked=${picked} onPick=${setPicked}
        onDecide=${setDeciding} onTogether=${checkTogether} items=${items} preparing=${preparing} />
    </div>
    ${deciding && html`<${WaysWindow} key=${deciding} symbol=${symbol} plan=${written} topic=${deciding} trading=${trading} items=${items}
      onClose=${() => setDeciding(null)} onChanged=${onChanged} onTogether=${checkTogether} />`}
    ${together && html`<${TogetherConfirm} symbol=${symbol} prepared=${together} onClose=${() => setTogether(null)}
      onDone=${() => { setTogether(null); onChanged(); }} />`}
    ${plan.invalidation && html`<div class="small muted">${plan.invalidation.crossed
      ? t`已触及买入失效线 ${money(plan.invalidation.price)}，不再执行等待中的买入。`
      : t`买入失效线：${lineWhen({ ...plan.invalidation, kind: "stop" })}时，停止等待中的买入。`}</div>`}

    ${!api.readOnly && (plan.entries.length || busy || sizing?.phase === "failed") ? sizingPanel : api.readOnly && plan.entries.length ? html`<details class="plan-more"><summary>仓位试算</summary>${sizingPanel}</details>` : hasBuys && html`<details class="plan-more"><summary>未来买入分支的仓位设置</summary>${sizingPanel}</details>`}
    ${options}

    <div class="stack tight">
      ${plan.price_checks?.some((line) => line.legacy) && html`<div class="small muted">原计划中的到价核对已由系统接手，交易限制仍按原计划执行。</div>`}
      ${analysis && plan.summary && !olderCheck(plan.summary) && [analysis.summary, analysis.action.holders, analysis.action.non_holders].includes(plan.summary)
        ? html`<details class="ticket-basis"><summary>计划说明与研判相同，展开查看原文</summary><${Cited} text=${plan.summary} /></details>`
        : html`<div style="font-size: 15px; line-height: 1.65"><${LiveInstructions} plan=${plan} text=${plan.summary} /></div>`}
      <div class="row wrap small muted" style="gap: 4px 12px">
        ${api.history ? api.history.label : html`<span>第 ${plan.versions.length} 版 · ${ago(plan.written_at)}更新</span>
          <${PlanShare} key=${written.advisory_id} symbol=${symbol} plan=${written} />`}
        ${plan.change && plan.change !== analysis?.change_from_previous && plan.change !== "首版计划" && html`<span><b>这一版改了：</b><${Cited} text=${plan.change} /></span>`}
      </div>
      ${(plan.moved?.length > 0 || kept.length > 0) && html`<div class="row wrap" style="gap: 6px">${(plan.moved || []).map((line) => html`<${Chip} key=${line} icon="refresh" wraps>${line}<//>`)}
        ${kept.length > 0 && html`<${Chip} icon="check" title=${kept.map((row) => `${row.condition} → ${row.summary}`).join("\n")}>这版计划沿用了 ${kept.length} 条预授权<//>`}</div>`}
      ${plan.notes.map((note) => html`<div class="note" key=${note}><${Icon} name="shield" /><div><b>规则调整：</b>${note}</div></div>`)}
    </div>

    ${plan.graph?.events.filter((e) => e.awaited && (e.followup || (e.evidence_review && !e.proposed_outcome
      && ["reading", "waiting_evidence", "retry"].includes(e.review?.status)))).map((event) =>
      html`<div key=${event.id} class="stack tight"><b>${event.what}</b><${ReviewInfo} event=${event} /></div>`)}
    ${checks(followed)}
    ${!api.history && html`<${AfterEvent} key=${symbol} symbol=${symbol} />`}

    ${plan.versions.length > 1 && html`<details class="plan-more"><summary>这份计划是怎么一步步改过来的（共 ${plan.versions.length} 版）</summary>
      <ul class="plan-outcome">${plan.versions.map((version) => html`<li key=${version.advisory_id}><b>${dateTime(version.written_at)} · ${version.trigger || ""}</b>${t`：${version.summary}`}
        ${version.change && version.change !== "首版计划" ? html`<div class="muted">${version.change}</div>` : ""}
        ${version.moved.map((line) => html`<div class="muted" key=${line}>${line}</div>`)}</li>`)}</ul></details>`}
  </div>`;
}
