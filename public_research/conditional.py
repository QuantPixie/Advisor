"""Conditional display copy for actions whose premise had to be withheld.

These are directions inside a hypothetical outcome, never receipts. A rule
may select fixed copy, but cannot copy a match, a date, a quantity or even
one word of the rejected sentence. No snippet is invented for a quotation.
"""

from __future__ import annotations

import re

from .instructions import AT, option_instructions


def conditional_context(field: str, text: str, source: str) -> str:
    """An isolated clause after redaction must not read as a trade receipt.

    Use the source to recognize a hypothetical comparison. Never insert
    a match from it. Retain public event dates but remove protection dates.
    """
    if field == "claim" and text.rstrip("。") == "股票先卖掉而期权没平仓":
        if "期权覆盖的股数就会超过实际持股" in source:
            return "若先卖出股票而未同步平仓，期权覆盖的股数可能超过剩余持股。"
        return "若先卖出股票而未平掉相应期权，须核对两者是否匹配。"
    if field == "opinion":
        text = text.replace(
            "撤开盘砍半是对的，但到期降险应落实为行权平仓",
            "取消开盘时减半的提议是合理的。若有相应期权，可在到期时通过行权平仓降险",
        )
        text = re.sub(
            r"保护周[一二三四五]失效，事件在(周[一二三四五])。查不清就周[一二三四五]午前直接提交行权。",
            r"若期权保护早于\1的事件到期，需留意保护空档。"
            rf"若无法核实相关安排，可{AT}前直接提交行权指令。",
            text,
        )
    return text


def consequence(text: str) -> str | None:
    if (
        "不等自动行权" in text
        and re.search("等于[0-9.]+美元|[0-9.]+美元整", text)
        and re.search("一并平仓|一起平掉", text)
    ):
        added = "若有新增持股，先确认该部分已经卖清。" if "新增股" in text else ""
        orders = "如有剩余委托，撤销。" if "撤余单" in text else ""
        if "确认两边成交" in text:
            orders = "核对两边成交" + ("，如有此前的卖单，撤销。" if "旧卖单" in text else "。")
        return (
            f"等于行权价也按此处理。{added}若同时持有股票和对应期权，一并平仓。{orders}"
            "主动处理，避免依赖自动行权。"
        )
    if "自动行权" in text and "交出" in text and "看跌" in text and text.startswith("不"):
        result = option_instructions(text)
        if result and "自动行权" in result:
            if "可以改成卖出" in text and "看跌" in text:
                result += "如需再买入，可考虑在相应价位改用卖出看跌期权。"
            elif "等" in text and "买单" in text:
                result += "若另有计划中的买单，可等待成交。"
            return result
    if text.startswith("撤掉没成交的") and "收盘止损" in text and "最终交出" in text:
        return "撤销相应未成交买单。若订单成交，按计划的收盘止损持有，等待最终季报。"
    if text.startswith("在当天") and "按市价卖出全部持股" in text and "止盈单" in text:
        return "若持有股票，当天按计划时间以市价卖清，并撤销相应止盈单。"
    if text.startswith("在电话会后首个交易日卖出全部") and "撤销" in text:
        sold = "在电话会后首个交易日，若持有股票，全部卖出" + ("，不等反弹" if "不等反弹" in text else "")
        ended = "终止本轮补仓。" if "终止本轮补仓" in text else ""
        return sold + "，若有未成交的买单，撤销。" + ended
    if text.startswith("剩余持仓全部卖出"):
        return "若还有持股，全部卖出" + ("，若有相应期权，一并平仓。" if "期权一并平仓" in text else "。")
    if text.startswith("按原计划继续") and "挂单都不动" in text:
        return "按原计划继续。如有相关挂单，可保持不变。"
    if "开盘" in text and "股全部卖出" in text and "看跌期权一并卖出" in text:
        return "在计划指定交易日开盘时，若同时持有股票和相应看跌期权，一并卖出。"
    if text.startswith("保留余股和现有保护") and "不用" in text and "续保" in text:
        return "如果持有股票和相应保护，可保留至判断时点。无需为补交窗口续保。"
    if text.startswith("不下移") and "止损" in text and "平掉" in text:
        return "不下移止损。若触发，按实际成交价退出，如有相应保护性期权一并平仓。"
    if text.startswith("撤掉所有未成交买单") and "不再摊低成本" in text:
        return "如有未成交买单，全部撤销。若有持股，维持止损，不再摊低成本。"
    if text.startswith("首个可交易时段") and "已清仓" in text and "保护" in text:
        return "若有余股，在首个可交易时段卖清，并平掉相应保护。若已退出，不重复操作。"
    if text.startswith("主动成对平掉") and "不等券商" in text:
        return "如有股票和相应期权，主动成对平仓，再核对账户余量，不等待券商强制处理其中一边。"
    if "折价交股" in text and "若已知季报不过关" in text:
        least = "先至少卖出计划指定的数量" if "先卖至少" in text else "先减仓"
        return (
            f"不折价交股。若有持股，{least}，并同步处理对应看跌期权。"
            "若已知季报未过关，直接全部退出，否则立即为余股换保。"
        )
    if text.startswith("次日按市价补买") and "止盈照常" in text:
        return "次日按计划以市价补买，止盈安排不变。如有相关买单，可保留。"
    if text.startswith("看跌期权会作废") and "按市价卖出全部" in text:
        orders = "，仍等季报结果" if "照计划等10-Q" in text else "，可维持原安排"
        return "若看跌期权将失效，在计划时限前以市价卖清，避免无保护持股。如有计划中的买单" + orders + "。"
    return None


