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
    ".modal,.event-estimate,.event-controls,.event-editor,.events-page,.event-quote,.event-rate,.event-item,.event-line,.event-overview,.team-figures,.team-role"
  )].filter((node) => node.scrollWidth > node.clientWidth + 1).map((node) => [node.className, node.scrollWidth, node.clientWidth]));
  assert.deepEqual(overflow, [], name + " horizontal overflow");
  if (shots) {
    for (const toast of await page.locator(".toasts .toast").all()) await toast.evaluate((el) => el.click()).catch(() => {});
    await page.screenshot({ path: shots + "/" + name + ".png" });
  }
  console.log("OK", name);
}
async function checkWarning(page) {
  const fault = page.locator(".event-signed-fault");
  const before = await fault.evaluate((el) => getComputedStyle(el).color);
  const menu = page.locator(".mobile-menu-btn");
  const phone = await menu.isVisible();
  if (phone) await menu.click();
  await page.locator(".palette-control .palette-swatch.cn").click();
  if (phone) {
    await page.keyboard.press("Escape");
    await page.locator(".sidebar").waitFor({ state: "hidden" });
  }
  assert.equal(await page.locator("html").getAttribute("data-palette"), "cn");
  const { color, up, down, ratio } = await fault.evaluate((el) => {
    const style = getComputedStyle(el);
    const marker = document.createElement("span");
    el.append(marker);
    const paint = (token) => {
      marker.style.color = "var(" + token + ")";
      return getComputedStyle(marker).color;
    };
    const up = paint("--up"), down = paint("--down");
    marker.remove();
    const luminance = (rgb) => rgb.match(/\d+/g).reduce((sum, channel, i) => {
      const v = Number(channel) / 255;
      return sum + [0.2126, 0.7152, 0.0722][i] * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    }, 0);
    const color = style.color;
    const fg = luminance(color), bg = luminance(getComputedStyle(el.closest(".event-overview")).backgroundColor);
    return { color, up, down, ratio: (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05) };
  });
  assert.equal(color, before);
  assert.notEqual(color, up);
  assert.notEqual(color, down);
  assert.ok(ratio >= 4.5, String(ratio));
  if (!phone) assert.ok(await fault.evaluate((el) => el.clientHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight)) + 1));
  console.log("Warning contrast", color, ratio.toFixed(2));
}

