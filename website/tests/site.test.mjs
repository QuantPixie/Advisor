import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync } from "node:fs";
import test from "node:test";
import sharp from "sharp";
import { relative, join } from "node:path";
import { figures, guidance, limits, manipulation, buttons, company } from "../scripts/example.mjs";
import { comparison } from "../scripts/home.mjs";
import { release } from "../scripts/parts.mjs";
import { steps } from "../scripts/shots.mjs";
import { DemoSnapshot } from "../feed.mjs";
import { count, pages, report } from "../visits.mjs";
import worker from "../worker.mjs";

const base = "https://quantpixie.com";
const read = (file) => readFileSync("dist" + file, "utf8");
const fetchSite = (path, init) =>
  worker.fetch(new Request(base + path, init), {
    ASSETS: { fetch: (request) => new Response(new URL(request.url).pathname) },
  });

test("addresses of earlier versions lead to what replaced them", async () => {
  for (const prefix of ["/", "/zh/"]) {
    for (const [page, target, status] of [
      ["open-source", "download/", 308], ["pricing", "#free", 302], ["cloud", "#always-on", 302], ["community", "", 302],
    ]) {
      const path = prefix + page, url = new URL(prefix + target, base);
      assert.equal(existsSync("dist" + path), false);
      for (const suffix of ["", "/", "/?lang=zh&post=example", "/index.html"]) {
        const response = await fetchSite(path + suffix);
        assert.equal(response.status, status, path + suffix);
        assert.equal(response.headers.get("Location"), url.href, path + suffix);
      }
      const html = read(url.pathname + "index.html");
      if (url.hash) assert.ok(html.includes(`id="${url.hash.slice(1)}"`), url.href);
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
  const www = await worker.fetch(new Request("https://www.quantpixie.com/zh/plan/?a=b"));
  assert.equal(www.status, 308);
  assert.equal(www.headers.get("location"), base + "/zh/plan/?a=b");
  const local = await worker.fetch(new Request("http://localhost:8794/"), {
    ASSETS: { fetch: () => new Response("ok") },
  });
  assert.equal(local.status, 200);
});

const outside = new Set(["https://github.com", "https://www.investor.gov", "https://support.apple.com", "https://learn.microsoft.com"]);
test("both languages have working internal links, assets, canonical and sharing metadata", () => {
  const urls = [...read("/sitemap.xml").matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => new URL(m[1]));
  // The sitemap and the pages whose visits are counted are the same list.
  assert.deepEqual(urls.map((url) => url.pathname).sort(), [...pages].sort());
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
    assert.match(html, /href="https:\/\/github\.com\/QuantPixie\/Advisor" class="repo-link[ "]/);
    assert.doesNotMatch(html, /href="[^"]*\/(?:community|pricing|cloud|open-source)\//);
    assert.ok(html.includes('property="og:image"'));
    for (const [, value] of html.matchAll(/(?:src|href|property="og:image" content)="([^"]+)"/g)) {
      const url = new URL(value, base + path);
      if (url.origin !== base) {
        if (path.endsWith("/sources/")) {
          const { data, accounts } = JSON.parse(readFileSync(`scripts/sources.${zh ? "zh" : "en"}.json`));
          const documents = [...Object.values(data.docs), ...Object.values(accounts.docs), "https://rtpr.io/terms"];
          if (url.protocol === "https:" && documents.some((href) => new URL(href).href === url.href)) continue;
        }
        assert.ok(outside.has(url.origin), path + " -> " + url.href);
        // A guide or file on the main branch has the same path in this checkout.
        const file = url.pathname.match(/^\/QuantPixie\/Advisor\/(?:blob|tree)\/(?:main|dev)\/(.+)$/);
        if (file) assert.ok(existsSync("../" + file[1]), path + " -> " + url.href);
        continue;
      }
      let target = url.pathname;
      if (target.endsWith("/")) target += "index.html";
      assert.ok(existsSync("dist" + target), path + " -> " + target);
      if (url.hash === "#/results" && /^\/(zh\/)?demo\/$/.test(url.pathname)) {
        assert.match(read("/static/js/visitor.js"), /"results"/);
        assert.match(read("/static/js/results.js"), /export function ResultsPage/);
      } else if (url.hash) assert.ok(read(target).includes('id="' + url.hash.slice(1) + '"'), path + " -> " + value);
    }
  }
  for (const path of ["/", "/zh/"]) {
    assert.match(read(path + "404.html"), /noindex/);
    assert.equal(read(path + "sources/index.html").match(/<details>/g)?.length, 29);
    const html = read(path + "index.html");
    for (const id of ["features", "views", "safety", "sources", "get-started", "top", "flow", "rules", "pro", "free", "always-on"])
      assert.ok(html.includes('id="' + id + '"'), id);
  }
});

