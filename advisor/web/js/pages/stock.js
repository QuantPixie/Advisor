import "../../vendor/lightweight-charts.js";
// One stock: the verdict first, then every piece of evidence behind it.

import { useQuoteFeed } from "../visitor.js";
import { ApiError, confirmAnalysis, api, query } from "../api.js";
import { JobUsage } from "../model-usage.js";
import { AttemptTimes } from "../analysis-timing.js";
import { OutlookCard, ResearchDue, sameForecast } from "../relative.js";
import { OptionLadder, ProbabilityBar, QuarterBars, ScenarioRanges, scenarioName } from "../charts.js";
import { ago, dateTime, day, integer, pct, plain, price, usd } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useLayoutEffect, useRef, useState } from "../lib.js";
import { gainAt, useTicks } from "../live.js";
import { PriceChart } from "../pricechart.js";
import { Cited, SourceDrawer, Sources } from "../cite.js";
import { DecisionReplay } from "../decision-replay.js";
import { DiscussionPanel, SelectionBar } from "../discuss.js";
import { EventWatchCard } from "../event-watch.js";
import { agenda } from "../longcard.js";
import { kept, openLongCard } from "../long-actions.js";
import { LiveInstructions, PlanCard, planMarks, planSteps, restsAsSale } from "../plan.js";
import { AnalyseButton, progressLine, useProgress, useWork, WorkLive } from "../progress.js";
import { standing, Waiting } from "../queue.js";
import { Confirm, OrderTicket, WorkingOrders, blankOrder, cancelOrder, orderFromDraft, orderLines, prepareChange } from "../ticket.js";
import { Bullets, Credibility, Kv, Research } from "../trust.js";
import {
  Card, Chip, Delta, Drawer, Empty, Grade, Icon, Meter, Modal, Moving, RiskMeter, Segmented, SeverityIcon, StanceBadge, Term, toast,
  isSample, modelName, SampleTag, Snapshot, SyncNotice, syncTime, Unfolded, useAsync, useClock, useLive, useMeta, useView, ViewSwitch, volatilityLabel, severity,
} from "../ui.js";
import { Around, Moves, Reactions, Trends } from "../wider.js";
import { CompanyFacts, NewsDrawer, NewsRow, SentimentMark } from "./news.js";
import { AdvisoryItem } from "./overview.js";

const JOB_LABEL = { requesting: t("正在请求分析…"), onboarding: t("正在回补新闻…"), queued: t("已排队，即将开始分析…"), running: t("正在分析，通常需要一分钟左右…") };
const HORIZON = { days: t("短线（数日）"), weeks: t("波段（数周）"), months: t("长期（数月以上）") };
const BIAS = { up: t("偏上行"), down: t("偏下行"), sideways: t("震荡", "bias"), volatile: t("大幅波动") };
const HOLDABLE = { yes: t("拿得住"), conditional: t("有条件地拿得住"), no: t("拿不住") };
const NOTE_KIND = { event: t("事件", "note"), fact: t("事实"), question: t("待解"), resolved: t("已有定论"), user: t("我的备注") };
const CONSISTENCY_PART = {
  summary: t("综合分析"),
  holders: t("给持有者的建议"),
  non_holders: t("给未持有者的建议"),
};

const DRAFT_PART = { judgment: t("判断"), plan: t("操作计划"), horizon: t("长期价值与备忘") };

/**
 * The last draft the review before publication turned down, with what it still found: to read, never
 * a plan - no step, line or order is made from it, and the plan in force, if any, stays as it was.
 */
function RejectedDraft({ draft }) {
  return html`<details class="rejected-draft">
    <summary class="small"><${Icon} name="info" /> ${t`${dateTime(draft.at)} 写的研判没有通过发布前核对，没有生成计划，也不会据此下单。展开看草稿和没解决的问题，仅供参考。`}</summary>
    <div class="stack tight small" style="margin-top:10px; line-height:1.7">
      <div><b>没解决的问题</b>
        <ol>${draft.issues.map((issue, index) => html`<li key=${index}><span class="muted">${DRAFT_PART[issue.part] || issue.part}</span> · ${issue.problem}</li>`)}</ol></div>
      ${draft.headline && html`<div><b>草稿结论</b> · ${draft.headline}</div>`}
      ${draft.summary && html`<div><${Cited} text=${draft.summary} /></div>`}
      ${draft.action?.holders && html`<div><b>给持有者</b> · <${Cited} text=${draft.action.holders} /></div>`}
      ${draft.action?.non_holders && html`<div><b>给未持有者</b> · <${Cited} text=${draft.action.non_holders} /></div>`}
      ${draft.exit_condition && html`<div><b>退出条件</b> · <${Cited} text=${draft.exit_condition} /></div>`}
      ${draft.plan_summary && html`<div><b>草稿计划</b> · <${Cited} text=${draft.plan_summary} /></div>`}
      ${draft.events.length > 0 && html`<div><b>草稿里要等的事</b>
        <ul>${draft.events.map((event) => html`<li key=${event.id}>${event.what}：${event.question}
          <ol>${event.outcomes.map((outcome) => html`<li key=${outcome.key}>${outcome.label} → <${Cited} text=${outcome.then} /></li>`)}</ol></li>`)}</ul></div>`}
    </div>
  </details>`;
}

/** What set an analysis off, in the analyst's words: the reader has not read the news it goes on to judge. */
const Cause = ({ event }) => event?.what && html`<div class="small muted" style="line-height: 1.7"><b>起因：</b><${Cited} text=${event.what} /></div>`;

