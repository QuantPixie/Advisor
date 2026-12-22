// Research and observation never grant order authority. Recurring consent has its own preview.
import { api } from "../api.js";
import { LocalPage } from "./local.js";
import { PortfolioPage, Observer } from "./portfolio.js";
import { ParallelPage, Strategies } from "./parallel.js";
import { DraftGuide } from "./intraday-draft.js";
import { watchChanges } from "./intraday-commands.js";
import { openAssistant } from "../assistant.js";
import { dateTime } from "../format.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Card, Chip, Modal, toast, useAsync, useClock, useLive, ViewSwitch } from "../ui.js";

const base = "/intraday";
const url = (key) => `${base}/runs/${encodeURIComponent(key)}`;
const trade = (key, verb) => `${base}/trades/${encodeURIComponent(key)}/${verb}`;
const members = (spec) => [spec.strategy, ...(spec.parallel || [])];
const names = (spec) => members(spec).map((s) => s.name).join(" + ");
const compose = (spec, list) => {
  const { strategy, parallel, pool_usd, ...shared } = spec;
  return list.length === 1 ? { ...shared, strategy: list[0] } :
    { ...shared, strategy: list[0], parallel: list.slice(1), pool_usd: parallel ? pool_usd : strategy.capital };
};
const conditionName = (when) => typeof when === "object" ?
  [when.match === "any" ? t("满足任一") : t("全部满足"), ...when.conditions.map((c) =>
    `${metrics[c.metric]} ${c.op === "gte" ? "≥" : "≤"} ${c.value}`)].join(" · ") : conditions[when];
const roles = { rule: t("规则"), decision: t("决策模型"), astra: t("标准模型") };
const jobs = { filter: t("粗筛"), plan: t("制定计划"), challenge: t("检查反例"), confirm: t("授权后复核"), review: t("平仓复盘") };
const conditions = { always: t("每次"), price: t("无新闻"), news: t("有新闻"), up: t("观察窗上涨"), down: t("观察窗下跌"),
  strong: t("波动至少 1%"), weak: t("波动低于 1%") };
const tests = { trend: t("上涨且接近高点"), reversal: t("下跌后回升"), fresh_news: t("有新事件"),
  liquid: t("分钟均额至少百万美元"), above_vwap: t("高于均价"), below_vwap: t("低于均价"), conditions: t("自定义条件") };
const metrics = {
  move_bp: t("涨跌幅（bp）"), relative_bp: t("相对涨跌幅（bp）"), range_bp: t("振幅（bp）"),
  vwap_bp: t("偏离均价（bp）"), location: t("区间位置（0–1）"), dollars: t("分钟均额（$）"),
  price: t("价格（$）"), minute: t("开盘后分钟数"), news_age_sec: t("新闻距今（秒）"),
};
const decisionChecks = { trend: t("上涨延续与动能"), reversal: t("下跌后回升"), fresh_news: t("新事件是否重要"),
  liquid: t("成交活跃程度"), above_vwap: t("站稳均价上方"), below_vwap: t("均价下方的反弹"), custom: t("自定义判断") };
const filterChecks = { ...decisionChecks, trend: t("上涨或反弹，无利空") };
const screen = (r) => r.agent === "decision" && ["filter", "plan"].includes(r.action);
const ranks = { move: t("涨跌幅"), relative: t("相对中位数"), breakout: t("区间位置"),
  news: t("最新事件"), vwap: t("偏离均价"), turnover: t("成交额"), strength: t("涨跌幅与振幅之比") };
const qualifiers = { any: t("不附加条件"), gap: t("同向跳空"), fade: t("反向跳空"), activity: t("放量至 1.5 倍以上"),
  strong: t("接近区间极值"), bounce: t("离开区间极值") };
const stateName = {
  symbol_taken: t("同股已占用"), pool_limit: t("组合余额不足"),
  running: t("回测中"), complete: t("已完成"), failed: t("未完成"), stopped: t("已停止"), capped: t("已达预算"), interrupted: t("已中断"),
  idea: t("待确认"), armed: t("已授权待入场"), entry: t("核实入场"), open: t("持仓中"), cancel: t("核实撤单"),
  closing: t("平仓中"), closed: t("已平仓"), blocked: t("需立即核对"), manual: t("已接管"),
  miss: t("未成交"), expired: t("已过期"), declined: t("已放弃"), abstain: t("未通过筛选"), gap: t("数据缺失"),
  veto: t("复核未通过"), sizing: t("额度不足"), thin: t("报价量不足"), no_ask: t("无有效卖价"),
  take: t("通过"), quick: t("缩短持有"), pass: t("跳过"), unclear: t("不确定"), late: t("超时"), error: t("调用失败"),
  time: t("到时退出"), target: t("止盈"), stop: t("止损"), partial: t("部分成交"),
};
const issues = {
  rules_only: t("后台自动交易仅支持已完成的 Alpaca 纯规则回测。"),
  waiting_account: t("正在核实账户，暂停新入场。"),
  market: t("请选择 Alpaca 行情或演示模式。"), future: t("只可回测已收盘的交易日。"),
  calendar: t("所选区间没有可用的交易日历。"), quotes: t("该行情源不支持历史买卖报价。"),
  coverage: t("部分标的或交易日完全没有分钟数据，请核对代码和数据权限。"),
  gap: t("持有期间或退出时缺少行情，本轮数据不完整。"), no_news: t("这段日期没有可还原接收时间的本地新闻。"),
  exit_thin: t("到时退出后 30 秒内，单次买盘挂量仍不足以卖出全部股份。"),
  price_tick: t("按美分取整后没有满足入场容差的限价。"), ticket_limit: t("单笔上限不足一股。"),
  capital_limit: t("模拟本金不足一股。"), loss_limit: t("当日剩余亏损预算不足一股。"),
  funding_busy: t("有已授权或待核实的日内计划，处理完后才能调整资金或切换策略。"),
  funding_changed: t("盯盘状态或实盘资金已更改。请刷新后重新核对。"),
  decision_off: t("请在模型页启用日内决策模型，并检查交易员权限。"), astra_off: t("日内标准模型当前不可用，请到模型页检查所选型号。"),
  changed: t("行情、模型、提示词或授权有变化，请重新核对。"), source: t("读取行情失败，请检查 Alpaca SIP 权限和连接。"),
  budget: t("已达调用或用量上限。"), inference: t("有模型调用失败，结果只供诊断。"),
  preview: t("回测参数已过期，请重新启动。"), running: t("已有任务运行中。"), incomplete: t("只有完整回测才能应用。"),
  internal: t("运行出错，请查看日志。"), sizing: t("剩余额度不足以购买一股。"),
};
const explain = (s) => issues[s] || stateName[s] || s || "—";
const problem = (err) => err.status === 422 ? t("请检查参数范围、时间窗、标的和预算。止损距离须大于入场容差。") : explain(err.message);
const num = (n, d = 2) => n == null ? "—" : Number(n).toLocaleString(language, { maximumFractionDigits: d, minimumFractionDigits: d });
const dot = (p) => p > 0 ? "up" : p < 0 ? "down" : "";
const cash = (p) => p == null ? "—" : (p > 0 ? "↑ +$" : p < 0 ? "↓ −$" : "$") + num(Math.abs(p));
const dollars = (p) => `$${num(p, Number.isInteger(p) ? 0 : 2)}`;
const simulation = (s) => s.fund_one_share ? t`模拟目标 ${dollars(s.ticket_usd)}` : t`模拟上限 ${dollars(s.ticket_usd)}`;
const liveLimits = (run) => run.funding || run.spec.strategy;
const et = (epoch) => epoch ? new Date(epoch * 1000).toLocaleTimeString("en-GB", { timeZone: "America/New_York", hour12: false }) : "—";
const digits = (n) => String(n).padStart(2, "0");
const clock = (m) => m == null ? "—" : `${digits(9 + Math.floor((30 + m) / 60))}:${digits((30 + m) % 60)}`;
const offsetDay = (day, n) => new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
const mayAutomate = (run) => run?.state === "complete" && !run.spec.parallel && run.context.source === "alpaca" &&
  run.spec.strategy.steps.every((step) => step.agent === "rule");
function engineName(s) {
  if (!s.steps.length) return t("纯规则");
  return s.steps.map((x) => {
    const when = x.when && x.when !== "always" ? conditionName(x.when) : "";
    const testsForTask = x.action === "filter" ? filterChecks : decisionChecks;
    const check = x.agent === "rule" ? tests[x.test] : screen(x) ? testsForTask[x.test] : jobs[x.action];
    const scope = x.windows?.length ? t`窗口 ${x.windows.join(", ")}` : "";
    return [scope, when, roles[x.agent], check].filter(Boolean).join(" · ");
  }).join(" → ");
}
const load = (where) => { location.hash = `#/intraday${where ? "?" + new URLSearchParams(where) : ""}`; };
const failed = (err) => toast({ title: problem(err), icon: "alert", tone: "serious", sticky: true });
const pair = (a, i, item) => a.map((r, j) => i === j ? item : r);
const reorder = (a, i, j) => { const b = [...a]; b.splice(j, 0, ...b.splice(i, 1)); return b; };
const counts = (s) => [s.steps.some((v) => v.agent === "decision") ? s.decisions : 0, s.steps.some((v) => v.agent === "astra") ? s.astras : 0];

function Facts({ items }) {
  return html`<dl class="day-facts">${items.map(([name, value, cls]) => html`<div key=${name}>
    <dt>${name}</dt><dd class=${cls}>${value}</dd></div>`)}</dl>`;
}

function Field({ label, value, change, choices, type = "number", hint, min, max, step = "any", placeholder, maxLength, optional, extra = "" }) {
  // Preserve incomplete lists and numeric edits (including a blank for an inherited value).
  const [draft, set] = useState(null);
  const text = type === "symbols" ? (value || []).join(", ") : value ?? "";
  function edit(e) {
    const v = e.currentTarget.value;
    if (choices) change(v);
    else if (type === "symbols") { set(v); change(v.toUpperCase().split(/[\s,，、]+/).filter(Boolean)); }
    else if (type === "number") { set(v); change(v === "" ? null : Number(v)); }
    else change(v);
  }
  return html`<label class=${`day-field ${extra}`}><span>${label}</span>
    ${choices ? html`<select class="input" value=${value} onChange=${edit}>
      ${Object.entries(choices).map(([k, name]) => html`<option key=${k} value=${k}>${name}</option>`)}</select>`
      : html`<input class="input" type=${type === "symbols" ? "text" : type} required=${!optional}
        min=${min} max=${max} step=${type === "number" ? step : undefined} value=${draft ?? text}
        onInput=${edit} onBlur=${() => set(null)} placeholder=${placeholder} maxlength=${maxLength} />`}
    ${hint && html`<small>${hint}</small>`}</label>`;
}

function input(row, change) {
  return (key, label, props = {}) => html`<${Field} key=${key} label=${label} value=${row[key]}
    change=${(v) => change({ ...row, [key]: v })} ...${props} />`;
}

function Shift({ rows, i, change, needed = false, bound = false }) {
  return html`<div class="row day-buttons">
    <button type="button" class="btn small ghost" title="上移" aria-label="上移" disabled=${i === 0} onClick=${() => change(reorder(rows, i, i - 1))}>↑</button>
    <button type="button" class="btn small ghost" title="下移" aria-label="下移" disabled=${i + 1 === rows.length} onClick=${() => change(reorder(rows, i, i + 1))}>↓</button>
    <button type="button" class="btn small ghost" disabled=${bound || (needed && rows.length === 1)} onClick=${() => change(rows.filter((_, j) => j !== i))}>移除</button>
  </div>`;
}

function NewsScope({ s }) {
  return html`<span class="small">${s.news_minutes > 0 ? t`新闻回看 ${s.news_minutes} 分钟` + " · " : ""}
    ${s.news_minutes > 0 && s.include_rtpr ? t("含 RTPR 标题") : t("不含 RTPR 标题")}</span>`;
}

function NewsChoice({ s, change }) {
  if (!(s.news_minutes > 0)) return null;
  return html`<div class="stack tight">
    <label class="day-check"><input type="checkbox" checked=${!!s.include_rtpr}
      onChange=${(e) => change({ ...s, include_rtpr: e.target.checked })} />在回测和盯盘中使用 RTPR 标题</label>
    <span class="small muted">此处只选择已入库的标题，需在设置中保持“RTPR 入库与研判”开启。模型步骤也可能收到这些标题。用途是否在数据商许可范围内由你自行确认。</span>
  </div>`;
}

