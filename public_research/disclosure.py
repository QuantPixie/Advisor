"""Distinguish records of an investor's actions from public market observations.

This pass also runs on final display text. A title or an alert may have a
different punctuation boundary than a plan. A missing subject does not make an
event (such as the exercise of someone's option) a market observation.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any

HINT = re.compile(
    r"行权|指派|交割|交股|交收|过户|接回|正股|保护腿|扛到|展期|滚动保护|移仓|换仓|续保|"
    r"股数|手里|每股成本|已付权利金|持有成本|原始成本|账面|净收益|组合每股|还清融资|仓位|现持|持仓|持股|持有|裸持|融资仓|借款|还款|偿还|归还|欠款|"
    r"进场|入场|出场|离场|已退|止盈|止损|减仓|平仓|建仓|加仓|补仓|清仓|空仓|卖飞|"
    r"挂单|买单|卖单|限价单|止损单|成交|撤单|委托|买过|卖过|买进|买了|卖了|"
    r"(?:保护|期权|看涨|看跌|买入|卖出|合约|订单|买回|卖掉|资金|亏损|赚了|盈利|赔了|现金|余额)|"
    r"\b(?:assign(?:ed|ment)|exercis\w*|delivered|bought|sold|traded|position|holdings?|"
    r"filled|settle[ds]?|close[ds]? out|paid|roll(?:ed|over)?|open orders?|margin|debit|covered by)\b",
    re.I,
)
SENTENCES = re.compile(r"[^。！？!?\n]+[。！？!?]?")


# The normal clause pass handles most text. This second, separate question
# asks about implicit holdings and about past or outstanding transactions.
def review_units(value: str):
    if not HINT.search(value) or value.startswith(("https://", "http://")):
        return
    for match in SENTENCES.finditer(value):
        sentence = match[0].strip()
        if not sentence or not HINT.search(sentence):
            continue
        for start in range(0, len(sentence), 416):
            section = sentence[start : start + 480]
            if HINT.search(section):
                yield section
            if start + 480 >= len(sentence):
                break


def collect_units(value: Any, pool: set[str]) -> None:
    if isinstance(value, dict):
        for part in value.values():
            collect_units(part, pool)
    elif isinstance(value, list):
        for part in value:
            collect_units(part, pool)
    elif isinstance(value, str):
        pool.update(review_units(value))


# A completed or pending action is private even in a short title. Include the
# reversed forms, e.g. "exercise completed". Do not confuse an issuer's sales,
# open interest, or the market's trading volume with a personal fill.
EVENT = (
    r"行[權权]|被?(?:指派|行权|分配到)|交股|交割|交收|卖掉|卖出了?|买回|买进|卖飞|"
    r"接回|接股|交付正股|交出正股|入账|到账|扣款|交券|过户|被平|加仓|补仓|减仓|"
    r"建仓|开仓|清仓|空仓|平掉|平仓(?!量)|止损|止盈|离场|清掉|卖光|清空|出清|被套|"
    r"成交(?!量|额|价|活跃|总额)|挂单|撤销委托|撤单|撤回买单|换仓|移仓|展期|到期作废|"
    r"取消订单|买入|买到|认沽到期|认购到期|兑付期权|买了|卖了|解套"
)
PAST = re.compile(
    rf"(?:早已|现已|已(?:经|于|被|按|自动|全部|部分|全额|完成|在)?|刚(?:才|刚)?|先前|昨日|昨天|昨晚|上周|上次|"
    rf"此前|之前|当时|当天就|今早|今晨|刚才|实际|盘后已|早盘已|最终|曾经|曾|上笔|那笔|本笔|又一次|刚刚)"
    rf"(?:在|被|就|又|有|以|按|经|于|全|部|半|了|都|已|先|自动|提前|开始|完成|当天|上一笔|"
    rf"收盘|到期|下午|上午|美元|[0-9年月日点时分$./:,-]){{0,18}}(?:{EVENT})"
    rf"|(?:{EVENT})(?:完毕|后剩|以后只剩|完成|结束|成功|了|过|后的余款|的回款|所得|后到账|后已|的款项|回执|回报|已确认|已完成|已结算)"
    r"|(?:看跌|看涨|期权|认沽|认购|合同|合约|买单|卖单|订单|挂单)(?:现已|已经|已被|已|完成|刚刚|昨天|刚才)"
    r"|(?:已|刚刚|此前|昨天|实际|刚才)(?:落袋|退出仓位|退出全部|卖完|卖空|减掉|卖出|平掉|还掉|还清|买回|补回|出掉)"
    r"|(?:已|已经)(?:退出|离场)(?:全部|这笔|原来|所持|持仓|仓位|[0-9])"
    r"|(?:交股|行权|交割|被指派|交券)(?:以后|之后|后)(?!可考虑|可以考虑)"
    r"|(?:股数|余额|正股|持股|持有|本金|现金|仓位)(?:变为|降至|只剩|还剩|已归零|清零|已清|已经|实际为)"
    r"|(?:待|等待|等|核对|确认|完成|尚未)(?:券商|经纪商|银行|下周|明天|明早)?(?:指派|交收|交割|交股|交券|行权|入账|到账)"
    r"|\b(?:(?:was|were|has been|have been|already|just|recently|got|previously|yesterday)\s+"
    r"(?:(?:partially|fully|automatically|early)\s+)?(?:assigned|exercised|bought|"
    r"sold(?! out\b)|liquidated|filled|executed|closed out|settled|delivered|rolled|called away)|"
    r"(?:order|exercise|assignment|trade|call|put|shares?) (?:was |were |has |has been )?"
    r"(?:already |partially |fully )?(?:filled|executed|assigned|exercised|settled|"
    r"called away|cancelled|confirmed|completed)|"
    r"(?:exercised|assigned|sold|filled|bought|closed out|rolled) (?:my|our|at|on|yesterday|last|today)|"
    r"after (?:exercising|being assigned|assignment|the fill)|awaiting settlement|assigned overnight)\b",
    re.I,
)
RESTING = re.compile(
    r"(?:保留|留着|挂好|照旧|照原计划|继续挂|撤下|已设|还挂|仍挂|原先|现有|原来|之前|实际|还在|已经)"
    r"[^。；;，,]{0,20}(?:(?:接回|加仓|止盈|止损|限价|卖出|买入|买|卖|保护|挂|回补|补仓)单|委托|挂着)"
    r"|(?:挂单|买单|卖单|接回单|止盈单|止损单|限价单|回补单|委托单|加仓单|买入单|卖出单|补仓单)"
    r"[^。；;，,]{0,16}(?:保留|继续挂|还在|仍在|仍挂|照旧|不动|不变|保持|不撤|有效|在场|仍有效|到期了|已成交|还没撤|已撤)"
    r"|(?:接回|加仓|回补|止盈|止损)(?:单)?(?:仍挂|已挂|还在|照常|不动|照旧|原样保留)"
    r"|(?:已在|仍在|挂在(?!券商的)|挂了|挂着|留着|挂好).{0,12}(?:买入|卖出|加仓|止盈|平仓|接回|回补|减仓)"
    r"|\b(?:existing|standing|pending|resting|active|open|working) (?:limit |buy |sell |stop )?orders?\b",
    re.I,
)


# Protect the link between an individual and an option, including terse option
# desk wording. An expiry/strike in a public quote or new trade idea is allowed.
CONTRACT = re.compile(
    r"看跌|看涨|认购|认沽|保护腿|期权|行权|交股|对冲腿|期权腿|交收|交割|续保|续上保护|到期前|"
    r"保护(?:期|到期|扛|仍|匹配|覆盖|有效|失效|结束|续期|到期日|合约)|整手保护|整组|移仓|垫底|"
    r"到期处理|原保护|换保护|处置保护|行权安排|届满|履约价|[0-9]+(?:\.[0-9]+)?[PC](?:\b|[一-龥])|"
    r"\b(?:puts?|calls?|collars?|hedge|options?|assigned|exercis\w*|expir\w*|protective)\b",
    re.I,
)
USING = re.compile(
    r"靠(?!近[^，,。；;]{0,40}(?:集中|密集))|托底|扛住|扛过|扛到|留到|留着|照旧|保留|原先|仍有|现在有|已持|延续|展期|续保|续上|续买|"
    r"续保护|不续|换保护|换成|换到|续到|有效期内|依旧|仍在|还在|不再匹配|仍匹配|仍覆盖|继续覆盖|"
    r"继续拿|继续带|带着|继续用|在手|正好覆盖|覆盖了|仍然有效|保住了|到期后再|到期前卖|提前卖掉|"
    r"平掉|一并卖|一并平|卖掉|卖还|反向平仓|平去|单独卖|一起卖|不要让|不要单独|不要提前|让它|"
    r"自动行权|交股|指派|先卖股|先卖期权|不重复买|不补买|不重买|不再补|无需另买|"
    r"没有保护|未受保护|未覆盖|不受保护|整手保护|到期日处理|保护过期|保护期满|行权后|等到期|"
    r"新加的|原来的|先前的|老的|旧的|原定|本来的|最后一张|上一张|这张|这一张|那张|手里|手上|所持|"
    r"现有|已有|已买|不动|不变|保护到期|落实后续保护|持有至|持有到|保护仍|还剩|防线还在|护到|护住|保护中|有保护的|"
    r"拿到到期|守到|继续留|(?<!继)续持|拿过|持股到|有保护时|依靠|按原计划|一同处理|到期前处理|现在处理|"
    r"\b(?:holding|currently|still|owns?|owned|keep|kept|retain|close out|rely on|remain|continue|"
    r"existing|uncovered|covered by|expires?|through expiration|carry|roll over|rolled|exercise at expiry)\b",
    re.I,
)
TERMS = re.compile(
    r"[0-9]{1,4}(?:年|月|日|号|[.:/-]\d)|[0-9]+(?:\.[0-9]+)?\s*(?:美元|美金|天|张|手|股|%|[PC])|"
    r"\d+\s*(?:的)?(?:看跌|看涨|认沽|认购|期权|保护|行权)|[0-9]{2,}|一手|一张|整手|一整组|"
    r"年底|年末|月底|月末|本周|周[一二三四五六日]|明天|明早|今天|今晚|到期日|本月|下周|下月|当前|现有|"
    r"\b(?:January|February|March|April|(?-i:May)|(?i:may)(?=\s+\d)|June|July|August|September|October|November|December|"
    r"Friday|tomorrow|today|this week|next month)\b",
    re.I,
)
IMPLIED = re.compile(
    r"(?:没有|未有|并无|已无|无可|没有可|不再有|没有需要|还没有|暂时无|当前无|未有可|现在无|目前无)"
    r"[^。;，,]{0,14}(?:股票持仓|保护的股票|整手股票|仓位|持股|持仓|持有|在手|保护的正股|备兑的正股|"
    r"可保护|正股或|正股和|正股可|头寸|挂单|委托单|剩余持股|正股数量|正股$|看跌保护|未平仓合约)"
    r"|(?:已无|手头无|尚无|无现有|现无|仍无|没持有|尚未持有|没有持有)(?:持有|持仓|股票|仓位|正股|期权|看跌|合约)"
    r"|制定计划时(?:有|未|尚|没)|没有需要保护|没有可保护|没有可供备兑|没有可备兑|没有股票可|"
    r"(?:正股|股票|持股|持仓|头寸|挂单|账户|订单)(?:都)?(?:是零|为零|为0股|都没有|已没有|尚未建立|已经清掉|没有了)|"
    r"(?:已有的?|兑现|现有的?|保留.{0,8})交股权|旧合约|既有期权|已平(?!均|仓量|衡|滑|稳)|仍有保护|仍在保|持仓照旧|仓位照旧|"
    r"旧(?:看跌|看涨|保护|期权|认沽|认购|仓位|合约)|卖旧买新|平旧开新|旧仓到期|旧腿|原保护|换保前不挂|"
    r"(?:行权价|看跌|期权|整手|到期前).{0,16}(?:兜底|护住|托底|已覆盖|正好匹配|已经匹配)|"
    r"原看跌|原看涨|原期权|既有合约|保护续期|老合约|续保日|续保窗口|到期续保|补齐保护|继续空手|到期换仓|"
    r"看跌已|已看跌|行权了|行权完|现有看跌|看跌仍|看跌到期时|已到期|交股后|看跌交股|持有期权|"
    r"已锁住|已经锁|还清融资|买过|卖过|实际已|已被|上次交易|上次操作|原有保护|挂单仍|原单|持仓已|"
    r"这张看跌|这张保护|这张看涨|这张期权|原有合约|原保护|手里的看跌|原先的看涨|裸持部分|"
    r"接回单|还没成交|已经平|已经清仓|拿到了|卖空了|继续空仓|已不再持有|满仓持有|仓位归零|已无持仓|"
    r"只剩现金|指派通知|交割款|成交回执|成交记录|已止盈|已止损|已回补|卖出后剩|上笔|原挂单|现存挂单|"
    r"账上|我的|您的|已授权|实际亏损|已亏损|个人成本|交易记录|已兑现|建仓时|入场时|初始成本|最初成本|"
    r"\b(?:our holdings?|assigned shares|my trades?|your calls?|my puts?|order receipts?|"
    r"after delivery|previously (?:held|owned)|no longer own|sold out of|shares called away)\b",
    re.I,
)
# These fixed conditionals contain no details of an existing account or contract.
GENERIC = frozenset(
    {
        "若有看跌保护,可保留",
        "若有相应看跌期权,可行权交股",
        "若有相应看跌期权",
        "若持有相应看跌期权,同时卖出",
        "若持有相应期权,一并平仓",
        "若有看跌保护",
        "若有保护,可持有",
        "可行权交股",
    }
)
GENERIC_DUE = re.compile(
    r"若(?:首次)?减仓后看跌期权与持股不再匹配,在下一个美东[0-9]{1,2}:[0-9]{2}平掉多余部分"
)


# The same evidence occurs across reports, plans, captions and alerts.
# Each isolated process uses one policy. Only pure, exact-text checks
# are shared in memory, never model decisions or account-specific logic.
@lru_cache(maxsize=65536)
def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cf"})
    text = re.sub(r"\[(?:d:[a-z_]+|[rn]\d+)\]", "", text)
    return re.sub(r"(?<=[一-龥])\s+(?=[一-龥])", "", text).strip(" 。;!?")


# An execution need not use the word "trade". A completed entry ladder, its
# remaining buying capacity or an over-limit position can identify the account.
# Cover both word orders, including captions, translations and split sentences.
STEP = (
    r"(?:(?<!分)批次|档位|档|(?<!分)批(?!准|复|订单|许可)|笔|层"
    r"|限价单|买单|卖单|委托单|建仓步骤|补仓步骤|加仓步骤)"
)
DONE = (
    r"(?:完成|做完|买完|补完|打完|买到|执行完|成交|进场|入场"
    r"|拿下|落袋|用完|吃到|填满|买齐|触发完|做过|接到|接完)"
)
TRANCHE = re.compile(
    rf"{STEP}(?:(?:均|全|都|早|现|部分|刚|已|于|被|在|经|首次|之前|先前"
    rf"|了|才|就|又|[0-9年月日.$]){{1,16}}{DONE}|完成|做完|执行完|买完|用完|接完)"
    rf"|(?:已|已经|刚刚|之前|上次)?(?:完成|买入|买到|做完|用完|执行了)"
    rf"(?:第|前|了|[一二三四五六七八九十两0-9年月日.$、和与]){{1,18}}{STEP}"
    r"|(?:今天|昨天|刚才|现已|此前|已经|上一|按原计划|刚刚|收盘|这次|这一步).{0,10}(?:这一步|这步|步骤|执行)完成"
    r"|(?:没做的|剩下没做的|未执行的).{0,13}做完|上次的.{0,8}已执行"
    r"|(?:不够|不到|不足|未满|没满|凑不齐|凑不够|不满|只够|还差|仅有|正好有|刚好够)(?:买|卖|做)?"
    r"(?:整|一整|[0-9一二两三四五六七八九十百千半]+)(?:手|股(?!价|本)|张(?!表))"
    r"|(?:期权|交易|看涨|券商)?权限(?:等级|级别)?(?:是|为|有|只有|仅有|[:：])?\s*(?:[一二三四五六七八九十0-9]|[Ll]evel|不足)"
    r"|(?:付不起|买不起|买得起|付得起|也够买|做不了|开不了仓|不够开仓|余额不够|额度不足|资金不足|余额不足)"
    r"|(?:仓位|头寸|敞口)(?:降回|降至|回到|降向|超出|超过|高于|已超|已达|贴近|接近|已满).{0,15}(?:上限|限额|预算)"
    r"|(?:高于|超过|超出|低于|刚好在|突破|触及|已经到|离).{0,12}(?:[0-9%]|单笔|仓位|预算|账户|单股|风险|额度)的?上限"
    r"|(?:单笔|单票|仓位|持仓|加仓|可买|计划资金|账户|单股)上限(?!规则)|可用购买力|剩余购买力|已用保证金"
    r"|\b(?:cannot afford|can afford|not enough (?:shares|cash|funds)|"
    r"less than (?:a |one )?(?:full |round )?lot|"
    r"options? (?:permission|approval|trading) level|buying power (?:is|of)|overweight position|"
    r"(?:position|per[ -]trade) (?:is (?:already )?)?(?:back |down )?"
    r"(?:over|above|near|at) the (?:limit|cap))\b"
    r"|交出全部(?:股票|正股)|看跌(?:期权)?会作废|恰好.{0,12}要主动处理|券商更早的?截止"
    r"|券商仍有效的|今天先撤|上次的单子|券商强制平仓|仍生效的本轮委托"
    r"|(?:deliver|hand over) all (?:the )?shares|broker.s earlier cutoff"
    r"|带(?:着|有)?融资|带(?:着|有)?杠杆|融资买股|融资建仓|持股有融资|融资持股|含借款|持股需借款"
    r"|\b(?:bought on margin|held on margin|holding on margin|using margin|leveraged position)\b"
    r"|视为已完成|不再重复(?:挂|下|买入)|不再补挂|档照旧挂|最后一批等"
    r"|(?:剩下|余下|剩余)的?(?:一半|半仓|[一二三四五六七八九十两0-9.%]+(?:成|股|张|手|%))继续"
    r"|(?:单只股票)?仓位上限(?:是|为|约|只有)|(?:仓位|持仓|头寸)(?:已|仍|还|已经)?(?:超[标限]|过重|过大|偏高)"
    r"|(?:已(?:经)?超[过出]|高于|超出)(?:单只股票|单股|[0-9.%]+|仓位|持仓|风险)?上限(?:的仓位)?"
    r"|(?:可加|可补|可买|可用|还可投入|已用|已投入|剩余)(?:仓位|金额|额度|份额|资金|预算)|离上限更远"
    r"|(?:全部用于|只保留).{0,15}(?:这[一二三四五六七八九十两0-9]?批|第[一二三四五六七八九十两0-9]+批)"
    r"|\b(?:(?:batches|tranches?|orders?|entries|lots?|rungs?|buy levels?|tiers?)"
    r"\s+(?:(?:already|both|all|have|has|been|partly|partially|fully|are|is|were|was|now|previously)\s+){0,6}"
    r"(?:done|complete[d]?|filled|executed|bought|exhausted|used up)|"
    r"(?:completed|filled|executed|bought) (?:the |both |first |last |two |all |previous |three |\d+ ){0,5}"
    r"(?:batches|tranches?|orders?|entries|lots?|rungs?|tiers?)|remaining buying power|"
    r"(?:position|exposure|allocation) (?:is |has |already )*(?:over|above|exceeds?|exceeded) "
    r"(?:the |its |our )?(?:limit|cap)|"
    r"(?:unused|remaining|available) (?:allocation|buying capacity|position budget))\b",
    re.I,
)


@lru_cache(maxsize=65536)
def completed(text: str) -> bool:
    """Read execution shorthand across separators or a reference, too."""
    s = normalized(text)
    return bool(TRANCHE.search(s) or TRANCHE.search(re.sub(r"(?<=[一-龥])[,;:、。… ]+(?=[一-龥])", "", s)))


# A past action can be presupposed by a renewal, a demonstrative or an
# unchanged validity notice. Inspect the wording that will actually be read.
PRESUPPOSED = re.compile(
    r"(?:这|那|前|上|该|原来这)(?:一)?(?:张|份|手|道|笔)(?:到期的?|在用的|已有的|原有的|看跌)?"
    r"(?:保护|看跌|看涨|认沽|认购|对冲|保单|持仓|挂单|委托)"
    r"|(?:既有|原来|手中|已有|持有着|现有|在手|买好的?|已购入)(?:的|那份|那笔|这份)?"
    r"(?:看涨|看跌|保护性?期权|对冲合约|看跌保护|期权头寸|保护合约)"
    r"|(?:已(?:经)?|上次|早先|之前|原来|此前|昨天|先前)(?:在券商处|在券商|提前|预先)?"
    r"(?:挂出|挂好|挂上|挂了|挂着|挂的|挂过|下过|提交的|确认的|确认过的|确认好|授权的)"
    r".{0,10}(?:订单|单子?|委托|限价买入|限价卖出|交易)"
    r"|(?:挂单|买单|卖单|待成交单|确认过的订单|止盈单|止损单|原委托|旧委托|旧单|在途订单)"
    r"(?:照常|依然|继续|保持|仍然|仍|还|全都|都)(?:在|有效|生效|保留|成交|不变|照旧)"
    r"|(?:照常|维持|保持|继续|现有|之前那|之前的|昨天的|原先的)旧单|不让旧单"
    r"|现在它已(?:经)?(?:接近|进入|变成)?价内|(?:现在|原本|手中|已经)(?:这份)?保护值得留"
    r"|(?:已经|仍然|现在|目前)(?:被)?(?:看跌|看涨)?(?:期权|保护)(?:覆盖|盖住|护住)"
    r"|(?:已有|既有|现在的|原先的|已买)(?:买入的|卖出的)?(?:保护|看跌|看涨|期权)(?:到期|仍在|还在)"
    r"|(?:这|那|该|同一|上一|手头的?)份(?:看跌|看涨)?(?:保护|对冲|保险)(?:的?期限|[0-9]+月)"
    r"|(?:看跌|看涨|保护性?)期权(?:仍在|还在|还有效|已经|尚未到期|仍有效)"
    r"|(?:两者|二者|两项|两边|两个头寸|正股和期权|正股与期权|组合|加在一起)"
    r"(?:的|现在|目前)?(?:合计|一共|总计|累计|总共)?(?:才|仅|只|已|实际|共)?(?:赚|亏|盈利|损失|盈亏|亏了|损益)"
    r"(?:为|是|了|约|只有|大约|近|:|[$¥+\- ]){0,8}[0-9]"
    r"|(?:按原|到期的?|当日|这次|现在|明天|今天|继续)行权交股|行权交股最(?:划算|合算)"
    r"|(?:盖住了?|盖过了?)(?:听证|[0-9]{1,2}月[0-9]{1,2}日的?(?:参院|参议院)?听证)"
    r"|(?:已经|仍然|还|也)?(?:按原计划|照旧)?(?:保留|留着)原来的保护"
    r"|(?:要求|需要|必须有|须有)(?:持有)?(?:一?整手|满一手)(?:正股|股票)?"
    r"[,，;。 ]*(?:用不上|不够|做不了|不满足)"
    r"|(?:不必|不用|无需)(?:改|改动|变更|修改)(?:目前的?|当前的?)?挂单"
    r"|(?:单子|挂单)(?:维持原样|保持不变|照旧|维持不变)|只等(?:[0-9.]+(?:美元)?的?)?挂单成交"
    r"|(?:所有|各项)挂单(?:和节点)?都?(?:还没|没有|未)触发|趁期权还在"
    r"|看跌期权仍然深度价内|行权的安排不受影响|为剩余整手股票续买|腾出额度再谈低吸"
    r"|\b(?:the|your|our) (?:standing|working|resting|open|pending|existing) orders? "
    r"(?:are|is|remain|remains|have|has|do not need)\b"
    r"|(?:用到|动用|使用过|用上|动用过|利用了|占用过)(?:了|过)?(?:券商的?)?(?:融资|杠杆|保证金)(?!担保|额度|安排|计划|责任)"
    r"|(?:已经|仍然|目前|尚|还)?(?:在预算之内|在预算内)(?=[。，；,;]|$)"
    r"|(?:高于|低于)[0-9.]+(?:美元)?[,; ]*(?:平掉期权|若同时持有股票和相应期权)"
    r"|(?:若收|收在|若收于|若收盘价为)[0-9.]+美元(?:则|就|可|能|会)*(?:赚|亏|盈利|亏损)(?:约|大约)?[0-9.]+美元"
    r"|\b(?:margin|leverage|financing) (?:has been|was|is being|is already) (?:used|drawn)\b"
    r"|\b(?:using|used|took out|drew on) (?:a |the )?(?:margin loan|brokerage credit|margin financing)\b"
    r"|\b(?:remaining|our|my) (?:round|full) lots?\b"
    r"|\bif it closes at \$[0-9.,]+[ ,]+(?:you|we) (?:will|would) (?:earn|make|lose)\b"
    r"|已(?:经)?(?:向券商)?(?:确认|核实)(?:了)?(?:券商的?)?(?:行权|交割|指令|操作)?截止时间"
    r"|\b(?:needs?|requires?) a (?:full |round )?lot.{0,24}\b(?:short of|lack|cannot use|do not have)\b"
    r"|\b(?:already|have|has|we) confirmed (?:the )?broker['’]s (?:cutoff|deadline)\b"
    r"|(?:刚好|恰好|正好|几乎|已经)(?:在|落在|卡在|超出|用完)(?:风险)?预算(?:之内|以内|之外|外|内|上限)"
    r"|(?:补齐|无须重复购买|不(?:必|用|需要)再买)(?:现有)?(?:看跌|期权|保护)"
    r"|(?:不|别|无需)(?:用|要|必)?再(?:买一份|买一张|补一份)(?:保护|看跌|保险)"
    r"|(?:不必|不用|不需要)再买(?=$|[。；;，,!?！？])"
    r"|(?:相当于|等于|折合)(?:按|以)?(?:约|近|大约)?\s*\$?\d[\d,.]*(?:美元|元)?(?:左右)?(?:离场|退出|交股)"
    r"|(?:剩余|余下|剩下的)(?:原股|股份|股票|正股)(?:与|和|连同)(?:到期|看跌)?期权"
    r"|(?:需要|不要|不能|无需|不)等(?:待)?自动行权|(?:含|包括)约?\d[\d,.]*(?:美元|元)?的期权费"
    r"|(?:[一二两三四五六七八九十0-9]+个问题我直接回答|现在要缩小|拿到[0-9]+月[0-9]+日)"
    r"|\b(?:no need to buy (?:it |them )?again|the remaining (?:shares|stock) and (?:the )?puts?)\b"
    r"|(?:目前|现在|眼下|现价|刚刚|已经|接近|刚好|大体|差不多)(?:基本|大致)?(?:持平|回本|保本)"
    r"|基本保本|基本回本|赚回成本|持股打平|盈亏打平|不赚不亏|从建仓起算|从买入算"
    r"|(?:两腿|整组|合计|相抵|组合|收[0-9.]+则|跌到这里)(?:已|最多|最少|仍|仅|大约|约)*(?:亏|赚)(?:了|约|近|损)?[$0-9]"
    r"|内在价值少拿|(?:它|它们|两者)约[$0-9].{0,15}内在价值|净回收仍|剩余净款"
    r"|\b(?:now|already|almost|currently|roughly|basically|nearly|just) (?:at |back to )?break[ -]?even\b"
    r"|\b(?:this|that|the current|the existing|my|our|your) (?:put|call|hedge|contract|protection)\b"
    r"[.?! ]{1,4}(?:it |they )?(?:will |still )?(?:expir\w*|cover\w*|remain\w*|cost\w*)"
    r"|还有[一两二三四五六七八九十0-9]+(?:张看|手正股|股仓)|期权那部分已经"
    r"|(?:[一二三四五六七八九十0-9]+者|两边|股票和期权)(?:合计|相抵|汇总)后?(?:只|仅)?(?:亏|赚)"
    r"|\b(?:the two (?:legs|positions)|both positions|the stock and (?:the )?put) "
    r"(?:have |are |together )*(?:lost|gained|down|up|show a loss of) (?:only )?[$0-9]"
    r"|\b(?:the|these|those) (?:puts?|calls?|options?) (?:are|is) still (?:active|open|in place|valid)\b"
    r"|\b(?:this|that|the existing|the current|the original|our|your) "
    r"(?:put protection|protective put|protective option|hedge|put position|call position) "
    r"(?:already |still |also )?(?:expires?|covers?|covered|lasts?|costs?|remains?|is in place)"
    r"|\b(?:orders? (?:already )?(?:placed|confirmed|authorized)|pending orders?|standing orders?)"
    r"(?: and (?:other )?(?:confirmed|authorized) orders?)? "
    r"(?:will |still )?(?:remain|stay|continue|are active)"
    r"|\b(?:already (?:placed|confirmed|authorized) (?:the )?(?:orders?|trades?)|"
    r"previously authorized orders?|orders? (?:that )?(?:have|has) already been (?:submitted|confirmed))\b",
    re.I,
)


# A payoff example can spell out the share count as an unlabelled factor
# and the entry price as one side of a subtraction. The total alone may
# still expose the lot size if a per-share loss is given alongside it.
FACTOR = re.compile(
    r"(?:\d|[)）])\s*(?:美元|元)?\s*(?:[×*✕⋅]|x(?!\s*\d+(?:\.\d+)?x\b)(?=\s*[$\d(])|"
    r"乘以?|times|multiplied by)"
    r"\s*(?:约|共|[($¥]|USD\s*){0,3}\s*[0-9零一二三四五六七八九十百千万两]"
    r"|(?:亏损?|到期价值|止损|获利|损益|净收|净赚|profit|loss|payoff)"
    r"[^。；;!?]{0,25}\(\s*[$]?[0-9,.]+\s*[-–−+]\s*[$]?[0-9,.]+\s*\)",
    re.I,
)
TOTAL_RESULT = re.compile(
    r"(?<!每股)(?<!每张)(?<!每份)(?:止损(?:时|后|将|预计)?(?:亏损?|损失|约亏)|(?:总计|合计|累计|实际|总共|共计|一共|整笔|净|总)(?:约|将|会)?"
    r"(?:浮?[亏赚]|损失|盈亏|损益|获利|回收|赚取)|预计亏损额|亏损总额|这笔(?:盈亏|亏损|损失))"
    r"(?:损|金额|了|大约|约|共|将|达|为|近|[ $¥+≈:=\-]){0,9}\d[\d,.]*\s*(?:美[元金]|元)(?!/股)"
    r"|\b(?:net|total|overall|aggregate|combined|actual|stop[- ]loss) "
    r"(?:gain|loss|profit|payoff|losses|proceeds|P[&/]?L)(?: would be| of| is| was| about| approximately|"
    r" roughly| equals?|[≈:=]|\s){0,12}\$\s*[0-9][0-9,.]*(?![\d,.])"
    r"(?!\s*(?:per (?:share|contract)|/share|million|billion|trillion)\b)",
    re.I,
)
PRODUCT_CUE = re.compile(r"[×*✕⋅乘]|[xX](?=\s*[$(\d])|multiplied|times|[（(]", re.I)
LOSS_CUE = re.compile(r"亏|赚|损失|盈亏|损益|获利|回收|gain|loss|profit|payoff|proceeds|P[&/]?L", re.I)


def private_math(text: str) -> bool:
    return bool(
        (PRODUCT_CUE.search(text) and FACTOR.search(text))
        or (LOSS_CUE.search(text) and TOTAL_RESULT.search(text))
    )


def presupposed(text: str) -> bool:
    if not text:
        return False
    value = normalized(text)
    return bool(
        PRESUPPOSED.search(value)
        or PRESUPPOSED.search(re.sub(r"(?<=[一-龥])[,;:、。… ]+(?=[一-龥])", "", value))
    )


@lru_cache(maxsize=65536)
def exposed(text: str) -> bool:
    """Check a single fragment, regardless of any confidence score."""
    s = normalized(text)
    return not (s in GENERIC or GENERIC_DUE.fullmatch(s)) and bool(
        private_math(s)
        or PAST.search(s)
        or completed(s)
        or presupposed(s)
        or RESTING.search(s)
        or IMPLIED.search(s)
        or (CONTRACT.search(s) and USING.search(s) and TERMS.search(s))
    )


# Resolve information split over two clauses or two adjacent sentences, without
# dropping other topics (including a price target in the same paragraph).
BOUND_FACT = re.compile(
    r"(?:已|已经|刚刚|刚才|昨日|昨晚|上周|之前|昨天|操作记录|交易结果)[,;。:…-]{1,4}"
    rf"(?:被|完成|提前|自动|全部|部分)?(?:{EVENT})"
    r"|(?:行权|交割|交股|平仓|撤单|委托|卖出|接回|成交)[,;。:…-]{1,4}(?:已完成|已执行|完成|成功|确认|已确认)"
    r"|(?:看跌|期权|订单|保护|买单|卖单)[,;。:…-]{1,4}(?:已|刚才|昨天|原有|仍在|还在|照旧|尚未)"
    r"|(?:担保金(?![,;。:…-]+\d{1,2}月)|还款额|借款|剩余欠款|账面余额|持有成本|买入均价|行权回款)[,;。:…-]{1,4}"
    r"(?:(?:约|大约|为|共|是|USD|[$¥￥]){0,4})\d",
    re.I,
)
SPECIFIC = re.compile(
    r"行权|指派|正股|交股|到期|保护|看涨|看跌|认沽|认购|买单|卖单|挂单|接回|交割|交收|限价单|余款|"
    r"卖了|买了|卖掉|补仓|仓位|未平仓(?!量)|已清|订单|没撤|委托|回款|质押|实付|实收|现金|"
    r"\b(?:exercis\w*|filled|assigned|contracts?|puts?|calls?|holdings?|shares?|delivered|settled)\b",
    re.I,
)
DETAIL = re.compile(
    r"^(?:剩下|剩余|一共|共计|合计|一笔|共|约|大约|大概|到手|净收|每股|(?<!共)收到|返还|交收|交割|成交|均价|共收|"
    r"权利金|执行价|行权价|价格|价位|到期|期限|每张|为|按|在|于|是|金额|数量|约合|仍是|到|还有|另有|"
    r"at|on|for|at a price of|strike|expires?|USD|[$¥￥]|\s)*"
    r"\d[\d.,/%$年月日天周每股张手期点钟元美英时约:至分 -]*"
    r"(?:到期|交收|交付|结算|平仓|一股|每股|股|张|手|成交|到账|入账|剩余|到手|价位|天后|看跌|看涨|保护|合约)?$",
    re.I,
)


# The figures of the company, in a clause that holds nothing else.
COMPANY_FIGURES = re.compile(
    r"(?=.*(?:应收|现金流|收入|营收|毛利|指引))(?:若|如果|且|并且?|或|及|和|、|公司|英伟达|苹果|特斯拉"
    r"|应收(?:账款)?(?:天数)?|(?:经营|自由)现金流|(?:第?[一二三四]季度?|单季|全年|下一?季度?)?(?:收入|营收|毛利率?|净利润|指引)"
    r"|环比|同比|继续|明显|大幅|持续|恶化|改善|下降|下滑|上升|增长|不?(?:低于|高于)|超过|达到"
    r"|[0-9]+(?:\.[0-9]+)?(?:亿美元|%|天))+"
)


def boundary(text: str) -> bool:
    return bool(BOUND_FACT.search(re.sub(r"\s+", "", normalized(text))))


PREMISE = re.compile(
    r"正股成本|成本[价线为约到是]|原始成本|已付|裸股成本|每股成本|买入成本|平均成本|成交成本|"
    r"浮动盈亏|账面|原有|持有至到期|持有到期|整组|继续持有至|已经锁定|投入成本|支付的权利金|原权利金|"
    r"还款|偿还融资|融资借款|到期交股|实际收益|期权市值|全部行权|每股净成本|现有正股"
)
DERIVED = re.compile(
    r"(?:亏|赚|盈利|盈亏|获利|盈余|损失|回收|回本|亏损|现金|造价|收益|赔|回款|盈[利亏]为|保本|"
    r"净收|本金|到手|回笼|腾出|已花|总值|净值|净损|合计)[^，。;；]{0,22}[0-9]|"
    r"(?:[0-9]+[.0-9]*).{0,12}(?:赚|亏|损失|保本|到账|盈利|实收|盈亏平衡|回本|净损)|"
    r"(?:每股|每张|每手|总计|分别|合计|一共)(?:约|最少|最多|能|还|净|少)?(?:赚|亏|损失|拿回)"
)


# "Roll Call" is a publication.
ROLL = re.compile(
    r"卖旧买新|平旧开新|旧(?:看涨|期权|看跌|保护|合约)|新旧期权|现有(?:的)?看跌|已有(?:的)?看跌|"
    r"换保成本|保护续期|换保费用|补齐保护|旧腿|当前合约|这张(?:期权|看跌|看涨)|"
    r"(?:行权价|看跌|期权|到期前).{0,16}(?:兜底|护住|托底|已覆盖|正好匹配)|"
    r"\b(?:(?!roll call\b)roll(?:ing|ed)? (?:my |your |the |our )?(?:old |existing |current )?"
    r"(?:hedge|put|call|contract)"
    r"|old (?:option|contract|put|call)|existing (?:put|call|hedge|collar))\b",
    re.I,
)
ROLL_DETAILS = re.compile(
    r"换至|换到|换成|换保|移仓|展期|剩余持仓|补交差价|补差价|净付|净收|卖股再平|收回.{0,10}权利金|"
    r"旧仓|旧腿|少付|多付|实付|新合约|新保护|余股|仍匹配|继续保护|保护失效|失去保护|"
    r"仍有保护|原到期|重买|续保|到期前|首个能操作|还需支付|还需要付|每股还要|额外付|"
    r"\b(?:net debit|net credit|pay another|receive another)\b",
    re.I,
)


def associated(text: str, fragments: list[str], score: float) -> set[str]:
    """Return only affected fragments. Keep the issuer's thesis and alternatives."""
    if not 0 <= score <= 1:
        raise ValueError("invalid execution review")
    full = normalized(text)
    financial = bool(CONTRACT.search(full) and USING.search(full))
    inferred = bool(PREMISE.search(full) and DERIVED.search(full))
    link = boundary(full)
    history = link or any(exposed(f) for f in fragments)
    if not (history or financial or inferred or score >= 0.65):
        return set()
    risky = set()
    for frag in fragments:
        f = normalized(frag)
        if not f or f in GENERIC or GENERIC_DUE.fullmatch(f) or COMPANY_FIGURES.fullmatch(f):
            continue
        if (
            (inferred and (PREMISE.search(f) or DERIVED.search(f) or DETAIL.fullmatch(f)))
            or (history and DETAIL.fullmatch(f))
            or (
                link
                and (
                    SPECIFIC.search(f)
                    or re.fullmatch(r"已|已经|之前|昨天|完成|刚刚|刚才|卖出|上周|成功|已确认", f)
                )
            )
            or (
                financial
                and TERMS.search(f)
                and (CONTRACT.search(f) or USING.search(f) or DETAIL.fullmatch(f))
            )
            or (history and TERMS.search(f) and SPECIFIC.search(f))
            or (score >= 0.65 and (USING.search(f) or (SPECIFIC.search(f) and TERMS.search(f))))
            or (score >= 0.90 and HINT.search(f))
        ):
            risky.add(frag.strip())
    return risky


