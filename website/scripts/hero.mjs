import { buttons, company, outcomes } from "./example.mjs";

// Contour lines for the inner pages and the closing section, from one fictional price path.
const path = [
  [0, 727], [220, 747], [340, 705], [496, 744], [560, 665], [621, 691], [710, 611], [763, 544],
  [793, 554], [810, 422], [834, 439], [866, 471], [919, 426], [978, 521], [1016, 426], [1062, 299],
  [1120, 252], [1149, 285], [1191, 267], [1258, 452], [1310, 349], [1340, 383], [1375, 553], [1450, 465],
];
function ridge(x) {
  const i = Math.max(1, path.findIndex(([px]) => px >= Math.min(1450, Math.max(0, x))));
  const [left, y] = path[i - 1], [right, y2] = path[i];
  return y + ((Math.min(1450, Math.max(0, x)) - left) / (right - left)) * (y2 - y);
}
export function contours() {
  let lines = "";
  for (let k = 1; k <= 20; k++) {
    const reach = 10 + k * 11, drop = k * 15 + k * k * 1.3;
    let d = "";
    for (let x = 0; x <= 1440; x += 24) {
      let y = 0;
      for (let s = -4; s <= 4; s++) y += ridge(x + (s * reach) / 4) / 9;
      y += drop + k * 1.4 * Math.sin(x * 0.006 * (1 + k / 9) + k);
      d += (x ? "L" : "M") + x + " " + Math.round(y);
    }
    lines += `<path d="${d}" opacity="${(1 - k * 0.042).toFixed(2)}"/>`;
  }
  return lines;
}

// The summit is one coming earnings release. assets/home.js draws a path from it to each card, so
// the cards read in full without the script and only the light between them is missing.
export function hero({ t, icon, home }) {
  const cards = outcomes(t), label = buttons(t);
  const card = ([key, o]) => `<article class="outcome" data-outcome="${key}"${key === "cut" ? " data-on" : ""}>
      <button class="pick" aria-pressed="${key === "cut"}"><span class="name">${o.name}</span><span class="odds"><span class="keep">${t("AI estimate", "AI 估计")}</span> ${o.odds}%</span>
        <strong>${o.act}</strong><span class="limit">${o.limit}${o.asks ? `<i>${o.asks}</i>` : ""}</span></button>
      <div class="slip"><div><p>${o.note}</p>${o.asks ? `<div class="keys" aria-hidden="true"><b>${label.check}</b><span>${label.skip}</span></div>` : ""}</div></div>
    </article>`;
  return `<section class="hero" aria-labelledby="headline">
    <div class="scene">
      <picture class="ridge"><source media="(max-width: 860px)" srcset="/assets/range-sm.webp">
        <img alt="" width="2880" height="1800" fetchpriority="high" src="/assets/range.webp"></picture>
      <canvas aria-hidden="true"></canvas>
      <div class="event"><span class="flag"><b>${company.symbol}</b>${t("Earnings on Thursday", "周四公布财报")}</span><i></i></div><span class="beacon"></span>
      <div class="outcomes" role="group" aria-label="${t("Three possible outcomes and what the plan does in each", "三种可能的结果，以及计划中的应对")}">${Object.entries(cards).map(card).join("")}</div>
    </div>
    <div class="wrap intro">
      <p class="overline">${t("AI drafts<i></i>Rules check<i></i>You decide", "AI 起草<i></i>规则把关<i></i>由你定夺")}</p>
      <h1 id="headline">${t("Know your move<br>before the news.", "消息未至，<br>成竹在胸。")}</h1>
      <p class="lede">${t(
        "QuantPixie watches the US stocks you follow. Before an earnings report or a filing comes out, your plan already lists the likely outcomes and what to do about each. When the news lands, you know whether to buy, sell or sit tight.",
        "QuantPixie 替你留意自选的美股。财报、公告尚未公布，几种可能的结果和应对已写进计划。待消息落定，该买、该卖还是按兵不动，都有章可循。",
      )}</p>
      <div class="entry"><a class="button start" href="${home}plan/">${t("See a full plan", "看一份完整计划")}${icon("arrow-right")}</a><a class="button ghost" href="${home}download/">${icon("download-simple")}${t("Download free", "免费下载")}</a></div>
      <p class="trust"><span>${t("Free and open source", "开源免费")}</span><span>${t("No sign-up for the demo", "演示无须注册")}</span><span>macOS · Windows · Linux</span></p>
    </div>
    <div class="wrap legend"><span>${t("Fictional company. Prices and odds are simulated.", "虚构公司，价格与概率均为模拟")}</span>
      <button class="motion icon-btn" aria-label="${t("Pause motion", "暂停动效")}" data-on="${t("Play motion", "播放动效")}" data-off="${t("Pause motion", "暂停动效")}">${icon("pause", "fill")}${icon("play", "fill")}</button></div>
  </section>`;
}
