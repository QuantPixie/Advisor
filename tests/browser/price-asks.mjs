// Run against a fresh long_card_demo.py only. This fixture's dashboard, model and broker are all fake.
// A price whose consequences the plan leaves to the reader: asked once, answered on the card, and the
// sale an answer calls for is theirs to check and send.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18172);
const marker = await fetch(base + "/test-only/long-card", { redirect: "error" });
assert.deepEqual(await marker.json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const errors = [];
const snapshots = process.env.SCREENSHOTS;
if (snapshots) await mkdir(snapshots, { recursive: true });
const desk = async () => (await (await fetch(base + "/test-only/broker")).json()).sent;
async function preview(page, name) {
  const widths = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".long-card, .review-panel, .review-list, .modal")]
    .filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => [el.className, el.scrollWidth, el.clientWidth]));
  assert.deepEqual(widths, [], name);
  if (snapshots) await page.screenshot({ path: resolve(snapshots, name + ".png"), animations: "disabled" });
  console.log("OK", name);
}
async function visit(width, language, theme, walk) {
  const context = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  page.on("pageerror", (error) => { console.error(error); errors.push(error.message); });
  page.on("response", (r) => { if (r.status() >= 400) errors.push([r.url(), r.status()]); });
  await page.addInitScript((value) => { if (location.protocol === "http:") localStorage.setItem("qp.theme", value); }, theme);
  assert.equal((await page.request.post(base + "/api/login", { data: { password: "demo" } })).status(), 200);
  await page.request.put(base + "/api/settings", { data: { reader: { language } } });
  const seed = async (mode) => {
    await page.goto("about:blank");
    const req = await page.request.post(base + "/test-only/review", { data: { mode } });
    if (!req.ok()) throw new Error(await req.text());
    return (await req.json()).items.filter((item) => item.symbol === "NVDA" && item.status === "due");
  };
  const attention = page.locator(".attention .feed-item").filter({ hasText: "NVDA" });
  const card = page.locator(".long-card");
  const plan = page.locator("#plan");
  const button = (name) => card.getByRole("button", { name });
  try {
    await walk({ page, seed, attention, card, plan, button, zh: language === "zh", suffix: `-${width}-${language}-${theme}` });
  } catch (error) {
    if (snapshots) await page.screenshot({ path: resolve(snapshots, "error.png") });
    console.error(await page.locator("body").innerText().then((s) => s.slice(0, 1500)), errors);
    throw error;
  } finally {
    await context.close();
  }
}
const scenario = (width, language, theme, send = false) => visit(width, language, theme,
  async ({ page, seed, attention, card, plan, button, zh, suffix }) => {
    const before = (await desk()).length;
    assert.deepEqual((await seed("asked")).map((item) => item.step), ["c1"]);
    await page.goto(base + "/");
    assert.match(await attention.first().innerText(), zh ? /正式收盘价 111 美元.*不高于 115 美元/s : /official close.*\$111.*at or below \$115/is);
    await preview(page, "overview" + suffix);
    await attention.first().click();
    await button(zh ? "选定 · 确认退出" : /^Choose · 确认退出$/).waitFor();
    const question = await card.locator(".long-item.open").innerText();
    assert.match(question, /115美元/);
    assert.match(question, zh ? /限价 \$?111\.00，100 股/ : /100 shares with a limit of \$?111\.00/);
    await preview(page, "asked" + suffix);

    // Nothing changes, and the price is watched again.
    await button(zh ? "选定 · 暂不退出" : /^Choose · 暂不退出$/).click();
    await card.locator(".long-done").waitFor();
    assert.match(await card.locator(".long-done").innerText(), zh ? /计划不变.*再次提醒/s : /plan is unchanged.*asked again/is);
    await preview(page, "kept" + suffix);
    await page.goto(base + "/#/stock/NVDA?see=plan");
    await plan.locator(".pg-event").first().click();
    await plan.getByText(zh ? /会再次提醒你决定/ : /asked again when/).first().waitFor();
    assert.doesNotMatch(await plan.innerText(), /不自动核价|Price not checked automatically/);
    await preview(page, "kept-plan" + suffix);

    await seed("asked");
    await page.goto(base + "/#/stock/NVDA?see=plan");
    await plan.locator(".pg-event").first().click();
    await plan.getByText(zh ? /正式收盘价 111 美元/ : /official close/i).first().waitFor();
    await preview(page, "asked-plan" + suffix);
    await plan.locator(".pg-outcome").first().click();
    await plan.getByRole("button", { name: zh ? "选定这个结果" : "Choose this outcome" }).waitFor();
    await preview(page, "asked-outcome" + suffix);
    await page.goto(base + "/");
    await attention.first().click();
    await button(zh ? "选定 · 确认退出" : /^Choose · 确认退出$/).click();
    const review = button(zh ? "核对卖出单" : "Review the sell order");
    await review.waitFor();
    assert.match(await card.innerText(), zh ? /券商还有 1 笔买单没有成交/ : /still open at the broker: 1/);
    await preview(page, "exit" + suffix);
    assert.equal((await desk()).length, before);
    // Left for later, the overview still says that the sale has not been sent, and leads back to it.
    await button(zh ? "稍后处理" : "Later").click();
    await attention.filter({ hasText: zh ? "卖出单还没有提交" : "has not been submitted" }).first().waitFor();
    await preview(page, "unsent" + suffix);
    await attention.first().click();
    await review.click();
    const ticket = page.locator(".modal").last();
    await ticket.waitFor();
    await preview(page, "ticket" + suffix);
    if (send) {
      await ticket.getByRole("button", { name: zh ? /^提交到/ : /^Send to/ }).click();
      const submit = page.getByRole("button", { name: zh ? /^确认提交/ : /^Confirm/ }).last();
      await submit.waitFor();
      await preview(page, "confirm" + suffix);
      assert.equal((await desk()).length, before);
      await submit.click();
      await page.waitForFunction(async (n) => (await (await fetch("/test-only/broker")).json()).sent.length === n, before + 1);
      const sent = (await desk()).at(-1);
      assert.deepEqual([sent.side, Number(sent.qty), Number(sent.limit_price)], ["sell", 100, 111]);
      await card.locator(".long-done").waitFor();
      assert.equal(await review.count(), 0);
      await preview(page, "sent" + suffix);
      await button(zh ? "完成" : "Done").click();
      await attention.first().waitFor({ state: "detached" });
      await preview(page, "settled" + suffix);
    }

    await seed("warned");
    await page.goto(base + "/#/alerts");
    const told = page.locator("a.feed-item").filter({ hasText: "NVDA" }).first();
    assert.match(await told.innerText(), /115/);
    await preview(page, "warned-alert" + suffix);
    await told.click();
    const draft = button(zh ? "拟一张卖出单" : "Draft a sell order");
    await draft.waitFor();
    assert.match(await card.innerText(), zh ? /由你决定/ : /up to you/);
    await preview(page, "warned" + suffix);
    await draft.click();
    await page.locator(".modal").last().waitFor();
    await preview(page, "warned-ticket" + suffix);
  });