def payoff_details(text: str, fragments: list[str]) -> set[str]:
    """A payoff expressed in a following sentence may reveal the original basis."""
    linked = set()
    if ROLL.search(text):
        for fragment in fragments:
            if ROLL.search(fragment) or ROLL_DETAILS.search(fragment):
                linked.add(fragment.strip())
    if not PREMISE.search(text) or not DERIVED.search(text):
        return linked
    return linked | {
        part.strip()
        for part in fragments
        if DERIVED.search(part)
        and not re.search(r"(?:公司|业务|季度|营收|预期每股盈利|财报|毛利率|净利润)", part)
    }


@lru_cache(maxsize=32768)
def check_output(text: str) -> None:
    fragments = re.split(r"[。！？!?；;\n，]|(?<!\d),|,(?!\d)|\.(?=\s+[A-Z])", text)
    if (
        private_math(normalized(text))
        or completed(text)
        or presupposed(text)
        or boundary(text)
        or payoff_details(text, fragments)
        or any(exposed(part) for part in fragments)
    ):
        raise ValueError("unresolved transaction exposure")


@lru_cache(maxsize=65536)
def _check_field(item: str) -> None:
    if (
        HINT.search(item)
        or private_math(normalized(item))
        or PAST.search(item)
        or IMPLIED.search(item)
        or RESTING.search(item)
        or ROLL.search(item)
        or completed(item)
        or PRESUPPOSED.search(item)
    ):
        check_output(item)


def check_document(name: str, value: Any) -> None:
    """Recheck generated headlines, alerts, plan/replay text and long cards before sealing."""
    if re.fullmatch(r"(?:(?:en|zh)-)?stories-\d+", name) and isinstance(value, list):
        # Third-party text is not a personal record. Related report captions are.
        value = [row["advisories"] for row in value if row.get("advisories")]
    elif not re.fullmatch(r"(?:zh|en)-(?:home|stock-[A-Z]+|scorecard|report-\d+)", name):
        return

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)
        elif isinstance(item, str) and not item.startswith(("https://", "http://")):
            _check_field(item)

    # These are direct views of the licensed vendor tables, independent
    # of the reader. "Just sold" in an issuer headline is not a trade receipt.
    # Do not exempt any field inside a judgment or an alert, including sources.
    if isinstance(value, dict) and (name.endswith("-home") or "-stock-" in name):
        value = {k: v for k, v in value.items() if k not in ("facts", "news_page", "recent")}
    visit(value)
