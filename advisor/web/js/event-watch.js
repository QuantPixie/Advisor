// Orders for a source watch follow the outcomes of the signed event. Compiling and rehearsing checks
// moves no money; only the final dialogs submit the corresponding expiring desk confirmation.
import { api } from "./api.js";
import { EventEstimate, publicLink, usd } from "./event-estimate.js";
import { dateTime, integer, price as money } from "./format.js";
import { html, language, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { announceable } from "./plan.js";
import { useWork, WorkLive } from "./progress.js";
import { Account, Notes, STATUS } from "./ticket.js";
import { Card, Icon, Modal, toast, useAsync, useLive, useMeta } from "./ui.js";

const AUTH_STATUS = { armed: t("等待公告"), decided: t("已判定"), void: t("已作废"),
  revoked: t("已撤销"), expired: t("已过期") };
const LEG_STATUS = { armed: t("等待触发"), firing: t("正在提交"), fired: t("已触发并提交"),
  awaiting_approval: t("等待 App 审批"), filled: t("已成交"), unfilled: t("已结束，未成交"), unknown: t("结果未知"), failed: t("没有提交"),
  void: t("已作废"), revoked: t("已撤销"), expired: t("已过期"), replaced: t("已改单") };
const pathFor = (symbol) => `/stocks/${encodeURIComponent(symbol)}/event-watch`;
const errorText = (e) => typeof e?.message === "string" ? e.message : t("请求失败，请重试。");

function sessionText(sessions) {
  if (!sessions) return "—";
  const labels = { regular: t("常规交易时段"), extended: t("常规及盘前盘后"), regular_extended: t("常规及盘前盘后") };
  return (Array.isArray(sessions) ? sessions : [sessions]).map((s) => labels[s] ?? s).join(" / ");
}

const BUNDLES = {
  "EX-99.1": t("8-K 附件 EX-99.1"), "ISSUER-8-K": t("关联公司 8-K 正文"), "IR": t("公司官网新闻稿"),
  "MEDIA-2": t("两家独立媒体全文"), "CPI": t("BLS 消费者价格指数"), "NFP": t("BLS 就业报告"),
  PCE: t("BEA 个人收入与支出"), FOMC: t("美联储决议"), MINUTES: t("美联储会议纪要"), BIS: t("BIS 官方公告"),
};
const FORMS = {
  ...BUNDLES,
  "10-Q": t("10-Q · 季度报告"),
  "10-K": t("10-K · 年度报告"),
  "8-K": t("8-K · 公司临时报告"),
  "RTPR+8-K": t("同股 RTPR 提醒和公司 8-K"),
  "SEC-LR": t("SEC 民事诉讼公告"),
  "8-K+SEC-LR": t("公司 8-K 或 SEC 民事诉讼公告"),
  "RTPR": t("RTPR 新闻稿标题（仅凭标题触发）"),
};
const sourceFor = (form) => ["10-Q", "10-K"].includes(form) ? "sec_filing"
  : form === "RTPR" ? "rtpr_wire" : Object.hasOwn(BUNDLES, form) ? "event_bundle" : Object.hasOwn(FORMS, form) ? "sec_event" : "";
const isCurrent = (form) => ["sec_event", "rtpr_wire", "event_bundle"].includes(sourceFor(form));
// The names a headline has to use for the company: a few short literal phrases, as the server checks them.
const namesOf = (value) => value.split(/[,，、;；\n]/).map((s) => s.trim().replace(/\s+/g, " ")).filter(Boolean);
const validNames = (names) => names.length >= 1 && names.length <= 6 && names.every((s) => s.length >= 2 && s.length <= 60) &&
  new Set(names.map((s) => s.toLowerCase())).size === names.length;
const SAMPLE = { typed: t("你自拟的样本标题，不是真实稿件"), stock: t("这只股票此前收到的 RTPR 标题"),
  other: t("其他股票的 RTPR 标题，仅用于演示判定规则") };

function safeDocument(value, cik, doc) {
  try {
    const u = new URL(value);
    if (u.protocol !== "https:" || u.host !== "www.sec.gov" || u.username || u.password || u.search || u.hash) return null;
    if (/^LR-\d+$/.test(doc || "")) {
      return u.pathname === "/enforcement-litigation/litigation-releases/" + doc.toLowerCase() ? u.href : null;
    }
    if (!/^\d{10}-\d{2}-\d{6}$/.test(doc || "")) return null;
    const edgar = /^\/Archives\/edgar\/data\/(\d+)\/(\d+)\/[\w.-]+\.html?$/i.exec(u.pathname);
    return edgar && (cik == null || edgar[1] === String(Number(cik))) && edgar[2] === doc.replaceAll("-", "") ? u.href : null;
  } catch { return null; }
}

const fullDate = (iso) => iso ? new Date(iso).toLocaleString(language === "zh" ? "zh-CN" : "en-US", { timeZone: "America/New_York",
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }) + " ET" : "—";
const finiteNumber = (value) => value.trim() && Number.isFinite(Number(value)) ? Number(value) : null;
const between = (value, min, max) => Number.isInteger(finiteNumber(value)) && +value >= min && +value <= max;
const validLimit = (value) => /^(?:\d+\.?\d{0,2}|\.\d{1,2})$/.test(value) && finiteNumber(value) >= 0.01;

function SourceScope({ form, wait }) {
  if (Object.hasOwn(BUNDLES, form)) return html`<div class="small muted stack tight">
    ${form === "MEDIA-2" ? html`<div>两家可信机构须在首篇发布后 5 分钟内各自直接证实同一事实。逐篇初判与复核一致才可触发，判定时限从首篇起算。同源转载、匿名消息和改稿均不采纳。</div>`
      : html`<div>只按选定的官方原文判定。原文须在签署后发布，90 秒内发现，初判和独立复核一致才可触发。</div>`}
    <div>量价异动、搜索结果和演练样本不会触发订单。重启期间错过的材料不补发。</div>
  </div>`;
  if (form === "RTPR") return html`<div class="small muted stack tight">
    <div>只读 RTPR 推送的这只股票的新闻稿标题，没有正文可核对。标题须出现你确认的公司名称，发布时间晚于确认时刻，并在发布后 90 秒内收到。</div>
    <div>预告、日程、疑问句和律所征集类标题由规则略过。同一稿件改写标题后重新推送的，不再判读。</div>
    <div>初判和独立复核一致才可触发。同一事件只提交一次。推送中断或服务重启期间发布的稿件不补发。</div>
  </div>`;
  if (sourceFor(form) === "sec_filing" && wait) return html`<div class="small muted">初判和独立复核一致才提交。复核没完成、没有结论、出错或与初判不同，都不提交，系统会告诉你原因。</div>`;
  if (sourceFor(form) === "sec_filing") return html`<div class="small muted">定期报告的初判可能先触发订单。独立复核若随后给出不同结论，系统会通知你，由你决定是否纠偏。</div>`;
  if (sourceFor(form) !== "sec_event") return null;
  return html`<div class="small muted stack tight">
    ${form !== "SEC-LR" && html`<div>公司 8-K 只按申报正文中的直接证据判定。</div>`}
    ${form === "RTPR+8-K" && html`<div>签署后，须同时收到同股 RTPR 标题推送和公司 8-K，两者发布均不超过 90 秒。核对与演练只读 8-K 正文。判定时限从较早的发布时间算起。</div>`}
    ${form.includes("SEC-LR") && html`<div>SEC 民事诉讼公告须点名该公司为被告。美国商务部等其他机构的公告不在此范围。</div>`}
    <div>初判和独立复核一致才可触发。同一事件只提交一次。公告未披露相关事实时不触发。</div>
  </div>`;
}

function Times({ monitor }) {
  const judges = useMeta().source_judges || {};
  const { form, period, due, cik, issuer, names } = monitor.spec || {};
  const periodic = sourceFor(form) === "sec_filing";
  return html`<dl class="event-facts">
    <dt>触发公告</dt><dd>${FORMS[form] || form || "—"}</dd>
    ${issuer && html`<dt>取证主体</dt><dd>${issuer} ${monitor.spec.name !== issuer && monitor.spec.name}</dd>`}
    ${monitor.spec?.groups && html`<dt>可信机构组</dt><dd>${monitor.spec.groups.join(" / ")}</dd><dt>全文来源</dt><dd>${monitor.spec.feeds.join(" / ")}</dd>`}
    ${monitor.spec?.models && html`<dt>订阅核实</dt><dd>${[...new Set(Object.values(monitor.spec.models).map((m) => m.model))].join(" / ")}</dd>`}
    ${Array.isArray(names) && html`<dt>标题须出现的公司名称</dt><dd>${names.join(" / ")}</dd>`}
    ${cik && html`<dt>公司 CIK</dt><dd class="num">${cik}</dd>`}
    ${periodic && html`<dt>报告期截止日</dt><dd class="num">${period || "—"}</dd>`}
    <dt>监测截止日（美东）</dt><dd class="num">${due || "—"}</dd>
    <dt>交易时段</dt><dd>${sessionText(monitor.sessions)}</dd>
    <dt>预授权到期</dt><dd>${fullDate(monitor.expires_at)}</dd>
    ${monitor.fresh_seconds != null && html`<dt>公告发布后的判定时限</dt><dd>${t`${monitor.fresh_seconds} 秒`}</dd>`}
    ${periodic && monitor.wait_review != null && html`<dt>何时提交</dt><dd>${monitor.wait_review ? t("初判和复核一致后") : t("初判得出走向后，可能早于复核")}</dd>`}
    ${monitor.judge && html`<dt>判读模型</dt><dd>${judges[monitor.judge] || monitor.judge}</dd>`}
  </dl>`;
}

function Reference({ reference }) {
  if (!reference?.doc_id) return null;
  if (reference.source === "rtpr_wire") return html`<div class="stack tight">
    <div class="small muted">${SAMPLE[reference.sample] || t("样本标题")}</div><blockquote>${reference.headline}</blockquote></div>`;
  if (reference.source === "event_bundle" && reference.sample === "typed") return html`<span>自拟样本，仅供演练</span>`;
  const href = reference.source === "event_bundle" ? publicLink(reference.url) : safeDocument(reference.url, reference.spec?.cik, reference.doc_id);
  return href ? html`<a href=${href} target="_blank" rel="noopener noreferrer">${reference.doc_id}</a>`
    : html`<span>${reference.doc_id}</span>`;
}

function Leg({ leg }) {
  return html`<div class="working"><div class="grow stack tight"><b>${leg.label}</b>
    <div class="small muted">${leg.criteria}</div>
    <div>${leg.summary || t("不下单")}</div>
    ${leg.shares_now != null && html`<div class="small muted">${t`按当前账户估算：${integer(leg.shares_now)} 股`}</div>`}
    ${leg.notional != null && html`<div class="small muted">${t`预计金额：${money(leg.notional)}`}</div>`}
    ${leg.note && html`<div class="small muted">${leg.note}</div>`}
    ${leg.status && html`<div class="small muted">${LEG_STATUS[leg.status] || STATUS[leg.status] || leg.status}</div>`}
    ${leg.detail && html`<div class="small muted">${leg.detail}</div>`}
  </div></div>`;
}

const ANSWER = { yes: t("是"), no: t("否"), unknown: t("证据不足") };
const VIA = { rule: t("规则"), baseline: t("与上一期逐句相同"), jev: t("决策模型"), model: t("标准模型") };
const answerText = (answer) => ANSWER[answer] || t("证据不足");
const outcomeText = (key, outcomes) => outcomes.find((o) => o.key === key)?.label || t("证据不足");
const whereText = (where) => (Array.isArray(where) ? where : [where]).filter((s) => typeof s === "string").join(" / ");

function Checklist({ checks, rehearsal, reference, outcomes, current, form }) {
  if (!checks?.items?.length) return null;
  return html`<div class="event-checks stack tight">
    <b>公告核对清单</b>
    ${checks.items.map((item, i) => html`<div class="stack tight" key=${item.id}><b>${i+1}. ${item.ask}</b>
      ${item.new_only && html`<span class="small">只看相对上一期新增的文字</span>`}
      <div class="small muted">${t`取材位置：${whereText(item.where) || "—"}；全文找不到时：${answerText(item.absent)}`}</div></div>`)}
    ${checks.beyond?.length > 0 && html`<div class="note"><${Icon} name="info" /><div class="stack tight"><b>无法凭所选公告判定的走向</b>
      ${checks.beyond.map((row) => html`<div key=${row.outcome}><b>${outcomeText(row.outcome, outcomes)}</b> · ${row.why}</div>`)}
      <div>到期仍未触发时，该事件恢复计划原有的判定方式。</div></div></div>`}
    <details><summary>查看答案怎样对应走向</summary><ol class="small">${(checks.table || []).map((r, i) =>
      html`<li key=${i}>${Object.entries(r.when || {}).map(([k,v]) => (checks.items.find((item) => item.id === k)?.ask || k) + " " + answerText(v)).join(" / ")} → ${outcomeText(r.outcome, outcomes)}</li>`)}
      <li>不符合任何一行：无法判定。</li></ol></details>
    ${rehearsal && html`<b>${form === "RTPR" ? t("样本标题演练") : reference?.sample === "typed" ? t("自拟样本演练") : current ? t("历史公告演练") : t("上期报告演练")}</b>
      ${["SEC-LR", "8-K+SEC-LR"].includes(form) && html`<div class="small muted">民事诉讼样本可能来自其他公司，仅用于演示判定规则。</div>`}
      <${Reference} reference=${reference} />
      ${rehearsal.in_sample && html`<div class="note"><${Icon} name="info" /><div><b>${form === "RTPR" ? t("清单参照这条样本写成") : t("同一份文件内演练")}</b>
        <div>${form === "RTPR" ? t("编写清单时已看过这条样本标题，演练结果不能算作在另一条标题上验证。")
          : t("编写清单和演练用的是同一份文件，不能算作在另一份文件上验证。")}</div>
        ${rehearsal.fallback_reason && html`<div class="small">${rehearsal.fallback_reason}</div>`}</div></div>`}
      ${rehearsal.baseline_doc_id && html`<div class="small muted">${t`对照文件：${rehearsal.baseline_doc_id}`}</div>`}
      ${!rehearsal.outcome || rehearsal.outcome === "unknown" || rehearsal.abstained_why ?
        html`<div class="note serious"><${Icon} name="alert" /><div><b>演练未能判定走向</b><div>${rehearsal.abstained_why || t("证据不足")}</div></div></div>` :
        html`<div class="small">${t`演练走向：${outcomeText(rehearsal.outcome, outcomes)}`}</div>`}
      ${(rehearsal.per_item || []).filter((r) => (r.by === "jev" || r.by === "model") && r.answer === "unknown").map((r) =>
        html`<div class="small" key=${r.id}>${t`判读模型未能确定：${checks.items.find((c) => c.id === r.id)?.ask || r.id}`}</div>`)}
      ${(!current || rehearsal.source_gate) && html`<div class="stack tight"><b>同期文件核对</b>
        ${rehearsal.source_gate?.eligible === false ?
          html`<div class="note serious"><${Icon} name="alert" /><div><b>其他同期文件须一并审阅，不能据此触发。</b>
            ${rehearsal.source_gate.reason && html`<div>${rehearsal.source_gate.reason}</div>`}</div></div>` :
          rehearsal.source_gate?.eligible === true ? html`<div class="small">未发现阻止触发的同期文件。通过此项检查不代表订单会发出或成交。</div>` :
          html`<div class="small muted">没有同期文件核对结果，无法确认是否满足来源条件。</div>`}
        ${rehearsal.source_gate?.routine?.length > 0 && html`<details><summary>不阻止触发的同期文件</summary><ul class="small">
          ${rehearsal.source_gate.routine.map((entry) => html`<li key=${entry}>${entry}</li>`)}</ul></details>`}</div>`}
      <details><summary>查看演练逐项回答</summary><${Answers} items=${rehearsal.per_item} checks=${checks} /></details>
      ${(rehearsal.additional || []).map((sample, i) => html`<details key=${sample.reference?.doc_id || i}>
        <summary>补充演练样本 · ${sample.reference?.source === "rtpr_wire" ? sample.reference.headline : sample.reference?.doc_id || "—"}</summary>
        <${Reference} reference=${sample.reference} />
        <div class="small">${t`演练走向：${outcomeText(sample.rehearsal?.outcome, outcomes)}`}</div>
        ${sample.rehearsal?.abstained_why && html`<div class="small muted">${sample.rehearsal.abstained_why}</div>`}
        <${Answers} items=${sample.rehearsal?.per_item} checks=${checks} />
      </details>`)}` }
  </div>`;
}

function Answers({ items, checks }) {
  return (items || []).map((item, i) => {
    const quotes = item.quotes?.length ? item.quotes : [item.quote || item.passage].filter(Boolean);
    return html`<div class="small" key=${i}>
      ${item.answer && html`<div><b>${checks?.items?.find((c) => c.id === item.id)?.ask || item.id}</b> · ${answerText(item.answer)} · ${VIA[item.by] || item.by}</div>`}
      ${item.baseline_doc_id && html`<div class="small muted">${t`对照文件：${item.baseline_doc_id}`}</div>`}
      ${quotes.length > 0 && html`<blockquote>${quotes[0]}</blockquote>`}
      ${quotes.length > 1 && html`<details><summary>${t`其余 ${quotes.length - 1} 段原文`}</summary>
        ${quotes.slice(1).map((quote, index) => html`<blockquote key=${index}>${quote}</blockquote>`)}</details>`}</div>`;
  });
}

function ConfirmWatch({ symbol, prepared, row, onClose, done }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const working = useRef(false);
  const correcting = Boolean(row);
  const token = prepared.confirmation || prepared.token;
  const close = () => { if (!working.current) onClose(); };
  const confirm = async () => {
    if (working.current || !token) return;
    working.current = true;
    setBusy(true);
    setError("");
    try {
      const endpoint = correcting ? `${pathFor(symbol)}/orders/${row.id}/correction` : `${pathFor(symbol)}/authorise`;
      const placed = await api.post(endpoint, { confirmation: token, confirmed: true });
      if (correcting) {
        const status = placed?.status || "unknown";
        toast({ title: t("纠偏单回执"), body: [prepared.summary, STATUS[status] || LEG_STATUS[status] || status, placed?.detail].filter(Boolean).join(" · "),
          tone: ["accepted", "new", "filled"].includes(status) ? "good" : "watch", icon: "info", sticky: true });
      } else {
        toast({ title: t("事件狙击已生效"), body: symbol, tone: "good", icon: "check" });
      }
      done();
    } catch (e) {
      setError(errorText(e));
    } finally {
      working.current = false; setBusy(false);
    }
  };
  return html`<${Modal} title=${correcting ? t("确认提交纠偏单") : t("核对事件狙击")} onClose=${close}>
    <${Account} prepared=${prepared} />
    ${correcting ? html`<div class="advice"><b>${prepared.summary}</b><div class="small muted">
      ${t`首单实际成交 ${integer(prepared.correction.filled)} 股；本次纠偏 ${integer(prepared.correction.shares)} 股。`}</div></div>` :
      html`<div class="stack tight"><b>${symbol} · ${prepared.watch.what}</b><div>${prepared.watch.question}</div><${Times} monitor=${prepared.watch} /><${SourceScope} form=${prepared.watch.spec?.form} wait=${prepared.watch.wait_review} />
        ${prepared.exposure && html`<div class="event-quote stack tight">
          <b>${t`同一事件最多占用 ${usd(prepared.exposure.max_buy)} 购买力`}</b>
          <div>${prepared.exposure.sequence.map((r, n) => `${n + 1}. ${r.symbol} · ${usd(r.max_buy)}`).join(" → ")}</div>
          <span class="small muted">按每只股票最贵的买入走向计算，不计卖出所得。相同证据按签署顺序执行，前序失败、回执未知或等待 App 审批时停止。这里只确认当前股票。</span>
        </div>`}
        ${prepared.orders.map((leg) => html`<${Leg} key=${leg.key} leg=${leg} />`)}
        ${prepared.draftNotes?.length > 0 && html`<div class="stack tight">
          <b>${prepared.draftEdited ? t("修改前的起草依据") : t("起草依据")}</b>
          ${prepared.draftNotes.map((note) => html`<div class="small muted" key=${note}>${note}</div>`)}
        </div>`}
        <${Checklist} checks=${prepared.checks} rehearsal=${prepared.rehearsal} reference=${prepared.reference} outcomes=${prepared.orders} current=${isCurrent(prepared.watch.spec?.form)} form=${prepared.watch.spec?.form} />
        ${prepared.replaces?.length > 0 && html`<div class="note serious"><div><b>确认时同时撤销以下冲突预授权</b>
          ${prepared.replaces.map((r) => html`<div key=${r.id}>#${r.id} · ${r.symbol} · ${r.condition} · ${r.summary}</div>`)}
          <div class="small muted">如果预授权有变化，本次确认会停止，原预授权保留。</div></div></div>`}
        <div class="small muted">证据不足时不下单。</div></div>`}
    ${!prepared.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户，订单一旦成交用的是真钱。</div></div>`}
    <${Notes} lines=${prepared.cautions} />
    ${error && html`<div role="alert" class="note"><${Icon} name="alert" />${error}</div>`}
    <div class="row wrap" style="justify-content:flex-end">
      <button type="button" class="btn" disabled=${busy} onClick=${close}>${correcting ? t("取消") : t("返回修改")}</button>
      <button type="button" class="btn primary" disabled=${busy || !token} onClick=${confirm}>
        ${busy && html`<span class="spinner"></span>`}${correcting ? t("确认提交纠偏单") : t("确认事件狙击")}</button></div>
  <//>`;
}

function DraftForm(props) {
  const { symbol, plan, event } = props;
  const query = "?discovery=true&advisory_id=" + encodeURIComponent(plan.advisory_id) + "&event_id=" + encodeURIComponent(event.id);
  const state = useAsync(() => api.get(pathFor(symbol) + "/draft" + query), [symbol, plan.advisory_id, event.id]);
  if (state.error) return html`<div role="alert">${errorText(state.error)} <button class="btn" onClick=${state.reload}>重试</button></div>`;
  if (!state.data) return html`<div role="status">正在从计划起草事件狙击订单…</div>`;
  const monitor = state.data.monitor;
  const href = "#/events?" + new URLSearchParams({ symbol, advisory: plan.advisory_id, event: event.id });
  return html`<div class="stack">
    ${monitor && html`<div class="event-quote stack tight">
      <div class="row wrap between"><b>线索监测 · 只提醒</b><a class="btn small" href=${href}>配置监测</a></div>
      <${EventEstimate} compact estimate=${monitor.estimate} recipe=${monitor.spec.recipe} limit=${monitor.limit} />
    </div>`}
    <${WatchForm} ...${props} draft=${state.data} />
  </div>`;
}

function DraftOrder({ leg, excluded }) {
  if (!leg.side || excluded) return t("不下单");
  if (!validLimit(leg.limit) || !between(leg.qty, 1, leg.side === "buy" ? 1000000 : 100)) {
    return leg.side === "buy" ? t("限价买入 · 缺少可确认的价格或股数") : t("限价卖出 · 缺少可确认的价格或比例");
  }
  return leg.side === "buy" ? t`限价 ${money(+leg.limit)} 美元，买入至多 ${integer(+leg.qty)} 股`
    : t`限价 ${money(+leg.limit)} 美元，卖出可卖持仓的 ${integer(+leg.qty)}%`;
}

function WatchForm({ symbol, plan, event, draft, blocked: held, noCik, embedded = false, editing, onEdit, onPreview, onClose }) {
  const spec = draft.spec || {};
  const [named, setNamed] = useState((draft.names || []).join(", ")), [sample, setSample] = useState("");
  const [form, setForm] = useState(Object.hasOwn(FORMS, spec.form) ? spec.form : "");
  const [period, setPeriod] = useState(spec.period || ""), [due, setDue] = useState(spec.due || "");
  const [days, setDays] = useState(String(draft.days ?? "")), [fresh, setFresh] = useState(String(draft.fresh_seconds ?? ""));
  const [extended, setExtended] = useState(Boolean(draft.extended));
  const [wait, setWait] = useState(false);
  const [legs, setLegs] = useState(() => Object.fromEntries(event.outcomes.map((o) => {
    const leg = draft.orders?.[o.key];
    return [o.key, { side: leg?.side || "", qty: String(leg?.shares ?? leg?.sell_pct ?? ""), limit: String(leg?.limit_price ?? "") }];
  })));
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [draftEdited, setDraftEdited] = useState(false);
  const [compiled, setCompiled] = useState(null), [compiling, setCompiling] = useState(false);
  const [jobId, setJobId] = useState("");
  const drafting = useWork(jobId && `criteria:${jobId}`, compiling && Boolean(jobId));
  const source = sourceFor(form), periodic = source === "sec_filing", headline = source === "rtpr_wire";
  const names = namesOf(named);
  const bundle = source === "event_bundle";
  const fees = draft.monitor?.estimate;
  const blocked = held || (bundle
    ? !draft.bundle_ready ? t("请先启用事件监测和事件狙击。") : form === "MEDIA-2" && !draft.media_ready ? t("双媒体授权需要在访问与下单设置中单独开启。") : ""
    : draft.legacy_ready === false || (noCik && !headline) ? t("请核实 SEC 连接和公司 CIK。") : "");
  const binding = { advisory_id: plan.advisory_id, event_id: event.id, source,
    spec: { form, period: periodic ? period : "", due, ...(headline ? { names } : {}) } };
  const bindingKey = JSON.stringify([binding, headline || bundle ? sample.trim() : ""]);
  const checks = compiled?.bindingKey === bindingKey ? compiled : null;
  const beyond = new Map((checks?.checks.beyond || []).map((row) => [row.outcome, row.why]));
  const selected = Object.entries(legs).filter(([key, leg]) => leg.side && !beyond.has(key));
  const sourceReady = Boolean(source && due && (!periodic || period && due >= period));
  const namesReady = !headline || validNames(names);
  const rulesReady = sourceReady && namesReady;
  const ordersReady = selected.length > 0 && selected.every(([, leg]) =>
    validLimit(leg.limit) && between(leg.qty, 1, leg.side === "buy" ? 1000000 : 100));
  const termsReady = between(days, 1, 14) && between(fresh, 15, 600);
  const disconnected = form === "RTPR+8-K" && !draft.wire_ready || headline && !draft.headline_ready;
  const canCompile = rulesReady && !blocked && !disconnected;
  const canPreview = canCompile && ordersReady && termsReady && Boolean(checks?.checks_id);
  const active = useRef(true), request = useRef(false), autoCompile = useRef(!embedded && !bundle), autoPreview = useRef(true);
  const showing = useRef({ bindingKey, blocked });
  showing.current = { bindingKey, blocked };
  useEffect(() => () => { active.current = false; }, []);
  const edited = () => {
    autoPreview.current = false;
    setDraftEdited(true);
    setError("");
  };
  const ruleChanged = (setter, value) => {
    autoCompile.current = false;
    edited();
    setter(value);
    setCompiled(null);
  };
  const compile = async () => {
    if (embedded) autoPreview.current = true;
    if (!canCompile || request.current) return;
    request.current = true;
    setCompiling(true);
    setError("");
    setCompiled(null);
    setJobId("");
    const stillHere = () => active.current && showing.current.bindingKey === bindingKey;
    try {
      const path = pathFor(symbol) + "/checks";
      const start = path + "?background=true" + (checks?.job_id ? "&after=" + encodeURIComponent(checks.job_id) : "");
      let result, job, failures = 0;
      while (stillHere()) {
        try {
          result = job ? await api.get(path + "/" + encodeURIComponent(job))
            : await api.post(start, headline || bundle ? { ...binding, sample: sample.trim() } : binding);
          failures = 0;
          if (result?.checks_id) break;
          if (!result?.job_id || (job && job !== result.job_id)) throw new Error(t("没有收到完整的核对清单及演练结果。"));
          job = result.job_id;
          if (stillHere()) setJobId(job);
        } catch (e) {
          if (!(e instanceof TypeError || e?.status === 504)) throw e;
          if (++failures >= 4) throw new Error(t("连接中断，暂时读不到核对清单。恢复网络后再点生成，可接回同一任务。"));
        }
        await new Promise((resolve) => setTimeout(resolve, 1000 * (failures || 1)));
      }
      if (!stillHere()) return;
      if (!result?.checks_id || !result.checks?.items?.length || !result.rehearsal) throw new Error(t("没有收到完整的核对清单及演练结果。"));
      setCompiled({ ...result, bindingKey, job_id: job });
    } catch (e) {
      if (stillHere()) setError(errorText(e));
    } finally {
      request.current = false;
      if (active.current) setCompiling(false);
    }
  };
  useEffect(() => {
    if (canCompile && autoCompile.current && selected.length > 0) {
      autoCompile.current = false;
      compile();
    }
  }, [canCompile, selected.length]);
  const choose = (kind, field, value) => {
    edited();
    setLegs((current) => ({ ...current, [kind]: field === "side"
      ? { side: value, qty: "", limit: "" } : { ...current[kind], [field]: value } }));
  };
  const preview = async (submit) => {
    submit?.preventDefault();
    if (request.current || !canPreview) return;
    request.current = true;
    setBusy(true);
    setError("");
    const orders = Object.fromEntries(Object.entries(legs).map(([kind, leg]) => [kind,
      beyond.has(kind) || !leg.side ? null : {
        side: leg.side, type: "limit", limit_price: +leg.limit,
        ...(leg.side === "buy" ? { shares: +leg.qty } : { sell_pct: +leg.qty }),
      }]));
    const stillHere = () => active.current && showing.current.bindingKey === bindingKey && !showing.current.blocked;
    try {
      const checked = await api.post(pathFor(symbol) + "/confirmation", { ...binding, replace_conflicts: true,
        checks_id: checks.checks_id, days: +days, fresh_seconds: +fresh, extended, orders,
        ...(periodic ? { wait_review: wait } : {}) });
      if (!checked?.confirmation || !checked.watch?.spec || !Array.isArray(checked.orders) ||
          checked.orders.length !== event.outcomes.length || !event.outcomes.every((outcome) =>
            checked.orders.some((row) => row.key === outcome.key && row.label && row.criteria && (!beyond.has(row.key) || row.summary == null)))) {
        throw new Error(t("没有核对通过的事件狙击授权。"));
      }
      if (stillHere()) onPreview({ ...checked, checks: checked.checks || checked.watch.checks || checks.checks,
        rehearsal: checked.rehearsal || checks.rehearsal, reference: checks.reference, draftNotes: draft.notes, draftEdited });
    } catch (e) {
      if (stillHere()) setError(e instanceof TypeError ? t("清单已生成，但核对预授权时连接中断。请重新核对。") : errorText(e));
    } finally {
      request.current = false;
      if (active.current) setBusy(false);
    }
  };
  useEffect(() => {
    if (checks && !compiling && autoPreview.current) {
      autoPreview.current = false;
      if (canPreview) preview();
    }
  }, [checks, compiling]);
  const waiting = busy || compiling;
  return html`<form class="stack" onSubmit=${preview}>
    <div class="event-draft stack tight">
      <div class="row between wrap"><b>订单草稿</b>
        <button type="button" class="btn small" disabled=${waiting} aria-expanded=${editing} onClick=${() => onEdit(!editing)}>
          ${editing ? t("收起编辑") : t("编辑草稿")}</button></div>
      <dl class="event-facts">
        <dt>触发依据</dt><dd>${FORMS[form] || t("未选定")}</dd>
        ${bundle && draft.issuer && html`<dt>取证主体</dt><dd>${draft.issuer}</dd>`}
        ${periodic && html`<dt>报告期截止日</dt><dd>${period || "—"}</dd>`}
        <dt>监测截止日（美东）</dt><dd>${due || "—"}</dd>
        <dt>交易时段</dt><dd>${sessionText(extended ? "extended" : "regular")}</dd>
        <dt>预授权期限</dt><dd>${days ? t`最长 ${days} 天` : "—"}</dd>
        <dt>公告发布后的判定时限</dt><dd>${fresh ? t`${fresh} 秒` : "—"}</dd>
      </dl>
      <ul class="event-draft-orders">
        ${event.outcomes.map((o) => html`<li key=${o.key}><b>${o.label}</b><span><${DraftOrder} leg=${legs[o.key]} excluded=${beyond.has(o.key)} /></span></li>`)}
      </ul>
      ${headline && html`<dl class="event-facts"><dt>标题须出现的公司名称</dt><dd>${names.join(" / ") || "—"}</dd></dl>`}
      <${SourceScope} form=${form} wait=${wait} />
      ${periodic && html`<label class="field"><span>何时提交</span>
        <select class="input" disabled=${waiting} value=${wait ? "agreed" : "first"} onChange=${(e) => { edited(); setWait(e.currentTarget.value === "agreed"); }}>
          <option value="first">初判得出走向就提交</option><option value="agreed">一致后再提交</option></select>
        ${draft.wait_seconds && html`<span class="small muted">${t`选「一致后再提交」，最多多等约 ${draft.wait_seconds} 秒，等待时价格可能变化。公告发布后的判定时限不变，超时不提交。`}</span>`}</label>`}
      ${bundle && html`<div class="small muted stack tight">
        <div>演练和复核占用订阅额度。快模初判计入监测的取证预算，额度不足不触发。</div>
        ${fees?.uses_decision_judge && fees.decision_10k_usd != null && html`<div>${t`初判每万输入词元约 ${usd(fees.decision_10k_usd)}，全部签署事件每日共用取证上限 ${usd(fees.verification_usd)}。`}</div>`}
      </div>`}
      ${disconnected && html`<div class="note" role="status"><div>${headline
        ? t("请在设置中开启“RTPR 标题单独触发”及 RTPR 入库与提醒，连接就绪后重新打开草稿。")
        : t("请在设置中开启 RTPR 入库与提醒，连接就绪后重新打开草稿。")}
        ${headline && html` <a href="#/settings?group=trading">设置</a>`}</div></div>`}
      ${blocked && !held && html`<div class="note" role="status"><${Icon} name="info" /><div>${blocked}</div></div>`}
      ${draft.notes?.length > 0 && html`<details class="plan-more"><summary>查看起草依据</summary>
        <div class="stack tight">${draft.notes.map((note) => html`<div key=${note}>${note}</div>`)}</div></details>`}
    </div>
    ${!sourceReady && html`<div class="note" role="status"><${Icon} name="info" /><div>当前计划缺少可核实的公告类型或日期。草稿可查看，暂不能确认预授权。</div></div>`}
    ${sourceReady && !namesReady && html`<div class="note" role="status"><${Icon} name="info" /><div>请在“编辑草稿”中填写标题须出现的公司名称：1 到 6 个，每个 2 到 60 个字符，不能重复。</div></div>`}
    ${rulesReady && !selected.length && html`<div class="note" role="status"><${Icon} name="info" /><div>没有可按公告直接提交的订单。需要等待价位的步骤仍按原计划处理。</div></div>`}
    ${rulesReady && !termsReady && html`<div class="note" role="status"><${Icon} name="info" /><div>草稿缺少有效期限。请核对预授权有效天数及判定时限。</div></div>`}
    ${rulesReady && selected.length > 0 && !ordersReady && html`<div class="note" role="status"><${Icon} name="info" /><div>草稿缺少可确认的限价或数量。可以编辑；在补齐之前不会进入预授权核对。</div></div>`}
    ${editing && html`<fieldset class="event-draft-edit stack" disabled=${waiting}>
      <legend>编辑触发条件和订单</legend>
      <div class="form-grid">
        <label class="field"><span>公告类型</span><select class="input" value=${form} onChange=${(e) => { const next = e.currentTarget.value; ruleChanged(setForm, next); setFresh(next === "MEDIA-2" ? "300" : "180"); setSample(""); }}>
          <option value="">选择公告类型</option>
          ${draft.bundle_forms?.length > 0 && html`<optgroup label="事件核实">
            ${draft.bundle_forms.map((kind) => html`<option key=${kind} value=${kind}>${FORMS[kind]}</option>`)}
          </optgroup>`}
          ${!draft.cross && html`<optgroup label="SEC 定期报告"><option value="10-Q">${FORMS["10-Q"]}</option><option value="10-K">${FORMS["10-K"]}</option></optgroup>
          <optgroup label="公司临时报告和监管公告"><option value="8-K">${FORMS["8-K"]}</option><option value="SEC-LR">${FORMS["SEC-LR"]}</option>
            <option value="8-K+SEC-LR">${FORMS["8-K+SEC-LR"]}</option>
            <option value="RTPR+8-K">${FORMS["RTPR+8-K"]}</option></optgroup>
          <optgroup label="公司新闻稿"><option value="RTPR">${FORMS.RTPR}</option></optgroup>`}
        </select></label>
        ${headline && html`<label class="field"><span>标题须出现的公司名称</span>
          <input class="input" type="text" value=${named} placeholder="Example, Example Energy" onInput=${(e) => ruleChanged(setNamed, e.currentTarget.value)} />
          <span class="small muted">逐字匹配，不区分大小写，用逗号分隔，最多 6 个。按公司新闻稿的自称填写简称或品牌名。</span></label>`}
        ${bundle && html`<label class="field wide"><span>自拟样本原文（可选）</span>
          <textarea class="input" maxlength="600" value=${sample} onInput=${(e) => ruleChanged(setSample, e.currentTarget.value)}></textarea>
          <span class="small muted">没有同类历史材料时，填写 20 到 600 字的模拟原文。样本只用于生成和演练清单。</span></label>`}
        ${headline && html`<label class="field wide"><span>自拟样本标题（可选）</span>
          <input class="input" type="text" maxlength="600" value=${sample} placeholder="Example Receives FDA Approval for …" onInput=${(e) => ruleChanged(setSample, e.currentTarget.value)} />
          <span class="small muted">填写你预期会出现的标题，用来演练核对清单。新闻库里没有带标题的 RTPR 新闻稿时必须填写。</span></label>`}
        ${periodic && html`<label class="field"><span>报告期截止日</span><input class="input" type="date" value=${period} onInput=${(e) => ruleChanged(setPeriod, e.currentTarget.value)} /></label>`}
        <label class="field"><span>监测截止日（美东）</span><input class="input" type="date" value=${due} min=${periodic && period || undefined} onInput=${(e) => ruleChanged(setDue, e.currentTarget.value)} /></label>
        <label class="field"><span>预授权有效天数</span><input class="input" type="number" min="1" max="14" step="1" value=${days} onInput=${(e) => { edited(); setDays(e.currentTarget.value); }} /></label>
        <label class="field"><span>公告发布后的判定时限（秒）</span><input class="input" type="number" min="15" max="600" step="1" value=${fresh} onInput=${(e) => { edited(); setFresh(e.currentTarget.value); }} /></label>
        <label class="field"><span>交易时段</span><select class="input" value=${extended ? "extended" : "regular"} onChange=${(e) => { edited(); setExtended(e.currentTarget.value === "extended"); }}>
          <option value="regular">常规交易时段</option><option value="extended">常规及盘前盘后</option></select></label>
      </div>
      ${event.outcomes.map((outcome) => {
        const kind = outcome.key, v = legs[kind];
        return html`<fieldset class="event-order stack tight" key=${kind}><legend>${outcome.label}</legend>
          <div class="small muted">${outcome.evidence || outcome.then || outcome.label}</div>
          ${beyond.has(kind) && html`<div class="small muted">${beyond.get(kind)}</div>`}
          <label class="field"><span>执行方式</span><select class="input" disabled=${beyond.has(kind)} value=${beyond.has(kind) ? "" : v.side} onChange=${(e) => choose(kind, "side", e.currentTarget.value)}>
            <option value="">不下单</option><option value="buy">限价买入</option><option value="sell">限价卖出</option></select></label>
          ${v.side && !beyond.has(kind) && html`<div class="form-grid"><label class="field"><span>${v.side === "buy" ? t("最多买入股数") : t("卖出比例（占可卖持仓）")}</span>
            <input class="input" type="number" min="1" max=${v.side === "sell" ? "100" : "1000000"} step="1"
              value=${v.qty} onInput=${(e) => choose(kind, "qty", e.currentTarget.value)} /></label>
            <label class="field"><span>${v.side === "buy" ? t("最高买价（美元）") : t("最低卖价（美元）")}</span>
              <input class="input" type="number" min="0.01" step="0.01" value=${v.limit} onInput=${(e) => choose(kind, "limit", e.currentTarget.value)} /></label>
          </div>`}
        </fieldset>`;
      })}
    </fieldset>`}
    ${compiling && html`<${WorkLive} told=${drafting} label=${headline ? t("正在生成核对清单并用样本标题演练…") : t("正在生成核对清单并用历史公告演练…")} />`}
    ${checks && html`<details class="plan-more"><summary>查看核对清单和演练</summary>
      <${Checklist} checks=${checks.checks} rehearsal=${checks.rehearsal} reference=${checks.reference} outcomes=${event.outcomes} current=${!periodic} form=${form} />
      <button type="button" class="btn small" disabled=${waiting || !canCompile} onClick=${compile}>重新生成核对清单</button>
    </details>`}
    <details class="plan-more"><summary>查看提交条件</summary>
      <div class="small muted">只提交当日限价单。公司申报按 SEC 受理时间、诉讼公告按 SEC 发布时间、新闻稿标题按 RTPR 标注的发布时间起算，须在 90 秒内发现，并在设定时限内完成判定。超时或错过交易时段不补发。</div>
      <div class="small muted">买入数量受计划整手设定或研判仓位上限约束。</div>
    </details>
    ${error && html`<div class="note" role="alert"><${Icon} name="alert" />${error}</div>`}
    <div class="row wrap">
      ${!compiling && !checks && !blocked && rulesReady && selected.length > 0 && html`<button type="button" class=${embedded ? "btn primary" : "btn"} disabled=${waiting || !canCompile || (embedded && (!ordersReady || !termsReady))} onClick=${compile}>${embedded ? t("演练并核对订单") : t("生成核对清单")}</button>`}
      ${(!embedded || checks) && html`<button type="submit" class="btn primary" disabled=${waiting || !canPreview}>
        ${busy && html`<span class="spinner"></span>`}核对事件狙击</button>`}
      <button type="button" class="btn" disabled=${busy} onClick=${onClose}>取消</button>
    </div>
  </form>`;
}

function Verdict({ title, verdict, outcomes, checks }) {
  if (!verdict?.outcome) return null;
  const name = outcomes.find((o) => o.key === verdict.outcome)?.label || t("证据不足");
  return html`<div class="stack tight"><div><b>${title}：</b>${name}</div>
    ${verdict.reason && html`<div class="small muted">${verdict.reason}</div>`}
    <${Answers} items=${verdict.evidence} checks=${checks} /></div>`;
}

function Monitor({ symbol, monitor, changed, onCorrection }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const src = safeDocument(monitor.url, monitor.spec?.cik, monitor.doc_id);
  const possible = (monitor.orders || []).filter((order) => order.correction_available);
  const seen = possible.map((order) => order.assessment?.checked_at || "").join("/");
  const refresh = useRef(changed);
  refresh.current = changed;
  useEffect(() => {
    // The desk pushes a new reading. Also recover from a missed push while the decision is recent.
    if (!possible.length || !monitor.disagreement) return;
    const when = Date.parse(monitor.decided_at || monitor.review?.judged_at);
    if (!Number.isFinite(when) || Date.now() - when > 86400000) return;
    const timer = setInterval(() => {
      if (!document.hidden) refresh.current?.();
    }, possible.every((order) => order.assessment) ? 31000 : 6000);
    return () => clearInterval(timer);
  }, [symbol, monitor.id, monitor.disagreement, possible.length, seen]);
  const call = async (fn) => {
    if (busy) return;
    setBusy(true); setError("");
    try { await fn(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  };
  const revoke = () => call(async () => {
    if (!window.confirm(t("撤销此事件狙击授权？尚未提交的订单将不再发出。"))) return;
    await api.del(`${pathFor(symbol)}/${monitor.id}`);
    changed();
  });
  const correction = (order) => call(async () => {
    const prepared = await api.post(`${pathFor(symbol)}/orders/${order.id}/correction/confirmation`);
    if (!(prepared?.confirmation || prepared?.token) || !prepared.correction?.shares || !prepared.summary) {
      throw new Error(t("没有核对通过的纠偏单。"));
    }
    onCorrection({ prepared, row: order });
  });
  return html`<article class="event-watch-record stack tight">
    <div class="row between wrap"><b>${symbol} · ${monitor.what}</b>
      <span class="small muted">${AUTH_STATUS[monitor.status] || monitor.status}</span></div>
    <div>${monitor.question}</div>
    ${monitor.detail && html`<div class="small">${monitor.detail}</div>`}
    <div class="row wrap small muted"><span>${t`计划节点：${monitor.event_id}`}</span>
      ${monitor.paper != null && html`<span>${monitor.paper ? t("模拟盘") : t("实盘")}</span>`}
      ${monitor.doc_id && (src ? html`<a href=${src} target="_blank" rel="noopener noreferrer">${t`SEC 公告 · ${monitor.doc_id}`}</a>`
        : monitor.source === "rtpr_wire" ? html`<span>RTPR 新闻稿标题</span>` : html`<span>${monitor.doc_id}</span>`)}
    </div>
    ${monitor.last_attempt && html`<div class="small muted">${dateTime(monitor.last_attempt.started_at)} · ${monitor.last_attempt.reason || t("已记录核实过程")}</div>`}
    ${(monitor.fast?.documents || []).map((doc, n) => html`<div key=${doc.key} class="small stack tight">
      <div>${doc.origin} · ${fullDate(doc.published)} ${publicLink(doc.url) && html`<a href=${publicLink(doc.url)} target="_blank" rel="noopener noreferrer">查看原文</a>`}</div>
      ${monitor.review?.per_document?.[n]?.map((r) => html`<blockquote>${r.quote}</blockquote>`)}
    </div>`)}
    ${monitor.source === "rtpr_wire" && (monitor.fast?.headline || monitor.review?.headline) &&
      html`<blockquote>${monitor.fast?.headline || monitor.review?.headline}</blockquote>`}
    <${Verdict} title=${t("初判")} outcomes=${monitor.outcomes} checks=${monitor.checks} verdict=${monitor.fast} />
    <${Verdict} title=${t("独立复核")} outcomes=${monitor.outcomes} checks=${monitor.checks} verdict=${monitor.review} />
    <${Verdict} title=${t("影子判读（只记录，不决定订单）")} outcomes=${monitor.outcomes} checks=${monitor.checks} verdict=${monitor.shadow} />
    ${monitor.shadow?.outcome && monitor.fast?.outcome && html`<div class="small muted">${monitor.shadow.outcome === monitor.fast.outcome
      ? t("影子判读与初判一致。") : t("影子判读与初判不一致：这只是对照记录，订单仍按初判和复核的规则处理。")}</div>`}
    ${monitor.disagreement && html`<div class="note"><${Icon} name="alert" /><div class="stack tight">
      <b>${monitor.review?.outcome === "unknown" ? t("复核尚无结论，建议暂缓追加操作。") : t("初判与复核不同，未自动纠偏。")}</b>
      ${possible.length ? possible.map((o) => {
        const check = o.assessment;
        return html`<div key=${o.id} class="stack tight">
          ${!check ? html`<div class="small muted" role="status">正在读取首单回执、持仓和报价…</div>` :
            !check.ready ? html`<div class="small">${check.reason}</div>` :
            html`<div class="small">${t`首单实成 ${integer(check.filled)} 股 · 持仓 ${integer(check.held)} 股 · 可卖 ${integer(check.sellable)} 股`}</div>
              <b>${check.summary}</b>
              <div><button type="button" class="btn small" disabled=${busy} onClick=${() => correction(o)}>预览纠偏单</button></div>`}
          ${check?.checked_at && html`<div class="small muted">${t`核对于 ${dateTime(check.checked_at)}`}</div>`}
        </div>`;
      }) : html`<div class="small muted">${monitor.orders?.some((o) => o.correction_sent)
        ? t("纠偏单已有记录，系统不会重复提交。") : t("目前没有可纠偏的成交，建议暂缓追加操作。")}</div>`}
    </div></div>`}
    <details class="plan-more"><summary>查看预授权和订单记录</summary>
      <div class="stack tight"><${Times} monitor=${monitor} /><${SourceScope} form=${monitor.spec?.form} wait=${monitor.wait_review} /><${Checklist} checks=${monitor.checks} outcomes=${monitor.outcomes} />
        ${monitor.outcomes.map((o) => html`<${Leg} key=${o.key} leg=${{ ...o, ...monitor.orders?.find((order) => order.branch === o.key) }} />`)}
      </div></details>
    ${monitor.status === "armed" && html`<div><button type="button" class="btn small" disabled=${busy} onClick=${revoke}>撤销事件狙击</button></div>`}
    ${error && html`<div class="note" role="alert"><${Icon} name="alert" />${error}</div>`}
  </article>`;
}

/** One event, already selected in the action card. Fetching a draft never starts a model job.
 * The reader starts the rehearsal, then reviews the exact same confirmation as on the plan page. */
export function Announcement({ noCik, symbol, event, plan, onChanged, onClose }) {
  const [editing, edit] = useState(false);
  const [preview, show] = useState(null);
  return html`<div class="long-watch event-watch">
    <${DraftForm} symbol=${symbol} event=${event} plan=${plan} blocked="" noCik=${noCik} embedded editing=${editing} onEdit=${edit}
      onClose=${onClose} onPreview=${show} />
    ${preview && html`<${ConfirmWatch} symbol=${symbol} prepared=${preview}
      onClose=${() => { show(null); edit(true); }} done=${() => { show(null); onChanged({ status: "armed", target: event.id, branch: "watch" }); }} />`}
  </div>`;
}

/** Show the original reading, its review and any available correction without leaving the card. */
export function WatchRecord({ symbol, monitor, onChanged }) {
  const [correction, show] = useState(null);
  return html`<div class="event-watch">
    <${Monitor} symbol=${symbol} monitor=${monitor} changed=${onChanged} onCorrection=${show} />
    ${correction && html`<${ConfirmWatch} symbol=${symbol} ...${correction} onClose=${() => show(null)}
      done=${() => { show(null); onChanged(); }} />`}
  </div>`;
}

export function EventWatchCard({ symbol, plan, onChanged, initialEventId }) {
  const advisoryId = plan?.advisory_id;
  const [selection, setSelection] = useState(() => initialEventId ? { symbol, advisoryId, id: initialEventId } : null);
  const [preview, setPreview] = useState(null);
  const [editingKey, setEditingKey] = useState("");
  const eventId = selection?.symbol === symbol && selection?.advisoryId === advisoryId ? selection.id : "";
  const selectEvent = (id) => {
    setSelection(id ? { symbol, advisoryId, id } : null);
    setPreview(null);
    setEditingKey("");
  };
  useEffect(() => {
    if (initialEventId) return;
    const open = (e) => {
      if (e.detail?.symbol !== symbol) return;
      setSelection({ symbol, advisoryId, id: e.detail.id });
      setPreview(null);
      setEditingKey("");
      document.getElementById("event-watch")?.scrollIntoView({ block: "start" });
    };
    window.addEventListener("qp:open-event-watch", open);
    return () => window.removeEventListener("qp:open-event-watch", open);
  }, [symbol, advisoryId, initialEventId]);
  const state = useAsync(() => api.get(pathFor(symbol)), [symbol, advisoryId]);
  useLive(["plan", "orders", "advisory", "alert", "settings", "reconnected"], state.reload, 300, (detail) => !detail?.symbol || detail.symbol === symbol);
  const reloadAll = () => { state.reload(); onChanged?.(); };
  const monitors = state.data?.watches || [];
  const events = (plan?.graph?.events || []).filter((e) => e.what && e.question && e.outcomes && announceable(e));
  const blocked = !state.data || state.error ? t("正在核实预授权条件。") : state.data.blocked_reason || "";
  const selected = events.find((e) => e.id === eventId);
  const draftKey = selected ? JSON.stringify([symbol, advisoryId, selected.id]) : "";
  const modal = preview && (preview.row || draftKey && draftKey === preview.draftKey && !blocked) ? preview : null;
  useEffect(() => {
    if (preview && !modal) setPreview(null);
  }, [preview, modal]);
  if (!events.length && !monitors.length && !state.error) return null;
  return html`<div class="section-gap event-watch" id=${initialEventId ? undefined : "event-watch"}>
    <${Card} title="事件狙击" icon="doc" sub="按计划起草限价单。确认后，所选公告的判定结果可触发订单。"
      fold=${eventId || modal || monitors.some((row) => row.status === "armed") ? "" : "event-watch"}
      summary=${monitors.length ? t`${monitors.length} 份预授权记录` : t`可为 ${events.length} 项待定事件起草事件狙击订单`}>
      <div class="stack">
        ${state.data?.discovery && html`<div><a href=${`#/events?symbol=${encodeURIComponent(symbol)}`}>查看本股线索与费用</a></div>`}
        ${monitors.map((row) => html`<${Monitor} key=${row.id} symbol=${symbol} monitor=${row} changed=${reloadAll} onCorrection=${setPreview} />`)}
        ${state.error && html`<div role="alert" class="note"><${Icon} name="alert" /><div>${errorText(state.error)}
          <button class="btn small" type="button" onClick=${state.reload}>重试</button></div></div>`}
        ${events.length > 0 && html`<label class="field"><span>计划事件</span>
          <select class="input" value=${selected?.id || ""} onChange=${(e) => selectEvent(e.currentTarget.value)}>
            <option value="">选择待定事件</option>
            ${events.map((e) => html`<option key=${e.id} value=${e.id}>${e.what} · ${e.question}</option>`)}</select></label>`}
        ${selected && blocked && html`<div class="note" role="status"><${Icon} name="info" /><div>${blocked}
          ${state.data?.blocked_reason && html` <a href="#/settings?group=trading">设置</a>`}</div></div>`}
        ${selected && html`<${DraftForm} key=${draftKey} symbol=${symbol} plan=${plan} event=${selected} blocked=${blocked}
          noCik=${Boolean(state.data && !state.data.cik)}
          editing=${editingKey === draftKey} onEdit=${(open) => setEditingKey(open ? draftKey : "")}
          onPreview=${(prepared) => setPreview({ prepared, row: null, draftKey })} onClose=${() => selectEvent("")} />`}
      </div>
    <//>
    ${modal && html`<${ConfirmWatch} symbol=${symbol} prepared=${modal.prepared} row=${modal.row}
      onClose=${() => { setPreview(null); if (!modal.row) setEditingKey(draftKey); }}
      done=${() => { selectEvent(""); reloadAll(); }} />`}
  </div>`;
}
