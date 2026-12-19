"""The chart's night: Blue Ocean's own bars of 20:00 to 4:00 folded into the consolidated feed's,
when the reader shows the hours outside the regular session; a trading day begins with its night."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import test_service
from test_service import connect

from advisor.analytics.market import with_night
from advisor.engine import Engine
from advisor.sources import Http, SourceError
from advisor.sources.alpaca import Alpaca
from advisor.util import MARKET_TZ

engine = test_service.engine


def at(text: str) -> int:
    """Epoch seconds of a moment in New York."""
    return int(datetime.fromisoformat(text).replace(tzinfo=MARKET_TZ).timestamp())


def row(moment: str, price: float, volume: float = 100) -> dict:
    stamp = datetime.fromisoformat(moment).replace(tzinfo=MARKET_TZ).astimezone(UTC)
    return {
        "t": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "o": price,
        "h": price + 1,
        "l": price - 1,
        "c": price,
        "v": volume,
    }


def http_with(handler: Any) -> Http:
    return Http("test-agent", transport=httpx.MockTransport(handler))


async def test_alpaca_reads_the_night_venues_bars_and_keeps_those_of_the_night():
    asked: list[dict] = []
    rows = [row("2026-12-07 19:45", 100), row("2026-12-07 20:00", 101), row("2026-12-08 03:45", 102)]

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        if request.url.params.get("feed") == "boats" and "end" not in request.url.params:
            return httpx.Response(403, text="subscription does not permit querying recent data")
        return httpx.Response(200, json={"bars": {"NVDA": rows}, "next_page_token": None})

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    start = datetime(2026, 12, 7, tzinfo=UTC)
    night = await alpaca.night_bars(["NVDA"], start, "15m")
    # A plan that may read only the feed's history gets it fifteen minutes old;
    # a bar from before 20:00 is not the night's.
    assert [bar[0] for bar in night["NVDA"]] == [at("2026-12-07 20:00"), at("2026-12-08 03:45")]
    assert [query["feed"] for query in asked] == ["boats", "boats"] and "end" in asked[1]
    # Asked again, it goes straight to what the subscription allows; the day's bars keep their own feeds.
    await alpaca.night_bars(["NVDA"], start, "15m")
    assert "end" in asked[2] and [shape["feed"] for shape in alpaca._bar_shapes] == ["sip", "sip", "iex"]


def test_a_moment_both_feeds_traded_is_the_trades_of_both():
    day = [[at("2026-12-07 15:45"), 100, 101, 99, 100.5, 5000]]
    exchanges = [
        [at("2026-12-07 21:00"), 100, 102, 99.5, 101, 300]
    ]  # the consolidated feed's share of the night
    venue = [
        [at("2026-12-07 20:00"), 100.4, 100.8, 100.1, 100.6, 900],
        [at("2026-12-07 21:00"), 100.9, 103, 100, 102, 700],
    ]
    merged = with_night(day + exchanges, venue)
    assert [bar[0] for bar in merged] == [
        at("2026-12-07 15:45"),
        at("2026-12-07 20:00"),
        at("2026-12-07 21:00"),
    ]
    assert merged[1] == venue[0]  # the hour the exchanges pause: the venue's bar as it is
    # Both traded: the wider range, the volumes together, open and close of the feed that traded more.
    assert merged[2] == [at("2026-12-07 21:00"), 100.9, 103, 99.5, 102, 1000]
    assert with_night(day, []) == day


class NightMarket:
    """A market source that has a night: day bars and the night venue's, as asked."""

    def __init__(self, inner: Any, day: list, night: list | Exception) -> None:
        self._inner, self.day, self.night, self.night_asked = inner, day, night, 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def bars(self, symbols: list[str], start: Any, interval: str) -> dict:
        return (
            {"NVDA": self.day}
            if interval != "1d" and interval != "1mo"
            else await self._inner.bars(symbols, start, interval)
        )

    async def night_bars(self, symbols: list[str], start: Any, interval: str) -> dict:
        self.night_asked += 1
        if isinstance(self.night, Exception):
            raise self.night
        return {"NVDA": self.night}


async def test_the_chart_shows_the_night_with_the_hours_outside_the_session_and_a_day_begins_with_it(
    engine: Engine,
):
    friday = [
        [at("2026-12-04 15:30"), 100, 101, 99, 100, 5000],
        [at("2026-12-04 19:30"), 100, 100.5, 99.5, 100, 50],
    ]
    monday = [
        [at("2026-12-07 04:30"), 101, 101.5, 100.5, 101, 80],
        [at("2026-12-07 10:00"), 101, 102, 100, 101.5, 6000],
    ]
    sunday_night = [
        [at("2026-12-06 20:00"), 100.2, 100.9, 100.1, 100.8, 400],
        [at("2026-12-07 03:30"), 100.8, 101, 100.7, 101, 200],
    ]
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    market = NightMarket(engine.research.market, friday + monday, sunday_night)
    connect(engine, market)

    plain = await engine.chart("NVDA", "30m", "1D", False)
    assert [bar[0] for bar in plain["bars"]] == [at("2026-12-04 15:30"), at("2026-12-07 10:00")]
    assert market.night_asked == 0  # the regular session alone asks nothing of the night

    shown = await engine.chart("NVDA", "30m", "1D", True)
    times = [bar[0] for bar in shown["bars"]]
    assert times == sorted([*(bar[0] for bar in friday + monday), *(bar[0] for bar in sunday_night)])
    # One day on screen is Monday's trading day, and that began on Sunday evening with its night.
    assert shown["visible_from"] == at("2026-12-06 20:00")
    assert (await engine.chart("NVDA", "30m", "5D", True))["visible_from"] == at("2026-12-04 15:30")


async def test_a_source_that_may_not_read_the_night_venue_gives_the_chart_its_own_bars_and_is_let_be(
    engine: Engine,
):
    day = [
        [at("2026-12-07 10:00"), 101, 102, 100, 101.5, 6000],
        [at("2026-12-07 19:30"), 101, 101, 100, 100.5, 30],
    ]
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    market = NightMarket(engine.research.market, day, SourceError("alpaca", "subscription", 403))
    connect(engine, market)
    assert [bar[0] for bar in (await engine.chart("NVDA", "30m", "1D", True))["bars"]] == [
        bar[0] for bar in day
    ]
    engine.research._charts.clear()
    await engine.chart("NVDA", "30m", "1D", True)
    assert market.night_asked == 1  # not asked again within the hour
    assert "night_chart" in engine.research.errors
    engine.research._night_bars_retry_at -= timedelta(hours=2).total_seconds()
    market.night = []
    await engine.chart("NVDA", "30m", "1D", True)
    assert market.night_asked == 2 and "night_chart" not in engine.research.errors
