// A fictional price path shared by the candles, particles and moving point.
// The same coordinates locate the three interactive examples in the stylesheet.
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
// Batch each side of the candle bodies into a single path. The wicks run
// underneath, so the hollow body can be read even on the brightest peaks.
export function candles() {
  let wicks = "", rising = "", falling = "", previous = ridge(0);
  for (let x = 4; x < 1440; x += 9) {
    const close = Math.round(ridge(x) + 13 * Math.cos(x * 0.54));
    const open = Math.round(previous + 4 * Math.sin(x));
    const y = Math.min(open, close), h = Math.max(3, Math.abs(close - open));
    const tick = Math.round(8 + Math.sin(11 * x) * 6);
    wicks += `M${x} ${y - tick}v${h + tick * 2 + 4}`;
    const body = `M${x - 2.5} ${y}h5v${h}h-5Z`;
    if (close >= open) falling += body;
    else rising += body;
    previous = close;
  }
  const grid = Array.from({ length: 8 }, (_, i) => `M${730 + i * 100} 128V812`).join("");
  return `<svg class="candles" aria-hidden="true" viewBox="0 0 1440 900" preserveAspectRatio="none" stroke="currentColor">
    <path class="grid" stroke-dasharray="2 7" d="${grid}"/>
    <path d="${wicks}"/><path class="rise" d="${rising}"/><path class="fall" d="${falling}"/>
  </svg>`;
}

// Three small drifting layers avoid a per-frame canvas redraw on mobile.
export function particles() {
  const dots = ["", "", ""];
  for (let i = 0; i < 480; i++) {
    const x = 600 + (i * 317) % 840;
    const y = Math.round(ridge(x) - 25 + 74 * Math.sin(i * 52.1));
    dots[i % 3] += `M${x} ${y}h.1`;
  }
  return `<svg class="particles" aria-hidden="true" viewBox="0 0 1440 900" preserveAspectRatio="none"
    stroke="currentColor" stroke-linecap="round">${dots.map((d) => `<path d="${d}"/>`).join("")}</svg>`;
}

// The price cursor follows the same path at constant speed.
export function travel() {
  let total = 0;
  const lengths = path.map(([x, y], i) => (total += i ? Math.hypot(x - path[i - 1][0], y - path[i - 1][1]) : 0));
  const frames = path.map(([x, y], i) => {
    const opacity = Math.min(1, Math.max(0, (x - 300) / 400)).toFixed(2);
    return `${((lengths[i] / total) * 100).toFixed(2)}%{transform:translate(${(x / 14.4).toFixed(2)}%,${(y / 9).toFixed(2)}%);opacity:${opacity}}`;
  });
  return `@keyframes travel{${frames.join("")}}\n`;
}

export function hero({ t, icon, action, stocks, home }) {
  return `<section class="hero" aria-labelledby="headline">
  <div class="scene">
    <picture>
      <source media="(max-width: 840px)" srcset="/assets/range-sm.webp">
      <img alt="" width="2880" height="1800" fetchpriority="high" src="/assets/range.webp">
    </picture>
    ${candles()}${particles()}<span class="glint"></span>
    ${stocks
      .map(
        ([ticker, change, topic], i) =>
          `<a class="pin pin-${i}" href="#features" data-stock="${i}" aria-label="${ticker} ${change} · ${t("Explore simulated event", "查看模拟事件")} · ${topic}">
      <span class="flag">${ticker} <span>${change}</span></span><span class="ask">${topic}</span><span class="stem"></span><span class="beacon"></span></a>`,
      )
      .join("")}
  </div>
  <div class="wrap hero-inner">
    <div class="intro">
      <p class="overline"><span class="signal" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>${t("AI investment research", "AI 投资研究")}</p>
      <h1 id="headline">${t("See what the<br>market misses.", "看见市场<br>忽略的线索。")}</h1>
      <p class="lede">${t("QuantPixie gives individual investors an AI research desk. Check the news against filings and prices, spot what changed, and decide when to revisit your plan.", "QuantPixie 是个人投资者的 AI 投研台。它追踪自选股新闻，核对公告与行情，帮你发现信息差，判断何时调整计划。")}</p>
      <div class="entry">${action}<a class="text-link" href="${home}open-source/">${t("Run locally", "本地部署")}${icon("arrow-up-right")}</a></div>
    </div>
    <div class="legend"><a href="#features" class="scroll-cue">${icon("mouse-simple")}${t("Scroll to explore", "向下探索")}</a>
      <div><span>${t("Simulated market data", "模拟行情")}</span><button class="motion icon-btn" aria-label="${t("Pause motion", "暂停动效")}" data-on="${t("Play motion", "播放动效")}" data-off="${t("Pause motion", "暂停动效")}">${icon("pause", "fill")}${icon("play", "fill")}</button></div>
    </div>
  </div>
  </section>`;
}
