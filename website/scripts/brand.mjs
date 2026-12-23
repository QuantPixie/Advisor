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
    ["dark", t("On black", "黑底")],
    ["light", t("On white", "白底")],
  ];
  return `<p>${t(
    "A spark sits in the opening of the Q. Both always share one ink, black or white. On the homepage, light runs from the summit of a blue mountain to three outcomes. The summit is the news, and each path leads to what the plan says to do.",
    "字母 Q 的缺口里嵌着一点星芒，两者同为黑色，或同为白色。首页以蓝色粒子绘成一座山，山巅是即将到来的消息，三道光由此分开，各自通向一种应对。",
  )}</p>
    <div class="marks">${samples
      .map(
        ([mode, name]) => `<figure>
        <div class="lockup ${mode}"><img src="/assets/quantpixie-${mode}.svg" width="194" height="40" alt="QuantPixie"></div>
        <figcaption>${name} <a download href="/assets/quantpixie-${mode}.svg">${t("Download SVG", "下载 SVG")}</a></figcaption></figure>`,
      )
      .join("")}</div>
    <div class="downloads"><a download href="/assets/mark.svg">${t("Symbol", "图形")} · SVG</a>
      <a download href="/assets/icon-512.png">${t("App icon", "应用图标")} · PNG</a>
      <a download href="/assets/social${t("", "-zh")}.png">${t("Share card", "分享图")} · PNG</a></div>
    <section><h2>${t("Color and type", "色彩与字体")}</h2>
      <p>${t(
        "Blue marks the main action, and a lighter blue marks links on black. The wordmark stays in one color. A price change always carries a plus or minus sign, so its direction is clear without color.",
        "蓝色留给主要操作，黑底上的链接用浅蓝。字标只用黑白。涨跌数字都带正负号，不靠颜色也能分辨。",
      )}</p>
      <div class="swatches">${["000000", "ffffff", "285bf0", "91bcff"].map((hex) => `<span class="color-${hex}">#${hex.toUpperCase()}</span>`).join("")}</div>
      <p>${t(
        "Geist sets Latin text and figures. Chinese uses the system’s simplified Chinese sans serif. Scale the logo in proportion and leave at least a quarter of the symbol’s width clear on every side.",
        "西文和数字用 Geist，中文用系统自带的黑体。标志须等比缩放，四周至少留出图形宽度的四分之一。",
      )}</p></section>
    <section><h2>${t("Motion and access", "动效与操作")}</h2>
      <p>${t(
        "Light flows along the three paths, and the one to the chosen card is the brightest. It can be paused at any time. When the system asks for reduced motion, the picture stays still. The cards work by touch and by keyboard.",
        "光沿三条路流动，选中的一条最亮。动效随时可以暂停。系统开启“减少动态效果”后，画面默认静止。三张卡片都可以用触屏或键盘操作。",
      )}</p>
      <p class="note">${t("Use these assets to identify QuantPixie. The code license grants no trademark rights.", "这些素材供指称 QuantPixie 时使用。代码许可不授予商标权。")}${t(" ", "")}<a href="${home}terms/">${t("Terms of use", "使用说明")}</a></p></section>`;
}
