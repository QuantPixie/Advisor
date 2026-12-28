// Overview: what needs attention today, across the whole watchlist.

import { useQuoteFeed, visitor } from "../visitor.js";
import { Combined } from "../combined-accounts.js";
import { api } from "../api.js";
import { Suggestions } from "../allocation.js";
import { AssistantEntry } from "../assistant.js";
import { Guide, STARTERS, useGuide } from "../first-run.js";
import { ago, dateTime, integer, pct, plain, price } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { gainAt, useTicks } from "../live.js";
import { alertLink, cardLink, itemKey, kept, putOff } from "../long-actions.js";
import { brief, QueueCard } from "../queue.js";
import { Stress } from "../risk.js";
import { ForecastScore } from "../relative.js";
import {
  Card, Chip, Delta, Empty, Grade, Icon, Meter, Moving, RiskMeter, SampleTag, Segmented, Snapshot, Sparkline, StanceBadge, SyncNotice, toast, useAsync, useClock, useLive, useMeta, useView, ViewSwitch,
  volatilityLabel, severity,
} from "../ui.js";

const JOB_LABEL = { onboarding: t("正在回补新闻"), queued: t("排队分析中"), running: t("正在分析") };
// How prices reach the page: pushed as they trade, or asked for every few minutes when the push is not up.
// The lines of a plan are judged the same way: within seconds of a touch, or at the next refresh.
const STREAM = { live: t("行情实时推送"), connecting: t("正在接通实时行情"), off: t("实时行情待命"), busy: t("实时行情未接通"),
  refused: t("实时行情未接通"), down: t("实时行情重连中") };

