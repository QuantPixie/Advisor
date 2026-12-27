// News archive: every article ever collected, filterable, with the model's reading of each.

import { api, query } from "../api.js";
import { Sources } from "../cite.js";
import { ago, dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Findings, Trust } from "../trust.js";
import { Card, Chip, Drawer, Empty, Icon, Meter, ReadError, Segmented, StanceBadge, Switch, useAsync, useLive, useMeta } from "../ui.js";

const PAGE = 50;
const STATUS_NOTE = { new: t("等待初筛"), archived: t("历史存档，未评级"), noise: t("已过滤"), weighed: t("对照过计划：不影响"), analyzed: t("已研判") };
const TIER_ICON = { 1: "shield", 2: "check", 3: "doc", 4: "info" };
const SOURCE_LABEL = { alpaca: "Alpaca / Benzinga", moomoo: t("moomoo 个股新闻"), google_news: t("Google 新闻"), sec: t("SEC 公告"), rtpr: t("RTPR 新闻稿"), ir: t("公司官网"), agency: t("官方公报"), web: t("公开网页") };
const headline = (item) => item.title || (item.source === "rtpr" ? t("RTPR 新闻稿 · 暂无标题") : "");
/** What a source of stored news is called: one of those above, or a market source by its name. */
const sourceLabel = (source, meta) => SOURCE_LABEL[source] || (meta.providers?.[source] ? t`${meta.providers[source].label} 个股新闻` : source);

function byline({ publisher, source }) {
  if (source !== "moomoo") return publisher;
  return publisher && publisher.toLowerCase() !== "moomoo" ? t`${publisher}（moomoo 收录）` : "moomoo";
}

export function SentimentMark({ value }) {
  if (value == null) return null;
  if (value >= 20) return html`<span class="delta up" title=${t`利好 ${value}`}><svg width="9" height="9" viewBox="0 0 10 10"><path d="M5 1 9.5 9h-9z" fill="currentColor" /></svg>利好</span>`;
  if (value <= -20) return html`<span class="delta down" title=${t`利空 ${value}`}><svg width="9" height="9" viewBox="0 0 10 10"><path d="M5 9 .5 1h9z" fill="currentColor" /></svg>利空</span>`;
  return html`<span class="flat">${t("中性", "direction")}</span>`;
}

/** What a story came to for each of its stocks, in words, one line to a reason. */
function outcomes(item) {
  const alone = new Map(), read = [];
  for (const { symbol, state, note } of item.answers || []) {
    if (state === "read") read.push(symbol);
    else if (state === "left" && note) alone.set(note, [...(alone.get(note) || []), symbol]);
  }
  return [
    ...(read.length ? [t`已为 ${read.join(t("、"))} 研判`] : []),
    ...[...alone].map(([note, symbols]) => t`没有为 ${symbols.join(t("、"))} 重新研判：${note}`),
  ];
}

