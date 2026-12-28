// Only signed, already published research and matched close-to-close observations.
import { api } from "./api.js";
import { html } from "./i18n.js";
import { useState } from "./lib.js";
import { tr } from "./market.js";
import { ForecastScore } from "./relative.js";
import { initial, periods, summarize } from "./outcomes.js";
import { Card, Delta, Empty, Icon, Segmented, StanceBadge, onDemand, useAsync, useLive } from "./ui.js";

const Report = onDemand(() => import("./pages/stock.js"), "PastAdvisory");
const title = tr("Track record", "公开战绩");
const basisLabels = { history: tr("Historical review", "历史回看"), forward: tr("After publication", "公开后追踪") };
const labels = {
  all: tr("All", "全部"), ahead: tr("Beat SPY", "跑赢 SPY"), behind: tr("Trailed SPY", "跑输 SPY"),
  tie: tr("Tied SPY", "持平"), pending: tr("Pending", "待结算"), missing: tr("Data gaps", "缺数据"),
  stock: tr("Stock price missing", "缺个股收盘价"), spy: tr("SPY price missing", "缺 SPY 收盘价"),
  gap: tr("Gap in daily prices", "日线不完整"), unconfirmed: tr("Awaiting receipt", "待确认公开时间"),
  wrong: tr("Wrong direction", "方向错误"),
  neutral: tr("Trailed, neutral advice", "跑输，建议中性"),
  defended: tr("Trailed, defensive advice right", "跑输，防守正确"),
  behindWrong: tr("Trailed, direction wrong", "跑输，方向也判错"),
  aheadWrong: tr("Beat SPY, direction wrong", "跑赢，方向判错"),
};
const ways = {
  each: [tr("Every report", "逐份"), tr("One vote per report, so frequent updates weigh more.", "每份一票，更新越密，权重越大。")],
  equal: [tr("Same stock, same window", "同股同窗等权"), tr("One vote per stock and pair of closing dates, shared equally by its reports.", "同一股票、同一起止收盘日合计一票，由其中各份平分。")],
  last: [tr("Last direction in window", "同窗末次方向"), tr("The last report in each window whose advice has a direction.", "每个窗口取最后一份有方向的研判。")],
  first: [tr("First direction in window", "同窗首份方向"), tr("The first such report, for comparison.", "每个窗口取第一份有方向的研判，用来对照。")],
  runs: [tr("Start of each run", "连续同向段首"), tr("Only the report that opened a run of bullish or bearish advice.", "同股连续看多或看空，只计开头那一份。")],
};
const votes = n => String(+n.toFixed(1));
const proxy = tr("Buy and accumulate count as bullish, reduce and avoid as bearish, hold and watch as neutral. This measures the direction implied by the advice. Forecasts and plan outcomes are shown separately.",
  "买入和分批算看多，减仓和回避算看空，持有和观望算中性。这里衡量操作建议隐含的方向。五日预测和计划结果另列。");
const stamp = new Intl.DateTimeFormat("sv-SE", { timeZone: "America/New_York", dateStyle: "short", timeStyle: "short" });
const eastern = at => stamp.format(at * 1000);
const points = value => {
  if (value == null) return "—";
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  const amount = Math.abs(value);
  return sign + (amount > 0 && amount < 0.005 ? amount.toPrecision(2) : amount.toFixed(2)) + tr(" pp", " 个百分点");
};
const wrongLabel = (wrong, judged) => judged ? tr(`Wrong direction ${wrong}/${judged}`, `方向错误 ${wrong}/${judged}`)
  : tr("No directional verdicts", "暂无可判定方向的研判");
const general = tr("Stock returns vs. SPY before costs. Paper profits and losses appear on the overview.",
  "逐份对照 SPY，未扣交易成本。模拟盘盈亏见概览。");
const history = tr("Measured from writing. The original publication time is unknown.",
  "首次公开时间未知，按研判写成时间回看。");
const forward = tr("Measured from the first publication receipt. Unconfirmed reports stay pending.",
  "从收到网站首次公开确认时起算，未确认的列入待结算。");
const unavailable = tr("This edition has no verified track record yet.", "这一版还没有可核对的战绩。");
const periodName = n => tr(`${n} sessions`, `${n} 个交易日`);
const pageSize = 12;

