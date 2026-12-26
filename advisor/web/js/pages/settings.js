// Settings: data sources, analysis and alert rules, delivery channels, appearance, status.

import { ReadAccounts } from "../combined-accounts.js";
import { api } from "../api.js";
import { useAppearance } from "../appearance.js";
import { dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { useEffect, useState } from "../lib.js";
import { Card, Chip, Empty, Icon, LANGUAGE, LanguageSwitch, PasswordLink, Segmented, Switch, toast, useAsync, useFold, useLive, useMeta, ViewSwitch } from "../ui.js";
import { Field, Outcome, Text, Toggle } from "../settings-form.js";
import { ActivityTable } from "./activity.js";

const THEMES = [["", t("跟随系统")], ["light", t("浅色")], ["dark", t("深色")]];
const PALETTES = [["", t("绿涨红跌")], ["cn", t("红涨绿跌")], ["cvd", t("蓝涨橙跌")]];
const PUBLIC_NEWS = [
  ["google_news", t("Google 新闻"), "google_news_poll_seconds", true],
  ["sec_filings", t("SEC 公告"), "sec_filings_poll_seconds", true],
];
/** The news polled on a clock: the public sources, and each connected market source whose watchlist news
 * is asked for - on while its credentials are saved, or, for one whose plan counts every request, once
 * switched on (it may have a switch and no clock: news read only when asked for). */
const newsPolls = (meta, sources) => [
  ...PUBLIC_NEWS,
  ...Object.entries(meta.providers)
    .filter(([, provider]) => (provider.news_poll || provider.news_switch) && provider.market && !provider.signs_in
      && filledIn({ draft: sources }, provider.market))
    .map(([name, provider]) => [`${name}_news`, provider.capabilities.includes("personal_news") ? t("RTPR 新闻稿") : t`${provider.label} 个股新闻`, provider.news_poll, Boolean(provider.news_switch)]),
];
// More choices than this fit no row of buttons: a list to pick from instead.
const BUTTONS_AT_MOST = 4;

function Pick({ options, value, onChange, name }) {
  return options.length <= BUTTONS_AT_MOST
    ? html`<${Segmented} options=${options} value=${value} onChange=${onChange} name=${name} />`
    : html`<select class="select" style="width: auto" aria-label=${name} value=${value} onChange=${(event) => onChange(event.target.value)}>
        ${options.map(([key, label]) => html`<option value=${key}>${label}</option>`)}</select>`;
}
const NEWS_STREAM_STATES = {
  off: t("待命"), connecting: t("正在连接"), live: t("已连接"), connected: t("连接已建立"),
  busy: t("连接数已满"), refused: t("连接被拒绝"), down: t("等待重连"),
};

/** Edit one settings section locally and save it as a single patch. */
function useSection(settings, section, onSaved, { changedOnly = false } = {}) {
  const [draft, setDraft] = useState(settings[section]);
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft(settings[section]), [settings[section]]);
  const set = (key) => (value) => setDraft((current) => ({ ...current, [key]: value?.target ? value.target.value : value }));
  const save = async (extra, keys) => {
    setSaving(true);
    try {
      if (changedOnly && !keys) keys = Object.keys(draft).filter((key) => draft[key] !== settings[section][key]);
      const values = keys ? Object.fromEntries(keys.map((key) => [key, draft[key]])) : draft;
      const saved = await api.put("/settings", { [section]: { ...values, ...extra } });
      onSaved(saved);
      toast({ title: t("设置已保存"), icon: "check", tone: "good" });
      return saved;
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setSaving(false);
    }
  };
  return { draft, set, save, saving };
}

function SaveBar({ form, children, onSave = () => form.save() }) {
  return html`<div class="row wrap" style="margin-top: 16px; justify-content: flex-end">${children}
    <button class="btn primary" disabled=${form.saving} onClick=${onSave}>保存</button></div>`;
}

/** One field of a provider's credentials, drawn by its kind: plain, a secret, or a private key pasted whole. */
function Credential({ form, field }) {
  const common = { value: form.draft[field.key] ?? "", onInput: form.set(field.key), autocomplete: "off", spellcheck: false };
  return html`<${Field} label=${field.optional ? t`${field.label}（可选）` : field.label} hint=${field.hint} wide=${field.kind === "key"}>
    ${field.kind === "key"
      ? html`<textarea class="input key-text" rows="3" placeholder="-----BEGIN PRIVATE KEY-----" ...${common}></textarea>`
      : html`<input class="input" type=${field.kind === "secret" ? "password" : "text"} placeholder=${field.placeholder} ...${common} />`}<//>`;
}

/**
 * A key pair for signing requests to moomoo. The private half is generated and kept on the server;
 * the public half is shown here once, for the reader to upload where they created the AppKey.
 */
function KeyPair({ role, form, hasKey, onSaved }) {
  const [shown, setShown] = useState("");
  const make = async () => {
    if (hasKey && !confirm(t("已经有一把私钥了。生成新的会替换它：旧公钥对应的 AppKey 将不能再用，需要把新公钥重新上传到 moomoo。继续吗？"))) return;
    try {
      await form.save();  // what is being filled in on this form stays as it is
      const made = await api.post("/connections/moomoo/keypair", { role });
      setShown(made.public_key);
      onSaved(made.settings);
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    }
  };
  return html`<div class="field wide stack tight">
    <div class="row wrap"><button type="button" class="btn small" onClick=${make}><${Icon} name="shield" size=${13} />生成一对密钥</button>
      <span class="small muted">私钥直接存在这台服务器上，不经过浏览器；公钥交给你上传到 moomoo 开放平台的 AppKey 里（签名算法选 Ed25519）。</span></div>
    ${shown && html`<div class="note" style="align-items: flex-start"><${Icon} name="info" /><div class="stack tight grow" style="min-width: 0">
      <div>私钥已保存。把下面这段公钥上传到 moomoo，再把得到的 AppKey ID 填到上面。这段公钥只显示这一次。</div>
      <pre class="key-shown">${shown}</pre>
      <div><button type="button" class="btn small" onClick=${() => copyText(shown)}>复制公钥</button></div>
    </div></div>`}
  </div>`;
}

/** What one provider gives and lacks in a role, and the fields it asks for there. */
function Provider({ provider, role, form, onSaved, state }) {
  const asked = provider[role];
  return html`<div class="provider">
    <div class="row between wrap" style="gap: 6px 12px">
      <div style="font-weight: 650">${provider.label}</div>
      <span class="row wrap small" style="gap: 6px">${state}
        <a href=${provider.link} target="_blank" rel="noopener noreferrer">去哪里拿<${Icon} name="external" size=${12} /></a></span>
    </div>
    <div class="small muted" style="line-height: 1.7">${asked.offers}。${provider.about}。${asked.limits && html`<br /><b>要知道的：</b>${asked.limits}。`}</div>
    ${asked.fields.length > 0 && html`<div class="form-grid">${asked.fields.map((field) => html`
      <${Credential} key=${field.key} form=${form} field=${field} />
      ${field.kind === "key" && html`<${KeyPair} key=${`${field.key}-pair`} role=${role} form=${form} hasKey=${Boolean(form.draft[field.key])} onSaved=${onSaved} />`}`)}
    </div>`}
  </div>`;
}

const filledIn = (form, asked) => asked.fields.every((field) => field.optional || form.draft[field.key]);

const ROUTES = {
  market: [t("主报价与交易核价"), t("自动选择已接入的行情源"), t("用于现价、计划判断和订单核价。延迟或参考报价不能触发订单。")],
  history: [t("日线、周线和月线"), t("跟随主报价"), t("同时用于技术指标、基准和行业比较。")],
  intraday: [t("分钟线和小时线"), t("跟随日线来源"), t("载入历史分时图，并在每个周期结束后校对。")],
  chart_stream: [t("实时分时 K 线"), t("沿用分时源已有的成交推送"), t("只更新图表。跨源推送只计算接通后的数据，价格推送不含成交量。")],
  options: [t("期权研究"), t("跟随主报价"), t("研究用的期权链。期权委托仍向主报价源核价。")],
  movers: [t("美股异动榜"), t("跟随主报价"), t("助理按需查询涨跌幅榜，部分来源还提供活跃榜。")],
};

function eligible(provider, task, draft) {
  if (!provider.capabilities.includes(task)) return false;
  const rule = provider.requires[task];
  if (!rule) return true;
  const value = String(draft[rule.key] || "").trim().toLowerCase();
  if (typeof rule.values === "number") return Number(value) >= rule.values;
  return rule.values.length ? rule.values.includes(value) : Boolean(value);
}

function Routes({ form, status, connected }) {
  const meta = useMeta();
  const { draft, set } = form;
  const label = (key) => key === "demo" ? t("模拟行情") : meta.providers[key]?.label || t("未接入");
  const choose = (role, key) => {
    if (role === "market") {
      set("market_pinned")(Boolean(key));
      if (!key) return;
    }
    set(role)(key);
  };
  const active = status?.routes?.active || {};
  const stream = status?.chart_stream;
  const routes = Object.entries(ROUTES).map(([role, [title, auto, hint]]) => {
    const selected = role === "market" && !draft.market_pinned ? "" : draft[role];
    const choices = connected.filter(([, provider]) => eligible(provider, role, draft));
    const absent = selected && selected !== "off" && !choices.some(([key]) => key === selected);
    const problem = status?.routes?.problems[role];
    const current = label(active[role]);
    const usage = meta.providers[selected || active[role]]?.usage?.[role];
    return html`<div class="field source-choice" key=${role}>
      <div class="row between wrap"><label for=${`source-${role}`}>${title}</label>
        ${status && html`<span class="small muted">${active[role] ? t`当前使用 ${current}` : t("未启用")}</span>`}</div>
      <select class="select" id=${`source-${role}`} value=${selected} onChange=${(event) => choose(role, event.target.value)}>
        <option value="">${auto}</option>
        <option value="off">关闭</option>
        ${absent && html`<option value=${selected} disabled>${label(selected)}（不可用）</option>`}
        ${choices.map(([key, provider]) => html`<option value=${key} key=${key}>${provider.label}</option>`)}
      </select>
      <div class="hint">${hint}</div>
      ${usage && html`<div class="small">${usage}</div>`}
      ${problem && html`<div class="small down">${problem}</div>`}
    </div>`;
  });
  return html`<div class="stack">
    <div><h2>按用途选择数据源</h2><div class="small muted">填好凭证或完成授权后即可选择。指定来源不可用时，该项会暂停，直到重新接入或改选。</div></div>
    <div class="form-grid">${routes}</div>
    ${status && html`<div class="row wrap small muted">
      ${active.market && active.market !== "demo" && html`<${Chip} icon="info">${status.routes.quotes_pending
        ? t("主报价权限待核实") : status.routes.execution_quotes ? t("可核对股票报价") : t("主报价仅供参考")}<//>`}
      ${active.options && active.market && active.market !== "demo" && !status.routes.quotes_pending && html`<span>${status.routes.options_pending
        ? t("主报价源的期权核价权限待核实") : status.routes.execution_options ? t("主报价源可核对期权报价") : t("期权链仅用于研究，主报价源不能核对期权委托。")}</span>`}
      ${active.broker && active.broker !== "demo" && html`<span>${status.routes.clock ? t`交易时段由 ${label(status.routes.clock)} 提供` : t("当前组合无法核实交易时段，不能下单。")}</span>`}
      ${stream && html`<${Chip} icon="chart">${stream.label} · ${CHART_STATES[stream.state] || t("状态未知")}<//>`}
      ${stream?.last > 0 && html`<span>上次收到图表推送 ${dateTime(stream.last * 1000)}</span>`}
      ${stream && !!(stream.unavailable || stream.over_limit || stream.invalid) && html`<span>部分股票未订阅，请检查权限和数量上限。</span>`}
    </div>`}
  </div>`;
}

