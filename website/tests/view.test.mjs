import assert from "node:assert/strict";
import { test } from "node:test";
import { gzipSync } from "node:zlib";
import { createHash } from "node:crypto";
import { DemoSnapshot } from "../feed.mjs";
import { validView, viewName } from "../view.mjs";
import web from "../worker.mjs";

const host="https://quantpixie.com";
const now=Math.floor(Date.now()/1000);
const pulse={asof:now-1,day:"2026-01-01",open:false,stream:false,
  ticks:Object.fromEntries(["NVDA","SPY"].map(s=>[s,{quote:{price:34.25},live:{e:1,n:1,m:[],s:0,d:null}}]))};
const series=interval=>({interval,asof:now-1,prev_close:34,live:{},bars:[["2026-01-02",34,36,33,35,300]],
  ranges:Object.fromEntries("1D 5D 1M 3M 6M YTD 1Y 5Y ALL".split(" ").map(k=>[k,["2026-01-01",null]]))});
const intervals=["1d","1w","1mo",...["1m","5m","15m","30m","1h","4h"].flatMap(i=>[i,i+"-ext"])];
const blank=keys=>Object.fromEntries(keys.split(" ").map(k=>[k,null]));
function library(asof) {
  const index={symbols:["NVDA"],asof,reports:{NVDA:0},batches:[],buckets:[],sources:[]};
  const home={...blank("data_mode market_error market_open stream benchmark advisories plan review_progress arrangements unattended unattended_steps urgent stats llm_ready queue trading alerts news_page"),watchlist:[{symbol:"NVDA"}]};
  const stock={...blank("data_mode sparkline asof profile filings earnings market options fundamentals valuation holdability moves setting name plan background watch comparison advisory news_flow job waiting errors trading facts replay recent marks news_page"),symbol:"NVDA",quote:{price:34.25},history:[]};
  const defaults={...blank("meta settings settings/tuning trading/night team models prompts models/usage analysis-timing calibration intraday decision-replay"),status:{account:null}};
  const data={index};
  for (const lang of ["zh","en"]) {
    data[lang+"-defaults"]=defaults;
    data[lang+"-home"]=home;
    data[lang+"-stock-NVDA"]=stock;
    data[lang+"-scorecard"]={groups:[]};
  }
  const files=Object.fromEntries(Object.entries(data).map(([k,v])=>
    [k,createHash("sha256").update(JSON.stringify(v)).digest("hex")]));
  return {data,files};
}

async function instance(){
  const keys=await crypto.subtle.generateKey("Ed25519",true,["sign","verify"]);
  const memory=new Map();
  const store={
    get:k=>structuredClone(memory.get(k)),
    put:(k,v)=>{for(const [name,value] of typeof k==="string"?[[k,v]]:Object.entries(k)) memory.set(name,structuredClone(value));},
    delete:k=>{for(const key of [k].flat()) memory.delete(key);},
    list:({prefix})=>new Map([...memory].filter(([key])=>key.startsWith(prefix))),
  };
  const target=new DemoSnapshot({storage:store,blockConcurrencyWhile:cb=>cb()});
  const env={STORE:{idFromName:s=>s,get:id=>{assert.equal(id,"advisor-view-v2");return target;}},
    VIEW_DISTRIBUTION:"licensed",
    VERIFY_VIEW:Buffer.from(await crypto.subtle.exportKey("raw",keys.publicKey)).toString("base64")};
  async function send(op,payload={},override={},extra={}) {
    const body=gzipSync(JSON.stringify({scope:"advisor-view-v2",op,sent:now,...payload}));
    const signature=Buffer.from(await crypto.subtle.sign("Ed25519",keys.privateKey,body)).toString("base64");
    const headers={"X-Demo-Signature":signature,"Content-Length":String(body.length),...extra};
    const request=new Request(host+"/_publish/view",{method:"PUT",body,headers});
    return web.fetch(request,{...env,...override});
  }
  const get=(name,init={},options={})=>web.fetch(new Request(host+"/api/view/"+name,init),{...env,...options});
  return {send,get,memory};
}

test("the market channel rejects private overlays, unlisted instruments and shape changes",()=>{
  const sample=series("1d");
  assert.ok(validView("chart-NVDA-1d",sample));
  assert.ok(validView("pulse",pulse));
  const stream={provider:"alpaca",state:"live",feed:"sip"};
  assert.ok(validView("pulse",{...pulse,stream}));
  for (const patch of [{orders:"live"},{symbols:32},{state:"user info"},{feed:"private"},{detail:"account"}])
    assert.ok(!validView("pulse",{...pulse,stream:{...stream,...patch}}));
  assert.ok(!validView("pulse",{...pulse,asof:now-901}));
  assert.ok(!validView("pulse",{...pulse,ticks:{...pulse.ticks,OTHER:pulse.ticks.NVDA}}));
  assert.ok(!validView("chart-NVDA-1d",{...sample,bars:[...sample.bars,...sample.bars]}));
  assert.ok(!validView("chart-NVDA-1m",sample));
  assert.ok(!validView("chart-NVDA-1d",{...sample,orders:[]}));
  assert.ok(!validView("chart-NVDA-1d",{...sample,live:{...sample.live,position:{shares:1}}}));
  for (const name of ["../../login","paper","chart-OTHER-1d","chart-NVDA-1w-ext","zh-report-0","en-stock-MSFT","config"]) assert.ok(!viewName(name));
  const stock=library(now).data["zh-stock-NVDA"];
  assert.ok(validView("zh-stock-NVDA",stock));
  for (const payload of [{account:{}},{private_note:"text"},{position:{shares:1}},{orders:[{id:1}]},
    {url:"https://example.com/x?signature=private"},{text:"[d:position]"}]) {
    assert.ok(!validView("zh-stock-NVDA",{...stock,plan:{preview:payload}}));
  }
});

