import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { validView } from "../view.mjs";

// Derive a fictional dashboard with the same read models, never real credentials,
// articles or captured market data. Public checks exercise the real signed feeds.
let sample;
// Building takes seconds and blocks this process, along with the timeouts of any page
// open beside it. The suite calls this before it opens one.
export const prepare = () => { sample ||= build(); };
function build() {
  const dir = mkdtempSync(join(tmpdir(),"advisor-fictional-"));
  try {
    const scored=JSON.parse(execFileSync("uv", ["run","python","tests/browser/display_demo.py",dir,"--scores"], {cwd:".."}));
    const rendered = Object.fromEntries(readdirSync(dir).map(file=>[file.slice(0,-5),JSON.parse(readFileSync(join(dir,file)))]));
    // Exercise the actual publication boundary before introducing any UI-only scenarios.
    for (const [name, document] of Object.entries(rendered))
      assert.ok(validView(name,document), "The website rejected the rendered "+name);
    const {record,assessment}=scored;
    assert.ok(validView("zh-scorecard",{record,assessment}));
    const invalid=structuredClone(assessment);
    invalid.forward.all.last.right=999;
    assert.ok(!validView("zh-scorecard",{record,assessment:invalid}));
    return {rendered,scored};
  } finally { rmSync(dir,{recursive:true,force:true}); }
}
export async function fixtures(page) {
  const now = Math.floor(Date.now()/1000);
  const day = now - now % 86400;
  prepare();
  const view = structuredClone(sample.rendered);
  view.pulse.asof = view.index.asof = now;
  // Two distinct translations and a recoverable source. The first fixture
  // page is embedded, later pages and the drawer read the public archive.
  view.index.languages = ["en","zh"];
  for (const key of [...view.index.batches, ...view.index.buckets.map(n=>"stories-"+n)]) {
    for (const code of view.index.languages) {
      view[code+"-"+key] = view[key].map(row=>key.startsWith("news-")
        ? {...row,title:row.symbols[0]+(code==="en"?" earnings":" 模拟财报"),
          // A valid hit can mention another company before the selected one.
          symbols:row.symbols.includes("TSLA") ? ["NVDA","TSLA"] : row.symbols}
        : {...row,content:code==="en"?"Illustrative results":"模拟业绩摘要"});
    }
  }
  // The fixture renderer uses the same source text for both locales. Give the
  // watchlist distinct headlines so a language mix-up is visible during review.
  for (const row of view["en-home"].watchlist) row.advisory.headline = "Buy dips in stages";
  const demo = { v: 1, start: day-3600, asof: now, cash: 9350, gain: 12, state: "closed",
    curve: [[day-3600, 0],[now, 12]], holdings: [["AAPL", 1, 650, 180]],
    picks: [["AAPL", 650]], decisions: [[now-32, "buy", "AAPL", 650, "trend"]], fills: [[now-30, "AAPL", "buy", 1]] };
  await page.route("**/api/demo", route=>route.fulfill({json:demo}));
  await page.route("**/api/view/*",route=>{
    const key=new URL(route.request().url()).pathname.slice(10);
    if (key.endsWith("-scorecard") && view[key]?.record) view[key].record.asof = view.index.asof;
    return route.fulfill({json:view[key] ?? null});
  });
  return {demo,view};
}
function reads(requests) {
  for (const request of requests) assert.match(request,/^GET \/api\/(?:demo|view\/[a-zA-Z0-9-]+)$/);
  for (const required of ["demo","view/index","view/pulse","view/chart-NVDA-1d"])
    assert.ok(requests.includes("GET /api/"+required),required);
}

