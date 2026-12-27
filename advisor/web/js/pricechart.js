// The price chart: TradingView's Lightweight Charts with the controls a trader expects around it:
// intervals and ranges, chart types, studies in their own panes, a crosshair legend, a measuring
// tool, and the prices that matter to the reader marked on it. A marked price is a thin line, its
// price on the axis and a word or two in the margin; what each kind of mark is, how it was worked out
// and what it is for is said in the legend under the chart, not on it. Marks are for working with: a
// tag opens what can be done at that price, an order's line can be dragged to another price, and the
// plus beside the pointer drafts an order at the price pointed at. What the reader has already bought
// and sold is an arrow at its price on the bar it happened in. The newest bar moves with every price
// the selected stream delivers. The intraday history provider supplies the completed bars.
// A price-only stream supplies no volume, and an independent stream can draw a provisional
// bar only from the updates heard on that connection.

import { api, query } from "./api.js";
import { integer, pct, price as money } from "./format.js";
import { html, language, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { toldSince } from "./live.js";
import { Delta, Icon, useAsync, useMeta } from "./ui.js";

const INTERVALS = [["1m", t("1分", "interval")], ["5m", t("5分", "interval")], ["15m", t("15分", "interval")], ["30m", t("30分", "interval")],
  ["1h", t("1时", "interval")], ["4h", t("4时", "interval")], ["1d", t("日", "interval")], ["1w", t("周", "interval")], ["1mo", t("月", "interval")]];
// Range buttons pick the interval that suits them, the way TradingView's do.
const RANGES = [["1D", t("1日", "range"), "1m"], ["5D", t("5日", "range"), "5m"], ["1M", t("1月", "range"), "30m"], ["3M", t("3月", "range"), "1h"],
  ["6M", t("6月", "range"), "1d"], ["YTD", t("今年", "range"), "1d"], ["1Y", t("1年", "range"), "1d"], ["5Y", t("5年", "range"), "1w"],
  ["ALL", t("全部", "range"), "1mo"]];
const TYPES = [["candles", t("蜡烛图")], ["bars", t("美国线")], ["line", t("折线")], ["area", t("面积")]];
const STUDIES = [["ma20", "MA 20"], ["ma50", "MA 50"], ["ma200", "MA 200"], ["boll", t("布林带 20, 2")], ["vwap", t("VWAP（分时）")],
  ["volume", t("成交量")], ["rsi", "RSI 14"], ["macd", "MACD 12, 26, 9"]];
// What can be marked on the chart besides the studies. The legend names each kind, draws it as the
// chart does, says what it is, and switches it off and on.
const LAYERS = [
  ["plan", t("计划"), "dashed", "--accent-mark", t("研判给出的操作计划里每一步的价位：买入的批次、止盈和止损。虚线表示这一步还没有挂单；点它的标签可以按这一步拟单。")],
  ["orders", t("挂单", "layer"), "solid", "--ink-2", t("已经挂在券商的订单；计划里的步骤挂了单也画成实线。拖动它的线可以改价，点它的标签可以改价或撤单，每一步都要你确认。")],
  ["fills", t("成交"), "arrows", "--accent-mark", t("你在这只股票上已经成交的买卖：向上的箭头是买入，向下的箭头是卖出，箭头尖对着成交价。同一根 K 线上同方向的几笔合成一个箭头，价格取均价。把指针移到那根 K 线上，左上角会列出股数和价格。")],
  ["position", t("成本"), "dotted", "--ink-2", t("你持有这只股票的平均买入价。现价在它上方是浮盈，在下方是浮亏。")],
  ["range", t("预期波动"), "band", "--range", ""],
  ["night", t("夜盘"), "shade", "--night", t("夜盘时段（美东时间 20:00 到次日 4:00）的 K 线底下有这样的底色。那段时间的成交来自 Blue Ocean 和 21:00 起开着的交易所，比白天稀薄得多，价格跳动也大。")],
  ["news", t("新闻"), "dot", "--neutral", t("有新闻的 K 线上标一个圆点：数字是当天的条数，偏利好的标在下方、偏利空的标在上方。点那根 K 线可以筛出当天的新闻。")],
  ["advice", t("研判", "layer"), "square", "--ink", t("出过研判的 K 线上标一个方块；只在观点变化时写出名称。")],
];
// How the chart is looked at: kept in the browser, so that it opens the way it was left - the interval
// and the range as much as the studies and the key - until the reader chooses otherwise.
const DEFAULTS = { type: "candles", studies: ["ma50", "ma200", "volume"], extended: false, log: false, hidden: [],
  interval: "1d", range: "1Y", fit: false };
const INTERVAL_SECONDS = { "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400 };
const BARS_SHOWN = 160;  // what an interval button shows when no range is selected
const SETTLE_SECONDS = 3;  // after a bar's time is over, how long its last minute is waited for before it is checked
const FINAL = 2;  // a minute as the broker sent it (the kinds of minute are the server's: livebars.py)
const DRAG_REACH = 6;  // pixels around a price line that grab it
const TAG_GUTTER = [96, 132];  // air kept right of the newest bar for the tags to stand in: on a narrow chart, on a wide one
const CARD_WIDTH = 224;
const SOLID = 0, DOTTED = 1, DASHED = 2, LONG_DASHED = 3, SPARSE = 4;

const NEW_YORK = "America/New_York";
const LOCALE = language === "zh" ? "zh-CN" : language;  // the dates the chart writes, in the reader's language
const zoned = (options) => new Intl.DateTimeFormat(LOCALE, { timeZone: NEW_YORK, hour12: false, ...options });
const CLOCK = zoned({ hour: "2-digit", minute: "2-digit" });
const MONTH_DAY = zoned({ month: "numeric", day: "numeric" });
const MONTH = zoned({ month: "short" });
const YEAR = zoned({ year: "numeric" });
const STAMP = zoned({ month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
const ISO_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: NEW_YORK });
const SESSION_CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: NEW_YORK, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const TICK_FORMATS = [YEAR, MONTH, MONTH_DAY, CLOCK, CLOCK];  // indexed by the library's TickMarkType

const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const alpha = (hex, opacity) => `${hex}${Math.round(opacity * 255).toString(16).padStart(2, "0")}`;
const cents = (value) => Math.round(value * (value >= 1 ? 100 : 10000)) / (value >= 1 ? 100 : 10000);
const pad = (value) => String(value).padStart(2, "0");
const timeLabel = (time) => (typeof time === "number" ? STAMP.format(new Date(time * 1000))
  : typeof time === "string" ? time : `${time.year}-${pad(time.month)}-${pad(time.day)}`);
const lastValue = (points) => points[points.length - 1]?.value;

/** Whether a moment falls in New York's regular session (holidays aside: nothing trades on them anyway). */
function inSession(at) {
  const part = Object.fromEntries(SESSION_CLOCK.formatToParts(new Date(at)).map((piece) => [piece.type, piece.value]));
  const minutes = Number(part.hour) * 60 + Number(part.minute);
  return part.weekday !== "Sat" && part.weekday !== "Sun" && minutes >= 570 && minutes < 960;
}

/** Whether a bar that begins at ``seconds`` is in the night session: 20:00 to 4:00 in New York. */
function inNight(seconds) {
  const part = Object.fromEntries(SESSION_CLOCK.formatToParts(new Date(seconds * 1000)).map((piece) => [piece.type, piece.value]));
  const hour = Number(part.hour);
  return hour >= 20 || hour < 4;
}

/** The minutes of a day in New York at which a bar beginning at ``seconds`` begins, and whether that is a weekday. */
function clockOf(seconds) {
  const part = Object.fromEntries(SESSION_CLOCK.formatToParts(new Date(seconds * 1000)).map((piece) => [piece.type, piece.value]));
  return { minutes: Number(part.hour) * 60 + Number(part.minute), weekday: part.weekday !== "Sat" && part.weekday !== "Sun" };
}

/** Whether a bar from ``start`` lasting ``span`` seconds is one a chart of the regular session shows:
 * one that overlaps 09:30 to 16:00 in New York, as the server keeps them. */
function overlapsSession(start, span) {
  const { minutes } = clockOf(start);
  return minutes < 960 && minutes + span / 60 > 570;
}

/** Whether a bar from ``start`` lasting ``span`` seconds reaches into the night session, whose venue's
 * trades the stream does not carry: such a bar is read from the source as it was. */
function reachesNight(start, span) {
  for (let at = start; at < start + span; at += 3600) if (inNight(at)) return true;
  return inNight(start + span - 60);
}

/** Whether anything may trade in a bar from ``start``: on a weekday, in the session or, with
 * ``extended``, between 04:00 and 20:00 in New York (the night is read again apart, every minute). */
function tradable(start, span, extended) {
  const { minutes, weekday } = clockOf(start);
  return weekday && (extended ? minutes < 1200 && minutes + span / 60 > 240 : overlapsSession(start, span));
}

/** [open, high, low, close, volume] of minutes [time, open, high, low, close, volume, ...] in time order,
 * as the broker folds them into a longer bar: a minute without a price (only odd lots) is in none. */
function foldMinutes(rows, priceOnly = false) {
  let bar = null;
  for (const row of rows) {
    if (row[1] == null || row[2] == null || row[3] == null || row[4] == null || (!row[5] && !priceOnly)) continue;
    if (!bar) bar = row.slice(1, 6);
    else [bar[1], bar[2], bar[3], bar[4]] = [Math.max(bar[1], row[2]), Math.min(bar[2], row[3]), row[4], bar[4] + row[5]];
  }
  if (bar && priceOnly) bar[4] = null;
  return bar;
}

/** The Monday of the week a day (YYYY-MM-DD) is in, as weekly bars are folded. */
function monday(day) {
  const at = new Date(`${day}T00:00:00Z`);
  at.setUTCDate(at.getUTCDate() - ((at.getUTCDay() + 6) % 7));
  return at.toISOString().slice(0, 10);
}

const sameBar = (left, right) => left.length === right.length && left.every((value, index) => value === right[index]);

/** Where tags stand so that none overlaps another: as near their own price as the others allow. */
function arrange(wanted, height, slot) {
  const at = [];
  wanted.forEach((y, index) => at.push(Math.max(y, index ? at[index - 1] + slot : slot / 2)));
  for (let index = at.length - 1, floor = height - slot / 2; index >= 0 && at[index] > floor; index -= 1, floor -= slot) at[index] = floor;
  return at;
}

function loadPrefs() {
  if (api.history) return { ...DEFAULTS, range: null, studies: ["volume"] };
  try {
    const kept = { ...DEFAULTS, ...JSON.parse(localStorage.getItem("qp.chart") || "{}") };
    // An interval or a range this version no longer offers is not one to open on.
    if (!INTERVALS.some(([key]) => key === kept.interval)) Object.assign(kept, { interval: DEFAULTS.interval, range: DEFAULTS.range });
    if (kept.range != null && !RANGES.some(([key]) => key === kept.range)) kept.range = null;
    return kept;
  } catch { return DEFAULTS; }
}

// --- studies: plain arithmetic over [time, open, high, low, close, volume] rows --------------------

function sma(bars, window) {
  const points = [];
  let sum = 0;
  bars.forEach((bar, index) => {
    sum += bar[4];
    if (index >= window) sum -= bars[index - window][4];
    if (index >= window - 1) points.push({ time: bar[0], value: sum / window });
  });
  return points;
}

function ema(values, window) {
  const weight = 2 / (window + 1);
  let current = null;
  return values.map((value) => (current = current == null ? value : value * weight + current * (1 - weight)));
}

function bollinger(bars, window = 20, width = 2) {
  const upper = [], lower = [];
  for (let index = window - 1; index < bars.length; index += 1) {
    const closes = bars.slice(index - window + 1, index + 1).map((bar) => bar[4]);
    const mean = closes.reduce((total, value) => total + value, 0) / window;
    const spread = Math.sqrt(closes.reduce((total, value) => total + (value - mean) ** 2, 0) / window) * width;
    upper.push({ time: bars[index][0], value: mean + spread });
    lower.push({ time: bars[index][0], value: mean - spread });
  }
  return { upper, lower };
}

const sessions = new Map();  // bar time -> its trading day: worked out once, the chart being redrawn every second
const sessionOf = (time) => {
  let day = sessions.get(time);
  if (day === undefined) {
    if (sessions.size > 50000) sessions.clear();
    sessions.set(time, (day = ISO_DAY.format(new Date((time + 4 * 3600) * 1000))));
  }
  return day;
};

/** Volume-weighted average price, restarted at each New York trading day: one begins at 20:00 the
 * evening before, with the night session, so the day it belongs to is the one four hours on. */
function vwap(bars) {
  let session = "", traded = 0, turnover = 0;
  return bars.map((bar) => {
    const day = sessionOf(bar[0]);
    if (day !== session) [session, traded, turnover] = [day, 0, 0];
    if (bar[5] == null) return { time: bar[0] };
    traded += bar[5];
    turnover += ((bar[2] + bar[3] + bar[4]) / 3) * bar[5];
    return { time: bar[0], value: traded ? turnover / traded : bar[4] };
  });
}

function rsi(bars, period = 14) {
  const points = [];
  let gain = 0, loss = 0;
  for (let index = 1; index < bars.length; index += 1) {
    const change = bars[index][4] - bars[index - 1][4];
    const up = Math.max(change, 0), down = Math.max(-change, 0);
    if (index <= period) { gain += up / period; loss += down / period; }
    else { gain = (gain * (period - 1) + up) / period; loss = (loss * (period - 1) + down) / period; }
    if (index >= period) points.push({ time: bars[index][0], value: loss === 0 ? 100 : 100 - 100 / (1 + gain / loss) });
  }
  return points;
}

function macd(bars) {
  const closes = bars.map((bar) => bar[4]);
  const fast = ema(closes, 12), slow = ema(closes, 26);
  const line = closes.map((_, index) => fast[index] - slow[index]);
  const signal = ema(line, 9);
  const from = 25;  // before the slow average has data the line means nothing
  const at = (values) => values.slice(from).map((value, index) => ({ time: bars[index + from][0], value }));
  return { line: at(line), signal: at(signal), histogram: at(line.map((value, index) => value - signal[index])) };
}

/** The bar an event belongs on: the one containing it, or the next one if the market was shut. */
function barIndex(times, interval, at) {
  if (!times.length) return -1;
  const intraday = typeof times[0] === "number";
  const key = intraday ? Date.parse(at) / 1000 : ISO_DAY.format(new Date(at));
  let low = 0, high = times.length - 1, found = -1;
  while (low <= high) {  // last bar that starts at or before the event
    const middle = (low + high) >> 1;
    if (times[middle] <= key) { found = middle; low = middle + 1; } else high = middle - 1;
  }
  if (interval === "1w" || interval === "1mo") return Math.max(found, 0);
  const inside = found >= 0 && (intraday ? key - times[found] < INTERVAL_SECONDS[interval] : times[found] === key);
  return inside ? found : Math.min(found + 1, times.length - 1);
}

/** Executions need their own bar. A missing interval, recently delayed close or a trade
 * outside the displayed session must not move a marker to a neighbouring candle. */
function fillIndex(times, interval, at) {
  const stamp = Date.parse(at);
  if (!Number.isFinite(stamp)) return -1;
  if (interval === "1mo") {
    const month = ISO_DAY.format(new Date(stamp)).slice(0, 7);
    return times.findIndex((when) => when.slice(0, 7) === month);
  }
  const index = barIndex(times, interval, at);
  if (index < 0) return -1;
  const start = times[index];
  if (typeof start === "number") return start <= stamp / 1000 && stamp / 1000 < start + INTERVAL_SECONDS[interval] ? index : -1;
  const day = ISO_DAY.format(new Date(stamp));
  const matches = interval === "1w" ? monday(day) === monday(start) : day === start;
  return matches ? index : -1;
}

const bold = (figure) => html`<b>${figure}</b>`;

/** One side of what the reader traded on a bar, as the legend says it: the shares, their average price, how many fills. */
function Traded({ trade }) {
  const shares = bold(trade.shares.toLocaleString("en-US", { maximumFractionDigits: 9 })), average = bold(money(trade.price));
  const fills = trade.count > 1 ? t`（${trade.count} 笔）` : "";
  return trade.side === "buy" ? html`买入 ${shares} 股 · 均价 ${average}${fills}` : html`卖出 ${shares} 股 · 均价 ${average}${fills}`;
}

function Legend({ api: handle, symbol, intervalLabel, studies }) {
  const [shown, setShown] = useState(null);
  handle.current = setShown;
  if (!shown) return null;
  const change = shown.previous ? (shown.close / shown.previous - 1) * 100 : null;
  return html`<div class="tv-legend">
    <div class="tv-legend-row">
      <span class="sym">${symbol}</span><span>${intervalLabel}</span><span>${timeLabel(shown.time)}</span>
      ${shown.open != null && html`<span>开 ${bold(money(shown.open))}</span>
        <span>高 ${bold(money(shown.high))}</span><span>低 ${bold(money(shown.low))}</span>`}
      <span>收 ${bold(money(shown.close))}</span>
      ${change != null && html`<${Delta} value=${change} />`}
      ${shown.volume != null && html`<span>量 ${bold(integer(shown.volume))}</span>`}
    </div>
    ${studies.length > 0 && html`<div class="tv-legend-row">${studies.map(([key, label, color, dash]) => html`
      <span key=${key}><i style=${`border-top: 2px ${dash ? "dashed" : "solid"} ${color}`}></i>${label}
        ${shown.studies?.[key] != null && html` <b>${money(shown.studies[key])}</b>`}</span>`)}</div>`}
    ${shown.traded && html`<div class="tv-legend-row">${shown.traded.map((trade) => html`<span key=${trade.side}>
      <span class=${`tv-fill ${trade.side}`}></span><${Traded} trade=${trade} /></span>`)}</div>`}
  </div>`;
}

const dayOf = (time) => typeof time === "number" ? ISO_DAY.format(new Date(time * 1000)) : timeLabel(time);

/** Freeze the rows while reading so new trades cannot move a keyboard or screen reader selection. */
function BarHistory({ bars, onPickDay }) {
  const [rows, setRows] = useState([]);
  const [index, select] = useState(0);
  const table = useRef(null);
  const selected = rows[index];
  useEffect(() => {
    const box = table.current, current = box?.querySelector("[aria-current]");
    if (current) box.scrollTop = current.offsetTop - box.clientHeight / 2;
  }, [selected]);
  const start = Math.floor(index / 20) * 20;
  const values = (bar) => [timeLabel(bar[0]), ...bar.slice(1, 5).map((value) => money(value)), bar[5] == null ? "—" : integer(bar[5])];
  const labels = [t("美东时间"), t("开盘"), t("最高", "bar"), t("最低"), t("收盘"), t("成交量")];
  const description = selected && values(selected).map((value, i) => `${labels[i]} ${value}`).join(" · ");
  return html`<details class="tv-history" onToggle=${(event) => {
    setRows(event.currentTarget.open ? bars.slice() : []);
    select(bars.length - 1);
  }}>
    <summary>行情数据表 · 用左右方向键逐根查看</summary>
    ${selected && html`<div class="stack tight">
      <span class="small muted">表格保留展开时的行情，重新展开可更新。</span>
      <input type="range" min="0" max=${rows.length - 1} value=${index} aria-label="选择 K 线" aria-valuetext=${description}
        onInput=${(event) => select(event.currentTarget.valueAsNumber)} />
      <div class="small">${description}</div>
      <div class="row wrap">
        <button class="btn small" type="button" disabled=${!index} onClick=${() => select(index - 1)}>上一根</button>
        <button class="btn small" type="button" disabled=${index === rows.length - 1} onClick=${() => select(index + 1)}>下一根</button>
        ${onPickDay && html`<button class="btn small" type="button" data-pick-day=${dayOf(selected[0])} onClick=${() => onPickDay(dayOf(selected[0]))}>查看当日新闻</button>`}
      </div>
      <div class="tv-rows" ref=${table} tabindex="0" role="region" aria-label="行情数据表"><table>
        <thead><tr>${labels.map((label) => html`<th scope="col">${label}</th>`)}</tr></thead>
        <tbody>${rows.slice(start, start + 20).map((bar) => html`<tr aria-current=${bar === selected ? "true" : null}>
          ${values(bar).map((value) => html`<td>${value}</td>`)}
        </tr>`)}</tbody>
      </table></div>
    </div>`}
  </details>`;
}

/** The key to the marks: each kind drawn as the chart draws it. Pointing at one explains it; a click switches it. */
function Key({ entries, hidden, told, onTell, onToggle, fit, onFit }) {
  const explained = entries.find(([key]) => key === told);
  return html`<div class="tv-key">
    <span class="small muted">图注</span>
    ${entries.map(([key, label, swatch, tone, , note]) => html`<button type="button" key=${key} aria-pressed=${!hidden.includes(key)}
      class=${`tv-key-item ${hidden.includes(key) ? "off" : ""}`} style=${`--tone: var(${tone})`}
      onPointerEnter=${(event) => event.pointerType === "mouse" && onTell(key)} onPointerLeave=${(event) => event.pointerType === "mouse" && onTell(null)}
      onBlur=${() => onTell(null)} onClick=${() => (told === key ? onToggle(key) : onTell(key))}>
      <i class=${`tv-sw ${swatch}`}></i>${label}${note && html`<b>${note}</b>`}</button>`)}
    <span class="grow"></span>
    <button type="button" class=${`tv-btn ${fit ? "on" : ""}`} title="哪怕离现价很远，也把标出的价位都放进画面" onClick=${onFit}>价位全部入画</button>
    ${explained && html`<div class="tv-told" role="tooltip"><b>${explained[1]}</b>${explained[4]}
      <span>${hidden.includes(told) ? t("现在没有画在图上，再点一下画出来。") : t("再点一下可以从图上隐藏。")}</span></div>`}
  </div>`;
}

/** What a marked price is, and what can be done at it: read, type another price, or act. */
function MarkCard({ place, title, price, tone, detail = [], actions = [], move, moveLabel = t("改价"), onClose }) {
  const [typed, setTyped] = useState(String(price));
  const wanted = Number(typed);
  const run = (action) => { onClose(); action(); };
  return html`<div class="tv-card" style=${place} role="dialog" aria-label=${title}>
    <div class="head"><i style=${`background: ${tone}`}></i><b>${title}</b><span class="px">${money(price)}</span></div>
    ${detail.map((text) => html`<div class="small muted" key=${text}>${text}</div>`)}
    ${move && html`<form class="edit" onSubmit=${(event) => { event.preventDefault(); if (wanted > 0 && wanted !== price) run(() => move(cents(wanted))); }}>
      <input class="input" type="number" step="0.01" min="0" inputmode="decimal" aria-label="新的价格" value=${typed}
        onInput=${(event) => setTyped(event.target.value)} />
      <button type="submit" class="btn small" disabled=${!(wanted > 0) || wanted === price}>${moveLabel}</button></form>`}
    ${actions.length > 0 && html`<div class="acts">${actions.map((action) => html`<button type="button" key=${action.label}
      class="btn small" onClick=${() => run(action.run)}>${action.label}</button>`)}</div>`}
  </div>`;
}

/**
 * props.lines: the prices to mark, each { key, price, tag, title, tone, style?, layer?, quiet?, detail?, actions?, drag?, move?, close? }.
 *   `tag` is the word or two that stands on the chart (a line without one is only a line) and `title`
 *   its full name; `layer` is the kind the key switches off; a `quiet` one is context, not something
 *   to act on. A click on a tag opens a card with `detail` (lines of text), `actions`
 *   ([{ label, run }]) and, where the mark has `move(price)`, a box to type another price into.
 *   `drag` says how the line is taken to another price: "live" follows the pointer and calls `move`
 *   as it goes (an order still being drafted); "drop" calls `move` once, where it is let go, and goes
 *   back to where it was, because an order at the broker moves only when the reader has confirmed it.
 *   `close()` puts a cross on the tag, named by `closeLabel`.
 * props.fills: what the reader has bought and sold, each { at, side, shares, price }: an arrow at its
 *   price on the bar it happened in, and the figures in the legend when that bar is pointed at.
 * props.band: { low, high, note, text } - a range of prices: two faint lines and a hatched strip
 *   after the newest bar, explained by `text` in the key.
 * props.priceActions(price): what can be done at a price the reader points at, as [{ label, run }];
 *   given, a plus follows the pointer along the price axis and offers them.
 * props.tick: the price the server last pushed, { price, at }, which moves the newest bar.
 */
export function PriceChart({ symbol, lines = [], fills = [], band, priceActions, refreshKey, onPickDay, tick }) {
  const meta = useMeta();
  const stage = useRef(null);
  const host = useRef(null);
  const tags = useRef(null);
  const measure = useRef(null);
  const view = useRef(null);
  const keep = useRef({ range: null, key: "" });
  const legend = useRef(() => {});
  const plus = useRef(null);
  const offers = useRef(priceActions);
  offers.current = priceActions;
  const [card, setCard] = useState(null);  // the tag whose card is open: { key, place }
  const [offer, setOffer] = useState(null);  // the price the plus was pressed at: { price, place }
  const [told, setTold] = useState(null);  // the kind of mark the key is explaining
  const opened = useRef(false);
  opened.current = Boolean(card || offer);
  const [prefs, setPrefs] = useState(loadPrefs);
  // The interval, the range (none once an interval was picked by hand) and whether the price scale
  // reaches out to every marked price: remembered with the rest.
  const { interval, range, fit } = prefs;
  const [menu, setMenu] = useState(null);
  const [full, setFull] = useState(false);
  const [labels, setLabels] = useState(true);
  const [theme, setTheme] = useState(0);
  const [built, setBuilt] = useState(0);
  const intraday = interval in INTERVAL_SECONDS;
  const studies = prefs.studies.filter((key) => key !== "vwap" || intraday);
  const studyKey = studies.join(",");
  const viewKey = `${symbol}|${interval}|${range}|${prefs.extended}`;
  const hidden = prefs.hidden || [];
  const hiddenKey = hidden.join(",");

  // At night nothing the page hears moves the night venue's bars, and the quotes are read seldom then:
  // an intraday chart that shows the night is read again every minute while one is on.
  const [nightPulse, setNightPulse] = useState(0);
  const [receiving, setReceiving] = useState(false);
  const [, showFirstBar] = useState(0);
  const [resync, setResync] = useState(0);  // read the chart again: the page missed some of what the stream told
  useEffect(() => {
    if (!intraday || !prefs.extended) return undefined;
    const timer = setInterval(() => inNight(Date.now() / 1000) && setNightPulse((value) => value + 1), 60_000);
    return () => clearInterval(timer);
  }, [intraday, prefs.extended]);
  const { data } = useAsync(
    () => api.get(`/stocks/${symbol}/chart${query({ interval, range: range || "ALL", extended: intraday && prefs.extended })}`),
    [symbol, interval, range, intraday && prefs.extended, refreshKey, nightPulse, resync]);

  const update = (patch) => setPrefs((current) => {
    const next = { ...current, ...patch };
    if (!api.history) try { localStorage.setItem("qp.chart", JSON.stringify(next)); } catch { /* private mode */ }
    return next;
  });
  const toggleStudy = (key) => update({ studies: prefs.studies.includes(key) ? prefs.studies.filter((name) => name !== key) : [...prefs.studies, key] });
  const toggleLayer = (key) => update({ hidden: hidden.includes(key) ? hidden.filter((name) => name !== key) : [...hidden, key] });
  // The marked prices that are switched on; with one day on screen, yesterday's close is one of them.
  const previous = range === "1D" && data?.prev_close ? [{ key: "previous", price: data.prev_close, tag: t("昨收"), title: t("昨天的收盘价"),
    tone: "--ink-4", style: DOTTED, quiet: true }] : [];
  const edges = band ? [["bandHigh", band.high], ["bandLow", band.low]].map(([key, price]) => (
    { key, price, tone: "--range", style: SPARSE, layer: "range", quiet: true })) : [];
  const levels = [...lines, ...edges, ...previous].filter((line) => line.price > 0 && !hidden.includes(line.layer));
  const levelKey = levels.map((line) => `${line.key}:${line.price}:${line.tone}:${line.style ?? ""}:${line.drag || ""}`).join("|");
  // The key lists the kinds of mark this chart has, shown or not.
  const present = { fills: fills.length > 0, range: Boolean(band), news: data?.news?.length > 0, advice: data?.advisories?.length > 0,
    night: intraday && prefs.extended && data?.interval === interval && (data?.bars || []).some((bar) => inNight(bar[0])) };
  const nightShown = present.night && !hidden.includes("night");
  const fillsKey = JSON.stringify(fills.map(({ at, side, shares, price }) => [at, side, shares, price]));
  for (const line of lines) if (line.layer) present[line.layer] = true;
  const keyed = LAYERS.filter(([key]) => present[key]).map((layer) => (layer[0] === "range" ? [...layer.slice(0, 4), band.text, band.note] : layer));
  const marked = useRef(0);
  marked.current = levels.length;
  const pickRange = (key, suited) => update({ range: key, interval: suited });
  const pickInterval = (key) => update({ interval: key, range: null });
  const setFit = (wanted) => update({ fit: wanted });

  // --- the newest bars as they trade -------------------------------------------------------------
  // `state.live` (set where the data is drawn) keeps what the server told with the chart and since:
  // the number of the last thing heard of this stock (`seq`), the minutes of the newest bars, the bars
  // whose every minute the page holds (`complete`: those are drawn from their minutes), and the day
  // as the broker last sent it. A bar not complete moves with the prices pushed, as before.
  const span = INTERVAL_SECONDS[interval];
  const ohlc = prefs.type === "candles" || prefs.type === "bars";
  const apply = useRef(null), drawFrom = useRef(null), settle = useRef(null);

  // Draw the bars from `from` on again, `before` being how many were drawn: the older ones in place,
  // the newer ones added, and the studies with them. A bar put in among those drawn (`among`) has
  // every series drawn again.
  drawFrom.current = (from, before, among = false) => {
    const state = view.current;
    if (!state) return;
    const { bars, series } = state;
    // Incremental updates normally bypass rendering. A stream-only view may
    // already be connected when its first print replaces the empty chart.
    if (!before && bars.length) showFirstBar((value) => value + 1);
    const newest = among ? null : bars[before - 1]?.[0];
    const point = (bar) => (ohlc ? { time: bar[0], open: bar[1], high: bar[2], low: bar[3], close: bar[4] } : { time: bar[0], value: bar[4] });
    const volume = (bar) => bar[5] == null ? { time: bar[0] } : ({ time: bar[0], value: bar[5], color: alpha(token(bar[4] >= bar[1] ? "--up" : "--down"), 0.45) });
    const shade = (bar) => ({ time: bar[0], value: inNight(bar[0]) ? 1 : 0 });
    const shaded = nightShown && intraday;
    try {
      if (among) throw new Error("drawn again");
      for (let index = from; index < bars.length; index += 1) {
        const older = newest != null && bars[index][0] < newest;
        state.main.update(point(bars[index]), older);
        series.volume?.update(volume(bars[index]), older);
        if (shaded) series.night.update(shade(bars[index]), older);
      }
    } catch {  // the library would not take it in place: the whole series again
      state.main.setData(bars.map(point));
      series.volume?.setData(bars.map(volume));
      series.night.setData(shaded ? bars.map(shade) : []);
    }
    const studied = {
      ma20: series.ma20 && sma(bars, 20), ma50: series.ma50 && sma(bars, 50), ma200: series.ma200 && sma(bars, 200),
      vwap: series.vwap && vwap(bars), ...(series.bollUpper ? (({ upper, lower }) => ({ bollUpper: upper, bollLower: lower }))(bollinger(bars)) : {}),
    };
    const lines = series.macdLine && macd(bars);
    const panes = { rsi: series.rsi && rsi(bars), ...(lines ? { macdLine: lines.line, macdSignal: lines.signal,
      macdHistogram: lines.histogram.map((item) => ({ ...item, color: alpha(token(item.value >= 0 ? "--up" : "--down"), 0.55) })) } : {}) };
    const since = bars[from]?.[0];
    for (const [key, points] of Object.entries({ ...studied, ...panes })) {
      if (!points) continue;
      if (key in studied) state.latest[key] = lastValue(points);
      if (among || (newest != null && since < newest)) { series[key].setData(points); continue; }  // an older bar changed: rare
      for (const item of points) if (item.time >= since) series[key].update(item);
    }
    if (among || bars.length !== before) drawMarks(state);
    if (!state.pointed) state.describe(bars.length - 1, state.latest);
  };

  // Put `bar` where its time belongs among `bars`: in place of the one of that time, after the newest,
  // or in between. Returns where it went and whether it was put in between, or null when unchanged.
  const place = (bars, bar) => {
    let index = bars.length - 1;
    while (index >= 0 && bars[index][0] > bar[0]) index -= 1;
    if (index >= 0 && bars[index][0] === bar[0]) {
      if (sameBar(bars[index], bar)) return null;
      bars[index] = bar;
      return { index, among: false };
    }
    bars.splice(index + 1, 0, bar);
    return { index: index + 1, among: index + 1 < bars.length - 1 };
  };

  // Minutes the stream told of, into the bars they belong to.
  const foldIn = (state, rows) => {
    const { live, bars } = state;
    const touched = new Set();
    for (const row of rows) {
      const bucket = Math.floor((row[0] - live.offset) / span) * span + live.offset;
      if (prefs.extended ? (!live.overnight && reachesNight(bucket, span)) : !overlapsSession(bucket, span)) continue;
      // A different venue's provisional print cannot revise an interval that history settled.
      if (live.provisional && bucket + span <= Date.now() / 1000) continue;
      live.minutes.set(row[0], row);
      touched.add(bucket);
    }
    let from = null, among = false;
    for (const bucket of [...touched].sort((left, right) => left - right)) {
      // Every trade of a bar begun after this page was drawn, while the stream heard every trade, reached this page.
      if (live.coveredFrom != null && live.coveredFrom <= bucket && live.loadedAt <= bucket) live.complete.add(bucket);
      if (live.provisional && live.coveredFrom != null) live.complete.add(bucket);
      if (!live.complete.has(bucket)) continue;
      const folded = foldMinutes([...live.minutes.values()].filter((row) => row[0] >= bucket && row[0] < bucket + span)
        .sort((left, right) => left[0] - right[0]), live.priceOnly);
      const placed = folded && place(bars, [bucket, ...folded]);
      if (!placed) continue;
      from = from == null ? placed.index : Math.min(from, placed.index);
      among ||= placed.among;
    }
    const kept = (Math.floor((Date.now() / 1000 - live.offset) / span) - 2) * span + live.offset;
    for (const minute of [...live.minutes.keys()]) if (minute < kept) live.minutes.delete(minute);
    for (const bucket of [...live.complete]) if (bucket < kept) live.complete.delete(bucket);
    return from == null ? null : { from, among };
  };

  // The day as the broker sent it: the day's open, its range and its volume; the close stays the last price.
  const dayIn = (state, day) => {
    const { live, bars } = state;
    const [date, open, high, low, close, volume] = day;
    const last = bars.length - 1;
    if (last < 0) return null;
    if (interval === "1d") {
      let index = last;
      while (index > last - 3 && index >= 0 && bars[index][0] > date) index -= 1;
      if (index >= 0 && bars[index][0] === date) {
        const bar = bars[index], next = [date, open, Math.max(bar[2], high), Math.min(bar[3], low), bar[4], volume];
        if (sameBar(bar, next)) return null;
        bars[index] = next;
        return { from: index, among: false };
      }
      if (date <= bars[last][0]) return null;
      bars.push([date, open, high, low, close, volume]);
      return { from: last + 1, among: false };
    }
    if (interval !== "1w" || monday(String(bars[last][0])) !== monday(date)) return null;
    const counted = live.dayKey === date ? live.dayVolume ?? 0 : 0;
    [live.dayKey, live.dayVolume] = [date, volume];
    const bar = bars[last], next = [bar[0], bar[1], Math.max(bar[2], high), Math.min(bar[3], low), bar[4], bar[5] + volume - counted];
    if (sameBar(bar, next)) return null;
    bars[last] = next;
    return { from: last, among: false };
  };

  // One thing the stream told of this stock, in the order told; one missing means reading the chart
  // again (not more often than every few seconds). Caught up from what the page kept, a missing one
  // ends the catching up: the chart just read is as new as the page can have it.
  const resynced = useRef(0);
  apply.current = (entry, replaying = false) => {
    const state = view.current, live = state?.live;
    if (!live || live.stale || !data || data.interval !== interval) return true;
    const another = entry.e !== live.epoch;  // the service began its telling afresh (it restarted, or the source changed)
    if (!another && entry.n <= live.seq) return true;
    if (another || entry.n > live.seq + 1) {
      if (replaying) return false;
      live.stale = true;
      setTimeout(() => {
        resynced.current = Date.now();
        setResync((value) => value + 1);
      }, Math.max(0, resynced.current + 5000 - Date.now()));
      return false;
    }
    live.seq = entry.n;
    if ((entry.s ?? null) !== live.coveredFrom) {
      // The stream heard this stock afresh: a bar begun before then may have lost trades in between, and
      // is drawn from its minutes no more; its time over, it is set beside the source's.
      live.coveredFrom = entry.s ?? null;
      setReceiving(live.coveredFrom != null);
      if (live.provisional) {
        live.minutes.clear();
        // A disconnected provisional bar may have lost trades. Restore the selected
        // history or the empty chart even if the next connection stays silent.
        if (live.coveredFrom == null && !replaying) setResync((value) => value + 1);
      }
      for (const bucket of [...live.complete]) if (live.coveredFrom == null || bucket < live.coveredFrom) live.complete.delete(bucket);
    }
    const before = state.bars.length;
    const changed = intraday ? (entry.m ? foldIn(state, entry.m) : null) : entry.d && live.allowDay ? dayIn(state, entry.d) : null;
    if (changed) drawFrom.current(changed.from, before, changed.among);
    return true;
  };

  // The source's newest bars, read again once a bar's time was over: each that is over replaces the one
  // drawn where they differ; the one under way is the stream's where the page draws it from its minutes.
  settle.current = (tail) => {
    const state = view.current, live = state?.live;
    if (!live || !data || data.interval !== interval || tail.interval !== interval) return;
    const { bars } = state, before = bars.length, told = tail.live || {};
    if (live.stale || told.epoch !== live.epoch) return;
    const behind = told.n != null && told.n < live.seq;
    let from = null, among = false;
    for (const bar of tail.bars) {
      const underWay = told.bucket != null && bar[0] >= told.bucket;
      if (underWay && (behind || live.complete.has(bar[0]))) continue;
      const had = bars.some((drawn) => drawn[0] === bar[0]);
      const placed = place(bars, [...bar]);
      if (!placed) continue;
      // How many bars the source had otherwise than drawn, for whoever checks the page.
      if (had && !underWay && stage.current) stage.current.dataset.corrected = String((live.corrected += 1));
      from = from == null ? placed.index : Math.min(from, placed.index);
      among ||= placed.among;
    }
    // The stream hears this stock again: from now on the bar under way is drawn from its minutes.
    if (!behind && told.covered != null && told.bucket != null && !live.complete.has(told.bucket)) {
      for (const row of told.minutes || []) if (!live.minutes.has(row[0])) live.minutes.set(row[0], row);
      live.complete.add(told.bucket);
      live.coveredFrom = told.covered;
      setReceiving(true);
    }
    if (from != null) drawFrom.current(from, before, among);
  };

  useEffect(() => {
    const repaint = () => setTheme((value) => value + 1);
    const onKey = (event) => {
      if (event.key !== "Escape") return;
      setFull(false);
      setMenu(null);
      setCard(null);
      setOffer(null);
      const dragged = view.current?.dragging;
      if (dragged?.spec.drag === "drop") {  // given up before it was let go: back where it was
        dragged.handle.applyOptions({ price: dragged.from });
        dragged.spec = { ...dragged.spec, price: dragged.from };
        view.current.dragging = null;
        view.current.chart.applyOptions({ handleScroll: true, handleScale: true });
      }
      if (measure.current) measure.current.hidden = true;
    };
    const onClick = (event) => {
      if (!event.target.closest?.(".tv-pop")) setMenu(null);
      if (!event.target.closest?.(".tv-card, .tv-tag, .tv-plus")) { setCard(null); setOffer(null); }
      if (!event.target.closest?.(".tv-key")) setTold(null);
    };
    window.addEventListener("qp:theme", repaint);
    window.addEventListener("keydown", onKey);
    document.addEventListener("click", onClick);
    return () => {
      window.removeEventListener("qp:theme", repaint);
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("click", onClick);
    };
  }, []);

  // Build the chart and its series. Anything that changes which series exist rebuilds it;
  // the visible range is carried across so a study toggle does not move the view.
  useEffect(() => {
    const lib = window.LightweightCharts;
    const up = token("--up"), down = token("--down"), ink = token("--ink-2");
    const chart = lib.createChart(host.current, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: token("--ink-3"), fontSize: 11, fontFamily: token("--font"),
        panes: { separatorColor: token("--line"), separatorHoverColor: token("--line-2"), enableResize: true } },
      grid: { vertLines: { color: alpha(token("--line"), 0.5) }, horzLines: { color: token("--line") } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.12, bottom: studies.includes("volume") ? 0.22 : 0.06 } },
      timeScale: { borderColor: token("--line-2"), rightOffset: 4, timeVisible: true, secondsVisible: false,
        tickMarkFormatter: (time, kind) => (typeof time === "number" ? TICK_FORMATS[kind].format(new Date(time * 1000)) : null) },
      crosshair: { mode: 0,
        vertLine: { color: token("--line-2"), labelBackgroundColor: token("--ink-2") },
        horzLine: { color: token("--line-2"), labelBackgroundColor: token("--ink-2") } },
      localization: { locale: LOCALE, dateFormat: "yyyy-MM-dd", timeFormatter: timeLabel },
    });
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    // The night session's shade: a stepped area on a scale of its own, at the top of it over the
    // night's bars (filled down to the foot of the pane) and at its foot over the others, drawn
    // before the price so that it sits under it, and read off no axis.
    const shade = alpha(token("--night"), 0.14);
    const night = chart.addSeries(lib.AreaSeries, { ...quiet, priceScaleId: "night", lineVisible: false, lineColor: "transparent",
      lineType: lib.LineType.WithSteps, topColor: shade, bottomColor: shade, priceFormat: { type: "volume" },
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 1 } }) });
    chart.priceScale("night").applyOptions({ visible: false, scaleMargins: { top: 0, bottom: 0 } });
    // Rising candles are hollow and falling ones solid, so direction never depends on hue alone.
    const main = prefs.type === "candles" ? chart.addSeries(lib.CandlestickSeries, {
        upColor: token("--surface"), borderUpColor: up, wickUpColor: up, downColor: down, borderDownColor: down, wickDownColor: down })
      : prefs.type === "bars" ? chart.addSeries(lib.BarSeries, { upColor: up, downColor: down, thinBars: false })
      : prefs.type === "line" ? chart.addSeries(lib.LineSeries, { color: token("--accent-mark"), lineWidth: 2 })
      : chart.addSeries(lib.AreaSeries, { lineColor: token("--accent-mark"), lineWidth: 2,
          topColor: alpha(token("--accent-mark"), 0.28), bottomColor: alpha(token("--accent-mark"), 0.02) });
    const series = { night };
    const overlay = (key, label, color, style = SOLID, lineWidth = 2) => {
      series[key] = chart.addSeries(lib.LineSeries, { ...quiet, color, lineStyle: style, lineWidth });
      return [key, label, color, style !== SOLID];
    };
    // Studies are context: neutral inks and one accent, never the direction colours.
    const shown = [];
    if (studies.includes("ma20")) shown.push(overlay("ma20", "MA20", token("--accent-mark")));
    if (studies.includes("ma50")) shown.push(overlay("ma50", "MA50", ink));
    if (studies.includes("ma200")) shown.push(overlay("ma200", "MA200", token("--ink-4"), SOLID, 1));
    if (studies.includes("boll")) {
      shown.push(overlay("bollUpper", t("布林上轨"), token("--ink-3"), DOTTED, 1));
      shown.push(overlay("bollLower", t("布林下轨"), token("--ink-3"), DOTTED, 1));
    }
    if (studies.includes("vwap")) shown.push(overlay("vwap", "VWAP", token("--accent-mark"), LONG_DASHED));
    if (studies.includes("volume")) {
      series.volume = chart.addSeries(lib.HistogramSeries, { ...quiet, priceScaleId: "volume", priceFormat: { type: "volume" } });
      chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    }
    let pane = 0;
    if (studies.includes("rsi")) {
      pane += 1;
      series.rsi = chart.addSeries(lib.LineSeries, { ...quiet, lastValueVisible: true, color: token("--accent-mark"), lineWidth: 2,
        priceFormat: { type: "price", precision: 0, minMove: 1 } }, pane);
      for (const level of [70, 30]) series.rsi.createPriceLine({ price: level, color: token("--line-2"), lineWidth: 1, lineStyle: DASHED,
        axisLabelVisible: false, title: "" });
    }
    if (studies.includes("macd")) {
      pane += 1;
      series.macdHistogram = chart.addSeries(lib.HistogramSeries, { ...quiet }, pane);
      series.macdLine = chart.addSeries(lib.LineSeries, { ...quiet, color: token("--accent-mark"), lineWidth: 2 }, pane);
      series.macdSignal = chart.addSeries(lib.LineSeries, { ...quiet, color: ink, lineWidth: 1 }, pane);
    }
    chart.panes().slice(1).forEach((sub) => sub.setStretchFactor(0.28));
    chart.priceScale("right").applyOptions({ mode: prefs.log ? 1 : 0 });
    const markers = lib.createSeriesMarkers(main, []);

    const state = { chart, main, series, markers, shown, bars: [], latest: {}, lines: new Map(), dragging: null, measuring: null };
    view.current = state;

    state.describe = (index, values) => {
      const bar = state.bars[index];
      legend.current(bar ? { time: bar[0], open: bar[1], high: bar[2], low: bar[3], close: bar[4], volume: bar[5],
        previous: state.bars[index - 1]?.[4], studies: values, traded: state.traded?.get(index) } : null);
    };
    chart.subscribeCrosshairMove((param) => {
      const index = param.logical == null ? -1 : Math.round(param.logical);
      state.pointed = Boolean(state.bars[index]);
      // The plus rides the crosshair along the price axis, and stays put while the pointer is on it.
      const pane = param.paneIndex ?? (state.pointerY > chart.panes()[0].getHeight() ? 1 : 0);
      const at = param.point && pane === 0 ? param.point.y : null;
      const value = at == null ? null : main.coordinateToPrice(at);
      const button = plus.current;
      if (button && !state.dragging && !(at == null && button.matches(":hover"))) {
        button.hidden = !(value > 0) || !offers.current;
        if (value > 0) { button.style.transform = `translateY(${Math.round(at - 13)}px)`; button.dataset.price = String(cents(value)); }
      }
      if (!state.pointed) return state.describe(state.bars.length - 1, state.latest);
      state.describe(index, Object.fromEntries(shown.map(([key]) => [key, param.seriesData.get(series[key])?.value])));
    });
    chart.subscribeClick((param) => {
      if (!param.time || !onPickDay || state.measuring || opened.current) return;  // a click that closes a card picks nothing
      onPickDay(dayOf(param.time));
    });

    // Dragging an order line, and measuring with Shift held, both take over the pointer from the chart.
    const box = stage.current;
    const offset = (event) => { const rect = box.getBoundingClientRect(); return [event.clientX - rect.left, event.clientY - rect.top]; };
    const grabbed = (y) => [...state.lines.values()].find((line) => {
      const at = line.spec.drag ? main.priceToCoordinate(line.spec.price) : null;
      return at != null && Math.abs(at - y) <= DRAG_REACH;
    });
    const freeze = (frozen) => chart.applyOptions({ handleScroll: !frozen, handleScale: !frozen });
    const drawMeasure = (from, to) => {
      const element = measure.current;
      const first = main.coordinateToPrice(from[1]), last = main.coordinateToPrice(to[1]);
      const scale = chart.timeScale();
      const count = Math.abs(Math.round(scale.coordinateToLogical(to[0]) ?? 0) - Math.round(scale.coordinateToLogical(from[0]) ?? 0));
      if (first == null || last == null) return;
      Object.assign(element.style, { left: `${Math.min(from[0], to[0])}px`, top: `${Math.min(from[1], to[1])}px`,
        width: `${Math.abs(to[0] - from[0])}px`, height: `${Math.abs(to[1] - from[1])}px` });
      const moved = `${last >= first ? "+" : "−"}${Math.abs(last - first).toFixed(2)}`;
      element.firstChild.textContent = t`${moved}（${pct((last / first - 1) * 100)}）· ${count} 根 K 线`;
      element.hidden = false;
    };
    const onDown = (event) => {
      const [x, y] = offset(event);
      if (event.target.closest?.(".tv-card, .tv-plus, .tv-more, .tv-tag .x")) return;  // these are for clicking
      const tag = event.target.closest?.(".tv-tag");
      const held = tag ? state.lines.get(tag.dataset.key) : null;
      if (tag && !held?.spec.drag) return;  // a tag that cannot be dragged is there to be clicked
      const line = event.shiftKey ? null : held || grabbed(y);
      if (!line && !event.shiftKey) { measure.current.hidden = true; state.measuring = null; return; }
      if (line) {
        // Taken by its tag, a line keeps its distance from the pointer instead of jumping to it. It only
        // counts as a drag once the pointer has moved: a tag pressed and released in place is a click.
        state.pressed = { line, y, reach: (main.priceToCoordinate(line.spec.price) ?? y) - y };
        if (!tag) { event.stopPropagation(); event.preventDefault(); }
        return;
      }
      event.stopPropagation();
      event.preventDefault();
      state.measuring = { from: [x, y], active: true };
      freeze(true);
      box.setPointerCapture(event.pointerId);
    };
    const onMove = (event) => {
      const [x, y] = offset(event);
      state.pointerY = y;
      if (state.pressed && !state.dragging && Math.abs(y - state.pressed.y) > 3) {
        const { line, reach } = state.pressed;
        Object.assign(state, { dragging: line, reach, pressed: null });
        line.from = line.spec.price;
        if (plus.current) plus.current.hidden = true;
        freeze(true);
        box.setPointerCapture(event.pointerId);
      }
      if (state.dragging) {
        const value = main.coordinateToPrice(y + state.reach);
        if (value == null || value <= 0) return;
        state.dragging.spec = { ...state.dragging.spec, price: cents(value) };
        state.dragging.handle.applyOptions({ price: state.dragging.spec.price });
        if (state.dragging.spec.drag === "live") state.dragging.spec.move?.(state.dragging.spec.price);
      } else if (state.measuring?.active) drawMeasure(state.measuring.from, [x, y]);
      else box.classList.toggle("near-line", Boolean(grabbed(y)) && !event.target.closest?.(".tv-tag, .tv-more, .tv-card, .tv-plus"));
    };
    const onUp = (event) => {
      state.pressed = null;
      if (!state.dragging && !state.measuring?.active) return;
      const dropped = state.dragging;
      state.dragging = null;
      if (state.measuring) state.measuring.active = false;
      freeze(false);
      box.releasePointerCapture(event.pointerId);
      if (dropped) {  // the click that ends a drag is not a click on the tag
        state.swallow = true;
        setTimeout(() => { state.swallow = false; }, 0);
      }
      if (dropped?.spec.drag === "drop") {
        // An order at the broker has not moved because its line was: the line goes back, and the change is asked for.
        const price = dropped.spec.price;
        dropped.spec = { ...dropped.spec, price: dropped.from };
        dropped.handle.applyOptions({ price: dropped.from });
        if (price !== dropped.from) dropped.spec.move?.(price);
      }
    };
    box.addEventListener("pointerdown", onDown, true);
    box.addEventListener("pointermove", onMove, true);
    box.addEventListener("pointerup", onUp, true);
    setBuilt((value) => value + 1);
    return () => {
      keep.current.range = chart.timeScale().getVisibleLogicalRange();
      box.removeEventListener("pointerdown", onDown, true);
      box.removeEventListener("pointermove", onMove, true);
      box.removeEventListener("pointerup", onUp, true);
      chart.remove();
      view.current = null;
    };
  }, [theme, prefs.type, studyKey]);

  useEffect(() => { view.current?.chart.priceScale("right").applyOptions({ mode: prefs.log ? 1 : 0 }); }, [prefs.log, built]);

  // A delayed history source can receive a bar after the broker reported its fills.
  const drawMarks = (state) => {
    const times = state.bars.map((bar) => bar[0]);
    const pinned = new Map();
    for (const item of hidden.includes("news") ? [] : data.news) {
      const index = barIndex(times, interval, item.at);
      if (index < 0) continue;
      const slot = pinned.get(index) || pinned.set(index, { count: 0, importance: 0, sentiment: 0 }).get(index);
      slot.count += 1;
      slot.importance = Math.max(slot.importance, item.importance);
      slot.sentiment += item.sentiment || 0;
    }
    const marks = [...pinned].map(([index, slot]) => {
      const mood = slot.sentiment / slot.count;
      const sign = mood >= 20 ? 1 : mood <= -20 ? -1 : 0;
      return { time: times[index], shape: "circle", size: slot.importance >= 75 ? 1.4 : 1, position: sign < 0 ? "aboveBar" : "belowBar",
        color: token(sign > 0 ? "--up" : sign < 0 ? "--down" : "--neutral"), text: slot.count > 1 ? String(slot.count) : "" };
    });
    const advised = new Map();  // several advisories on one bar show as the latest of them
    for (const item of hidden.includes("advice") ? [] : data.advisories) {
      const index = barIndex(times, interval, item.at);
      if (index >= 0) advised.set(index, item.stance);
    }
    let stood = null;  // a square marks every advisory; words only where the stance changed, and on the latest
    [...advised].sort((left, right) => left[0] - right[0]).forEach(([index, stance], order, all) => {
      marks.push({ time: times[index], shape: "square", position: "aboveBar", color: token(stance === stood ? "--ink-4" : "--ink"),
        size: stance === stood ? 0.7 : 1, text: stance !== stood || order === all.length - 1 ? meta.stances[stance] : "" });
      stood = stance;
    });
    // What the reader traded: one arrow a bar for the buys and one for the sales, its tip at the average price.
    const traded = new Map();
    for (const fill of hidden.includes("fills") || !times.length ? [] : fills) {
      const index = fillIndex(times, interval, fill.at);
      if (index < 0) continue;
      const sides = traded.get(index) || traded.set(index, []).get(index);
      const side = sides.find((trade) => trade.side === fill.side) || sides[sides.push({ side: fill.side, shares: 0, paid: 0, count: 0 }) - 1];
      side.shares += fill.shares;
      side.paid += fill.shares * fill.price;
      side.count += 1;
    }
    for (const [index, sides] of traded) {
      for (const trade of sides) {
        trade.price = trade.paid / trade.shares;
        const buying = trade.side === "buy";
        marks.push({ time: times[index], shape: buying ? "arrowUp" : "arrowDown", position: buying ? "atPriceBottom" : "atPriceTop",
          price: trade.price, color: token(buying ? "--accent-mark" : "--ink"), size: 1.6 });
      }
    }
    state.traded = traded;
    state.markers.setMarkers(marks.sort((left, right) => (left.time < right.time ? -1 : left.time > right.time ? 1 : 0)));
    return times;
  };

  // Data: bars, studies and markers. The view only moves when the symbol, interval or range changed.
  useEffect(() => {
    const state = view.current;
    if (!state || !data || data.interval !== interval) return;
    const bars = data.bars;
    const { series } = state;
    state.bars = bars;
    const ohlc = prefs.type === "candles" || prefs.type === "bars";
    state.main.setData(bars.map(([time, open, high, low, close]) => (ohlc ? { time, open, high, low, close } : { time, value: close })));
    const computed = {
      ma20: series.ma20 && sma(bars, 20), ma50: series.ma50 && sma(bars, 50), ma200: series.ma200 && sma(bars, 200),
      vwap: series.vwap && vwap(bars), ...(series.bollUpper ? (({ upper, lower }) => ({ bollUpper: upper, bollLower: lower }))(bollinger(bars)) : {}),
    };
    state.latest = {};
    for (const [key, points] of Object.entries(computed)) {
      if (!points) continue;
      series[key].setData(points);
      state.latest[key] = lastValue(points);
    }
    series.volume?.setData(bars.map(([time, open, , , close, value]) => value == null ? { time } : ({ time, value, color: alpha(token(close >= open ? "--up" : "--down"), 0.45) })));
    series.night.setData(nightShown ? bars.map(([time]) => ({ time, value: inNight(time) ? 1 : 0 })) : []);
    series.rsi?.setData(rsi(bars));
    if (series.macdLine) {
      const lines = macd(bars);
      series.macdLine.setData(lines.line);
      series.macdSignal.setData(lines.signal);
      series.macdHistogram.setData(lines.histogram.map((point) => ({ ...point, color: alpha(token(point.value >= 0 ? "--up" : "--down"), 0.55) })));
    }

    const times = drawMarks(state);

    const scale = state.chart.timeScale();
    if (keep.current.key !== viewKey) {
      keep.current = { key: viewKey, range: null };
      if (measure.current) measure.current.hidden = true;
      if (!bars.length) { /* nothing to frame */ }
      else {  // framed by bar index, so the newest bar keeps some air on its right
        const first = range && data.visible_from != null ? Math.max(times.indexOf(data.visible_from), 0) : Math.max(0, bars.length - BARS_SHOWN);
        const count = bars.length - first, plot = host.current.clientWidth - 64;
        const room = TAG_GUTTER[plot < 560 ? 0 : 1];
        const gutter = marked.current ? (count * room) / Math.max(plot - room, 200) : 0;  // in bars
        scale.setVisibleLogicalRange({ from: first - 0.5, to: bars.length - 1 + Math.max(4, count * 0.05, gutter) });
      }
    } else if (keep.current.range) {
      scale.setVisibleLogicalRange(keep.current.range);
      keep.current.range = null;
    }
    state.describe(bars.length - 1, state.latest);

    // What the stream told with these bars, and whatever it told since they were read.
    const told = data.live || {};
    setReceiving(Boolean(told.streaming));
    const newest = bars[bars.length - 1]?.[0];
    state.live = {
      epoch: told.epoch ?? null, seq: told.n ?? 0, coveredFrom: told.covered ?? null, loadedAt: told.as_of ?? Date.now() / 1000,
      stale: false, corrected: 0,
      provisional: told.provisional, priceOnly: told.price_only, overnight: told.overnight, allowDay: told.allow_day,
      // Bars begin on the minutes the source's own begin on: a source may count hours from the half hour.
      offset: intraday && typeof newest === "number" ? ((newest % span) + span) % span : 0,
      minutes: new Map((told.minutes || []).map((row) => [row[0], row])),
      complete: new Set(told.covered != null && told.bucket != null ? [told.bucket] : []),
      dayKey: told.counted?.[0] ?? null, dayVolume: told.counted?.[1] ?? null,
    };
    for (const entry of toldSince(symbol, state.live.seq, state.live.epoch)) if (!apply.current(entry, true)) break;
  }, [data, built, hiddenKey, fillsKey]);

  // What the stream tells of this stock's newest bars, as it tells it.
  useEffect(() => {
    const heard = ({ detail }) => detail?.[symbol] && apply.current(detail[symbol]);
    const again = () => setResync((value) => value + 1);  // the server's events were interrupted: some may be lost
    const switched = () => {
      if (view.current?.live) view.current.live.stale = true;
      setReceiving(false);
      again();
    };
    window.addEventListener("qp:bars", heard);
    window.addEventListener("qp:chart_source", switched);
    window.addEventListener("qp:reconnected", again);
    return () => {
      window.removeEventListener("qp:bars", heard);
      window.removeEventListener("qp:chart_source", switched);
      window.removeEventListener("qp:reconnected", again);
    };
  }, [symbol]);

  // When a bar's time is over, a moment later: unless the broker's own minutes settled every one of it,
  // the source's bars are read again and set beside the ones drawn. A source that streams nothing gets
  // its next bar this way, on time.
  useEffect(() => {
    if (!intraday || !data || data.interval !== interval) return undefined;
    let timer = 0, gone = false, behind = false, checked = 0;
    const check = (boundary) => {
      const live = view.current?.live, closed = boundary - span;
      if (!live || live.stale || data.live?.source === null || !tradable(closed, span, prefs.extended)
          || (prefs.extended && reachesNight(closed, span))) return;
      const settled = live.complete.has(closed) && [...live.minutes.values()].every((row) => row[0] < closed || row[0] >= boundary
        || row[1] == null || !row[5] || row[6] === FINAL);
      if (settled && !live.provisional && !behind) return;
      // A delayed source may never have a candle in the two most recent intervals.
      // Ask for its latest available tail instead (still capped by the server).
      const since = behind ? 0 : closed - span;
      api.get(`/stocks/${symbol}/chart/tail${query({ interval, extended: prefs.extended, since, closed_by: boundary })}`)
        .then((tail) => {
          if (gone || checked > boundary || tail.live?.epoch !== live.epoch) return;
          checked = boundary;
          behind = !tail.bars.some(([start]) => start === closed);
          settle.current(tail);
        }, () => { if (checked < boundary) behind = true; });
    };
    const schedule = () => {
      const offset = view.current?.live?.offset ?? 0, now = Date.now() / 1000;
      const boundary = (Math.floor((now - offset) / span) + 1) * span + offset;
      timer = setTimeout(() => { check(boundary); schedule(); }, (boundary - now + SETTLE_SECONDS) * 1000);
    };
    schedule();
    return () => { gone = true; clearTimeout(timer); };
  }, [symbol, interval, data, built, prefs.extended]);

  // A pushed price moves the newest bar at once, without the chart being loaded again.
  useEffect(() => {
    const state = view.current;
    if (!state || !tick || !data?.live?.allow_tick || state.live?.stale || data.interval !== interval || !state.bars.length) return;
    const bars = state.bars, last = bars[bars.length - 1];
    let time = last[0];
    if (intraday) {
      const second = tick.at / 1000, offset = state.live?.offset ?? 0;
      // A bar drawn from its minutes moves with them: a pushed price may be an odd lot, which the broker's bar leaves out.
      if (state.live?.complete.has(Math.floor((second - offset) / span) * span + offset)) return;
      if (second < last[0]) return;
      if (second >= last[0] + span) {  // the bar it belongs to has not been loaded: start it, where that is ours to do
        if (span > 1800 || !(prefs.extended || inSession(tick.at))) return;
        time = Math.floor(second / span) * span;
      }
    } else if (interval === "1w" || interval === "1mo") {
      const day = ISO_DAY.format(new Date(tick.at + 4 * 3600 * 1000));  // a night's price is the coming day's
      if (interval === "1w" ? monday(day) !== monday(String(last[0])) : day.slice(0, 7) !== String(last[0]).slice(0, 7)) return;
    } else if (interval === "1d") {
      // A price made in the night session (from 20:00 in New York) is the coming day's: four hours
      // on, the day it is filed under is that one, and Sunday evening's is Monday's.
      const day = ISO_DAY.format(new Date(tick.at + 4 * 3600 * 1000));
      if (day < last[0]) return;
      if (day > last[0]) time = day;
    }
    const bar = time === last[0] ? last : bars[bars.push([time, tick.price, tick.price, tick.price, tick.price, 0]) - 1];
    [bar[2], bar[3], bar[4]] = [Math.max(bar[2], tick.price), Math.min(bar[3], tick.price), tick.price];
    state.main.update(ohlc ? { time, open: bar[1], high: bar[2], low: bar[3], close: bar[4] } : { time, value: bar[4] });
    if (!state.pointed) state.describe(bars.length - 1, state.latest);
  }, [tick?.price, tick?.at, built]);

  // Price lines are updated in place, so a line being dragged is never torn down under the pointer.
  // A line carries no words: its price is on the axis, in its own colour, and its tag names it.
  useEffect(() => {
    const state = view.current;
    if (!state) return;
    const wanted = new Map(levels.map((line) => [line.key, line]));
    for (const [key, line] of state.lines) {
      if (wanted.has(key)) continue;
      state.main.removePriceLine(line.handle);
      state.lines.delete(key);
    }
    for (const [key, spec] of wanted) {
      const options = { price: spec.price, title: "", color: alpha(token(spec.tone), spec.quiet ? 0.7 : 0.9), lineWidth: spec.drag === "live" ? 2 : 1,
        lineStyle: spec.style ?? DASHED, axisLabelVisible: true, axisLabelColor: token(spec.tone), axisLabelTextColor: token("--surface") };
      const existing = state.lines.get(key);
      if (existing) { existing.spec = spec; existing.handle.applyOptions(options); }
      else state.lines.set(key, { spec, handle: state.main.createPriceLine(options) });
    }
    // Asked to, the price scale reaches out to every marked price instead of only the bars on screen.
    state.main.applyOptions({ autoscaleInfoProvider: !fit ? undefined : (bars) => {
      const seen = bars(), prices = [...state.lines.values()].map((line) => line.spec.price);
      return !seen || !prices.length ? seen : { ...seen, priceRange: {
        minValue: Math.min(seen.priceRange.minValue, ...prices), maxValue: Math.max(seen.priceRange.maxValue, ...prices) } };
    } });
  }, [levelKey, built, fit]);

  // The tags follow their lines as the chart is scrolled, zoomed or resized: placed every frame, redrawn only on a change.
  useEffect(() => {
    const narrow = matchMedia("(max-width: 760px)");
    let frame = 0, drawn = "";
    const place = () => {
      frame = requestAnimationFrame(place);
      const state = view.current, box = tags.current;
      if (!state || !box) return;
      const height = state.chart.panes()[0].getHeight(), axis = state.chart.priceScale("right").width();
      const found = [...box.querySelectorAll(".tv-tag")].map((element) => {
        const line = state.lines.get(element.dataset.key);
        return { element, key: element.dataset.key, y: line ? state.main.priceToCoordinate(line.spec.price) : null };
      });
      const inside = found.filter((item) => item.y != null && item.y >= 0 && item.y <= height).sort((left, right) => left.y - right.y);
      const above = found.filter((item) => item.y != null && item.y < 0), below = found.filter((item) => item.y != null && item.y > height);
      const slot = Math.min(narrow.matches ? 41 : 31, Math.floor(height / Math.max(1, inside.length)));
      const tagHeight = Math.max(26, slot - 3);
      const at = arrange(inside.map((item) => item.y), height, tagHeight + 3);
      // The range the options market expects is about the days ahead, so its strip stands after the newest bar.
      const scale = state.chart.timeScale();
      const newest = state.bars.length ? scale.logicalToCoordinate(state.bars.length - 1) : null;
      const [top, bottom] = ["bandHigh", "bandLow"].map((key) => (state.lines.has(key) ? state.main.priceToCoordinate(state.lines.get(key).spec.price) : null));
      const strip = newest == null || top == null || bottom == null ? null
        : [Math.round(newest + scale.options().barSpacing / 2 + 3), Math.round(Math.max(top, 0)), Math.round(Math.min(bottom, height))];
      const picture = `${tagHeight}|${axis}|${height}|${box.clientWidth}|${above.length}|${below.length}|${strip}|`
        + inside.map((item, index) => `${item.key}:${Math.round(item.y)}:${Math.round(at[index])}:${item.element.offsetWidth}`).join(",");
      if (picture === drawn) return;
      drawn = picture;
      Object.assign(box.style, { right: `${axis}px`, height: `${height}px` });
      box.style.setProperty("--tag-height", `${tagHeight}px`);
      found.forEach((item) => { item.element.hidden = !inside.includes(item); });
      const width = box.clientWidth;
      const leaders = inside.map((item, index) => {
        item.element.style.transform = `translateY(${Math.round(at[index] - tagHeight / 2)}px)`;
        const edge = item.element.offsetLeft;
        // A tag pushed off its own price is tied back to it.
        return Math.abs(at[index] - item.y) < 4 ? "" : `<path d="M${edge - 22} ${item.y} L${edge} ${at[index]}" style="stroke: ${item.element.style.getPropertyValue("--tone")}" />`;
      });
      box.querySelector("svg").innerHTML = leaders.join("");
      const hatch = box.querySelector(".tv-band");
      hatch.hidden = !strip || strip[2] - strip[1] < 2 || width - strip[0] < 6;
      if (strip) Object.assign(hatch.style, { left: `${strip[0]}px`, top: `${strip[1]}px`, height: `${strip[2] - strip[1]}px` });
      for (const [name, out] of [[".tv-more.up", above], [".tv-more.down", below]]) {
        const more = box.querySelector(name);
        more.hidden = !out.length;
        const names = out.map((item) => item.element.textContent.trim()).join(t("、"));
        more.textContent = `${name.endsWith("up") ? "↑" : "↓"} ${out.length}`;
        more.title = name.endsWith("up") ? t`画面上方还有：${names}。点一下把价位都放进画面` : t`画面下方还有：${names}。点一下把价位都放进画面`;
      }
    };
    frame = requestAnimationFrame(place);
    return () => cancelAnimationFrame(frame);
  }, [built]);

  // A card opens beside what was clicked, on the side of the chart that has room for it.
  const beside = (element) => {
    const box = stage.current.getBoundingClientRect(), anchor = element.getBoundingClientRect();
    const y = anchor.top + anchor.height / 2 - box.top;
    const right = Math.max(6, Math.min(box.right - anchor.left + 8, box.width - CARD_WIDTH - 6));
    return `right: ${Math.round(right)}px; ${y < box.height / 2 ? `top: ${Math.max(6, Math.round(y - 18))}px` : `bottom: ${Math.max(6, Math.round(box.height - y - 18))}px`}`;
  };
  const openCard = (key, element) => {
    if (view.current?.swallow) return;
    setOffer(null);
    setCard(card?.key === key ? null : { key, place: beside(element) });
  };
  const openOffer = () => {
    setCard(null);
    setOffer({ price: Number(plus.current.dataset.price), place: beside(plus.current) });
  };
  const shown = card && levels.find((line) => line.key === card.key);
  // Keep a full pointer target for each price even with indicator panes open.
  const tagged = levels.filter((line) => line.tag);
  const panes = studies.filter((key) => key === "rsi" || key === "macd").length;
  const height = Math.ceil(tagged.length * 29 * (1 + 0.28 * panes)) + 32;
  const label = INTERVALS.find(([key]) => key === interval)[1];
  const toolbarButton = (key, text, on, onClick, title) => html`<button type="button" key=${key} title=${title}
    class=${`tv-btn ${on ? "on" : ""}`} onClick=${onClick}>${text}</button>`;
  return html`<div class=${`tv ${full ? "full" : ""}`}>
    <div class="tv-bar">
      ${INTERVALS.map(([key, text]) => toolbarButton(key, text, key === interval, () => pickInterval(key)))}
      <span class="sep"></span>
      <div class="tv-pop">
        ${toolbarButton("type", html`<${Icon} name="chart" size=${14} />${TYPES.find(([key]) => key === prefs.type)[1]}`, menu === "type",
          () => setMenu(menu === "type" ? null : "type"))}
        ${menu === "type" && html`<div class="tv-menu">${TYPES.map(([key, text]) => html`
          <button type="button" key=${key} class=${key === prefs.type ? "on" : ""} onClick=${() => { update({ type: key }); setMenu(null); }}>${text}</button>`)}</div>`}
      </div>
      <div class="tv-pop">
        ${toolbarButton("studies", html`<${Icon} name="layers" size=${14} />${t("指标", "studies")}`, menu === "studies", () => setMenu(menu === "studies" ? null : "studies"))}
        ${menu === "studies" && html`<div class="tv-menu">${STUDIES.map(([key, text]) => html`
          <label key=${key}><input type="checkbox" checked=${prefs.studies.includes(key)} onChange=${() => toggleStudy(key)} />${text}</label>`)}</div>`}
      </div>
      <span class="grow"></span>
      ${intraday && toolbarButton("extended", t("盘前盘后·夜盘"), prefs.extended, () => update({ extended: !prefs.extended }), t("显示常规时段以外的交易：盘前、盘后和夜盘，夜盘时段加底色"))}
      ${toolbarButton("log", t("对数"), prefs.log, () => update({ log: !prefs.log }), t("对数坐标"))}
      ${toolbarButton("full", full ? t("退出全屏") : t("全屏"), full, () => setFull(!full), t("Esc 退出"))}
    </div>
    ${(data?.live?.source || (intraday && data?.live?.stream)) && html`<div class="tv-sources small muted">
      ${data.live.source ? html`<span>K 线 · ${data.live.source}</span>` : html`<span>未启用历史分时线，仅显示已收到的推送。</span>`}
      ${intraday && data.live.stream && html`<span>推送 · ${data.live.stream}</span>`}
      ${intraday && receiving && data.live.source && data.live.provisional && html`<span>临时 K 线只含接通后收到的推送，历史源发布后校对。</span>`}
      ${intraday && receiving && data.live.price_only && html`<span>推送仅含价格，不提供成交量。</span>`}
    </div>`}
    ${data?.error && html`<div class="small muted">${data.error}</div>`}
    <${Legend} api=${legend} symbol=${symbol} intervalLabel=${label} studies=${view.current?.shown || []} />
    ${data?.interval === interval && data.bars.length > 0 && html`
      ${onPickDay && html`<div class="small muted">长按或悬停查看行情，轻点 K 线打开当日新闻。</div>`}
      <${BarHistory} key=${viewKey} bars=${data.bars} onPickDay=${onPickDay} />`}
    ${tagged.length > 0 && html`<button type="button" class="tv-btn tv-label-toggle"
      onClick=${() => setLabels(!labels)}>${labels ? t("隐藏价位标签") : t("显示价位标签")}</button>`}
    <div class="tv-stage" ref=${stage} style=${{ "--mark-height": `${height}px` }}>
      <div class="tv-host" ref=${host}></div>
      <div class=${`tv-tags${labels ? "" : " no-labels"}`} ref=${tags}>
        <div class="tv-band" hidden></div>
        <svg class="tv-leaders"></svg>
        ${tagged.map((line) => html`<div key=${line.key} data-key=${line.key} hidden style=${`--tone: ${token(line.tone)}`}
          class=${`tv-tag ${line.quiet ? "quiet" : ""} ${line.drag ? "drag" : ""} ${card?.key === line.key ? "open" : ""}`}>
          <button type="button" class="name" title=${line.drag ? t`${line.title} ${money(line.price)}：上下拖动可以改价` : `${line.title} ${money(line.price)}`}
            onClick=${(event) => openCard(line.key, event.currentTarget.parentNode)}><i class=${line.style === SOLID ? "set" : ""}></i>${line.tag}</button>
          ${line.close && html`<button type="button" class="x" title=${line.closeLabel || t("撤单")} aria-label=${line.closeLabel || t("撤单")}
            onClick=${line.close}><${Icon} name="x" size=${11} /></button>`}
        </div>`)}
        <button type="button" class="tv-more up" hidden onClick=${() => setFit(true)}></button>
        <button type="button" class="tv-more down" hidden onClick=${() => setFit(true)}></button>
        <button type="button" class="tv-plus" ref=${plus} hidden title="在这个价位拟单" aria-label="在这个价位拟单" onClick=${openOffer}><${Icon} name="plus" size=${12} /></button>
      </div>
      ${shown && html`<${MarkCard} key=${shown.key} place=${card.place} title=${shown.title} price=${shown.price} tone=${token(shown.tone)}
        detail=${shown.detail} actions=${shown.actions} move=${shown.move} moveLabel=${shown.moveLabel} onClose=${() => setCard(null)} />`}
      ${offer && priceActions && html`<${MarkCard} key=${`offer-${offer.price}`} place=${offer.place} title="在这个价位" price=${offer.price} tone=${token("--ink-3")}
        detail=${[t("选一种，订单会先拟到下单台，由你核对、确认后才提交。")]} actions=${priceActions(offer.price)} onClose=${() => setOffer(null)} />`}
      <div class="tv-measure" ref=${measure} hidden><span></span></div>
      ${data && !data.bars.length && html`<div class="empty" style="position:absolute; inset:0; justify-content:center; z-index:5">
        <div class="empty-title">没有行情数据</div><div>这个周期暂时没有 K 线：刚上市或刚加入自选的股票要等一会儿，换个周期试试；还没有接入行情数据的话，请先到设置里接入。</div></div>`}
    </div>
    ${keyed.length > 0 && html`<${Key} entries=${keyed} hidden=${hidden} told=${told} onTell=${setTold} onToggle=${toggleLayer}
      fit=${fit} onFit=${() => setFit(!fit)} />`}
    <div class="tv-bar">
      ${RANGES.map(([key, text, suited]) => toolbarButton(key, text, key === range, () => pickRange(key, suited)))}
      <span class="grow"></span>
      <span class="small muted hide-narrow">按住 Shift 拖动可量取涨跌幅</span>
      <span class="sep"></span>
      ${intraday && receiving && html`<span class="small muted">${data?.live?.provisional ? t("已收到推送") : t("逐笔实时")}</span>`}
      <span class="small muted">${intraday ? t("美东时间") : t("日线及以上")}</span>
      ${toolbarButton("latest", t("回到最新"), false, () => view.current?.chart.timeScale().scrollToRealTime())}
    </div>
  </div>`;
}
