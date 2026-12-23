// Takes the website's screenshots from the dashboards site_shots.py has started, one per language.
// Every picture is a plain crop of the page. Nothing is drawn over it.
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(new URL("../../website/package.json", import.meta.url));
const { chromium } = require("playwright");
const sharp = require("sharp");

const [port, langs, out] = process.argv.slice(2);
const words = {
  zh: { evidence: "复核依据", why: "为什么是这一步、这个数", approve: "按建议更新计划" },
  en: { evidence: "Evidence", why: "Why this step, and this number", approve: "Apply recommendation" },
};
// Nearly the same share of the page in every picture, so that its text has one size on the website.
// A phone may be a little wider where the usual one leaves no clean edge.
const sizes = {
  wide: { widths: [870], ratio: 2 / 3, pixels: [1860, 1240], height: 1000 },
  tall: { widths: [390, 412, 400, 375], ratio: 4 / 3, pixels: [780, 1040], height: 844 },
};
const box = (locator) => locator.evaluate((node) => {
  const { x, y, width, height } = node.getBoundingClientRect();
  return { center: x + width / 2, top: y + scrollY, bottom: y + scrollY + height };
});
// The step that waits on the overview opens its card.
async function card(page) {
  await page.locator(".attention a.feed-item").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  return dialog;
}
// Where a picture would best begin, and how far it may move up or down from there.
async function under(page, above, slack = [-12, 8]) {
  const { center } = await box(page.locator("main")), { top } = await box(page.getByRole("heading", { level: 1 }).first());
  return { center, top: top - above, slack };
}
async function opened(page, size, more) {
  const dialog = await card(page);
  await dialog.getByText(more).first().click();
  const { center, top } = await box(dialog);
  return size === "wide" ? { center, top: top - 14, slack: [-24, 12] } : { center, top, slack: [0, 6] };
}
// Each step has the page it is on, the width of the window and where its picture begins.
const steps = {
  watch: { at: "#/news", window: 1100, frame: (page, say, size) => under(page, size === "wide" ? 28 : 16) },
  verify: { at: "#/", window: 1480, frame: (page, say, size) => opened(page, size, say.evidence) },
  match: { at: "#/stock/XMPL?see=plan", window: 1100, approved: true, async frame(page, say, size, height) {
    const { center } = await box(page.locator("main")), wide = size === "wide";
    const { bottom } = await box(page.locator(wide ? ".pg" : ".pg-timeline").first());
    return { center, top: bottom + (wide ? 14 : 2) - height, slack: [-20, 20] };
  } },
  check: { at: "#/", window: 1480, approved: true, frame: (page, say, size) => opened(page, size, say.why) },
  decide: { at: "#/", window: 1100, approved: true, frame: (page, say, size) => under(page, size === "wide" ? 24 : 20) },
};

// The start nearest to the best one where neither the upper nor the lower edge cuts a paragraph in two.
const settled = ({ x, width, height, top, slack: [up, down] }) => {
  const rows = [], walk = document.createTreeWalker(document.querySelector("[role=dialog]") || document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    if (!walk.currentNode.data.trim() || !walk.currentNode.parentElement.checkVisibility()) continue;
    const range = document.createRange();
    range.selectNodeContents(walk.currentNode);
    const r = range.getBoundingClientRect();
    if (r.right > x && r.left < x + width) rows.push([r.top + scrollY, r.bottom + scrollY]);
  }
  const cuts = (edge) => rows.some(([from, to]) => from < edge && to > edge);
  const starts = Array.from({ length: down - up + 1 }, (_, i) => Math.round(top) + up + i).filter((y) => y >= 0);
  return starts.sort((a, b) => Math.abs(a - top) - Math.abs(b - top)).find((y) => !cuts(y) && !cuts(y + height));
};

