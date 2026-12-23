// The plan drawn as what it is: lines. Each line is an "if" - if the price comes to this, if this
// event turns out that way - and each ends in the one order it calls for, or in nothing to do. It
// reads one way only, from the top down, as time runs: now, with the prices being watched for; then
// the events on one rail, each after what it waits for and the earliest first, each with its outcomes
// side by side under it. An event that comes up only after an outcome says so, and the outcome says
// what is waited for next: both lead to the other. The path that has happened is marked; one that can
// no longer happen is faded. Picking a line or an outcome shows the order it stands for.

import { dateTime, day, integer, pct, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { Icon, useView } from "./ui.js";

/** How long until a moment, in the reader's words. */
export const until = (iso) => {
  const minutes = Math.round((new Date(iso).getTime() - Date.now()) / 60000);
  if (minutes < 1) return t("马上");
  if (minutes < 90) return t`${minutes} 分钟后`;
  return minutes < 60 * 36 ? t`${Math.round(minutes / 60)} 小时后` : t`${Math.round(minutes / 1440)} 天后`;
};

/** Text without its source marks: a node of the graph is a label, not a place to open sources from. */
const bare = (text) => (text || "").replace(/\s*[[【［][^[\]【】［］]*[\]】］]/g, "");

/**
 * Where an event stands: `resolved` (an outcome is on record), `due` (its time has come and nobody
 * has said how it turned out), `awaited` (the plan is waiting for it), `later` (it comes up only after
 * an outcome that has not happened yet), `closed` (the way to it is shut).
 */
export function eventState(event) {
  if (event.outcomes.some((outcome) => outcome.happened)) return "resolved";
  if (event.awaited) return event.status === "due" ? "due" : "awaited";
  return event.outcomes.some((outcome) => outcome.open) ? "later" : "closed";
}

/** A price the plan leaves to the reader has come, and they have not said yet what follows. */
export const asksNow = (event) => Boolean(event.asks && event.awaited && event.status === "due");

export const EVENT_STATE = { resolved: t("已有结果"), due: t("待决定"), awaited: t("跟踪中"), later: t("还没轮到"), closed: t("不会发生了") };
/** Where an event stands, as a node says it: a price nothing here is sure to check is not being followed,
 * and one the plan asks nothing about any more may still come. */
export const eventStands = (event) => (event.unwatched ? t("不自动核价") : event.ended ? t("不再询问") : EVENT_STATE[eventState(event)]);

const nyClock = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "America/New_York", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
export function reviewTime(iso) {
  const { month, day, hour, minute } = Object.fromEntries(nyClock.formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return `${month}-${day} ${hour}:${minute} ET`;
}

/** What to know of an event only the reader is sure to see come: a price with no date that nothing here checks. */
export const UNWATCHED = t("系统不会按行情核对这个价格条件，到价时可能没有提醒。请自己盯住价格，有结果后在这里选定。");

/** When an event's outcome will be known, as a node says it. */
export function eventWhen(event) {
  if (event.proposed_outcome) return t("核对完成，待批准");
  if (asksNow(event)) return t("已到价，等你决定");
  if (event.ended) return t("已停止核价");
  if (event.followup) return event.followup.next ? t`下次检查 ${reviewTime(event.followup.next)}` : t("暂缓操作");
  if (event.evidence_review && event.awaited) {
    if (event.review?.status === "reading") return t("正在核对原文");
    if (event.review?.next_check && ["waiting_evidence", "retry"].includes(event.review.status))
      return t`下次检查 ${reviewTime(event.review.next_check)}`;
    if (!event.due) return event.recurring || t("跟踪披露时间");
  }
  if (event.unwatched) return event.when ? t`请自己盯价 · ${event.when}` : t("请自己盯价");
  if (!event.due) return event.when ? t`日期待定 · ${event.when}` : t("日期待定", "label");
  const state = eventState(event);
  return `${event.evidence_review ? reviewTime(event.due) : dateTime(event.due)}${state === "awaited" || state === "later" ? ` · ${until(event.due)}` : ""}`;
}

/** The same in a word or two, for a line of its own: an event with no day says so, without the reasons why,
 * and a price the reader is asked about says that they are, or what its watch waits for. */
export const eventDay = (event) => (event.asks && !event.due && eventState(event) === "awaited"
  ? event.observation?.label || (event.observation ? t("买入后开始核对") : t("到价提醒你"))
  : event.due || event.followup || event.evidence_review || event.proposed_outcome ? eventWhen(event)
  : event.unwatched ? t("请自己盯价") : t("日期待定", "label"));

/** The steps of a table that wait for a price, from the highest down; and those an outcome called for at once. */
export const priceLines = (plan) => [...plan.targets, ...plan.entries, plan.stop].filter((step) => step && step.price != null)
  .sort((left, right) => right.price - left.price);
export const atOnce = (plan) => [...(plan.sells || []), ...plan.entries.filter((entry) => entry.price == null)];

/**
 * A line's condition, as the reader would say it. Given the price now, a line the price is already
 * past says so: it is waiting to be judged (in the regular session), not for the price to get there.
 * Each way of putting it is a whole text in the forms the pages use: on its own; as the clause that
 * opens a sentence ("如果涨到 …", or "现价已涨过 …"); and, never past, as the moment an order waits
 * for ("价格涨到 … 时").
 */
function condition(step, price) {
  if (step.price == null) return [t("结果已经出现"), t("结果已经出现")];
  const level = money(step.price);
  if (step.kind === "target") {
    return price != null && price >= step.price ? [t`已涨过 ${level}`, t`现价已涨过 ${level}`]
      : [t`涨到 ${level}`, t`如果涨到 ${level}`, t`价格涨到 ${level} 时`];
  }
  if (step.kind === "buy") {
    return price != null && price <= step.price ? [t`已回落到 ${level} 以下`, t`现价已回落到 ${level} 以下`]
      : [t`回落到 ${level}`, t`如果回落到 ${level}`, t`价格回落到 ${level} 时`];
  }
  if (step.basis === "close") return [t`收盘跌破 ${level}`, t`如果收盘跌破 ${level}`, t`价格收盘跌破 ${level} 时`];
  return price != null && price < step.price ? [t`已跌破 ${level}`, t`现价已跌破 ${level}`]
    : [t`跌破 ${level}`, t`如果跌破 ${level}`, t`价格跌破 ${level} 时`];
}

/** The condition on its own: "涨到 …", or "已涨过 …". */
export function lineWhen(step, price = null) {
  return condition(step, price)[0];
}

/** The same as a clause to open a sentence with: "如果涨到 …", or "现价已涨过 …". */
export function lineIf(step, price = null) {
  return condition(step, price)[1];
}

/** The moment a line's order waits for, as the head of its ticket says it: "价格涨到 … 时". */
export function lineAt(step) {
  return condition(step, null)[2];
}

/**
 * The use of options the reader chose to carry a step out with, as the card prices it now: null
 * where they chose shares or have not said, and where the use cannot be priced as things stand.
 * `step` is a step of the plan, or the holding as a whole: `{ id: "position", way }`.
 */
export const playOf = (plan, step) => (step?.way && step.way !== "stock"
  ? (plan.overlays?.plays || []).find((play) => play.step === step.id && play.kind === step.way) || null : null);

/** An option order in a few words, as a line of the plan says it: what is traded, and what it pays or costs now. */
export function playDoes(play) {
  const leg = play.legs[0], count = play.contracts, expiry = day(leg.expiry), strike = money(leg.strike);
  if (play.kind === "cash_secured_put") return t`卖出 ${count} 张 ${expiry} 到期、行权价 ${strike} 的看跌来等 · 先收 ${usd(play.cash)}`;
  if (play.kind === "covered_call") return t`卖出 ${count} 张 ${expiry} 到期、行权价 ${strike} 的看涨来等 · 先收 ${usd(play.cash)}`;
  if (play.kind === "long_call") return t`买入 ${count} 张 ${expiry} 到期、行权价 ${strike} 的看涨，代替买入正股 · 付出 ${usd(-play.cash)}`;
  return play.cash < 0 ? t`${play.name}：${count} 张，${expiry} 到期 · 付出 ${usd(-play.cash)}` : t`${play.name}：${count} 张，${expiry} 到期 · 收入 ${usd(play.cash)}`;
}

/** What stands for a step in options, in a few words: confirmed in advance, on its way, working, or held. */
export function inOptions(standing) {
  if (standing.state === "armed") return t("期权单已预授权");
  if (standing.state === "unresolved") return t("期权委托结果未知");
  if (standing.state === "working") return t("期权委托已挂出");
  if (standing.use === "cash_secured_put") return t`已卖出看跌，${day(standing.expiry)} 前替这一批等着`;
  if (standing.use === "covered_call") return t`已卖出看涨，${day(standing.expiry)} 前替这条线等着`;
  if (standing.use === "long_call") return t`已买入看涨，${day(standing.expiry)} 到期`;
  return t`期权保护到 ${day(standing.expiry)}`;
}

/**
 * What a step does when its moment comes, with today's size where there is one. A stop sells
 * everything - but where puts the account holds answer for a part of the holding (`covered.left_out`),
 * the shares they leave out and no others. A step the reader chose to carry out with options is the
 * order in options it then is (`play`, as `playOf` gives it).
 */
export function stepDoes(step, play = null) {
  if (play) return playDoes(play);
  if (step.settlement_sellable != null) return step.settlement_sellable
    ? t`卖出可卖股数的 ${step.sell_pct}% · ${integer(step.shares)} 股` : t("交割待核实，暂不卖出");
  if (step.kind === "stop" && step.action) {
    if (!step.action.shares && step.covered?.settling) return t("交割待核实，暂不卖出");
    if (step.action.shares > 0) return step.covered ? t`卖出没有被保护的 ${integer(step.action.shares)} 股` : t`卖出 ${integer(step.action.shares)} 股`;
    if (step.action.held === 0) return t("全部卖出");  // whether anything is held is not known: what the plan says
    return step.covered?.left_out === 0 ? t("全部持股受保护，暂不卖出") : t("当前没有可卖股数");
  }
  const does = step.kind === "buy" ? (step.price == null ? t`按市价买入计划仓位的 ${step.weight_pct}%` : t`买入计划仓位的 ${step.weight_pct}%`)
    : step.kind === "stop" ? t("全部卖出") : t`卖出持仓的 ${step.sell_pct}%`;
  return step.shares ? `${does} · ${t`${integer(step.shares)} 股`}` : does;
}

/**
 * Where a line stands, in a word: what was done about it, what is already in place for it, or -
 * `loose` - that nothing is, though something could be: its price coming will only tell the reader.
 * An order resting at the broker is in place and not yet carried out, whatever the step was marked.
 * A stop the account holds puts in place of for every share (`covered`, nothing `left_out`) is
 * protected as much as one with an order; short of that it still speaks for the shares left out.
 * Where a spread is among them the protection ends at a price (`covered.down_to`), and the mark says which.
 * A step an option order stands for (`in_options`) is in place as much as one an order rests for.
 * `choice` is what the reader's choice of way still asks of this step: "asked" (which way is theirs
 * to say), "arrange" (they chose options, and the order for it is not in place) or nothing.
 */
export function lineState(step, orders = [], loose = false, choice = null) {
  if (step.covered?.settling && !step.covered.left_out && !(orders || []).length && !["done", "skipped"].includes(step.status)) return ["set", t("交割待核实")];
  if (step.status === "due") return ["due", step.price == null ? t("该处理了") : t("到价了")];
  if (orders.length) {
    const shares = orders.length === 1 ? orders[0].shares : null;
    return ["set", step.kind === "buy" && shares != null && shares !== step.shares ? t`已挂单 ${integer(shares)} 股` : t("已挂单")];
  }
  if (step.status === "done" || step.status === "skipped") return ["done", step.status === "done" ? t("已执行") : t("已跳过")];
  if (step.in_options) return ["set", inOptions(step.in_options)];
  if (step.stopped) return ["", t("不再买入")];  // the stop has spoken: the plan buys nothing more, whatever was confirmed
  if (choice === "arrange") return ["loose", t("期权单待下")];
  const armed = (step.standing || []).find((row) => row.status === "armed");
  if (armed) return ["set", step.kind === "buy" && armed.shares != null && armed.shares !== step.shares
    ? t`已预授权 ${integer(armed.shares)} 股` : t("已预授权")];
  // Protected down to a price only, with nothing ready for below it: the line is still loose.
  if (step.covered && !step.covered.left_out) return step.covered.down_to != null
    ? [loose ? "loose" : "set", t`保护到 ${money(step.covered.down_to)}`] : ["set", t("期权保护中")];
  if (choice === "asked") return ["loose", t("待你选做法")];
  return loose ? ["loose", t("只提醒")] : ["", ""];
}

/** What the reader's choice of way still asks of a step of the plan: "asked", "arrange", or nothing. */
export const choiceOf = (plan, step) => ((plan.ways?.asked || []).includes(step.id) ? "asked"
  : (plan.ways?.arrange || []).some((row) => row.step === step.id) ? "arrange" : null);

/** What an outcome calls for, in a few words for its node. */
export function outcomeCalls(outcome) {
  if (outcome.acts.length) return t`立刻${outcome.acts.map(stepDoes).join(t("；"))}`;
  const sale = outcome.sells && (outcome.exit?.shares ? t`由你卖出 ${integer(outcome.exit.shares)} 股` : t("由你卖出"));
  const changes = [sale, outcome.lines.length && t`新增 ${outcome.lines.length} 条价位线`, outcome.drops.length && t`撤下 ${outcome.drops.length} 步`].filter(Boolean);
  return changes.join(" · ") || t("不需要动作");
}

/**
 * The graph. `picked` is what is selected: nothing (now), the id of a line, the id of an event, or the
 * ref of an outcome; `onPick(id)` selects one. `now` is a line for the root node: what is in force at
 * this moment. `resting` maps a step to the orders already working for it at the broker. `detail`,
 * where the page has no room beside the graph, is what the selection opens: it is drawn right under
 * whatever is picked. In the simple view an event that is not waited for yet shows without its
 * outcomes until it, or something under it, is picked: what comes after the next thing can wait.
 * `loose` holds the lines nothing stands ready for yet (no order resting, none confirmed in advance).
 */
export function PlanGraph({ plan, now, resting, loose, picked, onPick, detail = null }) {
  const opened = (id) => (detail && picked === id ? html`<div class="pg-detail">${detail}</div>` : null);
  const [view] = useView();
  const events = inOrder(plan.graph?.events || []);
  // What each outcome is, and what is waited for after it: an event and the outcomes it follows lead to each other.
  const outcomeOf = new Map(events.flatMap((event) => event.outcomes.map((outcome) => [outcome.ref, { event, outcome }])));
  const next = (ref) => events.filter((event) => event.after.includes(ref));
  const holds = (event) => picked === event.id || event.after.includes(picked) || event.outcomes.some((outcome) => outcome.ref === picked);

  const line = (step) => {
    const [tone, word] = lineState(step, resting?.get(step.id), loose?.has(step.id), choiceOf(plan, step));
    const away = step.price != null && plan.price ? (step.price / plan.price - 1) * 100 : null;
    const does = stepDoes(step, step.status === "due" && step.way !== "long_call" ? null : playOf(plan, step));
    return html`<li key=${step.id}><button type="button" class=${`pg-line ${step.kind} ${tone}`} aria-pressed=${picked === step.id}
      onClick=${() => onPick(step.id)}>
      <span class="pg-mark" aria-hidden="true">${step.price == null ? html`<${Icon} name="check" size=${13} />`
        : html`<${Icon} name="arrow" size=${13} rotate=${step.kind === "target" ? -90 : 90} />`}</span>
      <span class="pg-if"><b>${lineWhen(step, plan.price)}</b>${away != null && html`<span class="num">${pct(away, 1)}</span>`}</span>
      <span class="pg-do">${does}</span>
      ${word && html`<span class=${`pg-state ${tone}`}>${word}</span>`}
    </button>${opened(step.id)}</li>`;
  };

  const outcomeNode = (event, outcome) => {
    const shut = !outcome.open && !outcome.happened;
    const after = next(outcome.ref);
    return html`<div class=${`pg-option ${outcome.happened ? "taken" : ""} ${shut ? "shut" : ""}`} key=${outcome.ref}>
      <button type="button" class=${`pg-node pg-outcome ${outcome.happened ? "taken" : ""}`} aria-pressed=${picked === outcome.ref}
        aria-description=${outcome.happened ? t`${event.what}，已经发生` : event.what}
        onClick=${() => onPick(outcome.ref)}>
        <span class="pg-top"><b>${outcome.happened && html`<${Icon} name="check" size=${13} />`}${outcome.label}</b>
          ${outcome.probability != null && html`<span class="num muted">${outcome.probability}%</span>`}</span>
        ${outcome.probability != null && html`<span class="pg-bar" aria-hidden="true"><i style=${`width:${outcome.probability}%`}></i></span>`}
        <span class=${`pg-call ${outcome.acts.length ? "act" : ""}`}>${shut ? event.ended ? t("不再询问") : event.asks ? t("没有选这个") : t("不会发生了") : outcomeCalls(outcome)}</span>
        ${outcome.then && html`<span class="pg-then">${bare(outcome.then)}</span>`}
      </button>
      ${after.map((then) => html`<button type="button" class="pg-also" key=${then.id} onClick=${() => onPick(then.id)}>
        <${Icon} name="arrow" size=${12} rotate=${90} />接着等：${then.what}</button>`)}
      ${opened(outcome.ref)}
    </div>`;
  };

  const eventNode = (event) => {
    const state = eventState(event);
    const folded = view !== "full" && state === "later" && !holds(event);
    const follows = event.after.map((ref) => outcomeOf.get(ref)).filter(Boolean);
    return html`<li class=${`pg-step ${state}`} key=${event.id}>
      ${follows.length > 0 && html`<div class="pg-after">接在 ${follows.map(({ event: before, outcome }) => html`<button type="button" class="pg-also"
        key=${outcome.ref} onClick=${() => onPick(outcome.ref)}>${before.what} · ${outcome.label}</button>`)} 之后</div>`}
      <div class="pg-head"><span class="pg-dot" aria-hidden="true"></span>
        <button type="button" class=${`pg-node pg-event ${state}`} aria-pressed=${picked === event.id}
          onClick=${() => onPick(event.id)}>
          <span class="pg-kicker"><span class="when">${eventWhen(event)}</span></span>
          <b>事件：${event.what}</b>
          <span class=${`pg-state ${event.unwatched ? "loose" : state}`}>${eventStands(event)}${folded ? t` · ${event.outcomes.length} 种结果，点开看` : ""}</span>
        </button></div>
      ${opened(event.id)}
      ${!folded && !event.by_indicator && !event.asks && event.outcomes.length > 1 && html`<div class="pg-order">${t("按顺序核对各项证据。前面的条件尚无定论时，暂不采用后面的结果。")}</div>`}
      ${!folded && html`<div class="pg-outcomes">${event.outcomes.map((outcome) => outcomeNode(event, outcome))}</div>`}
    </li>`;
  };

  const lines = priceLines(plan), called = atOnce(plan);
  const above = lines.filter((step) => plan.price == null || step.price >= plan.price);
  const below = lines.filter((step) => plan.price != null && step.price < plan.price);
  return html`<div class="pg" role="group" aria-label="计划图：现在盯着的价位、接下来等的事件、每种结果之后做什么">
    <div class="pg-tree">
      <div class="pg-root">
        <button type="button" class="pg-node pg-now" aria-pressed=${picked == null} onClick=${() => onPick(null)}>
          <span class="pg-kicker">现在</span><b>${now}</b>
        </button>
        ${opened(null)}
        ${called.length + lines.length > 0 && html`<ul class="pg-lines" aria-label="现在生效的线：价格到了哪里，做什么">
          ${called.map(line)}${above.map(line)}
          ${plan.price != null && lines.length > 0 && html`<li class="pg-here"><span>现价 ${money(plan.price)}</span></li>`}
          ${below.map(line)}
        </ul>`}
      </div>
      ${events.length > 0 && html`<ol class="pg-timeline" aria-label="接下来等的事件，按先后排">${events.map(eventNode)}</ol>`}
    </div>
  </div>`;
}

/**
 * The events in the order they can come: each after the events it waits on, and of those that are
 * free to come, the earliest first. An event comes before whatever waits on it, so it counts as soon
 * as the soonest of those where that is sooner than its own date - or where it has none: an event
 * with no date that nothing waits on comes after those with one. A wait that loops back on itself,
 * which a plan should not have, is taken as it comes rather than left out.
 */
export function inOrder(events) {
  const ownerOf = new Map(events.flatMap((event) => event.outcomes.map((outcome) => [outcome.ref, event.id])));
  const waitsOn = new Map(events.map((event) => [event.id, event.after.map((ref) => ownerOf.get(ref)).filter((id) => id && id !== event.id)]));
  const waitedBy = new Map(events.map((event) => [event.id, events.filter((next) => waitsOn.get(next.id).includes(event.id))]));
  const soonest = new Map();
  const when = (event, seen = new Set([event.id])) => {
    if (!soonest.has(event.id)) {
      const later = waitedBy.get(event.id).filter((next) => !seen.has(next.id)).map((next) => when(next, new Set([...seen, next.id])));
      soonest.set(event.id, [event.due || "9999", ...later].reduce((first, time) => (time < first ? time : first)));
    }
    return soonest.get(event.id);
  };
  const placed = new Set(), sorted = [];
  while (sorted.length < events.length) {
    const left = events.filter((event) => !placed.has(event.id));
    const free = left.filter((event) => waitsOn.get(event.id).every((id) => placed.has(id)));
    const next = (free.length ? free : left).reduce((best, event) => (when(event) < when(best) ? event : best));
    placed.add(next.id);
    sorted.push(next);
  }
  return sorted;
}

/** One line for an event's outcomes, for a place that has no room for the graph. */
export const outcomeLine = (outcome) => (outcome.probability != null
  ? t`${outcome.label}（${outcome.probability}%）：${bare(outcome.then) || t("按原计划继续")}`
  : t`${outcome.label}：${bare(outcome.then) || t("按原计划继续")}`);
