// How often each page is opened in a day. One total per page and nothing else is kept. There is no
// cookie, no address and no way to tell which pages one visitor read. The privacy page says the same.
const names = ["", "plan/", "pro/", "download/", "demo/", "sources/", "brand/", "privacy/", "terms/"];
export const pages = names.flatMap((name) => ["/" + name, "/zh/" + name]);
const robot = /bot|crawl|spider|slurp|preview|monitor|headless|lighthouse|curl|wget|python|axios|okhttp|go-http|java\//i;
const store = (env) => env.STORE.get(env.STORE.idFromName("visits-v1"));
const today = () => new Date().toISOString().slice(0, 10);

// Totals wait in memory and are written together, so a busy hour costs a few writes. What a Worker
// still holds when it stops is lost, and the figures are therefore a little low.
let waiting = {}, next = 0, gap = 10_000;
async function write(env) {
  const batch = waiting;
  waiting = {};
  const response = await store(env).fetch("https://visits/", { method: "POST", body: JSON.stringify(batch) });
  if (response.ok) gap = (await response.json()).busy ? 60_000 : 10_000;
}
export function count(request, status, env, ctx, delay = 10_000) {
  const page = new URL(request.url).pathname, { headers } = request, agent = headers.get("User-Agent");
  if (!env.STORE || !ctx || request.method !== "GET" || ![200, 304].includes(status) || !pages.includes(page) ||
      !agent || robot.test(agent) || /prefetch|prerender/i.test(headers.get("Sec-Purpose") || headers.get("Purpose") || "")) return;
  const day = (waiting[today()] ??= {});
  day[page] = (day[page] || 0) + 1;
  if (Date.now() < next) return;
  next = Date.now() + gap;
  ctx.waitUntil(new Promise((resolve) => setTimeout(resolve, delay)).then(() => write(env)).catch(() => {}));
}

// The maintainer reads the totals with a private token. The Worker knows only its SHA-256.
export async function report(request, env) {
  const url = new URL(request.url), days = Number(url.searchParams.get("days") || 30);
  const token = request.headers.get("Authorization")?.match(/^Bearer ([\w-]{32,128})$/)?.[1];
  if (!token || !env.VISITS_SHA256 || !env.STORE || !Number.isInteger(days) || days < 1 || days > 120) return null;
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token)));
  if (Array.from(digest, (n) => n.toString(16).padStart(2, "0")).join("") !== env.VISITS_SHA256) return null;
  return store(env).fetch("https://visits/?days=" + days);
}

// Inside the Durable Object. Each day is one record, and its input gate keeps two writes apart.
export async function storedVisits({ storage }, request) {
  if (request.method === "GET") {
    const days = Number(new URL(request.url).searchParams.get("days")), start = Date.parse(today());
    const keys = Array.from({ length: days }, (_, i) => new Date(start - i * 86400e3).toISOString().slice(0, 10));
    return Response.json(Object.fromEntries(await storage.get(keys)));
  }
  let opened = 0;
  for (const [day, added] of Object.entries(await request.json())) {
    const totals = (await storage.get(day)) || {};
    for (const [page, n] of Object.entries(added)) totals[page] = (totals[page] || 0) + n;
    await storage.put(day, totals);
    opened = Object.values(totals).reduce((sum, n) => sum + n, 0);
  }
  return Response.json({ busy: opened > 2000 });
}
