// Plan ideas are ephemeral. Only the reader can transfer a suggestion into an editable draft.
import { api, query } from "./api.js";
import { dateTime, integer, pct, price } from "./format.js";
import { html, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { Icon, Modal } from "./ui.js";

const dollars = (value) => value == null ? "—" : "$" + price(value);
let carried = null;

function Coverage({ data }) {
  const check = data.coverage;
  return html`<div class="small muted stack tight">
    ${data.compared > 0 && html`<div>${data.movers ? t`已比较自选股与 ${data.movers} 异动榜中的 ${data.compared} 只股票`
      : t`已比较 ${data.compared} 只自选股`} · ${data.model}</div>`}
    ${check?.unplanned > 0 && (check.enabled
      ? html`<div>${t`没有计划的股票共 ${check.unplanned} 只，查阅了 ${check.examined} 只的资料，找到可引用来源的有 ${check.sourced} 只。`}</div>`
      : html`<div>当前行情模式或团队的联网权限不支持查证新股票，仅比较已有计划。</div>`)}
    ${check?.excluded > 0 && html`<div>${t`因来源、失效条件或报价未通过检查，已剔除 ${check.excluded} 条建议。`}</div>`}
    ${!data.compared && html`<div>没有足够的资料，未调用模型。</div>`}
  </div>`;
}

function PickSource({ source }) {
  return html`<div class="stack tight">
    <div class="small"><b>${source.kind === "filing" ? t("SEC 披露索引") : t("新闻线索")}</b>
      · ${source.publisher} · ${dateTime(source.published_at)}<br />
      <a href=${source.url} target="_blank" rel="noopener noreferrer">${source.title}</a></div>
    ${source.summary && html`<div class="small muted">${source.summary}</div>`}
  </div>`;
}

function PickEvidence({ pick }) {
  const { source, week, other_sources: others } = pick;
  return html`<div class="pick-evidence stack tight">
    <div><b>失效条件</b> · ${pick.invalidation}</div>
    <${PickSource} source=${source} />
    ${others?.length > 0 && html`<details class="plan-more small">
      <summary>${t`对照本次查到的其他 ${others.length} 条资料`}</summary>
      ${others.map(item => html`<${PickSource} key=${item.ref} source=${item} />`)}
    </details>`}
    <div class="small muted">未核对全文，请打开来源确认。</div>
    <div class="small muted">${week
      ? t`近 5 个交易日（${week.from} 至 ${week.to}）个股 ${pct(week.return_pct)}，SPY ${pct(week.benchmark_pct)}。行情来自 ${week.provider}。`
      : t("缺少同期完整日线，未比较近 5 个交易日的表现。")}</div>
  </div>`;
}

export function Suggestions({ symbol, plan, onTry, onAdded, disabled }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [data, setData] = useState(null);
  const generation = useRef(0);
  const close = () => { generation.current++; setOpen(false); setBusy(false); };
  const ask = async () => {
    const current = ++generation.current;
    setOpen(true); setBusy(true); setError(""); setData(null);
    try {
      const result = await api.post("/plan/suggestions" + query({ symbol, advisory_id: plan?.advisory_id }));
      if (current === generation.current) setData(result);
    } catch (failure) {
      if (current === generation.current) setError(failure.message);
    } finally {
      if (current === generation.current) setBusy(false);
    }
  };
  const add = async (ticker) => {
    setBusy(true);
    try { await api.post("/watchlist", { symbol: ticker }); close(); onAdded(); }
    catch (failure) { setError(failure.message); setBusy(false); }
  };
  const label = symbol ? t("AI 仓位建议") : t("AI 选股");
  return html`<button type="button" class="btn suggest-btn" onClick=${ask} disabled=${busy || disabled}>
    <${Icon} name="spark" size=${15} />${label}</button>
    ${open && html`<${Modal} title=${label} onClose=${close}>
      <div class="small muted">建议仅供试算。保存计划、预授权和下单都需要你另行确认。</div>
      ${busy && html`<span role="status" class="row small"><span class="spinner"></span>正在核对候选和仓位…</span>`}
      ${error && html`<div role="alert" class="note">${error}</div><button type="button" class="btn" onClick=${ask}>重试</button>`}
      ${data && html`<${Coverage} data=${data} />
        ${!data.picks.length && html`<div>目前没有合适的候选。</div>`}
        ${data.picks.map((pick) => html`<div class="proposal-row stack tight" key=${pick.symbol}>
          <div class="row between wrap"><b>${pick.symbol}</b>
            <span class="num">${pick.target_shares ? t`建议持有 ${integer(pick.target_shares)} 股` : pick.advisory_id ? t("暂不增加仓位") : t("仅供跟踪")}</span></div>
          <div>${pick.reason}</div>
          ${pick.source && html`<${PickEvidence} pick=${pick} />`}
          ${pick.target_shares && html`<div class="small">${t`新增 ${integer(pick.additional_shares)} 股，按参考价约 ${dollars(pick.price * pick.additional_shares)}。`}</div>`}
          ${pick.limited && html`<div class="small muted">已按可核实的持仓、资金和风险上限收紧建议。</div>`}
          ${!pick.max_add && pick.advisory_id && html`<div class="small muted">当前计划没有可核实的加仓空间。请查看持仓、挂单、止损和行情时间。</div>`}
          <div class="row between wrap"><span class="small muted">${dollars(pick.price)} · ${pick.as_of ? dateTime(pick.as_of) : t("时间未知")}</span>
            ${onTry ? pick.target_shares && html`<button type="button" class="btn small primary" disabled=${busy || disabled}
                onClick=${() => { onTry(pick.target_shares); close(); }}>带入试算</button>`
              : pick.watched ? html`<a class="btn small" href=${`#/stock/${pick.symbol}?see=plan`}
                  onClick=${() => { carried = pick.target_shares ? { ...pick, until: Date.now() + 120000 } : null; close(); }}>
                  ${pick.target_shares ? t("带入计划试算") : t("查看个股")}</a>`
                : html`<button type="button" class="btn small" disabled=${busy} onClick=${() => add(pick.symbol)}>加入自选并研判</button>`}
          </div></div>`)}`}
    <//>`}`;
}

// Keep the live slider preview in step with analytics.plan._shared_out, including tied remainders.
export function sharePreview(plan, target) {
  const reserved = plan.reserved_shares;
  const available = plan.entries.filter((row) => !["done", "skipped"].includes(row.status)
    && !plan.reserved_steps?.includes(row.id));
  if (!available.length || reserved === null || !Number.isSafeInteger(target) || target < 1) return null;
  const add = Math.max(0, Math.floor(target - plan.budget.held_shares - (reserved || 0)));
  const levels = available.map((row) => row.price ?? plan.price);
  if (levels.some((value) => !(value > 0))) return null;
  const rates = available.map((row, i) => row.weight_pct / levels[i]);
  const total = rates.reduce((a, b) => a + b, 0);
  if (!(total > 0) || rates.some((rate) => !(rate > 0))) return null;
  const counts = rates.map((rate) => Math.floor(add * rate / total));
  const left = add - counts.reduce((a, b) => a + b, 0);
  if (left < 0 || left > counts.length) return null;
  const order = rates.map((rate, i) => ({ i, remainder: Math.round((add * rate / total - counts[i]) * 1e9) }));
  order.sort((a, b) => b.remainder - a.remainder || levels[a.i] - levels[b.i] || a.i - b.i);
  for (const { i } of order.slice(0, left)) counts[i]++;
  const amount = counts.reduce((sum, n, i) => sum + n * levels[i], 0);
  return { add, amount, counts };
}

export function TargetSize({ symbol, plan, busy, apply }) {
  const { target_shares: saved, held_shares: held, held_value: value, cap_value: cap } = plan.budget;
  const committed = plan.reserved_shares || 0;
  const minimum = Math.max(1, Math.ceil(held + committed));
  const base = Math.max(minimum, saved || Math.ceil(plan.total_shares || 0));
  const [edited, edit] = useState(null);
  useEffect(() => {
    if (carried && plan.reserved_shares === 0 && carried.symbol === symbol && carried.advisory_id === plan.advisory_id && carried.until > Date.now()
        && carried.held === held && committed === 0) edit(String(carried.target_shares));
    carried = null;
  }, []);
  const target = edited == null ? base : Number(edited);
  const preview = sharePreview(plan, target);
  const valid = target >= minimum && preview !== null;
  const max = Math.min(Number.MAX_SAFE_INTEGER, Math.max(minimum + 25, base * 2, valid ? target : 0,
    (cap && plan.price) ? Math.ceil(cap / plan.price) : 0));
  const change = (event) => edit(event.currentTarget.value);
  const dirty = edited !== null && (!saved || target !== saved);
  const marketValue = plan.price > 0 && valid ? plan.price * target : null;
  return html`<div class="share-target stack tight">
    <div class="row between wrap"><b>目标持股</b>
      <${Suggestions} symbol=${symbol} plan=${plan} onTry=${(count) => edit(String(count))} disabled=${busy} /></div>
    <div class="share-controls">
      <input type="range" aria-label="目标持股滑块" min=${minimum} max=${max} step="1"
        value=${valid ? target : minimum} disabled=${busy || plan.reserved_shares === null} onInput=${change} />
      <label class="ticket-input"><input type="number" aria-label="目标持股数" inputmode="numeric"
        min=${minimum} max=${Number.MAX_SAFE_INTEGER} step="1" value=${edited ?? base} disabled=${busy} onInput=${change} /><span class="aside">股</span></label>
      <button type="button" class="btn small" disabled=${!valid || busy || (!dirty && saved > 0)}
        onClick=${() => apply(1, 0, target)}>应用股数</button>
    </div>
    <div class="row between wrap small" aria-live="polite">
      <span>${t`已持有 ${held} 股，已预留 ${plan.reserved_shares === null ? "—" : committed} 股`}</span>
      ${valid && html`<b class="num share-total">${t`新增 ${integer(preview.add)} 股，合计约 ${dollars(preview.amount)}`}</b>`}
    </div>
    ${marketValue !== null && html`<div class="small muted">${t`按现价计算，目标持仓总市值约 ${dollars(marketValue)}。`}</div>`}
    ${valid && html`<div class="small muted">${t`各档新增股数为 ${preview.counts.join(" / ")}。按各档买价估算，市价档使用最新价。`}
      ${cap && value + preview.amount + committed * (plan.price || 0) > cap && html`<b>预计超过单股仓位上限。</b>`}</div>`}
    ${!valid && html`<div class="small muted">${!Number.isSafeInteger(target) || target < minimum ? t`请输入至少 ${minimum} 股的整数目标。`
      : t("缺少定价或可用的买入档位，暂时无法试算。")}</div>`}
    ${dirty && html`<div class="small muted">正在试算，原计划仍生效。<button class="ticket-link" type="button" onClick=${() => edit(null)}>放弃试算</button></div>`}
  </div>`;
}

export function BuyRange({ draft, original, reference, onChange }) {
  const level = draft.type === "limit" ? draft.limit_price : reference;
  return html`<div class="ticket-field order-range">
    <input type="range" aria-label="买入股数滑块" min="1" step="1" value=${draft.shares || 1}
      max=${Math.min(Number.MAX_SAFE_INTEGER, Math.max(25, original * 2, draft.shares || 1))} onInput=${onChange} />
    <output class="num small">${level > 0 && draft.shares > 0 ? t`预计合计 ${dollars(level * draft.shares)}` : t("合计金额待定")}</output>
  </div>`;
}
