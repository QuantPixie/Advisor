// Use a fresh first_run_demo.py dashboard: a new data directory with nothing connected.
import assert from "node:assert/strict";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18820);
const marker = async () => (await fetch(base + "/test-only/first-run", { redirect: "error" })).json();
assert.deepEqual(await marker(), { isolated: true, trading: false });
const post = (path, body = {}) => fetch(base + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const errors = [];
const open = async (width, theme) => {
  const context = await browser.newContext({ viewport: { width, height: 844 } });
  const page = await context.newPage();
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("response", (reply) => { if (reply.status() >= 500) errors.push(`${reply.status()} ${reply.url()}`); });
  page.on("framenavigated", () => assert.ok(!page.url().includes("settings"), "the guide never leaves for Settings"));
  page.setDefaultTimeout(15000);
  await page.addInitScript((mode) => localStorage.setItem("qp.theme", mode), theme);
  return page;
};
const check = async (page, name) => {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + " fits its width");
  if (process.env.SCREENSHOTS) await page.screenshot({ path: `${process.env.SCREENSHOTS}/${name}.png`, fullPage: true });
};
const focused = (page, id) => page.waitForFunction((wanted) => document.activeElement?.id === wanted, id);
// By keyboard alone: Tab until the named control is reached, then Enter.
const press = async (page, name) => {
  for (let i = 0; i < 80; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => (document.activeElement?.getAttribute("aria-label") || document.activeElement?.textContent || "").trim());
    if (at === name) return page.keyboard.press("Enter");
  }
  assert.fail(`${name} cannot be reached by keyboard`);
};

try {
  // A desktop in Chinese, by keyboard, from nothing to the first plan, with prices connected on the way.
  const desk = await open(1280, "light");
  const asked = [];
  desk.on("request", (request) => { if (/analyze$|first-plan$/.test(request.url())) asked.push(request.url().split("/").at(-1)); });
  await desk.goto(base + "/");
  await desk.locator(".guide").waitFor();
  assert.equal(await desk.locator(".guide-step.current #guide-stocks").count(), 1);
  assert.match(await desk.locator(".example-plan").innerText(), /虚构[\s\S]*卖出 8 股[\s\S]*不用动[\s\S]*加买 6 股[\s\S]*2\.7%/);
  assert.equal(await desk.getByRole("combobox", { name: "添加股票" }).count(), 1);
  await check(desk, "guide-1-desktop-light-zh");
  await press(desk, "加入 NVDA");
  await focused(desk, "guide-model");
  await desk.getByText("uv run advisor opencodex install").waitFor();
  await check(desk, "guide-2-absent");
  await post("/test-only/proxy", { state: "signed-out" });
  await press(desk, "重新检测");
  const sign = desk.getByRole("link", { name: "登录模型账号" });
  assert.equal(await sign.getAttribute("href"), "http://localhost:10100/");
  await check(desk, "guide-2-signed-out");
  await post("/test-only/proxy", { state: "ready" });  // signed in to in the other tab: noticed without a click
  await desk.getByRole("button", { name: "测试并使用" }).waitFor();
  await check(desk, "guide-2-ready");
  await press(desk, "测试并使用");
  await focused(desk, "guide-data");
  await check(desk, "guide-3-desktop");
  await press(desk, "连接券商");
  const drawer = desk.getByRole("dialog", { name: "连接券商" });
  await drawer.getByRole("heading", { name: "先设访问密码" }).waitFor();
  await drawer.getByText("券商账户", { exact: true }).waitFor();
  await check(desk, "guide-3-broker");
  await drawer.getByLabel("设置访问密码").fill("a-long-password");
  await desk.keyboard.press("Enter");
  await drawer.getByRole("heading", { name: "先设访问密码" }).waitFor({ state: "detached" });
  await desk.keyboard.press("Escape");
  await drawer.waitFor({ state: "detached" });
  await press(desk, "连接行情");
  const prices = desk.getByRole("dialog", { name: "连接行情" });
  await prices.locator("summary", { hasText: "Alpaca" }).first().click();
  await prices.getByLabel("Key ID").first().fill("PKEXAMPLE");
  await prices.getByLabel("Secret Key").first().fill("example-secret");
  await check(desk, "guide-3-market");
  await prices.getByRole("button", { name: "保存", exact: true }).click();
  await desk.locator("#guide-plan").waitFor();
  await desk.keyboard.press("Escape");
  await desk.getByText("NVDA 的第一份计划写好了").waitFor();
  await check(desk, "guide-4-desktop");
  assert.ok(asked.length && !asked.includes("analyze"), "the page leaves it to the server to ask once");
  assert.equal((await marker()).trading, false, "the guide never switches orders on");
  await press(desk, "查看计划");
  await desk.waitForURL("**/#/stock/NVDA?see=plan");
  await desk.goto(base + "/#/");
  await desk.locator(".watchlist-card").waitFor();
  assert.equal(await desk.locator(".guide").count(), 0, "done, it stays away");
  assert.equal(await desk.locator(".example-plan").count(), 0);

  // Somebody whose dashboard already works never meets it, and nothing is looked for on their behalf.
  const old = await open(1280, "dark");
  await old.request.post(base + "/api/login", { data: { password: "a-long-password" } });
  let looked = 0;
  old.on("request", (request) => { looked += request.url().includes("/api/setup"); });
  await old.goto(base + "/");
  await old.locator(".watchlist-card").waitFor();
  assert.equal(await old.locator(".guide").count(), 0);
  assert.equal(looked, 0);
  await old.getByRole("link", { name: "使用引导" }).click();
  await old.locator(".guide").waitFor();
  await check(old, "guide-reopened-dark");
  await old.getByRole("button", { name: "关闭引导" }).click();
  await old.locator(".guide").waitFor({ state: "detached" });
  await old.reload();
  await old.locator(".watchlist-card").waitFor();
  assert.equal(await old.locator(".guide").count(), 0);

  // A phone in English and the dark theme: closed and opened again, a model already there, prices skipped.
  await post("/test-only/reset");
  await post("/test-only/proxy", { state: "ready" });
  const phone = await open(390, "dark");
  await phone.request.post(base + "/api/login", { data: { password: "a-long-password" } });
  assert.ok((await phone.request.put(base + "/api/settings", { data: { reader: { language: "en" } } })).ok());
  await phone.goto(base + "/");
  await phone.locator(".guide").waitFor();
  assert.doesNotMatch(await phone.locator(".guide").innerText(), /[一-鿿]/);
  assert.doesNotMatch(await phone.locator(".example-plan").innerText(), /[一-鿿]/);
  await phone.getByText("A model is already available on this machine.").waitFor();
  await check(phone, "guide-1-phone-dark-en");
  await phone.getByRole("button", { name: "Close guide" }).click();
  await phone.locator(".guide").waitFor({ state: "detached" });
  await phone.locator(".mobile-menu-btn").click();
  await phone.getByRole("link", { name: "Setup guide" }).click();
  await phone.locator(".guide").waitFor();
  await phone.getByRole("button", { name: "Add AAPL" }).click();
  await phone.getByRole("button", { name: "Test and use" }).click();
  await phone.getByRole("button", { name: "Skip for now" }).waitFor();
  await check(phone, "guide-3-phone-dark-en");
  await phone.getByRole("button", { name: "Skip for now" }).click();
  await phone.getByText("The first plan for AAPL is ready").waitFor();
  await check(phone, "guide-4-phone-dark-en");
  await phone.getByRole("link", { name: "View plan" }).click();
  await phone.waitForURL("**/#/stock/AAPL?see=plan");
  assert.equal((await marker()).trading, false);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
