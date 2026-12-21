import { sizes } from "./views.mjs";

// These examples are fictional and independent of the public demo’s current watchlist.
export function cases(t) {
  return [
    [
      "AAPL",
      "+4.33%",
      t("Are longer waits a sign of demand?", "等待时间变长，需求就更旺吗？"),
      t(
        "A new phone ships later than expected. The headline credits strong orders.",
        "新机发货比预期晚，新闻把原因归结为订单火爆。",
      ),
      t(
        "The shipping notice also mentions a parts shortage. A longer queue alone cannot tell us how many phones sold.",
        "发货通知还提到零件短缺。仅凭排队时间，难以判断销量是否真的增长。",
      ),
      t(
        "Compare unit sales with inventory at the next update. More stock sitting unsold would weaken the demand story.",
        "等下次披露时对照销量和库存。如果未售库存增加，就需要重新评估需求。",
      ),
      [
        t("Delivery estimate", "预计交付"),
        "7 → 14 " + t("days", "天"),
        t("Supply notice", "供应通知"),
        t("Parts delayed", "零件延迟"),
      ],
      [
        t("Inventory falls", "库存下降"),
        t("The demand story holds for now. Record the check and its date beside the plan.", "需求判断暂时成立。把这次核对和日期记在计划旁。"),
        t("Inventory builds", "库存增加"),
        t("The demand story weakens. Reopen the plan and review the assumption.", "需求判断被削弱。重新打开计划，复查这条假设。"),
      ],
    ],
    [
      "NVDA",
      "+2.71%",
      t("Did the outlook actually improve?", "业绩超预期，前景也变好了吗？"),
      t(
        "Quarterly revenue beats estimates. The stock rises. Your plan depends on growth next quarter.",
        "本季收入超出预期，股价上涨。你的判断却取决于下个季度的增长。",
      ),
      t(
        "The release shows a strong quarter, but the midpoint of next quarter’s guidance is unchanged. The price moved further than the outlook.",
        "财报显示本季表现强劲，但下季收入指引的中值和上次持平。股价涨了，预期没变。",
      ),
      t(
        "Keep the growth assumption under review. Flag the next guidance update and check whether the midpoint changes.",
        "把增长假设留作待核实项。为下一次指引更新设置提醒，届时再比较中值。",
      ),
      [t("Revenue vs. estimate", "收入相对预期"), "+6.0%", t("Change in guidance", "指引变化"), "0.0%"],
      [
        t("Midpoint is raised", "指引中值上调"),
        t("The outlook has improved. The growth assumption now rests on the company’s own guidance.", "前景确实改善了。增长假设有了公司指引作依据。"),
        t("Midpoint stays flat", "指引中值持平"),
        t("Growth is still unproven. Keep the assumption flagged and wait for the next update.", "增长仍未得到证实。继续标记这条假设，等待下次更新。"),
      ],
    ],
    [
      "AMZN",
      "+7.54%",
      t("What drove the margin gain?", "利润率上升，靠的是什么？"),
      t(
        "Operating income jumps. You want to know if the retail business is becoming more profitable.",
        "营业利润大幅增长。你关心的是零售业务的盈利能力有没有改善。",
      ),
      t(
        "The segment table puts most of the gain in cloud services. Retail margins edged down as delivery costs rose.",
        "分部报表显示，大部分增长来自云服务。配送成本增加，零售利润率略有下降。",
      ),
      t(
        "Track fulfillment costs and retail margins separately at the next report before revising the retail thesis.",
        "下次财报分别核对履约成本和零售利润率，再决定是否调整对零售业务的判断。",
      ),
      [
        t("Group operating income", "集团营业利润"),
        "+18.0%",
        t("Retail margin", "零售利润率"),
        "4.1% → 3.9%",
      ],
      [
        t("Retail margin recovers", "零售利润率回升"),
        t("The retail thesis gains support. Note which line of the segment table changed.", "零售业务的判断得到支持。记下分部报表里是哪一项发生了变化。"),
        t("Retail margin slips again", "零售利润率再次下滑"),
        t("The gain still comes from cloud. Review the retail thesis before relying on it.", "增长仍然来自云服务。在依赖零售判断之前先复查它。"),
      ],
    ],
  ];
}

