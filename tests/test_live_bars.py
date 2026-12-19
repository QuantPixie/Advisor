"""A chart's newest bars as they trade: minutes built from the stream's trades by the broker's own
rules, replaced by the broker's own minutes as they come, folded into the chart's interval, and read
again from the source when a bar's time is over and nothing settled it."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

import pytest
import test_service
from httpx import ASGITransport, AsyncClient
from test_service import connect

from advisor.api import create_app
from advisor.engine import Engine
from advisor.livebars import FINAL, PARTIAL, WHOLE, LiveBars
from advisor.sources.barrules import GREEN, RED, YELLOW, fold, priced, rule
from advisor.sources.stream import Pushed
from advisor.util import MARKET_TZ

engine = test_service.engine


def at(text: str) -> int:
    """Epoch seconds of a moment in New York."""
    return int(datetime.fromisoformat(text).replace(tzinfo=MARKET_TZ).timestamp())


class Clock:
    def __init__(self, moment: float) -> None:
        self.moment = moment

    def __call__(self) -> float:
        return self.moment


def pushed(
    built: dict[int, list[Any]] | None = None,
    final: dict[int, list[Any]] | None = None,
    since: float | None = None,
    daily: list[Any] | None = None,
    symbol: str = "NVDA",
) -> Pushed:
    batch = Pushed()
    if built:
        batch.built = {symbol: built}
    if final:
        batch.final = {symbol: final}
    if since is not None:
        batch.since = {symbol: since}
    if daily:
        batch.daily = {symbol: daily}
    return batch


def test_a_trade_moves_a_bar_by_the_strictest_rule_of_its_conditions():
    assert rule(["@"]) == (GREEN, GREEN, GREEN)
    assert rule(["@", "I"]) == (RED, RED, GREEN)  # an odd lot: volume only
    assert rule(["@", "T"]) == (GREEN, GREEN, GREEN)  # before the open, a minute bar takes it whole
    assert rule(["@", "T"], kind="D") == (RED, RED, GREEN)  # and a day's bar only its volume
    # The broker's own example: "@", "4", "I" moves only a day's volume; without "I", its range, and
    # its open and close only if it is the day's first trade.
    assert rule(["@", "4", "I"], kind="D") == (RED, RED, GREEN)
    assert rule(["@", "4"], kind="D") == (YELLOW, GREEN, GREEN)
    assert rule(["B"], tape="A") == (RED, RED, GREEN)  # an average-price trade on the NYSE's tapes
    assert rule(["B"], tape="C") == (GREEN, GREEN, GREEN)  # a bunched trade on Nasdaq's
    assert rule(["M"]) == (RED, RED, RED)  # the official close is a report, not a trade

    bar = fold(None, 10.0, 5, rule(["I"]))
    assert bar == [None, None, None, None, 5] and not priced(bar)  # volume and no bar, as the broker has it
    fold(bar, 10.2, 100, (YELLOW, GREEN, GREEN))
    fold(bar, 10.4, 100, (YELLOW, GREEN, GREEN))  # yellow sets the open and close only once
    assert bar == [10.2, 10.4, 10.2, 10.2, 205] and priced(bar)
    fold(bar, 10.1, 100, rule(["@"]))
    assert bar == [10.2, 10.4, 10.1, 10.1, 305]


def test_the_brokers_minute_replaces_the_one_built_and_is_counted_against_it():
    clock = Clock(at("2026-12-09 10:02:30"))
    live = LiveBars(clock)
    nine, ten, eleven = at("2026-12-09 10:00"), at("2026-12-09 10:01"), at("2026-12-09 10:02")
    since = at("2026-12-09 10:00:20")  # the stream heard every trade from here on
    told = live.take(
        pushed({nine: [1, 2, 1, 2, 10], ten: [2, 3, 2, 3, 20], eleven: [3, 3, 3, 3, 5]}, since=since)
    )
    assert told["NVDA"]["n"] == 1 and told["NVDA"]["s"] == since
    kinds = {row[0]: row[6] for row in told["NVDA"]["m"]}
    assert kinds == {nine: PARTIAL, ten: WHOLE, eleven: WHOLE}  # 10:00 began before the stream heard it
    assert live.covered_since("NVDA") == since

    # The broker's minutes: one as built, one that differs, one built from part of its trades.
    told = live.take(pushed(final={nine: [1, 2, 0.5, 2, 30], ten: [2, 3, 2, 3, 20]}))
    assert told["NVDA"]["n"] == 2 and {row[0]: row[6] for row in told["NVDA"]["m"]} == {
        nine: FINAL,
        ten: FINAL,
    }
    report = live.report()
    assert (report["compared"], report["identical"], report["partial"]) == (1, 1, 1)
    told = live.take(pushed(final={eleven: [3, 3, 3, 3.5, 5]}))
    report = live.report()
    assert report["compared"] == 2 and report["differ"] == {"close": 1}
    assert report["samples"][-1] == {
        "symbol": "NVDA",
        "minute": eleven,
        "built": [3, 3, 3, 3, 5],
        "broker": [3, 3, 3, 3.5, 5],
    }

    # A trade heard after the broker's minute leaves it alone (the broker's update will carry it);
    # an update of the broker's own replaces it and is counted apart.
    assert live.take(pushed({eleven: [3, 3, 3, 3.6, 6]})) == {}
    live.take(pushed(final={eleven: [3, 3, 3, 3.6, 6]}))
    assert live.report()["updated"] == 1 and live.minutes("NVDA", eleven, eleven + 60)[0][1:] == [
        3,
        3,
        3,
        3.6,
        6,
        FINAL,
    ]

    # A stream that has been quiet may have missed trades: nothing is whole until it says so again.
    clock.moment += 10
    assert live.covered_since("NVDA") is None
    live.take(pushed({at("2026-12-09 10:02"): [3, 3, 3, 3, 1]}))
    assert live.covered_since("NVDA") is None


def test_a_minute_older_than_is_kept_is_left_to_the_source_and_breaks_nothing():
    clock = Clock(at("2026-12-09 15:00"))
    live = LiveBars(clock)
    old, now = at("2026-12-09 08:00"), at("2026-12-09 15:00")
    told = live.take(
        pushed({now: [1, 1, 1, 1, 5], old: [2, 2, 2, 2, 5]}, final={old: [2, 2, 2, 2, 5]}, since=1.0)
    )
    assert [row[0] for row in told["NVDA"]["m"]] == [now] and live.minutes("NVDA", 0, now) == []
    assert told["NVDA"]["e"] == live.epoch and LiveBars(clock).epoch != live.epoch  # a table afresh says so


def test_the_days_volume_is_the_brokers_with_the_minutes_heard_since():
    clock = Clock(at("2026-12-09 10:05:10"))
    live = LiveBars(clock)
    day = ["2026-12-09", 100.0, 102.0, 99.0, 101.0, 50_000.0, at("2026-12-09 10:05")]
    told = live.take(pushed({at("2026-12-09 10:04"): [101, 101, 101, 101, 300]}, daily=day, since=1.0))
    assert told["NVDA"]["d"] == [
        "2026-12-09",
        100.0,
        102.0,
        99.0,
        101.0,
        50_000.0,
    ]  # 10:04 is in the broker's
    told = live.take(pushed({at("2026-12-09 10:05"): [101, 101.5, 101, 101.5, 700]}))
    assert told["NVDA"]["d"][5] == 50_700.0 and live.day("NVDA")[5] == 50_700.0


class MinuteMarket:
    """A market source whose intraday bars are given: by interval, and the minutes."""

    def __init__(self, inner: Any, bars: dict[str, list[list[Any]]]) -> None:
        self._inner, self.given, self.asked = inner, bars, []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def bars(self, symbols: list[str], start: Any, interval: str) -> dict:
        if interval in self.given:
            self.asked.append(interval)
            return {"NVDA": [list(bar) for bar in self.given[interval]]}
        return await self._inner.bars(symbols, start, interval)


def minute(text: str, price: float, volume: float, kind: int | None = FINAL) -> list[Any]:
    return [at(text), price, price + 0.5, price - 0.5, price + 0.25, volume, kind]


@pytest.fixture
def wired(engine: Engine) -> tuple[Engine, MinuteMarket, Clock]:
    """10:07:30 on a Wednesday. The source's five-minute bars end with a stale 10:05; the stream has
    heard every trade since 10:01:20, the minutes before that are the source's."""
    clock = Clock(at("2026-12-09 10:07:30"))
    engine.live = LiveBars(clock)
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    source_minutes = [minute("2026-12-09 10:00", 100, 1000), minute("2026-12-09 10:01", 101, 1100)]
    market = MinuteMarket(
        engine.research.market,
        {
            "5m": [
                [at("2026-12-09 09:55"), 99, 100, 98, 99.5, 9000],
                [at("2026-12-09 10:00"), 100, 101, 99, 100.5, 2000],  # read at 10:01: two minutes in it
                [at("2026-12-09 10:05"), 104, 104.5, 103.5, 104.2, 500],
            ],
            "1m": [[row[0], *row[1:6]] for row in source_minutes],
        },
    )
    connect(engine, market)
    built = {
        at("2026-12-09 10:01"): [101, 101.2, 100.9, 101.1, 300],  # heard from 10:01:20: part of it
        **{
            at(f"2026-12-09 10:0{n}"): [100 + n, 100.5 + n, 99.5 + n, 100.25 + n, 1000 + n]
            for n in range(2, 8)
        },
    }
    engine.live.take(pushed(built, since=at("2026-12-09 10:01:20")))
    engine.live.take(
        pushed(
            final={
                at(f"2026-12-09 10:0{n}"): [100 + n, 100.5 + n, 99.5 + n, 100.25 + n, 1000 + n]
                for n in range(2, 7)
            }
        )
    )
    return engine, market, clock


