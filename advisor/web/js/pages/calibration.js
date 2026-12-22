import { api } from "../api.js";
import { dateTime } from "../format.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useMemo, useRef, useState } from "../lib.js";
import { DECISION_MODE, REPLAY_USES } from "../model-workflow.js";
import { Card, Chip, Icon, toast, useAsync, useLive, ViewSwitch } from "../ui.js";

const WINDOWS = [[7, t("近 7 天")], [30, t("近 30 天")], [90, t("近 90 天")], [0, t("全部历史")]];
const windowLabel = (days) => WINDOWS.find(([value]) => value === days)?.[1] || "—";
const STATES = {
  running: t("回放中"), cancelled: t("已取消"), interrupted: t("已中断"), failed: t("回放失败"),
  review: t("待盲评"), diagnostic: t("仅供诊断"), insufficient: t("证据不足"), rejected: t("未达标"), passed: t("已达标"),
};
const QUESTIONS = {
  screen: t("这条新闻可以安全地跳过标准模型初筛吗？"),
  same_story: t("旧报道是否已经覆盖新报道的所有重要事实？"),
  expedite: t("这是否是足够明确的新披露，可以跳过对照计划并直送深度研判？"),
  research: t("截至当时，已有的证据是否足够，可以沿用这份查证？"),
};
const BASE = "/calibration";
const POLL_MS = 3000;
const runPath = (id) => `${BASE}/${encodeURIComponent(id)}`;
const number = (value) => value == null ? "—" : Number(value).toLocaleString(language);
const cost = (usd) => usd == null ? t("价格未知，仍可能收费") :
  t`${usd.toLocaleString(language, { minimumFractionDigits: 2, maximumFractionDigits: 6 })} 美元`;
const safeLimit = (value) => /^\d+$/.test(value) && Number(value) >= 20 && Number(value) <= 1000;

const REVIEW_MODES = [
  ["mixed", t("AI 评审＋人工抽查"), t("默认方式。AI 独立盲审，分歧、证据不足和随机抽样交人工。完成规定的人工抽查后才可验收。")],
  ["auto", t("全自动 AI 盲审"), t("两个 AI 独立评审，只有双方都同意才算允许提速。无需人工抽查，达标后可正式启用。")],
  ["manual", t("完全人工"), t("由你逐条盲评，不调用 AI 评审。回放阶段仍会调用所选决策模型。")],
];
const modeName = (mode) => REVIEW_MODES.find(([key]) => key === mode)?.[1];
const AI_STATES = {
  running: t("AI 评审中"), done: t("AI 评审完成"), cancelled: t("AI 评审已取消"),
  interrupted: t("AI 评审已中断"), failed: t("AI 评审失败"),
};
const isWorking = (run) => run?.state === "running" || run?.ai?.state === "running";

function ReviewModes({ name, mode, disabled, onChange }) {
  return html`<fieldset class="cal-range cal-review-modes" disabled=${disabled}>
    <legend class="label">评审方式</legend>
    <div class="cal-review-mode-options">
      ${REVIEW_MODES.map(([key, title, hint]) => html`<label key=${key} class=${mode === key ? "selected" : ""}>
        <input type="radio" name=${name} value=${key} checked=${mode === key} onChange=${() => onChange(key)} />
        <span><strong>${title}</strong><span class="small muted">${hint}</span></span>
      </label>`)}
    </div>
  </fieldset>`;
}

function Metrics({ items }) {
  return html`<dl class="cal-facts">
    ${items.map(([label, value]) => html`<div key=${label}><dt>${label}</dt><dd>${value}</dd></div>`)}
  </dl>`;
}

function UseStatus({ status, stats, selection, focusUse, onSelect, onRun }) {
  const sameModel = stats?.model_id === status.model;
  return html`<${Card} class="cal-uses" title="各用途目前能做什么" icon="layers"
    sub=${t`当前配置的型号是 ${status.model}。`}>
    <div class="cal-use-grid">
      ${status.uses.map((row) => {
        const live = sameModel ? stats.uses.find(({ use }) => use === row.use) : null;
        const replay = REPLAY_USES.has(row.use);
        const readiness = replay ? (row.active_id ? t("本看板已验收") : row.calibrated ? t("内置规则已放行") : t("需回放验收"))
          : row.use === "intraday" ? t("日内交易台") : row.use === "plan_basis" ? t("仅供观察") : row.use === "event_source" ? t("按公告清单演练") : t("按内置规则把关");
        return html`<article id=${`cal-use-${row.use}`} tabIndex=${-1} key=${row.use}
          class=${`cal-use${selection === row.use || focusUse === row.use ? " selected" : ""}`}>
          <div class="cal-use-title"><h3>${row.name}</h3><${Chip} outline=${row.mode !== "on"}>${DECISION_MODE[row.mode]}<//></div>
          <p class="small cal-readiness">${readiness}</p>
          ${live && html`<p class="small cal-use-count">${t`近 ${stats.days} 天记录 ${live.total} 次，试运行命中 ${live.shadow} 次，直接处理 ${live.applied} 次，不可用 ${live.unavailable} 次`}</p>`}
          ${row.reason && html`<p class="small">${row.reason}</p>`}
          <details class="plan-more small" open=${focusUse === row.use}>
            <summary>启用条件与跳过原因</summary>
            <p>${row.rule}</p>
            ${row.skips.length > 0 && html`<ul class="cal-list">
              ${row.skips.map(({ label, count }) => html`<li key=${label}>${t`${label}，${count} 次`}</li>`)}
            </ul>`}
          </details>
          <div class="row wrap cal-actions">
            ${replay && html`<button type="button" class="btn small" onClick=${() => onSelect(row.use)}>为此用途准备回放</button>`}
            ${row.active_id && html`<button type="button" class="btn small ghost" onClick=${() => onRun(row.active_id)}>查看生效报告</button>`}
            <a class="small" href=${`#/models?use=${encodeURIComponent(row.use)}`}>管理此用途</a>
          </div>
        </article>`;
      })}
    </div>
  <//>`;
}

