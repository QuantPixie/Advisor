// Playwright regression for the Models page. Every request is fulfilled locally, with no model calls.
import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const screenshots = process.env.SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const web = new URL("../../advisor/web/", import.meta.url);
const dist = { n: 2, p50: 800, p90: 900, p95: 980 };
const absent = { n: 0, p50: null, p90: null, p95: null };
const history = {
  requests: 2, observed: 0, synthesized: 0, unknown: 2, coverage: 0, read_rate: null, write_rate: null,
  first_read_rate: null, followup_read_rate: null, read_tokens: null, write_tokens: null, input_tokens: null,
  write_30m_tokens: null, write_12h_tokens: null, input_cost: null, first_output_ms: absent,
  duration_ms: absent, output_tokens: absent, reasoning_tokens: absent, routes: [],
  page_reads: 0, repeat_page_reads: 0, repeat_page_rate: null,
};
const cache = {
  requests: 8, observed: 4, synthesized: 2, unknown: 2, coverage: 0.5, read_rate: 0.25, write_rate: 0,
  first_read_rate: 0, followup_read_rate: 0.5, input_tokens: 8192, read_tokens: 2048, write_tokens: 0,
  read_input_tokens: 8192, write_input_tokens: 4096, first_input_tokens: 4096, followup_input_tokens: 4096,
  write_30m_tokens: 0, write_12h_tokens: null, input_cost: 0.049, first_output_ms: dist,
  duration_ms: { n: 4, p50: 1900, p90: 3500, p95: 4000 }, output_tokens: dist, reasoning_tokens: absent,
  routes: [{ model: "gpt-6.3-astra", provider: "OpenAI", channel: "subscription", requests: 3, tokens: 5089, fast: true }],
  page_reads: 4, repeat_page_reads: 1, repeat_page_rate: 0.25,
};
const taskLabel = { zh: "研判", en: "Analysis" };
const model = "combo/gpt-6.3-astra";
const alternate = "combo/compact";
const standby = "combo/claude-opus-5-5";
const direct = "anthropic/claude-opus-5-5";
const task = "analysis";
const blank = { model: "", effort: "" };
const settings = { llm: { tasks: { [task]: { model, effort: "none" }, intraday: blank, calibration_judge: blank },
  fallbacks: { [task]: "@auto" }, fallback_efforts: { [task]: "" }, second_reviewer: "",
  advisors: { enabled: true, models: [], effort: "none" }, concurrency: 3 },
  analysis: { web_research: true } };

function usage(language, days) {
  const common = { tokens: 8940, calls: 6, errors: 0, by_state: {}, recent_errors: [], unpriced_tokens: 2000,
    last: "2026-12-11T21:00:00Z", kinds: [], input_tokens: 8000, output_tokens: 940, cache_read_tokens: 2048, cache_write_tokens: 0, cost: 0.12 };
  const point = { calls: 6, tokens: 8940, errors: 0, cost: 0.12 };
  const result = {
    bucket: "day", days, timezone: "America/New_York", totals: common, cache,
    models: [{ ...common, model, cache }, { ...common, model: "old-model", cache_read_tokens: 321, cache: history }],
    tasks: [{ ...common, task, label: taskLabel[language], models: [model, "old-model"], cache }],
    configurations: [
      { task, label: taskLabel[language], model, kind: "call", backend: "codex", effort: "high", verbosity: "medium",
        attachments: false, search: false, prompt_hash: "0123456789abcdef".repeat(4), tools_hash: "abcd", schema_hash: "bcde", cache },
      { task, label: taskLabel[language], model, kind: "call", backend: "codex", effort: "high", verbosity: "medium",
        attachments: true, search: true, prompt_hash: "fedcba9876543210".repeat(4), tools_hash: "abcd", schema_hash: "bcde",
        cache: { ...cache, page_reads: 2, repeat_page_reads: 0, repeat_page_rate: 0 } },
    ],
    series: [{ at: "2026-12-11", models: { [model]: point }, tasks: { [task]: point } }],
  };
  // Simulate a server from before request-level measurement after changing range.
  if (days === 7) return {
    ...result, cache: undefined, configurations: undefined,
    models: result.models.map((row) => ({ ...row, cache: undefined })),
    tasks: result.tasks.map((row) => ({ ...row, cache: undefined })),
  };
  return result;
}

// The two tasks that take one model each time. A blind review has a second reader beside the first.
const directLabel = { zh: { intraday: "日内计划和复盘", calibration_judge: "历史回放独立盲评" },
  en: { intraday: "Intraday plans and reviews", calibration_judge: "Independent blind review of historical replay" } };
const directRow = (language, name, extra) => ({ task: name, label: directLabel[language][name], direct: true, second: null,
  has_effort: true, effort: "low", efforts: ["low", "high"], model: "maker-a-new", makers: [],
  suggested: { model: "maker-a-new", effort: "low" }, ...extra });

