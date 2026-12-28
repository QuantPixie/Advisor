"""On-demand ideas must be attributable, current, bounded and unable to act."""

import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_service import Broker, connect
from test_service import engine as engine

from advisor import allocation, pick_research
from advisor.analytics import track
from advisor.sources import Http, SourceError
from advisor.sources.alpaca import Alpaca
from advisor.util import iso, utcnow


def news(symbol="XMPL", **changes):
    return {
        "source": "example",
        "publisher": "Example Wire",
        "symbols": [symbol],
        "published_at": iso(utcnow() - timedelta(hours=1)),
        "title": f"{symbol} signs a supply agreement",
        "url": f"https://example.org/{symbol}/supply",
        "summary": "First shipment is expected in May.",
    } | changes


def idea(symbol="XMPL", **changes):
    return {
        "symbol": symbol,
        "reason": "The agreement could increase sales.",
        "additional_shares": 0,
        "source_ref": f"{symbol}:1",
        "invalidation": "The customer cancels the supply agreement.",
    } | changes


def setup_pool(engine, *new):
    broker = Broker()
    connect(engine, broker)
    engine.connections.movers = SimpleNamespace(
        label="Example",
        movers=AsyncMock(return_value={"most_active": [{"symbol": symbol} for symbol in new]}),
    )
    engine.research.reference_quotes = AsyncMock(
        side_effect=lambda symbols: {
            symbol: {"price": 100, "as_of": iso(utcnow()), "change_pct": -2} for symbol in symbols
        }
    )
    engine.newsroom.headlines = AsyncMock(side_effect=lambda symbol, *_, **__: [news(symbol)])
    engine.llm.shortlist = {"picks": [idea(symbol) for symbol in new]}
    return broker


async def test_idea_uses_a_scoped_source_spy_and_a_concrete_condition_without_writes(engine):
    broker = setup_pool(engine, "XMPL")
    engine.llm.shortlist = {"picks": [idea(additional_shares=10_000)]}
    response = await allocation.suggest(engine)
    [pick] = response["picks"]
    assert pick["additional_shares"] == pick["max_add"] == 0
    assert not pick["limited"] and pick["target_shares"] is pick["advisory_id"] is None
    assert not pick["watched"]
    assert pick["invalidation"] == idea()["invalidation"]
    assert pick["source"]["url"] == news()["url"] and pick["source"]["publisher"] == "Example Wire"
    assert pick["week"]["benchmark"] == "SPY"
    assert pick["week"]["excess_pct"] == pytest.approx(
        pick["week"]["return_pct"] - pick["week"]["benchmark_pct"]
    )
    assert engine.llm.calls == ["allocation"]
    [row] = json.loads(engine.llm.prompts[-1])["candidates"]
    assert row["sources"] == [{k: v for k, v in pick["source"].items() if k != "url"}]
    assert "example.org" not in engine.llm.prompts[-1]
    assert not engine.store.watchlist() and not broker.sent and not engine.store.order_history("XMPL")
    assert response["coverage"] == dict(unplanned=1, examined=1, sourced=1, excluded=0, enabled=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"source_ref": ""},
        {"source_ref": "OTHER:1"},
        {"source_ref": "XMPL:2"},
        {"source_ref": "https://example.org/XMPL/supply"},
        {"invalidation": ""},
        {"invalidation": "N/A"},
        {"invalidation": "暂无明确失效条件"},
        {"invalidation": "   ....   "},
        {"invalidation": idea()["reason"]},
        {"invalidation": "Check https://example.org/another"},
        {"reason": "See https://example.org/forged"},
        {"invalidation": "x" * 481},
        {"invalidation": "目前没有明确的失效条件"},
        {"invalidation": "There is no clear invalidation condition"},
        {"invalidation": "Not applicable for this stock"},
        {"invalidation": "股价大幅下跌"},
        {"invalidation": "请持续关注后续公告"},
        {"invalidation": "The share price falls sharply."},
        {"reason": "营收将增长 900%，目价 4321 美元"},
    ],
)
async def test_bad_evidence_is_dropped_per_pick_even_when_the_other_ticker_exists(engine, changes):
    setup_pool(engine, "XMPL", "OTHER")
    engine.llm.shortlist = {"picks": [idea(**changes), idea("OTHER", invalidation="客户取消供货合同。")]}
    response = await allocation.suggest(engine)
    assert [item["symbol"] for item in response["picks"]] == ["OTHER"]
    assert response["coverage"]["excluded"] == 1


