"""Prices that only bring the reader a question. All plans, prices, dates and accounts are fictional."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from unittest.mock import AsyncMock

import pytest
from test_checkpoint_reviews import DUE, app, event, save
from test_service import Broker, trading_desk

from advisor import checkpoint_reviews, planner, price_asks
from advisor.analytics import market_checks, plan
from advisor.sources import SourceError
from advisor.util import MARKET_TZ, iso, utcnow

__all__ = ["app"]  # the fixture

FRIDAY, MONDAY, TUESDAY = date(2031, 1, 3), date(2031, 1, 6), date(2031, 1, 7)


def question(**overrides):
    """A close at which the plan has the reader decide, and no rule can say what follows."""
    return event(
        **{
            "at": None,
            "what": "收盘跌至50美元或以下",
            "when": "买入成交后，每个交易日正式收盘后核对",
            "question": "收盘价不高于50美元时，是否退出？",
            "outcomes": [
                {
                    "key": "a",
                    "label": "确认退出",
                    "evidence": "正式收盘价不高于50美元，且读者确认退出。",
                    "then": "退出全部未受保护持仓，撤销剩余买单",
                },
                {
                    "key": "b",
                    "label": "暂不退出",
                    "evidence": "读者暂不退出。",
                    "then": "继续持有，之后收盘再次不高于50美元时重新复核",
                },
            ],
            **overrides,
        }
    )


TOUCH = {
    "what": "股价跌至50美元或以下",
    "when": "持仓期间，每个交易日盘中核价",
    "question": "股价不高于50美元时，是否退出？",
}


def told(app):
    """What was pushed so far, each with what it asked of the page."""
    return [call.kwargs for call in app.planner._tell.await_args_list]


def shown(app, aid, step="c1"):
    position = app.research.position(app.store.watch("NVDA"), None)
    view = app.planner.view("NVDA", position)
    assert view["advisory_id"] == aid
    return next(row for row in view["graph"]["events"] if row["id"] == step)


def verdict(app, aid, step="c1"):
    return (app.store.plan_states(aid).get(step) or {}).get("verdict") or {}


@pytest.fixture
async def held(app, monkeypatch):
    """The reader's account, holding 40 shares, with the desk ready to take their orders, and a source
    of official closes that has none yet."""
    broker = Broker()
    broker.last_trade = 51.0
    desk, _, _ = await trading_desk(app, broker)
    monkeypatch.setattr(app.research.history, "regular_closes", AsyncMock(return_value=[]), raising=False)
    return broker, desk


@pytest.fixture
def closes(app, monkeypatch):
    """End a session at a price, and let the service look at it."""

    async def end(day: date, price: float) -> datetime:
        ended = datetime.combine(day, time(16), MARKET_TZ)
        now = ended + timedelta(minutes=30)
        row = {
            "symbol": "NVDA",
            "price": price,
            "source": "Example",
            "date": str(day),
            "session_end": iso(ended),
        }
        monkeypatch.setattr(
            app.research.history, "regular_closes", AsyncMock(return_value=[row]), raising=False
        )
        return await look(app, monkeypatch, now)

    return end


async def look(app, monkeypatch, now: datetime) -> datetime:
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    monkeypatch.setattr(planner, "utcnow", lambda: now)
    app.reviews.reader.clear()
    app.reviews._checked_close.clear()
    await app.reviews.cycle()
    while app._tasks:
        await asyncio.gather(*list(app._tasks))
    return now


async def trade(app, monkeypatch, moment: datetime, price: float) -> None:
    """One trade of the regular session, as a refresh of the quotes brings it."""
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: moment)
    monkeypatch.setattr(planner, "utcnow", lambda: moment)
    current = app.planner._current("NVDA")
    app.reviews.observe_quote(*current, {"price": price, "as_of": iso(moment)}, moment)
    while app._tasks:
        await asyncio.gather(*list(app._tasks))


@pytest.mark.parametrize(
    ("said", "read"),
    [
        ({"what": "TEST收盘跌至52美元或以下", "question": "是否退出？"}, ("≤", 52, "close", "", "held")),
        ({"what": "收盘跌破50美元", "question": "是否减仓？"}, ("<", 50, "close", "", "held")),
        ({"what": "收盘跌破$50", "question": "是否减仓？"}, ("<", 50, "close", "", "held")),
        (
            {"what": "收盘下破位", "question": "正式收盘价低于50美元时，是否退出全部持仓？"},
            ("<", 50, "close", "", "held"),
        ),
        (
            {"what": "到价后人工判断", "question": "收盘价不高于1,050美元时是否退出？"},
            ("≤", 1050, "close", "", "held"),
        ),
        (
            {"what": "股价跌破48美元后是否减仓", "question": "读者是否确认减仓？"},
            ("<", 48, "touch", "", "held"),
        ),
        (
            {"when": "买入成交后，每个交易日盘中核价", "question": "股价涨至75美元时，是否先卖出一半？"},
            ("≥", 75, "touch", "", "held"),
        ),
        (
            {"when": "每个交易日美东15:30核价", "question": "报价不高于48美元时是否清仓？"},
            ("≤", 48, "touch", "15:30", "held"),
        ),
        ({"what": "收盘涨到80美元以上", "question": "是否兑现部分收益？"}, (">", 80, "close", "", "held")),
        ({"what": "股价跌至30美元", "question": "是否加仓？"}, ("≤", 30, "touch", "", "")),
    ],
)
def test_a_price_named_without_a_doubt_is_watched_and_answers_nothing(said, read):
    point = event(**{"at": None, "what": "观察点", "when": "每个交易日收盘后核对", "question": ""} | said)
    if read[2] == "touch" and "when" not in said:
        point["when"] = "每个交易日核对"
    point["outcomes"] = [
        {"key": "a", "label": "甲", "then": "", "evidence": ""},
        {"key": "b", "label": "乙", "then": "", "evidence": ""},
    ]
    rule = market_checks.recurring(point, "TEST")
    assert (rule.op, rule.value, rule.basis, rule.clock, rule.requires) == read and rule.asks
    assert rule.outcome(point, 0.01) is None and rule.outcome(point, 1e6) is None


@pytest.mark.parametrize(
    "said",
    [
        "油价跌破70美元？",
        "布伦特原油收盘跌破70美元时是否减仓？",
        "纳指收盘跌破50美元？",
        "每股收益跌破2.10美元？",
        "市值跌破500亿美元？",
        "收购消息落地后股价跌破40美元？",
        "收盘跌破50美元且成交量放大一倍？",
        "收盘低于50美元，且大盘未同步下跌，是否退出？",
        "收盘低于50美元，或公司宣布减产？",
        "若停训令生效，收盘低于50美元则退出？",
        "收盘是否连续两日低于50美元？",
        "收盘跌破50美元后三日内未收回，是否退出？",
        "收盘低于50美元或高于80美元时，是否调整？",
        "股价是否跌入48至51美元区间并企稳？",
        "股价是否回到51美元附近并在当日守住？",
        "盘中跌破50美元但收盘收回？",
        "股价跌破50美元即核对，无须等待收盘",
        "盘前跌破50美元，是否退出？",
        "收盘未跌破50美元？",
        "触及50美元后是否复核？",
        "第二批成交后收盘跌破50美元，是否退出？",
        "减仓后收盘跌破50美元，是否退出？",
        "单日跌幅超过8%且收盘低于50美元？",
        "收盘能否站上50日均线？",
    ],
)
def test_a_price_with_another_condition_beside_it_is_left_to_the_reader(said):
    point = event(at=None, what="观察点", when="每个交易日核对", question=said)
    point["outcomes"] = [
        {"key": "a", "label": "成立", "then": "", "evidence": "成立"},
        {"key": "b", "label": "不成立", "then": "", "evidence": "不成立"},
    ]
    assert market_checks.recurring(point, "TEST") is None


@pytest.mark.parametrize(
    ("label", "then", "percent"),
    [
        ("确认退出", "卖出一半", 50),
        ("清仓", "卖出全部持仓，取消剩余买单", 100),
        ("是", "全部卖出", 100),
        ("减三成", "减持三成", 30),
        ("确认减仓", "卖出届时持仓的40%，剩余60%继续持有", 40),
        ("撤单退出", "撤销剩余买单并退出全部持仓", 100),
        ("确认退出", "退出全部未受保护持仓", 100),
        # How much is not said, or is said of something else than what is held.
        ("减仓", "", None),
        ("确认退出", "卖出100股", None),
        ("是", "分批卖出", None),
        ("退出", "先减仓，余下继续持有", None),
        ("确认退出", "卖出两成交易仓", None),
        ("部分退出", "先卖出一半", None),
        ("一起平掉", "剩余股票和看跌期权一起卖出", None),
    ],
)
def test_an_answer_that_sells_says_how_much_or_leaves_it_to_the_reader(label, then, percent):
    outcome = {"key": "a", "label": label, "then": then}
    assert price_asks.sells(outcome) and price_asks.portion(outcome) == percent


@pytest.mark.parametrize(
    ("label", "then"),
    [
        ("暂不退出", "继续持有"),
        ("继续持有", "跌破48美元再清仓"),
        ("继续持有", "本次不发出退出或撤单指令"),
        ("继续持有", "保留止盈单不变"),
        ("上移止损", "把止损上移到50美元"),
        ("确认", "撤销全部止盈单，继续持有"),
        ("维持持仓", "其他退出条件继续有效"),
        ("暂不处理", "下次收盘再次复核是否退出"),
        ("期权平仓", "把看跌期权卖出平仓"),
        ("结束监测", "结束本轮退出监测，不补发卖单"),
        ("加仓", "买入第二批"),
    ],
)
def test_an_answer_that_leaves_the_shares_alone_opens_no_ticket(label, then):
    assert not price_asks.sells({"key": "a", "label": label, "then": then})


def test_an_answer_says_whether_the_price_is_watched_again():
    def comes_back(label, then=""):
        return plan.comes_back({"key": "a", "label": label, "then": then})

    assert comes_back("暂不退出", "继续持有") and comes_back("继续持有", "本次不发出退出或撤单指令")
    assert comes_back("确认", "撤销剩余买单，下次收盘再次复核")
    assert not comes_back("确认退出", "卖出全部持仓") and not comes_back("暂不退出", "不再复核这个价位")


async def test_a_close_at_the_price_brings_the_question_once_and_decides_nothing(app, held, closes):
    broker, _ = held
    aid = save(app, question(), "NVDA")
    waiting = shown(app, aid)
    assert waiting["asks"] and not waiting["unwatched"] and "不高于 50 美元" in waiting["recurring"]
    await closes(FRIDAY, 50.01)
    assert not told(app) and not app.store.plan_states(aid)

    await closes(MONDAY, 49.5)
    [push] = told(app)
    assert push["prompt"] and push["plan_step"] == "c1" and "收盘跌至50美元或以下" in push["title"]
    text = "\n".join(push["lines"])
    assert "2031-01-06 正式收盘价 49.5 美元" in text and "持有 40 股，可卖 40 股" in text
    assert "确认退出" in text and "暂不退出" in text and "不会替你卖出或撤单" in text
    asked = shown(app, aid)
    assert asked["status"] == "due" and asked["proposed_outcome"] is None
    assert not any(outcome["happened"] for outcome in asked["outcomes"])
    [item] = app.planner.pending()
    assert item["status"] == "due" and "49.5" in item["reading"] and "advice" not in item

    # Unanswered, it stays where it is, and is not pushed again: not that evening, nor at another close.
    await closes(MONDAY, 49.5)
    await closes(TUESDAY, 48)
    assert len(told(app)) == 1 and verdict(app, aid)["asked"]["day"] == "2031-01-06"
    assert not broker.sent and not app.store.event_reviews(aid)


async def test_the_sale_an_answer_calls_for_is_drafted_until_one_is_sent(app, held, closes):
    broker, desk = held
    aid = save(app, question(), "NVDA")
    await closes(MONDAY, 49.5)
    leave, stay = shown(app, aid)["outcomes"]
    assert (leave["exit"]["shares"], leave["exit"]["limit_price"]) == (40, 51.0)  # the bid as it is now
    assert leave["exit"]["side"] == "sell" and leave["exit"]["type"] == "limit" and "exit" not in stay

    assert not app.planner.unsent()
    app.planner.resolve("NVDA", "c1", "a")
    app.store.mark_step(aid, "NVDA", "c1", settled_at=iso(utcnow()))  # the desk keeps the real time
    assert not broker.sent and not app.planner.pending()
    [item] = app.planner.unsent()  # decided, and nothing sent: the overview goes on saying so
    assert (item["kind"], item["step"], item["status"]) == ("exit", "c1", "due")
    assert "还没有提交" in item["label"]
    [leave, _] = shown(app, aid)["outcomes"]
    assert leave["happened"] and leave["exit"]["shares"] == 40
    ticket = {k: leave["exit"][k] for k in ("side", "type", "shares", "limit_price", "time_in_force")}
    prepared = await desk.prepare(app.store.watch("NVDA"), ticket)
    assert "exit" in shown(app, aid)["outcomes"][0]  # looked at, and not sent
    await desk.submit(app.store.watch("NVDA"), prepared["confirmation"])
    assert len(broker.sent) == 1 and "exit" not in shown(app, aid)["outcomes"][0]
    assert not app.planner.unsent()


async def test_an_answer_that_changes_nothing_is_asked_for_again_at_another_close(app, held, closes):
    aid = save(app, question(), "NVDA")
    await closes(MONDAY, 49.5)
    [unchanged] = app.planner.resolve("NVDA", "c1", "b")
    assert "计划不变" in unchanged and "再次提醒" in unchanged
    kept = shown(app, aid)
    assert kept["status"] == "waiting" and "暂不退出" in kept["verdict"]["reasoning"]
    assert not any(outcome["happened"] for outcome in kept["outcomes"]) and not app.planner.pending()

    await closes(MONDAY, 49.5)  # the close they have answered
    assert len(told(app)) == 1
    await closes(TUESDAY, 49.9)
    assert len(told(app)) == 2 and "2031-01-07" in told(app)[1]["lines"][0]


async def test_a_touched_price_has_to_leave_and_come_again_before_it_asks_again(app, held, monkeypatch):
    aid = save(app, question(**TOUCH), "NVDA")
    monday = datetime.combine(MONDAY, time(10, 30), MARKET_TZ)
    await trade(app, monkeypatch, monday, 50.2)
    assert not told(app)
    await trade(app, monkeypatch, monday, 49.9)
    assert len(told(app)) == 1 and "10:30 成交价 49.9 美元" in told(app)[0]["lines"][0]
    app.planner.resolve("NVDA", "c1", "b")

    tuesday = monday + timedelta(days=1)
    await trade(app, monkeypatch, tuesday, 49)  # it never left
    assert len(told(app)) == 1
    await trade(app, monkeypatch, tuesday, 50.5)
    assert verdict(app, aid)["kept"]["left"]
    await trade(app, monkeypatch, tuesday, 49.8)
    assert len(told(app)) == 2

    # Answered again, it may come back the same day as often as it likes.
    app.planner.resolve("NVDA", "c1", "b")
    await trade(app, monkeypatch, tuesday, 50.5)
    await trade(app, monkeypatch, tuesday, 49.8)
    assert len(told(app)) == 2


async def test_without_shares_nothing_is_asked_and_a_purchase_is_not_judged_by_an_earlier_close(
    app, held, closes
):
    broker, _ = held
    broker.shares = {}
    await app.research.refresh_portfolio()
    aid = save(app, question(), "NVDA")
    assert "没有持股" in shown(app, aid)["observation"]["detail"]
    await closes(FRIDAY, 49)
    broker.shares = {"NVDA": 10.0}  # bought once the session was over
    await app.research.refresh_portfolio()
    await closes(FRIDAY, 49)
    assert not told(app) and shown(app, aid)["observation"] is None
    await closes(MONDAY, 49)
    assert "持有 10 股" in "\n".join(told(app)[0]["lines"])

    # What to buy at a price is asked of anybody.
    broker.shares = {}
    await app.research.refresh_portfolio()
    buying = question(when="每个交易日正式收盘后核对", question="收盘价不高于50美元时，是否买入第一批？")
    buying["outcomes"] = [
        {"key": "a", "label": "买入", "evidence": "读者确认买入。", "then": "按计划买入第一批"},
        {"key": "b", "label": "暂不买入", "evidence": "读者暂不买入。", "then": "继续观察"},
    ]
    aid = save(app, buying, "NVDA")
    assert shown(app, aid)["observation"] is None
    await closes(TUESDAY, 48)
    assert len(told(app)) == 2 and "当前没有持股" in "\n".join(told(app)[1]["lines"])


async def test_an_account_that_cannot_be_read_holds_the_question_up_for_three_minutes(
    app, held, closes, monkeypatch
):
    broker, _ = held
    aid = save(app, question(), "NVDA")
    broker.account = AsyncMock(side_effect=SourceError("alpaca", "Example outage"))
    await app.research.refresh_portfolio()
    now = await closes(MONDAY, 49)
    assert not told(app) and app.reviews.asks.waiting and not app.store.plan_states(aid)
    await look(app, monkeypatch, now + timedelta(minutes=2))
    assert not told(app)
    await look(app, monkeypatch, now + timedelta(minutes=3))
    assert "暂时读不到持仓" in "\n".join(told(app)[0]["lines"]) and not app.reviews.asks.waiting
    assert "exit" not in shown(app, aid)["outcomes"][0]  # nothing is drafted on a holding nobody knows


async def test_an_answer_taken_back_reopens_the_question_it_was_given_to(app, held, closes):
    aid = save(app, question(), "NVDA")
    # Given before the price came, and taken back: the price is watched as before.
    app.planner.resolve("NVDA", "c1", "a")
    app.planner.resolve("NVDA", "c1", None)
    assert shown(app, aid)["status"] == "waiting" and not verdict(app, aid)
    await closes(MONDAY, 49)
    app.planner.resolve("NVDA", "c1", "a")
    assert shown(app, aid)["status"] == "done"
    app.planner.resolve("NVDA", "c1", None)
    asked = shown(app, aid)
    assert asked["status"] == "due" and "49 美元" in asked["verdict"]["reasoning"]
    assert not any(outcome["happened"] for outcome in asked["outcomes"]) and len(told(app)) == 1


async def test_reminders_only_still_ask_and_a_price_nothing_can_check_is_the_readers(app, held, closes):
    app.settings.update({"plan": {"checkpoint_mode": "remind"}})
    aid = save(app, question(), "NVDA")
    assert not shown(app, aid)["unwatched"]
    await closes(MONDAY, 49)
    assert len(told(app)) == 1
    app.research.history = type("NoCloses", (), {})()
    aid = save(app, question(), "NVDA")
    assert shown(app, aid)["unwatched"]


def test_a_new_plan_that_asks_the_same_goes_on_where_the_old_one_stood():
    def written(point):
        return {"checkpoints": [point], "entries": [], "stop": None, "targets": []}

    asked = {"by": "指标", "answer": "", "asked": {"day": "2031-01-06", "price": 49}}
    kept = {"kept": {"day": "2031-01-06", "label": "暂不退出", "outcome": "b"}}
    due = {"status": "due", "due_at": "x", "told_at": "x", "settled_at": None, "verdict": asked}
    waiting = {"status": "waiting", "due_at": None, "told_at": None, "settled_at": None, "verdict": kept}
    before, same = question(), question(id="c4", when="持仓后，每个交易日正式收盘后核对")
    same["outcomes"] = same["outcomes"][::-1]
    same["outcomes"][0]["key"], same["outcomes"][1]["key"] = "a", "b"

    states: dict = {}
    price_asks.carry("NVDA", written(before), written(same), {"c1": due}, states)
    assert states["c4"] == due
    states = {}
    price_asks.carry("NVDA", written(before), written(same), {"c1": waiting}, states)
    assert states["c4"]["verdict"]["kept"] == kept["kept"] | {"outcome": "a"}  # by its name, not its letter
    states = {}
    other = question(id="c4", what="收盘跌至45美元或以下", question="收盘价不高于45美元时，是否退出？")
    other["outcomes"][0]["evidence"] = "正式收盘价不高于45美元，且读者确认退出。"
    other["outcomes"][1]["then"] = "继续持有，之后收盘再次不高于45美元时重新复核"
    price_asks.carry("NVDA", written(before), written(other), {"c1": due}, states)
    assert not states


async def test_a_review_line_at_the_same_price_is_not_put_to_the_reader_twice(app, held):
    lines = [
        {"id": "v1", "kind": "review_down", "price": 50.0, "basis": "close", "sell_pct": 0, "why": "复核"},
        {"id": "v2", "kind": "review_down", "price": 45.0, "basis": "close", "sell_pct": 0, "why": "复核"},
        {"id": "v3", "kind": "review_up", "price": 50.0, "basis": "touch", "sell_pct": 30, "why": "减仓"},
    ]
    point = question()
    aid = save(app, point, "NVDA")
    advisory, table = app.planner._current("NVDA")
    for line in lines:
        line |= {"after": [], "until": [], "denominator": "remaining"}
    advisory["analysis"]["plan"]["price_checks"] = table["price_checks"] = lines
    assert [line["id"] for line in app.planner.review_lines(advisory, table)] == ["v2", "v3"]
    app.store.mark_step(aid, "NVDA", "c1", status="done", verdict={"answer": "a", "by": "你"})
    assert [line["id"] for line in app.planner.review_lines(advisory, table)] == ["v2", "v3"]


def test_shares_under_puts_stay_out_of_the_drafted_sale():
    outcome = {"key": "a", "label": "确认退出", "then": "退出全部未受保护持仓"}
    draft = price_asks.PriceAsks.draft(outcome, {"bid": 49.876, "price": 50}, 230.5, 1)
    assert (draft["shares"], draft["limit_price"]) == (130, 49.88)
    assert any("100 股不在这张单里" in line for line in draft["basis"])
    assert price_asks.PriceAsks.draft(outcome, {"bid": 49}, 80, 1) is None  # the put answers for them all
    unsaid = price_asks.PriceAsks.draft({"key": "a", "label": "减仓", "then": ""}, {"price": 50}, 10, 0)
    assert unsaid["shares"] is None and unsaid["warnings"] and unsaid["limit_price"] == 50


def test_the_session_an_answer_speaks_for_ends_with_its_bell():
    rule = market_checks.recurring(question(), "TEST")
    evening, morning = DUE.replace(hour=16, minute=30), DUE.replace(hour=10)
    assert rule.spoken_for(evening) == FRIDAY and rule.spoken_for(morning) == FRIDAY - timedelta(days=1)
    touched = market_checks.recurring(question(**TOUCH), "TEST")
    assert touched.spoken_for(morning) == FRIDAY
    assert touched.spoken_for(morning.replace(hour=9, minute=0)) == FRIDAY - timedelta(days=1)
