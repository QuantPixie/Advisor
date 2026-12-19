"""Public's marketdata endpoints and shared personal-token wiring."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime

import httpx
import pytest
from test_connections import config
from test_public import ACCOUNT, Stand

from advisor.connections import Connections
from advisor.settings import Settings
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.public import HISTORY, MARKET, Public
from advisor.store import Store
from advisor.util import MARKET_TZ

MARKET_ACCOUNT = f"{MARKET}/{ACCOUNT}"
CALL = "SPY270115C00600000"
PUT = "SPY270115P00600000"
EXPIRY = date(2027, 1, 15)
NOW = date(2026, 12, 11)
LAST = "2026-12-10T14:38:01Z"
BID = "2026-12-10T14:38:02Z"
ASK = "2026-12-10T14:38:03Z"


def quoted(symbol, kind):
    return {
        "instrument": {"symbol": symbol, "type": kind},
        "outcome": "SUCCESS",
        "last": "11.80" if kind == "OPTION" else "610.00",
        "lastTimestamp": LAST,
        "bid": "11.70",
        "ask": "11.90",
        "bidTimestamp": BID,
        "askTimestamp": ASK,
        "bidSize": 75,
        "askSize": 35,
        "volume": 1_430,
        "openInterest": 1_150,
        "previousClose": "600",
        "optionDetails": {
            "strikePrice": "600",
            "greeks": {
                "delta": "0.53",
                "gamma": "0.003",
                "theta": "-0.22",
                "vega": "0.52",
                "rho": "0.06",
                "impliedVolatility": "0.19",
            },
        },
    }


def candle(stamp, opened, high, low, closed, volume):
    return {"timestamp": stamp, "open": opened, "high": high, "low": low, "close": closed, "volume": volume}


class MarketStand(Stand):
    def __init__(self):
        super().__init__()
        self.market_reads: list[tuple[str, object]] = []
        self.refuse_quote_once = False
        self.fail_chain_on = ""

    def __call__(self, request):
        path = request.url.path
        if not path.startswith((f"{MARKET}/", f"{HISTORY}/")):
            return super().__call__(request)
        self.sent.append(request)
        assert request.headers["Authorization"] == f"Bearer jwt-{self.tokens}"
        if path.startswith(f"{HISTORY}/"):
            assert request.method == "GET"
            self.market_reads.append((path, dict(request.url.params)))
            assert path.startswith(f"{HISTORY}/EQUITY/SPY/")
            if path.endswith("/ONE_DAY"):
                rows = [
                    candle("2026-12-10T00:00:00Z", "602", "612", "596", "610", 700),
                    candle("2026-12-09", "603", "606", "596", "599", 800),
                ]
            elif path.endswith("/ONE_MONTH"):
                rows = [candle("2026-12-01", "602", "612", "596", "610", 700)]
            else:
                rows = [
                    candle("2026-12-10T15:30:00Z", "604", "612", "601", "610", 400),
                    candle("2026-12-10T14:30:00Z", "602", "605", "596", "604", 700),
                ]
            return httpx.Response(
                200,
                json={
                    "symbol": "SPY",
                    "regularMarket": {"bars": rows},
                    "preMarket": {"bars": [candle("2026-12-10T12:30:00Z", "510", "510", "510", "510", 100)]},
                    "leadingFill": {"count": 2, "value": "602"},
                },
            )

        assert request.method == "POST"
        assert path.startswith(f"{MARKET_ACCOUNT}/")
        body = json.loads(request.content)
        self.market_reads.append((path, body))
        if path.endswith("/quotes"):
            if self.refuse_quote_once:
                self.refuse_quote_once = False
                return httpx.Response(401)
            if any(row["symbol"] == "UNKNOWN" for row in body["instruments"]):
                return httpx.Response(400)
            rows = [quoted(row["symbol"], row["type"]) for row in body["instruments"]]
            return httpx.Response(200, json={"quotes": [*rows, quoted("UNASKED", "EQUITY")]})
        assert body["instrument"] == {"symbol": "SPY", "type": "EQUITY"}
        if path.endswith("/option-expirations"):
            return httpx.Response(
                200,
                json={"baseSymbol": "SPY", "expirations": ["2026-11-06", EXPIRY.isoformat(), "2027-04-16"]},
            )
        assert path.endswith("/option-chain")
        if self.fail_chain_on == body["expirationDate"]:
            return httpx.Response(403)
        assert body["expirationDate"] == EXPIRY.isoformat()
        unquoted = {
            "instrument": {"symbol": PUT, "type": "OPTION"},
            "outcome": "NO_VALID_MARKET_PRICE",
            "bid": "10",
        }
        listed = {"baseSymbol": "SPY", "calls": [quoted(CALL, "OPTION")], "puts": [unquoted]}
        return httpx.Response(200, json=listed)


@pytest.fixture
def today(monkeypatch):
    monkeypatch.setattr(
        "advisor.sources.public.market_day",
        lambda moment=None: moment.astimezone(MARKET_TZ).date() if moment else NOW,
    )


async def test_quotes_retry_bad_tickers_keep_times_and_never_say_they_can_check_orders():
    stand = MarketStand()
    http = Http("test", httpx.MockTransport(stand))
    try:
        public = Public(http, "secret")
        await public.check()
        assert await public.option_quotes([CALL]) == {CALL: {"bid": 11.70, "ask": 11.90, "as_of": BID}}
        quotes = await public.quotes(["UNKNOWN", "SPY"])
        assert quotes == {
            "SPY": {
                "price": 610.0,
                "prev_close": 600.0,
                "change_pct": pytest.approx((610 / 600 - 1) * 100),
                "day_volume": 1430,
                "as_of": LAST,
                "bid": 11.70,
                "ask": 11.90,
            }
        }
        assert not execution_quotes(public) and not hasattr(public, "news")
        assert stand.market_reads[1][1] == {"instruments": [{"symbol": CALL, "type": "OPTION"}]}
        assert stand.writes() == []  # each POST was a market read
    finally:
        await http.close()


async def test_historical_bars_use_the_documented_period_and_only_regular_bars(today):
    stand = MarketStand()
    http = Http("test", httpx.MockTransport(stand))
    try:
        public = Public(http, "secret")
        bars = await public.daily_bars(["SPY"], date(2026, 12, 9))
        assert bars == {
            "SPY": [["2026-12-09", 603, 606, 596, 599, 800], ["2026-12-10", 602, 612, 596, 610, 700]]
        }
        assert stand.market_reads[-1] == (
            f"{HISTORY}/EQUITY/SPY/WEEK/ONE_DAY",
            {"tradingSessionToggle": "REGULAR_HOURS"},
        )
        start = datetime(2026, 12, 10, 14, 30, tzinfo=UTC)
        assert await public.bars(["SPY"], start, "4h") == {
            "SPY": [
                [int(start.timestamp()), 602, 612, 596, 610, 1100],
            ]
        }
        assert stand.market_reads[-1][0].endswith("/WEEK/ONE_HOUR")
        assert await public.bars(["SPY"], date(2026, 12, 5), "1mo") == {
            "SPY": [["2026-12-01", 602, 612, 596, 610, 700]],
        }
        assert stand.market_reads[-1][0].endswith("/MONTH/ONE_MONTH")
    finally:
        await http.close()


async def test_chain_expiry_window_and_explicit_partial_broad_answer(today):
    stand = MarketStand()
    stand.fail_chain_on = "2027-04-16"
    http = Http("test", httpx.MockTransport(stand))
    try:
        public = Public(http, "secret")
        window = await public.option_chain("SPY", 605)
        call, put = window
        assert call["symbol"] == CALL and call["strike"] == 600 and call["kind"] == "call"
        assert call["iv"] == 0.19 and call["open_interest"] == 1150
        assert call["quote_at"] == BID and call["trade_at"] == LAST
        assert put["symbol"] == PUT and put["bid"] is None and put["volume"] is None
        assert [path.rsplit("/", 1)[1] for path, _ in stand.market_reads] == [
            "option-expirations",
            "option-chain",
        ]
        broad = await public.analysis_chain("SPY", 605)
        assert not broad["complete"] and {"snapshot_failed", "unquoted"} <= set(broad["issues"])
        assert broad["contracts"] == window
        with pytest.raises(SourceError, match="403"):
            await public.option_chain("SPY", 605, expiries=(EXPIRY, date(2027, 4, 30)))
    finally:
        await http.close()


async def test_matching_market_and_broker_settings_share_access_token(tmp_path):
    stand = MarketStand()
    http = Http("test", httpx.MockTransport(stand))
    cfg = config(tmp_path)
    store = Store(tmp_path / "public-market.sqlite3")
    try:
        settings = Settings(store)
        fields = {"public_secret": "secret", "public_account": "5438"}
        settings.update(
            {"sources": {"market": "public", **fields}, "broker": {"provider": "public", **fields}}
        )
        connections = Connections(http, store, settings, cfg)
        market, news, broker = connections.wired()
        assert isinstance(market, Public) and broker is market and not news
        account, stock = await asyncio.gather(broker.account(), market.quotes(["SPY"]))
        assert stand.tokens == 1 and account["id"] == ACCOUNT and stock
        stand.refuse_quote_once = True
        await market.option_quotes([CALL])  # a refused read refreshes the one shared token
        await broker.account()
        assert stand.tokens == 2
        assert connections.wired() == (market, [], broker)
    finally:
        await http.close()
        store.close()
