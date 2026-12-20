// The wider evidence about a stock: which way its business has been going quarter by quarter, how it
// stands beside its peers, its sector and the market, the days it went its own way,
// and how it answered its last results. Evidence to read, each figure with what it rests on: nothing
// here is a verdict, and no rule acts on any of it.

import { api } from "./api.js";
import { day, pct, plain } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { useWork, WorkLive } from "./progress.js";
import { Kv } from "./trust.js";
import { Card, Chip, Delta, Icon, toast } from "./ui.js";

// What a named change may mean, in a line: the harmless reading beside the harmful one.
const MAY_MEAN = {
  inventory_slower: t("可能是为新品或涨价备货，也可能是卖得比预想慢。"),
  inventory_rising: t("销售还在涨、库存却回升得更快：可能是主动备货，也可能是需求开始跟不上。"),
  collection_slower: t("可能是大客户的账期更长，也可能是回款出了问题。"),
  growth_slowing: t("仍在增长，只是比前几个季度慢了。"),
  margin_narrower: t("每卖出一块钱留下的毛利比去年同季少了：可能是产品结构变了、成本涨了，或者降了价。"),
};
const quarter = (end) => end.slice(0, 7);
const signed = (value, digits = 1) => (value == null ? null : `${value > 0 ? "+" : ""}${value.toFixed(digits)}`);

/** A figure with, under it, how it compares with the same quarter a year earlier. */
const Against = ({ value, change, unit }) => html`<div class="num">${value}</div>
  ${change != null && html`<div class="small muted num">${change}${unit}</div>`}`;

/** The last quarters one by one, each against the same quarter a year earlier, and the changes that lasted. */
export function Trends({ trends }) {
  if (!trends) return null;
  if (!trends.available) return html`<div class="small muted">近几个季度的变化：${trends.reason}</div>`;
  const has = (key) => trends.quarters.some((row) => row[key] != null);
  const margins = has("gross_margin_pct"), operating = has("operating_margin_pct");
  const stock = has("inventory_days"), owed = has("receivable_days");
  return html`<div class="stack tight">
    <div class="label">近 ${trends.quarters.length} 个季度的变化</div>
    <div class="small muted">每个季度都和去年同一个季度比：利润率下面是比去年同季多或少的百分点，天数下面是比去年同季多或少的百分比。${trends.filed && t`最近一季最早披露于 ${day(trends.filed)}。`}</div>
    <div class="table-wrap"><table class="data wider-table">
      <thead><tr><th>季度截至</th><th class="right">营收同比</th>${margins && html`<th class="right">毛利率</th>`}
        ${operating && html`<th class="right">营业利润率</th>`}${stock && html`<th class="right">库存天数</th>`}${owed && html`<th class="right">应收天数</th>`}</tr></thead>
      <tbody>${trends.quarters.map((row) => html`<tr key=${row.end}><td class="num">${quarter(row.end)}</td>
        <td class="right"><${Delta} value=${row.revenue_yoy_pct} digits=${1} /></td>
        ${margins && html`<td class="right"><${Against} value=${plain(row.gross_margin_pct, 1, "%")} change=${signed(row.gross_margin_yoy_pp)} unit="" /></td>`}
        ${operating && html`<td class="right"><${Against} value=${plain(row.operating_margin_pct, 1, "%")} change=${signed(row.operating_margin_yoy_pp)} unit="" /></td>`}
        ${stock && html`<td class="right"><${Against} value=${plain(row.inventory_days, 0)} change=${signed(row.inventory_days_yoy_pct, 0)} unit="%" /></td>`}
        ${owed && html`<td class="right"><${Against} value=${plain(row.receivable_days, 0)} change=${signed(row.receivable_days_yoy_pct, 0)} unit="%" /></td>`}</tr>`)}</tbody>
    </table></div>
    ${trends.notable.length > 0 && html`<div class="stack tight" style="margin-top: 6px">
      <div class="label">值得留意的变化</div>
      ${trends.notable.map((entry) => html`<div class="note" key=${entry.key}><${Icon} name="info" /><div>
        <b>${entry.label}</b>${entry.since && html`<span class="small muted">　自截至 ${quarter(entry.since)} 的季度起，已 ${entry.quarters} 个季度</span>`}
        <div>${entry.detail}。</div>
        <div class="small muted">${MAY_MEAN[entry.key]}</div></div></div>`)}
      <div class="small muted">这些是规则挑出来、已经持续一段时间的变化，是值得查的问题，不是结论：规则不会据此改动建议或仓位。</div>
    </div>`}
    ${trends.notable.length === 0 && trends.skipped.length === 0 && html`<div class="small muted">没有持续两个季度以上、值得单独提出来的变化。</div>`}
    ${trends.skipped.map((reason) => html`<div class="small muted" key=${reason}>${reason}。</div>`)}
  </div>`;
}

