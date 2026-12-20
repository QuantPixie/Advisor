import { html } from "./i18n.js";
import { useState } from "./lib.js";
import { Card, Chip, Drawer, Grade, Icon, Meter, RiskMeter, useView } from "./ui.js";
import { names, share, tr } from "./market.js";
import { Trend, potential } from "./public-overview.js";

export const newsLabel = tr("Daily counts by stock · UTC", "按股票和日期汇总 · UTC");
export const search = tr("Search ticker, date or topic", "搜索股票代码、日期或类别");
export function NewsFilters({value, onChange}) {
  return html`<select class="select" style="width:auto" value=${value} onChange=${onChange} aria-label=${tr("Period", "时间范围")}>
    <option value="">${tr("Last 30 days", "近 30 天")}</option>
    <option value="7">${tr("Last 7 days", "近 7 天")}</option>
    <option value="1">${tr("Today · UTC", "今日 · UTC")}</option></select>`;
}

export function NewsDetail({item, close}) {
  if (!item) return null;
  const symbol = item.symbols[0];
  return html`<${Drawer} title=${symbol + " · " + item.published_at + " UTC"} onClose=${close}>
    <div class="stack">
      <h2 class="verdict-headline">${item.title}</h2>
      <${Meter} label=${tr("Share classified", "已分类占比")} value=${Math.round(item.tagged/item.total*100)} />
      ${item.topic && html`<div>${tr("Most common category", "最常见类别")} · ${item.topic}</div>`}
      <div class="small muted">${tr("The public archive shows counts only. Articles and internal notes are private.", "公开新闻库仅显示收录统计，原文和内部备注不对外展示。")}</div>
      <a class="btn" href=${"#/stock/" + symbol} onClick=${close}>${tr("View stock", "查看个股")}<${Icon} name="chevron" /></a>
    </div>
  <//>`;
}

export function Hero({advisory}) {
  const {range_pct, window_days} = advisory.analysis.short_term;
  return html`<span class="hero-price">±${range_pct}%</span>
    <span class="hero-change">${tr(`Expected range · ${window_days} sessions`, `${window_days} 个交易日预期波动`)}</span>
    <span class="demo-tag">${tr("Read only", "只读演示")}</span>`;
}
export function Parameters({advisory}) {
  return html`<${Meter} label=${potential} value=${advisory.analysis.long_term.potential} />`;
}

function Evidence({advisory}) {
  const [view] = useView();
  return html`<${Card} title=${tr("Analysis", "研判依据")} icon="shield" sub=${advisory.created_at}>
    <div class="stack">
      <${Meter} label=${tr("Conviction", "把握程度")} value=${advisory.conviction} />
      <${RiskMeter} label=${tr("News manipulation risk", "消息操纵风险")} score=${advisory.manipulation.risk} />
      <${Meter} label=${tr("Holdability", "可持有性")} value=${advisory.holdability.score} />
      ${view === "full" && html`<${Parameters} advisory=${advisory} /><p class="small muted">${advisory.analysis.summary}</p>`}
    </div>
  <//>`;
}

function Rail({data, onWhy}) {
  const {symbol, paperHolding} = data.watch;
  const target = data.paper?.picks.find(([ticker]) => ticker === symbol);
  return html`<aside class="stock-rail">
    <${Card} class="action-card" title=${tr("What to do now", "现在该做什么")} icon="target">
      <div class="stack">
        <div class="action-idle"><b>Alpaca Paper</b><div class="small muted">
          ${!data.paper ? tr("Paper feed offline", "模拟盘暂未连接") : target
            ? tr("Agent target ", "Agent 目标仓位 ") + share(target[1])
            : tr("Outside the agent’s current shortlist.", "当前不在 Agent 模拟盘候选名单中。")}</div></div>
        ${paperHolding && html`<div class="action-facts"><div><span>${tr("Paper holding", "模拟持仓")}</span>
          <b>${paperHolding[1]}${tr(" shares", " 股")} · ${share(paperHolding[2])}</b></div></div>`}
        <button class="btn action-main" data-try>${tr("Open action card", "查看操作卡片")}</button>
        <div class="row wrap action-links">
          <button class="ticket-link" data-try><${Icon} name="spark" size=${13} />${tr("Generate brief", "生成摘要")}</button>
          <button class="ticket-link" onClick=${onWhy}><${Icon} name="scale" size=${13} />${tr("See evidence", "查看依据")}</button>
        </div>
      </div>
    <//>
    <${Card} class="ticket-card" title=${tr("Order ticket", "拟单")} icon="doc" sub=${tr("Read-only demo", "只读演示")}>
      <div class="row wrap">
        <button class="btn small" data-try>${tr("Draft an order", "自己拟一张")}</button>
        <button class="btn small" data-try>${tr("Approve in advance", "预授权")}</button>
      </div>
    <//>
  </aside>`;
}

