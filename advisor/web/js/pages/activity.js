// The dashboard's persisted activity, with a filter for failures.

import { api, ApiError, query } from "../api.js";
import { dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Card, Empty, Icon, Segmented, useAsync, useLive, useMeta } from "../ui.js";
import { visitor } from "../visitor.js";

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
      const file = await api.file(`/audit.zip${query({ symbol, start, end })}`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = `${symbol}-${start}-${end}.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (error) {
      setProblem(!(error instanceof ApiError) ? t("导出失败，请检查网络连接。")
        : error.status === 422 ? t("导出失败，请检查股票代码和日期。") : error.message);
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
    ${!visitor && html`<${ExecutionReview} />
      <div style="margin-block:16px"><${AuditDownload} locked=${locked} /></div>`}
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

const executionLabels = {
  all: t("触发"), followed: t("照计划做"), changed: t("临时改动"), idle: t("未见下单"),
  partial: t("部分成交"), unfilled: t("未成交"), rejected: t("被拒或未发出"),
  unknown: t("无法判断"), waiting: t("仍在观察"), outside: t("计划外"),
};
const direction = { buy: t("买入"), sell: t("卖出"), stop: t("止损"), target: t("止盈") };
const receiptStatus = {
  submitted: t("已提交到券商"), rejected: t("已拒绝"), awaiting_approval: t("等待券商 App 审批"),
  filled: t("已成交"), expired: t("已过期"), canceled: t("已撤销"),
  pending: t("正在提交"), unfilled: t("未成交"), replaced: t("已替换"), failed: t("失败"),
};

function Receipt({ row }) {
  return html`<div class="stack tight" style="overflow-wrap:anywhere">
    <div>${t`回执 #${row.id} · ${dateTime(row.at)} · ${direction[row.side]} ${row.qty ?? "—"} 股 · 限价 ${row.limit ?? "—"}`}</div>
    ${row.replaced && html`<b>已申请改价</b>`}
    ${row.linked && html`<b>${t("预授权")}</b>`}
    ${(row.stop || row.target) && html`<div>${t`止损 ${row.stop ?? "—"} · 目标 ${row.target ?? "—"}`}</div>`}
    <div>${receiptStatus[row.status] || t("结果未知")} · ${row.broker_order_id || "—"}</div>
    ${row.executed != null && html`<b>${row.partial ? t`部分成交 · ${row.executed} 股` : t`已成交 ${row.executed} 股`}</b>`}
    ${row.fills.map((f) => html`<div>${t`${dateTime(f.at)} 成交 ${f.shares} 股，成交价 ${f.price}`}</div>`)}
  </div>`;
}

function ExecutionReview() {
  const [month, setMonth] = useState("");
  const [group, select] = useState("all");
  const verify = useRef(false);
  const read = useAsync(() => {
    const check = verify.current;
    verify.current = false;
    return api.get("/execution-review?month=" + encodeURIComponent(month) + (check ? "&verify=true" : ""));
  }, [month]);
  useLive(["orders", "plan", "connected", "connections"], read.reload, 600);
  const data = !read.error && (!month || read.data?.month === month) && read.data;
  const rows = data?.triggers || [];
  const groups = { all: rows, outside: data?.outside || [] };
  for (const key of Object.keys(executionLabels)) groups[key] ||= rows.filter((row) => row.result === key);
  const compared = groups.changed.filter((row) => row.difference != null);
  const total = compared.reduce((sum, row) => sum + row.difference, 0);
  const summary = data ? t`${data.month} · 触发 ${rows.length} 次，照计划做 ${groups.followed.length} 次，临时改动 ${groups.changed.length} 次` : read.error?.message;
  return html`<${Card} title="按没按计划做" fold="monthly-execution" summary=${summary}>
    <div class="stack">
      <div class="row wrap"><input type="month" aria-label="复盘月份" value=${month || data?.month || ""}
        onChange=${(e) => { setMonth(e.target.value); select("all"); }} />
        <button class="btn small" disabled=${read.loading} onClick=${() => { verify.current = true; read.reload(); }}>核对订单结果</button></div>
      ${read.error && html`<div role="alert">${read.error.message}</div>`}
      ${data && html`
        <div class="small muted">按美东月份统计当前行情模式下保留的触发记录，只核对当前账户在这里提交的正股订单。同股三日内只有一个候选步骤时才推断关联。未见下单不代表没有在别处交易。</div>
        <div class="small muted">只按实际成交股数比较。撤单后重下，已撤的部分不重复算。缺少触发时的股数或成交记录时，可能无法判断。每次最多向券商核对 12 笔订单。</div>
        ${!data.connected && html`<div>未连接账户，无法核对订单。</div>`}
        <div class="row wrap">${Object.entries(executionLabels).map(([key, label]) => html`
          <button class=${group === key ? "btn primary small" : "btn small"} aria-pressed=${group === key} onClick=${() => select(key)}>${label} · ${groups[key].length}</button>`)}</div>
        <button class="btn small" style="height:auto;white-space:normal;align-self:flex-start" onClick=${() => select("changed")}>
          ${compared.length ? t`改动后成交价差额合计 ${total.toFixed(2)} 美元（可比 ${compared.length} 步）` : t("改动后差额：无法比较")}
        </button>
        <div class="small muted">正数表示按实际成交股数少付或多收，未扣费用。没有成交价或原计划价时无法比较。点击数字查看步骤和回执。</div>
        ${groups[group].map((row) => html`<details class="ticket-basis">
          <summary>${row.symbol} · ${dateTime(row.due_at || row.at)} · ${executionLabels[row.result || "outside"]}
            ${row.result && html` · ${row.difference == null ? t("无法比较") : t`差额 ${row.difference} 美元`}`}</summary>
          ${row.result ? html`<div class="stack tight">
            <b>${t`原计划 #${row.advisory_id} · ${row.step_id} · ${direction[row.kind]} ${row.shares ?? "—"} 股 · 价位 ${row.price ?? "—"}`}</b>
            ${row.lots > 0 && html`<span>${t`触发时的目标仓位为 ${row.lots} 手`}</span>`}
            ${row.multiplier > 1 && html`<span>${t`触发时的仓位倍数为 ${row.multiplier}`}</span>`}
            ${(row.stop || row.target) && html`<span>${t`止损 ${row.stop ?? "—"} · 目标 ${row.target ?? "—"}`}</span>`}
            ${row.split_at && html`<span>涉及拆股或合股，价格不可比。</span>`}
            ${row.missing_ref && html`<span>旧记录缺少事件结果，以下回执仅供核对。</span>`}
            ${row.ambiguous && html`<span>同一笔订单可能对应多个步骤。</span>`}
            ${row.blocked && html`<span>预授权未能执行或结果待核对。</span>`}
            <span>${t`观察至 ${row.end || "—"}（美东）`}</span>
            ${!row.receipts.length && html`<div>没有可关联的回执。</div>`}
            ${row.receipts.map((receipt) => html`<${Receipt} row=${receipt} />`)}
          </div>` : html`<${Receipt} row=${row} />`}
        </details>`)}
      `}
    </div>
  <//>`;
}
