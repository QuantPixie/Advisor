// One decision at a time. The current plan gives the actions, an alert only points at one of them.
// Keep evidence nearby, and reuse the plan and desk editors for every review and confirmation.

import { api } from "./api.js";
import { Cited, Sources, SourceDrawer } from "./cite.js";
import { Announcement, WatchRecord } from "./event-watch.js";
import { ago, integer, pct, price as money } from "./format.js";
import { html, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { useTicks } from "./live.js";
import { Act, Advance, ClosingStop, Conditions, EventDecision, Follows, PositionCheck, ReviewInfo, ReviewInventory, SettlementCheck, announceable, looseLines, planSteps, restingFor, restsAsSale, standingOpen } from "./plan.js";
import { asksNow, choiceOf, EVENT_STATE, eventState, eventWhen, inOrder, lineState, lineWhen, playOf, priceLines, stepDoes, UNWATCHED } from "./plangraph.js";
import { Confirm, StandingRow, WorkingOrders, OrderTicket, orderFromDraft, prepareChange } from "./ticket.js";
import { Chip, Delta, Icon, isSample, Modal, SampleTag, Snapshot, SyncNotice, StanceBadge, toast, onDemand, useDialog, useAsync, useLive, useMeta } from "./ui.js";
import { OptionOrder, prepareTogether, TogetherConfirm, topicAsks, topics, unarranged, WaysWindow } from "./ways.js";

import { keep, kept, itemKey, LEVEL_ICON, LEVEL_TONE, offerAgain, putOff } from "./long-actions.js";

const RECENT_HOURS = 48;  // an alert older than this is no longer "what happened" when the card is opened without one
const failed = (title) => (failure) => toast({ title, body: failure.message, icon: "alert", tone: "serious", sticky: true });
const coming = (step) => step.status !== "done" && step.status !== "skipped";

const NewsDrawer = onDemand(() => import("./pages/news.js"), "NewsDrawer");

/** A separate tab or a link to the complete plan remains available for deeper analysis. */
function seePlan(symbol) {
  if (location.hash.split("?")[0].toUpperCase() === `#/STOCK/${symbol}`) {
    window.dispatchEvent(new CustomEvent("qp:stock-goto", { detail: { symbol } }));
  } else location.hash = `#/stock/${symbol}?see=plan`;
}

/** The outcomes of an event that call for an order at once, one no confirmation in advance stands for yet. */
function unsigned(plan, event) {
  const step = plan.checkpoints.find((point) => point.id === event.id);
  if (!step || event.advisory) return [];
  const armed = new Set((step.standing || []).filter(standingOpen).map((row) => row.branch));
  return event.outcomes.filter((outcome) => outcome.open && !outcome.happened && !armed.has(outcome.key) && outcome.acts.some((act) => act.advance));
}

/**
 * What a plan asks of the reader, in the order it is taken up, each with the group it belongs to:
 * `now` - an event whose time has come and a step whose moment has; `arrange` - a choice of way that
 * is theirs to make, an option order their choice calls for, a line nothing stands ready for;
 * `ahead` - an event still awaited, an outcome of which calls for an order nothing stands for yet
 * (that order can be confirmed in advance, or drafted to go out on the announcement). `working` are the
 * orders at the broker; `trading` says what the dashboard may do; `watched` holds the events already
 * signed over to an announcement, which nothing more is asked about. Nothing here is a decision: it
 * is the plan, read for what is still open.
 */
export function agenda(plan, working, trading, watched = new Set()) {
  if (!plan) return [];
  const resting = restingFor(plan, working).byStep;
  const loose = looseLines(plan, resting, trading);
  const steps = planSteps(plan).filter((step) => step.kind !== "checkpoint");
  const events = inOrder(plan.graph?.events || []);
  const says = (step) => {
    // The projected holding after every tranche is not what a sale can use today.
    const size = step.kind === "target" ? { ...step, shares: step.status === "due" ? step.order?.shares : null } : step;
    return `${lineWhen(step, plan.price)} · ${stepDoes(size, step.status === "due" && step.way !== "long_call" ? null : playOf(plan, step))}`;
  };
  const items = [];
  if (plan.settling && !plan.settlement_tracking) items.push({ key: "settlement", kind: "settlement", group: "now", label: t("看跌期权交割待核实") });
  for (const event of events.filter((row) => eventState(row) === "due")) {
    items.push({ key: itemKey("event", event.id), group: "now", kind: "answer", event,
      label: event.proposed_outcome ? t`审批建议 · ${event.what}` : asksNow(event) ? t`到价决定 · ${event.what}` : t`核对结果 · ${event.what}` });
  }
  for (const step of plan.price_checks || []) {
    if (step.result?.phase === "ready") items.push({ key: itemKey("position", step.id), group: "now", kind: "position", step, label: step.label });
  }
  for (const step of steps.filter((row) => row.status === "due")) items.push({ key: itemKey(step.kind, step.id), group: "now", kind: "step", step, label: says(step) });
  // A sale the reader's own answer calls for, until one has been sent.
  for (const event of events) {
    const outcome = event.outcomes.find((row) => row.happened && row.exit);
    if (outcome) items.push({ key: itemKey("exit", event.id), left: putOff(event.id, event.answered_at), group: "arrange", kind: "exit", event, outcome,
      label: t`按你的决定卖出 · ${event.what}` });
  }
  for (const choice of topics(plan).filter((row) => row.asked.length > 0)) {
    items.push({ key: itemKey("way", choice.topic), group: "arrange", kind: "way", topic: choice.topic, count: choice.asked.length, label: topicAsks(choice.topic) });
  }
  const optioned = new Set((plan.ways?.arrange || []).map((row) => row.step));
  const cover = plan.overlays?.plays?.find((play) => play.key === plan.ways?.arrange?.find((row) => row.step === "position")?.play);
  if (cover) items.push({ key: itemKey("way", "position"), group: "arrange", kind: "cover", play: cover, label: t("核对持仓保护订单") });
  // The lines from the one the price is nearest to: that is the one whose moment comes first.
  const near = (step) => (plan.price ? Math.abs(step.price - plan.price) : 0);
  for (const step of priceLines(plan).filter((row) => coming(row) && row.status !== "due").sort((left, right) => near(left) - near(right))) {
    // A target and the stop under it that rest as one order are offered once, under the order's own line.
    const second = !trading?.standing && step.order?.steps && step.order.steps[0] !== step.id;
    if ((loose.has(step.id) && !second && choiceOf(plan, step) !== "asked") || optioned.has(step.id)) items.push({ key: itemKey(step.kind, step.id), group: "arrange", kind: "step", step, label: says(step) });
  }
  for (const event of events.filter((row) => eventState(row) === "awaited" && !row.evidence_review && !row.followup && !row.source_watched && !watched.has(row.id))) {
    const open = unsigned(plan, event), announce = announceable(event);
    if (open.length) items.push({ key: itemKey("event", event.id), group: "ahead", kind: "event", event, open, announce, label: `${event.what} · ${eventWhen(event)}` });
  }
  return items;
}

/** The lines something already stands ready for: an order resting at the broker, or one confirmed in advance. */
function arranged(plan, working) {
  if (!plan) return [];
  const resting = restingFor(plan, working).byStep;
  const lines = planSteps(plan).filter((step) => step.kind !== "checkpoint" && coming(step))
    .map((step) => ({ step, orders: resting.get(step.id) || [], rows: (step.standing || []).filter((row) => row.status === "armed") }))
    .filter((row) => row.orders.length || row.rows.length || row.step.in_options);
  const outcomes = plan.checkpoints.filter(coming).flatMap((point) => (point.standing || []).filter((row) => row.status === "armed")
    .map((row) => ({ event: point, rows: [row] })));
  return [...lines, ...outcomes];
}

/** Whether a confirmation in advance still holds, by the newest record of it: not once it was taken back, void, expired or failed. */
function holds(plan, monitors, { target, branch }) {
  const records = branch === "watch" ? monitors.filter((row) => row.event_id === target)
    : (planSteps(plan).find((step) => step.id === target)?.standing || []).filter((row) => row.branch === branch);
  const newest = records.sort((left, right) => right.id - left.id)[0];
  return Boolean(newest) && !["revoked", "void", "expired", "failed"].includes(newest.status);
}

/** Select only an action belonging to this reminder, including the step a resolved event activated.
 * Never attach yesterday's short id to today's trade, or another open ticket to a completed step. */
function targetFor(plan, items, id) {
  const direct = items.find((item) => item.event?.id === id || item.step?.id === id);
  if (direct) return direct.key;
  if (id === "settlement" && items.some((i) => i.key === id)) return id;
  if (id === "position") return items.find((i) => i.key === itemKey("way", id))?.key ?? null;
  const event = plan?.graph?.events.find((e) => e.id === id);
  const happened = event?.outcomes.find((o) => o.happened);
  if (happened) return nextFor(items, happened);
  return null;
}

function nextFor(items, outcome) {
  const sale = items.find((item) => item.kind === "exit" && item.outcome.ref === outcome.ref);
  if (sale) return sale.key;  // what they decided on comes before the lines it brings into the plan
  for (const step of [...outcome.acts, ...outcome.lines]) {
    const match = items.find((item) => item.step?.id === step.id);
    if (match) return match.key;
  }
  return null;
}

/**
 * A dialog that others may open over: the plan's own confirmations and windows are drawn inside it,
 * and while one of them is up this one neither closes nor takes the keys. It is centred without a
 * transform, so that what opens inside it is placed against the screen and not against this box.
 */
function Sheet({ title, onClose, children }) {
  const box = useDialog(onClose);
  return html`<div class="scrim long-scrim" onClick=${onClose}></div>
    <div ref=${box} tabindex="-1" class="long-card" role="dialog" aria-modal="true" aria-label=${title}>${children}</div>`;
}

/** A numbered part of the card, named for the question it answers. */
const Part = ({ n, title, aside, children }) => html`<section class="long-part">
  <h3><span class="long-n" aria-hidden="true">${n}</span>${title}${aside && html`<span class="long-aside">${aside}</span>`}</h3>
  ${children}
</section>`;

/** What happened: the alert that brought the reader, or the newest one about the stock; else the advisory in force. */
function Happened({ alert, data, last, gain }) {
  const meta = useMeta();
  const [whole, setWhole] = useState(false);
  const { advisory, plan, position } = data;
  const stop = plan?.stop && plan.stop.price != null && coming(plan.stop) ? plan.stop : null;
  const away = (at) => (last && at ? pct((at / last - 1) * 100, 1) : "");
  const long = (alert?.body || "").length > 90 || (alert?.body || "").split("\n").length > 2;
  return html`<${Part} n="2" title="消息与行情">
    ${alert ? html`<div class="long-news">
        <div class="row wrap" style="gap: 6px 8px">
          <span class=${`sev-icon sev-${LEVEL_TONE[alert.level] || "accent"}`}><${Icon} name=${LEVEL_ICON[alert.level] || "bell"} size=${15} /></span>
          <b class="grow">${alert.title}</b>
          ${meta?.levels?.[alert.level] && html`<${Chip}>${meta.levels[alert.level]}<//>`}
          ${alert.created_at && html`<span class="small muted nowrap">${ago(alert.created_at)}</span>`}
        </div>
        ${alert.body && html`<div class=${`pre long-body${whole || !long ? "" : " clamped"}`}>${alert.body}</div>`}
        ${long && html`<button type="button" class="ticket-link" aria-expanded=${whole} onClick=${() => setWhole(!whole)}>${whole ? t("收起") : t("展开全文")}</button>`}
      </div>`
      : advisory ? html`<div class="long-news">
        <div class="row wrap" style="gap: 6px 8px"><b class="grow">${advisory.headline}</b>
          <span class="small muted nowrap">${advisory.trigger} · ${ago(advisory.created_at)}</span></div>
      </div>`
      : html`<div class="muted">这只股票还没有研判。</div>`}
    ${advisory?.analysis?.event?.what && html`<div class="small"><${Cited} text=${advisory.analysis.event.what} /></div>`}
    ${data.job && html`<div class="small muted row"><span class="spinner"></span>正在重新研判，计划可能随后更新。</div>`}
    <div class="long-facts">
      ${last != null && html`<div><span>现价</span><b class="num">${money(last)}</b></div>`}
      ${position && html`<div><span>${t("持仓", "one stock")}</span><b>${t`${integer(Math.abs(position.shares))} 股`} <${Delta} value=${gain} digits=${1} /></b></div>`}
      ${stop && html`<div><span>止损</span><b class="num">${money(stop.price)} <span class="muted small">${away(stop.price)}</span></b></div>`}
      ${advisory && html`<div><span>建议</span><b><${StanceBadge} stance=${advisory.stance} /></b></div>`}
    </div>
  <//>`;
}

/** What is expected: the events the plan waits for, the soonest first, each with where its outcomes lead. */
function Expected({ symbol, plan, items, onOpen, onAnswered }) {
  const events = inOrder(plan?.graph?.events || []).filter((event) => ["due", "awaited"].includes(eventState(event)));

  const lines = plan ? [...priceLines(plan), ...(plan.price_checks || [])].filter((step) => coming(step) && step.status !== "due") : [];
  if (!events.length) {
    return html`<${Part} n="3" title="事件预期">
      <div class="small muted">${lines.length ? t`计划里没有待定事件，跟踪 ${lines.length} 个价位。` : t("计划里没有待定事件，也没有跟踪的价位。")}</div><//>`;
  }
  return html`<${Part} n="3" title="事件预期" aside=${lines.length ? t`另跟踪 ${lines.length} 个价位` : ""}>
    ${events.map((event) => {
      const mine = items.find((item) => item.event?.id === event.id);
      const state = eventState(event);
      return html`<div class="long-event" key=${event.id}>
        <div class="row between wrap" style="gap: 4px 10px"><b>${event.what}</b>
          <span class=${`plan-status ${state === "due" ? "due" : ""}`}>${state === "due" ? EVENT_STATE.due : eventWhen(event)}</span></div>
        <div class="small" style="color: var(--ink-2)"><${Cited} text=${event.question} /></div>
        <${ReviewInfo} event=${event} />
        ${event.unwatched && html`<div class="small muted">${UNWATCHED}</div>`}
        <ul class="long-outcomes">${event.outcomes.filter((outcome) => outcome.open).map((outcome) => html`<li key=${outcome.ref}>
          <b>${outcome.label}</b>${outcome.probability != null ? html`<span class="muted">${outcome.probability}%</span>` : ""}
          <span><${Cited} text=${(event.evidence_review && outcome.review_response) || outcome.then || t("按原计划继续")} /></span></li>`)}</ul>
        ${mine && html`<div><button type="button" class="ticket-link" onClick=${() => onOpen(mine.key)}>
          ${event.proposed_outcome ? t("查看建议") : asksNow(event) ? t("去决定") : mine.kind === "answer" ? t("选定结果") : t("提前安排这件事")}<${Icon} name="chevron" size=${12} rotate=${90} /></button></div>`}
        ${!mine && event.awaited && html`<details class="ticket-basis"><summary>${event.asks ? t("提前决定") : t("更正或补充结果")}</summary>
          <${Answer} symbol=${symbol} plan=${plan} event=${event} onAnswered=${onAnswered} /></details>`}
      </div>`;
    })}
  <//>`;
}

/** Answering updates the plan. Any resulting order needs its own review. */
function Answer({ symbol, plan, event, onAnswered, override = false }) {
  const [busy, setBusy] = useState(false);
  if (event.proposed_outcome && !override) return html`<div class="stack tight">
    <${ReviewInfo} event=${event} />
    <${EventDecision} event=${event} plan=${plan} symbol=${symbol} onAnswered=${onAnswered} />
    <details class="ticket-basis"><summary>更正或补充结果</summary>
      <${Answer} symbol=${symbol} plan=${plan} event=${event} onAnswered=${onAnswered} override /></details>
  </div>`;
  const say = async (outcome) => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await api.post(`/stocks/${symbol}/plan/events/${event.id}`, {
        outcome: outcome.key, advisory_id: plan.advisory_id, expected_status: event.status,
      });
      onAnswered(event, outcome, result.changes);
    } catch (failure) {
      failed(t("没有记上"))(failure);
      setBusy(false);
    }
  };
  if (event.asks) return html`<div class="stack tight">
    <b><${Cited} text=${event.question} /></b>
    ${asksNow(event) && html`<div class="small">${event.verdict?.reasoning}</div><${ReviewInventory} plan=${plan} />`}
    ${event.outcomes.filter((o) => o.open).map((o) => html`<div class="long-choice" key=${o.ref}>
      <div class="grow">
        <b>${o.label}</b>
        <div class="small"><${Cited} text=${o.review_response || o.then || t("按原计划继续")} /></div>
        <${Follows} outcome=${o} />
      </div>
      <button data-try type="button" class="btn" disabled=${busy} onClick=${() => say(o)}>${t`选定 · ${o.label}`}</button>
    </div>`)}
    <div class="small muted">选定后只更新计划。卖出和撤单都要你另行确认。</div>
    <${Conditions} event=${event} />
  </div>`;
  return html`<div class="stack tight">
    <b><${Cited} text=${event.question} /></b>
    ${event.verdict?.reasoning && html`<div class="small"><${Cited} text=${event.verdict.reasoning} /></div>`}
    <div class="small muted">自行指定结果将更新计划，并撤销这件事尚未执行的预授权。订单另行确认。</div>
    ${event.outcomes.filter((o) => o.open).map((o) => html`<div class="long-choice" key=${o.ref}>
      <div class="grow">
        ${o.evidence && html`<div><${Cited} text=${o.evidence} /></div>`}
        <div class="small"><${Cited} text=${o.then || t("按原计划继续")} /></div>
      </div>
      <button data-try type="button" class="btn" disabled=${busy} onClick=${() => say(o)}>确认结果 · ${o.label}</button>
    </div>`)}
    ${!event.evidence_review && html`<div class="small muted">证据不足时可以稍后处理，这件事会保留在待办里。</div>`}
  </div>`;
}

