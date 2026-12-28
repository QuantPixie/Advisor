// Full research and market data require a distinct, explicitly enabled publication.
// The authenticated operator can push presentation files. Neither this worker nor a
// browser can ask the operator to read, analyse, trade or handle a search.
const now = () => Math.floor(Date.now() / 1000);
const allowed = ["NVDA", "AAPL", "TSLA"];
const instrument = s => allowed.includes(s);
const chart = /^chart-(NVDA|AAPL|TSLA)-((?:1m|5m|15m|30m|1h|4h)(?:-ext)?|1d|1w|1mo)$/;
const fixed = /^(?:index|results-[1-9]\d?|(?:zh|en)-(?:home|defaults|scorecard|stock-(?:NVDA|AAPL|TSLA)|report-[1-9]\d{0,8})|(?:(?:en|zh)-)?(?:news|stories)-\d{1,5})$/;
const resultsPerFile = 1024;
export const viewName = k => typeof k === "string" && (fixed.test(k) || chart.test(k) || k === "pulse");
const scope = "advisor-view-v2";
const headers = {
  "Content-Type":"application/json", "Cache-Control":"private, no-store",
  "X-Content-Type-Options":"nosniff", "Referrer-Policy":"no-referrer",
  "Cross-Origin-Resource-Policy":"same-origin", "X-Robots-Tag":"noindex",
};
const empty = status => new Response(null,{status,headers});
const json = v => Response.json(v,{headers});
const encoder = new TextEncoder();
const unbase = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
const hash = async buf => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",buf)),
  n => n.toString(16).padStart(2,"0")).join("");
const isObject = o => !!o && typeof o === "object" && !Array.isArray(o);
const exact = (o, names) => isObject(o) && Object.keys(o).sort().join(" ") === names.split(" ").sort().join(" ");
const subset = (o, names) => isObject(o) && Object.keys(o).every(k=>names.split(" ").includes(k));
const int = n => Number.isSafeInteger(n) && n >= 0;
const equal = (a,b) => JSON.stringify(a) === JSON.stringify(b);
const fresh = (t, seconds=900) => int(t) && t >= now()-seconds && t <= now()+30;
const roster = syms => Array.isArray(syms) && syms.length > 0 &&
  equal(syms,allowed.filter(k=>syms.includes(k)));
const joined = (syms,keys) => keys.length===syms.length && syms.every(k=>keys.includes(k));
const pattern = /^[0-9a-f]{64}$/;
const identity = n => typeof n === "string" && pattern.test(n);
const keyFor = (name,id) => "file:"+name+":"+id;
const stockKeys = "symbol data_mode sparkline asof profile filings earnings market options fundamentals valuation holdability moves setting name quote plan background watch comparison advisory history news_flow job waiting errors trading facts replay recent marks news_page";
const reportKeys = "id symbol created_at trigger news_ids stance conviction importance headline price analysis context model";
const homeKeys = "data_mode market_error market_open stream benchmark watchlist advisories plan review_progress arrangements unattended unattended_steps urgent stats llm_ready queue trading alerts news_page";
const newsKeys = "id source publisher tier title summary url published_at symbols cluster_id status importance sentiment event_type summary_zh flags";
const details = "id bucket content facts advisories signals_at signals";
const factoryKeys = "meta settings settings/tuning trading/night status team models prompts models/usage analysis-timing calibration intraday decision-replay";
const forbidden = /^(?:__proto__|constructor|prototype|account(_id|_number)?|positions?|portfolio|holdings|cost_basis|held_(?:shares|cost|value)|fills|order_id|orders|client_order_id|ledger|auth|api_?key|password|private_?key|secret|(?:access_|refresh_)?token|ticket|unreali[sz]ed(?:_pct)?|realized_pl|credentials?|transactions?|transaction_id|messages|private_note|reader_position|authorization|conversation|cookie|balance|buying_power)$/i;
const unsafe = /(?:\[(?:d:)?(?:position|reader_position|account|holding|orders?|ticket|portfolio)\]|(?:https?:\/\/|file:\/\/)(?:localhost\b|127\.|10\.|192\.168\.|[^\s/]+@)|(?:\/home\/|\/scratch\/|\/Users\/)|(?:api[_-]?key|bearer|secret|password)\s*[:=： ]|持仓成本|持仓均价|浮动盈亏|我的持仓|你的账户|your (?:portfolio|account) (?:balance|value|number|id|contains|has|holds)|账面[亏赚][了损]?\s*\d|unreali[sz]ed p[&/]?l)/i;

