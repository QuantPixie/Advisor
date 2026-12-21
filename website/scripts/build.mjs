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
import { pageList, escapeText, repo } from "./pages.mjs";
import { lockup, symbol } from "./brand.mjs";
import { cases } from "./product.mjs";
import { contours, travel } from "./hero.mjs";
import { terrain } from "./terrain.mjs";
import { buildViewer } from "./demo.mjs";
import { views } from "./views.mjs";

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
const viewer = buildViewer();
for (const name of ["sources.css", "sources.js", "visitor.css", "mark.svg", "theme.js", "site.js", "social.png", "social-zh.png"])
  asset("assets/" + name, name);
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
  range.clone().webp({ quality: 88 }).toFile("dist/assets/range.webp"),
  range.clone().resize(1440).webp({ quality: 85 }).toFile("dist/assets/range-sm.webp"),
]);
emit("assets/style.css", read("assets/style.css") + "\n" + travel());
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
  for (const [name, svg] of Object.entries(views(t, lang === "zh"))) emit(`assets/${name.replace("-", "-" + lang + "-")}.svg`, svg);
  const action = `<a class="button start" href="${home}demo/">${icon("play", "fill")}${t("Read-only demo", "体验只读演示")}</a>`;
  const ctx = { lang, t, home, icon, action, stocks: cases(t) };
  const pages = pageList(ctx);
  for (const [key, [title, description, body]] of Object.entries(pages)) {
    const missing = key === "404";
    const slug = key && !missing ? key + "/" : "";
    const url = home + slug;
    if (!missing) sitemap.push(origin + url);
    const alternate = t("/zh/", "/") + slug;
    const brand = `<a class="brand" href="${home}" aria-label="QuantPixie">${mark.replace("<svg ", '<svg aria-hidden="true" ')}QuantPixie</a>`;
    const links = [
      ["#views", t("Product", "产品")],
      ["demo/", t("Demo", "在线演示")],
      ["open-source/", t("Open source", "开源项目")],
    ];
    const nav = links
      .map(
        ([path, name]) =>
          `<a href="${home + path}"${path === slug ? ' aria-current="page"' : ""}>${name}</a>`,
      )
      .join("");
    const heading = key ? title : "";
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
<script defer src="/assets/site.js"></script>${key === "sources" ? `
<link rel="stylesheet" href="/assets/sources.css">
<script defer src="/assets/sources.js"></script>` : ""}
</head>
<body id="top">
<a class="skip" href="#main">${t("Skip to content", "跳至正文")}</a>
<header class="mast">
  <div class="nav-bar">
    ${brand}
    <nav aria-label="${t("Main", "主导航")}" id="nav">${nav}</nav>
    <div class="tools">
      <a class="language" lang="${t("zh-Hans", "en")}" href="${alternate}">${icon("globe")}${t("中文", "EN")}</a>
      <button class="icon-btn theme" aria-label="${t("Toggle light theme", "切换浅色主题")}">${icon("sun")}${icon("moon")}</button>
      <a href="${repo}" class="repo-link" target="_blank" rel="noopener noreferrer" aria-label="${t("Star on GitHub", "GitHub 点星")}">${icon("star", "fill")}<span>${t("Star on GitHub", "GitHub 点星")}</span></a>
      <button aria-controls="nav" aria-label="${t("Menu", "菜单")}" class="icon-btn menu" aria-expanded="false"><span></span><span></span></button>
    </div>
  </div>
</header>
<main id="main"${key ? ' class="inner"' : ""}>${key ? `<article class="article wrap"><p class="overline">QuantPixie${missing ? " · 404" : ""}</p><h1>${heading}</h1>${body(ctx)}</article>` : body(ctx)}</main>
<footer class="wrap">
  <div class="foot-links">${brand}<nav aria-label="${t("Footer", "页尾")}">${nav}<a href="${home}sources/">${t("Data sources", "数据源")}</a><a href="${home}brand/">${t("Brand", "品牌资源")}</a></nav></div>
  <div class="fine"><span>© 2026 QuantPixie™</span><span>${t("For research only. AI can make mistakes.", "仅供研究参考。AI 可能出错，不构成投资建议。")}</span>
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