export function research({ t, stocks, icon }) {
  const steps = [
    t("The headline", "追踪消息"),
    t("The evidence", "核对证据"),
    t("Your next check", "复查判断"),
  ];
  return `<section class="wrap section research reveal" id="features" tabindex="-1">
    <header class="section-head">
      <div><p class="overline">QuantPixie Advisor</p><h2>${t("Follow the evidence.", "跟着证据，读懂变化。")}</h2></div>
      <p>${t("Pick a stock to see how Advisor tests a headline against the question behind your investment.", "选择一只股票，看看 Advisor 如何从一条新闻出发，检验你最初的投资判断。")}</p>
    </header>
    <div class="demo">
      <div class="demo-bar">
        <div class="switch" role="group" aria-label="${t("Choose an example", "选择案例")}">${stocks.map(([symbol], i) => `<button data-case="${i}" aria-pressed="${i === 1}">${symbol}</button>`).join("")}</div>
        <span class="caption">${t("Simulated example", "模拟案例")}</span>
      </div>
      <div aria-live="polite">${stocks
        .map(
          ([symbol, change, topic, news, evidence, next, metrics, outcomes], i) => `
        <article class="case" ${i !== 1 ? "hidden" : ""}>
          <div class="case-title">
            <p class="symbol">${symbol} <span>${change}</span></p>
            <h3>${topic}</h3>
            <dl>${[0, 2].map((j) => `<div><dt>${metrics[j]}</dt><dd>${metrics[j + 1]}</dd></div>`).join("")}</dl>
          </div>
          <div class="logic">${[news, evidence, next]
            .map(
              (body, j) => `<div>
            ${icon(["newspaper", "magnifying-glass", "bell"][j])}<h4>${steps[j]}</h4><p>${body}</p>
          </div>`,
            )
            .join("")}</div>
          <div class="branch" hidden><h4>${t("What would change your mind?", "什么结果会改变你的判断？")}</h4>
              <div class="switch" role="group" aria-label="${t("Outcome of the next check", "下次核对的结果")}">${[0, 2].map((j) => `<button data-outcome aria-pressed="false">${outcomes[j]}</button>`).join("")}</div>
              <p>${[1, 3].map((j) => `<span data-result hidden>${outcomes[j]}</span>`).join("")}<span class="hint">${t("Pick an outcome of the next check. The example is simulated.", "选一个下次核对的结果。示例为模拟内容。")}</span></p>
          </div>
        </article>`,
        )
        .join("")}</div>
    </div>
  </section>`;
}