function SourceCheck({ status, dirty, reloadStatus }) {
  const [choice, setChoice] = useState("");
  const [result, setResult] = useState(null);
  const [testing, setTesting] = useState(false);
  const checks = Object.entries(status?.source_checks || {});
  const selected = checks.some(([key]) => key === choice) ? choice : checks[0]?.[0];
  const label = (key) => key.startsWith("news.") ? t("新闻") : key.startsWith("calendar.") ? t("财报日历")
    : key === "intraday" ? t("15 分钟线") : ROUTES[key][0];
  useEffect(() => setResult(null), [selected, dirty, status?.source_checks?.[selected]]);
  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      const outcome = await api.post(`/settings/test-source?task=${encodeURIComponent(selected)}`);
      setResult({ ok: outcome.ok, text: outcome.detail });
      reloadStatus();
    } catch (error) {
      setResult({ ok: false, text: error.message });
    } finally {
      setTesting(false);
    }
  };
  if (!selected) return null;
  return html`<div class="stack tight source-check">
    <label class="label" for="test-source">分项测试</label>
    <div class="row wrap">
      <select class="select" id="test-source" value=${selected} onChange=${(e) => setChoice(e.target.value)} disabled=${testing}>
        ${checks.map(([key, provider]) => html`<option value=${key} key=${key}>${label(key)} · ${provider}</option>`)}
      </select>
      <button class="btn" onClick=${test} disabled=${testing || dirty}>${testing && html`<span class="spinner"></span>`}测试此项</button>
      <span role="status">${result?.ok && html`<b>所选项目已验证</b>`}<${Outcome} result=${result} /></span>
    </div>
    <div class="small muted">${dirty ? t("先保存设置，再测试已启用的来源。") : t("只读查询 AAPL 或异动榜，会占用接口额度。推送状态见上方，不会另开连接。")}</div>
  </div>`;
}

const CHART_STATES = { ...NEWS_STREAM_STATES, connected: t("连接已建立"), subscribed: t("已订阅，等待数据"), live: t("已收到行情") };

/** Where prices, option chains and news come from. These credentials read; they are not the account's. */
export function Sources({ settings, onSaved, status, session, reloadStatus }) {
  const meta = useMeta();
  const form = useSection(settings, "sources", onSaved, { changedOnly: true });
  const providers = Object.entries(meta.providers);
  const keyed = providers.filter(([, provider]) => provider.market && !provider.signs_in);
  const filled = keyed.filter(([, provider]) => filledIn(form, provider.market));
  const connected = [...filled];
  const oauth = providers.filter(([, provider]) => provider.market && provider.signs_in && provider.capabilities.includes("stock"));
  connected.push(...oauth.filter(([name]) => status?.[name]?.market?.connected));
  // What is saved decides where a card stands, so that one being filled in does not move under the cursor.
  // One that signs in stands with them once it has signed in, lapsed or not: it is still the one set up.
  const listed = providers.filter((entry) => keyed.includes(entry) || oauth.includes(entry));
  const saved = listed.filter(([name, provider]) => provider.signs_in
    ? Boolean(status?.[name]?.market?.configured) : filledIn({ draft: settings.sources }, provider.market));
  const others = listed.filter((entry) => !saved.includes(entry));
  const polls = newsPolls(meta, form.draft);
  const [feedsOpen, toggleFeeds] = useFold("settings.feeds");
  const enabledNews = polls.filter(([source]) => form.draft[source]).length;
  const calendars = connected.filter(([name, provider]) => provider.capabilities.includes("calendar")
    && (eligible(provider, "calendar", form.draft) || form.draft[`${name}_calendar`]));
  if (status?.robinhood?.connected) calendars.push(["robinhood", meta.providers.robinhood]);
  const dirty = Object.keys(form.draft).some((key) => form.draft[key] !== settings.sources[key]);
  const card = ([name, provider]) => html`<${Provider} key=${name} provider=${provider} role="market" form=${form} onSaved=${onSaved}
    state=${filledIn(form, provider.market) && html`<${Chip} icon="check">${!provider.market.fields.length ? t("可用") : provider.market.fields.some(({ key }) => form.draft[key] !== settings.sources[key]) ? t("已填写") : t("已保存")}<//>`} />`;
  const now = !status ? null : status.data_mode === "none" ? ["info", t("当前：未接入")]
    : status.data_mode === "simulated" ? ["info", t("当前：模拟行情（演示模式）")]
    : status.errors.quotes ? ["alert", t`当前：${status.market.label}（连接失败）`]
    : status.routes?.quotes_pending ? ["info", t`行情：${status.market.label}`]
    : ["check", status.market.feeds.stocks
      ? t`当前：${status.market.label} · 股票 ${status.market.feeds.stocks}` : t`当前：${status.market.label}`];
  // What the refresh interval decides depends on how prices arrive right now, and so does how soon a line of a plan is judged.
  const pace = !status ? "" : status.stream?.state === "live"
    ? t("实时推送已接通，盘中越线后数秒内判断。此间隔用于补读报价，推送中断时按此频率判断。")
    : status.stream ? t("推送未接通，按此间隔刷新和判断到价，最多延迟一个刷新周期。")
    : t("主报价按此间隔刷新和判断到价，最多延迟一个刷新周期。图表推送不会改变判断时间。");
  return html`<${Card} title="行情与新闻数据" icon="chart"
    sub="行情凭证只读，券商账户单独接入。"
    actions=${now && html`<${Chip} icon=${now[0]}>${now[1]}<//>`}>
    <div class="stack loose">
      <div class="stack">
        <div><h2>接入数据源</h2>
          <div class="small muted">选择数据商填写凭证并保存，再分项测试。保存不代表已验证，测试只核实所选项目。</div>
          <div class="small muted">SIP 汇集多家交易所的股票报价，OPRA 提供美国上市期权的综合行情。</div></div>
        <div class="provider-list">${[...saved, ...others].map(([key, provider]) => provider.signs_in
          ? html`<details key=${key} class=${status?.[key]?.market?.reauthorize ? "provider-option attention" : "provider-option"}>
            <summary>${provider.label}${status && html`<${SignIn} state=${status[key]?.market} />`}</summary>
            <${BrokerOAuth} name=${key} provider=${provider} role="market"
              state=${status?.[key]?.market} locked=${session.auth_required} onChanged=${reloadStatus} />
          </details>`
          : html`<details key=${key} class="provider-option">
            <summary>${provider.label}${filledIn(form, provider.market) && html`<${Icon} name="check" size=${15} />`}</summary>
            ${card([key, provider])}
          </details>`)}</div>
      </div>
      <${SourceCheck} status=${status} dirty=${dirty} reloadStatus=${reloadStatus} />
      <${Routes} form=${form} status=${status} connected=${connected} />
      <hr class="divider" style="margin: 0" />
      <div class="row wrap between">
        <button type="button" class="btn" aria-expanded=${feedsOpen} aria-controls="feed-options" onClick=${toggleFeeds}>
          <${Icon} name="chevron" size=${14} rotate=${feedsOpen ? 90 : 0} />新闻、财报日历与刷新频率
        </button>
        <span class="small muted">${t`已选 ${enabledNews} 个新闻来源`}</span>
      </div>
      ${!feedsOpen && form.draft.rtpr_news && form.draft.rtpr_pipeline && html`<div class="small muted">
        已选择 RTPR 入库与研判，请展开核对许可范围。
      </div>`}
      <div class="stack loose" id="feed-options" hidden=${!feedsOpen}>
        <div class="stack">
          <div><h2>新闻来源（多选）</h2>
            <div class="small muted">每个来源可单独开关。定时采集的间隔以秒为单位，查询会占用各自的额度。</div></div>
          <div class="form-grid">
            ${polls.map(([source, label, interval]) => {
              const provider = meta.providers[source.slice(0, -5)];
              const on = form.draft[source];
              const allowed = !provider || eligible(provider, "news", form.draft);
              const push = provider?.capabilities.includes("news_push");
              const personal = provider?.capabilities.includes("personal_news");
              return html`<div class="field source-toggle" key=${source}>
                <div class="row between">
                  <span class="label">${label}</span>
                  <${Switch} checked=${on} disabled=${!allowed && !on} onChange=${form.set(source)} label=${t`采集 ${label}`} />
                </div>
                ${!allowed ? html`<div class="small muted">请先填写支持新闻的套餐。</div>`
                 : interval && (!personal || form.draft.rtpr_pipeline) ? html`<div class="row between wrap">
                    <label class="small muted" for=${interval}>查询间隔（秒）</label>
                    <input class="input" id=${interval} name=${interval} type="number" min="1" step="1" inputmode="numeric"
                      value=${form.draft[interval] ?? ""} onInput=${form.set(interval)} disabled=${!on} /></div>`
                 : html`<div class="small muted">${push ? t("新闻推送和历史回补") : personal ? t("仅供个人在新闻页查看，不入库，不参与研判或下单。") : t("仅按需查询")}</div>`}
                ${personal && on && html`<${Toggle} form=${form} name="rtpr_push" label="接收 RTPR 提醒"
                  hint="标题只随提醒推送到达。要让新闻稿参与研判和事件狙击，请开启此项。同一密钥只能连接一次，开启后会断开其他客户端。" />`}
                ${personal && on && html`<${Toggle} form=${form} name="rtpr_pipeline" label="RTPR 入库与研判"
                  hint="默认开启，与其他新闻来源一样入库、初筛和研判，缺标题时只存索引。RTPR 标准条款限制自动化交易、留存与转发，用途是否在许可范围内由你自行确认。关闭后仅供个人在新闻页阅读，已入库记录保留。" />`}
                ${on && provider?.capabilities.includes("shared_news_push") && html`<${Toggle}
                  form=${form} name=${`${source}_push`} label="同时接收实时新闻"
                  hint="需 Premium 权限，与图表共用一条连接。定时查询继续运行。" />`}
              </div>`;
            })}
          </div>
        </div>
        ${calendars.length > 0 && html`<div class="stack">
          <div><h2>财报日历（多选）</h2>
            <div class="small muted">合并各家列出的日期并保留分歧。关闭后仍可根据公司公告估算。</div></div>
          <div class="row wrap">${calendars.map(([name, provider]) => html`<${Toggle} key=${name}
            form=${form} name=${`${name}_calendar`} label=${provider.label}
            hint=${status?.routes?.problems[`${name}_calendar`] || provider.usage?.calendar} />`)}</div>
        </div>`}
        <hr class="divider" style="margin: 0" />
        <div class="form-grid">
          <${Text} form=${form} name="quote_poll_seconds" label="盘中行情刷新间隔（秒）" type="number" hint=${pace} />
          <${Text} form=${form} name="backfill_days" label="新加股票时回补新闻的天数" type="number" />
          <${Text} form=${form} name="sec_user_agent" label="SEC 访问标识" wide
            hint="SEC 要求自动化访问声明联系方式。加入你的邮箱（如 “MyDesk/1.0 me@example.com”）后才能读取公告正文，否则只能看到公告类型。" />
        </div>
      </div>
    </div>
    <div class=${dirty ? "source-save changed" : ""}><${SaveBar} form=${form}>
      ${dirty && html`<span class="small muted">数据源设置尚未保存</span>`}
    <//></div>
  <//>`;
}

