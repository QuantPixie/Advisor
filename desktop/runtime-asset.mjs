import { execFileSync } from "node:child_process";
import { copyFile, cp, mkdir, mkdtemp, readdir, rename, rm, stat, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { assetName, host as target, sha256, version } from "./package-assets.mjs";
import signPython from "./sign-python.cjs";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "runtime");
const assets = join(here, "runtime-assets");
const bunTargets = {
  "darwin-arm64": "darwin-aarch64", "darwin-x64": "darwin-x64",
  "win32-x64": "windows-x64", "linux-x64": "linux-x64",
};
if (!bunTargets[target]) throw new Error(`Unsupported desktop build host ${target}`);
const isMac = process.platform === "darwin";
const pythonPackages = join(root, "site-packages");
const codexMetadata = (await readdir(pythonPackages)).filter((name) =>
  name.startsWith("openai_codex_cli_bin-") && name.endsWith(".dist-info"));
if (codexMetadata.length !== 1) throw new Error("Expected exactly one installed Codex CLI wheel");
await mkdir(assets, { recursive: true });
const scratch = await mkdtemp(join(assets, ".build-"));
const cli = process.platform === "win32" ? "bun.exe" : "bun";

async function archive(kind, componentRoot, inputs, exclusions = []) {
  const temporary = join(scratch, `${kind}.tar.gz`);
  execFileSync("tar", ["-czf", temporary, ...exclusions, "-C", componentRoot, ...inputs], {
    env: { ...process.env, TAR_OPTIONS: "", COPYFILE_DISABLE: "1" },
  });
  const manifest = {
    schema: 1, target, version, kind, sha256: await sha256(temporary), bytes: (await stat(temporary)).size,
  };
  await rename(temporary, join(assets, assetName(manifest)));
  console.log(`${kind} for ${target}: ${(manifest.bytes / 1024 ** 2).toFixed(1)} MiB`);
  return manifest;
}

try {
  const modules = join(here, "ocx", "node_modules");
  const ocx = join(scratch, "opencodex");
  await mkdir(join(ocx, "bin"), { recursive: true });
  await copyFile(join(modules, "@oven", `bun-${bunTargets[target]}`, "bin", cli), join(ocx, "bin", cli));
  await cp(modules, join(ocx, "node_modules"), {
    recursive: true,
    filter: (source) => ![".bin", "@oven", ".package-lock.json"].some((name) => source === join(modules, name)),
  });

  if (isMac) {
    signPython(root);
    signPython(ocx);
  }
  const check = {
    cwd: scratch, timeout: 60_000, windowsHide: true,
    env: {
      ...process.env, HOME: scratch, USERPROFILE: scratch, APPDATA: scratch, LOCALAPPDATA: scratch,
      XDG_CONFIG_HOME: scratch, XDG_DATA_HOME: scratch, CODEX_HOME: scratch, OPENCODEX_HOME: scratch,
    },
  };
  execFileSync(join(ocx, "bin", cli), [
    join(ocx, "node_modules", "@bitkyc08", "opencodex", "src", "cli", "index.ts"), "--version",
  ], check);
  const codex = process.platform === "win32" ? "codex.exe" : "codex";
  execFileSync(join(pythonPackages, "codex_cli_bin", "bin", codex), ["--version"], check);
  const manifests = {
    runtime: await archive("runtime", root, ["python", "site-packages", "runner.py"], [
      "--exclude=site-packages/codex_cli_bin", `--exclude=site-packages/${codexMetadata[0]}`,
    ]),
    opencodex: await archive("opencodex", ocx, ["bin", "node_modules"]),
    codex: await archive("codex", pythonPackages, ["codex_cli_bin", ...codexMetadata]),
  };
  await writeFile(join(here, "runtime-manifest.json"), JSON.stringify(manifests, null, 2) + "\n");
} finally {
  await rm(scratch, { recursive: true, force: true });
}