/** Choose a trigger before reviewing one order. Never imply that a model opinion can dispatch. */
function Ahead({ symbol, plan, item, trading, watches, onChanged, onSkip, onAnswered }) {
  const { event, open, announce } = item;
  const step = plan.checkpoints.find((point) => point.id === event.id);
  const scheduled = trading?.standing && ["indicator", "model"].includes(event.route);
  const blocked = watches.blocked_reason;
  const source = announce && !blocked && trading?.standing;
  const [picked, setPicked] = useState(null);
  const [mode, setMode] = useState(source && event.filing_form ? "source" : "schedule");
  const shown = open.find((o) => o.key === picked) || open[0];
  const filing = source && mode === "source";
  if (mode === "manual") return html`<${Answer} symbol=${symbol} plan=${plan} event=${event} onAnswered=${onAnswered} />
    <button type="button" class="ticket-link" onClick=${() => setMode("schedule")}>返回提前安排</button>`;
  return html`<div class="stack tight">
    <b><${Cited} text=${event.question} /></b>
    ${source && html`<div class="segmented">
      <button type="button" class=${filing ? "on" : ""} onClick=${() => setMode("source")}>事件狙击</button>
      <button type="button" class=${!filing ? "on" : ""} onClick=${() => setMode("schedule")}>${scheduled ? t("按计划时间检查") : t("保留最终决定")}</button>
    </div>`}
    ${filing ? html`<${Announcement} noCik=${!watches.cik} symbol=${symbol} plan=${plan} event=${event} onChanged=${onChanged} onClose=${() => setMode("schedule")} />`
      : html`<div class="small muted">${scheduled
        ? (event.route === "indicator" ? t("到时系统检查指标，只有符合你批准的条件才会提交订单。") : t("到时由模型判断结果。判断可能有误，只有你批准的分支可以触发订单。"))
        : event.evidence_review ? t("这项复核只提供判断和依据，不会触发预授权。") : event.route === "review" ? t("模型可以核对消息。当前设置下，模型的判断不能触发订单，还需要你确认。")
          : t("当前设置保留由你决定的方式，操作前请先查看计划建议。")}</div>
        ${open.map((o) => html`<div class=${`long-branch${o === shown ? " on" : ""}`} key=${o.ref}>
          <button type="button" class="long-branch-head" aria-expanded=${o === shown} onClick=${() => setPicked(o.key)}>
            <span><span class="muted">如果结果是</span> <b>${o.label}</b>${o.probability != null ? html` <span class="muted">${o.probability}%</span>` : ""}</span>
            <span class="small">${o.acts.map((act) => stepDoes(act)).join(t("；"))}</span>
          </button>
          ${o === shown && o.acts.filter((act) => act.advance).map((act) => html`<div class="stack tight" key=${act.id}>
            ${act.why && html`<div class="small"><${Cited} text=${act.why} /></div>`}
            ${scheduled && html`<${Advance} symbol=${symbol} advisoryId=${plan.advisory_id} reference=${plan.price} target=${event.id} branch=${o.key} template=${act.advance} standing=${step?.standing}
              when=${t`结果是“${o.label}”时`} estimate=${act.shares} trading=${trading} inline onChanged=${onChanged} />`}
          </div>`)}
        </div>`)}
        ${announce && blocked && html`<details class="ticket-basis"><summary>为什么不能按公告触发</summary><div>${blocked} <a href="#/settings?group=trading">设置</a></div></details>`}
        ${!scheduled && !event.evidence_review && !(announce && blocked) && (!trading?.standing || event.route === "review") && html`<a href="#/settings?group=trading" class="ticket-link">查看预授权设置</a>`}`}
    <div class="row wrap long-later">
      <button data-try type="button" class="btn small" onClick=${onSkip}>暂不授权，到时再决定</button>
      <button data-try type="button" class="ticket-link" onClick=${() => setMode("manual")}>补充已知结果</button>
    </div>
  </div>`;
}

