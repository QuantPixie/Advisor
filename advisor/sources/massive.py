"""Massive (formerly Polygon.io) stock bars, snapshots, options and ticker news.

Based on https://massive.com/docs/rest (2026-12-11); a free Basic key was checked that day.
The Stocks API records a regular day's bar at 21:00 ET on the previous evening from
2026-12-07. Starter snapshots can omit the last trade, and the minute bar records its
start rather than the last trade's time. The exact stock plan is supplied in Settings;
option field coverage and delay depend on the separate Options entitlement.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

from .. import wording
from ..util import MARKET_TZ, finite, html_to_text, iso, parse_iso, pct_change, utcnow
from . import Http, SourceError, analysis_answer, analysis_contract
from .header_rest import HeaderRest, moment
from .market_rest import add_article, article
from .restmarket import mover

BASE = "https://api.massive.com"
STOCK_SNAPSHOT = "/v2/snapshot/locale/us/markets/stocks/tickers"
BARS = {
    "1m": (1, "minute"),
    "5m": (5, "minute"),
    "15m": (15, "minute"),
    "30m": (30, "minute"),
    "1h": (1, "hour"),
    "4h": (4, "hour"),
    "1d": (1, "day"),
    "1w": (1, "week"),
    "1mo": (1, "month"),
}
CALENDAR_INTERVALS = {"1d", "1w", "1mo"}
PLAN_YEARS = {"basic": 2, "starter": 5, "developer": 10}
CANDLE_KEYS = ("o", "h", "l", "c", "v")
MAX_BAR_PAGES = 12
PLAN_HINT = "Massive 的股票快照需要 Starter 或更高套餐；免费 Basic 密钥请在设置里把套餐选为 Basic"
MAX_OPTION_PAGES = 60
MAX_NEWS_PAGES = 10


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _positive(value: Any) -> float | None:
    result = finite(value)
    return result if result is not None and result > 0 else None


def _trade_date(at: datetime) -> date:
    local = at.astimezone(MARKET_TZ)
    if local.hour >= 21 and local.date() >= date(2026, 12, 6):
        return local.date() + timedelta(days=1)
    return local.date()


def _bar(row: dict[str, Any], interval: str) -> list[Any] | None:
    at = moment(row.get("t"), 1_000)
    numbers = [finite(row.get(key)) for key in CANDLE_KEYS]
    if at is None or any(value is None for value in numbers):
        return None
    day = _trade_date(at)
    key = (
        (day.replace(day=1) if interval == "1mo" else day).isoformat()
        if interval in CALENDAR_INTERVALS
        else int(at.timestamp())
    )
    return [key, *numbers]


def _snapshot(row: dict[str, Any]) -> dict[str, Any] | None:
    prev, trade, latest, day, book = (
        _obj(row.get(key)) for key in ("prevDay", "lastTrade", "min", "day", "lastQuote")
    )
    price, at = _positive(trade.get("p")), moment(trade.get("t"), 1_000_000_000)
    if price is None:
        price, at = _positive(latest.get("c")), moment(latest.get("t"), 1_000)
    if price is None:
        price, at = _positive(day.get("c")), moment(day.get("t"), 1_000)
    if price is None:
        return None  # a snapshot just reset may have only prevDay, which is not a current quote
    base = _positive(prev.get("c"))
    volume = finite(latest.get("av"))
    book_at = moment(book.get("t"), 1_000_000_000)
    return {
        "price": price,
        "prev_close": base,
        "change_pct": pct_change(price, base),
        "as_of": iso(at) if at else None,
        "day_volume": volume if volume is not None else finite(day.get("v")),
        "bid": _positive(book.get("p")),
        "ask": _positive(book.get("P")),
        "quote_at": iso(book_at) if book_at else None,
    }


def _option(row: dict[str, Any]) -> dict[str, Any] | None:
    terms, book, trade, numbers, day = (
        _obj(row.get(key)) for key in ("details", "last_quote", "last_trade", "greeks", "day")
    )
    strike, kind, symbol = (
        _positive(terms.get("strike_price")),
        terms.get("contract_type"),
        terms.get("ticker"),
    )
    if (
        strike is None
        or kind not in ("call", "put")
        or not isinstance(symbol, str)
        or not symbol.startswith("O:")
    ):
        return None
    try:
        expiry = date.fromisoformat(terms.get("expiration_date", "")).isoformat()
    except (TypeError, ValueError):
        return None
    quote_at = moment(book.get("last_updated"), 1_000_000_000)
    trade_at = moment(trade.get("sip_timestamp"), 1_000_000_000)
    timeframe = book.get("timeframe") or trade.get("timeframe")
    feed = f"Massive ({timeframe})" if timeframe in ("REAL-TIME", "DELAYED") else "Massive"
    return analysis_contract(
        {
            "symbol": symbol.removeprefix("O:"),
            "kind": kind,
            "strike": strike,
            "expiry": expiry,
            "bid": _positive(book.get("bid")),
            "ask": _positive(book.get("ask")),
            "last": _positive(trade.get("price")),
            "iv": _positive(row.get("implied_volatility")),
            "delta": finite(numbers.get("delta")),
            "gamma": finite(numbers.get("gamma")),
            "volume": finite(day.get("volume")),
            "open_interest": finite(row.get("open_interest")),
        },
        theta=finite(numbers.get("theta")),
        vega=finite(numbers.get("vega")),
        quote_at=iso(quote_at) if quote_at else None,
        trade_at=iso(trade_at) if trade_at else None,
        bid_size=finite(book.get("bid_size")),
        ask_size=finite(book.get("ask_size")),
        feed=feed,
    )


class Massive:
    name = "massive"
    label = "Massive"
    chain_windows = True
    execution_quotes = False

    def __init__(self, http: Http, api_key: str, stock_plan: str = "") -> None:
        if not api_key or not api_key.isascii() or any(c.isspace() or not c.isprintable() for c in api_key):
            raise ValueError(wording.say("API 密钥不能包含空格或换行"))
        self.stock_plan = stock_plan.strip().lower() or "starter"
        if self.stock_plan not in ("basic", "starter", "developer", "advanced"):
            raise ValueError(wording.say("Massive 套餐请填写 Basic、Starter、Developer 或 Advanced"))
        self._rest = HeaderRest(
            http,
            self.name,
            BASE,
            {"Authorization": f"Bearer {api_key}"},
            5 if self.stock_plan == "basic" else 0,
        )
        self._eod: dict[date, dict[str, dict[str, Any]]] = {}
        self._eod_lock = asyncio.Lock()

    @property
    def delayed(self) -> bool:
        return self.stock_plan in ("starter", "developer")

    @property
    def feeds(self) -> dict[str, str]:
        if self.stock_plan == "basic":
            stocks = wording.say("Massive（收盘后）")
        elif self.delayed:
            stocks = wording.say("{feed} (延迟15分钟)", feed=self.label)
        else:
            stocks = self.label
        return {"stocks": stocks, "options": wording.say("Massive（视期权套餐而定）")}

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        answer = await self._rest.json(path, params)
        if not isinstance(answer, dict):
            raise SourceError(self.name, "invalid response")
        status = answer.get("status")
        if status not in (None, "OK", "DELAYED"):
            raise SourceError(
                self.name, "API rejected this request", 403 if status == "NOT_AUTHORIZED" else None
            )
        return answer

    def _rows(self, answer: dict[str, Any], key: str) -> list[Any]:
        rows = answer.get(key, [])
        if not isinstance(rows, list):
            raise SourceError(self.name, "invalid response rows")
        return rows

    async def _pages(self, path: str, params: dict[str, Any], limit: int) -> AsyncIterator[dict[str, Any]]:
        seen: set[str] = set()
        for _ in range(limit):
            page = await self._get(path, params)
            yield page
            address = page.get("next_url")
            if not address:
                return
            if not isinstance(address, str):
                raise SourceError(self.name, "invalid pagination URL")
            try:
                next_page = urlsplit(address)
                trusted = next_page.netloc in ("api.massive.com", "api.polygon.io")
            except ValueError as error:
                raise SourceError(self.name, "invalid pagination URL") from error
            if (
                next_page.scheme != "https"
                or not trusted
                or next_page.path != path
                or next_page.fragment
                or address in seen
            ):
                raise SourceError(self.name, "invalid pagination URL")
            seen.add(address)
            params = {key: value for key, value in parse_qsl(next_page.query) if key.lower() != "apikey"}
            if not params.get("cursor"):
                raise SourceError(self.name, "missing pagination cursor")

    async def check(self) -> None:
        if not await self.quotes(["SPY"]):
            raise SourceError(self.name, "no SPY quote yet")

    @staticmethod
    def _eod_cutoff() -> date:
        local = utcnow().astimezone(MARKET_TZ)
        return local.date() if local.time() >= time(20, 15) else local.date() - timedelta(days=1)

    async def _close_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Two published daily summaries cover all requested stocks, within the Basic plan quota."""
        end = self._eod_cutoff()
        sessions = []
        async with self._eod_lock:
            self._eod = {day: rows for day, rows in self._eod.items() if day >= end - timedelta(days=10)}
            for ago in range(10):
                day = end - timedelta(days=ago)
                if day.weekday() >= 5:
                    continue
                rows = self._eod.get(day)
                if rows is None:
                    answer = await self._get(
                        f"/v2/aggs/grouped/locale/us/market/stocks/{day}", {"adjusted": "true"}
                    )
                    rows = {
                        row["T"]: row
                        for row in self._rows(answer, "results")
                        if isinstance(row, dict) and isinstance(row.get("T"), str)
                    }
                    if rows or day < end:
                        self._eod[day] = rows  # a late publication may leave the newest day empty
                if rows:
                    sessions.append(rows)
                    if len(sessions) == 2:
                        break
        quotes = {}
        for symbol in symbols:
            row = sessions[0].get(symbol, {}) if sessions else {}
            prior = sessions[1].get(symbol, {}) if len(sessions) > 1 else {}
            close, prev = _positive(row.get("c")), _positive(prior.get("c"))
            at = moment(row.get("t"), 1_000)
            if close is not None:
                quotes[symbol] = {
                    "price": close,
                    "prev_close": prev,
                    "change_pct": pct_change(close, prev),
                    "as_of": iso(at) if at else None,
                    "day_volume": finite(row.get("v")),
                }
        return quotes

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        if self.stock_plan == "basic":
            return await self._close_quotes(symbols) if symbols else {}
        requested = list(dict.fromkeys(symbols))
        found = {}
        for offset in range(0, len(requested), 100):
            chunk = requested[offset : offset + 100]
            try:
                page = await self._get(STOCK_SNAPSHOT, {"tickers": ",".join(chunk), "include_otc": "true"})
            except SourceError as error:
                if error.status != 403:
                    raise
                raise SourceError(self.name, wording.say(PLAN_HINT), 403) from error
            for row in self._rows(page, "tickers"):
                if isinstance(row, dict) and row.get("ticker") in chunk and (result := _snapshot(row)):
                    found[row["ticker"]] = result
        return found

    @property
    def movers_basis(self) -> str:
        return self.feeds["stocks"]

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        """Snapshot rankings exclude OTC stocks. No volume ranking is supplied.
        https://massive.com/docs/rest/stocks/snapshots/top-market-movers
        """
        if self.stock_plan == "basic":
            raise SourceError(self.name, wording.say(PLAN_HINT), 403)
        result = {}
        for direction in ("gainers", "losers"):
            page = await self._get(
                f"/v2/snapshot/locale/us/markets/stocks/{direction}", {"include_otc": "false"}
            )
            items = []
            for row in self._rows(page, "tickers"):
                if not isinstance(row, dict) or not (snapshot := _snapshot(row)):
                    continue
                if item := mover(row.get("ticker"), snapshot["price"], row.get("todaysChangePerc")):
                    items.append(item)
            result[direction] = items[:top]
        return result

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in BARS:
            raise SourceError(self.name, f"unsupported bar interval {interval}")
        end = self._eod_cutoff() if self.stock_plan == "basic" else _trade_date(utcnow())
        years = PLAN_YEARS.get(self.stock_plan)
        if years:
            # Use a whole-day boundary strictly inside the marketed history window.
            try:
                floor = end.replace(year=end.year - years)
            except ValueError:
                floor = end.replace(year=end.year - years, day=28)
            floor += timedelta(days=1)
            if isinstance(start, datetime):
                start = max(start, datetime.combine(floor, time.min, MARKET_TZ))
            else:
                start = max(start, floor)
        return {symbol: await self._bars(symbol, start, end, interval) for symbol in dict.fromkeys(symbols)}

    async def _bars(self, symbol: str, start: date | datetime, end: date, interval: str) -> list[list[Any]]:
        multiplier, span = BARS[interval]
        first = _trade_date(start) if isinstance(start, datetime) else start
        if first > end:
            return []
        begin = first.isoformat()
        if isinstance(start, datetime) and interval not in CALENDAR_INTERVALS:
            begin = str(int(start.timestamp() * 1_000))
        path = f"/v2/aggs/ticker/{quote(symbol, safe='')}/range/{multiplier}/{span}/{begin}/{end}"
        found = {}
        async for page in self._pages(
            path, {"adjusted": "true", "sort": "asc", "limit": 50_000}, MAX_BAR_PAGES
        ):
            for row in self._rows(page, "results"):
                if isinstance(row, dict) and (rec := _bar(row, interval)) is not None:
                    found[rec[0]] = rec
            if not page.get("next_url"):
                return [found[stamp] for stamp in sorted(found)]
        raise SourceError(self.name, "bar history page limit reached")

    async def _options(self, symbol: str, filters: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, dict[str, Any]] = {}
        issues = []
        complete = False
        try:
            async for page in self._pages(
                f"/v3/snapshot/options/{quote(symbol, safe='')}", filters | {"limit": 250}, MAX_OPTION_PAGES
            ):
                for row in self._rows(page, "results"):
                    parsed = _option(row) if isinstance(row, dict) else None
                    if parsed is None:
                        if "unreadable_contracts" not in issues:
                            issues.append("unreadable_contracts")
                        continue
                    found[parsed["symbol"]] = parsed
                if not page.get("next_url"):
                    complete = True
            if not complete:
                issues.append("snapshot_page_limit")
        except SourceError as error:
            if not found:
                raise
            issues.append("snapshot_refused" if error.refused else "snapshot_failed")
        return analysis_answer(
            found.values(), complete=complete and "unreadable_contracts" not in issues, issues=issues
        )

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = _trade_date(utcnow())
        first, last = expiries or (today, today + timedelta(days=60))
        low, high = strikes or (spot * 0.75, spot * 1.25)
        answer = await self._options(
            symbol,
            {
                "expiration_date.gte": first.isoformat(),
                "expiration_date.lte": last.isoformat(),
                "strike_price.gte": low,
                "strike_price.lte": high,
            },
        )
        if not answer["complete"]:
            raise SourceError(self.name, "option chain window incomplete")
        return answer["contracts"]

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        return await self._options(symbol, {"expiration_date.gte": _trade_date(utcnow()).isoformat()})

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 1) -> list[dict[str, Any]]:
        wanted = set(symbols)
        if not wanted or max_pages < 1:
            return []
        found = {}
        # On Basic the quota is shared with bars. The bulk endpoint can return up to 1,000
        # recent stories in one call; filter their ticker tags here for multi-symbol reads.
        bulk = self.stock_plan == "basic" and len(wanted) > 1
        queries = ({},) if bulk else tuple({"ticker": symbol} for symbol in dict.fromkeys(symbols))
        for query in queries:
            params = {
                **query,
                "published_utc.gte": iso(since),
                "order": "desc",
                "sort": "published_utc",
                "limit": 1_000 if bulk else 100,
            }
            pages = 1 if bulk else min(max_pages, MAX_NEWS_PAGES)
            async for page in self._pages("/v2/reference/news", params, pages):
                for raw in self._rows(page, "results"):
                    row = _obj(raw)
                    uid, title, stamp = (row.get(key) for key in ("id", "title", "published_utc"))
                    if not all(isinstance(value, str) and value.strip() for value in (uid, title, stamp)):
                        continue
                    try:
                        at = parse_iso(stamp)
                    except (ValueError, OverflowError):
                        continue
                    tags = row.get("tickers")
                    tagged = (
                        {tag for tag in tags if isinstance(tag, str) and tag in wanted}
                        if isinstance(tags, list)
                        else set()
                    )
                    if not tagged or at < since:
                        continue
                    summary = row.get("description")
                    entry = article(
                        self.name,
                        row.get("article_url"),
                        title,
                        html_to_text(summary, 600) if isinstance(summary, str) else "",
                        at,
                        since,
                        sorted(tagged),
                        _obj(row.get("publisher")).get("name"),
                    )
                    if entry is not None:
                        add_article(found, entry | {"uid": f"massive:{uid}"})
        return sorted(found.values(), key=lambda row: row["published_at"], reverse=True)
