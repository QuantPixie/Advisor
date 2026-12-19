// Private Durable Object. It stores just one public snapshot. There is no path to
// the operator, a broker, a model, or a dashboard from the Worker.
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

const reply = status => new Response(null, { status });
const decode = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
export default {
  async fetch(request, env) {
    const read = request.method === "GET";
    if (!read) {
      if (request.method !== "PUT" || !env.VERIFY_KEY) return reply(405);
      const length = Number(request.headers.get("content-length"));
      if (!int(length, 1, 16384)) return reply(413);
      try {
        const bytes = await request.arrayBuffer();
        const key = await crypto.subtle.importKey("raw", decode(env.VERIFY_KEY), "Ed25519", false, ["verify"]);
        const signature = decode(request.headers.get("X-Demo-Signature") || "");
        if (bytes.byteLength !== length || !await crypto.subtle.verify("Ed25519", key, signature, bytes)) return reply(403);
        const value = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
        if (!isPublic(value, Math.floor(Date.now() / 1000))) return reply(422);
        request = new Request("https://store/", { method: "PUT", body: JSON.stringify(value) });
      } catch { return reply(400); }
    }
    return env.STORE.get(env.STORE.idFromName("paper-v1")).fetch(request);
  },
};

export class DemoSnapshot {
  constructor(ctx) { this.storage = ctx.storage; }
  async fetch(request) {
    if (request.method === "GET") {
      return Response.json((await this.storage.get("latest")) ?? null);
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
