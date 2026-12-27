// Start with uv run python tests/browser/long_card_demo.py 18172 in a separate terminal, then
// node tests/browser/long-card.mjs 18172. The dashboard is disposable: the real API over a stand-in
// broker, a fake model and temporary data. Each run needs a dashboard started fresh.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const screenshots = process.env.SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18172);
const marker = await fetch(base + "/test-only/long-card", { redirect: "error" });
assert.deepEqual(await marker.json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const errors = [];
const desk = async () => (await fetch(base + "/test-only/broker")).json();
const post = async (path, body) => (await fetch(base + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
const armed = async () => (await desk()).standing.filter((row) => row.status === "armed");

async function open(width, lang = "zh", theme = "light") {
  const user = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 } });
  const page = await user.newPage();
  page.setDefaultTimeout(10000);
  assert.equal((await page.request.post(base + "/api/login", { data: { password: "demo" } })).status(), 200);
  assert.equal((await page.request.put(base + "/api/settings", { data: { reader: { language: lang } } })).status(), 200);
  page.on("pageerror", (error) => { console.error(error); errors.push(error.message); });
  page.on("response", (response) => { if (response.status() >= 400) errors.push(response.url() + " " + response.status()); });
  await page.addInitScript((chosen) => localStorage.setItem("qp.theme", chosen), theme);
  return page;
}
async function check(page, name) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name + ": the page is wider than the screen");
  const card = page.locator(".long-card");
  if (await card.count()) {
    assert.equal(await card.evaluate((node) => node.scrollWidth <= node.clientWidth + 1), true, name + ": the card is wider than itself");
    const box = await card.boundingBox(), view = page.viewportSize();
    assert.ok(box.x >= 0 && box.x + box.width <= view.width + 1 && box.y >= 0 && box.y + box.height <= view.height + 1, name + ": the card leaves the screen");
  }
  if (screenshots) await page.screenshot({ path: resolve(screenshots, name + ".png"), animations: "disabled" });
  console.log("OK", name);
}
const card = (page) => page.getByRole("dialog", { name: /NVDA|AAPL/ }).first();
const item = (page, key) => page.locator(`.long-item[data-item="${key}"]`);
const confirmSend = (page) => page.locator(".long-card").getByRole("button", { name: /^(确认提交|Confirm and send)$/ });
const confirmAhead = (page) => page.locator(".long-card").getByRole("button", { name: /^(确认预授权|Confirm in advance)$/ });
// Key by key, as a reader types: setting the value in one go passes over a field that spoils what is typed.
const type = async (field, text) => {
  await field.press("ControlOrMeta+a");
  await field.pressSequentially(text);
  assert.equal(await field.inputValue(), text);
};

// Simulate the optional filing reader separately. The card must never start a model on arrival.
async function disclosure(page, width) {
  const endpoint = "**/api/stocks/NVDA/event-watch**";
  const calls = [], spec = { form: "8-K", period: "", due: "2027-01-08" };
  const view = /\/api\/stocks\/NVDA(?:\?card=true)?$/;
  let watches = [], advisory;
  await page.route(view, async (route) => {
    const data = await (await route.fetch()).json();
    data.plan.graph.events[0].filing_form = spec.form;
    advisory = data.plan.advisory_id;
    return route.fulfill({ json: data });
  });
  await page.route(endpoint, async (route) => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.endsWith("/event-watch")) return route.fulfill({ json: { watches, cik: 1, blocked_reason: "" } });
    if (request.method() === "DELETE") {
      calls.push("revoke");
      watches = [];
      return route.fulfill({ json: { ok: true } });
    }
    if (url.pathname.endsWith("/draft")) {
      assert.equal(url.searchParams.get("event_id"), "c1");
      return route.fulfill({ json: { spec, days: 7, fresh_seconds: 180, orders: {
        a: null, b: { side: "sell", sell_pct: 50, limit_price: 110 },
      } } });
    }
    const body = request.postDataJSON();
    calls.push(url.pathname.split("/").pop());
    if (url.pathname.endsWith("/authorise")) {
      assert.deepEqual(body, { confirmation: "trial-order", confirmed: true });
      watches = [{ id: 9, advisory_id: advisory, event_id: "c1", status: "armed", paper: true, spec, source: "sec_event",
        what: "季度财报", question: "收入高于指引吗？", expires_at: "2027-01-08T20:00:00Z", checks: { items: [], table: [], beyond: [] },
        outcomes: [{ key: "a", label: "是" }, { key: "b", label: "否" }], orders: [] }];
      return route.fulfill({ json: { watches } });
    }
    assert.equal(body.event_id, "c1");
    assert.deepEqual(body.spec, spec);
    if (url.pathname.endsWith("/checks")) return route.fulfill({ json: { checks_id: "trial", rehearsal: { outcome: "unknown" },
      checks: { items: [{ id: "sales", ask: "收入高于指引吗？", where: ["收入"] }], table: [], beyond: [] } } });
    assert.equal(body.checks_id, "trial");
    assert.equal(body.orders.b.limit_price, 109);
    assert.equal(body.orders.a, null);
    return route.fulfill({ json: { paper: true, confirmation: "trial-order", watch: { spec, source: "sec_event",
      what: "季度财报", question: "收入高于指引吗？", sessions: "regular", expires_at: "2027-01-08T20:00:00Z" },
      orders: [{ key: "a", label: "是", criteria: "高于指引" }, { key: "b", label: "否", criteria: "未超过指引", summary: "限价 109 卖出可卖持仓的 50%" }] } });
  });
  await page.goto(base + "/");
  await page.locator(".attention .feed-item").filter({ hasText: "提前安排" }).first().click();
  const event = item(page, "e:c1");
  await event.getByRole("button", { name: "演练并核对订单" }).waitFor();
  assert.deepEqual(calls, []);
  await check(page, "long-card-filing-" + width);
  await event.getByRole("button", { name: "编辑草稿" }).click();
  const price = event.getByLabel("最低卖价（美元）");
  assert.equal(await price.inputValue(), "110");
  await price.fill("109");
  await event.getByRole("button", { name: "演练并核对订单" }).click();
  const review = page.getByRole("dialog", { name: "核对事件狙击" });
  await review.getByText("限价 109 卖出可卖持仓的 50%").waitFor();
  await review.getByRole("button", { name: "返回修改" }).click();
  assert.deepEqual(calls, ["checks", "confirmation"]);
  // Signed over to the announcement, the event is arranged. Taking that back takes its receipt with it.
  await event.getByRole("button", { name: "核对事件狙击" }).click();
  await review.getByRole("button", { name: "确认事件狙击" }).click();
  await card(page).locator(".long-done").getByText("已预授权").waitFor();
  assert.equal(await event.count(), 0);
  await card(page).locator(".long-arranged > summary").click();
  page.once("dialog", (dialog) => dialog.accept());
  await card(page).locator(".long-arranged").getByRole("button", { name: "撤销事件狙击" }).click();
  await card(page).locator(".long-done").waitFor({ state: "detached" });
  await event.waitFor();
  assert.deepEqual(calls.slice(-2), ["authorise", "revoke"]);
  await page.keyboard.press("Escape");
  await page.unroute(view);
  await page.unroute(endpoint);
}

