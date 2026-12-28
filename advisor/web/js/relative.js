// Separate forecasts, decisions and price observations. This module has no order or event API.
import { api } from "./api.js";
import { Cited } from "./cite.js";
import { pct, plain, price } from "./format.js";
import { html, t } from "./i18n.js";
import { Card, Icon } from "./ui.js";

const clock = new Intl.DateTimeFormat("sv-SE", { timeZone: "America/New_York", dateStyle: "short", timeStyle: "medium" });
const et = value => {
  const date = new Date(typeof value === "number" ? 1000 * value : value);
  return value && Number.isFinite(date.getTime()) ? clock.format(date) : "—";
};
const pp = (value, signed = true) => value == null ? "—" : t`${signed && value > 0 ? "+" : ""}${plain(value, 2)} 个百分点`;
const share = (a, b) => b ? `${a}/${b}` : "—";
export function sameForecast(report, row) {
  const forecast = report.analysis?.outlook;
  if (!row.prediction) return !forecast;
  const keys = ["beat_pct","low_pp","expected_pp","high_pp","stock_low_pct","stock_high_pct"];
  const changes = report.context?.study?.changes;
  return !!forecast && row.prediction.length === keys.length &&
    keys.every((key, i) => forecast[key] === row.prediction[i]) &&
    row.update === (changes?.length === 1 && changes[0] === "evidence");
}
const phase = {
  regular: t("常规时段"), pre_market: t("盘前"), after_hours: t("盘后"), overnight: t("隔夜"),
  closed: t("休市"), unknown: t("时段未知"),
};
const prompts = {
  due: t("已到复核时间"), news: t("出现需核查的新消息"), review_below: t("已到复核下限"),
  review_above: t("已到复核上限"), crossed: t("写成前行情已跨过计划或复核价位"),
  invalidation: t("报价已到失效价位"), peers: t("近五日相对同行的弱势已消失"),
};
const changes = {
  initial: t("首次判断"), evidence: t("证据更新"), direction: t("五日方向变化"), forecast: t("概率或区间变化"),
  plan: t("计划条件变化"), stance: t("操作建议变化"), risk: t("风险条件变化"), fact: t("有新事实"),
};

export function ResearchDue({ review, onAnalyse, job }) {
  if (!review?.reasons?.length) return null;
  return html`<div class="note research-due" role="status"><${Icon} name="alert" />
    <div class="grow"><b>${review.reasons.map(key => prompts[key]).join(" · ")}</b>
      <div class="small">仅提醒复核。事件结论、计划和交易授权均未改变。</div>
      <button type="button" class="btn small" onClick=${onAnalyse} disabled=${!!job}>重新研判</button></div>
  </div>`;
}

function Timeline({ row, observed }) {
  const ctx = row.context, job = ctx.timing, stories = ctx.news || [];
  const quote = ctx.quote_basis?.latest_price, close = ctx.quote_basis?.last_confirmed_close;
  const points = [
    [t("入队"), job?.queued_at], [t("开始研判"), job?.attempts?.[0]?.started_at],
    [t("资料截止"), ctx.study?.cutoff], [t("写成"), row.created_at],
    observed && [t("首次公开确认"), observed.confirmed],
    (ctx.replaced_at || observed) && [t("下一版写成"), ctx.replaced_at || observed?.replaced],
  ].filter(Boolean);
  return html`<details class="review-detail"><summary>版本、行情与时间线（美东时间）</summary>
    <div class="stack tight">
      ${quote && html`<div>${phase[quote.phase] || phase.unknown} · ${price(quote.price)} · ${et(quote.observed_at)}</div>`}
      ${close && html`<div>${t`可核对的常规收盘 · ${close.date} · ${price(close.price)}`}</div>`}
      ${ctx.study?.recheck?.at && html`<div>${t`写成前再核对 · ${et(ctx.study.recheck.at)} · ${price(ctx.study.recheck.price)}`}</div>`}
      ${stories.map(item => {
        const obs = ctx.observations?.find(o => o.news_id === item.id && !o.legacy);
        return html`<div class="advice"><b>${item.publisher}</b> · ${item.title}
          <div>${t`新闻发布 ${et(item.published_at)} · 已知最早披露 ${et(obs?.first_disclosed_at)}`}</div>
          ${item.accepted_at && html`<div>${t`文件受理 ${et(item.accepted_at)} · 首次发现 ${et(item.detected_at)}`}</div>`}
          <div>${t`首次采集 ${et(item.received_at)} · 本版接收 ${et(obs?.received_at)}`}</div></div>`;
      })}
      <dl class="review-dates">${points.map(([name, value]) => html`<dt>${name}</dt><dd>${et(value)}</dd>`)}</dl>
      ${observed?.next && html`<div>${t`下一份公开研判 #${observed.next}`}</div>`}
      <span class="small muted">缺失时点用横线表示。版本更替不能证明订单失效，采集和排队也会占用时间。</span>
    </div>
  </details>`;
}

