// A reader-requested calculation on signed-in history. Only the catalogue goes to
// the assistant. No data or result is sent back and no watch can be created here.
import { api } from "../api.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useMemo, useRef, useState } from "../lib.js";
import { MARK_POLICY } from "../intraday-marks.js";
import { fixedReport, priorityReplay } from "../intraday-priority.js";
import { compareReplay, initialLimits } from "../local-replay.js";
import { Card, Chip, useAsync } from "../ui.js";
import { MarkStudy, saveCsv } from "./intraday-marks.js";
import { Controls, Grid, LocalStudy } from "./local.js";
import { verifiedHistory } from "./portfolio.js";

const words = (v) => language === "en" ? v.en : v.zh;
const amount = (n) => n == null ? "—" : n.toLocaleString(language, { style: "currency", currency: "USD" });
const net = (n) => n == null ? "—" : n > 0 ? "↑ +" + amount(n) : n < 0 ? "↓ −" + amount(-n) : amount(n);
const label = (k, v) => ({
  capital: amount(v), model: v ? t("模型预算") : t("基准预算"),
  extra: t`每边另扣 ${v} bp`, delay: t`传输 ${v} 秒`,
  depth: t`首档 ${v}%`, participation: t`后续批次 ${v}%`,
  single: v ? t("同时限一笔") : t("允许并行"),
  locked: v ? t("允许同价盘口") : t("排除同价盘口"),
  reserveAge: v ? t("预留报价时效") : t("不预留报价时效"),
  pause: v ? t`按表现暂停 ${v}` : t("不暂停"),
})[k];

// A mark snapshot contains books but no sized orders. Reusing the same books
// after an edit to the profile must never change a saved study's position size.
function termsFor(p) {
  const { start, through, capital } = p;
  const { code: group, limit, shares } = p.groups[0];
  return { start, through, capital, group, limit, shares };
}

export function historyTarget({ key, profile: p }) {
  return { key, revision: p.history, policy: p.policy, ...(p.policy === MARK_POLICY ? { terms: termsFor(p) } : {}) };
}

async function load({ key, policy, revision, options, terms }) {
  const response = await api.get(`/intraday/portfolio?key=${encodeURIComponent(key)}`);
  const p = response.profile;
  if (response.key !== key || p.history !== revision || p.policy !== policy ||
      options?.groups.some((code) => !p.groups.some((g) => g.code === code))) throw new Error("version");
  if (policy === MARK_POLICY && (!terms || Object.entries(termsFor(p)).some(([k, v]) => v !== terms[k])))
    throw new Error("version");
  return { profile: p, data: await verifiedHistory(p, key) };
}

const conflicts = (c) => c.symbol + c.single + c.capital;
function unavailableText({ unavailable, spec, limits }) {
  if (unavailable === "delay") return t`没有 ${limits.delay} 秒的到达报价。快照只提供 ${spec.delays.join(" / ")} 秒。`;
  if (unavailable === "locked") return t("快照不允许按同价盘口估算。");
  if (unavailable === "depth") return t`首档占比不能超过快照的 ${spec.depth}%。`;
  return t`后续批次占比不能超过快照的 ${spec.participation}%。`;
}

// Never export free text or a producer-supplied name. Prefix the validated group
// codes with a letter, including when a code starts with a spreadsheet operator.
function download(rows) {
  const lines = ["case,date_et,complete,fills,net_usd,peak_reserved_usd,conflicts,peak_invested_usd,wins," +
    "symbol_taken,single_limit,capital_limit,cross_group,groups,capital_usd,model_budget,delay_seconds,extra_bp_per_side," +
    "depth_pct,participation_pct,single,locked,reserve_age,pause_group,unsupported"];
  for (const [i, { report, groups, limits: l, unavailable }] of rows.entries()) {
    const settings = ["groups=" + groups.join("|"), l.capital, +l.model, l.delay, l.extra, l.depth, l.participation,
      +l.single, +l.locked, +l.reserveAge, l.pause ? "group=" + l.pause : "", unavailable];
    if (!report) {
      lines.push([i + 1, null, 0, ...Array(10).fill(null), ...settings].join(","));
      continue;
    }
    for (const d of report.days) {
      if (d.date < report.total.from) continue;
      const c = d.conflicts;
      lines.push([i + 1, d.date, Number(d.complete), d.fills, d.net, d.peak, conflicts(c), d.invested,
        d.complete ? d.wins : null, c.symbol, c.single, c.capital, d.crossGroup, ...settings].join(","));
    }
  }
  saveCsv(lines, "intraday-history.csv");
}

