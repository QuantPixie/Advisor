import assert from "node:assert/strict";

// Local-only fixtures. Public URL checks must exercise the actual signed feeds.
export async function fixtures(page) {
  const now = Math.floor(Date.now()/1000);
  const day = now - now % 86400;
  const stocks = ["NVDA", "AAPL", "TSLA"].map((symbol, i) => [symbol, [
    [day, "sideways", 68+i, 10, "B", 74, 40-i, 4, 68, "partly", 20, 60, 20],
    [day-86400, "up", 60, 20, "B", 74, 30, 5, 69, "unclear", 30, 60, 10],
  ], [[day, 7, 5, "product"],[day-86400, 9, 8, "earnings"]]]);
  const data = {
    demo: { v: 1, start: day-3600, asof: now, cash: 9350, gain: 12, state: "closed",
      curve: [[day-3600, 0],[now, 12]], holdings: [["AAPL", 1, 650, 180]],
      picks: [["AAPL", 650]], decisions: [[now-32, "buy", "AAPL", 650, "trend"]], fills: [[now-30, "AAPL", "buy", 1]] },
    research: { v: 1, asof: now, stocks },
  };
  for (const key of Object.keys(data)) {
    await page.route("**/api/" + key, route => route.fulfill({json: data[key]}));
  }
  return data;
}

export async function checkViewer({page, home, width, fit, snap, base, label, audit, local}) {
  const at = selector => page.locator(selector);
  const requests = [];
  const record = req => {
    const url = new URL(req.url());
    if (req.method() !== "GET" || url.pathname.startsWith("/api/") || url.origin !== new URL(base).origin)
      requests.push(req.method() + " " + url.pathname + url.search);
  };
  page.on("request", record);
  if (local) await fixtures(page);
  const url = base + home + "demo/";
  const response = await page.goto(url);
  assert.ok([200,304].includes(response.status()));
  await at(".app-shell .overview-page #status[data-state]").waitFor();
  assert.equal(await at("link[rel=canonical]").getAttribute("href"), "https://quantpixie.com" + home + "demo/");
  assert.equal(await at("html").getAttribute("lang"), home === "/" ? "en" : "zh-CN");
  assert.equal(await at(".sidebar .repo-link").getAttribute("href"),"https://github.com/QuantPixie/Advisor");
  assert.equal(await at(".sidebar .nav-link").count(), 10);
  assert.deepEqual(await at(".watchlist-row .ticker-sym").allTextContents(), ["NVDA","AAPL","TSLA"]);
  assert.ok(await at(".portfolio-card").isVisible());
  assert.notEqual(await at("#status").getAttribute("data-state"), "offline");
  assert.equal(await at(".ask input").getAttribute("readonly"), "");
  assert.equal(await at(".add-symbol input").getAttribute("readonly"), "");
  await fit();
  await snap("portfolio");
  if (width === 390 && home === "/") await audit(page, label + " demo");

  const dialog = at('[role=dialog]:has([data-download])');
  async function restricted(selector) {
    if (selector) await at(selector).first().click();
    await dialog.waitFor();
    assert.equal(await dialog.locator("a").count(), 1);
    assert.equal(await dialog.locator("a").getAttribute("href"),home + "open-source/");
    assert.equal(await dialog.locator("input,textarea,form").count(), 0);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
  }
  for (const target of [".suggest-btn", ".add-symbol input", ".ask input", ".ask button",
    width < 800 ? ".quick-nav button" : ".sidebar button.nav-link"]) await restricted(target);
  await at(".view-switch button").nth(1).click();
  await at(".watchlist-table.full").waitFor();
  await fit();
  await at(".view-switch button").first().click();
  await at(".watch-tools select").selectOption("confidence");
  await at(".watch-tools [role=tab]").nth(1).click();
  if (local) assert.deepEqual(await at(".watchlist-row .ticker-sym").allTextContents(), ["AAPL"]);
  await at(".watch-tools [role=tab]").first().click();
  await at(".watch-tools select").selectOption("");
  await at(".closes select").selectOption("AAPL");
  await at(".periods button").first().click();
  await at(".close-chart input").press("Home");
  assert.equal(await at(".close-chart input").inputValue(),"0");
  await at(".watchlist-row .ticker-sym").first().click();
  await at(".stock-layout .verdict").first().waitFor();
  await fit();
  await snap("stock");
  const tabs = at(".stock-tabs [role=tab]");
  assert.equal(await tabs.count(),4);
  for (const target of [".stock-head .following button", ".stock-actions > button:last-of-type",
    ".action-main", ".ticket-card button"]) await restricted(target);
  await tabs.nth(1).click();
  await at(".stock-main .meter").first().waitFor();
  await tabs.nth(2).click();
  await at(".stock-main a.feed-item").first().click();
  await at(".drawer .verdict").waitFor();
  await page.keyboard.press("Escape");
  await tabs.nth(3).click();
  await restricted(".stock-main [data-try]");
  await tabs.first().click();
  await at(".back-link").click();
  await at(".overview-page").waitFor();
  const nav = async path => {
    if (await at(".mobile-menu-btn").isVisible()) await at(".mobile-menu-btn").click();
    await at(`.sidebar a[href="#/${path}"]`).click();
  };
  await nav("news");
  await at(".news-page .feed-item").first().waitFor();
  await at(".news-tools select").first().selectOption("TSLA");
  await at('.news-tools input[type=search]').fill("TSLA");
  await page.waitForFunction(() => {
    const stocks = Array.from(document.querySelectorAll(".news-page .feed .symbol"));
    return stocks.length > 0 && stocks.every(s => s.textContent === "TSLA");
  });
  await at(".news-page .feed-item").first().click();
  await at(".drawer").waitFor();
  await page.keyboard.press("Escape");
  await nav("activity");
  await at(".activity-table, .main-band .empty").first().waitFor();
  await nav("alerts");
  await at(".main-band .page-head").waitFor();
  await page.waitForURL(url + "#/alerts");
  for (const path of ["intraday", "models", "team", "settings"]) {
    await nav(path);
    await restricted();
    assert.equal(page.url(), url + "#/alerts");
  }
  await page.goto(url + "#/stock/NVDA?act=1");
  await restricted();
  await page.goto(url + "#/settings?group=broker");
  await restricted();
  await at(".overview-page").waitFor();
  await at(".suggest-btn").click();
  await dialog.waitFor();
  await snap("download-prompt");
  assert.deepEqual([...new Set(requests)].sort(),["GET /api/demo","GET /api/research"],label);
  page.off("request", record);
  // A handler higher up the page must never cancel this link.
  await dialog.locator("a").click();
  await page.waitForURL(base + home + "open-source/");
  await at('a[href$="/archive/refs/heads/main.zip"]').waitFor();
  await fit();
}