/** Type-ahead box that adds a ticker to the watchlist. */
export function AddSymbol({ onAdded, autofocus }) {
  const [text, setText] = useState("");
  const [matches, setMatches] = useState([]);
  const [busy, setBusy] = useState(false);
  const box = useRef(null);
  const request = useRef(0);
  const [looking, setLooking] = useState(false);
  const [index, highlight] = useState(-1);
  const reset = (look) => {
    request.current++;
    setMatches([]);
    highlight(-1);
    setLooking(look);
  };
  useEffect(() => {
    if (!looking || !text.trim()) return;
    const id = ++request.current;
    const show = (items) => { if (request.current === id) setMatches(items); };
    const timer = setTimeout(() => api.get(`/symbols?q=${encodeURIComponent(text.trim())}`).then(show, () => show([])), 180);
    return () => { clearTimeout(timer); request.current++; };
  }, [text, looking]);
  useEffect(() => {
    if (!looking) return;
    const close = (event) => { if (!box.current?.contains(event.target)) reset(false); };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, [looking]);
  const navigate = (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape" || event.key === "Tab") {
      reset(false);
      return;
    }
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    setLooking(true);
    if (!matches.length) return;
    const next = event.key === "ArrowDown" ? (index + 1) % matches.length
      : index > 0 ? index - 1 : matches.length - 1;
    highlight(next);
    box.current.querySelector(`#symbol-choice-${next}`)?.scrollIntoView({ block: "nearest" });
  };
  const add = async (symbol) => {
    if (!symbol || busy) return;
    reset(false);
    setBusy(true);
    try {
      await api.post("/watchlist", { symbol });
      toast({ title: t`${symbol.toUpperCase()} 已加入自选`, body: t("正在回补近期新闻并生成首份研判，通常需要一两分钟。"), icon: "check", tone: "good" });
      setText("");
      onAdded && onAdded(symbol.toUpperCase());
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="search add-symbol" ref=${box}
    onSubmit=${(event) => { event.preventDefault(); add(matches[Math.max(0, index)]?.symbol || text.trim()); }}>
    <${Icon} name="plus" size=${13} />
    <input class="input" role="combobox" aria-label="添加股票" placeholder="代码或公司名" readOnly=${api.readOnly} value=${text}
      autocomplete="off" aria-autocomplete="list" aria-expanded=${Boolean(matches.length)}
      aria-controls=${matches.length ? "symbol-matches" : null} aria-activedescendant=${index >= 0 ? `symbol-choice-${index}` : null}
      autofocus=${autofocus} disabled=${busy} onKeyDown=${navigate} onFocus=${() => setLooking(true)}
      onInput=${(event) => { reset(true); setText(event.target.value); }} />
    ${matches.length > 0 && html`<div class="menu" role="listbox" id="symbol-matches" aria-label="匹配的股票">
      ${matches.map((match, i) => html`<div key=${match.symbol} id=${`symbol-choice-${i}`} role="option"
        aria-selected=${index === i} class=${index === i ? "menu-item on" : "menu-item"}
        onClick=${() => add(match.symbol)}>
        <span class="symbol" style="width:56px">${match.symbol}</span><span class="muted clip">${match.name}</span></div>`)}
    </div>`}
  </form>`;
}

function Kpi({ label, icon, value, note }) {
  return html`<div class="card kpi">
    <div class="kpi-label"><${Icon} name=${icon} size=${14} />${label}</div>
    <div class="kpi-value">${value}</div>
    <div class="kpi-note">${note}</div>
  </div>`;
}

function WatchTable({ rows, fresh, full, queue }) {
  // What a stock's analysis waits for, where the queue says: "排队" alone leaves the reader guessing.
  const place = Object.fromEntries((queue?.rows || []).map((row) => [row.symbol, row]));
  return html`<div class="table-wrap"><table class=${`watchlist-table ${full ? "full" : "compact"}`}>
    ${!full && html`<colgroup><col class="col-stock" /><col class="col-price" /><col class="col-day" />
      <col class="col-spark" /><col class="col-verdict" /><col class="col-note" /></colgroup>`}
    <thead><tr>
      <th>股票</th><th class="right">${api.history ? t("收盘") : t("现价")}</th><th class="right">${api.history ? t("当日") : t("今日")}</th><th>${api.history ? t("近 6 日") : t("近 60 日")}</th>
      <th>建议</th>${full && html`<th>把握</th><th>操纵风险</th><th>可持有性</th><th class="hide-narrow">波动</th>`}<th>最新结论</th>
    </tr></thead>
    <tbody>${rows.map((row) => {
      const advisory = row.advisory;
      const tick = fresh(row.symbol);
      const last = tick?.price ?? row.price;
      const gain = tick && row.cost_basis ? gainAt(tick.price, row.cost_basis, row.short) : row.unrealised_pct;
      return html`<tr class="watchlist-row" key=${row.symbol} onClick=${() => (location.hash = `#/stock/${row.symbol}`)}>
        <td><div class="row" style="gap:8px"><a class="ticker-sym" href=${`#/stock/${row.symbol}`}>${row.symbol}</a>
            ${row.muted && html`<span class="muted" title="已静音"><${Icon} name="mute" size=${13} /></span>`}</div>
          <div class="ticker-name clip">${row.name}</div></td>
        <td class="right num">
          <div class="price-main"><${Moving} value=${last}>${price(last)}<//></div>
          <div class="price-pnl nowrap">${visitor ? html`<${visitor.PaperPosition} row=${row} />` : api.history ? "—" : gain == null ? t("未持仓") : html`${t("持仓", "one stock")} <${Delta} value=${gain} digits=${1} />`}</div></td>
        <td class="right day-chg"><${Delta} value=${tick?.change_pct ?? row.change_pct} /></td>
        <td><${Sparkline} values=${row.sparkline} /></td>
        <td>${row.job ? html`<span class="row small muted" style="gap:6px"><span class="spinner"></span>${place[row.symbol] ? brief(place[row.symbol]) : JOB_LABEL[row.job]}</span>`
          : html`<${StanceBadge} stance=${advisory?.stance} />`}</td>
        ${full && html`<td>${advisory ? html`<${Meter} inline value=${advisory.conviction} label="把握" />` : "—"}</td>
        <td>${advisory ? html`<${RiskMeter} inline score=${advisory.manipulation.risk} label="操纵风险" />` : "—"}</td>
        <td>${advisory ? html`<span class="row nowrap" style="gap:8px" title=${advisory.holdability.label}>
          <${Grade} grade=${advisory.holdability.grade} /><span class="small muted hide-narrow">${advisory.holdability.label}</span></span>` : "—"}</td>
        <td class="hide-narrow">${row.volatility_gauge == null ? "—"
          : html`<${Meter} inline value=${row.volatility_gauge} tone=${severity(row.volatility_gauge)} display=${volatilityLabel(row.volatility_gauge)} label="波动" />`}</td>`}
        <td class="watch-note">${advisory
          ? html`<div class="note-main clamp-2">${advisory.headline}</div><div class="note-time">${ago(advisory.created_at)} · ${advisory.trigger}</div>`
          : html`<span class="note-empty">尚无研判</span>`}</td>
      </tr>`;
    })}</tbody>
  </table></div>`;
}

/** The brokerage account the reader connected: balances, and what it holds. Read-only. */
function Portfolio({ portfolio, onChanged, fresh, full }) {
  const { account } = portfolio;
  const positions = portfolio.positions.map((row) => {
    const tick = fresh(row.symbol);
    return !tick ? row : { ...row, price: tick.price, market_value: tick.price * row.shares, day_change_pct: tick.change_pct,
      unrealised_pl: (tick.price - row.cost_basis) * row.shares, unrealised_pct: gainAt(tick.price, row.cost_basis, row.shares < 0) };
  });
  // What the positions have gained or lost since the broker last reported is the account's gain or loss too.
  const equity = account.equity + positions.reduce((moved, row, index) => moved + row.market_value - portfolio.positions[index].market_value, 0);
  const today = account.last_equity ? (equity / account.last_equity - 1) * 100 : null;
  const watch = (symbol) => (event) => {
    event.stopPropagation();
    api.post("/watchlist", { symbol }).then(onChanged, (error) => toast({ title: error.message, icon: "alert", tone: "serious" }));
  };
  const offerWatch = positions.some((row) => !row.watched);
  return html`<${Card} flush title="持仓" icon="wallet" class="portfolio-card"
    sub=${portfolio.simulated || typeof account.paper !== "boolean" ? accountKind(portfolio)
      : t`来自你的 ${account.broker} ${accountKind(portfolio)}账户，只读取，不下单`}>
    <div class=${`portfolio-body ${full ? "full" : "compact"}`}>
      <div class="minis">
        <div class="mini"><span>账户净值</span><b class="num"><${Moving} value=${equity}>${price(equity)}<//></b>${today != null && html`<${Delta} value=${today} />`}</div>
        <div class="mini"><span>现金</span><b class="num">${price(account.cash)}</b></div>
        <div class="mini"><span>购买力</span><b class="num">${price(account.buying_power)}</b></div>
        <div class="mini" title="盘前、盘后和夜盘的买单按这个金额核对"><span>隔夜购买力</span><b class="num">${price(account.overnight_buying_power)}</b>${account.overnight_buying_power == null && html`<small class="muted">券商未提供</small>`}</div>
      </div>
      ${positions.length === 0 ? html`<${Empty} icon="wallet" title="账户里没有股票持仓" />` : html`<div class="table-wrap"><table class="holdings-table">
        <thead><tr><th>股票</th><th class="right">数量</th><th class="right">成本</th><th class="right">现价</th><th class="right">市值</th>
          <th class="right">浮动盈亏</th><th class="right">占净值</th><th class="right">今日</th>${offerWatch && html`<th></th>`}</tr></thead>
        <tbody>${positions.map((row) => html`<tr key=${row.symbol} class=${row.watched ? "link" : ""}
          onClick=${() => row.watched && (location.hash = `#/stock/${row.symbol}`)}>
          <td>${row.watched ? html`<a class="symbol" href=${`#/stock/${row.symbol}`}>${row.symbol}</a>` : html`<span class="symbol">${row.symbol}</span>`}${row.shares < 0 ? html` <span class="small muted">做空</span>` : ""}</td>
          <td class="right num" data-caption=${t("数量")}>${integer(Math.abs(row.shares))}</td>
          <td class="right num" data-caption=${t("成本")}>${price(row.cost_basis)}</td>
          <td class="right num" data-caption=${t("现价")}><${Moving} value=${row.price}>${price(row.price)}<//></td>
          <td class="right num" data-caption=${t("市值")}>${price(row.market_value)}</td>
          <td class="right num" data-caption=${t("浮动盈亏")}>${row.unrealised_pl == null
            ? html`<${Delta} value=${row.unrealised_pct} digits=${1} />`
            : html`<${Delta} value=${row.unrealised_pl} suffix=${row.unrealised_pct == null ? "" : ` (${pct(row.unrealised_pct, 1)})`} dollars />`}</td>
          <td class="right num" data-caption=${t("占净值")}>${plain(equity ? (100 * row.market_value) / equity : row.weight_pct, 1, "%")}</td>
          <td class="right" data-caption=${t("今日")}><${Delta} value=${row.day_change_pct} /></td>
          ${offerWatch && html`<td class="right">${row.watched ? html`<span class="small muted">已在自选</span>`
            : html`<button class="btn small" onClick=${watch(row.symbol)}><${Icon} name="plus" size=${13} />加入自选</button>`}</td>`}
        </tr>`)}</tbody>
      </table></div>`}
    </div>
  <//>`;
}

/**
 * What waits for the reader, before anything else on the page: the steps of a plan whose moment has
 * come, each one click from its order; the alerts that could not wait; then what is coming up this week.
 * Each opens the stock's action card over this page (`longcard.js`), on the step or event it is about.
 * `arrangements`: the awaited events an outcome of which calls for an order that could be confirmed
 * now. One the week ahead already lists is offered there; the others (later, or without a date) are
 * listed after it, each once.
 */
function Attention({ plan, urgent, unattended, stepIds, arrangements, plans, trading, progress }) {
  // An event the reader kept for their own judgment under the plan in force is not offered again (`kept`),
  // nor is a sale they decided on and then put off.
  const [, retold] = useState(0);
  useLive(["kept"], () => retold((count) => count + 1), 0);
  const asked = (item) => !kept(item.symbol, plans[item.symbol]).has(item.kind === "exit" ? putOff(item.step, item.due) : itemKey(item.kind, item.step));
  // A signed edition or a tab left open can outlive a scheduled check. Its date
  // stops being upcoming without deciding anything about the event itself.
  const now = Date.now(), horizon = now + 7 * 86400000;
  const due = plan.filter((item) => item.status === "due" && (item.kind !== "exit" || asked(item)));
  const ahead = plan.filter((item) => {
    const when = Date.parse(item.due);
    return item.status === "waiting" && now < when && when <= horizon;
  });
  const count = due.length + urgent.length;
  const same = (left, right) => left.symbol === right.symbol && left.step === right.step;
  const early = arrangements.filter((item, index) => (item.due == null || Date.parse(item.due) > now)
    && arrangements.findIndex((row) => same(row, item)) === index && !due.some((row) => same(row, item)) && asked(item));
  const beyond = early.filter((item) => !ahead.some((row) => same(row, item)));
  const toCard = (item) => cardLink({ symbol: item.symbol, planId: plans[item.symbol], focus: itemKey(item.kind, item.step) });
  // The lines nothing stands ready for; their price coming would only tell the reader. Where orders may
  // be confirmed in advance, that is what every one of them is offered: such an order also goes out
  // before the open and after the close, and waits for days. Where they may not, the lines that can
  // rest at the broker are offered that. `protect`: protection the analyst would buy with options and
  // the holding does not have - the stop's equal, and an order to look at now. `decide`: the steps the
  // analyst advised a use of options for, where which way they are carried out is the reader's to say;
  // `arrange`: the steps they chose options for that have no order yet.
  const loose = unattended.map((row) => {
    const ids = stepIds?.[row.symbol] || {};
    const left = kept(row.symbol, plans[row.symbol]);
    const include = (kind, index) => !left.has(itemKey("step", ids[kind]?.[index]));
    const visible = (kind) => (row[kind] || []).filter((_, i) => include(kind, i));
    const first = ["arrange", "rest", ...(trading?.standing ? ["confirm"] : [])]
      .flatMap((group) => (ids[group] || []).filter((_, i) => include(group, i)))[0];
    return { ...row, decide: row.decide || [], rest: visible("rest"), confirm: visible("confirm"), arrange: visible("arrange"),
      focus: first && !row.decide?.length ? itemKey(first === "position" ? "way" : "step", first) : undefined };
  })
    .map((row) => (trading?.standing ? { ...row, rest: [], confirm: [...row.rest, ...row.confirm] } : { ...row, confirm: [] }))
    .filter((row) => row.rest.length + row.confirm.length + row.protect.length + row.decide.length + row.arrange.length > 0);
  const lines = loose.reduce((total, row) => total + row.rest.length + row.confirm.length, 0);
  const cover = loose.reduce((total, row) => total + row.protect.length, 0);
  const ways = loose.reduce((total, row) => total + row.decide.length + row.arrange.length, 0);
  const quiet = early.length ? t("可提前安排的事件") : ahead.length ? t("未来一周") : t("暂无待办");
  const unset = t("未挂单或预授权，到价只提醒。");
  const optionsAhead = Boolean(trading?.standing && trading?.options);
  return html`<${Card} flush class=${`attention${count + lines + cover + ways + ahead.length + beyond.length ? "" : " calm-card"}`} icon=${count || lines || cover || ways || beyond.length ? "target" : "check"}
    title=${count ? t("待处理") : ways ? t`${ways} 步待安排` : lines ? t("待安排的价位线") : cover ? t("待核对的期权保护") : quiet}
    sub=${!count && !ways && lines ? unset : null}
    actions=${count > 0 ? html`<span class="plan-status due">${count} 件</span>` : lines > 0 && html`<span class="plan-status loose">${lines} 条只提醒</span>`}>
    ${count + lines + cover + ways + ahead.length + beyond.length + progress.length > 0 && html`<div class="feed">
      ${due.map((item) => html`<a class="feed-item" data-decision=${item.advice != null ? item.symbol : null} key=${`${item.symbol}-${item.step}`} href=${`#/stock/${item.symbol}?see=plan`} onClick=${toCard(item)}>
        <div class="row between wrap" style="gap: 8px 12px">
          <div class="attention-decision"><b>${item.symbol}</b> · ${item.label}
            ${(item.advice || item.reading) && html`<div class="small">${item.advice || item.reading}</div>`}
          </div>
          <span class="btn small primary">${item.kind === "position" ? t("查看分仓") : item.advice != null ? t("审批建议") : item.reading ? t("去决定") : t("去处理")}<${Icon} name="chevron" size=${13} /></span>
        </div>
      </a>`)}
      ${urgent.map((row) => html`<a class="feed-item" key=${`urgent-${row.id}`} href=${alertLink(row)}
        onClick=${row.symbol ? cardLink({ symbol: row.symbol, alertId: row.id }) : null}>
        <div class="row between wrap" style="gap: 6px 12px">
          <span><b>紧急</b> · ${row.title}</span>
          <span class="btn small">查看<${Icon} name="chevron" size=${13} /></span>
        </div></a>`)}
      ${count > 0 && (loose.length > 0 || (!ahead.length && beyond.length > 0)) && html`<h2 class="attention-ahead">可提前安排</h2>`}
      ${loose.map((row) => html`<a class="feed-item" data-arrange=${row.symbol} key=${`loose-${row.symbol}`} href=${`#/stock/${row.symbol}?see=plan`} onClick=${cardLink({ symbol: row.symbol, planId: plans[row.symbol], focus: row.focus })}
        title=${[...row.decide, ...row.arrange, ...row.rest, ...row.confirm, ...row.protect].join("\n")}>
        <div class="row between wrap" style="gap: 6px 12px">
          <span><b>${row.symbol}</b> · ${[row.decide.length && t`${row.decide.length} 步待选正股或期权`, row.arrange.length && t`${row.arrange.length} 笔期权订单待安排`,
            row.rest.length && t`${row.rest.length} 条可挂单`, row.confirm.length && t`${row.confirm.length} 条可预授权`,
            row.protect.length && (optionsAhead ? t`未买入保护（${row.protect.join(t("、"))}）可下单或预授权`
              : t`未买入保护（${row.protect.join(t("、"))}）`)].filter(Boolean).join(t("，"))}</span>
          <span class="btn small">去安排<${Icon} name="chevron" size=${13} /></span>
        </div></a>`)}
      ${progress.length > 0 && html`<details class="review-progress">
        <summary>${t`系统跟进中 · ${progress.length} 项`}<span class="small muted">无需操作</span></summary>
        ${progress.map((item) => html`<a class="feed-item" key=${`reading-${item.symbol}-${item.step}`}
          href=${`#/stock/${item.symbol}?see=plan`} onClick=${toCard(item)}>
          <div class="row between wrap" style="gap:4px 8px"><span><b>${item.symbol}</b> · ${item.label}</span>
            ${item.next && html`<span class="small muted">${t`下次检查 ${dateTime(item.next)}`}</span>`}</div>
          ${item.detail && html`<div class="small muted">${item.detail}</div>`}
        </a>`)}
      </details>`}
      ${ahead.length > 0 && (count > 0 || loose.length > 0) && html`<h2 class="attention-ahead">未来一周</h2>`}
      ${ahead.map((item) => html`<a class="feed-item" key=${`${item.symbol}-${item.step}`} href=${`#/stock/${item.symbol}?see=plan`} onClick=${toCard(item)}>
        <div class="row between wrap" style="gap: 6px 12px">
          <span class="muted"><b style="color: var(--ink)">${item.symbol}</b> · ${item.label}</span>
          ${!item.label.includes(dateTime(item.due)) && html`<span class="small muted nowrap">${dateTime(item.due)}</span>`}
          ${early.some((row) => same(row, item)) && html`<span class="btn small long-open">提前安排<${Icon} name="chevron" size=${13} /></span>`}
        </div></a>`)}
      ${beyond.length > 0 && ahead.length > 0 && html`<h2 class="attention-ahead">可提前安排的事件</h2>`}
      ${beyond.map((item) => html`<a class="feed-item" key=${`early-${item.symbol}-${item.step}`} href=${`#/stock/${item.symbol}?see=plan`} onClick=${toCard(item)}>
        <div class="row between wrap" style="gap: 6px 12px">
          <span class="muted"><b style="color: var(--ink)">${item.symbol}</b> · ${item.label}</span>
          <span class="btn small long-open">提前安排<${Icon} name="chevron" size=${13} /></span>
        </div></a>`)}
    </div>`}
  <//>`;
}

export function AdvisoryItem({ advisory, onClick }) {
  return html`<a class="feed-item" href=${`#/stock/${advisory.symbol}`} onClick=${onClick}>
    <div class="stack tight">
      <div class="row wrap" style="gap:8px">
        <span class="symbol">${advisory.symbol}</span><${StanceBadge} stance=${advisory.stance} />
        ${advisory.sample && html`<${SampleTag} />`}
        ${advisory.stance_changed_from && html`<${Chip} icon="refresh">观点变化<//>`}
        ${advisory.guarded && html`<${Chip} icon="shield" title="模型的建议被风控规则下调">规则已干预<//>`}
        <span class="grow"></span><span class="small muted">${ago(advisory.created_at)}</span>
      </div>
      <div class="headline">${advisory.headline}</div>
      <div class="meta">
        <span>${advisory.trigger}</span><span class="sep"></span>
        <span>把握 ${advisory.conviction}</span><span class="sep"></span>
        <span>操纵风险 ${advisory.manipulation.level}</span><span class="sep"></span>
        <span>可持有性 ${advisory.holdability.grade}</span><span class="sep"></span>
        <span>短期 ±${Number(advisory.range_pct).toFixed(0)}%</span>
      </div>
    </div>
  </a>`;
}

function Scorecard() {
  // Analysis of six months of plans and price history can wait until this part is within reach.
  const marker = useRef(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (near) return;
    const observer = new IntersectionObserver(([item]) => {
      if (item.isIntersecting) setNear(true);
    }, { rootMargin: "240px" });
    observer.observe(marker.current);
    return () => observer.disconnect();
  }, [near]);
  return near ? html`<${ScoreDetails} />` : html`<div class="score-marker" ref=${marker} />`;
}

function ScoreDetails() {
  const { data, error, reload } = useAsync(() => api.get("/scorecard"), []);
  useLive(["advisory"], detail => { if (visitor && detail?.edition) reload(); }, 0);
  if (visitor && data) return html`<${visitor.ResultsSummary} record=${error ? null : data.record} />`;
  if (!data) return html`<${Card} title="建议复盘" icon="scale">
    ${error ? html`<div class="row wrap">${error.message} <button class="btn" onClick=${reload}>重试</button></div>`
      : html`<span class="spinner"></span>`}
  <//>`;
  const judged = data.groups.reduce((total, group) => total + (group.leaned || 0), 0);
  const taken = (data.views || []).reduce((total, view) => total + view.count, 0);
  return html`<div class="stack"><${ForecastScore} value=${data.assessment} />
  <${Card} title="建议复盘" icon="scale" sub=${t`过去 180 天的建议放到今天看对了多少，对照同期持有 ${data.benchmark}`}>
    <p class="small muted">从建议发出后的首个收盘起，再过一个交易日，按写入价和最新报价逐份统计。方向按未舍入的超额判断，中性建议和平局不计入正确率。基准与自身相比算平局。</p>
    ${taken > 0 && data.calendar_available === false && html`<p class="note">交易日历不可用。按已有日线日期和美东 16 时估算，可能遗漏缺失的交易日或提前收市。</p>`}
    <div class="table-wrap score-table" role="region" aria-label=${t("建议复盘")} tabindex="0">
      <table class="data">
        <thead><tr><th>类别</th><th class="right">平均涨跌</th><th class="right">相对大盘</th><th class="right">方向正确</th></tr></thead>
        <tbody>${data.groups.map((g) => html`<tr>
          <td>${g.label}</td>
          <td class="right"><${Delta} value=${g.average_return_pct} digits=${1} /><div class="small muted">${g.count} 份</div></td>
          <td class="right"><${Delta} value=${g.average_excess_pct} digits=${1} /><div class="small muted">${g.matched != null && t`${g.matched} 份`}</div></td>
          <td class="right num">${g.hit_rate_pct == null ? "—" : `${g.hit_rate_pct}%`}
            <div class="small muted">${g.leaned ? `${g.right}/${g.leaned}` : ""}${g.ties > 0 && html`<div>平局 ${g.ties}</div>`}</div></td></tr>`)}</tbody>
      </table>
    </div>
    ${data.groups.map((group) => {
      const gaps = omissions(group);
      return gaps && html`<div class="small muted">${group.label} · ${gaps}</div>`;
    })}
    ${judged < 20 && html`<div class="small muted" style="margin-top: 12px">目前可判方向的建议只有 ${judged} 份，不足以评价建议质量。</div>`}
    ${taken > 0 && html`<div class="stack score-periods" style="margin-top: 18px">
      <div class="stack tight">
        <div class="label">走过同样长的时间之后</div>
        <div class="small muted" style="line-height: 1.7">上表用最新报价，行情上涨时早期建议更占优势。下表将同一只股票连续同方向的建议合为一段，从段首建议后的首个收盘起算，按已结算日线比较同期超额。同股各段可能重叠，不能视为独立样本。</div>
      </div>
      ${data.coverage && html`<div class="minis">${data.sessions.map((n) => {
        const c = data.coverage[n];
        return html`<div class="mini" key=${n}><span>${n} 个交易日后</span>
          <b>${c.count} 段 · ${c.symbols} 只股票</b>
          <span class="small muted">可判方向 ${c.leaned} 段，同股重叠 ${c.overlap} 段</span>
          ${c.leaned < 20 && html`<span class="small muted">可判不足 20 段，样本较少</span>`}
        </div>`;
      })}</div>`}
      ${data.views.filter((view) => view.count > 0).map((view) => html`<div class="stack tight" key=${view.label}>
        <div class="row between wrap"><span>${view.label}</span><span class="small muted">${view.count} 段看法，共 ${view.advisories} 份建议</span></div>
        <div class="minis">${data.sessions.map((sessions) => html`<div class="mini" key=${sessions}>
          <span>${sessions} 个交易日后</span><${Aged} span=${view.horizons[sessions]} /></div>`)}</div>
      </div>`)}
    </div>`}
    ${data.plan_record && html`<${PlanRecord} ...${data.plan_record} />`}
  <//>
  ${data.forecasts && html`<${Forecasts} ...${data.forecasts} />`}</div>`;
}

/** The probabilities on file before an official release, against what an independent source then said. */
export function Forecasts({ scored, needed, enough, brier, uniform, bands, judges, suggested, gaps, events }) {
  const left = [
    gaps.pending && t`还没有结果 ${gaps.pending}`, gaps.dependent && t`只有标准模型或媒体给的答案 ${gaps.dependent}`,
    gaps.untimed && t`缺官方发布时间 ${gaps.untimed}`, gaps.late && t`发布前没有存档 ${gaps.late}`,
    gaps.changed && t`裁决对应的问法已改 ${gaps.changed}`, gaps.disputed && t`裁决互相矛盾 ${gaps.disputed}`,
  ].filter(Boolean).join(t("，"));
  return html`<${Card} title="AI 概率成绩单" icon="scale" fold="forecasts"
    summary=${enough ? t`${scored} 个事件，Brier 分 ${brier}，等概率参照 ${uniform}` : t`已计分 ${scored}/${needed} 个事件，还不能下结论`}>
    <div class="stack tight">
      ${enough ? html`
        <div class="minis">
          <div class="mini"><span>计分事件</span><b>${scored}</b></div>
          <div class="mini"><span>Brier 分</span><b>${brier}</b></div>
          <div class="mini"><span>等概率参照</span><b>${uniform}</b></div>
        </div>
        <div>${brier < uniform ? t("AI 给的概率比平均分配更接近结果。") : brier > uniform ? t("AI 给的概率还不如平均分配接近结果。") : t("AI 给的概率和平均分配一样接近结果。")}
          <span class="small muted"> Brier 分越低越好，范围 0 到 2。</span></div>
        <div class="table-wrap" role="region" aria-label=${t("按概率分档")} tabindex="0"><table class="data">
          <thead><tr><th>预估概率</th><th class="right">结果数</th><th class="right">平均预估</th><th class="right">实际发生</th></tr></thead>
          <tbody>${bands.map((band) => html`<tr key=${band.from_pct}><td class="num" style="white-space:nowrap">${band.from_pct}–${band.to_pct}%</td>
            <td class="right num">${band.count}</td><td class="right num">${band.count ? `${band.expected_pct}%` : "—"}</td>
            <td class="right num">${band.count ? `${band.actual_pct}%` : "—"}</td></tr>`)}</tbody>
        </table></div>`
      : html`<div>已计分 ${scored} 个事件，满 ${needed} 个才显示分数。样本太少，还看不出概率准不准。</div>
        <progress max=${needed} value=${scored} aria-label=${t("已计分事件")} style="width:100%"></progress>`}
      ${scored > 0 && html`<div class="small muted">裁决来源：规则判定 ${judges.rule} 个，官方原文 ${judges.official} 个，读者确认 ${judges.reader} 个。</div>`}
      ${suggested > 0 && html`<div class="small muted">读者确认中有 ${suggested} 个采用了系统建议。</div>`}
      ${left && html`<div class="small muted">共存档 ${events} 个事件，未计分的有：${left}。</div>`}
      <div class="small muted">计划保存时，每种结果的概率随即存档，之后不能改。计分只用官方发布前最后一次存档，同一事件只算一次。以前的计划没有存档，不计分。</div>
      <div class="row wrap"><a class="btn small" download href="/api/scorecard/forecasts.json"><${Icon} name="download" size=${14} />导出汇总 JSON</a>
        <span class="small muted">只有汇总数字，不含股票、事件内容和账户。</span></div>
    </div>
  <//>`;
}

function PlanRecord({ lines: l, events: e }) {
  if (!l.count && !e.count && !e.invalid) return null;
  const j = e.judges;
  return html`<div style="margin-top: 18px">
    <${Card} title="计划触发与事件裁决" fold="plan-record"
      summary=${t`可判触发先后 ${l.stop_first + l.target_first}/${l.count} 份，事件可评分 ${e.scored}/${e.count} 个`}>
      <div class="stack tight">
        <div class="label">止损与首个目标</div>
        <div>共 ${l.count} 份计划。止损先触发 ${l.stop_first} 份，目标先触发 ${l.target_first} 份。</div>
        <div class="small muted">仅有止损记录 ${l.stop_only} 份，仅有目标记录 ${l.target_only} 份，其余 ${l.unknown} 份无记录或先后不明。只比较同版计划保留的触发时间，不能还原盘中走势或成交。</div>
        <div class="label">事件概率与已记录裁决</div>
        <div>概率有效的事件共 ${e.count} 个，可评分 ${e.scored} 个。无答复 ${e.pending} 个，结论不明 ${e.unclear} 个，另排除 ${e.excluded} 个。缺少有效概率 ${e.invalid} 个。</div>
        ${e.scored > 0 && html`<div class="small muted">评分依据来自人工 ${j.reader} 个、模型 ${j.model} 个、指标 ${j.indicator} 个、公告判定 ${j.source} 个、双媒体核实 ${j.media || 0} 个。</div>`}
        <div class="small muted">同一事件可能出现在多版计划中，裁决也包括模型自己的判断。概率准不准，看「AI 概率成绩单」。</div>
      </div>
    <//>
  </div>`;
}

function omissions(s) {
  return [
    s.pending && t`未到期 ${s.pending}`, s.missing_price && t`缺股价 ${s.missing_price}`,
    s.missing_benchmark && t`缺基准 ${s.missing_benchmark}`, s.unknown_calendar && t`日期不明 ${s.unknown_calendar}`,
    s.unit_changes && t`疑似拆股或合股，未比较 ${s.unit_changes} 份`,
    s.interior_gaps && t`中间缺日 ${s.interior_gaps}`,
  ].filter(Boolean).join(t("，"));
}

function Aged({ span }) {
  const basis = [
    span.matched != null && t`超额样本 ${span.matched}`,
    span.leaned && t`方向对了 ${span.right}/${span.leaned}`, span.ties && t`平局 ${span.ties}`, omissions(span),
  ];
  return html`<${Delta} value=${span.average_excess_pct} digits=${1} />
    ${span.count > 0 && html`<span class="small muted">平均涨跌 ${pct(span.average_return_pct, 1)}（${span.count} 段）</span>`}
    <span class="small muted">${basis.filter(Boolean).join(t("，"))}</span>`;
}

function Watchlist({ rows, fresh, full, queue }) {
  const [held, setHeld] = useState(false);
  const [sort, setSort] = useState("");
  const filtered = held ? rows.filter((row) => row.paperHolding || row.unrealised_pct != null || row.cost_basis != null) : [...rows];
  if (sort) {
    // Rank on the same tick as the displayed change. Missing readings always come last.
    const move = (row) => fresh(row.symbol)?.change_pct ?? row.change_pct;
    const direction = sort === "gainers" ? -1 : 1;
    filtered.sort((a, b) => {
      const one = move(a), other = move(b);
      return one == null || other == null ? Number(one == null) - Number(other == null) : direction * (one - other);
    });
  }
  const tools = html`<div class="row wrap watch-tools">
    <${Segmented} options=${[["all", t("全部")], ["held", visitor ? visitor.held : t("已持仓")]]} value=${held ? "held" : "all"}
      onChange=${(key) => setHeld(key === "held")} name=${t("筛选自选股")} />
    <select class="select" aria-label="自选股排序" value=${sort} onChange=${(event) => setSort(event.target.value)}>
      <option value="">默认排序</option><option value="gainers">涨幅优先</option><option value="losers">跌幅优先</option>
    </select>
  </div>`;
  return html`<${Card} flush title=${t`自选股 · ${filtered.length}`} icon="layers" class="watchlist-card" actions=${tools}>
    ${filtered.length ? html`<${WatchTable} rows=${filtered} fresh=${fresh} full=${full} queue=${queue} />`
      : html`<${Empty} icon="wallet" title="自选股中暂无持仓"><button class="btn" onClick=${() => setHeld(false)}>查看全部</button><//>`}
  <//>`;
}

/** Inspect the observed closes behind a watchlist sparkline, without loading a stock or a new feed. */
function ClosingPrices({ rows }) {
  const [symbol, choose] = useState("");
  const [span, setSpan] = useState(60);
  const [point, setPoint] = useState(null);
  const names = rows.filter(({ sparkline: prices }) => prices?.length > 1 && prices.every((x) => Number.isFinite(x) && x > 0));
  if (!names.length) return null;
  const row = names.find((r) => r.symbol === symbol) || names[0];
  const values = row.sparkline.slice(-span);
  const last = values.length - 1;
  const at = point == null ? last : Math.min(last, point);
  const low = Math.min(...values), high = Math.max(...values);
  const y = (v) => high === low ? 58 : 102 - 88 * (v - low) / (high - low);
  const line = values.map((v, i) => `${(i * 500 / last).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const label = at === last ? t("最近收盘") : t`前 ${last - at} 个交易日`;
  const gain = (values[at] / values[0] - 1) * 100;
  return html`<section class="closes" aria-label="自选股收盘走势">
    <div class="row between">
      <div class="row ticker-select">
        <select aria-label="切换自选股" value=${row.symbol} onChange=${(e) => { choose(e.target.value); setPoint(null); }}>
          ${names.map((r) => html`<option key=${r.symbol} value=${r.symbol}>${r.symbol}</option>`)}
        </select>
        <${Icon} name="chevron" rotate=${90} size=${14} />
      </div>
      <div class="row periods" role="group" aria-label="交易日">
        ${[5, 20, 60].map((n) => html`<button key=${n} aria-pressed=${span === n}
          disabled=${n !== 60 && row.sparkline.length < n} onClick=${() => { setSpan(n); setPoint(null); }}>${t`${n} 日`}</button>`)}
      </div>
    </div>
    <div class="close-price num">
      <strong>${price(values[at])}</strong>
      <div><div>${label}</div><span title="相对区间首个收盘价">${pct(gain)}</span></div>
    </div>
    <div class="close-chart">
      <svg width="100%" height="100%" viewBox="0 0 500 120" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id="price-wash" x1="0" x2="0" y1="0" y2="1">
          <stop stop-color="#478cff" stop-opacity=".52"/><stop offset="1" stop-color="#285bf0" stop-opacity=".02" />
        </linearGradient></defs>
        <polygon points=${`0,120 ${line} 500,120`} fill="url(#price-wash)" />
        <polyline points=${line} stroke="#a1ceff" stroke-width="1.9" vector-effect="non-scaling-stroke" stroke-linejoin="round" fill="none"/>
      </svg>
      <div class="probe" style=${`left:${at/last*100}%;--y:${y(values[at])/1.2}%`}></div>
      <input type="range" aria-label="逐日查看收盘价" min="0" max=${last} value=${at}
        aria-valuetext=${`${label} · ${price(values[at])}`}
        onInput=${(e) => setPoint(Number(e.currentTarget.value))}
        onPointerMove=${(e) => {
          if (e.pointerType !== "mouse") return;
          const r = e.currentTarget.getBoundingClientRect();
          setPoint(Math.max(0, Math.min(last, Math.round((e.clientX - r.left) / r.width * last))));
        }}
        onPointerLeave=${(e) => { if (e.pointerType === "mouse" && !e.currentTarget.matches(":focus-visible")) setPoint(null); }}
        onBlur=${() => setPoint(null)} />
    </div>
    <div class="row between close-foot">
      <span>${t`${values.length} 个收盘价 · 涨跌相对首日`}</span>
      <a href=${`#/stock/${row.symbol}`}>查看个股 <${Icon} name="chevron" size=${13} /></a>
    </div>
  </section>`;
}

function accountKind(portfolio) {
  if (portfolio?.simulated) return t("模拟持仓");
  const paper = portfolio?.account?.paper;
  return paper === true ? t("模拟盘") : paper === false ? t("实盘") : t("账户类型未核实");
}

export function ModelStatus({ data }) {
  if (api.readOnly || data.analysis_outage || data.sample_answers) return null;
  const last = data.last_model_task;
  const status = !data.llm_ready ? t("尚未配置模型通道，无法初筛与研判。")
    : !last ? t("后台已配置模型通道，尚无任务结果。请核对账号，手动测试可能消耗额度。")
    : last.ok ? t`最近一次模型任务成功 · ${last.label} · ${dateTime(last.at * 1000)}`
    : t`最近一次模型任务失败 · ${last.label} · ${dateTime(last.at * 1000)}。请查看任务详情。`;
  return html`<div class=${data.llm_ready && last?.ok !== false ? "banner info" : "banner model"}>
    <${Icon} name="info" /><div class="grow">${status}</div>
    <div class="row wrap">
      <a class="btn small" href="#/models?group=channel">查看模型通道</a>
      ${data.llm_ready && !last?.ok && html`<a class="btn small" href="#/models?group=tasks">任务与提示词</a>`}
    </div>
  </div>`;
}

export function DemoNotice({ portfolio, samples, demo = false, simulated = true }) {
  return html`<div class="banner demo"><${Icon} name="alert" />
    <div class="grow"><b>${simulated ? t("模拟行情") : t("演示模式")}</b> · ${accountKind(portfolio)}
      ${demo && html`<div><b>演示模式不下单。</b></div>`}
      <div>${samples ? t("研判和回答都是内置示例，不调用模型，也不花额度。新闻可能来自真实来源，但没有人评估过。请勿据此投资。")
        : t("新闻和财报可能来自真实来源。你打开了真模型，调用会消耗额度或产生费用。请勿依据模拟行情投资。")}</div></div>
    ${simulated && html`<a class="btn small" href="#/settings">接入行情数据</a>`}</div>`;
}

export function OverviewPage({ params = {}, session, onSessionChanged }) {
  const { demo } = useMeta();
  const snapshot = useAsync(() => api.get("/overview"), []);
  const { data, error, reload, at } = snapshot;
  useLive(["quotes", "advisory", "news", "job", "alert", "alerts-read", "settings", "plan", "acted", "orders"], reload);
  useLive(["reconnected"], reload, 0);
  useClock();  // "三分钟前" keeps counting while nothing else changes
  const ticks = useTicks();
  const feed = useQuoteFeed(data);
  const [view] = useView();
  const guide = useGuide(data, params.guide);
  if (error && !data) return html`<${Empty} icon="alert" title=${error.message}><button class="btn" onClick=${reload}>重试</button><//>`;
  if (!data) return html`<div class="empty"><span class="spinner"></span></div>`;
  const { stats, watchlist, triage } = data;
  const connecting = guide.open && !guide.done.model;  // what fails for want of a model is what the guide is on
  const waiting = guide.open && guide.current !== "plan";  // and what is owed for it is asked for again at the guide's end
  const { stream } = feed;
  const fresh = (symbol) => ticks(symbol, at);  // a price pushed since this page's data arrived
  const index = data.benchmark && fresh(data.benchmark.symbol);
  const benchmark = data.benchmark && (index ? { ...data.benchmark, price: index.price, change_pct: index.change_pct } : data.benchmark);

  // Move the same keyed chart in reading order so view switches keep the ticker and range.
  const closes = html`<${ClosingPrices} key="closes" rows=${watchlist} />`;
  const metrics = view === "full" && html`<div key="metrics" class="grid kpis">
    <${Kpi} label="自选股" icon="layers" value=${stats.watching} note=${t`${watchlist.filter((row) => row.advisory).length} 只已有研判`} />
    <${Kpi} label="24 小时新闻" icon="news" value=${stats.news_24h}
      note=${t`${stats.material_24h} 条值得关注${stats.pending_triage ? t` · ${stats.pending_triage} 条待初筛` : ""}`} />
    <${Kpi} label="24 小时新研判" icon="spark" value=${stats.advisories_24h} note="由重要新闻、异动或定期复评触发" />
    <${Kpi} label="未读提醒" icon="bell" value=${stats.unread_alerts}
      note=${stats.unread_alerts ? html`<a href="#/alerts">去查看</a>` : t("没有待处理的提醒")} />
  </div>`;
  const list = watchlist.length ? html`<${Watchlist} key="list" rows=${watchlist} fresh=${fresh} full=${view === "full"} queue=${data.queue} />`
    : !guide.picking && html`<${Card} flush title="自选股" icon="layers" class="watchlist-card"><${Empty} icon="plus" title="先添加你关心的股票">
      <div class="stack" style="align-items:center">
        <div>输入股票代码，或从下方选择。</div>
        <div class="row wrap" style="justify-content:center">${STARTERS.map((symbol) => html`
          <button class="btn small" onClick=${() => api.post("/watchlist", { symbol }).then(reload, (error) => toast({ title: error.message, icon: "alert", tone: "serious" }))}>
            <${Icon} name="plus" size=${13} />${symbol}</button>`)}</div>
      </div><//><//>`;

  return html`<${Snapshot.Provider} value=${snapshot}><div class="overview-page">
    <${SyncNotice} />
    <div class="top-bar">
      <div class="title-group">
        <h1 class="page-title">今日概览</h1>
        <div class="market-status">
          ${api.history ? html`<span class="demo-tag">历史回放</span><span>${api.history.label}</span>`
            : html`<span class=${`status-dot${data.market_open ? "" : " closed"}`}></span>${data.market_open ? t("美股交易中") : t("美股休市")}`}
          ${benchmark && html`<span>标普 500 ETF</span><span class="market-price"><${Moving} value=${benchmark.price}>${price(benchmark.price)}<//></span>
            <${Delta} value=${benchmark.change_pct} />${benchmark.trend && html`<span>${benchmark.trend}</span>`}`}
          ${data.data_mode === "simulated" && html`<span class="demo-tag">演示数据</span>`}
          ${stream && html`<span class="status-line small" title=${stream.detail || (stream.state === "live" ? t`价格随成交推送，不用等刷新；计划里的价位线也按推送的价格判断，越线几秒内就有反应（${stream.feed}）` : "")}>
            <span class=${`dot ${stream.state === "live" ? "live" : stream.state === "connecting" || stream.state === "off" ? "" : "warn"}`}></span>${STREAM[stream.state] || stream.state}</span>`}
        </div>
        ${stream && ["busy", "refused", "down"].includes(stream.state) && html`<div class="small muted" style="margin-top: 6px; max-width: 720px">
          ${stream.detail}。在那之前价格仍按设置里的间隔定时刷新，计划里的价位线是否到价也按这个间隔判断。</div>`}
      </div>
      <div class="top-controls"><${ViewSwitch} /><${Suggestions} onAdded=${reload} />${!guide.picking && html`<${AddSymbol} onAdded=${reload} />`}</div>
    </div>
    ${guide.open && html`<${Guide} data=${data} guide=${guide} session=${session} onSessionChanged=${onSessionChanged} reload=${reload}
      add=${html`<${AddSymbol} onAdded=${reload} />`} />`}
    <div class="banners">
    ${!api.readOnly && watchlist.some(row => row.research_review?.reasons.length) && html`<div class="banner info">
      <${Icon} name="search" /><div class="row wrap"><b>需要复核的研判</b>
        ${watchlist.filter(row => row.research_review?.reasons.length).map(row =>
          html`<a class="btn small" href=${`#/stock/${row.symbol}`}>${row.symbol}</a>`)}
      </div></div>`}
    ${visitor && html`<${visitor.Notice} data=${feed} />`}
    ${(demo || data.data_mode === "simulated") && html`<${DemoNotice} portfolio=${data.portfolio} samples=${data.sample_answers} demo=${demo} simulated=${data.data_mode === "simulated"} />`}
    ${data.data_mode === "none" && !guide.open && !api.history && html`<div class="banner"><${Icon} name="alert" />
      <div class="grow"><b>尚未接入行情：</b>新闻与财报照常工作，但没有价格、走势图和期权分析。</div>
      <a class="btn small" href="#/settings">接入行情数据</a></div>`}
    ${data.market_error && html`<div class="banner"><${Icon} name="alert" />
      <div class="grow"><b>行情连接失败：</b>${data.market_error}</div>
      <a class="btn small" href="#/settings">检查行情数据的设置</a></div>`}
    ${data.account_error && html`<div class="banner"><${Icon} name="alert" />
      <div class="grow"><b>券商账户读取失败：</b>${data.account_error}</div>
      <a class="btn small" href="#/settings?group=broker">检查券商账户</a></div>`}
    ${(triage?.failed || triage?.told) && !connecting ? html`<div class="banner model" role="status"><${Icon} name="alert" />
      <div class="grow"><b>${!triage.failed ? t("标准初筛等待恢复确认") : triage.failures >= 2 ? t("标准初筛连续失败") : t("部分新闻待重试")}</b>
        <div>${t`共 ${triage.stories} 件新闻待初筛，其中 ${triage.failed} 件调用失败。`}</div>
        <div class="small muted">${[
          triage.progress ? t`上次标准初筛成功于 ${ago(triage.progress)}` : t("尚无标准初筛成功记录"),
          triage.waiting_since && t`最早等待时间 ${dateTime(triage.waiting_since)}`,
          triage.retry_at && data.llm_ready && t`下次重试 ${new Date(triage.retry_at).toLocaleTimeString()}`,
        ].filter(Boolean).join(" · ")}</div></div>
      <a class="btn small" href="#/models?group=channel">查看模型通道</a></div>` : null}
    ${data.analysis_outage && !guide.open && html`<div class="banner model"><${Icon} name="alert" />
      <div class="grow"><b>研判中断：</b>${data.analysis_outage.hint || t("模型调用接连失败。")}
        <div class="small muted">已连续失败 ${data.analysis_outage.failures} 次，第一次在${ago(data.analysis_outage.since)}：${data.analysis_outage.error}</div>
        <div class="small muted">恢复后会补齐队列中的研判。点“重新研判”可立即重试。</div></div>
      <a class="btn small" href="#/models?group=channel">查看模型通道</a></div>`}
    ${!data.advisories.length && !guide.open && !api.history && html`<${ModelStatus} data=${data} />`}
    </div>

    ${visitor && html`<${visitor.Plans} data=${data} />`}

    <div class=${`daily-board ${view}`}>
      <${Attention} plan=${data.plan || []} urgent=${data.urgent || []} unattended=${data.unattended || []} stepIds=${data.unattended_steps} arrangements=${data.arrangements || []}
      plans=${Object.fromEntries(watchlist.map((row) => [row.symbol, row.advisory?.id]))} trading=${data.trading} progress=${data.review_progress || []} />
      ${view === "full" ? [closes, metrics, list] : [list, closes]}
    </div>

    ${visitor && html`<${visitor.Portfolio} data=${data} full=${view === "full"} />`}
    ${data.portfolio && html`<${Portfolio} full=${view === "full"} portfolio=${data.portfolio} onChanged=${reload} fresh=${fresh} />`}
    <${Stress} stamp=${data} />
    ${!api.readOnly && html`<${Combined} />`}
    ${data.advisories.length > 0 && (!data.llm_ready || data.queue?.rows?.length > 0 || data.last_model_task?.ok === false)
      && html`<${ModelStatus} data=${data} />`}
    ${!waiting && html`<${QueueCard} queue=${data.queue} at=${at} />`}

    <${AssistantEntry} />
    <div class="grid two">
      <${Card} flush title="最新研判" icon="spark">
        ${data.advisories.length ? html`<div class="feed">${data.advisories.map((advisory) => html`<${AdvisoryItem} key=${advisory.id} advisory=${advisory} />`)}</div>`
          : html`<${Empty} icon="spark" title="还没有研判">${!watchlist.length ? t("添加自选股后，系统会安排首次研判。")
            : !data.llm_ready ? t("已添加自选股，请配置模型通道。")
            : waiting ? t("完成上面三步，就会写出第一份研判。")
            : data.queue?.rows?.length ? t("首份研判尚未完成，请查看研判队列。") : t("打开自选股，可查看研判进度或发起研判。")}<//>`}
      <//>
      <${Scorecard} />
    </div>
  </div><//>`;
}
