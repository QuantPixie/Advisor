// Compile the same Preact application as the installed product. The public build
// has no session transport, no dashboard API. Configuration pages use factory defaults.
// The tutorial is the product's own as well, with the exercise data it has there.
import { copyFileSync, lstatSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, posix } from "node:path";

const shared = "../advisor/web/";
const publicModules = new Set(["api", "session", "visitor", "market", "public-overview", "documents", "results", "outcomes"]);
const pages = ["overview", "stock", "news", "alerts", "activity", "intraday", "team", "models", "settings", "calibration"];
const source = file => publicModules.has(file.slice(3, -3)) && file.startsWith("js/") && file.endsWith(".js")
  ? "readonly/" + file.slice(3) : shared + file;

// Follow static module imports, never recursively copy a workspace or data directory.
function copy(files, source) {
  const assets = new Set(files);
  for (const file of assets) {
    const path = source(file);
    if (!lstatSync(path).isFile()) throw new Error("Not a regular asset: " + path);
    if (file.endsWith(".js") && !file.startsWith("vendor/")) {
      for (const [, spec] of readFileSync(path, "utf8").matchAll(/(?:from\s+|import\s*(?:\(\s*)?)["'](\.{1,2}\/[^"']+\.js)["']/g)) {
        const dep = posix.join(posix.dirname(file), spec);
        if (!/^(?:(?:js|guide)\/(?:pages\/)?[a-z0-9-]+|vendor\/(?:lightweight-charts|preact-htm\.module))\.js$/.test(dep))
          throw new Error("Unexpected module: " + dep);
        assets.add(dep);
      }
    }
    const out = "dist/static/" + file;
    mkdirSync(dirname(out), { recursive: true });
    copyFileSync(path, out);
  }
}

export function buildViewer() {
  copy(["js/app.js", ...pages.map(p => "js/pages/" + p + ".js"),
    "i18n/en.json", "mark.svg", "relief.svg", "styles.css", "intraday.css", "longcard.css",
    "vendor/fonts/Inter-latin.woff2", "vendor/fonts/Inter-latin-ext.woff2"], source);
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

// The installed page puts its exercise data in place of the API with an import map, which has to be
// inline and is refused by the policy here. The modules are copied once more with that already done.
const practice = { api: shared + "js/guide-api.js", session: "readonly/session.js", "guide-session": "readonly/session.js" };
export function buildTutorial() {
  copy(["guide/walkthrough.js", ...[...pages, "events"].map(p => "guide/pages/" + p + ".js"), "guide.css"],
    file => practice[file.match(/^guide\/([a-z-]+)\.js$/)?.[1]] || shared + file.replace(/^guide\//, "js/"));
  let page = readFileSync(shared + "guide.html", "utf8");
  // A template that has changed its shape stops the build instead of publishing a page without a part of it.
  const swap = (part, text) => {
    if (page.split(part).length !== 2) throw new Error("guide.html should have exactly one " + part);
    page = page.replace(part, () => text);
  };
  swap(/\s*<!-- Only this document[^>]*-->\s*<script type="importmap">[^<]*<\/script>/, "");
  writeFileSync("dist/static/guide/boot.js", page.match(/<script>([\s\S]+?)<\/script>/)[1]);
  swap(/<script>[\s\S]+?<\/script>/, '<script src="/assets/theme.js" data-viewer></script>\n  <script src="/static/guide/boot.js"></script>');
  swap(/<script type="module">[\s\S]+?<\/script>/, '<script type="module" src="/static/guide/walkthrough.js"></script>');
  if (/<script(?![^>]* src=)/.test(page)) throw new Error("guide.html has a script of its own that the policy would refuse");
  const template = page;
  return (head, t, home, repo) => {
    page = template;
    swap('<html lang="zh-CN">', `<html lang="${t("en", "zh-Hans")}">`);
    // The browser takes its own colour here. The one in the head belongs to the site's dark pages.
    swap(/<title>[^<]*<\/title>/, head.replace(/\n<meta name="theme-color"[^>]*>/, ""));
    swap('data-home="/"', `data-home="${home}demo/" data-download="${home}download/"`);
    swap('<div id="app"></div>', `<div id="app"></div>
  <noscript><h1>${t("Tutorial", "新手教程")}</h1>
    <p>${t("Turn on JavaScript to start the tutorial.", "启用 JavaScript 就能开始练习。")}</p>
    <a href="${repo}" class="repo-link">${t("Star on GitHub", "在 GitHub 上点星")}</a>
  </noscript>`);
    return page;
  };
}
