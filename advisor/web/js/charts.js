// Small charts drawn in plain HTML and SVG, so text stays crisp and the layout follows the page.
// The price chart is in pricechart.js.

import { integer, pct, price as money, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useTip } from "./ui.js";

const SCENARIO_TONE = { 乐观: "--up", 基准: "--neutral", 悲观: "--down" };
const SCENARIO_NAMES = { 乐观: t("乐观"), 基准: t("基准"), 悲观: t("悲观") };

/** A scenario's name in the reader's language: the analysis names its three in Chinese (`schemas.Scenario`) and keeps them so. */
export const scenarioName = (name) => SCENARIO_NAMES[name] ?? name;

/** One whole split three ways: how likely each path is. */
export function ProbabilityBar({ scenarios }) {
  return html`<div class="segbar" role="img" aria-label=${scenarios.map((s) => `${scenarioName(s.name)} ${s.probability}%`).join(t("，"))}>
    ${scenarios.filter((scenario) => scenario.probability > 0).map((scenario) => html`
      <div style=${`flex: ${scenario.probability} 0 0; background: var(${SCENARIO_TONE[scenario.name]}); color: #0b0b0b`}
        title=${`${scenarioName(scenario.name)} ${scenario.probability}%`}>
        ${scenario.probability >= 18 ? `${scenarioName(scenario.name)} ${scenario.probability}%` : `${scenario.probability}%`}
      </div>`)}
  </div>`;
}

/** Price ranges of the three scenarios on one price axis, against today's price and the implied move. */
export function ScenarioRanges({ scenarios, price, expectedMove }) {
  const tip = useTip();
  const values = [price, ...scenarios.flatMap((s) => [s.price_low, s.price_high]), expectedMove?.low, expectedMove?.high]
    .filter((value) => value != null);
  if (values.length < 2) return null;
  const pad = (Math.max(...values) - Math.min(...values)) * 0.06 || 1;
  const low = Math.min(...values) - pad;
  const span = Math.max(...values) + pad - low;
  const at = (value) => `${((value - low) / span) * 100}%`;
  const width = (from, to) => `${((to - from) / span) * 100}%`;
  return html`<div>
    <div style="display:grid; grid-template-columns: 44px minmax(0, 1fr) auto; column-gap: 12px; row-gap: 12px; align-items: center">
      <div style=${`grid-column: 2; grid-row: 1 / span ${scenarios.length}; position: relative; height: 100%; pointer-events: none`}>
        ${expectedMove && html`<div style=${`position:absolute; top:-6px; bottom:-6px; left:${at(expectedMove.low)};
          width:${width(expectedMove.low, expectedMove.high)}; background: var(--surface-2); border-radius: 6px`}></div>`}
        ${price != null && html`<div style=${`position:absolute; top:-10px; bottom:-10px; left:${at(price)}; width:0;
          border-left: 2px solid var(--ink)`}></div>`}
      </div>
      ${scenarios.map((scenario, index) => html`
        <div style=${`grid-column: 1; grid-row: ${index + 1}`} class="small" key=${scenario.name}><b>${scenarioName(scenario.name)}</b></div>
        <div style=${`grid-column: 2; grid-row: ${index + 1}; position: relative; height: 14px`}
          onMouseMove=${tip.show(html`<b>${scenarioName(scenario.name)}情景 · ${scenario.probability}%</b><br />
            ${money(scenario.price_low)} – ${money(scenario.price_high)}（约 ${scenario.horizon_days} 天内）<br />${scenario.narrative}`)}
          onMouseLeave=${tip.hide}>
          <div style=${`position:absolute; top:0; bottom:0; left:${at(scenario.price_low)}; min-width: 4px;
            width:${width(scenario.price_low, scenario.price_high)}; border-radius: 4px; background: var(${SCENARIO_TONE[scenario.name]})`}></div>
        </div>
        <div style=${`grid-column: 3; grid-row: ${index + 1}`} class="small num nowrap">
          ${money(scenario.price_low)} – ${money(scenario.price_high)}
          <span class="muted"> ${price ? `${pct(((scenario.price_low + scenario.price_high) / 2 / price - 1) * 100, 0)}` : ""}</span>
        </div>`)}
    </div>
    <div class="legend" style="margin-top: 14px">
      <span><i class="line" style="background: var(--ink); height: 10px; width: 2px; vertical-align: -1px"></i>现价 ${money(price)}</span>
      ${expectedMove && html`<span><i style="background: var(--surface-2); box-shadow: inset 0 0 0 1px var(--line-2)"></i>
        期权隐含区间（至 ${expectedMove.expiry.slice(5)}）</span>`}
    </div>
    ${tip.element}
  </div>`;
}

