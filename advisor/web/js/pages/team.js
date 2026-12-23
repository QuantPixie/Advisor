// The service as an investment team: who does what, what sets each role to work and whether that can
// end in an order, how far the reader lets orders go without them, their own desk, and a week's tally.

import { api } from "../api.js";
import { dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { cardLink, itemKey } from "../long-actions.js";
import { useState } from "../lib.js";
import { DECISION_MODE, ModelWorkflow } from "../model-workflow.js";
import { useWork, WorkLive } from "../progress.js";
import { Card, Chip, Empty, Icon, isSample, ReadError, Switch, toast, useAsync, useLive, useMeta, ViewSwitch } from "../ui.js";
import { PromptDrawer } from "../prompts.js";
import { ActivityTable } from "./activity.js";

const NEWS_STATUS = { new: t("待初筛"), noise: t("噪音"), triaged: t("已初筛"), analyzed: t("已研判"), weighed: t("对照计划后不重看"),
  pending: t("处理中") };
const WATCH_STATUS = { armed: t("等待公告"), decided: t("已判定"), void: t("已作废"), revoked: t("已撤销"), expired: t("已过期") };
const STANDING_STATUS = { armed: t("等待触发"), fired: t("已发出"), filled: t("已成交"), unfilled: t("未成交"), failed: t("没有提交"),
  unknown: t("结果未知"), void: t("已作废"), revoked: t("已撤销"), expired: t("已过期"), firing: t("正在提交"), replaced: t("已改单") };
const ALERT_LEVEL = { urgent: t("紧急"), notice: t("一般提醒"), digest: t("摘要"), info: t("信息") };
const ROLE_ICON = { lead: "chat", researcher: "news", planner: "target", trader: "trend", reader: "check" };

function tally(counts, labels) {
  const entries = Object.entries(counts || {}).filter(([, n]) => n > 0);
  return entries.length ? entries.map(([key, n]) => `${labels[key] || key} ${n}`).join(t("，")) : t("无");
}

function Tiers({ tiers }) {
  return html`<${Card} title="谁来执行" icon="shield" sub="默认由你执行。预授权需在设置中开启。"
    actions=${html`<a class="btn small" href="#/settings?group=trading">去设置<${Icon} name="chevron" size=${13} /></a>`}>
    <div class="grid thirds team-tiers">
      ${tiers.map((tier) => html`<div class=${`team-tier ${tier.active ? "active" : ""}`} key=${tier.key}>
        <div class="row between"><b>${tier.label}</b>${tier.active && html`<${Chip} icon="check">当前<//>`}</div>
        <div class="small muted">${tier.about}</div></div>`)}
    </div>
  <//>`;
}

/** What waits for the reader when they are the trader, with a small model's quick read of any stock. */
function Desk({ desk }) {
  const due = desk.pending.filter((item) => item.status === "due");
  const loose = desk.unattended.reduce((total, row) => total + (row.rest?.length || 0) + (row.confirm?.length || 0), 0);
  const [symbol, setSymbol] = useState(desk.symbols[0] || "");
  const [busy, setBusy] = useState(false);
  const [read, setRead] = useState(null);
  const reading = useWork(`brief:${symbol}`, busy);
  const brief = async () => {
    if (!symbol || busy) return;
    setBusy(true);
    try {
      setRead(await api.post(`/stocks/${encodeURIComponent(symbol)}/brief`));
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy(false);
    }
  };
  return html`<${Card} flush title="你的交易台" icon="target">
    <div class="feed">
      ${due.map((item) => html`<a class="feed-item" key=${`${item.symbol}-${item.step}`} href=${`#/stock/${item.symbol}?act=1`} onClick=${cardLink({ symbol: item.symbol, focus: itemKey(item.kind, item.step) })}>
        <div class="row between wrap" style="gap: 6px 12px"><span><b>${item.symbol}</b> · ${item.label}</span>
          <span class="btn small primary">去处理<${Icon} name="chevron" size=${13} /></span></div></a>`)}
      ${!due.length && html`<div class="feed-item small muted" style="cursor: default">暂无到期步骤</div>`}
      ${loose > 0 && html`<a class="feed-item small" href="#/">${t`还有 ${loose} 条价位线没有挂单、也没有预授权，到价时只会提醒你`}</a>`}
      ${desk.standing > 0 && html`<div class="feed-item small muted" style="cursor: default">${t`${desk.standing} 条预授权生效中`}</div>`}
      ${desk.watches.map((watch) => html`<a class="feed-item small" key=${`watch-${watch.id}`} href=${`#/stock/${watch.symbol}?act=1`} onClick=${cardLink({ symbol: watch.symbol, focus: itemKey("event", watch.event_id) })}>
        ${t`交易员盯着：${watch.symbol} · ${watch.what || watch.event_id}，${dateTime(watch.expires_at)} 前有效`}</a>`)}
    </div>
    ${!desk.symbols.length ? html`<div class="team-brief small muted">添加股票之后，这里可以用小模型快速提炼一只股票的要点。</div>`
      : html`<div class="team-brief stack tight">
      <div class="row wrap">
        <select class="select" value=${symbol} onChange=${(event) => { setSymbol(event.target.value); setRead(null); }} aria-label=${t("选择股票")}>
          ${desk.symbols.map((code) => html`<option key=${code} value=${code}>${code}</option>`)}</select>
        <button type="button" class="btn" disabled=${!symbol || busy} onClick=${brief}>
          ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="spark" size=${14} />`}快速提炼要点</button>
      </div>
      ${busy && html`<${WorkLive} told=${reading} label=${t("正在提炼要点…")} />`}
      ${read && !busy && html`<div class="stack tight">
        ${read.points.map((point, index) => html`<div key=${index}>· ${point.text}${point.bears_on && html` <span class="small muted">${t`（计划：${point.bears_on}）`}</span>`}</div>`)}
        <div><b>现在：</b>${read.now}</div>
        <div class="small muted">${isSample(read.model) ? t("内置示例，没有模型参与。") : t`${read.model} 根据现行计划和 ${read.news} 条近期重要消息写成；只是摘要，不保存，也不改变计划。`}
          <a href=${`#/stock/${read.symbol}?see=plan`}>打开计划</a></div>
      </div>`}
    </div>`}
  <//>`;
}