// The issuer feed also covers trade-secret litigation. Limit this vocabulary
// to direct vendor fields. Report quotes, linked advisories and alert text
// continue through the full check. See PRESS_TERMS in public_research/archive.
const pressTerms = /\b(?:BestSecret|trade secret (?:dispute|theft|and supplier)|secret (?:testimony|demand for Apple|technical order|agreement|China deal|deal|service|encryption (?:keys?|backdoors?|systems?|methods?|loopholes?|secrets?)))(?=$|[,.!?"'”’)](?:['”’])?(?:\s|$)| [A-Za-z])/gi;
function pressField(parent,key) {
  if (parent==="page" && ["news_page","recent","facts"].includes(key)) return "feed";
  if (parent==="feed" && key==="items") return "news";
  if (parent==="stories" && key==="facts") return "news";
  if (parent==="stories" && key==="content" || parent==="news" &&
      ["title","summary","claim","prior_claim","later_claim"].includes(key)) return "text";
  return "";
}

// The native settings pages use a newly initialized, offline Advisor. Its empty
// placeholders and provider field names are not account records.
function safe(value, factory=false, depth=0, parent="", press="") {
  if (depth>40) return false;
  if (Array.isArray(value)) return value.every(x=>safe(x,factory,depth+1,parent,press==="text" ? "" : press));
  if (isObject(value)) {
    for (const [k,v] of Object.entries(value)) {
      if (forbidden.test(k)) {
        const placeholder = v===null || v==="" || v===false || (Array.isArray(v) && !v.length);
        if (!placeholder && !(factory && k==="orders" && ["roles","triggers"].includes(parent)
                && ["string","boolean"].includes(typeof v))) return false;
      }
      if (!safe(v,factory,depth+1,k,press && pressField(press,k))) return false;
    }
  } else if (typeof value === "string") {
    if (value.length > 131072) return false;
    if (!factory && unsafe.test(value) &&
        (press!=="text" || unsafe.test(value.replace(pressTerms,"…")))) return false;
    if (parent === "url" || parent === "prior_url") {
      if (value) {
        try {
          const u = new URL(value);
          if (!["http:","https:"].includes(u.protocol) || u.username || u.password ||
            u.search || u.hash || u.hostname.endsWith(".internal") || u.hostname.endsWith(".local")) return false;
        } catch { return false; }
      }
    }
  } else if (typeof value==="number" && !Number.isFinite(value)) return false;
  return true;
}
const quoteKeys = "price prev_close change_pct as_of volume open high low bid ask";
const chartKeys = "source stream provisional price_only overnight allow_day allow_tick minutes bucket day counted n epoch covered streaming as_of";
const quote = q => subset(q,quoteKeys) && Object.values(q).every(v=>
  v===null || Number.isFinite(v) || (typeof v==="string" && /^[0-9-T:+.Z]{10,40}$/.test(v)));
function validMarket(name,v) {
  if (!fresh(v?.asof)) return false;
  if (name === "pulse") {
    const status = v.stream;
    const accepted = typeof status==="boolean" ||
      (exact(status,"state feed provider") && status.provider==="alpaca" &&
       ["live","off","connecting","busy","down","refused"].includes(status.state) &&
       ["","iex","sip"].includes(status.feed));
    return exact(v,"ticks asof day open stream") && accepted && typeof v.open==="boolean"
      && /^\d{4}-\d{2}-\d{2}$/.test(v.day) && isObject(v.ticks) && Object.hasOwn(v.ticks,"SPY")
      && Object.keys(v.ticks).length>=2 && Object.entries(v.ticks).every(([s,row])=>
        (s==="SPY" || instrument(s)) && exact(row,"quote live") && quote(row.quote)
        && exact(row.live,"e n s m d") && safe(row.live));
  }
  const m = chart.exec(name);
  if (!m || !exact(v,"interval asof bars live prev_close ranges") || v.interval!==m[2].split("-")[0] ||
    !exact(v.ranges,"1D 5D 1M 3M 6M YTD 1Y 5Y ALL") ||
    !Object.values(v.ranges).every(row=>Array.isArray(row) && row.length===2 &&
      /^\d{4}-\d{2}-\d{2}$/.test(row[0]) && (row[1]===null || int(row[1]) || /^\d{4}-\d{2}-\d{2}$/.test(row[1]))) ||
    !(v.prev_close===null || Number.isFinite(v.prev_close)) || !subset(v.live,chartKeys) || !safe(v.live)) return false;
  return Array.isArray(v.bars) && v.bars.length>0 && v.bars.length<50000 && v.bars.every((bar,i)=>
    Array.isArray(bar) && bar.length===6 && (int(bar[0]) || /^\d{4}-\d{2}-\d{2}$/.test(bar[0]))
    && (!i || bar[0]>v.bars[i-1][0]) && bar.slice(1).every(Number.isFinite));
}
function validIndex(v) {
  // Older seals contain only the source-language news archive. A bilingual
  // seal must contain both complete localizations and all original excerpts.
  let fields = "asof symbols reports batches buckets sources";
  if (Object.hasOwn(v || {},"result_parts")) {
    if (!isObject(v.reports) || !Object.values(v.reports).every(int) ||
        !int(v.result_parts) || !v.result_parts ||
        v.result_parts!==Math.floor((Object.values(v.reports).reduce((a,b)=>a+b,0)-1)/resultsPerFile))
      return false;
    fields += " result_parts";
  }
  if (v?.languages) {
    if (!equal(v.languages,["en","zh"])) return false;
    fields += " languages";
    if (v.held) {
      const h = v.held;
      if (!exact(h,"news reports since") || !Object.values(h).every(int) ||
          !h.since || h.since>v.asof || h.news>320000 || h.reports>40000 || !(h.news+h.reports)) return false;
      fields += " held";
      if (v.report_ids) {
        const ids=v.report_ids;
        if (!Array.isArray(ids) || !ids.length || ids.length>40000 ||
            !ids.every((n,i)=>int(n) && n>0 && n<=40000 && (!i || ids[i-1]<n)) ||
            ids.at(-1)<=ids.length || ids.at(-1)-ids.length>h.reports ||
            !isObject(v.reports) || !Object.values(v.reports).every(int) ||
            ids.length!==Object.values(v.reports).reduce((a,b)=>a+b,0)) return false;
        fields += " report_ids";
      }
    }
  }
  return exact(v,fields) && fresh(v.asof) &&
    roster(v.symbols) && isObject(v.reports) && joined(v.symbols,Object.keys(v.reports)) &&
    Object.values(v.reports).every(n=>int(n)&&n<=40000) &&
    Array.isArray(v.batches) && v.batches.every((s,i)=>s==="news-"+i) &&
    Array.isArray(v.buckets) && v.buckets.every(n=>int(n)&&n<128) &&
    new Set(v.buckets).size===v.buckets.length && Array.isArray(v.sources);
}
function complete(index, files) {
  if (!validIndex(index)) return false;
  const needed = ["index", ...index.batches, ...index.buckets.map(k=>"stories-"+k)];
  const originals = needed.slice(1);
  for (const lang of index.languages || []) needed.push(...originals.map(name=>lang+"-"+name));
  for (let i=1;i<=index.result_parts;i++) needed.push("results-"+i);
  const total = Object.values(index.reports).reduce((sum,n)=>sum+n,0);
  if (total>40000 || total*2>Object.keys(files).length) return false;
  for (const lang of ["en","zh"]) {
    for (const part of ["home","defaults","scorecard"]) needed.push(lang+"-"+part);
    for (const s of index.symbols) needed.push(lang+"-stock-"+s);
    for (let i=0;i<total;i++) needed.push(lang+"-report-"+(index.report_ids?.[i] ?? i+1));
  }
  return needed.length===Object.keys(files).length && needed.every(k=>identity(files[k]));
}
const report = row => exact(row,reportKeys) && int(row.id) && instrument(row.symbol) &&
  isObject(row.context) && isObject(row.analysis) && !!row.analysis.summary && !!row.headline;
const day = text => typeof text === "string" && /^\d{4}-\d{2}-\d{2}$/.test(text) &&
  Number.isFinite(Date.parse(text)) && new Date(text).toISOString().slice(0,10) === text;
function validPrediction(a) {
  if (!Array.isArray(a) || a.length !== 6 || !int(a[0]) || a[0] > 100 ||
      !a.every(v=>Number.isFinite(v) && Math.abs(v)<=1000)) return false;
  const [p,lo,center,hi,floor,cap]=a;
  return lo<=center && center<=hi && lo<hi && -100<=floor && floor<cap &&
    (lo<=0 || p>=90) && (hi>=0 || p<=10) && (lo>=0 || p<=90) && (hi<=0 || p>=10);
}
function validRecord(value) {
  if (!exact(value,"since asof absent rows") || !int(value.asof) || !value.asof ||
      !exact(value.absent,"history forward") || !Array.isArray(value.rows) || value.rows.length>resultsPerFile ||
      !(value.since===null || int(value.since) && value.since>0 && value.since<=value.asof))
    return false;
  for (const counts of Object.values(value.absent)) {
    if (!exact(counts,"total paired behind") || !int(counts.total) || !value.since && counts.total ||
        ![counts.paired,counts.behind].every(a=>Array.isArray(a) && a.length===3 && a.every(int)) ||
        !counts.paired.every((n,i)=>counts.behind[i]<=n && n<=counts.total)) return false;
  }
  const ids = new Set();
  for (const row of value.rows) {
    const base="id symbol written stance confirmed windows";
    if (!(exact(row,base) || exact(row,base+" prediction update") &&
          validPrediction(row.prediction) && typeof row.update==="boolean") || !instrument(row.symbol) ||
        !int(row.id) || !row.id || ids.has(row.id) || !int(row.written) || !row.written || row.written>value.asof ||
        !["buy","accumulate","hold","watch","reduce","avoid"].includes(row.stance)) return false;
    ids.add(row.id);
    const at = row.confirmed;
    if (value.since && row.written>value.since
      ? !int(at) || at>value.asof || at!==0 && at<row.written : at!==null) return false;
    if (!Array.isArray(row.windows) || row.windows.length!==(at===0?0:3) ||
      !row.windows.every(w=>w===null || Array.isArray(w) && w.length===5 && day(w[0]) && day(w[1]) &&
        w[0]<w[1] && w.slice(2,4).every(n=>n===null || Number.isFinite(n)) && typeof w[4]==="boolean")) return false;
  }
  return true;
}
const lineStates = "touched touched_before not_touched withdrawn conditional unknown";
const events = "deal filing regulatory financing other news initial scheduled anomaly manual plan discussion review";
const countKeys = "n missing unconfirmed delayed updates eligible abstained conflicts windows pending gaps superseded minute_n";
const ratio = n => Number.isFinite(n) && n>=0 && n<=1;
const bounded = (obj,keys,n) => keys.split(" ").every(key=>int(obj[key]) && obj[key]<=n);
const measurements = (obj,keys) => keys.split(" ").every(key=>obj[key]===null || Number.isFinite(obj[key]));
function paired(p,n) {
  return exact(p,"n incomparable judged baseline direction") && bounded(p,"n incomparable judged",n) &&
    p.n+p.incomparable<=n && p.judged<=p.n && [p.baseline,p.direction].every(s=>
      exact(s,"right signed_pp adverse_pp") && bounded(s,"right",p.judged) &&
      measurements(s,"signed_pp adverse_pp") && (s.adverse_pp===null || s.adverse_pp<=0));
}
function scored(s,n) {
  const counts="n abstained ties judged right sector_n covered stock_covered";
  const values="signed_pp stock_pct excess_pp sector_pp mae_pp width_pp stock_width_pct";
  return exact(s,counts+" "+values+" paired brier") && int(s.n) && s.n<=n &&
    bounded(s,counts,s.n) && s.right<=s.judged && s.judged+Math.max(s.abstained,s.ties)<=s.n &&
    (s.n ? ratio(s.brier) : s.brier===null) && measurements(s,values) && paired(s.paired,s.n);
}
function validSummary(v) {
  if (!exact(v,countKeys+" version last first runs spaced checkpoints bands months symbols events plan_lines") ||
      v.version!==1 || !bounded(v,countKeys,40000) || !bounded(v,countKeys,v.n) ||
      v.eligible+v.missing>v.n || v.conflicts+v.windows>v.eligible ||
      !bounded(v,"updates abstained delayed",v.eligible) ||
      ![v.first,v.last,v.runs,v.spaced].every(s=>scored(s,v.eligible)) ||
      v.pending+v.gaps+v.last.n!==v.windows || !subset(v.plan_lines,lineStates) ||
      !Object.values(v.plan_lines).every(int) || !exact(v.checkpoints,"1 3 5") ||
      !Object.values(v.checkpoints).every(p=>paired(p,v.windows)) || !equal(v.checkpoints[5],v.last.paired) ||
      !Array.isArray(v.bands) || v.bands.length>5 || !v.bands.every(b=>
        exact(b,"low n probability frequency") && [0,20,40,60,80].includes(b.low) &&
        int(b.n) && b.n>0 && Number.isFinite(b.probability) && b.probability>=b.low &&
        b.probability<=b.low+(b.low===80?20:19) && ratio(b.frequency/100) && Number.isFinite(b.frequency)) ||
      v.bands.reduce((n,b)=>n+b.n,0)!==v.last.n || !subset(v.symbols,allowed.join(" ")) ||
      !subset(v.events,events) || !isObject(v.months) ||
      !Object.keys(v.months).every(k=>/^\d{4}-(?:0[1-9]|1[0-2])$/.test(k))) return false;
  return [v.symbols,v.events,v.months].every(group=>Object.values(group).every(s=>scored(s,v.last.n)) &&
    Object.values(group).reduce((n,s)=>n+s.n,0)===v.last.n);
}
function validAssessment(a) {
  if (!exact(a,"history forward")) return false;
  return Object.values(a).every(g=>subset(g,"all "+allowed.join(" ")) && validSummary(g.all) &&
    Object.entries(g).every(([k,s])=>k==="all" || validSummary(s)) &&
    Object.entries(g).reduce((n,[k,s])=>n+(k==="all"?0:s.n),0)===g.all.n);
}
function matchesAssessment(a, rows) {
  if (!a) return true;
  const symbols = new Set(rows.map(r=>r.symbol));
  for (const [basis,group] of Object.entries(a)) {
    if (Object.keys(group).length!==symbols.size+1 || [...symbols].some(key=>!group[key])) return false;
    for (const [symbol,v] of Object.entries(group)) {
      const pool=rows.filter(r=>(r.confirmed===null)===(basis==="history") && (symbol==="all" || r.symbol===symbol));
      const eligible=pool.filter(r=>r.prediction && r.confirmed!==0);
      if (pool.length!==v.n || v.unconfirmed!==pool.filter(r=>r.confirmed===0).length ||
          v.missing!==pool.filter(r=>!r.prediction).length || v.eligible!==eligible.length ||
          v.abstained!==eligible.filter(r=>r.prediction[0]===50).length ||
          v.updates!==eligible.filter(r=>r.update).length) return false;
    }
  }
  return true;
}
export function validView(name,v) {
  if (!viewName(name)) return false;
  if (!fixed.test(name)) return validMarket(name,v);
  const factory = name.endsWith("-defaults");
  const archive = name.replace(/^(en|zh)-/,"");
  const press = archive.startsWith("news-") ? "news" : archive.startsWith("stories-") ? "stories" :
    archive==="home" || archive.startsWith("stock-") ? "page" : "";
  if (!safe(v,factory,0,"",press)) return false;
  if (factory) return exact(v,factoryKeys) && v.status?.account===null &&
    !v.settings?.trading?.enabled && !v.settings?.trading?.standing;
  if (name==="index") return validIndex(v);
  if (name.startsWith("results-")) return validRecord(v) && v.rows.length>0;
  if (archive.startsWith("news-")) return Array.isArray(v) && v.length<=10000 && v.every(row=>
    subset(row,newsKeys) && int(row.id) && row.symbols?.length && row.symbols.every(instrument));
  if (archive.startsWith("stories-")) return Array.isArray(v) && v.every(row=>
    subset(row,details) && int(row.id) && int(row.bucket) && row.bucket<32 && row.id%128===Number(archive.slice(8)));
  if (name.endsWith("-home")) return exact(v,homeKeys) && Array.isArray(v.watchlist) &&
    !v.trading?.enabled && v.watchlist.every(row=>instrument(row.symbol));
  if (name.endsWith("-scorecard")) return isObject(v) && (!Object.hasOwn(v,"record") || validRecord(v.record)) &&
    (!Object.hasOwn(v,"assessment") || !!v.record && validAssessment(v.assessment) &&
      (v.record.rows.length===resultsPerFile || matchesAssessment(v.assessment,v.record.rows)));
  if (name.includes("-report-")) return report(v) && name.endsWith("-"+v.id);
  return exact(v,stockKeys) && name.endsWith("-"+v.symbol) && instrument(v.symbol) &&
    !v.trading?.enabled && quote(v.quote) && (!v.advisory || report(v.advisory) && v.advisory.symbol===v.symbol) &&
    Array.isArray(v.history) && v.history.every(row=>row.symbol===v.symbol);
}

// Verify the exact compressed message before inflating. Bound both sizes. The
// key for the legacy aggregate feed cannot opt a site into full redistribution.
async function inflate(input) {
  const reader = new Response(input).body.pipeThrough(new DecompressionStream("gzip")).getReader();
  const bytes = new TextDecoder("utf8",{fatal:true});
  let total=0, data="";
  for (;;) {
    const { value,done }=await reader.read();
    if (done) return JSON.parse(data+bytes.decode());
    if ((total += value.byteLength)>4*1024*1024) {
      await reader.cancel();
      throw new Error("too large");
    }
    data+=bytes.decode(value,{stream:true});
  }
}

async function checked(body) {
  if (body.scope!==scope || !fresh(body.sent,120)) return null;
  const {op,revision}=body;
  if (op==="withdraw") return exact(body,"scope op sent") ? body : null;
  if (op==="review") return exact(body,"scope op sent revision index checked") &&
    identity(body.index) && fresh(body.checked) && int(revision) && revision<=body.checked ? body : null;
  if (op!=="market" && !fresh(revision)) return null;
  if (op==="commit") return exact(body,"scope op sent revision") ? body : null;
  if (op==="begin") {
    if (!exact(body,"scope op sent revision files") || !isObject(body.files) || !body.files.index ||
        Object.keys(body.files).length>20000 ||
        !Object.entries(body.files).every(([name,id])=>fixed.test(name) && identity(id))) return null;
    return body;
  }
  const live = op==="market";
  if ((!live && op!=="stage") || !exact(body,"scope op sent items"+(live?"":" revision")) ||
      !Array.isArray(body.items) || !body.items.length || body.items.length>64) return null;
  const names = new Set(), items=[];
  for (const row of body.items) {
    if (!Array.isArray(row) || row.length!==2) return null;
    const [name,text]=row;
    if (typeof text!=="string" || !viewName(name) || names.has(name) || live===fixed.test(name)) return null;
    const buffer=encoder.encode(text);
    if (buffer.byteLength>2**21) return null;
    const value=JSON.parse(text);
    if (!validView(name,value)) return null;
    names.add(name);
    if (live) items.push({name,asof:value.asof,text});
    else items.push({name,id:await hash(buffer),text});
  }
  return {...body,items};
}

export async function view(request,env) {
  if (!env?.STORE || !env.VERIFY_VIEW || env.VIEW_DISTRIBUTION!=="licensed") return empty(404);
  const url=new URL(request.url);
  const path=url.pathname;
  if (url.search) return empty(404);
  const store=env.STORE.get(env.STORE.idFromName(scope));
  if (request.method==="GET" || request.method==="HEAD") {
    const name=path.slice("/api/view/".length);
    if (!path.startsWith("/api/view/") || !viewName(name) || request.headers.get("sec-fetch-site")==="cross-site")
      return empty(404);
    try {
      const answer=await store.fetch(new Request("https://view/"+name));
      return new Response(request.method==="HEAD" ? null : answer.body,{status:answer.status,headers});
    } catch { return empty(503); }
  }
  if (request.method!=="PUT" || path!=="/_publish/view" || request.headers.has("Origin")) return empty(405);
  const length=Number(request.headers.get("content-length"));
  if (!int(length) || !length || length>2**21) return empty(413);
  let value;
  try {
    const bytes=await request.arrayBuffer();
    const key=await crypto.subtle.importKey("raw",unbase(env.VERIFY_VIEW),"Ed25519",false,["verify"]);
    const signature=unbase(request.headers.get("X-Demo-Signature") || "");
    if (bytes.byteLength!==length || !await crypto.subtle.verify("Ed25519",key,signature,bytes)) return empty(403);
    value=await checked(await inflate(bytes));
    if (!value) return empty(422);
  } catch { return empty(400); }
  // A storage outage must trigger publisher backoff, not a malformed-input error.
  try {
    return await store.fetch(new Request("https://view/",{method:"PUT",body:JSON.stringify(value)}));
  } catch { return empty(503); }
}

// The original, signed JSON already includes its source timestamp. Looking at
// that value saves a write per update and cannot outlive the document on withdrawal.
const marketTime = text => text ? JSON.parse(text).asof : 0;

async function dispose(storage,previous,kept) {
  const keys=Object.entries(previous?.files || {}).filter(([k,id])=>kept?.files[k]!==id)
    .map(([k,id])=>keyFor(k,id));
  for (let i=0;i<keys.length;i+=64) await storage.delete(keys.slice(i,i+64));
}

async function update(storage,data) {
  const {op,revision}=data;
  const stopped=await storage.get("withdrawn") || 0;
  if (data.sent<=stopped) return empty(409);
  if (op==="market") {
    const save={};
    for (const {name,asof,text} of data.items) {
      const key="live:"+name;
      if (asof<=stopped || asof<=marketTime(await storage.get(key))) continue;
      save[key]=text;
    }
    if (Object.keys(save).length) await storage.put(save);
    return empty(204);
  }
  const current=await storage.get("current"), next=await storage.get("staging");
  if (op==="review") {
    // This message can only annotate the bilingual edition already committed
    // here. It contains no documents and cannot restore a withdrawn edition.
    if (!current || current.asof!==revision || current.files.index!==data.index ||
        data.checked<=stopped || data.checked<(current.review_pending||0)) return empty(409);
    const index=JSON.parse(await storage.get(keyFor("index",data.index)));
    if (!equal(index?.languages,["en","zh"])) return empty(409);
    await storage.put("current",{...current,review_pending:data.checked});
    return empty(204);
  }
  if (op==="withdraw") {
    if (current?.asof>=data.sent || next?.asof>=data.sent) return empty(409);
    await storage.put("withdrawn",data.sent);
    await storage.delete(["current","staging"]);
    await dispose(storage,current);
    await dispose(storage,next);
    const live=await storage.list({prefix:"live:"});
    if (live.size) await storage.delete(Array.from(live.keys()));
    return empty(204);
  }
  if (current?.asof===revision && op==="begin" && equal(current.files,data.files)) return json([]);
  if (current?.asof===revision && op==="commit") return empty(204);
  if (revision<=stopped || current?.asof>=revision || next?.asof>revision) return empty(409);
  if (op==="begin") {
    if (next?.asof===revision) return equal(next.files,data.files) ? json(next.missing) : empty(409);
    const files=data.files;
    const missing=Object.keys(files).filter(k=>current?.files[k]!==files[k]);
    await storage.put("staging",{files,missing,asof:revision});
    await dispose(storage,next,current);
    return json(missing);
  }
  if (!next || next.asof!==revision) return empty(409);
  if (op==="stage") {
    const missing=new Set(next.missing);
    const save={};
    for (const {name,id,text} of data.items) {
      if (next.files[name]!==id) return empty(422);
      if (missing.delete(name)) save[keyFor(name,id)]=text;
    }
    if (missing.size!==next.missing.length)
      await storage.put({...save,staging:{...next,missing:Array.from(missing)}});
    return empty(204);
  }
  if (op!=="commit" || next.missing.length) return empty(409);
  const index=JSON.parse(await storage.get(keyFor("index",next.files.index)));
  if (index.asof!==revision || !complete(index,next.files)) return empty(422);
  const pulse=JSON.parse(await storage.get("live:pulse") || "null");
  if (!fresh(pulse?.asof) || !joined([...index.symbols,"SPY"],Object.keys(pulse.ticks))) return empty(409);
  for (const symbol of index.symbols) {
    for (const interval of ["1d","1w","1mo","1m","5m","15m","30m","1h","4h"]) {
      const name="live:chart-"+symbol+"-"+interval;
      if (!fresh(marketTime(await storage.get(name)))) return empty(409);
      if (!["1d","1w","1mo"].includes(interval) && !fresh(marketTime(await storage.get(name+"-ext")))) return empty(409);
    }
  }
  let firstRecord;
  const extra=[];
  for (let i=1;i<=index.result_parts;i++) {
    const name="results-"+i;
    const part=JSON.parse(await storage.get(keyFor(name,next.files[name])));
    if (part.asof!==revision || i<index.result_parts && part.rows.length!==resultsPerFile) return empty(422);
    extra.push(part);
  }
  let firstAssessment;
  for (const lang of ["zh","en"]) {
    const score=lang+"-scorecard";
    const {record,assessment}=JSON.parse(await storage.get(keyFor(score,next.files[score])));
    if (lang==="zh") firstAssessment=assessment;
    else if (!equal(assessment,firstAssessment)) return empty(422);
    if (lang==="zh") firstRecord=record;
    else if (!equal(record,firstRecord)) return empty(422);
    if (current?.resultsSince && current.resultsSince!==record?.since) return empty(422);
    if (record && record.asof!==revision || extra.length && (record?.rows.length!==resultsPerFile ||
        extra.some(part=>part.since!==record.since || !equal(part.absent,record.absent)))) return empty(422);
    const all = record ? [...record.rows, ...extra.flatMap(part=>part.rows)] : [];
    if (!matchesAssessment(assessment,all)) return empty(422);
    const results=new Map(all.map(row=>[row.id,row]));
    if (all.length!==results.size) return empty(422);
    const visible = new Set(index.report_ids);
    const home=lang+"-home";
    const dashboard=JSON.parse(await storage.get(keyFor(home,next.files[home])));
    if (!joined(index.symbols,dashboard.watchlist.map(row=>row.symbol))) return empty(422);
    for (const symbol of index.symbols) {
      const stock=lang+"-stock-"+symbol;
      const page=JSON.parse(await storage.get(keyFor(stock,next.files[stock])));
      if (page.history.length!==index.reports[symbol]) return empty(422);
      if (index.report_ids && page.history.some(row=>!visible.delete(row.id))) return empty(422);
      if (record) for (const row of page.history) {
        const result=results.get(row.id);
        if (!result || result.symbol!==symbol || result.stance!==row.stance ||
            result.written*1000!==Date.parse(row.created_at) ||
            !equal(result.prediction,row.prediction) || result.update!==row.update) return empty(422);
        results.delete(row.id);
      }
    }
    if (results.size) return empty(422);
  }
  // A single catalog swap makes the new generation readable. Incomplete or
  // superseded uploads never become visible, even under guessed report ids.
  await storage.put("current",{asof:revision,symbols:index.symbols,files:next.files,
    ...(firstRecord?.since ? {resultsSince:firstRecord.since} : {})});
  await storage.delete("staging");
  await dispose(storage,current,next);
  return empty(204);
}

export async function storedView(ctx,request) {
  const {storage}=ctx;
  if (request.method==="PUT") {
    const data=await request.json();
    return ctx.blockConcurrencyWhile(()=>update(storage,data));
  }
  const name=new URL(request.url).pathname.slice(1);
  if (request.method!=="GET" || !viewName(name)) return empty(404);
  const current=await storage.get("current");
  const pulse=await storage.get("live:pulse");
  const pending=fresh(current?.review_pending);
  if (!current || (!fresh(current.asof) && !pending) || !pulse) return empty(503);
  const ticks=JSON.parse(pulse);
  if (!fresh(ticks.asof) || !joined([...current.symbols,"SPY"],Object.keys(ticks.ticks))) return empty(503);
  let value;
  if (name==="pulse") value=pulse;
  else if (fixed.test(name)) {
    const id=current.files[name];
    if (!id) return empty(404);
    value=await storage.get(keyFor(name,id));
    if (name==="index" && value && pending)
      return json({...JSON.parse(value),review_pending:current.review_pending});
  } else {
    if (!current.symbols.includes(name.split("-")[1])) return empty(404);
    value=await storage.get("live:"+name);
    if (!fresh(marketTime(value))) return empty(503);
  }
  return value ? new Response(value,{headers}) : empty(503);
}
