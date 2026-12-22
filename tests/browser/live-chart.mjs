// Run with Playwright for Node installed; CHROMIUM, PLAYWRIGHT_MODULE and SCREENSHOTS are optional.
// Every request is intercepted; neither the Advisor service nor any external host is contacted.
// The price chart draws its newest bar from the minutes the stream tells of, volume and all; a bar
// whose time is over is read again from the source unless the broker's own minutes settled it; and a
// page that missed something the stream told reads the chart again.
import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const screenshots = process.env.SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const web = new URL("../../advisor/web/", import.meta.url);

const T = (clock) => Date.parse(`2026-12-09T${clock}-05:00`) / 1000;  // a Wednesday in New York
const FINAL = 2, WHOLE = 1;
const bars = [[T("09:55:00"), 99, 100, 98, 99.5, 9000], [T("10:00:00"), 100, 104.5, 99.5, 104.25, 5109],
  [T("10:05:00"), 105, 107.5, 104.5, 107.25, 3018]];
const minutes = [[T("10:05:00"), 105, 105.5, 104.5, 105.25, 1005, FINAL], [T("10:06:00"), 106, 106.5, 105.5, 106.25, 1006, FINAL],
  [T("10:07:00"), 107, 107.5, 106.5, 107.25, 1007, WHOLE]];
const chart = { interval: "5m", range: null, bars, visible_from: bars[0][0], prev_close: 99, news: [], advisories: [],
  live: { minutes, bucket: T("10:05:00"), day: null, counted: null, n: 7, epoch: "e1", covered: T("10:01:20"), streaming: true,
    as_of: T("10:07:30") } };