def decision(text: str) -> str | None:
    if "各挂" in text and "加仓" in text and ("一半" in text or "50%" in text):
        if re.search("(?:如果|若|一旦)(?!打算|想|要)", text):
            # What the orders depend on is not in the fixed wording.
            return None
        kept = "持有者可继续持有。" if re.search("继续持有|仓位不动", text) else ""
        whose = "若加仓或新建仓" if "未持有" in text else "若加仓"
        return kept + whose + "，按计划分两档挂限价买单，各占一半。"
    if text.startswith("已买入的仓位卖出一半") and "撤掉" in text:
        return "若已按计划买入，卖出已买部分的一半。若指定价位的买单尚未成交，撤销该单。"
    if text.startswith("撤掉") and "只保留" in text and "等财报" in text:
        return "若有相应挂单，撤销计划指定的那一档，仅留另一档等待财报。"
    if text.startswith(("卖掉期间新加", "卖掉之后新加")) and "一半" in text:
        return "若有加仓，先卖掉新增部分。若有持股，将总数降到原来的一半。"
    if text.startswith(("先确认", "先核实", "已有持仓就")) and ("维持" in text or "继续持有" in text):
        return "先核实持仓。若持有，可继续持有。若未成交，可维持相应挂单。"
    if "毛利率" in text and "止损" in text and "撤单" in text:
        return "先核实持仓。若有持股，按计划止损。若未持有，看毛利率是否继续下滑，再决定是否撤单。"
    if "有持仓就按" in text and "毛利率继续低于" in text and "撤掉全部挂单" in text:
        return "有持股就按计划止损。若未持有且毛利率仍低于计划门槛，撤销全部挂单。"
    if text.startswith("按公布的溢价重新评估"):
        return "按公布的溢价重新评估。如有挂单，溢价理想时全部保留，偏低时全部撤销。"
    if "收盘止损" in text and re.match("收盘前卖出|卖出|当天收盘前卖出|减持", text):
        due = re.match("(?:当天)?收盘前(?=卖出)", text)
        when = due[0] + "，" if due else ""
        fraction = re.search(r"(?<![0-9.])(?:[1-9][0-9]?|100)%(?![0-9])", text)
        share = "一半" if "一半" in text else ""
        # The ratio is a proposed fraction, never a position size. Only
        # known plan fractions can select one of the fixed descriptions.
        if fraction:
            share = {"50%": "一半", "30%": "三成", "25%": "四分之一", "20%": "两成", "10%": "一成"}.get(
                fraction[0], share
            )
        reduced = (
            when
            + "若有持股，"
            + ("卖出" + share if share else "按计划减仓")
            + "，余股仍按计划的收盘止损执行。"
        )
        orders = re.search("撤(?:销|掉)[^，。；]*(?:加仓单|买单)", text)
        return reduced + ("若有未成交的买单，撤销。" if orders else "")
    return None


