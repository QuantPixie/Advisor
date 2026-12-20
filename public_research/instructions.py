"""Keep directions for a hypothetical holder without stating that a hedge exists.

Account-dependent terms are removed. Public price targets, checkpoints
and the terms of proposed trades are separate public fields. No words from
a rejected clause (including times, prices or account figures) are inserted.
"""

from __future__ import annotations

import re

# Only a complete prospective instruction can expose a *proposed* price or
# fraction. Never reuse a quantity, fill level, limit on the reader's funds,
# personal entry preference, past date or private source reference.
LEVEL = r"([1-9]\d{0,5}(?:\.\d{1,4})?)"
PERCENT = r"((?:[1-9]\d?(?:\.\d+)?|100)%)"
ON_TOUCH = r"首次触及" + LEVEL + r"美元(经看板核对后)?手动卖出届时持仓的" + PERCENT
AFTER_FIRST = r"第一档成交后再首次触及" + LEVEL + r"美元手动卖出剩余持仓的" + PERCENT
PROPOSALS = (
    (ON_TOUCH, r"首次触及\1美元时，\2手动卖出届时所持股份的\3"),
    (AFTER_FIRST, r"若首档卖出成交，此后首次触及\1美元时手动卖出余股的\2"),
    (
        r"盘中触及" + LEVEL + r"、" + LEVEL + r"美元(?:时分别|各)卖出届时持仓的" + PERCENT,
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
    (r"本次待买仓位(?:全部|的100%)用正股在" + LEVEL + r"美元限价买入", r"如需加仓，可在\1美元限价买入股票"),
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


def option_instructions(original: str) -> str | None:
    """Recover conditional instructions lost when a premise carries private details."""
    if not re.search(r"看跌|交股|行权|到期期权|交割|交收", original):
        return None
    actions: list[str] = []
    auto = re.search(r"自动行权", original) and re.search(r"交出|交股|交割", original)
    paired = re.search(r"成对|配对|整组|两腿|余股与|交割、保证金", original)
    compare = re.search(r"股价低于|看股价|股价在|股价不高于|股价≤", original)
    if re.search(r"不加仓|不要加仓", original):
        actions.append("不加仓")
    if paired and re.search(r"时限|截止|保证金及指令", original):
        actions.append("若持有相关期权，先向券商核实交割要求和指令截止时间")
        if "不高于" in original or "≤" in original or "整组退出" in original:
            actions.append("若到期时股价不高于行权价，正股与期权一并退出")
        if re.search(r"净额|行权更划算|交股所得", original):
            actions.append("实值时比较组合平仓与行权交股的净额，选择收益较高的方式")
        if re.search(r"不再另卖|不另卖|不重复", original):
            actions.append("选择交股时不另卖同一批股票")
        if re.search(r"平值|恰好", original):
            actions.append("平值时主动处理，不依赖自动行权")
        if "不折价" in original or "勿按标价" in original:
            actions.append("避免按低于内在价值的价格单独卖出看跌期权")
        if (
            re.search(r"保护|续保", original)
            and "高于" in original
            and re.search("否则|无法|才留|只留", original)
        ):
            actions.append("若股价高于行权价，仅在所需保护生效后继续持股，否则退出")
    elif auto and re.search(
        r"实值|会自动行权|让.+自动行权|按.{0,12}收盘价自动行权|在到期.{0,10}自动行权", original
    ):
        actions.append("若同时持有股票和相应的实值看跌期权，可按合约规则通过自动行权交股")
        if re.search(r"内在价值|低于.*行权|少拿", original):
            actions.append("不要按低于内在价值的报价单独卖出看跌期权")
        elif re.search(r"不卖看跌|不卖正股|不用卖|不必卖|不要.{0,13}卖(?:掉)?看跌", original):
            actions.append("避免单独卖出其中一项")
        if re.search(r"回到|站上|涨到|高于", original) and "市价卖" in original:
            actions.append("若到期前股价回到行权价以上，则按计划以市价卖出对应股票")
        if "等季报" in original:
            actions.append("不在失去保护的情况下持股等待季报")
        if re.search(r"分两档接回|分两档买回", original):
            actions.append("若要重新买入，可分两档安排")
        if "止损" in original:
            actions.append(
                "若仍有股票，遵守计划中的" + ("收盘" if "收盘止损" in original else "") + "止损条件"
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
            actions.append("若持有相应看跌保护，期间不因盘中波动提前退出")
        if re.search(r"若.*未交|错过原期限|确认迟交|未按原期限", original) and re.search(
            r"开盘|减半|减持", original
        ):
            actions.append("若季报迟交，开盘减持并同步减少相应保护")
        if "重大问题" in original and re.search(r"成对清仓|全平|全部成对", original):
            actions.append("若确认重大问题，股票与期权一并退出")
        if "短买" in original or "新增股" in original:
            if "按时" in original and "保证金" in original:
                actions.append("短线买入须满足按时申报、正文复核通过和保证金充足等前提")
            if re.search("卖清新增股|新增股.*卖完", original):
                actions.append("短线新增部分按计划提前卖出")
        if "不高于" in original or "≤" in original:
            actions.append("若持有相应期权，到期前股价不高于行权价时，股票和期权一并退出")
        elif re.search("低于|跌破|以下", original):
            actions.append("若持有相应期权，到期前股价低于行权价时，股票和期权一并退出")
        else:
            actions.append("若持有相应期权，到期前对照行权价判断是否同时卖出股票和期权")
        if "高于" in original or "以上" in original:
            actions.append("若股价高于行权价，平掉期权，并为股票设置止损")
        if re.search(r"仍未交|仍未提交|季报未交", original):
            if re.search(r"才留|须|否则退出", original):
                actions.append("季报仍未提交时，只有后续保护生效才继续持股")
            elif re.search("续上|保护延到|续保", original):
                actions.append("若季报仍未提交，考虑延长保护期限")
        if re.search(r"迟交或有重大问题", original):
            actions.append("若季报迟交或存在重大问题，先减持")
    else:
        return None
    return "。".join(actions) + "。"


def shareholder_advice(original: str) -> str | None:
    # Do not reduce a paragraph with a private premise to a dangling "otherwise sell".
    if text := option_instructions(original):
        return text
    if re.search(r"预设规则", original) and re.search(r"卖出全部.{1,12}股", original) and "成本" in original:
        actions = ["若仍有持股，按预设规则全部卖出"]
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
        if "续保" in original:
            actions.append("如有与持股匹配的保护，可在到期前复核是否需要续保")
        if re.search(r"没有全退条件|未触发全退条件", original):
            steps = [
                step
                for part in re.split(r"[，。；]", original)
                if "首次触及" in part and (step := proposal(part))
            ]
            if len(steps) == 2:
                actions.extend(["若未触发全部退出的条件，" + steps[0], steps[1], "其余部分长期持有"])
            else:
                actions.append("未触发全部退出的条件时，按计划分档人工核对并卖出，保留长期部分")
        elif "全退" in original or "退出条件" in original:
            actions.append("若满足全部退出的条件，应优先执行")
        if re.search("不再匹配|多余", original) and "平掉" in original:
            actions.append("若减仓后看跌期权与持股不再匹配，在下一交易时段平掉多余部分")
        if "券商限制" in original:
            actions.append("临近到期时在券商截止前处理")
        if "不预授权" in original:
            actions.append("卖出前逐笔核实，不提前授权")
        if actions:
            return "。".join(actions) + "。"
    if re.search(r"卖出.{1,13}股|卖.{1,8}股", original) and re.search(r"买.{0,8}张.*看跌", original):
        actions = []
        if "核对" in original:
            actions.append("先核对持股和挂单")
        if re.search("今天收盘前卖|收盘前卖出", original):
            actions.append("若持有，收盘前减持部分股份")
        elif "现在就卖出" in original or "今天卖出" in original:
            actions.append("若持有，当日减持部分股份")
        else:
            return None
        actions.append("可用看跌期权保护其余股票" + ("，期限覆盖听证" if "听证" in original else ""))
        if "买卖价中间" in original:
            actions.append("限价参考买卖报价中点，并遵守价格上限")
        if "触及就卖" in original:
            actions.append("触及止损价则卖出")
        if "当天把看跌" in original:
            actions.append("若持股不足以匹配期权，当天卖出对应看跌期权")
        if "重新挂" in original:
            actions.append("保护期间撤下对应止损，期权平仓后重新设置")
        if "止盈" in original:
            actions.append("按计划分批止盈")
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
        return "如已按计划挂单，可等待成交"
    if re.fullmatch(r"趁期权还在、先卖一半", text):
        return "若有期权保护，可在其有效期内先减持一半"
    if re.fullmatch(r"才为剩余整手股票续买[0-9]+月[0-9]+日保护：[0-9]+日到期档盖不到当晚", text):
        return "才考虑续保，须符合整手要求，保护期限须覆盖当晚"
    if re.fullmatch(r"(?:[0-9]+[）)])?[0-9.]+(?:美元)?减仓：赞同", text):
        return "若持有，可考虑按计划减仓"
    if re.fullmatch(r"腾出额度再谈低吸", text):
        return "满足资金条件后，再考虑逢低买入"
    return None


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
            "若持有对应期权且股价" + relation + boundary + "，可平掉期权",
            text,
        )
    return text


def neutral_terms(text: str, original: str = "") -> str:
    # A redacted parenthesis may leave its last figure detached from any
    # subject or unit. Never turn that orphan into a price or share count.
    text = re.sub(r"，这次[0-9.]+）(?=。|$)", "", text)
    text = text.replace("（先卖一半。", "，先卖一半。").replace("，不叠加）。", "，不叠加。")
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
        text = re.sub(r"用来替换[0-9.]+(?:美元)?的挂单", "如有对应挂单，可改用此方案", text)
        text = text.replace("按挂单执行即可", "如有挂单，可按原安排执行")
        text = text.replace("已经减过的不再卖", "同一部分只卖一次")
    if not re.search(r"保护|看跌|期权|持仓|续买|预算|平掉|续保|行权|用它们挡住", text):
        return text
    text = re.sub(
        r"高于[0-9.]+(?:美元)?，平掉期权",
        "若持有对应期权且股价高于相应触发价，可平掉期权",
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
    for old, new in (
        ("看跌期权仍然深度价内", "若持有深度实值的看跌期权"),
        ("行权的安排不受影响", "如有行权计划，可维持原安排"),
        ("用它们挡住", "可考虑用期权对冲"),
        ("保护期内不挂自动止损", "若有看跌保护，保障期间不挂自动止损"),
        ("期权到期前，收盘跌破", "若有看跌保护，在其有效期内收盘跌破"),
        ("就平掉期权", "若持有相应期权，可平仓"),
        ("不构成提前拆掉保护的理由", "若有保护，无需因此提前解除"),
        ("也不因一条快讯提前拆掉保护", "若有保护，不因一条快讯提前解除"),
        ("因此不拆保护去押反弹", "若有保护，不为押注反弹而解除"),
        ("拆掉保护后，历史压力参照", "在没有对冲的情形下，历史压力参照"),
        ("就续买保护", "若持有相关保护，可考虑续保"),
        ("它把最坏情况限制在预算之内", "它可以限制最坏情况下的损失"),
    ):
        text = text.replace(old, new)
    return text
