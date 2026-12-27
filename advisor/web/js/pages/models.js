// Models: where they come from (the opencodex proxy and its accounts), who does what, and what each is told.

import { api } from "../api.js";
import { TimingCard } from "../analysis-timing.js";
import { dateTime } from "../format.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useLayoutEffect, useRef, useState } from "../lib.js";
import { CALIBRATION_URL, calibrationUse, DECISION_KIND, DECISION_MODE, ModelWorkflow, STANDARD_TASK } from "../model-workflow.js";
import { FALLBACK_REASON, UsageCard } from "../model-usage.js";
import { PROMPT_STATE, PromptDrawer } from "../prompts.js";
import { useWork, WorkLive } from "../progress.js";
import { Field, Outcome, Text, Toggle } from "../settings-form.js";
import { Card, Chip, Icon, MultiSelect, Segmented, Switch, toast, useAsync, useLive } from "../ui.js";

const EFFORT_LABEL = { low: t("低"), medium: t("中"), high: t("高"), xhigh: t("很高"), max: t("最高") };
const TASK_EFFORT_LABEL = { none: t("无推理"), ...EFFORT_LABEL };
const VERBOSITY_LABEL = { low: t("简洁"), medium: t("适中") };
const DEFAULT_EFFORTS = Object.keys(EFFORT_LABEL);
const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"];
const modelEfforts = (catalog, name) => catalog.find((model) => model.id === name)?.efforts;
/** Where a model's calls go and what they may cost: a combo's route, or a line no subscription is known to cover. */
function routing(model) {
  if (!model?.route) return model?.metered ? t("非订阅线路，可能按用量计费") : "";
  const steps = model.route.map((step) => (step.declared ? t`${step.id}（按量计费）` : step.metered ? t`${step.id}（非订阅线路）` : step.id));
  return model.strategy === "failover" ? t`依次使用：${steps.join(" → ")}` : t`在这些模型之间分配：${steps.join(t("、"))}`;
}

/** A count of tokens the way the reader counts them: in 万 in Chinese, in thousands and millions elsewhere. */
function tokenCount(tokens) {
  if (tokens < 10000) return `${tokens} tokens`;
  if (language === "zh") return `${(tokens / 10000).toFixed(1)} 万 tokens`;
  return tokens < 1e6 ? `${(tokens / 1000).toFixed(1)}k tokens` : `${(tokens / 1e6).toFixed(1)}M tokens`;
}

/** "12 次 · 平均 3.4 秒 · 1.2 万 tokens" for one task's record since the service started. */
function usageLine(usage) {
  if (!usage) return t("启动以来还没有调用");
  const parts = [t`${usage.calls} 次`];
  if (usage.calls) parts.push(t`平均 ${(usage.seconds / (usage.calls + usage.failures)).toFixed(1)} 秒`);
  if (usage.tokens) parts.push(tokenCount(usage.tokens));
  if (usage.failures) parts.push(t`失败 ${usage.failures} 次`);
  return parts.join(" · ");
}

/** The proxy: which one is used, whether it is up, and the way into its own dashboard. */
function Proxy({ proxy, modes, harnesses, onChanged }) {
  const [mode, setMode] = useState(proxy.mode);
  const [harness, setHarness] = useState(proxy.harness || "codex");
  const [port, setPort] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => setMode(proxy.mode), [proxy.mode]);
  useEffect(() => setHarness(proxy.harness || "codex"), [proxy.harness]);
  const save = async (patch) => {
    setSaving(true);
    try {
      await api.put("/settings", { llm: { opencodex: patch } });
      toast({ title: t("已保存"), icon: "check", tone: "good" });
      onChanged();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setSaving(false);
    }
  };
  const remote = !LOCAL_HOSTS.includes(location.hostname);
  return html`<${Card} title="opencodex" icon="layers"
    sub=${harness === "claude" ? t("这个通道使用的模型账号和订阅由 opencodex 管理，模型经 Claude Code 调用")
      : t("这个通道使用的模型账号和订阅由 opencodex 管理，模型经 Codex 调用")}
    actions=${html`<${Chip} icon=${proxy.ready ? "check" : "alert"}>${proxy.ready ? t`已就绪 · 端口 ${proxy.port} · v${proxy.version}` : t("未就绪")}<//>`}>
    <div class="stack loose">
      ${proxy.detail && html`<div class="note"><${Icon} name="alert" /><div>${proxy.detail}</div></div>`}
      <div class="stack">
        <div class="row between wrap"><span><span class="label">用哪一个 opencodex</span>
          <div class="small muted">${mode === "shared" ? t("直接用这台机器上你已经装好、登录好的 opencodex，账号和额度与你平时用的是同一份")
            : t("看板自己启动并管理一个独立实例：有自己的账号、端口和数据目录，不影响你机器上原有的 opencodex 和 Codex 配置")}</div></span>
          <${Segmented} options=${Object.entries(modes)} value=${mode} onChange=${(next) => { setMode(next); save({ mode: next, port: 0 }); }} /></div>
        ${harnesses && html`<div class="row between wrap"><span><span class="label">模型经什么调用</span>
          <div class="small muted">${harness === "claude" ? t("用 Claude Code 驱动模型：需要这台机器装有 claude 命令，留作备用")
            : t("用 Codex 的 Python SDK 驱动模型：联网搜索、读网页、咨询顾问和看板工具都经它调用，写作过程可以逐字实时显示")}</div></span>
          <${Segmented} options=${Object.entries(harnesses)} value=${harness} onChange=${(next) => { setHarness(next); save({ harness: next }); }} /></div>`}
        <div class="row wrap">
          <input class="input" style="width: 180px" type="number" placeholder=${proxy.port ? t`端口（当前 ${proxy.port}）` : t("端口（留空自动）")}
            value=${port} onInput=${(event) => setPort(event.target.value)} />
          <button class="btn" disabled=${saving || !port} onClick=${() => save({ mode, port: Number(port) })}>改用这个端口</button>
          <span class="small muted">一般不用填：复用本机时自动查找，独立实例默认用 10190</span>
        </div>
        ${mode === "standalone" && html`<div class="small muted" style="line-height:1.7">
          ${!proxy.installed && !proxy.desktop && html`<div>这台机器上没有 opencodex。在服务器上运行 ${html`<code>uv run advisor opencodex install</code>`} 安装一份只给看板用的（需要 Node 18+）。</div>`}
          ${proxy.desktop ? html`<div>独立实例的数据目录：${html`<code>${proxy.home}</code>`}。第一次用需要在它的管理界面里接入账号。</div>`
            : html`<div>独立实例的数据目录：${html`<code>${proxy.home}</code>`}。第一次用需要在它的管理界面里接入账号，或在服务器上运行
            ${html`<code>uv run advisor opencodex login codex</code>`} 这类命令。</div>`}</div>`}
      </div>
      <hr class="divider" style="margin:0" />
      <div class="stack">
        <div class="row between wrap">
          <div><div style="font-weight:650">管理界面</div>
            <div class="small muted">接入账号和订阅、增减可用模型、查看用量，都在 opencodex 自己的管理界面里做</div></div>
          ${proxy.dashboard_url && html`<a class="btn primary" href=${proxy.dashboard_url} target="_blank" rel="noopener noreferrer">
            <${Icon} name="external" />打开 opencodex 管理界面</a>`}
        </div>
        <div class="banner info" style="margin:0"><${Icon} name="info" /><div class="grow small" style="line-height:1.7">
          这里是链接而不是内嵌页面：opencodex 的管理界面明确禁止被别的网页内嵌，并且只在运行它的那台机器上监听，这是它自己的安全设计，看板不去绕开。
          ${remote && proxy.port && html`<div>你现在是从另一台设备访问看板，直接点上面的按钮打不开。先在这台设备上建一条 SSH 隧道：
            ${html`<code>ssh -L ${proxy.port}:127.0.0.1:${proxy.port} 用户名@${location.hostname}</code>`}，保持它开着，再点按钮。</div>`}
        </div></div>
      </div>
    </div>
  <//>`;
}

