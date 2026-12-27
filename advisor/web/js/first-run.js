// The first visit: three steps on the overview, from an empty watchlist to a first plan.
//
// It walks through what the settings pages already do and adds no power of its own: every credential is
// saved by the form the Settings page uses, an account at a model provider is signed in to in
// opencodex's own dashboard, and nothing here switches orders on.

import { api } from "./api.js";
import { html, language, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { Field } from "./settings-form.js";
import { AskPassword, Drawer, Empty, Icon, Meta, onDemand, toast, useAsync, useLive } from "./ui.js";
import { visitor } from "./visitor.js";

export const STARTERS = ["NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "GOOGL"];
const GUIDE = "qp.guide", SKIPPED = "qp.guide.skipped";
const RECHECK_MS = 5000;  // while an account is being signed in to in another tab
const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"];
const Sources = onDemand(() => import("./pages/settings.js"), "Sources");
const Broker = onDemand(() => import("./pages/settings.js"), "Broker");

const read = (key) => { try { return localStorage.getItem(key) || ""; } catch { return ""; } };
const keep = (key, value) => { try { localStorage.setItem(key, value); } catch { /* private mode */ } };
const failed = (error) => toast({ title: error.message, icon: "alert", tone: "serious" });

/**
 * Where a first visit stands. It shows by itself only on a dashboard nobody has set up: no analysis on
 * file, and not both stocks and a model that has answered. The browser remembers it as open or closed;
 * `?guide=1` (the sidebar's link) opens it again.
 */
export function useGuide(data, asked) {
  const [own, setOwn] = useState(() => api.history ? "open" : read(GUIDE));
  const [skipped, setSkipped] = useState(() => !api.history && read(SKIPPED) === "yes");
  const mark = (value) => { if (!api.history) keep(GUIDE, value); setOwn(value); };
  const allowed = !visitor && !api.readOnly && (!api.history || api.history.lesson === "approve");
  const answered = Boolean(data?.last_model_task?.ok || data?.advisories.some((row) => !row.sample));
  const untouched = Boolean(data) && !data.advisories.length && !(data.watchlist.length && answered);
  const open = allowed && Boolean(data) && (Boolean(asked) || own === "open" || (!own && untouched));
  useEffect(() => { if (open && own !== "open") mark("open"); }, [open]);  // on opening only, or closing would undo itself
  const samples = Boolean(data?.sample_answers);
  const setup = useAsync(() => open && !samples && !api.history ? api.get("/setup") : Promise.resolve(null), [open, samples]);
  const [looking, setLooking] = useState(false);
  // Reading the setup looks for nothing. Looking is asked for: here once as the guide opens without a
  // model, then by "重新检测" and while an account is being signed in to.
  const look = () => { setLooking(true); return api.post("/setup/look").then(setup.reload).finally(() => setLooking(false)); };
  const looked = useRef(false);
  const missing = open && !samples && !answered && Boolean(setup.data) && !setup.data.verified;
  useEffect(() => {
    if (!open) looked.current = false;
    if (!missing || looked.current) return;
    looked.current = true;
    look().catch(failed);
  }, [open, missing]);
  const done = {
    stocks: Boolean(data?.watchlist.length),
    model: samples || answered || Boolean(setup.data?.verified),
    data: skipped || Boolean(data && (data.data_mode !== "none" || data.portfolio)),
  };
  return {
    open, done, samples, setup, looking, look,
    known: api.history || samples || Boolean(setup.data || setup.error),  // until the model's state is read, no step has moved
    current: ["stocks", "model", "data"].find((key) => !done[key]) || "plan",
    picking: open && !(done.stocks && done.model),
    skip: () => { keep(SKIPPED, "yes"); setSkipped(true); },
    close: () => {
      mark("closed");
      if (asked) location.hash = "#/";
      toast({ title: t("引导已关闭"), body: t("想再看时，点导航里的“使用引导”。"), icon: "check" });
    },
    finish: () => mark("closed"),
  };
}

function Step({ number, name, title, note, done, current, children }) {
  return html`<li class=${`guide-step${current ? " current" : ""}${done ? " done" : ""}`} aria-current=${current ? "step" : null}>
    <span class="guide-mark" aria-hidden="true">${done ? html`<${Icon} name="check" size=${15} />` : number}</span>
    <div class="guide-body">
      <div class="row between wrap"><h3 id=${`guide-${name}`} tabindex="-1">${title}</h3>
        ${done && html`<span class="small guide-done">已完成</span>`}</div>
      ${note && html`<div class="small muted">${note}</div>`}
      ${children}
    </div>
  </li>`;
}

/** Codex drives the models unless the reader chose Claude Code. Without it none of them can answer. */
const lacksCodex = (proxy) => proxy?.harness === "codex" && proxy.codex_sdk === false;

function Stocks({ data, guide, add, reload }) {
  const [busy, setBusy] = useState("");
  const have = data.watchlist.map((row) => row.symbol);
  const pick = (symbol) => {
    setBusy(symbol);
    api.post("/watchlist", { symbol }).then(reload, failed).finally(() => setBusy(""));
  };
  const proxy = guide.setup.data?.proxy;
  const spends = !guide.samples && (guide.done.model || (proxy?.ready && proxy.models.length > 0 && !lacksCodex(proxy)));
  return html`<${Step} number="1" name="stocks" title="选几只股票" done=${guide.done.stocks} current=${guide.current === "stocks"}
    note=${have.length ? t`已加入 ${have.join(t("、"))}` : guide.samples && data.data_mode === "simulated"
      ? t("演示已备好模拟行情和内置回答。点下方任一股票代码，就能看到示例计划。")
      : t("点下方的股票代码，或输入代码或公司名，从搜索结果中选一只。")}>
    ${!guide.samples && !api.history && !have.length && !spends && html`<div class="small muted">加入后会回补新闻并安排首次研判。模型可用时，研判会使用你的订阅额度。</div>`}
    ${guide.picking && html`<div class="row wrap guide-picks">${STARTERS.map((symbol) => {
      const added = have.includes(symbol);
      return html`<button type="button" key=${symbol} data-pick=${symbol} class="btn small" disabled=${added || Boolean(busy)}
        aria-label=${added ? t`${symbol} 已加入` : t`加入 ${symbol}`} onClick=${() => pick(symbol)}>
        ${busy === symbol ? html`<span class="spinner"></span>` : html`<${Icon} name=${added ? "check" : "plus"} size=${13} />`}${symbol}</button>`;
    })}</div>
    ${add}
    ${spends && html`<div class="small muted">加入股票后会马上整理新闻、写研判，用的是你自己的订阅额度。</div>`}`}
  <//>`;
}

const INSTALL = "uv run advisor opencodex install";

function Model({ guide, localDesktop }) {
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState(null);
  const [visited, setVisited] = useState(false);  // the page an account is signed in to on has been opened from here
  const { setup, done, samples, look } = guide;
  const proxy = setup.data?.proxy;
  const current = guide.current === "model";
  const waiting = Boolean(!done.model && proxy?.ready && !proxy.models.length);
  const accountFirst = proxy?.mode === "standalone" && !visited;
  const run = async (name, work) => {
    setBusy(name);
    setProblem(null);
    try { await work(); } catch (error) { setProblem({ name, text: error.message }); } finally { setBusy(""); }
  };
  // The account is being signed in to in another tab: this page notices by itself.
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setInterval(() => { if (!document.hidden) look().catch(() => {}); }, RECHECK_MS);
    return () => clearInterval(timer);
  }, [waiting]);
  const use = () => run("use", async () => {
    const result = await api.post("/settings/test-llm", { task: "triage" });
    if (!result.ok) throw new Error(result.detail);
    setup.reload();
  });
  const choose = (mode) => run(mode, async () => {
    await api.put("/settings", { llm: { opencodex: { mode, port: 0 } } });
    await look();
  });
  const recheck = html`<button type="button" class="btn small guide-check" disabled=${Boolean(busy)} onClick=${() => run("look", look)}>
    <${Icon} name="refresh" size=${13} />重新检测</button>`;
  const remote = !LOCAL_HOSTS.includes(location.hostname);
  const tunnel = proxy?.ready && remote && html`<div class="small muted">你在用另一台设备访问。先在这台设备上运行下面的命令，保持它开着，再打开管理界面。</div>
    <code class="guide-code">${`ssh -L ${proxy.port}:127.0.0.1:${proxy.port} user@${location.hostname}`}</code>`;
  const signIn = (primary) => html`<a class=${primary ? "btn primary" : "btn"} href=${proxy.dashboard_url} target="_blank" rel="noopener noreferrer"
    onClick=${() => setVisited(true)}><${Icon} name="external" />登录模型账号</a>`;
  let body = null;
  if (done.model || !current || api.history) body = null;
  else if (setup.error) body = html`<div class="note"><${Icon} name="alert" /><div>${setup.error.message}</div></div><div>${recheck}</div>`;
  else if (!proxy) body = guide.looking || setup.loading
    ? html`<div class="row small muted" role="status"><span class="spinner"></span>正在检测这台机器上的 OpenCodex</div>`
    : html`<div>还没有检测结果。</div><div>${recheck}</div>`;
  else if (proxy.ready && proxy.models.length && lacksCodex(proxy)) body = html`
    <div>OpenCodex 已经打开。</div>
    <div class="note"><${Icon} name="alert" /><div>${proxy.detail}</div></div><div>${recheck}</div>`;
  // OpenCodex lists models before anybody has signed in, and does not say whether somebody has. The dashboard's
  // own instance starts with no account, so there the account comes first. A reader's own is likely to have one.
  else if (proxy.ready && proxy.models.length) body = html`
    <div>OpenCodex 已经打开。第一次用，先在它的管理界面里登录模型账号，再回来测试。登录过的，直接测试。</div>
    ${proxy.detail && html`<div class="note"><${Icon} name="alert" /><div>${proxy.detail}</div></div>`}
    ${tunnel}
    <div class="small muted">测试时会发一个很短的问题，确认能用后开始工作。之后的新闻整理和研判都用你自己的订阅额度。</div>
    <div class="row wrap">${signIn(accountFirst)}<button type="button" class=${accountFirst ? "btn" : "btn primary"} disabled=${Boolean(busy)} onClick=${use}>
      ${busy === "use" && html`<span class="spinner"></span>`}测试并使用</button>${recheck}</div>`;
  else if (proxy.ready) body = html`
    <div>OpenCodex 已经打开，还没有登录模型账号。</div>
    <div class="small muted">在它的管理界面里登录你的订阅账号，登录后这里会自动更新。授权提示由你自己确认。</div>
    ${tunnel}
    <div class="row wrap">${signIn(true)}${recheck}</div>`;
  else if (proxy.mode === "shared" && proxy.private_runtime) body = html`
    <div>看板专用的 OpenCodex 已经装好，还没有启用。</div>
    <div class="small muted">点「改用看板自带的实例」启动它。平时就在用自己的 OpenCodex，启动它后点「重新检测」。</div>
    <div class="row wrap"><button type="button" class="btn primary" disabled=${Boolean(busy)} onClick=${() => choose("standalone")}>
      ${busy === "standalone" && html`<span class="spinner"></span>`}改用看板自带的实例</button>${recheck}</div>`;
  else body = html`
    <div>还没有连上 OpenCodex。它负责登录和调用你的模型订阅。</div>
    ${proxy.detail && !(localDesktop && !proxy.installed) && html`<div class="note"><${Icon} name="alert" /><div>${proxy.detail}</div></div>`}
    ${!proxy.installed && (localDesktop
      ? html`<div class="small muted">需要安装时，打开「更改连接…」，选「在本机运行」，展开「可选本机工具」，把 OpenCodex 和 Codex CLI 都装上。装好后退出并重新打开应用。</div>`
      : html`<div class="small muted">在运行看板的机器上执行下面的命令，装一份只给看板用的 OpenCodex。需要 Node 18 或更新版本。</div>
        <code class="guide-code">${INSTALL}</code>`)}
    <div class="small muted">${proxy.mode === "shared"
      ? t("装好看板专用的 OpenCodex 后，点「改用看板自带的实例」。如果平时就在用本机的 OpenCodex，启动它后点「重新检测」。")
      : t("现在用的是看板自带的独立实例。装好后点「重新检测」。")}</div>
    <div class="row wrap">${recheck}
      ${proxy.mode === "shared"
        ? html`<button type="button" class="btn small" disabled=${Boolean(busy)} onClick=${() => choose("standalone")}>改用看板自带的实例</button>`
        : html`<button type="button" class="btn small" disabled=${Boolean(busy)} onClick=${() => choose("shared")}>改用本机已有的 OpenCodex</button>`}</div>`;
  return html`<${Step} number="2" name="model" title="连一个模型" done=${done.model} current=${current}
    note=${api.history ? t("教程已经备好计划，这一步不用做。") : samples ? t("演示用内置回答，不调用模型，也不花额度。") : done.model ? t("模型已经能用，花的是你自己的订阅额度。") : t("新闻整理和研判靠它完成，用你自己的订阅额度。")}>
    ${body}
    ${problem && html`<div class="note serious" role="alert"><${Icon} name="alert" /><div>${problem.text}
      ${problem.name === "use" && html`<div>如果还没登录过模型账号，先登录再测试。</div>`}</div></div>`}
  <//>`;
}