function Preview({ value, model, use, days, mode, busy, onStart }) {
  const [accepted, accept] = useState(false);
  const until = Date.parse(value.expires_at);
  const [expired, setExpired] = useState(() => Boolean(until && Date.now() >= until));
  const heading = useRef(null);
  useEffect(() => {
    if (!until) return;
    const timer = setTimeout(() => { setExpired(true); accept(false); }, Math.max(0, until - Date.now()));
    return () => clearTimeout(timer);
  }, [until]);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "nearest" });
  }, []);
  useEffect(() => { if (!value.can_start) accept(false); }, [value.can_start]);
  const screen = use.use === "screen";
  const ceiling = Number(value.inherited_actions || 0) + value.count - (value.observations || 0);
  const shortfall = !screen && value.target && ceiling < value.target ? value.target - ceiling : 0;
  return html`<section class="cal-preview" aria-labelledby="cal-preview-title">
    <h3 id="cal-preview-title" ref=${heading} tabIndex=${-1}>本次回放预览</h3>
    <p class="small muted">${t`${model} · ${use.name} · ${windowLabel(days)}`}</p>
    ${!screen && modeName(mode) && html`<p class="small"><strong>${modeName(mode)}</strong></p>`}
    <${Metrics} items=${[
      [screen || value.inherited == null ? t("历史样本") : t("本批新增样本"), number(value.count)], [t("调用尝试上限"), number(value.calls)],
      [t("预计输入 tokens"), number(value.tokens)], [t("预计费用"), cost(value.usd)],
      ...(use.use === "screen" ? [[t("重要新闻样本"), number(value.protected)]] :
        [[t("无现成标签"), number(value.unlabeled)]]),
      ...(!screen && value.inherited != null ? [
        [t("累计继承样本"), number(value.inherited)], [t("沿用人工标签"), number(value.inherited_labels)],
        [t("旧批拟提速样本"), number(value.inherited_actions)], [t("拟提速样本门槛"), number(value.target)],
      ] : []),
      ...(use.use === "expedite" ? [[t("仅观察样本"), number(value.observations)]] : []),
    ]} />
    ${screen ? html`<p class="small muted">初筛使用已留存的标准初筛结果作参照。抽样优先给重要新闻留出约 60% 的名额。</p>`
      : html`<p class="small muted">盲评会选入没有现成标签的拟提速样本，并混入最多 20 条对照样本。</p>
        ${modeName(mode) && html`<p class="small muted">严格按同一型号、用途和规则累计。旧样本去重，已有人工标签保留。AI 评审在回放后另行确认。</p>`}`}
    ${shortfall > 0 && html`<p class="small cal-notice">${t`即使本次所有可验收的新样本都拟提速，仍至少缺 ${number(shortfall)} 条。建议扩大范围或等新样本，也可以继续做诊断。`}</p>`}
    <p class="small">${value.rule}</p>
    ${value.note && html`<p class="small">${value.note}</p>`}
    ${value.reason && html`<p class="small">${value.reason}</p>`}
    ${expired ? html`<p class="small down" role="status">预览已过期，请重新预览。</p>` : value.can_start && html`
      <p class="small">启动后会把所选历史新闻及必要的历史查证摘录发送给该型号的供应商，可能产生 API 费用。回放不会改动实时新闻流程、计划或订单。</p>
      <p class="small muted">${t`请在 ${dateTime(value.expires_at)} 前确认。本页费用为估算，实际账单以供应商为准。`}</p>
      <label class="cal-confirm">
        <input type="checkbox" checked=${accepted} disabled=${busy} onChange=${(event) => accept(event.target.checked)} />
        <span>我同意发送上述材料，并接受供应商可能收取的费用。</span>
      </label>
      <button type="button" class="btn primary" disabled=${busy || !accepted} onClick=${() => onStart(value)}>
        确认并启动回放</button>`}
  </section>`;
}

