// Run with Playwright installed locally. All data is synthetic.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const pageHtml = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/styles.css">
<main class="sheet"></main><script type="module">
import { render, html } from "/static/js/lib.js";
import { Meta } from "/static/js/ui.js";
import { AssistantEntry, AssistantDock } from "/static/js/assistant.js";
import { AddSymbol, DemoNotice, ModelStatus } from "/static/js/pages/overview.js";
import { NewsPage } from "/static/js/pages/news.js";
const show = document.createElement("section");
document.body.append(show);
window.preview = (portfolio, data) => render(html\`<\${DemoNotice} portfolio=\${portfolio} /><\${ModelStatus} data=\${data} />\`, show);
const meta = { tiers: {1: "Primary"}, providers: {} };
render(html\`<\${Meta.Provider} value=\${meta}><\${AddSymbol} /><\${AssistantEntry} /><\${AssistantDock} /><\${NewsPage} params=\${{}} /><//>\`, document.querySelector("main"));
</script>`;
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [], additions = [];
  const types = { js: "text/javascript", css: "text/css", json: "application/json", woff2: "font/woff2" };
  const pending = new Map();
  const nextSearch = (path, term) => page.waitForRequest(req => {
    const url = new URL(req.url());
    return url.pathname === path && url.searchParams.get("q") === term;
  });
  const article = (title) => ({ items: [{ id: 1, symbols: [], tier: 1, title, published_at: "2026-01-01T00:00Z" }] });
  const cameTo = (symbol, state, note = "") => ({ symbol, state, note });
  const shared = { ...article("Shared").items[0], symbols: ["AB", "CD", "EF", "GH"], status: "analyzed", answers: [
    cameTo("AB", "left", "只是预告。"), cameTo("CD", "left", "只是预告。"), cameTo("EF", "read"), cameTo("GH", "waiting"),
  ] };
  page.on("pageerror", e => errors.push(e.message));
  let failed = false, paused = true;
  await page.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname;
    const q = url.searchParams.get("q");
    if (url.origin === "http://demo.invalid") {
      if (path === "/") return route.fulfill({ body: pageHtml, contentType: "text/html" });
      if (path.startsWith("/static/")) {
        return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: types[path.split(".").at(-1)] });
      }
      if (path === "/api/assistant" && req.method() === "GET") return route.fulfill({ json: {
        thread: 1, threads: [], messages: [{ id: 1, role: "reader", text: "Previous question" }],
      } });
      if (path === "/api/session") return route.fulfill({ json: { language: "zh" } });
      if (path === "/api/overview") return route.fulfill({ json: { watchlist: [] } });
      if (path === "/api/watchlist" && req.method() === "POST") {
        additions.push(req.postDataJSON());
        return route.fulfill({ json: {} });
      }
      if (path === "/api/news/12/retry-triage" && req.method() === "POST" && url.searchParams.get("version") === "15") {
        assert.ok(paused);
        paused = false;
        return route.fulfill({ json: { ok: true } });
      }
      if (path === "/api/symbols" || path === "/api/news") {
        if (q === "slow") { pending.set(path, route); return; }
        if (path === "/api/symbols") return route.fulfill({ json: [{ symbol: "AB" }, { symbol: "ABC" }] });
        if (q === "retry" && !failed) {
          failed = true;
          return route.fulfill({ status: 503, json: { detail: "Try later" } });
        }
        if (q === "shared") return route.fulfill({ json: { items: [shared] } });
        const triage_gaps = paused ? [{ id: 12, version_id: 15, symbols: ["ZXQQ"],
          title: "Quillwave shareholders approve a new board resolution", reason: "duplicate", retry_at: null }] : [];
        return route.fulfill({ json: { ...article(q || "Initial"), triage_gaps } });
      }
    }
    errors.push(req.method() + " " + path);
    return route.abort();
  });
  await page.goto("http://demo.invalid/");
  const retry = page.getByRole("button", { name: "重新初筛" });
  await page.getByText(/模型重复使用了这篇报道的编号/).waitFor();
  await retry.click();
  await retry.waitFor({ state: "detached" });
  assert.ok(!paused);
  const box = page.locator(".add-symbol input"), options = page.getByRole("option").and(page.locator(".menu-item"));
  const race = async (input, path, latest, old) => {
    const slow = nextSearch(path, "slow");
    await input.fill("slow");
    await slow;
    await input.fill("AB");
    await latest.waitFor();
    const processed = page.waitForEvent("requestfinished", req => req.url().includes("q=slow"));
    await pending.get(path).fulfill({ json: old });
    await processed;
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.ok(await latest.isVisible(), "late response replaced the current result");
  };
  await race(box, "/api/symbols", options.nth(1), [{ symbol: "OLD" }]);
  await box.press("Escape");
  await options.first().waitFor({ state: "hidden" });
  assert.equal(await box.inputValue(), "AB");
  await box.press("ArrowDown");
  await options.nth(1).waitFor();
  await box.press("ArrowUp");
  assert.equal(await box.getAttribute("aria-activedescendant"), "symbol-choice-1");
  await box.press("Enter");
  await page.waitForFunction(() => document.querySelector(".add-symbol input").value === "");
  assert.deepEqual(additions, [{ symbol: "ABC" }]);

  const input = page.locator(".news-tools input").first();
  await race(input, "/api/news", page.getByText("AB", { exact: true }), article("stale"));
  await input.fill("shared");  // each reason once, with the stocks it holds for
  await page.getByText("没有为 AB、CD 重新研判：只是预告。", { exact: true }).waitFor();
  assert.ok(await page.getByText("已为 EF 研判", { exact: true }).isVisible());
  assert.equal(await page.getByText("已研判", { exact: true }).count(), 0);
  await input.fill("retry");
  await page.getByRole("alert").getByText("Try later").waitFor();
  await page.getByRole("alert").getByRole("button").click();
  await page.getByText("retry", { exact: true }).waitFor();
  await page.locator(".news-tools button[aria-expanded]").click();
  await page.locator("#news-filters select").last().selectOption("7");
  await page.getByText("重置", { exact: true }).click();
  await page.getByText("Initial", { exact: true }).waitFor();
  assert.equal(await input.inputValue(), "");
  assert.equal(await page.locator("#news-filters select").last().inputValue(), "");
  for (const [portfolio, label] of [
    [{ simulated: true, account: { paper: false } }, "模拟持仓"], [null, "账户类型未核实"],
    [{ account: { paper: false } }, "实盘"], [{ account: { paper: true } }, "模拟盘"],
  ]) {
    await page.evaluate(data => window.preview(data, { llm_ready: true }), portfolio);
    const notice = await page.locator(".banner.demo").innerText();
    assert.ok(notice.includes(label) && notice.includes("费用"));
  }
  const channel = page.locator('.banner a[href="#/models?group=channel"]');
  assert.match(await channel.locator("xpath=../..").innerText(), /尚无任务结果/);
  for (const [ready, ok, result] of [[false, false, "尚未配置"], [true, false, "任务失败"], [true, true, "任务成功"]]) {
    await page.evaluate(([ready, ok]) => window.preview(null, {
      llm_ready: ready, last_model_task: { ok, label: "Example", at: 1767225600 },
    }), [ready, ok]);
    assert.ok((await channel.locator("xpath=../..").innerText()).includes(result));
  }
  await page.locator(".ask-starters button").first().click();
  assert.ok(await page.locator(".ask input").inputValue());
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:assistant-open")));
  await page.getByText("Previous question").waitFor();
  const draft = page.locator(".assistant textarea");
  await draft.fill("Draft");
  await page.locator(".dock-foot summary").click();
  await page.locator(".dock-foot .starter").first().click();
  assert.match(await draft.inputValue(), /^Draft\n我的账户/);
  assert.deepEqual(errors, []);
  console.log("Passed symbol and news search races, keyboard selection, retry and reset.");
} finally {
  await browser.close();
}