/** What each choice of "when to consult" comes to, in the reader's words. */
const WHEN_HINT = {
  hard: t("只有模型自己觉得难以判断时才问。实际用下来几乎不会问：模型很少承认拿不准。"),
  weighty: t("立场要变、新建议你卖出或加仓、把握不足却建议动手、证据互相矛盾时，先问再下结论；只是维持上一次的建议时不重复问，日常的判断也不问。"),
  always: t("每一份研判和复评都先问顾问。最稳，也最慢、最费用量：每次多花几分钟。"),
};

/** How often the analyses on file asked an advisor: read off the advisories, so a restart forgets nothing. */
function consultedLine(record) {
  if (!record?.analyses) return t`近 ${record?.days ?? 30} 天还没有写过研判。`;
  const latest = record.latest ? t`最近一次是 ${dateTime(record.latest.at)} 的 ${record.latest.symbol}（问了 ${record.latest.advisors.join(t("、"))}）。` : "";
  return record.consulted
    ? t`近 ${record.days} 天写了 ${record.analyses} 份研判，其中 ${record.consulted} 份咨询过顾问。${latest}`
    : t`近 ${record.days} 天写了 ${record.analyses} 份研判，没有一份咨询过顾问。${latest || t("想让顾问真的被用上，把咨询时机调得更积极。")}`;
}

