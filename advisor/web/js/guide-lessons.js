// Every destination is a dashboard control. A transition also needs the result of the last
// action, e.g. a recorded authorisation, not just a click on the highlighted button.
import { api } from "./api.js";
import { t } from "./i18n.js";

const { orders, plannedPrice, sessionLow } = api.history;
const step = (target, title, hint, options) => ({ target, title, hint, ...options });
const stock = step('.watchlist-row .ticker-sym[href="#/stock/NVDA"]', t("打开 NVDA 个股页"),
  t("点自选列表里的 NVDA。个股页可以调整计划、核对依据和发起研判。"));
const arrange = step('.attention [data-arrange="NVDA"]', t("打开待安排的价位线"),
  t("点英伟达这条待办。操作卡片会按计划自动拟单，先看触发条件和订单内容。"));
const authorise = step('.long-item.open [data-authorise]', t("点「确认预授权」"),
  t`已自动拟单，限价 ${plannedPrice} 美元买入 1 股。正式看板收到预授权后，到价且复核通过才会自动提交。`,
  { expires: true, done: () => orders.armed.length === 1 });
const arranged = step(".long-arranged > summary", t("展开「已安排」"),
  t("检查授权内容和期限。生效中表示正在等条件满足，触发前可以撤销。"),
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
export const kept = t("已维持原计划。这条建议处理完了，没有新增买入条件或订单。");
export const recheck = step(".long-item.open [data-recheck]:enabled", t("这次核对已过期"),
  t("点「重新核对」，再检查更新后的订单。之前的确认不会沿用。"));
export const closeExpired = step(".modal [data-cancel-batch]", t("取消这次过期的核对"),
  t("点「取消」回到操作卡片，再一起核对两张单。没有记录预授权。"));

export const lessons = {
  approve: {
    name: t("批准计划与自动拟单"),
    steps: [
      step('.guide-picks [data-pick="NVDA"]', t("点「＋ NVDA」加入自选"),
        t("用英伟达真实历史行情练习批准计划、核对自动拟单。这里不会下单。点「常用操作」还能选其他练习。")),
      step('.attention [data-decision="NVDA"]', t("在「待处理」里点「审批建议」"),
        t("先看这次财报会让练习计划新增什么条件，再决定是否接受。")),
      step('.long-item.open [data-review="adopt"]', t("点「按建议更新计划」"),
        t("接受这条买入条件后，看板会自动拟单。计划和订单分别确认。若不接受，可选「维持原计划」。"),
        { scope: ".review-action", alternate: keep, done: () => api.history.decision === "adopt" }),
      authorise, arranged,
      step(".long-card [data-full-plan]", t("打开「完整计划」"),
        t("刚才的授权已经列在「已安排」。点「完整计划」，看它对应哪条买入线。")),
      step(line, t("点图里的买入线"),
        t`找到 ${plannedPrice} 美元这档。点开核对触发价、股数和预授权状态。`,
        { done: () => document.querySelector(line + '[aria-pressed="true"]') && document.querySelector("#plan .working") }),
    ],
    result: t("已批准计划，核对了自动拟好的订单，并确认了 1 条练习预授权。它还在等触发，本页不会发单。"),
  },
  edit: {
    name: t("微调、批准与撤销"),
    steps: [
      arrange,
      step(".long-item.open [data-adjust]", t("点「调整这张单」"),
        t("这里能改股数、限价和有效期。改订单限价不会移动计划的触发线。")),
      step(limit, t`把限价改为 ${sessionLow} 美元`,
        t`输入财报日的最低价。触发线仍是 ${plannedPrice} 美元。触发后，只有价格不高于新限价才可能成交。`,
        { input: true, done: () => document.querySelector(limit)?.valueAsNumber === Number(sessionLow) }),
      step(term, t("把有效期改成「当日有效」"),
        t("这是订单提交后在券商处的有效期。等待触发的预授权另有截止时间。"),
        { done: () => document.querySelector(term + ".on") }),
      step(".long-item.open [data-recheck]:enabled", t("点「重新核对」"),
        t("订单改动后，原来的核对失效。检查这次的新预览，再决定是否批准。")),
      { ...authorise, title: t("确认修改后的预授权"),
        hint: t`核对限价 ${sessionLow} 美元和「当日有效」，再点「确认预授权」。` },
      arranged,
      step('.long-arranged[open] [data-revoke="b1"]', t("撤销还没触发的预授权"),
        t("点这条记录右边的「撤销」。以后要自动执行，必须重新核对并授权。"),
        { done: () => orders.revoked === 1 && !orders.armed.length && document.querySelector(".long-item.open [data-authorise]") }),
    ],
    result: t("已撤销刚才的练习预授权，计划仍在。订单如果已经提交，需到券商挂单里另行撤单。"),
  },
  batch: {
    name: t("调整仓位与批量批准"),
    steps: [
      stock,
      step(controls + ' input[type="number"]', t("把目标持股改成 4 股"),
        t("练习从空仓起算。在框里输入 4，也可以拖动滑块。先看两档各分到多少股。"),
        { scope: controls, input: true, done: () => shares() === 4 }),
      step(controls + " button", t("核对分档后点「应用股数」"),
        t("两档各 2 股，价格取自英伟达的真实历史行情。应用只更新计划，订单还要另行批准。"),
        { done: () => orders.target === 4 && document.querySelector(controls + " button:disabled") }),
      step("[data-open-plan]", t("点「操作卡片」"),
        t("两条买入线已经按新股数分配。打开卡片，一起核对这两张单。")),
      step(".long-card [data-check-batch]", t("一次核对两张单"),
        t("点批量核对按钮，检查两档的触发价、数量、有效期和合计金额。")),
      step(".modal [data-authorise-batch]", t("点「确认预授权 2 张」"),
        t("确认的范围以本次核对列出的订单为准。没有通过核对的单不能一起批准。"), { batch: true }),
      step('.modal [data-batch-done="true"]', t("核对两张单的结果，点「关闭」"),
        t("回到操作卡片，分别检查每条预授权。"), { done: () => orders.armed.length === 2 && !document.querySelector(".modal") }),
      arranged,
      step('.long-arranged[open] [data-revoke="b2"]', t("只撤销第二档"),
        t("找到 132.92 美元这一档，点它右侧的「撤销」。第一档仍保留。"),
        { done: () => orders.revoked === 1 && orders.armed.length === 1 && orders.armed[0].step_id === "b1"
          && !document.querySelector('.long-arranged [data-revoke="b2"]') }),
    ],
    result: t("两张练习单一起获批，随后只撤销了第二档。第一档仍有预授权。"),
  },
  size: {
    name: t("按倍数、金额和整手调整"),
    steps: [
      stock,
      step(".plan-multiplier-presets [data-factor='2']", t("点「2 倍」"),
        t`这次把 1 股的 ${plannedPrice} 美元作为练习基数。倍数先放大各档金额，再按各档价格取整股。`,
        { done: () => orders.multiplier === 2 && document.querySelector('[data-factor="2"][aria-pressed=true]') }),
      step(".plan-budget > details:has(.plan-manual-amount) > summary", t("展开「按金额试算」"),
        t("现在计划买入 2 股。如果只想先看看另一笔预算能买多少，可以在这里试算。")),
      step(".plan-manual-amount input", t`输入 ${plannedPrice} 美元`,
        t("试一下按这笔金额买入。只看本次试算，不会更改已保存的倍数。"),
        { input: true, done: () => document.querySelector(".plan-manual-amount input")?.valueAsNumber === Number(plannedPrice) }),
      step(".plan-budget > details[open] .ticket-link", t("点「恢复 2 倍计划」"),
        t("试算结果是 1 股。恢复后，计划重新按刚才的 2 倍显示。"),
        { done: () => document.querySelector('[data-factor="2"][aria-pressed=true]') }),
      step(".plan-multiplier [data-size-by='lots']", t("切换到「期权，按手」"),
        t("练习从空仓起算，1 手对应 100 股。先核对需要的预算。按手调整仓位不会买入期权。"),
        { done: () => orders.lots === 1 && document.querySelector('[data-size-by="lots"][aria-pressed=true]') }),
      step(".plan-multiplier [data-size-by='stock']", t("切回「正股，按倍数」"),
        t("切回正股会恢复 1 倍。已有预授权按原确认执行，调整仓位不会替你修改订单。"),
        { done: () => !orders.lots && orders.multiplier === 1 && document.querySelector('[data-factor="1"][aria-pressed=true]') }),
    ],
    result: t("已恢复 1 倍练习计划。正式使用时，基数由账户和计划决定。选择期权合约还需要对应的报价和确认。"),
  },
  decide: {
    name: t("只提醒、否决与恢复"),
    steps: [
      arrange,
      step(".long-item.open [data-remind]", t("点「暂不授权，到价只提醒」"),
        t("保留这条计划，到价再决定。本浏览器会记住你对当前计划的选择。")),
      step(".long-aside-list > summary", t("展开「按你的选择不再询问」"),
        t("选择只提醒的步骤收在这里。想改主意时，先找到它。")),
      step(".long-aside-list[open] .ticket-link", t("点「重新安排」"),
        t("这一步会回到待办。你可以重新核对订单，也可以决定不执行。")),
      step(".long-item.open [data-decide]", t("展开「已自行处理或不再执行这一步」"),
        t("如果已经在别处处理，可如实标记。这次练习否决一个还没执行的步骤。")),
      step(".long-item.open details[open] [data-decline]", t("点「否决这一步」"),
        t("否决会跳过这一档。它不会撤回已经发到券商的订单。")),
      step(".long-done [data-restore]", t("点「恢复为等待」"),
        t("恢复后，这一步会重新出现在待办里。先前的授权不会自动恢复。"),
        { done: () => orders.entries()[0]?.status === "waiting" && document.querySelector(".long-item.open [data-authorise]") }),
    ],
    result: t("这一步已恢复等待，没有预授权。到价再决定、跳过和恢复都不会替你下单。"),
  },
  alerts: {
    name: t("从提醒处理计划变更"),
    steps: [
      step('a[href="#/alerts"]', t("打开「提醒」"), t("点提醒入口。这里有一条本次练习生成的计划提醒。")),
      step('a.feed-item[href*="NVDA"]', t("点提醒里的「去处理」"),
        t("读过提醒只会标为已读，建议仍等你决定。")),
      step(keep, t("这次点「维持原计划」"),
        t("看过变更后，保留已有计划。这样就不会按这条建议新增买入线。"),
        { done: () => api.history.decision === "keep" && document.querySelector(".long-done") }),
    ],
    result: kept,
  },
  direct: {
    name: t("自动拟单与立即提交"),
    steps: [
      arrange,
      step(".long-item.open [data-confirm-now]", t("核对限价单，点「确认提交」"),
        t("正式使用时，确认会立即向券商提交挂单。成交要看回执。本次点击只在练习页生效。"),
        { expires: true, signal: "qp:guide-checked" }),
    ],
    result: t("已练到确认提交。本页没有发送订单。正式使用时，请到「券商挂单与提交记录」核实状态。"),
  },
  assistant: {
    name: t("问助理查持仓和做研究"),
    steps: [
      step(".ask-starters .ask-chip", t("选一个问题，先看持仓"),
        t("点第一个问题，把成本和盈亏带入输入框。也可以选择调研、待办或研判偏好。"),
        { scope: ".ask-starters", alternate: ".ask-chip", done: () => document.querySelector(".ask-row input")?.value.trim() }),
      step(".ask-row button", t("按需改写，再点「提问」"),
        t("可以追问「NVDA 用看跌期权保护持仓要多少成本？」练习问题只留在本页，不要输入账户信息。"),
        { scope: ".ask-row", done: () => document.querySelector(".talk.reader") }),
    ],
    result: t("问题已在本页显示，未调用模型。正式看板上可以继续追问。助理提出的修改要你点「应用」才会生效。"),
  },
  research: {
    name: t("核对依据与发起研判"),
    steps: [
      stock,
      step(".stock-tabs [role=tab]:nth-child(2)", t("切换到「依据」"),
        t("这里能核对行情和期权市场数据。这段历史只收录了正股行情，不能据此推算期权报价。")),
      step(".stock-tabs [role=tab]:first-child", t("回到「计划」"),
        t("发起研判前，确认所需的数据是否齐全。有些证据要等研判完成后才会出现。")),
      step(".stock-actions .following button", t("点「立即重新分析」"),
        t("正式看板会按模型设置发起分析。本次练习停在入口，不调用模型或消耗额度。"),
        { signal: "qp:guide-analysis" }),
    ],
    result: t("你已找到手动发起研判的入口。本页没有启动任务。正式看板有新建议时，回到「待处理」核对变更。"),
  },
  event: {
    name: t("核对事件狙击草稿"),
    steps: [
      stock,
      step("#event-watch .card-toggle", t("展开「事件狙击」"),
        t("回到财报发布前。线索监测只提醒，按公告结果触发订单需要另外确认授权。")),
      step("#event-watch select", t("选择英伟达的财报事件"),
        t("选择计划里的营收问题。看板会列出不同结果对应的订单，供你逐一检查。"),
        { input: true, done: () => document.querySelector("#event-watch .event-draft") }),
      step(filingTime, t("选择「一致后再提交」"),
        t("核对 10-Q 和报告期 2025 年 4 月 27 日。此选项要求初判与复核一致，超时不提交。"),
        { input: true, done: () => document.querySelector(filingTime)?.value === "agreed" }),
      step("#event-watch .event-draft button", t("点「编辑草稿」"),
        t("未超过营收上限时不下单。超过时拟买 1 股。计划没有给出估价区间，还需要补最高买价。")),
      step(session, t("选择「常规及盘前盘后」"),
        t("这次公告在收盘后发布。核对哪些交易时段允许执行，盘前盘后只能用限价单。"),
        { input: true, done: () => document.querySelector(session)?.value === "extended" }),
      step(highest, t`最高买价填 ${plannedPrice} 美元`,
        t("练习用财报日收盘价。这个价格限制成交价，触发条件仍是公告里的营收结果。"),
        { input: true, done: () => document.querySelector(highest)?.valueAsNumber === Number(plannedPrice) }),
    ],
    result: t("已核对草稿。正式使用时还要核对判定条件，再单独确认事件狙击。本页没有调用模型、启动监测或签署授权。"),
  },
};
