// Discovery is advisory. Only the stock's separate order dialog accepts a signature.
import { api } from "../api.js";
import { EventEstimate, METHODS, publicLink, usd } from "../event-estimate.js";
import { ago, dateTime, integer } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Card, Chip, Empty, Icon, Meter, Modal, toast, useAsync, useLive } from "../ui.js";

const POOLS = { screen: t("新闻快筛"), poll: t("定期检索"), burst: t("突发加查"), verify: t("签署取证") };
const SETTINGS = "#/settings?group=events";
const PATH = "/event-monitors";
const DEFAULT = { methods: ["news", "quick", "search", "deep"], query: "", url: "", interval: 1800,
  days: 14, daily_cents: 60, minute_pct: 1.5, five_pct: 3, volume_ratio: 4 };
const paused = (row, data) => row.status === "paused" || (row.automatic && !data.automatic);
const limits = (n) => n > 0 ? n : 1;
const activeMethods = (row) => row.estimate.methods.filter((m) => m.enabled);
const issues = (row) => row.estimate.methods.some((m) => !m.enabled ||
  ["limited", "error"].includes(row.health?.[m.key]?.status));

function Budget({ data: d }) {
  return html`<${Card} title="共享监测预算" icon="wallet" sub=${t`美东日期 ${d.day} · 美元`}
    actions=${html`<a href=${SETTINGS} class="btn small"><${Icon} name="settings" size=${14} />预算与来源</a>`}>
    <div class="stack">
      <div class="event-numbers">
        <div><span>今日已计费</span><strong>${usd(d.spent)}</strong></div>
        <div><span>待回执预留</span><strong>${usd(d.held)}</strong></div>
        <div><span>今日可用</span><strong>${usd(d.remaining)}</strong></div>
        <div><span>常规日费估计</span><strong>${usd(d.estimate)}</strong></div>
      </div>
      <${Meter} label=${t`今日上限 ${usd(d.limit)}`} value=${d.held + d.spent} max=${limits(d.limit)}
        display=${t`已计费及预留 ${usd(d.spent + d.held)}`} />
      <details class="plan-more"><summary>${t`今日调用 ${integer(d.calls)} 次，含订阅 ${integer(d.subscription_calls)} 次`}</summary>
        <div class="event-pools">${Object.entries(d.categories).map(([key, pool]) => html`<div key=${key}>
          <${Meter} label=${POOLS[key]} value=${pool.used} max=${limits(pool.limit)} display=${`${usd(pool.used)} / ${usd(pool.limit)}`} />
        </div>`)}</div>
        <div class="small muted stack tight">
          <div>${t`已记录 ${integer(d.tokens)} 词元。未按预算限流的常规日费估计为 ${usd(d.uncapped)}。`}</div>
          <div>同文快筛及相同查询按共享请求估算。突发查证与签署取证按发生次数计入各自额度，未使用的额度不跨项挪用。</div>
          <div>这里只统计新增监测调用。现有订阅费、普通研判和既有授权不在此表。费用根据费率及回执估算，服务商账单为准。</div>
        </div>
      </details>
    </div>
  <//>`;
}

function Signal({ item }) {
  const link = publicLink(item.url);
  return html`<li class="event-signal">
    <div class="row wrap small muted"><b>${METHODS[item.source] || item.source}</b>
      <time dateTime=${item.at}>${dateTime(item.at)}</time>
      ${item.published_at && html`<span>${t`来源发布时间 ${dateTime(item.published_at)}`}</span>`}</div>
    ${link ? html`<a href=${link} target="_blank" rel="noopener noreferrer">${item.title} <${Icon} name="external" size=${12} /></a>`
      : html`<span>${item.title}</span>`}
  </li>`;
}