function EventGap({ gap, shock }) {
  if (!gap && !shock) return null;
  return html`<div class="advice stack tight">
    <b>${gap?.from_checkpoint ? t("原计划中价格最低的不利情景") : t("事件跳空压力测试")}</b>
    ${gap && html`<div class="num">${t`不利情景 ${price(gap.low)}–${price(gap.high)} 美元 · 相对当时股价 ${pct(gap.low_pct)} 至 ${pct(gap.high_pct)}`}</div>
      <div>${t`计划首档 ${price(gap.entry)} · 止损价 ${price(gap.stop)}`}</div>
      ${gap.entry_risk === "through" && html`<b>不利区间整体低于首档，可能跳空穿过买入价。</b>`}
      ${gap.entry_risk === "inside" && html`<b>首档落在不利区间内。</b>`}
      ${gap.below_stop && html`<div>区间下沿低于止损价，不能保证按止损价成交。</div>`}`}
    ${shock && [[t("顺利解决"), shock.success], [t("延期或未决"), shock.delay], [t("失败或恶化"), shock.failure]]
      .map(([label, text]) => html`<div><b>${label}</b> · <${Cited} text=${text} /></div>`)}
  </div>`;
}

const labels = {
  touched: t("已触价"), touched_before: t("公开前已触价"), not_touched: t("观察期内未到价"),
  withdrawn: t("触及止损，后续不再观察"), conditional: t("另有事件条件，是否生效待核实"), unknown: t("无法还原"),
};
const why = {
  no_start: t("待确认公开时间"), superseded: t("观察前已被替换"), source_unverified: t("缺少未复权分钟行情"),
  splits_unchecked: t("拆股资料不完整"), split: t("跨越拆股日"), stop_order_unclear: t("止损先后不明"),
  missing_close: t("缺少收盘价"), text_withheld: t("部分依据未公开"), boundary: t("仅部分分钟落在有效期"),
  no_complete_interval: t("无完整交易分钟"), missing_bars: t("分钟行情有缺口"), closing_print: t("仅收盘价触及"),
  plan_unclear: t("买入档或止损条件不完整"), version_hidden: t("其间有未公开版本，无法还原"),
};
function Observation({ row, data }) {
  const returns = data.returns;
  const fifth = returns?.path?.find(([n]) => n === 5);
  const gain = fifth?.[1], excess = fifth?.[2], minute = data.minute;
  return html`<div class="stack tight">
    <b>持有与等待的代价</b>
    ${fifth ? html`<div>${t`${returns.from} 至 ${returns.to} · 持有涨跌 ${pct(gain)} · 相对 SPY ${pp(excess)} · 最大收盘回撤 ${pct(returns.drawdown_pct)}`}</div>
      ${row.stance === "avoid" && html`<div>${t`若全程持有零息现金，相对个股 ${pp(-gain)}，相对 SPY ${pp(excess - gain)}。`}</div>`}
      ${row.stance === "reduce" && html`<div>${t`若减下的部分改持现金，期末少跌 ${plain(Math.max(-gain, 0), 2)}%，放弃上涨 ${plain(Math.max(gain, 0), 2)}%。`}</div>`}
      ${minute && html`<div class="small muted">${t`辅助对照 · 首次公开确认后首个完整交易分钟 ${et(minute.start)} 开盘至同一终点，未复权超额 ${pp(minute.excess_pct)}。`}</div>`}`
      : html`<div class="small muted">缺完整的五日行情或公开确认，暂不计收益。</div>`}
    <b>未持有者与计划中的买入档</b>
    <div class="small muted">上方的未持有建议与这版计划剩余的买入档可能不同。仅观察常规时段价格，未推断挂单或成交。</div>
    ${data.replaced && html`<div>${t`本版截至 ${et(data.replaced)}，随后由 #${data.next} 替换。`}</div>`}
    ${data.plan.gap_code && html`<div>${why[data.plan.gap_code]}</div>`}
    ${!data.plan.entries.length && html`<div>这版计划未列可观察的买入档。</div>`}
    ${data.plan.entries.map(step => html`<div class="review-step">
      <b class="num">${price(step.price)}</b><div>${labels[step.status]}${step.gap_code && html` · ${why[step.gap_code] || t("证据不足")}`}
        ${step.at && html`<div class="small muted">${step.exact ? t("首次触价分钟") : t("可核对的触价分钟")} · ${et(step.at)}</div>`}
        ${step.price_at && html`<div class="small muted">${t`价格曾到达 · ${et(step.price_at)}，不代表条件已满足。`}</div>`}
      </div></div>`)}
    <div class="small muted">${data.confirmed === null ? t("历史回看从写成时观察，无法确认当时是否公开。") : t("公开追踪从首次确认起观察。")}
      ${data.plan.window[0] && data.plan.window[1] > data.plan.window[0] ? html`<div>${t`观察窗口 ${et(data.plan.window[0])} 至 ${et(data.plan.window[1])}（美东时间）。`}</div>` : ""}</div>
    <div class="small muted">分钟行情只保留最近 42 个自然日，超出范围或缺少拆股核对时，不能据此判断是否触价。</div>
  </div>`;
}