/** Stronger models a judging task may consult; how readily is the reader's to say, whether to is the task's own decision. */
function Advisors({ form, savedModels, counsel, catalog, prompt }) {
  const draft = form.draft.advisors;
  const set = (key) => (value) => form.set("advisors")({ ...draft, [key]: value?.target ? value.target.value : value });
  const record = counsel.record, latest = record?.latest;
  const selected = draft.models || [];
  const sameModels = selected.length === savedModels.length && selected.every((model, index) => model === savedModels[index]);
  const allowed = sameModels || !selected.length
    ? counsel.efforts ?? DEFAULT_EFFORTS
    : Object.keys(TASK_EFFORT_LABEL).filter((value) =>
      selected.every((name) => (modelEfforts(catalog, name) ?? DEFAULT_EFFORTS).includes(value)));
  return html`<div class="stack" style="margin-top: 6px">
    <div class="row between wrap">
      <div><div style="font-weight: 650">${t("顾问", "advisors")}</div>
        <div class="small muted">${counsel.tasks.join(t("、"))}可在下结论前征询顾问意见。是否咨询由模型决定，可能增加费用和几分钟等待时间。</div></div>
      <div class="row wrap">${prompt}<${Switch} checked=${draft.enabled} onChange=${set("enabled")} label="允许咨询顾问" /></div>
    </div>
    ${draft.enabled && html`<div class="form-grid">
      <${Field} label="咨询时机" hint=${t`${WHEN_HINT[draft.when] || ""}只对研判和复评起作用，助理仍然只在疑难时问。`}>
        <select class="select" value=${draft.when} onChange=${set("when")}>
          ${Object.entries(counsel.when_choices || {}).map(([value, label]) => html`<option value=${value}>${label}</option>`)}</select><//>
      <${Field} label="顾问的推理强度">
        <select class="select" aria-label="顾问的推理强度" value=${draft.effort} onChange=${set("effort")}>
          ${draft.effort && !allowed.includes(draft.effort) && html`<option disabled value=${draft.effort}>
            ${t`当前线路不支持 ${TASK_EFFORT_LABEL[draft.effort] || draft.effort}`}</option>`}
          ${allowed.map((value) => html`<option value=${value}>${TASK_EFFORT_LABEL[value] || value}</option>`)}</select>
        ${counsel.effort && html`<div class="small muted">${t`生效强度：${TASK_EFFORT_LABEL[counsel.effort] || counsel.effort}`}</div>`}
      <//>
      <${Field} label="顾问模型" wide hint=${counsel.combos
        ? t("可多选模型或组合。留空时自动选各家最强的可用模型，排除当前模型。仅 --fast 组合使用快速档。")
        : t("顾问模型可多选，暂不支持组合。留空时自动选各家最强的可用模型，排除当前模型。")}>
        <${MultiSelect} label="顾问模型" value=${draft.models} onChange=${set("models")}
          options=${catalog.filter((model) => counsel.combos || !model.route).map((model) => ({ id: model.id, note: routing(model) || model.provider }))}
          placeholder=${counsel.suggested?.length ? t`自动：${counsel.suggested.join(t("，"))}` : t("自动")} /><//>
    </div>`}
    ${record && html`<div class="small muted"><${Icon} name="scale" size=${13} /> ${consultedLine(record)}
      ${latest && html` <a href=${`#/stock/${latest.symbol}`}>去看那份研判</a>`}</div>`}
    ${counsel.problem && html`<div class="note"><${Icon} name="alert" /><div>${counsel.problem}</div></div>`}
  </div>`;
}

const AUTO_BACKUP = "@auto";

function backupFor(row, catalog, primary, value, current) {
  if (value !== AUTO_BACKUP) return value;
  if (current) return row.backup_model;
  const providers = catalog.find((model) => model.id === primary)?.providers || [];
  const other = providers.includes("openai") ? "anthropic" : "openai";
  return providers.length && !providers.includes(other) ? row.backup_candidates?.[other] : "";
}

function BackupModel({ row, form, catalog, primary, saved }) {
  const { task } = row;
  const value = form.draft.fallbacks[task] || "";
  const automatic = value === AUTO_BACKUP;
  const effort = form.draft.fallback_efforts?.[task] || "";
  const samePrimary = form.draft.tasks[task].model === saved.tasks[task]?.model;
  const current = samePrimary && value === saved.fallbacks[task];
  const name = backupFor(row, catalog, primary, value, current);
  const selected = catalog.find((model) => model.id === name);
  const main = catalog.find((model) => model.id === primary);
  const choices = catalog.filter((model) => main?.providers?.length && model.providers?.length &&
    (task !== "event_search" || model.standard_subscription && main.standard_subscription) &&
    !model.providers.some((id) => main.providers.includes(id)));
  const invalid = value && !automatic && !choices.includes(selected);
  const problem = current && row.backup_problem || (invalid ? t("请从另一家提供商选择备用模型") : "");
  const hint = routing(selected);
  const allowed = selected?.efforts ?? [];
  const setEffort = (next) => form.set("fallback_efforts")({ ...form.draft.fallback_efforts, [task]: next });
  const change = (event) => {
    const next = event.target.value;
    form.set("fallbacks")({ ...form.draft.fallbacks, [task]: next });
    const target = backupFor(row, catalog, primary, next, samePrimary && next === saved.fallbacks[task]);
    if (effort && !modelEfforts(catalog, target)?.includes(effort)) setEffort("");
  };
  return html`<div class="task-backup">
    <label><span class="small">备用模型</span>
      <select class="select" aria-label=${t`${row.label}的备用模型`} value=${value} onChange=${change}>
        ${row.backup_automatic && html`<option value=${AUTO_BACKUP}>自动选用另一家的订阅</option>`}
        <option value="">不启用</option>
        ${invalid && html`<option disabled value=${value}>${value}</option>`}
        ${choices.map((model) => html`<option key=${model.id} value=${model.id}>${model.id}</option>`)}
      </select>
    </label>
    ${problem && html`<div class="small down">${problem}</div>`}
    ${automatic && !problem && html`<div class="small muted">${!current ? t("保存后更新自动分配")
      : name ? t`当前备用：${name}` : t("另一家暂无可用订阅，本任务不会重试")}</div>`}
    ${hint && html`<div class="small muted">${hint}</div>`}
    ${value && form.draft.fallback_efforts && row.has_effort && (allowed.length || effort) ? html`
      <label><span class="small">备用推理强度</span>
        <select class="select" aria-label=${t`${row.label}的备用推理强度`} value=${effort}
          onChange=${(event) => setEffort(event.target.value)}>
          <option value="">${automatic ? t("自动（按任务推荐）") : t("自动（沿用主模型当次强度）")}</option>
          ${effort && !allowed.includes(effort) && html`<option disabled value=${effort}>
            ${t`当前线路不支持 ${TASK_EFFORT_LABEL[effort] || effort}`}</option>`}
          ${allowed.map((item) => html`<option value=${item}>${TASK_EFFORT_LABEL[item] || item}</option>`)}
        </select>
      </label>` : null}
    ${current && row.backup_effort && html`
      <div class="small muted">${t`当前备用强度：${TASK_EFFORT_LABEL[row.backup_effort] || row.backup_effort}`}</div>`}
  </div>`;
}

const DIRECT_PAGE = { intraday: ["#/intraday", t("日内交易台")], calibration_judge: [CALIBRATION_URL, t("新闻回放与校准")] };

/** Who answers a task that is asked directly, were this draft saved: one model, or the two reviewers of a blind
 * review. A seat left blank keeps clear of the maker in the other one, the way the server fills it. */
function directSeats(row, draft, catalog) {
  const maker = (name) => name && catalog.find((model) => model.id === name)?.maker;
  const chosen = [draft.tasks[row.task].model, ...(row.second ? [draft.second_reviewer || ""] : [])];
  const usual = [row.suggested.model, row.second?.suggested];
  return chosen.map((name, seat) => {
    const other = maker(chosen[1 - seat]);
    const blank = other && other === row.makers[seat] ? usual[1 - seat] : usual[seat];
    return { name, blank, model: name || blank, clash: Boolean(name && other && other === maker(name)) };
  });
}

/** The other reader of a blind review. The first one is the task's own model, and one effort serves both. */
function SecondReviewer({ row, seat, form, hint }) {
  return html`<div class="task-backup">
    <label><span class="small">第二位评审</span>
      <input class="input" list="opencodex-single-models" spellcheck=${false} autocomplete="off" aria-label="第二位评审的模型"
        value=${seat.name} placeholder=${seat.blank ? t`自动：${seat.blank}` : t("自动")} onInput=${form.set("second_reviewer")} />
    </label>
    ${row.second.model && html`<div class="small muted task-assignment">${t`当前分配：${row.second.model}`}</div>`}
    ${hint && html`<div class="small muted">${hint}</div>`}
    ${seat.clash && html`<div class="small down">两位评审须用不同厂商的模型，请换掉其中一位。</div>`}
  </div>`;
}

function TaskTable({ form, saved, plan, catalog, results, testing, probing, saving, onTest, told, decisions }) {
  const choose = (row, key) => (event) => {
    const { task } = row;
    const value = event.target.value;
    const { tasks, fallbacks, fallback_efforts } = form.draft;
    form.set("tasks")({ ...tasks, [task]: { ...tasks[task], [key]: value } });
    // Leave a partially typed primary alone until it resolves to a catalogue entry.
    if (key !== "model" || fallbacks?.[task] !== AUTO_BACKUP || !fallback_efforts?.[task]) return;
    const primary = value || row.suggested.model;
    if (!catalog.some((model) => model.id === primary)) return;
    const current = value === saved.tasks[task]?.model && saved.fallbacks[task] === AUTO_BACKUP;
    const name = backupFor(row, catalog, primary, AUTO_BACKUP, current);
    if (!modelEfforts(catalog, name)?.includes(fallback_efforts[task])) {
      form.set("fallback_efforts")({ ...fallback_efforts, [task]: "" });
    }
  };
  const speedTasks = new Set(decisions?.uses.filter((row) => row.kind === "speed" && row.mode === "on").map((row) => row.task));
  const decisionChip = (task) => speedTasks.has(task) && html` <${Chip} icon="bolt" outline>先问决策模型<//>`;
  // What the reader should know about the model a task is on (the one typed in, or the one chosen for
  // them): where its calls go, or that a chain of their own begins with it and is not being used.
  const route = (name) => {
    const chain = catalog.find((model) => model.strategy === "failover" && model.route[0]?.id === name);
    return routing(catalog.find((model) => model.id === name)) || (chain ? t`若要在主线路内切换模型，可改用组合 ${chain.id}` : "");
  };
  const assignment = (row) => {
    const draft = form.draft.tasks[row.task];
    if (row.direct) {
      const seats = directSeats(row, form.draft, catalog);
      const [first] = seats;
      const levels = seats.map(({ model }) => modelEfforts(catalog, model) ?? DEFAULT_EFFORTS);
      return { draft, seats, primary: first.model, blank: first.blank,
        hint: routing(catalog.find((model) => model.id === first.model)),
        allowed: Object.keys(TASK_EFFORT_LABEL).filter((value) => levels.every((level) => level.includes(value))) };
    }
    const sameModel = draft.model === saved.tasks[row.task]?.model;
    const primary = sameModel ? row.model || row.suggested.model : draft.model || row.suggested.model;
    const hint = route(primary);
    const allowed = sameModel ? row.efforts ?? DEFAULT_EFFORTS
      : modelEfforts(catalog, draft.model || row.suggested.model) ?? DEFAULT_EFFORTS;
    return { hint, allowed, draft, primary, blank: row.suggested.model };
  };
  return html`<div class="table-wrap task-table tasks"><table class="data" role="table">
    <thead role="rowgroup"><tr role="row">
      <th role="columnheader">任务</th><th role="columnheader">主模型</th><th role="columnheader">主模型推理强度</th>
      <th role="columnheader">提示词</th><th role="columnheader">启动以来</th><th role="columnheader">测试</th>
    </tr></thead>
    <tbody role="rowgroup">${plan.map((row) => {
      const { hint, allowed, draft, primary, blank, seats } = assignment(row);
      // A strategy is bound to what answers it: the default chosen by its name is still the default.
      const before = saved.tasks[row.task], usual = row.suggested;
      const retest = row.task === "intraday" && ((draft.model || usual.model) !== (before.model || usual.model) ||
        (draft.effort || usual.effort) !== (before.effort || usual.effort));
      const input = html`<input class="input" list=${row.direct ? "opencodex-single-models" : "opencodex-models"} spellcheck=${false} autocomplete="off"
        aria-label=${t`${row.label}的模型`} value=${draft.model} placeholder=${blank ? t`自动：${blank}` : t("自动")}
        onInput=${choose(row, "model")} />`;
      return html`<tr key=${row.task} role="row">
      <td role="cell" class="task-name"><div style="font-weight:600">${row.label}${row.research && html` <${Chip} icon="search" title="这类任务支持联网查证">联网<//>`}${decisionChip(row.task)}</div>
        <div class="small muted">${row.purpose}</div></td>
      <td role="cell" class="task-model" data-label=${t("主模型")}>
        ${row.second ? html`<label class="task-seat"><span class="small">第一位评审</span>${input}</label>` : input}
        ${row.model && html`<div class="small muted task-assignment">${t`当前分配：${row.model}`}</div>`}
        ${row.fallback && html`<div class="small down">${t`回退原因：${FALLBACK_REASON[row.fallback] || row.fallback}`}</div>`}
        ${hint && html`<div class="small muted">${hint}</div>`}
        ${row.problem && html`<div class="small down">${row.problem}</div>`}
        ${retest && html`<div class="small muted">保存后，使用标准模型的日内策略须重新回测，才能继续盯盘。</div>`}
        ${row.second && html`<${SecondReviewer} row=${row} seat=${seats[1]} form=${form}
          hint=${routing(catalog.find((model) => model.id === seats[1].model))} />`}
        ${!row.direct && row.task !== "event_corroboration" && form.draft.fallbacks && html`<${BackupModel} saved=${saved} row=${row} form=${form} catalog=${catalog} primary=${primary} />`}</td>
      <td role="cell" data-label="主模型推理强度"><div class="stack tight">
        ${row.has_effort ? html`<select class="select" aria-label=${t`${row.label}的推理强度`}
          value=${draft.effort} onChange=${choose(row, "effort")}>
          <option value="">${draft.model ? t("自动") : t`自动：${TASK_EFFORT_LABEL[row.suggested.effort] || t("默认")}`}</option>
          ${draft.effort && !allowed.includes(draft.effort) && html`<option disabled value=${draft.effort}>
            ${t`当前线路不支持 ${TASK_EFFORT_LABEL[draft.effort] || draft.effort}`}</option>`}
          ${allowed.map((value) => html`<option value=${value}>${TASK_EFFORT_LABEL[value] || value}</option>`)}</select>` : "—"}
        ${row.effort && html`<div class="small muted">${t`生效强度：${TASK_EFFORT_LABEL[row.effort] || row.effort}`}</div>`}
        ${row.verbosity && html`<div class="small muted">${t`请求输出详略：${VERBOSITY_LABEL[row.verbosity] || row.verbosity}`}</div>`}
      </div></td>
      <td role="cell" data-label="提示词">${told(row.prompt)}</td>
      <td role="cell" class="task-usage small muted">${row.helper && !row.usage ? t("随研判和复评调用，用量计入它们") : usageLine(row.usage)}
        ${row.usage?.error && html`<div class="down">${row.usage.error}</div>`}</td>
      <td role="cell" class="task-test"><button class="btn small" disabled=${saving || Boolean(testing)} onClick=${() => onTest(row.task)}>
        ${testing === row.task && html`<span class="spinner"></span>`}测试</button>
        ${testing === row.task ? html`<${WorkLive} compact told=${probing} label=${t("测试中")} />`
          : html`<div><${Outcome} result=${results[row.task]} /></div>`}
        ${row.direct && html`<div class="small"><a href=${DIRECT_PAGE[row.task][0]}>${DIRECT_PAGE[row.task][1]}</a></div>`}</td>
    </tr>`;
    })}</tbody>
  </table>
  <datalist id="opencodex-single-models">${catalog.filter((model) => model.single).map((model) =>
    html`<option value=${model.id}>${routing(model) || model.provider}</option>`)}</datalist>
  <datalist id="opencodex-models">${catalog.map((model) => html`<option value=${model.id}>${routing(model) || model.provider}</option>`)}</datalist></div>`;
}

function TaskSettings({ settings, models, prompts, onPrompt, onChanged }) {
  const { channel, plan, opencodex, advisors } = models;
  const values = () => ({
    tasks: settings.llm.tasks, fallbacks: settings.llm.fallbacks, fallback_efforts: settings.llm.fallback_efforts,
    second_reviewer: settings.llm.second_reviewer, advisors: settings.llm.advisors, concurrency: settings.llm.concurrency,
    web_research: settings.analysis.web_research,
  });
  const [draft, setDraft] = useState(values);
  const [results, setResults] = useState({});
  const [testing, setTesting] = useState("");
  const [saving, setSaving] = useState(false);
  const probing = useWork(testing && `probe:${testing}`, Boolean(testing));
  useLayoutEffect(() => setDraft(values()), [settings]);
  const form = {
    draft,
    set: (key) => (value) => setDraft((current) => ({ ...current, [key]: value?.target ? value.target.value : value })),
  };
  const save = async (task) => {
    setSaving(true);
    setTesting(task || "");
    if (task) setResults((current) => ({ ...current, [task]: null }));
    try {
      const { web_research, ...llm } = draft;
      await api.put("/settings", { llm, analysis: { web_research } });
      toast({ title: t("模型设置已保存"), icon: "check", tone: "good" });
      onChanged();
      if (task) {
        const outcome = await api.post("/settings/test-llm", { task });
        const text = outcome.detail || t`可用：${outcome.model}，${outcome.seconds} 秒`;
        setResults((current) => ({ ...current, [task]: { ok: outcome.ok, text } }));
        onChanged();
      }
    } catch (error) {
      if (task) setResults((current) => ({ ...current, [task]: { ok: false, text: error.message } }));
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setSaving(false);
      setTesting("");
    }
  };
  const told = (name) => prompts?.[name] && html`<button class="btn small" title="查看、修改开工前发给模型的提示词" onClick=${() => onPrompt(name)}>
    <${Icon} name=${prompts[name].state === "builtin" ? "doc" : prompts[name].state === "outdated" ? "info" : "edit"} size=${13} />
    ${PROMPT_STATE[prompts[name].state]}</button>`;
  return html`<${Card} title="标准模型（任务分工）" icon="spark" sub="按任务选择模型、推理强度和提示词。账号由 OpenCodex 管理。"
    actions=${html`<${Chip} icon=${channel.verified ? "check" : "info"}>${channel.samples ? t("当前：内置示例") : channel.backend ? (channel.verified ? t`当前：${channel.backend}` : t`当前：${channel.backend}（未验证）`) : t("未配置")} · 已调用 ${channel.calls || 0} 次<//>`}>
    <div class="stack loose">
      <div class="form-grid">
        <${Text} form=${form} name="concurrency" label="同时进行的深度分析数" type="number" hint="新闻初筛和背景压缩各走各的通道，不占这个名额" />
        <div class="field wide"><${Toggle} form=${form} name="web_research" label="联网查证"
          hint="分析前先让模型上网核实消息、补充背景" /></div>
      </div>
      <div class="small muted">模型可从清单中选，也可直接填写。逐项测试会先保存当前配置，再调用模型，可能消耗额度或产生费用。</div>
      <div class="small muted">支持自动备用的任务默认使用另一家已确认的订阅。主模型执行失败且允许重试时，系统会把同样的材料发给另一家提供商，只重试失败的步骤一次。你可以关闭备用或手选型号。手选线路和组合可能按量计费。</div>
      <${TaskTable} form=${form} saved=${settings.llm} plan=${plan} catalog=${opencodex.models} decisions=${models.jev}
        results=${results} testing=${testing} probing=${probing} saving=${saving} onTest=${save} told=${told} />
      <${Advisors} form=${form} savedModels=${settings.llm.advisors.models || []}
        counsel=${advisors} catalog=${opencodex.models} prompt=${told("advisor")} />
      ${channel.last_error && html`<div class="banner info" style="margin:0"><${Icon} name="info" /><div class="grow small">最近一次错误：${channel.last_error}</div></div>`}
      <div class="row wrap" style="justify-content:flex-end">
        <button class="btn primary" disabled=${saving} onClick=${() => save()}>保存</button>
      </div>
    </div>
  <//>`;
}

function DecisionUses({ stats, busy, onChange }) {
  return html`<details class="decision-advanced">
    <summary>高级设置与用途统计</summary>
    <div class="hint">试运行会照常提问和计数，结果不用于改变流程。</div>
    <dl class="decision-uses">
      ${stats.uses.map((row) => {
        const name = row.name;
        const canRun = row.calibrated && row.use !== "plan_basis";
        return html`<div class="decision-use" id=${`decision-mode-${row.use}`} key=${row.use}>
          <dt><span><b>${name}</b> <${Chip} outline icon=${row.kind === "speed" ? "bolt" : null}>
            ${row.use === "intraday" ? t("日内交易台") : DECISION_KIND[row.kind]}<//></span>
            <span class="small muted">${row.does}</span>
            <span class="small muted">${t`对应标准任务：${STANDARD_TASK[row.task]}`}</span>
            ${row.use === "intraday" ? html`<a class="small" href="#/intraday">日内交易台</a>` :
              html`<a class="small" href=${calibrationUse(row.use)}>查看启用条件与近期状态</a>`}
          </dt>
          <dd>
            <select class="select" aria-label=${t`${name}的状态`} value=${row.mode}
              disabled=${Boolean(busy) || !stats.enabled || (row.mode === "off" && row.chosen !== "off")}
              onChange=${(e) => onChange(row.use, e.target.value)}>
              ${Object.entries(DECISION_MODE).filter(([k]) => k !== "shadow" || row.use !== "intraday").map(([value, label]) =>
                html`<option value=${value} disabled=${value === "on" && !canRun}>${label}</option>`)}
            </select>
            ${stats.enabled && row.mode === "off" && row.chosen !== "off" && html`<span class="hint">此用途受团队权限限制。</span>`}
            ${!row.calibrated && html`<span class="hint">这个型号还没用本看板的新闻校准，只能试运行。</span>`}
            ${row.use === "plan_basis" && html`<span class="hint">此用途只观察，不生效。</span>`}
          </dd>
          <dd class="decision-use-counts">
            <span>${t`判断 ${row.total} 次`}</span>
            <span>${t`直接处理 ${row.applied} 次`}</span>
            ${row.kind === "speed" && html`<span>${t`交给标准模型 ${row.passed + row.shadow + row.unavailable} 次`}</span>`}
            <span>${row.median_ms == null ? "—" : t`中位 ${row.median_ms} ms`}</span>
          </dd>
        </div>`;
      })}
    </dl>
  </details>`;
}

function ProviderChoice({ provider, model, result, selected, active, busy, onSelect }) {
  return html`<div class=${`decision-provider${selected ? " selected" : ""}`}>
    <label class="decision-provider-option">
      <span class="decision-provider-head">
        <span class="decision-identity">
          <input type="radio" name="decision-provider" aria-label=${provider.label} checked=${selected}
            disabled=${Boolean(busy)} onChange=${onSelect} />
          <span><b>${provider.label}</b> <span class="decision-model-name">${model.model}</span></span>
        </span>
        ${provider.key === "typesafe" && html`<span class="decision-badge">推荐</span>`}
        ${active && html`<span class="decision-badge">当前</span>`}
      </span>
      <span class="decision-metrics">
        <span><span>初筛中位</span><b>${result ? `${result.screen_p50_ms} ms` : "—"}</b></span>
        <span><span>重要新闻误筛</span><b>${result ? `${result.screen_missed}/${result.screen_important}` : "—"}</b></span>
        <span><span>复述与盲评一致</span><b>${result ? `${result.same_story_agreed}/${result.same_story_pairs}` : "—"}</b></span>
        <span><span>输入价格</span><b>${model.price == null ? t("见官网") : `$${model.price.toLocaleString("en-US", {
          minimumFractionDigits: 2, maximumFractionDigits: 3,
        })}`}</b></span>
      </span>
    </label>
    <a class="decision-key-link" href=${provider.key_url} target="_blank" rel="noopener noreferrer">
      获取 API Key<${Icon} name="external" size=${11} /></a>
  </div>`;
}

function SetupStep({ number, title, primary, children }) {
  return html`<div class=${`decision-step${primary ? " decision-step-pick" : ""}`}>
    <h3><span class="decision-step-number">${number}</span>${title}</h3>
    ${children}
  </div>`;
}

function DecisionSettings({ stats, onChanged }) {
  const [selection, setSelection] = useState([stats.provider, stats.model]);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);
  useEffect(() => {
    setSelection([stats.provider, stats.model]);
    setKey("");
    setResult(null);
  }, [stats.provider, stats.model]);
  const [providerKey, modelName] = selection;
  const provider = stats.providers.find(({ key: name }) => name === providerKey);
  const model = provider?.models.find(({ model: name }) => name === modelName) || provider?.models[0];
  if (!provider || !model) return null;
  const sameModel = model.id === stats.model_id;
  const activeProvider = stats.providers.find((row) => row.key === stats.provider);
  const alreadyActive = sameModel && stats.enabled;
  const applied = stats.uses.reduce((sum, row) => sum + row.applied, 0);
  const enabledUses = Object.values(model.recommended).filter((mode) => mode === "on").length;
  const trialUses = Object.values(model.recommended).filter((mode) => mode === "shadow").length;

  const select = (newProvider, newModel) => {
    if (providerKey !== newProvider) setKey("");
    setSelection([newProvider, newModel]);
    setResult(null);
  };
  const probe = async () => {
    setBusy("probe");
    setResult(null);
    try {
      const api_key = key.trim();
      const { ok, detail } = await api.post("/settings/test-jev", {
        provider: provider.key, model: model.model, ...(api_key && { api_key }),
      });
      setResult({ ok, text: detail });
    } catch (error) {
      setResult({ ok: false, text: error.message });
    } finally {
      setBusy("");
    }
  };
  const save = async (action, patch) => {
    setBusy(action);
    try {
      if (action === "enable" || action === "disable" || action === "event_source") {
        const { jev: fresh } = await api.get("/models");
        const ending = action !== "enable" || fresh.model_id !== model.id;
        if (ending && fresh.watches > 0 && !confirm(t`这项改动会作废 ${fresh.watches} 份生效中的事件狙击授权。继续吗？`)) return;
      }
      await api.put("/settings", { jev: patch });
      if (action === "enable" || action === "key") {
        setKey("");
        setResult(null);
      }
      const title = action === "enable" ? t("决策模型已启用") : t("已保存");
      toast({ title, icon: "check", tone: "good" });
      onChanged();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy("");
    }
  };
  const enable = () => {
    const apiKey = key.trim();
    if (alreadyActive) return save("key", { [provider.key_field]: apiKey });
    return save("enable", {
      enabled: true, provider: provider.key, model: model.model, uses: model.recommended,
      ...(apiKey && { [provider.key_field]: apiKey }),
    });
  };
  return html`<${Card} class="decision-setup" title="决策模型三步配置"
    sub="能出成选择题的步骤先问决策模型，拿不准就继续原来的流程。">
    <div class="decision-status">
      <div><span class="small muted">当前型号</span>
        <b><span class=${`dot ${stats.enabled ? "live" : ""}`}></span>${activeProvider?.label} · ${stats.model}</b>
        <span class="decision-mode-label">${stats.enabled ? DECISION_MODE.on : DECISION_MODE.off}</span></div>
      <div><span class="small muted">${t`近 ${stats.days} 天直接处理`}</span>
        <b>${t`${applied} 次`}</b></div>
      ${stats.switched_on && html`<button class="btn small" disabled=${Boolean(busy)}
        onClick=${() => save("disable", { enabled: false })}>关闭决策模型</button>`}
    </div>
    <div class="decision-steps">
      <${SetupStep} number="01" title="选择决策模型" primary>
        <div class="decision-providers" role="radiogroup" aria-label="选择决策模型">
          ${stats.providers.map((vendor) => {
            const named = vendor.key === provider.key ? model : vendor.models[0];
            return html`<${ProviderChoice} key=${vendor.key} provider=${vendor} model=${named}
              result=${stats.benchmark?.models?.[named.id]} selected=${provider.key === vendor.key}
              active=${stats.enabled && stats.model_id === named.id} busy=${busy}
              onSelect=${() => select(vendor.key, named.model)} />`;
          })}
        </div>
        ${provider.models.length > 1 && html`<label class="decision-variant">
          <span>决策模型型号</span>
          <select class="select" aria-label="决策模型型号" value=${model.model} disabled=${Boolean(busy)}
            onChange=${(e) => select(provider.key, e.target.value)}>
            ${provider.models.map((row) => html`<option key=${row.model} value=${row.model}>${row.model}</option>`)}
          </select>
        </label>`}
        ${stats.benchmark?.date && html`<div class="hint">${t`${stats.benchmark.date} 实盘新闻回放。价格为每百万输入 token，单位为美元。误筛和一致率仅代表本次样本。`}</div>`}
      <//>
      <div class="decision-steps-bottom">
        <${SetupStep} number="02" title="测试 API Key">
          <div class="decision-key-row">
            <input class="input" type="password" aria-label="API Key" autocomplete="new-password" spellcheck=${false}
              placeholder=${provider.has_key ? t("已配置，留空保留") : t("粘贴供应商的 API Key")} value=${key}
              disabled=${Boolean(busy)} onInput=${(e) => { setKey(e.target.value); setResult(null); }} />
            <button type="button" class="btn" onClick=${probe}
              disabled=${Boolean(busy) || (!key.trim() && !provider.has_key)}>
              ${busy === "probe" && html`<span class="spinner"></span>`}测试连接</button>
          </div>
          <div class="hint">
            <a href=${provider.docs} target="_blank" rel="noopener noreferrer">供应商文档</a>
          </div>
          ${provider.key === "openai" && html`<div class="hint">使用 Platform 项目密钥。已关联 ChatGPT Pro API 额度的组织可以用这笔额度。</div>`}
          <div class="decision-feedback" aria-live="polite">
            ${result ? html`<${Outcome} result=${result} />` : html`<span class="hint">测试只发一道样题，启用时才保存密钥。</span>`}
          </div>
        <//>
        <${SetupStep} number="03" title="启用模型">
          <div class="decision-activate">
            <div><b>${provider.label} · ${model.model}</b>
              ${!alreadyActive && html`<div class="hint">${t`推荐设置：${enabledUses} 项运行，${trialUses} 项试运行`}</div>`}
            </div>
            <button type="button" class="btn primary" onClick=${enable}
              disabled=${Boolean(busy) || !result?.ok || (alreadyActive && !key.trim())}>
              ${alreadyActive ? t("保存新密钥") : t("使用推荐设置并启用")}</button>
          </div>
          ${!sameModel && stats.watches > 0 && html`<div class="small down">
            ${t`启用此型号将作废 ${stats.watches} 份生效中的事件狙击授权。`}</div>`}
        <//>
      </div>
      <${DecisionUses} stats=${stats} busy=${busy}
        onChange=${(use, mode) => save(use === "event_source" && mode !== "on" ? use : "mode", { uses: { [use]: mode } })} />
    </div>
  <//>`;
}

