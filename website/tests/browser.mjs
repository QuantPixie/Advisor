import { checkTutorial } from "./tutorial.mjs";
import { checkViewer, checkRefresh, prepare } from "./visitor.mjs";
import { release, repo } from "../scripts/parts.mjs";
import { chromium, webkit, firefox } from "playwright";
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";

const base = process.env.SITE_URL || "http://127.0.0.1:8794";
const local = ["localhost","127.0.0.1"].includes(new URL(base).hostname);
const out = process.env.SCREENSHOTS;
if (out) await mkdir(out, { recursive: true });
const engine = { chromium, webkit, firefox }[process.env.BROWSER || "chromium"];
const browser = await engine.launch(engine === chromium ? { executablePath: process.env.CHROMIUM } : {});
const errors = new Set();
async function audit(page, key) {
  const issues = await page.evaluate(async () => {
    const report = await window.axe.run({
      runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
    });
    return report.violations.map((v) => [v.id, v.nodes.slice(0, 3).map((n) => [n.target, n.failureSummary])]);
  });
  for (const issue of issues) errors.add(key + " " + JSON.stringify(issue));
}

async function checkHome({ page, at, home, lang, light, width, fit, snap, label }) {
  const image = await at(".scene img").evaluate(async (el) => { await el.decode(); return el.currentSrc; });
  assert.ok(image.endsWith(width <= 860 ? "/range-sm.webp" : "/range.webp"));
  const logo = await at(".mast .brand path").evaluateAll((paths) => paths.map(p => getComputedStyle(p).fill));
  assert.deepEqual(logo, Array(2).fill(light ? "rgb(0, 0, 0)" : "rgb(255, 255, 255)"));
  assert.ok(await at(".motion").evaluate((node) => node.hasAttribute("data-paused")));
  await at(".motion").click();
  assert.ok(!(await at(".motion").evaluate((node) => node.hasAttribute("data-paused"))));
  await at("body.moving").waitFor();
  await at(".motion").click();
  await at("body:not(.moving)").waitFor();
  assert.ok(await at(".repo-link").isVisible());
  assert.equal(await at(".repo-link").getAttribute("href"), "https://github.com/QuantPixie/Advisor");
  assert.equal(await at(".hero .start").getAttribute("href"), home + "plan/");
  await page.mouse.move(0, 0);
  await snap("home");
  await audit(page, label);

  // One of the three outcomes is open, by mouse and by keyboard.
  const cards = at(".outcome");
  for (const [i, act] of [[0, "click"], [1, "Enter"], [2, "Space"]]) {
    const pick = cards.nth(i).locator(".pick");
    if (act === "click") await pick.click();
    else await pick.press(act);
    assert.deepEqual(await at(".outcome .pick").evaluateAll((all) => all.map((node) => node.getAttribute("aria-pressed"))), [0, 1, 2].map((n) => String(n === i)));
    // A phone leaves out the sentence, so the outcome without buttons has nothing to unfold there.
    await page.waitForFunction((n) => [...document.querySelectorAll(".outcome .slip")].every((slip, j) =>
      (slip.getBoundingClientRect().height > 20) === (j === n && (innerWidth > 860 || !!slip.querySelector(".keys")))), i);
    await fit();
  }

  // Five steps, each with the screenshot of this language, theme and width, and its full size.
  const story = at(".flow > li");
  assert.equal(await story.count(), 5);
  for (let i = 0; i < 5; i++) {
    const item = story.nth(i), step = item.locator(".step"), shot = item.locator(".shot");
    await step.scrollIntoViewIfNeeded();
    await step.click();
    assert.equal(await step.getAttribute("aria-pressed"), "true");
    await shot.waitFor();
    await shot.scrollIntoViewIfNeeded();
    const picture = shot.locator("img:visible");
    assert.equal(await picture.count(), 1);
    const source = await picture.evaluate(async (img) => { await img.decode(); return img.currentSrc; });
    assert.match(source, new RegExp(`/shots/[a-z]+-${lang}-${light ? "light" : "dark"}-${width <= 860 ? "tall" : "wide"}\\.webp$`));
    assert.ok((await picture.getAttribute("alt")).length > 10);
    await shot.click();
    const large = at("dialog img");
    await large.waitFor();
    await large.evaluate((img) => img.decode());
    assert.equal(await large.evaluate((img) => img.currentSrc), source);
    if (i === 0) await snap("enlarged");
    if (i % 2) await at("dialog button").click();
    else await page.keyboard.press("Escape");
    await at("dialog").waitFor({ state: "hidden" });
    await fit();
  }
  if (width > 860) {
    await at(".replay").click();
    await at(".flow[data-playing]").waitFor();
    await at(".replay").click();
    await at(".flow:not([data-playing])").waitFor();
  }
  await at("#rules").scrollIntoViewIfNeeded();
  await snap("rules");

  // Older addresses point at these answers, so the link opens them.
  for (const id of ["free", "always-on"]) {
    await page.goto(base + home + "#" + id);
    await at(`#${id}[open]`).waitFor();
    assert.ok(await at(".language").evaluate((link, hash) => link.href.endsWith(hash), "#" + id));
  }
  const folded = at("#safety details:not([open]) summary").first();
  await folded.click();
  await fit();
}