/** The sale the reader's answer calls for. It is theirs to check, change and confirm like any other. */
function Exit({ item, buys, onDraft, onOrders, onSkip }) {
  const { exit } = item.outcome;
  return html`<div class="stack tight">
    <b>${!exit.shares ? t("股数由你在拟单里填写。") : exit.limit_price == null ? t`卖出 ${integer(exit.shares)} 股，限价由你在拟单里填写。`
      : t`限价 ${money(exit.limit_price)} 卖出 ${integer(exit.shares)} 股`}</b>
    ${[...exit.basis, ...exit.warnings].map((line) => html`<div class="small" key=${line}>${line}</div>`)}
    <div class="row wrap">
      <button data-try type="button" class="btn primary small" onClick=${onDraft}>核对卖出单</button>
      <button data-try type="button" class="ticket-link" onClick=${onSkip}>暂不卖出</button>
    </div>
    ${buys > 0 && html`<div class="small">${t`券商还有 ${buys} 笔买单没有成交，更新计划不会撤单。`}
      <button type="button" class="ticket-link" onClick=${onOrders}>去撤单</button></div>`}
  </div>`;
}

/** A sale to draft where the plan does not say how much: at the bid of the moment, the shares left to the reader. */
function saleAtMarket({ quote, market }) {
  const last = quote?.price ?? market?.price, price = quote?.bid || last || null;
  const source = quote?.bid ? [] : [price ? t("暂时没有买一价，限价取自最近成交价，提交前请核对。") : t("暂时没有报价，请自行填写限价。")];
  return { side: "sell", type: "limit", limit_price: price, stop_price: null, shares: null, take_profit: null, stop_loss: null, time_in_force: "day",
    basis: quote?.bid ? [t("限价取当前买一价，避免成交价滑出预期。")] : [], warnings: [t("计划没有写明卖出多少股，请自行填写。"), ...source] };
}

