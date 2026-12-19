// Local-only execution replay. Inputs are snapshots, never code, saved orders or P&L.
// No imports from the app, no storage and no transport. Times and prices are integer
// microseconds since the regular open and millionths of a dollar, respectively.
export const MAX_FILE = 32 * 1024 * 1024;
const UNIT = 1e6;
const check = (ok) => { if (!ok) throw new Error("invalid_replay"); };
function fields(row, names) {
  const keys = names.split(" ");
  check(row && typeof row === "object" && !Array.isArray(row) &&
    Object.keys(row).length === keys.length && keys.every((k) => Object.hasOwn(row, k)));
}
function list(items, min, max = min) {
  check(Array.isArray(items) && items.length >= min && items.length <= max);
}
function integer(n, min, max) {
  check(Number.isSafeInteger(n) && n >= min && n <= max);
}
function date(d) {
  check(typeof d === "string" && /^20\d\d-\d\d-\d\d$/.test(d) &&
    Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0, 10) === d);
}
function quote(q, at) {
  // null means no timestamped observation. A bad update must not revive an older quote.
  if (q === null) return;
  list(q, 6);
  integer(q[0], 0, at - 1);
  integer(q[5], 0, 3);
  for (const p of [q[1], q[2]]) integer(p, 0, 1e12);
  for (const n of [q[3], q[4]]) integer(n, 0, 1e10);
  if (q[5]) check(q[1] > 0 && (q[5] === 3 ? q[1] === q[2] : q[1] < q[2]) && q[3] && q[4]);
}
function steps(rows, spec, idea, buy) {
  list(rows, 1, 1024);
  let t = -1;
  const tape = [];
  for (const row of rows) {
    // Decision, last visible quote, cumulative eligible volume up to the data
    // cutoff, maximum clip, buy limit, and [book, cumulative volume] per delay.
    list(row, 6);
    const [clock, pre, volume, cap, limit, arrivals] = row;
    integer(clock, Math.max(t + 1, idea.ready), idea.deadline - spec.delays[0] * UNIT);
    integer(volume, 0, 1e12);
    integer(cap, 0, 1e6);
    integer(limit, 0, buy ? idea.ceiling : 0);
    check(limit * (1 + spec.costs.slip / UNIT) <= idea.ceiling + 1e-6);
    quote(pre, clock);
    tape.push({ at: clock, book: pre, cutoff: clock - UNIT, after: false, volume });
    list(arrivals, spec.delays.length);
    let previous = volume;
    for (const [i, observation] of arrivals.entries()) {
      list(observation, 2);
      const at = clock + spec.delays[i] * UNIT;
      quote(observation[0], at);
      integer(observation[1], previous, 1e12);
      tape.push({ at, book: observation[0], cutoff: at, after: true, volume: observation[1] });
      previous = observation[1];
    }
    t = clock;
  }
  // A later decision can overlap an earlier arrival. Compare by the observation
  // clock, and by the separate (one second earlier) volume cutoff for decisions.
  const same = (a, b) => a === b || (a && b && a.every((x, i) => b[i] === x));
  let last = null, lastKnown = null;
  for (const item of tape.sort((a, b) => a.at - b.at)) {
    const q = item.book;
    if (last?.at === item.at) check(same(last.book, q));
    if (q && lastKnown) {
      check(q[0] >= lastKnown[0]);
      if (q[0] === lastKnown[0]) check(same(lastKnown, q));
    }
    if (q) lastKnown = q;
    last = item;
  }
  last = null;
  for (const item of tape.sort((a, b) => a.cutoff - b.cutoff || a.after - b.after)) {
    if (last) {
      check(item.volume >= last.volume);
      if (item.cutoff === last.cutoff && item.after === last.after) check(item.volume === last.volume);
    }
    last = item;
  }
}
function signal(s, spec, day) {
  check(typeof s?.symbol === "string" && /^[A-Z][A-Z0-9.-]{0,15}$/.test(s.symbol));
  check(typeof s.group === "string" && /^[A-Za-z0-9_-]{1,20}$/.test(s.group));
  integer(s.seen, -86400 * UNIT, day.close * UNIT - 1);
  if (s.ready === null) {
    fields(s, "symbol group seen ready");
    return;
  }
  fields(s, "symbol group seen ready trained budget baseline shares ceiling age spread floor trigger deadline buys sales");
  integer(s.ready, Math.max(0, s.seen), day.close * UNIT - 1);
  integer(s.deadline, s.ready + UNIT, day.close * UNIT - 1);
  integer(s.shares, 1, 1e6);
  for (const amount of [s.budget, s.baseline]) integer(amount, 0, 1e14);
  if (s.trained !== null) { date(s.trained); check(s.trained < day.date); }
  else check(s.budget === s.baseline);
  integer(s.ceiling, 1, 1e12);
  integer(s.age, 1, 300);
  integer(s.spread, 0, 1e4);
  integer(s.floor, 0, s.ceiling - 1);
  steps(s.buys, spec, s, true);
  steps(s.sales, spec, s, false);
  check(s.buys.at(-1)[0] + spec.delays.at(-1) * UNIT < s.sales[0][0]);
  if (s.trigger !== null) {
    integer(s.trigger, s.buys[0][0], s.sales[0][0]);
    check(s.floor > 0);
  }
}

