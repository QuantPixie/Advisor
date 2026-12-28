// Application shell: session, navigation, routing, and the live-alert plumbing.

import { visitor } from "./visitor.js";
import { useAppearance } from "./appearance.js";
import { api, connectLive, getSession, watchBuild } from "./api.js";
import { AssistantDock, openAssistant } from "./assistant.js";
import { html, initialSession, language, t } from "./i18n.js";
import { alertLink, LongCardHost, openLongCard, canInterrupt, LEVEL_TONE } from "./long-actions.js";
import { render, useEffect, useLayoutEffect, useRef, useState } from "./lib.js";
import { Icon, LanguageSwitch, onDemand, Meta, Modal, Segmented, setBrokerName, SyncNotice, toast, Toasts, useAsync, useLive, useRoute } from "./ui.js";

// What the reader works with, then how the service is set up and what it is doing.
const WORK = [["", t("概览"), "home"], ...(visitor ? [["results", visitor.resultsLabel, "scale"]] : []),
  ["news", t("新闻库"), "news"], ...(visitor ? [] : [["events", t("事件狙击"), "eye"]]),
  ["intraday", t("日内交易台"), "clock"], ["alerts", t("全部提醒"), "bell"]];
const SYSTEM_NAV = [["team", t("团队"), "layers"], ["models", t("模型"), "spark"], ["activity", t("日志"), "doc"], ["settings", t("设置"), "settings"]];
// A URL is only ever a lookup key. Only the pages named here become imports.
const routes = Object.create(null);
for (const [path] of [...WORK, ...SYSTEM_NAV, ["stock"], ["calibration"]]) {
  if (path === "results") {
    routes[path] = visitor.ResultsPage;
    continue;
  }
  const id = path || "overview";
  routes[path] = onDemand(() => import(`./pages/${id}.js`), id[0].toUpperCase() + id.slice(1) + "Page");
}
const PROJECT = "https://github.com/QuantPixie/Advisor";
const STAR = t("在 GitHub 上点星");
const TITLE = document.title;
const SEEN_ERROR = "qp.activity.seenError";

function lastSeenError() {
  try { return Number(localStorage.getItem(SEEN_ERROR)) || 0; } catch { return 0; }
}

function Login({ onDone }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [show, setShow] = useState(false);
  const submit = async (event) => {
    event.preventDefault();
    if (pending) return;
    setPending(true);
    setError("");
    try {
      await api.post("/login", { password });
      await onDone();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(false);
    }
  };
  return html`<div class="login">
    <section class="welcome">
      <div class="welcome-art">
        <div class="brand"><img src="/static/mark.svg" alt="" width="40" height="40" />QuantPixie</div>
        <h1>消息未至，成竹在胸。</h1>
        <p>AI 起草，规则把关，由你定夺。</p>
      </div>
      <form class="stack" onSubmit=${submit}>
        <h2>登录</h2>
        <div class="field">
          <label for="login-password">访问密码</label>
          <div class="password-box">
            <input class="input" id="login-password" type=${show ? "text" : "password"} autocomplete="current-password"
              autofocus required value=${password} onInput=${(event) => setPassword(event.target.value)} />
            <button class="btn ghost icon" type="button" aria-label="显示密码" aria-pressed=${show}
              onClick=${() => setShow(!show)}><${Icon} name="eye" size=${18} /></button>
          </div>
        </div>
        ${error && html`<div class="small down" role="alert">${error}</div>`}
        <button class="btn primary" disabled=${pending}>${pending && html`<span class="spinner"></span>`}进入看板<${Icon} name="chevron" /></button>
      </form>
    </section>
  </div>`;
}

const THEMES = [["light", t("浅色"), "sun"], ["dark", t("深色"), "moon"]];
const PALETTES = [["", t("绿涨")], ["cn", t("红涨")], ["cvd", t("蓝橙")]];

