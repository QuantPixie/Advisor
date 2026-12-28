// Run the unmodified website suite against a disposable local Worker, never a deployed site.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { readdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(resolve("package.json"));
if (!process.env.SCREENSHOTS || process.env.TMPDIR !== process.env.HOME) {
  throw new Error("Run the website check through the isolated inspection");
}
const { Miniflare, convertV4MiniflareOptions } = require("miniflare");
const { rawConfig: config } = require("wrangler").experimental_readRawConfig({ config: "wrangler.jsonc" });
const { directory, binding, run_worker_first, html_handling, not_found_handling } = config.assets;
const modules = [config.main, ...readdirSync(".").filter(file => file.endsWith(".mjs") && file !== config.main)];

// The interactive test scrolls down to reach the motion control. Capture the initial view instead.
async function previews(origin, folder) {
  process.env.PLAYWRIGHT_SOURCE = resolve("node_modules/playwright/index.mjs");
  const { chromium } = await import(pathToFileURL(resolve("../tests/browser/offline.js")));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
  try {
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      for (const lang of ["zh", "en"]) {
        const page = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
        await page.goto(origin + (lang === "zh" ? "/zh/" : "/"));
        await page.evaluate(() => Promise.all([document.fonts.ready, document.querySelector(".scene img").decode()]));
        for (const theme of ["dark", "light"]) {
          if (theme === "light") await page.locator(".theme").click();
          await page.mouse.move(0, 0);
          await page.locator(`html[data-theme="${theme}"] h1`).waitFor();
          await page.screenshot({ path: resolve(folder, `${width}-${lang}-${theme}-home.png`), animations: "disabled" });
        }
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
}

const worker = new Miniflare(convertV4MiniflareOptions({
  host: "127.0.0.1", port: 0, cf: false, compatibilityDate: config.compatibility_date,
  modules: modules.map(path => ({ type: "ESModule", path })),
  assets: { directory, binding, run_worker_first, routerConfig: { has_user_worker: true },
    assetConfig: { html_handling, not_found_handling } },
  outboundService: () => { throw new Error("Offline website check"); },
}));

try {
  const url = await worker.ready;
  if (url.hostname !== "127.0.0.1") throw new Error("Expected loopback");
  // Use the same Chromium restrictions as tests/browser/offline.js. The site suite takes a binary.
  const launcher = resolve(process.env.HOME, "local-chromium");
  writeFileSync(launcher, `#!/bin/sh
exec "$LOCAL_CHROME" --proxy-server=http://127.0.0.1:1 '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1' "$@"
`, { flag: "wx", mode: 0o700 });
  const { SCREENSHOTS, ...local } = process.env;
  const env = { ...local, SITE_URL: url.origin, CHROMIUM: launcher,
    LOCAL_CHROME: process.env.CHROMIUM || require("playwright").chromium.executablePath() };
  if (!process.argv.includes("--previews-only")) {
    const run = spawn("npm", ["run", "test:browser"], { env, stdio: "inherit" });
    const [code] = await once(run, "exit");
    process.exitCode = code ?? 1;
  }
  if (!process.exitCode) await previews(url.origin, SCREENSHOTS);
} finally {
  await worker.dispose();
}
