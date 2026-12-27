import feed from "./feed.mjs";
import { relay, sitesEnabled } from "./sites.mjs";
import { view } from "./view.mjs";
import { count, report } from "./visits.mjs";
export { DemoSnapshot } from "./feed.mjs";

const denied = () => new Response(null, { status: 405, headers: { Allow: "GET, HEAD" } });
const privateHeaders = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
};

// Addresses of earlier versions of the site. The download page keeps the section names of the old one.
const moved = { "open-source": ["download/", 308], pricing: ["#free", 302], cloud: ["#always-on", 302], community: ["", 302] };

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method !== "GET" && request.method !== "HEAD") {
      // The operator can only deliver a signed, redacted snapshot. This is never
      // forwarded to a dashboard. Reject browser writes before reading a body.
      if (["/_publish/demo", "/_publish/research", "/_publish/view"].includes(url.pathname) && request.method === "PUT" && url.protocol === "https:" &&
          url.hostname === "quantpixie.com" && !url.search && (env.STORE || sitesEnabled(env)) &&
          !request.headers.has("Origin") && /^[A-Za-z0-9+/]{86}==$/.test(request.headers.get("X-Demo-Signature") || "")) {
        if (sitesEnabled(env)) return relay(request,env);
        return url.pathname === "/_publish/view" ? view(request, env) : feed.fetch(request, env);
      }
      return denied();
    }
    if (url.hostname === "www.quantpixie.com" || (url.hostname === "quantpixie.com" && url.protocol === "http:")) {
      url.protocol = "https:";
      url.hostname = "quantpixie.com";
      url.port = "";
      return Response.redirect(url, 308);
    }
    const old = url.pathname.match(/^\/(zh\/)?(open-source|community|cloud|pricing)(?:\/|$)/i);
    if (old) {
      const [target, status] = moved[old[2].toLowerCase()];
      return new Response(null, { status, headers: { ...privateHeaders, Location: url.origin + (old[1] ? "/zh/" : "/") + target } });
    }
    if (url.pathname === "/_visits") {
      const totals = await report(request, env);
      return new Response(totals?.body ?? null, { status: totals ? 200 : 404, headers: { ...privateHeaders, "Content-Type": "application/json" } });
    }
    if (sitesEnabled(env) && (url.pathname.startsWith("/api/view/") ||
        ["/api/demo", "/api/research"].includes(url.pathname))) return relay(request,env);
    if (url.pathname.startsWith("/api/view/")) return view(request, env);
    if (["/api/demo", "/api/research"].includes(url.pathname) && !url.search) {
      let value = null;
      try {
        const response = await feed.fetch(new Request("https://feed" + url.pathname), env);
        if (response?.ok) value = await response.json();
      } catch { /* The viewer will explicitly indicate a lost connection. */ }
      return new Response(request.method === "HEAD" ? null : JSON.stringify(value), {
        headers: { ...privateHeaders, "Content-Type": "application/json" },
      });
    }
    if (/^\/(?:api|_publish|mcp|ws)(?:\/|$)/.test(url.pathname)) {
      return new Response(null, { status: 404, headers: privateHeaders });
    }
    const asset = await env.ASSETS.fetch(request);
    count(request, asset.status, env, ctx);
    // A 304 updates the cached CSP too. Keep the chart policy identical
    // on first load and when revalidating a previously visited demo.
    if ([200, 304].includes(asset.status) && /^\/(?:zh\/)?demo\/(?:guide\/)?$/.test(url.pathname)) {
      // Advisor uses inline styles for live charts and meters, but no inline script.
      const page = new Response(asset.body, asset);
      page.headers.set("Content-Security-Policy",
        "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'");
      return page;
    }
    return asset;
  },
};
