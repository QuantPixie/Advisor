"""Changing one read role must leave independent roles alone, even with replies in flight."""

from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime

import httpx
import pytest
import test_service
import test_track
from fastapi.testclient import TestClient
from test_connections import config

from advisor import community
from advisor.api import create_app
from advisor.assistant import Unanswerable
from advisor.connections import PROVIDERS, describe_providers
from advisor.engine import Engine
from advisor.livebars import LiveBars
from advisor.settings import MASK, Settings
from advisor.source_checks import check_source, checks
from advisor.sources import Http, SourceError, execution_options, execution_quotes
from advisor.sources.alpaca import Alpaca
from advisor.sources.demo import DemoMarket
from advisor.sources.stream import Pushed
from advisor.sources.tradier import Tradier
from advisor.store import Store
from advisor.trading import TradingRefused
from advisor.util import MARKET_TZ

engine_fixture = test_service.engine

SPLIT = {
    "market": "finnhub",
    "market_pinned": True,
    "finnhub_api_key": "q",
    "history": "tiingo",
    "tiingo_api_key": "h",
    "intraday": "fmp",
    "fmp_api_key": "bars",
    "chart_stream": "twelvedata",
    "twelvedata_api_key": "ticks",
    "options": "orats",
    "orats_api_token": "chain",
    "finnhub_news": True,
    "fmp_news": True,
    "fmp_calendar": True,
    "movers": "fmp",
}


async def test_market_credentials_never_follow_a_redirect_or_accept_its_payload():
    hosts = []

    def redirect(request):
        hosts.append(request.url.host)
        return httpx.Response(
            307,
            headers={"Location": "https://elsewhere.invalid/quotes"},
            json={"AAPL": {"latestTrade": {"p": 1}}},
        )

    http = Http("demo", httpx.MockTransport(redirect))
    try:
        for provider in (Alpaca(http, "PKsample", "demo"), Tradier(http, "demo")):
            with pytest.raises(SourceError, match="307") as failed:
                await provider.quotes(["AAPL"])
            assert not failed.value.refused
        assert hosts == ["data.alpaca.markets", "api.tradier.com"]
    finally:
        await http.close()


async def test_routes_do_not_advertise_a_subscription_before_the_first_read(engine_fixture):
    def answer(request):
        if request.url.path.endswith("/user/profile"):
            return httpx.Response(200, json={"profile": {"account": []}})
        if request.url.path.endswith("/quotes/latest"):
            return httpx.Response(200, json={"quotes": {}})
        return httpx.Response(200, json={"AAPL": {"latestTrade": {"p": 100}}})

    http = Http("demo", httpx.MockTransport(answer))
    routes = engine_fixture.connections.routes
    try:
        market = Alpaca(http, "PKsample", "demo")
        initial = routes(market, None)
        assert initial["quotes_pending"] and not initial["execution_quotes"]
        assert initial["options_pending"] and not initial["execution_options"]
        await market.quotes(["AAPL"])
        assert routes(market, None)["execution_quotes"] and routes(market, None)["options_pending"]
        await market.option_quotes(["AAPL260116C00100000"])
        assert routes(market, None)["execution_options"]
        market._quote_shapes.pop(0)
        assert not routes(market, None)["execution_options"]
        tradier = Tradier(http, "demo")
        assert routes(tradier, None)["quotes_pending"] and not routes(tradier, None)["execution_quotes"]
        await tradier._environment()
        assert routes(tradier, None)["execution_quotes"] and not routes(tradier, None)["options_pending"]
    finally:
        await http.close()


def test_environment_keys_do_not_migrate_into_the_wrong_role(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "PKREAD")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "prices-only")
    monkeypatch.setenv("ADVISOR_SOURCE_FMP_API_KEY", "read-only-fmp")
    monkeypatch.setenv("RTPR_API_KEY", "private-wire")
    with closing(Store(tmp_path / "sources.sqlite3")) as store:
        settings = Settings(store)
        assert not any(
            value for key, value in settings["broker"].items() if not key.endswith("_order_stream")
        )
        assert settings["sources"]["fmp_api_key"] == "read-only-fmp"
        public = settings.public()
        assert public["sources"]["rtpr_api_key"].startswith(MASK)
        settings.update(public)
        assert "private-wire" not in str(store.load_settings())
        assert "read-only-fmp" not in str(store.load_settings())
        monkeypatch.setenv("BROKER", "alpaca")
        monkeypatch.setenv("ALPACA_TRADING_KEY_ID", "PKACCOUNT")
        monkeypatch.setenv("ALPACA_TRADING_SECRET_KEY", "orders-only")
        settings = Settings(store)
        assert settings["broker"]["alpaca_secret_key"] == "orders-only"


