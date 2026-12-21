// Use an isolated tests/browser/long_card_demo.py instance. No order is submitted.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18172);
assert.deepEqual(await (await fetch(base + "/test-only/long-card", { redirect: "error" })).json(), { isolated: true });
const shots = process.env.SCREENSHOTS;
if (shots) await mkdir(shots, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const [language, theme, width] of [["zh", "light", 1280], ["en", "dark", 390], ["zh", "dark", 390], ["en", "light", 1280]]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, timezoneId: "UTC" });
    const page = await context.newPage();
    page.setDefaultTimeout(7000);
    const errors = [], requests = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => { if (r.url().startsWith(base + "/api/")) requests.push(r.method() + " " + r.url().slice(base.length)); });
    assert.ok((await page.request.post(base + "/api/login", { data: { password: "demo" } })).ok());
    assert.ok((await page.request.put(base + "/api/settings", { data: { reader: { language } } })).ok());
    await page.addInitScript((theme) => {
      localStorage.setItem("qp.theme", theme);
      window.EventSource = class extends EventTarget {
        static CLOSED = 2;
        close() { this.readyState = 2; }
        constructor() { super(); window.stream = this; }
      };
    }, theme);
    const endpoint = "/api/stocks/NVDA";
    let failed = true;
    await page.route(base + endpoint, (route) => failed ? route.fulfill({ status: 503, json: { detail: "Unavailable" } }) : route.continue());
    await page.goto(base + "/#/stock/NVDA?draft=b1");
    await page.getByText("Unavailable").waitFor();
    failed = false;
    await page.locator("main .empty button").click();
    await page.locator(".quote-time").waitFor();
    const trigger = (type) => page.evaluate((type) => window.stream.dispatchEvent(new Event(type)), type);
    const notice = page.locator(".stock-page > .sync-notice");
    assert.ok(requests.includes("GET /api/meta?compact=true"));
    await page.evaluate(() => window.stream.dispatchEvent(new MessageEvent("tick", { data: JSON.stringify({
      prices: { NVDA: [100, 1] }, as_of: { NVDA: "2026-01-01T11:23:45Z" },
    }) })));
    await page.locator(".quote-time").filter({ hasText: "11:23:45" }).waitFor();
    await page.locator(".ticket-submit").first().click();
    await page.locator(".modal").waitFor();
    await trigger("error");
    await page.locator(".modal .sync-notice").waitFor();
    await notice.waitFor();
    assert.match(await notice.textContent(), language === "en" ? /disconnected/ : /已中断/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth && document.querySelector(".modal").scrollWidth <= document.querySelector(".modal").clientWidth + 1));
    if (shots) await page.screenshot({ path: shots + "/" + language + theme + ".png" });
    await page.keyboard.press("Escape");
    await page.evaluate(() => window.scrollTo(0, 0));
    if (shots) await page.screenshot({ path: shots + "/" + language + theme + "-stock.png" });
    failed = true;
    requests.length = 0;
    await trigger("open");
    await notice.locator("button").waitFor();
    assert.match(await notice.textContent(), language === "en" ? /Refresh failed/ : /刷新失败/);
    failed = false;
    await notice.locator("button").click();
    await notice.waitFor({ state: "hidden" });
    await page.waitForTimeout(550);
    assert.ok(requests.some((r) => r.startsWith("GET " + endpoint + "/chart?")));
    assert.ok(requests.includes("GET " + endpoint + "/orders"));
    assert.ok(requests.some((r) => r.startsWith("GET /api/news?")));
    assert.ok(requests.every((r) => r.startsWith("GET ")), requests.join(", "));
    if (width === 1280 && language === "zh") {
      for (const [kind, symbols] of [["quotes", ["AAPL", "NVDA", "NVDA"]], ["plan", ["AAPL", "NVDA"]], ["plan", ["AAPL", null]], ["quotes", ["NVDA", null]]]) {
        requests.length = 0;
        await page.evaluate(({ kind, symbols }) => {
          for (const symbol of symbols) window.dispatchEvent(new CustomEvent("qp:" + kind, { detail: { symbol } }));
        }, { kind, symbols });
        await page.waitForTimeout(1800);
        assert.equal(requests.filter((r) => r === "GET " + endpoint).length, 1);
        if (kind === "plan") assert.ok(requests.includes("GET " + endpoint + "/event-watch"));
        else if (symbols.includes(null)) {
          assert.ok(requests.includes("GET " + endpoint + "/orders"));
          assert.ok(requests.some((r) => r.startsWith("GET " + endpoint + "/chart?")));
          assert.ok(!requests.some((r) => r.startsWith("GET /api/news?")));
        } else assert.deepEqual(requests, ["GET " + endpoint]);
      }
      await page.evaluate(() => { location.hash = "#/settings"; });
      await page.locator("main h1").waitFor();
      assert.ok(requests.includes("GET /api/meta"));
    }
    if (width === 390 && language === "zh") {
      // Also exercise the browser's real EventSource, including a delayed post-reconnect read.
      const live = await page.context().newPage();
      live.setDefaultTimeout(7000);
      let ledgerReads = 0;
      await live.route(base + "/api/scorecard", async (route) => {
        ledgerReads++;
        if (ledgerReads === 1) return route.fulfill({ status: 503, json: { detail: "Scorecard unavailable" } });
        return route.continue();
      });
      await live.goto(base + "/");
      await live.locator(".overview-page").waitFor();
      const marker = live.locator(".score-marker");
      await marker.waitFor({ state: "attached" });
      assert.equal(ledgerReads, 0);
      await marker.evaluate(el => el.scrollIntoView());
      await live.getByText("Scorecard unavailable", { exact: false }).last().waitFor();
      await live.locator(".card", { hasText: "Scorecard unavailable" }).getByRole("button", { name: "重试" }).click();
      await live.locator(".score-table").waitFor();
      assert.equal(ledgerReads, 2);
      await live.evaluate(() => scrollTo(0, 0));
      const warning = live.locator(".overview-page > .sync-notice");
      await live.context().setOffline(true);
      await warning.waitFor();
      let release;
      const held = new Promise((done) => { release = done; });
      await live.route(base + "/api/overview", async (route) => { await held; await route.continue(); });
      await live.context().setOffline(false);
      await warning.filter({ hasText: "已重连" }).waitFor();
      release();
      await warning.waitFor({ state: "hidden" });
      await live.close();
    }
    // A failed sign-out must leave a visible retry path, even after reconnecting.
    await page.goto(base + "/#/settings");
    const logout = page.getByRole("button", { name: language === "en" ? "Sign out" : "退出登录", exact: true });
    const failure = page.locator(".settings-page > [role=alert]");
    await logout.waitFor();
    await context.setOffline(true);
    await logout.click();
    await failure.waitFor();
    assert.match(await failure.textContent(), language === "en" ? /couldn’t confirm.*try again/ : /未能确认.*重试/);
    assert.ok(await logout.isEnabled());
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (shots) await page.screenshot({ path: shots + "/" + language + theme + "-logout.png" });
    await context.setOffline(false);
    let releaseLogout, attempts = 0;
    const holdLogout = new Promise((resolve) => { releaseLogout = resolve; });
    await page.route(base + "/api/logout", async (route) => {
      if (++attempts === 1) {
        await holdLogout;
        return route.fulfill({ status: 503, json: {} });
      }
      if (width === 390) return route.fulfill({ status: 401, json: {} });
      return route.continue();
    });
    await logout.evaluate(button => { button.click(); button.click(); });
    await failure.waitFor({ state: "hidden" });
    assert.ok(await logout.isDisabled());
    releaseLogout();
    await failure.waitFor();
    assert.equal(attempts, 1);
    assert.ok(await logout.isEnabled());
    const navigated = width === 390 ? null : page.waitForEvent("framenavigated");
    await logout.click();
    await navigated;
    await page.locator(".login").waitFor();
    assert.equal(attempts, 2);
    assert.deepEqual(errors, []);
    await context.close();
    console.log("OK", language, theme, width);
  }
  assert.deepEqual((await (await fetch(base + "/test-only/broker")).json()).sent, []);
} finally { await browser.close(); }
