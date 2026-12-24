"""How a plan words the sale that an answer of the reader's calls for.

``sale`` says whether giving the answer has shares sold now, how much of them, and whether those that a
put protects stay out of it. It only ever fills in a ticket for the reader to check and confirm. So a
share is given where every word of the sale is known here and nothing said beside it, or in what was
asked, holds it to some of the shares. Anywhere else it is left for them to fill in.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from . import plan
from .answer_words import english
from .price_words import CJK, EXIT, FIGURE

_ORDERS = r"(?:买入?单|卖出?单|挂单|订单|委托|[市限]价单|止[盈损]单)"
_RULES = r"(?:要求|条件|计划|方案|步骤|规则|复核|监测|安排|预案)"
# Words for selling shares now, where they do not name an order, a line or a rule that already stands.
_SELL = re.compile(
    rf"退出(?![^，]{{0,8}}{_RULES})|全退|清仓(?!{_RULES})|清空(?![^，]{{0,6}}{_ORDERS})|[减平砍]仓(?!单|位|{_RULES})|"
    rf"减持(?!{_RULES})|减半|[减砍平清卖]掉|[减砍](?=[\d半一二两三四五六七八九])|出清|抛售|"
    rf"(?<!买)卖(?:出(?!单|价|{_RULES})|(?=[全未光股\d半一二两三四五六七八九]))|兑现|离场|了结|落袋|"
    r"(?:确认|执行|[首先]|直接|立即|全部|手动|人工|选择|同意|现在|一次性|分批|本次)止[盈损]"
    rf"(?!单|位|线|价|点|{_RULES})|"
    r"^止[盈损](?=$|一半|\d+[%％]|[一二两三四五六七八九]成|[部全]|卖|离场)"
)
_STANDS = re.compile(r"[上下]移|收紧|放宽|抬高|提高|设[置为定]|调整|保留")
_OPTIONS = re.compile(r"期权|看[跌涨]|认[沽购]|合约")
_ITS_OPTIONS = re.compile(rf"(?:[个正该]股|股票)的?(?={_OPTIONS.pattern})")
# Shares that no put answers for, and those that one does where they are to stay.
_UNPROTECTED = re.compile(
    r"(?:未|没有?|无|不)(?:被|受到?|获得?|得到|有)?(?:(?:看跌|认沽)(?:期权)?|期权)?(?:所)?(?:保护|覆盖|对冲)(?:着?的)?"
)
_COVERED = r"(?:受到?|被)?(?:(?:看跌|认沽)(?:期权)?|期权)?[所已]?(?:保护|覆盖|对冲)[着中了]?的?"
_LOT = r"(?:部分|持[仓股有]|股票|股份|股数|正股|仓位|头寸|\d+股)"
_STAY = r"(?:保留|留[着下]|持有|不动|不变|除外|不[^，。；]{0,12}卖出?)"
_PROTECTED = re.compile(
    rf"{_COVERED}{_LOT}?[^，。；]{{0,6}}?{_STAY}|{_STAY}[^，。；]{{0,4}}?{_COVERED}{_LOT}"
)
_KEPT_OPTIONS = re.compile(
    rf"(?:保留|留[着下]|持有)[^，。；]{{0,4}}?(?:{_OPTIONS.pattern})+(?![^，。；]*(?:{_LOT}|保护|覆盖|对冲))|"
    rf"(?:{_OPTIONS.pattern})+(?:[仍都也]|继续|全部)*(?:保留|留[着下]|持有|不[动变])"
)
# Said of another time. A condition holds back what follows it, unless it is only that nothing else came up.
_LATER = re.compile(
    r"再(?=[次度跌涨卖减退清])|后续|之后|下次|[跌涨]至|[跌涨]到|跌破|突破|另行(?=[卖减退清])|^\s*(?:若|如|除非)[未无没]"
)
_IF = re.compile(r"^\s*(?:若|如果|倘若|一旦|除非)(?![未无没尚])|^\s*否则")
# Still to be made up one's mind about, or as it stands.
_OPEN = re.compile(
    r"是否|能否|可否|要不要|考虑|评估|讨论|研究|酌情|视情况|另行决定|再议|等到|等待|"
    r"待(?!(?:次日|明[日天]|下一?个?交易日)?开盘)|维持|保持|照旧|照常|不变"
)
# What is not to be sold, a sale that is called off or put off, and another reason to sell.
_SPARED = re.compile(
    rf"(?:不(?!高于|低于|超过|少于|足|迟于|晚于)|未(?!成交)|无需|无须|避免|[别勿]).*|^\s*(?:其他|另外).*|"
    r"(?:停止|暂停|暂缓|暂不|取消|撤[销下掉回]|结束|禁止|严禁|拒绝|放弃|反对|否决|防止|推迟|延后|延迟|延期)"
    rf"(?:剩余|全部|原有|所有|分批|后续|已有|原定|未成交|人工|本次|立即|的)*(?:{EXIT.pattern}|{_SELL.pattern})"
)
_KEEPS = re.compile(r"持有|保留|维持|保持|不动|不变|观察|留着|不再?卖")
_REST = re.compile(r"留(?!意)|除外|余下|剩下|其余|部分")
# Some of the shares only, or not yet. A lot with a name of its own is some of them too (底仓, 交易仓).
_LIMITED = re.compile(
    r"\d+股|(?<![权期时有无不受])限(?![价制])|[最至]多|不超过|[至不]少于?|除(?!非)[^，。；]{1,12}外|[以之]外|"
    r"(?<=[%％成半])(?:以[内上下]|左右|上下)|"
    r"不(?:参与|纳入|计入|包[括含])|暂[不缓](?:执行|处理|操作|下单|提交|[减清平]仓|退出|卖)|"
    r"(?<![持清减平砍加建补开全满空增留余])仓(?![位库])|"
    r"(?:交易|[长中短][线期]|波段|机动|核心|试探|投机|融资)的?(?:持仓|仓位|头寸|股[票份])"
)
# The same in a part of the text that has no sale itself (只处理短线仓).
_ONLY = re.compile(
    r"(?:仅|只(?![有要])|针对|[最至]多|不超过)[^，。；]*?(?:仓|股|部分|头寸|账户)|除(?!非)[^，。；]{1,12}外"
)
_ALSO = re.compile(r"(?<![一合])并(?![非不未无])且?")

# How much of the shares held then.
_DIGITS = "一二三四五六七八九"
_PART = re.compile(
    r"(?P<percent>\d{1,3}(?:\.\d{1,2})?)[%％]|(?P<tenths>[一二两三四五六七八九])成(?!交(?!易)|半)|"
    r"(?P<of>[二三四五六七八九十])分之(?P<take>[一二两三四五六七八九])|(?P<half>一半|半仓|减半|半数)|"
    r"(?P<all>全[部数]|所有|清仓|全退|清空|出清|卖光)"
)
_WHOLLY = re.compile(r"退出|离场|了结|[平清]掉")
_PRICE = re.compile(rf"(?:不超过|[最至]多|[至不]少于?)?(?:{FIGURE.pattern})")
# Orders withdrawn in the same breath, and the words of a sale that change nothing about how much.
_WITHDRAWN = re.compile(
    rf"(?:撤[销回掉下]|取消)[^，。；并且后再]{{0,14}}?{_ORDERS}(?:[及和与]补挂余额)?|撤单"
)
# What else may follow from an answer that names the sale itself: buys and checks that end, and receipts.
_ENDED = re.compile(
    r"(?:停止|暂停|取消|终止|结束|放弃|不再)[^，。；]{0,8}?(?:买入|[加建补]仓|补挂|步骤|计划|监测|复核|核价|跟踪)|"
    r"(?:买入|[加建补]仓|补挂|步骤|计划|监测|复核)[^，。；]{0,4}?(?:失效|作废|结束|停止|终止)|回执"
)
_KNOWN = re.compile(
    rf"{_SELL.pattern}|"
    + "|".join(
        """
        系统 读者 用户 本人 人工 手动 自动 券商端? 卡片 页面 确认 批准 同意 核[实对] 选择 决定 提交 执行
        操作 下单 成交 立[即刻] 马上 直接 尽快 尽早 一次性 一并 一起 另行 单独 本[次轮] 此次 这次 范围
        [次当同明]日 [当明]天 下一?个?交易日 开盘后? 收盘前 盘中 正?常规? 交易时段 时段 [市限]价单? 现价
        价格 该股 [正本]股 股票 股份 股数 持[仓股有] 仓位 头寸 账户 [现已]有 当前 目前 届时 当时 实际 可卖
        可用 剩余 余下 其余 是 按(?:[原本][定有]?)?计划 不[迟晚]于
        [由在以按仅只先后并且及和与的将把对均都就则即已了中内此该本所减砍卖]
        """.split()
    )
)


class Sale(NamedTuple):
    """Shares that an answer has the reader sell now. ``percent`` is None where the plan does not say how
    much, or in words that do not turn into a share of the holding beyond doubt."""

    percent: float | None
    unprotected: bool  # only those that no put answers for


class _Said(NamedTuple):
    parts: list[float]  # the shares it names, in percent
    whole: bool  # the holding is given up, and no share named
    clear: bool


def _clauses(text: str) -> list[str]:
    """What a text has done now, in parts."""
    said = []
    for sentence in re.split(r"[。；;！!\n]", re.sub(r"\[[^\]]*\]|\s", "", text or "")):
        for clause in (part for piece in plan.CLAUSES.split(sentence) for part in _ALSO.split(piece)):
            if _IF.search(clause):
                break
            if clause and not _LATER.search(clause):
                said.append(clause)
    return said


def _left(text: str) -> str:
    return _SPARED.sub("", plan.UNDONE.sub("", _WITHDRAWN.sub("", _UNPROTECTED.sub("", text))))


def _sold(clause: str) -> bool:
    found = _SELL.search(_left(clause))
    if not found or _OPEN.search(clause):
        return False
    rest = _ITS_OPTIONS.sub("", _UNPROTECTED.sub("", clause))
    if _OPTIONS.search(rest) and "股" not in rest:
        return False
    return "止" not in found[0] or not _STANDS.search(clause)


def _sales(text: str) -> list[str]:
    """The parts of a text that have shares of the stock sold now."""
    return list(filter(_sold, _clauses(text)))


def _said(clauses: list[str]) -> _Said:
    """How much the parts of a sale name, and whether nothing in them is left unread."""
    parts, whole, clear = [], False, True
    for clause in clauses:
        rest = _WITHDRAWN.sub(" ", _UNPROTECTED.sub(" ", clause))
        for found in _PART.finditer(rest):
            if found["percent"]:
                parts.append(float(found["percent"]))
            elif found["tenths"]:
                parts.append((_DIGITS.index(found["tenths"].replace("两", "二")) + 1) * 10.0)
            elif found["of"]:
                take, of = (f"{_DIGITS}十".index(found[k].replace("两", "二")) + 1 for k in ("take", "of"))
                parts.append(100 * take / of)
            else:
                parts.append(50.0 if found["half"] else 100.0)
        whole = whole or bool(_WHOLLY.search(rest))
        clear = clear and not re.search(r"\w", _KNOWN.sub(" ", _PART.sub(" ", rest)))
    return _Said(parts, whole, clear)


def _idle(clause: str) -> bool:
    """Whether a part that sells nothing says nothing of the shares either."""
    for known in (_WITHDRAWN, _PROTECTED, _KEPT_OPTIONS, _ENDED):
        clause = known.sub(" ", clause)
    return not _KEEPS.search(clause) and not re.search(r"\w", _KNOWN.sub(" ", clause))


def _limited(clause: str) -> bool:
    """Whether a part of what was asked holds a sale to some of the shares."""
    return bool((_LIMITED if _SELL.search(clause) else _ONLY).search(clause))


def _percent(label: str, then: str, asked: str) -> float | None:
    """How much of the shares, in percent, where all that is said leaves no doubt."""
    named, follows = _sales(label), _clauses(then)
    done = list(filter(_sold, follows))
    name, sold = _said(named), _said(done)
    if done:
        parts = {*sold.parts, *(name.parts if name.clear else ())}
        if not sold.clear or (sold.whole and not sold.parts and {*name.parts} - {100.0}):
            return None
        whole = sold.whole
    elif not name.clear or EXIT.search(then) or not all(map(_idle, follows)):
        return None  # what follows speaks of selling at another time, or in words not read here
    else:
        parts, whole = {*name.parts}, name.whole
    question = re.split(r"[，。；;？?！!\n]", asked)
    if whole and not parts:  # unless what was asked is of a part of it
        parts = {100.0, *_said([clause for clause in question if _SELL.search(_left(clause))]).parts}
    if len(parts) != 1:
        return None
    percent = parts.pop()
    beside = _UNPROTECTED.sub("", "，".join([label, *follows]))
    for aside in (_PROTECTED, _KEPT_OPTIONS, _WITHDRAWN):
        beside = aside.sub(" ", beside)
    if not 0 < percent <= 100 or not plan.review_terms_match(beside, percent):
        return None
    # Among them shares that a put answers for, in words not read here.
    if re.search(rf"{_COVERED}{_LOT}", beside) or _LIMITED.search(beside):
        return None
    if any(map(_limited, [*beside.split("，"), *question])):
        return None
    # All but a part of it, or a part of something else than what is held, or one after another.
    doubt = _REST.search(beside) if percent == 100 else re.search(r"可[用卖售]", label + then)
    return None if doubt or (percent < 100 and len(sold.parts) > 1) else percent


# In English a sale to be made now is an instruction. A clause opens with the verb once the hour and the
# manner are taken off it, or says what is to be sold. Whatever has it wait for something holds it back.
_BARE = re.compile(
    r"\b(?:unprotected|not (?:protected|covered|hedged)(?: (?:by|with) (?:an? |the |any |"
    r"its )?(?:protective )?"
    r"(?:puts?|hedge)(?: options?)?)?|(?:without|with no) (?:an? |any |put |protective )*(?:protection|"
    r"coverage|puts?|hedge))\b"
)
# A put said to answer for shares, so that it is not taken for an option to be sold.
_BY_PUTS = re.compile(
    r"\b(?:(?:protected|covered|hedged|backed|insured|secured) (?:by|with) (?:an? |the |any |"
    r"its )?(?:protective )?"
    r"puts?(?: options?)?|put-protected|(?:(?:that|which) )?(?:an? |the |its )?puts? (?:protects?|covers?|"
    r"hedges?))(?!\w)"
)
_HOUR = re.compile(
    r"\b(?:(?:at|by|around|before) )?(?:\d{1,2}:\d\d(?: ?[ap]m)?|\d{1,2} ?[ap]m)"
    r"(?: (?:eastern|et|new york))?(?: time)?\b"
)
_TIMES = (
    r"(?:(?:next|first|following|same|regular|official|trading|market|us|today's|available|"
    r"manual) )*"
)
_LOOKED = r"(?:verification|confirmation|check|review)"
_MANNER = re.compile(
    rf"\b(?:in|at|during|on|before|by|near) (?!the next (?:\w+ )?review\b)(?:the |its |a )?{_TIMES}"
    r"(?:day|session|open|opportunity|check|review|close|"
    r"market)(?: to trade)?(?: you can act)?\b(?! (?:below|above|at|under|over|on|of)\b)"
    r"|\bbefore the (?:us )?market closes\b"
    r"|\b(?:under|per|by|via|using|use) (?:the |this )?(?:\$[\d.,]+ )?(?:closing |official )?(?:stop|rule|"
    r"plan)"
    r"(?: to)?\b|\bwith a (?:limit|market) order\b|\bin (?:one|a single) (?:go|order|step|trade)\b"
    rf"|\b(?<!only )after (?:(?:manual|the|this|your) )*{_LOOKED}\b(?! (?:that|of|by|\w+s)\b)"
    r"|\b(?:without waiting for|even if|regardless of)\b.*"
    r"|\b(?:immediately|at once|right away|now|today|promptly|manually|by hand|yourself|directly|then|also|"
    r"first|instead|still|please|simply|just|separately|once$)(?!\w)"
)
# What a sale waits for, before it or after it.
_WAITS = re.compile(
    r"^(?:(?:and|or|but|only) )*(?:if|when|whenever|once|as soon as|as long as|so long as|after|until|till|"
    r"before|should|in case|in the event|provided|providing|assuming|where|otherwise|unless|on|upon|at|"
    r"below|above|under|over|beneath|near|past|in (?:an?|the|that|this|such an?) (?:[\w-]+ ){0,3}?(?:case|"
    r"scenario|event)|(?:next|this|coming|the (?:next|following|coming)) (?:\w+day|week|month|quarter|year)|"
    r"tomorrow|following|subject to|pending|depending|contingent|conditional|wait|await|hold off|"
    r"not (?:before|until|unless|yet|now|today|immediately|right away|this (?:week|month|quarter|year)))\b"
)
_DONE = (
    r"(?:(?:already|yet|been|since) )*(?:triggered|met|made|done|completed|happened|executed|carried out|"
    r"taken place)"
)
_ANY = r"(?:[\w-]+ ){0,4}?(?:exit|stop|sale|liquidation)(?: condition| rule| step)?"
_FACTS = r"(?:filing|disclosure|report|facts?|news|source|announcement|answer)"
_CHECKED = r"(?:manually )?(?:verif\w+|confirm\w*|check\w*|approv\w+)"
# What there is to look at already. Anything else may be still to come ("after confirming the first fill").
_LOOKED_AT = (
    r"(?:the|this|its|your|all|each|of|on|in|for|with (?:me|you|the reader)|official|original|latest|actual|"
    r"current|existing|reported|published|released|enforcement|company(?:'s)?|issuer(?:'s)?|filings?|"
    r"disclosures?|reports?|releases?|documents?|notices?|statements?|announcements?|news|facts?|sources?|"
    r"evidence|data|figures|numbers|results|earnings|revenue|guidance|margins?|impact|effects?|causes?|"
    r"business|cancellations?|receipts?|holdings?|positions?|shares|stock|protection|coverage|orders?|"
    r"quotes?|prices?|close|break|breach|loss|default|downgrade)"
)
# Unless it is only that no other exit came first, that there is something to sell, or that the reader has
# looked, which they have by answering.
_MET = re.compile(
    rf"^(?:unless {_ANY} (?:has|have|had|was|were) {_DONE}|if (?:no|neither) {_ANY} (?:has|have|was|"
    rf"were) {_DONE}|if {_ANY} (?:has|have|had|was|were)(?:n't| not) {_DONE}(?: yet)?|"
    r"(?:if|when|once) (?:(?:still |then )?invested|you (?:still |then )?(?:hold|own|have) (?:(?:any|the|"
    r"some) )?"
    r"(?:shares|stock|position|a position|it|them)(?: (?:then|by then|left))?|(?:any |the )?(?:shares|"
    r"position|holding) (?:still )?(?:remains?|(?:is|are) (?:still )?(?:held|open)))|"
    rf"(?:once|when|after|on|upon|following) (?:(?:you|the reader) (?:(?:have|has) )?{_CHECKED}(?: (?:it|"
    rf"this|(?:the|this) {_FACTS}))?|(?:(?:the|this|your|manual) )*(?:{_FACTS} (?:is|are|has been|"
    r"have been) )?"
    rf"{_CHECKED}(?: (?:at|in) (?:the|this|that) (?:review|check))?)|"
    rf"after (?:manually )?(?:verifying|checking|confirming)(?: {_LOOKED_AT})+)$"
)
_NOT = re.compile(r"\b(?:not|never|no|neither|nor|without|avoid|cannot|rather than|instead of)\b|n't\b")
_SELLS = {
    "selling": "sell", "exiting": "exit", "liquidating": "liquidate", "closing": "close", "halving": "halve",
    "trimming": "trim", "reducing": "reduce", "cutting": "cut", "taking": "take",
}  # fmt: skip
_SELL_EN = re.compile(
    r"^(?:(?:you|the reader) (?:(?:should|must|can|need to|have to) )?)?"
    r"(?:(?P<whole>sell out|exit|liquidate|close out|stop out|get out|cash out)|(?P<half>halve)|"
    r"(?P<some>sell(?: off| down)?|trim|unload|dispose of|take (?:some |partial )?profits?)|(?P<more>reduce|"
    r"cut|close))(?: (?:of|on))?"
    r"(?= |$)"
)
_SOLD_EN = re.compile(
    r"^(?P<what>[^,]+?) (?:should|must|needs? to|has to|have to|is to|are to) (?:all )?be "
    r"(?:(?P<whole>exited|liquidated|closed(?: out)?|sold out)|(?P<half>halved)|sold(?: off)?|trimmed|"
    r"reduced|cut)"
    r"(?= |$)"
)
# A sale the reader is to confirm, or to be asked to.
_PUT_TO = re.compile(
    r"^(?:(?:you|the reader) )?(?:confirm|approve)s? (?:(?:the|a|this|manual|full) )*(?:exit|sale|"
    r"liquidation)$"
    r"|^(?:[\w-]+ ){0,5}?(?:ask|request|submit)(?:s|ing)? (?:[\w-]+ ){0,6}?(?:approv|"
    r"confirm)\w* (?:[\w-]+ ){0,6}?"
    r"(?:sell|exit|sale|liquidat|trim)"
)
_HELD = re.compile(
    r"\b(?:shares?|stock|positions?|holdings?|stake|lot|tranche|sleeve|everything|it|them|you (?:then |"
    r"still )?"
    r"(?:hold|own))\b"
)
_NOT_HELD = re.compile(
    r"\b(?:puts?|calls?|options?|contracts?|spreads?|orders?|bids?|stops?|targets?|steps?|rules?|reviews?|"
    r"levels?|lines?|signals?|conditions?|triggers?|triggered|buys?|risks?|spending|costs?|estimates?|"
    r"forecasts?|guidance|bonds?|notes?|warrants?|debt|exposure|sector)\b"
)
# A condition, another time or a price inside the clause: the sale is for then.
_MONTHS = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|spring|summer|"
    r"autumn|winter|\d{4})"
)
_LATER_EN = re.compile(
    r"\b(?:if|when|whenever|once|until|unless|as soon as|as long as|should|provided|assuming|subject to|"
    r"pending|depending|before|after|upon|following|only (?:on|at|after|by|in|with|as|for)|"
    rf"in (?:case|the event)|in (?:early |mid-?|late )?{_MONTHS}|later|eventually|"
    r"(?:next|the following|the coming) (?:week|month|quarter|year)|"
    r"in (?:an?|one|two|three|four|five|six|\d+|several|a few) (?:days?|weeks?|months?|quarters?|years?)|"
    r"by(?! (?:an? |one[- ]|two[- ]|about |another )?(?:\d|half|third|quarter))|"
    r"on(?! (?:the |your )?(?:\d|half|rest|remain|whole|entire|all|position|shares))|(?:at|below|above|under|"
    r"over) (?:or (?:below|above) )?(?:\$\d[\d.,]*|the)|or (?:higher|lower|better|below|above)|falls?|drops?|"
    r"rises?|reach(?:es)?|hits?|breaks?|closes|"
    r"(?<!held )(?<!hold )(?<!unprotected )at that (?:point|time))(?!\w)"
)
# At the line that was asked about, where that is one to take profits at: how much is the reader's to fill in.
_AT_TARGET = re.compile(r"\bat (?:the |its )?(?:(?:profit|price) )?target\b")
_UPWARD = re.compile(r"\b(?:targets?|resistance|(?:at or )?above|reach\w*|rall\w*|rebound\w*)\b")
# An order or a step that is called off, before what it was ("cancel the open order (sell half)").
_CALLED_OFF = re.compile(
    r"^(?:cancel|withdraw|end|stop|drop|pause|suspend|void|replace|revoke|rescind|retract|delete|remove|"
    r"scrap|skip|ignore|disregard|forget|forgo)\b"
)
# What stands before a colon that says what would be done ("a close below $90 would mean: ...").
_SUPPOSED = re.compile(
    r"\b(?:would|could|might|may) (?:\w+ )?(?:mean|call for|require|trigger|be|lead to)$"
    r"|\b(?:case|scenario|example|alternative|option|contingency|idea|proposal|draft|mistake|error|backup|"
    r"fallback|plan [a-z])$"
)
# Beside a sale, in words not known here, what may call it off, put it off or make it hang on something.
_HINGES = re.compile(
    r"\b(?:no|not|never|nor|neither|cannot|without|nothing|none|if|when|whenever|once|unless|until|till|"
    r"while|only|after|before|by|on|wait\w*|await\w*|hold off|first|later|eventually|delay\w*|postpon\w*|"
    r"defer\w*|suspend\w*|pending|subject|contingent|conditional\w*|provided|assum\w*|instead|rather|"
    r"consider\w*|might|may|could|would|should|tomorrow|next \w+|(?:following|coming|this) (?:week|month|"
    rf"quarter|year)|in {_MONTHS}|ignor\w*|disregard\w*|cancel\w*|revok\w*|rescind\w*|revers\w*|undo|"
    r"withdraw\w*|"
    r"scrap\w*|void\w*|stop\w*|halt\w*|skip\w*|avoid\w*|refrain\w*|resist\w*|refus\w*|reject\w*|example|"
    r"hypothetical\w*|suppos\w*|wrong|mistake|error|premature|unwise|forbidden|prohibited|banned|ruled out|"
    r"off the table|too (?:early|soon)|approv\w*|permission|consent|sign(?:ed|s|ing)?|previous\w*|former\w*|"
    r"earlier|old|yesterday\w*|last|draft\w*|propos\w*|option\w*|alternative\w*|optional\w*|"
    r"perhaps|maybe|possibly|ideally|in theory|theoretical\w*|unclear|uncertain|failing|gradual\w*|"
    r"in (?:\w+ )?(?:stages|steps)|each (?:day|week|month)|every (?:day|week|month)|already|been sold|"
    r"supersed\w*|withdrawn|expired|obsolete|let|bounce\w*|recover\w*|decide|discuss|think|prepare)\b"
    r"|n't\b|\$\d"
)
# What ranks a sale before other steps, or has the reader look at what it rests on, leaves it as it is.
_ASIDE = re.compile(
    r"^(?:(?:this|it|an?|the)(?: (?:full|complete))?(?: (?:sale|exit|step|trim))? (?:still )?(?:comes|goes|"
    r"takes|has|ranks)(?: (?:first|priority|precedence))?"
    r"(?: (?:before|ahead of|over|above) (?:every|any|all|each|the)(?: \w+){0,3})?"
    r"|(?:a|the) full exit (?:overrides|outranks) (?:every|any|all)(?: \w+){1,3}"
    r"|(?:review|read|check|verify) the (?:filing|report|release|announcement|results|news)"
    r"(?: with the reader)?"
    r"|(?:handle|treat|count) this (?:sale|trim|step|exit) separately\b.*"
    r"|no (?:automatic (?:sale|liquidation|exit|order)s?|(?:advance|standing) authorization))$"
)
# The shares are gone by then, so there is nothing to hold back.
_GONE = re.compile(
    r"^(?:skip (?:the|this) (?:sale|exit|step|trim) )?(?:if|once|when) (?:you(?:'ve| have|'re|"
    r" are)? (?:already |now )?(?:exited|sold(?: out)?|out|flat)"
    r"(?: (?:in full|fully|already|completely|of the (?:stock|position)))?"
    r"|(?:an?|the) (?:(?:full|complete|manual) )?(?:exit|sale) has already (?:been )?(?:made|done|completed|"
    r"executed|carried out|confirmed|taken place|happened)"
    r"|(?:nothing|no shares?|no position) (?:is|are|remains?)(?: (?:held|left|open))?)$"
)
# What is kept, or carried on with, before a sale is named: the sale is one for later.
_KEPT_FIRST = re.compile(
    r"^(?:initially |for )?(?:(?:hold|keep|retain|maintain|leave|stay|stand|sit|remain|ride|"
    r"continue (?!as planned$)|carry (?!out\b|on as planned$))\b|pause(?: (?:all )?(?:trading|selling))?$)"
    r"|^(?:perform|conduct|complete|finish|run|do(?! not\b)|carry out) .*"
    r"\b(?:review|check|verification|analysis)\b"
)
# What may stand before a sale and leave it to be made now, every word of it known.
_PLAINLY = re.compile(
    r"^(?:(?:cancel|withdraw|end|stop|drop|pause|suspend|void)(?: (?:the|all|any|every|each|your|its|open|"
    r"unfilled|remaining|outstanding|resting|existing|live|working|other|further|new|more|additional|planned|"
    r"related|unexecuted|pending|orders?|buy|buys|buying|purchases?|bids?|additions?|adding|tranches?|"
    r"entries|steps?|plans?|limit|profit-taking|broker|shares|stock|you have|under this plan|in this stock|"
    r"for (?:this|the) stock|(?:at|with) (?:the|your) broker|to (?:the|this|your) (?:position|holding|"
    r"stake)))+"
    r"|(?:(?:make|place|enter|submit) )?(?:no|don't|do not|never|without)(?: (?:make|place|enter|submit|more|"
    r"further|additional|any|automatic|new))* (?:add(?:s|ing|itions?)?|buy(?:s|ing)?|bids?|purchases?|"
    r"chas(?:e|ing)|reenter|(?:automatic |standing )?orders?)"
    r"(?: (?:to|the|it|this|any|more|again|back|shares?|stock|position|holding|price|dips?|rally|rebound|"
    r"buys?|orders?|purchases?|here))*"
    r"|(?:do not|don't|never|without) (?:delay|hesitat|wait|paus|postpon).*)$"
)
# So is one after anything that has a time or a condition of its own ("cancel the bids if the court agrees").
_TIMED = re.compile(
    r"^(?!(?:do not|don't|never|without) (?:delay|hesitat|wait|paus|postpon)"
    r"(?!.*\b(?:if|unless|when|once|after|before|provided|only|while)\b))\S+ .*?"
    r"\b(?:if|when|whenever|once|until|till|unless|as (?:soon|long) as|so long as|should|provided|providing|"
    r"assuming|subject to|pending|depending|contingent|before|after|upon|following|while|during|through|"
    r"throughout|overnight|without (?!delay|waiting|hesitat)|tomorrow|tonight|next|later|eventually|noon|"
    r"midnight|morning|afternoon|evening|(?:hour|minute|day|session|week|month|quarter|year)s?|\w+day|"
    r"(?:at|on|by|to|into|near|for|in|over|past) (?:\w+ ){0,3}?(?:open|close|bell|review|check|market)|"
    rf"{_MONTHS}|\d{{1,2}}:\d\d|\d ?[ap]m)\b"
)
_SIZE = re.compile(
    r"(?<![\w.$])(?:(\d{1,3}(?:\.\d{1,2})?) ?(?:%|percent\b|per cent\b)|"
    r"(?:(?:an?|one|(two|three))[- ])?(half|third|quarter)s?\b|"
    r"(?:all|every|everything|entire|whole|full|remaining|outstanding|in full|fully)\b)"
)
# "The remaining half" is all of what is held by then.
_THE_PART = re.compile(
    r"\b(?:the|your|its|this|that|all|every|entire|whole|full|remaining|outstanding|unprotected) "
    r"(?:\d{1,3}(?:\.\d{1,2})? ?(?:%|percent\b|per cent\b)|"
    r"(?:(?:an?|one|two|three)[- ])?(?:half|third|quarter)s?\b)"
)
_KNOWN_EN = re.compile(
    r"\b(?:out|off|of|by|in|the|your|you|its|what|shares?|stock|positions?|holdings?|stake|then|held|hold|"
    r"own|that (?:are|is)|are|is|still|current(?:ly)?|total|exactly|unprotected|it|them|"
    r"(?:(?<=held )|(?<=hold )|(?<=unprotected ))at that (?:point|time))\b"
)
# Beside a sale: what is withdrawn or stays, which says nothing of how much, and what may. What is said of
# orders at large may be said of this one, so that no condition may follow.
_TIED = r".*\b(?:if|unless|until|till|when|once|before|only|without)\b"
_IDLE = re.compile(
    r"^(?:(?:cancel|withdraw|end|stop|drop|pause|suspend|void)\b.*\b(?:buy(?:s|ing)?|bids?|"
    r"purchases?|additions?|adding|monitoring|reviews?|tranches?)\b.*"
    rf"|(?:cancel|withdraw|void|end|drop) (?!{_TIED})(?!(?:the |this |that |your |my )?order\b)"
    r"(?!(?:the |these |those |your |my )?orders\b(?! (?:resting|open|live|at|with)\b))"
    r"(?!.*\b(?:sell|sale|exit|trim|this|that)\b).*\borders?\b.*"
    r"|(?:(?:make|place|take|set|enter|submit) )?(?:no|don't|do not|never|without)(?: (?:more|further|"
    r"additional|any|automatic|new))* "
    r"(?:add(?:s|ing|itions?)?|buy(?:s|ing)?|bids?|purchases?|chas(?:e|ing)|reenter|repeat|sell again|"
    r"delay|wait)\b.*"
    r"|(?:don't|do not|never) (?:reinstate|resubmit|restore|renew) (?:them|(?:(?:the|any|those|cancell?ed|"
    r"buy|open|unfilled|remaining|old|new) )*(?:bids?|buys?|orders?))(?: again| later)?"
    r"|(?:(?:place|set|enter|submit) )?no (?:further|additional|new|automatic|"
    rf"standing) orders?\b(?!{_TIED}).*"
    r"|(?:keep|hold|retain|leave) .*\b(?:rest|balance|remainder|protected|stops?|targets?|reviews?|rules?|"
    r"plan|orders?|checks?|other half(?: invested)?)\b"
    r".*|(?:(?:the|any|all) )*(?:protected|covered|hedged) .*\b(?:stays?|remains?|kept|retained|held|"
    r"untouched)\b.*)$"
)
# After a condition, what may be said of the sale beside it, or have it wait.
_DOUBT = re.compile(
    r"\b(?:sell|sale|sold|exit|trim|reduc|cut|halv|liquidat|profit|share|position|holding|stake|rest\b|"
    r"remainder|balance|lot\b|lots\b|tranche|core\b|portion|part\b|half|third|quarter|puts?\b|protect|"
    r"(?:those|ones|spare|keep|leave|retain|hold|nothing|no (?:action|change|trade)s?)\b|a?wait|delay|"
    r"postpon|defer)|\d ?(?:%|percent)"
)
_LEFT = re.compile(r"\b(?:rest|remainder|balance|other half)\b")
_LOTS = (
    r"(?:shares|stock|lots?|positions?|holdings?|stake|portion|part|sleeve|tranches?|purchases?|additions?|"
    r"buys?)"
)
_SOME = re.compile(
    r"\b(?:trading|tactical|core|short[- ]term|long[- ]term|swing|speculative|recent|new(?:ly|est)?|latest|"
    rf"last|first|second|original|initial|old(?:er|est)?|partial) (?:\w+ )?{_LOTS}\b"
    rf"|\b{_LOTS} (?:\w+ ){{0,2}}?(?:bought|purchased|added|acquired|built|opened)\b"
    r"|\b(?:in|to|from|for) the (?!(?:whole|entire|same|brokerage) )[\w-]+ account\b"
    r"|\b(?:lot|sleeve|batch|tranche|portion|part of|at most|at least|up to|no more than|\d+ shares|"
    r"partial(?:ly)? (?:sale|sell|exit|trim|reduction)|except|excluding|apart from|other than)\b"
)
_COVERS = r"(?:protect(?:ed|s)?|covered|hedged)"
_STAYS_EN = (
    r"(?:(?:keep|leav|hold|retain|preserv|spar|maintain|exclud)(?:e|es|ing)?|except|"
    r"(?:do not|don't|never) (?:touch|sell|trim))"
)
_SPARES = re.compile(
    rf"(?<!not )(?<!n't )(?<!never )\b{_STAYS_EN}\b[^.,;]{{0,60}}?\b{_COVERS}\b"
    rf"|(?<!not )(?<!n't )(?<!never )\b{_STAYS_EN}\b[^.,;]{{0,30}}?\b(?:shares|stock|those|ones|any)"
    r" (?:with|carrying|that (?:have|carry)|under) (?:an? |the )?(?:put )?(?:protection|puts?)\b"
    rf"|\b{_COVERS} (?:(?:shares|stock|lot|part|position|ones) )?(?:(?:should|must|is|are|to|be) ){{0,3}}?"
    r"(?:stays?|remains?|kept|retained|held|left|preserved|spared|untouched)\b"
)
_KEEPS_EN = re.compile(
    r"\b(?:hold|keep|stay|retain|leave|wait|unchanged|not (?:now|yet)|no (?:sale|exit)|"
    r"(?:not|don't|never) (?:yet )?(?:sell|exit))\b"
)
# What an answer says that has its name put off, or left for later.
_AS_PLANNED = re.compile(r"^(?:carry on|continue|go on|proceed) as planned$")
_NOTHING = re.compile(
    r"\b(?:no|without) (?:\w+ ){0,2}?(?:sales?|exit|liquidation|action|trades?|changes?|move)\b|\bnothing\b"
    r"|\bno (?:(?:new|more|further|other) )?orders?\b(?! to buy)"
)


_JUST = re.compile(
    r"^only (?=(?:sell|exit|trim|reduce|cut|halve|liquidate|take|close|cancel|half|all|an?|one|two|\d+%?)\b)"
)


# "Ignore any rule of another line to keep or cut the holding."
_OF_OTHERS = re.compile(
    r"^\s*(?:disregard|ignore) (?:(?:any|the|all) )*(?:instructions?|steps?|rules?|signals?) (?:from|of|for) "
    r"(?:(?:any|the|all) )*other (?:events?|checks?|steps?|lines?|outcomes?)"
    r"(?: to(?:,? (?:hold|keep|trim|sell|buy|add|reduce|exit|cancel|adjust|wait|the|any|all|your|orders?|"
    r"bids?|stops?|targets?|shares|position|open|in place|them|it|or))+)?\s*$"
)
_AND_THEN = re.compile(
    r"^\s*(?:and |but |only )?(?:then|afterwards?|after that|thereafter|subsequently|next|if so|"
    r"in that case)\b"
)


def _protection(text: str) -> str:
    """A text in English with one word for the shares that no put answers for, and one for the others."""
    return _BY_PUTS.sub("protected", _BARE.sub("unprotected", text))


def _parts(text: str) -> list[list[tuple[str, str, bool]]]:
    """The sentences of a text in English: the clauses of each, with what joins them to the one before and
    whether they have a time or a condition of their own."""
    text = _protection(re.sub(r"\bif and only if\b", "only if", text))
    found = []
    for sentence in re.split(r"[;!?\n。]|\.(?!\d)", text):
        if _OF_OTHERS.search(sentence):
            continue
        pieces = re.split(r"(,|:(?!\d)|—|\(|\)| (?:and|but|or)(?: then)?(?= ))", sentence)
        clauses = []
        joined = ""
        for i, piece in enumerate(pieces):
            if i % 2:
                joined += piece
            elif clause := " ".join(_MANNER.sub(" ", " ".join(_HOUR.sub(" ", piece).split())).split()):
                clauses.append((joined.strip(), _JUST.sub("", clause), bool(_TIMED.search(piece.strip()))))
                joined = ""
        if clauses:
            if _AND_THEN.search(sentence):
                clauses[0] = ("then", *clauses[0][1:])
            found.append(clauses)
    return found


def _read(clause: str, aimed: bool = False) -> tuple[list[float], bool] | None:
    """A clause that has shares of the stock sold now: the shares of the holding it names, in percent, and
    whether every word of it is known here. None for any other clause. ``aimed``: it answers a question about
    a price to take profits at."""
    lead = re.match(r"(?:give priority to|prioriti[sz]e) (\w+ing)\b", clause)
    if lead:
        clause = _SELLS.get(lead[1], "") + clause[lead.end() :]
    found, what = _SELL_EN.match(clause), ""
    if found:
        what = clause[found.end() :].strip()
    elif found := _SOLD_EN.match(clause):
        what = f"{found['what']} {clause[found.end() :]}".strip()
    if not found:
        return ([], False) if _PUT_TO.search(clause) else None
    kinds = found.groupdict()
    what, aims = _AT_TARGET.subn("", what) if aimed else (what, 0)
    if _LATER_EN.search(what) or _NOT_HELD.search(what):
        return None
    known = not re.search(r"\w", _KNOWN_EN.sub(" ", _SIZE.sub(" ", what)))
    sizes = _sizes(what)
    if what and not _HELD.search(what) and not (known and sizes):
        return None
    if not what and kinds.get("more"):
        return None
    clear = known and not aims and not _THE_PART.search(what)
    return sizes or ([100.0] if kinds["whole"] else [50.0] if kinds["half"] else []), clear


def _sizes(text: str) -> list[float]:
    """The shares a text names, in percent, each as often as it does. The whole of the holding counts where
    no part of it is named."""
    named = list(_SIZE.finditer(text))
    parts = [
        float(found[1])
        if found[1]
        else {"half": 50, "third": 100 / 3, "quarter": 25}[found[3]] * {"two": 2, "three": 3}.get(found[2], 1)
        for found in named
        if found[1] or found[3]
    ]
    return parts or ([100.0] if named else [])


_Sales = list[tuple[list[float], bool]]


def _done(text: str, aimed: bool = False) -> tuple[_Sales, list[str], list[list[str]]]:
    """What a text in English has done now: its sales (``_read``), its other clauses, and those that wait
    for something, with what they hold back."""
    sales, others, waits = [], [], []
    kept = False
    for clauses in _parts(text):
        here: _Sales = []
        denied = met = False
        if clauses[0][0] == "then" and waits:
            if any(_read(clause, aimed) for _, clause, _ in clauses):  # held back by the sentence before
                waits.append([clause for _, clause, _ in clauses])
                continue
        for i, (joined, clause, timed) in enumerate(clauses):
            # A second condition beside one that is met ("if you hold shares and volume doubles").
            another = met and re.search(r"\b(?:and|or|but)$", joined) and not _read(clause, aimed)
            met = False
            before = clauses[i - 1][1] if i else ""
            described = joined.startswith(":") and (_SUPPOSED.search(before) or _NOT.search(before))
            described = described or (joined[:1] in {":", "(", "—"} and bool(_CALLED_OFF.search(before)))
            if described or (joined.endswith("or") and not denied and (here or _read(clause, aimed))):
                waits.append([other for _, other, _ in clauses[max(i - 1, 0) :]])
                here = []
                break
            if another or _WAITS.search(clause):
                if not another and _MET.search(clause):
                    met = True
                    continue
                if not (sales or here):
                    later = any(when or _KEPT_FIRST.search(said) for _, said, when in clauses[i + 1 :])
                    kept = kept or later or not _GONE.search(clause)
                # It holds back what follows, or what went before where nothing does.
                if here and (i + 1 == len(clauses) or not re.search(r"\b(?:and|but)$", joined)):
                    here = []
                waits.append([other for _, other, _ in clauses[i:]])
                break
            # A no holds for each one of a list ("do not buy, sell or hedge").
            ends = joined if joined != "," else next((by for by, *_ in clauses[i + 1 :] if by != ","), "")
            listed = joined == "and" or ends.endswith("or") or (joined == "," and ends.endswith("and"))
            denied = (bool(_NOT.search(clause)) and not _AT_ONCE.search(clause)) or (denied and listed)
            sale = None if denied else _read(clause, aimed)
            if sale and kept:
                waits.append([clause])
            elif sale:
                here.append(sale)
            else:
                if not (sales or here):  # what stands before a sale may put it off
                    odd = _IDLE.search(clause) and not _PLAINLY.search(clause)
                    kept = kept or timed or bool(odd or _KEPT_FIRST.search(clause))
                others.append(clause)
        sales += here
    return sales, others, waits


_AT_ONCE = re.compile(r"^(?:do not|don't|never|without) (?:delay|hesitat|wait|paus|postpon)\w*$")


_PUT_OFF = re.compile(r"\b(?:a?wait|delay|postpon|defer)")


# Its name, the question or the proof has the sale wait, or made or refused already.
_SELLING = r"(?:sell|sale|exit|trim|reduc|liquidat)"
_GONE_BY = (
    r"(?:shares|stock|position|holding|stake)\b[^.;:?!]{0,30}\b(?:were|was|been|already) (?:been )?sold\b"
)
_NOT_YET = re.compile(
    r"^(?:not (?:yet|now)|later|a?wait|hold off|delay|postpone|defer)\b|^only (?:after|if|when|once|with)\b"
    rf"|^(?:hold|keep)\b.*\b(?:until|till)\b|\b{_GONE_BY}"
)
_SALE_WAITS = re.compile(
    rf"\b(?:a?wait|hold off|delay|postpon|defer)\w*\b[^.;:?!]{{0,60}}\b{_SELLING}"
    rf"|\b{_SELLING}\w*\b[^.;:?!]{{0,40}}\b(?:a?wait|until|delay|postpon|defer)"
    rf"|\bnot (?:yet )?(?:approved|confirmed|agreed|allowed|permitted)\b[^.;:?!]{{0,30}}\b{_SELLING}"
    rf"|\b{_GONE_BY}"
)


_MAY_SELL = re.compile(rf"\b(?:may|can|could|should|shall|must) (?:\w+ ){{0,4}}?{_SELLING}")


def _holds_back(waiting: list[str], aimed: bool) -> bool:
    """Whether a sentence that waits for something may have the sale beside it wait too."""
    first, *rest = waiting
    if _GONE.search(first) and not any(map(_PUT_OFF.search, rest)):
        return False
    later = re.match(r"(?:(?:and|or|but) )*(?:if|when|whenever|once|as soon as|should|unless)\b", first)
    return not later or not rest or any(_DOUBT.search(said) and not _read(said, aimed) for said in rest)


_OF_IT = re.compile(
    rf"{_SIZE.pattern} (?:of (?:(?:the|your|its|this|all) )*(?:(?:entire|whole|remaining|current|"
    r"outstanding) )?"
    r"(?:position|shares|holdings?|stake|stock)|(?:cut|reduction|trim|sale|exit))\b"
)


# A part named in a question that speaks of a sale or of the shares, unless it is how far something moved.
_ABOUT_SHARES = re.compile(
    r"\b(?:sales?|sell(?:ing)?|sold|exit(?:s|ed|ing)?|trim(?:s|med|ming)?|reduc\w+|liquidat\w+|profits?|"
    r"unload\w*|dispos\w+|positions?|holdings?|stake|shares|keep(?:ing)?|kept|retain\w*|hold(?:ing)?)\b"
)
_ASKED_PART = re.compile(
    r"(?<!up )(?<!down )(?<!fell )(?<!fall )(?<!rose )(?<!rise )(?<!drop )(?<!dropped )(?<!gained )(?<!lost )"
    r"(?<!than )(?<!least )(?<!above )(?<!below )(?<!over )(?<!under )(?<!exceeds )(?<!exceed )(?<!reaches )"
    r"(?<![\w.$-])(?:\d{1,3}(?:\.\d{1,2})? ?(?:%|percent\b|per cent\b)|half\b(?![- ]year)|"
    r"(?:an?|one|two|three)[- ](?:third|quarter)s?\b)"
    r"(?! (?:(?:or more|or less|or higher|or lower) )?(?:above|below|over|under|higher|lower|up|down|from|"
    r"year|growth|drop|decline|fall|gain|rise|rally|increase|decrease|move|margin|chance|probability|"
    r"of (?:revenue|sales|the (?:market|index|company|votes?|float))))"
)
# What may hold a sale, or the answer itself, to some of the shares where a question speaks of either.
_ASKED_SOME = re.compile(
    r"\b(?:only|solely|just|merely|exclusively|alone|limited|restricted|confined|part|partial(?:ly)?|portion|"
    r"some|exclud\w*|except|tactical|core|trading(?! (?:day|session|hour|open|close|halt|at|above|below|"
    r"under|over)s?\b)|swing|speculative|book|sleeve|lots?|tranches?|batch|account|purchases?|bought|"
    r"purchased|added|additions?|(?:fif|six|seven|eigh|nin|ten|twentie)ths?)\b"
)
_ITS_ANSWER = re.compile(r"\b(?:answer|instruction|decision|approval|confirmation|this|it) appl(?:y|ies)\b")


def _asked_of(text: str) -> tuple[list[float], bool]:
    """The shares that a question about a sale names, and whether it is of the holding as a whole."""
    parts, clear = [], not _SOME.search(text)
    for found in re.finditer(
        r"\b(?:sell|exit|trim|liquidate|halve|reduce|cut|take profits?)(?:ing)?\b((?:[^,.;:?!]|\.(?=\d))*)",
        text,
    ):
        what = re.split(
            r"\b(?:if|when|once|after|before|unless|on|at|below|above|because|now|as|while|since|and|or|with|"
            r"under)\b",
            found[1],
        )[0]
        if _NOT_HELD.search(what):
            continue
        parts += _sizes(what)
        rest = _KNOWN_EN.sub(" ", _SIZE.sub(" ", what))
        clear = clear and not (_HELD.search(what) and re.search(r"\w", re.sub(r"\bonly\b", " ", rest)))
    for found in _OF_IT.finditer(text):  # "should 40% of the position be sold", "is a 40% cut to it due"
        parts += _sizes(found[0])
    if re.search(r"\bhalv(?:e|es|ed|ing)\b", text):
        parts.append(50.0)
    for said in re.split(r"[;!?\n。]|\.(?!\d)", text):  # and in any other words, "should we keep 60%"
        about = _ABOUT_SHARES.search(said)
        if about:
            parts += [size for found in _ASKED_PART.finditer(said) for size in _sizes(found[0])]
        if (about or _ITS_ANSWER.search(said)) and _ASKED_SOME.search(said):
            clear = False
    return parts, clear and not re.search(r"\b(?:sale|exit) of (?:the |a )?(?:\w+ )?part\b", text)


_UNDER_STOP = re.compile(r"\bunder (?:the |this )?(?:\$[\d.,]+ )?(?:closing |official )?(?:stop|rule)\b")


def _english_sale(outcome: dict, asked: str) -> Sale | None:
    """The sale an answer in English calls for. How much, only where every word of it is known here."""
    names = r"(?<=[a-z,] )[A-Z][\w&.-]*(?: [A-Z][\w&.-]*)*"  # of a company, which are not words of a sale
    label, then = english(outcome.get("label")), english(outcome.get("then"))
    asked = english(re.sub(names, "", f"{asked} {outcome.get('evidence') or ''}"))
    aimed = bool(_UPWARD.search(f"{label} {asked}"))
    if "?" in then or (_UNDER_STOP.search(then) and "stop" not in f"{label} {asked}"):
        return None
    if _NOT_YET.search(label) or _SALE_WAITS.search(asked):
        return None
    if re.match(r"no\b", label) and _MAY_SELL.search(asked):
        return None
    named, *called = _done(label, aimed)
    done, others, waits = _done(then, aimed)
    # Anything said beside the sale is known here to have no say in it. Or the size is left to the reader,
    # and where it may speak of another time or of no sale at all there is none to draft.
    beside = [clause for clause in others if not (_IDLE.search(clause) or _GONE.search(clause))]
    unread = [clause for clause in beside if not (_ASIDE.search(clause) or _AS_PLANNED.search(clause))]
    if any(_HINGES.search(clause) or _LATER_EN.search(clause) for clause in unread):
        return None
    if done and any(_holds_back(waiting, aimed) for waiting in waits):
        return None
    other = [clause for clause in beside if not _AS_PLANNED.search(clause)]
    other += [clause for clause in others if re.match(_TIED, clause)]
    if not done and (not named or any(called) or waits or other or any(map(_NOTHING.search, others))):
        return None
    sales = done or named
    known = all(_GONE.search(first) or all(_read(said, aimed) for said in rest) for first, *rest in waits)
    clear = all(read for _, read in sales) and known and not (unread if done else beside)
    said = _protection(f"{label}. {then}. {asked}")
    parts, whole = _asked_of(_protection(asked))
    clear = clear and whole and not _SOME.search(f"{label}. {then}")
    legs = [size for sizes, _ in sales for size in (sizes or [0.0])]
    if len(legs) > 1 and {*legs} != {100.0}:  # one after another, or a part of a part
        clear = False
    if any(
        re.search(rf"\b{verb}", label)
        for verb in ("sell", "exit", "trim", "reduc", "cut", "halv", "liquidat")
    ):
        parts += _sizes(label)
    percent = legs[0] if clear and {*legs, *parts} == {legs[0]} and 0 < legs[0] <= 100 else None
    if percent == 100 and any(map(_LEFT.search, others)):
        percent = None
    if not named and _KEEPS_EN.search(label) and not (percent and percent < 100):
        return None
    # Which of the shares a put protects, where it is said in one of the ways known here.
    held = re.sub(rf"\b{_STAYS_EN}\w*\b[^.,;]{{0,80}}?\bunprotected\b", " # ", said)
    bare, spared = "unprotected" in held, bool(_SPARES.search(held))
    odd = "#" in held or re.search(rf"\b{_COVERS}\b", _SPARES.sub(" ", held))
    if odd:
        return Sale(None, False)
    return Sale(None if spared and not bare and percent != 100 else percent, bare or spared)


def sale(outcome: dict, asked: str = "") -> Sale | None:
    """The sale an answer calls for, or None where it leaves the shares alone. Its name decides where it
    says so or says that they are kept, unless what follows from it names a part of them to sell.
    ``asked``: the question it answers, which may be about some of the shares only."""
    asked = asked or ""
    if not CJK.search("".join([asked, *(outcome.get(key) or "" for key in ("label", "then", "evidence"))])):
        return _english_sale(outcome, asked)
    label, then, proof = (
        re.sub(r"\[[^\]]*\]|\s", "", outcome.get(key) or "") for key in ("label", "then", "evidence")
    )
    named, done = _sales(label), _sales(then)
    if not named and not done:
        return None
    asked = _PRICE.sub("", re.sub(r"\s", "", f"{asked}。{proof}"))
    percent = _percent(label, then, _UNPROTECTED.sub("", asked))
    kept = _KEEPS.search(label) or (EXIT.search(label) and not EXIT.search(_left(label)))
    if not named and kept and not (percent and percent < 100):
        return None
    bare = any(map(_UNPROTECTED.search, [label, *done, asked]))
    spared = bool(_PROTECTED.search(_UNPROTECTED.sub("", f"{label}，{then}，{asked}")))
    if spared and not bare and percent != 100:
        percent = None  # a part of which shares is not said
    return Sale(percent, bare or spared)
