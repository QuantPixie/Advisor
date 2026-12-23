// The three sentences at the head of a plan, the order of its parts, and a word explained at a tap. All data is synthetic.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const pageHtml = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><main style="padding:12px;max-width:900px;margin:auto"><div id="mount"></div></main>
<script type="module">import {html,render} from "/static/js/lib.js";
import {PlanCard} from "/static/js/plan.js";import {Meta,Term} from "/static/js/ui.js";
window.show = (plan) => { render(null, document.querySelector("#mount"));
  render(html\`<\${Meta.Provider} value=\${{}}><\${PlanCard} symbol="NVDA" working=\${[]} plan=\${plan}/>
    <p id="words"><\${Term} name="conviction" chip>Conviction<//> <\${Term} name="cap">Cap<//></p><button id="other">Other</button><//>\`, document.querySelector("#mount")); };
window.ready = true;</script>`;

const step = (id, kind, price, more = {}) => ({ id, kind, price, status: "waiting", basis: "touch", why: "", after: [], until: [], how: {}, ...more });
const stop = (action, projected) => step("s1", "stop", 90, { basis: "close", action, ...action, projected_stock_only: projected });
// What the service works out for the head of the plan. Losses are from the cost and from the price now.
const loss = (dollars) => dollars == null ? null : { loss: dollars, loss_pct_of_equity: dollars / 100 };
const brief = (stopAt, watching = [{ id: "s1", kind: "stop", price: 90, basis: "close" }]) => ({ brief: { watching,
  stop: stopAt && { price: 90, basis: "close", shares: 10, held: 10, from_cost: loss(-200), from_now: loss(-100), protected_to: null, ...stopAt } } });
const outcome = (key, label, more = {}) => ({ key, ref: "e1." + key, label, probability: 50, acts: [], lines: [], drops: [], open: true, ...more });
const event = { id: "e1", what: "季度财报", question: "收入高于指引吗？", awaited: true, due: "2027-01-20T21:00:00Z", after: [],
  outcomes: [outcome("a", "高于指引"), outcome("b", "低于指引", { acts: [step("x1", "sell", null, { sell_pct: 50 })] })] };
const base = { advisory_id: 13, written_at: "2027-01-01T15:00:00Z", price: 100, holding: "held", short_shares: 0, summary: "计划说明", budget: { equity: 10000, multiplier: 1 },
  entries: [], targets: [], sells: [], stop: null, invalidation: null, notes: [], checkpoints: [], versions: [{ advisory_id: 13, moved: [] }], graph: { events: [event], previews: {} } };
// A price at which the plan asks the reader: they are told of it, and what they choose may have shares sold.
const asked = (more) => ({ graph: { events: [{ ...event, due: null, asks: true, evidence_review: true, status: "waiting", recurring: "每日核对正式收盘价，不高于 90 美元时提醒你决定（持股期间）", ...more }], previews: {} } });
const flat = { holding: "flat", entries: [step("b1", "buy", 95, { weight_pct: 100, shares: 10 })] };
const level = { id: "s1", price: 90, basis: "touch", why: "", crossed: false };

// [name, what differs from the plan above, what each sentence says in Chinese and in English]
const cases = [
  ["held", { stop: stop({ shares: 10, held: 10 }), ...brief({}) },
    /现在不用动/, /季度财报（.*）。同时盯着 1 个价位/,
    /收盘跌破 90\.00，按买入成本算，约亏 200 美元，占账户净值的 2\.00%。从现价跌到止损，约亏 100 美元，占账户净值的 1\.00%。跳空低开时可能亏得更多/,
    /Nothing to do now/, /cost.*\$200.*2\.00%.*today’s price.*\$100.*1\.00%.*gap/i],
  ["part under puts", { stop: stop({ shares: 4, held: 10 }), ...brief({ shares: 4, from_cost: loss(-80), from_now: loss(-40) }) },
    /现在不用动/, /季度财报/, /约亏 80 美元.*约亏 40 美元.*只算止损会卖的 4 股，你共持有 10 股/, /Nothing/, /\$80.*4.*10/],
  // A spread protects every share down to 80: that is the price waited for, and where the loss is counted to.
  ["under a spread", { graph: { events: [], previews: {} }, stop: { ...stop({ shares: 0, held: 10 }), covered: { left_out: 0, down_to: 80, below: 0, shares: 10, strike: 95 } },
    ...brief({ price: 80, protected_to: 80, from_cost: loss(-300), from_now: loss(-200) }, [{ id: "s1", kind: "stop", price: 80, basis: "touch" }]) },
    /现在不用动/, /^跌破 80\.00。$/, /看跌期权保护到 80\.00，跌破那里止损才生效。收盘跌破 80\.00，按买入成本算，约亏 300 美元(?!.*90\.00).*从现价跌到止损，约亏 200 美元.*没有计入期权本身的盈亏/,
    /Nothing/, /80\.00.*\$300.*\$200.*not included/],
  // An option order stands for the tranche at 95, so its price is not waited for, whoever works it out.
  ["tranche in options", { graph: { events: [], previews: {} }, entries: [step("b1", "buy", 95, { weight_pct: 100, shares: 10, in_options: { state: "held", use: "cash_secured_put", expiry: "2027-02-19" } })], ...brief(null, []) },
    /现在不用动/, /没有在等的事件，也没有盯着的价位/, /没有止损/, /Nothing/, /no stop/i],
  ["tranche in options, older data", { graph: { events: [], previews: {} }, entries: [step("b1", "buy", 95, { weight_pct: 100, shares: 10, in_options: { state: "held", use: "cash_secured_put", expiry: "2027-02-19" } })] },
    /现在不用动/, /没有在等的事件，也没有盯着的价位/, /没有止损/, /Nothing/, /no stop/i],
  ["gain at the stop", { stop: stop({ shares: 10, held: 10 }), ...brief({ from_cost: loss(50) }) },
    /现在不用动/, /季度财报/, /按买入成本算，仍约赚 50 美元。从现价跌到止损，约亏 100 美元.*成交价会更低/, /Nothing/, /gain of about \$50.*\$100/],
  ["equity unread", { stop: stop({ shares: 10, held: 10 }), ...brief({ from_cost: { loss: -200, loss_pct_of_equity: null }, from_now: null }) },
    /现在不用动/, /季度财报/, /约亏 200 美元（没读到账户净值，算不出占比）/, /Nothing/, /\$200/],
  ["cost unread", { stop: stop({ shares: 10, held: 10 }), ...brief({ from_cost: null }) },
    /现在不用动/, /季度财报/, /缺少买入成本，算不出相对成本的盈亏。从现价跌到止损，约亏 100 美元/, /Nothing/, /cost is missing.*\$100/],
  ["no stop", {}, /现在不用动/, /季度财报（/, /这份计划没有止损/, /Nothing/, /no stop/i],
  ["not held", { ...flat, invalidation: { ...level, projected: { shares: 10, loss: -50, loss_pct_of_equity: -0.5 } } },
    /现在不用动/, /季度财报/, /你还没有持仓。如果按计划价位买齐，之后跌破 90\.00，约亏 50 美元.*0\.50%/, /Nothing/, /\$50.*0\.50%/],
  // As an older service answers: without the projection.
  ["not held, older data", { ...flat, invalidation: level }, /现在不用动/, /季度财报/, /你还没有持仓。止损线是跌破 90\.00，缺少/, /Nothing/, /./],
  ["not held, no stop", flat, /现在不用动/, /季度财报/, /你还没有持仓。这份计划没有止损/, /Nothing/, /no stop/i],
  ["holding unknown", { holding: "unknown", stop: stop({ shares: 0, held: 0, loss: null, loss_pct_of_equity: null }) },
    /现在不用动/, /季度财报/, /没有你的持仓数据，算不出会亏多少美元/, /Nothing/, /./],
  ["price only", { graph: { events: [], previews: {} }, targets: [step("t1", "target", 104, { sell_pct: 50 }), step("t2", "target", 130, { sell_pct: 50 })] },
    /现在不用动/, /涨到 104\.00。这是最近的一个价位，一共盯着 2 个/, /没有止损/, /Nothing/, /no stop/i],
  ["nothing ahead", { price: null, graph: { events: [], previews: {} } }, /现在不用动/, /没有在等的事件，也没有盯着的价位/, /没有止损/, /Nothing/, /no stop/i],
  ["asked at a price", { ...asked({}), stop: stop({ shares: 10, held: 10 }), ...brief({}) },
    /现在不用动/, /^季度财报（到价提醒你）。同时盯着 1 个价位。$/, /约亏 200 美元/, /Nothing/, /\$200/],
  ["asked at a price once held", { ...flat, ...asked({ observation: { at: "2027-01-01T15:00:00Z", detail: "当前没有持股，买入后开始核对。" } }) },
    /现在不用动/, /^季度财报（买入后开始核对）。/, /你还没有持仓/, /Nothing/, /no stop/i],
  ["price came", asked({ status: "due", verdict: { answer: "", by: "指标", reasoning: "正式收盘价 89.50 美元。" } }),
    /有 1 件事等你处理。[\s\S]*待决定 · 季度财报/, /没有在等的事件/, /没有止损/, /1 thing/, /no stop/i],
  ["sale decided, not sent", asked({ awaited: false, status: "done", answered_at: "2027-01-02T15:00:00Z", verdict: { answer: "a", by: "你", reasoning: "" },
    outcomes: [outcome("a", "全部卖出", { happened: true, sells: true, exit: { shares: 10, limit_price: 89.4, basis: [], warnings: [] } }), outcome("b", "继续持有", { open: false })] }),
    /有 1 件事等你处理。[\s\S]*待下单 · 按你的决定卖出 · 季度财报/, /没有在等的事件/, /没有止损/, /1 thing/, /no stop/i],
  ["due", { stop: stop({ shares: 10, held: 10, loss: -200, loss_pct_of_equity: -2 }), ...brief({}), targets: [step("t1", "target", 99, { sell_pct: 50, shares: 5, status: "due" })] },
    /有 1 件事等你处理。[\s\S]*到价了 · 卖出持仓的 50%/, /季度财报/, /约亏/, /1 thing/, /\$200/],
];
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const types = { js: "text/javascript", css: "text/css", json: "application/json", woff2: "font/woff2" };
  for (const [width, height, lang, theme] of [[390, 844, "zh", "dark"], [390, 844, "en", "light"], [1440, 900, "zh", "light"], [1440, 900, "en", "dark"]]) {
    const page = await browser.newPage({ viewport: { width, height }, colorScheme: theme, reducedMotion: "reduce" });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/") return route.fulfill({ contentType: "text/html", body: pageHtml.replace("<!doctype html>", `<!doctype html><html lang="${lang}" data-theme="${theme}">`) });
      if (path === "/api/session") return route.fulfill({ json: { language: lang } });
      if (path.startsWith("/static/")) return route.fulfill({ body: await readFile(new URL(path.slice(8), web)), contentType: types[path.split(".").at(-1)] });
      return route.fulfill({ json: {} });
    });
    await page.goto("http://demo.invalid/");
    await page.waitForFunction(() => window.ready);
    const said = page.locator(".plan-brief dd");
    for (const [name, change, act, wait, loss, english, lost] of cases) {
      await page.evaluate((plan) => window.show(plan), { ...base, ...change });
      await said.last().waitFor();
      const [price, ...lines] = await said.allInnerTexts();
      const where = `${name} ${lang} ${width}`;
      assert.match(price, change.price === null ? (lang === "zh" ? /暂无报价/ : /No quote/i) : /100\.00/, where);
      if (lang === "zh") [act, wait, loss].forEach((expected, at) => assert.match(lines[at], expected, where));
      else {
        assert.match(lines[0], english, where);
        assert.match(lines[2], lost, where);
        // Only what was written for the plan (an event's name) may stay in Chinese.
        assert.doesNotMatch(lines.join(" ").replaceAll("季度财报", ""), /[\u4e00-\u9fff]/, where);
      }
      assert.equal(await page.locator("details .plan-brief, [hidden] .plan-brief").count(), 0, where);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, where + ": wider than the screen");
    }
    // What waits for the reader is one press away in the graph.
    await page.locator(".plan-brief-asks button").click();
    await page.locator('.pg [aria-pressed="true"]').waitFor();
    if (lang === "zh") {
      // The outcome they did not choose could still have come: it says that it was not chosen.
      const decided = cases.find(([name]) => name === "sale decided, not sent")[1];
      await page.evaluate((plan) => window.show(plan), { ...base, ...decided });
      assert.match(await page.locator(".pg-option.shut").innerText(), /继续持有[\s\S]*没有选这个/);
      await page.evaluate((plan) => window.show(plan), { ...base, ...asked({ awaited: false, ended: true, outcomes: event.outcomes.map((row) => ({ ...row, open: false })) }) });
      assert.deepEqual(await page.locator(".pg-option.shut .pg-call").allInnerTexts(), ["不再询问", "不再询问"]);
    }
    // The graph comes before the sizing.
    await page.evaluate((plan) => window.show(plan), { ...base, ...flat });
    assert.ok(await page.evaluate(() => document.querySelector(".pg").compareDocumentPosition(document.querySelector(".plan-multiplier")) & 4));

    // A word: opened by a tap or the keyboard, closed by Escape or by a press elsewhere, which still counts.
    const words = page.locator("#words .term-word"), note = page.locator(".term-note");
    assert.equal(await words.first().getAttribute("aria-expanded"), "false");
    // Measured on the page and not in the window, which a click may scroll.
    const place = () => page.locator("#other").evaluate((node) => node.getBoundingClientRect().top + scrollY);
    const below = await place();
    await words.first().click();
    await note.waitFor();
    assert.equal(await words.first().getAttribute("aria-expanded"), "true");
    assert.equal(await words.first().getAttribute("aria-controls"), await note.getAttribute("id"));
    assert.ok(await place() > below, "the explanation makes room and covers nothing");
    await page.keyboard.press("Escape");
    await note.waitFor({ state: "detached" });
    assert.ok(await words.first().evaluate((node) => node === document.activeElement));
    await page.keyboard.press("Enter");
    await note.waitFor();
    await words.last().click();  // another word: the first closes, this one opens
    await page.waitForFunction(() => document.querySelectorAll(".term-note").length === 1);
    assert.equal(await words.last().getAttribute("aria-expanded"), "true");
    await page.evaluate(() => document.querySelector("#other").addEventListener("click", () => { window.pressed = true; }));
    await page.locator("#other").click();
    await note.waitFor({ state: "detached" });
    assert.ok(await page.evaluate(() => window.pressed));
    assert.deepEqual(errors, []);
    await page.close();
    console.log("OK", width, lang, theme);
  }
} finally {
  await browser.close();
}