/** One article in a list. Importance reads as a meter; sentiment as an arrow plus a word. */
export function NewsRow({ item, onOpen, showSymbols = true }) {
  const meta = useMeta();
  const unrated = item.importance == null;
  const said = outcomes(item);
  return html`<button type="button" class=${`feed-item ${item.status === "noise" || item.status === "archived" ? "dim" : ""}`}
    onClick=${() => onOpen(item)}>
    <div class="row top">
      <div class="grow stack tight">
        <div class="headline clamp-2">${item.summary_zh || headline(item)}</div>
        ${item.summary_zh && html`<div class="muted small clip">${item.title}</div>`}
        ${said.map((line) => html`<div class="muted small">${line}</div>`)}
        ${!said.length && item.plan_note && html`<div class="muted small">没有为它重新研判：${item.plan_note}</div>`}
        <div class="meta">
          ${showSymbols && item.symbols.map((symbol) => html`<span class="symbol" style="color: var(--ink-2)">${symbol}</span>`)}
          ${item.source === "rtpr" && html`<${Chip} outline>RTPR<//>`}
          <span title=${meta.tiers[item.tier]} class="row" style="gap:4px"><${Icon} name=${TIER_ICON[item.tier]} size=${12} />${byline(item) || meta.tiers[item.tier]}</span>
          <span class="sep"></span><span title=${dateTime(item.published_at)}>${api.history ? api.history.published : ago(item.published_at)}</span>
          ${item.event_type && html`<span class="sep"></span><span>${meta.event_types[item.event_type] || item.event_type}</span>`}
          ${item.coverage > 0 && html`<span class="sep"></span><span>另有 ${item.coverage} 篇同题报道</span>`}
          ${(item.flags || []).map((flag) => html`<${Chip} icon="alert">${flag}<//>`)}
          ${!said.length && STATUS_NOTE[item.status] && html`<${Chip} outline>${STATUS_NOTE[item.status]}<//>`}
        </div>
      </div>
      ${!unrated && html`<div class="stack tight" style="align-items:flex-end; flex:none">
        <${Meter} inline value=${item.importance} label="重要度" />
        <span class="small"><${SentimentMark} value=${item.sentiment} /></span>
      </div>`}
    </div>
  </button>`;
}

const RELATIONS = {
  first_seen: t("库内首次记录"), restatement: t("重提前情"), development: t("后续进展"),
  corrected: t("原文更正"), withdrawn: t("原文撤回"), contradiction: t("说法矛盾"),
  uncertain: t("尚待核实"), updated: t("原文更新"),
};
const ITEMS = {
  compensation: t("5.02 薪酬安排"), personnel: t("5.02 人事变动"),
  mixed: t("5.02 人事及薪酬"), unknown: t("5.02 事项待核实"),
};

export function CompanyFacts({ symbol, onOpen }) {
  const { data, loading, error } = useAsync(() => api.get(`/stocks/${symbol}/facts`), [symbol]);
  return html`<${Card} title="公司事实时间线" icon="clock" sub="最近 50 条，按收到的时间倒序排列">
    ${data?.items.length ? html`<div style="max-height: 520px; overflow:auto">
      <${FactHistory} facts=${data.items} onOpen=${onOpen} /></div>` :
      html`<div class="small muted">${error ? t("暂时无法读取事实记录") : loading ? t("正在读取") : t("暂无事实记录")}</div>`}
  <//>`;
}

function FactHistory({ facts, onOpen }) {
  if (!facts?.length) return null;
  return html`<div class="stack tight">
    ${!onOpen && html`<div class="label">${t("事实与修订记录")}</div>`}
    ${facts.map((fact) => html`<div class="advice stack tight">
      <div class="meta">
        <b>${fact.symbol} · ${RELATIONS[fact.relation]}</b>
        ${onOpen && html`<button class="ticket-link" onClick=${() => onOpen(fact.news_id)}>${t("查看报道")} #${fact.news_id}</button>`}
        ${fact.sec_item && html`<span>${ITEMS[fact.sec_item]}</span>`}
        ${fact.origin && html`<span>${fact.origin}</span>`}
        ${fact.superseded && html`<${Chip} outline>${t("已被新版替代")}<//>`}
        ${fact.identity_uncertain && html`<${Chip} outline>${t("人员身份待核实")}<//>`}
        ${fact.needs_review && html`<${Chip} icon="alert">${t("需要复核")}<//>`}
      </div>
      <div>${fact.claim}</div>
      ${fact.prior_claim && html`<div class="muted small">${t("此前报道")} #${fact.prior_news_id} · ${fact.prior_claim}</div>`}
      ${fact.later_claim && html`<div class="small">${t("后续报道")} #${fact.latest_news_id} · ${fact.later_claim}</div>`}
      <div class="meta">
        <span>${t("事件发生日")} ${fact.occurred_on || "—"}</span>
        <span>${t("库内最早披露")} ${fact.first_disclosed_at ? dateTime(fact.first_disclosed_at) : "—"}</span>
        <span>${t("报道发布")} ${dateTime(fact.published_at)}</span>
        <span>${t("收到版本")} ${dateTime(fact.received_at)}</span>
        ${!!fact.legacy && html`<span>${t("旧库回填，沿用原收录时间")}</span>`}
        ${fact.advisory_ids.length > 0 && html`<span>${t("涉及研判")} #${fact.advisory_ids.join(", #")}</span>`}
      </div>
    </div>`)}
  </div>`;
}

/**
 * One story, with what belongs to it: who else told it, how far it can be trusted, and - where it set
 * off an analysis - the analyst's reading of it and what was looked up on the web for it.
 */
