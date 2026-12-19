// Public reader. Navigation and display preferences stay local. There is no
// dashboard script, account session or operation handler on this page.
export function paperPortfolio({ t, home, icon }) {
  const control = (name, label) => `<button class="try" type="button" data-try aria-haspopup="dialog">${icon(name)}${label}</button>`;
  const panel = (title, id, button, headings) => `<section class="demo-panel">
    <div class="panel-head"><h2>${title}</h2>${button}</div>
    <table aria-label="${title}" hidden><thead><tr>${headings.map(text => `<th scope="col">${text}</th>`).join("")}</tr></thead><tbody id="${id}"></tbody></table>
    <p class="empty">${t("Waiting for a verified update.", "等待已验证的模拟盘数据。")}</p>
  </section>`;
  const stock = t("Stock", "股票");
  const when = t("Time · ET", "美东时间");
  const target = t("Target weight", "目标仓位");
  return `<div class="wrap demo">
  <div class="demo-header">
    <div><p class="overline">QuantPixie Advisor · ${t("Read only", "只读演示")}</p>
    <h1>${t("Agent paper portfolio", "Agent 模拟盘")}</h1></div>
    <div class="demo-tools">
      ${control("robot", t("Assistant", "助理"))}
      ${control("gear", t("Settings", "设置"))}
      <a class="button small" href="${home}open-source/">${icon("download-simple")}${t("Download & try", "下载并尝试")}</a>
    </div>
  </div>
  <div class="demo-feed"><strong id="status" role="status">${t("Connecting", "正在连接")}</strong><span id="asof">Alpaca Paper</span></div>
  <div class="demo-grid">
    <section class="demo-panel performance">
      <h2>${t("Return since launch", "启用以来的模拟收益率")}</h2>
      <div class="performance-stats">
        <strong id="gain">—</strong>
        <dl><dt>${t("Cash", "现金占比")}</dt><dd id="cash">—</dd></dl>
        <dl><dt>${t("Positions", "持仓数")}</dt><dd id="count">—</dd></dl>
      </div>
      <div class="chart">
        <svg viewBox="0 0 600 100" preserveAspectRatio="none" aria-hidden="true">
          <path class="zero" d="M0,50H600"></path><polyline id="curve" points=""></polyline>
        </svg>
        <span id="chart-label"></span>
      </div>
      <p id="start">${t("Only activity after launch is included.", "只统计启用后的模拟盘记录。")}</p>
    </section>
    ${panel(t("Agent shortlist", "Agent 选股"), "picks", control("arrow-clockwise", t("Reanalyse", "重新分析")), [t("Rank", "顺位"), stock, target])}
    ${panel(t("Holdings", "当前持仓"), "holdings", control("plus", t("Add stock", "添加股票")), [stock, t("Shares", "股数"), t("Weight", "仓位"), t("Open P&L", "浮动收益率")])}
    ${panel(t("Paper fills", "模拟成交"), "fills", control("arrows-left-right", t("Trade", "下单")), [when, stock, t("Side", "方向"), t("Shares", "股数")])}
  </div>
  ${panel(t("Decision log", "决策记录"), "decisions", control("chart-line", t("Adjust plan", "调整计划")), [when, t("Action", "行动"), target, t("Reason", "原因")])}
  <aside><h2>${t("How it works", "模拟盘如何运作")}</h2>
    <p>${t("A local model retrains on 120 completed trading sessions. It ranks 16 US stocks and funds and selects up to three, with a 10% cap per target. A 0% target means watch only. Only regular-session, cash-funded limit orders are allowed. The agent can also hold cash. The shortlist is a plan, and only broker-confirmed fills appear in the ledger.", "Agent 用最近 120 个完整交易日的数据在本地训练模型，从 16 只美股和基金中选出至多 3 只。每只目标仓位不超过 10%，0% 表示只观察。仅在常规交易时段以现金提交限价模拟单。选股列表显示目标，成交记录以券商回报为准。")}</p>
    <p>${t("This is a read-only snapshot of a separate Alpaca paper account. Returns compare paper equity with its value at launch. Simulated fills and returns can differ from real trading. Figures may be delayed.", "这里展示独立 Alpaca 模拟账户的只读快照。收益率以启用时的模拟净值为基准。模拟成交和收益可能与实盘不同，数据可能延迟。")}</p>
  </aside>
  <dialog aria-labelledby="try-title">
    <button class="icon-btn" type="button" aria-label="${t("Close", "关闭")}">${icon("x")}</button>
    <h2 id="try-title">${t("Try it in your own Advisor", "在自己的 Advisor 中试用")}</h2>
    <p>${t("This portfolio is read only. Download Advisor to analyse stocks, ask the assistant or adjust a plan.", "这里仅供查看。下载 Advisor 后，就能自己选股、向助理提问和调整计划。")}</p>
    <a class="button" href="${home}open-source/">${icon("download-simple")}${t("Download & try", "下载并尝试")}</a>
  </dialog>
  </div>`;
}
