const test = require("node:test");
const assert = require("node:assert/strict");
const { mkdtempSync, writeFileSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join } = require("node:path");

test("sign native components before archiving, including binaries outside bin", (t) => {
  const root = mkdtempSync(join(tmpdir(), "qp-sign-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  writeFileSync(join(root, "bun"), Buffer.from("cffaedfe", "hex"));
  writeFileSync(join(root, "other"), "text");
  const run = t.mock.method(require("node:child_process"), "execFileSync", () => {});
  const sign = require("./sign-python.cjs");
  delete process.env.QP_IDENTITY;
  sign(root);
  process.env.QP_IDENTITY = "test";
  sign(root);
  writeFileSync(join(root, "codex"), Buffer.from("cffaedfe", "hex"));
  sign(root);
  const calls = run.mock.calls.map(({ arguments: [, flags] }) => flags);
  assert.equal(calls.length, 8);
  const codex = calls.find(flags => flags.includes("--sign") && flags.at(-1) === join(root, "codex"));
  assert.ok(codex.includes("runtime") && !codex.includes("--entitlements"));
  assert.ok(calls[0].includes("--timestamp=none"));
  assert.ok(["runtime", "--timestamp", "test", "--entitlements"].every(flag => calls[2].includes(flag)));
  assert.equal(calls[3][0], "--verify");
  run.mock.mockImplementation(() => { throw Error("failed"); });
  assert.throws(() => sign(root), /failed/);
});
