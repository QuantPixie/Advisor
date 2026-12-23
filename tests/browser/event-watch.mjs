// Chromium smoke test with a fixture API. No connection to a broker, SEC or a dashboard.
import assert from "node:assert/strict";
import { readFile, mkdir } from "node:fs/promises";
import { resolve } from "node:path";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const web = new URL("../../advisor/web/", import.meta.url);
const input = { form: "10-K", period: "2026-10-25", due: "2026-12-10" };
const outcomes = [
  { key: "a", label: "销售增长", evidence: "本年销售高于去年" },
  { key: "b", label: "销售下滑", then: "本年销售低于去年" },
  { key: "c", label: "仍未提交", then: "截至截止日仍未提交年度报告" },
];
const event = { id: "c1", what: "年度销售披露", question: "公司全年销售如何变化？", awaited: true, outcomes, source: { kind: "sec_filing", ...input } };
const checks = { items: [{ id: "up", ask: "销售是否增长？", where: ["收入", "营业报告"], absent: "unknown" },
  { id: "down", ask: "销售是否下降？", new_only:true, where: ["收入"], absent: "no" }],
  table: [{ when: { up: "yes" }, outcome:"a" }, { when: { down: "yes" }, outcome: "b" }, ], beyond:[{outcome:"c",why:"已提交的原文不能证明仍未提交。"}], else:"unknown" };
const inconclusive = { outcome:"unknown", in_sample:true, fallback_reason:"Earlier baseline unavailable.", per_item:[{id:"up",answer:"unknown",by:"jev",passage:"Prior-year sales unavailable."}], abstained_why:"上期原文未列比较基数" };
const reference = { doc_id:"0001045810-25-000013", url:"https://www.sec.gov/Archives/edgar/data/1045810/000104581025000013/x.htm" };
const current = {
  c2: { form: "8-K", period: "", due: "2026-12-20" },
  c4: { form: "SEC-LR", period: "", due: "2026-12-23" },
  c5: { form: "", period: "", due: "2026-12-23" },
};
const litigation = { doc_id: "LR-26711", url: "https://www.sec.gov/enforcement-litigation/litigation-releases/lr-26711" };
const sampleHeadline = "NVIDIA Receives Export License Approval for Its Next Accelerators";
const earlierHeadline = "NVIDIA to Announce Export License Approval Timing on Friday";
const plan = { advisory_id: 13, budget: {}, entries: [], targets: [], notes: [], checkpoints: [], versions: [],
  graph: { events: [event, { ...event, id: "c2", what: "公司处罚披露" },
    { ...event, id: "c3", what: "慢指标", advisory: true },
    { ...event, id: "c4", what: "SEC 民事起诉" }, { ...event, id: "c5", what: "出口许可撤销" },
    { ...event, id: "legacy", what: "旧格式事件", outcomes: [{ key: "yes", label: "是", then: "执行" }, { key: "no", label: "否", then: "等待" }] }]
    .map((e) => ({ ...e, after: [], outcomes: e.outcomes.map((o) => ({ ...o, ref: e.id + "." + o.key, acts: [], lines: [], drops: [], open: true })) })) } };
