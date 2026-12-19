import { readFileSync } from "node:fs";

// The outlined wordmark uses the same Geist 650, -0.055em tracking as the header.
function paths(name) {
  const svg = readFileSync("assets/" + name + ".svg", "utf8");
  return svg.slice(svg.indexOf("<path"), svg.indexOf("</svg>")).trim();
}
// The Q keeps the colour of the text around it. Only the spark is gold.
export const symbol = (spark = "#ffc533") => paths("mark").replace(/<path (?![^]*<path )/, `<path fill="${spark}" `);
export function lockup(dark) {
  const text = dark ? "#f4f1ea" : "#0b0e14";
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1164" height="240" viewBox="0 0 194 40" role="img" aria-label="QuantPixie">
  <g fill="${text}">${symbol(dark ? "#ffc533" : "#a86b00")}</g>
  <g transform="translate(50 5) scale(.03)" fill="${text}">${paths("wordmark")}</g>
</svg>`;
}

export function brandPage({ t, home }) {
  const samples = [
    ["dark", t("On ink", "墨色背景")],
    ["light", t("On warm white", "温白背景")],
  ];
  return `<p>${t("The spark opens a gap in the Q. On the homepage a price path becomes a ridge with contour lines beneath it, and each gold point invites you to stop and check the evidence.", "字母 Q 留出一道缺口，容纳一颗星芒。首页把行情轨迹画成山脊，下方是逐层展开的等高线，金色节点标出值得停下来核实的消息。")}</p>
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
      <p>${t("Gold marks a point of interest and nothing else. Ultramarine carries structure, links and the primary action. Ink and warm white set the page. Pair every price change with a sign so its direction is clear without color.", "金色只用来标示关键线索。群青承担结构、链接和主要操作，墨色与温白构成页面底色。涨跌数据始终同时显示正负号，确保不依赖颜色也能读懂方向。")}</p>
      <div class="swatches">${["ffc533", "3d55f0", "0a0c12", "f6f3ec"].map((hex) => `<span class="color-${hex}">#${hex.toUpperCase()}</span>`).join("")}</div>
      <p>${t("Geist sets the Latin text and figures. Use the system’s simplified Chinese sans serif for Chinese. Keep the logo proportions fixed and leave a quarter of the symbol’s width clear on all sides.", "拉丁字母和数字使用 Geist，中文优先使用系统简体中文无衬线字体。标志等比缩放，四周留出至少四分之一图形宽度的空间。")}</p></section>
    <section><h2>${t("Motion and access", "动效与交互")}</h2>
      <p>${t("A pulse marks an interactive event and a gold point walks the price path. Interface elements settle in half a second. When reduced motion is on, the scene stays still and all three examples remain available by touch or keyboard.", "脉冲用于标记可互动的事件，一点金光沿行情轨迹行进。界面位移在半秒内减速停稳。启用减少动态效果时，山脊保持静止，三个案例仍可用触控或键盘访问。")}</p>
      <p class="note">${t("Use these assets to identify QuantPixie. The code license grants no trademark rights.", "这些素材用于识别 QuantPixie，代码许可不授予商标权。")} <a href="${home}terms/">${t("Usage terms", "使用说明")}</a></p></section>`;
}