// The example takes an order as far as the last button, and nothing leaves the page.
async function checkPlan({ page, at, home, width, fit, snap, label }) {
  const sent = [], record = (request) => { if (request.method() !== "GET" || request.url().includes("/api/")) sent.push(request.url()); };
  page.on("request", record);
  await page.goto(base + home + "plan/");
  const cases = at(".case"), wide = width > 860;
  assert.equal(await cases.count(), 3);
  for (const [i, order] of [[0, true], [1, false], [2, true]]) {
    const item = cases.nth(i), pick = item.locator(".pick"), detail = item.locator(".detail");
    if (!(await detail.isVisible())) await pick.click();
    await detail.waitFor();
    assert.equal(await pick.getAttribute("aria-expanded"), "true");
    if (wide) assert.equal(await at(".case .detail:visible").count(), 1);
    assert.equal(await item.locator(".ticket").count(), Number(order));
    if (order) {
      const next = item.locator("[data-next]:visible");
      await next.click();
      await next.click();
      await item.locator('[role="status"]').waitFor();
      assert.equal(await next.count(), 0);
      if (!i) await snap("plan-order");
      await item.locator("[data-again]").click();
      await next.waitFor();
    }
    if (!wide) {
      await pick.click();
      await detail.waitFor({ state: "hidden" });
    }
    await fit();
  }
  await page.evaluate(() => scrollTo(0, 0));
  await snap("plan");
  await audit(page, label + " plan");
  assert.deepEqual(sent, []);
  page.off("request", record);
}

async function checkDownload({ page, at, home, width, fit, snap, label }) {
  await page.goto(base + home + "download/");
  assert.equal(await at("[data-os]").count(), 3);
  const links = await at("[data-os] .files a").evaluateAll((all) => all.map((link) => link.href));
  assert.ok([0, 5].includes(links.length) && new Set(links).size === links.length, label + " installers");
  for (const link of links) assert.ok(link.startsWith(`${repo}/releases/download/${release}/`), link);
  // This browser reports a computer whatever the width of its window.
  assert.ok(await at(".phone").isHidden());
  assert.equal(await at("[data-mine]").count(), 1);
  await fit();
  await snap("download");
  if (width === 390) await audit(page, label + " download");
}

async function checkSources({ page, at, home, width, fit, snap }) {
  await page.goto(base + home);
  await at("#sources").click();
  await at("#task-data").waitFor({ state: "visible" });
  assert.equal(page.url(), base + home + "sources/");
  await fit();
  for (const [table, counts] of [
    ["data", [21, 16, 15, 15, 12, 12, 7, 10, 6, 5, 2]],
    ["accounts", [9, 9, 5, 1, 2, 4, 6, 3, 8, 1, 9]],
  ]) {
    const select = at("#task-" + table);
    const visible = at("#table-" + table + " tbody tr:visible");
    for (const [i, n] of counts.entries()) {
      await select.selectOption({ index: i });
      assert.equal(await visible.count(), n);
      assert.equal(await visible.first().locator("td:visible").count(), i ? 1 : 10);
      if (table === "data" && i === 5) assert.match((await visible.allTextContents()).join(" "), /RTPR/);
      if (table === "data" && i === 10)
        assert.deepEqual(await visible.locator("th").allTextContents(), ["Alpaca", "Tradier"]);
    }
    await select.selectOption(await select.getAttribute("data-initial"));
  }
  await fit();
  await snap("sources");
  if (width === 390) {
    await at("#task-data").selectOption("news");
    assert.match(await at("#tip-data").textContent(), /RTPR/);
    assert.equal(new URL(page.url()).searchParams.get("data"), "news");
    await at(".language").click();
    await at("#task-data").waitFor({ state: "visible" });
    assert.equal(await at("#task-data").inputValue(), "news");
    await at(".language").click();
    await at("#task-data").waitFor({ state: "visible" });
    await at("#task-data").selectOption("live");
  }
  await at("summary").first().click();
  assert.equal(await at("details[open] dd").count(), 9);
  await fit();
}

