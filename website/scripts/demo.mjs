// Compile the same Preact application as the installed product. The public build
// has no session transport, no dashboard API. Configuration pages use factory defaults.
import { copyFileSync, lstatSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, posix } from "node:path";

const shared = "../advisor/web/";
const publicModules = new Set(["api", "session", "visitor", "market", "public-overview", "documents"]);
const pages = ["overview", "stock", "news", "alerts", "activity", "intraday", "team", "models", "settings", "calibration"];
const source = file => {
  const path = publicModules.has(file.slice(3, -3)) && file.startsWith("js/") && file.endsWith(".js")
    ? "readonly/" + file.slice(3) : shared + file;
  if (!lstatSync(path).isFile()) throw new Error("Not a regular asset: " + path);
  return path;
};

export function buildViewer() {
  const assets = new Set(["js/app.js", ...pages.map(p => "js/pages/" + p + ".js"),
    "i18n/en.json", "mark.svg", "relief.svg", "styles.css", "intraday.css", "longcard.css",
    "vendor/fonts/Inter-latin.woff2", "vendor/fonts/Inter-latin-ext.woff2"]);
  // Follow static module imports, never recursively copy a workspace or data directory.
  for (const file of assets) {
    const path = source(file);
    if (file.endsWith(".js") && !file.startsWith("vendor/")) {
      for (const [, spec] of readFileSync(path, "utf8").matchAll(/(?:from\s+|import\s*(?:\(\s*)?)["'](\.{1,2}\/[^"']+\.js)["']/g)) {
        const dep = posix.join(posix.dirname(file), spec);
        if (!/^(?:js\/(?:pages\/)?[a-z0-9-]+|vendor\/(?:lightweight-charts|preact-htm\.module))\.js$/.test(dep))
          throw new Error("Unexpected module: " + dep);
        assets.add(dep);
      }
    }
    const out = "dist/static/" + file;
    mkdirSync(dirname(out), { recursive: true });
    copyFileSync(path, out);
  }
  const template = readFileSync(source("index.html"), "utf8");
  const [, boot] = template.match(/<script>([\s\S]+?)<\/script>/);
  writeFileSync("dist/static/boot.js", boot);
  return (head, t, repo) => template
    .replace('<html lang="zh-CN">', `<html lang="${t("en", "zh-Hans")}">`)
    .replace("<title>QuantPixie Advisor</title>", head)
    // The installed app's icon and manifest belong to a dashboard on the reader's own host.
    .replace(/\s*<link rel="(?:manifest|apple-touch-icon)"[^>]*>/g, "")
    .replace(/<script>[\s\S]+?<\/script>/, '<link rel="stylesheet" href="/assets/visitor.css">\n  <script src="/assets/theme.js" data-viewer></script>\n  <script src="/static/boot.js"></script>')
    .replace('<div id="app"></div>', `<div id="app"></div>
      <noscript><h1>QuantPixie Advisor</h1>
        <p>${t("Turn on JavaScript to open the read-only dashboard.", "启用 JavaScript 即可打开只读看板。")}</p>
        <a href="${repo}" class="repo-link">${t("Star on GitHub", "在 GitHub 上点星")}</a>
      </noscript>`);
}
