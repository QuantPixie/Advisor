"""Which price a question of the plan is about, and how much an answer to it sells, by their wording.

All plans and prices are fictional."""

from __future__ import annotations

import pytest

from advisor.analytics import market_checks, plan, sale_words


def read(
    question="是否退出？", what="到价复核", when="每个交易日收盘后核对", a="读者确认退出", b="读者暂不退出"
):
    """What is made of a question, in short: the price, its basis and what else it depends on. None
    where the price is left to the reader."""
    point = {"what": what, "when": when, "question": question}
    point["outcomes"] = [
        {"key": "a", "label": "确认退出", "evidence": a, "then": "卖出全部持仓"},
        {"key": "b", "label": "暂不退出", "evidence": b, "then": "继续持有"},
    ]
    if not (rule := market_checks.recurring(point, "TEST")):
        return None
    if rule.asks:
        assert rule.outcome(point, 0.01) is None and rule.outcome(point, 1e6) is None
    said = ["" if rule.asks else "answers", f"{rule.op}{rule.value:g}", rule.basis, rule.clock]
    said += [rule.requires, "partial" if rule.partial else "", "next" if rule.next_session else ""]
    return " ".join(filter(None, [*said, *rule.unless]))


@pytest.mark.parametrize(
    ("expected", "said"),
    [
        # Which side of the figure counts, and whether the figure itself does.
        ("≤52 close held", {"what": "TEST收盘跌至52美元或以下"}),
        ("≤52 close held", {"what": "TEST正式收盘价跌至52美元或更低"}),
        ("<50 close held", {"what": "收盘跌破$50", "question": "是否减仓？"}),
        ("≤1050 close held", {"question": "收盘价不高于1,050美元时是否退出？"}),
        ("≤50 close held", {"question": "正式收盘价低于50美元（含50美元）时，是否退出？"}),
        ("≤50 close held", {"question": "正式收盘价<=50美元时，是否退出全部持仓？"}),
        ("≤50 close held", {"question": "正式收盘价触及或跌破50美元时，是否退出全部未受保护持仓？"}),
        ("≤50 touch held", {"when": "持仓期间", "question": "股价回落至50美元时，是否减仓30%？"}),
        (">80 close held", {"what": "收盘涨到80美元以上", "question": "是否兑现部分收益？"}),
        ("≥90 close held", {"question": "收盘价达到或高于90美元时，是否减仓三分之一？"}),
        ("<50 close held", {"what": "收盘跌至50美元", "question": "收盘价严格低于50美元才退出？"}),
        # What the plan calls the price, before the figure or after it.
        ("<50 close held", {"question": "收盘跌破50美元这一关键支撑时，是否在次日开盘卖出全部持仓？"}),
        ("<56.22 close held", {"question": "收盘价跌破52周低点56.22美元时，是否退出？"}),
        ("<50 close held", {"what": "50美元支撑复核", "question": "收盘跌破该价位时，是否退出？"}),
        ("<50 close held", {"what": "200日均线下方的退出线", "question": "收盘价低于50美元时，是否退出？"}),
        ("<50 close held", {"what": "前期低点失守", "question": "收盘价低于50美元时，是否退出？"}),
        # A quote, one minute of the day, or a close.
        ("<48 touch held", {"what": "股价跌破48美元后是否减仓", "when": "每个交易日核对"}),
        (
            "≤48 touch 15:30 held",
            {"when": "每个交易日美东15:30核价", "question": "报价不高于48美元时是否清仓？"},
        ),
        (
            "<50 touch 10:30 held",
            {"when": "每个交易日10:30 ET 核对", "question": "股价低于50美元时，是否下单退出？"},
        ),
        ("<50 touch held", {"when": "常规交易时段持续核价", "what": "跌破50美元"}),
        (
            "<50 touch held",
            {"when": "每个交易日盘中核价", "question": "股价低于50美元时，是否以当日收盘价卖出？"},
        ),
        (
            "<50 close held",
            {"when": "每个交易日核对", "question": "股价低于50美元（以收盘价确认）时，是否退出？"},
        ),
        ("<50 close held", {"question": "收盘价低于50美元（盘中跌破不算）时，是否退出？"}),
        ("<50 close held", {"when": "每个交易日16:05后核对正式收盘价", "what": "收盘跌破50美元"}),
        # Who holds shares, and since when.
        ("≤30 touch", {"what": "股价跌至30美元", "when": "每个交易日核对", "question": "是否加仓？"}),
        ("<50 touch held", {"when": "每日核价", "question": "股价低于50美元时，是否买入看跌期权保护持仓？"}),
        ("<50 close held", {"what": "收盘跌破50美元", "question": "是否卖出并停止加仓？"}),
        ("<50 close held", {"question": "收盘价低于50美元时，是否卖出并停止分批加仓？"}),
        ("<50 close held", {"question": "收盘价低于50美元时，是否卖出并放弃第二笔买入？"}),
        ("<50 close held", {"what": "收盘跌破50美元", "when": "建仓前不核对；建仓后每个交易日收盘后核对"}),
        ("<50 close held next", {"what": "收盘跌破50美元", "when": "从下一交易日起，每个交易日收盘后核对"}),
        ("<50 close held c2.a", {"what": "收盘跌破50美元", "when": "c2.a未发生前，每个交易日收盘后核对"}),
        # What happens on the other side of the price, and what proves either answer.
        ("<50 close held", {"question": "收盘价低于50美元时是否退出？高于50美元则继续观察。"}),
        (
            "<50 close held",
            {"question": "收盘价低于50美元时是否退出？", "b": "收盘价没有低于50美元，继续持有。"},
        ),
        (
            "<50 close held",
            {"question": "收盘价低于50美元时是否退出？", "a": "", "b": "收盘价没有低于50美元。"},
        ),
        (
            "<50 close held",
            {
                "question": "收盘价低于50美元时，是否退出？[d:market]",
                "a": "收盘价“低于”50美元，且读者确认。[d:market]",
            },
        ),
        ("answers <50 close", {"question": "收盘价低于50美元时，是否退出？", "a": "收盘价低于50美元。"}),
        ("<50 close held", {"what": "收盘跌破50美元", "a": "收盘价低于50美元，读者确认退出。"}),
        # A whole question as an analyst wrote it.
        (
            "≤52 close held",
            {
                "what": "TEST收盘跌至52美元或以下",
                "when": "本计划首次买入成交后，每个交易日正式收盘价公布即核对；"
                "收盘不高于52美元时启动人工复核，系统核实持仓、保护状态、在途订单及成交回执后，"
                "等待读者在可操作时段明确回复。",
                "question": "买入后正式收盘价不高于52美元且系统完成账户复核后，"
                "读者是否明确确认退出全部未受保护持仓并撤销剩余买单？",
                "a": "本计划已有买入成交，交易所正式收盘价不高于52美元，"
                "系统已核对实际持仓、有效期权保护、挂单及成交回执，"
                "且收到读者针对本次复核明确确认退出全部未受保护持仓并撤销剩余买单的记录；"
                "只有价格触线、尚未回复或预授权均不算。",
                "b": "本计划已有买入成交，正式收盘价不高于52美元，账户复核完成，"
                "读者针对本次复核明确选择暂不退出；未回复不能认定为拒绝退出。",
            },
        ),
    ],
)
def test_a_price_named_without_a_doubt_is_watched(expected, said):
    assert read(**said) == expected