const pageHtml = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><main style="padding:12px;max-width:1150px;margin:auto"><div id="mount"></div></main>
<script type="module">
import { render, html } from "/static/js/lib.js";
import { ModelsPage } from "/static/js/pages/models.js";
import { Meta, useRoute } from "/static/js/ui.js";
function Page() {
  const { params } = useRoute();
  return html\`<\${ModelsPage} group=\${params.group} />\`;
}
render(html\`<\${Meta.Provider} value=\${{}}><\${Page} /><//>\`, document.querySelector("#mount"));
</script>`;
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const width of [1280, 390]) for (const language of ["zh", "en"]) for (const theme of ["light", "dark"]) {
    const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 }, timezoneId: "America/New_York" });
    const errors = [], usageRequests = [];
    let saved = structuredClone(settings), settingsReads = 0, promptsReads = 0;
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", async (route) => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      assert.equal(url.hostname, "demo.invalid");
      if (path === "/api/settings" && req.method() === "PUT") {
        const patch = req.postDataJSON();
        assert.deepEqual(patch.llm.tasks[task], { model: alternate, effort: "low" });
        assert.equal(patch.llm.fallbacks[task], settingsReads === 1 ? standby : "@auto");
        assert.equal(patch.llm.fallback_efforts[task], settingsReads === 1 ? "high" : "");
        assert.equal(patch.llm.second_reviewer, settingsReads === 1 ? "" : "maker-c");
        assert.deepEqual(patch.llm.tasks.intraday, settingsReads === 1 ? blank : { model: "maker-c", effort: "high" });
        saved = patch;
        return route.fulfill({ json: saved });
      }
      assert.equal(req.method(), "GET");
      if (path === "/api/session") return route.fulfill({ json: { language } });
      if (path === "/api/settings") {
        settingsReads += 1;
        return route.fulfill({ json: saved });
      }
      if (path === "/api/prompts") {
        promptsReads++;
        return route.fulfill({ json: { prompts: {} } });
      }
      if (path === "/api/models") return route.fulfill({ json: {
        channel: { backend: "codex" }, modes: {}, advisors: { tasks: [], effort: "none", efforts: ["none", "low", "high"] },
        jev: { providers: [], uses: [], days: 30 },
        opencodex: { models: [
          { id: alternate, efforts: ["low"], providers: ["openai"] },
          { id: model, efforts: ["low", "high"], providers: ["openai"] },
          { id: direct, efforts: ["low", "max"], providers: ["anthropic"] },
          { id: "combo/mixed", efforts: ["high"], providers: ["anthropic", "openai"] },
          { id: standby, efforts: ["low", "high"], providers: ["anthropic"] },
          { id: "combo/chain", route: ["maker-a-new"], efforts: ["low"], maker: "a", single: false },
          { id: "relay/auto", efforts: ["low"], maker: "auto", single: false },
          { id: "maker-a-new", efforts: ["low", "high"], maker: "a", single: true },
          { id: "maker-a-old", efforts: ["low"], maker: "a", single: true },
          { id: "maker-b", efforts: ["low", "high"], maker: "b", single: true },
          { id: "maker-c", efforts: ["high"], maker: "c", single: true },
        ], mode: "shared" },
        plan: [{ task, label: taskLabel[language], has_effort: true, model: saved.llm.tasks[task].model,
          backup_automatic: true, backup_candidates: { anthropic: direct },
          backup_model: saved.llm.fallbacks[task] === "@auto" ? direct : saved.llm.fallbacks[task],
          backup_effort: saved.llm.fallback_efforts[task] || "low",
          suggested: { model, effort: "high" }, verbosity: "medium",
          ...(saved.llm.tasks[task].model === model ? { effort: "high", fallback: "effort", efforts: ["low", "high"] }
            : { effort: "low", efforts: ["low", "medium"] }) },
        directRow(language, "intraday"),
        directRow(language, "calibration_judge", { makers: ["a", "b"], second: { model: "maker-b", suggested: "maker-b" },
          // Once a second reviewer is saved, the subscription the first seat would have taken is gone.
          ...(saved.llm.second_reviewer && { model: "", suggested: { model: "", effort: "low" } }) })],
      } });
      if (path === "/api/models/usage") {
        const days = Number(url.searchParams.get("days"));
        usageRequests.push(days);
        return route.fulfill({ json: usage(language, days) });
      }
      if (path === "/") return route.fulfill({ body: pageHtml, contentType: "text/html" });
      if (!path.startsWith("/static/")) return route.abort();
      const ext = path.split(".").pop();
      const type = { js: "text/javascript", css: "text/css", json: "application/json", woff2: "font/woff2" };
      return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: type[ext] });
    });
    await page.goto("http://demo.invalid/");
    await page.evaluate((name) => { document.documentElement.dataset.theme = name; }, theme);
    const section = (name) => page.locator(`a[href="#/models?group=${name}"]`).click();
    await page.locator('a[href="#/models?group=channel"][aria-current=page]').waitFor();
    assert.equal(promptsReads, 0);
    assert.deepEqual(usageRequests, []);
    assert.equal(await page.locator(".task-table").count(), 0);
    const promptResponse = page.waitForResponse("**/api/prompts");
    await section("tasks");
    await promptResponse;
    const taskCell = page.locator(".task-table tbody tr").first();
    await taskCell.waitFor();
    assert.match(await taskCell.innerText(), /当前分配：combo\/gpt-6.3-astra|Assigned route: combo\/gpt-6.3-astra/);
    assert.match(await taskCell.innerText(), /生效强度：高|Assigned effort: High/);
    assert.match(await taskCell.innerText(), /请求输出详略：适中|Requested verbosity: Medium/);
    assert.match(await taskCell.innerText(), /选定线路不支持所设推理强度|selected route does not support the configured effort/);
    const advisorEffort = page.getByRole("combobox", { name: /顾问的推理强度|advisors' effort/i });
    assert.equal(await advisorEffort.inputValue(), "none");
    assert.equal(await advisorEffort.locator("option[value=none]").isDisabled(), false);
    const efforts = taskCell.locator("td:not(.task-model) select");
    assert.equal(await efforts.locator("option[value=none]").isDisabled(), true);
    const modelInput = taskCell.locator(".task-model input");
    const backup = taskCell.getByRole("combobox", { name: /备用模型|Fallback model for/i });
    const backupEffort = taskCell.getByRole("combobox", { name: /备用推理强度|Fallback effort for/i });
    assert.equal(await backup.inputValue(), "@auto");
    assert.ok((await taskCell.innerText()).includes(direct));
    assert.equal(await backupEffort.inputValue(), "");
    assert.deepEqual(await backupEffort.locator("option").evaluateAll((opts) => opts.map(o => o.value)), ["", "low", "max"]);
    await backupEffort.selectOption("max");
    assert.deepEqual(await backup.locator("option").evaluateAll((opts) => opts.map(o => o.value)), ["@auto", "", direct, standby]);
    await backup.selectOption(standby);
    assert.equal(await backupEffort.inputValue(), "");
    await backupEffort.selectOption("high");
    await backup.selectOption("");
    assert.equal(await backupEffort.count(), 0);
    await backup.selectOption(standby);
    assert.equal(await backupEffort.inputValue(), "");
    await backupEffort.selectOption("high");
    assert.equal(await modelInput.inputValue(), model);
    await modelInput.fill(alternate);
    assert.equal(await efforts.locator("option[value=none]").isDisabled(), true);
    assert.deepEqual(await efforts.locator("option:not(:disabled)").evaluateAll((options) => options.map(o => o.value)),
      ["", "low"]);
    await efforts.selectOption("low");
    await section("channel");
    await page.locator(".task-table").waitFor({ state: "hidden" });
    await section("tasks");
    await taskCell.waitFor();
    assert.equal(await modelInput.inputValue(), alternate);
    assert.equal(promptsReads, 1);
    assert.equal(await efforts.inputValue(), "low");
    await page.getByRole("button", { name: /^(保存|Save)$/ }).click();
    await efforts.locator("option[value=medium]").waitFor({ state: "attached" });
    assert.equal(settingsReads, 2);
    assert.equal(await efforts.inputValue(), "low");
    assert.equal(await backup.inputValue(), standby);
    assert.equal(await backupEffort.inputValue(), "high");
    await backup.selectOption("@auto");
    assert.equal(await backupEffort.inputValue(), "");

    const row = (name) => page.locator(".task-table tbody tr").filter({ hasText: directLabel[language][name] });
    const [desk, review] = [row("intraday"), row("calibration_judge")];
    const [first, second] = [review.locator("input").first(), review.locator("input").last()];
    const automatic = async (seat) => (await seat.getAttribute("placeholder")).split(/[：:]\s*/)[1];
    const clash = review.getByText(/须用不同厂商|different (makers|companies)/);
    assert.equal(await page.getByRole("combobox", { name: /备用模型|Fallback model for/i }).count(), 1);
    const offers = (list) => page.locator(`#${list} option:is([value="combo/chain"], [value="relay/auto"])`).count();
    assert.deepEqual([await offers("opencodex-models"), await offers("opencodex-single-models")], [2, 0]);
    assert.deepEqual([await automatic(first), await automatic(second)], ["maker-a-new", "maker-b"]);
    await second.fill("maker-a-old");  // the blank seat steps aside for the other family
    assert.equal(await automatic(first), "maker-b");
    assert.equal(await clash.count(), 0);
    await first.fill("maker-a-new");
    await clash.waitFor();
    await first.fill("");
    await second.fill("maker-c");  // one effort serves both, so only what both take can be chosen
    assert.deepEqual(await review.locator("select option:not(:disabled)").evaluateAll((opts) => opts.map((o) => o.value)),
      ["", "high"]);
    const retest = desk.getByText(/须重新回测|backtest/i);
    await desk.locator("input").fill("maker-a-new");  // what blank stands for, by its name
    await desk.locator("select").selectOption("low");
    assert.equal(await retest.count(), 0);
    await desk.locator("select").selectOption("high");
    await retest.waitFor();
    await desk.locator("input").fill("maker-c");
    await retest.waitFor();
    await desk.locator("select").selectOption("high");
    if (screenshots) for (const [name, node] of Object.entries({ desk, review }))
      await node.screenshot({ path: resolve(screenshots, `${width}-${language}-${theme}-${name}.png`) });

    await page.getByRole("button", { name: /^(保存|Save)$/ }).click();
    await taskCell.getByText(/当前备用：|Assigned fallback:/).waitFor();
    assert.equal(settingsReads, 3);
    assert.equal(await backup.inputValue(), "@auto");
    assert.equal(await modelInput.inputValue(), alternate);
    assert.equal(await automatic(first), undefined);  // no subscription of its own family to name
    await second.fill("maker-a-old");
    assert.equal(await automatic(first), "maker-b");
    await second.fill("maker-c");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await section("metrics");
    await page.getByRole("button", { name: /用量与花费|Usage and cost/i }).click();
    assert.match(await page.locator(".usage-table tr").filter({ hasText: "old-model" }).innerText(), /\b321\b/);
    const summary = page.locator("summary").filter({ hasText: /缓存与请求表现|Cache and request metrics/ });
    await summary.click();
    const metrics = summary.locator("..");
    const group = metrics.getByRole("combobox", { name: /查看模型|Model to inspect/ });
    assert.match(await metrics.innerText(), /50%/);
    assert.match(await metrics.innerText(), /0\.98/);
    assert.match(await metrics.innerText(), /2,048/);
    assert.match(await metrics.innerText(), /2,048 \/ 8,192 tokens/);
    const repeats = metrics.locator("dt:visible").filter({ hasText: /重复网页阅读|Repeat page reads/ }).locator("..");
    assert.match(await repeats.innerText(), /25% · 1 \/ 4/);
    await group.selectOption("old-model");
    assert.match(await metrics.innerText(), /0%/);
    assert.doesNotMatch(await metrics.innerText(), /2,048/);
    assert.match(await metrics.innerText(), /—/);
    assert.equal(await repeats.count(), 0);
    await group.selectOption(model);
    await metrics.locator("summary:visible").filter({ hasText: /实际服务线路|Routes that served/ }).click();
    assert.match(await metrics.innerText(), /gpt-6.3-astra · OpenAI · (订阅 · 快速档|Subscription · Fast tier)/);
    await metrics.locator("summary").filter({ hasText: /按请求配置查看|Breakdown by request configuration/ }).click();
    const config = metrics.getByRole("combobox", { name: /请求配置|Request configuration/ });
    await config.selectOption({ index: 1 });
    assert.match(await metrics.innerText(), /fedcba9876543210/);
    assert.match(await repeats.last().innerText(), /0% · 0 \/ 2/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(await metrics.locator(".usage-distributions").evaluateAll(
      (tables) => tables.every((table) => table.parentElement.scrollWidth <= table.parentElement.clientWidth + 1),
    ));
    if (screenshots) {
      await metrics.screenshot({ path: resolve(screenshots, `${width}-${language}-${theme}-metrics.png`) });
      await section("tasks");
      await taskCell.screenshot({ path: resolve(screenshots, `${width}-${language}-${theme}-assignment.png`) });
      await section("metrics");
    }
    await page.getByRole("tab", { name: /按任务|By task/i }).click();
    await page.locator("summary").filter({ hasText: /缓存与请求表现|Cache and request metrics/ }).click();
    await page.getByRole("combobox", { name: /查看任务|Task to inspect/ }).selectOption(task);
    await page.getByRole("tab", { name: /7 天|7 days/i }).click();
    await page.waitForFunction(() => ![...document.querySelectorAll("summary")].some((node) => /缓存与请求表现|Cache and request metrics/.test(node.textContent)));
    assert.equal(usageRequests[0], 30);
    assert.equal(usageRequests.at(-1), 7);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`Passed ${width}px ${language} ${theme}: fallback, cache coverage, repeat reads, request configuration, tasks, legacy payload.`);
  }
} finally {
  await browser.close();
}