function ReplaySetup({ status, stats, selection, setSelection, extension, clearExtension, onStarted }) {
  const [choice, setChoice] = useState("");
  const [mode, setMode] = useState(modeName(extension?.mode) ? extension.mode : "mixed");
  const [days, setDays] = useState(extension ? 0 : 30);
  const [limit, setLimit] = useState("300");
  const [busy, setBusy] = useState("");
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState("");
  const gate = useRef(false);
  useEffect(() => { setPreview(null); setError(""); }, [selection]);
  const models = stats?.providers.flatMap((provider) =>
    provider.models.map((model) => ({ ...model, provider: provider.label, ready: provider.has_key }))) || [];
  const configured = models.filter(({ ready }) => ready);
  const model = extension?.model || choice || (configured.some(({ id }) => id === status.model) ? status.model : configured[0]?.id)
    || status.model;
  const modelName = models.find(({ id }) => id === model);
  const use = status.uses.find((row) => row.use === selection);
  const fingerprint = JSON.stringify([model, selection, days, limit, mode, extension?.id]);
  const token = preview?.fingerprint === fingerprint ? preview.value : null;
  const change = (apply) => {
    setPreview(null);
    setError("");
    apply();
  };
  const estimate = async (event) => {
    event.preventDefault();
    if (!model || !use || !safeLimit(limit) || status.busy || gate.current) return;
    gate.current = true;
    setBusy("preview");
    setPreview(null);
    setError("");
    try {
      const value = await api.post(`${BASE}/preview`, {
        model, use: selection, days, limit: Number(limit),
        ...(selection !== "screen" && status.review_modes ? { mode } : {}),
      });
      setPreview({ fingerprint, value });
    } catch (problem) {
      setError(problem.message);
    } finally {
      gate.current = false;
      setBusy("");
    }
  };
  const launch = async (value) => {
    if (gate.current || status.busy || value !== token || !value.can_start || modelName?.ready === false ||
        Date.now() >= Date.parse(value.expires_at)) return;
    gate.current = true;
    setBusy("start");
    setError("");
    setPreview(null);
    try {
      const run = await api.post(`${BASE}/start`, { token: value.token });
      onStarted(run);
    } catch (problem) {
      setError(problem.message);
    } finally {
      gate.current = false;
      setBusy("");
    }
  };
  return html`<section id="replay-setup" class="cal-anchor" tabindex="-1" aria-label="准备历史回放">
    <${Card} class="cal-setup" title="准备历史回放" icon="clock"
      sub="先核对样本、调用上限和费用，再确认是否启动。预览本身不调用模型。">
      <form class="stack" onSubmit=${estimate}>
        ${extension && html`<div class="cal-notice cal-extension">
          <div><p><strong>为原报告增量补样</strong></p><p class="small">${t`沿用 ${extension.model} 的「${extension.name}」用途，只回放未收录的样本。`}</p></div>
          <button type="button" class="btn small ghost" disabled=${Boolean(busy)} onClick=${() => change(clearExtension)}>退出增量补样</button>
        </div>`}
        <div class="cal-fields">
          <label class="field"><span class="label">决策模型型号</span>
            <select class="select" value=${model} disabled=${Boolean(busy) || Boolean(extension) || !models.length}
              onChange=${(event) => change(() => setChoice(event.target.value))}>
              ${!modelName && html`<option value=${model}>${model}</option>`}
              ${models.map((entry) => html`<option key=${entry.id} value=${entry.id}>${
                entry.ready ? t`${entry.provider} · ${entry.model}` : t`${entry.provider} · ${entry.model}（未配置密钥）`
              }</option>`)}
            </select>
          </label>
          <label class="field"><span class="label">回放用途</span>
            <select class="select" value=${selection} disabled=${Boolean(busy) || Boolean(extension)}
              onChange=${(event) => change(() => setSelection(event.target.value))}>
              ${status.uses.filter(({ use: key }) => REPLAY_USES.has(key)).map((row) =>
                html`<option key=${row.use} value=${row.use}>${row.name}</option>`)}
            </select>
          </label>
          <fieldset class="cal-range">
            <legend class="label">日期范围</legend>
            <div class="cal-range-options">${WINDOWS.map(([value, label]) => html`<label key=${value} class=${value === days ? "selected" : ""}>
              <input type="radio" name="cal-date-range" value=${value} checked=${value === days} disabled=${Boolean(busy)}
                onChange=${() => change(() => setDays(value))} /><span>${label}</span></label>`)}</div>
          </fieldset>
          <label class="field"><span class="label">样本上限</span>
            <input class="input" type="number" inputmode="numeric" min="20" max="1000" step="1" required
              value=${limit} disabled=${Boolean(busy)} aria-describedby="cal-limit-hint"
              onInput=${(event) => change(() => setLimit(event.target.value))} />
            <span id="cal-limit-hint" class="hint">每次最多选 20 至 1,000 条。实际样本数以预览为准。</span>
          </label>
        </div>
        ${selection !== "screen" && status.review_modes && html`<${ReviewModes} name="cal-setup-mode"
          mode=${mode} disabled=${Boolean(busy) || status.busy} onChange=${(next) => change(() => setMode(next))} />`}
        ${modelName && !modelName.ready && html`<p class="small muted">此供应商尚未配置密钥，可以预览，不能启动回放。 <a href="#/models">打开模型配置</a></p>`}
        ${!stats && html`<p class="small muted">尚未读取型号清单，暂不能选择其他型号。</p>`}
        ${status.busy && html`<p class="small" role="status">已有回放或 AI 评审在运行，结束后可准备下一次回放。</p>`}
        <div class="cal-actions">
          <button type="submit" class="btn ${token ? "" : "primary"}" disabled=${Boolean(busy) || status.busy || !use || !safeLimit(limit)}>
            ${busy === "preview" ? html`<span class="spinner"></span>` : html`<${Icon} name="search" />`}预览样本与费用</button>
        </div>
        ${busy === "start" && html`<p class="small" role="status">正在启动回放…</p>`}
        ${error && html`<p class="small down" role="alert">${error}</p>`}
      </form>
      ${token && html`<${Preview} key=${token.token} value=${{ ...token, can_start: token.can_start &&
        !status.busy && modelName?.ready !== false }}
        model=${model} use=${use} days=${days} mode=${status.review_modes ? mode : null} busy=${Boolean(busy)} onStart=${() => launch(token)} />`}
    <//>
  </section>`;
}

// The evidence is plain text. The fixed markers also recognize reports saved in the other language.
const EARLIER_REPORT = /\n\n(?:选中的早前报道|Selected earlier coverage)\r?\n/;
const NUMERIC = /[+−-]?[\p{N}]+(?:[.,:/-][\p{N}]+)*(?:%|％)?/gu;
const TERMS = /[+−-]?[\p{N}]+(?:[.,:/-][\p{N}]+)*(?:%|％)?|\p{Script=Han}|[\p{L}\p{M}]+|[\s\S]/gu;
const CLUES = /[+−-]?[\p{N}]+(?:[.,:/-][\p{N}]+)*(?:%|％)?|终止|撤回|否认|推迟|批准|上调|下调|取消|更正|收购|减持|增持|指引|\b(?:withdraw(?:n|al)?|den(?:ied|ial)|delay(?:ed)?|approv(?:ed|al)|cut|rais(?:ed|es)|cancel(?:led|ed)?|correct(?:ion|ed)|acquisit(?:ion|ions)|guidance)\b/giu;
const MAX_TERMS = 700;
const meaningful = (text) => [...text.matchAll(TERMS)].filter(([term]) => /[\p{L}\p{N}]/u.test(term));
const positions = (matches) => matches.map(({ 0: value, index }) => [index, index + value.length]);

