"""Keep directions for a hypothetical holder without stating that a hedge exists.

Account-dependent terms are removed. Public price targets, checkpoints
and the terms of proposed trades are separate public fields. No words from
a rejected clause (including times, prices or account figures) are inserted.
"""

from __future__ import annotations

import re
from itertools import product

# Only a complete prospective instruction can expose a *proposed* price or
# fraction. Never reuse a quantity, fill level, limit on the reader's funds,
# personal entry preference, past date or private source reference.
LEVEL = r"([1-9]\d{0,5}(?:\.\d{1,4})?)"
PERCENT = r"((?:[1-9]\d?(?:\.\d+)?|100)%)"
_LOOK = r"(经看板核对后|(?:人工)?(?:复核|确认|核对)后)?(手动)?"
ON_TOUCH = r"首次触及" + LEVEL + "美元" + _LOOK + "卖出届时持仓的" + PERCENT
AFTER_FIRST = r"(?:第一档)?成交后再首次触及" + LEVEL + "美元" + _LOOK + "卖出剩余持仓的" + PERCENT
LATER = r"随后首次触及" + LEVEL + "美元" + _LOOK + "卖出剩余持仓的" + PERCENT
PROPOSALS = (
    (ON_TOUCH, r"首次触及\1美元时，\2\3卖出届时所持股份的\4"),
    (AFTER_FIRST, r"若首档卖出成交，此后首次触及\1美元时\2\3卖出余股的\4"),
    (LATER, r"此后首次触及\1美元时，\2\3卖出余股的\4"),
    (
        r"(反弹)?首次触及" + LEVEL + "美元、第一档成交后再首次触及" + LEVEL + "美元",
        r"\1首次触及\2美元、首档卖出成交后再首次触及\3美元时",
    ),
    (r"(分别)?复核后(手动)?卖出届时持仓的" + PERCENT, r"\1复核后\2卖出届时所持股份的\3"),
    (
        r"分别复核后(手动)?卖出届时持仓的" + PERCENT + "、" + PERCENT,
        r"分别复核后\1卖出届时所持股份的\2、\3",
    ),
    (
        r"盘中触及" + LEVEL + r"(?:美元)?、" + LEVEL + r"美元时?(?:分别|各)卖出届时持仓的" + PERCENT,
        r"盘中触及\1、\2美元时，各卖出届时所持股份的\3",
    ),
    (
        r"(?:没有持仓|未持有)的读者可在" + LEVEL + r"美元及以下开始买正股",
        r"未持有者可在\1美元或以下开始买入股票",
    ),
    (r"先建计划仓位的" + PERCENT, r"先买入计划数量的\1"),
    (r"各占计划仓位" + PERCENT, r"各占计划数量的\1"),
    (
        r"才人工确认" + LEVEL + r"和" + LEVEL + r"美元两档正股限价买单",
        r"满足条件后才人工确认\1和\2美元两档股票限价买单",
    ),
    (
        r"才人工确认" + LEVEL + r"和" + LEVEL + r"美元各买计划仓位的" + PERCENT,
        r"满足条件后才人工确认在\1和\2美元各买入计划数量的\3",
    ),
    (
        r"本次待买仓位(?:全部|的100%)用正股在" + LEVEL + r"美元限价买入",
        r"计划买入的部分全部用股票，在\1美元限价买入",
    ),
    (r"就退出全部持仓并撤销剩余买单", "则全部退出并撤销尚未成交的买单"),
    (r"以公司实际发布为准", "以公司实际发布为准"),
    (r"(?:均|所有卖出均)?不预授权(?:卖出)?", "卖出须逐笔确认"),
    (r"才重新评估读者偏好的" + LEVEL + r"至" + LEVEL + r"美元分批买入区间", "才重新评估分批买入的价位"),
    (r"届时按最新风险预算确定是否建仓", "届时按最新风险预算判断是否建仓"),
    (r"已有[一两二三四五六七八九十]+批继续持有", "若持有，可继续持有"),
)
COMPILED = [(re.compile(pattern), replacement) for pattern, replacement in PROPOSALS]
REFS = re.compile(
    r"(?:\[(?:n\d+|r\d+|d:(?:market|options|fundamentals|valuation|earnings|filings|holdability|signals|background))\])+$"
)


def proposal(part: str) -> str | None:
    text = part.strip()
    m = REFS.search(text)
    suffix = m[0] if m else ""
    for expression, replacement in COMPILED:
        if match := expression.fullmatch(text.removesuffix(suffix)):
            return match.expand(replacement) + suffix
    return None


# A wording may leave out when a step is due and point to the plan for it. It never names another time.
AT = "在计划指定的时点"
_TIMES = tuple(
    (re.compile(said), re.compile(meant))
    for said, meant in (
        (r"到期日?之?前", r"到期日?之?前"),
        (r"(?<!临近)到期时(?!间)|到期日(?!之?前)", r"到期(?:时|日|检查|处理)|在到期"),
        (r"次日|下一?个?交易(?:日|时段)", r"次日|第二天|下一?个?交易|明[天早日]"),
        (r"当[天日]|同一天", r"当[天日晚]|今[天日晚]|同一天|现在"),
        (r"首个|第一个", r"首个|第一个"),
        (r"开盘", r"开盘"),
        (r"收盘前", r"收盘前"),
        (r"盘后", r"盘后|收盘后"),
        (r"盘中", r"盘中|中途|期间|到期前"),
        (r"(?<!不)立即", r"立即|立刻|马上"),
        (r"(?<!触)及时", r"及时"),
        (r"首次|首档", r"首次|第一次|首档|第一档"),
        (r"每次", r"每次"),
    )
)
_CLOCK = re.compile(r"[0-9]{1,2}[:：][0-9]{2}")


def timely(source: str, copy: str | None) -> str | None:
    """The wording for a text, unless it gives a time that the text does not."""
    if not copy or not set(_CLOCK.findall(copy)) <= set(_CLOCK.findall(source)):
        return None
    known = all(meant.search(source) for said, meant in _TIMES if said.search(copy))
    return copy if known else None


def option_instructions(original: str) -> str | None:
    """Recover conditional instructions lost when a premise carries private details."""
    if not re.search(r"看跌|交股|行权|到期期权|交割|交收", original):
        return None
    actions: list[str] = []
    auto = re.search(r"自动行权", original) and re.search(r"交出|交股|交割", original)
    paired = re.search(r"成对|配对|整组|两腿|余股与|交割、保证金", original)
    compare = re.search(r"股价低于|看股价|股价在|股价不高于|股价≤", original)
    # On which side of the strike the plan does what. The day it looks is close to the expiry and stays out.
    below = "不高于" if re.search("不高于|≤", original) else "低于"
    above = "不低于" if re.search(r"在[0-9.]+(?:美元)?以上就", original) else "高于"
    is_above = re.search(r"(?<!不)高于|以上|[>＞]", original)
    if re.search(r"不加仓|不要加仓", original):
        actions.append("不加仓" + ("，也不减仓" if "不减仓" in original else ""))
    if paired and re.search(r"时限|截止|保证金及指令", original):
        margin = "、保证金要求" if "保证金" in original else "要求"
        actions.append(f"若持有相关期权，先向券商核实交割{margin}和指令截止时间")
        first = re.search(r"开盘将[^，。；]{1,24}成对退出", original)
        if first:
            actions.append("在计划指定交易日开盘时，先将一部分股票和看跌期权成对退出")
        if "不高于" in original or "≤" in original or "整组退出" in original:
            rest = "余下的" if first else ""
            actions.append(f"{AT}，若股价不高于行权价，{rest}正股与期权一并退出")
            if re.search(r"更早(?:的)?(?:截止|时点)", original):
                actions.append("券商要求更早处理的，以券商时点为准")
        if re.search(r"净额|行权更划算|交股所得", original):
            actions.append("实值时比较组合平仓与行权交股的净额，选择收益较高的方式")
        if re.search(r"不再另卖|不另卖|不重复", original):
            actions.append("选择交股时不另卖同一批股票")
        if re.search(r"平值|恰好", original):
            actions.append("平值时主动处理，不依赖自动行权")
        if re.search(r"勿按标价|廉价卖", original):
            actions.append("避免按低于内在价值的价格单独卖出看跌期权")
        if "不折价行权" in original:
            actions.append("若股价高于行权价，不行权")
        if (
            re.search(r"保护|续保", original)
            and is_above
            and re.search("否则|无法|才留|只留|仅保留", original)
        ):
            if re.search(r"[只仅]保?留已成交[^，。；]{0,16}新保护", original):
                actions.append("若股价高于行权价，只有新保护成交后覆盖的股票可继续持有，其余卖出")
                if "止损仅在续保后启用" in original:
                    actions.append("相应止损仅在续保后启用")
            elif re.search(r"季报未交[^，。；]{0,4}续保", original):
                actions.append("若股价高于行权价，可继续持股并设置止损")
                actions.append("若季报仍未提交，须同时续保，无法续保就退出")
            else:
                actions.append("若股价高于行权价，仅在所需保护生效后继续持股，否则退出")
    elif auto and re.search(
        r"实值|会自动行权|让.+自动行权|按.{0,12}收盘价自动行权|在到期.{0,10}自动行权", original
    ):
        actions.append("若同时持有股票和相应的实值看跌期权，可按合约规则通过自动行权交股")
        if re.search(r"内在价值|低于.*行权|少拿", original):
            actions.append("不要按低于内在价值的报价单独卖出看跌期权")
        elif re.search(r"不卖看跌|不卖正股|不用卖|不必卖|不要.{0,13}卖(?:掉)?看跌", original):
            actions.append("避免单独卖出其中一项")
        elif re.search(r"不(?:单独(?:按[0-9.]+美元)?|按[0-9.]+美元单独)卖(?:出)?看跌", original):
            actions.append("不单独卖出看跌期权")
        if re.search(r"回到|站上|涨到|高于", original) and "市价卖" in original:
            before = re.search(r"前股价(?:涨到|回到|站上)", original)
            seen = f"{AT}之前股价涨到行权价以上" if before else f"{AT}股价高于行权价"
            limit = "到期前" if "就在到期前" in original else "计划时限前"
            actions.append(f"若{seen}，在{limit}以市价卖出对应股票")
        if "等季报" in original:
            actions.append("不在失去保护的情况下持股等待季报")
        if re.search(r"分两档接回|分两档买回", original):
            actions.append("若要重新买入，可分两档安排")
        elif re.search(r"接回单保留", original):
            actions.append("如有计划中的买单，可维持原安排")
        if "止损" in original:
            actions.append(
                "若还有股票，遵守计划中的" + ("收盘" if "收盘止损" in original else "") + "止损条件"
            )
        if "标准合约" in original or "标准每张" in original:
            actions.append("以上以标准合约和可交割股数满足要求为前提")
        if "10-Q" in original:
            if "扛过" in original:
                actions.append("可考虑用看跌期权覆盖季报提交窗口")
            elif "加仓" in original:
                actions.append("待季报结果明确后再按条件加仓")
            else:
                actions.append("等待季报结果")
    elif (
        compare
        and re.search(r"看跌|到期期权|平掉期权", original)
        and "止损" in original
        and re.search("平掉|一起卖|一起处理|一并平仓|平到期|挂上", original)
    ):
        if re.search(r"不因盘中|期间不在|到期前不在|盘中跌破.*不卖|中途卖", original):
            early = "，也不中途卖出期权" if "中途卖" in original else ""
            actions.append("若持有相应看跌保护，期间不因盘中波动提前退出" + early)
        if re.search(r"若.*未交|错过原期限|确认迟交|未按原期限", original) and re.search(
            r"开盘|减半|减持", original
        ):
            when = "在计划指定交易日开盘时" if "开盘" in original else ""
            when += "先" if re.search("先[卖减]", original) else ""
            actions.append(f"若季报未按时提交，{when}减持并同步减少相应保护")
        if "重大问题" in original and re.search(r"成对清仓|全平|全部成对", original):
            actions.append("若确认重大问题，股票与期权一并退出")
        if "短买" in original or "新增股" in original:
            if "按时" in original and "保证金" in original:
                actions.append("短线买入须满足按时申报、正文复核通过和保证金充足等前提")
            if re.search("卖清新增股|新增股.*卖完", original):
                actions.append("短线新增部分按计划提前卖出")
        if re.search(r"上下，决定", original):
            # The stop gets a sentence of its own. Beside the strike it would read as the strike itself.
            actions.append(f"若持有相应期权，{AT}对照行权价作决定")
            actions.append("届时或平掉期权并为股票设置止损，或将股票和期权一并卖出")
        else:
            actions.append(f"若持有相应期权，{AT}对照行权价处理")
            if re.search("不高于|≤|(?<!不)低于|跌破|以下", original):
                actions.append(f"若届时股价{below}行权价，股票和期权一并退出")
            if is_above:
                actions.append(f"若届时股价{above}行权价，平掉期权，并为股票设置止损")
        if re.search(r"仍未交|仍未提交|季报未交", original):
            if re.search(r"才留|须|否则退出", original):
                actions.append("若季报仍未提交，只有后续保护生效才继续持股")
            elif re.search("续上|保护延到|续保", original):
                actions.append(
                    "若季报仍未提交，" + ("考虑延长保护期限" if "考虑" in original else "为余股延长保护期限")
                )
        if re.search(r"迟交或有重大问题", original):
            actions.append(
                "若季报迟交或存在重大问题，" + ("先卖出一半" if "先卖一半" in original else "先减持")
            )
    else:
        return None
    return "。".join(actions) + "。"