function Catalog({ models }) {
  const groups = {};
  const combos = models.filter((model) => model.route);
  for (const model of models) if (!model.route) (groups[model.provider || t("其他")] ||= []).push(model);
  return html`<${Card} title="可用模型" icon="doc" sub=${t`OpenCodex 提供 ${models.length} 个模型，也可手动填写其他型号。`}>
    ${models.length === 0 ? html`<div class="muted">还没有可用的模型。打开 opencodex 管理界面，接入一个账号或订阅。</div>`
      : html`<div class="stack">
        ${combos.length > 0 && html`<div class="stack tight">
          <div class="label">组合 <span class="muted" style="font-weight:400">在 opencodex 里设置。自动选择用到某个模型时，会改用以它开头、依次使用的组合</span></div>
          ${combos.map((model) => html`<div class="row wrap" key=${model.id}>
            <span class="chip outline"><code>${model.id}</code></span><span class="small muted">${routing(model)}</span></div>`)}
        </div>`}
        ${Object.entries(groups).map(([provider, rows]) => html`<div class="stack tight" key=${provider}>
          <div class="label">${provider}${rows.every((model) => model.metered) && html` <span class="muted" style="font-weight:400">${routing(rows[0])}，不会被自动选用</span>`}</div>
          <div class="row wrap">${rows.map((model) => html`<span class="chip outline" key=${model.id}
            title=${model.context_window ? t`上下文 ${Math.round(model.context_window / 1000)}k tokens` : ""}><code>${model.id}</code></span>`)}</div>
        </div>`)}</div>`}
  <//>`;
}

