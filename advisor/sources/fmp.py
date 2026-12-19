"""Financial Modeling Prep's Stable API, read on 2026-12-11.

Quotes are regular-session snapshots. Basic is limited to selected symbols, and has no intraday
charts or stock search news. Starter adds US coverage, news and 5-minute through 4-hour bars.
1-minute bars and batch quotes need Premium or higher. Dates for US bars are exchange-local.
FMP's stock news examples omit the zone; naive publication times are read as New York time.
The stable earnings calendar is market-wide. Share a bounded, short-lived listing between
the symbols on the same watchlist. Market movers and the calendar require separate entitlements.
https://site.financialmodelingprep.com/developer/docs/stable/earnings-calendar
https://site.financialmodelingprep.com/developer/docs/stable/most-active
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from time import monotonic
from typing import Any, ClassVar

from .. import wording
from ..util import MARKET_TZ, finite, market_day
from . import Http, SourceError
from .market_rest import (
    MarketRest,
    add_article,
    aggregate,
    article,
    bar,
    dated,
    positive,
    quote_row,
    timestamp,
)

API = "https://financialmodelingprep.com/stable"
INTRADAY = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1hour", "4h": "4hour"}
NEWS_PAGE = 100


class FMP:
    name = "fmp"
    label = "Financial Modeling Prep"
    feeds: ClassVar[dict[str, str]] = {"stocks": "FMP", "options": "—"}
    execution_quotes = False  # the quote's entitlement, actual venue and delay are not reported

    def __init__(self, http: Http, api_key: str, stream_plan: str = "") -> None:
        self._rest = MarketRest(http, self.name, 250)  # below the lowest paid plan's 300/min
        self.stream_plan = stream_plan.strip().lower()
        self._key = api_key
        self._batch = True
        self._calendar_lock = asyncio.Lock()
        self._calendar: dict[str, list[dict[str, Any]]] = {}
        self._window: tuple[date, date] | None = None
        self._checked = 0.0

    async def _rows(self, endpoint: str, **params: Any) -> list[dict[str, Any]]:
        response = await self._rest.read(f"{API}/{endpoint}", params | {"apikey": self._key})
        if response.status_code == 429 or (
            response.status_code in (400, 402, 403) and "limit reach" in response.text.lower()
        ):
            raise self._rest.limited(response, wait=900)
        if response.status_code == 402:
            refused = wording.say("FMP 当前套餐不含这项数据，请核对 Basic 或付费套餐权限")
            raise SourceError(self.name, refused, 402)
        rows = self._rest.json(response)
        if not isinstance(rows, list):
            if "limit reach" in response.text.lower():
                raise self._rest.limited(response, wait=900)
            raise SourceError(self.name, wording.say("无法识别 FMP 的列表答复"))
        return [row for row in rows if isinstance(row, dict)]

    async def check(self) -> None:
        if not await self.quotes(["AAPL"]):  # AAPL also belongs to the Basic tier
            raise SourceError(self.name, wording.say("FMP 没有返回 AAPL 的报价"))

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        local_symbols = {_code(symbol): symbol for symbol in symbols}
        asked = list(local_symbols)
        rows = []
        denied = None
        for at in range(0, len(asked), 50):
            batch = asked[at : at + 50]
            if self._batch and len(batch) > 1:
                try:
                    rows.extend(await self._rows("batch-quote", symbols=",".join(batch)))
                    continue
                except SourceError as error:
                    if error.status not in (402, 403):
                        raise
                    self._batch = False
            for symbol in batch:
                try:
                    rows.extend(await self._rows("quote", symbol=symbol))
                except SourceError as error:
                    if error.status not in (402, 403, 404):
                        raise
                    denied = error
        quotes = {}
        for row in rows:
            symbol = row.get("symbol")
            price, stamp = positive(row.get("price")), timestamp(row.get("timestamp"))
            if (
                isinstance(symbol, str)
                and symbol in local_symbols
                and price is not None
                and stamp is not None
            ):
                quotes[local_symbols[symbol]] = quote_row(
                    price, positive(row.get("previousClose")), row.get("volume"), stamp
                )
        if not quotes and denied:
            raise denied
        return quotes

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        """FMP ranks by percentage change and activity. Its activity list can omit volume."""
        result = {}
        for key, endpoint in (
            ("gainers", "biggest-gainers"),
            ("losers", "biggest-losers"),
            ("most_active", "most-actives"),
        ):
            rows = await self._rows(endpoint)
            result[key] = [
                {
                    "symbol": row["symbol"],
                    "price": positive(row.get("price")),
                    "percent_change": finite(row.get("changesPercentage")),
                    **(
                        {"volume": finite(row.get("volume")), "trade_count": None}
                        if key == "most_active"
                        else {}
                    ),
                }
                for row in rows
                if isinstance(row.get("symbol"), str) and row["symbol"]
            ][:top]
        return result

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        if not symbols or start > end:
            return {}
        async with self._calendar_lock:
            if self._window != (start, end) or monotonic() - self._checked >= 3600:
                found: dict[str, dict[str, dict[str, Any]]] = {}
                day = start
                while day <= end:
                    until = min(day + timedelta(days=89), end)
                    rows = await self._rows(
                        "earnings-calendar", **{"from": day.isoformat(), "to": until.isoformat()}
                    )
                    for row in rows:
                        symbol = row.get("symbol")
                        try:
                            at = date.fromisoformat(str(row.get("date")))
                        except ValueError:
                            continue
                        if isinstance(symbol, str) and symbol and day <= at <= until:
                            found.setdefault(symbol, {})[at.isoformat()] = {
                                "date": at.isoformat(),
                                "session": None,
                                "reported": finite(row.get("epsActual")) is not None
                                or finite(row.get("revenueActual")) is not None,
                            }
                    day = until + timedelta(days=1)
                self._calendar = {symbol: [rows[at] for at in sorted(rows)] for symbol, rows in found.items()}
                self._window, self._checked = (start, end), monotonic()
            return {symbol: self._calendar.get(_code(symbol), []) for symbol in symbols}

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in INTRADAY and interval not in ("1d", "1mo"):
            raise SourceError(
                self.name,
                wording.say("{source} 不提供 {interval} 周期", source=self.label, interval=interval),
            )
        result, denied = {}, None
        for symbol in dict.fromkeys(symbols):
            try:
                result[symbol] = await self._bars(symbol, start, interval)
            except SourceError as error:
                if error.status not in (402, 403, 404):
                    raise
                denied, result[symbol] = error, []
        if denied and not any(result.values()):
            raise denied
        return result

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        today = market_day()
        day = market_day(start) if isinstance(start, datetime) else start
        intraday = interval in INTRADAY
        endpoint = f"historical-chart/{INTRADAY[interval]}" if intraday else "historical-price-eod/full"
        # Stay below the provider's date and record caps. Fetch recent chunks first since a plan may
        # refuse the older range. Stop at the first empty older chunk.
        window = timedelta(days=7 if interval == "1m" else 28 if intraday else 3650)
        cutoff = start if isinstance(start, datetime) else datetime.combine(start, time.min, MARKET_TZ)
        bars: dict[int | str, list[Any]] = {}
        last = today
        while last >= day:
            first = max(day, last - window + timedelta(days=1))
            params = {"symbol": _code(symbol), "from": first.isoformat(), "to": last.isoformat()}
            try:
                rows = await self._rows(endpoint, **params)
            except SourceError as error:
                if bars and error.status in (402, 403):
                    break  # a paid age limit cannot erase the recent history
                raise
            for row in rows:
                if stamp := dated(row.get("date"), MARKET_TZ):
                    if not (first <= stamp.date() <= last) or (intraday and stamp < cutoff):
                        continue
                    key = int(stamp.timestamp()) if intraday else stamp.date().isoformat()
                    if formatted := bar(key, row):
                        bars[key] = formatted
            if not rows and last != today:
                break
            last = first - timedelta(days=1)
        rows = [bars[key] for key in sorted(bars)]
        return aggregate(rows, lambda day: day[:7] + "-01") if interval == "1mo" else rows

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 10) -> list[dict[str, Any]]:
        if not symbols:
            return []
        asked = {_code(symbol): symbol for symbol in symbols}
        articles: dict[str, dict[str, Any]] = {}
        for page in range(min(max_pages, 100)):
            rows = await self._rows(
                "news/stock",
                symbols=",".join(sorted(asked)),
                page=page,
                limit=NEWS_PAGE,
                **{"from": market_day(since).isoformat(), "to": market_day().isoformat()},
            )
            for row in rows:
                symbol = row.get("symbol")
                if not isinstance(symbol, str) or symbol not in asked:
                    continue
                story = article(
                    self.name,
                    row.get("url"),
                    row.get("title"),
                    row.get("text"),
                    dated(row.get("publishedDate"), MARKET_TZ),
                    since,
                    [asked[symbol]],
                    row.get("publisher"),
                )
                if story:
                    add_article(articles, story)
            if len(rows) < NEWS_PAGE:
                break
        return sorted(articles.values(), key=lambda row: row["published_at"], reverse=True)


def _code(symbol: str) -> str:
    """US share classes such as BRK.B are returned as BRK-B by FMP."""
    return symbol.replace(".", "-")