const WINDOWS = [["5d", t("近 5 日")], ["1m", t("近 1 个月")], ["3m", t("近 3 个月")]];
const Beside = ({ gaps }) => html`<div class="minis">${WINDOWS.map(([key, label]) => html`
  <div class="mini" key=${key}><span>${label}</span><${Delta} value=${gaps?.[key]} digits=${1} /></div>`)}</div>`;
const counted = (above) => (above ? t`${above.count} / ${above.of} 家` : null);
const SPREADS = [
  ["equal_vs_cap_pct", t("等权相对市值加权"), t("标普 500 里每只股票算一样重，减去按市值加权的指数：为负说明多数股票没跟上，指数靠少数大票撑着")],
  ["small_vs_large_pct", t("小盘相对大盘"), t("罗素 2000 减去标普 500")],
  ["credit_vs_treasuries_pct", t("高收益债相对国债"), t("高收益公司债减去期限相近的美国国债：为负说明放贷的人对风险的要价在变高")],
];

const KINDS = { direct: t("直接竞争"), theme: t("同主题联动") };

function ComparisonSource({ entry = {}, enabled, onAuto, onKeep, busy }) {
  const agent = entry.by === "agent";
  const message = agent ? (entry.outcome === "partial"
    ? t`Agent 查找 · ${day(entry.at)} · 只找到 ${entry.evidence?.length ?? 0} 家，过几天会再找`
    : t`Agent 查找 · ${day(entry.at)}`) :
    entry.by === "reader" ? t("手动设置") :
    entry.running ? t("Agent 正在查找…") :
    !enabled ? t("自动查找未启用") :
    entry.outcome === "fund" ? t("这是基金或信托，不找同行和 ETF") :
    entry.outcome === "insufficient" ? t("暂未找到足够证据") :
    entry.outcome === "unavailable" ? t("上次自动查找未完成") : t("等待自动查找");
  return html`<div class="stack tight">
    <div class="row wrap">
      <span class="small muted">${message}</span>
      ${agent && html`<button type="button" class="btn small" disabled=${busy} onClick=${onKeep}>设为手动</button>`}
      ${enabled && !entry.running && (entry.by || entry.outcome) && html`
        <button type="button" class="btn small" disabled=${busy} onClick=${onAuto}>
          ${entry.by ? t("清空并重新查找") : t("重新查找")}
        </button>`}
    </div>
    ${entry.note && entry.by !== "reader" && !entry.running && html`<div class="small muted">原因：${entry.note}</div>`}
    ${agent && entry.evidence?.length && html`<details class="small">
      <summary>查看理由与来源</summary>
      <ul>${entry.evidence.map(({ symbol, reason, url, kind }) => html`
        <li key=${symbol}><a href=${url} target="_blank" rel="noopener noreferrer">${symbol}</a>${KINDS[kind] ? ` · ${KINDS[kind]}` : ""} · ${reason}</li>`)}</ul>
    </details>`}
  </div>`;
}

