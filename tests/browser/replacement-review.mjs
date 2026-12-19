// Run with Playwright for Node installed; CHROMIUM, PLAYWRIGHT_MODULE and SCREENSHOTS are optional.
// Every request is intercepted; neither the Advisor service nor any external host is contacted.
import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const screenshots = process.env.SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const web = new URL("../../advisor/web/", import.meta.url);
const expiry = "2028-01-21";
const candidate = {
  contract: "DEMO280121C00070000", expiry, strike: 70, bid: 33.5, ask: 34,
  premium_max_loss: 3400, cash_retained_vs_100: 6600, expiry_breakeven: 104,
  delta: 0.85, delta_shares: 85, local_leverage: 2.5, time_value: 400, exercise_cash: 7000,
  premium_pct_equity: 3.4, shares_plus_call_pct_equity: 18.5, after_replacing_100_pct_equity: 8.5,
  quote_at: "2026-12-08T20:00:00Z", feed: "demo",
  expiry_cases: [50, 70, 100, 104, 150].map(at => ({
    stock_price: at, shares_pl: 100 * (at - 100), call_pl: 100 * (Math.max(at - 70, 0) - 34),
  })),
};
const second = { ...candidate, contract: "DEMO290119C00070000", expiry: "2029-01-19" };
const coverage = { complete: true, source: "Demo", feed: "demo", contracts_read: 64, expiry_count: 2, two_sided_quotes: 63, fields_present: { delta: 61, open_interest: 60 },
  first_expiry: expiry, last_expiry: second.expiry, read_at: candidate.quote_at, issues: [] };
const overlay = { held: [], plays: [], replacement: { coverage, spot: 100, qualified: 4, candidates: [candidate, second] },
  replacement_review: { preferred: second.contract, whole_tranche: false, conditional_only: false, basis: "existing_shares" } };
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><main style="padding:12px;max-width:850px;margin:auto"><div id="mount"></div></main>
<script type="module">
import {render,html} from "/static/js/lib.js";import {Overlays} from "/static/js/overlays.js";
window.show = o => render(html\`<\${Overlays} overlays=\${o} symbol="DEMO" />\`, document.querySelector("#mount"));
window.show(${JSON.stringify(overlay)});</script>`;
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const width of [1280, 390]) for (const language of ["zh", "en"]) for (const theme of ["light", "dark"]) {
    const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 }, timezoneId: "America/New_York" });
    const errors = [], api = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      assert.equal(url.hostname, "demo.invalid");
      if (path.startsWith("/api/")) {
        api.push([req.method(), path]);
        assert.equal(path, "/api/session");
        return route.fulfill({ json: { language } });
      }
      if (path === "/") return route.fulfill({ body: html, contentType: "text/html" });
      if (!path.startsWith("/static/")) return route.abort();
      const ext = path.split(".").pop(), type = { js: "text/javascript", css: "text/css", json: "application/json", woff2: "font/woff2" };
      return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: type[ext] });
    });
    await page.goto("http://demo.invalid/");
    await page.evaluate(name => { document.documentElement.dataset.theme = name; }, theme);
    const card = page.locator(".replacement-review"), select = card.getByRole("combobox");
    await select.waitFor();
    assert.equal(await select.inputValue(), second.contract);
    const header = card.getByText(language === "zh" ? /^研判首选：/ : /^Research preference:/);
    assert.match(await header.innerText(), /2029-01-19/);
    const snap = async state => {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (screenshots) await card.screenshot({ path: resolve(screenshots, `${width}-${language}${theme === "dark" ? "-dark" : ""}-${state}.png`) });
    };
    await snap("preferred");
    for (const id of ["shares", "wait", candidate.contract]) {
      await select.selectOption(id);
      assert.match(await header.innerText(), /2029-01-19/);
      if (id === "shares") assert.match(await card.innerText(), /100 股按研判|Value of 100 shares/);
      if (id === "wait") assert.match(await card.innerText(), /暂缓|Delay the new trade/);
      if (id === candidate.contract) {
        assert.equal(await card.locator("tbody tr").count(), 5);
        assert.match(await card.innerText(), /18.50%/);
        assert.match(await card.innerText(), /8.50%/);
      }
    }
    const empty = { ...overlay, replacement: { coverage: { ...coverage, complete: false, contracts_read: 0, two_sided_quotes: 0, fields_present: { delta: 0, open_interest: 0 },
      expiry_count: 0, first_expiry: null, last_expiry: null, issues: ["timeout"] }, candidates: [] },
      replacement_review: { preferred: "compare", conditional_only: false } };
    await page.evaluate(value => window.show(value), empty);
    assert.equal(await select.locator("option").count(), 2);
    assert.match(await card.innerText(), /无法判断|insufficient to tell/);
    assert.match(await card.innerText(), /读取超时|Request timed out/);
    await snap("partial");
    assert.deepEqual(api, [["GET", "/api/session"]]);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`Passed: ${width}px ${language} ${theme}, initial preference, three switches, incomplete coverage, no writes.`);
  }
} finally { await browser.close(); }
