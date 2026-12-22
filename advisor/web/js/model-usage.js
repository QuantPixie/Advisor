// What each model was asked, what it used and what that would cost, over a day, a week, a month or a quarter,
// added up by model or by the task that asked.

import { STATES as JOB_STATES } from "./analysis-timing.js";
import { api } from "./api.js";
import { dateTime, day, integer } from "./format.js";
import { html, language, t } from "./i18n.js";
import { useState } from "./lib.js";
import { Card, Segmented, useAsync, useMeta, useTip } from "./ui.js";

const RANGES = [[1, t("24 小时")], [7, t("7 天")], [30, t("30 天")], [90, t("90 天")]];
const MEASURES = [["cost", t("花费")], ["tokens", "tokens"], ["calls", t("调用次数")], ["errors", t("出错次数")]];
const GROUPS = [["models", t("按模型")], ["tasks", t("按任务")]];
const STATES = { failed: t("失败"), timeout: t("超时"), cancelled: t("中断"), invalid: t("答案不合格") };
const KINDS = { advisor: t("顾问"), decision: t("决策模型") };
// Okabe-Ito, which readers with any kind of colour vision can tell apart; grey for the rest.
const PALETTE = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00", "#F0E442"];
const REST = "#9a9a9a";
const OTHERS = "__others__";

