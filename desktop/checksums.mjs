import { copyFile, readdir, stat, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { components, host, installers, sha256 } from "./package-assets.mjs";

const directory = resolve(process.argv[2] || "dist");
const expected = new Map();
let packages;
if (process.argv[3] === "--include-runtime") {
  packages = [...installers[host]];
  for (const entry of await components()) {
    const file = join(directory, entry.name);
    await copyFile(new URL(`./runtime-assets/${entry.name}`, import.meta.url), file);
    if ((await stat(file)).size !== entry.bytes) throw new Error(`Wrong size for ${entry.name}`);
    expected.set(entry.name, entry.sha256);
    packages.push(entry.name);
  }
} else {
  const native = new Set(Object.values(installers).flat());
  const component = /^QuantPixie-Advisor-(?:Runtime|OpenCodex|Codex)-[\w.-]+-([0-9a-f]{16})\.tar\.gz$/;
  packages = (await readdir(directory)).filter((name) => {
    const match = name.match(component);
    if (match) expected.set(name, match[1]);
    return native.has(name) || match;
  });
}
if (!packages.length) throw new Error("No desktop packages found");
const sums = [];
for (const file of packages.sort()) {
  const hash = await sha256(join(directory, file));
  if (expected.has(file) && !hash.startsWith(expected.get(file))) throw new Error(`Wrong SHA-256 for ${file}`);
  sums.push(`${hash}  ${file}\n`);
}
await writeFile(join(directory, "SHA256SUMS.txt"), sums.join(""));
