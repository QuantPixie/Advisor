from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.connections import describe_providers
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.marketstack import Marketstack

NOW = datetime(2026, 12, 11, 18, tzinfo=UTC)
EOD = {
    "symbol": "SPY",
    "exchange": "ARCX",
    "date": "2026-12-10T00:00:00+0000",
    "open": 22,
    "close": 23,
    "high": 24,
    "low": 21,
    "volume": 30,
    "adj_open": 11,
    "adj_close": 11.5,
    "adj_high": 12,
    "adj_low": 10.5,
    "adj_volume": 60,
}


def adapter(handler, plan=""):
    def respond(request):
        assert request.url.host == "api.marketstack.com" and request.url.scheme == "https"
        assert request.url.params["access_key"] == "test-key"
        return handler(request)

    http = Http("test", httpx.MockTransport(respond))
    return http, Marketstack(http, "test-key", plan)


async def test_free_caches_quotes_and_history_by_trading_day(monkeypatch):
    monkeypatch.setattr("advisor.sources.marketstack.utcnow", lambda: NOW)
    monkeypatch.setattr("advisor.sources.marketstack.PLANS", {"free": 2})
    calls = []

    def respond(request):
        calls.append(request.url.path)
        assert request.url.params["symbols"] == "SPY"
        if request.url.path == "/v2/eod/latest":
            return httpx.Response(200, json={"data": [EOD]})
        assert request.url.path == "/v2/eod"
        assert request.url.params["date_from"] == "2025-12-11"  # a year of history at most
        assert request.url.params["date_to"] == "2026-12-10"
        return httpx.Response(200, json={"data": [EOD], "pagination": {"total": 1, "offset": 0}})

    http, source = adapter(respond)
    try:
        await source.check()
        assert (await source.quotes(["SPY"]))["SPY"]["price"] == 23
        quote = (await source.quotes(["SPY"]))["SPY"]
        assert quote["as_of"] == "2026-12-10T05:00:00Z"
        daily = await source.daily_bars(["SPY"], date(2010, 1, 1))
        assert daily["SPY"] == [["2026-12-10", 11, 12, 10.5, 11.5, 60]]
        monthly = await source.bars(["SPY"], date(2015, 1, 1), "1mo")
        assert monthly["SPY"] == [["2026-12-01", 11, 12, 10.5, 11.5, 60]]
        with pytest.raises(SourceError) as failed:
            await source.quotes(["AAPL"])
        assert failed.value.status == 429 and calls == ["/v2/eod/latest", "/v2/eod"]
        assert not execution_quotes(source)
        assert describe_providers()["marketstack"]["news_poll"] is None
    finally:
        await http.close()


async def test_https_failure_does_not_follow_redirect_or_try_http(monkeypatch):
    monkeypatch.setattr("advisor.sources.marketstack.utcnow", lambda: NOW)
    seen = []

    def respond(request):
        seen.append(request.url.host)
        return httpx.Response(
            302, headers={"Location": "http://api.marketstack.com/v2/eod/latest?access_key=test-key"}
        )

    http, source = adapter(respond)
    try:
        with pytest.raises(SourceError) as failed:
            await source.check()
        assert failed.value.status == 302 and "test-key" not in str(failed.value)
        assert seen == ["api.marketstack.com"]
    finally:
        await http.close()


async def test_basic_uses_reference_price_only_and_refuses_unsupported_minute_bars(monkeypatch):
    monkeypatch.setattr("advisor.sources.marketstack.utcnow", lambda: NOW)

    def respond(request):
        assert request.url.path == "/v2/intraday/latest" and request.url.params["symbols"] == "BRK-B"
        assert request.url.params["interval"] == "15min"
        return httpx.Response(
            200,
            json={
                "data": [
                    EOD
                    | {
                        "symbol": "BRK-B",
                        "exchange": "IEXG",
                        "date": "2026-12-11T17:15:00Z",
                        "last": None,
                        "marketstack_last": 26,
                    }
                ]
            },
        )

    http, source = adapter(respond, "basic")
    try:
        result = (await source.quotes(["BRK.B"]))["BRK.B"]
        assert result["price"] == 26 and result["day_volume"] is None
        assert result["as_of"] == "2026-12-11T17:15:00Z" and not execution_quotes(source)
        with pytest.raises(SourceError):
            await source.bars(["BRK.B"], NOW, "1m")
    finally:
        await http.close()


async def test_professional_last_trade_and_intraday_pagination(monkeypatch):
    monkeypatch.setattr("advisor.sources.marketstack.utcnow", lambda: NOW)

    def respond(request):
        if request.url.path == "/v2/stockprice":
            assert request.url.params["ticker"] == "SPY"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ticker": "SPY",
                            "currency": "USD",
                            "exchange_code": "ARCX",
                            "price": "21.50",
                            "trade_last": "2026-12-11T12:05:00-05:00",
                        }
                    ]
                },
            )
        assert request.url.path == "/v2/intraday" and request.url.params["interval"] == "5min"
        assert request.url.params["after_hours"] == "true"
        offset = int(request.url.params["offset"])
        at = f"2026-12-11T17:{5 * offset:02}:00Z"
        row = EOD | {"date": at}
        return httpx.Response(200, json={"pagination": {"offset": offset, "total": 2}, "data": [row]})

    http, source = adapter(respond, "professional")
    try:
        quote = (await source.quotes(["SPY"]))["SPY"]
        assert quote["price"] == 21.5 and quote["as_of"] == "2026-12-11T17:05:00Z"
        start = datetime(2026, 12, 11, 17, tzinfo=UTC)
        bars = (await source.bars(["SPY"], start, "5m"))["SPY"]
        assert bars == [[int(start.timestamp()) + idx * 300, 22, 24, 21, 23, 30] for idx in range(2)]
    finally:
        await http.close()