/** The first dashboard password, asked for where it is needed. The server decides what else it takes. */
function FirstPassword({ held, session, box, onDone }) {
  const [next, setNext] = useState("");
  const [proof, setProof] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      await api.post("/password", { current: "", new: next, proof });
      toast({ title: t("访问密码已生效"), icon: "check", tone: "good" });
      await onDone();
    } catch (error) {
      failed(error);
    } finally {
      setBusy(false);
    }
  };
  if (!session.password_managed_here) return null;
  return html`<form class="card stack" onSubmit=${save}>
    <div><h2>先设访问密码</h2>
      <div class="small muted">密码保护你的账户资料。需要登录授权的数据商和券商，设好密码才能连接。</div></div>
    <${Field} label="设置访问密码" hint="至少 8 个字符。之后打开看板需要先输入它"><input class="input" type="password" autocomplete="new-password"
      ref=${box} minlength="8" required value=${next} onInput=${(event) => setNext(event.target.value)} /><//>
    ${held && html`<${Field} label=${held} hint="看板已接入券商账户：第一次设密码要再填一次它，确认是账户的主人在设置">
      <input class="input" type="password" autocomplete="off" required value=${proof} onInput=${(event) => setProof(event.target.value)} /><//>`}
    <div class="row" style="justify-content: flex-end"><button class="btn primary" disabled=${busy || next.length < 8 || (Boolean(held) && !proof)}>设置密码</button></div>
  </form>`;
}

/** The Settings page's own form for prices or for the brokerage, opened over the guide. */
function Connect({ role, session, onSessionChanged, onChanged, onClose }) {
  const meta = useAsync(() => api.get("/meta"), []);
  const settings = useAsync(() => api.get("/settings"), []);
  const status = useAsync(() => api.get("/status"), []);
  const [saved, setSaved] = useState(null);
  const [wanted, setWanted] = useState(false);
  const password = useRef(null);
  useLive(["settings", "quotes", "connected"], () => { status.reload(); onChanged(); }, 1000);
  const now = saved || settings.data;
  const onSaved = (next) => { setSaved(next); status.reload(); onChanged(); };
  const ask = () => { setWanted(true); requestAnimationFrame(() => password.current?.focus()); };
  const problem = meta.error || settings.error;
  const broker = now && meta.data?.providers[now.broker.provider];
  const owned = broker?.broker.fields.find((field) => field.kind !== "text");
  const held = owned && now.broker[owned.key] ? `${broker.label} ${owned.label}` : "";
  const Form = role === "broker" ? Broker : Sources;
  return html`<${Drawer} wide title=${role === "broker" ? t("连接券商") : t("连接行情")} onClose=${onClose}>
    ${problem ? html`<${Empty} icon="alert" title=${problem.message}><button class="btn" onClick=${() => { meta.reload(); settings.reload(); }}>重试</button><//>`
      : !now || !meta.data ? html`<div class="empty"><span class="spinner"></span></div>`
      : html`<${Meta.Provider} value=${meta.data}><${AskPassword.Provider} value=${ask}>
        ${!session.auth_required && (role === "broker" || wanted) && html`<${FirstPassword} held=${held} session=${session} box=${password}
          onDone=${async () => { await onSessionChanged(); onSaved(await api.get("/settings")); }} />`}
        ${role === "broker" && html`<div class="small muted">接好后，看板会读取净值和持仓。提交订单的开关默认关着，由你以后自己决定要不要打开。</div>`}
        <${Form} settings=${now} status=${status.data} session=${session} reloadStatus=${() => { status.reload(); onChanged(); }} onSaved=${onSaved} />
      <//><//>`}
  <//>`;
}

