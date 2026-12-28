// Serve the built site from a disposable local Worker while a command runs, then stop it.
//   node tests/local.mjs npm run test:browser
// Never a deployed site. The Worker cannot reach the network, and neither can Chromium.
// With SCREENSHOTS set, the first view of each homepage is saved there once the command passes.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

// Resolved from the website in use, so that an inspection can serve an earlier commit.
const require = createRequire(resolve("package.json"));
// Wrangler pins the Miniflare it was released with. Ask for that one.
const { Miniflare, convertV4MiniflareOptions } = createRequire(require.resolve("wrangler"))("miniflare");
const { chromium } = require("playwright");
const { rawConfig: config } = require("wrangler").experimental_readRawConfig({ config: "wrangler.jsonc" });
const { directory, binding, run_worker_first, html_handling, not_found_handling } = config.assets;
const modules = [config.main, ...readdirSync(".").filter(file => file.endsWith(".mjs") && file !== config.main)];
const command = process.argv.slice(2), out = process.env.SCREENSHOTS && resolve(process.env.SCREENSHOTS);
if (!command.length && !out) throw new Error("Give a command to run, or a SCREENSHOTS directory");

// The browser suite scrolls down to reach the motion control. Capture the initial view instead.
async function previews(origin, executablePath) {
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ executablePath });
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
          await page.screenshot({ path: join(out, `${width}-${lang}-${theme}-home.png`), animations: "disabled" });
        }
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
}

const scratch = mkdtempSync(join(tmpdir(), "quantpixie-site-"));
// A Worker that fails to start ends this process before any finally block runs.
process.on("exit", () => rmSync(scratch, { recursive: true, force: true }));
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(1));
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
  // The restrictions of tests/browser/offline.js. The suite only takes the path of a browser.
  const launcher = join(scratch, "chromium");
  writeFileSync(launcher, `#!/bin/sh
exec "$LOCAL_CHROME" --proxy-server=http://127.0.0.1:1 '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1' "$@"
`, { mode: 0o700 });
  process.env.LOCAL_CHROME = process.env.CHROMIUM || chromium.executablePath();
  if (command.length) {
    const { SCREENSHOTS, ...env } = process.env;
    const run = spawn(command[0], command.slice(1), {
      env: { ...env, SITE_URL: url.origin, CHROMIUM: launcher }, stdio: "inherit",
    });
    const [code] = await once(run, "exit");
    process.exitCode = code ?? 1;
  }
  if (out && !process.exitCode) await previews(url.origin, launcher);
} finally {
  await worker.dispose();
}
