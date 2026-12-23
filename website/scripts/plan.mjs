// One example plan, complete without a live service. The outcomes stand in the order the app judges
// them (advisor/event_order.py): the one that sells, the one that does nothing, the one that buys.
import { buttons, company, figures, guidance, limits, outcomes, share, usd } from "./example.mjs";
import { guide, outside } from "./parts.mjs";

const { price, stop, shares, symbol } = company;
const { cut, raise, now } = figures;
// Three wordings the filing could carry. Which outcome each one means follows from its midpoint.
const said = { cut: guidance.after, keep: guidance.kept, raise: [4.8, 5.0] };
const middle = ([low, high]) => (low + high) / 2;

export function details(t) {
  const [low, high] = guidance.before;
  const billions = (n) => t(`$${n.toFixed(1)} billion`, `${Math.round(n * 10)} 亿美元`);
  const range = ([a, b]) => t(`$${a.toFixed(1)} to $${b.toFixed(1)} billion`, `${Math.round(a * 10)} 亿至 ${Math.round(b * 10)} 亿美元`);
  const quote = (key) => t(`Next-quarter revenue is expected to be ${range(said[key])}.`, `下季收入预计为 ${range(said[key])}。`);
  const verdict = (key, name) => t(`Midpoint ${billions(middle(said[key]))}. ${name}.`, `中值 ${billions(middle(said[key]))}，判为${name}。`);
  const names = outcomes(t);
  return {
    cut: {
      test: t(`The midpoint of next-quarter revenue guidance is below ${billions(low)}. The last guidance was ${range(guidance.before)}.`,
        `下季收入指引的中值低于 ${billions(low)}。上次给的指引是 ${range(guidance.before)}。`),
      quote: quote("cut"), verdict: verdict("cut", names.cut.name),
      checks: [
        t(`${shares} shares held, none tied up by open orders`, `持有 ${shares} 股，没有挂单占用`),
        t(`One third of the holding is ${cut.sold} shares`, `卖出三分之一，合 ${cut.sold} 股`),
        t(`${cut.left} shares stay, with the stop still at ${usd(stop)}`, `余下 ${cut.left} 股，止损价仍是 ${usd(stop)}`),
      ],
      order: [
        [t("Order", "订单"), t(`Sell ${cut.sold} ${symbol}`, `卖出 ${symbol} ${cut.sold} 股`)],
        [t("Limit price", "限价"), usd(cut.limit)],
        [t("Proceeds, about", "约收回"), usd(cut.proceeds)],
        [t("Good for", "有效期"), t("The day", "当日有效")],
      ],
      caution: t("The release comes after the close, so the order waits for the next session. If the price never reaches the limit, it does not fill.",
        "财报在收盘后公布，订单要等下一个交易时段才可能成交。价格低于限价，便不会卖出。"),
    },
    keep: {
      test: t(`The midpoint lands between ${billions(low)} and ${billions(high)}, the range the company already gave.`,
        `中值落在 ${billions(low)}至 ${billions(high)}之间，与上次的指引相当。`),
      quote: quote("keep"), verdict: verdict("keep", names.keep.name),
      checks: [
        t("The size and the stop stay as they are", "仓位和止损价都不变"),
        t("Two weeks later the full quarterly report is checked against the plan", "两周后，再拿季报全文对照这份计划"),
      ],
    },
    raise: {
      test: t(`The midpoint is above ${billions(high)}.`, `下季收入指引的中值高于 ${billions(high)}。`),
      quote: quote("raise"), verdict: verdict("raise", names.raise.name),
      checks: [
        t(`${raise.after} shares would be worth ${usd(raise.value, 0)}, or ${share(raise.value)} of the account. The ceiling is ${limits.ceiling * 100}%`,
          `买入后共 ${raise.after} 股，值 ${usd(raise.value, 0)}，占账户 ${share(raise.value)}，上限为 ${limits.ceiling * 100}%`),
        t(`A fall to the stop would cost about ${usd(raise.loss, 0)}, or ${share(raise.loss)} of the account. The ceiling is ${limits.risk * 100}%`,
          `若跌到止损价，约亏 ${usd(raise.loss, 0)}，占账户 ${share(raise.loss)}，上限为 ${limits.risk * 100}%`),
        t("One more share would break the position ceiling", "再多买一股，仓位便会超过上限"),
      ],
      order: [
        [t("Order", "订单"), t(`Buy ${raise.add} ${symbol}`, `买入 ${symbol} ${raise.add} 股`)],
        [t("Limit price", "限价"), usd(raise.limit)],
        [t("Cost, about", "约需"), usd(raise.cost)],
        [t("Good for", "有效期"), t("The day", "当日有效")],
      ],
      caution: t("The release comes after the close, so the order waits for the next session. If the stock opens above the limit, it does not chase.",
        "财报在收盘后公布，订单要等下一个交易时段才可能成交。开盘价若高于限价，不追。"),
    },
  };
}

