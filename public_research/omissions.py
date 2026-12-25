"""What a fixed wording leaves out of the instruction it stands for.

The wordings are written for the instructions seen so far. The next one can
ask for a step more. ``lacking`` compares the steps and conditions that have a
name. ``unsaid`` looks at every other word, so that what nobody thought of is
noticed as well. Whatever either finds in the source and not in its public copy
makes the display say that the instruction is not complete.
"""

from __future__ import annotations

import re

# The name of an order, of a condition or of a part of the plan has the word for a trade in it and asks
# for none. Neither does what is already over.
_NAMES = re.compile(
    r"(?:加仓|补仓|接回|买入?|卖出?|止[盈损]|限价|市价|未成交的?|触价)+(?:挂?单|委托)(?!独|日|边)"
    r"|(?:没有|未触发)?(?:任何|其他|两种|全部)*(?:全退|退出)(?:的)?条件(?:成立)?|可卖数量"
    r"|买卖价|卖[点方盘压空价]|买[点方盘价]|买到(?:的)?保护|已经?买(?:入|到|了)?的?|买了"
    r"|计划仓位|[补建加]仓(?:计划|方案|预授权)|确认启用|(?:已|经)确认的|离场(?=判断)|相当于[^，。；]*离场"
    r"|被(?:撤销|取消|起诉)|[预事原此首]先|只[亏剩有]"
)
_PLAN = r"计划|原安排|相应|按该指令"
_WHEN = r"计划指定|计划时限|计划时间|计划要求|时点|届时|到期前|有效期"
_HOLDING = r"持仓|(?<!计划)仓位|持股|底仓|交易仓|短线仓|分仓|长期仓"
_LOOK = r"(?:核对|核实|核验|复核|确认)(?!后)[^，。；后]{0,30}?"
_ASKED = tuple(
    (name, whole, re.compile(asked), re.compile(told))
    for name, whole, asked, told in (
        # Orders and consent. These look for the name of the order itself.
        ("cancel", True, r"(?<!被)(?:撤(?:[销掉下]|余|单)|取消(?!计划仓位))", r"撤|取消"),
        (
            "cancel the sales",
            True,
            r"(?:撤[销掉]|取消)[^，。；]{0,16}止盈",
            r"撤[^。；]{0,16}止盈|止盈[^。；]{0,14}撤",
        ),
        ("stop selling", True, r"停止手动止盈", r"停止手动止盈"),
        ("consent", True, r"授权", r"授权|逐笔"),
        (
            "an order",
            True,
            r"单(?=[，。；、）保留不照])|委托",
            r"单(?!独|日|边|季)|委托|买入计划|安排|分批|止损",
        ),
        ("by hand", False, r"手动|人工", r"手动|人工|逐笔|核[对实]|复核"),
        ("the broker", False, r"[向与按以由]券商", r"券商"),
        # Trades.
        (
            "sell",
            False,
            r"卖|减持|减仓|减到|砍半|减半|清仓|退出|离场|清掉",
            r"卖|减持|减仓|减到|减半|退出|平仓",
        ),
        ("buy", False, r"买|加仓|补仓|建仓|接回|抄底|低吸|接跌", r"买|加仓|补仓|建仓|抄底"),
        ("repay", False, r"还[^，。；]{0,14}(?:融资|借款|欠款|贷款)|还款|归还|偿还|还[清掉]", r"还款|归还"),
        ("margin", False, r"保证金", r"保证金"),
        (
            "renew",
            False,
            r"(?<!继)续保|续买|换保|续[上至]|换至|展期|后续保护|保护延",
            r"(?<!继)续保|续买|换保|延长保护|所需保护|后续保护|买入看跌",
        ),
        ("exercise", False, r"行权(?!价)|交股|交割|交出(?!的)", r"行权(?!价)|交股|交割|交出|指令"),
        (
            "close the option",
            False,
            r"平掉|平仓|(?:处理|处置|卖掉|卖出)[^，。；]{0,8}(?:看跌|期权|保护)",
            r"平掉|平仓|处理|一并|卖出",
        ),
        (
            "in full",
            False,
            r"全部(?![^，。；]{0,6}的)|清仓|卖清|卖完|清掉|全退",
            r"全部|清仓|卖清|卖完|一并|退出|不留|余股|[该余增]部分",
        ),
        ("unprotected", False, r"(?:未受|没有)(?:看跌)?保护", r"(?:未受|没有|失去|无)(?:看跌)?保护"),
        # Checks.
        ("check", False, r"核对|核实|核验|确认|复核|检查", r"核对|核实|核验|确认|复核|检查|逐笔"),
        ("check the holding", False, rf"{_LOOK}(?:{_HOLDING})", r"持股|持仓|本轮买入"),
        ("check the hedge", False, rf"{_LOOK}保护", r"对冲|保护|期权|续保"),
        ("check what can be sold", True, r"可卖(?!出)|能卖(?!出)", r"可卖|能卖"),
        (
            "check the parts",
            True,
            r"短线仓|交易仓|长期(?:底|持)?仓|(?<!部)分仓",
            r"(?<!部)分仓|长期与交易|长期底仓|短线仓|交易仓",
        ),
        ("check the orders", True, rf"{_LOOK}(?:挂单|委托|回执|成交)", r"委托|挂单|成交|买单"),
        # An order that is still open is not the only one that may have been filled.
        (
            "whether it was filled",
            True,
            r"是否[^，。；]{0,4}成交",
            r"是否[^，。；]{0,4}成交|若未成交|挂过单[^。；]{0,8}成交",
        ),
        ("risk", False, r"风险预算|重算|剩余风险|复核[^，。；]*风险", r"风险|预算"),
        ("review", False, r"重评|重新评估|评估", r"重评|评估|复核"),
        # What a step waits for, how much and how often.
        ("so many shares", False, r"[还仍][^，。；]{0,5}[0-9]股", r"数量|股数|一致|匹配|整手"),
        ("the new shares", False, r"新[增加买建]|事件仓位", r"新[增加买建]|该部分|这部分|本轮买入|事件仓位"),
        ("the rest of an order", False, r"只补|补[足齐](?!保证金)", r"补|为止"),
        ("wait", False, r"(?<![不相])等(?!于|同|级|价|额|待?自动|[0-9]+个)", r"等|待"),
        ("keep until", False, r"留到|拿到|持有到|等到|直到", r"留到|持有到|等到|直到|直至|有效期内|期间"),
        ("only", False, r"(?<![一两几这那每])只(?![股是要])|仅(?!重复)", r"只|仅|才"),
        ("at least", False, r"至少|不少于|最少|起码", r"至少"),
        ("at most", False, r"最多|不超过|上限|至多", r"最多|不超过|上限|至多|最大"),
        ("first time", False, r"首次|第一次|首档|第一档", r"首次|首档"),
        ("every time", False, r"每次|逐次|每档|每笔|逐笔", r"每次|每档|每笔|逐笔|再次"),
        ("order", False, r"先(?!前)", r"先|前逐笔|前核对"),
        ("preference", False, r"优先", r"优先"),
        ("otherwise", False, r"否则|不然|除非", r"否则|不然|除非|无法"),
        ("limit order", True, r"限价", r"限价"),
        ("market order", True, r"按市价|以市价|市价(?:卖|买|退|清)", r"市价"),
        (
            "share",
            False,
            r"(?<![\d.])\d+(?:\.\d+)?%|一半|[一二三四五六七八九]成(?!交|对|立)|三分之|四分之|砍半|减半",
            rf"%|一半|成(?!交|对|立)|分之|{_PLAN}|部分",
        ),
        ("once", False, r"不重复|只执行一次|不再重复|只减[这一]?一?次|只卖一次", r"不重复|一次"),
        (
            "refrain",
            False,
            r"不(?:要|得|再|能|可|单独|自动|提前|追|加仓|买|卖|补|恢复|抢|摊|因)|(?<![分特级区个类性])别|避免|勿",
            r"不|避免|无[需法]|暂|勿|一次|前处理",
        ),
        (
            "price",
            False,
            r"\d(?:\.\d+)?美元",
            rf"\d(?:\.\d+)?美元|行权价|止损|分批|内在价值|折价|看跌保护|成交情况|{_PLAN}",
        ),
        # Times.
        ("at once", False, r"(?<!成)立即|立刻|马上", r"立即"),
        ("early", False, r"提前(?!授权)", r"提前"),
        ("the same day", False, r"当天|当日|今天|当晚", rf"当天|当日|当晚|同一天|{_WHEN}"),
        ("the next day", False, r"次日|下一?个?交易日|第二天", rf"次日|下一?个?交易日|第二天|{_WHEN}"),
        ("before the close", False, r"收盘前", rf"收盘前|{_WHEN}"),
        ("the open", False, r"开盘", rf"开盘|{_WHEN}"),
        ("the closing price", False, r"收盘价", rf"收盘|行权价|{_WHEN}"),
        ("intraday", False, r"盘中", r"盘中|触价|触及|止损"),
        ("after hours", False, r"盘后", rf"盘后|{_WHEN}"),
        ("at expiry", False, r"到期[前时后]", rf"到期|失效|{_WHEN}"),
        ("clock", False, r"\d{1,2}[:：]\d{2}", rf"\d{{1,2}}[:：]\d{{2}}|{_WHEN}"),
        (
            "date",
            False,
            r"[0-9]月[0-9]+日|(?<!上)周[一二三四五]",
            rf"[0-9]日|周[一二三四五]|到期|{_WHEN}",
        ),
        # What stays.
        ("stop", True, r"止损", r"止损"),
        ("take profit", True, r"止盈", r"止盈|分批|美元卖|美元各卖"),
        ("hold", False, r"继续持有|长期持有|拿着|留着", r"持有|持股|保留|长期|止损"),
    )
)