// The plans come first in the demo: what each result means and does, one click from the plan itself.
async function checkPlans({page, at, fixture, home, width, url, fit, snap, label, audit}) {
  const english = home === "/";
  const {view, demo} = fixture;
  const refresh = async () => {
    view.index.asof++;
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  };
  const names = ["AAPL","NVDA","TSLA"].map(symbol => (english ? "en" : "zh") + "-stock-" + symbol);
  const plans = names.map(name => structuredClone(view[name].plan));
  const outcome = (key, label, probability, acts) =>
    ({key, ref:"e1."+key, label, probability, acts, lines:[], drops:[], open:true});
  const sale = {id:"x1", kind:"sell", price:null, sell_pct:100, status:"waiting", after:["e1.a"], until:[]};
  const event = {id:"e1", what:english?"Fictional earnings":"模拟财报", question:"", awaited:true, after:[],
    due:"2027-01-20T21:00:00Z", outcomes:[
      outcome("a", english?"Margin falls":"毛利率走弱", 25, [sale]),
      outcome("b", english?"Margin holds":"毛利率守住", 75, [])]};
  const set = acting => names.forEach((name, index) => {
    const own = structuredClone(event);
    if (!acting || !name.endsWith("NVDA")) own.outcomes[0].acts = [];
    const plan = view[name].plan = {...structuredClone(plans[index]), entries:[], sells:[], targets:[], stop:null,
      invalidation:null, graph:{events:[own], previews:{}}};
    // An edition published before this page has no such list.
    delete plan.price_checks;
  });
  const block = at(".public-plans");
  const row = block.locator(".public-plan");
  // The watchlist appears before its three stock requests finish. Let the initial plans render
  // together before changing the fixtures, so one batch cannot contain two editions.
  await block.waitFor();
  set(true);
  await refresh();
  await row.filter({hasText:event.outcomes[0].label}).waitFor();
  assert.equal(await row.count(), 1);
  const text = await row.innerText();
  for (const part of ["NVDA", event.what, "25%", "75%", english?"Sell 100% of the holding":"卖出持仓的 100%",
    english?"Nothing to do":"不用动"]) assert.ok(text.includes(part), label + " plans: " + part);
  // Ahead of the watchlist, and on a phone within the first screen.
  await page.evaluate(() => scrollTo(0, 0));
  assert.ok(await page.evaluate(() => document.querySelector(".public-plans")
    .compareDocumentPosition(document.querySelector(".watchlist-card")) & Node.DOCUMENT_POSITION_FOLLOWING));
  if (width === 390) {
    assert.ok(await row.evaluate(el => el.getBoundingClientRect().bottom <= innerHeight), label + " plan in view");
    await audit(page, label + " plans");
  }
  await fit();
  await snap("plans");

  // Nothing held in the paper account: the reason comes from the last decision on file.
  const portfolio = at(".portfolio-card");
  const kept = structuredClone(demo);
  Object.assign(demo, {holdings:[], picks:[["AAPL",0],["NVDA",0]],
    decisions:[[demo.asof-32,"hold",null,0,null]], asof:demo.asof+1});
  await refresh();
  await portfolio.getByText(english?/Every published target weight is 0%/:/公开的目标仓位都是 0%/).waitFor();
  // The weights are all the page can see. Why the rules gave them is not on file.
  assert.doesNotMatch(await portfolio.innerText(), /positive|score|为正|得分/);
  await fit();
  await snap("nothing-held");
  Object.assign(demo, kept, {asof:kept.asof+2});
  await refresh();
  await portfolio.locator(".holdings-table").waitFor();

  // One click to the plan. A result and its action are in the first screen, and sizing stays folded.
  await row.click();
  await page.waitForURL(url + "#/stock/NVDA?see=plan");
  await at(".pg-outcome").first().waitFor();
  assert.equal(await at(".plan-brief > div").count(), 4);
  if (width === 390 || width === 1440) await page.waitForFunction(count => {
    const boxes = [...document.querySelectorAll(".pg-outcome")].slice(0, count).map(el => el.getBoundingClientRect());
    return boxes.length === count && boxes.every(box => box.top >= 0 && box.bottom <= innerHeight);
  }, width === 390 ? 1 : 2);
  assert.equal(await at(".plan-multiplier:visible").count(), 0);
  await fit();
  await snap("plan");
  await page.goto(url + "#/");

  // With nothing to trade anywhere, the next events stand in its place.
  set(false);
  await refresh();
  await block.getByText(english?"What the plans wait for next":"最近要等的事件").waitFor();
  assert.equal(await row.count(), 3);
  names.forEach((name, index) => { view[name].plan = plans[index]; });
  await refresh();
  await at(".watchlist-row").first().waitFor();
}

