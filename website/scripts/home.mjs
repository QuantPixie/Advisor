import { readFileSync } from "node:fs";
import { manipulation, usd, share, worst } from "./example.mjs";
import { hero } from "./hero.mjs";
import { escapeText, guide, head, outside, phrases, release, repo } from "./parts.mjs";
import { shot } from "./shots.mjs";

function flow(ctx) {
  const { t, icon } = ctx;
  const steps = [
    ["watch", "broadcast", t("Watch", "留意"),
      t("Three outlets repeat the same earnings release. You read it once.", "三家媒体转载同一份财报，归并成一条，不必反复读。"),
      t("The news page. Three reports of one earnings release are grouped into a single story.", "新闻页。三家媒体对同一份财报的报道，归并在一条消息里。")],
    ["verify", "file-magnifying-glass", t("Verify", "求证"),
      t("The headline says blowout quarter. The filing itself cuts next quarter’s guidance.", "标题说业绩大超预期。翻开公告原文，下季指引却下调了。"),
      t("A recommendation with its evidence. The quoted filing expects next-quarter revenue of $4.1 to $4.3 billion, below the earlier outlook.", "一条建议和它的依据。引用的公告原文写明，下季收入预计为 41 亿至 43 亿美元，低于先前的指引。")],
    ["match", "git-fork", t("Match", "对照"),
      t("If the company cuts guidance, the plan already says what to do.", "如果公司下调指引，计划里已写明该怎么做。"),
      t("The plan’s three outcomes. Guidance cut is established and leads to selling eight shares.", "计划里的三种结果。“指引下调”已经成立，对应的操作是卖出 8 股。")],
    ["check", "shield-check", t("Check", "核验"),
      t("Code checks your shares, open orders and the quote, then works out how many to sell.", "程序逐项核对持仓、挂单和报价，再算出该卖几股。"),
      t("The order after its checks. It names the account, the shares, the limit price and the amount, with the reasons below.", "核对后的订单，写明账户、股数、限价和金额，下方附有理由。")],
    ["decide", "hand-palm", t("Decide", "定夺"),
      t("You get an alert and open the dashboard. Nothing is sent until you say so.", "提醒送到手机，打开看板核对。你不点头，订单发不出去。"),
      t("The overview. One step for XMPL is waiting for you, to sell 34% of the holding.", "概览页。XMPL 有一步等你处理，卖出持仓的 34%。")],
  ];
  return `<section class="wrap section" id="flow">
    ${head(t("From headline to decision.", "从一条消息，|到一个决定。"), t("Five steps, each one open to inspection.", "其间五步，步步可查。"), "features")}
    <ol class="flow" id="views" role="list">${steps.map(([step, symbol, name, text, alt], i) => `<li role="listitem"${i ? "" : " data-on"}>
      <button class="step" type="button" aria-pressed="${!i}"><span class="node">${icon(symbol)}</span><span class="say"><strong>${name}</strong><span>${text}</span></span></button>
      ${shot(ctx, step, name, alt)}</li>`).join("")}</ol>
    <p class="flow-foot"><span>${t("Screens from the dashboard. XMPL is a fictional company and its figures are simulated.", "以上为看板截图。XMPL 是虚构公司，数字均为模拟")}</span>
      <button class="replay" type="button" hidden data-play="${t("Play the five steps", "播放五步")}" data-pause="${t("Pause", "暂停")}" data-again="${t("Play again", "重播")}">${icon("play", "fill")}${icon("pause", "fill")}<span></span></button></p>
  </section>`;
}

