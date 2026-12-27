// How a step of the plan is carried out is the reader's to choose: in shares, which is the plan's own
// order for it, or with the use of options that is its counterpart - a put sold at a tranche's price,
// a call bought in place of its shares, a call sold at a target, a put under the holding in place of
// its stop. This module is that choice on the page: the window that lays the two ways side by side,
// each with the orders it comes to, what it gains and what it costs, and the button that chooses it
// (`WaysWindow`); the order in options a step then is, as a ticket (`OptionOrder`); and the one
// confirmation for every order of the plan, as chosen, that nothing stands ready for yet
// (`TogetherConfirm`). Choosing sends nothing. An order goes only as the reader confirms it: the
// server checks each against the account, shows it, and acts on the click that follows.

import { api } from "./api.js";
import { Cited } from "./cite.js";
import { dateTime, day, integer, plain, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { itemKey } from "./long-actions.js";
import { coverageText, askedAt, Compared, groupOf, oddsOf, Send } from "./overlays.js";
import { lineWhen, playDoes, priceLines, stepDoes } from "./plangraph.js";
import { Account, Notes, copy } from "./ticket.js";
import { Chip, Icon, Modal, toast } from "./ui.js";

const POSITION = "position", STOCK = "stock";
const failed = (title) => (failure) => toast({ title, body: failure.message, icon: "alert", tone: "serious", sticky: true });

/** A few facts in two columns, as a ticket states an order. */
export const Slip = ({ rows }) => html`<dl class="slip">${rows.filter(Boolean).map(([label, value, aside]) => html`
  <div key=${label}><dt>${label}</dt><dd><b>${value}</b>${aside ? html`<span class="muted"> ${aside}</span>` : ""}</dd></div>`)}</dl>`;

/**
 * What each choice is between, by the group of uses it is about (`groupOf`): the kind of step, the
 * question, and each way in the reader's words - what it is, what it gains, what it costs. The
 * option's side is said with the figures of the use as the card prices it now.
 */
const TOPICS = {
  cash_secured_put: {
    kind: "buy",
    ask: t("等回落买入：挂限价单，还是卖出看跌来等"),
    brief: t("买入改用卖出看跌来等"),
    plain: {
      name: t("正股：挂限价买单"),
      what: t("价格跌到这一批的价位就买入，买多少按计划的仓位。"),
      gains: () => [t("盘中只要碰到价位就买到，之后涨回去，股票也在手里。"), t("买多少按计划来，不用凑整手。"), t("预授权的订单到价才占用购买力，随时可以撤。")],
      costs: () => [t("价格没有跌到，就什么都没有。")],
      choose: (count) => (count > 1 ? t`这 ${count} 批都挂限价买单` : t("这一批挂限价买单")),
    },
    option: {
      name: t("期权：卖出现金担保看跌"),
      what: t("现在先卖出一张行权价在这一批价位附近的看跌期权，收一笔权利金；到期时股价低于行权价，就按行权价买入。"),
      gains: (play) => [t`现在先收 ${usd(play.cash)}，到期没有跌到也留下。`,
        t`到期被行权买入时，每股成本约 ${money(play.buys_at - play.cash / play.shares)}，比限价 ${money(play.instead_of)} 低。`],
      costs: (play, step) => [t`中途跌到 ${money(play.instead_of)} 又涨回去：限价单已经买到，这种做法只留下权利金。`,
        t`到期时跌穿 ${money(play.buys_at)}，跌得再深也要按 ${money(play.buys_at)} 买入 ${integer(play.shares)} 股。`,
        t`到期前约 ${usd(play.needs.buying_power)} 的期权购买力被占住。`,
        t("想撤掉要把它买回来，那时多半是亏着买回。"),
        step.shares != null && step.shares < play.shares && t`一张合约是 100 股，比这一批计划的 ${integer(step.shares)} 股多。`],
      choose: (count) => (count > 1 ? t`这 ${count} 批改为卖出看跌` : t("这一批改为卖出看跌")),
    },
  },
  long_call: {
    kind: "buy",
    ask: t("到价的这一批：买正股，还是买看涨期权"),
    brief: t("到价的买入改用看涨期权"),
    plain: {
      name: t("正股：现在买入"),
      what: t("按现在的价格买入这一批的股数。"),
      gains: () => [t("股票可以一直拿着，没有到期日。"), t("涨多少赚多少，不用先付一笔权利金。")],
      costs: () => [t("买入之后大跌，亏多少没有上限，只能靠止损。")],
      choose: (count) => (count > 1 ? t`这 ${count} 批都买正股` : t("这一批买正股")),
    },
    option: {
      name: t("期权：买入看涨代替正股"),
      what: t("不买正股，改买一张略为价内、到期日最远的看涨期权：对应的股数不变，最多亏掉权利金。"),
      gains: (play) => [t`最多亏掉付出的 ${usd(-play.cash)}，跌得再深也一样。`, t("占用的资金比买入正股少。")],
      costs: (play) => [t`到期时股价要高于 ${money(play.breakeven)}，这一笔才不亏。`,
        t`付出的权利金里约 ${usd(play.for_time)} 是为时间付的，股价不动也会花掉。`,
        t`${day(play.expiry)} 到期就没了：想接着持有，要在到期前把它卖掉换成正股。`],
      choose: (count) => (count > 1 ? t`这 ${count} 批改为买入看涨` : t("这一批改为买入看涨")),
    },
  },
  covered_call: {
    kind: "target",
    ask: t("等上涨卖出：挂限价卖单，还是卖出备兑看涨"),
    brief: t("止盈改用卖出备兑看涨来等"),
    plain: {
      name: t("正股：挂限价卖单"),
      what: t("价格涨到止盈价位就卖出计划的那一部分。"),
      gains: () => [t("盘中只要涨到价位就卖出，之后回落也已经落袋。"), t("卖多少按计划来，不用凑整手。"), t("没有涨到之前，这些股票随时可以卖。")],
      costs: () => [t("价格没有涨到，就什么都没有。")],
      choose: (count) => (count > 1 ? t`这 ${count} 条止盈线都挂限价卖单` : t("这条止盈线挂限价卖单")),
    },
    option: {
      name: t("期权：卖出备兑看涨"),
      what: t("现在先卖出一张行权价在止盈价位附近的看涨期权，收一笔权利金；到期时股价高于行权价，就按行权价卖出。"),
      gains: (play) => [t`现在先收 ${usd(play.cash)}，到期没有涨到也留下。`,
        t`到期被行权卖出时，每股实际卖到约 ${money(play.sells_at + play.cash / play.shares)}。`],
      costs: (play) => [t`中途涨到 ${money(play.instead_of)} 又回落：限价单已经卖出，这种做法只留下权利金。`,
        t`到期前这 ${integer(play.shares)} 股被合约占着：想提前卖出（比如跌到止损位），要先把看涨期权买回来。`,
        t`涨过 ${money(play.sells_at)} 的部分让给别人。`],
      choose: (count) => (count > 1 ? t`这 ${count} 条止盈线改为卖出备兑看涨` : t("这条止盈线改为卖出备兑看涨")),
    },
  },
  position: {
    kind: POSITION,
    ask: t("持仓的下跌风险：靠止损，还是买保护"),
    brief: t("给持仓买保护"),
    plain: {
      name: t("止损：跌破就卖出"),
      what: t("止损只对当时没有期权替它承担止损的股份生效。"),
      gains: () => [t("不用付权利金。"), t("不足一手的股份也可以止损。")],
      costs: () => [t("挡不住跳空：隔夜或者消息一出跳空低开，成交价可能比止损位低得多。"), t("盘中一碰就卖出，之后涨回去也已经离场。")],
      choose: () => t("使用止损，不新增保护"),
    },
    option: {
      name: t("期权：买保护"),
      what: t("买入看跌期权：到期之前，卖出价保在行权价上，跳空也一样。它和止损是同一件事的两种做法。"),
      gains: (play) => [t`到期前 ${integer(play.shares)} 股的卖出价保在 ${money(play.floor)} 以上，跳空也挡得住。`, t("中途跌下去再涨回来，股票还在手里。")],
      costs: (play) => [play.cash < 0 ? t`要付出 ${usd(-play.cash)}：到期时股价在行权价以上，这笔钱就花掉了。` : t`现在净收入 ${usd(play.cash)}，代价在下面两条里。`,
        t`只保到 ${day(play.expiry)}，之后还要保护就得再买。`,
        coverageText(play),
        play.protects_down_to != null && t`跌到 ${money(play.protects_down_to)} 以下的部分不保。`,
        play.cap != null && t`涨过 ${money(play.cap)} 的部分让给别人。`],
      choose: () => t("用这种保护"),
    },
  },
};

/** The group of uses a choice asked of the reader is about, for one step of the plan (`groupOf` of the use advised for it). */
export function topicOf(plan, key) {
  const plays = (plan.overlays?.plays || []).filter((play) => play.step === key);
  const short = (plan.overlays?.short || []).filter((row) => row.step === key);
  const play = plays.find((row) => row.advised && row.eligible) || plays.find((row) => row.advised) || plays[0];
  if (play) return groupOf(play);
  return key === POSITION ? POSITION : short[0]?.kind || null;
}

/** The choices of way that wait for the reader, by the group each is about: the steps asked about, and those only noted. */
export function topics(plan) {
  const found = new Map();
  for (const [list, keys] of [["asked", plan.ways?.asked || []], ["noted", plan.ways?.noted || []]]) {
    for (const key of keys) {
      const topic = topicOf(plan, key);
      if (!topic) continue;
      if (!found.has(topic)) found.set(topic, { topic, asked: [], noted: [] });
      found.get(topic)[list].push(key);
    }
  }
  return [...found.values()];
}

/** What a choice is called where it waits for the reader: the question, as its window asks it. */
export const topicAsks = (topic) => TOPICS[topic].ask;
/** What the analyst advised, in a few words, where it cannot be done. */
export const topicBrief = (topic) => TOPICS[topic].brief;

/** The steps of a plan a choice of one group is about, each as the plan has it now; the holding is a step of its own. */
function stepsOf(plan, topic) {
  const { kind } = TOPICS[topic];
  if (kind === POSITION) return [{ id: POSITION, kind: POSITION, way: plan.ways?.chosen?.[POSITION] ?? null, standing: [] }];
  const plays = plan.overlays?.plays || [], short = plan.overlays?.short || [];
  return (kind === "buy" ? plan.entries : plan.targets).filter((step) => step.price != null && step.status !== "done" && step.status !== "skipped"
    && (step.way === topic || plays.some((play) => play.step === step.id && play.kind === topic) || short.some((row) => row.step === step.id && row.kind === topic)));
}

/**
 * Every order of the plan, as the reader chose to carry it out, that nothing stands ready for yet and
 * that can be confirmed in advance: the orders in options for the steps to be done so, which go once
 * when the regular session is next on, and the lines that wait for a price, each sent when it comes.
 * `loose` holds those lines (`looseLines` in plan.js). A step whose way is still asked of the reader
 * is left out: confirming an order for it would answer the question for them. Each is as the door
 * that checks them together takes it.
 */
export function unarranged(plan, loose, trading, left = new Set()) {
  if (!trading?.standing) return [];
  const asked = new Set(plan.ways?.asked || []);
  const plays = plan.overlays?.plays || [];
  const options = !trading.options ? [] : (plan.ways?.arrange || []).map((row) => plays.find((play) => play.key === row.play)).filter(Boolean)
    .map((play) => ({ step: play.step, kind: play.kind, contracts: play.contracts, limit_price: askedAt(play),
      legs: play.legs.map((leg) => ({ contract: leg.contract, side: leg.action, intent: "open" })), label: playDoes(play) }));
  const lines = priceLines(plan).filter((line) => loose.has(line.id) && line.advance && !asked.has(line.id))
    .map((line) => ({ step: line.id, label: `${lineWhen(line)} · ${stepDoes(line)}`,
      ticket: { ...line.advance, limit_price: line.advance.type === "limit" ? line.advance.limit_price : null } }));
  return [...options, ...lines].filter(({ step }) => !left.has(itemKey(step === POSITION ? "way" : "step", step)));
}

/** Have the server check the orders that are to be confirmed in advance together; what it answers is for `TogetherConfirm`. */
export const prepareTogether = (symbol, items, advisory_id) => api.post(`/stocks/${symbol}/plan/standing/confirmation`, { items, advisory_id });

/**
 * The order in options a step is, as a ticket, with the buttons that have it checked: to go now, or
 * confirmed in advance for when the regular session is next on. `onSubmitted`, where given, is told
 * of an order sent now.
 */
export function OptionOrder({ symbol, play, trading, onChanged, onSubmitted = null }) {
  const sends = trading?.options && play.eligible;
  const copied = () => copy(play.ticket).then(
    () => toast({ title: t("委托单已复制"), body: t("到券商粘贴核对后再下单。"), icon: "check", tone: "good" }));
  return html`<div class="stack tight">
    <${Slip} rows=${[
      [t("做法"), play.name, play.advised ? t("分析师建议") : ""],
      [t("委托"), play.ticket],
      [t("到期"), day(play.expiry), t`${play.days} 天后`],
      play.cash < 0 ? [t("付出"), usd(-play.cash), t("按现在的卖价")] : [t("先收"), usd(play.cash), t("按现在的买价")],
      play.needs.buying_power > Math.max(-play.cash, 0) + 0.5 && [t("占用"), usd(play.needs.buying_power), t`期权购买力，权限 ${play.needs.level} 级以上`],
    ]} />
    ${!play.eligible && html`<div class="note"><${Icon} name="alert" /><div>${play.why_not}</div></div>`}
    ${sends && html`<${Send} symbol=${symbol} trading=${trading} most=${play.contracts} price=${askedAt(play)}
      use=${{ step: play.step, kind: play.kind }} onDone=${onChanged} onSubmitted=${onSubmitted}
      legs=${play.legs.map((leg) => ({ contract: leg.contract, side: leg.action, intent: "open" }))} />`}
    ${!sends && play.eligible && html`<div class="row between wrap" style="gap: 6px 12px">
      <span class="small muted">${trading?.options_reason ? t`看板现在不提交期权单：${trading.options_reason}可以复制这张委托单，到券商去下。` : t("看板现在不提交期权单。可以复制这张委托单，到券商去下。")}</span>
      <button type="button" class="btn small" onClick=${copied}><${Icon} name="doc" size=${13} />复制</button></div>`}
    ${play.cautions.map((line) => html`<div class="note" key=${line}><${Icon} name="info" /><div>${line}</div></div>`)}
    <details class="ticket-basis"><summary>和正股的做法比，到期时各是多少</summary>
      <div class="stack tight overlay-body" style="padding: 8px 0 0"><${Compared} play=${play} /></div></details>
  </div>`;
}

/** What an order for a use pays or costs now, what it ties up, and when it expires: one line under its ticket. */
function figures(play) {
  const cash = usd(Math.abs(play.cash)), tied = usd(play.needs.buying_power), expiry = day(play.expiry);
  // What is tied up is worth saying where it is more than what is paid: the cash behind a put sold.
  if (play.needs.buying_power > Math.max(-play.cash, 0) + 0.5) {
    return play.cash < 0 ? t`付出 ${cash} · 占用期权购买力 ${tied} · ${expiry} 到期` : t`先收 ${cash} · 占用期权购买力 ${tied} · ${expiry} 到期`;
  }
  return play.cash < 0 ? t`付出 ${cash} · ${expiry} 到期` : t`先收 ${cash} · ${expiry} 到期`;
}

/** What gains and what costs, as two short lists under a way. */
const Ledger = ({ gains, costs }) => html`<div class="way-ledger">
  <div><div class="label small">好处</div><ul>${gains.filter(Boolean).map((line) => html`<li key=${line}><${Icon} name="check" size=${13} /><span>${line}</span></li>`)}</ul></div>
  <div><div class="label small">代价</div><ul>${costs.filter(Boolean).map((line) => html`<li key=${line}><${Icon} name="alert" size=${13} /><span>${line}</span></li>`)}</ul></div>
</div>`;

/**
 * The window in which the reader chooses how the steps of one kind are carried out: the plan's own
 * orders in shares on one side, the use of options on the other, each with the orders it comes to
 * for these steps, what it gains and what it costs - the option's with today's figures - and one
 * button that chooses it. A use the account cannot do, or the card cannot price, is shown all the
 * same, with the reason and the figures in place of its button. Choosing saves the choice and takes
 * out of service what was confirmed in advance for the other way, which the button says before it is
 * pressed; it sends nothing. What follows is offered at once: every order of the plan, as chosen,
 * that is not arranged yet, to be checked and confirmed in advance together (`onTogether`).
 *   `items`: those orders as the plan stands (`unarranged`); `advice`: what the analyst said of options.
 */
export function WaysWindow({ symbol, plan, topic, trading, items, onClose, onChanged, onTogether }) {
  const about = TOPICS[topic];
  const steps = stepsOf(plan, topic);
  const overlays = plan.overlays || {};
  const plays = (overlays.plays || []).filter((play) => groupOf(play) === topic);
  const kinds = new Set(topic === POSITION ? ["protective_put", "put_spread", "collar"] : [topic]);
  const short = (overlays.short || []).filter((row) => kinds.has(row.kind));
  const playFor = (step) => plays.filter((play) => play.step === step.id);
  // For the holding there may be several ways to protect it: the one advised, or else chosen, comes first.
  const first = (step) => playFor(step).find((play) => play.taken) || playFor(step).find((play) => play.advised && play.eligible)
    || playFor(step).find((play) => play.eligible) || playFor(step)[0] || null;
  const [use, setUse] = useState(() => first(steps[0] || {})?.kind ?? null);  // which protection, where there is a choice of them
  const offer = (step) => (topic === POSITION ? playFor(step).find((play) => play.kind === use) || first(step) : first(step));
  const able = steps.filter((step) => offer(step)?.eligible);
  // Which steps go over to options is ticked by the reader where there are several: one contract is
  // a hundred shares each time, so none is taken for granted. A single step needs no ticking.
  const [picked, setPicked] = useState(() => new Set(able.filter((step) => able.length === 1 || (step.way && step.way !== STOCK)).map((step) => step.id)));
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(null);  // what the choice just made was, and what it took out of service
  const taking = able.filter((step) => picked.has(step.id));
  const advised = plays.some((play) => play.advised) || short.length > 0;
  const lead = taking[0] ? offer(taking[0]) : steps[0] ? offer(steps[0]) : null;
  const named = (step) => (step.id === POSITION ? t("持仓") : lineWhen(step, plan.price));
  // What a choice takes out of service, said on its button before it is pressed.
  const armedIn = (list) => list.reduce((count, step) => count + (step.standing || []).filter((row) => row.status === "armed" && row.branch === "due").length, 0);
  const armedOut = (list) => (overlays.standing || []).filter((row) => row.status === "armed" && list.some((step) => step.id === row.step)).length;
  const voidedByOption = topic === POSITION || about.kind !== "buy" ? 0 : armedIn(taking);
  const voidedByPlain = armedOut(steps);
  const choose = async (ways) => {
    setBusy(true);
    await api.post(`/stocks/${symbol}/plan/ways`, { advisory_id: plan.advisory_id, ways }).then((answer) => {
      setDone({ ways, void: answer.void || [] });
      onChanged();
    }, failed(t("没有记上")));
    setBusy(false);
  };
  const inShares = () => choose(Object.fromEntries(steps.map((step) => [step.id, STOCK])));
  const inOptions = () => choose(Object.fromEntries(steps.map((step) => [step.id, picked.has(step.id) && offer(step)?.eligible ? offer(step).kind : STOCK])));
  const toggle = (id) => setPicked((current) => { const next = new Set(current); if (!next.delete(id)) next.add(id); return next; });

  if (done) {
    const optioned = Object.values(done.ways).some((way) => way !== STOCK);
    return html`<${Modal} title=${t("做法已经记下")} onClose=${onClose} wide>
      <div class="advice" style="line-height: 1.7">${optioned
        ? t("计划图“现在”里的这几步已经换成期权单。选做法不会下单：每一张单仍然要你核对、确认之后才会提交。")
        : t("这几步照计划用正股来做。选做法不会下单：每一张单仍然要你核对、确认之后才会提交。")}</div>
      ${done.void.length > 0 && html`<div class="note"><${Icon} name="alert" /><div class="stack tight">
        <div>${t`另一种做法的 ${done.void.length} 条预授权已经作废，不会再自动提交：`}</div>
        <ul class="plan-outcome">${done.void.map((row) => html`<li key=${row.id}>${row.condition} → ${row.summary}</li>`)}</ul></div></div>`}
      ${items.length > 0 ? html`<div class="stack tight">
        <div class="small" style="color: var(--ink-2)">${t`按现在选的做法，这份计划还有 ${items.length} 张单没有安排：`}</div>
        <ul class="plan-outcome">${items.map((item) => html`<li key=${item.step}>${item.label}</li>`)}</ul>
        <div class="small muted">可以一次核对、一次确认：期权单在常规交易时段开盘后提交一次，价位线各自到价才提交。也可以回到计划图里一条一条处理。</div>
      </div>` : html`<div class="small muted">${trading?.standing ? t("按现在选的做法，没有还能预授权的单。") : t("回到计划图里，点对应的那一步就能核对下单。")}</div>`}
      <div class="row" style="justify-content:flex-end">
        <button type="button" class="btn" onClick=${onClose}>${items.length > 0 ? t("稍后再说") : t("关闭")}</button>
        ${items.length > 0 && html`<button type="button" class="btn primary" onClick=${onTogether}>
          <${Icon} name="layers" size=${14} />${t`核对这 ${items.length} 张单`}</button>`}
      </div>
    <//>`;
  }

  const stepRow = (step) => {
    const play = offer(step);
    const why = short.find((row) => row.step === step.id) || (!play && short.find((row) => row.step == null));
    return html`<div class="way-step" key=${step.id}>
      ${able.length > 1 && play?.eligible
        ? html`<label class="row" style="gap: 6px"><input type="checkbox" checked=${picked.has(step.id)} onChange=${() => toggle(step.id)} /><b>${named(step)}</b></label>`
        : html`<b>${named(step)}</b>`}
      ${play ? html`<div>${play.ticket}</div>
          <div class="small muted">${figures(play)}</div>
          ${!play.eligible && html`<div class="note"><${Icon} name="alert" /><div>${play.why_not}</div></div>`}`
        : html`<div class="note"><${Icon} name="info" /><div>${why ? why.why : t("按现在的持仓和报价，这一步给不出这种做法的合约。")}</div></div>`}
    </div>`;
  };
  const cannot = taking.length === 0;
  // Why its button cannot be pressed: nothing ticked; a matter of size, which whole lots would mend; or beyond this account.
  const sizable = !plays.length && short.some((row) => row.fits);
  const reason = able.length > 0 ? t("先勾选要改的那一步") : sizable ? t("要先把仓位凑成整手") : t("这个账户现在做不了");
  return html`<${Modal} title=${about.ask} onClose=${busy ? () => {} : onClose} wide>
    ${overlays.advice?.why && html`<details class="ticket-basis" open=${advised || undefined}><summary>${advised ? t("分析师建议用期权来做，它的理由") : t("分析师对期权的取舍")}</summary>
      <div class="small" style="margin-top: 6px; line-height: 1.7; color: var(--ink-2)"><${Cited} text=${overlays.advice.why} /></div></details>`}
    <div class="ways">
      <section class="way">
        <div class="way-head"><b>${about.plain.name}</b>${steps.some((step) => step.way === STOCK) && html`<${Chip} icon="check">现在的做法<//>`}</div>
        <div class="small" style="color: var(--ink-2)">${about.plain.what}</div>
        <div class="way-steps">${steps.map((step) => html`<div class="way-step" key=${step.id}><b>${named(step)}</b>
          <div>${step.id === POSITION ? (plan.stop ? `${lineWhen(plan.stop, plan.price)} · ${stepDoes(plan.stop)}` : t("这份计划没有止损位。")) : stepDoes(step)}</div></div>`)}</div>
        <${Ledger} gains=${about.plain.gains()} costs=${about.plain.costs()} />
        <div class="way-foot">
          <button type="button" class="btn" disabled=${busy} onClick=${inShares}>${about.plain.choose(steps.length)}</button>
          ${voidedByPlain > 0 && html`<div class="small muted">${t`会作废这几步已有的 ${voidedByPlain} 条期权预授权。`}</div>`}
        </div>
      </section>
      <section class=${`way ${cannot && !able.length ? "barred" : ""}`}>
        <div class="way-head"><b>${topic === POSITION && lead ? t`期权：${lead.name}` : about.option.name}</b>
          ${advised && html`<${Chip} icon="spark">分析师建议<//>`}
          ${steps.some((step) => step.way && step.way !== STOCK) && html`<${Chip} icon="check">现在的做法<//>`}</div>
        <div class="small" style="color: var(--ink-2)">${about.option.what}</div>
        ${topic === POSITION && playFor(steps[0]).length > 1 && html`<div class="segmented" role="group" aria-label="保护的做法">${playFor(steps[0]).map((play) => html`<button type="button" key=${play.kind}
          class=${use === play.kind ? "on" : ""} onClick=${() => setUse(play.kind)}>${play.name}</button>`)}</div>`}
        <div class="way-steps">${steps.map(stepRow)}</div>
        ${lead && steps.length > 1 && html`<div class="small muted">${t`下面的数字以“${named(taking[0] || steps[0])}”这一步为例：`}</div>`}
        ${lead && html`<${Ledger} gains=${about.option.gains(lead, taking[0] || steps[0])} costs=${about.option.costs(lead, taking[0] || steps[0])} />`}
        ${lead && oddsOf(lead) && html`<div class="small muted"><span>${oddsOf(lead)}</span><span>这是市场的定价，不是预测。</span></div>`}
        ${lead && html`<details class="ticket-basis"><summary>${t`到期时各种情况下，两种做法各是多少（${named(taking[0] || steps[0])}）`}</summary>
          <div class="stack tight overlay-body" style="padding: 8px 0 0"><${Compared} play=${lead} /></div></details>`}
        <div class="way-foot">
          <button type="button" class="btn primary" disabled=${busy || cannot} onClick=${inOptions}>
            ${cannot ? reason : about.option.choose(taking.length)}</button>
          ${!cannot && voidedByOption > 0 && html`<div class="small muted">${t`会作废这几步已有的 ${voidedByOption} 条正股预授权：一批只用一种做法买。`}</div>`}
          ${cannot && !able.length && html`<div class="small muted">${sizable
            ? t("如需凑整手，先在计划顶部选择“期权，按手”。保留原仓位可选“正股”。")
            : t("原因写在上面。这几步照正股来做就行：点“正股”那一栏的按钮记下来，这条提示就不再出现。")}</div>`}
        </div>
      </section>
    </div>
    <div class="small muted">选做法只是记下你的决定，并让计划图按它来拟单：不会下单，也不会撤掉已经挂在券商的单。下一次研判会照你的决定来写计划；分析师的建议变了，会再问你一次。</div>
  <//>`;
}

/**
 * The last look at several orders that will be sent later by the system, each when its own moment
 * comes: the orders in options once the regular session is next on, the lines when their price
 * comes. Every one is there in full, as the server checked it; one that did not pass is listed with
 * the reason and is no part of what is confirmed. One click confirms those shown and no others.
 */
export function TogetherConfirm({ symbol, prepared, onClose, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [outcome, setOutcome] = useState(null);
  const confirm = async () => {
    setBusy(true);
    setError("");
    try {
      setOutcome(await api.post(`/stocks/${symbol}/plan/standing`, { confirmation: prepared.confirmation, confirmed: true }));
    } catch (failure) {
      setError(failure.message || t("没有连上看板服务，请再试一次。"));
    }
    setBusy(false);
  };
  const numbered = prepared.orders.map((order, index) => ({ ...order, result: outcome?.orders[index] || null }));
  const atOpen = numbered.filter((order) => order.in_options), atPrice = numbered.filter((order) => !order.in_options);
  const saved = outcome ? outcome.orders.filter((row) => row.status === "armed").length : 0;
  const one = (order) => html`<div class="advice" key=${order.step} style="line-height: 1.7">
    <div><b>${order.label}</b></div>
    <div><span class="muted">什么时候：</span>${order.condition}</div>
    <div><span class="muted">提交什么：</span><b>${order.summary}</b>${order.estimate ? html`<span class="muted">（${order.estimate}）</span>` : ""}</div>
    <div><span class="muted">有效期到：</span>${dateTime(order.valid_until)}</div>
    ${order.cautions.map((line) => html`<div class="small" key=${line} style="color: var(--ink-2)">· ${line}</div>`)}
    ${order.result && html`<div class="small" style="margin-top: 2px"><span class=${`plan-status ${order.result.status === "armed" ? "done" : "due"}`}>
      ${order.result.status === "armed" ? t("预授权已生效") : t("没有保存")}</span>${order.result.detail ? html` <span class="muted">${order.result.detail}</span>` : ""}</div>`}
  </div>`;
  const close = busy ? () => {} : outcome ? onDone : onClose;
  return html`<${Modal} title=${outcome ? t`${saved} 条预授权已生效` : t`确认预授权这 ${prepared.orders.length} 张单`} onClose=${close} wide>
    <${Account} prepared=${prepared} />
    ${(prepared.buying > 0 || prepared.promised > 0) && html`<div class="small sentences" style="color: var(--ink-2)">
      ${prepared.buying > 0 && html`<span>${t`买单全部成交约 ${usd(prepared.buying)}。`}</span>`}
      ${prepared.promised > 0 && html`<span>${t`卖出的看跌到期被行权，另要按行权价买入约 ${usd(prepared.promised)}。`}</span>`}
      ${prepared.equity_pct != null && html`<span>${t`合计相当于账户净值的 ${plain(prepared.equity_pct, 1)}%。`}</span>`}
      <span>每一张单在提交时仍各自按单笔上限核对。</span></div>`}
    ${atOpen.length > 0 && html`<div class="stack tight">
      <div class="label small">开盘后就提交的期权单 · ${atOpen.length} 张</div>
      <div class="small muted">这些不等价位：常规交易时段开盘满 5 分钟后各提交一次（现在就在交易时段内，一两分钟内提交），当日有效。</div>
      ${atOpen.map(one)}
      ${!outcome && html`<${Notes} lines=${prepared.cautions.options} />`}</div>`}
    ${atPrice.length > 0 && html`<div class="stack tight">
      <div class="label small">到价才提交的单 · ${atPrice.length} 张</div>
      ${atPrice.map(one)}
      ${!outcome && html`<${Notes} lines=${prepared.cautions.shares} />`}</div>`}
    ${prepared.refused.length > 0 && html`<div class="stack tight">
      <div class="label small">没有纳入 · ${prepared.refused.length} 张</div>
      ${prepared.refused.map((row) => html`<div class="note" key=${row.step}><${Icon} name="alert" /><div><b>${row.label}</b>${t`：${row.why}`}</div></div>`)}</div>`}
    ${!outcome && !api.history && !prepared.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户，订单一旦成交用的是真钱。</div></div>`}
    ${error && html`<div class="note"><${Icon} name="alert" /><div>${error}</div></div>`}
    ${!outcome && !error && html`<div class="small muted">确认的是上面列出的每一张单，没有列出的不会提交。每一条之后都可以在它自己的那一步单独撤销。${Math.round(prepared.expires_in / 60)} 分钟内确认有效。</div>`}
    <div class="row" style="justify-content:flex-end">
      <button type="button" class="btn" data-cancel-batch=${!outcome && error ? "true" : null} data-batch-done=${outcome ? "true" : null} disabled=${busy} onClick=${close}>${outcome ? t("关闭") : t("取消")}</button>
      ${!outcome && html`<button type="button" data-authorise-batch class="btn primary" disabled=${busy} onClick=${confirm}>
        ${busy && html`<span class="spinner"></span>`}${t`确认预授权 ${prepared.orders.length} 张`}</button>`}
    </div>
  <//>`;
}
