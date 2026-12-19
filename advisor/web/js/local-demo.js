// Fictional signals, with overlapping reservations, a second clip, one gap and an idle session.
// Every field in the example is an input. All results, including the misses, are computed.
export function localExample() {
  function proposal(symbol, offset, cents, late = false) {
    const at = 600 + offset;
    const tick = (t, bid, ask) => [(t - 0.2) * 1e6, bid * 10000, ask * 10000, 400, 300, 1];
    function step(t, price, buy) {
      const book = tick(t, price, price + 1);
      const after = [1, 2, 3].map((d) => {
        const move = buy ? d - 1 : 1 - d;
        return [tick(t + d, price + move, price + move + 1), (t + d) * 90];
      });
      return [t * 1e6, book, (t - 1) * 90, 6, buy ? 25040000 : 0, after];
    }
    const head = { symbol, group: "Demo", seen: (at - 15) * 1e6, ready: late ? null : at * 1e6 };
    if (late) return head;
    return { ...head, budget: 300e6, baseline: 200e6, trained: "2024-01-05", shares: 12,
      ceiling: 25050000, age: 5, spread: 25, floor: 0, trigger: null, deadline: (at + 600) * 1e6,
      buys: [step(at, 2500, true), step(at + 20, 2501, true)],
      sales: [step(at + 560, cents, false), step(at + 570, cents - 1, false)] };
  }
  return {
    format: "intraday-local-1", source: "demo", capital: 1000, start: "2024-01-08", delays: [1, 2, 3],
    depth: 10, participation: 10, locked: false, reserveAge: true,
    costs: { slip: 100, fee: 30, sellPpb: 10000, shareMicros: 100, stopMicros: 0 },
    days: [
      { date: "2024-01-08", close: 23400, complete: true, signals: [proposal("EXA", 0, 2521), proposal("EXB", 6, 2495)] },
      { date: "2024-01-09", close: 23400, complete: true, signals: [] },
      { date: "2024-01-10", close: 23400, complete: true, signals: [proposal("EXA", 72, 2496), proposal("EXC", 130, 0, true)] },
    ],
  };
}