export function ResultsSummary({ record }) {
  if (!record) return html`<${Card} title=${title} icon="scale"><div class="muted">${unavailable}</div><//>`;
  const basis = initial(record);
  const { sets, matched, judged, methods } = summarize(record, basis, periods[0]);
  const equal = methods.find(m => m.key === "equal");
  return html`<${Card} title=${title} icon="scale" sub=${basisLabels[basis] + " · " + periodName(periods[0])}>
    <div class="stack">
      <b class="small">${tr("Stock vs. SPY, by report", "个股相对 SPY，逐份")}</b>
      <div class="minis">${["ahead", "behind", "tie"].map(key => html`<div class="mini">
        <span>${labels[key]}</span><b class="num">${sets[key].length}</b></div>`)}</div>
      ${equal.units > 0 && html`<div class="small">${tr(`Counting each stock and window once, ${equal.behind} of ${equal.units} trailed SPY.`,
        `同股同窗只计一次，${equal.units} 个窗口中 ${equal.behind} 个跑输。`)}</div>`}
      <div class="small"><b>${tr("Direction of the advice", "操作建议的方向")}</b> · ${wrongLabel(sets.wrong.length, judged)}</div>
      ${sets.behind.length > 0 && html`<div class="small muted">${split(sets)}</div>`}
      <div class="small muted">${tr(`${matched} of ${sets.all.length} visible reports have paired returns.`, `当前展示 ${sets.all.length} 份研判，其中 ${matched} 份可与 SPY 比较。`)}
        ${tr(" ", "")}${basis === "history" ? history : forward}</div>
      <${Withdrawn} record=${record} basis=${basis} period=${periods[0]} />
      <div><a class="btn small" href="#/results">${tr("Review all results", "查看全部战绩")}<${Icon} name="chevron" size=${13} /></a></div>
    </div>
  <//>`;
}

const split = sets => tr(
  `Of ${sets.behind.length} reports that trailed, ${sets.neutral.length} were neutral, ${sets.defended.length} were rightly defensive and ${sets.behindWrong.length} had the direction wrong. Another ${sets.aheadWrong.length} beat SPY after bearish advice.`,
  `跑输的 ${sets.behind.length} 份里，${sets.neutral.length} 份建议中性，${sets.defended.length} 份防守正确，${sets.behindWrong.length} 份方向也判错。另有 ${sets.aheadWrong.length} 份看空后跑赢，同样判错。`);

function Withdrawn({record, basis, period}) {
  const { total, paired, behind } = record.absent[basis];
  if (!total) return null;
  const count = record.rows.filter(r => (r.confirmed === null ? "history" : "forward") === basis).length;
  const i = periods.indexOf(period);
  return html`<div class="small muted withdrawn">
    ${tr(`Across all stocks, ${count} of ${count+total} reports remain visible. ${total} are no longer displayed. Of ${paired[i]} with prior results, ${behind[i]} trailed SPY at last comparison.`,
      `全组累计公开 ${count+total} 份，${total} 份已撤下。撤下前有 ${paired[i]} 份可比，其中 ${behind[i]} 份跑输 SPY。以下只统计当前公开的研判。`)}
  </div>`;
}

const headers = [tr("Report · ET", "研判 · 美东时间"), tr("Close dates", "起止收盘日"), tr("Stock", "个股"), "SPY",
  tr("Difference", "超额"), tr("Relative result", "相对表现"), tr("Direction", "方向判断")];
