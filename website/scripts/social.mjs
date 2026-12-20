// Regenerate the share cards from the site artwork and typeface when the brand changes.
import { chromium } from "playwright";
import { readFileSync } from "node:fs";
import sharp from "sharp";
import { candles } from "./hero.mjs";
import { terrain } from "./terrain.mjs";
import { symbol } from "./brand.mjs";

const font = readFileSync("node_modules/@fontsource-variable/geist/files/geist-latin-wght-normal.woff2");
const range = await (await terrain()).resize(1920).webp({ quality: 92 }).toBuffer();
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 630 } });
  for (const zh of [false, true]) {
    await page.setContent(`<!DOCTYPE html><html lang="${zh ? "zh-Hans" : "en"}"><meta charset="UTF-8">
      <style>
        @font-face{font-family:Geist;src:url(data:font/woff2;base64,${font.toString("base64")});font-weight:100 900}
        body {margin:0;background:#000;color:#fff;font:600 34px/1.04 Geist,"Noto Sans CJK SC",sans-serif;letter-spacing:-.04em}
        .range, .candles {position:absolute;width:100%;height:100%;inset:0;z-index:-1}
        .candles {color:#c3e3ff;mask-image:linear-gradient(90deg,#0001 16%,#0006 45%,#000 80%)}
        .rise {fill:#93c9ff;stroke:none}
        .fall {fill:#000}
        .grid {opacity:.12}
        i {position:absolute;width:10px;height:10px;margin:-8px;border:3px solid #000;border-radius:50%;background:#fff;box-shadow:0 0 0 1px #93c9ff,0 0 16px #93c9ff}
        main{margin:56px 64px}
        .brand {display:flex;align-items:center;gap:12px}
        .brand svg {width:48px;height:48px}
        p {display:flex;align-items:center;gap:12px;color:#91bcff;font-size:18px;letter-spacing:.12em;margin:104px 0 24px}
        h1 {font:600 76px/${zh ? 1.16 : 1.01} Geist,"Noto Sans CJK SC",sans-serif;letter-spacing:-.05em;margin:0}
      </style>
      <img class="range" src="data:image/webp;base64,${range.toString("base64")}">
      ${candles()}${[[810, 418], [1120, 252], [1310, 348]].map(([x, y]) => `<i style="left:${x / 14.4}%;top:${y / 9}%"></i>`).join("")}
      <main><div class="brand"><svg viewBox="0 0 40 40" fill="currentColor">${symbol()}</svg>QuantPixie</div>
        <p><svg width="22" height="20" stroke="currentColor" stroke-width="2"><path d="M1 6v8 M6 2v16 M11 4v12 M16 0v20 M21 3v14"/></svg>${zh ? "AI 投资研究" : "AI INVESTMENT RESEARCH"}</p>
        <h1>${zh ? "看见市场<br>忽略的线索。" : "See what the<br>market misses."}</h1></main></html>`);
    await page.evaluate(() => Promise.all([document.fonts.ready, document.images[0].decode()]));
    await sharp(await page.screenshot())
      .png({ palette: true, quality: 92, effort: 10 })
      .toFile("assets/social" + (zh ? "-zh" : "") + ".png");
  }
} finally {
  await browser.close();
}