// What a reader of the picture can read in it, for the tests of the website.
const readable = (clip) => {
  const found = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const text = walk.currentNode.data.trim();
    if (!text || !walk.currentNode.parentElement.checkVisibility({ checkOpacity: true })) continue;
    const range = document.createRange();
    range.selectNodeContents(walk.currentNode);
    const r = range.getBoundingClientRect();
    if (r.right > clip.x && r.left < clip.x + clip.width && r.bottom + scrollY > clip.y && r.top + scrollY < clip.y + clip.height) found.push(text);
  }
  return found.join(" ").replace(/\s+/g, " ");
};

mkdirSync(out, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
const shots = [];
try {
  for (const [index, lang] of langs.split(",").entries()) {
    const base = `http://127.0.0.1:${Number(port) + index}`, say = words[lang];
    const open = async (theme, { height, pixels, widths: [width] }) => {
      const context = await browser.newContext({
        viewport: { width, height }, deviceScaleFactor: pixels[0] / width, colorScheme: theme,
        locale: lang === "zh" ? "zh-CN" : "en-US", timezoneId: lang === "zh" ? "Asia/Shanghai" : "America/New_York",
      });
      const { now } = await (await context.request.get(`${base}/test-only/site-shots`)).json();
      await context.clock.setFixedTime(new Date(now));
      await context.addInitScript((value) => localStorage.setItem("qp.theme", value), theme);
      const login = await context.request.post(`${base}/api/login`, { data: { password: "demo" } });
      if (!login.ok()) throw new Error(`Sign-in failed: ${login.status()}`);
      return context;
    };
    for (const approved of [false, true]) {
      if (approved) {  // the reader accepts the outcome, and the plan moves on to its sale
        const context = await open("dark", sizes.wide), page = await context.newPage();
        await page.goto(`${base}/${steps.verify.at}`);
        const dialog = await card(page);
        await dialog.getByRole("button", { name: say.approve }).click();
        await page.waitForTimeout(1500);
        await context.close();
      }
      for (const theme of ["dark", "light"]) for (const [size, spec] of Object.entries(sizes)) {
        const context = await open(theme, spec);
        for (const [step, { at, window, frame, approved: after = false }] of Object.entries(steps)) {
          if (after !== approved) continue;
          const page = await context.newPage();
          page.setDefaultTimeout(10000);
          let clip;
          for (const width of spec.widths) {
            const height = width * spec.ratio;
            await page.setViewportSize({ width: size === "wide" ? window : width, height: spec.height });
            await page.goto("about:blank");
            await page.goto(`${base}/${at}`);
            await page.waitForLoadState("networkidle").catch(() => {});
            await page.waitForTimeout(1200);
            const { center, top, slack } = await frame(page, say, size, height);
            await page.mouse.move(0, 0);
            await page.waitForTimeout(600);
            const x = Math.max(0, Math.round(center - width / 2));
            const y = await page.evaluate(settled, { x, width, height, top, slack });
            if (y == null) continue;
            clip = { x, y, width, height };
            break;
          }
          if (!clip) throw new Error(`Every picture of ${step} (${lang}, ${size}) would cut a line of text`);
          const text = await page.evaluate(readable, clip);
          const png = await page.screenshot({ clip, fullPage: true, animations: "disabled", caret: "hide" });
          const file = `${step}-${lang}-${theme}-${size}.webp`;
          await sharp(png).resize(...spec.pixels, { fit: "cover", position: "top" }).webp({ quality: 84, effort: 6 }).toFile(path.join(out, file));
          shots.push({ step, lang, theme, size, file, width: spec.pixels[0], height: spec.pixels[1], text });
          console.log(file, JSON.stringify(clip));
          await page.close();
        }
        await context.close();
      }
    }
  }
} finally {
  await browser.close();
}
const order = Object.keys(steps);
shots.sort((a, b) => order.indexOf(a.step) - order.indexOf(b.step));
writeFileSync(path.join(out, "shots.json"), JSON.stringify({ shots }, null, 1) + "\n");