const corrected = [T("10:05:00"), 105, 108, 104.5, 107.9, 3600];
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><script src="/static/vendor/lightweight-charts.js"></script>
<main style="padding:12px;max-width:1100px;margin:auto"><div id="mount"></div></main>
<script type="module">
localStorage.setItem("qp.chart", JSON.stringify({ interval: "5m", range: null, studies: ["volume", "ma20"], type: "candles", extended: false }));
const { render, html } = await import("/static/js/lib.js");
const { PriceChart } = await import("/static/js/pricechart.js");
const { Meta } = await import("/static/js/ui.js");
window.tell = (entry) => window.dispatchEvent(new CustomEvent("qp:bars", { detail: { DEMO: { e: "e1", ...entry } } }));
const fills = [{ at: "2026-12-09T10:20:00-05:00", side: "buy", shares: 0.75, price: 47.25 }];
render(html\`<\${Meta.Provider} value=\${{ stances: {} }}><\${PriceChart} symbol="DEMO" fills=\${fills} /><//>\`, document.querySelector("#mount"));
</script>`;

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const language of ["zh", "en"]) {
    const page = await browser.newPage({ viewport: { width: 1200, height: 800 }, timezoneId: "America/New_York" });
    await page.clock.install({ time: new Date(T("10:07:35") * 1000) });
    const errors = [], charts = [], tails = [];
    let active = chart;
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", async (route) => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname;
      assert.equal(url.hostname, "demo.invalid");
      if (path === "/api/session") return route.fulfill({ json: { language } });
      if (path === "/api/stocks/DEMO/chart") {
        charts.push(Object.fromEntries(url.searchParams));
        return route.fulfill({ json: structuredClone(active) });
      }
      if (path === "/api/stocks/DEMO/chart/tail") {
        tails.push(Object.fromEntries(url.searchParams));
        if (active.live.epoch === "split") {
          // The 10:20 candle first appears at 10:35, after two empty replies.
          const at = T("10:20:00"), by = Number(url.searchParams.get("closed_by"));
          const ready = by >= T("10:35:00") && Number(url.searchParams.get("since")) <= at;
          return route.fulfill({ json: { interval: "5m", bars: ready ? [[at, 46, 49, 45, 48.5, 2517]] : [],
            live: { ...active.live, n: 1, bucket: by } } });
        }
        return route.fulfill({ json: { interval: "5m", bars: [bars[1], corrected, [T("10:10:00"), 110, 110.5, 109.5, 110.25, 1010]],
          live: { ...chart.live, minutes: [], bucket: T("10:10:00"), n: 9 } } });
      }
      if (path === "/") return route.fulfill({ body: html, contentType: "text/html" });
      if (!path.startsWith("/static/")) return route.abort();
      const type = { js: "text/javascript", css: "text/css", json: "application/json" }[path.split(".").pop()];
      return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: type });
    });
    await page.goto("http://demo.invalid/");
    const legend = page.locator(".tv-legend-row").first();
    await legend.waitFor();
    const said = async () => (await legend.innerText()).replace(/,/g, "");
    assert.match(await said(), /107\.25/);
    assert.match(await said(), /3018/);
    assert.match(await page.locator(".tv").innerText(), language === "zh" ? /逐笔实时/ : /Live from trades/);

    const table = page.locator(".tv-history");
    await table.locator("summary").click();
    const slider = table.getByRole("slider");
    await slider.press("ArrowLeft");
    assert.match(await slider.getAttribute("aria-valuetext"), /104\.25/);
    assert.equal(await table.locator("tbody tr").count(), 3);
    assert.match(await table.locator('[aria-current="true"]').innerText(), /104\.25/);
    await slider.press("End");
    assert.match(await slider.getAttribute("aria-valuetext"), /107\.25/);

    // A minute moves: the bar is its minutes again, its volume with it.
    await page.evaluate(() => window.tell({ n: 8, s: Date.parse("2026-12-09T10:01:20-05:00") / 1000,
      m: [[Date.parse("2026-12-09T10:07:00-05:00") / 1000, 107, 108, 106.5, 107.9, 1500, 1]] }));
    assert.match(await said(), /107\.90/);
    assert.match(await said(), /3511/);  // 1005 + 1006 + 1500
    assert.match(await slider.getAttribute("aria-valuetext"), /107\.25/, "reading stays put");
    await table.locator("summary").click();
    await table.locator("summary").click();
    assert.match(await slider.getAttribute("aria-valuetext"), /107\.90/, "reopened table is current");
    await table.locator("summary").click();

    // A bar begun after the page was drawn, heard whole: a new bar, from its first minute.
    await page.evaluate(() => window.tell({ n: 9, s: Date.parse("2026-12-09T10:01:20-05:00") / 1000,
      m: [[Date.parse("2026-12-09T10:10:00-05:00") / 1000, 110, 110.5, 109.5, 110.25, 1010, 1]] }));
    assert.match(await said(), /110\.25/);
    assert.match(await said(), /1010/);

    // 10:10 and a moment: 10:05's last minute was never the broker's, so the source is asked again,
    // and the bar it has differently is drawn as the source has it.
    await page.clock.runFor(160_000);
    assert.equal(tails.length, 1);
    assert.deepEqual([tails[0].interval, Number(tails[0].since), Number(tails[0].closed_by)], ["5m", T("10:00:00"), T("10:10:00")]);
    await page.waitForFunction(() => document.querySelector(".tv-stage")?.dataset.corrected === "1");

    // The broker's own minute for 10:10: when 10:15 is over nothing is asked, the bar being settled.
    await page.evaluate(() => window.tell({ n: 10, s: Date.parse("2026-12-09T10:01:20-05:00") / 1000,
      m: [[Date.parse("2026-12-09T10:10:00-05:00") / 1000, 110, 110.5, 109.5, 110.25, 1010, 2]] }));
    await page.clock.runFor(300_000);
    assert.equal(tails.length, 1);
    if (screenshots) await page.locator(".tv").screenshot({ path: resolve(screenshots, `live-chart-${language}.png`) });

    // The stream heard the stock afresh at 10:16:30 (it had dropped): 10:15 may have lost trades, so when
    // its time is over it is set beside the source's, every minute of it the broker's or not.
    const minute = (clock, kind) => [T(clock), 111, 111.5, 110.5, 111.25, 900, kind];
    await page.evaluate((rows) => window.tell({ n: 11, s: Date.parse("2026-12-09T10:01:20-05:00") / 1000, m: rows }),
      [minute("10:15:00", FINAL), minute("10:16:00", FINAL)]);
    await page.evaluate((rows) => window.tell({ n: 12, s: Date.parse("2026-12-09T10:16:30-05:00") / 1000, m: rows }),
      [minute("10:17:00", FINAL)]);
    await page.clock.runFor(300_000);
    assert.equal(tails.length, 2);
    assert.equal(Number(tails[1].closed_by), T("10:20:00"));

    // Something the stream told went missing on the way: the chart is read again, and so it is when
    // the service began its telling afresh.
    assert.equal(charts.length, 1);
    await page.evaluate(() => window.tell({ n: 14, s: 1, m: [] }));
    await page.clock.runFor(1000);
    assert.equal(charts.length, 2);
    await legend.waitFor();
    await new Promise((done) => setTimeout(done, 500));  // the chart read again is drawn
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:bars", { detail: { DEMO: { e: "e2", n: 1, s: 1, m: [] } } })));
    await page.clock.runFor(6000);
    for (let waited = 0; charts.length < 3 && waited < 3000; waited += 100) await new Promise((done) => setTimeout(done, 100));
    assert.equal(charts.length, 3);
    // Switching sources with no incoming trade must refresh the legend immediately.
    // Independent price-only prints must not inherit the historical volume.
    active = { ...chart, live: { ...chart.live, epoch: "split", n: 0, covered: null, streaming: false,
      minutes: [], bucket: null, source: "FMP", stream: "Twelve Data", provisional: true, price_only: true } };
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:chart_source", { detail: { epoch: "split" } })));
    await page.waitForFunction(() => document.querySelector(".tv-sources")?.textContent.includes("Twelve Data"));
    await page.waitForFunction(() => document.querySelector(".tv-legend-row")?.innerText.includes("107.25"));
    assert.match(await said(), /3018/);
    const first = T("10:20:00");
    const displayed = async () => (await page.locator(".tv-legend-row").allInnerTexts()).join(" ");
    assert.doesNotMatch(await displayed(), /0\.75/);  // the fill has no matching bar yet
    await page.evaluate((at) => window.tell({ e: "split", n: 1, s: at,
      m: [[at, 45, 48, 45, 47.75, null, 1]] }), first);
    // The source label and the previous 107.25 can render before the new chart effect
    // replays the first buffered trade. Wait for that render before reading the legend.
    await page.waitForFunction(() => document.querySelector(".tv-legend-row")?.innerText.includes("47.75"), null, { timeout: 2000 });
    assert.match(await said(), /47\.75/);
    assert.match(await displayed(), /0\.75/);
    assert.match(await displayed(), /47\.25/);
    assert.doesNotMatch(await said(), /3018|量 |Vol/i);
    // Delayed history eventually replaces the provisional candle while the page stays open.
    for (const boundary of ["10:25:00", "10:30:00", "10:35:00"]) {
      await page.clock.runFor(300000);
      assert.equal(Number(tails.at(-1).closed_by), T(boundary));
    }
    assert.ok(Number(tails.at(-1).since) <= first);
    await page.waitForFunction(() => document.querySelector(".tv-stage")?.dataset.corrected === "1");
    assert.match(await said(), /48\.50/);
    assert.match(await said(), /2517/);
    active.live.n = 2;  // the full read already accounts for both the print and the outage
    await page.evaluate(() => window.tell({ e: "split", n: 2, s: null, m: [] }));
    await page.waitForFunction(() => document.querySelector(".tv-legend-row")?.innerText.includes("107.25"));
    assert.match(await said(), /3018/);
    // A reader may have a live source and no history at all. The connection
    // pre-dates the first trade, so receiving hasn't changed when it comes.
    active = { ...active, bars: [], visible_from: null, prev_close: null,
      live: { ...active.live, source: null, epoch: "only", n: 0, covered: T("10:35:00"), streaming: true } };
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:chart_source", { detail: { epoch: "only" } })));
    const empty = page.locator(".tv .empty-title");
    await empty.waitFor();
    await page.evaluate((at) => window.tell({ e: "only", n: 1, s: at,
      m: [[at, 91, 95, 91, 94.25, null, 1]] }), T("10:35:00"));
    await empty.waitFor({ state: "hidden" });
    assert.match(await said(), /94\.25/);
    assert.doesNotMatch(await said(), /量 |Vol/i);
    const before = tails.length;
    await page.clock.runFor(310000);
    assert.equal(tails.length, before);
    active.live = { ...active.live, n: 2, covered: null, streaming: false };
    await page.evaluate(() => window.tell({ e: "only", n: 2, s: null, m: [] }));
    await empty.waitFor();
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`Passed: ${language}: minutes into the bar with its volume, a new bar, the source read when unsettled or heard afresh, a missed event or a new telling read again.`);
  }
} finally { await browser.close(); }