function Sidebar({ find, current, unread, newErrors, dataMode, samples, open, onClose }) {
  const [{ theme, palette, system }, choose] = useAppearance();
  const navLink = ([path, label, icon]) => html`
    <a class=${`nav-link ${current === path ? "active" : ""}`} key=${path} href=${`#/${path}`}
      aria-current=${current === path ? "page" : null} onClick=${onClose}
      onPointerEnter=${routes[path]?.warm} onFocus=${routes[path]?.warm}>
      <${Icon} name=${icon} size=${14} width=${1.75} />${label}
      ${path === "intraday" && html`<span class="day-beta">Beta</span>`}
      ${path === "alerts" && unread > 0 && html`<span class="count">${unread > 99 ? "99+" : unread}</span>`}
      ${path === "activity" && newErrors && html`<span class="nav-error" role="img"
        aria-label="有新的运行错误" title="有新的运行错误"><${Icon} name="alert" size=${14} /></span>`}
    </a>`;
  return html`<aside class=${`sidebar${open ? " open" : ""}`} id="sidebar" aria-label="主导航">
    <div>
      <a class="brand" href="#/" onClick=${onClose}>
        <img src="/static/mark.svg" alt="" width="37" height="37" />
        <div><div class="brand-name">QuantPixie</div><div class="brand-sub">${visitor ? visitor.brand : t("Advisor · 投研助理")}</div></div>
      </a>
      <button class="jump-key" type="button" onClick=${find} aria-keyshortcuts="Control+k Meta+k">
        <${Icon} name="search" size=${16} />快速前往<kbd>${/Mac/.test(navigator.platform) ? "⌘ K" : "Ctrl K"}</kbd>
      </button>
      <nav class="nav-group" aria-label="投研与交易">
        ${WORK.map(navLink)}
        <button type="button" class="nav-link" onClick=${() => { onClose(); openAssistant(); }}
          title="和助理对话：选股、查账户、改提示词"><${Icon} name="chat" size=${14} />助理</button>
      </nav>
      <div class="nav-divider" aria-hidden="true"></div>
      <nav class="nav-group" aria-label="系统管理">${SYSTEM_NAV.map(navLink)}
        ${visitor ? html`<a class="nav-link" href=${visitor.tutorial}><${Icon} name="target" size=${14} width=${1.75} />新手教程</a>`
          : !api.readOnly && html`<a class="nav-link" href="#/?guide=1" onClick=${onClose}><${Icon} name="info" size=${14} width=${1.75} />使用引导</a>`}</nav>
      <a href=${PROJECT} class="nav-link repo-link" target="_blank" rel="noopener noreferrer">
        <${Icon} name="star" size=${15} />${STAR}<${Icon} name="external" size=${12} />
      </a>
    </div>
    <div class="sidebar-footer">
      ${visitor && html`<${visitor.Footer} />`}
      ${dataMode === "simulated" && html`<div class="mode-indicator"><span class="mode-dot"></span>${samples ? t("演示模式（模拟行情，内置回答）") : t("演示模式（模拟行情）")}</div>`}
      <div class="pref-row">
        <${LanguageSwitch} compact />
        <div class="segmented" role="group" aria-label="外观主题">
          ${THEMES.map(([key, label, icon]) => html`<button type="button" class=${key === (theme || system) ? "on" : ""}
            title=${label} aria-label=${label} aria-pressed=${key === (theme || system)} onClick=${() => choose("theme", key)}>
            <${Icon} name=${icon} size=${12} width=${1.75} /></button>`)}
        </div>
      </div>
      <div class="palette-control">
        <${Segmented} options=${PALETTES.map(([key, label]) => [key, html`
          <span class=${`palette-swatch ${key}`} aria-hidden="true"><i class="swatch-dot"></i><i class="swatch-dot"></i></span>${label}`])}
          value=${palette} onChange=${(value) => choose("palette", value)} name=${t("涨跌配色")} />
      </div>
      <p class="disclaimer">${visitor ? visitor.disclaimer : t("每笔订单须当场确认或预授权。内容仅供参考，不构成投资建议。")}</p>
    </div>
  </aside>`;
}

/** A navigation shortcut only. Enter navigates, it never submits an order or applies a setting. */
function Jump({ close, isolated }) {
  const [query, search] = useState("");
  const [at, select] = useState(0);
  const text = query.trim().toLowerCase();
  const hint = isolated ? t("搜索页面") : t("搜索页面或自选股");
  const choices = [...WORK, ...SYSTEM_NAV].filter(([path, label]) => (path || "overview").includes(text) ||
    label.toLowerCase().includes(text));
  // The search string never leaves this input. Offline replay and observation have no account reads.
  const lookup = !isolated && Boolean(text);
  const { data, loading } = useAsync(async () => lookup ? (await api.get("/overview")).watchlist : [], [lookup]);
  if (lookup) for (const { symbol, name } of data || []) {
    const label = [symbol, name].filter(Boolean).join(" · ");
    if (label.toLowerCase().includes(text)) choices.push(["stock/" + encodeURIComponent(symbol), label, "chart"]);
  }
  const move = (event) => {
    if (event.isComposing || !choices[at]) return;
    if (event.key === "Enter") {
      event.preventDefault();
      if (visitor) document.getElementById("jump-" + at)?.click();
      else location.hash = "#/" + choices[at][0];
      close();
    } else if (["ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
      const next = (at + choices.length + (event.key === "ArrowUp" ? -1 : 1)) % choices.length;
      select(next);
      document.getElementById("jump-" + next)?.scrollIntoView({ block: "nearest" });
    }
  };
  return html`<${Modal} title="快速前往" onClose=${close}>
    <input class="input" autofocus aria-label=${hint} placeholder=${hint} autoComplete="off" value=${query}
      role="combobox" aria-controls="jump-choices" aria-expanded="true" aria-activedescendant=${choices.length ? "jump-" + at : null}
      onKeyDown=${move} onInput=${(event) => { select(0); search(event.currentTarget.value); }} />
    <div class="jump-list" id="jump-choices" role="listbox">
      ${choices.map(([path, label, icon], i) => html`<a class="nav-link" role="option" aria-selected=${i === at}
        id=${"jump-" + i} href=${"#/" + path} onClick=${close} key=${path} onPointerMove=${() => select(i)}>
        <${Icon} name=${icon} /><span class="clip">${label}</span><${Icon} name="chevron" /></a>`)}
      ${!choices.length && (loading ? html`<span class="spinner"></span>` : html`<div class="muted">未找到匹配项</div>`)}
    </div>
  <//>`;
}

