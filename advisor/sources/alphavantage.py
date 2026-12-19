"""Alpha Vantage US late/end-of-day or licensed realtime stock data, options and articles.

Built from https://www.alphavantage.co/documentation/ and /support/ (2026-12-11).
By default free quotes are closing observations and compact daily history has
100 rows. A configured premium rate selects the realtime entitlement and full daily history.
Realtime option quotes are not exposed to the desk: the option response dates are shown
without a separately documented quote time. The sample bulk quote time is in US Eastern
market hours with no zone in the field; we interpret the naive value as New York time.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .. import wording
from ..util import MARKET_TZ, finite, html_to_text, iso, market_day, pct_change
from . import Http, SourceError, analysis_answer, analysis_contract
from .restmarket import (
    _BAD_INTERVAL,
    _BAD_REPLY,
    _QUOTA,
    RequestBudget,
    check_quote,
    expect,
    first_day,
    first_moment,
    is_limit,
    minute_limit,
    moment,
    mover,
    news_url,
    ohlcv,
    positive,
    read_response,
    records,
    response_json,
    symbol_reads,
    token,
)

FREE_SPACING = 1.1  # the free key also refuses a second request within one second
_pause = asyncio.sleep

URL = "https://www.alphavantage.co/query"
INTRADAY = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "60min"}
HISTORY = {
    "1d": ("TIME_SERIES_DAILY", "Time Series (Daily)"),
    "1mo": ("TIME_SERIES_MONTHLY", "Monthly Time Series"),
}
_FIELDS = ("1. open", "2. high", "3. low", "4. close", "5. volume")


def _eastern(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=MARKET_TZ)


def _calendar_rows(text: str) -> dict[str, list[str]]:
    """The market-wide EARNINGS_CALENDAR is CSV, including quoted company names."""
    listed: dict[str, set[str]] = {}
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        if not {"symbol", "reportDate"} <= set(reader.fieldnames or []):
            raise csv.Error
        for row in reader:
            symbol = row.get("symbol")
            if not symbol:
                continue
            try:
                day = date.fromisoformat(row.get("reportDate") or "")
            except ValueError:
                continue
            listed.setdefault(symbol, set()).add(day.isoformat())
    except csv.Error:
        raise SourceError("alphavantage", wording.say(_BAD_REPLY)) from None
    return {symbol: sorted(days) for symbol, days in listed.items()}


class AlphaVantage:
    name = "alphavantage"
    label = "Alpha Vantage"
    chain_windows = True
    execution_quotes = False

    def __init__(self, http: Http, api_key: str, premium_rpm: str = "") -> None:
        self._http = http
        self._key = token(api_key)
        self._rate = minute_limit(premium_rpm)
        self._budget = (
            RequestBudget(self.name, (60, self._rate))
            if self._rate
            else RequestBudget(self.name, (86400, 25))
        )
        self._closing_quotes: dict[str, tuple[float, dict[str, Any]]] = {}
        self._turn = asyncio.Lock()
        self._last_call = float("-inf")
        self._calendar_lock = asyncio.Lock()
        self._calendar: dict[str, list[str]] = {}
        self._checked = float("-inf")
        if self._rate is not None and self._rate >= 600:
            self.option_chain = self._option_chain
            self.analysis_chain = self._analysis_chain

    @property
    def feeds(self) -> dict[str, str]:
        stocks = "Alpha Vantage" if self._rate else wording.say("Alpha Vantage 收盘行情")
        options = "Alpha Vantage" if self._rate and self._rate >= 600 else wording.say("不提供")
        return {"stocks": stocks, "options": options}

    async def _get(self, function: str, **params: Any) -> dict[str, Any]:
        async with self._turn:
            if not self._rate and (wait := self._last_call + FREE_SPACING - time.monotonic()) > 0:
                await _pause(wait)
            try:
                response = await read_response(
                    self._http,
                    self.name,
                    URL,
                    self._budget,
                    params={"function": function, "apikey": self._key, **params},
                )
            finally:
                self._last_call = time.monotonic()
        if function == "EARNINGS_CALENDAR":
            # Rate limits and entitlement denials can be returned as HTTP 200 JSON.
            text = response.text.lstrip("\ufeff \r\n\t")
            if not text.startswith("{"):
                return _calendar_rows(text)
        data = expect(response_json(response, self.name), dict, self.name)
        info = str(data.get("Note") or data.get("Information") or data.get("Error Message") or "")
        if "artificial" in str(data.get("message", "")).lower():
            raise SourceError(self.name, wording.say("演示密钥只返回样例数据，请填自己的 API 密钥"), 401)
        if not info and function == "EARNINGS_CALENDAR":
            raise SourceError(self.name, wording.say(_BAD_REPLY))
        if not info:
            return data
        if is_limit(info) or data.get("Note"):
            raise SourceError(self.name, wording.say(_QUOTA), 429)
        if "premium" in info.lower():
            raise SourceError(self.name, wording.say("套餐没有开通这项 Alpha Vantage 数据"), 403)
        if "api key" in info.lower() or "apikey" in info.lower():
            raise SourceError(self.name, wording.say("Alpha Vantage 不认这个 API 密钥"), 401)
        raise SourceError(self.name, wording.say("Alpha Vantage 拒绝了这项查询"), 400)

    async def transcript(self, symbol: str, quarter: str) -> list[dict[str, str]]:
        """An identified fiscal quarter, preserving the original sequence and speakers.

        A matching envelope alone does not establish a complete Q&A. The evidence reader checks
        the opening, the transition into questions and the closing before using absence as evidence.
        """
        data = await self._get("EARNINGS_CALL_TRANSCRIPT", symbol=symbol, quarter=quarter)
        if not data or data.get("transcript") == []:
            return []
        rows = data.get("transcript")
        if (
            data.get("symbol") != symbol
            or data.get("quarter") != quarter
            or not isinstance(rows, list)
            or not all(
                isinstance(r, dict)
                and isinstance(r.get("content"), str)
                and r["content"].strip()
                and isinstance(r.get("speaker"), str)
                for r in rows
            )
        ):
            raise SourceError(self.name, wording.say(_BAD_REPLY))
        return [{k: str(r.get(k) or "") for k in ("speaker", "title", "content")} for r in rows]

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        if not symbols or start > end:
            return {}
        async with self._calendar_lock:
            # One request covers the watchlist and the whole six-month research window.
            if time.monotonic() - self._checked >= 12 * 3600:
                self._calendar = await self._get("EARNINGS_CALENDAR", horizon="12month")
                self._checked = time.monotonic()
            return {
                symbol: [
                    {"date": day, "session": None, "reported": False}
                    for day in self._calendar.get(symbol, [])
                    if start.isoformat() <= day <= end.isoformat()
                ]
                for symbol in symbols
            }

    @property
    def movers_basis(self) -> str:
        return wording.say("盘中实时榜") if self._rate else wording.say("收盘后更新")

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        data = await self._get("TOP_GAINERS_LOSERS", **({"entitlement": "realtime"} if self._rate else {}))
        at = _eastern(str(data.get("last_updated", "")).removesuffix(" US/Eastern"))
        result: dict[str, list[dict[str, Any]]] = {}
        for key, field in (
            ("gainers", "top_gainers"),
            ("losers", "top_losers"),
            ("most_active", "most_actively_traded"),
        ):
            ranked = []
            for row in records(data.get(field), self.name):
                item = mover(
                    row.get("ticker"),
                    row.get("price"),
                    row.get("change_percentage"),
                    activity=row.get("volume") if key == "most_active" else None,
                )
                if item is None:
                    continue
                if at:
                    item["as_of"] = iso(at)
                if key == "most_active":
                    item.update(volume=finite(row.get("volume")), trade_count=None)
                ranked.append(item)
            result[key] = ranked[:top]
        return result

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def _closing_quote(self, symbol: str) -> dict[str, Any]:
        now = time.monotonic()
        cached = self._closing_quotes.get(symbol)
        if cached and now - cached[0] < 3600:
            return cached[1]
        data = await self._get("GLOBAL_QUOTE", symbol=symbol)
        row = expect(data.get("Global Quote"), dict, self.name)
        price, prior = positive(row.get("05. price")), positive(row.get("08. previous close"))
        if price is None or row.get("01. symbol") != symbol:
            return {}
        # Preserve the vendor date separately. A missing intraday timestamp must not make it look
        # like the provider saw a trade at the usual close, especially on half-days.
        quote = {
            "price": price,
            "prev_close": prior,
            "change_pct": pct_change(price, prior),
            "day_volume": finite(row.get("06. volume")),
            "as_of": None,
            "trading_day": row.get("07. latest trading day"),
        }
        self._closing_quotes[symbol] = (now, quote)
        return quote

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        if not self._rate:
            found = await symbol_reads(symbols, self._closing_quote, {})
            return {symbol: row for symbol, row in found.items() if row}
        found = {}
        symbols = list(dict.fromkeys(symbols))
        for offset in range(0, len(symbols), 100):
            batch = symbols[offset : offset + 100]
            answer = await self._get("REALTIME_BULK_QUOTES", symbol=",".join(batch))
            for row in records(answer.get("data"), self.name):
                symbol, at = row.get("symbol"), _eastern(row.get("timestamp"))
                price, prior = positive(row.get("close")), positive(row.get("previous_close"))
                # Keep this comparison in regular hours. The extended-hours field is a separate
                # price without a separately documented timestamp in the bulk schema.
                if symbol in batch and price is not None:
                    found[symbol] = {
                        "price": price,
                        "prev_close": prior,
                        "change_pct": pct_change(price, prior),
                        "day_volume": finite(row.get("volume")),
                        "as_of": iso(at) if at else None,
                    }
        return found

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        async def read(symbol: str) -> list[list[Any]]:
            if interval in HISTORY:
                function, key = HISTORY[interval]
                params = {"outputsize": "full" if self._rate else "compact"} if interval == "1d" else {}
                answer = await self._get(function, symbol=symbol, **params)
                # Monthly points represent month-end, as returned by the vendor.
                return [
                    [day, *bar]
                    for day, row in sorted(expect(answer.get(key), dict, self.name).items())
                    if day >= first_day(start).isoformat()
                    and isinstance(row, dict)
                    and (bar := ohlcv([row.get(field) for field in _FIELDS])) is not None
                ]
            vendor = INTRADAY.get(interval)
            if not vendor or not self._rate:
                raise SourceError(self.name, wording.say(_BAD_INTERVAL))
            answer = await self._get(
                "TIME_SERIES_INTRADAY",
                symbol=symbol,
                interval=vendor,
                outputsize="full",
                adjusted="false",
                extended_hours="true",
                entitlement="realtime",
            )
            rows = []
            for key, row in sorted(expect(answer.get(f"Time Series ({vendor})"), dict, self.name).items()):
                at = _eastern(key)
                if isinstance(row, dict) and at and at >= first_moment(start):
                    if (bar := ohlcv([row.get(field) for field in _FIELDS])) is not None:
                        rows.append([int(at.timestamp()), *bar])
            return rows

        return await symbol_reads(symbols, read, [])

    async def _analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        data = await self._get("REALTIME_OPTIONS", symbol=symbol, require_greeks="true")
        rows = expect(data.get("data"), list, self.name)
        listed = []
        unreadable = False
        today = market_day()
        for row in rows:
            if not isinstance(row, dict):
                unreadable = True
                continue
            contract, kind = row.get("contractID"), row.get("type")
            strike, expiry = positive(row.get("strike")), moment(row.get("expiration"))
            if not contract or kind not in ("call", "put") or strike is None or expiry is None:
                unreadable = True
                continue
            if expiry.date() < today:
                continue
            listed.append(
                analysis_contract(
                    {
                        "symbol": str(contract),
                        "kind": kind,
                        "strike": strike,
                        "expiry": expiry.date().isoformat(),
                        "bid": positive(row.get("bid")),
                        "ask": positive(row.get("ask")),
                        "last": positive(row.get("last")),
                        "iv": positive(row.get("implied_volatility")),
                        "delta": finite(row.get("delta")),
                        "gamma": finite(row.get("gamma")),
                        "volume": finite(row.get("volume")),
                        "open_interest": finite(row.get("open_interest")),
                    },
                    theta=finite(row.get("theta")),
                    vega=finite(row.get("vega")),
                    rho=finite(row.get("rho")),
                    bid_size=finite(row.get("bid_size")),
                    ask_size=finite(row.get("ask_size")),
                    feed=self.name,
                )
            )
        return analysis_answer(
            listed, complete=not unreadable, issues=["unreadable_contracts"] if unreadable else []
        )

    async def _option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        earliest, latest = (bound.isoformat() for bound in (expiries or (today, today + timedelta(days=60))))
        low, high = strikes or (spot * 0.75, spot * 1.25)
        return [
            contract
            for contract in (await self._analysis_chain(symbol, spot))["contracts"]
            if earliest <= contract["expiry"] <= latest and low <= contract["strike"] <= high
        ]

    async def news(self, symbols: list[str], since: datetime, max_pages: int) -> list[dict[str, Any]]:
        if not symbols or max_pages < 1:
            return []
        if not self._rate:  # a free key's request would only spend its daily quota on a refusal
            raise SourceError(self.name, wording.say("Alpha Vantage 的新闻需要付费套餐"), 403)
        names = set(symbols)

        async def read(symbol: str) -> list[dict[str, Any]]:
            # Alpha Vantage treats comma-separated ticker filters as AND. Read each separately,
            # then merge; there is no page cursor, but the endpoint has a configurable limit.
            rows = await self._get(
                "NEWS_SENTIMENT",
                tickers=symbol,
                time_from=since.astimezone(UTC).strftime("%Y%m%dT%H%M"),
                sort="LATEST",
                limit=min(1000, 50 * max_pages),
            )
            return records(rows.get("feed"), self.name)

        found = {}
        for rows in (await symbol_reads(symbols, read, [])).values():
            for row in rows:
                url = news_url(row.get("url"))
                try:
                    at = datetime.strptime(row["time_published"], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
                except (KeyError, TypeError, ValueError):
                    continue
                tags = row.get("ticker_sentiment")
                matched = (
                    {str(tag.get("ticker")) for tag in tags if isinstance(tag, dict)} & names
                    if isinstance(tags, list)
                    else set()
                )
                if not url or not row.get("title") or at < since or not matched:
                    continue
                uid = "alphavantage:" + hashlib.sha256(url.encode()).hexdigest()
                article = found.setdefault(
                    uid,
                    {
                        "uid": uid,
                        "source": self.name,
                        "publisher": str(row.get("source") or self.label),
                        "title": html_to_text(str(row["title"]), 500),
                        "summary": html_to_text(str(row.get("summary") or ""), 1500),
                        "content": "",
                        "url": url,
                        "published_at": iso(at),
                        "symbols": [],
                    },
                )
                article["symbols"] = sorted(set(article["symbols"]) | matched)
        return sorted(found.values(), key=lambda item: item["published_at"], reverse=True)
