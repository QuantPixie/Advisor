"""Tiingo REST tests using documented equity, EOD and news fields."""

from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.tiingo import Tiingo


@pytest.mark.asyncio
async def test_tiingo_reference_quote_split_symbol_and_sorted_adjusted_history():
    def endpoint(request):
        assert request.headers["Authorization"] == "Token test"
        assert request.url.host == "api.tiingo.com"
        if request.url.path == "/tiingo/equity/intraday/BRK-B,SPY":
            return httpx.Response(
                200,
                json=[
                    {
                        "ticker": "BRK-B",
                        "tngoLast": 501.5,
                        "prevClose": 500,
                        "timestamp": "2026-12-10T16:00:01Z",
                        "lqBidPrice": 501,
                    }
                ],
            )
        assert request.url.path == "/tiingo/daily/BRK-B/prices"
        assert request.url.params["resampleFreq"] == "daily"
        assert request.url.params["startDate"] == "2026-12-09"
        return httpx.Response(
            200,
            json=[
                {
                    "date": date,
                    "close": 300,
                    "adjOpen": 143,
                    "adjHigh": 149,
                    "adjLow": 142,
                    "adjClose": close,
                    "adjVolume": 1200,
                }
                for date, close in [("2026-12-10T00:00:00Z", 148), ("2026-12-09T00:00:00Z", 146)]
            ],
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        tiingo = Tiingo(http, "test")
        assert not execution_quotes(tiingo)
        assert not hasattr(tiingo, "option_chain")
        assert not hasattr(tiingo, "news")
        reading = (await tiingo.quotes(["BRK.B", "SPY"]))["BRK.B"]
        assert reading["price"] == 501.5
        assert reading["as_of"] == "2026-12-10T16:00:01Z"
        assert "bid" not in reading
        assert (await tiingo.daily_bars(["BRK.B"], date(2026, 12, 9)))["BRK.B"] == [
            ["2026-12-09", 143, 149, 142, 146, 1200],
            ["2026-12-10", 143, 149, 142, 148, 1200],
        ]
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_tiingo_power_news_keeps_matching_symbols_and_enforces_start():
    def endpoint(request):
        assert request.url.path == "/tiingo/news"
        assert request.url.params["tickers"] == "BRK-B,AAPL"
        assert request.url.params["startDate"] == "2026-12-10"
        return httpx.Response(
            200,
            json=[
                {
                    "id": uid,
                    "title": "New investment",
                    "source": "press.example",
                    "tickers": ["brk-b", "NVDA"],
                    "publishedDate": f"2026-12-10T{hour}:00:00Z",
                    "url": f"https://press.example/{uid}",
                }
                for uid, hour in [(1, "14"), (2, "16")]
            ],
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        tiingo = Tiingo(http, "test", "Power")
        stories = await tiingo.news(["BRK.B", "AAPL"], datetime(2026, 12, 10, 15, tzinfo=UTC), 2)
        assert [(row["uid"], row["symbols"], row["publisher"]) for row in stories] == [
            ("tiingo:2", ["BRK.B"], "press.example")
        ]
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_tiingo_maps_quota_refusals_without_exposing_body():
    http = Http("test", httpx.MockTransport(lambda _: httpx.Response(403, text="quota: SECRET")))
    try:
        with pytest.raises(SourceError) as caught:
            await Tiingo(http, "test").quotes(["SPY"])
        assert caught.value.status == 429
        assert "SECRET" not in str(caught.value)
    finally:
        await http.close()