/** Local drafts only contain fields touched by the reader; untouched inputs follow background saves. */
function Named({ symbol, watch, comparison, sector, onSaved }) {
  const [form, setForm] = useState({});
  const [busy, setBusy] = useState(false);
  const searching = Object.values(comparison || {}).some((entry) => entry?.running);
  const found = useWork(`comparison:${symbol}`, searching);
  const fields = {
    peers: (watch.peers || []).join(", "), sector_etf: watch.sector_etf || "",
    theme_etf: watch.theme_etf || "", comparison_hint: watch.comparison_hint || "",
  };
  const set = (key) => (event) => {
    const value = event.target.value;
    setForm((draft) => ({ ...draft, [key]: value }));
  };
  const save = async (patch, changed) => {
    setBusy(true);
    try {
      await api.patch(`/watchlist/${symbol}`, patch);
      setForm((draft) => Object.fromEntries(Object.entries(draft).filter(([key]) => !changed.includes(key))));
      const body = changed.includes("comparison_hint")
        ? t("Agent 会按新的提示重新查找它填的几项，手动填的不变。")
        : t("同行的日线取到之后，这里的数字会跟着更新。");
      toast({ title: t("已保存"), body, icon: "check", tone: "good" });
      onSaved();
    } catch (error) {
      toast({ title: t("没有保存"), body: error.message, icon: "alert", tone: "bad" });
    } finally {
      setBusy(false);
    }
  };
  const submit = (event) => {
    event.preventDefault();
    const patch = {};
    if ("peers" in form) patch.peers = form.peers.split(/[\s,，、;；]+/).filter(Boolean);
    if ("sector_etf" in form) patch.sector_etf = form.sector_etf.trim();
    if ("theme_etf" in form) patch.theme_etf = form.theme_etf.trim();
    if ("comparison_hint" in form) patch.comparison_hint = form.comparison_hint.trim();
    if (Object.keys(patch).length) save(patch, Object.keys(patch));
  };
  const source = (key) => html`<${ComparisonSource} entry=${comparison?.[key]} enabled=${comparison?.enabled}
    busy=${busy || key in form}
    onAuto=${() => save({ comparison_auto: [key] }, [key])}
    onKeep=${() => save({ [key]: watch[key] }, [key])} />`;
  return html`<form class="stack tight" data-try onSubmit=${submit}>
    <div class="form-grid">
      <div class="field wide"><label for="compare-peers">拿它和谁比（同行的股票代码，最多 8 个）</label>
        <input id="compare-peers" class="input" disabled=${busy} value=${form.peers ?? fields.peers} onInput=${set("peers")} placeholder="例如 AMD, AVGO, TSM, MU" />
        ${source("peers")}</div>
      <div class="field"><label for="compare-etf">行业 ETF</label>
        <input id="compare-etf" class="input" disabled=${busy} value=${form.sector_etf ?? fields.sector_etf} onInput=${set("sector_etf")} placeholder=${sector?.chosen_by === "rule" ? sector.symbol : t("留空则按行业码对应")} />
        ${source("sector_etf")}</div>
      <div class="field"><label for="compare-theme">主题 ETF</label>
        <input id="compare-theme" class="input" disabled=${busy} value=${form.theme_etf ?? fields.theme_etf} onInput=${set("theme_etf")} placeholder=${t("例如 AI 公司填 AIQ 或 CHAT")} />
        ${source("theme_etf")}</div>
      <div class="field wide"><label for="compare-hint">查找提示（写给 Agent，可不填）</label>
        <textarea id="compare-hint" class="input" rows="2" maxlength="500" disabled=${busy} value=${form.comparison_hint ?? fields.comparison_hint} onInput=${set("comparison_hint")} placeholder=${t("例如：按 AI 基础模型和云上 AI 服务找同行，主题 ETF 选 AI 类基金")}></textarea>
        <span class="small muted">保存后，Agent 填的几项会按这段话重新查找；手动填的不变。</span></div>
    </div>
    ${searching && html`<${WorkLive} told=${found} label=${t("Agent 正在查找同行和 ETF…")} />`}
    <div class="row between wrap"><span class="small muted">手动保存后不会被自动覆盖。至少 3 家才算一组，4 家以上才判断“是不是一起动”。</span>
      <button class="btn small" disabled=${busy || !Object.keys(form).length}>${busy && html`<span class="spinner"></span>`}保存</button></div>
  </form>`;
}