const GROUPS = [
  ["channel", t("模型通道")], ["tasks", t("任务与提示词")], ["decision", t("决策模型")],
  ["metrics", t("用量与性能")], ["all", t("全部")],
];

function Budget({ refreshedAt }) {
  const state = useAsync(() => api.get("/models/budget"), [refreshedAt]);
  const [busy, setBusy] = useState(false);
  const data = state.data;
  const save = async event => {
    event.preventDefault();
    setBusy(true);
    try {
      const form = new FormData(event.currentTarget);
      await api.put("/settings", { alerts: { daily_model_budget_usd: form.get("limit"), pause_routine: form.has("pause") } });
      state.reload();
      toast({ title: t("预算已保存"), tone: "good" });
    } catch (error) { toast({ title: error.message, tone: "serious" }); }
    finally { setBusy(false); }
  };
  return html`<${Card} title="每日模型预算（美元）" icon="target">
    ${data ? html`<form class="stack" key=${state.at} onSubmit=${save}>
      <div>${t`今天按 API 标价估算为 ${data.cost == null ? "—" : "$" + data.cost.toFixed(4)}，实际账单可能不同。另有 ${data.unpriced_calls} 次调用无法完整计价。`}</div>
      <label>每日模型预算（美元）<input class="input" name="limit" type="number" min="0" step="any" required defaultValue=${data.limit} /></label>
      <label><input name="pause" type="checkbox" defaultChecked=${data.pause} />达到预算后暂停日常研判</label>
      <div class="small muted">填 0 关闭预算。开启暂停后，自动首评、定期复评和行情异动研判等到美东午夜再开始。已开始的研判、新闻和公告监测、重要消息研判、到价检查、止损提醒、已授权订单的核对和提交照常运行。你仍可手动发起研判。</div>
      <div><button class="btn" disabled=${busy}>保存预算</button></div>
    </form>` : state.error?.message}
  <//>`;
}

