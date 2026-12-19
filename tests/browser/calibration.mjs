// Start with uv run python tests/browser/calibration_demo.py 18685 in a separate terminal.
// Always use a disposable local dashboard running the real API and a fake decision provider.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const screenshots = process.env.SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const base = "http://127.0.0.1:" + Number(process.argv[2] || 18685);
const marker = await fetch(base + "/test-only/calibration", { redirect: "error" });
assert.deepEqual(await marker.json(), { isolated: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const errors = [];
const api = async (path) => (await fetch(base + "/api/" + path)).json();
const mode = async (use = "screen") => (await api("models")).jev.uses.find(r => r.use === use).mode;
const report = (id) => api("calibration/" + id);
async function open(width, lang, theme) {
  const user = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 960 } });
  const page = await user.newPage();
  page.setDefaultTimeout(14000);
  const response = await page.request.put(base + "/api/settings", { data: { reader: { language: lang } } });
  assert.equal(response.status(), 200);
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", r => { if (r.status() >= 400) errors.push(r.url() + " " + r.status()); });
  await page.addInitScript(t => localStorage.setItem("qp.theme", t), theme);
  return page;
}
async function check(page, name, selector) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name);
  if (screenshots) {
    const target = selector ? page.locator(selector) : page;
    await target.screenshot({ path: resolve(screenshots, name + ".png"), animations: "disabled" });
  }
  console.log("OK", name);
}
async function preview(page, use = "screen", model = "liquid/d1.2", n = 300, reviewMode = "") {
  const fields = page.locator(".cal-fields select");
  await fields.first().selectOption(model);
  await fields.nth(1).selectOption(use);
  if (reviewMode) await page.locator(`input[name="cal-setup-mode"][value="${reviewMode}"]`).check();
  await page.locator(".cal-fields input[type=number]").fill(String(n));
  const before = (await api("calibration")).runs.length;
  await page.locator(".cal-setup button[type=submit]").click();
  await page.locator(".cal-setup .cal-preview .cal-confirm input").waitFor();
  assert(await page.locator(".cal-setup .cal-preview button").isDisabled());
  assert.equal((await api("calibration")).runs.length, before);
}
async function start(page, { progress = true } = {}) {
  await page.locator(".cal-setup .cal-confirm input").check();
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/calibration/start")),
    page.locator(".cal-setup .cal-preview button").click(),
  ]);
  assert.equal(response.status(), 200);
  if (progress) await page.locator(".cal-report progress[aria-label]").waitFor();
  return response.json();
}

