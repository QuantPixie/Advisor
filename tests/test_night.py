"""The night session: 20:00 to 4:00 in New York, Sunday evening to Friday morning.

A broker that takes its extended-hours limit orders at night as well (Alpaca) has ``night_session``,
and a market source that reads the night's own trade and book has ``night_quotes``. With both, and
the reader's switch (``trading.overnight``), an order confirmed in advance for the hours around the
session is sent at night too. These tests hold that to its rules: what counts as a night, which
readings a line is judged by, that the desk judges the night over again for itself, and that an
order the night gives no moment stays on file, unused.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import test_service
from test_service import Broker, asking, confirmed_for, planned, trading_desk

from advisor.analytics import plan as plan_rules
from advisor.analytics.market import with_live_quote
from advisor.analytics.plan import EXTENDED_PAST_PCT, NIGHT_BOOK_SECONDS
from advisor.api import create_app
from advisor.engine import Engine
from advisor.sources import Http, SourceError
from advisor.sources.alpaca import Alpaca
from advisor.trading import TradingRefused, early_cautions
from advisor.util import MARKET_TZ, cents, is_overnight, iso, night_began, trade_day, utcnow

engine = test_service.engine  # the service suite's engine: the simulator and a stand-in model


def new_york(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=MARKET_TZ)


# --- the clock's share of it ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "began"),
    [
        ("2026-12-06 19:59", None),  # Sunday, a minute before the week's first night
        ("2026-12-06 20:00", "2026-12-06 20:00"),
        ("2026-12-07 03:59", "2026-12-06 20:00"),  # Monday morning: still Sunday's night
        ("2026-12-07 04:00", None),  # the hours before the open are not the night
        ("2026-12-07 12:00", None),
        ("2026-12-07 19:59", None),  # after the close, until eight
        ("2026-12-10 23:30", "2026-12-10 20:00"),  # Thursday's night ...
        ("2026-12-11 03:59", "2026-12-10 20:00"),  # ... runs into Friday morning
        ("2026-12-11 20:00", None),  # Friday evening begins none
        ("2026-12-12 02:00", None),  # nor is there one on Saturday morning
        ("2026-12-12 21:00", None),
    ],
)
def test_a_night_runs_from_eight_to_four_from_sunday_evening_to_friday_morning(moment, began):
    assert night_began(new_york(moment)) == (new_york(began) if began else None)
    assert is_overnight(new_york(moment)) is (began is not None)


def test_a_trade_made_at_night_is_the_coming_days():
    """What trades from 20:00 belongs to the next day: it leaves the finished day's bar alone, and
    Sunday evening opens Monday's bar - no session is invented for a Sunday."""
    assert trade_day(new_york("2026-12-07 19:59")).isoformat() == "2026-12-07"
    assert trade_day(new_york("2026-12-07 20:00")).isoformat() == "2026-12-08"
    assert trade_day(new_york("2026-12-06 21:00")).isoformat() == "2026-12-07"  # Sunday evening
    assert trade_day(new_york("2026-12-08 03:00")).isoformat() == "2026-12-08"
    friday = ["2026-12-04", 100.0, 101.0, 99.0, 100.5, 1000.0]
    sunday_night = {"price": 103.0, "as_of": iso(new_york("2026-12-06 21:30")), "day_volume": 0.0}
    assert with_live_quote([friday], sunday_night) == [
        friday,
        ["2026-12-07", 103.0, 103.0, 103.0, 103.0, 0.0],
    ]
    monday = ["2026-12-07", 100.0, 104.0, 99.0, 102.0, 5000.0]
    monday_night = {"price": 90.0, "as_of": iso(new_york("2026-12-07 22:00")), "day_volume": 5000.0}
    folded = with_live_quote([friday, monday], monday_night)
    assert folded[1] == monday  # Monday's close is not the night's price
    assert folded[2] == ["2026-12-08", 90.0, 90.0, 90.0, 90.0, 0.0]  # nor Tuesday's volume Monday's
    after_hours = {"price": 101.0, "as_of": iso(new_york("2026-12-07 19:00")), "day_volume": 5000.0}
    assert with_live_quote([friday, monday], after_hours)[-1][:5] == ["2026-12-07", 100.0, 104.0, 99.0, 101.0]


# --- which readings a line is judged by at night -------------------------------------------

BEGAN = new_york("2026-12-07 20:00")
NOW = new_york("2026-12-07 23:00")
TARGET = {"id": "t1", "kind": "target", "price": 120.0, "sell_pct": 50}
BUY = {"id": "b1", "kind": "buy", "price": 100.0, "shares": 10}


def reading(price: float, *, bid: float, ask: float, traded: datetime = NOW, quoted: datetime = NOW) -> dict:
    return {"price": price, "as_of": iso(traded), "bid": bid, "ask": ask, "quote_at": iso(quoted)}