export function parseReplay(text) {
  check(typeof text === "string" && text.length <= MAX_FILE);
  const spec = JSON.parse(text);
  const reserveAge = spec && Object.hasOwn(spec, "reserveAge");
  fields(spec, "format source capital start delays depth participation locked costs days" + (reserveAge ? " reserveAge" : ""));
  if (reserveAge) check(typeof spec.reserveAge === "boolean");
  check(typeof spec.locked === "boolean");
  check(spec.format === "intraday-local-1" && ["demo", "history", "observation"].includes(spec.source));
  date(spec.start);
  integer(spec.capital, 1, 1e8);
  integer(spec.depth, 1, 100);
  integer(spec.participation, 1, 100);
  list(spec.delays, 1, 8);
  spec.delays.forEach((n, i) => integer(n, i ? spec.delays[i - 1] + 1 : 1, 30));
  fields(spec.costs, "slip fee sellPpb shareMicros stopMicros");
  for (const k of ["slip", "fee", "shareMicros", "stopMicros"]) integer(spec.costs[k], 0, 1e6);
  integer(spec.costs.sellPpb, 0, 1e7);
  list(spec.days, 1, 5000);
  let last = "", count = 0;
  for (const day of spec.days) {
    fields(day, "date close complete signals");
    date(day.date);
    check(last < day.date && typeof day.complete === "boolean");
    integer(day.close, 60, 23400);
    list(day.signals, 0, 4096);
    const seen = new Set();
    for (const s of day.signals) {
      check(++count <= 50000);
      signal(s, spec, day);
      const key = s.symbol + "/" + (s.ready === null ? s.seen : s.buys[0][0]);
      check(!seen.has(key));
      seen.add(key);
    }
    last = day.date;
  }
  check(spec.days[0].date <= spec.start && spec.start <= last);
  return spec;
}

export function initialLimits(spec) {
  return { capital: spec.capital, delay: spec.delays[0], extra: 0, depth: spec.depth,
    participation: spec.participation, single: false, model: true, locked: spec.locked, reserveAge: spec.reserveAge ?? false, pause: "" };
}