function rules({ t, icon }) {
  const { model, rule, blended, block } = manipulation;
  const bar = (name, value, sum) => `<div class="bar${sum ? " sum" : ""}"><dt>${name}</dt><dd><b>${value}</b>
        <svg aria-hidden="true" width="100%" height="10"><rect class="track" width="100%" height="10" rx="5"/><rect class="fill" width="${value}%" height="10" rx="5"/><line x1="${block}%" x2="${block}%" y1="-6" y2="16"/></svg></dd></div>`;
  const limits = [
    [t("Shaky companies", "底子太薄的公司"), t("At the lowest holdability grade, a buy becomes Watch.", "可持有性评级垫底，买入改为观望。")],
    [t("Position limits", "仓位上限"), t("Worked out from the risk. The AI cannot raise them.", "依风险算出上限，AI 无权调高。")],
    [t("Drafts that fail review", "未过复核的草稿"), t("They never replace your plan, and the reason stays on file.", "不得替换原计划，缘由一并留存。")],
  ];
  return `<section class="veto" id="rules"><div class="wrap">
    <div class="duel"><h2>${t("The AI said <s>buy</s>.<br>The rules said <em>wait</em>.", "AI 说<s>买入</s>。<br>规则说<em>且慢</em>。")}</h2>
      <p>${t(
        "Some news reads as if it were planted to move the price. When it does, the rules turn a buy into Watch. The line is drawn in public code, and no prompt can move it.",
        "有些消息，像是专为拉抬股价而放。遇到这种，规则会把买入建议压下来，降为观望。界线写在公开的代码里，改提示词也动不了它。",
      )}</p>
      ${outside(icon, `${repo}/blob/${release}/advisor/analyst.py#L223`, t("Read this rule in the source", "在源码里看这条规则"))}</div>
    <figure class="gauge"><figcaption>${t("Manipulation risk", "消息操纵风险")}<span>${t("Simulated example", "模拟示例")}</span></figcaption>
      <dl>${bar(t("AI’s score", "AI 评分"), model)}${bar(t("Rule score", "规则评分"), rule)}${bar(t("Average", "两者平均"), blended, true)}</dl>
      <p class="line">${t(`At ${block} or above, a buy becomes Watch`, `综合分达到 ${block}，买入改为观望`)}</p>
      <blockquote>${t(
        `The news carries a high manipulation risk (${blended}): buy advice has been lowered to Watch until an independent source confirms it.`,
        `消息的操纵风险偏高（${blended}），买入类建议已降为观望，等待独立来源印证后再决定。`,
      )}</blockquote></figure>
    <ul class="limits">${limits.map(([name, text]) => `<li><strong>${name}</strong>${text}</li>`).join("")}</ul>
  </div></section>`;
}

function everyday({ lang, t, icon }) {
  const days = t("M T W T F", "一 二 三 四 五").split(" ");
  const parts = [[t("Down to the stops", "跌到止损价"), worst.stops], [t("Gap below them", "继续跳空"), worst.gap], [t("Slippage", "卖出滑点"), worst.slip]];
  let from = 0;
  const stack = parts.map(([, n]) => {
    const x = (from / worst.total) * 100, w = (n / worst.total) * 100;
    from += n;
    return `<rect x="${x.toFixed(2)}%" width="${w.toFixed(2)}%" height="20"/>`;
  }).join("");
  const cards = [
    ["wide", "currency-dollar", t("Count the loss first.", "未虑胜，先虑败。"),
      t("Suppose every stop is hit on the same day. Add the gap and the slippage, and see roughly what the account would lose. It is an estimate, and a real loss can be larger.", "假设所有止损同一天触发，再算上跳空和滑点，账户大约会亏多少。这是估算，实际亏损可能更多。"),
      `<p class="worst"><strong>−${usd(worst.total, 0)}</strong>${t(`${share(worst.total)} of the account`, `占账户 ${share(worst.total)}`)}</p>
      <svg class="stack" aria-hidden="true" width="100%" height="20">${stack}</svg>
      <dl>${parts.map(([name, n]) => `<div><dt>${name}</dt><dd>−${usd(n, 0)}</dd></div>`).join("")}</dl>`],
    ["", "clock", t("On your schedule.", "按你的作息安排。"),
      t("Say which days and times you can act. Steps that need you are planned around them.", "告诉它哪几天、几点方便操作，需要你动手的步骤便排在那时。"),
      `<p class="days"><span class="sr">${t("For example, Tuesdays and Thursdays at", "例如周二、周四")}</span>${days.map((d, i) => `<i aria-hidden="true"${i % 2 ? ' class="on"' : ""}>${d}</i>`).join("")}<strong>${t("3:30 PM", "22:45")}</strong></p>`],
    ["", "lock-key", t("No approval, no order.", "未经确认，一单不发。"),
      t("Orders are off by default. Turn them on and you confirm each one, or sign its exact conditions in advance. If the broker’s answer is unclear, it stops to check and never resends.", "下单默认关闭。开启之后，或当场确认，或事先签好具体条件。回执不明便停下核对，不会重发。"), ""],
    lang === "zh" && ["", "translate", "英文公告，中文道来。", "公告和财报是英文的，研判用中文写成，引用之处标明出处。", ""],
    ["", "plugs-connected", t("Put your AI subscription to work.", "已有的 AI 订阅，正好派上用场。"),
      t("Connect the ChatGPT or Claude plan you already pay for. Drafting, second opinions and review can go to models from different companies.", "接入自己的 ChatGPT 或 Claude 订阅。写研判、当顾问、做复核，可以分给不同厂商的模型。"), ""],
  ].filter(Boolean);
  return `<section class="wrap section" id="everyday">
    ${head(t("For people with a day job.", "你安睡，|它守夜。"), t(
      "The market is open while you work. Leave your computer on, and it watches the news and the prices for you.",
      "美股开市时，北京已经入夜。电脑开着，它便替你留意消息与价位。",
    ))}
    <div class="bento">${cards.map(([size, symbol, name, text, view]) => `<article${size && ` class="${size}"`}>${icon(symbol)}<h3>${name}</h3><p>${text}</p>${view}</article>`).join("")}</div>
  </section>`;
}

// Every cell rests on a dated official page. An old comparison is left out rather than shown as current.
export function comparison(now = Date.now()) {
  const data = JSON.parse(readFileSync("scripts/compare.json", "utf8"));
  const until = new Date(Date.parse(data.checked) + data.days * 86400e3);
  return { ...data, until, current: now < until };
}
function compare({ lang, t, icon }) {
  const { columns, rows, checked, until, current } = comparison();
  if (!current) return "";
  const cell = (value) => phrases(escapeText(value));
  const day = `<span class="keep">${new Date(checked).toLocaleDateString(t("en-US", "zh-CN"), { year: "numeric", month: "long", day: "numeric", timeZone: "UTC" })}</span>`;
  return `<section class="wrap section" id="compare" data-until="${until.toISOString().slice(0, 10)}">
    ${head(t("How is this different?", "同是 AI，|有何不同？"), t(`Compared by type of product, from each company’s own pages, checked on ${day}.`, `按产品类型比较，依据各家官方说明，${day}核对。`))}
    <div class="compare" tabindex="0" role="region" aria-label="${t("Product comparison", "产品对比")}"><table>
      <thead><tr><td></td>${columns.map((c) => `<th scope="col"${c.id === "us" ? ' class="us"' : ""}>${c[lang]}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr><th scope="row">${cell(row[lang])}</th>${columns.map(({ id }) => `<td${id === "us" ? ' class="us"' : ""}>${cell(row[id][lang])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
    <p class="after">${outside(icon, repo + "/blob/dev/website/scripts/compare.json", t("The source of every cell", "逐条出处"))}</p>
  </section>`;
}

function professionals({ t, icon, home }) {
  const asks = [
    [t("Which brokers have really been tested?", "哪些券商真正测过？"), t("The professional page shows how far each one has got. Where nothing has been tested, it says so.", "专业页列出每家走到了哪一步。没有测过的，写明“未测”。"), home + "pro/#brokers"],
    [t("Which quotes can trigger an order?", "什么报价可以触发订单？"), t("For stocks, only live Alpaca SIP and live Tradier consolidated quotes. Delayed quotes are for reference.", "股票只认 Alpaca 实时 SIP 和 Tradier 实盘合并行情。延迟报价仅供参考。"), home + "pro/#quotes"],
    [t("What if a receipt goes missing?", "回执丢了怎么办？"), t("The order is marked unknown and checked with the broker under its original ID. Until that is settled, no new order goes out for the same stock.", "标为未知，按原单向券商核对。结果查明之前，同一只股票不会再发新单。"), home + "pro/#receipts"],
    [t("How are different approaches compared?", "不同做法如何比较？"), t("Shares, calls and protected shares are each sized to the same dollar risk budget.", "正股、看涨期权、持股加保护，按同一笔美元风险预算算出各自的数量。"), home + "pro/#budget"],
    [t("What prices does a stop review use?", "止损复盘按什么价格算？"), t("Sells at the bid less 5 basis points, buys at the ask plus 5. Only quotes received at the time count, and gaps stay blank.", "卖出按买一价减 5 个基点，买入按卖一价加 5 个基点。只用当时实际收到的报价，缺了就留空。"), home + "pro/#review"],
    [t("What leaves this computer?", "哪些数据会离开这台电脑？"), t("The database stays on the computer or server that runs Advisor. During analysis, holdings and account details may go to the model you chose.", "数据库保存在运行 Advisor 的电脑或服务器上。分析时，持仓和账户信息可能发给你选用的模型。"), home + "pro/#data"],
  ];
  return `<section class="pro" id="pro"><div class="wrap">
    ${head(t("The questions professionals ask, answered up front.", "行家要问的，|我们先答。"), t("The professional page goes into each one, including what is not done yet.", "专业页逐条细说，尚未做到的也写在里面。"))}
    <dl class="asks">${asks.map(([q, a, href]) => `<div><dt><a href="${href}">${q}</a></dt><dd>${a}</dd></div>`).join("")}</dl>
    <a class="button" href="${home}pro/">${t("For professionals", "专业投资者")}${icon("arrow-right")}</a></div></section>`;
}

function start({ t, icon, home }) {
  return `<section class="wrap section" id="get-started">
    ${head(t("Free and open source. Come and go as you please.", "开源免费，|来去自由。"), t(
      "The code is public under the MIT License. Downloading, using and changing it costs nothing. You pick the model, the data and the broker, and can change any of them.",
      "代码以 MIT 许可公开，下载、使用、修改都不收费。模型、行情和券商由你自选，随时可换。",
    ))}
    <div class="ways">
      <article>${icon("git-fork")}<h3>${t("Read the example plan", "看示例计划")}</h3><p>${t("One plan explained on one page. Nothing to install, no sign-up.", "一页讲清一份计划，无须安装，也不必注册。")}</p><a class="button ghost" href="${home}plan/">${t("Open the plan", "打开计划")}</a></article>
      <article>${icon("chart-line")}<h3>${t("Look around the live demo", "逛只读演示")}</h3><p><a href="${home}demo/#/results">${t("Check the research track record", "查看研判的公开战绩")}</a>${t(", including every case that trailed SPY. Paper trading is shown separately.", "，跑输 SPY 的也逐条列出。模拟盘另列。")}</p><a class="button ghost" href="${home}demo/">${t("Open the demo", "打开演示")}</a></article>
      <article class="main">${icon("desktop")}<h3>${t("Install it on your computer", "装到自己的电脑")}</h3><p>${t("Installers for macOS, Windows and Linux.", "macOS、Windows、Linux 都有安装包。")}</p><a class="button" href="${home}download/">${icon("download-simple")}${t("Download free", "免费下载")}</a></article>
    </div>
    <p class="after"><a class="text-link" id="sources" href="${home}sources/">${icon("database")}${t("Compare data sources and brokers", "比较数据源与券商")}</a>
      <a class="text-link" href="${repo}" target="_blank" rel="noopener noreferrer">${icon("star")}${t("Star on GitHub", "在 GitHub 上点星")}</a></p>
  </section>`;
}

function questions({ t, icon, home }) {
  const link = (href, text) => `<a href="${href}" target="_blank" rel="noopener noreferrer">${text}</a>`;
  const list = [
    ["", t("Will it make me money?", "它能替我赚钱吗？"), t(
      "Nobody can promise that. It writes the plan before the news arrives and counts the risk before an order goes out. Its research can be wrong, so check it yourself.",
      "没有人能保证。它替你在消息之前把计划写好，在下单之前把风险算清。研判可能出错，请自行核对。",
    )],
    ["", t("Can it place orders on its own?", "它会擅自下单吗？"), t(
      `No. Orders are off by default. Once you turn them on, you confirm each order on the spot. Signing an order’s exact conditions in advance is a separate switch, and conditions judged by a model need one more. When they are met, the account and the quote are checked again, and the order goes out only if both pass. You can withdraw an approval any time before it is used. Automated intraday strategies need an authorization of their own. ${link(guide(t, "orders"), "How orders work")}`,
      `不会。下单默认关闭。开启之后，每一笔都由你当场确认。想事先签好具体条件，须另外开启预授权。条件要靠模型判断的，还须再单独允许。条件满足时，系统会再核对账户和报价，通过了才提交。尚未触发的授权随时可以撤销。日内策略要自动交易，须另行授权。${link(guide(t, "orders"), "详见下单说明")}`,
    )],
    ["", t("What if news breaks that the plan did not foresee?", "突发消息不在计划里，怎么办？"), t(
      "It first asks whether the news affects your plan, and starts a new analysis when it does. Where the original can be found, it is checked first, and you are alerted once there is a conclusion. It can miss things or arrive late, so do not rely on it alone. A new plan replaces the old one only after it passes the rules and the review.",
      "系统先判断消息会不会影响现有计划，有影响的才重新分析。能找到原文的，先核对原文，有了结论再提醒你。它可能漏掉消息，也可能来不及，请不要只依赖它。新计划通过规则和复核之后，才会替换旧计划。",
    )],
    ["", t("How is it different from asking ChatGPT?", "与直接问 ChatGPT 有何不同？"), t(
      "QuantPixie keeps watching your list, keeps the plan on file and checks the AI’s advice against fixed rules. The analysis can run on the ChatGPT subscription you already have.",
      "QuantPixie 会持续留意你的自选股，把计划存下来，还用固定规则检查 AI 的建议。分析可以交给你已有的 ChatGPT 订阅。",
    )],
    ["always-on", t("What happens when my computer is off?", "电脑关了怎么办？"), t(
      "While it is off or asleep, news monitoring and price checks stop, and a price missed in that time is not acted on later. Orders already at your broker stay in force. To run it around the clock, install it on a computer that stays on.",
      "关机或休眠期间，监测和到价检查都会停下，其间错过的价位不会补单。已经挂在券商的订单仍然有效。想让它昼夜运行，请装在一台常开的电脑上。",
    )],
    ["free", t("Is it really free?", "真的免费吗？"), t(
      `Yes. QuantPixie is open source under the MIT License, and downloading and using it costs nothing. What may cost money are services from other companies. The analysis can run on an AI subscription you already have. Several data providers have free plans, while live quotes for the whole market are usually charged for by the provider. <a href="${home}sources/">Compare data sources</a>`,
      `真的。QuantPixie 以 MIT 许可开源，下载和使用都不收费。可能花钱的是第三方服务。分析可以用你已有的 AI 订阅，行情有几家提供免费档，全市场的实时行情通常由服务商另行收费。<a href="${home}sources/">比较数据源</a>`,
    )],
    ["", t("Which markets does it cover?", "支持哪些市场？"), t(
      "Mainly US stocks. Coverage and delay depend on the data source you choose.",
      "主要是美股。行情的范围和延迟，取决于你选用的数据源。",
    )],
  ];
  return `<section class="wrap section faq" id="safety"><header><h2>${t("Straight answers.", "有问必答。")}</h2>
      <p>${t("What is untested or out of reach is written down in public too.", "没测过的、做不到的，也都公开写明。")}</p>${outside(icon, guide(t, "limits"), t("Limits and testing", "局限与验证"))}
      <aside><p>${t(
        `Beware of ads that promise AI profits. QuantPixie promises no returns and never holds your money. ${link("https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-alerts/artificial-intelligence-fraud", "Read the US regulators’ warning")}`,
        `当心打着 AI 旗号、许诺稳赚的投资广告。QuantPixie 不承诺收益，也不代管资金。${link("https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-alerts/artificial-intelligence-fraud", "美国监管机构的警示（英文）")}`,
      )}</p>
      <p>${t(`Found a security problem? ${link(repo + "/blob/main/SECURITY.md", "Report it privately")}`, `发现安全问题，请${link(repo + "/blob/main/SECURITY.md", "私下报告")}。`)}</p></aside></header>
    <div>${list.map(([id, q, a], i) => `<details${id && ` id="${id}"`}${i ? "" : " open"}><summary>${q}<span aria-hidden="true"></span></summary><p>${a}</p></details>`).join("")}</div></section>`;
}

export function homepage(ctx) {
  const { t, icon, home } = ctx;
  return `${hero(ctx)}
  ${flow(ctx)}
  ${rules(ctx)}
  ${everyday(ctx)}
  ${compare(ctx)}
  ${professionals(ctx)}
  ${start(ctx)}
  ${questions(ctx)}
  <section class="closing"><div class="wrap"><h2>${t("Write the plan<br>before the next headline.", "消息既至，<br>进退有据。")}</h2>
    <div class="entry"><a class="button" href="${home}plan/">${t("See a full plan", "看一份完整计划")}${icon("arrow-right")}</a><a class="button ghost" href="${home}download/">${icon("download-simple")}${t("Download free", "免费下载")}</a></div></div></section>
  <dialog aria-label="${t("Screenshot", "截图")}"><button type="button" class="icon-btn" aria-label="${t("Close", "关闭")}">${icon("x")}</button><div></div></dialog>`;
}