export function ModelsPage({ focusUse, group }) {
  const active = focusUse ? "decision" : GROUPS.some(([key]) => key === group) ? group : "channel";
  // Load each pane once, then keep it mounted: switching tabs must preserve unsaved edits.
  const visited = useRef(new Set());
  visited.current.add(active);
  const opened = (key) => visited.current.has(key) || visited.current.has("all");
  const hidden = (key) => active !== "all" && active !== key;
  const state = useAsync(() => api.get("/models"), []);
  const settings = useAsync(() => api.get("/settings"), []);
  const wantsPrompts = opened("tasks");
  const prompts = useAsync(() => wantsPrompts ? api.get("/prompts") : Promise.resolve(null), [wantsPrompts]);
  const [reading, setReading] = useState("");  // the name of the prompt open in the drawer
  useLive(["settings", "advisory"], state.reload, 2000);
  useLive(["settings"], prompts.reload, 2000);
  const refresh = () => { state.reload(); settings.reload(); prompts.reload(); };
  const undoImport = async () => {
    if (!confirm(t("撤销上次导入的提示词，恢复导入前的版本？"))) return;
    try {
      await api.post("/community/undo");
      prompts.reload();
    } catch (error) { toast({ title: error.message, icon: "alert", tone: "serious" }); }
  };
  const refreshAssignments = () => { state.reload(); settings.reload(); };
  useEffect(() => {
    if (!focusUse || !settings.data || !state.data?.jev?.uses.some(row => row.use === focusUse)) return;
    const row = document.getElementById(`decision-mode-${focusUse}`);
    if (!row) return;
    row.closest("details").open = true;
    row.scrollIntoView({ block: "center" });
    row.querySelector("select")?.focus({ preventScroll: true });
  }, [focusUse, Boolean(settings.data && state.data)]);
  if (!settings.data) {
    const error = state.error || settings.error;
    return html`<div class="empty">${error ? html`${error.message} <button class="btn" onClick=${refresh}>重试</button>`
      : html`<span class="spinner"></span>`}</div>`;
  }
  const { opencodex, modes, harnesses } = state.data || {};
  return html`<div>
    <div class="page-head">
      <h1 class="page-title">模型</h1>
      <div class="row wrap cal-actions">
        <a class="btn primary" href=${CALIBRATION_URL}><${Icon} name="clock" />新闻回放与校准</a>
        <button class="btn" onClick=${refresh} disabled=${state.loading || settings.loading || prompts.loading}><${Icon} name="refresh" />刷新</button>
      </div>
    </div>
    <nav class="settings-nav" aria-label="模型分类">
      ${GROUPS.map(([key, name]) => html`<a key=${key} aria-current=${active === key ? "page" : null}
        href=${`#/models?group=${key}`}>${name}</a>`)}
    </nav>
    <div class="stack loose">
      ${state.data ? html`
        ${opened("channel") && html`<div class="stack loose" hidden=${hidden("channel")}>
          <${Proxy} proxy=${opencodex} modes=${modes} harnesses=${harnesses} onChanged=${state.reload} />
          <${Catalog} models=${opencodex.models} />
        </div>`}
        ${opened("tasks") && html`<div hidden=${hidden("tasks")}>
          ${prompts.error && html`<div class="small negative">${prompts.error.message} <button class="btn" onClick=${prompts.reload}>重试</button></div>`}
          ${prompts.data?.can_undo_import && html`<button type="button" class="btn" onClick=${undoImport}>撤销上次导入的提示词</button>`}
          <${TaskSettings} settings=${settings.data} models=${state.data} prompts=${prompts.data?.prompts}
            onPrompt=${setReading} onChanged=${refreshAssignments} />
        </div>`}
        ${opened("decision") && html`<div class="stack loose" hidden=${hidden("decision")}>
          <${DecisionSettings} stats=${state.data.jev} onChanged=${state.reload} />
          <${ModelWorkflow} decisions=${state.data.jev} />
        </div>`}
        ${opened("metrics") && html`<div class="stack loose" hidden=${hidden("metrics")}>
          <${Budget} refreshedAt=${state.at} />
          <${UsageCard} refreshedAt=${state.at} />
          <${TimingCard} refreshedAt=${state.at} />
        </div>`}`
        : html`<div class="empty">${state.error?.message || html`<span class="spinner"></span>`}</div>`}
    </div>
    ${reading && prompts.data && html`<${PromptDrawer} prompt=${prompts.data.prompts[reading]} limit=${prompts.data.limit}
      onClose=${() => setReading("")} onSaved=${prompts.reload} />`}
  </div>`;
}