function Conviction({ advisory }) {
  const { model_conviction: raw, conviction_cap: cap } = advisory.analysis;
  return html`<div class="stack tight">
    <${Meter} label=${html`<${Term} name="conviction">把握程度<//>`} value=${advisory.conviction} />
    <div class="small muted">${raw == null ? t("这份研判未单独记录模型原分。")
      : cap == null ? t`模型原分 ${raw}，未限分。` : t`模型原分 ${raw}，规则上限 ${cap}。`}
      把握程度是主观评分，不代表胜率。最终分用于计算默认仓位，不提高仓位上限。</div>
  </div>`;
}

/**
 * The conclusion. `onEvidence()` opens what this analysis rests on that belongs to the story behind it:
 * how far that story can be trusted, and what was looked up on the web.
 */
function Verdict({ advisory, position, onEvidence, onAnalyse, job }) {
  const meta = useMeta();
  const [view] = useView();
  const { analysis, context } = advisory;
  const conflicts = (context.consistency?.conflicts || [])
    .map((part) => CONSISTENCY_PART[part]).filter(Boolean);
  // Said outright, not behind a click: the reader should know before they act on the conclusion.
  const review = conflicts.length > 0 && html`<div class="note consistency"><${Icon} name="alert" />
    <div class="stack tight">
      <b>研判方向不一致</b>
      <div>${t`系统发现${conflicts.join(t("、"))}与“${meta.stances[advisory.stance]}”的结论不一致。建议暂缓依据这份研判新增操作。`}</div>
      <div><button class="btn small" type="button" onClick=${onAnalyse} disabled=${!!job}>
        <${Icon} name="spark" size=${14} />${job ? t("正在重新研判") : t("重新研判这份计划")}</button></div>
    </div></div>`;
  const holding = Boolean(position);
  const zone = analysis.action.entry_low && analysis.action.entry_high
    ? `${price(analysis.action.entry_low)} – ${price(analysis.action.entry_high)}` : null;
  const model = advisory.model && html`<${Chip} icon="spark" title=${context.cost ? t`用时 ${context.cost.seconds} 秒，读写共 ${integer(context.cost.tokens)} tokens` : t("写这份研判的模型")}>
        ${modelName(advisory.model)}<//>`;
  const before = analysis.change_from_previous && analysis.change_from_previous !== "首次分析" && html`
    <div class="advice"><b>本次变化：</b><${Cited} text=${analysis.change_from_previous} /></div>`;
  const lead = html`<div class="row wrap">
      <${StanceBadge} stance=${advisory.stance} large />
      ${analysis.original_stance && html`<${Chip} icon="shield" title="模型原本的建议被规则下调">
        模型原建议：${meta.stances[analysis.original_stance]}<//>`}
      ${analysis.stance_changed_from && html`<${Chip} icon="refresh">此前为“${meta.stances[analysis.stance_changed_from]}”<//>`}
      ${isSample(advisory.model) && html`<${SampleTag} />`}
      ${context.data_mode === "simulated" && html`<span class="demo-tag" title="这份研判使用的价格与期权数据是模拟的"><${Icon} name="alert" size=${10} />基于模拟行情</span>`}
      <span class="small muted" title=${dateTime(advisory.created_at)}>${context.trigger_label} · ${ago(advisory.created_at)}
        ${view === "full" && html` · ${dateTime(advisory.created_at)}`}</span>
      ${view === "full" && model}
    </div>
    ${review}
    <h2 class="verdict-headline">${analysis.headline}</h2>
    ${before}
    ${analysis.if_wrong?.exit_condition && html`<div class="advice"><b>退出条件</b> · <${Cited} text=${analysis.if_wrong.exit_condition} /></div>`}
    <${Cause} event=${analysis.event} />
    ${view === "full" ? html`<p class="verdict-summary"><${Cited} text=${analysis.summary} /></p>`
      : html`<details class="ticket-basis"><summary>研判依据与数据</summary><p class="verdict-summary"><${Cited} text=${analysis.summary} /></p></details>`}
    ${context.job_usage && html`<${JobUsage} usage=${context.job_usage} />`}
    ${analysis.guardrails.map((note) => html`<div class="note"><${Icon} name="shield" /><div><b>风控规则介入：</b>${note}</div></div>`)}`;
  const found = (analysis.research || []).length;
  const basisLabel = context.research?.reused_from ? t("可信度与沿用证据")
    : found ? t`可信度与 ${found} 条查证结果` : t("消息可信度");
  const evidence = html`<button type="button" class="ticket-link" onClick=${onEvidence}><${Icon} name="shield" size=${13} />
    ${basisLabel}<${Icon} name="chevron" size=${12} /></button>`;
  const advisers = context.advice?.length > 0 && html`<details class="ticket-basis">
    <summary>这份研判咨询了顾问：${[...new Set(context.advice.map((item) => item.advisor))].join(t("、"))}</summary>
    <div class="stack" style="margin-top: 10px">${context.advice.map((item) => html`<div class="advice" key=${item.advisor}>
      <div class="label small"><${Icon} name="spark" size=${13} />${item.advisor}</div>
      <div style="white-space: pre-wrap; line-height: 1.65; color: var(--ink)">${item.opinion}</div>
      <details class="small muted" style="margin-top: 6px"><summary>分析师问的是</summary>
        <div style="white-space: pre-wrap; margin-top: 4px">${item.question}</div></details></div>`)}</div></details>`;
  const cases = [["holders", t("如果你已持有"), "wallet", holding], ["non_holders", t("如果你还没买"), "target", !holding]];
  const advice = ([key, label, icon, mine]) => html`<div class="advice" key=${key} style=${mine ? "box-shadow: inset 0 0 0 1.5px var(--ink)" : ""}>
    <div class="label small"><${Icon} name=${icon} size=${13} />${mine ? t`${label}（你的情况）` : label}</div>
    ${mine ? t("见「现在该做什么」中的持仓建议。") : html`<${Cited} text=${analysis.action[key]} />`}
  </div>`;
  const cap = analysis.position_cap_basis;
  const capFormula = cap && t`研判时：基础值 ${cap.before_discounts_pct}% × 波动系数 ${cap.volatility_factor} × 操纵风险系数 ${cap.manipulation_factor}，计算下限 ${cap.minimum_cap_pct}%。`;
  // Where the reader's risk budget, and not the grade, is what the ceiling came to.
  const capBudget = cap?.held_to_budget && (cap.through_gap
    ? t`止损在买入价下方 ${cap.at_risk_pct}%（这份计划在等事件，已计入止损位以下的跳空和滑点）：按风险预算，仓位最多占净值的 ${plain(cap.risk_budget_ceiling_pct, 1)}%，上限由预算封顶。`
    : t`止损在买入价下方 ${cap.at_risk_pct}%：按风险预算，仓位最多占净值的 ${plain(cap.risk_budget_ceiling_pct, 1)}%，上限由预算封顶。`);
  const capRoom = cap?.portfolio_room_pct != null && t`研判时整个账户的风险预算还剩净值的 ${plain(cap.portfolio_room_pct, 1)}% 可以给这只股票。`;
  const figures = html`<${Conviction} advisory=${advisory} />
    <${RiskMeter} label=${html`<${Term} name="manipulation">消息操纵风险<//>`} score=${analysis.manipulation.risk} level=${analysis.manipulation.level} />
    <div class="meter"><div class="meter-head"><span><${Term} name="holdability">可持有性<//></span>
      <b class="row" style="gap:8px">${context.holdability.label}<${Grade} grade=${context.holdability.grade} /></b></div></div>
    <${Kv} rows=${[
      [t("适用周期"), HORIZON[analysis.horizon]],
      [t("分批买入区间"), zone, t("模型认为值得分批买入的价格区间")],
      [html`<${Term} name="invalidation">失效位<//>`, analysis.action.invalidation_price ? price(analysis.action.invalidation_price) : null],
      [html`<${Term} name="cap">单只仓位上限<//>`, analysis.position_cap_pct == null ? null : `${analysis.position_cap_pct}%`, analysis.position_cap_pct > (analysis.position_cap_table_pct ?? Infinity)
        ? t`按可持有性、波动与操纵风险由规则计算，占总资金的比例。这份计划带止损，所以按你在设置里定的上限放宽；没有止损时是 ${analysis.position_cap_table_pct}%`
        : t("按可持有性、波动与操纵风险由规则计算，占总资金的比例")],
      [t("研判时股价"), price(advisory.price)],
    ]} />
    ${capFormula && html`<div class="small muted">${capFormula}${capBudget || ""}${capRoom || ""}</div>`}
    <div class="small muted"><${Cited} text=${analysis.caveats} /></div>`;
  if (view === "full") {
    return html`<div class="grid two">
      <div class="verdict">${lead}${advisers}<div class="grid pairs">${cases.map(advice)}</div><div>${evidence}</div></div>
      <div class="stack">${figures}</div>
    </div>`;
  }
  // The simple view: the conclusion and a few figures in a line. The advice for the reader's own case
  // is in the action card beside it, where what to do next is.
  return html`<div class="verdict">${lead}
    <div class="row wrap" style="gap: 6px">
      <${Term} name="conviction" chip>主观把握 ${advisory.conviction}<//>
      <${Term} name="manipulation" chip>消息操纵风险 ${analysis.manipulation.level}<//>
      <${Term} name="holdability" chip>可持有性 ${context.holdability.grade} · ${context.holdability.label}<//>
      ${evidence}
    </div>
    <details class="plan-more"><summary>${advisers ? t("参数、持仓建议与顾问意见") : t("参数与持仓建议")}</summary>
      <div class="row wrap small muted">${dateTime(advisory.created_at)} ${model}</div>
      <div class="grid two" style="margin-top: 10px">
        <div class="stack">${cases.filter(([, , , mine]) => !mine).map(advice)}${advisers}</div>
        <div class="stack">${figures}</div>
      </div></details>
  </div>`;
}

function Outlook({ advisory, options, market }) {
  const analysis = advisory?.analysis;
  const move = options?.expected_move;
  const summary = analysis
    ? t`未来约 ${analysis.short_term.window_days} 个交易日 ±${plain(analysis.short_term.range_pct, 1)}%，${BIAS[analysis.short_term.bias]} · 一到三个月：${
      analysis.scenarios.map((scenario) => `${scenarioName(scenario.name)} ${scenario.probability}%`).join(" / ")}`
    : move ? t`期权市场隐含：至 ${day(move.expiry)} 约 ±${move.pct}%` : t("首份研判生成后显示");
  return html`<${Card} title="走势预期" icon="trend" sub="短期看区间，中期看情景" fold="outlook" summary=${summary}>
    <div class="stack loose">
      <div class="stack tight">
        <div class="label">未来几个交易日</div>
        <div class="row wrap" style="gap: 14px">
          <div><span style="font-size: 26px; font-weight: 650; letter-spacing: -0.02em">±${plain(analysis?.short_term.range_pct ?? move?.pct, 1)}%</span>
            <span class="muted small"> ${analysis ? t`约 ${analysis.short_term.window_days} 个交易日` : move ? t`至 ${day(move.expiry)}` : ""}</span></div>
          ${analysis && html`<${Chip}>${BIAS[analysis.short_term.bias]}<//>`}
        </div>
        ${analysis && html`<div class="muted" style="line-height: 1.65"><${Cited} text=${analysis.short_term.reasoning} /></div>`}
        ${move && html`<div class="small muted">期权市场隐含：至 ${day(move.expiry)} 约 ±${move.pct}%，即 ${price(move.low)} – ${price(move.high)}（约七成概率落在此区间）。</div>`}
      </div>
      ${analysis && html`<div class="stack">
        <div class="label">未来一到三个月的三种情景</div>
        <${ProbabilityBar} scenarios=${analysis.scenarios} />
        <${ScenarioRanges} scenarios=${analysis.scenarios} price=${market?.price} expectedMove=${move} />
        <div class="stack tight">${analysis.scenarios.map((scenario) => html`<div class="small" style="line-height:1.6">
          <b>${scenarioName(scenario.name)}（${scenario.probability}%）</b> <${Cited} text=${scenario.narrative} />
          <span class="muted"> 信号：<${Cited} text=${scenario.trigger} /></span></div>`)}</div>
      </div>`}
    </div>
  <//>`;
}

/**
 * The stock's news of the last weeks in figures: how much of it, from whom, which way it leaned, how
 * far it could be trusted. One story's own credibility is shown with that story (the news drawer).
 */
function NewsFlow({ flow, symbol }) {
  const meta = useMeta();
  if (!flow) return null;
  const { direction, sources, risk } = flow;
  const lean = direction.up > direction.down ? t("偏利好") : direction.down > direction.up ? t("偏利空") : t("多空相当");
  const summary = !flow.stories ? t`近 ${flow.days} 天没有新闻`
    : [t`近 ${flow.days} 天 ${flow.stories} 件事`, t`值得关注 ${flow.material} 件`, lean, t`${flow.corroborated_pct}% 有多家报道`,
      risk && t`操纵风险平均${risk.level}`].filter(Boolean).join(" · ");
  const discounted = [
    flow.promotional > 0 && t`${flow.promotional} 篇措辞带推广色彩`,
    flow.single_source > 0 && t`${flow.single_source} 件事只有一家非权威来源在报`,
    flow.weighed > 0 && t`${flow.weighed} 篇对照计划后判断不影响做法（多为旧闻或观点）`,
    flow.noise > 0 && t`另有 ${flow.noise} 篇被规则当作噪音过滤`,
  ].filter(Boolean);
  return html`<${Card} title="消息面" icon="news" sub=${t`近 ${flow.days} 天这只股票的消息：有多少、谁在说、偏哪边、可信到什么程度`}
    fold="news-flow" summary=${summary}
    actions=${html`<a class="btn small ghost" href=${`#/news?symbol=${symbol}`}>逐条看<${Icon} name="chevron" size=${13} /></a>`}>
    ${!flow.stories ? html`<div class="muted">${flow.reading}</div>` : html`<div class="stack">
      <div class="minis">
        <div class="mini"><span>事件</span><b class="num">${flow.stories}</b><span class="small muted">${flow.articles} 篇报道</span></div>
        <div class="mini"><span>值得关注</span><b class="num">${flow.material}</b><span class="small muted">重要度 60 以上</span></div>
        <div class="mini"><span>触发研判</span><b class="num">${flow.analysed}</b><span class="small muted">次</span></div>
      </div>
      <div class="stack tight"><div class="label">方向（按事件）</div>
        <div class="row wrap" style="gap: 6px 18px">
          <span class="row" style="gap: 6px"><${SentimentMark} value=${100} /><b class="num">${direction.up}</b></span>
          <span class="row" style="gap: 6px"><${SentimentMark} value=${0} /><b class="num">${direction.flat}</b></span>
          <span class="row" style="gap: 6px"><${SentimentMark} value=${-100} /><b class="num">${direction.down}</b></span>
        </div></div>
      <div class="stack tight"><div class="label">谁在说（每件事取最可靠的来源）</div>
        <${Kv} rows=${Object.entries(sources).map(([tier, count]) => [meta.tiers[tier] || tier, t`${count} 件`])} /></div>
      <${Meter} label="有两家以上报道的事件" value=${flow.corroborated_pct} display=${`${flow.corroborated_pct}%`} />
      ${risk && html`<div class="stack tight">
        <${RiskMeter} label=${t`历次研判给消息评的操纵风险（平均，${flow.analysed} 次）`} score=${risk.average} level=${risk.level} />
        ${flow.analysed > 1 && html`<div class="small muted">最高的一次 ${risk.highest.risk}：${risk.highest.headline}（${dateTime(risk.highest.at)}）</div>`}
      </div>`}
      ${discounted.length > 0 && html`<div class="stack tight"><div class="label">要打折看的</div>
        <${Bullets} items=${discounted} icon="alert" tone="serious" /></div>`}
      <div class="advice"><div class="label small"><${Icon} name="info" size=${13} />一句话</div>${flow.reading}</div>
      <div class="small muted">单条消息可不可信、为它查证了什么，在那条消息里看：点下面“相关新闻”里的任意一条。</div>
    </div>`}
  <//>`;
}

