// Use the same executable and embedded component hashes shipped to the user.
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { parseArgs } from "node:util";

const {values} = parseArgs({options:{executable:{type:"string"}, archives:{type:"string"}}});
const exe = resolve(values.executable ?? ("target/release/quantpixie-advisor" + (process.platform === "win32" ? ".exe" : "")));
const result = spawnSync(exe, ["--smoke", resolve(values.archives ?? "dist")], {
  stdio: "inherit", timeout: 240_000,
});
if (result.error) throw result.error;
if (result.status !== 0) throw new Error("Packaged Advisor smoke failed: " + (result.status ?? result.signal));
