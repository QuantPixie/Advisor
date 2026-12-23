import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2]);
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
try {
  for (const lang of ["zh", "en"]) for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    page.setDefaultTimeout(8000);
    assert.ok((await page.request.post(base + "/api/login", { data: { password: "demo" } })).ok());
    assert.ok((await page.request.put(base + "/api/settings", { data: { reader: { language: lang } } })).ok());
    await page.addInitScript((theme) => {
      localStorage.setItem("qp.theme", theme);
      window.printed = [];
      const original = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (...args) {
        if (this.canvas.width === 1080) window.printed.push(args[0]);
        return original.apply(this, args);
      };
    }, width === 390 ? "dark" : "light");
    await page.route("**/api/stocks/NVDA", async (route) => {
      const response = await route.fetch(), json = await response.json();
      Object.assign(json.plan, { shares: 98467, average_cost: 5346.29, account: "PrivateAccount" });
      const event = json.plan.graph.events[0];
      event.at = "2027-02-04 16:30";
      event.due = "2027-02-05T16:00:00Z";
      event.what = event.outcomes[0].label = "PrivateAccount 98467 股成本 5346.29";
      await route.fulfill({ response, json });
    });
    await page.goto(base + "/#/stock/NVDA?see=plan");
    const open = page.getByRole("button", { name: /生成分享图|Create share image/ }).first();
    await open.waitFor();
    const writes = [];
    page.on("request", (request) => {
      if (request.method() !== "GET") writes.push(request.url());
    });
    await open.click();
    const modal = page.getByRole("dialog", { name: /分享图预览|Image preview/ });
    await modal.getByText(/PrivateAccount/).first().waitFor();
    const input = modal.locator("input:not([type=checkbox])").first();
    const download = modal.getByRole("button", { name: /PNG/ });
    await input.fill("Account 98467");
    assert.ok(await download.isDisabled());
    await input.fill(lang === "zh" ? "财报" : "Earnings");
    await modal.getByRole("checkbox").click();
    const [file] = await Promise.all([page.waitForEvent("download"), download.click()]);
    const png = await readFile(await file.path());
    assert.equal(png.readUInt32BE(16), 1080);
    assert.equal(png.readUInt32BE(20), 1350);
    const text = (await page.evaluate(() => window.printed)).join(" ");
    assert.match(text, /QuantPixie™/);
    assert.match(text, /50%/);
    assert.match(text, /2027-02-04/);
    assert.match(text, /2027-02-05/);
    assert.match(text, lang === "zh" ? /财报/ : /Earnings/);
    assert.doesNotMatch(text, /Account|98467|5346|成本/);
    assert.ok(await modal.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    assert.deepEqual(writes, []);
    await page.goto(base + "/#/activity");
    const review = page.locator(".card").filter({ hasText: /按没按计划做|How orders matched/ }).first();
    await review.locator(".card-toggle").click();
    await review.getByRole("button", { name: /触发|Triggered/ }).click();
    await review.locator("summary").first().click();
    await review.getByText(/原计划 #|Original plan #/).first().waitFor();
    assert.ok(await review.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    const verified = page.waitForResponse((res) => res.url().includes("/execution-review?") && res.url().includes("verify=true"));
    await review.getByRole("button", { name: /核对订单结果|Check order status/ }).click();
    assert.ok((await verified).ok());
    await review.getByRole("button", { name: /部分成交|Partly filled/ }).click();
    await review.getByRole("button", { name: /被拒或未发出|Rejected or not sent/ }).click();
    await review.locator("input").fill("2020-02");
    await review.getByRole("button", { name: /触发 · 0|Triggered · 0/ }).waitFor();
    await page.close();
  }
} finally {
  await browser.close();
}
