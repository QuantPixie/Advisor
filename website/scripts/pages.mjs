import { readFileSync } from "node:fs";
import { brandPage } from "./brand.mjs";
import { downloadPage } from "./download.mjs";
import { homepage } from "./home.mjs";
import { escapeText } from "./parts.mjs";
import { planPage } from "./plan.mjs";
import { proPage } from "./pro.mjs";

function coverageTable(key, title, matrix, tips, t) {
  const { columns, rows, docs } = matrix;
  const options = [t("All features", "全部功能"), ...columns.slice(1)];
  const name = "table-" + key;
  const initial = key === "data" ? "live" : "orders";
  const codes = key === "data"
    ? ["all", "quote", "daily", "intraday", "live", "news", "earnings", "options", "movers", "clock", "checks"]
    : ["all", "account", "holdings", "contracts", "reprice", "fills", "orders", "equity", "extended", "night", "limits"];
  if (codes.length !== options.length) throw new Error("Missing filter for " + key);
  return `<section class="coverage" id="${key}">
    <h2 id="label-${key}">${title}</h2>
    <div class="coverage-tools" hidden>
      <label for="task-${key}">${t("Compare by feature", "按功能查看")}</label>
      <select id="task-${key}" aria-controls="${name}" aria-describedby="tip-${key}" data-initial="${initial}">
        ${options.map((item, i) => `<option value="${codes[i]}" data-tip="${escapeText(tips[codes[i]] || "")}">${escapeText(item)}</option>`).join("")}
      </select>
      <output for="task-${key}" aria-live="polite"></output>
    </div>
    <p class="note coverage-tip" id="tip-${key}">${escapeText(tips.all)}</p>
    <div class="coverage-view" role="region" tabindex="0" aria-labelledby="label-${key}">
      <table id="${name}" aria-labelledby="label-${key}">
        <thead><tr>${columns.map((v) => `<th scope="col">${escapeText(v)}</th>`).join("")}</tr></thead>
        <tbody>${rows.map(([vendor, ...cells]) => {
          const href = new URL(docs[vendor]);
          if (href.protocol !== "https:" || cells.length !== columns.length - 1)
            throw new Error("Invalid provider row for " + vendor);
          return `<tr><th scope="row"><a href="${escapeText(href.href)}" target="_blank" rel="noopener noreferrer">${escapeText(vendor)}</a></th>
            ${cells.map((cell) => `<td${cell === "—" ? " data-absent" : ""}>${escapeText(cell)}</td>`).join("")}</tr>`;
        }).join("\n")}</tbody>
      </table>
    </div>
  </section>`;
}

function sources({ lang, t }) {
  const { data, accounts, accountNote, notes, trials, groups, tips } =
    JSON.parse(readFileSync(`scripts/sources.${lang}.json`));
  const tabs = [
    ["data", t("Market data", "行情与研究")],
    ["accounts", t("Broker features", "券商功能")],
    ["checks", t("Verification", "验证记录")],
    ["group0", t("Order limits", "委托限制")],
    ["group1", t("Plans", "数据套餐")],
    ["group2", t("Not connected", "未接入")],
  ];
  const fields = (items) => `<dl class="provider">${items.map(([label, value]) =>
    `<div><dt>${escapeText(label)}</dt><dd>${escapeText(value)}</dd></div>`).join("")}</dl>`;
  return `<p>${t(
    "Use several news feeds and earnings calendars together. Daily bars, intraday history, live charts, options data and the broker can each come from a different company.",
    "新闻和财报日历可以同时选几家。日线、历史分时、实时分时和期权数据，各自可选不同来源。只看行情，不必接券商。",
  )}</p>
    <p class="note">${t(
      "Checked 16 December 2026 on the main branch. Select a provider to see its official documentation.",
      "2026 年 12 月 16 日按 main 分支核对。点来源名称，可看官方资料。",
    )}</p>
    <nav class="jump source-jump" aria-label="${t("On this page", "页内导航")}">
      ${tabs.map(([id, label]) => `<a href="#${id}">${label}</a>`).join("")}
    </nav>
    ${coverageTable("data", tabs[0][1], data, tips, t)}
    <p class="note">${t(
      "For example, you can get historical bars from Tiingo, stream trades from Finnhub and take company press releases from RTPR Wire. Installed releases may have fewer options. Check your plan and data rights.",
      "举例来说，历史 K 线用 Tiingo，当前分时用 Finnhub 的成交更新，公司新闻稿由 RTPR Wire 接收。安装包里的选项可能少一些。实际能用到什么范围，看你的套餐和授权。",
    )}</p>
    <ul class="coverage-notes">${[3, 0, 4, 5, 1, 2].map((i) => `<li>${escapeText(notes[i])}</li>`).join("")}</ul>
    <p class="note"><a href="https://rtpr.io/terms" target="_blank" rel="noopener noreferrer">${t("RTPR terms of use", "RTPR 使用条款")}</a></p>
    ${coverageTable("accounts", tabs[1][1], accounts, tips, t)}
    <p class="note">${escapeText(accountNote)}</p>
    <p class="note">${escapeText(groups[0].note)}</p>
    <section id="checks"><h2>${escapeText(trials.name)}</h2>${fields(trials.rows)}</section>
    ${groups.map(({ name, columns, rows, note }, i) => `
      <section id="group${i}"><h2>${escapeText(name)}</h2>
        ${i && note ? `<p class="note">${escapeText(note)}</p>` : ""}
        ${rows.map(([vendor, ...cells]) => `<details>
          <summary>${escapeText(vendor)}<span aria-hidden="true"></span></summary>
          ${fields(cells.map((v, j) => [columns[j + 1], v]))}
        </details>`).join("")}
      </section>`).join("")}`;
}