function resolve(s, budget, spec, limits) {
  const ix = spec.delays.indexOf(limits.delay), delay = limits.delay * UNIT;
  // A decision can reserve the full delay so that a quote that never refreshes is still timely.
  const maxAge = s.age * UNIT - (limits.reserveAge ? delay : 0);
  const costs = spec.costs, slip = costs.slip / UNIT, fee = costs.fee / UNIT;
  const target = Math.min(s.shares, Math.floor(budget / s.ceiling));
  const clips = [];
  let held = 0, count = 0, paid = 0, received = 0, fees = 0, slippage = 0;
  let resolved = s.buys[0][0], reference = null;
  function result(state, incomplete = false) {
    const turnover = paid + received, extra = limits.extra * turnover / 1e4;
    return { state, incomplete, clips, resolved, count, held, paid, received, fees, slippage, extra,
      net: incomplete ? null : received - paid - fees - slippage - extra };
  }
  if (!target) return result("budget");
  for (const buy of [true, false]) {
    let lastReceipt = -1, filled = null;
    const rows = buy ? s.buys : s.sales, col = buy ? 2 : 1;
    for (const [index, row] of rows.entries()) {
      const [t, pre, volume, cap, limit, arrivals] = row;
      const receipt = t + delay;
      if (receipt > s.deadline) break;
      if (lastReceipt >= t) continue;
      const first = buy && index === 0;
      if (!pre?.[5] || pre[5] === 3 || t - pre[0] > maxAge || pre[0] <= lastReceipt) {
        if (first) return result("book");
        continue;
      }
      if (!buy && reference === null) reference = pre[1];
      if (buy && pre[1] <= s.floor) {
        if (first) return result("floor");
        break;
      }
      if (buy && (pre[2] / pre[1] - 1) * 1e4 > s.spread + 1e-7) {
        if (first) return result("spread");
        continue;
      }
      if (buy && pre[2] > limit) {
        if (first) return result("limit");
        continue;
      }
      const replenished = filled ? Math.max(0, volume - filled.volume) : null;
      const qty = Math.min(buy ? target - held : held, cap, Math.floor(pre[col + 2] * limits.depth / 100),
        filled ? Math.floor(replenished * limits.participation / 100) : Infinity);
      if (!qty) {
        if (first) return result("depth");
        continue;
      }
      // No information from arrivals enters the size or limit above this line.
      const [book, cumulative] = arrivals[ix];
      const clip = { buy, decision: t, receipt, qty, limit, pre, book, replenished, state: "unknown" };
      clips.push(clip);
      lastReceipt = resolved = receipt;
      if (!book?.[5] || (!limits.locked && book[5] === 3) || receipt - book[0] > maxAge + delay)
        return result("unknown", true);
      if (buy && book[2] > limit) {
        clip.state = "miss";
        if (first) return result("miss");
        continue;
      }
      if (qty > book[col + 2] * limits.depth / 100) {
        clip.state = "excess";
        return result("excess", true);
      }
      if (buy && (book[1] <= s.floor || (s.trigger !== null && receipt >= s.trigger)))
        return result("unknown", true);
      const stop = !buy && s.trigger !== null;
      const px = buy ? Math.max(pre[2], book[2]) : Math.min(reference, pre[1], book[1], stop ? s.floor : Infinity);
      const amount = qty * px / UNIT;
      const impact = qty * Math.max(px * slip, stop ? costs.stopMicros : 0) / UNIT;
      if (buy) check(amount + impact <= qty * s.ceiling / UNIT + 1e-7);
      const regulatory = buy ? 0 : (Math.ceil(amount * (1 - slip) * costs.sellPpb / 1e7)
        + Math.ceil(qty * costs.shareMicros / 1e4)) / 100;
      const charge = Math.max(amount * fee, regulatory);
      Object.assign(clip, { state: "filled", px, fees: charge, slip: impact, legacy: pre[5] === 2 || book[5] === 2 });
      filled = { volume: cumulative };
      fees += charge;
      slippage += impact;
      if (buy) { held += qty; count += qty; paid += amount; }
      else { held -= qty; received += amount; }
      if (held === (buy ? target : 0)) break;
    }
    if (buy && !held) return result("miss");
  }
  return held ? result("open", true) : result(s.trigger === null ? "timed" : "stop");
}

// Calculate the cost basis from filled slices only, after all decisions. A sale
// releases its share of the average purchase cost, never its proceeds. At the
// same timestamp count buys before sells. Exclude fees and slippage here.
function investedPeak(rows) {
  const changes = new Map();
  for (const row of rows) {
    let shares = 0, basis = 0;
    for (const c of row.clips) if (c.state === "filled") {
      const delta = c.buy ? c.qty * c.px / UNIT : -basis * c.qty / shares;
      shares += c.buy ? c.qty : -c.qty;
      basis += delta;
      const tick = c.receipt * 2 + Number(!c.buy);
      changes.set(tick, (changes.get(tick) || 0) + delta);
    }
  }
  let held = 0, peak = 0;
  for (const tick of [...changes.keys()].sort((a, b) => a - b)) {
    held += changes.get(tick);
    peak = Math.max(peak, held);
  }
  return peak;
}

