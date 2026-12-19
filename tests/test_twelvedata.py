"""Twelve Data tests based on its quote and time series OpenAPI."""

from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources import twelvedata as td
from advisor.sources.twelvedata import TwelveData


async def test_twelve_data_next_report_and_two_directions_charge_the_published_credits():
    calls = []

    def endpoint(request):
        q = request.url.params
        calls.append(request.url.path)
        assert "credits" not in q
        if request.url.path == "/earnings":
            assert q["period"] == "next" and q["symbol"] == "AAPL"
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "meta": {"symbol": "AAPL", "currency": "USD"},
                    "earnings": [{"date": "2027-01-08", "time": "Pre Market", "eps_actual": 0}],
                },
            )
        assert q["country"] == "USA" and q["outputsize"] == "3"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "values": [
                    {"symbol": "BBB", "last": 12, "percent_change": -2.3 if q["direction"] == "losers" else 8}
                ],
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        start, end = date(2026, 12, 31), date(2027, 1, 31)
        with pytest.raises(SourceError):
            await TwelveData(http, "test").earnings_dates(["AAPL"], start, end)
        with pytest.raises(SourceError):
            await TwelveData(http, "test", "199").movers(3)
        assert not calls
        a = TwelveData(http, "test", "220")
        day = await a.earnings_dates(["AAPL", "AAPL"], start, end)
        assert day["AAPL"] == [{"date": "2027-01-08", "session": "before_open", "reported": True}]
        assert (await a.movers(3))["losers"][0]["percent_change"] == -2.3
        with pytest.raises(SourceError) as denied:
            await a.quotes(["AAPL"])
        assert denied.value.status == 429
        assert calls == ["/earnings", "/market_movers/stocks", "/market_movers/stocks"]
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_twelve_data_bounds_us_quotes_and_uses_last_update_time():
    def endpoint(request):
        assert request.url.path == "/quote"
        assert request.url.params["country"] == "United States"
        assert request.headers["Authorization"] == "apikey test"
        assert "apikey" not in request.url.params
        return httpx.Response(
            200,
            json={
                "symbol": request.url.params["symbol"],
                "currency": "USD",
                "close": "110.5",
                "previous_close": "110.0",
                "volume": "100",
                "timestamp": 1796913000,
                "last_update_at": "2026-12-10T15:00:00+00:00",
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        twelve = TwelveData(http, "test")
        read = (await twelve.quotes(["SPY"]))["SPY"]
        assert read["price"] == 110.5
        assert read["as_of"] == "2026-12-10T15:00:00Z"
        assert read["day_volume"] == 100
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_twelve_data_pages_by_oldest_bar_and_keeps_opening_timestamps(monkeypatch):
    monkeypatch.setattr(td, "PAGE", 2)
    ends = []

    def row(day, dollars):
        return {
            "datetime": f"2026-12-{day} 14:30:00",
            "open": dollars,
            "high": dollars,
            "low": dollars,
            "close": dollars,
            "volume": "100",
        }

    def endpoint(request):
        params = request.url.params
        assert request.url.path == "/time_series"
        assert params["interval"] == "1min" and params["timezone"] == "UTC"
        assert params["start_date"] == "2026-12-08T14:30:00"
        assert params["adjust"] == "splits"
        ends.append(params.get("end_date"))
        return httpx.Response(
            200,
            json={
                "meta": {"symbol": "SPY", "currency": "USD"},
                "status": "ok",
                "values": [row("08", 501)] if len(ends) > 1 else [row("10", 504), row("09", 505)],
            },
        )

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        twelve = TwelveData(http, "test")
        bars = (await twelve.bars(["SPY"], datetime(2026, 12, 8, 14, 30, tzinfo=UTC), "1m"))["SPY"]
        assert [bar[4] for bar in bars] == [501, 505, 504]
        assert bars[0][0] == int(datetime(2026, 12, 8, 14, 30, tzinfo=UTC).timestamp())
        assert ends == [None, "2026-12-09T14:29:59"]
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_twelve_data_basic_budget_and_payload_quota_count_credits():
    sent = []

    def endpoint(request):
        sent.append(request)
        return httpx.Response(200, json={"code": 429, "status": "error", "message": "API credits exhausted"})

    http = Http("test", httpx.MockTransport(endpoint))
    try:
        twelve = TwelveData(http, "test")
        for _ in range(9):
            with pytest.raises(SourceError) as caught:
                await twelve.daily_bars(["SPY"], date(2026, 12, 10))
            assert caught.value.status == 429
        assert len(sent) == 8
    finally:
        await http.close()