async def test_legacy_and_current_volatility_observations_keep_their_own_feeds(engine_fixture, monkeypatch):
    e = engine_fixture
    symbol = "AAPL"
    day = "2026-11-10"
    e.store.save_options_day(symbol, day, {"atm_iv": 41})
    e.apply_settings({"sources": {"alpaca_key_id": "PKdemo", "alpaca_secret_key": "test"}})
    r = e.research
    monkeypatch.setattr(r.market, "option_chain", DemoMarket().option_chain)
    first = r._option_feed()
    data = await r.options_view(symbol, 100, None, fresh=True)
    assert data["iv_history_days"] == 0
    assert len(e.store.options_history(symbol, source=first)) == 1
    r.market._chain_shapes.pop(0)
    second = r._option_feed()
    assert r.chain(symbol) is None
    assert second != first and not e.store.options_history(symbol, source=second)
    assert (await r.options_view(symbol, 100, None, fresh=True))["iv_history_days"] == 0
    assert len(e.store.options_history(symbol, source=second)) == 1
    assert len(e.store.options_history(symbol, source=first)) == 1
    assert e.store.options_history(symbol)[0]["atm_iv"] == 41


async def test_independent_option_research_keeps_its_history_but_cannot_price_orders(
    engine_fixture, monkeypatch
):
    e = engine_fixture
    e.apply_settings(
        {"sources": SPLIT | {"options": "alpaca", "alpaca_key_id": "PKdemo", "alpaca_secret_key": "test"}}
    )
    r, symbol = e.research, "AAPL"
    assert r.market.name == "finnhub" and r.options_provider.name == "alpaca"
    first = r._option_feed()
    e.store.save_options_day(symbol, "2026-11-10", {"atm_iv": 50}, source=first)
    e.store.cache_put(r._options_key(symbol), {"feed": "stale"})

    async def denied(*args, **kwargs):
        raise SourceError("alpaca", "denied", 403)

    monkeypatch.setattr(r.options_provider, "option_chain", denied)
    assert await r.options_view(symbol, 100, None) is None
    monkeypatch.setattr(r.options_provider, "option_chain", DemoMarket().option_chain)
    assert (await r.options_view(symbol, 100, None))["iv_history_days"] == 1
    assert r.chain(symbol)["research_only"]
    assert len(e.store.options_history(symbol, source=first)) == 2
    assert not execution_options(r.market)
    assert not e.connections.routes(r.market, r.broker)["execution_options"]
    assert await r.options_view(symbol, None, None) is None
    r.options_provider._chain_shapes.pop(0)
    assert r.chain(symbol) is None
    assert (await r.options_view(symbol, 100, None))["iv_history_days"] == 0
    assert len(e.store.options_history(symbol, source=r._option_feed())) == 1
    assert e.store.options_history(symbol) == []


async def test_a_snapshot_cannot_return_after_an_independent_source_changed(engine_fixture, monkeypatch):
    e = engine_fixture
    original = e.research.company

    async def switch(*args):
        e.apply_settings({"sources": {"robinhood_calendar": False}})
        return await original(*args)

    monkeypatch.setattr(e.research, "company", switch)
    with pytest.raises(SourceError) as caught:
        await e.research.snapshot({"symbol": "AAPL"}, options=False)
    assert caught.value.status == 409


async def test_no_alpaca_moomoo_or_robinhood_required(engine_fixture):
    e = engine_fixture
    e.apply_settings({"sources": SPLIT, "broker": {"provider": "tradier", "tradier_access_token": "account"}})
    c, r = e.connections, e.research
    assert c.routes(r.market, r.broker)["active"] == {
        "market": "finnhub",
        "history": "tiingo",
        "intraday": "fmp",
        "chart_stream": "twelvedata",
        "options": "orats",
        "movers": "fmp",
        "broker": "tradier",
    }
    assert set(c.routes(r.market, r.broker)["calendars"]) == {"fmp", "finnhub"}
    assert {s.name for s in e.newsroom.feeds} == {"fmp", "finnhub"}
    assert c.routes(r.market, r.broker)["execution_quotes"] is False
    assert not c.routes(r.market, r.broker)["execution_options"]
    before = (r.market, r.market_revision, r.broker, r.history, r.intraday)
    epoch = e.live.epoch
    e.apply_settings({"sources": {"chart_stream": "off", "fmp_news": False, "options": "off"}})
    assert before == (r.market, r.market_revision, r.broker, r.history, r.intraday)
    assert r.options_provider is None and c.chart_stream is None and e.live.epoch != epoch
    assert [s.name for s in e.newsroom.feeds] == ["finnhub"]
    e.apply_settings({"sources": {"finnhub_api_key": ""}})
    assert r.market is None and r.broker is before[2] and "market" in c.problems
    assert r.history.name == "tiingo" and r.intraday.name == "fmp"
    e.apply_settings({"sources": {"market_pinned": False}})
    assert r.market.name == "tiingo"


