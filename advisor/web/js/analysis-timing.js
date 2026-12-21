// Local elapsed times for queued analyses, including attempts that did not produce an advisory.
import { api } from "./api.js";
import { dateTime, integer, plain } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { Card, useAsync, useLive, useMeta } from "./ui.js";

const STAGES = {
  admission: t("准入检查"), sources: t("读取行情与资料"), preparation: t("整理研判材料"),
  reuse: t("检查查证复用"), model: t("模型阶段"), research: t("联网查证"), webpage: t("阅读网页"),
  judgment: t("首段判断"), parallel_writing: t("并行写作"), plan: t("操作计划"), horizon: t("长期研判"),
  validation: t("校验"), rewrite: t("重写"), model_call: t("模型调用"), plan_repair: t("局部补写"),
  draft_check: t("草稿核对"), edits: t("修订草稿"), save: t("保存研判"), alert: t("处理提醒"),
};
export const STATES = {
  queued: t("排队中"), running: t("进行中"), succeeded: t("已完成"), retry: t("待重试"),
  failed: t("失败"), cancelled: t("已取消"), interrupted: t("已中断"), timeout: t("超时"),
  skipped: t("已跳过"),
};
const seconds = (value) => value == null ? "—" : t`${plain(value, value < 1 ? 3 : 1)} 秒`;

const ISSUES = {
  rule: t("执行限制"), equity: t("正股买入限制"), options: t("期权执行限制"), replacement: t("长期看涨替代限制"),
  events: t("事件指令冲突"), exits: t("退出条件冲突"), exit_buy: t("退出与买入冲突"), boundary: t("事件判据"),
  review_judgment: t("核对意见（判断）"), review_plan: t("核对意见（计划）"), review_horizon: t("核对意见（长期）"),
};
const REWRITES = {
  requested: t("模型要求重写"), required: t("规则要求重写"), invalid_edit: t("局部修改不适用"), no_edit: t("没有可用修改"),
};

function reviewReasons(stage) {
  if (!stage.issue_counts && !stage.rewrite_causes) return null;
  const reasons = Object.entries(stage.issue_counts || {}).map(([code, count]) => `${ISSUES[code]} × ${count}`);
  if (stage.issues === 0) reasons.push(t("未发现问题"));
  if (stage.applied) reasons.push(t`已修改 ${stage.applied} 个字段`);
  for (const [code, parts] of Object.entries(stage.rewrite_causes || {})) {
    reasons.push([REWRITES[code], parts.map((part) => STAGES[part]).join(t("、"))].join(" · "));
  }
  return html`<div class="small muted">${t`第 ${stage.attempt} 轮`}${reasons.length ? " · " : ""}${reasons.join(" · ")}</div>`;
}

function callUsage(stage) {
  if (stage.name !== "model_call") return null;
  const parts = [
    stage.effort,
    stage.tokens != null ? t`${integer(stage.tokens)} tokens`
      : stage.partial_tokens != null ? t`已知部分用量 ${integer(stage.partial_tokens)} tokens` : t("用量未知"),
    stage.cache_read_tokens != null && t`缓存读取 ${integer(stage.cache_read_tokens)} tokens`,
    stage.cache_write_tokens != null && t`缓存写入 ${integer(stage.cache_write_tokens)} tokens`,
  ];
  return html`<div class="small muted">${parts.filter(Boolean).join(" · ")}</div>`;
}

export function AttemptTimes({ timing }) {
  if (!timing?.attempts?.length) return null;
  return html`<details class="ticket-basis"><summary>各次尝试耗时</summary>
    <div class="stack loose" style="margin-top: 10px">
      <div class="small muted">并行写作按实际经过时间计算。各阶段可能重叠。</div>
      ${timing.attempts.map((attempt) => html`<div class="stack tight" key=${attempt.id}>
        <b>${t`第 ${attempt.number} 次尝试`} · ${STATES[attempt.state] || attempt.state}</b>
        <div class="small muted">${dateTime(attempt.started_at)} · ${t`排队 ${seconds(attempt.queue_seconds)}`} ·
          ${t`执行 ${seconds(attempt.seconds)}`} · ${t`模型 ${seconds(attempt.model_seconds)}`}</div>
        ${attempt.stages.map((stage) => html`<div class="row between small" key=${stage.id}>
          <div>${STAGES[stage.name] || stage.name} ${stage.model || ""}${callUsage(stage)}${reviewReasons(stage)}</div>
          <span class="nowrap">${stage.state !== "succeeded" && (STATES[stage.state] || stage.state)} ${seconds(stage.seconds)}</span>
        </div>`)}
      </div>`)}
    </div></details>`;
}

function TimingFigures({ trigger, refreshedAt }) {
  const { data, error, reload } = useAsync(
    () => api.get(`/analysis-timing?trigger=${encodeURIComponent(trigger)}`), [trigger, refreshedAt]);
  useLive(["job", "alert"], reload, 2000);
  if (error) return html`<div class="note">${error.message} <button class="btn" onClick=${reload}>重试</button></div>`;
  if (!data) return html`<span class="spinner"></span>`;
  const alerts = data.news_to_alert_seconds;
  return html`<div class="stack">
    <div>${t`${data.job_count} 个任务，${data.unfinished_jobs} 个尚未完成`}</div>
    <div class="small">${t`尝试 ${data.attempts} 次，失败 ${data.failed_attempts} 次`}
      ${data.failure_rate != null && html` · ${t`失败率 ${plain(100 * data.failure_rate, 1)}%`}`}</div>
    ${data.model_seconds != null && html`<div class="small">${t`模型阶段累计 ${seconds(data.model_seconds)}`}</div>`}
    <div class="small">${t`从收到新闻到看板发出提醒，已记录 ${integer(alerts.count)} 次`}
      ${alerts.p50 != null && html` · P50 ${seconds(alerts.p50)} · P90 ${seconds(alerts.p90)}`}</div>
    <div class="small muted">各项统计在当前分组满 30 个实盘行情样本后显示比例或分位数。</div>
  </div>`;
}

export function TimingCard({ refreshedAt }) {
  const { triggers } = useMeta();
  const [trigger, setTrigger] = useState("");
  return html`<${Card} title="研判耗时" icon="clock" fold="analysis-timing" summary="近 30 天，在当前行情模式下入队的研判">
    <div class="stack">
      <label class="row wrap">触发原因 <select data-view-filter class="select" value=${trigger} onChange=${(e) => setTrigger(e.target.value)}>
        <option value="">全部</option>
        ${Object.entries(triggers || {}).map(([key, label]) => html`<option key=${key} value=${key}>${label}</option>`)}
      </select></label>
      <${TimingFigures} key=${trigger} trigger=${trigger} refreshedAt=${refreshedAt} />
    </div><//>`;
}