function session(day, spec, limits, review = null) {
  const rows = [];
  let pending = [], net = 0, peak = 0, complete = day.complete, fills = 0;
  const start = (x) => x.ready === null ? x.seen : x.buys[0][0];
  const sequence = day.signals.slice().sort((a, b) => start(a) - start(b) ||
    (a.symbol < b.symbol ? -1 : a.symbol > b.symbol ? 1 : 0));
  for (const idea of sequence) {
    const at = start(idea), budget = limits.model ? idea.budget : idea.baseline;
    const row = { idea, at, budget, clips: [], net: 0 };
    rows.push(row);
    if (idea.ready === null) { row.state = "late"; continue; }
    if (review && idea.group === limits.pause) {
      if (review.net == null) {
        row.state = "uncertain"; row.net = null; complete = false;
        continue;
      }
      if (review.net <= 0) { row.state = "paused"; continue; }
    }
    pending = pending.filter((v) => v.until >= at);
    const reserved = pending.reduce((sum, v) => sum + v.budget, 0);
    const blocked = (open, used) => open.some((r) => r.symbol === idea.symbol) ? "symbol" :
      limits.single && open.length ? "single" : used + budget > limits.capital * UNIT ? "capital" : null;
    const conflict = blocked(pending, reserved);
    if (conflict) {
      row.state = "cash";
      row.conflict = conflict;
      // A local counterfactual at this decision, keeping the group's own earlier
      // commitments. It does not predict a fill or change the independent run.
      const own = pending.filter((v) => v.group === idea.group);
      row.crossGroup = !blocked(own, own.reduce((sum, v) => sum + v.budget, 0));
      continue;
    }
    const r = resolve(idea, budget, spec, limits);
    Object.assign(row, r);
    if (r.incomplete) complete = false;
    else { net += r.net; if (r.count) fills++; }
    if (r.incomplete || r.resolved > at) {
      pending.push({ symbol: idea.symbol, group: idea.group, budget, until: r.incomplete ? day.close * UNIT : r.resolved });
      peak = Math.max(peak, (reserved + budget) / UNIT);
    }
  }
  const conflicts = { symbol: 0, single: 0, capital: 0 };
  for (const r of rows) if (r.conflict) conflicts[r.conflict]++;
  return { date: day.date, complete, fills, rows, net: complete ? net : null, peak, review, conflicts,
    crossGroup: rows.filter((r) => r.crossGroup).length,
    invested: complete ? investedPeak(rows) : null, wins: rows.filter((r) => r.net > 0).length };
}

// The shadow account receives only this group's signals. It keeps measuring
// missed opportunities during a pause. A decision never sees today's result.
function withReview(spec, limits) {
  const days = [], shadow = [];
  for (const day of spec.days) {
    let review = null;
    if (shadow.length === 252) {
      const net = shadow.some((x) => x == null) ? null : shadow.reduce((s, x) => s + x, 0);
      review = { net, group: limits.pause };
      shadow.shift();
    }
    days.push(session(day, spec, limits, review));
    const signals = day.signals.filter((s) => s.group === limits.pause);
    shadow.push(session({ ...day, signals }, spec, limits).net);
  }
  return days;
}

// Only complete, aligned sessions can support whole-period statistics.
export function dailyStats(days) {
  let mean = 0, squares = 0, net = 0, high = 0, draw = 0, fills = 0, active = 0, missing = 0;
  for (const [i, d] of days.entries()) {
    fills += d.fills;
    if (!d.complete) { missing++; continue; }
    if (d.net !== 0) active++;
    const diff = d.net - mean;
    mean += diff / (i + 1);
    squares += diff * (d.net - mean);
    net += d.net; high = Math.max(high, net); draw = Math.max(draw, high - net);
  }
  const sr = squares > 0 && days.length > 1 ? mean * Math.sqrt(252 * (days.length - 1) / squares) : null;
  return { days: days.length, fills, active, missing, net: missing ? null : net, sr: missing ? null : sr, draw: missing ? null : draw };
}

