import { storedView } from "./view.mjs";
import { storedVisits } from "./visits.mjs";

// Private Durable Object. Each named instance stores one public snapshot, or the daily page totals.
// There is no path to the operator, a broker, a model, or a dashboard from the Worker.
const symbols = new Set(["AAPL", "AMZN", "AVGO", "BRK.B", "COST", "GOOGL", "JPM", "LLY", "META", "MSFT", "NFLX", "NVDA", "SPY", "UNH", "V", "XOM"]);
const reasons = new Set(["trend", "balance", "risk", "wait", "rotate"]);
const int = (n, low, high) => Number.isSafeInteger(n) && n >= low && n <= high;
const bps = n => int(n, -10000, 1000000);
const weight = n => int(n, 0, 10000);
const quantity = n => int(n, 1, 1_000_000);
const symbol = s => symbols.has(s);
const side = s => s === "buy" || s === "sell";
const table = (rows, max, ...columns) => Array.isArray(rows) && rows.length <= max && rows.every(row =>
  Array.isArray(row) && row.length === columns.length && columns.every((test, i) => test(row[i])));

// Do not accept a generic account object, a model's free text, a price or an ID.
// All percentages are signed integers in basis points. All dates are UTC seconds.
export function isPublic(data, now) {
  if (!data || Object.keys(data).sort().join(",") !== "asof,cash,curve,decisions,fills,gain,holdings,picks,start,state,v") return false;
  const { asof, start, holdings, picks, decisions, curve } = data;
  const sinceStart = n => int(n, start, asof);
  return data.v === 1 && int(asof, now - 120, now + 30) && int(start, 1, asof) &&
    ["open", "closed", "paused", "pending"].includes(data.state) && bps(data.gain) && weight(data.cash) &&
    table(curve, 128, sinceStart, bps) && curve.length > 0 &&
    curve[0][0] === start && curve[0][1] === 0 && curve.at(-1)[1] === data.gain &&
    curve.every(([time], i) => i === 0 || time > curve[i-1][0]) &&
    table(holdings, symbols.size, symbol, quantity, weight, bps) &&
    new Set(holdings.map(row => row[0])).size === holdings.length &&
    table(picks, 3, symbol, n => int(n, 0, 1000)) &&
    new Set(picks.map(row => row[0])).size === picks.length &&
    table(data.fills, 25, sinceStart, symbol, side, quantity) &&
    table(decisions, 12, sinceStart, x => side(x) || x === "hold", x => x === null || symbol(x),
      n => int(n, 0, 1000), x => reasons.has(x)) &&
    decisions.every(([, act, sym]) => (act === "hold") === (sym === null));
}

// A separate key, storage object and schema for the optional Advisor research.
// Only one summary per UTC day, with fixed categories and bounded numbers. No
// arbitrary stock names, prices, position-dependent actions, text or IDs.
const researchSymbols = new Set(["NVDA", "AAPL", "TSLA"]);
const events = new Set(["earnings", "guidance", "mna", "product", "contract", "regulatory", "legal",
  "management", "financing", "analyst", "macro", "market_move", "opinion", "other"]);
const score = n => int(n, 0, 100);
const ordered = rows => rows.every(([day], i) => !i || day < rows[i-1][0]);

export function isResearch(data, now) {
  if (!data || Object.keys(data).sort().join(",") !== "asof,stocks,v" ||
      data.v !== 1 || !int(data.asof, now - 120, now + 30)) return false;
  const end = data.asof - data.asof % 86400;
  const date = x => int(x, end - 29 * 86400, end) && x % 86400 === 0;
  const reports = rows => table(rows, 30, date, x => ["up", "down", "sideways", "volatile"].includes(x),
    score, score, x => ["A","B","C","D","E"].includes(x), score, n => int(n, 1, 1000), n => int(n, 1, 30),
    score, x => ["not_yet", "partly", "mostly", "unclear"].includes(x), score, score, score) &&
    rows.length > 0 && ordered(rows) && rows.every(r => r[10] + r[11] + r[12] === 100);
  const news = rows => table(rows, 30, date, n => int(n, 1, 100000), n => int(n, 0, 100000),
    x => x === null || events.has(x)) && ordered(rows) &&
    rows.every(([,total, tagged, label]) => tagged <= total && (tagged === 0) === (label === null));
  return table(data.stocks, 3, x => researchSymbols.has(x), reports, news) &&
    new Set(data.stocks.map(row => row[0])).size === data.stocks.length;
}

const reply = status => new Response(null, { status });
const decode = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
export default {
  async fetch(request, env) {
    const research = new URL(request.url).pathname.endsWith("/research");
    const verify = research ? env.VERIFY_RESEARCH : env.VERIFY_KEY;
    const read = request.method === "GET";
    if (!read) {
      if (request.method !== "PUT" || !verify) return reply(405);
      const length = Number(request.headers.get("content-length"));
      if (!int(length, 1, 16384)) return reply(413);
      try {
        const bytes = await request.arrayBuffer();
        const key = await crypto.subtle.importKey("raw", decode(verify), "Ed25519", false, ["verify"]);
        const signature = decode(request.headers.get("X-Demo-Signature") || "");
        if (bytes.byteLength !== length || !await crypto.subtle.verify("Ed25519", key, signature, bytes)) return reply(403);
        const value = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
        if (!(research ? isResearch : isPublic)(value, Math.floor(Date.now() / 1000))) return reply(422);
        request = new Request("https://store/", { method: "PUT", body: JSON.stringify(value) });
      } catch { return reply(400); }
    }
    return env.STORE.get(env.STORE.idFromName(research ? "research-v1" : "paper-v1")).fetch(request);
  },
};

export class DemoSnapshot {
  constructor(ctx) { this.ctx=ctx; this.storage = ctx.storage; }
  async fetch(request) {
    const { hostname } = new URL(request.url);
    if (hostname === "view") return storedView(this.ctx, request);
    if (hostname === "visits") return storedVisits(this.ctx, request);
    if (request.method === "GET") {
      const value = await this.storage.get("latest");
      // Expire even if the publisher can no longer send a withdrawal.
      if (value?.stocks && value.asof < Date.now() / 1000 - 900) return Response.json(null);
      return Response.json(value ?? null);
    }
    if (request.method !== "PUT") return reply(405);
    const value = await request.json();
    // Read and put under the Durable Object input gate. A delayed request can
    // never overwrite a newer reading or reset the inception date.
    const previous = await this.storage.get("latest");
    if (previous && (previous.asof >= value.asof || previous.start !== value.start)) return reply(409);
    await this.storage.put("latest", value);
    return reply(204);
  }
}
