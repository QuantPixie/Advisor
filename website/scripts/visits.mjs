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
    const name = page.replace(/^\/zh(?=\/)/, "").replace(/^\/|\/$/g, "") || "home";
    (totals[name] ??= { en: 0, zh: 0 })[page.startsWith("/zh/") ? "zh" : "en"] += n;
  }
console.table(totals);

// GitHub gives a running total. The first reading of each UTC day is kept, so that downloads and
// visits can be counted from the same day.
const names = ["mac-arm64.dmg", "mac-x64.dmg", "windows-x64.exe", "linux-amd64.deb", "linux-x64.tar.gz"].map((suffix) => "QuantPixie-Advisor-" + suffix);
const releases = await read("https://api.github.com/repos/QuantPixie/Advisor/releases?per_page=100", { "User-Agent": "quantpixie-website" });
const total = releases.flatMap((r) => r.assets).filter((a) => names.includes(a.name)).reduce((sum, a) => sum + a.download_count, 0);
const day = (time) => new Date(time).toISOString().slice(0, 10);
const today = day(Date.now()), first = day(Date.now() - (days - 1) * 86400e3);
const readings = existsSync(history) ? JSON.parse(readFileSync(history, "utf8")) : {};
readings[today] ??= total;
writeFileSync(history, JSON.stringify(readings, null, 2) + "\n", { mode: 0o600 });
const since = Object.keys(readings).sort().find((date) => date >= first);

const opened = (name, from = first) => Object.entries(visits).filter(([date]) => date >= from)
  .reduce((sum, [, pages]) => sum + (pages[`/${name}`] || 0) + (pages[`/zh/${name}`] || 0), 0);
const ratio = (a, b) => (b ? `${((a / b) * 100).toFixed(1)}% (${a} of ${b})` : "no visits yet");
console.log("Example plan against homepage   ", ratio(opened("plan/"), opened("")));
console.log("Download page against plan      ", ratio(opened("download/"), opened("plan/")));
console.log("Installers against download page", since < today
  ? `${ratio(total - readings[since], opened("download/", since))} since ${since}`
  : `${total} downloads in all. Run this again on another day to compare the same days.`);