function Windows({ s, change, signal }) {
  // Window numbers are part of the strategy. Move references with their window, never
  // turn a condition scoped to a removed window into an unconditional filter.
  const update = (signals) => change({ ...s, signals, steps: s.steps.map((step) => !step.windows?.length ? step :
    { ...step, windows: step.windows.map((n) => signals.indexOf(s.signals[n - 1]) + 1).sort((a, b) => a - b) }) });
  return html`<${Card} title="机会窗口" icon="clock" actions=${html`<button type="button" class="btn small"
    disabled=${s.signals.length >= 8} onClick=${() => update([...s.signals, { ...signal }])}>＋ 添加窗口</button>`}
    sub="按纽约常规开盘后经过的分钟计时。选出排名第一的标的，只做多。">
    <div class="stack day-rows">
      <${Field} label="新闻回看（0 为关闭）" value=${s.news_minutes} min=${0} max=${240} step="1"
        change=${(minutes) => change({ ...s, news_minutes: minutes, include_rtpr: minutes > 0 && !!s.include_rtpr })} />
      <${NewsChoice} s=${s} change=${change} />
      ${s.signals.map((r, i) => {
      const set = (v) => change({ ...s, signals: pair(s.signals, i, v) });
      const bound = s.steps.some((step) => step.windows?.includes(i + 1));
      const field = input(r, set);
      return html`<section class="day-window" key=${i}>
        <div class="row wrap between"><b>${i + 1} · ${clock(r.minute)}${r.until ? ` – ${clock(r.until)}` : ""} ET</b>
          <${Shift} rows=${s.signals} i=${i} change=${update} bound=${bound} needed /></div>
        ${bound && html`<div class="small muted">要移除此窗口，请先在交易员步骤中取消关联。</div>`}
        <div class="day-grid">
          ${field("minute", t("首次观察（分）"), { min: 1, max: 380 })}
          ${field("lookback", t("回看（分）"), { min: 1, max: r.minute })}
          ${field("direction", t("信号方向"), { choices: { up: t("上涨"), down: t("下跌"), either: t("任一方向") } })}
          ${field("threshold_bp", t("最小变动（bp）"), { min: 0 })}
          ${field("rank", t("排名依据"), { choices: ranks })}
          ${field("confirm", t("附加条件"), { choices: qualifiers })}
        </div>
        ${r.rank === "news" && html`<p class="small muted">按收到事件的时间优先选取。请设置新闻回看分钟数。任一方向、变动 0 bp 可在价格尚未变动时触发，重复扫描只响应新事件。</p>`}
        <details class="day-details"><summary>重复扫描、新闻与独立退出条件</summary>
          <div class="day-grid">
            ${field("until", t("扫描至（0 为单次）"), { min: 0, max: 380 })}
            ${field("interval", t("扫描间隔（分）"), { min: 1, max: 390 })}
            ${field("min_dollars", t("分钟均额下限（$）"), { min: 0 })}
            ${field("symbols", t("仅在这些标的中排名"), { type: "symbols", optional: true, extra: "day-wide", placeholder: t("留空使用全部标的") })}
            <label class="day-check"><input type="checkbox" checked=${r.require_news} onChange=${(e) => set({ ...r, require_news: e.target.checked })} />仅有新事件时触发</label>
            ${field("news_pattern", t("标题关键词"), { type: "text", maxLength: 120, optional: true, extra: "day-full",
              hint: t("多个关键词用 | 分隔，匹配任意一个即可。使用时需设置新闻回看分钟数。") })}
            ${field("hold", t("持有（分）"), { optional: true, min: 5, max: 60, placeholder: String(s.hold) })}
            ${field("stop_bp", t("止损（bp）"), { optional: true, min: 5, placeholder: String(s.stop_bp) })}
            ${field("target_bp", t("止盈（bp）"), { optional: true, min: 5, placeholder: String(s.target_bp) })}
          </div>
        </details></section>`;
    })}</div>
  <//>`;
}

function Conditions({ row, change, trigger }) {
  const list = row.conditions;
  const update = (conditions) => change({ ...row, conditions });
  return html`<div class="day-conditions stack tight">
    <${Field} label=${trigger ? t("触发条件") : t("通过条件")} choices=${{ all: t("全部满足"), any: t("满足任一") }}
      value=${row.match} change=${(match) => change({ ...row, match })} />
    ${list.map((c, i) => {
      const field = input(c, (v) => update(pair(list, i, v)));
      return html`<div class="day-criterion" key=${i}>
        ${field("metric", t("指标", "intraday filter"), { choices: metrics })}
        ${field("op", t("比较"), { choices: { gte: t("大于等于"), lte: t("小于等于") } })}
        ${field("value", t("阈值"), c.metric === "location" ? { min: 0, max: 1 } : {})}
        <button type="button" class="btn small ghost" disabled=${list.length === 1}
          onClick=${() => update(list.filter((_, j) => j !== i))}>移除条件</button>
      </div>`;
    })}
    <div><button type="button" class="btn small" disabled=${list.length >= 8}
      onClick=${() => update([...list, { metric: "price", op: "gte", value: 0 }])}>＋ 添加条件</button></div>
  </div>`;
}

function Pipeline({ data, s, change }) {
  const update = (steps) => change({ ...s, steps });
  const [kind, choose] = useState("rule");
  const tasks = {
    rule: [t("规则筛选"), "rule", "filter", "liquid"],
    question: [t("自定义判断"), "decision", "filter", "custom"],
    plan: [jobs.plan, "decision", "plan"],
    challenge: [jobs.challenge, "astra", "challenge"],
    confirm: [jobs.confirm, "decision", "confirm"],
    review: [jobs.review, "astra", "review"],
  };
  const add = () => {
    const [, agent, action, test = "trend"] = tasks[kind];
    update([...s.steps, { agent, action, when: "always", test, focus: "" }]);
  };
  return html`<${Card} title="编排交易员" icon="layers" sub="先按规则选出候选，再依次执行符合条件的步骤。任一步否决或超时就跳过本次机会。">
    <div class="stack">
      ${s.steps.length === 0 ? html`<div class="day-path small"><span>窗口筛选</span> → <span>风险检查</span> → <span>按授权执行</span></div>` :
        s.steps.map((r, i) => {
          const replace = (v) => update(pair(s.steps, i, v));
          const field = input(r, replace);
          const windows = r.windows || [];
          const actions = Object.fromEntries(Object.entries(jobs).filter(([k]) => (r.agent !== "rule" || k === "filter") &&
            (k !== "confirm" || r.agent === "decision")));
          return html`<section class="day-stage" key=${i}>
            <div class="row between wrap">
              <b>${i + 1} · ${jobs[r.action]}</b>
              <${Shift} rows=${s.steps} i=${i} change=${update} />
            </div>
            <div class="day-grid">
              <${Field} label="执行者" choices=${roles} value=${r.agent} change=${(agent) =>
                replace({ ...r, agent, test: "trend", match: "all", conditions: [],
                  action: agent === "rule" || r.action === "confirm" ? "filter" : r.action })} />
              <${Field} label=${t("任务")} choices=${actions} value=${r.action} change=${(action) =>
                replace({ ...r, action, test: screen(r) && !screen({ ...r, action }) ? "trend" : r.test })} />
              <${Field} label="执行条件" choices=${{ ...conditions, custom: t("自定义条件") }}
                value=${typeof r.when === "object" ? "custom" : r.when || "always"}
                change=${(v) => replace({ ...r, when: v === "custom" ?
                  { match: "all", conditions: [{ metric: "move_bp", op: "gte", value: 0 }] } : v })} />
              ${r.agent === "rule" && html`<${Field} label="检验" value=${r.test} choices=${tests}
                change=${(test) => replace({ ...r, test, match: "all", conditions: test === "conditions" ?
                  [{ metric: "move_bp", op: "gte", value: 0 }] : [] })} />`}
              ${screen(r) && field("test", t("判断内容"), { choices: r.action === "filter" ? filterChecks : decisionChecks })}
              ${r.agent !== "rule" && (screen(r) && r.test === "custom" ?
                field("focus", t("判断问题"), { type: "text", maxLength: 240, extra: "day-full",
                  placeholder: t("例如，回落后是否重上均价？"), hint: t("只问当时能判断的是非题。回答“是”才能继续。") }) :
                field("focus", t("关注要点（可选）"), { type: "text", maxLength: 240, optional: true, extra: "day-full", placeholder: t("例如，排除旧闻复述") }))}
            </div>
            ${typeof r.when === "object" && html`<${Conditions} trigger row=${r.when}
              change=${(when) => replace({ ...r, when })} />`}
            ${r.test === "conditions" && html`<${Conditions} row=${r} change=${replace} />`}
            <div class="day-scope row wrap small">
              <span>${windows.length ? t("仅用于所选窗口") : t("适用于全部窗口")}</span>
              ${s.signals.map((v, j) => html`<label class="day-check" key=${j}>
                <input type="checkbox" checked=${windows.includes(j + 1)} onChange=${(e) => replace({ ...r, windows:
                  e.target.checked ? [...windows, j + 1].sort((a, b) => a - b) : windows.filter((n) => n !== j + 1) })} />
                ${j + 1} · ${clock(v.minute)} ET</label>`)}
            </div>
            ${(screen(r) || r.agent === "rule") && r.test === "fresh_news" && html`<p class="small muted">请设置新闻回看分钟数。执行这一步时若没有新事件，本次机会直接跳过，不调用模型。</p>`}
          </section>`;
        })}
      <div class="row wrap between">
        <div class="row wrap day-buttons">
          <select class="input day-task" aria-label="新增任务" value=${kind} onChange=${(e) => choose(e.target.value)}>
            ${Object.entries(tasks).map(([k, [label]]) => html`<option key=${k} value=${k}>${label}</option>`)}
          </select>
          <button type="button" class="btn small" disabled=${s.steps.length >= 8 ||
            (kind === "confirm" && s.steps.some((v) => v.action === "confirm"))} onClick=${add}>＋ 添加步骤</button>
        </div>
        <span class="small muted">${s.steps.length} / 8</span>
      </div>
      ${s.steps.some((v) => v.when && v.when !== "always") && html`<p class="small muted">条件不符只跳过该步骤。每次都要判断时，请选“每次”。涨跌按观察窗内的实际价格变动计算。</p>`}
      ${s.steps.length > 0 && html`<p class="small muted">授权后复核仅可否决这笔计划。平仓复盘在成交后执行。这两类步骤按各自阶段运行。</p>`}
      ${s.steps.some((v) => v.agent === "decision") && data.decision !== "on" &&
        html`<a class="small" target="_blank" rel="noopener" href="#/models?use=intraday">请先在模型页启用日内决策模型</a>`}
    </div>
  <//>`;
}

function Settings({ s, change, first, defaults }) {
  const f = input(s, change);
  return html`<${Card} fold="intraday-risk" icon="settings" title="回测资金、风控与成本"
    summary=${[simulation(s), t`每日最多 ${s.daily_trades} 笔`].join(" · ")}>
    <div class="day-grid">
      ${f("capital", t("模拟本金（$）"), { min: 1, max: 1e8 })}
      ${f("ticket_usd", s.fund_one_share ? t("模拟单笔目标（$）") : t("单笔上限（$）"), { min: 1, max: 1e7 })}
      ${f("max_shares", t("每笔股数上限（0 为不限）"), { min: 0, max: 1000000, step: "1" })}
      <div class="row between wrap day-full">
        <label class="day-check"><input type="checkbox" checked=${!!s.fund_one_share}
          onChange=${(e) => change({ ...s, fund_one_share: e.target.checked })} />单笔目标不足一股时，在模拟本金和亏损预算内按一股回测</label>
        <button type="button" class="btn small" onClick=${() => change({ ...s, fund_one_share: true,
          capital: defaults.capital, ticket_usd: defaults.ticket_usd, daily_loss: defaults.daily_loss, max_shares: defaults.max_shares })}>恢复默认模拟资金</button>
      </div>
      ${f("daily_loss", t("日内亏损预算（$）"), { min: 1, max: 1e7 })}${f("daily_trades", t("每日最多成交笔数"), { min: 1, max: 10 })}
      ${f("delay", t("等待授权（分）"), { min: 1, max: 10 })}
      ${f("hold", t("持有上限（分）"), { min: 5, max: 60 })}
      ${f("stop_bp", t("止损（bp）"), { min: 5, max: 2000 })}${f("target_bp", t("止盈（bp）"), { min: 5, max: 5000 })}
      ${f("limit_bp", t("入场容差（bp）"), { min: 1, max: 300 })}${f("spread_bp", t("最大价差（bp）"), { min: 0.1, max: 100 })}
      ${f("slippage_bp", t("单边滑点（bp）"), { min: 0 })}${f("fee_bp", t("单边费用（bp）"), { min: 0 })}
    </div>
    <p class="small muted">100 bp 等于 1%。止盈和止损按限价计算。跳空、停牌或部分成交都可能造成超额亏损。实盘还会核对当前购买力。</p>
    ${s.news_minutes > 0 && html`<p class="small muted">只读取看板当时收到并记录标的的新闻，先按规则过滤噪音和复述。历史覆盖可能不连续，请检查有新闻的交易日数。</p>
      <p class="small">${first ? t`本机可还原的新闻从 ${dateTime(first)} 开始。区间更早时请关闭新闻或缩短日期。` : t("本机还没有带接收时间和当时标的的新闻，暂时只能回测行情。")}</p>`}
  <//>`;
}