def test_a_line_is_reached_at_night_only_by_a_trade_and_a_fresh_book_of_that_night():
    def reached(step: dict, read: dict | None) -> bool:
        return plan_rules.night_reached(step, read, EXTENDED_PAST_PCT, began=BEGAN, now=NOW)

    over = reading(120.5, bid=120.4, ask=120.6)
    assert reached(TARGET, over) and plan_rules.night_book(over, began=BEGAN, now=NOW) == (120.4, 120.6)
    assert reached(BUY, reading(99.8, bid=99.7, ask=99.9))
    assert not reached(TARGET, None) and not reached(TARGET, {})
    # The trade is from before the night - the last print after the close - whatever the book says.
    assert not reached(TARGET, over | {"as_of": iso(BEGAN - timedelta(minutes=1))})
    # The book: half of one, a crossed one, one without its time, one from before the night, one
    # left standing longer than a few minutes, one stamped ahead of the clock.
    assert not reached(TARGET, over | {"bid": None}) and not reached(TARGET, over | {"ask": 0.0})
    assert not reached(TARGET, over | {"bid": 120.7})
    assert not reached(TARGET, over | {"quote_at": None})
    stale = NOW - timedelta(seconds=NIGHT_BOOK_SECONDS + 1)
    assert not reached(TARGET, over | {"quote_at": iso(stale)})
    assert reached(TARGET, over | {"quote_at": iso(NOW - timedelta(seconds=NIGHT_BOOK_SECONDS - 1))})
    just_begun = BEGAN + timedelta(seconds=30)  # half a minute into the night: nothing older than the night
    early = over | {"as_of": iso(just_begun), "quote_at": iso(BEGAN - timedelta(seconds=20))}
    assert not plan_rules.night_reached(TARGET, early, EXTENDED_PAST_PCT, began=BEGAN, now=just_begun)
    assert not reached(TARGET, over | {"quote_at": iso(NOW + timedelta(minutes=1))})
    assert not reached(TARGET, over | {"as_of": iso(NOW + timedelta(minutes=1))})
    # The trade is over the line but the book would not deal with the order sent for it.
    assert not reached(TARGET, reading(120.5, bid=119.0, ask=121.0))
    assert not reached(BUY, reading(99.8, bid=99.0, ask=101.0))
    # A stop has no moment at night, nor a line that waits for a close, nor an event.
    under = reading(89.0, bid=88.9, ask=89.1)
    assert not reached({"id": "s1", "kind": "stop", "price": 90.0}, under)
    assert not reached(TARGET | {"basis": "close"}, over)
    assert not reached({"id": "c1", "kind": "checkpoint", "price": None}, over)


def test_what_is_said_of_the_night_before_an_order_is_confirmed_for_the_hours_around_the_session():
    target = {"side": "sell", "type": "limit", "sell_pct": 50, "limit_price": 120.0, "extended_pct": 0.3}
    stop = {"side": "sell", "type": "market", "sell_pct": 100, "extended_pct": 0.5}
    assert not any("夜盘" in line for line in early_cautions(target))  # a broker that has no night
    resting = early_cautions(target, overnight=True)
    assert any("在夜盘（美东时间 20:00 到次日 4:00，周日晚到周五凌晨）也能成交" in line for line in resting)
    assert any("看板不会为这条预授权发单" in line for line in resting)
    sent = early_cautions(target, overnight=True, night=True)
    assert any("夜盘里到价时，看板也会为它发出同样的限价单" in line and "5 分钟内" in line for line in sent)
    assert any("夜盘里这条线不执行" in line for line in early_cautions(stop, overnight=True, night=True))


# --- Alpaca's side of it ------------------------------------------------------------------


def http_with(handler: Any) -> Http:
    return Http("test-agent", transport=httpx.MockTransport(handler))


async def test_alpaca_reads_the_nights_own_trade_and_book_from_blue_oceans_feed():
    seen: list[dict] = []
    snapshots = {
        "NVDA": {
            "latestTrade": {"p": 181.2, "t": "2026-12-08T02:10:00Z"},
            "latestQuote": {"bp": 181.1, "ap": 181.3, "t": "2026-12-08T02:10:05Z"},
            "dailyBar": {"c": 175.0, "t": "2026-12-07T05:00:00Z"},
        },
        "AAPL": {"latestQuote": {"bp": 10.0, "ap": 10.1, "t": "2026-12-08T02:10:05Z"}},  # no trade tonight
        "GOOG": {"latestTrade": {"p": 300.0, "t": "2026-12-08T02:00:00Z"}, "latestQuote": {"bp": 0, "ap": 0}},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json=snapshots)

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    assert await alpaca.night_quotes(["NVDA", "AAPL", "GOOG"]) == {
        "NVDA": {
            "price": 181.2,
            "as_of": "2026-12-08T02:10:00Z",
            "bid": 181.1,
            "ask": 181.3,
            "quote_at": "2026-12-08T02:10:05Z",
            "feed": "boats",
        },
        # A book with no side to it is no book; a daily bar is never taken for the night's trade.
        "GOOG": {
            "price": 300.0,
            "as_of": "2026-12-08T02:00:00Z",
            "bid": None,
            "ask": None,
            "quote_at": None,
            "feed": "boats",
        },
    }
    assert seen == [{"symbols": "NVDA,AAPL,GOOG", "feed": "boats"}]
    # The day's feeds are not touched by it: the stream goes on reading what the quotes settled on.
    assert [shape["feed"] for shape in alpaca._quote_shapes] == ["sip", "delayed_sip", "iex"]

    refused = Alpaca(http_with(lambda request: httpx.Response(403, text="subscription")), "AK1", "s")
    with pytest.raises(SourceError) as error:
        await refused.night_quotes(["NVDA"])
    assert error.value.status == 403  # no night readings on this subscription: nothing to go by
    for odd in (
        [],
        "ok",
        {"snapshots": []},
    ):  # an answer of another shape is said to be none, not read as one
        shaped = Alpaca(http_with(lambda request, odd=odd: httpx.Response(200, json=odd)), "AK1", "s")
        with pytest.raises(SourceError, match="无法识别"):
            await shaped.night_quotes(["NVDA"])
    loose = {"NVDA": {"latestTrade": [1, 2], "latestQuote": "x"}, "AAPL": "?"}
    assert (
        await Alpaca(http_with(lambda request: httpx.Response(200, json=loose)), "AK1", "s").night_quotes(
            ["NVDA"]
        )
        == {}
    )


