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


def _english_sale(outcome: dict, asked: str) -> Sale | None:
    """Only a complete affirmative instruction. Unread qualifiers never supply a size."""
    label, then, proof = (
        " ".join((outcome.get(key) or "").split()).lower().rstrip(".")
        for key in ("label", "then", "evidence")
    )
    if not re.fullmatch(
        r"(?:yes|confirm(?:ed)?|approve(?:d)?|sell|exit|trim|reduce|confirm (?:sale|exit))?", label
    ):
        return None
    if not re.fullmatch(r"(?:(?:the )?reader (?:confirms|approves)(?: (?:the )?(?:sale|exit))?)?", proof):
        return None
    sold = re.fullmatch(
        r"(?:sell|trim|reduce|exit|liquidate) (?:by )?"
        r"(?:(all|half|\d{1,3}(?:\.\d{1,2})?\s*(?:%|percent))(?: of)? |the (entire) )"
        r"(?:the )?(unprotected )?(?:shares|position|holding)(?: now| immediately)?",
        then,
    )
    if not sold:
        if re.fullmatch(
            r"(?:sell|exit|trim|reduce) (?:only )?(?:the )?(?:trading|tactical) (?:lot|shares|position)", then
        ):
            return Sale(None, False)
        return None
    portion = sold[1] or sold[2]
    number = re.match(r"\d+(?:\.\d+)?", portion)
    pct = float(number[0]) if number else 50.0 if portion == "half" else 100.0
    # A separate question can restrict the shares too. Leave the amount blank if it is not empty.
    return Sale(pct if not asked.strip() and 0 < pct <= 100 else None, bool(sold[3]))


def sale(outcome: dict, asked: str = "") -> Sale | None:
    """The sale an answer calls for, or None where it leaves the shares alone. Its name decides where it
    says so or says that they are kept, unless what follows from it names a part of them to sell.
    ``asked``: the question it answers, which may be about some of the shares only."""
    if (
        re.search(r"\b(?:sell|exit|trim|reduce|liquidate)\b", outcome.get("then") or "", re.I)
        and not CJK.search(asked)
        and not any(CJK.search(outcome.get(key) or "") for key in ("label", "then", "evidence"))
    ):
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
