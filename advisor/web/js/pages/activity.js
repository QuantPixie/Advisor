// The dashboard's persisted activity, with a filter for failures.

import { api } from "../api.js";
import { dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useState } from "../lib.js";
import { Card, Empty, Icon, Segmented, useAsync, useLive, useMeta } from "../ui.js";

const LEVELS = {
  error: { label: t("错误"), tone: "critical", icon: "alert" },
  warning: { label: t("警告"), tone: "warning", icon: "alert" },
  info: { label: t("信息"), tone: "accent", icon: "check" },
};
const AREAS = new Map([
  ["system", t("系统")], ["analysis", t("研判")], ["triage", t("新闻初筛")],
  ["background", t("背景档案")], ["assistant", t("助理")], ["discussion", t("个股讨论")],
  ["market", t("行情")], ["quotes", t("报价")], ["bars", t("历史行情")], ["chart", t("图表")],
  ["source", t("数据源")], ["history", t("历史行情")], ["intraday", t("日内交易台")], ["chart_stream", t("图表推送")],
  ["earnings_calendar", t("财报日历")], ["movers", t("美股异动榜")], ["price", t("实时行情推送")],
  ["options", t("期权")], ["fundamentals", t("基本面")], ["account", t("账户")], ["fills", t("成交记录")],
  ["broker", t("券商")], ["trade", t("交易")], ["plan", t("计划")], ["watchlist", t("自选")],
  ["news", t("新闻")], ["google_news", t("Google 新闻")], ["sec", t("SEC 公告")],
  ["sec_filings", t("SEC 公告")], ["moomoo_news", t("moomoo 个股新闻")], ["alpaca_news", t("Alpaca 新闻")],
  ["alpaca_news_stream", t("Alpaca 新闻推送")], ["alpaca_quotes_stream", t("Alpaca 行情推送")],
  ["alpaca_orders_stream", t("Alpaca 订单推送")], ["ticks", t("实时行情推送")], ["order_events", t("订单推送")],
  ["notifications", t("提醒发送")], ["digest", t("摘要")], ["early", t("盘前盘后")], ["api", "API"],
]);
const FILTERS = [["all", t("全部")], ["error", t("仅错误")]];

function activityArea(kind, providers = {}) {
  const [area, symbol] = kind.split(":");
  // A market source is named by its label, and so is its polled news ("<provider>_news").
  const feed = area.endsWith("_news") && providers[area.slice(0, -5)];
  const stream = area.endsWith("_news_stream") && providers[area.slice(0, -12)];
  if (stream) return t`${stream.label} 新闻推送`;
  if (["source", "earnings_calendar"].includes(area) && providers[symbol]) return `${AREAS.get(area)} · ${providers[symbol].label}`;
  const label = AREAS.get(area) || (feed ? t`${feed.label} 个股新闻` : providers[area]?.label);
  return label ? (symbol ? `${label} · ${symbol}` : label) : kind;
}

export function ActivityTable({ items, compact = false }) {
  const meta = useMeta();
  return html`<div class=${`table-wrap ${compact ? "activity-compact" : ""}`}>
    <table class="data activity-table">
      <thead><tr><th scope="col">时间</th><th scope="col">环节</th><th scope="col">内容</th></tr></thead>
      <tbody>${items.map((row) => {
        const level = LEVELS[row.level] || LEVELS.info;
        const at = new Date(row.at);
        return html`<tr key=${row.id}>
          <td class="num nowrap muted"><time datetime=${row.at} title=${at.toLocaleString()}>
            ${dateTime(at)}:${String(at.getSeconds()).padStart(2, "0")}
          </time></td>
          <td class="activity-area" title=${row.kind}>
            <span class="activity-level"><span class=${`sev-icon sev-${level.tone}`}><${Icon} name=${level.icon} size=${14} /></span>${level.label}</span>
            <div class="small muted">${activityArea(row.kind, meta?.providers)}</div>
          </td>
          <td class="activity-message">${row.message}</td>
        </tr>`;
      })}</tbody>
    </table>
  </div>`;
}

function AuditDownload({ locked }) {
  const today = new Date().toISOString().slice(0, 10);
  const [symbol, setSymbol] = useState("");
  const [start, setStart] = useState(today);
  const [end, setEnd] = useState(today);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const download = async (event) => {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    try {
      const params = new URLSearchParams({ symbol, start, end });
      const response = await fetch(`/api/audit.zip?${params}`, { cache: "no-store" });
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        setProblem(typeof error?.detail === "string" ? error.detail : t("导出失败，请检查股票代码和日期。"));
        return;
      }
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await response.blob());
      link.download = `${symbol}-${start}-${end}.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch {
      setProblem(t("导出失败，请检查网络连接。"));
    } finally {
      setBusy(false);
    }
  };
  return html`<${Card} title="导出审计包" icon="doc">
    ${locked ? html`<form class="stack" onSubmit=${download}>
      <div class="small muted">按 UTC 日期打包研判、证据、授权、订单和提醒。压缩包含私人交易资料，请妥善保管。</div>
      <div class="row wrap" style="align-items:end">
        <label class="field" style="flex:1 1 8rem;min-width:0"><span class="label">股票代码</span>
          <input class="input" required maxlength="15" value=${symbol} onInput=${(e) => setSymbol(e.target.value.trim().toUpperCase())} /></label>
        <label class="field" style="flex:1 1 10rem;min-width:0"><span class="label">开始日期</span>
          <input class="input" type="date" required value=${start} onInput=${(e) => setStart(e.target.value)} /></label>
        <label class="field" style="flex:1 1 10rem;min-width:0"><span class="label">结束日期</span>
          <input class="input" type="date" required min=${start} value=${end} onInput=${(e) => setEnd(e.target.value)} /></label>
        <button class="btn primary" disabled=${busy || !symbol}>${busy ? t("正在打包…") : t("下载审计包")}</button>
      </div>
      ${problem && html`<div role="alert">${problem}</div>`}
    </form>` : html`<a href="#/settings?group=trading">请先设置访问密码，再导出审计包。</a>`}
  <//>`;
}

export function ActivityPage({ onRead, locked }) {
  const [filter, setFilter] = useState("all");
  const { data, error, reload } = useAsync(() => api.get("/activity"), []);
  useLive(["activity", "connected"], reload, 300);
  useEffect(() => {
    if (!data?.latest_error_id) return;
    const read = () => { if (!document.hidden) onRead(data.latest_error_id); };
    read();
    document.addEventListener("visibilitychange", read);
    return () => document.removeEventListener("visibilitychange", read);
  }, [data, onRead]);
  const items = (data?.items || []).filter((item) => filter === "all" || item.level === filter);
  return html`<div>
    <div class="page-head">
      <h1 class="page-title">运行日志</h1>
      <${Segmented} options=${FILTERS} value=${filter} onChange=${setFilter} name=${t("日志级别")} />
    </div>
    <div style="margin-bottom:16px"><${AuditDownload} locked=${locked} /></div>
    <${Card} flush>
      ${error && html`<div class="banner info" role="alert"><${Icon} name="alert" />
        <div class="grow">${error.message}</div><button type="button" class="btn small" onClick=${reload}>重试</button>
      </div>`}
      ${items.length > 0 ? html`<${ActivityTable} items=${items} />`
        : data ? html`<${Empty} icon="doc" title=${filter === "error" ? t("暂无错误记录") : t("暂无运行记录")} />`
        : !error && html`<div class="empty"><span class="spinner"></span></div>`}
    <//>
  </div>`;
}
