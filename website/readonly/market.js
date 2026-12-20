// Only signed summaries reach this adapter. Expand their enums here, so the
// dashboard can show its regular components without exposing any source prose.
import { language } from "./i18n.js";

export const tr = (en, zh) => language === "zh" ? zh : en;
export const home = tr("/", "/zh/");
export const names = { NVDA: tr("NVIDIA", "英伟达"), AAPL: tr("Apple", "苹果"), TSLA: tr("Tesla", "特斯拉") };
export const iso = time => new Date(time * 1000).toISOString();
export const date = time => iso(time).slice(0, 10);
export const share = bps => (bps / 100).toFixed(2) + "%";
export const status = {
  closed: tr("Market closed", "美股休市"), open: tr("Market open", "美股交易中"),
  pending: tr("Awaiting receipt", "等待订单回报"), paused: tr("Orders paused", "已暂停下单"),
  late: tr("Delayed paper update", "模拟盘更新延迟"), offline: tr("Paper feed offline", "模拟盘暂未连接"),
};
export const actions = { buy: tr("Buy", "买入"), sell: tr("Sell", "卖出"), hold: tr("Wait", "观望") };
export const reasons = {
  trend: tr("Relative strength", "相对强势"), balance: tr("Rebalance", "调整仓位"),
  risk: tr("Reduce risk", "降低风险"), wait: tr("Wait for a signal", "等待信号"), rotate: tr("New shortlist", "选股变化"),
};
const events = {
  earnings: tr("Earnings", "财报"), guidance: tr("Guidance", "业绩指引"), mna: tr("M&A", "并购"),
  product: tr("Product", "产品"), contract: tr("Contract", "合同"), regulatory: tr("Regulation", "监管"),
  legal: tr("Legal", "诉讼"), management: tr("Management", "管理层"), financing: tr("Financing", "融资"),
  analyst: tr("Analyst", "分析师"), macro: tr("Macro", "宏观"), market_move: tr("Market moves", "股价异动"),
  opinion: tr("Opinion", "市场观点"), other: tr("Other", "其他"),
};
const bias = {
  up: tr("Upward", "偏上行"), down: tr("Downward", "偏下行"),
  sideways: tr("Sideways", "震荡"), volatile: tr("Volatile", "大幅波动"),
};
const reaction = {
  not_yet: tr("not yet priced in", "股价尚未反映这条消息"), partly: tr("partly priced in", "股价已部分反映这条消息"),
  mostly: tr("largely priced in", "股价已基本反映这条消息"), unclear: tr("unclear", "还不能确定股价在多大程度上反映了这条消息"),
};
export const meta = {
  broker: "Alpaca Paper", languages: { zh: "中文", en: "English" }, data_mode: "public", channels: [],
  levels: { urgent: tr("Urgent", "紧急"), notice: tr("Notice", "通知") },
  event_types: events, tiers: {}, stances: bias,
};

function report(symbol, [time, trend, conviction, risk, grade, score, move, window, potential, priced, bull, base, bear]) {
  const range = move / 10;
  const stamp = date(time);
  const headline = tr(
    `${bias[trend]} · ±${range}% over ${window} trading days`,
    `短期${bias[trend]}，预计 ${window} 个交易日内波动 ±${range}%`,
  );
  const summary = tr(
    `Price response at the time of analysis · ${reaction[priced]}. The one-to-three-month outlook assigned ${bull}% to the bull case, ${base}% to the base case and ${bear}% to the bear case.`,
    `研判时，${reaction[priced]}。未来一到三个月，乐观、基准和悲观三种情景的概率分别为 ${bull}%、${base}% 和 ${bear}%。`,
  );
  const holdability = { grade, score, label: score + " / 100" };
  const manipulation = { risk, level: risk < 30 ? tr("Low", "低") : risk < 55 ? tr("Moderate", "中")
    : risk < 75 ? tr("Elevated", "较高") : tr("High", "高") };
  const trigger = tr("Saved analysis", "存档研判");
  const scenarios = ["乐观", "基准", "悲观"].map((name, i) => ({ name, probability: [bull, base, bear][i] }));
  return {
    symbol, id: symbol + stamp, created_at: stamp, stance: trend, conviction, headline, trigger,
    range_pct: range, manipulation, holdability,
    context: { holdability, trigger_label: trigger },
    analysis: { headline, summary, manipulation, scenarios, guardrails: [], action: {},
      short_term: { bias: trend, range_pct: range, window_days: window, reasoning: tr("As of ", "研判日期 ") + stamp },
      long_term: { potential }, event: { priced_in: priced } },
  };
}

function watch([symbol, reports, counts], firstDay, paper) {
  const history = reports.map(row => report(symbol, row));
  const totals = new Map(counts.map(([at,n]) => [at,n]));
  const sparkline = Array.from({ length: 30 }, (_, i) => totals.get(firstDay + i * 86400) || 0);
  const news = counts.map(([at, total, tagged, topic]) => ({
    id: symbol + at, published_at: date(at), symbols: [symbol], tier: 4, event_type: topic,
    publisher: tr("Daily totals · UTC", "按日汇总 · UTC"),
    title: tr(`${total} articles collected · ${tagged} classified`, `收录 ${total} 条新闻 · 已分类 ${tagged} 条`),
    total, tagged, topic: events[topic],
  }));
  const holding = paper?.holdings.find(([name]) => name === symbol);
  return { symbol, name: names[symbol], advisory: history[0], history, news, sparkline,
    total: sparkline.reduce((sum,n) => sum+n,0), paperHolding: holding, firstDay };
}

export function overview(paper, research, state) {
  const first = research && research.asof - research.asof % 86400 - 29 * 86400;
  const watchlist = (research?.stocks || []).map(stock => watch(stock, first, paper));
  const advisories = watchlist.map(row => row.advisory).sort((a,b) => b.created_at.localeCompare(a.created_at));
  return { watchlist, advisories, paper, state, synced: research?.asof, market_open: state === "open",
    data_mode: "public", llm_ready: true };
}

export function newsPage({watchlist, synced}, params) {
  const q = (params.get("q") || "").trim().toLowerCase();
  const offset = Number(params.get("offset")), limit = Number(params.get("limit")) || 50;
  const start = synced ? date(synced - ((Number(params.get("days")) || 30) - 1) * 86400) : "";
  const items = watchlist.flatMap(row => row.news)
    .filter(row => (!params.get("symbol") || params.get("symbol") === row.symbols[0]) && row.published_at >= start &&
      [row.symbols[0], row.published_at, row.topic || "", row.title].join(" ").toLowerCase().includes(q))
    .sort((a,b) => b.published_at.localeCompare(a.published_at));
  return { items: items.slice(offset, offset + limit), has_more: items.length > offset + limit };
}

export function activity({paper, state}) {
  const items = [];
  const add = (at, kind, message, level = "info") => items.push({
    id: items.length + 1, at: iso(at), kind, level, message: "Alpaca Paper · " + message,
  });
  for (const [at, action, symbol, target, why] of paper?.decisions || []) {
    add(at, "plan", [actions[action], symbol, symbol && share(target), reasons[why]].filter(Boolean).join(" · "));
  }
  for (const [at, symbol, side, qty] of paper?.fills || []) {
    add(at, "fills", actions[side] + " " + symbol + " × " + qty);
  }
  if (paper && ["paused","late","pending"].includes(state)) add(paper.asof, "system", status[state], "warning");
  return { items: items.sort((a,b) => b.at.localeCompare(a.at)), latest_error_id: 0 };
}