/** What goes on around a stock: its peers, its sector, the last day's move beside theirs, the market. */
export function Around({ symbol, setting, watch, comparison, onSaved }) {
  const peers = setting?.peers, sector = setting?.sector, theme = setting?.theme;
  const moved = setting?.day, market = setting?.market;
  const summary = [
    sector && t`相对 ${sector.symbol} 近 1 个月 ${pct(sector.excess_pct["1m"], 1)}`,
    theme && t`相对 ${theme.symbol} 近 1 个月 ${pct(theme.excess_pct["1m"], 1)}`,
    peers?.above_ma50 && t`同行 ${peers.above_ma50.count}/${peers.above_ma50.of} 家在 50 日线上`,
    market?.indexes?.[0] && t`大盘${market.indexes[0].trend}`,
  ].filter(Boolean).join(" · ") || t("还没有指定同行");
  const shared = moved?.shared == null ? null : moved.shared ? t("行业、主题或同行也在同向波动：这多半是一组股票的事") : t("行业、主题和同行都没有跟着动：这是它自己的事");
  return html`<${Card} title="同行与大盘" icon="layers" sub="它是自己在动，还是跟着一组股票在动" fold="around" summary=${summary}>
    <div class="stack loose">
      ${watch && html`<${Named} key=${symbol} symbol=${symbol} watch=${watch} comparison=${comparison} sector=${sector} onSaved=${onSaved} />`}
      ${!setting && html`<div class="small muted">接入行情数据后显示。</div>`}
      ${moved && html`<div class="stack tight">
        <div class="label">${moved.live ? t("今天的涨跌放在一起看") : t`最近一个交易日（${moved.as_of ? day(moved.as_of) : "—"}）的涨跌放在一起看`}</div>
        <div class="minis" style="grid-template-columns: repeat(auto-fit, minmax(110px, 1fr))">
          <div class="mini"><span>${symbol}</span><${Delta} value=${moved.own_pct} digits=${1} /></div>
          ${sector && html`<div class="mini"><span>${sector.symbol}</span><${Delta} value=${moved.sector_pct} digits=${1} /></div>`}
          ${theme && html`<div class="mini"><span>${theme.symbol}</span><${Delta} value=${moved.theme_pct} digits=${1} /></div>`}
          ${moved.peers_same_way && html`<div class="mini"><span>同行中位数</span><${Delta} value=${moved.peers_median_pct} digits=${1} /></div>
            <div class="mini"><span>同行同向</span><b class="num">${counted(moved.peers_same_way)}</b></div>`}
        </div>
        ${shared && html`<div class="small" style="color: var(--ink-2)">${shared}。</div>`}
        ${moved.shared == null && Math.abs(moved.own_pct ?? 0) >= 2 && html`<div class="small muted">ETF 和同行的数据不够，没法判断这是不是一起动的。</div>`}
      </div>`}
      <div class="grid pairs" style="align-items:start; gap: 16px 24px">
        ${peers && html`<div class="stack tight">
          <div class="label">相对同行（它的涨跌减去同行的中位数）</div>
          <${Beside} gaps=${peers.excess_pct} />
          <${Kv} rows=${[
            [t("站上 20 日均线的同行"), peers.above_ma20 && html`<span class="nowrap">${counted(peers.above_ma20)}</span>`],
            [t("站上 50 日均线的同行"), peers.above_ma50 && html`<span class="nowrap">${counted(peers.above_ma50)}</span>`, t("按家数写，不写百分比：四五家同行算不出有意义的比例")],
            [t("同行距 20 日均线（中位数）"), peers.median_vs_ma20_pct == null ? null : pct(peers.median_vs_ma20_pct, 1)],
            [t("和同行一起动的程度（半年）"), plain(peers.correlation_6m, 2), t("它每天的涨跌和同行平均涨跌的相关系数，1 是完全同步")],
          ]} />
          ${peers.counted < 3 && html`<div class="small muted">取到日线的同行只有 ${peers.counted} 家，不足 3 家不算一组，上面的对比先空着。</div>`}
          ${setting.sessions > 1 && setting.sessions < 121 && html`<div class="small muted">它只有 ${setting.sessions} 个交易日的日线：“一起动的程度”要攒够约半年才算，近 1 个月、近 3 个月的对比也要日线够长才有。</div>`}
          ${peers.missing.length > 0 && html`<div class="small muted">没有计入：${peers.missing.join(t("、"))}。它们没有${setting.as_of ? day(setting.as_of) : ""}这一天的日线：代码写错了、刚上市、当天停牌，或者行情源没给。</div>`}
        </div>`}
        ${sector && html`<div class="stack tight">
          <div class="label">相对行业 ETF ${sector.symbol}${sector.chosen_by === "rule" ? t("（按 SEC 行业码粗略对应，可以改）") : ""}</div>
          <${Beside} gaps=${sector.excess_pct} />
          <${Kv} rows=${[
            [t`${sector.symbol} 的趋势`, sector.trend && html`<span class="nowrap"><${Chip}>${sector.trend}<//></span>`],
            [t`${sector.symbol} 距 50 日均线`, sector.vs_ma50_pct == null ? null : pct(sector.vs_ma50_pct, 1)],
            [t`${sector.symbol} 距 52 周高点`, sector.from_high_pct == null ? null : pct(sector.from_high_pct, 1)],
          ]} />
        </div>`}
        ${theme && html`<div class="stack tight">
          <div class="label">相对主题 ETF ${theme.symbol}</div>
          <${Beside} gaps=${theme.excess_pct} />
          <${Kv} rows=${[
            [t`${theme.symbol} 的趋势`, theme.trend && html`<span class="nowrap"><${Chip}>${theme.trend}<//></span>`],
            [t`${theme.symbol} 距 50 日均线`, theme.vs_ma50_pct == null ? null : pct(theme.vs_ma50_pct, 1)],
            [t`${theme.symbol} 距 52 周高点`, theme.from_high_pct == null ? null : pct(theme.from_high_pct, 1)],
          ]} />
        </div>`}
      </div>
      ${setting?.sector_missing && html`<div class="small muted">行业 ETF ${setting.sector_missing} 没有取到最近一个交易日的日线，先不对照。</div>`}
      ${setting?.theme_missing && html`<div class="small muted">主题 ETF ${setting.theme_missing} 没有取到最近一个交易日的日线，先不对照。</div>`}
      ${setting && !sector && !setting.sector_missing && html`<div class="small muted">这只股票的行业码没有对应的行业 ETF：想对照的话，在上面自己填一个。</div>`}
      ${market && html`<div class="stack tight">
        <div class="label">大盘环境（截至 ${day(market.as_of)}）</div>
        <div class="table-wrap"><table class="data wider-table">
          <thead><tr><th>指数 ETF</th><th>趋势</th><th class="right">近 1 个月</th><th class="right">距 50 日均线</th><th class="right">距 52 周高点</th></tr></thead>
          <tbody>${market.indexes.map((index) => html`<tr key=${index.symbol}><td class="num">${index.symbol}</td><td>${index.trend}</td>
            <td class="right"><${Delta} value=${index.return_1m_pct} digits=${1} /></td>
            <td class="right num">${pct(index.vs_ma50_pct, 1)}</td><td class="right num">${pct(index.from_high_pct, 1)}</td></tr>`)}</tbody>
        </table></div>
        ${SPREADS.filter(([key]) => market[key]).map(([key, label, hint]) => html`<div class="stack" style="gap: 2px" key=${key}>
          <div class="row between wrap"><span>${label}</span>
            <b class="num">${t`1 个月 ${pct(market[key]["1m"], 1)} · 3 个月 ${pct(market[key]["3m"], 1)}`}</b></div>
          <div class="small muted">${hint}。</div></div>`)}
        <div class="small muted">这几行都是 ETF 之间近一段时间涨跌的差，说的是环境，不是对这只股票的判断。</div>
      </div>`}
    </div>
  <//>`;
}

