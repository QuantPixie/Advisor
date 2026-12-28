// Each displayed report is one observation. Filters change the list, never the denominator.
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
  let runs = 0;
  const previous = new Map();
  for (const {row} of all) {
    const side = sideOf(row);
    if (previous.get(row.symbol) !== side) runs++;
    previous.set(row.symbol, side);
  }
  const sets = {
    all,
    ahead: all.filter(r => r.state === "ahead"),
    behind: all.filter(r => r.state === "behind"),
    tie: all.filter(r => r.state === "tie"),
    pending: all.filter(r => r.state === "pending" || r.state === "unconfirmed"),
    missing: all.filter(r => ["stock", "spy", "gap", "missing"].includes(r.state)),
    wrong: all.filter(r => r.correct === false),
  };
  return { sets, matched: matched.length, groups, runs, judged: matched.filter(r => r.correct != null).length };
}