@pytest.mark.parametrize(
    ("asset", "trades"),
    [
        ({"symbol": "NVDA", "tradable": True, "overnight_tradable": True, "overnight_halted": False}, True),
        (
            {
                "symbol": "NVDA",
                "tradable": True,
                "attributes": ["fractional_eh_enabled", "overnight_tradable"],
            },
            True,
        ),
        ({"symbol": "NVDA", "tradable": True, "overnight_tradable": True, "overnight_halted": True}, False),
        (
            {"symbol": "NVDA", "tradable": True, "attributes": ["overnight_tradable", "overnight_halted"]},
            False,
        ),
        ({"symbol": "NVDA", "tradable": True, "attributes": ["has_options"]}, False),  # not said: not so
        ({"symbol": "NVDA", "tradable": False, "overnight_tradable": True}, False),
        ({"symbol": "NVDA", "tradable": True, "overnight_tradable": "true"}, False),
        (None, False),  # the asset could not be read
    ],
)
async def test_a_stock_trades_at_night_only_where_alpaca_lists_it_so_and_not_halted(asset, trades):
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=asset) if asset else httpx.Response(500, text="oops")

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    alpaca._trading_urls = alpaca._trading_urls[:1]
    assert await alpaca.night_tradable("NVDA") is trades and set(asked) == {"/v2/assets/NVDA"}
    before = len(asked)  # an answer that failed is asked for again; a name that is no ticker never is
    assert await alpaca.night_tradable("../account") is False and len(asked) == before


def clocks(**phases: str) -> dict:
    """Alpaca's answer about each market's phase, in the shape its clock gives it."""
    return {"clocks": [{"market": {"acronym": name}, "phase": phase} for name, phase in phases.items()]}


@pytest.mark.parametrize(
    ("answer", "on"),
    [
        # As the paper API answered on 2026-12-06 for 20:30 (the venue alone), 21:30 (the exchanges
        # too), 19:59 on a weekday and the night before Christmas: the venue's session is its "core".
        (httpx.Response(200, json=clocks(BOATS="core", NYSE="closed")), True),
        (httpx.Response(200, json=clocks(BOATS="core", NYSE="overnight")), True),
        (httpx.Response(200, json=clocks(BOATS="closed", NYSE="post")), False),
        (httpx.Response(200, json=clocks(BOATS="closed", NYSE="closed")), False),
        (
            httpx.Response(200, json=clocks(BOATS="closed", NYSE="core")),
            False,
        ),  # the day's session is no night
        (httpx.Response(200, json=clocks(NYSE="overnight")), True),
        (httpx.Response(200, json={"clocks": [{"phase": "core"}, "?"]}), False),  # whose "core" is not said
        (httpx.Response(200, json={"clocks": []}), False),
        (httpx.Response(200, json={"phase": "overnight"}), False),  # another shape is no answer
        (httpx.Response(200, json=[{"phase": "overnight"}]), False),
        (httpx.Response(404, text="not found"), False),
        (httpx.Response(500, text="oops"), False),
    ],
)
async def test_a_night_session_is_on_only_when_alpacas_clock_says_so(answer, on):
    asked: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params)))
        return answer

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    alpaca._trading_urls = alpaca._trading_urls[:1]  # as after any reading of the account
    assert await alpaca.night_session() is on
    assert asked[0] == ("/v3/clock", {"markets": "BOATS,NYSE"})


# --- the planner and the desk ----------------------------------------------------------------


class NightBroker(Broker):
    """The stand-in broker with a night: its clock says whether one is on, and it reads the night's
    own trade and book (as market source) - each reading in turn, the last one again thereafter."""

    def __init__(self) -> None:
        super().__init__()
        self.session = {"open": False, "next_open": None}
        self.streaming = {
            "state": "live",
            "since": 100.0,
        }  # it pushes prices, as the hours before the open ask
        self.night_is_on = True
        self.listed_for_the_night = True
        self.readings: list[dict | None] = []
        self.night_failure: Exception | None = None
        self.night_asked = 0

    async def night_session(self) -> bool:
        return self.night_is_on

    async def night_tradable(self, symbol: str) -> bool:
        return self.listed_for_the_night

    async def night_quotes(self, symbols: list[str]) -> dict:
        self.night_asked += 1
        if self.night_failure is not None:
            raise self.night_failure
        read = self.readings.pop(0) if len(self.readings) > 1 else (self.readings or [None])[0]
        return {symbol: read for symbol in symbols if read}


