// Draw the share cards again from the site's artwork, typeface and example when any of them changes.
import { chromium } from "playwright";
import { readFileSync } from "node:fs";
import sharp from "sharp";
import { symbol } from "./brand.mjs";
import { company, outcomes } from "./example.mjs";
import { terrain } from "./terrain.mjs";

const font = readFileSync("node_modules/@fontsource-variable/geist/files/geist-latin-wght-normal.woff2");
const range = await (await terrain()).resize(1440).webp({ quality: 92 }).toBuffer();
// The summit sits at 55.2% and 44.4% of the artwork, as on the homepage.
const summit = [664, 300], left = 884, rows = [122, 312, 500];
let seed = 7;
const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
const paths = rows.map((y) => {
  const [x, top] = summit, span = left - x;
  return [[x, top], [x + span * 0.42, top + (y - top) * 0.04], [x + span * 0.5, y], [left, y]];
});
const along = (points, at) => {
  const u = 1 - at, weights = [u ** 3, 3 * u * u * at, 3 * u * at * at, at ** 3];
  return [0, 1].map((axis) => points.reduce((sum, point, i) => sum + point[axis] * weights[i], 0));
};
const light = (chosen) => paths.map((points, i) => {
  const d = `M${points[0]}C${points.slice(1).join(" ")}`, power = i === chosen ? 1 : 0.4;
  const dots = Array.from({ length: 170 }, () => {
    const at = random(), [x, y] = along(points, at), off = (random() + random() + random() - 1.5) * 26 * Math.sin(Math.PI * at);
    return `<circle cx="${x.toFixed(1)}" cy="${(y + off).toFixed(1)}" r="${(0.5 + random() ** 4 * 2.2).toFixed(2)}" opacity="${(power * (0.3 + random() * 0.7)).toFixed(2)}"/>`;
  }).join("");
  return [[12, 0.08], [5, 0.2], [1.8, 0.95]].map(([width, alpha]) =>
    `<path d="${d}" stroke="url(#ray)" stroke-width="${width}" opacity="${alpha * power}" fill="none"/>`).join("") + dots;
}).join("");

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 630 } });
  for (const zh of [false, true]) {
    const t = (en, zhText) => (zh ? zhText : en);
    const cards = Object.entries(outcomes(t));
    const chosen = cards.findIndex(([key]) => key === "cut");
    await page.setContent(`<!DOCTYPE html><html lang="${t("en", "zh-Hans")}"><meta charset="UTF-8">
      <style>
        @font-face { font-family: Geist; src: url(data:font/woff2;base64,${font.toString("base64")}); font-weight: 100 900; }
        body { margin: 0; background: #000; color: #fff; font: 500 20px/1.4 Geist, "Noto Sans CJK SC", sans-serif; overflow: hidden; }
        .range, svg.light { position: absolute; }
        .range { width: 1440px; height: 900px; left: ${summit[0] - 1440 * 0.552}px; top: ${summit[1] - 900 * 0.444}px; }
        svg.light { inset: 0; }
        .beacon { position: absolute; left: ${summit[0] - 9}px; top: ${summit[1] - 9}px; width: 12px; height: 12px; border: 3px solid #000; border-radius: 50%; background: #fff; box-shadow: 0 0 0 1px #93c9ff, 0 0 30px 8px #93c9ff99; }
        .flag { position: absolute; left: ${summit[0]}px; top: ${summit[1] - 98}px; transform: translateX(-50%); padding: 7px 14px; border: 1px solid #5d5f66; border-radius: 12px; background: #000d; font-size: 17px; white-space: nowrap; }
        .flag b { color: #91bcff; margin-right: 8px; }
        .flag::after { content: ""; position: absolute; left: 50%; top: 100%; width: 1px; height: 50px; background: linear-gradient(#93c9ff, #93c9ff55); }
        main { position: absolute; inset: 52px auto 52px 60px; display: flex; flex-direction: column; }
        .brand { display: flex; align-items: center; gap: 12px; font-size: 34px; font-weight: 650; letter-spacing: -.055em; }
        .brand svg { width: 46px; height: 46px; }
        h1 { font: 600 ${t("61px/1.06", "92px/1.16")} Geist, "Noto Sans CJK SC", sans-serif; letter-spacing: -.05em; margin: auto 0 18px; }
        .steps { display: flex; align-items: center; gap: 12px; color: #91bcff; font-size: 22px; font-weight: 550; margin: 0; }
        .steps i { width: 24px; height: 1px; background: currentColor; opacity: .5; }
        .fact { margin: auto 0 0; color: #c4c6cc; font-size: 21px; }
        .example { position: absolute; right: 58px; bottom: 26px; margin: 0; color: #9c9faa; font-size: 15px; }
        article { position: absolute; left: ${left}px; width: 258px; box-sizing: border-box; padding: 14px 20px 16px; border: 1px solid #45474e; border-radius: 16px; background: #07080be6; transform: translateY(-50%); }
        article.on { border-color: #fff; box-shadow: 0 0 0 1px #fff, 0 0 60px #285bf099; background: #0b0e17; }
        article span { display: block; color: #91bcff; font-size: 17px; }
        article strong { display: block; font-size: 25px; font-weight: 600; letter-spacing: -.035em; line-height: 1.35; white-space: nowrap; }
        article small { color: #c4c6cc; font-size: 17px; }
      </style>
      <img class="range" src="data:image/webp;base64,${range.toString("base64")}">
      <svg class="light" width="1200" height="630" fill="#d5e9ff"><defs><linearGradient id="ray" gradientUnits="userSpaceOnUse" x1="${summit[0]}" x2="${left}" y1="0" y2="0"><stop stop-color="#fff"/><stop offset=".35" stop-color="#7db4ff"/><stop offset="1" stop-color="#d5e9ff"/></linearGradient></defs>${light(chosen)}</svg>
      <div class="flag"><b>${company.symbol}</b>${t("Earnings on Thursday", "周四公布财报")}</div><div class="beacon"></div>
      ${cards.map(([, o], i) => `<article class="${i === chosen ? "on" : ""}" style="top:${rows[i]}px"><span>${o.name}</span><strong>${o.act}</strong><small>${o.limit}</small></article>`).join("")}
      <main><div class="brand"><svg viewBox="0 0 40 40" fill="currentColor">${symbol()}</svg>QuantPixie</div>
        <h1>${t("Know your move<br>before the news.", "消息未至，<br>成竹在胸。")}</h1>
        <p class="steps">${t("AI drafts<i></i>Rules check<i></i>You decide", "AI 起草<i></i>规则把关<i></i>由你定夺")}</p>
        <p class="fact">${t("Free, open-source AI research for US stocks", "开源免费的美股 AI 投研工具")}</p></main>
      <p class="example">${t("Fictional company, simulated figures", "虚构公司，数字均为模拟")}</p></html>`);
    await page.evaluate(() => Promise.all([document.fonts.ready, document.images[0].decode()]));
    await sharp(await page.screenshot())
      .png({ palette: true, quality: 92, effort: 10 })
      .toFile("assets/social" + t("", "-zh") + ".png");
  }
} finally {
  await browser.close();
}