test("HTML disallows external scripts and proxy injection", () => {
  const headers = read("/_headers");
  assert.match(headers, /default-src 'self'/);
  assert.match(headers, /Cache-Control: public, no-cache, no-transform/);
  // The same policy refuses inline styles and handlers, so a page that has one would look broken.
  for (const path of pages.filter((path) => !path.endsWith("/demo/")))
    assert.doesNotMatch(read(path + "index.html"), /\sstyle="|<style|<script>|\son[a-z]+="/, path);
});

test("the public directory includes only approved site and dashboard assets", () => {
  for (const file of readdirSync("dist", { recursive: true, withFileTypes: true })) {
    if (!file.isFile()) continue;
    const asset = relative("dist/static", join(file.parentPath, file.name)).replaceAll("\\", "/");
    if (!asset.startsWith("..")) {
      if (["boot.js", "guide/boot.js"].includes(asset)) {
        const page = asset === "boot.js" ? "index.html" : "guide.html";
        assert.ok(readFileSync("../advisor/web/" + page, "utf8").includes(read("/static/" + asset)), asset);
        continue;
      }
      assert.match(asset, /^(?:i18n\/en\.json|(?:styles|intraday|longcard|guide)\.css|(?:mark|relief)\.svg|vendor\/(?:fonts\/Inter-latin(?:-ext)?\.woff2|preact-htm\.module\.js|lightweight-charts\.js)|(?:js|guide)\/(?:[a-z0-9-]+|pages\/(?:overview|events|stock|news|activity|alerts|intraday(?:-commands|-draft|-history|-marks)?|local|parallel|portfolio|models|team|settings|calibration))\.js)$/);
      const src = /^js\/(?:api|session|visitor|market|public-overview|documents|results|outcomes)\.js$/.test(asset) ? "readonly/" + asset.slice(3)
        : /^guide\/(?:guide-)?session\.js$/.test(asset) ? "readonly/session.js"
        : "../advisor/web/" + asset.replace(/^guide\/(?=api\.js$)/, "js/guide-").replace(/^guide\//, "js/");
      assert.deepEqual(readFileSync("dist/static/" + asset), readFileSync(src), asset);
      continue;
    }
    assert.match(
      file.name,
      /^(?:index\.html|404\.html|_headers|licenses\.txt|robots\.txt|sitemap\.xml|(?:theme|site|home|plan|download|sources)\.js|(?:style|sources|visitor)\.css|[a-z0-9-]+\.(?:png|svg|woff2|webp))$/,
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
    ["range.webp", 2880, 1800, 300],
    ["range-sm.webp", 1440, 900, 180],
  ]) {
    const file = readFileSync("dist/assets/" + asset);
    const info = await sharp(file).metadata();
    assert.deepEqual([info.width, info.height], [width, height], asset);
    assert.ok(file.length < budget * 1024, asset);
  }
  for (const path of ["/", "/zh/"]) {
    const html = read(path + "index.html");
    assert.match(html, /<source media="\(max-width: 860px\)" srcset="\/assets\/range-sm.webp">/);
    assert.match(html, /fetchpriority="high" src="\/assets\/range.webp"/);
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

test("screenshots cover every step, language, theme and width, and show the fictional company only", async () => {
  const { shots } = JSON.parse(readFileSync("assets/shots/shots.json", "utf8"));
  const expected = steps.flatMap((step) => ["en", "zh"].flatMap((lang) => ["dark", "light"].flatMap((theme) =>
    ["wide", "tall"].map((size) => `${step}-${lang}-${theme}-${size}.webp`))));
  assert.deepEqual(shots.map((shot) => shot.file).sort(), expected.sort());
  assert.deepEqual(readdirSync("dist/assets/shots").sort(), expected);
  for (const { step, file, width, height, size, text } of shots) {
    const picture = readFileSync("dist/assets/shots/" + file), info = await sharp(picture).metadata();
    assert.deepEqual([info.width, info.height], [width, height], file);
    assert.deepEqual([width, height], size === "wide" ? [1860, 1240] : [780, 1040], file);
    assert.ok(picture.length < (size === "wide" ? 140 : 80) * 1024, file);
    // Any other word in capitals could be the ticker of a real company.
    const words = new Set(text.match(/\b[A-Z][A-Z0-9]+\b/g));
    assert.equal(words.delete(company.symbol) || step === "match", true, file);
    assert.deepEqual([...words].filter((word) => !["SEC", "EDGAR", "ET", "D1", "AI", "US", "EX"].includes(word)), [], file);
    assert.doesNotMatch(text, /@|\d{7}|placeholder/, file);
    // The figures are those of the example plan.
    if (step === "match") for (const n of [...Object.values(figures.odds), company.stop.toFixed(2)]) assert.ok(text.includes(n), `${file} ${n}`);
    if (step === "check") for (const n of [figures.cut.sold, figures.cut.limit.toFixed(2), figures.cut.proceeds.toFixed(2)]) assert.ok(text.includes(n), `${file} ${n}`);
  }
  for (const path of pages) {
    const pictures = [...read(path + "index.html").matchAll(/(?:src|srcset)="\/assets\/([^"]+\.(?:png|webp|jpe?g|gif))"/g)].map(([, name]) => name);
    const home = ["/", "/zh/"].includes(path), lang = path.startsWith("/zh/") ? "zh" : "en";
    assert.deepEqual(pictures.filter((name) => name.startsWith("shots/")).sort(), home ? expected.filter((name) => name.includes(`-${lang}-`)).map((name) => "shots/" + name) : [], path);
    for (const name of pictures.filter((name) => !name.startsWith("shots/")))
      assert.match(name, home ? /^range(?:-sm)?\.webp$/ : path.endsWith("/brand/") ? /^(?:icon-\d+|social(?:-zh)?)\.png$/ : /^icon-\d+\.png$/, path);
  }
  assert.deepEqual(readdirSync("dist/assets").filter((name) => /\.(webp|jpe?g|gif)$/.test(name)).sort(), ["range-sm.webp", "range.webp"]);
});

test("the examples use the figures, limits and words of the dashboard", () => {
  const source = (file) => readFileSync("../advisor/" + file, "utf8"), en = (zh) => zh && words[zh];
  const words = JSON.parse(source("web/i18n/en.json")), written = JSON.parse(source("wording.en.json"));
  assert.equal(Number(source("analyst.py").match(/^MANIPULATION_BLOCK = (\d+)/m)[1]), manipulation.block);
  assert.match(source("analyst.py"), /blended = round\(\(analysis\.manipulation\.risk \+ signals\["score"\]\) \/ 2\)/);
  assert.ok(manipulation.model < manipulation.block && manipulation.blended >= manipulation.block);
  const settings = source("settings.py");
  assert.equal(Number(settings.match(/"position_max_pct": ([\d.]+)/)[1]), limits.ceiling * 100);
  assert.equal(Number(settings.match(/"risk_budget_pct": ([\d.]+)/)[1]), limits.risk * 100);
  // One more share would pass the ceiling, and the loss at the stop stays inside its own.
  const { raise, cut } = figures, { equity, shares, stop } = company;
  assert.ok(raise.after * raise.limit <= equity * limits.ceiling && (raise.after + 1) * raise.limit > equity * limits.ceiling);
  assert.ok(raise.loss <= equity * limits.risk && raise.loss === (raise.limit - stop) * raise.after);
  assert.equal(cut.sold + cut.left, shares);
  assert.ok((guidance.after[0] + guidance.after[1]) / 2 < guidance.before[0]);
  const label = { en: buttons((text) => text), zh: buttons((_, text) => text) };
  for (const [key, zh] of Object.entries(label.zh)) assert.equal(en(zh), label.en[key], zh);
  const notice = "消息的操纵风险偏高（{risk}），买入类建议已降为观望，等待独立来源印证后再决定。";
  assert.ok(read("/zh/index.html").includes(notice.replace("{risk}", manipulation.blended)));
  assert.ok(read("/index.html").includes(written[notice].replace("{risk}", manipulation.blended)));
});

test("a comparison is dated, sourced and left out once it is old", () => {
  const { checked, days, columns, rows, until, current } = comparison();
  assert.equal(comparison(Date.parse(checked)).current, true);
  assert.equal(comparison(until.getTime()).current, false);
  assert.equal(until - Date.parse(checked), days * 86400e3);
  assert.ok(days <= 120);
  for (const row of rows) for (const { id } of columns) {
    assert.ok(row[id].en.trim() && row[id].zh.trim(), id);
    assert.ok(row[id].sources.length > 0, row.en + " " + id);
    for (const { name, url, quote, note } of row[id].sources) assert.ok(name && (quote || note) && new URL(url).protocol === "https:", row.en + " " + id);
  }
  for (const path of ["/", "/zh/"]) assert.equal(read(path + "index.html").includes('id="compare"'), current);
});

test("the site says it is free, has no price list and does not use the registered mark", () => {
  for (const path of pages.filter((path) => !path.endsWith("/demo/"))) {
    const html = read(path + "index.html");
    assert.doesNotMatch(html, /®|\$0\b|\$99\b|\/(?:month|mo)\b/, path);
    for (const [nav] of html.matchAll(/<nav[^>]*(?:id="nav"|aria-label="(?:Footer|页尾)")[\s\S]*?<\/nav>/g))
      assert.doesNotMatch(nav, /费用|价格|定价|Pricing/, path);
  }
  assert.match(read("/index.html"), /Free and open source/);
  assert.match(read("/zh/index.html"), /开源免费/);
});

test("desktop downloads match the release names and disclose signing status", () => {
  for (const path of ["/", "/zh/"]) {
    const page = read(path + "download/index.html");
    assert.match(page, /Advisor\/archive\/refs\/heads\/main.zip/);
    assert.match(page, /not notarized|未经 Apple 公证/);
    assert.match(page, /no publisher signature|没有发行者签名/);
    const published = process.env.DESKTOP_PREVIEW === release;
    assert.equal(page.split(`/releases/download/${release}/QuantPixie-Advisor-`).length - 1, published ? 5 : 0);
    assert.equal(page.includes("/SHA256SUMS.txt"), published);
  }
});


test("visits are daily totals per page, and only the private token reads them", async () => {
  const records = new Map();
  const storage = {
    get: async (key) => (Array.isArray(key) ? new Map(key.filter((k) => records.has(k)).map((k) => [k, records.get(k)])) : records.get(key)),
    put: async (key, value) => void records.set(key, value),
  };
  const token = "a-private-token-of-at-least-32-characters";
  const digest = Buffer.from(await crypto.subtle.digest("SHA-256", Buffer.from(token))).toString("hex");
  const object = new DemoSnapshot({ storage });
  const env = { VISITS_SHA256: digest, STORE: { idFromName: (name) => (assert.equal(name, "visits-v1"), name), get: () => ({ fetch: (url, init) => object.fetch(new Request(url, init)) }) } };
  const work = [], ctx = { waitUntil: (promise) => work.push(promise) };
  const browser = { "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0" };
  const open = (path, { status = 200, method = "GET", headers = browser } = {}) => count(new Request(base + path, { method, headers }), status, env, ctx, 0);
  open("/");
  open("/zh/plan/");
  open("/zh/plan/", { status: 304 });
  // Robots, prefetches, assets, unknown addresses, errors and other methods are not visits.
  open("/", { headers: { "User-Agent": "Googlebot/2.1" } });
  open("/", { headers: { ...browser, "Sec-Purpose": "prefetch" } });
  open("/", { headers: {} });
  open("/assets/site.js");
  open("/zh/plan/?email=someone@example.com", { status: 404 });
  open("/plan/x/");
  open("/", { method: "HEAD" });
  await Promise.all(work);
  const day = new Date().toISOString().slice(0, 10);
  assert.deepEqual([...records], [[day, { "/": 1, "/zh/plan/": 2 }]]);
  const ask = (headers, query = "") => worker.fetch(new Request(base + "/_visits" + query, { headers }), env);
  const answer = await ask({ Authorization: "Bearer " + token }, "?days=7");
  assert.equal(answer.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await answer.json(), { [day]: { "/": 1, "/zh/plan/": 2 } });
  for (const [headers, query] of [[{}, ""], [{ Authorization: "Bearer " + token.replace("a", "b") }, ""], [{ Authorization: "Bearer " + token }, "?days=0"], [{ Authorization: "Bearer " + token }, "?days=1000"]])
    assert.equal((await ask(headers, query)).status, 404);
  assert.equal(await report(new Request(base + "/_visits", { headers: { Authorization: "Bearer " + token } }), { ...env, VISITS_SHA256: undefined }), null);
  // Writes thin out as a day fills up. At 50,000 they stop until the next UTC day.
  const add = async (n, on = day) => (await (await object.fetch(new Request("https://visits/", { method: "POST", body: JSON.stringify({ [on]: { "/": n } }) }))).json()).gap;
  records.clear();
  assert.equal(await add(1_999), 10_000);
  assert.equal(await add(1), 60_000);
  assert.equal(await add(8_000), 600_000);
  const midnight = await add(40_000);
  assert.ok(midnight > 0 && midnight <= 86400e3);
  await add(5);
  assert.deepEqual(records.get(day), { "/": 50_000 });
  // What a Worker held over midnight still goes to its own day and leaves the new day's pace alone.
  assert.equal(await add(3, "2026-12-01"), 10_000);
  assert.deepEqual(records.get("2026-12-01"), { "/": 3 });
  // The privacy page states what is kept.
  assert.match(read("/privacy/index.html"), /one total per page/);
  assert.match(read("/zh/privacy/index.html"), /只有每页的总数/);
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

test("the tutorial is the product's own, with exercise data in place of the API", async () => {
  for (const home of ["/", "/zh/"]) {
    const path = home + "demo/guide/", html = read(path + "index.html");
    assert.ok(html.includes(`<div id="walkthrough" data-home="${home}demo/" data-download="${home}download/">`));
    assert.match(html, /<script type="module" src="\/static\/guide\/walkthrough\.js">/);
    assert.ok(html.indexOf("/assets/theme.js") > 0 && html.indexOf("/assets/theme.js") < html.indexOf("/static/guide/boot.js"));
    assert.doesNotMatch(html, /importmap|theme-color|<script(?![^>]* src=)/);
    const styles = [...html.matchAll(/<link rel="stylesheet" href="([^"]+)">/g)].map(([, file]) => file);
    assert.deepEqual(styles, ["styles", "intraday", "longcard", "guide"].map((name) => `/static/${name}.css`));
    for (const file of styles) assert.ok(read(file).length > 1000, file);
    assert.match((await fetchSite(path)).headers.get("Content-Security-Policy"), /style-src 'self' 'unsafe-inline'; script-src 'self';/);
  }
  const files = readdirSync("dist/static/guide", { recursive: true }).filter((file) => file.endsWith(".js"));
  const modules = files.map((file) => read("/static/guide/" + file));
  assert.doesNotMatch(modules.join("\n"), /new (?:EventSource|WebSocket|XMLHttpRequest)|sendBeacon\(|\/api\/session/);
  assert.deepEqual(files.filter((_, i) => /\bfetch\(/.test(modules[i])), ["i18n.js"]);
});
