// Only linked into the website build. The Worker denies all dashboard requests,
// including writes made without clicking these controls.
import { html } from "./i18n.js";
import { useLayoutEffect, useState } from "./lib.js";
import { home, names, tr } from "./market.js";
import { Icon, Modal } from "./ui.js";
import * as overview from "./public-overview.js";
import * as stock from "./public-stock.js";

const label = tr("Read only", "只读演示");
const pages = ["", "stock", "news", "alerts", "activity"];
function allows({path, params}) {
  const [page = "", symbol] = path;
  if (!pages.includes(page)) return false;
  if (page === "stock") return path.length === 2 && Object.hasOwn(names, symbol.toUpperCase()) &&
    Object.keys(params).every(k => k === "see" && params[k] === "plan");
  return path.length <= 1 && Object.keys(params).every(k => page === "news" && k === "symbol" && Object.hasOwn(names, params[k]));
}

const download = tr("Download & try", "下载并尝试");
function Footer() {
  return html`<div class="mode-indicator"><span class="mode-dot"></span>Alpaca Paper · ${label}</div>
    <a class="btn small" href=${home + "open-source/"}>${download}<${Icon} name="chevron" size=${13} /></a>`;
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
    const events = ["qp:download", "qp:long-card", "qp:assistant-open", "qp:stock-goto"];
    const prompt = () => show(true);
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
      if (!event.target.closest?.(".add-symbol, .ask, .suggest-btn, .stock-actions button, [data-try]")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      event.target.closest("details.menu")?.removeAttribute("open");
      prompt();
    };
    for (const name of events) window.addEventListener(name, prompt);
    for (const name of ["click", "submit", "keydown"]) window.addEventListener(name, guard, true);
    return () => {
      for (const name of events) window.removeEventListener(name, prompt);
      for (const name of ["click", "submit", "keydown"]) window.removeEventListener(name, guard, true);
    };
  }, []);
  if (!visible) return null;
  return html`<${Modal} title=${tr("Read-only demo", "只读演示")} onClose=${() => show(false)}>
    <a class="btn primary" data-download href=${home + "open-source/"}>${download}<${Icon} name="chevron" /></a>
  <//>`;
}

const disclaimer = tr("Paper results and dated research are for illustration only. AI can be wrong.",
  "模拟收益和历史研判仅供演示，AI 可能出错，不构成投资建议。");
export const visitor = { pages, allows, label, disclaimer, Host, Footer, ...overview, ...stock };
