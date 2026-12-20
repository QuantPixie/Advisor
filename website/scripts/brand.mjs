import { readFileSync } from "node:fs";

// The outlined wordmark uses the same Geist 650, -0.055em tracking as the header.
function paths(name) {
  const svg = readFileSync("assets/" + name + ".svg", "utf8");
  return svg.slice(svg.indexOf("<path"), svg.indexOf("</svg>")).trim();
}
// The spark and Q always share one ink, including in the downloadable outlines.
export const symbol = () => paths("mark");
export function lockup(dark) {
  const text = dark ? "#ffffff" : "#000000";
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1164" height="240" viewBox="0 0 194 40" role="img" aria-label="QuantPixie">
  <g fill="${text}">${symbol()}</g>
  <g transform="translate(50 5) scale(.03)" fill="${text}">${paths("wordmark")}</g>
</svg>`;
}

export function brandPage({ t, home }) {
  const samples = [
    ["dark", t("On black", "黑色背景")],
    ["light", t("On white", "白色背景")],
  ];
  return `<p>${t("A spark sits in the opening of the Q. The two shapes always share the same black or white. On the homepage, candlesticks follow a mountain of blue particles. Each marker opens a research question.", "星芒嵌入字母 Q 的缺口，两者始终同为黑色或白色。首页的 K 线沿着蓝色粒子组成的山脊展开，每个标记都对应一个值得追问的研究问题。")}</p>
    <div class="marks">${samples
      .map(
        ([mode, name]) => `<figure>
        <div class="lockup ${mode}"><img src="/assets/quantpixie-${mode}.svg" width="194" height="40" alt="QuantPixie"></div>
        <figcaption>${name} <a download href="/assets/quantpixie-${mode}.svg">${t("Download SVG", "下载 SVG")}</a></figcaption></figure>`,
      )
      .join("")}</div>
    <div class="downloads"><a download href="/assets/mark.svg">${t("Monochrome symbol", "单色图形")} · SVG</a>
      <a download href="/assets/icon-512.png">${t("App icon", "品牌图标")} · PNG</a>
      <a download href="/assets/social${t("", "-zh")}.png">${t("Social card", "分享卡片")} · PNG</a></div>
    <section><h2>${t("Color and type", "色彩与字体")}</h2>
      <p>${t("Use blue for primary actions and a lighter blue for links on black. Keep the wordmark monochrome. Pair price changes with a sign so the direction is clear without color.", "蓝色用于主要操作，黑色背景上的链接使用浅蓝。标志和字标始终保持单色。涨跌幅同时标注正负号，确保不依赖颜色也能读懂方向。")}</p>
      <div class="swatches">${["000000", "ffffff", "285bf0", "91bcff"].map((hex) => `<span class="color-${hex}">#${hex.toUpperCase()}</span>`).join("")}</div>
      <p>${t("Geist sets the Latin text and figures. Use the system’s simplified Chinese sans serif for Chinese. Keep the logo proportions fixed and leave a quarter of the symbol’s width clear on all sides.", "拉丁字母和数字使用 Geist，中文优先使用系统简体中文无衬线字体。标志等比缩放，四周留出至少四分之一图形宽度的空间。")}</p></section>
    <section><h2>${t("Motion and access", "动效与交互")}</h2>
      <p>${t("A point traces the price path as particles rise from the ridge. Pause the scene at any time. With reduced motion on, the illustration stays still. All three research examples work by touch or keyboard.", "光点沿 K 线移动，粒子从山脊升起。动效可以随时暂停，开启减少动态效果后画面默认静止。三个研究案例都支持触控和键盘操作。")}</p>
      <p class="note">${t("Use these assets to identify QuantPixie. The code license grants no trademark rights.", "这些素材用于识别 QuantPixie，代码许可不授予商标权。")} <a href="${home}terms/">${t("Usage terms", "使用说明")}</a></p></section>`;
}