def tonight(
    price: float, *, spread: float = 0.02, traded: datetime | None = None, quoted_ago: float = 5
) -> dict:
    """A night reading of NVDA: traded at ``price`` just now, the book around it changed seconds ago."""
    now = utcnow()
    return {
        "price": price,
        "as_of": iso(traded or now - timedelta(seconds=10)),
        "bid": round(price - spread / 2, 2),
        "ask": round(price + spread / 2, 2),
        "quote_at": iso(now - timedelta(seconds=quoted_ago)),
        "feed": "boats",
    }


async def a_night(engine: Engine, monkeypatch, *, on: bool = True, **more: Any) -> Any:
    """A plan for NVDA on a broker that has a night, an hour into one: orders confirmed in advance
    allowed, and - ``on`` - sent at night too. As ``a_live_plan``, with that broker."""
    broker = NightBroker()
    if more.pop("holding", True) is False:
        broker.shares = {}
    # The simulator's price moves with the date. A test whose sizes depend on it names its own.
    broker.last_trade = more.pop("price", None)
    desk, _, watch = await trading_desk(engine, broker)
    engine.planner.execute, engine.planner.ended = desk.fire, desk.ended
    engine.settings.update({"plan": {"availability": "anytime"}})
    engine.settings.update({"trading": {"standing": True, "overnight": on}})
    stop_basis = more.pop("stop_basis", None)
    engine.llm.reply = planned(engine.research.quote("NVDA")["price"], more.pop("checkpoints", None), **more)
    if stop_basis:
        engine.llm.reply.plan.exits[0].basis = stop_basis
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    began = utcnow() - timedelta(hours=1)
    for module in ("planner", "trading"):
        monkeypatch.setattr(f"advisor.{module}.night_began", lambda moment=None: began)
    monkeypatch.setattr("advisor.engine.is_extended_hours", lambda: False)
    monkeypatch.setattr("advisor.planner.is_extended_hours", lambda: False)
    monkeypatch.setattr("advisor.planner.is_market_open", lambda: False)
    return broker, desk, watch, advisory, began


def states(engine: Engine, advisory: dict) -> dict:
    return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}


def filed(engine: Engine, step_id: str) -> dict:
    return next(row for row in engine.store.standing("NVDA") if row["step_id"] == step_id)


def filed_last(engine: Engine, step_id: str) -> dict:
    """The order most lately confirmed for a step, where more than one has been."""
    return max(
        (row for row in engine.store.standing("NVDA") if row["step_id"] == step_id), key=lambda r: r["id"]
    )


async def test_an_order_confirmed_for_the_hours_around_the_session_goes_at_night_once_the_reader_says_so(
    engine: Engine, monkeypatch
):
    """Invariant 1: the night is switched on by the reader and by nobody else. Off, a line reached
    at night waits. On, the order they confirmed for the hours around the session goes there as the
    same limit order, priced from the night's own book, once - and they are told what was sent."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch, on=False)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    shown = await confirmed_for(engine, desk, watch, target)
    assert shown["condition"] == f"常规交易时段或盘前盘后价格涨到 {target['price']:g}（触及）时"
    assert any("看板不会为这条预授权发单" in line for line in shown["cautions"])
    assert (desk.state()["overnight"], desk.state()["night"]) == (True, False)
    over = target["price"] + 0.8
    broker.readings = [tonight(over)]
    await engine._early_cycle()
    assert broker.sent == [] and broker.night_asked == 0 and states(engine, advisory) == {}

    # The reader throws the switch: what is on file goes at night from here on, unconfirmed anew.
    engine.settings.update({"trading": {"overnight": True}})
    assert desk.state()["night"] and len(desk.night_affected()) == 1
    assert "NVDA" in desk.night_affected()[0] and "盘前盘后改发限价单" in desk.night_affected()[0]
    await engine._early_cycle()
    (sent,) = broker.sent
    bid = tonight(over)["bid"]
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "limit", "20")
    assert (sent["time_in_force"], sent["extended_hours"]) == ("gtc", True)
    assert sent["limit_price"] == f"{cents(bid * (1 - EXTENDED_PAST_PCT / 100)):.2f}"
    assert states(engine, advisory) == {"t1": "done"} and filed(engine, "t1")["status"] == "fired"
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "已按你的预授权向 Alpaca 提交订单" in alert["body"]
    assert "现在是夜盘（美东时间 20:00 到次日 4:00）" in alert["body"]
    await engine._early_cycle()
    assert len(broker.sent) == 1  # however long the price stays there: one order


async def test_at_night_a_stop_is_not_sent_and_nothing_is_bought_under_it(engine: Engine, monkeypatch):
    """A stop sells at whatever the bid is: it has no moment in the night's book, though the reader
    confirmed it for the hours around the session. Under it the plan buys nothing, there as anywhere."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch, holding=False, sell_pct=100)
    first = (await engine.stock("NVDA"))["plan"]["entries"][0]
    # Confirmed while the night is switched on, a line says so in its condition and how it is judged.
    shown = await confirmed_for(engine, desk, watch, first)
    assert shown["condition"] == f"常规交易时段、盘前盘后或夜盘价格跌到 {first['price']:g}（触及）时"
    assert any("夜盘里到价时，看板也会为它发出同样的限价单" in line for line in shown["cautions"])
    # The previously confirmed buy can still be waiting when one share is now held.
    broker.shares = {"NVDA": 1.0}
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    told = await confirmed_for(engine, desk, watch, stop, extended_pct=0.5)
    assert any("夜盘里这条线不执行" in line for line in told["cautions"])
    assert "夜盘" not in told["condition"]
    broker.readings = [tonight(stop["price"] - 0.5)]
    await engine._early_cycle()
    assert broker.sent == [] and states(engine, advisory) == {}
    assert {row["status"] for row in engine.store.standing("NVDA")} == {"armed"}
    # Back over the stop and at the tranche's price: the buy goes, a touch over the night's offer.
    at = first["price"] - 0.1
    broker.readings = [tonight(at)]
    await engine._early_cycle()
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["extended_hours"]) == ("buy", "limit", True)
    assert sent["limit_price"] == f"{cents(tonight(at)['ask'] * (1 + EXTENDED_PAST_PCT / 100)):.2f}"
    assert "stop_loss" not in sent and "order_class" not in sent


