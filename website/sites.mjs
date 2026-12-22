// Same-origin facade for a private ChatGPT Sites deployment. Only the fixed
// presentation paths can reach the service. Do not forward browser headers.
import { viewName } from "./view.mjs";

const headers = {
  "Cache-Control": "private, no-store",
  "Content-Type": "application/json",
  "Referrer-Policy": "no-referrer",
  "Cross-Origin-Resource-Policy": "same-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Robots-Tag": "noindex",
};
const empty = status => new Response(null, {status,headers});

// An unavailable or misconfigured service must never resurrect the old store.
export const sitesEnabled = env => env.DISPLAY_BACKEND != null || env.SITES_SERVICE != null;

export async function relay(request, env) {
  const url = new URL(request.url), path = url.pathname;
  const head = request.method === "HEAD";
  const read = head || request.method === "GET";
  if (url.origin !== "https://quantpixie.com" || url.search || url.username || url.password ||
      request.headers.get("Sec-Fetch-Site") === "cross-site") return empty(404);
  const feed = read
    ? (path.startsWith("/api/view/") && viewName(path.slice(10)) ? "view" :
       path === "/api/demo" ? "demo" : path === "/api/research" ? "research" : null)
    : (path === "/_publish/view" ? "view" : path === "/_publish/demo" ? "demo" :
       path === "/_publish/research" ? "research" : null);
  if (!feed) return empty(404);
  const failed = () => read && feed !== "view"
    ? new Response(head ? null : "null", {headers}) : empty(503);
  const verify = feed === "view" ? env.VERIFY_VIEW : feed === "demo" ? env.VERIFY_KEY : env.VERIFY_RESEARCH;
  if (!verify || (feed === "view" && env.VIEW_DISTRIBUTION !== "licensed")) return empty(404);
  if (env.DISPLAY_BACKEND !== "sites" || !env.SITES_SERVICE) return failed();
  try {
    // The token and its only allowed destination are one server-side secret.
    const {origin,token} = JSON.parse(env.SITES_SERVICE);
    if (typeof origin !== "string" || !/^https:\/\/[a-z0-9-]+(?:\.[a-z0-9-]+)?\.chatgpt\.site$/.test(origin) ||
        typeof token !== "string" || !token || /\s/.test(token)) return failed();
    const upstream = new Headers({"OAI-Sites-Authorization":"Bearer "+token,"X-QP-Verifier":verify});
    let body;
    if (!read) {
      const signature = request.headers.get("X-Demo-Signature") || "";
      if (request.method !== "PUT" || request.headers.has("Origin") ||
          !/^[A-Za-z0-9+/]{86}==$/.test(signature)) return empty(405);
      const size = Number(request.headers.get("content-length"));
      if (!Number.isSafeInteger(size) || size < 1 || size > (feed === "view" ? 2**21 : 16384)) return empty(413);
      body = await request.arrayBuffer();
      if (body.byteLength !== size) return empty(400);
      upstream.set("Content-Type","application/octet-stream");
      upstream.set("X-Demo-Signature",signature);
    }
    const response = await fetch(origin + path, {
      method:request.method, headers:upstream, body, redirect:"manual",
      signal:AbortSignal.timeout(read ? 12000 : 30000),
    });
    // A login screen, redirect or proxy error must never count as a receipt.
    if (response.headers.get("X-QuantPixie-Backend") !== "qp-display-v1" ||
        !/^application\/json(?:;|$)/i.test(response.headers.get("content-type") || "")) return failed();
    if (read && response.status === 200)
      return new Response(head ? null : response.body, {headers});
    if (!read && response.status === 204) return empty(204);
    if (!read && feed === "view" && response.status === 200)
      return new Response(response.body, {headers});
    if ([400,403,404,405,409,410,413,422].includes(response.status)) return empty(response.status);
    return failed();
  } catch { return failed(); }
}