async function checkResults({ page, home, at, fixture: {view}, fit, audit, label, snap, url }) {
  const en = home === "/", code = en ? "en" : "zh";
  const card = view[code + "-scorecard"], original = card.record, previous=card.assessment;
  const {record,assessment,details}=structuredClone(sample.scored);
  const calls = record.rows;
  const saved = [];
  for (const row of calls) {
    const report = view[code + "-report-" + row.id];
    saved.push([report, report.created_at,report.context]);
    report.context=structuredClone(report.context);
    const time=offset=>new Date((row.written+offset)*1000).toISOString();
    for (const item of report.context.news || []) {
      item.published_at=time(-3600);
      item.received_at=time(-300);
    }
    report.context.study.cutoff=time(-90);
    report.context.study.review_at=time(31*3600);
    report.context.observation=details[row.id];
    report.created_at = new Date(row.written * 1000).toISOString();
  }
  card.assessment=assessment;
  card.record = {...record,
    absent:{...original.absent, forward:{total:2,paired:[2,1,0],behind:[1,1,0]}}};
  view.index.asof++;
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/view/"+code+"-scorecard")),
    page.evaluate(() => document.dispatchEvent(new Event("visibilitychange"))),
  ]);
  const link = at(".overview-page a[href='#/results']");
  await link.click();
  await page.waitForURL(url+"#/results");
  const behind = at(".result-totals [data-filter=behind]");
  await behind.waitFor();
  assert.equal(await behind.locator("b").innerText(), "1");
  const forecast=at(".results-page .card-toggle").filter({hasText:/五日预测|Five-session forecast|Five-day forecast/i}).first();
  if (await forecast.getAttribute("aria-expanded")==="false") await forecast.click();
  const measures=at(".results-page .review-measures");
  await measures.waitFor();
  assert.match(await measures.innerText(),/Brier/);
  assert.match(await measures.innerText(),/0\.232/);
  await measures.scrollIntoViewIfNeeded();
  await fit();
  await snap("results-forecast");
  if (await forecast.getAttribute("aria-expanded")==="true") await forecast.click();
  assert.match(await at(".withdrawn").innerText(), /2 份已撤下|2 are no longer displayed/);
  await page.evaluate(() => scrollTo(0,0));
  await fit();
  await snap("results");
  await audit(page, label+" results");
  const rows = at(".result-table tbody tr");
  // Another way of counting changes the list beneath it and leaves the totals by report alone.
  const equal = at("[data-method=equal]");
  assert.equal(await at(".result-methods button").count(), 5);
  assert.match(await equal.innerText(), /1\/3/);
  await equal.click();
  assert.equal(await equal.getAttribute("aria-pressed"), "true");
  assert.equal(await rows.count(), 3);
  assert.equal(await behind.locator("b").innerText(), "1");
  await at("[data-method=each]").click();
  await behind.click();
  assert.equal(await rows.count(), 1);
  assert.match(await rows.innerText(), /NVDA/);
  assert.match(await rows.innerText(), /−2.90/);
  assert.ok((await rows.innerText()).includes("#"+calls.find(r=>r.symbol==="NVDA").id));
  assert.equal(await at("[data-filter=all] b").innerText(), "3");
  if (page.viewportSize().width < 600) await rows.first().scrollIntoViewIfNeeded();
  await snap("results-behind");
  await rows.locator("button").click();
  await at(".drawer .verdict-headline").first().waitFor();
  const review=at(".drawer .relative-review").first();
  await review.waitFor();
  assert.match(await review.innerText(),/57%/);
  assert.match(await review.innerText(),/2026-08-10/);
  await review.locator(".review-detail summary").first().click();
  await review.locator(".review-dates").scrollIntoViewIfNeeded();
  await fit();
  await snap("results-timeline");
  // Publishing a new edition with a reused report number must close the old detail.
  const report = view[code + "-report-" + calls.find(r=>r.symbol==="NVDA").id];
  const stamp = report.created_at;
  report.created_at = new Date(Date.parse(stamp)+1000).toISOString();
  view.index.asof++;
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/view/"+code+"-scorecard")),
    page.evaluate(() => document.dispatchEvent(new Event("visibilitychange"))),
  ]);
  await at(".drawer .verdict-headline").first().waitFor({state:"detached"});
  assert.equal(await behind.getAttribute("aria-pressed"),"true");
  assert.equal(await rows.count(), 1);
  report.created_at = stamp;
  await page.getByRole("tab",{name:en?"20 sessions":"20 个交易日", exact:true}).click();
  assert.equal(await at("[data-filter=pending] b").innerText(), "3");
  await at(".results-page select").selectOption("NVDA");
  assert.equal(await rows.count(), 1);
  await page.getByRole("tab",{name:en?"Historical review":"历史回看"}).click();
  assert.equal(await rows.count(), 0);
  await fit();
  card.record = original;
  card.assessment=previous;
  for (const [report, created, context] of saved) {
    report.created_at = created;
    report.context=context;
  }
  await page.goto(url+"#/");
  await at(".overview-page .watchlist-row").first().waitFor();
}

