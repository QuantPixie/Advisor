"""Separate network boundary for the paper operator. There is no live URL fallback."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from advisor.sources import Http
from advisor.sources.alpaca import DATA_URL, PAPER_URL, Alpaca

from .model import UNIVERSE, require, shortlist

EASTERN = ZoneInfo("America/New_York")
READS = frozenset(
    "https://paper-api.alpaca.markets/v2/" + path
    for path in (
        "account",
        "positions",
        "orders",
        "orders:by_client_order_id",
        "clock",
        "calendar",
        "account/activities/FILL",
    )
) | {"https://data.alpaca.markets/v2/stocks/bars", "https://data.alpaca.markets/v2/stocks/snapshots"}
ORDER = "https://paper-api.alpaca.markets/v2/orders"


def when(stamp: str) -> float:
    date = datetime.fromisoformat(stamp)
    require(date.tzinfo is not None, "naive timestamp")
    return date.timestamp()


def iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat()


class PaperHttp(Http):
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(
            "QuantPixie/Advisor paper operator",
            transport or httpx.AsyncHTTPTransport(retries=0, trust_env=False),
        )
        self.authorize: Callable[[dict], Awaitable[None]] | None = None

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if method == "GET":
            require(url in READS, "unexpected data endpoint")
        else:
            check, self.authorize = self.authorize, None
            require(method == "POST" and url == ORDER and check is not None, "paper writes disabled")
            require(kwargs.get("attempts") == 1 and not kwargs.get("params"), "invalid order request")
            await check(kwargs["json"])
        kwargs.update(follow_redirects=False, attempts=1)
        return await super().request(method, url, **kwargs)


class Paper(Alpaca):
    def __init__(self, http: PaperHttp, key: str, secret: str):
        require(key and secret and PAPER_URL + "/v2/orders" == ORDER, "missing paper configuration")
        require(DATA_URL == "https://data.alpaca.markets", "market origin changed")
        super().__init__(http, key, secret)
        self._trading_urls = [PAPER_URL]
        self._bar_shapes = [{"feed": "sip"}]
        self._quote_shapes = [{"feed": "sip"}]
        self.channel = http

    async def read(self, path: str, **params):
        return await self.channel.get_json(
            PAPER_URL + "/v2/" + path, source="alpaca", headers=self._headers, params=params
        )

    async def time_now(self) -> tuple[int, bool]:
        clock = await self.read("clock")
        stamp = when(clock["timestamp"])
        require(type(clock["is_open"]) is bool and abs(time.time() - stamp) < 15, "clock not current")
        return int(stamp), clock["is_open"]

    async def rank(self, now: int) -> tuple[str, dict[str, int]]:
        today = datetime.fromtimestamp(now, EASTERN).date()
        start = today - timedelta(days=210)
        calendar = await self.intraday_calendar(start, today)
        sessions = [datetime.fromtimestamp(end, EASTERN).date() for _, end in calendar if end + 1200 < now]
        require(sessions and 0 <= (today - sessions[-1]).days < 6, "stale calendar")
        key = sessions[-1].isoformat()
        return key, shortlist(await self.daily_bars(list(UNIVERSE), start), sessions)
