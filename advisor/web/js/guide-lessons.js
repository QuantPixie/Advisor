// Every destination is a dashboard control. A transition also needs the result of the last
// action, e.g. a recorded authorisation, not just a click on the highlighted button.
import { api } from "./api.js";
import { t } from "./i18n.js";

const { orders, plannedPrice, sessionLow } = api.history;
const step = (target, title, hint, options) => ({ target, title, hint, ...options });
const stock = step('.watchlist-row .ticker-sym[href="#/stock/NVDA"]', t("点 NVDA，进入个股页"),
  t("这只股票的计划、走势图和研判依据，都放在个股页。"));
const arrange = step('.attention [data-arrange="NVDA"]', t("点「去安排」"),
  t("计划里有一档买入还没安排。点开就是操作卡片，订单已经按计划拟好了。"));
const authorise = step('.long-item.open [data-authorise]', t("点「确认预授权」"),
  t`订单已经拟好，跌到 ${plannedPrice} 美元时限价买入 1 股。授权之后不用盯盘，到价了系统会再核对一次账户，没问题就自动提交。`,
  { expires: true, done: () => orders.armed.length === 1 });
const arranged = (count) => step(".long-arranged > summary", t`展开「已安排 ${count} 条」`,
  t("授权过的单子都收在这里。「生效中」是说还在等价格到位，这期间随时可以撤销。"),
  { done: () => document.querySelector(".long-arranged[open] [data-revoke]") });
const line = "#plan .pg-line.buy";
const controls = ".share-controls";
const shares = () => Number(document.querySelector(controls + ' input[type="number"]')?.value);
const term = '.advance-form [data-term="day"]';
const limit = '.advance-form input[step="0.01"]:not([min="1"])';
const filingTime = '#event-watch .event-draft select';
const session = '#event-watch .event-draft-edit select:has(option[value="extended"])';
const highest = '#event-watch .event-order input[step="0.01"]';
const keep = '.long-item.open [data-review="keep"]';
export const kept = t("计划保持原样，这笔买入没有加进去，也没有产生订单。");
export const recheck = step(".long-item.open [data-recheck]:enabled", t("核对结果过期了"),
  t("点「重新核对」，看过新的结果再确认。"));
export const closeExpired = step(".modal [data-cancel-batch]", t("核对结果过期了"),
  t("点「取消」回到操作卡片，再核对一次就行。刚才没有授权任何订单。"));

