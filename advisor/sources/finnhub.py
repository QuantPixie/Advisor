"""Finnhub US stock quotes, premium candles, North American company news and the earnings calendar.

Based on https://finnhub.io/docs/api (2026-12-11); quotes and news checked with a free key that day.
The stock quote does not give the session's volume, bid/ask or official close. The candle
documentation gives a timestamp for each row but does not say whether its US intraday bars
include extended hours. No option-chain endpoint was confirmed in its public documentation.
The earnings calendar is on the free plan; its dates are the vendor's listing and may move until
the company confirms them.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .. import wording
from ..util import MARKET_TZ, finite, html_to_text, iso, pct_change, utcnow
from . import Http, SourceError
from .header_rest import HeaderRest, moment
from .market_rest import add_article, aggregate, article

RESOLUTIONS = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "60", "1d": "D", "1mo": "M"}
CANDLE_KEYS = ("t", "o", "h", "l", "c", "v")
INTRADAY_SPAN = timedelta(days=28)
MAX_CANDLE_WINDOWS = 12
# When in the day results are due, as the calendar says it; anything else is left unsaid.
SESSIONS = {"bmo": "before_open", "amc": "after_close", "dmh": "during_hours"}


def _four_hour_bucket(stamp: int) -> int:
    local = datetime.fromtimestamp(stamp, MARKET_TZ)
    return int(local.replace(hour=(local.hour // 4) * 4, minute=0, second=0, microsecond=0).timestamp())


class Finnhub:
    name = "finnhub"
    label = "Finnhub"
    execution_quotes = False

    def __init__(self, http: Http, api_key: str) -> None:
        if not api_key or not api_key.isascii() or any(c.isspace() or not c.isprintable() for c in api_key):
            raise ValueError(wording.say("API 密钥不能包含空格或换行"))
        # The free plan lists 60 calls/minute, with a separate 30/second global limit. This app
        # makes serial requests within a call and leaves room for other quote and news work.
        self._rest = HeaderRest(
            http, self.name, "https://finnhub.io/api/v1", {"X-Finnhub-Token": api_key}, 50, per_second=30
        )

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": self.label, "options": wording.say("不提供")}

    async def check(self) -> None:
        if not await self.quotes(["SPY"]):
            raise SourceError(self.name, "no SPY quote")

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        try:
            answer = await self._rest.json(path, params)
        except SourceError as error:
            if path == "/stock/candle" and error.status == 403:
                raise SourceError(
                    self.name, wording.say("Finnhub 的 K 线需要 Stock Candles Premium 权限"), 403
                ) from error
            raise
        if isinstance(answer, dict) and answer.get("error"):
            raise SourceError(self.name, "API rejected this request")
        return answer

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        found = {}
        for symbol in dict.fromkeys(symbols):
            row = await self._get("/quote", {"symbol": symbol})
            if not isinstance(row, dict):
                raise SourceError(self.name, "invalid quote response")
            price, prev = finite(row.get("c")), finite(row.get("pc"))
            stamp = moment(row.get("t"))
            if price is not None and price > 0:
                found[symbol] = {
                    "price": price,
                    "prev_close": prev if prev and prev > 0 else None,
                    "change_pct": pct_change(price, prev),
                    "as_of": iso(stamp) if stamp else None,
                    "day_volume": None,
                    "bid": None,
                    "ask": None,
                }
        return found

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        resolution = RESOLUTIONS.get(interval)
        if resolution is None:
            raise SourceError(self.name, f"unsupported bar interval {interval}")
        begin = start if isinstance(start, datetime) else datetime.combine(start, time.min, MARKET_TZ)
        end = utcnow()
        intraday = resolution.isdigit()
        if interval == "4h":
            local = begin.astimezone(MARKET_TZ)
            begin = local.replace(hour=local.hour // 4 * 4, minute=0, second=0, microsecond=0)
        if intraday and end - begin > INTRADAY_SPAN * MAX_CANDLE_WINDOWS:
            raise SourceError(self.name, "intraday history request exceeds the supported date range")
        return {
            symbol: await self._candles(symbol, begin, end, interval, resolution)
            for symbol in dict.fromkeys(symbols)
        }

    async def _candles(
        self, symbol: str, begin: datetime, end: datetime, interval: str, resolution: str
    ) -> list[list[Any]]:
        found: dict[int | str, list[Any]] = {}
        while begin <= end:
            stop = min(end, begin + INTRADAY_SPAN) if resolution.isdigit() else end
            after = int(stop.timestamp())
            answer = await self._get(
                "/stock/candle",
                {"symbol": symbol, "resolution": resolution, "from": int(begin.timestamp()), "to": after},
            )
            if not isinstance(answer, dict):
                raise SourceError(self.name, "invalid candle response")
            if answer.get("s") == "ok":
                series = [answer.get(key) for key in CANDLE_KEYS]
                if not all(isinstance(values, list) and len(values) == len(series[0]) for values in series):
                    raise SourceError(self.name, "mismatched candle series")
                for stamp, *values in zip(*series, strict=True):
                    at = moment(stamp)
                    prices = [finite(value) for value in values]
                    if at is None or any(value is None for value in prices):
                        continue
                    local = at.astimezone(MARKET_TZ).date()
                    when = (
                        int(at.timestamp())
                        if resolution.isdigit()
                        else (local.replace(day=1) if interval == "1mo" else local).isoformat()
                    )
                    found[when] = [when, *prices]
            elif answer.get("s") != "no_data":
                raise SourceError(self.name, "invalid candle status")
            if stop >= end:
                break
            begin = datetime.fromtimestamp(after + 1, MARKET_TZ)
        rows = [found[stamp] for stamp in sorted(found)]
        return aggregate(rows, _four_hour_bucket) if interval == "4h" else rows

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        """The days each company is listed to report results on, oldest first: ``{date, session,
        reported}``. ``session`` is when in the day (``SESSIONS``) or None where the calendar
        does not say; ``reported`` is true once the row carries the figures themselves."""
        found: dict[str, list[dict[str, Any]]] = {}
        for symbol in dict.fromkeys(symbols):
            answer = await self._get(
                "/calendar/earnings", {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()}
            )
            rows = answer.get("earningsCalendar") if isinstance(answer, dict) else None
            if not isinstance(rows, list):
                raise SourceError(self.name, "invalid earnings calendar response")
            rows = [row for row in rows if isinstance(row, dict)]
            # A company with several share classes is listed under one of them (GOOG under GOOGL), so
            # an answer that names a single company is taken as the one asked about; from an answer
            # that names several, only the rows for the very symbol are.
            named = {row.get("symbol") for row in rows}
            listed: dict[str, dict[str, Any]] = {}
            for row in rows:
                if len(named) > 1 and row.get("symbol") != symbol:
                    continue
                try:
                    day = date.fromisoformat(str(row.get("date")))
                except ValueError:
                    continue
                if start <= day <= end:
                    listed[day.isoformat()] = {
                        "date": day.isoformat(),
                        "session": SESSIONS.get(str(row.get("hour") or "")),
                        "reported": finite(row.get("epsActual")) is not None
                        or finite(row.get("revenueActual")) is not None,
                    }
            found[symbol] = [listed[day] for day in sorted(listed)]
        return found

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 1) -> list[dict[str, Any]]:
        if max_pages < 1:
            return []
        wanted = set(symbols)
        found: dict[str, dict[str, Any]] = {}
        now = utcnow()
        since = since.astimezone(UTC)
        for symbol in dict.fromkeys(symbols):
            # The endpoint takes calendar days and has no documented cursor. UTC dates cover its
            # epoch timestamps, and the precise cutoff is enforced on the returned stories.
            rows = await self._get(
                "/company-news",
                {"symbol": symbol, "from": since.date().isoformat(), "to": now.date().isoformat()},
            )
            if not isinstance(rows, list):
                raise SourceError(self.name, "invalid company news response")
            self._articles(found, rows, wanted, since, symbol)
        return sorted(found.values(), key=lambda row: row["published_at"], reverse=True)

    def pushed_news(self, data: list, wanted: set[str]) -> list[dict[str, Any]]:
        """Premium subscribe-news messages share identifiers with REST. No implicit ticker."""
        found: dict[str, dict[str, Any]] = {}
        self._articles(found, data, wanted, utcnow() - timedelta(days=1))
        return list(found.values())

    def _articles(self, found: dict, rows: list, wanted: set[str], since: datetime, symbol: str = "") -> None:
        for row in rows:
            if not isinstance(row, dict):
                continue
            at = moment(row.get("datetime"))
            news_id, title = row.get("id") or row.get("urlId"), row.get("headline")
            if at is None or at < since or not news_id or not isinstance(title, str) or not title.strip():
                continue
            related = str(row.get("related") or "")
            tags = {tag.strip().upper() for tag in related.split(",")} & wanted
            if symbol:  # A REST reply belongs to the company in the query.
                tags.add(symbol)
            if not tags:
                continue
            summary = row.get("summary")
            entry = article(
                self.name,
                row.get("url"),
                title,
                html_to_text(summary, 600) if isinstance(summary, str) else "",
                at,
                since,
                sorted(tags),
                row.get("source"),
            )
            if entry is not None:
                add_article(found, entry | {"uid": f"finnhub:{news_id}"})