// A page with "wide" lays out its own heading. "script" names the file in assets/ it needs on top of site.js.
export function pageList(ctx) {
  const { home, icon, t } = ctx;
  const paragraphs = (...items) => items.map((text) => `<p>${text}</p>`).join("\n");
  return {
    "": {
      title: t("Free, Open-Source AI Research for US Stocks", "开源免费的美股 AI 投研工具"),
      description: t(
        "QuantPixie watches your US stocks, writes down what to do for each likely outcome before the news, and checks the AI’s advice against public rules. No order goes out without your say.",
        "QuantPixie 替你留意自选美股，在财报和公告公布之前写好几种结果与应对，用公开的规则检查 AI 的建议。未经你确认，不会提交订单。",
      ),
      body: homepage, wide: true, script: "home",
    },
    plan: {
      title: t("One Earnings Plan, Start to Finish", "一份财报计划的完整示例"),
      description: t(
        "A fictional company is about to report. See how each of three outcomes is judged, what the rules check and what the order looks like.",
        "一家虚构公司即将公布财报。看三种结果各自怎样判定，规则核对什么，订单长什么样。",
      ),
      body: planPage, wide: true, script: "plan",
    },
    pro: {
      title: t("For Professional Investors", "写给专业投资者"),
      description: t(
        "How far each broker has been tested, which quotes can price an order, what happens to an unclear receipt and what has not been measured yet.",
        "各家券商测到哪一步，什么报价能用来下单，回执不明怎么办，还有哪些没有测出来。",
      ),
      body: proPage, wide: true,
    },
    download: {
      title: t("Download QuantPixie", "下载 QuantPixie"),
      description: t(
        "Installers for macOS, Windows and Linux, with the steps for a first launch and the checksums. Free and open source, with no sign-up.",
        "macOS、Windows 和 Linux 安装包，附首次打开的步骤与校验值。开源免费，无须注册。",
      ),
      body: downloadPage, wide: true, script: "download",
    },
    demo: {
      title: t("Live Demo and Public Paper Account", "在线演示与公开模拟账户"),
      description: t(
        "Look through saved research on real stocks, and the positions, fills and returns of the agent’s Alpaca paper account.",
        "翻看真实股票的存档研判，以及 Agent 在 Alpaca 模拟账户里的持仓、成交与收益。",
      ),
    },
    "demo/guide": {
      title: t("Try the Tutorial in Your Browser", "在线新手教程"),
      description: t(
        "Follow the highlights on the real dashboard and go through ten common tasks, with NVIDIA’s historical prices from around its May 2025 earnings. Nothing to install, and no real order is sent.",
        "跟着高亮提示，在真实的看板界面上练习十项常用操作。行情是英伟达 2025 年 5 月财报前后的真实数据，不用安装，也不会真的下单。",
      ),
    },
    sources: {
      title: t("Data Sources and Brokers", "数据源与券商"),
      description: t(
        "Market data, research feeds and brokers that Advisor supports, compared feature by feature.",
        "Advisor 支持的行情、研究数据与券商，逐项对照。",
      ),
      body: sources, script: "sources", style: "sources",
    },
    brand: {
      title: t("Brand Assets", "品牌资源"),
      description: t(
        "The QuantPixie logo, symbol and share card, with the type, color and motion of the website.",
        "QuantPixie 的标志、字标与分享图，附官网的字体、色彩与动效说明。",
      ),
      body: brandPage,
    },
    privacy: {
      title: t("Privacy", "隐私说明"),
      description: t("What the website and Advisor do with information.", "官网与 Advisor 怎样处理信息。"),
      body: () => paragraphs(
        t(
          "Pages are served by Cloudflare. To load one, your browser sends ordinary request information, which includes your IP address. Your choice of theme stays in your browser and goes when you clear the site’s data.",
          "网页由 Cloudflare 提供。打开网页时，浏览器会照常发送请求信息，其中包括你的 IP 地址。深色或浅色的选择只存在你的浏览器里，清除网站数据即可删去。",
        ),
        t(
          "We count how often each page is opened in a day. The count is one total per page. It sets no cookie, stores no IP address and cannot tell which pages one visitor read. There are no advertising pixels and no analytics scripts from other companies.",
          "我们按天统计每个页面被打开的次数，记下的只有每页的总数。这项统计不设 Cookie，不保存 IP 地址，也看不出某位访客先后读了哪几页。网站没有广告跟踪，也没有第三方的访问分析脚本。",
        ),
        t(
          "The example plan runs on made-up figures inside your browser. The live demo shows quotes, charts, news and redacted research on selected stocks. The positions, returns and fills in it belong to a separate paper account. What you search for and how you set the display stay in your browser. When you open a stock or a story, or change a chart’s interval or the language, your browser asks this site for that content, so the request names the stock or the story. The page count does not record these requests. You need no login and no brokerage credentials.",
          "示例计划用的是虚构数字，全在浏览器里运行。在线演示展示部分股票的行情、K 线、新闻和脱敏后的研判，其中的持仓、收益与成交来自一个独立的模拟账户。搜索的内容和显示设置只留在你的浏览器里。打开某只股票、某篇新闻，或切换图表周期、语言时，浏览器要向本站取相应的内容，请求里因此带有股票代码或新闻编号，访问统计不记录这些请求。浏览无须登录，也不必提供券商凭据。",
        ),
        t(
          "GitHub and the data, model and brokerage services you choose handle information under their own policies. In Advisor, check what goes to the model you chose, and read an export before you share it.",
          "GitHub，以及你选用的数据、模型和券商服务，各按自己的规则处理信息。使用 Advisor 时，请留意哪些内容会发给模型。导出的文件，也请看过再分享。",
        ),
      ),
    },
    terms: {
      title: t("Terms of Use", "使用说明"),
      description: t(
        "The limits of the research, the software license and the QuantPixie name.",
        "研究的局限、代码许可与品牌使用。",
      ),
      body: () => paragraphs(
        t(
          "QuantPixie is a research tool. The example plan and the screenshots use a fictional company and simulated figures. AI analysis can be wrong and quotes can be late, so check the original source before you decide anything. Nothing on this site is investment advice.",
          "QuantPixie 是研究工具。示例计划和截图里的公司出于虚构，数字均为模拟。AI 的分析可能出错，行情也可能延迟，做决定之前请核对原始资料。本站内容不构成投资建议。",
        ),
        t(
          "The project code is under the MIT License. The license does not cover trademark rights in the QuantPixie name or logo. An independent release must say that it is one.",
          "项目代码采用 MIT 许可，许可不涉及 QuantPixie 名称与标志的商标权利。第三方自行发布的版本，请写明与本项目相互独立。",
        ),
        `<a href="/assets/licenses.txt">${t("Licenses of the website and the dashboard", "官网与看板所用组件的许可声明")}</a>`,
      ),
    },
    404: {
      title: t("Page Not Found", "找不到这一页"),
      description: "404",
      body: () => `<p>${t("The address may have changed, or it may have a typo.", "网址可能已经更改，也可能输错了。")}</p>
      <p class="entry"><a class="button" href="${home}">${t("Back to the homepage", "回到首页")}${icon("arrow-right")}</a></p>`,
    },
  };
}