# Two sales of one plan in a sentence, each with its price and its share, where the second is checked first.
_BY_THEN = r"卖出(?:届时|当时)持仓的" + PERCENT
_TOGETHER = re.compile(
    r"触及"
    + LEVEL
    + r"(?:美元)?[和、]"
    + LEVEL
    + r"美元分别人工核对[^；。]*?依次(手动)?"
    + _BY_THEN
    + "、剩余持仓的"
    + PERCENT
)
_FIRST_SALE = re.compile(r"触及" + LEVEL + r"美元(后人工核对[^；。]*?后)?(手动)?" + _BY_THEN)
_SECOND_SALE = re.compile(
    r"触及" + LEVEL + r"美元后(?:由读者核对|再次人工核对|人工确认)[^；。]*?[后再]手动卖出剩余持仓的" + PERCENT
)


def _sales(original: str) -> list[str]:
    """The sales of a plan, step by step, with nothing of what the reader has to look up for them."""
    steps = [
        step for part in re.split(r"[，。；]", original) if "首次触及" in part and (step := proposal(part))
    ]
    if steps and len(steps) == len(re.findall(r"卖出(?:届时|当时|剩余)持仓的", original)):
        return steps
    if both := _TOGETHER.search(original):
        return [both.expand(r"触及\1和\2美元时分别人工核对，依次\3卖出届时所持股份的\4和余股的\5")]
    first, second = _FIRST_SALE.search(original), _SECOND_SALE.search(original)
    if first and second:
        level, looked, by_hand, share = first.groups("")
        how = ("人工核对后" if looked else "") + by_hand
        return [
            f"触及{level}美元时，{how}卖出届时所持股份的{share}",
            second.expand(r"触及\1美元时，人工核对后手动卖出余股的\2"),
        ]
    return []


# What to do about a hedge that covers more shares than are left, and when.
_UNMATCHED = re.compile(
    r"(每次|首次)?(?:减仓)?(成交)?后的?，?在?(下一个美东[0-9]{1,2}[:：][0-9]{2}|立即|及时|同步)"
    r"(?:(?:复核|核对)(并|保护，))?(平掉|处理)不再(?:匹配|对应)"
)


def shareholder_advice(original: str) -> str | None:
    # Do not reduce a paragraph with a private premise to a dangling "otherwise sell".
    if text := option_instructions(original):
        return text
    if re.search(r"预设规则", original) and re.search(r"卖出全部.{1,12}股", original) and "成本" in original:
        due = re.search(r"今天([0-9]{1,2}[:：][0-9]{2}(?:前后|左右|前)?)卖出全部", original)
        actions = ["若还有持股，按预设规则" + (f"在当天{due[1]}" if due else "") + "全部卖出"]
        if "撤掉" in original and "买单" in original:
            actions.append("如有对应买单，撤销买单")
        if re.search(r"如果.*确认过.*卖单", original):
            actions.append("若已为这一步确认卖单，按该指令执行")
        return "。".join(actions) + "。"
    if "触及" in original and "手动卖出" in original and ("底仓" in original or "其余长期持有" in original):
        actions = []
        if re.search("继续持有|持股|保留正股", original):
            actions.append("持有者可继续持有")
        if "不加仓" in original:
            actions.append("不加仓")
        if re.search(r"保留[^，。；]{0,30}看跌", original):
            actions.append("若有看跌保护，可保留")
        if review := re.search(r"(优先)?复核(?:是否)?(?:续|换至)|(倾向)续保|(优先)考虑续", original):
            first, leaning, rather = review.groups("")
            due = first + "复核是否续保"
            if leaning or rather:
                due = "复核，" + ("倾向续保" if leaning else "条件允许时优先考虑续保")
            if re.search(r"重新询价|届时询价|届时报价", original):
                due += "，届时重新询价并核对风险预算"
            elif re.search(r"风险预算(?:执行|复核|决定)|核对(?:风险)?预算", original):
                due += "，并核对风险预算"
            if re.search(r"避免到期时?被动", original):
                due += "，避免到期被动行权交股"
            actions.append(f"若有与持股匹配的保护，{AT}{due}")
        if "若不续保且希望保留正股" in original:
            how = "手动" if "前手动处理" in original else ""
            actions.append(
                f"若不续保又希望保留股票，在计划时限前{how}处理尚有价值的看跌期权，避免到期自动交股"
            )
        steps = _sales(original) or ["按计划分档人工核对并卖出"]
        rest = [*steps[1:], "其余部分长期持有"]
        if re.search(r"没有全退条件|未触发全退条件", original):
            actions.extend(["若未触发全部退出的条件，" + steps[0], *rest])
        else:
            actions.extend([steps[0], *rest])
            if "全退" in original or "退出条件" in original:
                actions.append("若满足全部退出的条件，应优先执行")
        if left := _UNMATCHED.search(original):
            often, filled, due, check, step = left.groups("")
            due = ("在" if due.startswith("下一个") else "") + due + ("核对并" if check else "")
            sold = f"{often}减仓{filled}后"
            actions.append(f"{sold}，若看跌期权与持股不再匹配，{due}{step}多余部分")
        if re.search(r"成交后[^。；]*(?:重新[核计][对验算]|重算|复核)(?:剩余)?(?:持仓)?风险", original):
            actions.append(("每次" if "每次" in original else "") + "成交后重新核算剩余风险")
        if re.search(r"收盘不高于[0-9.]+美元[仅只]在下一交易日", original):
            actions.append("收盘不高于计划价位时，仅在下一交易日人工复核")
        if re.search(r"卖出前核对(?:仓位|持仓|持股)[和及与]挂单", original):
            actions.append("卖出前核对持股和挂单")
        if "券商限制" in original:
            actions.append("临近到期时在券商截止前处理")
        if "不预授权第二档" in original:
            actions.append("第二档不提前授权")
        elif "不预授权" in original:
            actions.append("卖出前逐笔核实，不提前授权")
        if actions:
            return "。".join(actions) + "。"
    if re.search(r"卖出.{1,13}股|卖.{1,8}股", original) and re.search(r"买.{0,8}张.*看跌", original):
        actions = []
        if "核对" in original:
            actions.append("先核对持股和挂单")
        # The number of shares a step starts from is a condition of it, even where the number stays out.
        same = re.search(r"(?:还是|仍是|仍为|还有|仍有)[0-9,]+股(?:的话|时|就|，)", original)
        if day := re.search("(今天)?收盘前卖", original):
            due = ("当日" if day[1] else "") + "收盘前"
        elif "现在就卖出" in original:
            due = "现在"
        elif "今天卖出" in original:
            due = "当日"
        else:
            return None
        order = re.search(r"(同时)买|(?:然后|随后|之后)买", original)
        actions.append(
            ("若持股数量仍与计划一致，" if same else "若持有，")
            + due
            + "减持部分股份，"
            + ("并" if not order else order[1] or "随后")
            + "买入看跌期权保护其余股票"
            + ("，期限覆盖听证" if "听证" in original else "")
        )
        if "买卖价中间" in original:
            actions.append("限价参考买卖报价中点，并遵守价格上限")
        if "触及就卖" in original:
            actions.append("触及止损价则卖出")
        elif re.search(r"止损单?照挂", original):
            actions.append("止损安排不变")
        elif "止损挂在" in original:
            actions.append("按计划设置止损")
        if "当天把看跌" in original:
            actions.append("若持股不足以匹配期权，当天卖出对应看跌期权")
        if "重新挂" in original:
            sells = "，如有分批止盈的卖单，按计划调整" if "卖单改成" in original else ""
            actions.append("保护期间撤下对应止损" + sells)
            limit = "在计划时限前" if re.search(r"[0-9]{1,2}[:：][0-9]{2}前把期权", original) else ""
            actions.append(limit + "将期权平仓，之后重新设置止损")
        if "止盈" in original:
            actions.append("分批止盈的安排不变" if "止盈照旧" in original else "按计划分批止盈")
        return "。".join(actions) + "。"
    return None


# An option mentioned in a plan and a price next to a closing instruction can
# together reveal the terms of a private hedge. Match only whole instructions
# after clause removal. Never carry a strike, expiry, amount or size into one
# of these conditional descriptions.
def fixed_instruction(part: str) -> str | None:
    """Preserve the action when an entire clause contains a private premise.

    Only a full match can select fixed public copy. Nothing from the
    matched source, including its dates and amounts, is interpolated.
    """
    text = part.strip()
    if re.fullmatch(r"只等(?:[0-9.]+(?:美元)?的?)?挂单成交", text):
        return "如已按计划挂单，只等成交"
    if re.fullmatch(r"趁期权还在、先卖一半", text):
        return "若有期权保护，可在其有效期内先减持一半"
    if re.fullmatch(r"才为剩余整手股票续买[0-9]+月[0-9]+日保护：[0-9]+日到期档盖不到当晚", text):
        return "才考虑续保，须符合整手要求，保护期限须覆盖当晚"
    if re.fullmatch(r"(?:[0-9]+[）)])?[0-9.]+(?:美元)?减仓：赞同", text):
        return "若持有，可考虑按计划减仓"
    if re.fullmatch(r"腾出额度再谈低吸", text):
        return "满足资金条件后，再考虑逢低买入"
    return None


