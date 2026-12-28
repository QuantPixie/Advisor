// Only linked into the website build. The Worker denies all dashboard requests,
// including writes made without clicking these controls.
import { html } from "./i18n.js";
import { api, quoteFeed, reviewNotice } from "./api.js";
import { useLayoutEffect, useState } from "./lib.js";
import { home, names, tr, tutorial } from "./market.js";
import { Icon, Modal, onDemand } from "./ui.js";
import * as overview from "./public-overview.js";

// The viewer has its own theme switch and can follow the system preference.
function syncBrowserColor() {
  const { theme, systemTheme } = document.documentElement.dataset;
  document.querySelector('meta[name="theme-color"]').content = (theme || systemTheme) === "light" ? "#ffffff" : "#000000";
}
syncBrowserColor();
window.addEventListener("qp:theme", syncBrowserColor);

const label = tr("Read only", "只读演示");
const brand = tr("Advisor · Read only", "Advisor · 只读演示");
const pages = ["", "results", "stock", "news", "alerts", "activity", "team", "settings", "intraday", "models"];
const resultsLabel = tr("Track record", "公开战绩");
const ResultsPage = onDemand(() => import("./results.js"), "ResultsPage");
const ResultsSummary = onDemand(() => import("./results.js"), "ResultsSummary");
function allows({path, params}) {
  const [page = "", sub] = path;
  if (!pages.includes(page)) return false;
  const keys = Object.keys(params);
  if (page === "stock") return path.length === 2 && Object.hasOwn(names, sub.toUpperCase()) &&
    keys.every(k => k === "see" && params[k] === "plan");
  if (page === "models" && sub === "calibration") return path.length === 2 && !keys.length;
  if (path.length > 1) return false;
  if (page === "news") return keys.every(k => k === "symbol" && Object.hasOwn(names, params[k]));
  if (page === "models" || page === "settings") return keys.every(k => k === "group" && /^[a-z_-]+$/.test(params[k]));
  if (page === "intraday") return keys.every(k => k === "tab" && ["local", "portfolio", "parallel", "desk"].includes(params[k]));
  return !keys.length;
}

// Leave chart, comparison, history, sources, disclosure and navigation controls native.
// Tag mutations at their entry point, including buttons that would otherwise open
// an editable dialog or a device picker without first making an API request.
const actions = [
  ".add-symbol", ".ask", ".suggest-btn", ".stock-actions button:not([data-open-plan])", "[data-try]",
  ".ticket-card button:not(.card-toggle)", ".ticket-card input", ".ticket-card select",
  ".event-watch button.btn", ".event-watch form", "[aria-controls=event-watch]",
  ".alert-tools button", "a[download]", "a[href^='/api/']", "input[type=file]",
  ".day-guide button:not(.card-toggle):not([aria-expanded])",
  ".day-page form", ".day-page textarea", ".day-page input", ".day-page select",
  ".day-page button.btn.primary", "button.danger", ".plan-size input", ".plan-size button", ".plan-multiplier", ".share-target",
  ".tv-plus", ".review-action button", ".long-arrange button.btn", ".event-approval button.btn", ".long-decide button.btn.primary",
].join(",");
function protectedControl(target) {
  if (!target?.closest || target.closest("[data-download],[data-view-filter],.sidebar,.mobile-bar,.settings-nav")) return false;
  if (target.closest(actions)) return true;
  const page = location.hash.slice(2).split(/[/?]/)[0];
  if (["settings","models","team"].includes(page) &&
      target.closest("input:not([type=search]),textarea,select,[role=switch],button.btn:not(.ghost),button[type=submit]")) return true;
  return false;
}

const download = tr("Download & try", "下载并尝试");

// Keep the status dot and pause warning in step with Review. The normal page
// reload is batched and can also wait on an unrelated research request.
export function useQuoteFeed() {
  const [, redraw] = useState(0);
  useLayoutEffect(() => {
    const update = () => redraw(n => n + 1);
    window.addEventListener("qp:quotes", update);
    return () => window.removeEventListener("qp:quotes", update);
  }, []);
  return quoteFeed();
}

function Review() {
  const [notice, set] = useState(reviewNotice);
  useLayoutEffect(() => {
    // Price pulses can arrive more often than the displayed minute changes.
    const update = () => {
      const next = reviewNotice();
      set(old => old?.research === next?.research && old?.prices === next?.prices &&
        old?.counts === next?.counts && old?.first === next?.first && old?.pending === next?.pending ? old : next);
    };
    window.addEventListener("qp:review", update);
    window.addEventListener("qp:quotes", update);
    update();
    return () => {
      window.removeEventListener("qp:review", update);
      window.removeEventListener("qp:quotes", update);
    };
  }, []);
  if (!notice) return null;
  const title = notice.counts
    ? tr(notice.counts + " under review", notice.counts + "待复核")
    : tr("Update under review", "新内容待复核");
  const synced = notice.pending ? tr("Last verified edition", "上次核验版本")
    : notice.counts ? tr("Other content synced", "其余内容同步") : tr("Verified research", "已核验研判");
  // One line, and the times behind it. What changes is in the summary, so a screen reader hears it folded.
  return html`<div class="banner info" role="status" data-review-pending><details>
    <summary class="review-title"><${Icon} name="info" />
      <strong>${title}</strong>
      ${notice.pending && html`<span>${tr("New edition under review", "新一批内容复核中")}</span>`}
      ${!notice.prices && html`<span>${tr("Quotes paused", "行情暂停")}</span>`}
      <span class="review-more">${tr("Times", "看时间")}<${Icon} name="chevron" size=${12} /></span>
    </summary>
    <dl>
      ${notice.first && html`<div><dt>${tr("First flagged", "最早提交")}</dt><dd>${notice.first}</dd></div>`}
      <div><dt>${synced}</dt><dd>${notice.research}</dd></div>
      <div><dt>${tr("Market sync", "行情同步")}</dt>
        <dd>${notice.prices || tr("Paused", "暂停")}</dd></div>
    </dl>
    <div class="review-zone">${tr("Times in ET", "以上为美东时间")}</div>
  </details></div>`;
}

