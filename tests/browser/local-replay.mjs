// Run with Playwright installed locally. All data is synthetic.
// The numerical checks can also run on their own with --engine-only.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { compareReplay, initialLimits, parseReplay, replay } from "../../advisor/web/js/local-replay.js";
import { checkedMarks, MARK_POLICY, markStudy } from "../../advisor/web/js/intraday-marks.js";
import { priorityReplay } from "../../advisor/web/js/intraday-priority.js";
import { localExample } from "../../advisor/web/js/local-demo.js";

const load = (data) => parseReplay(JSON.stringify(data));
function example(change) {
  const data = localExample();
  change?.(data.days[0].signals[0], data.days[0], data);
  return load(data);
}
const data = example();
const settings = (patch) => ({ ...initialLimits(data), ...patch });
const report = replay(data);
// A stale decision cannot be rescued by a future refresh at arrival.
const nearlyStale = example((s) => { s.buys[0][1][0] = s.buys[0][0] - 4.1e6; });
assert.equal(replay(nearlyStale).days[0].rows[0].state, "book");
assert.equal(replay(nearlyStale, settings({ reserveAge: false })).days[0].rows[0].count, 11);
const legacy = example((s, d, spec) => { delete spec.reserveAge; });
assert.equal(initialLimits(legacy).reserveAge, false);
assert.equal(replay(legacy).total.net, report.total.net);
assert.throws(() => example((s, d, spec) => { spec.reserveAge = 1; }));
assert.throws(() => replay(data, settings({ reserveAge: "false" })));
// An indicative quote can never supply separate pre-decision and arrival data.
// Standalone and combined results are allowed only on the research path.
const markProfile = { capital: 1000, policy: MARK_POLICY, start: data.start, through: data.days.at(-1).date,
  days: 3, signals: 1, groups: [{ limit: 300, shares: 20 }] };
const marked = { format: "intraday-mark-1", days: data.days.map((d) => [d.date, d.close, true, []]) };
marked.days[0][3].push(["EXM", 600, 1200, [50000, 29990000, 30000000, 20, 20], [70000, 31000000, 31010000, 10, 10]]);
const marks = checkedMarks(marked, markProfile);
const baseCase = { spec: data, report };
const audit = markStudy(marks, baseCase);
assert.equal(audit.bound, 900);
assert.equal(audit.cases[0].daily[0].tickets[0].qty, 10);
assert.equal(audit.cases[0].net, 10 - 0.02 - 0.061);
assert.equal(audit.cases[1].fills, report.total.fills + 1);
assert(Math.abs(audit.cases[1].net - report.total.net - audit.cases[0].net) < 1e-10);
assert.throws(() => load(marked));
assert.throws(() => checkedMarks(marked, { ...markProfile, policy: "wrong" }));
assert.throws(() => checkedMarks({ ...marked, net: 10 }, markProfile));
assert.throws(() => markStudy({ ...marks, budget: 500e6 }, baseCase), /mark_capital/);
const changedMarks = (change) => {
  const m = structuredClone(marked);
  change(m.days[0][3][0]);
  return checkedMarks(m, markProfile);
};
assert.throws(() => markStudy(changedMarks((x) => { x[0] = "EXA"; }), baseCase), /mark_symbol/);
assert.throws(() => changedMarks((x) => { x[3][0] = 31e6; }));
for (const change of [(x) => { x[4][3] = 9; }, (x) => { x[3] = null; }]) {
  const result = markStudy(changedMarks(change), baseCase);
  assert(result.cases.every((r) => r.missing === 1 && r.net === null && r.sr === null && r.draw === null));
}
// A stored one-share opportunity can compete with a snapshot at most once a day.
// Even an unfilled winner consumes the opportunity. All other tickets are retained.
const fixed = { state: "complete",
  context: { total: 3, processed: 3, source: "alpaca", digest: "demo", policy: { version: "intraday-1" },
    fill_policy: "sized-exit-1" },
  spec: { execution: "quotes", start: data.start, end: data.days.at(-1).date,
    strategy: { max_shares: 1, delay: 1, signals: [{ minute: 9 }], symbols: ["EXA"] } } };
const tickets = data.days.map((day) => ({ day: day.date, pnl: 0, context: { events: [], omitted: 0 } }));
const ticket = { ticket: { side: "buy", shares: 1, limit_price: 26 }, signal: { minute: 9, symbol: "EXA" },
  decision: { eligible: true }, entry_book: { ask: 27 }, state: "miss" };