async function readFixed(target, data) {
  const days = [];
  let run;
  do {
    const page = await api.get(`/intraday/runs/${encodeURIComponent(target.id)}?offset=${days.length}&limit=100`);
    if (page.id !== target.id || page.context.digest !== target.digest || !fixedReport(page, data) ||
        !page.days.length || page.context.total !== data.days.filter((d) => d.date >= data.start).length) {
      throw new Error("version");
    }
    run = page;
    days.push(...page.days);
  } while (days.length < run.context.total);
  return { name: run.spec.strategy.name, ...priorityReplay(data, run, days) };
}

function PriorityCheck({ target, data }) {
  const result = useAsync(() => readFixed(target, data), [target.id, target.digest, data]);
  if (result.loading) return html`<div role="status">正在核对一股报告、机会时间和资金…</div>`;
  if (result.error) return html`<div class="note" role="alert">${result.error.message === "priority_capital" ?
    t("按全天预留核算，模拟本金不足，无法比较同股先后。") : result.error.message === "priority_disjoint" ?
    t("同期没有两边都可参与的同股机会。") :
    t("一股报告的版本、逐日记录或信号时间无法核齐，未计算优先级结果。")}</div>`;
  const { orders, name, count } = result.data;
  const exportDaily = () => {
    const lines = ["priority,date_et,overlap,net_usd,fills,snapshot_fills,fixed_fills"];
    for (const r of orders) for (const d of r.daily) {
      lines.push([r.snapshotFirst ? "snapshot" : "fixed", d.date, +d.overlap, d.net, d.fills, d.fromSnapshot, d.fixed].join(","));
    }
    saveCsv(lines, "intraday-priority.csv");
  };
  return html`<div class="stack tight day-priority-check">
    <div class="parallel-bar"><b>${t`同股先后对照 · ${count} 次重叠`}</b>
      <button class="btn small day-priority-export" onClick=${exportDaily}>导出先后对照</button></div>
    <div class="small">${t`一股报告用「${name}」的原模拟委托和成交结果。快照逐批复算。`}</div>
    <${Grid} headers=${[t("机会顺序"), t("净损益"), t("年化夏普"), t("最大回撤"), t("成交笔数"), t("快照成交"), t("一股成交")]}
      rows=${orders.map((r) => [r.snapshotFirst ? t("快照优先") : t("一股优先"), net(r.net),
        r.daily.length >= 100 && r.sr != null ? r.sr.toFixed(3) : "—", amount(r.draw), r.fills, r.fromSnapshot, r.fixed])} />
    <div class="small">${t`快照优先相对一股优先的净损益差额为 ${net(orders[0].net - orders[1].net)}。`}</div>
    <div class="small muted">同股同一计划入场分钟，双方都已就绪才按顺序保留一方，未成交也不补位。按全天预留核对本金，只比较原参数，不改变交易优先级。</div>
    <b>快照自身的结果</b>
  </div>`;
}

function Benchmark({ target, snapshot }) {
  const state = useAsync(() => load(target), [target]);
  if (state.error || state.data && state.data.profile.policy !== MARK_POLICY)
    return html`<div role="alert" class="note">标价研究的交易日或版本不符，未计算研究结果。</div>`;
  if (!state.data) return html`<div role="status">正在核对标价研究…</div>`;
  return html`<${MarkStudy} ...${state.data} snapshot=${snapshot} />`;
}

