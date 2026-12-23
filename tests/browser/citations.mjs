// What a reader sees of a quotation's check against its page, in both languages. No network.
import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const base = { kind: "web", claim: "公司公告确认了回购计划。", source: "公司公告", url: "https://example.com/pr",
  quote: "The Board approved an additional $50 billion share repurchase authorization.", quote_status: "memo" };
const at = "2026-12-01T15:00:00Z";
const cases = [
  [{ status: "page", at }, "已和原网页核对", "Checked against the page"],
  [{ status: "unfetched", at }, "没取到这个网页", "This page was not fetched"],
  [{ status: "partial", at }, "网页内容不完整", "The fetched page was incomplete"],
  [{ status: "different", at }, "对不上", "does not match"],
  [undefined, "未核对", "Not checked"],
];
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><div id="mount"></div>
<script type="module">import {html,render} from "/static/js/lib.js";import {SourceDrawer} from "/static/js/cite.js";
const source = JSON.parse(decodeURIComponent(location.hash.slice(1)));
render(html\`<\${SourceDrawer} source=\${source} onClose=\${() => {}} />\`, document.querySelector("#mount"));</script>`;
const type = { js: "text/javascript", css: "text/css", woff2: "font/woff2", json: "application/json" };
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const [language, width, theme] of [["zh", 1280, "light"], ["zh", 390, "dark"], ["en", 390, "light"], ["en", 1280, "dark"]]) {
    for (const [index, [check, zh, en]] of cases.entries()) {
      const page = await browser.newPage({ viewport: { width, height: 844 }, colorScheme: theme });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await page.route("**/*", async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === "/") return route.fulfill({ contentType: "text/html", body: html.replace("<!doctype html>", `<!doctype html><html data-theme="${theme}">`) });
        if (path === "/api/session") return route.fulfill({ json: { language } });
        if (path.startsWith("/static/")) return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: type[path.split(".").pop()] });
        return route.fulfill({ json: {} });
      });
      await page.goto("http://demo.invalid/#" + encodeURIComponent(JSON.stringify({ ...base, page_check: check })));
      await page.getByText(language === "en" ? en : zh).first().waitFor();
      // Only the one that was found on its page may read as checked.
      assert.equal(await page.locator(".note.good").count(), check?.status === "page" ? 1 : 0);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.deepEqual(errors, []);
      if (process.env.SCREENSHOTS) {
        await mkdir(process.env.SCREENSHOTS, { recursive: true });
        await page.screenshot({ path: `${process.env.SCREENSHOTS}/cite-${language}-${width}-${index}.png` });
      }
      await page.close();
    }
  }
} finally { await browser.close(); }
