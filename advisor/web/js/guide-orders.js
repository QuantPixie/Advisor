// Imported only by the isolated walkthrough. These are page-local decisions, never trading
// permissions. A lesson has no broker client, time feed, account, fill, or order submission route.
import { t } from "./i18n.js";

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

const refuse = () => { throw new ApiError(409, t("这一步已经变化，请重新核对。")); };
const money = (n) => n.toFixed(2);
const whole = n => Number.isSafeInteger(n) && n > 0;
const positivePrice = n => Number.isFinite(n) && n > 0 && n === Number(money(n));
const reviewMs = 180000; // trading.CONFIRM_SECONDS
const days = 14; // trading.standing_days default

// The lesson uses regular-session price lines and no extended-hours feed. The defaults
// are analytics.plan.advance with Planner.view's removal of extended_pct without pushes.
function checkTicket(line, ticket, immediate) {
  if (!line || !ticket || ticket.side !== "buy" || !whole(ticket.shares)
      || !["market", "limit"].includes(ticket.type)
      || !(immediate ? ["gtc_ext", "gtc", "day"] : ["gtc", "day"]).includes(ticket.time_in_force)
      || ticket.extended_pct != null || ticket.stop_price != null || ticket.take_profit != null
      || (ticket.type === "limit" && !positivePrice(ticket.limit_price))) {
    throw new ApiError(400, t("请核对订单类型、整股数量、价格和有效期。"));
  }
  if (ticket.stop_loss != null && (!positivePrice(ticket.stop_loss)
      || ticket.stop_loss >= (ticket.limit_price ?? line.price))) {
    throw new ApiError(400, t("止损价应低于入场价。"));
  }
  const size = t`买入 ${ticket.shares} 股`;
  const price = ticket.type === "limit" ? t`限价 ${money(ticket.limit_price)}` : t("市价");
  const stop = ticket.stop_loss != null && t`止损 ${money(ticket.stop_loss)}`;
  const term = ticket.time_in_force === "gtc" ? t("撤销前有效") : ticket.time_in_force === "day"
    ? t("当日有效") : t("撤销前有效，含盘前盘后");
  return {
    step: line.id, condition: t`常规交易时段内价格跌到 ${money(line.price)}（盘中触及）时`,
    summary: [size, price, stop, term].filter(Boolean).join(" "),
    notional: ticket.type === "limit" ? ticket.shares * ticket.limit_price : null,
    ticket: { ...ticket }, cautions: [],
  };
}