function summary(days, capital) {
  const stats = dailyStats(days);
  const conflicts = { symbol: 0, single: 0, capital: 0 };
  let crossGroup = 0, invested = 0, peak = 0, wins = 0;
  for (const d of days) {
    for (const k of Object.keys(conflicts)) conflicts[k] += d.conflicts[k];
    crossGroup += d.crossGroup;
    peak = Math.max(peak, d.peak);
    if (!d.complete) continue;
    invested = Math.max(invested, d.invested);
    wins += d.wins;
  }
  return { ...stats, from: days[0].date, to: days.at(-1).date, conflicts, peak, crossGroup,
    rate: stats.missing ? null : stats.net / capital, invested: stats.missing ? null : invested, wins: stats.missing ? null : wins };
}

function rolling(days) {
  if (days.length < 252 || days.some((day) => !day.complete)) return null;
  let lowest = null, count = 0;
  for (let end = 252; end <= days.length; end++) {
    // Welford's method, as in the headline figure, including all idle days.
    let mean = 0, squares = 0;
    for (let i = end - 252; i < end; i++) {
      const delta = days[i].net - mean;
      mean += delta / (i - end + 253);
      squares += delta * (days[i].net - mean);
    }
    if (squares <= 0) continue;
    count++;
    const sr = mean * Math.sqrt(252 * 251 / squares);
    if (!lowest || sr < lowest.sr) lowest = { from: days[end - 252].date, to: days[end - 1].date, sr };
  }
  return { count, total: days.length - 251, lowest };
}

export function replay(spec, limits = initialLimits(spec)) {
  integer(limits.capital, 1, 1e8);
  integer(limits.extra, 0, 100);
  integer(limits.depth, 1, spec.depth);
  integer(limits.participation, 1, spec.participation);
  check(spec.delays.includes(limits.delay) && typeof limits.single === "boolean" && typeof limits.model === "boolean");
  check(typeof limits.reserveAge === "boolean");
  check(typeof limits.locked === "boolean" && (!limits.locked || spec.locked));
  check(limits.pause === "" || spec.days.some((d) => d.signals.some((s) => s.group === limits.pause)));
  const days = limits.pause ? withReview(spec, limits) : spec.days.map((day) => session(day, spec, limits));
  const window = days.filter((d) => d.date >= spec.start);
  const annual = (rows, key) => {
    const byYear = new Map();
    for (const day of rows) {
      const year = key(day.date);
      if (!byYear.has(year)) byYear.set(year, []);
      byYear.get(year).push(day);
    }
    return Array.from(byYear.values(), (v) => summary(v, limits.capital));
  };
  const anniversaries = annual(window, (d) => +d.slice(0, 4) - Number(d.slice(5) < spec.start.slice(5)));
  const calendar = annual(days, (d) => d.slice(0, 4));
  return { days, calendar, anniversaries, total: summary(window, limits.capital), rolling: rolling(window) };
}

// An independent run per comparison, never a sum of completed P&Ls. Keep idle
// sessions and the warm-up before start (used by the optional trailing pause).
export function compareReplay(data, options) {
  const { groups, separate, compare, start, end, history, ...changes } = options;
  const main = { ...initialLimits(data), ...changes };
  check(data.start <= start && start <= end && end <= data.days.at(-1).date);
  check(groups.length && groups.length <= 16 && groups.length === new Set(groups).size && compare.length <= 8);
  const days = data.days.filter((d) => d.date <= end);
  check(days.some((d) => d.date >= start));
  const seen = new Set(data.days.flatMap((d) => d.signals.map((r) => r.group)));
  check(groups.every((g) => seen.has(g)));
  const results = [];
  const add = (selected, limits) => {
    const spec = { ...data, start, days: days.map((d) => ({ ...d,
      signals: d.signals.filter((s) => selected.includes(s.group)) })) };
    // An unavailable observation invalidates only the scenario that requested it.
    // Keep its place and assumptions in the comparison. Never round to a nearby
    // delay or reduce a requested depth to the evidence that happens to exist.
    const unavailable = !data.delays.includes(limits.delay) ? "delay"
      : limits.locked && !data.locked ? "locked"
      : limits.depth > data.depth ? "depth"
      : limits.participation > data.participation ? "participation"
      : null;
    const report = unavailable ? null : replay(spec, limits);
    results.push({ groups: selected, limits, report, spec, unavailable });
  };
  add(groups, main);
  if (separate && groups.length > 1) for (const group of groups) {
    add([group], { ...main, pause: main.pause === group ? group : "" });
  }
  for (const variant of compare) add(groups, { ...main, ...variant });
  return results;
}
