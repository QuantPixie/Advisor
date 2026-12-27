// For readers who mean to rely on it. Every section states what was checked, links to the guide and
// says plainly what has not been done.
import { readFileSync } from "node:fs";
import { escapeText, guide, outside, phrases, release, repo, version } from "./parts.mjs";

const steps = [
  ["data", "Quotes, news", "行情和新闻"], ["account", "Account", "账户"], ["limit", "Limit order", "限价挂单"],
  ["lookup", "Lookup", "查询"], ["replace", "Replace", "改单"], ["cancel", "Cancel", "撤单"], ["fill", "Fill", "成交"],
  ["partial", "Partial fill", "部分成交"], ["reconnect", "Reconnect", "重连核对"],
];
// The table is the one the app's own trial records produce. tests/support/broker_table.py writes it.
export const trials = () => JSON.parse(readFileSync("../docs/broker-trials.json", "utf8")).brokers;

function brokers({ t, icon }) {
  const rows = trials();
  const environment = { paper: t("paper account", "模拟盘"), login: t("live sign-in", "真实登录"), live: t("live account", "实盘") };
  const status = { read_only: t("Read only", "只读核对"), passed: t("Passed", "通过"), failed: t("Failed", "失败"), unknown: t("Unconfirmed", "未确认") };
  const cell = (value) => {
    if (!value) return `<td class="untested">${t("Not tested", "未测")}</td>`;
    if (value.status === "unsupported") return `<td class="untested">${t("Not offered", "不支持")}</td>`;
    const where = environment[value.environment], how = status[value.status];
    if (!where || !how) throw new Error("Unknown broker trial " + JSON.stringify(value));
    return `<td><b>${how}</b><small>${where}<br>${value.date || t("undated", "未记日期")}</small></td>`;
  };
  // The text above the table is read off the same records, so it cannot claim more than the table does.
  const live = (step) => rows.filter((row) => row.steps[step]?.environment === "live");
  const names = (list) => list.map((row) => row.name).join(t(" and ", " 和 "));
  const traded = live("limit"), quoted = live("data").filter((row) => !traded.includes(row));
  const open = steps.filter(([key]) => traded.some((row) => !row.steps[key]))
    .map(([, en, zh]) => t(en.toLowerCase(), zh)).join(t(" and ", "和"));
  return [t(
    `${rows.length} brokers can be connected. We use ${names(traded)} every day with a live account, and every step${open && ` except ${open}`} is on record there. Quotes and news have come in from ${names(quoted)} on a real account, with no order on record yet. The table is written from those records.`,
    `可以接入 ${rows.length} 家券商。我们每天都在用 ${names(traded)} 实盘，${open && `除了${open}，`}每一步都有记录。在 ${names(quoted)} 用真实账号读过行情和新闻，下单还没有记录。下表由这些记录直接生成。`,
  ), "connecting", `<div class="trials" tabindex="0" role="region" aria-label="${t("Broker trials", "券商实测")}"><table><thead><tr><th scope="col">${t("Broker", "券商")}</th>${steps.map(([, en, zh]) => `<th scope="col">${t(en, zh)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr><th scope="row">${escapeText(row.name)}</th>${steps.map(([key]) => cell(row.steps[key])).join("")}</tr>`).join("")}</tbody></table></div>
      <p class="note">${t(
        "Live results come from everyday use of our own accounts, as Advisor recorded it. Each cell gives the last day on record, in UTC. A quote from moomoo was read on 1 December 2026, and its news has come in every day since.",
        "实盘结果来自我们自己账户的日常使用，依据 Advisor 留下的记录。每格写的是最近一次的日期，按 UTC 计。moomoo 的报价在 2026 年 12 月 1 日读到过，新闻从那天起每天都在接收。",
      )}</p>
      <p class="note">${t(
        "The live Alpaca account has been used for more than these steps. Between 7 and 22 December 2026 Advisor sent orders confirmed in advance by itself, and they were filled in full. Among them were buys before the open, sales at a target and an option order. Buys with a stop attached were accepted on 1 December.",
        "Alpaca 实盘用过的不止这些步骤。2026 年 12 月 7 日至 22 日，Advisor 多次自动发出预授权单，都已全部成交，其中有盘前买单、到目标价的卖单和期权单。12 月 1 日，券商接受了附带止损的买单。",
      )}</p>
      <p class="note">${t(
        "A target and stop paired as one order has only been tried in an Alpaca paper account. On 1 and 2 December 2026 it was placed for one share, read back, repriced and cancelled. When the target filled, the broker cancelled the stop. A triggered stop was not seen.",
        "止盈止损组合单只在 Alpaca 模拟盘试过。2026 年 12 月 1 日至 2 日用 1 股试了下单、读回、改价和撤单，止盈成交后，券商撤掉了止损。止损触发没有试到。",
      )}</p>
      <p class="source">${outside(icon, `${repo}/tree/dev/docs/broker-records`, t("The records on GitHub", "在 GitHub 查看记录"))}</p>`];
}

const ways = (t) => t(
  ["Stay out", "Shares with a stop", "A smaller position", "Shares with a protective put", "A call", "A call spread"],
  ["不参与", "正股加止损", "减仓", "正股加保护性看跌", "买入看涨", "牛市看涨价差"],
);

export function proPage(ctx) {
  const { t, icon, home } = ctx;
  const list = (items) => `<ul class="plain" role="list">${items.map((item) => `<li>${item}</li>`).join("")}</ul>`;
  const facts = (items) => `<dl class="facts">${items.map(([name, value]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
  const sections = [
    ["brokers", t("How far has each broker been tested?", "各家券商测到了哪一步"), ...brokers(ctx)],
    ["quotes", t("Which quotes can price an order?", "什么报价能用来下单"), t(
      "For stocks there are two, live Alpaca SIP and live Tradier consolidated quotes. Delayed quotes, quotes from a single exchange and quotes whose coverage is unverified are for reference. They cannot price an order or trigger one you approved in advance.",
      "股票只认两种，Alpaca 实时 SIP 和 Tradier 实盘合并行情。延时行情、单一交易所的报价和覆盖范围未经核实的报价仅供参考，既不能核价，也不能触发预授权。",
    ), "sources", facts([
      [t("Options", "期权"), t("Alpaca OPRA or live Tradier contract quotes, where the broker supports the order", "Alpaca OPRA 或 Tradier 实盘合约报价，券商也须支持这类委托")],
      [t("Checked as trades arrive", "随成交判断到价"), t("Alpaca only. Trades are read in batches once a second, and a price must stay past the line for at least 3 seconds. The hours before the open and after the close have to be chosen when you sign. Other sources are read at the refresh interval", "目前只有 Alpaca。成交每秒汇总一批，价格越线后停留至少 3 秒才算。盘前盘后也要触发的，须在签署时选定。其他行情源按刷新间隔读取")],
    ])],
    ["receipts", t("What happens when a receipt is unclear?", "回执不明怎么办"), t(
      "An order is written to the local database before it is sent, and it is sent once. If the broker does not answer, the order is marked as unknown and looked up at the same account under its original record. Not finding it does not prove it never filled.",
      "订单先记入本地数据库，再发出，只发一次。券商没有答复，便标为“结果未知”，按原提交记录向原账户查询。查不到，也不能证明没有成交。",
    ), "orders", list([
      t("Until the answer is known, every new order for that stock is held back, shares and options alike.", "结果查明之前，这只股票的新订单一律拦下，正股和期权都算。"),
      t("Changing the connected account does not lift the hold.", "更换账户也不能绕过。"),
    ])],
    ["budget", t("How are different approaches compared?", "不同做法如何比较"), t(
      "Before an event, six approaches can be sized to the same risk budget and set side by side. Each scenario is estimated three ways, with implied volatility falling back, holding steady, and falling back while spreads double.",
      "事件之前，可以按同一笔风险预算给六种做法定量，并排比较。每种情景估算三遍，分别假设隐含波动率回落、不变，以及回落且买卖价差扩大一倍。",
    ), "dashboard", `${list(ways(t))}<p class="note">${t("It is for comparison only. It drafts no order and changes no position.", "结果只供比较，不拟订单，也不改仓位。")}</p>`],
    ["review", t("What prices does a stop review use?", "止损复盘按什么价格算"), t(
      "Quotes received at the time, taken when the stop was hit, 1, 5 and 30 minutes later, and as the next regular session opened. A reading for a minute mark may be up to 45 seconds late.",
      "只用当时实际收到的报价，取止损触发那一刻、之后 1 分钟、5 分钟、30 分钟和下一个常规盘开盘阶段。分钟读数最多容许晚 45 秒。",
    ), "dashboard", facts([
      [t("Sells", "卖出"), t("At the bid, less 5 basis points", "按买一价，再扣 5 个基点")],
      [t("Buys", "买入"), t("At the ask, plus 5 basis points", "按卖一价，再加 5 个基点")],
      [t("No quote", "没有报价"), t("Left blank. No theoretical price is filled in", "留空，不拿理论价格填补")],
      [t("Left out", "未计入"), t("Market impact and trading halts", "大单对价格的冲击、停牌")],
    ])],
    ["data", t("Where is the data kept, and who receives it?", "数据存在哪里，又发给谁"), t(
      "The database sits on the machine that runs Advisor. During an analysis, the holdings and account details that bear on the task may be sent to the model you chose. Quotes, news and orders go straight to the services you connected.",
      "数据库留在运行 Advisor 的那台机器上。分析时，与任务有关的持仓和账户信息可能发给你选用的模型。行情、新闻和订单直接与你接入的服务商往来。",
    ), "models", list([
      t("This website receives none of it.", "官网不接收这些内容。"),
      t("Models, data sources and brokers can each be changed on their own.", "模型、数据源和券商可以分别更换。"),
    ])],
    ["defaults", t("What are the starting limits?", "出厂时设了哪些限制"), t(
      "These apply until you change them. A limit you change later does not alter plans or approvals already on file.",
      "以下是默认值，可以自行调整。调整之后，已有的计划和授权不受影响。",
    ), "orders", facts([
      [t("Loss at the stop, one stock", "单只股票跌到止损价"), t("A risk budget of 5% of the account, worked out at the stop price. A gap can make the real loss larger", "风险预算为账户的 5%，按止损价估算。遇到跳空，实际亏损可能更大")],
      [t("Position, one stock", "单只股票的仓位"), t("At most 20% of the account, less for weaker companies", "最多占账户的 20%，底子较弱的公司更低")],
      [t("One buy order", "单笔买入"), t("At most 25% of the account", "最多为账户净值的 25%")],
      [t("Time to act", "操作时间"), t("Weekdays at 3:30 PM Eastern", "工作日美东 15:30")],
      [t("Order submission", "从看板下单"), t("Off", "关闭")],
    ])],
    ["pending", t("What has not been measured yet?", "还没有测出来的"), t(
      "Two numbers matter to professionals and we cannot give them yet. They will be published here, good or bad.",
      "有两个数字专业投资者很看重，我们还给不出来。测出之后会登在这里，好坏都登。",
    ), "limits", facts([
      [t("Filing speed and errors", "公告的速度与误差"), t("How long from publication to discovery, and how many are misread or missed. The rules allow up to 90 seconds to find a filing. The real time is unmeasured", "从发布到发现要多久，误读和漏掉的各有多少。规则允许的上限是 90 秒，实际用时还没有测过")],
      [t("The AI’s odds", "AI 的概率准不准"), t("Whether outcomes given 30% come true about three times in ten. There are no results to publish yet", "标为 30% 的结果，是否十次里约有三次成真。目前还没有可以公布的结果")],
    ])],
    ["beta", t("What is still in beta?", "仍在测试的功能"), t(
      "Two functions are experimental and need their own approval. Either can miss a move or lose money.",
      "有两项功能仍是测试版，须单独授权。它们可能错过行情，也可能亏损。",
    ), "intraday", list([
      t("Orders triggered by an official filing. You sign the exact filing, conditions, price and deadline in advance.", "由官方公告触发的订单。事先签好认哪份公告、什么条件、什么价格、何时截止。"),
      t("By default a 10-Q or 10-K can trigger such an order on the first reading. When you sign, you can choose to wait until two readings agree. The body of an 8-K, an SEC litigation release, a supported official release and an RTPR press-release headline each need two matching readings. Of the exhibits to an 8-K only 99.1 can trigger one, and you sign for it separately.", "季报和年报默认凭初判提交，签署时可以改选两次判读一致再提交。8-K 正文、SEC 诉讼公告、受支持的官方公告和 RTPR 新闻稿标题，都须两次判读一致。8-K 的附件里只认 99.1，须另行签署。"),
      t("Two full reports from different publishers can trigger one too, behind a switch of its own. Both have to confirm the same fact within five minutes, and each is read twice.", "两家不同媒体的全文报道也能触发，这项有单独的开关。两家须在 5 分钟内证实同一件事，每篇都要判读两次。"),
      t("Intraday strategies. They are backtested first, and a strategy trades on its own only after a separate approval.", "日内策略。先回测，另行授权之后才能自动交易。"),
    ])],
    ["new", t(`What did ${version} add?`, `${version} 加了什么`), t(
      "Version 1.0.0 did not have these. The current installers do.",
      "下面这些 1.0.0 没有，现在的安装包里都有。",
    ), "", `${list([
      t("A tutorial in the dashboard. Highlights lead you through ten common tasks, with no model called and no real order sent", "看板里的新手教程，跟着高亮练十项常用操作，不调用模型，也不会真的下单"),
      t("An audit package for one stock and a range of dates, with file checksums", "按股票和日期导出审计包，附文件校验值"),
      t("Read-only tokens for your own programs", "供自己程序使用的只读令牌"),
      t("One view across several brokerage accounts, read only", "多个券商账户合并查看，只读"),
      t("A choice to wait for two matching readings of a 10-Q or 10-K before an order goes out", "季报和年报可选两次判读一致后再提交订单"),
      t("More releases that can trigger a signed order, among them an 8-K’s exhibit 99.1", "可以触发订单的公告更多，包括另行签署的 8-K 附件 99.1"),
      t("A score for the AI’s odds. It counts only odds filed before the news and appears after 50 events have an answer", "给 AI 的概率打分，只算消息公布之前存档的，满 50 个有结果的事件才显示"),
      t("An optional pause on routine analysis once the day’s model budget is reached", "可以设成当天的模型预算一用完，就暂停日常研判"),
    ])}<p class="note">${t(
      "It also fixes the number fields. In 1.0.0 a price typed with decimals could come out wrong, so that 134.79 became 79134. The order preview showed the price that would really be sent. If you are still on 1.0.0, check it before you confirm.",
      "同时修正了数字输入框。在 1.0.0 里用键盘打带小数的价格，数字会错位，134.79 会变成 79134。下单预览里显示的是实际会提交的价格，还在用 1.0.0 的，确认前请对一遍。",
    )}</p><p class="source">${outside(icon, `${repo}/releases/tag/${release}`, t("Release notes", "版本说明"))}</p>`],
  ];
  return `<div class="wrap probe"><header><p class="overline">${t("For professionals", "专业投资者")}</p>
      <h1>${phrases(t("What is tested, and what is not.", "测过什么，|还差什么。"))}</h1>
      <p>${t(
        "This page is for people who intend to rely on it. What has been tested comes with its date, and a missing date is noted. What has not is marked as such.",
        "写给要认真用它的人。测过的写明日期，缺日期的也注明。没测过的，写明未测。",
      )}</p></header>
    <nav class="toc" aria-label="${t("On this page", "页内导航")}"><ol role="list">${sections.map(([id, title]) => `<li><a href="#${id}">${title}</a></li>`).join("")}</ol></nav>
    <div class="answers">${sections.map(([id, title, text, doc, body = ""]) => `<section id="${id}"><h2>${title}</h2><p>${text}</p>${body}${doc && `<p class="source">${outside(icon, guide(t, doc), t("Read the documentation", "查看文档"))}</p>`}</section>`).join("")}</div>
  </div>
  <section class="closing"><div class="wrap"><h2>${t("Found something wrong?", "发现哪里不对？")}</h2><p>${t(
    "Tell us which claim, which version and what you saw. Corrections are public.",
    "请告诉我们是哪一条、哪个版本、看到了什么。更正一律公开。",
  )}</p><div class="entry"><a class="button" href="${repo}/issues" target="_blank" rel="noopener noreferrer">${t("Open an issue", "提交问题")}${icon("arrow-up-right")}</a><a class="button ghost" href="${home}plan/">${t("See a full plan", "看一份完整计划")}</a></div></div></section>`;
}