function evidenceMarks(earlier, current) {
  const left = meaningful(earlier);
  const right = meaningful(current);
  if (left.length > MAX_TERMS || right.length > MAX_TERMS) {
    return [positions([...earlier.matchAll(CLUES)]), positions([...current.matchAll(CLUES)]), true];
  }
  const normal = (terms) => terms.map(([text]) => text.normalize("NFKC").toLowerCase());
  const a = normal(left), b = normal(right);
  const kept = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      kept[i][j] = a[i] === b[j] ? kept[i + 1][j + 1] + 1 : Math.max(kept[i + 1][j], kept[i][j + 1]);
    }
  }
  const oldMarks = [], newMarks = [];
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { i++; j++; }
    else if (i < a.length && (j === b.length || kept[i + 1][j] >= kept[i][j + 1])) oldMarks.push(left[i++]);
    else newMarks.push(right[j++]);
  }
  return [positions(oldMarks), positions(newMarks), false];
}

function marked(text, spans) {
  const grouped = [];
  for (const [start, stop] of spans) {
    const group = grouped.at(-1);
    if (group && /^\s?$/u.test(text.slice(group[1], start))) group[1] = stop;
    else grouped.push([start, stop]);
  }
  let end = 0;
  const fragments = grouped.flatMap(([start, stop]) => {
    const before = text.slice(end, start);
    end = stop;
    return [before, html`<mark key=${start} class=${[...text.slice(start, stop).matchAll(NUMERIC)].length ? "cal-number" : ""}>${text.slice(start, stop)}</mark>`];
  });
  fragments.push(text.slice(end));
  return fragments;
}

function CaseEvidence({ use, detail }) {
  const [current, earlier] = useMemo(() => {
    if (use === "same_story") {
      const split = EARLIER_REPORT.exec(detail);
      if (split) return [detail.slice(0, split.index), detail.slice(split.index + split[0].length)];
    }
    if (use === "research") {
      const at = detail.indexOf("\n\n");
      if (at !== -1) return [detail.slice(0, at), detail.slice(at + 2)];
    }
    return [detail];
  }, [detail, use]);
  const [oldMarks, newMarks, limited] = useMemo(() => earlier
    ? evidenceMarks(earlier, current) : [[], positions([...current.matchAll(CLUES)]), true], [current, earlier]);
  if (use === "screen") return html`<p class="cal-case-detail">${detail}</p>`;
  return html`<div class="cal-evidence">
    <p class="small muted">${limited ? t("高亮数字和关键词，帮助定位证据。请结合原文判断。")
      : t("高亮两份材料中不同的文字，有下划线的部分含数字。事实是否变化仍需结合原文判断。")}</p>
    <div class=${earlier ? "cal-evidence-columns" : ""}>
      ${earlier && html`<div class="cal-evidence-old">
        <h5>${use === "research" ? t("当时的查证备忘") : t("选中的早前报道")}</h5>
        <p class="cal-case-detail">${marked(earlier, oldMarks)}</p>
      </div>`}
      <div class="cal-evidence-new">
        ${earlier && html`<h5>当前报道</h5>`}
        <p class="cal-case-detail">${marked(current, newMarks)}</p>
      </div>
    </div>
    <details class="plan-more"><summary>完整原文</summary><p class="cal-case-detail">${detail}</p></details>
  </div>`;
}

function BlindReview({ run, busy, onLabel }) {
  const pending = run.pending?.[0];
  const heading = useRef(null);
  const previous = useRef(pending?.key);
  useEffect(() => {
    if (previous.current && previous.current !== pending?.key) heading.current?.focus();
    previous.current = pending?.key;
  }, [pending?.key]);
  const remaining = run.human_pending ?? run.pending_count;
  if (!remaining || run.can_label === false || isWorking(run) ||
      ["cancelled", "interrupted", "failed", "diagnostic"].includes(run.state)) return null;
  return html`<section class="cal-review" aria-labelledby="cal-review-title">
    <div class="cal-report-heading">
      <h3 id="cal-review-title">逐条盲评</h3>
      <${Chip} outline>${t`还剩 ${number(remaining)} 条`}<//>
    </div>
    <p class="small">只根据当时的材料作答。评审期间隐藏模型答案和抽查原因。选“无法判断”会按不允许提速处理。</p>
    ${pending ? html`
      <article class="cal-case" key=${pending.key} aria-live="polite">
        <div class="small muted"><time datetime=${pending.at}>${dateTime(pending.at)}</time></div>
        <h4 ref=${heading} tabIndex=${-1}>${pending.title}</h4>
        <p class="cal-question">${QUESTIONS[run.use]}</p>
        <${CaseEvidence} use=${run.use} detail=${pending.detail || ""} />
        <div class="row wrap cal-actions">
          <button type="button" class="btn" disabled=${busy} onClick=${() => onLabel(pending.key, true)}>允许提速</button>
          <button type="button" class="btn" disabled=${busy} onClick=${() => onLabel(pending.key, false)}>不允许提速</button>
          <button type="button" class="btn ghost" disabled=${busy} onClick=${() => onLabel(pending.key, null)}>无法判断</button>
        </div>
      </article>` : html`<p class="small muted">暂时没有可显示的待评案例，请刷新记录。</p>`}
  </section>`;
}