async function check(width, height, lang, light) {
  const home = lang === "zh" ? "/zh/" : "/";
  const label = width + " " + lang + " " + (light ? "light" : "dark");
  const page = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce", colorScheme: light ? "light" : "dark" });
  await page.addInitScript({ path: createRequire(import.meta.url).resolve("axe-core/axe.min.js") });
  page.setDefaultTimeout(12000);
  page.on("pageerror", (err) => errors.add(label + " " + err.message));
  let takingScreenshot = false;
  page.on("console", (msg) => {
    // Playwright WebKit temporarily appends a "body {}" style to sync animations
    // during capture. The production CSP intentionally rejects that inline rule.
    if (
      engine === webkit &&
      takingScreenshot &&
      msg.text().startsWith("Refused to apply a stylesheet because its hash")
    )
      return;
    if (msg.type() === "error" && !msg.text().includes("404"))
      errors.add(label + " " + msg.text().slice(0, 280));
  });
  const at = (sel) => page.locator(sel);
  const snap = async (suffix) => {
    if (!out) return;
    takingScreenshot = true;
    try {
      await page.screenshot({ path: out + "/" + label.replaceAll(" ", "-") + "-" + suffix + ".png" });
    } finally {
      takingScreenshot = false;
    }
  };
  const fit = async () =>
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
      label + " " + page.url(),
    );
  assert.equal((await page.goto(base + home)).status(), 200);
  if (light) await at(".theme").click();
  await page.evaluate(() => document.fonts.ready);
  await fit();
  assert.equal(await at("html").getAttribute("data-theme"), light ? "light" : "dark");
  assert.equal(await at('meta[name="theme-color"]').getAttribute("content"), light ? "#ffffff" : "#000000");
  const all = { page, at, home, lang, light, width, fit, snap, label };
  await checkHome(all);
  await checkPlan(all);
  await checkDownload(all);
  await checkSources(all);
  assert.equal(await at("html").getAttribute("data-theme"), light ? "light" : "dark");
  await at(".language").click();
  assert.ok(page.url().endsWith(lang === "zh" ? "/sources/" : "/zh/sources/"));
  await at(".language").click();
  if (width <= 1060) {
    await page.waitForLoadState("domcontentloaded");
    await at(".menu").click();
    await at("#nav").waitFor({ state: "visible" });
    await snap("menu");
    await page.keyboard.press("Escape");
    assert.equal(await at(".menu").getAttribute("aria-expanded"), "false");
    await at(".menu").click();
  }
  await at('#nav a[href$="/demo/"]').click();
  await page.waitForURL(base + home + "demo/");
  await checkViewer({page, home, width, fit, snap, base, label, audit, local});
  await checkTutorial({ page, base, home, lang, fit, snap, label });
  for (const path of ["pro/", "brand/", "privacy/", "terms/", "sources/", "plan/", "download/", "not-found/"]) {
    const response = await page.goto(base + home + path);
    // Firefox exposes the 304 used to revalidate an already visited page.
    if (path === "not-found/") assert.equal(response.status(), 404);
    else {
      assert.ok([200, 304].includes(response.status()), label + " " + path + " " + response.status());
      assert.equal(
        await at('link[rel="canonical"]').getAttribute("href"),
        "https://quantpixie.com" + home + path,
      );
    }
    assert.equal(await at("html").getAttribute("lang"), lang === "zh" ? "zh-Hans" : "en");
    await fit();
    if (path === "pro/") await snap("pro");
    if (width === 390 && (path === "pro/" || (lang === "en" && !light))) await audit(page, label + " " + path);
  }
  await page.close();
  console.log("Checked", label);
}

// Everything a reader needs is on the page without scripts.
async function checkWithoutScripts() {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, javaScriptEnabled: false });
  const heights = (selector) => page.locator(selector).evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().height));
  await page.goto(base + "/zh/");
  const slips = await heights(".outcome .slip");
  assert.ok(slips.length === 3 && slips.every((height) => height > 20), "outcomes open without scripts " + slips);
  const cards = await page.locator(".outcome").evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect()).map(({ top, bottom }) => [top, bottom]));
  assert.ok(cards.every(([top], i) => !i || top >= cards[i - 1][1]), "outcomes stay apart " + cards);
  assert.equal(await page.locator(".flow .shot:visible").count(), 5);
  assert.equal(await page.locator(":is(.replay, .motion, .theme, .menu, .keys):visible").count(), 0);
  await page.goto(base + "/zh/plan/");
  assert.equal(await page.locator(".case .detail:visible").count(), 3);
  assert.equal(await page.locator(".acts:visible").count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["/", "/zh/", "/zh/plan/", "/privacy/"]) {
    await page.goto(base + path);
    assert.equal(await page.locator("#nav a:not(.button):visible").count(), 5);
    const [bar, text] = [await page.locator(".nav-bar").boundingBox(), await page.locator("h1").boundingBox()];
    assert.ok(bar.y + bar.height <= text.y, "the menu row leaves the heading clear on " + path);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  await page.close();
}

