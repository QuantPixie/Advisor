// Use a fresh long_card_demo.py dashboard. Its isolated broker and temporary data are mandatory.
import assert from "node:assert/strict";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18716);
assert.deepEqual(await (await fetch(base + "/test-only/long-card", { redirect: "error" })).json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const errors = [];
const open = async (width, theme) => {
  const page = await browser.newPage({ viewport: { width, height: 844 } });
  page.on("pageerror", (e) => errors.push(e.message));
  page.setDefaultTimeout(9000);
  await page.addInitScript((mode) => localStorage.setItem("qp.theme", mode), theme);
  assert.equal((await page.request.post(base + "/api/login", { data: { password: "demo" } })).status(), 200);
  return page;
};
const check = async (page, name) => {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name);
  if (process.env.SCREENSHOTS) await page.screenshot({ path: process.env.SCREENSHOTS + "/" + name + ".png" });
};
try {
  const desktop = await open(1280, "light"), phone = await open(390, "dark");
  await desktop.goto(base + "/#/activity");
  await desktop.waitForFunction(() => document.title.startsWith("("));
  await phone.goto(base + "/#/alerts");
  await phone.locator(".feed-item").first().waitFor();
  await desktop.waitForFunction(() => !document.title.startsWith("("));
  await phone.goto(base + "/#/activity");
  await phone.waitForURL("**/#/activity");
  const { symbol } = await (await phone.request.post(base + "/test-only/stock-alert")).json();
  await desktop.waitForFunction(() => document.title.startsWith("(1)"));
  await phone.goto(base + "/#/stock/" + symbol);
  await desktop.waitForFunction(() => !document.title.startsWith("("));
  // Simulate a missed broadcast. A foreground refresh must correct a stale count.
  await desktop.route("**/api/alerts?limit=1", (route) => route.fulfill({ json: { unread: 9 } }), { times: 1 });
  await desktop.evaluate(() => window.dispatchEvent(new Event("qp:alerts-read")));
  await desktop.waitForFunction(() => document.title.startsWith("(9)"));
  await desktop.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await desktop.waitForFunction(() => !document.title.startsWith("("));

  // Two open tabs, one in the background. Neither can interrupt, both keep the alert.
  await phone.goto(base + "/#/activity");
  await phone.waitForURL("**/#/activity");
  await desktop.evaluate(() => {
    Object.defineProperty(document, "hidden", { value: true, configurable: true });
    window.testNotices = [];
    window.Notification = class { static permission = "granted"; constructor(title) { window.testNotices.push(title); } };
  });
  const holiday = await (await desktop.request.post(base + "/test-only/holiday-alert")).json();
  assert.ok(holiday.silent && !holiday.prompt && holiday.deliveries.held);
  for (const tab of [desktop, phone]) {
    await tab.waitForFunction(() => document.title.startsWith("(1)"));
    assert.equal(await tab.locator(".toast").filter({ hasText: holiday.title }).count(), 0);
    assert.equal(await tab.locator(".long-card:visible").count(), 0);
  }
  assert.deepEqual(await desktop.evaluate(() => window.testNotices), []);
  await desktop.evaluate(() => { delete document.hidden; });
  await phone.goto(base + "/#/alerts");
  await phone.locator(".feed-item").filter({ hasText: holiday.title }).getByText(/全天休市/).waitFor();
  await desktop.waitForFunction(() => !document.title.startsWith("("));

  await desktop.evaluate(() => window.dispatchEvent(new CustomEvent("qp:delivered", { detail: { urgent_failure: "Test delivery issue" } })));
  await desktop.getByText("Test delivery issue").click();
  await desktop.waitForURL("**/#/alerts");
  const now = Date.now(), link = "a".repeat(32);
  const item = (id, minutes, group = "same") => ({ id, title: "Example", body: "Update " + id,
    read_at: "seen", level: "info", symbol: "EXMP", event_group: group, created_at: new Date(now - minutes * 60000).toISOString() });
  const items = [
    ...[7,6].map((id) => ({ ...item(id, 0), title: "Take over now", symbol: null, level: "urgent", portfolio_id: link })),
    item(5, 0), item(4, 12), item(3, 31), item(2, 32, "change"), item(1, 33),
  ];
  items[1].deliveries = { bark: "skipped" };
  for (const [page, lang] of [[phone, "zh"], [desktop, "en"]]) {
    assert.ok((await page.request.put(base + "/api/settings", { data: { reader: { language: lang } } })).ok());
    await page.route("**/api/alerts?limit=100", (route) => route.fulfill({ json: { items, unread: 0 } }));
    await page.route("**/api/intraday/portfolios/positions/" + link, (route) => route.fulfill({ json: {
      id: link, strategy: "example", symbol: "EXMP", day: "2031-01-02", state: "blocked", issue: "unsettled",
      receipt_summary: "Check the original receipt.", account: "0000", left: 1, bought: 1, sold: 0, group: "example",
      children: [{ client: "example-receipt", status: "pending_cancel", side: "buy", qty: 2, filled: 1 }],
    } }));
    await page.goto(base + "/#/alerts");
    await page.reload();
    await page.locator(".feed summary").waitFor();
    assert.equal(await page.locator(".feed-item:visible").count(), 6);
    await page.locator(".feed-item").filter({ hasText: "Update 6" })
      .getByText(lang === "zh" ? /休市日未推送/ : /skipped on a weekend/).waitFor();
    await check(page, "alert-list-" + lang);
    await page.locator(".feed summary").click();
    await page.getByText("Update 4", { exact: true }).waitFor();
    assert.equal(await page.locator(".feed-item:visible").count(), 7);
    await page.locator(".feed-item").first().click();
    await page.getByText(/example-receipt/).waitFor();
    assert.equal(new URL(page.url()).hash, "#/intraday?tab=parallel&position=" + link);
    await check(page, "alert-record-" + lang);
  }
  assert.deepEqual(errors, []);
  assert.equal((await (await fetch(base + "/test-only/broker")).json()).sent.length, 0);
  console.log("OK alerts, sync, grouping and parallel records");
} finally { await browser.close(); }
