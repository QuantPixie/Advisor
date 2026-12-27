// Only guide.html maps the dashboard's API imports here. No fetch, event stream, broker, model,
// shared storage or server. The exercise state belongs to one page load.
import { language, t } from "./i18n.js";
export { readSession as getSession } from "./guide-session.js";

import { ApiError, practiceOrders } from "./guide-orders.js";
export { ApiError };

export const connectLive = () => {};
export const watchBuild = () => {};
export const confirmAnalysis = async () => {
  window.dispatchEvent(new Event("qp:guide-analysis"));
  return false; // the lesson stops before the model or an analysis job
};
export const query = (params) => {
  const rows = Object.entries(params).filter(([, value]) => value !== "" && value != null && value !== false);
  return rows.length ? "?" + new URLSearchParams(rows) : "";
};

// NVDA regular sessions, ET. Yahoo Finance History: Open, High, Low, Close (not Adj Close), Volume.
// https://finance.yahoo.com/quote/NVDA/history/?period1=1748390400&period2=1749081600
const historyBars = [
  ["2025-05-28", 136.03, 137.25, 134.79, 134.81, 304021100],
  ["2025-05-29", 142.25, 143.49, 137.91, 139.19, 369241900],
  ["2025-05-30", 138.72, 139.62, 132.92, 135.13, 333170900],
  ["2025-06-02", 135.49, 138.12, 135.40, 137.38, 197663100],
  ["2025-06-03", 138.78, 142.00, 137.95, 141.22, 225578800],
  ["2025-06-04", 142.19, 142.39, 139.54, 141.92, 167120800],
];
const lessons = ["approve", "edit", "batch", "size", "decide", "alerts", "direct", "assistant", "research", "event"];
const requested = new URLSearchParams(location.search).get("lesson");
const lesson = lessons.includes(requested) ? requested : lessons[0];
const beforeRelease = lesson === "event";
// When setting up a watch the announcement and later sessions are still in the future.
const bars = beforeRelease ? historyBars.slice(0, 1) : historyBars;
const closes = bars.map((row) => row[4]);
const quote = { price: closes.at(-1), change_pct: beforeRelease ? null : (closes.at(-1) / closes.at(-2) - 1) * 100,
  as_of: bars.at(-1)[0] + "T20:00:00Z" };
const stock = { symbol: "NVDA", name: "NVIDIA Corporation" };
// Release time: https://www.globenewswire.com/news-release/2025/05/28/3089944/0/en/NVIDIA-Announces-Financial-Results-for-First-Quarter-Fiscal-2026.html
const release = {
  id: "nvda-fy26-q1", source: "ir", publisher: "NVIDIA", symbols: [stock.symbol], tier: 1,
  title: "NVIDIA Announces Financial Results for First Quarter Fiscal 2026",
  published_at: "2025-05-28T20:20:00Z", status: "archived", importance: null,
  url: "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2026",
  coverage: [], advisories: [],
};
// This is a lesson the reader approves now, never a past advisory, holding, model or broker
// response. One whole share is the exercise size. Use the published range and the earnings-day
// close, not a price target, invented forecast probability, bid or ask.
const guidance = {
  url: "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2025",
  millions: 43000, percent: 2, day: "2025-02-26",
};
const revenue = 44062;
// https://www.sec.gov/Archives/edgar/data/1045810/000104581025000116/0001045810-25-000116-index.htm
// The filing was accepted at 16:32:57 ET, after this lesson's 16:00 snapshot.
const filing = { kind: "sec_filing", form: "10-Q", period: "2025-04-27", due: "2025-05-28" };
const ceiling = guidance.millions * (100 + guidance.percent) / 100;
const amount = (millions) => language === "en" ? (millions / 1000).toFixed(3) : (millions / 100).toFixed(2);
const limit = bars[0][4];
const price = limit.toFixed(2);
const planId = "guide-nvda-fy26-q1";
const evidence = [planId, guidance.day, ceiling, release.published_at, revenue, price].join("/");
const checkpoint = "c1";
const finding = revenue > ceiling ? "above" : null;
const what = t("练习计划 · 英伟达 2026 财年第一季度营收");
const conclusion = t("营收高于指引上限");
const instruction = t`以财报日收盘价 ${price} 美元拟一张 1 股的限价买单。`;
const review = ["approve", "alerts"].includes(lesson);
const direct = lesson === "direct";
const hasPlan = !["assistant", "research"].includes(lesson);
const stockRow = () => ({ ...stock, ...quote, sparkline: closes });
const watchlist = lesson === "approve" ? [] : [stockRow()];
const unsupported = async () => { throw new ApiError(404, t("本页只开放练习所需的操作，没有连接账户、模型或券商。")); };
let decision = null;
// Display the same controls as an already configured dashboard. No settings are read or
// saved, no broker or account exists in this document, and no API can submit an order.
const trading = { enabled: hasPlan, standing: hasPlan && !direct, reason: t("本页练习，未连接券商。") };
const orders = practiceOrders({
  planId, asOf: quote.as_of, direct, sizing: lesson === "size",
  prices: lesson === "batch" ? [limit, Math.min(...bars.map(day => day[3]))] : [limit],
  active: () => hasPlan && !beforeRelease && (!review || decision === "adopt"),
});
const alert = {
  id: 1, level: "plan", symbol: stock.symbol, plan_step: checkpoint, advisory_id: planId,
  title: what, body: instruction, deliveries: {}, created_at: new Date().toISOString(), read_at: null,
};
let question = null;