function download(spec) {
  const payload = new Blob([JSON.stringify(spec, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(payload);
  link.download = `intraday-${spec.start}-${spec.end}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 5000);
}

function JsonEdit({ spec, onEdit, close }) {
  const [text, set] = useState(JSON.stringify(spec, null, 2));
  const [error, err] = useState("");
  const save = async () => {
    try {
      const draft = await api.post(`${base}/validate`, JSON.parse(text));
      onEdit(draft);
      close();
    } catch (e) { err(e instanceof SyntaxError ? t("无法解析 JSON") : problem(e)); }
  };
  return html`<${Modal} title="导入或复制模板" wide onClose=${close}><div class="stack">
    <div class="row wrap day-buttons">
      <label class="day-field"><span>从文件载入</span>
        <input type="file" accept=".json,application/json" onChange=${async (e) => {
          const f = e.target.files?.[0];
          if (!f) return;
          if (f.size > 1048576) return err(t("模板文件不能超过 1 MB。"));
          try { set(await f.text()); err(""); } catch { err(t("无法读取模板文件。")); }
        }} /></label>
      <button type="button" class="btn" onClick=${() => download(spec)}>下载当前草稿</button>
    </div>
    <textarea class="input day-code" aria-label="策略参数" spellcheck="false" rows="16" value=${text} onInput=${(e) => set(e.target.value)}></textarea>
    ${error && html`<div role="alert" class="down">${error}</div>`}
    <div class="row between wrap"><span class="small muted">仅替换草稿，不启动回测或盯盘。</span>
      <button type="button" class="btn primary" onClick=${save}>载入参数</button></div>
  </div><//>`;
}

const calls = (spec) => members(spec).reduce(([d, a], s) => [d + counts(s)[0], a + counts(s)[1]], [0, 0]);

function Launch({ spec, underway, error }) {
  const s = spec.strategy;
  const [decision, astra] = calls(spec);
  return html`<div class="stack day-run">
    ${spec.parallel ? html`<div class="stack tight small day-allocation">
      <b>${t`组合模拟本金 ${dollars(spec.pool_usd)}`}</b>
      ${members(spec).map((v, i) => html`<div key=${i} class="day-path">
        <b>${i+1} · ${v.name}</b><span>${simulation(v)} · ${t("日内亏损预算")} ${dollars(v.daily_loss)}</span>
        ${v.news_minutes > 0 && html`<${NewsScope} s=${v} />`}
      </div>`)}
    </div>` : html`<div class="day-path small"><b>${t("风险检查")}</b><span>${t("每日最多成交笔数")} · ${s.daily_trades}</span></div>
    <${Facts} items=${[[t("持有上限（分）"), Math.max(...s.signals.map((v) => v.hold || s.hold))],
      [t("日内亏损预算"), `$${num(s.daily_loss, 0)}`]]} />`}
    <div class="day-launch">
      <div class="stack tight"><b>${decision || astra ? t`最多 ${decision} 次决策模型 · ${astra} 次标准模型` : t("不调用模型")}</b>
        ${!spec.parallel && html`<span class="small muted">${simulation(s)} · ${t`等待 ${s.delay} 分钟`}</span>
        ${s.news_minutes > 0 && html`<${NewsScope} s=${s} />`}
        ${s.fund_one_share ? html`<span class="small muted">预算允许时至少按一股试算。</span>` :
          html`<span class="small muted">单笔上限不足一股时跳过，可在回测资金中调整。</span>`}
        ${s.max_shares > 0 && html`<span class="small muted">${t`每笔最多 ${s.max_shares} 股`}</span>`}`}
        <span class="small muted">实盘资金在应用时单独设置。</span></div>
      <button form="day-study" type="submit" class="btn primary" disabled=${underway}>${underway ? t("回测中") : spec.parallel ? t("启动组合回测") : t("启动回测")}</button>
      ${error && html`<div class="day-full down small" role="alert">${error}</div>`}
    </div>
  </div>`;
}

function Builder({ spec, data, change, start, replace, detailed, toggle, index, select }) {
  const rows = members(spec);
  const s = rows[index];
  const [json, setJson] = useState(false);
  const revise = (list, next = Math.max(0, list.indexOf(s))) => {
    select(next);
    change(compose(spec, list));
  };
  const set = (strategy) => revise(pair(rows, index, strategy), index);
  const append = (source) => {
    const name = `${source.name.slice(0, 50)} ${rows.length + 1}`;
    revise([...rows, { ...source, name }], rows.length);
    toggle(true);
  };
  const f = input(s, set);
  const range = input(spec, change);
  return html`<form id="day-study" class="stack day-builder" onSubmit=${(e) => { e.preventDefault(); start(); }}>
    <div class="day-members stack tight">
      <div class="row wrap between day-buttons">
        <b>${spec.parallel ? t("并行组合") : t("策略草稿")}</b>
        <div class="row wrap day-buttons">
          <button class="btn small ghost" type="button" disabled=${rows.length >= 8} onClick=${() => append(s)}>复制当前策略</button>
          <button class="btn small" type="button" disabled=${rows.length >= 8} onClick=${() => append(data.defaults)}>＋ 并行策略</button>
        </div>
      </div>
      ${spec.parallel && html`<div class="row wrap between">
        <div class="day-members-list">
          ${rows.map((v, i) => html`<button type="button" class="btn small" key=${i}
            aria-pressed=${i === index} onClick=${() => select(i)}>${i+1} · ${v.name || t("策略草稿")}</button>`)}
        </div>
        <${Shift} rows=${rows} i=${index} change=${(list) => revise(list)} needed />
      </div>
      <div class="row wrap day-pool">
        ${range("pool_usd", t("组合模拟本金（$）"), { min: 1, max: 1e8 })}
        <p class="small muted">各策略共用日期、成交模拟和本金。先到先占用，同一时刻按排列顺序处理。同股已占用或余额不足时跳过。</p>
      </div>`}
    </div>
    <${Card} title=${s.name || t("策略草稿")} icon="doc" sub=${engineName(s)}
      actions=${html`<div class="row wrap day-buttons">
        <button class="btn small" type="button" onClick=${() => setJson(true)}>导入或复制模板</button>
        <button class="btn small" type="button" aria-expanded=${detailed} onClick=${() => toggle(!detailed)}>
          ${detailed ? t("收起参数") : t("微调参数")}</button>
      </div>`}>
      ${!detailed && html`<div class="stack tight small">
        <b>${s.symbols.join(" · ")}</b>
        <span>${spec.start} — ${spec.end} · ${spec.execution === "quotes" ? t("报价复核") : t("分钟线估算")}</span>
        <${NewsChoice} s=${s} change=${set} />
        ${s.signals.map((r,i) => html`<div class="day-path" key=${i}>
          <b>${i + 1} · ${clock(r.minute)}${r.until ? " – " + clock(r.until) : ""} ET</b>
          <span>${ranks[r.rank]} · ${r.direction === "up" ? "↑" : r.direction === "down" ? "↓" : "↕"} ${r.threshold_bp} bp</span>
          ${r.news_pattern && html`<span>${t("标题关键词")} · ${r.news_pattern}</span>`}
          <span>${t`最多 ${r.hold || s.hold} 分钟`} · ${t("止损")} ${r.stop_bp || s.stop_bp} bp · ${t("止盈")} ${r.target_bp || s.target_bp} bp</span>
        </div>`)}
        ${s.steps.map((step, i) => step.conditions?.length ? html`<div>
          ${i + 1} · ${step.match === "any" ? t("满足任一") : t("全部满足")} · ${step.conditions.map((c) =>
            `${metrics[c.metric]} ${c.op === "gte" ? "≥" : "≤"} ${c.value}`).join(" / ")}
        </div>` : null)}
      </div>`}
      ${detailed && html`
      <div class="day-grid">
        ${f("name", t("策略名称"), { type: "text", extra: "day-strategy" })}${f("symbols", t("标的（逗号分隔）"), { type: "symbols", extra: "day-wide" })}
        ${range("start", t("开始日期"), { type: "date", max: spec.end })}${range("end", t("结束日期"), { type: "date", max: data.today })}
        ${range("execution", t("成交模拟"), { choices: { bars: t("分钟线 · 快速"), quotes: t("买卖报价 · 复核") } })}
      </div>
      <p class="small muted">${spec.execution === "quotes" ? t("用计划时刻附近的卖价入场、买价退出。盘中止盈止损按分钟线保守估计。") :
        t("按等待期后的开盘价估算，计入滑点和费用。真实买卖价差、排队和部分成交可能改变结果。")}</p>`}
    <//>
    ${detailed && html`<${Windows} s=${s} change=${set} signal=${data.signal} />
    <${Pipeline} data=${data} s=${s} change=${set} />
    <${Settings} s=${s} change=${set} first=${s.include_rtpr ? data.news_since_rtpr : data.news_since} defaults=${data.defaults} />`}
    ${s.steps.some((x) => x.agent !== "rule") && html`<${Card} title="用量上限" icon="layers"
      sub="每套策略单独限制回测用量。盯盘时按交易日累计，命中缓存不重复收费。">
      <div class="day-grid">
        ${f("decisions", t("决策模型调用次数"), { min: 0, max: 50000 })}${f("astras", t("标准模型调用次数"), { min: 0, max: 500 })}
        ${f("weighted_tokens", t("加权用量预算"), { min: 0 })}
      </div>
      <p class="small muted">标准模型按三倍预留。加权用量是保守估计，实际计费以服务商为准。触及任一上限即停止，不用廉价模型代替。</p>
      ${s.steps.some((x) => x.agent === "astra") && html`<a class="small" target="_blank" rel="noopener" href="#/models?group=tasks">到模型页选择标准模型。更换后须重新回测。</a>`}
    <//>`}
    ${json && html`<${JsonEdit} spec=${spec} onEdit=${replace} close=${() => setJson(false)} />`}
  </form>`;
}

function Curve({ days }) {
  const [index, set] = useState(null);
  if (!days.length) return null;
  let total = 0;
  const series = days.map((day) => total += day.pnl);
  const lo = Math.min(...series, 0), hi = Math.max(...series, 0);
  const x = (i) => 5 + i / Math.max(1, days.length - 1) * 590;
  const y = (v) => 12 + 112 * (hi - v) / (hi - lo || 1);
  const i = Math.min(index ?? days.length - 1, days.length - 1);
  const points = series.map((v, j) => `${x(j)},${y(v)}`).join(" ");
  const pick = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    set(Math.max(0, Math.round(((e.clientX - r.left) * 600 / r.width - 5) / 590 * (days.length - 1))));
  };
  return html`<div class="day-curve">
    <div class="row between wrap small"><b>累计净损益</b><div>${days[i].day} · <b class=${dot(series[i])}>${cash(series[i])}</b></div></div>
    <svg viewBox="0 0 600 138" role="img" aria-label="累计净损益" onPointerMove=${pick} onPointerDown=${pick}
      onPointerLeave=${() => set(null)}>
      <line x1="5" x2="595" y1=${y(0)} y2=${y(0)} stroke="var(--ink-subtle)" stroke-dasharray="4 5" />
      <polyline points=${points} stroke="var(--accent)" stroke-width="2" fill="none" vector-effect="non-scaling-stroke"/>
      <line x1=${x(i)} x2=${x(i)} y1="4" y2="135" stroke="var(--ink-subtle)" />
      <circle cx=${x(i)} cy=${y(series[i])} r="4" fill="var(--accent)" />
    </svg>
    <div class="row between small muted"><span>${days[0].day}</span><span>${days[days.length - 1].day}</span></div>
  </div>`;
}

function Trace({ rows = [], review = false }) {
  if (!rows.length) return null;
  return html`<div class="stack tight day-trace">${rows.map((x, i) => html`<div key=${i}>
    <b>${x.model || roles[x.agent]} · ${review && x.agent === "decision" ?
      ({ take: t("原信号值得再检验"), pass: t("原信号依据不足，先复查条件") }[x.action] || explain(x.action)) : explain(x.action)}</b>
    ${x.test && html`<span class="muted"> · ${(x.agent === "rule" ? tests : x.role === "filter" ? filterChecks : decisionChecks)[x.test]}</span>`}
    ${x.ms != null && html`<span class="muted"> · ${x.ms} ms</span>`}
    ${x.confidence != null && html`<span class="muted"> · ${t`置信度 ${num(x.confidence * 100, 1)}%`}</span>`}
    ${x.reason && html`<p>${x.reason}</p>`}
    ${x.next && html`<p><b>下次关注</b> · ${x.next}</p>`}
  </div>`)}</div>`;
}

function Evidence({ c }) {
  const p = c.signal, o = c.ticket;
  return html`<div class="stack tight small">
    <div>${clock(p.minute)} ET · ${t`过去 ${p.lookback} 分钟`} · ${num(p.move_bp)} bp · ${t`分钟均额 $${num(p.dollars, 0)}`}</div>
    ${p.news?.map((n, i) => html`<div class="muted" key=${i}>${n.headline}</div>`)}
    ${o && html`<div>${t`上限 ${o.shares} 股 · 限价 $${num(o.limit_price)} · 止盈 $${num(o.take_profit)} · 止损 $${num(o.stop_loss)} · ${o.hold} 分钟`}</div>`}
    ${c.funded_share && html`<div class="muted">一股超过模拟单笔目标，本次按一股试算。</div>`}
    ${c.exit_book?.first && html`<div class="muted">
      ${t`退出时首笔买盘 ${c.exit_book.first.bid_size} 股，随后首个足量买盘 ${c.exit_book.bid_size} 股。按两次较低买价扣滑点。`}
      <br />${c.exit_book.first.at} → ${c.exit_book.at}</div>`}
    <${Trace} rows=${c.decision?.trace} />
    ${c.final_vote && html`<b>授权后复核</b><${Trace} rows=${[c.final_vote]} />`}
    ${c.pnl != null && html`<div>${explain(c.reason)} · ${c.quantity} × $${num(c.buy, 4)} → $${num(c.sell, 4)}
      · ${t`估算费用 $${num(c.fees, 4)}`}</div>`}
    ${c.pnl != null && html`<div>${c.entry != null ? `${clock(c.entry)} → ${clock(c.exit)} ET` :
      `${c.bought_at ? dateTime(c.bought_at) : "—"} → ${c.sold_at ? dateTime(c.sold_at) : "—"}`}
      · ${t`成交回报 ${num(c.bp)} bp`}</div>`}
    ${c.pnl != null && html`<div class="muted">${c.reason === "stop" ?
      t("触发止损。下次先核对跳空、点差和信号是否仍成立。") : c.reason === "target" ?
      t("触发止盈。下次按同一风险额度验证，不因单笔盈利放大仓位。") : c.reason === "partial" ?
      t("只成交了部分仓位。下次核对报价量和撤单耗时。") : c.pnl < 0 ?
      t("到时退出后亏损。对照信号强度、确认耗时和双边费用后再决定是否重复。") :
      t("按时退出。下一次仍需核对信号、点差与可用额度。")}</div>`}
    ${c.review?.length > 0 && html`<b>平仓复盘</b><${Trace} rows=${c.review} review />`}
  </div>`;
}

function Pages({ offset, set, size, last }) {
  return html`<div class="row between">
    <button class="btn small" disabled=${offset <= 0} onClick=${() => set(Math.max(offset - size, 0))}>上一页</button>
    <span class="small muted">${t`第 ${1 + Math.floor(offset / size)} 页`}</span>
    <button class="btn small" disabled=${last} onClick=${() => set(offset + size)}>下一页</button>
  </div>`;
}

function Comparison({ study }) {
  const { rows = [], risk } = study.comparison || {};
  if (!rows.length) return null;
  return html`<${Card} title="同条件版本对比" icon="layers" sub="在最近 40 次回测中比较相同日期、行情、信号、仓位与成本下的不同编排。每种编排列一次。">
    <div class="stack">
      ${rows.map((r) => html`<a key=${r.id} class=${`day-compare${study.id === r.id ? " selected" : ""}`} href=${`#/intraday?run=${r.id}`}>
        <div class="stack tight"><b>${engineName(r)}</b><span class="small muted">${r.name}</span></div>
        <div><small>成交笔数</small><b>${r.trades}</b></div>
        <div><small>净损益</small><b class=${dot(r.metrics.net)}>${cash(r.metrics.net)}</b></div>
        <div><small>年化夏普</small><b>${num(r.metrics.sharpe)}</b></div>
        <div><small>末段夏普</small><b>${num(r.tail.sharpe)}</b></div>
      </a>`)}
      ${risk ? html`<div class="stack tight">
        <${Facts} items=${[
          [t("选中后落入后半名"), `${num(100 * risk.pbo, 1)}%`],
          [t("样本外夏普中位数"), num(risk.median_test)],
          [t("样本外不盈利"), `${num(100 * risk.nonpositive, 1)}%`],
        ]} />
        <div class="small muted">${t`将 ${risk.paths} 条不同收益曲线等分成 10 段，共 ${risk.splits} 种对半划分。每次取一半中夏普最高的版本，检查它在另一半的表现。`}</div>
        <p class="small muted">这是对这批版本的过拟合诊断。它无法覆盖未记录的试验，也不能替代未看过的未来数据。</p>
      </div>` : html`<p class="small muted">分段比较需要至少 4 条不同收益曲线、100 个交易日，每条至少 20 个非零损益日，且各分段组合的方差可计算。</p>`}
    </div>
  <//>`;
}

function ReplaySummary({ run }) {
  const { reads: r, elapsed_ms, counts: n = {} } = run.context;
  if (!r) return run.diagnostics?.legacy && run.context.processed ?
    html`<div class="small muted">此版未记录耗时和缓存命中数。重新回测时会复用已有行情，逐笔重算成交和收益。</div>` : null;
  const text = [
    elapsed_ms < 1000 ? t`用时 ${elapsed_ms} 毫秒` : t`用时 ${num(elapsed_ms / 1000, 1)} 秒`,
    r.minutes && t`分钟行情缓存 ${r.minute_hits || 0}/${r.minutes}`,
    r.quotes && t`买卖报价缓存 ${r.quote_hits || 0}/${r.quotes}`,
    r.depth && t`补查退出买盘 ${r.depth} 次，缓存命中 ${r.depth_hits || 0} 次`,
  ].filter(Boolean);
  return html`<div class="small muted">${text.join(" · ")}
    ${n.depth_fills > 0 && html`<div>${t`${n.depth_fills} 笔退出在首个足量买盘出现时计价，按首笔与足量买盘中较低的价格扣滑点。`}</div>`}
  </div>`;
}

function Incomplete({ run, locate }) {
  const { error, counts: n = {} } = run.context;
  const d = run.diagnostics;
  const thin = d?.legacy && error === "gap" && d.short_bids > 0 && d.short_bids === n.gap;
  if (!error && !run.context.metrics) return null;
  return html`<div role="alert" class="note stack tight">
    ${thin ? html`<b>${t`旧版仅检查首笔买价，${d.short_bids} 笔退出时买盘挂量不足。`}</b>` :
      error && html`<b>${explain(error)}</b>`}
    ${d?.examples.map((v, i) => html`<div key=${i} class="row wrap between small">
      <span>${v.day} · ${v.symbol} · ${t`需卖 ${v.shares} 股，买盘 ${v.available} 股`}</span>
      <button type="button" class="btn small" onClick=${() => locate(v.day)}>查看当日明细</button>
    </div>`)}
    ${run.context.metrics && html`<span>仅列已计价的成交供排查。结果不完整，不显示夏普，不能比较或应用。</span>`}
  </div>`;
}

function MemberResults({ run, tracks, openTrack }) {
  const spec = run.spec, info = run.context;
  return html`<div class="stack day-contributions">
    ${spec.parallel && html`<${Facts} items=${[
      [t("模拟持仓成本峰值"), dollars(info.peak_invested)], [t("峰值预留"), dollars(info.peak_reserved || 0)],
      [stateName.symbol_taken, info.counts?.symbol_taken || 0],
      [stateName.pool_limit, info.counts?.pool_limit || 0],
    ]} />
    <p class="small muted">按观察顺序预留限价买入金额，退出后释放。各策略损益已计入同股和资金冲突，单独运行时结果可能不同。</p>`}
    ${members(spec).map((v, i) => {
      const result = info.members?.[i];
      const current = tracks.find((r) => r.run_id === run.id && r.member === i);
      return html`<div class="day-member-result stack tight" key=${i}>
        <div class="row between wrap"><b>${i + 1} · ${v.name}</b>
          ${result && html`<span>${t("成交笔数")} ${result.trades} · <b class=${dot(result.metrics.net)}>${cash(result.metrics.net)}</b></span>`}
        </div>
        <div class="small muted">${v.symbols.join(" · ")} · ${engineName(v)} · ${simulation(v)}</div>
        ${result && html`<div class="small muted">${[`${t("年化夏普")} ${num(result.metrics.sharpe)}`,
          `${t("最大回撤")} ${num(result.metrics.drawdown_pct)}%`, t`模拟本金 ${dollars(v.capital)}`].join(" · ")}</div>`}
        ${result?.conflicts && (result.conflicts.symbol_taken || result.conflicts.pool_limit) && html`<div class="small muted">
          ${t`因同股已占用跳过 ${result.conflicts.symbol_taken || 0} 次，因组合余额不足跳过 ${result.conflicts.pool_limit || 0} 次。`}</div>`}
        ${v.news_minutes > 0 && html`<${NewsScope} s=${v} />`}
        ${info.source === "alpaca" && html`<div class="row wrap day-buttons">
          ${current && html`<${Chip} icon="check">${current.automatic ? t("已单独授权") : t("逐笔确认")}<//>`}
          <button type="button" class="btn small" onClick=${() => openTrack(run, i, false)}>
            ${current ? t("设置逐笔确认") : t("加入并行盯盘")}</button>
          ${v.steps.every((r) => r.agent === "rule") && html`<button type="button" class="btn small"
            onClick=${() => openTrack(run, i, true)}>单独授权自动交易</button>`}
        </div>`}
      </div>`;
    })}
    ${info.source === "alpaca" && html`<p class="small muted">每套单独确认。交易时共享账户购买力，按盯盘优先级处理同股机会。组合模拟本金和顺序仅用于回测。</p>`}
  </div>`;
}

function Report({ id, onEdit, onFunding, active, retry, underway, refresh, tracks, openTrack, append }) {
  const [offset, setOffset] = useState(0);
  const [all, setAll] = useState(false);
  const [selected, select] = useState("");
  const { data: run, error, reload } = useAsync(() => api.get(`${url(id)}?offset=${offset}&limit=25`), [id, offset]);
  const running = run?.state === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(reload, 2600);
    return () => clearInterval(timer);
  }, [running, reload]);
  useEffect(() => { if (run && !running) refresh(); }, [run?.state]);
  useEffect(() => {
    if (!selected || !run?.days.some((d) => d.day === selected)) return;
    const detail = document.querySelector(".day-detail[data-issue='" + selected + "']");
    if (detail) {
      detail.open = true;
      detail.scrollIntoView({ block: "center" });
      select("");
    }
  }, [selected, run]);
  if (error) return html`<div class="note">${problem(error)}</div>`;
  if (!run) return html`<span class="spinner"></span>`;
  const spec = run.spec, s = spec.strategy;
  const list = members(spec);
  const enrolled = tracks.some((r) => r.run_id === id);
  const { metrics: m, tail, usage, counts: n = {}, source, processed, total, policy } = run.context;
  const rows = run.days.flatMap((d) => d.context.events.filter((x) => all || x.state === "closed").map((e) => [d.day, e]));
  const stop = () => api.post(`${url(id)}/stop`).then(reload).catch(failed);
  const locate = (day) => {
    const index = run.curve.findIndex((d) => d.day === day);
    if (index < 0) return;
    setAll(true); setOffset(Math.floor(index / 25) * 25); select(day);
  };
  const update = () => openAssistant({ text: t`【日内回测】请查看回测 ${id}，分析得失并拟一份可调整的后续回测。保留独立验证期，说明新增模型开支。` });
  return html`<div class="stack">
    <${Card} title=${names(spec)} icon="doc" sub=${`${spec.start} — ${spec.end} · ${spec.parallel ? t("并行组合") : engineName(s)}`}
      actions=${html`<${Chip} outline=${run.state !== "complete"}>${explain(run.state)}<//>`}>
      <div class="stack">
        <div class="row between wrap small"><span>${source === "demo" ? t("模拟行情") : "Alpaca SIP"} · ${spec.execution === "quotes" ? t("报价复核") : t("分钟线估算")}</span>
          <span>${processed} / ${total || "—"} ${t("交易日")}</span></div>
        ${running && html`<progress aria-label="回测进度" max=${total || 1} value=${processed}></progress>`}
        ${spec.parallel ? html`<b>${t`组合模拟本金 ${dollars(spec.pool_usd)}`}</b>` : html`<div class="small">${t`模拟本金 ${dollars(s.capital)}`} · ${simulation(s)}${s.fund_one_share && t(" · 预算允许时至少一股")}</div>
        ${s.news_minutes > 0 && html`<${NewsScope} s=${s} />`}`}
        <${ReplaySummary} run=${run} />
        ${!running && run.state !== "complete" && html`<${Incomplete} run=${run} locate=${locate} />`}
        ${run.state === "complete" && m && html`<${Facts} items=${[
          [t("净损益"), cash(m.net), dot(m.net)], [t("年化夏普"), num(m.sharpe)], [t("最大回撤"), `${num(m.drawdown_pct)}%`],
          [t("成交笔数"), n.closed || 0], [t("胜率"), n.closed ? `${num(100 * (n.wins || 0) / n.closed, 1)}%` : "—"],
          [t("末段夏普"), num(tail?.sharpe)],
        ]} />`}
        <${Curve} days=${run.curve} />
        ${run.state === "complete" && (spec.parallel || enrolled) && html`<${MemberResults}
          run=${run} tracks=${tracks} openTrack=${openTrack} />`}
        ${run.state === "complete" && m && html`<div class="stack tight small">
          ${run.context.interval && html`<span>
            ${t`夏普 95% 区间 ${num(run.context.interval[0])} 至 ${num(run.context.interval[1])}`}
            · 按连续 20 个交易日整段重抽 2,000 次，未校正挑选策略的偏差。</span>`}
          ${!(m.sharpe >= 2) ? html`<div class="note">全段夏普未达到 2，应用前建议检查成本和稳定性。</div>` :
            !(tail?.sharpe >= 2) ? html`<div class="note">最后 20% 交易日的夏普未达到 2，需验证近期表现。</div>` : null}
          ${m.days < 100 && html`<div class="note">不足 100 个交易日，年化结果可能受少数成交影响。</div>`}
          ${m.days >= 100 && n.closed > 0 && m.active < 20 && html`<div class="note">非零损益日不足 20 天，少量交易就可能大幅改变夏普。</div>`}
          ${!n.closed && html`<div class="note">没有成交，尚不能用这段结果判断策略是否有效。</div>`}
        </div>`}
        <p class="small muted">按固定本金、零现金收益和全部交易日日损益计算，按 252 日年化。末段取最后 20% 交易日，重复调参会污染这段检验。</p>
        <div class="row wrap day-buttons">
          ${running ? html`<button class="btn" onClick=${stop}>停止回测</button>` :
            run.state === "complete" ? !spec.parallel && !enrolled && html`<button type="button" class="btn primary"
              onClick=${() => onFunding(active?.id === id ? active : run)}>${active?.id === id ? t("调整实盘资金") : t("应用并盯盘")}</button>` :
            html`<button type="button" class="btn primary" disabled=${underway} onClick=${() => retry(spec)}>按原参数重新回测</button>`}
          ${!enrolled && mayAutomate(run) && html`<button type="button" class="btn" onClick=${() => onFunding(active?.id === id ? active : run, true)}>设置自动交易</button>`}
          ${!spec.parallel && !enrolled && active?.id !== id && run.state === "complete" && source === "alpaca" &&
            html`<button class="btn" type="button" onClick=${() => openTrack(run, 0, false)}>加入并行盯盘</button>`}
          ${append && html`<button type="button" class="btn" onClick=${() => append(spec)}>加入当前组合</button>`}
          <button type="button" class="btn" onClick=${() => onEdit(spec)}>调整参数</button>
          <button type="button" class="btn" onClick=${update}>请助理分析</button>
          <button type="button" class="btn" onClick=${() => download(spec)}>下载策略模板</button>
        </div>
        ${run.state === "complete" && !spec.parallel && s.steps.some((v) => v.agent !== "rule") && html`<p class="small">
          ${t`应用后每天最多 ${counts(s)[0]} 次决策模型、${counts(s)[1]} 次标准模型，共用 ${num(s.weighted_tokens, 0)} 加权预算。`}</p>`}
        ${run.state === "complete" && html`<p class="small muted">实盘资金可单独调整，无需重新回测。普通盯盘逐笔确认，纯规则可另行授权自动交易。回测不保证未来收益。</p>`}
        ${!running && run.state !== "complete" && html`<p class="small muted">重新回测会生成新报告，保留原记录和当前盯盘策略。</p>
          ${calls(spec).some(Boolean) && html`<div class="small">${t`最多 ${calls(spec)[0]} 次决策模型 · ${calls(spec)[1]} 次标准模型`}</div>`}`}
      </div>
    <//>
    <${Comparison} study=${run} />
    ${run.state === "complete" && run.context.years && html`<${Card} title="年度与窗口损益" icon="clock" fold="intraday-years"
      summary=${t`${m.days} 个交易日 · ${m.active} 个非零损益日`}>
      <div class="stack">
        <div class="day-returns small">
          <b>年份</b><b>交易日</b><b>净损益</b><b>年化夏普</b>
          ${Object.entries(run.context.years).map(([year, v]) => html`<span>${year}</span><span>${v.days}</span>
            <b class=${dot(v.net)}>${cash(v.net)}</b><span>${v.days >= 60 ? num(v.sharpe) : "—"}</span>`)}
        </div>
        <div class="day-returns small">
          <b>窗口</b><b>成交笔数</b><b>净损益</b><b>胜率</b>
          ${run.context.windows.map((v, i) => html`<span>${v.member == null ? i + 1 : `${v.member + 1}.${v.slot + 1}`} · ${clock(list[v.member ?? 0].signals[v.slot ?? i].minute)}</span><span>${v.trades}</span>
            <b class=${dot(v.net)}>${cash(v.net)}</b><span>${v.trades ? `${num(v.wins * 100 / v.trades, 1)}%` : "—"}</span>`)}
        </div>
        <p class="small muted">按自然年拆分。少于 60 个交易日的年份不显示夏普。窗口按首次观察时间列出，只统计实际模拟成交。</p>
      </div>
    <//>`}
    <${Card} title="数据与用量" fold="intraday-audit" icon="layers"
      summary=${[t`候选 ${n.signals || 0} 次 · 决策模型 ${usage.decision} 次 · 标准模型 ${usage.astra} 次`,
        usage.hits ? t`复用 ${usage.hits} 次` : ""].filter(Boolean).join(" · ")}>
      <${Facts} items=${[
        [t("候选"), n.signals || 0], [t("未通过筛选"), (n.abstain || 0) + (n.veto || 0)], [t("未成交"), (n.miss || 0) + (n.no_ask || 0) + (n.thin || 0)],
        [t("分钟覆盖率"), n.expected ? `${num(n.observed * 100 / n.expected)}%` : "—"], [t("有新闻记录的天数"), n.news_days || 0],
        [t("退出未能计价"), (n.gap || 0) + (n.exit_thin || 0)], [t("无有效卖价"), n.no_ask || 0], [t("延迟取得买价"), n.late_bid || 0], [t("缓存命中"), usage.hits],
        [t("超出目标按一股试算"), n.funded_share || 0],
        ...Object.entries(run.diagnostics?.sizes || {}).filter(([, count]) => count).map(([why, count]) => [explain(why), count]),
        [t("决策模型"), usage.decision], [t("标准模型"), usage.astra], [t("回执用量"), num(usage.tokens, 0)],
        [t("加权预留"), num(usage.weighted, 0)], [t("调用失败"), usage.errors], [t("用量未回报"), usage.unknown_tokens],
      ]} />
      <p class="small muted">${[...new Set(list.flatMap((v) => v.symbols))].join(" · ")}<br />${[policy.version, policy.decision, policy.astra].filter(Boolean).join(" · ")}</p>
      <details class="day-details"><summary>完整参数与运行指纹</summary><pre>${JSON.stringify({ ...spec, fingerprint: run.context.fingerprint, digest: run.context.digest, tape: run.context.tape }, null, 2)}</pre></details>
    <//>
    <${Card} title="回测明细" sub="每页 25 个交易日。点击一笔查看证据、决定和成交。"
      actions=${html`<label class="day-check small"><input type="checkbox" checked=${all} onChange=${(e) => setAll(e.target.checked)} />显示未成交</label>`}>
      <div class="stack">
        ${run.state === "complete" && html`<div><a class="btn small" download href=${`/api${url(id)}/fills.csv`}>下载全部模拟成交 CSV</a></div>`}
        ${rows.map(([day, c], i) => html`<details class="day-detail" key=${`${day}-${i}`}
          data-issue=${["gap", "exit_thin"].includes(c.state) ? day : null}>
          <summary><span>${day} · ${c.member != null && `${c.member + 1} · ${list[c.member].name} · `}<b>${c.signal.symbol}</b> · ${clock(c.signal.minute)}</span>
          <b class=${dot(c.pnl)}>${c.pnl == null ? explain(c.explanation || c.state) : cash(c.pnl)}</b></summary>
          ${["gap", "exit_thin"].includes(c.state) && c.exit_book?.bid && html`<div class="small">${t`需卖 ${c.ticket.shares} 股，买盘 ${c.exit_book.bid_size || 0} 股`}</div>`}
          <${Evidence} c=${c} /></details>`)}
        ${!rows.length && html`<p class="small muted">本页没有匹配的机会。</p>`}
        ${all && run.days.some((d) => d.context.omitted) && html`<p class="small muted">高频扫描每天只保留前 50 次机会和全部成交，汇总包含所有机会。</p>`}
        <${Pages} offset=${offset} set=${setOffset} size=${25} last=${processed <= offset + 25} />
      </div>
    <//>
  </div>`;
}

function Ticket({ row, data, onClose, refresh, now }) {
  const [preview, show] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, err] = useState("");
  const c = row.context;
  const [shares, size] = useState(1);
  const seconds = Math.max(0, c.due - now);
  const can = data.desk.standing && c.source === "alpaca";
  const action = async (kind, values) => {
    setBusy(true); err("");
    try {
      const result = await api.post(trade(row.id, kind), values);
      if (kind === "confirmation") show(result);
      else { onClose(); refresh(); }
    } catch (e) { err(explain(e.message)); show(null); refresh(); }
    finally { setBusy(false); }
  };
  const valid = Number.isInteger(shares) && shares >= 1 && shares <= c.ticket.shares;
  const strategy = row.context.track ? data.tracks?.find((v) => v.key === row.context.track)?.strategy : data.active?.spec.strategy;
  const veto = strategy?.steps.find((v) => v.action === "confirm");
  return html`<${Modal} title=${t`日内机会 · ${row.symbol}`} onClose=${onClose}>
    <div class="stack day-ticket">
      <div class="row between wrap"><b>${et(c.due)} → ${et(c.until)} ET</b><${Chip} icon="clock">${t`还剩 ${seconds} 秒`}<//></div>
      <${Evidence} c=${preview ? { ...c, ticket: preview.ticket } : c} />
      ${!can && html`<div class="note">${data.desk.reason || t("需要 Alpaca SIP 行情、券商账户和预授权权限。")}</div>`}
      ${!preview ? html`<${Field} label="本次股数（仅可下调）" min=${1} max=${c.ticket.shares} value=${shares} change=${size} step="1" />` :
        html`<div class="day-order stack tight">
          <b>${preview.paper ? t("模拟账户") : t("真实账户")} · …${preview.account} · ${t`最多 $${num(preview.notional)}`}</b>
          <p>${preview.summary}</p>
          <p>${t`当下购买力 $${num(preview.buying_power)} · 预留 $${num(preview.reserve)} · 按止损价估算风险 $${num(preview.risk)}，实际损失可能更高。`}</p>
          <p>${t`原有 ${preview.baseline} 股、${preview.resting} 笔同股挂单。只按这笔成交数量退出。券商可能按原持仓批次记账。`}</p>
          <p>${t`仅在计划时间后 ${preview.grace} 秒内允许提交一次限价买单。${preview.cancel_after} 秒未成交即请求撤单，部分成交时立即撤余量。`}</p>
          <p>整笔成交后由券商挂止盈和止损。到时或部分成交时，确认原单及保护单都已结束后，按市价卖出日内剩余股数。撤单和市价成交之间可能出现亏损。</p>
          <p>失去前台连接会暂停新入场，已提交交易的退出继续执行。成交、保护或账户无法核实时须立即人工接管。</p>
          ${veto && html`<p>决策模型可按已配置的复核条件否决入场，不能修改本次授权。</p>`}
          ${preview.cautions.map((v, i) => html`<p key=${i} class="note">${v}</p>`)}
        </div>`}
      ${error && html`<div class="down small" role="alert">${error}</div>`}
      <div class="row between wrap day-buttons">
        <button type="button" class="btn" disabled=${busy} onClick=${() => action("decline")}>放弃本次</button>
        ${preview && html`<button type="button" class="btn" disabled=${busy} onClick=${() => show(null)}>修改股数</button>`}
        ${preview ? html`<button type="button" class="btn primary" disabled=${busy || !can || !seconds}
          onClick=${() => action("authorise", { confirmation: preview.confirmation, confirmed: true })}>
          ${preview.paper ? t("确认整笔模拟计划") : t("确认整笔真实交易计划")}</button>` :
          html`<button type="button" class="btn primary" disabled=${busy || !can || !valid || !seconds}
            onClick=${() => action("confirmation", { shares })}>核对完整计划</button>`}
      </div>
    </div>
  <//>`;
}

function Current({ row, refresh }) {
  const [waiting, wait] = useState(false);
  const act = async (verb) => {
    if (verb === "takeover" && !confirm(t("已在券商核对持仓、订单和保护单，确认自行接管？此操作仅停止本计划跟踪并暂停盯盘，不会撤单或平仓。"))) return;
    wait(true);
    try { await api.post(trade(row.id, verb), verb === "takeover" ? { confirmed: true } : {}); refresh(); }
    catch (err) { failed(err); } finally { wait(false); }
  };
  return html`<${Card} class="day-current" title=${[row.context.name, row.symbol, explain(row.state)].filter(Boolean).join(" · ")} icon="clock"
    sub=${`${row.day} · ${et(row.context.due)} → ${et(row.context.until)} ET`}
    actions=${row.state === "armed" && html`<button class="btn" disabled=${waiting} onClick=${() => act("decline")}>撤回入场授权</button>`}>
    ${row.state === "blocked" && html`<div class="note" role="alert"><div class="stack tight">
      <b>自动操作已暂停，请立即到券商接管。</b>
      <div>${row.receipt_summary || t("正在核对原单回执，请勿重复下单。")}</div>
      ${row.awaiting_receipt && html`<div class="small">系统仍在追踪同股未决订单。请先在券商接管，回执核实后再在此登记。</div>`}
      ${row.context.problem && html`<div class="small">${row.context.problem}</div>`}
    </div></div>
    <div class="day-takeover"><button class="btn" disabled=${waiting || row.awaiting_receipt} onClick=${() => act("takeover")}>我已核实并接管</button></div>`}
    <${Evidence} c=${row.context} />
  <//>`;
}

function Mandate({ preview }) {
  const s = preview.strategy, f = preview.funding;
  const directions = { up: t("上涨"), down: t("下跌"), either: t("任一方向") };
  return html`<div class="stack day-funding day-mandate">
    <div class="note" role="alert">
      <div class="stack tight"><strong>${preview.paper ? t("模拟账户") : t("真实账户")} · Alpaca · …${preview.account}</strong>
      ${preview.automatic === false ? html`<p>只在交易台位于前台时盯盘。每次下单前都要由你确认完整计划。</p>` :
        html`<p>确认后每天按以下规则自动下单，无需逐笔批准。关闭网页或服务重启后仍生效，直至暂停或授权条件改变。</p>`}
      ${preview.track && html`<p>仅确认这一套策略。与其他策略共享购买力，账户留存取最高值。同一标的只允许一套策略持有。暂停后继续核对已发出的订单。</p>`}
      </div>
    </div>
    <div class="stack tight"><b>${s.name}</b><span class="small muted">${s.symbols.join(" · ")} · ${preview.terms}</span></div>
    <${Facts} items=${[[t("实盘单笔上限"), dollars(f.ticket_usd)], [t("每笔股数上限"), f.max_shares || t("不限")],
      [t("每日最多成交笔数"), s.daily_trades], [t("日内亏损预算"), dollars(f.daily_loss)],
      [t("实盘预留"), dollars(f.reserve_usd)], [t("入场延迟（分）"), s.delay]]} />
    <div class="small">按以上限额取最大整股数。亏损预算只限制新入场，实际亏损可能更高。</div>
    ${s.signals.map((r, i) => html`<div key=${i} class="stack tight small">
      <b>${i + 1} · ${clock(r.minute)}${r.until ? ` – ${clock(r.until)}` : ""} ET · ${directions[r.direction]} ${r.threshold_bp} bp · ${ranks[r.rank]}</b>
      ${r.until > r.minute && html`<span>${t`每 ${r.interval} 分钟检查一次`}</span>`}
      ${r.symbols?.length > 0 && html`<span>${r.symbols.join(" · ")}</span>`}
      <span>${qualifiers[r.confirm]} · ${t`回看 ${r.lookback} 分钟，成交额至少 ${dollars(r.min_dollars)}`}</span>
      ${r.require_news && html`<span>需要新闻</span>`}
      ${r.news_pattern && html`<span>${t("标题关键词")} · ${r.news_pattern}</span>`}
      <span>${t`止损 ${r.stop_bp || s.stop_bp} bp，止盈 ${r.target_bp || s.target_bp} bp，最多持有 ${r.hold || s.hold} 分钟。`}</span>
    </div>`)}
    <${NewsScope} s=${s} />
    ${s.steps.map((r, i) => html`<div class="small stack tight" key=${i}>
      <b>${i + 1} · ${r.windows?.length ? t`窗口 ${r.windows.join(", ")}` : t("适用于全部窗口")} · ${conditionName(r.when)} · ${roles[r.agent]} · ${jobs[r.action]} · ${r.agent === "rule" ? tests[r.test] : screen(r) ? (r.action === "filter" ? filterChecks : decisionChecks)[r.test] : ""}</b>
      ${r.focus && html`<span>${r.focus}</span>`}
      ${r.conditions?.length > 0 && html`<span>${r.match === "any" ? t("满足任一") : t("全部满足")} ·
        ${r.conditions.map((c) => `${metrics[c.metric]} ${c.op === "gte" ? "≥" : "≤"} ${c.value}`).join(" / ")}</span>`}
    </div>`)}
    <div class="small">${t`限价买入容差 ${s.limit_bp} bp，最大价差 ${s.spread_bp} bp。只做常规时段多头。`}</div>
    <div class="small">${t`晚于计划入场时间超过 ${preview.grace} 秒就跳过。到入场时间后 ${preview.cancel_after} 秒申请撤销未成交部分。`}</div>
    <div class="small">全部成交后由券商启用当日止盈止损。部分成交或到时退出时，先核实撤单，再按市价卖出本笔剩余股数。断网、跳空或拒单可能导致超额亏损或无法及时退出，异常时需人工接管。</div>
  </div>`;
}

function LiveFunding({ target, data, close, saved, dataChanged }) {
  const { run, previous, track, member } = target;
  const [automate, setMode] = useState(target.automate);
  const [proposal, propose] = useState(target.proposal);
  const [instruction, write] = useState("");
  const current = data.tracks?.find((v) => v.key === track);
  const endpoint = `${url(run.id)}/members/${member}`;
  const blocked = track ? data.positions?.some((r) => r.context.track === track) : data.busy;
  const recurring = track ? current?.automatic : data.automation;
  const [typed, type] = useState("");
  const [password, unlock] = useState("");
  const [preview, setPreview] = useState(null);
  const [checked, confirm] = useState(false);
  const incomplete = proposal?.partial && !checked;
  const s = run.spec.strategy;
  const editing = track ? !!target.revision : run.id === previous?.id;
  const [funding, setFunding] = useState(() => {
    const saved = run.funding || (editing ? s : null);
    return {
      ticket_usd: saved?.ticket_usd ?? null,
      max_shares: automate && !(editing && recurring)
        ? (saved?.max_shares || 1) : saved?.max_shares ?? s.max_shares ?? 0,
      daily_loss: saved?.daily_loss ?? Math.min(50, s.daily_loss),
      reserve_usd: saved?.reserve_usd ?? Math.max(s.reserve_usd || 0, previous ? liveLimits(previous).reserve_usd : 0),
      ...proposal?.changes,
    };
  });
  const [pending, wait] = useState(false);
  const [error, err] = useState("");
  const f = input(funding, setFunding);
  const prefill = () => {
    const text = instruction.trim();
    const draft = watchChanges(text, true);
    if (!draft) return;
    setFunding({ ...funding, ...draft.changes });
    propose(draft); confirm(false); err(""); write("");
  };
  const mark = (key) => proposal && Object.hasOwn(proposal.changes, key) &&
    (editing ? t`本页预填，原值 ${liveLimits(run)[key] ?? "—"}` : t("本页预填"));
  const stale = track ? target.revision !== (current?.revision || 0) || run.id === data.active?.id : previous?.id !== data.active?.id || previous?.funding_revision !== data.active?.funding_revision;
  const issue = stale ? issues.funding_changed : blocked ? issues.funding_busy : error;
  const save = async (e) => {
    e.preventDefault();
    if (pending || stale || blocked || preview || incomplete || instruction.trim()) return;
    wait(true); err("");
    try {
      if (track) {
        type(""); unlock("");
        setPreview(await api.post(`${endpoint}/preview`, { funding, revision: target.revision, automatic: automate }));
        return;
      }
      if (automate) {
        setPreview(await api.post(`${url(run.id)}/automation/preview`, {
          funding, funding_revision: run.funding_revision || 0, expected_watch: previous?.id || "",
          expected_revision: previous?.funding_revision || 0,
        }));
        return;
      }
      await api.post(`${url(run.id)}/activate`, {
        confirmed: true, funding, funding_revision: run.funding_revision || 0, expected_watch: previous?.id || "",
      });
      saved();
    } catch (e) {
      err(e.status === 422 ? t("请检查实盘金额、股数和每日亏损预算。") : problem(e));
    } finally { wait(false); }
  };
  const authorise = async () => {
    if (!preview || pending || stale || blocked || (track && (!password || typed !== preview.answer))) return;
    wait(true); err("");
    try {
      if (track) {
        await api.post(`${endpoint}/authorise`, { confirmation: preview.confirmation, confirmed: true, answer: typed, password });
      } else await api.post(`${url(run.id)}/automation`, { confirmation: preview.confirmation, confirmed: true });
      saved();
    } catch (e) {
      setPreview(null);
      err(e.message === "preview" ? t("授权预览已过期，请重新核对。") : problem(e)); dataChanged();
    } finally { wait(false); }
  };
  if (preview) return html`<${Modal} key="review" title=${automate ? t("核对后台自动交易") : t("核对并行盯盘")} onClose=${() => !pending && close()}>
    <div class="stack day-funding">
      <${Mandate} preview=${preview} />
      ${track && html`<label class="day-field">
        <span>${t("请逐字输入")} <code>${preview.answer}</code></span>
        <input class="input" autocomplete="off" spellcheck="false" value=${typed} onInput=${(e) => type(e.target.value)} />
      </label><label class="day-field">
        <span>再次输入看板密码</span>
        <input type="password" class="input" autocomplete="current-password" value=${password} onInput=${(e) => unlock(e.target.value)} />
      </label>`}
      ${issue && html`<div class="note" role="alert">${issue}</div>`}
      <div class="row wrap between day-buttons">
        <button type="button" class="btn" disabled=${pending} onClick=${() => setPreview(null)}>返回修改</button>
        <button type="button" class="btn primary" disabled=${pending || stale || !!blocked || !!(track && (!password || typed !== preview.answer))} onClick=${authorise}>
          ${!automate ? t("确认逐笔盯盘") : preview.paper ? t("确认授权模拟账户自动交易") : t("确认授权真实账户自动交易")}</button>
      </div>
    </div>
  <//>`;
  return html`<${Modal} key="limits" title=${track ? t("并行策略限额") : automate ? t("设置自动交易") : editing ? t("调整实盘资金") : t("设置实盘资金并应用")} onClose=${() => !pending && close()}>
    <form class="stack day-funding" onSubmit=${save}>
      <div class="stack tight">
        <b>${s.name}</b>
        <span class="small muted">${run.spec.start} — ${run.spec.end} · ${simulation(s)} · ${engineName(s)}</span>
        <${NewsScope} s=${s} />
        ${previous && !editing && html`<div class="note small">${t`将替换正在盯盘的“${previous.spec.strategy.name}”，当前实盘单笔上限 ${dollars(liveLimits(previous).ticket_usd)}。`}</div>`}
      </div>
      ${track && s.steps.every((r) => r.agent === "rule") && html`<label class="day-check">
        <input type="checkbox" checked=${automate} disabled=${pending} onChange=${(e) => {
          const recurring = e.target.checked;
          setMode(recurring);
          if (recurring && !current?.automatic && funding.max_shares === 0)
            setFunding({ ...funding, max_shares: 1 });
        }} />单独授权自动交易</label>`}
      ${proposal && html`<div class="stack tight">
        ${Object.keys(proposal.changes).length > 0 && html`<div class="small muted">已在本页预填标记的项目，请核对。其他额度沿用原值。</div>`}
        ${proposal.partial && html`<div class="note stack tight" role="alert">
          ${proposal.total && html`<span>此盯盘没有总资金上限。总额未填入单笔上限或账户留存。</span>`}
          <span>部分要求未填入。请核对单位、上限及重复项，必要时手动修改。</span>
        </div>`}
      </div>`}
      <div class="day-grid">
        ${f("ticket_usd", t("实盘单笔上限（$）"), { min: 1, max: 1e7, placeholder: t("输入金额"), hint: mark("ticket_usd") })}
        ${f("max_shares", t("每笔股数上限（0 为不限）"), { min: 0, max: 1000000, step: "1", hint: mark("max_shares") })}
        ${f("daily_loss", t("日内亏损预算（$）"), { min: 1, max: 1e7, hint: mark("daily_loss") })}
        ${f("reserve_usd", t("实盘保留购买力（$）"), { min: 0, max: 1e9, hint: mark("reserve_usd") })}
      </div>
      <div class="day-prefill">
        <input type="text" class="input" aria-label="用一句话填写额度" value=${instruction} autocomplete="off"
          placeholder=${t("每笔 500 美元，每笔 2 股，每日亏损 40 美元")}
          onInput=${(e) => write(e.target.value)}
          onKeyDown=${(e) => { if (!e.isComposing && e.key === "Enter") { e.preventDefault(); prefill(); } }} />
        <button class="btn small" type="button" disabled=${pending || !instruction.trim()} onClick=${prefill}>本页预填</button>
      </div>
      <div class="small muted">只影响后续机会，未确认的旧建议会失效。原报告保持不变，无需重跑。实盘只买整股，不超单笔上限，成交和收益可能与回测不同。</div>
      ${automate ? html`<div class="note small">仅适用于这次纯规则回测。核对后还须亲自授权，之后可关闭网页。股数填 0 时按金额和风险上限取最大整股数。</div>` :
        recurring ? html`<div class="note small">保存将停止原策略的自动交易，切换为前台逐笔确认。</div>` :
        html`<div class="small">保存不会下单。每次仍须确认完整计划。</div>`}
      ${proposal?.partial && html`<label class="day-check"><input type="checkbox" checked=${checked}
        onChange=${(e) => confirm(e.target.checked)} />我已核对，只使用表单中的额度</label>`}
      ${issue && html`<div class="note" role="alert">${issue}</div>`}
      <div class="row wrap between day-buttons">
        <button type="button" class="btn" onClick=${close} disabled=${pending}>取消</button>
        <button type="submit" class="btn primary" disabled=${pending || stale || !!blocked || incomplete || !!instruction.trim()}>
          ${automate ? t("核对自动交易条件") : track ? t("核对并行盯盘") : recurring ? t("改为逐笔确认") : editing ? t("保存实盘资金") : t("应用并盯盘")}</button>
      </div>
    </form>
  <//>`;
}

function Watch({ data, now, onFunding }) {
  const run = data.active;
  const s = run?.spec.strategy;
  const funds = run && liveLimits(run);
  const meter = data.usage;
  return html`<div class="stack">
    <${Card} title=${s?.name || t("当前没有盯盘策略")} icon="clock"
      sub=${s ? engineName(s) : t("先完成回测，再选择要应用的版本。")}>
      <div class="stack">
        ${s && html`<div class="row between wrap day-buttons"><span>${s.symbols.join(" · ")}</span>
          <span class="small muted">${t("纽约时间")} · ${et(now)}</span></div>
          <${Facts} items=${[[t("实盘单笔上限"), dollars(funds.ticket_usd)],
            [t("每笔股数上限"), funds.max_shares || t("不限")], [t("实盘预留"), dollars(funds.reserve_usd)],
            [t("日内亏损预算"), dollars(funds.daily_loss)],
            [t("今日决策模型调用"), `${meter.decision || 0} / ${s.decisions}`], [t("今日标准模型调用"), `${meter.astra || 0} / ${s.astras}`]]} />
          ${s.signals.map((r, i) => html`<div key=${i} class="day-path small"><b>${clock(r.minute)}${r.until ? ` – ${clock(r.until)}` : ""} ET</b>
            <span>${r.direction === "up" ? "↑" : r.direction === "down" ? "↓" : "↕"} ${r.threshold_bp} bp</span><span>${ranks[r.rank]}</span>
            <span>${t`最多 ${r.hold || s.hold} 分钟`}</span></div>`)}
          ${data.automation ? html`<div class="stack tight small">
            <strong>${data.automation.paper ? t("模拟账户") : t("真实账户")} · Alpaca · …${data.automation.account} · ${dateTime(data.automation.since)}</strong>
            <span>已授权后台自动交易，无需每天批准。关闭网页不暂停策略。暂停新入场会撤销本次授权，已提交的订单继续核对。</span>
            ${data.automation.issue && html`<div class="note">${explain(data.automation.issue)}</div>`}
          </div>` : html`<p class="small muted">当前逐笔确认。请让交易台保持前台。失焦或断联会停止新入场，已提交的订单继续核对。</p>`}`}
        ${data.issue && html`<div class="note">${explain(data.issue)}</div>`}
        ${!data.desk.standing && html`<div class="note">${data.desk.reason || t("预授权开关未开启，只能查看机会。")}</div>`}
        <div class="row wrap day-buttons">
          ${mayAutomate(run) && html`<button class="btn primary" onClick=${() => onFunding(run, true)}>${data.automation ? t("调整并重新授权") : t("设置自动交易")}</button>`}
          ${run && html`<button class="btn" onClick=${() => onFunding(run)}>调整实盘资金</button>`}
          ${run && html`<button class="btn" onClick=${() => load({ run: run.id })}>查看对应回测</button>`}
          ${s && html`<span class="small muted">${simulation(s)}</span>`}
          ${s?.news_minutes > 0 && html`<${NewsScope} s=${s} />`}
        </div>
      </div>
    <//>
  </div>`;
}

function Ledger({ data, refresh, offset, setOffset, now }) {
  const [waiting, wait] = useState("");
  const review = async (row) => {
    wait(row.id);
    try { await api.post(trade(row.id, "review"), { confirmed: true }); refresh(); }
    catch (e) { failed(e); } finally { wait(""); }
  };
  return html`<${Card} title="日内记录" icon="doc" sub="只按本计划的成交回执计算，已减估算费用。主仓浮盈和券商税务成本不计入。">
    <div class="stack">
      ${!data.live.length && html`<div class="day-empty">还没有日内交易记录。回测明细保存在对应报告中。</div>`}
      ${data.live.map((row) => {
        const c = row.context;
        const state = row.state === "idea" && c.due <= now ? "expired" : row.state;
        return html`<details class="day-detail" key=${row.id}>
          <summary><span>${row.day} · ${et(c.due)} ET · ${c.name && `${c.name} · `}<b>${row.symbol}</b></span>
            <span>${c.automatic && t("后台自动交易")} ${c.paper == null ? "" : c.paper ? t("模拟账户") : t("真实账户")} · ${explain(state)}</span>
            <b class=${dot(c.pnl)}>${cash(c.pnl)}</b></summary>
          <${Evidence} c=${c} />
          <p><a class="small" href=${`#/intraday?run=${row.run_id}`}>查看对应回测</a></p>
          ${c.problem && html`<p class="small">${c.problem}</p>`}
          ${state === "closed" && !c.review?.length && html`<button class="btn small" disabled=${!!waiting} onClick=${() => review(row)}>
            ${waiting === row.id ? t("复盘中") : t("请标准模型复盘并建议下一步（1 次）")}</button>`}
        </details>`;
      })}
      <${Pages} offset=${offset} set=${setOffset} size=${50} last=${data.live.length < 50} />
    </div>
  <//>`;
}

function History({ runs, selected }) {
  return html`<${Card} title="回测记录" icon="clock" class="day-history" flush>
    ${runs.length === 0 && html`<div class="day-empty">启动回测后，可以在这里比较不同版本。</div>`}
    ${runs.map((r) => {
      const m = r.context.metrics;
      return html`<button type="button" key=${r.id} class=${selected === r.id ? "selected" : ""} onClick=${() => load({ run: r.id })}>
        <span class="row between wrap"><b>${names(r.spec)}</b>
          <span class="small">${r.active ? t("盯盘中") : explain(r.state)}</span></span>
        <span class="small muted">${r.spec.start} — ${r.spec.end}</span>
        <span class="small muted">${r.spec.parallel ? t`组合模拟本金 ${dollars(r.spec.pool_usd)}` : `${engineName(r.spec.strategy)} · ${simulation(r.spec.strategy)}`}</span>
        ${r.state === "complete" && m ? html`<span class="small muted">${t`${m.days} 个交易日 · ${m.active} 个非零损益日`}</span>
          <span class="row between small">
          <b class=${dot(m.net)}>${cash(m.net)}</b><span>${m.days < 100 || m.active < 20 ?
            t("样本较少") : t`夏普 ${num(m.sharpe)}`}</span></span>` :
          html`<span class="small muted">${dateTime(r.created_at)}</span>`}
      </button>`;
    })}
  <//>`;
}

// A response from this tab expires with the server's five-second presence lease.
// The slower report poll can be stale, or describe another tab.
function useForeground(active, revision) {
  const [ack, update] = useState(null);
  useEffect(() => {
    if (!active) return;
    const client = crypto.getRandomValues(new Uint32Array(3)).join("-");
    const ping = `${base}/presence/${encodeURIComponent(active)}?client=${client}` + (active.includes(".") ? `&revision=${revision}` : "");
    let sent = false, generation = 0, last = 0, accepted = 0;
    const visible = () => document.visibilityState === "visible" && document.hasFocus();
    const leave = () => {
      generation++;
      if (sent) api.post(`${ping}&visible=false`).catch(() => {});
      sent = false;
    };
    const sync = () => {
      if (!visible()) {
        leave();
        update(null);
        return;
      }
      const current = generation, serial = ++last, at = Date.now();
      if (!sent) update({ active, revision, at, waiting: true });
      sent = true;
      const report = (problem) => {
        if (generation !== current || serial < accepted || !visible()) return;
        accepted = serial;
        update({ active, revision, at, problem });
      };
      api.post(ping).then((r) => report(r?.watching === true ? "" : t("盯盘已变更，请刷新")),
        (e) => report(e.status ? t`前台连接失败（${e.status}），正在重试` : t("前台连接失败，正在重试")));
    };
    sync();
    const timer = setInterval(sync, 2000);
    window.addEventListener("focus", sync);
    window.addEventListener("blur", sync);
    window.addEventListener("pagehide", leave);
    document.addEventListener("visibilitychange", sync);
    return () => {
      clearInterval(timer); leave();
      window.removeEventListener("focus", sync);
      window.removeEventListener("blur", sync);
      window.removeEventListener("pagehide", leave);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [active, revision]);
  if (document.visibilityState !== "visible" || !document.hasFocus()) return { label: t("窗口未聚焦，暂停新入场") };
  if (!ack || ack.active !== active || ack.revision !== revision) return { label: t("正在连接前台") };
  if (Date.now() - ack.at >= 5000) return { label: t("前台回执超时，正在重试") };
  if (ack.waiting) return { label: t("正在连接前台") };
  if (ack.problem) return { label: ack.problem };
  return { label: t("前台盯盘中"), online: true };
}

function Track({ row, track, open, pause }) {
  const presence = useForeground(track.automatic ? null : track.key, track.revision);
  const s = track.strategy;
  return html`<${Card} title=${s.name} icon="clock" sub=${engineName(s)}
    actions=${html`<${Chip} outline>${track.issue ? explain(track.issue) :
      track.automatic ? t("后台自动交易中") : presence.label}<//>`}>
    <div class="stack tight small">
      <div>${row.paper ? t("模拟账户") : t("真实账户")} · …${row.account} · ${t("单笔上限")} ${dollars(track.funding.ticket_usd)}
        · ${t("账户留存")} ${dollars(track.funding.reserve_usd)} · ${t("每日亏损上限")} ${dollars(track.funding.daily_loss)}</div>
      <div>${t("当日已平仓")} ${row.closed} · ${t("当日已实现")} ${cash(row.realised)} · ${t("当日亏损合计")} ${cash(row.loss)}</div>
      <div class="row wrap day-buttons">
        <button type="button" class="btn small" onClick=${() => load({ run: track.run_id })}>打开回测</button>
        <button type="button" class="btn small" onClick=${() => open(track, false)}>
          ${track.automatic ? t("改为逐笔确认") : t("调整实盘资金")}</button>
        ${s.steps.every((v) => v.agent === "rule") && html`<button type="button" class="btn small" onClick=${() => open(track, true)}>
          ${track.automatic ? t("调整实盘资金") : t("设置自动交易")}</button>`}
        <button type="button" class="btn small" onClick=${() => pause(track)}>
          ${track.automatic ? t("暂停并撤销自动授权") : t("暂停新入场")}</button>
      </div>
    </div>
  <//>`;
}

function Workspace({ params, data, refresh, received, offset, setOffset }) {
  const [draft, setDraft] = useState(() => ({ strategy: data.defaults, start: offsetDay(data.today, -31),
    end: offsetDay(data.today, -1), execution: "bars" }));
  const [rev, revision] = useState(0);
  const [index, select] = useState(0);
  const [profiles, setProfiles] = useState([]);
  const [launch, lock] = useState(false);
  const [error, err] = useState("");
  const [muted, mute] = useState("");
  const [ticket, setTicket] = useState("");
  const [funding, setFunding] = useState(null);
  const openFunding = (run, automate = false, proposal = null) => setFunding({ run, previous: data.active, automate, proposal });
  const tracks = data.tracks || [];
  const openTrack = (report, member, automate, proposal = null) => {
    const track = `${report.id}.${member}`;
    const signed = tracks.find((v) => v.key === track);
    const run = { id: report.id, funding: signed?.funding,
      spec: { ...report.spec, strategy: members(report.spec)[member] } };
    setFunding({ run, automate, proposal, track, member, revision: signed?.revision || 0 });
  };
  const manage = async (track, automatic, proposal = null, editOnly = false) => {
    try {
      const report = await api.get(url(track.run_id));
      if (editOnly) { replace(report.spec); select(track.member); }
      else openTrack(report, track.member, automatic, proposal);
    } catch (e) { failed(e); }
  };
  const pauseTrack = (track) => api.post(`${url(track.run_id)}/members/${track.member}/pause`,
    { confirmed: true, revision: track.revision }).then(refresh).catch(failed);
  const native = (row) => {
    const track = tracks.find((r) => r.key === row.key && r.revision === row.revision);
    return track && html`<${Track} key=${track.key} row=${row} track=${track} open=${manage} pause=${pauseTrack} />`;
  };
  const rankAction = useRef(null);
  const active = data.active?.id;
  const presence = useForeground(data.automation ? null : active, data.active?.funding_revision);
  const focused = presence.online;
  const [selected, choose] = useState(null);
  const [editing, edit] = useState(params.tab === "lab");
  const [detailed, toggle] = useState(params.tab === "lab");
  const run = params.run;
  const busy = data.history.find((r) => r.state === "running");
  useClock(1000);
  const now = data.server_time + Math.max(0, Math.floor((Date.now() - received) / 1000));
  const ideas = data.ideas.filter((r) => r.context.due > now && (r.context.track ?
    tracks.some((g) => g.key === r.context.track && g.revision === r.context.funding_revision && !g.automatic) : r.run_id === active));
  const idea = ideas.find((r) => r.id === ticket) || ideas.find((r) => !r.context.track);
  const show = !funding && idea && ticket === idea.id;
  // Do not interrupt a separate portfolio confirmation, the template editor or a
  // password request with a second dialog. The live opportunity stays on the desk.
  useEffect(() => {
    if (idea && !idea.context.track && !show && focused && muted !== idea.id && !document.querySelector('[aria-modal="true"]'))
      setTicket(idea.id);
  }, [idea?.id, show, focused, muted, now]);
  const replace = (spec, proposal = null) => {
    select(0); setDraft(spec); revision((n) => n + 1); err(""); choose(proposal?.id || null);
    edit(true); toggle(!proposal); load(null);
  };
  const append = (spec) => {
    const next = [...members(draft), ...members(spec)];
    if (next.length > 8) { toast(t("一份组合最多容纳八套策略。")); return; }
    replace(compose(draft, next));
    select(members(draft).length);
    if (spec.start !== draft.start || spec.end !== draft.end || spec.execution !== draft.execution)
      toast(t("已沿用当前草稿的日期和成交模拟。"));
  };
  useEffect(() => {
    if (params.tab === "lab") { edit(true); toggle(true); }
    if (!params.proposal) return;
    let accept = true;
    api.get(`${base}/drafts/${encodeURIComponent(params.proposal)}`).then((v) => {
      if (accept) replace(v, { id: params.proposal });
    }).catch((e) => { if (accept) failed(e); });
    return () => { accept = false; };
  }, [params.proposal, params.tab]);
  useEffect(() => {
    const target = run ? "report" : params.tab === "watch" && tracks.length ? "strategies" : params.tab === "watch" || params.tab === "ledger" ? params.tab :
      editing ? "draft" : null;
    if (!target) return;
    const frame = requestAnimationFrame(() => document.getElementById(`day-${target}`)?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [run, params.tab, rev, editing]);
  useEffect(() => {
    if (!busy && !active && !data.busy && !tracks.length && !data.positions?.length) return;
    const timer = setInterval(refresh, data.busy || active || tracks.length || data.positions?.length ? 3400 : 6000);
    return () => clearInterval(timer);
  }, [active, busy?.id, data.busy?.id, tracks.length, data.positions?.length, refresh]);
  const startProposal = async (id) => {
    const answer = await api.post(`/assistant/proposals/${encodeURIComponent(id)}`);
    const result = answer.proposals.find((p) => p.id === id && p.kind === "intraday")?.run_id;
    if (!result) throw new Error(t("无法核实回测编号，请先检查历史记录。"));
    choose(null); edit(false); refresh(); load({ run: result });
  };
  const replay = async (id) => {
    if (launch || busy || editing || run) return;
    lock(true);
    try { await startProposal(id); } finally { lock(false); }
  };
  const start = async (spec = draft) => {
    if (launch || busy) return;
    lock(true); err("");
    try {
      // Only the unchanged proposal goes through the assistant's apply endpoint.
      // An edited copy is a distinct study, and a report retry always uses its own parameters.
      if (!run && selected && spec === draft) {
        await startProposal(selected);
        return;
      }
      const { token } = await api.post(`${base}/preview`, spec);
      const { id } = await api.post(`${base}/runs`, { token, confirmed: true });
      refresh(); load({ run: id });
    } catch (e) { if (run) failed(e); else err(problem(e)); } finally { lock(false); }
  };
  const updated = () => { setFunding(null); refresh(); load({ tab: "watch" }); };
  const pause = () => api.post(`${base}/pause`).then(updated).catch(failed);
  const locate = (action, request) => {
    const last = data.history[0];
    if (action === "local" || action === "ledger") {
      if (action === "local" && editing && !confirm(t("打开本地模拟会离开当前草稿。已下载或保存所需参数？"))) return;
      load({ tab: action }); return;
    }
    if (action === "manual") { edit(true); toggle(true); load(null); return; }
    if (action === "parallel") {
      if (editing || draft.parallel) append({ ...draft, parallel: [], strategy: { ...data.defaults, name: `${data.defaults.name} ${members(draft).length + 1}` } });
      else replace(compose(draft, [draft.strategy, { ...data.defaults, name: `${data.defaults.name} 2` }]));
      return;
    }
    if (action === "report" || action === "edit") {
      if (!last) return t("还没有回测记录。");
      if (action === "report") load({ run: last.id });
      else replace(last.spec);
      return;
    }
    if (action === "priority") {
      const rank = document.querySelector(".day-rank");
      if (!rank) return t("目前没有多套可排序的策略。");
      const issue = rankAction.current?.(request);
      if (issue) return issue;
      rank.open = true;
      rank.scrollIntoView({ block: "start" });
      return;
    }
    if (tracks.length && ["active", "preview", "funding"].includes(action)) {
      const text = request.normalize("NFKC").trim().toLowerCase();
      const matches = tracks.filter((r) => text.includes(r.strategy.name.normalize("NFKC").toLowerCase()));
      const target = matches.length === 1 ? matches[0] : !data.active && tracks.length === 1 ? tracks[0] : null;
      if (target) {
        const limits = text.replace(target.strategy.name.normalize("NFKC").toLowerCase(), "").replace(/^([请帮我把改调整修改]*)的/, "$1");
        const automatic = action === "preview" || target.automatic;
        if (automatic && target.strategy.steps.some((v) => v.agent !== "rule")) return issues.rules_only;
        manage(target, automatic, action === "funding" ? watchChanges(limits) : null, action === "active");
        return;
      }
      if (matches.length || !data.active || action === "funding") {
        document.getElementById("day-strategies")?.scrollIntoView({ block: "start" });
        return t("请指定一套策略的名称，或在对应策略下调整。");
      }
    }
    if (action === "preview" && data.portfolio) {
      const strategies = document.getElementById("day-strategies");
      const available = strategies?.querySelectorAll("[data-funding-toggle]");
      if (available?.length === 1 && !data.active) {
        const button = available[0];
        if (button.getAttribute("aria-expanded") !== "true") button.click();
        button.scrollIntoView({ block: "center" });
        return;
      }
      strategies?.scrollIntoView({ block: "start" });
      toast(t("请在目标策略下核对资金，再选择预览。已授权的策略可以查看签署条件。"));
      return;
    }
    if (!data.active) return t("当前没有盯盘策略");
    if (action === "active") { replace(data.active.spec); return; }
    if (action === "preview" && !mayAutomate(data.active)) return issues.rules_only;
    openFunding(data.active, action === "preview" || !!data.automation, action === "funding" ? watchChanges(request) : null);
  };
  const watch = (active || (params.tab === "watch" && !tracks.length)) && html`<div id="day-watch" key="day-watch">
    <${Watch} data=${data} now=${now} onFunding=${openFunding} />
  </div>`;
  const observe = (key) => html`<${Observer} key=${key} program=${key} Curve=${Curve} Facts=${Facts} />`;
  const ledger = params.tab === "ledger";
  return html`<div class="day-page day-desk stack">
    <header class="page-head">
      <div><h1 class="page-title">日内交易台 <span class="day-beta">Beta</span></h1>
        <p class="page-sub">描述想法，核对回测，再逐套决定如何盯盘。</p></div>
      <div class="row wrap day-buttons">
        <span class="small muted">${data.source === "demo" ? t("模拟行情") : data.source === "alpaca" ? "Alpaca SIP" :
          data.portfolio && profiles.length ? t("未接入行情 · 可核对历史快照") : t("等待接入行情")}</span>
        ${data.portfolio && html`<button type="button" class="btn small"
          onClick=${() => document.getElementById("day-strategies")?.scrollIntoView({ block: "start" })}>查看策略状态</button>`}
        <${ViewSwitch} />
      </div>
    </header>
    ${active && html`<div class="day-nav">
      <div class="row wrap day-buttons"><b>${data.active.spec.strategy.name}</b>
        <${Chip} icon=${data.automation ? !data.automation.issue && !data.issue ? "check" : "clock" : focused ? "check" : "clock"}>
          ${data.automation ? (data.automation.issue || data.issue ? t("后台自动交易 · 请检查") : t("后台自动交易中")) :
            presence.label}<//></div>
      <button class="btn small" onClick=${pause}>${data.automation ? t("暂停并撤销自动授权") : t("暂停新入场")}</button>
    </div>`}
    ${data.busy && html`<${Current} row=${data.busy} refresh=${refresh} />`}
    ${data.positions?.map((r) => html`<${Current} key=${r.id} row=${r} refresh=${refresh} />`)}
    ${ideas.map((r) => html`<button key=${r.id} class="btn day-new" onClick=${() => setTicket(r.id)}>
      ${r.context.name && `${r.context.name} · `}${t`查看 ${r.symbol} 日内机会 · 还剩 ${r.context.due - now} 秒`}</button>`)}
    ${busy && run !== busy.id && html`<button class="btn" onClick=${() => load({ run: busy.id })}>
      ${t("回测中")} · ${names(busy.spec)}</button>`}
    <div hidden=${!!run}>
      <${DraftGuide} profiles=${data.portfolio ? profiles : []} replay=${replay} underway=${launch || !!busy || !!run} drafts=${data.drafts} Curve=${Curve} Facts=${Facts} archive=${params.archive} draft=${editing ? draft : null} append=${append} refresh=${refresh} selected=${selected} data=${data} locate=${locate}
        dismissed=${(id) => { if (id === selected) { choose(null); edit(false); } }}
        edit=${(row) => replace(row.study, row)} manual=${() => {
          edit(true); toggle(true); load(null);
          document.getElementById("day-draft")?.scrollIntoView({ block: "start" });
        }} />
    </div>
    ${run ? html`<section id="day-report" class="stack">
      <div><button type="button" class="btn" onClick=${() => load(null)}>返回交易台</button></div>
      <${Report} key=${run} id=${run} onEdit=${replace} active=${data.active}
        tracks=${tracks} openTrack=${openTrack} append=${editing && append} onFunding=${openFunding} retry=${start} underway=${launch || !!busy} refresh=${refresh} />
    </section>` : editing && html`<section id="day-draft" class="day-layout">
      <div class="day-main">
        <${Builder} key=${`${rev}-${index}`} index=${index} select=${select} spec=${draft} data=${data} change=${(next) => { choose(null); err(""); setDraft(next); }} start=${start}
          replace=${replace} detailed=${detailed} toggle=${toggle} />
      </div>
      <aside class="stack day-side">
        <${Launch} spec=${draft} underway=${launch || !!busy} error=${error} />
        <button class="btn" type="button" onClick=${() => { edit(false); load(null); }}>收起草稿</button>
      </aside>
    </section>`}
    ${data.portfolio ? html`<${Strategies} onProfiles=${setProfiles} Facts=${Facts} native=${native} watch=${watch} observe=${observe} rankAction=${rankAction} />` : watch}
    ${(data.history.length > 0 || data.live.length > 0 || offset > 0 || ledger) && html`<div class="day-archive">
      ${data.history.length > 0 && html`<details><summary>${t`历史回测 · ${data.history.length} 份`}</summary>
        <${History} runs=${data.history} selected=${run} />
      </details>`}
      ${(data.live.length > 0 || offset > 0 || ledger) && html`<details id="day-ledger" open=${ledger}>
        <summary>盯盘执行记录</summary>
        <${Ledger} data=${data} refresh=${refresh} offset=${offset} setOffset=${setOffset} now=${now} />
      </details>`}
    </div>`}
    ${funding && html`<${LiveFunding} target=${funding} data=${data} dataChanged=${refresh} close=${() => setFunding(null)} saved=${updated} />`}
    ${show && html`<${Ticket} key=${idea.id} row=${idea} data=${data} refresh=${refresh} now=${now}
      onClose=${() => { mute(idea.id); setTicket(""); }} />`}
  </div>`;
}

export function IntradayPage({ params }) {
  // Never mount presence, proposals or order dialogs in a local research session.
  if (params.tab === "parallel") return html`<${ParallelPage} Facts=${Facts} position=${params.position} />`;
  if (params.tab === "portfolio") return html`<${PortfolioPage} Curve=${Curve} Facts=${Facts} params=${params} />`;
  return params.tab === "local" ? html`<${LocalPage} Curve=${Curve} Facts=${Facts} />` : html`<${ConnectedPage} params=${params} />`;
}

function ConnectedPage({ params }) {
  const [offset, setOffset] = useState(0);
  const state = useAsync(() => api.get(`${base}?offset=${offset}`), [offset]);
  useLive(["intraday", "settings"], state.reload, 20);
  if (state.error) return html`<div class="note">${problem(state.error)}<button class="btn" onClick=${state.reload}>重试</button></div>`;
  if (!state.data) return html`<span class="spinner"></span>`;
  return html`<${Workspace} params=${params} data=${state.data} refresh=${state.reload} received=${state.at} offset=${offset} setOffset=${setOffset} />`;
}