function ticket(ctx, key, detail) {
  const { t, icon } = ctx, label = buttons(t);
  if (!detail.order) return `<p class="rest">${icon("hand-palm")}${t("Nothing to send. Sitting tight is part of the plan too.", "没有订单要发。按兵不动，也在计划之中。")}</p>`;
  return `<div class="ticket" data-step="0"><dl>${detail.order.map(([name, value]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join("")}</dl>
        <p class="caution">${detail.caution}</p>
        <div class="acts"><button type="button" class="button" data-next>${label.check}</button><span class="muted">${label.adjust}</span><span class="muted">${label.skip}</span></div>
        <div class="acts" hidden><p>${t("The account and the quote have been checked again. One more click would send it.", "账户和报价已重新核对，再点一次才会提交。")}</p><button type="button" class="button" data-next>${label.confirm}</button></div>
        <div class="acts done" hidden><p role="status">${t(
          "The example ends here and no order was sent. In real use this step checks the account and the quote once more and submits only if both pass.",
          "示例到此为止，没有订单发出。真正使用时，这一步会再次核对账户和报价，通过了才提交。",
        )}</p><button type="button" class="text-link" data-again>${t("Start over", "从头再看")}</button></div></div>`;
}

// A price scale with the four levels the plan names. Positions are plain SVG percentages, because
// the site's policy allows no inline styles.
function scale({ t }) {
  const [from, to] = [stop - 3, raise.limit + 3];
  const at = (value) => `${(((value - from) / (to - from)) * 100).toFixed(2)}%`;
  const marks = [
    ["stop", stop, t("Stop. Sell everything", "止损价，全部卖出")], ["cut", cut.limit, t("Limit if guidance is cut", "指引下调时的卖出限价")],
    ["now", price, t("Price now", "现价")], ["raise", raise.limit, t("Limit if guidance is raised", "指引上调时的买入限价")],
  ];
  return `<figure class="scale"><svg aria-hidden="true" width="100%" height="28"><line class="rail" x1="0" x2="100%" y1="14" y2="14"/>
      <line class="risk" x1="${at(stop)}" x2="${at(price)}" y1="14" y2="14"/>${marks.map(([key, value]) => `<circle class="${key}" cx="${at(value)}" cy="14" r="${key === "now" ? 8 : 6}"/>`).join("")}</svg>
      <ol role="list">${marks.map(([key, value, name]) => `<li class="${key}"><strong>${usd(value)}</strong>${name}</li>`).join("")}</ol></figure>`;
}