function Comparison({ plan, source, Curve, Facts, fixed, runs, benchmark, profiles }) {
  const { profile, data } = source;
  const [options, change] = useState(plan);
  const [target, pick] = useState(fixed);
  const [marked, addMarks] = useState(benchmark);
  const benchmarks = profiles.filter(({ profile: p }) => p.policy === MARK_POLICY &&
    p.start === profile.start && p.through === profile.through && p.capital === profile.capital);
  const compatible = runs.filter((r) => fixedReport(r, data));
  const [active, choose] = useState(0);
  const [details, expand] = useState(false);
  const [edit, selectCase] = useState(-1);
  const defaults = initialLimits(data);
  const settings = Object.fromEntries(Object.keys(defaults).map((k) => [k, options[k] ?? defaults[k]]));
  const adjusted = { ...settings, ...options.compare[edit] };
  const limit = (next) => {
    if (edit < 0) return update({ ...options, ...next });
    const patch = Object.fromEntries(Object.entries(next).filter(([k, v]) => v !== settings[k]));
    update({ ...options, compare: options.compare.map((r, i) => i === edit ? patch : r) });
  };
  const rows = useMemo(() => {
    try { return compareReplay(data, options); } catch { return null; }
  }, [data, options]);
  const labels = new Map(profile.groups.map((g) => [g.code, words(g.label)]));
  const named = (r, i) => {
    if (r.groups.length === 1 && (i === 0 || options.groups.length > 1)) return labels.get(r.groups[0]);
    if (i === 0) return t("组合");
    return Object.entries(r.limits).filter(([k, v]) => rows[0].limits[k] !== v)
      .map(([k, v]) => label(k, v)).join(" · ") || t("与主方案相同");
  };
  const update = (next) => { change(next); choose(0); };
  const toggle = (code) => {
    const groups = options.groups.includes(code) ? options.groups.filter((g) => g !== code) : [...options.groups, code];
    const compare = options.compare.map(({ pause, ...v }) => groups.includes(pause) || pause === "" ? { ...v, pause } : v);
    update({ ...options, groups, compare, pause: groups.includes(options.pause) ? options.pause : "" });
  };
  const selected = rows?.[active];
  const taken = selected?.report?.total.conflicts;
  const original = options.start === data.start && options.end === data.days.at(-1).date &&
    Object.keys(defaults).every((k) => settings[k] === defaults[k]);
  const scoped = useMemo(() => ({ ...data, days: data.days.map((d) => ({
    ...d, signals: d.signals.filter((v) => options.groups.includes(v.group)),
  })) }), [data, options.groups]);
  return html`<div class="stack">
    <div class="parallel-bar">
      <div class="small muted">${options.start} – ${options.end} · ${options.groups.map((g) => labels.get(g)).join(" + ")}</div>
      ${rows && html`<button type="button" class="btn small day-history-export" onClick=${() => download(rows)}>导出逐日对照</button>`}
    </div>
    ${rows ? html`<div class="stack tight">
      <div class="small">${Object.entries(rows[0].limits).filter(([k, v]) => ["model", "capital", "delay"].includes(k)
        || v !== defaults[k]).map(([k, v]) => label(k, v)).join(" · ")}
        ${rows[0].report && html` · ${t`共 ${rows[0].report.total.days} 个交易日`}`}</div>
      ${marked && (original && rows[0].report ?
        html`<${Benchmark} key=${marked.key + marked.revision} target=${marked} snapshot=${rows[0]} />` :
        html`<div class="note">标价研究只与原区间、原参数的主方案核对。</div>`)}
      ${target && (original ?
        html`<${PriorityCheck} key=${target.id + target.digest} target=${target} data=${rows[0].spec} />` :
        html`<div class="note">同股先后只比较原区间和原参数，恢复初始方案后可再核对。</div>`)}
      <${Grid} headers=${[t("方案"), t("净损益"), t("年化夏普"), t("最大回撤"), t("成交笔数"), t("模拟持仓成本峰值"), t("最高预留"), t("资金或持仓冲突")]}
        rows=${rows.map((r, i) => {
          if (r.unavailable) return [`${i + 1} · ${named(r, i)}`, t("缺少依据"), ...Array(6).fill("—")];
          const m = r.report.total;
          return [html`<button class="btn small ghost" type="button" aria-pressed=${details && active === i}
            onClick=${() => { choose(i); expand(i !== active || !details); }}>${i + 1} · ${named(r, i)}</button>`,
            html`<b class=${m.net > 0 ? "up" : m.net < 0 ? "down" : ""}>${net(m.net)}</b>`,
            m.days >= 100 && m.sr != null ? m.sr.toFixed(3) : "—", amount(m.draw), m.fills, amount(m.invested), amount(m.peak), conflicts(m.conflicts)];
        })} />
      ${rows.map((r, i) => r.unavailable ? html`<div key=${i} class="note" role="alert">${t`方案 ${i+1} 未运行。${unavailableText(r)}`}</div>` :
        r.report.total.missing > 0 && html`<div key=${i} class="note" role="alert">${t`方案 ${i+1} 有 ${r.report.total.missing} 个交易日无法完整定价，区间损益、回撤和夏普留空。`}</div>`)}
      <div class="small muted">点方案名查看分年、曲线和逐批明细。组合按时间共用资金，各项对照从头独立回放。</div>
    </div>` : html`<div role="alert" class="note">当前参数超出快照可用范围，或区间内没有交易日。请调整分组、日期或执行假设。</div>`}
    <details class="local-detail">
      <summary>核对版本和调整参数</summary>
      <div class="stack">
        <div class="small muted">${words(profile.name)} · ${t("策略版本")} ${profile.policy.slice(0, 12)} · ${t("快照版本")} ${profile.history.slice(0, 12)}</div>
        <div class="row wrap day-buttons">
          ${profile.groups.map((g) => html`<label key=${g.code} class="day-check">
            <input type="checkbox" checked=${options.groups.includes(g.code)} onChange=${() => toggle(g.code)} />${words(g.label)}</label>`)}
          <label class="day-check"><input type="checkbox" checked=${options.separate} onChange=${() => update({ ...options, separate: !options.separate })} />各组单独回放</label>
          <button class="btn small" onClick=${() => { selectCase(-1); pick(fixed); addMarks(benchmark); update(plan); }}>恢复初始方案</button>
        </div>
        ${(benchmarks.length > 0 || marked) && html`<label class="day-field">另加同期标价研究
          <select class="input" value=${marked?.key || ""} onChange=${(e) => {
            const item = benchmarks.find((v) => v.key === e.target.value);
            if (item) pick(null);
            addMarks(item ? historyTarget(item) : null);
          }}>
            <option value="">不合并标价研究</option>
            ${marked && !benchmarks.some((v) => v.key === marked.key) && html`<option value=${marked.key}>已选的标价研究</option>`}
            ${benchmarks.map((v) => html`<option value=${v.key}>${words(v.profile.name)}</option>`)}
          </select></label>`}
        ${(compatible.length > 0 || target) && html`<label class="day-field">同股先后对照
          <select class="input" value=${target?.id || ""} onChange=${(e) => {
            const match = compatible.find((r) => r.id === e.target.value);
            if (match) addMarks(null);
            pick(match ? { id: match.id, digest: match.context.digest } : null);
          }}>
            <option value="">仅复算快照</option>
            ${target && !compatible.some((r) => r.id === target.id) && html`<option value=${target.id}>已选的一股报告</option>`}
            ${compatible.map((r) => html`<option key=${r.id} value=${r.id}>${r.spec.strategy.name} · ${r.context.digest.slice(0, 8)}</option>`)}
          </select>
        </label>`}
        <div class="day-grid">
          ${[["start", t("起始日")], ["end", t("结束日")]].map(([k, text]) => html`<label class="day-field">${text}
            <input type="date" class="input" min=${profile.start} max=${profile.through} value=${options[k]}
              onChange=${(e) => update({ ...options, [k]: e.target.value })} /></label>`)}
        </div>
        <div class="row wrap day-buttons">
          <select class="input day-task" aria-label="调整方案" value=${edit} onChange=${(e) => selectCase(Number(e.target.value))}>
            <option value="-1">主方案</option>
            ${options.compare.map((r, i) => html`<option key=${i} value=${i}>
              ${t`对照 ${i + 1}`} · ${Object.entries(r).map(([k,v]) => label(k,v)).join(" · ") || t("与主方案相同")}</option>`)}
          </select>
          <button class="btn small" disabled=${options.compare.length >= 8} onClick=${() => {
            selectCase(options.compare.length); update({ ...options, compare: [...options.compare, {}] });
          }}>添加对照</button>
          ${edit >= 0 && html`<button class="btn small" onClick=${() => {
            update({ ...options, compare: options.compare.filter((_, i) => i !== edit) }); selectCase(-1);
          }}>移除对照</button>`}
        </div>
        <${Controls} data=${scoped} settings=${adjusted} update=${limit} />
      </div>
    </details>
    <details class="small muted"><summary>原始快照的假设与局限</summary>
      <p>${words(profile.limitations)}</p>
    </details>
    ${details && selected?.report && html`<div class="stack"><b>${named(selected, active)}</b>
      ${conflicts(taken) > 0 && html`<div class="small">${t`同股已占 ${taken.symbol} 次，同时限一笔 ${taken.single} 次，余额不足 ${taken.capital} 次。每次只计首个原因。`}</div>`}
      ${conflicts(taken) > 0 && selected.groups.length > 1 && html`<div class="small muted">
        ${t`其中 ${selected.report.total.crossGroup} 次只要移除当时其他组的占用就能通过这一关，后续仍须核对报价和成交。`}</div>`}
      <${LocalStudy} key=${active} fixed data=${selected.spec} report=${selected.report} Curve=${Curve} Facts=${Facts} /></div>`}
  </div>`;
}

