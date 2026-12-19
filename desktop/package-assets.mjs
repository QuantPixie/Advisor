// Build-time names shared by the bundler and the checksum list.
// The native installer validates the same schema and hashes in src/runtime.rs.
import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { readFile } from "node:fs/promises";

export const host = `${process.platform}-${process.arch}`;
export const { version } = JSON.parse(await readFile(new URL("./package.json", import.meta.url)));
export const installers = {
  "darwin-arm64": ["QuantPixie-Advisor-mac-arm64.dmg"],
  "darwin-x64": ["QuantPixie-Advisor-mac-x64.dmg"],
  "win32-x64": ["QuantPixie-Advisor-windows-x64.exe"],
  "linux-x64": ["QuantPixie-Advisor-linux-amd64.deb", "QuantPixie-Advisor-linux-x64.tar.gz"],
};
const kinds = { runtime: "Runtime", opencodex: "OpenCodex", codex: "Codex" };

export function assetName(entry, expectedKind = entry?.kind) {
  if (!Object.hasOwn(installers, host) || entry?.target !== host || entry.schema !== 1 ||
      entry.version !== version || !/^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$/.test(version) ||
      !Object.hasOwn(kinds, expectedKind) || entry.kind !== expectedKind ||
      !Number.isSafeInteger(entry.bytes) || entry.bytes <= 0 || entry.bytes > 1024 ** 3 ||
      !/^[0-9a-f]{64}$/.test(entry.sha256)) {
    throw new Error(`Invalid ${expectedKind} manifest for ${host} ${version}`);
  }
  return `QuantPixie-Advisor-${kinds[entry.kind]}-${host}-${version}-${entry.sha256.slice(0, 16)}.tar.gz`;
}

export async function components() {
  const manifest = JSON.parse(await readFile(new URL("./runtime-manifest.json", import.meta.url)));
  return Object.keys(kinds).map((kind) => ({
    ...manifest[kind], name: assetName(manifest[kind], kind),
  }));
}

export async function sha256(file) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}
