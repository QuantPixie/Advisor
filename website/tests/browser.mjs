import { checkViewer, checkRefresh } from "./visitor.mjs";
import { chromium, webkit, firefox } from "playwright";
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";

const base = process.env.SITE_URL || "http://127.0.0.1:8794";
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
  const image = await at(".scene img").evaluate(async (el) => { await el.decode(); return el.currentSrc; });
  assert.ok(image.endsWith(width <= 840 ? "/range-sm.webp" : "/range.webp"));
  const logo = await at(".mast .brand path").evaluateAll((paths) => paths.map(p => getComputedStyle(p).fill));
  assert.deepEqual(logo, Array(2).fill(light ? "rgb(0, 0, 0)" : "rgb(255, 255, 255)"));
  assert.ok(await at(".motion").evaluate((node) => node.hasAttribute("data-paused")));
  await at(".motion").click();
  assert.ok(!(await at(".motion").evaluate((node) => node.hasAttribute("data-paused"))));
  await at("body.moving").waitFor();
  assert.equal(await at(".particles path").first().evaluate((p) => getComputedStyle(p).animationPlayState), "running");
  await at(".motion").click();
  await page.mouse.move(0, 0);
  assert.ok(await at(".repo-link").isVisible());
  assert.equal(await at(".repo-link").getAttribute("href"), "https://github.com/QuantPixie/Advisor");
  assert.equal(await at(".start").first().getAttribute("href"), home + "demo/");
  await snap("home");
  await audit(page, label);
  const anchors = at("[data-stock]");
  for (let i = 0; i < 3; i++) {
    await page.evaluate(() => scrollTo(0, 0));
    await anchors.nth(i).locator(".flag").click();
    assert.ok(page.url().endsWith("#features"));
    assert.equal(await at("[data-case]").nth(i).getAttribute("aria-pressed"), "true");
    assert.ok(await at(".case").nth(i).isVisible());
    const branch = at(".case").nth(i).locator(".branch");
    await branch.locator("button").first().click();
    assert.ok(await branch.locator("[data-result]").first().isVisible());
    await page.keyboard.press("ArrowRight");
    assert.ok(await branch.locator("[data-result]").last().isVisible());
    assert.equal(await branch.locator("[data-result]:visible").count(), 1);
    await fit();
  }
  await at("[data-case]").nth(1).click();
  assert.equal(await at(".case:not([hidden]) .symbol").innerText(), "NVDA +2.71%");
  for (let i = 0; i < 3; i++) {
    await at("[data-view]").nth(i).click();
    const drawing = at("figure:not([hidden]) .shot img:visible");
    await drawing.scrollIntoViewIfNeeded();
    const source = await drawing.evaluate(async (image) => { await image.decode(); return image.currentSrc; });
    assert.equal(source.endsWith("-compact.svg"), width <= 1060 && i !== 2);
    await at("figure:not([hidden]) .shot").click();
    await at("dialog img").waitFor();
    await at("dialog img").evaluate((img) => img.decode());
    assert.equal(await at("dialog img").evaluate((img) => img.currentSrc), source);
    await page.keyboard.press("Escape");
    assert.ok(!(await at("dialog").isVisible()));
    await fit();
  }
  await at("summary").nth(1).click();
  await at(".faq a").first().click();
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
  assert.equal(await at("html").getAttribute("data-theme"), light ? "light" : "dark");
  await at(".language").click();
  assert.ok(page.url().endsWith(lang === "zh" ? "/sources/" : "/zh/sources/"));
  await at(".language").click();
  if (width < 941) {
    await page.waitForLoadState("domcontentloaded");
    await at(".menu").click();
    await at("#nav").waitFor({ state: "visible" });
    await snap("menu");
    await page.keyboard.press("Escape");
    assert.equal(await at(".menu").getAttribute("aria-expanded"), "false");
    await at(".menu").click();
    await at("#nav a").nth(1).click();
    assert.equal(page.url(), base + home + "demo/");
  }
  const local = ["localhost","127.0.0.1"].includes(new URL(base).hostname);
  await checkViewer({page, home, width, fit, snap, base, label, audit, local});
  for (const path of [
    "brand/",
    "open-source/",
    "privacy/",
    "terms/",
    "sources/",
    "not-found/",
  ]) {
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
    if (width === 390 && lang === "en" && !light) await audit(page, path);
  }
  await page.close();
  console.log("Checked", label);
}
try {
  for (const width of [1440, 390])
    for (const lang of ["en", "zh"]) {
      await Promise.all([false, true].map((light) => check(width, width === 390 ? 844 : 900, lang, light)));
    }
  const page = await browser.newPage({ reducedMotion: "no-preference" });
  await page.goto(base);
  await page.evaluate(() => document.fonts.ready);
  const widths = [
    320, 360, 365, 366, 375, 390, 414, 460, 461, 600, 768, 840, 841, 920, 940, 941, 1024, 1119, 1120, 1280,
    1366, 1399, 1400, 1440, 1536, 1920, 2560,
  ];
  for (const width of widths) {
    await page.setViewportSize({ width, height: width < 768 ? 780 : 900 });
    const failures = await page.evaluate(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const issues = [];
      if (document.body.scrollWidth > innerWidth) issues.push("overflow");
      const title = document.querySelector("h1");
      if (title.clientHeight / parseFloat(getComputedStyle(title).lineHeight) > 2.2)
        issues.push("headline wraps");
      // A scene that starts above the buttons must not cover their lower edges.
      for (const link of document.querySelectorAll(".entry a")) {
        const r = link.getBoundingClientRect();
        if (!link.contains(document.elementFromPoint(r.x + r.width / 2, r.bottom - 4))) issues.push("blocked action");
      }
      for (const flag of document.querySelectorAll(".flag")) {
        const { left, top, right, bottom } = flag.getBoundingClientRect();
        if (left < 0 || right > innerWidth) issues.push("clipped label");
        if (!flag.contains(document.elementFromPoint((right + left) / 2, (top + bottom) / 2)))
          issues.push("blocked label");
      }
      return issues;
    });
    if (failures.length) errors.add(width + " " + failures.join(", "));
  }
  // Make sure the fixed header and other event flags leave every question readable.
  await page.setViewportSize({width: 941, height: 720});
  for (const flag of await page.locator(".flag").all()) {
    await flag.hover();
    await page.locator(".pin:hover .ask").waitFor();
    const clear = await page.evaluate(() => {
      const r = document.querySelector(".pin:hover .ask").getBoundingClientRect();
      const overlap = [...document.querySelectorAll(".mast, .pin:not(:hover) .flag")].some((node) => {
        const b = node.getBoundingClientRect();
        return b.x < r.right && b.right > r.x && b.top < r.bottom && b.bottom > r.top;
      });
      return !overlap && r.left >= 0 && r.right <= innerWidth;
    });
    assert.ok(clear, await flag.textContent());
  }
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator(".scroll-cue").click();
  await page.waitForFunction(
    () => scrollY > 500 && !document.querySelector("#features").classList.contains("staged"),
  );
  await page.evaluate(() => scrollTo({top: document.body.scrollHeight, behavior: "instant"}));
  await page.waitForSelector("body:not(.moving)");
  await page.evaluate(() => scrollTo({top: 0, behavior: "instant"}));
  await page.waitForSelector("body.moving");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.waitForSelector(".motion[data-paused]");
  await page.close();
  await checkRefresh(browser, base, widths);
  const result = await browser.newPage();
  for (const path of ["/community?lang=zh&post=example", "/zh/pricing/", "/cloud/"]) {
    const response = await result.request.get(base + path, { maxRedirects: 0 });
    assert.equal(response.status(), 410);
    assert.ok(!response.headers().location);
  }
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
