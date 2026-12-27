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
  const context = await browser.newContext({ viewport: { width, height: 844 }, hasTouch: width < 600, isMobile: width < 600 });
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
const highlighted = async (page, step, action) => {
  const active = page.locator(`.guide[data-current="${step}"] ${action}`).first();
  await active.waitFor();
  assert.equal(await active.evaluate(node => getComputedStyle(node).outlineStyle), "solid");
};
// Let the existing guide finish its one automatic OpenCodex check before entering the tutorial.
const firstVisit = page => Promise.all([
  page.waitForResponse(reply => reply.url() === base + "/api/setup/look" && reply.ok()),
  page.goto(base + "/"),
]);
// The tutorial is the actual dashboard UI opened from its own link. Its API
// imports must never reach the server or share a preference with this dashboard.
async function walkthrough(page, phone = false) {
  const context = page.context();
  const lang = phone ? "en" : "zh";
  const entry = page.getByRole("link", { name: phone ? "Tutorial" : "新手教程", exact: true });
  assert.equal(await entry.getAttribute("href"), "/static/guide.html?lang=" + lang);
  const kept = () => page.evaluate(() => [{ ...localStorage }, { ...sessionStorage }]);
  await page.evaluate(() => {
    localStorage.setItem("qp.stock.tab", "company");
    localStorage.setItem("qp.chart", JSON.stringify({ interval: "1m", range: "1D" }));
  });
  const saved = await kept();
  const unexpected = [];
  const reject = (route) => { unexpected.push(route.request().url()); return route.abort(); };
  await context.route(base + "/api/**", reject);
  await entry.click();
  await page.waitForURL(base + "/static/guide.html?lang=" + lang);
  const target = async (step, count = 7) => {
    const node = page.locator(`[data-guided="${step}"]`);
    await node.waitFor();
    await page.waitForFunction((n) => {
      const item = document.querySelector(`[data-guided="${n}"]`);
      if (!item || (!item.matches("input,select") && item !== document.activeElement
          && !item.closest(".ask-row")?.contains(document.activeElement))) return false;
      const r = item.getBoundingClientRect(), tip = document.querySelector(".tour-tip").getBoundingClientRect();
      return r.top >= 0 && r.bottom <= innerHeight && tip.top >= 0 && tip.bottom <= innerHeight
        && tip.left >= 0 && tip.right <= innerWidth
        && (tip.bottom < r.top || tip.top > r.bottom || tip.right < r.left || tip.left > r.right)
        && item.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }, step);
    assert.equal(await page.locator("[data-guided]").count(), 1);
    assert.equal(await page.locator(".tour-count").textContent(), step + " / " + count);
    if (phone) assert.doesNotMatch(await page.locator(".tour-tip").innerText(), /[一-鿿]/);
    await check(page, `tour-${lang}-${step}`);
    return node;
  };
  // Key by key, as a reader types: setting the value in one go passes over a field that spoils what is typed.
  const type = async (field, text) => {
    await field.press("ControlOrMeta+a");
    await field.pressSequentially(text);
  };
  const activate = async (step, count) => {
    const button = await target(step, count);
    if (phone) await button.tap();
    else if (await button.evaluate(b => b.closest(".ask-row")?.contains(document.activeElement))) await button.press("Enter");
    else await page.keyboard.press("Enter");
  };
  await target(1);
  assert.equal(await page.locator(".lesson, .example-plan, .modal").count(), 0);
  const other = await page.locator('[data-pick="AAPL"]').boundingBox();
  await page.mouse.click(other.x + other.width / 2, other.y + other.height / 2);
  assert.equal(await page.locator(".watchlist-row").count(), 0);
  await activate(1);
  const item = await target(2);
  assert.match(await page.locator(".watchlist-row").innerText(), /141\.92/);
  assert.equal(await item.getAttribute("data-decision"), "NVDA");
  assert.match(await item.innerText(), /134\.81/);
  await activate(2);
  const review = await target(3);
  assert.equal(await review.getAttribute("data-review"), "adopt");
  const card = page.locator(".long-card");
  assert.match(await card.locator(".long-item.open .review-panel").innerText(), phone ? /44\.062.*43\.860/ : /440\.62.*438\.60/);
  assert.equal(await card.locator(".ticket, [data-manual-draft], .long-done").count(), 0);
  // Only the issuer's published releases are cited. Opening either is optional.
  assert.deepEqual(await card.locator(".long-item.open .review-panel a").evaluateAll(links => links.map(a => a.href)), [
    "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2025",
    "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2026",
  ]);
  await activate(3);
  const confirmation = await target(4);
  assert.ok(await confirmation.evaluate(b => b.hasAttribute("data-authorise")));
  assert.match(await card.locator(".long-done").innerText(), /134\.81/);
  assert.match(await card.locator(".long-inline").innerText(), /134\.81/);
  assert.equal(await page.locator(".ticket, [data-review], [data-revoke], .long-arranged").count(), 0,
    "adopting the recommendation drafts an order but cannot authorise it");
  await page.locator(".tour-options").click();
  await page.locator(".tour-menu").waitFor();
  assert.equal(await page.locator(".tour-menu [data-lesson]").count(), 10);
  await page.keyboard.press("Escape");
  await activate(4);
  await activate(5);
  const filed = card.locator(".long-arranged[open] .working");
  assert.match(await filed.innerText(), /134\.81/);
  assert.equal(await filed.locator('[data-revoke="b1"]').count(), 1);
  await activate(6);
  await activate(7);
  const done = page.locator(".tour-ended[data-complete]");
  await done.waitFor();
  assert.equal(await done.getAttribute("data-complete"), "approve");
  assert.match(await page.locator('#plan .pg-line[aria-pressed="true"]').innerText(), /134\.81/);
  assert.match(await page.locator("#plan .working").first().innerText(), /练习预授权 · 生效中|Practice confirmation · In force/);
  assert.deepEqual(await kept(), saved);

  // The price table is optional. Approval does not write historical data or manufacture a fill.
  await page.locator(".tv-history summary").click();
  await page.locator(".tv-history tbody tr").nth(5).waitFor();
  const cells = await page.locator(".tv-history tbody tr").evaluateAll(rows => rows.map(row => [...row.cells].map(cell => cell.textContent)));
  assert.deepEqual(cells.map(row => row[0]), ["2025-05-28", "2025-05-29", "2025-05-30", "2025-06-02", "2025-06-03", "2025-06-04"]);
  assert.deepEqual(cells.map(row => row[4]), ["134.81", "139.19", "135.13", "137.38", "141.22", "141.92"]);
  assert.equal(cells[2][3], "132.92");
  assert.equal(cells[5][5], "167,120,800");
  assert.deepEqual(await kept(), saved);

  // Starting over has no implicit approval. Keeping the original plan yields no buy or ticket.
  if (phone) await done.locator("[data-restart]").tap();
  else await done.locator("[data-restart]").press("Enter");
  await activate(1);
  await activate(2);
  await target(3);
  const keep = card.locator('[data-review="keep"]');
  if (phone) await keep.tap();
  else {
    await page.keyboard.press("Tab");
    assert.ok(await keep.evaluate(node => node === document.activeElement));
    await page.keyboard.press("Enter");
  }
  await done.waitFor();
  assert.match(await done.innerText(), /保持原样|stays as it was/);
  assert.equal(await page.locator("[data-manual-draft], .ticket, [data-guided]").count(), 0);
  assert.deepEqual(await kept(), saved);
  await done.locator("[data-restart]").click();
  await target(1);
  assert.equal(await page.locator(".watchlist-row").count(), 0);
  // Follow how the dashboard changes, rather than clicking a fake Next button. Real button
  // handlers must take effect in the isolated page, on both a phone and the keyboard.
  const choose = async (id) => {
    await page.locator(".tour-options").click();
    await page.locator(`[data-lesson="${id}"]`).click();
    await page.waitForURL(url => url.searchParams.get("lesson") === id);
    await page.locator('[data-guided="1"]').waitFor();
  };
  const finished = async (id) => {
    await page.locator(`[data-complete="${id}"]`).waitFor();
    // Whatever the closing card offers next is large enough to press, on a phone with a finger.
    const sizes = await page.locator(".tour-ended :is(a, button)").evaluateAll(all => all.map(node => node.getBoundingClientRect().height));
    assert.ok(sizes.length > 2 && Math.min(...sizes) >= (phone ? 40 : 32), `the controls that end ${id}: ${sizes}`);
    assert.deepEqual(await kept(), saved);
  };
  await choose("edit");
  for (let i = 1; i <= 2; ++i) await activate(i, 8);
  const limit = await target(3, 8);
  await type(limit, "134.79");
  for (let i = 4; i <= 5; ++i) await activate(i, 8);
  assert.match(await card.locator(".long-inline").innerText(), /134\.81/);
  assert.match(await card.locator(".long-inline").innerText(), /134\.79/);
  assert.match(await card.locator(".long-inline").innerText(), /当日有效|good for the day/);
  for (let i = 6; i <= 8; ++i) await activate(i, 8);
  await finished("edit");
  assert.equal(await card.locator("[data-revoke]").count(), 0);
  // The receipt goes with the confirmation, and the step waits to be decided again.
  assert.equal(await card.locator(".long-done, .long-arranged").count(), 0);
  assert.match(await card.locator(".long-item").innerText(), /134\.81/);
  await choose("batch");
  await activate(1, 9);
  const number = await target(2, 9);
  await type(number, "1");
  assert.equal(await number.getAttribute("data-guided"), "2");
  await type(number, "4");
  for (let i = 3; i <= 5; ++i) await activate(i, 9);
  const preview = page.locator(".modal");
  assert.match(await preview.innerText(), /134\.81/);
  assert.match(await preview.innerText(), /132\.92/);
  assert.equal(await card.locator("[data-revoke]").count(), 0);
  for (let i = 6; i <= 9; ++i) await activate(i, 9);
  await finished("batch");
  assert.equal(await card.locator('.long-arranged [data-revoke="b1"]').count(), 1);
  assert.equal(await card.locator('.long-arranged [data-revoke="b2"]').count(), 0);

  await choose("direct");
  await activate(1, 2);
  assert.ok(await (await target(2, 2)).evaluate(el => el.hasAttribute("data-confirm-now")));
  await activate(2, 2);
  await finished("direct");
  assert.equal(await card.locator(".long-done, .long-arranged").count(), 0, "no broker receipt");

  await choose("size");
  for (let i = 1; i <= 3; ++i) await activate(i);
  await type(await target(4), "134.81");
  await activate(5);
  await activate(6);
  await target(7);
  assert.match(await page.locator(".plan-quantities").innerText(), /100/);
  await activate(7);
  await finished("size");
  assert.equal(await page.locator('[data-factor="1"]').getAttribute("aria-pressed"), "true");

  for (const [id, count] of [["decide", 7], ["alerts", 3], ["assistant", 2], ["research", 4]]) {
    // A busy browser announces the new address late. The overview is still there meanwhile, and its
    // own line about NVDA is not the next step: a card opened from it closes when the page changes.
    if (id === "alerts") await page.addInitScript(() => {
      if (new URLSearchParams(location.search).get("lesson") !== "alerts") return;
      window.addEventListener("hashchange", (event) => {
        event.stopImmediatePropagation();
        setTimeout(() => window.dispatchEvent(new HashChangeEvent("hashchange")), 400);
      }, { once: true });
    });
    await choose(id);
    for (let i = 1; i <= count; ++i) {
      if (id === "alerts" && i === 2) assert.match(await (await target(i, count)).getAttribute("href"), /[?&]alert=1\b/);
      await activate(i, count);
    }
    await finished(id);
    assert.equal(await page.locator(".long-arranged").count(), 0);
    if (id === "alerts") assert.equal(await page.locator("[data-authorise]").count(), 0);
    if (id === "assistant") {
      assert.equal(await page.locator(".talk.reader").count(), 1);
      assert.equal(await page.locator(".talk:not(.reader)").count(), 0);
      // The panel's width can still be changed. The dashboard's own preference stays as it was.
      if (!phone) {
        await page.locator(".dock .hide-narrow").click();
        await page.locator(".dock.wide").waitFor();
        await finished(id);
      }
    }
  }

  // The separate filing exercise takes place before the release. Neither later bars nor
  // the eventual revenue are available. A missing maximum price is left for the reader.
  await choose("event");
  await activate(1);
  await activate(2);
  await (await target(3)).selectOption({ index: 1 });
  const filing = await target(4);
  assert.doesNotMatch(await page.locator("#app").innerText(), /141\.92|139\.19|440\.62|44\.062/);
  assert.match(await page.locator(".event-draft").innerText(), /2025-04-27/);
  await filing.selectOption("agreed");
  await activate(5);
  await (await target(6)).selectOption("extended");
  const maximum = await target(7);
  assert.equal(await maximum.inputValue(), "");
  await type(maximum, "134.81");
  await finished("event");
  await choose("approve");
  await target(1);
  assert.deepEqual(unexpected, []);
  await context.unroute(base + "/api/**", reject);
  await page.keyboard.press("Escape");
  await page.waitForURL(base + "/");
  await page.locator(".guide").waitFor();
  assert.equal(await page.locator(".watchlist-row").count(), 0, "the actual watchlist is unchanged");
}