export function OutlookCard({ row, history = false }) {
  if (!row) return null;
  const view = row.analysis.outlook, ctx = row.context, study = ctx.study, obs = ctx.observation;
  const gap = obs?.gap || study?.gap;
  if (!view && !history && !gap) return null;
  const summary = view ? t`跑赢 SPY 的概率 ${view.beat_pct}% · 预计超额 ${pp(view.expected_pp)}` : t("当时未记录五日预测");
  return html`<${Card} title="五日判断与复核" icon="scale" fold="relative-outlook" summary=${summary}>
    <div class="stack relative-review">
      ${view ? html`<div class="row wrap between"><b>${summary}</b>
        ${view.beat_pct === 50 && html`<span class="muted">放弃方向判断</span>`}</div>
        <div class="small muted">${t`80% 预测区间 · 超额 ${pp(view.low_pp)} 至 ${pp(view.high_pp)} · 个股 ${pct(view.stock_low_pct)} 至 ${pct(view.stock_high_pct)}`}</div>
        ${study?.changes?.length > 0 && html`<div class="label">${study.changes.map(key => changes[key]).filter(Boolean).join(" · ")}</div>`}
        ${[[t("价格已反映什么"),view.discounted], [t("反方依据"),view.countercase], [t("如何证伪"),view.falsifier]]
          .map(([title, text]) => html`<div><div class="label small">${title}</div><${Cited} text=${text} /></div>`)}
        <div class="advice">${t`复核期限（美东）${et(study?.review_at)} · 提前复核下限 ${price(view.review_below)}，上限 ${price(view.review_above)}`}</div>`
        : html`<div class="muted">当时未记录五日预测，不从操作建议倒推概率。</div>`}
      <${EventGap} gap=${gap} shock=${view?.shock} />
      ${obs && html`<${Observation} row=${row} data=${obs} />`}
      ${!api.readOnly && history && html`<a class="small" href="#/activity">在日志中核对订单与成交记录</a>`}
      <${Timeline} row=${row} observed=${obs} />
    </div>
  <//>`;
}

const causes = {
  deal: t("交易事件"), filing: t("文件披露"), regulatory: t("监管"), financing: t("融资"),
  news: t("新闻"), initial: t("首次分析"), scheduled: t("定期复评"), anomaly: t("行情异动"),
  manual: t("手动发起"), plan: t("计划节点触发"), discussion: t("讨论后"), other: t("其他"),
};

function Breakdowns({ value }) {
  return html`<details class="review-detail"><summary>按股票、月份与事件拆分</summary>
    ${[[t("股票"),value.symbols],[t("起始月"),value.months],[t("事件或触发原因"),value.events]].map(([key, group]) =>
      html`<div class="stack tight"><b>${key}</b>
        ${Object.entries(group).map(([name, s]) => html`<div class="row wrap between">
          <span>${causes[name] || name}</span><span class="num">${t`方向判对 ${share(s.right, s.judged)} · 方向调整后超额 ${pp(s.signed_pp)}`}</span></div>`)}
      </div>`)}
  </details>`;
}

