import { api, query } from "./api.js";
import { dateTime, pct } from "./format.js";
import { html, t } from "./i18n.js";
import { Card, useAsync } from "./ui.js";

const HORIZONS = {
  m1: t("1 分钟"), m5: t("5 分钟"), m30: t("30 分钟"), next: t("下一常规盘开盘"),
};
const STRATEGIES = {
  hold: t("继续持有"), ai_plan: t("按原研判触发的止损"), stop_now: t("立即止损"), wait_one_minute: t("等 1 分钟"),
  wait_event: t("等事件"), reduce_half_before: t("提前减半仓"), protect_put: t("保护性看跌期权"),
  stop_reenter: t("止损后再入场"),
};

function Results({ row }) {
  return html`<div class="table-wrap"><table class="data wider-table">
    <thead><tr><th>策略</th>${Object.entries(HORIZONS).map(([name, label]) => html`<th class="right" key=${name}>${label}</th>`)}</tr></thead>
    <tbody>${Object.entries(STRATEGIES).map(([key, label]) => html`<tr key=${key}><th>${label}</th>${
      Object.keys(HORIZONS).map((name) => {
        const window = row.outcomes[name];
        const value = window?.returns_pct?.[key];
        return html`<td class="right num" key=${name}>${value != null ? pct(value) : window?.status === "pending" ? t("等待观测") : t("证据不足")}</td>`;
      })
    }</tr>`)}</tbody>
  </table></div>`;
}

function Calibration({ matched, sources, regret }) {
  return html`<details class="plan-more small">
    <summary>长期复盘表现</summary>
    ${Object.entries(matched).map(([horizon, policies]) => html`<div class="stack tight" key=${horizon}>
      <b>${HORIZONS[horizon]}</b>
      ${Object.entries(policies).map(([policy, stats]) => html`<div key=${policy}>${STRATEGIES[policy]} · ${
        t`有效样本 ${stats.n}，平均相对持有 ${pct(stats.mean_excess_pct)}，最差 5% 平均 ${pct(stats.tail_mean_pct)}`
      }</div>`)}
    </div>`)}
    ${Object.entries(sources).map(([name, stats]) => html`<div key=${name}>${name} · ${
      t`提示 ${stats.signals} 次，重复 ${stats.duplicates} 次，30 分钟可验 ${stats.observed} 次，其中未见回稳 ${stats.without_recovery} 次`
    }</div>`)}
    ${Object.entries(regret).map(([horizon, stats]) => html`<div key=${horizon}>${HORIZONS[horizon]} · ${
      t`可比较 ${stats.n} 次，立即卖出更差 ${stats.premature_exit} 次，继续持有更差 ${stats.missed_exit} 次`
    }</div>`)}
  </details>`;
}

export function DecisionReplay({ symbol }) {
  const report = useAsync(() => api.get(`/decision-replay${query({ symbol })}`), [symbol]);
  const data = report.data;
  return html`<${Card} title="机会与决策复盘" icon="clock"
    actions=${html`<button class="btn small ghost" disabled=${report.loading} onClick=${report.reload}>刷新复盘</button>`}>
    ${report.error && html`<p class="muted small">暂时无法读取复盘。</p>`}
    ${data && html`<div class="stack">
      <p class="muted small">${t`近 ${data.days} 天，记录 ${data.n} 次。用当时可见的买卖报价估算，每边另计 ${data.cost_bps_per_side} 个基点。无法补齐的时点保留为缺测。`}</p>
      ${!data.complete && html`<p class="muted small">统计仅覆盖最近 1,000 条记录。</p>`}
      ${data.items.length === 0 && html`<p class="muted small">尚无决策或机会记录。</p>`}
      ${data.items.map((row) => {
        const fact = row.evidence.trigger_fact;
        return html`<details class="plan-more small" key=${row.id}>
          <summary>${dateTime(row.opened_at)} · ${row.kind === "opportunity" ? t("潜在错价") : t("止损观察")}
            ${row.marks.recovered && html` · ${t("回稳")}`}
          </summary>
          ${fact && html`<p>${fact.title || fact.claim} · <a href=${`#/news?symbol=${encodeURIComponent(row.symbol)}`}>核对消息</a></p>`}
          <${Results} row=${row} />
        </details>`;
      })}
      <${Calibration} matched=${data.summary.matched} sources=${data.summary.sources} regret=${data.summary.stop_regret} />
    </div>`}
  <//>`;
}