async def test_a_night_reading_that_is_not_of_this_night_or_not_fresh_settles_nothing(
    engine: Engine, monkeypatch
):
    broker, desk, watch, advisory, began = await a_night(engine, monkeypatch)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    over = target["price"] + 0.8
    for unfit in (
        tonight(over, traded=began - timedelta(minutes=5)),  # the last print before the night
        tonight(over, quoted_ago=NIGHT_BOOK_SECONDS + 30),  # a book left standing
        tonight(over, spread=4.0),  # a book that would not deal with the order
        tonight(over) | {"bid": None},
        None,  # the night has no reading of the stock
    ):
        broker.readings = [unfit]
        await engine._early_cycle()
        assert broker.sent == [] and states(engine, advisory) == {}
    broker.night_failure = SourceError("alpaca", "subscription does not permit", 403)
    await engine._early_cycle()
    assert broker.sent == [] and engine.research.night_problem and engine.research.night_quote("NVDA") is None
    assert filed(engine, "t1")["status"] == "armed"


async def test_an_order_the_night_gives_no_moment_after_all_stays_on_file_unused(engine: Engine, monkeypatch):
    """The desk judges the night over again from readings of its own. Where they give the order no
    moment - the broker's clock, the night's book as it is then, the switch - nothing is written
    down, nothing sent and nothing used up: the order is on file as before and the line waits."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    over = target["price"] + 0.8

    def unused() -> bool:
        return (
            broker.sent == []
            and states(engine, advisory) == {}
            and filed(engine, "t1")["status"] == "armed"
            and engine.store.order_history("NVDA") == []
        )

    def deferrals() -> list[str]:
        return [row["message"] for row in engine.store.activity(50) if "夜盘里暂时没有提交" in row["message"]]

    # The planner's reading shows the line reached; the desk's own, a moment later, does not.
    broker.readings = [tonight(over), tonight(target["price"] - 2)]
    await engine._early_cycle()
    assert unused() and len(deferrals()) == 1 and "此刻没有到价" in deferrals()[0]
    alerts = len(engine.store.alerts(limit=30))
    broker.readings = [tonight(over), tonight(target["price"] - 2)]
    await engine._early_cycle()
    assert unused() and len(deferrals()) == 1  # said once for its reason, not once a minute
    # The broker's clock, asked by the desk at that instant, no longer vouches for a night.
    broker.readings, broker.night_is_on = [tonight(over)], False
    await engine._early_cycle()
    assert unused() and any("时钟没有确认夜盘开着" in line for line in deferrals())
    # The broker does not list the stock for the night, or has it halted there: its order would be
    # accepted and held for a later session, on the strength of a book from before the halt.
    broker.night_is_on, broker.listed_for_the_night = True, False
    await engine._early_cycle()
    assert unused() and any("今晚能在夜盘交易" in line for line in deferrals())
    # The night's readings cannot be had at the desk's turn.
    broker.listed_for_the_night = True

    async def once_then_refused(symbols: list[str]) -> dict:
        broker.night_quotes = refused
        return {symbol: tonight(over) for symbol in symbols}

    async def refused(symbols: list[str]) -> dict:
        raise SourceError("alpaca", "boats 读不到", 403)

    broker.night_quotes = once_then_refused
    await engine._early_cycle()
    assert unused() and any("读不到夜盘的行情" in line for line in deferrals())
    # Nor when reading them fails in a way nobody foresaw: that is no reading, and uses nothing up.

    async def once_then_broken(symbols: list[str]) -> dict:
        broker.night_quotes = broken
        return {symbol: tonight(over) for symbol in symbols}

    async def broken(symbols: list[str]) -> dict:
        raise AttributeError("'list' object has no attribute 'get'")

    broker.night_quotes = once_then_broken
    await engine._early_cycle()
    assert unused() and any("AttributeError" in line for line in deferrals())
    del broker.night_quotes
    # The reader switches submitting off while the desk is reading the night: it waits all the same.

    async def switched_off_meanwhile(symbols: list[str]) -> dict:
        if engine.research.night_quote("NVDA"):  # the desk's turn: the planner's reading is in
            engine.settings.update({"trading": {"enabled": False}})
        return {symbol: tonight(over) for symbol in symbols}

    broker.night_quotes = switched_off_meanwhile
    await engine._early_cycle()
    assert not engine.settings["trading"]["enabled"] and unused()
    assert any("刚刚被关闭" in line for line in deferrals())
    del broker.night_quotes
    engine.settings.update({"trading": {"enabled": True}})
    # With submitting switched off the planner judges nothing at night; told all the same that a
    # line is due, the desk lets the order wait and does not use it up.
    engine.settings.update({"trading": {"enabled": False}})
    assert not engine.planner.night() and not desk.night()
    held = await desk.fire("NVDA", advisory["id"], "t1", "due", night=utcnow())
    assert held["deferred"] and not held["fired"] and unused()
    engine.settings.update({"trading": {"enabled": True}})
    assert len(engine.store.alerts(limit=30)) == alerts  # nothing was meant to go and did not: no alarm
    # Its moment comes after all: the order confirmed once goes once.
    broker.readings = [tonight(over)]
    await engine._early_cycle()
    assert len(broker.sent) == 1 and filed(engine, "t1")["status"] == "fired"


async def test_the_desk_judges_the_stop_again_and_buys_nothing_under_it(engine: Engine, monkeypatch):
    """Between the planner's reading and the desk's the price falls through the stop. The tranche's
    own line is reached all the more - and nothing is bought: under its stop the plan buys nothing,
    by the desk's reading as by the planner's. The order is not used up."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch, holding=False, sell_pct=100)
    plan = (await engine.stock("NVDA"))["plan"]
    first, stop = plan["entries"][0], plan["invalidation"]
    assert stop["price"] < first["price"] - 0.1
    await confirmed_for(engine, desk, watch, first)
    broker.readings = [tonight(first["price"] - 0.1), tonight(stop["price"] - 0.5)]
    await engine._early_cycle()
    assert (
        broker.sent == []
        and states(engine, advisory) == {}
        and filed(engine, first["id"])["status"] == "armed"
    )
    assert any("止损位或以下：夜盘里不买入" in row["message"] for row in engine.store.activity(20))