test("the full view needs independent opt-in, a signed fresh body and valid scope",async()=>{
  const {send,get}=await instance();
  assert.equal((await get("index",{}, {VIEW_DISTRIBUTION:undefined})).status,404);
  assert.equal((await get("index?symbol=NVDA")).status,404);
  assert.equal((await get("index",{method:"POST"})).status,405);
  assert.equal((await get("index",{headers:{"sec-fetch-site":"cross-site"}})).status,404);
  assert.equal((await send("withdraw",{},{VERIFY_VIEW:""})).status,404);
  assert.equal((await send("withdraw",{},{},{Origin:host})).status,405);
  assert.equal((await send("withdraw",{},{},{"X-Demo-Signature":"A".repeat(86)+"=="})).status,403);
  assert.equal((await send("withdraw",{sent:now-240})).status,422);
  assert.equal((await send("withdraw",{scope:"paper-v1"})).status,422);
  assert.equal((await send("market",{items:[["pulse",JSON.stringify({...pulse,password:"fiction"})]]})).status,422);
  assert.equal((await get("pulse")).status,503);
});

test("staged reports are invisible until complete, sealed, paired and committed, and can be withdrawn",async()=>{
  const {send,get,memory}=await instance();
  const revision=now-5;
  const {data,files}=library(revision);
  const batch=names=>names.map(k=>[k,JSON.stringify(data[k])]);
  const items=intervals.map(i=>["chart-NVDA-"+i,JSON.stringify(series(i.split("-")[0]))]);
  items.push(["pulse",JSON.stringify(pulse)]);
  const begin=await send("begin",{revision,files});
  assert.deepEqual((await begin.json()).sort(),Object.keys(files).sort());
  assert.equal((await send("stage",{revision,items:batch(["index"])})).status,204);
  assert.equal((await get("index")).status,503);
  assert.equal((await send("commit",{revision})).status,409);
  const missing=await (await send("begin",{revision,files})).json();
  assert.ok(!missing.includes("index"));
  assert.equal((await send("stage",{revision,items:[["zh-scorecard","{}"]]})).status,422);
  assert.equal((await send("stage",{revision,items:batch(missing)})).status,204);
  assert.equal((await send("commit",{revision})).status,409);
  assert.equal((await send("market",{items})).status,204);
  assert.equal((await send("commit",{revision})).status,204);
  const stock=await get("zh-stock-NVDA");
  assert.equal(stock.headers.get("cache-control"),"private, no-store");
  assert.deepEqual(await stock.json(),data["zh-stock-NVDA"]);
  assert.equal((await get("chart-NVDA-4h-ext")).status,200);
  assert.equal((await get("zh-report-1")).status,404);
  assert.equal((await get("index",{method:"HEAD"})).body,null);
  const next=library(revision+1);
  assert.deepEqual(await (await send("begin",{revision:revision+1,files:next.files})).json(),["index"]);
  assert.equal((await get("index").then(r=>r.json())).asof,revision);
  assert.equal((await send("begin",{revision:revision-2,files})).status,409);
  const current=memory.get("current");
  memory.set("current",{...current,asof:now-901});
  assert.equal((await get("zh-home")).status,503);
  memory.set("current",current);
  assert.equal((await send("withdraw",{sent:now+1})).status,204);
  assert.equal((await get("index")).status,503);
  assert.equal((await send("market",{items})).status,409);
  assert.ok(![...memory.keys()].some(k=>k.startsWith("file:") || k.startsWith("live:")));
});

test("cached charts keep the same style policy after revalidation in both locales", async()=>{
  for (const path of ["/demo/","/zh/demo/"]) {
    const policies=[];
    for (const status of [200,304]) {
      const res=await web.fetch(new Request(host+path),{ASSETS:{
        fetch:()=>new Response(null,{status,headers:{"Content-Security-Policy":"default-src 'self'"}}),
      }});
      assert.equal(res.status,status);
      policies.push(res.headers.get("Content-Security-Policy"));
    }
    assert.equal(policies[0],policies[1]);
    assert.match(policies[0],/style-src 'self' 'unsafe-inline'; script-src 'self';/);
  }
});
