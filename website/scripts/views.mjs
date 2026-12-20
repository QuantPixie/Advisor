// The product views are drawn here as vector illustrations, one file for each view, language,
// theme and width. They restate the three simulated cases of the homepage and show no other
// figures. Nothing is a screenshot and nothing embeds a bitmap.
import { cases } from "./product.mjs";
import { symbol } from "./brand.mjs";

const tones = {
  dark: { panel: "#111111", tile: "#1b1c1f", line: "#36383e", ink: "#ffffff", mid: "#c4c6cc", quiet: "#9c9faa", blue: "#558bff", highlight: "#91bcff", spark: "#91bcff" },
  light: { panel: "#ffffff", tile: "#f4f5f8", line: "#d8dce4", ink: "#000000", mid: "#383c45", quiet: "#565e6b", blue: "#285bf0", highlight: "#174bcb", spark: "#285bf0" },
};
const escape = (s) => s.replaceAll("&", "&amp;").replaceAll("<", "&lt;");
const text = (x, y, s, size, fill, more = "") =>
  `<text x="${x}" y="${y}" font-size="${size}" fill="${fill}" ${more}>${escape(s)}</text>`;
const bold = 'font-weight="600"';
// An estimate of a string's width that is wide enough for any of the fallback fonts.
const measure = (s, size) => [...s].reduce((n, c) => n + (c.charCodeAt(0) > 0x2e7f ? 1.02 : 0.56), 0) * size;
// Break a sentence into lines of a given width. Chinese breaks between characters and keeps
// punctuation with the line it closes.
function lines(s, width, size, zh) {
  const out = [""];
  for (const piece of zh ? [...s] : s.split(" ")) {
    const next = out.at(-1) + (zh || !out.at(-1) ? "" : " ") + piece;
    const fits = measure(next, size) <= width;
    if (fits || !out.at(-1) || "，。？、）".includes(piece)) out[out.length - 1] = next;
    else out.push(piece);
  }
  return out;
}
function paragraph(x, y, s, width, size, fill, zh, more = "") {
  const rows = lines(s, width, size, zh);
  return [rows.map((row, i) => text(x, y + i * size * 1.5, row, size, fill, more)).join(""), y + rows.length * size * 1.5];
}
// A deterministic stylised path. It rises a little over its length and is never a price feed.
function curve(x, y, w, h, seed, n = 36) {
  const raw = Array.from({ length: n }, (_, i) => {
    const u = (i * 24) / n;
    return (0.9 * i) / n + 0.3 * Math.sin(u * 0.7 + seed) + 0.16 * Math.sin(u * 1.9 + seed * 3);
  });
  const low = Math.min(...raw), high = Math.max(...raw);
  const points = raw.map((v, i) => [x + (w * i) / (n - 1), y + h - ((v - low) / (high - low)) * h]);
  return { points, d: "M" + points.map(([px, py]) => px.toFixed(1) + " " + py.toFixed(1)).join("L") };
}
const sparkline = (c, x, y, w, h, seed, width = 2) => {
  const { points, d } = curve(x, y, w, h, seed, 24);
  const [ex, ey] = points.at(-1);
  return `<path d="${d}" fill="none" stroke="${c.blue}" stroke-width="${width}" stroke-linejoin="round"/><circle cx="${ex}" cy="${ey}" r="${width * 2}" fill="${c.spark}"/>`;
};
// The larger chart repeats the homepage motif: a ridge, its contours and a highlighted event.
function chart(c, x, y, w, h, seed, label, size) {
  const { points, d } = curve(x, y, w, h * 0.7, seed, 48);
  const [bx, by] = points[34];
  const echoes = [1, 2, 3, 4, 5].map((k) => `<path d="${d}" transform="translate(0 ${k * h * 0.055})" stroke="${c.blue}" stroke-opacity="${0.55 - k * 0.09}" fill="none"/>`).join("");
  const flag = measure(label, size) + size * 1.6;
  const left = Math.min(Math.max(bx - flag / 2, x), x + w - flag);
  return `<clipPath id="plot"><rect x="${x}" y="${y - 40}" width="${w}" height="${h + 40}"/></clipPath>
    <g clip-path="url(#plot)"><path d="${d}V${y + h}H${x}Z" fill="${c.blue}" fill-opacity=".16"/>${echoes}
    <path d="${d}" fill="none" stroke="${c.ink}" stroke-width="${size / 7}" stroke-linejoin="round"/></g>
    <path d="M${bx} ${by}V${by - size * 3.4}" stroke="${c.spark}"/><circle cx="${bx}" cy="${by}" r="${size * 0.42}" fill="${c.spark}" stroke="${c.tile}" stroke-width="${size / 5}"/>
    <rect x="${left}" y="${by - size * 5.4}" width="${flag}" height="${size * 2}" rx="${size / 2}" fill="${c.panel}" stroke="${c.line}"/>
    ${text(left + flag / 2, by - size * 4.05, label, size, c.ink, 'text-anchor="middle"')}`;
}
const frame = (w, h, c, body, rx = 18) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" font-family="Geist, system-ui, -apple-system, 'PingFang SC', 'Noto Sans CJK SC', 'Microsoft YaHei', sans-serif">
<rect x=".5" y=".5" width="${w - 1}" height="${h - 1}" rx="${rx}" fill="${c.panel}" stroke="${c.line}"/>${body}</svg>`;
const badge = (c, right, y, s, size) => {
  const w = measure(s, size) + size * 1.6;
  return `<rect x="${right - w}" y="${y}" width="${w}" height="${size * 2.1}" rx="${size * 1.05}" fill="none" stroke="${c.spark}"/>${text(right - w / 2, y + size * 1.42, s, size, c.highlight, 'text-anchor="middle"')}`;
};

export const sizes = { wide: [1200, 720], compact: [720, 960], phone: [390, 844] };
export function views(t, zh) {
  const stocks = cases(t);
  const note = t("Illustration · simulated data", "示意图 · 模拟数据");
  const steps = [t("The headline", "追踪消息"), t("The evidence", "核对证据"), t("Your next check", "复查判断")];
  const files = {};
  for (const [tone, c] of Object.entries(tones)) {
    // Watchlist
    const menu = [
      t("Overview", "概览"), t("News", "新闻库"), t("Intraday desk", "日内交易台"), t("Alerts", "提醒"), t("Assistant", "助理"),
      t("Assistant", "助理"), t("Team", "团队"), t("Models", "模型"), t("Logs", "日志"), t("Settings", "设置"),
    ];
    files[`overview-${tone}`] = frame(...sizes.wide, c, `
      <path d="M210 1V719" stroke="${c.line}"/><g transform="translate(28 30) scale(.7)" fill="${c.ink}">${symbol()}</g>
      ${text(66, 50, "QuantPixie", 20, c.ink, 'font-weight="650" letter-spacing="-1"')}
      <rect x="16" y="88" width="178" height="38" rx="8" fill="${c.tile}"/>
      ${menu.map((name, i) => text(34, 113 + i * 40 + (i > 5 ? 24 : 0), name, 15, i ? c.mid : c.ink, i ? "" : bold)).join("")}
      ${text(178, 193, "Beta", 11, c.quiet, 'text-anchor="end"')}<path d="M24 334H186" stroke="${c.line}"/>
      ${text(250, 68, t("Overview for today", "今日概览"), 30, c.ink, bold + ' letter-spacing="-1"')}${badge(c, 1160, 40, note, 13)}
      ${[[250, t("Stock", "股票")], [420, t("Today", "今日")], [540, t("60 days", "近 60 日")], [760, t("Question to check", "待核实的问题")]].map(([x, s]) => text(x, 122, s, 13, c.quiet)).join("")}
      ${stocks.map(([ticker, change, topic, , , , metrics], i) => {
        const top = 138 + i * 186;
        return `<path d="M250 ${top}H1160" stroke="${c.line}"/>${text(250, top + 52, ticker, 26, c.ink, bold)}
          ${text(420, top + 52, change, 21, c.highlight, bold)}${sparkline(c, 540, top + 24, 170, 46, i * 2.1 + 1)}
          ${text(760, top + 46, topic, 19, c.ink, bold)}
          ${[0, 2].map((j) => text(760, top + 84 + j * 15, metrics[j], 15, c.quiet) + text(1160, top + 84 + j * 15, metrics[j + 1], 15, c.ink, 'text-anchor="end" ' + bold)).join("")}
          <path d="M760 ${top + 96}H1160" stroke="${c.line}" stroke-dasharray="2 5"/>`;
      }).join("")}`);
    files[`overview-${tone}-compact`] = frame(...sizes.compact, c, `
      ${text(40, 84, t("Overview for today", "今日概览"), 44, c.ink, bold + ' letter-spacing="-1.5"')}${badge(c, 680, 108, note, 22)}
      ${stocks.map(([ticker, change, topic, , , , metrics], i) => {
        const top = 180 + i * 256;
        const [question, end] = paragraph(56, top + 134, topic, 608, 28, c.ink, zh, bold);
        return `<rect x="24" y="${top}" width="672" height="236" rx="18" fill="${c.tile}"/>${text(56, top + 68, ticker, 40, c.ink, bold)}
          ${text(196, top + 68, change, 32, c.highlight, bold)}${sparkline(c, 440, top + 28, 220, 50, i * 2.1 + 1, 3)}${question}
          ${text(56, end + 12, metrics[2], 23, c.quiet)}${text(664, end + 12, metrics[3], 23, c.ink, 'text-anchor="end" ' + bold)}`;
      }).join("")}`);

    // Stock research, on the same case the homepage opens with.
    const [ticker, change, topic, news, evidence, next, metrics] = stocks[1];
    let y = 170, body = "";
    [news, evidence, next].forEach((sentence, j) => {
      body += text(788, y, "0" + (j + 1), 13, c.highlight, 'letter-spacing="1"') + text(822, y, steps[j], 18, c.ink, bold);
      const [rows, end] = paragraph(788, y + 30, sentence, 364, 15, c.mid, zh);
      body += rows;
      y = end + 24;
    });
    const figures = (x, right, top, size, gap, metrics = stocks[1][6]) => [0, 2].map((j, i) => `<path d="M${x} ${top + i * gap - size * 1.5}H${right}" stroke="${c.line}"/>` +
      text(x, top + i * gap, metrics[j], size, c.quiet) + text(right, top + i * gap, metrics[j + 1], size, c.ink, 'text-anchor="end" ' + bold)).join("");
    files[`stock-${tone}`] = frame(...sizes.wide, c, `
      ${text(48, 74, ticker, 34, c.ink, bold + ' letter-spacing="-1"')}${text(150, 74, change, 26, c.highlight, bold)}${badge(c, 1152, 44, note, 13)}
      ${text(48, 112, topic, 21, c.mid)}
      <rect x="48" y="140" width="700" height="540" rx="14" fill="${c.tile}"/>
      ${chart(c, 72, 300, 652, 330, 2.4, metrics[0] + " " + metrics[1], 15)}
      ${text(72, 660, t("Stylised price path", "示意价格轨迹"), 13, c.quiet)}
      ${body}${figures(788, 1152, Math.max(y + 20, 610), 15, 44)}`);
    const [question, after] = paragraph(40, 152, topic, 640, 30, c.mid, zh);
    const [check, done] = paragraph(40, after + 470, next, 640, 26, c.mid, zh);
    files[`stock-${tone}-compact`] = frame(...sizes.compact, c, `
      ${text(40, 92, ticker, 48, c.ink, bold + ' letter-spacing="-1.5"')}${text(184, 92, change, 36, c.highlight, bold)}${question}
      <rect x="24" y="${after}" width="672" height="370" rx="18" fill="${c.tile}"/>
      ${chart(c, 44, after + 150, 632, 200, 2.4, metrics[0] + " " + metrics[1], 24)}
      ${text(40, after + 426, steps[2], 30, c.ink, bold)}${badge(c, 680, after + 392, note, 20)}${check}
      ${figures(40, 680, done + 34, 25, 62)}`);

    // Phone, on the third case.
    const [symbolName, move, ask, ...story] = stocks[2];
    const [title, below] = paragraph(28, 136, ask, 334, 21, c.ink, zh, bold);
    let at = below + 128, plan = "";
    story.slice(0, 3).forEach((sentence, j) => {
      plan += `<circle cx="40" cy="${at - 5}" r="11" fill="none" stroke="${c.spark}"/>` + text(40, at, String(j + 1), 13, c.highlight, 'text-anchor="middle" ' + bold) + text(62, at, steps[j], 15, c.ink, bold);
      const [rows, end] = paragraph(62, at + 24, sentence, 296, 13.5, c.mid, zh);
      plan += rows;
      at = end + 16;
    });
    // The two outcomes of the next check, as on the homepage example.
    const choices = [0, 2].map((j, i) => `<rect x="28" y="${at + 114 + i * 40}" width="334" height="32" rx="8" fill="${i ? "none" : c.tile}" stroke="${c.line}"/>` +
      text(195, at + 135 + i * 40, story[4][j], 13.5, c.ink, 'text-anchor="middle"')).join("");
    files[`phone-${tone}`] = frame(...sizes.phone, c, `
      <rect x="150" y="14" width="90" height="6" rx="3" fill="${c.line}"/>
      ${badge(c, 362, 34, note, 12)}${text(28, 96, symbolName, 26, c.ink, bold + ' letter-spacing="-.8"')}${text(110, 96, move, 20, c.highlight, bold)}${title}
      <rect x="20" y="${below - 8}" width="350" height="104" rx="14" fill="${c.tile}"/>${sparkline(c, 40, below + 10, 310, 68, 5.2, 2.5)}
      ${plan}${figures(28, 362, at + 18, 13.5, 34, story[3])}
      ${text(28, at + 100, t("What would change your mind?", "什么结果会改变你的判断？"), 14, c.ink, bold)}${choices}`, 40);
  }
  return files;
}
