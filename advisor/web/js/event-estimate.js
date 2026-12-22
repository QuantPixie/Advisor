// One marginal-cost display for proposals, the stock and the event desk. All numbers come from the server.
import { ago, dateTime } from "./format.js";
import { html, t } from "./i18n.js";

export const METHODS = {
  news: t("已接新闻"), quick: t("快模筛选"), sec: t("SEC 文件"), exhibit: t("SEC 附件"),
  ir: t("公司官网"), agency: t("官方公报"), court: t("法院目录"), page: t("网页变化"),
  move: t("量价异动"), halt: t("交易暂停"), search: t("轮询检索"), deep: t("联网查证", "event monitoring"),
};
const HEALTH = { ok: t("正常"), limited: t("受限"), error: t("暂时失败") };
export const usd = (n) => "$" + Number(n || 0).toLocaleString("en-US", {
  minimumFractionDigits: 2, maximumFractionDigits: n > 0 && n < 0.01 ? 6 : 3,
});
export function publicLink(address) {
  if (!address) return "";
  try {
    const u = new URL(address);
    if (u.protocol !== "https:" || u.username || u.password || u.hash || u.port) return "";
    if (u.search && u.href !== "https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts" &&
      !(u.host === "ecf.rid.uscourts.gov" && /^\/cgi-bin\/show_public_doc\?20\d\dcv\d+-\d+$/.test(u.pathname + u.search))) return "";
    return u.href;
  } catch { return ""; }
}

function duration(v) {
  if (v < 60) return t`${v} 秒`;
  const minutes = t`${Math.floor(v / 60)} 分钟`;
  return v % 60 === 0 ? minutes : minutes + " " + t`${v % 60} 秒`;
}
export const delayText = (m) => m.low === m.high ? duration(m.low) : `${duration(m.low)} – ${duration(m.high)}`;
export function EventEstimate({ estimate: e, recipe, limit, health, compact = false }) {
  if (!e) return null;
  const active = e.methods.filter((m) => m.enabled);
  const quick = active.find((m) => m.key === "quick");
  const search = active.find((m) => m.key === "search");
  return html`<div class="event-estimate stack tight">
    <div class="row wrap between"><b>${t`预计每天 ${usd(e.daily_usd)}`}</b>
      <span class="small muted">${t`本项上限 ${usd(recipe.daily_cents / 100)} · 共用上限 ${usd(limit)}`}</span>
    </div>
    <div class="small muted">${t`持续 ${recipe.days} 天`} · ${e.hot ? t("公布窗口已加快") : t("常规频率")}
      ${e.unlimited_usd > e.daily_usd && html`<div>${t`按完整频率预计每天 ${usd(e.unlimited_usd)}，到限后停止付费调用。`}</div>`}</div>
    <details open=${!compact} class="plan-more"><summary>逐项时延和费用</summary>
      <div class="event-methods">
        ${e.methods.map((m) => {
          const h = health?.[m.key];
          return html`<div class="event-rate" key=${m.key}>
            <b>${METHODS[m.key]}</b>
            <span>${m.enabled ? delayText(m) : t("当前不可用")}</span>
            <span class="num">${!m.enabled ? "—" : m.key === "deep" ? t("占订阅额度") : t`${usd(m.usd)}/天`}</span>
            ${m.enabled && m.normal_seconds > 0 && m.normal_seconds !== m.window_seconds && html`<small class="muted">
              ${t`常规每 ${duration(m.normal_seconds)}，公布窗口每 ${duration(m.window_seconds)}。`}</small>`}
            ${m.enabled && h && html`<small class="muted" title=${dateTime(h.at)}>
              ${HEALTH[h.status] || h.status} · ${ago(h.at)} ${h.next ? t`下次约 ${dateTime(h.next)}` : ""}
              ${h.detail && html`<span> · ${h.detail}</span>`}</small>`}
          </div>`;
        })}
      </div>
      <div class="stack tight small muted">
        ${quick && html`<span>${t`${e.decision_model} · 预计每天 ${e.per_day} 条，每条约 1,000 输入词元。`}</span>`}
        ${search && html`<span>${e.search_route === "brave" ? "Brave Search" : t("Google 新闻")} · ${
          t`约 ${search.calls} 次/天，每轮加查另计 ${usd(e.burst_usd)}。`}</span>`}
        ${active.some((m) => m.key === "move") && e.quote_poll_seconds && html`<span>${t`量价异动使用已有行情，非推送报价约每 ${duration(e.quote_poll_seconds)} 刷新。缺少连续报价时可能漏报。`}</span>`}
        ${active.some((m) => m.key === "deep") && html`<span>报价证实异动后，每只股票每次异动只联网查证一次。每天合计最多 12 次，每只股票通常最多 2 次。</span>`}
        <span>新闻耗时从服务收到消息起算，其他来源从公开可见时估算。轮询、收录和排队可能增加等待时间，快筛耗时另加。</span>
        <span>同一材料和查询可共用，实际费用按请求计。额度不足时继续监听免费来源。</span>
      </div>
    </details>
  </div>`;
}