# Steps of a plan that take a position, an order or a hedge for granted, with a wording for whoever has one.
# Only a level, a time or a share of the plan is carried over. Consulted where the clause itself has to go.
# When a step is due, and that it is taken by hand, belongs to the plan. ``_worded`` puts both in the wording.
_DUE = (
    r"优先|立即|(?:当天)?收盘前|当[天日晚]|次日|第二天|下一?个?交易日"
    r"|在?(?:(?:资料齐备|确认|披露)后的)?(?:首个|第一个|下一个)可操作的(?:美东)?[0-9]{1,2}[:：][0-9]{2}"
)
_ACT = rf"(?P<act>(?:并|再|则|就|先|均|应|手动|{_DUE})*+)"
_THEN = _ACT.replace("act", "then")
_CHECKED = r"(?P<checked>(?:立即|优先)?(?:人工)?(?:确认|核实))?(?P<what>持仓和保护)?(?P<done>[后并])?"
_OUT = r"(?:(?:退出|卖出|清仓)全部(?:剩余)?(?:正股|股票|持股|持仓)|清仓|全部退出)"
# The take-profit orders and the hedge go with the shares.
_TAKEN = r"撤[销掉](?:未成交的?)?止盈单[、并](?:手动)?"
_HEDGED = r"并(?:同步|同时)?平掉(?:仍持有的|现有|已有)(?:保护性)?(?:看跌(?:期权)?|保护)"
_HELD = (
    r"(?:剩下的?|余下的?|手里的?|已经?持有的|已经?买到的|已有|现有|剩余|其余|(?=持仓|仓位|约?[0-9]+股))"
    r"(?:约?[0-9]+股|仓位|持仓|持股)?"
)
_TWO = LEVEL + r"(?:美元)?[和、]" + LEVEL + r"美元(?:的)?(?:两档)?"
_CHECKS = r"[^，]{0,36}(?:交易仓|短线仓|分仓)[、与][^，]{0,24}(?:可卖数量|挂单回执)(?:和风险预算)?"
_BIDS = r"(?:尚未成交的?|未成交的?)?" + LEVEL + r"美元(?:的)?(?:买单|挂单)"
# A share of the holding, and whether it is sold no more than once.
_PORTION = (
    r"(?:(?:现有|当前|当时|届时|剩余)?(?:持仓|仓位|持股)的(?P<share>" + PERCENT[1:-1] + r"|一半)"
    r"|(?P<part>" + PERCENT[1:-1] + r"|一半)(?:持仓|仓位|持股)?)"
    r"(?:（(?:约?[0-9]+股|(?P<once>[^（）]*(?:不再重复减|只减这?一次|只卖一次)))）)?"
)
_SHARE = r"([一二三四五六七八]成|" + PERCENT[1:-1] + ")"
_SOLD = (
    r"(?:(?:并|再|就|均|则|先|也要?)*(?:清掉|卖出|卖掉|退出)(?:余仓"
    r"|(?:全部|剩下的?|余下的?|剩余)+(?:仓位|持股|持仓|股票|[0-9]+股))"
    r"|(?:剩下的?|余下的?|剩余)(?:仓位|持股|持仓|[0-9]+股)(?:就|则)?全部(?:卖出|离场|退出))"
)
_MAY_SLIP = r"(?P<slip>（实际成交价可能低于[0-9.]+美元）)?"
_FALL = (
    r"(?:未受保护的)?(?:正股|股价)?(?:按历史极端回撤压力测试)?(?:可能|可)?从(?:现价|当前水平)再跌"
    r"(约?[0-9.]+%[至—-]约?[0-9.]+(?:%|美元附近))"
)
_YEARS = (
    r"((?:超过|约)?(?:半年|一年半|一年|一两年|两三年|两年|三年|数年|多年|一至两年|一至三年)(?:到一年)?"
    r"(?:以上|左右|甚至更久|或更久)?)"
)
_BACK = r"(?:回本|恢复|回到(?:(?:成本|买入)价|[0-9.]+美元的成本))"
_NO_WAY_BACK = r"(?:仍|都|也|很|可能)*(?:(?:无法|未能?|不能|难以?|不)" + _BACK + r"|回不到(?:成本|买入)价)"
_PERHAPS = r"(?:并且|而且|之后|也|可能|要|需要)*"
# What a customer's cancelled order can cost the company, and the figures that would show it.
_AT_ISSUE = (
    r"(?:[、及和]|追溯条款|许可豁免|[0-9.]+亿美元所涉财期|未交付订单|原订单|替代市场销售|赔付上限|残值不足时的损失|现金流影响"
    r"|(?:相关)?应收(?:账款)?|库存损失)*"
)
STEPS = tuple(
    (re.compile(rule), copy)
    for rule, copy in (
        *(
            (
                lead + _ACT + _CHECKED + _THEN + rest,
                told + r"若有持股，<act>\g<checked><what>\g<done><then>全部<by hand>退出",
            )
            for lead, told in (("", ""), ("任一成立即?", "任一成立时，"))
            for rest in ("(?:" + _TAKEN + ")?" + _OUT + _HEDGED, _TAKEN + _OUT)
        ),
        (_ACT + r"按上述范围(?:手动)?清仓", r"若有持股，<act>按上述范围全部<by hand>退出"),
        (r"(?:已有|现有)(?:的)?保护(?:性)?期权(?:同步|同时|一并)平仓", "若有保护性期权，同步平仓"),
        (
            r"在首个可操作交易日(美东[0-9:]+)人工核对成交记录和持仓",
            r"在首个可操作交易日\1人工核对成交结果和持股数量",
        ),
        (
            r"在首个可操作交易日(美东[0-9:]+)人工核对成交记录、持仓和期权保护",
            r"在首个可操作交易日\1人工核对成交、持股和对冲情况",
        ),
        (
            r"[仅只]在财报或后续均线检查通过、读者确认启用建仓方案后",
            "仅在财报或后续均线检查通过并启用建仓方案后",
        ),
        (r"剩下的仓位认错离场(：最终交出的10-Q重述收入或确认出货违规)?", r"若有持股，全部退出\1"),
        (r"剩下的?(?:仓位)?都?交给止损", "其余部分按止损执行"),
        (
            r"收盘价(?:≤|不高于)" + LEVEL + r"美元时退出全部未受保护的正股",
            r"收盘价不高于\1美元时，若有未受保护的股票，全部退出",
        ),
        (
            r"有效期内由?行权价不低于[0-9.]+美元的看跌(?:期权)?所?覆盖的?部分不执行(该价格|这条)止损",
            r"如用看跌期权对冲且行权价不低于止损价，有效期内受保护的部分不执行\1止损",
        ),
        (r"触及" + LEVEL + r"美元卖出剩余仓位", r"触及\1美元时，若有持股，全部卖出"),
        (
            r"出现明确的不利官方消息就卖出持仓的" + PERCENT,
            r"出现明确的不利官方消息时，若有持股，卖出其中的\1",
        ),
        (r"并?减持到原仓位的一半", "若有持股，减到原来的一半"),
        (r"(?:撤销|取消)未成交的?止盈(?:安排|单)", "若有未成交的止盈单，撤销"),
        (r"已清仓(?:则|就)?不(?:再)?自动买回", "若已退出，不自动买回"),
        (r"(?:如果|若)此前已经?(?:因为?宣布重述)?清仓", "若此前已<restated>退出"),
        (r"(?:已经?持有的|剩余持仓)按市价全部卖出", "若有持股，按市价全部卖出"),
        (r"([0-9]{1,2}:[0-9]{2})前按市价卖出全部[0-9]+股", r"若有持股，\1前按市价全部卖出"),
        (r"先卖一半(?:（[0-9]+股）)?(降低风险)?", r"若有持股，先卖一半\1"),
        (
            _ACT + r"(?:考虑)?(?:卖出|减持)" + _PORTION,
            r"若有持股，<act><maybe><by hand>卖出其中的\g<share>\g<part><once>",
        ),
        (r"才(?:卖出|减持)" + _PORTION, r"才卖出所持股份的\g<share>\g<part><once>"),
        (r"(?:现有)?持仓(?:卖出)?" + PERCENT + "(?:卖出)?", r"若有持股，卖出其中的\1"),
        (
            r"依次手动卖出届时持仓的" + PERCENT + r"、剩余持仓的" + PERCENT,
            r"若有持股，依次手动卖出\1和余下的\2",
        ),
        (
            r"未触发全退时建议手动卖出届时(?:全部|剩余)持仓的" + PERCENT,
            r"未触发全部退出的条件时，若有持股，手动卖出其中的\1",
        ),
        (
            r"触及" + LEVEL + r"美元卖出当时持仓的" + PERCENT,
            r"若有持股，触及\1美元时卖出其中的\2",
        ),
        (r"(再)?卖出全部已成交的事件仓位", r"若已按本次事件的计划买入股票，\1全部卖出该部分"),
        (r"(?:再|就|先|均)*(?:卖出|卖掉|清掉)已经买入的这部分仓位", "若已按计划买入，卖出该部分"),
        (r"不因为?谈判拖延就?卖[掉出]已成交的仓位", "若订单成交，不因谈判拖延而卖出"),
        (r"已卖出的不(?:再)?补回", "卖出后不补回"),
        (r"未成交则只撤单", "若未买入，只撤销委托"),
        (r"(?:另行)?撤销券商仍有效的本轮委托|券商仍有效的本轮委托另行撤销", "相关委托另行撤销"),
        (r"(?:另行)?撤销券商仍有效的委托", "若有仍然有效的委托，另行撤销"),
        (r"设为撤单前一直有效", "委托长期有效，直至撤销"),
        (r"(?:仍|继续)?保留(?:所有|全部)?挂单|挂单继续保留", "若有挂单，可保留"),
        (r"撤[掉销]所有买单", "若有买单，全部撤销"),
        (r"中午撤余单", "中午若有剩余委托，撤销"),
        (r"撤余单", "若有剩余委托，撤销"),
        (r"已撤的单也?不重挂", "此前已撤的买单不恢复"),
        # An order that was filled is no longer open. Whoever placed one has to look all the same.
        (
            r"先(?:核实|确认|核对)(?:[0-9.]+美元|已有|原有)?挂单是否已经?成交",
            "若挂过单，先核实成交情况",
        ),
        (r"先(?:核实|确认|核对)(?:[0-9.]+美元|已有)?挂单", "若有挂单，先核实成交情况"),
        (r"只保留当时仍有效的低价买单", "若有仍然有效的买单，只留低价部分"),
        (r"(?:均|一律)?(?:暂)?不预授权(?:事件)?(?:卖出)?", "卖出须逐笔确认"),
        (r"不预授权新闻触发卖出", "新闻触发的卖出须逐笔确认"),
        (r"两种退出均不预授权(?:自动卖出)?", "两种退出都须逐笔确认"),
        (r"仍持有时[：，]?不加仓", "若持有，不加仓"),
        (r"仍持有时不加仓、不下调" + LEVEL + r"美元收盘止损", r"若持有，不加仓、不下调\1美元收盘止损"),
        (r"仍持有时维持止损和未成交的止盈安排", "若有持股，止损和分批止盈安排不变"),
        (r"仍持有时保留(?:尚未成交的|未成交的)?" + _TWO + "止盈单", r"若有持股，\1和\2美元的止盈安排不变"),
        (r"保留" + LEVEL + r"美元收盘止损和未成交的止盈单", r"若有持股，\1美元收盘止损和分批止盈安排不变"),
        (
            r"保留未成交的止盈单[及和](?:" + LEVEL + r"美元收盘后的)?人工分仓复核安排",
            r"若有持股，分批止盈和<after>人工分仓复核安排不变",
        ),
        (
            r"保留" + LEVEL + r"美元止盈及" + LEVEL + r"美元人工分仓安排",
            r"若有持股，\1美元止盈和\2美元人工分仓的安排不变",
        ),
        (r"保留保护及分批止盈", "若有看跌保护，可保留；分批止盈安排不变"),
        (r"继续长期持有剩余(?:仓位|持仓|持股)", "持有者可继续长期持有"),
        (r"(?:并|再)?(?:同步|同时)平掉(?:仍|已)持有的(?:保护性)?看跌(?:期权)?", "若有相应看跌期权，一并平掉"),
        (r"现在不加仓", "暂不加仓"),
        (r"仍然?不加仓", "不加仓"),
        (r"如果出现已确认的重大利空", "如果重大利空得到确认"),
        (r"(或者?)?股价触及" + LEVEL + "美元的预算止损", r"\1股价触及\2美元的止损位"),
        (r"则反向推翻当前不加仓的判断", "则推翻不加仓的判断"),
        (r"现有仓位继续持有", "持有者可继续持有"),
        (r"(?:[一二两三四五六七八九十]+张)?期权继续拿着", "若有相应期权，可继续持有"),
        (r"保留现有看跌保护", "若有看跌保护，可保留"),
        (r"已经挂好的单不用动", "若有挂单，可维持原安排"),
        (r"若(?:整手保护仍(?:匹配|在)|仍有整手保护)", "若对冲仍与持股匹配"),
        (r"其余长期持有", "其余部分长期持有"),
        (r"各占计划仓位的一半", "各占计划数量的一半"),
        (r"本轮建仓方案已由读者确认启用且仍有效", "建仓方案启用且仍有效时"),
        (r"且读者在指定的([0-9:]+)人工复核确认", r"且在指定的\1人工复核确认"),
        (
            r"(必须|并)由读者人工核实确认盈利能力已?持续受损",
            r"\1经人工核实确认盈利能力已持续受损",
        ),
        (r"行情(?:数据)?中断(?:时|就)用券商(?:成交)?记录确认价格", "行情中断时，按券商记录核实价格"),
        (r"按“没有结论”处理：继续持有、不加仓", "按没有结论处理，持有者可继续持有，不加仓"),
        (r"没有其他全退条件时继续持有、不加仓", "没有其他全退条件时，持有者可继续持有，不加仓"),
        (r"继续持有、不加仓", "持有者可继续持有，不加仓"),
        (
            _HELD
            + r"(?:仍|继续|就|照旧|严格)*(?:按|用|以|守住?|保留|交给)"
            + LEVEL
            + r"美元(收盘)?止损(?:严格)?(?:拿着|执行|管理|兜底)?",
            r"若有持股，按\1美元\2止损",
        ),
        (r"保留" + LEVEL + r"美元(收盘|触价)?止损", r"若有持股，保留\1美元\2止损"),
        (LEVEL + r"美元卖出余仓", r"若仍有持股，\1美元卖出其余部分"),
        (r"止损单?(?:仍|继续)?(?:设|保持)在" + LEVEL + "美元", r"若有持股，止损位仍是\1美元"),
        (_HELD + r"止损仍[是为]" + LEVEL + "美元", r"若有持股，止损位仍是\1美元"),
        (
            _HELD + r"[照在]" + LEVEL + r"(?:美元)?[和、]" + LEVEL + r"美元分批止盈",
            r"若有持股，在\1和\2美元分批止盈",
        ),
        (
            r"已有仓位沿用原止损和止盈"
            r"|(?:原有的)?(?:止损和止盈|止盈和止损|止盈止损|止损止盈)(?:挂)?单?(?:都|均)?(?:照旧|不变|不动)",
            "若有持股，原止损和止盈安排不变",
        ),
        (r"止盈挂?单(?:都|均)?(?:不变|不动)|保留原止盈单", "若有持股，原止盈安排不变"),
        (
            r"(?:按原计划继续：)?" + _TWO + r"止盈(?:单|挂单)?(?:照常(?:挂着)?|照旧|保留|不变|不动)"
            r"|保留" + _TWO + r"人工止盈安排",
            r"若有持股，\1\3和\2\4美元的<in person>止盈安排不变",
        ),
        (
            r"以及" + LEVEL + r"、" + LEVEL + r"美元各卖" + _SHARE + r"的止盈照旧",
            r"以及\1和\2美元各卖\3的止盈安排不变",
        ),
        (
            r"收盘跌破"
            + LEVEL
            + r"美元的止损和"
            + LEVEL
            + r"、"
            + LEVEL
            + r"美元各卖"
            + _SHARE
            + r"的止盈单照旧",
            r"若有持股，收盘跌破\1美元止损、\2和\3美元各卖\4的安排不变",
        ),
        (
            LEVEL + r"(?:美元)?和" + LEVEL + r"美元各卖" + _SHARE + r"的止盈不变",
            r"若有持股，\1和\2美元各卖\3的止盈安排不变",
        ),
        (r"不加仓：" + LEVEL + "美元收盘止损", r"不加仓。若有持股，按\1美元收盘止损"),
        (
            r"未触发全退条件且仍持有时保留(?:两档|原)(?:人工)?止盈(?:安排)?",
            "未触发全部退出的条件时，若有持股，可保留原<in person>止盈安排",
        ),
        (
            LEVEL
            + r"美元卖"
            + PERCENT
            + "、"
            + LEVEL
            + r"美元卖"
            + PERCENT
            + "的止盈单和"
            + LEVEL
            + r"美元收盘止损继续挂着",
            r"若有持股，\1美元卖\2、\3美元卖\4，按\5美元收盘止损",
        ),
        (_TWO + r"买单同时生效", r"\1和\2美元两档买入计划同时生效"),
        (
            r"按公告折算交易价值：不低于" + LEVEL + r"美元就保留两档买单",
            r"按公告折算交易价值，若不低于\1美元，两档买入计划不变",
        ),
        (_TWO + r"买单照计划等10-Q", r"\1和\2美元两档买入计划不变，仍等10-Q"),
        (
            _TWO + r"买单保留|保留" + _TWO + r"(?:买单|挂单)(?:（或者[0-9]+美元的卖看跌）)?",
            r"\1\3和\2\4美元两档买入计划不变<or a put>",
        ),
        (r"(?:继续)?保留" + _BIDS + "|" + _BIDS + r"(?:继续)?(?:保留|不变)", r"\1\2美元的买入计划不变"),
        (r"已(?:触发)?止损[则就]?不恢复买单", "若已触发止损，不恢复买单"),
        (r"(次日)?按市价补?买入?计划仓位的(" + PERCENT[1:-1] + "|一半)", r"\1以市价买入计划数量的\2"),
        (
            r"保留" + _BIDS + r"、原止损[和及](?:未执行的两档止盈|尚未执行的止盈步骤)",
            r"\1美元的买入计划、原止损和分批止盈安排不变",
        ),
        (r"保留" + _BIDS + r"及尚未执行的止盈步骤", r"\1美元的买入计划和分批止盈安排不变"),
        (r"撤[掉销](?:还没|没|尚未|未)成交的" + _TWO + "买单", r"\1和\2美元两档买入计划取消"),
        (
            r"(?:另行)?撤[掉销](?:(?:还没|没|尚未|未)成交的)?"
            + LEVEL
            + r"美元(?:的)?(?:买单|挂单)(?:（取消计划仓位的(?P<planned>[0-9]+%)）)?",
            r"\1美元的买入计划取消<planned>",
        ),
        (r"只保留" + LEVEL + r"美元一档等财报", r"只保留\1美元的买入计划，等财报"),
        (r"两档买单(?:维持)?不变", "两档买入计划不变"),
        (r"买单、止损和止盈都不变", "买入计划、止损和止盈安排都不变"),
        (
            r"(可以?|就)在现价附近(先)?买入?计划仓位的" + PERCENT + r"(?:（替换" + LEVEL + "美元那一档)?",
            r"\1在现价附近\2买入计划数量的\3<instead>",
        ),
        (
            r"[就并]?挂[出好]"
            + LEVEL
            + r"美元（(?:计划仓位|占计划加仓的)"
            + PERCENT
            + "）和"
            + LEVEL
            + "美元（"
            + PERCENT
            + r"）两[笔批](?:限价)?加仓单",
            r"若加仓，在\1美元（计划数量的\2）和\3美元（\4）分两档限价买入",
        ),
        (r"挂好" + LEVEL + r"美元和" + LEVEL + r"美元两批加仓限价单", r"若加仓，在\1和\2美元分两批限价买入"),
        (
            r"(之后股价回落到" + LEVEL + r"美元附近时)加仓计划仓位的(" + PERCENT[1:-1] + ")",
            r"\1，若加仓，买入计划数量的\3",
        ),
        (r"可以加仓计划仓位的一半", "可以加仓，买入计划数量的一半"),
        (r"(第一批)?加仓计划仓位的一半", r"若加仓，\1买入计划数量的一半"),
        (
            r"挂上" + _TWO + r"买单（(?:(?P<tranche>[0-9.]+)那档)?[^（）]*卖出[0-9.]+美元的看跌期权）",
            r"在\1和\2美元分两档限价买入<or a put>",
        ),
        (r"不挂" + _TWO + "买单", r"不在\1和\2美元买入"),
        (
            r"挂上" + _TWO + r"买单（只补还没成交的部分）",
            r"在\1和\2美元分两档限价买入，每档只买到计划数量为止",
        ),
        (
            r"(才|再)?在" + LEVEL + r"和" + LEVEL + r"美元各买计划仓位的(一半|" + PERCENT[1:-1] + ")",
            r"\1在\2和\3美元各买入计划数量的\4",
        ),
        (r"(当天盘后)?用限价单补买计划仓位的" + PERCENT, r"\1限价买入计划数量的\2"),
        (
            r"([才再])按届时价格[和及]风险预算(?:重新)?评估(?:"
            + LEVEL
            + r"至"
            + LEVEL
            + r"美元附近)?分批(?:买入|建仓)",
            r"\1按届时价格和风险预算重新评估是否<near>分批买入",
        ),
        (
            r"([才再])按届时价格[和及]风险预算重新确定买入批次",
            r"\1按届时价格和风险预算重新确定买入批次",
        ),
        (
            r"(在美东[0-9:]+)按当时的账户风险预算重新评估分批建仓",
            r"\1按当时的风险预算重新评估是否分批买入",
        ),
        (
            r"让[一二两三四五六七八九十]+张(?:看跌)?(?:按收盘价)?自动行权(?:、按[0-9.]+美元交出[0-9]+股)?",
            "若有相应看跌期权，可通过自动行权交股",
        ),
        (r"就提前行权[0-9.]+美元看跌交股", "若有相应看跌期权，可提前行权，交出股票"),
        (r"周一前还拿着[0-9]+股的话", "若周一前持股仍是计划规定的数量"),
        # The hedge near the end of its term. Neither its size nor its last day is said.
        (
            r"(?:同时|并)(?:卖掉|把)(?:[0-9一二两三四五六七八九十]+张)?看跌期权(?:卖出平仓)?",
            "若有看跌期权，同时卖出平仓",
        ),
        (
            r"看跌期权留到[0-9]+月[0-9]+日收盘前再?(卖出平仓|处理)",
            r"若有看跌期权，留到计划指定交易日的收盘前再\1",
        ),
        (r"看跌期权在[0-9]+月[0-9]+日到期前卖[掉出]", "若有看跌期权，在到期前卖出平仓"),
        (r"[0-9]+月[0-9]+日看跌期权到期时股价在[0-9.]+(?:美元)?以下", "若有看跌期权且到期时股价低于行权价"),
        (r"期权到期后跌破" + LEVEL + "美元止损", r"期权到期后，跌破\1美元止损"),
        (r"[0-9]+月[0-9]+日[0-9:]+处理期权后", rf"若有期权，{AT}处理后"),
        (
            r"(当天)?挂上" + LEVEL + r"美元的自动止损单（撤单前一直有效）",
            r"\1挂上\2美元的自动止损单，委托长期有效，直至撤销",
        ),
        (r"不按[0-9.]+美元折价交股", "不折价交股"),
        (r"仅在整手正股与现有看跌仍匹配时保留保护", "若有看跌期权，仅在仍与持股匹配时保留"),
        (r"保留看跌和止盈单", "若有看跌保护，可保留；原止盈安排不变"),
        (r"周一到期不能落实后续保护就退出", "若看跌保护到期且无法续保，全部退出"),
        (r"[0-9]+日开盘成对退出余股和保护", rf"若同时持有股票和相应期权，{AT}一并退出"),
        (r"退出余股和保护", "若同时持有股票和相应期权，一并退出"),
        (r"若仅重复已知缺陷且周一旧保护尚有效", "若仅重复已知缺陷且看跌保护仍然有效"),
        (r"不续保", "不续保"),
        (r"在旧保护失效前立即落实续保或退出", "若有看跌保护，在保护失效前立即续保或退出"),
        (r"若还在[0-9]+日原保护期内仍执行[0-9:]+安排", "若仍在看跌保护的有效期内，按原安排处理"),
        (r"已清仓则?不接跌", "若已退出，不抄底"),
        (r"都在旧保护失效前卖清股票并处置旧看跌", "若有持股，都在看跌保护失效前全部卖出，并处理相应期权"),
        (
            r"续持者可平新保护、保留" + LEVEL + "美元止损",
            r"若继续持有，止损位仍是\1美元；若有新增的看跌期权，可平掉",
        ),
        (
            r"续持者保留" + LEVEL + "美元止损及跨听证的保护",
            r"若继续持有，止损位仍是\1美元；若有覆盖听证的看跌保护，可保留",
        ),
        (r"续持者保留保护和止损", "若继续持有，止损安排不变；若有看跌保护，可保留"),
        (r"原仓余股挂" + LEVEL + "美元触价止损", r"若有持股，挂\1美元触价止损"),
        (r"保留原股并挂" + LEVEL + "美元触价止损", r"若有持股，可保留并挂\1美元触价止损"),
        (r"同步续买[0-9]+月[0-9]+日保护", "同步续买看跌保护"),
        (r"季报未交则同时续保至[0-9]+月[0-9]+日", "季报未交则同时续保"),
        (r"再将剩余原股和到期期权一起平掉", "若有剩余持股和到期期权，一并平掉"),
        (r"卖清余股并平掉仍持有的保护(?:期权)?", "若有持股，全部卖出"),
        (
            r"(?:结论：)?(?:仍然)?只?建议给(?:持股|[0-9]+股)另?买一张[0-9]+月[0-9]+日到期的看跌期权",
            "若有持股，建议买入看跌期权对冲",
        ),
        (r"可以另?买一张[0-9]+月[0-9]+日到期的看跌期权", "可考虑买入看跌期权对冲"),
        (
            r"(?:[0-9]+月[0-9]+日(?:(?:美东)?[0-9:]+)?|美东[0-9:]+)(优先)?复核续保",
            rf"若使用期权对冲，{AT}\1复核是否续保",
        ),
        (
            r"[0-9]+月[0-9]+日(?:美东)?[0-9:]+复核整手保护和续保预算",
            rf"若使用期权对冲，{AT}复核是否仍与持股匹配及续保预算",
        ),
        (r"(优先)?复核续保", r"若使用期权对冲，\1复核是否续保"),
        (
            r"收盘不高于" + LEVEL + r"美元都只在下一交易日(美东[0-9:]+)?" + _CHECKS,
            r"收盘不高于\1美元时，只在下一交易日\2，若有持股，<in person>核对<looked up>",
        ),
        (r"触及" + LEVEL + r"美元后" + _CHECKS, r"触及\1美元后，若有持股，<in person>核对<looked up>"),
        (
            r"仅触发人工复核：(下一交易日美东[0-9:]+)" + _CHECKS,
            r"仅触发人工复核，\1，若有持股，核对<looked up>",
        ),
        (r"首次触及后" + _CHECKS, "首次触及后，若有持股，<in person>核对<looked up>"),
        (
            r"仅在下一交易日(美东[0-9:]+)?" + _CHECKS,
            r"仅在下一交易日\1，若有持股，<in person>核对<looked up>",
        ),
        (
            r"人工确认盈利能力持续受损并" + _CHECKS + "后",
            "人工确认盈利能力持续受损并核对<looked up>后",
        ),
        (
            r"(?:由?看板)?(立即|优先)?(?!.*(?:收盘|触及|交易日|[若如跌涨]))" + _CHECKS + "(后?)",
            r"若有持股，\1<in person>核实<looked up>\2",
        ),
        (
            r"(或者?)?收盘跌破" + LEVEL + r"美元(?:时|：|，)?(?:" + _SOLD + r"|清仓)" + _MAY_SLIP,
            r"\1收盘跌破\2美元时，若有持股，全部卖出<slip>",
        ),
        (r"跳空时实际(?:成交|卖出)价可能更低", "若跳空，成交价可能更低"),
        (r"实际(?:成交价|卖价)可能低于" + LEVEL + "美元", r"成交价可能低于\1美元"),
        (
            r"任一成立([即均则])(优先)?由看板(?:核验|核实|核对)原文、[^，]{1,24}",
            r"任一成立\1\2核实<looked up>",
        ),
        (
            r"任一成立(优先)?由看板(?:核验|核实|核对)原文、[^，]{1,24}",
            r"任一成立时，\1核实<looked up>",
        ),
        (r"由看板(?:核验|核实|核对)原文、[^，]{1,24}", "先核实<looked up>"),
        (
            r"收盘不高于" + LEVEL + r"美元仅在下一交易日(美东[0-9:]+)复核(?:持仓|仓位)、保护和风险预算",
            r"收盘不高于\1美元时，仅在下一交易日\2复核持股、对冲和风险预算",
        ),
        (
            r"其中" + LEVEL + r"美元收盘信号在下一交易日(美东[0-9:]+)复核(?:持仓|仓位)、保护和风险预算",
            r"其中\1美元收盘信号在下一交易日\2复核持股、对冲和风险预算",
        ),
        (LEVEL + r"美元和" + LEVEL + r"美元各挂计划仓位的一半", r"在\1和\2美元各挂计划数量的一半"),
        (
            r"首次触及" + LEVEL + r"美元人工确认卖出届时持仓的" + PERCENT,
            r"首次触及\1美元时，若有持股，人工确认卖出其中的\2",
        ),
        (
            r"第一档成交后再首次触及" + LEVEL + r"美元人工确认卖出剩余持仓的" + PERCENT,
            r"若首档卖出成交，此后首次触及\1美元时人工确认卖出余股的\2",
        ),
        (r"再按届时价格和风险预算制定分批买入方案", "再按届时价格和风险预算制定分批买入方案"),
        # For whom the prices behind the colon are meant. Without it they would hold for every shareholder.
        (
            r"[仅只]适用于没有独立长期仓位、全部持仓均属于本轮方案的账户[：:]触及"
            + LEVEL
            + r"美元卖出届时持仓的"
            + PERCENT,
            r"仅适用于全部持股都属于本轮方案的情形：触及\1美元卖出届时持股的\2",
        ),
        (r"想长期持有的(?:话)?", "若打算长期投资"),
        # How far a share may fall and how long it may take to come back is said of the share.
        (_FALL, r"股价可能从现价再跌\1"),
        (
            _FALL + r"、" + _YEARS + _NO_WAY_BACK + r"甚至永久损失[^，]{0,16}",
            r"股价可能从现价再跌\1，恢复可能需要\2，甚至无法恢复",
        ),
        (
            _FALL + r"、" + _YEARS + _NO_WAY_BACK + r"(?!甚至)[^，]{0,16}",
            r"股价可能从现价再跌\1，恢复可能需要\2",
        ),
        (
            _PERHAPS + r"(半年到一年|一年半|半年|[一两三]年|一两年|两三年)(?:内|都|也|仍)+" + _NO_WAY_BACK,
            r"股价恢复可能需要\1以上",
        ),
        (
            _PERHAPS + _YEARS + r"(?:" + _NO_WAY_BACK + r"|才能?" + _BACK + ")|回本可能(?:需)?要" + _YEARS,
            r"股价恢复可能需要\1\2",
        ),
        (r"(?:也|可能)*长期" + _NO_WAY_BACK, "股价可能长期难以恢复"),
        (r"(?:也)?是下跌前的密集成交区", "是此前交投密集的价位"),
        # What the plan watches at the company reads like the reader's own orders and payments.
        (r"经读者人工确认已持续损害盈利能力", "经人工确认已持续损害盈利能力"),
        (
            r"(或者[0-9]+月财报显示|就算业绩稿同时写明)担保开始实际赔付(、|或)大客户撤单",
            r"\1公司的担保开始实际赔付\2大客户取消订单",
        ),
        (
            r"(人工)?核对受限客户的应收余额、账龄、期后回款、坏账计提",
            r"\1核对受限客户的应收账款、账龄、期后回款和坏账计提",
        ),
        (
            r"立即人工重评实际提款、担保责任、损失追索顺序及与原有([0-9.]+亿美元)敞口的重叠情况",
            r"立即人工重评该融资的实际提款、英伟达的担保责任、损失追索顺序，以及与公司原有\1敞口的重叠情况",
        ),
        (
            r"(或)?公司明确芯片投入超出原预算并导致自由现金流持续转负且核心业务盈利无法覆盖新增投入",
            r"\1公司明确芯片投入超出原计划，导致自由现金流持续转负，核心业务盈利无法覆盖新增投入",
        ),
        (r"(或)?非中国客户的订单交付受到实质影响", r"\1非中国客户订单的交付受到实质影响"),
        (
            r"((?:立即)?(?:人工)?核查" + _AT_ISSUE + ")实际撤单(金额)?(" + _AT_ISSUE + ")",
            r"\1客户实际取消的订单\2\3",
        ),
        (
            r"核查毛利率能否达到([0-9.]+%)及实际回款是否改善",
            r"核查毛利率能否达到\1、客户回款是否改善",
        ),
        (
            r"英伟达有没有因此承担明显增加的赔付责任或遭遇实质撤单",
            "英伟达是否因此承担明显增加的赔付责任，或遇到客户取消订单",
        ),
        (
            r"(?:且(经人工复核)|并且)没有已确认的持续性减产和明显盈利损害",
            r"且\1未确认有持续性减产和明显盈利损害",
        ),
        (r"排除已确认的持续性减产和明显盈利损害后", "排除持续性减产和明显盈利损害后"),
        (
            r"且相应核对时股价高于" + LEVEL + r"美元、排除已确认的持续性减产和明显盈利损害",
            r"且核对时股价高于\1美元，未确认有持续性减产和明显盈利损害",
        ),
    )
)