function ErrorCases({ run }) {
  if (isWorking(run) || run.pending_count || run.human_pending || !run.errors) return null;
  const errors = run.errors;
  const decision = (allow) => allow ? t("允许提速") : t("不允许提速");
  return html`<details class="plan-more cal-errors">
    <summary>${t`错误案例（${errors.length + (run.more_errors || 0)} 条）`}</summary>
    ${!errors.length && html`<p class="small muted">没有可显示的错误案例。</p>`}
    ${errors.map((item) => html`<article class="cal-case" key=${item.key}>
      <div class="small muted"><time datetime=${item.at}>${dateTime(item.at)}</time></div>
      <h4>${item.title}</h4>
      <p class="small">${t`应有判断：${decision(item.expected)}。模型判断：${decision(item.actual)}。`}</p>
      <${CaseEvidence} use=${run.use} detail=${item.detail || ""} />
    </article>`)}
    ${run.more_errors > 0 && html`<p class="small muted">${t`还有 ${run.more_errors} 条错误案例未在此显示。`}</p>`}
  </details>`;
}


function AIReviewPreview({ preview, mode, busy, canStart, onStart }) {
  const [accepted, accept] = useState(false);
  const until = Date.parse(preview.expires_at);
  const [expired, expire] = useState(() => Boolean(until && Date.now() >= until));
  const heading = useRef(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "nearest" });
  }, []);
  useEffect(() => {
    if (!until) return;
    const timer = setTimeout(() => { expire(true); accept(false); }, Math.max(0, until - Date.now()));
    return () => clearTimeout(timer);
  }, [until]);
  return html`<section class="cal-preview cal-ai-preview" aria-labelledby="cal-ai-preview-title">
    <h4 id="cal-ai-preview-title" ref=${heading} tabIndex=${-1}>AI 盲审预览</h4>
    <p class="small muted">${modeName(mode)}</p>
    ${preview.models?.length > 0 && html`<p class="small">${t`评审型号为 ${preview.models.join(" · ")}。`}</p>`}
    <${Metrics} items=${[
      [t("待 AI 评审样本"), number(preview.count)], [t("调用尝试上限"), number(preview.calls)],
      [t("预计总 tokens（含输出）"), number(preview.tokens)], [t("单次输出 tokens 上限"), number(preview.max_output_tokens)],
      [t("预计费用"), cost(preview.usd)],
    ]} />
    ${preview.routes?.some((route) => route.length > 0) && html`<details class="plan-more">
      <summary>查看评审调用路径</summary>
      <ul class="cal-list small">${preview.routes.map((route, index) => route.length > 0 && html`<li key=${index}>
        ${t`${preview.models?.[index] || "—"} 依次尝试 ${route.join(" → ")}`}</li>`)}</ul>
    </details>`}
    ${preview.metered && html`<p class="cal-notice small">所选评审中有非订阅线路，可能按用量计费。费用按无缓存的 API 等价价格估算。</p>`}
    ${preview.note && html`<p class="small">${preview.note}</p>`}
    ${preview.reason && html`<p class="small">${preview.reason}</p>`}
    ${expired ? html`<p class="small down" role="status">预览已过期，请重新预览。</p>` : preview.can_start && html`
      <p class="small">启动后会向所列路线发送本次历史报道和必要的对照材料。AI 盲审看不到回放结论或已有人工标签，可能产生调用费用。</p>
      <p class="small muted">${t`请在 ${dateTime(preview.expires_at)} 前确认。本页费用为估算，实际账单以供应商为准。`}</p>
      <label class="cal-confirm">
        <input type="checkbox" checked=${accepted} disabled=${busy || !canStart} onChange=${(event) => accept(event.target.checked)} />
        <span>我同意发送上述材料，并接受供应商可能收取的费用。</span>
      </label>
      <button type="button" class="btn primary" disabled=${busy || !canStart || !accepted}
        onClick=${() => onStart(preview)}>确认并启动 AI 盲审</button>`}
  </section>`;
}

function AIReviewStatus({ ai, busy, onCancel }) {
  if (!AI_STATES[ai?.state]) return null;
  const running = ai.state === "running";
  return html`<section class="cal-ai-status" aria-labelledby="cal-ai-status-title">
    <h3 id="cal-ai-status-title">${AI_STATES[ai.state]}</h3>
    ${ai.models?.length > 0 && html`<p class="small muted">${ai.models.join(" · ")}</p>`}
    ${running && html`<div class="cal-progress">
      <progress max=${Math.max(1, ai.total)} value=${ai.calls} aria-label="AI 评审调用进度"></progress>
      <span class="small">${t`已尝试 ${number(ai.calls)} / ${number(ai.total)} 次调用`}</span>
      <button type="button" class="btn small" disabled=${busy} onClick=${onCancel}>取消 AI 评审</button>
    </div>`}
    <${Metrics} items=${[
      [t("调用尝试"), `${number(ai.calls)} / ${number(ai.total)}`], [t("有回执的总 tokens"), number(ai.tokens)],
      [t("已获 AI 参考标签"), number(ai.reviewed)], [t("AI 调用错误"), number(ai.errors)],
      ...(!running ? [[t("评审一致"), number(ai.agreed)], [t("存在分歧"), number(ai.disputed)],
        [t("随机抽查"), number(ai.audit)]] : []),
    ]} />
    ${ai.state === "failed" || ai.state === "interrupted" ? html`
      <p class="small">如需重试，请重新预览。也可以选择完全人工，已有人工标签会保留。</p>` : null}
    ${ai.state === "cancelled" && html`<p class="small">评审已停止。供应商可能对已发出的调用计费。</p>`}
  </section>`;
}