async def test_old_unrelated_unattributed_or_private_material_never_reaches_the_model(engine):
    setup_pool(engine, "XMPL")
    engine.newsroom.headlines = AsyncMock(
        return_value=[
            news(published_at=iso(utcnow() - timedelta(days=8))),
            news(published_at=iso(utcnow() + timedelta(hours=1))),
            news(published_at="bad"),
            news(published_at="2026-12-27"),
            news(published_at=None),
            news(symbols=["ANOTHER"]),
            news(publisher=""),
            news(title="Should you buy XMPL?"),
            news(title=""),
            news(source="rtpr"),
            news(url="javascript:alert(1)"),
            news(url="https://127.0.0.1/test"),
            news(url="https://host.local/quote"),
            news(url="https://host.com/article?sig=secret"),
            news(url="https://user:password@host.com/news"),
            news(url="https://host.com/file#fragment"),
            news(title="https://example.org/private?token=secret"),
            news(url="https://example.org/"),
            news(
                source="google_news",
                url="https://news.google.com/rss/articles/12345678?oc=5",
                title="OTHER signs a deal",
            ),
            news(symbols=["XMPL", "OTHER"], title="OTHER signs a deal"),
        ]
    )
    response = await allocation.suggest(engine)
    assert response["compared"] == response["coverage"]["sourced"] == 0
    assert response["picks"] == [] and response["model"] is None
    assert not engine.llm.calls


async def test_news_and_filing_index_are_optional_independent_and_capped(engine):
    setup_pool(engine, "XMPL")
    engine.settings.update({"sources": {"sec_filings": True}})
    engine.sec.lookup = AsyncMock(return_value={"name": "Long Example Inc.", "cik": "0000000012"})
    filing = news(
        source="sec",
        title="SEC 8-K: Material agreement",
        publisher="SEC EDGAR",
        url="https://www.sec.gov/Archives/edgar/data/12/123/a.htm",
        published_at=iso(utcnow() - timedelta(days=14)),
    )
    engine.sec.company = AsyncMock(
        return_value={
            "articles": [
                filing | {"url": "https://another.example/8k"},
                filing,
            ]
        }
    )
    good = news(
        source="google_news",
        url="https://news.google.com/rss/articles/ABCDEF1234?oc=5",
        title="Long Example signs a new agreement",
        summary="https://news.example/key?secret",
    )
    engine.newsroom.headlines = AsyncMock(
        return_value=[good, good, news(), news(title="A fourth title", url="https://example.org/more")]
    )
    engine.llm.shortlist = {"picks": [idea(source_ref="XMPL:2")]}
    response = await allocation.suggest(engine)
    [pick] = response["picks"]
    assert pick["source"]["url"] == good["url"].split("?")[0]
    assert pick["source"]["summary"] == ""
    assert [item["kind"] for item in pick["other_sources"]] == ["filing", "headline"]
    [row] = json.loads(engine.llm.prompts[-1])["candidates"]
    assert [item["kind"] for item in row["sources"]] == ["filing", "headline", "headline"]
    assert "secret" not in engine.llm.prompts[-1]
    engine.newsroom.headlines = AsyncMock(side_effect=TimeoutError)
    engine.research.reference_bars = AsyncMock(side_effect=SourceError("example", "missing", 503))
    engine.llm.shortlist = {"picks": [idea()]}
    [pick] = (await allocation.suggest(engine))["picks"]
    assert pick["source"]["url"] == filing["url"] and pick["week"] is None
    engine.sec.company = AsyncMock(side_effect=SourceError("sec", "offline", 503))
    engine.newsroom.headlines = AsyncMock(return_value=[news()])
    [pick] = (await allocation.suggest(engine))["picks"]
    assert pick["source"]["kind"] == "headline"


