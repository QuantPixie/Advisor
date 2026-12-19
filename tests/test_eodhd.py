"""EODHD core and US options APIs, using the vendor's documented response shapes."""

from datetime import UTC, date, datetime

import httpx
import pytest

from advisor.config import Config
from advisor.connections import Connections
from advisor.settings import Settings
from advisor.sources import Http, SourceError
from advisor.sources.eodhd import EODHD
from advisor.store import Store

STAMP = datetime(2026, 12, 9, 14, 35, tzinfo=UTC)
EXPIRY = date(2027, 1, 15)


async def test_delayed_quotes_batch_and_remap_share_classes():
    def respond(request):
        assert request.url.host == "eodhd.com"
        assert request.url.path == "/api/real-time/BRK-B.US"
        assert request.url.params["s"] == "SPY.US"
        assert request.url.params["fmt"] == "json"
        assert request.url.params["api_token"] == "fixture"
        return httpx.Response(
            200,
            json=[
                {
                    "code": "BRK-B.US",
                    "close": 500,
                    "previousClose": 505,
                    "timestamp": STAMP.timestamp(),
                    "volume": 800,
                },
                {"code": "SPY.US", "close": "NA"},
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        eodhd = EODHD(http, "fixture")
        quotes = await eodhd.quotes(["BRK.B", "SPY"])
        assert quotes == {
            "BRK.B": {
                "price": 500,
                "prev_close": 505,
                "change_pct": pytest.approx((500 / 505 - 1) * 100),
                "day_volume": 800,
                "as_of": "2026-12-09T14:35:00Z",
            }
        }
        assert not eodhd.execution_quotes and not hasattr(eodhd, "option_quotes")
    finally:
        await http.close()


async def test_eodhd_split_adjusted_monthly_and_intraday_bars(monkeypatch):
    monkeypatch.setattr("advisor.sources.eodhd.market_day", lambda stamp=None: date(2026, 12, 10))
    monkeypatch.setattr("advisor.sources.eodhd.utcnow", lambda: datetime(2026, 12, 10, 19, tzinfo=UTC))

    def respond(request):
        if request.url.path == "/api/eod/AAPL.US":
            return httpx.Response(
                200,
                json=[
                    {
                        "date": "2026-12-08",
                        "open": 200,
                        "high": 206,
                        "low": 198,
                        "close": 204,
                        "volume": 120,
                        "adjusted_close": 99,
                    },
                    {
                        "date": "2026-12-09",
                        "open": 102,
                        "high": 103,
                        "low": 101,
                        "close": 103,
                        "volume": 80,
                    },
                ],
            )
        if request.url.path == "/api/splits/AAPL.US":
            return httpx.Response(200, json=[{"date": "2026-12-09", "split": "2.000000/1.000000"}])
        assert request.url.path == "/api/intraday/AAPL.US"
        assert request.url.params["interval"] == "5m"
        return httpx.Response(
            200,
            json=[
                {
                    "timestamp": int(STAMP.timestamp()) + 300,
                    "open": 102,
                    "high": 104,
                    "low": 101,
                    "close": 103,
                    "volume": 3,
                },
                {
                    "timestamp": int(STAMP.timestamp()),
                    "open": 101,
                    "high": 103,
                    "low": 100,
                    "close": 102,
                    "volume": 2,
                },
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        eodhd = EODHD(http, "fixture")
        assert (await eodhd.bars(["AAPL"], date(2026, 12, 1), "1mo"))["AAPL"] == [
            ["2026-12-01", 100, 103, 99, 103, 200],
        ]
        assert (await eodhd.bars(["AAPL"], STAMP, "15m"))["AAPL"] == [
            [int(STAMP.timestamp()) - 300, 101, 104, 100, 103, 5],
        ]
    finally:
        await http.close()


async def test_eodhd_options_window_returns_eod_greeks_but_no_trade_timestamp(monkeypatch):
    monkeypatch.setattr("advisor.sources.eodhd.market_day", lambda: date(2026, 12, 9))
    calls = []

    def respond(request):
        assert request.url.path == "/api/mp/unicornbay/options/contracts"
        calls.append(dict(request.url.params))
        attrs = {
            "contract": "AAPL270115C00300000",
            "underlying_symbol": "AAPL",
            "exp_date": EXPIRY.isoformat(),
            "type": "call",
            "strike": 300.0,
            "bid": 9.0,
            "ask": 9.5,
            "delta": 0.36,
            "gamma": 0.02,
            "volatility": 0.40,
            "theta": -0.1,
            "open_interest": 330,
            "bid_date": "2026-12-08 14:59:38",
            "tradetime": "2026-12-08",
        }
        return httpx.Response(
            200, json={"meta": {"offset": 0, "limit": 1000}, "data": [{"attributes": attrs}]}
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        eodhd = EODHD(http, "fixture")
        chain = await eodhd.option_chain(
            "AAPL",
            306,
            expiries=(date(2027, 1, 1), EXPIRY),
            strikes=(280, 320),
        )
        assert calls[0]["filter[underlying_symbol]"] == "AAPL"
        assert calls[0]["filter[strike_from]"] == "280"
        assert calls[0]["filter[exp_date_to]"] == EXPIRY.isoformat()
        assert chain[0]["iv"] == 0.4 and chain[0]["open_interest"] == 330
        assert chain[0]["quote_at"] is None and chain[0]["trade_at"] is None
        assert "EOD" in chain[0]["feed"]
        answer = await eodhd.analysis_chain("AAPL", 306)
        assert "filter[exp_date_to]" not in calls[1]
        assert answer["complete"] and answer["contracts"] == chain
    finally:
        await http.close()


async def test_eodhd_partial_options_results_are_marked_incomplete(monkeypatch):
    monkeypatch.setattr("advisor.sources.eodhd.market_day", lambda: date(2026, 12, 9))
    monkeypatch.setattr("advisor.sources.eodhd.CHAIN_PAGE", 1)
    offsets = []

    def respond(request):
        offsets.append(request.url.params["page[offset]"])
        if offsets[-1] == "1":
            return httpx.Response(403)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "attributes": {
                            "contract": "AAPL270115P00300000",
                            "underlying_symbol": "AAPL",
                            "exp_date": EXPIRY.isoformat(),
                            "type": "put",
                            "strike": 300,
                        }
                    }
                ]
            },
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        report = await EODHD(http, "fixture").analysis_chain("AAPL", 304)
        assert offsets == ["0", "1"]
        assert len(report["contracts"]) == 1
        assert not report["complete"] and "snapshot_failed" in report["issues"]
    finally:
        await http.close()


async def test_eodhd_news_links_multiple_watched_tickers_and_uses_iso_date():
    def respond(request):
        assert request.url.path == "/api/news"
        assert request.url.params["s"] in {"AAPL.US", "MSFT.US"}
        assert request.url.params["offset"] == "0"
        return httpx.Response(
            200,
            json=[
                {
                    "date": "2026-12-09T09:35:00-05:00",
                    "title": "Example news",
                    "content": "Summary",
                    "link": "https://example.com/story",
                    "symbols": ["AAPL.US", "MSFT.US", "EUR.FOREX"],
                }
            ],
        )

    http = Http("tests", httpx.MockTransport(respond))
    try:
        stories = await EODHD(http, "fixture").news(["AAPL", "MSFT"], datetime(2026, 12, 9, 14, tzinfo=UTC))
        assert len(stories) == 1 and stories[0]["symbols"] == ["AAPL", "MSFT"]
        assert stories[0]["published_at"] == "2026-12-09T14:35:00Z"
        assert stories[0]["publisher"] == "example.com"
    finally:
        await http.close()


async def test_eodhd_daily_quota_blocks_core_requests_but_not_marketplace():
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/api/real-time/AAPL.US":
            return httpx.Response(402, text="API Rate Limit Exceeded.")
        assert request.url.path == "/api/mp/unicornbay/options/contracts"
        return httpx.Response(200, json={"data": []})

    http = Http("tests", httpx.MockTransport(respond))
    try:
        eodhd = EODHD(http, "fixture")
        for _ in range(2):
            with pytest.raises(SourceError) as caught:
                await eodhd.check()
            assert caught.value.status == 429
        assert (await eodhd.analysis_chain("AAPL", 300))["contracts"] == []
        assert len(paths) == 2
    finally:
        await http.close()


@pytest.mark.parametrize(("name", "key"), [("eodhd", "api_token"), ("fmp", "api_key")])
async def test_extra_news_feed_is_opt_in_and_keeps_stock_prices_wired(tmp_path, name, key):
    config = Config(host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="", demo=False)
    store = Store(config.data_dir / "test.sqlite3")
    http = Http("tests")
    try:
        settings = Settings(store)
        settings.update({"sources": {"market": name, f"{name}_{key}": "fixture"}})
        connections = Connections(http, store, settings, config)
        market, feeds, broker = connections.wired()
        assert market.name == name and not feeds and broker is None
        settings.update({"sources": {f"{name}_news": True}})
        assert connections.wired() == (market, [market], None)
    finally:
        await http.close()
        store.close()