function practicePlan() {
  if (!hasPlan) return null;
  const base = { ...orders.planFields(), advisory_id: planId, price: quote.price, notes: [], versions: [] };
  const question = t("英伟达这季营收是否超过此前公布的指引上限？");
  if (beforeRelease) {
    const buy = { id: "b1", kind: "buy", n: 1, price: null, weight_pct: 100, shares: 1,
      advance: { type: "market", side: "buy", shares: 1, time_in_force: "gtc" } };
    const outcomes = [
      { key: "a", label: t("营收未超过指引上限"), then: t("不下单"), acts: [] },
      { key: "b", label: conclusion, then: t("练习买入 1 股。按公告触发时需另定最高买价。"), acts: [buy] },
    ].map(o => ({ ...o, ref: checkpoint + "." + o.key, open: true, drops: [], lines: [] }));
    const pending = { id: checkpoint, what, question, status: "waiting", source: filing, evidence_review: true,
      awaited: true, after: [], outcomes };
    return { ...base, summary: what, graph: { events: [pending] },
      checkpoints: [{ id: checkpoint, kind: "checkpoint", status: pending.status, standing: [], label: what }] };
  }
  if (!review) return { ...base, summary: t("英伟达 · 历史价位练习"), checkpoints: [], graph: { events: [] } };
  const accepted = decision === "adopt";
  const pending = !decision && finding;
  const proposed = {
    key: finding, ref: checkpoint + "." + finding, label: conclusion, review_response: instruction,
    happened: accepted, open: !decision, acts: [], lines: [{ id: "b1", kind: "buy", n: 1, price: limit, weight_pct: 100, shares: 1 }], drops: [],
  };
  const event = {
    id: checkpoint, what, after: [], question, due: release.published_at,
    evidence_review: true, awaited: !decision, status: decision ? "done" : "due", proposed_outcome: pending || null,
    outcomes: [proposed],
    review: {
      status: "complete", issuer: "NVIDIA", fiscal_period: "Q1 FY26", fingerprint: evidence,
      review: {
        verdict: { answer: finding, reasoning: t`英伟达公布的营收为 ${amount(revenue)} 亿美元，高于公司指引上限 ${amount(ceiling)} 亿美元。` },
        readings: { market_check: [{ date: bars[0][0], price: limit, source: "Yahoo Finance" }] },
        documents: [
          { ref: "1", source: "NVIDIA", kind: "release", day: guidance.day, url: guidance.url },
          { ref: "2", source: "NVIDIA", kind: "release", day: release.published_at.slice(0, 10), url: release.url },
        ],
      },
    },
  };
  return {
    ...base, summary: what,
    checkpoints: [{ id: checkpoint, kind: "checkpoint", status: event.status, standing: [], label: what }],
    graph: { events: [event] },
  };
}

function overview() {
  const waiting = orders.entries().filter(orders.available);
  return {
    data_mode: "none", watchlist: watchlist.slice(), trading, advisories: [],
    plan: watchlist.length && review && !decision && finding ? [{
      symbol: stock.symbol, kind: "checkpoint", status: "due", step: checkpoint, label: what, advice: instruction,
    }] : [],
    unattended: waiting.length ? [{ symbol: stock.symbol, rest: waiting.map(line => line.why), protect: [] }] : [],
    unattended_steps: waiting.length ? { NVDA: { rest: waiting.map(line => line.id) } } : {},
    stats: { watching: watchlist.length, unread_alerts: lesson === "alerts" && !alert.read_at ? 1 : 0, news_24h: 0, material_24h: 0, advisories_24h: 0 },
  };
}

