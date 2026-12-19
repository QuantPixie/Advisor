"""Intrinio v2 stock prices, option chains and company news, from docs.intrinio.com (2026-12-11).

Quotes and interval bars use separate API source names. EOD history, intraday feeds, options
and news can require different entitlements. No upstream entitlement was exercised with a real key.
The equity snapshots documented here are channel specific or delayed and stay research only.
"""

from __future__ import annotations

import struct
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote, urlencode

from .. import wording
from ..util import MARKET_TZ, finite, html_to_text, iso, market_day, pct_change, utcnow
from . import Http, SourceError, analysis_answer, analysis_contract
from .market_rest import add_article, aggregate, article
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

BASE = "https://api-v2.intrinio.com"
# Current, non-delayed products common to the configured REST feeds and Intrinio's
# equities v2 stream. See github.com/intrinio/intrinio-realtime-python-sdk,
# intriniorealtime/equities_client.py (protocol checked 2026-12-16).
STREAMS = {"iex": "realtime-mx.intrinio.com", "nasdaq_basic": "realtime-nasdaq-basic.intrinio.com"}
CLIENT = "QuantPixie-Advisor/1.0"
STOCK_FEEDS = {
    "delayed_sip": "delayed",
    "iex": "realtime",
    "iex_delayed": "delayed",
    "nasdaq_basic": "nasdaq_basic",
    "cboe_one_delayed": "cboe_one",
    "eod": "",
}
INTERVAL_FEEDS = frozenset(
    {
        "realtime",
        "delayed",
        "nasdaq_basic",
        "nasdaq_basic_filtered",
        "nasdaq_basic_last_sale",
        "cboe_one",
        "equities_edge",
    }
)
OPTIONS_FEEDS = frozenset({"eod", "delayed", "realtime", "none"})
INTRADAY = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "1h"}
DAILY = {"1d": "daily", "1w": "weekly", "1mo": "monthly"}
CANDLE = ("open", "high", "low", "close", "volume")
MAX_HISTORY_PAGES = 100
MAX_CHAIN_REQUESTS = 60
BAD_DATA = "行情接口的答复无法识别"


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _four_hour(stamp: int) -> int:
    local = datetime.fromtimestamp(stamp, MARKET_TZ)
    return int(local.replace(hour=(local.hour // 4) * 4, minute=0, second=0, microsecond=0).timestamp())


def _option(row: dict[str, Any], expiry: date, feed: str) -> dict[str, Any] | None:
    info = _obj(row.get("option"))
    raw_code, typ = info.get("code"), info.get("type")
    strike = positive(info.get("strike"))
    if not isinstance(raw_code, str) or not raw_code.strip() or typ not in ("call", "put") or strike is None:
        return None
    if _date(info.get("expiration")) != expiry:
        return None
    close = feed == "eod"
    price = _obj(row.get("prices" if close else "price"))
    stats = price if close else _obj(row.get("stats"))
    bid, ask = ("close_bid", "close_ask") if close else ("bid", "ask")
    time_suffix = "_time" if close else "_timestamp"
    # A time without a trading date, or only a closing date, is not a bid/ask timestamp.
    bid_at, ask_at = (moment(price.get(side + time_suffix)) for side in (bid, ask))
    quoted_at = max((item for item in (bid_at, ask_at) if item), default=None)
    traded_at = moment(price.get("close_time" if close else "last_timestamp"))
    return analysis_contract(
        {
            "symbol": "".join(raw_code.split()).removeprefix("O:"),
            "kind": typ,
            "strike": strike,
            "expiry": expiry.isoformat(),
            "bid": positive(price.get(bid)),
            "ask": positive(price.get(ask)),
            "last": positive(price.get("close" if close else "last")),
            "iv": positive(stats.get("implied_volatility")),
            "delta": finite(stats.get("delta")),
            "gamma": finite(stats.get("gamma")),
            "volume": finite(price.get("volume")),
            "open_interest": finite(price.get("open_interest")),
        },
        theta=finite(stats.get("theta")),
        vega=finite(stats.get("vega")),
        quote_at=iso(quoted_at) if quoted_at else None,
        trade_at=iso(traded_at) if traded_at else None,
        bid_size=finite(price.get(bid + "_size")),
        ask_size=finite(price.get(ask + "_size")),
        feed=f"Intrinio {feed}",
    )


class Intrinio:
    name = "intrinio"
    label = "Intrinio"
    chain_windows = True
    execution_quotes = False

    def __init__(
        self,
        http: Http,
        api_key: str,
        stock_source: str = "",
        options_source: str = "",
        interval_source: str = "",
    ) -> None:
        self._http = http
        self._key = token(api_key)
        self.stock_source = stock_source.strip().lower() or "delayed_sip"
        if self.stock_source not in STOCK_FEEDS:
            raise ValueError(
                wording.say(
                    "Intrinio 股票源请填写 delayed_sip、iex、iex_delayed、"
                    "nasdaq_basic、cboe_one_delayed 或 eod"
                )
            )
        self.interval_source = interval_source.strip().lower() or STOCK_FEEDS[self.stock_source]
        if self.interval_source and self.interval_source not in INTERVAL_FEEDS:
            raise ValueError(wording.say("Intrinio 分时源名称无效，请核对历史分时套餐"))
        self.options_source = options_source.strip().lower() or "none"
        if self.options_source not in OPTIONS_FEEDS:
            raise ValueError(wording.say("Intrinio 期权源请填写 eod、delayed、realtime 或 none"))
        self._budget = RequestBudget(self.name, (60, 90))

    @property
    def delayed(self) -> bool:
        return "delayed" in self.stock_source

    @property
    def feeds(self) -> dict[str, str]:
        opts = self.options_source
        return {
            "stocks": f"Intrinio {self.stock_source}",
            "options": f"Intrinio {opts}" if opts != "none" else wording.say("不提供"),
        }

    async def chart_session(self) -> tuple[str, dict[str, str]]:
        host = STREAMS.get(self.stock_source)
        if not host:
            raise SourceError(self.name, wording.say("当前套餐未配置此功能"), 403)
        headers = {"Client-Information": CLIENT}
        response = await self._http.request(
            "GET",
            f"https://{host}/auth",
            params={"api_key": self._key},
            headers=headers,
            source=self.name,
            attempts=1,
            follow_redirects=False,
        )
        if response.status_code != 200:
            raise SourceError(self.name, f"HTTP {response.status_code}", response.status_code)
        credential = response.text.strip()
        if not credential or len(credential) > 4096 or any(c.isspace() for c in credential):
            raise SourceError(self.name, wording.say("行情接口返回了无法识别的内容"))
        query = urlencode({"vsn": "1.0.0", "token": credential})
        return f"wss://{host}/socket/websocket?{query}", headers | {"UseNewEquitiesFormat": "v2"}

    @staticmethod
    def chart_trades(raw: bytes) -> list[tuple[str, int, float, int]]:
        """Decode a counted frame as a unit. Ignore bids, asks and the session's cumulative volume."""
        trades = []
        start = 1
        for _ in range(raw[0] if raw else 0):
            if start + 3 > len(raw):
                return []
            kind, length, width = raw[start : start + 3]
            end = start + length
            if not width or length < 3 + width or end > len(raw):
                return []
            if kind == 0:
                if length < 27 + width or length != 27 + width + raw[start + 26 + width]:
                    return []
                symbol = raw[start + 3 : start + 3 + width]
                if not symbol.isascii():
                    return []
                price, size, nanos = struct.unpack_from("<fIQ", raw, start + 6 + width)
                trades.append((symbol.decode("ascii"), nanos // 1_000_000, price, size))
            start = end
        return trades if start == len(raw) else []

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        payload = await read_json(
            self._http, self.name, BASE + path, self._budget, params=params | {"api_key": self._key}
        )
        return expect(payload, dict, self.name)

    async def _pages(
        self, path: str, params: dict[str, Any], limit: int, *, bounded: bool = False
    ) -> AsyncIterator[dict[str, Any]]:
        used: set[str] = set()
        for _ in range(limit):
            page = await self._get(path, params)
            yield page
            following = page.get("next_page")
            if not following:
                return
            if not isinstance(following, str) or following in used or len(following) > 4_096:
                raise SourceError(self.name, wording.say(BAD_DATA))
            used.add(following)
            params = params | {"next_page": following}
        if not bounded:
            raise SourceError(self.name, wording.say("Intrinio 历史行情分页达到上限"))

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def _quote(self, symbol: str) -> dict[str, Any] | None:
        path = f"/securities/{quote(symbol, safe='')}"
        volume = None
        bid = ask = None
        if self.stock_source == "eod":
            page = await self._get(
                path + "/prices",
                {
                    "frequency": "daily",
                    "start_date": (market_day() - timedelta(days=14)).isoformat(),
                    "page_size": 30,
                },
            )
            recent = []
            for row in records(page.get("stock_prices"), self.name):
                day, close = _date(row.get("date")), positive(row.get("close"))
                if day and close and not row.get("intraperiod"):
                    recent.append((day, close, finite(row.get("volume"))))
            recent.sort(key=lambda item: item[0], reverse=True)
            if not recent:
                return None
            day, price, volume = recent[0]
            at = datetime.combine(day, time.min, MARKET_TZ)  # EOD date marker, not a specific trade time
            prev = recent[1][1] if len(recent) > 1 else None
        else:
            row = await self._get(path + "/realtime_price", {"source": self.stock_source})
            price, at = positive(row.get("last_price")), moment(row.get("last_time"))
            prev, volume = positive(row.get("eod_close_price")), finite(row.get("market_volume"))
            bid, ask = positive(row.get("bid_price")), positive(row.get("ask_price"))
        if price is None:
            return None
        return {
            "price": price,
            "prev_close": prev,
            "change_pct": pct_change(price, prev),
            "day_volume": volume,
            "as_of": iso(at) if at else None,
            "bid": bid,
            "ask": ask,
        }

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        return {
            symbol: row for symbol, row in (await symbol_reads(symbols, self._quote, None)).items() if row
        }

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in DAILY and (interval not in INTRADAY or not self.interval_source):
            raise SourceError(self.name, wording.say("这个行情源不支持所选 K 线周期"))
        return await symbol_reads(symbols, lambda symbol: self._bars(symbol, start, interval), [])

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        path = f"/securities/{quote(symbol, safe='')}/prices"
        end = utcnow()
        begin = first_moment(start).astimezone(UTC)
        if interval in DAILY:
            params = {
                "frequency": DAILY[interval],
                "start_date": first_day(start).isoformat(),
                "end_date": market_day(end).isoformat(),
                "page_size": 100,
            }
            field = "stock_prices"
        else:
            if interval == "4h":
                begin = datetime.fromtimestamp(_four_hour(int(begin.timestamp())), UTC)
            params = {
                "source": self.interval_source,
                "interval_size": INTRADAY[interval],
                "timezone": "UTC",
                "start_date": begin.date().isoformat(),
                "end_date": end.date().isoformat(),
                "start_time": begin.strftime("%H:%M:%S"),
                "end_time": end.strftime("%H:%M:%S"),
                "split_adjusted": "true",
                "page_size": 100,
                "include_quote_only_bars": "false",
            }
            path += "/intervals"
            field = "intervals"
        found = {}
        async for page in self._pages(path, params, MAX_HISTORY_PAGES):
            for row in records(page.get(field), self.name):
                if interval in DAILY:
                    day = _date(row.get("date"))
                    if day is None:
                        continue
                    when = (day.replace(day=1) if interval == "1mo" else day).isoformat()
                    values = ohlcv([row.get("adj_" + key) for key in CANDLE]) or ohlcv(
                        [row.get(key) for key in CANDLE]
                    )
                else:
                    at = moment(row.get("time"))
                    if at is None or at < begin:
                        continue
                    when = int(at.timestamp())
                    values = ohlcv([row.get(key) for key in CANDLE])
                if values is not None:
                    found[when] = [when, *values]
        bars = [found[key] for key in sorted(found)]
        return aggregate(bars, _four_hour) if interval == "4h" else bars

    async def _chains(
        self,
        symbol: str,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        mode = self.options_source
        if mode == "none":
            return analysis_answer([], complete=False, issues=["terms_unavailable"])
        underlying = quote(symbol, safe="")
        eod = mode == "eod"
        kind = "eod" if eod else "realtime"
        params = {"include_related_symbols": "true"}
        if not eod:
            params["source"] = mode
        listed = await self._get(f"/options/expirations/{underlying}/{kind}", params)
        raw = expect(listed.get("expirations"), list, self.name)
        dates = {_date(value) for value in raw}
        issues = ["unreadable_contracts"] if None in dates else []
        selected = sorted(
            day
            for day in dates
            if day is not None
            and day >= market_day()
            and (expiries is None or expiries[0] <= day <= expiries[1])
        )
        if len(selected) > MAX_CHAIN_REQUESTS:
            issues.append("snapshot_budget")
        if not eod:
            params["show_stats"] = "true"
            if self.stock_source != "eod":
                params["stock_price_source"] = self.stock_source
        if strikes is not None:
            # The endpoint accepts exclusive bounds. Apply inclusive bounds locally after reading the expiry.
            low, high = strikes
        found = {}
        for day in selected[:MAX_CHAIN_REQUESTS]:
            try:
                chain = await self._get(f"/options/chain/{underlying}/{day}/{kind}", params)
                rows = records(chain.get("chain"), self.name)
            except SourceError as error:
                code = "snapshot_refused" if error.refused and error.status != 429 else "snapshot_failed"
                if not found and expiries is not None:
                    raise
                if code not in issues:
                    issues.append(code)
                if error.status in (401, 403, 429):
                    break
                continue
            for row in rows:
                parsed = _option(row, day, mode)
                if parsed is None:
                    if "unreadable_contracts" not in issues:
                        issues.append("unreadable_contracts")
                elif strikes is None or low <= parsed["strike"] <= high:
                    found[parsed["symbol"]] = parsed
        return analysis_answer(found.values(), complete=not issues, issues=issues)

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        if self.options_source == "none":
            return []
        today = market_day()
        found = await self._chains(
            symbol,
            expiries=expiries or (today, today + timedelta(days=60)),
            strikes=strikes or (spot * 0.75, spot * 1.25),
        )
        if not found["complete"]:
            raise SourceError(self.name, wording.say("Intrinio 没有返回所选范围内的完整期权链"))
        return found["contracts"]

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        return await self._chains(symbol)

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 1) -> list[dict[str, Any]]:
        wanted = set(symbols)
        found: dict[str, dict[str, Any]] = {}
        for symbol in dict.fromkeys(symbols):
            params = {"start_date": since.astimezone(UTC).date().isoformat(), "page_size": 100}
            path = f"/companies/{quote(symbol, safe='')}/news"
            try:
                async for page in self._pages(path, params, min(max_pages, 10), bounded=True):
                    for row in records(page.get("news"), self.name):
                        tags = {symbol}
                        for key in ("companies", "securities"):
                            groups = row.get(key)
                            if isinstance(groups, list):
                                tags.update(
                                    group["ticker"]
                                    for group in groups
                                    if isinstance(group, dict)
                                    and isinstance(group.get("ticker"), str)
                                    and group["ticker"] in wanted
                                )
                        summary = row.get("summary")
                        story = article(
                            self.name,
                            row.get("url"),
                            row.get("title"),
                            html_to_text(summary, 600) if isinstance(summary, str) else "",
                            moment(row.get("publication_date")),
                            since,
                            sorted(tags),
                            row.get("source"),
                        )
                        if story is not None:
                            if isinstance(row.get("id"), str) and row["id"]:
                                story["uid"] = f"intrinio:{row['id']}"
                            add_article(found, story)
            except SourceError as error:
                if error.status != 404:
                    raise
        return sorted(found.values(), key=lambda item: item["published_at"], reverse=True)
