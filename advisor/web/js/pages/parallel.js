// Parallel intraday authorisations. Opening, sorting and browsing never sign a strategy.
import { api } from "../api.js";
import { MARK_POLICY } from "../intraday-marks.js";
import { priorityChanges } from "./intraday-commands.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useLayoutEffect, useState } from "../lib.js";
import { Card, Chip, Icon, Modal, toast, useAsync, useClock, useLive, ViewSwitch } from "../ui.js";

const root = "/intraday/portfolios";
const words = (v) => language === "en" ? v?.en : v?.zh;
const cash = (v) => v == null ? "—" : v.toLocaleString(language, { style: "currency", currency: "USD" });
const when = (v) => !v ? "—" : new Date(v * 1000).toLocaleTimeString(language, {
  timeZone: "America/New_York", hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const clock = (s) => new Date((s + 34200) * 1000).toISOString().slice(11,19);
const title = (r) => r.legacy || r.native ? (r.name || t("盯盘交易")) : words(r.grant?.profile?.name || r.profile?.name) || r.key;
const observation = (key) => `#/intraday?tab=portfolio&key=${encodeURIComponent(key)}`;
const url = (key, action) => `${root}/${encodeURIComponent(key)}/${action}`;
const failure = (error) => typeof error?.message === "string" && !error.message.includes("[object")
  ? error.message : t("提交未通过，请刷新后检查资金与授权版本。");
const states = {
  holding: t("持仓中"), entry: t("买入回执待核"), exiting: t("退出回执待核"),
  cancelling: t("等待撤单终态"), closed: t("已平仓"), manual: t("已人工接管"),
  miss: t("未入场"), blocked: t("需立即核实"),
};
const issues = {
  late: t("已错过首次入场时刻"), guard: t("保护条件未能核实"), manual: t("外部成交未计入策略损益"),
  residual: t("退出后仍有余股，请立即到券商核对"), unsettled: t("回执未知，保留资金与股票占用"),
  cancel_blocked: t("无法安全撤单，请立即检查原委托"), checks: t("本批未通过执行检查"),
  conflict: t("同股已被其他策略占用"), suspended: t("交易权限或执行时段已结束，请核对原持仓"),
  partial: t("部分成交已核实"), empty: t("本批未成交"), refused: t("本批被拒绝"),
  book: t("下单时刻盘口锁盘或交叉，未发出委托"), stale: t("下单时刻报价不够新，未发出委托"),
  spread: t("价差过宽或已低于止损线，未发出委托"), ceiling: t("卖一价高于授权限价，未发出委托"),
  depth: t("盘口挂单量或新增成交量不足，未发出委托"), power: t("可用资金不足或无法核实，未发出委托"),
  window: t("已错过本批的下单时间窗"),
};
function badge(row) {
  if (row.legacy || row.native) return row.signed ? t("已单独授权") : row.watching || row.native ? t("逐笔确认") : t("未盯盘");
  if (row.open.some((r) => r.state === "blocked")) return t("需立即核实");
  if (row.grant?.paused) return t("已暂停买入");
  if (row.grant) return row.verified && row.available ? t("已单独授权") : t("已签署，暂不能买入");
  return row.verified ? t("未授权") : t("只读观察");
}

export function usePortfolios() {
  const state = useAsync(() => api.get(root), []);
  const reload = state.reload;
  useLive(["intraday", "settings"], reload);
  useEffect(() => {
    const refresh = () => { if (!document.hidden) reload(); };
    const timer = setInterval(refresh, 7000);
    document.addEventListener("visibilitychange", refresh);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", refresh); };
  }, [reload]);
  return state;
}

function OrderList({ data, refresh, visible, rankAction }) {
  const [draft, change] = useState(null);
  const [pending, wait] = useState(false);
  const { revision, keys } = data.priority;
  const lookup = new Map(data.strategies.map((v) => [v.key, v]));
  const current = draft?.keys || keys;
  const offered = visible.map((v) => v.key);
  const stale = draft && (draft.revision !== revision || keys.length !== current.length ||
    current.some((k) => !lookup.has(k)) || draft.roster !== offered.join(","));
  const ranks = (stale ? keys : current).filter((key) => offered.includes(key));
  useLayoutEffect(() => {
    if (!rankAction) return;
    rankAction.current = (request) => {
      const order = priorityChanges(request, ranks.map((key) => ({ key, name: title(lookup.get(key)) })));
      if (!order) return;
      if (draft || pending) return t("请先保存或放弃当前排序。");
      if (!order.length) return t("无法确定唯一顺序，请列出全部策略的名称或标识，每套只写一次。");
      let index = 0;
      const next = keys.map((key) => offered.includes(key) ? order[index++] : key);
      if (keys.every((k, j) => k === next[j])) return t("当前顺序已符合要求。");
      change({ keys: next, revision, roster: offered.join(",") });
    };
    return () => { rankAction.current = null; };
  });
  const move = (i, step) => {
    const next = [...current];
    // Retain the server's placeholder for an inactive watch at exactly its old rank.
    const a = current.indexOf(ranks[i]), b = current.indexOf(ranks[i + step]);
    [next[a], next[b]] = [next[b], next[a]];
    change(keys.every((k,j) => k === next[j]) ? null : { keys: next, revision, roster: offered.join(",") });
  };
  const save = async () => {
    if (!draft || stale || pending) return;
    wait(true);
    try {
      await api.post(`${root}/priority`, { keys: draft.keys, revision: draft.revision, confirmed: true });
      change(null); refresh(); toast(t("优先级已保存"));
    } catch (e) { toast(failure(e)); refresh(); }
    finally { wait(false); }
  };
  return html`<${Card} icon="layers" title="同股优先级" sub="从上到下优先级递减。调整顺序不会授予交易权限。">
    <div class="stack">
      ${draft && !stale && html`<div class="small muted">以下顺序尚未保存，请核对后再确认。</div>`}
      <ol class="parallel-ranks">
        ${ranks.map((key, i) => html`<li key=${key}>
          <span class="parallel-num">${i + 1}</span>
          <div class="parallel-label"><b>${title(lookup.get(key))}</b>
            <span class="small muted">${lookup.get(key).legacy ? t("原盯盘策略") : key} · ${badge(lookup.get(key))}</span></div>
          <div class="row">
            ${[-1, 1].map((step) => html`<button class="btn" type="button"
              aria-label=${(step < 0 ? t("上移") : t("下移")) + " " + title(lookup.get(key))}
              disabled=${pending || stale || !ranks[i + step]} onClick=${() => move(i, step)}>
              <${Icon} name="chevron" rotate=${step < 0 ? -90 : 90} size=${16} />
              ${step < 0 ? t("上移") : t("下移")}
            </button>`)}
          </div>
        </li>`)}
      </ol>
      ${stale && html`<div role="alert" class="note">列表已经变化，请放弃草稿后重新调整。</div>`}
      <div class="parallel-bar">
        <div class="small muted">只比较已授权且尚未发单的同股机会。已有持仓、已提交的订单和人工逐笔确认优先保留。</div>
        <div class="row wrap">
          ${draft && html`<button class="btn" disabled=${pending} onClick=${() => change(null)}>放弃调整</button>`}
          <button class="btn primary" disabled=${pending || stale || !draft} onClick=${save}>保存优先级</button>
        </div>
      </div>
    </div>
  <//>`;
}

function Groups({ contract, profile, full = false }) {
  return html`<div class="stack tight">
    ${contract.groups.map((r) => {
      const g = profile.groups.find((v) => v.code === r.code);
      return html`<section class="parallel-bound stack tight" key=${r.code}>
        <div class="row wrap"><b>${words(g.label)}</b><span>${cash(r.limit_units / 1e6 / r.divisor)}
          ${r.divisor > 1 && html`<span class="muted"> (${cash(r.limit_units / 1e6)} ÷ ${r.divisor})</span>`}
          ${g.shares != null && html`<span> · ${t`最多 ${g.shares} 股`}</span>`}</span></div>
        <div class="small">${words(g.description)}</div>
        ${full && html`<div class="small stack tight">
          <span>${t("入场窗口（美东）")} ${clock(r.first)}${r.first !== r.last ? " – " + clock(r.last) : ""} · ${t`每日最多 ${r.daily} 次`} ·
            ${r.uses_model ? t("按锁定模型的风险预算") : t("固定预算上限")}</span>
          <span>${r.pricing === "reference" ? t("以策略基准价计算") : t("以首次卖一价计算")}
            · ${t("价格上限加幅")} ${r.ceiling_bp} bp · ${t("点差上限")} ${r.spread_bp} bp ·
            ${t("报价最久")} ${r.decision_age} s</span>
          <span>${t("单批加幅")} ${r.pricing === "ask" ? `${r.clip_bp} bp` : "—"} ·
            ${t("限价预留")} ${r.buffer_bp} bp · ${t("盘口上限")} ${r.depth_pct}% ·
            ${t("新增成交参与上限")} ${r.volume_pct}%</span>
          <span>${t("每批股数上限（按卖一价）")} · ${r.levels.map((v) =>
            `≥ ${cash(v.from_cents / 100)} → ${v.shares}`).join("  /  ")}</span>
          <span>${t`每 ${r.buy_every} 秒尝试买入，最多 ${r.buy_count} 批`} ·
            ${t("计划持有秒数")} ${r.hold_min}${r.hold_min !== r.hold_max ? " – " + r.hold_max : ""}</span>
          <span>${r.lead ? t`提前 ${r.lead} 秒开始退出，每 ${r.sell_every} 秒一批，最晚延至计划结束后 ${r.sell_window} 秒。`
            : t`到时开始退出，每 ${r.sell_every} 秒一批，最晚延至计划结束后 ${r.sell_window} 秒。`}</span>
          ${(r.stop_bp || r.target_bp) ? html`<span>${t("按入场价格上限计算")} ·
            ${t("止损")} ${r.stop_bp ? `−${r.stop_bp / 100}%` : "—"} · ${t("止盈")} ${r.target_bp ? `+${r.target_bp / 100}%` : "—"}。
            用符合条件的成交与此前五秒内的最新有效盘口交叉核实，触发后分批市价卖出。可能低于目标价成交，行情中断可能错过触发。</span>` :
            html`<span>本组按时退出，没有单独的止盈止损。</span>`}
        </div>`}
      </section>`;
    })}
  </div>`;
}

function ConfirmScope({ preview, done, dismiss, Facts }) {
  useClock(1000);
  const [typed, input] = useState("");
  const [password, unlock] = useState("");
  const [ack, accept] = useState(false);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const { profile, contract, funding, account, priority } = preview;
  const left = Math.max(0, Math.floor((preview.deadline - Date.now()) / 1000));
  const submit = async () => {
    if (busy || !password || !ack || typed !== preview.challenge || !left || error) return;
    wait(true);
    try {
      await api.post(url(contract.key, "authorise"), {
        confirmation: preview.confirmation, confirmed: true, answer: typed, password,
      });
      done();
    } catch (e) { fail(failure(e)); }
    finally { unlock(""); wait(false); }
  };
  return html`<${Modal} title="核对并单独授权实盘" onClose=${() => !busy && dismiss()} wide>
    <div class="stack parallel-sheet">
      <div class="note serious"><div>
        <b>${preview.broker} · ••••${account} · ${words(profile.name)}</b>
        <div>确认后，交易台可在你离开页面时向此实盘账户发送订单，直到授权失效或撤销。其他策略的授权内容不变。同股机会按优先级分配，购买力不足时会跳过买入。</div>
      </div></div>
      <${Facts} items=${[[t("同时预留总上限"), cash(funding.capital)], [t("账户留存"), cash(funding.reserve_usd)],
        [t("当日停止新买入的亏损额"), cash(funding.loss_limit)], [t("授权有效至（美东）"), contract.valid_until],
        [t("当前同股顺位"), priority.keys.indexOf(contract.key) + 1], [t("模型训练截至"), contract.trained_through || "—"]]} />
      <div class="small">${words(profile.description)}</div>
      ${contract.disclosure && html`<div class="note">${words(contract.disclosure)}</div>`}
      <${Groups} profile=${profile} contract=${contract} full />
      <div class="stack tight small">
        <b>执行和风险</b>
        <div>仅在美股常规完整交易日使用实时 SIP，整股做多。每天的标的名单由本地签名程序在开盘前冻结。它可以选择机会和预算，交易台按确认的上限核算每批股数。</div>
        <div>${t`每次买入用当日限价单，退出用当日市价单。分批委托等待 ${preview.cancel} 秒仍未完成时，最多请求一次撤余。必须核实原回执才能继续。`}</div>
        <div>${t`每批发送窗口为 ${preview.window} 秒，错过首批不追。提前触发退出时首批另留最多 ${preview.prepare} 秒核验。退出最迟在收盘前 ${contract.close_buffer} 秒结束分批。`}</div>
        <div>${t`若仍有余股，在随后最多 ${preview.grace} 秒内，仅当原回执、持仓和挂单一致，才允许一次兜底市价卖出。可能额外滑点或未成交，最终仍有余股需你接管。`}</div>
        <div>${t`同股机会在发单前最多比较未来 ${preview.conflict} 秒，按届时保存的优先级处理。优先策略若未成交，其他策略也可能错过。`}</div>
        <div>亏损额按当日已实现亏损和最近可核实的持仓浮亏计算。只限制后续买入，无法保证最大损失。多套策略共享购买力，账户留存取较高者。</div>
        <div>保护条件由服务检查，券商没有常驻保护单。重启后不补买。暂停买入会保留原退出权限，撤销授权、换账户、改密码或关闭交易开关会停止全部新操作，包括退出。服务中断或失去撤单权限时，已发出的当日委托可能留到收盘，仍可能成交。</div>
        <div>实盘的核验、发单和回执延迟会改变结果。历史报价不保证成交。</div>
        <div class="muted">${words(profile.limitations)}</div>
        <details><summary>核对来源、签名和授权摘要</summary>
          <div class="stack tight parallel-digests">
            ${[[t("策略代号"), contract.key], [t("程序版本"), contract.source], [t("策略版本"), contract.policy],
               [t("模型权重"), contract.weights], [t("回测快照"), contract.history], [t("签名公钥"), contract.verify_key],
               [t("授权摘要"), preview.terms]].filter(([, v]) => v).map(([k, v]) => html`<div><b>${k}</b> <code>${v}</code></div>`)}
          </div>
        </details>
      </div>
      <label class="day-check"><input type="checkbox" checked=${ack} onChange=${(e) => accept(e.target.checked)} />
        我了解风险，确认以上实盘交易及兜底退出条件。</label>
      <label class="day-field">
        <span>${t("请逐字输入")} <code>${preview.challenge}</code></span>
        <input class="input" autocomplete="off" spellCheck="false" value=${typed} onInput=${(e) => input(e.target.value)} />
      </label>
      <label class="day-field">
        <span>再次输入看板密码</span>
        <input class="input" type="password" autocomplete="current-password" value=${password} onInput=${(e) => unlock(e.target.value)} />
      </label>
      ${(error || !left) && html`<div class="note" role="alert">${error || t("确认已过期，请关闭后重新预览。")}</div>`}
      <div class="parallel-bar"><span class="small muted">${t`剩余 ${left} 秒`}</span>
        <div class="row wrap">
          <button class="btn" disabled=${busy} onClick=${dismiss}>取消</button>
          <button class="btn primary" disabled=${busy || !password || !left || !ack || !!error || typed !== preview.challenge}
            onClick=${submit}>只授权这套策略</button>
        </div>
      </div>
    </div>
  <//>`;
}

function Funding({ row, data, refresh, Facts }) {
  const [values, edit] = useState({ capital: row.profile.capital, reserve_usd: 0, loss_limit: row.profile.capital });
  const [preview, show] = useState(null);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const allowed = data.desk.standing && data.desk.paper === false && data.source &&
    (data.models || !row.contract.groups.some((g) => g.uses_model));
  const fields = [["capital", t("同时预留总上限"), 1, row.profile.capital], ["reserve_usd", t("账户留存"), 0, 1e9],
    ["loss_limit", t("当日停止新买入的亏损额"), 1, +values.capital]];
  const valid = fields.every(([k,,lo,hi]) => String(values[k]).trim() && Number.isInteger(+values[k]) && +values[k] >= lo && +values[k] <= hi);
  const prepare = async () => {
    wait(true); fail("");
    const started = Date.now();
    try {
      const v = await api.post(url(row.key, "preview"), { revision: row.revision,
        funding: Object.fromEntries(fields.map(([k]) => [k, +values[k]])) });
      show({ ...v, deadline: started + v.expires_in * 1000 });
    } catch (e) { fail(failure(e)); }
    finally { wait(false); }
  };
  return html`<div class="stack tight">
    <div class="day-grid">
      ${fields.map(([key, label, min, max]) => html`<label class="day-field">
        <span>${label} · USD</span><input class="input" type="number" step="1" min=${min} max=${max} value=${values[key]}
          onInput=${(e) => edit({ ...values, [key]: e.target.value })} /></label>`)}
    </div>
    <div class="small muted">单笔和股数上限由策略锁定。减少总额只会跳过装不下的机会。亏损额默认与总上限相同，可调低以更早停止买入。</div>
    ${!allowed && html`<div class="note">${data.desk.reason || (!data.desk.standing ? t("请先在设置中核对交易和预授权开关。") :
      !data.source || data.desk.paper !== false ? t("需要实盘账户及实时 SIP。") : t("交易员的决策模型权限已关闭。"))}</div>`}
    ${!valid && html`<div class="note" role="alert">使用整数美元。总额应在策略上限内，留存不小于零，亏损额为正且不超过总额。</div>`}
    ${error && html`<div class="note" role="alert">${error}</div>`}
    <div class="parallel-bar"><span class="small muted">预览只读取账户。核对后再输入确认文字和看板密码才会生效。</span>
      <button class="btn primary" onClick=${prepare} disabled=${busy || !valid || !allowed}>预览独立实盘授权</button></div>
    ${preview && html`<${ConfirmScope} preview=${preview} dismiss=${() => show(null)} Facts=${Facts}
      done=${() => { show(null); refresh(); toast(t("已单独授权")); }} />`}
  </div>`;
}

function Control({ row, position, refresh }) {
  const [action, set] = useState("");
  const [busy, wait] = useState(false);
  const [problem, fail] = useState("");
  const [ticker, type] = useState("");
  const labels = { pause: t("暂停买入"), revoke: t("撤销全部权限"), release: t("核实人工接管") };
  const prompts = {
    pause: t("停止这套策略的所有新买入，包括后续批次。继续核对原委托，按原授权撤余和退出。恢复买入需重新授权。"),
    revoke: t("停止这套策略的所有新委托和撤单，包括已持仓的退出。已发出的订单仍可能成交。请立即到券商核实并接管。"),
    release: t("仅在已撤销授权、原回执已核清且原账户无此股持仓与挂单时，解除占用。外部成交不计入策略损益。"),
  };
  const submit = async () => {
    wait(true); fail("");
    try {
      if (position) await api.post(url("positions", position.id + "/release"),
        { confirmed: true, version: position.version, symbol: ticker });
      else await api.post(url(row.key, "control"), { grant: row.grant.id, action, confirmed: true });
      set(""); refresh();
    } catch (e) { fail(failure(e)); }
    finally { wait(false); }
  };
  const options = position ? ["release"] : row.grant.paused ? ["revoke"] : ["pause", "revoke"];
  return html`<div class="row wrap">
    ${options.map((verb) => html`<button class=${verb === "pause" ? "btn" : "btn danger"}
      onClick=${() => { fail(""); set(verb); }}>${labels[verb]}</button>`)}
    ${action && html`<${Modal} title=${labels[action]} onClose=${() => !busy && set("")}>
      <div class="stack parallel-sheet"><b>${title(row)} · ${row.key}</b>
        <div class="note serious">${prompts[action]}</div>
        ${position && html`<label class="day-field">${t("请输入股票代码")} ${position.symbol}
          <input class="input" value=${ticker} onInput=${(e) => type(e.target.value)} /></label>`}
        ${problem && html`<div class="note" role="alert">${problem}</div>`}
        <div class="row wrap">
          <button class="btn" disabled=${busy} onClick=${() => set("")}>取消</button>
          <button class="btn danger" disabled=${busy || (position && ticker !== position.symbol)} onClick=${submit}>
            ${t("确认")} · ${labels[action]}</button>
        </div>
      </div>
    <//>`}
  </div>`;
}

function Position({ record: r, row, refresh, focused = false }) {
  const active = !["closed","miss","manual"].includes(r.state);
  return html`<details class="parallel-position" open=${focused}>
    <summary><b>${r.symbol}</b><span>${states[r.state] || r.state}</span>
      <span class="small muted">${r.day} · ${when(r.decision)} ET</span>
      <span>${active ? t`回执差额 ${r.left} 股` : r.state === "miss" ? "—" : cash(r.pnl)}</span></summary>
    <div class="stack tight small">
      <div>••••${r.account} · ${r.group} · ${t("预算")} ${cash(r.budget)} · ${t("预留")} ${cash(r.reserved)}</div>
      <div>${t("累计买入")} ${r.bought} · ${t("累计卖出")} ${r.sold} · ${t("买入均价")} ${cash(r.basis)}
        · ${t("已实现损益")} ${cash(r.pnl)}</div>
      ${r.mark_at && html`<div>${t("最近核实买一价")} ${cash(r.mark)} · ${when(r.mark_at)} ET</div>`}
      <div>${t("退出窗口")} ${when(r.exit_start)} – ${when(r.exit_last)} ET
        ${r.trigger && html`<span> · ${r.trigger === "stop" ? t("止损") : t("止盈")}</span>`}</div>
      ${(r.stop || r.target) ? html`<div>${t("止损")} ${r.stop ? cash(r.stop) : "—"} · ${t("止盈")} ${r.target ? cash(r.target) : "—"}</div>` : null}
      ${r.evidence?.price && html`<div>${t("触发成交")} ${when(r.evidence.at)} ET · ${cash(r.evidence.price)}
        · ${t("此前盘口")} ${cash(r.evidence.bid)} / ${cash(r.evidence.ask)}</div>`}
      ${r.issue && html`<div class="note">${issues[r.issue] || r.issue}</div>`}
      ${r.guard_gap && !r.receipt_summary && html`<div class="note serious">保护监测曾中断，部分时段未能核实触发条件。</div>`}
      ${r.children.map((k,i) => html`<div class="parallel-child" key=${k.client}>
        <b>${i+1} · ${k.kind === "fallback" ? t("兜底市价卖出") : k.side === "buy" ? t("限价买入") : t("市价卖出")}</b>
        <span>${when(k.sent)} ET · ${k.status} · ${k.filled}/${k.qty} · ${t("成交均价")} ${cash(k.average)}</span>
        <span>${k.limit && html`<span>${t("限价")} ${cash(k.limit)} · </span>`}
          ${k.cancel && html`<span>${t("撤单请求登记时间")} ${when(k.cancel)} ET</span>`}</span>
        <code>${k.client} · ${k.order || "—"}</code>
      </div>`)}
      ${active && row && !row.grant && html`<${Control} row=${row} position=${r} refresh=${refresh} />`}
    </div>
  </details>`;
}

function Ledger({ row, refresh }) {
  const [offset, page] = useState(0);
  const state = useAsync(() => api.get(`${url(row.key, "ledger")}?offset=${offset}`), [row.key,offset]);
  useLive(["intraday"], state.reload);
  if (state.error) return html`<div class="note">读取交易记录失败。</div>`;
  if (!state.data || state.loading) return html`<span class="spinner"></span>`;
  return html`<div class="stack tight">
    ${!state.data.rows.length && html`<div class="small muted">还没有本策略的执行记录。</div>`}
    ${state.data.rows.map((r) => html`<${Position} key=${r.id} row=${row} record=${r} refresh=${refresh} />`)}
    <div class="row wrap">
      <button class="btn" disabled=${!offset} onClick=${() => page(offset-20)}>上一页</button>
      <button class="btn" disabled=${!state.data.more} onClick=${() => page(offset+20)}>下一页</button>
    </div>
  </div>`;
}

function signalNotice(row, models) {
  if (row.roster_status === "roster_open") return t("新名单尚未就绪，本策略仍有未结仓位或委托，请立即到券商核对。");
  if (!models && row.contract?.groups.some((g) => g.uses_model)) return t("交易员的决策模型权限已关闭。");
  if (row.roster_status === "waiting") return t("正在等待新名单，暂不买入。周一至周五美东 04:00 仍未就绪时会紧急提醒。周末等待名单不推送。");
  if (row.roster_status === "roster") return t("新名单和信号尚未就绪，请检查数据准备进度。");
  return t("当前没有可用的签名信号流，无法新买入。");
}

function Strategy({ row, data, refresh, Facts, observe }) {
  const [history, toggle] = useState(false);
  const [expanded, expand] = useState(false);
  const [funding, configure] = useState(false);
  const { grant, profile, exposure } = row;
  const source = grant || row;
  if (row.legacy || row.native) return html`<${Card} title=${title(row)} icon="clock" sub=${row.native ? t("并行盯盘") : t("原盯盘策略")}
    actions=${html`<${Chip} outline>${badge(row)}<//>`}>
    <div class="parallel-bar"><div class="small">${row.funding && html`<span>${t("单笔上限")} ${cash(row.funding.ticket_usd)}
        · ${t("账户留存")} ${cash(row.funding.reserve_usd)} · ${t("每日亏损上限")} ${cash(row.funding.daily_loss)}</span>`}</div>
      <a class="btn" href="#/intraday?tab=watch">查看盯盘交易</a></div>
    ${(row.watching || row.closed > 0 || row.symbol) && html`<div class="small">
      ${t("当日已平仓")} ${row.closed} · ${t("当日已实现")} ${cash(row.realised)} · ${t("当日亏损合计")} ${cash(row.loss)}
      ${row.symbol && html`<span> · ${t("跟进中")} ${row.symbol}</span>`}</div>`}
  <//>`;
  return html`<${Card} icon="layers" title=${title(row)} sub=${row.key} actions=${html`<div class="row wrap">
    <${Chip} outline>${badge(row)}<//>
  </div>`}>
    <div class="stack">
      ${!row.verified && (grant || row.total || !profile ?
        html`<div class="note">没有可核实的新授权版本。已有仓位按原授权核对，观察数据不能用于下单。</div>` :
        html`<div class="small muted">仅供观察与历史复算，未核实可交易版本。</div>`)}
      ${row.verified && !row.available && html`<div class="note" role="status">${signalNotice(row, data.models)}</div>`}
      ${grant && html`<div class="parallel-bar">
        <div class="small">••••${grant.account} · ${t("授权有效至（美东）")} ${grant.expires} · ${grant.revision.slice(0,12)}</div>
        <${Control} row=${row} refresh=${refresh} />
      </div>`}
      ${(grant || row.total > 0) && html`<div class="stack tight">
        <${Facts} items=${[[t("同时预留总上限"),cash(grant?.funding.capital)], [t("已预留"),cash(exposure.reserved)],
          [t("持仓股数"),exposure.shares], [t("当日已实现"),cash(exposure.realised)],
          [t("持仓浮动"),cash(exposure.unrealised)], [t("当日亏损合计"),cash(exposure.loss)], [t("当日停止新买入的亏损额"),cash(grant?.funding.loss_limit)]]} />
        <div class="small muted">成交以原回执为准，未计实际费用。亏损合计只加总亏损和浮亏，盈利不抵扣。浮动损益按买一价估算，报价超过一分钟后不再显示。</div>
        ${row.open.map((r) => html`<div class="stack tight" key=${r.id}>
          ${r.receipt_summary && html`<div class="note serious" role="alert"><${Icon} name="alert" />
            <div><b>${r.symbol} · ${states[r.state] || r.state}</b>
              <div>${r.receipt_summary}</div>
              ${r.state === "blocked" && html`<div>请立即在券商处理未决风险。</div>`}
            </div>
          </div>`}
          <${Position} row=${row} record=${r} refresh=${refresh} />
        </div>`)}
      </div>`}
      ${source.contract && html`<details class="parallel-terms">
        <summary>${grant ? t("核对已签署条件") : t("查看策略条件")}</summary>
        <${Groups} profile=${source.profile} contract=${source.contract} full />
        ${source.contract.disclosure && html`<div class="note">${words(source.contract.disclosure)}</div>`}
        ${grant && html`<div class="small">${t("账户留存")} ${cash(grant.funding.reserve_usd)}</div>`}
      </details>`}
      <div class="row wrap">
        ${row.verified && !grant && !row.open.length && html`<button class="btn" data-funding-toggle="" aria-expanded=${funding}
          onClick=${() => configure(!funding)}>${funding ? t("收起资金设置") : t("设置资金与授权")}</button>`}
        <button class="btn" aria-expanded=${history} onClick=${() => toggle(!history)}>
          ${history ? t("收起执行记录") : t("查看执行记录")}</button>
        ${profile && (observe ? html`<button class="btn" aria-expanded=${expanded}
          onClick=${() => expand(!expanded)}>${expanded ? t("收起信号与历史") : t("信号与历史")}</button>` :
          html`<a class="btn" href=${observation(row.key)}>观察与回测</a>`)}
      </div>
      ${funding && row.verified && !grant && !row.open.length && html`<${Funding} key=${row.revision}
        row=${row} data=${data} refresh=${refresh} Facts=${Facts} />`}
      ${history && html`<${Ledger} row=${row} refresh=${refresh} />`}
      ${expanded && profile && observe && observe(row.key)}
    </div>
  <//>`;
}

export function Strategies({ Facts, watch, observe, rankAction, native, onProfiles }) {
  const state = usePortfolios();
  const data = state.error ? null : state.data;
  useEffect(() => {
    // Only read-only profiles for the desk's history picker. No grants, balances or live observations.
    onProfiles?.((data?.strategies || []).filter((s) => s.profile?.history && !s.legacy && !s.native)
      .map(({ key, profile: { name, groups, policy, history, start, through, capital } }) => ({
        key, profile: { name, policy, history, start, through, capital, groups: groups.map(({ code, label, limit, shares }) => ({ code, label, limit, shares })) },
      })));
  }, [data, onProfiles]);
  // Research-only marks belong in the history picker. Never hide a prior
  // grant or unresolved holding if someone replaces the profile at its key.
  const rows = data?.strategies.filter((row) => row.legacy ?
    row.watching || row.closed || row.symbol || (observe && watch) :
    row.profile?.policy !== MARK_POLICY || row.grant || row.open?.length || row.total) || [];
  return html`<div class="stack parallel-page" id="day-strategies">
    ${state.error ? html`<div role="alert" class="note">读取授权状态失败，请刷新并到券商检查当日订单。
      <button class="btn small" onClick=${state.reload}>重试</button></div>` :
      !data ? html`<span class="spinner"></span>` : html`
        ${rows.length > 1 && html`<details class="day-rank">
          <summary>同股优先级 · ${rows.map(title).join(" → ")}</summary>
          <${OrderList} data=${data} visible=${rows} refresh=${state.reload} rankAction=${rankAction} />
        </details>`}
        ${rows.map((row) => row.legacy && watch ? watch : row.native && native ? native(row) : html`<${Strategy} key=${row.key} row=${row}
          data=${data} refresh=${state.reload} Facts=${Facts} observe=${observe} />`)}
        ${!rows.length && !watch && html`<div class="small muted">当前没有已接入的策略。</div>`}
      `}
    ${(!data || !rows.some((row) => row.legacy)) && watch}
  </div>`;
}

function AlertRecord({ id }) {
  const { data, error, reload } = useAsync(() => api.get(`${root}/positions/${encodeURIComponent(id)}`), [id]);
  useLive(["intraday", "connected"], reload, 500);
  useEffect(() => {
    const timer = setInterval(reload, 7000);
    return () => clearInterval(timer);
  }, [reload]);
  return html`<${Card} icon="bell" title="提醒对应的执行记录">
    ${error ? html`<div class="note serious" role="alert">无法读取这条记录，请到券商核对订单和持仓。
      <button class="btn small" onClick=${reload}>重试</button></div>` :
      !data ? html`<span class="spinner"></span>` : html`
        <b>${data.strategy}</b>
        ${data.receipt_summary && html`<div class="note serious">${data.receipt_summary}</div>`}
        <${Position} record=${data} focused />`}
  <//>`;
}

export function ParallelPage({ Facts, position }) {
  return html`<div class="day-page stack local-workspace parallel-page">
    <header class="page-head">
      <div><h1 class="page-title">并行策略 <span class="day-beta">Beta</span></h1>
        <p class="page-sub">每套策略独立授权、独立记账。同一账户共享购买力，同一股票只交给一套策略执行。</p></div>
      <div class="row wrap day-buttons"><${ViewSwitch} />
        <a class="btn" href="#/intraday">返回日内交易台</a>
      </div>
    </header>
    ${position && html`<${AlertRecord} key=${position} id=${position} />`}
    <${Strategies} Facts=${Facts} />
  </div>`;
}
