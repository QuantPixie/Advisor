// Application-specific names for the separate paper portfolio.
import { language } from "./i18n.js";

export const tr = (en, zh) => language === "zh" ? zh : en;
export const home = tr("/", "/zh/");
export const tutorial = home + "demo/guide/";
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
export function activity({paper, state, reports}) {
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
  for (const row of reports) {
    items.push({id:items.length+1,at:row.created_at,kind:"analysis:"+row.symbol,level:"info",message:row.title});
  }
  return { items: items.sort((a,b) => b.at.localeCompare(a.at)).slice(0,60), latest_error_id: 0 };
}