const pageHtml = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles.css"><main style="padding:12px;max-width:850px;margin:auto"><div id="mount"></div></main>
<script type="module">import {html,render} from "/static/js/lib.js";import {EventWatchCard} from "/static/js/event-watch.js";
import {PlanCard} from "/static/js/plan.js";import {Meta,Toasts} from "/static/js/ui.js";const meta = { source_judges: { jev: "Jev 决策模型" } };
render(html\`<\${Meta.Provider} value=\${meta}><\${PlanCard} symbol="NVDA" working=\${[]} plan=\${${JSON.stringify(plan)}}/><\${EventWatchCard} symbol="NVDA" plan=\${${JSON.stringify(plan)}}/><\${Toasts} /><//>\`,document.querySelector("#mount"));</script>`;
const base = "/api/stocks/NVDA/event-watch";
const disabledReason = "请在设置中开启事件狙击、SEC 数据和所选的判读模型。";
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  for (const width of [1280, 390]) {
    const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 }, colorScheme: width === 390 ? "dark" : "light" });
    const calls = [], errors = [];
    let polls = 0, wait = false;
    const currentCalls = [], headlineCalls = [];
    let rows = [], partOpen = true, blocked = disabledReason;
    const snapOutcomes = outcomes.map((o) => ({ key: o.key, label: o.label, criteria: o.evidence || o.then }));
    let rehearsal = { ...inconclusive, source_gate: { eligible:false, reason:"Other contemporaneous SEC filings need review: 8-K (items: 4.02)", routine:[] } };
    const terms = { source: "sec_filing", judge: "jev", spec: { cik: 1045810, ...input }, what: event.what, question: event.question,
      expires_at: "2026-12-10T21:00:00Z", sessions: "regular", fresh_seconds: 180 };
    const branches = snapOutcomes.map((o,i) => ({ ...o, shares_now: [2, 10, null][i], notional: [240, 1000, null][i],
      summary: ["买入 2 股，限价 $120.00", "卖出可卖持仓的 25%，限价 $100.00", null][i] }));
    page.on("pageerror", (err) => errors.push(err.message));
    await page.route("**/*", async (r) => {
      const req = r.request(), url = new URL(req.url()), path = url.pathname;
      assert.equal(url.host, "demo.invalid");
      if (path === "/") return r.fulfill({ contentType: "text/html", body: pageHtml.replace("<!doctype html>", `<!doctype html><html data-theme="${width === 390 ? "dark" : "light"}">`) });
      if (path === "/api/session") return r.fulfill({ json: { language: "zh" } });
      if (path.startsWith("/api/work/")) return r.fulfill({ json: {} });
      if (path.startsWith("/static/")) return r.fulfill({ body: await readFile(new URL(path.slice(8), web)),
        contentType: ({ js: "text/javascript", css: "text/css", woff2: "font/woff2", json: "application/json" })[path.split(".").pop()] });
      if (path === base && req.method() === "GET") return r.fulfill({ json: { watches: rows, cik: 1045810, blocked_reason: blocked } });
      if (path === base + "/draft") {
        const id = url.searchParams.get("event_id");
        assert.equal(url.searchParams.get("advisory_id"), "13");
        return r.fulfill({ json: {
          source: id === "c1" ? "sec_filing" : "sec_event", spec: current[id] || input, days: 1, fresh_seconds: 180, extended: false, wait_seconds: 90,
          wire_ready: id === "c4", headline_ready: id === "c4", names: ["NVIDIA"],
          notes: [], orders: { a: { side: "buy", shares: 2, limit_price: width === 390 && id === "c1" ? null : 120 },
            b: { side: "sell", sell_pct: 25, limit_price: 100 } },
        } });
      }
      if (path === base + "/checks/job1") {
        assert.equal(req.method(), "GET");
        if (++polls === 1) return r.abort("connectionreset");
        return r.fulfill({json:{checks_id:"sheet-ticket",checks,rehearsal,reference}});
      }
      const body = req.postDataJSON();
      if (body?.source === "rtpr_wire") {
        // A headline needs names the reader signs, and no filer number. The sample goes to the rehearsal only.
        assert.equal(body.event_id, "c4");
        assert.deepEqual(body.spec, { form: "RTPR", period: "", due: current.c4.due, names: ["NVIDIA", "Nvidia Corp"] });
        headlineCalls.push([path, body.sample ?? null]);
        if (path === base + "/checks") {
          return r.fulfill({ json: { checks_id: "headline", checks: { ...checks, items: checks.items.map((i) => ({ ...i, new_only: false })) },
            reference: { source: "rtpr_wire", doc_id: "typed", headline: sampleHeadline, sample: "typed" },
            rehearsal: { outcome: "a", per_item: [], additional: [{ reference: { source: "rtpr_wire", doc_id: "rtpr:1", headline: earlierHeadline, sample: "stock" },
              rehearsal: { outcome: "unknown", abstained_why: "规则未放行：标题属于预告、日程或疑问句" } }] } } });
        }
        assert.equal(path, base + "/confirmation");
        assert.equal(body.checks_id, "headline");
        return r.fulfill({ json: { paper: true, account: "1234", confirmation: "headline-only", orders: branches,
          cautions: ["判定仅依据一条标题，没有正文可核对。标题未写明的条件视为无法判定。"],
          watch: { ...terms, source: "rtpr_wire", spec: { ...body.spec, symbol: "NVDA" } } } });
      }
      if (body?.source === "sec_event") {
        assert.ok(["c2", "c4"].includes(body.event_id));
        const wanted = current[body.event_id];
        assert.deepEqual(body.spec, body.event_id === "c2" ? wanted : { ...wanted, form: body.spec.form });
        assert.ok(["8-K", "SEC-LR", "8-K+SEC-LR", "RTPR+8-K"].includes(body.spec.form));
        const liveChecks = { ...checks, items: checks.items.map((i) => ({ ...i, new_only: false })) };
        const liveReference = body.spec.form === "SEC-LR" ? litigation : reference;
        const liveRehearsal = { outcome: "unknown", per_item: [],
          additional: body.spec.form === "8-K+SEC-LR" ? [
            { reference: litigation, rehearsal: { outcome: "unknown" } },
            { reference: { doc_id: "LR-26712", url: litigation.url }, rehearsal: { outcome: "unknown" } },
          ] : [] };
        currentCalls.push([path, body.spec.form]);
        if (path === base + "/checks") {
          return r.fulfill({ json: { checks_id: body.spec.form, checks: liveChecks, reference: liveReference, rehearsal: liveRehearsal } });
        }
        assert.equal(path, base + "/confirmation");
        assert.equal(body.checks_id, body.spec.form);
        return r.fulfill({ json: { paper: true, account: "1234", confirmation: "current-only", orders: branches,
          watch: { ...terms, source: "sec_event", spec: { ...body.spec, cik: 1045810, issuer: "NVIDIA CORP" } } } });
      }
      calls.push(path);
      if (path === base + "/checks") {
        assert.deepEqual(body, {advisory_id:13,event_id:"c1",source:"sec_filing",spec:input});
        assert.equal(url.searchParams.get("background"), "true");
        return r.fulfill({status:202,json:{job_id:"job1",status:"running"}});
      }
      if (path === base + "/confirmation") {
        assert.deepEqual(body, { advisory_id: 13, event_id: "c1", source: "sec_filing", spec: input, replace_conflicts:true, checks_id: "sheet-ticket",
          days: 1, fresh_seconds: 180, extended: false, wait_review: wait, orders: { a: { side: "buy", type: "limit", shares: 2, limit_price: 120 },
            b: { side: "sell", type: "limit", sell_pct: 25, limit_price: 100 }, c: null } });
        return r.fulfill({ json: { paper: true, account: "1234", confirmation: "filing-only", watch: { ...terms, wait_review: wait }, checks, rehearsal, orders: branches, replaces:[{id:47,symbol:"NVDA",condition:"先前授权",summary:"旧单"}], cautions: ["只在已授权的时段提交。"] } });
      }
      if (path === base + "/authorise") {
        assert.deepEqual(body, { confirmed: true, confirmation: "filing-only" });
        rows = [{ ...terms, wait_review: wait, id: 9, advisory_id: 13, event_id: "c1", paper: true, status: "armed", checks, outcomes: snapOutcomes,
          orders: branches.slice(0,2).map((o,i) => ({ id: i+41, branch: o.key, summary: o.summary, status: "armed", correction_available: false })) }];
        return r.fulfill({ json: { watches: rows } });
      }
      if (path === base + "/orders/41/correction/confirmation") {
        if (partOpen) return r.fulfill({ status: 409, json: { detail: "首单部分成交，仍在挂单。请先撤单。" } });
        return r.fulfill({ json: { confirmation: "correct-only", paper: true, account: "1234", summary: "卖出 1 股，限价 $119.00",
          correction: { first_side: "buy", filled: 1, shares: 1 } } });
      }
      assert.equal(path, base + "/orders/41/correction");
      assert.deepEqual(body, { confirmed: true, confirmation: "correct-only" }); return r.fulfill({ json: { status: "accepted" } });
    });
    page.setDefaultTimeout(4500);
    const refresh = () => page.evaluate(() => window.dispatchEvent(new CustomEvent("qp:plan", { detail: { symbol: "NVDA" } })));
    const snap = async (state) => {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (!process.env.SCREENSHOTS) return;
      await mkdir(process.env.SCREENSHOTS, { recursive: true });
      await page.screenshot({ path: resolve(process.env.SCREENSHOTS, `sec-${width}-${state}.png`) });
    };
    const button = (s) => page.getByRole("button", { name: s, exact: true });
    await page.goto("http://demo.invalid/");
    const cardToggle = page.getByRole("button", { name: /事件狙击/ });
    assert.equal(await cardToggle.getAttribute("aria-expanded"), "false");
    await cardToggle.click();
    const selector = page.getByLabel("计划事件");
    assert.equal(await selector.locator("option").count(), 5);
    await page.getByRole("button", { name: /事件：年度销售披露/ }).click();
    await button("起草事件狙击订单").click();
    await page.getByText(disabledReason, { exact: false }).waitFor();
    await page.getByText("订单草稿", { exact: true }).waitFor();
    assert.ok(await button("核对事件狙击").isDisabled());
    assert.equal(await page.getByLabel("公告类型").count(), 0);
    assert.deepEqual(calls, []);
    blocked = ""; await refresh();
    const dialog = page.getByRole("dialog");
    if (width === 390) {
      await page.getByText("草稿缺少可确认的限价或数量。可以编辑；在补齐之前不会进入预授权核对。", { exact: true }).waitFor();
      await button("编辑草稿").click();
      assert.equal(await page.getByLabel("最高买价（美元）").inputValue(), "");
      assert.ok(await button("核对事件狙击").isDisabled());
      await page.getByLabel("最高买价（美元）").scrollIntoViewIfNeeded();
      await snap("missing-max");
      await page.getByLabel("最高买价（美元）").fill("120");
      await button("核对事件狙击").click();
    }
    await dialog.getByText("确认时同时撤销以下冲突预授权").waitFor();
    await dialog.getByText("Jev 决策模型", { exact: true }).waitFor();
    assert.ok((await dialog.innerText()).includes("#47"));
    assert.ok(!calls.includes(base+"/authorise"));
    await dialog.getByRole("button",{name:"返回修改"}).click();
    assert.equal(await page.getByLabel("公告类型").inputValue(), "10-K");
    assert.equal(await page.getByLabel("报告期截止日").inputValue(), input.period);
    assert.equal(await page.getByLabel("监测截止日（美东）").inputValue(), input.due);
    assert.equal(await page.getByLabel("最多买入股数").inputValue(), "2");
    await page.getByLabel("最多买入股数").fill("3");
    await page.getByLabel("最多买入股数").fill("2");
    const noDocument = page.getByRole("group",{name:"仍未提交"});
    assert.equal(await noDocument.getByLabel("执行方式").inputValue(), "");
    assert.equal(await noDocument.getByLabel("执行方式").isDisabled(), true);
    await noDocument.getByText("已提交的原文不能证明仍未提交。").waitFor();
    await page.getByText("查看核对清单和演练", { exact: true }).click();
    await page.getByText("只看相对上一期新增的文字", {exact:true}).waitFor();
    await page.getByText("同一份文件内演练", {exact:true}).waitFor();
    await page.getByText("Earlier baseline unavailable.").waitFor();
    await page.getByText("判读模型未能确定：销售是否增长？").waitFor();
    await page.getByText("到期仍未触发时，该事件恢复计划原有的判定方式。").waitFor();
    await page.getByText("其他同期文件须一并审阅，不能据此触发。").waitFor();
    await page.getByText(/Other contemporaneous SEC filings/).waitFor();
    await page.getByText("查看演练逐项回答").click(); await page.getByText("Prior-year sales unavailable.").waitFor();
    await page.getByLabel("公告类型").selectOption("10-Q"); assert.equal(await page.getByText("上期原文未列比较基数").count(), 0);
    assert.equal(await button("核对事件狙击").isDisabled(), true);
    rehearsal = width === 390 ? { ...rehearsal, outcome:"a", abstained_why:"", in_sample:false, baseline_doc_id:"0001045810-24-000013" } : { ...rehearsal, source_gate:{eligible:true,reason:"",routine:["8-K 0001045810-26-000012 (items: 2.02, 9.01)"]} };
    await page.getByLabel("公告类型").selectOption("10-K"); await button("生成核对清单").click();
    await button("核对事件狙击").click();
    await dialog.waitFor(); await dialog.getByText("无法凭所选公告判定的走向").waitFor();
    await dialog.getByText("已提交的原文不能证明仍未提交。", {exact:false}).waitFor();
    for (const branch of branches) {
      assert.ok((await dialog.innerText()).includes(branch.label)); assert.ok((await dialog.innerText()).includes(branch.criteria));
      assert.ok((await dialog.innerText()).includes(branch.summary || "不下单"));
    }
    if (width === 390) {
      await dialog.getByText("演练走向：销售增长").waitFor();
      assert.equal(await dialog.getByText("同一份文件内演练").count(), 0);
      await dialog.getByText("对照文件：0001045810-24-000013").waitFor();
      await dialog.getByText("其他同期文件须一并审阅，不能据此触发。").waitFor();
    } else {
      await dialog.getByText("演练未能判定走向").waitFor(); await dialog.getByText("上期原文未列比较基数").waitFor();
      await dialog.getByText("不阻止触发的同期文件").click(); await dialog.getByText(/items: 2.02, 9.01/).waitFor();
    }
    await dialog.getByText("只在已授权的时段提交。").waitFor(); await snap("authorize");
    assert.deepEqual(calls, [base+"/checks",base+"/confirmation", base+"/checks", base + "/confirmation"]);
    await dialog.getByRole("button", { name: "返回修改" }).click();
    // Signing for both readings: the choice says what waiting costs, and the dialog repeats what was chosen.
    assert.equal(await page.getByLabel("何时提交").inputValue(), "first");
    await page.getByLabel("何时提交").selectOption("agreed"); wait = true;
    await page.getByText(/最多多等约 90 秒/).waitFor();
    await page.getByLabel("何时提交").scrollIntoViewIfNeeded(); await snap("wait-review");
    await button("核对事件狙击").click();
    await dialog.getByText("初判和复核一致后", { exact: true }).waitFor();
    await dialog.getByText(/初判和独立复核一致才提交/).waitFor();
    await button("确认事件狙击").click();
    await page.getByText("等待公告", { exact: true }).waitFor();
    Object.assign(rows[0], { status: "decided", disagreement: true,
      doc_id: "0001045810-26-000013", url: "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000013/nvda-10k.htm",
      fast: { outcome: "a", evidence: [{ id: "up", answer:"yes", by:"jev", quote: "Sales increased.", quotes:["Sales increased.","Foreign sales increased by 10%."] },{id:"down",answer:"no",by:"baseline",quote:"",baseline_doc_id:"0001045810-25-000013"}] },
      review: { outcome: "b", reason: "全年销售下降", evidence: [{outcome:"b", quote:"Annual sales declined."}] } });
    await refresh(); await page.getByText("目前没有可纠偏的成交，建议暂缓追加操作。").waitFor();
    assert.equal(await button("预览纠偏单").count(), 0);
    await page.getByText("Annual sales declined.").waitFor();
    await page.getByText("Sales increased.").waitFor(); await page.getByText("其余 1 段原文").click(); await page.getByText("Foreign sales increased by 10%.").waitFor();
    assert.equal(await page.getByRole("link", { name: /SEC 公告/ }).getAttribute("href"), rows[0].url);
    const record = page.locator("article.event-watch-record"); await record.getByText("查看预授权和订单记录").click();
    assert.match(await record.innerText(), /销售是否下降？ · 否 · 与上一期逐句相同/);
    for (const branch of branches) await record.getByText(branch.criteria).waitFor();
    rows[0].orders[0].correction_available = true;
    rows[0].orders[0].assessment = {ready:false, reason:"原单尚未结束，暂缓纠偏。"};
    await refresh(); await record.getByText("原单尚未结束，暂缓纠偏。").waitFor();
    assert.equal(await button("预览纠偏单").count(), 0);
    rows[0].orders[0].assessment = {ready:true, held:31, sellable:21, filled:1, shares:1,
      summary:"限价卖出 1 股", checked_at:new Date().toISOString()};
    await refresh(); await record.getByText(/首单实成 1 股 · 持仓 31 股 · 可卖 21 股/).waitFor();
    await snap("assessed"); await button("预览纠偏单").click();
    await page.getByRole("alert").getByText("首单部分成交，仍在挂单。请先撤单。").waitFor();
    assert.equal(await dialog.count(), 0);
    partOpen = false; await button("预览纠偏单").click(); await dialog.waitFor(); await snap("correction");
    assert.match(await dialog.innerText(), /首单实际成交 1 股/);
    assert.equal(calls.filter((p) => p.endsWith("/correction")).length, 0);
    await dialog.getByRole("button", { name: "确认提交纠偏单" }).click();
    await page.getByText("纠偏单回执", { exact: true }).waitFor();
    assert.match(await page.locator(".toasts").innerText(), /已接受/);
    assert.equal(calls.filter((p) => p.endsWith("/correction")).length, 1);
    await page.getByText("纠偏单回执", { exact: true }).click();
    const saved = page.getByText("事件狙击已生效", { exact: true });
    if (await saved.isVisible()) await saved.click();
    assert.ok(polls >= 3);
    await selector.selectOption("c5");
    await page.getByText("当前计划缺少可核实的公告类型或日期。草稿可查看，暂不能确认预授权。").waitFor();
    assert.equal(await button("核对事件狙击").isDisabled(), true);
    assert.deepEqual(currentCalls, []);
    await page.getByRole("button", { name: /事件：公司处罚披露/ }).click();
    await button("起草事件狙击订单").click();
    await dialog.getByText("8-K · 公司临时报告", { exact: true }).waitFor();
    await dialog.getByText("公司 8-K 只按申报正文中的直接证据判定。").waitFor();
    assert.equal(await dialog.getByText("报告期截止日").count(), 0);
    assert.deepEqual(currentCalls, [[base + "/checks", "8-K"], [base + "/confirmation", "8-K"]]);
    await snap("8k-review");
    await dialog.getByRole("button", { name: "返回修改" }).click();
    assert.equal(await page.getByLabel("何时提交").count(), 0);
    await page.getByLabel("公告类型").selectOption("RTPR+8-K");
    await page.getByText(/请在设置中开启 RTPR 入库与提醒/).waitFor();
    assert.equal(await button("生成核对清单").isDisabled(), true);
    assert.equal(await page.getByLabel("报告期截止日").count(), 0);
    // A headline alone is behind a switch of its own: until it is on, nothing is compiled.
    await page.getByLabel("公告类型").selectOption("RTPR");
    await page.getByText(/请在设置中开启“RTPR 标题单独触发”及 RTPR 入库与提醒/).waitFor();
    assert.equal(await page.getByLabel("标题须出现的公司名称").inputValue(), "NVIDIA");
    assert.equal(await button("生成核对清单").isDisabled(), true);
    await selector.selectOption("c4");
    await dialog.getByText("SEC 民事诉讼公告", { exact: true }).waitFor();
    await dialog.getByText("SEC 民事诉讼公告须点名该公司为被告。美国商务部等其他机构的公告不在此范围。").waitFor();
    assert.equal(await dialog.getByRole("link", { name: "LR-26711", exact: true }).getAttribute("href"), litigation.url);
    await snap("litigation-review");
    await dialog.getByRole("button", { name: "返回修改" }).click();
    await page.getByLabel("公告类型").selectOption("8-K+SEC-LR");
    assert.equal(await button("核对事件狙击").isDisabled(), true);
    assert.equal(await page.getByText("查看核对清单和演练", { exact: true }).count(), 0);
    await button("生成核对清单").click();
    await button("核对事件狙击").click();
    await dialog.getByText("公司 8-K 或 SEC 民事诉讼公告", { exact: true }).waitFor();
    await dialog.getByText("补充演练样本 · LR-26711").click();
    assert.equal(await dialog.getByRole("link", { name: "LR-26711", exact: true }).getAttribute("href"), litigation.url);
    await dialog.getByText("补充演练样本 · LR-26712").click();
    assert.equal(await dialog.getByRole("link", { name: "LR-26712", exact: true }).count(), 0);
    await dialog.getByRole("button", { name: "返回修改" }).click();
    await page.getByLabel("公告类型").selectOption("RTPR+8-K");
    await button("生成核对清单").click();
    await button("核对事件狙击").click();
    await dialog.getByText(/须同时收到同股 RTPR 标题推送/).waitFor();
    await snap("wire-review");
    await dialog.getByRole("button", { name: "返回修改" }).click();
    await page.getByLabel("公告类型").selectOption("RTPR");
    assert.equal(await page.getByText("查看核对清单和演练", { exact: true }).count(), 0);
    await page.getByLabel("标题须出现的公司名称").fill("");
    await page.getByText(/请在“编辑草稿”中填写标题须出现的公司名称/).waitFor();
    assert.equal(await button("生成核对清单").count(), 0);
    await page.getByLabel("标题须出现的公司名称").fill("NVIDIA，Nvidia Corp");
    await page.getByLabel("自拟样本标题（可选）").fill(sampleHeadline);
    await button("生成核对清单").click();
    await button("核对事件狙击").click();
    await dialog.getByText("RTPR 新闻稿标题（仅凭标题触发）", { exact: true }).waitFor();
    await dialog.getByText("NVIDIA / Nvidia Corp", { exact: true }).waitFor();
    await dialog.getByText(/只读 RTPR 推送的这只股票的新闻稿标题/).waitFor();
    await dialog.getByText("样本标题演练", { exact: true }).waitFor();
    await dialog.getByText("你自拟的样本标题，不是真实稿件", { exact: true }).waitFor();
    await dialog.getByText(sampleHeadline, { exact: true }).waitFor();
    await dialog.getByText("补充演练样本 · " + earlierHeadline).click();
    await dialog.getByText("这只股票此前收到的 RTPR 标题", { exact: true }).waitFor();
    await dialog.getByText("规则未放行：标题属于预告、日程或疑问句").waitFor();
    await dialog.getByText(/判定仅依据一条标题/).waitFor();
    assert.equal(await dialog.getByText("公司 CIK").count(), 0);
    await snap("headline-review");
    assert.deepEqual(headlineCalls, [[base + "/checks", sampleHeadline], [base + "/confirmation", null]]);
    assert.deepEqual(currentCalls, ["8-K", "SEC-LR", "8-K+SEC-LR", "RTPR+8-K"].flatMap((form) =>
      [[base + "/checks", form], [base + "/confirmation", form]]));
    assert.equal(calls.filter((route) => route.endsWith("/authorise")).length, 1);
    assert.deepEqual(errors, []);
    await page.close();
  }
  console.log("Event watch: plan entry, desktop/mobile, 10-K, 8-K, SEC-LR, RTPR headline, edit, explicit sign, and separate correction.");
} finally { await browser.close(); }