async function openReport(page, id) {
  const runs = (await api("calibration")).runs;
  const index = runs.findIndex(row => row.id === id);
  assert(index >= 0, id);
  await page.locator(".cal-history-item").nth(index).click();
  await page.locator(".cal-report").waitFor();
}
async function switchReview(page, id, value) {
  const radio = page.locator(`input[name="cal-report-mode"][value="${value}"]`);
  const [reply] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith(`/${id}/mode`) && r.request().method() === "POST"),
    radio.click(),
  ]);
  assert.equal(reply.status(), 200);
  const run = await reply.json();
  assert.equal(run.mode, value);
  await page.locator(`input[name="cal-report-mode"][value="${value}"]:checked`).waitFor();
  return run;
}
async function reviewPreview(page, id) {
  const before = await report(id);
  await page.locator(".cal-mode-panel button").click();
  const preview = page.locator(".cal-ai-preview");
  await preview.waitFor();
  assert(await preview.locator("button").isDisabled());
  assert.equal((await report(id)).ai.state, before.ai.state);
  await preview.locator("summary").click();
  assert.match(await preview.locator("details").innerText(), /demo-local → demo-metered-api/);
  assert.match(await preview.innerText(), /gpt-6.3-astra/);
  return preview;
}
async function startReview(page, id, preview) {
  await preview.locator("input").check();
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith(`/${id}/review/start`)),
    preview.locator("button").click(),
  ]);
  assert.equal(response.status(), 200);
  await page.locator(".cal-ai-status progress").waitFor();
}
async function activateAndRollback(page, run, lang) {
  const activate = page.getByRole("button", { name: lang === "zh" ? "正式启用" : "Activate", exact: true });
  const rollback = page.getByRole("button", { name: lang === "zh" ? "退回试运行" : "Return to trial mode", exact: true });
  assert.equal(run.can_activate, true);
  assert.equal(await mode(run.use), "shadow");
  await activate.click();
  await rollback.waitFor();
  assert.equal(await mode(run.use), "on");
  assert.equal((await report(run.id)).human, run.human);
  await rollback.click();
  await activate.waitFor();
  assert.equal(await mode(run.use), "shadow");
}
async function oldReview(page) {
  const legacy = "demo-review-legacy";
  await openReport(page, legacy);
  const starting = await report(legacy);
  assert.equal(starting.total, 300);
  assert.equal(starting.required, 68);
  assert.equal(starting.actions, 48);
  assert.equal(starting.wrong, 2);
  assert.equal(starting.human, 13);
  assert.equal(starting.pending_count, 0);
  assert.equal(starting.remaining, 55);
  assert.equal(starting.mode, "mixed");
  assert.equal(starting.early_stop, true);
  assert.equal(starting.can_activate, false);
  assert.equal(starting.can_extend, false);
  await page.getByRole("heading", { name: "已确定本批无法达标" }).waitFor();
  assert.equal(await page.locator(".cal-review").count(), 0);
  assert.match(await page.locator(".cal-report .cal-facts").first().innerText(), /55/);
  await check(page, "mobile-review-stopped", ".cal-report");
  await page.getByRole("button", { name: "继续诊断", exact: true }).click();
  await page.locator(".cal-mode-panel input").first().waitFor();
  assert.equal((await report(legacy)).diagnose, true);
  assert.equal((await switchReview(page, legacy, "manual")).human, 13);
  await page.locator(".cal-evidence-columns").waitFor();
  assert.match((await page.locator(".cal-evidence-new mark.cal-number").allTextContents()).join(" "), /95/);
  assert.match((await page.locator(".cal-evidence-old mark.cal-number").allTextContents()).join(" "), /110/);
  await page.locator(".cal-evidence summary").click();
  assert.match(await page.locator(".cal-evidence details").innerText(), /<img src=/);
  assert.equal(await page.locator(".cal-evidence img").count(), 0);
  await page.locator(".cal-evidence summary").click();
  assert.equal(await page.locator(".cal-errors").count(), 0);
  await check(page, "mobile-blind-evidence-diff", ".cal-review");
  assert.equal((await switchReview(page, legacy, "auto")).human, 13);
  assert.match(await page.locator(".cal-mode-panel .selected").innerText(), /无需人工抽查，达标后可正式启用/);
  const preview = await reviewPreview(page, legacy);
  assert.match(await preview.innerText(), /本次评审仅供诊断/);
  await check(page, "mobile-ai-review-budget", ".cal-ai-preview");
  await startReview(page, legacy, preview);
  await page.locator(".cal-ai-status button").click();
  await page.locator(".cal-ai-status").getByText("AI 评审已取消", { exact: true }).waitFor();
  assert.equal((await report(legacy)).human, 13);
  assert.equal(await page.locator(".cal-mode-actions button").count(), 0);
}
async function acceptanceReview(page) {
  const id = "demo-review-acceptance";
  await openReport(page, id);
  assert.equal((await switchReview(page, id, "auto")).human, 0);
  const preview = await reviewPreview(page, id);
  assert.doesNotMatch(await preview.innerText(), /diagnostic/i);
  await startReview(page, id, preview);
  await page.locator(".cal-ai-status").getByText("AI review complete", { exact: true }).waitFor();
  const automatic = await report(id);
  assert.equal(automatic.state, "passed");
  assert.equal(automatic.human, 0);
  assert.equal(automatic.human_pending, 0);
  assert.equal(automatic.ai.reviewed, 100);
  assert.equal(await page.locator(".cal-review").count(), 0);
  await check(page, "desktop-auto-passed", ".cal-report");
  await activateAndRollback(page, automatic, "en");
  let run = await switchReview(page, id, "mixed");
  assert.equal(run.can_activate, false);
  if (!run.can_label) {
    await startReview(page, id, await reviewPreview(page, id));
    await page.locator(".cal-ai-status").getByText("AI review complete", { exact: true }).waitFor();
    run = await report(id);
  }
  await page.locator(".cal-review .cal-case").waitFor();
  assert(run.human_pending >= 10, JSON.stringify(run.ai));
  assert.equal(run.can_activate, false);
  assert.equal(await page.locator(".cal-errors").count(), 0);
  assert.equal(await page.locator(".cal-mode-actions button").count(), 0);
  await check(page, "desktop-mixed-audit-pending", ".cal-report");
  while (run.human_pending) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith(`/${id}/label`)),
      page.locator(".cal-case .cal-actions button").first().click(),
    ]);
    assert.equal(response.status(), 200);
    const updated = await response.json();
    assert.equal(updated.human, run.human + 1);
    run = updated;
  }
  assert(run.human >= 10);
  await activateAndRollback(page, run, "en");
  await check(page, "desktop-mixed-audit-complete", ".cal-report");
}

