import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { createWriteStream } from "node:fs";
import { copyFile, mkdir, mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { fileURLToPath } from "node:url";

const version = "3.12.16";
const release = "20261208";
const runtimes = {
  "darwin-arm64": ["aarch64-apple-darwin", "141b69743c3d14686cce46e5264152f8f906ae31d41b2d8e2987542606ce24c9"],
  "darwin-x64": ["x86_64-apple-darwin", "238b575ca849fbe0e74be01a52a52ea3585b807712063bea10a3190b77d90bc2"],
  "win32-x64": ["x86_64-pc-windows-msvc", "82436afd216d3c0b6475bca0a89303805e1f06078403daee00704f702759c7d8"],
  "linux-x64": ["x86_64-unknown-linux-gnu", "540c6895268822c90e4e285ce22badfce6846c3b36cf8aef62be97cd081a6b0b"],
};
const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const runtime = join(here, "runtime");
const platform = `${process.platform}-${process.arch}`;
if (!runtimes[platform]) throw new Error(`No bundled Python for ${platform}`);
const [triple, sha] = runtimes[platform];
const archive = `cpython-${version}+${release}-${triple}-install_only_stripped.tar.gz`;
const source = `https://github.com/astral-sh/python-build-standalone/releases/download/${release}/${archive}`;

function run(command, args) {
  const result = spawnSync(command, args, { cwd: root, stdio: "inherit" });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} exited with ${result.status ?? result.signal}`);
}

const scratch = await mkdtemp(join(tmpdir(), "quantpixie-runtime-"));
try {
  const archivePath = join(scratch, archive);
  const response = await fetch(source, { signal: AbortSignal.timeout(180_000) });
  if (!response.ok || !response.body) throw new Error(`Python download returned HTTP ${response.status}`);
  await pipeline(Readable.fromWeb(response.body), createWriteStream(archivePath));
  const digest = createHash("sha256").update(await readFile(archivePath)).digest("hex");
  if (digest !== sha) throw new Error("Bundled Python archive failed SHA-256 verification");

  await rm(runtime, { recursive: true, force: true });
  await mkdir(runtime, { recursive: true });
  run("tar", ["-xzf", archivePath, "-C", runtime]);
  const python = join(runtime, "python", process.platform === "win32" ? "python.exe" : "bin/python3");
  const packages = join(runtime, "site-packages");
  const requirements = join(scratch, "requirements.txt");
  const wheels = join(scratch, "wheels");
  run("uv", ["export", "--locked", "--no-dev", "--no-emit-project", "--output-file", requirements]);
  run("uv", ["pip", "install", "--python", python, "--target", packages, "--require-hashes", "--no-deps", "-r", requirements]);
  run("uv", ["build", "--wheel", "--out-dir", wheels]);
  const files = (await readdir(wheels)).filter((name) => name.endsWith(".whl"));
  if (files.length !== 1) throw new Error("Expected exactly one Advisor wheel");
  run("uv", ["pip", "install", "--python", python, "--target", packages, "--no-deps", join(wheels, files[0])]);
  // Entry points installed in the target refer to the build machine. The app has its own entry point.
  await rm(join(packages, process.platform === "win32" ? "Scripts" : "bin"), { recursive: true, force: true });
  await copyFile(join(here, "runner.py"), join(runtime, "runner.py"));
  run(python, ["-I", "-B", join(runtime, "runner.py"), "--verify"]);
} finally {
  await rm(scratch, { recursive: true, force: true });
}