function IfWrong({ advisory, holdability, market }) {
  const view = advisory?.analysis.if_wrong;
  const worst = market?.drawdown?.worst?.[0];
  const judged = view && t`模型判断：${HOLDABLE[view.holdable]}`;
  const summary = [t`可持有性 ${holdability.grade} · ${holdability.label}（规则评分 ${holdability.score}/100）`, judged].filter(Boolean).join(" · ");
  return html`<${Card} title="如果判断错了" icon="scale" sub="买入后下跌，能不能长期拿着等它回来" fold="if-wrong" summary=${summary}>
    <div class="stack">
      <div class="row">
        <${Grade} grade=${holdability.grade} large />
        <div><div style="font-weight:650; font-size:16px">${holdability.label}</div>
          <div class="small muted">${[t`规则评分 ${holdability.score} / 100`, judged].filter(Boolean).join(" · ")}</div></div>
      </div>
      ${holdability.basis && html`<div class="advice"><div class="label small"><${Icon} name="info" size=${13} />回本靠什么</div>${holdability.basis}</div>`}
      ${holdability.ceiling && html`<div class="advice"><div class="label small"><${Icon} name="alert" size=${13} />评级上限 ${holdability.ceiling.grade}</div>${holdability.ceiling.reason}</div>`}
      <div>${holdability.factors.map((factor) => html`<div class="factor">
        <span class="small">${factor.name}</span>
        <span class=${`meter-track sev-${severity(100 - (factor.score / factor.max) * 100)}`} style="display:block">
          <span class="meter-fill" style=${`display:block; width:${(factor.score / factor.max) * 100}%`}></span></span>
        <span class="small num" style="text-align:right">${factor.score}/${factor.max}</span>
        <span class="factor-note">${factor.note}</span></div>`)}</div>
      ${holdability.warnings.length > 0 && html`<${Bullets} items=${holdability.warnings} icon="alert" tone="serious" />`}
      ${holdability.product?.as_of && html`<div class="small muted">${t`按 SEC 申报的持仓和净资产评分，数据截至 ${holdability.product.as_of}，之后的变化不在评分里。`}</div>`}
      ${view && html`<div style="line-height:1.65"><${Cited} text=${view.reasoning} /></div>
        <div class="advice"><div class="label small"><${Icon} name="alert" size=${13} />最坏情况</div><${Cited} text=${view.worst_case} /></div>
        <div class="advice"><div class="label small"><${Icon} name="logout" size=${13} />什么条件下需要退出</div><${Cited} text=${view.exit_condition} /></div>`}
      ${worst && html`<div class="small muted">${worst.underwater_days
        ? t`历史参照：${worst.peak_day} 起最深回撤 ${worst.depth_pct}%，用了 ${worst.underwater_days} 天才回到原位。`
        : t`历史参照：${worst.peak_day} 起最深回撤 ${worst.depth_pct}%，至今尚未收复。`}</div>`}
    </div>
  <//>`;
}

function LongTerm({ advisory }) {
  const view = advisory?.analysis.long_term;
  const summary = view ? t`成长潜力 ${view.potential}/100 · 增长驱动 ${view.drivers.length} 项 · 主要风险 ${view.risks.length} 项` : t("首份研判生成后显示");
  return html`<${Card} title="长期价值" icon="chart" sub="这家公司本身值不值得拿" fold="long-term" summary=${summary}>
    ${!view ? html`<div class="muted">首份研判生成后显示。</div>` : html`<div class="stack">
      <${Meter} label="成长潜力" value=${view.potential} />
      <div style="line-height:1.65"><${Cited} text=${view.thesis} /></div>
      <div class="stack tight"><div class="label">增长驱动</div><${Bullets} items=${view.drivers} icon="check" tone="good" /></div>
      <div class="stack tight"><div class="label">主要风险</div><${Bullets} items=${view.risks} icon="alert" tone="serious" /></div>
      <div class="advice"><div class="label small"><${Icon} name="scale" size=${13} />估值</div><${Cited} text=${view.valuation_view} /></div>
    </div>`}
  <//>`;
}

/** The background that successive analyses build up for this stock; the reader can correct it. */
function Background({ symbol, background, onChanged }) {
  const [editing, setEditing] = useState(false);
  const [brief, setBrief] = useState(background.brief);
  const [text, setText] = useState("");
  const [tidying, setTidying] = useState(false);
  const failed = (error) => toast({ title: error.message, icon: "alert", tone: "serious" });
  const saveBrief = () => api.put(`/stocks/${symbol}/background`, { brief }).then(() => { setEditing(false); onChanged(); }, failed);
  const addNote = (event) => {
    event.preventDefault();
    if (text.trim()) api.post(`/stocks/${symbol}/background/notes`, { text }).then(() => { setText(""); onChanged(); }, failed);
  };
  const remove = (id) => api.del(`/stocks/${symbol}/background/notes/${id}`).then(onChanged, failed);
  const restore = (id) => api.post(`/stocks/${symbol}/background/notes/${id}/restore`).then(onChanged, failed);
  const tidy = async () => {
    setTidying(true);
    try {
      const outcome = await api.post(`/stocks/${symbol}/background/consolidate`);
      toast(outcome.ok ? { title: t`已整理：${outcome.before} 条要点 → ${outcome.after} 条`, icon: "check", tone: "good" }
        : { title: t`整理失败：${outcome.detail}`, icon: "alert", tone: "serious" });
      onChanged();
    } catch (error) {
      failed(error);
    } finally {
      setTidying(false);
    }
  };
  const notes = [...background.notes].reverse();
  const busy = tidying || background.busy;
  const tidied = useWork(`compaction:${symbol}`, busy);
  const summary = background.brief || notes.length
    ? [background.brief && t("有公司简介"), t`${notes.length} 条要点，下一次分析会接着用；写错的可以改，缺的可以补`].filter(Boolean).join(" · ")
    : t("还没有背景：首份研判完成后，模型会写下公司简介和它了解到的要点");
  return html`<${Card} title="背景档案" icon="layers" sub="可编辑，下次研判会参考。" fold="background" summary=${summary}
    actions=${!editing && html`<button data-try class="btn small ghost" onClick=${() => { setBrief(background.brief); setEditing(true); }}>
      <${Icon} name="edit" size=${13} />修改简介</button>`}>
    <div class="stack">
      ${editing ? html`<textarea class="input" rows="6" value=${brief} onInput=${(event) => setBrief(event.target.value)}></textarea>
          <div class="row" style="justify-content:flex-end"><button data-try class="btn small" onClick=${() => setEditing(false)}>取消</button>
            <button data-try class="btn small primary" onClick=${saveBrief}>保存</button></div>`
        : background.brief ? html`<div style="line-height:1.7; white-space:pre-wrap">${background.brief}</div>`
        : html`<div class="muted">还没有背景。首份研判完成后，模型会写下公司简介和它了解到的要点。</div>`}
      ${notes.length > 0 && html`<div class="notes">${notes.map((note) => html`<div class="note-row" key=${note.id}>
        <span class="small muted num nowrap">${note.date || note.created_at.slice(0, 10)}</span>
        <${Chip}>${NOTE_KIND[note.kind] || note.kind}<//>
        <span class="grow">${note.text}</span>
        <button data-try class="btn icon small ghost" title="删除这条" aria-label="删除这条" onClick=${() => remove(note.id)}><${Icon} name="x" size=${13} /></button>
      </div>`)}</div>`}
      <div class="row wrap small muted">
        <span class="grow">每次分析带上：约 ${integer(background.carried_chars)} 字 · ${notes.length} 条要点。超过 ${background.limit} 条会自动合并精简，
          被替换的要点归档保存，不会删除。</span>
        ${notes.length > 3 && html`<button data-try class="btn small" disabled=${busy} onClick=${tidy}>
          ${busy && html`<span class="spinner"></span>`}${busy ? t("正在整理…") : t("现在整理")}</button>`}
      </div>
      ${busy && html`<${WorkLive} told=${tidied} label=${t("正在整理背景档案…")} />`}
      ${background.archived.length > 0 && html`<details class="ticket-basis"><summary>已归档 ${background.archived.length} 条（整理时被合并或淘汰的原始要点）</summary>
        <div class="notes" style="margin-top: 8px">${background.archived.map((note) => html`<div class="note-row" key=${note.id}>
          <span class="small muted num nowrap">${note.date || note.created_at.slice(0, 10)}</span>
          <${Chip}>${NOTE_KIND[note.kind] || note.kind}<//>
          <span class="grow">${note.text}</span>
          <button data-try class="btn small ghost" title="放回档案，下一次分析会重新带上它" onClick=${() => restore(note.id)}>恢复</button>
        </div>`)}</div></details>`}
      <form data-try class="row" onSubmit=${addNote}>
        <input class="input grow" placeholder="补充一条背景，例如：这家公司的大客户是谁、我为什么关注它" value=${text}
          onInput=${(event) => setText(event.target.value)} />
        <button data-try class="btn" disabled=${!text.trim()}>添加</button>
      </form>
    </div>
  <//>`;
}

function Fundamentals({ fundamentals, valuation }) {
  const dilution = fundamentals.share_change_yoy_pct;
  const summary = !fundamentals.available ? fundamentals.reason
    : t`营收同比 ${pct(fundamentals.revenue_yoy_pct, 1)} · 营业利润率 ${plain(fundamentals.operating_margin_pct, 1, "%")} · 市盈率 ${plain(valuation.pe, 1)}`;
  return html`<${Card} title="基本面" icon="doc" sub=${fundamentals.available ? t`来自 SEC 财报，截至 ${fundamentals.period_end}` : t("来自 SEC 财报")}
    fold="fundamentals" summary=${summary}>
    ${!fundamentals.available ? html`<div class="muted">${fundamentals.reason}</div>` : html`<div class="stack loose">
      <div class="stack tight"><div class="label">近 8 个季度营收</div><${QuarterBars} quarters=${fundamentals.revenue_quarters} /></div>
      <div class="grid pairs" style="align-items:start; gap: 0 24px">
        <${Kv} rows=${[
          [t("市值", "market cap"), usd(valuation.market_cap)],
          [t("近 12 个月营收"), usd(fundamentals.revenue_ttm)],
          [t("营收同比"), html`<${Delta} value=${fundamentals.revenue_yoy_pct} digits=${1} />`],
          [t("营业利润率"), plain(fundamentals.operating_margin_pct, 1, "%")],
          [t("近 12 个月净利润"), usd(fundamentals.net_income_ttm)],
        ]} />
        <${Kv} rows=${[
          !fundamentals.financial_sector && [t("自由现金流"), usd(fundamentals.free_cash_flow_ttm)],
          !fundamentals.financial_sector && [t("净现金"), usd(fundamentals.net_cash), t("现金减去有息负债；负数表示净负债")],
          [t("股本同比"), dilution == null ? null
            : dilution > 2 ? t`${pct(dilution, 1)}（稀释）` : dilution < -0.5 ? t`${pct(dilution, 1)}（回购）` : pct(dilution, 1),
            t("正数表示新发股票稀释了老股东")],
          [t("市盈率 / 市销率"), `${plain(valuation.pe, 1)} / ${plain(valuation.ps, 1)}`],
          [t("自由现金流收益率"), plain(valuation.fcf_yield_pct, 1, "%")],
        ]} />
      </div>
      ${fundamentals.financial_sector && html`<div class="small muted">金融企业的现金流与负债口径特殊，这里不展示相关指标。</div>`}
      <${Trends} trends=${fundamentals.trends} />
    </div>`}
  <//>`;
}