try {
  const page = await open(390, "zh", "dark");
  await page.goto(base + "/#/models");
  await page.locator('.page-head a[href="#/models/calibration"]').click();
  await page.locator(".cal-setup").waitFor();
  await check(page, "mobile-entry");
  await preview(page);
  await check(page, "mobile-preview", ".cal-preview");
  await start(page);
  await page.locator(".cal-progress button").click();
  await page.locator(".cal-report-heading").getByText("已取消", { exact: true }).waitFor();
  assert.equal(await mode(), "shadow");
  await preview(page);
  await start(page);
  await page.getByRole("button", { name: "正式启用", exact: true }).waitFor();
  assert.equal(await mode(), "shadow");
  await check(page, "mobile-passed", ".cal-report");
  await page.getByRole("button", { name: "正式启用", exact: true }).click();
  await page.getByRole("button", { name: "退回试运行", exact: true }).waitFor();
  assert.equal(await mode(), "on");
  await page.reload();
  await page.locator(".cal-history-item").first().click();
  await page.getByRole("button", { name: "退回试运行", exact: true }).click();
  await page.getByRole("button", { name: "正式启用", exact: true }).waitFor();
  assert.equal(await mode(), "shadow");
  await page.goto(base + "/#/team");
  await page.locator('.model-workflow a[href*="use=same_story"]').click();
  await page.locator("#cal-use-same_story details[open]").waitFor();
  assert.equal(await page.locator(".cal-fields select").nth(1).inputValue(), "same_story");
  await check(page, "mobile-diagnostics", "#cal-use-same_story");
  assert.equal((await api("calibration")).review_modes, true);
  await preview(page, "expedite", "liquid/d1.2", 20, "manual");
  await start(page, { progress: false });
  await page.locator(".cal-voluntary > summary").click();
  await page.locator(".cal-review .cal-case").waitFor();
  assert.equal(await page.locator(".cal-errors").count(), 0);
  await page.locator(".toast").first().waitFor({ state: "hidden" });
  await check(page, "mobile-review", ".cal-review");
  await page.locator(".cal-review").getByText("无法判断", { exact: true }).click();
  await page.locator(".cal-review").getByText(/还剩 19 条/).waitFor();
  await page.getByRole("button", { name: "准备增量补样" }).click();
  assert.equal(await page.locator(".cal-fields select").nth(1).inputValue(), "expedite");
  assert(await page.locator(".cal-fields select").first().isDisabled());
  assert(await page.locator('.cal-fields input[value="0"]').isChecked());
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/calibration/preview")),
    page.locator(".cal-setup button[type=submit]").click(),
  ]);
  assert.equal(response.status(), 200);
  const supplement = await response.json();
  assert.equal(supplement.inherited, 20);
  assert.equal(supplement.inherited_labels, 1);
  assert.equal(supplement.inherited_actions, 20);
  assert.equal(supplement.target, 50);
  await page.locator(".cal-setup .cal-preview").waitFor();
  await check(page, "mobile-supplement", ".cal-setup");
  // The first batch already has one human denial. Let AI handle the other 49 cases.
  await page.locator('input[name="cal-setup-mode"][value="auto"]').check();
  await page.locator(".cal-fields input[type=number]").fill("30");
  await page.locator(".cal-setup button[type=submit]").click();
  const { id } = await start(page, { progress: false });
  await page.locator('input[name="cal-report-mode"][value="auto"]:checked').waitFor();
  await startReview(page, id, await reviewPreview(page, id));
  await page.getByRole("button", { name: "正式启用", exact: true }).waitFor();
  const passed = await report(id);
  assert.equal(passed.ai.reviewed, 49);
  assert.equal(passed.human, 1);
  assert.equal(passed.wrong, 1);
  assert.equal(passed.human_pending, 0);
  await check(page, "mobile-auto-passed", ".cal-report");
  await activateAndRollback(page, passed, "zh");
  await oldReview(page);
  await page.close();

  const desktop = await open(1440, "zh", "light");
  await desktop.goto(base + "/#/models/calibration");
  await desktop.locator(".cal-fields select").first().waitFor();
  await check(desktop, "desktop-entry");
  await preview(desktop, "screen", "liquid/d1.2-ultra");
  await start(desktop, { progress: false });
  await desktop.locator(".cal-report-heading").getByText("未达标").waitFor();
  assert.equal(await desktop.locator(".cal-mode-actions button").count(), 0);
  await desktop.locator(".cal-errors summary").click();
  await desktop.locator(".cal-errors article").first().waitFor();
  await check(desktop, "desktop-errors");
  assert.equal(await mode(), "shadow");
  await desktop.close();
  const acceptance = await open(1440, "en", "light");
  await acceptance.goto(base + "/#/models/calibration");
  await acceptanceReview(acceptance);
  await acceptance.close();
  const small = await open(320, "en", "light");
  await small.goto(base + "/#/team");
  await small.locator('.model-workflow a[href*="use=plan_basis"]').click();
  await small.locator("#cal-use-plan_basis details[open]").waitFor();
  await check(small, "small-en", "#cal-use-plan_basis");
  assert.match(await small.locator("#cal-use-plan_basis").innerText(), /[a-z]{5}/);
  await small.locator("#cal-use-plan_basis a").click();
  const field = small.locator("#decision-mode-plan_basis select");
  await field.waitFor();
  assert(await field.locator('option[value="on"]').isDisabled());
  await check(small, "small-mode", "#decision-mode-plan_basis");
  assert.deepEqual(errors, []);
  console.log("PASS. No page errors or error responses.");
} finally {
  await browser.close();
}
