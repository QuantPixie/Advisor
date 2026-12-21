import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync } from "node:fs";
import test from "node:test";
import sharp from "sharp";
import { relative, join } from "node:path";
import worker from "../worker.mjs";

const base = "https://quantpixie.com";
const read = (file) => readFileSync("dist" + file, "utf8");
const fetchSite = (path, init) =>
  worker.fetch(new Request(base + path, init), {
    ASSETS: { fetch: (request) => new Response(new URL(request.url).pathname) },
  });

test("retired pages are gone, including old deep links", async () => {
  for (const prefix of ["/", "/zh/"]) {
    for (const page of ["community", "pricing", "cloud"]) {
      const path = prefix + page;
      assert.equal(existsSync("dist" + path), false);
      for (const suffix of ["", "/", "/?lang=zh&post=example", "/index.html"]) {
        const response = await fetchSite(path + suffix);
        assert.equal(response.status, 410);
        assert.equal(response.headers.has("Location"), false);
      }
      assert.equal((await fetchSite(path, {method: "POST"})).status, 405);
    }
  }
});

test("production enforces HTTPS without interfering with local preview", async () => {
  // The asset binding would serve plain HTTP directly if /assets were excluded.
  assert.match(readFileSync("wrangler.jsonc", "utf8"), /"run_worker_first"\s*:\s*true/);
  for (const path of ["/zh/?a=b", "/assets/mark.svg", "/assets/site.js?v=1", "/community?lang=zh"]) {
    const response = await worker.fetch(new Request("http://quantpixie.com" + path));
    assert.equal(response.status, 308);
    assert.equal(response.headers.get("location"), base + path);
  }
  const local = await worker.fetch(new Request("http://localhost:8794/"), {
    ASSETS: { fetch: () => new Response("ok") },
  });
  assert.equal(local.status, 200);
});

test("both languages have working internal links, assets, canonical and sharing metadata", () => {
  const urls = [...read("/sitemap.xml").matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => new URL(m[1]));
  assert.equal(urls.length, 14);
  assert.equal(new Set(urls.map((url) => url.href)).size, urls.length);
  for (const { origin, pathname: path } of urls) {
    assert.equal(origin, base);
    const html = read(path + "index.html");
    const zh = path.startsWith("/zh/");
    assert.ok(html.includes(`<html lang="${zh ? "zh-Hans" : "en"}"`));
    assert.ok(html.includes(`rel="canonical" href="${base + path}"`));
    assert.ok(
      html.includes(
        `hreflang="${zh ? "en" : "zh-Hans"}" href="${base + (zh ? path.slice(3) : "/zh" + path)}"`,
      ),
    );
    assert.equal(html.match(/<h1[ >]/g)?.length, 1);
    assert.ok(!html.includes("chatgpt.site"));
    assert.ok(html.includes('href="https://github.com/QuantPixie/Advisor" class="repo-link"'));
    assert.doesNotMatch(html, /href="[^"]*\/(?:community|pricing|cloud)\//);
    assert.ok(html.includes('property="og:image"'));
    for (const [, value] of html.matchAll(/(?:src|href|property="og:image" content)="([^"]+)"/g)) {
      const url = new URL(value, base + path);
      if (url.origin !== base) {
        if (path.endsWith("/sources/")) {
          const { data, accounts } = JSON.parse(readFileSync(`scripts/sources.${zh ? "zh" : "en"}.json`));
          const documents = [...Object.values(data.docs), ...Object.values(accounts.docs), "https://rtpr.io/terms"];
          if (url.protocol === "https:" && documents.some((href) => new URL(href).href === url.href)) continue;
        }
        assert.equal(url.origin, "https://github.com");
        continue;
      }
      let target = url.pathname;
      if (target.endsWith("/")) target += "index.html";
      assert.ok(existsSync("dist" + target), path + " -> " + target);
      if (url.hash) assert.ok(read(target).includes('id="' + url.hash.slice(1) + '"'), path + " -> " + value);
    }
  }
  for (const path of ["/", "/zh/"]) {
    assert.match(read(path + "404.html"), /noindex/);
    assert.equal(read(path + "sources/index.html").match(/<details>/g)?.length, 29);
    const html = read(path + "index.html");
    for (const id of ["features", "views", "safety", "sources", "get-started", "top"])
      assert.ok(html.includes('id="' + id + '"'));
  }
});

test("HTML disallows external scripts and proxy injection", () => {
  const headers = read("/_headers");
  assert.match(headers, /default-src 'self'/);
  assert.match(headers, /Cache-Control: public, no-cache, no-transform/);
});