/** Dollars to the cent, and what is less than a cent said so. */
export function dollars(value) {
  if (value == null) return "—";
  if (value > 0 && value < 0.01) return "<$0.01";
  return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** Tokens the way the reader counts them: in 万 and 亿 in Chinese, in thousands and millions elsewhere. */
export function tokens(value) {
  if (value == null) return "—";
  if (value < 10000) return integer(value);
  if (language === "zh") return value < 1e8 ? `${(value / 1e4).toFixed(1)} 万` : `${(value / 1e8).toFixed(2)} 亿`;
  return value < 1e6 ? `${(value / 1e3).toFixed(1)}k` : value < 1e9 ? `${(value / 1e6).toFixed(1)}M` : `${(value / 1e9).toFixed(2)}B`;
}

const said = { cost: dollars, tokens, calls: integer, errors: integer };

/** Which row a model or a task is, and what it is called on the page. */
const keyOf = (by, row) => (by === "models" ? row.model : row.task);
const nameOf = (by, row) => (by === "models" ? row.model : row.label);

/** A bucket's name on the axis: the hour for a day, the date otherwise. */
function when(at, bucket) {
  return bucket === "hour" ? at.slice(11, 16) : day(at);
}

function measured(row, measure) {
  return measure === "cost" ? row.cost || 0 : row[measure] || 0;
}

/** The rows drawn in colour: those that count most in what is measured; the rest share one grey. */
function colours(rows, by, measure) {
  const ranked = [...rows].sort((a, b) => (measured(b, measure) - measured(a, measure)) || keyOf(by, a).localeCompare(keyOf(by, b)));
  const shown = ranked.filter((row) => measured(row, measure) > 0).slice(0, PALETTE.length);
  return new Map(shown.map((row, index) => [keyOf(by, row), PALETTE[index]]));
}

function Bars({ usage, measure, by }) {
  const tip = useTip();
  const rows = usage[by];
  const names = new Map(rows.map((row) => [keyOf(by, row), nameOf(by, row)]));
  const colour = colours(rows, by, measure);
  const columns = usage.series.map((point) => {
    const parts = {};
    for (const [key, values] of Object.entries(point[by])) {
      const part = colour.has(key) ? key : OTHERS;
      parts[part] = (parts[part] || 0) + (values[measure] || 0);
    }
    const total = Object.values(parts).reduce((sum, value) => sum + value, 0);
    return { at: point.at, parts, total, values: point[by] };
  });
  const peak = Math.max(...columns.map((column) => column.total), 0);
  const height = 180;
  const order = [...colour.keys(), OTHERS];
  const every = Math.ceil(columns.length / 5);
  const detail = (column) => {
    const lines = Object.entries(column.values)
      .map(([key, values]) => [key, values[measure] || 0])
      .filter(([, value]) => value > 0)
      .sort((a, b) => b[1] - a[1]);
    return html`<b>${usage.bucket === "hour" ? `${day(column.at.slice(0, 10))} ${column.at.slice(11, 16)}` : day(column.at)}</b>${" · "}${said[measure](column.total)}
      ${lines.map(([key, value]) => html`<div class="row between" style="gap:12px"><span>
        <i class="usage-swatch" style=${`background:${colour.get(key) || REST}`}></i>${names.get(key) || key}</span>
        <span class="num">${said[measure](value)}</span></div>`)}`;
  };
  if (!peak) return html`<div class="muted small usage-empty">这段时间没有记录到${MEASURES.find(([key]) => key === measure)[1]}。</div>`;
  return html`<div class="usage-chart" role="img" aria-label=${t`按${usage.bucket === "hour" ? t("小时") : t("天")}的堆叠柱状图`}>
    <div class="usage-axis small muted num"><span>${said[measure](peak)}</span><span>0</span></div>
    <div class="usage-plot">
      <div class="usage-bars" style=${`height:${height}px`}>
        ${columns.map((column) => html`<div class="usage-column" key=${column.at}
          onMouseMove=${column.total ? tip.show(detail(column)) : undefined} onMouseLeave=${tip.hide}>
          ${order.filter((key) => column.parts[key] > 0).map((key) => html`<div key=${key}
            style=${`height:${Math.max(1, (column.parts[key] / peak) * height)}px; background:${key === OTHERS ? REST : colour.get(key)}`}></div>`)}
        </div>`)}
      </div>
      <div class="usage-ticks small muted num">${columns.map((column, index) => html`<span key=${column.at}>
        ${(columns.length - 1 - index) % every === 0 ? when(column.at, usage.bucket) : ""}</span>`)}</div>
    </div>
    ${tip.element}
  </div>
  <div class="legend usage-legend">
    ${[...colour.entries()].map(([key, fill]) => html`<span key=${key}><i style=${`background:${fill}`}></i>${names.get(key) || key}</span>`)}
    ${rows.some((row) => !colour.has(keyOf(by, row)) && measured(row, measure) > 0)
      && html`<span><i style=${`background:${REST}`}></i>${by === "models" ? t("其他模型") : t("其他任务")}</span>`}
  </div>`;
}

function errorsOf(row) {
  const parts = Object.entries(row.by_state).filter(([, count]) => count).map(([state, count]) => t`${STATES[state]} ${count}`);
  return parts.join(" · ");
}

function rate(value) {
  return value == null ? "—" : `$${Number(value.toPrecision(3))}`;
}

/** What an automatic combo's runs were served with, the most used first. */
function servedBy(row) {
  const served = Object.entries(row.served || {}).sort((a, b) => b[1] - a[1]);
  if (!served.length) return null;
  return html`<div class="small muted" title=${t("这些调用按 opencodex 记下的实际模型计价")}>
    ${t`按实际模型计：${served.slice(0, 3).map(([model]) => model).join(" · ")}${served.length > 3 ? " …" : ""}`}</div>`;
}

/** Who a row is: a model with its role and what served it, or a task with the models it used. */
function Who({ row, by }) {
  if (by === "models") {
    return html`<code>${row.model}</code>${row.kinds.filter((kind) => KINDS[kind]).map((kind) => html` <span class="chip outline">${KINDS[kind]}</span>`)}
      <div class="small muted">${t`最近一次 ${dateTime(row.last)}`}</div>`;
  }
  const models = row.models.slice(0, 3).join(" · ") + (row.models.length > 3 ? " …" : "");
  return html`<b>${row.label}</b>
    <div class="small muted usage-models" title=${row.models.join("\n")}>${models}</div>
    <div class="small muted">${t`最近一次 ${dateTime(row.last)}`}</div>`;
}

function UsageTable({ usage, by }) {
  return html`<div class="table-wrap"><table class="data usage-table">
    <thead><tr>
      <th>${by === "models" ? t("模型", "one model") : t("任务")}</th><th class="num">调用</th><th class="num">出错</th>
      <th class="num">输入</th><th class="num">缓存读取</th><th class="num">缓存写入</th><th class="num">输出</th>
      <th class="num">折算花费</th>
    </tr></thead>
    <tbody>${usage[by].map((row) => html`<tr key=${keyOf(by, row)}>
      <td><${Who} row=${row} by=${by} /></td>
      <td class="num">${integer(row.calls)}${row.unreported > 0 && html`<div class="small muted">${t`${row.unreported} 次没报用量`}</div>`}</td>
      <td class=${`num ${row.errors ? "down" : ""}`}>${integer(row.errors)}${row.errors > 0 && html`<div class="small">${errorsOf(row)}</div>`}</td>
      <td class="num">${tokens(row.input_tokens)}</td><td class="num">${tokens(row.cache_read_tokens)}</td>
      <td class="num">${tokens(row.cache_write_tokens)}</td><td class="num">${tokens(row.output_tokens)}</td>
      <td class="num"><b>${dollars(row.cost)}</b>${row.unpriced_tokens > 0 && html`<div class="small muted">${t`${tokens(row.unpriced_tokens)} tokens 未定价`}</div>`}
        ${by === "models" && (servedBy(row) || row.rates && html`<div class="small muted" title=${t("每百万 tokens 的美元价：输入 / 输出")}>${t`每百万 ${rate(row.rates.input)} / ${rate(row.rates.output)}`}</div>`)}</td>
    </tr>`)}</tbody>
  </table></div>`;
}

function RecentErrors({ usage, by }) {
  const failing = usage[by].filter((row) => row.recent_errors.length);
  if (!failing.length) return null;
  const task = new Map(usage.tasks.map((row) => [row.task, row.label]));
  return html`<details class="ticket-basis"><summary>${by === "models" ? t("各模型最近的错误") : t("各任务最近的错误")}</summary>
    <div class="stack" style="margin-top: 8px">${failing.map((row) => html`<div class="stack tight" key=${keyOf(by, row)}>
      <b>${by === "models" ? html`<code>${row.model}</code>` : row.label}</b>
      ${row.recent_errors.map((error) => html`<div class="small" key=${error.at}>
        <span class="muted">${dateTime(error.at)} · ${by === "models" ? task.get(error.task) || error.task : error.model} · ${STATES[error.state] || error.state}</span>
        ${error.error && html`<div class="down">${error.error}</div>`}</div>`)}
    </div>`)}</div></details>`;
}

export const FALLBACK_REASON = {
  primary_busy: t("主模型过载或限流"),
  primary_timeout: t("主模型超时"),
  primary_failed: t("主模型执行失败"),
  same_writer: t("由原备用模型修正"),
  no_match: t("未找到匹配的推荐型号"),
  effort: t("选定线路不支持所设推理强度"),
  unavailable: t("型号或配置当前不可用"),
};
const UNKNOWN = t("未知");
const CHANNEL = { subscription: t("订阅"), metered: t("按量计费"), local: t("本地调用"), api: t("直连 API") };
const percent = (value) => value == null ? "—" : value > 0 && value < 0.0001 ? "<0.01%" : (value * 100).toLocaleString(language, { maximumFractionDigits: 2 }) + "%";
const elapsed = (value) => value == null ? "—" : t`${(value / 1000).toFixed(2)} 秒`;
const requestCount = (value) => t`${integer(value)} 个请求`;
const tokenShare = (part, whole) => whole ? `${tokens(part)} / ${tokens(whole)} tokens` : `${tokens(part)} tokens`;

function Dist({ cache }) {
  const rows = [
    [t("首个输出耗时"), cache.first_output_ms, elapsed],
    [t("总耗时"), cache.duration_ms, elapsed],
    [t("输出 tokens"), cache.output_tokens, integer],
    [t("推理 tokens"), cache.reasoning_tokens, integer],
  ];
  return html`<div class="table-wrap"><table class="data usage-distributions" aria-label="调用分布">
    <thead><tr><th scope="col">统计项</th><th scope="col" class="num">样本</th>
      <th scope="col" class="num">P50</th><th scope="col" class="num">P90</th><th scope="col" class="num">P95</th></tr></thead>
    <tbody>${rows.map(([label, values, format]) => html`<tr key=${label}><th scope="row">${label}</th>
      <td class="num">${integer(values?.n)}</td>${["p50", "p90", "p95"].map((p) => html`<td class="num">${format(values?.[p])}</td>`)}
    </tr>`)}</tbody>
  </table></div>`;
}

function Routes({ routes }) {
  if (!routes?.length) return null;
  return html`<details class="ticket-basis"><summary>实际服务线路</summary>
    <ul class="usage-routes">${routes.map((route, index) => html`<li key=${index}>
      <div><code>${route.model || t("服务型号未知")}</code>
        ${[route.provider, CHANNEL[route.channel] || route.channel,
          route.fast == null ? (route.model ? t("速度档未知") : null) : route.fast ? t("快速档") : t("标准速度档"),
        ].filter(Boolean).map((part) => ` · ${part}`)}</div>
      <div class="small muted">${requestCount(route.requests)} · ${tokens(route.tokens)} tokens</div>
    </li>`)}</ul>
  </details>`;
}

function CacheMetrics({ cache }) {
  return html`<div class="stack">
    <div class="usage-totals">
      <div><span class="small muted">缓存数据覆盖率</span><b class="num">${percent(cache.coverage)}</b>
        <small class="muted">${t`${integer(cache.observed)} / ${integer(cache.requests)} 个请求`}</small></div>
      <div><span class="small muted">缓存读取率</span><b class="num">${percent(cache.read_rate)}</b>
        <small class="muted">${tokenShare(cache.read_tokens, cache.read_input_tokens)}</small></div>
      <div><span class="small muted">缓存写入率</span><b class="num">${percent(cache.write_rate)}</b>
        <small class="muted">${tokenShare(cache.write_tokens, cache.write_input_tokens)}</small></div>
      <div><span class="small muted">首个请求读取率</span><b class="num">${percent(cache.first_read_rate)}</b>
        ${cache.first_input_tokens > 0 && html`<small class="muted">${t`输入 ${tokens(cache.first_input_tokens)} tokens`}</small>`}</div>
      <div><span class="small muted">后续请求读取率</span><b class="num">${percent(cache.followup_read_rate)}</b>
        ${cache.followup_input_tokens > 0 && html`<small class="muted">${t`输入 ${tokens(cache.followup_input_tokens)} tokens`}</small>`}</div>
      <div><span class="small muted">输入等价成本</span><b class="num">${dollars(cache.input_cost)}</b></div>
    </div>
    <dl class="usage-facts">
      <div><dt>补零的请求</dt><dd class="num">${integer(cache.synthesized)}</dd></div>
      <div><dt>缺少缓存数据的请求</dt><dd class="num">${integer(cache.unknown)}</dd></div>
      <div><dt>已观测输入 tokens</dt><dd class="num">${tokens(cache.input_tokens)}</dd></div>
      <div><dt>写入 30 分钟缓存的 tokens</dt><dd class="num">${tokens(cache.write_30m_tokens)}</dd></div>
      <div><dt>写入 12 小时缓存的 tokens</dt><dd class="num">${tokens(cache.write_12h_tokens)}</dd></div>
      ${cache.page_reads > 0 && html`<div><dt>重复网页阅读</dt>
        <dd><span class="num">${t`${percent(cache.repeat_page_rate)} · ${integer(cache.repeat_page_reads)} / ${integer(cache.page_reads)} 次`}</span>
          <div class="small muted">同地址、同送入模型的正文，首读后计为重复。问题不计入指纹。</div>
        </dd>
      </div>`}
    </dl>
    <${Dist} cache=${cache} />
    <${Routes} routes=${cache.routes} />
  </div>`;
}

const settingState = (value) => value == null ? UNKNOWN : value ? t("有") : t("无");
const hashOf = (row) => [row.prompt_hash, row.tools_hash, row.schema_hash];
const configKey = (row) => JSON.stringify([
  row.task, row.model, row.effort, row.verbosity, row.kind, row.backend, row.attachments, row.search, row.fallback, ...hashOf(row),
]);

function Configuration({ rows }) {
  const [selected, setSelected] = useState("");
  if (!rows.length) return null;
  const row = rows.find((item) => configKey(item) === selected) || rows[0];
  return html`<details class="ticket-basis"><summary>按请求配置查看</summary>
    <div class="stack usage-config">
      <label class="stack tight"><span class="small muted">请求配置</span>
        <select class="select" value=${configKey(row)} onChange=${(event) => setSelected(event.target.value)}>
          ${rows.map((item) => html`<option key=${configKey(item)} value=${configKey(item)}>
            ${[item.label, item.model, item.effort, item.verbosity, item.backend, KINDS[item.kind],
              t`附件 ${settingState(item.attachments)}`, t`搜索 ${settingState(item.search)}`,
              FALLBACK_REASON[item.fallback], ...hashOf(item).map((hash) => hash?.slice(0, 7)),
              requestCount(item.cache.requests)].filter(Boolean).join(" · ")}
          </option>`)}
        </select>
      </label>
      <dl class="usage-facts">
        <div><dt>请求模型</dt><dd><code>${row.model || UNKNOWN}</code></dd></div>
        <div><dt>请求推理强度</dt><dd>${row.effort || UNKNOWN}</dd></div>
        <div><dt>请求输出详略</dt><dd>${row.verbosity || UNKNOWN}</dd></div>
        <div><dt>调用方式</dt><dd>${row.backend || UNKNOWN}</dd></div>
        <div><dt>证据附件</dt><dd>${settingState(row.attachments)}</dd></div>
        <div><dt>启用搜索</dt><dd>${settingState(row.search)}</dd></div>
        <div><dt>提示词指纹</dt><dd><code>${row.prompt_hash || "—"}</code></dd></div>
        <div><dt>工具指纹</dt><dd><code>${row.tools_hash || "—"}</code></dd></div>
        <div><dt>结构指纹</dt><dd><code>${row.schema_hash || "—"}</code></dd></div>
      </dl>
      ${row.fallback && html`<div class="small muted">${t`回退原因：${FALLBACK_REASON[row.fallback] || row.fallback}`}</div>`}
      <${CacheMetrics} cache=${row.cache} />
    </div>
  </details>`;
}

function RequestMetrics({ usage, by }) {
  const [selected, setSelected] = useState("");
  const group = usage[by].find((row) => keyOf(by, row) === selected && row.cache);
  const rows = (usage.configurations || []).filter((row) => !group || keyOf(by, row) === selected);
  const cache = group?.cache || usage.cache;
  return html`<details class="ticket-basis"><summary>${t`缓存与请求表现 · 覆盖率 ${percent(usage.cache.coverage)}`}</summary>
    <div class="stack usage-config">
      <label class="stack tight"><span class="small muted">${by === "models" ? t("查看模型") : t("查看任务")}</span>
        <select class="select" value=${group ? selected : ""} onChange=${(event) => setSelected(event.target.value)}>
          <option value="">全部</option>
          ${usage[by].filter((row) => row.cache).map((row) => html`<option key=${keyOf(by, row)} value=${keyOf(by, row)}>${nameOf(by, row)}</option>`)}
        </select>
      </label>
      <${CacheMetrics} cache=${cache} />
      <div class="small muted">缓存覆盖率按请求统计，缺少底层详情的调用按一个请求计。读写率各用对应有记录的输入量作分母，补零和未知数据不纳入。输入成本按可计价用量折算，未报告缓存的输入按普通输入估算，写入时长未知时按短档估算。</div>
      <${Configuration} key=${group ? selected : ""} rows=${rows} />
    </div>
  </details>`;
}

function receipt(row) {
  if (!row) return t("无关联记录");
  return t`${dollars(row.cost)} · ${integer(row.tokens)} tokens · ${row.calls} 次调用 · ${row.unreported} 次用量未知 · ${integer(row.unpriced_tokens)} tokens 未计价`;
}

export function JobUsage({ usage }) {
  if (!usage) return null;
  return html`<details class="ticket-basis small">
    <summary>${t`本次研判含重试 · 按 API 标价估算 ${dollars(usage.total.cost)} · ${integer(usage.total.tokens)} tokens`}</summary>
    <div class="stack tight">
      <div>${t`全部尝试 · ${receipt(usage.total)}`}</div>
      ${usage.attempts.filter(row => row.number !== usage.number).map(row => html`<div>${t`第 ${row.number} 次尝试 · ${receipt(row)}`}</div>`)}
      <div>${t`末次（第 ${usage.number} 次） · ${receipt(usage.last)}`}</div>
      <div class="muted">只计仍有记录且明确关联的调用。未报告的用量和未计价的 tokens 不计入金额。</div>
    </div>
  </details>`;
}

function AnalysisUsage({ analyses }) {
  const { triggers } = useMeta();
  const trigger = key => triggers?.[key] || key;
  return html`<details class="ticket-basis"><summary>按触发原因与研判结果查看费用</summary>
    <div class="stack">
      <div class="small muted">分组只计所选时段内结束的调用。未关联的调用包括其他任务和没有研判编号的历史记录。</div>
      ${analyses.groups.map(row => html`<div>
        <b>${trigger(row.trigger)} · ${JOB_STATES[row.state] || row.state} · ${t`${row.jobs} 项研判`}</b>
        <div class="small">${receipt(row)}</div>
      </div>`)}
      <div><b>未关联到研判的调用</b><div class="small">${receipt(analyses.unlinked)}</div></div>
      ${analyses.recent.length > 0 && html`<div class="small muted">以下最多列出最近 20 项研判，每项包含所选时段以外的重试。金额已计入相应时段，不要重复相加。</div>`}
      ${analyses.recent.map(job => html`<div>
        <b>${job.symbol}</b> · ${trigger(job.trigger)} · ${JOB_STATES[job.job_state] || job.job_state} · ${dateTime(job.queued_at)}
        <${JobUsage} usage=${job.usage} />
      </div>`)}
    </div>
  </details>`;
}

export function UsageCard({ refreshedAt }) {
  const [days, setDays] = useState(30);
  const [measure, setMeasure] = useState("cost");
  const [by, setBy] = useState("models");
  const { data: usage, error, reload } = useAsync(() => api.get(`/models/usage?days=${days}`), [days, refreshedAt]);
  const totals = usage?.totals;
  return html`<${Card} title="用量与花费" icon="chart" fold="model-usage"
    sub="每次调用模型都会记下用了多少 tokens、是否出错。花费按各家 API 标价折算，和 opencodex 估算用的是同一张价目表。"
    summary=${totals ? t`近 ${usage.days} 天折算 ${dollars(totals.cost)} · ${tokens(totals.tokens)} tokens · 出错 ${totals.errors} 次` : ""}
    actions=${html`<${Segmented} name=${t("时间范围")} options=${RANGES} value=${days} onChange=${setDays} />`}>
    ${error ? html`<div class="note">${error.message} <button class="btn" onClick=${reload}>重试</button></div>`
      : !usage ? html`<span class="spinner"></span>`
      : html`<div class="stack loose">
        <div class="usage-totals">
          <div><span class="small muted">折算花费</span><b class="num">${dollars(totals.cost)}</b></div>
          <div><span class="small muted">tokens</span><b class="num">${tokens(totals.tokens)}</b></div>
          <div><span class="small muted">调用次数</span><b class="num">${integer(totals.calls)}</b></div>
          <div><span class="small muted">出错次数</span><b class=${`num ${totals.errors ? "down" : ""}`}>${integer(totals.errors)}</b></div>
        </div>
        <div class="row between wrap">
          <div class="row wrap">
            <${Segmented} name=${t("怎么汇总")} options=${GROUPS} value=${by} onChange=${setBy} />
            <span class="small muted">${usage.bucket === "hour" ? t("按小时汇总") : t("按天汇总")}${t`（${usage.timezone}）`}</span>
          </div>
          <${Segmented} name=${t("看哪一项")} options=${MEASURES} value=${measure} onChange=${setMeasure} />
        </div>
        <${Bars} usage=${usage} measure=${measure} by=${by} />
        ${usage[by].length ? html`<${UsageTable} usage=${usage} by=${by} />` : html`<div class="muted">这段时间还没有模型调用的记录。</div>`}
        ${usage.analyses && html`<${AnalysisUsage} analyses=${usage.analyses} />`}
        ${usage.cache && html`<${RequestMetrics} key=${by} usage=${usage} by=${by} />`}
        <${RecentErrors} usage=${usage} by=${by} />
        <div class="small muted stack tight" style="line-height:1.7">
          <div>走订阅额度的调用并不按 tokens 扣费，这里的花费是同样的 tokens 按 API 标价算出来的数，供比较各模型的用量。</div>
          ${usage.cache && html`<div>用量表保留历史记录里的缓存读写量。缓存读写率只使用可观测数据。</div>`}
          <div>OpenCodex 调用按可核对的实际服务模型和档位计价，路由数据会在调用后补记。</div>
          ${totals.unpriced_tokens > 0 && html`<div>${t`有 ${tokens(totals.unpriced_tokens)} tokens 还没有价格（没有标价的模型，或还没查到实际模型的调用），没有算进花费。`}</div>`}
          ${by === "tasks" && html`<div>顾问用掉的 tokens 算在请它的任务名下；决策模型按用途分开列。</div>`}
          <div>“答案不合格”指模型回了话，但没通过结构校验，需要重写；它计入出错，不算一次新调用。</div>
          ${usage.recording_since && html`<div>${t`从 ${dateTime(usage.recording_since)} 开始记录，更早的调用没有留下用量。`}</div>`}
        </div>
      </div>`}
  <//>`;
}
