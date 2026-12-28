// Each displayed report is one observation. Filters change the list, never the denominator.
// The other ways of counting in `methods` stand beside that record and never replace it.
export const periods = [5, 20, 60];
export const cohort = row => row.confirmed === null ? "history" : "forward";
export const initial = record => record.absent.forward.total || record.rows.some(row => cohort(row) === "forward") ? "forward" : "history";
const sideOf = row => ({ buy: 1, accumulate: 1, hold: 0, watch: 0, reduce: -1, avoid: -1 })[row.stance];

export function outcome(row, period) {
  if (row.confirmed === 0) return { row, state: "unconfirmed" };
  const window = row.windows[periods.indexOf(period)];
  if (!window) return { row, state: "pending" };
  const [start, end, stock, spy, gap] = window;
  const reading = { row, start, end, stock, spy };
  if (stock == null || spy == null || gap) {
    const state = stock == null && spy == null ? "missing" : stock == null ? "stock" : spy == null ? "spy" : "gap";
    return { ...reading, state };
  }
  const side = sideOf(row);
  const excess = stock - spy;
  const state = excess < 0 ? "behind" : excess > 0 ? "ahead" : "tie";
  return { ...reading, state, excess, correct: side && excess ? side * excess > 0 : null };
}

export function summarize(record, basis, period, symbol = "") {
  const all = record.rows.filter(row => cohort(row) === basis && (!symbol || row.symbol === symbol))
    .map(row => outcome(row, period)).sort((a, b) => b.row.written - a.row.written || b.row.id - a.row.id);
  const matched = all.filter(r => r.excess != null);
  const groups = [1,0,-1].map(side => {
    const items = matched.filter(r => sideOf(r.row) === side);
    return { count: items.length, mean: items.length ? items.reduce((sum,r) => sum + r.excess, 0) / items.length : null };
  });
  const sets = {
    all,
    ahead: all.filter(r => r.state === "ahead"),
    behind: all.filter(r => r.state === "behind"),
    tie: all.filter(r => r.state === "tie"),
    pending: all.filter(r => r.state === "pending" || r.state === "unconfirmed"),
    missing: all.filter(r => ["stock", "spy", "gap", "missing"].includes(r.state)),
    wrong: all.filter(r => r.correct === false),
    // Trailing SPY splits into these three. A wrong call on a stock that beat SPY is the fourth.
    neutral: all.filter(r => r.state === "behind" && sideOf(r.row) === 0),
    defended: all.filter(r => r.state === "behind" && r.correct === true),
    behindWrong: all.filter(r => r.state === "behind" && r.correct === false),
    aheadWrong: all.filter(r => r.state === "ahead" && r.correct === false),
  };
  let runs = 0;
  const previous = new Map();
  for (const { row } of all) {
    if (previous.get(row.symbol) !== sideOf(row)) runs++;
    previous.set(row.symbol, sideOf(row));
  }
  return { sets, matched: matched.length, groups, runs, judged: matched.filter(r => r.correct != null).length,
    methods: methods(all, matched) };
}

// The first confirmed publication, or the time of writing where tracking had not begun.
const timeOf = row => row.confirmed > 0 ? row.confirmed : row.written;
const grouped = (items, key) => {
  const found = new Map();
  for (const item of items) found.set(key(item), [...(found.get(key(item)) ?? []), item]);
  return [...found.values()];
};
// Reports of one stock in time order, those of the same moment together. A moment whose reports
// disagree has no side: which of them came last is not known.
const moments = items => grouped(items, r => [timeOf(r.row), r.row.written].join())
  .sort((a, b) => timeOf(a[0].row) - timeOf(b[0].row) || a[0].row.written - b[0].row.written)
  .map(same => {
    const sides = new Set(same.map(r => sideOf(r.row)));
    return { side: sides.size === 1 ? [...sides][0] : null, item: same.reduce((a, b) => b.row.id > a.row.id ? b : a) };
  });

const counted = (key, items, extra = {}) => {
  const paired = items.filter(r => r.excess != null);
  const judged = paired.filter(r => r.correct != null);
  return { key, units: paired.length, behind: paired.filter(r => r.state === "behind").length,
    judged: judged.length, correct: judged.filter(r => r.correct).length,
    unclear: 0, waiting: 0, ids: new Set(items.map(r => r.row.id)), ...extra };
};

/**
 * The same reports counted five ways. `units` is what one vote stands for (a report, a window or a
 * run), `behind` how many of them trailed SPY, `correct` of `judged` the direction read off the
 * stance. `ids` are the reports to check the count against, `share` the vote of each in its window.
 */
function methods(all, matched) {
  const windows = grouped(matched, r => [r.row.symbol, r.start, r.end].join());
  const share = new Map();
  let correct = 0, judged = 0;
  for (const items of windows) {
    for (const r of items) share.set(r.row.id, items.length);
    const calls = items.filter(r => r.correct != null);
    if (!calls.length) continue;
    judged++;
    correct += calls.filter(r => r.correct).length / calls.length;
  }
  const pick = (key, at) => {
    const found = windows.map(items => moments(items).filter(m => m.side !== 0).at(at)).filter(Boolean);
    return counted(key, found.filter(m => m.side).map(m => m.item), { unclear: found.filter(m => !m.side).length });
  };
  // A report whose publication is unconfirmed has no known place in the order. A neutral or
  // unclear moment ends a run. A run whose first report is pending is never scored by a later one.
  const heads = [];
  let unclear = 0;
  for (const items of grouped(all.filter(r => r.state !== "unconfirmed"), r => r.row.symbol)) {
    let previous = 0;
    for (const { side, item } of moments(items)) {
      if (side === null) unclear++;
      else if (side && side !== previous) heads.push(item);
      previous = side;
    }
  }
  return [
    counted("each", all),
    counted("equal", matched, { units: windows.length, behind: windows.filter(([r]) => r.state === "behind").length,
      judged, correct, share }),
    pick("last", -1),
    pick("first", 0),
    counted("runs", heads, { unclear, waiting: heads.filter(r => r.excess == null).length }),
  ];
}
