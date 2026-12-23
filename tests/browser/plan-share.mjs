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
      event.what = event.outcomes[0].label = "PrivateAccount 98467 股成本 5346.29";
      await route.fulfill({ response, json });
    });
    await page.goto(base + "/#/stock/NVDA?see=plan");
    await page.getByRole("button", { name: /生成分享图|Create share image/ }).first().click();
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
    assert.match(text, lang === "zh" ? /财报/ : /Earnings/);
    assert.doesNotMatch(text, /Account|98467|5346|成本/);
    assert.ok(await modal.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    await page.close();
  }
} finally {
  await browser.close();
}
