from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.connections import SECRET_FIELDS, describe_providers
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.intrinio import Intrinio

NOW = datetime(2026, 12, 11, 16, tzinfo=UTC)
BAR = {"open": 12, "high": 15, "low": 11, "close": 14, "volume": 30}


def adapter(handler, stock="", options="", intervals=""):
    def respond(request):
        assert request.url.host == "api-v2.intrinio.com" and request.url.scheme == "https"
        assert request.url.params["api_key"] == "test-key"
        return handler(request)

    http = Http("test", httpx.MockTransport(respond))
    return http, Intrinio(http, "test-key", stock, options, intervals)


async def test_quote_uses_selected_source_and_keeps_market_volume_distinct():
    async def use(stock):
        def respond(request):
            assert request.url.path == "/securities/SPY/realtime_price"
            assert request.url.params["source"] == stock
            return httpx.Response(
                200,
                json={
                    "last_price": 510,
                    "last_time": "2026-12-11T15:40:00Z",
                    "eod_close_price": 500,
                    "bid_price": 509,
                    "ask_price": 511,
                    "exchange_volume": 123,
                },
            )

        http, source = adapter(respond, stock)
        try:
            await source.check()
            result = (await source.quotes(["SPY"]))["SPY"]
            assert result["price"] == 510 and result["prev_close"] == 500
            assert result["day_volume"] is None  # exchange_volume is not the whole market
            assert result["as_of"] == "2026-12-11T15:40:00Z" and result["bid"] == 509
            assert not execution_quotes(source)
        finally:
            await http.close()

    await use("delayed_sip")
    await use("nasdaq_basic")
    assert "intrinio_api_key" in SECRET_FIELDS
    assert describe_providers()["intrinio"]["news_switch"] == "intrinio_news"


async def test_end_of_day_quote_skips_unfinished_interval_and_history_is_adjusted(monkeypatch):
    monkeypatch.setattr("advisor.sources.intrinio.utcnow", lambda: NOW)
    history = [
        BAR
        | {
            "date": "2026-12-10",
            "adj_open": 6,
            "adj_high": 7.5,
            "adj_low": 5.5,
            "adj_close": 7,
            "adj_volume": 60,
        }
    ]

    def respond(request):
        assert request.url.path == "/securities/SPY/prices"
        assert request.url.params["frequency"] == "daily"
        rows = (
            history
            if "end_date" in request.url.params
            else [
                BAR | {"date": "2026-12-11", "intraperiod": True},
                *history,
                BAR | {"date": "2026-12-09", "close": 13},
            ]
        )
        return httpx.Response(200, json={"stock_prices": rows, "next_page": None})

    http, source = adapter(respond, "eod")
    try:
        got = (await source.quotes(["SPY"]))["SPY"]
        assert got["price"] == 14 and got["prev_close"] == 13
        assert got["as_of"] == "2026-12-10T05:00:00Z"
        assert (await source.daily_bars(["SPY"], date(2026, 12, 8)))["SPY"] == [
            ["2026-12-10", 6, 7.5, 5.5, 7, 60]
        ]
    finally:
        await http.close()


async def test_intraday_uses_distinct_feed_and_cursor_then_sorts(monkeypatch):
    monkeypatch.setattr("advisor.sources.intrinio.utcnow", lambda: NOW)
    calls = []

    def respond(request):
        assert request.url.path == "/securities/AAPL/prices/intervals"
        q = request.url.params
        assert q["source"] == "nasdaq_basic_last_sale"
        assert q["interval_size"] == "5m" and q["timezone"] == "UTC" and q["split_adjusted"] == "true"
        assert q["start_date"] == "2026-12-11" and q["start_time"] == "14:30:00"
        assert q["page_size"] == "100"
        cursor = q.get("next_page")
        calls.append(cursor)
        at = "14:45" if cursor else "14:50"
        return httpx.Response(
            200,
            json={
                "intervals": [BAR | {"time": f"2026-12-11T{at}:00Z"}],
                "next_page": None if cursor else "next",
            },
        )

    http, source = adapter(respond, "nasdaq_basic", intervals="nasdaq_basic_last_sale")
    try:
        result = await source.bars(["AAPL"], datetime(2026, 12, 11, 14, 30, tzinfo=UTC), "5m")
        expected = [int(datetime(2026, 12, 11, 14, minute, tzinfo=UTC).timestamp()) for minute in (45, 50)]
        assert [row[0] for row in result["AAPL"]] == expected and calls == [None, "next"]
    finally:
        await http.close()