function MonitorRow({ item, data, onEdit, reload }) {
  const [busy, setBusy] = useState(false);
  const s = item.spec, latest = item.observations[0], off = paused(item, data);
  const active = activeMethods(item);
  const toggle = async () => {
    setBusy(true);
    try {
      await api.put(PATH + "/" + encodeURIComponent(item.id), { revision: item.revision, active: !!off });
      reload();
    } catch (err) {
      toast({ title: err.message, icon: "alert", tone: "serious" });
      reload();
    } finally { setBusy(false); }
  };
  const state = !data.enabled ? t("总开关已关") : off ? t("已暂停") : data.demo ? t("演示") :
    !active.length ? t("无可用来源") : item.estimate.hot ? t("已加快") : t("监测中");
  const switchBlocked = (off && (!data.enabled || (item.automatic && !data.automatic)));
  const target = "#/stock/" + encodeURIComponent(s.symbol) + "?watch=" + encodeURIComponent(s.event_id);
  return html`<article class="event-item">
    <div class="event-item-head">
      <div class="stack tight">
        <div class="row wrap">
          <b class="event-ticker">${s.symbol || t("跨市场")}</b><span class="small muted">${s.event_id ? t("计划事件") : t("临时关注")}</span>
          <${Chip} icon=${off || !data.active ? "clock" : "eye"}>${state}<//>
          ${item.watch_id && html`<${Chip} icon="shield">${t`另有授权 #${item.watch_id}`}<//>`}
          ${item.shared > 1 && html`<span class="small muted">${t`与 ${item.shared - 1} 项共用线索`}</span>`}
        </div>
        <h3>${s.what}</h3>
        <div class="row wrap small muted">
          <span>${t`${active.length}/${item.estimate.methods.length} 种方式可用`}</span>
          <span>${t`预计每天 ${usd(item.estimate.daily_usd)}`}</span>
          <span>${t`已计费及预留 ${usd(item.spent_or_held)}`}</span>
        </div>
      </div>
      <div class="row wrap event-row-actions">
        <button type="button" class="btn small" onClick=${() => onEdit(item)}>调整</button>
        <button type="button" class="btn small" onClick=${toggle} disabled=${busy || switchBlocked}>${off ? t("恢复监测") : t("暂停")}</button>
      </div>
    </div>
    ${latest && html`<div class="event-latest"><span>${ago(latest.at)}</span><span>${latest.title}</span></div>`}
    <details class="plan-more event-details"><summary>来源、费用和最近线索</summary>
      <div class="event-detail-grid">
        <${EventEstimate} estimate=${item.estimate} recipe=${s.recipe} limit=${data.limit} health=${item.health} />
        <div class="stack small">
          <div class="stack tight muted">
            <span>${t`跟踪至 ${dateTime(s.expires_at)}`}</span>
            ${s.target && html`<span>${t`预计公布 ${dateTime(s.target)}`}</span>`}
            ${s.recipe.query && html`<span>${t`公开检索词 · ${s.recipe.query}`}</span>`}
            ${s.recipe.url && html`<span>${s.recipe.url}</span>`}
            ${s.recipe.methods.includes("move") && html`<span>${t`1 分钟 ${s.recipe.minute_pct}% · 5 分钟 ${s.recipe.five_pct}% · 量比 ${s.recipe.volume_ratio} 倍`}</span>`}
          </div>
          ${item.observations.length ? html`<ol class="event-signals">${item.observations.map((o, n) => html`<${Signal} key=${n} item=${o} />`)}</ol>`
            : html`<span class="muted">尚无新线索。没有发现材料不能证明事件未发生。</span>`}
          ${s.event_id && html`<div><a class="btn small" href=${target}>${item.watch_id ? t("查看签署记录") : t("查看计划与订单草稿")}</a></div>`}
          ${item.watch_id && html`<div class="muted">暂停线索监测不会撤销另行签署的授权。</div>`}
        </div>
      </div>
    </details>
  </article>`;
}

function EditRecipe({ initial, data, close, saved }) {
  const { spec, id, revision } = initial;
  const [what, setWhat] = useState(spec?.what || ""), [symbol, setSymbol] = useState(spec?.symbol || "");
  const [recipe, setRecipe] = useState(spec?.recipe || DEFAULT);
  const [quote, setQuote] = useState(null), [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const plan = !!spec?.advisory_id;
  const request = { what: plan ? "" : what.trim(), symbol: symbol.trim().toUpperCase(), recipe,
    advisory_id: spec?.advisory_id || 0, event_id: spec?.event_id || "", revision: revision || 0,
    monitor_id: revision ? id : "" };
  const token = JSON.stringify(request);
  const has = (key) => recipe.methods.includes(key);
  const set = (key, value) => setRecipe((r) => ({ ...r, [key]: value }));
  const toggle = (key) => {
    const next = new Set(recipe.methods);
    if (has(key)) { next.delete(key); if (key === "news") next.delete("quick"); }
    else { if (key === "quick") next.add("news"); next.add(key); }
    setRecipe((r) => ({ ...r, methods: [...next], url: next.has("page") ? r.url : "" }));
  };
  const ready = what.trim() && recipe.methods.length && (!(has("deep") || has("search")) || recipe.query.trim()) &&
    (!has("page") || recipe.url.trim());
  useEffect(() => {
    let live = true;
    setError("");
    setQuote(null);
    if (!ready) return;
    const timer = setTimeout(() => {
      api.post(PATH + "/preview", request).then((value) => {
        if (live) setQuote({ ...value, token });
      }, (reason) => {
        if (live) setError(reason.status === 422 ? t("请检查参数、公开检索词和网址。") : reason.message);
      });
    }, 225);
    return () => { live = false; clearTimeout(timer); };
  }, [token]);
  const preview = quote?.token === token && quote;
  const save = async (e) => {
    e.preventDefault();
    if (!preview || running.current || !data.enabled) return;
    running.current = true;
    setBusy(true);
    try {
      await api.post(PATH, { ...request, binding: preview.binding });
      toast({ title: data.demo ? t("已保存演示监测") : t("已启用监测"), tone: "good", icon: "check" });
      saved();
    } catch (err) {
      setError(err.message);
    } finally { running.current = false; setBusy(false); }
  };
  const number = (key, label, min, max, step = 1) => html`<label class="field">
    <span class="label">${label}</span><input class="input" type="number" required min=${min} max=${max} step=${step}
      value=${recipe[key]} onInput=${(e) => set(key, e.currentTarget.value === "" ? "" : Number(e.currentTarget.value))} /></label>`;
  return html`<${Modal} wide title=${id ? t("调整监测") : t("新增临时关注")} onClose=${close}>
    <form class="stack" onSubmit=${save}>
      <fieldset class="event-editor stack" disabled=${busy}>
        <div class="form-grid">
          <label class="field"><span class="label">关注的公开事件</span>
            <input required class="input" maxlength="160" value=${what} disabled=${plan}
              placeholder="例如，美国公布最新 CPI" onInput=${(e) => setWhat(e.currentTarget.value)} /></label>
          <label class="field"><span class="label">关联股票（可选）</span>
            <input class="input" maxlength="10" placeholder="NVDA" disabled=${plan || !!revision} value=${symbol}
              onInput=${(e) => setSymbol(e.currentTarget.value.toUpperCase())} /></label>
        </div>
        <div class="stack tight"><b>组合监测方式</b>
          <div class="event-choices">${Object.entries(METHODS).map(([key, label]) => html`<label key=${key}>
            <input type="checkbox" checked=${has(key)} onChange=${() => toggle(key)} />${label}</label>`)}</div>
          <span class="small muted">快筛随新闻运行。异动和停牌只唤醒查证。官方公报支持美联储、BLS、BEA 及 BIS，法院目录限已接入的案号。</span>
        </div>
        <div class="form-grid">
          <label class="field wide"><span class="label">公开检索词</span>
            <input class="input" maxlength="180" required=${has("search") || has("deep")} placeholder="US CPI BLS"
              value=${recipe.query} onInput=${(e) => set("query", e.currentTarget.value)} />
            <span class="hint">只填写公开名称、事件或案号。不要包含持仓、交易指令、账号或密钥。</span>
          </label>
          ${has("page") && html`<label class="field wide"><span class="label">公开网页（仅 HTTPS，无参数）</span>
            <input type="url" class="input" required maxlength="512" value=${recipe.url}
              onInput=${(e) => set("url", e.currentTarget.value)} /></label>`}
          ${has("search") && html`<label class="field"><span class="label">常规检索间隔</span>
            <select class="select" value=${recipe.interval} onChange=${(e) => set("interval", Number(e.currentTarget.value))}>
              ${[10, 30, 60, 300, 900, 1800, 3600].map((n) => html`<option key=${n} value=${n}>${n < 60 ? t`${n} 秒` : t`${n / 60} 分钟`}</option>`)}
            </select><span class="hint">Google 新闻常规间隔至少 15 分钟。</span></label>`}
          ${number("days", t("从保存时起跟踪天数"), 1, 120)}
          ${number("daily_cents", t("本项每天最多（美分）"), 0, 500)}
          ${has("move") && html`${number("minute_pct", t("1 分钟涨跌幅（%）"), 0.5, 25, 0.1)}
            ${number("five_pct", t("5 分钟涨跌幅（%）"), 1, 50, 0.1)}
            ${number("volume_ratio", t("成交量倍数"), 2, 50, 0.1)}`}
        </div>
      </fieldset>
      <div class="event-quote" aria-live="polite">
        ${preview ? html`<${EventEstimate} estimate=${preview.estimate} recipe=${recipe} limit=${preview.limit} />`
          : !error && html`<span class="small muted">${ready ? t("正在估算…") : t("填写公开事件、监测方式和所需检索词后查看预计费用。")}</span>`}
        ${error && html`<div role="alert" class="note">${error}</div>`}
      </div>
      ${!data.enabled && html`<a href=${SETTINGS}>先在设置中启用事件监测</a>`}
      <div class="row between wrap"><span class="muted small">查到可靠消息时提醒，不会确认或撤销订单。</span>
        <button class="btn primary" type="submit" disabled=${busy || !data.enabled || !preview || !activeMethods(preview).length}>
          ${data.demo ? t("保存演示监测") : t("保存并启用")}</button></div>
    </form>
  <//>`;
}