async def test_a_history_only_adapter_can_draw_without_a_primary_or_an_account(engine_fixture, monkeypatch):
    class DailyOnly:
        name = "tiingo"
        label = "Historical sample"
        daily_bars = DemoMarket().daily_bars

    provider = replace(
        PROVIDERS["tiingo"],
        capabilities=("history",),
        requires=(),
        news_poll=0,
        news_opt_in=False,
        build=lambda *_: DailyOnly(),
    )
    monkeypatch.setitem(PROVIDERS, "tiingo", provider)
    assert describe_providers()["tiingo"]["capabilities"] == ["history"]
    e = engine_fixture
    e.apply_settings({"sources": {"tiingo_api_key": "sample", "history": "tiingo", "intraday": "off"}})
    assert e.research.market is None and e.research.intraday is None and e.research.broker is None
    chart = await e.chart("AAPL", "1d", "1M", False)
    assert chart["bars"] and chart["live"]["source"] == DailyOnly.label
    assert not e.newsroom.feeds and not execution_quotes(e.research.history)
    # A provider that exposes only daily OHLCV can still supply the longer charts
    # and closed-session comparisons. None of these can create a current price.
    month = (await e.chart("AAPL", "1mo", "ALL", False))["bars"][-1]
    days = [bar for bar in chart["bars"] if bar[0][:7] == month[0][:7]]
    assert month[0].endswith("-01") and month[4] == days[-1][4]
    assert month[5] == sum(day[5] for day in days)
    e.store.add_watch("AAPL", "Apple", None)
    around = await e.research.setting({"symbol": "AAPL", "sector_etf": "XLK"}, None)
    assert around["last_session"] and around["sector"]
    test_track.advised(e, "AAPL", "buy", 40, mode="live")
    test_track.advised(e, "AAPL", "avoid", 40, mode="simulated")
    card = await e.scorecard()
    assert card["views"][0]["horizons"][5]["count"] == 1 and not card["views"][2]["count"]
    assert not card["rows"] and e.research.quote("AAPL") is None


async def test_adapter_can_supply_just_its_own_chart_stream(engine_fixture, monkeypatch):
    minute = int(datetime(2026, 12, 9, 10, 5, tzinfo=MARKET_TZ).timestamp())

    class Wire:
        def __init__(self):
            self.status = {"state": "live", "last": minute + 1}

        async def batches(self, following):
            part = Pushed()
            part.since = {"AAPL": minute + 1}
            part.built = {"AAPL": {minute: [40, 42, 39, 42, 815]}}
            yield part

    class StreamOnly:
        name = "twelvedata"
        label = "Minute stream"
        chart_wire = Wire()

    provider = replace(
        PROVIDERS[StreamOnly.name], capabilities=("chart_stream",), build=lambda *_: StreamOnly()
    )
    monkeypatch.setitem(PROVIDERS, StreamOnly.name, provider)
    e = engine_fixture
    e.apply_settings({"sources": {"twelvedata_api_key": "sample", "chart_stream": StreamOnly.name}})
    e.live = LiveBars(lambda: minute + 12)
    assert e.research.market is e.research.history is e.research.intraday is e.research.broker is None
    stream = e._listeners()["chart"]
    assert stream.chart_wire is StreamOnly.chart_wire and e._listeners()["price"] is None
    await e._read_chart(stream)
    chart = await e.chart("AAPL", "1m", "1D", False)
    assert chart["bars"] == [[minute, 40, 42, 39, 42, 815]]
    assert chart["live"]["provisional"] and not e.research.quote("AAPL")
    assert e._chart_status()["state"] == "live"


async def test_quote_only_keys_never_receive_a_history_request(engine_fixture):
    e = engine_fixture
    e.apply_settings(
        {
            "sources": {
                "market": "tastytrade",
                "market_pinned": True,
                "tastytrade_client_secret": "secret",
                "tastytrade_refresh_token": "grant",
                "tastytrade_environment": "sandbox",
            }
        }
    )
    assert e.research.market is None and "market" in e.connections.problems
    e.apply_settings({"sources": {"market_pinned": False}})
    assert e.research.market.name == "demo"  # no eligible REST quotes, even in automatic mode
    e.apply_settings({"sources": {"market_pinned": True, "tastytrade_environment": "production"}})
    assert e.research.market.name == "tastytrade" and e.research.history is e.research.intraday is None
    assert await e.research.bars("AAPL") == []
    assert not e.research.broker
    e.apply_settings({"sources": {"tiingo_api_key": "demo", "history": "tiingo"}})
    assert e.research.intraday is e.research.history and e.research.history.name == "tiingo"
    assert e.research.market.name == "tastytrade" and not execution_quotes(e.research.market)


