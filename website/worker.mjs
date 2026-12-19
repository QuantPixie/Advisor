import feed from "./feed.mjs";
export { DemoSnapshot } from "./feed.mjs";

const denied = () => new Response(null, { status: 405, headers: { Allow: "GET, HEAD" } });
const privateHeaders = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== "GET" && request.method !== "HEAD") {
      // The operator can only deliver a signed, redacted snapshot. This is never
      // forwarded to a dashboard. Reject browser writes before reading a body.
      if (url.pathname === "/_publish/demo" && request.method === "PUT" && url.protocol === "https:" &&
          url.hostname === "quantpixie.com" && !url.search && env.STORE &&
          !request.headers.has("Origin") && /^[A-Za-z0-9+/]{86}==$/.test(request.headers.get("X-Demo-Signature") || "")) {
        return feed.fetch(request, env);
      }
      return denied();
    }
    if (url.hostname === "www.quantpixie.com" || (url.hostname === "quantpixie.com" && url.protocol === "http:")) {
      url.protocol = "https:";
      url.hostname = "quantpixie.com";
      url.port = "";
      return Response.redirect(url, 308);
    }
    if (/^\/(?:zh\/)?(?:community|cloud|pricing)(?:\/|$)/i.test(url.pathname)) {
      return new Response(null, { status: 410, headers: privateHeaders });
    }
    if (url.pathname === "/api/demo" && !url.search) {
      let value = null;
      try {
        const response = await feed.fetch(new Request("https://feed/"), env);
        if (response?.ok) value = await response.json();
      } catch { /* The viewer will explicitly indicate a lost connection. */ }
      return new Response(request.method === "HEAD" ? null : JSON.stringify(value), {
        headers: { ...privateHeaders, "Content-Type": "application/json" },
      });
    }
    if (/^\/(?:api|_publish|mcp|ws)(?:\/|$)/.test(url.pathname)) {
      return new Response(null, { status: 404, headers: privateHeaders });
    }
    return env.ASSETS.fetch(request);
  },
};
