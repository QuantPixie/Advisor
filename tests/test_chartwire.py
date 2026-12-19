"""The chart-only adapters handle the vendor's units, revisions and authentication."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from advisor.sources import Http, SourceError, execution_options, execution_quotes
from advisor.sources import chartwire as wire
from advisor.sources.finnhub import Finnhub
from advisor.sources.intrinio import Intrinio
from advisor.sources.moomoo import Moomoo, keypair
from advisor.sources.tradier import LIVE_URL, SANDBOX_URL, Tradier
from advisor.util import utcnow

SYMBOL = "AAPL"
NOW = datetime(2026, 12, 9, 15, 2, 0, tzinfo=UTC)
AT = int(NOW.timestamp())
MS = AT * 1000


@pytest.fixture
def minutes(monkeypatch):
    monkeypatch.setattr(wire, "time", SimpleNamespace(time=lambda: AT + 45))
    return wire._Minutes({"AAPL": "AAPL", "US.AAPL": "AAPL"})


def test_trades_keep_event_time_and_ignore_invalid_or_late_inputs(minutes):
    minutes.accept(
        "finnhub",
        {
            "type": "trade",
            "data": [
                {"s": "AAPL", "t": MS + 2, "p": 99, "v": 30},
                {"s": "AAPL", "t": MS + 1, "p": 101, "v": 11},
                {"s": "AAPL", "t": MS + 3, "p": 100, "v": 10},
                {"s": "AAPL", "t": MS + 4, "p": "NaN", "v": 90},
                {"s": "AAPL", "t": MS - 900000, "p": 100, "v": 20},
                {"s": "NOTFOLLOWED", "t": MS, "p": 50, "v": 10},
            ],
        },
    )
    batch = minutes.take(AT)
    assert batch.built == {"AAPL": {AT: [101, 101, 99, 100, 51]}}
    assert batch.since == {"AAPL": AT} and not batch and not minutes.take(AT).built
    sale = {"type": "timesale", "symbol": "AAPL", "last": "97", "size": "3", "date": str(MS + 50), "seq": 4}
    for row in (sale, sale):
        minutes.accept("tradier", row)
    assert minutes.take(AT).built["AAPL"][AT] == [101, 101, 97, 97, 54]
    assert batch.built["AAPL"][AT][4] == 51
    for key in ("cancel", "correction"):
        minutes.accept("tradier", sale | {"seq": 5, key: True})
        reset = minutes.take(AT)
        assert not reset.built and reset.since == {"AAPL": 0}


def test_fmp_trade_break_restarts_a_provisional_candle_and_quotes_never_add_volume(minutes):
    message = {"s": "aapl", "lp": 73, "ls": 5, "t": (MS + 700) * 1_000_000}
    minutes.accept("fmp", message | {"type": "Q"})
    assert not minutes.take(AT).built
    minutes.accept("fmp", message | {"type": "T"})
    assert minutes.take(AT).built == {"AAPL": {AT: [73, 73, 73, 73, 5]}}
    minutes.accept("fmp", message | {"type": "B"})
    reset = minutes.take(AT)
    assert reset.since == {"AAPL": 0} and not reset.built
    minutes.accept("fmp", message | {"type": "T", "lp": 75, "ls": 3, "t": (MS + 46000) * 1_000_000})
    fresh = minutes.take(AT)
    assert fresh.since["AAPL"] == AT + 45 and fresh.built["AAPL"][AT] == [75, 75, 75, 75, 3]


def test_24_hour_prices_and_cumulative_volume_are_not_trade_sizes(minutes):
    minutes.accept("tiingo", {"messageType": "A", "service": "cons", "data": [NOW.isoformat(), "aapl", 47.1]})
    assert minutes.take(AT).built["AAPL"][AT] == [47.1, 47.1, 47.1, 47.1, None]
    minutes.accept(
        "twelvedata",
        {"event": "price", "symbol": "AAPL", "timestamp": AT + 1, "price": 47.7, "day_volume": 14_000_000},
    )
    assert minutes.take(AT).built["AAPL"][AT] == [47.1, 47.7, 47.1, 47.7, None]


def test_fractional_seconds_and_minute_revisions_replace_not_add(minutes):
    row = {"ev": "A", "sym": "AAPL", "s": MS, "o": 9, "h": 12, "l": 9, "c": 11, "v": 50, "dv": "50.25"}
    for reply in (row, row | {"s": MS + 1000, "c": 10}, row | {"dv": "48.5"}):
        minutes.accept("massive", reply)
    assert minutes.take(AT).built["AAPL"][AT] == [9, 12, 9, 10, 98.75]
    row = {"s": "AAPL", "i": "1m", "o": 10, "h": 11, "l": 9, "c": 11, "t": MS, "v": 103}
    for reply in (row, row | {"v": 97}, row | {"i": "1h"}, row | {"h": 8}):
        minutes.accept("eodhd", reply)
    assert minutes.take(AT).built["AAPL"][AT] == [10, 11, 9, 11, 97]
    data = {
        "period": "1m",
        "adjust": "none",
        "kl_list": [
            {
                "time_ms": MS,
                "open_price": 7,
                "high_price": 8,
                "low_price": 6,
                "close_price": 7.5,
                "volume": 37,
            }
        ],
    }
    minutes.accept("moomoo", {"type": "KLINE", "symbol": "US.AAPL", "data": data})
    assert minutes.take(AT).built["AAPL"][AT] == [7, 8, 6, 7.5, 37]
    row = {
        "symbol": "AAPL",
        "TimeStamp": "2026-12-09T15:03:00Z",
        "Open": "20",
        "High": "21",
        "Low": "19",
        "Close": "21",
        "TotalVolume": "108",
        "IsRealtime": False,
    }
    minutes.accept("tradestation", row)
    assert not minutes.take(AT).built
    minutes.accept("tradestation", row | {"IsRealtime": True})
    assert minutes.take(AT).built["AAPL"][AT] == [20, 21, 19, 21, 108]


class Socket:
    def __init__(self, *received):
        self.rows = iter(received)
        self.sent = []

    async def recv(self):
        return json.dumps(next(self.rows))

    async def send(self, message):
        self.sent.append(json.loads(message))


async def test_chart_subscription_uses_a_moomoo_websocket_signature_and_no_order_keys():
    private, public = keypair()
    source = Moomoo(None, "app-id", private)
    source._ahead_ms = 0
    stream = wire.ChartWire(source, "")
    names = stream._symbols(lambda: ["AAPL", "AAPL", "*", "../MSFT"])
    assert names == {"US.AAPL": "AAPL"}
    ws = Socket({"session_id": "test"})
    await stream._subscribe(ws, list(names), "")
    signed, subscription = ws.sent
    auth = signed["data"]
    assert signed["action"] == "auth" and auth["credential_id"] == "app-id"
    load_pem_public_key(public.encode()).verify(
        base64.b64decode(auth["authorization"]),
        f"{auth['timestamp_ms']}\n{auth['nonce']}\nWEBSOCKET\nws/auth".encode(),
    )
    assert subscription["kline"] == [{"symbol": "US.AAPL", "period": "1m", "adjust": "none"}]
    assert private not in str(ws.sent)
    next_auth = await source.push_auth(refresh=True)
    assert next_auth["action"] == "refresh" and next_auth["data"]["nonce"] != auth["nonce"]
    with pytest.raises(wire._Refused):
        stream._check({"code": 4002, "msg": "sensitive"})


async def test_fmp_sends_no_subscription_before_authentication():
    feed = wire.ChartWire(SimpleNamespace(name="fmp", stream_plan="ultimate"), "test")
    ws = Socket({"event": "login", "status": 200})
    await feed._subscribe(ws, ["AAPL", "MSFT"], "")
    assert ws.sent == [
        {"event": "login", "data": {"apiKey": "test"}},
        {"event": "subscribe", "data": {"ticker": ["aapl", "msft"]}},
    ]
    denied = Socket({"event": "login", "status": 401})
    with pytest.raises(wire._Refused):
        await feed._subscribe(denied, ["AAPL"], "")
    assert len(denied.sent) == 1
    feed.source.stream_plan = ""
    with pytest.raises(wire._Refused):
        await anext(feed._session({"AAPL": "AAPL"}, lambda: [], (), lambda: ()))


async def test_stream_denial_and_partial_subscriptions_have_distinct_states():
    stream = wire.ChartWire(SimpleNamespace(name="massive"), "fake")
    ws = Socket([{"status": "connected"}], [{"status": "auth_success"}])
    await stream._subscribe(ws, ["AAPL", "SPY"], "")
    assert ws.sent[-1] == {"action": "subscribe", "params": "A.AAPL,A.SPY"}
    with pytest.raises(wire._Refused):
        await stream._subscribe(Socket([{"status": "auth_failed"}]), ["AAPL"], "")
    stream.status["state"] = "connected"
    stream._check(
        {"event": "subscribe-status", "success": [{"symbol": "AAPL"}], "fails": [{"symbol": "SPY"}]}
    )
    assert stream.status["state"] == "subscribed" and stream.status["unavailable"] == 1
    with pytest.raises(wire._Refused):
        stream._check({"event": "subscribe-status", "success": [], "fails": [{"symbol": "AAPL"}]})


async def test_both_finnhub_subscriptions_use_one_socket_and_the_same_news_identity(monkeypatch):
    now = utcnow()
    story = {
        "id": 7,
        "related": "AAPL,OTHER",
        "source": "Example",
        "datetime": int(now.timestamp()),
        "headline": "An example",
        "url": "https://example.invalid/article",
    }
    ws = Socket({"type": "news", "data": [story, story | {"id": 8, "related": "MSFT"}]})
    opens = []

    @asynccontextmanager
    async def connect(url):
        opens.append(url)
        yield ws

    async def get(path, params):
        return [story]

    source = Finnhub(None, "trial")
    monkeypatch.setattr(source, "_get", get)
    monkeypatch.setattr(wire, "socket", connect)
    stream = wire.ChartWire(source, "trial")
    async with aclosing(stream.batches(lambda: ["MSFT"], news=lambda: ["AAPL"])) as channel:
        stories = await anext(channel)
        assert stream.news_status["state"] == "live" and stream.status["state"] == "connected"
        assert stories == await source.news(["AAPL"], now - timedelta(hours=1))
        assert stories[0]["uid"] == "finnhub:7" and stories[0]["symbols"] == ["AAPL"]
    assert len(opens) == 1 and ws.sent == [
        {"type": "subscribe", "symbol": "MSFT"},
        {"type": "subscribe-news", "symbol": "AAPL"},
    ]
    assert stream.news_status["state"] == stream.status["state"] == "off"


@pytest.mark.parametrize(
    "product,host",
    [
        ("iex", "realtime-mx.intrinio.com"),
        ("nasdaq_basic", "realtime-nasdaq-basic.intrinio.com"),
    ],
)
async def test_intrinio_binary_trades_never_count_quotes_or_cumulative_volume(monkeypatch, product, host):
    requests = []

    def auth(request):
        requests.append(request)
        assert request.url.host == host and request.url.path == "/auth"
        assert request.url.params["api_key"] == "rest-secret"
        return httpx.Response(200, text="t/+")

    stamp = time.time_ns()

    def record(symbol, price, size):
        body = bytes([len(symbol)]) + symbol + b"\x06Q\x00" + struct.pack("<fIQI", price, size, stamp, 9100)
        body += b"\x01R"
        return bytes([0, len(body) + 2]) + body

    trade = record(b"AAPL", 120.5, 7)
    ask = bytes([1, 27, 4]) + b"AAPL" + bytes(20)
    frame = b"\x04" + trade + ask + record(b"MSFT", 123, 2) + record(b"AAPL", 121, 10)
    assert Intrinio.chart_trades(frame[:-1]) == [] and not Intrinio.chart_trades(frame + trade)
    assert not Intrinio.chart_trades(b"\x01\x00\x02\xff")
    sent = []
    data = iter([frame])

    class Feed:
        async def send(self, message):
            sent.append(message)

        async def recv(self):
            if raw := next(data, None):
                return raw
            await asyncio.Event().wait()

    @asynccontextmanager
    async def connect(url, headers):
        assert url == f"wss://{host}/socket/websocket?vsn=1.0.0&token=t%2F%2B"
        assert headers["UseNewEquitiesFormat"] == "v2"
        yield Feed()

    monkeypatch.setattr(wire, "socket", connect)
    http = Http("test", httpx.MockTransport(auth))
    try:
        with pytest.raises(SourceError):
            await Intrinio(http, "rest-secret", "delayed_sip").chart_session()
        assert not requests
        source = Intrinio(http, "rest-secret", product)
        assert not execution_quotes(source)
        stream = wire.ChartWire(source, "rest-secret")
        async with aclosing(stream.batches(lambda: ["AAPL", "$FIREHOSE"])) as channel:
            batch = await asyncio.wait_for(anext(channel), 3)
            assert not batch and stream.status["state"] == "live"
            minute = stamp // 60_000_000_000 * 60
            assert batch.built == {"AAPL": {minute: [120.5, 121, 120.5, 121, 17]}}
            assert len(requests) == 1 and sent == [b"J\x01AAPL"]
    finally:
        await http.close()


async def test_live_tradier_session_and_standard_option_quotes_exclude_sandbox():
    code = "AAPL261218C00250000"

    def respond(request):
        assert request.headers["Authorization"] == "Bearer token"
        if request.url.path == "/v1/markets/events/session":
            assert request.method == "POST"
            return httpx.Response(
                200, json={"stream": {"sessionid": "session", "url": "wss://example.invalid"}}
            )
        assert request.url.path == "/v1/markets/quotes" and request.url.params["symbols"] == code
        row = {
            "symbol": code,
            "type": "option",
            "contract_size": 100,
            "bid": 1.4,
            "ask": 1.6,
            "bid_date": AT,
            "ask_date": MS + 5000,
        }
        return httpx.Response(
            200,
            json={
                "quotes": {
                    "quote": [
                        row,
                        row | {"symbol": "OTHER"},
                        row | {"bid": 9, "ask": 10, "contract_size": 150},
                    ]
                }
            },
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        source = Tradier(http, "token")
        for base in (None, SANDBOX_URL):
            source._base = base
            assert not execution_quotes(source) and not execution_options(source)
        with pytest.raises(SourceError):
            await source.chart_session()
        with pytest.raises(SourceError):
            await source.option_quotes([code])
        source._base = LIVE_URL
        assert execution_quotes(source) and execution_options(source)
        assert await source.chart_session() == "session"
        answer = await source.option_quotes([code, code, "AAPL"])
        assert list(answer) == [code] and answer[code]["ask"] == 1.6
        assert datetime.fromisoformat(answer[code]["as_of"]) == NOW
    finally:
        await http.close()


async def test_dxlink_negotiates_a_single_chart_channel_and_replaces_candle_volume(minutes):
    class Session:
        def __init__(self):
            self.sent = []
            self.replies = iter(
                [
                    {"type": "SETUP", "channel": 0},
                    {"type": "AUTH_STATE", "channel": 0, "state": "UNAUTHORIZED"},
                    {"type": "AUTH_STATE", "channel": 0, "state": "AUTHORIZED"},
                    {"type": "CHANNEL_OPENED", "channel": 3},
                    {
                        "type": "FEED_CONFIG",
                        "channel": 3,
                        "dataFormat": "COMPACT",
                        "eventFields": {"Candle": wire.CANDLE_FIELDS},
                    },
                ]
            )

        async def send(self, frame):
            self.sent.append(json.loads(frame))

        async def recv(self):
            return json.dumps(next(self.replies))

    ws = Session()
    await wire.ChartWire._dxlink(ws, ["AAPL"], "quote-only")
    assert [r["type"] for r in ws.sent] == [
        "SETUP",
        "AUTH",
        "CHANNEL_REQUEST",
        "FEED_SETUP",
        "FEED_SUBSCRIPTION",
    ]
    assert ws.sent[1]["token"] == "quote-only"
    assert ws.sent[-1]["add"] == [{"symbol": "AAPL{=1m}", "fromTime": MS, "type": "Candle"}]
    revision = ["Candle", "AAPL{=m}", MS, 100, 103, 99, 101, 1000]
    first = ["Candle", "AAPL{=1m}", MS, 100, 102, 100, 100, 900]
    msg = {"channel": 3, "type": "FEED_DATA", "data": ["Candle", first + revision]}
    minutes.accept("tastytrade", msg | {"channel": 7})
    assert not minutes.take(AT).built
    minutes.accept("tastytrade", msg)
    assert minutes.take(AT).built == {"AAPL": {AT: [100, 103, 99, 101, 1000]}}
