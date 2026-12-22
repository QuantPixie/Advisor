// Prices as the market source pushes them. The server folds the trades it is sent into one small
// event a second; this keeps the latest of each symbol, so a page can show it without asking for anything.

import { useEffect, useState } from "./lib.js";

const latest = new Map();  // symbol -> { price, change_pct, at }
const pages = new Set();

window.addEventListener("qp:tick", ({ detail }) => {
  const at = Date.now();
  for (const [symbol, [price, change]] of Object.entries(detail.prices || {})) latest.set(symbol, { price, change_pct: change, at, as_of: detail.as_of?.[symbol] });
  pages.forEach((redraw) => redraw());
});

/**
 * Redraw with every batch of pushed prices. Returns `fresh(symbol, since)`: the price pushed for a
 * symbol after `since` (when the page's own data arrived), or null when what the page loaded is newer.
 */
export function useTicks() {
  const [, redraw] = useState(0);
  useEffect(() => {
    const bump = () => redraw((count) => count + 1);
    pages.add(bump);
    return () => pages.delete(bump);
  }, []);
  return (symbol, since = 0) => {
    const tick = latest.get(symbol);
    return tick && tick.at >= since ? tick : null;
  };
}

// What the trade stream told of each stock's newest bars (``bars`` events), the last few of each, so
// that a chart whose data was read a moment before them can catch up with what it missed.
const told = new Map();  // symbol -> [{ n, m, d, s }]
const TOLD_KEPT = 180;

window.addEventListener("qp:chart_source", () => {
  latest.clear();
  told.clear();
  pages.forEach((redraw) => redraw());
});

window.addEventListener("qp:bars", ({ detail }) => {
  for (const [symbol, entry] of Object.entries(detail || {})) {
    const kept = told.get(symbol) || told.set(symbol, []).get(symbol);
    kept.push(entry);
    if (kept.length > TOLD_KEPT) kept.splice(0, kept.length - TOLD_KEPT);
  }
});

/** What the stream told of `symbol` after its `n`th, in the service's same telling (`epoch`): oldest first. */
export const toldSince = (symbol, n, epoch) => (told.get(symbol) || []).filter((entry) => entry.e === epoch && entry.n > n);

/** A position's gain in percent at a price: a short gains as the price falls. */
export const gainAt = (price, cost, short = false) => (cost ? (short ? -1 : 1) * (price / cost - 1) * 100 : null);