# Open orders, shares and hedges a step takes for granted in passing. No rule would hide such a clause.
_WHEN = (
    r"((?:均|则|立即|同时)*(?:人工)?(?:确认|核实)后|同时|并"
    r"|(?:均|则)?在(?:(?:资料齐备|确认|披露)后的)?(?:首个|第一个|下一个)可操作的(?:美东)?[0-9]{1,2}[:：][0-9]{2})?"
)
_UNFILLED = r"(?:(?:还没有?|没有?|尚未|未)成交的?)"
OPEN_ORDERS = tuple(
    (re.compile(rule), copy)
    for rule, copy in (
        (
            _WHEN
            + r"(?:手动)?(?:撤销|撤掉|取消)(?:"
            + _UNFILLED
            + r"|两档|[0-9.]+(?:美元)?[和、][0-9.]+美元的?)?止盈单(?:、停止手动止盈)?",
            r"\1停止<by whom>止盈<plan>",
        ),
        (r"停止手动止盈", "停止手动止盈计划"),
        (r"保留底仓[和及]尚未执行的(?:两档)?人工止盈(?:安排)?", "维持人工止盈及底仓安排"),
        (r"保留尚未执行的(?:两档)?人工止盈(?:安排)?[和及]底仓", "维持人工止盈及底仓安排"),
        (r"保留尚未执行的(?:两档)?人工止盈(?:安排)?", "维持人工止盈安排"),
        (LEVEL + r"(?:美元)?(?:的)?(收盘)?止损(?:不变|照旧)", r"\2止损位仍是\1美元"),
        (
            r"确认后(手动)?退出本轮全部未受保护(?:的)?持仓",
            r"确认后，持有本轮买入且未受保护股票者全部\1退出",
        ),
        (
            r"即使(?:股价)?(?:已经?)?反弹也(手动)?退出本轮全部未受保护(?:的)?持仓",
            r"即使股价已反弹，持有本轮买入且未受保护股票者也全部\1退出",
        ),
        (
            r"(正式)?收盘价?不高于"
            + LEVEL
            + r"美元(?:即|时|则|就)?退出(?:届时)?全部未受保护(?:的)?(?:持仓|正股)(并终止本轮补仓)?",
            r"\1收盘不高于\2美元时，若有未受保护的股票，全部卖出<and end>",
        ),
        (r"卖出届时全部未受保护(?:的)?(?:持仓|正股)", "若有未受保护的股票，全部卖出"),
        (
            r"(?:另行)?撤销(?:尚)?未成交的" + LEVEL + r"美元买单(并终止本轮补仓)?",
            r"\1美元的买入计划取消<and end>",
        ),
        (r"均须另行撤销未成交的?买单", "剩余买入计划均须取消"),
        # What becomes of the levels the plan itself set for buying.
        (
            r"(否则)?撤掉" + LEVEL + r"美元(?:的)?挂单(?:（取消计划仓位的(?P<planned>[0-9]+%)）)?",
            r"\1\2美元的买入计划取消<planned>",
        ),
        (r"只保?留" + LEVEL + r"美元(?:那|那?一)档", r"只保留\1美元的买入计划"),
        (r"[只仅]保留" + LEVEL + r"美元一档等财报", r"只保留\1美元的买入计划，等财报"),
        (
            r"只保?留" + LEVEL + r"美元那(" + PERCENT[1:-1] + "|一半)",
            r"只保留\1美元的买入计划，占计划数量的\2",
        ),
        (r"止损仍(?:是|为|设在)" + LEVEL + "美元", r"止损位仍是\1美元"),
        (r"等([一二三四]季度)?财报", r"等\1财报"),
        (
            r"另行撤销(?:券商)?未成交的?买单(?P<consent>及本轮补仓预授权)?(?:并终止本轮补仓)?(?:计划)?",
            r"<end first>若有未成交的买单，另行撤销<consent>",
        ),
        (r"继续等" + LEVEL + r"美元补仓", r"加仓继续等\1美元"),
        (r"继续等" + LEVEL + r"美元比提高买价更合算", r"等回落到\1美元再买，比提高买价更合算"),
        (r"盘中触及再卖出届时剩余持仓的" + PERCENT, r"盘中触及时，若仍有持股，再卖出其中的\1"),
        (r"盘中触及即卖出届时全部持仓的" + PERCENT, r"盘中触及时，若有持股，即卖出其中的\1"),
        (r"保留其余仓位参与长期增长", "其余部分长期持有"),
        (r"继续持有前两批", "若持有前两批，可继续持有"),
        (
            r"剩余计划(?:买入)?仓位的" + PERCENT + r"用正股在" + LEVEL + r"美元限价买入",
            r"计划中尚未买入的部分，\1用股票在\2美元限价买入",
        ),
        (
            r"(任一成立|届时应|就)(均)?(优先)?人工核实后清仓并同步平掉看跌(：英伟达公司本身受到正式处罚"
            r"、被美国证券交易委员会（SEC）起诉、出口许可被撤销、历史财报需要重述、重大信用损失持续损害盈利能力)?",
            r"<if any>若有持股，<should>\2\3人工核实后全部退出\4",
        ),
        (r"任一成立即由看板核验原文和持仓", "任一成立即核实<looked up>"),
        (r"仅在第一档成交后", "仅在首档卖出成交后"),
        (
            r"随后首次触及此价时核对成交回执、剩余持仓及保护",
            "随后首次触及此价时核对成交结果、持股数量及对冲是否匹配",
        ),
        (r"成交后再次核对保护匹配情况及风险预算", "成交后再次核对对冲与持股是否匹配，并核对风险预算"),
        (
            r"成交后立即平掉不再对应完整一手正股的看跌并重算风险",
            "成交后，若看跌期权与持股不再匹配，立即平掉多余部分，并重算风险",
        ),
        (r"到价核对持仓归属、挂单及成交回执", "到价时核对分仓情况、委托和成交结果"),
        (
            r"仅在没有独立长期仓时建议手动卖出届时全部正股的" + PERCENT,
            r"仅在没有独立长期仓时，若有持股，建议手动卖出其中的\1",
        ),
        # The plan to build a position, and what it comes to for whoever did not follow it.
        (
            r"本轮建仓方案(?:确认)?启用后首次盘中触及或跌破" + LEVEL + "美元",
            r"建仓方案启用后，若盘中首次触及或跌破\1美元",
        ),
        (
            r"仅在本轮方案确认启用后首次触及或跌破" + LEVEL + "美元时启动复核",
            r"建仓方案启用后，若首次触及或跌破\1美元，启动复核",
        ),
        (r"本轮建仓方案(?:确认)?启用后", "建仓方案启用后"),
        (r"(首个可操作交易日美东[0-9:]+)核对成交[与和]保护情况", r"在\1核对成交和对冲情况"),
        (
            r"(首个可操作交易日美东[0-9:]+)核对成交、挂单和保护情况",
            r"在\1核对成交结果、委托和对冲是否匹配",
        ),
        (r"本轮建仓方案启用后、结束前", "建仓方案启用期间"),
        (
            r"仅从四季度财报或后续均线检查通过、读者确认启用本轮建仓方案的时刻起",
            "仅从四季度财报或后续均线检查通过并启用建仓方案起",
        ),
        (r"本轮建仓方案已结束", "建仓方案结束时"),
        (
            r"且从实际启用时刻至结束的完整盘中成交记录显示股价始终高于" + LEVEL + "美元",
            r"从启用到结束的完整盘中行情显示股价始终高于\1美元",
        ),
        (r"方案尚在执行时", "方案执行期间"),
        (r"(或)?本轮计划此前已被取消", r"\1本轮计划已不再有效"),
        (r"结束本轮计划", "本轮计划结束"),
        (r"已取消的计划不得因后续经营改善而恢复", "计划取消后不因后续经营改善而恢复"),
        (r"空仓不再启动(本轮计划)?", r"未持有者不再启动\1"),
        (r"空仓则不再买入", "未持有者不再买入"),
        (r"空仓则取消本轮建仓", "未持有者取消本轮建仓"),
        (
            r"再确认" + LEVEL + "和" + LEVEL + r"美元各买计划仓位的" + PERCENT,
            r"再确认在\1和\2美元各买入计划数量的\3",
        ),
        (r"不追涨也不提前卖出看跌期权", "不追涨，也不提前以卖出看跌期权代替买入"),
        (
            r"((?:美东[0-9:]+)?人工确认)" + LEVEL + "和" + LEVEL + r"美元各" + PERCENT + r"的正股限价买单",
            r"\1在\2和\3美元分两档限价买入，各占计划数量的\4",
        ),
        (
            "人工确认"
            + LEVEL
            + "和"
            + LEVEL
            + "美元各"
            + PERCENT
            + "的正股限价买单并启用"
            + LEVEL
            + "美元提醒",
            r"人工确认在\1和\2美元分两档限价买入，各占计划数量的\3，并启用\4美元提醒",
        ),
        (r"仅在到价时人工核实没有独立长期仓后", "仅在到价时人工核实没有独立长期仓后"),
        (LEVEL + "美元手动卖出届时全部正股的" + PERCENT, r"若有持股，\1美元手动卖出其中的\2"),
        (LEVEL + "美元手动卖完剩余正股", r"若仍有持股，\1美元手动卖出其余部分"),
        (
            "再排除无人驾驶重大经营损害后",
            "再排除无人驾驶重大经营损害后",
        ),
        (r"此后盘中成交价首次低于或等于" + LEVEL + "美元", r"此后盘中成交价首次不高于\1美元"),
        (
            r"(或者四季度整体毛利率不低于" + PERCENT + "但核对时)股价低于或等于" + LEVEL + "美元",
            r"\1市价不高于\3美元",
        ),
        (r"保留" + LEVEL + r"美元首批限价", r"首批限价\1美元"),
        (r"第二批放在基准情景下沿附近", "第二批的价位在基准情景下沿附近"),
        (r"保留进一步回调时的买入空间", "便于在进一步回调时买入"),
        # What is said of the company in the words for the reader's own orders and money.
        (
            r"(或)?(英伟达及相关客户正式资料证实)?受影响订单已由((?:其他)?合规客户)承接、(已?获必要许可[、或]恢复交付)"
            r"(或采购影响有限)?",
            r"\1\2\3已承接受影响的订单、\4\5",
        ),
        (r"撤单或停发拖累指引", "客户取消订单或停发拖累指引"),
        (
            r"(苹果[0-9]{4}财年第[一二三四]季度(?:单季)?合并财务报表披露的)毛利额除以净销售额(不?低于)"
            + PERCENT,
            r"\1毛利率\2\3",
        ),
        (r"出口限制引发的撤单及正式执法", "出口限制引发的客户取消订单及正式执法"),
        (r"远程算力许可门槛及云商实际撤单", "远程算力许可门槛及云商实际取消的订单"),
        (
            r"若此前确认新增停发、撤单或下调销售预期则立即复核",
            "若此前确认新增停发、客户取消订单或下调销售预期，则立即复核",
        ),
        (
            r"(且)?当事方确认相关芯片订单仍有效、尚未出现前项实质撤单或重大现金流负担",
            r"\1当事方确认相关芯片订单仍有效、尚未出现前项所述的客户取消订单或重大现金流负担",
        ),
        (r"新增投入仍可承受", "公司仍可承受新增投入"),
        (r"原预算已覆盖", "未超公司原预算"),
        (
            r"芯片厂投入是否超出原预算并导致自由现金流持续转负、核心业务盈利无法覆盖新增投入",
            "芯片厂投入是否超出公司原计划，导致自由现金流持续转负，核心业务盈利无法覆盖新增投入",
        ),
        (r"还是仍在原预算和经营承受能力之内", "还是仍在公司原计划和经营承受能力之内"),
        (
            r"(或)芯片投入超出原预算并导致自由现金流持续转负且核心业务盈利无法覆盖新增投入",
            r"\1芯片投入超出公司原计划，导致自由现金流持续转负，核心业务盈利无法覆盖新增投入",
        ),
        (
            r"(或正式披露确认电池问题造成持续减产并明显损害盈利)、芯片投入超预算导致(自由现金流持续转负且核心业务"
            r"盈利无法覆盖新增投入、无人驾驶系统性缺陷造成多地长期停运并显著推迟商业化中的任一情形)",
            r"\1、芯片投入超出公司原计划并导致\2",
        ),
        (
            r"(特斯拉正式公告、SEC文件或业绩说明明确奥斯汀研发芯片厂投入超出)此前同口径预算",
            r"\1公司此前同口径的投资计划",
        ),
        (r"以上任一成立均继续空仓", "以上任一成立时，未持有者都继续观望"),
        (r"平掉到期期权", "若有到期期权，平仓"),
        (r"处置到期看跌", "若有到期的看跌期权，予以处理"),
        (r"给余股挂" + LEVEL + "美元触价止损", r"若有持股，挂\1美元触价止损"),
        (r"立即办理续保", "若有看跌保护，立即办理续保"),
        (r"同步买[0-9]+月[0-9]+日保护", "同步买入看跌保护"),
        (r"(?:续保不能成交|无法续保)就卖清余股|未能买到保护就卖清", "若无法续保，全部卖出"),
        (r"可按到期计划整组退出", "可按到期计划一并退出"),
    )
)