function Data({ data, guide, session, onSessionChanged, reload }) {
  const [opened, setOpened] = useState("");
  const market = data.data_mode !== "none", broker = Boolean(data.portfolio);
  const simulated = data.data_mode === "simulated";
  const reached = ["data", "plan"].includes(guide.current);
  const note = simulated ? t("演示用模拟行情和模拟持仓。")
    : market && broker ? t("行情和券商都接好了。")
    : market ? t("行情接好了。没有连接券商，你会收到研判和提醒，不能下单。")
    : broker ? t("券商接好了。没有单独接行情，计划里可能缺少价格。")
    : guide.done.data ? t("已跳过。没有行情时，研判里没有价格和走势。")
    : t("只接行情也可以。不连接券商，你会收到研判和提醒，不能下单。");
  return html`<${Step} number="3" name="data" title="行情和券商，可以先跳过" done=${guide.done.data} current=${guide.current === "data"} note=${note}>
    ${reached && !simulated && !(market && broker) && html`<div class="row wrap guide-connect">
      ${!market && html`<button type="button" class=${guide.done.data ? "btn small" : "btn primary"} onClick=${() => setOpened("market")}><${Icon} name="chart" />连接行情</button>`}
      ${!broker && html`<button type="button" class=${guide.done.data ? "btn small" : "btn"} onClick=${() => setOpened("broker")}><${Icon} name="wallet" />连接券商</button>`}
      ${!guide.done.data && html`<button type="button" class="btn ghost" onClick=${guide.skip}>先跳过</button>`}
    </div>`}
    ${opened && html`<${Connect} role=${opened} session=${session} onSessionChanged=${onSessionChanged} onChanged=${reload} onClose=${() => setOpened("")} />`}
  <//>`;
}