function Line({ item, open, share }) {
  const { row, state, start, end, stock, spy, excess, correct } = item;
  const verdict = correct === false ? tr("Wrong", "错误") : correct ? tr("Correct", "正确")
    : excess == null ? "—" : state === "tie" ? tr("Tie", "持平不计") : tr("Neutral", "中性不计");
  return html`<tr data-result=${state}>
    <td><button type="button" class="result-report" onClick=${() => open(row)}>
      <span class="row wrap"><b>${row.symbol}</b><${StanceBadge} stance=${row.stance} /><${Icon} name="chevron" size=${12}/></span>
      <span class="small muted">#${row.id} · ${eastern(row.written)}</span>
      ${row.confirmed > 0 && html`<span class="small muted">${tr(`Confirmed ${eastern(row.confirmed)}`, `公开确认 ${eastern(row.confirmed)}`)}</span>`}
      ${row.prediction && html`<span class="small muted">${tr(`5-day P(beat) ${row.prediction[0]}%`, `五日跑赢概率 ${row.prediction[0]}%`)}
        ${row.update && tr(" · Evidence update"," · 证据更新")}</span>`}
      ${share > 1 && html`<span class="small muted">${tr(`1/${share} of this window's vote`, `占本窗口 1/${share} 票`)}</span>`}
    </button></td>
    <td data-caption=${headers[1]}><span class="result-dates num">${start ? html`<span>${start}</span><span>${end}</span>` : "—"}</span></td>
    <td class="right num" data-caption=${headers[2]}><${Delta} value=${stock} /></td>
    <td class="right num" data-caption="SPY"><${Delta} value=${spy} /></td>
    <td class="right num" data-caption=${headers[4]}>${points(excess)}</td>
    <td data-caption=${headers[5]}><strong>${labels[state]}</strong></td>
    <td data-caption=${headers[6]}>${verdict}</td>
  </tr>`;
}

// What opens from a row of the ledger. A new edition that no longer has this very report closes it.
export function ReportDetail({ selected, record, onClose }) {
  const listed = selected && record.rows.some(r => r.id === selected.id && r.symbol === selected.symbol
    && r.written === selected.written && r.stance === selected.stance &&
    r.update === selected.update && JSON.stringify(r.prediction) === JSON.stringify(selected.prediction));
  if (!listed) return null;
  return html`<${Report} id=${selected.id} expected=${selected} symbol=${selected.symbol} onClose=${onClose} />`;
}

// Which reports each way of counting rests on: choosing one lists them below.
function Methods({ methods, value, choose }) {
  const notes = m => [
    m.unclear > 0 && tr(`${m.unclear} unclear, with conflicting advice at one moment`, `${m.unclear} 处同一时刻方向冲突，不计`),
    m.waiting > 0 && tr(`${m.waiting} not yet comparable`, `${m.waiting} 段暂不可比`),
  ].filter(Boolean).join(tr(". ", "，"));
  return html`<div class="result-methods" role="group" aria-label=${tr("Ways of counting", "计数方式")} data-view-filter>
    ${methods.map(m => html`<button key=${m.key} type="button" data-method=${m.key} aria-pressed=${value === m.key} onClick=${() => choose(m.key)}>
      <span class="result-method"><b>${ways[m.key][0]}</b><span class="small muted">${ways[m.key][1]}</span>
        ${notes(m) && html`<span class="small muted">${notes(m)}</span>`}</span>
      <span class="result-figure"><span>${tr("Stock trailed SPY", "个股跑输 SPY")}</span><b class="num">${m.units ? `${m.behind}/${m.units}` : "—"}</b></span>
      <span class="result-figure"><span>${tr("Direction right", "方向判对")}</span><b class="num">${m.judged ? `${votes(m.correct)}/${m.judged}` : "—"}</b></span>
    </button>`)}
  </div>`;
}

