// The app signature does not cover downloadable components. Verify native binaries
// in the Python and model-tool trees before hashing their archives.
const { execFileSync } = require("node:child_process");
const { openSync, readSync, closeSync, readdirSync, lstatSync } = require("node:fs");
const { join, basename } = require("node:path");

const machO = new Set([0xfeedface, 0xcefaedfe, 0xfeedfacf, 0xcffaedfe, 0xcafebabe, 0xbebafeca, 0xcafebabf, 0xbfbafeca]);

function signPython(root) {
  for (const file of readdirSync(root, { recursive: true })) {
    const path = join(root, file);
    if (!lstatSync(path).isFile()) continue;
    const signature = Buffer.alloc(4);
    const fd = openSync(path, "r");
    try { if (readSync(fd, signature) !== 4) continue; }
    finally { closeSync(fd); }
    if (!machO.has(signature.readUInt32BE())) continue;
    const identity = process.env.QP_IDENTITY;
    const flags = identity ? ["--options", "runtime", "--timestamp"] : ["--timestamp=none"];
    // Verify signed Codex on Intel and Apple silicon before release. Its JIT needs are
    // untested under hardened runtime. Keep the exception limited to Bun.
    if (identity && basename(path) === "bun") flags.push("--entitlements", join(__dirname, "jit.plist"));
    execFileSync("codesign", ["--force", "--sign", identity || "-", ...flags, path]);
    execFileSync("codesign", ["--verify", "--strict", path]);
  }
}
module.exports = signPython;
