// This workspace owns no broker, assistant, server-side run or foreground-watch state.
import { html, language, t } from "../i18n.js";
import { useEffect, useMemo, useRef, useState } from "../lib.js";
import { Card, Chip, Icon, NumberInput, Segmented, ViewSwitch } from "../ui.js";
import { initialLimits, MAX_FILE, parseReplay, replay } from "../local-replay.js";
import { localExample } from "../local-demo.js";

const names = {
  paused: t("按历史表现暂停"), uncertain: t("历史记录不完整，无法判定是否暂停"),
  timed: t("到时卖出"), stop: t("触发止损"), book: t("事前报价无效"), spread: t("价差过宽"),
  miss: t("未达到限价"), limit: t("超过限价"), depth: t("挂量不足"), budget: t("不足一股"),
  cash: t("资金或持仓冲突"), late: t("信号超时"), floor: t("已到止损价"), excess: t("到达时超过挂量上限"),
  open: t("到期仍有余仓"), unknown: t("到达时无法计价"), filled: t("模拟成交"),
};
const sources = { demo: t("虚构样例"), history: t("历史快照"), observation: t("前向观察") };
const number = (x, digits = 2) => x == null ? "—" : x.toLocaleString(language, {
  minimumFractionDigits: digits, maximumFractionDigits: digits,
});
const amount = (x) => x == null ? "—" : "$" + number(x);
const money = (x) => x == null ? "—" : (x > 0 ? "↑ +$" : x < 0 ? "↓ −$" : "$") + number(Math.abs(x));
const tone = (x) => x > 0 ? "up" : x < 0 ? "down" : "";
const at = (us) => {
  if (us == null) return "—";
  const date = new Date(34200000 + us / 1000);
  return (us < -34200000000 ? "−1d " : "") + date.toISOString().slice(11, us % 1e6 ? 23 : 19);
};
const quote = (px) => px == null ? "—" : number(px / 1e6, px % 10000 ? 4 : 2);
const range = (r) => r.from + " – " + r.to;

export function Grid({ headers, rows }) {
  return html`<div class="local-grid-scroll"><table class="local-grid">
    <thead><tr>${headers.map((h) => html`<th scope="col">${h}</th>`)}</tr></thead>
    <tbody>${rows.map((values) => html`<tr>${values.map((v, i) => html`<td data-label=${headers[i]}>${v}</td>`)}</tr>`)}</tbody>
  </table></div>`;
}

export function Controls({ data, settings, update }) {
  const groups = useMemo(() => [...new Set(data.days.flatMap((d) => d.signals.map((s) => s.group)))].sort(), [data]);
  const set = (key, value) => update({ ...settings, [key]: value });
  const count = (key, label, min, max) => html`<label class="day-field">${label}
    <${NumberInput} class="input" min=${min} max=${max} step="1" value=${settings[key]}
      onInput=${(e) => set(key, e.currentTarget.value === "" ? "" : e.currentTarget.valueAsNumber)} /></label>`;
  const toggle = (key, label) => html`<label class="day-check">
    <input type="checkbox" checked=${settings[key]} onChange=${(e) => set(key, e.currentTarget.checked)} />${label}</label>`;
  return html`<${Card} title="执行假设" icon="settings"
    actions=${html`<button class="btn small" onClick=${() => update(initialLimits(data))}>恢复文件设置</button>`}>
    <div class="stack">
      <div class="day-grid">
        ${count("capital", t("总资金（美元）"), 1, 1e8)}
        <label class="day-field">传输时间（秒）<select class="input" value=${settings.delay}
          onChange=${(e) => set("delay", Number(e.currentTarget.value))}>
          ${!data.delays.includes(settings.delay) && html`<option disabled value=${settings.delay}>${settings.delay} · ${t("缺少报价")}</option>`}
          ${data.delays.map((n) => html`<option key=${n} value=${n}>${n}</option>`)}
        </select></label>
        ${count("extra", t("每边加扣（bp）"), 0, 100)}
        ${count("depth", t`首档占比上限（1–${data.depth}%）`, 1, data.depth)}
        ${count("participation", t`后续批次成交量上限（1–${data.participation}%）`, 1, data.participation)}
        ${data.days.length > 252 && groups.length > 0 && groups.length <= 100 && html`<label class="day-field">按表现暂停分组
          <select class="input" value=${settings.pause} onChange=${(e) => set("pause", e.currentTarget.value)}>
            <option value="">不暂停</option>
            ${groups.map((group) => html`<option key=${group} value=${group}>${group}</option>`)}
          </select></label>`}
      </div>
      ${settings.pause && html`<div class="small muted">单独回放所选组。此前 252 个交易日的累计净损益不为正时，当日暂停该组。暂停期间继续独立计量，未满 252 日照常参与。</div>`}
      <div class="row wrap day-buttons">
        ${toggle("single", t("同一时间只持有一笔"))}
        ${toggle("model", t("采用文件里的模型预算"))}
        ${toggle("reserveAge", t("报价到达时仍须有效，提前扣除传输时间"))}
        ${(data.locked || settings.locked) && toggle("locked", t("允许到达时按同价盘口估算"))}
      </div>
      <div class="small muted">${t`每边已有 ${number(data.costs.slip / 100)} bp 滑点和至少 ${number(data.costs.fee / 100)} bp 费用。资金影响并行占用，单笔预算仍来自文件。`}</div>
    </div>
  <//>`;
}