export function practiceOrders({ planId, prices, asOf, direct, active, sizing }) {
  let revision = 0, sequence = 0, target = sizing ? 0 : prices.length, multiplier = 1, lots = 0;
  let allocations = prices.map(() => 1);
  const lines = prices.map((price, i) => ({
    id: "b" + (i + 1), price, n: i + 1, kind: "buy", how: "rest", weight_pct: 100 / prices.length,
    status: "waiting", standing: [],
  }));
  const previews = new Map();
  const changed = () => { ++revision; previews.clear(); };
  const records = () => lines.flatMap(line => line.standing);
  const armed = line => line.standing.some(row => row.status === "armed");
  const available = line => active() && line.status === "waiting" && !armed(line) && allocations[line.n - 1] > 0;
  const find = id => lines.find(line => line.id === id);
  const validUntil = new Date(Date.parse(asOf) + days * 86400000).toISOString();

  function entry(line) {
    const shares = allocations[line.n - 1], limit_price = line.price;
    const draft = { type: "limit", side: "buy", limit_price, shares };
    const why = line.n === 1 ? t`${money(limit_price)} 美元是 2025 年 5 月 28 日财报当天的收盘价。`
      : t`${money(limit_price)} 美元是 2025 年 5 月 30 日的最低价。`;
    return {
      ...line, why, shares, value: shares * limit_price, standing: line.standing.map(row => ({ ...row })),
      early: null, advance: shares ? { ...draft, time_in_force: "gtc" } : null,
      order: shares ? { ...draft, time_in_force: "gtc_ext", stop_price: null, stop_loss: null, take_profit: null,
        warnings: [], basis: [why] } : null,
    };
  }
  const entries = () => active() ? lines.map(entry) : [];
  function planFields() {
    const reserved = lines.filter(armed);
    return {
      entries: entries(), targets: [], sells: [], stop: null, total_shares: allocations.reduce((a, b) => a + b, 0),
      budget: { multiplier, lots, target_shares: target, held_shares: 0,
        ...(sizing && { base_buy_shares: 1, deploying: allocations[0] * prices[0],
          lot: { lots: 1, buy_shares: 100, value: 100 * prices[0] } }) },
      reserved_steps: reserved.map(line => line.id),
      reserved_shares: reserved.reduce((sum, line) => sum + line.standing.find(row => row.status === "armed").ticket.shares, 0),
    };
  }
  function preview(kind, items) {
    const now = Date.now();
    for (const [key, check] of previews) if (now >= check.until || check.kind === kind) previews.delete(key);
    const batch = kind === "batch";
    if (!items.length || new Set(items.map(item => item.step)).size !== items.length || (direct !== (kind === "direct"))) refuse();
    const parts = items.map(item => {
      const line = find(item.step);
      if (!line || !available(line)) refuse();
      const checked = checkTicket(line, item.ticket, direct);
      return { ...checked, label: item.label, valid_until: validUntil };
    });
    const confirmation = "practice-" + (++sequence);
    previews.set(confirmation, { kind, revision, parts, until: now + reviewMs });
    const token = { confirmation, expires_in: reviewMs / 1000 };
    return batch ? { ...token, orders: parts, refused: [], cautions: { shares: [], options: [] },
      buying: parts.reduce((n, part) => n + (part.notional || 0), 0) } : { ...token, ...parts[0] };
  }
  function consume(kind, body) {
    const prepared = previews.get(body?.confirmation);
    if (!prepared || body.confirmed !== true || prepared.kind !== kind || prepared.revision !== revision
        || Date.now() >= prepared.until || prepared.parts.some(part => !available(find(part.step)))) refuse();
    changed();
    return prepared.parts;
  }
  function save(kind, body) {
    const parts = consume(kind, body);
    const rows = parts.map(part => {
      const row = { id: ++sequence, step_id: part.step, branch: "due", status: "armed",
        condition: part.condition, summary: part.summary, expires_at: part.valid_until, ticket: part.ticket };
      find(part.step).standing.unshift(row);
      return { status: row.status };
    });
    return kind === "batch" ? { orders: rows } : rows[0];
  }
  async function post(path, body) {
    if (!active()) refuse();
    if (path === "/standing") return save("one", body);
    if (path === "/plan/standing") return save("batch", body);
    if (path === "/orders/confirmation" && direct) return preview("direct", [{ step: lines[0].id, ticket: body }]);
    if (body?.advisory_id !== planId) refuse();
    if (path === "/standing/confirmation" && body.branch === "due") return preview("one", [body]);
    if (path === "/plan/standing/confirmation" && Array.isArray(body.items)) return preview("batch", body.items);
    if (path === "/plan/multiplier") {
      if (lines.some(line => !available(line))) refuse();
      if (sizing) {
        // The single tranche has no holdings, pending buys or fills. Its stated 1× exercise
        // budget is one earnings-day share, never an inferred account value. As in plan.sized,
        // multiply dollars before rounding to shares. A lot replaces the multiple entirely.
        if (body.target_shares !== 0 || !(body.lots === 0 && [1, 2].includes(body.multiplier)
            || body.lots === 1 && body.multiplier === 1)) refuse();
        const budget = prices[0];
        multiplier = body.multiplier;
        lots = body.lots;
        allocations = [lots ? 100 : Math.floor(budget * multiplier / prices[0])];
        changed();
        return;
      }
      if (!whole(body.target_shares) || body.multiplier !== 1 || body.lots !== 0) refuse();
      const rev = revision;
      const { sharePreview } = await import("./allocation.js");
      const result = sharePreview(planFields(), body.target_shares);
      if (!result || rev !== revision) refuse();
      allocations = result.counts;
      target = body.target_shares;
      changed();
      return;
    }
    const step = find(path.match(/^\/plan\/steps\/(b\d+)$/)?.[1]);
    if (!step || !(body.status === "skipped" && step.status === "waiting" || body.status === "waiting" && step.status === "skipped")) refuse();
    const voided = step.standing.filter(row => row.status === "armed");
    for (const row of voided) row.status = "void";
    step.status = body.status;
    changed();
    return { voided: voided.length };
  }
  async function revoke(path) {
    const id = path.match(/^\/stocks\/NVDA\/standing\/(\d+)$/)?.[1];
    const row = records().find(item => String(item.id) === id);
    if (!row || row.status !== "armed") refuse();
    row.status = "revoked";
    changed();
  }
  return {
    entries, planFields, post, revoke, available,
    get target() { return target; },
    get multiplier() { return multiplier; },
    get lots() { return lots; },
    get armed() { return records().filter(row => row.status === "armed"); },
    get revoked() { return records().filter(row => row.status === "revoked").length; },
    // End at the reader's click. No order endpoint, broker response or change to the plan.
    acknowledge(confirmation) {
      consume("direct", { confirmation, confirmed: true });
      window.dispatchEvent(new Event("qp:guide-checked"));
    },
  };
}
