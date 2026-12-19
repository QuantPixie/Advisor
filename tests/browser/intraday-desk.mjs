// Run with the Playwright setup from local-replay.mjs. Every request is intercepted.
// A synthetic conversation and two fictional feeds exercise the real page modules.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { MARK_POLICY } from "../../advisor/web/js/intraday-marks.js";
import { localExample } from "../../advisor/web/js/local-demo.js";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/styles.css">
  <link rel="stylesheet" href="/static/intraday.css"><main class="sheet"></main>
  <script type="module">
    import { render, html } from "/static/js/lib.js";
    import { useRoute } from "/static/js/ui.js";
    import { IntradayPage } from "/static/js/pages/intraday.js";
    function Desk() {
      const {params} = useRoute();
      return html\`<\${IntradayPage} params=\${params} />\`;
    }
    render(html\`<\${Desk} />\`, document.querySelector("main"));
  </script>`;

const signal = { minute: 45, until: 0, interval: 3, lookback: 5, direction: "up", rank: "move",
  threshold_bp: 1, confirm: "any", min_dollars: 75000, symbols: [], news_pattern: "", require_news: false };
const strategy = { name: "Demo", symbols: ["DEMO"], signals: [signal, { ...signal, minute: 180 }],
  steps: [], hold: 15, delay: 1, stop_bp: 120, target_bp: 240, capital: 5000, ticket_usd: 150,
  daily_loss: 35, daily_trades: 3, news_minutes: 0, limit_bp: 20, spread_bp: 5, slippage_bp: 1,
  fee_bp: 0, fund_one_share: false, max_shares: 0, decisions: 0, astras: 0, weighted_tokens: 0 };
const study = { start: "2025-03-03", end: "2025-03-04", execution: "bars", strategy };
const desk = { today: "2025-03-05", ideas: [], history: [], live: [], source: "demo", defaults: strategy,
  news_since: null, news_since_rtpr: "2025-03-01T12:00:00Z",
  signal, presets: { rules: [], decision: [], astra: [], together: [] }, desk: {}, portfolio: true, drafts: [] };
const companion = { ...strategy, name: "Second", symbols: ["NEXT"] };
const report = { id: "combination", state: "complete", days: [], curve: [],
  spec: { ...study, strategy: { ...strategy, steps: [{ agent: "decision", action: "plan", test: "trend" }] },
    parallel: [companion], pool_usd: 2500 },
  context: { source: "alpaca", counts: { closed: 1, pool_limit: 1 }, usage: {}, policy: {}, processed: 1, total: 1,
    peak_reserved: 100, members: [{ trades: 0, metrics: { net: 0 } }, { trades: 1, metrics: { net: 1 } }] } };
const legacy = { key: "watch", legacy: true, watching: false };
const feed = (key) => ({ key, open: [], verified: true, available: true, contract: { groups: [] },
  profile: { name: { zh: key, en: key }, capital: 5000 } });
const feeds = { priority: { revision: 3, keys: ["ivy", "watch"] }, strategies: [feed("ivy"), legacy], desk: {} };
let round = 0, language = "zh", proposed = null;
const snapshot = { ...localExample(), source: "history" };
snapshot.days[0].signals[1].group = "North";
const profile = { history: "a".repeat(64), policy: "b".repeat(64), capital: snapshot.capital,
  name: { zh: "虚构组合", en: "Fictional" }, limitations: { zh: "仅供演示", en: "Only a demo" },
  groups: ["Demo", "North"].map((code) => ({ code, label: { zh: code, en: code }, limit: 300 })),
  start: snapshot.start, through: snapshot.days.at(-1).date, days: snapshot.days.length, signals: 4 };
const archive = { key: "ivy", policy: profile.policy, revision: profile.history,
  options: { start: profile.start, end: profile.through, groups: ["Demo", "North"], separate: true,
    capital: 500, compare: [{ capital: 1000 }] } };
const mark = { ...profile, policy: MARK_POLICY, history: "f".repeat(64), signals: 1,
  groups: [{ ...profile.groups[0], code: "Other", shares: 10 }] };
const books = { format: "intraday-mark-1", days: snapshot.days.map((d) => [d.date, d.close, true, []]) };
books.days[0][3].push(["EXT", 600, 700, [0, 29000000, 30000000, 20, 20], [0, 31000000, 32000000, 20, 20]]);
const writes = [], unexpected = [], errors = [], reads = [];
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 830 } });
  page.setDefaultTimeout(5500);
  page.on("pageerror", (e) => errors.push(e.message));
  await page.route("**/*", async (route) => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (url.origin === "http://demo.invalid") {
      if (request.method() === "GET") {
        if (path === "/") return route.fulfill({ body: html, contentType: "text/html" });
        if (path.startsWith("/static/")) {
          const types = { js: "text/javascript", css: "text/css", woff2: "font/woff2", json: "application/json" };
          return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: types[path.split(".").at(-1)] });
        }
        reads.push(path);
        if (path === "/api/session") return route.fulfill({ json: { language } });
        if (path === "/api/intraday") return route.fulfill({ json: desk });
        if (path === "/api/intraday/portfolios") return route.fulfill({ json: feeds });
        if (path === "/api/intraday/drafts/demo") return route.fulfill({ json: study });
        if (path === "/api/intraday/runs/combination") return route.fulfill({ json: report });
        if (path === "/api/intraday/runs/fictional") return route.fulfill({ status: 409, json: { detail: "preview" } });
        if (url.searchParams.get("key") === "other") {
          if (path === "/api/intraday/portfolio") return route.fulfill({ json: { key: "other", profile: mark } });
          if (path === "/api/intraday/portfolio/history" && url.searchParams.get("revision") === mark.history)
            return route.fulfill({ json: books });
        }
        if (path === "/api/intraday/portfolio") return route.fulfill({ json: { key: "ivy", profile } });
        if (path === "/api/intraday/portfolio/history" && url.searchParams.get("revision") === profile.history)
          return route.fulfill({ json: snapshot });
        if (path === "/api/assistant" && url.search === "?thread=7") {
          if (proposed) {
            const p = { id: `${round}-1`, title: "Synthetic", reason: "Demo", status: "open", ...proposed };
            desk.drafts = [{ ...p, thread: 7 }];
            return route.fulfill({ json: { thread: 7, messages: [
              { id: round, thread: 7, status: "done", text: "Ready", proposals: [p] },
            ] } });
          }
          desk.drafts = [{ id: "demo", title: "Demo", reason: "Fixture", thread: 7, study }];
          return route.fulfill({ json: { thread: 7, messages: [{ id: round, status: "done", text: "Demo" }] } });
        }
      } else if (request.method() === "POST") {
        const body = request.postDataJSON();
        writes.push({ path, body });
        if (path === "/api/assistant") return route.fulfill({
          json: { thread: 7, messages: [{ id: ++round, status: "pending" }] } });
        if (path === "/api/intraday/runs/combination/members/1/preview") return route.fulfill({
          json: { ...body, paper: true, answer: "AUTO sample", account: "demo", track: "combination.1",
            member: 1, strategy: companion, grace: 8, cancel_after: 15, terms: "sample", confirmation: "fixture" } });
        if (path === "/api/intraday/preview") return route.fulfill({ status: 409, json: { detail: "preview" } });
        if (proposed && path === `/api/assistant/proposals/${round}-1`) return route.fulfill({
          json: { proposals: [{ id: `${round}-1`, kind: "intraday", run_id: "combination" }] } });
        if (path === "/api/assistant/proposals/demo") return route.fulfill({
          json: { proposals: [{ id: "demo", kind: "intraday", run_id: "fictional" }] } });
        if (path === "/api/intraday/portfolios/priority") return route.fulfill({ json: {} });
      }
    }
    unexpected.push([request.method(), path]);
    return route.abort();
  });
  const click = (name) => page.getByRole("button", { name, exact: true }).click();
  const prompt = page.locator(".day-instruction");
  const command = async (text) => { await prompt.fill(text); await click("仅在本页处理"); };
  const go = (params) => page.goto("http://demo.invalid/#/intraday" + params);
  await go("");
  await page.getByText("ivy", { exact: true }).first().waitFor();
  // A blocked watch remains read-only until explicit takeover, even while receipts change.
  desk.busy = { id: "example", day: desk.today, symbol: "DEMO", state: "blocked",
    context: { name: "Demo", due: 1741187820, until: 1741188720,
      signal: { minute: 45, lookback: 5, move_bp: 2, dollars: 75000 },
      problem: "检测到其他订单。" }, receipt_summary: "本计划原回执确认买入 2 股、卖出 1 股，差额 1 股。" };
  const update = () => page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:intraday")));
  await update();
  const blockedAlert = page.locator(".day-current [role=alert]");
  await blockedAlert.getByText(/差额 1 股/).waitFor();
  assert(await blockedAlert.evaluate((e) => e.scrollWidth <= e.clientWidth));
  const takeover = page.getByRole("button", { name: "我已核实并接管" });
  assert(await takeover.isEnabled());
  delete desk.busy.receipt_summary;
  desk.busy.awaiting_receipt = true;
  await update();
  await blockedAlert.getByText(/正在核对原单回执/).waitFor();
  assert.doesNotMatch(await blockedAlert.innerText(), /差额|余股/);
  assert(await takeover.isDisabled());
  await blockedAlert.getByText(/系统仍在追踪同股未决订单/).waitFor();
  delete desk.busy;
  await update();
  await blockedAlert.waitFor({ state: "detached" });
  assert.deepEqual(writes, []);
  assert.equal(await page.locator(".day-rank, .day-builder, .day-nav, .day-desk a[href*='?tab=']").count(), 0);
  // Zero is the empty thread ID, never text between the prompt and the buttons.
  assert.doesNotMatch(await page.locator(".day-guide").innerText(), /^0$/m);
  await command("预览授权");
  assert(await page.getByRole("button", { name: "预览独立实盘授权" }).isDisabled());
  await command("改盯盘资金");
  await page.getByText("当前没有盯盘策略").waitFor();
  await prompt.fill("看板密码 example");
  await prompt.press("Control+Enter");
  await page.getByText(/这段内容没有发送/).waitFor();
  await prompt.fill("");
  await click("定时筛选");
  assert.deepEqual(writes, []);
  await click("生成草稿");
  await page.locator(".day-proposal").waitFor();
  assert.equal(writes[0].body.thread, 0);
  assert(writes[0].body.text.startsWith("【日内回测】"));
  assert.equal(await page.locator(".day-builder").count(), 0);
  await page.locator(".day-instruction").fill("只调整下午条件");
  await click("继续修改");
  await click("查看草稿");
  assert.equal(writes[1].body.thread, 7);
  assert.equal(await page.locator(".day-window").count(), 0);
  await click("微调参数");
  await click("＋ 添加步骤");
  await page.locator(".day-stage select").last().selectOption("conditions");
  await click("＋ 添加条件");
  await page.locator(".day-conditions select").first().selectOption("any");
  await page.locator(".day-criterion").last().locator("select").first().selectOption("location");
  await page.locator(".day-criterion").last().locator("input").fill("0.4");
  await page.locator(".day-scope input").first().check();
  const windows = page.locator(".day-window");
  assert(await windows.first().getByRole("button", { name: "移除" }).isDisabled());
  await windows.first().getByRole("button", { name: "下移" }).click();
  assert(await page.locator(".day-scope input").last().isChecked());
  await windows.first().getByRole("button", { name: "移除" }).click();
  await windows.first().locator("summary").click();
  await page.getByLabel("标题关键词").fill("demo|example");
  const rtpr = page.getByLabel("在回测和盯盘中使用 RTPR 标题");
  assert.equal(await rtpr.count(), 0);
  await page.getByLabel("新闻回看（0 为关闭）").fill("20");
  const costs = page.getByRole("button", { name: /回测资金、风控与成本/ });
  if (await costs.getAttribute("aria-expanded") === "false") await costs.click();
  await page.getByText(/本机还没有带接收时间/).waitFor();
  assert(!await rtpr.isChecked());
  await rtpr.check();
  await page.getByText(/本机可还原的新闻从/).waitFor();
  await page.locator(".day-launch").getByText(/· 含 RTPR 标题/).waitFor();
  await page.getByLabel("新闻回看（0 为关闭）").fill("0");
  assert.equal(await rtpr.count(), 0);
  await page.getByLabel("新闻回看（0 为关闭）").fill("20");
  assert(!await rtpr.isChecked());
  await rtpr.check();
  await click("收起参数");
  assert(await rtpr.isChecked());
  await rtpr.uncheck();
  await page.locator(".day-launch").getByText(/· 不含 RTPR 标题/).waitFor();
  await click("导入或复制模板");
  const draft = JSON.parse(await page.locator(".day-code").inputValue()).strategy;
  assert.equal(draft.news_minutes, 20);
  assert.equal(draft.include_rtpr, false);
  assert.equal(draft.signals[0].minute, signal.minute);
  assert.equal(draft.signals[0].news_pattern, "demo|example");
  assert.deepEqual(draft.steps[0].windows, [1]);
  assert.equal(draft.steps[0].match, "any");
  assert.deepEqual(draft.steps[0].conditions[1], { metric: "location", op: "gte", value: 0.4 });
  await page.keyboard.press("Escape");
  assert.equal(writes.length, 2);
  await click("启动回测");
  await page.locator(".day-launch [role=alert]").waitFor();
  assert.deepEqual(writes[2], { path: "/api/intraday/preview", body: { ...study, strategy: draft } });

  feeds.priority.keys.push("elm");
  feeds.strategies.push(feed("elm"));
  await page.setViewportSize({ width: 1360, height: 900 });
  await page.reload();
  await page.locator(".day-rank summary").waitFor();
  const order = () => page.locator(".parallel-ranks li b").allTextContents();
  await command("优先级：elm, elm");
  await page.getByText(/无法确定唯一顺序/).waitFor();
  assert.deepEqual(await order(), ["ivy", "elm"]);
  await command("把 elm 的优先级调到第一");
  assert.deepEqual(await order(), ["elm", "ivy"]);
  await click("放弃调整");
  await command("set priority to elm > ivy");
  assert.deepEqual(await order(), ["elm", "ivy"]);
  await command("优先级改成 ivy、elm");
  await page.getByText(/请先保存或放弃当前排序/).waitFor();
  assert.deepEqual(await order(), ["elm", "ivy"]);
  await click("放弃调整");
  await command("看优先级");
  await click("下移 ivy");
  assert.equal(writes.length, 3);
  await click("保存优先级");
  await page.waitForFunction(() => document.querySelector(".parallel-bar .btn.primary")?.disabled);
  assert.deepEqual(writes[3], { path: "/api/intraday/portfolios/priority",
    body: { keys: ["elm", "watch", "ivy"], confirmed: true, revision: 3 } });
  await go("?tab=ledger");
  await page.locator("#day-ledger[open]").waitFor();
  await go("?tab=watch");
  await page.locator("#day-watch").waitFor();
  await go("?proposal=demo");
  await page.locator("#day-draft").waitFor();
  await click("启动回测");
  await page.waitForURL("**/#/intraday?run=fictional");
  await go("");
  const sample = { id: "fictional", spec: study, state: "complete", context: { source: "alpaca" },
    funding: { ticket_usd: 75, max_shares: 0, reserve_usd: 90, daily_loss: 20 } };
  Object.assign(desk, { history: [sample], active: sample, usage: {}, automation: { paper: true, since: "2025-03-03" } });
  await page.reload();
  await command("改盯盘资金");
  await page.locator(".day-funding").waitFor();
  await page.locator(".day-funding").getByText("不含 RTPR 标题").waitFor();
  assert.equal(await page.locator(".day-funding input").first().inputValue(), "75");
  await page.keyboard.press("Escape");
  const amounts = () => page.locator('.day-funding input[type="number"]').evaluateAll((nodes) => nodes.map((n) => +n.value));
  const review = page.getByRole("button", { name: "核对自动交易条件" });
  await command("把盯盘资金改成 2 万美元，每笔 1000 美元，每天最多亏 200 美元");
  await page.getByText(/此盯盘没有总资金上限/).waitFor();
  assert.deepEqual(await amounts(), [1000, 0, 200, 90]);
  assert(await review.isDisabled());
  await page.getByLabel("我已核对，只使用表单中的额度").check();
  assert(await review.isEnabled());
  await click("取消");
  await command("改盯盘资金，账户留存 1.5 万美元，每笔 12 股，单笔上限 1,245.80 美元");
  assert.deepEqual(await amounts(), [1245.8, 12, 20, 15000]);
  assert(await review.isEnabled());
  await click("取消");
  await command("change watch funding: daily loss $23.50, per trade USD 100 and reserve $1,200");
  assert.deepEqual(await amounts(), [100, 0, 23.5, 1200]);
  await click("取消");
  await command("改盯盘资金，每笔 100 美元，每笔 200 美元，日损 10%，股数上限 0 股，账户留存 1 万");
  assert.deepEqual(await amounts(), [75, 0, 20, 90]);
  assert(await review.isDisabled());
  await click("取消");
  await command("改盯盘资金，单笔 1001 万美元，每笔 2.1 股，每天最多亏 20 欧元，预留 -1 美元");
  assert.deepEqual(await amounts(), [75, 0, 20, 90]);
  assert(await review.isDisabled());
  await click("取消");
  assert.equal(writes.length, 5);
  await command("edit active strategy");
  await page.locator(".day-window").first().waitFor();
  await command("调整上次策略");
  assert.equal(await page.getByLabel("策略名称").inputValue(), "Demo");
  await command("看上次回测");
  await page.waitForURL("**/#/intraday?run=fictional");
  reads.length = 0;
  await go("?tab=parallel&proposal=demo");
  await page.locator(".day-rank").waitFor();
  const ivy = feeds.strategies.find((v) => v.key === "ivy");
  const beforeAlert = writes.length;
  Object.assign(ivy, { total: 1, exposure: {}, open: [{ id: "example", state: "blocked", symbol: "DEMO",
    day: desk.today, bought: 2, sold: 1, left: 1, children: [], guard_gap: true,
    receipt_summary: "原回执累计买入 2 股，卖出 1 股，差额 1 股。最后一批尚有 1 股未确认最终结果，可能继续成交，请勿重复下单。" }] });
  await page.setViewportSize({ width: 390, height: 844 });
  await update();
  const receipt = page.locator('[role="alert"]').filter({ hasText: "最后一批尚有 1 股" });
  await receipt.waitFor();
  assert.match(await receipt.innerText(), /请立即在券商处理未决风险/);
  assert(await receipt.evaluate((e) => e.scrollWidth <= e.clientWidth));
  assert.equal(await page.locator(".parallel-position[open]").count(), 0);
  Object.assign(ivy, { total: 0, open: [] });
  await update();
  await receipt.waitFor({ state: "detached" });
  assert.equal(writes.length, beforeAlert);
  assert(!reads.some((path) => path.includes("/drafts/") || path === "/api/intraday"));
  assert.equal(await page.locator(".day-guide").count(), 0);
  language = "en";
  Object.assign(strategy, { include_rtpr: true, news_minutes: 12 });
  await page.setViewportSize({ width: 360, height: 790 });
  await go("?proposal=demo");
  await page.reload();
  const include = page.getByLabel("Use RTPR headlines for this backtest and watch");
  assert(await include.isChecked());
  await page.locator(".day-launch").getByText(/Includes RTPR headlines/).waitFor();
  await include.uncheck();
  await page.locator(".day-launch").getByText(/Excludes RTPR headlines/).waitFor();
  await prompt.fill("Change watch funding, per trade $500, per trade 8 shares, daily loss $40, reserve $10,000");
  await click("Open on this page");
  await page.locator(".day-funding").getByText(/Includes RTPR headlines/).waitFor();
  assert.deepEqual(await amounts(), [500, 8, 40, 10000]);
  assert(await page.locator(".day-funding").evaluate((node) => node.scrollWidth <= node.clientWidth + 1));
  await page.keyboard.press("Escape");
  assert.deepEqual(writes.map((v) => v.path), ["/api/assistant", "/api/assistant", "/api/intraday/preview",
    "/api/intraday/portfolios/priority", "/api/assistant/proposals/demo"]);
  await click("Fine-tune");
  await click("+ Parallel strategy");
  await page.locator(".day-members-list button").last().waitFor();
  await page.locator(".day-builder .day-grid input[type=text]").first().fill("Second");
  await click("+ Add step");
  await page.locator(".day-stage select").nth(2).selectOption("custom");
  await page.locator(".day-criterion input").first().fill("42");
  await page.getByLabel("Shared simulated capital ($)").fill("2500");
  await page.locator(".day-members button[aria-label]").first().click();
  await click("Backtest together");
  await page.locator(".day-launch [role=alert]").waitFor();
  const body = writes.at(-1).body;
  assert.equal(body.pool_usd, 2500);
  assert.equal(body.strategy.name, "Second");
  assert.equal(body.strategy.steps[0].when.conditions[0].value, 42);
  assert.equal(body.parallel[0].name, "Demo");
  assert.equal(body.parallel[0].steps.length, 0);
  await page.getByLabel("Send this draft and my edits to the assistant").check();
  await prompt.fill("Keep both and change the first stop.");
  await Promise.all([page.waitForResponse((r) => r.url().endsWith("/api/assistant") && r.request().method() === "POST"),
    prompt.press("Control+Enter")]);
  assert.deepEqual(writes.at(-1).body.study, body);
  await go("?run=combination");
  await page.locator(".day-member-result").first().waitFor();
  assert.equal(await page.getByRole("button", { name: "Approve automatic trading separately" }).count(), 1);
  await click("Approve automatic trading separately");
  await page.getByLabel("Describe your limits").fill("per trade $230, per trade 2 shares, daily loss $19, reserve $105");
  await click("Fill locally");
  assert.deepEqual(await amounts(), [230,2,19,105]);
  await click("Review automatic trading");
  await page.locator(".day-mandate").waitFor();
  assert.deepEqual(writes.at(-1),{ path: "/api/intraday/runs/combination/members/1/preview",
    body: { funding: { ticket_usd:230, daily_loss:19, max_shares:2, reserve_usd:105 }, revision:0, automatic:true } });
  const approve = page.getByRole("button", { name: "Authorise automatic paper trading" });
  assert(await approve.isDisabled());
  await page.locator(".day-funding input[autocomplete=off]").fill("AUTO sample");
  assert(await approve.isDisabled());
  await page.locator(".day-funding input[type=password]").fill("fixture");
  assert(await approve.isEnabled());
  await page.keyboard.press("Escape");
  // The historical strategy proposal is a read-only browser study. Neither a
  // draft nor a link starts it. The next question may request a replay with one click.
  await go("");
  const runId = "c".repeat(32);
  Object.assign(desk, { history: [{ ...sample, id: runId }], active: null, automation: null, drafts: [], source: "alpaca" });
  feeds.strategies.find((v) => v.key === "ivy").profile = profile;
  proposed = { kind: "intraday_history", archive };
  language = "zh";
  await page.reload();
  await page.getByText("历史复算 · 虚构组合", { exact: true }).waitFor({ state: "attached" });
  const marker = writes.length;
  const nth = () => reads.filter((p) => p.endsWith("/portfolio/history")).length;
  const initial = nth();
  await prompt.fill("North 和 Demo，只编排，不要自动回测");
  assert.equal(await page.getByText("编排并回测", { exact: true }).count(), 0);
  await prompt.fill("重跑虚构组合，没有原版就先不跑。现在不要回测");
  assert.equal(await page.getByText("编排并回测", { exact: true }).count(), 0);
  await prompt.fill("按原版做虚构组合三套组合回测，没有原版就先不跑");
  await click("编排并回测");
  await page.getByText(/未核齐要求的历史版本或策略数量/).waitFor();
  assert.equal(nth(), initial);
  await prompt.fill("原版虚构组合三套策略一起组合回测");
  await click("编排并回测");
  await page.getByText(/未核齐要求的历史版本或策略数量/).waitFor();
  assert.equal(nth(), initial);
  await prompt.fill("把 North 和 Demo 一起回测，别动实盘资金");
  await click("先看草稿");
  await page.locator(".day-proposal").waitFor();
  assert(writes.at(-1).body.text.startsWith("【日内回测】【历史策略】"));
  assert.equal(nth(), initial);
  await prompt.fill("虚构组合回测，单独对照。没有原版就先不跑");
  await click("编排并回测");
  const studyPanel = page.locator(".day-history-study");
  const table = studyPanel.locator("tbody tr");
  await studyPanel.locator(".day-history-export").waitFor();
  assert.equal(await table.count(), 4);
  assert.equal(await table.first().locator("td").nth(4).textContent(), "2");
  assert.equal(await table.last().locator("td").nth(4).textContent(), "3");
  assert.equal(nth(), initial + 1);
  assert.equal(await studyPanel.locator("[type=password]").count(), 0);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await studyPanel.getByText("核对版本和调整参数").click();
  await click("添加对照");
  await studyPanel.locator("input[type=number]").first().fill("200");
  assert.equal(await table.count(), 5);
  assert.equal(await table.last().locator("td").nth(4).textContent(), "0");
  await click("移除对照");
  assert.equal(await table.count(), 4);
  proposed = { kind: "intraday_history", archive: { ...archive,
    options: { ...archive.options, compare: [{ delay: 15 }, { single: true }] } } };
  await prompt.fill("重跑，单独对照 15 秒和同时持仓上限");
  await click("编排并回测");
  await studyPanel.getByText(/没有 15 秒的到达报价/).waitFor();
  assert.equal(await table.count(), 5);
  assert.equal(await table.first().locator("td").nth(4).textContent(), "2");
  assert.equal(await table.nth(3).locator("td").nth(4).textContent(), "—");
  assert.equal(await table.last().locator("td").nth(4).textContent(), "2");
  await click("收起结果");
  profile.policy = "d".repeat(64);
  await page.locator(".day-proposal").getByText("运行历史回测").click();
  await studyPanel.getByRole("alert").waitFor();
  assert.equal(nth(), initial + 2);
  assert.equal(await table.count(), 0);
  // Replacing only the sizing metadata cannot silently reprice an old proposal.
  profile.policy = archive.policy;
  proposed = { kind: "intraday_history", archive: { ...archive,
    options: { ...archive.options, capital: profile.capital, compare: [] },
    benchmark: { key: "other", revision: mark.history, policy: MARK_POLICY,
      terms: { group: "Other", start: mark.start, through: mark.through, capital: mark.capital, shares: 10, limit: 300 } } } };
  await prompt.fill("原版虚构组合和另一套标价研究，三套组合回测");
  await click("编排并回测");
  await studyPanel.getByText("快照与标价合计", { exact: true }).waitFor();
  const beforeChange = nth();
  for (const patch of [{ shares: 5 }, { shares: 10, limit: 150 }]) {
    await click("收起结果");
    Object.assign(mark.groups[0], patch);
    await page.locator(".day-proposal").getByText("运行历史回测").click();
    await studyPanel.getByText(/标价研究的交易日或版本不符/).waitFor();
    assert.equal(await studyPanel.locator(".day-mark-study").count(), 0);
  }
  assert.equal(nth(), beforeChange + 2); // only the original replay loaded
  await click("新对话");
  const simulated = { ...study, strategy: { ...strategy, include_rtpr: false, news_minutes: 0 } };
  proposed = { kind: "intraday", study: simulated, recipe: { strategy: { run_id: runId } } };
  await prompt.fill("重跑 " + "e".repeat(32));
  await page.getByText(/这段内容没有发送/).waitFor();
  await prompt.fill("按之前的方案重跑 " + runId);
  await click("编排并回测");
  await page.getByText(/请先核对这份新草稿/).waitFor();
  assert(!writes.at(-1).body.text.includes("【历史策略】"));
  assert(writes.slice(marker).every((r) => r.path === "/api/assistant"));
  proposed.replay_source = "alpaca";
  await prompt.fill("按原规则重跑两套策略组合回测");
  await click("编排并回测");
  await page.getByText(/未核齐要求的历史版本或策略数量/).waitFor();
  assert(writes.slice(marker).every((r) => r.path === "/api/assistant"));
  await prompt.fill("按原规则重跑");
  await click("编排并回测");
  await page.waitForURL("**/#/intraday?run=combination");
  assert.equal(writes.slice(marker).filter((r) => r.path.includes("/proposals/")).length, 1);
  assert(!writes.some(({path}) => path.endsWith("/authorise")));
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  console.log("Intraday desk passed");
} finally {
  await browser.close();
}