export async function checkRefresh(browser, base, widths) {
  const page = await browser.newPage({ reducedMotion:"reduce" });
  const at = selector => page.locator(selector);
  const requests = [];
  page.on("request", r => {
    if (r.method() !== "GET" || r.url().includes("/api/")) requests.push(r.method()+" "+new URL(r.url()).pathname);
  });
  const local = ["localhost","127.0.0.1"].includes(new URL(base).hostname);
  const data = local && await fixtures(page);
  await page.goto(base + "/demo/");
  await at(".watchlist-row").first().waitFor();
  for (const width of widths) {
    await page.setViewportSize({width,height:width < 768 ? 780 : 900});
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    assert.equal(overflow, false, "demo width " + width);
  }
  await page.keyboard.press("Control+k");
  await at("#jump-choices").waitFor();
  await at('[role="dialog"] input').fill("NVDA");
  await at("#jump-choices a[href='#/stock/NVDA']").waitFor();
  await page.keyboard.press("Enter");
  await at(".stock-head").waitFor();
  await at(".sidebar .pref-row [role=tab]").first().click();
  await page.waitForURL(base + "/zh/demo/#/stock/NVDA");
  await at(".stock-head").waitFor();
  assert.equal(await at("html").getAttribute("lang"),"zh-CN");
  await at(".sidebar .pref-row button[aria-label]").last().click();
  assert.equal(await at("html").getAttribute("data-theme"),"dark");
  await at(".back-link").click();
  await at(".overview-page #status").waitFor();
  if (local) {
    const refresh = async () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    data.research.asof -= 901;
    data.demo.asof -= 400;
    await refresh();
    await at("#status[data-state=late]").waitFor();
    assert.equal(await at(".watchlist-row").count(),0);
    assert.equal(await at(".overview-page").getByText("NVDA", {exact:true}).count(),0);
    data.research.asof += 902;
    data.demo.asof += 401;
    data.demo.state = "paused";
    await refresh();
    await at(".watchlist-row").first().waitFor();
    assert.equal(await at("#status").getAttribute("data-state"),"paused");
    data.research.stocks = [];
    await refresh();
    await at(".watchlist-row").first().waitFor({state:"detached"});
    await page.route("**/api/*", route => route.fulfill({ body:"null", contentType:"application/json" }));
    await page.reload();
    await at("#status[data-state=offline]").waitFor();
    assert.equal(await at(".watchlist-row").count(),0);
    assert.equal(await at(".portfolio-card .mini").count(),0);
  }
  assert.deepEqual([...new Set(requests)].sort(),["GET /api/demo","GET /api/research"]);
  await page.close();
}
