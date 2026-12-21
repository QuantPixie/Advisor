// Run against a fresh long_card_demo.py only. No model or external data is required.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18376);
const flag = await fetch(base + "/test-only/long-card", { redirect: "error" });
assert.deepEqual(await flag.json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
const errors = [];
const shots = process.env.SCREENSHOTS;
if (shots) await mkdir(shots, { recursive: true });
async function check(page, name) {
  await page.evaluate(() => document.fonts.ready);
  const overflow = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(
    ".modal,.event-estimate,.event-controls,.event-editor,.events-page,.event-quote,.event-rate,.event-item"
  )].filter((node) => node.scrollWidth > node.clientWidth + 1).map((node) => [node.className, node.scrollWidth, node.clientWidth]));
  assert.deepEqual(overflow, [], name + " horizontal overflow");
  if (shots) {
    for (const toast of await page.locator(".toasts .toast").all()) await toast.evaluate((el) => el.click()).catch(() => {});
    await page.screenshot({ path: shots + "/" + name + ".png" });
  }
  console.log("OK", name);
}
try {
  for (const [width, lang] of [[1280, "zh"], [390, "zh"], [1280, "en"], [390, "en"]]) {
    const name = "events-" + lang + "-" + width;
    const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 } });
    page.setDefaultTimeout(7500);
    page.on("pageerror", (err) => errors.push(err.message));
    page.on("response", (r) => { if (r.status() >= 400) errors.push([r.url(), r.status()]); });
    await page.addInitScript((theme) => localStorage.setItem("qp.theme", theme), width === 390 ? "dark" : "light");
    const api = page.request;
    assert.ok((await api.post(base + "/api/login", { data: { password: "demo" } })).ok());
    assert.equal((await (await api.get(base + "/api/event-monitors")).json()).demo, true);
    const paid = width === 390;
    assert.ok((await api.put(base + "/api/settings", { data: { reader: { language: lang },
      events: { enabled: false, automatic: false, paid, daily_cents: 500, brave_api_key: paid ? "test-demo-only" : "" } } })).ok());
    await page.goto(base + "/#/events");
    await page.locator(".events-page").waitFor();
    await page.locator(".events-page .card a[href*='group=events']").first().click();
    const enable = page.getByRole("checkbox", { name: lang === "zh" ? "启用事件监测" : "Enable event monitoring", exact: true });
    await enable.waitFor({ state: "attached" });
    await enable.locator("..").click();
    await page.locator(".settings-page .card:visible input[type=number]").first().fill("3.50");
    await page.locator(".settings-page .card:visible input[type=number]").first().blur();
    await check(page, name + "-settings");
    const saved = page.waitForResponse((r) => r.url().endsWith("/api/settings") && r.request().method() === "PUT");
    await page.locator(".settings-page .card:visible button.primary").first().click();
    assert.equal((await (await saved).json()).events.daily_cents, 350);
    await page.locator(".settings-page .card:visible a[href='#/events']").first().click();
    const title = "US CPI " + width + lang;
    await page.locator(".events-page .page-head button").click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("input[maxlength='160']").fill(title);
    await dialog.locator("input[maxlength='10']").fill("NVDA");
    await dialog.locator("input[maxlength='180']").fill("US CPI BLS");
    await dialog.locator(".event-choices label").nth(5).click();
    await dialog.locator(".event-choices label").nth(8).click();
    await dialog.locator(".event-estimate").waitFor();
    if (paid) {
      assert.match(await dialog.locator(".event-estimate").innerText(), /\$0\.24/);
      assert.doesNotMatch(await page.locator("body").innerText(), /test-demo-only/);
    }
    await check(page, name + "-editor");
    await dialog.locator("button[type=submit]").scrollIntoViewIfNeeded();
    await check(page, name + "-quote");
    await dialog.locator("button[type=submit]").click();
    const row = page.locator(".event-item").filter({ hasText: title });
    await row.waitFor();
    await row.locator("summary").first().click();
    await check(page, name + "-overview");
    await row.locator(".event-row-actions button").last().click();
    await row.getByRole("button", { name: lang === "zh" ? "恢复监测" : "Resume monitor" }).waitFor();
    await row.locator(".event-row-actions button").last().click();
    await row.getByRole("button", { name: lang === "zh" ? "暂停" : "Pause" }).waitFor();
    await row.locator(".event-row-actions button").first().click();
    await dialog.locator("select").selectOption("900");
    await dialog.locator("button[type=submit]").click();
    await dialog.waitFor({ state: "hidden" });
    const summary = await (await api.get(base + "/api/event-monitors")).json();
    assert.equal(summary.items.find((r) => r.spec.what === title).spec.recipe.interval, 900);
    if (paid) assert.equal(summary.items.find((r) => r.spec.what === title).estimate.daily_usd, 0.48);
    assert.equal(summary.calls, 0);
    assert.equal(summary.demo, true);
    assert.equal(summary.active, false);
    assert.equal((await (await api.get(base + "/test-only/broker")).json()).sent.length, 0);
    await page.goto(base + "/#/stock/NVDA?watch=c1");
    await page.locator(".event-watch .event-estimate").first().waitFor();
    await page.locator(".event-watch a[href*='advisory=']").first().click();
    await dialog.locator("input[maxlength='160']").waitFor();
    assert.ok(await dialog.locator("input[maxlength='160']").isDisabled());
    await check(page, name + "-plan");
    await page.close();
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
