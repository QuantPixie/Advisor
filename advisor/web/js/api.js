// Thin client for the JSON API and the server-sent event stream.

import { initialBuild, t } from "./i18n.js";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(method, path, body) {
  const response = await fetch(`/api${path}`, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && path !== "/login") window.dispatchEvent(new Event("qp:unauthorized"));
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, payload?.detail || t`请求失败（${response.status}）`);
  return payload;
}

export const api = {
  get: (path) => request("GET", path),
  post: (path, body = {}) => request("POST", path, body),
  put: (path, body) => request("PUT", path, body),
  patch: (path, body) => request("PATCH", path, body),
  del: (path) => request("DELETE", path),
};

let pageBuild = initialBuild;

/** Keep the first build the page could read, even when its startup request failed. */
export async function getSession() {
  const session = await api.get("/session");
  pageBuild ||= session?.build;
  return session;
}

/** Build a query string, dropping empty values. */
export function query(params) {
  const entries = Object.entries(params).filter(([, value]) => value !== "" && value != null && value !== false);
  return entries.length ? `?${new URLSearchParams(entries)}` : "";
}

const LIVE_EVENTS = ["event_monitor", "intraday", "news", "advisory", "alert", "delivered", "quotes", "tick", "bars", "orders", "job", "progress", "settings", "background", "plan",
  "discussion", "assistant", "activity", "comparison", "work", "chart_source", "rtpr"];
let stream = null;
const BUILD_CHECK_MS = 10 * 60 * 1000;

/** Re-broadcast server events as window events (`qp:news`, `qp:alert`, ...). */
export function connectLive() {
  if (stream) return;
  stream = new EventSource("/api/events");
  let interrupted = false;
  stream.addEventListener("error", () => { interrupted = true; });
  stream.addEventListener("open", () => {
    if (interrupted) window.dispatchEvent(new Event("qp:reconnected"));
    interrupted = false;
  });
  stream.addEventListener("hello", () => window.dispatchEvent(new Event("qp:connected")));
  for (const kind of LIVE_EVENTS) {
    stream.addEventListener(kind, (event) => {
      window.dispatchEvent(new CustomEvent(`qp:${kind}`, { detail: JSON.parse(event.data) }));
    });
  }
}

/** Check the running page against the server without disturbing work in progress. */
export function watchBuild(onUpdate) {
  const seen = new Set();
  const check = () => getSession().then((session) => {
    const build = session?.build;
    if (build && build !== pageBuild && !seen.has(build)) {
      seen.add(build);
      onUpdate();
    }
  }, () => {});
  const onVisibility = () => { if (document.visibilityState === "visible") check(); };
  const onPageShow = (event) => { if (event.persisted) check(); };
  window.addEventListener("qp:reconnected", check);
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("pageshow", onPageShow);
  const timer = setInterval(check, BUILD_CHECK_MS);
  return () => {
    window.removeEventListener("qp:reconnected", check);
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("pageshow", onPageShow);
    clearInterval(timer);
  };
}