function Footer() {
  return html`<div class="mode-indicator"><span class="mode-dot"></span>Alpaca Paper
      <a class="public-home" href=${home}>${tr("Main site", "返回官网")}<${Icon} name="chevron" size=${12}/></a>
    </div>
    <a class="btn small public-download" href=${home + "download/"}>${download}<${Icon} name="chevron" size=${13} /></a>`;
}

function Host({ blocked }) {
  const [visible, show] = useState(false);
  useLayoutEffect(() => {
    if (blocked) {
      show(true);
      location.replace("#/");
    }
  }, [blocked]);
  useLayoutEffect(() => {
    const events = ["qp:download", "qp:assistant-open", "qp:open-event-watch"];
    const prompt = (event) => { event?.stopImmediatePropagation(); show(true); };
    // Intercept before any stateful handlers (including keyboard submission).
    const guard = event => {
      if (event.type === "click") {
        const anchor = event.target.closest?.('a[href^="#/"]');
        if (anchor && !pages.includes(anchor.hash.slice(2).split(/[/?]/)[0])) {
          event.preventDefault(); // Keep the current page, while allowing the menu to close.
          prompt();
          return;
        }
      }
      if (event.type === "keydown" && (event.metaKey || event.ctrlKey || event.altKey ||
          (event.key.length !== 1 && event.key !== "Enter"))) return;
      if (!protectedControl(event.target)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      event.target.closest("details.menu")?.removeAttribute("open");
      prompt();
    };
    for (const name of events) window.addEventListener(name, prompt, true);
    for (const name of ["click", "submit", "keydown", "beforeinput"]) window.addEventListener(name, guard, true);
    return () => {
      for (const name of events) window.removeEventListener(name, prompt, true);
      for (const name of ["click", "submit", "keydown", "beforeinput"]) window.removeEventListener(name, guard, true);
    };
  }, []);
  if (!visible) return null;
  return html`<${Modal} title=${tr("Read-only demo", "只读演示")} onClose=${() => show(false)}>
    <p class="public-explainer">${tr(
      "Nothing can be changed in the demo. The tutorial lets you try approving a plan, editing an order and asking the assistant. To use Advisor with your own stocks, download it and run it on your device.",
      "演示里的内容不能修改。批准计划、改订单、问助理这些操作，可以去新手教程里练一遍。想用在自己的股票上，就下载 Advisor，在自己的设备上运行。"
    )}</p>
    <div class="public-choices">
      <a class="btn primary" data-tutorial href=${tutorial}>${tr("Open the tutorial", "打开新手教程")}<${Icon} name="chevron" /></a>
      <a class="btn public-download" data-download href=${home + "download/"}>${download}<${Icon} name="chevron" /></a>
    </div>
  <//>`;
}

function Offline() {
  useLayoutEffect(() => {
    const resume = () => api.get("/meta").then(() => location.reload(), () => {});
    window.addEventListener("qp:verified", resume);
    return () => window.removeEventListener("qp:verified", resume);
  }, []);
  return html`<main class="empty public-waiting">
    <a class="brand" href=${home}><img src="/static/mark.svg" alt="" width="36" height="36"/>QuantPixie</a>
    <section>
      <div class="public-label">${brand}</div>
      <h1><span role="status">${tr("Research is unavailable.", "研究数据暂不可用")}</span></h1>
      <p>${tr(
        "The dashboard is waiting for a verified update. Try again in a moment, or go through the tutorial in the meantime.",
        "看板正在等待通过核验的数据。请稍后重试，也可以先去练一遍新手教程。"
      )}</p>
      <div class="row wrap">
        <button class="btn primary" onClick=${() => location.reload()}>${tr("Retry", "重试")}</button>
        <a class="btn" href=${tutorial}>${tr("Open the tutorial", "打开新手教程")}</a>
      </div>
      <div class="row wrap public-source">
        <a href=${home + "plan/"}>${tr("Read the example plan", "看示例计划")}<${Icon} name="chevron" size=${14}/></a>
        <a href=${home + "download/"}>${download}<${Icon} name="chevron" size=${14}/></a>
      </div>
    </section>
  </main>`;
}

const disclaimer = tr("Holdings and fills come from the paper account. AI analysis and translations can be wrong.",
  "持仓和成交仅来自独立模拟盘。AI 研判和翻译可能出错，不构成投资建议。");
export const visitor = { pages, allows, label, brand, disclaimer, tutorial, Host, Footer, Review, Offline,
  resultsLabel, ResultsPage, ResultsSummary, ...overview };
