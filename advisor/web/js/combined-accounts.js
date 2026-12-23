// No extra account is read until the reader asks for a combined view.
import { api } from "./api.js";
import { dateTime, pct, usd } from "./format.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { Card, toast, useAsync, useClock, useLive } from "./ui.js";

const path = "/read-accounts";
const name = row => row.provider === "alpaca" ? "Alpaca" : row.provider === "tradier" ? "Tradier" : row.provider;
const problem = error => toast({ title: error.message, tone: "serious" });

export function ReadAccounts() {
  const list = useAsync(() => api.get(path), []);
  useLive(["settings"], list.reload);
  const [broker, select] = useState("alpaca");
  const [busy, setBusy] = useState(false);
  const add = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    setBusy(true);
    try {
      await api.post(path, Object.fromEntries(new FormData(form)));
      form.reset();
      select("alpaca");
      list.reload();
      toast({ title: t("只读账户已保存，请到概览读取。"), tone: "good" });
    } catch (error) { problem(error); }
    finally { setBusy(false); }
  };
  const remove = async row => {
    if (!confirm(t`移除只读账户“${row.label}”及本地凭据？`)) return;
    try {
      await api.del(`${path}/${row.id}`);
      list.reload();
      toast({ title: t("已移除只读账户"), tone: "good" });
    } catch (error) { problem(error); }
  };
  return html`<${Card} title="只读账户" icon="wallet">
    <div class="stack">
      <div class="small muted">合并持仓和压力测试只在概览里显示，不改变计划、下单或风险预算。最多添加 5 个账户。请尽量使用只读凭据。</div>
      ${list.error?.message}
      ${list.data?.accounts.map(row => html`<div class="row between wrap" key=${row.id}>
        <b style="overflow-wrap:anywhere">${row.label} · ${name(row)}</b>
        <button class="btn small" onClick=${() => remove(row)}>移除</button></div>`)}
      ${list.data?.accounts.length < 5 && html`<form class="stack" autoComplete="off" onSubmit=${add}>
        <label>账户别名<input class="input" name="label" maxLength="40" required /></label>
        <select class="input" name="provider" aria-label="用哪家的账户" value=${broker} onChange=${event => select(event.target.value)}>
          <option value="alpaca">Alpaca</option><option value="tradier">Tradier</option>
        </select>
        <label>${broker === "alpaca" ? "API Key ID" : t("账户编号（可选）")}<input key=${broker} type="password" class="input" name="key" required=${broker === "alpaca"} autoComplete="new-password" /></label>
        <label>${broker === "alpaca" ? "Secret Key" : "Access Token"}<input key=${broker} type="password" class="input" name="secret" required autoComplete="new-password" /></label>
        <div><button class="btn" disabled=${busy}>添加只读账户</button></div>
      </form>`}
    </div>
  <//>`;
}

const issues = { unavailable: t("无法读取美元账户"), stale: t("已过期"), duplicate: t("账户重复"), mode: t("模拟盘和实盘不能合并") };

function Totals({ data }) {
  useClock(1000);
  const stale = data.expires && Date.now() >= Date.parse(data.expires);
  return html`<div class="stack">
    ${data.accounts.map(row => html`<div class="row between wrap" key=${row.id}>
      <b style="overflow-wrap:anywhere">${row.label} · ${name(row)} ${row.paper == null ? "" : row.paper ? t("模拟盘") : t("实盘")}</b>
      <span>${dateTime(row.as_of)} · ${issues[row.status] || usd(row.equity)}</span>
    </div>`)}
    ${stale ? html`<b>读数已过期，请重新读取。</b>` : html`
      ${!data.complete && html`<b>数据不完整，无法给出完整合计。</b>`}
      ${data.equity != null && html`<b>${t`合并净值 ${usd(data.equity)}`}</b>`}
      ${data.stress && html`<div>${t`压力情景下的变动为 ${usd(data.stress.amount)}（${pct(data.stress.pct_of_equity)}），没有止损的持仓按下跌 ${data.drop}% 估算。`}</div>`}
      ${data.missing?.map(message => html`<div class="small muted">${message}</div>`)}
      ${Object.entries(data.positions || {}).map(([symbol, qty]) => html`<div class="row between wrap"><b>${symbol}</b>${t`合计 ${qty} 股`}</div>`)}
      ${Object.entries(data.contracts || {}).map(([contract, qty]) => html`<div class="row between wrap"><b>${contract}</b>${t`合计 ${qty} 张`}</div>`)}
    `}
  </div>`;
}

export function Combined() {
  const state = useAsync(() => api.get(path), []);
  const [requested, setRequested] = useState(0);
  const view = useAsync(() => requested ? api.get(path + "/combined") : Promise.resolve(null), [requested]);
  useLive(["settings", "reconnected"], () => { setRequested(0); state.reload(); });
  if (!state.data?.accounts.length) return null;
  return html`<${Card} title="合并持仓与压力测试" icon="wallet">
    <div class="stack">
      <div class="small muted">仅供查看。交易账户沿用原有止损和买单。只读账户只算持仓，没有计划止损。</div>
      <div class="small muted">同一标的按净数量列出。各账户分别计算风险，读数 5 分钟后过期。</div>
      <div><button class="btn" disabled=${view.loading} onClick=${() => setRequested(Date.now())}>读取并合并</button></div>
      ${requested > 0 && !view.loading && (view.error?.message || (view.data?.accounts.length > 0 && html`<${Totals} data=${view.data} />`))}
    </div>
  <//>`;
}