async def test_a_chart_is_drawn_up_to_the_minutes_the_stream_told_of(wired):
    engine, _, _ = wired
    chart = await engine.chart("NVDA", "5m", "1D", False)
    bars = {bar[0]: bar[1:] for bar in chart["bars"]}
    # 10:00 is the source's minutes for the part the stream missed and the broker's for the rest.
    assert bars[at("2026-12-09 10:00")] == [100, 104.5, 99.5, 104.25, 1000 + 1100 + 1002 + 1003 + 1004]
    # 10:05 is its minutes, the one under way too.
    assert bars[at("2026-12-09 10:05")] == [105, 107.5, 104.5, 107.25, 1005 + 1006 + 1007]
    assert bars[at("2026-12-09 09:55")] == [99, 100, 98, 99.5, 9000]  # older bars as the source has them
    live = chart["live"]
    assert live["bucket"] == at("2026-12-09 10:05") and live["streaming"] and live["n"] == 2
    assert [row[0] for row in live["minutes"]] == [at(f"2026-12-09 10:0{n}") for n in (5, 6, 7)]
    assert [row[6] for row in live["minutes"]] == [FINAL, FINAL, WHOLE]
    # The source's list is its own: drawing the chart changed nothing the next one is read from.
    assert engine.research._charts["NVDA", "5m"][1][-1] == [
        at("2026-12-09 10:05"),
        104,
        104.5,
        103.5,
        104.2,
        500,
    ]


