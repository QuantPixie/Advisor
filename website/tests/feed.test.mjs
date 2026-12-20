import assert from "node:assert/strict";
import { test } from "node:test";
import { DemoSnapshot, isPublic, isResearch } from "../feed.mjs";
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

test("the viewer has two fixed read APIs and cannot relay user requests", async () => {
  const get = async (path, method) => web.fetch(new Request("https://quantpixie.com" + path, { method }), {});
  for (const path of ["/api/research?q=TSLA", "/_publish/research", "/api/stocks", "/api/login", "/api/demo?symbols=test", "/api/settings", "/_publish/demo", "/ws", "/mcp"]) {
    assert.equal((await get(path, "GET")).status, 404);
    for (const method of ["POST", "DELETE", "PUT", "PATCH"]) assert.equal((await get(path, method)).status, 405);
  }
  assert.equal(await (await get("/api/demo", "GET")).json(), null);
  assert.equal((await get("/api/demo", "PUT")).status, 405);
  assert.equal(await (await get("/api/demo", "HEAD")).text(), "");
});

const day = now - now % 86400;
const summary = [day, "sideways", 71, 10, "B", 74, 50, 4, 68, "partly", 20, 60, 20];
const research = { v: 1, asof: now, stocks: [["AAPL", [summary], [[day, 7, 5, "product"]]]] };
test("research is issued daily per selected ticker, without free text or private trading intent", () => {
  assert.ok(isResearch(research, now));
  for (const change of [
    { notes: "private" }, { holdings: [] }, { asof: now - 121 },
    { stocks: [...research.stocks, ...research.stocks] },
    { stocks: [["OTHER", [summary], []]] }, { stocks: [["AAPL", [summary], [], "order"]] },
    { stocks: [["TSLA", [], []]] }, { stocks: [["NVDA", [summary], [[day, 3, 1, "private"]]]] },
    { stocks: [["NVDA", [summary], [[day, 3, 4, "macro"]]]] },
  ]) assert.ok(!isResearch({ ...research, ...change }, now));
  for (const fields of [
    [...summary, "notes"], summary.with(0, now+1), summary.with(0, day - 30*86400),
    summary.with(1, "hold"), summary.with(2, 101), summary.with(3, "account"),
    summary.with(4, "AA"), summary.with(6, 1.23), summary.with(7, 0),
    summary.with(9, "private"), summary.with(10, 60),
  ]) assert.ok(!isResearch({...research, stocks: [["AAPL", [fields], []]]}, now));
});

test("paper and research keys and storage are independent, research can expire or be withdrawn", async () => {
  const gen = () => crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]);
  const [paper, market] = await Promise.all([gen(), gen()]);
  const pub = async k => Buffer.from(await crypto.subtle.exportKey("raw", k.publicKey)).toString("base64");
  const objects = new Map();
  const STORE = { idFromName: k => k, get(k) {
    if (!objects.has(k)) objects.set(k, new DemoSnapshot({ storage: new MapStorage() }));
    return objects.get(k);
  }};
  class MapStorage extends Map { put(k, value) { this.set(k, value); } }
  const env = { STORE, VERIFY_KEY: await pub(paper), VERIFY_RESEARCH: await pub(market) };
  const send = async (value, key, path, extra = {}) => {
    const body = JSON.stringify(value);
    const sig = await crypto.subtle.sign("Ed25519", key.privateKey, Buffer.from(body));
    const headers = { "Content-Length": String(body.length), "X-Demo-Signature": Buffer.from(sig).toString("base64"), ...extra };
    return (await web.fetch(new Request("https://quantpixie.com/_publish/" + path,
      {method: "PUT", body, headers}), env)).status;
  };
  const read = async path => (await web.fetch(new Request("https://quantpixie.com/api/" + path),env)).json();
  assert.equal(await send(research, market, "research", { Origin: "https://quantpixie.com" }), 405);
  assert.equal(await send(research, paper, "research"), 403);
  assert.equal(await send(sample, market, "demo"), 403);
  assert.equal(await send(sample, market, "research"), 422);
  assert.equal(await send(sample, paper, "demo"), 204);
  assert.equal(await send(research, market, "research"), 204);
  assert.equal(await send(research, market, "research"), 409);
  assert.deepEqual(await read("research"), research);
  const empty = { v: 1, asof: now+1, stocks: [] };
  assert.equal(await send(empty, market, "research"), 204);
  assert.deepEqual(await read("research"), empty);
  objects.get("research-v1").storage.put("latest", { ...research, asof: now-901 });
  assert.equal(await read("research"), null);
  assert.deepEqual(await read("demo"), sample);
});
