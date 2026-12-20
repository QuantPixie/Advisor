"""Distinguish records of an investor's actions from public market observations.

This pass also runs on final display text. A title or an alert may have a
different punctuation boundary than a plan. A missing subject does not make an
event (such as the exercise of someone's option) a market observation.
"""

from __future__ import annotations

import re
import unicodedata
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
    rf"(?:在|被|就|又|有|以|按|经|于|全|部|半|了|都|已|先|又|自动|提前|开始|完成|部分|全部|当天|上一笔|"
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
    r"(?:filled|executed|assigned|exercised|settled|called away|cancelled|confirmed|completed)|"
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
    r"靠|托底|扛住|扛过|扛到|留到|留着|照旧|保留|原先|仍有|现在有|已持|延续|展期|续保|续上|续买|"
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
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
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
        "若减仓后看跌期权与持股不再匹配,在下一交易时段平掉多余部分",
    }
)


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cf"})
    text = re.sub(r"\[(?:d:[a-z_]+|[rn]\d+)\]", "", text)
    return re.sub(r"(?<=[一-龥])\s+(?=[一-龥])", "", text).strip(" 。;!?")


def exposed(text: str) -> bool:
    """Check a single fragment, regardless of any confidence score."""
    s = normalized(text)
    return s not in GENERIC and bool(
        PAST.search(s)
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
    r"^(?:剩下|剩余|一共|共计|合计|一笔|共|约|大约|大概|到手|净收|每股|收到|返还|交收|交割|成交|均价|共收|"
    r"权利金|执行价|行权价|价格|价位|到期|期限|每张|为|按|在|于|是|金额|数量|约合|约为|仍是|到|还有|另有|"
    r"at|on|for|at a price of|strike|expires?|USD|[$¥￥]|\s)*"
    r"\d[\d.,/%$年月日天周每股张手期点钟元美英时约:至分 -]*"
    r"(?:到期|交收|交付|结算|平仓|一股|每股|股|张|手|成交|到账|入账|剩余|到手|价位|天后|看跌|看涨|保护|合约)?$",
    re.I,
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


ROLL = re.compile(
    r"卖旧买新|平旧开新|旧(?:看涨|期权|看跌|保护|合约)|新旧期权|现有(?:的)?看跌|已有(?:的)?看跌|"
    r"换保成本|保护续期|换保费用|补齐保护|旧腿|当前合约|这张(?:期权|看跌|看涨)|"
    r"(?:行权价|看跌|期权|到期前).{0,16}(?:兜底|护住|托底|已覆盖|正好匹配)|"
    r"\b(?:roll(?:ing|ed)? (?:my |your |the |our )?(?:old |existing |current )?(?:hedge|put|call|contract)"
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
        if not f or f in GENERIC:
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


def check_output(text: str) -> None:
    fragments = re.split(r"[。！？!?；;\n，]|(?<!\d),|,(?!\d)", text)
    if boundary(text) or payoff_details(text, fragments) or any(exposed(part) for part in fragments):
        raise ValueError("unresolved transaction exposure")


def check_document(name: str, value: Any) -> None:
    """Recheck generated headlines, alerts, plan/replay text and long cards before sealing."""
    if not re.fullmatch(r"(?:zh|en)-(?:home|stock-[A-Z]+|scorecard|report-\d+)", name):
        return

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)
        elif isinstance(item, str) and not item.startswith(("https://", "http://")):
            if (
                HINT.search(item)
                or PAST.search(item)
                or IMPLIED.search(item)
                or RESTING.search(item)
                or ROLL.search(item)
            ):
                check_output(item)

    # These are direct views of the licensed vendor tables, independent
    # of the reader. "Just sold" in an issuer headline is not a trade receipt.
    # Do not exempt any field inside a judgment or an alert, including sources.
    if isinstance(value, dict) and (name.endswith("-home") or "-stock-" in name):
        value = {k: v for k, v in value.items() if k not in ("facts", "news_page", "recent")}
    visit(value)
