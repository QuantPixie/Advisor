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
  return {send,get,memory,store};
}

test("public press terms are only recognized in vendor text, never in linked analysis",()=>{
  const title="Issuer faces a trade secret dispute";
  const row={id:1,symbols:["NVDA"],title};
  const detail={id:1,bucket:0,content:title,facts:[{claim:title}]};
  assert.equal(validView("en-news-0",[row]),true);
  assert.equal(validView("stories-1",[detail]),true);
  assert.equal(validView("stories-1",[{...detail,advisories:[{title}]}]),false);
  assert.equal(validView("zh-news-0",[{...row,publisher:title}]),false);
  assert.equal(validView("en-scorecard",{title}),false);
  for (const suffix of ["secret deal=private","password private","secret private","api_key: private",
                         "your account contains","[position]"]) {
    assert.equal(validView("news-0",[{...row,title:title+". "+suffix}]),false);
  }
});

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

test("a market document costs one row and its own timestamp prevents rollback",async()=>{
  const {send,memory,store}=await instance();
  const put=store.put;
  let writes=0;
  store.put=(rows,...args)=>{
    writes+=typeof rows==="string" ? 1 : Object.keys(rows).length;
    return put(rows,...args);
  };
  const name="chart-NVDA-1m";
  const before=series("1m");
  // A live upgrade can still find the old, separately stored timestamp.
  memory.set("at:"+name,now-3);
  memory.set("live:"+name,JSON.stringify({...before,asof:now-3}));
  const market=(chart,tick)=>send("market",{items:[[name,JSON.stringify(chart)],["pulse",JSON.stringify(tick)]]});
  assert.equal((await market(before,pulse)).status,204);
  assert.equal(writes,2);
  assert.equal((await market({...before,asof:now-2},{...pulse,asof:now-2})).status,204);
  assert.equal((await market(before,pulse)).status,204);
  assert.equal(writes,2);
  assert.equal(JSON.parse(memory.get("live:"+name)).asof,now-1);
  assert.equal(JSON.parse(memory.get("live:pulse")).asof,now-1);
});

