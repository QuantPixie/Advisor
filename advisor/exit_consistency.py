"""Refuse literal contradictions between a new draft's terms and its executable lines.

The independent reviewer still checks wider meanings, including what an event proves. These
checks can only object, never create an exit, change its terms or authorise anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import combinations

from . import wording
from .analytics.plan import review_terms_match
from .analytics.price_words import CONDITION, ELSEWHERE
from .schemas import BULLISHNESS
from .util import cents, finite

# A price mentioned in an unrelated sentence (or as part of a citation, percentage, date or
# moving average) must not attach that sentence's conditions to this line. Keep decimal points.
_SENTENCE = re.compile(r"[。；;！？!?\n]|(?<!\d)\.|\.(?!\d)")
_NUMBER = re.compile(r"(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d.]|\s*[%％年月日天])")
_CITATION = re.compile(r"\[[^\]]*\]")
_ACTION = re.compile(
    r"退出|离场|出局|清仓|平仓|兑现|卖|减仓|减持|止[盈损]|落袋|失效|触及|上探|跌破|低于|收盘|收在|收于|站稳"
    r"|\b(?:sell|trim|exit|reduce|liquidate|stop|target|touch(?:es)?|"
    r"breaks?|falls?|drops?|clos(?:e[sd]?|ing)|take profit)\b",
    re.I,
)
_BOTH_LOTS = r"(?:底仓[和及与、](?:交易|短线)仓|(?:交易|短线)仓[和及与、]底仓)"
_SHARES = r"(?:positions?|shares?|holdings?|lots?|stakes?)"
_BOTH_EN = rf"(?:core(?: {_SHARES})? and (?:the )?trading|trading(?: {_SHARES})? and (?:the )?core) {_SHARES}"
_ALL = re.compile(
    r"(?:投资|长期|核心|长线)底?仓(?:和|及|与|、)(?:剩余)?(?:交易|短线)仓"
    r"|(?:交易|短线)仓(?:和|及|与|、)(?:剩余)?(?:投资|长期|核心|长线)底?仓"
    rf"|(?:^|(?<=[，,]))(?:不区分{_BOTH_LOTS}|{_BOTH_LOTS}(?:都|全部|一并)(?:退出|卖出|清仓|止损))(?=[，,]|$)"
    rf"|\b(?:both (?:the )?{_BOTH_EN}|{_BOTH_EN} alike)\b",
    re.I,
)
# "新增仓位" can name the denominator of an entry weight. Bind that phrase to its buy
# before taking the clauses around an exit price, when the buy itself may be out of view.
# Keep the rest of the sentence, including any separate restriction on the sale.
_LOT = r"(?:短线|短期|交易|战术|反弹|波段|事件|投机|机动|新增)(?:交易)?(?:仓位?|持仓|头寸|部分)"
_ENTRY_WEIGHT = re.compile(
    r"((?:^|[，,])[^，,卖退减清平止兑]{0,64}?(?:买入|买单|建仓|加仓)[，, ]*"
    r"(?:(?:各|每)[档批笔])?(?:分别|各)?占(?:本次|本轮)?(?:计划|拟)?)"
    + _LOT
    + r"(?=的?\s*\d+(?:\.\d+)?\s*[%％]\s*(?:[、，,/]|$))"
)
_NO_ADDITION = re.compile(r"(?:不再|暂停|停止|禁止)新增仓位(?=[，,、]|$)")
_SCOPE = re.compile(
    rf"{_LOT}"
    r"|(?:交易|短线)(?:性)?的那部分"
    r"|(?:卖出?|卖掉|退出|止损|减掉)(?:这(?:一)?批|该批|短线加的部分|分批买入的部分)"
    r"|(?:只|仅)(?:卖出?|卖掉|退出|减持|清掉)[^，,]{0,8}(?:批|买入的部分)"
    r"|(?:底仓|核心仓)(?:减去|减掉|卖出)"
    r"|(?:退出|卖出|减持|清掉)本(?:轮|次)[^，,。]{0,10}(?:持仓|仓位|头寸)"
    r"|(?:只|仅)(?:对|针对|退出|卖出|卖|减持)?(?:按|为)?本(?:次|轮|计划).{0,10}(?:部分|持仓|仓位)"
    r"|(?:不动|保留|不卖|排除|不含|不涉及|不包括|不影响).{0,8}(?:底仓|核心仓|长期仓|长线仓)"
    r"|(?:底仓|核心仓|长期仓|长线仓).{0,6}(?:不(?!再等|等|必等)|另行|单独|除外|保留)"
    r"|\b(?:trading|short[- ]term|tactical|swing|speculative|incremental|newly (?:added|bought)) "
    r"(?:shares?|lots?|positions?|portions?|sleeves?|tranches?)\b"
    r"|\b(?:sell|trim|exit|reduce) (?:only )?(?:this|that|the (?:latest|new|last|first|most recent)) "
    r"(?:lot|tranche|batch)\b"
    r"|\b(?:keep|retain|hold|preserve|exclude|excluding|except(?: for)?|leave|spare|"
    r"without (?:selling|touching)|(?:not|never|don['’]t) (?:sell|touch|trim|exit|reduce)) "
    rf"(?:the |our |my )?(?:core|long[- ]term {_SHARES})\b"
    rf"|\b(?:core|long[- ]term) {_SHARES} "
    r"(?:(?:is|are|stay|stays|remain|remains) )?(?:intact|untouched|unchanged|excluded|off limits)\b",
    re.I,
)
# The manual ticket takes a fraction of the holding, the standing ticket a fraction
# of what is available. A fraction explicitly limited to free shares needs a person.
_AVAILABLE = re.compile(
    r"(?:可(?:自由)?(?:卖出?|售|出售)|未受保护的?)(?:的)?(?:正股|持仓|股数|份额|股份|仓位)?的(?:约)?(?:\d|[一二三四五六七八九十半])"
    r"|(?:\d+[%％]|[二三四五六七八九十]分之[一二三四五六七八九])(?:的)?可(?:自由)?(?:卖出?|售|出售)(?:的)?(?:正股|持仓|股数|份额|股份|仓位)"
    r"|(?:\d+(?:\.\d+)?\s*(?:%|percent)|\b(?:half|a quarter|one[- ](?:third|half|quarter)))"
    r"\s+(?:of )?(?:the |what is )?(?:then[- ]|currently )?(?:(?:available|free|sellable|unprotected|"
    r"unencumbered)(?: shares?| holdings?| position| balance| quantity| amount| stock)"
    r"|(?:shares?|holdings?|position|quantity|number of shares) (?:that (?:is|are) |then )?(?:available|free|"
    r"unprotected)|available to sell)\b"
    r"|\b(?:available|free|sellable|unprotected) (?:shares|"
    r"holdings?|position) as (?:the )?(?:base|denominator)\b",
    re.I,
)
# Advance approval is compatible with a standing instruction. Remove just the
# waiver, so a second, affirmative instruction in the same sentence still counts.
_REVIEW = (
    r"(?:manual|human|reader|user)(?:['’]s)? (?:review|approval|confirmation|verification|decision|"
    r"sign[- ]?off|execution|intervention)|confirmation by (?:the )?(?:reader|user)"
)
_ASKED = (
    r"(?:reader|user) (?:(?:must|should|has to|needs to|to) )?"
    r"(?:confirms?|approves?|decides?|verif(?:y|ies)|signs? off)"
)
_BY_HAND = (
    r"manually (?:confirm|approve|verify|review|sell|execute)|"
    r"(?:confirm|verify|review|sell|execute) manually"
)
_WAIVED = re.compile(
    r"\b(?:no|without|not (?:need|require)|doesn['’]t (?:need|require)|no need for) "
    rf"(?:(?:a|any|separate|additional|further|to) ){{0,3}}(?:{_REVIEW}|{_BY_HAND})\b"
    rf"|\b(?:{_REVIEW}) (?:is )?not (?:necessary|required|needed)\b"
    rf"|\b{_ASKED} (?:in advance|beforehand|later)\b",
    re.I,
)
_MANUAL = re.compile(
    r"(?<!无)(?<!不)(?:仅|只|必须|需|须|应|由|请|等)(?:能|可|先|要|经|待|做|再|由|读者){0,3}"
    r"(?:人工|手动)(?:确认|复核|判断|操作|处理|卖出|执行)"
    r"|(?<!无需)(?<!不必)(?<!无需再)(?:手动|人工)确认(?:卖|退出|减仓|全部退出)"
    r"|(?<!无需)(?<!不必)(?:人工|手动)(?:核实|复核|确认)(?:后|才|再)[^。；，,]{0,8}(?:卖|退|减|兑现)"
    r"|(?:仅限|只限|只触发|仅触发)(?:手动|人工)|(?<!并非)不预授权|留给读者到价确认"
    r"|(?:只|仅)(?:作|做|供|触发)?(?:提醒|复核|预警|重新评估)|(?:禁止|不可|不得|不要|不能)(?:自动卖出|自动执行|预授权)"
    r"|\b(?:manual(?:ly)? only|(?:alert|notify|review|watch|monitor|remind)[- ]only|"
    r"only (?:an? )?(?:alert|reminder|review)|(?:do not|don['’]t|never|cannot) "
    r"(?:automate|pre[- ]?authori[sz]e|automatically (?:sell|exit|execute|trade)|"
    r"(?:sell|exit|execute|trade) automatically)|"
    r"no (?:automatic (?:sale|execution|trading)|pre[- ]?authori[sz]ation)|"
    r"not an automatic (?:sale|sell|exit|stop|order|execution)|"
    r"ask (?:the )?(?:reader|user) (?:whether|if|first|before)|"
    rf"{_ASKED}|{_BY_HAND}|{_REVIEW})\b",
    re.I,
)
# "The position is closed below 95" sells at 95. It is the price that closes, ends or settles there.
_ENDS = (
    r"close|closes|closing|(?<!\bis )(?<!\bare )(?<!\bbe )(?<!\bbeen )(?<!\bwas )closed|"
    r"finish(?:es|ed)?(?: the (?:day|session))?|(?:ends?|ended) the (?:day|session)|settle[sd]?"
)
_REVERSE = re.compile(
    r"(?<!昨)(?<!昨日)(?<!前)(?:收盘|收市|尾盘)[^，,#]{0,9}?(?<!不)(?:低于|跌破|跌回|回落至|回到其下|回到下方|"
    r"未能?站稳|没能?站稳|未守住|失守|其下|下方|以下|[<≤])(?!\s*#)"
    r"|收(?:在|回|于).{0,12}?(?:下方|以下|其下)|(?:收盘|收市)站稳.{0,5}不卖"
    rf"|\b(?:{_ENDS})(?: price)?(?: back)? (?:below|under|beneath|lower than)\b"
    r"|\b(?:fail(?:s|ed|ing)? to|cannot|can['’]t|does(?: not|n['’]t)) (?:hold|stay)(?: above| over)?"
    r"(?: (?:it|there|(?:the|that|this) (?:level|line|price|target)|"
    r"(?:USD\s*|\$\s*)?[@#](?:\s*(?:USD|dollars?))?))? "
    r"(?:at|on|into|by) (?:the )?close\b|\bloses? (?:it|the level) at (?:the )?close\b",
    re.I,
)
_CLOSE = re.compile(
    r"(?<!昨)(?<!昨日)(?<!前)收盘价?\s*(?:确认|有效|跌破|低于|高于|站上|站稳|突破|[<>≤≥])|等收盘|以收盘价?为准"
    rf"|\b(?:{_ENDS})(?: price)?(?: (?:is|back|strictly))?"
    r"(?: (?:at or )?(?:below|above|under|over|beneath|lower than|higher than)\b|\s*[<>≤≥])"
    r"|\b(?:at|by|on|wait for|confirmed (?:at|by)) (?:the )?(?:official |daily |session )?close\b"
    r"|\b(?:closing (?:price|basis|stop|confirmation)|close[- ]based|close[- ]only|end[- ]of[- ]day stop)\b"
    r"|\b(?:daily|official) close confirms?\b",
    re.I,
)
_LEVEL = r"(?:\b(?:below|under|above|over|beneath|touch(?:es)?|hits?|reaches?|breaks?)\s+|[<>≤≥]=?\s*)"
_AT = r"(?:USD\s*|\$\s*)?@(?:\s*(?:USD|dollars?))?"
_JOINT = re.compile(
    r"\b(?:both|all)(?: (?:of )?(?:the |these )?(?:conditions?|events?|outcomes?|triggers?|criteria))? "
    r"(?:must|need to|have to|are|occur|hold|apply|happen|trigger|confirmed)\b"
    r"|\b(?:only (?:if|when|after) both|requires? both|"
    r"(?:occur|hold|apply|happen|met|true) (?:simultaneously|at the same time))\b",
    re.I,
)
# @ is the very price of this step. Look on *both* sides of it, but never join an alternative
# ("breaks the stop OR earnings and margins weaken") to a price that can stand on its own.
_JOIN = re.compile(
    r"(?<!不)(?:跌破|低于|触及|失守|下破|跌至|高于|突破|站上|站稳|收在|收于|[<>≤≥]=?)\s*约?\s*\$?\s*"
    r"@(?:\s*(?:美元|元|美金|以下|下方|时|后|以上|上方))*(?:[（(][^()（）]{1,40}[）)])?[，,、 ]*"
    r"(?:并且|且|同时(?!卖|撤|取消|退出|止损|减仓|清仓|平仓|离场)|还(?:要|需|须)|并(?:需|要|伴随|出现|满足|叠加)|叠加|伴随|加上|再加上|外还)"
    r"|(?:并且|且|同时|叠加|并伴随)[，, ]*(?:[a-z]{1,6}|股价|价格)?\s*(?:当日|当天)?"
    r"(?:收盘价?|收市)?\s*(?:有效)?(?:跌破|低于|触及|失守|下破|跌至|高于|突破|站上|站稳|[<>≤≥]=?)\s*约?\s*\$?\s*@"
    r"|(?:周线收盘|周收盘|放量)(?:有效)?(?:跌破|突破|低于|高于)\s*约?\s*\$?\s*@"
    r"|(?<!不)(?:跌破|低于|失守|触及)(?:该价|该线|止损[位线]?|失效位|这条线|这里)"
    r"[，, ]*(?:并且|且|同时|还需|伴随)"
    rf"|(?:{_LEVEL}{_AT}|\b(?:below|under|breaks?) (?:the )?(?:stop(?:[- ]loss)?|level|line))"
    rf"\s*[,，]?\s*(?:and (?:then )?{CONDITION}|if (?={ELSEWHERE}){CONDITION}|"
    r"(?:but |and )?only (?:if|when|after|once (?:the|it|there|management|earnings|results))|"
    r"provided(?: that)?|subject to|unless|on (?:high|heavy) volume)\b"
    r"|\b(?:and|provided that) (?:(?:the )?(?:it|stock|share price|price) (?:is )?"
    r"(?:(?:closes?|falls?|drops?|trades?) )?|(?:closes?|falls?|drops?|trades?) )"
    rf"{_LEVEL}{_AT}"
    rf"|\b(?:weekly close|weekly closing price|high[- ]volume break)\s+{_LEVEL}{_AT}",
    re.I,
)
_MULTI = re.compile(
    r"连续(?:\d+|[二两三四五六七八九十]+)(?:个)?(?:交易)?(?:日|天).{0,8}"
    r"(?:收盘|收在|收于|站稳|跌破)[^，,]{0,8}@"
    r"|(?:\b(?:two|three|four|five|\d+)|[#@]) (?:consecutive )?(?:daily |weekly )?closes\b"
    rf"|\bclos(?:e[sd]?|ing) {_LEVEL}{_AT} (?:for |on )?(?:two|three|four|five|\d+|[#@]) "
    r"(?:consecutive )?(?:trading )?(?:sessions?|days?|times?)\b",
    re.I,
)
# A multi-day confirmation can qualify an upgrade or keeping the remainder, at the same
# price where the writer also advises taking profits. It is not a prerequisite for that sale.
_OTHER_ACTION = re.compile(
    r"^[^卖减退兑止]{0,14}?(?:考虑建仓|重新评估买|重新评估.{0,6}观望|转向买入|撤销观望|保留剩余|继续持有)"
)


# A limit can fill below the lower bound of a mandatory buying window. An indicative
# range for a ladder of ordinary limits, by itself, is not such a restriction.
_BUY_WINDOW = re.compile(
    r"(?:回落至?|回到|跌至|进入|仅在|只在|须在|处于|等到?)\s*\$?#\s*(?:美元|元)?\s*(?:至|到|[-–—~～])\s*\$?@"
    r"[^。；]{0,16}(?:确认|时买|才买|再买|才建仓|再建仓|才加仓|再加仓)"
    r"|\b(?:(?:buy|enter|add|purchase) only|only (?:buy|enter|add|purchase)|only|must (?:buy|enter)) "
    r"(?:(?:if|when|while) (?:the )?(?:stock|price|it) (?:trades?|is|falls?|returns?) )?"
    r"(?:(?:in|within|inside) (?:the )?(?:range )?(?:of )?|between |from )"
    r"(?:USD\s*|\$\s*)?#(?:\s*(?:USD|dollars?))?\s*(?:[-–—]|to|and|through)\s*(?:USD\s*|\$\s*)?@",
    re.I,
)


def _terms(text: str, price: float, *, own: bool = False, live_stop: bool = False) -> Iterator[str]:
    def mark(match: re.Match) -> str:
        return "@" if cents(float(match[0].replace(",", ""))) == price else "#"

    for sentence in _SENTENCE.split(_CITATION.sub("", text)):
        # A summary often lists a close stop and a target in the same sentence. Keep
        # "touch X, then close below it" together but separate "close below Y, sell at X".
        sentence = _ENTRY_WEIGHT.sub(r"\1仓位", sentence)
        marked = _NUMBER.sub(mark, _NO_ADDITION.sub("", sentence))
        if not own and not _ACTION.search(marked):
            continue
        if live_stop and "#" not in marked and "@" not in marked and _JOIN.search(marked):
            yield marked
            continue
        if "#" not in marked or (own and "@" not in marked):
            if own or "@" in marked:
                yield marked
            continue
        # A second condition can itself have a numerical threshold (e.g. volume).
        # Keep the conjunction in that case, without attaching an unrelated price line.
        if "@" in marked and _JOIN.search(marked):
            yield marked
            continue
        # A standalone "不再新增仓位" must not hide the following "只卖最后一批".
        parts = [part for part in re.split("[，,]", marked) if part.strip()]
        for i, part in enumerate(parts):
            if "@" in part:
                before = parts[i - 1] if i and "#" not in parts[i - 1] else ""
                after = parts[i + 1] if i + 1 < len(parts) and "#" not in parts[i + 1] else ""
                yield "，".join((before, part, after))


# One correction cycle only. A writer cannot fix an unsupported price line simply by deleting
# the limitation from its prose on the next pass. A fresh analysis starts from scratch.
Restrictions = dict[tuple[str, float, tuple[str, ...]], set[str]]


def invalidation_conflict(action: dict, restrictions: Restrictions) -> bool:
    """A positive invalidation price can recreate a live stop even after its exit is removed."""
    value = action.get("invalidation_price")
    if value is None:
        return False
    price = cents(finite(value) or 0)
    limits = restrictions.get(("stop", price, ()), set())
    return price <= 0 or bool(limits & {"scope", "manual", "partial", "condition"})


def exit_problems(
    judgment: dict, raw: dict, plan: dict, *, restrictions: Restrictions | None = None
) -> list[str]:
    """Check the lines that survived normalisation, including a stop supplied by invalidation_price."""
    if restrictions is None:
        restrictions = {}
    action = judgment.get("action") or {}
    texts = {
        "if_wrong.exit_condition": (judgment.get("if_wrong") or {}).get("exit_condition"),
        "action.holders": action.get("holders"),
        "summary": judgment.get("summary"),
        "plan.summary": raw.get("summary"),
    }
    later = plan.get("later") or {}
    issues = []
    # Compare the writer's own stance: a guardrail can separately withhold buys.
    if BULLISHNESS.get(judgment.get("stance"), 1) <= 0 and any(
        not entry.get("after") for entry in raw.get("entries") or []
    ):
        issues.append(wording.say("当前立场不会保留立即生效的买单。请移除并统一正文，或写明等待的事件结果。"))
    # An event sale ignores price, and a zero percentage would become a full sale. Invalid
    # stops can disappear and leave an unconditional fallback from invalidation_price.
    exits = raw.get("exits") or []
    checks = [r for r in exits if r["kind"] in ("review_up", "review_down")]
    levels = [cents(finite(r.get("price")) or 0) for r in checks]
    if len(set(levels)) != len(levels) or len(checks) != len(plan.get("price_checks", [])):
        issues.append(
            wording.say("复核价位重复、超出六档或条件无效。每个价位只写一条，并保留有效的事件条件。")
        )
    if levels and cents(finite(action.get("invalidation_price")) or 0) in levels:
        issues.append(wording.say("只供核对的价位不能同时写进 invalidation_price。"))
    for i, step in enumerate(exits):
        kind = step["kind"]
        price = cents(finite(step.get("price")) or 0)
        if kind in ("review_up", "review_down"):
            pct = finite(step.get("sell_pct"))
            if pct:
                terms = list(_terms(step.get("why") or "", price, own=True))
                terms.extend(s for text in texts.values() if text for s in _terms(text, price))
                if (
                    kind != "review_up"
                    or step.get("basis") != "touch"
                    or not review_terms_match(step.get("why") or "", int(pct))
                    or any(_AVAILABLE.search(s) or _REVERSE.search(s) or _CLOSE.search(s) for s in terms)
                    or (not step.get("after") and any(_JOIN.search(s) for s in terms))
                    or (pct == 100 and any(not review_terms_match(s, 100) for s in terms))
                ):
                    issues.append(
                        wording.say(
                            "{line} 只有 review_up 盘中触及并按届时全部持仓减持才可填分仓比例。"
                            "其他分母、收盘或另有条件时填 0，保留核对要求。",
                            line=f"exits[{i}]",
                        )
                    )
            continue
        if price in levels:
            issues.append(wording.say("{line} 复核价位不能同时写成自动执行的价格线。", line=f"exits[{i}]"))
        if kind == "sell" and (step.get("price") is not None or not step.get("after")):
            issues.append(wording.say("{line} 事件卖出需指定 after，不能用价格限制。", line=f"exits[{i}]"))
        if kind in ("stop", "target") and price <= 0:
            issues.append(wording.say("{line} 缺少有效的正数价位。", line=f"exits[{i}] {kind}"))
        if not 0 < (finite(step.get("sell_pct", 100)) or 0) <= 100:
            issues.append(wording.say("{line} 卖出比例必须大于零且不能超过 100%。", line=f"exits[{i}]"))
    actions = {
        f"{event['id']}.{outcome['key']}": outcome["then"]
        for event in plan.get("checkpoints", [])
        for outcome in event["outcomes"]
    }
    for entry in (*plan.get("entries", []), *later.get("entries", [])):
        price = entry["price"]
        if price is None:
            continue
        limits = restrictions.setdefault(("buy", price, ()), set())
        sources = [
            entry["why"],
            action.get("non_holders") or "",
            action.get("holders") or "",
            raw.get("summary") or "",
            *(actions.get(ref, "") for ref in entry.get("after", [])),
        ]
        if any(_BUY_WINDOW.search(s) for text in sources for s in _terms(text, price, own=True)):
            limits.add("window")
        if "window" in limits:
            issues.append(
                wording.say(
                    "{step} 限价买入在低于区间下限时仍可成交。保留原区间由系统核价，删除该买入步骤。",
                    step=entry["id"],
                )
            )
    sales = later.get("sells", [])
    for first, second in combinations(sales, 2):
        if first["sell_pct"] != 100 or second["sell_pct"] != 100:
            continue
        first_triggers = set(first["after"]).intersection(second.get("until", []))
        second_triggers = set(second["after"]).intersection(first.get("until", []))
        if any(a.split(".")[0] != b.split(".")[0] for a in first_triggers for b in second_triggers):
            issues.append(
                wording.say(
                    "{first}、{second} 两个全退条件可以同时成立，互相撤销会漏卖。"
                    "若任一即可全退，请合并为一条 sell，after 列出两个结果，去掉相互撤销。",
                    first=first["id"],
                    second=second["id"],
                )
            )
    for sale in sales:
        # Each outcome alone can trigger the sale. A rewrite cannot erase a limitation
        # just by changing the reason or splitting a list of alternative outcomes.
        blocked = False
        for ref in sale["after"]:
            limits = restrictions.setdefault(("sell", 0, (ref,)), set())
            for text in (sale["why"], actions.get(ref, "")):
                if _SCOPE.search(_ALL.sub("", text)) or _MANUAL.search(_WAIVED.sub(" ", text)):
                    limits.add("manual")
                if sale["sell_pct"] < 100 and _AVAILABLE.search(text):
                    limits.add("available")
            if limits:
                blocked = True
        if blocked:
            issues.append(
                wording.say(
                    "{step} 事件卖出无法区分子仓、按可卖量限定比例或代替人工确认，"
                    "请保留分仓限制，让系统先核对，再由读者批准，不设直接卖出步骤。",
                    step=sale["id"],
                )
            )
    stops = [s for s in (plan.get("stop"), *later.get("stops", [])) if s]
    targets = [*plan.get("targets", []), *later.get("targets", [])]
    invalidation = action.get("invalidation_price")
    if invalidation is not None and cents(finite(invalidation) or 0) <= 0:
        issues.append(wording.say("invalidation_price 必须为有效正数，不设失效价时填 null。"))
    for kind, rows in (("stop", stops), ("target", targets)):
        sources = texts | {"action.non_holders": action.get("non_holders")} if kind == "stop" else texts
        for row in rows:
            price = row["price"]
            after = tuple(sorted(row.get("after") or ()))
            limits = restrictions.setdefault((kind, price, after), set())
            if after:
                limits.update(restrictions.get((kind, price, ()), ()))
            scope_source = None
            terms = [("plan.exits.why", s) for s in _terms(row["why"], price, own=True)]
            terms.extend(
                (name, s)
                for name, text in sources.items()
                if text
                for s in _terms(text, price, live_stop=row is plan.get("stop"))
            )
            for field, sentence in terms:
                if _SCOPE.search(_ALL.sub("", sentence)):
                    limits.add("scope")
                    scope_source = scope_source or field
                if kind == "target" and row["sell_pct"] < 100 and _AVAILABLE.search(sentence):
                    limits.add("available")
                if _MANUAL.search(_WAIVED.sub(" ", sentence)):
                    limits.add("manual")
                if kind == "target" and _REVERSE.search(sentence):
                    limits.add("reverse")
                if _CLOSE.search(sentence):
                    limits.add("close")
                if len(after) > 1 and (
                    (sentence.count("且") >= 2 and "才" in sentence) or _JOINT.search(sentence)
                ):
                    limits.add("joint")
                if _JOIN.search(sentence) or any(
                    not _OTHER_ACTION.match(sentence[m.end() :]) for m in _MULTI.finditer(sentence)
                ):
                    limits.add("condition")

            line = f"{row['id']} {kind} {price:g}"
            if "joint" in limits:
                issues.append(
                    wording.say(
                        "{line} after 列表任一结果即可启用，同时成立的条件须合成一个判据。", line=line
                    )
                )
            if "reverse" in limits:
                issues.append(
                    wording.say(
                        "{line} 止盈按达到或高于目标价触发，不能表达冲高后收盘回落。"
                        "改用完整事件或只核对的复核线。",
                        line=line,
                    )
                )
            elif "close" in limits and row["basis"] != "close":
                issues.append(wording.say("{line} 要求收盘确认，不能按盘中触及执行。", line=line))
            if "manual" in limits:
                issues.append(
                    wording.say("{line} 应先由系统核对再请读者批准，不能写成可执行的价格线。", line=line)
                )
            if "scope" in limits:
                issues.append(
                    wording.say(
                        "{line} 不能区分短线仓与底仓。请移除这条价格线，保留 {field} 里的分仓限制，"
                        "改成 review_up 或 review_down 让系统到价核对后请读者批准。",
                        line=line,
                        field=scope_source,
                    )
                    if scope_source
                    else wording.say(
                        "{line} 不能区分短线仓与底仓。请移除这条价格线，保留前一稿里的分仓限制，"
                        "改成 review_up 或 review_down 让系统到价核对后请读者批准。",
                        line=line,
                    )
                )
            if "available" in limits:
                issues.append(
                    wording.say(
                        "{line} 手动拟单按持仓计算比例，不能只按可卖量计算。保留原限制并用复核线核量。",
                        line=line,
                    )
                )
            if kind == "stop":
                proposed = [
                    item
                    for item in exits
                    if item["kind"] == kind
                    and cents(finite(item.get("price")) or 0) == price
                    and (not after or item.get("after"))
                ]
                if any(0 < (finite(item.get("sell_pct", 100)) or 0) < 100 for item in proposed):
                    limits.add("partial")
                if "partial" in limits:
                    issues.append(
                        wording.say("{line} 止损不能只卖部分持仓，请改为 review_down 到价核对。", line=line)
                    )
                if proposed and all(item.get("after") for item in proposed):
                    limits.add("condition")
            if "condition" in limits and not row.get("after"):
                issues.append(
                    wording.say(
                        "{line} 还需满足附加条件，单独到价不能执行。请用完整事件及 after 或只核对的复核线，"
                        "勿用 invalidation_price 自动补出无条件止损。",
                        line=line,
                    )
                )
    # Even a replacement stop at another price must not hide a rejected fallback in the judgment.
    if (
        invalidation_conflict(action, restrictions)
        and (price := cents(finite(invalidation) or 0)) > 0
        and (plan.get("stop") or {}).get("price") != price
    ):
        issues.append(
            wording.say(
                "action.invalidation_price 仍保留了不能独立止损的价位 {price}，请填 null。",
                price=f"{price:g}",
            )
        )
    return issues
