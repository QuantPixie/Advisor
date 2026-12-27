// Discovery is advisory. Only the stock's separate order dialog accepts a signature.
import { api } from "../api.js";
import { EventEstimate, METHODS, publicLink, usd } from "../event-estimate.js";
import { ago, dateTime, integer, plain } from "../format.js";
import { html, t } from "../i18n.js";
import { cardLink, itemKey } from "../long-actions.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Card, Chip, Empty, Icon, Meter, Modal, NumberInput, ReadError, toast, useAsync, useLive } from "../ui.js";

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
    ${item.symbols && html`<div class="small"><b>${item.symbols.join(", ") || t("跨市场")}</b> · ${item.events.join(" / ")}</div>`}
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
    <span class="label">${label}</span><${NumberInput} class="input" required min=${min} max=${max} step=${step}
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
      <div class="row between wrap"><span class="muted small">${plan ? t("有结果且需要你处理时才提醒。") : t("确认事件发生时提醒一次。")}</span>
        <button class="btn primary" type="submit" disabled=${busy || !data.enabled || !preview || !activeMethods(preview).length}>
          ${data.demo ? t("保存演示监测") : t("保存并启用")}</button></div>
    </form>
  <//>`;
}

// Older dashboards still have the monitor rows, but no daily readings.
function dashboard(data) {
  if (data.overview) return data;
  const rows = data.items.filter((item) => data.enabled && !paused(item, data));
  return { ...data, decisions: [], findings: [], overview: {
    events: rows.length, stocks: new Set(rows.map((row) => row.spec.symbol).filter(Boolean)).size,
    signed: rows.filter((row) => row.watch_id).length, found: null, checked: null, faults: [], lookups: null,
  } };
}

function affected(faults, symbol) {
  return faults.some((fault) => symbol ? fault.symbols.includes(symbol) : fault.market);
}

function Fault({ fault }) {
  const names = fault.market ? [...fault.symbols, t("跨市场")] : fault.symbols;
  const name = METHODS[fault.source], source = /^[A-Za-z]/.test(name) ? " " + name : name;
  const others = fault.others.map((key) => METHODS[key]).join(" / ");
  const problem = fault.source === "halt" && !fault.symbols.length ? t("交易所停牌名单读不到")
    : names.length ? t`${names.join(", ")} 的${source}读不到` : t`暂时读不到${source}`;
  return html`<div class=${`event-fault row wrap${fault.signed ? " event-signed-fault" : ""}`}>
    ${fault.signed && html`<b>涉及已签授权</b>`}
    <span>${others ? t`${problem}，改用${others}` : t`${problem}，暂无其他来源`}</span>
    ${fault.since && html`<time dateTime=${fault.since}>${t`自 ${dateTime(fault.since)} 起`}</time>`}
    ${fault.next && html`<time dateTime=${fault.next}>${t`${dateTime(fault.next)} 再试`}</time>`}
  </div>`;
}

function Overview({ data }) {
  const [open, setOpen] = useState(false);
  const { events, stocks, signed, found, checked, lookups, faults } = data.overview;
  const watching = data.enabled && data.active && events > 0, used = data.spent + data.held;
  const status = !data.items.length ? "—" : !watching ? t("未开启") : found == null ? "—" :
    faults.length ? t`${integer(faults.length)} 个异常` : t("正常");
  return html`<div class="card flush event-overview">
    <div><span>正在盯</span><strong>${t`${integer(events)} 件事`}</strong>
      <span>${t`${integer(stocks)} 只股票，${integer(signed)} 件已签授权`}</span></div>
    <div><span>今日发现</span><strong>${found == null ? "—" : t`${integer(found)} 条`}</strong>
      ${checked != null && html`<span>${t`${integer(checked)} 条已对照计划`}</span>`}</div>
    <button type="button" class="event-spend" aria-expanded=${open} onClick=${() => setOpen(!open)}>
      <span>今日花费 <${Icon} name="chevron" rotate=${open ? 90 : 0} size=${12} /></span>
      <strong>${used > 0 && used < 0.01 ? "< $0.01" : usd(used)} <small>/ ${usd(data.limit)}</small></strong>
      ${lookups && html`<span>${lookups.reserved
        ? t`联网查证 ${integer(lookups.used)}/${integer(lookups.limit)}，为已排期事件留 ${integer(lookups.reserved)} 次`
        : t`联网查证 ${integer(lookups.used)}/${integer(lookups.limit)}`}</span>`}
    </button>
    <div class="event-sources"><span>来源状态</span>
      <strong>${status}</strong>
    </div>
    ${watching && faults.length > 0 && html`<div class="event-faults">
      ${faults.map((fault) => html`<${Fault} key=${fault.source} fault=${fault} />`)}
    </div>`}
  </div>
  ${open && html`<${Budget} data=${data} />`}`;
}