/** Open interest by strike: puts grow left, calls grow right, strikes down the middle. */
export function OptionLadder({ options }) {
  const tip = useTip();
  const rows = [...options.ladder].reverse();
  const peak = Math.max(1, ...rows.flatMap((row) => [row.call, row.put]));
  const nearest = rows.reduce((best, row) => (Math.abs(row.strike - options.spot) < Math.abs(best.strike - options.spot) ? row : best), rows[0]);
  const [putLabel, callLabel] = options.ladder_basis === "open_interest"
    ? [t("看跌期权未平仓量"), t("看涨期权未平仓量")] : [t("看跌期权成交量"), t("看涨期权成交量")];
  const marked = new Set([options.call_wall, options.put_wall, options.max_pain]);
  const bar = (value, color, side) => html`<div style=${`display:flex; justify-content:${side === "left" ? "flex-end" : "flex-start"}`}>
    <div style=${`height: 10px; width: ${(value / peak) * 100}%; min-width: ${value ? 2 : 0}px; background: var(${color});
      border-radius: ${side === "left" ? "4px 0 0 4px" : "0 4px 4px 0"}`}></div></div>`;
  return html`<div>
    <div class="row between wrap" style="margin-bottom: 12px">
      <div class="legend">
        <span><i style="background: var(--series-2)"></i>${putLabel}</span>
        <span><i style="background: var(--accent-mark)"></i>${callLabel}</span>
      </div>
      <div class="row wrap small" style="gap: 6px">
        ${options.put_wall != null && html`<span class="chip">支撑墙 ${money(options.put_wall)}</span>`}
        ${options.call_wall != null && html`<span class="chip">压力墙 ${money(options.call_wall)}</span>`}
        ${options.max_pain != null && html`<span class="chip">最大痛点 ${money(options.max_pain)}</span>`}
      </div>
    </div>
    <div style="display:grid; grid-template-columns: minmax(0, 1fr) 96px minmax(0, 1fr); row-gap: 3px; align-items: center">
      ${rows.map((row) => html`
        <div key=${`p${row.strike}`} onMouseMove=${tip.show(html`<b>行权价 ${money(row.strike)}</b><br />看跌 ${integer(row.put)} · 看涨 ${integer(row.call)}`)}
          onMouseLeave=${tip.hide}>${bar(row.put, "--series-2", "left")}</div>
        <div class="small num nowrap" title=${row === nearest ? t("最接近现价的行权价") : null}
          style=${`text-align:center; ${row === nearest ? "font-weight: 700; color: var(--ink); background: var(--surface-2); border-radius: 6px"
            : marked.has(row.strike) ? "font-weight: 600; color: var(--ink)" : "color: var(--ink-3)"}`}>
          ${money(row.strike)}
        </div>
        <div onMouseMove=${tip.show(html`<b>行权价 ${money(row.strike)}</b><br />看跌 ${integer(row.put)} · 看涨 ${integer(row.call)}`)}
          onMouseLeave=${tip.hide}>${bar(row.call, "--accent-mark", "right")}</div>`)}
    </div>
    ${tip.element}
  </div>`;
}

/** Quarterly figures as thin columns; only the latest carries a label, the rest live in the tooltip. */
export function QuarterBars({ quarters, height = 96 }) {
  const tip = useTip();
  if (!quarters?.length) return null;
  const peak = Math.max(...quarters.map((quarter) => Math.abs(quarter.value))) || 1;
  const label = (end) => `${end.slice(2, 4)}/${end.slice(5, 7)}`;
  return html`<div>
    <div style=${`display:flex; align-items:flex-end; gap: 10px; height: ${height}px; border-bottom: 1px solid var(--line-2)`}>
      ${quarters.map((quarter, index) => html`
        <div key=${quarter.end} style="flex: 1; display:flex; flex-direction:column; align-items:center; justify-content:flex-end; height:100%; min-width:0"
          onMouseMove=${tip.show(html`<b>截至 ${quarter.end}</b><br />${usd(quarter.value)}`)} onMouseLeave=${tip.hide}>
          ${index === quarters.length - 1 && html`<div class="small num nowrap" style="margin-bottom:4px; font-weight:600; align-self:flex-end">${usd(quarter.value)}</div>`}
          <div style=${`width: 100%; max-width: 24px; height: ${Math.max(2, (Math.abs(quarter.value) / peak) * (height - 24))}px;
            background: var(${quarter.value >= 0 ? "--accent-mark" : "--down"}); border-radius: 4px 4px 0 0;
            opacity: ${index === quarters.length - 1 ? 1 : 0.55}`}></div>
        </div>`)}
    </div>
    <div style="display:flex; gap: 10px; margin-top: 4px">
      ${quarters.map((quarter, index) => html`<div key=${quarter.end} class="small muted num nowrap" style="flex:1; min-width:0; display:flex; justify-content:center">
        ${(quarters.length - 1 - index) % 2 === 0 || quarters.length <= 5 ? label(quarter.end) : ""}</div>`)}
    </div>
    ${tip.element}
  </div>`;
}
