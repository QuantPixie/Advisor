// Read presentation documents only. Neither a dashboard URL nor an input from a
// form or a search box is ever a network destination.
import { language } from "./i18n.js";
import { names, tr } from "./market.js";

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
const notFound = () => new ApiError(404, tr("No public record", "暂无公开记录"));
const unavailable = () => new ApiError(503, tr("Waiting for a verified update.", "正在等待核验后的更新。"));
const file = /^(?:index|pulse|results-[1-9]\d?|(?:zh|en)-(?:home|defaults|scorecard|stock-(?:NVDA|AAPL|TSLA)|report-[1-9]\d{0,8})|chart-(?:NVDA|AAPL|TSLA)-(?:(?:1m|5m|15m|30m|1h|4h)(?:-ext)?|1d|1w|1mo)|(?:(?:en|zh)-)?(?:news|stories)-\d{1,5})$/;
const memory = new Map();
const readJSON = async path => {
  const reply = await fetch(path, { credentials: "omit", cache: "no-store", redirect: "error",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(15000) });
  if (!reply.ok) throw new ApiError(reply.status,unavailable().message);
  const json = await reply.json();
  if (!json) throw unavailable();
  return json;
};
export const paperFeed = () => readJSON("/api/demo");
export function documentFor(name, age = Infinity) {
  if (!file.test(name)) throw notFound();
  const saved = memory.get(name);
  if (saved && Date.now() - saved.at < age) return saved.pending;
  const pending = readJSON("/api/view/" + name).catch(e => {
    if (memory.get(name)?.pending === pending) memory.delete(name);
    throw e;
  });
  memory.set(name, { at: Date.now(), pending });
  return pending;
}
export const localized = name => documentFor(language + "-" + name);

export async function scorecard() {
  const [index, card] = await Promise.all([documentFor("index"), localized("scorecard")]);
  if (!card.record) return card;
  const rows = [...card.record.rows];
  const stale = () => { revision(); throw unavailable(); };
  if (index.asof !== card.record.asof) stale();
  for (let i=1; i<=index.result_parts; i+=4) {
    const names = Array.from({length:Math.min(4,index.result_parts-i+1)}, (_,n)=>"results-"+(i+n));
    for (const part of await Promise.all(names.map(name=>documentFor(name)))) {
      if (part.asof!==index.asof) stale();
      rows.push(...part.rows);
    }
  }
  if (rows.length !== Object.values(index.reports).reduce((a,b)=>a+b,0)) stale();
  return {...card, record:{...card.record, rows}};
}
export function revision() {
  for (const key of memory.keys()) if (key !== "pulse" && key !== "index")
    memory.delete(key);
  library = null;
}

export function known(symbol) {
  if (!Object.hasOwn(names, symbol)) throw notFound();
  return symbol;
}
const stock = symbol => localized("stock-" + known(symbol));

export async function series(symbol, args, tail = false) {
  const interval = args.get("interval") || "1d";
  const ext = args.get("extended") === "true" && !["1d", "1w", "1mo"].includes(interval);
  const name = "chart-" + known(symbol) + "-" + interval + (ext ? "-ext" : "");
  const [data, view] = await Promise.all([documentFor(name, tail ? 0 : 20000), stock(symbol)]);
  if (data.interval !== interval) throw notFound();
  const { bars, live, prev_close } = data;
  if (tail) return { interval, live, bars: bars.slice(-20).filter(b => b[0] >= Number(args.get("since"))) };
  const range = args.get("range") || "ALL";
  if (!Object.hasOwn(data.ranges,range)) throw notFound();
  const [first, visible_from] = data.ranges[range];
  return { interval, range, bars, live, prev_close, visible_from, error: null,
    news: view.marks.news.filter(n => n.at >= first),
    advisories: view.marks.advisories.filter(n => n.at >= first) };
}

