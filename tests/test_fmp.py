"""FMP Stable API requests and documented response shapes."""

from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources.fmp import FMP
from advisor.util import MARKET_TZ

STAMP = datetime(2026, 12, 7, 20, 45, tzinfo=UTC)


async def test_fmp_falls_back_to_basic_single_quotes_when_batch_access_is_refused():
    paths = []

    def respond(request):
        assert request.url.host == "financialmodelingprep.com"
        assert request.url.params["apikey"] == "fixture"
        paths.append(request.url.path)
        if request.url.path == "/stable/batch-quote":
            return httpx.Response(402, text="Premium endpoint")
        assert request.url.path == "/stable/quote"
        symbol = request.url.params["symbol"]
        if symbol == "MSFT":
            return httpx.Response(403)
        return httpx.Response(
            200,
            json=[
                {
                    "symbol": symbol,
                    "price": 350.0,
                    "previousClose": 340.0,
                    "volume": 120,
                    "timestamp": STAMP.timestamp(),
                }
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        fmp = FMP(http, "fixture")
        quotes = await fmp.quotes(["AAPL", "MSFT"])
        assert quotes == {
            "AAPL": {
                "price": 350.0,
                "prev_close": 340.0,
                "change_pct": pytest.approx(100 * (350 / 340 - 1)),
                "day_volume": 120.0,
                "as_of": "2026-12-07T20:45:00Z",
            }
        }
        await fmp.quotes(["AAPL", "MSFT"])
        assert paths.count("/stable/batch-quote") == 1
        assert not hasattr(fmp, "option_chain")
        assert not fmp.execution_quotes
    finally:
        await http.close()


async def test_fmp_paid_batch_maps_us_share_classes_back_to_dashboard_symbols():
    def respond(request):
        assert request.url.path == "/stable/batch-quote"
        assert request.url.params["symbols"] == "BRK-B,AAPL"
        return httpx.Response(
            200,
            json=[
                {"symbol": symbol, "price": 350, "volume": 1, "timestamp": STAMP.timestamp()}
                for symbol in ("BRK-B", "AAPL")
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        quotes = await FMP(http, "fixture").quotes(["BRK.B", "AAPL"])
        assert set(quotes) == {"BRK.B", "AAPL"}
    finally:
        await http.close()


async def test_fmp_daily_monthly_and_intraday_timestamps(monkeypatch):
    monkeypatch.setattr("advisor.sources.fmp.market_day", lambda t=None: date(2026, 12, 7))

    def respond(request):
        if request.url.path == "/stable/historical-price-eod/full":
            assert request.url.params["from"] == "2026-12-01"
            return httpx.Response(
                200,
                json=[
                    {"date": "2026-12-07", "open": 348, "low": 347, "high": 352, "close": 350, "volume": 9},
                    {"date": "2026-12-02", "open": 343, "low": 342, "high": 349, "close": 348, "volume": 8},
                ],
            )
        assert request.url.path == "/stable/historical-chart/1min"
        return httpx.Response(
            200,
            json=[
                {
                    "date": "2026-12-07 09:30:00",
                    "open": 348,
                    "low": 347,
                    "high": 352,
                    "close": 350,
                    "volume": 9,
                },
                {
                    "date": "2026-12-07 09:31:00",
                    "open": 350,
                    "low": 349,
                    "high": 354,
                    "close": 353,
                    "volume": 11,
                },
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        fmp = FMP(http, "fixture")
        assert (await fmp.bars(["AAPL"], date(2026, 12, 1), "1mo"))["AAPL"] == [
            ["2026-12-01", 343, 352, 342, 350, 17],
        ]
        cutoff = datetime(2026, 12, 7, 9, 31, tzinfo=MARKET_TZ)
        rows = (await fmp.bars(["AAPL"], cutoff, "1m"))["AAPL"]
        assert rows == [[int(cutoff.timestamp()), 350, 354, 349, 353, 11]]
    finally:
        await http.close()


async def test_fmp_news_uses_provider_symbol_and_publication_time(monkeypatch):
    monkeypatch.setattr("advisor.sources.fmp.market_day", lambda t=None: date(2026, 12, 7))

    def respond(request):
        assert request.url.path == "/stable/news/stock"
        assert request.url.params["symbols"] == "AAPL,MSFT"
        assert request.url.params["page"] == "0"
        item = {
            "publishedDate": "2026-12-07 10:15:00",
            "publisher": "Example",
            "title": "AAPL and MSFT",
            "url": "https://example.com/story",
            "text": "Summary",
        }
        return httpx.Response(
            200,
            json=[
                item | {"symbol": "MSFT"},
                item | {"symbol": "AAPL"},
                item | {"symbol": "TSLA"},
                item | {"symbol": "AAPL", "publishedDate": "2026-12-07 09:55:00"},
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        articles = await FMP(http, "fixture").news(["MSFT", "AAPL"], datetime(2026, 12, 7, 15, tzinfo=UTC))
        assert len(articles) == 1
        assert articles[0]["symbols"] == ["AAPL", "MSFT"]
        assert articles[0]["published_at"] == "2026-12-07T15:15:00Z"
        assert articles[0]["source"] == "fmp"
    finally:
        await http.close()


async def test_fmp_rate_limit_backoff_does_not_echo_the_key():
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        return httpx.Response(429, text=f"Key: {request.url.params['apikey']}", headers={"Retry-After": "30"})

    http = Http("tests", httpx.MockTransport(respond))
    try:
        fmp = FMP(http, "fixture")
        for _ in range(2):
            with pytest.raises(SourceError) as caught:
                await fmp.check()
            assert caught.value.status == 429
            assert "fixture" not in str(caught.value)
        assert calls == 1
    finally:
        await http.close()


async def test_fmp_premium_endpoint_names_the_plan_and_keeps_its_status():
    def respond(request):
        return httpx.Response(402, text="Restricted Endpoint: upgrade your plan")

    http = Http("tests", httpx.MockTransport(respond))
    try:
        with pytest.raises(SourceError) as caught:
            await FMP(http, "fixture").news(["AAPL"], datetime(2026, 12, 7, 15, tzinfo=UTC))
        assert caught.value.status == 402
        assert "Basic" in str(caught.value)
    finally:
        await http.close()