/** A role's switches: each only narrows what its tasks may do, and is saved as soon as it is changed. */
function Permissions({ role, onChanged }) {
  const [busy, setBusy] = useState("");
  const flip = async (key, on) => {
    setBusy(key);
    try {
      const mine = Object.fromEntries(role.permissions.map((row) => [row.key, row.on]));
      await api.put("/settings", { team: { permissions: { [role.key]: { ...mine, [key]: on } } } });
      onChanged();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy("");
    }
  };
  return html`<div class="stack tight team-permissions">
    ${role.permissions.map((row) => html`<label class="row top" key=${row.key} style="gap: 10px">
      <${Switch} checked=${row.on} label=${row.label} onChange=${(on) => busy || flip(row.key, on)} />
      <span><span style="font-weight: 550">${row.label}</span><span class="small muted"> · ${row.about}</span></span></label>`)}
  </div>`;
}

function RoleFigures({ role: { figures = [], detail } }) {
  if (!figures.length && !detail) return null;
  return html`<span class="team-figures">
    ${figures.map(({ label, value }) => html`<span key=${label}><span>${label}</span><b>${value}</b></span>`)}
    ${detail && html`<span class="muted">${detail}</span>`}
  </span>`;
}

function RoleCard({ role, activity, decisionNames, onPrompt, onChanged }) {
  return html`<${Card} title=${role.name} icon=${ROLE_ICON[role.key]} fold=${`team-role-${role.key}`}
    class=${`team-role team-${role.key}`} summary=${html`${role.note}<${RoleFigures} role=${role} />`} sub=${role.duty}>
    <div class="row small" style="gap:6px; margin-bottom: 10px"><span class=${`dot ${role.ready ? "live" : "warn"}`}></span>${role.note}</div>
    <${RoleFigures} role=${role} />
    <dl class="event-facts team-facts">
      <dt>能读</dt><dd>${role.reads}</dd>
      <dt>产出</dt><dd>${role.produces}</dd>
      <dt>对订单</dt><dd>${role.orders}</dd>
      ${role.models.length > 0 && html`<dt>标准模型</dt><dd>${role.models.map((model) => html`<div key=${model.task}>
        ${model.label}：${model.model || t("未分配")}${model.effort && html` <span class="muted">· ${model.effort}</span>`}
        ${model.problem && html` <span class="down small">${model.problem}</span>`}</div>`)}</dd>`}
      ${Object.keys(role.jev_modes).length > 0 && html`<dt>决策模型</dt><dd class="row wrap" style="gap:6px">
        ${Object.entries(role.jev_modes).map(([use, mode]) => html`<${Chip} key=${use} outline=${mode !== "on"}>${decisionNames[use] || use} · ${DECISION_MODE[mode]}<//>`)}</dd>`}
    </dl>
    ${(role.permissions.length > 0 || role.prompt) && html`<div class="stack tight" style="margin-top: 12px">
      <div class="row between wrap"><b class="small">权限与共同提示词</b>
        ${role.prompt && html`<button type="button" class="btn small" onClick=${() => onPrompt(role.prompt)}>
          <${Icon} name="edit" size=${13} />共同提示词</button>`}</div>
      ${role.permissions.length > 0 && html`<${Permissions} role=${role} onChanged=${onChanged} />`}
      <div class="small muted">这些开关只会收紧这个角色能做的事；下单只由你确认的单决定，不在这里。</div>
    </div>`}
    ${activity.length > 0 && html`<div style="margin-top: 12px"><${ActivityTable} items=${activity} compact /></div>`}
  <//>`;
}