try {
  // --- desktop, Chinese: the whole way from an alert to an order, and on to the next step ---------------
  let page = await open(1280);
  // A phone following a push may land on the sign-in page first.
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 } });
  phone.setDefaultTimeout(10000);
  const { items } = await (await page.request.get(base + "/api/alerts")).json();
  const trigger = items.find(row => row.symbol === "NVDA" && row.plan_step === "b1");
  const link = base + `/#/stock/NVDA?act=1&alert=${trigger.id}&plan=${trigger.advisory_id}&step=b1`;
  await phone.goto(link);
  const manifestUrl = await phone.locator('link[rel="manifest"]').evaluate(el => el.href);
  const manifest = await phone.request.get(manifestUrl);
  assert.equal(manifest.headers()["cache-control"], "no-cache");
  const app = await manifest.json();
  assert.equal(app.display, "standalone");
  assert.deepEqual(app.icons.map(icon => icon.sizes), ["192x192", "512x512", "512x512"]);
  assert.equal(app.icons[2].purpose, "maskable");
  const apple = await phone.locator('link[rel="apple-touch-icon"]').evaluate(el => el.href);
  for (const icon of [...app.icons, { src: apple, sizes: "180x180" }]) {
    const image = await phone.request.get(new URL(icon.src, manifestUrl).href);
    assert.equal(image.headers()["cache-control"], "no-cache");
    const png = await image.body();
    assert.equal(png.readUInt32BE(16) + "x" + png.readUInt32BE(20), icon.sizes);
  }
  await phone.locator("#login-password").fill("demo");
  await phone.locator("#login-password").press("Enter");
  await confirmSend(phone).waitFor();
  assert.equal(await item(phone, "s:b1").locator(".long-item-head").getAttribute("aria-expanded"), "true");
  assert.doesNotMatch(phone.url(), /act=1/);
  await check(phone, "phone-push-390");
  for (const stale of [link.replace("&plan=" + trigger.advisory_id, "&plan=999999"), link.replace("step=b1", "step=s1")]) {
    await phone.keyboard.press("Escape");
    await phone.goto(stale);
    await card(phone).getByText("原提醒或计划已失效").waitFor();
    assert.equal(await card(phone).locator(".long-item.open").count(), 0);
  }
  assert.deepEqual((await desk()).sent, []);
  await phone.close();
  await page.clock.install();  // time runs as it does, and can be moved on to where a check has grown old
  await page.goto(base + "/");
  const attention = page.locator(".attention");
  await attention.getByText("第 1 批").waitFor();
  await attention.getByText("提前安排", { exact: true }).waitFor();  // the event ahead has an outcome whose order could be confirmed now
  // Neither exploring closes nor searching for a stock should load the order or live chart modules.
  await page.locator(".periods button").first().click();
  await page.locator(".ticker-select select").selectOption("NVDA");
  // On a busy overview the task and the list come first. Both chart controls
  // are still the same ones after reading all the evidence and returning.
  await page.locator(".attention ~ .watchlist-card ~ .closes").waitFor();
  await page.locator(".view-switch button").last().click();
  await page.locator(".closes ~ .kpis ~ .watchlist-card").waitFor();
  await page.locator(".view-switch button").first().click();
  await page.locator(".watchlist-card ~ .closes").waitFor();
  assert.equal(await page.locator(".ticker-select select").inputValue(), "NVDA");
  const point = page.getByRole("slider", { name: "逐日查看收盘价" });
  await point.press("Home");
  assert.equal(await point.inputValue(), "0");
  await point.press("End");
  assert.equal(await point.inputValue(), "4");
  await page.keyboard.press("Control+k");
  await page.locator('[aria-controls="jump-choices"]').fill("NVDA");
  await page.locator('.jump-list a[href="#/stock/NVDA"]').waitFor();
  await page.keyboard.press("Escape");
  await page.locator(".jump-list").waitFor({ state: "detached" });
  assert.deepEqual(await page.evaluate(() => performance.getEntriesByType("resource")
    .filter(({ name }) => /\/(?:lightweight-charts|longcard|ticket)\.js$/.test(name)).map((r) => r.name)), []);
  assert.deepEqual((await desk()).sent, [], "nothing is sent before the reader confirms");
  await attention.getByRole("heading", { name: "可提前安排", exact: true }).waitFor();
  await attention.locator(".feed-item").first().click();
  await card(page).waitFor();
  assert.doesNotMatch(page.url(), /stock/, "the card opens over the overview; the reader is not taken elsewhere");
  await card(page).locator(".long-context > summary").click();
  await card(page).locator(".long-part").nth(2).waitFor();
  assert.deepEqual(await card(page).locator(".long-part > h3").evaluateAll((heads) => heads.map((head) => head.textContent.replace(/^\d/, "").replace(/\d+ 件待处理|另跟踪 \d+ 个价位/, ""))),
    ["现在要做什么", "消息与行情", "事件预期"]);
  await card(page).getByText("计划里的价位到了").waitFor();  // the alert that told of it is what happened
  await card(page).getByText("数据中心收入是否高于公司指引？").waitFor();  // the event ahead is what is expected
  await card(page).locator(".long-context > summary").click();
  // The step whose moment has come is open, its order filled in and already checked against the account.
  const first = item(page, "s:b1");
  assert.equal(await first.locator(".long-item-head").getAttribute("aria-expanded"), "true");
  await confirmSend(page).waitFor();
  await first.getByText(/买入 NVDA 3 股 限价/).waitFor();
  assert.match(await first.locator(".step-basis").innerText(), /依据[\s\S]+失效[\s\S]+止损/);
  assert.ok((await first.locator(".step-basis").boundingBox()).y < (await confirmSend(page).boundingBox()).y);
  assert.match(await first.locator(".step-effects").innerText(), /在途订单仍可能成交/);
  assert.deepEqual((await desk()).sent, [], "a check sends nothing");
  await check(page, "long-card-due-1280");

  // A changed order cannot be confirmed until it has been checked again.
  await first.getByRole("button", { name: "微调数量和价格" }).click();
  await type(first.getByLabel("买入股数"), "2");
  const asked = Math.floor(Number(await first.getByLabel("限价").inputValue())) - 1 + ".05";
  await type(first.getByLabel("限价"), asked);
  await first.getByText("你改了这张单，需要重新核对后才能确认。").waitFor();
  assert.equal(await confirmSend(page).count(), 0);
  await first.getByRole("button", { name: "重新核对" }).click();
  await first.getByText(/买入 NVDA 2 股 限价/).waitFor();
  // A check that has grown old cannot be confirmed either.
  await page.clock.fastForward(181000);
  await first.getByText("这次核对已经过了有效时间，需要重新核对后才能确认。").waitFor();
  assert.equal(await confirmSend(page).count(), 0);
  await first.getByRole("button", { name: "重新核对" }).click();
  await confirmSend(page).click();
  // One click, one order, exactly as checked; then the next step is said and opened.
  await card(page).locator(".long-done").getByText("已提交到券商，成交以券商回执为准。").waitFor();
  let sent = (await desk()).sent;
  assert.equal(sent.length, 1);
  assert.deepEqual([sent[0].symbol, sent[0].side, sent[0].qty, sent[0].type, sent[0].limit_price], ["NVDA", "buy", "2", "limit", asked]);
  await card(page).locator(".long-done").getByText(/^下一步 · /).waitFor();
  const second = card(page).locator(".long-item.open");
  assert.equal(await second.count(), 1, "one thing is open at a time");
  assert.equal(await first.count(), 0, "the step that was dealt with is no longer asked");
  await confirmAhead(page).waitFor();  // the next line's order in advance is checked as it opens
  assert.deepEqual(await armed(), [], "a check puts nothing on file");
  await check(page, "long-card-next-1280");

  // Leaving a line as a reminder moves on and changes nothing.
  const nextKey = await second.getAttribute("data-item");
  await second.getByRole("button", { name: "暂不授权，到价只提醒" }).click();
  await page.waitForFunction((key) => document.querySelector(".long-item.open")?.dataset.item !== key, nextKey);
  assert.deepEqual(await armed(), []);

  // The stop: confirmed in advance with one click, listed as arranged, and taken back from there.
  const stop = item(page, "s:s1");
  if ((await stop.locator(".long-item-head").getAttribute("aria-expanded")) !== "true") await stop.locator(".long-item-head").click();
  await stop.getByText(/什么时候：/).waitFor();
  await confirmAhead(page).click();
  await card(page).locator(".long-done").getByText("已预授权").waitFor();
  let filed = await armed();
  assert.deepEqual(filed.map((row) => [row.step_id, row.branch]), [["s1", "due"]]);
  assert.equal((await desk()).sent.length, 1, "confirming in advance sends nothing now");
  await card(page).locator(".long-arranged > summary").click();
  await card(page).locator(".long-arranged").getByRole("button", { name: "撤销" }).click();
  await card(page).locator(".long-done").waitFor({ state: "detached" });  // the receipt goes with what it confirmed
  await stop.waitFor();
  assert.deepEqual(await armed(), []);

  // A receipt is about one thing and lasts as long as that holds. Cancelling something confirmed earlier
  // leaves it, also when the answer comes after another decision, and that decision can still be undone.
  const expand = async (line) => {
    if ((await line.locator(".long-item-head").getAttribute("aria-expanded")) !== "true") await line.locator(".long-item-head").click();
  };
  const told = card(page).locator(".long-done");
  const target = item(page, "s:t1");
  const other = item(page, "s:b3");
  const authorise = async (line) => {
    await expand(line);
    await line.getByText(/什么时候：/).waitFor();
    await confirmAhead(page).click();
  };
  const cancel = async (line) => {
    await card(page).locator(".long-arranged:not([open]) > summary").click();
    await card(page).locator(".long-arranged > .stack > .stack").filter({ hasText: line }).getByRole("button", { name: "撤销" }).click();
  };
  // Once a receipt is given the plan is read again and the next step opens by itself. Nothing is clicked before that.
  const movedOn = () => card(page).locator(".long-item.open").waitFor();
  const decline = async (line) => {
    await expand(line);
    await line.locator("[data-decide]").click();
    await line.locator("[data-decline]").click();
    await told.getByText("已否决这一步").waitFor();
    await movedOn();
  };
  const restore = async (line) => {
    await told.locator("[data-restore]").click();
    await told.getByText("已恢复等待").waitFor();
    await line.waitFor();
    await movedOn();
  };
  // The service acts on a request and tells the page of it before the answer. Keep that answer back until it is let go.
  const holdBack = async (address) => {
    let release, open = false;
    const released = new Promise((go) => { release = go; });
    await page.route(address, async (route) => {
      if (open) return route.fallback();
      const response = await route.fetch();
      await released;
      return route.fulfill({ response });
    });
    return () => { open = true; release(); };
  };
  const confirming = /\/api\/stocks\/NVDA\/standing$/, cancelling = /\/api\/stocks\/NVDA\/standing\/\d+$/, reading = /\/api\/stocks\/NVDA\?card=true$/;
  const reread = () => page.waitForResponse((reply) => reading.test(reply.url()));
  for (const line of [stop, target]) {
    await authorise(line);
    await line.waitFor({ state: "detached" });
    await movedOn();
    await told.getByText("已预授权").waitFor();
  }
  await cancel(/跌破/);
  await stop.waitFor();
  assert.deepEqual((await armed()).map((row) => row.step_id), ["t1"]);
  assert.equal(await told.getByText("已预授权").count(), 1, "the later confirmation keeps its receipt");
  await card(page).locator(".long-arranged[open] > summary").click();
  let answer = await holdBack(cancelling);
  await cancel(/涨到/);
  await target.waitFor();
  await decline(other);
  let again = reread();
  answer();
  await again;
  assert.deepEqual(await armed(), []);
  assert.equal(await told.getByText("已否决这一步").count(), 1, "nor does a late answer take what was decided since");
  await restore(other);
  // Taken back before the answer to confirming it arrives, it is not said to hold.
  answer = await holdBack(confirming);
  await authorise(target);
  await cancel(/涨到/);
  await target.waitFor();
  const plan = await holdBack(reading);
  answer();
  await told.getByText("已预授权").waitFor();  // said while the plan is read again, and then it is not in it
  plan();
  await told.waitFor({ state: "detached" });
  assert.deepEqual(await armed(), []);
  // Confirmed again, it has no receipt until that is answered: the one that went does not come back. An answer
  // that comes after another decision leaves that decision's receipt.
  answer = await holdBack(confirming);
  await authorise(target);
  await target.waitFor({ state: "detached" });
  assert.equal(await told.count(), 0, "a receipt that has gone does not come back");
  await decline(other);
  again = reread();
  answer();
  await again;
  assert.deepEqual((await armed()).map((row) => row.step_id), ["t1"]);
  assert.equal(await told.getByText("已否决这一步").count(), 1, "a late confirmation does not take what was decided since");
  await restore(other);
  // Confirmed again before the answer to cancelling it arrives, it is not taken for the one cancelled.
  answer = await holdBack(cancelling);
  await cancel(/涨到/);
  await target.waitFor();
  await authorise(target);
  await told.getByText("已预授权").waitFor();
  await movedOn();
  again = reread();
  answer();
  await again;
  assert.equal(await told.getByText("已预授权").count(), 1, "a confirmation given anew keeps its own receipt");
  assert.deepEqual((await armed()).map((row) => row.step_id), ["t1"]);
  await cancel(/涨到/);
  await told.waitFor({ state: "detached" });
  assert.deepEqual(await armed(), []);

  // An event kept for the reader's own judgment is not asked about again: not here, not on the
  // overview, not when the card is opened anew. Taking it up again is theirs to do.
  const event = item(page, "e:c1");
  const others = card(page).locator(".long-arranged");
  const aside = card(page).locator(".long-aside-list");
  await event.locator(".long-item-head").click();
  await event.getByRole("button", { name: "暂不授权，到时再决定" }).click();
  await event.waitFor({ state: "detached" });
  await aside.getByText("季度财报").waitFor({ state: "attached" });
  assert.deepEqual(await armed(), []);
  await card(page).getByRole("button", { name: /稍后处理|完成/ }).click();
  await attention.getByText("季度财报").waitFor();
  assert.equal(await attention.getByText("提前安排", { exact: true }).count(), 0, "the overview does not offer it again");
  await attention.locator(".feed-item").filter({ hasText: "NVDA" }).first().click();
  await card(page).locator(".long-part").first().waitFor();
  assert.equal(await event.count(), 0, "nor does the card, opened anew");
  await aside.locator("summary").click();
  await aside.locator(".row").filter({ hasText: "季度财报" }).getByRole("button", { name: "重新安排" }).click();
  await event.locator(".long-item-head[aria-expanded=true]").waitFor();

  // Unavailable triggers explain the missing setting. No unusable confirmation is offered.
  await event.getByText("为什么不能按公告触发").click();
  await event.getByText("请在设置中开启事件狙击").waitFor();
  await post("/test-only/trading", { standing_on_model: false });
  await event.getByText(/模型的判断不能触发订单/).waitFor();
  assert.equal(await confirmAhead(page).count(), 0);
  await check(page, "long-card-announce-1280");
  await post("/test-only/trading", { standing_on_model: true });
  await confirmAhead(page).waitFor();
  for (const width of [1280, 390]) {
    const other = await open(width, "zh", width === 390 ? "dark" : "light");
    await disclosure(other, width);
    await other.context().close();
  }
  await page.bringToFront();

  // An event already signed over to an announcement is arranged: it is listed as that, and not asked about.
  const watch = await post("/test-only/watch", { event: "c1" });
  await event.waitFor({ state: "detached" });
  await others.locator(":scope > summary").click();
  await others.getByRole("button", { name: "撤销事件狙击" }).waitFor();
  await post("/test-only/watch", { end: watch.id });
  await event.waitFor();

  // An event ahead: the order one of its outcomes calls for, confirmed in advance for that outcome.
  if ((await event.locator(".long-item-head").getAttribute("aria-expanded")) !== "true") await event.locator(".long-item-head").click();
  await event.getByText("如果结果是").first().waitFor();
  await confirmAhead(page).click();
  await page.waitForFunction(async (url) => (await (await fetch(url)).json()).standing.some((row) => row.status === "armed" && row.step_id === "c1"), base + "/test-only/broker");
  filed = await armed();
  assert.deepEqual(filed.map((row) => [row.step_id, row.branch]), [["c1", "b"]]);
  await event.waitFor({ state: "detached" });  // arranged: the event is not asked about again

  // Several lines at once: the plan's own dialog opens over the card, and Escape closes it alone.
  const batch = page.waitForRequest((r) => r.url().endsWith("/plan/standing/confirmation"));
  await card(page).getByRole("button", { name: /核对这 \d 张单，一次预授权/ }).click();
  const included = (await batch).postDataJSON();
  assert.ok(included.advisory_id && included.items.length > 1);
  assert.ok(!included.items.some((row) => "s:" + row.step === nextKey), "a reminder never enters the batch");
  const together = page.getByRole("dialog", { name: /确认预授权这 \d 张单/ });
  await together.getByRole("button", { name: "取消" }).waitFor();
  await check(page, "long-card-together-1280");
  await page.keyboard.press("Escape");
  await together.waitFor({ state: "detached" });
  await card(page).waitFor();
  await page.keyboard.press("Escape");
  await card(page).waitFor({ state: "detached" });
  assert.equal((await armed()).length, 1, "a dialog closed is nothing confirmed");

  // The reminder opens over the page the reader is on.
  await page.goto(base + "/#/team");
  await page.locator(".page-title").first().waitFor();
  const stock = await page.request.get(base + "/api/stocks/NVDA");
  const tranche = (await stock.json()).plan.entries.find((entry) => entry.id === "b2");
  await post("/test-only/price", { price: tranche.price - 0.01 });
  // An idle dashboard opens the exact step without requiring a click on a toast.
  await card(page).waitFor();
  assert.match(page.url(), /#\/team$/);
  await item(page, "s:b2").getByText("到价了").waitFor();
  await confirmSend(page).waitFor();
  // Turned down: the step is skipped, nothing is sent, and the card moves on.
  await item(page, "s:b2").getByRole("button", { name: "否决这一步" }).click();
  const receipt = card(page).locator(".long-done");
  await receipt.getByText("已否决这一步").waitFor();
  await receipt.getByRole("button", { name: "恢复为等待" }).waitFor();
  assert.match(await receipt.innerText(), /本次未作废预授权[\s\S]+不会恢复预授权/);
  assert.equal((await desk()).sent.length, 1);
  await card(page).getByRole("button", { name: /稍后处理|完成/ }).click();

  // The alerts page: a row opens the card on the alert it is.
  await page.goto(base + "/#/alerts");
  await page.locator(".feed-item").first().click();
  await card(page).locator(".long-trigger").getByText("计划里的价位到了").waitFor();
  assert.equal(await card(page).locator(".long-item.open").count(), 0);
  await card(page).getByRole("button", { name: "关闭" }).click();

  // A pushed alert's link: the stock's page opens with the card over it, and the address says it once.
  await page.goto(base + "/#/stock/NVDA?act=1");
  await card(page).waitFor();
  assert.doesNotMatch(page.url(), /act=1/);
  // The full ticket opens in place, with this step’s order already filled out.
  const line = card(page).locator(".long-item").filter({ hasText: "回落到" }).first();
  if ((await line.locator(".long-item-head").getAttribute("aria-expanded")) !== "true") await line.locator(".long-item-head").click();
  const limit = (await line.locator(".long-item-head").innerText()).match(/回落到 ([\d.]+)/)[1];
  await line.getByRole("button", { name: "现在手动拟单" }).click();
  const ticket = page.getByRole("dialog", { name: /手动拟单/ });
  await ticket.waitFor();
  assert.ok((await ticket.locator("input").evaluateAll((inputs) => inputs.map((input) => Number(input.value)))).includes(Number(limit)));
  // A decimal is kept as it is typed. An amount too: it buys whole shares, and says what they come to once it is left.
  for (const price of ["134.79", "0.05", "100.05"]) await type(ticket.getByLabel("价格", { exact: true }), price);
  await ticket.getByRole("button", { name: "按金额填" }).click();
  const amount = ticket.getByLabel("金额（美元）");
  await type(amount, "100");
  await ticket.getByText("0 股", { exact: true }).waitFor();
  await type(amount, "1000");
  await ticket.getByText("9 股", { exact: true }).waitFor();
  await amount.blur();
  assert.equal(await amount.inputValue(), "900.45");
  await ticket.getByRole("checkbox", { name: "止损" }).check();
  await type(ticket.getByLabel("止损价"), "90.05");
  await page.keyboard.press("Escape");
  await ticket.waitFor({ state: "detached" });
  await card(page).waitFor();
  assert.equal((await desk()).sent.length, 1);

  // The plan's own page is as it was: a line's order still gets its last look in a dialog, each way.
  await page.goto(base + "/#/stock/AAPL?see=plan");
  await page.locator("#plan .plan-pick").first().click();
  const panel = page.locator("#plan .plan-detail");
  await panel.getByRole("button", { name: "预授权：届时自动提交" }).click();
  const ahead = page.getByRole("dialog", { name: "确认预授权" });
  await ahead.getByText(/什么时候：/).waitFor();
  await ahead.getByRole("button", { name: "取消" }).click();
  await ahead.waitFor({ state: "detached" });
  await panel.getByText("或者现在就挂到券商").click();
  await panel.getByRole("button", { name: "挂到券商" }).click();
  const now = page.getByRole("dialog", { name: "确认提交订单" });
  await now.getByText(/买入 AAPL/).waitFor();
  await now.getByRole("button", { name: "取消" }).click();
  await now.waitFor({ state: "detached" });
  assert.equal((await desk()).sent.length, 1);
  assert.equal((await armed()).length, 1);

  // The active decision is never replaced while the reader is editing it.
  await page.locator(".stock-actions").getByRole("button", { name: "操作卡片" }).click();
  await confirmAhead(page).waitFor();
  await card(page).getByRole("button", { name: "调整这张单" }).click();
  const editing = card(page).locator("input[type=number]").first();
  await editing.fill("8");
  const reminder = await post("/test-only/checkpoint", {});
  const notice = page.locator(".toast").filter({ hasText: reminder.title });
  await notice.waitFor();
  assert.equal(await editing.inputValue(), "8");
  await page.keyboard.press("Escape");
  await notice.click();
  await event.locator(".long-item-head[aria-expanded=true]").waitFor();
  await event.getByText("请对照原报告中的收入和指引。").waitFor();
  await check(page, "long-card-review-1280");
  await event.getByRole("button", { name: "确认结果 · 否" }).click();
  await card(page).locator(".long-done").getByText(/现在就该处理/).waitFor();
  const sale = card(page).locator(".long-item.open");
  await sale.getByText(/卖出 NVDA/).waitFor();
  await confirmSend(page).waitFor();
  assert.equal((await desk()).sent.length, 1, "choosing an outcome is not a submission");
  assert.deepEqual(await armed(), [], "a manual answer voids the event's unused grant");
  await check(page, "long-card-result-1280");
  await page.keyboard.press("Escape");
  await page.goto(base + "/#/stock/NVDA?act=1&alert=" + reminder.id);
  await card(page).locator(".long-trigger").getByText(reminder.title).waitFor();
  await sale.getByText(/卖出 NVDA/).waitFor();
  const saleId = (await sale.getAttribute("data-item")).slice(2);

  // A broker app approval leaves the step open and stops any further submissions.
  let pending = false, attempts = 0;
  const path = /\/api\/stocks\/NVDA\/orders(?:\?card=true)?$/;
  await page.route(path, async (route) => {
    if (route.request().method() === "POST") {
      pending = true;
      attempts++;
      return route.fulfill({ json: { status: "awaiting_approval" } });
    }
    return route.fulfill({ json: { working: [], history: [], unsettled: pending
      ? [{ status: "awaiting_approval", summary: "等待模拟审批", client_order_id: "pending-demo" }] : [], unreadable: !pending } });
  });
  await confirmSend(page).click();
  await card(page).getByText("等待模拟审批").waitFor();
  assert.equal(attempts, 1);
  assert.equal(await confirmSend(page).count() + await confirmAhead(page).count(), 0);
  const unchanged = (await (await page.request.get(base + "/api/stocks/NVDA")).json()).plan;
  assert.equal(unchanged.sells.find((s) => s.id === saleId).status, "due");
  pending = false;
  await card(page).getByRole("button", { name: "重新核对订单" }).click();
  await card(page).getByText(/读不到这只股票/).waitFor();
  assert.equal(await confirmSend(page).count() + await confirmAhead(page).count(), 0);
  await page.unroute(path);
  await page.keyboard.press("Escape");

  // A stale push cannot open a different order with the same short id.
  await page.goto(base + "/#/stock/NVDA?act=1&alert=987654");
  await card(page).getByText("原提醒或计划已失效").waitFor();
  assert.equal(await card(page).locator(".long-item.open").count(), 0);
  assert.equal(await confirmSend(page).count() + await confirmAhead(page).count(), 0);
  await page.keyboard.press("Escape");
  // Answering from the full plan leads to the same card. No order means no unrelated preselection.
  await page.goto(base + "/#/stock/NVDA?see=plan");
  await page.locator("#plan .pg-outcome.taken").click();
  await page.getByRole("button", { name: "撤回这个结果" }).click();
  await page.locator("#plan .pg-outcome.taken").waitFor({ state: "detached" });
  await page.locator("#plan .pg-outcome").first().click();
  assert.equal(await page.getByRole("button", { name: "起草事件狙击订单" }).count(), 0);
  assert.equal(await page.locator(".event-watch form").count(), 0);
  await page.getByRole("button", { name: "结果就是这个" }).click();
  await card(page).getByText("这次核对没有需要你继续确认的订单。").waitFor();
  assert.equal(await card(page).locator(".long-item.open").count(), 0);
  assert.equal((await desk()).sent.length, 1);
  await page.keyboard.press("Escape");

  // With orders switched off the card says so, and offers no button that would send one.
  await post("/test-only/trading", { enabled: false });
  await page.goto(base + "/#/stock/AAPL?act=1");
  await card(page).locator(".long-item.open").waitFor();
  assert.equal(await confirmSend(page).count() + await confirmAhead(page).count(), 0);
  await card(page).getByRole("button", { name: "编辑或复制订单" }).first().waitFor();
  await check(page, "long-card-off-1280");
  const manual = card(page).locator(".long-item.open");
  const manualKey = await manual.getAttribute("data-item");
  await manual.getByRole("button", { name: "我已经自己处理了" }).click();
  await card(page).locator(".long-done").getByText("已记为自行处理").waitFor();
  await card(page).getByRole("button", { name: "恢复为等待" }).click();
  await card(page).getByText("已恢复等待。原预授权不会恢复。").waitFor();
  await item(page, manualKey).waitFor();
  assert.equal((await desk()).sent.length, 1);
  await post("/test-only/trading", { enabled: true, standing: true });
  await page.context().close();

  // --- a phone: the card is a sheet from the bottom, nothing wider than the screen ----------------------
  page = await open(390, "zh", "dark");
  await page.goto(base + "/#/stock/NVDA?act=1");
  await card(page).waitFor();
  await card(page).locator(".long-item.open").waitFor();
  await page.waitForFunction(() => !document.querySelector(".long-card .spinner"));
  await check(page, "long-card-390-dark");
  await card(page).locator(".long-item.open").scrollIntoViewIfNeeded();
  await check(page, "long-card-390-dark-open");
  await page.keyboard.press("Escape");
  const stockPage = page.locator(".stock-page");
  await stockPage.locator(".plan-multiplier").first().waitFor();
  assert.equal(await stockPage.locator(".banner.info").filter({ hasText: "offline in the demo" }).count(), 1);
  await stockPage.getByText("涉及来源 · SEC、基本面").waitFor();
  const dock = await stockPage.locator(".ticket-dock").boundingBox();
  assert.ok(dock.height >= 44 && dock.y + dock.height <= (await stockPage.locator(".plan-multiplier").first().boundingBox()).y);
  const tags = stockPage.locator(".tv-tag:visible button");
  await tags.first().waitFor();
  assert.ok(await tags.evaluateAll((buttons) => buttons.every((button) => button.clientWidth >= 24 && button.clientHeight >= 24)));
  await stockPage.getByRole("button", { name: "隐藏价位标签" }).click();
  assert.equal(await tags.count(), 0);
  await stockPage.getByRole("button", { name: "显示价位标签" }).click();
  await tags.first().waitFor();
  await stockPage.locator(".tv-history summary").click();
  await stockPage.getByRole("slider", { name: "选择 K 线" }).press("ArrowLeft");
  await stockPage.getByRole("button", { name: "查看当日新闻" }).click();
  await stockPage.locator(".tv-history").waitFor({ state: "detached" });
  await page.goto(base + "/#/settings");
  await page.locator(".settings-nav").waitFor();
  await page.locator("main h2").first().waitFor();
  const landmarks = await page.locator(".nav-group").evaluateAll((nodes) => nodes.map((node) => node.getAttribute("aria-label")));
  assert.deepEqual(landmarks, ["投研与交易", "系统管理"]);
  await page.locator('a[href="#/settings?group=display"]').click();
  const versions = page.getByText(/后端 \S+ · 界面 [0-9a-f]{12} · 数据库结构 \d+/);
  await versions.waitFor();
  await page.getByRole("button", { name: /系统状态/ }).click();
  await versions.waitFor();
  await check(page, "settings-versions-390");
  await page.context().close();

  // --- English: nothing of the card's own words is left in Chinese -------------------------------------
  {
    for (const width of [1280, 390]) {
      page = await open(width, "en");
      await page.goto(base + "/#/stock/NVDA?act=1");
      await card(page).locator(".long-item.open").waitFor();
      await page.waitForFunction(() => !document.querySelector(".long-card .spinner"));
      const left = await card(page).evaluate((node) => {
        const own = [...node.querySelectorAll("h3, button, summary, .long-group-head, .long-ways, .long-foot, .plan-status, .small.muted")];
        return own.map((part) => part.textContent.trim()).filter((text) => /[\u3400-\u9fff]/.test(text) && !/NVDA|季度财报|数据中心|支撑位|逻辑失效|基准情景|指引|^Confirm outcome · [是否]$/.test(text));
      });
      assert.deepEqual(left, [], "the card's own words are in English");
      await check(page, `long-card-${width}-en`);
      await page.context().close();
    }
    page = await open(390, "zh");
    const sent = (await desk()).sent.length;
    assert.deepEqual(await post("/test-only/split", {}), { paused: true });
    await page.goto(base + "/#/stock/NVDA?act=1");
    await card(page).getByText("疑似拆股或合股，旧计划已暂停。").waitFor();
    assert.equal(await card(page).locator(".long-item").count(), 0);
    await check(page, "split-card-390");
    await card(page).getByRole("link", { name: "查看个股" }).click();
    await page.getByRole("button", { name: "查看挂单和回执" }).waitFor();
    assert.equal(await page.locator(".plan-multiplier").count(), 0);
    let warning;
    page.once("dialog", async dialog => { warning = dialog.message(); await dialog.dismiss(); });
    const starts = [];
    page.on("request", req => { if (req.url().endsWith("/analyze")) starts.push(req.url()); });
    await page.getByRole("button", { name: "立即重新分析" }).click();
    assert.match(warning, /请先向券商核实.*旧预授权不会恢复/);
    assert.deepEqual(starts, []);
    assert.equal((await desk()).sent.length, sent);
    await check(page, "split-stock-390");
    await page.context().close();
  }
  assert.deepEqual(errors, []);
  console.log("Passed: alert to card, one confirmation per order, re-check after a change or a stale check, next step, in advance, events, refusal, hand-over, phone.");
} finally {
  await browser.close();
}