export function HistoryStudy({ row, runs = [], profiles = [], Curve, Facts, close }) {
  const source = useAsync(() => load(row.archive), [row.id]);
  const panel = useRef(null);
  useEffect(() => {
    if ((source.data || source.error) && !document.activeElement?.matches("textarea, input")) {
      panel.current?.scrollIntoView({ block: "nearest" });
    }
  }, [source.data, source.error]);
  return html`<section ref=${panel} class="day-history-study local-workspace" aria-label="历史组合回测">
    <${Card} title="历史组合回测" icon="layers" actions=${html`<div class="row wrap day-buttons">
      <${Chip} outline>只读模拟<//><button class="btn small" onClick=${close}>收起结果</button></div>`}>
      ${source.error ? html`<div class="note" role="alert">无法核对组合快照与版本，暂停展示回测。</div>` :
        !source.data ? html`<div role="status">正在核对历史快照并逐批复算…</div>` :
        source.data.profile.policy === MARK_POLICY ? html`<${MarkStudy} ...${source.data} />` :
        html`<${Comparison} plan=${row.archive.options} profiles=${profiles} benchmark=${row.archive.benchmark} fixed=${row.archive.priority} runs=${runs} source=${source.data} Curve=${Curve} Facts=${Facts} />`}
    <//>
  </section>`;
}
