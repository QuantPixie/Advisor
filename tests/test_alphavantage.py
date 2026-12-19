"""Alpha Vantage core market endpoints, realtime options and news."""

from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources import alphavantage as av
from advisor.sources.alphavantage import AlphaVantage


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    waited = []

    async def pause(seconds):
        waited.append(seconds)

    monkeypatch.setattr(av, "_pause", pause)
    return waited


async def test_calendar_csv_is_shared_and_overnight_volume_needs_no_price():
    calls = []

    def endpoint(request):
        query = request.url.params
        calls.append(query["function"])
        if query["function"] == "EARNINGS_CALENDAR":
            assert query["horizon"] == "12month" and "symbol" not in query
            return httpx.Response(
                200,
                text=(
                    "\ufeffsymbol,name,reportDate,estimate\r\n"
                    'AAPL,"Apple, Inc.",2027-01-10,1.7\r\n'
                    "AAPL,Apple,2027-01-10,1.7\r\nMSFT,Microsoft,2027-03-02,5\r\n"
                    "MSFT,Microsoft,unknown,4\r\n"
                ),
            )
        assert "entitlement" not in query
        return httpx.Response(
            200,
            json={
                "last_updated": "2026-12-16 16:15:00 US/Eastern",
                "top_gainers": [{"ticker": "AAA", "price": "21.0", "change_percentage": "12.3%"}],
                "top_losers": [],
                "most_actively_traded": [
                    {"ticker": "BBB", "volume": "103", "price": "0", "change_percentage": "0%"}
                ],
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        a = AlphaVantage(http, "example")
        start, end = date(2027, 1, 1), date(2027, 2, 1)
        assert await a.earnings_dates(["AAPL"], start, end) == {
            "AAPL": [{"date": "2027-01-10", "session": None, "reported": False}]
        }
        assert await a.earnings_dates(["MSFT"], start, end) == {"MSFT": []}
        rows = await a.movers()
        assert rows["gainers"][0]["percent_change"] == 12.3
        assert rows["gainers"][0]["as_of"].startswith("2026-12-16T21:15:00")
        active = rows["most_active"][0]
        assert active["volume"] == 103 and active["price"] is active["percent_change"] is None
        assert calls == ["EARNINGS_CALENDAR", "TOP_GAINERS_LOSERS"]
    finally:
        await http.close()


@pytest.mark.parametrize("body", ['{"Information":"premium features"}', "unknown,fields\na,b"])
async def test_calendar_error_is_not_a_successful_empty_schedule(body):
    http = Http("test", httpx.MockTransport(lambda _: httpx.Response(200, text=body)))
    try:
        provider = AlphaVantage(http, "sample")
        with pytest.raises(SourceError):
            await provider.earnings_dates(["AAPL"], date(2027, 1, 1), date(2027, 2, 1))
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_free_plan_checks_closing_quote_caches_it_and_bounds_daily_history():
    seen = []

    def endpoint(request):
        params = request.url.params
        assert params["apikey"] == "test"
        assert params["symbol"] == "SPY"
        seen.append(params["function"])
        if params["function"] == "GLOBAL_QUOTE":
            assert "entitlement" not in params
            return httpx.Response(
                200,
                json={
                    "Global Quote": {
                        "01. symbol": "SPY",
                        "05. price": "100.70",
                        "06. volume": "104",
                        "07. latest trading day": "2026-12-10",
                        "08. previous close": "100.00",
                    },
                },
            )
        assert params["function"] == "TIME_SERIES_DAILY" and params["outputsize"] == "compact"
        return httpx.Response(
            200,
            json={
                "Time Series (Daily)": {
                    "2026-12-10": {
                        "1. open": "100.05",
                        "2. high": "101",
                        "3. low": "99",
                        "4. close": "100.7",
                        "5. volume": "104",
                    }
                },
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        alpha = AlphaVantage(http, "test")
        assert not hasattr(alpha, "option_chain")
        await alpha.check()
        quote = (await alpha.quotes(["SPY"]))["SPY"]
        assert quote["price"] == 100.70
        assert quote["as_of"] is None and quote["trading_day"] == "2026-12-10"
        assert await alpha.daily_bars(["SPY"], date(2026, 12, 10)) == {
            "SPY": [["2026-12-10", 100.05, 101, 99, 100.7, 104]]
        }
        assert seen == ["GLOBAL_QUOTE", "TIME_SERIES_DAILY"]
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_paid_options_bound_window_keep_greeks_and_mark_bad_contracts(monkeypatch):
    monkeypatch.setattr(av, "market_day", lambda: date(2026, 12, 11))

    def endpoint(request):
        params = request.url.params
        assert params["function"] == "REALTIME_OPTIONS" and params["require_greeks"] == "true"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "contractID": "SPY270115C00100000",
                        "expiration": "2027-01-15",
                        "type": "call",
                        "strike": "100",
                        "bid": "2.00",
                        "ask": "2.02",
                        "implied_volatility": ".21",
                        "delta": ".35",
                        "open_interest": "220",
                        "bid_size": "15",
                    },
                    {"contractID": "unreadable"},
                ]
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        alpha = AlphaVantage(http, "test", "600")
        read = await alpha.analysis_chain("SPY", 100)
        assert read["complete"] is False
        assert read["issues"] == ["unreadable_contracts"]
        assert read["contracts"][0]["iv"] == 0.21 and read["contracts"][0]["bid_size"] == 15
        assert read["contracts"][0]["quote_at"] is None
        assert await alpha.option_chain("SPY", 100, strikes=(90, 95)) == []
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_free_quota_counts_real_calls_and_rejects_upstream_throttling():
    requests = []

    def endpoint(request):
        requests.append(request)
        return httpx.Response(200, json={"Global Quote": {}})

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        alpha = AlphaVantage(http, "test")
        for i in range(25):
            assert await alpha.quotes([f"T{i}"]) == {}
        with pytest.raises(SourceError) as caught:
            await alpha.quotes(["SPY"])
        assert caught.value.status == 429 and len(requests) == 25
    finally:
        await http.close()
    limited = Http(
        "test",
        httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"Information": "standard API rate limit is 25 requests per day"}
            )
        ),
    )
    try:
        with pytest.raises(SourceError) as caught:
            await AlphaVantage(limited, "test").check()
        assert caught.value.status == 429
    finally:
        await limited.close()