/** The full ticket, still over the reminder. An independent order cannot settle a different step. */
function ManualTicket({ symbol, data, step, onClose, onChanged }) {
  const [order, edit] = useState(() => orderFromDraft(step.order));
  const submitted = async (placed) => {
    if (step.id && placed.status !== "awaiting_approval" && order.side === step.order.side && !restsAsSale(step)) {
      await api.post(`/stocks/${symbol}/plan/steps/${step.id}`, { status: "done", advisory_id: data.plan.advisory_id }).catch(failed(t("没有记上")));
    }
    onClose();
    onChanged(placed);
  };
  return html`<${Modal} title=${t`${symbol} · 手动拟单`} onClose=${onClose}>
    <${OrderTicket} symbol=${symbol} order=${order} onChange=${edit} draft=${step.order} quote=${data.quote}
      account=${data.account} position=${data.position} capPct=${data.advisory?.analysis.position_cap_pct}
      trading=${data.trading} onSubmitted=${submitted} />
  <//>`;
}

/** One thing to do, folded to a line or open with what does it. */
function Item({ item, open, onToggle, children }) {
  const state = item.kind === "exit" ? ["due", t("待下单")]
    : item.group === "now" ? ["due", item.event?.proposed_outcome || item.kind === "position" ? t("待批准")
    : item.kind === "answer" ? (asksNow(item.event) ? t("待你决定") : t("等结果")) : item.step?.price == null ? t("该处理了") : t("到价了")]
    : item.group === "ahead" ? ["", t("可提前安排")]
    : ["loose", t("待你决定")];
  return html`<div class=${`long-item${open ? " open" : ""}`} data-item=${item.key}>
    <button type="button" class="long-item-head" aria-expanded=${open} onClick=${onToggle}>
      <span class="grow">${item.label}</span>
      <span class=${`plan-status ${state[0]}`}>${state[1]}</span>
      <${Icon} name="chevron" size=${13} rotate=${open ? 90 : 0} />
    </button>
    ${open && html`<div class="long-item-body">${children}</div>`}
  </div>`;
}

/** Separate the thesis from execution. A plan line alone does not establish a broker order. */
function DecisionBasis({ step, plan, advisory, working, trading }) {
  const why = step.why || step.order?.basis?.[0] || advisory?.headline;
  const invalid = advisory?.analysis?.action?.invalidation_price;
  const stop = plan.stop;
  const standing = stop?.standing?.filter(standingOpen) || [];
  const resting = stop && restingFor(plan, working).byStep.get(stop.id)?.length;
  const mode = !stop ? t("计划未设止损。")
    : standing.some((row) => row.status !== "armed") ? t("止损订单待核实，请查回执。")
    : standing.length ? trading?.standing && trading?.enabled ? t("已预授权，满足条件后核对并提交。") : t("已有预授权，自动提交已关闭。")
    : resting ? "" : !coming(stop) ? t("这一步已结束。") : t("计划只提醒，未预授权。");
  return html`<div class="small step-basis">
    ${why && html`<div><b>依据</b> · <${Cited} text=${why} /></div>`}
    <div>${invalid ? t`跌破 ${money(invalid)}，原判断失效。` : t("研判未给出失效位。")}</div>
    <div>${stop && html`<b>止损 · ${lineWhen(stop)}</b> `}${mode}
      ${resting > 0 && html`<span>有对应的券商挂单，请核对数量。</span>`}</div>
  </div>`;
}