test("a signed delivery interrupted in storage is retryable and leaks no diagnostic",async()=>{
  const {send,store}=await instance();
  store.put=()=>{throw new Error("Private storage failure");};
  const result=await send("market",{items:[["pulse",JSON.stringify(pulse)]]});
  assert.equal(result.status,503);
  assert.equal(await result.text(),"");
  assert.equal((await send("market",{items:[["pulse","invalid"]]})).status,400);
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
  // Neither an old timestamp left behind by a withdrawal nor an expired
  // document with a newer, separate timestamp can qualify a new edition.
  const key="chart-NVDA-4h-ext";
  const chart=memory.get("live:"+key);
  memory.set("at:"+key,now);
  memory.delete("live:"+key);
  assert.equal((await send("commit",{revision})).status,409);
  memory.set("live:"+key,JSON.stringify({...series("4h"),asof:now-901}));
  assert.equal((await send("commit",{revision})).status,409);
  memory.set("live:"+key,chart);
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

test("a bilingual archive commits only with matching English, Chinese and source files",async()=>{
  const {send,get,memory}=await instance();
  const market=intervals.map(i=>["chart-NVDA-"+i,JSON.stringify(series(i.split("-")[0]))]);
  market.push(["pulse",JSON.stringify(pulse)]);
  assert.equal((await send("market",{items:market})).status,204);
  const bilingual=revision=>{
    const {data}=library(revision);
    Object.assign(data.index,{languages:["en","zh"],batches:["news-0"],buckets:[1]});
    for (const code of ["","zh-","en-"]) {
      const title=code==="en-"?"Factory opens":"工厂开工";
      data[code+"news-0"]=[{id:1,title,symbols:["NVDA"]}];
      data[code+"stories-1"]=[{id:1,content:title,bucket:0}];
    }
    return data;
  };
  const first=bilingual(now-10);
  assert.ok(!validView("index",{...first.index,languages:["en"]}));
  assert.ok(!validView("index",{...first.index,languages:["zh","en"]}));
  assert.ok(!viewName("fr-news-0"));
  assert.ok(!viewName("zh-en-news-0"));
  assert.ok(!validView("en-stories-1",[{id:1,bucket:0,content:"[d:position]"}]));
  assert.ok(!validView("zh-news-0",[{id:1,symbols:["NVDA"],orders:["fake"]}]));
  const stage=async data=>{
    const revision=data.index.asof;
    const files=Object.fromEntries(Object.entries(data).map(([k,v])=>
      [k,createHash("sha256").update(JSON.stringify(v)).digest("hex")]));
    const requested=await (await send("begin",{revision,files})).json();
    const items=requested.map(k=>[k,JSON.stringify(data[k])]);
    assert.equal((await send("stage",{revision,items})).status,204);
    return (await send("commit",{revision})).status;
  };
  assert.equal(await stage(first),204);
  assert.equal((await (await get("en-news-0")).json())[0].title,"Factory opens");
  assert.equal((await (await get("zh-news-0")).json())[0].title,"工厂开工");
  assert.deepEqual(await (await get("stories-1")).json(),first["stories-1"]);
  for (const [n,absent] of ["en-news-0","zh-stories-1","stories-1"].entries()){
    const partial=bilingual(now-9+n);
    delete partial[absent];
    assert.equal(await stage(partial),422);
    assert.deepEqual(await (await get("index")).json(),first.index);
  }
  const index=memory.get("current").files.index;
  const review={revision:first.index.asof,index,checked:now-2};
  assert.equal((await send("review",{...review,index:"0".repeat(64)})).status,409);
  assert.equal((await send("review",{...review,revision:now-1})).status,422);
  assert.equal((await send("review",{...review,checked:now-1000})).status,422);
  assert.equal((await send("review",{...review,extra:"draft"})).status,422);
  assert.equal((await send("review",review)).status,204);
  assert.equal((await send("review",{...review,checked:now-3})).status,409);
  const originalClock=Date.now;
  try {
    // The reports are now past the normal timeout, the review and feed are still current.
    Date.now=()=>(now+895)*1000;
    assert.deepEqual(await (await get("index")).json(),{...first.index,review_pending:now-2});
    assert.deepEqual(await (await get("en-stories-1")).json(),first["en-stories-1"]);
    assert.deepEqual(await (await get("zh-stories-1")).json(),first["zh-stories-1"]);
    assert.equal((await get("chart-NVDA-1d")).status,200);
    const ticks=structuredClone(pulse);
    ticks.ticks.NVDA.quote.price=37.61;
    ticks.asof=now+895;
    assert.equal((await send("market",{sent:ticks.asof,items:[["pulse",JSON.stringify(ticks)]]})).status,204);
    assert.equal((await (await get("pulse")).json()).ticks.NVDA.quote.price,37.61);
    Date.now=()=>(now+900)*1000;
    assert.equal((await get("index")).status,503);
  } finally { Date.now=originalClock; }
  // Put the synthetic clock and market reading back in step.
  memory.set("live:pulse",JSON.stringify(pulse));
  const second=bilingual(now-1);
  assert.equal(await stage(second),204);
  assert.deepEqual(await (await get("index")).json(),second.index);
  assert.equal((await send("review",review)).status,409);
  assert.equal((await send("withdraw")).status,204);
  assert.equal((await send("review",{...review,sent:now+1})).status,409);
  assert.equal((await get("index")).status,503);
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

test("a signed public record cannot skip a loss, change language or silently reset tracking", async()=>{
  const {send,get}=await instance();
  const market=intervals.map(i=>["chart-NVDA-"+i,JSON.stringify(series(i.split("-")[0]))]);
  market.push(["pulse",JSON.stringify(pulse)]);
  assert.equal((await send("market",{items:market})).status,204);
  const since=now-3000000;
  const edition=(asof, count=2)=>{
    const {data}=library(asof);
    const history=Array.from({length:count},(_,i)=>({symbol:"NVDA",id:i+1,stance:"buy",
      created_at:new Date((since+100+i)*1000).toISOString()}));
    data.index.reports.NVDA=count;
    const removed={total:0,paired:[0,0,0],behind:[0,0,0]};
    const result={since,asof,absent:{history:removed,forward:removed},
      rows:history.map(({symbol,id,stance},i)=>({symbol,id,stance,written:since+100+i,confirmed:since+2000,
        windows:[["2026-12-01","2026-12-08",id===count ? -4 : 6,2,false],null,null]}))};
    if (count>1024) {
      data.index.result_parts=1;
      data["results-1"]={...result,rows:result.rows.splice(1024)};
    }
    for (const lang of ["en","zh"]) {
      data[lang+"-scorecard"]={record:structuredClone(result)};
      data[lang+"-stock-NVDA"].history=history;
      for (const row of history) data[lang+"-report-"+row.id]={
        ...blank("trigger news_ids conviction importance price model"),...row,
        context:{},headline:"Fictional report",analysis:{summary:"Illustrative"},
      };
    }
    return data;
  };
  const commit=async data=>{
    const revision=data.index.asof;
    const files=Object.fromEntries(Object.entries(data).map(([k,v])=>
      [k,createHash("sha256").update(JSON.stringify(v)).digest("hex")]));
    const request=await send("begin",{revision,files});
    assert.equal(request.status,200);
    const requested=await request.json();
    for (let i=0;i<requested.length;i+=64) {
      const items=requested.slice(i,i+64).map(k=>[k,JSON.stringify(data[k])]);
      assert.equal((await send("stage",{revision,items})).status,204);
    }
    return (await send("commit",{revision})).status;
  };
  assert.equal(await commit(edition(now-7)),204);
  const omitted=edition(now-6);
  for (const lang of ["en","zh"]) omitted[lang+"-scorecard"].record.rows.pop();
  assert.equal(await commit(omitted),422);
  const mixed=edition(now-5);
  mixed["en-scorecard"].record.rows[1].windows[0][2]=20;
  assert.equal(await commit(mixed),422);
  const reset=edition(now-4);
  for (const lang of ["en","zh"]) delete reset[lang+"-scorecard"].record;
  assert.equal(await commit(reset),422);
  assert.equal((await (await get("zh-scorecard")).json()).record.rows[1].windows[0][2],-4);
  assert.equal(await commit(edition(now-3,1025)),204);
  const page=await (await get("results-1")).json();
  assert.equal(page.rows.length,1);
  assert.equal(page.rows[0].id,1025);
  assert.equal(page.rows[0].windows[0][2],-4);
  const stale=edition(now-2,1025);
  stale["results-1"].asof--;
  assert.equal(await commit(stale),422);
  assert.equal((await (await get("index")).json()).asof,now-3);
});

test("an item hold keeps independent report links stable and releases both languages together", async()=>{
  const {send,get}=await instance();
  const market=intervals.map(i=>["chart-NVDA-"+i,JSON.stringify(series(i.split("-")[0]))]);
  market.push(["pulse",JSON.stringify(pulse)]);
  assert.equal((await send("market",{items:market})).status,204);
  const edition=(asof,ids,held)=>{
    const {data}=library(asof);
    const index=data.index;
    Object.assign(index,{languages:["en","zh"],reports:{NVDA:ids.length}});
    if (held) Object.assign(index,{held,report_ids:ids});
    for (const lang of index.languages) {
      data[lang+"-stock-NVDA"].history=ids.map(id=>({symbol:"NVDA",id}));
      for (const id of ids) data[lang+"-report-"+id]={
        ...blank("created_at trigger news_ids stance conviction importance price model"),id,
        symbol:"NVDA",context:{},headline:"Edition "+id,analysis:{summary:"Illustration "+id},
      };
    }
    return data;
  };
  const commit=async data=>{
    const revision=data.index.asof;
    const files=Object.fromEntries(Object.entries(data).map(([k,v])=>
      [k,createHash("sha256").update(JSON.stringify(v)).digest("hex")]));
    const requested=await (await send("begin",{revision,files})).json();
    const items=requested.map(k=>[k,JSON.stringify(data[k])]);
    assert.equal((await send("stage",{revision,items})).status,204);
    return (await send("commit",{revision})).status;
  };
  const held={news:2,reports:1,since:now-7200};
  const partial=edition(now-5,[1,3],held);
  assert.ok(validView("index", partial.index));
  for (const patch of [{since:0},{since:now+1},{news:-1},{news:1.5},{reports:"1"},
    {reports:40001},{details:"hidden"},{news:0,reports:0}])
    assert.ok(!validView("index",{...partial.index,held:{...held,...patch}}));
  for (const ids of [[1,1],[3,1],[0,1],[1,4],[3],[1,2],[],null,"3"])
    assert.ok(!validView("index",{...partial.index,report_ids:ids}));
  const {languages,...withoutLanguages}=partial.index;
  assert.ok(!validView("index",withoutLanguages));
  const {held:omit,...withoutNotice}=partial.index;
  assert.ok(!validView("index",withoutNotice));
  assert.equal(await commit(partial),204);
  assert.deepEqual(await (await get("index")).json(),partial.index);
  for (const lang of languages) {
    assert.equal((await get(lang+"-report-2")).status,404);
    assert.equal((await (await get(lang+"-report-3")).json()).id,3);
  }
  const broken=edition(now-4,[1,3],held);
  broken["en-stock-NVDA"].history[1].id=2;
  assert.equal(await commit(broken),422);
  const missing=edition(now-3,[1,3],held);
  delete missing["zh-report-3"];
  assert.equal(await commit(missing),422);
  assert.deepEqual(await (await get("index")).json(),partial.index);
  assert.equal(await commit(edition(now-1,[1,2,3])),204);
  assert.equal((await (await get("index")).json()).held,undefined);
  for (const lang of languages) {
    assert.equal((await (await get(lang+"-report-2")).json()).id,2);
    assert.equal((await (await get(lang+"-report-3")).json()).id,3);
  }
});