export async function checkViewer({page, home, width, fit, snap, base, label, audit, local}) {
  const at = selector => page.locator(selector);
  const requests = [];
  const record = req => {
    const url = new URL(req.url());
    if (req.method() !== "GET" || url.pathname.startsWith("/api/") || url.origin !== new URL(base).origin)
      requests.push(req.method() + " " + url.pathname + url.search);
  };
  page.on("request", record);
  const fixture = local && await fixtures(page);
  if (fixture) {
    // An edition can be valid for another fifteen minutes after a waiting
    // event's time passes. Keep real decisions and hide expired arrangements.
    const snapshot = fixture.view[home === "/" ? "en-home" : "zh-home"];
    const check = (label, hours, status = "waiting") => ({
      symbol:"NVDA", step:label, label, status, kind:"checkpoint",
      due:new Date(Date.now()+hours*3600000).toISOString(),
    });
    const elapsed = check("Elapsed", -1);
    snapshot.plan = [elapsed, check("Still due", -2, "due"), check("Tomorrow", 24), check("Too far", 169)];
    snapshot.arrangements = [elapsed];
  }
  const url = base + home + "demo/";
  const response = await page.goto(url);
  assert.ok([200,304].includes(response.status()));
  await at(".app-shell .overview-page #status[data-state]").waitFor();
  assert.equal(await at("link[rel=canonical]").getAttribute("href"), "https://quantpixie.com" + home + "demo/");
  assert.equal(await at("html").getAttribute("lang"), home === "/" ? "en" : "zh-CN");
  assert.equal(await at(".sidebar .repo-link").getAttribute("href"),"https://github.com/QuantPixie/Advisor");
  assert.equal(await at(".sidebar .nav-link").count(), 12);
  assert.equal(await at(".sidebar a[href='#/results']").count(), 1);
  for (const link of [".sidebar .nav-link", ".public-tutorial"])
    assert.equal(await at(link + "[href$='/demo/guide/']").getAttribute("href"), home + "demo/guide/");
  assert.equal(await at(".sidebar .public-home").getAttribute("href"), home);
  assert.equal(await at(".sidebar .brand").getAttribute("href"), "#/");
  const indicator = at(width <= 760 ? ".mobile-bar .demo-tag" : ".sidebar .brand-sub");
  assert.ok(await indicator.isVisible());
  assert.match(await indicator.innerText(), home === "/" ? /Read only/ : /只读演示/);
  assert.deepEqual((await at(".watchlist-row .ticker-sym").allTextContents()).sort(), ["AAPL","NVDA","TSLA"]);
  assert.ok(await at(".portfolio-card").isVisible());
  if (local) {
    const attention = await at(".attention").innerText();
    assert.match(attention, /Still due/);
    assert.match(attention, /Tomorrow/);
    assert.doesNotMatch(attention, /Elapsed|Too far/);
    // The scorecard is read once it is within reach, which on a phone takes a scroll.
    await page.evaluate(() => document.querySelector(".score-marker")?.scrollIntoView());
    await at(".overview-page a[href='#/results']").waitFor();
    await checkResults({page,home,at,fixture,fit,audit,label,snap,url});
    await fit();
    await page.evaluate(() => scrollTo(0, 0));
  }
  assert.notEqual(await at("#status").getAttribute("data-state"), "offline");
  assert.equal(await at(".ask input").getAttribute("readonly"), "");
  assert.equal(await at(".add-symbol input").getAttribute("readonly"), "");
  await fit();
  await snap("portfolio");
  if (local) await checkPlans({page, at, fixture, home, width, url, fit, snap, label, audit});
  if (fixture) {
    const banner=at("[data-review-pending]");
    const index=fixture.view.index;
    const refresh = async () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    // Cross a New York date boundary so a time alone would be ambiguous.
    index.held={news:1,reports:2,since:index.asof-90000};
    index.asof++;
    await refresh();
    await banner.filter({hasText:home==="/"?"1 news item and 2 reports under review":"1 条新闻、2 份研判待复核"}).waitFor();
    // One line until it is opened. What changed is said in it, for a screen reader too.
    assert.equal(await banner.getAttribute("role"), "status");
    assert.ok(!await banner.locator("dl").isVisible());
    assert.ok((await banner.boundingBox()).height <= 64, label + " review banner height");
    await banner.locator("summary").click();
    await banner.locator("dl").waitFor();
    assert.deepEqual(await banner.locator("dt").allTextContents(), home === "/"
      ? ["First flagged", "Other content synced", "Market sync"] : ["最早提交", "其余内容同步", "行情同步"]);
    assert.equal(await banner.locator(".review-zone").innerText(), home === "/" ? "Times in ET" : "以上为美东时间");
    const published = fixture.view[home === "/" ? "en-home" : "zh-home"].watchlist;
    assert.deepEqual((await at(".watchlist-row .note-main").allTextContents()).sort(),
      published.map(row => row.advisory.headline).sort());
    const times = await banner.locator("dd").allTextContents();
    assert.equal(times.length, 3);
    for (const time of times) assert.match(time, /\d{4}.*\d{2}:\d{2}/);
    await fit();
    if (width === 390) await audit(page, label + " item review");
    await snap("item-review");

    // A whole edition can enter review without changing the last published items.
    index.review_pending = index.asof + 1;
    await refresh();
    await banner.getByText(home === "/" ? "New edition under review" : "新一批内容复核中", {exact:true}).waitFor();
    assert.deepEqual(await banner.locator("dt").allTextContents(), home === "/"
      ? ["First flagged", "Last verified edition", "Market sync"] : ["最早提交", "上次核验版本", "行情同步"]);
    assert.deepEqual(await banner.locator("dd").allTextContents(), times);
    await fit();
    await snap("edition-review");

    // Reject an older pulse. The live dot and warning must agree with the
    // review panel immediately, even before the next page reload.
    const live = at(".market-status .dot.live");
    const warning = at(".banners").getByText(/Quote feed paused|行情同步暂时中断/);
    assert.ok(await live.isVisible());
    const pulse = fixture.view.pulse;
    const latest = pulse.asof;
    pulse.asof -= 120;
    await refresh();
    await banner.locator("dd").last().filter({hasText:/Paused|暂停/}).waitFor();
    assert.equal(await live.count(), 0);
    assert.ok(await warning.isVisible());
    pulse.asof = latest;
    await refresh();
    await banner.locator("dd").last().filter({hasText:/\d\d:\d\d/}).waitFor();
    assert.ok(await live.isVisible());
    assert.equal(await warning.count(), 0);
    delete index.review_pending;
    delete index.held;
    index.asof++;
    await refresh();
    await banner.waitFor({state:"detached"});
  }
  if (width === 390 && home === "/") await audit(page, label + " demo");

  const dialog = at('[role=dialog]:has([data-download])');
  async function restricted(selector) {
    if (selector) await at(selector).first().click();
    await dialog.waitFor();
    assert.ok(await dialog.locator(".public-explainer").isVisible());
    assert.deepEqual(await dialog.locator("a").evaluateAll(links => links.map(a => a.getAttribute("href"))),
      [home + "demo/guide/", home + "download/"]);
    assert.equal(await dialog.locator("input,textarea,form").count(), 0);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
  }
  for (const target of [".suggest-btn", ".add-symbol input", ".ask input", ".ask button",
    width <= 760 ? ".quick-nav button" : ".sidebar button.nav-link"]) await restricted(target);
  // The simple view puts attention and the list ahead of the chart, in keyboard
  // order too. The full view keeps its large chart, all metrics and the same state.
  const chart = at(".closes select");
  const periods = at(".periods button");
  const sort = at(".watch-tools select");
  const simpleRows = at(".daily-board.simple .watchlist-card ~ .closes");
  await simpleRows.waitFor();
  await chart.selectOption("NVDA");
  // A short published history may have only the 5-day interval available.
  const selectedPeriod = (local || await periods.nth(1).isEnabled()) ? periods.nth(1) : periods.first();
  await selectedPeriod.click();
  await sort.selectOption("gainers");
  await at(".view-switch button").nth(1).click();
  await at(".daily-board.full .closes ~ .watchlist-card .watchlist-table.full").waitFor();
  assert.equal(await chart.inputValue(), "NVDA");
  assert.equal(await selectedPeriod.getAttribute("aria-pressed"), "true");
  assert.equal(await sort.inputValue(), "gainers");
  await fit();
  await at(".view-switch button").first().click();
  await simpleRows.waitFor();
  assert.equal(await chart.inputValue(), "NVDA");
  assert.equal(await selectedPeriod.getAttribute("aria-pressed"), "true");
  assert.equal(await sort.inputValue(), "gainers");
  await at(".watch-tools [role=tab]").nth(1).click();
  if (local) assert.deepEqual((await at(".watchlist-row .ticker-sym").allTextContents()).sort(), ["AAPL"]);
  await at(".watch-tools [role=tab]").first().click();
  await at(".watch-tools select").selectOption("");
  await chart.selectOption("AAPL");
  await periods.last().click();
  assert.equal(await periods.last().getAttribute("aria-pressed"), "true");
  await periods.first().click();
  await at(".close-chart input").press("Home");
  assert.equal(await at(".close-chart input").inputValue(),"0");
  await at(".watchlist-row a[href=\"#/stock/NVDA\"]").click();
  await at(".stock-layout .verdict").first().waitFor();
  await fit();
  await snap("stock");
  const tabs = at(".stock-tabs [role=tab]");
  assert.equal(await tabs.count(),4);
  await at(".chart-card canvas").first().waitFor();
  assert.ok((await at(".hero-price").innerText()).match(/\d/));
  if (local) {
    await at(".verdict .ticket-basis > summary").first().click();
    assert.match(await at(".verdict").first().innerText(), /171\.75/);
  }
  assert.equal(await at(".pos-inline").count(),0);
  const intervals = at(".tv-bar").first().locator(":scope > button");
  await intervals.first().click();
  await page.waitForFunction(()=>document.querySelector(".tv-bar > button")?.classList.contains("on"));
  await at(".tv-bar").first().locator("button[title]").first().click();
  await intervals.nth(6).click();
  await at(".chart-card").scrollIntoViewIfNeeded();
  await snap("candles");
  await at("[data-open-plan]").click();
  await at(".long-head").waitFor();
  await at(".long-head .icon").last().click();
  await at(".long-head").waitFor({state:"hidden"});
  for (const target of [".stock-actions button.primary", ".stock-actions > button:last-of-type"]) await restricted(target);
  await tabs.nth(1).click();
  await at(".stock-main .card").first().waitFor();
  await tabs.nth(2).click();
  await at(".stock-main a.feed-item").first().click();
  await at(".drawer .verdict-headline").waitFor();
  await page.keyboard.press("Escape");
  await tabs.nth(3).click();
  const archive=at(".stock-main button.card-toggle").last();
  await archive.waitFor();
  if (await archive.getAttribute("aria-expanded")==="false") await archive.click();
  await restricted(".stock-main button[data-try]");
  await tabs.first().click();
  await at(".back-link").click();
  await at(".overview-page").waitFor();
  const nav = async path => {
    if (await at(".mobile-menu-btn").isVisible()) await at(".mobile-menu-btn").click();
    await at(`.sidebar a[href="#/${path}"]`).click();
  };
  await nav("news");
  await at(".news-page .feed-item").first().waitFor();
  await at(".news-tools select").first().selectOption("TSLA");
  await at('.news-page input[type=search]').fill("TSLA");
  // Wait for the debounced search, not an earlier symbol-only preview.
  await page.waitForFunction(fixture => {
    const rows = Array.from(document.querySelectorAll(".news-page .feed:not(.stale) .feed-item"));
    const tickers = rows.map(row => Array.from(row.querySelectorAll(".symbol"), s => s.textContent));
    return rows.length > 0 && tickers.every(row => row.includes("TSLA"))
      && (!fixture || tickers.some(row => row.includes("NVDA")));
  }, local);
  if (local) assert.deepEqual(await at(".news-page .feed .feed-item").first()
    .locator(".symbol").allTextContents(), ["NVDA", "TSLA"]);
  await at(".news-page .feed-item").first().click();
  await at(".drawer").waitFor();
  if (local) {
    const english=home==="/";
    const button=page.getByRole("button",{name:english?"Show original":"对照原文",exact:true});
    await button.waitFor();
    assert.equal(await button.getAttribute("aria-expanded"), "false");
    assert.ok((await at(".drawer").innerText()).includes(english?"Illustrative results":"模拟业绩摘要"));
    assert.ok(!(await at(".drawer").innerText()).includes("Fictional earnings statement"));
    await button.click();
    await page.getByText("Fictional earnings statement",{exact:true}).waitFor();
    const collapse = page.getByRole("button",{name:english?"Hide original":"收起原文",exact:true});
    assert.equal(await collapse.getAttribute("aria-expanded"), "true");
    await collapse.click();
    assert.equal(await button.getAttribute("aria-expanded"), "false");
    assert.ok(!(await at(".drawer").innerText()).includes("Fictional earnings statement"));
  }
  await page.keyboard.press("Escape");
  if (width===390 || width===1440) {
    for (const landing of [home==="/"?"/zh/":"/",home]) {
      if (await at(".mobile-menu-btn").isVisible()) await at(".mobile-menu-btn").click();
      await at(".sidebar-footer [role=tab]").nth(landing==="/"?1:0).click();
      await page.waitForURL(base+landing+"demo/#/news");
      await at(".news-page .feed-item").first().waitFor();
      assert.equal(await at("html").getAttribute("lang"),landing==="/"?"en":"zh-CN");
    }
  }
  await nav("activity");
  await at(".activity-table, .main-band .empty").first().waitFor();
  await nav("alerts");
  await at(".main-band .page-head").waitFor();
  await page.waitForURL(url + "#/alerts");
  for (const path of ["intraday", "models", "team", "settings"]) {
    await nav(path);
    await page.waitForURL(url+"#/"+path);
    if (path==="intraday") {
      await restricted(".day-guide textarea");
      await restricted(".day-guide .day-buttons button");
    }
    await at(".main-band h1").first().waitFor();
    await fit();
    if (path==="settings") {
      // A fact the public copy does not have is left out of a line, never shown as a gap in it.
      const lines = at(".settings-page :is(.chip,.card-summary)");
      const complete = async () => {
        for (const text of await lines.allTextContents())
          assert.doesNotMatch(text, /undefined|[·:]\s*$|·\s+·/, label+" settings");
      };
      await lines.filter({hasText:/\d+\.\d+\.\d+/}).first().waitFor({state:"attached"});
      await complete();
      await at(".settings-page .view-switch button").nth(1).click();
      await at(".settings-page .card.folded").first().waitFor({state:"detached"});
      await complete();
      await fit();
      await at(".settings-page .view-switch button").first().click();
    }
  }
  if (await at(".mobile-menu-btn").isVisible()) await at(".mobile-menu-btn").click();
  await at(".sidebar .public-home").click();
  await page.waitForURL(base + home);
  await at('#get-started a[href$="/demo/"]').click();
  await page.waitForURL(url);
  await at(".watchlist-row").first().waitFor();
  await page.goto(url + "#/stock/NVDA?act=1");
  await restricted();
  await page.goto(url+"#/");
  await at(".overview-page").waitFor();
  await at(".suggest-btn").click();
  await dialog.waitFor();
  await snap("download-prompt");
  reads(requests);
  page.off("request", record);
  // A handler higher up the page must never cancel this link.
  await dialog.locator("[data-download]").click();
  await page.waitForURL(base + home + "download/");
  await at('a[href$="/archive/refs/heads/main.zip"]').waitFor();
  await fit();
}

