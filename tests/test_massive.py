from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.connections import describe_providers
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.massive import Massive

NOW = datetime(2026, 12, 10, 17, tzinfo=UTC)
DAYBAR = {"o": 260, "h": 263, "l": 259, "c": 261, "v": 1000000}
CHAIN = {
    "details": {
        "ticker": "O:AAPL270115P00250000",
        "contract_type": "put",
        "expiration_date": "2027-01-15",
        "strike_price": 250,
        "shares_per_contract": 100,
    },
    "last_quote": {"bid": 4, "ask": 4.1, "last_updated": 1796920740000000000, "timeframe": "DELAYED"},
    "greeks": {"delta": -0.32, "gamma": 0.02, "theta": -0.05, "vega": 0.17},
    "implied_volatility": 0.31,
    "open_interest": 100,
}


async def test_mover_snapshots_require_a_stock_plan_and_skip_previous_day_only_rows():
    calls = []

    def endpoint(request):
        path = request.url.path
        assert path.startswith("/v2/snapshot/locale/us/markets/stocks/")
        direction = path.rsplit("/", 1)[1]
        calls.append(direction)
        assert request.url.params["include_otc"] == "false"
        return httpx.Response(
            200,
            json={
                "status": "DELAYED",
                "tickers": [
                    {"ticker": "OLD", "prevDay": {"c": 4}, "todaysChangePerc": 2},
                    {
                        "ticker": "AAA",
                        "min": {"c": 42},
                        "todaysChangePerc": 5 if direction == "gainers" else -5,
                    },
                ],
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        with pytest.raises(SourceError):
            await Massive(http, "test", "Basic").movers()
        rows = await Massive(http, "test", "Starter").movers()
        assert calls == ["gainers", "losers"]
        assert rows["losers"] == [{"symbol": "AAA", "price": 42, "percent_change": -5}]
        assert "most_active" not in rows
    finally:
        await http.close()


async def test_snapshot_trade_or_minute_preserves_time_and_never_uses_reset_previous_day():
    stamp = 1796920800

    def respond(request):
        assert request.url.path == "/v2/snapshot/locale/us/markets/stocks/tickers"
        assert request.url.params["tickers"] == "AAPL,SPY,MSFT"
        assert "apiKey" not in request.url.params
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "tickers": [
                    {
                        "ticker": "AAPL",
                        "lastTrade": {"p": 263, "t": stamp * 10**9},
                        "min": {"t": stamp * 1000, "c": 262, "av": 5000},
                        "prevDay": {"c": 260},
                        "lastQuote": {"p": 262.9, "P": 263.1, "t": stamp * 10**9},
                        "day": DAYBAR,
                    },
                    {
                        "ticker": "SPY",
                        "min": {"t": stamp * 1000, "c": 500.5, "av": 66},
                        "prevDay": {"c": 510},
                    },
                    {"ticker": "MSFT", "lastTrade": {"p": 0}, "prevDay": {"c": 220}},
                ],
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        market = Massive(http, "test-key")
        quotes = await market.quotes(["AAPL", "SPY", "MSFT"])
        assert set(quotes) == {"AAPL", "SPY"}
        assert quotes["AAPL"]["price"] == 263
        assert (quotes["AAPL"]["bid"], quotes["AAPL"]["ask"], quotes["AAPL"]["day_volume"]) == (
            262.9,
            263.1,
            5000,
        )
        assert quotes["AAPL"]["as_of"] == quotes["AAPL"]["quote_at"] == "2026-12-10T16:40:00Z"
        assert quotes["SPY"]["price"] == 500.5 and quotes["SPY"]["bid"] is None
        assert market.delayed and not execution_quotes(market)
    finally:
        await http.close()


async def test_free_stocks_uses_published_closes_and_caches_by_market_day(monkeypatch):
    monkeypatch.setattr("advisor.sources.massive.utcnow", lambda: NOW)
    paths = []

    def respond(request):
        paths.append(request.url.path)
        recent = request.url.path.endswith("2026-12-09")
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [{"T": "AAPL", "c": 265 if recent else 263, "v": 4000, "t": 1796853600000}],
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        market = Massive(http, "test-key", "Basic")
        result = await market.quotes(["AAPL"])
        assert result == await market.quotes(["AAPL", "SPY"])
        assert result["AAPL"]["price"] == 265 and result["AAPL"]["prev_close"] == 263
        assert paths == [
            "/v2/aggs/grouped/locale/us/market/stocks/2026-12-09",
            "/v2/aggs/grouped/locale/us/market/stocks/2026-12-08",
        ]
        assert not execution_quotes(market)
    finally:
        await http.close()


async def test_daily_bars_follow_cursor_and_use_new_trading_date(monkeypatch):
    monkeypatch.setattr("advisor.sources.massive.utcnow", lambda: NOW)
    a = int(datetime(2026, 12, 4, 5, tzinfo=UTC).timestamp() * 1000)
    b = int(datetime(2026, 12, 7, 2, tzinfo=UTC).timestamp() * 1000)  # Sunday, 21:00 ET

    def respond(request):
        assert request.url.host == "api.massive.com"
        assert request.headers["authorization"] == "Bearer test-key"
        if request.url.params.get("cursor"):
            assert set(request.url.params) == {"cursor"}
            return httpx.Response(200, json={"status": "OK", "results": [DAYBAR | {"t": b}]})
        assert request.url.path == "/v2/aggs/ticker/AAPL/range/1/day/2026-12-04/2026-12-10"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [DAYBAR | {"t": a}],
                "next_url": f"https://api.polygon.io{request.url.path}?cursor=2&apiKey=discard",
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        bars = await Massive(http, "test-key", "advanced").daily_bars(["AAPL"], date(2026, 12, 4))
        assert bars == {
            "AAPL": [
                ["2026-12-04", 260, 263, 259, 261, 1000000],
                ["2026-12-07", 260, 263, 259, 261, 1000000],
            ]
        }
    finally:
        await http.close()


async def test_options_apply_window_and_report_missing_quotes_and_bad_page(monkeypatch):
    monkeypatch.setattr("advisor.sources.massive.utcnow", lambda: NOW)

    def respond(request):
        assert request.url.path == "/v3/snapshot/options/AAPL"
        assert request.url.params["expiration_date.gte"] == "2026-12-10"
        if "strike_price.gte" in request.url.params:
            assert request.url.params["strike_price.gte"] == "195.0"
            return httpx.Response(200, json={"status": "OK", "results": [CHAIN]})
        second = {"details": CHAIN["details"] | {"ticker": "O:AAPL270115P00255000", "strike_price": 255}}
        return httpx.Response(
            200,
            json={
                "results": [CHAIN, second, {"unreadable": True}],
                "next_url": "https://unrelated.invalid/api?cursor=1",
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        market = Massive(http, "test-key")
        chain = await market.option_chain("AAPL", 260)
        assert chain[0]["symbol"] == "AAPL270115P00250000"
        assert chain[0]["bid"] == 4 and chain[0]["iv"] == 0.31
        broad = await market.analysis_chain("AAPL", 260)
        assert not broad["complete"] and broad["scope"] == "all"
        assert set(broad["issues"]) == {"unquoted", "unreadable_contracts", "snapshot_failed"}
        assert broad["contracts"][1]["bid"] is None and broad["contracts"][1]["volume"] is None
    finally:
        await http.close()


async def test_news_uses_hourly_opt_in_by_id_and_excludes_unwatched_symbols():
    item = {
        "id": "story1",
        "tickers": ["AAPL", "SPY", "NVDA"],
        "title": "Shares move",
        "published_utc": "2026-12-10T15:00:00Z",
        "publisher": {"name": "Publisher"},
        "description": "<p>First reported</p>",
        "article_url": "https://example.test/story",
    }
    assert describe_providers()["massive"]["news_switch"] == "massive_news"

    def respond(request):
        assert request.url.path == "/v2/reference/news"
        assert request.url.params["published_utc.gte"] == "2026-12-10T12:00:00Z"
        assert request.url.params["ticker"] in ("AAPL", "SPY")
        return httpx.Response(
            200, json={"results": [item, item | {"id": "old", "published_utc": "2026-12-10T11:00:00Z"}]}
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        rows = await Massive(http, "test-key").news(["AAPL", "SPY"], datetime(2026, 12, 10, 12, tzinfo=UTC))
        assert len(rows) == 1 and rows[0]["uid"] == "massive:story1"
        assert rows[0]["symbols"] == ["AAPL", "SPY"] and rows[0]["summary"] == "First reported"
    finally:
        await http.close()


async def test_rate_limit_remains_a_429_and_is_not_immediately_retried():
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "15"}, text="private value")

    http = Http("test", httpx.MockTransport(respond))
    try:
        market = Massive(http, "test-key")
        for _ in range(2):
            with pytest.raises(SourceError) as failed:
                await market.quotes(["SPY"])
            assert failed.value.status == 429 and "private value" not in str(failed.value)
        assert calls == 1
    finally:
        await http.close()


async def test_snapshot_refusal_points_a_free_key_to_the_basic_plan_setting():
    def respond(request):
        assert request.url.path.startswith("/v2/snapshot/")
        return httpx.Response(403, json={"status": "NOT_AUTHORIZED", "message": "not entitled"})

    http = Http("test", httpx.MockTransport(respond))
    try:
        with pytest.raises(SourceError) as caught:
            await Massive(http, "test-key").check()
        assert caught.value.status == 403
        assert "Basic" in str(caught.value)
    finally:
        await http.close()