test("the public directory includes only approved site and dashboard assets", () => {
  for (const file of readdirSync("dist", { recursive: true, withFileTypes: true })) {
    if (!file.isFile()) continue;
    const asset = relative("dist/static", join(file.parentPath, file.name)).replaceAll("\\", "/");
    if (!asset.startsWith("..")) {
      if (asset === "boot.js") {
        assert.ok(readFileSync("../advisor/web/index.html", "utf8").includes(read("/static/" + asset)));
        continue;
      }
      assert.match(asset, /^(?:i18n\/en\.json|(?:styles|intraday|longcard)\.css|(?:mark|relief)\.svg|vendor\/(?:fonts\/Inter-latin(?:-ext)?\.woff2|preact-htm\.module\.js|lightweight-charts\.js)|js\/(?:[a-z0-9-]+|pages\/(?:overview|stock|news|activity|alerts|intraday(?:-commands|-draft|-history|-marks)?|local|parallel|portfolio|models|team|settings|calibration))\.js)$/);
      const src = /^js\/(?:api|session|visitor|market|public-overview|documents)\.js$/.test(asset)
        ? "readonly/" + asset.slice(3) : "../advisor/web/" + asset;
      assert.deepEqual(readFileSync("dist/static/" + asset), readFileSync(src), asset);
      continue;
    }
    assert.match(
      file.name,
      /^(?:index\.html|404\.html|_headers|licenses\.txt|robots\.txt|sitemap\.xml|(?:theme|site|sources)\.js|(?:style|sources|visitor)\.css|[a-z0-9-]+\.(?:png|svg|woff2|webp))$/,
    );
  }
});

test("English and Chinese feature tables cover the same sources and capabilities", () => {
  const sources = ["en", "zh"].map((lang) => JSON.parse(readFileSync(`scripts/sources.${lang}.json`)));
  for (const [key, expected] of [
    ["data", [21, 16, 15, 15, 12, 12, 7, 10, 6, 5, 2]],
    ["accounts", [9, 9, 5, 1, 2, 4, 6, 3, 8, 1, 9]],
  ]) {
    const maps = sources.map((source) => {
      const { columns, docs, rows } = source[key];
      assert.deepEqual(columns.map((_, i) => rows.filter((r) => r[i] !== "—").length), expected);
      assert.equal(Object.keys(docs).length, rows.length);
      return rows.map((row) => {
        assert.equal(row.length, columns.length);
        assert.ok(row.every((v) => typeof v === "string" && v.trim().length));
        const link = new URL(docs[row[0]]);
        assert.equal(link.protocol, "https:");
        return [link.href, ...row.slice(1).map((v) => v !== "—")];
      });
    });
    assert.deepEqual(maps[0], maps[1]);
  }
  for (const page of ["/sources/", "/zh/sources/"]) {
    const html = read(page + "index.html");
    assert.match(html, /id="table-data"/);
    assert.match(html, /id="table-accounts"/);
    assert.match(html, /RTPR Wire/);
    assert.match(html, /https:\/\/rtpr.io\/terms/);
    assert.doesNotMatch(html, /Alpaca、moomoo 或 Tradier|Alpaca, moomoo or Tradier/);
  }
});

test("both share cards and the responsive, generated ridge have bounded dimensions", async () => {
  for (const [asset, width, height, budget] of [
    ["social.png", 1200, 630, 450],
    ["social-zh.png", 1200, 630, 450],
    ["range.webp", 2880, 1800, 650],
    ["range-sm.webp", 1440, 900, 180],
  ]) {
    const file = readFileSync("dist/assets/" + asset);
    const info = await sharp(file).metadata();
    assert.deepEqual([info.width, info.height], [width, height], asset);
    assert.ok(file.length < budget * 1024, asset);
  }
  for (const path of ["/", "/zh/"]) {
    const html = read(path + "index.html");
    assert.match(html, /<source media="\(max-width: 840px\)" srcset="\/assets\/range-sm.webp">/);
    assert.match(html, /fetchpriority="high" src="\/assets\/range.webp"/);
    assert.equal(html.match(/data-stock=/g).length, 3);
    assert.equal(html.match(/data-result\b/g).length, 6);
  }
});