async function exerciseDashboard(page, summary, lang, name) {
  const words = (zh, en) => lang === "zh" ? zh : en;
  const at = new Date().toISOString(), next = new Date(Date.now() + 3600000).toISOString();
  const rows = ["AAA", "MU", "SPY", "NVDA", "NVDA", "BBB", "CCC", ""].map((symbol, n) => ({
    ...summary.items[0], id: "fixture-" + n, watch_id: n === 3 ? 42 : null,
    spec: { ...summary.items[0].spec, symbol, target: symbol === "SPY" ? next : null,
      event_id: n === 3 ? "c1" : "", what: "Release " + n },
  }));
  const states = ["outcome", "looking", "none", "checking", "sent", "rethink", ""];
  const findings = states.map((state, n) => ({
    id: n, state, symbol: ["NVDA", "MU", "SPY"][n % 3], at, published_at: at, source: n === 1 ? "move" : "agency",
    what: [words("出口管制新规", "Export rules"), words("报价已证实异动", "Move confirmed"),
      words("美联储会议纪要", "Fed minutes")][n % 3],
    events: n === 1 ? 3 : 1, title: "Bulletin " + n, seconds: [8, null, 14400, 120][n] ?? null,
    note: n === 2 ? words("按原计划继续", "Continue as planned") : "",
    url: n === 0 ? "https://example.com/bulletin" : "https://example.com/?private=query",
  }));
  const overview = { events: rows.length, stocks: 6, signed: 1, found: 7, checked: 2,
    lookups: { used: 3, limit: 12, reserved: 4 },
    faults: [{ source: "ir", symbols: ["MU"], since: at, next, others: ["sec", "news"], signed: true }] };
  const data = { ...summary, items: rows, demo: false, enabled: true, active: true, paid: true, automatic: true,
    spent: 0.08, held: 0.03, filtered: 3, overview, findings, decisions: [{
      symbol: "NVDA", step: "c1", kind: "checkpoint", label: words("出口管制新规收紧", "Tighter export rules"),
      advice: words("按计划减仓 30%，还没有预授权。", "Reduce by 30% under the plan. No advance approval."), due: at,
    }] };
  data.notice_timing = { as_of: at, weeks: [
    { start: "2026-12-14", end: "2026-12-20", count: 3, missing_added: 1, group: "backlog", source: "sec_event",
      session: "post", discovery: { n: 3, median: 14, p95: 52 }, reading: { n: 2, median: 40, p95: 76 } },
    { start: "2026-12-14", end: "2026-12-20", count: 1, group: "unknown", source: "page", session: "unknown" },
  ] };
  let requested = 0;
  await page.route("**/api/event-monitors", (route) => route.fulfill({ json: data }));
  await page.route("**/api/event-monitors/filtered", (route) => {
    requested++;
    return route.fulfill({ json: { items: [{ ...findings[0], symbols: ["NVDA"], events: ["Chip exports"], title: "Excluded bulletin" }] } });
  });
  const team = await (await page.request.get(base + "/api/team")).json();
  const figures = {
    researcher: [[words("事件监测", "Events watched"), "8"], [words("今日发现", "Found today"), "7"],
      [words("今日联网查证", "Web checks today"), "3 / 12"], [words("来源异常", "Source issues"), "1"]],
    planner: [[words("今日事件结论", "Outcomes today"), "2"], [words("计划进入下一步", "Plans advanced"), "1"]],
    trader: [[words("已签署的公告授权", "Signed authorizations"), "1"]],
    reader: [[words("等你决定", "Awaiting you"), "1"]],
  };
  for (const role of team.roles) {
    role.figures = (figures[role.key] || []).map(([label, value]) => ({ label, value }));
    role.detail = role.key === "planner" ? "NVDA · 09:31" : "";
  }
  await page.route("**/api/team", (route) => route.fulfill({ json: team }));
  const go = (hash) => page.goto(base + "/#/" + hash);
  const dialog = page.getByRole("dialog"), watch = page.locator(".event-watching");
  for (const theme of ["dark", "light"]) {
    await page.evaluate((value) => {
      localStorage.setItem("qp.theme", value);
      window.dispatchEvent(new StorageEvent("storage", { key: "qp.theme", newValue: value, storageArea: localStorage }));
    }, theme);
    await go("events");
    await page.locator(".event-decisions").waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
    const timing = page.locator(".notice-timing");
    const timingToggle = timing.locator(".card-toggle");
    if (await timingToggle.getAttribute("aria-expanded") === "false") await timingToggle.click();
    assert.match(await timing.innerText(), /P95 76/);
    assert.match(await timing.innerText(), /其中 1 份无法核实加入自选的时间|watchlist addition time was unavailable for 1 notice/);
    const downloaded = page.waitForEvent("download");
    await timing.locator(".btn").click();
    const file = await downloaded;
    assert.equal(file.suggestedFilename(), "notice-timing.json");
    const { readFile } = await import("node:fs/promises");
    assert.deepEqual(JSON.parse(await readFile(await file.path(), "utf8")), data.notice_timing);
    await timing.scrollIntoViewIfNeeded();
    await check(page, name + "-timing-" + theme);
    await timingToggle.click();
    await page.evaluate(() => window.scrollTo(0, 0));
    await checkWarning(page);
    await check(page, name + "-" + theme);
    await go("team");
    const metrics = page.locator(".team-researcher .team-figures");
    await metrics.waitFor();
    assert.equal(await page.locator(".team-role.folded .team-figures").count(), 4);
    assert.match(await metrics.innerText(), /3 \/ 12/);
    assert.match(await page.locator(".team-planner .team-figures").innerText(), /NVDA/);
    await page.locator(".team-researcher").evaluate((node) => node.scrollIntoView({ block: "center" }));
    await check(page, name + "-team-" + theme);
    const toggle = page.locator(".team-researcher .card-toggle");
    await toggle.click();
    await page.locator(".team-researcher:not(.folded) .team-figures").waitFor();
    await toggle.click();
  }
  await go("events");
  const actions = page.locator(".event-decisions a");
  await actions.waitFor();
  assert.equal(await actions.getAttribute("href"), "#/stock/NVDA?act=1");
  await page.evaluate(() => window.addEventListener("qp:long-card", (e) => { window.testFocus = e.detail; }, { once: true }));
  await actions.click();
  await page.locator(".long-card").waitFor();
  assert.deepEqual(await page.evaluate(() => window.testFocus), { symbol: "NVDA", focus: "e:c1" });
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await page.locator(".event-finding").count(), 6);
  assert.equal(await page.locator(".event-finding a").count(), 1);
  assert.equal(await page.locator(".event-finding .chip").count(), 6);
  const cards = page.locator(".event-finding");
  assert.match(await cards.nth(2).innerText(), /4 小时|4 hours/);
  assert.match(await cards.nth(3).innerText(), /2 分钟|2 minutes/);
  assert.match(await cards.first().innerText(), /来源发布时间|Published/);
  await page.locator(".event-findings .event-more").click();
  assert.equal(await page.locator(".event-finding").count(), 7);
  assert.equal(requested, 0);
  await page.locator(".event-findings .card-head button").click();
  await dialog.getByText("Excluded bulletin").waitFor();
  assert.equal(requested, 1);
  assert.match(await dialog.innerText(), /NVDA.*Chip exports/);
  assert.match(await dialog.innerText(), /只列最近 1 条|Showing only the latest 1/);
  await check(page, name + "-filtered");
  await page.keyboard.press("Escape");
  const warning = page.locator(".event-signed-fault");
  assert.match(await warning.innerText(), /MU.*SEC/);
  assert.deepEqual(await warning.locator("time").evaluateAll((nodes) => nodes.map((node) => node.dateTime)), [at, next]);
  assert.match(await warning.innerText(), /再试|Retry at/);
  assert.match(await page.locator(".event-spend").innerText(), /\$0\.11/);
  assert.match(await page.locator(".event-spend").innerText(), /联网查证|Web checks/);
  await page.locator(".event-spend").click();
  await page.locator(".events-page .plan-more:visible > summary").first().click();
  await page.locator(".event-pools").waitFor();
  await check(page, name + "-budget");
  await page.locator(".event-spend").click();
  assert.deepEqual(await watch.locator(".event-group > summary b").allTextContents(), ["SPY", "NVDA", "MU"]);
  const refresh = async () => {
    const done = page.waitForResponse((response) => response.url().endsWith("/api/event-monitors"));
    await watch.locator(".card-head button").last().click();
    await done;
    await watch.locator(".card-head button").last().and(page.locator(":enabled")).waitFor();
  };
  // An ordinary third group stays open through a newer reading and a change in priorities.
  overview.faults = [];
  await refresh();
  const summaries = watch.locator(".event-group > summary b");
  const third = watch.locator(".event-group").filter({ hasText: "Release 0" });
  await third.locator(":scope > summary").click();
  await third.getByText("Release 0").waitFor();
  rows[5].health = { news: { at, status: "ok" } };
  overview.lookups.used = 5;
  await refresh();
  await page.locator(".event-spend").getByText(/5\/12/).waitFor();
  assert.deepEqual(await summaries.allTextContents(), ["SPY", "NVDA", "AAA"]);
  assert.ok(await third.getByText("Release 0").isVisible());
  overview.faults = [
    { source: "agency", symbols: ["MU"], market: true, since: at, next: null, others: [], signed: false },
    { source: "halt", symbols: [], since: at, next: null, others: ["news"], signed: false },
  ];
  await refresh();
  const faults = page.locator(".event-fault");
  await faults.filter({ hasText: words("交易所停牌名单读不到", "The exchange’s trading halt list is unavailable") }).waitFor();
  assert.match(await faults.first().innerText(), /MU, (跨市场|Market-wide)/);
  assert.equal(await faults.nth(1).locator("time").count(), 1);
  assert.equal(await faults.nth(1).getByText(/跨市场|Market-wide/).count(), 0);
  assert.ok(await third.getByText("Release 0").isVisible());
  await check(page, name + "-faults");
  await watch.locator(".event-more").click();
  assert.equal(await watch.locator(".event-group").count(), 7);
  assert.match(await watch.locator(".event-group > summary").filter({ hasText: words("跨市场", "Market-wide") }).innerText(), /来源异常|Source issue/);
  await watch.getByText(words("跨市场", "Market-wide"), { exact: true }).first().click();
  await watch.getByText("Release 7").waitFor();
  await watch.locator(".card-head button").first().click();
  await watch.getByRole("searchbox").fill("MU");
  await watch.locator(".event-controls button").last().click();
  assert.equal(await watch.locator(".event-group").count(), 1);
  await watch.locator(".event-group > summary").click();
  await watch.getByText("Release 1").waitFor();
  await check(page, name + "-search");
  await go("events?symbol=NVDA");
  await watch.getByText("Release 3").waitFor();
  assert.equal(await watch.locator(".event-item:visible").count(), 2);
  await watch.locator(".event-details > summary").first().click();
  await watch.locator("a[href*='watch=c1']").waitFor();
  data.decisions = [];
  data.findings = [];
  overview.lookups.reserved = 0;
  overview.faults = [];
  overview.found = overview.checked = 0;
  await watch.locator(".card-head button").last().click();
  await page.locator(".event-sources").getByText(words("正常", "Healthy")).waitFor();
  assert.equal(await page.locator(".event-decisions").count(), 0);
  assert.doesNotMatch(await page.locator(".event-spend").innerText(), /留|reserved/);
  await go("events");
  await page.locator(".event-findings .event-line").waitFor();
  await check(page, name + "-quiet");
  data.enabled = false;
  await refresh();
  const source = page.locator(".event-sources strong");
  await source.getByText(words("未开启", "Off")).waitFor();
  data.enabled = true;
  overview.events = 0;
  data.items = rows.map((item) => ({ ...item, status: "paused" }));
  await refresh();
  await watch.locator(".event-group > summary").getByText(words("已暂停", "Paused")).first().waitFor();
  assert.equal(await source.innerText(), words("未开启", "Off"));
  data.items = [];
  await refresh();
  await source.getByText("—").waitFor();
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
    await page.locator(".event-spend").click();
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
    await dialog.locator(".event-choices").getByText(lang === "zh" ? "联网查证" : "Web checks", { exact: true }).waitFor();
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
    await dialog.waitFor({ state: "hidden" });
    await page.locator(".event-group > summary").filter({ hasText: "NVDA" }).click();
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
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await page.goto(base + "/#/team");
    await page.locator(".team-role").first().waitFor();
    await exerciseDashboard(page, summary, lang, name);
    await page.close();
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