function OptionsPanel({ options }) {
  if (!options) return html`<${Card} title="期权市场" icon="layers"><${Empty} icon="layers" title="没有期权数据">需要配置行情源；部分股票也没有挂牌期权。<//><//>`;
  const summary = t`情绪${options.mood} · 30 天隐含波动率 ${plain(options.atm_iv_pct, 1, "%")} · 看跌 / 看涨成交量 ${plain(options.put_call_volume, 2)}`;
  return html`<${Card} title="期权市场" icon="layers" sub=${t`真金白银押注出来的预期 · 数据源 ${options.feed || ""}`} fold="options" summary=${summary}
    actions=${html`<${Chip}>情绪${options.mood}<//>`}>
    <div class="grid" style="grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); gap: 16px 32px; align-items:start">
      <${Kv} rows=${[
        [t("30 天隐含波动率"), plain(options.atm_iv_pct, 1, "%"), t("期权价格反推出的年化波动预期")],
        [t("隐含 / 实际波动"), options.iv_vs_realised ? t`${options.iv_vs_realised} 倍` : null, t("大于 1 说明市场预期未来比最近更动荡")],
        [t("隐含波动分位"), options.iv_rank != null ? `${options.iv_rank}%` : t`积累中（${options.iv_history_days} 天）`, t("当前隐含波动在自身历史区间中的位置，需要约 20 个交易日的数据")],
        [t("看跌 / 看涨成交量"), plain(options.put_call_volume, 2), t("大于 1 表示看跌期权更活跃")],
        [t("看跌 / 看涨未平仓"), plain(options.put_call_oi, 2)],
        [t("下行保护溢价"), options.skew_25d != null ? t`${options.skew_25d} 点` : null, t("虚值看跌比虚值看涨贵多少，越高说明越担心下跌")],
        [t("期限结构"), options.term_structure],
        [t("最大痛点"), options.max_pain ? t`${price(options.max_pain)}（${options.max_pain_expiry?.slice(5)} 到期）` : null, t("到期时让期权买方整体亏损最多的价位")],
      ]} />
      <${OptionLadder} options=${options} />
    </div>
    ${options.unusual.length > 0 && html`<hr class="divider" />
      <div class="label" style="margin-bottom:8px">异常活跃的合约（成交量远超未平仓）</div>
      <div class="table-wrap"><table class="data" style="margin: 0 -20px; width: calc(100% + 40px)">
        <thead><tr><th>${t("方向", "call or put")}</th><th class="right">行权价</th><th>到期</th><th class="right">成交量</th><th class="right">未平仓</th><th class="right">名义金额</th></tr></thead>
        <tbody>${options.unusual.map((row) => html`<tr>
          <td>${row.kind === "call" ? t("看涨") : t("看跌")}</td><td class="right num">${price(row.strike)}</td><td class="num">${row.expiry}</td>
          <td class="right num">${integer(row.volume)}</td><td class="right num">${integer(row.open_interest)}</td><td class="right num">${usd(row.notional)}</td></tr>`)}</tbody>
      </table></div>`}
  <//>`;
}

/** The next results as a connected calendar lists them: the day, when in it, and whose listing it is. */
function scheduledEarnings(earnings) {
  const { date, session, source, confirmed, also = [], elsewhere = [] } = earnings.next_scheduled;
  const when = { before_open: t("盘前公布"), after_close: t("盘后公布"), during_hours: t("盘中公布") }[session];
  const by = [source, ...also].join(t("、"));  // every calendar that lists this day
  const apart = elsewhere.map((other) => t`${other.source} 列的是 ${day(other.date)}`).join(t("、"));
  const note = confirmed
    ? t`${by} 财报日历所列，约 ${earnings.days_until} 天后；公司已确认`
    : t`${by} 财报日历所列，约 ${earnings.days_until} 天后；公司确认前可能变动`;
  return [t("下次财报（日历）"), when ? `${day(date)} ${when}` : day(date), apart ? t`${note}；${apart}` : note];
}

function RiskPanel({ market, earnings, filings, moves }) {
  const dates = [
    earnings && (earnings.next_scheduled ? scheduledEarnings(earnings) : [t("下次财报（估算）"), `${day(earnings.next_estimate)}`, t`按过往财报间隔推算，约 ${earnings.days_until} 天后；非公司公告`]),
    filings && [t("近 90 天融资 / 减持申报"), `${filings.offering_filings_90d} / ${filings.insider_sale_notices_90d}`],
  ];
  if (!market) return html`<${Card} title="走势与风险指标" icon="trend">
    ${dates.some(Boolean) && html`<${Kv} rows=${dates} />`}
    <${Empty} icon="trend" title="暂无走势指标">计算走势需要主报价和足够的日线。可在${html`<a href="#/settings">设置</a>`}中分别检查这两项。<//>
  <//>`;
  const gauge = market.volatility.gauge;
  const annualVol = market.volatility.hv60_pct ?? market.volatility.hv20_pct ?? market.volatility.hv_recent_pct;
  const young = market.history_sessions < 30;  // only just listed: the long windows have nothing to stand on yet
  const levels = (values) => values.map(price).join(t("、")) || null;
  const summary = t`${market.trend.label} · 波动${volatilityLabel(gauge)} · 近 1 个月 ${pct(market.returns_pct["1m"], 1)} · 近 1 年 ${pct(market.returns_pct["1y"], 1)}`;
  return html`<${Card} title="走势与风险指标" icon="trend" fold="risk" summary=${summary} actions=${html`<${Chip}>${market.trend.label}<//>`}>
    <div class="stack loose">
      ${young && html`<div class="note"><${Icon} name="info" /><div>上市仅 ${market.history_sessions} 个交易日：均线、Beta、历史回撤这些要靠更长历史的指标暂时没有，波动是按已有的这几天估的，仅供参考。</div></div>`}
      <div class="minis">${[[t("近 1 个月"), "1m"], [t("近 3 个月"), "3m"], [t("近 1 年"), "1y"]].map(([label, key]) => html`
        <div class="mini"><span>${label}</span><${Delta} value=${market.returns_pct[key]} digits=${1} /></div>`)}</div>
      <div class="grid pairs" style="gap: 14px 24px">
        <${Meter} label="波动水平" value=${gauge} tone=${severity(gauge)} display=${t`${volatilityLabel(gauge)} · 年化 ${plain(annualVol, 0)}%`} />
        <${Meter} label=${young ? t("上市以来区间位置") : t("52 周区间位置")} value=${market.range_52w.position_pct} display=${t`${plain(market.range_52w.position_pct, 0)}% · 距高点 ${pct(market.range_52w.from_high_pct, 0)}`} />
      </div>
      <div class="grid pairs" style="align-items:start; gap: 0 24px">
        <${Kv} rows=${[
          [t("日常单日波动"), market.volatility.daily_sigma_pct != null ? `±${market.volatility.daily_sigma_pct}%` : null],
          [t("平均隔夜跳空"), plain(market.volatility.average_gap_pct, 2, "%")],
          ["Beta", plain(market.relative.beta_1y, 2), t("大盘（标普 500）涨跌 1% 时，这只股票平均涨跌多少")],
          [t("相对大盘（3 个月）"), html`<${Delta} value=${market.relative.excess_return_3m_pct} digits=${1} />`],
          ["RSI(14)", plain(market.rsi14, 0), t("高于 70 偏热，低于 30 偏冷")],
          [t("支撑位"), levels(market.levels.support)],
          [t("压力位"), levels(market.levels.resistance)],
        ]} />
        <${Kv} rows=${[
          [t("近一年最大回撤"), plain(market.drawdown.max_1y_pct, 1, "%")],
          [t("历史深跌次数"), t`${market.drawdown.episodes} 次 / ${market.drawdown.history_years} 年`, t("从前高回落 15% 以上的次数")],
          [t("回本用时中位数"), market.drawdown.median_underwater_days ? t`${market.drawdown.median_underwater_days} 天` : null],
          [t("今日成交量"), market.liquidity.volume_ratio ? t`${market.liquidity.volume_ratio} 倍` : null, t("相对近 20 日平均")],
          [t("日均成交额"), usd(market.liquidity.dollar_volume_20d)],
          ...dates,
        ]} />
      </div>
      <${Moves} moves=${moves} />
      <${Reactions} earnings=${earnings} />
    </div>
  <//>`;
}

function PositionModal({ symbol, watch, synced, onClose, onSaved }) {
  const [form, setForm] = useState({ shares: watch.shares ?? "", cost_basis: watch.cost_basis ?? "", note: watch.note || "" });
  const set = (key) => (event) => setForm({ ...form, [key]: event.target.value });
  const save = async (event) => {
    event.preventDefault();
    const amounts = { shares: form.shares === "" ? null : Number(form.shares), cost_basis: form.cost_basis === "" ? null : Number(form.cost_basis) };
    await api.patch(`/watchlist/${symbol}`, { note: form.note, ...(synced ? {} : amounts) });
    toast({ title: t("已保存"), icon: "check", tone: "good" });
    onSaved();
  };
  return html`<${Modal} title=${synced ? t`${symbol} 的备注` : t`${symbol} 的持仓与备注`} onClose=${onClose}>
    <form class="stack" onSubmit=${save}>
      <div class="muted small">${synced ? t("持仓由你的券商账户自动同步，只读取、不下单，所以这里不用再填。")
        : t("只用于让建议贴合你的处境（区分“已持有”与“未持有”）。在设置里接入券商账户后会改为从账户自动读取。")}</div>
      <div class="form-grid">
        ${!synced && html`<div class="field"><label>持有股数</label><input class="input" type="number" min="0" step="any" value=${form.shares} onInput=${set("shares")} placeholder="未持有可留空" /></div>
        <div class="field"><label>成本价（美元）</label><input class="input" type="number" min="0" step="any" value=${form.cost_basis} onInput=${set("cost_basis")} /></div>`}
        <div class="field wide"><label>给分析师的备注</label>
          <textarea class="input" rows="3" value=${form.note} onInput=${set("note")} placeholder="你对这只股票的做法，例如：长期持有，跌到 120 附近想加仓，涨过 180 卖掉一部分"></textarea></div>
      </div>
      <div class="row" style="justify-content:flex-end"><button type="button" class="btn" onClick=${onClose}>取消</button>
        <button class="btn primary">保存</button></div>
    </form>
  <//>`;
}