def open_order(part: str) -> str | None:
    """The same step without the order it takes for granted."""
    text = part.strip()
    marks = REFS.search(text)
    suffix = marks[0] if marks else ""
    for rule, copy in OPEN_ORDERS:
        if match := rule.fullmatch(text.removesuffix(suffix)):
            return _worded(match, copy) + suffix
    return None


# Where nothing but steps to come is written. Elsewhere the same words can tell of a sale that is over.
_AHEAD = {"exit_condition", "then", "if_yes", "if_no", "if_unknown", "holders", "alternative"}


# To sell all that is left is a step for whoever has shares. A plan can speak of its own purchases only.
_LEAVE_ALL = re.compile(
    r"(?!.*(?:昨|前[天日]|已|曾|刚|此前|上[周月]))"
    r"(|.*?(?:后|时段|[日）]|[0-9][:：][0-9]{2})|.*?(?=并))(?:并|再|就|则)?([都均])?(立即)?(手动)?"
    r"(?:退出|卖出|卖掉|清掉)(?:(本轮)|剩下的)?全部(?:剩余)?(?:正股|持股|持仓)(?:$|并((?:撤销|取消).+))"
)
_CANCEL = re.compile(r"撤销(剩余|相关|(?:尚未|还没|未)成交)的?(买单|委托|挂单)")