export function NewsDrawer({ id, onClose }) {
  const meta = useMeta();
  const [sourceId, showSource] = useState(null);
  const { data: item, reload, error } = useAsync(() => api.get(`/news/${id}`), [id]);
  useLive(["news"], detail => {
    if (api.readOnly && detail?.edition) reload();
  }, 0);
  useEffect(() => {
    if (api.readOnly && error?.status === 404) onClose();
  }, [error]);
  // The analysis the story set off, in full: its reading of the story and its findings are shown here.
  const judged = item?.advisories[0]?.id;
  const { data: advisory } = useAsync(() => (judged ? api.get(`/advisories/${judged}`) : Promise.resolve(null)), [judged, api.readOnly && item]);
  const follow = (_, source) => source.url && window.open(source.url, "_blank", "noopener");
  const cited = { sources: advisory?.context.sources || {}, open: follow };
  const said = item ? outcomes(item) : [];
  return html`<${Drawer} title="新闻详情" onClose=${onClose}>
    ${!item ? html`<div class="row muted"><span class="spinner"></span>加载中</div>` : html`
      <div class="stack tight">
        <div class="meta">
          ${item.symbols.map((symbol) => html`<a class="symbol" href=${`#/stock/${symbol}`}>${symbol}</a>`)}
          <${Chip} icon=${TIER_ICON[item.tier]}>${meta.tiers[item.tier]}<//>
          <span>${byline(item)}</span><span class="sep"></span><span>${api.history ? api.history.published : dateTime(item.published_at)}</span>
        </div>
        <h2 style="font-size:18px; line-height:1.45">${headline(item)}</h2>
        ${item.source === "rtpr" && meta.rtpr && html`<${WireLink} key=${item.id} item=${item} />`}
      </div>
      ${item.importance != null && html`<div class="grid pairs">
        <${Meter} label="重要度" value=${item.importance} />
        <div class="meter"><div class="meter-head"><span>方向</span><b><${SentimentMark} value=${item.sentiment} /></b></div>
          <div class="small muted">${meta.event_types[item.event_type] || t("未分类")}${!said.length && STATUS_NOTE[item.status] ? ` · ${STATUS_NOTE[item.status]}` : ""}</div></div>
      </div>`}
      ${said.length > 0 && html`<div class="muted small">${said.map((line) => html`<div>${line}</div>`)}</div>`}
      ${item.summary_zh && html`<div class="advice"><div class="label small"><${Icon} name="spark" size=${13} />一句话解读</div>${item.summary_zh}</div>`}
      ${(item.flags || []).length > 0 && html`<div class="note"><${Icon} name="alert" />
        <div>${item.flags.join(t("、"))}：这类内容的结论请打折看待。</div></div>`}
      ${item.importance != null && html`<div class="stack tight">
        <div class="label">这条消息可信吗</div>
        <${Sources.Provider} value=${cited}>
          <${Trust} signals=${item.signals} measured=${item.signals_at}
            manipulation=${advisory?.analysis.manipulation} event=${advisory?.analysis.event} /><//>
      </div>`}
      <${FactHistory} facts=${item.facts} />
      ${(item.content || item.summary) && html`<div class="stack tight">
        <div class="label">${item.original ? t("新闻摘录（译文）") : t("原文摘录")}</div>
        <div class="muted" style="line-height:1.7">${(item.content || item.summary).slice(0, 1800)}${(item.content || "").length > 1800 ? "…" : ""}</div>
      </div>`}
      ${item.original && html`<div class="stack tight">
        <button type="button" class="btn small source-toggle" aria-expanded=${sourceId === id}
          onClick=${() => showSource(sourceId === id ? null : id)}>
          ${sourceId === id ? t("收起原文") : t("对照原文")}
          <${Icon} name="chevron" size=${14} rotate=${sourceId === id ? -90 : 90} /></button>
        ${sourceId === id && html`<div class="advice source-excerpt" dir="auto">
          <b>${item.original.title}</b>
          ${item.original.excerpt && html`<p>${item.original.excerpt.slice(0, 1800)}${item.original.excerpt.length > 1800 ? "…" : ""}</p>`}
        </div>`}
      </div>`}
      ${item.url && html`<a class="btn" href=${item.url} target="_blank" rel="noopener noreferrer"><${Icon} name="external" />阅读原文</a>`}
      ${item.coverage.length > 0 && html`<div class="stack tight">
        <div class="label">同一事件的其他报道（${item.coverage.length}）</div>
        <ul class="bullets">${item.coverage.slice(0, 8).map((other) => html`<li>
          <${Icon} name=${TIER_ICON[other.tier]} size=${13} />
          <span>${other.url ? html`<a href=${other.url} target="_blank" rel="noopener noreferrer">${other.title}</a>` : other.title}
            <span class="muted small"> · ${byline(other)} · ${ago(other.published_at)}</span></span></li>`)}</ul>
      </div>`}
      ${item.advisories.length > 0 && html`<div class="stack tight">
        <div class="label">由这条新闻触发的研判</div>
        ${item.advisories.map((card) => html`<a class="advice row" key=${card.id} href=${`#/stock/${card.symbol}`} onClick=${onClose}>
          <${StanceBadge} stance=${card.stance} /><span class="grow">${card.headline}</span>
          <span class="small muted nowrap">${ago(card.created_at)}</span></a>`)}
      </div>`}
      ${advisory && html`<div class="stack tight">
        <div class="label">${advisory.context.research?.reused_from
          ? t("这条消息沿用的联网查证") : t("为这条消息做的联网查证")}</div>
        <${Findings} findings=${advisory.analysis.research || []} log=${advisory.context.research} />
      </div>`}`}
  <//>`;
}

// The archive has no signed links. Only this private, short-lived view asks for a fresh one.
function WireLink({ item }) {
  const [reset, clear] = useState(false);
  useLive(["rtpr"], (detail) => { if (detail.reset) clear(true); }, 0);
  const { data, loading, error } = useAsync(() => api.get(`/wire/rtpr${query({ symbol: item.symbols[0], news_id: item.id })}`), [item.id]);
  const link = !reset && !error && data?.items?.[0];
  return html`<div class="row wrap">
    ${link ? html`<a class="btn small" href=${link.url} target="_blank" rel="noopener noreferrer">在 RTPR 阅读原文</a>`
      : html`<span class="small muted">${loading ? t("正在读取") : t("暂时无法取得这篇稿件的原文链接。")}</span>`}
    <span class="small muted">新闻接口不含正文。没有标题时只记录股票和时间，不作研判。</span>
  </div>`;
}

function PersonalWire() {
  const [symbol, setSymbol] = useState("");
  const { data, loading, error, reload } = useAsync(
    () => api.get(`/wire/rtpr${query({ symbol })}`).then((batch) => ({ ...batch, symbol })), [symbol]);
  useLive(["rtpr"], (detail) => { if (!detail.reset && !symbol) reload(); });
  const rows = !error && data?.symbol === symbol ? data.items : [];
  return html`<div class="personal-wire">
    <${Card} title="RTPR 新闻稿" icon="doc" sub="仅供个人查看。新闻稿不进入新闻库、模型研判或交易流程。">
      <div class="stack tight">
        <div class="row wrap">
          <select class="select" aria-label="选择 RTPR 股票" value=${symbol} onChange=${(e) => setSymbol(e.target.value)}>
            <option value="">自选股提醒</option>
            ${data?.symbols.map((name) => html`<option value=${name} key=${name}>${name}</option>`)}
          </select>
          <button class="btn small" onClick=${reload} disabled=${loading}>刷新</button>
          ${!!data?.symbols.length && !symbol && html`<span class="small muted">选择股票查看最近的新闻稿。</span>`}
          ${loading && html`<span class="spinner"></span>`}
        </div>
        ${error && html`<div class="small down" role="alert">${error.message}</div>`}
        ${!error && !loading && !rows.length && html`<div class="small muted">${
          symbol ? t("没有查到这只股票的新闻稿。") : !data?.symbols.length ? t("先添加自选股，再查看新闻稿。")
          : data.state === "off" ? t("提醒推送已关闭，仍可按股票查询。")
          : data.state === "refused" || data.state === "busy" ? t("推送连接被拒绝，请在设置中检查权限或连接数。")
          : t("本次连接尚未收到自选股提醒。")}</div>`}
        ${rows.length > 0 && html`<div class="wire-items">${rows.map((item) => html`
          <a key=${item.url} href=${item.url} target="_blank" rel="noopener noreferrer">
            <span class="row wrap small"><b>${item.symbol}</b><span class="muted">${dateTime(item.published_at)}</span></span>
            <span>${item.title || t("查看新闻稿")} <${Icon} name="external" size=${13} /></span>
          </a>`)}</div>`}
      </div>
    <//>
  </div>`;
}

export function NewsPage({ params }) {
  const meta = useMeta();
  const defaults = { symbol: "", q: "", source: "", min_importance: "", sentiment: "", days: "", include_noise: false };
  const [filters, setFilters] = useState({ ...defaults, symbol: params.symbol || "" });
  const [expanded, setExpanded] = useState(false);
  const [error, setError] = useState("");
  const ticket = useRef(0);
  const count = [filters.source, filters.min_importance, filters.days, filters.sentiment, filters.include_noise].filter(Boolean).length;
  const [items, setItems] = useState([]);
  const [more, setMore] = useState(false);
  const [sources, setSources] = useState([]);
  const [gaps, setGaps] = useState([]);
  const [retrying, setRetrying] = useState(false);
  const [busy, setBusy] = useState(true);
  const [fresh, setFresh] = useState(0);
  const [published, setPublished] = useState(false);
  const [wire, resetWire] = useState(0);
  // Forget signed links immediately on a key or watchlist change, including a change in another tab.
  useLive(["rtpr"], (detail) => { if (detail.reset) resetWire((n) => n + 1); }, 0);
  const [open, setOpen] = useState(params.id ? Number(params.id) : null);
  const { data: overview } = useAsync(() => api.get("/overview"), []);
  const set = (key) => (value) => setFilters((current) => ({ ...current, [key]: value?.target ? value.target.value : value }));

  const load = async (offset, background = false) => {
    const request = ++ticket.current;
    setError("");
    if (!background) setBusy(true);
    try {
      const page = await api.get(`/news${query({ ...filters, limit: PAGE, offset })}`);
      if (request !== ticket.current) return;
      if (page.sources) setSources(page.sources);
      if (!offset) setGaps(page.triage_gaps || []);
      // A public edition can include many new or revised stories, or just
      // a report. Keep a reader's place in an expanded or scrolled list.
      if (background && items.length && (window.scrollY > 0 || items.length > PAGE || document.querySelector(".drawer"))) {
        const old = new Map(items.map(row => [row.id, row]));
        const changes = page.items.filter(row => JSON.stringify(old.get(row.id)) !== JSON.stringify(row));
        // A shorter final page can also mean that a story was withdrawn.
        if (page.has_more || page.items.length >= items.length) {
          setFresh(changes.length);
          return;
        }
      }
      if (api.readOnly && offset) {
        // Additions to the head may have pushed a row across a page boundary.
        const seen = new Set(items.map(row => row.id));
        setItems([...items, ...page.items.filter(row => !seen.has(row.id))]);
      } else {
        setItems((current) => (offset ? [...current, ...page.items] : page.items));
        setFresh(0);
      }
      setMore(page.has_more);
    } catch (failure) {
      if (request === ticket.current) setError(failure.message);
    } finally {
      if (request === ticket.current) setBusy(false);
    }
  };
  useEffect(() => {
    setBusy(true);
    const timer = setTimeout(() => load(0), filters.q ? 250 : 0);
    return () => { clearTimeout(timer); ticket.current += 1; };
  }, [JSON.stringify(filters)]);
  useLive(["news"], (detail) => {
    if ((api.readOnly && detail?.edition) || detail?.triage_gaps || gaps.length) setPublished(true);
    else setFresh(count => count + (detail.count || 1));
  }, 0);
  useEffect(() => {
    if (!published || busy) return;
    setPublished(false);
    load(0, true);
  }, [published, busy]);

  const retry = async (item) => {
    setRetrying(true);
    try {
      await api.post(`/news/${item.id}/retry-triage?version=${item.version_id}`);
      await load(0);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setRetrying(false);
    }
  };
  return html`<div class="news-page">
    <div class="page-head">
      <h1 class="page-title">新闻库</h1>
    </div>
    ${meta.rtpr && !meta.rtpr_pipeline && html`<${PersonalWire} key=${wire} />`}
    ${!api.readOnly && gaps.length > 0 && html`<${Card} title="初筛结果不完整" icon="alert" sub="全库最多显示 10 篇。重试仍无有效结果时，系统会暂停该版本的初筛。">
      <div class="stack tight">
        ${gaps.map(item => html`<div class="row wrap" key=${item.version_id}>
          <div class="grow stack tight">
            <button class="ticket-link clamp-2" style="display:-webkit-box; text-align:left; overflow-wrap:anywhere; font-size:13px" onClick=${() => setOpen(item.id)}>${item.symbols.join(", ")} · ${headline(item)}</button>
            <div class="small muted">
              ${item.reason === "missing" ? t("模型漏答了这篇报道") : t("模型重复使用了这篇报道的编号")}
              · ${item.retry_at ? t("等待单独重试") : t("已暂停，待复核")}
            </div>
          </div>
          ${!item.retry_at && html`<button type="button" class="btn small" disabled=${retrying} onClick=${() => retry(item)}>重新初筛</button>`}
        </div>`)}
      </div>
    <//>`}
    <${Card} flush>
      <div class="row wrap news-tools">
        <div class="search" style="flex: 1 1 220px"><${Icon} name="search" />
          <input class="input" type="search" aria-label="搜索标题或解读" placeholder="搜索标题或解读" value=${filters.q} onInput=${set("q")} /></div>
        <select class="select" style="width:auto" value=${filters.symbol} onChange=${set("symbol")} aria-label="股票">
          <option value="">全部股票</option>
          ${(overview?.watchlist || []).map((row) => html`<option value=${row.symbol}>${row.symbol}</option>`)}
        </select>
        <button class="btn" aria-expanded=${expanded} aria-controls="news-filters" onClick=${() => setExpanded(!expanded)}>
          <${Icon} name="settings" size=${15} />${count ? t`筛选 · ${count}` : t("筛选")}</button>
        ${Object.values(filters).some(Boolean) && html`<button class="btn ghost" onClick=${() => setFilters(defaults)}>重置</button>`}
      </div>
      <div class="row wrap news-tools" id="news-filters" hidden=${!expanded}>
        <select class="select" style="width:auto" value=${filters.source} onChange=${set("source")} aria-label="来源">
          <option value="">全部来源</option>
          ${sources.map((row) => html`<option value=${row.source}>${sourceLabel(row.source, meta)}${t`（${row.count}）`}</option>`)}
        </select>
        <select class="select" style="width:auto" value=${filters.min_importance} onChange=${set("min_importance")} aria-label="重要度">
          <option value="">全部重要度</option><option value="40">重要度 ≥ 40</option>
          <option value="60">重要度 ≥ 60</option><option value="80">重要度 ≥ 80</option>
        </select>
        <select class="select" style="width:auto" value=${filters.days} onChange=${set("days")} aria-label="时间范围">
          <option value="">全部时间</option><option value="1">近 24 小时</option><option value="7">近 7 天</option>
          <option value="30">近 30 天</option><option value="90">近 90 天</option>
        </select>
        <${Segmented} options=${[["", t("全部")], ["positive", t("利好")], ["negative", t("利空")]]} value=${filters.sentiment} onChange=${set("sentiment")} />
        <label class="row small muted" style="gap:8px"><${Switch} checked=${filters.include_noise} onChange=${set("include_noise")} label="显示已过滤的噪音" />含噪音</label>
      </div>
      <${ReadError} error=${error} retry=${() => load(0)} />
      ${fresh > 0 && html`<button class="btn ghost" style="width:100%; border-radius:0; border-bottom:1px solid var(--line)" onClick=${() => load(0)}>
        <${Icon} name="refresh" />有 ${fresh} 条新内容，点击刷新</button>`}
      <div class=${`feed ${busy && items.length ? "stale" : ""}`}>
        ${items.map((item) => html`<${NewsRow} key=${item.id} item=${item} onOpen=${(row) => setOpen(row.id)} />`)}
      </div>
      ${!error && !busy && !items.length && html`<${Empty} icon="news" title="没有符合条件的新闻">可调整筛选条件，或到概览添加要跟踪的股票。<//>`}
      ${busy && !items.length && html`<div class="empty"><span class="spinner"></span></div>`}
      ${!error && more && html`<div style="padding: 14px 20px; border-top: 1px solid var(--line); text-align:center">
        <button class="btn" disabled=${busy} onClick=${() => load(items.length)}>加载更多</button></div>`}
    <//>
    ${open && html`<${NewsDrawer} id=${open} onClose=${() => setOpen(null)} />`}
  </div>`;
}