function Ledger({ record, assessment }) {
  const [basis, choose] = useState(() => initial(record));
  const [period, span] = useState(periods[0]);
  const [symbol, stock] = useState("");
  const [filter, show] = useState("all");
  const [method, count] = useState("each");
  const [page, turn] = useState(0);
  const [selected, open] = useState(null);
  const symbols = [...new Set(record.rows.map(row => row.symbol))].sort();
  const current = symbols.includes(symbol) ? symbol : "";
  const { sets, matched, judged, groups, methods } = summarize(record, basis, period, current);
  const way = methods.find(m => m.key === method);
  const list = sets[filter].filter(item => way.ids.has(item.row.id)), pages = Math.ceil(list.length / pageSize);
  const at = Math.max(0, Math.min(page, pages - 1));
  const change = setter => value => { setter(value); turn(0); show("all"); };
  const context = basis === "history" ? history : forward;
  const behind = sets.behind.length, wrong = sets.wrong.length;
  return html`<div class="stack results-ledger">
    <div class="row wrap between result-controls" data-view-filter>
      <${Segmented} options=${Object.entries(basisLabels).reverse()} name=${title} value=${basis} onChange=${change(choose)} />
      <div class="row wrap">
        <${Segmented} options=${periods.map(n => [n, periodName(n)])} name=${tr("Horizon", "观察期")} value=${period} onChange=${change(span)} />
        <select class="input" value=${current} aria-label=${tr("Stock", "股票")} onChange=${e => change(stock)(e.target.value)}>
          <option value="">${tr("All stocks", "全部股票")}</option>
          ${symbols.map(s => html`<option value=${s}>${s}</option>`)}
        </select>
      </div>
    </div>
    <div class="result-context">
      <div>${context}</div>
      ${basis === "forward" && (record.since
        ? html`<span>${tr(`Tracking since ${eastern(record.since)} ET.`, `自美东时间 ${eastern(record.since)} 开始记录。`)}</span>`
        : html`<span>${tr("Publication receipts have not started. See Historical review for the archive.", "还没有开始记录公开回执，可切换到「历史回看」。")}</span>`)}
      <${Withdrawn} record=${record} basis=${basis} period=${period} />
    </div>
    <h2 class="result-heading">${tr("Stock vs. SPY, by report", "个股相对 SPY，逐份")}</h2>
    <div class="result-totals" role="group" aria-label=${tr("Filter results", "按结果筛选")} data-view-filter>
      ${["all", "ahead", "behind", "tie", "pending", "missing"].map(key => html`<button key=${key} type="button"
        data-filter=${key} aria-pressed=${filter === key} onClick=${() => { show(key); turn(0); }}>
        <span>${labels[key]}</span><b class="num">${sets[key].length}</b></button>`)}
    </div>
    <h2 class="result-heading">${tr("Direction of the advice, by report", "操作建议的方向，逐份")}</h2>
    <div class="small muted">${proxy}</div>
    <div class="row between wrap result-stats">
      <span>${tr(`Comparable reports ${matched}/${sets.all.length}`, `可比研判 ${matched}/${sets.all.length} 份`)}</span>
      <button type="button" class="btn small" data-filter="wrong" disabled=${!judged && filter !== "wrong"} aria-pressed=${filter === "wrong"}
        onClick=${() => { show(filter === "wrong" ? "all" : "wrong"); turn(0); }}>
        ${wrongLabel(wrong, judged)}
      </button>
    </div>
    <div class="row wrap result-split" role="group" aria-label=${tr("Trailing SPY and wrong direction", "跑输与判错的关系")} data-view-filter>
      ${["neutral", "defended", "behindWrong", "aheadWrong"].map(key => html`<button key=${key} type="button" class="btn small"
        data-filter=${key} disabled=${!sets[key].length && filter !== key} aria-pressed=${filter === key}
        onClick=${() => { show(filter === key ? "all" : key); turn(0); }}>${labels[key]} ${sets[key].length}</button>`)}
    </div>
    ${matched > 0 && html`<div class="row wrap small result-means">
      <span class="muted">${tr("Mean stock return less SPY", "个股相对 SPY 的平均超额")}</span>
      ${groups.map(({count, mean}, i) => count > 0 && html`<span class="num">
        ${[tr("Bullish","看多"),tr("Neutral","中性"),tr("Bearish","看空")][i]} (${count}) ${points(mean)}
      </span>`)}
    </div>`}
    <h2 class="result-heading">${tr("The same reports, counted differently", "换一种数法")}</h2>
    <div class="small muted">${tr("Select a row to list the reports behind it. Different windows of one stock can still overlap, so these are not independent samples.",
      "点选一行，下方列出它依据的研判。同一股票的不同窗口仍可能重叠，不能当作独立样本。")}</div>
    <${Methods} methods=${methods} value=${method} choose=${key => { count(key); turn(0); show("all"); }} />
    <${ForecastScore} value=${assessment?.[basis]?.[current || "all"]} published=${basis === "forward"} />
    <div class="row wrap between small muted">
      <span role="status">${tr(`${ways[method][0]} · ${labels[filter]} · ${list.length} reports`, `${ways[method][0]} · ${labels[filter]} · ${list.length} 份`)}</span>
      <span>${tr("Select a report to inspect the original reasoning.", "点击股票和时间，核对当时的研判。")}</span>
    </div>
    ${!list.length ? html`<${Empty} icon="scale" title=${tr("No matching reports", "当前条件下暂无研判")} />`
      : html`<table class="data result-table" aria-label=${title}>
        <thead><tr>${headers.map((label,i) => html`<th scope="col" class=${[2,3,4].includes(i) ? "right" : ""}>${label}</th>`)}</tr></thead>
        <tbody>${list.slice(at*pageSize, (at+1)*pageSize).map(item => html`<${Line} key=${item.row.id} item=${item} open=${open} share=${way.share?.get(item.row.id)} />`)}</tbody>
      </table>`}
    ${pages > 1 && html`<div class="row between result-pages">
      <button class="btn small" type="button" disabled=${at === 0} onClick=${() => turn(at-1)}>${tr("Previous", "上一页")}</button>
      <span class="num small">${at+1} / ${pages}</span>
      <button class="btn small" type="button" disabled=${at+1 >= pages} onClick=${() => turn(at+1)}>${tr("Next", "下一页")}</button>
    </div>`}
    <${Card} title=${tr("How to read this record", "统计口径")} icon="info" fold="public-results"
      summary=${tr(`${behind} trailed SPY. A bearish call can be correct when the stock trails.`, `${behind} 份跑输 SPY。看空后跑输，方向判断仍然正确。`)}>
      <div class="stack small muted">
        <div>${tr("The totals count each visible report once, and every report stays in the list. This public selection covers only part of the research.",
          "上方总数只统计当前公开的研判，每份计一次，明细全部保留。公开范围仅覆盖部分股票。")}</div>
        <div>${tr("Reports follow first confirmed publication. Reports in one batch and historical reports follow writing time. Unconfirmed reports and windows with data gaps are never given a direction. Conflicting advice at one moment is left out of the first, last and run counts. Neutral advice ends a run. If the first report of a run is not yet comparable, no later report stands in for it.",
          "先后按首次公开确认时间排，同批签收和历史回看按写成时间排。未确认公开或行情有缺口的不判方向。同一时刻建议互相冲突的，不计入首份、末次和段首。中性建议会结束一段连续方向。段首暂不可比时，不用后面的研判顶替。")}</div>
        <div>${tr("Compare the first scheduled NYSE close strictly after the reference time with the close 5, 20 or 60 sessions later. Only prior days count. Missing daily data, including an unexpected closure, leaves the result unscored.",
          "按纽交所预定日历，取起算时点之后的首个收盘，再与 5、20 或 60 个交易日后的收盘比较。只用美东今天以前的日线，临时休市等造成的数据缺口不计分。")}</div>
        <div>${tr("Both prices come from one daily series per symbol, using its adjustments. Subtract SPY’s return on the same dates before rounding. A bullish call needs a positive difference, a bearish one a negative difference. Neutral calls and ties have no directional verdict.",
          "同一标的两端价格取自同一日线序列，沿用数据源的复权方式。超额等于个股涨跌幅减去同期 SPY 涨跌幅。按未舍入值判断，看多跑赢或看空跑输为正确，中性和持平不判对错。")}</div>
      </div>
    <//>
    <${ReportDetail} selected=${selected} record=${record} onClose=${() => open(null)} />
  </div>`;
}

export function ResultsPage() {
  const { data, loading, error, reload } = useAsync(() => api.get("/scorecard"), []);
  useLive(["advisory"], detail => { if (detail?.edition) reload(); }, 0);
  return html`<div class="results-page stack">
    <div class="row between wrap">
      <h1 class="page-title">${title}</h1>
      ${data?.record && !error && html`<span class="small muted">${tr(`Updated ${eastern(data.record.asof)} ET`, `更新于美东时间 ${eastern(data.record.asof)}`)}</span>`}
    </div>
    <div class="muted">${general}</div>
    ${loading && !data ? html`<span class="spinner"></span>` : error || !data?.record
      ? html`<${Empty} title=${unavailable}><button class="btn small" onClick=${reload}>${tr("Retry", "重试")}</button><//>`
      : html`<${Ledger} record=${data.record} assessment=${data.assessment} />`}
  </div>`;
}
