import {
  copyFileSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
  readdirSync,
  lstatSync,
  rmSync,
} from "node:fs";
import { fileURLToPath } from "node:url";
import sharp from "sharp";
import { lockup, symbol } from "./brand.mjs";
import { buildTutorial, buildViewer } from "./demo.mjs";
import { contours } from "./hero.mjs";
import { pageList } from "./pages.mjs";
import { escapeText, repo } from "./parts.mjs";
import { manifest } from "./shots.mjs";
import { terrain } from "./terrain.mjs";

const origin = "https://quantpixie.com";
const read = (path) => readFileSync(path, "utf8").trim();
const emit = (file, body) => writeFileSync("dist/" + file, body);
const asset = (src, name) => copyFileSync(src, "dist/assets/" + name);
const mark = read(new URL("../assets/mark.svg", import.meta.url));
const icon = (name, weight = "regular") => {
  const path =
    "node_modules/@phosphor-icons/core/assets/" +
    weight +
    "/" +
    name +
    (weight === "regular" ? "" : "-" + weight) +
    ".svg";
  return read(path).replace("<svg ", '<svg aria-hidden="true" class="icon" ');
};
// Keep the directory being observed by wrangler dev in place between builds.
process.chdir(fileURLToPath(new URL("../", import.meta.url)));
mkdirSync("dist", { recursive: true });
if (lstatSync("dist").isSymbolicLink()) throw new Error("The website build needs a local dist directory.");
for (const entry of readdirSync("dist")) rmSync("dist/" + entry, { recursive: true, force: true });
mkdirSync("dist/assets", { recursive: true });
const viewer = buildViewer(), tutorial = buildTutorial();
for (const name of ["style.css", "sources.css", "visitor.css", "theme.js", "site.js", "home.js", "plan.js", "download.js", "sources.js", "mark.svg", "social.png", "social-zh.png"])
  asset("assets/" + name, name);
// Only the screenshots named in the manifest are published.
mkdirSync("dist/assets/shots");
for (const { file } of manifest().shots) asset("assets/shots/" + file, "shots/" + file);
asset("node_modules/@fontsource-variable/geist/files/geist-latin-wght-normal.woff2", "geist.woff2");
emit(
  "assets/licenses.txt",
  ["@fontsource-variable/geist", "@phosphor-icons/core"]
    .map((d) => read("node_modules/" + d + "/LICENSE"))
    .concat(["LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "LICENSES/Apache-2.0.txt", "LICENSES/OFL-1.1.txt"]
      .map(file => read("../" + file)))
    .join("\n\n"),
);
const favicon = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
  <rect width="1024" height="1024" fill="#000000"/><g transform="translate(152,152) scale(18)" fill="#ffffff">${symbol()}</g></svg>`;
emit("assets/juice-mark.svg", favicon);
// Static relief stays visible without JavaScript or motion. The waiting page reuses the small image.
const range = await terrain();
await Promise.all([
  range.clone().webp({ quality: 84 }).toFile("dist/assets/range.webp"),
  range.clone().resize(1440).webp({ quality: 82 }).toFile("dist/assets/range-sm.webp"),
]);
emit(
  "assets/contours.svg",
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 280 1440 520" preserveAspectRatio="none" fill="none" stroke="#285bf0">${contours()}</svg>`,
);
emit("assets/quantpixie-dark.svg", lockup(true));
emit("assets/quantpixie-light.svg", lockup(false));
for (const n of [32, 180, 512])
  await sharp(Buffer.from(favicon)).resize(n).png().toFile(`dist/assets/icon-${n}.png`);