async function get(path) {
  const [key, search] = path.split("?");
  const params = new URLSearchParams(search);
  switch (key) {
    case "/meta": return { languages: { zh: "中文", en: "English" }, tiers: { 1: t("公司官网") }, data_mode: "none",
      channels: [], levels: { plan: t("计划") } };
    case "/activity": return {};
    case "/alerts": return { unread: lesson === "alerts" && !alert.read_at ? 1 : 0, items: lesson === "alerts" ? [{ ...alert }] : [] };
    case "/assistant": return { messages: question ? [question] : [], threads: [], pins: [],
      unready: t("练习问题仅在本页显示，不发送给模型，不读取持仓。") };
    case "/portfolio/stress": return { stress: null };
    case "/read-accounts": return { accounts: [] };
    case "/scorecard": return { groups: [], benchmark: "SPY" };
    case "/overview": return overview();
  }
  if (!watchlist.length) return unsupported();
  switch (key) {
    case "/stocks/NVDA": return { ...stock, watch: stock, quote, trading, history: [], errors: {},
      plan: practicePlan() };
    case "/stocks/NVDA/chart":
      if (params.get("interval") !== "1d") return unsupported();
      return { interval: "1d", bars, news: beforeRelease ? [] : [{ at: release.published_at, importance: null }], advisories: [],
        live: { source: beforeRelease ? t("Yahoo Finance · 2025 年 5 月 28 日 · 美东收盘")
          : t("Yahoo Finance · 2025 年 5 月 28 日至 6 月 4 日 · 美东收盘") } };
    case "/stocks/NVDA/orders": return { working: [], fills: [], history: [], unsettled: [] };
    case "/stocks/NVDA/event-watch": return { watches: [], blocked_reason: beforeRelease
      ? t("仅供核对历史条件，不启动监测、演练或签署。") : "" };
    case "/stocks/NVDA/event-watch/draft":
      if (!beforeRelease || params.get("advisory_id") !== planId || params.get("event_id") !== checkpoint) return unsupported();
      // As in watch_draft.draft, an immediate buy with no projected range has no default limit.
      return { spec: filing, days: 1, wait_seconds: 90, fresh_seconds: 180, extended: false,
        orders: { a: null, b: { type: "limit", side: "buy", limit_price: null, shares: 1 } },
        notes: [t`“${conclusion}”缺少预计价格区间，无法确定最高买价。`] };
    case "/stocks/NVDA/facts": return { items: [] };
    case "/news": return { items: beforeRelease ? [] : [release] };
    case "/news/" + release.id: return beforeRelease ? unsupported() : release;
    default: return unsupported();
  }
}

async function post(path, body) {
  if (path === "/watchlist" && body?.symbol === stock.symbol && !watchlist.length) {
    watchlist.push(stockRow());
    return;
  }
  if (lesson === "alerts" && path === "/alerts/read" && (!body?.ids || body.ids.includes(alert.id))) {
    alert.read_at = new Date().toISOString();
    return;
  }
  if (lesson === "assistant" && path === "/assistant" && body.text?.trim()) {
    question = { id: 1, text: body.text.trim(), role: "reader", created_at: new Date().toISOString(), pins: [] };
    return get("/assistant");
  }
  if (!watchlist.length || !path.startsWith("/stocks/NVDA/")) return unsupported();
  if (path === "/stocks/NVDA/plan/events/" + checkpoint) {
    if (!review || decision || !finding || body?.advisory_id !== planId || body.review_fingerprint !== evidence
        || body.outcome !== finding || typeof body.keep_plan !== "boolean") return unsupported();
    decision = body.keep_plan ? "keep" : "adopt";
    return { changes: body.keep_plan ? [] : [t`已加入计划：限价 ${price} 美元买入 1 股 NVDA，尚未提交订单。`] };
  }
  return orders.post(path.slice("/stocks/NVDA".length), body);
}

export const api = {
  history: {
    label: beforeRelease ? t("NVDA · 2025 年 5 月 28 日收盘 · 公告发布前") : t("NVDA · 2025 年 6 月 4 日收盘"),
    published: t("2025 年 5 月 28 日 16:20（美东）"),
    get decision() { return decision; },
    lesson, orders, plannedPrice: price, sessionLow: bars[0][3].toFixed(2),
  },
  connection: { offline: false, epoch: 0 }, get, post,
  file: unsupported, put: unsupported, patch: unsupported, del: orders.revoke,
};