async def test_the_tail_is_the_sources_bars_read_after_the_bar_was_over(wired, monkeypatch):
    engine, market, clock = wired
    await engine.chart("NVDA", "5m", "1D", False)
    reads = len(market.asked)
    # A minute ago the chart was read; a bar's time was over five seconds ago. (The cache keeps the
    # service's own clock; the stream's minutes are told by the table's.)
    engine.research._chart_read_at["NVDA", "5m"] -= 60
    clock.moment = at("2026-12-09 10:10:03")
    engine.live._heard_at = clock.moment  # the stream reported in every second meanwhile, with no trades
    over = int(time.time()) - 5
    tail = await engine.chart_tail("NVDA", "5m", False, at("2026-12-09 10:00"), over)
    assert len(market.asked) == reads + 1  # read again, though the copy kept was young enough to show
    await engine.chart_tail("NVDA", "5m", False, at("2026-12-09 10:00"), over)
    assert len(market.asked) == reads + 1  # and once only: a page asking next shares that reading
    # The bars that are over are the source's as they come, to be set beside what the page drew.
    assert tail["bars"][0] == [at("2026-12-09 10:00"), 100, 101, 99, 100.5, 2000]
    assert tail["live"]["bucket"] == at("2026-12-09 10:10") and tail["live"]["minutes"] == []

    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    async with AsyncClient(
        transport=ASGITransport(app=create_app(engine.config)), base_url="http://test"
    ) as client:
        url = "/api/stocks/NVDA/chart/tail"
        answer = await client.get(
            url, params={"interval": "5m", "since": at("2026-12-09 10:00"), "closed_by": 1}
        )
        assert answer.status_code == 200 and answer.json()["interval"] == "5m"
        assert (
            await client.get(url, params={"interval": "1d", "since": 0, "closed_by": 1})
        ).status_code == 422


async def test_whatever_fails_in_the_bars_the_prices_and_plans_go_on(engine: Engine, monkeypatch):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    await engine.research.refresh_quotes(["NVDA"])
    price = engine.research.quote("NVDA")["price"] + 1.25
    heard_by_plans, over = [], asyncio.Event()

    def broken(pushed: Any) -> dict:
        raise KeyError("a minute")

    async def ticks(following: Any) -> Any:
        yield Pushed({"NVDA": (price, "2026-12-09T15:00:00Z")})
        over.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(engine.live, "take", broken)
    monkeypatch.setattr(engine.planner, "pushed", lambda prices: heard_by_plans.append(dict(prices)) or {})
    engine.research.market.ticks = ticks
    following = asyncio.create_task(engine._price_stream())
    await asyncio.wait_for(over.wait(), 5)
    following.cancel()
    await asyncio.gather(following, return_exceptions=True)
    assert engine.research.quote("NVDA")["price"] == price
    assert heard_by_plans == [{"NVDA": (price, "2026-12-09T15:00:00Z")}]  # a plain batch, as before
    assert "实时成交画 K 线失败" in engine.store.activity(5)[0]["message"]


async def test_the_days_bar_takes_the_brokers_open_range_and_volume(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    daily = await engine.research.bars("NVDA")
    today = daily[-1]
    engine.live = LiveBars(Clock(1e12))
    sent = [today[0], today[1] - 1, today[2] + 1, today[3] - 1, today[4], 9_999_999.0, 0]
    engine.live.take(pushed(daily=sent, since=1.0))
    chart = await engine.chart("NVDA", "1d", "1Y", False)
    assert chart["bars"][-1] == [today[0], today[1] - 1, today[2] + 1, today[3] - 1, today[4], 9_999_999.0]
    assert (await engine.research.bars("NVDA"))[-1] == today  # the stored history is left as it was

    weekly = await engine.chart("NVDA", "1w", "1Y", False)
    assert weekly["live"]["counted"] == [today[0], 9_999_999.0]