/** Signing in at Robinhood: it sends the browser back to this machine, or the reader pastes where it tried to go. */
function Robinhood({ provider, state, locked, selected, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [loginUrl, setLoginUrl] = useState("");
  const [returned, setReturned] = useState("");
  useEffect(() => {
    if (state?.since) {
      setLoginUrl("");
      setReturned("");
    }
  }, [state?.since]);
  const run = async (work, done) => {
    setBusy(true);
    try {
      await work();
      if (done) toast({ title: done, icon: "check", tone: "good" });
      await onChanged();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious", sticky: true });
    } finally {
      setBusy(false);
    }
  };
  const begin = () => run(async () => {
    const { url } = await api.post("/connections/robinhood");
    setLoginUrl(url);
    window.open(url, "_blank", "noopener");
  });
  const finish = () => run(async () => { await api.put("/connections/robinhood", { returned }); setLoginUrl(""); setReturned(""); }, t("已接入 Robinhood"));
  const leave = () => confirm(selected
    ? t("断开 Robinhood？看板将停止读取这个账户、关闭下单并作废预授权。助理也将无法查询 Robinhood。")
    : t("断开 Robinhood？助理将无法再查询 Robinhood。"))
    && run(async () => { await api.del("/connections/robinhood"); setLoginUrl(""); setReturned(""); }, t("已断开 Robinhood"));
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  return html`<div class="provider">
    <div class="row between wrap" style="gap: 6px 12px">
      <div style="font-weight: 650">${provider.label}</div>
      <span class="row wrap small" style="gap: 6px">
        ${state?.connected ? html`<${Chip} icon="check">${state.tools != null ? t`已登录 · 助理可用 ${state.tools} 个查询工具` : t("已登录")}<//>` : html`<${Chip}>未登录<//>`}
        <a href=${provider.link} target="_blank" rel="noopener noreferrer">它是什么<${Icon} name="external" size=${12} /></a></span>
    </div>
    <div class="small muted" style="line-height: 1.7">${provider.about}。
      ${selected ? provider.broker.offers : t("助理可以查询授权范围内的资料，供你研究。选中并保存 Robinhood 后，看板使用授权范围内唯一启用且允许代理交易的 Agentic 账户。该账户是实盘，没有模拟盘。")}
      ${selected && html`<br />${provider.broker.limits}。`}</div>
    ${state?.detail && html`<div class="note"><${Icon} name="alert" /><div>${state.detail}</div></div>`}
    ${!locked && !state?.connected && html`<div class="small muted">登录后看板能读取你在 Robinhood 的所有账户。请先 <${PasswordLink}>设置访问密码<//>。</div>`}
    <div class="row wrap">
      <button type="button" class="btn small primary" disabled=${busy || !locked} onClick=${begin}><${Icon} name="link" size=${13} />${state?.connected ? t("重新登录并授权") : t("登录 Robinhood 并授权")}</button>
      ${state?.connected && html`<button type="button" class="btn small danger" disabled=${busy} onClick=${leave}>断开</button>`}
    </div>
    ${loginUrl && html`<div class="note" style="align-items: flex-start"><${Icon} name="info" /><div class="stack tight grow" style="min-width: 0; line-height: 1.7">
      <div>若未自动跳转，请 <a href=${loginUrl} target="_blank" rel="noopener noreferrer">打开 Robinhood 登录页</a>。授权后将返回 <code>http://localhost:${location.port || 80}/…</code>：${local
        ? t("看到“已接入”后，回到这里刷新。")
        : t("当前为远程访问。回调页可能无法打开，请将地址栏中的完整网址粘贴到下方。")}</div>
      <div class="row wrap"><input class="input grow" style="min-width: 220px" placeholder="http://localhost:…/api/connections/robinhood/callback?code=…" value=${returned}
        onInput=${(event) => setReturned(event.target.value)} spellcheck=${false} />
        <button type="button" class="btn small primary" disabled=${busy || !returned.trim()} onClick=${finish}>完成连接</button></div>
    </div></div>`}
  </div>`;
}

/** How a sign-in stands, said alike on its card and on the folded title over it. */
const signedIn = (state) => state?.connected ? t("已登录") : state?.reauthorize ? t("需要重新授权") : t("未登录");

/** The title of a folded sign-in says how it stands, so that one that has lapsed is seen without opening it. */
function SignIn({ state }) {
  const icon = state?.connected ? "check" : state?.reauthorize ? "alert" : "";
  return html`<span class="provider-state">${icon && html`<${Icon} name=${icon} size=${14} />`}${signedIn(state)}</span>`;
}

/** Authorize each role with the registered callback and paste back the one-time address. */
function BrokerOAuth({ name, provider, role, state, locked, onChanged }) {
  const ts = name === "tradestation";
  const [replaceCreds, setReplaceCreds] = useState(false);
  const [draft, setDraft] = useState({});
  const [returned, setReturned] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const edit = !state?.configured || replaceCreds;
  const route = `/connections/${name}/${role}`;
  const change = (field) => (event) => setDraft({ ...draft, [field]: event.target.value });
  const run = async (task) => {
    setBusy(true);
    try {
      await task();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious", sticky: true });
    } finally {
      setBusy(false);
    }
  };
  const begin = () => run(async () => {
    const opened = await api.post(route, edit ? draft : {});
    setUrl(opened.url);
    setReturned("");
    setDraft({});
  });
  const finish = () => run(async () => {
    await api.put(route, { returned });
    setReturned("");
    setUrl("");
    setDraft({});
    setReplaceCreds(false);
    await onChanged();
  });
  const leave = () => confirm(role === "broker"
    ? (ts ? t("断开 TradeStation 券商授权？若当前使用该账户，下单与预授权会关闭。")
      : t("断开 Schwab 券商授权？若当前使用该账户，下单与预授权会关闭。"))
    : (ts ? t("断开 TradeStation 行情授权？") : t("断开 Schwab 行情授权？"))) && run(async () => {
      await api.del(route);
      setReturned("");
      setUrl("");
      setDraft({});
      setReplaceCreds(false);
      await onChanged();
    });
  return html`<div class="provider stack">
    <div class="row between wrap">
      <b>${provider.label}</b>
      <span class="row wrap small" style="gap: 6px">
        <${Chip}>${signedIn(state)}<//>
        <a href=${provider.link} target="_blank" rel="noopener noreferrer">${ts ? "TradeStation API v3" : "Schwab Trader API"}<${Icon} name="external" size=${12} /></a>
      </span>
    </div>
    <div class="small muted">${provider.about}。 ${provider[role].offers}。 ${provider[role].limits}。</div>
    ${ts
      ? html`<div class="small muted">访问令牌会自动续期。授权失效时需重新登录 TradeStation。</div>`
      : html`<div class="small muted">访问令牌会自动续期。刷新令牌最长有效 7 天，到期后必须重新登录 Schwab。</div>`}
    ${ts && state?.connected && html`<div class="small muted">${state.environment === "live" ? t("已授权实盘环境") : t("已授权模拟盘环境")}</div>`}
    ${state?.connected && state.refresh_until && html`<div class="small muted">重新授权期限：${dateTime(state.refresh_until)}</div>`}
    ${!locked ? html`<div class="small muted"><${PasswordLink}>${ts ? t("先给看板设置访问密码，再接入 TradeStation。") : t("先给看板设置访问密码，再接入 Charles Schwab。")}<//></div>` : html`
      ${edit && !url && html`<div class="form-grid">
        <${Field} label="App Key"><input class="input" value=${draft.app_key || ""} onInput=${change("app_key")} autocomplete="off" /><//>
        <${Field} label="App Secret"><input class="input" type="password" value=${draft.app_secret || ""} onInput=${change("app_secret")}
          autocomplete="new-password" /><//>
        <${Field} label=${ts ? t("已注册的回调地址") : t("HTTPS 回调地址")} wide><input class="input" type="url"
          placeholder=${ts ? "http://localhost:8080" : "https://127.0.0.1:8182"}
          value=${draft.callback || ""} onInput=${change("callback")} spellcheck=${false} autocomplete="off" /><//>
        ${ts && html`<${Field} label="TradeStation 环境"><${Pick} name="TradeStation 环境"
          options=${[["sim", t("模拟盘")], ["live", t("实盘")]]} value=${draft.environment || "sim"}
          onChange=${(environment) => setDraft({ ...draft, environment })} /><//>`}
        ${role === "broker" && html`<${Field} label="账户尾号"
          hint=${ts ? t("有多个 TradeStation 账户时，填写要使用的四位尾号。") : t("有多个 Schwab 账户时，填写要使用的四位尾号。")}><input class="input" inputmode="numeric"
          maxlength="4" value=${draft.account_tail || ""} onInput=${change("account_tail")} autocomplete="off" /><//>`}
      </div>`}
      <div class="row wrap">
        ${!url && html`<button type="button" class="btn small primary" disabled=${busy || (edit && !(draft.app_key && draft.app_secret && draft.callback))}
          onClick=${begin}>${state?.configured ? t("重新登录并授权") : ts ? t("开始 TradeStation 授权") : t("开始 Schwab 授权")} </button>`}
        ${state?.configured && !url && html`<button type="button" class="btn small" disabled=${busy}
          onClick=${() => { setReplaceCreds(!replaceCreds); setDraft({}); }}>${replaceCreds ? t("使用已保存的应用资料") : t("更换应用资料或账户")}</button>
          <button type="button" class="btn small danger" disabled=${busy} onClick=${leave}>断开</button>`}
      </div>
      ${url && html`<div class="note stack">
        ${ts
          ? html`<div><a href=${url} target="_blank" rel="noopener noreferrer">打开 TradeStation 授权页</a>，登录并授权。浏览器跳转后，把地址栏里的完整地址粘贴到此处。回调页面打不开时也可以复制地址。</div>`
          : html`<div><a href=${url} target="_blank" rel="noopener noreferrer">打开 Schwab 授权页</a>，登录并授权。浏览器跳转后，把地址栏里完整的 HTTPS 地址粘贴到此处。回调页面打不开时也可以复制地址。</div>`}
        <${Field} label="授权后的完整地址" wide><input class="input" type="password" value=${returned} autocomplete="off" spellcheck=${false}
          onInput=${(event) => setReturned(event.target.value)} /><//>
        <div class="row wrap"><button type="button" class="btn small primary" disabled=${busy || !returned.trim()} onClick=${finish}>完成连接</button>
          <button type="button" class="btn small" disabled=${busy} onClick=${() => { setUrl(""); setReturned(""); }}>取消</button></div>
      </div>`}
    `}
  </div>`;
}

/** What reading the account found: whose it is, paper or live, and the end of its number where there is one. */
const accountFound = ({ broker, paper, account: tail }) => paper
  ? tail ? t`读到了 ${broker} 模拟盘账户（尾号 ${tail}）` : t`读到了 ${broker} 模拟盘账户`
  : tail ? t`读到了 ${broker} 实盘账户（尾号 ${tail}）` : t`读到了 ${broker} 实盘账户`;

/** The account in use, as the brokerage card's chip names it. */
const accountInUse = (account) => !account ? t("当前：未接入")
  : account.paper
    ? account.number_tail ? t`当前：${account.broker} · 模拟盘账户（尾号 ${account.number_tail}）` : t`当前：${account.broker} · 模拟盘账户`
    : account.number_tail ? t`当前：${account.broker} · 实盘账户（尾号 ${account.number_tail}）` : t`当前：${account.broker} · 实盘账户`;

/** Whose account is read and traded in: one broker, with credentials of its own. */
function WebullVerification({ save, refresh }) {
  const [busy, setBusy] = useState(false);
  const [state, setState] = useState(null);
  const note = {
    PENDING: t("请在 5 分钟内打开 Webull App 并授权，再检查验证结果。"),
    NORMAL: t("Webull App 验证成功。"),
    NOT_REQUIRED: t("这组 Webull 凭证无需两步验证。"),
    NONE: t("还没请求验证。"),
    INVALID: t("Webull 验证已失效，请重新请求。"),
    EXPIRED: t("Webull 验证已过期，请重新请求。"),
  };
  const verify = async (begin) => {
    setBusy(true);
    setState(null);
    try {
      if (!await save()) return;
      const result = await api.post(`/connections/webull/verification?begin=${begin}`);
      setState({ ok: result.state === "NORMAL" || result.state === "NOT_REQUIRED", text: note[result.state] });
      if (result.state === "NORMAL" || result.state === "NOT_REQUIRED") refresh();
    } catch (error) {
      setState({ ok: false, text: error.message });
    } finally {
      setBusy(false);
    }
  };
  return html`<div class="row wrap">
    <button type="button" class="btn" disabled=${busy} onClick=${() => verify(true)}>请求 Webull App 验证</button>
    <button type="button" class="btn" disabled=${busy} onClick=${() => verify(false)}>检查 Webull 验证结果</button>
    <${Outcome} result=${state} />
  </div>`;
}

export function Broker({ settings, onSaved, status, reloadStatus, session }) {
  const meta = useMeta();
  const form = useSection(settings, "broker", onSaved);
  const [result, setResult] = useState(null);
  const [testing, setTesting] = useState(false);
  const choices = Object.entries(meta.providers).filter(([, provider]) => provider.broker);
  const chosen = meta.providers[form.draft.provider];
  const listen = chosen?.capabilities.includes("order_stream") && `${form.draft.provider}_order_stream`;
  const save = () => form.save(undefined, [
    "provider", ...(chosen?.broker.fields || []).map(({ key }) => key), ...(listen ? [listen] : []),
  ]);
  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      const saved = await save();
      if (!saved) return;
      const outcome = await api.post("/settings/test-broker");
      setResult({ ok: outcome.ok, text: outcome.ok ? accountFound(outcome) : outcome.detail });
    } catch (error) {
      setResult({ ok: false, text: error.message });
    } finally {
      setTesting(false);
    }
  };
  const account = status?.account;
  return html`<${Card} title="券商账户" icon="wallet"
    sub="读取净值与持仓，提交你确认的订单。"
    actions=${status && html`<${Chip} icon=${account ? "check" : "info"}>${accountInUse(account)}<//>`}>
    <div class="stack loose">
      <div class="row between wrap broker-choice"><span><span class="label">用哪家的账户</span>
        <div class="small muted">只能选择一个交易账户。切换将关闭下单并作废所有预授权，请核对新账户后重新开启。</div></span>
        <${Pick} name="用哪家的账户" options=${[["", t("不接入")], ...choices.map(([name, provider]) => [name, provider.label])]} value=${form.draft.provider} onChange=${form.set("provider")} /></div>
      ${chosen && (["schwab", "tradestation"].includes(form.draft.provider)
        ? html`<${BrokerOAuth} key=${form.draft.provider} name=${form.draft.provider} provider=${chosen} role="broker"
            state=${status?.[form.draft.provider]?.broker} locked=${session.auth_required} onChanged=${reloadStatus} />`
        : chosen.signs_in
        ? html`<${Robinhood} provider=${chosen} state=${status?.robinhood} locked=${session.auth_required}
            selected=${settings.broker.provider === form.draft.provider} onChanged=${reloadStatus} />`
        : html`<${Provider} key=${form.draft.provider} provider=${chosen} role="broker" form=${form} onSaved=${onSaved} />`)}
      ${listen && html`<${Toggle} form=${form} name=${listen} label="接收券商订单更新"
        hint="占用一个账户推送连接。收到更新时重读账户，断线后仍会定期查询。" />`}
      ${form.draft.provider === "webull" && html`<${WebullVerification} save=${save} refresh=${reloadStatus} />`}
      ${(status?.errors.account || status?.errors.broker) && html`<div class="note"><${Icon} name="alert" /><div>${status.errors.account || status.errors.broker}</div></div>`}
      ${account && !account.paper && html`<div class="note"><${Icon} name="alert" /><div>这是实盘账户：开启“从看板提交订单”后，你确认的订单会用真钱成交。</div></div>`}
      <${SaveBar} form=${form} onSave=${save}><${Outcome} result=${result} /><span class="grow"></span>
        <button class="btn" onClick=${test} disabled=${testing || form.saving || !chosen}>${testing && html`<span class="spinner"></span>`}保存并读取账户</button><//>
    </div>
  <//>`;
}

/** One row per task on the opencodex channel: which model does it, how hard it thinks, how it has been doing. */
function EventSettings({ settings, onSaved }) {
  const events = useSection(settings, "events", onSaved, { changedOnly: true });
  const cap = events.draft.daily_cents;
  return html`<${Card} title="事件监测" icon="eye" sub="共享预算按美东自然日重置。线索留在事件页，订单在个股计划中另行确认。"
    actions=${html`<a href="#/events" class="btn small">查看监测</a>`}>
    <div class="stack">
      <${Toggle} form=${events} name="enabled" label="启用事件监测"
        hint="关闭后暂停全部线索监测，并作废根据新来源签署的授权。原有 SEC 和 RTPR 授权另行管理。" />
      <${Toggle} form=${events} name="automatic" label="自动跟踪计划里的待定事件"
        hint="计划师可组合监测方式。只跟踪当前计划，处理或更换计划后结束。单独暂停的监测保留暂停状态。" />
      <${Toggle} form=${events} name="paid" label="允许预算内付费调用"
        hint="使用已配置且有明确费率的快模与检索。没有费用回执时继续占用预留额度。额度用尽后保留免费来源。" />
      <${Toggle} form=${events} name="native_search" label="用已有订阅联网查证"
        hint="仅使用可核验的 OpenCodex 订阅直连，最多每天 12 次。会消耗订阅额度，不转按量付费。" />
      <div class="form-grid">
        <${Field} label="共用日上限（美元）" hint="0 至 5 美元，适用于新增监测、加查和取证。已有服务的固定费用另计。">
          <input class="input" type="number" min="0" max="5" step="0.01" value=${cap === "" ? "" : cap / 100}
            onChange=${(e) => events.set("daily_cents")(e.target.value === "" ? "" : Math.round(Number(e.target.value) * 100))} /><//>
        <${Text} form=${events} name="brave_api_key" type="password" label="Brave Search API Key"
          hint="可选，每次检索按 0.005 美元预留。不填时可使用已开启的 Google 新闻，收录时间可能较晚。" />
      </div>
      <div class="small muted">公开检索词会交给所选服务。请勿填写账户、交易细节或任何密钥。</div>
      <${SaveBar} form=${events} />
    </div>
  <//>`;
}

function Rules({ settings, onSaved }) {
  const analysis = useSection(settings, "analysis", onSaved);
  const alerts = useSection(settings, "alerts", onSaved);
  const [times, setTimes] = useState(settings.alerts.digest_times.join(", "));
  useEffect(() => setTimes(settings.alerts.digest_times.join(", ")), [settings.alerts]);
  const saveAlerts = () => alerts.save({ digest_times: times.split(/[,，\s]+/).filter((slot) => /^\d{1,2}:\d{2}$/.test(slot)).map((slot) => slot.padStart(5, "0")) });
  // The rules as they are in force, in a line each: what a folded card says.
  const analysed = [
    t`新闻重要度到 ${settings.analysis.deep_threshold} 才做深度分析`,
    t`每天最多 ${settings.analysis.daily_deep_limit} 次`,
    settings.analysis.review_days > 0 ? t`没有新闻时每 ${settings.analysis.review_days} 天复评` : t("不做定期复评"),
  ].join(" · ");
  const digests = settings.alerts.digest_times.join(t("、"));
  const alerted = [
    t`重要度到 ${settings.alerts.min_importance} 才推送`,
    digests ? t`简报 ${digests}` : t("简报 不发"),
    settings.alerts.quiet_enabled ? t`免打扰 ${settings.alerts.quiet_start}–${settings.alerts.quiet_end}` : t("没有设免打扰"),
  ].join(" · ");
  return html`<div class="grid halves" style="align-items:start">
    <${Card} title="分析规则" icon="target" sub="什么时候值得动用深度分析" fold="settings.analysis" summary=${analysed}>
      <div class="form-grid">
        <${Text} form=${analysis} name="deep_threshold" label="触发深度分析的新闻重要度" type="number" hint="0–100，越低越敏感、调用越多" />
        <${Text} form=${analysis} name="debounce_seconds" label="等待同一事件更多报道（秒）" type="number" />
        <${Text} form=${analysis} name="fresh_hours" label="只自动分析多少小时内的新闻" type="number" />
        <${Text} form=${analysis} name="daily_deep_limit" label="每日深度分析上限" type="number"
          hint="止损触发、计划里的事件和你自己发起的研判不受这个上限限制" />
        <${Text} form=${analysis} name="review_days" label="无新闻时每隔几天复评" type="number" hint="0 表示关闭" />
        <${Text} form=${analysis} name="anomaly_move_pct" label="触发异动分析的单日涨跌（%）" type="number" />
        <${Text} form=${analysis} name="anomaly_volume_ratio" label="触发异动分析的放量倍数" type="number" />
        <${Text} form=${analysis} name="dossier_notes" label="背景档案带多少条要点" type="number"
          hint="每次分析都会带上背景档案。超过这个数就自动合并精简，被替换的要点归档保存、可以恢复" />
      </div>
      <${Toggle} form=${analysis} name="weigh_news" label="新消息先对照现有计划"
        hint="重要新闻到来时，先让一个快的模型判断它对现有计划意味着什么：只是旧闻重提或不影响计划的，记下理由、不再做深度研判；说明了计划里某件事结果的，计划往下走一步并通知你；计划没有预料到的新情况，照常重新研判。关闭后每条重要新闻都会触发一次深度研判。" />
      <${Toggle} form=${analysis} name="wider_evidence" label="把季度变化、同行与大盘交给分析师"
        hint="研判会读到季度变化、同行及行业 ETF 的比较、大盘环境和个股异动。关闭后仍会计算和显示，只是不交给分析师。" />
      <${Toggle} form=${analysis} name="comparison_research" label="自动查找同行与行业 ETF"
        hint="Agent 用公开资料补齐空白项，并保留理由和来源。手动保存过的项目不会被覆盖。" />
      <${SaveBar} form=${analysis} onSave=${() => analysis.save({ web_research: undefined })} />
    <//>
    <${Card} title="提醒规则" icon="bell" sub="什么时候值得打扰你" fold="settings.alerts" summary=${alerted}>
      <p class="small muted">按美东日期，周末和美股全天休市日只推送正常的日内建仓、平仓结果。其他提醒保留在看板，不弹窗、不补发。提前收市日照常提醒。</p>
      <div class="form-grid">
        <${Text} form=${alerts} name="min_importance" label="推送的最低重要度" type="number" hint="低于它只记录在看板里" />
        <${Text} form=${alerts} name="urgent_importance" label="紧急提醒的重要度" type="number" hint="交易日的紧急提醒不受免打扰和冷却限制" />
        <${Text} form=${alerts} name="cooldown_minutes" label="同一股票的提醒冷却（分钟）" type="number" />
        <${Text} form=${alerts} name="daily_model_budget_usd" type="number" label="每日模型预算（美元）"
          hint="按美东自然日和 API 标价估算，达到预算每天提醒一次。可在模型页设置暂停。填 0 关闭预算。" />
        <${Text} form=${alerts} name="timezone" label="时区" placeholder="America/New_York" hint="免打扰与简报时间按此时区计算" />
        <${Field} label="定时简报时间" hint="用逗号分隔，例如 08:30, 16:30。周末和美股休市日不发。">
          <input class="input" value=${times} onInput=${(event) => setTimes(event.target.value)} /><//>
        <div class="stack tight" style="justify-content:flex-end"><${Toggle} form=${alerts} name="quiet_enabled" label="免打扰时段" /></div>
        <${Text} form=${alerts} name="quiet_start" label="免打扰开始" type="time" />
        <${Text} form=${alerts} name="quiet_end" label="免打扰结束" type="time" />
      </div>
      <div class="row" style="margin-top:16px; justify-content:flex-end"><button class="btn primary" disabled=${alerts.saving} onClick=${saveAlerts}>保存</button></div>
    <//>
  </div>`;
}

function Choice({ form, name, label, hint, options }) {
  return html`<${Field} label=${label} hint=${hint}>
    <select class="select" value=${form.draft[name]} onChange=${form.set(name)}>
      ${Object.entries(options).map(([key, text]) => html`<option key=${key} value=${key}>${text}</option>`)}</select><//>`;
}

/** How the operating plan fits the reader's day: when they can act, and what happens at its key dates. */
function Plan({ settings, onSaved }) {
  const meta = useMeta();
  const form = useSection(settings, "plan", onSaved);
  const scheduled = form.draft.availability === "scheduled";
  const days = form.draft.act_days || [];
  const toggleDay = (day) => form.set("act_days")(days.includes(day) ? days.filter((other) => other !== day) : [...days, day]);
  const judging = form.draft.checkpoint_mode !== "remind";
  const saved = settings.plan;
  const summary = [
    saved.availability === "anytime" ? t("盘中随时可以操作") : t`只在固定时间操作（${saved.act_time}）`,
    { remind: t("关键节点：只提醒"), judge: t("关键节点：到点由系统判断"), both: t("关键节点：提前提醒，到点由系统判断") }[saved.checkpoint_mode]
      || t`关键节点：${saved.checkpoint_mode}`,
    t`单只股票的风险预算 ${saved.risk_budget_pct}%`,
    t`带止损时仓位上限 ${saved.position_max_pct}%`,
  ].join(" · ");
  return html`<${Card} title="计划与节点" icon="clock" sub="计划按你能操作的时间来制定；到了关键时间点，由系统提醒你或替你判断"
    fold="settings.plan" summary=${summary}>
    <div class="stack loose">
      <div class="stack">
        <div><div style="font-weight: 650">我什么时候能手动操作</div>
          <div class="small muted" style="margin-top: 2px">分析师会把手动步骤排在你方便的时间，或提供预授权、提前挂单的选择。到价提醒会在操作时间前汇总。止损触发后立即记入看板，普通止损提醒仍受个股静音和免打扰设置限制。系统尝试执行预授权后，无论是否提交，结果都记为紧急提醒，休市日只在看板显示。</div></div>
        <div class="form-grid">
          <${Choice} form=${form} name="availability" label="操作频率" options=${meta.plan.availability} />
          ${scheduled && html`<${Text} form=${form} name="act_time" label="通常在几点操作" type="time" hint=${t`按提醒规则里的时区（${settings.alerts.timezone}）`} />`}
          ${scheduled && html`<${Field} label="哪几天" wide hint="例如只在周二、周四晚上看盘，就只勾这两天">
            <div class="row wrap" style="gap: 6px">${Object.entries(meta.plan.weekdays).map(([day, name]) => html`
              <button type="button" key=${day} class=${`btn small ${days.includes(day) ? "primary" : ""}`} aria-pressed=${days.includes(day)}
                onClick=${() => toggleDay(day)}>${name}</button>`)}</div><//>`}
        </div>
      </div>
      <hr class="divider" style="margin: 0" />
      <div class="stack">
        <div><div style="font-weight: 650">关键时间节点怎么处理</div>
          <div class="small muted" style="margin-top: 2px">计划里的财报、议息、解禁这类日子，都写成一件事和它的两三种结果，每种结果之后怎么做也写在计划里。提醒会写清要判断什么、各种结果各自怎么做。系统替你判断时只给结论和建议，订单仍然由你确认。</div></div>
        <div class="form-grid">
          <${Choice} form=${form} name="checkpoint_mode" label="到时怎么办" options=${meta.plan.checkpoint_modes} />
          <${Text} form=${form} name="lead_minutes" label="提前多少分钟提醒" type="number" hint="1–240；操作清单也按这个提前量发" />
          ${judging && html`<${Choice} form=${form} name="judge_by" label="由谁判断" options=${meta.plan.judges}
            hint="指标快而且不花模型调用；需要读新闻才能回答的问题只能交给模型" />`}
          <div class="stack tight" style="justify-content:center"><${Toggle} form=${form} name="break_quiet_hours" label="可以打破免打扰"
            hint="关掉后，免打扰时段内的普通计划提醒只记在看板。开启也不会解除个股静音。" /></div>
        </div>
      </div>
      <hr class="divider" style="margin: 0" />
      <div class="stack">
        <div><div style="font-weight: 650">一只股票最多让账户亏多少</div>
          <div class="small muted" style="margin-top: 2px">按计划的止损位算：跌到那里，这只股票的亏损不该超过账户净值的这个比例。超过时，分析师会被要求先说明怎么把风险降下来（减仓，或者买保护）；计划没有回答的话，研判结论和个股页都会标出来。</div></div>
        <div class="form-grid">
          <${Text} form=${form} name="risk_budget_pct" label="单只股票的风险预算（净值的 %）" type="number" hint="0.5–100" />
          <${Text} form=${form} name="position_max_pct" label="带止损时单只股票的仓位上限（净值的 %）" type="number"
            hint="10–100。止损把亏损限定住了，仓位就可以大一些：评级最高的公司用这个数，评级越低按比例越小，并且不超过风险预算在止损位允许的仓位。没有止损的计划仍按规则原来的上限（最高 10%）" />
        </div>
      </div>
      <${SaveBar} form=${form} />
    </div>
  <//>`;
}

/** The dashboard's password, and the switch that lets a confirmed ticket reach the broker. */
function ReaderTokens() {
  const { data, error, reload } = useAsync(() => api.get("/reader-tokens"), []);
  const [name, setName] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const change = async (id) => {
    setBusy(true);
    try {
      if (id) {
        await api.del(`/reader-tokens/${id}`);
        setToken("");
      } else {
        const result = await api.post("/reader-tokens", { name: name.trim() });
        setToken(result.token);
        setName("");
      }
      reload();
    } catch (problem) {
      toast({ title: problem.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy(false);
    }
  };
  return html`<div class="stack">
    <strong>只读令牌</strong>
    <div class="small muted">让自己的程序读取研判、计划和提醒的摘要。修改或取消访问密码后，所有令牌都会失效。</div>
    ${error && html`<div role="alert">${error.message}</div>`}
    ${token ? html`<div class="stack tight">
      <label>令牌只显示这一次，请复制并妥善保存。
        <input class="input" readonly value=${token} onFocus=${(event) => event.target.select()} />
      </label>
      <button class="btn" onClick=${() => setToken("")}>已保存，隐藏令牌</button>
    </div>` : html`<div class="row wrap">
      <input class="input" style="flex:1 1 12rem;min-width:0" maxlength="48" placeholder="令牌名称" aria-label="令牌名称"
        value=${name} onInput=${(event) => setName(event.target.value)} />
      <button class="btn" disabled=${busy || !name.trim()} onClick=${() => change()}>创建只读令牌</button>
    </div>`}
    ${(data || []).map((row) => html`<div key=${row.id} class="row wrap">
      <div style="flex:1 1 12rem;overflow-wrap:anywhere"><strong>${row.name}</strong>
        <div class="small muted">${t`创建于 ${dateTime(row.created_at)}`} · ${row.last_used_at ? t`上次使用于 ${dateTime(row.last_used_at)}` : t("尚未使用")}</div>
      </div>
      <button class="btn" disabled=${busy} onClick=${() => change(row.id)}>吊销令牌</button>
    </div>`)}
  </div>`;
}

function Access({ settings, onSaved, status, session, onSessionChanged }) {
  const meta = useMeta();
  const trading = useSection(settings, "trading", onSaved);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [proof, setProof] = useState("");
  const [busy, setBusy] = useState(false);
  const locked = session.auth_required;
  const account = status?.account;
  // The night session as the server has it for this account: whether the broker trades it, what
  // stands in the way, and the orders on file the switch would reach.
  const night = useAsync(() => api.get("/trading/night").catch(() => null),
    [settings.broker.provider, settings.trading.standing, settings.trading.overnight]);
  const reached = night.data?.affected || [];
  // Switching the night on goes with the list that was shown: the server throws the switch only
  // if that is still what it reaches, and otherwise the new list is shown.
  const saveTrading = async () => {
    const nightAsked = trading.draft.overnight && !settings.trading.overnight;
    const saved = await trading.save(nightAsked ? { overnight_seen: night.data?.seen } : undefined,
      Object.keys(trading.draft).filter((key) => trading.draft[key] !== settings.trading[key]));
    if (!saved) night.reload();
  };
  // Nobody is signed in when a first password is set, so on a dashboard that already holds brokerage
  // keys the server asks for the secret key as proof that the account's owner is the one setting it.
  const held = meta.providers[settings.broker.provider];
  const owned = held?.broker.fields.find((field) => field.kind !== "text");  // what only the account's owner could type
  const needsProof = !locked && Boolean(owned && settings.broker[owned.key]);
  const [tokenGeneration, setTokenGeneration] = useState(0);
  const changePassword = async (password) => {
    setBusy(true);
    try {
      await api.post("/password", { current, new: password, proof });
      setProof("");
      toast({ title: password ? t("访问密码已生效") : t("访问密码已取消，下单同时关闭"), icon: "check", tone: "good" });
      setCurrent("");
      setNext("");
      await onSessionChanged();
      setTokenGeneration((n) => n + 1);
      onSaved(await api.get("/settings"));
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setBusy(false);
    }
  };
  const secret = (value, setValue, label, hint) => html`<${Field} label=${label} hint=${hint}>
    <input class="input" type="password" autocomplete="new-password" value=${value} onInput=${(event) => setValue(event.target.value)} /><//>`;
  return html`<${Card} title="访问与下单" icon="shield" sub="设置访问密码后才能开启下单。"
    actions=${html`<${Chip} icon=${locked ? "check" : "info"}>${locked ? t("已设访问密码") : t("未设访问密码")}<//>`}>
    <div class="stack loose">
      ${!session.password_managed_here
        ? html`<div class="muted">访问密码由环境变量 ADVISOR_PASSWORD 设定，要修改请改那里并重启服务。</div>`
        : html`<div class="stack">
          <div class="form-grid">
            ${locked && secret(current, setCurrent, t("当前密码"))}
            ${secret(next, setNext, locked ? t("新密码") : t("设置访问密码"), t("至少 8 个字符。之后打开看板需要先输入它"))}
            ${needsProof && secret(proof, setProof, `${held.label} ${owned.label}`, t("看板已接入券商账户：第一次设密码要再填一次它，确认是账户的主人在设置"))}
          </div>
          <div class="row wrap" style="justify-content:flex-end">
            ${locked && html`<button class="btn" disabled=${busy || !current} onClick=${() => changePassword("")}>取消密码</button>`}
            <button class="btn primary" disabled=${busy || next.length < 8 || (locked && !current) || (needsProof && !proof)} onClick=${() => changePassword(next)}>
              ${locked ? t("修改密码") : t("设置密码")}</button>
          </div>
        </div>`}
      <hr class="divider" style="margin: 0" />
      <div class="stack">
        ${locked ? html`<${ReaderTokens} key=${tokenGeneration} />` : html`<div class="small muted">设置访问密码后才能创建只读令牌。</div>`}
        <hr class="divider" />
        <div><div style="font-weight: 650">从看板提交订单</div>
          <div class="small muted" style="margin-top: 2px">拟单需你确认后才会提交。预授权订单按约定条件自动提交。更换账户后，下单开关自动关闭。</div></div>
        ${meta.demo && html`<div class="note"><${Icon} name="alert" /><div>演示模式不下单，下面的开关打开了也不会发单。</div></div>`}
        <div class="form-grid">
          <div class="stack tight" style="justify-content:center"><${Toggle} form=${trading} name="enabled" label="允许提交订单"
            hint=${!locked ? t("需要先设置访问密码") : !account ? t("还没有接入读得到的券商账户")
              : account.paper ? t`订单进入 ${account.broker} 模拟盘账户` : t`订单进入 ${account.broker} 实盘账户`} /></div>
          <${Text} form=${trading} name="max_order_pct" label="单笔买入上限（占账户净值 %）" type="number" hint="防手误：超过这个比例的买单会被服务端拒绝" />
        </div>
        ${account && !account.paper && !meta.demo && html`<div class="note"><${Icon} name="alert" /><div>当前接入的是实盘账户，提交的订单会用真钱成交。</div></div>`}
        <hr class="divider" style="margin: 0" />
        <div><div style="font-weight: 650">预授权：条件满足时自动提交</div>
          <ul class="trade-terms">
            <li>每笔订单需你确认，可随时撤销。到价或节点判断有结果时，自动提交一次。</li>
            <li>提交前按最新账户复核。复核失败不提交，并立即通知你。</li>
            <li>新计划沿用相同条件和订单时，预授权继续有效。步骤变更或取消、更换密钥、到期都会作废并通知你。</li>
            <li>期权开仓预授权不等价位，常规交易时段开盘后提交。</li>
            <li>日内后台交易另需逐套授权。关闭下单或预授权会停止并行策略的买入、撤单和退出。已发订单仍可能成交，请在券商核对。</li>
          </ul></div>
        <div class="form-grid">
          <div class="stack tight" style="justify-content:center"><${Toggle} form=${trading} name="standing" label="允许预授权"
            hint=${trading.draft.enabled ? t("开启后仍需确认具体订单") : t("需要先开启“允许提交订单”")} /></div>
          <${Text} form=${trading} name="standing_days" label="预授权默认有效天数" type="number" hint="1–60 天，到期失效" />
          <div class="field wide"><${Toggle} form=${trading} name="standing_on_model" label="模型的判断也可以触发预授权"
            hint="无可读指标时由模型判断，可能误判或受新闻误导。关闭时仅提醒，不发单。" /></div>
        </div>
        <hr class="divider" style="margin: 0" />
        <div><div style="font-weight: 650">事件狙击（测试版）</div>
          <div class="small muted" style="margin-top: 2px">从个股计划自动起草，逐个核对事件条件和限价单，再由你确认预授权。公司 8-K、SEC 民事诉讼公告或 RTPR 新闻稿标题须有直接证据，且初判和独立复核一致才可触发。10-Q 和 10-K 仍可在独立复核完成前按初判提交，若复核先完成且未确认同一走向则不提交。各事件至多提交一笔已确认的限价单。</div></div>
        <div class="field wide"><${Toggle} form=${trading} name="standing_on_source" label="允许事件狙击"
          hint="需要先开启“允许预授权”。关闭后，生效中的事件狙击授权立即作废。" /></div>
        <div class="field wide"><${Toggle} form=${trading} name="standing_on_media" label="允许双媒体核实后执行"
          hint="默认关闭。只接受你逐项签署的事件。两家可信机构须在 5 分钟内各自独立报道同一事实，逐篇初判和复核一致才可提交。媒体可能出错，关闭后此类授权作废。" /></div>
        <div class="field wide"><${Toggle} form=${trading} name="standing_on_wire" label="RTPR 标题单独触发"
          hint="需要先开启“允许事件狙击”，并在新闻来源中开启 RTPR 入库与提醒。开启后，RTPR 推送的新闻稿标题经初判与复核均符合你签署的核对清单，即提交对应走向预先确认的限价单。标题没有正文可核对。RTPR 标准条款限制把数据用于自动化交易，用途是否在许可范围内由你自行确认。关闭或更换账户后，此类授权全部作废。" /></div>
        <div class="form-grid">
          <${Choice} form=${trading} name="source_judge" label="判读模型" options=${meta.source_judges}
            hint="决策模型在模型页选择。标准模型通过 OpenCodex 判读，每个“是”或“否”须附逐字引文。更换判读模型或决策模型型号后，相关事件狙击授权需重新确认。" />
          <${Choice} form=${trading} name="source_shadow" label="影子判读" options=${{ "": t("不用"), ...meta.source_judges }}
            hint="另一个模型判读同一份公告，结果记录在事件狙击卡片和团队页，仅供对照。" />
        </div>
        ${trading.draft.standing && !meta.demo && html`<div class="note"><${Icon} name="alert" /><div>开启后，即使你不在场，看板也会自动提交已预授权的订单。建议先用模拟盘验证。</div></div>`}
        ${night.data?.overnight && html`<hr class="divider" style="margin: 0" />
        <div><div style="font-weight: 650">夜盘：美东时间 20:00 到次日 4:00</div>
          <ul class="trade-terms">
            <li>周日晚至周五凌晨，盘前盘后预授权也可在夜盘自动提交，无需再次确认。仅限买入和止盈限价线，止损不执行。</li>
            <li><b>已挂出的盘前盘后限价单仍可在夜盘成交。</b>关闭只停止夜盘发新单，已有挂单需自行撤销。更换账户后自动关闭。</li>
          </ul>
          <details class="trade-method"><summary>夜盘如何判断到价</summary>
            每分钟读取一次 Blue Ocean 实时行情，需开通权限。券商须确认处于夜盘，当晚成交价与最近几分钟更新的买卖报价均达到条件，提交前还会再次核对。
          </details></div>
        <div class="form-grid">
          <div class="field wide"><${Toggle} form=${trading} name="overnight" label="夜盘里也执行预授权"
            hint=${night.data.reason || (trading.draft.standing ? t("已经在案的盘前盘后预授权会一起生效") : t("需要先开启“允许预授权”"))} /></div>
        </div>
        ${trading.draft.overnight && html`<div class="note"><${Icon} name="alert" /><div>
          ${settings.trading.overnight ? t`现在夜盘里也会执行的在案预授权有 ${reached.length} 条。` : t`保存后，下面 ${reached.length} 条在案的预授权在夜盘到价时也会发出，不再另行确认。`}
          ${reached.map((line) => html`<div class="small" key=${line}>· ${line}</div>`)}
        </div></div>`}`}
        <hr class="divider" style="margin: 0" />
        <div><div style="font-weight: 650">从看板提交期权委托</div>
          <ul class="trade-terms">
            <li>仅提交已确认的当日限价单。开仓可当场确认或预授权，平仓只能当场确认。</li>
            <li>支持保护性看跌、看跌价差、领口、备兑看涨、现金担保看跌、买入看涨替代正股，以及已有期权平仓。</li>
          </ul></div>
        <div class="form-grid">
          <div class="stack tight" style="justify-content:center"><${Toggle} form=${trading} name="options" label="允许提交期权委托"
            hint=${trading.draft.enabled ? t("须有相应的券商期权权限，受限策略会在计划中标明。") : t("需要先开启“允许提交订单”")} /></div>
        </div>
        <${SaveBar} form=${trading} onSave=${saveTrading} />
      </div>
    </div>
  <//>`;
}

function ChannelCard({ channel, settings, onSaved }) {
  const [draft, setDraft] = useState(settings.channels[channel.key]);
  const [open, setOpen] = useState(settings.channels[channel.key].enabled);
  const [result, setResult] = useState(null);
  useEffect(() => setDraft(settings.channels[channel.key]), [settings]);
  const save = async (patch = {}) => {
    const next = { ...draft, ...patch };
    setDraft(next);
    onSaved(await api.put("/settings", { channels: { [channel.key]: next } }));
  };
  const test = async () => {
    await save();
    const outcome = await api.post("/settings/test-channel", { channel: channel.key });
    setResult({ ok: outcome.result === "ok", text: outcome.result === "ok" ? t("测试消息已发出，请查收") : outcome.result });
  };
  return html`<div class="card" style="padding: 14px 16px">
    <div class="row">
      <button class="btn ghost icon small" onClick=${() => setOpen(!open)} aria-label="展开"><${Icon} name="chevron" rotate=${open ? 90 : 0} /></button>
      <div class="grow" style="font-weight:600; cursor:pointer" onClick=${() => setOpen(!open)}>${channel.label}</div>
      <${Switch} checked=${draft.enabled} onChange=${(enabled) => { save({ enabled }); if (enabled) setOpen(true); }} label=${t`启用${channel.label}`} />
    </div>
    ${open && html`<div class="stack" style="margin-top: 12px">
      <div class="small muted">${channel.hint}</div>
      <div class="form-grid">${channel.fields.map((field) => html`<div class="field">
        <label>${field.label}</label>
        <input class="input" value=${draft[field.key] ?? ""} placeholder=${field.placeholder} autocomplete="off" spellcheck=${false}
          onInput=${(event) => setDraft({ ...draft, [field.key]: event.target.value })} /></div>`)}</div>
      <div class="row wrap" style="justify-content:flex-end"><${Outcome} result=${result} /><span class="grow"></span>
        <button class="btn small" onClick=${test}>保存并发送测试</button>
        <button class="btn small primary" onClick=${() => save().then(() => toast({ title: t("已保存"), icon: "check", tone: "good" }))}>保存</button></div>
    </div>`}
  </div>`;
}

/** Put text on the clipboard; a page opened over plain http has no clipboard API, so fall back to the old way. */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = Object.assign(document.createElement("textarea"), { value: text });
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast({ title: t("已复制"), icon: "check", tone: "good" });
}

const Copyable = ({ text }) => html`<span style="display: inline-flex; align-items: center; gap: 6px; vertical-align: middle"><code>${text}</code>
  <button class="btn small ghost" onClick=${() => copyText(text)}>复制</button></span>`;

/**
 * Alerts inside the dashboard always work. A system notification needs the browser's leave, and a
 * browser only gives it to a page it reached safely (https, or localhost): over plain http it
 * answers "denied" without ever asking. So say which of the two it is, and what will fix it.
 */
function DesktopNotice() {
  const supported = typeof Notification !== "undefined";
  const [permission, setPermission] = useState(supported ? Notification.permission : "unsupported");
  const secure = window.isSecureContext;
  const ask = async () => {
    const answer = await Notification.requestPermission();
    setPermission(answer);
    if (answer === "granted") new Notification("QuantPixie Advisor", { body: t("桌面通知已开启：有需要你看的提醒时，会在这里弹出。") });
  };
  const state = permission === "granted" ? html`<${Chip} icon="check">桌面通知已开启<//>`
    : !secure ? html`<${Chip} icon="alert">桌面通知：浏览器要求安全连接<//>`
    : !supported ? html`<${Chip}>此浏览器不支持桌面通知<//>`
    : permission === "denied" ? html`<${Chip} icon="alert">桌面通知：已在浏览器里被禁止<//>`
    : html`<button class="btn small" onClick=${ask}>开启桌面通知</button>`;
  return html`<div class="card stack" style="padding: 14px 16px">
    <div class="row wrap">
      <div class="grow" style="min-width: 10em"><div style="font-weight:600">看板内提醒与浏览器桌面通知</div>
        <div class="small muted">浏览器标签显示未读数。开启桌面通知后，离开当前标签页也能收到提醒。美东周末和美股全天休市日，只有正常的日内建仓、平仓结果可以弹出通知。</div></div>
      ${state}
    </div>
    ${permission !== "granted" && !secure && html`<div class="note"><${Icon} name="alert" /><div class="stack tight" style="line-height: 1.7">
      <div>浏览器只允许通过 <b>https</b> 或 <b>localhost</b> 打开的网页弹系统通知。你现在是用 <code>${location.origin}</code> 打开看板的，所以浏览器直接拒绝，连询问都不会出现。看板内的提醒不受影响。想要桌面通知，任选一种办法：</div>
      <div><b>办法一（Chrome / Edge，一分钟）：</b>在地址栏打开 <${Copyable} text="chrome://flags/#unsafely-treat-insecure-origin-as-secure" />，
        把下面这个地址填进去、选 Enabled、按提示重启浏览器，再回到这里点“开启桌面通知”：<${Copyable} text=${location.origin} /></div>
      <div><b>办法二（任何浏览器）：</b>在你的电脑上开一条 SSH 隧道，从 localhost 访问看板：
        <${Copyable} text=${t`ssh -L ${location.port || 80}:${location.hostname}:${location.port || 80} 用户名@${location.hostname}`} />，然后打开
        <code>http://localhost:${location.port || 80}</code>。</div>
    </div></div>`}
    ${secure && permission === "denied" && html`<div class="note"><${Icon} name="alert" /><div style="line-height: 1.7">
      这个网站的通知在浏览器里被设成了“禁止”，所以浏览器不会再询问。点地址栏左边的图标 → 网站设置 → 通知，改成“允许”，然后刷新本页。</div></div>`}
  </div>`;
}

function Channels({ settings, onSaved }) {
  const meta = useMeta();
  return html`<${Card} title="提醒渠道" icon="bell" sub="可以同时启用多个；每个渠道都能单独发送测试消息">
    <div class="stack">
      <${DesktopNotice} />
      <div class="grid halves" style="align-items:start">
        ${meta.channels.map((channel) => html`<${ChannelCard} key=${channel.key} channel=${channel} settings=${settings} onSaved=${onSaved} />`)}
      </div>
    </div>
  <//>`;
}

function Appearance() {
  const [{ theme, palette }, choose] = useAppearance();
  return html`<${Card} title=${t("外观")} icon="sun" sub=${api.readOnly ? t("语言只影响当前演示，主题和配色保存在本机浏览器。") : t("主题和配色保存在这台设备的浏览器里；语言保存在看板上，每台设备都一样")}>
    <div class="stack">
      <div class="row between wrap"><span class="language-text"><span class="label">${LANGUAGE}</span>
        <div class="small muted">${api.readOnly ? t("中英文版共用行情和研判。翻译在脱敏后生成，可在新闻详情中对照原文。") : t("页面、提醒和简报，以及模型写给你看的内容（研判、新闻解读、分析师和助理的回答）都用选定的语言；换语言之前写下的、新计划原样沿用的事件和引用的原文保持原样。模型思考和查资料用英文")}</div></span>
        <${LanguageSwitch} /></div>
      <div class="row between wrap"><span class="label">${t("外观主题")}</span>
        <${Segmented} options=${THEMES} value=${theme} onChange=${(value) => choose("theme", value)} /></div>
      <div class="row between wrap"><span><span class="label">${t("涨跌配色")}</span>
        <div class="small muted">${t("三套配色在色觉障碍下都能分辨；涨跌同时用箭头和正负号表示")}</div></span>
        <${Segmented} options=${PALETTES} value=${palette} onChange=${(value) => choose("palette", value)} /></div>
    </div>
  <//>`;
}

function Status({ status, settings, build }) {
  const meta = useMeta();
  if (!status) return null;
  const errors = Object.entries(status.errors);
  const pollTime = (seconds) => {
    if (!seconds) return t("尚无记录");
    const time = new Date(seconds * 1000);
    return `${dateTime(time)}:${String(time.getSeconds()).padStart(2, "0")}`;
  };
  const account = !status.account ? t("账户：未接入")
    : status.account.paper ? t`账户：${status.account.broker} 模拟盘` : t`账户：${status.account.broker} 实盘`;
  const feed = status.routes?.quotes_pending ? t("主报价权限待核实") : status.market?.feeds.stocks;
  // The public read-only copy has no page build or database of its own, and may not name its feed.
  const versions = build && meta.schema_version
    ? t`后端 ${meta.version} · 界面 ${build} · 数据库结构 ${meta.schema_version}` : `QuantPixie ${meta.version}`;
  const summary = [
    versions,
    status.market ? t`行情：${status.market.label}` : t("行情：未配置"),
    account,
    errors.length && t`${errors.length} 处报错`,
    t`最近 ${status.activity.length} 条运行记录`,
  ].filter(Boolean).join(" · ");
  return html`<${Card} flush title="系统状态" icon="info" fold="settings.status" summary=${summary}
    actions=${html`<a class="btn small" href="#/activity">运行日志</a>`}>
    <div style="padding: 0 20px 16px" class="stack">
      <div class="small muted">${versions}</div>
      <div class="row wrap">
        <${Chip} icon="chart">${!status.market ? t("行情：未配置")
          : feed ? t`主报价：${status.market.label} · ${feed}` : t`行情：${status.market.label}`}<//>
        <${Chip} icon="wallet">${account}<//>
        ${status.running.map((symbol) => html`<${Chip} icon="spark">正在分析 ${symbol}<//>`)}
        ${status.queue.map((job) => html`<${Chip} icon="clock">排队：${job.symbol}（${job.trigger}）<//>`)}
      </div>
      <div class="row wrap">
        ${status.routes?.active.options && html`<${Chip}>期权研究 · ${meta.providers[status.routes.active.options]?.label || t("模拟行情")}<//>`}
        ${status.chart_stream && html`<${Chip}>图表推送 · ${status.chart_stream.label} · ${CHART_STATES[status.chart_stream.state] || t("状态未知")}<//>`}
        ${status.order_stream && html`<${Chip}>订单推送 · ${status.order_stream.label} · ${NEWS_STREAM_STATES[status.order_stream.state] || t("状态未知")}<//>`}
        ${status.rtpr && html`<${Chip}>RTPR · ${NEWS_STREAM_STATES[status.rtpr] || t("状态未知")}<//>`}
      </div>
      ${Object.entries(status.news_streams || {}).map(([name, stream]) => html`<div class="stack tight" key=${name}>
        <div class="row wrap"><span class="label">${meta.providers[name]?.label || name} 新闻推送</span>
          <${Chip}>${NEWS_STREAM_STATES[stream.state] || t("状态未知")}<//>
          ${stream?.symbols != null ? html`<span class="small muted">请求订阅 ${stream.symbols} 只股票</span>`
            : stream && html`<span class="small muted" style="overflow-wrap: anywhere">${stream.subscribed?.length
            ? t`已确认订阅 ${stream.subscribed.join(t("、"))}` : t("尚无已确认的订阅")}</span>`}
          ${!!stream.over_limit && html`<span class="small muted">部分股票未订阅，请检查权限和数量上限。</span>`}
        </div>
        ${stream?.detail && html`<div class="small muted">${stream.detail}</div>`}
      </div>`)}
      <div class="stack tight">
        <span class="label">最近成功查询</span>
        <div class="row wrap">${newsPolls(meta, settings.sources).filter(([key, , interval]) => interval && settings.sources[key]).map(([source, label]) => html`
          <${Chip} key=${source} icon="clock">${label} · ${pollTime(status.last_poll[source])}<//>`)}</div>
        <span class="small muted">查询成功就记录时间，即使当次没有新稿。</span>
      </div>
      ${errors.map(([source, message]) => html`<div class="banner info" style="margin:0"><${Icon} name="alert" />
        <div class="grow small"><b>${source}</b>：${message}</div></div>`)}
    </div>
    <${ActivityTable} items=${status.activity} compact />
  <//>`;
}

/** Update settings that were saved elsewhere. */
function inForce(current, fresh, sections) {
  const changed = sections.filter((section) => section in current && JSON.stringify(current[section]) !== JSON.stringify(fresh[section]));
  return changed.length ? { ...current, ...Object.fromEntries(changed.map((section) => [section, fresh[section]])) } : current;
}

function AdvancedRules({ settings, onSaved }) {
  const form = useSection(settings, "tuning", onSaved, { changedOnly: true });
  const fields = useAsync(() => api.get("/settings/tuning"), []);
  const groups = new Map();
  for (const field of fields.data?.editable || []) {
    if (!groups.has(field.group)) groups.set(field.group, []);
    groups.get(field.group).push(field);
  }
  return html`<${Card} title="研判与仓位高级设置" icon="target" fold="settings.tuning">
    ${[...groups].map(([group, rows]) => html`<details class="stack tight" key=${group}><summary>${group}</summary>
    <div class="form-grid">
      ${rows.map((field) => html`<${Text} key=${field.key} form=${form} name=${field.key} label=${field.label} type="number"
        hint=${t`默认 ${field.default}，范围 ${field.min}–${field.max}`} />`)}
    </div>
    </details>`)}
    <${SaveBar} form=${form} />
    <details class="stack tight"><summary>只读规则与安全边界</summary>
      <div class="stack tight">${(fields.data?.fixed || []).map((row) => html`<div key=${row.id}><b>${row.label}</b><div class="small muted">${row.value}</div></div>`)}</div>
    </details>
  <//>`;
}

const GROUPS = [
  ["market", t("行情与新闻")], ["events", t("事件监测")], ["broker", t("券商账户")], ["rules", t("分析与计划")],
  ["trading", t("访问与下单")], ["channels", t("提醒渠道")], ["display", t("外观与状态")], ["all", t("全部")],
];

export function SettingsPage({ session, onSessionChanged, group }) {
  const active = GROUPS.some(([key]) => key === group) ? group : "market";
  // Switching sections must not unmount, submit or overwrite a half-filled form.
  const hidden = (key) => active !== "all" && active !== key;
  const authRequired = session.auth_required;
  const [logoutState, setLogoutState] = useState("idle");
  const [settings, setSettings] = useState(null);
  const initial = useAsync(() => api.get("/settings"), []);
  const status = useAsync(() => api.get("/status"), []);
  useEffect(() => { if (initial.data) setSettings(initial.data); }, [initial.data]);
  useEffect(() => {
    const timer = setInterval(status.reload, 60_000);  // a successful poll can finish with no news event
    return () => clearInterval(timer);
  }, [status.reload]);
  useLive(["job", "advisory", "news", "quotes", "settings", "activity", "connected"], status.reload, 3000);
  useLive(["settings"], (event) => {
    if (event?.trading_enabled === false) {
      setSettings((current) => current?.trading.enabled
        ? { ...current, trading: { ...current.trading, enabled: false } }
        : current);
    }
    // Saved somewhere else - another tab, or a proposal of the assistant's applied beside this page:
    // show what is in force now, so that the next save here does not put the older values back.
    if (event?.sections) api.get("/settings").then(
      (fresh) => setSettings((current) => current && inForce(current, fresh, event.sections)),
      (error) => toast({ title: error.message, icon: "alert", tone: "serious" }),
    );
  }, 0);
  if (!settings && initial.error) return html`<${Empty} icon="alert" title=${initial.error.message}>
    <button class="btn" disabled=${initial.loading} onClick=${initial.reload}>重试</button><//>`;
  if (!settings) return html`<div class="empty"><span class="spinner"></span></div>`;
  const onSaved = (next) => { setSettings(next); status.reload(); };
  const logout = async (event) => {
    event.currentTarget.disabled = true;
    setLogoutState("pending");
    try {
      const result = await api.post("/logout");
      if (result?.ok === true) return location.reload();
    } catch (error) {
      // The shared 401 handler already takes the reader to the sign-in screen.
      if (error.status === 401) return;
    }
    setLogoutState("failed");
  };
  return html`<div class="settings-page">
    <div class="page-head">
      <h1 class="page-title">设置</h1>
      <div class="row wrap"><${ViewSwitch} />
        ${authRequired && html`<button class="btn" onClick=${logout} disabled=${logoutState === "pending"}>
          ${logoutState === "pending" ? html`<span class="spinner"></span>` : html`<${Icon} name="logout" />`}<span>退出登录</span></button>`}</div>
    </div>
    ${authRequired && logoutState === "failed" && html`<div class="banner" role="alert" style="margin-bottom: 10px">
      <${Icon} name="alert" /><span class="grow">未能确认已退出。请点击“退出登录”重试。</span></div>`}
    <nav class="settings-nav" aria-label="设置分类">
      ${GROUPS.map(([key, name]) => html`<a key=${key} aria-current=${active === key ? "page" : null}
        href=${`#/settings?group=${key}`}>${name}</a>`)}
    </nav>
    <div class="stack loose">
      <div class="stack loose" hidden=${hidden("market")}>
        <${Sources} settings=${settings} onSaved=${onSaved} status=${status.data} session=${session} reloadStatus=${status.reload} />
      </div>
      <div class="stack loose" hidden=${hidden("events")}>
        ${settings.events && html`<${EventSettings} settings=${settings} onSaved=${onSaved} />`}
      </div>
      <div class="stack loose" hidden=${hidden("broker")}>
        <${Broker} settings=${settings} onSaved=${onSaved} status=${status.data} reloadStatus=${status.reload} session=${session} />
        <${ReadAccounts} />
      </div>
      <div class="stack loose" hidden=${hidden("rules")}>
        <${Rules} settings=${settings} onSaved=${onSaved} />
        <${Plan} settings=${settings} onSaved=${onSaved} />
        <${AdvancedRules} settings=${settings} onSaved=${onSaved} />
      </div>
      <div class="stack loose" hidden=${hidden("trading")}>
        <${Access} settings=${settings} onSaved=${onSaved} status=${status.data} session=${session} onSessionChanged=${onSessionChanged} />
      </div>
      <div class="stack loose" hidden=${hidden("channels")}>
        <${Channels} settings=${settings} onSaved=${onSaved} />
      </div>
      <div class="stack loose" hidden=${hidden("display")}>
        <${Appearance} />
        <${Status} status=${status.data} settings=${settings} build=${session.build} />
      </div>
    </div>
  </div>`;
}
