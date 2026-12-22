import assert from "node:assert/strict";
import { test } from "node:test";
import web from "../worker.mjs";

const base="https://quantpixie.com";
const origin="https://example.private.chatgpt.site";
const env={
  DISPLAY_BACKEND:"sites",SITES_SERVICE:JSON.stringify({origin,token:"test-only"}),
  VERIFY_KEY:"paper",VERIFY_VIEW:"view",VERIFY_RESEARCH:"research",VIEW_DISTRIBUTION:"licensed",
  STORE:{idFromName(){assert.fail("must not read a retired database");}},
};
const call=(path,options={},change={})=>web.fetch(new Request(base+path,options),{...env,...change});
const ack={"Content-Type":"application/json","X-QuantPixie-Backend":"qp-display-v1"};
const signed={"X-Demo-Signature":"A".repeat(86)+"==","Content-Length":"3"};

test("only approved read paths reach the configured service, with no browser credentials",async t=>{
  const seen=[];
  t.mock.method(globalThis,"fetch",async (url,opts)=>{
    seen.push([url,opts.headers.get("X-QP-Verifier")]);
    assert.equal(opts.redirect,"manual");
    assert.equal(opts.headers.get("OAI-Sites-Authorization"),"Bearer test-only");
    assert.deepEqual([...opts.headers.keys()],["oai-sites-authorization","x-qp-verifier"]);
    return new Response(opts.method==="HEAD"?null:"{}",{
      headers:{...ack,"Set-Cookie":"never-copy","X-QP-Verifier":"never-copy"}
    });
  });
  for (const path of ["/api/view/index","/api/view/zh-stock-TSLA","/api/demo","/api/research"]) {
    const answer=await call(path,{headers:{"Cookie":"discard","Authorization":"discard",
      "X-QP-Verifier":"discard","OAI-Sites-Authorization":"discard","X-Forwarded-Host":"discard"}});
    assert.equal(answer.status,200);
    assert.equal(answer.headers.get("Cache-Control"),"private, no-store");
    assert.equal(answer.headers.get("Set-Cookie"),null);
    assert.equal(answer.headers.get("X-QP-Verifier"),null);
    assert.equal(answer.headers.get("OAI-Sites-Authorization"),null);
    assert.deepEqual(await answer.json(),{});
  }
  assert.equal((await call("/api/view/pulse",{method:"HEAD"})).body,null);
  assert.deepEqual(seen,[
    [origin+"/api/view/index","view"],[origin+"/api/view/zh-stock-TSLA","view"],
    [origin+"/api/demo","paper"],[origin+"/api/research","research"],[origin+"/api/view/pulse","view"]
  ]);
  for (const path of ["/api/view/index?bad=1","/api/view/current","/api/view/chart-MSFT-1m",
      "/api/view/https://other.example","/api/demo?to=outside","/api/settings","/_publish/view"])
    assert.equal((await call(path)).status,404);
  assert.equal((await call("/api/view/index",{headers:{"Sec-Fetch-Site":"cross-site"}})).status,404);
  assert.equal((await call("/api/view/index",{}, {VIEW_DISTRIBUTION:"disabled"})).status,404);
  assert.equal(seen.length,5);
});

test("the gateway sends exactly the signed bytes and accepts only genuine publication receipts",async t=>{
  const calls=[];
  const body=Uint8Array.of(0,252,91);
  t.mock.method(globalThis,"fetch",async(url,opts)=>{
    calls.push([url,opts.headers.get("X-QP-Verifier")]);
    assert.deepEqual(new Uint8Array(opts.body),body);
    assert.equal(opts.redirect,"manual");
    assert.equal(opts.headers.get("X-Demo-Signature"),signed["X-Demo-Signature"]);
    assert.equal(opts.headers.has("cookie"),false);
    return new Response(null,{status:204,headers:ack});
  });
  for (const lane of ["demo","research","view"]) {
    const put=(change={})=>call("/_publish/"+lane,{method:"PUT",headers:{...signed,...change},body});
    assert.equal((await put({Origin:base})).status,405);
    assert.equal((await put({"Content-Length":"0"})).status,413);
    assert.equal((await put({"Content-Length":"9"})).status,400);
    assert.equal((await put({"X-Demo-Signature":"short"})).status,405);
    assert.equal((await put()).status,204);
  }
  assert.deepEqual(calls,[["demo","paper"],["research","research"],["view","view"]]
    .map(([lane,key])=>[origin+"/_publish/"+lane,key]));
});

test("a timeout, missing setting, redirect, private login or false receipt never selects the previous store",async t=>{
  let problem;
  const outbound=t.mock.method(globalThis,"fetch",async()=>problem());
  for (const change of [{SITES_SERVICE:""},{DISPLAY_BACKEND:"invalid"},
    {SITES_SERVICE:JSON.stringify({origin:origin+".example.org",token:"test"})}])
    assert.equal((await call("/api/view/index",{},change)).status,503);
  assert.equal(outbound.mock.callCount(),0);
  for (problem of [()=>{throw Error("private fault");},()=>Response.redirect("https://example.org"),
      ()=>new Response("login",{headers:{"Content-Type":"text/html"}}),
      ()=>new Response(null,{status:204}),()=>new Response("details",{status:500,headers:ack})]) {
    const down=await call("/api/view/index");
    assert.equal(down.status,503);
    assert.equal(await down.text(),"");
    assert.equal(await (await call("/api/demo")).json(),null);
    assert.equal((await call("/_publish/demo",{method:"PUT",headers:signed,body:"abc"})).status,503);
  }
  problem=()=>new Response("private detail",{status:422,headers:ack});
  const result=await call("/_publish/view",{method:"PUT",headers:signed,body:"abc"});
  assert.equal(result.status,422);
  assert.equal(await result.text(),"");
});