tickets[0].context.events.push(ticket);
const blocked = priorityReplay(data, fixed, tickets);
assert.equal(blocked.count, 1);
assert.equal(blocked.orders[0].net, report.total.net);
assert.equal(blocked.orders[1].fills, report.total.fills - 1);
const filled = structuredClone(tickets);
Object.assign(filled[0].context.events[0], { state: "closed", entry: 10, exit: 15, pnl: 3, quantity: 1, entry_book: { ask: 25 } });
filled[0].pnl = 3;
const switched = priorityReplay(data, fixed, filled);
assert.equal(switched.orders[0].fixed, 0);
assert.equal(switched.orders[1].fixed, 1);
assert(Math.abs(switched.orders[1].net - blocked.orders[1].net - 3) < 1e-10);
assert.deepEqual(switched.orders[0].daily.slice(1), switched.orders[1].daily.slice(1));
for (const change of [
  (s) => { s.spec.execution = "bars"; }, (s) => { s.spec.parallel = [{}]; },
  (s) => { s.spec.strategy.steps = [{}]; }, (s) => { s.spec.strategy.max_shares = 2; },
  (s) => { s.spec.strategy.signals[0].until = 13; },
  (s, d) => { d[0].context.omitted = 1; }, (s, d) => { d[0].context.events[0].state = "gap"; },
  (s, d) => { d.pop(); }, (s, d) => { d[0].pnl = 90; },
]) {
  const [r, d] = structuredClone([fixed, tickets]);
  change(r, d);
  assert.throws(() => priorityReplay(data, r, d), /priority_evidence/);
}
assert.throws(() => priorityReplay(example((s, d) => { d.signals = d.signals.slice(1); }), fixed, tickets), /priority_disjoint/);
assert.throws(() => priorityReplay({ ...data, capital: 620 }, fixed, tickets), /priority_capital/);
// For the second symbol at +6 s eligibility would not be known by the earlier +2 s decision.
const latePeer = structuredClone(tickets);
latePeer[0].context.events[0].signal.symbol = "EXB";
assert.throws(() => priorityReplay(data, { ...fixed,
  spec: { ...fixed.spec, strategy: { ...fixed.spec.strategy, symbols: ["EXB"] } } }, latePeer), /priority_evidence/);
const first = (r) => r.days[0].rows[0];
const base = first(report);
assert.equal(report.total.days, 3);
assert.equal(report.total.active, 2);
assert.equal(report.total.peak, 600);
assert.ok(Math.abs(report.total.invested - (25.01 * 6 + 25.02 * 5) * 2) < 1e-8);
assert.equal(report.total.wins, 1);
const two = example((_, day) => { day.signals[1].group = "Second"; });
const options = { groups: ["Demo", "Second"], capital: 500, start: two.start, end: two.days.at(-1).date,
  separate: true, compare: [{ capital: 1000 }, { model: false }] };
const cases = compareReplay(two, options);
assert.deepEqual(cases.map((r) => r.report.total.fills), [2, 2, 1, 3, 3]);
assert(cases.every((r) => r.report.total.days === 3));
assert.equal(cases[0].report.days[0].rows[1].state, "cash");
assert.equal(cases[0].report.total.crossGroup, 1);
assert.equal(replay(data, settings({ capital: 500 })).total.crossGroup, 0);
assert.equal(compareReplay(two, { ...options, capital: 100 })[0].report.total.crossGroup, 0);
assert.equal(cases[0].report.total.net, cases[1].report.total.net);
assert.equal(cases[3].report.total.net, report.total.net);
assert.notEqual(cases[4].report.total.net, cases[3].report.total.net);
assert.equal(cases[4].limits.capital, 500);
assert.throws(() => compareReplay(two, { ...options, groups: ["Demo", "Demo"] }));
assert.throws(() => compareReplay(two, { ...options, groups: ["missing"] }));
assert.throws(() => compareReplay(two, { ...options, end: "2025-01-01" }));
assert.deepEqual(cases[0].report.total.conflicts, { symbol: 0, single: 0, capital: 1 });
const independent = compareReplay(two, { ...options,
  compare: [{ delay: 10 }, { locked: true }, { depth: 70 }, { participation: 30 }, { single: true }] });