const settled = (event, outcome) => (event.asks ? t`已选定 · ${outcome.label}` : t`已确认结果 · ${outcome.label}`);

/** One current decision, followed by the rest of the plan. The selection stays put on live updates. */
function Decisions({ symbol, data, orders, watches, alert, specific, focus, stale, answer, changed, onClose }) {
  const { plan, trading } = data;
  const { working = [], unsettled = [], history = [] } = orders;
  const id = plan?.advisory_id;
  const monitors = watches.watches.filter((row) => row.advisory_id === id);
  const signed = monitors.filter((row) => row.status === "armed");
  const [, redraw] = useState(0);
  useLive(["kept"], () => { setTogether(null); redraw((n) => n + 1); }, 0);
  const left = kept(symbol, id);
  const every = agenda(plan, working, trading, new Set(signed.map((row) => row.event_id)));
  const items = every.filter((item) => item.group === "now" || !left.has(item.left || item.key));
  const aside = every.filter((item) => !items.includes(item));
  const ready = arranged(plan, working);
  const related = stale ? null : specific ? alert?.plan_step : /^(e:|s:v)/.test(focus || "") ? focus.slice(2) : null;
  const reading = plan?.graph?.events.find((row) => row.id === related && (row.evidence_review || row.followup));
  const position = plan?.price_checks?.find((line) => line.id === related);
  const [open, setOpen] = useState(() => {
    if (stale || answer) return null;
    if (focus) return focus;
    if (related) return targetFor(plan, items, related);
    return specific && !alert?.prompt ? null : items[0]?.key ?? null;
  });
  const [said, setLatest] = useState(() => {
    if (!answer || stale) return null;
    const event = plan?.graph?.events.find((row) => row.id === answer.event);
    const outcome = event?.outcomes.find((row) => (row.happened || event.asks) && row.key === answer.key);
    return outcome ? { outcome, word: settled(event, outcome), changes: answer.changes } : null;
  });
  const [deciding, setDeciding] = useState(null);
  const [draft, setDraft] = useState(null);
  const [together, setTogether] = useState(null);
  const [preparing, setPreparing] = useState(false);
  const [changing, setChanging] = useState(null);
  const records = useRef(null);
  const top = useRef(null);
  const seen = useRef(data);
  seen.current = data;
  const receipt = useRef(said);
  receipt.current = said;
  const waiting = said?.before === data;
  // What was confirmed in advance is said for as long as it holds in the plan as last read. The service
  // tells the page of a change before it answers the request for it, so a late answer proves nothing.
  // Once it no longer holds it is forgotten, and the same step confirmed again has a receipt of its own.
  const lapsed = Boolean(said?.armed) && !waiting && !holds(plan, monitors, said.armed);
  const latest = lapsed ? null : said;
  useEffect(() => { if (lapsed) setLatest((now) => (now === said ? null : now)); }, [lapsed]);
  // A decision to sell that is changed elsewhere takes what was said of it here, and its ticket, with it.
  // A ticket is of one answer: it goes as well when that is given anew, or its sale is put off.
  const decided = draft?.answer || (!waiting && latest?.outcome?.sells && latest.outcome.ref);
  const chosen = decided && plan?.graph?.events.find((event) => event.outcomes.some((row) => row.ref === decided && row.happened));
  const undone = !!decided && (!chosen || (!!draft?.answer && (draft.left !== putOff(chosen.id, chosen.answered_at) || left.has(draft.left))));
  useEffect(() => {
    if (!undone) return;
    setDraft(null);
    setLatest(null);
    show(targetFor(plan, items, decided.split(".")[0]));
    toast({ title: t("这个决定已在别处更改，卖出单不再有效。"), icon: "info", tone: "accent" });
  }, [undone]);
  const active = !waiting && items.find((item) => item.key === open);
  const locked = unsettled.length > 0 || (orders.unreadable && trading?.enabled);
  const batch = plan && !locked ? unarranged(plan, looseLines(plan, restingFor(plan, working).byStep, trading), trading, left) : [];
  const pending = monitors.filter((row) => row.disagreement || (row.event_id === related && !active && !latest && !stale));
  const hidden = related && aside.find((item) => item.event?.id === related || item.step?.id === related);
  const followUp = latest?.outcome && !waiting ? nextFor(items, latest.outcome) : null;
  const show = (key) => {
    setOpen(key);
    top.current?.closest(".long-card")?.scrollTo({ top: 0 });
  };
  // Only follow the chosen outcome. No other ticket is a continuation of a manual check.
  useEffect(() => {
    if (!latest || waiting) return;
    if (latest.outcome) show(followUp);
    else show(items.find((item) => item.key !== latest.key)?.key ?? items[0]?.key ?? null);
  }, [latest, waiting]);
  const completed = (word, detail = {}) => {
    setLatest({ word, key: active?.key, before: seen.current, ...detail });
    setOpen(null);
    changed();
  };
  const answered = (event, outcome, changes) => {
    if (outcome) offerAgain(symbol, id, event.id);
    completed(outcome ? settled(event, outcome) : t("已维持原计划。"), { event, outcome, changes });
  };
  const finished = (result) => {
    if (!result?.status) return changed();
    // Something decided while a confirmation was still unanswered keeps its receipt. The confirmation is listed below.
    if (result.status === "armed" && receipt.current && receipt.current !== said) return changed();
    const words = { skipped: t("已否决这一步"), done: t("已记为自行处理"), armed: t("已预授权"),
      awaiting_approval: t("等待券商 App 审批，请勿重复下单。") };
    if (result.step && active?.step?.id === result.step) {
      completed(words[result.status], { marked: { ...result, label: active.label, id } });
    } else completed(words[result.status] || t("已提交到券商，成交以券商回执为准。"),
      { armed: result.status === "armed" && { target: result.target, branch: result.branch } });
  };
  const marked = latest?.marked;
  const recorded = marked && !waiting && marked.id === id && planSteps(plan).find((step) => step.id === marked.step && step.status === marked.status);
  const [restoring, setRestoring] = useState(false);
  const restore = () => {
    setRestoring(true);
    api.post(`/stocks/${symbol}/plan/steps/${marked.step}`, { status: "waiting", advisory_id: marked.id })
      .then(() => completed(t("已恢复等待。原预授权不会恢复。")), failed(t("没有记上")))
      .finally(() => setRestoring(false));
  };
  const leave = (item, on = true) => {
    keep(symbol, id, item.left || item.key, on);
    setLatest(null);
    show(on ? items.find((other) => other !== item)?.key ?? null : item.key);
  };
  const checkTogether = async () => {
    setPreparing(true);
    await prepareTogether(symbol, batch, id).then((prepared) => { setDeciding(null); setTogether(prepared); }, failed(t("这几张单没有通过核对")));
    setPreparing(false);
  };
  const toOrders = () => { records.current.open = true; records.current.scrollIntoView({ block: "nearest" }); };
  const body = (item) => (item.kind === "answer" ? html`<${Answer} symbol=${symbol} plan=${plan} event=${item.event} onAnswered=${answered} />`
    : item.kind === "position" ? html`<${PositionCheck} symbol=${symbol} line=${item.step} plan=${plan} trading=${trading} onChanged=${finished} />`
    : item.kind === "event" ? html`<${Ahead} symbol=${symbol} plan=${plan} item=${item} trading=${trading} watches=${watches}
        onChanged=${finished} onAnswered=${answered} onSkip=${() => leave(item)} />`
    : item.kind === "exit" ? html`<${Exit} item=${item} buys=${working.filter((order) => order.side === "buy").length}
        onDraft=${() => setDraft({ order: item.outcome.exit, answer: item.outcome.ref, left: item.left })} onOrders=${toOrders} onSkip=${() => leave(item)} />`
    : item.kind === "settlement" ? html`<${SettlementCheck} symbol=${symbol} plan=${plan} onChanged=${changed} />`
    : item.kind === "way" ? html`<div class="stack tight">
        <div class="small">${t`${item.count} 步可选正股或期权。先比较订单、成本和风险。`}</div>
        <div><button type="button" class="btn primary small" onClick=${() => setDeciding(item.topic)}><${Icon} name="layers" size=${13} />比较并决定</button></div></div>`
    : item.kind === "cover" ? html`<${OptionOrder} symbol=${symbol} play=${item.play} trading=${trading} onChanged=${changed} />`
    : html`<${DecisionBasis} step=${item.step} plan=${plan} advisory=${data.advisory} working=${working} trading=${trading} />
      <${Act} symbol=${symbol} step=${item.step} plan=${plan} orders=${restingFor(plan, working).byStep.get(item.step.id) || []}
        trading=${trading} inline onDraft=${setDraft} onOrders=${toOrders} onChanged=${finished} onDecide=${setDeciding} onLater=${() => leave(item)} />
      ${item.group !== "now" && html`<div class="row wrap long-later">
        ${!(trading?.standing && item.step.advance && (item.step.how === "watch" || item.step.how === "rest") && (!item.step.way || item.step.way === "stock"))
          && html`<button data-try type="button" class="ticket-link" onClick=${() => leave(item)}>暂不授权，到价只提醒</button>`}
        ${item.step.order && !item.step.in_options && (!item.step.way || item.step.way === "stock") && html`<button data-try type="button" class="ticket-link" data-manual-draft=${item.step.id} onClick=${() => setDraft(item.step)}>
          <${Icon} name="doc" size=${12} />现在手动拟单</button>`}
      </div>`}`);
  const entry = (item) => html`<${Item} key=${item.key} item=${item} open=${item === active}
    onToggle=${() => show(item === active ? null : item.key)}>${item === active && body(item)}<//>`;
  const broker = html`<${WorkingOrders} symbol=${symbol} orders=${working} unsettled=${unsettled} history=${history}
    unreadable=${orders.unreadable} canCancel=${trading?.enabled} onChanged=${changed}
    onReprice=${!locked && trading?.replaces && (async (row, prices) => setChanging(await prepareChange(symbol, row, prices)))} />`;
  return html`<div ref=${top} class="long-actions">
    <${Part} n="1" title="现在要做什么" aside=${items.length && !locked ? t`${items.length} 件待处理` : ""}>
      ${data.advisory?.context?.consistency?.conflicts?.length > 0 && html`<div class="note" role="status">
        <${Icon} name="alert" /><div>系统发现结论与建议的方向不一致。建议暂缓新增操作，可在完整计划中重新研判。</div></div>`}
      ${stale && html`<div class="note" role="status"><${Icon} name="refresh" /><div>原提醒或计划已失效。请从当前计划重新选择操作。</div></div>`}
      ${latest && html`<div class="long-done" role="status"><${Icon} name="check" size=${15} /><div>
        <b>${latest.word}</b>
        ${marked && html`<div class="small">${marked.label}</div>
          <div class="small">${marked.voided == null ? t("请核对这一步的预授权记录。") : marked.voided
            ? t`已作废 ${marked.voided} 笔预授权。` : t("本次未作废预授权。")}
            ${t("恢复等待不会恢复预授权。更改步骤不会撤单，在途订单仍可能成交。")}</div>
          ${recorded && html`<div class="small">${locked || recorded.standing?.some((row) => standingOpen(row) && row.status !== "armed")
            ? t("订单状态待核实，请先查看回执。") : restingFor(plan, working).byStep.get(recorded.id)?.length
              ? t("这一步仍有券商挂单。") : t("当前未见对应挂单，成交以券商回执为准。")}</div>
            <button type="button" data-restore class="btn small" disabled=${restoring} onClick=${restore}>恢复为等待</button>`}`}
        ${latest.changes?.map((line) => html`<div class="small" key=${line}>${line}</div>`)}
        ${waiting ? html`<span class="spinner"></span>` : !locked && html`<div class="small">${active ? (!latest.outcome && t`下一步 · ${active.label}`)
          : latest.outcome && !followUp ? t("这次核对没有需要你继续确认的订单。") : items.length ? t("其余的在下面。") : t("需要你处理的都处理完了。")}</div>`}
      </div></div>`}
      ${pending.map((monitor) => html`<${WatchRecord} key=${monitor.id} symbol=${symbol} monitor=${monitor} onChanged=${changed} />`)}
      ${locked ? html`${broker}
          ${!stale && !latest && html`<${ReadOnlyFinding} plan=${plan} step=${related} />`}
          <div><button class="btn small" onClick=${changed}>重新核对订单</button></div>`
        : !waiting && html`
          ${reading && !latest && active?.event?.id !== related && html`<div class="stack tight">
            <b>${reading.what}</b><${ReviewInfo} event=${reading} />
            ${reading.outcomes.some((o) => o.happened) && html`<${ReviewInventory} plan=${plan} />`}</div>`}
          ${plan?.settlement_tracking && html`<${SettlementCheck} symbol=${symbol} plan=${plan} onChanged=${changed} />`}
          ${position && !latest && !targetFor(plan, items, related) && html`<${PositionCheck} symbol=${symbol} line=${position}
            plan=${plan} trading=${trading} onChanged=${finished} onDraft=${() => setDraft({ order: saleAtMarket(data) })} />`}
          ${specific && related && !reading && !position && !latest && !pending.length && related !== "settlement" && !targetFor(plan, items, related) && (hidden
            ? html`<div class="row between wrap small">${hidden.label}<button data-try type="button" class="btn small" onClick=${() => leave(hidden, false)}>重新安排</button></div>`
            : html`<div class="small muted">这条提醒对应的步骤目前没有待确认的操作。</div>`)}
          ${!plan && html`<div class="muted">${data.advisory ? t("这份研判没有下单步骤。") : t("还没有研判，也就没有操作计划。")}</div>`}
          ${plan && !items.length && !pending.length && !reading && !position && !plan.settling && html`<div class="long-calm"><${Icon} name="check" size=${16} />
            <div><b>现在没有要处理的</b><div class="small muted">${aside.length ? t("其余项目将按你的设置跟踪。")
              : t("系统会跟踪计划。只有已确认的订单才会提交。")}</div></div></div>`}
          ${active && entry(active)}
          ${batch.length > 1 && html`<div class="row wrap"><button data-try type="button" class="btn small" data-check-batch disabled=${preparing} onClick=${checkTogether}>
            ${preparing ? html`<span class="spinner"></span>` : html`<${Icon} name="layers" size=${13} />`}${t`核对这 ${batch.length} 张单，一次预授权`}</button></div>`}
          ${items.length > (active ? 1 : 0) && html`<div class="long-group">
            <div class="long-group-head">${active ? t("其他待办") : t("当前计划的待办")}</div>
            ${items.filter((item) => item !== active).map(entry)}
          </div>`}
          ${aside.length > 0 && html`<details class="long-ready long-aside-list"><summary>按你的选择不再询问 ${aside.length} 条</summary>
            <div class="stack tight"><span class="small muted">仅在此浏览器和当前计划中生效，可随时重新安排。</span>
              ${aside.map((item) => html`<div class="row between wrap small" key=${item.key}>
                <span>${item.label}</span><button data-try type="button" class="ticket-link" onClick=${() => leave(item, false)}>重新安排</button></div>`)}</div>
          </details>`}
          ${ready.length + signed.length > 0 && html`<details class="long-ready long-arranged"><summary>已安排 ${ready.length + signed.length} 条</summary>
            <div class="stack tight">
              ${signed.filter((row) => !pending.includes(row)).map((monitor) => html`<${WatchRecord} key=${monitor.id} symbol=${symbol} monitor=${monitor} onChanged=${changed} />`)}
              ${ready.map((row) => html`<div class="stack tight" key=${row.step?.id || row.rows[0].id}>
                <div class="row between wrap small">${row.event ? `${row.event.what} · ${row.rows[0].condition}` : html`<span>${lineWhen(row.step, plan.price)} · ${stepDoes(row.step)}</span>
                  <span class="plan-status">${lineState(row.step, row.orders, false, choiceOf(plan, row.step))[1]}</span>`}</div>
                ${row.rows.map((filed) => html`<${StandingRow} key=${filed.id} symbol=${symbol} row=${filed} onChanged=${changed} />`)}
              </div>`)}
            </div>
          </details>`}
          ${working.length + history.length > 0 && html`<details class="long-ready" ref=${records}><summary>券商挂单与提交记录</summary>${broker}</details>`}`}
    <//>
    <details class="long-context" open=${!plan || (!active && !latest && !reading && !position && !!alert)}>
      <summary>查看消息、行情和事件预期</summary>
      <${Happened} alert=${alert} data=${data} last=${data.quote?.price ?? data.market?.price} gain=${data.position?.unrealised_pct} />
      <${Expected} symbol=${symbol} plan=${plan} items=${items} onOpen=${show} onAnswered=${answered} />
      ${plan?.price_checks?.filter((line) => line !== position && line.result?.phase !== "ready").map((line) =>
        html`<${PositionCheck} key=${line.id} symbol=${symbol} line=${line} plan=${plan} trading=${trading} onChanged=${finished} compact />`)}
    </details>
    <footer class="long-foot">
      <span class="small muted grow">每笔订单须当场确认或预授权。关掉卡片不会改动任何已确认的内容。</span>
      <button type="button" class="btn" onClick=${onClose}>${items.length ? t("稍后处理") : t("完成")}</button>
    </footer>
    ${changing && !locked && html`<${Confirm} symbol=${symbol} prepared=${changing} change onClose=${() => setChanging(null)}
      onSubmitted=${() => { setChanging(null); changed(); }} />`}
    ${draft && !undone && !locked && html`<${ManualTicket} symbol=${symbol} data=${data} step=${draft} onClose=${() => setDraft(null)} onChanged=${finished} />`}
    ${deciding && !locked && html`<${WaysWindow} key=${deciding} symbol=${symbol} plan=${plan} topic=${deciding} trading=${trading} items=${batch}
      onClose=${() => setDeciding(null)} onChanged=${changed} onTogether=${checkTogether} />`}
    ${together && !locked && html`<${TogetherConfirm} symbol=${symbol} prepared=${together} onClose=${() => setTogether(null)}
      onDone=${() => { setTogether(null); changed(); }} />`}
  </div>`;
}