export function gallery({ t, icon, lang, home }) {
  const views = [
    [
      "overview",
      t("Watchlist", "自选股"),
      t(
        "Scan your watchlist for upcoming events and changes in the research.",
        "在自选列表里查看待跟进的事件和最新研究结论。",
      ),
    ],
    [
      "stock",
      t("Stock research", "个股研究"),
      t(
        "Compare a stock’s price history with the plan and its conditions.",
        "把历史价格、计划和触发条件放在一起核对。",
      ),
    ],
    [
      "phone",
      t("Mobile", "移动端"),
      t("Review a stock’s plan from your phone.", "随时在手机上复查个股计划。"),
    ],
  ];
  return `<section id="views" class="section wrap gallery reveal">
    <p class="overline">${t("Inside Advisor", "走进 Advisor")}</p>
    <h2>${t("Your research desk, up close.", "一览你的研究台。")}</h2>
    <div class="switch" role="group" aria-label="${t("Product views", "产品界面")}">${views
      .map(
        ([, name], i) => `
      <button data-view="${i}" aria-pressed="${i === 0}">${name}</button>`,
      )
      .join("")}</div>
    ${views
      .map(
        ([id, name, caption], i) => `<figure ${i ? "hidden" : ""}>
      <button class="shot" data-zoom aria-label="${t("Enlarge", "放大查看")} · ${name}">
        ${["dark", "light"]
          .map((tone) => {
            const file = `/assets/${id}-${lang}-${tone}`;
            return id === "phone"
              ? `<img class="on-${tone}" loading="lazy" src="${file}.svg" alt="${caption}" width="${sizes.phone[0]}" height="${sizes.phone[1]}">`
              : `<picture class="on-${tone}"><source media="(max-width: 1060px)" srcset="${file}-compact.svg" width="${sizes.compact[0]}" height="${sizes.compact[1]}">
          <img loading="lazy" src="${file}.svg" alt="${caption}" width="${sizes.wide[0]}" height="${sizes.wide[1]}"></picture>`;
          })
          .join("")}
        <span>${icon("magnifying-glass-plus")}</span>
      </button>
      <figcaption>${caption} ${t("An illustration with simulated data.", "示意图，数据为模拟。")}</figcaption>
    </figure>`,
      )
      .join("")}
    <a class="text-link" href="${home}demo/">${t("Open the read-only dashboard", "进入只读研究台")}${icon("arrow-right")}</a>
    <dialog aria-label="${t("Product preview", "产品预览")}"><button class="icon-btn" aria-label="${t("Close", "关闭")}">${icon("x")}</button><div></div></dialog>
  </section>`;
}

export function questions({ t, home, icon }) {
  const qa = [
    [
      t("What does Advisor follow?", "Advisor 可以追踪什么？"),
      t(
        "It follows US stocks on your watchlist. It connects news and SEC filings to price action, options and financial statements. The assistant can look up evidence and draft changes. Its tools are read only.",
        "Advisor 跟踪你关注的美股，结合新闻、美国证交会文件、股价、期权和财报分析事件。助理可以查证消息、起草修改建议，所用工具只有读取权限。",
      ),
    ],
    [
      t("How current are the prices?", "行情有多及时？"),
      t(
        "Your provider and subscription determine the delay. Some feeds stream trades, others provide delayed or daily prices.",
        "行情时效取决于数据源和订阅方案，有的提供逐笔成交，有的仅提供延迟行情或每日收盘价。",
      ) + ` <a href="${home}sources/">${t("Compare data sources and brokers", "对比数据源和券商")}</a>`,
    ],
    [
      t("Can Advisor place an order?", "Advisor 能下单吗？"),
      t(
        "Order submission starts off. If you enable it, you must confirm an order at the time or approve the exact conditions of a supported step in advance. Check the evidence yourself. AI can be wrong.",
        "默认关闭下单。启用后，每笔订单都需要你当场确认，或事先确认受支持步骤的具体条件。AI 可能出错，请自己核实证据。",
      ),
    ],
    [
      t("Who can see my research?", "谁能看到我的研究？"),
      t(
        "Self hosted Advisor keeps its database on your machine or server. The model provider you configure may receive account and position context for analysis.",
        "自托管版的数据库保存在你的电脑或服务器上。你配置的模型服务可能收到分析所需的账户与持仓信息。",
      ),
    ],
    [
      t("What do I need to run it?", "如何开始使用？"),
      t(
        "The interactive example here runs without an account. Run Advisor locally on macOS, Windows or Linux. Demo mode works without broker or model keys.",
        "本页互动示例无需账号。可以在 macOS、Windows 或 Linux 上运行 Advisor。演示模式无需券商或模型密钥。",
      ) + ` <a href="${home}open-source/#get-started">${t("Setup guide", "部署指南")}</a>`,
    ],
  ];
  return `<section class="wrap section faq reveal" id="safety"><h2>${t("Good to know.", "常见问题")}</h2>
    <div>${qa.map(([q, a]) => `<details><summary>${q}${icon("plus")}</summary><p>${a}</p></details>`).join("")}</div></section>`;
}
