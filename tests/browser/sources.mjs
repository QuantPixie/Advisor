// Run like overview.mjs. Exercise the settings form with independent roles and no network.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const types = { js: "text/javascript", css: "text/css", json: "application/json", woff2: "font/woff2" };
const pageHtml = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/styles.css">
<main class="sheet"></main><script type="module">
import { render, html, useState } from "/static/js/lib.js";
import { Meta } from "/static/js/ui.js";
import { Sources } from "/static/js/pages/settings.js";
const feed = (label, capabilities, requires = {}) => ({
  label, capabilities, requires, news_switch: capabilities.includes("news"),
  market: { fields: [] },
});
const signIn = label => ({ ...feed(label, ["stock"]), signs_in: true, about: "Sign in at the broker", link: "#",
  market: { offers: "Quotes", limits: "Research only", fields: [] } });
const providers = {
  finnhub: feed("Finnhub", ["market", "chart_stream", "news", "calendar"]),
  schwab: signIn("Charles Schwab"),
  tradestation: signIn("TradeStation"),
  tiingo: feed("Tiingo", ["history", "intraday", "news"], { news: { key: "tiingo_plan", values: ["power"] } }),
  twelvedata: feed("Twelve Data", ["history", "intraday", "chart_stream", "calendar", "movers"],
    { calendar: { key: "paid_rpm", values: 20 }, movers: { key: "paid_rpm", values: 200 } }),
  orats: feed("ORATS", ["options"]),
  fmp: feed("FMP", ["movers", "chart_stream"], { chart_stream: { key: "fmp_stream_plan", values: ["ultimate"] } }),
  rtpr: feed("RTPR", ["news","personal_news"]),
};
const current = await (await fetch("/api/settings")).json();
const status = {
  data_mode: "live", errors: {}, market: { label: "Feed", feeds: { stocks: "unverified-product" } },
  routes: { active: { market: "finnhub" }, quotes_pending: true, problems: {} },
  source_checks: { market: "Finnhub" },
  schwab: { market: { connected: false, configured: true, reauthorize: true } },
  tradestation: { market: { connected: true, configured: true, reauthorize: false, environment: "sim" } },
};
function Form() {
  const [settings, set] = useState(current);
  const [shown, show] = useState(status);
  window.showStatus = change => show({ ...status, ...change });
  return html\`<\${Meta.Provider} value=\${{ providers }}>
    <\${Sources} settings=\${settings} onSaved=\${set} status=\${shown} session=\${{ auth_required: true }} reloadStatus=\${() => {}} />
  <//>\`;
}
render(html\`<\${Form} />\`, document.querySelector("main"));
</script>`;
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = [], updates = [], checks = [];
  page.on("pageerror", e => errors.push(e.message));
  const sources = { market: "", history: "", intraday: "", options: "", movers: "", chart_stream: "",
    market_pinned: false, finnhub_news: false, rtpr_news: false, rtpr_push: false, rtpr_pipeline: false, key: "masked" };
  await page.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname;
    if (url.origin !== "http://demo.invalid") return route.abort();
    if (path === "/") return route.fulfill({ body: pageHtml, contentType: "text/html" });
    if (path.startsWith("/static/")) return route.fulfill({
      body: await readFile(new URL(path.slice(8), web)), contentType: types[path.split(".").at(-1)],
    });
    if (path === "/api/session") return route.fulfill({ json: { language: "zh" } });
    if (path === "/api/settings") {
      if (req.method() === "PUT") {
        updates.push(req.postDataJSON());
        Object.assign(sources, updates.at(-1).sources);
      }
      return route.fulfill({ json: { sources } });
    }
    if (path === "/api/settings/test-source") {
      checks.push(url.searchParams.get("task"));
      return route.fulfill({ json: { ok: true, detail: "1 record" } });
    }
    return route.abort();
  });
  await page.goto("http://demo.invalid/");
  const routes = { market: "finnhub", history: "tiingo", intraday: "twelvedata", chart_stream: "finnhub",
    options: "orats", movers: "fmp" };
  const pick = key => page.locator("#source-" + key);
  const check = name => page.getByRole("checkbox", { name, exact: true });
  const test = page.getByRole("button", { name: "测试此项" });
  await pick("market").waitFor();
  await page.getByText("主报价权限待核实").waitFor();
  assert(!(await page.locator("main").innerText()).includes("unverified-product"));
  // A source that signs in folds with the rest, and its folded title says how the sign-in stands.
  const tile = name => page.locator(".provider-list > details.provider-option", { has: page.locator("summary", { hasText: name }) });
  const schwab = tile("Charles Schwab"), tradestation = tile("TradeStation");
  assert.equal(await page.locator(".provider").count(), await page.locator(".provider-list > details .provider").count());
  assert.match(await schwab.locator("summary").innerText(), /需要重新授权/);
  assert(await schwab.evaluate(details => !details.open && details.classList.contains("attention")));
  assert.match(await tradestation.locator("summary").innerText(), /已登录/);
  const again = schwab.getByRole("button", { name: "重新登录并授权" });
  assert(!(await again.isVisible()));
  await schwab.locator("summary").click();
  await again.waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await schwab.locator("summary").click();
  await page.evaluate(() => showStatus({ tradestation: { market: { connected: false, configured: false, reauthorize: false } } }));
  await page.locator(".provider-list > details:last-child summary", { hasText: /TradeStation\s*未登录/ }).waitFor();
  assert.equal(await pick("market").locator("option").count(), 3);  // automatic, off, quote source
  assert.equal(await pick("movers").locator("option[value=twelvedata]").count(), 0);
  const feeds = page.locator('button[aria-controls="feed-options"]');
  assert.equal(await feeds.getAttribute("aria-expanded"), "false");
  assert.equal(await page.locator("#feed-options").isVisible(), false);
  await feeds.click();
  assert.equal(await feeds.getAttribute("aria-expanded"), "true");
  assert.equal(await check("Twelve Data").count(), 0);
  assert.equal(await pick("chart_stream").locator("option[value=fmp]").count(), 0);
  assert(await check("采集 Tiingo 个股新闻").isDisabled());
  for (const [key, value] of Object.entries(routes)) await pick(key).selectOption(value);
  for (const label of ["采集 Finnhub 个股新闻", "采集 RTPR 新闻稿", "接收 RTPR 提醒"]) await check(label).check();
  assert(!(await check("RTPR 入库与研判").isChecked()));
  await check("RTPR 入库与研判").check();
  await feeds.click();
  await page.getByText("已选择 RTPR 入库与研判，请展开核对许可范围。").waitFor();
  await feeds.click();
  assert(await check("RTPR 入库与研判").isChecked());
  assert(await test.isDisabled());
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await test.click();
  await page.getByText("1 record").waitFor();
  await page.getByText("所选项目已验证").waitFor();
  assert.deepEqual(checks, ["market"]);
  assert.deepEqual(updates, [{ sources: { ...routes, market_pinned: true, finnhub_news: true, rtpr_news: true, rtpr_push: true, rtpr_pipeline: true } }]);
  await page.reload();
  for (const [key, value] of Object.entries(routes)) assert.equal(await pick(key).inputValue(), value);
  assert.equal(await feeds.getAttribute("aria-expanded"), "true");
  assert(await check("接收 RTPR 提醒").isChecked());
  assert(await check("RTPR 入库与研判").isChecked());
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(errors, []);
  console.log("Independent selections, plan restrictions, folded sign-ins, saving, testing and reload passed.");
} finally {
  await browser.close();
}