@pytest.mark.parametrize(
    "said",
    [
        {"question": "收盘跌破50美元且成交量放大一倍，是否退出？"},
        {"question": "收盘低于50美元，且大盘未同步下跌，是否退出？"},
        {"question": "收盘低于50美元，或公司宣布减产，是否退出？"},
        {"question": "收盘价低于50美元且账户没有看跌期权时，是否退出？"},
        {"question": "收盘价低于50美元，且首档已减仓，是否退出剩余持仓？"},
        {"question": "收盘价有效跌破50美元时，是否退出？"},
        {"what": "收盘跌破50美元，需要两天确认"},
        {"what": "收盘跌破50美元", "when": "第二档买入成交后"},
        {"what": "收盘跌破50美元", "a": "且公司降低预期"},
        {"what": "收盘跌破50美元", "a": "MA50 is below MA100"},
        # An event named after something else, whose question says whose price it is about.
        {"what": "博通收盘预警", "question": "TEST收盘价低于50美元时是否退出？"},
        {"what": "博通收盘预警", "question": "正股收盘价低于50美元时是否退出？"},
    ],
)
def test_another_condition_beside_a_price_is_named_as_the_readers(said):
    assert read(**said) == "<50 close held partial"


@pytest.mark.parametrize(
    "said",
    [
        # The price of something else, or of nobody knows what.
        {"question": "油价跌破70美元？"},
        {"question": "布伦特原油收盘跌破70美元时是否减仓？"},
        {"question": "每股收益跌破2.10美元？"},
        {"question": "市值跌破500亿美元？"},
        {"question": "收盘价低于台积电50美元时，是否退出？"},
        {"what": "博通收盘预警", "question": "收盘价低于50美元时是否退出？"},
        {"what": "原油收盘预警", "question": "收盘价低于50美元时是否退出？"},
        {
            "what": "台积电股价预警",
            "when": "每个交易日盘中核价",
            "question": "股价低于50美元时是否退出？",
        },
        {"what": "收盘预警：博通", "question": "收盘价低于50美元时是否退出？"},
        {"what": "收盘跌破50美元", "when": "每个交易日收盘后核对博通股价"},
        {"what": "收盘跌破50美元", "when": "收盘后以台积电为准"},
        {"what": "收盘跌破50美元", "when": "每个交易日收盘后按原油现价核对"},
        {"what": "收盘跌破50美元", "a": "仅按博通股价核对，且读者确认退出"},
        {"question": "五日均价低于50美元时，是否退出？"},
        {"question": "撤销低于50美元的买单后，是否退出？"},
        {"question": "若停训令生效，收盘低于50美元则退出？"},
        {"question": "第二批成交后收盘跌破50美元，是否退出？"},
        {"question": "收盘跌破50美元，SPY同步下跌？"},
        {"what": "跌破50美元", "when": "每个交易日核对"},
        # Two prices, or a side that is not said, or is taken back.
        {"question": "收盘低于50美元或高于80美元时，是否调整？"},
        {"question": "收盘价低于50美元时退出，高于50美元时加仓？"},
        {"question": "股价是否跌入48至51美元区间并企稳？"},
        {"question": "收盘未跌破50美元？"},
        {"question": "触及50美元后是否复核？"},
        {"question": "不考虑股价跌破50美元的情况，是否退出？"},
        {
            "question": "收盘价低于50美元时，是否退出？",
            "a": "收盘价未跌破50美元。",
            "b": "收盘价不低于50美元。",
        },
        # A shape of the price, or a time that one reading does not show.
        {"question": "收盘是否连续两日低于50美元？"},
        {"question": "收盘跌破50美元后三日内未收回，是否退出？"},
        {"question": "股价是否回到51美元附近并在当日守住？"},
        {"question": "盘中跌破50美元但收盘收回？"},
        {"question": "盘前跌破50美元，是否退出？"},
        {"question": "单日跌幅超过8%且收盘低于50美元？"},
        {"question": "收盘能否站上50日均线？"},
        {"what": "收盘跌破50美元", "when": "仅每周五收盘复核"},
        {"what": "收盘跌破50美元", "when": "每个交易日14点30分"},
        {"what": "收盘跌破50美元", "a": "盘中价格不高于50美元"},
        {"what": "股价跌破50美元", "when": "每个交易日盘中核价", "a": "仅美东10:30核对，且读者确认退出"},
        {"what": "股价跌破50美元，at official close", "when": "每日核对"},
    ],
)
def test_a_price_in_any_doubt_is_left_to_the_reader(said):
    assert read(**said) is None