function Decisions({ items }) {
  if (!items.length) return null;
  return html`<${Card} flush class="event-decisions" title=${t`等你决定 ${integer(items.length)} 件`}>
    ${items.map((item) => html`<div key=${`${item.symbol}-${item.step}`} class="event-line row between wrap">
      <div class="stack tight">
        <b>${item.symbol} · ${item.label}</b>
        ${item.advice && html`<span>${item.advice}</span>`}
        ${item.due && html`<time class="small muted" dateTime=${item.due}>${t`到期时间 ${dateTime(item.due)}`}</time>`}
      </div>
      <a class="btn primary" href=${`#/stock/${item.symbol}?act=1`}
        onClick=${cardLink({ symbol: item.symbol, focus: itemKey(item.kind, item.step) })}>核对操作</a>
    </div>`)}
  <//>`;
}

const STATES = {
  checking: t("正在核对计划"), outcome: t("计划已进入下一步"), rethink: t("重新研判计划"),
  none: t("不改变计划"), looking: t("联网查证中"), sent: t("已送交原文核对"),
};

function checkedAfter(seconds) {
  if (seconds <= 90) return t`${integer(seconds)} 秒后完成核对`;
  const amount = plain(seconds / (seconds < 3600 ? 60 : 3600), 1).replace(/\.0$/, "");
  return seconds < 3600 ? t`${amount} 分钟后完成核对` : t`${amount} 小时后完成核对`;
}

function Finding({ item }) {
  const link = publicLink(item.url);
  return html`<article class="event-line event-finding stack tight">
    <div class="row wrap"><b>${item.symbol || t("跨市场")}</b><span>${item.what}</span>
      ${STATES[item.state] && html`<${Chip} outline>${STATES[item.state]}<//>`}
    </div>
    <div class="small muted">
      <time dateTime=${item.at}>${t`发现于 ${dateTime(item.at)}`}</time>
      ${item.published_at && html`<time dateTime=${item.published_at}>${" · "}${t`来源发布时间 ${dateTime(item.published_at)}`}</time>`}
      ${" · "}${METHODS[item.source] || item.source}${item.title && " · "}
      ${link && item.title ? html`<a href=${link} target="_blank" rel="noopener noreferrer">${item.title} <${Icon} name="external" size=${12} /></a>` : item.title}
    </div>
    ${(item.note || item.events > 1 || item.seconds != null) && html`<div class="row wrap small muted">
      ${item.events > 1 && html`<span>${t`合并 ${integer(item.events)} 件相关事件`}</span>`}
      ${item.seconds != null && html`<span>${checkedAfter(item.seconds)}</span>`}
      ${item.note}
    </div>`}
  </article>`;
}

function Filtered({ close, total }) {
  const { data, error, reload } = useAsync(() => api.get(PATH + "/filtered"), []);
  return html`<${Modal} title="今天筛掉的标题" onClose=${close}>
    <${ReadError} error=${error} retry=${reload} />
    ${!error && !data && html`<span class="spinner"></span>`}
    ${data && data.items.length > 0 && data.items.length < total &&
      html`<span class="small muted">${t`只列最近 ${integer(data.items.length)} 条`}</span>`}
    ${data && (!data.items.length ? t("今天没有筛掉的标题。") : html`<ol class="event-signals">
      ${data.items.map((item) => html`<${Signal} key=${item.id} item=${item} />`)}
    </ol>`)}
  <//>`;
}

function Findings({ data: { findings, filtered } }) {
  const [more, setMore] = useState(false), [show, setShow] = useState(false);
  return html`<${Card} flush title="最近发现" class="event-findings"
    actions=${filtered > 0 && html`<button class="btn small" onClick=${() => setShow(true)}>${t`已筛掉 ${integer(filtered)} 条`}</button>`}>
    ${findings.length ? findings.slice(0, more ? findings.length : 6).map((item) => html`<${Finding} key=${item.id} item=${item} />`)
      : html`<div class="event-line muted">暂无新发现。</div>`}
    ${findings.length > 6 && html`<button class="event-more event-line" aria-expanded=${more} onClick=${() => setMore(!more)}>
      ${more ? t("收起") : t`其余 ${integer(findings.length - 6)} 条`}</button>`}
  <//>
  ${show && html`<${Filtered} total=${filtered} close=${() => setShow(false)} />`}`;
}