const FOUND = {
  none_found: t("没查到公告或重要新闻（不等于没有原因）"),
  unknown: t("那时还没开始收集它的新闻，或公告记录不到那么早：不知道"),
};

/** The days the stock parted from the market, each with what was made public before it. */
export function Moves({ moves }) {
  if (!moves?.length) return null;
  return html`<div class="stack tight">
    <div class="label">近三个月明显偏离大盘的日子</div>
    <div class="table-wrap"><table class="data wider-table">
      <thead><tr><th>日期</th><th class="right">当日涨跌</th><th class="right">减去大盘</th><th class="right">成交量</th><th>当时公开了什么</th></tr></thead>
      <tbody>${moves.map((move) => html`<tr key=${move.day}><td class="num">${day(move.day)}</td>
        <td class="right"><${Delta} value=${move.change_pct} digits=${1} /></td>
        <td class="right num" title=${t`是它平常一天的 ${Math.abs(move.sigmas)} 倍`}>${pct(move.excess_pct, 1)}</td>
        <td class="right num">${move.volume_ratio ? t`${move.volume_ratio} 倍` : "—"}</td>
        <td class=${move.disclosure === "found" ? "wrap" : "wrap muted"}>${move.disclosure === "found" ? move.what : FOUND[move.disclosure]}</td></tr>`)}</tbody>
    </table></div>
    <div class="small muted">最后一栏只说明从前一个收盘到当天收盘之间，看板的新闻库和 SEC 公告里查到了什么。“没查到”不等于没有原因，这张表也不说明之后会涨还是会跌。</div>
  </div>`;
}

