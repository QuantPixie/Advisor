// Print how often each page was opened, and three ratios between them. They compare totals, so they
// say nothing about what one visitor did.
//   node scripts/visits.mjs [days]
// The token stays in a private file on this machine. The Worker holds only its SHA-256.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const folder = process.env.VISITS_DIR || join(homedir(), ".config/quantpixie-website");
const days = Number(process.argv[2] || 7), history = join(folder, "downloads.json");
const token = readFileSync(join(folder, "visits-token"), "utf8").trim();
const read = async (url, headers) => {
  const response = await fetch(url, { headers });
  if (!response.ok) throw new Error(`${new URL(url).hostname} answered ${response.status}`);
  return response.json();
};
const visits = await read(`https://quantpixie.com/_visits?days=${days}`, { Authorization: "Bearer " + token });
const totals = {};
for (const pages of Object.values(visits))
  for (const [page, n] of Object.entries(pages)) {
    const name = page.replace(/^\/zh/, "").replaceAll("/", "") || "home";
    (totals[name] ??= { en: 0, zh: 0 })[page.startsWith("/zh/") ? "zh" : "en"] += n;
  }
console.table(totals);

// GitHub gives a running total. Keeping each reading turns it into downloads over the same days.
const releases = await read("https://api.github.com/repos/QuantPixie/Advisor/releases?per_page=50", { "User-Agent": "quantpixie-website" });
const installers = releases.flatMap((r) => r.assets).filter((a) => /\.(?:dmg|exe|deb|tar\.gz)$/.test(a.name));
const total = installers.reduce((sum, a) => sum + a.download_count, 0);
const readings = existsSync(history) ? JSON.parse(readFileSync(history, "utf8")) : [];
const start = new Date(Date.now() - days * 86400e3).toISOString();
const before = readings.findLast(([time]) => time <= start);
writeFileSync(history, JSON.stringify([...readings, [new Date().toISOString(), total]]) + "\n", { mode: 0o600 });

const sum = (name) => (totals[name] ? totals[name].en + totals[name].zh : 0);
const ratio = (a, b) => (b ? `${((a / b) * 100).toFixed(1)}% (${a} of ${b})` : "no visits yet");
console.log("Example plan against homepage   ", ratio(sum("plan"), sum("home")));
console.log("Download page against plan      ", ratio(sum("download"), sum("plan")));
console.log("Installers against download page", before
  ? ratio(total - before[1], sum("download"))
  : `${total} downloads in all. Run this again in ${days} days to compare the same period.`);
