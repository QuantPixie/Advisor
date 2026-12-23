// Screenshots of the dashboard with a fictional company. tests/browser/site_shots.py in the
// repository takes them again and writes the manifest next to them.
import { readFileSync } from "node:fs";

export const steps = ["watch", "verify", "match", "check", "decide"];
export const manifest = () => JSON.parse(readFileSync("assets/shots/shots.json", "utf8"));

export function shot({ lang, t, icon }, step, name, alt) {
  const taken = manifest().shots;
  const image = (theme) => {
    const [wide, tall] = ["wide", "tall"].map((size) =>
      taken.find((s) => s.step === step && s.lang === lang && s.theme === theme && s.size === size));
    if (!wide || !tall) throw new Error(`Missing screenshot: ${step} ${lang} ${theme}`);
    return `<picture class="on-${theme}"><source media="(max-width: 860px)" srcset="/assets/shots/${tall.file}" width="${tall.width}" height="${tall.height}">
          <img loading="lazy" decoding="async" src="/assets/shots/${wide.file}" width="${wide.width}" height="${wide.height}" alt="${alt}"></picture>`;
  };
  return `<button class="shot" data-zoom aria-label="${t("Enlarge", "放大查看")} · ${name}">${image("dark")}${image("light")}<span class="loupe">${icon("arrows-out")}</span></button>`;
}