export function ForecastScore({ value, published = false }) {
  if (!value) return null;
  const s = value.last, pairs = s.paired;
  const summary = t`有预测 ${value.n - value.missing}/${value.n} · 可评分窗口 ${s.n} · 方向判对 ${share(s.right, s.judged)}`;
  const lines = value.plan_lines;
  return html`<${Card} title="五日预测 · 相对 SPY" icon="scale" fold="forecast-score" summary=${summary}>
    <div class="stack relative-review">
      <b>${summary}</b>
      <div class="small muted">${published ? t("从首次公开确认后的首个收盘起算。") : t("从写成后的首个收盘起算。")}
        同股同窗取末次有效预测，保留放弃方向的版本。证据更新在同一窗口不重复计票。</div>
      ${published && html`<div class="small muted">${t`签收跨过收盘的预测 ${value.delayed} 份 · 有首个完整交易分钟对照的研判 ${value.minute_n} 份`}</div>`}
      <div class="small">${t`未记录 ${value.missing} · 证据更新 ${value.updates} · 待确认 ${value.unconfirmed} · 同刻冲突 ${value.conflicts}`}</div>
      <div class="small">${t`待满五日 ${value.pending} · 行情不全 ${value.gaps} · 已评分中放弃方向 ${s.abstained}，持平 ${s.ties}`}</div>
      ${s.n ? html`<div class="small">${t`五日方向覆盖 ${share(s.n - s.abstained,s.n)} · 超额中枢平均绝对误差 ${pp(s.mae_pp,false)}`}</div>
      <div class="review-measures">
        <div><span>方向调整后超额</span><b>${pp(s.signed_pp)}</b></div>
        <div><span>概率误差 Brier</span><b>${plain(s.brier, 3)}</b></div>
        <div><span>超额区间命中</span><b>${share(s.covered, s.n)}</b></div>
        <div><span>个股区间命中</span><b>${share(s.stock_covered, s.n)}</b></div>
      </div>
      <div class="small muted">${t`目标覆盖率 80% · 平均区间宽度为超额 ${pp(s.width_pp,false)}，个股 ${pp(s.stock_width_pct,false)}。`}</div>
      <div class="small muted">${t`平均个股涨跌 ${pct(s.stock_pct)} · 相对 SPY ${pp(s.excess_pp)}`}</div>
      ${s.sector_n > 0 && html`<div class="small muted">${t`相对当时行业基准 ${pp(s.sector_pp)}（${s.sector_n} 个窗口）`}</div>`}
      <details class="review-detail"><summary>跑赢概率与实际频率</summary>
        <div class="small muted">Brier 是概率与实际结果（跑赢为 1，其余为 0）之差的平方均值，越低越好。50% 计入概率评分，方向弃权。</div>
        ${value.bands.map(band => html`<p>${t`${band.low}–${band.low === 80 ? 100 : band.low + 19}% · ${band.n} 个窗口 · 平均预测 ${plain(band.probability)}% · 实际跑赢 ${plain(band.frequency)}%`}</p>`)}
      </details>
      <details class="review-detail"><summary>与操作建议的同窗配对</summary>
        <div class="small muted">基线沿用操作建议的方向解释。仅比较同一份研判中双方都有方向的窗口。看多取超额，看空取相反数。最不利变化按各窗口最差收盘超额求均值。</div>
        ${Object.entries(value.checkpoints).map(([n, pair]) => html`<p>
          <b>${t`第 ${n} 日 · 配对 ${pair.n} 个窗口`}</b>
          <div>${t`方向调整后超额 · 建议 ${pp(pair.baseline.signed_pp)} · 预测 ${pp(pair.direction.signed_pp)}`}</div>
          <div>${t`最不利变化 · 建议 ${pp(pair.baseline.adverse_pp)} · 预测 ${pp(pair.direction.adverse_pp)}`}</div></p>`)}
        <div>${t`五日判对 · 建议 ${share(pairs.baseline.right,pairs.judged)} · 预测 ${share(pairs.direction.right,pairs.judged)}`}</div>
        <div class="small muted">${t`同窗可配对 ${share(pairs.n,s.n)} · 缺同源记录 ${pairs.incomparable} 个窗口。独立的新旧研究流程须另作前瞻检验。`}</div>
        <div class="small muted">${t`改取首份预测判对 ${share(value.first.right,value.first.judged)} · 连续同向段首 ${share(value.runs.right,value.runs.judged)} · 跳过重叠时段和重复文件 ${share(value.spaced.right,value.spaced.judged)}`}</div>
      </details>
      <${Breakdowns} value=${value} />` : html`<div class="muted">还没有可评分的五日预测。旧研判不补填，证据不足以比较效果。</div>`}
      ${lines && html`<details class="review-detail"><summary>计划与买入档观察</summary>
        <div class="stack tight">${Object.entries(lines).map(([status, count]) => html`<div class="row between"><span>${labels[status]}</span><b>${count}</b></div>`)}
          <div class="small muted">${t`按买入档计，触价不代表成交。已有后续版本的研判 ${value.superseded} 份。`}</div>
        </div>
      </details>`}
    </div>
  <//>`;
}