def _besides(step: str) -> str:
    """The rest of a step that also sells everything. It is due with or without shares."""
    if order := _CANCEL.fullmatch(step):
        kind = order[1] if order[1] in ("剩余", "相关") else "未成交的"
        return f"，若有{kind}{order[2]}，撤销"
    return "，无论有无持股，都" + step


def leaving(part: str, field: str = "") -> str:
    """Put "sell everything" as a condition where it is still to come. A sale that is over stays as it is."""

    def conditional(match: re.Match) -> str:
        lead, both, now, by_hand, this_plan, step = match.groups("")
        due = ("，" if lead else "") + ("持有本轮买入股票者" if this_plan else "若有持股，")
        due = lead + due + ("均" if both else "") + now
        due += by_hand + "退出该部分" if this_plan else "全部" + by_hand + "退出"
        return due + (_besides(step) if step else "")

    if field in _AHEAD or re.search(r"首个|第一个|届时|复核", part):
        return _LEAVE_ALL.sub(conditional, part, count=1) if _LEAVE_ALL.match(part) else part
    return part


# A condition these rules put in is one of its own step. Whatever else the plan asks for is due regardless.
_ORDERS = (
    r"若有(?:未成交的|仍然有效的)?(?:加仓买单|加仓单|买入挂单|买单|卖单|挂单)，"
    r"(?:(?:全部|另行)?撤销(?:，如有补仓的预先授权，一并撤销)?|可维持原安排|可按原安排|可保留)"
)
_ADDED = r"若在[^，。；]{1,8}后加仓，卖出该部分"
_HEDGE = (
    r"若有(?:看跌保护|相应期权)，可(?:保留|继续持有)|若有看跌期权，卖出平仓，价值过低卖不出去时可任其作废"
    r"|若有持股，可保留原(?:人工)?止盈安排|若持有前两批，可继续持有"
)
_UNPROTECTED = r"若有未受保护的股票，全部(?:卖出|退出)"
_SOLD_ALL = (
    r"若有持股，均?(?:立即)?全部(?:手动)?退出|持有本轮买入股票者均?(?:立即)?(?:手动)?退出该部分"
    rf"|{_UNPROTECTED}"
)
_MARKS = r"(?:\[[^\[\]]{1,24}\])*"
_CONFINED = tuple(
    (re.compile(rule), copy)
    for rule, copy in (
        (
            rf"((?:{_ORDERS}|{_ADDED}){_MARKS})[，、](?:并|再)?(?=卖出|减持|将?总(?:仓位|持股))",
            r"\1，若有持股，",
        ),
        (
            rf"((?:{_SOLD_ALL}){_MARKS})，(?=(?:取消|撤销|终止)[^，。；]*(?:买|建仓|补仓|加仓|委托|计划))",
            r"\1，无论有无持股，都",
        ),
        # The purchases the plan still had in mind end with the same trigger, whoever holds what.
        (rf"({_UNPROTECTED}{_MARKS})，([^，。；]*买入计划取消(?:，终止本轮补仓)?)", r"\2，\1"),
        (rf"((?:{_SOLD_ALL}){_MARKS})，([^，。；]*买入计划)取消", r"\1，\2不论有无持股都取消"),
        (rf"((?:{_SOLD_ALL}){_MARKS})，(?=另行撤销)", r"\1，无论有无持股，都"),
        (
            rf"((?:{_ORDERS}|{_ADDED}|{_HEDGE}){_MARKS})[，、](?!若|如有|如果|无论|(?<=另行撤销，)不等)(?:并且|并|且)?",
            r"\1；",
        ),
        (r"(若有看跌保护)，(到期前[^，。；]*跌破[^，。；]*，或者?)", r"\1且\2"),
        # Once in a sentence is enough. To hold the option is something else.
        (r"(若持有(?=[，且]|[^，。；]*股票)[^。；]*?)，若有持股，", r"\1，"),
        (r"(若有持股，[^，。；]*核[实对][^，。；]*(?:，停止分批止盈)?)，若有持股，", r"\1，"),
        (r"(若持有[^，。；]*)，持有者可继续", r"\1，可继续"),
        (r"(若[^，。；]*前持股仍是计划规定的数量)，若有(相应看跌期权，)", r"\1且有\2"),
        (r"(若对冲仍与持股匹配)，若使用期权对冲，", r"\1，"),
        # The orders are called off first, whether or not the sale behind them says so again.
        (r"(先全部撤销，若已按本次事件的计划买入股票，)(?=全部卖出)", r"\1再"),
        (r"(若[^，。；]*仍)有持股，若有(相应看跌期权)，", r"\1同时持有股票和\2，"),
    )
)