function byStock(rows, data) {
  const now = Date.now(), groups = new Map();
  for (const row of rows) {
    const { symbol, target } = row.spec;
    if (!groups.has(symbol)) groups.set(symbol, { symbol, rows: [], signed: 0, fault: false, next: Infinity, last: "" });
    const group = groups.get(symbol);
    group.rows.push(row);
    if (row.watch_id) group.signed++;
    if (affected(data.overview.faults, symbol)) group.fault = true;
    if (!paused(row, data)) {
      const time = Date.parse(target);
      if (time >= now && time - now <= 36 * 3600000) group.next = Math.min(group.next, time);
    }
    for (const reading of Object.values(row.health || {})) {
      if (reading.at > group.last) group.last = reading.at;
    }
  }
  return [...groups.values()].sort((a, b) => a.next - b.next || b.signed - a.signed || b.fault - a.fault ||
    Number(!a.symbol) - Number(!b.symbol) || a.symbol.localeCompare(b.symbol));
}

function StockGroup({ group, data, edit, reload, focus, open, toggle }) {
  const { symbol, rows, signed, next, fault, last } = group;
  const box = useRef(null);
  useEffect(() => {
    if (focus) {
      box.current.scrollIntoView({ block: "start" });
    }
  }, [focus]);
  return html`<details class="event-group" ref=${box} open=${open} onToggle=${(e) => toggle(symbol, e.currentTarget.open)}>
    <summary class="event-line"><span class="row wrap">
      <b>${symbol || t("跨市场")}</b> <span>${t`${integer(rows.length)} 件`}</span>
      ${Number.isFinite(next) && html`<${Chip} outline>${t`预计公布 ${dateTime(next)}`}<//>`}
      ${signed > 0 && html`<${Chip} outline>${t`${integer(signed)} 件已签授权`}<//>`}
      ${fault && html`<${Chip} outline>来源异常<//>`}
      ${rows.every((row) => paused(row, data)) ? html`<span class="small muted">已暂停</span>`
        : last && !fault && !signed && !Number.isFinite(next) && html`<span class="small muted">${t`最近检查 ${ago(last)}`}</span>`}
    </span><${Icon} name="chevron" size=${14} /></summary>
    ${rows.map((item) => html`<${MonitorRow} key=${item.id} item=${item} data=${data} onEdit=${edit} reload=${reload} />`)}
  </details>`;
}

function Watching({ data, edit, reload, loading, symbol }) {
  const [filter, setFilter] = useState("all"), [text, setText] = useState(symbol);
  const [controls, setControls] = useState(!!symbol), [more, setMore] = useState(false);
  const [expanded, setExpanded] = useState(() => new Set(symbol ? [symbol] : []));
  const toggle = (key, open) => setExpanded((previous) => {
    if (previous.has(key) === open) return previous;
    const next = new Set(previous);
    if (open) next.add(key);
    else next.delete(key);
    return next;
  });
  const query = text.trim().toLowerCase();
  const matched = data.items.filter(({ spec }) => symbol && text === symbol ? spec.symbol === symbol :
    [spec.symbol || t("跨市场"), spec.what, spec.recipe.query].join(" ").toLowerCase().includes(query));
  const groups = { all: matched, live: matched.filter((i) => data.active && !paused(i, data) && activeMethods(i).length),
    paused: matched.filter((i) => paused(i, data)), issues: matched.filter((i) => issues(i) ||
      affected(data.overview.faults, i.spec.symbol)) };
  const labels = { all: t("全部"), live: t("监测中"), paused: t("已暂停"), issues: t("部分受限") };
  const stocks = byStock(groups[filter], data);
  const visible = (group, index) => index < 3 || expanded.has(group.symbol);
  const rest = stocks.filter((group, index) => !visible(group, index));
  const remaining = rest.reduce((total, group) => total + group.rows.length, 0);
  const active = !!query || filter !== "all";
  return html`<${Card} flush title="正在盯" class="event-watching" actions=${html`<div class="row">
    <button class="btn small" aria-expanded=${controls} onClick=${() => setControls(!controls)}>
      ${active ? t("已筛选") : t("搜索和筛选")}</button>
    <button class="btn small" onClick=${reload} disabled=${loading}><${Icon} name="refresh" size=${14} />刷新</button>
  </div>`}>
    ${controls && html`<div class="event-controls event-line">
      <input class="input" type="search" placeholder="股票或事件" aria-label="搜索监测" value=${text} onInput=${(e) => setText(e.target.value)} />
      <div class="row wrap">${Object.entries(labels).map(([k, name]) => html`<button key=${k} aria-pressed=${filter === k}
        class="btn small" onClick=${() => setFilter(k)}>${name} ${integer(groups[k].length)}</button>`)}</div>
    </div>`}
    ${!stocks.length && html`<${Empty} icon="eye" title=${t("没有符合条件的监测")}>
      <div>可以新增临时关注，或从个股计划选择待定事件。</div><//>`}
    ${(more || active ? stocks : stocks.filter(visible)).map((group) => html`<${StockGroup} key=${group.symbol}
      group=${group} open=${expanded.has(group.symbol)} toggle=${toggle} data=${data} edit=${edit} reload=${reload} focus=${!!symbol && symbol === group.symbol && text === symbol} />`)}
    ${!active && rest.length > 0 && html`<button class="event-more event-line" aria-expanded=${more} onClick=${() => setMore(!more)}>
      ${more ? t("收起") : rest.some((group) => !group.symbol) ? t`其余 ${integer(rest.length)} 组，${integer(remaining)} 件`
        : t`其余 ${integer(rest.length)} 只股票，${integer(remaining)} 件`}</button>`}
  <//>`;
}