// By keyboard alone: Tab until the named control is reached, then Enter.
const press = async (page, name) => {
  for (let i = 0; i < 80; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => (document.activeElement?.getAttribute("aria-label") || document.activeElement?.textContent || "").trim());
    if (name instanceof RegExp ? name.test(at) : at === name) return page.keyboard.press("Enter");
  }
  assert.fail(`${name} cannot be reached by keyboard`);
};

try {
  // A desktop in Chinese, by keyboard, from nothing to the first plan, with prices connected on the way.
  const desk = await open(1280, "light");
  const asked = [];
  desk.on("request", (request) => { if (/analyze$|first-plan$/.test(request.url())) asked.push(request.url().split("/").at(-1)); });
  await firstVisit(desk);
  await desk.locator(".guide").waitFor();
  assert.equal(await desk.locator(".guide-step.current #guide-stocks").count(), 1);
  assert.equal(await desk.locator(".example-plan").count(), 0, "no invented advice before an analysis");
  assert.equal(await desk.getByRole("combobox", { name: "添加股票" }).count(), 1);
  await highlighted(desk, "stocks", '[data-pick="NVDA"]');
  await check(desk, "guide-1-desktop-light-zh");
  await walkthrough(desk);
  await press(desk, "加入 NVDA");
  await focused(desk, "guide-model");
  await desk.getByText("uv run advisor opencodex install").waitFor();
  await desk.getByText(/装好看板专用的 OpenCodex 后/).waitFor();
  await highlighted(desk, "model", ".guide-check");
  await check(desk, "guide-2-absent");
  // A local desktop installation has its own tool picker, without a terminal or a source checkout.
  const local = await open(1280, "dark");
  await local.route("**/api/session", async route => {
    const reply = await route.fetch();
    await route.fulfill({ response: reply, json: { ...await reply.json(), local_desktop: true } });
  });
  await firstVisit(local);
  await local.getByText(/可选本机工具/).waitFor();
  assert.doesNotMatch(await local.locator(".guide").innerText(), /uv run|ocx start/, "nothing to type in a desktop app");
  await local.getByText(/把 OpenCodex 和 Codex CLI 都装上/).waitFor();
  await local.getByRole("button", { name: "改用看板自带的实例" }).waitFor();
  // OpenCodex alone cannot answer: the second tool is named, and a test bound to fail is not offered.
  await post("/test-only/proxy", { state: "no-codex" });
  await local.getByRole("button", { name: "重新检测" }).click();
  await local.getByText(/点「安装 Codex CLI…」/).waitFor();
  assert.equal(await local.getByRole("button", { name: "测试并使用" }).count(), 0);
  assert.doesNotMatch(await local.locator(".guide").innerText(), /uv (run|sync)/);
  await highlighted(local, "model", ".guide-check");
  await check(local, "guide-2-desktop-no-codex");
  // Both are installed and the dashboard still looks for the reader's own: switching to its copy is next.
  const next = local.locator(".guide-step.current .btn.primary");
  await post("/test-only/proxy", { state: "unused" });
  await local.getByRole("button", { name: "重新检测" }).click();
  await local.getByText("看板专用的 OpenCodex 已经装好，还没有启用。").waitFor();
  assert.equal((await next.innerText()).trim(), "改用看板自带的实例");
  assert.doesNotMatch(await local.locator(".guide").innerText(), /ocx start/);
  await highlighted(local, "model", ".guide-step.current .primary");
  await check(local, "guide-2-desktop-unused");
  // That copy lists models before anybody has signed in, and what a test then says is no help. The account
  // comes first, a failed test says so, and once its page has been opened the test is next.
  await post("/test-only/proxy", { state: "no-account" });
  await next.click();
  const account = local.getByRole("link", { name: "登录模型账号" });
  assert.equal(await account.getAttribute("href"), "http://localhost:10100/");
  assert.equal((await next.innerText()).trim(), "登录模型账号");
  await highlighted(local, "model", ".guide-step.current .primary");
  await check(local, "guide-2-desktop-no-account");
  await local.getByRole("button", { name: "测试并使用" }).click();
  assert.match(await local.locator('.guide [role="alert"]').innerText(), /not signed in\s+如果还没登录过模型账号，先登录再测试。/);
  await check(local, "guide-2-desktop-test-failed");
  await local.context().route("http://localhost:10100/**", (route) => route.fulfill({ body: "" }));
  const [tab] = await Promise.all([local.waitForEvent("popup"), account.click()]);
  await tab.close();
  assert.equal((await next.innerText()).trim(), "测试并使用");
  await local.context().close();
  await post("/test-only/proxy", { state: "signed-out" });
  await press(desk, "重新检测");
  const sign = desk.getByRole("link", { name: "登录模型账号" });
  assert.equal(await sign.getAttribute("href"), "http://localhost:10100/");
  await check(desk, "guide-2-signed-out");
  await post("/test-only/proxy", { state: "ready" });  // signed in to in the other tab: noticed without a click
  await desk.getByRole("button", { name: "测试并使用" }).waitFor();
  await highlighted(desk, "model", ".guide-step.current .primary");
  await check(desk, "guide-2-ready");
  await press(desk, "测试并使用");
  await focused(desk, "guide-data");
  await highlighted(desk, "data", ".guide-connect");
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
  await highlighted(desk, "plan", ".guide-plan a");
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
  await firstVisit(phone);
  await phone.locator(".guide").waitFor();
  assert.doesNotMatch(await phone.locator(".guide").innerText(), /[一-鿿]/);
  await phone.getByText("Adding a stock starts sorting its news and writing an analysis right away").waitFor();
  await check(phone, "guide-1-phone-dark-en");
  await walkthrough(phone, true);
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
