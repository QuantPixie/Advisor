"""Read-only chart feeds. No quote, planner, replay, or account callbacks.

Finnhub permits one socket per key. Its optional subscription to company news uses
the same connection and a distinct message type. Only requested news is yielded.

Finnhub /docs/api#websocket-trades, Tradier /brokerage-api/streaming/websocket-market-data-streaming,
Intrinio's v2 equities channel and FMP /developer/docs/websocket-api (Legacy) send trades.
Tiingo /documentation/websockets/equity-realtime-stock-data sends reference prices. Twelve Data
/docs/websocket sends prices (day_volume isn't trade size). Massive /docs/websocket/stocks/aggregates-
per-second sends replaceable seconds. EODHD /financial-apis/new-real-time-data-api-websockets and
moomoo /api/quote/push/data-format send replacement snapshots of one minute.

All of these are provisional until the history request at the interval boundary. In particular
none of these venues inherits Alpaca's condition codes, bar rules or authority over plan steps.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import aclosing
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from websockets.exceptions import InvalidStatus, WebSocketException

from ..util import finite
from . import SourceError
from .stream import Pushed
from .wire import socket

MAX_SYMBOLS = {"finnhub": 50, "moomoo": 400, "eodhd": 50, "tradestation": 20, "tastytrade": 100}
SYMBOL = re.compile(r"[A-Z][A-Z0-9.-]{0,14}")
URLS = {
    "finnhub": "wss://ws.finnhub.io",
    "fmp": "wss://websockets.financialmodelingprep.com",
    "twelvedata": "wss://ws.twelvedata.com/v1/quotes/price",
    "eodhd": "wss://ws.eodhistoricaldata.com/ws/us-candles",
    "tiingo": "wss://api.tiingo.com/equity/intraday",
    "massive": "wss://socket.massive.com/stocks",
    "moomoo": "wss://webapi-quote.moomoo.com/ws",
    "tradier": "wss://ws.tradier.com/v1/markets/events",
}
CANDLE_FIELDS = ["eventType", "eventSymbol", "time", "open", "high", "low", "close", "volume"]
KEY_PARAM = {"finnhub": "token", "twelvedata": "apikey", "eodhd": "api_token"}


class _Refused(Exception):
    """Only the state escapes the socket. Provider errors may contain private material."""


def _positive(value: Any) -> float | None:
    try:
        number = finite(value) if type(value) in (int, float, str) else None
    except OverflowError:
        return None
    return number if number and number > 0 else None


class _Minutes:
    """Accumulate trades, replace revisions, and publish complete snapshots at most once per second."""

    def __init__(self, names: dict[str, str]) -> None:
        self.names = names
        self.bars: dict[tuple[str, int], list[Any]] = {}
        self.times: dict[tuple[str, int], tuple[float, float]] = {}
        self.seconds: dict[tuple[str, int], dict[int, list[float]]] = {}
        self.changed: set[tuple[str, int]] = set()
        self.last_seq: dict[str, int] = {}
        self.reset: set[str] = set()
        self.restart: dict[str, float] = {}

    def _broken_trade(self, symbol: Any) -> None:
        """A break without an execution id cannot safely be subtracted from an aggregate."""
        name = self.names.get(str(symbol).upper())
        if not name:
            return
        for key in [pair for pair in self.bars if pair[0] == name]:
            self.bars.pop(key)
            self.times.pop(key, None)
            self.changed.discard(key)
        self.reset.add(name)
        self.restart[name] = time.time()

    def put(
        self,
        symbol: Any,
        stamp: Any,
        close: Any,
        size: Any,
        *,
        prices: bool = False,
        ohl: tuple[Any, ...] = (),
        second: bool = False,
        seq: Any = None,
    ) -> None:
        """stamp is epoch ms. Delayed feeds cannot be relabelled as the current minute."""
        name = self.names.get(str(symbol).upper())
        at, price, volume = _positive(stamp), _positive(close), _positive(size)
        if not name or name in self.reset or not at or not price or (volume is None and not prices):
            return
        if not -150 <= at / 1000 - time.time() <= 10:
            return
        key = (name, int(at // 60000) * 60)
        if ohl:
            op, hi, lo = (_positive(v) for v in ohl)
            if not op or not hi or not lo or lo > min(op, price) or hi < max(op, price):
                return
            bar = [op, hi, lo, price, volume]
            if second:  # Massive seconds can be redelivered. Replacing one must not add its volume twice.
                pieces = self.seconds.setdefault(key, {})
                pieces[int(at // 1000)] = bar
                bar = [
                    pieces[min(pieces)][0],
                    max(r[1] for r in pieces.values()),
                    min(r[2] for r in pieces.values()),
                    pieces[max(pieces)][3],
                    sum(r[4] for r in pieces.values()),
                ]
            self.bars[key] = bar
        else:
            if type(seq) is int:
                if seq <= self.last_seq.get(name, -1):
                    return
                self.last_seq[name] = seq
            first, last = self.times.get(key, (at, at))
            row = self.bars.setdefault(key, [price, price, price, price, None if prices else 0])
            if at < first:
                row[0] = price
            if at >= last:
                row[3] = price
            row[1], row[2] = max(row[1], price), min(row[2], price)
            if not prices:
                row[4] += volume
            self.times[key] = min(at, first), max(at, last)
        self.changed.add(key)

    def accept(self, name: str, msg: dict[str, Any]) -> None:
        data = msg.get("data")
        if name == "finnhub" and msg.get("type") == "trade" and isinstance(data, list):
            for trade in data:
                if isinstance(trade, dict):
                    self.put(trade.get("s"), trade.get("t"), trade.get("p"), trade.get("v"))
        elif name == "fmp":
            if msg.get("type") == "B":
                self._broken_trade(msg.get("s"))
            elif msg.get("type") == "T" and (ns := _positive(msg.get("t"))):
                self.put(msg.get("s"), ns / 1_000_000, msg.get("lp"), msg.get("ls"))
        elif name == "tradier" and msg.get("type") == "timesale":
            if msg.get("cancel") or msg.get("correction"):
                self._broken_trade(msg.get("symbol"))
            else:
                self.put(
                    msg.get("symbol"), msg.get("date"), msg.get("last"), msg.get("size"), seq=msg.get("seq")
                )
        elif name == "tiingo" and msg.get("messageType") == "A" and isinstance(data, list):
            if msg.get("service") == "cons" and len(data) == 3:
                try:
                    moment = datetime.fromisoformat(data[0])
                    if moment.tzinfo:
                        self.put(data[1], moment.timestamp() * 1000, data[2], None, prices=True)
                except (TypeError, ValueError, OverflowError):
                    return
        elif name == "tastytrade" and msg.get("type") == "FEED_DATA" and msg.get("channel") == 3:
            # DXLink COMPACT groups one or more full rows under an event-type label.
            if not isinstance(data, list) or not data or data[0] != "Candle":
                return
            width = len(CANDLE_FIELDS)
            for group in data[1:]:
                if not isinstance(group, list) or len(group) % width:
                    continue
                for at in range(0, len(group), width):
                    kind, code, stamp, op, hi, lo, close, volume = group[at : at + width]
                    if kind != "Candle" or not isinstance(code, str) or not code.endswith(("{=1m}", "{=m}")):
                        continue
                    self.put(code.split("{", 1)[0], stamp, close, volume, ohl=(op, hi, lo))
        elif name == "tradestation" and msg.get("IsRealtime") is True:
            # TradeStation timestamps the end of the bar. An update replaces the same minute.
            try:
                end = datetime.fromisoformat(msg["TimeStamp"])
                if end.tzinfo:
                    self.put(
                        msg.get("symbol"),
                        (end.timestamp() - 60) * 1000,
                        msg.get("Close"),
                        msg.get("TotalVolume"),
                        ohl=(msg.get("Open"), msg.get("High"), msg.get("Low")),
                    )
            except (TypeError, KeyError, ValueError, OverflowError):
                return
        elif name == "twelvedata" and msg.get("event") == "price":
            if stamp := _positive(msg.get("timestamp")):
                self.put(msg.get("symbol"), stamp * 1000, msg.get("price"), None, prices=True)
        elif name == "massive" and msg.get("ev") == "A":
            self.put(
                msg.get("sym"),
                msg.get("s"),
                msg.get("c"),
                msg.get("dv", msg.get("v")),
                ohl=(msg.get("o"), msg.get("h"), msg.get("l")),
                second=True,
            )
        elif name == "eodhd" and msg.get("i") == "1m":
            self.put(
                msg.get("s"),
                msg.get("t"),
                msg.get("c"),
                msg.get("v"),
                ohl=(msg.get("o"), msg.get("h"), msg.get("l")),
            )
        elif name == "moomoo" and msg.get("type") == "KLINE" and isinstance(data, dict):
            if data.get("period") != "1m" or data.get("adjust") != "none":
                return
            for row in data.get("kl_list") or []:
                if isinstance(row, dict):
                    self.put(
                        msg.get("symbol"),
                        row.get("time_ms"),
                        row.get("close_price"),
                        row.get("volume"),
                        ohl=(row.get("open_price"), row.get("high_price"), row.get("low_price")),
                    )

    def take(self, since: float) -> Pushed:
        out = Pushed()
        out.since.update(dict.fromkeys(self.reset, 0.0))
        self.reset.clear()
        for name, minute in sorted(self.changed):
            out.built.setdefault(name, {})[minute] = self.bars[name, minute].copy()
            out.since[name] = self.restart.get(name, since)
        self.changed.clear()
        for key in list(self.bars):
            if key[1] < time.time() - 180:
                self.bars.pop(key)
                self.times.pop(key, None)
                self.seconds.pop(key, None)
        return out


def _messages(raw: str | bytes) -> list[dict[str, Any]]:
    answer = json.loads(raw)
    return [item for item in (answer if isinstance(answer, list) else [answer]) if isinstance(item, dict)]


class ChartWire:
    """One selected, optional chart connection per service. Never send a wildcard or infer fills."""

    def __init__(self, source: Any, key: str) -> None:
        self.source, self.name = source, source.name
        self._key = key
        self.status: dict[str, Any] = {"state": "off", "symbols": 0, "unavailable": 0}
        self.news_status: dict[str, Any] = {"state": "off"}

    def _symbols(self, following: Callable[[], Iterable[str]]) -> dict[str, str]:
        requested = list(dict.fromkeys(s for s in following() if isinstance(s, str)))
        symbols = [s for s in requested if SYMBOL.fullmatch(s)]
        self.status["invalid"] = len(requested) - len(symbols)
        limit = MAX_SYMBOLS.get(self.name, 500)
        self.status["over_limit"] = max(0, len(symbols) - limit)
        return {
            ("US." + s if self.name == "moomoo" else s.replace(".", "-") if self.name == "tiingo" else s): s
            for s in symbols[:limit]
        }

    @staticmethod
    async def _dxlink(ws: Any, names: list[str], token: str) -> None:
        """One subscribed minute per equity. Keep quote and account credentials apart.
        https://developer.tastytrade.com/docs/guides/stream-market-data/
        https://developer.tastytrade.com/docs/concepts/streaming/
        """

        async def exchange(request: dict[str, Any], expected: str) -> dict[str, Any]:
            await ws.send(json.dumps(request))
            while True:
                for reply in _messages(await ws.recv()):
                    kind = reply.get("type")
                    if kind in ("ERROR", "CHANNEL_CLOSED"):
                        raise _Refused
                    if kind == expected and reply.get("channel") == request["channel"]:
                        return reply

        state = await exchange(
            {
                "type": "SETUP",
                "channel": 0,
                "version": "0.1-DXF-JS/0.3.0",
                "keepaliveTimeout": 60,
                "acceptKeepaliveTimeout": 60,
            },
            "AUTH_STATE",
        )
        if state.get("state") != "UNAUTHORIZED":
            raise _Refused
        authorized = await exchange({"type": "AUTH", "channel": 0, "token": token}, "AUTH_STATE")
        if authorized.get("state") != "AUTHORIZED":
            raise _Refused
        await exchange(
            {"type": "CHANNEL_REQUEST", "channel": 3, "service": "FEED", "parameters": {"contract": "AUTO"}},
            "CHANNEL_OPENED",
        )
        configured = await exchange(
            {
                "type": "FEED_SETUP",
                "channel": 3,
                "acceptAggregationPeriod": 1,
                "acceptDataFormat": "COMPACT",
                "acceptEventFields": {"Candle": CANDLE_FIELDS},
            },
            "FEED_CONFIG",
        )
        fields = configured.get("eventFields")
        if configured.get("dataFormat", "COMPACT") != "COMPACT" or (
            fields is not None and (not isinstance(fields, dict) or fields.get("Candle") != CANDLE_FIELDS)
        ):
            raise _Refused
        start = int(time.time() // 60) * 60_000
        await ws.send(
            json.dumps(
                {
                    "type": "FEED_SUBSCRIPTION",
                    "channel": 3,
                    "add": [
                        {"type": "Candle", "symbol": symbol + "{=1m}", "fromTime": start} for symbol in names
                    ],
                }
            )
        )

    async def _subscribe(self, ws: Any, names: list[str], session: str) -> str | None:
        async def send(payload: dict[str, Any]) -> None:
            await ws.send(json.dumps(payload))

        if self.name == "intrinio":
            for symbol in names:
                await ws.send(b"J\x01" + symbol.encode("ascii"))  # trades only, no lobby
        elif self.name == "fmp":
            await send({"event": "login", "data": {"apiKey": self._key}})
            replies = _messages(await ws.recv())
            if not any(row.get("event") == "login" and row.get("status") == 200 for row in replies):
                raise _Refused
            await send({"event": "subscribe", "data": {"ticker": [s.lower() for s in names]}})
        elif self.name == "tastytrade":
            await self._dxlink(ws, names, session)
        elif self.name == "finnhub":
            for symbol in names:
                await send({"type": "subscribe", "symbol": symbol})
        elif self.name == "eodhd":
            reply = _messages(await ws.recv())
            if not any(row.get("status_code") == 200 for row in reply):
                if any(400 <= (finite(row.get("status_code")) or 0) < 500 for row in reply):
                    raise _Refused
                raise OSError("market stream did not authorise the connection")
            await send({"action": "subscribe", "symbols": ",".join(names)})
        elif self.name == "twelvedata":
            await send({"action": "subscribe", "params": {"symbols": ",".join(names)}})
        elif self.name == "tiingo":
            await send(
                {
                    "eventName": "subscribe",
                    "authorization": self._key,
                    "eventData": {"thresholdLevel": 6, "tickers": names},
                }
            )
        elif self.name == "tradier":
            await send({"sessionid": session, "symbols": names, "filter": ["timesale"], "linebreak": False})
        elif self.name == "massive":
            await send({"action": "auth", "params": self._key})
            while True:
                rows = _messages(await ws.recv())
                if any(row.get("status") == "auth_success" for row in rows):
                    break
                if not rows or any(row.get("status") != "connected" for row in rows):
                    raise _Refused
            await send({"action": "subscribe", "params": ",".join(f"A.{s}" for s in names)})
        elif self.name == "moomoo":
            await send(await self.source.push_auth())
            sid = next(
                (msg["session_id"] for msg in _messages(await ws.recv()) if msg.get("session_id")), None
            )
            if not sid:
                raise _Refused
            await send(
                {
                    "action": "subscribe",
                    "id": "chart",
                    "kline": [{"symbol": s, "period": "1m", "adjust": "none"} for s in names],
                }
            )
            return sid
        else:
            raise _Refused
        return None

    def _check(self, msg: dict[str, Any]) -> None:
        if (
            msg.get("type") in ("error", "ERROR", "CHANNEL_CLOSED")
            or msg.get("messageType") == "E"
            or msg.get("status") in ("auth_failed", "not_authorized", "error")
            or msg.get("error")
            or (self.name == "moomoo" and msg.get("code") in (4000, 4001, 4002, 4003, 4004))
            or (self.name == "fmp" and (finite(msg.get("status")) or 0) >= 400)
            or msg.get("ret_code", 0) != 0
            or (finite(msg.get("status_code")) or 0) >= 400
        ):
            raise _Refused
        if msg.get("event") == "subscribe-status" and not msg.get("success"):
            raise _Refused
        skipped = msg.get("skipped") or msg.get("fails")
        if isinstance(skipped, list):
            self.status["unavailable"] += len(skipped)
        if (
            msg.get("success")
            or msg.get("ret_code") == 0
            or msg.get("messageType") == "I"
            or msg.get("status") == "success"
        ) and self.status["state"] == "connected":
            self.status["state"] = "subscribed"

    async def _session(
        self, names: dict[str, str], following: Callable, watched: tuple[str, ...], headlines: Callable
    ) -> AsyncIterator[Pushed | list]:
        url = URLS.get(self.name, "")
        if self.name in KEY_PARAM:
            url += "?" + urlencode({KEY_PARAM[self.name]: self._key})
        if self.name == "massive" and self.source.stock_plan != "advanced":
            raise _Refused
        if self.name == "fmp" and self.source.stream_plan != "ultimate":
            raise _Refused
        session = await self.source.chart_session() if self.name == "tradier" else ""
        options = {}
        if self.name == "intrinio":
            url, headers = await self.source.chart_session()
            options["headers"] = headers
        if self.name == "tastytrade":
            url, session = await self.source.chart_session()
        if not url:
            raise _Refused
        async with socket(url, **options) as ws:
            async with asyncio.timeout(15):
                sid = await self._subscribe(ws, list(names), session)
                for symbol in watched:
                    await ws.send(json.dumps({"type": "subscribe-news", "symbol": symbol}))
            self.status.update(state="connected", symbols=len(names))
            if watched:
                self.news_status.update(state="connected", symbols=len(watched))
            since = time.time()
            minutes = _Minutes(names)
            beat = time.monotonic()
            refreshing = False
            due = beat + 1
            while True:
                if time.monotonic() >= due:
                    batch = minutes.take(since)
                    if batch.built:
                        self.status.update(state="live", last=time.time())
                    yield batch
                    due = time.monotonic() + 1
                    if self._symbols(following) != names or watched != headlines():
                        return  # close before replacing subscriptions, including vendor session IDs
                    if sid:
                        elapsed = time.monotonic() - beat
                        if refreshing and elapsed >= 15:
                            raise TimeoutError
                        if not refreshing and elapsed >= self.source.push_refresh_seconds:
                            await ws.send(json.dumps(await self.source.push_auth(refresh=True)))
                            refreshing, beat = True, time.monotonic()
                    if self.name == "tastytrade" and time.monotonic() - beat >= 30:
                        await ws.send('{"type":"KEEPALIVE","channel":0}')
                        beat = time.monotonic()
                    if self.name == "twelvedata" and time.monotonic() - beat >= 10:
                        await ws.send('{"action":"heartbeat"}')
                        beat = time.monotonic()
                try:
                    async with asyncio.timeout(max(0, due - time.monotonic())):
                        raw = await ws.recv()
                except TimeoutError:
                    continue
                if self.name == "intrinio" and isinstance(raw, bytes):
                    for trade in self.source.chart_trades(raw):
                        minutes.put(*trade)
                    continue
                for msg in _messages(raw):
                    self._check(msg)
                    if sid and msg.get("session_id") == sid and refreshing:
                        refreshing, beat = False, time.monotonic()
                    if watched and msg.get("type") == "news" and isinstance(msg.get("data"), list):
                        stories = self.source.pushed_news(msg["data"], set(watched) & set(headlines()))
                        if stories:
                            self.news_status.update(state="live", last=time.time())
                            yield stories
                        continue
                    minutes.accept(self.name, msg)

    async def _http_bars(self, following: Callable[[], Iterable[str]]) -> AsyncIterator[Pushed]:
        """TradeStation streams one symbol per HTTP request. Keep unchanged subscriptions open."""
        tasks: dict[str, asyncio.Task] = {}
        states: dict[str, str] = {}
        started: dict[str, float] = {}
        reset: set[str] = set()
        names: dict[str, str] = {}
        minutes = _Minutes(names)

        async def read(symbol: str) -> None:
            delay = 5
            while True:
                states[symbol] = "connecting"
                refused = False
                try:
                    async with aclosing(self.source.chart_updates(symbol)) as stream:
                        async for row in stream:
                            if row is None:
                                states[symbol] = "connected"
                                started[symbol] = time.time()
                                continue
                            minutes.accept(self.name, {**row, "symbol": symbol})
                            if any(name == symbol for name, _ in minutes.changed):
                                states[symbol] = "live"
                                delay = 5
                except (SourceError, OSError, ValueError, TimeoutError) as err:
                    refused = getattr(err, "status", 0) in (400, 401, 403, 404)
                reset.add(symbol)
                states[symbol] = "refused" if refused else "down"
                await asyncio.sleep(600 if refused else delay)
                delay = min(120, delay * 2)

        try:
            while True:
                wanted = self._symbols(following)
                for name in list(tasks.keys() - wanted.keys()):
                    task = tasks.pop(name)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    states.pop(name, None)
                    started.pop(name, None)
                    names.pop(name, None)
                    reset.add(name)
                for name in wanted:
                    if name not in tasks:
                        names[name] = name
                        tasks[name] = asyncio.create_task(read(name))
                    elif tasks[name].done():
                        tasks[name].result()
                await asyncio.sleep(1)
                batch = minutes.take(time.time())
                for name in batch.built:
                    batch.since[name] = started.get(name, batch.since[name])
                # Replacement bars are independent of prior partial observations.
                if batch.built:
                    self.status["last"] = time.time()
                for symbol in reset:
                    batch.since[symbol] = 0.0
                    batch.built.pop(symbol, None)
                reset.clear()
                live_states = set(states.values())
                state = next(
                    (
                        key
                        for key in ("live", "connected", "connecting", "down", "refused")
                        if key in live_states
                    ),
                    "off",
                )
                self.status.update(
                    state=state,
                    symbols=len(tasks),
                    unavailable=sum(v in ("refused", "down") for v in states.values()),
                )
                yield batch
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def batches(
        self, following: Callable[[], Iterable[str]], *, news: Callable[[], Iterable[str]] | None = None
    ) -> AsyncIterator[Pushed | list]:
        """A subscription denial is not a reason to loop, connect elsewhere or compete for a socket."""
        delay = 5
        denied_news = False

        def headlines() -> tuple[str, ...]:
            if not news or denied_news or not hasattr(self.source, "pushed_news"):
                return ()
            requested = tuple(dict.fromkeys(s for s in news() if SYMBOL.fullmatch(s)))
            limit = MAX_SYMBOLS.get(self.name, 500)
            self.news_status["over_limit"] = max(0, len(requested) - limit)
            return requested[:limit]

        try:
            if hasattr(self.source, "chart_updates"):
                async with aclosing(self._http_bars(following)) as stream:
                    async for item in stream:
                        yield item
                return
            while True:
                names = self._symbols(following)
                watched = headlines()
                if not names and not watched:
                    self.status.update(state="off", symbols=0)
                    if not denied_news:
                        self.news_status.update(state="off", symbols=0)
                    await asyncio.sleep(5)
                    continue
                self.status.pop("last", None)
                self.status.update(state="connecting", symbols=0, unavailable=0)
                if watched:
                    self.news_status.pop("last", None)
                    self.news_status.update(state="connecting", symbols=0)
                stream = self._session(names, following, watched, headlines)
                wait = 0
                try:
                    async for item in stream:
                        yield item
                        delay = 5
                except (_Refused, SourceError, InvalidStatus) as error:
                    code = (
                        error.response.status_code
                        if isinstance(error, InvalidStatus)
                        else getattr(error, "status", None)
                    )
                    denied = isinstance(error, _Refused) or code in (400, 401, 403)
                    self.status.update(state="refused" if denied else "down")
                    wait = 600 if denied else max(60, delay)
                    if watched:
                        self.news_status.update(state=self.status["state"])
                        # Some keys allow the trade stream but not premium news. Retry
                        # the already requested trades alone. The REST news poll continues.
                        if names and isinstance(error, _Refused):
                            denied_news = True
                            wait = 5
                except (OSError, TimeoutError, ValueError, WebSocketException):
                    self.status.update(state="down")
                    if watched:
                        self.news_status.update(state="down")
                    wait = delay
                finally:
                    await stream.aclose()
                lost = Pushed()
                lost.since = dict.fromkeys(names.values(), 0.0)
                yield lost
                if wait:
                    await asyncio.sleep(wait)
                    delay = min(120, delay * 2)
        finally:
            self.status.update(state="off", symbols=0)
            self.news_status.update(state="off", symbols=0)
