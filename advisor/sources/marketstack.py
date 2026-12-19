"""Marketstack v2 from the official APILayer OpenAPI and plan table (2026-12-11).

The free plan includes HTTPS, EOD data, and 100 symbol requests/month. Each symbol
costs one even in a batch, so reads use single-symbol requests and reuse the day's
cached quotes/history. Intraday prices without IEX TOPS entitlements are reference
data. The EOD read was checked with a key. A precise timestamp on the intraday
marketstack_last field remains unverified. Credentials require HTTPS without redirects.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta
from datetime import time as day_time
from typing import Any

from .. import wording
from ..util import MARKET_TZ, finite, iso, pct_change, utcnow
from . import Http, SourceError
from .market_rest import aggregate
from .restmarket import (
    RequestBudget,
    check_quote,
    expect,
    first_day,
    first_moment,
    moment,
    ohlcv,
    positive,
    read_json,
    records,
    symbol_reads,
    token,
)

BASE = "https://api.marketstack.com/v2"
PLANS = {"free": 100, "basic": 10_000, "professional": 100_000, "business": 500_000}
PLAN_HISTORY = {"free": 365, "basic": 3_650}
CANDLE = ("open", "high", "low", "close", "volume")
INTRADAY = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1hour", "4h": "1hour"}
US_EXCHANGES = frozenset(
    {"XNYS", "XNAS", "XASE", "ARCX", "BATS", "BATY", "IEXG", "XCHI", "OTCM", "PINX", "OTCB", "OTCQ"}
)
MAX_PAGES = 12
MAX_CACHE = 128
LOCAL_MONTH_SECONDS = 31 * 24 * 60 * 60
PAGE_SIZE = 1_000
BAD_DATA = "行情接口的答复无法识别"


def _matches(row: dict[str, Any], symbol: str) -> bool:
    reported = row.get("symbol") or row.get("ticker")
    currency = row.get("price_currency") or row.get("currency")
    exchange = row.get("exchange_code") or row.get("exchange")
    return (
        isinstance(reported, str)
        and reported.upper().replace("-", ".") == symbol.upper().replace("-", ".")
        and (currency == "USD" or (not currency and exchange in US_EXCHANGES))
    )


def _eod_key() -> date:
    """One refresh per US session, beginning late in the evening. Holidays may give the same close."""
    now = utcnow().astimezone(MARKET_TZ)
    session = now.date() if now.time() >= day_time(21) else now.date() - timedelta(days=1)
    while session.weekday() > 4:
        session -= timedelta(days=1)
    return session


def _four_hour(stamp: int) -> int:
    local = datetime.fromtimestamp(stamp, MARKET_TZ)
    return int(local.replace(hour=(local.hour // 4) * 4, minute=0, second=0, microsecond=0).timestamp())


class Marketstack:
    name = "marketstack"
    label = "Marketstack"
    execution_quotes = False
    matching_bars = False  # latest raw close / intraday price vs adjusted EOD prices and volume

    def __init__(self, http: Http, api_key: str, plan: str = "") -> None:
        self._http = http
        self._key = token(api_key)
        self.plan = plan.strip().lower() or "free"
        if self.plan not in PLANS:
            raise ValueError(wording.say("Marketstack 套餐请填写 Free、Basic、Professional 或 Business"))
        self._budget = RequestBudget(self.name, (LOCAL_MONTH_SECONDS, PLANS[self.plan]))
        self._pace = asyncio.Lock()
        self._quote_lock = asyncio.Lock()
        self._daily_lock = asyncio.Lock()
        self._resume = self._next = 0.0
        self._quotes: dict[str, tuple[float | date, dict[str, Any] | None]] = {}
        self._daily: dict[str, tuple[date, date, list[list[Any]]]] = {}

    @property
    def feeds(self) -> dict[str, str]:
        if self.plan == "free":
            stocks = wording.say("Marketstack（收盘后）")
        elif self.plan == "basic":
            stocks = wording.say("Marketstack（盘中参考价）")
        else:
            stocks = "Marketstack"
        return {"stocks": stocks, "options": wording.say("不提供")}

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        async with self._pace:
            now = time.monotonic()
            if now < self._resume:
                raise SourceError(self.name, wording.say("行情请求已达到套餐额度，请稍后再试"), 429)
            if now < self._next:
                await asyncio.sleep(self._next - now)
            self._next = time.monotonic() + 0.21  # stay under the documented five requests a second
        try:
            data = await read_json(
                self._http, self.name, BASE + path, self._budget, params=params | {"access_key": self._key}
            )
        except SourceError as error:
            if error.status == 429:
                self._resume = time.monotonic() + 60
            if error.status == 403:
                raise SourceError(
                    self.name, wording.say("Marketstack 拒绝读取，请核对套餐权限及 HTTPS；不会改用 HTTP"), 403
                ) from error
            raise
        payload = expect(data, dict, self.name)
        if payload.get("error"):
            err = expect(payload["error"], dict, self.name)
            if err.get("code") in ("rate_limit_reached", "usage_limit_reached", "too_many_requests"):
                self._resume = time.monotonic() + 60
                raise SourceError(self.name, wording.say("行情请求已达到套餐额度，请稍后再试"), 429)
            if err.get("code") in ("https_access_restricted", "function_access_restricted"):
                raise SourceError(
                    self.name, wording.say("Marketstack 拒绝读取，请核对套餐权限及 HTTPS；不会改用 HTTP"), 403
                )
            raise SourceError(self.name, wording.say(BAD_DATA))
        return payload

    async def _series(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        offset = 0
        found: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            response = await self._get(path, params | {"offset": offset, "limit": PAGE_SIZE})
            rows = records(response.get("data"), self.name)
            found.extend(rows)
            meta = expect(response.get("pagination"), dict, self.name)
            total = finite(meta.get("total"))
            returned = finite(meta.get("offset"))
            if total is None or total < 0 or not total.is_integer() or returned != offset:
                raise SourceError(self.name, wording.say(BAD_DATA))
            offset += len(rows)
            if offset >= total:
                return found
            if not rows:
                raise SourceError(self.name, wording.say(BAD_DATA))
        raise SourceError(self.name, wording.say("Marketstack 历史行情分页达到上限"))

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def _quote(self, symbol: str) -> dict[str, Any] | None:
        free, basic = self.plan == "free", self.plan == "basic"
        # Paid polling also honors the feed cadence; normal app quote loops can run more often.
        window = _eod_key() if free else time.monotonic() // (900 if basic else 300)
        saved = self._quotes.get(symbol)
        if saved is not None and saved[0] == window:
            return saved[1]
        if free:
            path, params = "/eod/latest", {"symbols": symbol}
        elif basic:
            path, params = "/intraday/latest", {"symbols": symbol.replace(".", "-"), "interval": "15min"}
        else:
            path, params = "/stockprice", {"ticker": symbol}
        rows = records((await self._get(path, params)).get("data"), self.name)
        found = None
        for row in rows:
            if not _matches(row, symbol):
                continue
            if free:
                price, stamp = positive(row.get("close")), moment(row.get("date"))
                day = (
                    stamp.date() if stamp else None
                )  # YYYY-MM-DD session date, even if encoded at midnight UTC
                at = datetime.combine(day, day_time.min, MARKET_TZ) if day else None
                history = self._daily.get(symbol)
                older = [bar[4] for bar in history[2] if day and bar[0] < day.isoformat()] if history else []
                prev, volume = older[-1] if older else None, finite(row.get("volume"))
            elif basic:
                price = (
                    positive(row.get("last"))
                    or positive(row.get("marketstack_last"))
                    or positive(row.get("close"))
                )
                at, prev, volume = moment(row.get("date")), None, None
            else:
                price = positive(row.get("price"))
                raw = row.get("trade_last")
                # A naive last trade time has no advertised timezone for this endpoint.
                try:
                    at = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else None
                except ValueError:
                    at = None
                at = at if at and at.tzinfo is not None else None
                prev, volume = None, None
            if price is None:
                continue
            quote_row = {
                "price": price,
                "prev_close": prev,
                "change_pct": pct_change(price, prev),
                "as_of": iso(at) if at else None,
                "day_volume": volume,
            }
            if found is None or (quote_row["as_of"] or "") > (found["as_of"] or ""):
                found = quote_row
        while len(self._quotes) >= MAX_CACHE:
            self._quotes.pop(next(iter(self._quotes)))
        self._quotes[symbol] = window, found
        return found

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        async with self._quote_lock:
            found = await symbol_reads(symbols, self._quote, None)
        return {symbol: row for symbol, row in found.items() if row}

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def _daily_bars(self, symbol: str, start: date) -> list[list[Any]]:
        end = _eod_key()
        if reach := PLAN_HISTORY.get(self.plan):
            start = max(start, end - timedelta(days=reach - 1))
        if start > end:
            return []
        async with self._daily_lock:
            saved = self._daily.get(symbol)
            if saved is not None and saved[0] == end and saved[1] <= start:
                return [row for row in saved[2] if row[0] >= start.isoformat()]
            rows = await self._series(
                "/eod",
                {
                    "symbols": symbol,
                    "date_from": start.isoformat(),
                    "date_to": end.isoformat(),
                    "sort": "ASC",
                },
            )
            found = {}
            for row in rows:
                if not _matches(row, symbol):
                    continue
                stamp = moment(row.get("date"))
                values = ohlcv([row.get("adj_" + key) for key in CANDLE]) or ohlcv(
                    [row.get(key) for key in CANDLE]
                )
                if stamp is not None and values is not None:
                    day = stamp.date().isoformat()
                    found[day] = [day, *values]
            bars = [found[key] for key in sorted(found)]
            while len(self._daily) >= MAX_CACHE:
                self._daily.pop(next(iter(self._daily)))
            self._daily[symbol] = end, start, bars
        return bars

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval in ("1d", "1mo", "1w"):
            raw = await symbol_reads(symbols, lambda symbol: self._daily_bars(symbol, first_day(start)), [])
            if interval == "1mo":
                return {symbol: aggregate(rows, lambda key: key[:7] + "-01") for symbol, rows in raw.items()}
            if interval == "1w":
                return {
                    symbol: aggregate(
                        rows,
                        lambda key: (
                            date.fromisoformat(key) - timedelta(days=date.fromisoformat(key).weekday())
                        ).isoformat(),
                    )
                    for symbol, rows in raw.items()
                }
            return raw
        if (
            interval not in INTRADAY
            or self.plan == "free"
            or (self.plan == "basic" and interval in ("1m", "5m"))
        ):
            raise SourceError(self.name, wording.say("这个行情源不支持所选 K 线周期"))
        return await symbol_reads(symbols, lambda symbol: self._intraday(symbol, start, interval), [])

    async def _intraday(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        begin = first_moment(start)
        if interval == "4h":
            begin = datetime.fromtimestamp(_four_hour(int(begin.timestamp())), MARKET_TZ)
        rows = await self._series(
            "/intraday",
            {
                "symbols": symbol.replace(".", "-"),
                "interval": INTRADAY[interval],
                "after_hours": "true",
                "date_from": iso(begin),
                "date_to": iso(utcnow()),
                "sort": "ASC",
            },
        )
        found = {}
        for row in rows:
            if not _matches(row, symbol):
                continue
            at = moment(row.get("date"))
            values = ohlcv([row.get(key) for key in CANDLE])
            if at is not None and at >= begin and values is not None:
                key = int(at.timestamp())
                found[key] = [key, *values]
        bars = [found[key] for key in sorted(found)]
        return aggregate(bars, _four_hour) if interval == "4h" else bars