export async function checkRefresh(browser, base, widths) {
  const page = await browser.newPage({ reducedMotion:"reduce", colorScheme:"dark" });
  const at = selector => page.locator(selector);
  const requests = [];
  page.on("request", r => {
    if (r.method() !== "GET" || r.url().includes("/api/")) requests.push(r.method()+" "+new URL(r.url()).pathname);
  });
  const local = ["localhost","127.0.0.1"].includes(new URL(base).hostname);
  const data = local && await fixtures(page);
  // An older reviewed batch and a paused quote feed recover independently.
  if (local) {
    data.view.index.asof -= 600;
    data.view.pulse.asof -= 120;
  }
  await page.addInitScript(() => localStorage.setItem("qp.site.theme", "light"));
  await page.goto(base + "/demo/");
  await at(".watchlist-row").first().waitFor();
  assert.equal(await at("html").getAttribute("data-theme"), "light");
  const toolbar = at('meta[name="theme-color"]');
  assert.equal(await toolbar.getAttribute("content"), "#ffffff");
  if (local) {
    // The site supplies the initial choice only. An explicit System preference must survive reload.
    await page.goto(base + "/demo/#/settings?group=display");
    const system = page.getByRole("tab", { name: "System", exact: true });
    await system.click();
    await page.reload();
    await system.waitFor();
    assert.equal(await system.getAttribute("aria-selected"), "true");
    assert.equal(await toolbar.getAttribute("content"), "#000000");
    await page.goto(base + "/demo/#/");
    await at(".watchlist-row").first().waitFor();
  }
  for (const width of widths) {
    await page.setViewportSize({width,height:width < 768 ? 780 : 900});
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    assert.equal(overflow, false, "demo width " + width);
    if (width > 760 && width <= 1024) {
      const wrapped = await at(".sidebar .nav-link").evaluateAll(links => links
        .filter(link => [...link.childNodes].some(node => {
          if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) return false;
          const range = document.createRange();
          range.selectNodeContents(node);
          return range.getBoundingClientRect().height > 24;
        })).map(link => link.innerText));
      assert.deepEqual(wrapped, [], "wrapped navigation at " + width);
    }
  }
  await page.keyboard.press("Control+k");
  await at("#jump-choices").waitFor();
  await at('[role="dialog"] input').fill("NVDA");
  await at("#jump-choices a[href='#/stock/NVDA']").waitFor();
  await page.keyboard.press("Enter");
  await at(".stock-head").waitFor();
  await at(".sidebar .pref-row [role=tab]").first().click();
  await page.waitForURL(base + "/zh/demo/#/stock/NVDA");
  await at(".stock-head").waitFor();
  assert.equal(await at("html").getAttribute("lang"),"zh-CN");
  await at(".sidebar .pref-row button[aria-label]").last().click();
  assert.equal(await at("html").getAttribute("data-theme"),"dark");
  assert.equal(await toolbar.getAttribute("content"), "#000000");
  await at(".back-link").click();
  await at(".overview-page #status").waitFor();
  if (local) {
    const refresh = async () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    const banner=at("[data-review-pending]");
    assert.equal(await banner.count(),0);
    data.view.index.held={news:2,reports:1,since:data.view.index.asof-3600};
    data.view.index.asof+=1;
    await refresh();
    await banner.filter({hasText:"2 条新闻、1 份研判待复核"}).waitFor();
    assert.match(await banner.textContent(), /其余内容同步[\s\S]*行情同步[\s\S]*美东时间/);
    data.view.index.held.news=0;
    data.view.index.asof+=1;
    await refresh();
    await banner.filter({hasText:/^1 份研判待复核/}).waitFor();
    data.view.index.held={news:1,reports:0,since:data.view.index.held.since};
    data.view.index.asof+=1;
    await refresh();
    await banner.filter({hasText:/^1 条新闻待复核/}).waitFor();
    delete data.view.index.held;
    data.view.index.asof+=1;
    await refresh();
    await banner.waitFor({state:"detached"});
    data.view.index.review_pending = data.view.index.asof + 1;
    await refresh();
    await banner.waitFor();
    assert.match(await banner.textContent(), /待复核[\s\S]*行情暂停[\s\S]*行情同步[\s\S]*美东时间/);
    await banner.locator("summary").click();
    const times = banner.locator("dd");
    const verified = await times.first().innerText();
    assert.match(verified, /\d\d:\d\d/);
    assert.equal(await times.last().innerText(), "暂停");
    data.demo.asof += 1;
    data.demo.state = "paused";
    await refresh();
    await at("#status[data-state=paused]").waitFor();
    data.view.pulse.asof = Math.floor(Date.now() / 1000);
    data.view.pulse.ticks.NVDA.quote.price=432.17;
    await refresh();
    await at(".watchlist-row").filter({hasText:"NVDA"}).filter({hasText:"432.17"}).waitFor();
    assert.ok(await banner.isVisible());
    assert.equal(await times.first().innerText(), verified);
    const marketTime = await times.last().innerText();
    assert.match(marketTime, /\d\d:\d\d/);
    assert.notEqual(marketTime, verified);

    // With no pulse at startup, the first successful read must clear the warning.
    const pulse = data.view.pulse;
    data.view.pulse = null;
    await page.reload();
    await at(".banners").getByText(/行情同步暂时中断/).waitFor();
    await banner.locator("summary").click();
    assert.equal(await times.last().innerText(), "暂停");
    pulse.ticks.NVDA.quote.price = 382.46;
    data.view.pulse = pulse;
    await refresh();
    await times.last().filter({hasText:/\d\d:\d\d/}).waitFor();
    assert.ok(await at(".market-status .dot.live").isVisible());
    assert.match(await at(".watchlist-row").filter({hasText:"NVDA"}).innerText(), /382\.46/);
    assert.equal(await at(".banners").getByText(/行情同步暂时中断/).count(), 0);
    delete data.view.index.review_pending;
    data.view.index.asof += 3;
    await refresh();
    await banner.waitFor({state:"detached"});
    const publish = async () => {
      data.view.index.asof++;
      await refresh();
    };
    const home=data.view["zh-home"];
    const latest=home.watchlist.find(row=>row.symbol==="NVDA").advisory;
    latest.headline="模拟研判已经更新";
    await publish();
    await at(".watchlist-row").filter({hasText:latest.headline}).waitFor();
    await page.goto(base+"/zh/demo/#/news");
    const feed=at(".news-page .feed:not(.stale) .feed-item");
    await feed.first().waitFor();
    const rows=home.news_page.items;
    rows[0].summary_zh="已同步的最新报道";
    await publish();
    await feed.first().filter({hasText:rows[0].summary_zh}).waitFor();
    await feed.first().click();
    await at(".drawer").filter({hasText:"模拟业绩摘要"}).waitFor();
    const story=data.view["zh-stories-"+rows[0].id%128].find(row=>row.id===rows[0].id);
    story.content="这份公开报道的详情已更新";
    for (const row of rows.slice(0,2)) row.summary_zh+="（更新）";
    await publish();
    await at(".drawer").filter({hasText:story.content}).waitFor();
    await page.keyboard.press("Escape");
    const more=at(".news-page button").filter({hasText:"有 2 条新内容"});
    await more.waitFor();
    assert.ok(!(await feed.first().innerText()).includes("（更新）"));
    await more.click();
    await feed.first().filter({hasText:"（更新）"}).waitFor();
    await Promise.all([
      page.waitForResponse(response=>response.url().endsWith("/api/view/zh-home")), publish()
    ]);
    assert.equal(await at(".news-page button").filter({hasText:"点击刷新"}).count(),0);
    await feed.first().click();
    await at(".drawer").filter({hasText:story.content}).waitFor();
    const bucket="zh-stories-"+rows[0].id%128;
    data.view[bucket]=data.view[bucket].filter(row=>row.id!==rows[0].id);
    const removed=rows.shift();
    home.news_page.has_more=false;
    await publish();
    await at(".drawer").waitFor({state:"detached"});
    await feed.first().filter({hasText:rows[0].summary_zh}).waitFor();
    assert.equal(await feed.filter({hasText:removed.summary_zh}).count(),0);
    const withdrawn = route => route.fulfill({status:503, body:""});
    const withdraw = async () => {
      await page.route("**/api/view/*", withdrawn);
      await refresh();
      await at("main.empty [role=status]").waitFor();
    };
    // A verified edition restores the news route without a manual retry.
    await withdraw();
    assert.equal(await feed.count(), 0);
    await page.unroute("**/api/view/*", withdrawn);
    await refresh();
    await feed.first().filter({hasText:rows[0].summary_zh}).waitFor();

    // Withdraw the overview separately to check that visible positions and prices disappear.
    await page.goto(base + "/zh/demo/#/");
    await at(".watchlist-row").first().waitFor();
    await at(".portfolio-card .mini").first().waitFor();
    await withdraw();
    assert.equal(await at("html").getAttribute("data-theme"), "dark");
    assert.equal(await at(".watchlist-row").count(),0);
    assert.equal(await at(".portfolio-card .mini").count(),0);
    assert.equal(await at(".public-waiting .brand").getAttribute("href"), "/zh/");
    assert.deepEqual(await at(".public-waiting section a").evaluateAll(links => links.map(a => a.getAttribute("href"))),
      ["/zh/demo/guide/", "/zh/plan/", "/zh/download/"]);
  }
  reads(requests);
  if (local) {
    // The tutorial does not need the feeds, so it opens while they are down.
    await at(".public-waiting a.btn").click();
    await page.waitForURL(base + "/zh/demo/guide/");
    await at('[data-guided="1"]').waitFor();
  }
  await page.close();
  if (local) await checkStockRecovery(browser,base);
}