/** How the stock answered its last results, beside what the option market prices for the next. */
export function Reactions({ earnings }) {
  const past = earnings?.reactions, priced = earnings?.priced;
  if (!past && !priced) return null;
  return html`<div class="stack tight">
    <div class="label">财报前后</div>
    <${Kv} rows=${[
      past && [t`前 ${past.count} 次财报后的第一个交易日`, html`<span class="num">${past.moves.map((move) => pct(move.change_pct, 1)).join(t("、"))}</span>`, t("从新到旧；盘后发布的算下一个交易日。按 SEC 8-K“披露经营业绩”的日期计，产销快报和业绩预告也算在内；没有单独发这类 8-K 的季度，按 10-Q 或 10-K 的申报日计")],
      past && [t("平均幅度 / 最大幅度"), html`<span class="num">${`±${plain(past.average_abs_pct, 1)}% / ±${plain(past.largest_abs_pct, 1)}%`}</span>`],
      priced && [t`期权到 ${day(priced.expiry)} 计入的波幅`, html`<span class="num">${`±${plain(priced.move_pct, 1)}%`}</span>`, earnings.next_scheduled ? t`下次财报（日历日期）之后的第一个到期日，${priced.days} 天后` : t`下次财报（估算）之后的第一个到期日，${priced.days} 天后`],
    ]} />
    ${past && priced && html`<div class="small muted">前者是一天，后者是到那个到期日为止的所有日子，口径不同：对照着看期权贵不贵，不要直接相减。</div>`}
  </div>`;
}