async def test_a_quote_without_any_history_still_prices_the_watchlist_and_stock(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": {**SPLIT, "history": "off", "intraday": "off", "options": "off"}})
    e.store.add_watch("AAPL", "Example", None)

    async def quote(symbols):
        return {s: {"price": 102, "prev_close": 100, "change_pct": 2} for s in symbols}

    monkeypatch.setattr(e.research.market, "quotes", quote)
    await e.research.refresh_quotes(["AAPL"])
    overview = await e.overview()
    for item in (overview["watchlist"][0], overview["benchmark"]):
        assert item["price"] == 102 and item["change_pct"] == 2
        assert item["trend"] is item["volatility_gauge"] is None
    stock = await e.stock("AAPL")
    assert stock["market"] is stock["options"] is None
    assert stock["quote"]["price"] == 102 and not overview["watchlist"][0]["sparkline"]


async def test_individual_reads_honour_public_toggles_and_limited_bar_plans(engine_fixture, monkeypatch):
    e = engine_fixture
    assert "news.google_news" not in checks(e) and "news.sec_filings" not in checks(e)
    e.apply_settings({"sources": {**SPLIT, "google_news": True, "sec_filings": True}})

    async def google(symbol, name, since, days):
        assert symbol == "AAPL"
        return [{}]

    async def lookup(symbol):
        return {"cik": "demo"}

    async def filings(symbol, cik, since, *, refresh=False):
        assert cik == "demo" and refresh
        return {"articles": [{}]}

    async def bars(symbols, start, interval):
        assert interval == "15m"
        return {symbols[0]: [[]]}

    monkeypatch.setattr(e.rss, "google_news", google)
    monkeypatch.setattr(e.sec, "lookup", lookup)
    monkeypatch.setattr(e.sec, "company", filings)
    monkeypatch.setattr(e.research.intraday, "bars", bars)
    for role in ("news.google_news", "news.sec_filings", "intraday"):
        assert (await check_source(e, role))["count"] == 1
    assert not e.store.news_sources()
    e.apply_settings({"sources": {"google_news": False, "sec_filings": False}})
    assert not (await check_source(e, "news.sec_filings"))["ok"]


async def test_optional_news_push_shares_the_selected_chart_socket_but_not_its_data(
    engine_fixture, monkeypatch
):
    e = engine_fixture
    e.store.add_watch("AAPL", "Example", None)
    e.apply_settings({"sources": {**SPLIT, "chart_stream": "finnhub"}})
    assert e._listeners()["chart"] is None
    old = e.connections.shared["finnhub"]
    assert old.chart and not old.news
    e.apply_settings({"sources": {"finnhub_news_push": True}})
    selected = e.connections.shared["finnhub"]
    assert selected.chart and selected.news and selected.source is old.source
    seen = []

    async def stream(following, *, news):
        assert following() == ["AAPL", "SPY"] and news() == ["AAPL"]
        yield Pushed({"AAPL": (100, "2026-12-09T15:30:00Z")})
        yield [{"uid": "finnhub:1111"}]
        e.apply_settings({"sources": {"finnhub_news": False}})
        yield [{"uid": "finnhub:2222"}]

    monkeypatch.setattr(selected.source.chart_wire, "batches", stream)
    monkeypatch.setattr(e.newsroom, "ingest_watched", lambda stories: seen.extend(stories) or [])
    await e._read_shared(selected)
    assert seen == [{"uid": "finnhub:1111"}]
    assert not e.research.quote("AAPL")
    assert not e.connections.shared["finnhub"].news
    e.apply_settings({"sources": {"chart_stream": "off"}})
    assert not e.connections.shared


async def test_legacy_defaults_and_entitlement_checks(engine_fixture):
    e = engine_fixture
    e.apply_settings(
        {
            "sources": {
                "alpaca_key_id": "PKTEST",
                "alpaca_secret_key": "data",
                "alphavantage_api_key": "alpha",
                "tiingo_api_key": "tiingo",
                "massive_api_key": "basic",
                "marketstack_api_key": "ms",
            }
        }
    )
    c, r = e.connections, e.research
    assert c.chart_stream is r.intraday is r.history is r.market
    assert e._listeners()["price"] is r.market and e._listeners()["chart"] is None
    assert e.newsroom.feeds == [r.market]
    e.apply_settings(
        {
            "sources": {
                "chart_stream": "massive",
                "options": "alphavantage",
                "intraday": "alphavantage",
                "tiingo_news": True,
                "alpaca_news": False,
            }
        }
    )
    assert not e.newsroom.feeds
    assert c.chart_stream is r.intraday is r.options_provider is None
    assert {"chart_stream", "options", "intraday", "tiingo_news"} <= c.problems.keys()
    assert execution_quotes(r.market) and execution_options(r.market)
    r.market._quote_shapes[0] = {"feed": "iex"}
    assert not execution_quotes(r.market) and not execution_options(r.market)
    e.apply_settings({"sources": {"intraday": "marketstack", "tiingo_plan": "Power"}})
    assert "marketstack" in c.sources and c.intraday is None
    assert [s.name for s in e.newsroom.feeds] == ["tiingo"]


@pytest.mark.parametrize(
    "name, field, plan",
    [
        ("intrinio", "intrinio_stock_source", "iex"),
        ("intrinio", "intrinio_stock_source", "nasdaq_basic"),
        ("fmp", "fmp_stream_plan", "Ultimate"),
    ],
)
async def test_stream_subscriptions_are_explicit_and_separate_from_rest(engine_fixture, name, field, plan):
    e = engine_fixture
    e.apply_settings({"sources": {f"{name}_api_key": "fake", "market": name, "chart_stream": name}})
    assert e.research.market.name == name and e.connections.chart_stream is None
    assert "chart_stream" in e.connections.problems
    e.apply_settings({"sources": {field: plan}})
    assert e._listeners()["chart"] is e.research.market and not e._listeners()["price"]
    assert not execution_quotes(e.research.market)


async def test_a_calendar_can_work_without_a_price_feed_or_sec_profile(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings(
        {"sources": {"market": "off", "market_pinned": True, "fmp_api_key": "calendar", "fmp_calendar": True}}
    )
    assert e.research.market is None
    monkeypatch.setattr("advisor.research.market_day", lambda: date(2026, 12, 10))
    calls = []

    async def dates(symbols, start, end):
        calls.append(symbols)
        return {"AAPL": [{"date": "2026-12-17", "session": "after_close", "reported": False}]}

    async def no_fund(symbol):
        return None

    monkeypatch.setattr(e.sec, "fund_lookup", no_fund)
    monkeypatch.setattr(e.connections.sources["fmp"], "earnings_dates", dates)
    view = await e.research.snapshot({"symbol": "AAPL"})
    assert not view["profile"] and not view["market"]
    assert view["earnings"]["next_scheduled"]["date"] == "2026-12-17"
    assert calls == [["AAPL"]]


async def test_simultaneous_history_readers_share_the_same_fetch(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": SPLIT})
    calls = []

    async def daily(symbols, start):
        calls.append(symbols)
        await asyncio.sleep(0)
        return {s: [["2026-12-09", 10, 12, 10, 11, 5000]] for s in symbols}

    monkeypatch.setattr(e.research.history, "daily_bars", daily)
    reads = await asyncio.gather(*(e.research.bars("AAPL") for _ in range(5)))
    assert len(calls) == 1 and all(rows[0][4] == 11 for rows in reads)


async def test_new_sources_supersede_late_history_chart_and_news_replies(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": SPLIT})
    r = e.research
    started = [asyncio.Event() for _ in range(4)]
    finish = asyncio.Event()

    async def old_daily(*args):
        started[0].set()
        await finish.wait()
        return {"AAPL": [["2026-12-09", 10, 12, 10, 11, 5000]]}

    async def old_minutes(*args):
        started[1].set()
        await finish.wait()
        return {"AAPL": [[1796828400, 10, 12, 10, 11, 5000]]}

    async def early_news(*args):
        started[2].set()
        return [{"name": "early"}]

    async def late_news(*args):
        started[3].set()
        await finish.wait()
        raise SourceError("fmp", "failed request from old source")

    monkeypatch.setattr(r.history, "daily_bars", old_daily)
    monkeypatch.setattr(r.intraday, "bars", old_minutes)
    monkeypatch.setattr(e.newsroom.feed("finnhub"), "news", early_news)
    monkeypatch.setattr(e.newsroom.feed("fmp"), "news", late_news)
    articles = []
    monkeypatch.setattr(e.newsroom, "ingest_watched", lambda rows: articles.extend(rows) or [])
    tasks = asyncio.gather(
        r.bars("AAPL"), e.chart("AAPL", "5m", "1D", False), e.newsroom.collect([{"symbol": "AAPL"}])
    )
    await asyncio.wait_for(asyncio.gather(*(s.wait() for s in started)), 1)
    e.apply_settings(
        {"sources": {"history": "off", "intraday": "off", "fmp_news": False, "finnhub_news": False}}
    )
    finish.set()
    daily, chart, _ = await tasks
    assert daily == chart["bars"] == [] and chart["live"]["source"] is None
    assert not articles and not e.newsroom.source_errors
    assert not e.store.cache_get("bars:tiingo:AAPL")


async def test_a_product_downgrade_cannot_splice_an_iex_tail_onto_sip_history(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": {"alpaca_key_id": "PKsample", "alpaca_secret_key": "sample"}})
    r = e.research
    reject = False
    iex = []

    async def read(method, url, *, params, **kwargs):
        assert method == "GET" and url.endswith("/v2/stocks/bars")
        feed = params["feed"]
        if reject and feed == "sip":
            return httpx.Response(403)
        if feed == "iex":
            iex.append(params["start"])
        times = ["15:20", "15:25", "15:30"] if feed == "sip" else ["15:30"]
        return httpx.Response(
            200,
            json={
                "bars": {
                    s: [
                        {
                            "t": f"2026-12-09T{t}:00Z",
                            "o": 10,
                            "h": 12,
                            "l": 10,
                            "c": 11,
                            "v": 9 if reject else 99,
                        }
                        for t in times
                    ]
                    for s in params["symbols"].split(",")
                }
            },
        )

    monkeypatch.setattr(r.market._http, "request", read)
    assert r.market.series_tag == ":pending"
    assert (await r.bars("AAPL"))[-1][5] == 99
    assert r.market.series_tag == ":sip"
    assert len(await r.chart_bars("AAPL", "5m")) == 3
    reject = True
    refreshed = await r.chart_bars("AAPL", "5m", fresh_after=float("inf"))
    assert [b[5] for b in refreshed] == [9]
    assert len(iex) == 2 and iex[0] != iex[1]
    assert r.market.series_tag == ":iex"
    assert (await r.bars("AAPL"))[-1][5] == 9
    assert e.store.cache_get("bars:alpaca:sip:AAPL")["bars"][0][5] == 99
    assert e.store.cache_get("bars:alpaca:iex:AAPL")["bars"][0][5] == 9


@pytest.mark.parametrize("primary", ["finnhub", "tiingo", "marketstack"])
async def test_primary_spot_never_overwrites_another_products_bars(engine_fixture, monkeypatch, primary):
    e = engine_fixture
    history = primary if primary != "finnhub" else "tiingo"
    e.apply_settings({"sources": SPLIT | {"market": primary, "history": history, "marketstack_api_key": "k"}})
    r = e.research
    monkeypatch.setattr(r.history, "daily_bars", DemoMarket().daily_bars)
    r._quotes["AAPL"] = {
        "price": 9999,
        "prev_close": 9000,
        "change_pct": 11.1,
        "as_of": "2026-12-09T15:33:00Z",
    }
    view = await r.market_view("AAPL")
    assert view["price"] == 9999 and view["quote_source"] == primary and view["history_source"] == history
    chart = await e.chart("AAPL", "1d", "1M", False)
    assert chart["bars"][-1][4] != 9999 and chart["prev_close"] is None
    assert not chart["live"]["allow_tick"] and not chart["live"]["allow_day"]


async def test_an_independent_stream_replaces_only_the_current_bucket(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": SPLIT})
    minute = int(datetime(2026, 12, 9, 10, 5, tzinfo=MARKET_TZ).timestamp())
    e.live = LiveBars(lambda: minute + 80)
    history = [[minute - 300, 40, 40, 40, 40, 1200], [minute, 41, 42, 40, 42, 600]]

    async def historical(symbols, start, interval):
        assert interval == "5m"
        return {"AAPL": history}

    monkeypatch.setattr(e.research.intraday, "bars", historical)

    def push(since, rows):
        part = Pushed()
        part.since = {"AAPL": since}
        part.built = {"AAPL": rows}
        e._draw(part, provisional=True)

    push(
        minute + 1,
        {
            minute - 60: [96, 100, 95, 96, None],
            minute: [98, 101, 97, 100, None],
            minute + 60: [100, 103, 99, 102, None],
        },
    )
    chart = await e.chart("AAPL", "5m", "1D", False)
    assert chart["live"]["price_only"] and chart["live"]["provisional"]
    assert chart["bars"] == [history[0], [minute, 98, 103, 97, 102, None]]
    push(0, {})
    assert (await e.chart("AAPL", "5m", "1D", False))["bars"] == history
    push(minute + 72, {minute + 60: [104, 104, 104, 104, None]})
    assert (await e.chart("AAPL", "5m", "1D", False))["bars"][-1] == [minute, 104, 104, 104, 104, None]
    assert not e.research.quote("AAPL")


async def test_alpaca_chart_alone_cannot_move_the_quote_or_trigger_a_plan(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings(
        {
            "sources": {
                **SPLIT,
                "alpaca_key_id": "PKREAD",
                "alpaca_secret_key": "data",
                "chart_stream": "alpaca",
                "alpaca_news": False,
            }
        }
    )
    stream = e.connections.chart_stream
    started, stopped = asyncio.Event(), asyncio.Event()
    seen = []

    async def ticks(following):
        try:
            minute = int(e.live.now() // 60) * 60
            message = Pushed({"AAPL": (7, "2026-12-09T15:30:00Z")})
            message.since = {"AAPL": minute - 60}
            message.built = {"AAPL": {minute - 60: [6, 7, 6, 7, 200]}}
            yield message
            reconnected = Pushed()
            reconnected.since = {"AAPL": minute}
            reconnected.built = {"AAPL": {minute: [7, 8, 7, 8, 200]}}
            reconnected.resumed["AAPL", minute] = [8, 8, 8, 8, 50]
            yield reconnected
            started.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(stream, "ticks", ticks)
    monkeypatch.setattr(e.planner, "pushed", lambda prices: seen.append(prices))
    listen = asyncio.create_task(e._price_stream())
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert not e.research.quote("AAPL") and not seen
        rows = e.live.minutes("AAPL", 0, e.live.now() + 60)
        assert [row[5] for row in rows] == [50]
        e.apply_settings({"sources": {"chart_stream": "off"}})
        await asyncio.wait_for(stopped.wait(), 1)
    finally:
        listen.cancel()
        await asyncio.gather(listen, return_exceptions=True)


async def test_equity_history_keeps_accounts_modes_and_local_observations_separate(
    engine_fixture, monkeypatch
):
    e = engine_fixture
    broker = test_service.Broker()
    broker.name, broker.label = "public", "Public.com"
    r = e.research
    r.attach(broker)
    monkeypatch.setattr("advisor.assistant.market_day", lambda: date(2026, 12, 12))
    r.adopt(broker, {"id": "a", "paper": False}, [])
    for account, paper, equity in (("a", False, 125), ("a", True, 300), ("b", False, 520)):
        for day, value in ((1, 1010), (7, equity), (11, equity - 5)):
            community.observe(
                e.store,
                broker.name,
                {"id": account, "paper": paper, "equity": value},
                [],
                f"2026-12-{day:02}",
            )
    result = await e.assistant.account_history(None, "1W")
    assert result["observations"] == 2 and "local record" in result["basis"]
    assert result["days"] == [["2026-12-07", 125], ["2026-12-11", 120]]
    assert result["max_drawdown_pct"] == -4

    async def history(period):
        assert period == "1Y"
        r.adopt(broker, {"id": "b", "paper": False}, [])
        return [{"day": "2026-12-10", "equity": 1234}]

    broker.history = history
    with pytest.raises(Unanswerable, match="has changed"):
        await e.assistant.account_history(None, "1Y")


async def test_recent_order_fills_are_replaced_and_late_replies_stay_with_the_account(engine_fixture):
    r = engine_fixture.research
    broker = test_service.Broker()
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    rows = [{"symbol": "AAPL", "id": "old"}]

    async def read(known, pages):
        calls.append(known)
        started.set()
        await release.wait()
        return list(rows)

    broker.fills = read
    broker.fills_snapshot = True
    r.attach(broker)
    await r.refresh_portfolio()
    first = asyncio.gather(r.fills(), r.fills("AAPL"))
    await started.wait()
    release.set()
    assert await first == [rows, rows] and calls == [""]
    await r.refresh_portfolio()
    rows[:] = [{"symbol": "AAPL", "id": "corrected"}]
    assert await r.fills() == rows and calls == ["", ""]
    started.clear()
    release.clear()
    await r.refresh_portfolio()
    pending = asyncio.create_task(r.fills())
    await started.wait()
    r.adopt(broker, r.account | {"id": "second"}, [])
    release.set()
    assert not await pending and not r._fills


async def test_a_new_primary_price_voids_the_old_confirmation_even_after_switching_back(engine_fixture):
    e = engine_fixture
    broker = test_service.Broker()
    desk, _, watch = await test_service.trading_desk(e, broker)
    shown = await desk.prepare(watch, test_service.BUY)
    previous = e.research.market
    e.research.use(DemoMarket())
    e.research.use(previous)
    with pytest.raises(TradingRefused, match="行情来源"):
        await desk.submit(watch, shown["confirmation"])
    assert not broker.sent


def test_settings_api_rejects_impossible_pairings_and_tests_only_saved_tasks(tmp_path, monkeypatch):
    async def offline(self):
        pass

    monkeypatch.setattr(Engine, "start", offline)
    app = create_app(config(tmp_path))
    e = app.state.engine
    with TestClient(app) as client:
        for role, name in (
            ("market", "rtpr"),
            ("history", "orats"),
            ("intraday", "rtpr"),
            ("chart_stream", "marketstack"),
            ("options", "tiingo"),
            ("movers", "tiingo"),
            ("alpaca_news", "false"),
        ):
            assert client.put("/api/settings", json={"sources": {role: name}}).status_code == 400
        assert client.put("/api/settings", json={"sources": {**SPLIT, "market": "off"}}).status_code == 200
        assert e.research.market is None and e.research.history.name == "tiingo"
        assert not e._listeners()["price"] and "market" not in e.connections.problems
        assert e.newsroom.feed("finnhub") is not None and e.research.options_provider is None
        assert (
            client.put("/api/settings", json={"broker": {"public_order_stream": "false"}}).status_code == 400
        )
        selected = SPLIT.copy()
        selected.pop("market_pinned")
        response = client.put("/api/settings", json={"sources": selected})
        assert response.status_code == 200 and e.settings["sources"]["market_pinned"]

        async def denied(*a):
            raise SourceError("fmp", "token should not escape", 403)

        monkeypatch.setattr(e.research.intraday, "bars", denied)
        result = client.post("/api/settings/test-source?task=intraday").json()
        assert not result["ok"] and "403" in result["detail"] and "token" not in result["detail"]
        assert not client.post("/api/settings/test-source?task=news.rtpr").json()["ok"]
        assert not client.post("/api/settings/test-source?task=broker").json()["ok"]


async def test_credit_based_rankings_and_calendars_need_the_configured_plan(engine_fixture):
    e = engine_fixture
    e.apply_settings(
        {
            "sources": {
                **SPLIT,
                "twelvedata_calendar": True,
                "movers": "twelvedata",
                "massive_api_key": "test",
                "massive_stock_plan": "Basic",
                "alphavantage_api_key": "test",
                "alphavantage_calendar": True,
            }
        }
    )
    assert {"twelvedata_calendar", "movers"} <= e.connections.problems.keys()
    assert set(e.connections.routes(e.research.market, None)["calendars"]) == {
        "finnhub",
        "fmp",
        "alphavantage",
    }
    e.apply_settings({"sources": {"twelvedata_paid_rpm": "55", "movers": "massive"}})
    assert "twelvedata" in {s.name for s in e.research.calendar_sources}
    assert e.connections.movers is None
    e.apply_settings({"sources": {"twelvedata_paid_rpm": "610", "movers": "twelvedata"}})
    assert e.connections.movers.name == "twelvedata"
    e.apply_settings({"sources": {"massive_stock_plan": "Starter", "movers": "massive"}})
    assert e.connections.movers.name == "massive"


async def test_calendars_keep_announcement_dates_and_zero_actuals(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"sources": {**SPLIT, "eodhd_api_token": "demo", "eodhd_calendar": True}})
    fmp = e.connections.sources["fmp"]
    eod = e.connections.sources["eodhd"]
    calls = []

    async def rows(endpoint, **params):
        calls.append(endpoint)
        if endpoint == "earnings-calendar":
            return [{"symbol": "AAPL", "date": "2026-10-21", "epsActual": 0}]
        return [{"symbol": "AAPL", "price": 42, "changesPercentage": 1.5}]

    async def get(endpoint, **params):
        assert endpoint == "calendar/earnings" and params["symbols"] == "AAPL.US"
        return {
            "earnings": [
                {
                    "code": "AAPL.US",
                    "report_date": "2026-10-21",
                    "date": "2026-09-30",
                    "before_after_market": "AfterMarket",
                    "actual": None,
                }
            ]
        }

    monkeypatch.setattr(fmp, "_rows", rows)
    monkeypatch.setattr(eod, "_get", get)
    lo, hi = date(2026, 10, 1), date(2026, 10, 31)
    assert (await fmp.earnings_dates(["AAPL"], lo, hi))["AAPL"][0]["reported"]
    assert (await fmp.earnings_dates(["MSFT"], lo, hi)) == {"MSFT": []}
    assert calls == ["earnings-calendar"]
    assert (await eod.earnings_dates(["AAPL"], lo, hi))["AAPL"] == [
        {"date": "2026-10-21", "session": "after_close", "reported": False}
    ]
    assert (await fmp.movers(1))["most_active"][0]["volume"] is None
    assert calls[-3:] == ["biggest-gainers", "biggest-losers", "most-actives"]


async def test_a_slow_history_plan_does_not_hold_up_the_next_primary_poll(engine_fixture, monkeypatch):
    e = engine_fixture
    e.store.add_watch("AAPL", "Example", None)
    e.apply_settings({"sources": SPLIT})
    started = asyncio.Event()
    parked = asyncio.Event()

    async def warm(symbols):
        started.set()
        await parked.wait()

    asked = []

    async def watch(symbols):
        asked.extend(symbols)

    async def quotes(symbols):
        return {}

    monkeypatch.setattr(e.research, "warm", warm)
    monkeypatch.setattr(e.research, "refresh_quotes", quotes)
    monkeypatch.setattr(e.planner, "watch", watch)
    await asyncio.wait_for(e._market_cycle(), 1)
    await asyncio.wait_for(started.wait(), 1)
    waiting = e._reviewing_market
    try:
        await asyncio.wait_for(e._market_cycle(), 1)
        assert asked == ["AAPL", "AAPL"] and e._reviewing_market is waiting
        e.apply_settings({"sources": {"history": "fmp"}})
        assert e._reviewing_market is None
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