function Periods({ report }) {
  const [calendar, set] = useState(false);
  const rows = calendar ? report.calendar : report.anniversaries;
  return html`<${Card} title="分年表现" icon="chart" fold="local-periods"
    summary=${t`${report.anniversaries.length} 个周年区间，含不足一年的首尾段`}
    actions=${html`<${Segmented} name=${t("分年方式")} options=${[[false, t("周年")], [true, t("自然年")]]}
      value=${calendar} onChange=${set} />`}>
    <div class="stack tight">
      <div class="small muted">${calendar ? t("按文件中的全部交易日分组，首尾可能不足一年。") : t("从主区间首日起分年，列出实际交易日。")}</div>
      <${Grid} headers=${[t("起止日期"), t("年化夏普"), t("净损益"), t("最大回撤"), t("交易日"), t("成交笔数")]}
        rows=${rows.map((d) => [html`<span class="local-dates"><span>${d.from}</span> – <span>${d.to}</span></span>`, html`<b>${d.days >= 100 ? number(d.sr, 3) : "—"}</b>`,
          html`<span class=${tone(d.net)}>${money(d.net)}</span>`, amount(d.draw), d.days, d.fills])} />
    </div>
  <//>`;
}

function Clips({ row }) {
  const { idea } = row;
  return html`<details class="local-detail">
    <summary>
      <span><b>${idea.symbol}</b> · ${idea.group} · ${at(row.at)}</span>
      <span>${row.conflict === "symbol" ? t("同股已占用") : row.conflict === "single" ? t("已达同时持仓上限") :
        row.conflict === "capital" ? t("模拟余额不足") : names[row.state]}</span>
      <b class=${tone(row.net)}>${money(row.net)}</b>
    </summary>
    <div class="stack tight">
      <div class="row wrap small muted">
        <span>${t`信号时刻 ${at(idea.seen)}`}</span><span>${t`就绪 ${at(idea.ready)}`}</span>
        ${idea.trained && html`<span>${t`模型训练截至 ${idea.trained}`}</span>`}
        ${idea.trigger != null && html`<span>${t`止损触发 ${at(idea.trigger)}`}</span>`}
      </div>
      ${row.budget != null && html`<div class="row wrap small">
        <span>${t`预留上限 ${amount(row.budget / 1e6)}`}</span>
        <span>${t`买入 ${row.count || 0} 股，余仓 ${row.held || 0} 股`}</span>
        ${row.clips.length > 0 && html`<span>${t`费用和滑点 ${amount(row.fees + row.slippage + row.extra)}`}</span>`}
      </div>`}
      ${row.clips.length > 0 && html`<${Grid} headers=${[t("方向"), t("锁定股数"), t("决定"), t("到达"),
        t("事前报价"), t("到达报价"), t("挂量"), t("新增成交量"), t("买入限价"), t("计价")]}
        rows=${row.clips.map((c) => {
          const side = c.buy ? 2 : 1;
          const arrival = html`<span>${c.book?.[5] ? quote(c.book[side]) : "—"} ${c.book?.[5] === 3 && t("同价")}${c.legacy && t("旧标记")}</span>`;
          return [c.buy ? t("买入") : t("卖出"), c.qty, at(c.decision), at(c.receipt), quote(c.pre[side]), arrival,
            c.book?.[5] ? c.book[side + 2] : "—", c.replenished ?? "—", c.buy ? quote(c.limit) : "—", c.px ? quote(c.px) : names[c.state]];
        })} />`}
    </div>
  </details>`;
}