export function PastAdvisory({ id, current = false, onClose, expected }) {
  const { data, error, reload } = useAsync(async () => {
    const report = await api.get(`/advisories/${id}`);
    // Numbers belong to one public edition. A withheld row can renumber the next.
    if (expected && (report.symbol !== expected.symbol || report.stance !== expected.stance ||
        report.id !== expected.id || Date.parse(report.created_at) !== expected.written * 1000 ||
        !sameForecast(report, expected))) throw new ApiError(404);
    return report;
  }, [id, expected]);
  useLive(["advisory"], detail => {
    if (api.readOnly && detail?.edition) reload();
  }, 0);
  useEffect(() => {
    if (api.readOnly && error && (expected || error.status === 404)) onClose();
  }, [error]);
  const follow = (_, source) => source.url && window.open(source.url, "_blank", "noopener");
  return html`<${Drawer} title=${current ? t("这次研判的依据") : t("历史研判", "one analysis")} onClose=${onClose}>
    ${!data ? html`<div class="row muted"><span class="spinner"></span>加载中</div>` : html`<${Sources.Provider}
      value=${{ sources: data.context.sources || {}, open: follow }}>
      <div class="row wrap"><${StanceBadge} stance=${data.stance} large />
        <span class="small muted">${data.context.trigger_label} · ${dateTime(data.created_at)} · 当时股价 ${price(data.price)}</span></div>
      <h2 class="verdict-headline">${data.headline}</h2>
      <${Cause} event=${data.analysis.event} />
      <p style="color: var(--ink-2); line-height:1.75"><${Cited} text=${data.analysis.summary} /></p>
      ${data.analysis.guardrails.map((note) => html`<div class="note"><${Icon} name="shield" /><div>${note}</div></div>`)}
      <${Conviction} advisory=${data} />
      <div class="advice"><div class="label small">已持有</div><${Cited} text=${data.analysis.action.holders} /></div>
      <div class="advice"><div class="label small">未持有</div><${Cited} text=${data.analysis.action.non_holders} /></div>
      <${AttemptTimes} timing=${data.context.timing} />
      ${data.context.news.length > 0 && html`<div class="stack tight"><div class="label">触发它的新闻</div>
        <${Bullets} items=${data.context.news.map((item) => html`<a href=${item.url} target="_blank" rel="noopener noreferrer">${item.title}</a>
          <span class="muted small"> · ${item.publisher}</span>`)} icon="doc" /></div>`}
      <${Unfolded.Provider} value=${true}><${OutlookCard} row=${data} history=${true} />
        <${Credibility} advisory=${data} /><${Research} advisory=${data} /><//><//>`}
  <//>`;
}

// Keep the clicked step as well as the lines one order can cover (a target and its stop).
const TAB_KEY = "qp.stock.tab";
const TABS = [["plan", t("计划")], ["why", t("依据")], ["news", t("新闻与历史")], ["company", t("公司资料")]];
const keptTab = () => { if (api.history) return "plan"; try { return localStorage.getItem(TAB_KEY) || "plan"; } catch { return "plan"; } };
const distance = (at, last) => (at && last ? (at / last - 1) * 100 : null);

/**
 * What to do now, beside everything else on the page: one main action - the order a step that has come
 * due asks for, or plainly nothing - and the few facts that decide it. The reasons are a link away.
 */
function ActionCard({ symbol, data, working, last, gain, job, onAnalyse, onWhy }) {
  const meta = useMeta();
  const { advisory, plan, position, trading } = data;
  const [brief, setBrief] = useState(null);
  const [briefing, setBriefing] = useState(false);
  const reading = useWork(`brief:${symbol}`, briefing);
  const steps = planSteps(plan);
  const due = steps.filter((step) => step.status === "due");
  const waiting = steps.filter((step) => step.price != null && step.status === "waiting" && !step.stopped);
  const next = last ? [...waiting].sort((a, b) => Math.abs(a.price - last) - Math.abs(b.price - last))[0] : waiting[0];
  const stop = plan?.stop && plan.stop.price != null && !["done", "skipped"].includes(plan.stop.status) ? plan.stop : null;
  const advance = steps.reduce((count, step) => count + (step.standing?.length || 0), 0);
  const [, retold] = useState(0);
  useLive(["kept"], () => retold((count) => count + 1), 0);
  const aside = plan ? kept(symbol, plan.advisory_id) : new Set();
  const items = agenda(plan, working, trading).filter((item) => item.group === "now" || !aside.has(item.key));
  const act = () => openLongCard({ symbol, planId: plan?.advisory_id, focus: items[0]?.key });
  const holding = Boolean(position);
  const mine = advisory?.analysis.action[holding ? "holders" : "non_holders"];
  const quick = async () => {
    if (api.readOnly) return api.promptDownload();
    if (briefing) return;
    setBriefing(true);
    try {
      setBrief(await api.post(`/stocks/${encodeURIComponent(symbol)}/brief`));
    } catch (failure) {
      toast({ title: failure.message, icon: "alert", tone: "serious" });
    } finally {
      setBriefing(false);
    }
  };
  if (!advisory) {
    return html`<${Card} class="action-card" title="现在该做什么" icon="target">
      <div class="stack">
        <div class="muted">${job ? JOB_LABEL[job] : t("暂无研判，可先生成操作计划。")}</div>
        ${!job && html`<button class="btn primary" onClick=${onAnalyse}><${Icon} name="spark" />生成首份研判</button>`}
      </div>
    <//>`;
  }
  const away = (at) => (distance(at, last) == null ? "" : t`距现价 ${pct(distance(at, last), 1)}`);
  return html`<${Card} class=${`action-card${due.length ? " action-needed" : ""}`} title="现在该做什么" icon="target">
    <div class="stack">
      <div class="row wrap" style="gap: 8px"><${StanceBadge} stance=${advisory.stance} />
        <span class="small muted">${t`${ago(advisory.created_at)}更新`}</span></div>
      ${mine && html`<div class="action-advice"><${LiveInstructions} plan=${plan} text=${mine} /></div>`}
      ${items.length ? html`<button class="btn primary action-main" onClick=${act}>
        <${Icon} name="target" /><span>${items[0].kind !== "answer" && `${items[0].group === "now" ? t("现在处理") : t("提前安排")} · `}${items[0].label}</span></button>
        <div class="small muted">${t`共 ${items.length} 件待处理，可在卡片中逐项确认、调整或否决。`}</div>`
      : html`<div class="action-idle"><b>${next ? t("等待到价") : t("暂无待办")}</b>
        <div class="small muted">${next ? html`<div>${next.label || price(next.price)}</div><span class="num">${away(next.price)}</span>`
          : plan ? t("暂无跟踪价位，有变化会提醒你。") : t("本次研判没有下单步骤。")}</div></div>
        ${plan && html`<button class="btn action-main" onClick=${act}>查看操作卡片</button>`}`}
      <div class="action-facts">
        ${holding && html`<div><span>持仓</span><b>${t`${integer(Math.abs(position.shares))} 股`} · <${Delta} value=${gain} digits=${1} /></b></div>`}
        ${stop && html`<div><span>止损</span><b>${price(stop.price)}<span class="muted small">${away(stop.price)}</span></b></div>`}
        ${next && due.length > 0 && html`<div><span>下一个价位</span><b>${price(next.price)}<span class="muted small">${away(next.price)}</span></b></div>`}
        ${advance > 0 && html`<div><span><${Term} name="standing">预授权<//></span><b>${t`${advance} 条生效中`}</b></div>`}
        ${job && html`<div><span>研判</span><b class="small">${JOB_LABEL[job]}</b></div>`}
      </div>
      ${stop && html`<div class="small muted">${data.watch.muted ? t("这只股票已静音，普通止损提醒只记在看板。")
        : data.plan_quiet ? t("免打扰时段内，普通止损提醒只记在看板。") : t("普通止损提醒可在免打扰时段推送。")}
        预授权执行结果记为紧急提醒，交易日可打破静音和免打扰，休市日只在看板显示。</div>`}
      ${briefing && html`<div class="action-brief"><${WorkLive} told=${reading} label=${t("正在提炼最新情况…")} /></div>`}
      ${brief && !briefing && html`<div class="action-brief stack tight">
        ${brief.points.map((point, index) => html`<div key=${index}>· ${point.text}</div>`)}
        <div><b>现在：</b>${brief.now}</div>
        <div class="small muted">${isSample(brief.model) ? t("内置示例，没有模型参与。") : t`由 ${brief.model} 根据计划和近期消息提炼，只是摘要。`}</div></div>`}
      <div class="row wrap action-links">
        <button type="button" class="ticket-link" onClick=${quick} disabled=${briefing}>
          ${briefing ? html`<span class="spinner"></span>` : html`<${Icon} name="spark" size=${13} />`}生成摘要</button>
        <button type="button" class="ticket-link" onClick=${onWhy}><${Icon} name="scale" size=${13} />查看依据</button>
      </div>
    </div>
  <//>`;
}

const fromStep = (step) => ({ order: orderFromDraft(step.order), basis: step.order, step: step.id, steps: step.order.steps || [step.id] });