@pytest.mark.parametrize("role", ["researcher", "planner"])
async def test_either_web_switch_can_suppress_new_research(engine, role):
    setup_pool(engine, "XMPL")
    engine.settings.update({"team": {"permissions": {role: {"web": False}}}})
    result = await allocation.suggest(engine)
    assert not result["coverage"]["enabled"] and not result["picks"] and not engine.llm.calls
    engine.newsroom.headlines.assert_not_awaited()


async def test_unpriced_movers_remain_in_coverage_but_do_not_prompt_or_cost_research(engine):
    setup_pool(engine, "XMPL")
    engine.research.reference_quotes = AsyncMock(return_value={})
    result = await allocation.suggest(engine)
    assert result["coverage"]["unplanned"] == 1 and not result["coverage"]["examined"]
    assert not result["compared"] and not result["picks"] and not engine.llm.calls
    engine.newsroom.headlines.assert_not_awaited()


async def test_no_unplanned_watch_can_skip_the_evidence_gate(engine):
    setup_pool(engine)
    engine.store.add_watch("XMPL", "Example", None)
    engine.newsroom.headlines = AsyncMock(return_value=[])
    result = await allocation.suggest(engine, "XMPL")
    assert not result["picks"] and not engine.llm.calls


async def test_round_robin_limit_includes_losers_and_excludes_stale_quotes(engine):
    setup_pool(engine)
    engine.connections.movers.movers.return_value = {
        key: [{"symbol": side + letter} for letter in "ABCDEFGHIJ"]
        for key, side in zip(("most_active", "gainers", "losers"), ("ACT", "GAIN", "LOSS"), strict=True)
    }
    engine.research.reference_quotes.side_effect = lambda symbols: {
        symbol: {"price": 50, "as_of": iso(utcnow() - timedelta(days=5 if symbol == "ACTA" else 0))}
        for symbol in symbols
    }
    result = await allocation.suggest(engine)
    assert result["compared"] == pick_research.MAX_NAMES == engine.newsroom.headlines.await_count
    assert [row["symbol"] for row in json.loads(engine.llm.prompts[-1])["candidates"]] == [
        "GAINA",
        "LOSSA",
        "ACTB",
        "GAINB",
        "LOSSB",
        "ACTC",
    ]


async def test_changing_sources_or_losing_quotes_invalidates_the_suggestion(engine):
    setup_pool(engine, "XMPL")
    engine.research.reference_quotes.side_effect = [{"XMPL": {"price": 50, "as_of": iso(utcnow())}}, {}]
    result = await allocation.suggest(engine)
    assert not result["picks"] and result["coverage"]["excluded"] == 1
    setup_pool(engine, "XMPL")

    async def change(*_, **__):
        engine.settings.update({"sources": {"sec_filings": True}})
        return [news()]

    engine.newsroom.headlines = change
    with pytest.raises(ValueError, match="重新获取建议"):
        await allocation.suggest(engine)
    assert engine.llm.calls == ["allocation"]


