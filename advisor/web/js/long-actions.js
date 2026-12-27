// The dashboard can offer a card before loading its trading and plan editors.
import { api } from "./api.js";
import { html } from "./i18n.js";
import { useLayoutEffect, useState } from "./lib.js";
import { onDemand } from "./ui.js";

const LongCard = onDemand(() => import("./longcard.js"), "LongCard");
const OPEN = "qp:long-card";
export const alertLink = (alert) => alert.portfolio_id
  ? `#/intraday?tab=parallel&position=${encodeURIComponent(alert.portfolio_id)}`
  : alert.symbol ? `#/stock/${alert.symbol}?act=1&alert=${alert.id}`
    + (alert.advisory_id && alert.plan_step ? `&plan=${alert.advisory_id}&step=${encodeURIComponent(alert.plan_step)}` : "")
    : "#/alerts";
export const LEVEL_TONE = { urgent: "critical", plan: "accent", notice: "accent", digest: "good", info: "accent" };
export const LEVEL_ICON = { urgent: "alert", plan: "target", notice: "bell", digest: "doc", info: "info" };

/**
 * Open the card for one stock, over the page the reader is on. `alert`: the alert that brought them,
 * shown as what happened (`alertId` where the caller has only its number); `focus`: the item to open
 * first (`itemKey`), where the caller knows it.
 */
export const openLongCard = (detail) => window.dispatchEvent(new CustomEvent(OPEN, { detail }));

/** Interrupt only an idle, visible dashboard. The toast still works while the reader is busy. */
let showing = false;
export function canInterrupt() {
  return !showing && !document.hidden && !location.hash.startsWith("#/intraday")
    && !document.querySelector('[role="dialog"], [aria-modal="true"], dialog[open]')
    && !document.activeElement?.closest("input, textarea, select, form, [contenteditable=true], .ticket-card")
    && !window.getSelection()?.toString();
}

/**
 * For a link that leads to a stock's page: a plain click opens the card here instead, and a click
 * that asks for another tab or window still follows the link.
 */
export const cardLink = (detail) => (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button) return;
  event.preventDefault();
  openLongCard(detail);
};

/** What an item of the card is called: a step by its id, an event by its id, a choice of way by its topic,
 * and the sale an answer calls for by the event it answers. */
export const itemKey = (kind, id) => `${kind === "checkpoint" || kind === "event" ? "e" : kind === "way" ? "w" : kind === "exit" ? "x" : "s"}:${id}`;
/** The same sale as something put off (`keep`): that of one answer, given at `at`. A later one is offered again. */
export const putOff = (id, at) => `${itemKey("exit", id)}@${at}`;

const KEPT = "qp.long.kept";
let visit = null;
const keptOnFile = () => {
  if (api.history) return visit || {};
  if (visit) return visit;
  try { return JSON.parse(localStorage.getItem(KEPT)) || {}; } catch { return {}; }
};
/**
 * What the reader chose to leave as it is - a line kept as a reminder, an event kept for their own
 * judgment - under the plan it was said of: nothing asks about it again until the plan is another.
 * It is kept in this browser: a choice about what to be asked, never a step of the plan.
 */
export const kept = (symbol, advisoryId) => {
  const mine = keptOnFile()[symbol];
  return new Set(mine && mine.plan === advisoryId && Array.isArray(mine.keys) ? mine.keys : []);
};
/** Keep an item as it is (`on`), or have it asked about again. Pages that list what waits are told (`qp:kept`). */
export function keep(symbol, advisoryId, key, on = true) {
  const keys = kept(symbol, advisoryId);
  if (on) keys.add(key); else keys.delete(key);
  const next = { ...keptOnFile(), [symbol]: { plan: advisoryId, keys: [...keys] } };
  if (api.history) visit = next;
  else try { localStorage.setItem(KEPT, JSON.stringify(next)); visit = null; } catch { visit = next; }
  window.dispatchEvent(new CustomEvent("qp:kept", { detail: { symbol } }));
}

/** Offer the sale an answer calls for again, however it was put off: it has just been given, or its order is asked for. */
export function offerAgain(symbol, advisoryId, id) {
  for (const key of kept(symbol, advisoryId)) if (key.startsWith(putOff(id, ""))) keep(symbol, advisoryId, key, false);
}

/** Where the card is drawn: once, at the top of the page, for whoever asks for it (`openLongCard`). */
export function LongCardHost() {
  const [asked, setAsked] = useState(null);
  useLayoutEffect(() => {
    const open = (event) => {
      if (!event.detail?.symbol) return;
      showing = true;
      setAsked({ ...event.detail, symbol: event.detail.symbol.toUpperCase(), n: Date.now() });
    };
    const close = () => { showing = false; setAsked(null); };
    const sync = (event) => {
      if (event.key === KEPT || event.key === null) window.dispatchEvent(new CustomEvent("qp:kept"));
    };
    window.addEventListener("storage", sync);
    window.addEventListener(OPEN, open);
    window.addEventListener("hashchange", close);  // the page under it is another page now
    window.addEventListener("qp:unauthorized", close);
    return () => {
      showing = false;
      window.removeEventListener("storage", sync);
      window.removeEventListener(OPEN, open);
      window.removeEventListener("hashchange", close);
      window.removeEventListener("qp:unauthorized", close);
    };
  }, []);
  return asked && html`<${LongCard} key=${`${asked.symbol}:${asked.n}`} symbol=${asked.symbol} alert=${asked.alert} alertId=${asked.alertId} answered=${asked.answered} focus=${asked.focus} planId=${asked.planId} linkedStep=${asked.linkedStep}
    onClose=${() => { showing = false; setAsked(null); }} />`;
}