def watch(text: str) -> str | None:
    if "复核" in text and "续保" in text:
        return (
            "若有保护，复核是否需要续保以及续保成本" if "成本" in text else "若使用期权保护，复核是否需要续保"
        )
    if "对华停发范围" in text and "指引" in text:
        return "对华暂停发货的范围、客户是否取消订单及指引变化"
    if "撤单" in text and "指引" in text:
        return (
            "在途货物期限、客户取消订单情况和指引变化"
            if "在途货物" in text
            else "客户取消订单的金额及季度指引"
        )
    if "参院听证" in text and "转运" in text and "知情时间" in text and "黄仁勋" in text:
        return "参院听证会上黄仁勋对转运及知情时间的说法"
    if "是否收盘跌破" in text:
        return "若有余股，留意收盘价是否跌破止损线"
    if "补仓位" in text and "收盘止损线" in text:
        return "补仓价位与收盘止损线"
    if "券商" in text and "保证金" in text:
        return "按券商规定复核指令时限及保证金要求" if "行权" in text else "核对券商的保证金要求"
    if "买单是否成交" in text:
        return "若按计划挂单，留意回落时各档买单是否成交"
    if "看跌" in text or "期权" in text or "保护到期" in text:
        if "行权" in text or "交割" in text:
            return "若持有相应期权，留意行权条件、交割截止与券商回执"
        if "平掉" in text:
            return "若持有相应看跌期权，留意平仓时点"
        return "若持有相应期权，留意股价与行权价的关系及处理时点"
    return None