assert.deepEqual(independent.slice(3).map((r) => r.unavailable), ["delay", "locked", "depth", "participation", null]);
assert(independent.slice(3,7).every((r) => !r.report));
assert.equal(independent[0].report.total.net, cases[0].report.total.net);
assert.deepEqual(independent.at(-1).report.total.conflicts, { symbol: 0, single: 1, capital: 0 });
assert.equal(compareReplay(two, { ...options, start: two.days[1].date })[0].report.total.days, 2);
assert.deepEqual(base.clips.map((c) => [c.buy, c.qty]), [[true, 6], [true, 5], [false, 6], [false, 5]]);
assert.equal(base.held, 0);
assert.equal(report.days[2].rows[1].state, "late");
assert.equal(first(replay(data, settings({ model: false }))).count, 7);
assert.ok(replay(data, settings({ delay: 3 })).total.net < report.total.net);
assert.equal(replay(data, settings({ single: true })).days[0].rows[1].state, "cash");
assert.equal(replay(data, settings({ capital: 500 })).days[0].rows[1].state, "cash");
assert.equal(replay(data, settings({ capital: 200 })).total.fills, 0);
assert.equal(replay(data, settings({ capital: 200 })).total.sr, null);
assert.ok(Math.abs(first(replay(data, settings({ extra: 1 }))).net - base.net + (base.paid + base.received) / 1e4) < 1e-10);
for (const patch of [{ extra: "" }, { delay: 99 }, { locked: true }, { participation: 11 },
  { depth: 0 }, { capital: 1.5 }, { pause: "missing" }]) assert.throws(() => replay(data, settings(patch)));

// A second signal can't borrow from the first until the receipt has arrived.
function sameClock(delta) {
  return replay(example((s, d) => {
    const later = d.signals[1], shift = base.resolved + delta - later.ready;
    later.ready += shift;
    later.deadline += shift;
    for (const row of [...later.buys, ...later.sales]) {
      row[0] += shift;
      row[1][0] += shift;
      for (const [quote] of row[5]) quote[0] += shift;
    }
  }), settings({ capital: 300 })).days[0].rows[1];
}
assert.equal(sameClock(0).state, "cash");
assert.equal(sameClock(1).state, "timed");

// Once a clip has been sized, an inadequate arrival cannot shrink it.
function altered(change) {
  const r = replay(example(change));
  assert.equal(r.total.net, null);
  assert.equal(r.total.invested, null);
  assert.equal(r.total.wins, null);
  assert.equal(r.total.sr, null);
  assert.equal(r.total.draw, null);
  assert.equal(r.calendar[0].net, null);
  assert.equal(r.days[0].net, null);
  return first(r);
}
const thin = altered((s) => { s.buys[0][5][0][0][4] = 40; });
assert.equal(thin.clips[0].qty, 6);
assert.equal(thin.state, "excess");
assert.equal(altered((s) => { s.sales[0][5][0][0] = null; }).state, "unknown");
assert.equal(altered((s) => { s.sales[0][5][0][0][5] = 0; }).state, "unknown");
assert.equal(altered((s) => { s.sales.pop(); }).held, 5);
assert.equal(altered((_, day) => { day.complete = false; }).state, "timed");
const locked = example((s, _, file) => {
  file.locked = true;
  const q = s.buys[0][5][0][0];
  q[5] = 3; q[1] = q[2];
});
assert.equal(first(replay(locked)).state, "timed");
assert.equal(first(replay(locked, settings({ locked: false }))).state, "unknown");
const missing = replay(example((s) => { s.buys[0][5][0][0][2] = 26e6; }));
assert.equal(first(missing).state, "miss");
assert.equal(first(missing).clips.length, 1);
assert.equal(first(missing).clips[0].qty, base.clips[0].qty);
const noNewTrades = replay(example((s) => { s.buys[1][2] = s.buys[0][5].at(-1)[1]; s.buys[0][5].forEach((a) => { a[1] = s.buys[1][2]; }); }));
assert.equal(first(noNewTrades).count, 6);
const stop = replay(example((s) => { s.floor = 24e6; s.trigger = s.sales[0][0] - 1; }));
assert.equal(first(stop).state, "stop");
assert.equal(first(stop).received, 11 * 24);
const lowerExit = replay(example((s) => { s.sales[0][1][1] = 23e6; }));
assert.equal(first(lowerExit).received, 11 * 23);
assert.throws(() => parseReplay('{"__proto__":{}}'));
for (const change of [
  (s) => { s.symbol = "<img>"; }, (s) => { s.net = 45; }, (s) => { s.shares = 0; },
  (s, d) => { s.trained = d.date; }, (s) => { s.seen = s.ready + 1; }, (s) => { s.buys[0][2] = -1; },
  (s) => { s.buys[0][1][0] = s.ready; }, (s) => { s.buys[0][1][1] = 26e6; },
  (s) => { s.buys[0][5][0][0][0] = s.ready + 1e6; },
  (s) => { s.buys[0][5][0][0][0] = s.buys[0][1][0] - 1; },
  (s) => { s.buys[1][2] = s.buys[0][2]; }, (s) => { s.buys[0][4] = s.ceiling; },
  (s) => { s.buys[0][5][1][1] = 0; }, (s) => { s.sales.reverse(); },
  (s, d) => { d.signals.push(s); }, (_, d) => { d.date = "2024-02-30"; },
  (_, d) => { delete d.complete; }, (_, __, file) => { file.days.reverse(); },
  (_, __, file) => { file.delays = [2, 1, 3]; },
]) assert.throws(() => example(change));