test("the Q and spark share the same ink in the downloadable marks and icons", async () => {
  for (const [tone, ink] of [["dark", "#ffffff"], ["light", "#000000"]]) {
    const logo = read("/assets/quantpixie-" + tone + ".svg");
    assert.deepEqual([...logo.matchAll(/fill="([^"]+)"/g)].map((m) => m[1]), [ink, ink]);
  }
  // Website, dashboard and desktop shells use different margins around the same symbol.
  const paths = (svg) => [...svg.matchAll(/<path\b[^>]* d="([^"]+)"/g)].map((m) => m[1]);
  const mark = paths(read("/assets/mark.svg"));
  assert.equal(mark.length, 2);
  for (const file of ["../advisor/web/mark.svg", "../desktop/ui/assets/mark.svg", "../desktop/assets/icon.svg"]) {
    const svg = readFileSync(file, "utf8");
    assert.deepEqual(paths(svg), mark, file);
    assert.deepEqual([...svg.matchAll(/fill="([^"]+)"/g)].map((m) => m[1]), ["#000000", "#ffffff", "#ffffff"], file);
  }
  for (const n of [32, 180, 512]) {
    const rgb = await sharp("dist/assets/icon-" + n + ".png").removeAlpha().raw().toBuffer();
    for (let i = 0; i < rgb.length; i += 3)
      assert.ok(rgb[i] === rgb[i+1] && rgb[i+1] === rgb[i+2]);
  }
});

test("product views are vector drawings with readable text and no screenshot or bitmap", () => {
  for (const path of readdirSync("dist", { recursive: true })) {
    const file = path.replaceAll("\\", "/");
    if (!file.endsWith(".html")) continue;
    const html = read("/" + file);
    // Only the two procedural background sizes are allowed in homepage content.
    const page = /^(?:zh\/)?index\.html$/.test(file) ? html.replace(/\/assets\/range(?:-sm)?\.webp/g, "") : html;
    assert.doesNotMatch(page, /docs\/images|\.webp|data:image/);
    for (const [, name] of html.matchAll(/(?:src|srcset)="\/assets\/([^"]+\.png)"/g))
      assert.match(name, /^icon-\d+\.png$/);
  }
  assert.deepEqual(readdirSync("dist/assets").filter((name) => /\.(webp|jpe?g|gif)$/.test(name)).sort(), ["range-sm.webp", "range.webp"]);
  for (const path of ["/", "/zh/"]) {
    const drawings = [...read(path + "index.html").matchAll(/(?:src|srcset)="(\/assets\/(?:overview|stock|phone)-[^"]+\.svg)"/g)];
    assert.equal(drawings.length, 10);
    for (const [, drawing] of drawings) {
      const svg = read(drawing);
      assert.doesNotMatch(svg, /<image|data:|href=|<foreignObject/);
      assert.match(svg, path === "/" ? /Illustration · simulated data/ : /示意图 · 模拟数据/);
      assert.match(svg, /NVDA|AMZN/);
      if (drawing.includes("overview-") && !drawing.endsWith("-compact.svg"))
        assert.equal(svg.match(/>(?:Assistant|助理)<\/text>/g)?.length, 1, drawing);
      const sizes = [...svg.matchAll(/font-size="([\d.]+)"/g)].map(([, size]) => Number(size));
      const width = Number(svg.match(/viewBox="0 0 (\d+)/)[1]);
      // On a 390 pixel screen the compact drawings fill a 342 pixel column. The phone is shown at its own size.
      assert.ok(sizes.length > 8 && Math.min(...sizes) * (width === 720 ? 342 / 720 : 1) >= 9, drawing);
    }
  }
});

test("desktop downloads match the release names and disclose signing status", () => {
  for (const path of ["/", "/zh/"]) {
    const page = read(path + "open-source/index.html");
    assert.match(page, /Advisor\/archive\/refs\/heads\/main.zip/);
    assert.match(page, /not notarized|未经 Apple 公证/);
    assert.match(page, /no publisher signature|没有发行者签名/);
    const published = process.env.DESKTOP_PREVIEW === "desktop-v1.0.0";
    assert.equal(page.match(/\/releases\/download\/desktop-v1.0.0\/QuantPixie-Advisor-/g)?.length ?? 0, published ? 5 : 0);
    assert.equal(page.includes("/SHA256SUMS.txt"), published);
  }
});


test("the demo runs Advisor's shell, pages and styles with an isolated transport", async () => {
  for (const path of ["/demo/", "/zh/demo/"]) {
    const html = read(path + "index.html");
    assert.match(html, /<div id="app"><\/div>/);
    assert.match(html, /src="\/static\/js\/app\.js"/);
    assert.match(html, /href="\/static\/styles\.css"/);
    assert.match(html, /href="\/assets\/visitor\.css"/);
    assert.ok(html.indexOf("/assets/theme.js") > 0 && html.indexOf("/assets/theme.js") < html.indexOf("/static/boot.js"));
    assert.doesNotMatch(html, /<script>|\/assets\/(site|style|demo)\./);
    assert.match((await fetchSite(path)).headers.get("Content-Security-Policy"), /script-src 'self';/);
  }
  for (const file of ["app", "pages/overview", "pages/stock", "pages/news", "pages/activity", "pages/alerts"]) {
    assert.equal(read("/static/js/" + file + ".js"), readFileSync("../advisor/web/js/" + file + ".js", "utf8"));
  }
  const js = readdirSync("dist/static/js", { recursive: true }).filter(f => f.endsWith(".js"));
  const modules = js.map(file => read("/static/js/" + file));
  assert.doesNotMatch(modules.join("\n"), /new (?:EventSource|WebSocket|XMLHttpRequest)|sendBeacon\(|\/api\/session/);
  assert.deepEqual(js.filter((_, i) => /\bfetch\(/.test(modules[i])).sort(), ["documents.js", "i18n.js"]);
  const api = read("/static/js/documents.js");
  assert.match(api, /credentials: "omit"/);
  assert.deepEqual([...api.matchAll(/"\/api\/([a-z]+)\/?"/g)].map(m=>m[1]), ["demo", "view"]);
  assert.match(read("/static/js/pages/stock.js"), /<\$\{PriceChart\}/);
  assert.ok(!js.includes("public-stock.js"));
});