@pytest.mark.parametrize(
    ("percent", "label", "then"),
    [
        (100, "清仓", "卖出全部持仓，取消剩余买单"),
        (100, "是", "全部卖出"),
        (100, "退出", ""),
        (100, "撤单退出", "撤销剩余买单并退出全部持仓"),
        (100, "确认退出", "由读者在下一交易日开盘后以市价单卖出全部持仓"),
        (50, "确认退出", "卖出一半"),
        (50, "部分退出", "先卖出一半"),
        (50, "不清仓", "减仓一半"),
        (50, "止盈一半", "卖出一半并把止损上移到成本价"),
        (30, "减三成", "减持三成"),
        (40, "确认减仓", "卖出届时持仓的40%，剩余60%继续持有"),
        (12.5, "减仓", "卖出当前持仓的12.5%"),
        (75, "减仓", "卖出四分之三"),
        (100, "确认退出", "撤销原减仓限价单，卖出全部持仓"),
        (100, "确认退出", "卖出全部持仓，看跌期权继续持有"),
        (100, "确认退出", "卖出全部可卖股数"),
        (100, "确认退出", "全部卖出，留意回执"),
        (100, "确认退出", "取消剩余买单，停止后续加仓"),
        (50, "确认退出", "只卖50%"),
        # How much is not said, is said twice, or is a share of something else than what is held.
        (None, "减仓", ""),
        (None, "确认退出", "卖出100股"),
        (None, "确认退出", "仅平掉50股"),
        (None, "确认退出", "全部卖出，本次限100股"),
        (None, "确认退出", "除100股外，全部卖出"),
        (None, "确认退出", "只处理短线仓，全部卖出"),
        (None, "确认退出", "全部卖出，暂不执行"),
        (None, "确认退出", "仅撤单，持仓不变"),
        (None, "卖出100股", "卖出全部"),
        (None, "是", "分批卖出"),
        (None, "退出", "先减仓，余下继续持有"),
        (None, "确认退出", "卖出两成交易仓"),
        (None, "一起平掉", "剩余股票和看跌期权一起卖出"),
        (None, "减仓", "减持至三成"),
        (None, "减仓", "卖出持仓的20%至30%"),
        (None, "退出", "以低于昨日收盘价5%的价格卖出全部持仓"),
        (None, "确认退出", "保留100股，其余全部卖出"),
        (None, "退出", "若跌破48美元则退出"),
        (None, "确认减仓", "卖出可用股数的一半"),
        (None, "确认减仓", "按可用股数计算，卖出一半"),
        (None, "确认退出", "全部卖出，留一半"),
        (None, "确认退出", "卖出全部持仓，底仓除外"),
        (None, "确认退出", "卖出全部持仓，余下的继续持有"),
        (None, "确认退出", "卖出全部持仓，看跌期权对冲的部分卖出一半"),
        (None, "平仓", "卖出股票看跌期权平仓"),
    ],
)
def test_an_answer_that_sells_says_how_much_or_leaves_it_to_the_reader(percent, label, then):
    assert sale_words.sale({"key": "a", "label": label, "then": then}) == (percent, False)