def lacking(source: str, copy: str) -> list[str]:
    """What ``source`` asks for and ``copy`` does not say, by name."""
    asked, still = _NAMES.sub("单", source), _NAMES.sub("单", copy)
    return [
        name
        for name, whole, wanted, said in _ASKED
        if wanted.search(source if whole else asked)
        and not said.search(copy)
        # Words that were left as they were are told, whatever the wordings would say instead.
        and not wanted.search(copy if whole else still)
    ]


# What the lists above compare, what the reader has, which stays out on purpose, and what asks for nothing.
_LISTED = re.compile(
    "|".join(
        (
            # Trades and orders.
            r"单独|全退|[卖买][出入进到掉清光完价]?|补(?!充)[买仓回]?|新[增加建买]|[减加建清][仓持]",
            r"[减清][到掉过]?|重复减|[退离][出场]|(?<!强)平[掉仓]?|抄底|接[回跌]|续[保买]|换保|行权|交[股出割]|认错",
            r"建(?=计划)|[限市触]价|(?<!订)(?:挂?单子?|委托)|挂[上出好入着]?|撤[销掉]?",
            r"取消|自动|保留|维持|不[变动]|照旧|照常|沿用|继续用?|保持在?|守住?|兜底|执行|管理|拿着|留[着下]?",
            r"交给|设[为在]?|启用|处[置理]|操作|止[盈损]|计划|安排|步骤|方案|(?<=仓)(?:量|金额)",
            # What the reader has, how much of it, and how it stands.
            r"[总原现已剩余所]?有?(?:的)?(?:持仓位?|底?仓位?|持股|正股|股[票份]?)|持有|约?[0-9,]+股",
            r"(?:第?[一两二三四五六七八九十0-9]+|[那此])一?[张档批笔]|整手|空仓|余[股下单]|剩[余下]?|其余|分仓",
            r"目前|现在|当[前时]|届时|手[里上]|[现已原]有|没有|未持有|尚未|已经|成交价?|部分|全部|所有|未",
            r"大致保本|全仓约[亏盈][^，。；]*|相当于[^，。；]*|[未受]*保护性?|看跌(?:期权)?|期权|到期|对冲",
            # Checks and consent.
            r"核[对实验查]|确认|复核|检查|查看|看板|人工|手动|预?授权|重?评估?|重算|券商",
            # Times, prices and shares.
            r"(?:[0-9]+年)?(?:[0-9]+月)?[0-9]+日|[0-9]+月|周[一二三四五]|美东|[0-9]{1,2}[:：][0-9]{2}|时刻起?",
            r"当[天日晚]|次日|第二天|(?:下一?个?|首个(?:可(?:操作|交易))?)?(?:交易日|时段)|[开收]盘价?|盘[中后]",
            r"立[即刻]|马上|结束|[≤≥<>]?[0-9]+(?:\.[0-9]+)?(?:美元|%)?整?|一半|[一二三四五六七八九]成",
            r"[二三四]分之[一二三]|不?[高低]于|跌破|触及|以[上下]|左右|附近",
            # Words that neither ask for anything nor limit it.
            r"如果|假[如若]|的话|可以|应当|因为|所以|但是|或者|以及|而且|并且|分别|读者|这位|本栏针对",
            r"不适用|不[得要用]|账户|本[轮次]|实际|一直|只[能要]|才能|打算|严格|是否|仍然|用来|要求|如何|对应",
            r"有效|落实|办理|改成|另行|反向|各项|出现|收到|任?一?成立|任一",
        )
    )
)
_PLAIN = re.compile(
    "[的了则就再先并且和及与、或在于是为把将给按以由对从到时后前内中即若如该其此这那也均都各只仅才被向至个之掉还要让"
    "可能会请者仍不又但而等想拟占用应照新旧尚原经你人它项已没有全所组笔]"
)
# What the wordings say in other words.
_SAME = tuple(
    (re.compile(asked), re.compile(told))
    for asked, told in (
        (r"一起|同一时间|同时|同步|成对|整组|一并", r"一起|同时|同步|成对|一并|并(?:平掉|处理)"),
        (r"跨", r"覆盖"),
        (r"只?剩几美分", r"价值(?:过|很|较)低"),
        (r"作废", r"作废|失效"),
        (r"归此档", r"按此处理|此档"),
        (r"强平", r"强制"),
        (r"不裸[持着](?:重仓)?跨过", r"避免无保护|不无保护"),
        (r"过关", r"过关|通过"),
        (r"数据", r"行情"),
        (r"(?:原)?预算", r"止损|预算|原计划|投资计划"),
        (r"覆盖", r"保护"),
        (r"(?:成交)?记录", r"记录|回执|行情|核对成交"),
        (r"判断", r"判断|是否"),
        (r"实质撤单", r"取消订单"),
        (r"毛利额除以净销售额", r"毛利率"),
        (r"确定", r"确定|判断|决定"),
        (r"股价", r"股价|市价|现价|价格"),
        (r"[长短][线期]|交易(?!日)", r"分仓|长期|交易"),
        (r"可卖|数量", r"可卖|能卖|数量"),
        (r"叠加", r"避免重复"),
    )
)
_REFERENCES = re.compile(r"\[(?:[nr][0-9]+|(?:d:)?[a-z_]+)\]")
_WORDS = re.compile(r"[一-龥]|[A-Za-z]{2}")


def unsaid(source: str, copy: str) -> list[str]:
    """The words of ``source`` that no list answers for and ``copy`` does not have."""
    source, copy = (_REFERENCES.sub("", text) for text in (source, copy))
    same = [words for words, wording in _SAME if wording.search(copy)]
    found = []
    for part in re.split(r"[，。；：、！？,;!?\s（）()“”]+", source):
        if part in copy:
            continue
        told = [match.span() for words in (_LISTED, *same) for match in words.finditer(part)]
        told += [(at, at + 2) for at in range(len(part) - 1) if part[at : at + 2] in copy]
        known = {at for start, end in told for at in range(start, end)}
        left = "".join("的" if at in known else sign for at, sign in enumerate(part))
        found += [words for words in _PLAIN.split(left) if _WORDS.search(words)]
    return found


def abridged(source: str, copy: str) -> bool:
    """Whether ``copy`` leaves out anything that ``source`` says."""
    return bool(lacking(source, copy) or unsaid(source, copy))
