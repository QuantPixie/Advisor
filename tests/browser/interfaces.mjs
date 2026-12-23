// Exercise both private surfaces against the offline fixture. Never print a token or save it in a screenshot.
import assert from "node:assert/strict";
import { resolve } from "node:path";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2]);
assert.deepEqual(await (await fetch(base + "/test-only/long-card", { redirect: "error" })).json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
try {
  for (const [width, lang, theme] of [[390, "zh", "light"], [390, "en", "dark"], [1280, "zh", "dark"], [1280, "en", "light"]]) {
    const page = await browser.newPage({ viewport: { width, height: 860 } });
    page.setDefaultTimeout(12000);
    const check = async (part) => {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), part);
      if (process.env.SCREENSHOTS) await page.screenshot({ path: resolve(process.env.SCREENSHOTS, part+width+lang+".png") });
    };
    assert.ok((await page.request.post(base + "/api/login", { data: { password: "demo" } })).ok());
    assert.ok((await page.request.put(base + "/api/settings", { data: { reader: { language: lang } } })).ok());
    await page.addInitScript((v) => localStorage.setItem("qp.theme", v), theme);
    await page.goto(base + "/#/settings?group=trading");
    await page.getByPlaceholder(/令牌名称|Token name/).fill("fixture");
    await check("tokens");
    await page.getByRole("button", { name: /创建只读令牌|Create read-only token/ }).click();
    const field = page.locator("input[readonly]").filter({ visible: true }).first();
    const auth = { Authorization: "Bearer " + await field.inputValue() };
    const feed = () => page.request.get(base + "/api/open/v1/plans", { headers: auth });
    assert.equal((await feed()).status(), 200);
    await page.getByRole("button", { name: /隐藏令牌|hide token/ }).click();
    await page.getByRole("button", { name: /吊销令牌|Revoke token/ }).click();
    await page.getByText("fixture", { exact: true }).waitFor({ state: "detached" });
    assert.equal((await feed()).status(), 401);
    await page.goto(base + "/#/activity");
    await page.locator("form input[maxlength='15']").fill("nvda");
    await check("audit");
    const file = page.waitForEvent("download");
    await page.getByRole("button", { name: /下载审计包|Download archive/ }).click();
    const download = await file;
    assert.match(download.suggestedFilename(), /^NVDA-.*\.zip$/);
    assert.equal(await download.failure(), null);
    await page.close();
    console.log("OK", width, lang, theme);
  }
} finally {
  await browser.close();
}