@pytest.mark.parametrize(
    ("percent", "then"),
    [
        (100, "退出全部未受保护持仓"),
        (100, "全部卖出未被看跌期权保护的持仓"),
        (100, "退出全部未受保护持仓，看跌期权覆盖的部分继续持有"),
        (50, "卖出未受保护持仓的50%"),
        (50, "卖出未受保护持仓的一半，受保护部分继续持有"),
        # The same, said by what stays.
        (100, "卖出全部持仓，受保护部分继续持有"),
        (100, "全部卖出，保留看跌期权覆盖的股份"),
        (100, "卖出全部持仓，看跌期权对冲的部分除外"),
        (None, "卖出一半，受保护部分继续持有"),
    ],
)
def test_shares_that_a_put_protects_are_kept_out_of_a_sale_that_says_so(percent, then):
    assert sale_words.sale({"key": "a", "label": "确认", "then": then}) == (percent, True)


@pytest.mark.parametrize(
    ("expected", "then", "asked"),
    [
        ((100, True), "按原计划执行", "是否退出全部未受保护持仓？"),
        ((100, True), "卖出全部持仓", "是否退出全部未受保护持仓？"),
        ((50, True), "卖出一半", "是否减持未受保护持仓的一半？"),
        ((None, False), "卖出全部持仓", "是否退出交易仓？"),
        ((None, False), "按原计划执行", "是否卖出一半？"),
        ((None, False), "", "是否卖出100股？"),
        ((None, False), "", "是否退出？最多100股。"),
        ((None, False), "", "除底仓外，是否退出？"),
        # A limit on the price is none on the shares, nor is a part that was offered beside all of them.
        ((100, False), "卖出全部持仓", "股价不超过50美元时是否退出？"),
        ((100, False), "卖出全部持仓", "是否减仓一半或全部退出？"),
    ],
)
def test_what_is_asked_can_hold_a_sale_to_some_of_the_shares(expected, then, asked):
    assert sale_words.sale({"key": "a", "label": "确认退出", "then": then}, asked) == expected