function App() {
  const route = useRoute();
  const restricted = visitor && !visitor.allows(route);
  const [section = "", argument] = restricted ? [] : route.path;
  const [session, setSession] = useState(initialSession);
  const [details, setDetails] = useState(section === "settings");
  const [unread, setUnread] = useState(0);
  const [jump, setJump] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [seenError, setSeenError] = useState(lastSeenError);

  useEffect(() => {
    if (!navOpen) return;
    const closeOnEscape = (event) => {
      if (event.key === "Escape") {
        setNavOpen(false);
        document.querySelector(".mobile-menu-btn")?.focus();
      }
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [navOpen]);

  const refreshSession = () => getSession().then(setSession);
  const unreadRequest = useRef(0);
  const refreshUnread = () => {
    const current = ++unreadRequest.current;
    api.get("/alerts?limit=1").then((page) => {
      if (current === unreadRequest.current) setUnread(page.unread);
    }, () => {});
  };
  useEffect(() => {
    if (!initialSession) refreshSession();
    const expire = () => setSession((current) => current && { ...current, authenticated: false });
    window.addEventListener("qp:unauthorized", expire);
    return () => window.removeEventListener("qp:unauthorized", expire);
  }, []);
  useEffect(() => watchBuild(() => toast({
    title: t("看板已经更新，点这里载入新版本"), persistent: true, onClick: () => location.reload(),
  })), []);

  const ready = Boolean(session && (session.authenticated || !session.auth_required));
  // Only Settings needs the credential fields and provider capabilities. Retain them once read.
  const full = details || !!visitor;
  useLayoutEffect(() => { if (section === "settings") setDetails(true); }, [section]);
  const reference = useAsync(() => ready ? api.get(full ? "/meta" : "/meta?compact=true")
    .then((meta) => ({ meta, full })) : Promise.resolve(null), [ready, full]);
  const meta = section === "settings" && !reference.data?.full ? null : reference.data?.meta;
  const Page = section === "models" && argument === "calibration" ? routes.calibration
    : section === "calibration" || (section === "stock" && !argument) ? routes[""] : routes[section] || routes[""];
  useLayoutEffect(() => { if (ready) Page.warm(); }, [ready, Page]);
  const find = () => { setJump(true); setNavOpen(false); };
  useEffect(() => {
    if (!ready) { setJump(false); return; }
    const key = (e) => {
      if (!(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "k" || e.isComposing) return;
      if (document.querySelector('[role="dialog"]')) return;
      e.preventDefault();
      find();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [ready]);
  const activity = useAsync(() => ready ? api.get("/activity?limit=0") : Promise.resolve(null), [ready]);
  const markErrorsSeen = (id) => {
    if (id <= Math.max(seenError, lastSeenError())) return;
    setSeenError(id);
    try { localStorage.setItem(SEEN_ERROR, id); } catch { /* private mode */ }
  };
  useEffect(() => {
    const syncSeenError = (event) => {
      if (event.key === SEEN_ERROR || event.key === null) setSeenError(lastSeenError());
    };
    window.addEventListener("storage", syncSeenError);
    return () => window.removeEventListener("storage", syncSeenError);
  }, []);
  useLive(["activity", "reconnected"], () => { if (ready) activity.reload(); }, 400);
  // The tab itself says how many alerts are waiting: it is seen even where system notifications are not allowed.
  useEffect(() => { document.title = `${unread > 0 ? `(${unread > 99 ? "99+" : unread}) ` : ""}${TITLE}`; }, [unread]);
  useEffect(() => {
    if (!ready) return;
    refreshUnread();
    connectLive();
    const onAlert = ({ detail }) => {
      refreshUnread();
      if (detail.silent) return;
      // An alert about a stock opens that stock's action card where the reader is: what happened, and what to do about it.
      const act = detail.symbol ? () => openLongCard({ symbol: detail.symbol, alert: detail }) : null;
      if (act && detail.prompt && canInterrupt()) act();
      else toast({ title: detail.title, body: detail.body, sticky: detail.level === "urgent" || detail.prompt, tone: LEVEL_TONE[detail.level],
        icon: detail.level === "urgent" ? "alert" : "bell", ...(act ? { onClick: act, action: t("打开操作卡片") } : { href: alertLink(detail) }) });
      const pushed = !detail.deliveries?.held && (detail.level === "urgent" || detail.level === "notice" || detail.level === "plan");
      if (pushed && document.hidden && typeof Notification !== "undefined" && Notification.permission === "granted") {
        const note = new Notification(detail.title, { body: detail.body, tag: `advisor-${detail.id}` });
        note.onclick = () => { window.focus(); if (act) act(); else location.hash = alertLink(detail); };
      }
    };
    const onDelivery = ({ detail }) => {
      if (detail?.urgent_failure) toast({ title: detail.urgent_failure, sticky: true, icon: "alert", tone: "serious", href: "#/alerts" });
    };
    window.addEventListener("qp:delivered", onDelivery);
    const visible = () => { if (!document.hidden) window.dispatchEvent(new Event("qp:alerts-read")); };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("qp:connected", refreshUnread);
    window.addEventListener("qp:alert", onAlert);
    window.addEventListener("qp:alerts-read", refreshUnread);  // a page showed some of them to the reader
    return () => {
      window.removeEventListener("qp:delivered", onDelivery);
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("qp:connected", refreshUnread);
      window.removeEventListener("qp:alert", onAlert);
      window.removeEventListener("qp:alerts-read", refreshUnread);
    };
  }, [ready]);
  useLive(["settings"], (change) => {
    if (ready) reference.reload();  // e.g. keys saved: demo mode ends
    // Another language, chosen on another page: this one has said its words already, and is loaded
    // again only when the reader says so - they may be in the middle of something here.
    if (change?.sections?.includes("reader")) {
      getSession().then((now) => now.language !== language && toast({ title: t("界面语言已经换了"),
        body: t("点这里重新载入页面，换成新的语言。"), sticky: true, onClick: () => location.reload() }), () => {});
    }
  }, 0);

  if (!session) return null;
  if (!ready) return html`<${Login} onDone=${refreshSession} />`;
  if (!meta && reference.error && visitor) return html`<${visitor.Offline} />`;
  if (!meta && reference.error) return html`<div class="empty" role="alert">${reference.error.message}
    <button class="btn" onClick=${reference.reload} disabled=${reference.loading}>重试</button></div>`;
  if (!meta) return html`<div class="empty" style="min-height:100vh; justify-content:center"><span class="spinner"></span></div>`;
  setBrokerName(meta.broker);

  const params = route.params;
  const props = section === "stock" && argument ? { key: argument, symbol: argument.toUpperCase() }
    : section === "news" ? { key: JSON.stringify(params), params }
    : section === "alerts" ? { onRead: refreshUnread }
    : section === "models" ? { focusUse: params.use, group: params.group }
    : section === "activity" ? { onRead: markErrorsSeen, locked: session.auth_required }
    : section === "settings" ? { group: params.group, session, onSessionChanged: refreshSession }
    : { params, session, onSessionChanged: refreshSession };
  return html`<${Meta.Provider} value=${meta}>
    <div class="mobile-bar">
      <button class="mobile-menu-btn" type="button" aria-label=${`QuantPixie · ${t("打开导航菜单")}`} aria-controls="sidebar"
        aria-expanded=${navOpen} onClick=${() => setNavOpen(!navOpen)}><${Icon} name="menu" size=${14} width=${1.75} />QuantPixie</button>
      ${visitor && html`<span class="demo-tag">${visitor.label}</span>`}
      ${meta.data_mode === "simulated" && html`<span class="demo-tag">演示数据</span>`}
      <nav class="quick-nav" aria-label="常用功能">
        <a class="repo-star" href=${PROJECT} aria-label=${STAR} title=${STAR} target="_blank" rel="noopener noreferrer"><${Icon} name="star" size=${19} /></a>
        <a href="#/alerts" aria-label=${unread > 0 ? t`提醒 · ${unread} 条未读` : t("全部提醒")} aria-current=${section === "alerts" ? "page" : null}>
          <${Icon} name="bell" size=${18} />${unread > 0 && html`<i></i>`}
        </a>
        <button aria-label="助理" onClick=${() => openAssistant()}><${Icon} name="chat" size=${18} /></button>
      </nav>
    </div>
    <div class="mobile-backdrop" hidden=${!navOpen} onClick=${() => setNavOpen(false)}></div>
    <div class="app-shell">
      <${Sidebar} find=${find} current=${section === "stock" ? "" : section} unread=${unread} open=${navOpen} onClose=${() => setNavOpen(false)}
        newErrors=${(activity.data?.latest_error_id || 0) > seenError} dataMode=${meta.data_mode} samples=${meta.sample_answers} />
      <main class="main-band"><div class=${`sheet ${section === "stock" ? "stock-sheet" : ""}`}>
        ${visitor?.Review && html`<${visitor.Review} />`}
        ${session.local_desktop && html`<div class="note" role="status">本机运行中。电脑休眠或关机后，Advisor 会暂停检查价位和消息，预授权订单也无法触发。</div>`}
        ${Page !== routes.stock && Page !== routes[""] && html`<${SyncNotice} />`}
        <${Page} ...${props} />
      </div></main>
    </div>
    <${LongCardHost} />
    ${visitor ? html`<${visitor.Host} blocked=${restricted} />` : html`<${AssistantDock} />`}
    ${jump && html`<${Jump} isolated=${section === "intraday" && ["local", "portfolio"].includes(params.tab)} close=${() => setJump(false)} />`}
  <//>`;
}

render(html`<${App} /><${Toasts} />`, document.getElementById("app"));