const widths = [
  320, 360, 365, 366, 375, 390, 414, 460, 461, 600, 768, 860, 861, 920, 1000, 1001, 1060, 1061, 1180, 1181,
  1239, 1240, 1280, 1366, 1399, 1400, 1440, 1536, 1920, 2560,
];
async function checkWidths() {
  const page = await browser.newPage({ reducedMotion: "reduce" });
  for (const path of ["/", "/zh/", "/plan/", "/zh/plan/", "/pro/", "/zh/pro/", "/download/", "/zh/download/", "/sources/", "/brand/"]) {
    await page.goto(base + path);
    await page.evaluate(() => document.fonts.ready);
    for (const width of widths) {
      await page.setViewportSize({ width, height: width < 768 ? 780 : 900 });
      const failures = await page.evaluate(async () => {
        await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const issues = [], box = (node) => node.getBoundingClientRect();
        if (document.documentElement.scrollWidth > innerWidth) issues.push("overflow");
        if (!document.querySelector(".hero")) return issues;
        const title = document.querySelector("h1");
        if (title.clientHeight / parseFloat(getComputedStyle(title).lineHeight) > 2.2) issues.push("headline wraps");
        // The scene must not cover the buttons, and its labels stay readable and clear of the text.
        for (const link of document.querySelectorAll(".entry a")) {
          const r = box(link);
          if (r.bottom <= innerHeight && !link.contains(document.elementFromPoint(r.x + r.width / 2, r.bottom - 4))) issues.push("blocked action");
        }
        const words = [title, ...document.querySelectorAll(".hero .lede, .hero .entry a")].map((node) => {
          const range = document.createRange();
          range.selectNodeContents(node);
          return range.getBoundingClientRect();
        });
        for (const label of document.querySelectorAll(".flag, .outcome")) {
          const { left, top, right, bottom } = box(label);
          if (left < 0 || right > innerWidth) issues.push("clipped label");
          const others = label.matches(".flag") ? [...document.querySelectorAll(".outcome")].map(box) : [];
          if ([...words, ...others].some((w) => w.left < right && w.right > left && w.top < bottom && w.bottom > top)) issues.push("label over text " + label.className);
        }
        return issues;
      });
      if (failures.length) errors.add(path + " " + width + " " + failures.join(", "));
    }
  }
  await page.close();
}

// What moves by itself: the scene on screen, the story once, the crossed out word.
async function checkMotion() {
  const page = await browser.newPage({ reducedMotion: "no-preference", viewport: { width: 1440, height: 900 } });
  await page.goto(base);
  await page.waitForSelector("body.moving");
  const first = await page.locator(".outcome[data-on]").getAttribute("data-outcome");
  await page.waitForFunction((name) => document.querySelector(".outcome[data-on]").dataset.outcome !== name, first, { timeout: 12000 });
  await page.evaluate(() => scrollTo({ top: document.body.scrollHeight, behavior: "instant" }));
  await page.waitForSelector("body:not(.moving)");
  await page.locator(".flow").evaluate((node) => node.scrollIntoView({ block: "center", behavior: "instant" }));
  await page.waitForSelector(".flow[data-playing] > li:nth-child(2)[data-on]");
  await page.locator(".flow .step").nth(3).click();
  await page.waitForSelector(".flow:not([data-playing]) > li:nth-child(4)[data-on]");
  await page.locator("#rules").evaluate((node) => node.scrollIntoView({ block: "center", behavior: "instant" }));
  await page.waitForFunction(() => !document.querySelector(".veto").classList.contains("staged"));
  await page.evaluate(() => scrollTo({ top: 0, behavior: "instant" }));
  await page.waitForSelector("body.moving");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.waitForSelector(".motion[data-paused]");
  await page.close();
}

try {
  if (local) prepare();
  for (const width of [1440, 390])
    for (const lang of ["en", "zh"]) {
      await Promise.all([false, true].map((light) => check(width, width === 390 ? 844 : 900, lang, light)));
    }
  if (engine !== webkit) await checkWithoutScripts();
  await checkWidths();
  await checkMotion();
  await checkRefresh(browser, base, widths);
  const result = await browser.newPage();
  for (const [path, status, target] of [
    ["/community?lang=zh&post=example", 302, "/"], ["/zh/pricing/", 302, "/zh/#free"], ["/cloud/", 302, "/#always-on"], ["/zh/open-source/", 308, "/zh/download/"],
  ]) {
    const response = await result.request.get(base + path, { maxRedirects: 0 });
    assert.equal(response.status(), status);
    assert.equal(response.headers().location, base + target);
  }
  assert.equal((await result.request.get(base + "/_visits")).status(), 404);
  assert.deepEqual([...errors], []);
  console.log(
    engine.name(),
    "checked",
    widths.length,
    "viewport sizes, motion, accessibility, locale, links and read-only demo.",
  );
} finally {
  await browser.close();
}