function Triggers({ triggers }) {
  const ordering = triggers.filter((row) => row.role === "trader" || row.key === "line" || row.key === "checkpoint").length;
  return html`<${Card} flush title="什么事会叫醒谁" icon="clock" fold="team-triggers"
    summary=${t`${triggers.length} 种触发，只有 ${ordering} 种可能导致下单，而且都要你事先确认过`}
    sub="查看负责人、后续操作和下单条件">
    <div class="table-wrap"><table class="data team-triggers">
      <thead><tr><th scope="col">发生了什么</th><th scope="col">谁接手</th><th scope="col">接着做什么</th><th scope="col">会不会下单</th></tr></thead>
      <tbody>${triggers.map((row) => html`<tr key=${row.key}>
        <td data-label="发生了什么">${row.when}</td><td class="nowrap" data-label="谁接手">${row.role_name}</td>
        <td data-label="接着做什么">${row.then}</td><td data-label="会不会下单">${row.orders}</td></tr>`)}</tbody>
    </table></div>
  <//>`;
}

function Audit({ audit, decisionNames }) {
  const watches = audit.watches;
  const asked = useMeta().triggers || {};
  return html`<${Card} title=${t`最近 ${audit.days} 天各环节做了什么`} icon="chart" fold="team-audit"
    summary=${t`研判 ${audit.analyses.reduce((n, row) => n + row.written, 0)} 份，事件狙击 ${Object.values(watches.by_status).reduce((n, v) => n + v, 0)} 份`}
    sub="根据本机记录统计消息处理、研判、提醒和订单执行情况。">
    <dl class="event-facts team-facts">
      <dt>消息去向</dt><dd>${tally(audit.news, NEWS_STATUS)}</dd>
      <dt>研判</dt><dd>${audit.analyses.length ? audit.analyses.map((row) => html`<div key=${row.trigger}>
        ${t`${asked[row.trigger] || row.trigger}：发起 ${row.asked}，写成 ${row.written}`}${row.median_news_to_alert_seconds != null && t`，消息到提醒中位 ${Math.round(row.median_news_to_alert_seconds)} 秒`}</div>`) : t("无")}</dd>
      <dt>事件狙击</dt><dd>${tally(watches.by_status, WATCH_STATUS)}
        ${watches.disagreements > 0 && html`<div class="small">${t`初判与独立复核不同 ${watches.disagreements} 次`}</div>`}
        ${watches.shadowed > 0 && html`<div class="small">${t`影子判读 ${watches.shadowed} 次，与初判一致 ${watches.shadow_agreed} 次`}</div>`}</dd>
      <dt>日内交易台</dt><dd><a href="#/intraday?tab=ledger">
        ${t`近期更新 ${Object.values(audit.intraday).reduce((a, b) => a + b, 0)} 次机会，已平仓 ${audit.intraday.closed || 0} 笔，待核对 ${audit.intraday.blocked || 0} 笔`}
      </a></dd>
      <dt>预授权结局</dt><dd>${tally(audit.standing, STANDING_STATUS)}</dd>
      <dt>提醒</dt><dd>${tally(audit.alerts, ALERT_LEVEL)}</dd>
      <dt>决策模型</dt><dd>${audit.jev.length ? audit.jev.map((row) => html`<div key=${row.use}>
        ${t`${decisionNames[row.use] || row.use}：${row.total} 次，采用 ${row.applied}，试运行 ${row.shadow}，放过 ${row.passed}，不可用 ${row.unavailable}`}</div>`) : t("无")}</dd>
    </dl>
  <//>`;
}

export function TeamPage() {
  const { data, error, reload } = useAsync(() => api.get("/team"), []);
  const [reading, setReading] = useState("");  // the role prompt open in the drawer
  const prompts = useAsync(() => (reading ? api.get("/prompts") : Promise.resolve(null)), [reading]);
  useLive(["plan", "activity", "settings", "job", "orders", "intraday", "event_monitor"], reload, 1500);
  if (error && !data) return html`<${Empty} icon="alert" title=${error.message}><button class="btn" onClick=${reload}>重试</button><//>`;
  if (!data) return html`<div class="empty"><span class="spinner"></span></div>`;
  const decisionNames = Object.fromEntries((data.decisions?.uses || []).map((row) => [row.use, row.name]));
  return html`<div class="stack loose">
    <div class="page-head">
      <h1 class="page-title">投资团队</h1>
      <${ViewSwitch} />
    </div>
    <${ReadError} error=${error} retry=${reload} />
    <${Desk} desk=${data.desk} />
    <${Tiers} tiers=${data.tiers} />
    <div class="grid halves team-roles">${data.roles.map((role) => html`<${RoleCard} key=${role.key} role=${role}
      activity=${data.activity[role.key] || []} decisionNames=${decisionNames} onPrompt=${setReading} onChanged=${reload} />`)}</div>
    <${ModelWorkflow} decisions=${data.decisions} roles=${data.roles} />
    <${Triggers} triggers=${data.triggers} />
    <${Audit} audit=${data.audit} decisionNames=${decisionNames} />
    ${reading && prompts.data && html`<${PromptDrawer} prompt=${prompts.data.prompts[reading]} limit=${prompts.data.limit}
      onClose=${() => setReading("")} onSaved=${prompts.reload} />`}
  </div>`;
}