def recovered(field: str, value: str) -> str | None:
    text = value.strip()
    if field == "risks" and text == "马斯克质押与个人风险":
        return "马斯克的股份质押及关键人物风险"
    if field == "source" and text == "SEC《Determine the Status of My Filing》":
        return "SEC《Determine the Status of My Filing》"
    if field == "source" and text == "Roll Call":
        return "Roll Call"
    if field == "why":
        return rationale(text)
    if field == "then":
        return consequence(text)
    if field == "worst_case":
        if "盈利可信度" in text and "客户偿付能力" in text:
            return "若盈利可信度和客户偿付能力同时受损，股价可能进一步下跌，恢复可能需要多年。"
        if "财报重述与客户信用损失" in text:
            return (
                "若财报重述与客户信用损失同时出现，股价可能继续下跌，长期难以恢复。短期期权无法覆盖此后风险。"
            )
    if field == "caveats" and "撤销" in text and "内控重大缺陷" in text and "跳空" in text:
        return (
            "若听证或季报披露正式违规认定、出口许可撤销或内控重大缺陷，"
            "股价可能跳空跌穿止损位。短期期权无法覆盖到期后的风险。"
        )
    if field == "claim" and "标准" in text and "对应" in text and "股" in text and "期权" in text:
        if "券商确认" in text:
            return "该期权系列的交割单位以券商确认为准。"
        if "行权" in text:
            return "若有看跌期权，可按交割单位核对覆盖股数。行权时按行权价卖出对应股票。"
    if field == "moved" and re.fullmatch(r"止(?:损位|盈价位)：[0-9. ]+→ 无", text):
        return "移除止损位" if text.startswith("止损") else "移除止盈价位"
    if field in ("if_yes", "if_no", "detail"):
        return decision(text)
    if field == "watch":
        return watch(text)
    if field == "question":
        if "要求补足保证金" in text and "无法在期限内" in text:
            by = "用可用现金" if "用可用现金" in text else ""
            return f"若券商发出追加保证金通知，是否无法在规定期限内{by}补足？"
        if "看跌能否覆盖" in text and "办理交割" in text:
            return "若有持股，看跌期权能否覆盖全部股票，且能否在券商允许的期限内维持组合并办理交割？"
        if "到期时股价是否低于" in text and "行权买进" in text:
            return "到期时股价是否低于行权价，并因看跌期权被指派而买入股票？"
    if field == "what" and "保证金" in text and "交割" in text:
        return "核对保证金要求和交割条件"
    if field == "when" and "维持保证金" in text and "通知" in text:
        *others, last = ["维持保证金的余量", *(said for cue, said in _MARGIN if cue in text)]
        checks = f"{'、'.join(others)}以及{last}" if others else last
        most = "按计划新增的最大金额" if "最多" in text else ""
        again = f"，加仓下单前{most}再核对一次" if "下单前" in text else ""
        while_held = "持股期间" if "持仓期间" in text else ""
        return f"现在核对{checks}{again}。{while_held}如有新的保证金通知，再次核对。"
    if field == "label":
        if text == "撤单或担保负担加重":
            return "客户取消订单或担保负担加重"
        if "跌破" in text and "被行权" in text:
            return "跌破行权价并被指派"
    if field == "event" and text == "判断听证暴露的是不是重大利空":
        return "听证是否揭示重大利空"
    if field == "red_flags":
        if re.fullmatch(
            r"(?:近[0-9一二三四五六七八九十百两]+[天日]|近期)有[0-9一二三四五六七八九十百两]+份(?:内部人)?拟(?:减持|出售)(?:申报|通知)(?:\[d:filings\])?",
            text,
        ):
            return "近期有拟减持披露" + ("[d:filings]" if text.endswith("[d:filings]") else "")
        if re.fullmatch(
            r"近[0-9一二三四五六七八九十百两]+天有[0-9一二三四五六七八九十百两]+份融资相关申报", text
        ):
            return "近期有公司融资相关申报"
        if "规则提示" in text and "融资申报和内部人减持" in text:
            return "公司融资申报与内部人减持信号同时出现"
        if "标价容易被误读为撤单" in text:
            return "标价容易被误读为客户取消订单的金额"
        if "缺少财期及撤单明细" in text:
            return "缺少财务期间及客户取消订单的明细"
        if text == "客户具体合同条款来自匿名信源":
            return "客户合同的具体条款来自匿名信源"
        if "项目贷款未签" in text and "债务危机" in text:
            return "单个项目贷款尚未签署，被渲染成债务危机"
    return None


# What there is to look at beside the margin itself, by the word that asks for it.
_MARGIN = (("计入", "期权保护的计入方式"), ("强平", "有无强制平仓通知"))