// A direct stock link opened during an outage should resume on that stock,
// even with the paper account offline. Only the catalog needs polling meanwhile.
async function checkStockRecovery(browser,base) {
  const page=await browser.newPage({viewport:{width:390,height:844}});
  await page.clock.install();
  await fixtures(page);
  const attempts=[];
  const down=route=>{
    attempts.push(new URL(route.request().url()).pathname);
    return route.fulfill({status:503,body:""});
  };
  await page.route("**/api/**",down);
  const url=base+"/zh/demo/#/stock/TSLA";
  await page.goto(url);
  await page.locator("main.empty [role=status]").waitFor();
  await page.waitForLoadState("networkidle");
  assert.deepEqual(attempts.sort(),["/api/demo","/api/view/index","/api/view/pulse","/api/view/zh-defaults"]);
  attempts.length=0;
  await Promise.all([
    page.waitForResponse(r=>r.url().endsWith("/api/view/index")),
    page.clock.fastForward(30001)
  ]);
  await page.waitForLoadState("networkidle");
  assert.deepEqual(attempts,["/api/view/index"]);
  await page.unroute("**/api/**",down);
  await page.route("**/api/demo",route=>route.fulfill({body:"null",contentType:"application/json"}));
  await page.clock.fastForward(30001);
  await page.locator(".stock-head").filter({hasText:"TSLA"}).waitFor();
  assert.equal(page.url(),url);
  assert.equal(await page.locator("main.empty").count(),0);
  await page.close();
}