/** A sale put off is that of one answer, and an answer changed elsewhere takes its ticket with it. */
const second = (width, theme) => visit(width, "zh", theme, async ({ page, seed, attention, card, plan, button, suffix }) => {
  const review = button("核对卖出单");
  const ticket = page.locator(".modal").last();
  const said = page.getByText("这个决定已在别处更改，卖出单不再有效。");
  /** The answer given elsewhere, or taken back there. */
  const elsewhere = async (outcome) => {
    const { plan: { advisory_id } } = await (await page.request.get(base + "/api/stocks/NVDA?card=true")).json();
    const given = await page.request.post(base + "/api/stocks/NVDA/plan/events/c1", { data: { outcome, advisory_id } });
    assert.equal(given.status(), 200);
  };
  const outcome = async () => {
    await page.goto(base + "/#/stock/NVDA?see=plan");
    await plan.locator(".pg-event").first().click();
    await plan.locator(".pg-outcome").first().click();
  };
  await seed("asked");
  await page.goto(base + "/");
  await attention.first().click();
  await button("选定 · 确认退出").click();
  await button("暂不卖出").click();
  await button("完成").click();
  await attention.first().waitFor({ state: "detached" });
  // From the plan the sale is offered again, however it was put off.
  await outcome();
  await plan.getByRole("button", { name: "核对卖出单" }).click();
  await review.waitFor();
  await button("暂不卖出").click();
  await button("完成").click();
  await plan.getByRole("button", { name: "撤回这个结果" }).click();
  await plan.getByRole("button", { name: "选定这个结果" }).click();
  await review.waitFor();
  await preview(page, "offered-again" + suffix);
  await review.click();
  await ticket.waitFor();
  await elsewhere(null);
  await ticket.waitFor({ state: "detached" });
  await said.waitFor();
  await button("选定 · 确认退出").waitFor();
  await preview(page, "taken-back" + suffix);

  // Given anew before this page has looked again: the ticket was drafted for the answer before.
  await button("选定 · 确认退出").click();
  await review.click();
  await ticket.waitFor();
  await said.waitFor({ state: "detached" });
  let look;
  const looking = new Promise((resolve) => { look = resolve; });
  const stock = (url) => url.pathname === "/api/stocks/NVDA";
  await page.route(stock, async (route) => { await looking; await route.continue(); });
  await page.waitForTimeout(1100);  // an answer is told from the one before it by the second it was given in
  await elsewhere(null);
  await elsewhere("a");
  look();
  await ticket.waitFor({ state: "detached" });
  await said.waitFor();
  await page.unroute(stock);
  await review.click();
  await ticket.waitFor();
  await said.waitFor({ state: "detached" });
  // Its sale is put off in another tab.
  const tab = await page.context().newPage();
  await tab.goto(base + "/");
  await tab.locator(".attention .feed-item").filter({ hasText: "NVDA" }).first().click();
  await tab.locator(".long-card").getByRole("button", { name: "暂不卖出" }).click();
  await ticket.waitFor({ state: "detached" });
  await said.waitFor();
  assert.equal(await review.count(), 0);
  await tab.close();

  // Another event has ended the question: nothing is left to choose, and the plan says so.
  assert.deepEqual(await seed("ended"), []);
  await page.goto(base + "/#/stock/NVDA?see=plan");
  await plan.locator(".pg-event").first().click();
  await plan.getByText("计划里的结束条件已出现，不再核对这个价位。").first().waitFor();
  assert.match(await plan.innerText(), /已停止核价/);
  assert.doesNotMatch(await plan.innerText(), /到价只提醒你决定/);
  assert.equal(await plan.getByRole("button", { name: /^选定/ }).count(), 0);
  await preview(page, "ended-plan" + suffix);
  await plan.locator(".pg-outcome").first().click();
  await preview(page, "ended-outcome" + suffix);
  assert.equal(await plan.getByRole("button", { name: /^选定/ }).count(), 0);

  // What else the plan asks for, and that there is nothing to sell, is said wherever it can be chosen.
  await seed("beside");
  await outcome();
  const choice = plan.locator(".plan-detail");
  await choice.getByText("市场未同步下跌").waitFor();
  assert.match(await choice.innerText(), /正式收盘价 111 美元.*当前没有可以卖出的股份/s);
  await preview(page, "beside-outcome" + suffix);
  await plan.locator(".pg-event").first().click();
  await choice.getByText("市场未同步下跌").waitFor();
  await preview(page, "beside-event" + suffix);
  await page.goto(base + "/");
  await attention.first().click();
  await card.getByText("市场未同步下跌").waitFor();
  assert.match(await card.innerText(), /当前没有可以卖出的股份/);
  await preview(page, "beside-card" + suffix);
});
try {
  await second(1280, "light");
  await second(390, "dark");
  await scenario(1280, "zh", "light");
  await scenario(390, "zh", "dark");
  await scenario(390, "en", "light");
  await scenario(1280, "en", "dark", true);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