// A language change reloads the dashboard on the same route. Never mix in
// source-language rows while paginating or opening related coverage.
function newsFile(index, key) {
  return index.languages?.includes(language) ? localized(key) : documentFor(key);
}
let library = null;
async function articles() {
  if (!library) library = (async () => {
    const index = await documentFor("index"), pages = [];
    for (let i=0; i<index.batches.length; i+=6) {
      pages.push(...await Promise.all(index.batches.slice(i,i+6).map(key => newsFile(index,key))));
    }
    const rows = pages.flat().sort((a,b)=>b.published_at.localeCompare(a.published_at) || b.id-a.id);
    return { index, rows };
  })().catch(err => { library = null; throw err; });
  return library;
}
export async function newsPage(params) {
  const sym = params.get("symbol"), source = params.get("source"), side = params.get("sentiment");
  const offset = Number(params.get("offset")) || 0, take = Number(params.get("limit")) || 50;
  const days = Number(params.get("days")), min = Number(params.get("min_importance"));
  const noise = params.get("include_noise") === "true", q = params.get("q")?.trim().toLowerCase();
  if (!days && take === 50 && !offset && !source && !side && !min && !noise && !q) {
    const document = sym ? await stock(sym) : await localized("home");
    if (document.news_page) return document.news_page;
  }
  if (sym && days === 30 && take === 40 && !offset && !source && !side && !min && !noise && !q)
    return (await stock(sym)).recent;
  const { rows, index } = await articles();
  const since = days ? new Date(Date.now() - days * 86400000).toISOString() : "";
  const groups = new Map();
  for (const item of rows) {
    if (since && item.published_at < since) break;
    if (sym && !item.symbols.includes(sym) || source && item.source !== source ||
      !noise && item.status === "noise" || min && !(item.importance >= min) ||
      side === "positive" && !(item.sentiment >= 20) || side === "negative" && !(item.sentiment <= -20) ||
      q && ![item.title,item.publisher,item.summary,item.summary_zh].some(s => s?.toLowerCase().includes(q))) continue;
    const key = item.cluster_id || item.id;
    const lead = groups.get(key);
    const best = !lead || item.tier < lead.tier || (item.tier === lead.tier && (item.published_at < lead.published_at ||
      item.published_at === lead.published_at && (days && !sym ? item.id > lead.id : item.id < lead.id)));
    groups.set(key, { ...(best ? item : lead), coverage: (lead?.coverage ?? -1)+1, story_rank: 1 });
  }
  const items = Array.from(groups.values()).sort((a,b) => b.published_at.localeCompare(a.published_at) || b.id-a.id)
    .slice(offset,offset+take);
  return { items, has_more: items.length === take, sources: offset ? null : index.sources };
}
export async function article(id) {
  const index = await documentFor("index");
  const key = "stories-" + (id % 128);
  const detail = (await newsFile(index,key)).find(d => d.id === id);
  if (!detail) throw notFound();
  const rows = Number.isInteger(detail.bucket)
    ? await newsFile(index,"news-"+detail.bucket) : (await articles()).rows;
  const row=rows.find(r=>r.id===id);
  if (!row) throw notFound();
  // Store.cluster lists corroborating coverage in publication order.
  const coverage=rows.filter(r=>r.cluster_id===row.cluster_id && r.id!==id)
    .sort((a,b)=>a.published_at.localeCompare(b.published_at) || a.id-b.id);
  const result = { ...row, ...detail, coverage };
  if (index.languages?.includes(language)) {
    const [sourceRows, sourceStories] = await Promise.all([
      documentFor("news-"+detail.bucket), documentFor(key),
    ]);
    const original = sourceRows.find(r=>r.id===id);
    const story = sourceStories.find(r=>r.id===id);
    if (!original || !story) throw unavailable();
    const excerpt = story.content || original.summary;
    if (original.title !== row.title || excerpt !== (result.content || result.summary))
      result.original = { title:original.title, excerpt };
  }
  return result;
}