function FirstPlan({ data, guide, moved, reload }) {
  const [busy, setBusy] = useState(false);
  const written = data.watchlist.find((row) => row.advisory);
  const working = data.watchlist.find((row) => row.job);
  const ask = async (work) => {
    setBusy(true);
    try {
      await work();
      reload();
    } catch (error) {
      failed(error);
    } finally {
      setBusy(false);
    }
  };
  const start = () => ask(async () => {
    for (const row of data.watchlist.filter((row) => !row.advisory && !row.job)) await api.post(`/stocks/${row.symbol}/analyze`);
  });
  // Stocks added before a model was there have waited for one, or failed for want of it. The server asks
  // for each once, however often this page is opened; after a failure it is the reader's to try again.
  // One still under way from before the model was there is waited for first: it may yet fail for want of it.
  useEffect(() => {
    if (!written && !working && (moved || !data.analysis_outage)) ask(() => api.post("/setup/first-plan"));
  }, [Boolean(written), Boolean(working)]);
  return html`<div class="guide-plan">
    <h3 id="guide-plan" tabindex="-1">${written ? t`${written.symbol} 的第一份计划写好了` : t("准备好了，正在等第一份计划")}</h3>
    ${written ? html`<div class="row wrap"><a class="btn primary" href=${`#/stock/${written.symbol}?see=plan`} onClick=${guide.finish}>查看计划<${Icon} name="chevron" size=${13} /></a>
        <span class="small muted">先看「操作计划」现价下方的三行，了解现在要不要动、在等什么、跌到止损会怎样。</span></div>`
      : data.analysis_outage ? html`<div class="note serious"><${Icon} name="alert" /><div>${data.analysis_outage.hint || data.analysis_outage.error}</div></div>
        <div><button type="button" class="btn" disabled=${busy} onClick=${start}>重试</button></div>`
      : working || busy ? html`<div class="row small muted"><span class="spinner"></span>${working ? t`正在分析 ${working.symbol}，通常需要一两分钟。` : t("正在安排研判")}</div>`
      : html`<div><button type="button" class="btn primary" onClick=${start}>开始第一次研判</button></div>`}
  </div>`;
}

