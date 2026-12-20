// Replaces the entire dashboard transport at website build time. Page names,
// form inputs and query strings are never used as network destinations.
import { initialSession, language } from "./i18n.js";
import { activity, iso, meta, newsPage, overview, status, tr } from "./market.js";

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
export const getSession = async () => initialSession;
export const watchBuild = () => {};
export const query = params => "?" + new URLSearchParams(params);
export const promptDownload = () => window.dispatchEvent(new Event("qp:download"));

let paper = null, research = null, reading = null, loaded = false, delayed = false, started = false;
const seconds = () => Date.now() / 1000;
async function read(path) {
  try {
    const response = await fetch(path, { credentials: "omit", cache: "no-store", redirect: "error",
      signal: AbortSignal.timeout(10000) });
    const value = response.ok && await response.json();
    return value?.v === 1 && Number.isSafeInteger(value.asof) ? value : null;
  } catch { return null; }
}
function refresh() {
  if (reading) return reading;
  reading = Promise.all([read("/api/demo"), read("/api/research")]).then(([next, cards]) => {
    delayed = !next || (paper && next.asof < paper.asof);
    if (!delayed) paper = next;
    const previousCards = research;
    research = cards && seconds() - cards.asof <= 900 ? cards : null;
    const update = loaded;
    loaded = true;
    reading = null;
    if (update) {
      const events = ["advisory", "connected", "delivered"];
      if (previousCards?.asof !== research?.asof) events.push("public-refresh");
      for (const name of events) {
        window.dispatchEvent(new CustomEvent("qp:" + name, { detail: {} }));
      }
    }
  });
  return reading;
}

export function connectLive() {
  if (started) return;
  started = true;
  const check = () => { if (!document.hidden) refresh(); };
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pageshow", event => { if (event.persisted) check(); });
  setInterval(check, 60000);
}

async function get(path) {
  const [name, search] = path.split("?");
  if (name === "/meta") return meta;
  if (name === "/activity" && search === "limit=0") return { latest_error_id: 0 };
  if (name === "/alerts" && search === "limit=1") return { unread: 0 };
  if (name.endsWith("/orders") || name.endsWith("/progress") || name.startsWith("/work/")) return {};
  if (!loaded) await refresh();
  const state = !paper ? "offline" : delayed || seconds() - paper.asof > 360 ? "late" : paper.state;
  const data = overview(paper, research && seconds() - research.asof <= 900 ? research : null, state);
  if (name === "/overview") return data;
  if (name === "/activity") return activity(data);
  if (name === "/alerts") {
    const items = [];
    if (paper && ["paused", "late", "pending"].includes(state)) {
      items.push({ id: 1, title: status[state], body: "Alpaca Paper", level: state === "paused" ? "urgent" : "notice",
        created_at: iso(paper.asof), read_at: iso(paper.asof), deliveries: {} });
    }
    return { items, unread: 0 };
  }
  if (name === "/news") return newsPage(data, new URLSearchParams(search));
  const row = data.watchlist.find(r => name === "/stocks/" + r.symbol);
  if (row) return { name: row.name, watch: row, advisory: row.advisory, history: row.history,
    trading: { enabled: false }, errors: {}, paper, state };
  throw new ApiError(404, tr("No public record", "暂无公开记录"));
}
async function blocked() {
  promptDownload();
  throw new ApiError(405, tr("Read only", "只读演示"));
}
export const api = Object.freeze({
  get, readOnly: true, post: blocked, put: blocked, patch: blocked, del: blocked,
  chooseLanguage: next => {
    if (next !== language) location.assign((next === "zh" ? "/zh/demo/" : "/demo/") + location.hash);
  },
});