/** The evidence can arrive before the broker. Never expose a control from an incomplete view. */
function ReadOnlyFinding({ plan, step, checking = false }) {
  const event = plan?.graph?.events?.find((p) => step ? p.id === step && (p.evidence_review || p.followup) : p.proposed_outcome);
  const choice = event?.outcomes?.find((o) => o.key === event.proposed_outcome);
  const line = plan?.price_checks?.find((p) => step ? p.id === step : p.result?.phase === "ready");
  if (!event && !line?.result?.advice) return checking ? html`<div class="empty"><span class="spinner"></span></div>` : null;
  return html`<div class="long-finding stack tight" role="status">
    <b>${event?.what || line?.label}</b>
    ${event ? html`<div class="review-panel small">
      ${choice && html`<div class="review-finding">${choice.label} · <${Cited} text=${choice.review_response || choice.then} /></div>`}
      ${event.review?.review?.verdict?.reasoning || event.observation?.detail || event.verdict?.reasoning || eventWhen(event)}
      <${ClosingStop} row=${event.review} />
    </div>` : html`<div class="review-panel">${line.result.advice}</div>`}
    <div class="row small muted">${checking && html`<span class="spinner"></span>`}
      ${checking ? t("正在核对订单和授权，稍后可决定。") : t("订单状态仍未核清，建议暂缓操作。")}</div>
  </div>`;
}