function Inspect({ report }) {
  const [filter, show] = useState("all");
  const [selection, choose] = useState("");
  const [text, setText] = useState("");
  const symbol = text.trim().toUpperCase();
  const [earlier, include] = useState(false);
  const before = report.days.length - report.total.days;
  const days = earlier ? report.days : report.days.slice(before);
  const items = days.map((d) => ({ ...d, rows: d.rows.filter((x) => x.idea.symbol.includes(symbol)) }))
    .filter((d) => (!symbol || d.rows.length) && (filter === "all" || (filter === "gaps" ? !d.complete : filter === "locks" ? d.rows.some((r) => r.clips.some((c) => c.book?.[5] === 3)) : d.rows.length)));
  const position = Math.max(0, items.findIndex((d) => d.date === selection));
  const selected = items[position];
  return html`<${Card} title="逐批核对" icon="clock" fold="local-clips"
    summary=${t`${days.length} 个交易日，包含空仓日和未成交信号`}>
    <div class="stack">
      ${before > 0 && html`<label class="day-check small"><input type="checkbox" checked=${earlier}
        onChange=${(e) => include(e.target.checked)} />${t`同时查看主区间之前的 ${before} 个交易日，不计入主区间结果`}</label>`}
      <div class="day-grid">
        <label class="day-field">筛选日期<select class="input" value=${filter} onChange=${(e) => show(e.currentTarget.value)}>
          <option value="all">全部日期</option><option value="signals">有信号</option><option value="gaps">记录不完整</option><option value="locks">同价盘口</option>
        </select></label>
        <label class="day-field">股票代码<input class="input" type="search" maxlength="16" value=${text} onInput=${(e) => setText(e.currentTarget.value)} /></label>
        <label class="day-field">交易日期<select class="input" disabled=${!selected} value=${selected?.date || ""}
          onChange=${(e) => choose(e.currentTarget.value)}>
          ${items.map((d) => html`<option key=${d.date} value=${d.date}>${d.date} · ${d.rows.length}</option>`)}
        </select></label>
      </div>
      ${!selected ? html`<div class="small muted">没有符合条件的记录。</div>` : html`
        <div class="row wrap between small local-pager">
          <button class="btn small" disabled=${!position} onClick=${() => choose(items[position - 1].date)}>上一日</button>
          <span>${t`全日净损益 ${money(selected.net)} · 纽约时间`}</span>
          <button class="btn small" disabled=${position + 1 === items.length} onClick=${() => choose(items[position + 1].date)}>下一日</button>
        </div>
        ${selected.review && html`<div class="small muted">${t`分组 ${selected.review.group} 此前 252 个交易日独立净损益 ${money(selected.review.net)}`}</div>`}
        ${!selected.complete && html`<div class="note">当天存在数据缺口、挂量不足或未平仓，净损益留空。</div>`}
        ${!selected.rows.length && selected.complete && html`<div class="small muted">当日无信号，空仓。</div>`}
        <div>${selected.rows.map((r) => html`<${Clips} key=${selected.date + r.idea.symbol + r.at} row=${r} />`)}</div>
      `}
    </div>
  <//>`;
}

export function LocalStudy({ data, Curve, Facts, fixed = false, report = null }) {
  const [limits, set] = useState(() => initialLimits(data));
  const view = useMemo(() => {
    try { return report || replay(data, limits); } catch { return null; }
  }, [data, limits, report]);
  const total = view?.total;
  const days = view?.days.filter((d) => d.date >= data.start);
  const locks = days?.reduce((n, d) => n + d.rows.reduce((a, r) =>
    a + r.clips.filter((c) => c.book?.[5] === 3).length, 0), 0);
  return html`<div class="stack">
    ${!fixed && html`<${Controls} data=${data} settings=${limits} update=${set} />`}
    ${!view ? html`<div role="alert" class="note">无法计算。请检查文件和整数范围。总资金为 1 至 1 亿美元，每边加扣 0 至 100 bp，占比不能超过文件上限。</div>`
    : html`<${Card} icon="trend" title="主区间" sub=${range(total)} actions=${html`<${Chip} outline>${sources[data.source]}<//>`}>
      <div class="stack">
        ${total.missing > 0 && html`<div class="note" role="alert">${t`主区间有 ${total.missing} 天记录不完整，已停算区间损益和夏普。可在逐批核对中筛选这些日期。`}</div>`}
        <${Facts} items=${[[t("净损益"), money(total.net), tone(total.net)],
          [t("年化夏普"), total.days >= 100 ? number(total.sr) : "—"], [t("最大回撤"), amount(total.draw)],
          [t("成交笔数"), number(total.fills, 0)], [t("非零损益日 / 交易日"), total.active + " / " + total.days],
          [t("最高预留"), amount(total.peak)], [t("模拟持仓成本峰值"), amount(total.invested)],
          [t("胜率"), total.fills && total.wins != null ? number(100 * total.wins / total.fills, 1) + "%" : "—"]]} />
        ${view.rolling?.lowest && html`<div class="small local-worst">
          <span>${t`滚动 252 日最低夏普 ${number(view.rolling.lowest.sr, 3)}`}</span>
          <span class="muted">${range(view.rolling.lowest)}</span>
        </div>`}
        ${view.rolling && view.rolling.total > view.rolling.count && html`<div class="small muted">
          ${t`有 ${view.rolling.total - view.rolling.count} 个窗口没有波动，夏普无法计算。`}</div>`}
        ${total.days < 100 && html`<div class="small muted">主区间不足 100 个交易日，暂不展示年化夏普。</div>`}
        ${locks > 0 && html`<div class="note">${t`主区间有 ${locks} 批到达时买一和卖一同价。即使挂量足够，也不能确认真实成交。`}</div>`}
        ${!total.missing && days.length > 1 &&
          html`<${Curve} days=${days.map((d) => ({ day: d.date, pnl: d.net }))} />`}
        <div class="small muted">按文件所列交易日计算，空仓日计零，现金不计息。夏普按日净损益的均值除以样本标准差再乘 √252。回撤按日末计算。</div>
      </div>
    <//>
    <${Periods} report=${view} />
    <${Inspect} report=${view} />`}
  </div>`;
}

