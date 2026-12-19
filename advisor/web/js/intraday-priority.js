// Fixed historical opportunities only. No order, watch or feed API, no re-pricing
// of the minute report. The comparison is never an input to a local file replay.
import { dailyStats, replay } from "./local-replay.js";

const UNIT = 1e6;
const requireEvidence = (ok) => { if (!ok) throw new Error("priority_evidence"); };

export function fixedReport(run, data) {
  const s = run.spec.strategy, c = run.context;
  return run.state === "complete" && !run.spec.parallel && run.spec.execution === "quotes" &&
    s.max_shares === 1 && !s.steps?.length && !s.news_minutes && s.signals?.length === 1 && !s.signals[0].until &&
    c.source === "alpaca" && c.policy?.version === "intraday-1" && c.fill_policy === "sized-exit-1" &&
    c.total > 0 && c.processed === c.total && !!c.digest &&
    run.spec.start === data.start && run.spec.end === data.days.at(-1).date;
}

// Match planned entries, never the timestamps of eventual fills. The minute
// engine waits 32 s for publication and observes the entry book at +2 s. Reject
// ambiguous clocks or multiple possible owners rather than guessing who was first.
function match(day, stored, strategy, capital) {
  const events = stored.context.events;
  requireEvidence(day.complete && stored.day === day.date && stored.context.omitted === 0 && events.length <= 1);
  const event = events[0];
  const signals = day.signals.filter((s) => s.ready !== null);
  let reserved = signals.reduce((sum, s) => sum + s.budget, 0);
  let overlap = null;
  if (event?.ticket) {
    const { signal, ticket } = event;
    requireEvidence(ticket.side === "buy" && ticket.shares === 1 && ticket.limit_price > 0 &&
      event.decision?.eligible === true && signal.minute === strategy.signals[0].minute &&
      strategy.symbols.includes(signal.symbol));
    reserved += Math.ceil(ticket.limit_price * UNIT);
    const peers = signals.filter((s) => s.symbol === signal.symbol);
    if (peers.length) {
      const peer = peers[0], first = peer.buys[0][0];
      const minute = signal.minute + strategy.delay;
      const earliest = Math.min(first, (minute * 60 + 2) * UNIT);
      requireEvidence(peers.length === 1 && Math.floor(first / (60 * UNIT)) === minute &&
        Math.max((signal.minute * 60 + 32) * UNIT, peer.ready) <= earliest);
      overlap = peer;
    }
  }
  // A conservative test, before looking at either outcome. Even reserving every
  // opportunity for the whole session fits. No alternative entry can be unlocked.
  if (reserved > capital * UNIT) throw new Error("priority_capital");
  return { day, stored, event, overlap };
}

export function priorityReplay(spec, run, records) {
  requireEvidence(fixedReport(run, spec));
  const days = spec.days.filter((d) => d.date >= spec.start);
  requireEvidence(days.length === run.context.total && records.length === days.length);
  const slots = days.map((d, i) => match(d, records[i], run.spec.strategy, spec.capital));
  const collisions = slots.filter((s) => s.overlap);
  if (!collisions.length) throw new Error("priority_disjoint");
  // Lock both rosters before reading fills. An unfilled winning ticket still
  // suppresses the other ticket. A missing day or unresolved exit invalidates
  // both comparisons, even when the affected strategy would have lost priority.
  const without = slots.map(({ day, overlap }) => overlap ?
    { ...day, signals: day.signals.filter((s) => s !== overlap) } : day);
  const all = replay({ ...spec, days });
  const partial = replay({ ...spec, days: without });
  requireEvidence(!all.total.missing && !partial.total.missing);
  for (const { stored, event: e } of slots) {
    const filled = e?.state === "closed";
    if (e?.ticket) {
      requireEvidence(e.entry_book && (filled || e.state === "miss") &&
        (!filled || (e.quantity === 1 && e.entry === e.signal.minute + run.spec.strategy.delay &&
          e.exit >= e.entry && Number.isFinite(e.pnl))));
    } else requireEvidence(!e || e.state === "price_tick");
    requireEvidence(stored.pnl === (filled ? e.pnl : 0));
  }
  function order(snapshotFirst, from) {
    const daily = from.days.map((d, i) => {
      const { event, overlap, stored } = slots[i];
      const keep = !snapshotFirst || !overlap;
      const fixed = keep && event?.state === "closed" ? 1 : 0;
      return { ...d, overlap: !!overlap, fixed, fromSnapshot: d.fills,
        net: d.net + (keep ? stored.pnl : 0), fills: d.fills + fixed };
    });
    // Neither engine knows the other one's exact intraminute release time.
    // Don't expose their peaks, win rates or other non-additive attributes.
    const { fills, net, sr, draw } = dailyStats(daily);
    const fixed = daily.reduce((sum, d) => sum + d.fixed, 0);
    return { snapshotFirst, fills, net, sr, draw, fixed, fromSnapshot: fills - fixed,
      daily: daily.map(({ date, net, fills, fixed, fromSnapshot, overlap }) => ({ date, net, fills, fixed, fromSnapshot, overlap })) };
  }
  return { count: collisions.length, orders: [order(true, all), order(false, partial)] };
}