def confined(text: str, original: str = "") -> str:
    """Keep the conditions these rules put in to the step they were written for.

    The analyst asks for several steps in a row. "If there are open orders, cancel them, sell half" would
    make the sale depend on the orders.
    """
    text = re.sub(r"停止分批止盈(?=，停止(?:分批|手动)止盈)，", "", text)
    for rule, copy in _CONFINED:
        text = rule.sub(
            lambda match, copy=copy: match[0] if match[0] in original else match.expand(copy), text
        )
    return text


# What a wording says only where its source does. The mark keeps the place.
_IF_SAID = (
    ("by hand", "手动", "手动"),
    ("in person", "人工", "人工"),
    ("maybe", "考虑", "考虑"),
    ("what", "持仓和保护", "持股和对冲情况"),
    ("instead", "（替换", r"（替换\4美元那一档"),
    ("and end", "终止本轮补仓", "，终止本轮补仓"),
    ("end first", "终止本轮补仓", "终止本轮补仓，"),
    ("consent", "补仓预授权", "，如有补仓的预先授权，一并撤销"),
    ("near", "美元附近", "在计划价位附近"),
    ("slip", "成交价可能低于", "，成交价可能更低"),
    ("after", "美元收盘后的", r"\1美元收盘后的"),
    ("restated", "宣布重述", "因宣布重述"),
    ("should", "^届时应", "应"),
)


# Which part of a holding is meant, what of it a hedge covers and how much of it can be sold are questions of
# their own. The size of the holding answers none of them.
_EVIDENCE = re.compile(
    r"核[实对验](?!(?:交易|短线|长期|分)?(?:底|持)?仓|持股|仓位)"
    r"(?:(执法文件|重述原文|原文|持续损失|(?:全退|退出)条件|退出依据|持续损害盈利能力的依据)(?=[、和与及]))?"
)


def _looked_up(source: str) -> str:
    """What a plan asks to look up before a sale, as far as it names it."""
    evidence = _EVIDENCE.search(source)
    parts = [
        (evidence[1] or "依据").replace("全退", "全部退出的") if evidence else "",
        "分仓情况" if re.search("交易仓|短线仓|分仓", source) else "持股",
    ]
    if re.search("保护|期权覆盖", source):
        parts.append(("有效" if "有效" in source else "") + "对冲" + ("范围" if "范围" in source else ""))
    if re.search("挂单|委托", source):
        parts.append("委托")
    if "可卖" in source:
        parts.append("实际可卖的股数")
    *others, last = filter(None, parts)
    told = "和".join(filter(None, ("、".join(others), last)))
    told += "" if re.search("情况$|股数$", told) else "情况"
    return told + ("，并核对风险预算" if "风险预算" in source else "")


def _worded(match: re.Match, copy: str) -> str:
    """The wording with the time and order of the step where the source has them, and who takes it."""
    source, said = match[0], match.groupdict("")
    told = {mark: words if re.search(sign, source) else "" for mark, sign, words in _IF_SAID}
    for name in ("act", "then"):
        told[name] = "".join(re.findall(f"{_DUE}|[先再均]", said.get(name, "")))
    once = said.get("once", "")
    per = "同一事项" if "同一事项" in once else "所有节点合计" if "合计" in once else ""
    told["once"] = f"（{per}只减一次）" if once else ""
    told["if any"] = {"任": "任一成立时，", "届": "届时，"}.get(source[0], "")
    told["by whom"], told["plan"] = ("手动", "计划") if "停止手动止盈" in source else ("分批", "")
    told["looked up"] = _looked_up(source)
    told["planned"] = f"（占计划数量的{said['planned']}）" if said.get("planned") else ""
    tranche = f"其中{said['tranche']}美元一档" if said.get("tranche") else ""
    told["or a put"] = f"，{tranche}也可改为按计划指定的行权价卖出看跌期权" if "看跌" in source else ""
    for mark, words in told.items():
        copy = copy.replace(f"<{mark}>", words)
    return match.expand(copy)