async def test_under_a_stop_that_waits_for_a_close_nothing_is_bought_at_night_either(
    engine: Engine, monkeypatch
):
    """A stop judged by the close has no close to be judged by at night. Its price is its price all
    the same: at or under it nothing is bought there, by the planner's reading or by the desk's."""
    broker, desk, watch, advisory, _ = await a_night(
        engine, monkeypatch, holding=False, sell_pct=100, stop_basis="close"
    )
    plan = (await engine.stock("NVDA"))["plan"]
    first, stop = plan["entries"][0], plan["invalidation"]
    assert stop["basis"] == "close"
    await confirmed_for(engine, desk, watch, first)
    broker.readings = [tonight(stop["price"] - 0.5)]
    await engine._early_cycle()
    assert broker.sent == [] and broker.night_asked == 1  # the planner's reading: the desk was not asked
    broker.readings = [tonight(first["price"] - 0.1), tonight(stop["price"] - 0.5)]
    await engine._early_cycle()
    assert broker.sent == [] and states(engine, advisory) == {}
    assert filed(engine, first["id"])["status"] == "armed"
    broker.readings = [tonight(first["price"] - 0.1)]
    await engine._early_cycle()
    assert len(broker.sent) == 1 and broker.sent[0]["side"] == "buy"


async def test_what_holds_an_order_up_at_night_before_it_is_judged_does_not_use_it_up(
    engine: Engine, monkeypatch
):
    """An account that cannot be read this minute, or an order of unknown fate that holds the stock
    back: at night the order confirmed in advance waits behind either, and goes once it is past."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    broker.readings = [tonight(target["price"] + 0.8)]

    def waiting() -> bool:
        return (
            broker.sent == [] and states(engine, advisory) == {} and filed(engine, "t1")["status"] == "armed"
        )

    read_account = broker.account

    async def unreadable() -> dict:
        raise SourceError("alpaca", "HTTP 503")

    broker.account = unreadable
    await engine._early_cycle()
    assert waiting()
    broker.account = read_account
    lost = {"symbol": "NVDA", "client_order_id": "lost-1", "paper": True, "account_id": broker.account_id}
    asked = {"symbol": "NVDA", "side": "buy", "type": "limit", "qty": "1", "limit_price": "90.00"}
    assert engine.store.open_order(lost | {"request": asked | {"time_in_force": "gtc"}})
    await engine._early_cycle()
    assert waiting() and "lost-1" in broker.lookups  # asked after, not found: it still holds the stock
    said = [row["message"] for row in engine.store.activity(30) if "夜盘里暂时没有提交" in row["message"]]
    assert any("读不到账户" in line for line in said) and any("结果未知" in line for line in said)
    broker.known["lost-1"] = {"id": "order-found", "status": "accepted"}
    await engine._early_cycle()
    assert len(broker.sent) == 1 and filed(engine, "t1")["status"] == "fired"


async def test_a_step_the_reader_deals_with_while_the_desk_is_at_it_stays_dealt_with(
    engine: Engine, monkeypatch
):
    """While an order is being judged it is claimed, and not among those a hand on the plan takes
    out of service. So what the reader did meanwhile is looked at again before anything is put
    back: their mark on the step stands, and the order is not on file for it any more."""
    broker, desk, watch, advisory, _ = await a_night(engine, monkeypatch)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    over = target["price"] + 0.8

    def meanwhile(then: dict) -> Any:
        """The planner reads the line reached; as the desk reads, the reader marks the step skipped."""
        asked = []

        async def night_quotes(symbols: list[str]) -> dict:
            asked.append(symbols)
            if len(asked) == 2:
                engine.planner.settle("NVDA", "t1", "skipped")
            return {symbol: tonight(over) if len(asked) == 1 else then for symbol in symbols}

        return night_quotes

    # The desk's reading gives the order no moment: it is not put back in service for a step dealt with.
    await confirmed_for(engine, desk, watch, target)
    broker.night_quotes = meanwhile(tonight(target["price"] - 2))
    await engine._early_cycle()
    assert broker.sent == [] and states(engine, advisory) == {"t1": "skipped"}
    assert filed(engine, "t1")["status"] == "void"
    # The desk's reading shows the line reached: nothing is sent for it either, and it is not marked due.
    engine.planner.settle("NVDA", "t1", "waiting")
    await confirmed_for(engine, desk, watch, target)
    alerts = len(engine.store.alerts(limit=30))
    broker.night_quotes = meanwhile(tonight(over))
    await engine._early_cycle()
    assert broker.sent == [] and states(engine, advisory) == {"t1": "skipped"}
    assert len(engine.store.alerts(limit=30)) == alerts
    assert not [row for row in engine.store.standing("NVDA") if row["status"] in ("armed", "firing")]
    # Nor is one put back in service for an account that is no longer the one connected.
    engine.planner.settle("NVDA", "t1", "waiting")
    await confirmed_for(engine, desk, watch, target)
    asked = []

    async def another_account(symbols: list[str]) -> dict:
        asked.append(symbols)
        if len(asked) == 2:
            engine.research.account = engine.research.account | {"id": "acct-other"}
        return {symbol: tonight(over if len(asked) == 1 else target["price"] - 2) for symbol in symbols}

    broker.night_quotes = another_account
    await engine._early_cycle()
    assert broker.sent == [] and filed_last(engine, "t1")["status"] == "void"


async def test_a_line_an_outcome_withdraws_while_the_desk_is_at_it_is_not_sent(engine: Engine, monkeypatch):
    """An event's outcome withdraws a tranche while its order is claimed and being judged. What
    takes orders out of service for a withdrawn step reaches those on file: so the desk looks at the
    plan as it stands now before it writes anything, and the order is void, not sent."""
    due = (utcnow() + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "听证的结果是哪一种？", "", "", id="e1")
    hearing["outcomes"] = [
        {
            "key": key,
            "label": label,
            "probability": share,
            "then": then,
            "price_low": None,
            "price_high": None,
        }
        for key, label, share, then in (
            ("a", "确认违规", 25, "不买这一批"),
            ("b", "没有结论", 75, "维持现状"),
        )
    ]
    await engine.research.refresh_quotes(["NVDA"])
    withdrawn = round(engine.research.quote("NVDA")["price"] * 0.96, 2)
    entry = {
        "price": withdrawn,
        "weight_pct": 33,
        "why": "利空确认就不买这一批",
        "after": [],
        "until": ["e1.a"],
    }
    broker, desk, watch, advisory, _ = await a_night(
        engine, monkeypatch, holding=False, sell_pct=100, checkpoints=[hearing], entries=[entry]
    )
    tranche = next(
        row for row in (await engine.stock("NVDA"))["plan"]["entries"] if row["price"] == withdrawn
    )
    await confirmed_for(engine, desk, watch, tranche)
    asked = []

    async def night_quotes(symbols: list[str]) -> dict:
        asked.append(symbols)
        if len(asked) == 2:  # the desk's turn: the hearing's outcome is in, and withdraws the tranche
            engine.planner.resolve("NVDA", "c1", "a")
        return {symbol: tonight(withdrawn - 0.05) for symbol in symbols}

    broker.night_quotes = night_quotes
    await engine._early_cycle()
    assert len(asked) == 2 and broker.sent == [] and engine.store.order_history("NVDA") == []
    assert filed(engine, tranche["id"])["status"] == "void"
    assert tranche["id"] not in states(engine, advisory)  # nor is the withdrawn step marked due
    assert tranche["id"] not in [row["id"] for row in (await engine.stock("NVDA"))["plan"]["entries"]]


async def test_a_slower_answer_does_not_replace_a_newer_reading_of_the_night(engine: Engine, monkeypatch):
    broker, *_ = await a_night(engine, monkeypatch)
    newer, older = tonight(120.0, quoted_ago=2), tonight(119.0, quoted_ago=40)
    engine.research._night["NVDA"] = newer  # as if a second reading had answered while this one was out
    broker.night_quotes = None

    async def slow(symbols: list[str]) -> dict:
        engine.research._night["NVDA"] = newer
        return {"NVDA": older}

    broker.night_quotes = slow
    await engine.research.refresh_night(["NVDA"])
    assert engine.research.night_quote("NVDA") == newer


async def test_no_night_without_the_brokers_clock_and_none_for_another_account(engine: Engine, monkeypatch):
    broker, desk, watch, _, _ = await a_night(engine, monkeypatch)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    broker.readings, broker.night_is_on = [tonight(target["price"] + 0.8)], False
    await engine._early_cycle()  # the night before a holiday: the calendar says night, the broker does not
    assert broker.sent == [] and broker.night_asked == 0 and await engine.planner.night_on() is None
    await engine._early_cycle()
    told = [
        row["message"]
        for row in engine.store.activity(20)
        if "券商的时钟没有确认今晚的夜盘开着" in row["message"]
    ]
    assert len(told) == 1  # the record says why nothing goes tonight, once
    # A broker without a night, or a market source without the night's readings: no night at all.
    plain = Broker()
    engine.research.attach(plain)
    assert not engine.planner.night() and not desk.overnight() and desk.night_reason()
    engine.research.attach(broker)
    assert engine.planner.night()
    # Another account is another question: the switch goes off with the orders confirmed for the old one.
    engine._account_changed()
    assert engine.settings["trading"]["overnight"] is False and not engine.planner.night()
    assert any("“夜盘里也执行预授权”已关闭" in row["message"] for row in engine.store.activity(20))


async def test_the_night_switch_is_thrown_at_the_settings_door_with_the_orders_it_reaches(
    engine: Engine, monkeypatch
):
    _, desk, watch, _, _ = await a_night(engine, monkeypatch, on=False)
    plan = (await engine.stock("NVDA"))["plan"]
    await confirmed_for(engine, desk, watch, plan["targets"][0])
    await confirmed_for(engine, desk, watch, plan["stop"], extended_pct=0.5)  # a stop: not the night's
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    transport = httpx.ASGITransport(app=create_app(engine.config))
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        await client.post("/api/login", json={"password": "correct horse"})
        night = (await client.get("/api/trading/night")).json()
        assert (night["overnight"], night["night"], night["reason"]) == (True, False, None)
        assert len(night["affected"]) == 1 and "涨到" in night["affected"][0]
        engine.settings.update({"trading": {"standing": False}})
        refused = await client.put("/api/settings", json={"trading": {"overnight": True}})
        assert refused.status_code == 400 and "允许预授权" in refused.json()["detail"]
        on = {"standing": True, "overnight": True}
        # The switch is thrown for the list the reader was shown: not without one, not for another.
        unseen = await client.put("/api/settings", json={"trading": on})
        assert unseen.status_code == 409 and "清单不一样了" in unseen.json()["detail"]
        engine.settings.update({"trading": {"standing": True}})
        engine.store.end_standing("NVDA", "void", "撤销", step_id="t1")  # taken back since they looked
        stale = await client.put("/api/settings", json={"trading": on | {"overnight_seen": night["seen"]}})
        assert stale.status_code == 409 and engine.settings["trading"]["overnight"] is False
        # Taken back and confirmed again, it reads the same and is another order: the old word is stale.
        await confirmed_for(engine, desk, watch, plan["targets"][0])
        again = await client.put("/api/settings", json={"trading": on | {"overnight_seen": night["seen"]}})
        assert again.status_code == 409
        seen = (await client.get("/api/trading/night")).json()["seen"]
        both = await client.put("/api/settings", json={"trading": on | {"overnight_seen": seen}})
        assert both.status_code == 200 and both.json()["trading"]["overnight"] is True
        assert "overnight_seen" not in both.json()["trading"]
        assert (await client.get("/api/trading/night")).json()["night"] is True
    said = [row["message"] for row in engine.store.activity(20)]
    assert any("已开启“夜盘里也执行预授权”：在案的 1 条" in line for line in said)
    assert any(line.startswith("夜盘里到价时也会发出：NVDA") for line in said)


async def test_an_extended_hours_buy_past_overnight_buying_power_is_refused_before_it_is_confirmed(
    engine: Engine, monkeypatch
):
    """Outside the regular session Alpaca lends nothing on the day's leverage: an extended-hours buy
    beyond the account's overnight buying power is refused at the preview, with the figures, and
    nothing reaches the broker. A buy confirmed in advance for those hours is told the same before
    it is put on file."""
    # At 110 the plan's first tranche comes to 5 shares at 107.80, past the 500 of overnight power.
    broker, desk, watch, _, _ = await a_night(engine, monkeypatch, holding=False, sell_pct=100, price=110.0)
    read_account = broker.account

    async def account() -> dict:
        return await read_account() | {"overnight_buying_power": 500.0}

    broker.account = account
    ask = engine.research.quote("NVDA")["ask"]
    order = {"side": "buy", "type": "limit", "shares": 10, "limit_price": ask, "time_in_force": "gtc_ext"}
    with pytest.raises(TradingRefused) as refused:
        await desk.prepare(watch, order)
    assert "隔夜购买力是 500" in str(refused.value) and broker.sent == []
    within = await desk.prepare(watch, order | {"shares": 1, "limit_price": 400.0 if ask > 400 else ask})
    assert within["confirmation"]
    first, second, _ = (await engine.stock("NVDA"))["plan"]["entries"]
    assert first["advance"]["shares"] * first["advance"]["limit_price"] > 500
    shown = await confirmed_for(engine, desk, watch, first)
    assert any("隔夜购买力只有 500" in line and "预授权随之用掉" in line for line in shown["cautions"])
    told = await confirmed_for(engine, desk, watch, plan_entry_without_hours(second))
    assert not any("隔夜购买力" in line for line in told["cautions"])  # for the session alone: nothing to say


def plan_entry_without_hours(step: dict) -> dict:
    """The same line confirmed for the regular session alone."""
    return step | {"advance": {key: value for key, value in step["advance"].items() if key != "extended_pct"}}