// Today's result must not switch a group back on early. The hidden comparison
// keeps running and can reactivate it tomorrow. Keep idle days in the denominator.
const long = localExample();
long.days = Array.from({ length: 254 }, (_, i) => ({
  date: new Date(Date.UTC(2024, 0, i + 8)).toISOString().slice(0, 10), close: 23400, complete: true,
  signals: i === 0 ? [long.days[0].signals[1]] : i >= 252 ? [long.days[0].signals[0]] : [],
}));
const reviewed = replay(load(long), settings({ pause: "Demo" }));
assert.equal(reviewed.days[251].review, null);
assert.equal(reviewed.days[252].rows[0].state, "paused");
assert.equal(reviewed.days[253].rows[0].state, "timed");
assert.equal(reviewed.rolling.total, 3);
assert.equal(reviewed.rolling.count, 2);
assert.ok(Math.abs(reviewed.rolling.lowest.sr + 1) < 1e-9);
long.days[0].complete = false;
assert.equal(replay(load(long), settings({ pause: "Demo" })).days[252].rows[0].state, "uncertain");
console.log("Local replay engine passed");
if (!process.argv.includes("--engine-only")) await browserCheck();

async function browserCheck() {
  const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
  const web = new URL("../../advisor/web/", import.meta.url);
  const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/styles.css">
    <main class="sheet"></main><script type="module">
      import { render, html } from "/static/js/lib.js";
      import { IntradayPage } from "/static/js/pages/intraday.js";
      const params = {tab:"local", run:"example", proposal:"example"};
      render(html\`<\${IntradayPage} params=\${params} />\`, document.querySelector("main"));
    </script>`;
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 780 } });
    const errors = [], attempted = [];
    page.setDefaultTimeout(6000);
    page.on("pageerror", (e) => errors.push(e.message));
    await page.route("**/*", async (route) => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      if (url.origin === "http://demo.invalid" && req.method() === "GET") {
        if (path === "/") return route.fulfill({ body: html, contentType: "text/html" });
        if (path === "/api/session") return route.fulfill({ json: { language: "zh" } });
        const types = { js: "text/javascript", css: "text/css", woff2: "font/woff2" };
        if (path.startsWith("/static/") && types[path.split(".").at(-1)])
          return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: types[path.split(".").at(-1)] });
      }
      attempted.push([req.method(), path]);
      return route.abort();
    });
    await page.goto("http://demo.invalid/");
    const click = (name) => page.getByRole("button", { name, exact: true }).click();
    await click("试用虚构样例");
    const facts = page.locator(".day-facts dd");
    await facts.first().waitFor();
    assert.equal(await facts.nth(1).textContent(), "—");
    const capital = page.locator(".local-workspace input[type=number]").first();
    await capital.fill("");
    await page.getByRole("alert").waitFor();
    assert.equal(await facts.count(), 0);
    await click("恢复文件设置");
    await facts.first().waitFor();
    const upload = (body, name = "file.json") => page.locator("input[type=file]").setInputFiles({
      name, mimeType: "application/json", buffer: Buffer.from(body),
    });
    await upload('{"orders":[]}');
    await page.getByRole("alert").waitFor();
    assert.equal(await facts.count(), 0);
    await page.evaluate(() => {
      const orig = File.prototype.text;
      File.prototype.text = function () {
        if (this.name !== "slow.json") return orig.call(this);
        return new Promise((resolve) => { window.finish = () => resolve("invalid"); });
      };
    });
    await upload("later", "slow.json");
    await upload(JSON.stringify(data));
    await facts.first().waitFor();
    await page.evaluate(() => window.finish());
    await page.waitForFunction(() => !document.querySelector(".local-workspace [role=alert]"));
    assert.equal(await facts.nth(3).textContent(), "3");
    await click("清空");
    assert.equal(await facts.count(), 0);
    assert.deepEqual(attempted, []);
    assert.deepEqual(errors, []);
    console.log("Local replay in the intraday page passed");
  } finally {
    await browser.close();
  }
}