export const lessons = {
  approve: {
    name: t("批准计划，确认订单"),
    steps: [
      step('.guide-picks [data-pick="NVDA"]', t("点「＋ NVDA」加入自选"),
        t("这里用的是英伟达 2025 年 5 月财报前后的真实行情。随便点，不会真的下单。")),
      step('.attention [data-decision="NVDA"]', t("点「审批建议」"),
        t("英伟达公布了财报，看板建议加一笔买入，先放在「待处理」里，等你来定。")),
      step('.long-item.open [data-review="adopt"]', t("点「按建议更新计划」"),
        t("理由写在上面，这季营收超过了公司自己给的指引上限。不认同的话，点「维持原计划」也行。"),
        { scope: ".review-action", alternate: keep, done: () => api.history.decision === "adopt" }),
      authorise, arranged(1),
      step(".long-card [data-full-plan]", t("打开「完整计划」"),
        t("去看看这张单落在计划的哪一步。")),
      step(line, t`点 ${plannedPrice} 美元这条买入线`,
        t("点开能看到触发价、股数和「已预授权」的标记。以后改主意，也可以从这里撤销。"),
        { done: () => document.querySelector(line + '[aria-pressed="true"]') && document.querySelector("#plan .working") }),
    ],
    result: t("最常用的就是这三步，看建议、批计划、授权订单。在自己的看板上，价格到了系统会再核对一次，然后提交订单并通知你。"),
  },
  edit: {
    name: t("改订单，撤销授权"),
    steps: [
      arrange,
      step(".long-item.open [data-adjust]", t("点「调整这张单」"),
        t("股数、限价、有效期都能改。计划本身不会变。")),
      step(limit, t`把限价改成 ${sessionLow} 美元`,
        t`触发价没变，还是 ${plannedPrice} 美元。改完以后最高只肯付 ${sessionLow} 美元，这是财报当天的最低价。`,
        { input: true, done: () => document.querySelector(limit)?.valueAsNumber === Number(sessionLow) }),
      step(term, t("有效期选「当日有效」"),
        t("从订单交到券商那天算起，当天没成交就作废。等价格的时间不算，预授权另有期限。"),
        { done: () => document.querySelector(term + ".on") }),
      step(".long-item.open [data-recheck]:enabled", t("点「重新核对」"),
        t("改过的单子要再核对一遍，通过了才能确认。")),
      { ...authorise, hint: t`看一眼，限价 ${sessionLow} 美元、当日有效，都对就确认。` },
      arranged(1),
      step('.long-arranged[open] [data-revoke="b1"]', t("点「撤销」"),
        t("改主意了就撤。撤掉以后到价也不会下单，想恢复得重新确认一次。"),
        { done: () => orders.revoked === 1 && !document.querySelector(".long-arranged") }),
    ],
    result: t("改单和撤销都练过了。撤销只管还没触发的授权，已经交到券商的订单要另外撤单。"),
  },
  batch: {
    name: t("多买几股，两张单一起批"),
    steps: [
      stock,
      step(controls + ' input[type="number"]', t("目标持股改成 4 股"),
        t("假设你现在没有持仓，想买到 4 股。输入 4 或者拖动滑块，下面会算出每档各买几股。"),
        { scope: controls, input: true, done: () => shares() === 4 }),
      step(controls + " button", t("点「应用股数」"),
        t("两档各分到 2 股。应用以后计划就按这个数量走，订单还要你另外确认。"),
        { done: () => orders.target === 4 && document.querySelector(controls + " button:disabled") }),
      step("[data-open-plan]", t("点「操作卡片」"),
        t("两档买入各有一张单。打开卡片，可以一起处理。")),
      step(".long-card [data-check-batch]", t("两张单一起核对"),
        t("点一下，两张单会列在一起，触发价、股数和合计金额一眼就能看全。")),
      step(".modal [data-authorise-batch]", t("点「确认预授权 2 张」"),
        t("确认以后，两张单各等各的价格，哪张先到价就先提交哪张。"), { batch: true }),
      step('.modal [data-batch-done="true"]', t("点「关闭」"),
        t("两张都显示「预授权已生效」。关掉窗口，回操作卡片看看。"), { done: () => orders.armed.length === 2 && !document.querySelector(".modal") }),
      arranged(2),
      step('.long-arranged[open] [data-revoke="b2"]', t("只撤掉第二张"),
        t("撤的是 132.92 美元那张，点它右边的「撤销」。另一张不受影响。"),
        { done: () => orders.revoked === 1 && orders.armed.length === 1 && orders.armed[0].step_id === "b1"
          && !document.querySelector('.long-arranged [data-revoke="b2"]') }),
    ],
    result: t`两张单一次授权，又单独撤掉了一张。${plannedPrice} 美元那张还在等价格。`,
  },
  size: {
    name: t("用倍数、金额或整手定仓位"),
    steps: [
      stock,
      step(".plan-multiplier-presets [data-factor='2']", t("点「2 倍」"),
        t("原计划买 1 股。觉得少就放大一倍，各档金额一起翻倍，再按价格换算成整股。"),
        { done: () => orders.multiplier === 2 && document.querySelector('[data-factor="2"][aria-pressed=true]') }),
      step(".plan-budget > details:has(.plan-manual-amount) > summary", t("展开「按金额试算」"),
        t("现在变成 2 股了。想知道一笔钱能买多少，可以在这里先算算。")),
      step(".plan-manual-amount input", t`输入 ${plannedPrice} 美元`,
        t("看看这笔钱够买几股。只是试算，刚才选的 2 倍还留着。"),
        { input: true, done: () => document.querySelector(".plan-manual-amount input")?.valueAsNumber === Number(plannedPrice) }),
      step(".plan-budget > details[open] .ticket-link", t("点「恢复 2 倍计划」"),
        t("算出来够买 1 股。点一下，回到刚才选的 2 倍。"),
        { done: () => document.querySelector('[data-factor="2"][aria-pressed=true]') }),
      step(".plan-multiplier [data-size-by='lots']", t("点「期权，按手」"),
        t("一手是 100 股，对应一张期权。点一下看看买一手要多少钱，这一步不会买入期权。"),
        { done: () => orders.lots === 1 && document.querySelector('[data-size-by="lots"][aria-pressed=true]') }),
      step(".plan-multiplier [data-size-by='stock']", t("点「正股，按倍数」换回来"),
        t("切回来就是 1 倍。之前授权过的单子还按原来的数量走，不会跟着变。"),
        { done: () => !orders.lots && orders.multiplier === 1 && document.querySelector('[data-factor="1"][aria-pressed=true]') }),
    ],
    result: t("三种办法都试过了，计划回到 1 倍。在自己的看板上，1 倍是多少由账户和计划决定。"),
  },
  decide: {
    name: t("暂不授权，或者跳过一步"),
    steps: [
      arrange,
      step(".long-item.open [data-remind]", t("点「暂不授权，到价只提醒」"),
        t("还没想好就先不授权。价格到了会提醒你，到时候再决定。")),
      step(".long-aside-list > summary", t("展开「按你的选择不再询问 1 条」"),
        t("选了只提醒的都收在这里，这份计划里不会再问你。")),
      step(".long-aside-list[open] .ticket-link", t("点「重新安排」"),
        t("想授权了，就把它放回待办。")),
      step(".long-item.open [data-decide]", t("展开「已自行处理或不再执行这一步」"),
        t("有时你已经自己下过单，或者干脆不想做这一步了，都在这里处理。")),
      step(".long-item.open details[open] [data-decline]", t("点「否决这一步」"),
        t("这档买入就跳过了。已经交到券商的订单不受影响，要撤得另外撤。")),
      step(".long-done [data-restore]", t("点「恢复为等待」"),
        t("后悔了可以恢复。它会回到待办里，以前的授权不会跟着回来。"),
        { done: () => orders.entries()[0]?.status === "waiting" && document.querySelector(".long-item.open [data-authorise]") }),
    ],
    result: t("这几个按钮只管计划里的这一步，不会下单，也不会撤掉券商那边的挂单。"),
  },
  alerts: {
    name: t("从提醒里处理建议"),
    steps: [
      step('a[href="#/alerts"]', t("打开「全部提醒」"), t("计划有变动、价格到位，看板都会提醒你。点开看看这一条。")),
      // The overview has a line about the same suggestion. This one is on the alerts page.
      step('a.feed-item[href*="alert="]', t("点「去处理」"),
        t("光看不算处理，这条建议还在等你决定。")),
      step(keep, t("这次点「维持原计划」"),
        t("不认同就维持原计划，这笔买入不会加进去。"),
        { done: () => api.history.decision === "keep" && document.querySelector(".long-done") }),
    ],
    result: kept,
  },
  direct: {
    name: t("直接挂单到券商"),
    steps: [
      arrange,
      step(".long-item.open [data-confirm-now]", t("点「确认提交」"),
        t("这张单马上挂到券商，在那边等价格，购买力现在就会占用。练习里不会真的提交。"),
        { expires: true, signal: "qp:guide-checked" }),
    ],
    result: t("练习到此为止，没有提交订单。在自己的看板上提交后，去「券商挂单与提交记录」看有没有成交。"),
  },
  assistant: {
    name: t("问助理"),
    steps: [
      step(".ask-starters .ask-chip", t("点一个问题"),
        t("想查持仓、找股票、看待办，都可以直接问。点一下会填进输入框，还能再改。"),
        { scope: ".ask-starters", alternate: ".ask-chip", done: () => document.querySelector(".ask-row input")?.value.trim() }),
      step(".ask-row button", t("改好了就点「提问」"),
        t("也可以换成自己的问题，比如「NVDA 用看跌期权保护持仓要多少成本？」。练习里不会真的去问模型。"),
        { scope: ".ask-row", done: () => document.querySelector(".talk.reader") }),
    ],
    result: t("在自己的看板上，助理会查你的持仓和资料来答。它提的改动，要你点「应用」才生效。"),
  },
  research: {
    name: t("查依据，重新分析"),
    steps: [
      stock,
      step(".stock-tabs [role=tab]:nth-child(2)", t("点「依据」"),
        t("计划是根据什么写的，都在这一页。练习只带了股价，期权那部分是空的。")),
      step(".stock-tabs [role=tab]:first-child", t("回到「计划」"),
        t("接下来试试让看板重新分析。")),
      step(".stock-actions .following button", t("点「立即重新分析」"),
        t("有新消息，或者觉得计划过时了，可以让它重写一份。会用到你的模型额度，练习里点了不会真的分析。"),
        { signal: "qp:guide-analysis" }),
    ],
    result: t("以后想更新计划就点这里。分析完如果有新建议，会出现在「待处理」。"),
  },
  event: {
    name: t("用事件狙击等公告下单"),
    steps: [
      stock,
      step("#event-watch .card-toggle", t("展开「事件狙击」"),
        t("时间回到财报公布之前。先想好哪种结果买、买多少，公告一出来就按你定的执行。")),
      step("#event-watch select", t("选英伟达的财报"),
        t("选好以后，下面会列出每种结果对应的订单。"),
        { input: true, done: () => document.querySelector("#event-watch .event-draft") }),
      step(filingTime, t("改成「一致后再提交」"),
        t("公告会读两遍，初判一遍、复核一遍。选这个，两遍结论一致才下单，对不上或者超时就不下。"),
        { input: true, done: () => document.querySelector(filingTime)?.value === "agreed" }),
      step("#event-watch .event-draft button", t("点「编辑草稿」"),
        t("营收没超过指引上限就不下单，超过了买 1 股。还缺一个最高买价，要自己填。")),
      step(session, t("交易时段选「常规及盘前盘后」"),
        t("财报在收盘后公布，想当晚就能成交，得允许盘后交易。盘前盘后只能用限价单。"),
        { input: true, done: () => document.querySelector(session)?.value === "extended" }),
      step(highest, t`最高买价填 ${plannedPrice} 美元`,
        t("这是财报当天的收盘价。公告再好，超过这个价也不买。"),
        { input: true, done: () => document.querySelector(highest)?.valueAsNumber === Number(plannedPrice) }),
    ],
    result: t("草稿填好了。在自己的看板上，核对过判定条件，再点「确认事件狙击」，授权才生效。"),
  },
};
