// Private, authenticated observations. No active-watch heartbeat, imports or trading permissions.
import { api } from "../api.js";
import { html, language, t } from "../i18n.js";
import { checkedMarks, MARK_POLICY } from "../intraday-marks.js";
import { useEffect, useState } from "../lib.js";
import { initialLimits, parseReplay, replay } from "../local-replay.js";
import { Card, Chip, Segmented, useAsync, useClock, ViewSwitch } from "../ui.js";
import { MarkStudy } from "./intraday-marks.js";
import { LocalStudy } from "./local.js";
import { usePortfolios } from "./parallel.js";

const base = "/intraday/portfolio";
const words = (text) => language === "en" ? text.en : text.zh;
const dollars = (x) => x == null ? "—" : x.toLocaleString(language, { style: "currency", currency: "USD" });
const time = (iso) => new Date(iso).toLocaleString(language, {
  timeZone: "America/New_York", hour12: false, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const labels = {
  waiting: t("等待交易时段"), preparing: t("准备数据中"), watching: t("正在观察"),
  closed: t("本日观察结束"), partial: t("记录有缺口"), unavailable: t("数据不可用"),
};
const states = {
  seen: t("发现信号"), planned: t("模拟待入场"), holding: t("模拟持有"), closing: t("模拟退出中"),
  closed: t("模拟已退出"), skip: t("已跳过"), unknown: t("记录不完整"),
};

function Current({ info, Facts }) {
  useClock(1000);
  const { profile, pulse } = info;
  const elapsed = Date.now() - info.requested;
  const stale = !pulse || info.stale || elapsed < 0 ||
    Date.parse(info.server_time) - Date.parse(pulse.written) + elapsed > 45000;
  const rows = pulse?.observations || [];
  const groups = new Map(profile.groups.map((g) => [g.code, words(g.label)]));
  return html`<${Card} icon="clock" title="信号记录" sub=${pulse?.session}
    actions=${html`<${Chip} outline>${stale ? t("更新中断") : labels[pulse.status]}<//>`}>
    <div class="stack">
      ${stale && html`<div role="alert" class="note">未收到有效更新。以下内容若有保留，仅供查阅，不能当作当前状态。</div>`}
      ${pulse && html`<div class=${stale ? "stack tight muted" : "stack tight"}>
        <div class="small muted">${t("最近更新（美东）")} · ${time(pulse.written)}</div>
        ${!stale && html`<div class=${["partial", "unavailable"].includes(pulse.status) ? "note" : "small"}>${words(pulse.message)}</div>`}
        <${Facts} items=${[[t("观察标的"), pulse.universe], [t("收到的记录"), pulse.seen],
          [t("模拟预留"), dollars(pulse.reserved)], [t("本日模拟预留峰值"), dollars(pulse.peak)]]} />
        ${!rows.length && !stale && html`<div class="small muted">当前记录没有组合信号。</div>`}
        ${[...rows].reverse().map((r) => html`<section class="local-detail stack tight">
          <div class="row wrap"><b>${r.symbol}</b><span class="small">${groups.get(r.group)}</span><${Chip} outline>${states[r.state]}<//></div>
          <div class="small muted">${time(r.at)} ET · ${t("模拟预留")} ${dollars(r.reserved)} · ${t("模拟持股")} ${r.shares} · ${t("模拟批次")} ${r.clips}
            ${r.pnl != null && html`<span> · ${t("模拟净损益")} ${dollars(r.pnl)}</span>`}</div>
          ${r.note && html`<div class="small">${words(r.note)}</div>`}
        </section>`)}
      </div>`}
    </div>
  <//>`;
}

export async function verifiedHistory(profile, program) {
  const raw = await api.get(`${base}/history?key=${encodeURIComponent(program)}&revision=${profile.history}`);
  if (profile.policy === MARK_POLICY) return checkedMarks(raw, profile);
  const data = parseReplay(JSON.stringify(raw));
  const groups = new Map(profile.groups.map((g) => [g.code, g]));
  let count = 0;
  for (const d of data.days) for (const idea of d.signals) {
    const g = groups.get(idea.group);
    if (!g || (idea.ready != null && (Math.max(idea.budget, idea.baseline) > Math.round(g.limit * 1e6) ||
        (g.shares != null && idea.shares > g.shares)))) throw new Error("limits");
    count++;
  }
  if (data.source !== "history" || data.capital !== profile.capital || data.start !== profile.start ||
      data.days.at(-1).date !== profile.through || data.days.length !== profile.days || count !== profile.signals)
    throw new Error("history");
  return data;
}

async function loadHistory(profile, program) {
  const data = await verifiedHistory(profile, program);
  if (profile.policy === MARK_POLICY) return { data };
  const stress = replay(data, { ...initialLimits(data), extra: 1 });
  const annual = stress.anniversaries;
  const low = annual.every((r) => r.sr != null && r.days >= 100) ? Math.min(...annual.map((r) => r.sr)) : null;
  return { data, low };
}

function History({ profile, program, Curve, Facts }) {
  const state = useAsync(() => loadHistory(profile, program), [program, profile.history, profile.policy]);
  if (state.error) return html`<div class="note" role="alert">无法核对组合快照与版本，暂停展示回测。</div>`;
  if (!state.data) return html`<div role="status" class="small">正在核对历史快照并逐批复算…</div>`;
  const { data, low } = state.data;
  if (profile.policy === MARK_POLICY) return html`<${MarkStudy} data=${data} profile=${profile} />`;
  return html`<div class="stack">
    <div class="note"><div class="stack tight">
      <div><b>历史模拟，未计入账户。</b> ${words(profile.limitations)}</div>
      <div>${t("买卖各再扣 1 bp 时，周年区间最低夏普")} · <b>${low == null ? "—" : low.toFixed(3)}</b></div>
    </div></div>
    <${LocalStudy} fixed data=${data} Curve=${Curve} Facts=${Facts} />
  </div>`;
}

export function PortfolioPage({ Curve, Facts, params }) {
  const programs = usePortfolios();
  const rows = programs.data?.strategies.filter((s) => !s.legacy && s.profile) || [];
  const key = params.key || rows[0]?.key;
  return html`<div class="day-page stack local-workspace">
    <header class="page-head">
      <div><h1 class="page-title">组合观察 <span class="day-beta">只读</span></h1>
        <p class="page-sub">在这里查看各策略的前向信号和历史模拟。实际委托、资金和授权请在并行策略中核对。</p></div>
      <div class="row wrap day-buttons"><${ViewSwitch} />
        <a class="btn" href="#/intraday">返回日内交易台</a></div>
    </header>
    ${programs.error ? html`<div class="note" role="alert">无法读取组合，请检查登录状态和服务端文件。</div>` :
       !programs.data ? html`<span class="spinner"></span>` : html`
      <div class="parallel-pick" role="navigation" aria-label="选择观察策略">
        ${rows.map((r) => html`<a key=${r.key} class=${`btn${key === r.key ? " primary" : ""}`}
           aria-current=${key === r.key ? "page" : null} href=${`#/intraday?tab=portfolio&key=${encodeURIComponent(r.key)}`}>
           ${words(r.profile.name)} · ${r.key}</a>`)}
      </div>
      ${rows.some((r) => r.key === key) ? html`<${Observer} key=${key} program=${key} Curve=${Curve} Facts=${Facts} />`
        : html`<div class="note" role="alert">没有可读取的策略，请检查组合文件或选择其他策略。</div>`}
    `}
  </div>`;
}

export function Observer({ program, Curve, Facts }) {
  const [tab, set] = useState("now");
  const state = useAsync(async () => {
    const requested = Date.now();
    const value = await api.get(`${base}?key=${encodeURIComponent(program)}`);
    if (value.key !== program) throw new Error("program");
    return { ...value, requested };
  }, [program]);
  useEffect(() => {
    const reload = () => { if (!document.hidden) state.reload(); };
    const interval = setInterval(reload, 10000);
    document.addEventListener("visibilitychange", reload);
    return () => { clearInterval(interval); document.removeEventListener("visibilitychange", reload); };
  }, [state.reload]);
  const info = state.error ? null : state.data;
  const p = info?.profile;
  return html`<div class="day-page stack local-workspace">

    ${!p ? state.error ? html`<div class="note" role="alert">无法读取组合，请检查登录状态和服务端文件。</div>`
       : html`<span class="spinner"></span>` : html`
       <${Card} icon="layers" title=${words(p.name)} sub=${words(p.description)}>
         <div class="stack tight">
           <div class="row wrap"><b>${t("组合模拟上限")} · ${dollars(p.capital)}</b><span class="small muted">${t("历史截至")} ${p.through}</span></div>
           ${p.groups.map((g) => html`<details class="local-detail">
             <summary><b>${g.code} · ${words(g.label)}</b> <span>${dollars(g.limit)} ${g.shares != null && t`最多 ${g.shares} 股`}</span></summary>
             <div class="small">${words(g.description)}</div>
           </details>`)}
           <div class="small muted">${t("策略版本")} ${p.policy.slice(0, 12)} · ${t("快照版本")} ${p.history.slice(0, 12)}</div>
         </div>
       <//>
       <div class="day-nav"><${Segmented} name=${t("组合视图")} value=${tab} onChange=${set}
          options=${[["now", t("前向观察")], ["history", t("历史复算")]]} /></div>
       ${tab === "history"
         ? html`<${History} key=${program + p.history + p.policy} profile=${p} program=${program} Curve=${Curve} Facts=${Facts} />`
         : html`<${Current} info=${info} Facts=${Facts} />`}
    `}
  </div>`;
}
