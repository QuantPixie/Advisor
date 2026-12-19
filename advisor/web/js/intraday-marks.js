// Read-only historical benchmark, separate from the order simulators. A scheduled
// observation marks against its first quote. There is no dispatch or latency model.
import { dailyStats } from "./local-replay.js";

// SHA-256 of "intraday-mark-1". The server reserves this policy for research.
export const MARK_POLICY = "6a6fed47da2401734e0508404435a5942407694e1bba02af318783473e7eeddd";
const UNIT = 1e6;
const check = (ok) => { if (!ok) throw new Error("marks"); };
const integer = (n, min, max) => check(Number.isSafeInteger(n) && n >= min && n <= max);
const list = (v, length) => check(Array.isArray(v) && v.length === length);

function validateBook(q, duration) {
  if (q === null) return;
  list(q, 5);
  integer(q[0], 0, Math.min(30 * UNIT, duration * UNIT - 1));
  integer(q[1], 1, 1e12);
  integer(q[2], q[1] + 1, 1e12);
  integer(q[3], 1, 1e10);
  integer(q[4], 1, 1e10);
}

export function checkedMarks(raw, profile) {
  check(profile.policy === MARK_POLICY && raw.format === "intraday-mark-1" &&
    Object.keys(raw).length === 2 && profile.groups.length === 1);
  const { limit, shares } = profile.groups[0];
  const budget = Math.round(limit * UNIT);
  integer(budget, 1, profile.capital * UNIT);
  check(budget / UNIT === limit);
  integer(shares, 1, 1e6);
  list(raw.days, profile.days);
  let last = "", count = 0;
  const days = raw.days.map((day) => {
    list(day, 4);
    const [date, close, complete, events] = day;
    check(typeof date === "string" && /^20\d\d-\d\d-\d\d$/.test(date) && last < date &&
      new Date(date).toISOString().slice(0, 10) === date && typeof complete === "boolean");
    last = date;
    integer(close, 60, 23400);
    check(Array.isArray(events) && events.length <= 4096);
    const seen = new Set();
    let previous = -1;
    for (const row of events) {
      list(row, 5);
      const [symbol, at, end, buy, sale] = row;
      check(++count <= 50000 && typeof symbol === "string" && /^[A-Z][A-Z0-9.-]{0,15}$/.test(symbol) && !seen.has(symbol));
      seen.add(symbol);
      integer(at, Math.max(0, previous), close - 2);
      integer(end, at + 1, close - 1);
      previous = at;
      validateBook(buy, end - at);
      validateBook(sale, close - end);
    }
    return { date, close, complete, events };
  });
  check(count === profile.signals && days[0].date >= profile.start && last === profile.through);
  return { format: raw.format, days, budget, shares, capital: profile.capital };
}

function mark([symbol, at, end, entry, exit], budget, shares) {
  const row = { symbol, at, end, entry, exit, net: null, state: "missing" };
  if (!entry) return row;
  // Use the observed offer to set quantity before looking at exit depth or prices.
  const qty = Math.min(shares, Math.floor(budget / entry[2]));
  if (!qty) return { ...row, state: "budget", qty, net: 0 };
  if (entry[4] < qty || !exit || exit[3] < qty) return { ...row, qty };
  const buy = entry[2] / UNIT, sell = exit[1] / UNIT;
  const turnover = (buy + sell) * qty;
  const fees = Math.max(0.00002 * turnover, (Math.ceil(sell * qty * 0.00206) + Math.ceil(qty * 0.0195)) / 100);
  const slip = turnover / 1e4;
  return { ...row, qty, fees, slip, net: qty * (sell - buy) - fees - slip, state: "marked" };
}

export function markStudy(data, snapshot = null) {
  const { budget, shares, capital } = data;
  const sessions = snapshot?.spec.days.filter((d) => d.date >= snapshot.spec.start);
  const actual = snapshot?.report.days.filter((d) => d.date >= snapshot.spec.start);
  if (snapshot) check(snapshot.spec.capital === capital && sessions.length === data.days.length && actual.length === sessions.length);
  // Establish independence without relying on filled orders, skipped signals,
  // realized profits, or assumptions about the exact intraday release time.
  let bound = 0;
  for (const [i, d] of data.days.entries()) {
    let total = budget * d.events.length;
    if (sessions) {
      const day = sessions[i];
      check(day.date === d.date && actual[i].date === d.date && day.close === d.close);
      const names = new Set(d.events.map(([symbol]) => symbol));
      for (const s of day.signals) if (s.ready !== null) {
        if (names.has(s.symbol)) throw new Error("mark_symbol");
        total += s.budget;
      }
    }
    if (total > capital * UNIT) throw new Error("mark_capital");
    bound = Math.max(bound, total / UNIT);
  }
  const daily = data.days.map((d) => {
    const tickets = d.events.map((e) => mark(e, budget, shares));
    const complete = d.complete && tickets.every((r) => r.net != null);
    const net = complete ? tickets.reduce((v, r) => v + r.net, 0) : null;
    return { date: d.date, complete, tickets, net, fills: tickets.filter((r) => r.state === "marked").length };
  });
  const cases = [{ basis: "mark", daily, ...dailyStats(daily) }];
  if (actual) {
    const together = daily.map((d, i) => {
      const complete = d.complete && actual[i].complete;
      return { date: d.date, complete, net: complete ? d.net + actual[i].net : null, fills: d.fills + actual[i].fills };
    });
    cases.push({ basis: "snapshot_and_mark", daily: together, ...dailyStats(together) });
  }
  return { bound, cases };
}