@pytest.mark.asyncio
async def test_alpha_news_reads_per_ticker_because_multiple_tickers_are_an_and_filter():
    seen = []

    def endpoint(request):
        params = request.url.params
        assert params["time_from"] == "20261210T1500"
        assert params["function"] == "NEWS_SENTIMENT"
        seen.append(params["tickers"])
        return httpx.Response(
            200,
            json={
                "feed": [
                    {
                        "title": "A valid article",
                        "url": "https://press.example/article",
                        "time_published": "20261210T161213",
                        "source": "Press",
                        "ticker_sentiment": [{"ticker": params["tickers"]}],
                    }
                ]
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        alpha = AlphaVantage(http, "test", "75")
        rows = await alpha.news(["AAPL", "SPY"], datetime(2026, 12, 10, 15, tzinfo=UTC), 1)
        assert seen == ["AAPL", "SPY"]
        assert len(rows) == 1 and rows[0]["symbols"] == ["AAPL", "SPY"]
        assert rows[0]["published_at"] == "2026-12-10T16:12:13Z"
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_free_key_spaces_back_to_back_requests_by_more_than_a_second(pauses):
    http = Http("test", httpx.MockTransport(lambda _: httpx.Response(200, json={"Global Quote": {}})))
    try:
        alpha = AlphaVantage(http, "test")
        assert await alpha.quotes(["SPY"]) == {}
        assert pauses == []
        assert await alpha.quotes(["QQQ"]) == {}
        assert len(pauses) == 1 and 1 < pauses[0] <= av.FREE_SPACING
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_free_key_news_is_refused_locally_without_spending_the_daily_quota():
    def endpoint(request):
        raise AssertionError("no request expected")

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        with pytest.raises(SourceError) as caught:
            await AlphaVantage(http, "test").news(["AAPL"], datetime(2026, 12, 10, 15, tzinfo=UTC), 1)
        assert caught.value.status == 403
    finally:
        await http.close()


async def test_transcript_requires_the_issuer_and_fiscal_quarter_and_preserves_speakers():
    def endpoint(request):
        assert request.url.params["function"] == "EARNINGS_CALL_TRANSCRIPT"
        return httpx.Response(
            200,
            json={
                "symbol": "TEST",
                "quarter": "2031Q1",
                "transcript": [
                    {"speaker": "Operator", "content": "Welcome."},
                    {"speaker": "Example", "title": "CEO", "content": "Hello."},
                ],
            },
        )

    http = Http("test", transport=httpx.MockTransport(endpoint))
    try:
        src = AlphaVantage(http, "test")
        rows = await src.transcript("TEST", "2031Q1")
        assert [r["speaker"] for r in rows] == ["Operator", "Example"]
        for symbol, period in [("OTHER", "2031Q1"), ("TEST", "2031Q2")]:
            with pytest.raises(SourceError):
                await src.transcript(symbol, period)
    finally:
        await http.close()