export function planPage(ctx) {
  const { t, icon, home } = ctx;
  const cards = outcomes(t), detail = details(t);
  const brief = [
    [t("Right now", "现在"), t("Nothing to do", "无须操作"), ""],
    [t("Waiting for", "在等"), t("Quarterly earnings", "季度财报"), t("Thursday, after the close", "周四收盘后公布")],
    [t("If it falls to the stop", "若跌到止损价"), t(`About ${usd(now.loss, 0)} lost`, `约亏 ${usd(now.loss, 0)}`), t(`${share(now.loss)} of the account`, `占账户 ${share(now.loss)}`)],
  ];
  const cases = ["cut", "keep", "raise"].map((key) => {
    const o = cards[key], d = detail[key];
    return `<article class="case" data-outcome="${key}"${key === "cut" ? " data-on" : ""}>
      <h2><button class="pick" type="button" aria-expanded="true" aria-controls="case-${key}"><span class="name">${o.name}</span><span class="odds"><span class="keep">${t("AI estimate", "AI 估计")}</span> ${o.odds}%</span>
        <strong>${o.act}</strong><span class="limit">${o.limit}${o.asks ? `<i>${o.asks}</i>` : ""}</span>${icon("caret-down")}</button></h2>
      <div class="detail" id="case-${key}">
        <section><h3>${t("How it is judged", "如何判定")}</h3><p>${d.test}</p>
          <blockquote><p>${t("If the filing reads", "假如公告写着")}</p>${t(`“${d.quote}”`, `“${d.quote}”`)}<footer><cite>${t("Company 8-K, exhibit 99.1", "公司 8-K，附件 99.1")}</cite><b>${d.verdict}</b></footer></blockquote></section>
        <section><h3>${t("What the rules check", "规则核对")}</h3><ul role="list">${d.checks.map((line) => `<li>${icon("check")}${line}</li>`).join("")}</ul></section>
        <section><h3>${t("Order preview", "订单预览")}</h3>${ticket(ctx, key, d)}</section>
      </div></article>`;
  }).join("");
  return `<div class="wrap plan">
    <header><p class="overline">${t("Example plan", "示例计划")}<i></i>${t("Fictional company and figures", "虚构公司，数字均为模拟")}</p>
      <h1>${t("One plan. Three outcomes.", "一份计划，三种应对。")}</h1>
      <p class="holding"><b>${symbol}</b>${t(`${shares} shares held in a ${usd(company.equity, 0)} account, now at ${usd(price)}`, `账户共 ${usd(company.equity, 0)}，持有 ${shares} 股，现价 ${usd(price)}`)}</p></header>
    <dl class="brief">${brief.map(([name, value, note]) => `<div><dt>${name}</dt><dd>${value}${note && `<small>${note}</small>`}</dd></div>`).join("")}</dl>
    <div class="cases">${cases}</div>
    <p class="note">${t("The odds are the AI’s own estimate, there for you to weigh. The rules work out the share counts from the position and loss ceilings.", "概率是 AI 的估计，供你权衡。股数由规则按仓位和亏损的上限算出。")}${t(` Every order in this example waits for you to check and confirm it. The professional page lists <a href="${home}pro/#beta">which filings can trigger an order signed in advance</a>.`,
        `示例里的订单，都要由你核对之后当场确认。<a href="${home}pro/#beta">哪些公告可以触发事先签好的订单</a>，专业页另有说明。`)}</p>
  </div>
  <section class="wrap section levels"><header class="head"><h2>${t("Four prices to know.", "四个价位，一目了然。")}</h2><p>${t(
    "Each one comes with an action. Between them, you wait.",
    "每个价位各有对应的操作。未到之前，只管等。",
  )}</p></header>${scale(ctx)}</section>
  <section class="wrap section leave"><header class="head"><h2>${t("The way out is written first.", "未谋进，先谋退。")}</h2><p>${t(
    "When to leave and when to think again were both on paper before the first share was bought.",
    "何时离场，何时重新研判，买入之前便已写明。",
  )}</p></header>
    <div class="exits"><article>${icon("arrow-down-right")}<h3>${t(`The price falls to ${usd(stop)}`, `股价跌到 ${usd(stop)}`)}</h3><p>${t(
      "Sell every remaining share. The dashboard alerts you when it happens, or you can sign this order in advance.",
      "剩下的股份全部卖出。到价时看板会提醒你，也可以事先签好这一笔。",
    )}</p></article>
    <article>${icon("scales")}<h3>${t("The reason for owning it is gone", "买入的理由不复成立")}</h3><p>${t(
      "The largest customer declines to renew. Once that is confirmed, buys still waiting are withdrawn and the stock is analyzed again.",
      "最大的客户不再续约。消息一经证实，待买的步骤随即撤下，这只股票重新研判。",
    )}</p></article></div></section>
  <section class="closing"><div class="wrap"><h2>${t("Now with real stocks.", "再看真实的股票。")}</h2><p>${t(
    "Nothing on this page sent an order. The live demo shows saved research on real companies, and you can look around without an account.",
    "这一页没有发出任何订单。在线演示里是真实公司的存档研判，无须注册即可浏览。",
  )}</p><div class="entry"><a class="button" href="${home}demo/">${t("Open the live demo", "打开在线演示")}${icon("arrow-right")}</a><a class="button ghost" href="${home}download/">${icon("download-simple")}${t("Download free", "免费下载")}</a></div>
    <p class="after">${outside(icon, guide(t, "workflow"), t("How a plan is written and checked", "计划怎样写成，又怎样核对"))}</p></div></section>`;
}
