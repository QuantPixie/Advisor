"""Twelve Data US snapshots and bars over its REST API.

Built from https://twelvedata.com/docs and the official OpenAPI document
(https://api.twelvedata.com/doc/swagger/openapi.json, read 2026-12-11).
The quote's timestamp marks the opening time of its interval.
We prefer the separate last update time and otherwise report the interval timestamp.
This adapter uses regular-session display data. Plan entitlements control which
symbols and history the vendor returns. ChartWire handles the optional price
WebSocket separately. See docs/limits.md for the authenticated read checks.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from .. import wording
from ..util import finite, iso, pct_change
from . import Http, SourceError
from .restmarket import (
    _BAD_INTERVAL,
    _BAD_REPLY,
    _QUOTA,
    RequestBudget,
    check_quote,
    epoch,
    expect,
    first_day,
    first_moment,
    is_limit,
    minute_limit,
    moment,
    mover,
    ohlcv,
    positive,
    read_json,
    records,
    symbol_reads,
    token,
)

BASE = "https://api.twelvedata.com"
INTERVALS = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
    "4h": "4h",
    "1d": "1day",
    "1mo": "1month",
}
PAGE = 5000


class TwelveData:
    name = "twelvedata"
    label = "Twelve Data"
    execution_quotes = False
    chart_prices_only = True
    next_earnings_cost = 20
    ranking_cost = 100

    def __init__(self, http: Http, api_key: str, paid_rpm: str = "") -> None:
        self._http = http
        self._auth = {"Authorization": f"apikey {token(api_key)}"}
        limit = minute_limit(paid_rpm)
        self._budget = (
            RequestBudget(self.name, (60, limit))
            if limit
            else RequestBudget(self.name, (60, 8), (86400, 800))
        )

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": "Twelve Data", "options": wording.say("不提供")}

    async def _get(self, path: str, *, credits: int = 1, **params: Any) -> dict[str, Any]:
        data = expect(
            await read_json(
                self._http,
                self.name,
                f"{BASE}/{path}",
                self._budget,
                credits=credits,
                params={"country": "United States", **params},
                headers=self._auth,
            ),
            dict,
            self.name,
        )
        if data.get("status") != "error":
            return data
        message = str(data.get("message", ""))
        code_number = finite(data.get("code"))
        code = int(code_number) if code_number and code_number.is_integer() else None
        if code == 429 or is_limit(message):
            raise SourceError(self.name, wording.say(_QUOTA), 429)
        raise SourceError(self.name, wording.say("Twelve Data 拒绝了这项查询"), code)

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        """Grow / Venture. The per-symbol next release avoids a truncated market-wide calendar."""
        sessions = {"Pre Market": "before_open", "After Hours": "after_close"}
        found: dict[str, list[dict[str, Any]]] = {}
        if start > end:
            return found
        for symbol in dict.fromkeys(symbols):
            data = await self._get("earnings", credits=self.next_earnings_cost, symbol=symbol, period="next")
            meta = expect(data.get("meta"), dict, self.name)
            if meta.get("symbol") != symbol or meta.get("currency") not in (None, "USD"):
                raise SourceError(self.name, wording.say(_BAD_REPLY))
            found[symbol] = []
            for row in records(data.get("earnings"), self.name):
                try:
                    day = date.fromisoformat(str(row.get("date")))
                except ValueError:
                    continue
                if start <= day <= end:
                    found[symbol].append(
                        {
                            "date": day.isoformat(),
                            "session": sessions.get(str(row.get("time"))),
                            "reported": finite(row.get("eps_actual")) is not None,
                        }
                    )
        return found

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        """Pro / Venture. Each direction costs 100 credits regardless of the requested size."""
        self._budget.check(2 * self.ranking_cost)
        result = {}
        for direction in ("gainers", "losers"):
            data = await self._get(
                "market_movers/stocks",
                credits=self.ranking_cost,
                country="USA",
                direction=direction,
                outputsize=min(max(1, top), 50),
            )
            result[direction] = [
                item
                for row in records(data.get("values"), self.name)
                if (item := mover(row.get("symbol"), row.get("last"), row.get("percent_change")))
            ][:top]
        return result

    async def _quote(self, symbol: str) -> dict[str, Any]:
        data = await self._get("quote", symbol=symbol, interval="1day")
        if data.get("currency") != "USD" or data.get("symbol") != symbol:
            return {}
        price, prior = positive(data.get("close")), positive(data.get("previous_close"))
        latest = data.get("last_update_at")
        at = moment(latest) or epoch(latest) or epoch(data.get("timestamp"))
        if price is None:
            return {}
        return {
            "price": price,
            "prev_close": prior,
            "change_pct": pct_change(price, prior),
            "day_volume": finite(data.get("volume")),
            "as_of": iso(at) if at else None,
        }

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        found = await symbol_reads(symbols, self._quote, {})
        return {symbol: row for symbol, row in found.items() if row}

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in INTERVALS:
            raise SourceError(self.name, wording.say(_BAD_INTERVAL))
        return await symbol_reads(symbols, lambda symbol: self._bars(symbol, start, interval), [])

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        daily = interval in ("1d", "1mo")
        begin = (
            first_day(start).isoformat()
            if daily
            else first_moment(start).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        )
        query = {
            "symbol": symbol,
            "interval": INTERVALS[interval],
            "start_date": begin,
            "outputsize": PAGE,
            "order": "desc",
            "timezone": "UTC",
            "adjust": "splits",
        }
        found: dict[str | int, list[Any]] = {}
        for _ in range(4):
            try:
                data = await self._get("time_series", **query)
            except SourceError as error:
                if error.status == 429 and found:
                    break
                raise
            meta = expect(data.get("meta"), dict, self.name)
            if meta.get("currency") != "USD" or meta.get("symbol") != symbol:
                raise SourceError(self.name, wording.say(_BAD_REPLY))
            rows = records(data.get("values"), self.name)
            times = []
            for row in rows:
                at = moment(row.get("datetime"))
                if at is None:
                    continue
                times.append(at)
                when: str | int = at.date().isoformat() if daily else int(at.timestamp())
                if (daily and at.date() < first_day(start)) or (not daily and at < first_moment(start)):
                    continue
                bar = ohlcv([row.get(field) for field in ("open", "high", "low", "close", "volume")])
                if bar is not None:
                    found[when] = [when, *bar]
            if len(rows) < PAGE or not times:
                break
            oldest = min(times)
            end = (
                (oldest.date() - timedelta(days=1)).isoformat()
                if daily
                else (oldest - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")
            )
            if end < begin or end >= str(query.get("end_date", "9999")):
                break
            query["end_date"] = end
        return [found[key] for key in sorted(found)]
