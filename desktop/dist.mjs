import { execFileSync } from "node:child_process";
import { copyFile, mkdir, readFile, readdir } from "node:fs/promises";
import { join } from "node:path";
import { run } from "@tauri-apps/cli";
import { components, host, installers, version } from "./package-assets.mjs";

const output = installers[host];
if (!output) throw new Error(`Unsupported desktop host ${host}`);
const config = JSON.parse(await readFile("tauri.conf.json"));
const project = JSON.parse(execFileSync("cargo", ["metadata", "--format-version=1", "--no-deps", "--locked"]));
if (config.version !== version || project.packages[0].version !== version) {
  throw new Error("Align the version in package.json, tauri.conf.json and Cargo.toml");
}
await components(); // Require all three components before compiling their manifest into the app.
const format = { linux: "deb", darwin: "dmg", win32: "nsis" }[process.platform];
// Both Linux downloads ship the same executable. There is no bundle-specific updater.
const flags = process.platform === "linux" ? ["--no-binary-patching"] : [];
if (process.env.QP_IDENTITY) {
  const bundle = process.platform === "darwin"
    ? { macOS: { signingIdentity: process.env.QP_IDENTITY, hardenedRuntime: true } }
    : { windows: { certificateThumbprint: process.env.QP_IDENTITY, digestAlgorithm: "sha256",
      timestampUrl: "http://timestamp.digicert.com" } };
  flags.push("--config", JSON.stringify({ bundle }));
}
await run(["build", "--ci", "--bundles", format, ...flags, "--", "--locked"]);
const release = join(project.target_directory, "release");
const directory = join(release, "bundle", format);
const extension = format === "nsis" ? ".exe" : "." + format;
const matches = (await readdir(directory)).filter((file) =>
  file.includes(`_${version}_`) && file.endsWith(extension));
if (matches.length !== 1) throw new Error(`Expected one ${version} installer under ${directory}`);
await mkdir("dist", { recursive: true });
await copyFile(join(directory, matches[0]), join("dist", output[0]));
if (process.platform === "linux") {
  // A standalone ELF with the UI and manifest embedded. Link WebKitGTK from the host.
  execFileSync("tar", ["-czf", join("dist", output[1]), "-C", release, "quantpixie-advisor"], {
    env: { ...process.env, TAR_OPTIONS: "" },
  });
}
console.log(output.join("\n"));