async def test_a_single_remaining_alpaca_tag_is_not_evidence_of_a_match(engine):
    setup_pool(engine, "XMPL")
    del engine.newsroom.headlines
    raw = {
        "id": 960,
        "headline": "OTHER signs a deal",
        "symbols": ["XMPL", "OTHER"],
        "created_at": iso(utcnow() - timedelta(hours=1)),
        "url": "https://example.org/other",
    }

    def handler(request):
        assert request.url.params["symbols"] == "XMPL"
        return httpx.Response(200, json={"news": [raw]})

    feed = Http("offline", transport=httpx.MockTransport(handler))
    try:
        alpaca = Alpaca(feed, "PK123", "fake")
        engine.newsroom.feeds = [alpaca]
        [article] = await alpaca.news(["XMPL"], utcnow() - timedelta(hours=3))
        assert article["symbols"] == ["XMPL"]
        assert not (await allocation.suggest(engine))["picks"]
        assert not engine.llm.calls
        raw["headline"] = "XMPL signs an agreement with OTHER"
        assert (await allocation.suggest(engine))["picks"][0]["source"]["title"] == raw["headline"]
    finally:
        await feed.close()


def test_ordinary_words_are_not_ticker_matches_and_a_filing_index_is_not_a_catalyst():
    for ticker, title in [("ALL", "All eyes on Fed"), ("NOW", "What to buy NOW"), ("KEY", "Key takeaways")]:
        assert not pick_research._mentions(title, ticker, ticker)
        assert pick_research._mentions(f"Company (${ticker}) signs a deal", ticker, ticker)
    assert pick_research._mentions("ServiceNow raises guidance", "NOW", "SERVICENOW INC")
    routine = news(
        source="sec",
        title="SEC 10-Q: quarterly results",
        publisher="SEC EDGAR",
        url="https://www.sec.gov/Archives/edgar/data/12/123/a.htm",
    )
    assert pick_research._source(routine, "XMPL", "Example", True, utcnow()) is None
    assert pick_research._grounded_numbers("Demand rose by 20%.", news(title="XMPL demand up 20%"))
    assert not pick_research._grounded_numbers("Demand rose by 20%.", news(title="XMPL demand up 20 units"))


async def test_each_news_source_has_its_own_deadline(engine):
    async def slow(*_):
        await asyncio.Event().wait()

    engine.newsroom.feeds = [
        SimpleNamespace(name="slow", news=slow),
        SimpleNamespace(name="fast", news=AsyncMock(return_value=[news()])),
    ]
    rows = await engine.newsroom.headlines(
        "XMPL", "Example", utcnow() - timedelta(days=7), source_timeout=0.02
    )
    assert [row["title"] for row in rows] == [news()["title"]]


async def test_unplanned_watches_do_not_crowd_movers_out_or_falsely_claim_coverage(engine):
    setup_pool(engine, "XMPL", "TEST", "OTHER")
    for symbol in ("ONEA", "TWOB", "THRC", "FOUD", "FIVE", "SIXF", "SEVG"):
        engine.store.add_watch(symbol, symbol, None)
    result = await allocation.suggest(engine)
    assert result["coverage"]["unplanned"] == 10
    assert result["coverage"]["sourced"] == 6
    assert result["movers"] == "Example"
    assert [row["symbol"] for row in result["picks"]] == ["XMPL", "TEST", "OTHER"]
    engine.newsroom.headlines = AsyncMock(return_value=[news("ONEA")])
    result = await allocation.suggest(engine)
    assert result["movers"] == "" and result["compared"] == 1


def test_the_last_five_sessions_need_six_consecutive_positive_closes_on_both_sides():
    days = ["2026-11-25", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"]
    stock = [[day, 0, 0, 0, 100 + index] for index, day in enumerate(days)]
    spy = [[day, 0, 0, 0, 100 - index] for index, day in enumerate(days)]
    today = date(2026, 12, 4)
    summary = track.last_week([*stock, ["2026-12-04", 0, 0, 0, 1]], spy, today)
    assert summary["from"] == days[0] and summary["to"] == days[-1]
    assert summary["excess_pct"] == pytest.approx(10)
    for bad in (spy[:-1], spy[:2] + spy[3:], [*spy, spy[-1]], [*spy[:2], [days[2], 0, 0, 0, 0], *spy[3:]]):
        assert track.last_week(stock, bad, today) is None