def planned_step(part: str, field: str = "") -> str | None:
    """The wording for a step that has to go because it takes for granted what the reader has."""
    text = re.sub(r"\[(?:[nr][0-9]+|(?:d:)?[a-z_]+)\]", "", part).strip()
    # A reference to the reader's records can be all that hides a clause. Its wording goes without one.
    for rule, copy in (*STEPS, *OPEN_ORDERS):
        if match := rule.fullmatch(text):
            return _worded(match, copy)
    if field in _AHEAD and re.fullmatch(_SOLD, text):
        return "若有持股，全部卖出"
    return None


# What a plan does together with an exit. Told beside the exit it takes the whole sentence down with it, and
# an exit without it would pass for all of the step. So it gets a sentence of its own, as have the orders
# behind a take-profit or a purchase that the wording only calls off.
_SALES_FIRST = "若有未成交的止盈单，退出前先撤销"
_SALES_TOO = "若有未成交的止盈单，一并撤销"
_HEDGE_TOO = "若使用期权对冲，退出时一并平仓"
_BIDS_TOO = "取消的买入计划如有未成交委托，一并撤销"
ALONGSIDE = frozenset(
    "；".join(filter(None, steps)) + "。"
    for steps in product(("", _SALES_FIRST, _SALES_TOO), ("", _HEDGE_TOO), ("", _BIDS_TOO))
    if any(steps)
)
_LEAVES = re.compile(r"若有持股，[^，。；]*全部(?:手动)?(?:退出|卖出)")
_HEDGE_GOES = re.compile(r"平掉(?:仍持有的|已持有的|现有|已有|对应)?(?:的)?(?:保护性)?(?:看跌|保护)")
_HEDGE_STEP = "若有相应看跌期权，一并平掉"
_SALES_GO = re.compile(r"(?:撤[销掉]|取消)[^，。；]{0,16}止盈单")
_ALL_GO = re.compile(r"(?:退出|卖出|卖掉|清掉)[^，。；]{0,4}(?:全部|剩余)|清仓|卖清")


_LEFT_OVER = re.compile(r"\s*(?:(?:剩下|余下|剩余|其余)的?|给?(?:原仓)?余[股仓])")
_KEPT = re.compile(r"若有持股，(?=(?:按|挂|止损位仍是)[0-9.]+美元(?:收盘|触价)?(?:止损)?$)")


def left_over(tokens: list[str], output: list[str]) -> list[str]:
    """The stop named behind the sale of a part is for the shares that the sale leaves."""
    shown: list[str] = []
    for token, copy in zip(tokens, output, strict=True):
        if copy != token and _LEFT_OVER.match(token):
            before = re.split(r"[。！？!?\n]", "".join(shown))[-1]
            if re.search(r"(?:卖[出掉]|减持)(?![^，。；]*全部)", before):
                copy = _KEPT.sub("余股", copy).replace("余股止损位", "余股的止损位")
        shown.append(copy)
    return shown


def with_exit(steps: list[tuple[str, str]]) -> tuple[str, int | None]:
    """What a sentence asks for that its wording leaves out, and the step of it that is told on its own.

    ``steps`` are the clauses of the sentence with what is shown of each, nothing where a clause is hidden.
    To call off a sale or a purchase is not yet to cancel the order.
    """
    shown = "，".join(copy for _, copy in steps)
    leaves = hedge = sales = bids = False
    apart = None
    for i, (said, copy) in enumerate(steps):
        if copy in (said, ""):
            continue
        sales |= bool(_SALES_GO.search(said))
        bids |= "买入计划取消" in copy and "撤" in said
        if copy == _HEDGE_STEP and leaves:
            hedge, apart = True, i
        elif _LEAVES.search(copy):
            leaves = True
            hedge |= bool(_HEDGE_GOES.search(said)) and not re.search("平掉|平仓", copy)
    more = []
    if sales and not _SALES_GO.search(shown):
        words = "，".join(said for said, _ in steps)
        cancels = _SALES_GO.search(words)
        more.append(_SALES_FIRST if cancels and _ALL_GO.search(words, cancels.end()) else _SALES_TOO)
    return "；".join(more + [_HEDGE_TOO] * hedge + [_BIDS_TOO] * bids), apart


def _exit_branches(text: str, original: str) -> str:
    """Recover a lost comparison only when both thresholds agree.

    Compare the source locally. No matched strings from it are emitted. The
    two exit branches may be in either order and may reference a private put.
    A generic trigger need not be the strike.
    """
    if not re.search("平掉期权|可平仓|一并卖出", text):
        return text
    number = r"([0-9.]+)(?:美元)?"
    strikes = re.findall(r"行权价(?:为|是)?\s*" + number, original)
    lows = re.findall(r"低于" + number + r"，股票和期权一起卖", original)
    highs = re.findall(r"高于" + number + r"，(?:就)?平掉期权", original)
    inclusive = re.findall(r"股价在" + number + r"以上，就平掉期权", original)
    if not (highs or inclusive) or len(set(strikes + highs + lows + inclusive)) != 1:
        return text
    boundary = "行权价" if strikes else "相应触发价"
    if lows:
        # The source introducing the condition may also have contained the
        # account's expiry or size and been removed in the earlier clause pass.
        text = re.sub(
            r"(?:低于[0-9.]+(?:美元)?，)?若同时持有股票和相应期权，一并卖出",
            "若股价低于" + boundary + "且同时持有股票和相应期权，一并卖出",
            text,
        )
    relation = "不低于" if inclusive and not highs else "高于"
    if lows or inclusive:
        text = re.sub(
            r"高于[0-9.]+(?:美元)?，平掉期权|就平掉期权",
            "若持有对应期权且股价" + relation + boundary + "，平掉期权",
            text,
        )
    return text


def neutral_terms(text: str, original: str = "") -> str:
    # A redacted parenthesis may leave its last figure detached from any
    # subject or unit. Never turn that orphan into a price or share count.
    text = re.sub(r"，这次[0-9.]+）(?=。|$)", "", text)
    text = text.replace("（先卖一半。", "，先卖一半。").replace("，不叠加）。", "，不叠加。")
    # Not to add to an order says that there is one.
    text = re.sub(r"(?<=若挂过单，先核实成交情况，用新单替换)(?:而不是|，不要)叠加", "，避免重复", text)
    if "股价跳空" in text and re.search(r"股价跳空，亏损会(?:远)?超(?:过)?止损", original):
        text = text.replace("股价跳空。", "股价跳空，损失可能超过按止损位估算的水平。")
    text = _exit_branches(text, original)
    if "看跌期权" in original:
        # Removing the position and expiry can strand a date and connect two
        # independent risks. Restore only the public comparison, never a date,
        # strike, size or projected fill from the unredacted paragraph.
        if re.search(
            r"[0-9]+月[0-9]+日前，[零一二三四五六七八九十百两0-9]+张行权价[0-9.]+的看跌期权托住[0-9]+股",
            original,
        ):
            text = re.sub(r"(?<!\d)[0-9]+月[0-9]+日前。期间要看", "可用看跌期权对冲下跌风险。期间要看", text)
        if re.search(
            r"还没交，再买[零一二三四五六七八九十百两0-9]+张[0-9]+月[0-9]+日到期的看跌期权，盖住", original
        ):
            text = text.replace("还没交，盖住", "还没交，可考虑续买看跌期权，覆盖")
    if "公布议息结果，那时还在交易时段" in original and "可能把止损打穿的，是收盘后或隔夜" in original:
        text = text.replace(
            "公布议息结果，是收盘后或隔夜",
            "公布议息结果，届时仍在交易。可能导致成交价低于止损位的是收盘后或隔夜",
        )
    if re.search(r"挂单|单子|买单|卖单|委托|减过", text):
        # A proposed limit, percentage or trigger is part of the plan.
        # Neither an open order nor its execution history is a premise.
        text = re.sub(
            r"(?:不必|不用|无需)(?:改|改动|变更|修改)(?:目前的?|当前的?)?挂单",
            "如有挂单，可维持原安排",
            text,
        )
        text = re.sub(r"(?:的)?(?:单子|挂单)(?:维持原样|保持不变|照旧|维持不变)", "的计划条件不变", text)
        text = re.sub(
            r"(?:所有|各项)(?:挂单价位|挂单)(和节点)?都?(?:还没|没有|未)触发",
            r"计划中的价位\1均未触发",
            text,
        )
        text = re.sub(r"用来替换([0-9.]+)(?:美元)?的挂单", r"替换\1美元那一档", text)
        text = text.replace("按挂单执行即可", "如有挂单，可按原安排执行")
        text = text.replace("已经减过的不再卖", "同一部分只卖一次")
    if not re.search(r"保护|看跌|期权|持仓|续买|预算|平掉|续保|行权|用它们挡住", text):
        return text
    text = re.sub(
        r"高于[0-9.]+(?:美元)?，平掉期权",
        "若持有对应期权且股价高于相应触发价，平掉期权",
        text,
    )
    text = re.sub(
        r"低于[0-9.]+(?:美元)?，若同时持有股票和相应期权，",
        "若股价低于相应触发价且同时持有股票和相应期权，",
        text,
    )
    text = re.sub(
        r"不因盘中跌破[0-9.]+美元拆掉保护",
        "若有保护性期权，不因盘中短暂跌破计划价位就解除保护",
        text,
    )
    text = re.sub(r"[；，]若(?:完整持仓和保护|保护和完整持仓)仍在(?=[。，；]|$)", "", text)
    text = re.sub(
        r"(?:^|(?<=[。；，：\n]))(或者?)?(?:[0-9]+月[0-9]+日)?(?:看跌)?期权到期"
        r"(?=[前后](?:，|[^，。；]{0,10}(?:跌破|触及|守住|波动大|止损|卖)))",
        r"\1若有看跌保护，到期",
        text,
    )
    for old, new in (
        ("看跌期权仍然深度价内", "若持有深度实值的看跌期权"),
        ("行权的安排不受影响", "如有行权计划，可维持原安排"),
        ("用它们挡住", "可考虑用期权对冲"),
        ("保护期内不挂自动止损", "若有看跌保护，保障期间不挂自动止损"),
        ("期权到期前，收盘跌破", "若有看跌保护，在其有效期内收盘跌破"),
        ("就平掉期权", "若持有相应期权，平仓"),
        ("不构成提前拆掉保护的理由", "若有保护，无需因此提前解除"),
        ("也不因一条快讯提前拆掉保护", "若有保护，不因一条快讯提前解除"),
        ("因此不拆保护去押反弹", "若有保护，不为押注反弹而解除"),
        ("拆掉保护后，历史压力参照", "在没有对冲的情形下，历史压力参照"),
        ("就续买保护", "若持有相关保护，续保"),
        ("它把最坏情况限制在预算之内", "它可以限制最坏情况下的损失"),
    ):
        text = text.replace(old, new)
    return text