function ReportFeasibility({ run, busy, onExtend, onDiagnose }) {
  if (run.use === "screen" || isWorking(run) || (!run.early_stop && !(run.shortfall > 0) && !run.can_extend)) return null;
  return html`<div class="cal-notice cal-feasibility">
    <h3>${run.early_stop ? t("已确定本批无法达标") : t("先补足可验收样本")}</h3>
    ${run.shortfall > 0 && html`<p>${t`距离 ${number(run.target)} 条拟提速样本的门槛还缺 ${number(run.shortfall)} 条。继续评现有案例不会增加样本数量。`}</p>`}
    ${run.early_stop && html`<p>${run.diagnose
      ? t("本批已进入自愿诊断。现有错误记录保留，诊断结果不能用于启用。")
      : t("如需排查原因，可以继续诊断。")}</p>`}
    ${run.early_stop && !run.diagnose && !run.can_extend && html`<p class="small">现有误判会保留。按同一规则补样也无法消除这些误判。</p>`}
    ${run.can_extend && html`<p class="small">补样只回放同型号、用途和规则下的新增样本，会保留已有人工判断。建议扩大日期范围，或等新新闻积累后再预览。</p>`}
    <div class="cal-actions">
      ${run.can_extend && html`<button type="button" class="btn primary" disabled=${busy} onClick=${onExtend}>准备增量补样</button>`}
      ${run.early_stop && !run.diagnose && run.can_review && html`<button type="button" class="btn" disabled=${busy}
        onClick=${onDiagnose}>继续诊断</button>`}
    </div>
  </div>`;
}

function ReportReview({ run, busy, stationBusy, pendingMode, preview, onMode, onPreview, onStart, onLabel }) {
  if (run.use === "screen" || isWorking(run) || (run.early_stop && !run.diagnose)) return null;
  const newWorkflow = Boolean(modeName(run.mode));
  const pending = run.human_pending ?? run.pending_count;
  const canLabel = Boolean(pending && (run.can_label ?? true));
  const canReview = newWorkflow && run.can_review;
  if (!canReview && !canLabel) return null;
  const content = html`<div class="cal-review-flow">
    ${canReview && html`<section class="cal-mode-panel" aria-labelledby="cal-mode-title">
      <h3 id="cal-mode-title">设定或切换本报告的评审方式</h3>
      <p class="small">切换方式会保留本报告已有的人工标签。</p>
      <${ReviewModes} name="cal-report-mode" mode=${pendingMode || run.mode} disabled=${busy || stationBusy} onChange=${onMode} />
      ${run.mode === "mixed" && html`<p class="small muted">随机抽查 AI 一致样本的 10%，向上取整且至少 10 条。少于 10 条时全查。发现漏判时追加人工复核。</p>`}
      ${run.mode !== "manual" && run.ai?.state !== "done" && html`<div class="cal-actions">
        <button type="button" class="btn" disabled=${busy || stationBusy} onClick=${onPreview}>预览 AI 盲审与费用</button>
      </div>`}
    </section>`}
    ${preview && html`<${AIReviewPreview} key=${preview.token} preview=${preview} mode=${run.mode}
      busy=${busy} canStart=${!stationBusy && canReview && run.mode !== "manual"} onStart=${onStart} />`}
    ${canLabel && html`<${BlindReview} run=${run} busy=${busy || stationBusy} onLabel=${onLabel} />`}
  </div>`;
  return run.shortfall > 0 && !run.diagnose
    ? html`<details class="plan-more cal-voluntary"><summary>仍想评审本批，用于诊断</summary>${content}</details>`
    : content;
}

function ReportSources({ run, onOpen }) {
  if (!run.inherited || !run.sources?.length) return null;
  return html`<details class="plan-more cal-sources">
    <summary>构成累计报告的批次</summary>
    <ul class="cal-list">
      ${run.sources.map((batch) => html`<li key=${batch.id}>
        <span>${t`${dateTime(batch.started_at)} · ${windowLabel(batch.days)} · ${number(batch.cases)} 条`}</span>
        ${batch.id === run.id ? html`<${Chip} outline>本批<//>`
          : html`<button type="button" class="btn small ghost" onClick=${() => onOpen(batch.id)}>查看旧批报告</button>`}
      </li>`)}
    </ul>
  </details>`;
}