export function EventsPage({ params = {} }) {
  const state = useAsync(() => api.get(PATH), []);
  const [editing, edit] = useState(null), [filter, setFilter] = useState("all");
  const [text, setText] = useState(params.symbol || "");
  const [problem, setProblem] = useState("");
  const data = state.data;
  useLive(["event_monitor", "plan", "settings", "reconnected"], state.reload, 650);
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) state.reload(); }, 30000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    setText(params.symbol || "");
    setProblem("");
    if (!params.advisory || !params.event || !params.symbol) return;
    let alive = true;
    api.post(PATH + "/preview", { advisory_id: Number(params.advisory), event_id: params.event, symbol: params.symbol })
      .then((p) => { if (alive) edit(p); }, (error) => { if (alive) setProblem(error.message); });
    return () => { alive = false; };
  }, [params.symbol, params.advisory, params.event]);
  const close = () => {
    edit(null);
    if (params.event) history.replaceState(null, "", "#/events");
  };
  if (!data) return state.error ? html`<${Empty} title=${state.error.message}><button class="btn" onClick=${state.reload}>重试</button><//>`
    : html`<div class="empty"><span class="spinner"></span></div>`;
  const matched = data.items.filter((i) => (i.spec.symbol + " " + i.spec.what + " " + i.spec.recipe.query).toLowerCase().includes(text.trim().toLowerCase()));
  const groups = { all: matched, live: matched.filter((i) => data.active && !paused(i, data) && activeMethods(i).length),
    paused: matched.filter((i) => paused(i, data)), issues: matched.filter((i) => issues(i)) };
  const labels = { all: t("全部"), live: t("监测中"), paused: t("已暂停"), issues: t("部分受限") };
  const rows = [...groups[filter]].sort((a, b) => Number(paused(a, data)) - Number(paused(b, data)) ||
    Number(b.estimate.hot) - Number(a.estimate.hot) || (b.observations[0]?.at || "").localeCompare(a.observations[0]?.at || "") ||
    a.spec.symbol.localeCompare(b.spec.symbol));
  return html`<div class="events-page">
    <div class="page-head"><h1 class="page-title">事件狙击</h1>
      <button class="btn primary" onClick=${() => edit({})}><${Icon} name="plus" size=${15} />临时关注</button></div>
    <div class="stack loose">
      ${(problem || state.error) && html`<div class="note" role="alert">${problem || state.error.message}</div>`}
      ${(!data.enabled || data.demo) && html`<div class="note"><${Icon} name="info" /><div>
        ${data.demo ? t("演示数据仅用于预览，不会联网或产生费用。") : t("事件监测已关闭。可以先预览方式和预计费用。")}
        <a href=${SETTINGS}>监测设置</a></div></div>`}
      <${Budget} data=${data} />
      <${Card} title="跟踪的事件" icon="eye" sub="线索留在本页。公司或官方有新原文、你添加的关注有新消息时才提醒。授权、订单和回执在各股票的计划中管理。"
        actions=${html`<button class="btn small" onClick=${state.reload} disabled=${state.loading}><${Icon} name="refresh" size=${14} />刷新</button>`}>
        <div class="event-controls">
          <div class="row wrap">${Object.entries(labels).map(([k, name]) => html`<button key=${k} aria-pressed=${filter === k}
            class="btn small" onClick=${() => setFilter(k)}>${name} ${groups[k].length}</button>`)}</div>
          ${data.filtered > 0 && html`<span class="small muted">${t`今天滤掉 ${integer(data.filtered)} 条无关标题`}</span>`}
          <input class="input" type="search" placeholder="股票或事件" aria-label="搜索监测" value=${text} onInput=${(e) => setText(e.target.value)} />
        </div>
        ${rows.length ? rows.map((item) => html`<${MonitorRow} key=${item.id} item=${item} data=${data} onEdit=${edit} reload=${state.reload} />`)
          : html`<${Empty} icon="eye" title=${t("没有符合条件的监测")}>
            <div>可以新增临时关注，或从个股计划选择待定事件。</div><//>`}
      <//>
    </div>
    ${editing && html`<${EditRecipe} initial=${editing} data=${data} close=${close} saved=${() => { close(); state.reload(); }} />`}
  </div>`;
}