function exampleDownload() {
  const link = document.createElement("a");
  const blob = new Blob([JSON.stringify(localExample(), null, 2)], { type: "application/json" });
  link.href = URL.createObjectURL(blob);
  link.download = "intraday-local-demo.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function LocalPage({ Curve, Facts }) {
  const [state, setState] = useState({});
  const token = useRef(0), input = useRef(null);
  useEffect(() => () => { token.current++; }, []);
  const replace = (data = null) => setState({ data, id: ++token.current });
  const openFile = async (e) => {
    const file = e.currentTarget.files[0];
    e.currentTarget.value = "";
    if (!file) return;
    const id = ++token.current;
    setState({ reading: true });
    if (file.size > MAX_FILE) { setState({ error: t("文件超过 32 MiB。请缩短回放区间。") }); return; }
    try {
      const text = await file.text();
      if (id === token.current) setState({ data: parseReplay(text), id });
    } catch {
      if (id === token.current) setState({ error: t("无法读取这个文件。请选择本地模拟快照，检查版本、日期、资金和盘口时序。") });
    }
  };
  return html`<div class="day-page stack local-workspace">
    <header class="page-head">
      <div><h1 class="page-title">本地模拟 <span class="day-beta">Beta</span></h1>
        <p class="page-sub">仅在浏览器中重放。文件不会上传，离开本页即清空。这里不盯盘、不下单。</p></div>
      <div class="row wrap day-buttons"><${ViewSwitch} /><a class="btn" href="#/intraday">返回日内交易台</a></div>
    </header>
    <${Card} title="执行快照" icon="layers" sub="使用文件中给定的信号和预算，按秒模拟多笔持仓、分批进出与资金冲突。">
      <div class="stack tight">
        <div class="row wrap day-buttons">
          <input hidden type="file" accept="application/json,.json" ref=${input} onChange=${openFile} />
          <button class="btn primary" onClick=${() => input.current.click()}><${Icon} name="upload" size=${15} />选择快照</button>
          <button class="btn" onClick=${() => replace(localExample())}>试用虚构样例</button>
          <button class="btn" onClick=${exampleDownload}>下载样例 JSON</button>
          ${(state.data || state.reading || state.error) && html`<button class="btn" onClick=${() => replace()}>清空</button>`}
        </div>
        <div class="small muted">支持 intraday-local-1 格式，最大 32 MiB。常规策略模板不能在这里运行。</div>
        ${state.reading && html`<span role="status" class="small">正在读取快照…</span>`}
        ${state.error && html`<div role="alert" class="note">${state.error}</div>`}
        ${state.data && html`<b class="small" role="status">
          ${t`${sources[state.data.source]} · 截至 ${state.data.days.at(-1).date} · ${state.data.days.length} 个交易日 · ${state.data.days.reduce((n, d) => n + d.signals.length, 0)} 个信号`}
        </b>`}
      </div>
    <//>
    ${state.data && html`<${LocalStudy} key=${state.id} data=${state.data} Curve=${Curve} Facts=${Facts} />`}
  </div>`;
}