function NoticeTiming({ report }) {
  if (!report) return null;
  const rows = report.weeks;
  const sources = { ...METHODS, sec_filing: t("已签授权的 SEC 定期报告"), sec_event: t("已签授权的 SEC 临时公告"),
    rtpr_wire: t("已签授权的 RTPR 标题"), event_bundle: t("已签授权的组合来源") };
  const periods = { pre: t("盘前公布"), regular: t("盘中公布"), post: t("盘后公布"),
    closed: t("休市时公布"), unknown: t("发布时间未知") };
  const download = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
    link.download = "notice-timing.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  const summary = rows.length ? t`截至 ${dateTime(report.as_of)}，按来源和时段查看` : t("本机还没有公告记录");
  return html`<${Card} title="本机公告延迟" fold="notice-timing" class="notice-timing" summary=${summary}>
    <div class="stack">
      <div class="small muted">按发现日期分周，美东时间。发现和读完都从发布时算起，P95 是最慢 5% 的分界。读完指首次明确判断，可能只判断了是否相关。</div>
      ${!rows.length && html`<div>本机还没有公告记录</div>`}
      ${rows.map((r) => html`<div class="stack tight small">
        <b>${r.start} – ${r.end} · ${sources[r.source]} · ${periods[r.session]} · ${t`共 ${r.count} 份公告`}</b>
        ${r.group === "backlog" && html`<span>回补公告，单独统计</span>`}
        ${r.missing_added > 0 && html`<span>${t`其中 ${r.missing_added} 份无法核实加入自选的时间。`}</span>`}
        ${r.group === "unknown" ? html`<span>缺少可靠的发布时间，不算延迟。</span>` : html`
          <div>${t`发现 ${r.discovery.n} 份 · 中位数 ${r.discovery.median} 秒 · P95 ${r.discovery.p95} 秒`}</div>
          <div>${r.reading.n ? t`读完 ${r.reading.n} 份 · 中位数 ${r.reading.median} 秒 · P95 ${r.reading.p95} 秒`
            : t("尚无读完记录")}</div>`}
      </div>`)}
      <div><button class="btn small" onClick=${download}>导出脱敏汇总 JSON</button></div>
    </div>
  <//>`;
}

export function EventsPage({ params = {} }) {
  const state = useAsync(() => api.get(PATH).then(dashboard), []);
  const [editing, edit] = useState(null);
  const [problem, setProblem] = useState("");
  const data = state.data;
  useLive(["event_monitor", "plan", "settings", "reconnected"], state.reload, 650);
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) state.reload(); }, 30000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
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
  return html`<div class="events-page">
    <div class="page-head"><h1 class="page-title">事件狙击</h1>
      <button class="btn" onClick=${() => edit({})}><${Icon} name="plus" size=${15} />临时关注</button></div>
    <div class="stack loose">
      ${(problem || state.error) && html`<div class="note" role="alert">${problem || state.error.message}</div>`}
      ${(!data.enabled || data.demo) && html`<div class="note"><${Icon} name="info" /><div>
        ${data.demo ? t("演示数据仅用于预览，不会联网或产生费用。") : t("事件监测已关闭。可以先预览方式和预计费用。")}
        <a href=${SETTINGS}>监测设置</a></div></div>`}
      <${Overview} data=${data} />
      <${Decisions} items=${data.decisions} />
      <div class="event-columns">
        <${Findings} data=${data} />
        <${Watching} key=${params.symbol} symbol=${(params.symbol || "").toUpperCase()} data=${data}
          edit=${edit} reload=${state.reload} loading=${state.loading} />
      </div>
      <${NoticeTiming} report=${data.notice_timing} />
    </div>
    ${editing && html`<${EditRecipe} initial=${editing} data=${data} close=${close} saved=${() => { close(); state.reload(); }} />`}
  </div>`;
}