def test_what_proves_an_answer_can_say_that_protected_shares_stay_out_of_it():
    outcome = {"key": "a", "label": "确认退出", "then": "按原计划执行"}
    assert sale_words.sale(outcome | {"evidence": "读者确认退出未受保护持仓"}, "是否退出？") == (100, True)
    assert sale_words.sale(outcome | {"evidence": "账户至少持有100股"}, "是否退出？") == (100, False)


@pytest.mark.parametrize(
    ("label", "then"),
    [
        ("暂不退出", "继续持有"),
        ("暂缓退出", "继续持有"),
        ("继续持有", "跌破48美元再清仓"),
        ("继续持有", "明日收盘决定是否清仓"),
        ("继续持有", "本次不发出退出或撤单指令"),
        ("继续持有", "保留止盈单不变"),
        ("上移止损", "把止损上移到50美元"),
        ("确认", "撤销全部止盈单，继续持有"),
        ("维持持仓", "其他退出条件继续有效"),
        ("维持原计划", "维持原减仓安排"),
        ("暂不处理", "下次收盘再次复核是否退出"),
        ("期权平仓", "把看跌期权卖出平仓"),
        ("平掉期权", "平掉个股看跌期权"),
        ("确认", "撤销计划中减仓50%的限价单"),
        ("取消", "取消全部减仓挂单"),
        ("先不卖", "等反弹"),
        ("结束监测", "结束本轮退出监测，不补发卖单"),
        ("改用期权保护", "买入看跌期权保护持仓"),
        ("加仓", "买入第二批"),
    ],
)
def test_an_answer_that_leaves_the_shares_alone_sells_nothing(label, then):
    assert sale_words.sale({"key": "a", "label": label, "then": then}) is None


def test_an_answer_says_whether_the_price_is_watched_again():
    def comes_back(label, then=""):
        return plan.comes_back({"key": "a", "label": label, "then": then})

    assert comes_back("暂不退出", "继续持有") and comes_back("继续持有", "本次不发出退出或撤单指令")
    assert comes_back("暂缓退出", "继续持有") and comes_back("确认", "撤销剩余买单，下次收盘再次复核")
    assert not comes_back("确认退出", "卖出全部持仓") and not comes_back("暂不退出", "不再复核这个价位")