# Prices, fractions and dates on prospective plan lines have their own
# reviewed fields. Here only recover the rationale that accompanied them.
RATIONALES = (
    (
        "下[1一]个?交易日.*风险预算.*不因.*自动卖出",
        "若正式收盘价不高于计划价位，仅在下一交易日的计划时点核对长期与交易部分、有效对冲、挂单、实际可卖的股数和风险预算，再由人工决定是否处理未受保护的股票。不另设价格止损，也不因跌破该价自动卖出。",
    ),
    (
        "下[1一]个?交易日.*不因.*自动卖出",
        "若正式收盘价不高于计划价位，仅在下一交易日的计划时点核对长期与交易部分、有效对冲、挂单和实际可卖的股数，再由人工决定是否处理未受保护的股票。不另设价格止损，也不因跌破该价自动卖出。",
    ),
    (
        "均线.+回调更深.+现金担保看跌",
        "该档低于均线，接近期权保护价位。回调加深时，建议以现金作担保，卖出看跌期权等待买入。",
    ),
    (
        "收盘价不高于.+未受保护.+不执行这条止损",
        "收盘价不高于计划水平时，卖出未受保护的股票。如用看跌期权对冲且行权价不低于止损价，有效期内受保护的部分不执行该止损。",
    ),
    (
        "看涨期权持仓密集区.+一半.+另一半.+独立长期",
        "突破看涨期权持仓密集区后，先卖出一半，另一半保留盈利改善带来的上涨空间。若另有独立的长期头寸，不提前确认这一步。",
    ),
    (
        "看涨期权持仓密集区.+一半.+独立长期",
        "突破看涨期权持仓密集区后，先卖出一半。若另有独立的长期头寸，不提前确认这一步。",
    ),
    (
        "待买仓位全部.+看跌期权未平仓.+下沿",
        "该档用于计划中的全部买入，附近有大量看跌期权未平仓，接近期权预期波动区间的下沿。",
    ),
    ("^预算止损.*触发时同一天卖掉看跌", "按风险预算设置止损。若触发，同一天卖出对应的看跌期权。"),
    (
        "听证当天官方确认新违规.+同时卖掉.+保护",
        "若听证当天官方确认新违规，收盘前减持并同步处理相应看跌期权，余股仍需相应对冲。",
    ),
    ("^期权平仓后没有保护.+触及.+自动卖出", "若期权平仓后失去保护，改用盘中触价止损，不等收盘。"),
    ("看跌期权托底.+盘中波动.+收盘价跌破", "若有看跌保护，忽略盘中短暂波动，等收盘价跌破止损位再卖出。"),
    ("日均线.+看涨持仓集中处.+反弹", "此处在均线上方和看涨期权持仓密集区下方，反弹可能遇阻，先减仓。"),
    (
        "^期权到期时股价已经低于.+不用等自动行权",
        "若到期时股价低于行权价，将股票和相应期权一并卖出，主动处理，不在没有保护时等待议息结果。",
    ),
    ("周高点.+看涨期权持仓集中.+卖完", "价位接近阶段高点和看涨期权持仓密集区，在阻力区前卖出余股。"),
    (
        "原仓的止损.+平掉到期保护后启用",
        "仅在股价高于行权价且相应到期期权平仓后启用触价止损。在此之前，不因股价短暂跌破止损位而解除保护。",
    ),
    ("看涨期权持仓集中位之前.+兑现", "在看涨期权持仓密集区前，达到目标时按计划分批止盈。"),
    (
        "[0-9][:：][0-9]{2}前只平实际新增.+不能从原仓",
        "在计划时限前只卖新增且尚未卖出的股票。若未新增或止损已执行，跳过此步，不用其他持股补足。",
    ),
    (
        "^只卖实际新增.+没有看跌期权保护",
        "只卖出新增部分。若新增股票未受看跌期权保护，成交后随即单独设置止损，不影响其他组合。",
    ),
    ("靠近看涨期权持仓集中.+(?:卖出|反弹)", "接近看涨期权持仓密集区，反弹到阻力前按计划分批止盈。"),
    (
        "重大缺陷.+正式处罚.+不重复",
        "若季报确认重大缺陷、披露恶化、补报再次逾期、正式处罚或无法补足保证金，优先退出余股和相应保护。若已退出，不重复操作。",
    ),
    (
        "处理时不高于.+组合净价退出",
        "若到期处理时股价不高于行权价，可选择行权交股或按更优的组合净价退出，避免保护先失效。",
    ),
    (
        "反弹.+降低集中度.+另判是否续保",
        "反弹时减仓，降低集中度，并同步处理对应期权。其余部分另行判断是否续保。",
    ),
    (
        "最大痛点.+看涨大单.+预期波动",
        "该档接近最大痛点、看涨期权大单集中区和预期波动上沿，反弹至此可分批止盈。",
    ),
    (
        "到期检查时股价.+作废.+跨过",
        "若到期时股价高于行权价，看跌期权会失效。避免在未对冲的情形下持股跨过两项重要事件。",
    ),
)


def rationale(text: str) -> str | None:
    return next((result for pattern, result in RATIONALES if re.search(pattern, text)), None)