export function Panels({data, tab, onWhy, Verdict, Outlook, Plot, AdvisoryItem, NewsRow}) {
  const {advisory, watch, history} = data;
  const [past, setPast] = useState(null);
  const [opened, setOpened] = useState(null);
  const selected = history.find(item => item.id === past);
  const [view] = useView();
  const see = () => document.getElementById("past-evidence")?.scrollIntoView({block:"nearest"});
  return html`<div class="stock-main">
    ${tab === "plan" && html`
      <${Card}><${Verdict} advisory=${advisory} onEvidence=${onWhy} /><//>
      <div class="section-gap"><${Trend} rows=${[watch]} Plot=${Plot} /></div>
      <div class="section-gap"><${Outlook} advisory=${advisory} /></div>`}
    ${tab === "why" && html`<div class="stack loose">
      <${Evidence} advisory=${advisory} />
      <${Outlook} advisory=${advisory} />
      ${view === "full" && html`<${Trend} rows=${[watch]} Plot=${Plot} />`}
    </div>`}
    ${tab === "news" && html`<div class="stack loose">
      <${Card} flush title=${tr("Related news", "相关新闻")} icon="news" sub=${newsLabel}
        actions=${html`<a class="btn small ghost" href=${"#/news?symbol=" + watch.symbol}>${tr("All news", "全部历史")}<${Icon} name="chevron" size=${13} /></a>`}>
        <div class="feed">${watch.news.slice(0,5).map(item => html`<${NewsRow} key=${item.id} item=${item} showSymbols=${false} onOpen=${item => setOpened(item.id)} />`)}</div>
      <//>
      <${Card} flush title=${tr("Past analyses", "历史研判")} icon="clock" sub=${tr("Latest per day · UTC", "每天最新一份 · UTC")}>
        <div class="feed">${history.map(item => html`<${AdvisoryItem} key=${item.id} advisory=${item}
          onClick=${event => { event.preventDefault(); setPast(item.id); }} />`)}</div>
      <//>
    </div>`}
    ${tab === "company" && html`<div class="stack loose">
      <${Card} title=${tr("Company", "公司资料")} icon="doc" sub=${names[watch.symbol] + " · " + watch.symbol}>
        <div class="stack">
          <div class="row wrap"><${Grade} grade=${advisory.holdability.grade} />
            <${Chip}>${tr("Holdability", "可持有性")} · ${advisory.holdability.label}<//>
            <span class="small muted">${advisory.created_at}</span></div>
          <${Parameters} advisory=${advisory} />
          <div class="small muted">${tr("Estimated growth potential over the next two to three years, out of 100.", "成长潜力为研判当日对未来两到三年的估计，满分 100 分。")}</div>
        </div>
      <//>
      <${Card} title=${tr("Background", "背景档案")} icon="layers">
        <button class="btn small" data-try><${Icon} name="edit" />${tr("Edit background", "编辑背景档案")}</button>
      <//>
    </div>`}
  </div>
  <${Rail} data=${data} onWhy=${onWhy} />
  ${opened && html`<${NewsDetail} item=${watch.news.find(row => row.id === opened)} close=${() => setOpened(null)} />`}
  ${selected && html`<${Drawer} title=${tr("Past analysis", "历史研判")} onClose=${() => setPast(null)}>
    <div class="stack loose"><${Verdict} advisory=${selected} onEvidence=${see} /><div id="past-evidence"><${Evidence} advisory=${selected} /></div>
      <${Outlook} advisory=${selected} /></div>
  <//>`}`;
}
