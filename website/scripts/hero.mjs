// A stylised price path drawn as a ridge. Each contour below it is the same path, smoothed
// and lowered a little further, and ends where it meets the ridge. It is an illustration
// and never a price feed. The pins in the stylesheet sit on three of these points.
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
const trace = "M" + path.map((p) => p.join(" ")).join("L");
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
export function field() {
  const grid = Array.from({ length: 8 }, (_, i) => `M${730 + i * 100} 128V812`).join("");
  return `<svg class="field" aria-hidden="true" viewBox="0 0 1440 900" preserveAspectRatio="none" fill="none">
    <linearGradient id="depth" x1="0" y1="0" x2="0" y2="1"><stop offset=".2" stop-color="currentColor" stop-opacity=".3"/><stop offset=".95" stop-color="currentColor" stop-opacity="0"/></linearGradient>
    <clipPath id="below"><path d="${trace}V900H0Z"/></clipPath>
    <path fill="url(#depth)" d="${trace}V900H0Z"/>
    <path class="grid" stroke-dasharray="2 7" d="${grid}"/>
    <g class="contours" clip-path="url(#below)">${contours()}</g>
    <path class="trace" d="${trace}"/></svg>`;
}
// A gold point walks the ridge. The build appends these keyframes to the stylesheet. They move
// a layer by transform and opacity alone, so the walk costs the main thread nothing.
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
    ${field()}<span class="glint"></span>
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
      <p class="overline">${t("AI investment research", "AI 投资研究")}</p>
      <h1 id="headline">${t("See what the<br>market misses.", "看见市场<br>忽略的线索。")}</h1>
      <p class="lede">${t("QuantPixie gives individual investors an AI research desk. Track market news, check it against filings and prices, and see when to rethink your plan.", "QuantPixie 为个人投资者打造 AI 研究台。追踪自选股动态，对照公告与行情，发现信息差，判断何时该调整投资计划。")}</p>
      <div class="entry">${action}<a class="text-link" href="${home}open-source/">${t("Run it locally", "本地运行")}</a></div>
    </div>
    <div class="legend"><a href="#features" class="scroll-cue">${icon("mouse-simple")}${t("Scroll to explore", "向下探索")}</a>
      <div><span>${t("Simulated market data", "模拟行情")}</span><button class="motion icon-btn" aria-label="${t("Pause motion", "暂停动效")}" data-on="${t("Play motion", "播放动效")}" data-off="${t("Pause motion", "暂停动效")}">${icon("pause", "fill")}${icon("play", "fill")}</button></div>
    </div>
  </div>
  </section>`;
}
