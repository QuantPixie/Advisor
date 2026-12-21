// This is the entire browser transport for the public build. All reads are
// against explicitly named, signed presentation documents. Writes are local UI.
import { initialSession, language } from "./i18n.js";
import { activity, iso, names, status, tr } from "./market.js";
import { ApiError, article, documentFor, known, localized, newsPage, paperFeed, revision, series } from "./documents.js";
export { ApiError };

export const getSession = async () => initialSession;
export const watchBuild = () => {};
export function query(params) {
  const entries = Object.entries(params).filter(([, v]) => v !== "" && v != null && v !== false);
  return entries.length ? "?" + new URLSearchParams(entries) : "";
}
export const promptDownload = () => window.dispatchEvent(new Event("qp:download"));
const emit = (kind, detail={}) => window.dispatchEvent(new CustomEvent("qp:"+kind, {detail}));
const seconds = () => Math.floor(Date.now()/1000);
let paper=null, tape=null, catalog=null, starting=null, started=false, disconnected=false;
let missedIndex=false;
async function sample() {
  try {
    const value = await documentFor("pulse",0);
    if (!value.ticks || !Number.isSafeInteger(value.asof) || value.asof > seconds()+30 ||
      tape && tape.asof > value.asof) throw new Error();
    const old = tape, wasOut = disconnected;
    tape = value;
    if (catalog?.review_pending || catalog?.held) emit("review");
    disconnected = seconds()-value.asof > 90;
    if (!old) return;
    if (wasOut !== disconnected || tape.open !== old.open || tape.stream?.state !== old.stream?.state ||
      tape.stream?.feed !== old.stream?.feed) emit("quotes");
    if (value.asof === old.asof) return;
    const prices = {}, bars = {};
    let reset = false;
    for (const [symbol, {quote, live}] of Object.entries(value.ticks)) {
      if (!(Object.hasOwn(names,symbol) || symbol === "SPY")) continue;
      const before = old.ticks[symbol];
      if (Number.isFinite(quote.price)) prices[symbol] = [quote.price, quote.change_pct];
      if (before?.live?.e !== live.e) reset = true;
      if (before?.live?.n !== live.n) bars[symbol] = live;
    }
    if (reset) emit("chart_source");
    if (Object.keys(prices).length) emit("tick",{prices});
    if (Object.keys(bars).length) emit("bars",bars);
  } catch {
    if (!disconnected) { disconnected=true; emit("quotes"); }
  }
}
async function refresh() {
  // A withdrawn or expired publication must invalidate previously cached
  // reports in open tabs, even when they were fetched only seconds ago.
  let unavailable = false;
  const [next, index] = await Promise.all([paperFeed().catch(()=>null), documentFor("index",0).catch(e=>{
    unavailable = [404,410,503].includes(e.status);
    return null;
  })]);
  const before = paper;
  if (next?.v === 1 && (!paper || next.asof>=paper.asof)) paper=next;
  if (before !== paper && before && (before.asof !== paper.asof || before.state !== paper.state)) {
    emit("quotes"); emit("activity");
  }
  if (catalog && (unavailable || (!index && seconds()-(catalog.review_pending || catalog.asof) > 900) || index?.symbols?.length === 0)) {
    revision();
    location.reload();
    return;
  }
  const update = Boolean(index && (catalog ? index.asof>catalog.asof : missedIndex));
  missedIndex=!index;
  const previous=catalog;
  if (index && (!catalog || index.asof>=catalog.asof)) catalog=index;
  if (previous?.review_pending!==catalog?.review_pending ||
      (previous?.held || catalog?.held) && previous?.asof!==catalog?.asof) emit("review");
  if (update) {
    revision();
    const edition={edition:index.asof};
    emit("advisory",edition); emit("news",edition); emit("delivered"); emit("activity");
  }
  if (index?.symbols?.length) emit("verified");
}
const begin = () => starting ||= Promise.all([sample(),refresh()]);
export function connectLive() {
  if (started) return;
  started=true;
  const prices=async () => {
    if (!document.hidden) await sample();
    const day = new Intl.DateTimeFormat("en-US",{timeZone:"America/New_York",weekday:"short"}).format(new Date());
    setTimeout(prices,tape?.open || !["Sat","Sun"].includes(day) ? 1000 : 15000);
  };
  begin().then(() => setTimeout(prices,1000));
  const resume = () => { if (!document.hidden) { sample(); refresh(); } };
  document.addEventListener("visibilitychange",resume);
  window.addEventListener("pageshow",e => { if (e.persisted) resume(); });
  setInterval(() => { if (!document.hidden) refresh(); },10000);
}
function quoteStatus() {
  const status=tape?.stream;
  if (!status?.state || disconnected || seconds()-tape.asof>90) return null;
  const detail = ["busy","refused","down"].includes(status.state)
    ? tr("The upstream price stream has paused", "行情源推送暂时中断")
    : tr("Read-only market feed", "只读行情同步") + (status.feed ? " · Alpaca "+status.feed.toUpperCase() : "");
  return {state:status.state,feed:status.feed,detail};
}
const eastern = new Intl.DateTimeFormat(language === "zh" ? "zh-CN" : "en-US",
  {timeZone:"America/New_York",year:"numeric",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
const easternDay = new Intl.DateTimeFormat("en-CA", {timeZone:"America/New_York"});
const easternTime = new Intl.DateTimeFormat("en-US",
  {timeZone:"America/New_York",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
export function reviewNotice() {
  if (!catalog?.review_pending && !catalog?.held) return null;
  const firstDay=catalog.held && easternDay.format(catalog.held.since*1000);
  const stamp = t => (firstDay && easternDay.format(t*1000)===firstDay ? easternTime : eastern).format(t*1000);
  const research=stamp(catalog.asof);
  const prices=tape && !disconnected && seconds()-tape.asof<=90 ? stamp(tape.asof) : "";
  const market=prices ? tr("Market sync " + prices + " ET", "行情同步于美东时间 " + prices)
    : tr("Market sync paused", "行情同步暂停");
  if (catalog.held) {
    const {news,reports,since}=catalog.held;
    const first=eastern.format(since*1000);
    const counts=[
      news && tr(news+(news===1?" news item":" news items"), news+" 条新闻"),
      reports && tr(reports+(reports===1?" report":" reports"), reports+" 份研判"),
    ].filter(Boolean).join(tr(" and ","、"));
    const sync=catalog.review_pending
      ? tr("New edition under review. Last verified edition ","新一批内容复核中。上次同步于美东时间 ")
      : tr("Other content synced ","其余内容同步于美东时间 ");
    return tr(counts+" under review. The first was flagged on "+first+" ET. "+sync+research+" ET. "+market+".",
      counts+"待复核，最早提交于美东时间 "+first+"。"+sync+research+"。"+market+"。");
  }
  return tr("Update under review. Verified research as of " + research + " ET. " + market + ".",
    "新内容待复核。已核验研判截至美东时间 " + research + "。" + market + "。");
}
function notices() {
  if (!tape || disconnected || seconds()-tape.asof > 90)
    return tr("Quote feed paused. Showing the last verified prices.", "行情同步暂时中断，当前显示最近核验的价格。");
  if (!catalog || seconds()-(catalog.review_pending || catalog.asof) > 900)
    return tr("Research feed delayed. Check each report’s date.", "研判同步延迟，请查看每份研判的生成时间。");
  return null;
}
function alertList(home, state) {
  const items = [...home.alerts];
  if (paper && ["paused","late","pending"].includes(state)) {
    items.unshift({ id: 0, title: status[state], body: "Alpaca Paper", level: state === "paused" ? "urgent" : "notice",
      created_at: iso(paper.asof), read_at: iso(paper.asof), deliveries: {} });
  }
  return { items, unread: 0 };
}
async function get(path) {
  const [name, search] = path.split("?"), args=new URLSearchParams(search);
  const key = name.slice(1);
  if (name==="/meta" || ["status","settings","settings/tuning","trading/night","team","prompts",
    "models","models/usage","analysis-timing","calibration","intraday"].includes(key)) {
    const config=await localized("defaults");
    if (key==="analysis-timing") return config[key][args.get("trigger") || ""] || config[key][""];
    return structuredClone(config[key]);
  }
  if (name==="/portfolio/stress") return {stress:null};
  if (name==="/activity" && search==="limit=0") return {latest_error_id:0};
  if (name==="/alerts" && search==="limit=1") return {items:[],unread:0};
  if (name==="/symbols") return [];
  if (name.startsWith("/work/")) return {};
  if (name==="/intraday/portfolio" || name==="/intraday/portfolios") throw new ApiError(404,tr("No connected account", "未连接账户"));
  await begin();
  const state=!paper ? "offline" : seconds()-paper.asof>360 ? "late" : paper.state;
  if (name==="/activity") return activity({paper,state, reports:(await localized("home")).alerts});
  if (name==="/alerts") {
    const page=alertList(await localized("home"),state);
    if (args.has("alert_id")) page.items=page.items.filter(row=>row.id===Number(args.get("alert_id")));
    if (args.has("limit")) page.items=page.items.slice(0,Number(args.get("limit")));
    return page;
  }
  if (name==="/scorecard") return localized("scorecard");
  if (name==="/overview") {
    const home=await localized("home");
    const tick = row => {
      if (!row) return row;
      const quote=tape?.ticks[row.symbol]?.quote;
      return !Number.isFinite(quote?.price) ? row : {...row,price:quote.price,change_pct:quote.change_pct};
    };
    return {...home,paper,state,stream:quoteStatus(),publicNotice:notices(),market_open:tape?.open ?? home.market_open,
      benchmark:tick(home.benchmark), watchlist:home.watchlist.map(row=>{
        const holding=paper?.holdings?.find(h=>h[0]===row.symbol);
        return {...tick(row), paperHolding:!!holding, paperGain:holding ? holding[3]/100 : null};
      })};
  }
  if (name==="/news") return newsPage(args);
  const story=name.match(/^\/news\/([0-9]{1,15})$/);
  if (story) return article(Number(story[1]));
  const report=name.match(/^\/advisories\/([1-9]\d{0,8})$/);
  if (report) return localized("report-"+report[1]);
  if (name==="/decision-replay") return args.get("symbol")
    ? (await localized("stock-"+known(args.get("symbol")))).replay : (await localized("defaults"))["decision-replay"];
  const match=name.match(/^\/stocks\/([A-Z]{1,5})(?:\/(.*))?$/);
  if (match) {
    const symbol=known(match[1]), route=match[2]||"";
    if (route==="chart" || route==="chart/tail") return series(symbol,args,route==="chart/tail");
    if (route==="progress") return {};
    if (route==="orders") return {working:[],submitted:[],unsettled:[],fills:[],options:[]};
    if (route==="event-watch") return {watches:[],blocked_reason:tr("Read-only demo","只读演示")};
    if (route==="facts") return (await localized("stock-"+symbol)).facts;
    if (route==="") {
      const item=structuredClone(await localized("stock-"+symbol));
      // Size controls work on an empty, disposable example. No private budget leaves the server.
      if (item.plan?.budget) Object.assign(item.plan.budget,{held_shares:0,held_cost:null,held_value:0,equity:null});
      return {...item,quote:tape?.ticks[symbol]?.quote || item.quote, publicNotice:notices()};
    }
  }
  throw new ApiError(404,tr("No public record","暂无公开记录"));
}
async function blocked() {
  promptDownload();
  throw new ApiError(405,tr("Read-only demo","只读演示"));
}
export const api=Object.freeze({
  get,readOnly:true,promptDownload,post:blocked,put:blocked,patch:blocked,del:blocked,
  chooseLanguage: next => {
    if (next!==language) location.assign((next==="zh"?"/zh/demo/":"/demo/")+location.hash);
  },
});