/** The three steps, and the first plan at their end. */
export function Guide({ data, guide, add, session, onSessionChanged, reload }) {
  const box = useRef(null);
  const before = useRef(""), began = useRef("");
  const [said, say] = useState("");
  // One step done leads to the next. A reader who is typing is left where they are.
  useEffect(() => {
    if (!guide.known || before.current === guide.current) return;
    const first = !before.current;
    before.current = guide.current;
    if (first) { began.current = guide.current; return; }
    if (api.history) return;
    const heading = box.current?.querySelector(`#guide-${guide.current}`);
    if (!heading) return;
    say(t`下一步：${heading.textContent}`);
    const at = document.activeElement;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(at?.tagName) || document.querySelector('[role="dialog"]')) return;
    heading.focus({ preventScroll: true });
    heading.scrollIntoView({ block: "nearest" });
  }, [guide.current, guide.known]);
  const count = Object.values(guide.done).filter(Boolean).length;
  return html`<section class="card guide" data-current=${api.history ? null : guide.current} ref=${box} aria-labelledby="guide-title">
    <div class="row between guide-head">
      <div><h2 id="guide-title">三步看到第一份计划</h2><div class="small muted">${t`已完成 ${count}/3`}</div></div>
      <button type="button" class="btn ghost small" onClick=${guide.close}><${Icon} name="x" size=${14} />关闭引导</button>
    </div>
    ${!api.history && html`<div class="row wrap guide-tour">
      <a class="btn small" href=${`/static/guide.html?lang=${language}`}><${Icon} name="target" size=${15} />新手教程</a>
      <span class="small muted">先不配置也行。用英伟达的真实历史行情走一遍，从审批计划到确认订单都能试，不会真的下单。</span>
    </div>`}
    <ol class="guide-steps">
      <${Stocks} data=${data} guide=${guide} add=${add} reload=${reload} />
      <${Model} guide=${guide} localDesktop=${session?.local_desktop} />
      <${Data} data=${data} guide=${guide} session=${session} onSessionChanged=${onSessionChanged} reload=${reload} />
    </ol>
    ${guide.current === "plan" && html`<${FirstPlan} data=${data} guide=${guide} moved=${Boolean(began.current) && began.current !== "plan"} reload=${reload} />`}
    <div class="sr-only" aria-live="polite">${said}</div>
  </section>`;
}