/** Load one coherent view. On a failed read, do not keep offering the old confirmation. */
export function LongCard({ symbol, alert: brought, alertId, focus, planId, linkedStep, answered, onClose }) {
  const [early, setEarly] = useState(null);
  const generation = useRef(0);
  const view = useAsync(async () => {
    const current = ++generation.current;
    setEarly(null);
    const stock = api.get(`/stocks/${symbol}?card=true`).then((row) => {
      if (generation.current === current && row.symbol === symbol) setEarly(row);
      return row;
    });
    const [data, orders, watches] = await Promise.all([
      stock, api.get(`/stocks/${symbol}/orders?card=true`), api.get(`/stocks/${symbol}/event-watch`),
    ]);
    return { data, orders, watches };
  }, [symbol]);
  const recent = useAsync(async () => {
    if (brought) return brought;
    if (answered) return null;
    const list = await api.get(alertId ? `/alerts?alert_id=${alertId}` : "/alerts?limit=30");
    return list.items.find((row) => row.symbol === symbol
      && (linkedStep == null || (row.advisory_id === planId && row.plan_step === linkedStep))
      && (!focus || (row.plan_step && focus.endsWith(`:${row.plan_step}`))) && (alertId ? row.id === alertId
      : Date.now() - new Date(row.created_at).getTime() < RECENT_HOURS * 3600 * 1000)) || null;
  }, [symbol, alertId, focus, answered, planId, linkedStep]);
  const { data, orders, watches } = view.data || {};
  const plan = data?.plan;
  const tick = useTicks()(symbol, view.at);
  const first = useRef(undefined);
  const [source, setSource] = useState(null);
  const specific = !!(brought || alertId);
  const alert = specific || recent.data?.advisory_id === plan?.advisory_id ? recent.data : null;
  const problem = view.error || (specific && recent.error);
  const replacing = early && data && early.plan?.advisory_id !== plan?.advisory_id;
  const loaded = data && !recent.loading && !problem && !replacing;
  const earlyStep = specific ? alert?.plan_step : focus?.slice(2);
  const matching = early?.symbol === symbol && !answered && !replacing
    && (!specific || (alert?.symbol === symbol && alert?.advisory_id === early.plan?.advisory_id))
    && (planId == null || planId === early.plan?.advisory_id);
  if (loaded && first.current === undefined) first.current = plan?.advisory_id ?? null;
  const stale = (specific && (!alert || (alert.advisory_id && alert.advisory_id !== plan?.advisory_id)))
    || (planId != null && planId !== plan?.advisory_id) || first.current !== (plan?.advisory_id ?? null);
  useLive(["advisory", "orders", "plan", "job", "alert"], view.reload, 0, (detail) => !detail?.symbol || detail.symbol === symbol);
  useLive(["settings", "reconnected"], view.reload, 0);
  const changed = () => { view.reload(); window.dispatchEvent(new CustomEvent("qp:acted", { detail: { symbol } })); };
  useEffect(() => {
    if (!loaded || !specific || !alert?.id || alert.read_at) return;
    if (!api.readOnly) api.post("/alerts/read", { ids: [alert.id] }).then(() => window.dispatchEvent(new Event("qp:alerts-read")), () => {});
  }, [loaded, alert?.id]);
  const reading = tick ?? data?.quote ?? data?.market;
  const sample = isSample(data?.advisory?.model);
  const context = data?.advisory?.context;
  const cited = { sources: context?.sources || {}, open: (_, picked) => setSource(picked) };
  return html`<${Snapshot.Provider} value=${view}><${Sheet} title=${t`${symbol} 操作卡片`} onClose=${onClose}>
    <header class=${`long-head${sample ? " sampled" : ""}`}>
      <div class="grow"><b class="long-symbol">${symbol}</b><span class="muted clip">${data?.name}</span>${sample && html` <${SampleTag} />`}</div>
      ${reading && html`<span class="long-price">${reading.price != null && html`<b class="num">${money(reading.price)}</b>`}
        ${reading.change_pct != null && html`<${Delta} value=${reading.change_pct} />`}</span>`}
      ${plan && html`<button type="button" data-full-plan class="btn small ghost" onClick=${() => { onClose(); seePlan(symbol); }}>完整计划<${Icon} name="chevron" size=${13} /></button>`}
      <button type="button" class="btn ghost icon" onClick=${onClose} aria-label="关闭"><${Icon} name="x" /></button>
    </header>
    ${!problem && html`<${SyncNotice} />`}
    ${specific && alert && html`<div class="long-trigger"><${Icon} name=${LEVEL_ICON[alert.level] || "bell"} size=${15} />
      <div><b>${alert.title}</b>${alert.body && (alert.level === "urgent" || problem
        ? html`<div class="pre small">${alert.body}</div>`
        : html`<details class="small"><summary>查看提醒原文</summary><div class="pre">${alert.body}</div></details>`)}</div></div>`}
    ${problem ? html`<div class="note" role="alert"><${Icon} name="alert" /><div>${problem.status === 404 ? t`${symbol} 不在自选中，没有可以处理的计划。` : problem.message}</div></div>
      <div class="row wrap"><button type="button" class="btn" onClick=${() => { view.reload(); recent.reload(); }}>重试</button>
        <a class="btn" href="#/alerts" onClick=${onClose}>查看全部提醒</a></div>`
      : data?.split_at ? html`<div class="note" role="alert"><div>
          <b>疑似拆股或合股，旧计划已暂停。</b>
          <p>请立即核对股数、报价、保护措施和券商挂单。已提交的订单未撤销。核实后请重新研判并按新计划重新授权。</p>
          <a class="btn" href=${`#/stock/${symbol}`} onClick=${onClose}>查看个股</a>
        </div></div>`
      : !loaded ? html`<${ReadOnlyFinding} plan=${matching ? early.plan : null} step=${earlyStep} checking />`
      : html`<${Sources.Provider} value=${cited}>
          <${Decisions} key=${JSON.stringify([plan?.advisory_id, plan?.budget?.multiplier, plan?.budget?.lots, plan?.budget?.target_shares])}
            symbol=${symbol} data=${data} orders=${orders} watches=${watches} alert=${alert} specific=${specific} focus=${focus} stale=${stale} answer=${answered} changed=${changed} onClose=${onClose} />
          ${source && (source.kind === "news" ? html`<${NewsDrawer} id=${source.id} onClose=${() => setSource(null)} />`
            : html`<${SourceDrawer} source=${source} writtenAt=${data.advisory?.created_at} evidence=${context?.evidence?.[source.section]} onClose=${() => setSource(null)} />`)}
        <//>`}
  <//><//>`;
}