function RunReport({ record, detail, stationBusy, onChanged, onClose, onExtend, onOpen }) {
  const [saved, setSaved] = useState(null);
  const [preview, setPreview] = useState(null);
  const [pendingMode, setPendingMode] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const gate = useRef(false);
  const detailed = detail.data?.id === record.id || saved?.data.id === record.id;
  const run = saved && (detail.data?.id !== record.id || saved.at >= detail.at) ? saved.data
    : detail.data?.id === record.id ? detail.data : record;
  const running = run.state === "running";
  const working = isWorking(run);
  const finish = async (action, body = {}) => {
    if (gate.current) return;
    gate.current = true;
    setBusy(action);
    setError("");
    if (action === "mode") setPendingMode(body.mode);
    if (action !== "label") setPreview(null);
    try {
      const updated = await api.post(`${runPath(run.id)}/${action}`, body);
      if (action === "review/preview") { setPreview(updated); return; }
      setSaved({ at: Date.now(), data: { ...run, pending: undefined, errors: undefined, ...updated } });
      if (action !== "label" || !updated.pending_count) onChanged();
      if (action === "activate" || action === "rollback") {
        toast({ title: action === "activate" ? t("此用途已正式启用") : t("此用途已退回试运行"), icon: "check", tone: "good" });
      }
      if (action !== "label") detail.reload();
    } catch (problem) {
      setError(problem.message);
    } finally {
      setPendingMode("");
      gate.current = false;
      setBusy("");
    }
  };
  const startAI = (entry) => {
    if (stationBusy || working || !entry.can_start || entry !== preview || Date.now() >= Date.parse(entry.expires_at)) return;
    finish("review/start", { token: entry.token });
  };
  return html`<div id="replay-report" class="cal-anchor" tabindex="-1">
    <${Card} class="cal-report" title="回放报告" icon="doc"
      sub=${t`${run.name} · ${run.model} · ${windowLabel(run.days)} · ${dateTime(run.started_at)}`}
      actions=${html`<div class="row wrap cal-actions">
        <button type="button" class="btn small ghost" disabled=${detail.loading || Boolean(busy)} onClick=${detail.reload}>刷新</button>
        <button type="button" class="btn small ghost" onClick=${onClose}>关闭报告</button>
      </div>`}>
      <div class="cal-report-heading" role="status">
        <${Chip} icon=${run.state === "passed" ? "check" : "clock"} outline=${run.state !== "passed"}>${STATES[run.state]}<//>
        ${run.active && html`<${Chip} icon="check">已正式启用<//>`}
        <span class="small">${run.message}</span>
      </div>
      ${running && html`<div class="cal-progress">
        <progress max=${Math.max(1, run.total)} value=${run.done} aria-label="回放进度"></progress>
        <span class="small">${t`已处理 ${number(run.done)} / ${number(run.total)} 条`}</span>
        <button type="button" class="btn small" disabled=${Boolean(busy)} onClick=${() => finish("cancel")}>取消回放</button>
      </div>`}
      <${ReportFeasibility} run=${run} busy=${Boolean(busy)} onExtend=${() => onExtend(run)}
        onDiagnose=${() => finish("mode", { mode: run.mode || "mixed", diagnose: true })} />
      <${Metrics} items=${[
        [t("已处理样本"), `${number(run.done)} / ${number(run.total)}`], [t("调用尝试"), number(run.calls)],
        [t("有回执的输入 tokens"), number(run.used_tokens)], [t("调用不可用"), number(run.unavailable)],
        [t("可评估样本"), number(run.valid)],
        ...(run.use === "screen" ? [[t("评价参照"), t("标准初筛")]] : modeName(run.mode) ? [
          [t("评审方式"), modeName(run.mode)], [t("已有人评标签"), number(run.human)],
          [run.early_stop && !run.diagnose ? t("未评人工样本") : t("待人工评审"),
            number(run.early_stop && !run.diagnose ? run.remaining : run.human_pending)],
          [t("累计继承样本"), number(run.inherited)],
          [t("沿用人工标签"), number(run.inherited_labels)],
        ] : [[t("盲评进度"), `${number(run.labeled)} / ${number(run.required)}`]]),
        ...(!run.pending_count ? [[t("拟提速"), number(run.actions)]] : []),
        ...(run.use === "screen" ? [[t("重要新闻样本"), number(run.protected)]] : []),
        ...(run.use === "expedite" ? [[t("仅观察样本"), number(run.observations)],
          [t("仅观察条件下拟直送"), number(run.observed_actions)]] : []),
        ...(!run.pending_count ? [[t("错误提速"), number(run.wrong)]] : []),
      ]} />
      <${ReportSources} run=${run} onOpen=${onOpen} />
      <div class="cal-report-rule"><h3>验收门槛</h3><p>${run.rule}</p></div>
      <${AIReviewStatus} ai=${run.ai} busy=${Boolean(busy)} onCancel=${() => finish("cancel")} />
      ${detailed && html`<${ReportReview} run=${run} busy=${Boolean(busy)} stationBusy=${stationBusy} pendingMode=${pendingMode} preview=${preview}
        onMode=${(mode) => finish("mode", { mode })} onPreview=${() => finish("review/preview")}
        onStart=${startAI} onLabel=${(key, allow) => finish("label", { key, allow })} />`}
      ${detailed && ["passed", "rejected", "insufficient", "diagnostic"].includes(run.state) && html`<${ErrorCases} run=${run} />`}
      ${busy === "review/preview" && html`<p class="small" role="status">正在准备 AI 盲审预览…</p>`}
      ${busy === "review/start" && html`<p class="small" role="status">正在启动 AI 盲审…</p>`}
      ${run.issued_at && html`<p class="small muted">${t`最近一次正式启用：${dateTime(run.issued_at)}`}</p>`}
      ${!working && html`<div class="cal-mode-actions">
        ${run.can_activate || run.can_rollback ? html`
          <p class="small">${t`这项设置只影响 ${run.model} 的「${run.name}」用途。`}</p>
          <div class="row wrap cal-actions">
            ${run.can_activate && !run.active && html`<button type="button" class="btn primary" disabled=${Boolean(busy)} onClick=${() => finish("activate")}>正式启用</button>`}
            ${run.can_rollback && html`<button type="button" class="btn" disabled=${Boolean(busy)} onClick=${() => finish("rollback")}>退回试运行</button>`}
          </div>` : run.state === "passed" && html`<p class="small muted">报告已达标，当前设置下无法正式启用。请核对当前型号和用途状态。</p>`}
      </div>`}
      ${(error || detail.error) && html`<p class="small down" role="alert">${error || detail.error.message}</p>`}
    <//>
  </div>`;
}

function History({ runs, selected, onSelect }) {
  return html`<${Card} class="cal-history" icon="clock" title="回放历史" sub="最近的回放记录，选择一条查看进度、盲评和报告。">
    ${runs.length ? html`<ul class="cal-history-list">
      ${runs.map((run) => html`<li key=${run.id}>
        <button type="button" class="cal-history-item" aria-current=${run.id === selected ? "true" : undefined} onClick=${() => onSelect(run.id)}>
          <span><b>${run.name}</b><span class="small muted">${t`${run.model} · ${windowLabel(run.days)} · ${dateTime(run.started_at)}`}</span>
            ${run.inherited > 0 && html`<span class="small muted">${t`累计含 ${number(run.inherited)} 条旧样本`}</span>`}</span>
          <${Chip} outline=${run.state !== "passed"}>${run.active ? t("已正式启用")
            : run.ai?.state === "running" ? AI_STATES.running : STATES[run.state]}<//>
          <${Icon} name="chevron" size=${14} />
        </button>
      </li>`)}
    </ul>` : html`<p class="small muted">还没有回放记录。</p>`}
  <//>`;
}

