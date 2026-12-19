import assert from "node:assert/strict";
import { test } from "node:test";
import { DemoSnapshot, isPublic } from "../feed.mjs";
import web from "../worker.mjs";

const now = Math.floor(Date.now() / 1000);
const sample = {
  v: 1, start: now-60, asof: now, cash: 9350, gain: 12, state: "closed",
  curve: [[now-60, 0], [now, 12]], holdings: [["MSFT", 1, 650, 180]],
  picks: [["MSFT", 650]], decisions: [[now-32, "buy", "MSFT", 650, "trend"]], fills: [[now-30, "MSFT", "buy", 1]],
};

test("only aggregates and labelled events from this run can be published", () => {
  assert.ok(isPublic(sample, now));
  for (const patch of [
    {account: "other"}, {holdings: [["MSFT", 1, 650, 180, "extra"]]}, {state: "live"},
    {asof: now-180}, {asof: now+360}, {picks: [["<script>", 0]]}, {cash: -2},
    {picks: [["AMZN", 1200]]}, {decisions: [[now, "buy", null, 0, "wait"]]},
    {decisions: [[now, "hold", null, 0, "log"]]}, {fills: [[now-100, "MSFT", "sell", 1]]},
    {fills: [[now, "MSFT", "buy", 0]]}, {curve: [[0, 0], [now, 12]]},
  ]) assert.ok(!isPublic({ ...sample, ...patch }, now));
});

test("the isolated feed rejects unsigned, modified, replayed and rebased data", async () => {
  const keys = await crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]);
  const key = Buffer.from(await crypto.subtle.exportKey("raw", keys.publicKey)).toString("base64");
  const map = new Map();
  const instance = new DemoSnapshot({ storage: { get: k => map.get(k), put: (k,v) => map.set(k,v) } });
  const env = { VERIFY_KEY: key, STORE: { idFromName: s => s, get: () => instance } };

  const push = async (value, tamper = false) => {
    const body = JSON.stringify(value);
    const signature = await crypto.subtle.sign("Ed25519", keys.privateKey, Buffer.from(body));
    const headers = { "Content-Length": String(body.length), "X-Demo-Signature": Buffer.from(signature).toString("base64") };
    return web.fetch(new Request("https://quantpixie.com/_publish/demo", {
      method: "PUT", body: tamper ? body.replace("MSFT","AMZN") : body, headers,
    }), env);
  };
  assert.equal((await push(sample, true)).status, 403);
  assert.equal((await push({ ...sample, name: "x" })).status, 422);
  assert.equal((await push(sample)).status, 204);
  assert.equal((await push(sample)).status, 409);
  assert.equal((await push({ ...sample, asof: now+1, start: now+1, curve: [[now+1, 0]], gain: 0, decisions: [], fills: [] })).status, 409);
  const response = await web.fetch(new Request("https://quantpixie.com/api/demo"), env);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await response.json(), sample);
});

test("the viewer has exactly one read API and cannot relay user requests", async () => {
  const get = async (path, method) => web.fetch(new Request("https://quantpixie.com" + path, { method }), {});
  for (const path of ["/api/stocks", "/api/login", "/api/demo?symbols=test", "/api/settings", "/_publish/demo", "/ws", "/mcp"]) {
    assert.equal((await get(path, "GET")).status, 404);
    for (const method of ["POST", "DELETE", "PUT", "PATCH"]) assert.equal((await get(path, method)).status, 405);
  }
  assert.equal(await (await get("/api/demo", "GET")).json(), null);
  assert.equal((await get("/api/demo", "PUT")).status, 405);
  assert.equal(await (await get("/api/demo", "HEAD")).text(), "");
});
