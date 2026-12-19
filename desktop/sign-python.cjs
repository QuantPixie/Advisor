// The app signature does not cover downloadable components. Verify native binaries
// in the Python and model-tool trees before hashing their archives.
const { execFileSync } = require("node:child_process");
const { openSync, readSync, closeSync, readdirSync, lstatSync } = require("node:fs");
const { join } = require("node:path");

const machO = new Set([0xfeedface, 0xcefaedfe, 0xfeedfacf, 0xcffaedfe, 0xcafebabe, 0xbebafeca, 0xcafebabf, 0xbfbafeca]);

function signPython(root) {
  for (const file of readdirSync(root, { recursive: true })) {
    const path = join(root, file);
    if (!lstatSync(path).isFile() || !/(\/bin\/[^/]+$|\.(?:dylib|so|node)$)/.test(path)) continue;
    const signature = Buffer.alloc(4);
    const fd = openSync(path, "r");
    try { if (readSync(fd, signature) !== 4) continue; }
    finally { closeSync(fd); }
    if (!machO.has(signature.readUInt32BE())) continue;
    execFileSync("codesign", ["--force", "--sign", "-", "--timestamp=none", path]);
    execFileSync("codesign", ["--verify", "--strict", path]);
  }
}
module.exports = signPython;