export function CalibrationPage({ focusUse }) {
  const [selection, setSelection] = useState(REPLAY_USES.has(focusUse) ? focusUse : "screen");
  const [opened, open] = useState(undefined);
  const [extension, setExtension] = useState(null);
  const [created, setCreated] = useState(null);
  const status = useAsync(() => api.get(BASE), []);
  const models = useAsync(() => api.get("/models"), []);
  const active = status.data?.runs.find(isWorking);
  const shown = opened === undefined ? active?.id : opened;
  const detail = useAsync(() => shown ? api.get(runPath(shown)) : Promise.resolve(null), [shown]);
  const record = status.data?.runs.find(({ id }) => id === shown) || (created?.id === shown ? created : null) ||
    (detail.data?.id === shown ? detail.data : null);
  const scrollTarget = useRef("");
  const jump = (id) => {
    const target = document.getElementById(id);
    if (target) {
      scrollTarget.current = "";
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "start" });
    }
  };
  useEffect(() => {
    if (opened === undefined && active) open(active.id);
  }, [opened, active?.id]);
  useEffect(() => {
    if (scrollTarget.current && status.data) jump(scrollTarget.current);
  }, [status.data, record?.id, selection, extension?.id]);
  useEffect(() => {
    if (REPLAY_USES.has(focusUse)) {
      setExtension(null);
      setSelection(focusUse);
    }
    if (status.data?.uses.some(({ use }) => use === focusUse)) jump(`cal-use-${focusUse}`);
  }, [focusUse, Boolean(status.data)]);
  const show = (id) => {
    open(id);
    scrollTarget.current = "replay-report";
    if (shown === id) jump("replay-report");
  };
  const selectUse = (use) => {
    setExtension(null);
    setSelection(use);
    jump("replay-setup");
  };
  const extend = (run) => {
    setSelection(run.use);
    setExtension(run);
    if (extension?.id === run.id) jump("replay-setup");
    else scrollTarget.current = "replay-setup";
  };
  const refresh = () => { status.reload(); models.reload(); };
  const polling = Boolean(status.data?.busy || isWorking(record) || (detail.data?.id === shown && isWorking(detail.data)));
  const latest = useRef(null);
  latest.current = { status, detail, shown };
  useEffect(() => {
    if (!polling) return;
    const poll = () => {
      if (document.visibilityState !== "visible") return;
      const current = latest.current;
      if (!current.status.loading) current.status.reload();
      if (current.shown && !current.detail.loading &&
          (current.detail.data?.id !== current.shown || isWorking(current.detail.data))) {
        current.detail.reload();
      }
    };
    const timer = setInterval(poll, POLL_MS);
    document.addEventListener("visibilitychange", poll);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
    };
  }, [polling]);
  useLive(["settings"], () => { refresh(); if (shown) detail.reload(); }, 1500);
  return html`<div class="calibration-page stack loose">
    <div class="page-head">
      <div class="stack tight">
        <a class="cal-back small" href="#/models"><${Icon} name="chevron" size=${13} rotate=${180} />返回模型</a>
        <h1 class="page-title">新闻回放与校准</h1>
        <p class="page-sub">实时判断次数不计入验收。用本看板的历史新闻检验提速效果，达标后由你决定是否正式启用。</p>
      </div>
      <div class="row wrap cal-actions">
        <${ViewSwitch} />
        <button type="button" class="btn" disabled=${status.loading} onClick=${() => { refresh(); if (shown) detail.reload(); }}>
          <${Icon} name="refresh" />刷新</button>
      </div>
    </div>
    ${status.error && html`<p class="down" role="alert">${status.error.message}</p>`}
    ${status.data ? html`<div class="stack loose">
      <${ReplaySetup} key=${extension?.id || "new"} status=${status.data} stats=${models.data?.jev} selection=${selection} setSelection=${setSelection}
        extension=${extension} clearExtension=${() => setExtension(null)}
        onStarted=${(run) => { setExtension(null); setCreated(run); show(run.id); status.reload(); }} />
      ${record && html`<${RunReport} key=${record.id} record=${record} detail=${detail} stationBusy=${status.data.busy}
        onChanged=${refresh} onClose=${() => open(null)} onExtend=${extend} onOpen=${show} />`}
      ${shown && !record && html`<div id="replay-report" class="cal-anchor" tabindex="-1">
        <${Card} class="cal-report" title="回放报告" icon="doc">
          ${detail.error ? html`<p class="small down" role="alert">${detail.error.message}</p>` : html`<span class="spinner"></span>`}
          <div class="row wrap cal-actions">
            ${detail.error && html`<button type="button" class="btn small" onClick=${detail.reload}>重试</button>`}
            <button type="button" class="btn small ghost" onClick=${() => open(null)}>关闭报告</button>
          </div>
        <//>
      </div>`}
      <${UseStatus} status=${status.data} stats=${models.data?.jev} focusUse=${focusUse} onSelect=${selectUse}
        selection=${selection} onRun=${show} />
      <${History} runs=${status.data.runs} selected=${shown} onSelect=${show} />
      <${Card} title="回放如何影响看板" icon="info" fold="decision-calibration-notes"
        summary="回放只写回放记录。达标后，你可以单独启用一个用途，也可以退回试运行。">
        <p>历史回放不会重写新闻状态、触发研判、改计划或下单。试运行会对随后符合条件的实时新闻提问并计数，原流程照常处理。</p>
        <p>公告初判涉及已确认的事件狙击授权，请在模型高级设置管理。退出步骤的沿用线索只做观察。</p>
      <//>
    </div>` : status.loading && html`<div class="empty"><span class="spinner"></span></div>`}
  </div>`;
}
