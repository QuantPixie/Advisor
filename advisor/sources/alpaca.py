"""Alpaca: bars, quotes, option chains, Benzinga news, the account's balances and positions, and orders.

One class serves both roles (``connections.py``): built from the market keys it is read for prices
and news, built from the trading keys it is the account. The two may be the same pair of keys.

Everything is a GET except the last section, which submits and cancels orders - in shares and in
listed options - and is reached only through ``advisor.trading.Desk`` when the reader confirms a
ticket. Subscriptions differ (SIP vs IEX, OPRA vs indicative), so each read keeps an ordered list of
request shapes and permanently drops the ones the account is refused. Prices between those reads
come from the trade stream (``ticks``), on the feed the reads settled on.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import Any, ClassVar

from .. import wording
from ..util import (
    MARKET_TZ,
    article_text,
    finite,
    html_to_text,
    is_market_open,
    is_overnight,
    iso,
    market_day,
    parse_iso,
    pct_change,
    utcnow,
)
from . import Http, SourceError, analysis_answer, analysis_contract, ensure_ok
from .stream import NOT_THE_PRICE, Batch, NewsStream, OrderStream, TradeStream

DATA_URL = "https://data.alpaca.markets"
PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"

OCC_SYMBOL = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
CHAIN_DAYS = 60  # expiries further out add little to a short-horizon read
CHAIN_STRIKE_WINDOW = 0.25
MAX_PAGES = 15
# A whole chain, for an analysis (``analysis_chain``): read page after page until Alpaca names no
# further page. These are not windows, only where a walk that never ends is given up, and one given
# up there is reported as incomplete: a thousand snapshots to a page and ten thousand contracts to
# one, where the widest chains list some tens of thousands.
WHOLE_CHAIN_PAGES = 300
WHOLE_TERMS_PAGES = 60
# The contracts endpoint lists only what expires by the next weekend unless it is told how far to
# look (its documentation, read 2026-12-08), so a whole chain names a day beyond any listed expiry.
WHOLE_CHAIN_YEARS = 20
# The night session (20:00 to 4:00 in New York, Sunday evening to Friday morning). Alpaca takes no
# order of another kind for it: a limit order marked for the extended hours works there as it does
# before the open and after the close (its 24/5 page and its note on the exchanges' night session,
# read 2026-12-06). ``NIGHT_FEED`` is Blue Ocean's own trades and book, firm and in real time on the
# plan that has them; the free "overnight" feed is indicative, its trades fifteen minutes old, and
# is not read here. ``NIGHT_MARKETS`` are the clocks asked whether a night session is on: the night
# venue's own, which calls its session ``core`` from 20:00 to 4:00, and the exchange's, which calls
# the night ``overnight`` from 21:00, when the exchanges join (both as the paper API answered on
# 2026-12-06, asked about the hours of that week and of the nights before three holidays).
NIGHT_FEED = "boats"
NIGHT_VENUE = "BOATS"
NIGHT_MARKETS = f"{NIGHT_VENUE},NYSE"
FILL_PAGE = 100  # the most executions Alpaca hands over at a time
FINISHED = frozenset(
    {"filled", "canceled", "expired", "replaced", "rejected"}
)  # order statuses that are over
TIMEFRAMES = {  # chart interval -> Alpaca timeframe
    "1m": "1Min",
    "5m": "5Min",
    "15m": "15Min",
    "30m": "30Min",
    "1h": "1Hour",
    "4h": "4Hour",
    "1d": "1Day",
    "1mo": "1Month",
}


# The account activities that say what became of an option at its expiry, and what each means here.
OPTION_EVENTS = {"OPEXP": "expired", "OPEXC": "exercised", "OPASN": "assigned"}


class Alpaca:
    name = "alpaca"
    label = "Alpaca"
    chain_windows = True  # option_chain takes expiries= and strikes=
    # What Alpaca publishes about an option's last day (read 2026-12-04): from 15:30 it reviews what
    # expires that day and takes no orders that open or extend a position; a long option in the money
    # by a cent or more is exercised if the account has the shares (a put) or the money (a call), and
    # is otherwise sold while it still is; exercise instructions are taken until 16:00.
    option_expiry: ClassVar[dict[str, Any]] = {
        "reviewed_from": "15:30",
        "exercise_until": "16:00",
        "itm_by": 0.01,
        "source": "https://docs.alpaca.markets/us/docs/options-trading-overview",
    }

    def __init__(self, http: Http, key_id: str, secret_key: str) -> None:
        self._http = http
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret_key}
        # Free plans may read SIP only once it is 15 minutes old.
        self._bar_shapes: list[dict[str, Any]] = [
            {"feed": "sip"},
            {"feed": "sip", "delayed": True},
            {"feed": "iex"},
        ]
        self._bar_verified = False
        self._quote_shapes: list[dict[str, Any]] = [{"feed": "sip"}, {"feed": "delayed_sip"}, {"feed": "iex"}]
        self._verified_quote_feed = ""
        # The night venue's bars: in real time where the plan has them, else fifteen minutes old.
        self._night_bar_shapes: list[dict[str, Any]] = [
            {"feed": NIGHT_FEED},
            {"feed": NIGHT_FEED, "delayed": True},
        ]
        self._chain_shapes: list[dict[str, Any]] = [{"feed": "opra"}, {"feed": "indicative"}]
        self._verified_option_feed = ""
        self._trading_urls = [PAPER_URL, LIVE_URL] if key_id.startswith("PK") else [LIVE_URL, PAPER_URL]
        self._stream = TradeStream(key_id, secret_key)
        self._news = NewsStream(key_id, secret_key)
        self._orders = OrderStream(key_id, secret_key)
        self._held_options: list[dict[str, Any]] = []

    def report_stream_failures(self, report: Callable[[str, str], None]) -> None:
        self._stream.on_failure = lambda detail: report("alpaca_quotes_stream", detail)
        self._news.on_failure = lambda detail: report("alpaca_news_stream", detail)
        self._orders.on_failure = lambda detail: report("alpaca_orders_stream", detail)

    @property
    def series_tag(self) -> str:
        """Never open a prior SIP cache on the assumption a fresh key receives SIP."""
        if not self._bar_verified:
            return ":pending"
        shape = self._bar_shapes[0]
        return ":" + shape["feed"] + (":delayed" if shape.get("delayed") else "")

    @property
    def cache_tag(self) -> str:
        # The option subscription is independent of stock bar entitlements.
        return self._chain_shapes[0]["feed"]

    @property
    def quotes_verified(self) -> bool:
        return self._verified_quote_feed == self._quote_shapes[0]["feed"]

    @property
    def options_verified(self) -> bool:
        return self._verified_option_feed == self.cache_tag

    @property
    def delayed(self) -> bool:
        """Whether the prices this account may read are fifteen minutes old."""
        return bool(self._bar_shapes[0].get("delayed") or self._quote_shapes[0]["feed"] == "delayed_sip")

    @property
    def execution_quotes(self) -> bool:
        """Neither a delayed quote nor a single-venue trade establishes the current SIP price."""
        return self._quote_shapes[0]["feed"] == "sip"

    @property
    def execution_options(self) -> bool:
        return self.execution_quotes and self._chain_shapes[0]["feed"] == "opra"

    @property
    def matching_bars(self) -> bool:
        return (
            not self._bar_shapes[0].get("delayed")
            and self._bar_shapes[0]["feed"] == self._quote_shapes[0]["feed"]
        )

    @property
    def feeds(self) -> dict[str, str]:
        feed = self._quote_shapes[0]["feed"]
        return {
            "stocks": wording.say("{feed} (延迟15分钟)", feed=feed) if self.delayed else feed,
            "options": self._chain_shapes[0]["feed"],
        }

    async def _get(
        self,
        url: str,
        params: dict[str, Any],
        shapes: list[dict[str, Any]] | None = None,
        *,
        used_feeds: list[str] | None = None,
    ) -> Any:
        """GET, retrying with the next request shape when the subscription rejects the current one."""
        while True:
            shape = shapes[0] if shapes else {}
            query = {**params, **{key: value for key, value in shape.items() if key != "delayed"}}
            if shape.get("delayed"):
                query["end"] = iso(utcnow() - timedelta(minutes=16))
            response = await self._http.request(
                "GET", url, source=self.name, params=query, headers=self._headers, follow_redirects=False
            )
            if response.status_code == 403 and shapes and len(shapes) > 1:
                if shapes[0] is shape:
                    shapes.pop(0)
                continue
            if shapes and shapes[0] is not shape:
                # A different reader negotiated a fallback during this read.
                # This answer can no longer be attributed to the current feed.
                continue
            if response.status_code == 401:  # the one failure the user can fix, so say it plainly
                rejected = wording.say(
                    "密钥被拒绝（HTTP 401）：请确认 Key ID 与 Secret Key 来自同一次生成，且没有被重置"
                )
                raise SourceError(self.name, rejected, 401)
            ensure_ok(response, self.name)
            try:
                payload = response.json()
            except ValueError as error:
                raise SourceError(self.name, wording.say("行情接口返回了无法识别的内容")) from error
            if used_feeds is not None:
                used_feeds.append(query.get("feed", ""))
            if shapes is self._chain_shapes:
                self._verified_option_feed = query.get("feed", "")
            elif shapes is self._quote_shapes:
                self._verified_quote_feed = query.get("feed", "")
            return payload

    async def _pages(
        self,
        url: str,
        params: dict[str, Any],
        shapes: list[dict[str, Any]] | None = None,
        max_pages: int = MAX_PAGES,
        *,
        used_feeds: list[str] | None = None,
    ) -> list[Any]:
        pages, _ = await self._paged(url, params, shapes, max_pages, used_feeds=used_feeds)
        return pages

    async def _paged(
        self,
        url: str,
        params: dict[str, Any],
        shapes: list[dict[str, Any]] | None = None,
        max_pages: int = MAX_PAGES,
        *,
        used_feeds: list[str] | None = None,
        keep: bool = False,
    ) -> tuple[list[Any], str]:
        """The pages of a listing, and how the reading of it ended.

        ``whole``: the last page named no further one. ``limit``: ``max_pages`` were read and more
        were on offer, or a page named itself as the next. ``failed``, only where ``keep`` is
        asked for: a page after the first could not be read, and the pages before it are kept -
        without ``keep`` that raises, as the first page's failure always does, and so do keys
        that are refused.
        """
        pages: list[Any] = []
        token = None
        initial = None
        for _ in range(max_pages):
            try:
                payload = await self._get(
                    url,
                    {**params, **({"page_token": token} if token else {})},
                    shapes,
                    used_feeds=used_feeds,
                )
            except SourceError as error:
                if not keep or not pages or error.status == 401:
                    raise
                return pages, "failed"
            if shapes:
                if pages and shapes[0] is not initial:
                    # Page tokens and bar volumes belong to a single product.
                    raise SourceError(self.name, wording.say("行情来源刚刚变更，请重新读取。"), 409)
                initial = shapes[0]
            pages.append(payload)
            next_token = payload.get("next_page_token") if isinstance(payload, dict) else None
            if not next_token:
                return pages, "whole"
            if next_token == token:
                break
            token = next_token
        return pages, "limit"

    async def check(self) -> None:
        """Raise SourceError when the keys do not work, and learn which feeds the account may read."""
        await self.quotes(["SPY"])
        with contextlib.suppress(SourceError):  # options are optional; a chain request reports its own errors
            await self._get(f"{DATA_URL}/v1beta1/options/snapshots/SPY", {"limit": 1}, self._chain_shapes)

    @property
    def streaming(self) -> dict[str, Any]:
        """How the trade stream is doing, for the dashboard to say; and whether the account's is up."""
        return self._stream.status | {"orders": self._orders.status["state"]}

    async def ticks(self, following: Callable[[], Iterable[str]]) -> AsyncIterator[Batch]:
        """The latest trade of each followed symbol as it prints: a batch a second, without end."""
        while True:
            try:
                await self.quotes(
                    ["SPY"]
                )  # settles which feed these keys may read before the stream is asked for it
                break
            except SourceError as error:
                self._stream.say("down", str(error))
                await asyncio.sleep(60)
        async for batch in self._stream.batches(self._quote_shapes[0]["feed"], following):
            yield batch

    @property
    def order_stream_state(self) -> str:
        return self._orders.status["state"]

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """What happens to this account's orders, as it happens: a fill, a cancellation, a changed order."""
        while len(self._trading_urls) > 1:  # whether these keys are paper or live is not settled yet
            try:
                await self.account()
            except SourceError as error:
                self._orders.say("refused" if error.status in (401, 403, 404) else "down", str(error))
                await asyncio.sleep(60)
        async for event in self._orders.events(self._trading_urls[0] == PAPER_URL):
            yield _filed(event)

    async def intraday_calendar(self, start: date, end: date) -> list[tuple[int, int]]:
        """UTC session bounds. Early closes and exceptional closures come from the exchange calendar."""
        (dates,) = await self._trading("/v2/calendar", {"start": start.isoformat(), "end": end.isoformat()})

        def epoch(row: dict, field: str) -> int:
            t = datetime.fromisoformat(row["date"] + "T" + row[field]).replace(tzinfo=MARKET_TZ)
            return int(t.timestamp())

        return [(epoch(row, "open"), epoch(row, "close")) for row in dates]

    async def intraday_minutes(self, symbols: list[str], start: int, end: int) -> dict[str, list]:
        """Unadjusted SIP only, [start,end). Never change the feed used by the long-term desk."""
        pages, result = await self._paged(
            f"{DATA_URL}/v2/stocks/bars",
            {
                "symbols": ",".join(symbols),
                "timeframe": "1Min",
                "feed": "sip",
                "asof": "-",
                "adjustment": "raw",
                "start": iso(datetime.fromtimestamp(start, UTC)),
                "end": iso(datetime.fromtimestamp(end - 1, UTC)),
                "sort": "asc",
                "limit": 10000,
            },
            max_pages=60,
        )
        if result != "whole" or any(not isinstance(p.get("bars"), dict) for p in pages):
            raise SourceError(self.name, wording.say("分钟行情不完整，回测已停止。"))
        data = {s: [] for s in symbols}
        for page in pages:
            for symbol, rows in page["bars"].items():
                for row in rows:
                    t = int(parse_iso(row["t"]).timestamp())
                    if t < start or t >= end or t % 60 or (data[symbol] and t <= data[symbol][-1][0]):
                        raise SourceError(self.name, wording.say("分钟行情时间顺序有误。"))
                    o, h, low, c, v = (finite(row.get(k)) for k in "ohlcv")
                    if None in (o, h, low, c, v) or not (0 < low <= min(o, c) <= max(o, c) <= h and v > 0):
                        continue
                    data[symbol].append([t, o, h, low, c, v])
        return data

    async def intraday_quote(self, symbol: str, at: int, *, window: int = 3, min_bid_size: int = 0) -> dict:
        """First firm quote. For a forced sale never add up repeated snapshots or shop for a price."""
        start = datetime.fromtimestamp(at, UTC)
        end = start + timedelta(seconds=window)
        params: dict[str, Any] = {
            "symbols": symbol,
            "feed": "sip",
            "asof": "-",
            "start": iso(start),
            "end": iso(end),
            "limit": 1000 if min_bid_size else 100,
            "sort": "asc",
        }
        # Alpaca and both US SIPs changed quotation sizes from round lots to shares on this date.
        lot = 100 if start.date() < date(2025, 11, 3) else 1
        first = {}
        last = start
        seen = set()
        for _ in range(MAX_PAGES if min_bid_size else 1):
            page = await self._get(f"{DATA_URL}/v2/stocks/quotes", params)
            for q in (page.get("quotes") or {}).get(symbol, []):
                stamp = parse_iso(q["t"])
                bid, ask = finite(q.get("bp")), finite(q.get("ap"))
                if q.get("c") != ["R"] or not 0 < (bid or 0) < (ask or 0) or not start <= stamp <= end:
                    continue
                if stamp < last:
                    raise SourceError(self.name, wording.say("历史报价时间顺序有误。"))
                last = stamp
                row = dict(
                    at=q["t"],
                    bid=bid,
                    ask=ask,
                    size=(finite(q.get("as")) or 0) * lot,
                    bid_size=(finite(q.get("bs")) or 0) * lot,
                )
                if not min_bid_size:
                    return row
                if row["bid_size"] >= min_bid_size:
                    return row | ({"first": first} if first else {})
                if not first:
                    first = row
            token = page.get("next_page_token")
            if not min_bid_size or not token:
                break
            if token in seen:
                raise SourceError(self.name, wording.say("历史报价分页不完整。"))
            seen.add(token)
            params["page_token"] = token
        else:
            raise SourceError(self.name, wording.say("历史报价分页不完整。"))
        if first:
            return first  # Preserve insufficient displayed size so the report can distinguish a thin bid.
        return {}

    async def portfolio_tape(
        self, symbol: str, after: float, until: float, *, stop: float = 0.0, target: float = 0.0
    ) -> dict:
        """Only completed time-and-sales intervals on SIP. No fallback or stream subscription.

        A print beyond a protective threshold must also lie within its immediately
        preceding firm book. Never look back past a newer invalid book to find one.
        """
        if not after < until:
            return {"volume": 0, "cross": None}
        if until - after > 23400 or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}", symbol):
            raise ValueError("tape interval")

        def stamp(t: float) -> str:
            return datetime.fromtimestamp(t, UTC).isoformat()

        common = {"feed": "sip", "asof": "-", "symbols": symbol}
        pages, complete = await self._paged(
            f"{DATA_URL}/v2/stocks/trades",
            common | {"start": stamp(after), "end": stamp(until), "limit": 10000, "sort": "asc"},
            max_pages=8,
        )
        if complete != "whole":
            raise ValueError("incomplete tape")
        volume = 0
        crossings = []
        low, high = _sip_ns(stamp(after)), _sip_ns(stamp(until))
        prior = low
        seen = set()
        for page in pages:
            if not isinstance(page.get("trades"), dict):
                raise ValueError("incomplete tape")
            for tick in page["trades"].get(symbol, []):
                moment = _sip_ns(tick["t"])
                if moment < prior or moment > high:
                    raise ValueError("tape out of order")
                prior = moment
                if not low < moment < high:
                    continue
                key = (tick.get("x"), tick.get("i"), tick["t"])
                if key in seen:
                    continue
                seen.add(key)
                price = finite(tick["p"])
                qty = finite(tick["s"])
                flags = set(tick.get("c") or ())
                if (
                    not price
                    or price <= 0
                    or not qty
                    or qty < 1
                    or not qty.is_integer()
                    or flags.intersection("ZPLHUTWVB7M")
                ):
                    continue
                if not flags.intersection("QO649C"):
                    volume += int(qty)
                reason = (
                    "stop" if stop and price <= stop else "target" if target and price >= target else None
                )
                if not reason:
                    continue
                crossings.append((moment, price, reason, tick["t"]))
        if not crossings:
            return {"volume": volume, "cross": None}
        # A burst of prints must not cause a request per trade. Walk the same
        # consolidated quote stream once, strictly before each eligible print.
        books, complete = await self._paged(
            f"{DATA_URL}/v2/stocks/quotes",
            common
            | {
                "start": (parse_iso(crossings[0][3]) - timedelta(seconds=5)).isoformat(),
                "end": crossings[-1][3],
                "limit": 10000,
                "sort": "desc",
            },
            max_pages=8,
        )
        if complete != "whole" or any(not isinstance(b.get("quotes"), dict) for b in books):
            raise ValueError("incomplete book")
        rows = [(_sip_ns(q["t"]), q) for page in books for q in page["quotes"].get(symbol, [])]
        if any(x[0] < y[0] for x, y in pairwise(rows)):
            raise ValueError("book out of order")
        index = len(rows)
        gap = False
        for moment, price, reason, print_at in crossings:
            while index and rows[index - 1][0] < moment:
                index -= 1
            if index == len(rows) or rows[index][0] < moment - 5 * 10**9:
                gap = True
                continue
            _, latest = rows[index]
            bid, ask = finite(latest.get("bp")), finite(latest.get("ap"))
            if (
                latest.get("c") != ["R"]
                or not bid
                or not ask
                or not 0 < bid < ask
                or min(finite(latest.get(k)) or 0 for k in ("as", "bs")) <= 0
            ):
                gap = True
                continue
            if bid <= price <= ask:
                return {
                    "volume": volume,
                    "cross": reason,
                    "price": price,
                    "at": moment / 10**9,
                    "print_at": print_at,
                    "quote_at": latest["t"],
                    "bid": bid,
                    "ask": ask,
                    "gap": gap,
                }
        return {"volume": volume, "cross": None, "gap": gap}

    async def portfolio_option_conflict(self, symbol: str) -> bool:
        """Do not enter over a working option. Even an incomplete list is a conflict."""
        (rows,) = await self._trading("/v2/orders", {"status": "open", "limit": 500, "nested": "true"})
        if not isinstance(rows, list) or len(rows) >= 500:
            return True
        for row in rows:
            for item in (row, *(row.get("legs") or [])):
                if contract := OCC_SYMBOL.fullmatch(item.get("symbol") or ""):
                    if contract[1] == symbol:
                        return True
                elif item.get("asset_class") == "us_option" and not item.get("legs"):
                    return True
        return False

    async def intraday_receipt(self, order_id: str) -> dict:
        """The original bracket and its own child fills. Never infer a fill from a position."""
        if not re.fullmatch("[a-zA-Z0-9_-]{1,80}", order_id):
            raise SourceError(self.name, wording.say("无法核实券商订单编号。"))
        (row,) = await self._trading(f"/v2/orders/{order_id}", {"nested": "true"})

        def receipt(order: dict) -> dict:
            return _order(order) | {
                # A missing fill quantity is not proof of zero execution.
                "filled": finite(order.get("filled_qty")),
                "average": finite(order.get("filled_avg_price")),
                "filled_at": order.get("filled_at"),
                "replaced_by": order.get("replaced_by"),
                "replaces": order.get("replaces"),
                "legs": [receipt(leg) for leg in order.get("legs") or []],
            }

        return receipt(row)

    async def regular_closes(self, symbol: str, day: date, now: datetime) -> list[dict]:
        """Unadjusted SIP session closes. Do not fall back to IEX, delayed or after-hours prints.

        Calendar dates, including early closes, must match. Never bridge a missing daily bar to
        treat non-adjacent dates as consecutive sessions. This reader cannot mutate quote routing.
        """
        start = day - timedelta(days=14)
        sessions = await self.intraday_calendar(start, day)
        expected = sorted(datetime.fromtimestamp(end, UTC) for _, end in sessions if end)
        if not expected or market_day(expected[-1]) != day or now < expected[-1] + timedelta(minutes=5):
            return []
        return await self.session_closes(symbol, expected[-2:])

    async def session_closes(self, symbol: str, expected: list[datetime]) -> list[dict]:
        """Read raw SIP daily closes for the supplied completed sessions. Never fill a gap."""
        if not expected:
            return []
        required = [market_day(end).isoformat() for end in expected]
        valid_days = set(required)
        pages, status = await self._paged(
            f"{DATA_URL}/v2/stocks/bars",
            {
                "symbols": symbol,
                "timeframe": "1Day",
                "adjustment": "raw",
                "feed": "sip",
                "start": required[0],
                "end": iso(expected[-1]),
                "limit": min(10000, max(100, len(required))),
                "sort": "asc",
            },
            max_pages=2,
        )
        if status != "whole":
            return []
        found = {}
        for page in pages:
            for bar in (page.get("bars") or {}).get(symbol, []):
                close = finite(bar.get("c"))
                session = market_day(parse_iso(bar["t"])).isoformat()
                if session not in valid_days or not close or close <= 0:
                    continue
                if session in found:
                    return []
                found[session] = close
        if required[-1] not in found:
            return []
        return [
            {
                "symbol": symbol,
                "date": session,
                "price": found[session],
                "source": "Alpaca SIP",
                "session_end": iso(end),
            }
            for session, end in zip(required, expected, strict=True)
            if session in found
        ]

    async def stock_splits(self, symbols: list[str], start: date, end: date) -> dict[str, str]:
        """Latest ex-date per security, never the announcement or processing date.

        https://docs.alpaca.markets/us/reference/corporateactions-1
        The feed can arrive late. An empty result cannot clear local evidence.
        """
        if not symbols:
            return {}
        pages, status = await self._paged(
            f"{DATA_URL}/v1/corporate-actions",
            {
                "symbols": ",".join(sorted(set(symbols))),
                "types": "forward_split,reverse_split",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "limit": 1000,
            },
        )
        days: dict[str, str] = {}
        for page in pages:
            events = page.get("corporate_actions") if isinstance(page, dict) else None
            if not isinstance(events, dict) or status != "whole":
                raise SourceError(self.name, wording.say("拆股与合股记录不完整。"))
            for key in ("forward_splits", "reverse_splits"):
                rows = events.get(key, [])
                if rows is None:
                    continue
                if not isinstance(rows, list):
                    raise SourceError(self.name, wording.say("拆股与合股记录不完整。"))
                for event in rows:
                    try:
                        day = date.fromisoformat(event["ex_date"])
                        old, new = finite(event["old_rate"]), finite(event["new_rate"])
                        symbol = event["symbol"]
                    except (TypeError, KeyError, ValueError) as error:
                        raise SourceError(self.name, wording.say("拆股与合股记录不完整。")) from error
                    if (
                        not isinstance(symbol, str)
                        or not symbol
                        or not old
                        or not new
                        or min(old, new) <= 0
                        or old == new
                    ):
                        raise SourceError(self.name, wording.say("拆股与合股记录不完整。"))
                    if start <= day <= end:
                        for ticker in (symbol, event.get("new_symbol")):
                            if isinstance(ticker, str) and ticker in symbols:
                                days[ticker] = max(day.isoformat(), days.get(ticker, ""))
        return days

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        """[time, open, high, low, close, volume]; time is a day for 1d and longer, else epoch seconds."""
        return await self._bars(symbols, start, interval, self._bar_shapes)

    async def night_bars(
        self, symbols: list[str], start: datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        """Intraday bars of the night session (20:00 to 4:00 in New York) on Blue Ocean's own feed,
        as ``bars`` gives them: what the night venue traded, which the consolidated feed carries
        none of (the exchanges' share of the night, from 21:00, is the consolidated feed's).

        A plan that reads the feed in real time gets it so; one that may read only its history
        fifteen minutes old gets that (Alpaca's 24/5 page, read 2026-12-06). A subscription that
        may read neither is a ``SourceError`` (403), and then a chart has no night of its own.
        Only bars that begin in the night session are kept.
        """
        rows = await self._bars(symbols, start, interval, self._night_bar_shapes)
        return {
            symbol: [bar for bar in bars if is_overnight(datetime.fromtimestamp(bar[0], UTC))]
            for symbol, bars in rows.items()
        }

    async def _bars(
        self, symbols: list[str], start: date | datetime, interval: str, shapes: list[dict[str, Any]]
    ) -> dict[str, list[list[Any]]]:
        intraday = interval not in ("1d", "1mo")
        params = {
            "symbols": ",".join(symbols),
            "timeframe": TIMEFRAMES[interval],
            "start": iso(start) if isinstance(start, datetime) else start.isoformat(),
            "adjustment": "all",
            "limit": 10000,
            "sort": "asc",
        }
        bars: dict[str, list[list[Any]]] = {symbol: [] for symbol in symbols}
        pages = await self._pages(f"{DATA_URL}/v2/stocks/bars", params, shapes, max_pages=40)
        if shapes is self._bar_shapes:
            self._bar_verified = True
        for page in pages:
            for symbol, rows in (page.get("bars") or {}).items():
                bars.setdefault(symbol, []).extend(
                    [
                        int(parse_iso(row["t"]).timestamp()) if intraday else row["t"][:10],
                        row["o"],
                        row["h"],
                        row["l"],
                        row["c"],
                        row["v"],
                    ]
                    for row in rows
                )
        return bars

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        used_feeds: list[str] = []
        payload = await self._get(
            f"{DATA_URL}/v2/stocks/snapshots",
            {"symbols": ",".join(symbols)},
            self._quote_shapes,
            used_feeds=used_feeds,
        )
        today, in_session = market_day(), is_market_open()
        quotes = {}
        for symbol, snapshot in (payload.get("snapshots") or payload).items():
            if not isinstance(snapshot, dict):
                continue
            daily, previous = snapshot.get("dailyBar") or {}, snapshot.get("prevDailyBar") or {}
            trade, book = snapshot.get("latestTrade") or {}, snapshot.get("latestQuote") or {}
            if NOT_THE_PRICE.intersection(trade.get("c") or ()):
                trade = {}
            price = finite(trade.get("p")) or finite(daily.get("c"))
            if price is None:
                continue
            # Before today's session prints a bar, "dailyBar" is still the last finished session.
            session_today = (
                bool(daily.get("t")) and parse_iso(daily["t"]).astimezone(MARKET_TZ).date() == today
            )
            prev_close = finite(previous.get("c")) if session_today else finite(daily.get("c"))
            quotes[symbol] = {
                "price": price,
                "prev_close": prev_close,
                "change_pct": pct_change(price, prev_close),
                "day_volume": finite(daily.get("v")) if session_today else 0.0,
                "as_of": trade.get("t") or daily.get("t"),
                # Today's session's own last price, once it is over. The latest trade goes on moving
                # with what trades after the bell; the daily bar does not take those trades for its close.
                "close": finite(daily.get("c")) if session_today and not in_session else None,
                "bid": finite(book.get("bp")) or None,  # zero means no quote on that side
                "ask": finite(book.get("ap")) or None,
            }
            if book.get("t"):
                quotes[symbol]["quote_at"] = book["t"]
                quotes[symbol]["quote_feed"] = used_feeds[0]
                if "as" in book and "bs" in book:
                    quotes[symbol].update(
                        ask_size=finite(book["as"]),
                        bid_size=finite(book["bs"]),
                        quote_regular=book.get("c") == ["R"],
                    )
        return quotes

    async def night_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """The night session's own last trade and book of each symbol, as ``NIGHT_FEED`` has them.

        Kept apart from ``quotes``: a price made at night is no day's close and no session's move,
        and nothing that reads a quote is to take it for one. Each reading says when its trade was
        made and when its book last changed, for whoever acts on it to judge how fresh it is; a
        symbol the feed has no trade for has no reading. A subscription that may not read the feed
        is a ``SourceError`` (403), and then there is nothing to go by at night.
        """
        payload = await self._get(
            f"{DATA_URL}/v2/stocks/snapshots", {"symbols": ",".join(symbols), "feed": NIGHT_FEED}
        )
        snapshots = payload.get("snapshots", payload) if isinstance(payload, dict) else None
        if not isinstance(snapshots, dict):  # an answer of another shape is no reading, and is said so
            raise SourceError(self.name, wording.say("夜盘行情接口返回了无法识别的内容"))
        readings = {}
        for symbol, snapshot in snapshots.items():
            if not isinstance(snapshot, dict):
                continue
            trade, book = snapshot.get("latestTrade") or {}, snapshot.get("latestQuote") or {}
            if not isinstance(trade, dict) or not isinstance(book, dict):
                continue
            price = finite(trade.get("p"))
            if not price or not isinstance(trade.get("t"), str):
                continue
            readings[symbol] = {
                "price": price,
                "as_of": trade["t"],
                "bid": finite(book.get("bp")) or None,  # zero means no quote on that side
                "ask": finite(book.get("ap")) or None,
                "quote_at": book.get("t"),
                "feed": NIGHT_FEED,
            }
        return readings

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        """The session's largest gainers and losers and its busiest stocks, as Alpaca's screener has them."""
        screener = f"{DATA_URL}/v1beta1/screener/stocks"
        moved = await self._get(f"{screener}/movers", {"top": top})
        busiest = await self._get(f"{screener}/most-actives", {"by": "volume", "top": top})

        def rows(listed: Any, *figures: str) -> list[dict[str, Any]]:
            return [
                {"symbol": row["symbol"]} | {figure: finite(row.get(figure)) for figure in figures}
                for row in listed or []
                if isinstance(row, dict) and row.get("symbol")
            ]

        return {
            "gainers": rows(moved.get("gainers"), "price", "percent_change"),
            "losers": rows(moved.get("losers"), "price", "percent_change"),
            "most_active": rows(busiest.get("most_actives"), "volume", "trade_count"),
        }

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        first, last = expiries or (today + timedelta(days=1), today + timedelta(days=CHAIN_DAYS))
        low, high = strikes or (spot * (1 - CHAIN_STRIKE_WINDOW), spot * (1 + CHAIN_STRIKE_WINDOW))
        window = {
            "expiration_date_gte": first.isoformat(),
            "expiration_date_lte": last.isoformat(),
            "strike_price_gte": round(low, 2),
            "strike_price_lte": round(high, 2),
        }
        used_feeds: list[str] = []
        pages = await self._pages(
            f"{DATA_URL}/v1beta1/options/snapshots/{symbol}",
            {**window, "limit": 1000},
            self._chain_shapes,
            used_feeds=used_feeds,
        )
        metadata = await self._option_contracts(symbol, window)
        contracts = []
        for page, feed in zip(pages, used_feeds, strict=True):
            snapshots = page.get("snapshots") if isinstance(page, dict) else None
            if not isinstance(snapshots, dict):
                raise SourceError(self.name, wording.say("期权快照格式无法核对"))
            for contract_symbol, snapshot in snapshots.items():
                if row := self._contract(symbol, contract_symbol, snapshot, metadata, feed):
                    contracts.append(row)
        return contracts

    def _contract(
        self,
        symbol: str,
        contract_symbol: str,
        snapshot: Any,
        metadata: dict[str, dict[str, Any]],
        feed: str | None,
    ) -> dict[str, Any] | None:
        """One contract of a chain from its snapshot and, where the account's side gave them, its terms."""
        match = OCC_SYMBOL.match(contract_symbol)
        if not match or not isinstance(snapshot, dict):
            return None
        _, year, month, day, kind, strike = match.groups()
        try:
            expiry = date(2000 + int(year), int(month), int(day)).isoformat()
        except ValueError:
            return None
        quote = snapshot.get("latestQuote")
        quote = quote if isinstance(quote, dict) else {}
        greeks = snapshot.get("greeks") or {}
        if not isinstance(greeks, dict):
            greeks = {}
        contract = metadata.get(contract_symbol, {})
        strike_price = int(strike) / 1000
        option_type = "call" if kind == "C" else "put"
        terms_match = (
            contract.get("underlying_symbol") == symbol
            and contract.get("expiration_date") == expiry
            and finite(contract.get("strike_price")) == strike_price
            and contract.get("type") == option_type
            and contract.get("status") == "active"
            and contract.get("tradable") is True
        )
        row = {
            "symbol": contract_symbol,
            "kind": option_type,
            "strike": strike_price,
            "expiry": expiry,
            "bid": finite(quote.get("bp")),
            "ask": finite(quote.get("ap")),
            "last": finite((snapshot.get("latestTrade") or {}).get("p")),
            "iv": finite(snapshot.get("impliedVolatility")),
            "delta": finite(greeks.get("delta")),
            "gamma": finite(greeks.get("gamma")),
            "volume": finite((snapshot.get("dailyBar") or {}).get("v")) or 0.0,
            "open_interest": finite(contract.get("open_interest")),
        }
        if quote.get("t") or contract.get("underlying_symbol"):
            deliverables = contract.get("deliverables")
            item = (
                deliverables[0]
                if isinstance(deliverables, list)
                and len(deliverables) == 1
                and isinstance(deliverables[0], dict)
                else {}
            )
            shares = finite(item.get("amount")) if item.get("type") == "equity" else None
            multiplier = finite(contract.get("multiplier"))
            row["plan_quote"] = {
                "underlying": contract.get("underlying_symbol"),
                "quote_at": quote.get("t"),
                "quote_feed": feed,
                "quote_condition": quote.get("c"),
                "bid_size": finite(quote.get("bs")),
                "ask_size": finite(quote.get("as")),
                "multiplier": multiplier,
                "deliverable_shares": shares,
                "standard": (
                    terms_match
                    and item.get("symbol") == symbol
                    and finite(item.get("allocation_percentage")) == 100
                    and item.get("delayed_settlement") is False
                    and shares == multiplier == finite(contract.get("size")) == 100
                ),
                "style": contract.get("style"),
            }
        return row

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        """Every contract Alpaca lists for ``symbol`` that has not expired, for an analysis to read.

        No window: every expiry, every strike, calls and puts, read page after page until Alpaca
        names no further page. The snapshots give the quotes and the Greeks; the contracts
        endpoint of the account's side gives the terms and the open interest, and is what says
        which contracts are listed at all - those nothing has been quoted for are here all the
        same, their quotes empty. So the answer is ``complete`` only where both were read to
        their ends and every contract in them could be read: keys that read no terms know what
        is quoted and cannot know what else is listed. A page after the first that cannot be
        read costs what it held and no more: what was read before it is kept, and ``issues``
        says so. ``spot`` is not needed for any of that; it is taken so that every source is
        asked alike. What ``sources`` says of an AnalysisChain is what comes back;
        ``option_chain`` is not changed by any of this.
        """
        today = market_day()
        unexpired = {"expiration_date_gte": today.isoformat()}
        used_feeds: list[str] = []
        pages, quoted = await self._paged(
            f"{DATA_URL}/v1beta1/options/snapshots/{symbol}",
            {**unexpired, "limit": 1000},
            self._chain_shapes,
            WHOLE_CHAIN_PAGES,
            used_feeds=used_feeds,
            keep=True,
        )
        furthest = date(today.year + WHOLE_CHAIN_YEARS, 12, 31).isoformat()
        metadata: dict[str, dict[str, Any]] = {}
        listed: str | None = "failed"
        try:
            metadata, listed = await self._terms(
                symbol, {**unexpired, "expiration_date_lte": furthest}, WHOLE_TERMS_PAGES, keep=True
            )
        except SourceError as error:
            if error.status == 401:
                raise
            # A hiccup on the account's side: the quotes already read are kept, and said to be all there is.
        found: dict[str, dict[str, Any]] = {}
        unread = 0  # what is listed and cannot be read as a contract: left out, and said
        for number, (page, feed) in enumerate(zip(pages, used_feeds, strict=True)):
            snapshots = page.get("snapshots") if isinstance(page, dict) else None
            if not isinstance(snapshots, dict):
                if not number:
                    raise SourceError(self.name, wording.say("期权快照格式无法核对"))
                quoted = "failed"
                continue
            for contract_symbol, snapshot in snapshots.items():
                row = self._contract(symbol, contract_symbol, snapshot, metadata, feed)
                if row is None:
                    unread += 1
                    continue
                parts = {
                    name: part if isinstance(part := snapshot.get(name), dict) else {}
                    for name in ("greeks", "latestQuote", "latestTrade", "dailyBar")
                }
                # ``option_chain`` reads a day without a bar as no volume; here nothing is said for it.
                row["volume"] = finite(parts["dailyBar"].get("v"))
                found[contract_symbol] = analysis_contract(
                    row,
                    theta=finite(parts["greeks"].get("theta")),
                    vega=finite(parts["greeks"].get("vega")),
                    rho=finite(parts["greeks"].get("rho")),
                    quote_at=parts["latestQuote"].get("t"),
                    trade_at=parts["latestTrade"].get("t"),
                    bid_size=finite(parts["latestQuote"].get("bs")),
                    ask_size=finite(parts["latestQuote"].get("as")),
                    open_interest_date=metadata.get(contract_symbol, {}).get("open_interest_date"),
                    feed=feed,
                )
        for contract_symbol, terms in metadata.items():  # listed, and nothing quoted for it
            if contract_symbol in found:
                continue
            row = self._contract(symbol, contract_symbol, {}, metadata, None)
            if row is None or terms.get("underlying_symbol") != symbol:
                unread += 1  # a name that cannot be read, or two rows that disagree about one contract
                continue
            row["volume"] = None
            found[contract_symbol] = analysis_contract(
                row, open_interest_date=terms.get("open_interest_date")
            )
        return analysis_answer(
            found.values(),
            complete=quoted == listed == "whole" and not unread,
            issues=[
                *({"limit": ["snapshot_page_limit"], "failed": ["snapshot_failed"]}.get(quoted, [])),
                *({"limit": ["terms_page_limit"], "failed": ["terms_failed"]}.get(listed or "", [])),
                *(["terms_unavailable"] if listed is None else []),
                *(["indicative_quotes"] if "indicative" in used_feeds else []),
                *(["unreadable_contracts"] if unread else []),
            ],
        )

    async def _trading(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        """Pages of a trading-API GET, from whichever of paper and live these keys belong to."""
        pages, _ = await self._trading_paged(path, params)
        return pages

    async def _trading_paged(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        max_pages: int = MAX_PAGES,
        *,
        keep: bool = False,
    ) -> tuple[list[Any], str]:
        """``_trading``, and how the reading of the listing ended (``_paged``)."""
        refused: SourceError | None = None
        for base_url in list(self._trading_urls):
            try:
                pages, whole = await self._paged(
                    f"{base_url}{path}", params or {}, max_pages=max_pages, keep=keep
                )
            except SourceError as error:
                if error.status not in (401, 403, 404):
                    raise
                refused = error
                continue
            self._trading_urls = [base_url]
            return pages, whole
        raise refused or SourceError(self.name, wording.say("没有可用的交易账户接口"))

    async def _option_contracts(self, symbol: str, window: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Read terms and open interest together. A data-only key can still supply the snapshot."""
        contracts, _ = await self._terms(symbol, window)
        return contracts

    async def _terms(
        self, symbol: str, window: dict[str, Any], max_pages: int = MAX_PAGES, *, keep: bool = False
    ) -> tuple[dict[str, dict[str, Any]], str | None]:
        """The contracts of a window by their names, and how the reading of the listing ended
        (``_paged``); None in its place where these keys cannot read the account's side at all."""
        params = {
            **window,
            "underlying_symbols": symbol,
            "status": "active",
            "limit": 10000,
            "show_deliverables": "true",
        }
        try:
            pages, whole = await self._trading_paged("/v2/options/contracts", params, max_pages, keep=keep)
        except SourceError as error:
            if error.status in (401, 403, 404):
                return {}, None  # a data-only key: the snapshot still serves, without terms or open interest
            raise  # a hiccup must not pass for a chain that has no open interest
        contracts: dict[str, dict[str, Any]] = {}
        for page in pages:
            entries = page.get("option_contracts") if isinstance(page, dict) else None
            if keep and not isinstance(entries, list):
                return contracts, "failed"
            for contract in entries or []:
                ticker = contract.get("symbol") if isinstance(contract, dict) else None
                if isinstance(ticker, str) and ticker:
                    # Two conflicting rows cannot prove one contract specification.
                    contracts[ticker] = {} if ticker in contracts else contract
        return contracts, whole

    async def account(self) -> dict[str, Any]:
        """Balances of the account the keys belong to. Raises SourceError when they cannot read one."""
        (payload,) = await self._trading("/v2/account")
        level = finite(payload.get("options_trading_level"))
        return {
            # Which account this is: an order confirmed for one account must never reach another.
            "id": str(payload.get("id") or payload.get("account_number") or ""),
            "number": str(payload.get("account_number") or ""),  # the name the reader knows it by
            "paper": self._trading_urls[0] == PAPER_URL,
            "equity": finite(payload.get("equity")),
            "last_equity": finite(payload.get("last_equity")),
            "cash": finite(payload.get("cash")),
            "buying_power": finite(payload.get("buying_power")),
            # What may be borrowed to hold overnight (twice the excess over the margin required, at
            # most): the only buying power outside the regular session, the night's included.
            "overnight_buying_power": finite(payload.get("regt_buying_power")),
            "currency": payload.get("currency") or "USD",
            # What the broker lets this account do with options, and with how much. A margin account's
            # cash can be negative while it may still buy a put, so neither figure above says this.
            "options_level": None if level is None else int(level),
            "options_buying_power": finite(payload.get("options_buying_power")),
            # What the broker requires the equity to stay above, and 1 for a cash account: what an
            # analysis needs to know before it plans to carry a position to an exercise.
            "maintenance_margin": finite(payload.get("maintenance_margin")),
            "margin_multiplier": finite(payload.get("multiplier")),
        }

    async def positions(self) -> list[dict[str, Any]]:
        """Open stock positions; shares are negative for a short.

        The options the account holds come in the same answer and are kept for ``held_options``.
        """
        (payload,) = await self._trading("/v2/positions")
        positions, options = [], []
        if not isinstance(payload, list):
            raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
        for row in payload:
            if not isinstance(row, dict) or not row.get("asset_class") or not row.get("symbol"):
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            shares, cost = finite(row.get("qty")), finite(row.get("avg_entry_price"))
            listed = OCC_SYMBOL.match(str(row.get("symbol") or ""))
            if row.get("asset_class") in ("us_equity", "us_option") and shares is None:
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            if row.get("asset_class") == "us_option" and listed and shares:
                underlying, year, month, day, kind, strike = listed.groups()
                options.append(
                    {
                        "underlying": underlying,
                        "contract": row["symbol"],
                        "kind": "call" if kind == "C" else "put",
                        "strike": int(strike) / 1000,
                        "expiry": f"20{year}-{month}-{day}",
                        # Sold short when either the side or the sign says so: a short taken for a long
                        # would be counted as protection the account does not have.
                        "contracts": -abs(shares)
                        if row.get("side") == "short" or shares < 0
                        else abs(shares),
                        # Contracts no open order has laid claim to, signed like ``contracts``.
                        "available": _signed(row.get("qty_available"), like=shares, short=row.get("side")),
                        "cost": cost,  # per share of the underlying, as an option is quoted
                        "price": finite(row.get("current_price")),
                        "market_value": finite(row.get("market_value")),
                        "unrealised_pl": finite(row.get("unrealized_pl")),
                    }
                )
            if row.get("asset_class") != "us_equity" or not shares:
                continue
            gain, day_change = finite(row.get("unrealized_plpc")), finite(row.get("change_today"))
            positions.append(
                {
                    "symbol": row["symbol"],
                    "shares": -abs(shares) if row.get("side") == "short" else abs(shares),
                    # Shares not already committed to an open order, where Alpaca reports it.
                    "available": finite(row.get("qty_available")),
                    "cost_basis": cost,
                    "price": finite(row.get("current_price")),
                    "market_value": finite(row.get("market_value")),
                    "unrealised_pl": finite(row.get("unrealized_pl")),
                    "unrealised_pct": None if gain is None else gain * 100,
                    "day_change_pct": None if day_change is None else day_change * 100,
                }
            )
        self._held_options = options
        return positions

    def held_options(self) -> list[dict[str, Any]]:
        """The option positions seen when positions were last read: what is held, never what is working."""
        return list(self._held_options)

    async def option_events(self, underlying: str, expiry: str) -> list[dict[str, Any]]:
        """What the account's own record says became of the options on ``underlying`` that expired
        on ``expiry``: each ``{kind, option, strike, expiry, contracts, on}``, ``kind`` being
        expired, exercised or assigned. Read from the account's activities, oldest first, and
        only what names such a contract outright: a row that cannot be read says nothing.
        """
        since = (date.fromisoformat(expiry) - timedelta(days=1)).isoformat()
        query = {
            "activity_types": ",".join(OPTION_EVENTS),
            "after": since,
            "direction": "asc",
            "page_size": 100,
        }
        activities = []
        for _ in range(MAX_PAGES):
            (page,) = await self._trading("/v2/account/activities", query)
            if not isinstance(page, list):
                return []
            activities.extend(page)
            if len(page) < query["page_size"]:
                break
            if not page[-1].get("id") or page[-1]["id"] == query.get("page_token"):
                return []
            query["page_token"] = page[-1]["id"]
        found, seen = [], set()
        for row in activities:
            listed = OCC_SYMBOL.match(str(row.get("symbol") or ""))
            kind, contracts = OPTION_EVENTS.get(str(row.get("activity_type"))), finite(row.get("qty"))
            identity = row.get("id")
            if not listed or not kind or not contracts or not identity or identity in seen:
                continue
            name, year, month, day, right, strike = listed.groups()
            if name != underlying or f"20{year}-{month}-{day}" != expiry:
                continue
            # A pending activity, an early exercise or the expiry of a short option is
            # not proof that a long contract held at its expiry bell has been settled.
            if row.get("status") != "executed" or str(row.get("date") or "")[:10] < expiry:
                continue
            if kind != "assigned" and contracts >= 0:
                continue
            seen.add(identity)
            found.append(
                {
                    "kind": kind,
                    "option": "call" if right == "C" else "put",
                    "strike": int(strike) / 1000,
                    "expiry": expiry,
                    "contracts": abs(contracts),
                    "on": row.get("date"),
                }
            )
        return found

    async def settlement_sales(self, symbol: str, since: str) -> float | None:
        """Net equity sales since the recorded balance. Only a complete fill history is evidence."""
        query = {"after": since, "direction": "asc", "page_size": FILL_PAGE}
        sold = 0.0
        seen = set()
        for _ in range(MAX_PAGES):
            (rows,) = await self._trading("/v2/account/activities/FILL", query)
            if not isinstance(rows, list):
                return None
            for row in rows:
                if not row.get("symbol") or not row.get("id") or row["id"] in seen:
                    return None
                seen.add(row["id"])
                if row["symbol"] == symbol:
                    qty = finite(row.get("qty"))
                    if qty is None or qty <= 0 or row.get("side") not in ("buy", "sell", "sell_short"):
                        return None
                    sold += -qty if row["side"] == "buy" else qty
            if len(rows) < FILL_PAGE:
                return sold
            query["page_token"] = rows[-1]["id"]
        return None

    async def history(self, period: str) -> list[dict[str, Any]]:
        """What the account was worth at each close, oldest first. Alpaca calls a year 1A."""
        period = "1A" if period == "1Y" else period
        (payload,) = await self._trading(
            "/v2/account/portfolio/history", {"period": period, "timeframe": "1D"}
        )
        return [
            {"day": datetime.fromtimestamp(moment, MARKET_TZ).date().isoformat(), "equity": worth}
            for moment, equity in zip(
                payload.get("timestamp") or [], payload.get("equity") or [], strict=False
            )
            if (worth := finite(equity))  # a day before the account was funded is reported as nothing
        ]

    async def fills(self, known: str = "", pages: int = 10) -> list[dict[str, Any]]:
        """The account's executions, newest first, back to the one called ``known`` or for ``pages`` pages.

        One execution is one buy or sale at one price: an order filled in pieces is several of them.
        Every kind of asset is in the list; a caller after one stock picks it out by its symbol.
        """
        found: list[dict[str, Any]] = []
        query: dict[str, Any] = {"direction": "desc", "page_size": FILL_PAGE}
        for _ in range(pages):
            (page,) = await self._trading("/v2/account/activities/FILL", query)
            for row in page:
                if row.get("id") == known:
                    return found
                shares, price = finite(row.get("qty")), finite(row.get("price"))
                if row.get("id") and row.get("transaction_time") and shares and price:
                    found.append(
                        {
                            "id": row["id"],
                            "at": row["transaction_time"],
                            "symbol": row.get("symbol"),
                            "side": "buy" if row.get("side") == "buy" else "sell",  # a short sale is a sale
                            "shares": abs(shares),
                            "price": price,
                            "order_id": row.get("order_id"),
                        }
                    )
            if len(page) < FILL_PAGE:
                break
            query["page_token"] = page[-1]["id"]  # the next page starts after the last one seen
        return found

    # --- orders: the only requests in this module that change anything -----------------

    async def _write(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """One attempt, never retried: an order that may have arrived must not be sent a second time."""
        if len(self._trading_urls) > 1:
            await self.account()  # settles whether these keys belong to the paper or the live API
        response = await self._http.request(
            method,
            f"{self._trading_urls[0]}{path}",
            source=self.name,
            attempts=1,
            headers=self._headers,
            json=body,
            follow_redirects=False,  # an order is never re-sent to wherever a redirect points
        )
        if not 200 <= response.status_code < 300:
            try:
                reason = response.json().get("message") or response.text
            except ValueError:
                reason = response.text
            detail = " ".join(str(reason).split())[:200]
            said = wording.say("{detail}（HTTP {status}）", detail=detail, status=response.status_code)
            raise SourceError(self.name, said, response.status_code)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:  # accepted, perhaps, but nobody can read the answer
            raise SourceError(
                self.name, wording.say("答复无法识别（HTTP {status}）", status=response.status_code)
            ) from None

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one order. ``request`` carries a ``client_order_id``, which makes the outcome checkable.

        A ``SourceError`` that is ``refused`` or ``undelivered`` means nothing was placed. Any other
        means nobody knows: Alpaca is explicit that not finding the order straight afterwards does
        not prove it failed, so that case stays unknown and is never reported as safe to resend.

        The request is in Alpaca's own words and goes as it is, whatever its class: a plain order,
        a buy with its exits (``bracket``, ``oto``), or a holding's two exits as one order (``oco``).
        The last is worded as Alpaca documents it and was taken so by its paper API (2026-12-01):
        it comes back as the target's limit order with the stop, ``held``, as its one leg. In the
        regular session either end takes another price (each replacement a new id), and when the
        target fills Alpaca cancels the stop (paper API, 2026-12-02).
        """
        return await self._placed("POST", "/v2/orders", request)

    async def replace_order(self, order_id: str, change: dict[str, Any]) -> dict[str, Any]:
        """Ask for a working order to be replaced by one with other prices; errors mean what they do above.

        ``change`` carries the ``client_order_id`` the replacement will go by. Being accepted is not
        yet being done: if the order fills first, Alpaca rejects the replacement and the fill stands.
        The account stream says which it was.
        """
        return await self._placed("PATCH", f"/v2/orders/{uuid.UUID(order_id)}", change)

    async def _placed(self, method: str, path: str, request: dict[str, Any]) -> dict[str, Any]:
        """One write that brings an order into being under ``request["client_order_id"]``."""
        try:
            placed = await self._write(method, path, request)
            if not isinstance(placed, dict) or not placed.get("id"):
                raise SourceError(
                    self.name, wording.say("券商的答复无法识别")
                )  # accepted, perhaps, but unreadable
            return _order(placed)
        except SourceError as error:
            if error.undelivered:
                raise SourceError(
                    self.name, wording.say("没有连上 Alpaca，订单没有发出"), undelivered=True
                ) from error
            # Only a 4xx is the broker saying no. A timeout, a redirect or any 5xx - a gateway that
            # gave up waiting included - may have come after the order was accepted.
            if error.refused:
                raise  # a clear refusal: nothing was placed
            # No answer came back. Ask once whether the order exists before telling the reader anything.
            try:
                found = await self.find_order(request["client_order_id"])
            except SourceError:
                found = None
            if found is None:
                raise SourceError(self.name, wording.say("提交后没有收到答复")) from error
            return found

    async def submit_option_order(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one order in listed options; it is answered, and its errors mean, what ``submit_order``'s do.

        One leg goes as an order for that contract. Two go as one multi-leg order, which fills as a
        whole or not at all, at one net price: positive is paid, negative received. Every leg says
        whether it opens or closes a position, so that Alpaca refuses one that would do the other.
        """
        legs = [
            {
                "symbol": leg["contract"],
                "side": leg["side"],
                "position_intent": f"{leg['side']}_to_{leg['intent']}",
            }
            for leg in request["legs"]
        ]
        order = {
            key: request[key] for key in ("qty", "type", "limit_price", "time_in_force", "client_order_id")
        }
        if len(legs) == 1:
            order |= legs[0]
        else:
            order |= {"order_class": "mleg", "legs": [leg | {"ratio_qty": "1"} for leg in legs]}
        return await self._placed("POST", "/v2/orders", order)

    async def open_option_orders(self, underlying: str) -> list[dict[str, Any]]:
        """Orders in one stock's options that are still working, newest first.

        Alpaca files an option order under its contract, and a multi-leg one under no symbol at all,
        so asking for a stock's orders by its symbol returns none of these: every open order is read
        and the stock's are picked out by what their contracts say.
        """
        (rows,) = await self._trading(
            "/v2/orders", {"status": "open", "limit": 500, "direction": "desc", "nested": "true"}
        )
        working = []
        for row in rows:
            if row.get("status") in FINISHED:
                continue
            legs = [_option_leg(leg) for leg in (row.get("legs") or [row])]
            if all(leg is not None and leg["underlying"] == underlying for leg in legs):
                working.append(
                    {
                        "id": row["id"],
                        "client_order_id": row.get("client_order_id"),
                        "underlying": underlying,
                        "status": row.get("status"),
                        "contracts": finite(row.get("qty")),
                        "filled": finite(row.get("filled_qty")) or 0.0,
                        "limit_price": finite(row.get("limit_price")),
                        "time_in_force": row.get("time_in_force"),
                        "submitted_at": row.get("submitted_at") or row.get("created_at"),
                        "legs": legs,
                    }
                )
        return working

    async def option_quotes(self, contracts: list[str]) -> dict[str, dict[str, Any]]:
        """The bid and ask of each contract as they stand right now, on the feed the chain is read on."""
        if not contracts:
            return {}
        payload = await self._get(
            f"{DATA_URL}/v1beta1/options/quotes/latest", {"symbols": ",".join(contracts)}, self._chain_shapes
        )
        books = payload.get("quotes") if isinstance(payload, dict) else None
        if not isinstance(books, dict):
            raise SourceError(self.name, wording.say("期权报价格式无法核对"))
        return {
            contract: {"bid": finite(book.get("bp")), "ask": finite(book.get("ap")), "as_of": book.get("t")}
            for contract, book in books.items()
            if isinstance(book, dict)
        }

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        """The order we sent under this id, or None when Alpaca has no such order (yet). Read-only."""
        if len(self._trading_urls) > 1:
            await self.account()  # settle paper or live first, so that "not found" can only mean that
        try:
            (found,) = await self._trading(
                "/v2/orders:by_client_order_id", {"client_order_id": client_order_id}
            )
        except SourceError as missing:
            if missing.status == 404:
                return None
            raise
        # A missing cumulative quantity cannot prove zero execution on a terminal receipt.
        return _order(found) | {"filled": finite(found.get("filled_qty"))}

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Orders still working for one symbol, newest first; with no symbol, for every one.

        Exits attached to an entry that is itself still working are nested under it. Once the entry
        has filled, its exits are orders in their own right and are listed as such. Both the nested
        and the flat listing are read, so that holds whichever of the two Alpaca reports them in.
        A holding's two exits sent as one order (``oco``) stay one: Alpaca nests the stop under the
        target's limit order, and that is how they are handed on. (Listed flat, its paper API showed
        the target alone while the stop was held.)
        """
        query = {"status": "open", "limit": 100, "direction": "desc"} | (
            {"symbols": symbol} if symbol else {}
        )
        (nested,) = await self._trading("/v2/orders", {**query, "nested": "true"})
        (flat,) = await self._trading("/v2/orders", query)
        working: list[dict[str, Any]] = []
        listed: set[Any] = set()
        for row in nested:
            legs = row.get("legs") or []
            listed.update(order.get("id") for order in (row, *legs))
            if row.get("status") in FINISHED:  # the entry is done: what remains are its live exits
                working += [{**leg, "legs": []} for leg in legs if leg.get("status") not in FINISHED]
            else:
                working.append(row)
        working += [row for row in flat if row.get("id") not in listed and row.get("status") not in FINISHED]
        return [_order(row) for row in working]

    async def clock(self) -> dict[str, Any]:
        """Whether the regular session is open right now, and when it next opens, as the broker has it."""
        (payload,) = await self._trading("/v2/clock")
        if not isinstance(payload, dict) or not isinstance(payload.get("is_open"), bool):
            raise SourceError(self.name, wording.say("读不到 Alpaca 的交易时钟"))
        return {"open": payload["is_open"], "next_open": payload.get("next_open")}

    async def night_session(self) -> bool:
        """Whether a night session is on right now, as the broker's own clock has it.

        A broker that has this takes its extended-hours limit orders at night as well (above). The
        hours are the calendar's to know; which nights have a session - none before a holiday - is
        this clock's (``/v3/clock``). It is asked of the night venue, whose session is its ``core``
        phase, and of the exchange, whose night is its ``overnight`` phase, and either saying so
        is enough: for the first hour, while the exchanges pause, the venue alone trades. Anything
        else - no answer, another shape, a phase it does not name - is not a night session: nobody
        acts on a night the broker did not vouch for.
        """
        try:
            (payload,) = await self._trading("/v3/clock", {"markets": NIGHT_MARKETS})
        except (SourceError, ValueError):
            return False
        clocks = payload.get("clocks") if isinstance(payload, dict) else None
        if not isinstance(clocks, list):
            return False
        for clock in clocks:
            if not isinstance(clock, dict):
                continue
            market = clock.get("market") if isinstance(clock.get("market"), dict) else {}
            at_the_venue = market.get("acronym") == NIGHT_VENUE and clock.get("phase") == "core"
            if at_the_venue or clock.get("phase") == "overnight":
                return True
        return False

    async def night_tradable(self, symbol: str) -> bool:
        """Whether the broker lists ``symbol`` as one that trades in the night session and is not
        halted there, read now (``/v2/assets``).

        An order for a stock that is halted at night is accepted all the same and held for a later
        session, so the answer has to be had before one is sent on the strength of a night's book.
        Alpaca's 24/5 page names two marks, ``overnight_tradable`` and ``overnight_halted``; its
        reference lists an asset's marks under ``attributes``. Either way of saying it is read,
        and nothing else is taken for a yes: an asset that could not be read, or says neither,
        does not trade at night as far as this goes.
        """
        if not re.fullmatch(r"[A-Z][A-Z.]{0,9}", symbol):  # only a ticker reaches the URL
            return False
        try:
            (asset,) = await self._trading(f"/v2/assets/{symbol}")
        except (SourceError, ValueError):
            return False
        if not isinstance(asset, dict) or asset.get("tradable") is False:
            return False
        marks = asset.get("attributes") if isinstance(asset.get("attributes"), list) else []
        listed = asset.get("overnight_tradable") is True or "overnight_tradable" in marks
        halted = asset.get("overnight_halted") is True or "overnight_halted" in marks
        return listed and not halted

    async def cancel_order(self, order_id: str) -> None:
        await self._write("DELETE", f"/v2/orders/{uuid.UUID(order_id)}")

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 10) -> list[dict[str, Any]]:
        params = {
            "symbols": ",".join(symbols),
            "start": iso(since),
            "sort": "desc",
            "limit": 50,
            "include_content": "true",
            "exclude_contentless": "false",
        }
        wanted = set(symbols)
        articles = []
        for page in await self._pages(f"{DATA_URL}/v1beta1/news", params, max_pages=max_pages):
            for row in page.get("news") or []:
                if article := _news_article(row, wanted):
                    articles.append(article)
        return articles

    @property
    def news_streaming(self) -> dict[str, Any]:
        """Current news connection state and the symbols last confirmed by Alpaca."""
        status = self._news.status
        return {
            "state": status["state"],
            "detail": status["detail"],
            "since": status["since"],
            "subscribed": status["subscribed"][:],
        }

    async def news_events(
        self,
        following: Callable[[], Iterable[str]],
        *,
        on_subscribed: Callable[[list[str]], None] | None = None,
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        """Yield watched news with historical IDs; call on_subscribed once per confirmed connection."""
        async with contextlib.aclosing(self._news.events(following, on_subscribed=on_subscribed)) as batches:
            async for batch in batches:
                wanted = set(following()) - {"*"}
                articles = [article for row in batch if (article := _news_article(row, wanted))]
                if articles:
                    yield articles


def _news_article(row: Any, wanted: set[str]) -> dict[str, Any] | None:
    """Normalize the shared REST and streaming article schema, skipping unusable rows."""
    if not isinstance(row, dict):
        return None
    article_id, headline, created_at = row.get("id"), row.get("headline"), row.get("created_at")
    symbols = row.get("symbols")
    if (
        (type(article_id) is not int and not (isinstance(article_id, str) and article_id.strip()))
        or not isinstance(headline, str)
        or not headline.strip()
        or not isinstance(created_at, str)
        or not isinstance(symbols, list)
    ):
        return None
    tagged = [symbol for symbol in symbols if isinstance(symbol, str) and symbol in wanted]
    if not tagged:
        return None
    try:
        published = iso(parse_iso(created_at))
    except (ValueError, OverflowError):
        return None
    source, summary, content, url = (row.get(key) for key in ("source", "summary", "content", "url"))
    return {
        "uid": f"alpaca:{article_id}",
        "source": "alpaca",
        "publisher": source.title() if isinstance(source, str) and source else "Benzinga",
        "title": headline.strip(),
        "summary": html_to_text(summary, 600) if isinstance(summary, str) else "",
        "content": article_text(content, headline) if isinstance(content, str) else "",
        "url": url if isinstance(url, str) else "",
        "published_at": published,
        "symbols": tagged,
    }


def _filed(event: dict[str, Any]) -> dict[str, Any]:
    """An account event with its order filed under the stock it is about.

    Alpaca names an option order by its contract and a multi-leg one by nothing at all, while whoever
    listens is watching a stock: its page must hear of an order in its options as it does of one in
    its shares.
    """
    order = event.get("order")
    legs = [leg for leg in ((order.get("legs") or [order]) if isinstance(order, dict) else []) if leg]
    listed = OCC_SYMBOL.match(str(legs[0].get("symbol") or "")) if legs else None
    if not listed or legs[0].get("asset_class") != "us_option":
        return event
    return event | {"order": order | {"symbol": listed.group(1)}}


def _signed(value: Any, *, like: float, short: Any) -> float | None:
    """A count Alpaca gives beside a position, with the sign that position is shown with here."""
    count = finite(value)
    if count is None:
        return None
    return -abs(count) if short == "short" or like < 0 else abs(count)


def _option_leg(row: dict[str, Any]) -> dict[str, Any] | None:
    """One leg of an option order - or the order itself, when it has one leg - as the dashboard words it."""
    listed = OCC_SYMBOL.match(str(row.get("symbol") or ""))
    side, _, intent = str(row.get("position_intent") or "").partition("_to_")
    if not listed or row.get("asset_class") != "us_option" or intent not in ("open", "close"):
        return None
    underlying, year, month, day, kind, strike = listed.groups()
    return {
        "contract": row["symbol"],
        "underlying": underlying,
        "kind": "call" if kind == "C" else "put",
        "strike": int(strike) / 1000,
        "expiry": f"20{year}-{month}-{day}",
        "side": side if side in ("buy", "sell") else row.get("side"),
        "intent": intent,
    }


def _sip_ns(value: str) -> int:
    """Keep nanosecond ordering, including a quote and print in the same microsecond."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", value)
    if not match:
        raise ValueError("SIP timestamp")
    whole, fraction, zone = match.groups()
    return int(parse_iso(whole + zone).timestamp()) * 10**9 + int((fraction or "").ljust(9, "0"))


def _order(row: dict[str, Any]) -> dict[str, Any]:
    """An Alpaca order as the dashboard shows it."""
    return {
        "id": row["id"],
        "client_order_id": row.get("client_order_id"),
        "symbol": row.get("symbol"),
        "side": row.get("side"),
        "type": row.get("type") or row.get("order_type"),
        "status": row.get("status"),
        "shares": finite(row.get("qty")),
        "filled": finite(row.get("filled_qty")) or 0.0,
        "limit_price": finite(row.get("limit_price")),
        "stop_price": finite(row.get("stop_price")),
        "time_in_force": row.get("time_in_force"),
        "extended_hours": bool(row.get("extended_hours")),
        "order_class": row.get("order_class") or "simple",
        "submitted_at": row.get("submitted_at") or row.get("created_at"),
        **({"filled_at": row["filled_at"]} if row.get("filled_at") else {}),
        "legs": [_order(leg) for leg in row.get("legs") or []],
    }
