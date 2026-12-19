"""EODHD US market data, from the core and US Stock Options Marketplace docs read 2026-12-11.

Stock snapshots are delayed 15–20 minutes. US intraday history may not be finalized until
2–3 hours after the after-hours session. Option chains are end-of-day research snapshots
and require a separate Marketplace entitlement. The options docs show bid/ask dates without
a zone and trade dates without a time, so those values do not become exact quote timestamps.
Stock snapshots, daily bars and news were checked with a key. The WebSocket read
used the public demo. Intraday history, options and the calendar used fixtures.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any, ClassVar
from urllib.parse import quote

from .. import wording
from ..util import MARKET_TZ, finite, market_day, utcnow
from . import Http, SourceError, analysis_answer, analysis_contract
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

API = "https://eodhd.com/api"
OPTIONS = "mp/unicornbay/options/contracts"
QUOTE_BATCH = 15
NEWS_PAGE = 50
CHAIN_PAGE, CHAIN_OFFSET_MAX = 1000, 10000
NATIVE = {"1m": "1m", "5m": "5m", "15m": "5m", "30m": "5m", "1h": "1h", "4h": "1h"}
WINDOWS = {"1m": 120, "5m": 600, "1h": 7200}
FOLDED = {"15m": 15, "30m": 30, "4h": 240}
OPTION_FEED = "EODHD US Stock Options (EOD)"


def _underlying(symbol: str) -> str:
    return symbol.replace(".", "-")


def _code(symbol: str) -> str:
    return _underlying(symbol) + ".US"


def _bucket(at: int, interval: int) -> int:
    local = datetime.fromtimestamp(at, MARKET_TZ)
    # Anchor at the regular open, e.g. 09:30 and 13:30 on a 4-hour chart. The vendor's native
    # 1-hour example also starts at 09:30 New York. Do not span trading dates.
    anchor = local.replace(hour=9, minute=30, second=0, microsecond=0)
    seconds = (local - anchor).total_seconds()
    return int((anchor + timedelta(minutes=seconds // (interval * 60) * interval)).timestamp())


class EODHD:
    name = "eodhd"
    label = "EODHD"
    feeds: ClassVar[dict[str, str]] = {"stocks": "EODHD (15–20 min delay)", "options": OPTION_FEED}
    execution_quotes = False
    chain_windows = True

    def __init__(self, http: Http, token: str) -> None:
        self._rest = MarketRest(http, self.name, 800)  # below 1,000 requests/min
        self._token = token

    async def _get(self, endpoint: str, **params: Any) -> Any:
        marketplace = endpoint == OPTIONS
        group = "options" if marketplace else "core"
        response = await self._rest.read(
            f"{API}/{endpoint}", params | {"api_token": self._token, "fmt": "json"}, group=group
        )
        if response.status_code == 429:
            raise self._rest.limited(response)
        if response.status_code == 402 and "api rate limit exceeded" in response.text.lower():
            now = utcnow()
            tomorrow = datetime.combine(now.date() + timedelta(days=1), time.min, UTC)
            # Core quota resets at midnight UTC. The Marketplace uses a separate rolling quota.
            wait = 3600 if marketplace else (tomorrow - now).total_seconds()
            raise self._rest.limited(response, group=group, wait=wait)
        return self._rest.json(response)

    def _rows(self, body: Any) -> list[dict[str, Any]]:
        if not isinstance(body, list):
            raise SourceError(self.name, wording.say("无法识别 EODHD 的列表答复"))
        return [row for row in body if isinstance(row, dict)]

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        """The announcement is report_date. The separate date is the fiscal period end.
        https://eodhd.com/financial-apis/calendar-upcoming-earnings-ipos-and-splits
        """
        if not symbols or start > end:
            return {}
        wanted = {_code(symbol): symbol for symbol in symbols}
        response = await self._get(
            "calendar/earnings",
            symbols=",".join(wanted),
            **{"from": start.isoformat(), "to": end.isoformat()},
        )
        rows = self._rows(response.get("earnings") if isinstance(response, dict) else None)
        found: dict[str, dict[str, dict[str, Any]]] = {symbol: {} for symbol in wanted.values()}
        sessions = {"BeforeMarket": "before_open", "AfterMarket": "after_close"}
        for row in rows:
            symbol = wanted.get(str(row.get("code")))
            try:
                day = date.fromisoformat(str(row.get("report_date")))
            except ValueError:
                continue
            if symbol and start <= day <= end:
                found[symbol][day.isoformat()] = {
                    "date": day.isoformat(),
                    "session": sessions.get(str(row.get("before_after_market"))),
                    "reported": finite(row.get("actual")) is not None,
                }
        return {symbol: [dates[day] for day in sorted(dates)] for symbol, dates in found.items()}

    async def check(self) -> None:
        if not await self.quotes(["AAPL"]):
            raise SourceError(self.name, wording.say("EODHD 没有返回 AAPL 的报价"))

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        asked = {_code(symbol): symbol for symbol in symbols}
        codes = list(asked)
        found, denied = {}, None
        for start in range(0, len(codes), QUOTE_BATCH):
            first, *others = codes[start : start + QUOTE_BATCH]
            additional = {"s": ",".join(others)} if others else {}
            try:
                body = await self._get(f"real-time/{quote(first, safe='')}", **additional)
            except SourceError as error:
                if error.status not in (403, 404):
                    raise
                denied = error
                continue
            for row in [body] if isinstance(body, dict) else self._rows(body):
                code = row.get("code")
                price, stamp = positive(row.get("close")), timestamp(row.get("timestamp"))
                if isinstance(code, str) and code in asked and price is not None and stamp is not None:
                    found[asked[code]] = quote_row(
                        price, positive(row.get("previousClose")), row.get("volume"), stamp
                    )
        if not found and denied:
            raise denied
        return found

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in NATIVE and interval not in ("1d", "1mo"):
            raise SourceError(
                self.name,
                wording.say("{source} 不提供 {interval} 周期", source=self.label, interval=interval),
            )
        found, denied = {}, None
        for symbol in dict.fromkeys(symbols):
            try:
                found[symbol] = await self._bars(quote(_code(symbol), safe=""), start, interval)
            except SourceError as error:
                if error.status not in (403, 404):
                    raise
                denied, found[symbol] = error, []
        if denied and not any(found.values()):
            raise denied
        return found

    async def _bars(self, code: str, start: date | datetime, interval: str) -> list[list[Any]]:
        day = market_day(start) if isinstance(start, datetime) else start
        today = market_day()
        if day > today:
            return []
        intraday = interval in NATIVE
        rows = (
            await self._intraday(code, start, NATIVE[interval])
            if intraday
            else await self._daily(code, day, today)
        )
        if not rows:
            return []
        # The normal EOD OHLC is as traded, and daily volume is already split-adjusted. Apply
        # split ratios to prices, and to intraday volume, before aggregating across a split.
        row_day = (
            (lambda key: market_day(datetime.fromtimestamp(key, UTC)).isoformat())
            if intraday
            else lambda key: key
        )
        splits = await self._splits(code, row_day(rows[0][0]), today.isoformat())
        if splits:
            for row in rows:
                day_key = row_day(row[0])
                scale = 1.0
                for split_day, ratio in splits.items():
                    if split_day > day_key:
                        scale *= ratio
                row[1:5] = [value / scale for value in row[1:5]]
                if intraday:
                    row[5] *= scale
        if interval == "1mo":
            return aggregate(rows, lambda key: key[:7] + "-01")
        if interval in FOLDED:
            return aggregate(rows, lambda key: _bucket(key, FOLDED[interval]))
        return rows

    async def _daily(self, code: str, first: date, last: date) -> list[list[Any]]:
        rows = self._rows(
            await self._get(
                f"eod/{code}",
                period="d",
                **{"from": first.isoformat(), "to": last.isoformat()},
            )
        )
        found = {}
        for row in rows:
            if (stamp := dated(row.get("date"))) and first <= stamp.date() <= last:
                day = stamp.date().isoformat()
                if formatted := bar(day, row):
                    found[day] = formatted
        return [found[key] for key in sorted(found)]

    async def _intraday(self, code: str, start: date | datetime, native: str) -> list[list[Any]]:
        start = start if isinstance(start, datetime) else datetime.combine(start, time.min, MARKET_TZ)
        end = int(utcnow().timestamp())
        first = int(start.timestamp())
        window = WINDOWS[native] * 86400
        found = {}
        for cursor in range(first, end + 1, window):
            last = min(end, cursor + window - 1)
            rows = self._rows(
                await self._get(f"intraday/{code}", interval=native, **{"from": cursor, "to": last})
            )
            for row in rows:
                if (stamp := timestamp(row.get("timestamp"))) and cursor <= stamp.timestamp() <= last:
                    key = int(stamp.timestamp())
                    if formatted := bar(key, row):
                        found[key] = formatted
        return [found[key] for key in sorted(found)]

    async def _splits(self, code: str, first: str, last: str) -> dict[str, float]:
        if first == last:
            return {}
        rows = self._rows(await self._get(f"splits/{code}", **{"from": first, "to": last}))
        found = {}
        for row in rows:
            if (stamp := dated(row.get("date"))) is None:
                raise SourceError(self.name, wording.say("无法识别 EODHD 的拆股日期"))
            day = stamp.date().isoformat()
            if not (first < day <= last):
                continue
            new, _, old = str(row.get("split")).partition("/")
            before, after = positive(old), positive(new)
            if before is None or after is None:
                raise SourceError(self.name, wording.say("无法识别 EODHD 的拆股比例"))
            found[day] = after / before
        return found

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        expiries = expiries or (today, today + timedelta(days=60))
        strikes = strikes or (spot * 0.75, spot * 1.25)
        contracts, issues = await self._chain(symbol, expiries[0], expiries[1], strikes)
        if issues:
            raise SourceError(self.name, wording.say("EODHD 没有返回所选范围内的完整期权链"))
        return contracts

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        contracts, issues = await self._chain(symbol, market_day())
        return analysis_answer(contracts, complete=not issues, issues=issues)

    async def _chain(
        self,
        symbol: str,
        first: date,
        last: date | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        underlying = _underlying(symbol)
        params: dict[str, Any] = {
            "filter[underlying_symbol]": underlying,
            "filter[exp_date_from]": first.isoformat(),
            "sort": "exp_date",
            "page[limit]": CHAIN_PAGE,
        }
        if last:
            params["filter[exp_date_to]"] = last.isoformat()
        if strikes:
            params.update({"filter[strike_from]": strikes[0], "filter[strike_to]": strikes[1]})
        found: dict[str, dict[str, Any]] = {}
        issues: list[str] = []
        for offset in range(0, CHAIN_OFFSET_MAX + 1, CHAIN_PAGE):
            try:
                body = await self._get(OPTIONS, **params, **{"page[offset]": offset})
                if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                    raise SourceError(self.name, wording.say("无法识别 EODHD 的期权链答复"))
            except SourceError:
                if not offset:
                    raise
                issues.append("snapshot_failed")
                break
            rows = body["data"]
            before = len(found)
            for row in rows:
                contract = _contract(row, underlying, first, last, strikes)
                if contract is None or contract["symbol"] in found:
                    if "unreadable_contracts" not in issues:
                        issues.append("unreadable_contracts")
                else:
                    found[contract["symbol"]] = contract
            meta = body.get("meta")
            total = finite(meta.get("total")) if isinstance(meta, dict) else None
            links = body.get("links")
            more = isinstance(links, dict) and bool(links.get("next"))
            if len(rows) < CHAIN_PAGE:
                if more or (total is not None and total > offset + len(rows)):
                    issues.append("snapshot_page_limit")
                break
            if len(found) == before:
                issues.append("snapshot_page_limit")
                break
        else:
            issues.append("snapshot_page_limit")
        return sorted(
            found.values(), key=lambda row: (row["expiry"], row["strike"], row["kind"], row["symbol"])
        ), issues

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 10) -> list[dict[str, Any]]:
        articles: dict[str, dict[str, Any]] = {}
        today = utcnow().date().isoformat()
        for symbol in dict.fromkeys(symbols):
            for page in range(min(max_pages, 10000 // NEWS_PAGE)):
                try:
                    rows = self._rows(
                        await self._get(
                            "news",
                            s=_code(symbol),
                            limit=NEWS_PAGE,
                            offset=page * NEWS_PAGE,
                            **{"from": since.astimezone(UTC).date().isoformat(), "to": today},
                        )
                    )
                except SourceError as error:
                    if error.status == 404:
                        break
                    raise
                for row in rows:
                    story = article(
                        self.name,
                        row.get("link"),
                        row.get("title"),
                        row.get("content"),
                        dated(row.get("date")),
                        since,
                        [symbol],
                    )
                    if story:
                        add_article(articles, story)
                if len(rows) < NEWS_PAGE:
                    break
        return sorted(articles.values(), key=lambda row: row["published_at"], reverse=True)


def _contract(
    row: Any, underlying: str, first: date, last: date | None, strikes: tuple[float, float] | None
) -> dict[str, Any] | None:
    attrs = row.get("attributes") if isinstance(row, dict) else None
    if not isinstance(attrs, dict) or attrs.get("underlying_symbol") != underlying:
        return None
    symbol, kind, strike = attrs.get("contract"), attrs.get("type"), positive(attrs.get("strike"))
    stamp = dated(attrs.get("exp_date"))
    if (
        not isinstance(symbol, str)
        or not symbol
        or kind not in ("call", "put")
        or strike is None
        or stamp is None
        or stamp.date() < first
        or (last and stamp.date() > last)
        or (strikes and not strikes[0] <= strike <= strikes[1])
    ):
        return None
    return analysis_contract(
        {
            "symbol": symbol,
            "kind": kind,
            "strike": strike,
            "expiry": stamp.date().isoformat(),
            "bid": positive(attrs.get("bid")),
            "ask": positive(attrs.get("ask")),
            "last": positive(attrs.get("last")),
            "iv": positive(attrs.get("volatility")),
            "delta": finite(attrs.get("delta")),
            "gamma": finite(attrs.get("gamma")),
            "volume": finite(attrs.get("volume")),
            "open_interest": finite(attrs.get("open_interest")),
        },
        theta=finite(attrs.get("theta")),
        vega=finite(attrs.get("vega")),
        rho=finite(attrs.get("rho")),
        bid_size=finite(attrs.get("bid_size")),
        ask_size=finite(attrs.get("ask_size")),
        feed=OPTION_FEED,
    )