emit("robots.txt", `User-agent: *\nAllow: /\nSitemap: ${origin}/sitemap.xml\n`);
const sitemap = [];
for (const lang of ["en", "zh"]) {
  const t = (en, zh) => (lang === "zh" ? zh : en);
  const home = t("/", "/zh/");
  const ctx = { lang, t, home, icon };
  for (const [key, { title, description, body, wide, script, style }] of Object.entries(pageList(ctx))) {
    const missing = key === "404";
    const slug = key && !missing ? key + "/" : "";
    const url = home + slug;
    if (!missing) sitemap.push(origin + url);
    const alternate = t("/zh/", "/") + slug;
    const brand = `<a class="brand" href="${home}" aria-label="QuantPixie">${mark.replace("<svg ", '<svg aria-hidden="true" ')}QuantPixie</a>`;
    const link = ([path, name]) =>
      `<a href="${home + path}"${path === slug ? ' aria-current="page"' : ""}>${name}</a>`;
    const main = [
      ["#flow", t("How it works", "流程")],
      ["#rules", t("Rules", "规则")],
      ["plan/", t("Example plan", "示例计划")],
      ["demo/", t("Live demo", "在线演示")],
      ["pro/", t("For professionals", "专业投资者")],
    ].map(link).join("");
    const more = [
      ["download/", t("Download", "下载")],
      ["sources/", t("Data sources", "数据源")],
      ["brand/", t("Brand", "品牌资源")],
    ].map(link).join("");
    const seoTitle = title + " | QuantPixie";
    const metadata = `<title>${seoTitle}</title>
<meta name="description" content="${escapeText(description)}">
<meta name="theme-color" content="#000000">
${
  missing
    ? '<meta name="robots" content="noindex">'
    : `<link rel="canonical" href="${origin + url}">
<link rel="alternate" hreflang="en" href="${origin}/${slug}">
<link rel="alternate" hreflang="zh-Hans" href="${origin}/zh/${slug}">
<link rel="alternate" hreflang="x-default" href="${origin}/${slug}">`
}
<meta property="og:type" content="website">
<meta property="og:title" content="${seoTitle}">
<meta property="og:description" content="${escapeText(description)}">
<meta property="og:site_name" content="QuantPixie">
<meta property="og:url" content="${origin + url}">
<meta property="og:image" content="${origin}/assets/social${t("", "-zh")}.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">`;
    mkdirSync("dist" + url, { recursive: true });
    if (key === "demo") {
      emit(url.slice(1) + "index.html", viewer(metadata, t, repo));
      continue;
    }
    if (key === "demo/guide") {
      emit(url.slice(1) + "index.html", tutorial(metadata, t, home, repo));
      continue;
    }
    const html = `<!DOCTYPE html>
<html lang="${t("en", "zh-Hans")}" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
${metadata}
<link rel="icon" href="/assets/juice-mark.svg" type="image/svg+xml">
<link rel="icon" href="/assets/icon-32.png" sizes="32x32">
<link rel="apple-touch-icon" href="/assets/icon-180.png">
<link rel="preload" href="/assets/geist.woff2" as="font" type="font/woff2" crossorigin>
<script src="/assets/theme.js"></script>
<link rel="stylesheet" href="/assets/style.css">
${style ? `<link rel="stylesheet" href="/assets/${style}.css">\n` : ""}<script defer src="/assets/site.js"></script>${script ? `
<script defer src="/assets/${script}.js"></script>` : ""}
</head>
<body id="top">
<a class="skip" href="#main">${t("Skip to content", "跳至正文")}</a>
<header class="mast">
  <div class="nav-bar">
    ${brand}
    <nav aria-label="${t("Main", "主导航")}" id="nav">${main}<a class="button get" href="${home}download/">${icon("download-simple")}${t("Download free", "免费下载")}</a></nav>
    <div class="tools">
      <a class="language" lang="${t("zh-Hans", "en")}" href="${alternate}">${icon("globe")}${t("中文", "EN")}</a>
      <button class="icon-btn theme" aria-label="${t("Toggle light theme", "切换浅色主题")}">${icon("sun")}${icon("moon")}</button>
      <a href="${repo}" class="repo-link icon-btn" target="_blank" rel="noopener noreferrer" aria-label="${t("QuantPixie on GitHub", "QuantPixie 的 GitHub 仓库")}">${icon("github-logo")}</a>
      <a class="button small" href="${home}download/">${t("Download", "下载")}</a>
      <button aria-controls="nav" aria-label="${t("Menu", "菜单")}" class="icon-btn menu" aria-expanded="false"><span></span><span></span></button>
    </div>
  </div>
</header>
<main id="main"${key ? ' class="inner"' : ""}>${wide ? body(ctx) : `<article class="article wrap"><p class="overline">QuantPixie${missing ? "<i></i>404" : ""}</p><h1>${title}</h1>${body(ctx)}</article>`}</main>
<footer class="wrap">
  <div class="foot-links">${brand}<nav aria-label="${t("Footer", "页尾")}">${main}${more}</nav></div>
  <p class="wish">${t("Every investor deserves the evidence to decide for themselves.", "愿每一位个人投资者，都能追本溯源，独立判断。")}</p>
  <div class="fine"><span>© 2026 QuantPixie™</span><span>${t("For research only. AI can make mistakes. Not investment advice.", "仅供研究参考。AI 可能出错，内容不构成投资建议。")}</span>
    <a href="${home}privacy/">${t("Privacy", "隐私")}</a><a href="${home}terms/">${t("Terms", "使用说明")}</a></div>
</footer>
</body></html>`;
    emit(url.slice(1) + (missing ? "404" : "index") + ".html", html);
  }
}
emit(
  "sitemap.xml",
  `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${sitemap.map((url) => `  <url><loc>${url}</loc></url>`).join("\n")}\n</urlset>\n`,
);
emit("_headers", read("headers.txt") + "\n");