export function StockPage({ symbol }) {
  const meta = useMeta();
  const snapshot = useAsync(() => api.get(`/stocks/${symbol}`), [symbol]);
  const { data, error, loading, reload, at } = snapshot;
  const feed = useQuoteFeed(data);
  const tick = useTicks()(symbol, at);  // the price pushed since this page's data arrived, if any
  useClock();
  const [draft, setDraft] = useState({ order: null });
  const [restored, setRestored] = useState(0);
  const [sizing, setSizing] = useState(null);
  const sizingRequest = useRef(null);
  const draftPlan = useRef(null);
  const advisoryId = data?.advisory?.id;
  const planId = data?.plan?.advisory_id;
  const multiplier = data?.plan?.budget.multiplier ?? 1;
  const targetShares = data?.plan?.budget.target_shares ?? 0;
  const lots = data?.plan?.budget.lots ?? 0;  // the plan brought to whole lots: the other size a reader may ask for
  const activeSizing = sizing?.advisoryId === planId ? sizing : null;
  const sizingBusy = Boolean(activeSizing && activeSizing.phase !== "failed");
  const { order, step: orderStep, steps: orderSteps, basis } = draft;
  const [changing, setChanging] = useState(null);  // another price for a working order, checked and awaiting the reader's confirmation
  const [talk, setTalk] = useState({ open: false, seed: null });  // the discussion panel, and a passage sent to it
  const [source, setSource] = useState(null);  // the mark the reader clicked, when it is not a news item
  const [pickedDay, setPickedDay] = useState(null);
  const [openNews, setOpenNews] = useState(null);
  const [past, setPast] = useState(null);
  const [editing, setEditing] = useState(false);
  const [requestedJob, setRequestedJob] = useState(null);
  const [tab, setTab] = useState(() => (/[?&]see=plan\b/.test(location.hash) ? "plan" : keptTab()));
  const chooseTab = (key) => { setTab(key); if (api.history) return; try { localStorage.setItem(TAB_KEY, key); } catch { /* private mode */ } };
  const [flash, setFlash] = useState(0);  // the ticket lights up when a step's order lands in it
  // Keep the immediate button feedback until the next stock snapshot has the job state.
  useEffect(() => setRequestedJob((state) => state === "requesting" ? state : null), [at]);
  const [reloads, setReloads] = useState(0);
  const news = useAsync(() => api.get(`/news${query({ symbol, limit: 40, days: pickedDay ? "" : 30 })}`), [symbol]);
  const orders = useAsync(() => api.get(`/stocks/${symbol}/orders`).catch(() => ({ failed: true })), [symbol]);
  const relevant = (detail) => !detail?.symbol || detail.symbol === symbol;
  const withGlobalPoll = (detail, type) => type === "qp:quotes" ? !detail?.symbol : relevant(detail);
  // Coalesce each resource independently. A quote must not swallow a later order or news event.
  useLive(["advisory", "job", "quotes", "orders", "news", "background", "plan", "acted", "comparison"], reload, 1500, relevant);
  // The global quote poll also refreshes holdings and may be the only source of new bars.
  useLive(["orders", "acted", "plan", "advisory", "quotes"], orders.reload, 1500, withGlobalPoll);
  useLive(["news", "advisory"], news.reload, 1500, relevant);
  const refreshChart = () => setReloads((value) => value + 1);
  useLive(["news", "advisory", "quotes"], refreshChart, 1500, withGlobalPoll);
  const readAll = () => { reload(); orders.reload(); news.reload(); };
  useLive(["reconnected"], readAll, 0);  // the chart and event watch also resync themselves
  useLive(["settings"], ({ sections }) => {
    if (sections?.length && !sections.some((section) => ["sources", "broker", "trading", "plan", "alerts"].includes(section))) return;
    readAll();
    refreshChart();
  }, 0);
  // Looking at a stock's page is reading what the alerts about it said: the advisory, the plan, the price.
  const markRead = () => {
    if (!data || document.hidden || api.readOnly || api.history || /[?&]act=1\b/.test(location.hash)) return;
    api.post("/alerts/read", { symbol }).then(() => window.dispatchEvent(new Event("qp:alerts-read")), () => {});
  };
  useEffect(() => {
    markRead();
    document.addEventListener("visibilitychange", markRead);
    return () => document.removeEventListener("visibilitychange", markRead);
  }, [symbol, Boolean(data), data?.advisory?.id]);
  useLive(["alert"], markRead, 2000, (detail) => detail?.symbol === symbol);
  // New sizing refreshes the default ticket and any draft for the same live step. A market refresh
  // leaves the reader's edits in place, and a draft made independently has no plan sizing to refresh.
  useLayoutEffect(() => {
    if (!data) return;
    const previous = draftPlan.current;
    draftPlan.current = { advisoryId, multiplier, lots, targetShares, restored };
    setDraft((current) => {
      if (previous?.advisoryId === advisoryId) {
        if (current.independent) return current;
        if (current.step) {
          if (previous.multiplier === multiplier && previous.lots === lots && previous.targetShares === targetShares && previous.restored === restored) return current;
          const same = planSteps(data.plan).find((step) => step.id === current.step && step.status !== "done" && step.status !== "skipped");
          return same?.order ? fromStep(same) : { order: null };
        }
      }
      return { order: data.ticket ? orderFromDraft(data.ticket) : null, basis: data.ticket };
    });
  }, [Boolean(data), advisoryId, Boolean(data?.ticket), multiplier, lots, targetShares, restored]);

  // Keep plan actions unavailable until the server snapshot can replace the old quantities.
  useEffect(() => {
    if (loading || (sizing?.phase !== "refreshing" && !(sizing?.phase === "retry" && !error))) return;
    if (error) {
      setSizing({ ...sizing, phase: "retry" });
    } else {
      sizingRequest.current = null;
      setSizing(planId === sizing.advisoryId && (multiplier !== sizing.multiplier || lots !== sizing.lots || targetShares !== sizing.targetShares)
        ? { ...sizing, phase: "failed", message: targetShares ? t`重新读取后，当前目标持股为 ${targetShares} 股。` : lots ? t`重新读取后，当前计划是凑成 ${lots} 手。` : t`重新读取后，当前计划是 ${multiplier} 倍。` }
        : null);
    }
  }, [sizing, loading, error, planId, multiplier, lots, targetShares]);
  // The reader's own size for the plan: a multiple of the rule's, or (`whole`) the position brought to whole lots.
  const changeMultiplier = async (value, restoreDraft, whole = 0, shares = 0) => {
    if (api.readOnly) return api.promptDownload();
    if (sizingRequest.current?.advisoryId === planId) return false;
    const same = value === multiplier && whole === lots && shares === targetShares;
    if (same && activeSizing?.phase !== "failed") {
      if (restoreDraft) setRestored((count) => count + 1);
      return true;
    }
    const request = { advisoryId: planId, multiplier: value, lots: whole, targetShares: shares };
    sizingRequest.current = request;
    setSizing({ ...request, phase: "saving" });
    try {
      await api.post(`/stocks/${symbol}/plan/multiplier`, { advisory_id: planId, multiplier: value, lots: whole, target_shares: shares });
      if (sizingRequest.current !== request) return false;
      setSizing({ ...request, phase: "refreshing" });
      if (same && restoreDraft) setRestored((count) => count + 1);
      reload();
      return true;
    } catch (failure) {
      if (sizingRequest.current !== request) return false;
      if (!failure.status || failure.status >= 500) {
        setSizing({ ...request, phase: "refreshing", message: t("正在核实保存的计划股数…") });
        reload();
        return false;
      }
      sizingRequest.current = null;
      setSizing({ ...request, phase: "failed", message: failure.message });
      if (failure.status === 409) reload();
      return false;
    }
  };
  const retrySizing = () => { setSizing({ ...activeSizing, phase: "refreshing" }); reload(); };

  const progress = useProgress(symbol, data?.job === "running");  // what the analysis under way has said so far
  // Arriving for something the plan asks of the reader ("#/stock/NVDA?see=plan"): the plan is brought into view.
  useEffect(() => {
    if (data?.plan && /[?&]see=plan\b/.test(location.hash)) { setTab("plan"); setTimeout(() => document.getElementById("plan")?.scrollIntoView({ block: "start" }), 0); }
  }, [symbol, Boolean(data?.plan)]);

  // Arriving for one thing the reader asked for elsewhere: the action card (`?act=1`, as an alert's
  // link has it), a step's order in the ticket (`?draft=b1`), or the drafting of an order that goes
  // out on an announcement (`?watch=c1`). It is done once, and the address says it no longer.
  const arrive = useRef(() => {});
  useEffect(() => {
    if (!data) return undefined;
    if (api.readOnly) {
      const goto = ({ detail }) => {
        if (detail?.symbol === symbol && Object.keys(detail).length === 1) arrive.current(detail);
        else api.promptDownload();
      };
      window.addEventListener("qp:stock-goto", goto);
      return () => window.removeEventListener("qp:stock-goto", goto);
    }
    const read = () => {
      const params = new URLSearchParams(location.hash.split("?")[1] || "");
      const asked = { act: params.get("act"), alertId: Number(params.get("alert")), draft: params.get("draft"), watch: params.get("watch") };
      if (!asked.act && !asked.draft && !asked.watch) return;
      if (asked.act && (params.has("plan") || params.has("step"))) {
        asked.planId = Number(params.get("plan"));
        asked.linkedStep = params.get("step") || "";
      }
      history.replaceState(null, "", `#/stock/${symbol}${params.get("see") === "plan" ? "?see=plan" : ""}`);
      arrive.current(asked);
    };
    const told = (event) => { if (event.detail?.symbol === symbol) arrive.current(event.detail); };
    read();
    window.addEventListener("hashchange", read);
    window.addEventListener("qp:stock-goto", told);
    return () => {
      window.removeEventListener("hashchange", read);
      window.removeEventListener("qp:stock-goto", told);
    };
  }, [symbol, Boolean(data)]);

  if (error?.status === 404) return html`<${Empty} icon="search" title=${t`${symbol} 不在自选中`}><a class="btn" href="#/">返回概览</a><//>`;
  if (error && !data) return html`<${Empty} icon="alert" title=${error.message}>
    <button class="btn" onClick=${readAll} disabled=${loading}>重试</button><//>`;
  if (!data) return html`<div class="empty"><span class="spinner"></span></div>`;
  const { market, advisory, watch } = data;
  const job = data.job || requestedJob;
  // What this stock's analysis waits for while it has not begun, in the queue's words.
  const waits = data.waiting && data.waiting.state !== "running" ? t`${standing(data.waiting)}。` : "";
  const synced = Boolean(data.account);
  const action = advisory?.analysis.action || {};
  const move = data.options?.expected_move;
  const working = orders.data?.working || [];
  const unsettled = orders.data?.unsettled || [];
  const submitted = orders.data?.history || [];
  // Not knowing what is working at the broker matters only where orders can be placed from here.
  const ordersUnreadable = Boolean(data.trading.enabled && (orders.data?.unreadable || orders.data?.failed));
  const toOrders = () => document.querySelector(".ticket-orders")?.scrollIntoView({ behavior: "smooth", block: "center" });
  const reading = tick ?? data.quote ?? market;
  const last = reading?.price;
  const gain = data.position && (tick ? gainAt(tick.price, data.position.cost_basis, data.position.shares < 0) : data.position.unrealised_pct);
  const positionChange = data.position?.cost_basis && last != null ? (last - data.position.cost_basis) * data.position.shares : null;
  const refreshOrders = () => { orders.reload(); reload(); };
  const setOrder = (change) => setDraft((current) => {
    const next = typeof change === "function" ? change(current.order) : change;
    return next ? { ...current, order: next } : { order: null, independent: true };
  });
  // An order at a price picked on the chart goes to the ticket, where the reader finishes and confirms it.
  const draftAt = (side, type, at, shares = null) => {
    if (api.readOnly) return api.promptDownload();
    setDraft({ order: { ...blankOrder(data.quote), side, type, limit: type === "stop" ? null : at, stop: type === "stop" ? at : null, shares }, independent: true });
    setFlash((count) => count + 1);
    document.querySelector(".ticket-card")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  // Above the market a resting buy is a breakout and a resting sell takes profit; below it, the other way round.
  const priceActions = (at) => {
    const above = last != null && at > last, held = Math.max(data.position?.shares || 0, 0);
    return [
      above ? { label: t("突破买入"), run: () => draftAt("buy", "stop", at) } : { label: t("限价买入"), run: () => draftAt("buy", "limit", at) },
      held > 0 && (above ? { label: t("限价卖出"), run: () => draftAt("sell", "limit", at, held) } : { label: t("止损卖出"), run: () => draftAt("sell", "stop", at, held) }),
    ].filter(Boolean);
  };
  // A working order changes only as the reader confirms: the server checks the new price first, then the dialog asks.
  const changePrice = async (working, prices) => setChanging(await prepareChange(symbol, working, prices));
  const cancelWorking = async (working) => { if (await cancelOrder(working)) refreshOrders(); };
  const held = data.position, short = held?.shares < 0;
  // What the chart marks, each price once: the order being drafted, the plan with the orders already
  // placed for it, and what the position cost. The words are few; each mark's card says the rest.
  const chartLines = [
    ...orderLines(sizingBusy ? null : order, setOrder).map((line) => ({ ...line,
      detail: order.shares != null ? [t`拟单数量 ${integer(order.shares)} 股`, ...line.detail] : line.detail })),
    ...planMarks(data.plan, working, { drafting: sizingBusy || !order ? null : orderSteps, onDraft: !sizingBusy && ((step) => draftStep(step)), onOrders: toOrders,
      onMove: data.trading.enabled && data.trading.replaces && changePrice, onCancel: data.trading.enabled && cancelWorking }),
    ...(data.split_at || data.plan || order ? [] : [  // an older advisory has a zone, not a plan
      { key: "zoneHigh", price: action.entry_high, tag: t("区间上沿"), title: t("买入区间上沿"), tone: "--up", layer: "plan" },
      { key: "zoneLow", price: action.entry_low, tag: t("区间下沿"), title: t("买入区间下沿"), tone: "--up", layer: "plan" },
      { key: "invalid", price: action.invalidation_price, tag: t("失效位"), title: t("失效位"), tone: "--down", layer: "plan" },
    ]),
    held && { key: "cost", price: held.cost_basis, tag: t("成本"), title: short ? t("做空成本") : t("持仓成本"), tone: "--ink-2", style: 1, layer: "position", quiet: true,
      detail: [short ? t`做空 ${integer(Math.abs(held.shares))} 股，平均卖出价 ${price(held.cost_basis)}` : t`持有 ${integer(Math.abs(held.shares))} 股，平均买入价 ${price(held.cost_basis)}`,
        gain != null && t`浮动盈亏 ${pct(gain, 1)}`].filter(Boolean),
      actions: !short && last ? [{ label: t("拟单卖出"), run: () => draftAt("sell", "limit", last, held.shares) }] : [] },
  ].filter((line) => line && line.price > 0);
  // The range the options market expects: drawn without words, and explained in the chart's key.
  const band = move?.low > 0 && move?.high > 0 ? { low: move.low, high: move.high, note: `±${plain(move.pct, 1)}%`,
    // One text, so that the three sentences are worded together in every language.
    text: t`期权市场预期：到 ${move.expiry} 到期（${move.days} 天后）之前，股价大致在 ${price(move.low)} 到 ${price(move.high)} 之间，也就是现价上下 ${plain(move.pct, 1)}%。算法：最近一个到期日的平值期权隐含波动率 × √(剩余天数 ÷ 365)，是一个标准差的幅度，粗略对应三分之二的可能。用处：止盈、止损放在这个范围以内，平常的波动就可能碰到；放在范围以外，要等到比市场预期更大的行情。` } : null;
  const shownNews = (news.data?.items || []).filter((item) => !pickedDay || item.published_at.slice(0, 10) === pickedDay);

  const analyze = () => {
    if (api.readOnly) return api.promptDownload();
    if (job) return;
    if (data.split_at && !confirm(t("请先向券商核实股数、报价和未结订单。已核实并要生成新计划吗？旧预授权不会恢复。"))) return;
    setRequestedJob("requesting");
    confirmAnalysis().then(ok => ok && api.post(`/stocks/${symbol}/analyze`)).then((result) => {
      if (!result) return setRequestedJob(null);
      setRequestedJob(result.state);
      reload();
    }, (failure) => {
      setRequestedJob(null);
      toast({ title: failure.message, icon: "alert", tone: "serious" });
    });
  };
  // A step of the plan becomes the order in the ticket. An order that is two lines at once (a target
  // with the stop under it) is drafted for both.
  const draftStep = (step) => {
    if (api.readOnly) return api.promptDownload();
    setDraft(fromStep(step));
    setFlash((count) => count + 1);
    document.querySelector(".ticket-card")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  const afterSubmit = async (placed) => {
    if (!placed || placed.status === "awaiting_approval") { refreshOrders(); return; }
    // A buy, or an order sent to be filled now, deals with its step. A sale left resting at the broker
    // does not: its line stays as it is, and its price coming is still told.
    const dealt = planSteps(data.plan).filter((step) => orderSteps?.includes(step.id) && !restsAsSale(step));
    for (const step of dealt) await api.post(`/stocks/${symbol}/plan/steps/${step.id}`, { status: "done", advisory_id: data.plan.advisory_id }).catch((e) => toast({ title: e.message, icon: "alert", tone: "serious" }));
    setDraft((current) => current === draft ? { ...current, step: null, steps: null } : current);
    orders.reload();
    reload();
  };
  const toggleMute = () => api.patch(`/watchlist/${symbol}`, { muted: !watch.muted }).then(reload);
  const remove = async () => {
    if (!confirm(t`把 ${symbol} 移出自选？它的新闻存档和研判记录也会停止更新。`)) return;
    await api.del(`/watchlist/${symbol}`);
    location.hash = "#/";
  };

  // A mark in the text was clicked: a news item opens as news does everywhere; the rest have their own drawer.
  const openSource = (ref, picked) => (picked.kind === "news" ? setOpenNews(picked.id) : setSource(picked));
  const cited = { sources: advisory?.context.sources || {}, open: openSource };
  const evidence = advisory?.context.evidence || {};
  const risk = () => html`<${RiskPanel} market=${market} earnings=${data.earnings} filings=${data.filings} moves=${data.moves} />`;
  const around = () => html`<${Around} symbol=${symbol} setting=${data.setting} watch=${data.watch} comparison=${data.comparison} onSaved=${reload} />`;
  const reported = () => html`<${Fundamentals} fundamentals=${data.fundamentals} valuation=${data.valuation} />`;
  const panel = {  // what the page draws for each section of the data a statement may lean on
    market: () => html`<${Card} title="走势" icon="chart"><${PriceChart} symbol=${symbol} /><//>${risk()}${around()}`,
    options: () => html`<${OptionsPanel} options=${data.options} />`,
    fundamentals: reported,
    valuation: reported,
    earnings: risk,
    filings: risk,
    holdability: () => html`<${IfWrong} advisory=${advisory} holdability=${data.holdability} market=${market} />`,
    signals: () => html`<${Credibility} advisory=${advisory} />`,
    background: () => html`<${Background} symbol=${symbol} background=${data.background} onChanged=${reload} />`,
    position: () => html`<${Kv} rows=${data.position ? [[t("持有", "held"), t`${integer(data.position.shares)} 股`], [t("成本"), price(data.position.cost_basis)],
      [t("市值"), usd(data.position.market_value)], [t("浮动盈亏"), html`<${Delta} value=${data.position.unrealised_pct} digits=${1} />`],
      [t("来源"), data.position.source === "broker" ? t`${data.account?.broker || t("券商", "brokerage")} 账户` : t("手动填写")]] : [[t("持有", "held"), t("没有持仓")]]} />`,
  };

  const toWhy = () => { chooseTab("why"); window.scrollTo({ top: 0, behavior: "smooth" }); };
  arrive.current = ({ act, alertId, draft, watch, planId, linkedStep }) => {
    const step = draft && planSteps(data.plan).find((row) => row.id === draft && row.order);
    if (act) {
      const valid = Number.isSafeInteger(alertId) && alertId > 0;
      // An incomplete bound link must not select an unrelated default action.
      if (linkedStep != null && (!valid || !linkedStep || !Number.isSafeInteger(planId))) planId = -1;
      return openLongCard({ symbol, alertId: valid ? alertId : undefined, planId, linkedStep });
    }
    if (step) return draftStep(step);
    setTab("plan");
    // The card that drafts such an order is part of the plan's tab: it is told once it is on the page.
    if (watch) return setTimeout(() => window.dispatchEvent(new CustomEvent("qp:open-event-watch", { detail: { symbol, id: watch } })), 60);
    return setTimeout(() => document.getElementById("plan")?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
  };
  const ticketCard = html`<${Card} class=${`ticket-card ${flash ? "flash" : ""}`} key=${`ticket-${flash}`} title="拟单" icon="doc"
    fold=${data.plan && !flash && !draft.independent && !working.length && !unsettled.length && !submitted.length && !ordersUnreadable ? "manual-ticket" : ""}
    summary=${t("想自己下单时展开。计划内的操作可直接用操作卡片。")}
    sub=${data.trading.enabled ? t("确认后才会提交订单") : t("下单未开启，仅供试算")}>
    ${sizingBusy ? html`<div class="small muted">等待计划股数更新</div>` : order ? html`<${OrderTicket} key=${`${advisoryId}:${multiplier}:${lots}:${targetShares}:${restored}:${orderStep ?? ""}`}
        symbol=${symbol} order=${order} onChange=${setOrder} draft=${basis} quote=${data.quote}
        account=${data.account} position=${data.position} capPct=${advisory?.analysis.position_cap_pct}
        trading=${data.trading} onSubmitted=${afterSubmit} />`
      : html`<div class="stack tight">
          <div class="small muted">${!advisory ? t("首份研判出来后，要买卖时单子会在这里拟好。")
            : data.plan ? t("在计划里点任何一步，单子就出现在这里。") : t("这类建议不需要下单。")}</div>
          <button class="btn small" disabled=${!data.quote} onClick=${() => api.readOnly ? api.promptDownload() : setDraft({ order: blankOrder(data.quote), independent: true })}>自己拟一张</button>
        </div>`}
    ${(working.length + unsettled.length + submitted.length > 0 || ordersUnreadable) && html`<hr class="divider" />
      <div class="ticket-orders"><${WorkingOrders} symbol=${symbol} orders=${working} unsettled=${unsettled} history=${submitted}
        unreadable=${ordersUnreadable} canCancel=${data.trading.enabled} onReprice=${data.trading.replaces && changePrice}
        onChanged=${refreshOrders} /></div>`}
    ${changing && html`<${Confirm} symbol=${symbol} prepared=${changing} change onClose=${() => setChanging(null)}
      onSubmitted=${() => { setChanging(null); refreshOrders(); }} />`}
  <//>`;
  const problems = new Map();
  const sources = { sec: "SEC", fundamentals: t("基本面"), quotes: t("行情"), account: t("账户"), options: t("期权") };
  for (const [key, message] of Object.entries(data.errors)) {
    const name = key.split(":")[0];
    if (!problems.has(message)) problems.set(message, []);
    problems.get(message).push(sources[name] || key);
  }
  const dock = data.plan && !flash && !draft.independent ? html`<button type="button" class="ticket-dock" onClick=${() => openLongCard({ symbol })}>
      <${Icon} name="target" size=${16} />操作卡片<${Icon} name="chevron" size=${14} /></button>`
      : order && html`<button type="button" class="ticket-dock" onClick=${() => document.querySelector(".ticket-card")?.scrollIntoView({ behavior: "smooth", block: "start" })}>
      <${Icon} name="doc" size=${16} />查看拟单<${Icon} name="chevron" size=${14} /></button>`;
  const status = html`
    ${advisory && job && (job === "running" || !waits) && html`<div class="row small muted following-line"><span class="spinner"></span>
      <span>${progressLine(progress) ? t`正在分析 · ${progressLine(progress)}` : JOB_LABEL[job]}</span></div>`}
    ${(job ? advisory && job !== "running" : true) && html`<${Waiting} row=${data.waiting} />`}
    ${advisory && data.last_check && html`<div class="row small muted last-check">
      <${Icon} name="refresh" /><span>${t`最后查看：${ago(data.last_check.at)}（${dateTime(data.last_check.at)}），${data.last_check.stories} 条新消息不改变这份计划。`}<${Cited} text=${data.last_check.reason} /></span></div>`}
    ${data.rejected_draft && html`<div class="following-line"><${RejectedDraft} draft=${data.rejected_draft} /></div>`}`;

  return html`<${Snapshot.Provider} value=${snapshot}><${Sources.Provider} value=${cited}><div data-discuss class="stock-page">
    <${SyncNotice} />
    <${SelectionBar} onPick=${(kind, quote) => api.readOnly ? api.promptDownload() : setTalk({ open: true, seed: { kind, quote } })} />
    ${talk.open && html`<${DiscussionPanel} symbol=${symbol} seed=${talk.seed} onSeedUsed=${() => setTalk((current) => ({ ...current, seed: null }))}
      onClose=${() => setTalk({ open: false, seed: null })} onReanalysed=${reload} />`}
    <a class="back-link" href="#/"><${Icon} name="chevron" size=${13} rotate=${180} />返回概览</a>
    <div class="stock-head">
      <div>
        <div class="row wrap stock-title"><h1 class="page-title">${symbol}</h1><span class="stock-name">${data.name}</span>
          ${meta.data_mode === "simulated" && html`<span class="demo-tag">演示数据</span>`}
          ${watch.muted ? html`<${Chip} icon="mute">已静音<//>` : null}</div>
        <div class="hero">
          <span class="hero-price"><${Moving} value=${last}>${price(last)}<//></span>
          <span class="hero-change"><${Delta} value=${reading?.change_pct} /></span>
          ${data.position && html`<span class="pos-inline"
            title=${data.position.source === "broker" ? t`来自你的 ${data.account?.broker || t("券商", "brokerage")} 账户` : t("手动填写")}><${Icon} name="wallet" size=${13} />
            <span>${data.position.shares < 0 ? t`做空 ${integer(Math.abs(data.position.shares))} 股`
                : t`持有 ${integer(data.position.shares)} 股`}
              <span class="pos-basis">
                <span aria-hidden="true">·</span><span>成本 ${price(data.position.cost_basis)}</span>
                <span aria-hidden="true">·</span><${Delta} value=${gain} digits=${1}
                  suffix=${positionChange == null ? "" : ` (${positionChange > 0 ? "+" : ""}${price(positionChange)})`} />
              </span>
            </span></span>`}
        </div>
        <div class="small muted quote-time">${api.history ? api.history.label : t`报价 ${syncTime(reading?.as_of)} · 上次同步 ${syncTime(at)}`}</div>
      </div>
      <div class="row wrap stock-actions">
        ${data.plan && html`<button class="btn" data-open-plan onClick=${() => openLongCard({ symbol })}><${Icon} name="target" />操作卡片</button>`}
        <${AnalyseButton} job=${job} told=${progress} onStart=${analyze} waits=${waits} />
        <button class="btn" onClick=${() => setTalk((current) => ({ ...current, open: !current.open }))}
          title="划选研判里的任何一段文字，也可以直接让分析师解释或提问"><${Icon} name="scale" />问分析师</button>
        <details class="menu">
          <summary class="btn icon" title="更多" aria-label="更多"><${Icon} name="settings" /></summary>
          <div class="menu-list">
            <button type="button" onClick=${() => setEditing(true)}><${Icon} name=${synced ? "edit" : "wallet"} size=${15} />${synced ? t("备注") : t("持仓与备注")}</button>
            <button type="button" onClick=${toggleMute}><${Icon} name=${watch.muted ? "bell" : "mute"} size=${15} />${watch.muted ? t("恢复提醒") : t("静音这只股票")}</button>
            <a href=${`#/news?symbol=${symbol}`}><${Icon} name="news" size=${15} />全部历史新闻</a>
            <button type="button" class="danger" onClick=${remove}><${Icon} name="trash" size=${15} />移出自选</button>
          </div>
        </details>
      </div>
    </div>

    ${feed.publicNotice && html`<div class="banner info"><${Icon} name="info" />${feed.publicNotice}</div>`}
    ${[...problems].map(([message, names]) => html`
      <div class="banner info" key=${message}><${Icon} name="info" /><div class="grow">${message}
        ${names.length > 1 && html`<div class="small">${t`涉及来源 · ${names.join(t("、"))}`}</div>`}
      </div></div>`)}

    <div class="stock-tabs"><${Segmented} options=${TABS} value=${tab} onChange=${chooseTab} name=${t("个股页内容")} />
      ${tab === "why" && html`<${ViewSwitch} />`}</div>
    <div class="stock-layout">
      <div class="stock-main">
        ${!api.readOnly && html`<${ResearchDue} review=${data.research_review} job=${job} onAnalyse=${analyze} />`}
        ${tab !== "plan" && dock}
        ${tab === "plan" && html`
          <${Card}>
            ${data.split_at ? html`<div class="note" role="alert"><${Icon} name="alert" /><div>
              <b>疑似拆股或合股，旧计划已暂停。</b>
              <p>请立即核对股数、报价、保护措施和券商挂单。已提交的订单未撤销。核实后请重新研判并按新计划重新授权。</p>
              <button type="button" class="btn small" onClick=${toOrders}>查看挂单和回执</button>
            </div></div>` : advisory ? html`<${Verdict} advisory=${advisory} position=${data.position} onEvidence=${() => setPast(advisory.id)} onAnalyse=${analyze} job=${job} />`
              : html`<${Empty} icon="spark" title=${job ? JOB_LABEL[job] : t("还没有研判", "one stock")}>
                ${job ? progressLine(progress) || waits || t("系统正在读取新闻、财报和期权数据。") : t("点“生成首份研判”，计划专家会写好结论和计划。")}<//>`}
            ${status}
          <//>
          <div class="section-gap"><${Card} title="走势" icon="chart" class="fill chart-card">
            <${PriceChart} symbol=${symbol} lines=${chartLines} fills=${orders.data?.fills} band=${band} priceActions=${data.quote || last ? priceActions : null}
              refreshKey=${reloads} tick=${tick} onPickDay=${(picked) => { setPickedDay((current) => (current === picked ? null : picked)); chooseTab("news"); }} />
          <//></div>
          ${dock}
          ${data.plan && html`<div class="section-gap" id="plan"><${Card} title="操作计划" icon="target"
            sub="系统跟踪价位与事件，核对后给出下一步建议。">
            <${PlanCard} key=${planId} analysis=${planId === advisory?.id ? advisory?.analysis : null} symbol=${symbol} plan=${tick ? { ...data.plan, price: tick.price } : data.plan} trading=${data.trading} onDraft=${draftStep}
              sizing=${activeSizing} onMultiplier=${changeMultiplier} onRetrySizing=${retrySizing}
              working=${working} unsettled=${unsettled} optionOrders=${orders.data?.options} onOrders=${toOrders} onChanged=${() => { orders.reload(); reload(); }} />
          <//></div>`}
          <${EventWatchCard} key=${`${symbol}:${planId ?? ""}`} symbol=${symbol} plan=${data.plan}
            onChanged=${() => { orders.reload(); reload(); }} />`}

        ${tab === "why" && html`<div class="stack loose">
          <${OutlookCard} row=${advisory} />
          ${!api.history && html`<${DecisionReplay} key=${symbol} symbol=${symbol} />`}
          ${data.holdability && html`<${IfWrong} advisory=${advisory} holdability=${data.holdability} market=${market} />`}
          <${Outlook} advisory=${advisory} options=${data.options} market=${market} />
          <${NewsFlow} flow=${data.news_flow} symbol=${symbol} />
          <${LongTerm} advisory=${advisory} />
          ${risk()}
          <${OptionsPanel} options=${data.options} />
        </div>`}

        ${tab === "news" && html`<div class="stack loose">
          <${Card} flush title="相关新闻" icon="news"
            sub=${pickedDay ? html`只看 ${pickedDay} · <a onClick=${() => setPickedDay(null)} style="cursor:pointer">清除筛选</a>` : t("近 30 天，点走势图上的某一天可以只看那天")}
            actions=${html`<a class="btn small ghost" href=${`#/news?symbol=${symbol}`}>全部历史<${Icon} name="chevron" size=${13} /></a>`}>
            ${shownNews.length ? html`<div class="feed" data-news-day=${pickedDay} style="max-height: 640px; overflow:auto">
              ${shownNews.map((item) => html`<${NewsRow} key=${item.id} item=${item} showSymbols=${false} onOpen=${(row) => setOpenNews(row.id)} />`)}</div>`
              : html`<${Empty} icon="news" title=${pickedDay ? t("这一天没有记录到新闻") : t("近期没有新闻")} />`}
          <//>
          <${CompanyFacts} symbol=${symbol} onOpen=${setOpenNews} />
          <${Card} flush title="历史研判" icon="clock">
            ${data.history.length ? html`<div class="feed">${data.history.map((item) => html`
              <${AdvisoryItem} key=${item.id} advisory=${item} onClick=${(event) => { event.preventDefault(); setPast(item.id); }} />`)}</div>`
              : html`<${Empty} icon="clock" title="暂无记录" />`}
          <//>
        </div>`}

        ${tab === "company" && html`<div class="stack loose">
          <${Fundamentals} fundamentals=${data.fundamentals} valuation=${data.valuation} />
          ${around()}
          <${Background} symbol=${symbol} background=${data.background} onChanged=${reload} />
        </div>`}
      </div>
      <aside class="stock-rail">
        <${ActionCard} symbol=${symbol} data=${data} working=${working} last=${last} gain=${gain} job=${job}
          onAnalyse=${analyze} onWhy=${toWhy} />
        ${ticketCard}
      </aside>
    </div>

    ${openNews && html`<${NewsDrawer} id=${openNews} onClose=${() => setOpenNews(null)} />`}
    ${source && html`<${SourceDrawer} source=${source} writtenAt=${advisory?.created_at} evidence=${evidence[source.section]}
      onClose=${() => setSource(null)}><${Unfolded.Provider} value=${true}>${source.kind === "data" && panel[source.section]?.()}<//><//>`}
    ${past && html`<${PastAdvisory} id=${past} current=${past === advisory?.id} onClose=${() => setPast(null)} />`}
    ${editing && html`<${PositionModal} symbol=${symbol} watch=${watch} synced=${synced} onClose=${() => setEditing(false)}
      onSaved=${() => { setEditing(false); reload(); }} />`}
  </div><//><//>`;
}
