"""Prices that only bring the reader a question. All plans, prices, dates and accounts are fictional.

How the words of a plan are read has its own tests (``test_price_words.py``)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from unittest.mock import AsyncMock

import pytest
from test_checkpoint_reviews import DUE, app, event, save
from test_position_reviews import DOWN, UP, normal
from test_service import Broker, planned, resting, trading_desk

from advisor import checkpoint_reviews, planner, price_asks
from advisor.analytics import market_checks, plan
from advisor.analytics.sale_words import Sale
from advisor.price_asks import Shares
from advisor.sources import SourceError
from advisor.util import MARKET_TZ, iso, parse_iso, utcnow
from advisor.util import market_day as day_of

__all__ = ["app"]  # the fixture

FRIDAY, MONDAY, TUESDAY = date(2031, 1, 3), date(2031, 1, 6), date(2031, 1, 7)
MORNING = datetime.combine(MONDAY, time(10, 30), MARKET_TZ)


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


def touched(**overrides):
    """The same, asked as soon as the price is there."""
    point = question(**(TOUCH | overrides))
    point["outcomes"][0]["evidence"] = "股价不高于50美元，且读者确认退出。"
    point["outcomes"][1]["then"] = "继续持有，之后再次不高于50美元时重新复核"
    return point


def ends_with(outcome: str):
    """The question, for as long as an outcome of another event has not come; and that event."""
    other = question(id="c2", what="监管裁定", when="日期未定", question="是否获批？")
    return question(when=f"{outcome}未发生前，每个交易日正式收盘后核对"), other


def plans(app, *points, lines=(), **extra):
    """File a plan with these questions, and these lines to look at the holding or sales of an outcome."""
    written = normal(list(lines), events=list(points))
    analysis = {"summary": "test", "position_cap_pct": 5, "plan": written}
    return save(app, points[0], "NVDA", analysis=analysis, **extra)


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


def answer(app, key):
    return app.planner.resolve("NVDA", "c1", key)


def lines_of(app):
    """The lines to look at the holding again that no question of the plan speaks for."""
    return [line["id"] for line in app.planner.review_lines(*app.planner._current("NVDA"))]


async def settle(app):
    while app._tasks:
        await asyncio.gather(*list(app._tasks))


@pytest.fixture
async def held(app, monkeypatch):
    """The reader's account, holding 40 shares, with the desk ready to take their orders, and a source
    of official closes that has none yet."""
    broker = Broker()
    broker.last_trade = 51.0
    desk, _, _ = await trading_desk(app, broker)
    monkeypatch.setattr(app.research.history, "regular_closes", AsyncMock(return_value=[]), raising=False)
    return broker, desk


def session(day: date, price: float, ends: time = time(16)) -> dict:
    """An official close as the source has it."""
    ended = iso(datetime.combine(day, ends, MARKET_TZ))
    return {"symbol": "NVDA", "price": price, "source": "Example", "date": str(day), "session_end": ended}


@pytest.fixture
def closes(app, monkeypatch):
    """End a session at a price, and let the service look at it. ``before``: the session it follows."""

    async def end(day: date, price: float, *before: tuple[date, float]) -> datetime:
        rows = [session(*row) for row in (*before, (day, price))]
        source = AsyncMock(return_value=rows)
        monkeypatch.setattr(app.research.history, "regular_closes", source, raising=False)
        return await look(app, monkeypatch, datetime.combine(day, time(16, 30), MARKET_TZ))

    return end


async def look(app, monkeypatch, now: datetime, *, afresh: bool = True) -> datetime:
    """Let the service look at its plans, ``afresh`` with nothing left of what it read before."""
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    monkeypatch.setattr(planner, "utcnow", lambda: now)
    if afresh:
        app.reviews.reader.clear()
        app.reviews._checked_close.clear()
    await app.reviews.cycle()
    await settle(app)
    return now


async def trade(app, monkeypatch, moment: datetime, *prices: float) -> None:
    """Trades of the regular session a second apart, as refreshes of the quotes bring them."""
    for seconds, price in enumerate(prices):
        at = moment + timedelta(seconds=seconds)
        monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda at=at: at)
        monkeypatch.setattr(planner, "utcnow", lambda at=at: at)
        current = app.planner._current("NVDA")
        app.reviews.observe_quote(*current, {"price": price, "as_of": iso(at)}, at)
        await settle(app)


@pytest.fixture
def stream(app, monkeypatch):
    """Prices as the stream brings them, four seconds apart: which of them the plan was looked at for."""
    heard = iter(range(0, 100_000, 4))

    async def push(moment: datetime, *prices: float) -> list[bool]:
        looked = []
        for price in prices:
            second = next(heard)
            at = moment + timedelta(seconds=second)
            quote = {"price": price, "bid": price, "as_of": iso(at)}
            monkeypatch.setattr(planner, "is_market_open", lambda: True)
            monkeypatch.setattr(planner, "monotonic", lambda second=second: second)
            monkeypatch.setattr(planner, "market_day", lambda when=None, at=at: day_of(when or at))
            monkeypatch.setattr(planner, "utcnow", lambda at=at: at)
            monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda at=at: at)
            monkeypatch.setattr(app.research, "quote", lambda symbol, quote=quote: quote)
            named = app.planner.pushed({"NVDA": (price, quote["as_of"])})
            if named:
                await app.planner._price_steps("NVDA", True, False, named["NVDA"])
            await settle(app)
            looked.append(bool(named))
        return looked

    return push


# ---------- the question ----------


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
    assert not broker.sent and not app.store.event_reviews(aid) and not app.llm.structured.called


async def test_an_answer_that_changes_nothing_is_asked_for_again_at_another_close(app, held, closes):
    aid = save(app, question(), "NVDA")
    await closes(MONDAY, 49.5)
    [unchanged] = answer(app, "b")
    assert "计划不变" in unchanged and "再次提醒" in unchanged
    kept = shown(app, aid)
    assert kept["status"] == "waiting" and "暂不退出" in kept["verdict"]["reasoning"]
    assert not any(outcome["happened"] for outcome in kept["outcomes"]) and not app.planner.pending()

    await closes(MONDAY, 49.5)  # the close they have answered
    assert len(told(app)) == 1
    await closes(TUESDAY, 49.9)
    assert len(told(app)) == 2 and "2031-01-07" in told(app)[1]["lines"][0]


async def test_a_touched_price_has_to_leave_and_come_again_before_it_asks_again(app, held, monkeypatch):
    aid = save(app, touched(), "NVDA")
    await trade(app, monkeypatch, MORNING, 50.2, 49.9)
    assert len(told(app)) == 1 and "10:30 成交价 49.9 美元" in told(app)[0]["lines"][0]
    [unchanged] = answer(app, "b")
    assert "价格离开后再次" in unchanged

    tuesday = MORNING + timedelta(days=1)
    await trade(app, monkeypatch, tuesday, 49)  # it never left
    assert len(told(app)) == 1
    await trade(app, monkeypatch, tuesday + timedelta(minutes=1), 50.5)
    left = verdict(app, aid)["kept"]["left"]
    assert parse_iso(left) == tuesday + timedelta(minutes=1)
    # One trade cannot leave the line and be back on it, and a quote made before it left says nothing.
    await trade(app, monkeypatch, tuesday + timedelta(seconds=30), 49.8)
    assert len(told(app)) == 1
    await trade(app, monkeypatch, tuesday + timedelta(minutes=2), 49.8)
    assert len(told(app)) == 2

    # Answered again, it may come back the same day as often as it likes.
    answer(app, "b")
    await trade(app, monkeypatch, tuesday + timedelta(minutes=3), 50.5, 49.8)
    assert len(told(app)) == 2


async def test_a_price_made_before_the_answer_does_not_count_as_having_left(app, held, monkeypatch):
    aid = save(app, touched(), "NVDA")
    await trade(app, monkeypatch, MORNING, 49.9)
    answer(app, "b")
    await trade(app, monkeypatch, MORNING - timedelta(seconds=20), 50.5)  # it came in late
    assert not verdict(app, aid)["kept"].get("left")


async def test_a_price_looked_up_at_a_set_time_is_asked_about_each_session(app, held, monkeypatch):
    save(app, touched(when="持仓期间，每个交易日美东10:30核价"), "NVDA")
    await trade(app, monkeypatch, MORNING, 49.9)
    [unchanged] = answer(app, "b")
    assert "10:30 ET" in unchanged
    await trade(app, monkeypatch, MORNING + timedelta(days=1), 49)
    assert len(told(app)) == 2


async def test_with_another_condition_beside_it_a_price_leaves_that_one_to_the_reader(app, held, closes):
    """A price that decided nothing by itself is not asked about every evening it stands there."""
    point = question()
    point["outcomes"][0]["evidence"] = "正式收盘价不高于50美元，且市场未同步下跌。"
    aid = save(app, point, "NVDA")
    assert shown(app, aid)["partial"] and "其他条件由你核对" in shown(app, aid)["recurring"]
    await closes(MONDAY, 49)
    assert "其他条件由你对照核对" in told(app)[0]["lines"][0]
    [unchanged] = answer(app, "b")
    assert "离开这个价位后" in unchanged
    await closes(TUESDAY, 48)
    assert len(told(app)) == 1
    await closes(date(2031, 1, 8), 51)
    await closes(date(2031, 1, 9), 49)
    assert len(told(app)) == 2


# ---------- which close, and which price ----------


async def test_a_close_missed_an_evening_is_still_asked_about_beside_the_latest(app, held, closes):
    save(app, question(), "NVDA")
    await closes(TUESDAY, 53, (MONDAY, 49))
    [push] = told(app)
    assert "2031-01-06 正式收盘价 49 美元" in push["lines"][0]
    assert "最近一次（2031-01-07）收盘价是 53 美元" in push["lines"][0]


async def test_of_two_closes_at_the_price_the_latest_is_asked_about(app, held, closes):
    save(app, question(), "NVDA")
    await closes(TUESDAY, 48, (MONDAY, 49))
    [push] = told(app)
    assert "2031-01-07 正式收盘价 48 美元" in push["lines"][0] and "最近一次" not in push["lines"][0]


async def test_a_question_from_the_next_session_on_is_not_put_at_the_close_of_the_day_it_was_written(
    app, held, closes
):
    point = question(when="下一交易日起，每个交易日正式收盘后核对")
    save(app, point, "NVDA", created_at=iso(datetime.combine(MONDAY, time(11), MARKET_TZ)))
    await closes(MONDAY, 49)
    assert not told(app)
    await closes(TUESDAY, 49)
    assert len(told(app)) == 1


async def test_after_a_holiday_the_close_before_it_is_read(app, held, monkeypatch):
    save(app, question(), "NVDA")
    eve = datetime(2031, 11, 26, 16, tzinfo=MARKET_TZ)
    rows = [session(eve.date(), 49)]
    source = AsyncMock(side_effect=lambda symbol, day, now: rows if day == eve.date() else [])
    calendar = AsyncMock(return_value=[((eve - timedelta(hours=6.5)).timestamp(), eve.timestamp())])
    monkeypatch.setattr(app.research.history, "regular_closes", source)
    monkeypatch.setattr(app.research.history, "intraday_calendar", calendar, raising=False)
    await look(app, monkeypatch, eve + timedelta(days=1, hours=2))
    assert [call.args[1] for call in source.await_args_list] == [date(2031, 11, 27), eve.date()]
    assert len(told(app)) == 1


async def test_a_day_that_closes_early_counts_from_its_own_bell(app, held, monkeypatch):
    save(app, question(), "NVDA")
    rows = [session(date(2031, 11, 28), 49, time(13))]
    monkeypatch.setattr(app.research.history, "regular_closes", AsyncMock(return_value=rows))
    await look(app, monkeypatch, datetime(2031, 11, 28, 13, 6, tzinfo=MARKET_TZ))
    assert len(told(app)) == 1


async def test_streamed_prices_ask_and_hear_the_price_leave_and_come_again(app, held, stream):
    aid = save(app, touched(), "NVDA")
    assert await stream(MORNING, 50.2, 49.9, 49.9) == [False, False, True]
    assert len(told(app)) == 1
    assert not app.planner._touching("NVDA").steps  # nothing more to compare a price with until they answer
    answer(app, "b")
    tuesday = MORNING + timedelta(days=1)
    assert await stream(tuesday, 49, 49) == [False, False]
    assert await stream(tuesday, 50.5, 50.5) == [False, True] and verdict(app, aid)["kept"]["left"]
    assert await stream(tuesday, 49.8, 49.8) == [False, True]
    assert len(told(app)) == 2


async def test_a_price_on_the_line_is_not_yet_below_it(app, held, stream):
    point = touched(what="股价跌破50美元", question="股价低于50美元时，是否退出？")
    point["outcomes"][0]["evidence"] = "股价低于50美元，且读者确认退出。"
    point["outcomes"][1]["then"] = "继续持有"
    save(app, point, "NVDA")
    # A crossing that began on the line is none: the price has to stay under it.
    assert await stream(MORNING, 50, 49.9) == [False, False] and not told(app)
    assert await stream(MORNING, 49.9) == [True] and len(told(app)) == 1


async def test_a_question_names_only_events_the_plan_has(app, held, closes):
    aid = plans(app, ends_with("c9.a")[0])
    assert shown(app, aid)["unwatched"] and not shown(app, aid)["asks"]
    await closes(MONDAY, 49)
    assert not told(app)


async def test_a_price_no_source_here_can_read_is_the_readers_to_watch(app, held, closes, monkeypatch):
    aid = save(app, question(), "NVDA")
    assert not shown(app, aid)["unwatched"]
    monkeypatch.setattr(app.research, "history", type("NoCloses", (), {})())
    aid = save(app, question(), "NVDA")
    assert shown(app, aid)["unwatched"]


async def test_reminders_only_still_ask(app, held, closes):
    app.settings.update({"plan": {"checkpoint_mode": "remind"}})
    save(app, question(), "NVDA")
    await closes(MONDAY, 49)
    assert len(told(app)) == 1


# ---------- what the reader holds ----------


async def test_without_shares_nothing_is_asked_and_a_purchase_is_not_judged_by_an_earlier_close(
    app, held, closes, monkeypatch
):
    broker, _ = held
    broker.shares = {}
    await app.research.refresh_portfolio()
    aid = save(app, question(), "NVDA")
    assert "没有持股" in shown(app, aid)["observation"]["detail"]
    # The bell has gone and its close is still to come when the shares are bought.
    await look(app, monkeypatch, datetime.combine(MONDAY, time(16, 6), MARKET_TZ))
    broker.shares = {"NVDA": 10.0}
    await app.research.refresh_portfolio()
    assert shown(app, aid)["observation"] is None
    await closes(MONDAY, 49)
    assert not told(app)
    await closes(TUESDAY, 49)
    assert "持有 10 股" in "\n".join(told(app)[0]["lines"])


async def test_an_empty_account_at_the_bell_is_noted_while_the_close_is_not_read_again(
    app, held, monkeypatch
):
    """The close looked for just before the bell is not looked for again for three minutes."""
    broker, _ = held
    broker.shares = {}
    await app.research.refresh_portfolio()
    save(app, question(), "NVDA")
    bell, source = datetime.combine(MONDAY, time(16), MARKET_TZ), app.research.history.regular_closes
    await look(app, monkeypatch, bell - timedelta(minutes=1))
    asked = source.await_count
    await look(app, monkeypatch, bell, afresh=False)
    assert source.await_count == asked
    broker.shares = {"NVDA": 10.0}
    await app.research.refresh_portfolio()
    source.return_value = [session(MONDAY, 49)]
    await look(app, monkeypatch, bell + timedelta(minutes=6))
    assert source.await_count > asked and not told(app)


async def test_what_to_buy_at_a_price_is_asked_of_anybody(app, held, closes):
    broker, _ = held
    broker.shares = {}
    await app.research.refresh_portfolio()
    buying = question(when="每个交易日正式收盘后核对", question="收盘价不高于50美元时，是否买入第一批？")
    buying["outcomes"] = [
        {"key": "a", "label": "买入", "evidence": "读者确认买入。", "then": "按计划买入第一批"},
        {"key": "b", "label": "暂不买入", "evidence": "读者暂不买入。", "then": "继续观察"},
    ]
    aid = save(app, buying, "NVDA")
    assert shown(app, aid)["observation"] is None
    await closes(MONDAY, 48)
    assert len(told(app)) == 1 and "当前没有持股" in "\n".join(told(app)[0]["lines"])
    assert not any(row["sells"] for row in shown(app, aid)["outcomes"])


async def test_an_account_that_cannot_be_read_holds_the_question_up_for_three_minutes(
    app, held, monkeypatch, stream
):
    broker, _ = held
    aid = save(app, touched(), "NVDA")
    broker.account = AsyncMock(side_effect=SourceError("alpaca", "Example outage", 401))
    await app.research.refresh_portfolio()
    # Its price is listened to all the same: nobody knows that they hold nothing.
    assert await stream(MORNING, 49, 49) == [False, True]
    asks = app.reviews.asks
    assert not told(app) and asks.waiting and not app.store.plan_states(aid)
    asks.cycle(MORNING + timedelta(minutes=2))
    await settle(app)
    assert not told(app)

    # A restart keeps what was read, and gives the account no more than a minute on top.
    began = MORNING + timedelta(minutes=2, seconds=30)
    monkeypatch.setattr(price_asks, "utcnow", lambda: began)
    app.reviews.asks = asks = price_asks.PriceAsks(app.reviews)
    assert asks.waiting
    asks.cycle(began)
    await settle(app)
    assert not told(app)
    asks.cycle(MORNING + timedelta(minutes=3, seconds=30))
    await settle(app)
    [push] = told(app)
    assert "成交价 49 美元" in push["lines"][0] and "暂时读不到持仓" in "\n".join(push["lines"])
    assert not asks.waiting and not app.store.cache_get("price-ask:met")
    leave = shown(app, aid)["outcomes"][0]
    assert "exit" not in leave and "unsold" not in leave  # nothing is said of a holding nobody knows


async def test_the_wait_after_a_long_stop_is_a_minute(app, held, monkeypatch):
    broker, _ = held
    save(app, touched(), "NVDA")
    broker.account = AsyncMock(side_effect=SourceError("alpaca", "Example outage"))
    await app.research.refresh_portfolio()
    await trade(app, monkeypatch, MORNING, 49)
    back = MORNING + timedelta(minutes=40)
    monkeypatch.setattr(price_asks, "utcnow", lambda: back)
    app.reviews.asks = asks = price_asks.PriceAsks(app.reviews)
    for seconds, pushed in ((0, 0), (59, 0), (60, 1)):
        asks.cycle(back + timedelta(seconds=seconds))
        await settle(app)
        assert len(told(app)) == pushed


async def test_an_answer_given_while_the_account_is_awaited_is_the_last_word(app, held, monkeypatch):
    broker, _ = held
    aid = save(app, touched(), "NVDA")
    broker.account = AsyncMock(side_effect=SourceError("alpaca", "Example outage"))
    await app.research.refresh_portfolio()
    await trade(app, monkeypatch, MORNING, 49)
    answer(app, "b")
    app.reviews.asks.cycle(MORNING + timedelta(minutes=3))
    await settle(app)
    assert not told(app) and shown(app, aid)["status"] == "waiting" and not app.reviews.asks.waiting


# ---------- the sale an answer calls for ----------


async def test_the_sale_an_answer_calls_for_is_drafted_until_one_is_sent(app, held, closes):
    broker, desk = held
    aid = save(app, question(), "NVDA")
    await closes(MONDAY, 49.5)
    leave, stay = shown(app, aid)["outcomes"]
    assert (leave["exit"]["shares"], leave["exit"]["limit_price"]) == (40, 51.0)  # the bid as it is now
    assert leave["exit"]["side"] == "sell" and leave["exit"]["type"] == "limit" and "exit" not in stay
    assert shown(app, aid)["answered_at"] is None

    assert not app.planner.unsent()
    answer(app, "a")
    app.store.mark_step(aid, "NVDA", "c1", settled_at=iso(utcnow()))  # the desk keeps the real time
    assert not broker.sent and not app.planner.pending()
    [item] = app.planner.unsent()  # decided, and nothing sent: the overview goes on saying so
    assert (item["kind"], item["step"], item["status"]) == ("exit", "c1", "due")
    # What the pages put a sale off by: the same on the overview as on the card.
    assert "还没有提交" in item["label"] and item["due"] == shown(app, aid)["answered_at"] is not None
    [leave, _] = shown(app, aid)["outcomes"]
    assert leave["happened"] and leave["exit"]["shares"] == 40
    ticket = {k: leave["exit"][k] for k in ("side", "type", "shares", "limit_price", "time_in_force")}
    prepared = await desk.prepare(app.store.watch("NVDA"), ticket)
    assert "exit" in shown(app, aid)["outcomes"][0]  # looked at, and not sent
    await desk.submit(app.store.watch("NVDA"), prepared["confirmation"])
    assert len(broker.sent) == 1 and "exit" not in shown(app, aid)["outcomes"][0]
    assert not app.planner.unsent()


async def test_only_a_sale_sent_to_this_account_since_the_answer_ends_it(app, held, closes):
    broker, _ = held
    save(app, question(), "NVDA")
    await closes(MONDAY, 49)
    answer(app, "a")
    since = iso(utcnow() - timedelta(minutes=1))
    app.store.mark_step(app.store.latest_advisory("NVDA")["id"], "NVDA", "c1", settled_at=since)

    def send(number, side, account=broker.account_id, status="submitted", **request):
        order = {"symbol": "NVDA", "client_order_id": str(number), "paper": True, "account_id": account}
        app.store.open_order(order | {"request": {"side": side, "qty": 1} | request})
        app.store.settle_order(str(number), status)

    send(1, "sell", account="another-account")
    send(2, "sell", status="rejected")
    send(3, "sell", legs=[{"side": "sell"}])  # an order in options
    send(4, "buy")
    assert app.planner.unsent()
    send(5, "sell")
    for number in range(6, 40):  # however many others follow it
        send(number, "buy")
    assert not app.planner.unsent()


async def test_the_push_and_the_ticket_count_the_same_shares(app, held, closes):
    broker, _ = held
    broker.working = [resting("11111111-1111-4111-8111-111111111111", "sell", "limit", 30, limit=70)]
    await app.research.refresh_portfolio()
    aid = save(app, question(), "NVDA")
    await closes(MONDAY, 49)
    assert "持有 40 股，可卖 10 股" in "\n".join(told(app)[0]["lines"])
    assert shown(app, aid)["outcomes"][0]["exit"]["shares"] == 10

    broker.working[0]["shares"] = 40.0
    await app.research.refresh_portfolio()
    leave = shown(app, aid)["outcomes"][0]
    assert "exit" not in leave and "没有可以卖出的股份" in leave["unsold"]


async def test_what_is_asked_keeps_the_shares_a_put_answers_for_out_of_the_ticket(app, held):
    broker, _ = held
    broker.shares = {"NVDA": 200.0}
    await app.research.refresh_portfolio()
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "strike": 50.0, "contracts": 1.0}
    app.research.option_holdings = {"NVDA": [put | {"expiry": "2099-01-15"}]}

    def drafted(asked):
        point = question(question=f"收盘价不高于50美元时，是否退出{asked}？")
        point["outcomes"][0]["then"] = "按原计划执行"
        return shown(app, save(app, point, "NVDA"))["outcomes"][0]["exit"]["shares"]

    assert drafted("全部持仓") == 200 and drafted("全部未受保护持仓") == 100


async def test_orders_that_cannot_be_read_leave_the_quantity_to_the_reader(app, held, monkeypatch):
    broker, _ = held
    aid = save(app, touched(), "NVDA")
    broker.open_orders = AsyncMock(side_effect=SourceError("alpaca", "Example outage"))
    await app.research.refresh_portfolio()
    await trade(app, monkeypatch, MORNING, 49)
    app.reviews.asks.cycle(MORNING + timedelta(minutes=3))
    await settle(app)
    assert "持有 40 股。挂单暂时读不到" in "\n".join(told(app)[0]["lines"])
    draft = shown(app, aid)["outcomes"][0]["exit"]
    assert draft["shares"] is None and "挂单暂时读不到" in draft["warnings"][0]


async def test_a_sale_the_plan_has_a_step_for_is_not_drafted_beside_it(app, held, closes):
    sale = {"kind": "sell", "price": None, "sell_pct": 30, "basis": "touch", "why": "减持"}
    _, other = ends_with("c2.a")
    aid = plans(app, question(), other, lines=[sale | {"after": ["c1.a", "c2.a"]}])
    await closes(MONDAY, 49)
    leave = shown(app, aid)["outcomes"][0]
    assert leave["sells"] and "exit" not in leave and "unsold" not in leave
    app.planner.resolve("NVDA", "c2", "a")  # the same step came into force through another event
    assert "exit" not in shown(app, aid)["outcomes"][0]
    answer(app, "a")
    assert not app.planner.unsent()


@pytest.mark.parametrize(
    ("sale", "shares", "count"),
    [
        (Sale(100, False), Shares(40, 40, 0, 0, True), 40),
        (Sale(100, True), Shares(140, 140, 0, 1, True), 40),  # a put answers for the other hundred
        (Sale(100, False), Shares(140, 140, 0, 1, True), 140),
        (Sale(50, False), Shares(41, 41, 0, 0, True), 20),
        (Sale(50, True), Shares(141, 141, 0, 1, True), 20),  # half of those no put answers for
        (Sale(1, False), Shares(40, 40, 0, 0, True), 1),
        (Sale(100, False), Shares(40, 10, 30, 0, True), 10),
        # In any doubt the quantity is theirs to fill in.
        (Sale(50, False), Shares(40, 10, 30, 0, True), None),
        (Sale(None, False), Shares(40, 40, 0, 0, True), None),
        (Sale(100, False), Shares(40, 40, 0, 0, False), None),
    ],
)
def test_a_drafted_sale_counts_what_is_free_to_sell(sale, shares, count):
    outcome = question()["outcomes"][0]
    draft = price_asks.PriceAsks.draft(outcome, sale, {"bid": 49.876, "price": 50}, shares)
    assert (draft["shares"], draft["limit_price"]) == (count, 49.88)
    assert bool(draft["warnings"]) == (count is None)
    spared = sale.unprotected and shares.puts
    assert any("100 股不在这张单里" in line for line in draft["basis"]) == bool(spared)


def test_a_drafted_sale_says_where_its_limit_is_from():
    outcome, every, stock = question()["outcomes"][0], Sale(100, False), Shares(40, 40, 0, 0, True)
    without = price_asks.PriceAsks.draft(outcome, every, {"bid": None, "price": 50.5}, stock)
    assert without["limit_price"] == 50.5 and "没有买一价" in without["warnings"][0]
    assert not any("买一价" in line for line in without["basis"])
    unread = price_asks.PriceAsks.draft(outcome, every, None, stock)
    assert unread["limit_price"] is None and "填写限价" in unread["warnings"][0] and unread["shares"] == 40
    protected = Shares(100, 100, 0, 1, True)
    assert price_asks.PriceAsks.draft(outcome, Sale(100, True), None, protected) is None


# ---------- an answer, and taking it back ----------


async def test_an_answer_taken_back_reopens_the_question_it_was_given_to(app, held, closes):
    aid = save(app, question(), "NVDA")
    # Given before the price came, and taken back: the price is watched as before.
    answer(app, "a")
    answer(app, None)
    assert shown(app, aid)["status"] == "waiting" and not verdict(app, aid)
    await closes(MONDAY, 49)
    for given in (["a"], ["b"], ["b", "b"], ["a", "b"]):
        for key in given:
            answer(app, key)
        assert shown(app, aid)["status"] == ("done" if given[-1] == "a" else "waiting")
        answer(app, None)
        asked = shown(app, aid)
        assert asked["status"] == "due" and "49 美元" in asked["verdict"]["reasoning"]
        assert not any(outcome["happened"] for outcome in asked["outcomes"])
        await closes(MONDAY, 49)
        assert len(told(app)) == 1


async def test_an_answer_that_brings_a_new_line_settles_the_question(app, held, closes):
    aid = plans(app, question(), lines=[DOWN | {"price": 45, "after": ["c1.b"]}])
    await closes(MONDAY, 49)
    answer(app, "b")
    assert shown(app, aid)["status"] == "done" and lines_of(app) == ["v1"]
    await closes(TUESDAY, 48)
    assert len(told(app)) == 1


async def test_a_question_stops_with_the_event_that_ends_it(app, held, closes):
    aid = plans(app, *ends_with("c2.a"))
    await closes(MONDAY, 49)
    assert shown(app, aid)["status"] == "due"
    app.planner.resolve("NVDA", "c2", "a")
    ended = shown(app, aid)
    assert ended["status"] == "waiting" and "已出现" in ended["observation"]["detail"]
    assert "停止核价" in ended["recurring"] and not app.planner.pending()
    assert ended["ended"] and not ended["awaited"] and not any(row["open"] for row in ended["outcomes"])
    with pytest.raises(ValueError, match="没有在等这件事"):
        answer(app, "a")
    await closes(TUESDAY, 48)
    assert len(told(app)) == 1 and not app.planner.unsent()
    app.planner.resolve("NVDA", "c2", None)  # it had not come after all: the question is theirs again
    again = shown(app, aid)
    assert again["status"] == "due" and again["awaited"] and all(row["open"] for row in again["outcomes"])
    assert not again["ended"] and len(told(app)) == 1


async def test_an_answer_given_before_its_question_ended_stands(app, held, closes):
    aid = plans(app, *ends_with("c2.a"))
    await closes(MONDAY, 49)
    answer(app, "a")
    app.planner.resolve("NVDA", "c2", "a")
    settled = shown(app, aid)
    assert settled["status"] == "done" and settled["outcomes"][0]["happened"] and not settled["ended"]


async def test_a_question_pauses_while_the_event_that_would_end_it_is_unsettled(app, held, closes):
    aid = plans(app, *ends_with("c2.a"))
    app.store.mark_step(aid, "NVDA", "c2", status="due", verdict={"answer": "unclear", "by": "模型"})
    paused = shown(app, aid)
    assert "暂停核价" in paused["recurring"] and "还没有定论" in paused["observation"]["detail"]
    await closes(MONDAY, 49)
    assert not told(app)


async def test_news_of_what_a_plan_asks_beside_the_price_is_held_against_the_plan(app, held):
    point = question()
    point["outcomes"][0]["evidence"] = "正式收盘价不高于50美元，且公司下调全年指引。"
    row = {"advisory_id": save(app, point, "NVDA"), "event_id": "c1", "symbol": "NVDA"}
    assert app.discovery._route(row) == "checking"


# ---------- beside a line to look at the holding again ----------


async def test_a_line_at_the_same_price_is_not_put_to_the_reader_twice(app, held):
    lines = [DOWN | {"price": 50}, DOWN | {"price": 45}, UP | {"price": 50}]
    aid = plans(app, question(), lines=lines)
    assert lines_of(app) == ["v2", "v3"]
    app.store.mark_step(aid, "NVDA", "c1", status="done", verdict={"answer": "a", "by": "你"})
    assert lines_of(app) == ["v2", "v3"]


async def test_a_line_comes_back_where_its_question_can_no_longer_come(app, held):
    plans(app, *ends_with("c2.a"), lines=[DOWN | {"price": 50}])
    assert not lines_of(app)
    app.planner.resolve("NVDA", "c2", "a")
    assert lines_of(app) == ["v1"]


async def test_a_strict_price_beside_a_line_is_asked_about_on_the_line(app, held, closes):
    point = question(what="收盘跌破50美元", question="收盘价低于50美元时，是否退出？")
    point["outcomes"][0]["evidence"] = "正式收盘价低于50美元，且读者确认退出。"
    point["outcomes"][1]["then"] = "继续持有"
    save(app, point, "NVDA")
    await closes(MONDAY, 50)
    assert not told(app)
    plans(app, point, lines=[DOWN | {"price": 50}])  # the line would have been told at just that price
    assert not lines_of(app)
    await closes(MONDAY, 50)
    assert len(told(app)) == 1


# ---------- the next plan ----------


def goes_on(before, after, state, **normalised):
    """What is known of the first question of a plan under the plan after it."""
    old = {"plan": normal([], events=before)}
    new = {"plan": normal([], events=after, **normalised)}
    states = {"c1": state}
    kept = plan.carried(old["plan"], new["plan"], states)
    price_asks.carry("NVDA", old, new, states, kept)
    return kept


def state_of(rule_point, *, open_question: bool, at="2031-01-06T21:00:00Z"):
    reading = {"day": "2031-01-06", "price": 49, "at": at, "source": "Example"}
    rule = market_checks.recurring(rule_point, "NVDA")
    asked = price_asks.PriceAsks.question(rule, reading)
    if open_question:
        return {"status": "due", "due_at": at, "told_at": at, "settled_at": None, "verdict": asked}
    last = {"outcome": "b", "label": "暂不退出", "day": "2031-01-06", "at": at, "again": "", "asked": reading}
    return {"status": "waiting", "due_at": None, "told_at": None, "settled_at": None} | {
        "verdict": {"by": "指标", "answer": "", "reasoning": "", "kept": last}
    }


def test_a_new_plan_that_asks_the_same_goes_on_where_the_old_one_stood():
    before, same = question(), question(id="c2", when="持仓后，每个交易日正式收盘后核对")
    same["outcomes"] = [same["outcomes"][1] | {"key": "a"}, same["outcomes"][0] | {"key": "b"}]
    first = question(what="美国通胀数据", question="核心通胀是否高于预期？", when="1 月 15 日公布")
    due, waiting = state_of(before, open_question=True), state_of(before, open_question=False)
    kept = goes_on([before], [first, same], due)
    assert kept["c2"] == due and "c1" not in kept
    kept = goes_on([before], [first, same], waiting)
    last = waiting["verdict"]["kept"]
    assert kept["c2"]["verdict"]["kept"] == last | {"outcome": "a"}  # by its name, not by its letter


def another_price():
    other = question(what="收盘跌至45美元或以下", question="收盘价不高于45美元时，是否退出？")
    other["outcomes"][0]["evidence"] = "正式收盘价不高于45美元，且读者确认退出。"
    other["outcomes"][1]["then"] = "继续持有，之后收盘再次不高于45美元时重新复核"
    return other


def another_condition():
    other = question()
    other["outcomes"][0]["evidence"] = "正式收盘价不高于50美元，且市场未同步下跌。"
    return other


def another_scope():
    return question(question="收盘价不高于50美元时，是否退出交易仓？")


def another_sale():
    other = question()
    other["outcomes"][0]["then"] = "卖出一半"
    return other


@pytest.mark.parametrize("other", [another_price, another_condition, another_scope, another_sale])
def test_a_new_plan_that_asks_something_else_starts_over(other):
    before = question()
    for open_question in (True, False):
        assert not goes_on([before], [other()], state_of(before, open_question=open_question))
    both = [question(), question(id="c2", what="正式收盘价不高于50美元")]
    assert not goes_on([before], both, state_of(before, open_question=True))  # which of the two it was


def test_a_price_that_came_beside_one_condition_does_not_count_for_another():
    before, other = another_condition(), question()
    other["outcomes"][0]["evidence"] = "正式收盘价不高于50美元，且成交量萎缩。"
    for open_question in (True, False):
        state = state_of(before, open_question=open_question)
        assert goes_on([before], [another_condition()], state) and not goes_on([before], [other], state)


def test_a_new_plan_that_starts_with_the_next_session_does_not_take_over_an_earlier_price():
    before, later = question(), question(when="下一交易日起，买入成交后，每个交易日正式收盘后核对")
    assert not goes_on([before], [later], state_of(before, open_question=True))
    kept = goes_on([before], [later], state_of(before, open_question=False))
    assert "asked" not in kept["c1"]["verdict"]["kept"]


async def test_an_analysis_carries_the_open_question_into_its_plan(app, held, closes):
    aid = plans(app, question())
    await closes(MONDAY, 49)
    app.analyst._llm = app.llm
    point = question(id="", after=[], metric="none", op="above", value=0)
    outcomes = [row | {"probability": 50, "price_low": None, "price_high": None} for row in point["outcomes"]]
    app.llm.reply = planned(60.0, [point | {"outcomes": outcomes}])
    advisory = await app.analyst.analyse(
        app.store.watch("NVDA"), trigger="manual", news_ids=[], availability=app.planner.availability()
    )
    assert advisory["id"] != aid and shown(app, advisory["id"])["status"] == "due"
    assert verdict(app, advisory["id"])["asked"]["price"] == 49
    await closes(MONDAY, 49)
    assert len(told(app)) == 1


def test_the_session_an_answer_speaks_for_ends_with_its_bell():
    rule = market_checks.recurring(question(), "TEST")
    evening, morning = DUE.replace(hour=16, minute=30), DUE.replace(hour=10)
    assert rule.spoken_for(evening) == FRIDAY and rule.spoken_for(morning) == FRIDAY - timedelta(days=1)
    rule = market_checks.recurring(touched(), "TEST")
    assert rule.spoken_for(morning) == FRIDAY
    assert rule.spoken_for(morning.replace(hour=9, minute=0)) == FRIDAY - timedelta(days=1)