@pytest.mark.parametrize("mode", ["realtime", "eod"])
async def test_option_expiration_chain_keeps_missing_greeks_and_reports_partial(mode, monkeypatch):
    monkeypatch.setattr("advisor.sources.intrinio.market_day", lambda *args: NOW.date())
    alpha = "2027-01-15"
    beta = "2027-02-19"

    def respond(request):
        path = request.url.path
        if "/expirations/" in path:
            assert path == f"/options/expirations/AAPL/{mode}"
            return httpx.Response(200, json={"expirations": [alpha, beta]})
        if beta in path:
            return httpx.Response(403)
        assert path == f"/options/chain/AAPL/{alpha}/{mode}"
        assert request.url.params["include_related_symbols"] == "true"
        option = {"code": "AAPL  270115P00125000", "type": "put", "strike": 125, "expiration": alpha}
        if mode == "realtime":
            assert request.url.params["show_stats"] == "true"
            row = {
                "option": option,
                "price": {"ask": 2.1, "bid": 2, "open_interest": 30},
                "stats": {"delta": -0.2, "implied_volatility": 0.3},
            }
        else:
            row = {
                "option": option,
                "prices": {
                    "close_ask": 2.1,
                    "close_bid": 2,
                    "open_interest": 30,
                    "delta": -0.2,
                    "implied_volatility": 0.3,
                },
            }
        return httpx.Response(
            200, json={"chain": [row, {"option": option | {"code": "AAPL  270115P00135000", "strike": 135}}]}
        )

    http, source = adapter(respond, "iex", mode)
    try:
        selected = await source.option_chain(
            "AAPL", 125, expiries=(date.fromisoformat(alpha), date.fromisoformat(alpha)), strikes=(125, 125)
        )
        assert [(row["bid"], row["ask"], row["delta"], row["open_interest"]) for row in selected] == [
            (2, 2.1, -0.2, 30)
        ]
        broad = await source.analysis_chain("AAPL", 125)
        assert not broad["complete"] and set(broad["issues"]) == {"unquoted", "snapshot_refused"}
        assert broad["contracts"][1]["ask"] is None
    finally:
        await http.close()


async def test_news_uses_public_links_and_merges_story_tags():
    pages = []
    shell = {
        "id": "news-1",
        "title": "News",
        "publication_date": "2026-12-11T15:55:00Z",
        "summary": "<p>Published summary</p>",
        "url": "https://news.example/story",
        "source": "Publisher",
    }

    def respond(request):
        assert request.url.path in ("/companies/AAPL/news", "/companies/MSFT/news")
        cursor = request.url.params.get("next_page")
        pages.append(cursor)
        data = [] if cursor else [shell, shell | {"id": "invalid", "url": "javascript:alert(1)"}]
        return httpx.Response(200, json={"news": data, "next_page": None if cursor else "cursor"})

    http, source = adapter(respond)
    try:
        result = await source.news(["AAPL", "MSFT"], datetime(2026, 12, 11, 15, tzinfo=UTC), 2)
        assert [item["uid"] for item in result] == ["intrinio:news-1"]
        assert result[0]["symbols"] == ["AAPL", "MSFT"] and result[0]["summary"] == "Published summary"
        assert pages == [None, "cursor", None, "cursor"]
    finally:
        await http.close()


async def test_disabled_options_does_not_call_api():
    http, source = adapter(lambda request: pytest.fail(str(request.url)))
    try:
        assert await source.option_chain("AAPL", 100) == []
        assert (await source.analysis_chain("AAPL", 100))["issues"] == ["terms_unavailable"]
        with pytest.raises(SourceError):
            await source.bars(["AAPL"], NOW, "2m")
    finally:
        await http.close()
