// Regenerate the share cards from the site artwork and typeface when the brand changes.
import { chromium } from "playwright";
import { readFileSync } from "node:fs";
import sharp from "sharp";
import { field } from "./hero.mjs";
import { symbol } from "./brand.mjs";

const font = readFileSync("node_modules/@fontsource-variable/geist/files/geist-latin-wght-normal.woff2");
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 630 } });
  for (const zh of [false, true]) {
    await page.setContent(`<!DOCTYPE html><html lang="${zh ? "zh-Hans" : "en"}"><meta charset="UTF-8">
      <style>
        @font-face{font-family:Geist;src:url(data:font/woff2;base64,${font.toString("base64")});font-weight:100 900}
        body {margin:0;background:#0a0c12;color:#f4f1ea;font:600 34px/1.04 Geist,"Noto Sans CJK SC",sans-serif;letter-spacing:-.04em}
        .field {position:absolute;width:100%;height:100%;inset:0;z-index:-1;color:#4f6bff;-webkit-mask-image:linear-gradient(90deg,#0003 16%,#000 56%)}
        .contours {stroke:currentColor}
        .trace,.grid {stroke:#f4f1ea;stroke-width:1.5}
        .grid {opacity:.13}
        i {position:absolute;width:12px;height:12px;margin:-9px;border:3px solid #0a0c12;border-radius:50%;background:#ffc533;box-shadow:0 0 0 1px #ffc533,0 0 18px #ffc533}
        main{margin:56px 64px}
        .brand {display:flex;align-items:center;gap:12px}
        .brand svg {width:48px;height:48px}
        p {color:#93a5ff;font-size:18px;letter-spacing:.12em;margin:104px 0 24px}
        h1 {font:600 76px/${zh ? 1.16 : 1.01} Geist,"Noto Sans CJK SC",sans-serif;letter-spacing:-.05em;margin:0}
      </style>
      ${field()}${[[810, 422], [1120, 252], [1310, 349]].map(([x, y]) => `<i style="left:${x / 14.4}%;top:${y / 9}%"></i>`).join("")}
      <main><div class="brand"><svg viewBox="0 0 40 40" fill="currentColor">${symbol()}</svg>QuantPixie</div>
        <p>${zh ? "AI 投资研究" : "AI INVESTMENT RESEARCH"}</p>
        <h1>${zh ? "看见市场<br>忽略的线索。" : "See what the<br>market misses."}</h1></main></html>`);
    await page.evaluate(() => document.fonts.ready);
    await sharp(await page.screenshot())
      .png({ palette: true, quality: 92, effort: 10 })
      .toFile("assets/social" + (zh ? "-zh" : "") + ".png");
  }
} finally {
  await browser.close();
}
