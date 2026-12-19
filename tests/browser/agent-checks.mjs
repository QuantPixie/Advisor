// Run against a fresh long_card_demo.py only. This fixture's dashboard, model and broker are all fake.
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
  const widths = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".long-card, .review-panel, .review-list")]
    .filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => [el.className, el.scrollWidth, el.clientWidth]));
  assert.deepEqual(widths, [], name);
  if (snapshots) await page.screenshot({ path: resolve(snapshots, name + ".png"), animations: "disabled" });
  console.log("OK", name);
}
async function scenario(width, language, theme, send = false) {
  const context = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  page.on("pageerror", (error) => { console.error(error); errors.push(error.message); });
  page.on("response", (r) => { if (r.status() >= 400) errors.push([r.url(), r.status()]); });
  await page.addInitScript((value) => { if (location.protocol === "http:") localStorage.setItem("qp.theme", value); }, theme);
  assert.equal((await page.request.post(base + "/api/login", { data: { password: "demo" } })).status(), 200);
  await page.request.put(base + "/api/settings", { data: { reader: { language } } });
  const seed = async (mode) => {
    const req = await page.request.post(base + "/test-only/review", { data: { mode } });
    if (!req.ok()) throw new Error(await req.text());
    const { items } = await req.json();
    return items.filter((item) => item.symbol === "NVDA" && item.status === "due");
  };
  const attention = page.locator(".attention .feed-item").filter({ hasText: "NVDA" });
  const card = page.locator(".long-card");
  const lang = language === "zh";
  const suffix = `-${width}-${language}-${theme}`;
  try {
    assert.equal((await seed("gap")).length, 0);
    await page.goto(base + "/");
    const progress = page.locator(".attention .review-progress");
    await progress.locator("summary").click();
    await progress.locator(".feed-item").filter({ hasText: "NVDA" }).click();
    await card.locator(".review-panel").filter({ hasText: "尚未取得本季度主场电话会问答原文" }).first().waitFor();
    assert.equal(await card.locator(".review-action:visible button").count(), 0);
    await preview(page, "progress" + suffix);
    await page.goto(base + "/#/stock/NVDA?see=plan");
    const gap = page.locator("#plan .review-panel").filter({ hasText: "尚未取得本季度主场电话会问答原文" }).first();
    await gap.waitFor();
    await gap.scrollIntoViewIfNeeded();
    assert.match(await gap.innerText(), /下次检查|Next check/);
    assert.equal(await gap.getByRole("button").count(), 0);
    await preview(page, "waiting" + suffix);
    await page.goto("about:blank");
    assert.deepEqual((await seed("transcript")).map((item) => item.step), ["c1"]);
    await page.goto(base + "/");
    await attention.first().click();
    const source = card.locator(".review-transcript:visible").first();
    await source.waitFor();
    assert.match(await source.innerText(), lang ? /主场问答 · 1 轮/ : /Main call Q&A · 1/);
    assert.match(await source.innerText(), lang ? /第三方实录/ : /Third-party transcript/);
    const check = card.locator(".closing-proof:visible").first();
    await check.waitFor();
    assert.match(await check.innerText(), /Alpaca SIP/);
    assert.match(await check.innerText(), /110\.00.*95\.00.*80/);
    const link = source.getByRole("link", { name: /Stock Analysis · Quartr/ });
    assert.equal(await link.getAttribute("href"), "https://example.invalid/transcript/");
    assert.equal(await link.getAttribute("rel"), "noopener noreferrer");
    await source.scrollIntoViewIfNeeded();
    await preview(page, "transcript" + suffix);
    const evidence = card.locator(".long-item.open .review-panel .ticket-basis").first();
    await evidence.locator("summary").click();
    assert.match(await evidence.innerText(), /Sam \(CFO\).*We see stronger demand/);
    await preview(page, "answers" + suffix);
    assert.deepEqual(await desk(), []);
    await page.goto("about:blank");
    await seed("closing");
    await page.goto(base + "/");
    await attention.first().click();
    await card.getByRole("button", { name: lang ? "按建议更新计划" : "Apply recommendation" }).click();
    await card.locator(".long-done").waitFor();
    await page.goto(base + "/#/stock/NVDA?see=plan");
    const approved = page.locator("#plan .closing-proof:visible").first();
    await approved.waitFor();
    await approved.scrollIntoViewIfNeeded();
    assert.match(await approved.innerText(), /110\.00.*95\.00.*80/);
    assert.deepEqual(await desk(), []);
    await preview(page, "approved-closes" + suffix);
    await page.goto("about:blank");
    assert.deepEqual((await seed("earnings")).map((item) => item.step), ["c1"]);
    await page.goto(base + "/");
    await attention.first().getByText(lang ? "审批建议" : "Review proposal").waitFor();
    assert.match(await attention.first().innerText(), /保留现有仓位/);
    await preview(page, "pending" + suffix);
    // A slow broker cannot delay the finding, and an incomplete card cannot ask for approval.
    const orders = /\/api\/stocks\/NVDA\/orders\?card=true$/;
    let release;
    const waiting = new Promise((resolve) => { release = resolve; });
    await page.route(orders, async (route) => { await waiting; await route.continue(); });
    await attention.first().click();
    const apply = card.getByRole("button", { name: lang ? "按建议更新计划" : "Apply recommendation" });
    try {
      const first = card.locator(".long-finding");
      await first.waitFor();
      assert.match(await first.innerText(), /需求走强/);
      assert.match(await first.innerText(), /保留现有仓位/);
      assert.equal(await apply.count(), 0);
      assert.equal(await first.getByRole("button").count(), 0);
      await preview(page, "reading" + suffix);
    } finally {
      release();
    }
    await apply.waitFor();
    await page.unroute(orders);
    assert.equal(await card.locator(".long-finding").count(), 0);
    assert.match(await card.innerText(), /需求走强/);
    assert.match(await card.innerText(), /保留现有仓位/);
    await preview(page, "earnings" + suffix);
    const keep = card.getByRole("button", { name: lang ? "维持原计划" : "Keep current plan" });
    await keep.waitFor();
    if (width < 600) await keep.click();
    else await apply.click();
    await card.locator(".long-done").waitFor();
    if (width < 600) assert.match(await card.locator(".long-done").innerText(), /已维持原计划|Kept the current plan/);
    assert.deepEqual(await desk(), []);
    await page.goto("about:blank");
    if (lang && width < 600) {
      // A suggestion is due in the UI, even when the underlying checkpoint has no stored step.
      // An explicit correction must compare the same status and may never send an order.
      await seed("orders");
      await page.goto(base + "/");
      await attention.first().click();
      await apply.waitFor();
      assert.match(await card.innerText(), /1 笔买单还有 8 股未成交/);
      assert.match(await card.innerText(), /更新计划不会撤销券商挂单/);
      await card.locator(".long-item.open").getByText("更正或补充结果", { exact: true }).click();
      await card.getByRole("button", { name: "确认结果 · 需求不变" }).click();
      await card.locator(".long-done").waitFor();
      assert.match(await card.locator(".long-done").innerText(), /需求不变/);
      assert.deepEqual(await desk(), []);
      await page.goto("about:blank");
    }
    assert.deepEqual((await seed("quarter")).map((item) => item.step), ["c1"]);
    await page.goto(base + "/");
    await attention.first().click();
    await card.locator(".review-panel .ticket-basis summary").first().click();
    await card.locator(".review-company").first().waitFor();
    assert.match(await card.innerText(), /19.999%/);
    assert.match(await card.innerText(), /2030Q3/);
    await preview(page, "quarter" + suffix);
    await page.goto("about:blank");
    assert.deepEqual((await seed("split")).map((item) => item.step), ["v1"]);
    await page.goto(base + "/");
    await attention.first().click();
    const approve = card.getByRole("button", { name: lang ? "批准分仓并预览订单" : "Approve split and preview order" });
    await approve.waitFor();
    assert.equal(await approve.count(), 1);
    assert.deepEqual(await card.locator(".review-amounts:visible b").allTextContents(), ["30", "30", "40"]);
    await preview(page, "split" + suffix);
    await approve.click();
    const submit = page.getByRole("button", { name: lang ? "确认提交" : "Confirm and send", exact: true });
    await submit.waitFor();
    await preview(page, "preview" + suffix);
    assert.deepEqual(await desk(), []);
    if (send) {
      await submit.click();
      await page.waitForFunction(async () => (await (await fetch("/test-only/broker")).json()).sent.length === 1);
      const [sent] = await desk();
      assert.equal(sent.side, "sell");
      assert.equal(Number(sent.qty), 30);
      assert.equal(Number(sent.limit_price), 111);
    } else {
      await page.keyboard.press("Escape");
      await submit.waitFor({ state: "detached" });
      assert.deepEqual(await desk(), []);
      await page.goto(base + "/#/stock/NVDA?see=plan");
      const action = page.locator("#plan .review-panel.actionable");
      await action.waitFor();
      const original = page.locator("#plan details").filter({ hasText: "人工核对交易仓与底仓" }).last();
      assert.equal(await original.evaluate((d) => d.open), false);
      assert.doesNotMatch(await page.locator("#plan").innerText(), /人工核对交易仓与底仓/);
      await original.locator("summary").first().click();
      assert.match(await original.innerText(), /人工核对交易仓与底仓/);
      await original.locator("summary").first().click();
      await action.scrollIntoViewIfNeeded();
      await preview(page, "stock" + suffix);
    }
  } catch (error) {
    if (snapshots) await page.screenshot({ path: resolve(snapshots, "error.png") });
    console.error(await page.locator("body").innerText().then((s) => s.slice(0, 950)), errors);
    throw error;
  } finally {
    await context.close();
  }
}
try {
  await scenario(1280, "zh", "light");
  await scenario(390, "zh", "dark");
  await scenario(390, "en", "light");
  await scenario(1280, "en", "dark", true);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
