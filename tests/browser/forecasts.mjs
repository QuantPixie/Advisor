// The record of the AI's probabilities: progress first, then a good score and a poor one alike. No network.
import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const gaps = { pending: 12, dependent: 5, untimed: 4, late: 2, changed: 1, disputed: 0 };
const few = { events: 41, scored: 17, needed: 50, enough: false, judges: { rule: 9, official: 6, reader: 2 }, suggested: 1, gaps, brier: null, uniform: null, bands: [] };
const bands = [[0, 20, 30, 12.1, 26.7], [20, 40, 41, 30.2, 34.1], [40, 60, 38, 49.5, 47.4], [60, 80, 22, 68, 59.1], [80, 100, 0, null, null]]
  .map(([from_pct, to_pct, count, expected_pct, actual_pct]) => ({ from_pct, to_pct, count, expected_pct, actual_pct }));
const many = { ...few, scored: 56, events: 80, enough: true, brier: 0.4821, uniform: 0.5417, bands };
const words = {
  zh: ["满 50 个才显示分数", "比平均分配更接近结果", "还不如平均分配"],
  en: ["Scores appear at 50", "came closer to the results", "were further from the results"],
};
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><main style="padding:12px;max-width:900px;margin:auto"></main>
<script type="module">import {html,render} from "/static/js/lib.js";import {Forecasts} from "/static/js/pages/overview.js";
window.show = (card) => render(html\`<\${Forecasts} ...\${card} />\`, document.querySelector("main"));</script>`;
const type = { js: "text/javascript", css: "text/css", woff2: "font/woff2", json: "application/json" };
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const [language, width, theme] of [["zh", 1280, "light"], ["zh", 390, "dark"], ["en", 390, "light"], ["en", 1280, "dark"]]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: theme });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/") return route.fulfill({ contentType: "text/html", body: html.replace("<!doctype html>", `<!doctype html><html data-theme="${theme}">`) });
      if (path === "/api/session") return route.fulfill({ json: { language } });
      if (path.startsWith("/static/")) return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: type[path.split(".").pop()] });
      return route.fulfill({ json: {} });
    });
    await page.goto("http://demo.invalid/");
    await page.waitForFunction(() => window.show);
    for (const [index, card] of [few, many, { ...many, brier: 0.6034 }].entries()) {
      await page.evaluate((shown) => window.show(shown), card);
      const toggle = page.locator(".card-toggle");
      if (await toggle.getAttribute("aria-expanded") === "false") {
        // Folded, the one line already says how far it has come.
        assert.ok((await page.locator(".card-summary").innerText()).includes(card.enough ? String(card.brier) : "17/50"));
        await toggle.click();
      }
      await page.getByText(words[language][index]).waitFor();
      assert.equal(await page.locator("table").count(), card.enough ? 1 : 0);
      assert.equal(await page.locator("a[download]").getAttribute("href"), "/api/scorecard/forecasts.json");
      assert.ok(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".table-wrap")]
        .every((box) => box.scrollWidth <= box.clientWidth)));
      if (process.env.SCREENSHOTS) {
        await mkdir(process.env.SCREENSHOTS, { recursive: true });
        await page.screenshot({ path: `${process.env.SCREENSHOTS}/forecast-${language}-${width}-${index}.png` });
      }
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
} finally { await browser.close(); }
