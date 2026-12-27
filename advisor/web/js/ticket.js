// The order ticket: an order drafted from the latest advisory, which the reader adjusts. They can
// copy it, or, once they have switched trading on, submit it to their broker after confirming it.
// The dashboard never places an order by itself: every submission is this reader's own click, and so
// is every change to an order that is already working: another price for it, or its cancellation.
// An order confirmed in advance gets its last look here as well (`StandingConfirm`), whether it is for
// a step of the plan or for a use of options, and is listed and taken back the same way (`StandingRow`).

import { api } from "./api.js";
import { ago, dateTime, integer, pct, plain, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { brokerName, Chip, Icon, Modal, toast } from "./ui.js";

const TYPES = [["market", t("市价")], ["limit", t("限价")], ["stop", t("止损")], ["stop_limit", t("止损限价")]];
const TYPE_CODE = { market: "MARKET", limit: "LIMIT", stop: "STOP", stop_limit: "STOP LIMIT" };
const TIFS = [["day", t("当日有效 · DAY")], ["gtc", t("撤销前有效 · GTC")], ["day_ext", t("当日含盘前盘后 · DAY+EXT")],
  ["gtc_ext", t("撤销前有效，含盘前盘后 · GTC+EXT")]];
const TIF_CODE = { day: "DAY", gtc: "GTC", day_ext: "DAY+EXT", gtc_ext: "GTC+EXT" };
const TICK = 0.01;
export const SIDE = { buy: t("买入"), sell: t("卖出") };
export const TYPE = Object.fromEntries(TYPES);
export const STATUS = { new: t("已挂出"), accepted: t("已接受"), pending_new: t("提交中"), partially_filled: t("部分成交"), held: t("等待触发"),
  awaiting_approval: t("等待券商 App 审批"), filled: t("已成交"), canceled: t("已撤销"), expired: t("已过期"), rejected: t("被拒绝"), replaced: t("已改单"),
  pending_cancel: t("撤单中") };
// What became of an order the reader submitted from here, as the dashboard's own record has it.
const OUTCOME = { pending: t("正在提交"), awaiting_approval: t("等待券商 App 审批"), submitted: t("已提交到券商"), rejected: t("没有提交"), unknown: t("结果未知"),
  dismissed: t("已核对：券商未收到") };

/** The server's draft as an order the reader can edit. */
export function orderFromDraft(draft) {
  return {
    planStop: draft.plan_stop,
    side: draft.side, type: draft.type, limit: draft.limit_price, stop: draft.stop_price ?? null, shares: draft.shares,
    takeProfit: draft.take_profit, stopLoss: draft.stop_loss,
    useTakeProfit: draft.take_profit != null, useStopLoss: draft.stop_loss != null, tif: draft.time_in_force,
  };
}

/** An empty order at the market, for a reader who wants to draft one themselves. */
export function blankOrder(quote) {
  return { side: "buy", type: "limit", limit: quote?.ask || quote?.price || null, stop: null, shares: null,
    takeProfit: null, stopLoss: null, useTakeProfit: false, useStopLoss: false, tif: "day" };
}

/** The price the order would fill at, as far as the ticket can know. */
export function entryPrice(order, quote) {
  if (order.type === "market") return (order.side === "buy" ? quote?.ask : quote?.bid) || quote?.price || null;
  return order.type === "stop" ? order.stop : order.limit;
}

/**
 * The order in the ticket as marks for the chart. Each follows the pointer when dragged and takes a
 * typed price, changing the ticket as it goes: nothing here has been sent anywhere. The cross on the
 * order's own price puts the draft away; on an exit, it takes that exit off the order.
 */
export function orderLines(order, onChange) {
  if (!order) return [];
  const buy = order.side === "buy";
  const drafted = buy ? t("拟买入") : t("拟卖出");
  const stopped = order.type === "stop" || order.type === "stop_limit";
  const lines = [
    (order.type === "limit" || order.type === "stop_limit") && { key: "limit", tag: drafted, title: buy ? t("拟单 · 限价买入") : t("拟单 · 限价卖出"), tone: "--accent-mark",
      close: stopped ? null : () => onChange(null) },
    stopped && { key: "stop", tag: order.type === "stop" ? drafted : t("拟触发"), title: buy ? t("拟单 · 买入的触发价") : t("拟单 · 卖出的触发价"), tone: "--ink-2", close: () => onChange(null) },
    order.useTakeProfit && { key: "takeProfit", tag: t("拟止盈"), title: t("拟单 · 止盈"), tone: "--up", close: () => onChange((current) => current && { ...current, useTakeProfit: false }) },
    order.useStopLoss && { key: "stopLoss", tag: t("拟止损"), title: t("拟单 · 止损"), tone: "--down", close: () => onChange((current) => current && { ...current, useStopLoss: false }) },
  ];
  return lines.filter(Boolean).map((line) => ({ ...line, price: order[line.key], style: 0, drag: "live", closeLabel: t("去掉"),
    detail: [t("还在下单台里，没有提交。拖动这条线或输入价格都可以改。")],
    move: (value) => onChange((current) => current && { ...current, [line.key]: value }) })).filter((line) => line.price > 0);
}

/** Put an order's text on the clipboard, for a reader who places it at their broker themselves. */
export async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {  // plain http has no clipboard API
    const area = Object.assign(document.createElement("textarea"), { value: text });
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
}

function Price({ label, control, value, onInput, aside, action, disabled }) {
  return html`<div class="ticket-field">
    <div class="head"><span>${label}</span>${control}</div>
    <div class=${`ticket-input ${disabled ? "off" : ""}`}>
      <input type="number" aria-label=${label} step="0.01" min="0" inputmode="decimal" value=${value ?? ""} disabled=${disabled} onInput=${onInput} />
      ${aside && html`<span class="aside">${aside}</span>`}${action}
    </div>
  </div>`;
}

/**
 * What the server needs to check and send the order: only the fields this order type uses. A sale
 * names no target of its own: its limit is where profit is taken, and a stop under that limit makes
 * it the two exits of a holding as one order.
 */
function orderRequest(order) {
  const limited = order.type === "limit" || order.type === "stop_limit";
  const stopped = order.type === "stop" || order.type === "stop_limit";
  return {
    plan_stop: order.planStop, side: order.side, type: order.type, shares: order.shares, time_in_force: order.tif,
    limit_price: limited ? order.limit : null, stop_price: stopped ? order.stop : null,
    take_profit: order.side === "buy" && order.useTakeProfit ? order.takeProfit : null, stop_loss: order.useStopLoss ? order.stopLoss : null,
  };
}

/**
 * Sending a prepared order: the one request that carries the reader's confirmation, and what came of
 * it. `prepared` came from the server: the order exactly as it will be sent, checked against the
 * account a moment ago. Sending the same confirmation twice cannot place two orders. The same serves
 * an order's new price (`change`) and an order in the stock's options (`option`): each has a door of
 * its own on the server. `settled`: the server answered, and another click would change nothing.
 */
export function useSubmit({ symbol, prepared, order, change, option, onSubmitted }) {
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [settled, setSettled] = useState(false);
  const submit = async () => {
    setSending(true);
    setError("");
    try {
      if (api.history) {
        api.history.orders.acknowledge(prepared.confirmation);
        setSending(false);
        return;
      }
      const door = option ? "options/orders" : change ? "orders/change" : "orders";
      const placed = await api.post(`/stocks/${symbol}/${door}`, { confirmation: prepared.confirmation, confirmed: true });
      const status = t`状态：${STATUS[placed?.status] || placed?.status || t("已提交")}`;
      if (placed.status === "awaiting_approval") {
        toast({ title: t`请在 ${brokerName()} App 审批`, body: t`${symbol} · 审批有结果前，请勿重复下单。`, icon: "info" });
      } else {
        const sent = change ? t`改价已提交到 ${brokerName()}` : option ? t`期权委托已提交到 ${brokerName()}` : t`订单已提交到 ${brokerName()}`;
        toast({ title: sent, body: order ? `${SIDE[order.side]} ${symbol} · ${status}` : status, icon: "check", tone: "good" });
      }
      onSubmitted(placed);
    } catch (failure) {
      // No status: the request never got an answer. Asking again with the same confirmation is safe.
      setSettled(Boolean(failure.status));
      setError(failure.status ? failure.message : change ? t("没有连上看板服务。可以再点一次“确认改价”：同一次确认不会改两次。")
        : t("没有连上看板服务。可以再点一次“确认提交”：同一次确认不会下出两笔订单。"));
      setSending(false);
    }
  };
  return { sending, error, settled, submit };
}

/** What a prepared order is, as the reader reads it before confirming: the account, the order, what to know of it. */
export function Prepared({ prepared, change, error }) {
  return html`<div class="row wrap">${api.history ? html`<${Chip} icon="info">本页练习，未连接券商。<//>`
      : html`<${Chip} icon=${prepared.paper ? "info" : "alert"}>${brokerName()} ${prepared.paper ? t("模拟盘") : t("实盘")}<//>`}
      ${prepared.account && html`<span class="muted small">账户尾号 ${prepared.account}</span>`}
      ${prepared.cash != null && html`<span class="muted small">${prepared.cash < 0 ? t`成交后最多付出 ${usd(-prepared.cash)}` : t`成交后至少收到 ${usd(prepared.cash)}`}</span>`}
      ${prepared.notional ? html`<span class="muted small">订单金额约 ${money(prepared.notional)}</span>` : ""}
      ${prepared.weight_after_pct != null && html`<span class="muted small">买入后这只股票约占净值 ${plain(prepared.weight_after_pct, 1)}%</span>`}</div>
    <div class="advice confirm-summary">${prepared.summary}</div>
    ${!api.history && !prepared.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户，订单一旦成交用的是真钱。</div></div>`}
    ${change && html`<div class="small muted">新订单将替换原挂单并重新排队。已成交部分不变。</div>`}
    <${Notes} lines=${prepared.cautions} />
    ${error && html`<div class="note"><${Icon} name="alert" /><div>${error}</div></div>`}`;
}

/**
 * The last look before an order leaves, as a dialog. What it shows came from the server: the order
 * exactly as it will be sent and the account it will go to, checked against that account a moment ago.
 */
export function Confirm({ symbol, prepared, order, change, option, onClose, onSubmitted }) {
  const { sending, error, settled, submit } = useSubmit({ symbol, prepared, order, change, option, onSubmitted });
  const verb = change ? t("确认改价") : t("确认提交");
  // While the order is on its way the dialog stays: closing it would hide the answer, not stop the order.
  const close = sending ? () => {} : onClose;
  return html`<${Modal} title=${change ? t("确认修改挂单价格") : option ? t("确认提交期权委托") : t("确认提交订单")} onClose=${close}>
    <${Prepared} prepared=${prepared} change=${change} error=${error} />
    ${!error && html`<div class="small muted">已按当前账户核对，${Math.round(prepared.expires_in / 60)} 分钟内确认有效。</div>`}
    <div class="row" style="justify-content:flex-end">
      <button type="button" class="btn" disabled=${sending} onClick=${close}>${settled ? t("关闭") : t("取消")}</button>
      ${!settled && html`<button type="button" class="btn primary" disabled=${sending} onClick=${submit}>
        ${sending && html`<span class="spinner"></span>`}${verb}</button>`}
    </div>
  <//>`;
}

/** Which account an order will go to, and what it comes to: the top of every confirmation dialog. */
export function Account({ prepared }) {
  return html`<div class="row wrap">${api.history ? html`<${Chip} icon="info">本页练习，未连接券商。<//>`
      : html`<${Chip} icon=${prepared.paper ? "info" : "alert"}>${brokerName()} ${prepared.paper ? t("模拟盘") : t("实盘")}<//>`}
    ${prepared.account && html`<span class="muted small">账户尾号 ${prepared.account}</span>`}
    ${prepared.notional ? html`<span class="muted small">合计约 ${money(prepared.notional)}</span>` : ""}
    ${prepared.weight_after_pct != null && html`<span class="muted small">全部成交后这只股票约占净值 ${plain(prepared.weight_after_pct, 1)}%</span>`}</div>`;
}

export const Notes = ({ lines }) => lines?.length > 0 && html`<div class="confirm-notes">
  <b class="row"><${Icon} name="alert" size=${15} />订单影响与风险</b>
  <ul>${lines.map((text, index) => html`<li key=${index}>${text}</li>`)}</ul>
</div>`;

// ``fired`` is an order sent whose end at the broker is not known yet; the three after it are how it ended.
const STANDING = { armed: t("生效中"), firing: t("正在提交"), fired: t("已触发并提交"), filled: t("已触发并成交"), unfilled: t("已触发，没有成交"),
  replaced: t("已触发，后来改过价"), awaiting_approval: t("等待券商 App 审批"), unknown: t("已触发，结果未知"),
  failed: t("触发了但没有提交"), revoked: t("已撤销"), void: t("已作废"), expired: t("已过期") };
/** An order confirmed in advance as its status line says it: until when it holds, or why it ended. */
function standingStatus(row) {
  if (row.exit_reason === "position_closed") return t("清仓后已失效。重新建仓后须重新确认。");
  const status = STANDING[row.status] || row.status;
  if (api.history && row.status === "armed") return t`练习预授权 · 生效中 · 回放有效至 ${dateTime(row.expires_at)}`;
  if (row.status === "armed") return t`预授权 · ${status} · 有效至 ${dateTime(row.expires_at)}`;
  return row.detail ? t`预授权 · ${status}：${row.detail}` : t`预授权 · ${status}`;
}

/**
 * An order confirmed in advance, as the card it was confirmed on lists it: what will be sent, how it
 * stands, and - while it is in service - the button that takes it back.
 */
export function StandingRow({ symbol, row, onChanged }) {
  const revoke = () => api.del(`/stocks/${symbol}/standing/${row.id}`).then(onChanged,
    (failure) => toast({ title: t("没有撤销成功"), body: failure.message, icon: "alert", tone: "serious", sticky: true }));
  return html`<div class="working">
    <div class="grow"><div><b>${row.summary}</b></div>
      <div class="small muted">${standingStatus(row)}</div></div>
    ${row.status === "armed" && html`<button type="button" class="btn small" data-revoke=${row.step_id} onClick=${revoke}>撤销</button>`}
  </div>`;
}

/** Putting a prepared order on file to be sent later: the one request that carries the reader's confirmation. */
export function useAuthorise({ symbol, prepared, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const confirm = async () => {
    setBusy(true);
    setError("");
    try {
      await api.post(`/stocks/${symbol}/standing`, { confirmation: prepared.confirmation, confirmed: true });
      if (!api.history) toast({ title: t("预授权已生效"), body: t("条件满足时系统会提交这笔订单，并通知你；在确认它的地方可以随时撤销。"), icon: "check", tone: "good" });
      onDone();
    } catch (failure) {
      setError(failure.message || t("没有连上看板服务，请再试一次。"));
      setBusy(false);
    }
  };
  return { busy, error, confirm };
}

/** An order to be sent later, as the reader reads it before confirming: when, what, until when, what to know of it. */
export function PreparedStanding({ prepared, error }) {
  return html`<${Account} prepared=${prepared} />
    <div class="advice" style="line-height: 1.75">
      <div><span class="muted">什么时候：</span>${prepared.condition}</div>
      <div><span class="muted">提交什么：</span><b>${prepared.summary}</b>${prepared.estimate ? html`<span class="muted">（${prepared.estimate}）</span>` : ""}</div>
      <div><span class="muted">有效期到：</span>${dateTime(prepared.valid_until)}</div>
    </div>
    ${!api.history && !prepared.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户，订单一旦成交用的是真钱。</div></div>`}
    <${Notes} lines=${prepared.cautions} />
    ${error && html`<div class="note"><${Icon} name="alert" /><div>${error}</div></div>`}`;
}

/** The last look at an order that will be sent later, by the system, when its moment comes. */
export function StandingConfirm({ symbol, prepared, onClose, onDone }) {
  const { busy, error, confirm } = useAuthorise({ symbol, prepared, onDone });
  return html`<${Modal} title="确认预授权" onClose=${busy ? () => {} : onClose}>
    <${PreparedStanding} prepared=${prepared} error=${error} />
    <div class="row" style="justify-content:flex-end">
      <button type="button" class="btn" disabled=${busy} onClick=${onClose}>取消</button>
      <button type="button" class="btn primary" disabled=${busy} onClick=${confirm}>${busy && html`<span class="spinner"></span>`}确认预授权</button>
    </div>
  <//>`;
}

const failed = (failure) => toast({ title: failure.message, icon: "alert", tone: "serious", sticky: true });
const priced = (order) => [order.limit_price && t`限价 ${money(order.limit_price)}`, order.stop_price && t`触发 ${money(order.stop_price)}`]
  .filter(Boolean).join(" · ") || t("市价");

/** Cancel a working order once the reader has said yes to it; whether they did. */
export async function cancelOrder(order) {
  // An exit is what protects a position: say so before it is taken away.
  const paired = order.paired || order.order_class === "bracket" || order.order_class === "oco";
  const stop = order.type === "stop" || order.type === "stop_limit";
  const warning = order.side !== "sell" ? ""
    : stop ? (paired ? t("这是止损卖单：撤掉以后，这部分持仓就没有止损保护了。按券商的规则，同组的止盈单也会一并撤掉。")
      : t("这是止损卖单：撤掉以后，这部分持仓就没有止损保护了。"))
    : paired ? t("它是一组止盈止损里的止盈单：按券商的规则，撤掉它，同组的止损单也会一并撤掉，这部分持仓就没有止损保护了。") : "";
  const what = t`${SIDE[order.side] || order.side} ${order.symbol} ${integer(order.shares)} 股 · ${TYPE[order.type] || order.type} · ${priced(order)}`;
  if (!confirm(`${t("撤销这笔订单？")}\n${what}${warning && `\n\n${warning}`}`)) return false;
  await api.del(`/orders/${order.id}`).then(() => toast({ title: t("已请求撤单"), icon: "check", tone: "good" }), failed);
  return true;
}

/**
 * Another price for a working order, checked by the server against the account as it is now. What
 * comes back is for `Confirm` to show: nothing changes at the broker until the reader confirms it.
 */
export async function prepareChange(symbol, order, prices) {
  try {
    return await api.post(`/stocks/${symbol}/orders/${order.id}/change/confirmation`, prices);
  } catch (failure) {
    toast({ title: t("这次改价没有通过核对"), body: failure.message, icon: "alert", tone: "serious", sticky: true });
    return null;
  }
}

/** The prices of a working order, to be typed over. */
function Reprice({ order, onAsk, onClose }) {
  const [prices, setPrices] = useState({ stop_price: order.stop_price, limit_price: order.limit_price });
  const fields = [["stop_price", t("触发价")], ["limit_price", t("限价")]].filter(([key]) => order[key] != null);
  const changed = fields.some(([key]) => prices[key] > 0 && prices[key] !== order[key]) && fields.every(([key]) => prices[key] > 0);
  return html`<form class="working-edit" onSubmit=${(event) => { event.preventDefault(); if (changed) onAsk(Object.fromEntries(fields.map(([key]) => [key, prices[key]]))); }}>
    ${fields.map(([key, label]) => html`<label key=${key}><span class="small muted">${label}</span>
      <input class="input" type="number" step="0.01" min="0" inputmode="decimal" value=${prices[key] ?? ""}
        onInput=${(event) => setPrices({ ...prices, [key]: event.target.value === "" ? null : Number(event.target.value) })} /></label>`)}
    <button type="submit" class="btn small primary" disabled=${!changed}>核对改价</button>
    <button type="button" class="btn small" onClick=${onClose}>取消</button>
  </form>`;
}

/** Orders still working at the broker for this stock, any whose fate is not yet known, and what was sent from here. */
export function WorkingOrders({ symbol, orders, unsettled, history, unreadable, canCancel, onChanged, onReprice }) {
  const [repricing, setRepricing] = useState(null);  // the order whose prices are being typed over
  if (!orders?.length && !unsettled?.length && !history?.length && !unreadable) return null;
  // A holding's two exits sent as one order are listed as the two orders they are at the broker, so
  // that either can be given another price; cancelling one cancels both, which the question says.
  const rows = (orders || []).flatMap((order) => (order.order_class === "oco" ? [order, ...order.legs].map((row) => ({ ...row, paired: true })) : [order]));
  const cancel = async (order) => { if (await cancelOrder(order)) onChanged(); };
  const verify = async (row) => {
    if (!confirm(`${row.summary}\n${row.client_order_id}\n\n${t("你已向原券商核实，确认未收到这笔订单？确认后看板会再查一次。若仍查无此单，将标记为未提交，预授权失效，不会补发。")}`)) return;
    await api.post(`/stocks/${symbol}/standing/${row.standing_id}/non-delivery`, {
      client_order_id: row.client_order_id, verified_with_broker: true,
    }).then(() => toast({ title: t("已标记为券商未收到"), icon: "check", tone: "good" }), failed);
    onChanged();
  };
  const dismiss = async (row) => {
    if (!confirm(`${t`已向 ${brokerName()} 核实，确认券商没有收到这笔订单？`}\n${row.summary}\n\n${t("仅未成交或暂时查不到，都不能证明券商未收到。仍在挂单或无法确定时，请取消操作，保留锁定。")}`)) return;
    await api.post(`/stocks/${symbol}/orders/${row.client_order_id}/dismiss`).then(() => toast({ title: t("已标记为券商未收到"), icon: "check", tone: "good" }), failed);
    onChanged();
  };
  return html`<div class="stack tight">
    ${unreadable && html`<div class="note"><${Icon} name="alert" /><div>读不到这只股票在 ${brokerName()} 的订单，下面列出的可能不全。提交时服务端仍会逐笔核对。</div></div>`}
    ${unsettled?.length > 0 && html`<div class="ticket-section">尚未确认结果的订单</div>
      ${unsettled.map((row) => row.standing_id ? html`<div class="working" key=${`standing-${row.standing_id}`}>
        <div class="grow" style="flex-basis: 180px; overflow-wrap: anywhere">
          <div><b>${row.summary}</b></div>
          <div class="small muted">授权时间 ${dateTime(row.created_at)}</div>
          ${row.client_order_id && html`<div class="small">原客户单号 ${row.client_order_id}</div>`}
          <div class="small">缺少可匹配的本地订单，本股已暂停下单。请勿重复提交。</div>
          <div class="small">${row.reason}</div>
        </div>
        ${row.may_confirm && canCancel && html`<button type="button" class="btn small"
          onClick=${() => verify(row)}>已向原券商核实未收到</button>`}
      </div>` : html`<div class="working" key=${row.client_order_id}>
        <div class="grow" style="flex-basis: 180px">
          <div><b>${row.summary}</b></div>
          <div class="small muted">${row.sending ? t("正在提交…") : row.status === "awaiting_approval"
            ? t`请在 ${brokerName()} App 审批。看板会继续核对审批结果，请勿重复下单。`
            : t`${brokerName()} 没有答复这笔订单。系统会按订单号继续核对；有结果之前，这只股票不能再从看板下单。`}</div>
        </div>
        ${!row.sending && row.status !== "awaiting_approval" && canCancel && html`<button type="button" class="btn small" title=${t`先向 ${brokerName()} 核实，确认券商没有收到这笔订单再点`}
          onClick=${() => dismiss(row)}>已核对，券商未收到</button>`}
      </div>`)}`}
    ${orders?.length > 0 && html`<div class="ticket-section">未成交订单</div>`}
    ${rows.map((order) => html`<div class="working" key=${order.id}>
      <div class="grow">
        <div><b>${SIDE[order.side] || order.side} ${integer(order.shares)} 股</b> · ${priced(order)}</div>
        <div class="small muted">${STATUS[order.status] || order.status}${order.filled ? t` · 已成交 ${integer(order.filled)}` : ""}
          ${order.paired ? (order.type === "limit" ? t(" · 止盈的一头，和止损是同一张单：一头成交，另一头撤销") : t(" · 止损的一头，和止盈是同一张单：一头成交，另一头撤销"))
            : order.legs.map((leg) => ` · ${leg.type === "limit" ? t`止盈 ${money(leg.limit_price ?? leg.stop_price)}` : t`止损 ${money(leg.limit_price ?? leg.stop_price)}`}`).join("")}</div>
      </div>
      ${canCancel && onReprice && order.type !== "market" && html`<button type="button" class="btn small"
        onClick=${() => setRepricing(repricing === order.id ? null : order.id)}>改价</button>`}
      ${canCancel && html`<button type="button" class="btn small" onClick=${() => cancel(order)}>撤单</button>`}
      ${repricing === order.id && html`<${Reprice} order=${order} onClose=${() => setRepricing(null)}
        onAsk=${(prices) => { setRepricing(null); onReprice(order, prices); }} />`}
    </div>`)}
    ${history?.length > 0 && html`<div class="ticket-section">最近从看板提交</div>`}
    ${(history || []).map((row) => html`<div class="working" key=${row.client_order_id}>
      <div class="grow">
        <div>${row.summary}</div>
        <div class="small muted">${ago(row.created_at)} · ${row.paper ? t("模拟盘") : t("实盘")} · ${OUTCOME[row.status] || row.status}${row.status === "rejected" && row.detail ? t`：${row.detail}` : ""}</div>
      </div>
    </div>`)}
  </div>`;
}

export function OrderTicket({ symbol, order, onChange, draft, quote, account, position, capPct, trading, onSubmitted }) {
  const [byAmount, setByAmount] = useState(false);
  const [prepared, setPrepared] = useState(null);  // the server's check of this order, awaiting confirmation
  const [preparing, setPreparing] = useState(false);
  const prepare = async () => {
    setPreparing(true);
    try {
      setPrepared(await api.post(`/stocks/${symbol}/orders/confirmation`, orderRequest(order)));
    } catch (failure) {
      toast({ title: t("这张订单没有通过核对"), body: failure.message, icon: "alert", tone: "serious", sticky: true });
    } finally {
      setPreparing(false);
    }
  };
  const set = (patch) => onChange({ ...order, ...patch });
  const number = (key) => (event) => set({ [key]: event.target.value === "" ? null : Number(event.target.value) });
  const buying = order.side === "buy";
  const entry = entryPrice(order, quote);
  const notional = entry && order.shares ? entry * order.shares : null;
  // A buy carries the exits of the position it opens. A sale has none of its own: with a stop under
  // its limit it is the two exits of a holding as one order, so the stop is measured from the market.
  const market = (buying ? quote?.ask : quote?.bid) || quote?.price || null;
  const stopFrom = buying ? entry : market ?? entry;  // what a stop switched on starts a little under
  const reward = buying && entry && order.useTakeProfit && order.takeProfit ? order.takeProfit - entry : null;
  const risk = entry && order.useStopLoss && order.stopLoss ? entry - order.stopLoss : null;
  const ratio = reward > 0 && risk > 0 ? reward / risk : null;
  const distance = (move) => (entry && move != null ? t`${pct((move / entry) * 100, 1)} · ${integer(move / TICK)} 跳` : "");

  const equity = account?.equity;
  const held = position?.market_value || 0;
  const weightAfter = equity && notional ? ((held + (buying ? notional : -notional)) / equity) * 100 : null;
  // Problems make the order wrong and block submitting it; a caution is advice the reader may overrule.
  const problems = [
    reward != null && reward <= 0 && t("止盈价应高于入场价。"),
    !buying && order.useStopLoss && order.type !== "limit" ? t("带止损的卖单只能是限价单：限价是止盈的一头，止损是另一头。")
      : risk != null && risk <= 0 && (buying ? t("止损价应低于入场价。") : t("止损价应低于这张卖单的限价：限价是止盈的一头，止损是另一头。")),
    // A switch that is on with no price behind it would send the order without that exit.
    order.useTakeProfit && !(order.takeProfit > 0) && t("止盈已打开，但还没有填止盈价。"),
    order.useStopLoss && !(order.stopLoss > 0) && t("止损已打开，但还没有填止损价。"),
    !buying && order.shares > Math.max(position?.shares || 0, 0) && (api.history ? t("练习未接入持仓，无法核对卖出股数。")
      : t`卖出数量超过了持有的 ${integer(Math.max(position?.shares || 0, 0))} 股。`),
  ].filter(Boolean);
  const cautions = [
    buying && weightAfter != null && capPct != null && weightAfter > capPct + 0.05
      && t`买入后这只股票约占账户净值 ${plain(weightAfter, 1)}%，超过规则给出的仓位上限 ${capPct}%。`,
  ].filter(Boolean);

  const quantity = byAmount ? (notional == null ? "" : Math.round(notional * 100) / 100) : order.shares ?? "";
  const setQuantity = (event) => {
    const value = event.target.value === "" ? null : Number(event.target.value);
    set({ shares: value == null ? null : byAmount ? (entry ? Math.floor(value / entry) : null) : value });
  };
  const summary = [
    order.shares ? (buying ? t`买入 ${symbol} ${integer(order.shares)} 股` : t`卖出 ${symbol} ${integer(order.shares)} 股`)
      : buying ? t`买入 ${symbol} （数量未填）` : t`卖出 ${symbol} （数量未填）`,
    order.type === "market" ? t("市价") : [order.type !== "stop" && t`限价 ${money(order.limit)}`, order.type !== "limit" && t`触发价 ${money(order.stop)}`].filter(Boolean).join(" · "),
    [order.useTakeProfit && t`止盈 ${money(order.takeProfit)}`, order.useStopLoss && t`止损 ${money(order.stopLoss)}`].filter(Boolean).join(" · "),
    TIFS.find(([key]) => key === order.tif)[1],
  ].filter(Boolean).join("\n");
  const brokerLine = `${order.shares ? integer(order.shares) : "?"} ${symbol} @ ${order.type === "market" ? "MKT" : plain(entry, 2)} ${TYPE_CODE[order.type]}`;
  const copyOrder = async () => {
    await copy(`${summary}\n${buying ? "BUY" : "SELL"} ${brokerLine} · ${TIF_CODE[order.tif]}`);
    toast({ title: t("订单已复制"), body: t("到券商或 TradingView 的下单面板里照此填写。"), icon: "check", tone: "good" });
  };

  return html`<div class="ticket">
    <div class="ticket-sides">
      <button type="button" class=${buying ? "" : "on"} onClick=${() => buying && set({ side: "sell", useTakeProfit: false, useStopLoss: false })}>卖出<span class="px">${api.history ? t`收盘 ${money(quote?.price)}` : money(quote?.bid ?? quote?.price)}</span></button>
      <button type="button" class=${buying ? "on" : ""} onClick=${() => set({ side: "buy" })}>买入<span class="px">${api.history ? t`收盘 ${money(quote?.price)}` : money(quote?.ask ?? quote?.price)}</span></button>
      ${quote?.bid && quote?.ask && html`<span class="spread" title="买卖价差">${(quote.ask - quote.bid).toFixed(2)}</span>`}
    </div>

    <div class="ticket-tabs" role="tablist">${TYPES.map(([key, label]) => html`
      <button type="button" role="tab" key=${key} class=${key === order.type ? "on" : ""} aria-selected=${key === order.type}
        onClick=${() => set({ type: key, stop: key === "stop" || key === "stop_limit" ? order.stop ?? order.limit ?? entry : order.stop,
          limit: order.limit ?? entry })}>${label}</button>`)}</div>

    ${(order.type === "stop" || order.type === "stop_limit") && html`<${Price} label="触发价"
      value=${order.stop} onInput=${number("stop")} />`}
    ${order.type !== "stop" && html`<${Price} label=${order.type === "market" ? t("参考成交价") : t("价格")}
      value=${order.type === "market" ? entry : order.limit} onInput=${number("limit")} disabled=${order.type === "market"}
        action=${order.type !== "market" && html`<button type="button" title=${api.history ? api.history.label : t("取当前报价")}
          onClick=${() => set({ limit: (buying ? quote?.ask : quote?.bid) || quote?.price })}>${api.history ? t("收盘") : buying ? t("卖一") : t("买一")}</button>`} />`}

    <${Price} label=${byAmount ? t("金额（美元）") : t("股数")}
      control=${html`<button type="button" class="ticket-link" onClick=${() => setByAmount(!byAmount)}>
        <${Icon} name="refresh" size=${12} />${byAmount ? t("按股数填") : t("按金额填")}</button>`}
      value=${quantity} onInput=${setQuantity}
        aside=${byAmount ? (order.shares ? t`${integer(order.shares)} 股` : "") : notional ? usd(notional) : ""} />

    <div class="ticket-note">
      <span>订单金额</span>
      <b>${notional ? money(notional) : "—"}${weightAfter != null ? html`<span class="muted"> · ${buying ? t`买入后占净值 ${plain(Math.max(weightAfter, 0), 1)}%`
        : t`卖出后占净值 ${plain(Math.max(weightAfter, 0), 1)}%`}</span>` : ""}</b>
    </div>

    <div class="ticket-section exit-title">${buying ? t("离场") : t("止损", "order leg")}</div>
    <div class="ticket-exits">
      ${buying && html`<${Price} label="止盈价" control=${html`<input type="checkbox" checked=${order.useTakeProfit} aria-label=${t("止盈", "order leg")}
        onChange=${(event) => set({ useTakeProfit: event.target.checked, takeProfit: order.takeProfit ?? (entry ? Math.round(entry * 1.06 * 100) / 100 : null) })} />`}
        value=${order.takeProfit} onInput=${number("takeProfit")} disabled=${!order.useTakeProfit} aside=${order.useTakeProfit ? distance(reward) : ""} />`}
      <${Price} label="止损价" control=${html`<input type="checkbox" checked=${order.useStopLoss} aria-label=${t("止损", "order leg")}
        onChange=${(event) => set({ useStopLoss: event.target.checked, stopLoss: order.stopLoss ?? (stopFrom ? Math.round(stopFrom * 0.97 * 100) / 100 : null) })} />`}
        value=${order.stopLoss} onInput=${number("stopLoss")} disabled=${!order.useStopLoss} aside=${!order.useStopLoss ? ""
          : buying ? (risk != null ? distance(-risk) : "") : market && order.stopLoss ? `${t("现价", "how far from it")} ${pct((order.stopLoss / market - 1) * 100, 1)}` : ""} />
    </div>
    ${buying ? html`<div class="ticket-note">
      <span>盈亏比</span>
      <b>${ratio ? plain(ratio, 1) : "—"}${ratio && order.shares ? html`<span class="muted"> · 到止损约亏 ${money(risk * order.shares)}，目标赚 ${money(reward * order.shares)}</span>` : ""}</b>
    </div>` : html`<div class="small muted">${order.useStopLoss ? t("限价是止盈的一头，止损是另一头：两头是同一张单，一头成交，另一头由券商撤销。")
      : t("限价卖单可以带一个止损：限价是止盈的一头，止损是另一头，两头合成一张单，成交一头、另一头撤销。")}</div>`}

    <label class="ticket-field"><span class="head">有效期</span>
      <select class="select" value=${order.tif} onChange=${(event) => set({ tif: event.target.value })}>
        ${TIFS.map(([key, label]) => html`<option value=${key}>${label}</option>`)}</select></label>
    ${trading?.overnight && order.tif.endsWith("_ext") && html`<div class="small muted">${t`在 ${trading.broker}，含盘前盘后的限价单在夜盘（美东时间 20:00 到次日 4:00，周日晚到周五凌晨）也能成交。`}</div>`}

    ${[...problems, ...cautions].map((text) => html`<div class="note" key=${text}><${Icon} name="alert" /><div>${text}</div></div>`)}
    ${draft && html`<details class="ticket-basis">
      <summary>这张单是怎么拟出来的</summary>
      <ul>${[...draft.basis, ...draft.warnings].map((line) => html`<li key=${line}>${line}</li>`)}</ul>
    </details>`}

    ${trading?.enabled
      ? html`<button type="button" class="ticket-submit" disabled=${!order.shares || problems.length > 0 || preparing} onClick=${prepare}>
          <span>${preparing ? t("正在核对账户…") : trading.paper ? t`提交到 ${trading.broker} 模拟盘` : t`提交到 ${trading.broker} 实盘`}</span><span class="sub">${buying ? t("买入") : t("卖出")} ${brokerLine}</span></button>`
      : html`<button type="button" class="ticket-submit draft" onClick=${copyOrder}>
          <span>复制订单</span><span class="sub">${buying ? t("买入") : t("卖出")} ${brokerLine}</span></button>`}
    <div class="row between wrap small muted" style="gap: 6px 10px">
      <span>${trading?.enabled ? (trading.standing ? t("提交前会再让你确认一次；只有你预授权过的步骤，才会在条件满足时由系统提交。") : t("提交前会再让你确认一次；系统不会自动下单。"))
        : html`${trading?.reason || t("本系统不提交订单。")} <a href="#/settings?group=trading">去设置</a>`}</span>
      <span class="row" style="gap: 4px">
        ${trading?.enabled && html`<button type="button" class="ticket-link" onClick=${copyOrder}>复制</button>`}
        ${draft && html`<button type="button" class="ticket-link" onClick=${() => onChange(orderFromDraft(draft))}>恢复建议值</button>`}
      </span>
    </div>
    ${prepared && html`<${Confirm} symbol=${symbol} prepared=${prepared} order=${order}
      onClose=${() => setPrepared(null)} onSubmitted=${(placed) => { setPrepared(null); onSubmitted(placed); }} />`}
  </div>`;
}
