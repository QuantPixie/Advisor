"""The service end to end with a fake model: news in, advisory and alert out; and the HTTP gate."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import aclosing, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from conftest import FakeLLM, analysis, article
from fastapi.testclient import TestClient
from pagetext import CHINESE

from advisor import __version__, wording
from advisor.access import SESSION_SECONDS, Gate
from advisor.analyst import ACCOUNT_SHOWN, expiry_rules
from advisor.analytics.cite import SECTIONS
from advisor.analytics.credibility import find_cluster
from advisor.analytics.overlays import delivery as delivery_of
from advisor.analytics.plan import EXTENDED_PAST_PCT, PUSH_HOLD_SECONDS
from advisor.analytics.plan import events as plan_events
from advisor.analytics.ticket import contract_terms
from advisor.api import SESSION_COOKIE, create_app
from advisor.config import Config
from advisor.engine import OWED_FOR, RETRY_AFTER, Engine
from advisor.jev import Asked, Choice
from advisor.llm import LLMError
from advisor.narration import tell
from advisor.notify import Message, push_decision
from advisor.planner import WEEKDAYS, settings_problem
from advisor.prompts import MAX_CHARS, SYSTEM
from advisor.schemas import Consolidation
from advisor.sources import Http, SourceError
from advisor.sources.alpaca import Alpaca
from advisor.sources.demo import DemoMarket
from advisor.store import MONITORED, SCHEMA_VERSION, Store
from advisor.trading import Desk, TradingRefused, committed_to_sell
from advisor.util import MARKET_TZ, cents, iso, market_day, parse_iso, utcnow


def config(tmp_path, password: str = "") -> Config:
    return Config(
        host="127.0.0.1",
        port=0,
        data_dir=tmp_path,
        password=password,
        public_url="http://advisor.test",
        demo=True,
    )


@pytest.fixture
async def engine(tmp_path, monkeypatch) -> Engine:
    engine = Engine(config(tmp_path))
    await engine.llm.close()
    fake = FakeLLM()
    engine.llm = engine.newsroom._llm = engine.analyst._llm = engine.dossier._llm = fake
    engine.planner._llm = engine.discussion._llm = fake

    async def lookup(symbol: str) -> dict[str, str] | None:
        return {"cik": "0000000001", "name": "NVIDIA CORP"} if symbol == "NVDA" else None

    async def offline(*args: Any, **kwargs: Any) -> Any:
        raise SourceError("sec", "offline in tests", 503)

    monkeypatch.setattr(engine.sec, "lookup", lookup)
    monkeypatch.setattr(engine.sec, "company", offline)
    monkeypatch.setattr(engine.sec, "facts", offline)
    engine.settings.update(
        {"sources": {"google_news": False, "sec_filings": False}, "analysis": {"debounce_seconds": 0}}
    )
    yield engine
    await engine.stop()


async def test_a_source_failure_is_persisted_and_published_once_until_recovery(engine: Engine, monkeypatch):
    market = engine.research.market
    quotes = market.quotes

    async def failed(symbols):
        raise SourceError("demo", "quotes unavailable", 503)

    monkeypatch.setattr(market, "quotes", failed)
    async with aclosing(engine.hub.stream()) as events:
        assert (await anext(events)).startswith("event: hello")
        await engine.research.refresh_quotes(["NVDA"])
        assert await asyncio.wait_for(anext(events), timeout=1) == "event: activity\ndata: {}\n\n"
        await engine.research.refresh_quotes(["NVDA"])

    (first,) = engine.store.activity()
    assert (first["kind"], first["level"], first["message"]) == (
        "quotes",
        "error",
        "demo: quotes unavailable",
    )
    assert parse_iso(first["at"]).tzinfo is not None
    monkeypatch.setattr(market, "quotes", quotes)
    await engine.research.refresh_quotes(["NVDA"])
    assert "quotes" not in engine.research.errors
    assert engine.store.activity() == [first]

    monkeypatch.setattr(market, "quotes", failed)
    await engine.research.refresh_quotes(["NVDA"])
    new, old = engine.store.activity()
    assert old == first and new["id"] > old["id"]
    assert engine.store.latest_activity_error() == new["id"]


def test_dashboard_logs_are_authenticated_and_include_unhandled_api_errors(tmp_path, monkeypatch):
    async def no_background(self):
        pass

    def failed():
        raise RuntimeError("internal exception detail")

    monkeypatch.setattr(Engine, "start", no_background)
    app = create_app(config(tmp_path, password="open-sesame"))
    engine = app.state.engine
    monkeypatch.setattr(engine, "status", failed)

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/api/activity").status_code == 401
        assert client.post("/api/login", json={"password": "open-sesame"}).status_code == 200
        assert client.get("/api/status?key=private").status_code == 500
        engine.store.log("system", "newer information")
        page = client.get("/api/activity").json()
        info, error = page["items"]
        assert info["level"] == "info"
        assert error["level"] == "error" and error["kind"] == "api"
        assert "/api/status" in error["message"] and "RuntimeError" in error["message"]
        assert "private" not in error["message"] and "internal exception detail" not in error["message"]
        assert client.get("/api/activity?limit=0").json() == {"items": [], "latest_error_id": error["id"]}

    with closing(Store(tmp_path / "advisor.sqlite3")) as reopened:
        assert reopened.activity() == page["items"]


async def settle(engine: Engine, symbol: str, count: int) -> list[dict[str, Any]]:
    """Run the analysis loop by hand until ``count`` advisories exist for the symbol."""
    for _ in range(200):
        await engine._analysis_cycle()
        await asyncio.sleep(0.01)
        advisories = engine.store.advisories(symbol=symbol)
        if len(advisories) >= count and not engine.job_state(symbol):
            return advisories
    raise AssertionError(f"expected {count} advisories, queue={engine._queue}, running={engine._running}")


async def test_the_same_provider_article_is_linked_to_every_matching_stock(engine: Engine, monkeypatch):
    symbols = ["NVDA", "AMD", "INTC"]
    for symbol in symbols:
        engine.store.add_watch(symbol, symbol, None)
    story = article("moomoo:shared", "Chipmakers raise guidance after record demand", source="moomoo")

    def match(symbol: str) -> dict[str, Any]:
        return story | {"symbols": [symbol], "summary": f"Result for {symbol}"}

    engine.newsroom._store_articles([match("NVDA"), match("AMD")])
    (judged,) = await engine.newsroom.triage()
    assert judged["symbols"] == ["NVDA", "AMD"] and engine.llm.calls == ["triage"]
    news_id = judged["id"]
    engine.store.set_news_status([news_id], "analyzed")
    original = engine.store.news(news_id)

    assert engine.newsroom._store_articles([match("INTC")]) == []
    assert engine.store.news(news_id) == original | {"symbols": symbols}
    assert await engine.newsroom.triage() == []
    changes = engine.store.scalar("SELECT total_changes()")
    assert engine.newsroom._store_articles([match(symbol) for symbol in reversed(symbols)]) == []
    assert engine.store.scalar("SELECT total_changes()") == changes
    assert [row["id"] for row in engine.store.search_news()] == [news_id]

    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    app = create_app(engine.config)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        for symbol in symbols:
            listing = await client.get("/api/news", params={"symbol": symbol, "limit": 40, "days": 30})
            assert [row["id"] for row in listing.json()["items"]] == [news_id]
            assert listing.json()["items"][0]["symbols"] == symbols
            chart = await client.get(f"/api/stocks/{symbol}/chart")
            assert [mark["at"] for mark in chart.json()["news"]] == [story["published_at"]]


async def test_a_storys_flags_are_kept_as_written_and_said_where_the_pages_get_news(
    engine: Engine, monkeypatch
):
    """A flag (the noise rule that caught a story, a mark of triage) is kept with the story as written and
    compared so; the news list and a story's drawer say it in the reader's language."""
    english = {**wording.table("en"), "荐股软文": "Stock-tip listicle"}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    engine.store.add_watch("NVDA", "NVIDIA", None)
    (listicle,) = engine.newsroom._store_articles([article("t1", "3 AI Stocks to Buy Before Nvidia Reports")])
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    transport = httpx.ASGITransport(app=create_app(engine.config))

    async def shown() -> list[list[str]]:
        async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
            listed = await client.get("/api/news", params={"include_noise": "true"})
            opened = await client.get(f"/api/news/{listicle['id']}")
        return [listed.json()["items"][0]["flags"], opened.json()["flags"]]

    assert await shown() == [["荐股软文"], ["荐股软文"]]
    wording.use("en")
    assert await shown() == [["Stock-tip listicle"], ["Stock-tip listicle"]]
    assert engine.store.news(listicle["id"])["flags"] == ["荐股软文"]


async def test_a_story_joins_a_filing_the_same_in_whichever_language_the_filing_was_collected(
    engine: Engine, monkeypatch
):
    """A filing's title is written in the language in force when it is collected, and kept so. Which story
    an article joins does not hang on that: a filing is matched by what its title says in every language,
    its form and the names its labels carry (Reg FD)."""
    english = {
        **wording.table("en"),
        "SEC 8-K：{label}": "SEC 8-K: {label}",
        "Reg FD 信息披露": "Reg FD disclosure",
    }
    english |= {"披露经营业绩": "results of operations"}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)

    def filing(symbol: str, item: str) -> dict[str, Any]:
        row = {"form": "8-K", "items": item, "filingDate": "2026-12-01", "primaryDocument": "a.htm"}
        published = utcnow() - timedelta(hours=2)
        return engine.newsroom._sec._article(
            symbol, "1", symbol, row | {"accessionNumber": symbol + item}, published
        )

    def stories(language: str, symbol: str) -> tuple[str, list[bool]]:
        wording.use(language)
        told = [article(f"{symbol}-a", f"{symbol} results of operations SEC filing", symbols=[symbol])]
        told.append(article(f"{symbol}-b", f"{symbol} SEC Reg FD", symbols=[symbol]))
        results, reg_fd, *news = engine.newsroom._store_articles(
            [filing(symbol, "2.02"), filing(symbol, "7.01"), *told]
        )
        late = article(f"{symbol}-c", "Results of operations: SEC", symbols=[symbol])
        news += engine.newsroom._store_articles([late])  # matched against the filings as stored
        joined = [
            row["cluster_id"] == filed["id"]
            for row, filed in zip(news, (results, reg_fd, results), strict=True)
        ]
        return results["title"], joined

    assert stories("zh", "NVDA") == ("SEC 8-K：披露经营业绩", [False, True, False])
    english_title, joined = stories("en", "AMD")
    assert english_title == "SEC 8-K: results of operations" and joined == [False, True, False]
    # Matched as written in English, the filing would have taken in both articles about its results.
    as_written = [{"id": 1, "cluster_id": 1, "title": english_title}]
    assert find_cluster("AMD results of operations SEC filing", as_written) == 1
    assert find_cluster("Results of operations: SEC", as_written) == 1


async def test_rtpr_headline_takes_the_standard_news_path_to_an_advisory(engine: Engine):
    from advisor.sources.rtpr import article as wire_article

    await engine.add_symbol("NVDA")
    await settle(engine, "NVDA", 1)
    story = wire_article(
        {
            "symbol": "NVDA",
            "published_at": iso(utcnow()),
            "title": "Nvidia raises full-year revenue guidance after record quarter",
            "url": "https://rtpr.io/a/test?sig=private",
        }
    )
    engine._news_arrived(engine.newsroom.ingest_watched([story]))
    engine.llm.calls.clear()
    await engine._triage_cycle()
    latest = (await settle(engine, "NVDA", 2))[0]
    assert "triage" in engine.llm.calls and latest["trigger"] == "news"
    (news_id,) = latest["news_ids"]
    assert engine.store.news(news_id)["source"] == "rtpr"
    assert engine.store.news(news_id)["status"] == "analyzed"
    assert "sig=private" not in str(latest)


@pytest.fixture
def trading_day_alerts(monkeypatch):
    """Exercise delivery rules for an ordinary trading day regardless of the test runner's date."""
    monkeypatch.setattr("advisor.alert_calendar.day_off", lambda day: False)


async def test_material_news_becomes_an_advisory_and_an_alert(engine: Engine, trading_day_alerts):
    with pytest.raises(ValueError):
        await engine.add_symbol("not a ticker!")
    with pytest.raises(ValueError):
        await engine.add_symbol("ZZZZ")  # unknown to SEC and to any real market source
    await engine.add_symbol("NVDA")
    first = (await settle(engine, "NVDA", 1))[0]
    assert first["trigger"] == "initial" and first["stance"] == "buy" and first["price"] > 0
    assert first["context"]["data_mode"] == "simulated" and first["analysis"]["position_cap_pct"] > 0

    # A routine budget hold never interrupts news or a confirmed price check.
    from test_model_budget import CALL

    engine.settings.update({"alerts": {"daily_model_budget_usd": 2, "pause_routine": True}})
    engine.store.add_model_call(CALL)
    assert engine.model_budget()["reached"]
    # A fresh story from two outlets: one model call for triage, one analysis, one alert.
    engine.newsroom._store_articles(
        [
            article("r1", "Nvidia raises full-year revenue guidance after record quarter"),
            article(
                "r2", "Nvidia lifts full-year revenue guidance after a record quarter", publisher="Benzinga"
            ),
        ]
    )
    engine.llm.reply = analysis(stance="reduce", importance=90, headline="指引虽好但已充分定价，建议减仓")
    engine.llm.calls.clear()
    judged = await engine.newsroom.triage()
    assert len(judged) == 2 and engine.llm.calls == ["triage"]
    for row in judged:
        engine._consider(row)
    latest = (await settle(engine, "NVDA", 2))[0]
    assert latest["trigger"] == "news" and len(latest["news_ids"]) == 1
    assert latest["analysis"]["stance_changed_from"] == "buy"
    assert latest["context"]["signals"]["publishers"] == 2
    assert engine.store.news(latest["news_ids"][0])["status"] == "analyzed"

    alert = engine.store.alerts()[0]
    assert alert["level"] == "urgent" and "减仓" in alert["title"] and "由“买入”调整" in alert["title"]
    assert alert["deliveries"] == {}  # no channel enabled: dashboard only

    # How far a story can be trusted belongs to the story: the one that was analysed carries what the
    # rules measured then, and one that was not is measured as things stand when it is looked at.
    analysed = await engine.story(latest["news_ids"][0])
    assert (
        analysed["signals"] == latest["context"]["signals"] and analysed["signals_at"] == latest["created_at"]
    )
    assert [card["id"] for card in analysed["advisories"]] == [latest["id"]] and len(
        analysed["coverage"]
    ) == 1
    # The assistant reads the same story with what was looked up on the web for it, each fact with its
    # source: an outlet an analysis cites may have no article in the library at all.
    (set_off,) = (await engine.assistant.story(None, news_id=latest["news_ids"][0]))["analyses_it_set_off"]
    assert set_off["headline"] == latest["headline"] and set_off["looked_up_on_the_web"] == [
        {"claim": "公司已发布正式公告", "source": "公司公告", "url": "https://example.com/pr"}
    ]
    engine.newsroom._store_articles([article("r3", "Nvidia to the moon, newsletter says", publisher="Hype")])
    (rumour,) = await engine.newsroom.triage()
    unread = await engine.story(rumour["id"])
    assert (
        unread["advisories"] == [] and unread["signals_at"] is None and unread["signals"]["publishers"] == 1
    )
    assert any("单一来源" in flag["label"] for flag in unread["signals"]["red_flags"])
    assert await engine.story(10_000) is None
    # The stock's page sums its news up instead: two stories, one of them told twice, one analysed.
    flow = (await engine.stock("NVDA"))["news_flow"]
    assert (flow["stories"], flow["articles"], flow["analysed"], flow["corroborated_pct"]) == (2, 3, 1, 50)
    assert flow["risk"]["highest"]["id"] == latest["id"]

    for row in judged:  # the same story must not trigger a second analysis
        engine._consider(row)
    assert engine.job_state("NVDA") is None

    overview = await engine.overview()
    assert (
        overview["watchlist"][0]["advisory"]["stance"] == "reduce" and overview["stats"]["unread_alerts"] == 2
    )
    stock = await engine.stock("NVDA")
    assert stock["market"]["price"] and stock["options"]["expected_move"] and len(stock["history"]) == 2
    chart = await engine.chart("NVDA", "1d", "1Y", False)
    assert chart["bars"][0][0] < chart["visible_from"] and chart["advisories"] and chart["news"]
    week = await engine.chart("NVDA", "1w", "ALL", False)
    assert len(week["bars"]) < len(chart["bars"]) / 4 and week["visible_from"] == week["bars"][0][0]
    minutes = await engine.chart("NVDA", "5m", "1D", False)
    assert len([bar for bar in minutes["bars"] if bar[0] >= minutes["visible_from"]]) == 78  # one session


async def test_an_advisory_keeps_its_labels_as_written_and_shows_them_in_the_readers_language(engine: Engine):
    await engine.add_symbol("NVDA")
    (written,) = await settle(engine, "NVDA", 1)
    assert (await engine.overview())["watchlist"][0]["advisory"]["trigger"] == "加入自选后的首次分析"

    engine.apply_settings({"reader": {"language": "en"}})
    overview = await engine.overview()
    (row,) = overview["watchlist"]
    card = row["advisory"]
    assert card == overview["advisories"][0] and card["trigger"] == "First analysis after adding"
    labels = [card["manipulation"]["level"], card["holdability"]["label"]]
    labels += [row["trend"], overview["benchmark"]["trend"]]
    labels += [group["label"] for group in (await engine.scorecard())["groups"]]
    engine.request_analysis("NVDA", trigger="manual", news_ids=[])
    labels += [waiting["trigger"] for waiting in engine.queue()["rows"]]
    assert len(labels) == 8 and all(labels) and not CHINESE.search("".join(labels))
    # Only the showing changed. What was written stays as it was: the next analysis reads it, in Chinese.
    assert engine.store.advisories(symbol="NVDA") == [written]
    assert written["context"]["trigger_label"] == "加入自选后的首次分析"

    engine.apply_settings({"reader": {"language": "zh"}})
    assert (await engine.overview())["watchlist"][0]["advisory"]["trigger"] == "加入自选后的首次分析"


async def test_the_days_ceiling_never_skips_what_the_reader_or_their_plan_asked_for(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.settings.update({"analysis": {"daily_deep_limit": 0}})  # the day's analyses are spent
    engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
    await engine._analysis_cycle()
    await asyncio.gather(*list(engine._tasks))
    assert engine.job_state("NVDA") is None and engine.store.advisories(symbol="NVDA") == []
    assert "每日深度分析上限" in engine.store.activity(limit=1)[0]["message"]
    # A stop that triggered while a headline was already waiting: the request the plan made keeps it alive.
    engine.request_analysis("NVDA", trigger="news", news_ids=[])
    engine.request_analysis("NVDA", trigger="plan", note="计划的止损位已触发", delay=0)
    assert engine._queue["NVDA"]["trigger"] == "news" and engine._queue["NVDA"]["uncapped"]
    (written,) = await settle(engine, "NVDA", 1)
    assert written["trigger"] == "news"
    engine.request_analysis("NVDA", trigger="discussion", note="读者的看法", delay=0)
    assert len(await settle(engine, "NVDA", 2)) == 2


async def test_an_analysis_that_failed_is_owed_tried_again_and_the_reader_is_told(engine: Engine):
    """A failed analysis is not dropped: it waits in the queue. One that has not failed is tried as
    it comes; when two stocks have failed one after the other the model channel is taken to be at
    fault, the reader is told, what is owed is tried one at a time and further apart, and the first
    success lets it all through."""
    for symbol in ("NVDA", "AMD"):
        engine.store.add_watch(symbol, symbol, None)
    plain, down, tried = engine.llm.answer, [True], []

    async def signed_out(schema_model: type, **given: Any) -> Any:
        if schema_model.__name__ == "Analysis":
            tried.append(given["task"])
            if down[0]:
                raise LLMError("401 The configured provider needs sign-in. Run ocx login, then retry.")
        return await plain(schema_model, **given)

    async def cycle() -> None:
        await engine._analysis_cycle()
        await asyncio.gather(*list(engine._tasks))

    def time_passes() -> None:  # every wait is over: the channel's, and each owed job's own
        engine._retry_at = 0.0
        for job in engine._queue.values():
            job["due"] = 0.0

    engine.llm.answer = signed_out  # type: ignore[method-assign]
    engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
    await cycle()
    # Owed, and not shown as under way: the reader can still ask for an analysis themselves.
    assert engine._queue["NVDA"]["owed"] and engine.job_state("NVDA") is None and len(tried) == 1
    # One stock's failure is not yet the channel's, and is tried again before anybody is troubled.
    assert (await engine.overview())["analysis_outage"] is None and engine.store.alerts() == []
    await cycle()
    assert len(tried) == 1  # not before its time
    # Another stock's news is not kept waiting for it: it is what tells whose trouble this is.
    engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
    failed_at = time.monotonic()
    await cycle()
    assert len(tried) == 2 and engine._retry_at - failed_at >= RETRY_AFTER[0]
    outage = (await engine.overview())["analysis_outage"]
    assert outage["failures"] == 2 and outage["owed"] == ["NVDA", "AMD"] and "重新登录" in outage["hint"]
    (alert,) = engine.store.alerts()
    assert alert["level"] == "notice" and not alert["symbol"] and "模型调用连续失败" in alert["title"]
    assert "AMD、NVDA 的研判接连 2 次" in alert["body"] and "重新登录" in alert["body"]
    waiting = {row["symbol"]: row for row in engine.queue()["rows"]}
    assert {row["waits"] for row in waiting.values()} == {"channel"} and waiting["NVDA"]["until"]
    assert waiting["AMD"]["failures"] == 1 and "sign-in" in waiting["AMD"]["error"]
    await cycle()
    assert len(tried) == 2  # nothing owed is tried before the channel's time
    # The wait is over: one is tried, and only one - whichever was tried longest ago.
    time_passes()
    waited_from = time.monotonic()
    await cycle()
    assert len(tried) == 3 and engine._retry_at - waited_from >= RETRY_AFTER[1]
    assert (engine._queue["NVDA"]["failures"], engine._queue["AMD"]["failures"]) == (2, 1)
    time_passes()
    await cycle()
    assert len(tried) == 4 and engine._queue["AMD"]["failures"] == 2
    assert len(engine.store.alerts()) == 1  # said once
    assert set(engine._queue) == {"NVDA", "AMD"} and engine.store.advisories() == []
    # Signed in again. What the reader asks for is tried at once and first; its success lets the rest through.
    down[0] = False
    engine.request_analysis("AMD", trigger="manual", delay=0)
    await cycle()
    assert [row["symbol"] for row in engine.store.advisories()] == ["AMD"]
    assert (await engine.overview())["analysis_outage"] is None
    (written,) = await settle(engine, "NVDA", 1)
    assert written["trigger"] == "news" and len(tried) == 6
    # A failure that has lasted a day is given up, and said so.
    down[0] = True
    engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
    await cycle()
    engine._queue["NVDA"]["failed_at"] -= OWED_FOR + 1
    time_passes()
    await cycle()
    assert "NVDA" not in engine._queue and "不再重试" in engine.store.activity(limit=1)[0]["message"]


async def test_a_stock_whose_analysis_keeps_failing_never_holds_up_another(engine: Engine):
    """An owed analysis waits by its own clock, out of the line: the other stocks are analysed as
    they come, at the usual pace, and the reader is told which stock it is that keeps failing."""
    for symbol in ("NVDA", "AMD"):
        engine.store.add_watch(symbol, symbol, None)
    plain, broken, tried = engine.analyst.analyse, {"NVDA"}, []

    async def analyse(watch: dict[str, Any], **given: Any) -> dict[str, Any]:
        tried.append(watch["symbol"])
        if watch["symbol"] in broken:
            raise LLMError("模型给出的答案不合格式：/exits/0: must have required property 'price'")
        return await plain(watch, **given)

    async def cycle() -> None:
        await engine._analysis_cycle()
        await asyncio.gather(*list(engine._tasks))

    engine.analyst.analyse = analyse  # type: ignore[method-assign]
    engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
    await cycle()
    assert tried == ["NVDA"] and engine._at_once() == 1  # until one succeeds, one at a time
    engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
    await cycle()
    assert tried == ["NVDA", "AMD"] and [row["symbol"] for row in engine.store.advisories()] == ["AMD"]
    # It was the one stock's own trouble: nothing is said of the channel, and the pace is the usual one.
    overview = await engine.overview()
    assert overview["analysis_outage"] is None and engine._at_once() == engine.settings["llm"]["concurrency"]
    (row,) = overview["queue"]["rows"]
    assert (row["symbol"], row["state"], row["waits"], row["failures"]) == ("NVDA", "waiting", "retry", 1)
    assert "不合格式" in row["error"] and parse_iso(row["until"]) > utcnow() + timedelta(seconds=200)
    assert (await engine.stock("NVDA"))["waiting"] == row and (await engine.stock("AMD"))["waiting"] is None
    for _ in range(3):  # its clock runs; whatever else comes is analysed meanwhile
        engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
        await cycle()
    assert tried == ["NVDA", *["AMD"] * 4] and len(engine.store.advisories(symbol="AMD")) == 4
    assert engine.store.alerts(limit=50) == [] or all(
        alert["symbol"] == "AMD" for alert in engine.store.alerts(limit=50)
    )
    # Its time comes and it fails again: the reader is told of this stock, and it waits longer.
    engine._queue["NVDA"]["due"] = 0.0
    failed_at = time.monotonic()
    await cycle()
    assert tried[-1] == "NVDA" and engine._queue["NVDA"]["due"] - failed_at >= RETRY_AFTER[1]
    (alert,) = [alert for alert in engine.store.alerts(limit=50) if alert["symbol"] == "NVDA"]
    assert alert["level"] == "notice" and alert["title"] == "NVDA 的研判连续 2 次没有做出来"
    assert "不合格式" in alert["body"] and "别的股票的研判不等它" in alert["body"]
    assert (await engine.overview())["analysis_outage"] is None
    engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
    await cycle()
    assert tried[-1] == "AMD" and len(engine.store.advisories(symbol="AMD")) == 5
    # The reader asks for it: tried at once, whatever its clock says.
    broken.clear()
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    assert engine.job_state("NVDA") == "queued"
    (written,) = await settle(engine, "NVDA", 1)
    assert written["trigger"] == "manual" and engine.queue()["rows"] == []


async def test_the_queue_says_where_every_analysis_stands_and_what_it_waits_for(engine: Engine):
    for symbol in ("NVDA", "AMD", "INTC", "MU"):
        engine.store.add_watch(symbol, symbol, None)
    engine.settings.update({"llm": {"concurrency": 1}, "analysis": {"daily_deep_limit": 1}})
    writing, finish = asyncio.Event(), asyncio.Event()
    plain = engine.llm.answer

    async def held(schema_model: type, **given: Any) -> Any:
        tell("call", "综合判断", model="gpt-6.2-sol")
        writing.set()
        await finish.wait()
        return await plain(schema_model, **given)

    engine.llm.answer = held  # type: ignore[method-assign]
    engine.request_analysis("NVDA", trigger="manual", note="读者要求", delay=0)
    await engine._analysis_cycle()
    await asyncio.wait_for(writing.wait(), 5)
    engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
    engine.request_analysis("INTC", trigger="manual", delay=0)
    engine.request_analysis("MU", trigger="news", news_ids=[], delay=90)  # the story may not be all in yet
    await engine._analysis_cycle()  # one at a time: nothing else starts
    queue = (await engine.overview())["queue"]
    assert queue["at_once"] == 1 and queue["today"] == {"written": 0, "ceiling": 1}
    running, first, second, settling = queue["rows"]
    assert (running["symbol"], running["state"], running["trigger"]) == ("NVDA", "running", "手动发起")
    assert running["doing"]["text"] == "综合判断" and running["started_at"] and running["note"] == "读者要求"
    # What the reader asked for goes before the news, and each row says how many go before it.
    assert (first["symbol"], first["waits"], first["ahead"]) == ("INTC", "turn", 1)
    assert (second["symbol"], second["waits"], second["ahead"]) == ("AMD", "turn", 2)
    assert (settling["symbol"], settling["waits"]) == ("MU", "settling")
    assert timedelta(seconds=60) < parse_iso(settling["until"]) - utcnow() <= timedelta(seconds=90)
    assert not any(row["capped"] for row in (first, second, settling))
    finish.set()
    await settle(engine, "NVDA", 1)
    # The day's ceiling is reached: what it will pass over says so beforehand, the reader's own is exempt.
    rows = {row["symbol"]: row for row in engine.queue()["rows"]}
    assert engine.queue()["today"] == {"written": 1, "ceiling": 1}
    assert rows["AMD"]["capped"] and rows["MU"]["capped"] and not rows.get("INTC", {}).get("capped")
    await settle(engine, "INTC", 1)
    await engine._analysis_cycle()
    await asyncio.gather(*list(engine._tasks))
    assert [row["symbol"] for row in engine.queue()["rows"]] == ["MU"]  # AMD was passed over
    # No model channel: nothing can start, and the row says that is why.
    engine.settings.update({"analysis": {"daily_deep_limit": 30}})
    engine.llm.ready = False
    engine.request_analysis("AMD", trigger="news", news_ids=[], delay=0)
    await engine._analysis_cycle()
    assert [(row["symbol"], row["waits"]) for row in engine.queue()["rows"]] == [
        ("AMD", "model"),
        ("MU", "settling"),
    ]


async def test_an_analysis_under_way_can_be_followed_and_is_forgotten_when_it_ends(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    published: list[tuple[str, dict[str, Any]]] = []
    engine.hub.publish = lambda kind, data=None: published.append((kind, data))  # type: ignore[method-assign]
    writing, finish = asyncio.Event(), asyncio.Event()
    plain = engine.llm.answer

    async def spoken(schema_model: type, **given: Any) -> Any:
        tell("task", "深度研判")
        tell("call", "联网查证", model="gpt-6.2-sol")
        tell("search", "nvidia guidance official release")
        tell("say", "基本面没有变化，")
        writing.set()
        await finish.wait()
        return await plain(schema_model, **given)

    engine.llm.answer = spoken  # type: ignore[method-assign]
    assert engine.progress("NVDA") == {"state": None}
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    assert engine.progress("NVDA") == {"state": "queued"}
    await engine._analysis_cycle()
    await asyncio.wait_for(writing.wait(), 5)
    told = engine.progress("NVDA")
    assert told["state"] == "running" and told["writing"] == "基本面没有变化，" and told["started_at"]
    assert [(step["n"], step["kind"], step["text"]) for step in told["steps"]] == [
        (0, "stage", "读取行情、财报、期权和相关新闻"),
        (1, "task", "深度研判"),
        (2, "call", "联网查证"),
        (3, "search", "nvidia guidance official release"),
    ]
    events = [data for kind, data in published if kind == "progress"]
    assert all(event["symbol"] == "NVDA" for event in events)
    assert [event["step"]["n"] for event in events if "step" in event] == [0, 1, 2, 3]
    assert events[-1] == {"symbol": "NVDA", "writing": "基本面没有变化，"}
    tell("say", "没有人在听的话，不会记到任何一只股票头上")  # outside the analysis: nobody is listening
    assert engine.progress("NVDA")["writing"] == "基本面没有变化，"

    finish.set()
    await settle(engine, "NVDA", 1)
    assert engine.progress("NVDA") == {"state": None} and not engine._progress  # nothing is kept afterwards


def test_the_progress_of_an_analysis_is_served_for_watched_stocks_only(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        assert client.get("/api/stocks/NVDA/progress").status_code == 404
        client.app.state.engine.store.add_watch("NVDA", "NVIDIA CORP", None)
        assert client.get("/api/stocks/nvda/progress").json()["state"] in (
            None,
            "queued",
            "running",
            "onboarding",
        )


async def test_muted_symbols_and_low_importance_stay_inside_the_dashboard(engine: Engine):
    quiet = await engine.raise_alert(level="info", title="例行更新", body="…", symbol="NVDA")
    muted = await engine.raise_alert(level="urgent", title="大事", body="…", symbol="NVDA", muted=True)
    assert quiet["deliveries"] == {"held": "重要度未达到推送阈值"}
    assert muted["deliveries"] == {"held": "该股票已静音"}


def test_dashboard_requires_a_session_when_a_password_is_set(tmp_path):
    with TestClient(create_app(config(tmp_path, password="open-sesame"))) as client:
        assert client.get("/").status_code == 200  # the shell itself is public
        assert client.get("/api/overview").status_code == 401
        session = client.get("/api/session").json()
        assert (session["auth_required"], session["authenticated"]) == (True, False)
        assert session["password_managed_here"] is False  # fixed by the environment
        assert (
            client.post("/api/password", json={"current": "open-sesame", "new": "another-one"}).status_code
            == 401
        )
        assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
        assert client.post("/api/login", json={"password": "open-sesame"}).status_code == 200
        assert client.get("/api/overview").json()["data_mode"] == "simulated"
        assert client.get("/api/meta").json()["stances"]["watch"] == "观望"
        saved = client.put("/api/settings", json={"alerts": {"min_importance": 70}}).json()
        assert saved["alerts"]["min_importance"] == 70
        assert (
            client.post("/api/settings/test-channel", json={"channel": "telegram"})
            .json()["result"]
            .startswith("未填写")
        )
        client.post("/api/logout")
        assert client.get("/api/overview").status_code == 401
        for _ in range(6):
            client.post("/api/login", json={"password": "guess"})
        assert client.post("/api/login", json={"password": "open-sesame"}).status_code == 429  # throttled


async def test_logout_revokes_only_this_session_and_ends_its_live_stream(tmp_path):
    app = create_app(config(tmp_path, password="fixture-password"))
    hello = asyncio.Event()

    async def observe(scope, receive, send):
        async def forward(message):
            if message.get("body", b"").startswith(b"event: hello"):
                hello.set()
            await send(message)

        await app(scope, receive, forward)

    transport = httpx.ASGITransport(app=observe)
    engine, gate = app.state.engine, app.state.gate
    try:
        async with (
            httpx.AsyncClient(transport=transport, base_url="https://advisor.test") as first,
            httpx.AsyncClient(transport=transport, base_url="https://advisor.test") as second,
            asyncio.timeout(5),
        ):
            for client in (first, second):
                assert (await client.post("/api/login", json={"password": "fixture-password"})).is_success
            old = first.cookies[SESSION_COOKIE]
            assert old != second.cookies[SESSION_COOKIE]
            seal = gate.approval_seal("example", "terms")
            events = asyncio.create_task(first.get("/api/events"))
            await hello.wait()
            assert (await first.post("/api/logout")).is_success
            assert SESSION_COOKIE not in first.cookies
            assert (await events).text == "event: hello\ndata: {}\n\n"
            assert not engine.hub._subscribers
            first.cookies.set(SESSION_COOKIE, old)
            assert not (await first.get("/api/session")).json()["authenticated"]
            assert (await first.get("/api/meta")).status_code == 401
            assert (await second.get("/api/meta")).is_success
            assert gate.approval_seal("example", "terms") == seal
    finally:
        await engine.stop()


def test_session_lifetime_password_rotation_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite3"
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    with closing(Store(path)) as store:
        gate = Gate(store)
        gate.set_password("fixture-password")
        old, other = gate.issue(), gate.issue()
        assert old != other
        gate.revoke(old)
    with closing(Store(path)) as store:
        gate = Gate(store)
        assert not gate.valid(old) and gate.valid(other)
        now += SESSION_SECONDS
        assert not gate.valid(other)
        fresh = gate.issue()
        now -= SESSION_SECONDS  # a clock correction cannot revive the pruned session
        assert not gate.valid(other) and gate.valid(fresh)
        previous = Gate(store)
        gate.set_password("replacement-password")
        assert not gate.valid(fresh) and not previous.valid(fresh)
        fixed = Gate(store, "fixture-fixed")
        token = fixed.issue()
        assert Gate(store, "fixture-fixed").valid(token)
        assert not Gate(store, "fixture-different").valid(token)


def test_without_a_password_the_api_is_open(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        session = client.get("/api/session").json()
        assert session.pop("build")
        for suffix in ("", "?compact=true"):
            meta = client.get("/api/meta" + suffix).json()
            assert meta["version"] == __version__
            assert meta["schema_version"] == SCHEMA_VERSION
        assert session == {
            "auth_required": False,
            "authenticated": True,
            "password_managed_here": True,
            "language": "zh",  # said before anybody signs in: the sign-in page is written in it too
        }
        assert client.get("/api/news").json() == {"items": [], "has_more": False, "sources": []}
        assert client.get("/api/stocks/NVDA").status_code == 404
        assert client.get("/static/styles.css").status_code == 200


def test_the_pages_own_files_are_asked_about_on_every_load(tmp_path):
    # Left to guess, a browser keeps a module for a while and runs yesterday's page against today's server.
    with TestClient(create_app(config(tmp_path))) as client:
        path = "/static/js/pages/settings.js"
        script = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
        assert script.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in script.headers["vary"].lower()
        original = client.get(path, headers={"Accept-Encoding": "identity, gzip;q=0"})
        assert "content-encoding" not in original.headers and original.content == script.content
        part = client.get(path, headers={"Range": "bytes=0-49", "Accept-Encoding": "gzip"})
        assert part.status_code == 206 and part.content == original.content[:50]
        assert "content-encoding" not in part.headers
        assert "content-encoding" not in client.get("/api/session").headers
        unchanged = client.get(path, headers={"If-None-Match": script.headers["etag"]})
        assert unchanged.status_code == 304 and unchanged.headers["cache-control"] == "no-cache"
        assert client.get("/").headers["cache-control"] == "no-cache"


async def test_switching_market_source_never_reuses_simulated_data(engine: Engine):
    research = engine.research
    await research.refresh_quotes(["NVDA"])
    simulated = await research.bars("NVDA")
    assert research.data_mode == "simulated" and len(simulated) > 1000 and research.quote("NVDA")

    research.use(None)  # e.g. demo mode switched off, no keys yet
    assert (
        research.data_mode == "none" and await research.bars("NVDA") == [] and research.quote("NVDA") is None
    )
    assert await research.options_view("NVDA", 100.0, 30.0) is None

    class Live:  # a real provider that has nothing for this symbol
        name, feeds = "alpaca", {"stocks": "sip", "options": "opra"}

        async def daily_bars(self, symbols: list[str], start: Any) -> dict[str, list]:
            return {}

    research.use(Live())  # type: ignore[arg-type]
    assert research.data_mode == "live" and await research.bars("NVDA") == []
    assert engine.store.cache_get("bars:demo:NVDA")["bars"] == simulated[: len(simulated)]


async def test_a_stock_whose_bars_come_back_empty_is_asked_about_again(engine: Engine):
    class Sparse(DemoMarket):
        """A provider that has nothing for ANT at first, and a week of sessions later."""

        name = "alpaca"
        listed = False

        def __init__(self) -> None:
            super().__init__()
            self.asked: list[list[str]] = []

        async def daily_bars(self, symbols: list[str], start: Any) -> dict[str, list[list[Any]]]:
            self.asked.append(list(symbols))
            bars = await super().daily_bars([*symbols, "NVDA"], start)
            return {**bars, "ANT": bars["NVDA"][-6:] if self.listed else []}

    provider = Sparse()
    engine.research.use(provider)
    assert await engine.research.market_view("ANT") is None
    assert await engine.research.market_view("ANT") is None  # not hammered while it has nothing...
    assert sum("ANT" in symbols for symbols in provider.asked) == 1
    provider.listed = True
    engine.research._barless["ANT"] = 0.0  # ...and asked again once the pause is over, the same day
    young = await engine.research.market_view("ANT")
    assert young["history_sessions"] == 6 and young["trend"]["label"] == "上市不久"


async def test_saving_keys_ends_demo_mode_and_reviews_simulated_advice(engine: Engine, monkeypatch):
    await engine.add_symbol("NVDA")
    assert (await settle(engine, "NVDA", 1))[0]["context"]["data_mode"] == "simulated"

    # Real keys win over demo mode at once. The simulator stands in for the network behind the adapter.
    simulator = DemoMarket()
    for call in ("daily_bars", "quotes", "option_chain", "analysis_chain"):
        monkeypatch.setattr(Alpaca, call, staticmethod(getattr(simulator, call)))
    monkeypatch.setattr("advisor.engine.is_market_open", lambda: False)
    engine.apply_settings({"sources": {"alpaca_key_id": " PKTEST ", "alpaca_secret_key": "secret"}})
    assert engine.research.data_mode == "live" and engine.research.market.name == "alpaca"
    assert engine.settings["sources"]["alpaca_key_id"] == "PKTEST"
    assert engine.settings.public()["sources"]["alpaca_secret_key"] == "••••"

    # The advisory written from simulated prices is reviewed, as a first look rather than a change of mind.
    engine.llm.reply = analysis(stance="reduce", importance=90, headline="估值偏高，建议减仓")
    await engine._market_cycle()
    latest = (await settle(engine, "NVDA", 2))[0]
    assert latest["trigger"] == "scheduled" and latest["context"]["data_mode"] == "live"
    assert "stance_changed_from" not in latest["analysis"] and "调整" not in engine.store.alerts()[0]["title"]
    await engine._market_cycle()
    assert engine.job_state("NVDA") is None  # now current: nothing more to review

    engine.apply_settings({"sources": {"alpaca_key_id": "", "alpaca_secret_key": ""}})
    assert engine.research.data_mode == "simulated"  # no keys: back to what demo mode can show


async def test_positions_come_from_the_brokerage_account_and_shape_the_drafted_order(engine: Engine):
    await engine.add_symbol("NVDA")
    await settle(engine, "NVDA", 1)
    engine.store.update_watch("NVDA", {"shares": 1.0, "cost_basis": 1.0})  # typed in by hand earlier
    assert (await engine.stock("NVDA"))["position"]["source"] == "manual"

    await engine.research.refresh_portfolio()
    stock = await engine.stock("NVDA")
    held, account = stock["position"], stock["account"]
    assert held["source"] == "broker" and held["shares"] == 40.0 and account["equity"] > 60_000
    portfolio = (await engine.overview())["portfolio"]
    by_symbol = {row["symbol"]: row for row in portfolio["positions"]}
    assert by_symbol["NVDA"]["watched"] and not by_symbol["AAPL"]["watched"]
    assert sum(row["weight_pct"] for row in portfolio["positions"]) < 100  # the rest is cash

    # The stored advice is to buy between 100 and 110: never chase above the zone.
    ticket = stock["ticket"]
    assert ticket["side"] == "buy" and ticket["limit_price"] == min(stock["quote"]["ask"], 110.0)
    assert ticket["shares"] is not None and ticket["basis"]

    # A new advisory remembers the order drafted with it, and the alert quotes it.
    engine.llm.reply = analysis(stance="reduce", importance=90, headline="估值偏高，建议减仓")
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    latest = (await settle(engine, "NVDA", 2))[0]
    assert latest["context"]["ticket"]["side"] == "sell" and latest["context"]["ticket"]["shares"] == 20
    assert "拟单：限价卖出 NVDA 20 股" in engine.store.alerts()[0]["body"]

    class DataOnly(DemoMarket):  # keys that can read prices but no brokerage account
        name = "alpaca"

        async def account(self) -> dict:
            raise SourceError("alpaca", "forbidden", 403)

    engine.research.attach(DataOnly())  # type: ignore[arg-type]
    await engine.research.refresh_portfolio()
    assert engine.research.account is None and (await engine.overview())["portfolio"] is None


async def test_a_loaded_chart_series_is_refreshed_from_the_bar_before_its_newest(engine: Engine):
    research, asked = engine.research, []
    fetch = research.market.bars

    async def spy(symbols: list[str], start: Any, interval: str) -> dict[str, list]:
        asked.append(start)
        return await fetch(symbols, start, interval)

    research.market.bars = spy  # type: ignore[method-assign]
    first = await research.chart_bars("NVDA", "5m")
    fetched_at, rows = research._charts["NVDA", "5m"]
    research._charts["NVDA", "5m"] = (fetched_at - 10_000, rows[:-3])  # stale, and three bars behind

    assert await research.chart_bars("NVDA", "5m") == first
    # Only the tail was requested: from the bar before the newest kept, which a late trade may still change.
    assert len(asked) == 2 and int(asked[1].timestamp()) == rows[-5][0]


async def test_each_analysis_starts_from_the_background_the_last_one_left(engine: Engine):
    await engine.add_symbol("NVDA")
    first = (await settle(engine, "NVDA", 1))[0]
    assert first["context"]["research"] == {
        "available": True,
        "searches": ["nvidia guidance official release"],
        "model": "fake-researcher",
    }
    assert first["analysis"]["research"][0]["url"].startswith("https://")
    assert '"web_research":"available"' in engine.llm.prompts[-1] and engine.llm.calls[-1] == "analysis+web"
    assert first["model"] == "fake:model" and first["context"]["cost"] == {"seconds": 1.5, "tokens": 1200}
    assert "三季度营收创新高" not in engine.llm.prompts[-1]  # nothing on file yet

    background = engine.store.background("NVDA")
    assert background["brief"].startswith("设计并销售 AI 芯片")
    assert [note["text"] for note in background["notes"]] == ["三季度营收创新高并上调指引"]

    # The reader adds a note; the next analysis is shown both, repeats one and learns something new.
    engine.store.add_background_notes("NVDA", [{"kind": "user", "text": "我打算拿三年以上", "date": ""}])
    engine.llm.reply = analysis(
        background_brief="设计并销售 AI 芯片；出口管制是当前主线。",
        background_notes=[
            {"date": "2026-11-17", "kind": "event", "text": "三季度营收创新高并上调指引"},
            {"date": "2026-11-28", "kind": "question", "text": "新一轮出口管制是否覆盖主力型号尚无定论"},
        ],
    )
    engine.settings.update({"analysis": {"web_research": False}})
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    second = (await settle(engine, "NVDA", 2))[0]
    shown = engine.llm.prompts[-1]
    assert "三季度营收创新高并上调指引" in shown and "我打算拿三年以上" in shown
    assert '"web_research":"unavailable"' in shown and engine.llm.calls[-1] == "analysis"
    assert second["context"]["research"] == {
        "available": False,
        "state": "disabled",
        "searches": [],
        "model": "",
    }

    background = engine.store.background("NVDA")
    assert background["brief"].endswith("出口管制是当前主线。")
    assert [note["kind"] for note in background["notes"]] == ["event", "user", "question"]  # no duplicate
    assert (await engine.stock("NVDA"))["background"]["notes"][-1]["advisory_id"] == second["id"]


async def test_a_long_dossier_is_consolidated_without_losing_what_still_matters(engine: Engine):
    await engine.add_symbol("NVDA")
    await settle(engine, "NVDA", 1)
    engine.settings.update({"analysis": {"dossier_notes": 6}})
    ahead = (market_day() + timedelta(days=5)).isoformat()
    engine.store.add_background_notes(
        "NVDA",
        [
            {"date": "2026-10-01", "kind": "event", "text": "十月初股价因传闻单日下跌 4%"},
            {"date": "2026-10-20", "kind": "question", "text": "出口许可是否覆盖主力型号尚无定论"},
            {"date": "2026-10-28", "kind": "event", "text": "一家卖方机构上调了目标价"},
            {"date": "2026-11-05", "kind": "resolved", "text": "商务部确认主力型号需要逐单许可"},
            {"date": "2026-11-10", "kind": "fact", "text": "数据中心业务占收入约八成"},
            {"date": ahead, "kind": "event", "text": "参议院将就出口管制举行听证"},
            {"date": "", "kind": "fact", "text": "制造依赖台积电"},
            {"date": "", "kind": "user", "text": "我打算拿三年以上"},
        ],
    )
    assert engine.dossier.due("NVDA") and (await engine.stock("NVDA"))["background"]["limit"] == 6
    engine.llm.consolidation = Consolidation(
        brief="设计并销售 AI 芯片，数据中心占收入约八成，制造依赖台积电。",
        notes=[
            {"date": "2026-11-05", "kind": "resolved", "text": "出口许可之争已有定论：主力型号需逐单许可"},
            {
                "date": "2026-11-17",
                "kind": "event",
                "text": "三季度营收创新高并上调指引",
            },  # returned as it was
        ],
    )
    assert await engine.consolidate("NVDA") == {"ok": True, "before": 7, "after": 2}
    assert engine.llm.calls[-1] == "compaction" and "我打算拿三年以上" in engine.llm.prompts[-1]
    asked = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert asked["ahead"] == [{"date": ahead, "text": "参议院将就出口管制举行听证"}]  # shown, not on offer
    assert len(asked["notes"]) == 7 and asked["reader_notes"] == ["我打算拿三年以上"]

    view = (await engine.stock("NVDA"))["background"]
    assert view["brief"].endswith("制造依赖台积电。")
    assert {note["text"] for note in view["notes"]} == {
        "出口许可之争已有定论：主力型号需逐单许可",
        "三季度营收创新高并上调指引",
        "参议院将就出口管制举行听证",  # still ahead of us: never handed over for rewriting
        "我打算拿三年以上",  # the reader's own note is never rewritten
    }
    assert view["carried_chars"] < 120 and len(view["archived"]) == 6 and not engine.dossier.due("NVDA")
    # What the next analysis reads is the short version, and nothing was deleted: a note can come back.
    assert "十月初股价因传闻" not in json.dumps(engine.dossier.material("NVDA"), ensure_ascii=False)
    retired = next(note for note in view["archived"] if note["text"].startswith("十月初"))
    engine.store.restore_background_note("NVDA", retired["id"])
    assert "十月初股价因传闻单日下跌 4%" in json.dumps(engine.dossier.material("NVDA"), ensure_ascii=False)

    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise LLMError("模型没有回答")

    before = engine.store.background("NVDA")
    engine.llm.structured = refuse
    assert (await engine.consolidate("NVDA"))["ok"] is False
    assert engine.store.background("NVDA") == before  # a failed tidy leaves the dossier as it was


async def test_events_still_ahead_survive_a_consolidation_even_when_two_share_a_day(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    ahead = (market_day() + timedelta(days=3)).isoformat()
    past = [
        {"date": f"2026-10-{day:02d}", "kind": "event", "text": f"十月 {day} 日的一条旧闻"}
        for day in range(1, 9)
    ]
    coming = [
        {"date": ahead, "kind": "event", "text": "公司发布财报"},
        {"date": ahead, "kind": "event", "text": "监管机构举行听证"},
    ]
    engine.store.add_background_notes("NVDA", [*past, *coming])
    engine.settings.update({"analysis": {"dossier_notes": 6}})
    assert engine.dossier.due("NVDA")

    # The model answers with a reworded note about one of the two, dated that same day, and nothing else.
    reworded = {"date": ahead, "kind": "event", "text": "公司将在当天发布财报"}
    engine.llm.consolidation = Consolidation(brief="简介", notes=[reworded])
    assert await engine.consolidate("NVDA") == {"ok": True, "before": 8, "after": 1}

    asked = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert [note["text"] for note in asked["ahead"]] == ["公司发布财报", "监管机构举行听证"]
    assert all(note["date"] < ahead for note in asked["notes"])  # neither was offered for rewriting
    in_play = {note["text"] for note in engine.store.background("NVDA")["notes"]}
    assert {"公司发布财报", "监管机构举行听证"} <= in_play  # both, although the answer named only one
    assert all(note["date"] != ahead for note in engine.store.archived_background_notes("NVDA"))
    assert "监管机构举行听证" in json.dumps(engine.dossier.material("NVDA"), ensure_ascii=False)


async def test_routine_reviews_and_parallel_triage_use_their_own_tasks(engine: Engine):
    await engine.add_symbol("NVDA")
    await settle(engine, "NVDA", 1)
    opinion = {"advisor": "gpt-6.2-astra", "question": "听证前买不买？", "opinion": "等听证后再买。"}
    engine.llm.advice = (opinion,)
    engine.request_analysis("NVDA", trigger="scheduled", delay=0)
    review = (await settle(engine, "NVDA", 2))[0]
    assert engine.llm.calls[-1] == "review+web"  # a quiet-week look is its own task, with its own model
    assert review["context"]["advice"] == [opinion]  # what an advisor said stays with the advisory
    engine.llm.advice = ()
    # ... and that is where the Models page counts from: of the analyses on file, how many asked.
    record = engine.store.consulted(iso(utcnow() - timedelta(days=30)))
    assert (record["analyses"], record["consulted"]) == (2, 1)
    assert record["latest"] == {
        "id": review["id"],
        "symbol": "NVDA",
        "at": review["created_at"],
        "advisors": ["gpt-6.2-astra"],
    }

    topics = (
        "raises full-year revenue guidance",
        "recalls a batch of graphics cards",
        "names a new finance chief",
        "wins a sovereign cloud contract in Japan",
        "faces an antitrust probe in Brussels",
        "plans a ten-for-one split",
        "opens a robotics lab in Zurich",
        "settles a patent dispute with a rival",
        "delays its next data-centre chip",
        "buys a networking startup",
        "is added to a major bond index",
        "cuts prices on gaming laptops",
        "signs a long-term wafer supply deal",
        "reports a breach at a supplier",
        "announces a quarterly dividend",
    )
    engine.newsroom._store_articles(
        [article(f"s{number}", f"Nvidia {topic}") for number, topic in enumerate(topics)]
    )
    engine.llm.calls.clear()
    judged = await engine.newsroom.triage()
    assert len(judged) == 15 and engine.llm.calls == ["triage", "triage"]  # two batches, side by side


async def test_each_finished_news_batch_reaches_the_engine_once_before_slow_batches(engine, monkeypatch):
    engine.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 2}})
    engine.store.add_watch("NVDA", "NVDA", None)
    slow = engine.store.add_news(article("slow", "Slow verdict"))
    fast = engine.store.add_news(article("fast", "Fast verdict"))
    entered, ready, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original, consider = engine.llm.structured, engine._consider
    seen = []

    async def delayed(*args, **kwargs):
        if "Slow verdict" in kwargs["user"]:
            entered.set()
            await release.wait()
        return await original(*args, **kwargs)

    def finished(row):
        seen.append(row["id"])
        consider(row)
        ready.set()

    monkeypatch.setattr(engine.llm, "structured", delayed)
    monkeypatch.setattr(engine, "_consider", finished)
    cycle = asyncio.create_task(engine._triage_cycle())
    try:
        await asyncio.wait_for(asyncio.gather(entered.wait(), ready.wait()), 2)
        assert seen == [fast] and not cycle.done()
        assert engine.store.news(slow)["status"] == "new"
        assert set(engine._queue["NVDA"]["news_ids"]) == {fast}
    finally:
        release.set()
        await cycle
    assert seen == [fast, slow]


async def test_a_reworded_headline_can_inherit_only_the_same_facts(engine):
    desk = engine.newsroom

    def story(uid, title, **fields):
        return article(uid, title, symbols=["ZXQQ"], publisher="Synthetic Wire", **fields)

    original = "Quillwave and Starpond abandon merger talks"
    rewritten = "Quillwave and Starpond call off merger talks"
    [head] = desk._store_articles([story("head", original)])
    await desk.triage()
    [retold, added, detail] = desk._store_articles(
        [
            story("retold", rewritten),
            story("added", rewritten + " and announce a supply agreement"),
            story("detail", rewritten, summary="The parties agreed to pay a termination fee."),
        ]
    )
    assert retold["cluster_id"] == head["id"] and retold["status"] == "triaged"
    assert all(row["cluster_id"] == row["id"] and row["status"] == "new" for row in (added, detail))

    desk._store_articles([story("head", "Quillwave and Starpond resume merger talks")])
    assert engine.store.news(retold["id"])["cluster_id"] == retold["id"]
    assert engine.store.news(head["id"])["status"] == "new"

    for index, (left, right) in enumerate(
        (
            (
                "Quillwave files annual ownership report on April 1",
                "Quillwave files annual ownership report on April 2",
            ),
            (
                "Quillwave investors re-elect director Arden Vale",
                "Quillwave investors re-elect director Arden Lake",
            ),
            (
                "Quillwave shareholders approve proposal A on warrants",
                "Quillwave shareholders approve proposal B on warrants",
            ),
            ("Quillwave raises full year sales guidance", "Quillwave lowers full year sales guidance"),
            ("Quillwave changes target from $8 to $9", "Quillwave changes target from $9 to $8"),
            ("Quillwave quarterly earnings growth +15%", "Quillwave quarterly earnings growth -15%"),
        )
    ):
        [first] = desk._store_articles([story(f"fact-{index}", left)])
        await desk.triage()
        [second] = desk._store_articles([story(f"other-{index}", right)])
        assert second["status"] == "new" and second["cluster_id"] != first["cluster_id"]


@pytest.mark.parametrize("found_by", ["", *MONITORED])
async def test_an_old_matching_title_supplies_evidence_without_deciding_novelty(engine, found_by):
    desk = engine.newsroom
    title = "Quillwave updates quarterly shipment figures"
    now = article(
        "current",
        title,
        symbols=["ZXQQ"],
        summary="Orders are confirmed.",
        published_at=iso(utcnow()),
    )
    older = now | {
        "uid": "old",
        "source": found_by or now["source"],
        "summary": "Orders are expected.",
        "published_at": iso(utcnow() - timedelta(days=10)),
    }
    desk._store_articles([older])
    [current] = desk._store_articles([now])
    assert current["status"] == "new" and current["id"] == current["cluster_id"]
    [saved] = await desk.triage()
    assert saved["status"] == "triaged"
    assert current["summary"] in engine.llm.prompts[-1]
    # Nothing a monitor came upon is handed on with what the feeds bring.
    assert (older["summary"] in engine.llm.prompts[-1]) == (not found_by)


async def test_bad_triage_numbers_pause_by_version_survive_restart_and_can_be_retried(engine, monkeypatch):
    now = utcnow()
    for module in ("advisor.store", "advisor.newsroom"):
        monkeypatch.setattr(module + ".utcnow", lambda: now)
    desk, store = engine.newsroom, engine.store

    def story(key):
        return article(key, f"Quillwave report {key}", symbols=["ZXQQ"], published_at=iso(now))

    missed = store.add_news(story("missing"))
    sibling = store.add_news(story("retelling") | {"cluster_id": missed})
    duplicate = store.add_news(story("duplicate"))
    good = store.add_news(story("matched"))
    original = engine.llm.structured

    async def incomplete(*args, **kwargs):
        batch = await original(*args, **kwargs)
        if len(batch.items) == 3:
            valid, doubled, _ = batch.items
            batch.items = [
                doubled,
                valid,
                doubled.model_copy(update={"relevant": False}),
                valid.model_copy(update={"id": 99}),
            ]
        else:
            assert len(batch.items) == 1
            batch.items = []
        return batch

    monkeypatch.setattr(engine.llm, "structured", incomplete)
    assert [row["id"] for row in await desk.triage()] == [good]
    assert {r["id"]: r["reason"] for r in store.triage_gaps()} == {
        missed: "missing",
        sibling: "missing",
        duplicate: "duplicate",
    }
    assert 0 < desk.next_triage(60) <= 30
    assert not await desk.triage() and engine.llm.calls == ["triage"]
    now += timedelta(seconds=31)
    assert not await desk.triage() and len(engine.llm.calls) == 3
    with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as restarted:
        assert not restarted.pending_triage(50)
        assert len(restarted.triage_gaps()) == 3
        assert all(
            not g["retry_at"] and restarted.news(g["id"])["status"] == "new" for g in restarted.triage_gaps()
        )
    now += timedelta(days=1)
    assert not await desk.triage() and len(engine.llm.calls) == 3
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    transport = httpx.ASGITransport(app=create_app(engine.config))
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        gaps = (await client.get("/api/news")).json()["triage_gaps"]
        versions = {row["id"]: row["version_id"] for row in gaps}
        engine._wakes["triage"].clear()
        path = f"/api/news/{duplicate}/retry-triage?version={versions[duplicate]}"
        assert (await client.post(path, json={})).is_success and engine._wakes["triage"].is_set()
        assert (await client.post(path, json={})).status_code == 409
        monkeypatch.setattr(engine.llm, "structured", original)
        assert [r["id"] for r in await desk.triage()] == [duplicate]
        store.refresh_news(story("missing") | {"summary": "A new factory opened."})
        assert (
            await client.post(f"/api/news/{missed}/retry-triage?version={versions[missed]}", json={})
        ).status_code == 409
        monkeypatch.setattr(engine.llm, "structured", incomplete)
        assert not await desk.triage()
        by_id = {g["id"]: g for g in store.triage_gaps()}
        assert by_id[missed]["retry_at"] and not by_id[sibling]["retry_at"]
        assert by_id[missed]["version_id"] != versions[missed]
    # Revised by an earlier release, which knows nothing of the list, it is asked about like any new text.
    stale = "UPDATE triage_gaps SET version_id=?, retry_at=NULL WHERE news_id=?"
    store.execute(stale, (versions[missed], missed))
    with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as upgraded:
        assert [row["id"] for row in upgraded.pending_triage(50)] == [missed]


async def test_an_empty_triage_reply_costs_at_most_one_extra_wave_per_round(engine, monkeypatch):
    now = utcnow()
    for module in ("advisor.store", "advisor.newsroom"):
        monkeypatch.setattr(module + ".utcnow", lambda: now)
    engine.settings.update({"tuning": {"triage_lanes": 1, "triage_batch": 4}})
    for key in ("a", "b", "c"):
        engine.store.add_news(article(key, f"Quillwave {key}", symbols=["ZXQQ"]))
    original = engine.llm.structured

    async def empty(*args, **kwargs):
        batch = await original(*args, **kwargs)
        batch.items = []
        return batch

    monkeypatch.setattr(engine.llm, "structured", empty)
    assert not await engine.newsroom.triage()
    monkeypatch.setattr(engine.llm, "structured", original)
    now += timedelta(seconds=31)
    fresh = engine.store.add_news(
        article("fresh", "Starpond reports", symbols=["ZXQQ"], published_at=iso(now))
    )
    saved = await engine.newsroom.triage()
    assert len(saved) == 2 and saved[0]["id"] == fresh
    assert len(engine.store.triage_gaps()) == 2 and len(engine.llm.calls) == 3


async def test_failed_batch_waits_without_blocking_new_stories_or_overwriting_independent_results(
    engine, monkeypatch
):
    engine.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 1}})
    original = engine.llm.structured
    first = engine.store.add_news(article("pending", "First story"))
    attempts = []

    async def attempt(*args, **kwargs):
        attempts.append(kwargs["user"])
        if len(attempts) == 1:
            raise LLMError("both models failed")
        if len(attempts) == 3:
            engine.store.set_news_status([first], "analyzed")
        return await original(*args, **kwargs)

    monkeypatch.setattr(engine.llm, "structured", attempt)
    assert 0 < await engine._triage_cycle() <= 30
    assert engine.store.news(first)["status"] == "new" and not engine.store.triage_gaps()
    second = engine.store.add_news(
        article("other", "Other story", published_at=iso(utcnow() - timedelta(hours=4)))
    )
    await engine._triage_cycle()
    assert engine.store.news(second)["status"] == "triaged"
    assert len(attempts) == 2 and "First story" not in attempts[1]
    engine.newsroom._deferred.clear()
    assert await engine.newsroom.triage() == []
    assert len(attempts) == 3 and engine.store.news(first)["status"] == "analyzed"


async def test_failed_stories_back_off_together_until_new_material_arrives(engine, monkeypatch):
    from types import SimpleNamespace

    now = 100
    monkeypatch.setattr("advisor.newsroom.time", SimpleNamespace(monotonic=lambda: now))
    first = engine.store.add_news(article("pending", "First story"))
    original = engine.llm.structured
    calls = []

    async def failed(*args, **kwargs):
        calls.append(kwargs["user"])
        raise LLMError("outage")

    monkeypatch.setattr(engine.llm, "structured", failed)
    for i, delay in enumerate([30, 60, 120, 180, 180], 1):
        assert not await engine.newsroom.triage()
        assert engine.newsroom.next_triage(300) == delay
        now += delay - 1
        assert not await engine.newsroom.triage() and len(calls) == i
        now += 1
    now -= 1
    second = engine.store.add_news(article("update", "New details", cluster_id=first))
    monkeypatch.setattr(engine.llm, "structured", original)
    assert {row["id"] for row in await engine.newsroom.triage()} == {first, second}
    assert not engine.newsroom._deferred


async def test_cancelling_triage_waits_for_children_and_leaves_work_eligible(engine, monkeypatch):
    pending = engine.store.add_news(article("pending", "Unfinished story"))
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def wait(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(engine.llm, "structured", wait)
    cycle = asyncio.create_task(engine._triage_cycle())
    await asyncio.wait_for(entered.wait(), 2)
    cycle.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cycle
    assert stopped.is_set() and not engine.newsroom._triage_lock.locked()
    assert engine.store.news(pending)["status"] == "new" and not engine.newsroom._deferred


def test_models_are_listed_assigned_and_validated_over_the_api(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        listing = client.get("/api/models").json()
        tasks = [
            "comparison",
            "triage",
            "analysis",
            "review",
            "research",
            "reading",
            "compaction",
            "discussion",
            "checkpoint",
            "checkpoint_fast",
            "checkpoint_source",
            "event_search",
            "event_corroboration",
            "event_criteria",
            "event_review",
            "event_judge",
            "intraday",
            "calibration_judge",
            "draft_check",
            "gate",
            "brief",
            "allocation",
            "assistant",
        ]
        assert [row["task"] for row in listing["plan"]] == tasks
        helpers = [row["task"] for row in listing["plan"] if row["helper"]]
        assert helpers == ["research", "reading"]  # steps of a judgment, where research is a step of its own
        assert all(row["has_effort"] for row in listing["plan"])
        assert listing["opencodex"]["mode"] == "shared" and set(listing["modes"]) == {"shared", "standalone"}
        assert listing["efforts"] == ["low", "medium", "high", "xhigh", "max"]
        assert listing["advisors"]["tasks"] == ["深度研判", "定期复评", "全局助理"]
        # How readily the judge asks is the reader's to choose, and what has been asked is on record.
        assert listing["advisors"]["when_choices"] == {
            "hard": "只在疑难时",
            "weighty": "分量重的判断都问",
            "always": "每次都问",
        }
        assert listing["advisors"]["record"] == {"analyses": 0, "consulted": 0, "latest": None, "days": 30}

        choice = {"llm": {"tasks": {"analysis": {"model": "anthropic/claude-fable-5-2", "effort": "max"}}}}
        saved = client.put("/api/settings", json=choice).json()["llm"]["tasks"]
        assert saved["analysis"] == {"model": "anthropic/claude-fable-5-2", "effort": "max"}
        assert saved["triage"] == {"model": "", "effort": ""}  # untouched tasks stay automatic
        assert saved["checkpoint_fast"] == {"model": "", "effort": ""}
        assert saved["checkpoint_source"] == {"model": "", "effort": ""}
        quick = {"model": "openai/example", "effort": "low"}
        tasks_now = client.put("/api/settings", json={"llm": {"tasks": {"checkpoint_fast": quick}}}).json()
        assert tasks_now["llm"]["tasks"]["checkpoint_fast"] == quick
        assert tasks_now["llm"]["tasks"]["checkpoint"] == {"model": "", "effort": ""}

        def refused(patch: dict[str, Any]) -> bool:
            return client.put("/api/settings", json={"llm": patch}).status_code == 400

        assert refused({"tasks": {"triage": {"model": "--dangerously-skip-permissions"}}})
        assert refused({"tasks": {"triage": {"effort": "ludicrous"}}})
        luna = {"model": "gpt-6-luna", "effort": "none"}
        assert not refused({"tasks": {"brief": {"model": "", "effort": "none"}}})
        assert not refused({"tasks": {"brief": luna}})
        assert not refused({"opencodex": {"harness": "claude"}})
        assert not refused({"tasks": {"brief": luna, "triage": {"effort": "low"}}})
        assert refused({"tasks": {"triage": luna}})
        assert not refused({"opencodex": {"harness": "codex"}})
        assert refused({"tasks": {"brief": {"model": "combo/gpt-6.3-astra--fast"}}})
        assert not refused({"tasks": {"brief": {"model": "combo/gpt-6.3-astra", "effort": "low"}}})
        assert refused({"tasks": {"brief": {"effort": "none"}}})
        assert refused({"advisors": {"models": ["gpt-6-luna", "gpt-6.2-sol"], "effort": "none"}})
        assert refused({"tasks": {"analysis": {"model": "a b"}}})
        assert refused({"advisors": {"models": ["--evil"]}}) and refused({"advisors": {"effort": "extreme"}})
        assert refused({"advisors": {"when": "whenever"}})
        names = [" gpt-6.2-astra ", "", "gpt-6.2-astra", "anthropic/claude-fable-5-2"]
        saved = client.put("/api/settings", json={"llm": {"advisors": {"models": names}}}).json()["llm"]
        assert saved["advisors"] == {
            "enabled": True,
            "models": ["gpt-6.2-astra", "anthropic/claude-fable-5-2"],  # stored tidy
            "effort": "high",
            "when": "weighty",  # the weighty calls, unless the reader says otherwise
        }
        always = client.put("/api/settings", json={"llm": {"advisors": {"when": "always"}}}).json()
        assert always["llm"]["advisors"]["when"] == "always"
        assert refused({"opencodex": {"mode": "elsewhere"}}) and refused(
            {"opencodex": {"mode": "shared", "port": 80}}
        )
        assert (
            client.put(
                "/api/settings", json={"llm": {"opencodex": {"mode": "shared", "port": 10101}}}
            ).status_code
            == 200
        )
        assert client.post("/api/stocks/NVDA/background/consolidate").status_code == 404  # not watched


def test_model_tasks_use_opencodex_even_with_legacy_direct_credentials(tmp_path, monkeypatch):
    legacy = {"backend": "openai", "api_key": "old-direct-key", "base_url": "https://old.example/v1"}
    monkeypatch.setenv("LLM_BACKEND", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused-provider-key")
    with closing(Store(tmp_path / "advisor.sqlite3")) as store:
        store.save_settings("llm", legacy)
    app = create_app(config(tmp_path))
    assert app.state.engine.llm.status()["candidates"] == ["opencodex"]
    with TestClient(app) as client:
        first = client.put(
            "/api/settings",
            json={
                "llm": {"api_key": "ignored-new-key", "opencodex": {"port": 10101}},
                "analysis": {"daily_deep_limit": 25},
            },
        )
        assert first.status_code == 200
        assert not ({"api_key", "base_url"} & first.json()["llm"].keys())

        saved = client.put(
            "/api/settings",
            json={
                "llm": {"backend": "claude", "tasks": {"triage": {"model": "gpt-6.2-sol"}}},
                "analysis": {"web_research": False},
            },
        )
        assert saved.status_code == 200
        assert saved.json()["llm"]["tasks"]["triage"]["model"] == "gpt-6.2-sol"
        assert saved.json()["llm"]["backend"] == "opencodex"
        assert app.state.engine.llm.status()["candidates"] == ["opencodex"]
        stored = app.state.engine.store.load_settings()["llm"]
        assert {key: stored[key] for key in legacy} == legacy  # keep old values only for rollback
        assert saved.json()["llm"]["opencodex"]["port"] == 10101
        assert saved.json()["analysis"]["web_research"] is False
        assert saved.json()["analysis"]["daily_deep_limit"] == 25


def test_the_reader_can_read_and_reword_what_each_task_is_told(tmp_path):
    ours = SYSTEM["analyst"].text
    with TestClient(create_app(config(tmp_path))) as client:
        engine = client.app.state.engine
        listing = client.get("/api/prompts").json()
        assert listing["limit"] == MAX_CHARS and list(listing["prompts"]) == list(SYSTEM)
        shown = listing["prompts"]["analyst"]
        assert (shown["state"], shown["text"], shown["tasks"]) == ("builtin", ours, ["深度研判", "定期复评"])
        assert {row["task"]: row["prompt"] for row in client.get("/api/models").json()["plan"]}[
            "review"
        ] == "analyst"

        def reword(name: str, text: str) -> httpx.Response:
            return client.put(f"/api/prompts/{name}", json={"text": text})

        mine = ours.replace("senior buy-side analyst", "cautious buy-side analyst")
        saved = reword("analyst", f"\n{mine}  ").json()
        assert (saved["state"], saved["text"], saved["built_in"]) == ("rewritten", mine, ours)
        assert engine.llm.wording("analyst") == mine  # in force from the next call on
        assert engine.llm.wording("triage") == SYSTEM["triage"].text
        assert "提示词“研判”已由读者改写" in engine.store.activity(1)[0]["message"]

        assert reword("analyst", "字" * (MAX_CHARS + 1)).status_code == 400
        assert reword("analyst", "--print").status_code == 400 and reword("nobody", "x").status_code == 404
        assert engine.llm.wording("analyst") == mine  # a wording that was refused changes nothing
        # The Settings forms cannot write a prompt: an unchecked wording has no way in.
        client.put("/api/settings", json={"prompts": {"analyst": {"text": "-x", "base": "y"}}})
        assert engine.settings["prompts"]["analyst"] == {"text": mine, "base": ours}

    with TestClient(create_app(config(tmp_path))) as client:  # the wording outlives a restart
        assert client.app.state.engine.llm.wording("analyst") == mine
        added = client.put("/api/prompts/analyst", json={"text": f"{ours}\n\n我只做长线。"}).json()
        assert added["state"] == "added" and added["text"].endswith("我只做长线。")
        back = client.put("/api/prompts/analyst", json={"text": ""}).json()
        assert (back["state"], back["text"]) == ("builtin", ours)
        assert client.app.state.engine.store.load_settings()["prompts"] == {}  # ours is never stored


async def test_a_reworded_prompt_and_the_models_choices_are_told_in_the_readers_language(
    tmp_path, monkeypatch
):
    """The activity log says what became of a prompt in one whole sentence for each outcome, in the language
    in force when it is written. The Models page is given its choices named in the reader's language, under
    the keys the settings keep."""
    english = {
        "研判": "Analysis",
        "提示词“{title}”已恢复内置版本，从下一次调用起生效": "Prompt “{title}” is ours again",
        "提示词“{title}”已加上读者的补充，从下一次调用起生效": "Prompt “{title}” has your additions",
        "提示词“{title}”已由读者改写，从下一次调用起生效": "Prompt “{title}” reworded by you",
        "只在疑难时": "On hard cases only",
        "复用本机的 opencodex": "This machine's opencodex",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    ours = SYSTEM["analyst"].text
    engine = Engine(config(tmp_path))
    logged = []
    for language in ("zh", "en"):
        wording.use(language)
        for text in (
            f"{ours}\n\n我只做长线。",
            ours.replace("senior buy-side analyst", "cautious buy-side analyst"),
            "",
        ):
            engine.reword("analyst", text)
            logged.append(engine.store.activity(1)[0]["message"])
    assert logged == [
        "提示词“研判”已加上读者的补充，从下一次调用起生效",
        "提示词“研判”已由读者改写，从下一次调用起生效",
        "提示词“研判”已恢复内置版本，从下一次调用起生效",
        "Prompt “Analysis” has your additions",
        "Prompt “Analysis” reworded by you",
        "Prompt “Analysis” is ours again",
    ]

    async def proxy_status() -> dict[str, Any]:  # nothing is asked of a real opencodex
        return {"mode": "shared", "models": []}

    monkeypatch.setattr(engine.llm.opencodex, "status", proxy_status)
    engine.llm._backends = []  # no channel: no model is asked which tasks it serves
    models = await engine.models()
    assert models["modes"] == {"shared": "This machine's opencodex", "standalone": "看板自带的独立实例"}
    assert models["advisors"]["when_choices"] == {
        "hard": "On hard cases only",
        "weighty": "分量重的判断都问",
        "always": "每次都问",
    }
    await engine.stop()


async def test_a_pushed_price_moves_every_figure_that_follows_from_it(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    before, held, equity = (
        engine.research.quote("NVDA"),
        engine.research.holdings["NVDA"],
        engine.research.account["equity"],
    )
    price, now = round(before["price"] * 1.02, 2), iso(utcnow())

    moved = engine.research.tick({"NVDA": (price, now), "ZZZZ": (5.0, now)})
    assert list(moved) == ["NVDA"]  # nothing is known about ZZZZ to measure a change against
    quote = engine.research.quote("NVDA")
    assert (quote["price"], quote["as_of"]) == (price, now) and quote["prev_close"] == before["prev_close"]
    assert quote["change_pct"] == pytest.approx((price / before["prev_close"] - 1) * 100)
    # The position is worth what the pushed price says, and so is the account.
    marked = engine.research.holdings["NVDA"]
    assert marked["market_value"] == pytest.approx(price * held["shares"])
    assert marked["unrealised_pl"] == pytest.approx((price - held["cost_basis"]) * held["shares"], abs=0.01)
    assert marked["day_change_pct"] == quote["change_pct"]
    assert engine.research.account["equity"] == pytest.approx(
        equity + (price - before["price"]) * held["shares"], abs=0.01
    )
    assert engine.research.tick({"NVDA": (price, now)}) == {}  # the same price again is not news

    # An answer to a request made meanwhile is older than what was pushed: it must not take the price back.
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    assert (
        engine.research.quote("NVDA")["price"] == price and engine.research.holdings["NVDA"]["price"] == price
    )
    row = (await engine.overview())["watchlist"][0]
    assert row["price"] == price and row["cost_basis"] == held["cost_basis"] and row["short"] is False
    # Once the stream has been quiet for a while, a request's answer is the newest there is again.
    engine.research._streamed["NVDA"] -= 3600
    await engine.research.refresh_quotes(["NVDA"])
    assert engine.research.quote("NVDA")["price"] == before["price"]


async def test_the_price_stream_is_followed_only_while_its_source_is_the_source(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    provider, previous = engine.research.market, engine.research.quote("NVDA")
    price, now = round(previous["price"] + 1, 2), iso(utcnow())
    asked: list[list[str]] = []
    published: list[tuple[str, Any]] = []

    async def ticks(following: Any) -> Any:
        asked.append(list(following()))
        yield {}  # a quiet second
        yield {"NVDA": (price, now)}
        yield {"NVDA": (price, now)}  # unchanged: nothing to tell the pages
        engine.research.use(DemoMarket())  # the keys were changed while the stream was open
        yield {"NVDA": (999.0, now)}  # another account's price: never taken
        await asyncio.sleep(3600)

    provider.ticks = ticks
    engine.hub.publish = lambda kind, data=None: published.append((kind, data))
    following = asyncio.create_task(engine._price_stream())
    for _ in range(200):
        await asyncio.sleep(0.01)
        if engine.research.market is not provider:
            break
    await asyncio.sleep(0.05)
    following.cancel()
    # What is held, what is watched, and the benchmark - each once.
    assert asked == [["NVDA", "AAPL", "TSLA", "SPY"]]
    change = (price / previous["prev_close"] - 1) * 100
    assert published == [
        ("tick", {"prices": {"NVDA": [price, pytest.approx(change)]}, "as_of": {"NVDA": now}})
    ]
    assert engine.research.quote("NVDA") is None  # the new source starts with nothing of the old one's


async def test_what_happens_to_an_order_is_shown_the_moment_the_broker_says_so(engine: Engine):
    refreshed: list[int] = []
    published: list[tuple[str, Any]] = []

    async def events() -> Any:
        yield {}  # a quiet spell: nothing is asked of the broker
        yield {"event": "fill", "order": {"symbol": "NVDA", "id": "o1"}}
        await asyncio.sleep(3600)

    async def refresh() -> None:
        refreshed.append(len(published))

    engine.research.market.order_events = events
    engine.research.refresh_portfolio = refresh  # type: ignore[method-assign]
    engine.hub.publish = lambda kind, data=None: published.append((kind, data))
    listening = asyncio.create_task(engine._order_stream())
    for _ in range(200):
        await asyncio.sleep(0.01)
        if published:
            break
    listening.cancel()
    assert refreshed == [0]  # the account's new picture is fetched once, and before any page is told
    assert published[0] == ("orders", {"symbol": "NVDA", "event": "fill"}) and published[1][0] == "quotes"


def test_the_page_readers_door_opens_only_to_a_research_run(tmp_path):
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    with TestClient(create_app(config(tmp_path, password="correct horse battery"))) as client:
        pages = client.app.state.engine.pages
        assert client.post("/mcp/pages", json=hello).status_code == 401
        assert (
            client.post("/mcp/pages", json=hello, headers={"Authorization": "Bearer guess"}).status_code
            == 401
        )
        with client.portal.wrap_async_context_manager(pages.session()) as door:
            key = {"Authorization": "Bearer " + door.environment["ADVISOR_PAGES_KEY"]}
            # Claude Code holds a research run's key, not a session: the password is not asked for.
            greeted = client.post("/mcp/pages", json=hello, headers=key)
            assert greeted.status_code == 200 and greeted.json()["result"]["serverInfo"]["name"]
            listed = client.post(
                "/mcp/pages", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=key
            )
            assert [tool["name"] for tool in listed.json()["result"]["tools"]] == ["read_page"]
            noted = client.post(
                "/mcp/pages", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=key
            )
            assert noted.status_code == 202 and noted.content == b""
            assert client.post("/mcp/pages", content=b"{not json", headers=key).status_code == 400
            assert client.get("/mcp/pages", headers=key).status_code == 405  # no stream to listen on
            # And the key opens nothing else: a bearer token is turned away before any session is read.
            assert client.get("/api/prompts", headers=key).status_code == 403
        assert client.post("/mcp/pages", json=hello, headers=key).status_code == 401  # the run is over
        assert (
            pages._endpoint == "http://127.0.0.1:0/mcp/pages"
        )  # Claude Code calls this service on its own port


def test_the_reader_can_correct_the_background(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        assert (
            client.put("/api/stocks/NVDA/background", json={"brief": "x"}).status_code == 404
        )  # not watched
        client.app.state.engine.store.add_watch("NVDA", "NVIDIA CORP", None)
        assert (
            client.put("/api/stocks/NVDA/background", json={"brief": "  做 AI 芯片  "}).json()["brief"]
            == "做 AI 芯片"
        )
        notes = client.post("/api/stocks/nvda/background/notes", json={"text": "长期持有"}).json()["notes"]
        assert [(note["kind"], note["text"]) for note in notes] == [("user", "长期持有")]
        assert client.delete(f"/api/stocks/NVDA/background/notes/{notes[0]['id']}").json()["notes"] == []


def test_a_password_set_on_the_dashboard_locks_it_and_unlocks_trading(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        enable = {"trading": {"enabled": True}}
        assert client.put("/api/settings", json=enable).status_code == 400  # no password, no trading
        assert client.post("/api/password", json={"new": "short"}).status_code == 400
        assert client.post("/api/password", json={"new": "correct horse"}).status_code == 200
        assert client.get("/api/session").json()["authenticated"]  # the setter stays signed in
        assert client.put("/api/settings", json=enable).json()["trading"]["enabled"] is True

        stranger = TestClient(client.app)  # a second browser, without the cookie
        assert stranger.get("/api/overview").status_code == 401
        assert stranger.post("/api/password", json={"new": "taken over!"}).status_code == 401
        assert stranger.post("/api/login", json={"password": "correct horse"}).status_code == 200

        wrong = client.post("/api/password", json={"current": "nope", "new": "another password"})
        assert wrong.status_code == 401
        assert client.post("/api/password", json={"current": "correct horse", "new": ""}).status_code == 200
        assert client.get("/api/session").json()["auth_required"] is False
        assert client.get("/api/settings").json()["trading"]["enabled"] is False  # switched off with it

        order = {"side": "buy", "type": "market", "shares": 1}
        answer = {"confirmation": "advisor-not-a-real-one", "confirmed": True}
        unclicked = {"confirmation": "advisor-not-a-real-one"}
        assert client.post("/api/stocks/NVDA/orders", json=unclicked).status_code == 400  # not confirmed
        assert (
            client.post("/api/stocks/NVDA/orders", json=order).status_code == 422
        )  # a ticket is not an order
        assert (
            client.post("/api/stocks/NVDA/orders/confirmation", json=order).status_code == 404
        )  # not watched
        client.app.state.engine.store.add_watch("NVDA", "NVIDIA CORP", None)
        for path, body in (
            ("/orders/confirmation", order),
            ("/orders", answer),
            ("/orders/advisor-x/dismiss", None),
        ):
            refused = client.post(f"/api/stocks/NVDA{path}", json=body)
            assert refused.status_code == 403 and "演示模式" in refused.json()["detail"]


def test_the_settings_page_is_answered_in_the_readers_language(tmp_path, monkeypatch):
    """The plan settings' choices reach the page in the reader's words, under the keys the settings
    keep; what the page is refused, and the page Robinhood's sign-in comes back to, are said in the
    language in force, each one whole sentence. In Chinese everything reads as it always has. The
    English is the test's own: what is tested is which sentences are looked up."""
    english = {
        "只在固定的时间操作": "Only at set times",
        "周二": "Tue",
        "Google 新闻采集": "Google News collection",
        "{label}间隔需要填写正整数秒": "{label}: the interval must be a positive whole number of seconds",
        "密码至少需要 {count} 个字符": "A password needs at least {count} {count|character|characters}",
        "只用指标": "Indicators only",
        "这一项只能选：{offered}": "This can only be one of: {offered}",
        "没有接上 Robinhood": "Could not connect Robinhood",
        "回到看板的设置页": "Back to Settings",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    told = {}
    with TestClient(create_app(config(tmp_path))) as client:
        for language in (wording.SOURCE, "en"):
            wording.use(language)
            refused = [
                client.put("/api/settings", json={"sources": {"google_news_poll_seconds": "soon"}}),
                client.post("/api/password", json={"new": "short"}),
                client.put("/api/settings", json={"plan": {"judge_by": "coin"}}),
            ]
            assert [answer.status_code for answer in refused] == [400, 400, 400]
            page = client.get("/api/connections/robinhood/callback?code=x&state=never-begun")
            assert page.status_code == 400
            plan = client.get("/api/meta").json()["plan"]
            told[language] = (plan, [answer.json()["detail"] for answer in refused], page.text)

    plan, refused, page = told[wording.SOURCE]
    assert plan["availability"] == {"anytime": "盘中随时可以操作", "scheduled": "只在固定的时间操作"}
    assert list(plan["weekdays"]) == list(WEEKDAYS) and plan["weekdays"]["tue"] == "周二"
    assert refused == [
        "Google 新闻采集间隔需要填写正整数秒",
        "密码至少需要 8 个字符",
        "这一项只能选：能用指标就用指标，否则交给模型 / 只用指标 / 都交给模型",
    ]
    assert (
        '<html lang="zh-CN">' in page and "<h2>没有接上 Robinhood</h2>" in page and "回到看板的设置页" in page
    )

    plan, refused, page = told["en"]
    # A label the table does not have is said in Chinese, never left out.
    assert plan["availability"] == {"anytime": "盘中随时可以操作", "scheduled": "Only at set times"}
    assert list(plan["weekdays"]) == list(WEEKDAYS) and plan["weekdays"]["tue"] == "Tue"
    assert refused == [
        "Google News collection: the interval must be a positive whole number of seconds",
        "A password needs at least 8 characters",
        "This can only be one of: 能用指标就用指标，否则交给模型 / Indicators only / 都交给模型",
    ]
    assert (
        '<html lang="en">' in page
        and "<h2>Could not connect Robinhood</h2>" in page
        and "Back to Settings" in page
    )


def test_a_first_password_on_a_connected_dashboard_goes_only_to_the_accounts_owner(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        settings = client.app.state.engine.settings
        account = {
            "provider": "alpaca",
            "alpaca_key_id": "PKTEST",
            "alpaca_secret_key": "the-brokerage-secret",
        }
        settings.update({"broker": account})

        # Nobody is signed in yet, so anybody who can reach the page could be asking. Whoever gets the
        # password gets the brokerage account behind it, so it takes the account's own key to claim it.
        assert client.post("/api/password", json={"new": "taken over!"}).status_code == 403
        guess = {"new": "taken over!", "proof": "not-the-secret"}
        assert client.post("/api/password", json=guess).status_code == 403
        assert client.get("/api/session").json()["auth_required"] is False
        owner = {"new": "correct horse", "proof": "the-brokerage-secret"}
        assert client.post("/api/password", json=owner).status_code == 200
        session = client.get("/api/session").json()
        assert session.pop("build")
        assert session == {
            "auth_required": True,
            "authenticated": True,
            "password_managed_here": True,
            "language": "zh",
        }
        # From then on the password itself is the proof.
        change = {"current": "correct horse", "new": "another password"}
        assert client.post("/api/password", json=change).status_code == 200
        assert (
            client.post("/api/password", json={"current": "another password", "new": ""}).status_code == 200
        )

        # The cap on one order is a percentage, and the switch moves only for a real yes or no.
        for nonsense in (0, -5, 250, "abc", None):
            assert (
                client.put("/api/settings", json={"trading": {"max_order_pct": nonsense}}).status_code == 400
            )
        saved = client.put("/api/settings", json={"trading": {"max_order_pct": 12.5}}).json()
        assert saved["trading"]["max_order_pct"] == 12.5
        settings.update({"trading": {"enabled": "yes", "max_order_pct": float("nan")}})
        assert (settings["trading"]["enabled"], settings["trading"]["max_order_pct"]) == (False, 12.5)


class Broker(DemoMarket):
    """The simulator's prices behind a stand-in for Alpaca's trading API.

    It holds shares, takes orders (a market order fills at once), remembers them by client id, and can
    be told to go silent on the next submission - with or without the order having arrived.
    """

    name, label = "alpaca", "Alpaca"
    execution_quotes = execution_options = True  # this stand-in simulates a full production tape

    def __init__(self, account_id: str = "acct-paper-1", paper: bool = True) -> None:
        super().__init__()
        self.account_id, self.paper = account_id, paper
        self.shares: dict[str, float] = {"NVDA": 40.0}
        self.available: dict[str, float] = {}  # Alpaca's own qty_available, for the stocks it reports it on
        self.working: list[dict] = []
        self.sent: list[dict] = []
        self.known: dict[str, dict] = {}
        self.lookups: list[str] = []
        self.cancelled: list[str] = []
        self.replaced: list[tuple[str, dict]] = []
        self.failure: Exception | None = None
        self.arrives_anyway = False
        self.session = {"open": True, "next_open": None}
        self.quote_age_minutes = 0.0
        self.last_trade: float | None = None

    async def account(self) -> dict:
        return {**await super().account(), "id": self.account_id, "paper": self.paper}

    async def clock(self) -> dict:
        return self.session

    async def quotes(self, symbols: list[str]) -> dict:
        printed = iso(utcnow() - timedelta(minutes=self.quote_age_minutes))
        return {
            symbol: {**quote, "as_of": printed, "quote_at": printed}
            | (
                {"price": self.last_trade, "bid": self.last_trade, "ask": self.last_trade}
                if symbol == "NVDA" and self.last_trade is not None
                else {}
            )
            for symbol, quote in (await super().quotes(symbols)).items()
        }

    async def positions(self) -> list[dict]:
        return [
            {**row, "shares": self.shares[row["symbol"]], "available": self.available.get(row["symbol"])}
            for row in await super().positions()
            if self.shares.get(row["symbol"])
        ]

    async def submit_order(self, request: dict) -> dict:
        failure, self.failure = self.failure, None
        if failure is not None and not self.arrives_anyway:
            raise failure
        self.sent.append(request)
        order = {"id": f"order-{len(self.sent)}", "status": "accepted"}
        self.known[request["client_order_id"]] = order
        if request["type"] == "market":
            change = float(request["qty"]) * (1 if request["side"] == "buy" else -1)
            self.shares[request["symbol"]] = self.shares.get(request["symbol"], 0.0) + change
        if failure is not None:
            raise failure
        return order

    async def replace_order(self, order_id: str, change: dict) -> dict:
        failure, self.failure = self.failure, None
        if failure is not None and not self.arrives_anyway:
            raise failure
        self.replaced.append((order_id, change))
        order = {"id": f"replacement-{len(self.replaced)}", "status": "accepted"}
        self.known[change["client_order_id"]] = order
        if failure is not None:
            raise failure
        return order

    async def find_order(self, client_order_id: str) -> dict | None:
        self.lookups.append(client_order_id)
        return self.known.get(client_order_id)

    async def open_orders(self, symbol: str) -> list[dict]:
        return [order for order in self.working if not symbol or order["symbol"] == symbol]

    async def cancel_order(self, order_id: str) -> None:
        self.cancelled.append(order_id)


BUY = {"side": "buy", "type": "limit", "shares": 10, "limit_price": 100.0, "time_in_force": "gtc"}
SELL_ALL = {"side": "sell", "type": "market", "shares": 40, "time_in_force": "day"}
NO_ANSWER = SourceError("alpaca", "提交后没有收到答复")


def connect(engine: Engine, provider: Any) -> None:
    """One provider in both roles: its prices are the market's, its account the one that is traded in."""
    engine.research.use(provider)
    engine.research.attach(provider)


async def trading_desk(engine: Engine, broker: Broker) -> tuple[Desk, Gate, dict[str, Any]]:
    """A desk switched on for ``broker``'s account, and the watched stock the tests trade."""
    gate = Gate(engine.store)
    desk = Desk(engine.store, engine.settings, engine.research, lambda: gate.required)
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    connect(engine, broker)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    gate.set_password("correct horse")
    engine.settings.update({"trading": {"enabled": True}})
    return desk, gate, engine.store.watch("NVDA")


class ApprovalBroker(Broker):
    name, label = "robinhood", "Robinhood"
    clock = None  # the market source still reads the trading clock

    def __init__(self) -> None:
        super().__init__(account_id="robinhood:test")
        self.warnings: list[str] = []
        self.reviews: list[dict] = []
        self.approval_lookups: list[str] = []
        self.receipt: dict | None = None

    async def review_order(self, request: dict) -> list[str]:
        self.reviews.append(dict(request))
        return self.warnings.copy()

    async def submit_order(self, request: dict) -> dict:
        self.sent.append(dict(request))
        return {"id": "approval-1", "status": "awaiting_approval"}

    async def find_approval(self, approval_id: str) -> dict | None:
        self.approval_lookups.append(approval_id)
        return self.receipt


async def test_broker_warnings_are_shown_and_changed_warnings_require_a_new_confirmation(engine: Engine):
    broker = ApprovalBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.research.use(Broker())  # a different provider supplies the session clock
    broker.warnings = ["The quote has moved."]
    shown = await desk.prepare(watch, BUY)
    assert "The quote has moved." in shown["cautions"]
    assert not broker.sent and broker.reviews[0]["client_order_id"] == shown["confirmation"]

    broker.warnings.append("The market is volatile.")
    with pytest.raises(TradingRefused, match="The market is volatile") as refused:
        await desk.submit(watch, shown["confirmation"])
    assert refused.value.status == 409
    assert not broker.sent and engine.store.order(shown["confirmation"]) is None

    shown = await desk.prepare(watch, BUY)
    assert all(warning in shown["cautions"] for warning in broker.warnings)
    outcome = await desk.submit(watch, shown["confirmation"])
    assert outcome["status"] == "awaiting_approval" and outcome["approval_id"] == "approval-1"
    assert broker.reviews[-1] == broker.sent[0]


async def test_pending_app_approval_survives_restart_never_resends_and_uses_the_original_id(engine: Engine):
    broker = ApprovalBroker()
    desk, gate, watch = await trading_desk(engine, broker)
    engine.research.use(Broker())
    prepared = await desk.prepare(watch, BUY)
    confirmation = prepared["confirmation"]
    await desk.submit(watch, confirmation)
    with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as reopened:
        desk = Desk(reopened, engine.settings, engine.research, lambda: gate.required)
        row = reopened.order(confirmation)
        assert row["status"] == "awaiting_approval" and row["approval_id"] == "approval-1"
        assert row["broker_order_id"] is None
        assert (await desk.submit(watch, confirmation))["status"] == "awaiting_approval"
        assert len(broker.sent) == 1
        with pytest.raises(TradingRefused, match="App 审批"):
            await desk.dismiss("NVDA", confirmation)
        with pytest.raises(TradingRefused, match="待审批"):
            await desk.prepare(watch, BUY)
        assert (await desk.orders("NVDA"))["unsettled"][0]["status"] == "awaiting_approval"
        assert broker.approval_lookups == ["approval-1", "approval-1"]
        assert not broker.lookups
        broker.receipt = {"id": "order-after-approval", "status": "accepted"}
        assert (await desk.orders("NVDA"))["unsettled"] == []
        row = reopened.order(confirmation)
        assert row["status"] == "submitted" and row["broker_order_id"] == "order-after-approval"
        assert row["approval_id"] == "approval-1" and len(broker.sent) == 1


async def test_a_plan_stops_at_pending_app_approval_and_records_an_explicit_rejection(engine: Engine):
    broker = ApprovalBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.research.use(Broker())
    broker.warnings = ["Broker needs you to verify the price."]
    prepared = await desk.prepare_plan(watch, [BUY, BUY | {"limit_price": 95.0}])
    assert [caution for caution in prepared["cautions"] if "Broker needs" in caution] == [
        "第 1 笔：Broker needs you to verify the price.",
        "第 2 笔：Broker needs you to verify the price.",
    ]
    outcome = await desk.submit_plan(watch, prepared["confirmation"])
    assert [row["status"] for row in outcome["orders"]] == ["awaiting_approval", "not_sent"]
    assert len(broker.sent) == 1
    assert (await desk.submit_plan(watch, prepared["confirmation"]))["orders"][0][
        "status"
    ] == "awaiting_approval"
    broker.receipt = {"id": "approval-1", "status": "rejected", "detail": "Declined in app"}
    assert (await desk.orders("NVDA"))["unsettled"] == []
    stored = engine.store.order(broker.sent[0]["client_order_id"])
    assert stored["status"] == "rejected" and stored["detail"] == "Declined in app"
    assert stored["approval_id"] == "approval-1" and stored["broker_order_id"] is None


async def test_a_rejected_broker_receipt_never_counts_as_a_submitted_order(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)

    async def rejected(request: dict) -> dict:
        broker.sent.append(request)
        return {"id": "order-refused", "status": "rejected", "detail": "Buying power exceeded"}

    broker.submit_order = rejected  # type: ignore[method-assign]
    prepared = await desk.prepare(watch, BUY)
    with pytest.raises(TradingRefused, match="Buying power exceeded"):
        await desk.submit(watch, prepared["confirmation"])
    stored = engine.store.order(prepared["confirmation"])
    assert stored["status"] == "rejected" and stored["broker_order_id"] == "order-refused"
    with pytest.raises(TradingRefused, match="此前没有提交成功"):
        await desk.submit(watch, prepared["confirmation"])
    assert len(broker.sent) == 1


async def test_account_switch_during_broker_review_does_not_send(engine: Engine):
    broker = ApprovalBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.research.use(Broker())
    prepared = await desk.prepare(watch, BUY)
    reviewed = asyncio.Event()
    resume = asyncio.Event()

    async def pause_review(request: dict) -> list[str]:
        reviewed.set()
        await resume.wait()
        return []

    broker.review_order = pause_review  # type: ignore[method-assign]
    task = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await asyncio.wait_for(reviewed.wait(), 1)
    engine.research.attach(ApprovalBroker())
    await engine.research.refresh_portfolio()
    resume.set()
    with pytest.raises(TradingRefused, match="券商或交易账户刚刚发生变化"):
        await task
    assert not broker.sent and engine.store.order(prepared["confirmation"]) is None


async def test_a_standing_order_with_broker_warnings_does_not_send(engine: Engine):
    live, desk, watch, advisory = await a_live_plan(engine)
    broker = ApprovalBroker()
    engine.research.attach(broker)
    await engine.research.refresh_portfolio()
    assert engine.research.market is live
    engine.settings.update({"trading": {"standing": True}})
    terms = engine.planner.standing_terms("NVDA", "b1", "due")
    prepared = await desk.prepare_standing(watch, BUY, step_id="b1", branch="due", **terms)
    row = desk.authorise(watch, prepared["confirmation"])[0]
    broker.warnings = ["Market has moved."]
    fired = await desk.fire("NVDA", advisory["id"], "b1", "due")
    assert not fired["fired"] and "Market has moved." in fired["reason"]
    assert not broker.sent
    assert engine.store.standing_order(row["id"])["status"] == "failed"


async def test_standing_app_approval_stays_due_and_reconciles_its_original_request(engine: Engine):
    _, desk, watch, advisory = await a_live_plan(engine)
    broker = ApprovalBroker()
    engine.research.attach(broker)
    await engine.research.refresh_portfolio()
    engine.settings.update({"trading": {"standing": True}})
    terms = engine.planner.standing_terms("NVDA", "b1", "due")
    prepared = await desk.prepare_standing(watch, BUY, step_id="b1", branch="due", **terms)
    row = desk.authorise(watch, prepared["confirmation"])[0]
    engine.store.mark_step(advisory["id"], "NVDA", "b1", status="due")
    said, attempted, sent = await engine.planner._confirmed_in_advance(advisory, "b1", "due")
    assert attempted and not sent and "审批" in said[0]
    assert engine.store.plan_states(advisory["id"])["b1"]["status"] == "due"
    standing = engine.store.standing_order(row["id"])
    assert standing["status"] == "awaiting_approval"
    receipt = engine.store.order(standing["client_order_id"])
    assert receipt["status"] == "awaiting_approval" and receipt["approval_id"] == "approval-1"
    broker.receipt = {"id": "order-after-approval", "status": "accepted"}
    assert (await desk.orders("NVDA"))["unsettled"] == []
    assert engine.store.standing_order(row["id"])["status"] == "fired"
    assert engine.store.plan_states(advisory["id"])["b1"]["status"] == "due"
    assert len(broker.sent) == 1


async def test_what_the_account_traded_in_a_stock_is_read_once_and_then_only_added_to(engine: Engine):
    def execution(number: int, symbol: str, side: str, shares: float, price: float) -> dict:
        moment = f"2026-11-{number:02d}T15:00:00Z"
        return {
            "id": f"f{number}",
            "at": moment,
            "symbol": symbol,
            "side": side,
            "shares": shares,
            "price": price,
        }

    broker = Broker()
    book = [  # as the broker lists them: newest first
        execution(20, "NVDA", "sell", 8, 122.1),
        execution(12, "AAPL", "buy", 3, 230.0),
        execution(5, "NVDA", "buy", 40, 104.9),
    ]
    asked: list[str] = []

    async def fills(known: str = "", pages: int = 10) -> list[dict]:
        asked.append(known)
        failure, broker.failure = broker.failure, None
        if failure:
            raise failure
        return [
            row for row in book[: next((at for at, row in enumerate(book) if row["id"] == known), len(book))]
        ]

    broker.fills = fills  # type: ignore[attr-defined]
    desk, _, _ = await trading_desk(engine, broker)
    traded = (await desk.orders("NVDA"))["fills"]
    assert [(row["id"], row["side"], row["shares"]) for row in traded] == [
        ("f5", "buy", 40),
        ("f20", "sell", 8),
    ]
    assert asked == [""]  # the stock's own trades, oldest first, from one reading of the account's
    assert [row["id"] for row in (await desk.orders("AAPL"))["fills"]] == ["f12"] and asked == [""]

    book.insert(0, execution(30, "NVDA", "buy", 10, 106.4))
    assert len((await desk.orders("NVDA"))["fills"]) == 2  # nothing has said the account changed
    await engine.research.refresh_portfolio()  # as an order event, or the next refresh, would
    assert [row["id"] for row in (await desk.orders("NVDA"))["fills"]] == ["f5", "f20", "f30"]
    assert asked == ["", "f20"]  # asked only for what came after the newest one known

    await engine.research.refresh_portfolio()
    broker.failure = SourceError("alpaca", "HTTP 500", 500)
    assert len((await desk.orders("NVDA"))["fills"]) == 3  # a failed read keeps what was known
    assert "成交记录" in engine.research.errors["fills"]  # and the page says the marks may be incomplete
    assert len((await desk.orders("NVDA"))["fills"]) == 3 and "fills" not in engine.research.errors

    engine.research.attach(
        Broker(account_id="acct-other")
    )  # another account: nothing of the old one is shown
    await engine.research.refresh_portfolio()
    assert (await desk.orders("NVDA"))["fills"] == []
    engine.research.attach(DemoMarket())
    assert await engine.research.fills("NVDA") == []  # the simulator's account has no trades of the reader's


async def test_an_order_leaves_only_through_the_desk_and_only_when_everything_allows_it(engine: Engine):
    gate = Gate(engine.store)
    desk = Desk(engine.store, engine.settings, engine.research, lambda: gate.required)
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    assert "接入券商账户" in desk.state()["reason"]

    broker = Broker()
    engine.research.attach(broker)
    assert "行情数据" in desk.state()["reason"]  # an account, but only simulated prices to check an order by
    engine.research.use(broker)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    assert "访问密码" in desk.state()["reason"]
    gate.set_password("correct horse")
    assert "设置里开启" in desk.state()["reason"]
    engine.settings.update({"trading": {"enabled": True}})
    assert desk.state() == {
        "enabled": True,
        "reason": None,
        "broker": "Alpaca",
        "paper": True,
        "replaces": True,
        "max_order_pct": 25,
        "standing": False,  # confirming orders in advance is a second switch, off until asked for
        "options": False,  # and so are orders in listed options
        "options_reason": "还没有在设置里开启“从看板提交期权委托”。",
        # The night session: this stand-in has none, so nothing of it is said or sent there.
        "overnight": False,
        "night": False,
        "night_reason": "Alpaca 的账户这一版还没有接入夜盘。",
    }

    watch, ask = engine.store.watch("NVDA"), engine.research.quote("NVDA")["ask"]
    ticket = {
        **BUY,
        "limit_price": ask,
        "take_profit": round(ask * 1.1, 2),
        "stop_loss": round(ask * 0.95, 2),
    }
    prepared = await desk.prepare(watch, ticket)
    assert (prepared["paper"], prepared["account"]) == (True, "aper-1")  # the dialog names the account
    assert prepared["summary"].startswith("买入 NVDA 10 股 限价") and "撤销前有效" in prepared["summary"]
    assert broker.sent == [] and engine.store.order_history("NVDA") == []  # nothing leaves before the click

    order = await desk.submit(watch, prepared["confirmation"])
    sent = broker.sent[0]
    assert order["id"] == "order-1" and sent["client_order_id"] == prepared["confirmation"]
    assert sent["order_class"] == "bracket" and sent["qty"] == "10"
    logged = engine.store.order_history("NVDA")[0]
    assert (logged["status"], logged["broker_order_id"]) == ("submitted", "order-1")
    assert (logged["request"]["qty"], logged["paper"], logged["account_id"]) == ("10", 1, "acct-paper-1")

    with pytest.raises(TradingRefused, match="单笔上限"):
        await desk.prepare(watch, {**ticket, "shares": 100_000})
    with pytest.raises(TradingRefused, match="失效"):
        await desk.submit(watch, "advisor-never-prepared")
    late = await desk.prepare(watch, ticket)
    desk._prepared[late["confirmation"]]["expires"] = 0.0  # the reader walked away from the dialog
    for _ in range(2):  # too late, and it stays too late
        with pytest.raises(TradingRefused, match=r"过期|失效"):
            await desk.submit(watch, late["confirmation"])
    assert len(broker.sent) == 1  # none of these reached the broker

    broker.working = [{"id": "order-1", "symbol": "NVDA", "side": "buy", "status": "new"}]
    assert (await desk.orders("NVDA"))["working"][0]["id"] == "order-1"
    await desk.cancel("order-1")
    assert broker.cancelled == ["order-1"]
    gate.set_password("")
    with pytest.raises(TradingRefused, match="访问密码"):
        await desk.cancel("order-1")
    with pytest.raises(TradingRefused, match="访问密码"):
        await desk.prepare(watch, ticket)


def resting(order_id: str, side: str, kind: str, shares: float, **prices: float) -> dict[str, Any]:
    """An order working at the broker, as the desk is shown it."""
    terms = {"side": side, "type": kind, "shares": shares, "filled": 0.0, "time_in_force": "gtc"}
    prices = {"limit_price": prices.get("limit"), "stop_price": prices.get("stop")}
    return (
        {"id": order_id, "symbol": "NVDA", "status": "new", "order_class": "simple", "legs": []}
        | terms
        | prices
    )


async def test_a_working_order_gets_another_price_only_as_confirmed_and_only_once(engine: Engine):
    broker = Broker()
    desk, gate, watch = await trading_desk(engine, broker)
    bid = engine.research.quote("NVDA")["bid"]
    target, stop = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    high, low = round(bid * 1.2, 2), round(bid * 0.8, 2)
    entry = resting("33333333-3333-4333-8333-333333333333", "buy", "limit", 10, limit=low)
    entry["legs"] = [resting(stop, "sell", "stop", 10, stop=round(low * 0.9, 2)) | {"order_class": "oto"}]
    broker.working = [resting(target, "sell", "limit", 20, limit=high), entry]

    with pytest.raises(TradingRefused, match="已经不在了"):
        await desk.prepare_change(watch, "44444444-4444-4444-8444-444444444444", {"limit_price": high})
    with pytest.raises(TradingRefused, match="没有变化"):
        await desk.prepare_change(watch, target, {"limit_price": high})
    nearer = round(bid * 1.1, 2)
    prepared = await desk.prepare_change(watch, target, {"limit_price": nearer})
    assert prepared["summary"] == f"卖出 NVDA 20 股的挂单：限价从 {high:.2f} 改为 {nearer:.2f}"
    assert (prepared["paper"], prepared["account"], prepared["cautions"]) == (True, "aper-1", [])
    assert (
        broker.replaced == [] and engine.store.order_history("NVDA") == []
    )  # nothing leaves before the click

    changed = await desk.submit_change(watch, prepared["confirmation"])
    assert broker.replaced == [
        (target, {"limit_price": f"{nearer:.2f}", "client_order_id": prepared["confirmation"]})
    ]
    logged = engine.store.order_history("NVDA")[0]
    assert (changed["id"], logged["status"], logged["request"]["replaces"]) == (
        "replacement-1",
        "submitted",
        target,
    )
    assert (await desk.orders("NVDA"))["history"][0]["summary"].startswith("改价为 卖出 NVDA 20 股 限价")
    again = await desk.submit_change(
        watch, prepared["confirmation"]
    )  # a second click: answered from the record
    assert again["id"] == "replacement-1" and len(broker.replaced) == 1 and broker.sent == []

    # What the reader should know, they are told: a price that would fill at once, a stop moved further away.
    marketable = await desk.prepare_change(watch, target, {"limit_price": round(bid * 0.99, 2)})
    assert any("会立刻成交" in caution for caution in marketable["cautions"])
    lower = await desk.prepare_change(watch, stop, {"stop_price": round(low * 0.8, 2)})  # an attached exit
    assert any("亏损的幅度变大" in caution for caution in lower["cautions"])
    assert any("同组的另一笔不变" in caution for caution in lower["cautions"])

    # The order was confirmed as it stood: if it has moved on since, nothing is asked of the broker.
    broker.working[0]["filled"] = 5.0
    with pytest.raises(TradingRefused, match="确认之后变了"):
        await desk.submit_change(watch, marketable["confirmation"])
    broker.working[0]["filled"] = 0.0
    with pytest.raises(TradingRefused, match="单笔上限"):  # a buy made dearer is held to the same ceiling
        await desk.prepare_change(watch, entry["id"], {"limit_price": 100_000.0})
    assert len(broker.replaced) == 1

    # An order still queued for the open cannot be given another price (so Alpaca's paper API
    # answered on 2026-12-01): the refusal is passed on with what it means, and nothing has changed.
    queued = await desk.prepare_change(watch, target, {"limit_price": round(bid * 1.16, 2)})
    broker.failure = SourceError("alpaca", "cannot replace order in accepted status（HTTP 422）", 422)
    with pytest.raises(TradingRefused, match="排队等开盘") as refused:
        await desk.submit_change(watch, queued["confirmation"])
    assert "cannot replace order" in str(refused.value) and len(broker.replaced) == 1
    assert engine.store.order(queued["confirmation"])["status"] == "rejected"

    # No answer: its fate is unknown, and the stock takes nothing more from here until it is settled.
    silent = await desk.prepare_change(watch, target, {"limit_price": round(bid * 1.15, 2)})
    broker.failure = NO_ANSWER
    with pytest.raises(TradingRefused, match="没有收到"):
        await desk.submit_change(watch, silent["confirmation"])
    assert engine.store.order(silent["confirmation"])["status"] == "unknown" and len(broker.replaced) == 1
    with pytest.raises(TradingRefused, match="结果未知"):
        await desk.prepare_change(watch, target, {"limit_price": nearer + 1})

    gate.set_password("")
    with pytest.raises(TradingRefused, match="访问密码"):
        await desk.prepare_change(watch, target, {"limit_price": nearer})


async def test_one_confirmation_is_one_order_however_often_it_is_sent(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)

    # The response got lost and the reader clicks again: the record answers, the broker hears nothing.
    prepared = await desk.prepare(watch, BUY)
    first = await desk.submit(watch, prepared["confirmation"])
    again = await desk.submit(watch, prepared["confirmation"])
    assert (first["id"], again["id"]) == ("order-1", "order-1") and len(broker.sent) == 1

    # Two clicks at the same instant.
    prepared = await desk.prepare(watch, BUY)
    both = await asyncio.gather(*(desk.submit(watch, prepared["confirmation"]) for _ in range(2)))
    assert [order["id"] for order in both] == ["order-2", "order-2"] and len(broker.sent) == 2
    assert [row["status"] for row in engine.store.order_history("NVDA")] == ["submitted", "submitted"]

    # The second click arrives while the first is still reading the account, before any record
    # exists. It waits for that same work; it is not told the confirmation is spent, which would
    # send the reader off to confirm - and place - the order all over again.
    prepared = await desk.prepare(watch, BUY)
    reading, release = asyncio.Event(), asyncio.Event()
    read_account = broker.account

    async def slow_account() -> dict:
        reading.set()
        await release.wait()
        return await read_account()

    broker.account = slow_account  # type: ignore[method-assign]
    first = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await reading.wait()
    assert engine.store.order(prepared["confirmation"]) is None  # nothing on file yet
    second = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await asyncio.sleep(0)
    assert not second.done()
    release.set()
    assert [order["id"] for order in await asyncio.gather(first, second)] == ["order-3", "order-3"]
    assert len(broker.sent) == 3
    broker.account = read_account  # type: ignore[method-assign]


async def test_independent_confirmations_recheck_new_duplicates_inside_the_account_turn(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    first, second = [await desk.prepare(watch, BUY) for _ in range(2)]
    results = await asyncio.gather(
        *(desk.submit(watch, shown["confirmation"]) for shown in (first, second, first, second)),
        return_exceptions=True,
    )
    assert len(broker.sent) == 1 and results[0] == results[2]
    assert results[0]["id"] == "order-1" and results[0]["client_order_id"] == first["confirmation"]
    for refusal in (results[1], results[3]):
        assert isinstance(refusal, TradingRefused) and refusal.status == 409 and "重新预览" in str(refusal)
    assert engine.store.order(second["confirmation"]) is None

    # A fill can disappear from the book. The receipt counts once, even when both sources see it.
    broker.working = [broker.sent[0] | {"id": "order-1", "status": "new"}]
    seen, stale = [await desk.prepare(watch, BUY) for _ in range(2)]
    assert "有 1 笔" in seen["cautions"][0] and "其中 1 笔可能" in seen["cautions"][0]
    broker.working.clear()
    assert (await desk.submit(watch, seen["confirmation"]))["id"] == "order-2"
    for n in range(21):
        key = f"other-{n}"
        engine.store.open_order(
            {
                "symbol": watch["symbol"],
                "account_id": broker.account_id,
                "paper": True,
                "client_order_id": key,
                "request": broker.sent[0] | {"qty": "5", "client_order_id": key},
            }
        )
        engine.store.settle_order(key, "submitted", broker_order_id=f"other-order-{n}")
    with pytest.raises(TradingRefused, match="重新预览"):
        await desk.submit(watch, stale["confirmation"])
    assert len(broker.sent) == 2


async def test_duplicate_review_distinguishes_receipts_and_exit_terms(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    working = BUY | {"id": "external", "symbol": watch["symbol"], "status": "new"}
    broker.working = [working]
    shown = await desk.prepare(watch, BUY)
    broker.working = [working | {"id": "replacement"}]
    with pytest.raises(TradingRefused, match="重新预览"):
        await desk.submit(watch, shown["confirmation"])
    assert not broker.sent
    ticket = BUY | {"stop_loss": 95}
    shown = await desk.prepare(watch, ticket)
    broker.working = [
        working
        | {"id": "different-stop", "order_class": "oto", "legs": [{"type": "stop", "stop_price": 90}]},
        working | {"id": "day", "time_in_force": "day"},
        working | {"id": "outside", "extended_hours": True},
    ]
    await desk.submit(watch, shown["confirmation"])
    assert len(broker.sent) == 1
    shown = await desk.prepare(watch, BUY)
    assert "其中 0 笔可能" in shown["cautions"][0]
    broker.working = [broker.sent[0] | {"id": "order-1"}]
    await desk.submit(watch, shown["confirmation"])
    assert len(broker.sent) == 2


async def test_batch_allows_shown_twins_but_stops_at_an_unseen_order(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    twins = await desk.prepare_plan(watch, [BUY, BUY])
    assert any("第 2 笔：与同批第 1 笔相同" in note for note in twins["cautions"])
    await desk.submit_plan(watch, twins["confirmation"])
    assert len(broker.sent) == 2
    shown = await desk.prepare_plan(watch, [BUY | {"shares": 5}, BUY, BUY | {"shares": 7}])
    broker.working = [
        BUY | {"id": shown["confirmation"] + "-fake", "symbol": watch["symbol"], "status": "new"}
    ]
    result = await desk.submit_plan(watch, shown["confirmation"])
    assert [o["status"] for o in result["orders"]] == ["submitted", "refused", "not_sent"]
    assert "重新预览" in result["orders"][1]["detail"] and len(broker.sent) == 3


async def test_switching_orders_off_stops_a_confirmation_that_is_already_under_way(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    prepared = await desk.prepare(watch, BUY)
    reading, release = asyncio.Event(), asyncio.Event()
    read_positions = broker.positions

    async def slow_positions() -> list[dict]:
        reading.set()
        await release.wait()
        return await read_positions()

    broker.positions = slow_positions  # type: ignore[method-assign]
    click = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await reading.wait()
    engine.settings.update({"trading": {"enabled": False}})  # the reader pulls the switch meanwhile
    release.set()
    with pytest.raises(TradingRefused, match="设置里开启") as stopped:
        await click
    assert stopped.value.status == 403 and broker.sent == []
    assert engine.store.order(prepared["confirmation"]) is None  # never written down, never sent


async def test_an_order_is_written_down_before_it_is_sent_and_an_unanswered_one_is_never_resent(
    engine: Engine,
):
    broker = Broker()
    desk, gate, watch = await trading_desk(engine, broker)
    on_file: dict[str, Any] = {}
    accept = broker.submit_order

    async def watched(request: dict) -> dict:
        on_file.update(engine.store.order(request["client_order_id"]))
        return await accept(request)

    broker.submit_order = watched  # type: ignore[method-assign]
    prepared = await desk.prepare(watch, BUY)
    await desk.submit(watch, prepared["confirmation"])
    assert (on_file["status"], on_file["account_id"], on_file["request"]["qty"]) == (
        "pending",
        "acct-paper-1",
        "10",
    )

    # Nobody answers - and the order did arrive, though the broker cannot show it yet.
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    prepared = await desk.prepare(watch, BUY)
    lost = prepared["confirmation"]
    with pytest.raises(TradingRefused) as unknown:
        await desk.submit(watch, lost)
    arrived = broker.known.pop(lost)
    assert unknown.value.status == 504 and "不要重新提交" in str(unknown.value)
    assert engine.store.order(lost)["status"] == "unknown" and len(broker.sent) == 2

    # Not finding it proves nothing: it stays unknown, is only ever looked up, and blocks a second order.
    with pytest.raises(TradingRefused) as repeat:
        await desk.submit(watch, lost)
    with pytest.raises(TradingRefused, match="结果未知"):
        await desk.prepare(watch, BUY)
    listed = await desk.orders("NVDA")
    assert repeat.value.status == 504 and [row["client_order_id"] for row in listed["unsettled"]] == [lost]
    assert engine.store.order(lost)["status"] == "unknown" and len(broker.sent) == 2
    assert broker.lookups and set(broker.lookups) == {lost}

    # It shows up at the broker after all: the record follows, and the stock is free again.
    broker.known[lost] = arrived
    assert (await desk.orders("NVDA"))["unsettled"] == []
    settled = engine.store.order(lost)
    assert (settled["status"], settled["broker_order_id"]) == ("submitted", "order-2")
    assert (await desk.submit(watch, lost))["id"] == "order-2" and len(broker.sent) == 2
    await desk.prepare(watch, BUY)

    # The process is stopped in the middle of sending: the row written beforehand is all that is left.
    async def dying(request: dict) -> dict:
        raise asyncio.CancelledError

    broker.submit_order = dying  # type: ignore[method-assign]
    prepared = await desk.prepare(watch, BUY)
    cut_off = prepared["confirmation"]
    with pytest.raises(asyncio.CancelledError):
        await desk.submit(watch, cut_off)
    assert engine.store.order(cut_off)["status"] == "pending"

    restarted = Desk(engine.store, engine.settings, engine.research, lambda: gate.required)
    assert engine.store.order(cut_off)["status"] == "unknown"  # after a restart nothing is in flight
    assert [row["client_order_id"] for row in (await restarted.orders("NVDA"))["unsettled"]] == [cut_off]
    assert broker.lookups[-1] == cut_off and len(broker.sent) == 2  # asked about, never sent again
    with pytest.raises(TradingRefused, match="结果未知"):
        await restarted.prepare(watch, BUY)

    # Only the reader, having checked with the broker, can say it never happened.
    await restarted.dismiss("NVDA", cut_off)
    assert engine.store.order(cut_off)["status"] == "dismissed"
    with pytest.raises(TradingRefused):
        await restarted.dismiss("NVDA", cut_off)
    with pytest.raises(TradingRefused, match="没有提交成功"):
        await restarted.submit(watch, cut_off)
    broker.submit_order = accept  # type: ignore[method-assign]
    fresh = await restarted.prepare(watch, BUY)
    assert (await restarted.submit(watch, fresh["confirmation"]))["id"] == "order-3"


async def test_how_a_send_failed_decides_whether_the_order_may_exist(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)

    # The broker said no, or no connection was ever made: nothing was placed, and the stock stays free.
    for failure in (
        SourceError("alpaca", "insufficient buying power（HTTP 403）", 403),
        SourceError("alpaca", "没有连上 Alpaca，订单没有发出", undelivered=True),
    ):
        broker.failure = failure
        prepared = await desk.prepare(watch, BUY)
        with pytest.raises(TradingRefused, match="订单没有提交") as refused:
            await desk.submit(watch, prepared["confirmation"])
        assert refused.value.status == 502
        assert engine.store.order(prepared["confirmation"])["status"] == "rejected"
    assert broker.sent == [] and (await desk.orders("NVDA"))["unsettled"] == []
    # A refusal worded for professionals is explained: here, a buy placed while a stop is resting.
    broker.failure = SourceError(
        "alpaca", "potential wash trade detected. use complex orders（HTTP 403）", 403
    )
    prepared = await desk.prepare(watch, BUY)
    with pytest.raises(TradingRefused, match="防对敲规则") as explained:
        await desk.submit(watch, prepared["confirmation"])
    assert "potential wash trade" in str(explained.value) and "先撤掉止损" in str(explained.value)

    # Anything else - a gateway's 5xx, a fault of our own - and the order may be there: unknown.
    for failure in (SourceError("alpaca", "HTTP 503", 503), RuntimeError("a bug of ours")):
        broker.failure = failure
        prepared = await desk.prepare(watch, BUY)
        lost = prepared["confirmation"]
        with pytest.raises(TradingRefused, match="不要重新提交") as unknown:
            await desk.submit(watch, lost)
        assert unknown.value.status == 504 and engine.store.order(lost)["status"] == "unknown"
        with pytest.raises(TradingRefused, match="结果未知"):
            await desk.prepare(watch, BUY)
        await desk.dismiss("NVDA", lost)  # the reader checked: it never arrived

    # Looked up later, an order the broker received and turned down is recorded as just that.
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    prepared = await desk.prepare(watch, BUY)
    turned_down = prepared["confirmation"]
    with pytest.raises(TradingRefused):
        await desk.submit(watch, turned_down)
    broker.known[turned_down] = {"id": "order-1", "status": "rejected"}
    assert (await desk.orders("NVDA"))["unsettled"] == []
    settled = engine.store.order(turned_down)
    assert settled["status"] == "rejected" and "拒绝" in settled["detail"]
    shown = (await desk.orders("NVDA"))["history"][0]
    assert (shown["status"], shown["paper"]) == ("rejected", True) and shown["summary"].startswith(
        "买入 NVDA"
    )

    # Once the order is placed, trouble in noting it down is not reported as a failed order.
    broker.arrives_anyway = False

    async def broken_refresh() -> None:
        raise RuntimeError("the account could not be re-read")

    engine.research.refresh_portfolio = broken_refresh  # type: ignore[method-assign]
    prepared = await desk.prepare(watch, BUY)
    assert (await desk.submit(watch, prepared["confirmation"]))["id"] == "order-2"
    assert engine.store.order(prepared["confirmation"])["status"] == "submitted"


async def test_the_readers_word_that_an_order_never_arrived_is_checked_once_more(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    prepared = await desk.prepare(watch, BUY)
    lost = prepared["confirmation"]
    with pytest.raises(TradingRefused):
        await desk.submit(watch, lost)
    arrived = broker.known.pop(lost)

    # The broker cannot be asked: the reader's click alone settles nothing.
    find_order = broker.find_order

    async def unreachable(client_order_id: str) -> dict | None:
        raise SourceError("alpaca", "network error (ReadTimeout)")

    broker.find_order = unreachable  # type: ignore[method-assign]
    with pytest.raises(TradingRefused, match="没有标记") as blind:
        await desk.dismiss("NVDA", lost)
    assert blind.value.status == 502 and engine.store.order(lost)["status"] == "unknown"

    # The reader was mistaken - the order is there: it is recorded as placed, not waved away.
    broker.find_order, broker.known[lost] = find_order, arrived  # type: ignore[method-assign]
    with pytest.raises(TradingRefused, match="查得到这笔订单") as mistaken:
        await desk.dismiss("NVDA", lost)
    settled = engine.store.order(lost)
    assert mistaken.value.status == 409 and (settled["status"], settled["broker_order_id"]) == (
        "submitted",
        "order-1",
    )

    # A cancellation nobody answered is not called a failure: it may have taken effect.
    async def cancel_with(failure: SourceError) -> str:
        async def cancel_order(order_id: str) -> None:
            raise failure

        broker.cancel_order = cancel_order  # type: ignore[method-assign]
        with pytest.raises(TradingRefused) as outcome:
            await desk.cancel("order-1")
        return f"{outcome.value.status} {outcome.value}"

    assert "撤单没有成功" in await cancel_with(SourceError("alpaca", "order is not cancelable", 422))
    assert "撤单没有成功" in await cancel_with(SourceError("alpaca", "没有连上", undelivered=True))
    for silence in (SourceError("alpaca", "network error (ReadTimeout)"), SourceError("alpaca", "x", 504)):
        assert (await cancel_with(silence)).startswith("504 没有收到 Alpaca 的答复：撤单可能已经生效")


async def test_an_order_on_file_is_carried_through_when_the_readers_connection_drops(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    reached_broker, answer = asyncio.Event(), asyncio.Event()
    accept = broker.submit_order

    async def slow(request: dict) -> dict:
        reached_broker.set()
        await answer.wait()
        return await accept(request)

    broker.submit_order = slow  # type: ignore[method-assign]
    prepared = await desk.prepare(watch, BUY)
    click = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await reached_broker.wait()
    click.cancel()  # the browser went away while the broker was still thinking
    with pytest.raises(asyncio.CancelledError):
        await click
    assert engine.store.order(prepared["confirmation"])["status"] == "pending"

    # A second click meanwhile joins the first instead of sending again or being told "no answer".
    again = asyncio.create_task(desk.submit(watch, prepared["confirmation"]))
    await asyncio.sleep(0)
    answer.set()
    assert (await again)["id"] == "order-1" and len(broker.sent) == 1
    settled = engine.store.order(prepared["confirmation"])
    assert (settled["status"], settled["broker_order_id"]) == ("submitted", "order-1")
    assert (await desk.orders("NVDA"))["unsettled"] == []


async def test_the_confirmation_says_what_the_reader_should_know_before_real_money_moves(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    quote = engine.research.quote("NVDA")
    ask, bid = quote["ask"], quote["bid"]

    calm = await desk.prepare(watch, {**BUY, "limit_price": round(ask * 0.99, 2)})
    assert calm["cautions"] == [] and calm["notional"] == pytest.approx(round(ask * 0.99, 2) * 10)
    held_value = engine.research.holdings["NVDA"]["market_value"]
    after = (held_value + calm["notional"]) / engine.research.account["equity"] * 100
    assert calm["weight_after_pct"] == pytest.approx(after, abs=0.06)  # how concentrated this leaves them

    # Closed: the order waits for the open, and a market order takes whatever price the open brings.
    broker.session = {"open": False, "next_open": "2026-11-30T09:30:00-05:00"}
    market_sale = {**SELL_ALL, "shares": 1}
    waiting = (await desk.prepare(watch, market_sale))["cautions"]
    assert "下一次开盘（美东时间 11-30 09:30）" in waiting[0] and "差得很远" in waiting[0]
    resting = (await desk.prepare(watch, {**BUY, "limit_price": round(ask * 0.99, 2)}))["cautions"]
    assert "下一次开盘" in resting[0] and "差得很远" not in resting[0]
    with pytest.raises(TradingRefused, match="休市时不接受市价买单"):  # no price, so no cap to hold it to
        await desk.prepare(watch, {**BUY, "type": "market", "limit_price": None})
    broker.session = {"open": True, "next_open": None}

    # Exits live only as long as the order that carries them, and a stop is no promise of a price.
    guarded = {
        **BUY,
        "limit_price": ask,
        "take_profit": round(ask * 1.1, 2),
        "stop_loss": round(ask * 0.95, 2),
    }
    for_today = (await desk.prepare(watch, {**guarded, "time_in_force": "day"}))["cautions"]
    assert "今天收盘后它们会失效" in for_today[0] and "止损只在常规交易时段触发" in for_today[1]
    standing = (await desk.prepare(watch, guarded))["cautions"]
    assert len(standing) == 1 and "止损只在常规交易时段触发" in standing[0]
    breakout = {**BUY, "type": "stop", "limit_price": None, "stop_price": round(ask * 1.02, 2)}
    assert "遇到跳空" in (await desk.prepare(watch, breakout))["cautions"][0]

    # A limit far through the market is probably a slipped digit: it would fill at once.
    slipped = (await desk.prepare(watch, {**BUY, "shares": 1, "limit_price": round(ask * 1.5, 2)}))[
        "cautions"
    ]
    assert "请确认价格没有输错" in slipped[0] and "高出 50%" in slipped[0]
    dumped = {**SELL_ALL, "type": "limit", "limit_price": round(bid * 0.5, 2)}
    assert "低出 50%" in (await desk.prepare(watch, dumped))["cautions"][0]

    # A last trade that is old by now is said to be old.
    broker.quote_age_minutes = 45
    aged = (await desk.prepare(watch, {**BUY, "limit_price": round(ask * 0.99, 2)}))["cautions"]
    assert len(aged) == 1 and "45 分钟前" in aged[0]
    broker.quote_age_minutes = 0

    # No price can be read at this moment: an order checked against a price is refused, and one
    # that names its own price goes ahead with the reader told that nobody could vouch for it.
    read_quotes = broker.quotes

    async def no_quotes(symbols: list[str]) -> dict:
        raise SourceError("alpaca", "HTTP 500", 500)

    broker.quotes = no_quotes  # type: ignore[method-assign]
    assert engine.research.quote("NVDA")  # the dashboard still remembers an older price...
    with pytest.raises(TradingRefused, match="没有当前报价"):  # ...which is not what an order is held to
        await desk.prepare(watch, {**SELL_ALL, "shares": 1})
    assert "读不到当前报价" in (await desk.prepare(watch, BUY))["cautions"][0]
    broker.quotes = read_quotes  # type: ignore[method-assign]

    # The same order again, moments after the first: more likely a second click than a second thought.
    first = await desk.prepare(watch, BUY)
    await desk.submit(watch, first["confirmation"])
    assert (
        "有 1 笔方向、类型、数量和价格相同，其中 1 笔可能与本单重复"
        in (await desk.prepare(watch, BUY))["cautions"][0]
    )
    assert (await desk.prepare(watch, {**BUY, "shares": 11}))["cautions"] == []  # a different order is not
    engine.store.execute("UPDATE orders SET created_at = ?", (iso(utcnow() - timedelta(hours=1)),))
    assert (await desk.prepare(watch, BUY))["cautions"] == []  # nor is the same one an hour on
    broker.working = [
        {"id": "w1", "symbol": "NVDA", "side": "buy", "type": "limit", "status": "new", "shares": 10.0}
        | {"limit_price": 100.0, "stop_price": None}
    ]
    assert (
        "有 1 笔方向、类型、数量和价格相同，其中 1 笔可能与本单重复"
        in (await desk.prepare(watch, BUY))["cautions"][0]
    )
    broker.working = []

    # The broker's clock cannot be read: without knowing the session, nothing is checked or sent.
    async def no_clock() -> dict:
        raise SourceError("alpaca", "HTTP 500", 500)

    broker.clock = no_clock  # type: ignore[method-assign]
    with pytest.raises(TradingRefused, match="读不到账户的最新状态"):
        await desk.prepare(watch, BUY)
    assert len(broker.sent) == 1  # preparing never sends anything


async def test_a_sale_is_checked_against_what_the_broker_says_can_be_sold_right_now(engine: Engine):
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    remembered = dict(engine.research.holdings["NVDA"])  # 40 shares, as the dashboard last saw them

    prepared = await desk.prepare(watch, SELL_ALL)
    await desk.submit(watch, prepared["confirmation"])
    assert broker.shares["NVDA"] == 0 and "NVDA" not in engine.research.holdings  # refreshed after the fill

    # However stale the dashboard's own picture, a second sale would be a short - and is refused.
    engine.research.holdings["NVDA"] = remembered
    with pytest.raises(TradingRefused, match="不做空"):
        await desk.prepare(watch, SELL_ALL)

    # Sold from the broker's own app between the confirmation and the click.
    broker.shares["NVDA"] = 40.0
    prepared = await desk.prepare(watch, SELL_ALL)
    broker.shares["NVDA"] = 0.0
    with pytest.raises(TradingRefused, match="不做空"):
        await desk.submit(watch, prepared["confirmation"])
    assert len(broker.sent) == 1 and engine.store.order(prepared["confirmation"]) is None

    # Shares an open sell order already claims cannot be sold twice.
    broker.shares["NVDA"] = 40.0
    resting = {"id": "w1", "symbol": "NVDA", "side": "sell", "status": "new", "shares": 30.0, "filled": 0.0}
    broker.working = [resting]
    with pytest.raises(TradingRefused, match="30 股已被未成交的卖单占用"):
        await desk.prepare(watch, SELL_ALL)
    assert (await desk.prepare(watch, {**SELL_ALL, "shares": 10}))["sellable"] == 10
    exits = [{**resting, "shares": 20.0}, {**resting, "shares": 20.0, "status": "held"}]
    bracket = {"id": "b1", "symbol": "NVDA", "side": "buy", "status": "filled", "shares": 20.0, "legs": exits}
    assert committed_to_sell([bracket]) == 20  # the two exits of one order are alternatives
    assert committed_to_sell([{**resting, "status": "canceled"}, {**resting, "filled": 25.0}]) == 5

    # Where the broker gives its own count of what is free, that count is the one used.
    broker.available = {"NVDA": 5.0}
    assert (await desk.prepare(watch, {**SELL_ALL, "shares": 5}))["sellable"] == 5
    with pytest.raises(TradingRefused, match="不做空"):
        await desk.prepare(watch, {**SELL_ALL, "shares": 6})

    # And when the account cannot be read at all, nothing is sold on a guess.
    async def unreachable() -> list[dict]:
        raise SourceError("alpaca", "连接超时")

    broker.positions = unreachable  # type: ignore[method-assign]
    with pytest.raises(TradingRefused, match="读不到账户的最新状态") as blind:
        await desk.prepare(watch, {**SELL_ALL, "shares": 1})
    assert blind.value.status == 502 and len(broker.sent) == 1


async def test_a_confirmation_is_void_once_the_account_behind_it_changes(engine: Engine):
    paper = Broker()
    desk, _, watch = await trading_desk(engine, paper)

    # The same keys answer for another account: it should not happen, and must not matter if it does.
    prepared = await desk.prepare(watch, BUY)
    paper.account_id = "acct-someone-else"
    with pytest.raises(TradingRefused, match="在你确认之后有过变动") as changed:
        await desk.submit(watch, prepared["confirmation"])
    assert changed.value.status == 409 and paper.sent == []

    # Confirmed on the paper account, then the keys are swapped for a live one before the click.
    paper.account_id = "acct-paper-1"
    prepared = await desk.prepare(watch, BUY)
    live = Broker("acct-live-9", paper=False)
    connect(engine, live)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    assert desk.state()["paper"] is False
    with pytest.raises(TradingRefused, match="在你确认之后有过变动"):
        await desk.submit(watch, prepared["confirmation"])
    assert paper.sent == [] and live.sent == [] and engine.store.order_history("NVDA") == []


async def test_an_order_of_unknown_fate_keeps_the_stock_from_orders_under_another_account_too(engine: Engine):
    """Invariant 1: an order nobody answered blocks further orders for that stock until it is found
    or the reader dismisses it after one more lookup. Other keys do not make its fate any better
    known. It can be asked after only in the account it was sent to, so the reader is told to
    connect that account again; from the other one it is neither looked up nor dismissed."""
    first = Broker()
    desk, _, watch = await trading_desk(engine, first)
    first.failure, first.arrives_anyway = NO_ANSWER, True
    lost = (await desk.prepare(watch, BUY))["confirmation"]
    with pytest.raises(TradingRefused):
        await desk.submit(watch, lost)
    arrived = first.known.pop(lost)  # it is there, and the broker cannot show it yet

    other = Broker("acct-live-9", paper=False)
    connect(engine, other)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    with pytest.raises(
        TradingRefused, match=r"另一个账户（尾号 aper-1）.*接回那个账户，在那里把它查明"
    ) as blocked:
        await desk.prepare(watch, BUY)
    assert blocked.value.status == 409 and other.sent == [] and other.lookups == []
    with pytest.raises(TradingRefused, match="没有这样一笔等待核对的订单"):
        await desk.dismiss("NVDA", lost)  # not from here: the look that goes with it cannot be made
    assert engine.store.order(lost)["status"] == "unknown"
    assert (await desk.orders("NVDA"))["unsettled"] == []  # and it is no order of this account's

    # Back in the account it was sent to, it is found, and the stock is free again in either.
    first.known[lost] = arrived
    for account in (first, other):
        connect(engine, account)
        await engine.research.refresh_quotes(["NVDA"])
        await engine.research.refresh_portfolio()
        await desk.prepare(watch, BUY)
    assert engine.store.order(lost)["status"] == "submitted"


async def test_the_readers_word_is_not_taken_while_the_keys_answer_for_another_account(engine: Engine):
    """Invariant 1: an order of unknown fate is dismissed only after one more lookup, and a lookup
    is one in the account the order was sent to. Whose account the keys answer for is asked of the
    broker at that moment: what was last read of it may be out of date."""
    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    lost = (await desk.prepare(watch, BUY))["confirmation"]
    with pytest.raises(TradingRefused):
        await desk.submit(watch, lost)
    arrived = broker.known.pop(lost)  # where the keys answer for another account, it is not to be found

    broker.account_id = "acct-someone-else"  # it should not happen, and nothing here has read it yet
    with pytest.raises(TradingRefused, match=r"不是提交这笔订单的那个账户.*没有标记") as refused:
        await desk.dismiss("NVDA", lost)
    assert refused.value.status == 409 and engine.store.order(lost)["status"] == "unknown"

    broker.account_id, broker.known[lost] = "acct-paper-1", arrived
    with pytest.raises(TradingRefused, match="查得到这笔订单"):
        await desk.dismiss("NVDA", lost)
    assert engine.store.order(lost)["status"] == "submitted"


async def test_new_keys_switch_orders_off_and_a_refresh_in_flight_cannot_mix_two_accounts(engine: Engine):
    account_keys = {"provider": "alpaca", "alpaca_key_id": "PKNEW", "alpaca_secret_key": "a-second-secret"}
    engine.settings.update({"trading": {"enabled": True}})
    engine.apply_settings({"broker": account_keys})
    assert engine.settings["trading"]["enabled"] is False  # another account: the reader decides again
    assert "已关闭" in engine.store.activity(1)[0]["message"]
    engine.settings.update({"trading": {"enabled": True}})
    engine.apply_settings({"broker": {"alpaca_key_id": "PKNEW"}, "sources": {"news_poll_seconds": 200}})
    assert engine.settings["trading"]["enabled"] is True  # the same keys saved again change nothing
    account = engine.research.broker
    engine.apply_settings({"sources": {"alpaca_key_id": "PKDATA", "alpaca_secret_key": "a-data-secret"}})
    # The keys that read prices are not the account's: other prices, the same account, still switched on.
    assert engine.research.market.name == "alpaca" and engine.research.market is not account
    assert engine.research.broker is account and engine.settings["trading"]["enabled"] is True

    old, new = Broker("acct-paper-1"), Broker("acct-live-9", paper=False)
    answered, release = asyncio.Event(), asyncio.Event()
    read_account = old.account

    async def slow_account() -> dict:
        account = await read_account()
        answered.set()
        await release.wait()
        return account

    old.account = slow_account  # type: ignore[method-assign]
    engine.research.attach(old)
    refresh = asyncio.create_task(engine.research.refresh_portfolio())
    await answered.wait()
    engine.research.attach(new)  # the keys change while the old account is still answering
    release.set()
    await refresh
    assert engine.research.account is None and engine.research.holdings == {}  # dropped whole, not mixed
    await engine.research.refresh_portfolio()
    assert (engine.research.account["id"], engine.research.account["paper"]) == ("acct-live-9", False)


async def test_what_a_broker_cannot_do_is_said_before_the_reader_is_asked_to_confirm(engine: Engine):
    class Plain:
        """A broker that takes plain orders only: none with exits attached, no new price for a working one."""

        name, label = "moomoo", "moomoo"

        def __init__(self, account: Broker) -> None:
            self._account = account

        def __getattr__(self, name: str) -> Any:
            if name == "replace_order":
                raise AttributeError(name)  # what a broker cannot do it simply does not have
            return getattr(self._account, name)

        def unsupported(self, request: dict) -> str | None:
            return "这家券商不能随买单附带止盈止损。" if "stop_loss" in request else None

    broker = Broker()
    desk, _, watch = await trading_desk(engine, broker)
    connect(engine, Plain(broker))
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    engine.settings.update(
        {"trading": {"enabled": True}}
    )  # as the reader would, having looked at the account
    state = desk.state()
    assert (state["enabled"], state["broker"], state["replaces"]) == (True, "moomoo", False)
    assert engine.research.account["broker"] == "moomoo"

    with pytest.raises(TradingRefused, match="止盈止损"):
        await desk.prepare(watch, {**BUY, "stop_loss": 90.0})
    assert broker.sent == []
    prepared = await desk.prepare(watch, BUY)
    await desk.submit(watch, prepared["confirmation"])
    assert len(broker.sent) == 1 and "已向 moomoo 模拟盘提交订单" in engine.store.activity(1)[0]["message"]
    with pytest.raises(TradingRefused, match="不能从看板改价"):
        await desk.prepare_change(watch, "order-1", {"limit_price": 99.0})
    assert broker.replaced == []


def asking(at: str | None, what: str, question: str, yes: str, no: str, **more: Any) -> dict[str, Any]:
    """An event as the model writes a yes-or-no question: two outcomes, named 是 and 否."""
    outcomes = [
        {"key": key, "label": label, "probability": 50, "then": then, "price_low": None, "price_high": None}
        for key, label, then in (("a", "是", yes), ("b", "否", no))
    ]
    event = {"id": "", "at": at, "when": "", "what": what, "question": question, "outcomes": outcomes}
    return event | {"metric": "none", "op": "above", "value": 0, "after": []} | more


NOW: dict[str, list[str]] = {"after": [], "until": []}  # a step that is live from the start
NO_OPTIONS = {"protection": "none", "expiry": "", "sell_calls": False, "sell_puts": False}
NO_OPTIONS |= {"buy_calls": False}
NO_OPTIONS |= {"why": "正股的限价单够用。"}


def planned(price: float, checkpoints: list[dict] | None = None, mark: str = "", **more: Any) -> Any:
    """A model answer whose plan sits around ``price``: three tranches, a stop, a target.

    ``mark`` is a source mark the analyst put after the plan's summary and after each tranche's reason;
    ``more`` adds to the plan's entries and exits, for the steps that wait on an outcome, and may
    say how much of the holding the target sells (``sell_pct``, half of it unless told).
    """
    levels = [round(price * factor, 2) for factor in (0.98, 0.94, 0.90)]
    stop, target = round(price * 0.85, 2), round(price * 1.1, 2)
    return analysis(
        stance="accumulate",
        action={"holders": "继续持有", "non_holders": "分三批买入", "entry_low": levels[-1]}
        | {"entry_high": levels[0], "invalidation_price": stop},
        plan={
            "summary": f"分三批建仓，跌破止损离场{mark}",
            "change": "首版计划",
            "entries": [
                *({"price": level, "weight_pct": 33, "why": f"支撑位{mark}"} | NOW for level in levels),
                *more.get("entries", []),
            ],
            "exits": [
                {"kind": "stop", "price": stop, "sell_pct": 100, "basis": "touch", "why": "逻辑失效"} | NOW,
                {"kind": "target", "price": target, "basis": "touch", "why": "基准情景"}
                | {"sell_pct": more.get("sell_pct", 50)}
                | NOW,
                *more.get("exits", []),
            ],
            "options": more.get("options") or NO_OPTIONS,
            "events": checkpoints or [],
        },
    )


async def a_plan_for(
    engine: Engine, checkpoints: list[dict] | None = None
) -> tuple[dict, list[float], float]:
    """Watch NVDA, have it analysed into a plan, and return the advisory, the tranche prices and the stop."""
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    engine.llm.reply = planned(engine.research.quote("NVDA")["price"], checkpoints)
    advisory = await engine.analyst.analyse(
        engine.store.watch("NVDA"), trigger="manual", news_ids=[], availability=engine.planner.availability()
    )
    plan = advisory["analysis"]["plan"]
    return advisory, [entry["price"] for entry in plan["entries"]], plan["stop"]["price"]


def priced(engine: Engine, value: float) -> None:
    """The market trades NVDA at ``value`` right now."""
    if isinstance(engine.research.market, Broker):
        engine.research.market.last_trade = value
    quote = {
        **engine.research.quote("NVDA"),
        "price": value,
        "bid": value,
        "ask": value,
        "as_of": iso(utcnow()),
    }
    engine.research._quotes["NVDA"] = quote


def advisory_id(engine: Engine) -> int:
    return engine.store.latest_advisory("NVDA")["id"]


def plan_alerts(engine: Engine) -> list[dict]:
    return [alert for alert in engine.store.alerts(limit=30) if alert["level"] == "plan"]


@pytest.fixture
def session_open(monkeypatch) -> None:
    """The regular session is under way, whatever the hour the tests run at."""
    monkeypatch.setattr("advisor.planner.is_market_open", lambda: True)


async def test_the_plan_spells_out_each_tranche_and_follows_what_the_reader_does(
    engine: Engine, session_open
):
    engine.settings.update({"plan": {"availability": "anytime"}})
    advisory, levels, stop = await a_plan_for(engine)
    # The analyst plans around the reader's availability.
    assert "can watch the market and act at any time" in engine.llm.prompts[-1]
    assert advisory["analysis"]["action"]["entry_high"] == levels[0]  # the zone is the span of the tranches

    # Holding more than the planned position already, there is nothing left to buy: every tranche is 0.
    full = (await engine.stock("NVDA"))["plan"]
    assert full["budget"]["to_buy"] == 0 and {entry["shares"] for entry in full["entries"]} == {0}
    holding = engine.research.holdings.pop("NVDA")  # from here on: a reader who does not hold the stock yet
    view = await engine.stock("NVDA")
    plan, equity = view["plan"], engine.research.account["equity"]
    assert [entry["weight_pct"] for entry in plan["entries"]] == [34, 33, 33]
    assert all(entry["shares"] > 0 and entry["status"] == "waiting" for entry in plan["entries"])
    target_value = equity * advisory["analysis"]["position_cap_pct"] / 100 * advisory["conviction"] / 100
    assert plan["budget"]["target_value"] == pytest.approx(target_value, abs=0.01)
    assert plan["stop"] is None and plan["invalidation"]["price"] == stop  # nothing held, nothing to stop
    assert (full["stop"]["order"]["type"], full["stop"]["order"]["stop_price"]) == ("stop", stop)
    assert (
        plan["entries"][0]["order"]["limit_price"] == levels[0]
        and plan["versions"][0]["change"] == "首版计划"
    )
    # The drafted order is the first tranche the reader has not dealt with.
    # The plan's target sells a part, so its stop is a line of its own and does not ride on the buy.
    assert (view["ticket"]["limit_price"], view["ticket"]["stop_loss"]) == (levels[0], None)
    assert [plan["entries"][0]["how"], full["stop"]["how"], full["targets"][0]["how"]] == [
        "rest",
        "watch",
        "watch",
    ]
    engine.planner.settle("NVDA", "b1", "done")
    assert (await engine.stock("NVDA"))["ticket"]["limit_price"] == levels[1]
    with pytest.raises(ValueError):
        engine.planner.settle("NVDA", "b9", "done")

    # The price comes down to the second tranche: the reader, who can act at any time, is told at once.
    priced(engine, levels[1] - 0.01)
    await engine.planner.watch(["NVDA"])
    await engine.planner.watch(["NVDA"])  # and told once
    (told,) = plan_alerts(engine)
    assert (
        f"回落到 {levels[1]:g}" in told["title"]
        and "第 2 批" in told["body"]
        and "不要重复下单" in told["body"]
    )
    states = engine.store.plan_states(advisory["id"])
    assert (states["b1"]["status"], states["b2"]["status"]) == ("done", "due") and "b3" not in states
    assert [item["step"] for item in engine.planner.pending()] == ["b2"]

    # The digest carries the plans: what is waiting, and how far the price is from each next step.
    engine.research.holdings["NVDA"] = holding  # the broker now shows the shares bought
    await engine._send_digest("08:30")
    digest = next(alert for alert in engine.store.alerts(limit=5) if alert["level"] == "digest")["body"]
    assert "计划里等你处理的 1 步：" in digest and "· NVDA 第 2 批" in digest
    assert f"下一批买入 {levels[1]:g}（+0.0%）" in digest and f"止损 {stop:g}（" in digest
    assert "没有需要你处理的事情" not in digest

    # It falls through the stop: said at once, the plan buys nothing more, and the stock is looked at again.
    priced(engine, stop - 0.01)
    await engine.planner.watch(["NVDA"])
    newest = plan_alerts(engine)[0]
    assert f"止损位 {stop:g} 已触发" in newest["title"] and len(plan_alerts(engine)) == 2
    assert "b3" not in engine.store.plan_states(advisory["id"])  # nobody is told to buy under the stop
    assert (engine._queue["NVDA"]["trigger"], engine._queue["NVDA"]["due"] <= time.monotonic()) == (
        "plan",
        True,
    )
    assert f"止损位 {stop:g} 已触发" in engine._queue["NVDA"]["note"]

    # The next analysis is shown what became of this plan, and its own plan says what it changed.
    await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="plan", news_ids=[])
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])["previous_plan"]
    assert {step["id"]: step["status"] for step in shown["steps"]} == {
        "b1": "done",
        "b2": "due",
        "b3": "waiting",
        "s1": "due",
        "t1": "waiting",
    }


async def test_what_is_pushed_is_written_in_the_readers_language_and_quotes_what_the_model_wrote(
    engine: Engine, monkeypatch, session_open, trading_day_alerts
):
    pushed: list[Message] = []

    async def dispatch(channels: dict, message: Message, **_: Any) -> dict[str, str]:
        pushed.append(message)
        return {}

    engine.settings.update({"channels": {"email": {"enabled": True}}})
    monkeypatch.setattr("advisor.engine.dispatch", dispatch)
    engine.settings.update({"plan": {"availability": "anytime"}})
    advisory, levels, stop = await a_plan_for(engine)  # analysed while the reader's language was Chinese
    holding = engine.research.holdings.pop("NVDA")  # a reader who does not hold the stock yet
    wording.use("en")

    # The alert for an analysis: what the rules write is English; the headline, the event and the advice
    # are the model's, quoted as it wrote them, until the model writes in the reader's language too.
    await engine._alert_for_advisory(advisory, engine.store.watch("NVDA"))
    told = engine.store.alerts(limit=1)[0]
    assert told["title"] == "NVDA | Accumulate"
    lines = told["body"].split("\n")
    assert lines[0].startswith("Advice: ") and "submitted no order" in lines[0]
    assert lines[lines.index(advisory["headline"]) + 1].startswith("Event: ")
    assert f"Model confidence: {advisory['conviction']}/100" in lines
    assert not CHINESE.search(next(line for line in lines if line.startswith("Manipulation risk ")))
    assert not CHINESE.search(next(line for line in lines if line.startswith("Draft order: Limit buy ")))

    # Once the broker shows a holding, its exits appear on the plan.
    engine.research.holdings["NVDA"] = holding
    plan = (await engine.stock("NVDA"))["plan"]
    labels = [step["label"] for step in (*plan["entries"], plan["stop"], *plan["targets"])]
    assert labels[0].startswith("Tranche 1: buy 34% of the planned position at ")
    assert labels[3] == f"Stop: sell everything below {stop:g}" and not CHINESE.search(" ".join(labels))

    priced(engine, levels[1] - 0.01)  # down through two tranches: each is said as it comes
    await engine.planner.watch(["NVDA"])
    reached = plan_alerts(engine)
    assert {alert["title"] for alert in reached} == {
        f"NVDA | A price in the plan has come: down to {level:g} (price now {levels[1] - 0.01:g})"
        for level in levels[:2]
    }
    assert all(alert["body"].startswith("· Tranche ") for alert in reached)
    assert not CHINESE.search("".join(alert["title"] + alert["body"] for alert in reached))
    assert [message.title for message in pushed[-2:]] == [
        f"[Plan] {alert['title']}" for alert in reached[::-1]
    ]

    await engine._send_digest("08:30")
    assert pushed[-1].title == "[Digest] Watchlist digest 08:30"
    assert "2 steps of the plans wait for you:" in pushed[-1].body
    assert f"Next buy {levels[0]:g} (" in pushed[-1].body and f"Stop {stop:g} (" in pushed[-1].body
    assert not CHINESE.search(pushed[-1].body.replace(advisory["headline"], ""))

    # A stop: the alert, and why the stock is analysed again, as the queue shows it.
    priced(engine, stop - 0.01)
    await engine.planner.watch(["NVDA"])
    hit = plan_alerts(engine)[0]
    assert hit["title"].startswith(f"NVDA | Stop at {stop:g} hit (price now ")
    assert not CHINESE.search(hit["title"] + hit["body"])
    assert engine._queue["NVDA"]["note"].startswith(f"The plan's stop at {stop:g} was hit; price now ")

    # Why an alert stays inside the dashboard is said in the reader's language too.
    rules, now = engine.settings["alerts"], utcnow()
    assert push_decision("info", rules=rules, muted=False, moment=now, last_push=None) == (
        "Below the importance that is pushed"
    )
    assert (
        push_decision("notice", rules=rules, muted=True, moment=now, last_push=None) == "This stock is muted"
    )


async def test_the_stock_page_is_given_the_labels_it_shows_in_the_readers_language(engine: Engine):
    later = (utcnow() + timedelta(days=3)).astimezone(MARKET_TZ)
    hearing = asking(f"{later:%Y-%m-%d %H:%M}", "听证会", "监管是否认定违规？", "减仓一半", "持有过听证")
    advisory, _, _ = await a_plan_for(engine, [hearing])
    engine.planner.resolve("NVDA", "c1", "b")  # the reader says how it turned out
    wording.use("en")

    page = await engine.stock("NVDA")
    shown = page["advisory"]
    assert shown["context"]["trigger_label"] == "Requested by you"
    assert shown["analysis"]["manipulation"]["level"] in {"Low", "Medium", "Elevated", "High"}
    assert not CHINESE.search(shown["context"]["holdability"]["label"] + page["holdability"]["label"])
    factors = [factor["name"] for factor in page["holdability"]["factors"]]
    assert "Volatility and drawdown" in factors and not CHINESE.search(" ".join(factors))
    assert not CHINESE.search(page["market"]["trend"]["label"])
    assert page["plan"]["checkpoints"][0]["verdict"]["by"] == "you"
    assert page["plan"]["graph"]["events"][0]["verdict"]["by"] == "you"
    assert page["news_flow"]["reading"] == "No news about this stock was collected in the last 30 days."
    assert engine.advisory_shown(engine.store.advisory(advisory["id"])) == shown  # an earlier one, opened

    # A mark on a data section opens under the section's name and origin in the reader's language.
    label, origin = SECTIONS["market"]
    section = {"kind": "data", "section": "market", "label": label, "origin": origin}
    marked = advisory | {"context": advisory["context"] | {"sources": {"d:market": section}}}
    opened = engine.advisory_shown(marked)["context"]["sources"]["d:market"]
    assert opened["label"] == "Price and trend" and not CHINESE.search(opened["origin"])

    # What is kept stays as it was written, and so does what the analyst reads: only the page is told.
    kept = engine.store.latest_advisory("NVDA")
    assert kept["context"]["trigger_label"] == "手动发起"
    assert CHINESE.search(kept["context"]["holdability"]["label"])
    assert engine.store.plan_states(kept["id"])["c1"]["verdict"]["by"] == "你"
    snapshot = await engine.research.snapshot(engine.store.watch("NVDA"))
    assert CHINESE.search(snapshot["holdability"]["label"] + snapshot["market"]["trend"]["label"])
    assert all(CHINESE.search(factor["name"]) for factor in snapshot["holdability"]["factors"])


async def test_what_the_desk_tells_the_reader_is_in_their_language_and_it_checks_the_same(engine: Engine):
    """Why the desk will not send, what to know before confirming, what it refused and what it sent, the
    terms of an order confirmed in advance and the activity log's lines: written in the language in force
    when they are written. What the desk checks, and what it sends, does not depend on the words."""
    broker, desk, watch, _ = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    wording.use("en")

    assert desk.state()["options_reason"] == (
        "“Submit option orders from the dashboard” is not switched on in Settings yet."
    )
    broker.session = {"open": False, "next_open": "2026-11-30T09:30:00-05:00"}
    waiting = (await desk.prepare(watch, {**SELL_ALL, "shares": 1}))["cautions"]
    assert waiting[0] == (
        "The regular session is closed: this order waits for the next open (11-30 09:30 New York time) "
        "before it executes. A market order fills at the market price at the open, which may be far from "
        "the price you see now."
    )
    broker.session = {"open": True, "next_open": None}
    with pytest.raises(TradingRefused) as refused:
        await desk.prepare(watch, {**BUY, "shares": 100_000})
    assert "larger than the largest single buy (25% of account equity)" in str(refused.value)
    assert not CHINESE.search(str(refused.value)) and not broker.sent

    prepared = await desk.prepare(watch, BUY)
    await desk.submit(watch, prepared["confirmation"])
    assert len(broker.sent) == 1 and broker.sent[0]["qty"] == "10"
    sent = engine.store.activity(limit=1)[0]["message"]
    assert sent == f"Order sent to Alpaca (paper): {prepared['summary']}"

    # An order confirmed in advance: what it waits for, how soon that is noticed, and what is kept of it.
    terms = engine.planner.standing_terms("NVDA", "b1", "due")
    assert terms["condition"].startswith("the price falls to ") and terms["condition"].endswith(
        " in the regular session (touched during the session)"
    )
    assert terms["notes"][0].startswith("This market source does not push prices")
    armed = await desk.prepare_standing(watch, BUY, step_id="b1", branch="due", **terms)
    assert armed["cautions"][0] == (
        "When the condition is met, the system sends this order to Alpaca straight away, "
        "without asking you again."
    )
    row = desk.authorise(watch, armed["confirmation"])[0]
    assert engine.store.activity(limit=1)[0]["message"].startswith(
        f"New order confirmed in advance for NVDA: {terms['condition']} → "
    )
    desk.revoke("NVDA", row["id"])
    assert engine.store.standing_order(row["id"])["detail"] == "Cancelled by you"
    said = " ".join([*waiting, *armed["cautions"], terms["condition"], *terms["notes"]])
    assert not CHINESE.search(said + engine.store.activity(limit=1)[0]["message"])

    # What the analyst's discussion refuses is said in the reader's language too.
    with pytest.raises(ValueError, match="Write what you want to say first"):
        engine.discuss("NVDA", "ask", "  ", "")


@pytest.mark.parametrize("muted", [True, False])
@pytest.mark.parametrize("breaks_quiet", [True, False])
async def test_stop_alerts_follow_the_stock_page_settings_unless_an_order_was_attempted(
    engine: Engine, monkeypatch, muted, breaks_quiet
):
    advisory, _, _ = await a_plan_for(engine)
    engine.store.update_watch("NVDA", {"muted": int(muted)})
    engine.settings.update(
        {
            "alerts": {
                "quiet_enabled": True,
                "quiet_start": "23:00",
                "quiet_end": "07:00",
                "timezone": "UTC",
            },
            "plan": {"break_quiet_hours": breaks_quiet},
        }
    )
    monkeypatch.setattr("advisor.engine.utcnow", lambda: datetime(2026, 3, 3, 1, tzinfo=UTC))
    page = await engine.stock("NVDA")
    assert page["plan_quiet"] is not breaks_quiet and bool(page["watch"]["muted"]) is muted
    for level in ("plan", "urgent"):
        await engine.planner._tell("NVDA", advisory, level=level, title="stop", lines=[])
        alert = engine.store.alerts(limit=1)[0]
        assert ("held" in alert["deliveries"]) == (level == "plan" and (muted or not breaks_quiet))


async def test_a_reader_with_set_hours_gets_one_list_before_them_and_stops_at_once(
    engine: Engine, monkeypatch, session_open, trading_day_alerts
):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    zone = ZoneInfo(engine.settings["alerts"]["timezone"])
    session = (clock["now"] + timedelta(minutes=60)).astimezone(zone)
    hours = {"availability": "scheduled", "act_days": list(WEEKDAYS), "act_time": f"{session:%H:%M}"}
    engine.settings.update({"plan": {**hours, "lead_minutes": 15}})
    assert (
        f"{session:%H:%M}" in engine.planner.availability()
        and "placed ahead of time" in engine.planner.availability()
    )

    _, levels, stop = await a_plan_for(engine)
    priced(engine, levels[1] - 0.01)  # two tranches come due while the reader is away
    await engine.planner.watch(["NVDA"])
    await engine.planner.tick()
    assert plan_alerts(engine) == []  # nothing interrupts them...
    assert [item["step"] for item in engine.planner.pending()] == ["b1", "b2"]  # ...though the page shows it

    clock["now"] += timedelta(minutes=46)  # a quarter of an hour before they sit down
    await engine.planner.tick()
    await engine.planner.tick()
    (agenda,) = plan_alerts(engine)
    assert "第 1 批" in agenda["body"] and "第 2 批" in agenda["body"]

    priced(engine, stop - 0.01)  # a stop does not wait for anybody's hours
    await engine.planner.watch(["NVDA"])
    assert f"止损位 {stop:g} 已触发" in plan_alerts(engine)[0]["title"]

    # Before the open and overnight nothing is "reached": a thin print is not the session's price.
    monkeypatch.setattr("advisor.planner.is_market_open", lambda: False)
    monkeypatch.setattr(
        "advisor.util.MARKET_CLOSE", (clock["now"].astimezone(MARKET_TZ) + timedelta(hours=1)).time()
    )
    engine.store.execute("DELETE FROM plan_steps")
    await engine.planner.watch(["NVDA"])
    assert engine.store.plan_states(advisory_id(engine)) == {}


async def test_a_holiday_cannot_consume_a_scheduled_list_of_unresolved_steps(engine, monkeypatch):
    engine.settings.update(
        {
            "alerts": {"timezone": "America/New_York"},
            "plan": {"availability": "scheduled", "act_time": "10:00", "lead_minutes": 15},
        }
    )
    advisory, _, _ = await a_plan_for(engine)
    engine.store.mark_step(advisory["id"], "NVDA", "b1", status="due")
    now = datetime(2026, 12, 25, 9, 45, tzinfo=MARKET_TZ)
    monkeypatch.setattr("advisor.engine.utcnow", lambda: now)
    monkeypatch.setattr("advisor.planner.utcnow", lambda: now)
    await engine.planner._agenda(now)
    assert not engine.store.cache_get("plan:agenda")
    assert not engine.store.plan_states(advisory["id"])["b1"]["told_at"]
    now += timedelta(days=3)
    await engine.planner._agenda(now)
    await engine.planner._agenda(now)
    [agenda] = plan_alerts(engine)
    assert agenda["plan_step"] == "b1" and "held" not in agenda["deliveries"]
    assert engine.store.plan_states(advisory["id"])["b1"]["told_at"] == iso(now)


async def test_week_ahead_excludes_elapsed_waits_without_resolving_or_losing_decisions(engine, monkeypatch):
    moment = (utcnow() + timedelta(days=2)).replace(second=0, microsecond=0)
    event = asking(
        f"{moment.astimezone(MARKET_TZ):%Y-%m-%d %H:%M}", "发布会", "新品是否发布？", "继续", "等待"
    )
    advisory, _, _ = await a_plan_for(engine, [event])
    now = moment - timedelta(days=7, seconds=1)
    monkeypatch.setattr("advisor.planner.utcnow", lambda: now)
    assert not engine.planner.pending()
    now += timedelta(seconds=1)
    assert [item["due"] for item in engine.planner.pending()] == [iso(moment)]
    assert "未来一周" in "".join(engine.planner.briefing())
    now = moment
    assert not engine.planner.pending()
    now += timedelta(days=4)
    assert not (await engine.overview())["plan"]
    assert "未来一周" not in "".join(engine.planner.briefing())
    assert not engine.store.plan_states(advisory["id"])
    engine.store.mark_step(advisory["id"], "NVDA", "c1", status="due")
    assert [item["status"] for item in engine.planner.pending()] == ["due"]


async def test_at_a_key_date_the_reader_is_reminded_and_the_question_is_answered(engine: Engine, monkeypatch):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    later = due + timedelta(days=1)
    question = ("持仓是否仍然浮盈？", "持有过财报", "减仓一半")
    by_indicator = asking(f"{due:%Y-%m-%d %H:%M}", "财报发布前", *question, metric="gain_pct")
    by_judgment = asking(f"{later:%Y-%m-%d %H:%M}", "议息会议", *question)
    engine.settings.update({"plan": {"availability": "anytime", "lead_minutes": 15}})
    advisory, _, _ = await a_plan_for(engine, [by_indicator, by_judgment])
    gain = engine.research.position(engine.store.watch("NVDA"), None)["unrealised_pct"]

    await engine.planner.tick()
    assert plan_alerts(engine) == [] and engine.planner.pending()[0]["step"] == "c1"  # a week ahead, listed

    clock["now"] = due - timedelta(minutes=10)  # inside the quarter of an hour before it
    await engine.planner.tick()
    await engine.planner.tick()
    (reminder,) = plan_alerts(engine)
    assert "分钟后要做一个判断：财报发布前" in reminder["title"]
    assert "持仓是否仍然浮盈" in reminder["body"] and "如果“否”：减仓一半" in reminder["body"]
    assert "到点时系统会替你判断" in reminder["body"] and f"{gain:g}" in reminder["body"]

    clock["now"] = due + timedelta(minutes=1)  # the moment itself: its indicator answers
    await engine.planner.tick()
    conclusion = plan_alerts(engine)[0]
    answer, action = ("是", "持有过财报") if gain > 0 else ("否", "减仓一半")
    assert f"结论是“{answer}”" in conclusion["title"] and f"按计划：{action}" in conclusion["body"]
    assert "依据（指标）" in conclusion["body"] and "订单仍然要你自己确认" in conclusion["body"]
    state = engine.store.plan_states(advisory["id"])["c1"]
    assert (state["status"], state["verdict"]["by"]) == (
        "due",
        "指标",
    ) and "checkpoint" not in engine.llm.calls

    # No indicator can answer the second one: the model does, from the day's prices and news.
    engine.llm.verdict = {
        "checks": [{"key": "a", "holds": "no"}, {"key": "b", "holds": "yes"}],
        "answer": "b",
        "reasoning": "会后股价平稳，成交量正常。",
        "rethink": True,
    }
    clock["now"] = later + timedelta(minutes=1)
    await engine.planner.tick()
    conclusion = plan_alerts(engine)[0]
    assert (
        "议息会议：结论是“否”" in conclusion["title"] and "依据（模型）：会后股价平稳" in conclusion["body"]
    )
    assert (
        engine.llm.calls[-1] == "checkpoint" and '"question":"持仓是否仍然浮盈？"' in engine.llm.prompts[-1]
    )
    assert engine._queue["NVDA"]["trigger"] == "plan"  # it found the plan itself needs another look

    # Told to use indicators only, or to leave the judging to the reader, the model is not asked.
    for rules, expected in (
        ({"judge_by": "indicators"}, "系统判断不了"),
        ({"checkpoint_mode": "remind"}, "到了要判断的时候"),
    ):
        engine.store.execute("DELETE FROM plan_steps WHERE step_id = 'c2'")
        engine.settings.update({"plan": {"judge_by": "auto", "checkpoint_mode": "both", **rules}})
        asked = len(engine.llm.calls)
        await engine.planner.tick()
        assert expected in plan_alerts(engine)[0]["title"] and len(engine.llm.calls) == asked


async def test_the_reader_can_talk_the_analysis_over_and_have_it_redone(engine: Engine):
    advisory, _, stop = await a_plan_for(engine)
    engine.llm.remark = {
        "text": "你说得对：这笔钱不急用，止损可以放宽一些。",
        "changes_view": "yes",
        "reanalyse": True,
        "remember": "读者表示这笔钱三年内不会动用",
    }
    view = engine.discuss(
        "NVDA", "challenge", "这笔钱我三年不用，止损是不是太紧了？", quote=f"跌破 {stop:g} 离场"
    )
    assert [(row["role"], row["status"]) for row in view["messages"]] == [
        ("reader", "done"),
        ("analyst", "pending"),
    ]
    await asyncio.gather(*list(engine._tasks))
    reader, analyst = engine.discussion.view("NVDA")["messages"]
    assert (analyst["status"], analyst["text"]) == ("done", "你说得对：这笔钱不急用，止损可以放宽一些。")
    assert analyst["verdict"] == {
        key: engine.llm.remark[key] for key in ("changes_view", "reanalyse", "remember")
    } | {"hand_over": ""}
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert engine.llm.calls[-1] == "discussion" and shown["reader_now"] == {
        "kind": "challenge",
        "selected_passage": f"跌破 {stop:g} 离场",
        "says": "这笔钱我三年不用，止损是不是太紧了？",
    }
    told_plan = shown["your_advice"]["plan"]
    assert (told_plan["steps"][0]["id"], told_plan["steps"][0]["kind"], told_plan["events"]) == (
        "b1",
        "buy",
        [],
    )
    assert shown["conversation"] == []

    # Talking changes nothing by itself: the advice is redone only when the reader asks, the usual way.
    # What they said worth remembering is on file at once, as their own note, for the next analysis.
    assert engine.store.latest_advisory("NVDA")["id"] == advisory["id"] and "NVDA" not in engine._queue
    kept = [note["text"] for note in engine.dossier.view("NVDA")["notes"] if note["kind"] == "user"]
    assert kept == ["读者表示这笔钱三年内不会动用"]
    engine.reanalyse_after("NVDA", analyst["id"])
    job = engine._queue["NVDA"]
    assert (
        job["trigger"] == "discussion" and "止损是不是太紧了" in job["note"] and "止损可以放宽" in job["note"]
    )
    kept = [note["text"] for note in engine.dossier.view("NVDA")["notes"] if note["kind"] == "user"]
    assert kept == ["读者表示这笔钱三年内不会动用"]  # their view on file once, as their own note
    with pytest.raises(ValueError):
        engine.reanalyse_after("NVDA", reader["id"])  # only an answer can be acted on

    # A passage to explain needs no words; an earlier exchange is part of what the analyst is shown.
    engine.discuss("NVDA", "explain", "", quote="期权隐含波动", thread=view["thread"])
    await asyncio.gather(*list(engine._tasks))
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert shown["reader_now"]["says"] == "请把这段话讲明白。" and len(shown["conversation"]) == 2
    with pytest.raises(ValueError):
        engine.discuss("NVDA", "ask", "   ")

    # A model that cannot be reached ends the wait with a reason instead of a spinner.
    async def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise LLMError("模型通道不可用")

    engine.discussion._llm.answer = unreachable
    engine.discuss("NVDA", "ask", "下次财报是哪天？", thread=view["thread"])
    await asyncio.gather(*list(engine._tasks))
    assert engine.discussion.view("NVDA")["messages"][-1]["status"] == "failed"
    assert "模型通道不可用" in engine.discussion.view("NVDA")["messages"][-1]["text"]


async def test_what_the_reader_says_to_the_analyst_mid_answer_waits_its_turn_or_steers_it(engine: Engine):
    """Queued, a remark is answered after what is before it; steered, the answer in the making stops
    and the remark is answered at once, with what was queued waiting on after it. A queued remark can
    be taken back, and one still queued at a restart fails visibly."""
    await a_plan_for(engine)
    shown, release, original = [], asyncio.Event(), engine.discussion._llm.answer

    async def slow(schema: type, *, user: str, **kwargs: Any) -> Any:
        shown.append(json.loads(user.split("\n", 1)[1]))
        await release.wait()
        return await original(schema, user=user, **kwargs)

    async def until(count: int) -> None:
        for _ in range(2000):
            if len(shown) >= count:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"answer {count} never started")

    engine.discussion._llm.answer = slow
    thread = engine.discuss("NVDA", "ask", "长问题")["thread"]
    await until(1)
    queued = engine.discuss("NVDA", "ask", "排队的", thread=thread)["messages"]
    assert [row["status"] for row in queued] == ["done", "pending", "done", "queued"]
    steered = engine.discuss("NVDA", "challenge", "改问这个", thread=thread, how="steer")["messages"]
    assert [(row["text"] if row["role"] == "reader" else row["status"]) for row in steered] == [
        "长问题",
        "stopped",
        "改问这个",
        "pending",
        "排队的",
        "queued",
    ]
    await until(2)
    assert shown[1]["reader_now"]["says"] == "改问这个" and shown[1]["conversation"][-1]["who"] == "you"
    assert "stopped unfinished" in shown[1]["conversation"][-1]["said"]
    release.set()
    await until(3)  # the steer is answered, and the queued remark is taken up by itself
    assert shown[2]["reader_now"]["says"] == "排队的"
    for _ in range(2000):
        rows = engine.discussion.view("NVDA", thread)["messages"]
        if rows[-1]["status"] == "done":
            break
        await asyncio.sleep(0.005)
    assert [row["status"] for row in rows[1::2]] == ["stopped", "done", "done"]

    release.clear()
    engine.discuss("NVDA", "ask", "又一个", thread=thread)
    await until(4)
    waiting = engine.discuss("NVDA", "ask", "算了", thread=thread)["messages"][-1]
    with pytest.raises(ValueError, match="撤不回"):
        engine.discussion.withdraw("NVDA", rows[-1]["id"])  # answered already
    assert engine.discussion.withdraw("NVDA", waiting["id"])["messages"][-1]["status"] == "pending"
    engine.discuss("NVDA", "ask", "重启前排队的", thread=thread)
    engine.store.orphan_pending_discussion()  # as a restart would
    after = engine.discussion.view("NVDA", thread)["messages"]
    assert [row["status"] for row in after[-3:]] == ["failed", "done", "failed"] and "排队" in after[-1][
        "text"
    ]
    release.set()
    await asyncio.gather(*list(engine._tasks))


async def test_a_new_conversation_with_the_analyst_begins_with_nothing_of_the_others_and_loses_none(
    engine: Engine,
):
    """The rule: a stock may have several conversations with the analyst. The analyst is told what
    was said in the one it is answering in and no more; the others stay as they were, and deleting
    one deletes that one."""
    await a_plan_for(engine)

    def conversation() -> list[dict]:
        return json.loads(engine.llm.prompts[-1].split("\n", 1)[1])["conversation"]

    async def said(kind: str, text: str, thread: int = 0, quote: str = "") -> dict:
        view = engine.discuss("NVDA", kind, text, quote, thread)
        await asyncio.gather(*list(engine._tasks))
        return view

    first = await said("ask", "止损为什么定在这里？")
    await said("ask", "那第二批呢？", first["thread"])
    assert [turn["said"] for turn in conversation()] == ["止损为什么定在这里？", "这段话的意思是……"]

    # A new conversation: nothing of the first is shown to the analyst, and the first is all there.
    second = await said("explain", "", quote="期权隐含波动率处于一年高位，说明市场在为大幅波动定价")
    assert second["thread"] != first["thread"] and conversation() == []
    assert (
        len(second["messages"]) == 2 and len(engine.discussion.view("NVDA", first["thread"])["messages"]) == 4
    )
    # Each is known by the words it began with - the passage, where it began with one to explain.
    assert [(row["thread"], row["title"], row["turns"]) for row in second["threads"]] == [
        (second["thread"], "期权隐含波动率处于一年高位，说明市场在为大幅波动", 1),
        (first["thread"], "止损为什么定在这里？", 2),
    ]

    # Taken up again, the first carries on from what was said in it, and is what the page opens on.
    assert engine.discussion.view("NVDA")["thread"] == second["thread"]
    await said("ask", "接着说止损", first["thread"])
    assert len(conversation()) == 4 and all("期权" not in turn["said"] for turn in conversation())
    assert engine.discussion.view("NVDA")["thread"] == first["thread"]
    assert [row["who"] for row in engine.discussion.transcript("NVDA", second["thread"])] == [
        "reader",
        "analyst",
    ]
    assert len(engine.discussion.transcript("NVDA")) == 6  # unless told otherwise, the one last spoken in

    # An answer is acted on from its own conversation: the reader's words there, not the latest anywhere.
    engine.reanalyse_after("NVDA", second["messages"][-1]["id"])
    assert "请把这段话讲明白" in engine._queue["NVDA"]["note"]

    # Deleting one conversation leaves the other; nothing can be said in one that is gone.
    engine.store.drop_discussion_thread("NVDA", second["thread"])
    left = engine.discussion.view("NVDA")
    assert (left["thread"], len(left["messages"]), len(left["threads"])) == (first["thread"], 6, 1)
    with pytest.raises(ValueError, match="不在了"):
        engine.discuss("NVDA", "ask", "还在吗？", thread=second["thread"])


def test_what_was_said_before_there_were_several_conversations_is_the_first(tmp_path):
    """A database from before conversations were numbered keeps its discussion, as conversation 1."""
    import sqlite3

    from advisor.store import Store

    old = sqlite3.connect(tmp_path / "advisor.db")
    old.executescript(
        "CREATE TABLE discussion (id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, advisory_id INTEGER, "
        "created_at TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '', "
        "text TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'done', verdict TEXT, "
        "model TEXT NOT NULL DEFAULT '');"
        "INSERT INTO discussion (symbol, created_at, role, kind, text) VALUES "
        "('NVDA', '2026-11-30T15:00:00+00:00', 'reader', 'ask', '为什么？'), "
        "('NVDA', '2026-11-30T15:00:05+00:00', 'analyst', 'ask', '因为那里是支撑位。');"
    )
    old.commit()
    old.close()
    store = Store(tmp_path / "advisor.db")
    assert [row["text"] for row in store.discussion("NVDA", 1)] == ["为什么？", "因为那里是支撑位。"]
    assert store.latest_discussion_thread("NVDA") == 1 and store.new_discussion_thread("NVDA") == 2
    store.close()


async def test_what_the_analyst_cannot_look_up_it_offers_to_the_assistant_and_hands_over_nothing(
    engine: Engine,
):
    """The rule: a discussion may word a task for the assistant; the offer is words on the page, and
    only the reader's click puts it to the assistant."""
    await a_plan_for(engine)
    engine.llm.remark = {
        "text": "新闻库我查不了，这件事可以交给助理。",
        "changes_view": "no",
        "reanalyse": False,
        "remember": "",
        "hand_over": "  查一下新闻库里 Crypto Briefing 对 NVDA\n 发了多少利好、多少利空  ",
    }
    engine.discuss("NVDA", "ask", "Crypto Briefing 对 NVDA 发了多少利空？")
    await asyncio.gather(*list(engine._tasks))
    analyst = engine.discussion.view("NVDA")["messages"][-1]
    assert analyst["verdict"]["hand_over"] == "查一下新闻库里 Crypto Briefing 对 NVDA 发了多少利好、多少利空"
    assert engine.store.latest_assistant_thread() == 0  # nothing has been said to the assistant
    assert [(row["who"], row.get("how")) for row in engine.discussion.transcript("NVDA")] == [
        ("reader", "ask"),
        ("analyst", None),
    ]


async def a_live_plan(
    engine: Engine, holding: bool = True, checkpoints: list[dict] | None = None, **more: Any
) -> Any:
    """A plan for NVDA on a stand-in brokerage account: orders switched on, the planner wired to the desk."""
    broker = Broker()
    if not holding:
        broker.shares = {}
    desk, _, watch = await trading_desk(engine, broker)
    engine.planner.execute, engine.planner.ended = desk.fire, desk.ended  # as ``create_app`` wires them
    engine.settings.update({"plan": {"availability": "anytime"}})
    engine.llm.reply = planned(engine.research.quote("NVDA")["price"], checkpoints, **more)
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    return broker, desk, watch, advisory


async def test_flat_watch_waits_for_an_event_not_hypothetical_exit_prices(engine: Engine, session_open):
    broker = Broker()
    broker.shares = {}
    _, _, watch = await trading_desk(engine, broker)
    price = engine.research.quote("NVDA")["price"]
    point = asking(None, "投资者日", "是否披露了资金缺口？", "分批买入", "继续观望", id="e1")
    entry = {"price": round(price * 0.96, 2), "weight_pct": 100, "why": "资金明确", "after": ["e1.a"]}
    engine.llm.reply = planned(price, [point], entries=[entry | {"until": []}]).model_copy(
        update={"stance": "watch"}
    )
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert advisory["stance"] == "watch"
    stop = advisory["analysis"]["plan"]["stop"]["price"]

    # Existing plans can have a valid model verdict stored as due.
    engine.store.mark_step(advisory["id"], "NVDA", "c1", status="due", verdict={"by": "模型", "answer": "b"})
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["checkpoints"][0]["status"] == plan["graph"]["events"][0]["status"] == "done"
    assert plan["graph"]["happened"] == ["c1.b"]
    assert plan["stop"] is None and plan["targets"] == [] and plan["entries"] == []
    assert (await engine.overview())["plan"] == []
    priced(engine, stop - 1)
    await engine.planner.watch(["NVDA"])
    assert set(engine.store.plan_states(advisory["id"])) == {"c1"} and not broker.sent

    # A withdrawn or inconclusive answer cannot close the question. Its possible
    # buy branch still shows its planned protection before the reader picks it.
    engine.planner.resolve("NVDA", "c1", None)
    engine.store.mark_step(advisory["id"], "NVDA", "c1", status="due", verdict={"answer": "unclear"})
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["graph"]["happened"] == [] and plan["checkpoints"][0]["status"] == "due"
    assert [item["step"] for item in (await engine.overview())["plan"]] == ["c1"]
    preview = plan["graph"]["previews"]["c1.a"]
    assert preview["entries"] and preview["stop"]["price"] == stop

    # An exit already attached to a working order is real even before the buy fills.
    broker.working = [
        {
            "symbol": "NVDA",
            "side": "buy",
            "type": "limit",
            "limit_price": price,
            "legs": [{"side": "sell", "type": "stop", "stop_price": stop}],
        }
    ]
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["stop"] is None and not plan["targets"]
    assert (
        plan["unheld"][0]["orders"] == broker.working and broker.working[0]["legs"][0]["stop_price"] == stop
    )
    broker.working = []

    # The very same watch plan protects a holding as soon as it exists.
    broker.shares = {"NVDA": 12}
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["stop"]["order"]["shares"] == 12 and plan["targets"][0]["order"]
    await engine.planner.watch(["NVDA"])
    assert {row["step"] for row in engine.planner.pending()} == {"c1", "s1"}


def tranche_tickets(plan: dict) -> list[dict]:
    keys = ("side", "type", "shares", "limit_price", "stop_loss", "time_in_force")
    return [{key: entry["order"][key] for key in keys} for entry in plan["entries"]]


async def test_the_buy_orders_of_a_plan_are_confirmed_together_and_sent_one_by_one(engine: Engine):
    broker, desk, watch, _ = await a_live_plan(engine, holding=False)
    plan = (await engine.stock("NVDA"))["plan"]
    tickets, stop = tranche_tickets(plan), plan["invalidation"]["price"]
    worth = sum(ticket["shares"] * ticket["limit_price"] for ticket in tickets)

    prepared = await desk.prepare_plan(watch, tickets)
    assert len(prepared["orders"]) == 3 and prepared["notional"] == pytest.approx(worth, abs=0.01)
    assert all("止损" not in line and "撤销前有效" in line for line in prepared["orders"])
    assert broker.sent == [] and engine.store.order_history("NVDA") == []  # nothing leaves before the click

    confirmation = prepared["confirmation"]
    with pytest.raises(TradingRefused, match="失效"):  # it is not a single order, and cannot pass for one
        await desk.submit(watch, confirmation)
    both = await asyncio.gather(*(desk.submit_plan(watch, confirmation) for _ in range(2)))  # a double click
    assert both[0] == both[1] and [order["status"] for order in both[0]["orders"]] == ["submitted"] * 3
    assert [sent["client_order_id"] for sent in broker.sent] == [f"{confirmation}-{n}" for n in (1, 2, 3)]
    # Each is one order by itself: the stop is a line of the plan's own, since the target sells a part.
    assert all("order_class" not in sent and "stop_loss" not in sent for sent in broker.sent) and stop
    again = await desk.submit_plan(watch, confirmation)  # a retry is answered from the record
    assert [order["id"] for order in again["orders"]] == ["order-1", "order-2", "order-3"] and len(
        broker.sent
    ) == 3

    # One that does not go through ends the run: what follows it is not sent, and the answer says so.
    accept, calls = broker.submit_order, []

    async def second_refused(request: dict) -> dict:
        calls.append(request["client_order_id"])
        if len(calls) == 2:
            raise SourceError("alpaca", "insufficient buying power（HTTP 403）", 403)
        return await accept(request)

    broker.submit_order = second_refused  # type: ignore[method-assign]
    prepared = await desk.prepare_plan(watch, tickets)
    outcome = await desk.submit_plan(watch, prepared["confirmation"])
    assert [order["status"] for order in outcome["orders"]] == ["submitted", "refused", "not_sent"]
    assert "insufficient buying power" in outcome["orders"][1]["detail"] and len(calls) == 2
    broker.submit_order = accept  # type: ignore[method-assign]

    # The guard against a slip covers the whole confirmation, and only resting buys travel together.
    engine.settings.update(
        {"trading": {"max_order_pct": round(worth / engine.research.account["equity"] * 100 * 0.9, 3)}}
    )
    with pytest.raises(TradingRefused, match=r"合计.*超过了单笔上限"):
        await desk.prepare_plan(watch, tickets)
    engine.settings.update({"trading": {"max_order_pct": 25}})
    for odd in ({"type": "market", "limit_price": None, "stop_loss": None}, {"time_in_force": "day"}):
        with pytest.raises(TradingRefused, match="第 2 笔"):
            await desk.prepare_plan(watch, [tickets[0], tickets[1] | odd])
    with pytest.raises(TradingRefused, match="2 到 4 笔"):
        await desk.prepare_plan(watch, tickets[:1])


async def test_a_holders_target_and_stop_leave_as_one_order_that_claims_its_shares_once(engine: Engine):
    broker, desk, watch, _ = await a_live_plan(engine, sell_pct=100)
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    # A stop the broker can watch and one target that sells everything: both lines rest, and under
    # either of them the plan gives the same one order, for all forty shares.
    assert (stop["how"], target["how"]) == ("rest", "rest") and stop["order"] == target["order"]
    order = target["order"]
    assert (order["shares"], order["limit_price"], order["stop_loss"]) == (40, target["price"], stop["price"])
    assert order["steps"] == ["t1", "s1"]
    keys = (
        "side",
        "type",
        "shares",
        "limit_price",
        "stop_price",
        "take_profit",
        "stop_loss",
        "time_in_force",
    )
    ticket = {key: order[key] for key in keys}

    prepared = await desk.prepare(watch, ticket)
    high, low = f"{target['price']:.2f}", f"{stop['price']:.2f}"
    assert prepared["summary"] == f"卖出 NVDA 40 股 止盈 {high} 止损 {low}（成交一头，另一头撤销） 撤销前有效"
    assert (
        prepared["notional"] == pytest.approx(target["price"] * 40) and prepared["weight_after_pct"] is None
    )
    assert "同一张单的两头" in prepared["cautions"][0] and "两头都成交" in prepared["cautions"][0]
    assert any("止损只在常规交易时段触发" in caution for caution in prepared["cautions"])
    assert broker.sent == []  # nothing leaves before the click

    await desk.submit(watch, prepared["confirmation"])
    assert broker.sent == [
        {
            "symbol": "NVDA",
            "side": "sell",
            "type": "limit",
            "qty": "40",
            "time_in_force": "gtc",
            "order_class": "oco",
            "take_profit": {"limit_price": high},
            "stop_loss": {"stop_price": low},
            "client_order_id": prepared["confirmation"],
        }
    ]
    assert engine.store.order(prepared["confirmation"])["status"] == "submitted"
    # The stand-in keeps no book, so the shares are still free: the same pair again is a second click.
    assert (
        "有 1 笔方向、类型、数量和价格相同，其中 1 笔可能与本单重复"
        in (await desk.prepare(watch, ticket))["cautions"][0]
    )
    dearer = await desk.prepare(watch, ticket | {"limit_price": target["price"] + 1})
    assert not any("一模一样" in caution for caution in dearer["cautions"])  # another target, another order

    # At the broker the pair is one order - the target, with the stop as its leg. It lays claim to its
    # shares once, and while it rests nothing more of the holding can be sold from here.
    exits = [
        resting("oco-target", "sell", "limit", 40.0, limit=target["price"]) | {"order_class": "oco"},
        resting("oco-stop", "sell", "stop", 40.0, stop=stop["price"])
        | {"order_class": "oco", "status": "held"},
    ]
    broker.working = [exits[0] | {"legs": [exits[1]]}]
    assert committed_to_sell(broker.working) == 40
    with pytest.raises(TradingRefused, match="40 股已被未成交的卖单占用"):
        await desk.prepare(watch, {**SELL_ALL, "shares": 1})
    for_a_part = [exits[0] | {"shares": 15.0, "legs": [exits[1] | {"shares": 15.0}]}]
    assert committed_to_sell(for_a_part) == 15  # exits for a part of the holding leave the rest free

    # Either end is given another price, or cancelled, like any working order; the reader is told
    # that the two belong together.
    lower = round(stop["price"] - 1, 2)
    change = await desk.prepare_change(watch, "oco-stop", {"stop_price": lower})
    assert "同组的另一笔不变" in change["cautions"][0] and "下移" in change["cautions"][1]
    await desk.submit_change(watch, change["confirmation"])
    assert broker.replaced == [
        ("oco-stop", {"stop_price": f"{lower:.2f}", "client_order_id": change["confirmation"]})
    ]
    await desk.cancel("oco-target")
    assert broker.cancelled == ["oco-target"]


async def test_a_sale_left_resting_keeps_its_line_waiting_and_its_price_is_still_announced(
    engine: Engine, session_open
):
    """Leaving an order with the broker does not carry a step out. Its line stays waiting: nothing more
    needs arranging for it, and when its price comes the reader is still told - for a stop at once,
    with the fresh analysis it calls for - while the dashboard itself sells nothing."""
    broker, desk, watch, advisory = await a_live_plan(engine, sell_pct=100)
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    # Nothing stands ready for the two lines yet: the overview names both as lines that could rest.
    assert unattended(engine) == {"symbol": "NVDA", "rest": [stop["label"], target["label"]], "confirm": []}

    # The pair goes to the broker as the plan gives it, and is listed there as Alpaca lists it.
    keys = (
        "side",
        "type",
        "shares",
        "limit_price",
        "stop_price",
        "take_profit",
        "stop_loss",
        "time_in_force",
    )
    prepared = await desk.prepare(watch, {key: target["order"][key] for key in keys})
    await desk.submit(watch, prepared["confirmation"])
    held_stop = resting("oco-stop", "sell", "stop", 40.0, stop=stop["price"]) | {"status": "held"}
    pair = resting("oco-target", "sell", "limit", 40.0, limit=target["price"]) | {"legs": [held_stop]}
    broker.working = [pair | {"order_class": "oco"}]
    await engine.research.refresh_portfolio()

    # Both lines are attended to, and neither is dealt with: they wait, as their order does.
    assert engine.planner.unattended() == []
    assert engine.store.plan_states(advisory["id"]) == {}
    waiting = (await engine.stock("NVDA"))["plan"]
    assert (waiting["stop"]["status"], waiting["targets"][0]["status"]) == ("waiting", "waiting")

    # The price falls through the stop. Selling is the resting order's business; telling the reader,
    # and looking at the stock again, is still the plan's.
    priced(engine, stop["price"] - 0.01)
    await engine.planner.watch(["NVDA"])
    (told,) = plan_alerts(engine)
    assert f"止损位 {stop['price']:g} 已触发" in told["title"] and "它应该已经在执行" in told["body"]
    assert engine.store.plan_states(advisory["id"])["s1"]["status"] == "due"
    assert engine._queue["NVDA"]["trigger"] == "plan" and "已触发" in engine._queue["NVDA"]["note"]
    assert len(broker.sent) == 1  # the pair itself, and nothing sent of the dashboard's own accord


async def test_an_order_confirmed_in_advance_goes_out_when_its_step_comes_due_and_only_then(
    engine: Engine, session_open
):
    broker, desk, watch, advisory = await a_live_plan(engine)
    plan = advisory["analysis"]["plan"]
    target, stop = plan["targets"][0]["price"], plan["stop"]["price"]
    sale = {"side": "sell", "type": "limit", "sell_pct": 50, "limit_price": target, "time_in_force": "gtc"}
    terms = engine.planner.standing_terms("NVDA", "t1", "due")

    with pytest.raises(TradingRefused, match="预授权") as off:  # a second switch, off until asked for
        await desk.prepare_standing(watch, sale, step_id="t1", branch="due", **terms)
    assert off.value.status == 403
    engine.settings.update({"trading": {"standing": True}})
    for wrong in (
        {"sell_pct": 0},
        {"sell_pct": 150},
        {"type": "stop"},
        {"limit_price": None},
        {"stop_loss": stop},
    ):
        with pytest.raises(TradingRefused):
            await desk.prepare_standing(watch, sale | wrong, step_id="t1", branch="due", **terms)

    prepared = await desk.prepare_standing(watch, sale, step_id="t1", branch="due", **terms)
    assert f"价格涨到 {target:g}" in prepared["condition"] and "约 20 股" in prepared["estimate"]
    assert prepared["summary"] == f"卖出当时持仓的 50% 限价 {target:g} 撤销前有效"
    assert "不会再问你" in prepared["cautions"][0] and any(
        "晚几分钟" in note for note in prepared["cautions"]
    )
    assert not any("占着" in note for note in prepared["cautions"])
    broker.available = {
        "NVDA": 10.0
    }  # a stop resting at the broker already lays claim to thirty of the forty
    claimed = await desk.prepare_standing(watch, sale, step_id="t1", branch="due", **terms)
    assert "约 5 股" in claimed["estimate"] and any("占着" in note for note in claimed["cautions"])
    broker.available = {}
    assert engine.store.standing("NVDA") == []  # nothing is on file before the click
    (armed,) = desk.authorise(watch, prepared["confirmation"])
    assert (armed["status"], armed["step_id"], armed["branch"]) == ("armed", "t1", "due")
    with pytest.raises(TradingRefused, match="失效"):
        desk.authorise(watch, prepared["confirmation"])  # one confirmation, one standing order
    with pytest.raises(TradingRefused, match="已经有一条预授权"):
        await desk.prepare_standing(watch, sale, step_id="t1", branch="due", **terms)
    shown = (await engine.stock("NVDA"))["plan"]["targets"][0]["standing"]
    assert [(row["status"], row["summary"]) for row in shown] == [("armed", prepared["summary"])]

    # A routine budget hold never interrupts news or a confirmed price check.
    from test_model_budget import CALL

    engine.settings.update({"alerts": {"daily_model_budget_usd": 2, "pause_routine": True}})
    engine.store.add_model_call(CALL)
    assert engine.model_budget()["reached"]
    # Short of its price nothing happens; at it, the order goes out once, sized from what is held then.
    priced(engine, target - 1)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == []
    broker.shares["NVDA"] = 30.0  # the position has changed since the order was confirmed
    priced(engine, target + 0.01)
    await engine.planner.watch(["NVDA"])
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"], sent["limit_price"]) == (
        "sell",
        "limit",
        "15",
        f"{target:.2f}",
    )
    assert sent["client_order_id"].startswith("advisor-auto-")
    fired = engine.store.standing("NVDA")[0]
    assert (fired["status"], fired["client_order_id"]) == ("fired", sent["client_order_id"])
    assert engine.store.order(sent["client_order_id"])["status"] == "submitted"
    assert engine.store.plan_states(advisory["id"])["t1"]["status"] == "done"
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and "已按你的预授权向 Alpaca 提交订单：卖出 NVDA 15 股" in told["body"]


def stopwatch(monkeypatch) -> dict[str, float]:
    """The clock the planner times pushed prices by, in the test's hands."""
    clock = {"at": 1000.0}
    monkeypatch.setattr("advisor.planner.monotonic", lambda: clock["at"])
    return clock


async def pushed(engine: Engine, clock: dict[str, float], *prices: float, apart: float = 1.0) -> int:
    """NVDA trades at each of ``prices`` in turn, one batch every ``apart`` seconds, heard through the
    price stream. Returns once whatever that set off has run its course, with how often the stream
    was asked for."""
    asked, over = [], asyncio.Event()

    async def ticks(following: Any) -> Any:
        asked.append(list(following()))
        for price in prices:
            clock["at"] += apart
            if isinstance(engine.research.market, Broker):
                engine.research.market.last_trade = price
            yield {"NVDA": (price, iso(utcnow()))}
            await asyncio.sleep(0)  # as in life, a judgment has its turn before the next batch
        over.set()
        await asyncio.sleep(3600)

    engine.research.market.ticks = ticks
    following = asyncio.create_task(engine._price_stream())
    await asyncio.wait_for(over.wait(), 5)
    following.cancel()
    await asyncio.gather(following, *engine._tasks, return_exceptions=True)
    return len(asked)


async def confirmed_for(engine: Engine, desk: Desk, watch: dict, step: dict, **changed: Any) -> dict:
    """Confirm in advance the order the plan gives for one of its lines, with what the reader
    ``changed`` of it on the form; returns what they were shown. As at the door in ``api.py``, an
    order that names its margin for the hours around the session is confirmed for those hours too."""
    ticket = {key: value for key, value in (step["advance"] | changed).items() if value is not None}
    terms = {"step_id": step["id"], "branch": "due"} | engine.planner.standing_terms(
        "NVDA", step["id"], "due", "extended_pct" in ticket, event="event_day" in ticket
    )
    prepared = await desk.prepare_standing(watch, ticket, **terms)
    desk.authorise(watch, prepared["confirmation"])
    return prepared


@pytest.mark.parametrize("extreme", [False, True])
async def test_event_stop_restarts_on_recovery_and_reconnect(engine: Engine, monkeypatch, extreme):
    clock = stopwatch(monkeypatch)
    start = datetime(2026, 12, 9, 21 if extreme else 16, 40, tzinfo=UTC)

    def now():
        return start + timedelta(seconds=clock["at"] - 1000)

    for module in ("util", "planner", "trading", "store", "research"):
        monkeypatch.setattr(f"advisor.{module}.utcnow", now)
    monkeypatch.setitem(globals(), "utcnow", now)
    monkeypatch.setattr("advisor.trading.monotonic", lambda: clock["at"])
    broker, desk, watch, advisory = await a_live_plan(engine)
    broker.streaming = {"state": "live", "since": 100.0}
    broker.session["open"] = not extreme
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    with pytest.raises(TradingRefused):
        await confirmed_for(engine, desk, watch, stop, event_day="2026-12-12")
    terms = await confirmed_for(
        engine, desk, watch, stop, event_day="2026-12-09", extended_pct=1 if extreme else None
    )
    assert "60 秒" in str(terms)
    price = stop["price"]

    async def trade(second, value):
        clock["at"] = 1000 + second
        broker.last_trade = value
        prices = {"NVDA": (value, iso(now()))}
        engine.research.tick(prices)
        if held := engine.planner.pushed(prices):
            await engine.planner.watch(held, held=held)

    for second in range(0, 36, 5):
        await trade(second, price - 0.5)
    assert engine.research.observing("NVDA")
    assert broker.sent == [] and engine.store.standing("NVDA")[0]["status"] == "armed"
    await trade(35, price + 1)  # both prints in the same second must still break the run
    assert not engine.research.observing("NVDA")
    assert not engine.store.plan_states(advisory["id"]) and not broker.sent
    await trade(40, price - 0.5)
    clock["at"] += 61
    await engine.planner.watch(["NVDA"])  # a cached trade cannot complete a run
    assert not broker.sent
    below = price * (0.94 if extreme else 0.99)
    await trade(102, below)
    broker.streaming["since"] += 1  # reconnect
    for second in range(105, 108) if extreme else range(105, 165, 5):
        await trade(second, below)
    assert not broker.sent
    await trade(108 if extreme else 165, below)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and broker.sent[0]["side"] == "sell"
    assert broker.sent[0]["type"] == ("limit" if extreme else "market")
    assert engine.store.plan_states(advisory["id"])["s1"]["status"] == "done"
    assert not engine.research.observing("NVDA")


async def test_touch_stop_rechecks_both_prices_after_review(engine: Engine, session_open):
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    line = stop["price"]
    priced(engine, line - 0.5)
    for change in (
        {"quote_at": None},
        {"as_of": iso(utcnow() - timedelta(minutes=1))},
        {"ask": line * 1.1},
        {"bid": line, "ask": line - 0.1},
        {"price": line + 1},
        {"bid": line + 1, "ask": line + 2},
    ):
        reads = 0

        async def recovered(symbols, change=change):
            nonlocal reads
            rows = await Broker.quotes(broker, symbols)
            reads += 1
            if reads == 2:
                rows["NVDA"].update(change)
            return rows

        broker.quotes = recovered
        await engine.planner.watch(["NVDA"])
        assert reads == 2 and broker.sent == []
        assert engine.store.standing("NVDA")[0]["status"] == "armed"
        assert not engine.store.plan_states(advisory["id"])
    answering(broker, line - 0.5)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and engine.store.standing("NVDA")[0]["status"] == "fired"


async def test_pushed_prices_make_a_line_due_once_they_have_stayed_beyond_it_and_never_on_one_print(
    engine: Engine, session_open, monkeypatch
):
    """Invariant 16: a line judged on a touch is reached from pushed prices only when they have stayed
    beyond it for ``PUSH_HOLD_SECONDS``. Then it is judged as after a refresh - the stop first, the
    order confirmed in advance sent by the desk, once - and not at the next refresh."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    clock = stopwatch(monkeypatch)
    market, below = engine.research.quote("NVDA")["price"], stop["price"] - 0.5

    def state() -> dict:
        return engine.store.plan_states(advisory["id"])

    # One print under the stop and the next one back where the market was: nothing is sent, nothing is due.
    await pushed(engine, clock, below, market)
    assert broker.sent == [] and state() == {} and plan_alerts(engine) == []
    # What the quote did not take - nothing a stock trades at - is no print: it cannot settle a crossing.
    await pushed(engine, clock, below, 0.0, -1.0, apart=PUSH_HOLD_SECONDS)
    assert broker.sent == [] and state() == {}
    await pushed(engine, clock, market)
    # Under it again, and still there a moment later: two prints, but not yet the time it takes.
    await pushed(engine, clock, below, below - 0.2, apart=PUSH_HOLD_SECONDS / 2)
    assert broker.sent == [] and state() == {}
    # Still under it once the hold has passed: the stop is due and its order goes out, seconds after
    # the touch, sized from what is held then.
    await pushed(engine, clock, below, apart=PUSH_HOLD_SECONDS / 2)
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "40")
    assert sent["client_order_id"].startswith("advisor-auto-")
    assert state()["s1"]["status"] == "done" and engine.store.standing("NVDA")[0]["status"] == "fired"
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and f"止损位 {stop['price']:g} 已触发" in told["title"]
    assert "已按你的预授权向 Alpaca 提交订单" in told["body"]
    assert engine._queue["NVDA"]["trigger"] == "plan"  # and the stock is looked at again, as after a refresh
    # The tranches lie above the stop and were crossed with it: once the stop has spoken, nobody buys.
    assert set(state()) == {"s1"}
    # However long the price stays there, and whatever a refresh makes of it: one order, one alert.
    await pushed(engine, clock, below, below, below, below, below)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and len(engine.store.alerts(limit=10)) == 1 and set(state()) == {"s1"}


async def test_a_crossing_is_forgotten_when_the_stream_drops_or_another_session_begins(
    engine: Engine, session_open, monkeypatch
):
    """Invariant 16: a price settles a crossing only with prices heard before it in one unbroken
    hearing. After the stream has dropped and come back, or in another session, the first price heard
    beyond a line begins its crossing afresh, however long ago the last one was heard."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    clock, below = stopwatch(monkeypatch), stop["price"] - 0.5
    session = {"day": market_day() - timedelta(days=1)}
    monkeypatch.setattr("advisor.planner.market_day", lambda: session["day"])
    broker.streaming = {"state": "live", "since": 100.0}

    def state() -> dict:
        return engine.store.plan_states(advisory["id"])

    # A print under the stop late in one session, and nothing heard overnight: the first print of the
    # next session settles nothing, though the two are hours apart.
    await pushed(engine, clock, below)
    session["day"] = market_day()
    await pushed(engine, clock, below, apart=60_000.0)
    assert broker.sent == [] and state() == {}
    # The stream drops and comes back: the next print under the stop, ten minutes on, is a first one
    # again - what traded in between was never heard.
    broker.streaming = {"state": "live", "since": 700.0}
    await pushed(engine, clock, below, apart=600.0)
    assert broker.sent == [] and state() == {}
    # Heard again in the same hearing, the hold later: now the price has stayed.
    await pushed(engine, clock, below, apart=PUSH_HOLD_SECONDS)
    assert len(broker.sent) == 1 and state()["s1"]["status"] == "done"


async def test_pushed_prices_leave_a_closing_line_and_the_hours_outside_the_session_to_the_refresh(
    engine: Engine, monkeypatch
):
    """Pushed prices judge lines that wait for a touch, in the regular session. A stop that waits for
    the close, and everything outside the session, is judged at the refresh as before."""
    session = {"open": True, "now": datetime(2026, 11, 30, 17, 0, tzinfo=UTC)}  # a Monday, noon in New York
    monkeypatch.setattr("advisor.planner.is_market_open", lambda: session["open"])
    monkeypatch.setattr("advisor.planner.is_extended_hours", lambda: False)  # nor the hours around it
    monkeypatch.setattr("advisor.planner.utcnow", lambda: session["now"])
    price = (await DemoMarket().quotes(["NVDA"]))["NVDA"]["price"]
    closing = {"kind": "stop", "price": round(price * 0.87, 2), "sell_pct": 100, "basis": "close"}
    broker, desk, watch, advisory = await a_live_plan(engine, exits=[closing | {"why": "收盘确认"} | NOW])
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert (stop["price"], stop["basis"]) == (closing["price"], "close")
    shown = await confirmed_for(engine, desk, watch, stop)
    assert any("收盘后的下一次行情刷新" in note for note in shown["cautions"])
    assert not any("推送" in note for note in shown["cautions"])
    clock = stopwatch(monkeypatch)

    def state() -> dict:
        return engine.store.plan_states(advisory["id"])

    # Each line answers for its own crossing: the print that settles the first tranche's is the first
    # one under the second tranche, which therefore still waits.
    first, second = (entry["price"] - 0.01 for entry in plan["entries"][:2])
    await pushed(engine, clock, first, first, second, apart=PUSH_HOLD_SECONDS / 2)
    assert {step: row["status"] for step, row in state().items()} == {"b1": "due"}
    # Under the closing stop for far longer than the hold: the tranches above it, which wait for a
    # touch, come due; the stop does not, and what was confirmed for it stays on file.
    under = stop["price"] - 0.5
    await pushed(engine, clock, under, under, under, under, under, under)
    assert {step: row["status"] for step, row in state().items()} == {"b1": "due", "b2": "due", "b3": "due"}
    assert broker.sent == [] and engine.store.standing("NVDA")[0]["status"] == "armed"

    # Outside the regular session nothing pushed is judged or kept: a print before the bell does not
    # count towards the hold after it.
    over = target["price"] + 0.5
    session["open"] = False
    await pushed(engine, clock, over, over, over, over, over, over)
    assert "t1" not in state() and engine.planner._lines == {}
    session["open"] = True
    await pushed(engine, clock, over)
    assert "t1" not in state()
    await pushed(engine, clock, over, apart=PUSH_HOLD_SECONDS)
    assert state()["t1"]["status"] == "due" and f"涨到 {target['price']:g}" in plan_alerts(engine)[0]["title"]

    # After the close the refresh judges the closing stop, as it always did, and its order goes out.
    session |= {"open": False, "now": session["now"] + timedelta(hours=4, minutes=5)}  # five past four
    priced(engine, under)
    await engine.planner.watch(["NVDA"])
    assert state()["s1"]["status"] == "done" and [order["side"] for order in broker.sent] == ["sell"]


async def test_an_order_sent_in_advance_that_ends_unfilled_sets_its_step_back_to_waiting(
    engine: Engine, session_open
):
    """Invariant 1: an order sent in the reader's absence is followed to its end. One that ends with
    nothing filled has not carried its step out: the step is set back to waiting in the plan in force
    - also where a newer plan inherited it as done - and the reader is told at once. The order they
    confirmed is used up and is never sent again. A fill settles it without a word; a part filled
    leaves the step as it is and says how much."""
    broker, desk, watch, advisory = await a_live_plan(engine, holding=False)
    engine.settings.update({"trading": {"standing": True}})
    first = (await engine.stock("NVDA"))["plan"]["entries"][0]

    def state() -> dict:
        latest = engine.store.latest_advisory("NVDA")["id"]
        return {step: row["status"] for step, row in engine.store.plan_states(latest).items()}

    def filed(step: str) -> dict:
        return next(row for row in engine.store.standing("NVDA") if row["step_id"] == step)

    def at_the_broker(sent: dict, **said: Any) -> None:
        """The broker's answer when asked after the order sent under this id."""
        broker.known[sent["client_order_id"]] = broker.known[sent["client_order_id"]] | said

    # A tranche is bought as confirmed and fills: its step is carried out, and nobody is told twice.
    await confirmed_for(engine, desk, watch, first)
    priced(engine, first["price"] - 0.1)
    await engine.planner.watch(["NVDA"])
    (bought,) = broker.sent
    assert state() == {"b1": "done"} and filed("b1")["status"] == "fired"
    assert "看板会提醒你，并把这一步恢复为等待" in engine.store.alerts(limit=1)[0]["body"]
    told = len(engine.store.alerts(limit=30))
    await engine.planner.follow()  # still working at the broker: nothing to say
    assert filed("b1")["status"] == "fired" and broker.lookups == [bought["client_order_id"]]
    at_the_broker(bought, status="filled", shares=float(bought["qty"]), filled=float(bought["qty"]))
    await engine.planner.follow(bought["client_order_id"])  # the account's stream said so
    assert filed("b1")["status"] == "filled" and "已全部成交" in filed("b1")["detail"]
    assert state() == {"b1": "done"} and len(engine.store.alerts(limit=30)) == told

    # Forty shares are held now. The target's order goes out, and before it ends the stock is
    # analysed again: the new plan has the same target and inherits it as carried out.
    broker.shares["NVDA"] = 40.0
    await engine.research.refresh_portfolio()
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    priced(engine, target["price"] + 0.5)
    await engine.planner.watch(["NVDA"])
    sold = broker.sent[-1]
    assert (sold["side"], sold["type"], sold["qty"]) == ("sell", "limit", "20") and state()["t1"] == "done"
    priced(engine, target["price"] - 1)  # the price has come back under it, the order unfilled
    await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert engine.store.latest_advisory("NVDA")["id"] != advisory["id"] and state()["t1"] == "done"
    told = len(engine.store.alerts(limit=30))

    # The day ends and the broker cancels it with nothing filled. The step is waiting again, in the
    # plan in force; the reader hears of it at once; and nothing is sent again, now or at the next look.
    at_the_broker(sold, status="expired", shares=20.0, filled=0.0)
    await engine.planner.follow(sold["client_order_id"])
    assert state()["t1"] == "waiting" and filed("t1")["status"] == "unfilled"
    assert "到期作废，没有成交" in filed("t1")["detail"]
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "按预授权提交的订单到期作废，没有成交" in alert["title"]
    assert f"这一步已恢复为等待你处理：{target['label']}。" in alert["body"]
    assert "那条预授权已经用掉，看板不会重发" in alert["body"]
    sent_so_far = len(broker.sent)
    await engine.planner.follow(sold["client_order_id"])
    await engine.planner.follow()
    assert len(engine.store.alerts(limit=30)) == told + 1 and len(broker.sent) == sent_so_far
    # Over the line once more: the step comes due like any step nothing is confirmed for, which
    # tells the reader and sends nothing.
    priced(engine, target["price"] + 0.5)
    await engine.planner.watch(["NVDA"])
    assert state()["t1"] == "due" and len(broker.sent) == sent_so_far

    # The stop's order is cancelled after a part of it filled: the step stays as it is, and the
    # reader is told how much was sold.
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    out = broker.sent[-1]
    assert out["type"] == "market" and state()["s1"] == "done"
    at_the_broker(out, status="canceled", shares=float(out["qty"]), filled=12.0)
    await engine.planner.follow(out["client_order_id"])
    assert state()["s1"] == "done" and filed("s1")["status"] == "filled"
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "只成交了一部分" in alert["title"]
    assert f"成交了 12/{float(out['qty']):g}" in alert["body"]


async def test_an_order_sent_in_advance_that_nobody_answered_is_followed_once_it_is_found(
    engine: Engine, session_open
):
    """Invariant 1: an order sent in the reader's absence is followed to its end. One the broker
    did not answer is of unknown fate, and so is the order confirmed in advance it was sent for.
    Found at the broker after all, it is on file as sent and followed like any other: when it ends
    with nothing filled the reader hears of it. Said by the reader never to have arrived, the order
    confirmed in advance is on file as not sent. Either way it is used up."""
    broker, desk, watch, _ = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})

    def filed() -> dict:
        return engine.store.standing("NVDA")[0]

    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await confirmed_for(engine, desk, watch, target)
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    priced(engine, target["price"] + 0.5)
    await engine.planner.watch(["NVDA"])
    (sold,) = broker.sent
    lost = sold["client_order_id"]
    arrived = broker.known.pop(lost)  # it is there, and the broker cannot show it yet
    assert (filed()["status"], engine.store.order(lost)["status"]) == ("unknown", "unknown")
    await engine.planner.follow(lost)  # nothing to follow while nobody knows that it exists
    assert filed()["status"] == "unknown"

    broker.known[lost] = arrived
    assert (await desk.orders("NVDA"))["unsettled"] == []  # the reader opens the orders: found
    assert (filed()["status"], filed()["detail"]) == (
        "fired",
        "卖出 NVDA 20 股 限价 " + sold["limit_price"] + " 撤销前有效",
    )
    told = len(engine.store.alerts(limit=30))
    broker.known[lost] = arrived | {"status": "expired", "shares": 20.0, "filled": 0.0}
    await engine.planner.follow(lost)
    assert filed()["status"] == "unfilled" and len(engine.store.alerts(limit=30)) == told + 1
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "按预授权提交的订单到期作废，没有成交" in alert["title"]

    # One the reader says never arrived, after one more look that does not find it: not sent.
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    broker.failure, broker.arrives_anyway = NO_ANSWER, False
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert filed()["status"] == "unknown" and len(broker.sent) == 1
    await desk.dismiss("NVDA", filed()["client_order_id"])
    assert (filed()["status"], filed()["detail"]) == ("failed", "读者已核实券商未收到订单")
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1  # used up all the same: nothing is sent for it again


def around_the_session(monkeypatch, broker: Broker) -> Any:
    """The bell in the test's hands, on a day stocks trade from early to late: ``bell(True)`` opens
    the regular session, as the planner's clock and the broker's both have it, ``bell(False)`` closes
    it. It begins closed: the hours before the open."""

    def bell(ringing: bool) -> None:
        broker.session = {"open": ringing, "next_open": None}
        monkeypatch.setattr("advisor.planner.is_market_open", lambda: ringing)
        monkeypatch.setattr("advisor.planner.is_extended_hours", lambda: not ringing)

    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    bell(False)
    return bell


def answering(broker: Broker, value: float | None) -> None:
    """Asked for NVDA's price, the market source answers ``value``: the last trade, whatever the hour."""

    async def quotes(symbols: list[str]) -> dict:
        read = await Broker.quotes(broker, symbols)
        return {
            symbol: quote | {"price": value, "bid": value, "ask": value} for symbol, quote in read.items()
        }

    broker.quotes = quotes


async def test_an_order_confirmed_for_the_hours_around_the_session_goes_there_as_a_limit_good_till_cancelled(
    engine: Engine, monkeypatch
):
    """Invariants 1, 12 and 16: before the open and after the close a line has a moment only where
    the reader confirmed an order for it for those hours too, and only pushed prices that stayed
    beyond it bring it. The order then leaves as the one kind a broker fills there - a limit marked
    for the extended hours, good till cancelled, a touch past the price at that moment - once, and the
    reader is told what that leaves them to do."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    broker.streaming = {"state": "live", "since": 100.0}
    bell = around_the_session(monkeypatch, broker)
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    # The plan gives a target for those hours too. A stop it leaves to the session: the reader may
    # confirm it for them, and is offered that, but it is not what they get without asking.
    assert (target["early"], stop["early"]) == (EXTENDED_PAST_PCT, EXTENDED_PAST_PCT)
    assert target["advance"]["extended_pct"] == EXTENDED_PAST_PCT and "extended_pct" not in stop["advance"]
    shown = await confirmed_for(engine, desk, watch, target)
    assert f"常规交易时段或盘前盘后价格涨到 {target['price']:g}（触及）时" == shown["condition"]
    assert shown["summary"].endswith("；盘前盘后改发限价单（比当时价格低 0.3%，撤销前有效）")
    lowest = cents(target["price"] * (1 - EXTENDED_PAST_PCT / 100))
    floor = f"限价取当时的买入报价（没有报价时取最新成交价）再低 0.3%，最低 {lowest:g}。"
    assert any(floor in note for note in shown["cautions"])
    assert any("那张限价单撤销前有效：没有成交就一直挂在券商" in note for note in shown["cautions"])
    how_soon = ("按实时推送的成交价判断", "每分钟还会读一次行情")
    assert any(all(words in note for words in how_soon) for note in shown["cautions"])
    told = await confirmed_for(engine, desk, watch, stop)  # as the plan gives it: for the session alone
    assert "常规交易时段内价格跌到" in told["condition"] and "盘前盘后" not in told["summary"]
    clock = stopwatch(monkeypatch)

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    # Before the open the price falls through the stop and stays there. Nothing was confirmed for it
    # for these hours: it waits for the bell, and so do the tranches above it nobody confirmed at all.
    under = stop["price"] - 0.5
    await pushed(engine, clock, under, under, under, under, under, under)
    assert broker.sent == [] and state() == {} and plan_alerts(engine) == []
    assert {row["status"] for row in engine.store.standing("NVDA")} == {"armed"}
    # One print over the target and the next one back under it: no single trade makes a line due.
    over = target["price"] + 0.8
    await pushed(engine, clock, over, target["price"] - 1)
    assert broker.sent == [] and state() == {}
    # Over it, and still there once the hold has passed: the order goes out as a limit a touch under
    # the price as the desk reads it then, marked for the extended hours and good till cancelled.
    answering(broker, over)
    await pushed(engine, clock, over, over, apart=PUSH_HOLD_SECONDS)
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "limit", "20")  # half of the forty held
    assert (sent["time_in_force"], sent["extended_hours"]) == ("gtc", True)
    assert sent["limit_price"] == f"{cents(over * (1 - EXTENDED_PAST_PCT / 100)):.2f}"
    assert sent["client_order_id"].startswith("advisor-auto-") and "order_class" not in sent
    assert state() == {"t1": "done"}
    fired = next(row for row in engine.store.standing("NVDA") if row["step_id"] == "t1")
    assert (fired["status"], fired["client_order_id"]) == ("fired", sent["client_order_id"])
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "已按你的预授权向 Alpaca 提交订单" in alert["body"]
    assert "撤销前有效（含盘前盘后）" in alert["body"] and "没有成交就一直挂在券商" in alert["body"]
    # However long the price stays there: one order.
    await pushed(engine, clock, over, over, over, over, over)
    assert len(broker.sent) == 1

    # The bell rings. What was heard before it settles nothing in the session: the first print under
    # the stop begins its crossing, and the hold later the stop is sent as the order it always was.
    bell(True)
    answering(broker, under)
    await pushed(engine, clock, under)
    assert len(broker.sent) == 1 and "s1" not in state()
    await pushed(engine, clock, under, apart=PUSH_HOLD_SECONDS)
    assert [(order["type"], order.get("extended_hours")) for order in broker.sent[1:]] == [("market", None)]
    assert state()["s1"] == "done"


async def test_a_buy_sent_outside_the_session_carries_no_stop_and_nothing_is_bought_under_the_stop(
    engine: Engine, monkeypatch
):
    """A buy confirmed for the hours around the session is sent there a touch above the price then
    and never above the price confirmed by more than that; the stop it would have carried cannot go
    with an order of that kind, and the reader is told so before and after. Under the stop the plan
    buys nothing, there as in the session, whoever the stop was or was not confirmed for."""
    broker, desk, watch, advisory = await a_live_plan(engine, holding=False, sell_pct=100)
    engine.settings.update({"trading": {"standing": True}})
    broker.streaming = {"state": "live", "since": 100.0}
    bell = around_the_session(monkeypatch, broker)
    plan = (await engine.stock("NVDA"))["plan"]
    first, second, third = plan["entries"]
    stop = plan["invalidation"]["price"]
    # One stop and one target that sells everything: the buy carries the stop, as a bracket would.
    assert first["advance"]["stop_loss"] == stop and first["advance"]["extended_pct"] == EXTENDED_PAST_PCT
    shown = await confirmed_for(engine, desk, watch, first, extended_pct=0.5)  # the margin is theirs to set
    highest = cents(first["price"] * 1.005)
    ceiling = f"限价取当时的卖出报价（没有报价时取最新成交价）再高 0.5%，最高 {highest:g}。"
    assert any(ceiling in note for note in shown["cautions"])
    assert any(f"不会随单挂出止损 {stop:g}" in note for note in shown["cautions"])
    await confirmed_for(engine, desk, watch, second, extended_pct=None)  # this one for the session alone
    await confirmed_for(engine, desk, watch, third)
    clock = stopwatch(monkeypatch)

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    # After the close the price slips under the first tranche and stays. By the time the desk asks, the
    # market is back over the price confirmed: the limit is counted from that price, not from the market.
    bell(False)
    dipped = first["price"] - 0.2
    answering(broker, first["price"] + 0.6)
    await pushed(engine, clock, dipped, dipped, apart=PUSH_HOLD_SECONDS)
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("buy", "limit", str(first["shares"]))
    assert (sent["time_in_force"], sent["extended_hours"], sent["limit_price"]) == (
        "gtc",
        True,
        f"{highest:.2f}",
    )
    assert "order_class" not in sent and "stop_loss" not in sent  # the stop could not go with it
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and f"你确认的止损 {stop:g} 没有随单挂出" in alert["body"]
    assert state() == {"b1": "done"}

    # Under the second tranche for as long as you like: it was confirmed for the session, and waits.
    lower = second["price"] - 0.2
    answering(broker, lower)
    await pushed(engine, clock, lower, lower, lower, lower, lower, lower)
    assert len(broker.sent) == 1 and state() == {"b1": "done"}
    # Under the stop, which lies under the third tranche too. That tranche was confirmed for these
    # hours - and is not bought: once the price is under the stop the plan buys nothing more.
    crashed = stop - 0.5
    answering(broker, crashed)
    await pushed(engine, clock, crashed, crashed, crashed, crashed, crashed, crashed)
    assert len(broker.sent) == 1 and state() == {"b1": "done"}
    assert [row["status"] for row in engine.store.standing("NVDA") if row["step_id"] == "b3"] == ["armed"]

    # A price that cannot be read when the moment comes: no limit can be set, nothing is sent, and the
    # reader hears that an order they counted on did not go.
    recovered = third["price"] - 0.1
    answering(broker, None)
    await pushed(engine, clock, recovered, recovered, apart=PUSH_HOLD_SECONDS)
    assert len(broker.sent) == 1
    failed = next(row for row in engine.store.standing("NVDA") if row["step_id"] == "b3")
    assert failed["status"] == "failed" and "读不到当前价格" in failed["detail"]
    assert "读不到当前价格" in engine.store.alerts(limit=1)[0]["body"]


async def test_a_line_has_a_moment_outside_the_session_only_where_the_market_shows_it_reached(
    engine: Engine, monkeypatch
):
    """Invariant 16: outside the session a line has a moment only where an order was confirmed for it
    for those hours too. Pushed prices bring it by staying beyond it; a refresh, which reads one
    trade, only where the book agrees - the order would go out as one that deals at once. A market
    source that cannot push offers no order for those hours, and is refused one; a line judged at
    the close, and an event's outcome, have no moment there at all."""
    price = (await DemoMarket().quotes(["NVDA"]))["NVDA"]["price"]
    closing = {"kind": "stop", "price": round(price * 0.87, 2), "sell_pct": 100, "basis": "close"}
    broker, desk, watch, advisory = await a_live_plan(engine, exits=[closing | {"why": "收盘确认"} | NOW])
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    # No stream: the plan does not offer the hours around the session, and the door refuses them.
    assert target["early"] is None and "extended_pct" not in target["advance"]
    with pytest.raises(ValueError, match="不推送价格"):
        engine.planner.standing_terms("NVDA", "t1", "due", True)
    broker.streaming = {"state": "live", "since": 100.0}
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert target["early"] == EXTENDED_PAST_PCT and stop["early"] is None  # the close is the session's own
    with pytest.raises(ValueError, match="只有盘中触及的价位线"):
        engine.planner.standing_terms("NVDA", "s1", "due", True)
    # A margin beyond the bounds is a slip, and is refused before anything is put on file.
    with pytest.raises(TradingRefused, match="盘前盘后的限价离当时价格的距离"):
        await confirmed_for(engine, desk, watch, target, extended_pct=5)
    assert engine.store.standing("NVDA") == []

    # A refresh outside the session reads one trade. Over the target, but nobody bids within the
    # order's margin under it: one print proves nothing, and the line waits.
    await confirmed_for(engine, desk, watch, target)
    around_the_session(monkeypatch, broker)
    over = target["price"] + 1
    lowest = cents(over * (1 - EXTENDED_PAST_PCT / 100))
    priced(engine, over)
    engine.research._quotes["NVDA"]["bid"] = cents(target["price"] * (1 - EXTENDED_PAST_PCT / 100)) - 0.01
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.plan_states(advisory["id"]) == {}
    # The trade and the book agree once somebody bids there: that is its moment, and the order is
    # priced from the bid, the side it deals with.
    engine.research._quotes["NVDA"]["bid"] = over
    answering(broker, over)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["time_in_force"], sent["extended_hours"]) == (
        "sell",
        "limit",
        "gtc",
        True,
    )
    assert sent["limit_price"] == f"{lowest:.2f}"
    assert {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()} == {
        "t1": "done"
    }


async def test_confirming_in_advance_a_line_the_price_already_stands_beyond_sends_its_order_at_once(
    engine: Engine, monkeypatch
):
    """Invariants 1 and 16: an order confirmed in advance for a line the price already stands beyond
    is judged against a fresh reading the moment it is put on file - after the close where the trade
    and the book agree, in the session as after any refresh - and not left for the next refresh, or
    for a second trade that on a thin stock may be minutes away. The reader is told so beforehand."""
    broker, desk, watch, advisory = await a_live_plan(engine, holding=False)
    engine.settings.update({"trading": {"standing": True}})
    broker.streaming = {"state": "live", "since": 100.0}
    around_the_session(monkeypatch, broker)  # before the open
    first, second, _ = (await engine.stock("NVDA"))["plan"]["entries"]

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    async def confirmed_now(step: dict, **changed: Any) -> dict:
        shown = await confirmed_for(engine, desk, watch, step, **changed)
        engine.confirmed_in_advance("NVDA")  # as the door in ``api.py`` does once it is on file
        await asyncio.gather(*engine._tasks, return_exceptions=True)
        return shown

    def quoted(last: float, bid: float, ask: float) -> None:
        """The market source answers a spread, and the last trade at the given price within it."""

        async def quotes(symbols: list[str]) -> dict:
            read = await Broker.quotes(broker, symbols)
            return {symbol: quote | {"price": last, "bid": bid, "ask": ask} for symbol, quote in read.items()}

        broker.quotes = quotes

    # A cent under the first tranche, and the offer there too, the last trade at the bid of a wide
    # spread, as after hours: confirmed, it goes out at once, priced from the offer it would take.
    under = first["price"] - 0.01
    priced(engine, under - 0.6)
    quoted(under - 0.6, under - 0.6, under)
    shown = await confirmed_now(first)
    assert any(f"现价 {under - 0.6:g} 已经越过这条线" in note for note in shown["cautions"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("buy", "limit", str(first["shares"]))
    assert (sent["time_in_force"], sent["extended_hours"]) == ("gtc", True)
    assert sent["limit_price"] == f"{cents(under * (1 + EXTENDED_PAST_PCT / 100)):.2f}"
    assert state() == {"b1": "done"}

    # Under the second tranche by the last trade, but nobody offers within the order's limit: one
    # print, which proves nothing there. It stays on file, and the next reading that agrees sends it.
    lower = second["price"] - 0.01
    priced(engine, lower)
    quoted(lower, lower - 1, lower + 1)
    await confirmed_now(second)
    assert len(broker.sent) == 1 and state() == {"b1": "done"}
    monkeypatch.setattr("advisor.engine.is_extended_hours", lambda: True)
    assert await engine._early_cycle() == 60.0 and len(broker.sent) == 1  # read again a minute on: still not
    answering(broker, lower)
    await engine._early_cycle()
    assert len(broker.sent) == 2 and state() == {"b1": "done", "b2": "done"}
    # Once the session is on, the minute's reading is the market cycle's again: nothing is read here.
    monkeypatch.setattr("advisor.engine.is_extended_hours", lambda: False)
    asked = []
    broker.quotes = lambda symbols: asked.append(symbols)  # type: ignore[assignment,return-value]
    await engine._early_cycle()
    assert asked == []


async def test_without_pushed_prices_a_line_is_judged_at_the_refresh_and_the_reader_is_told_which_it_is(
    engine: Engine, session_open
):
    """The refresh is the fallback: with the stream refused, held by another program or down, nothing
    is pushed and a line is judged when the quotes are next read. What the reader is shown before
    confirming says which of the two is in force."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]

    def said() -> str:
        how_soon, under_puts = engine.planner.standing_terms("NVDA", "s1", "due")["notes"]
        # A stop sleeps under puts held for every share, and sells only the shares under none.
        assert "全部持仓都被保护的期间，到价也不发单" in under_puts and "只卖出没有被保护的部分" in under_puts
        assert "看跌价差" in under_puts and "只保护到卖出那张的行权价" in under_puts
        return how_soon

    assert "这个行情源不推送价格" in said() and "每 300 秒一次" in said() and "晚几分钟" in said()
    broker.streaming = {"state": "live", "detail": "", "feed": "sip"}
    assert "推送现在是接通的" in said() and f"停留 {PUSH_HOLD_SECONDS:g} 秒才算到价" in said()
    assert "单独一笔成交不算" in said() and "比挂在券商的单晚几秒" in said()
    broker.streaming = {"state": "busy", "detail": "连接正被别的程序占用", "feed": "sip"}
    engine.settings.update({"sources": {"quote_poll_seconds": 120}})
    assert "行情实时推送现在没有接通" in said() and "每 120 秒一次" in said() and "晚几分钟" in said()
    assert "挂到券商" in said()  # whichever it is, an order resting at the broker is quicker still

    await confirmed_for(engine, desk, watch, stop)
    priced(engine, stop["price"] - 0.5)  # no batch was ever pushed: the quote is what a refresh read
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"]) == ("sell", "market")
    assert engine.store.plan_states(advisory["id"])["s1"]["status"] == "done"


async def test_a_stocks_lines_are_judged_by_one_caller_at_a_time(engine: Engine, session_open):
    """A refresh and a push may find lines of one stock reached at the same moment. The one that came
    second waits for the first to finish and reads what it left, so a stop is never judged in the
    middle of a round that is still sending the tranches it had found."""
    _, _, _, advisory = await a_live_plan(engine)
    plan = advisory["analysis"]["plan"]
    levels, stop = [entry["price"] for entry in plan["entries"]], plan["stop"]["price"]
    reported, released = [], asyncio.Event()

    async def slow(symbol: str, advisory_id: int, step_id: str, branch: str, by_model: bool) -> None:
        reported.append(step_id)
        await released.wait()  # the desk is talking to the broker

    engine.planner.execute = slow
    priced(engine, levels[1] - 0.01)  # the refresh finds two tranches reached
    refresh = asyncio.create_task(engine.planner.watch(["NVDA"]))
    await asyncio.sleep(0.01)
    assert reported == ["b1"]
    priced(engine, stop - 0.5)  # meanwhile the price falls through the stop, and stays there
    held = {"NVDA": {(advisory["id"], "s1")}}
    push = asyncio.create_task(engine.planner.watch(held, held))
    await asyncio.sleep(0.01)
    assert reported == ["b1"] and "s1" not in engine.store.plan_states(advisory["id"])
    released.set()
    await asyncio.gather(refresh, push)
    # The refresh finished what it had found before the stop was judged; under the stop nothing is bought.
    assert reported == ["b1", "b2", "s1"]
    assert "b3" not in engine.store.plan_states(advisory["id"])


@pytest.mark.parametrize("switch", ["market", "broker"])
async def test_queued_crossings_and_following_tranches_belong_to_one_price_connection(
    engine: Engine, session_open, switch: str
):
    broker, _, _, advisory = await a_live_plan(engine)
    read, planner = engine.research, engine.planner
    plan = advisory["analysis"]["plan"]
    started, released = asyncio.Event(), asyncio.Event()
    reported = []

    async def slow(symbol: str, advisory_id: int, step_id: str, branch: str, by_model: bool) -> None:
        reported.append(step_id)
        started.set()
        await released.wait()

    planner.execute = slow
    priced(engine, plan["entries"][1]["price"] - 0.01)
    first = read.pricing_session
    crossing = planner._touching("NVDA")
    refresh = asyncio.create_task(planner.watch(["NVDA"]))
    await asyncio.wait_for(started.wait(), 2)
    stop = {(advisory["id"], "s1")}
    queued = asyncio.create_task(engine._lines_crossed("NVDA", stop, first))
    await asyncio.sleep(0)
    change = read.use if switch == "market" else read.attach
    change(None)
    change(broker)
    await read.refresh_quotes(["NVDA"])
    await read.refresh_portfolio()
    priced(engine, plan["stop"]["price"] - 0.5)
    released.set()
    await asyncio.gather(refresh, queued)
    await engine._lines_crossed("NVDA", stop, first)
    assert planner._touching("NVDA").session is not crossing.session
    assert reported == ["b1"]
    assert "s1" not in engine.store.plan_states(advisory["id"])


async def test_pushed_prices_are_compared_in_memory_and_a_failure_never_costs_the_stream(
    engine: Engine, session_open, monkeypatch
):
    """A batch comes every second for the whole watchlist: the plan is read from the store when it
    has been written to and not otherwise, and whatever goes wrong in judging it, the pages keep
    their prices and the stream is not asked for again."""
    await a_live_plan(engine)
    clock = stopwatch(monkeypatch)
    market = engine.research.quote("NVDA")["price"]
    reads, read = [], engine.store.latest_advisory
    monkeypatch.setattr(engine.store, "latest_advisory", lambda symbol: reads.append(symbol) or read(symbol))

    await pushed(engine, clock, *(market + step / 100 for step in range(1, 21)))
    assert reads == ["NVDA"]  # once, to learn the lines; twenty batches crossed none of them
    engine.planner.settle("NVDA", "b1", "skipped")  # the plan is written to: its lines are read again
    reads.clear()
    await pushed(engine, clock, *(market + step / 100 for step in range(1, 21)))
    assert reads == ["NVDA"]
    assert [step["id"] for step in engine.planner._lines["NVDA"].steps] == ["s1", "b2", "b3", "t1"]

    def broken(prices: dict) -> dict:
        raise RuntimeError("a plan nobody foresaw")

    monkeypatch.setattr(engine.planner, "pushed", broken)
    assert await pushed(engine, clock, market + 1, market + 2) == 1  # the stream was opened once
    assert engine.research.quote("NVDA")["price"] == market + 2  # and the price moved all the same


def unattended(engine: Engine) -> dict:
    """The lines of NVDA's plan nothing stands ready for, as the overview is given them. (What it is
    given besides - protection the analyst would buy - is looked at where that is tested.)"""
    (row,) = engine.planner.unattended() or [{"symbol": "NVDA", "rest": [], "confirm": []}]
    return {key: row[key] for key in ("symbol", "rest", "confirm")}


async def test_a_tranche_is_named_as_one_that_could_rest_until_an_order_rests_for_it(engine: Engine):
    """A line of a plan is attended to when an order for it rests at the broker. Until then its price
    coming only tells the reader, and the overview names it; a sale of nothing held is no line at all."""
    broker, _, _, _ = await a_live_plan(engine, holding=False)
    plan = (await engine.stock("NVDA"))["plan"]
    tranches = [entry for entry in plan["entries"] if entry["shares"] >= 1]
    assert len(tranches) == 3 and {entry["how"] for entry in tranches} == {"rest"}
    assert unattended(engine) == {
        "symbol": "NVDA",
        "rest": [entry["label"] for entry in tranches],
        "confirm": [],
    }
    nothing_else = {"protect": [], "decide": [], "arrange": []}  # no use of options advised, none chosen
    assert (await engine.overview())["unattended"] == [unattended(engine) | nothing_else]

    # An order at a tranche's price, read with the account, is that tranche's: within a cent, on its side.
    first = tranches[0]
    resting = {"id": "o-1", "symbol": "NVDA", "side": "buy", "type": "limit", "shares": 5.0, "legs": []}
    broker.working = [resting | {"limit_price": first["price"] + 0.01}]
    await engine.research.refresh_portfolio()
    assert unattended(engine)["rest"] == [entry["label"] for entry in tranches[1:]]
    broker.working = [resting | {"side": "sell", "limit_price": first["price"]}]  # a sale is no tranche's
    await engine.research.refresh_portfolio()
    assert len(unattended(engine)["rest"]) == 3
    # Where the account's working orders are not known, a line that could rest is not called unattended.
    engine.research.working = None
    assert engine.planner.unattended() == []


async def test_a_sale_is_named_as_one_to_confirm_until_an_order_is_confirmed_or_rests_for_it(
    engine: Engine,
):
    """Two sales cannot both rest at a broker, so each is watched for here: nothing stands ready for
    one until an order is confirmed for it in advance - or the reader has left one with the broker."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert {stop["how"], target["how"]} == {"watch"}
    # The account already holds its planned position: the tranches come to no shares, and are no lines.
    assert unattended(engine) == {"symbol": "NVDA", "rest": [], "confirm": [stop["label"], target["label"]]}

    terms = {"step_id": "t1", "branch": "due"} | engine.planner.standing_terms("NVDA", "t1", "due")
    prepared = await desk.prepare_standing(watch, target["advance"], **terms)
    desk.authorise(watch, prepared["confirmation"])
    assert unattended(engine)["confirm"] == [stop["label"]]
    # An exit still attached to a buy that has not filled is the order the stop will be.
    leg = {"side": "sell", "type": "stop", "stop_price": stop["price"]}
    broker.working = [
        {"id": "o-2", "symbol": "NVDA", "side": "buy", "type": "limit", "limit_price": 1.0, "legs": [leg]}
    ]
    await engine.research.refresh_portfolio()
    assert engine.planner.unattended() == []
    broker.working = []
    await engine.research.refresh_portfolio()
    # A step whose moment has come waits for the reader as a step, and is no longer a line to arrange.
    engine.store.mark_step(advisory["id"], "NVDA", "s1", status="due", due_at=iso(utcnow()))
    assert engine.planner.unattended() == []


async def test_a_standing_sale_says_what_a_resting_order_does_to_it(engine: Engine, session_open):
    """A resting buy gets a market sale refused (the broker's wash-trade rule), and a resting sell keeps
    its shares out of the sale's reach: the reader is told the first beforehand and the second at once."""
    broker, desk, watch, _ = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    sale = stop["advance"]
    assert sale == {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    terms = {"step_id": "s1", "branch": "due"} | engine.planner.standing_terms("NVDA", "s1", "due")

    def warned(prepared: dict) -> bool:
        return any("防对敲" in note and "可能被拒绝" in note for note in prepared["cautions"])

    quiet = await desk.prepare_standing(watch, sale, **terms)
    assert not warned(quiet)
    broker.working = [
        {"id": "o-1", "symbol": "NVDA", "side": "buy", "type": "limit", "shares": 5.0, "legs": []}
    ]
    assert warned(await desk.prepare_standing(watch, sale, **terms))
    limited = sale | {"type": "limit", "limit_price": stop["price"]}  # a limit above the buys may stand
    assert not warned(await desk.prepare_standing(watch, limited, **terms))
    broker.working = []
    desk.authorise(watch, quiet["confirmation"])

    broker.available = {"NVDA": 28.0}  # a target's order rests at the broker with twelve of the forty
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "28")
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and "另有 12 股被未成交的卖单" in told["body"]


async def test_a_standing_order_stands_down_whenever_what_it_was_confirmed_for_no_longer_holds(
    engine: Engine, session_open, trading_day_alerts
):
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    plan, written_at = advisory["analysis"]["plan"], engine.research.quote("NVDA")["price"]
    levels = [entry["price"] for entry in plan["entries"]]

    async def confirm(step: str, ticket: dict, branch: str = "due") -> int:
        terms = engine.planner.standing_terms("NVDA", step, branch)
        prepared = await desk.prepare_standing(watch, ticket, step_id=step, branch=branch, **terms)
        return desk.authorise(watch, prepared["confirmation"])[0]["id"]

    def status(standing_id: int) -> tuple[str, str]:
        row = engine.store.standing_order(standing_id)
        return row["status"], row["detail"]

    def buy(level: float, shares: int = 2) -> dict:
        return {
            "side": "buy",
            "type": "limit",
            "shares": shares,
            "limit_price": level,
            "time_in_force": "gtc",
        }

    async def reach(level: float) -> None:
        priced(engine, level - 0.01)
        await engine.planner.watch(["NVDA"])

    # Taken back by the reader; dealt with by hand; both mean nothing is sent when the price comes.
    revoked = await confirm("b1", buy(levels[0]))
    desk.revoke("NVDA", revoked)
    with pytest.raises(TradingRefused):
        desk.revoke("NVDA", revoked)
    by_hand = await confirm("b1", buy(levels[0]))
    assert engine.planner.settle("NVDA", "b1", "skipped") == 1
    assert (status(revoked)[0], status(by_hand)) == ("revoked", ("void", "这一步已由你处理"))
    await reach(levels[0])
    assert broker.sent == []
    assert engine.planner.settle("NVDA", "b1", "waiting") == 0
    assert status(by_hand)[0] == "void"
    assert engine.planner.settle("NVDA", "b1", "done") == 0

    # The switch is off, or the cap has come down, by the time the step is due: not sent, and said so.
    # What became of an order confirmed in advance is told on a stock the reader has muted, too.
    switched_off = await confirm("b2", buy(levels[1]))
    engine.settings.update({"trading": {"standing": False}})
    engine.store.update_watch("NVDA", {"muted": 1})
    await reach(levels[1])
    engine.store.update_watch("NVDA", {"muted": 0})
    assert status(switched_off)[0] == "failed" and "关闭" in status(switched_off)[1] and broker.sent == []
    unsent = engine.store.alerts(limit=1)[0]
    assert "没有提交" in unsent["body"] and unsent["level"] == "urgent" and "held" not in unsent["deliveries"]
    assert (
        engine.store.plan_states(advisory["id"])["b2"]["status"] == "due"
    )  # left for the reader to deal with
    engine.settings.update({"trading": {"standing": True}})
    too_big = await confirm("b3", buy(levels[2], shares=20))
    engine.settings.update({"trading": {"max_order_pct": 0.5}})
    await reach(levels[2])
    assert status(too_big)[0] == "failed" and "单笔上限" in status(too_big)[1] and broker.sent == []
    engine.settings.update({"trading": {"max_order_pct": 25}})

    # A new analysis that leaves the step as it was leaves the order in service: it is filed under
    # the new plan, on the condition the reader confirmed, and nothing answers to the old plan any more.
    sell_all = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    outlasting = await confirm("t1", sell_all)
    confirmed_for = engine.store.standing_order(outlasting)["condition"]
    again = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    row = engine.store.standing_order(outlasting)
    filed_under = (row["status"], row["advisory_id"], row["step_id"], row["branch"])
    assert filed_under == ("armed", again["id"], "t1", "due")
    terms = engine.planner.standing_terms("NVDA", "t1", "due")
    assert confirmed_for == row["condition"] == terms["condition"]
    filed = {"id": outlasting, "condition": confirmed_for, "summary": "卖出当时持仓的 100% 市价 当日有效"}
    assert again["context"]["standing"] == {"kept": [filed], "void": []}
    assert await desk.fire("NVDA", advisory["id"], "t1", "due") is None and broker.sent == []
    heard = len(engine.store.alerts(limit=50))
    await engine._alert_for_advisory(again, watch)
    assert len(engine.store.alerts(limit=50)) == heard + 1  # the advisory's own alert, and no alarm
    assert "此前的 1 条对应的步骤没有变，继续有效" in engine.store.alerts(limit=1)[0]["body"]
    shown = (await engine.stock("NVDA"))["plan"]
    listed = [(line["id"], line["status"]) for line in shown["targets"][0]["standing"]]
    assert listed == [(outlasting, "armed")]
    assert shown["inherited"] == again["context"]["standing"]

    # A new analysis that changes the step voids the order that instant, with the reason - and the
    # reader is told at once: however little the news was worth, and on a stock they have muted.
    engine.llm.reply = planned(written_at, sell_pct=100)  # the target now sells everything, not half
    engine.settings.update({"alerts": {"min_importance": 100, "urgent_importance": 100}})
    newer = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    changed = f"止盈线 {plan['targets'][0]['price']:g} 的卖出比例变了：50% → 100%"
    assert status(outlasting) == ("void", changed)
    assert newer["context"]["standing"] == {"kept": [], "void": [filed | {"why": changed}]}
    assert await desk.fire("NVDA", newer["id"], "t1", "due") is None and broker.sent == []
    await engine._alert_for_advisory(newer, watch | {"muted": 1})
    alarm, quiet = engine.store.alerts(limit=2)
    assert quiet["level"] == "info" and "held" in quiet["deliveries"]  # the advice itself stays on the page
    assert alarm["level"] == "urgent" and "held" not in alarm["deliveries"]
    assert "1 条预授权已作废" in alarm["title"]
    assert changed in alarm["body"] and confirmed_for in alarm["body"]
    assert (await engine.stock("NVDA"))["plan"]["inherited"]["void"][0]["why"] == changed
    # An order nobody spoke for goes with the plan it was confirmed for: nothing outlives a plan unexamined.
    orphan = await confirm("t1", sell_all)
    unexamined = engine.store.add_advisory({key: newer[key] for key in newer.keys() - {"id"}})
    assert status(orphan) == ("void", "计划已更新，这条预授权随旧计划一起作废")
    newer = engine.store.advisory(unexamined)

    # Past its date; nothing to sell; another account behind the keys; nobody answering.
    expired = await confirm("t1", sell_all)
    engine.store.execute("UPDATE standing_orders SET expires_at = ? WHERE id = ?", (iso(utcnow()), expired))
    assert await desk.fire("NVDA", newer["id"], "t1", "due") is None and status(expired)[0] == "expired"
    empty = await confirm("t1", sell_all)
    broker.shares["NVDA"] = 0.0
    outcome = await desk.fire("NVDA", newer["id"], "t1", "due")
    assert outcome["fired"] is False and status(empty)[0] == "void"
    assert engine.store.standing_order(empty)["exit_reason"] == "position_closed"
    broker.shares["NVDA"] = 40.0
    elsewhere = await confirm("t1", sell_all)
    broker.account_id = "acct-someone-else"
    outcome = await desk.fire("NVDA", newer["id"], "t1", "due")
    assert outcome["fired"] is False and "有过变动" in outcome["reason"] and broker.sent == []
    broker.account_id = "acct-paper-1"
    silent = await confirm("t1", sell_all)
    broker.failure, broker.arrives_anyway = NO_ANSWER, True
    outcome = await desk.fire("NVDA", newer["id"], "t1", "due")
    assert (outcome["fired"], outcome["unknown"], status(silent)[0]) == (False, True, "unknown")
    assert (
        len(broker.sent) == 1 and (await desk.orders("NVDA"))["unsettled"] == []
    )  # found by its id, not resent
    assert status(elsewhere)[0] == "failed"

    # The broker filled the preceding sale. Start a new holding before confirming another exit.
    broker.shares["NVDA"] = 10.0
    await engine.research.refresh_portfolio()
    # A restart in the middle of sending leaves it as unknown, never armed again.
    caught = await confirm("s1", sell_all)
    assert engine.store.claim_standing(caught) and not engine.store.claim_standing(caught)
    Desk(engine.store, engine.settings, engine.research, lambda: True)
    assert status(caught)[0] == "unknown"
    # New keys are another account: everything still armed goes with the old one.
    kept = await confirm("t1", sell_all)
    other = {"provider": "alpaca", "alpaca_key_id": "PKOTHER", "alpaca_secret_key": "another-secret"}
    engine.apply_settings({"broker": other})
    assert status(kept) == ("void", "券商账户已更换，这条预授权作废")


async def test_a_checkpoints_answer_may_send_what_was_confirmed_for_it(engine: Engine, monkeypatch):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    first = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    second = first + timedelta(days=1)
    question = ("持仓是否仍然浮盈？", "继续持有", "卖出一半")
    third = first + timedelta(days=2)
    points = [
        asking(f"{first:%Y-%m-%d %H:%M}", "财报发布前", *question, metric="gain_pct", value=1000),
        asking(f"{second:%Y-%m-%d %H:%M}", "议息会议", *question),
        asking(f"{third:%Y-%m-%d %H:%M}", "解禁日", *question, metric="gain_pct", value=1000),
    ]
    broker, desk, watch, _ = await a_live_plan(engine, checkpoints=points)
    engine.settings.update({"trading": {"standing": True}})
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}

    async def confirm(step: str, branch: str) -> dict:
        terms = engine.planner.standing_terms("NVDA", step, branch)
        prepared = await desk.prepare_standing(watch, half, step_id=step, branch=branch, **terms)
        desk.authorise(watch, prepared["confirmation"])
        return prepared

    with pytest.raises(ValueError, match="哪一个结果"):
        engine.planner.standing_terms("NVDA", "c1", "due")
    with pytest.raises(ValueError, match="没有这一步"):
        engine.planner.standing_terms("NVDA", "c9", "a")
    measured = await confirm("c1", "b")
    assert "答案为“否”时" in measured["condition"] and any(
        "由它的指标判断" in note for note in measured["cautions"]
    )
    await confirm("c1", "a")
    judged = await confirm("c2", "b")
    assert any("由模型判断" in note for note in judged["cautions"])
    # A fresh analysis that asks the same questions leaves all three in service, under its own plan:
    # what follows is sent on the new plan's word.
    again = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    filed = {(row["advisory_id"], row["status"]) for row in engine.store.standing("NVDA")}
    assert filed == {(again["id"], "armed")} and len(again["context"]["standing"]["kept"]) == 3

    # The indicator says no (nobody is up a thousand per cent): the order confirmed for "no" goes out,
    # and the one confirmed for "yes" is retired with the checkpoint.
    clock["now"] = first + timedelta(minutes=1)
    await engine.planner.tick()
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "20")
    by_branch = {
        row["branch"]: row["status"] for row in engine.store.standing("NVDA") if row["step_id"] == "c1"
    }
    assert by_branch == {"b": "fired", "a": "void"}
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and "结论是“否”" in told["title"] and "已按你的预授权" in told["body"]

    # The model's word alone sends nothing unless the reader has said it may.
    engine.llm.verdict = {
        "checks": [{"key": "a", "holds": "no"}, {"key": "b", "holds": "yes"}],
        "answer": "b",
        "reasoning": "会后放量下跌。",
        "rethink": False,
    }
    clock["now"] = second + timedelta(minutes=1)
    await engine.planner.tick()
    held_back = next(row for row in engine.store.standing("NVDA") if row["step_id"] == "c2")
    assert held_back["status"] == "failed" and "来自模型" in held_back["detail"] and len(broker.sent) == 1
    assert "没有提交" in engine.store.alerts(limit=1)[0]["body"]

    engine.settings.update({"trading": {"standing_on_model": True}, "plan": {"checkpoint_mode": "remind"}})
    with pytest.raises(ValueError, match="只提醒"):
        engine.planner.standing_terms("NVDA", "c2", "b")  # nothing judges it, so nothing could fire
    engine.settings.update({"plan": {"checkpoint_mode": "both"}})
    engine.store.execute("DELETE FROM plan_steps WHERE step_id = 'c2'")
    await confirm("c2", "b")
    await engine.planner.tick()
    assert len(broker.sent) == 2 and broker.sent[-1]["qty"] == "10"  # half of the twenty that were left

    # Confirmed for "yes" only, and the answer is "no": nothing is sent, and the reader is told, calmly.
    await confirm("c3", "a")
    clock["now"] = third + timedelta(minutes=1)
    await engine.planner.tick()
    passed_over = engine.store.alerts(limit=1)[0]
    assert passed_over["level"] == "plan" and "结果不是它们等待的那个条件" in passed_over["body"]
    assert "订单仍然要你自己确认" in passed_over["body"] and len(broker.sent) == 2


async def test_every_outcome_shows_the_one_order_it_calls_for_and_its_order_in_advance_is_that_step(
    engine: Engine, monkeypatch
):
    """What the page is given for each outcome: an order to send at once (with the order that may be
    confirmed for it in advance), lines that come into force, or nothing. And an order confirmed in
    advance for an outcome is the step that outcome calls for: once sent, the step is done, not due."""
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "持仓是否亏损？", "先卖一半", "回踩时加一批", id="e1")
    hearing |= {"metric": "gain_pct", "op": "below", "value": 1000}  # nobody is up a thousand per cent: "是"
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认，先降一半"}
    broker, desk, watch, advisory = await a_live_plan(
        engine, checkpoints=[hearing], exits=[sale | {"after": ["e1.a"], "until": []}]
    )
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    yes, no = plan["graph"]["events"][0]["outcomes"]
    (act,) = yes["acts"]
    assert (act["id"], act["how"], act["shares"], yes["lines"]) == ("r1", "now", 20, [])
    assert act["advance"] == {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    assert "order" not in act  # nothing can be sent for it before the outcome is there
    assert (no["acts"], no["lines"], no["adds"]) == ([], [], [])  # nothing to do: the plan goes on as it is

    terms = engine.planner.standing_terms("NVDA", "c1", "a")
    (arrange,) = engine.planner.arrangements()
    assert arrange["step"] == "c1" and arrange["symbol"] == "NVDA" and arrange["due"]
    prepared = await desk.prepare_standing(watch, act["advance"], step_id="c1", branch="a", **terms)
    desk.authorise(watch, prepared["confirmation"])
    assert engine.planner.arrangements() == []
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "20")
    states = engine.store.plan_states(advisory["id"])
    assert (states["c1"]["verdict"]["answer"], states["r1"]["status"]) == ("a", "done")
    told = engine.store.alerts(limit=1)[0]
    assert "已由你预授权的订单处理：卖出持仓的 50%" in told["body"] and "现在就该处理" not in told["body"]
    after = (await engine.stock("NVDA"))["plan"]
    assert [(row["id"], row["status"]) for row in after["sells"]] == [("r1", "done")]
    assert after["graph"]["events"][0]["outcomes"][0]["happened"]


async def test_an_events_outcome_moves_the_plan_on_to_the_steps_written_for_it(engine: Engine, monkeypatch):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "听证的结果是哪一种？", "", "", id="e1")
    hearing["outcomes"] = [
        {
            "key": key,
            "label": label,
            "probability": share,
            "then": then,
            "price_low": None,
            "price_high": None,
        }
        for key, label, share, then in (
            ("a", "确认违规", 25, "先卖一半"),
            ("b", "没有结论", 45, "维持现状"),
            ("c", "没有新违规", 30, "回踩时再加一批"),
        )
    ]
    reply = asking(None, "答复期限", "答复里有新的违规吗？", "卖掉新加的", "持有到财报", id="e2")
    reply |= {"when": "答复公开后的第一个交易日开盘前", "after": ["e1.b", "e1.c"]}
    await engine.research.refresh_quotes(["NVDA"])
    price = engine.research.quote("NVDA")["price"]
    withdrawn, added = round(price * 0.96, 2), round(price * 0.92, 2)
    broker, desk, watch, _ = await a_live_plan(
        engine,
        checkpoints=[reply, hearing],
        entries=[
            {"price": withdrawn, "weight_pct": 33, "why": "利空确认就不买这一批"}
            | {"after": [], "until": ["e1.a"]},
            {"price": added, "weight_pct": 40, "why": "过关后的回踩"} | {"after": ["e1.c"], "until": []},
        ],
        exits=[
            {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认先降一半"}
            | {"after": ["e1.a"], "until": []}
        ],
    )
    engine.settings.update({"trading": {"standing": True}})

    plan = (await engine.stock("NVDA"))["plan"]
    assert [entry["id"] for entry in plan["entries"]] == ["b1", "b2", "b3", "b4"] and plan["sells"] == []
    assert [point["id"] for point in plan["checkpoints"]] == [
        "c1"
    ]  # the reply is not awaited before the hearing
    first, second = plan["graph"]["events"]
    assert (first["what"], first["awaited"], second["what"], second["awaited"]) == (
        "听证",
        True,
        "答复期限",
        False,
    )
    confirmed, _, cleared = first["outcomes"]
    assert (confirmed["ref"], confirmed["label"], confirmed["probability"]) == ("c1.a", "确认违规", 25)
    assert confirmed["adds"] == ["卖出持仓的 50%"] and f"{withdrawn:g}" in confirmed["drops"][0]
    assert f"{added:g}" in cleared["adds"][0] and cleared["drops"] == []
    previews = plan["graph"]["previews"]  # the plan as it would stand after each outcome that can still come
    assert set(previews) == {"c1.a", "c1.b", "c1.c", "c2.a", "c2.b"}
    assert [entry["id"] for entry in previews["c1.a"]["entries"]] == ["b1", "b3", "b4"]
    assert previews["c1.a"]["sells"][0]["shares"] == 20 and "order" not in previews["c1.a"]["sells"][0]
    assert [entry["price"] for entry in previews["c1.c"]["entries"]][-2:] == [
        added,
        plan["entries"][-1]["price"],
    ]
    for not_live in (("c2", "a"), ("b5", "due")):  # what is not live yet cannot be confirmed for in advance
        with pytest.raises(ValueError, match="没有这一步"):
            engine.planner.standing_terms("NVDA", *not_live)

    # An order confirmed in advance for the tranche the bad outcome withdraws.
    buy = {"side": "buy", "type": "limit", "shares": 1, "limit_price": withdrawn, "time_in_force": "gtc"}
    terms = engine.planner.standing_terms("NVDA", "b2", "due")
    prepared = await desk.prepare_standing(watch, buy, step_id="b2", branch="due", **terms)
    desk.authorise(watch, prepared["confirmation"])

    engine.llm.verdict = {
        "checks": [{"key": "a", "holds": "yes"}],
        "answer": "a",
        "reasoning": "商务部公告确认了违规。",
        "rethink": False,
    }
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    told = engine.store.alerts(limit=1)[0]
    assert "听证：结论是“确认违规”" in told["title"] and "按计划：先卖一半" in told["body"]
    assert "现在就该处理：卖出持仓的 50%" in told["body"] and "按计划撤下：第 2 批" in told["body"]
    assert "系统不会替你撤单" in told["body"] and "如果结论不对" in told["body"]
    assert broker.sent == []  # the plan moved on; nothing was sent by it
    (standing,) = engine.store.standing("NVDA")
    assert (standing["status"], standing["detail"]) == ("void", "按计划，这一步在这个结果之后撤下")

    plan = (await engine.stock("NVDA"))["plan"]
    assert [entry["id"] for entry in plan["entries"]] == ["b1", "b3", "b4"]
    (sale,) = plan["sells"]
    assert (sale["id"], sale["status"], sale["order"]["side"], sale["order"]["shares"]) == (
        "r1",
        "due",
        "sell",
        20,
    )
    assert plan["graph"]["happened"] == ["c1.a"] and set(plan["graph"]["previews"]) == set()
    assert [row["open"] for row in plan["graph"]["events"][1]["outcomes"]] == [
        False,
        False,
    ]  # that way is closed
    assert engine.planner.pending()[0]["step"] == "r1"

    # The reader knows better: the hearing cleared the company. The plan follows what they say.
    for wrong in (("c1", "z"), ("c2", "a")):  # no such outcome; an event the plan is not waiting on
        with pytest.raises(ValueError):
            engine.planner.resolve("NVDA", *wrong)
    engine.planner.resolve("NVDA", "c1", "c")
    plan = (await engine.stock("NVDA"))["plan"]
    assert [entry["id"] for entry in plan["entries"]] == ["b1", "b2", "b3", "b5", "b4"]  # by price
    assert plan["sells"] == []
    assert [point["id"] for point in plan["checkpoints"]] == ["c1", "c2"]
    assert plan["checkpoints"][0]["verdict"]["by"] == "你" and plan["graph"]["happened"] == ["c1.c"]
    with pytest.raises(ValueError, match="还没有确定的日期"):
        engine.planner.standing_terms("NVDA", "c2", "a")  # nothing will judge it, so nothing could fire
    await engine.planner.tick()  # and the clock has no say over an event without a date
    engine.planner.resolve("NVDA", "c2", "b")
    assert (await engine.stock("NVDA"))["plan"]["graph"]["happened"] == ["c1.c", "c2.b"]
    # Taking the hearing's outcome back takes everything that hung on it back with it, and leaves the
    # event to the reader: its time has come, but the clock does not judge it a second time.
    engine.planner.resolve("NVDA", "c1", None)
    asked = len(engine.llm.calls)
    await engine.planner.tick()
    assert len(engine.llm.calls) == asked
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["graph"]["happened"] == [] and [entry["id"] for entry in plan["entries"]] == [
        "b1",
        "b2",
        "b3",
        "b4",
    ]
    assert broker.sent == []  # through all of it the plan moved; nothing was sent by it


async def test_a_plan_written_before_outcomes_had_names_is_still_watched_and_acted_on(
    engine: Engine, monkeypatch
):
    """Plans on file when this changed asked yes-or-no questions; an order confirmed for one still fires."""
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    broker, desk, watch, advisory = await a_live_plan(engine)
    plan = advisory["analysis"]["plan"]
    asked = {"id": "c1", "at": f"{due:%Y-%m-%d %H:%M}", "what": "听证当日", "question": "官方是否确认违规？"}
    old = {key: plan[key] for key in ("summary", "change", "entries", "stop", "targets", "notes", "moved")}
    old |= {"checkpoints": [asked | {"if_yes": "卖出一半", "if_no": "继续持有", "check": None}]}
    old |= {
        "decision_tree": {"root": "d1", "nodes": []}
    }  # what such a plan may still carry is simply not read
    engine.store.execute(
        "UPDATE advisories SET analysis = ? WHERE id = ?",
        (json.dumps(advisory["analysis"] | {"plan": old}, ensure_ascii=False), advisory["id"]),
    )
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})

    view = (await engine.stock("NVDA"))["plan"]
    assert [entry["id"] for entry in view["entries"]] == ["b1", "b2", "b3"] and view["stop"]["id"] == "s1"
    (event,) = view["graph"]["events"]
    assert [(row["ref"], row["label"], row["then"]) for row in event["outcomes"]] == [
        ("c1.yes", "是", "卖出一半"),
        ("c1.no", "否", "继续持有"),
    ]
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    terms = engine.planner.standing_terms("NVDA", "c1", "yes")
    prepared = await desk.prepare_standing(watch, half, step_id="c1", branch="yes", **terms)
    assert "答案为“是”时" in prepared["condition"]
    desk.authorise(watch, prepared["confirmation"])

    clock["now"] = due - timedelta(minutes=10)
    await engine.planner.tick()
    assert "如果“是”：卖出一半" in plan_alerts(engine)[0]["body"]
    engine.llm.verdict = {
        "checks": [{"key": "yes", "holds": "yes"}],
        "answer": "yes",
        "reasoning": "商务部公告确认了违规。",
        "rethink": False,
    }
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "20")
    told = engine.store.alerts(limit=1)[0]
    assert (
        "结论是“是”" in told["title"]
        and "按计划：卖出一半" in told["body"]
        and "已按你的预授权" in told["body"]
    )
    assert (await engine.stock("NVDA"))["plan"]["graph"]["happened"] == ["c1.yes"]

    # In English the two answers are said as such, and what a later plan is matched by stays as it was.
    wording.use("en")
    (event,) = (await engine.stock("NVDA"))["plan"]["graph"]["events"]
    assert [row["label"] for row in event["outcomes"]] == ["Yes", "No"]
    assert [row["label"] for row in plan_events(old)[0]["outcomes"]] == ["是", "否"]


async def test_action_card_alert_is_immediate_and_keeps_its_exact_step(
    engine: Engine, monkeypatch, trading_day_alerts
):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=2)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    point = asking(f"{due:%Y-%m-%d %H:%M}", "财报", "收入高于指引吗？", "继续持有", "减半")
    advisory, _, _ = await a_plan_for(engine, [point])
    engine.settings.update({"plan": {"checkpoint_mode": "remind", "lead_minutes": 15}})
    seen, links = [], []
    monkeypatch.setattr(engine.hub, "publish", lambda kind, data: seen.append((kind, data)))

    engine.settings.update({"channels": {"email": {"enabled": True}}})

    async def channel(channels, message, **kwargs):
        assert seen[-1][0] == "alert"  # the dashboard never waits for the external channel
        links.append(message.url)
        return {"email": "ok"}

    monkeypatch.setattr("advisor.engine.dispatch", channel)
    clock["now"] = due - timedelta(minutes=5)
    await engine.planner.tick()
    clock["now"] = due + timedelta(seconds=1)
    await engine.planner.tick()
    await engine.planner.tick()
    heads_up, decision = [data for kind, data in seen if kind == "alert" and data["plan_step"] == "c1"]
    assert not heads_up["prompt"] and decision["prompt"]
    assert decision["advisory_id"] == advisory["id"]
    assert links[-1].endswith(f"#/stock/NVDA?act=1&alert={decision['id']}&plan={advisory['id']}&step=c1")
    assert ("delivered", {"id": decision["id"]}) in seen
    held = await engine.raise_alert(
        symbol="NVDA",
        title="Muted",
        body="",
        level="plan",
        muted=True,
        prompt=True,
        advisory_id=advisory["id"],
        plan_step="b1",
    )
    assert not held["prompt"] and held["deliveries"]["held"]
    for i in range(31):
        engine.store.add_alert(dict(held, created_at=iso(utcnow()), title=str(i)))
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        (original,) = (await client.get(f"/api/alerts?alert_id={decision['id']}")).json()["items"]
        assert original["title"] == decision["title"] and original["plan_step"] == "c1"
        assert original["deliveries"] == {"email": "ok"}
        assert not (await client.get("/api/alerts?alert_id=999999")).json()["items"]


async def test_action_card_rechecks_the_plan_and_reports_only_the_selected_change(
    engine: Engine, monkeypatch
):
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ)
    point = asking(f"{due:%Y-%m-%d %H:%M}", "季报", "收入高于指引吗？", "继续持有", "减半", id="e1")
    sale = {
        "kind": "sell",
        "price": None,
        "sell_pct": 50,
        "basis": "touch",
        "why": "指引落空",
        "after": ["e1.b"],
        "until": [],
    }
    broker, _, _, advisory = await a_live_plan(engine, checkpoints=[point], exits=[sale])
    engine.settings.update({"trading": {"standing": True, "standing_on_model": False}})
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        await client.post("/api/login", json={"password": "correct horse"})
        path = "/api/stocks/NVDA"
        plan = (await client.get(path)).json()["plan"]
        (event,) = plan["graph"]["events"]
        assert event["route"] == "review" and event["filing_form"] == "10-Q"
        # During broker approval the original order still occupies its line or outcome.
        assert engine.planner.arrangements(only="NVDA")
        pending = {"advisory_id": advisory["id"], "status": "awaiting_approval"}
        held = [pending | {"step_id": "t1", "branch": "due"}, pending | {"step_id": "c1", "branch": "b"}]
        with monkeypatch.context() as patch:
            patch.setattr(engine.store, "standing", lambda symbol: held)
            ids = {}
            engine.planner.unattended(only="NVDA", step_ids=ids)
            assert ids["NVDA"]["confirm"] == ["s1"]
            assert not engine.planner.arrangements(only="NVDA")
        engine.settings.update({"trading": {"standing_on_model": True}})
        assert (await client.get(path)).json()["plan"]["graph"]["events"][0]["route"] == "model"
        for door, fields in [
            ("/plan/steps/b1", {"status": "skipped"}),
            ("/plan/events/c1", {"outcome": "b"}),
            ("/standing/confirmation", {"step": "b1", "ticket": {}}),
            ("/plan/standing/confirmation", {"items": [{"step": "b1", "ticket": {}}]}),
        ]:
            assert (
                await client.post(path + door, json=fields | {"advisory_id": advisory["id"] + 1})
            ).status_code == 409
        choose = {"outcome": "b", "advisory_id": advisory["id"], "expected_status": "waiting"}
        endpoint = path + "/plan/events/c1"
        engine.store.mark_step(advisory["id"], "NVDA", "c1", status="due", verdict={"answer": "unclear"})
        assert (await client.post(endpoint, json=choose)).status_code == 409
        choose["expected_status"] = "due"
        response = (await client.post(endpoint, json=choose)).json()
        assert response["ok"] and len(response["changes"]) == 1 and "50%" in response["changes"][0]
        assert (await client.post(endpoint, json=choose)).status_code == 409
        assert (await client.get(path)).json()["plan"]["sells"][0]["status"] == "due"
        assert not broker.sent


async def test_the_reader_says_how_an_event_turned_out_from_the_page(engine: Engine, monkeypatch):
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ)
    await a_plan_for(
        engine, [asking(f"{due:%Y-%m-%d %H:%M}", "财报后", "指引是否上调？", "继续持有", "减半")]
    )
    engine.planner.execute = None
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        assert (
            await client.post("/api/stocks/NVDA/plan/events/c1", json={"outcome": "z"})
        ).status_code == 404
        assert (
            await client.post("/api/stocks/NVDA/plan/events/c9", json={"outcome": "a"})
        ).status_code == 404
        assert (
            await client.post("/api/stocks/NVDA/plan/events/c1", json={"outcome": "b"})
        ).status_code == 200
        graph = (await client.get("/api/stocks/NVDA")).json()["plan"]["graph"]
        assert graph["happened"] == ["c1.b"] and graph["events"][0]["verdict"]["by"] == "你"
        assert [row["happened"] for row in graph["events"][0]["outcomes"]] == [False, True]
        assert (
            await client.post("/api/stocks/NVDA/plan/events/c1", json={"outcome": None})
        ).status_code == 200
        assert (await client.get("/api/stocks/NVDA")).json()["plan"]["graph"]["happened"] == []


async def a_story(engine: Engine, uid: str, title: str, **more: Any) -> dict[str, Any]:
    """One fresh story about NVDA, judged material by triage, as the news loop hands it on."""
    engine.newsroom._store_articles([article(uid, title, **more)])
    (judged,) = await engine.newsroom.triage()
    return judged


@pytest.mark.parametrize("arrives_during", ["research", "judgment", "review"])
async def test_important_news_joins_the_running_advisory(engine, tmp_path, monkeypatch, arrives_during):
    from test_core import claude_stream, make_llm

    from advisor import llm as llm_module
    from advisor.llm import OpencodexBackend

    class Proxy:
        async def ensure(self):
            return "http://127.0.0.1:10101"

    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.settings.update({"analysis": {"daily_deep_limit": 1, "web_research": True}})
    opening = await a_story(engine, "opening", "Nvidia announces a new chip")
    released, ended = asyncio.Event(), asyncio.Event()
    drafts, calls = [], []
    memo = "Previously researched announcement"
    body = analysis().model_dump()

    async def offline_model(command, prompt, workdir, seconds, environment=None, heard=None):
        schema = json.loads(command[command.index("--json-schema") + 1])
        keys = schema["properties"]
        kind = (
            "research"
            if "findings" in keys
            else "judgment"
            if "headline" in keys
            else "review"
            if "issues" in keys
            else "other"
        )
        calls.append(kind)
        if kind == arrives_during and calls.count(kind) == 1:
            released.set()
            await ended.wait()
        if kind == "research":
            answer = {
                "findings": [{"claim": memo, "source": "company", "url": "https://example.com/pr"}],
                "unverified": [],
            }
        elif kind == "review":
            answer = {"issues": []}
        elif "entries" in keys:
            answer = body["plan"]
        else:
            answer = {key: body[key] for key in keys}
        if kind == "judgment":
            drafts.append(prompt)
            headline = "Combined judgment" if "raises full-year guidance" in prompt else "Opening judgment"
            answer = answer | {"headline": headline}
        return 0, claude_stream(answer=answer), ""

    monkeypatch.setattr(llm_module, "_run", offline_model)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    assignment = {task: {"model": "fixture", "effort": "medium"} for task in llm_module.TASKS}
    backend = OpencodexBackend(Proxy(), assignment, tmp_path / "profile", harness="claude")  # type: ignore[arg-type]
    model = make_llm(backend)
    monkeypatch.setattr(engine.analyst, "_llm", model)
    try:
        engine._consider(opening)
        await engine._analysis_cycle()
        await asyncio.wait_for(released.wait(), timeout=3)
        news = await a_story(engine, "update", "Nvidia raises full-year guidance")
        engine._consider(news)
        engine._consider(news)
        (running,) = engine.queue()["rows"]
        assert running["state"] == "running" and running["news_pending"] and not running["again"]
        assert not engine._queue and not engine.store.advisories()
        ended.set()
        await asyncio.gather(*tuple(engine._tasks))
        (report,) = engine.store.advisories(symbol="NVDA")
        assert report["headline"] == "Combined judgment"
        assert set(report["news_ids"]) == {opening["id"], news["id"]}
        assert report["context"]["input_coverage"]["distinct_trigger_stories"] == 2
        assert engine.store.news(news["id"])["status"] == "analyzed"
        assert engine._written_today() == 1 and not engine._queue
        assert calls.count("research") == 1 and memo in drafts[-1]
        assert calls.count("review") == (2 if arrives_during == "review" else 1)
        assert len(drafts) == (1 if arrives_during == "research" else 2)
    finally:
        ended.set()
        await model.close()


async def weighed(engine: Engine) -> None:
    """Let the analysis loop take the queued job as far as it goes without a full analysis."""
    for _ in range(100):
        await engine._analysis_cycle()
        await asyncio.sleep(0.01)
        if not engine.job_state("NVDA"):
            return
    raise AssertionError("the queued job never settled")


@pytest.mark.parametrize(
    ("parts", "revision"),
    [
        ({"plan"}, "ok"),
        ({"judgment", "plan"}, "ok"),
        ({"plan"}, "malformed"),
        ({"plan"}, "still_conflicts"),
        ({"plan"}, "transport"),
    ],
)
async def test_review_after_third_valid_draft_is_a_bounded_real_call(engine, monkeypatch, parts, revision):
    from collections import Counter

    from test_core import Backend, make_llm

    from advisor.llm import Reply

    # Match the MU/SNDK receipts: the third attempt yields a *valid* piece; only then does the
    # independent reviewer have a complete draft to check. A missing exit basis uses one patch.
    prior, _, _ = await a_plan_for(engine)
    base = analysis().model_dump()
    counts = Counter()
    searched = []

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            keys = schema["properties"]
            if "edits" in keys:  # nothing put right as text: the named parts are rewritten
                return Reply(json.dumps({"edits": [], "rewrite": []}), tokens=4)
            kind = (
                "review"
                if job.task == "draft_check"
                else "plan"
                if "entries" in keys or "exit_0_basis" in keys
                else "judgment"
                if "headline" in keys
                else "horizon"
            )
            counts[kind] += 1
            n = counts[kind]
            if job.research:
                searched.append(kind)
            if kind == "review":
                body = {
                    "issues": [{"part": p, "problem": "fixture conflict"} for p in sorted(parts)]
                    if n == 1 or revision == "still_conflicts"
                    else []
                }
                if n == 2:
                    assembled = json.loads(user)["draft"]
                    assert assembled["plan"]["summary"] == "Corrected plan"
                    if "judgment" in parts:
                        assert assembled["headline"] == "Corrected judgment"
            elif kind == "plan":
                if n == 1:
                    body = base["plan"] | {"exits": [dict(kind="target", price=120, sell_pct=33, why="trim")]}
                elif n == 2:
                    assert list(keys) == ["exit_0_basis"]
                    body = {"exit_0_basis": "unknown"}
                elif n == 3:
                    body = base["plan"]
                else:
                    assert n == 4 and not job.research and not job.counsel
                    assert "fixture conflict" in user and "original research memo" in user
                    if revision == "transport":
                        raise LLMError("connection lost")
                    body = {} if revision == "malformed" else base["plan"] | {"summary": "Corrected plan"}
            else:
                body = {k: base[k] for k in keys}
                if kind == "judgment" and kind in parts:
                    if n <= 2:
                        del body["headline"]
                    if n == 4:
                        body["headline"] = "Corrected judgment"
            return Reply(json.dumps(body), tokens=4, memo="original research memo" if job.research else "")

    model = make_llm(Writer("fixture", []))
    monkeypatch.setattr(engine.analyst, "_llm", model)
    engine.settings.update({"analysis": {"web_research": True}})
    try:
        engine.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)
        await engine._analysis_cycle()
        await asyncio.gather(*tuple(engine._tasks))
        assert searched == ["judgment"]
        assert counts["plan"] == 4 and counts["horizon"] == 1
        assert counts["judgment"] == (4 if "judgment" in parts else 1)
        assert counts["review"] == (1 if revision in ("malformed", "transport") else 2)
        latest = engine.store.latest_advisory("NVDA")
        assert (latest["id"] != prior["id"]) == (revision == "ok")
        if revision == "ok":
            assert latest["context"]["draft_check"]["passed"]
        if revision in ("malformed", "still_conflicts"):
            assert any("fixture conflict" in row["message"] for row in engine.store.activity())
        assert bool(engine._outage) == ("NVDA" in engine._queue) == (revision == "transport")
    finally:
        await model.close()


@pytest.mark.parametrize(
    ("mode", "answer", "outcome"),
    [
        ("on", ("review", 0.90, 0.80), "applied"),
        ("on", ("review", 0.89, 0.99), "passed"),
        ("on", ("review", 0.99, 0.79), "passed"),
        ("on", ("defer", 0.99, 0.99), "passed"),
        ("on", None, "unavailable"),
        ("shadow", ("review", 0.99, 0.99), "shadow"),
    ],
)
async def test_jev_can_expedite_a_full_review_after_checkpoints_settle_but_not_override_the_budget(
    engine,
    monkeypatch,
    mode,
    answer,
    outcome,
):
    original, _, _ = await a_plan_for(
        engine, [asking(None, "监管裁决", "监管机构公布结果了吗？", "重新评估", "继续观察")]
    )
    engine.store.mark_step(original["id"], "NVDA", "c1", status="done")
    stamped = parse_iso(original["created_at"]) + timedelta(minutes=1)
    monkeypatch.setattr("advisor.planner.utcnow", lambda: stamped + timedelta(minutes=1))
    story = await a_story(
        engine, "fresh-guidance", "Nvidia cuts full-year guidance", published_at=iso(stamped)
    )
    engine.settings.update(
        {
            "jev": {"enabled": True, "api_key": "test-only", "uses": {"expedite": mode}},
            "analysis": {"daily_deep_limit": 0},
        }
    )
    engine.llm.bearing = {"effect": "none", "event": "", "outcome": "", "reason": "旧闻"}
    calls = []

    async def decide(use, state, questions):
        calls.append((use, state, questions))
        return Asked({"expedite": Choice(*answer, {})}, 15) if answer else None

    monkeypatch.setattr(engine.jev, "ask", decide)
    engine.llm.calls.clear()
    job = {"trigger": "news", "news_ids": [story["id"]], "uncapped": False}
    assert not await engine._called_for("NVDA", job)
    [(use, state, questions)] = calls
    assert use == "expedite" and set(questions) == {"expedite"}
    assert set(state) == {"symbol", "last_review_at", "reports"}
    assert set(state["reports"][0]) == {"title", "summary", "publisher", "published_at"}
    assert engine.store.query(
        "SELECT use, outcome, news_id, symbol FROM jev_decisions WHERE use = 'expedite'"
    ) == [{"use": "expedite", "outcome": outcome, "news_id": story["id"], "symbol": "NVDA"}]
    if outcome == "applied":
        assert not engine.llm.calls and not job["uncapped"]
        assert any("Jev" in row["message"] for row in engine.store.activity(limit=3))
        engine.settings.update({"analysis": {"daily_deep_limit": 60}})
        assert await engine._called_for("NVDA", job)
    else:
        assert engine.llm.calls == ["gate"] and engine.store.news(story["id"])["status"] == "weighed"


@pytest.mark.parametrize("why", ["custom", "awaiting", "old", "future"])
async def test_jev_defers_to_the_plan_for_checkpoints_custom_wording_and_stale_reports(
    engine, monkeypatch, why
):
    checks = (
        [asking(None, "监管裁决", "监管机构公布结果了吗？", "重新评估", "继续观察")]
        if why == "awaiting"
        else []
    )
    original, _, _ = await a_plan_for(engine, checks)
    written = parse_iso(original["created_at"])
    monkeypatch.setattr("advisor.planner.utcnow", lambda: written + timedelta(minutes=2))
    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"screen": "off"}}})
    if why == "custom":
        engine.settings.update({"prompts": {"gate": {"text": "按我的规则重看每份公告"}}})
    elapsed = {"old": 0, "future": 3}.get(why, 1)
    story = await a_story(
        engine,
        "ruling",
        "Nvidia: agency issues decision",
        published_at=iso(written + timedelta(minutes=elapsed)),
    )
    engine.llm.bearing = {"effect": "rethink", "event": "", "outcome": "", "reason": "查原文"}
    asked = []

    async def side(*_):
        # While the plan waits for an event Jev may be asked on the side, for the record alone
        # (``tests/test_decision_triggers.py``); anywhere else here it is not asked at all.
        asked.append(why)
        return Asked({"expedite": Choice("review", 0.99, 0.99, {})}, 15)

    monkeypatch.setattr(engine.jev, "ask", side)
    engine.llm.calls.clear()
    assert (await engine.planner.weigh("NVDA", [story]))["reason"] == "查原文"
    assert engine.llm.calls == ["gate"]  # the gate is never replaced, whatever Jev says
    await asyncio.gather(*engine.planner._observers)
    assert asked == (["awaiting"] if why == "awaiting" else [])
    assert engine.store.query("SELECT outcome, note FROM jev_decisions WHERE use = 'expedite'") == (
        [{"outcome": "shadow", "note": "waiting_event"}] if why == "awaiting" else []
    )


async def test_news_that_does_not_bear_on_the_plan_is_weighed_and_not_analysed(engine: Engine):
    advisory, _, _ = await a_plan_for(engine)
    engine.llm.bearing = {
        "effect": "none",
        "event": "",
        "outcome": "",
        "reason": "这是 11 月 25 日旧闻的重述。",
    }
    judged = await a_story(engine, "old1", "S&P puts Nvidia credit rating on watch negative")
    engine.llm.calls.clear()
    engine._consider(judged)
    assert engine.job_state("NVDA") == "queued"
    await weighed(engine)
    assert engine.llm.calls == ["gate"]  # one quick look, and no analysis
    assert engine.store.latest_advisory("NVDA")["id"] == advisory["id"]
    story = engine.store.news(judged["id"])
    assert (story["status"], story["plan_note"]) == ("weighed", "这是 11 月 25 日旧闻的重述。")
    assert "不改变现有计划" in engine.store.activity(limit=1)[0]["message"]
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])  # what it was weighed against
    assert shown["news"][0]["title"] == "S&P puts Nvidia credit rating on watch negative"
    assert (
        shown["plan"]["steps"][0]["id"] == "b1"
        and shown["advice_in_force"]["headline"] == advisory["headline"]
    )
    listed = engine.store.search_news(symbol="NVDA", limit=5)
    assert listed[0]["plan_note"] == "这是 11 月 25 日旧闻的重述。"  # the news list says why nothing followed
    # The stock's page says the plan was looked at again, when, and why it stands.
    checked = (await engine.stock("NVDA"))["last_check"]
    assert checked["stories"] == 1 and checked["reason"] == "这是 11 月 25 日旧闻的重述。"
    assert checked["at"] >= advisory["created_at"]

    # The same story from another outlet is not news a second time: nothing is queued, nobody is asked.
    retold = engine.newsroom._store_articles(
        [article("old2", "S&P puts Nvidia credit rating on negative watch", publisher="Benzinga")]
    )
    engine._news_arrived(retold)
    assert "NVDA" not in engine._queue and engine.llm.calls == ["gate"]

    # A new fact the plan did not foresee is analysed as before; so is anything when weighing is switched off,
    # or when the quick look fails.
    engine.llm.bearing = {"effect": "rethink", "event": "", "outcome": "", "reason": "公司下调了指引。"}
    engine._consider(await a_story(engine, "new1", "Nvidia cuts full-year revenue guidance"))
    assert len(await settle(engine, "NVDA", 2)) == 2
    engine.llm.bearing = LLMError("model channel is down")
    engine._consider(await a_story(engine, "new2", "Regulators open antitrust probe into Nvidia"))
    assert len(await settle(engine, "NVDA", 3)) == 3
    engine.settings.update({"analysis": {"weigh_news": False}})
    engine.llm.bearing = {"effect": "none", "event": "", "outcome": "", "reason": "不相关。"}
    engine.llm.calls.clear()
    engine._consider(await a_story(engine, "new3", "Nvidia chief executive to step down in March"))
    assert len(await settle(engine, "NVDA", 4)) == 4 and "gate" not in engine.llm.calls


async def test_news_may_say_how_an_awaited_event_turned_out_but_never_sends_an_order(engine: Engine):
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "官方是否确认违规？", "先卖一半", "继续持有", id="e1")
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认，先降一半"}
    broker, desk, watch, first = await a_live_plan(
        engine, checkpoints=[hearing], exits=[sale | {"after": ["e1.a"], "until": []}]
    )
    # Confirmed in advance for that outcome; a model's word may send it; the day's ceiling is reached.
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    engine.settings.update({"analysis": {"daily_deep_limit": 0}})
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    terms = engine.planner.standing_terms("NVDA", "c1", "a")
    prepared = await desk.prepare_standing(watch, half, step_id="c1", branch="a", **terms)
    desk.authorise(watch, prepared["confirmation"])

    engine.llm.bearing = {
        "effect": "outcome",
        "event": "c1",
        "outcome": "a",
        "reason": "商务部公告确认了违规。",
    }
    engine._consider(
        await a_story(engine, "hearing", "Commerce Department confirms Nvidia export violations")
    )
    second = (await settle(engine, "NVDA", 2))[0]  # analysed in full all the same: the plan itself moved

    assert (
        broker.sent == []
    )  # read off the news, ahead of the event's time: the plan moves, no order goes out
    (standing,) = engine.store.standing("NVDA")
    assert standing["status"] == "void" and "从新闻里读出来" in standing["detail"]
    told = next(alert for alert in engine.store.alerts(limit=10) if "新消息显示结果是" in alert["title"])
    assert told["level"] == "urgent" and "听证：新消息显示结果是“是”" in told["title"]
    assert "依据（模型读新闻）：商务部公告确认了违规。" in told["body"] and "按计划：先卖一半" in told["body"]
    assert "现在就该处理：卖出持仓的 50%" in told["body"] and "1 笔订单没有提交" in told["body"]
    judged = engine.store.plan_states(first["id"])["c1"]
    assert (judged["status"], judged["verdict"]["answer"], judged["verdict"]["from"]) == ("due", "a", "news")
    analysed = next(
        prompt
        for prompt in reversed(engine.llm.prompts)
        if prompt.startswith("Material for this analysis:\n")
    )
    assert "计划里的“听证”已有结果：是。商务部公告确认了违规。" in analysed
    assert '"outcome":"a"' in analysed  # and the analyst is shown the plan with what has happened

    # The new plan lists the hearing again, so it inherits its outcome: the sale it calls for is waiting.
    assert second["id"] != first["id"]
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["graph"]["happened"] == ["c1.a"]
    assert [(row["id"], row["status"]) for row in plan["sells"]] == [("r1", "due")]
    assert [row["step"] for row in engine.planner.pending()] == ["r1"]

    # A reading that names something the plan is not waiting for is no outcome: it is looked at in full.
    engine.settings.update({"analysis": {"daily_deep_limit": 60}})
    engine.llm.bearing = {"effect": "outcome", "event": "c7", "outcome": "a", "reason": "读错了事件。"}
    engine._consider(await a_story(engine, "other", "Nvidia announces a surprise accounting restatement"))
    third = (await settle(engine, "NVDA", 3))[0]
    assert third["id"] != second["id"] and broker.sent == []


async def test_what_the_reader_did_about_a_plan_stays_done_when_the_plan_is_issued_again(engine: Engine):
    first, levels, _ = await a_plan_for(engine)
    engine.planner.settle("NVDA", "b1", "done")
    engine.planner.settle("NVDA", "t1", "skipped")
    second = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="manual", news_ids=[])
    assert second["id"] != first["id"] and second["analysis"]["plan"]["entries"][0]["price"] == levels[0]
    states = engine.store.plan_states(second["id"])
    assert {step: row["status"] for step, row in states.items()} == {"b1": "done", "t1": "skipped"}
    plan = engine.planner.view("NVDA", None)
    assert [(entry["id"], entry["status"]) for entry in plan["entries"]] == [
        ("b1", "done"),
        ("b2", "waiting"),
        ("b3", "waiting"),
    ]
    # A plan that moves the tranche has a new step there: nothing is taken to have been done about it.
    engine.llm.reply = planned(levels[0] * 1.05)
    third = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="manual", news_ids=[])
    assert engine.store.plan_states(third["id"]) == {}


async def test_what_an_analysis_cites_can_be_followed_back_to_the_news_and_the_data(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    await engine.research.refresh_quotes(["NVDA"])
    engine.newsroom._store_articles(
        [article("b1", "Nvidia chips found pledged in Shanghai filings", publisher="Bloomberg")]
    )
    (story,) = engine.store.search_news(symbol="NVDA", limit=5)
    engine.llm.reply = analysis(
        headline="继续持有，等听证过后再加仓 [d:market]",
        summary=f"彭博 11 月 28 日报道的上海抵押文件只是线索 [n{story['id']}]；估值不贵【d:valuation】，"
        "出口许可没有变化 [r1]，另有一条看不到出处的说法 [n999999]。",
        action={"holders": f"继续持有 [n{story['id']}]", "non_holders": "听证后再买", "entry_low": 100.0}
        | {"entry_high": 110.0, "invalidation_price": 90.0},
    )
    advisory = await engine.analyst.analyse(
        engine.store.watch("NVDA"), trigger="news", news_ids=[story["id"]]
    )
    ref = f"n{story['id']}"
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert shown["trigger_news"][0]["ref"] == ref  # the analyst is given a name for every item it may cite

    text, context = advisory["analysis"], advisory["context"]
    assert text["summary"] == (
        f"彭博 11 月 28 日报道的上海抵押文件只是线索[{ref}]；估值不贵[d:valuation]，"
        "出口许可没有变化[r1]，另有一条看不到出处的说法。"
    )
    assert text["headline"] == "继续持有，等听证过后再加仓" == advisory["headline"]
    assert set(context["sources"]) == {ref, "d:valuation", "r1"}
    assert context["sources"][ref] == {
        "kind": "news",
        "id": story["id"],
        "title": "Nvidia chips found pledged in Shanghai filings",
        "publisher": "Bloomberg",
        "published_at": story["published_at"],
        "url": "https://example.com/b1",
    }
    assert context["sources"]["r1"]["url"] == "https://example.com/pr"  # what the analyst found on the web
    assert context["sources"]["d:valuation"]["label"] == "估值"
    # The numbers as the analyst saw them are kept, so "which figure?" has an answer later.
    assert {"market", "valuation", "fundamentals"} <= set(context["evidence"])
    assert context["evidence"]["market"]["price"] == advisory["price"]

    # A push message and a conversation are plain text: the marks stay on the page.
    await engine._alert_for_advisory(advisory, engine.store.watch("NVDA"))
    assert "[" not in engine.store.alerts(limit=1)[0]["body"].replace("[测试]", "")
    engine.discuss("NVDA", "ask", "抵押文件是什么意思？")
    await asyncio.gather(*list(engine._tasks))
    told = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])["your_advice"]
    assert "[" not in told["summary"] and "上海抵押文件只是线索" in told["summary"]
    assert engine.dossier.view("NVDA")["brief"] == "设计并销售 AI 芯片，数据中心业务占收入大头。"


async def test_a_fact_found_on_the_web_shows_the_passage_the_researcher_copied(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    await engine.research.refresh_quotes(["NVDA"])
    release = {"claim": "公司公告确认了回购计划", "source": "公司公告", "url": "https://example.com/pr"}
    said = "The Board approved an additional $50 billion share repurchase authorization."
    rumour = {"claim": "竞争对手将降价", "source": "某论坛", "url": "", "quote": "Rivals will halve prices."}
    engine.llm.memo = "\n\n查证备忘如下。\n" + json.dumps({"findings": [release | {"quote": said}]})
    engine.llm.reply = analysis(
        summary="回购计划是真的 [r1]，降价的说法查无实据 [r2]。", research=[release | {"quote": said}, rumour]
    )
    advisory = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="manual", news_ids=[])
    sources = advisory["context"]["sources"]
    assert sources["r1"]["quote_status"] == "memo" and sources["r2"]["quote_status"] == "mismatch"
    assert advisory["analysis"]["model_conviction"] == engine.llm.reply.conviction
    assert sources["r1"]["quote"] == said  # the drawer shows the words the researcher copied from the page
    assert sources["r2"]["quote"] == ""  # a passage the research never carried was read by no one
    assert [finding["quote"] for finding in advisory["analysis"]["research"]] == [said, ""]


async def test_a_plans_source_marks_stay_on_the_plan_card(engine: Engine):
    """A tranche may say where its price comes from. What is made from the plan's words is plain text."""
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    engine.research.holdings.pop("NVDA")  # a reader with nothing yet: every tranche drafts an order
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ)
    event = asking(f"{due:%Y-%m-%d %H:%M}", "财报后", "指引是否上调？", "继续 [d:market]", "减半")
    event["outcomes"][0]["evidence"] = "本季与下季均达标"
    engine.llm.reply = planned(
        engine.research.quote("NVDA")["price"],
        [event],
        mark=" [d:market]",
    )
    advisory = await engine.analyst.analyse(
        engine.store.watch("NVDA"), trigger="manual", news_ids=[], availability=engine.planner.availability()
    )

    card = engine.planner.view("NVDA", None)
    assert card["summary"] == "分三批建仓，跌破止损离场[d:market]"  # on the card it opens the chart
    assert card["entries"][0]["why"] == "支撑位[d:market]"
    assert advisory["context"]["sources"]["d:market"]["label"] == "行情与走势"

    assert card["entries"][0]["order"]["basis"][1] == "选这个价位的理由：支撑位"  # the ticket explains itself
    assert card["versions"][0]["summary"] == "分三批建仓，跌破止损离场"  # the list of editions
    assert (
        card["checkpoints"][0]["outcomes"][0]["then"] == "继续[d:market]"
    )  # what an outcome asks for may say why
    await engine.planner._judge(advisory, advisory["analysis"]["plan"], card["checkpoints"][0])
    told = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])  # and what a checkpoint's judge is told
    assert told["checkpoint"]["outcomes"][0]["evidence"] == "本季与下季均达标"
    assert (
        told["plan_summary"] == "分三批建仓，跌破止损离场"
        and "[" not in told["advice_when_planned"]["summary"]
        and [row["then"] for row in told["checkpoint"]["outcomes"]] == ["继续", "减半"]
    )


def test_an_alert_is_read_once_it_has_been_put_in_front_of_the_reader(tmp_path, monkeypatch):
    with TestClient(create_app(config(tmp_path))) as client:
        store = client.app.state.engine.store
        frames = []
        monkeypatch.setattr(
            client.app.state.engine.hub, "publish", lambda kind, data: frames.append((kind, data))
        )
        for symbol in ("NVDA", "NVDA", "AMD", None):
            store.add_alert(
                {"created_at": iso(utcnow()), "level": "notice", "symbol": symbol, "title": "t", "body": "b"}
            )
        listed = client.get("/api/alerts").json()
        assert listed["unread"] == 4 and all(alert["read_at"] is None for alert in listed["items"])
        newest = listed["items"][0]["id"]  # the digest, which is about no stock in particular

        # The stock's own page: everything said about that stock has now been seen, and nothing else.
        assert client.post("/api/alerts/read", json={"symbol": "nvda"}).json() == {"unread": 2}
        # The alerts page: what it lists is read as it is listed, by id, without waiting for anything.
        assert client.post("/api/alerts/read", json={"ids": [newest]}).json() == {"unread": 1}
        read = {alert["id"]: alert["read_at"] for alert in client.get("/api/alerts").json()["items"]}
        assert sum(stamp is None for stamp in read.values()) == 1
        first_read_at = read[newest]
        assert client.post("/api/alerts/read", json={"ids": [newest]}).json() == {"unread": 1}
        assert (
            client.get("/api/alerts").json()["items"][0]["read_at"] == first_read_at
        )  # read once, not re-stamped
        assert client.post("/api/alerts/read", json={}).json() == {"unread": 0}  # "mark all as read"
        assert [data for kind, data in frames if kind == "alerts-read"] == [
            {"unread": n} for n in (2, 1, 1, 0)
        ]


def test_the_plan_and_the_discussion_over_the_api(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        client.app.state.engine.store.add_watch("NVDA", "NVIDIA CORP", None)
        client.app.state.engine.llm = unconfigured = FakeLLM()  # as on a machine with no model channel
        unconfigured.ready = False
        meta = client.get("/api/meta").json()
        assert (
            set(meta["plan"]["availability"]) == {"anytime", "scheduled"}
            and "challenge" in meta["discussion_kinds"]
        )
        assert client.get("/api/settings").json()["plan"]["checkpoint_mode"] == "both"
        for nonsense in (
            {"availability": "whenever"},
            {"act_time": "half past three"},
            {"act_days": []},
            {"lead_minutes": 0},
            {"judge_by": "coin"},
        ):
            assert client.put("/api/settings", json={"plan": nonsense}).status_code == 400
        hours = {
            "availability": "scheduled",
            "act_days": ["tue", "thu"],
            "act_time": "12:30",
            "lead_minutes": 20,
        }
        saved = client.put("/api/settings", json={"plan": hours}).json()["plan"]
        assert {key: saved[key] for key in hours} == hours
        assert "at 12:30 every Tuesday, Thursday" in client.app.state.engine.planner.availability()

        assert client.get("/api/stocks/NVDA").json()["plan"] is None  # no analysis yet, so no plan
        assert client.post("/api/stocks/NVDA/plan/steps/b1", json={"status": "done"}).status_code == 404
        assert client.get("/api/overview").json()["plan"] == []
        nothing_said = {"thread": 0, "messages": [], "threads": [], "ready": False}
        assert client.get("/api/stocks/NVDA/discussion").json() == nothing_said
        asked = client.post("/api/stocks/NVDA/discussion", json={"kind": "ask", "text": "为什么？"})
        assert asked.status_code == 409  # no model channel: said so, instead of a question nobody answers
        assert client.post("/api/stocks/NVDA/discussion/1/reanalyse").status_code == 409
        # One conversation is asked for, and deleted, by its number; the other stays.
        store = client.app.state.engine.store
        for thread, text in ((1, "止损为什么在这里？"), (2, "财报是哪天？")):
            store.add_discussion(
                {"symbol": "NVDA", "thread": thread, "role": "reader", "kind": "ask", "text": text}
            )
        latest = client.get("/api/stocks/NVDA/discussion").json()
        assert (latest["thread"], [row["thread"] for row in latest["threads"]]) == (2, [2, 1])
        earlier = client.get("/api/stocks/NVDA/discussion?thread=1").json()
        assert [row["text"] for row in earlier["messages"]] == ["止损为什么在这里？"]
        left = client.delete("/api/stocks/NVDA/discussion/2").json()
        assert (left["thread"], [row["title"] for row in left["threads"]]) == (1, ["止损为什么在这里？"])

        # Orders, together or in advance, are refused like any other while nothing is connected.
        buy = {"side": "buy", "type": "limit", "shares": 1, "limit_price": 10, "time_in_force": "gtc"}
        together = client.post("/api/stocks/NVDA/plan/orders/confirmation", json={"tickets": [buy, buy]})
        assert together.status_code == 403 and "演示模式" in together.json()["detail"]
        answer = {"confirmation": "advisor-x", "confirmed": True}
        assert client.post("/api/stocks/NVDA/plan/orders", json=answer).status_code == 403
        assert client.post("/api/stocks/NVDA/plan/orders", json={"confirmation": "x"}).status_code == 400
        later = {"step": "b1", "branch": "due", "ticket": buy}
        assert client.post("/api/stocks/NVDA/standing/confirmation", json=later).status_code == 400  # no plan
        assert client.post("/api/stocks/NVDA/standing", json=answer).status_code == 403
        assert client.get("/api/stocks/NVDA/standing").json() == []
        assert client.delete("/api/stocks/NVDA/standing/1").status_code == 404
        assert client.put("/api/settings", json={"trading": {"standing_days": 400}}).status_code == 400
        assert client.app.state.engine.planner.execute is not None  # the desk hears when a step is due


class AlpacaApi:
    """Alpaca's HTTP API as its documentation describes it: enough of it to carry an order end to end.

    Numbers travel as strings, a simple order has ``legs: null`` and an empty ``order_class``, the
    exits of a bracket are orders of their own, a holding's two exits sent as one order ("oco") are
    the take-profit with the stop-loss as its leg - which, held, is not listed by itself (so the
    paper API answered on 2026-12-01) - and an unknown client order id is a 404.
    """

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.received: list[dict] = []  # the body of every order request, as it arrived
        self.calls: list[tuple[str, str]] = []
        self.next_post = "accept"  # or: "lose the answer", "busy", "refuse"
        self.available = "40"
        self.visible = True  # whether a lookup can see what has arrived

    def _order(self, body: dict) -> dict:
        def exit_leg(kind: str, prices: dict) -> dict:
            return self._row(body, type=kind, side="sell", status="held", legs=None, **prices)

        if body.get("order_class") == "oco":  # no entry: the take-profit is the order itself
            target = {"limit_price": body["take_profit"]["limit_price"]}
            stop = exit_leg("stop", {"stop_price": body["stop_loss"]["stop_price"]})
            return self._row(body, client_order_id=body["client_order_id"], legs=[stop], **target)
        legs = []
        if "take_profit" in body:
            legs.append(exit_leg("limit", {"limit_price": body["take_profit"]["limit_price"]}))
        if "stop_loss" in body:
            legs.append(exit_leg("stop", {"stop_price": body["stop_loss"]["stop_price"]}))
        return self._row(body, client_order_id=body["client_order_id"], legs=legs or None)

    @staticmethod
    def _row(body: dict, **fields: Any) -> dict:
        kind = fields.get("type", body["type"])
        return {
            "id": str(uuid.uuid4()),
            "client_order_id": str(uuid.uuid4()),
            "symbol": body["symbol"],
            "asset_class": "us_equity",
            "qty": body["qty"],
            "filled_qty": "0",
            "side": body["side"],
            "type": kind,
            "order_type": kind,
            "time_in_force": body["time_in_force"],
            "limit_price": body.get("limit_price") if "type" not in fields else None,
            "stop_price": body.get("stop_price") if "type" not in fields else None,
            "status": "accepted",
            "extended_hours": bool(body.get("extended_hours", False)),
            "order_class": body.get("order_class", ""),
            "submitted_at": iso(utcnow()),
            "created_at": iso(utcnow()),
        } | fields

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path, query = request.url.host, request.url.path, request.url.params
        self.calls.append((request.method, path))
        assert host in ("paper-api.alpaca.markets", "data.alpaca.markets"), host  # never the live API
        assert request.headers["APCA-API-KEY-ID"] == "PKTEST"
        now = iso(utcnow())
        if path == "/v2/stocks/snapshots":
            bar = {"o": 99.0, "h": 101.0, "l": 98.5, "c": 100.0, "v": 1_000_000, "t": now}
            snapshot = {
                "latestTrade": {"p": 100.0, "t": now},
                "latestQuote": {"bp": 99.98, "ap": 100.02, "t": now},
                "dailyBar": bar,
                "prevDailyBar": {**bar, "c": 99.0},
            }
            return httpx.Response(200, json={symbol: snapshot for symbol in query["symbols"].split(",")})
        if path == "/v2/account":
            account = {"id": "e6fe16f3-64a4-4921-8928-cadf02f92f98", "account_number": "PA3T1KXK7Q2P"}
            balances = {"equity": "100000", "last_equity": "99000", "cash": "60000", "buying_power": "120000"}
            return httpx.Response(200, json={**account, **balances, "currency": "USD", "status": "ACTIVE"})
        if path == "/v2/positions":
            held = {"symbol": "NVDA", "asset_class": "us_equity", "side": "long", "qty": "40"}
            worth = {"avg_entry_price": "95", "current_price": "100", "market_value": "4000"}
            change = {"unrealized_pl": "200", "unrealized_plpc": "0.0526", "change_today": "0.0101"}
            return httpx.Response(200, json=[{**held, **worth, **change, "qty_available": self.available}])
        if path == "/v2/clock":
            return httpx.Response(200, json={"timestamp": now, "is_open": True, "next_open": now})
        if path == "/v2/orders:by_client_order_id":
            wanted = query["client_order_id"]
            found = [order for order in self.orders.values() if order["client_order_id"] == wanted]
            if found and self.visible:
                return httpx.Response(200, json=found[0])
            return httpx.Response(404, json={"code": 40410000, "message": "order not found"})
        if path == "/v2/orders" and request.method == "GET":
            # One stock's orders in shares, or every open order: where its option orders are looked for.
            assert (query["status"], query.get("symbols", "NVDA")) == ("open", "NVDA")
            entries = list(self.orders.values())
            if "nested" in query:
                return httpx.Response(200, json=entries)
            flat = [
                row
                for entry in entries
                for row in (
                    {**entry, "legs": None},
                    *(() if entry["order_class"] == "oco" else entry["legs"] or ()),
                )
            ]
            return httpx.Response(200, json=flat)
        if path == "/v2/orders" and request.method == "POST":
            body = json.loads(request.content)
            self.received.append(body)
            outcome, self.next_post = self.next_post, "accept"
            if outcome == "refuse":
                return httpx.Response(403, json={"code": 40310000, "message": "insufficient buying power"})
            if outcome == "busy":
                return httpx.Response(503, text="upstream connect error")
            order = self._order(body)
            self.orders[order["id"]] = order
            if outcome == "lose the answer":
                raise httpx.ReadTimeout("no answer in time")
            return httpx.Response(200, json=order)
        if request.method == "DELETE" and path.startswith("/v2/orders/"):
            self.orders.pop(path.rsplit("/", 1)[1])
            return httpx.Response(204)
        return httpx.Response(404, json={"message": "not found"})


async def test_an_order_travels_the_whole_way_through_the_real_adapter(engine: Engine):
    """The desk and the Alpaca adapter together, against the API's documented shapes.

    The stand-in broker of the other tests speaks the adapter's own dictionaries; this one makes
    sure that what the adapter really returns is what the desk expects, request for request.
    """
    api = AlpacaApi()
    alpaca = Alpaca(Http("test-agent", transport=httpx.MockTransport(api)), "PKTEST", "secret")
    desk, _, watch = await trading_desk(engine, alpaca)
    ticket = {"side": "buy", "type": "limit", "shares": 10, "limit_price": 100.0, "time_in_force": "gtc"}
    guarded = {**ticket, "take_profit": 110.0, "stop_loss": 95.0}

    prepared = await desk.prepare(watch, guarded)
    assert (prepared["paper"], prepared["account"]) == (True, "XK7Q2P")  # the end of the account number
    assert (prepared["notional"], prepared["weight_after_pct"]) == (1000.0, 5.0)  # 4,000 held + 1,000
    assert len(prepared["cautions"]) == 1 and "止损只在常规交易时段触发" in prepared["cautions"][0]
    assert api.received == []  # reads only, so far

    placed = await desk.submit(watch, prepared["confirmation"])
    assert api.received == [
        {
            "symbol": "NVDA",
            "side": "buy",
            "type": "limit",
            "qty": "10",
            "time_in_force": "gtc",
            "limit_price": "100.00",
            "order_class": "bracket",
            "take_profit": {"limit_price": "110.00"},
            "stop_loss": {"stop_price": "95.00"},
            "client_order_id": prepared["confirmation"],
        }
    ]
    assert (placed["status"], placed["shares"], len(placed["legs"])) == ("accepted", 10.0, 2)
    record = engine.store.order(prepared["confirmation"])
    assert (record["status"], record["broker_order_id"], record["paper"]) == ("submitted", placed["id"], 1)
    assert record["account_id"] == "e6fe16f3-64a4-4921-8928-cadf02f92f98"

    listed = await desk.orders("NVDA")
    (working,) = listed["working"]  # the entry once, its two exits nested under it and not repeated
    assert (working["id"], working["order_class"], working["limit_price"]) == (placed["id"], "bracket", 100.0)
    assert [(leg["type"], leg["limit_price"], leg["stop_price"]) for leg in working["legs"]] == [
        ("limit", 110.0, None),
        ("stop", None, 95.0),
    ]
    assert listed["unreadable"] is False and listed["history"][0]["status"] == "submitted"
    assert (
        "有 1 笔方向、类型、数量和价格相同，其中 1 笔可能与本单重复"
        in (await desk.prepare(watch, guarded))["cautions"][0]
    )

    # A sale is held to the broker's own count of what is free.
    api.available = "25"
    sale = {"side": "sell", "type": "limit", "shares": 26, "limit_price": 101.0, "time_in_force": "day"}
    with pytest.raises(TradingRefused, match="15 股已被未成交的卖单占用"):
        await desk.prepare(watch, sale)
    assert (await desk.prepare(watch, {**sale, "shares": 25}))["sellable"] == 25

    await desk.cancel(placed["id"])
    assert api.calls[-1] == ("DELETE", f"/v2/orders/{placed['id']}") and api.orders == {}

    # The order arrives but its answer is lost: it is found by its id, not sent again.
    api.next_post = "lose the answer"
    prepared = await desk.prepare(watch, ticket)
    found = await desk.submit(watch, prepared["confirmation"])
    assert found["client_order_id"] == prepared["confirmation"] and len(api.received) == 2
    assert engine.store.order(prepared["confirmation"])["status"] == "submitted"
    await desk.cancel(found["id"])

    # ...and when the broker cannot show it yet, nobody claims to know.
    api.next_post, api.visible = "lose the answer", False
    prepared = await desk.prepare(watch, {**ticket, "shares": 11})
    with pytest.raises(TradingRefused, match="不要重新提交") as unknown:
        await desk.submit(watch, prepared["confirmation"])
    assert unknown.value.status == 504 and engine.store.order(prepared["confirmation"])["status"] == "unknown"
    with pytest.raises(TradingRefused, match="结果未知"):
        await desk.prepare(watch, ticket)
    api.visible = True  # a little later it is there after all
    assert (await desk.orders("NVDA"))["unsettled"] == []
    assert engine.store.order(prepared["confirmation"])["status"] == "submitted" and len(api.received) == 3

    # A gateway that gave up, with nothing to be found: unknown, until the reader has checked.
    api.next_post = "busy"
    prepared = await desk.prepare(watch, {**ticket, "shares": 12})
    with pytest.raises(TradingRefused, match="不要重新提交"):
        await desk.submit(watch, prepared["confirmation"])
    await desk.dismiss("NVDA", prepared["confirmation"])
    assert engine.store.order(prepared["confirmation"])["status"] == "dismissed"

    # The broker says no in so many words: nothing was placed, and its reason reaches the reader.
    api.next_post = "refuse"
    prepared = await desk.prepare(watch, {**ticket, "shares": 13})
    with pytest.raises(TradingRefused, match="insufficient buying power") as refused:
        await desk.submit(watch, prepared["confirmation"])
    assert (
        refused.value.status == 502 and engine.store.order(prepared["confirmation"])["status"] == "rejected"
    )
    assert [method for method, _ in api.calls].count("POST") == 5 == len(api.received)  # one request each


async def test_a_holdings_target_and_stop_travel_through_the_real_adapter_as_one_order(engine: Engine):
    """The pair of exits end to end: the ticket, the desk, the Alpaca adapter, the API's documented shapes."""
    api = AlpacaApi()
    alpaca = Alpaca(Http("test-agent", transport=httpx.MockTransport(api)), "PKTEST", "secret")
    desk, _, watch = await trading_desk(engine, alpaca)
    pair = {"side": "sell", "type": "limit", "shares": 40, "limit_price": 110.0, "time_in_force": "gtc"}
    pair |= {"stop_loss": 95.0}

    prepared = await desk.prepare(watch, pair)
    assert prepared["summary"] == "卖出 NVDA 40 股 止盈 110.00 止损 95.00（成交一头，另一头撤销） 撤销前有效"
    assert api.received == []  # reads only, so far
    placed = await desk.submit(watch, prepared["confirmation"])
    assert api.received == [
        {
            "symbol": "NVDA",
            "side": "sell",
            "type": "limit",
            "qty": "40",
            "time_in_force": "gtc",
            "order_class": "oco",
            "take_profit": {"limit_price": "110.00"},
            "stop_loss": {"stop_price": "95.00"},
            "client_order_id": prepared["confirmation"],
        }
    ]
    assert (placed["order_class"], placed["limit_price"], len(placed["legs"])) == ("oco", 110.0, 1)
    assert engine.store.order(prepared["confirmation"])["status"] == "submitted"

    (working,) = (await desk.orders("NVDA"))["working"]  # one order: the target, the stop nested under it
    assert (working["id"], working["type"], working["limit_price"]) == (placed["id"], "limit", 110.0)
    (leg,) = working["legs"]
    assert (leg["type"], leg["stop_price"], leg["status"], leg["order_class"]) == (
        "stop",
        95.0,
        "held",
        "oco",
    )
    # Its shares are spoken for: Alpaca counts none as free, and no second sale is put to it.
    api.available = "0"
    with pytest.raises(TradingRefused, match="40 股已被未成交的卖单占用"):
        await desk.prepare(watch, pair)
    await desk.cancel(placed["id"])
    assert api.calls[-1] == ("DELETE", f"/v2/orders/{placed['id']}") and api.orders == {}


def test_nothing_that_runs_in_the_background_can_place_an_order():
    package = Path(__file__).resolve().parent.parent / "advisor"
    watchers = ("engine", "analyst", "newsroom", "research", "notify", "llm", "dossier", "opencodex")
    talkers = ("discussion", "assistant", "toolserver")  # whatever a model's words pass through
    intraday = (
        "intraday",
        "intraday_agents",
        "intraday_portfolio",
        "portfolio",
        "portfolio_feed",
        "portfolio_rules",
    )
    reviews = (
        "checkpoint_reviews",
        "checkpoint_evidence",
        "closing_stop",
        "plan_facts",
        "price_asks",
        "position_reviews",
        "call_source",
        "sources/stockanalysis",
    )
    events = ("event_monitor", "event_checks", "event_view", "event_moves", "event_meter", "event_sources")
    others = ("planner", "uses", "connections")
    for module in (*watchers, *others, *intraday, *talkers, *reviews, *events):
        source = (package / f"{module}.py").read_text()
        for forbidden in (
            "submit_order",
            "submit_option_order",
            "replace_order",
            "cancel_order",
            "from .trading",
            "Desk(",
        ):
            assert forbidden not in source, f"{module}.py must not be able to trade ({forbidden})"


def option_contract(kind: str, strike: float, days: int = 10) -> str:
    """A standard contract on NVDA that is still some days from expiring, whatever day the tests run."""
    return f"NVDA{market_day() + timedelta(days=days):%y%m%d}{kind[0].upper()}{int(strike * 1000):08d}"


PUT, LOW_PUT, CALL = option_contract("put", 100), option_contract("put", 90), option_contract("call", 125)


def option_leg(contract: str, side: str, intent: str = "open") -> dict[str, str]:
    return {"contract": contract, "side": side, "intent": intent}


def option_held(contract: str, contracts: float) -> dict[str, Any]:
    """One option position as a broker lists it: what the contract is, and how many (negative: sold)."""
    return contract_terms(contract) | {"contract": contract, "contracts": contracts}


TWO_PUTS = {"legs": [option_leg(PUT, "buy")], "contracts": 2, "limit_price": 3.10}


class OptionBroker(Broker):
    """The stand-in broker for an account that may trade options: 280 shares, quotes for three
    contracts, what it holds of them and what is still working, and orders in them taken like any other."""

    def __init__(self, account_id: str = "acct-paper-1") -> None:
        super().__init__(account_id)
        self.shares["NVDA"] = 280.0
        self.level, self.option_power = 3, 20_000.0
        self.books = {
            PUT: {"bid": 2.90, "ask": 3.10},
            LOW_PUT: {"bid": 0.95, "ask": 1.05},
            CALL: {"bid": 1.50, "ask": 1.70},
        }
        self.options: list[dict] = []
        self.option_working: list[dict] = []
        self.option_sent: list[dict] = []

    async def account(self) -> dict:
        options = {"options_level": self.level, "options_buying_power": self.option_power}
        return {**await super().account(), **options}

    def held_options(self) -> list[dict]:
        return list(self.options)

    async def open_option_orders(self, underlying: str) -> list[dict]:
        return [order for order in self.option_working if order["underlying"] == underlying]

    async def option_quotes(self, contracts: list[str]) -> dict:
        return {contract: self.books[contract] for contract in contracts if contract in self.books}

    async def submit_option_order(self, request: dict) -> dict:
        failure, self.failure = self.failure, None
        if failure is not None and not self.arrives_anyway:
            raise failure
        self.option_sent.append(request)
        order = {"id": f"option-{len(self.option_sent)}", "status": "accepted"}
        self.known[request["client_order_id"]] = order
        if failure is not None:
            raise failure
        return order


async def test_an_option_order_leaves_only_on_its_own_switch_and_only_as_the_reader_confirmed_it(
    engine: Engine,
):
    broker = OptionBroker()
    desk, _, watch = await trading_desk(engine, broker)
    # The switch for orders does not cover options: they have one of their own, off until asked for.
    assert (desk.state()["enabled"], desk.state()["options"]) == (True, False)
    with pytest.raises(TradingRefused, match="提交期权委托") as refused:
        await desk.prepare_option(watch, TWO_PUTS)
    assert refused.value.status == 403
    engine.settings.update({"trading": {"options": True}})
    assert desk.state()["options"] and desk.state()["options_reason"] is None

    shown = await desk.prepare_option(watch, TWO_PUTS)
    assert shown["summary"].startswith("买入 2 张 NVDA") and "限价 3.10，当日有效" in shown["summary"]
    assert (shown["cash"], shown["paper"], shown["account"]) == (-620.0, True, "aper-1")
    assert any("权利金是保护的成本" in caution for caution in shown["cautions"])
    assert "当日有效" in shown["cautions"][-1]
    assert broker.option_sent == [] and engine.store.order(shown["confirmation"]) is None  # nothing yet

    placed = await desk.submit_option(watch, shown["confirmation"])
    (sent,) = broker.option_sent
    assert sent["client_order_id"] == shown["confirmation"] == placed["client_order_id"]
    assert (sent["underlying"], sent["use"], sent["qty"], sent["type"]) == (
        "NVDA",
        "protective_put",
        "2",
        "limit",
    )
    assert (sent["limit_price"], sent["time_in_force"]) == ("3.10", "day")
    assert [(leg["contract"], leg["side"], leg["intent"]) for leg in sent["legs"]] == [(PUT, "buy", "open")]
    record = engine.store.order(shown["confirmation"])
    assert (record["symbol"], record["status"], record["broker_order_id"]) == (
        "NVDA",
        "submitted",
        "option-1",
    )
    # The same confirmation again is answered from the record: one order, however often it is clicked.
    assert (await desk.submit_option(watch, shown["confirmation"]))["id"] == "option-1"
    assert len(broker.option_sent) == 1 and broker.sent == []  # and never an order in shares
    listed = await desk.orders("NVDA")
    assert listed["history"][0]["summary"] == shown["summary"]

    # A confirmation belongs to the kind of order it was given for.
    again = await desk.prepare_option(watch, TWO_PUTS | {"contracts": 1})
    with pytest.raises(TradingRefused):
        await desk.submit(watch, again["confirmation"])
    # Switched off between the preview and the click: nothing goes.
    held = await desk.prepare_option(watch, TWO_PUTS | {"contracts": 1})
    engine.settings.update({"trading": {"options": False}})
    with pytest.raises(TradingRefused, match="提交期权委托"):
        await desk.submit_option(watch, held["confirmation"])
    assert len(broker.option_sent) == 1

    # A broker with no way to take such an order is never offered one, and says so.
    plain = Broker()
    engine.settings.update({"trading": {"options": True}})
    connect(engine, plain)
    await engine.research.refresh_portfolio()
    engine.settings.update({"trading": {"enabled": True}})
    assert "不能从看板下期权单" in desk.state()["options_reason"]
    with pytest.raises(TradingRefused, match="不能从看板下期权单"):
        await desk.prepare_option(watch, TWO_PUTS)


async def test_an_option_order_is_checked_again_as_it_leaves_and_an_unanswered_one_blocks_the_stock(
    engine: Engine,
):
    broker = OptionBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.settings.update({"trading": {"options": True}})
    call = {"legs": [option_leg(CALL, "sell")], "contracts": 2, "limit_price": 1.50}

    # Between the preview and the click the shares were promised elsewhere: the order is not sent.
    shown = await desk.prepare_option(watch, call)
    assert any("卖不出去" in caution for caution in shown["cautions"])
    broker.available["NVDA"] = 100.0
    with pytest.raises(TradingRefused, match="最多卖 1 张"):
        await desk.submit_option(watch, shown["confirmation"])
    assert broker.option_sent == [] and engine.store.order(shown["confirmation"]) is None
    broker.available.clear()

    # The quote moved away from the limit the reader confirmed: the same.
    shown = await desk.prepare_option(watch, call)
    broker.books[CALL] = {"bid": 2.40, "ask": 2.60}
    with pytest.raises(TradingRefused, match="低太多"):
        await desk.submit_option(watch, shown["confirmation"])
    broker.books[CALL] = {"bid": 1.50, "ask": 1.70}

    # The account behind the keys changed: a confirmation given for another account is void.
    shown = await desk.prepare_option(watch, call)
    broker.account_id = "acct-paper-2"
    with pytest.raises(TradingRefused) as changed:
        await desk.submit_option(watch, shown["confirmation"])
    assert changed.value.status == 409 and broker.option_sent == []
    broker.account_id = "acct-paper-1"
    await engine.research.refresh_portfolio()

    # No answer: the order may be there. It is never offered again, and the stock takes no order of
    # either kind until it is found or the reader has checked.
    shown = await desk.prepare_option(watch, call)
    broker.failure = NO_ANSWER
    with pytest.raises(TradingRefused, match="不要重新提交") as unanswered:
        await desk.submit_option(watch, shown["confirmation"])
    assert unanswered.value.status == 504
    assert engine.store.order(shown["confirmation"])["status"] == "unknown" and broker.option_sent == []
    for attempt in (desk.prepare_option(watch, call), desk.prepare(watch, BUY)):
        with pytest.raises(TradingRefused, match="结果未知"):
            await attempt
    with pytest.raises(TradingRefused, match="不要重新提交"):
        await desk.submit_option(watch, shown["confirmation"])  # the same click again sends nothing
    assert broker.option_sent == []
    await desk.dismiss("NVDA", shown["confirmation"])  # looked up once more, then the reader's word
    assert (await desk.prepare_option(watch, call))["cash"] == 300.0


async def test_shares_under_a_call_are_not_sold_from_under_it_and_what_is_working_counts(engine: Engine):
    broker = OptionBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.settings.update({"trading": {"options": True, "max_order_pct": 100.0}})
    sale = {"side": "sell", "type": "limit", "shares": 200, "limit_price": 100.0, "time_in_force": "day"}

    # A call sold against a hundred of the 280 shares: those hundred cannot be sold from here, and
    # this broker gives no count of its own, so the desk keeps one.
    broker.options = [option_held(CALL, -1.0)]
    with pytest.raises(TradingRefused, match="100 股担保着卖出的看涨期权"):
        await desk.prepare(watch, sale)
    assert (await desk.prepare(watch, sale | {"shares": 180}))["sellable"] == 180
    # ...and an order to sell another call takes its shares while it is only resting.
    resting_leg = {"contract": CALL, "kind": "call", "strike": 125.0, "expiry": "", "side": "sell"}
    resting = {"id": "resting-1", "underlying": "NVDA", "status": "new", "contracts": 1.0, "filled": 0.0}
    resting |= {"limit_price": 4.0, "legs": [resting_leg | {"intent": "open"}]}
    broker.option_working = [resting]
    one_more = {"legs": [option_leg(CALL, "sell")], "contracts": 1, "limit_price": 1.50}
    with pytest.raises(TradingRefused, match="没有被占用的持仓是 80 股"):
        await desk.prepare_option(watch, one_more)
    listed = await desk.orders("NVDA")
    assert listed["options"][0]["id"] == "resting-1" and listed["options"][0]["summary"].startswith(
        "卖出 1 张"
    )
    assert listed["working"] == []  # an order in options is never taken for an order in shares

    # Where the broker does count what is free, its count is the one that holds.
    broker.option_working, broker.available["NVDA"] = [], 180.0
    shown = await desk.prepare_option(watch, one_more)
    assert any("同样合约" not in caution for caution in shown["cautions"])
    broker.available["NVDA"] = 60.0
    with pytest.raises(TradingRefused, match="最多卖 0 张"):
        await desk.prepare_option(watch, one_more)

    # The puts already held count against how many more may be bought, and only what is held is closed.
    broker.options = [option_held(PUT, 2.0)]
    with pytest.raises(TradingRefused, match="最多保 2 张"):
        await desk.prepare_option(watch, TWO_PUTS | {"contracts": 1})
    closing_sale = {"legs": [option_leg(PUT, "sell", "close")], "contracts": 2, "limit_price": 2.90}
    assert (await desk.prepare_option(watch, closing_sale))["cash"] == 580.0
    with pytest.raises(TradingRefused, match="2 张可平"):
        await desk.prepare_option(watch, closing_sale | {"contracts": 3})

    # An order in options is confirmed at the moment and in no other way: never in advance.
    engine.settings.update({"trading": {"standing": True}})
    with pytest.raises(TradingRefused, match="预授权的订单只能是"):
        await desk.prepare_standing(
            watch, TWO_PUTS, advisory_id=1, step_id="t1", branch="due", condition="到价"
        )


async def test_what_a_holding_risks_and_the_uses_of_options_reach_the_analyst_and_the_plan_card(
    engine: Engine,
):
    _, _, stop = await a_plan_for(engine)
    price = engine.research.quote("NVDA")["price"]
    held = engine.research.position(engine.store.watch("NVDA"), price)["shares"]
    equity = engine.research.account["equity"]

    # What is at stake is put to the analyst, with what protection costs and what the account may do.
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    # No plan before this one, so no stop to measure to.
    assert shown["reader_position"]["risk"]["stop"] is None
    assert shown["reader_position"]["risk"]["weight_pct"] == pytest.approx(
        held * price / equity * 100, abs=0.1
    )
    assert shown["options"]["overlay"]["protective_put"][0]["cost_pct_of_price"] > 0
    assert shown["account"]["options_level"] == engine.research.account.get("options_level")

    # A budget the holding breaks, and a plan that neither sells nor protects: the rules say so.
    engine.settings.update({"plan": {"risk_budget_pct": 0.5}})
    worried = await engine.analyst.analyse(
        engine.store.watch("NVDA"),
        trigger="manual",
        news_ids=[],
        risk_budget_pct=engine.settings["plan"]["risk_budget_pct"],
    )
    risk = worried["analysis"]["risk"]
    assert (
        risk["over_budget"]
        and risk["stop"] == stop
        and risk["loss_at_stop"] == round((stop - price) * held, 2)
    )
    assert any("超过你设的 0.5%" in note for note in worried["analysis"]["guardrails"])
    assert worried["importance"] >= 70
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert shown["reader_position"]["risk"]["over_budget"]  # measured to the stop of the plan in force
    engine.llm.reply = planned(price, options=NO_OPTIONS | {"protection": "put", "why": "听证前买保护。"})
    answered = await engine.analyst.analyse(
        engine.store.watch("NVDA"), trigger="manual", news_ids=[], risk_budget_pct=0.5
    )
    assert not any("超过你设的" in note for note in answered["analysis"]["guardrails"])  # the plan answers it

    # The card: the risk against the budget, and the uses of options the chain can price for this plan.
    # Under a hundred shares an option stands for more than is held; with 280, two lots can be protected.
    # What the analyst advised and the card cannot offer is named, never passed over in silence.
    await engine.research.options_view("NVDA", price, 40.0, fresh=True)
    small = (await engine.stock("NVDA"))["plan"]["overlays"]
    assert small["plays"] == [] and small["unpriced"] == ["保护性看跌"]
    engine.research.holdings["NVDA"] |= {"shares": 280.0, "market_value": 280.0 * price}
    card = (await engine.stock("NVDA"))["plan"]["overlays"]
    assert card["risk"]["over_budget"] and card["advice"]["protection"] == "put" and card["as_of"]
    kinds = [play["kind"] for play in card["plays"]]
    assert "protective_put" in kinds and all(play["outcomes"] for play in card["plays"])
    advised = [play["kind"] for play in card["plays"] if play["advised"]]
    assert advised == ["protective_put"] and card["unpriced"] == []  # the one the analyst said they would use
    put = card["plays"][kinds.index("protective_put")]
    assert put["contracts"] == 2 and put["left_out"] == 80 and put["cash"] < 0 and "看跌期权" in put["ticket"]

    # Puts the account already holds count towards what the stop costs; one about to expire is said once.
    soon = (market_day() + timedelta(days=2)).isoformat()
    bought = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "strike": price, "expiry": soon}
    engine.research.option_holdings = {"NVDA": [bought | {"contracts": 2.0, "cost": 3.0}]}
    covered = (await engine.stock("NVDA"))["plan"]["overlays"]
    assert covered["held"][0]["contract"] == "NVDA-PUT"
    assert covered["risk"]["loss_at_stop"] is None  # entry premium is not a current mark
    engine.research.option_holdings["NVDA"][0]["price"] = 2.5
    marked = (await engine.stock("NVDA"))["plan"]["overlays"]["risk"]
    assert marked["loss_at_stop"] == pytest.approx(
        card["risk"]["loss_at_stop"] + 200 * (price - stop) - 500, abs=0.01
    )
    await engine.planner.tick()
    await engine.planner.tick()
    said = [alert for alert in engine.store.alerts(limit=10) if "到期" in alert["title"]]
    assert len(said) == 1 and "2 天后到期" in said[0]["title"] and "看板不会自己处理期权" in said[0]["body"]

    with TestClient(create_app(engine.config)) as client:
        refused = client.put("/api/settings", json={"plan": {"risk_budget_pct": 0}})
        assert refused.status_code == 400 and "风险预算" in refused.json()["detail"]


async def test_the_analyst_is_told_the_account_and_how_its_options_settle_and_asks_the_broker_nothing(
    engine: Engine, monkeypatch
):
    """What an analysis needs to carry a position through an exercise is in its material - the
    account's margin, how many shares each option held delivers, what settling them in shares takes,
    and the broker's own rules for an option's last day - so that a plan never waits on asking the
    broker. A contract the chain does not describe is unknown, never taken to be standard."""
    broker, _, watch, _ = await a_live_plan(engine)
    broker.shares["NVDA"], broker.available["NVDA"] = 150.0, 120.0  # 30 tied up by an order
    put = {"underlying": "NVDA", "contract": "NVDA261218P00100000", "kind": "put", "strike": 100.0,
           "expiry": "2026-12-18", "contracts": 2.0}  # fmt: skip
    broker.held_options = lambda: [dict(put)]
    broker.option_expiry = Alpaca.option_expiry
    await engine.research.refresh_portfolio()
    terms = {"deliverable_shares": 100.0, "standard": True, "style": "american"}
    listed = {"symbol": put["contract"], "kind": "put", "strike": 100.0, "expiry": "2026-12-18"}
    chain = {"at": iso(utcnow()), "contracts": [listed | {"bid": 1.4, "ask": 1.6, "plan_quote": terms}]}
    monkeypatch.setattr(engine.research, "chain", lambda symbol: chain if symbol == "NVDA" else None)

    # Holdings in the judgment now take their terms from the broad, per-analysis reading.
    async def full(symbol, spot):
        return {"scope": "all", "complete": True, "issues": [], "contracts": chain["contracts"]}

    monkeypatch.setattr(engine.research.market, "analysis_chain", full)

    await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    (held,) = shown["reader_position"]["options_held"]
    assert (held["deliverable_shares"], held["standard"], held["bid"], held["ask"]) == (100.0, True, 1.4, 1.6)
    delivery = shown["reader_position"]["delivery"]
    assert (delivery["puts_held_deliver"], delivery["shares_held"]) == (200.0, 150.0)
    assert (delivery["short_by"], delivery["shares_free"], delivery["terms_known"]) == (50.0, 120.0, True)
    assert set(shown["account"]) == set(ACCOUNT_SHOWN)
    assert "15:30" in shown["broker_option_expiry"] and "16:00" in shown["broker_option_expiry"]

    # Unlisted: its terms are unknown, and settling it is counted at a lot and said to be a guess.
    monkeypatch.setattr(engine.research, "chain", lambda symbol: None)
    (unknown,) = engine.research.options_held("NVDA")
    assert unknown["deliverable_shares"] is None and unknown["standard"] is None
    assert delivery_of(150.0, None, [unknown]) | {} == {
        "puts_held_deliver": 200.0, "calls_sold_deliver": 0.0, "shares_held": 150.0, "shares_free": None,
        "short_by": 50.0, "terms_known": False,
    }  # fmt: skip
    # A broker that publishes no rules for the last day: the analyst says what it assumes.
    del broker.option_expiry
    assert "state this assumption" in expiry_rules(broker)


async def test_the_ceiling_a_plan_is_sized_from_is_the_readers_own_where_the_plan_has_a_stop(engine: Engine):
    """A plan with a stop ends the loss, so its position may be larger than the table allows: up to the
    reader's own setting for it. Set to what the table's best comes to, nothing is raised; and the
    setting has the plan's own range for the page and for a proposal alike."""
    await a_live_plan(engine, holding=False)
    assert engine.settings["plan"]["position_max_pct"] == 20.0
    engine.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)  # as the service itself asks
    advisory = (await settle(engine, "NVDA", 2))[0]
    table, raised = advisory["analysis"]["position_cap_table_pct"], advisory["analysis"]["position_cap_pct"]
    assert advisory["analysis"]["plan"]["stop"] and raised == 2 * table  # only the stop raised it
    sized = (await engine.stock("NVDA"))["plan"]["budget"]
    assert sized["cap_pct"] == raised and sized["target_value"] == pytest.approx(
        sized["equity"] * raised / 100 * advisory["conviction"] / 100, abs=0.01
    )
    for wrong in (5, 150, "多一点"):
        assert "仓位上限要在净值的 10% 到 100% 之间" in settings_problem({"position_max_pct": wrong})
    engine.settings.update({"plan": {"position_max_pct": 10}})  # what the table's best comes to
    engine.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)
    plain = (await settle(engine, "NVDA", 3))[0]
    assert plain["analysis"]["position_cap_pct"] == plain["analysis"]["position_cap_table_pct"] == table


async def test_puts_held_stand_in_for_the_stop_and_protection_advised_but_not_bought_is_named(
    engine: Engine,
):
    """A stop and a put are two ways of doing one thing. While the account holds puts in the stop's
    place - struck at or above it, for every share held - the stop is attended to: it is not named
    as a line still to confirm an order for, and the plan says what stands in for it. Where they
    answer for a part of the holding, the stop still speaks for the rest: it is named, and the order
    the plan gives for it is of the shares no put is under. Protection the analyst advised and the
    account does not hold is named in its turn: an order to look at now."""
    advice = NO_OPTIONS | {"protection": "put", "why": "事件前买保护。"}
    broker, _, _, _ = await a_live_plan(engine, options=advice)
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert stop["covered"] is None

    def waiting() -> dict:
        (row,) = engine.planner.unattended()
        return row

    # Nothing protects the holding yet: the stop is a line to confirm an order for, and the put the
    # analyst would buy is named beside it.
    assert waiting()["confirm"] == [stop["label"], target["label"]] and waiting()["protect"] == ["保护性看跌"]
    assert (await engine.overview())["unattended"] == [waiting()]

    # Two puts struck above the stop, for the two hundred shares: they stand in for it while they last.
    soon = (market_day() + timedelta(days=4)).isoformat()
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "expiry": soon, "contracts": 2.0}
    engine.research.option_holdings = {"NVDA": [put | {"strike": stop["price"] + 5}]}
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"] == {
        "contracts": 2.0,
        "strike": stop["price"] + 5,
        "shares": 200,
        "until": soon,
        "left_out": 0,
    }
    assert waiting()["confirm"] == [target["label"]] and waiting()["protect"] == []
    # Struck under the stop they protect less than the plan asks for: the stop is its own line again.
    engine.research.option_holdings = {"NVDA": [put | {"strike": stop["price"] - 5}]}
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"] is None
    assert waiting()["confirm"] == [stop["label"], target["label"]] and waiting()["protect"] == []
    # More shares than the puts are for: the puts answer for their two hundred, and the stop is all
    # that speaks for the eighty left over - still a line to confirm an order for, and the order the
    # plan gives for it is of those eighty. They are no lot, so there is no further put to name.
    engine.research.option_holdings = {"NVDA": [put | {"strike": stop["price"] + 5}]}
    whole = (await engine.stock("NVDA"))["plan"]["stop"]["order"]
    assert whole is None  # every share is protected: no manual plan sale
    broker.shares["NVDA"] = 280.0
    await engine.research.refresh_portfolio()
    engine.research.option_holdings = {"NVDA": [put | {"strike": stop["price"] + 5}]}
    partly = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (partly["covered"]["shares"], partly["covered"]["left_out"]) == (200, 80)
    assert (partly["order"]["type"], partly["order"]["shares"]) == ("stop", 80)
    assert "跌破" in partly["order"]["basis"][0] and "卖出 80 股" in partly["order"]["basis"][0]
    (warning,) = partly["order"]["warnings"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in warning and "只卖出没有被保护的 80 股" in warning
    assert "保护结束之后那 200 股要另行止损" in warning
    assert stop["label"] in waiting()["confirm"] and waiting()["protect"] == []
    # Past their last day they stand in for nothing: the stop is all there is, and the advice is open again.
    gone = (market_day() - timedelta(days=1)).isoformat()
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    engine.research.option_holdings = {"NVDA": [put | {"strike": stop["price"] + 5, "expiry": gone}]}
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"] is None
    assert stop["label"] in waiting()["confirm"]


async def test_a_stop_sleeps_while_puts_stand_in_for_it_and_takes_effect_once_they_no_longer_do(
    engine: Engine, session_open
):
    """Invariant 20: a stop and a put are two ways of doing one thing. While puts the account holds
    stand in for the stop, its price coming sends nothing: the line stays waiting and the order
    confirmed for it in advance stays on file. The reader is told once and the stock analysed again
    once. When the puts stand in no longer and the price is at or under the stop, the order goes as
    it was confirmed. The account is read again before a stop is held back for the first time."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    shown = await confirmed_for(engine, desk, watch, stop)
    assert any("全部持仓都被保护的期间，到价也不发单" in note for note in shown["cautions"])
    assert "约 200 股" in shown["estimate"] and "看跌期权" not in shown["estimate"]  # no put is held yet
    soon = (market_day() + timedelta(days=4)).isoformat()
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "expiry": soon, "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5}]
    broker.held_options = lambda: list(held)  # the options the broker lists with the account

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    def armed() -> list[str]:
        return [row["status"] for row in engine.store.standing("NVDA")]

    # The account as last read shows puts that are no longer there: the stop's price comes, the
    # account is read again, and the order goes - a picture a moment old holds nothing back.
    engine.research.option_holdings = {"NVDA": held}
    held.clear()
    under = stop["price"] - 0.5
    priced(engine, under)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200") and armed() == ["fired"]
    assert "保护现在不在了" not in engine.store.alerts(limit=1)[0]["body"]  # it had never been asleep

    # A fresh plan with a stop of its own, the order for it confirmed in advance, and two puts struck
    # above that stop for the two hundred shares.
    broker.sent.clear()
    engine._queue.clear()
    broker.shares["NVDA"] = 200.0  # bought back
    await engine.research.refresh_portfolio()
    market = round(stop["price"] / 0.85 * 1.02, 2)
    priced(engine, market)
    engine.llm.reply = planned(market)
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    held.append(put | {"strike": stop["price"] + 5})
    await engine.research.refresh_portfolio()
    shown = await confirmed_for(engine, desk, watch, stop)  # confirmed with the puts already held
    assert (
        f"现在全部 200 股都由看跌期权保护到 {soon}" in shown["estimate"] and "不会发出" in shown["estimate"]
    )
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"]["shares"] == 200
    before = len(engine.store.alerts(limit=30))

    # Under the stop, at one refresh after another: nothing is sent, the line waits and the order
    # stays on file; the reader hears of it once, at once, and the stock is analysed again.
    under = stop["price"] - 0.5
    priced(engine, under)
    for _ in range(3):
        await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {} and armed()[0] == "armed"
    told = engine.store.alerts(limit=30)
    assert len(told) == before + 1 and told[0]["level"] == "urgent"
    assert f"止损位 {stop['price']:g} 到了" in told[0]["title"] and "看跌期权保护着" in told[0]["title"]
    assert "你为这条止损线预授权的订单没有发出，仍然有效" in told[0]["body"]
    assert engine._queue["NVDA"]["trigger"] == "plan" and "止损没有执行" in engine._queue["NVDA"]["note"]
    # Nor does the plan buy under a stop that sleeps: the tranches above it were crossed with it.
    assert not any(step.startswith("b") for step in state())

    # The puts are sold. At the next refresh the stop is all that speaks for the shares: its order
    # goes as it was confirmed, and the reader is told that the protection is no longer there.
    held.clear()
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200")
    assert state()["s1"] == "done" and armed()[0] == "fired"
    woke = engine.store.alerts(limit=1)[0]
    assert woke["level"] == "urgent" and f"止损位 {stop['price']:g} 已触发" in woke["title"]
    assert "保护现在不在了" in woke["body"] and "已按你的预授权向 Alpaca 提交订单" in woke["body"]


async def test_a_stop_is_never_sent_from_under_puts_whatever_the_planner_could_not_read_or_got_wrong(
    engine: Engine, session_open
):
    """Invariants 1 and 20: the sale confirmed in advance for a stop does not go out while puts the
    account holds stand in for that stop, and the rule is held to twice. The planner does not report
    such a stop due - also when the account cannot be read at that moment: the last reading stands,
    puts and all. And the desk, at the last step before the write, looks for the puts in the very
    reading it checks the order by: where it finds them it sends nothing and writes nothing down,
    the order is on file as before, and the step waits. Once the puts are gone the order goes, once."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    soon, later = ((market_day() + timedelta(days=days)).isoformat() for days in (4, 11))
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5, "expiry": soon}]
    broker.held_options = lambda: list(held)  # the options the broker lists with the account
    await engine.research.refresh_portfolio()

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    def on_file() -> list[tuple]:
        return [(row["status"], row["client_order_id"]) for row in engine.store.standing("NVDA")]

    def told() -> list[dict]:
        return [alert for alert in engine.store.alerts(limit=30) if "看跌期权保护着" in alert["title"]]

    # The stop's price comes at a moment the account cannot be read. The last reading showed the puts:
    # the stop is held back on it. Reported due, it could have been sent a moment later, by a desk
    # whose own reading went through, with nobody having looked for the puts.
    readable = broker.account

    async def unreadable() -> dict:
        raise SourceError("alpaca", "not answering", 503)

    broker.account = unreadable
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert engine.research.errors["account"] and broker.sent == []
    assert state() == {} and on_file() == [("armed", None)] and len(told()) == 1
    broker.account = readable

    # The planner's own picture of the account has lost the puts, as a faulty reading would leave it;
    # they are there all the same, a later expiry by now. The planner reports the stop due - and the
    # desk, reading the account itself, finds them: nothing is sent, nothing written down, the order
    # is on file as it was and the step waits. The reader is told what holds the stop back.
    held[0] = held[0] | {"expiry": later}
    engine.research.option_holdings = {}
    engine._queue.clear()
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.order_history("NVDA") == []
    assert state() == {"s1": "waiting"} and on_file() == [("armed", None)]
    assert len(told()) == 2 and told()[0]["level"] == "urgent" and later in told()[0]["body"]
    assert "你为这条止损线预授权的订单没有发出，仍然有效" in told()[0]["body"]
    assert engine._queue["NVDA"]["trigger"] == "plan"
    # Asked outright, the desk answers the same, and leaves the order as it found it.
    answer = await desk.fire("NVDA", advisory["id"], "s1", "due")
    assert (answer["fired"], answer["asleep"]["until"], answer["asleep"]["shares"]) == (False, later, 200)
    assert "止损单没有发出，继续有效" in answer["reason"] and on_file() == [("armed", None)]
    for _ in range(2):  # and from here the planner's picture is the desk's: the stop sleeps, told once
        await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and len(told()) == 2

    # The puts are sold: the stop is all that speaks for the shares, and its order goes as confirmed.
    held.clear()
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200")
    assert state()["s1"] == "done" and on_file()[0][0] == "fired"


async def puts_for_a_part(engine: Engine, shares: float = 280.0, confirm: bool = True) -> Any:
    """``a_live_plan`` with ``shares`` held, two puts struck over the stop for two hundred of them,
    and - unless told otherwise - the order for the stop confirmed in advance, as the reader was
    shown it. ``held`` is what the broker lists of the puts; ``state`` and ``on_file`` read the
    plan's steps and the orders confirmed in advance."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    broker.shares["NVDA"] = shares
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    soon = (market_day() + timedelta(days=4)).isoformat()
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "expiry": soon, "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5}]
    broker.held_options = lambda: list(held)  # the options the broker lists with the account
    await engine.research.refresh_portfolio()
    shown = await confirmed_for(engine, desk, watch, stop) if confirm else None

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    def on_file() -> list[str]:
        return [row["status"] for row in engine.store.standing("NVDA")]

    return broker, desk, stop, soon, held, shown, state, on_file


async def test_live_stop_card_and_manual_ticket_share_the_unprotected_quantity(engine: Engine, session_open):
    broker, desk, _, _, _, _, _, _ = await puts_for_a_part(engine, shares=240, confirm=False)
    watch = engine.store.watch("NVDA")
    engine.research.holdings["NVDA"]["cost_basis"] = 145.799879
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    action, ticket = stop["action"], stop["order"]
    assert stop["shares"] == action["shares"] == ticket["shares"] == 40
    assert stop["loss"] == action["loss"] and stop["projected_stock_only"]["shares"] >= 240
    assert action["loss"] == round((stop["price"] - 145.799879) * 40, 2)
    assert action["loss_pct_of_equity"] == round(action["loss"] / engine.research.account["equity"] * 100, 2)
    # At the head of the plan the same loss from the cost, and beside it the one from the price now.
    plan = (await engine.stock("NVDA"))["plan"]
    said = plan["brief"]["stop"]
    assert (said["price"], said["shares"], said["held"]) == (stop["price"], 40, 240)
    assert {key: said["from_cost"][key] for key in ("loss", "loss_pct_of_equity")} == {
        key: action[key] for key in ("loss", "loss_pct_of_equity")
    }
    assert said["from_now"]["loss"] == round((stop["price"] - plan["price"]) * 40, 2) < 0
    assert said["protected_to"] is None
    with pytest.raises(TradingRefused, match="未受保护且可卖"):
        await desk.prepare(watch, ticket | {"shares": 41})
    confirmation = (await desk.prepare(watch, ticket))["confirmation"]
    # Shares change after the preview. The confirmed quantity may neither be sent nor silently resized.
    broker.shares["NVDA"] = 200
    with pytest.raises(TradingRefused, match="未受保护且可卖"):
        await desk.submit(watch, confirmation)
    assert not broker.sent and not engine.store.order_history("NVDA")
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    assert stop["action"]["shares"] == 0 and stop["action"]["loss"] is None and stop["order"] is None
    assert stop["advance"]  # protection ending can give a future authorization its moment


async def test_a_stop_sells_the_shares_no_put_answers_for_and_leaves_the_others_to_the_puts(
    engine: Engine, session_open
):
    """Invariants 1 and 20: where puts the account holds answer for a part of the holding, the stop
    is in effect for the rest alone. Its price coming sends the order confirmed for it in advance
    for the shares no put is under, and the shares under the puts stay where they are. That one
    order uses the confirmation up; the reader is told what was left to the puts, as they were
    before they confirmed, and the stock is analysed again."""
    broker, _, stop, soon, _, shown, state, on_file = await puts_for_a_part(engine)
    # Before they confirm: the rule, and what it comes to as the account stands.
    assert "约 80 股" in shown["estimate"] and f"另有 200 股由看跌期权保护到 {soon}" in shown["estimate"]
    assert any("只保护着一部分时，到价只卖出没有被保护的部分" in note for note in shown["cautions"])
    covered = (await engine.stock("NVDA"))["plan"]["stop"]["covered"]
    assert (covered["shares"], covered["left_out"]) == (200, 80)

    # The stop's price comes: eighty shares are sold, the two hundred under the puts are not.
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert broker.shares["NVDA"] == 200.0 and state()["s1"] == "done" and on_file() == ["fired"]
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and f"止损位 {stop['price']:g} 已触发" in told["title"]
    assert "卖出 NVDA 80 股" in told["body"] and f"2 张看跌期权保护着 200 股到 {soon}" in told["body"]
    assert "只卖出没有被保护的部分" in told["body"] and "这条预授权已经用掉" in told["body"]
    assert "保护现在不在了" not in told["body"]  # it had never been asleep
    assert engine._queue["NVDA"]["trigger"] == "plan"
    assert "止损只对其余的持仓生效" in engine._queue["NVDA"]["note"]

    # What is left is under the puts, every share of it: nothing more is sent, at this refresh or the next.
    await engine.research.refresh_portfolio()
    for _ in range(2):
        await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and broker.shares["NVDA"] == 200.0


async def test_the_desk_sizes_a_stops_sale_by_the_puts_it_finds_itself_whatever_the_planner_saw(
    engine: Engine, session_open
):
    """Invariants 1 and 20: how many shares a stop's sale is of is the desk's to say, at the last
    step before the write and by the very reading of the account it checks the order by. Where the
    planner's picture of the account is wrong - more shares than are held, or the puts lost from it
    - the desk's own count decides: every share under a put, and nothing is sent, the order on file
    as before; some shares under none, and those are sold, and no others."""
    broker, _, stop, soon, _, _, state, on_file = await puts_for_a_part(engine)

    # Eighty of the shares were sold by hand a moment ago, and the planner still counts two hundred
    # and eighty: it reports the stop due for the eighty it takes to be left out. The desk, reading
    # the account itself, finds every share under a put: nothing is sent, nothing written down, the
    # order is on file as it was and the step waits.
    broker.shares["NVDA"] = 200.0
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.order_history("NVDA") == []
    assert state() == {"s1": "waiting"} and on_file() == ["armed"]
    held_back = engine.store.alerts(limit=1)[0]
    assert "看跌期权保护着，止损不执行" in held_back["title"] and "仍然有效" in held_back["body"]

    # Eighty more are bought, and the planner's picture has lost the puts, as a faulty reading would
    # leave it: it reports the stop due for everything held. The desk finds the puts: the eighty
    # shares under none are sold, the two hundred under them are not.
    broker.shares["NVDA"] = 280.0
    await engine.research.refresh_portfolio()
    engine.research.option_holdings = {}
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert broker.shares["NVDA"] == 200.0 and state()["s1"] == "done" and on_file() == ["fired"]
    body = engine.store.alerts(limit=1)[0]["body"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in body and "只卖出没有被保护的部分" in body
    # It had been held back under puts for every share, and the reader told so: now they hear why not.
    assert "现在有一部分持仓不在保护之内，止损对这一部分重新生效" in body


async def test_shares_bought_since_the_account_was_last_read_are_not_left_without_their_stop(
    engine: Engine, session_open
):
    """Invariant 20: before a stop is held back for the first time the account is read again. Where
    that reading shows shares no put answers for - bought since the last one - the stop does not
    sleep: it is in effect for those, and its order goes out for them and for no others."""
    broker, _, stop, soon, _, shown, state, on_file = await puts_for_a_part(engine, shares=200.0)
    assert f"现在全部 200 股都由看跌期权保护到 {soon}" in shown["estimate"]  # as it stood when they confirmed
    broker.shares["NVDA"] = 280.0  # eighty more, bought by hand a moment ago: the planner has not seen them
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"]["left_out"] == 0
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert state()["s1"] == "done" and on_file() == ["fired"] and broker.shares["NVDA"] == 200.0
    assert (
        "看跌期权保护着，止损不执行" not in engine.store.alerts(limit=1)[0]["title"]
    )  # it was not held back


async def test_a_stop_sends_nothing_where_another_order_speaks_for_the_shares_no_put_answers_for(
    engine: Engine, session_open
):
    """Invariants 1 and 20: a share under a put is not the stop's to sell, and neither is one that an
    order resting at the broker lays claim to. Where the two between them leave nothing, the sale
    confirmed in advance is not sent - never for the shares under the puts in their place - and the
    reader is told at once what holds it."""
    broker, desk, stop, soon, _, _, state, on_file = await puts_for_a_part(engine, confirm=False)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    # A sale of eighty shares rests at the broker: with the two hundred under the puts, that is all.
    broker.working = [
        resting("44444444-4444-4444-8444-444444444444", "sell", "limit", 80, limit=target["price"])
    ]
    await engine.research.refresh_portfolio()
    shown = await confirmed_for(engine, desk, engine.store.watch("NVDA"), stop)
    assert f"现在没有可卖的：200 股由看跌期权保护到 {soon}" in shown["estimate"]  # said before they confirm
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.order_history("NVDA") == [] and broker.shares["NVDA"] == 280.0
    assert on_file() == ["failed"] and state()["s1"] == "due"
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "urgent" and f"看跌期权保护着 200 股到 {soon}" in told["body"]
    assert "没有被保护的股票已经被挂在券商的卖单或卖出的看涨期权占着" in told["body"]
    assert "没有提交，以免卖到被保护的股票" in told["body"] and "新订单仍需你确认" in told["body"]
    # Nothing went out, so the desk said nothing of the puts: the reader and the next analysis are
    # told which shares the stop is for all the same.
    assert "止损只对没有被保护的 80 股生效" in told["body"]
    assert "止损只对其余的持仓生效" in engine._queue["NVDA"]["note"]


async def test_a_stop_nothing_was_confirmed_for_says_which_shares_it_is_for(engine: Engine, session_open):
    """Invariant 20: with no order confirmed for it, a stop's price coming tells the reader and sends
    nothing. Where puts answer for a part of the holding it tells them which shares the stop is
    for - those no put is under - and the order the plan then gives for the step is of those."""
    broker, _, stop, soon, _, _, state, on_file = await puts_for_a_part(engine, confirm=False)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and on_file() == [] and state()["s1"] == "due"
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "plan" and f"止损位 {stop['price']:g} 已触发" in told["title"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in told["body"]
    assert "止损只对没有被保护的 80 股生效，要卖出的是这 80 股" in told["body"]
    assert "止损只对其余的持仓生效" in engine._queue["NVDA"]["note"]
    # Past resting by now: a sale at the bid, for the day - of the eighty, not of everything held.
    due = (await engine.stock("NVDA"))["plan"]["stop"]
    order = due["order"]
    assert (due["status"], order["type"], order["time_in_force"], order["shares"]) == (
        "due",
        "limit",
        "day",
        80,
    )
    assert "只卖出没有被保护的 80 股" in order["warnings"][-1]


def spread_under(held: list[dict], stop: dict, contracts: float) -> float:
    """A put sold five dollars under ``stop``, ``contracts`` of them, beside the puts ``held`` over it:
    a spread. Returns its strike, where the protection ends."""
    floor = round(stop["price"] - 5, 2)
    held.append(held[0] | {"contract": "NVDA-PUT-LOW", "strike": floor, "contracts": -contracts})
    return floor


async def test_a_stop_under_a_put_spread_sleeps_down_to_the_strike_sold_and_takes_effect_there(
    engine: Engine, session_open
):
    """Invariants 1 and 20: a put with a lower put sold under it protects down to the strike sold and
    no further. Above that strike, a stop such puts stand in for, for every share, sleeps as under
    any put, and the reader is told where that ends; at or under it the stop is in effect for the
    shares the spread was for, and the order confirmed for it goes - once the desk, by the price it
    reads itself, finds the protection used up as well. Until then nothing is sent."""
    broker, desk, stop, soon, held, _, state, on_file = await puts_for_a_part(
        engine, shares=200.0, confirm=False
    )
    floor = spread_under(held, stop, 2.0)
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    covered = plan["stop"]["covered"]
    assert (covered["shares"], covered["left_out"], covered["down_to"], covered["below"]) == (
        200,
        0,
        floor,
        0,
    )
    # The head of the plan waits for the price the planner does, and counts the loss down to there.
    (line,) = [row for row in plan["brief"]["watching"] if row["id"] == stop["id"]]
    assert (
        line["price"] == engine.planner._line(*[engine.planner._current("NVDA")[0], stop])["price"] == floor
    )
    said, now = plan["brief"]["stop"], plan["price"]
    assert (said["price"], said["shares"], said["held"], said["protected_to"]) == (floor, 200, 200, floor)
    assert said["from_now"]["loss"] == pytest.approx((floor - now) * 200, abs=0.01)
    # The protection ends at a price, which may come any day: the line still asks for an order.
    (loose,) = engine.planner.unattended()
    assert stop["label"] in loose["confirm"]

    # Confirmed with the price already under the strike sold, the reader is told the spread does not
    # count and its shares go with the sale.
    watch, ticket = engine.store.watch("NVDA"), {k: v for k, v in stop["advance"].items() if v is not None}
    terms = {"step_id": stop["id"], "branch": "due"}
    terms |= engine.planner.standing_terms("NVDA", stop["id"], "due", False)
    answering(broker, floor - 1)
    worn = await desk.prepare_standing(watch, ticket, **terms)
    assert "约 200 股" in worn["estimate"]
    said = f"账户里有 2 张看跌期权是价差，下面卖出的那张行权价 {floor:g}，保护只到那里"
    assert any(said in note and "这笔订单把它们名下的股票一并卖出" in note for note in worn["cautions"])
    # Confirmed above it: nothing goes before the price is there.
    between = round(stop["price"] - 2, 2)
    answering(broker, between)
    shown = await confirmed_for(engine, desk, watch, stop)
    assert f"现在全部 200 股都由看跌期权保护到 {soon}，其中的价差只保护到 {floor:g}" in shown["estimate"]
    assert "这笔订单卖出那时没有被保护的 200 股，在那之前不会发出" in shown["estimate"]
    assert any("看跌价差" in note and "只保护到卖出那张的行权价" in note for note in shown["cautions"])
    before = len(engine.store.alerts(limit=30))

    # Under the stop and above the strike sold: the stop sleeps, and the reader is told once where
    # that ends.
    priced(engine, between)
    for _ in range(2):
        await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {} and on_file() == ["armed"]
    told = engine.store.alerts(limit=30)
    assert len(told) == before + 1 and "看跌期权保护着" in told[0]["title"]
    assert f"其中有看跌价差：它下面卖出的那张行权价 {floor:g}，保护只到那里" in told[0]["body"]
    assert f"价格跌到 {floor:g} 或以下，止损对 200 股重新生效" in told[0]["body"]
    assert f"只保护到 {floor:g}" in engine._queue["NVDA"]["note"]

    # Under the strike sold as the planner reads the price, but not as the desk does a moment later:
    # the desk sends nothing, the order stays on file, and the step waits.
    under = floor - 0.5
    priced(engine, under)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {"s1": "waiting"} and on_file() == ["armed"]
    assert engine.store.order_history("NVDA") == [] and len(engine.store.alerts(limit=30)) == before + 1

    # Under it as the desk reads it too: the order goes, for the two hundred, and the reader hears why.
    engine._queue.clear()  # the analysis asked for when the stop was held back has run by now
    answering(broker, under)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200")
    assert state()["s1"] == "done" and on_file() == ["fired"]
    body = engine.store.alerts(limit=1)[0]["body"]
    assert (
        f"账户里有 2 张看跌期权是价差：下面卖出的那张行权价 {floor:g}" in body and "这部分保护用完了" in body
    )
    assert "保护现在不在了" not in body
    assert f"只保护到 {floor:g}，保护已经用完" in engine._queue["NVDA"]["note"]


async def test_a_stop_under_a_put_spread_is_never_due_on_one_pushed_print_under_the_strike_sold(
    engine: Engine, session_open, monkeypatch
):
    """Invariants 16 and 20: a stop a spread stands in for comes into effect at the strike sold, so
    that is the line pushed prices have to stay beyond, for ``PUSH_HOLD_SECONDS``, before the stop is
    judged - one print there never makes it due."""
    broker, _, stop, _, held, _, state, on_file = await puts_for_a_part(engine, shares=200.0)
    clock, between = stopwatch(monkeypatch), round(stop["price"] - 2, 2)
    under = round(stop["price"] - 5, 2) - 0.5
    answering(broker, under)  # what the desk reads, should it be asked to send
    # A print under the stop while the puts are whole, and then a put is sold under them. What was
    # under way was a crossing of the stop's own line; the line is now the strike sold, and its
    # crossing starts afresh: a print under it a while later makes nothing due by itself.
    await pushed(engine, clock, between)
    floor = spread_under(held, stop, 2.0)
    await engine.research.refresh_portfolio()
    await pushed(engine, clock, under, apart=PUSH_HOLD_SECONDS)
    assert broker.sent == [] and state() == {} and under == floor - 0.5
    # Under the stop and above the strike sold, however long: the puts carry it, nothing is due -
    # neither the stop nor the tranches it lies under. Nor does one print under that strike after
    # them: the hold is timed against the strike sold, not against the stop.
    await pushed(engine, clock, between, between, between, under, apart=PUSH_HOLD_SECONDS)
    assert broker.sent == [] and state() == {}
    # One print under the strike sold, and the next back above it: nothing is sent.
    await pushed(engine, clock, between, under, between)
    assert broker.sent == [] and state() == {}
    # Under it, and still there once the hold has passed: the stop is due, and its order goes.
    await pushed(engine, clock, under, under, apart=PUSH_HOLD_SECONDS)
    (sent,) = broker.sent
    assert (
        (sent["side"], sent["qty"]) == ("sell", "200") and state()["s1"] == "done" and on_file() == ["fired"]
    )


async def test_a_stop_that_sold_what_no_put_answers_for_speaks_again_where_a_spread_among_them_ends(
    engine: Engine, session_open
):
    """Invariant 20: where puts answer for a part of the holding and one of them is a spread, the
    stop sells the shares no put answers for, and the reader is told the rest are protected down to
    the strike sold. Waiting again under the puts, it speaks again there, for the shares the spread
    was for; and once found used up, the spread stays so - however the price comes back - until the
    reader has dealt with the stop."""
    broker, desk, stop, _, held, _, state, on_file = await puts_for_a_part(engine, confirm=False)
    floor = spread_under(held, stop, 1.0)
    await engine.research.refresh_portfolio()
    line = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (line["covered"]["left_out"], line["covered"]["down_to"], line["covered"]["below"]) == (
        80,
        floor,
        100,
    )
    assert line["used_up"] is None
    shown = await confirmed_for(engine, desk, engine.store.watch("NVDA"), stop)
    assert "约 80 股" in shown["estimate"]
    said = f"其中有看跌价差，下面卖出的那张行权价 {floor:g}，保护只到那里"
    assert any(said in note and "它名下的 100 股也一并卖出" in note for note in shown["cautions"])

    # Its price comes above the strike sold: the eighty no put answers for are sold, and the reader
    # is told the stop speaks again at that strike, for the hundred the spread was for.
    between = round(stop["price"] - 2, 2)
    answering(broker, between)
    priced(engine, between)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert sent["qty"] == "80" and on_file() == ["fired"] and broker.shares["NVDA"] == 200.0
    body = engine.store.alerts(limit=1)[0]["body"]
    assert f"其中的看跌价差只保护到 {floor:g}" in body and "它名下的 100 股需要你重新预授权或自己处理" in body
    # Every share left is under a put while the price stays above that strike: the stop waits again.
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and state()["s1"] == "waiting"
    told = len(engine.store.alerts(limit=30))

    # Under it the stop speaks again, for the hundred the spread was for; nothing is on file for them.
    under = floor - 0.5
    answering(broker, under)
    priced(engine, under)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and state()["s1"] == "due"
    alert = engine.store.alerts(limit=1)[0]
    assert (
        len(engine.store.alerts(limit=30)) == told + 1
        and f"止损位 {stop['price']:g} 已触发" in alert["title"]
    )
    assert (
        "止损只对没有被保护的 100 股生效" in alert["body"] and "账户里有 1 张看跌期权是价差" in alert["body"]
    )
    line = (await engine.stock("NVDA"))["plan"]["stop"]
    assert line["order"]["shares"] == 100 and line["used_up"] == {"contracts": 1.0, "down_to": floor}
    # The price comes back above the strike sold: what was found used up stays so, and nothing more is said.
    priced(engine, between)
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    line = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (state()["s1"], line["covered"]["left_out"], line["order"]["shares"]) == ("due", 100, 100)
    assert len(engine.store.alerts(limit=30)) == told + 1 and len(broker.sent) == 1


async def test_a_stop_whose_price_falls_through_a_spread_before_its_sale_is_booked_speaks_again_at_once(
    engine: Engine, session_open
):
    """Invariant 20: a stop that sold the shares no put answers for waits again once the sale is
    booked, by the puts as they stood at the price it came due at. Where the price has fallen through
    a spread's strike by then, the stop, waiting again, is judged at once at the price as it stands
    and speaks for the shares the spread was for: it is never left standing as done over shares
    nothing protects."""
    broker, desk, stop, _, held, _, state, _ = await puts_for_a_part(engine, confirm=False)
    floor = spread_under(held, stop, 1.0)
    await engine.research.refresh_portfolio()
    await confirmed_for(engine, desk, engine.store.watch("NVDA"), stop)
    between, under = round(stop["price"] - 2, 2), floor - 0.5
    answering(broker, between)
    priced(engine, between)
    await engine.planner.watch(["NVDA"])
    assert broker.sent[0]["qty"] == "80" and state()["s1"] == "done"
    told = len(engine.store.alerts(limit=30))
    # The price falls through the strike sold before the account shows the sale booked.
    answering(broker, under)
    priced(engine, under)
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and state()["s1"] == "due"
    alert = engine.store.alerts(limit=1)[0]
    assert (
        len(engine.store.alerts(limit=30)) == told + 1
        and f"止损位 {stop['price']:g} 已触发" in alert["title"]
    )
    assert (
        "止损只对没有被保护的 100 股生效" in alert["body"] and "账户里有 1 张看跌期权是价差" in alert["body"]
    )


async def a_closing_stop(engine: Engine, monkeypatch) -> Any:
    """Two hundred shares under a plan whose stop waits for the close, the order for it confirmed in
    advance, and the planner's clock at five past four in New York on a weekday: the session is over.
    ``closed_at(price, **more)`` is the quote as it then stands."""
    session = {"now": datetime(2026, 11, 30, 21, 5, tzinfo=UTC)}  # a Monday, 16:05 in New York
    monkeypatch.setattr("advisor.planner.is_market_open", lambda: False)
    monkeypatch.setattr("advisor.planner.is_extended_hours", lambda: False)
    monkeypatch.setattr("advisor.planner.utcnow", lambda: session["now"])
    price = (await DemoMarket().quotes(["NVDA"]))["NVDA"]["price"]
    closing = {"kind": "stop", "price": round(price * 0.87, 2), "sell_pct": 100, "basis": "close"}
    broker, desk, watch, advisory = await a_live_plan(engine, exits=[closing | {"why": "收盘确认"} | NOW])
    engine.settings.update({"trading": {"standing": True}})
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (stop["price"], stop["basis"]) == (closing["price"], "close")
    await confirmed_for(engine, desk, watch, stop)

    def closed_at(value: float, **more: Any) -> None:
        priced(engine, value)
        engine.research._quotes["NVDA"] |= more

    return broker, desk, advisory, stop, closed_at


async def test_a_line_on_a_closing_basis_is_judged_by_the_sessions_close_and_not_by_what_trades_after_it(
    engine: Engine, monkeypatch
):
    """Invariant 12: a step on a closing basis is judged by a finished session's last price. A quote
    goes on moving with what trades after the bell; where the market source says what the session
    closed at (a quote's ``close``), that is what the line is judged by, and until the source has
    said it the line is not judged at all. An order confirmed for the close does not go on a print
    of the evening."""
    broker, _, advisory, stop, closed_at = await a_closing_stop(engine, monkeypatch)
    above, under = stop["price"] + 1.0, stop["price"] - 1.0

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    # The session closed above the stop, and the stock trades under it in the evening: nothing is due.
    closed_at(under, close=above)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {} and engine.store.standing("NVDA")[0]["status"] == "armed"
    # The source has not yet said what the session closed at: the line waits for it.
    closed_at(under, close=None)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {}
    # It closed under the stop. That the price is back above it by the evening changes nothing.
    closed_at(above, close=under)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200") and state()["s1"] == "done"
    assert f"现价 {under:g}" in engine.store.alerts(limit=1)[0]["title"]  # the price that made it due


async def test_puts_on_their_last_day_stand_in_until_the_day_is_out_whatever_the_account_shows_by_then(
    engine: Engine, monkeypatch
):
    """Invariant 20: what becomes of puts on their last day - exercised against the shares, or left
    to expire - is the broker's work of that evening, and while it is under way the account may show
    the shares without the puts. A stop sent then would sell shares the exercise is about to take.
    Puts that still stood in for the stop when the session closed therefore stand in until the day
    is out, also across a restart; the day after, the stop is all there is."""
    broker, _, advisory, stop, closed_at = await a_closing_stop(engine, monkeypatch)
    today, under = market_day(), stop["price"] - 1.0
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5, "expiry": today.isoformat()}]

    def state() -> dict:
        return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}

    # After the close with no puts in the account, nothing is remembered: puts sold before the bell
    # stand in for nothing that evening.
    closed_at(stop["price"] + 1.0)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today.isoformat()) is None

    # The puts expire today and are still held after the close, the stock under the stop: it sleeps.
    broker.held_options = lambda: list(held)
    await engine.research.refresh_portfolio()
    closed_at(under)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {}
    assert "到期的看跌期权待核实，卖单不执行" in engine.store.alerts(limit=1)[0]["title"]
    # Later that evening the account lists the shares and no puts. The stop is not sent from under an
    # exercise that may be on its way - nor after a restart, which forgets what was only in memory.
    held.clear()
    await engine.research.refresh_portfolio()
    assert engine.research.option_holdings == {}
    await engine.planner.watch(["NVDA"])
    engine.planner._last_day.clear()
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and state() == {} and engine.store.standing("NVDA")[0]["status"] == "armed"
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"]["until"] == today.isoformat()

    # The next day nothing has yet said what became of them: midnight proves nothing, and the stop is
    # still not sent - by the planner, or by the desk told to all the same.
    tomorrow = today + timedelta(days=1)
    monkeypatch.setattr("advisor.planner.market_day", lambda: tomorrow)
    monkeypatch.setattr("advisor.trading.market_day", lambda: tomorrow)  # the desk's day as well
    closed_at(
        under, as_of=iso(datetime(tomorrow.year, tomorrow.month, tomorrow.day, 16, 5, tzinfo=MARKET_TZ))
    )
    await engine.planner.watch(["NVDA"])
    plan = (await engine.stock("NVDA"))["plan"]
    doubt = {"contracts": 2.0, "shares": 200, "day": today.isoformat()}
    assert broker.sent == [] and state() == {} and plan["stop"]["covered"]["settling"] == doubt
    assert plan["settling"] == doubt | {"token": plan["settling"]["token"]}
    outcome = await engine.planner.execute("NVDA", advisory["id"], "s1", "due")
    assert outcome["fired"] is False and outcome["asleep"]["settling"] == doubt and broker.sent == []
    assert engine.store.standing("NVDA")[0]["status"] == "armed"
    # The broker's own record says they expired: they took no shares, and the stop is all there is.
    asked = []

    async def option_events(symbol: str, expiry: str) -> list[dict]:
        asked.append((symbol, expiry))
        return [{"kind": "expired", "option": "put", "strike": held_at, "expiry": expiry, "contracts": 2.0}]

    held_at = stop["price"] + 5
    # The first lookup must work even when the host booted less than EVENTS_EVERY ago.
    monkeypatch.setattr("advisor.planner.monotonic", lambda: 100.0)
    broker.option_events = option_events
    await engine.planner.watch(["NVDA"])
    assert asked == [("NVDA", today.isoformat())] and (await engine.stock("NVDA"))["plan"]["settling"] is None
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200") and state()["s1"] == "done"


async def test_puts_in_doubt_are_let_go_by_exercise_seen_delivered_or_by_the_reader_naming_what_they_saw(
    engine: Engine, monkeypatch
):
    """Invariant 20: 240 shares and two puts gone from the account after the bell of their last
    day. A record written before shares and account were kept (the cache of an older version, found
    on a restart that very evening) is taken up, not lost, and lets nothing go by itself. The
    reader may say they have looked - of exactly what they were shown: a token of a page gone
    stale, or of another account, releases nothing. And where the broker says exercised and the
    shares are seen gone, nothing is taken off the forty that are left a second time."""
    broker, _, stop, closed_at, held, at = await on_the_last_day_of_its_puts(engine, monkeypatch)
    today, strike = market_day().isoformat(), stop["price"] + 5
    broker.shares["NVDA"] = 240.0
    old = [{"kind": "put", "strike": strike, "expiry": today, "contracts": 2.0}]
    engine.store.keep_last_day_puts("NVDA", today, old)  # as the version before wrote it down
    engine.planner._last_day.clear()
    held.clear()
    await engine.research.refresh_portfolio()
    at(16, 5)
    monkeypatch.setattr("advisor.trading.session_over", lambda: True)
    closed_at(stop["price"] + 1.0)
    await engine.planner.watch(["NVDA"])
    shown = (await engine.stock("NVDA"))["plan"]["settling"]
    assert (shown["contracts"], shown["shares"], shown["day"]) == (2.0, 200, today)
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"]["left_out"] == 40
    # An edited or standalone stock sale must leave the same shares for delivery.
    desk = Desk(engine.store, engine.settings, engine.research, lambda: True)
    with pytest.raises(TradingRefused, match=r"200 股可能正在交割.*最多可卖 40 股"):
        await desk.prepare(
            engine.store.watch("NVDA"),
            {"side": "sell", "shares": 41, "type": "market", "time_in_force": "day"},
        )
    assert not broker.sent

    # Fewer shares with nothing to say why is not an exercise: every one left is still in doubt,
    # and what the reader was shown before is no longer what there is.
    broker.shares["NVDA"] = 40.0
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    now = (await engine.stock("NVDA"))["plan"]["settling"]
    assert now["shares"] == 40 and now["token"] != shown["token"]
    for stale in (shown["token"], "", "nonsense"):
        with pytest.raises(ValueError):
            engine.planner.checked_settlement("NVDA", stale)
    account = engine.research.account
    engine.research.account = account | {"id": "another-account"}
    with pytest.raises(ValueError):
        engine.planner.checked_settlement("NVDA", now["token"])  # not of the account connected
    engine.research.account = account
    closed_at(stop["price"] - 1.0)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.standing("NVDA")[0]["status"] == "armed"

    # They name what they see now: released, once, and the stop sells the forty that are theirs.
    engine.planner.checked_settlement("NVDA", now["token"])
    with pytest.raises(ValueError):
        engine.planner.checked_settlement("NVDA", now["token"])
    assert (await engine.stock("NVDA"))["plan"]["settling"] is None
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["qty"]) == ("sell", "40")


async def test_an_exercise_on_record_with_its_shares_gone_takes_nothing_off_twice(
    engine: Engine, monkeypatch
):
    """Invariant 20: the puts written down with the shares beside them (240), the broker's record
    that both were exercised, and the account two hundred shares down: delivered. The forty left
    are the stop's in full - not held back a second time for puts that already took theirs. While
    the record says exercised and the shares are all still there, they are owed and not sold."""
    broker, _, stop, closed_at, held, at = await on_the_last_day_of_its_puts(engine, monkeypatch)
    today, strike = market_day().isoformat(), stop["price"] + 5
    broker.shares["NVDA"] = 240.0
    await engine.research.refresh_portfolio()
    at(15, 55)
    await engine.planner.watch(["NVDA"])
    record = engine.store.put_settlement("NVDA", engine.research.account["id"])
    assert (record["day"], record["shares"], record["account"]) == (
        today,
        240.0,
        engine.research.account["id"],
    )

    async def option_events(symbol: str, expiry: str) -> list[dict]:
        return [{"kind": "exercised", "option": "put", "strike": strike, "expiry": expiry, "contracts": 2.0}]

    # A newly booted host still reads the broker's first answer immediately.
    monkeypatch.setattr("advisor.planner.monotonic", lambda: 100.0)
    broker.option_events = option_events
    held.clear()
    await engine.research.refresh_portfolio()
    at(16, 5)
    monkeypatch.setattr("advisor.trading.session_over", lambda: True)
    closed_at(stop["price"] - 1.0)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent  # the forty no put answered for; the two hundred owed are not sold
    assert (sent["side"], sent["qty"]) == ("sell", "40")
    assert (await engine.stock("NVDA"))["plan"]["settling"]["shares"] == 200
    # The shares have left, and the account's executions since the bell show the stop's forty and
    # no other sale: accounted for, and nothing more is in doubt.
    broker.shares["NVDA"] = 0.0
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert (await engine.stock("NVDA"))["plan"]["settling"]["shares"] == 0  # no executions to go by yet

    async def settlement_sales(symbol: str, since: str) -> float:
        assert symbol == "NVDA" and since == record["at"]
        return 40.0

    broker.settlement_sales = settlement_sales
    engine.planner._events_asked.clear()
    await engine.planner.watch(["NVDA"])
    assert (await engine.stock("NVDA"))["plan"]["settling"] is None
    assert engine.store.put_settlement("NVDA", engine.research.account["id"]) is None


async def on_the_last_day_of_its_puts(engine: Engine, monkeypatch) -> Any:
    """``a_closing_stop`` with two puts over the stop that expire today, and the planner's clock in
    the test's hands: ``at(hour, minute)`` is that time in New York. ``held`` is what the account
    holds of them: emptied, they are gone from it with the next reading."""
    broker, _, advisory, stop, closed_at = await a_closing_stop(engine, monkeypatch)
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5, "expiry": market_day().isoformat()}]
    broker.held_options = lambda: list(held)
    await engine.research.refresh_portfolio()

    def at(hour: int, minute: int) -> None:
        moment = datetime(2026, 11, 30, hour, minute, tzinfo=MARKET_TZ)  # the Monday of ``a_closing_stop``
        monkeypatch.setattr("advisor.planner.utcnow", lambda: moment)
        monkeypatch.setattr("advisor.planner.is_market_open", lambda: 9 <= hour < 16)

    return broker, advisory, stop, closed_at, held, at


async def test_puts_the_account_had_at_the_bell_on_their_last_day_stand_in_that_evening_however_soon_they_go(
    engine: Engine, monkeypatch
):
    """Invariant 20: on the last day of puts that stand in for the stop, how the account last had
    them is kept in mind reading by reading while the session is on. Gone from the account by the
    very first reading after the bell, they stand in that evening all the same: they could not be
    sold any more, so the broker has begun on them, and the shares it still shows may be on their
    way out. The stop's order is not sent."""
    broker, advisory, stop, closed_at, held, at = await on_the_last_day_of_its_puts(engine, monkeypatch)
    today = market_day().isoformat()
    at(15, 55)
    await engine.planner.watch(["NVDA"])
    kept = [{"kind": "put", "strike": stop["price"] + 5, "expiry": today, "contracts": 2.0}]
    assert engine.store.last_day_puts("NVDA", today) == kept
    # The bell rings; the first reading after it shows the shares and no puts, the close under the stop.
    held.clear()
    await engine.research.refresh_portfolio()
    assert engine.research.option_holdings == {}
    at(16, 5)
    closed_at(stop["price"] - 1.0)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and engine.store.plan_states(advisory["id"]) == {}
    assert engine.store.standing("NVDA")[0]["status"] == "armed"
    assert "到期的看跌期权待核实，卖单不执行" in engine.store.alerts(limit=1)[0]["title"]
    assert (await engine.stock("NVDA"))["plan"]["stop"]["covered"]["until"] == today


async def test_puts_sold_before_the_bell_on_their_last_day_stand_in_for_nothing_that_evening(
    engine: Engine, monkeypatch
):
    """Invariant 20: puts sold while the session is on are gone for good, and what was kept in mind
    of them is forgotten with the first reading that no longer shows them. A close under the stop
    that evening sends the order as it was confirmed: the stop is all that speaks for the shares."""
    broker, advisory, stop, closed_at, held, at = await on_the_last_day_of_its_puts(engine, monkeypatch)
    at(15, 40)
    await engine.planner.watch(["NVDA"])
    today = market_day().isoformat()
    assert engine.store.last_day_puts("NVDA", today)[0]["contracts"] == 2.0
    held.clear()  # sold at ten to four
    await engine.research.refresh_portfolio()
    # While the session is on, only the account speaks: what is kept in mind is for after the bell.
    assert (await engine.stock("NVDA"))["plan"]["stop"].get("covered") is None
    at(15, 52)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today) is None and broker.sent == []
    at(16, 5)
    closed_at(stop["price"] - 1.0)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "200")
    assert engine.store.plan_states(advisory["id"])["s1"]["status"] == "done"


async def test_on_the_evening_of_their_last_day_a_stop_still_spares_the_shares_the_puts_answered_for(
    engine: Engine, monkeypatch
):
    """Invariant 20: on the last day of puts that answer for a part of the holding, the account may
    show the shares without the puts once the bell has rung, while the broker is still exercising
    them. The stop is then for the shares the puts left out when the bell rang, and for no others:
    the planner and the desk both go by what was written down of them, never by a listing that has
    lost them, and what was written down is not made less once the bell has rung."""
    broker, advisory, stop, closed_at, held, at = await on_the_last_day_of_its_puts(engine, monkeypatch)
    today = market_day().isoformat()
    broker.shares["NVDA"] = 280.0  # eighty more than the two puts are for
    await engine.research.refresh_portfolio()
    at(15, 55)
    await engine.planner.watch(["NVDA"])
    kept = [{"kind": "put", "strike": stop["price"] + 5, "expiry": today, "contracts": 2.0}]
    assert engine.store.last_day_puts("NVDA", today) == kept and broker.sent == []

    # The bell rings, on the desk's clock as on the planner's. The first reading after it shows one of
    # the two puts, the next neither: what was written down stands.
    at(16, 5)
    monkeypatch.setattr("advisor.trading.session_over", lambda: True)
    closed_at(stop["price"] + 1.0)
    held[0] = held[0] | {"contracts": 1.0}
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    held.clear()
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert engine.research.option_holdings == {} and engine.store.last_day_puts("NVDA", today) == kept
    covered = (await engine.stock("NVDA"))["plan"]["stop"]["covered"]
    assert (covered["shares"], covered["left_out"], covered["until"]) == (200, 80, today)

    # The session closed under the stop. The eighty shares no put answered for are sold; the two
    # hundred an exercise may be taking are not, though the account lists them and no put.
    closed_at(stop["price"] - 1.0)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert engine.store.plan_states(advisory["id"])["s1"]["status"] == "done"
    said = engine.store.alerts(limit=1)[0]["body"]
    assert f"{today} 到期的 2 张看跌期权是否已经行权交割还没有核实，账户里有 200 股" in said


async def test_a_stop_that_sold_what_no_put_answers_for_waits_again_while_the_puts_keep_the_rest(
    engine: Engine, session_open
):
    """Invariants 1 and 20: a stop is in effect for the shares no put answers for. Once those are
    sold, what is left of the holding is the puts' to answer for: the stop was not carried out for
    those shares, so it does not stand as done. It is back to waiting, asleep, as soon as the
    account shows every share held under a put - not before - and nothing more is said. It can then
    be confirmed for in advance again, and that order goes when the puts are gone."""
    broker, desk, stop, soon, held, _, state, on_file = await puts_for_a_part(engine)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent[0]["qty"] == "80" and state()["s1"] == "done" and on_file() == ["fired"]
    told = len(engine.store.alerts(limit=30))
    # While the account still shows the eighty - the sale has not gone through - the stop stays as it is.
    broker.shares["NVDA"] = 280.0
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert state()["s1"] == "done"
    # The sale is booked: two hundred shares, every one under a put. The line waits again, and sleeps.
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    line = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (state()["s1"], line["status"], line["covered"]["left_out"]) == ("waiting", "waiting", 0)
    for _ in range(2):
        await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and state()["s1"] == "waiting"
    assert len(engine.store.alerts(limit=30)) == told  # they were told when the stop's price came
    (loose,) = engine.planner.unattended()  # and while the puts last, nothing is asked of them for it
    assert loose["rest"] == [] and all("止损" not in line for line in loose["confirm"])

    # The confirmation was used up by the one sale. For the shares under the puts it is given again,
    # and that order waits as any does while they answer for every share.
    again = await confirmed_for(engine, desk, engine.store.watch("NVDA"), line)
    assert f"现在全部 200 股都由看跌期权保护到 {soon}" in again["estimate"]
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1 and sorted(on_file()) == ["armed", "fired"]
    # The puts are gone, the price still under the stop: now it is the stop's to act.
    held.clear()
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert [sent["qty"] for sent in broker.sent] == ["80", "200"] and broker.shares["NVDA"] == 0.0
    assert "保护现在不在了" in engine.store.alerts(limit=1)[0]["body"]


async def test_an_order_for_a_sleeping_stop_that_lapses_before_the_puts_do_is_said_to_confirm_nothing(
    engine: Engine,
):
    """Invariants 1 and 20: an order confirmed for a stop that sleeps under puts for every share
    cannot go while they last, and the stop takes effect the day after their last. An order that is
    out of service by then is confirmed for nothing, and the reader is told so before they confirm.
    One that outlasts the puts is not remarked on, and neither is one for a stop that is in effect
    for a part of the holding today, or one under a spread, which ends at a price."""
    broker, desk, stop, soon, held, _, _, _ = await puts_for_a_part(engine, shares=200.0, confirm=False)
    watch = engine.store.watch("NVDA")
    ticket = {key: value for key, value in stop["advance"].items() if value is not None}
    terms = {"step_id": stop["id"], "branch": "due"}
    terms |= engine.planner.standing_terms("NVDA", stop["id"], "due", False)

    async def warned(days: float) -> bool:
        shown = await desk.prepare_standing(watch, ticket, **terms, days=days)
        said = f"看跌期权保护到 {soon}：保护期间它不会发出，保护结束之前它就过期了，等于没有授权"
        return any(said in note and "最长 60 天" in note for note in shown["cautions"])

    assert await warned(1) and not await warned(10)
    # Out of service in the course of the puts' last day: the stop takes effect the day after.
    noon = datetime.fromisoformat(f"{soon}T12:00:00").replace(tzinfo=MARKET_TZ)
    assert await warned((noon - utcnow()) / timedelta(days=1))
    # A spread among the puts ends at a price, which may come any day: nothing to remark on either.
    spread_under(held, stop, 2.0)
    await engine.research.refresh_portfolio()
    assert not await warned(1)
    held.pop()
    broker.shares["NVDA"] = 280.0  # eighty shares no put answers for: the stop is in effect for those
    await engine.research.refresh_portfolio()
    assert not await warned(1)


async def test_a_stop_that_waits_again_under_puts_has_spoken_and_the_plan_buys_nothing_more(
    engine: Engine, session_open
):
    """Invariant 20: once a stop has spoken the plan buys nothing more, and a stop set back to wait
    under the puts has spoken all the same. With the price back over it and under a tranche's, that
    tranche is not reported due and the order confirmed for it in advance is not sent - exactly as
    while the stop stood as done. Setting the stop back to waiting by hand is the reader's word
    that it has not spoken."""
    broker, desk, stop, _, _, _, state, on_file = await puts_for_a_part(engine)
    watch = engine.store.watch("NVDA")
    # The reader asks for four whole lots, so that the tranches have shares to buy on top of the 280.
    engine.planner.set_multiplier(watch, engine.store.latest_advisory("NVDA")["id"], 1, lots=4)
    lowest = (await engine.stock("NVDA"))["plan"]["entries"][-1]
    await confirmed_for(engine, desk, watch, lowest)
    priced(engine, stop["price"] - 0.5)  # straight through every tranche, and the stop
    await engine.planner.watch(["NVDA"])
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert [sent["side"] for sent in broker.sent] == ["sell"] and state()["s1"] == "waiting"
    told = len(engine.store.alerts(limit=30))
    priced(engine, lowest["price"] - 0.1)  # over the stop again, and under every tranche
    for _ in range(2):
        await engine.planner.watch(["NVDA"])
    assert [sent["side"] for sent in broker.sent] == ["sell"]
    assert state().get(lowest["id"], "waiting") == "waiting" and sorted(on_file()) == ["armed", "fired"]
    assert len(engine.store.alerts(limit=30)) == told
    # The page is told so of every tranche, and nothing presses the reader to arrange an order for
    # one: none is offered to confirm in advance, and none is taken at the door.
    shown = (await engine.stock("NVDA"))["plan"]
    assert shown["stop"]["verdict"] == {"spoke": True} and not shown["stop"]["stopped"]
    assert [(entry["stopped"], entry["advance"]) for entry in shown["entries"]] == [(True, None)] * 3
    (loose,) = engine.planner.unattended()
    assert not any("买入" in line for line in loose["rest"] + loose["confirm"])
    with pytest.raises(ValueError, match="止损位已经到过，不再自动买入"):
        engine.planner.standing_terms("NVDA", lowest["id"], "due", False)
    # The reader says the stop has not spoken: the tranche's price is there, and its order goes.
    engine.planner.settle("NVDA", "s1", "waiting")
    assert not any(entry["stopped"] for entry in (await engine.stock("NVDA"))["plan"]["entries"])
    await engine.planner.watch(["NVDA"])
    assert [sent["side"] for sent in broker.sent] == ["sell", "buy"]


async def test_a_stop_that_spoke_stops_only_the_tranches_that_still_wait_for_their_price(
    engine: Engine, session_open
):
    """Invariant 20: that the plan buys nothing more once its stop has spoken is said of the tranches
    whose price is still waited for, and of nothing else. One that had come due before waits for the
    reader's hand as it did, with its order; and a buy an awaited outcome would call for at once is
    theirs to confirm for that outcome, as it was. Neither is said to be stopped."""
    due = (utcnow() + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "听证过关了吗？", "加一批", "维持现状", id="e1")
    at_once = {"price": None, "weight_pct": 25, "why": "过关就加一批", "after": ["e1.a"], "until": []}
    broker, desk, watch, advisory = await a_live_plan(engine, checkpoints=[hearing], entries=[at_once])
    engine.settings.update({"trading": {"max_order_pct": 100, "standing": True}})
    # The reader asks for two whole lots, so that every tranche has shares to buy on top of the forty.
    engine.planner.set_multiplier(watch, advisory["id"], 1, lots=2)
    plan = (await engine.stock("NVDA"))["plan"]
    first, stop = plan["entries"][0], plan["stop"]
    assert [(entry["stopped"], bool(entry["advance"])) for entry in plan["entries"]] == [(False, True)] * 3
    priced(engine, first["price"] - 0.01)  # the first tranche's price comes: it waits for the reader's hand
    await engine.planner.watch(["NVDA"])
    priced(engine, stop["price"] - 0.5)  # and then the stop's, through the tranches under it
    await engine.planner.watch(["NVDA"])
    assert broker.sent == []  # nothing was confirmed for any of it

    shown = (await engine.stock("NVDA"))["plan"]
    assert shown["stop"]["status"] == "due"
    assert [(entry["status"], entry["stopped"]) for entry in shown["entries"]] == [
        ("due", False),
        ("waiting", True),
        ("waiting", True),
    ]
    assert shown["entries"][0]["order"]["side"] == "buy" and shown["entries"][1]["advance"] is None
    (act,) = shown["graph"]["events"][0]["outcomes"][0]["acts"]
    assert not act["stopped"] and act["advance"]["side"] == "buy"
    terms = engine.planner.standing_terms("NVDA", "c1", "a")  # for that outcome, as before
    prepared = await desk.prepare_standing(watch, act["advance"], step_id="c1", branch="a", **terms)
    assert desk.authorise(watch, prepared["confirmation"])


async def test_a_stop_handed_on_as_done_by_the_plan_before_waits_again_under_the_puts(
    engine: Engine, session_open
):
    """Invariant 20: a new plan that keeps the stop where it was takes over what had become of it
    (``plan.carried``). A stop that stands as done because the shares no put answered for were sold
    is not done with for the shares under the puts: in the plan that follows as well, it is back to
    waiting once every share held is under a put - and has spoken there too: that plan buys nothing
    more, as it would not have with the stop handed on as done, and neither does the one after it."""
    broker, _, stop, _, _, _, _, _ = await puts_for_a_part(engine)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent[0]["qty"] == "80"
    # The analysis the stop called for is written before the sale is booked, and keeps the stop.
    after = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="plan", news_ids=[])
    assert after["analysis"]["plan"]["stop"]["price"] == stop["price"]
    assert engine.store.plan_states(after["id"])["s1"]["status"] == "done"
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert engine.store.plan_states(after["id"])["s1"]["status"] == "waiting"
    line = (await engine.stock("NVDA"))["plan"]["stop"]
    assert (line["status"], line["covered"]["left_out"], bool(line["advance"])) == ("waiting", 0, True)
    lowest = (await engine.stock("NVDA"))["plan"]["entries"][-1]
    priced(engine, lowest["price"] - 0.1)  # over the stop again, and under every tranche
    await engine.planner.watch(["NVDA"])
    assert {row["status"] for row in engine.store.plan_states(after["id"]).values()} == {"waiting"}
    later = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="plan", news_ids=[])
    assert later["id"] != after["id"]
    assert engine.store.plan_states(later["id"])["s1"]["verdict"] == {"spoke": True}
    await engine.planner.watch(["NVDA"])
    assert {row["status"] for row in engine.store.plan_states(later["id"]).values()} == {"waiting"}


async def test_a_stop_dealt_with_by_hand_waits_again_under_the_puts_and_one_set_aside_stays_so(
    engine: Engine, session_open
):
    """Invariant 20: whoever dealt with the shares no put answers for - an order confirmed in
    advance, the reader's hand, or the reader buying the puts those shares lacked - once every share
    held is under a put the stop waits again, asleep. A stop the reader set aside is theirs, and
    stays as they left it."""
    broker, _, stop, _, held, _, state, _ = await puts_for_a_part(engine, confirm=False)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert state()["s1"] == "due" and broker.sent == []
    # The reader buys a third put instead of selling: nothing is left out, and the stop sleeps - found
    # so with the next refresh of the quotes, as it is by the clock, and without another word.
    told = len(engine.store.alerts(limit=30))
    held[0] = held[0] | {"contracts": 3.0}
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert state()["s1"] == "waiting" and engine.planner.pending() == []
    assert len(engine.store.alerts(limit=30)) == told and broker.sent == []
    # One of the three is sold again: eighty shares are left out, and the stop is due for them.
    held[0] = held[0] | {"contracts": 2.0}
    await engine.research.refresh_portfolio()
    await engine.planner.watch(["NVDA"])
    assert state()["s1"] == "due"
    assert "现在有一部分持仓不在保护之内，止损对这一部分重新生效" in engine.store.alerts(limit=1)[0]["body"]
    # This time they sell the eighty by hand, and the page marks the step done, as for any order
    # sent to be filled now. Until the account shows the sale, done it stays.
    engine.planner.settle("NVDA", "s1", "done")
    await engine.planner.tick()
    assert state()["s1"] == "done"
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert state()["s1"] == "waiting" and broker.sent == []
    kept = engine.store.plan_states(engine.store.latest_advisory("NVDA")["id"])
    assert kept["s1"]["verdict"] == {"spoke": True}  # it waits again, and has spoken all the same
    engine.planner.settle("NVDA", "s1", "skipped")
    await engine.planner.tick()
    await engine.planner.watch(["NVDA"])
    assert state()["s1"] == "skipped"
    # What the reader says of the stop is all there is to say of it: nothing is kept beside it.
    assert engine.store.plan_states(engine.store.latest_advisory("NVDA")["id"])["s1"]["verdict"] is None


async def test_a_stop_and_a_target_are_not_one_order_while_puts_stand_in_for_the_stop(engine: Engine):
    """Invariants 12 and 20: a holder's stop and the one target that sells everything are one order
    at the broker, for all that is held, and that order knows nothing of puts. While puts the
    account holds stand in for the stop, the stop is for the shares they leave out, or asleep - so
    the two are not offered as one order: each is a line of its own, the stop's own order is of the
    shares no put answers for, and neither line counts as one that could be left with the broker."""
    broker, _, _, _ = await a_live_plan(engine, sell_pct=100)
    broker.shares["NVDA"] = 280.0
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert (stop["how"], target["how"]) == ("rest", "rest")
    assert stop["order"]["steps"] == ["t1", "s1"] and stop["order"]["shares"] == 280

    soon = (market_day() + timedelta(days=4)).isoformat()
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "expiry": soon}
    held = [put | {"strike": stop["price"] + 5, "contracts": 2.0}]
    broker.held_options = lambda: list(held)
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert (stop["how"], target["how"]) == ("watch", "watch")
    assert "steps" not in stop["order"] and "steps" not in target["order"]
    assert (stop["order"]["type"], stop["order"]["shares"], stop["order"]["stop_loss"]) == ("stop", 80, None)
    assert (target["order"]["type"], target["order"]["stop_loss"]) == ("limit", None)
    (listed,) = engine.planner.unattended()
    assert listed["rest"] == [] and len(listed["confirm"]) == 2

    # Puts for every share: the stop sleeps, and still the two are not one order for all that is held.
    held[0] = held[0] | {"contracts": 3.0}
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert (plan["stop"]["how"], plan["targets"][0]["how"]) == ("watch", "watch")
    assert "steps" not in plan["targets"][0]["order"] and plan["stop"]["covered"]["left_out"] == 0
    (listed,) = engine.planner.unattended()
    assert listed["rest"] == [] and len(listed["confirm"]) == 1  # the target; the puts attend to the stop


@pytest.mark.parametrize("counted", [False, True])
async def test_a_stop_sells_the_shares_no_put_answers_for_where_calls_were_sold_over_the_others(
    engine: Engine, session_open, counted: bool
):
    """Invariants 1 and 20: a collar over a part of the holding - puts held and calls sold for the
    same two hundred shares - leaves eighty that neither is over. The shares the calls hold are out
    of what the broker lets be sold already: they are not taken off a second time as the puts' own,
    and the stop sells the eighty, by our own count of what can be sold or by the broker's."""
    broker, _, stop, soon, held, _, state, on_file = await puts_for_a_part(engine)
    sold = {"underlying": "NVDA", "contract": "NVDA-CALL", "kind": "call", "expiry": soon}
    held.append(sold | {"strike": round(stop["price"] * 1.4, 2), "contracts": -2.0})
    if counted:
        broker.available["NVDA"] = 80.0
    await engine.research.refresh_portfolio()
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert state()["s1"] == "done" and on_file() == ["fired"]
    body = engine.store.alerts(limit=1)[0]["body"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in body and "卖不到它们" not in body


@pytest.mark.parametrize("counted", [False, True])
async def test_a_stop_sells_no_more_of_the_shares_no_put_answers_for_than_the_broker_lets_be_sold(
    engine: Engine, session_open, counted: bool
):
    """Invariants 1 and 20: the shares no put answers for are the most a stop may sell, never a
    promise that they can be sold. Of three hundred and eighty held, puts answer for two hundred
    and calls were sold over three hundred: a hundred of the hundred and eighty left out stand
    under a call, the stop sells the eighty the broker lets be sold, and the reader is told of
    the hundred."""
    broker, _, stop, soon, held, _, state, on_file = await puts_for_a_part(engine, shares=380.0)
    sold = {"underlying": "NVDA", "contract": "NVDA-CALL", "kind": "call", "expiry": soon}
    held.append(sold | {"strike": round(stop["price"] * 1.4, 2), "contracts": -3.0})
    if counted:
        broker.available["NVDA"] = 80.0
    await engine.research.refresh_portfolio()
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "80")
    assert state()["s1"] == "done" and on_file() == ["fired"]
    body = engine.store.alerts(limit=1)[0]["body"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in body and "另有 100 股被未成交的卖单" in body


async def test_a_stop_and_an_order_at_the_broker_never_sell_the_same_unprotected_share_twice(
    engine: Engine, session_open
):
    """Invariants 1 and 20: shares an open sell order already lays claim to come off the shares no
    put answers for. With every order at the broker filled and the stop's sale too, the shares the
    puts answer for are still there: of eighty left out with thirty on sale already, fifty are
    sold, and the reader is told of the thirty."""
    broker, _, stop, soon, _, _, _, _ = await puts_for_a_part(engine)
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    broker.working = [
        resting("55555555-5555-4555-8555-555555555555", "sell", "limit", 30, limit=target["price"])
    ]
    await engine.research.refresh_portfolio()
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["type"], sent["qty"]) == ("sell", "market", "50")
    body = engine.store.alerts(limit=1)[0]["body"]
    assert f"2 张看跌期权保护着 200 股到 {soon}" in body and "另有 30 股被未成交的卖单" in body


async def a_touch_stop_on_the_last_day_of_its_puts(engine: Engine, monkeypatch) -> Any:
    """Two hundred shares under a plan whose stop is judged on a touch, the order for it confirmed in
    advance, and two puts over the stop that expire today. The planner's clock is in the test's
    hands (``at(hour, minute)``, in New York on a weekday) and so is the bell as the desk's own
    calendar has it, which has not rung; ``held`` is what the account holds of the puts."""
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    broker.shares["NVDA"] = 200.0
    await engine.research.refresh_portfolio()
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    put = {"underlying": "NVDA", "contract": "NVDA-PUT", "kind": "put", "contracts": 2.0}
    held = [put | {"strike": stop["price"] + 5, "expiry": market_day().isoformat()}]
    broker.held_options = lambda: list(held)
    await engine.research.refresh_portfolio()
    await confirmed_for(engine, desk, watch, stop)
    monkeypatch.setattr("advisor.trading.session_over", lambda: False)

    def at(hour: int, minute: int) -> None:
        moment = datetime(2026, 11, 30, hour, minute, tzinfo=MARKET_TZ)  # a Monday
        monkeypatch.setattr("advisor.planner.utcnow", lambda: moment)
        monkeypatch.setattr("advisor.planner.is_market_open", lambda: 9 <= hour < 16)

    return broker, desk, advisory, stop, held, at


async def test_on_a_day_that_closes_early_the_bell_is_the_brokers_to_ring(engine: Engine, monkeypatch):
    """Invariant 20: the puts the account had when the bell rang on their last day answer for their
    shares until that day is out. The bell is four o'clock by the calendar; on a day that closes
    early it rings sooner, and the broker's clock alone knows. So fewer puts in the account are
    taken to mean puts sold only while the broker's clock says the session is on: once it says that
    day's session is over, what was written down of them stands - for the planner, and for the desk
    by its own reading of the clock - and the stop is not sent from under an exercise."""
    broker, desk, advisory, stop, held, at = await a_touch_stop_on_the_last_day_of_its_puts(
        engine, monkeypatch
    )
    today = market_day()
    kept = [{"kind": "put", "strike": stop["price"] + 5, "expiry": today.isoformat(), "contracts": 2.0}]
    at(12, 30)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today.isoformat()) == kept
    # One o'clock: the session is over for the day, by the broker's clock and by nobody else's. The
    # first reading after that shows the shares and no puts, and the price is under the stop.
    later = today + timedelta(days=3)
    reopens = datetime(later.year, later.month, later.day, 9, 30, tzinfo=MARKET_TZ)
    broker.session = {"open": False, "next_open": reopens.isoformat()}
    held.clear()
    await engine.research.refresh_portfolio()
    assert engine.research.option_holdings == {}
    at(13, 30)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today.isoformat()) == kept
    assert broker.sent == [] and engine.store.plan_states(advisory["id"]) == {}
    assert engine.store.standing("NVDA")[0]["status"] == "armed"
    assert "到期的看跌期权待核实，卖单不执行" in engine.store.alerts(limit=1)[0]["title"]
    # The desk, told that the stop is due all the same, reads the clock itself and sends nothing.
    outcome = await desk.fire("NVDA", advisory["id"], "s1", "due")
    assert outcome["fired"] is False and outcome["asleep"]["shares"] == 200
    assert broker.sent == [] and engine.store.standing("NVDA")[0]["status"] == "armed"


async def test_an_account_that_could_not_be_read_takes_nothing_back_of_puts_on_their_last_day(
    engine: Engine, monkeypatch
):
    """Invariant 20: what is kept in mind of puts on their last day follows the account while the
    session is on - the account as it was read. A reading that was refused shows no account and so
    no puts: that is no sign that they were sold, and what was written down of them stays."""
    broker, _, _, _, _, at = await a_touch_stop_on_the_last_day_of_its_puts(engine, monkeypatch)
    today = market_day().isoformat()
    at(15, 40)
    await engine.planner.watch(["NVDA"])
    kept = engine.store.last_day_puts("NVDA", today)
    assert kept and kept[0]["contracts"] == 2.0
    # As a refused reading leaves the picture of the account (``Research.refresh_portfolio``).
    research = engine.research
    research.account, research.holdings, research.option_holdings, research.working = None, {}, {}, None
    at(15, 45)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today) == kept and broker.sent == []


async def test_a_clock_that_cannot_be_read_takes_nothing_back_of_puts_on_their_last_day(
    engine: Engine, monkeypatch
):
    """Invariant 20: before fewer puts in the account are taken to mean puts sold, the broker's
    clock is asked whether that day's session is still on. Where it cannot be read, or says nothing
    of the session, nothing is taken back, and it is asked again with the next reading."""
    broker, _, _, _, held, at = await a_touch_stop_on_the_last_day_of_its_puts(engine, monkeypatch)
    today = market_day().isoformat()
    at(12, 30)
    await engine.planner.watch(["NVDA"])
    kept = engine.store.last_day_puts("NVDA", today)
    assert kept and kept[0]["contracts"] == 2.0
    held.clear()
    await engine.research.refresh_portfolio()
    answers = broker.clock

    async def silent() -> dict:
        raise SourceError("alpaca", "timed out", 504)

    async def says_nothing() -> dict:
        return {"next_open": None}

    for minute, unreadable in ((35, silent), (40, says_nothing)):
        broker.clock = unreadable  # type: ignore[method-assign]
        at(12, minute)
        await engine.planner.watch(["NVDA"])
        assert engine.store.last_day_puts("NVDA", today) == kept
    # It answers again, and the session is on: they were sold, and what was kept of them is forgotten.
    broker.clock = answers  # type: ignore[method-assign]
    at(12, 45)
    await engine.planner.watch(["NVDA"])
    assert engine.store.last_day_puts("NVDA", today) is None and broker.sent == []


async def an_options_plan(engine: Engine, monkeypatch, options: dict) -> Any:
    """A plan for NVDA on an account that may trade options, with orders, option orders and orders
    confirmed in advance switched on and the planner wired to the desk; and the planner's clock in
    the test's hands: ``at(hour, minute)`` is that time in New York on a weekday, a little later by
    the monotonic clock each time, so that what is asked every few minutes is asked again."""
    broker = OptionBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.planner.execute, engine.planner.ended = desk.fire, desk.ended  # as ``create_app`` wires them
    engine.settings.update({"plan": {"availability": "anytime"}})
    engine.settings.update({"trading": {"options": True, "standing": True}})
    engine.llm.reply = planned(engine.research.quote("NVDA")["price"], options=options)
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    day = market_day()
    while day.weekday() >= 5:
        day += timedelta(days=1)
    clock = {"now": utcnow(), "ticks": 0.0}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    monkeypatch.setattr("advisor.planner.monotonic", lambda: clock["ticks"])

    def at(hour: int, minute: int) -> None:
        clock["now"] = datetime(day.year, day.month, day.day, hour, minute, tzinfo=MARKET_TZ)
        clock["ticks"] += 301.0

    return broker, desk, watch, advisory, at


async def in_advance(engine: Engine, desk: Desk, watch: dict, step: str, kind: str, ticket: dict) -> dict:
    """Confirm an option order in advance for one use of the card, as the door in ``api.py`` does;
    returns what the reader was shown."""
    terms = engine.planner.option_terms("NVDA", step, kind)
    shown = await desk.prepare_option_standing(watch, ticket, branch=kind, **terms)
    desk.authorise(watch, shown["confirmation"])
    return shown


async def test_an_option_order_confirmed_in_advance_goes_once_when_the_session_is_on_and_within_its_limit(
    engine: Engine, monkeypatch
):
    """Invariants 1 and 20: an option order may be confirmed in advance, for a use the plan's card
    offers. It needs the switches for orders, for option orders and for orders confirmed in advance;
    it is checked when confirmed as far as that day can tell, and nothing is sent. It waits for the
    regular session - the calendar says when to ask, the broker's clock whether it is on - and then
    goes once: priced from the quotes as they are and never past the limit confirmed, checked
    against the account at that moment, for the day. The reader hears of it at once, and again when
    it ends unfilled; nothing is sent a second time."""
    advice = NO_OPTIONS | {"protection": "put", "why": "事件前买保护。"}
    broker, desk, watch, advisory, at = await an_options_plan(engine, monkeypatch, advice)
    closed = {"open": False, "next_open": iso(utcnow() + timedelta(hours=12))}
    broker.session = closed  # the evening before: this is when it is confirmed

    # What it would wait for, and which uses the plan in force has a step for.
    terms = engine.planner.option_terms("NVDA", "position", "protective_put")
    assert (terms["advisory_id"], terms["step_id"], terms["notes"]) == (advisory["id"], "option:position", ())
    assert "常规交易时段开盘满 5 分钟后" in terms["condition"]
    aside = engine.planner.option_terms(
        "NVDA", "t1", "covered_call"
    )  # the reader's own idea, not the analyst's
    assert aside["step_id"] == "option:t1" and "还在、还没有处理" in aside["condition"]
    assert "不是这份计划的分析师建议的" in aside["notes"][0]
    for step, kind in (("t1", "protective_put"), ("position", "covered_call"), ("s1", "covered_call")):
        with pytest.raises(ValueError, match="没有可以这样用期权的那一步"):
            engine.planner.option_terms("NVDA", step, kind)
    for step, kind in (("b9", "cash_secured_put"), ("t1", "long_call"), ("position", "close")):
        with pytest.raises(ValueError, match="没有可以这样用期权的那一步"):
            engine.planner.option_terms("NVDA", step, kind)

    # Each switch is asked for: orders confirmed in advance, and option orders.
    for switch, said in (("standing", "预授权"), ("options", "提交期权委托")):
        engine.settings.update({"trading": {switch: False}})
        with pytest.raises(TradingRefused, match=said) as refused:
            await desk.prepare_option_standing(watch, TWO_PUTS, branch="protective_put", **terms)
        assert refused.value.status == 403
        engine.settings.update({"trading": {switch: True}})

    def waiting() -> dict:
        (row,) = engine.planner.unattended()
        return row

    assert waiting()["protect"] == ["保护性看跌"]  # advised, not held, and nothing confirmed for it yet
    # Its limit is held to the quotes like any limit, and its legs to the use it is confirmed as.
    with pytest.raises(TradingRefused, match="高出太多"):
        await desk.prepare_option_standing(
            watch, TWO_PUTS | {"limit_price": 4.0}, branch="protective_put", **terms
        )
    a_call = {"legs": [option_leg(CALL, "sell")], "contracts": 1, "limit_price": 1.50}
    with pytest.raises(TradingRefused, match="不是计划卡片上这种做法的委托"):
        await desk.prepare_option_standing(watch, a_call, branch="protective_put", **terms)

    shown = await desk.prepare_option_standing(watch, TWO_PUTS, branch="protective_put", **terms)
    assert shown["summary"].startswith("买入 2 张 NVDA") and "限价不高于 3.10，当日有效" in shown["summary"]
    assert (shown["estimate"], shown["condition"]) == (
        "按你确认的限价，最多付出 620 美元",
        terms["condition"],
    )
    said = "\n".join(shown["cautions"])
    for expected in ("不会再问你", "不会比你确认的限价差", "只发一次", "权利金是保护的成本", "立刻作废"):
        assert expected in said
    assert broker.option_sent == [] and engine.store.standing("NVDA") == []  # nothing yet
    desk.authorise(watch, shown["confirmation"])
    (filed,) = engine.store.standing("NVDA")
    assert (filed["status"], filed["step_id"], filed["branch"]) == (
        "armed",
        "option:position",
        "protective_put",
    )
    assert filed["ticket"] == {
        "legs": [option_leg(PUT, "buy")],
        "contracts": 2,
        "limit_price": 3.1,
        "expiry": contract_terms(PUT)["expiry"],
    }
    assert parse_iso(filed["expires_at"]) <= utcnow() + timedelta(days=7)
    with pytest.raises(TradingRefused, match="已经有一条期权预授权"):  # one for a use at a time
        await desk.prepare_option_standing(watch, TWO_PUTS, branch="protective_put", **terms)
    # It stands ready for the holding, as a put held would: the page stops asking, and shows it.
    assert waiting()["protect"] == []
    (on_card,) = (await engine.stock("NVDA"))["plan"]["overlays"]["standing"]
    assert (on_card["step"], on_card["kind"], on_card["status"], on_card["summary"]) == (
        "position",
        "protective_put",
        "armed",
        shown["summary"],
    )

    asked: list[bool] = []
    read_clock = broker.clock

    async def clock() -> dict:
        asked.append(broker.session["open"])
        return await read_clock()

    broker.clock = clock

    def status() -> str:
        return engine.store.standing("NVDA")[0]["status"]

    # Before the bell, and in its first minutes, nobody is even asked.
    for hour, minute in ((8, 0), (9, 31), (16, 5)):
        at(hour, minute)
        await engine.planner.tick()
    assert asked == [] and broker.option_sent == [] and status() == "armed"
    # A weekday by the calendar on which the broker's clock says closed - a holiday: it waits, and is
    # asked after again every few minutes, not at every tick.
    at(9, 36)
    await engine.planner.tick()
    await engine.planner.tick()
    assert asked == [False] and broker.option_sent == [] and status() == "armed"
    at(9, 42)
    await engine.planner.tick()
    assert asked == [False, False] and status() == "armed"

    # The session is on, and the put is cheaper than it was: it goes at the ask, within the limit
    # confirmed, for the day - once.
    broker.session = {"open": True, "next_open": None}
    broker.books[PUT] = {"bid": 2.40, "ask": 2.50}
    at(9, 48)
    await engine.planner.tick()
    (sent,) = broker.option_sent
    assert (sent["use"], sent["qty"], sent["type"], sent["limit_price"], sent["time_in_force"]) == (
        "protective_put",
        "2",
        "limit",
        "2.50",
        "day",
    )
    assert sent["client_order_id"].startswith("advisor-auto-") and status() == "fired"
    alert = engine.store.alerts(limit=1)[0]
    assert (alert["level"], alert["title"]) == ("urgent", "NVDA｜已按预授权提交期权委托")
    assert (
        "已按你的预授权向 Alpaca 提交订单：买入 2 张 NVDA" in alert["body"] and "限价 2.50" in alert["body"]
    )
    assert (
        "委托当日有效：今天收盘前没有成交就自动作废" in alert["body"]
        and "按你确认的限价挂出" not in alert["body"]
    )
    for minute in (54, 59):
        at(9, minute)
        await engine.planner.tick()
    assert len(broker.option_sent) == 1  # used up: nothing is sent a second time

    # The day ends with nothing filled. The reader hears of it at once and is told where to arrange
    # it again; no step of the plan was carried out by it, so none is set back; nothing is sent again.
    broker.known[sent["client_order_id"]] |= {"status": "expired", "shares": 2.0, "filled": 0.0}
    await engine.planner.follow(sent["client_order_id"])
    assert status() == "unfilled" and engine.store.plan_states(advisory["id"]) == {}
    alert = engine.store.alerts(limit=1)[0]
    assert alert["level"] == "urgent" and "按预授权提交的订单到期作废，没有成交" in alert["title"]
    assert "请在计划的“现在”里重新核对下单或预授权" in alert["body"]
    at(10, 5)
    await engine.planner.tick()
    assert len(broker.option_sent) == 1 and waiting()["protect"] == ["保护性看跌"]  # it is asked for again


async def test_an_option_order_confirmed_in_advance_is_checked_when_sent_and_ends_with_its_step_or_its_plan(
    engine: Engine, monkeypatch
):
    """Invariants 1 and 20: what an option order confirmed in advance meets when the session opens
    is checked then. Quotes past its limit: it goes at the limit confirmed, and says that it waits.
    An account that no longer covers it: nothing is sent, and the reader is told at once. A use that
    stands in for a step of the plan ends with that step. And a new plan keeps it only while it
    advises the same use; otherwise it is void with the reason."""
    advice = NO_OPTIONS | {"protection": "put", "why": "事件前买保护。"}
    broker, desk, watch, advisory, at = await an_options_plan(engine, monkeypatch, advice)

    def filed() -> dict:
        return engine.store.standing("NVDA")[0]

    def alert() -> dict:
        return engine.store.alerts(limit=1)[0]

    # Dearer at the open than the reader agreed to pay: it goes at their limit and no higher.
    await in_advance(engine, desk, watch, "position", "protective_put", TWO_PUTS)
    broker.books[PUT] = {"bid": 3.90, "ask": 4.00}
    at(9, 36)
    await engine.planner.tick()
    (sent,) = broker.option_sent
    assert sent["limit_price"] == "3.10" and filed()["status"] == "fired"
    assert "提交时的报价已经比你确认的限价差，委托按你确认的限价挂出" in alert()["body"]

    # The shares are sold before the session opens: a put bought for them would protect nothing.
    broker.books[PUT] = {"bid": 2.90, "ask": 3.10}
    await in_advance(engine, desk, watch, "position", "protective_put", TWO_PUTS)
    broker.shares["NVDA"] = 60.0
    at(9, 42)
    await engine.planner.tick()
    assert len(broker.option_sent) == 1 and filed()["status"] == "failed"
    assert (alert()["level"], alert()["title"]) == ("urgent", "NVDA｜预授权的期权委托没有提交")
    assert "现在的持仓不足一手" in alert()["body"] and "重新核对下单或预授权" in alert()["body"]
    at(9, 48)
    await engine.planner.tick()
    assert len(broker.option_sent) == 1  # a refusal uses it up as well: it is never tried again

    # A call sold in a target's place ends with that target: once the reader has dealt with the step
    # by hand, the order is void, and they are told.
    broker.shares["NVDA"] = 280.0
    broker.session = {"open": False, "next_open": iso(utcnow() + timedelta(hours=12))}
    a_call = {"legs": [option_leg(CALL, "sell")], "contracts": 1, "limit_price": 1.50}
    shown = await in_advance(engine, desk, watch, "t1", "covered_call", a_call)
    assert "限价不低于 1.50" in shown["summary"] and shown["estimate"] == "按你确认的限价，至少收入 150 美元"
    assert any("不是这份计划的分析师建议的" in caution for caution in shown["cautions"])
    assert (filed()["step_id"], filed()["branch"], filed()["status"]) == (
        "option:t1",
        "covered_call",
        "armed",
    )
    engine.planner.settle("NVDA", "t1", "done")
    broker.session = {"open": True, "next_open": None}
    at(9, 54)
    await engine.planner.tick()
    assert len(broker.option_sent) == 1 and (filed()["status"], filed()["detail"]) == (
        "void",
        "它对应的那一步已经处理",
    )
    assert (alert()["level"], alert()["title"]) == ("urgent", "NVDA｜预授权的期权委托作废，没有提交")
    # ... and the desk would not have sent it either, had the planner not looked first.
    engine.planner.settle("NVDA", "t1", "waiting")
    await in_advance(engine, desk, watch, "t1", "covered_call", a_call)
    engine.store.mark_step(advisory["id"], "NVDA", "t1", status="skipped")
    outcome = await desk.fire("NVDA", advisory["id"], "option:t1", "covered_call")
    assert outcome["fired"] is False and "预授权条件已经变化" in outcome["reason"]
    assert len(broker.option_sent) == 1 and filed()["status"] == "failed"

    # A new plan that advises the same protection keeps the order confirmed for it, under its own
    # id; one that advises none makes it void, and says why.
    await in_advance(engine, desk, watch, "position", "protective_put", TWO_PUTS)
    price = engine.research.quote("NVDA")["price"]
    engine.llm.reply = planned(price, options=advice)
    again = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert (filed()["status"], filed()["advisory_id"], filed()["step_id"]) == (
        "armed",
        again["id"],
        "option:position",
    )
    assert [row["id"] for row in again["context"]["standing"]["kept"]] == [filed()["id"]]
    engine.llm.reply = planned(price)
    plain = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert (filed()["status"], filed()["detail"]) == ("void", "新计划没有建议“保护性看跌”这种期权做法")
    (void,) = plain["context"]["standing"]["void"]
    assert void["why"] == filed()["detail"] and "限价不高于 3.10" in void["summary"]
    at(10, 0)
    await engine.planner.tick()
    assert len(broker.option_sent) == 1


async def test_an_option_order_is_confirmed_in_advance_and_taken_back_through_the_doors(
    engine: Engine, monkeypatch
):
    """Invariants 1 and 20, as the page reaches them: one door has an option order checked for a use
    of the plan's card, the door every order confirmed in advance goes through puts it on file, the
    card lists it by the use it is for, and the door that takes any such order back takes it back.
    Nothing is sent by any of it, and a use the plan has no step for is refused."""
    advice = NO_OPTIONS | {"protection": "put", "why": "事件前买保护。"}
    broker, _, _, _, _ = await an_options_plan(engine, monkeypatch, advice)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    stock = "/api/stocks/NVDA"
    door = stock + "/options/standing/confirmation"
    use = {"step": "position", "kind": "protective_put"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        await client.post("/api/login", json={"password": "correct horse"})
        no_step = await client.post(door, json=TWO_PUTS | {"step": "t9", "kind": "covered_call"})
        assert no_step.status_code == 400 and "没有可以这样用期权的那一步" in no_step.json()["detail"]
        far = await client.post(door, json=TWO_PUTS | use | {"limit_price": 4.0})
        assert far.status_code == 422 and "高出太多" in far.json()["detail"]
        assert (await client.post(door, json=TWO_PUTS)).status_code == 422  # says no use: not a request

        checked = await client.post(door, json=TWO_PUTS | use)
        assert checked.status_code == 200
        shown = checked.json()
        assert "限价不高于 3.10，当日有效" in shown["summary"] and "常规交易时段开盘" in shown["condition"]
        assert engine.store.standing("NVDA") == []  # checked, not yet confirmed
        answer = {"confirmation": shown["confirmation"], "confirmed": True}
        looked = []
        monkeypatch.setattr(engine, "confirmed_in_advance", looked.append)
        assert (await client.post(stock + "/standing", json=answer)).status_code == 200
        assert looked == ["NVDA"]  # whatever is put on file is looked at against the market at once
        (on_card,) = (await client.get(stock)).json()["plan"]["overlays"]["standing"]
        assert (on_card["step"], on_card["kind"], on_card["status"]) == (
            "position",
            "protective_put",
            "armed",
        )
        again = await client.post(door, json=TWO_PUTS | use)  # one to a step
        assert again.status_code == 409 and "已经有一条期权预授权" in again.json()["detail"]

        assert (await client.delete(f"{stock}/standing/{on_card['id']}")).status_code == 200
        (taken_back,) = (await client.get(stock)).json()["plan"]["overlays"]["standing"]
        assert taken_back["status"] == "revoked"
        assert (await client.post(door, json=TWO_PUTS | use)).status_code == 200  # free to confirm again
    assert broker.option_sent == []


async def test_protection_lasts_as_long_as_the_analyst_chose_or_else_past_the_next_event(engine: Engine):
    await a_plan_for(engine)
    price = engine.research.quote("NVDA")["price"]
    engine.research.holdings["NVDA"] |= {"shares": 280.0, "market_value": 280.0 * price}
    await engine.research.options_view("NVDA", price, 40.0, fresh=True)
    hearing, reply = (market_day() + timedelta(days=days) for days in (3, 16))
    events = [
        asking(f"{hearing} 15:30", "参院听证", "有没有新的违规？", "先卖一半", "不动", id="e1"),
        asking(f"{reply} 15:30", "答复期限", "有没有升级？", "再卖三成", "不动", id="e2"),
    ]
    # The analyst is shown what protection costs at a few expiries, and may choose one of them.
    shown = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])["options"]["overlay"]["protective_put"]
    far = shown[-1]["expiry"]
    assert len(shown) > 1 and far > f"{reply}"

    async def card_for(expiry: str) -> dict:
        said = NO_OPTIONS | {"protection": "put", "expiry": expiry, "why": "事件前买保护。"}
        engine.llm.reply = planned(price, events, options=said)
        await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="manual", news_ids=[])
        return (await engine.stock("NVDA"))["plan"]["overlays"]

    chosen = await card_for(far)
    put = chosen["plays"][0]
    assert (put["kind"], put["expiry"], put["advised"], put["chosen"]) == ("protective_put", far, True, True)
    assert chosen["chosen"] and put["spans"] is None
    # No choice, or one the chain does not list: the first expiry that outlives the next event with a date.
    for unsaid in ("", "2031-01-17"):
        card = await card_for(unsaid)
        put = card["plays"][0]
        assert (card["chosen"], card["spans"]["what"], put["chosen"]) == (False, "参院听证", False)
        assert put["spans"] == card["spans"]["day"] and far > put["expiry"] > put["spans"]
    # Once that event has an outcome, the next one still to come is what counts.
    engine.planner.resolve("NVDA", "c1", "b")
    assert (await engine.stock("NVDA"))["plan"]["overlays"]["spans"]["what"] == "答复期限"


async def test_a_plan_is_brought_to_whole_lots_at_the_readers_request_and_is_the_rules_size_again_at_theirs(
    engine, monkeypatch
):
    """An option contract stands for a hundred shares. The plan says what its next whole lot would take,
    and only the reader's own request brings it to one: through the door a multiple goes through, never
    together with one, for this advisory alone, and without anything being sent."""
    broker, _, _, advisory = await a_live_plan(engine, holding=False)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    stock = "/api/stocks/NVDA"
    uri = stock + "/plan/multiplier"
    data = {"advisory_id": advisory["id"], "multiplier": 1}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        await client.post("/api/login", json={"password": "correct horse"})
        initial = (await client.get(stock)).json()["plan"]
        offer = initial["budget"]["lot"]
        planned_shares = sum(entry["shares"] for entry in initial["entries"])
        assert initial["budget"]["lots"] == 0 and offer["lots"] == planned_shares // 100 + 1
        assert offer["buy_shares"] == offer["lots"] * 100 > planned_shares
        for invalid in (True, "1", 1.0, -1, 101):
            assert (await client.post(uri, json=data | {"lots": invalid})).status_code == 422
        refused = await client.post(uri, json=data | {"multiplier": 2, "lots": offer["lots"]})
        assert refused.status_code == 409 and "凑成整手" in refused.json()["detail"]
        assert (await client.post(uri, json=data | {"lots": offer["lots"]})).status_code == 200
        with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as reopened:
            saved = reopened.latest_advisory("NVDA")
            assert (saved["plan_lots"], saved["plan_multiplier"]) == (offer["lots"], 1)
        whole = (await client.get(stock)).json()
        bought = [entry["shares"] for entry in whole["plan"]["entries"]]
        assert sum(bought) == offer["buy_shares"] and whole["plan"]["total_shares"] == offer["lots"] * 100
        assert whole["plan"]["budget"]["lots"] == offer["lots"] and whole["plan"]["budget"]["lot"] == offer
        # What is drafted and what is confirmed in advance are for the tranche as it is now sized.
        first = whole["plan"]["entries"][0]
        assert whole["ticket"]["shares"] == first["shares"] == first["advance"]["shares"]
        # A multiple takes the lots' place, and the rule's own size is one request away.
        assert (await client.post(uri, json=data | {"multiplier": 2})).status_code == 200
        doubled = (await client.get(stock)).json()["plan"]
        assert (doubled["budget"]["lots"], doubled["budget"]["multiplier"]) == (0, 2)
        assert (await client.post(uri, json=data | {"lots": offer["lots"]})).status_code == 200
        assert (await client.post(uri, json=data)).status_code == 200
        assert (await client.get(stock)).json()["plan"]["budget"] == initial["budget"]
        assert broker.sent == [] and engine.store.order_history("NVDA") == []
        # A new plan starts from the rule's own size.
        assert (await client.post(uri, json=data | {"lots": offer["lots"]})).status_code == 200
        new_id = engine.store.add_advisory(advisory)
        assert engine.store.advisory(new_id)["plan_lots"] == 0


async def test_plan_multiplier_is_per_advisory_and_applies_to_previews_without_placing_orders(
    engine, monkeypatch
):
    event = asking(None, "财报", "上调指引？", "加一批", "等待", id="e1", when="财报公布时")
    broker, desk, watch, advisory = await a_live_plan(
        engine,
        holding=False,
        checkpoints=[event],
        entries=[{"price": None, "weight_pct": 25, "why": "买一批", "after": ["e1.a"], "until": []}],
    )
    # Give the first tranche room for 5.75 shares before rounding, regardless of the demo quote.
    first = advisory["analysis"]["plan"]["entries"][0]
    cap_fraction = advisory["analysis"]["position_cap_pct"] * advisory["conviction"] / 10_000
    equity = 5.75 * first["price"] / (cap_fraction * first["weight_pct"] / 100)
    account = broker.account

    async def fixed_equity():
        return (await account()) | {"equity": equity}

    monkeypatch.setattr(broker, "account", fixed_equity)
    await engine.research.refresh_portfolio()
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    engine.settings.update({"trading": {"max_order_pct": 100, "standing": True}})
    stock = "/api/stocks/NVDA"
    uri = stock + "/plan/multiplier"
    data = {"advisory_id": advisory["id"], "multiplier": 2}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        await client.post("/api/login", json={"password": "correct horse"})
        initial = (await client.get(stock)).json()["plan"]
        assert initial["budget"]["multiplier"] == 1
        for invalid in (True, "2", 2.0, 0, -1, 1.5, 2**53):
            assert (await client.post(uri, json=data | {"multiplier": invalid})).status_code == 422
        assert (await client.post(uri, json=data | {"multiplier": 2**53 - 1})).status_code == 409
        published = []
        monkeypatch.setattr(engine.planner, "_publish", lambda *args: published.append(args))
        assert (await client.post(uri, json=data)).status_code == 200
        assert (await client.post(uri, json=data)).status_code == 200
        assert published == [("plan", {"symbol": "NVDA"})]
        with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as reopened:
            saved = reopened.latest_advisory("NVDA")
            assert saved["plan_multiplier"] == 2 and saved["plan_starting_shares"] == 0
        scaled = (await client.get(stock)).json()
        assert scaled["ticket"]["shares"] == scaled["plan"]["entries"][0]["shares"]
        for before, after in (
            (initial, scaled["plan"]),
            (initial["graph"]["previews"]["c1.a"], scaled["plan"]["graph"]["previews"]["c1.a"]),
        ):
            # Twice the money, then whole shares: twice a tranche's shares, or one more where twice the
            # dollars reach another share. Never more money than twice the tranche's own.
            for was, now in zip(before["entries"], after["entries"], strict=True):
                assert 2 * was["shares"] <= now["shares"] <= 2 * was["shares"] + 1
                assert now["value"] <= 2 * initial["budget"]["target_value"] * was["weight_pct"] / 100 + 0.01
            assert after["budget"]["multiplier"] == 2
            assert after["budget"]["base_buy_shares"] == sum(e["shares"] for e in before["entries"])
        assert initial["entries"][0]["shares"] == 5 and scaled["plan"]["entries"][0]["shares"] == 11
        pre = await desk.prepare_plan(watch, tranche_tickets(scaled["plan"]))
        assert pre["notional"] == pytest.approx(scaled["plan"]["budget"]["deploying"], abs=0.01)
        assert pre["notional"] <= 2 * initial["budget"]["target_value"]
        # A separately confirmed step retains its ticket when the plan is resized.
        step = scaled["plan"]["entries"][0]
        authorization = await client.post(
            stock + "/standing/confirmation",
            json={"step": step["id"], "branch": "due", "ticket": step["advance"]},
        )
        assert authorization.status_code == 200
        confirmation = {"confirmation": authorization.json()["confirmation"], "confirmed": True}
        assert (await client.post(stock + "/standing", json=confirmation)).status_code == 200
        original = engine.store.standing("NVDA")[0]
        assert (await client.post(uri, json=data | {"multiplier": 3})).status_code == 200
        # A resting buy on another tranche also stays at its original quantity.
        resting = {
            "id": "resting",
            "symbol": "NVDA",
            "side": "buy",
            "type": "limit",
            "limit_price": initial["entries"][1]["price"],
            "shares": 1,
        }
        engine.research.working = [resting.copy()]
        fresh = (await client.get(stock)).json()
        assert fresh["plan"]["committed_buys"] == ["b1", "b2"]
        assert fresh["plan"]["entries"][0]["standing"][0]["shares"] == original["ticket"]["shares"]
        assert fresh["ticket"]["limit_price"] == fresh["plan"]["entries"][2]["order"]["limit_price"]
        assert engine.research.working == [resting]
        preview = fresh["plan"]["graph"]["previews"]["c1.a"]
        engine.planner.resolve("NVDA", "c1", "a")
        resolved = (await client.get(stock)).json()
        assert [(e["id"], e["shares"]) for e in resolved["plan"]["entries"]] == [
            (e["id"], e["shares"]) for e in preview["entries"]
        ]
        assert resolved["ticket"]["shares"] == preview["entries"][0]["shares"]
        engine.planner.resolve("NVDA", "c1", None)
        assert engine.store.standing_order(original["id"]) == original
        assert (await client.post(uri, json=data | {"multiplier": 1})).status_code == 200
        assert (await client.get(stock)).json()["plan"]["budget"] == initial["budget"]
        assert broker.sent == [] and broker.replaced == [] and broker.cancelled == []
        assert engine.store.order_history("NVDA") == []
        new_id = engine.store.add_advisory(advisory)
        assert (await client.post(uri, json=data)).status_code == 409
        assert engine.store.advisory(new_id)["plan_multiplier"] == 1


async def test_manual_research_includes_older_material_clusters_without_broadening_automatic_requests(engine):
    old = iso(utcnow() - timedelta(days=5))
    important = engine.store.add_news(article("older", "Disclosure", published_at=old, importance=99))
    other = {
        engine.store.add_news(article(f"story-{i}", f"Development {i}", importance=60)) for i in range(45)
    }
    engine.store.add_news(article("retold", "Retelling", importance=55, cluster_id=important))
    engine.store.add_news(article("noise", "Unimportant", importance=49))
    engine.store.add_news(
        article("outside", "Old filing", importance=99, published_at=iso(utcnow() - timedelta(days=8)))
    )
    engine.request_analysis("NVDA", trigger="scheduled")
    assert len(engine._queue.pop("NVDA")["news_ids"]) == 3
    engine.request_analysis("NVDA", trigger="manual")
    selected = engine._queue.pop("NVDA")["news_ids"]
    assert selected[0] == important and set(selected[1:]) == other
    engine.request_analysis("NVDA", trigger="manual", news_ids=[])
    assert engine._queue["NVDA"]["news_ids"] == []


async def test_analysis_carries_old_reader_and_future_notes_even_when_compaction_is_overdue(engine):
    notes = [
        {"date": "", "kind": "user", "text": "我希望长线持有"},
        {"date": "2099-01-01", "kind": "event", "text": "尚未到期的事件"},
        *({"date": "", "kind": "fact", "text": f"事实 {i}"} for i in range(45)),
    ]
    engine.store.add_background_notes("NVDA", notes)
    assert engine.dossier.due("NVDA")
    assert engine.dossier.material("NVDA")["notes"] == notes
    assert engine.dossier.view("NVDA")["carried_chars"] == sum(len(note["text"]) for note in notes)


async def test_manual_judgment_receives_both_ends_of_chain_and_unabridged_evidence(engine, monkeypatch):
    # Exercise the same queued job as the dashboard. The source lists a near put and a very long
    # call: neither absence of a Greek nor the comparison filter may hide the former from the model.
    engine.store.add_watch("NVDA", "NVIDIA CORP", None)
    await engine.research.refresh_quotes(["NVDA"])
    await engine.research.refresh_portfolio()
    expiry = (market_day() + timedelta(days=1400)).isoformat()
    rows = [
        {
            "symbol": "NVDA-NEAR-P",
            "kind": "put",
            "expiry": market_day().isoformat(),
            "strike": 110,
            "bid": None,
            "ask": None,
            "delta": None,
        },
        {
            "symbol": "NVDA-FAR-C",
            "kind": "call",
            "expiry": expiry,
            "strike": 50,
            "bid": 100,
            "ask": 101,
            "delta": 0.88,
            "gamma": 0.02,
            "vega": 0.17,
            "plan_quote": {
                "standard": True,
                "underlying": "NVDA",
                "quote_at": iso(utcnow()),
                "quote_feed": "opra",
            },
        },
    ]

    async def listed(symbol, spot):
        return {"contracts": rows, "scope": "listed", "complete": True, "issues": []}

    source = engine.research.market
    monkeypatch.setattr(source, "analysis_chain", listed, raising=False)
    quarters = [{"end": f"Q{n}", "value": n + 1} for n in range(8)]

    async def facts(cik):
        return {"available": False, "revenue_quarters": quarters, "net_income_quarters": quarters}

    monkeypatch.setattr(engine.research, "fundamentals", facts)
    for n in range(15):
        engine.store.add_news(
            article(
                f"coverage{n}", f"Event {n}", importance=60 if n < 6 else 20, content="A" * 3000 + f"tail-{n}"
            )
        )
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    result = (await settle(engine, "NVDA", 1))[0]
    material = json.loads(
        next(s for s in engine.llm.prompts if s.startswith("Material for this analysis:\n")).split("\n", 1)[1]
    )
    received = material["options"]["full_chain"]
    unpacked = [dict(zip(received["columns"], r, strict=True)) for r in received["rows"]]
    assert [r["symbol"] for r in unpacked] == ["NVDA-NEAR-P", "NVDA-FAR-C"]
    assert unpacked[0]["delta"] is None and unpacked[1]["vega"] == 0.17
    assert unpacked[1]["terms.standard"] is True and received["last_expiry"] == expiry
    assert len(material["trigger_news"]) == 6 and len(material["recent_news"]) == 15
    assert all("tail-" in r["excerpt"] for r in material["trigger_news"])
    assert (
        material["fundamentals"]["revenue_quarters"]
        == material["fundamentals"]["net_income_quarters"]
        == quarters
    )
    archived = result["context"]["evidence"]["options"]["full_chain"]
    assert archived["contracts_read"] == 2 and "rows" not in archived
    assert "full_chain" not in (engine.research.chain("NVDA") or {})

    async def denied(symbol, spot):
        raise SourceError("market", "unavailable", 403)

    monkeypatch.setattr(source, "analysis_chain", denied)
    fallback, _, _, _ = await engine.research.analysis_options(
        "NVDA", {"market": {"price": 130}}, max_order_pct=10
    )
    assert not fallback["complete"] and "source_error:403" in fallback["issues"]
    assert (
        fallback["scope"] == "cached_near_window"
        and fallback["read_at"] == engine.research.chain("NVDA")["at"]
    )


async def test_filing_used_for_research_upgrades_the_old_excerpt_and_keeps_it_on_refusal(engine, monkeypatch):
    from advisor.sources.sec import LEGACY_FILING_CHARS

    old = "x" * LEGACY_FILING_CHARS
    news_id = engine.store.add_news(article("legacy-filing", "Filing", source="sec", content=old))
    body = old + " material at the end of the release"

    async def refused(url):
        raise SourceError("sec", "forbidden", 403)

    async def available(url):
        return body

    monkeypatch.setattr(engine.sec, "filing_text", refused)
    await engine.analyst._load_filing_text([engine.store.news(news_id)])
    assert engine.store.news(news_id)["content"] == old and "sec_text" in engine.research.errors
    monkeypatch.setattr(engine.sec, "filing_text", available)
    await engine.analyst._load_filing_text([engine.store.news(news_id)])
    assert engine.store.news(news_id)["content"] == body and "sec_text" not in engine.research.errors


@pytest.mark.parametrize("fix_draft", [True, False])
async def test_nvda_advisory_is_published_only_after_account_and_same_outcome_checks(engine, fix_draft):
    """Exercise the real analysis writer, reviewer, rewrite and store boundary, with offline replies."""
    from test_core import Backend, make_llm

    from advisor import timing
    from advisor.llm import DraftRejected, Reply

    broker, _, watch, previous = await a_live_plan(engine)
    broker.held_options = list

    async def open_options(symbol):
        return []

    broker.open_option_orders = open_options
    point = asking(None, "正式季报", "是否按时提交，是否确认重述？", "继续持有", "挂买单", id="e1")
    point["outcomes"][0]["label"] = "按时提交且无问题"
    point["outcomes"][1]["label"] = "按时提交但有问题"
    base = analysis().model_dump()
    base["stance"] = "hold"
    base["action"].update(entry_low=None, entry_high=None)
    base["if_wrong"]["exit_condition"] = "正式季报确认财务重述时全部卖出。"
    draft = base["plan"]
    draft["events"] = [point]
    draft["options"].update(protection="put", why="建议用一张保护性看跌保护现有40股。")
    draft["entries"] = [{"price": 110.0, "weight_pct": 100, "why": "买入", "after": ["e1.b"], "until": []}]
    import copy

    fixed = copy.deepcopy(draft)
    fixed["entries"] = []
    fixed["options"].update(protection="none", why="现有40股不足整手，不能执行一张保护性看跌。")
    fixed["summary"] = "按时提交也要判断内容；确认重述则离场。"
    yes, no = fixed["events"][0]["outcomes"]
    yes.update(label="未确认重述", then="持有，不买入。")
    no.update(label="确认财务重述（无论是否按时提交）", then="卖出全部持股，撤掉买单。")
    fixed["exits"] = [
        {
            "kind": "sell",
            "price": None,
            "basis": "touch",
            "sell_pct": 100,
            "why": "确认重述",
            "after": ["e1.b"],
            "until": [],
        }
    ]
    calls = []

    class Canned(Backend):
        async def complete(self, system, user, schema, job):
            keys = list(schema["properties"])
            calls.append((job.task, keys[0]))
            if job.task == "draft_check":
                asked = json.loads(user)
                assert "_rule_codes" not in asked["account_checks"]
                assert asked["account_checks"]["shares"] == 40
                if len([t for t, _ in calls if t == "draft_check"]) == 1:
                    assert any("0 张" in r for r in asked["rule_findings"])
                # Even if the reviewer overlooks a conflict, the rules have the last word.
                body = {"issues": []}
            elif "edits" in keys:  # a rule's refusal is not put right as text: the plan is rewritten
                body = {"edits": [], "rewrite": []}
            elif "entries" in keys:
                body = fixed if fix_draft and sum(k == keys[0] for _, k in calls) > 1 else draft
            else:
                body = {k: base[k] for k in keys}
            return Reply(json.dumps(body, ensure_ascii=False), tokens=10)

    model = make_llm(Canned("test", []))
    engine.analyst._llm = model
    trace = timing.Attempt()
    try:
        with timing.using_attempt(trace):
            if fix_draft:
                saved = await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
                assert (
                    saved["context"]["draft_check"]["passed"]
                    and saved["context"]["draft_check"]["account_as_of"]
                )
                plan = saved["analysis"]["plan"]
                assert plan["options"]["protection"] == "none"
                assert "撤掉买单" in plan["checkpoints"][0]["outcomes"][1]["then"]
                assert saved["context"]["cost"]["tokens"] == 70  # the text edits are asked for first
            else:
                with pytest.raises(DraftRejected, match="发布前核对"):
                    await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
                assert engine.store.latest_advisory("NVDA")["id"] == previous["id"]
        checks = [s for s in trace.stages if s["name"] == "draft_check"]
        assert checks[0]["issue_counts"]["options"] >= 1
        assert sum(checks[0]["issue_counts"].values()) == checks[0]["issues"]
        assert bool(checks[1]["issue_counts"]) != fix_draft
        edits = next(s for s in trace.stages if s["name"] == "edits")
        assert "plan" in edits["rewrite"] and edits["rewrite_causes"]
        assert "40股" not in json.dumps(trace.stages, ensure_ascii=False)
        assert sum(t == "draft_check" for t, _ in calls) == 2
        assert not broker.sent
    finally:
        await model.close()


def drifting_account(broker: Any, drift) -> list[dict]:
    """Every read of the account comes back a little different, as a held position's prices move."""
    plain, read = broker.account, []

    async def account() -> dict:
        balances = drift(await plain(), len(read))
        read.append(balances)
        return balances

    broker.account = account
    return read


async def test_balances_that_drift_between_reviews_are_not_asked_for_again(engine):
    """MU on 2026-12-10: each review read the account afresh and asked for the newest cents."""
    from test_core import Backend, make_llm

    from advisor.llm import Reply

    broker, _, watch, previous = await a_live_plan(engine)
    read = drifting_account(
        broker, lambda a, n: a | {"options_level": 3, "options_buying_power": round(13_031.54 - 1.63 * n, 2)}
    )
    base = analysis().model_dump()
    seen: list[dict] = []

    class Canned(Backend):
        async def complete(self, system, user, schema, job):
            keys = list(schema["properties"])
            if job.task == "draft_check":
                seen.append(json.loads(user)["account_checks"])
                found = [] if len(seen) > 1 else [{"part": "plan", "problem": "计划摘要要改一处措辞"}]
                body = {"issues": found}
            elif "edits" in keys:
                body = {"edits": [{"path": "plan.summary", "text": "改正后的计划"}], "rewrite": []}
            elif "entries" in keys:
                body = base["plan"]
            else:
                body = {k: base[k] for k in keys}
            return Reply(json.dumps(body, ensure_ascii=False), tokens=10)

    model = make_llm(Canned("test", []))
    engine.analyst._llm = model
    try:
        saved = await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
    finally:
        await model.close()
    assert saved["id"] != previous["id"] and saved["analysis"]["plan"]["summary"] == "改正后的计划"
    # Each review read the account again, and both worked from what the writer was given.
    assert len(read) >= 3 and len({row["options_buying_power"] for row in read}) == len(read)
    figures = [checks["account"]["options_buying_power"] for checks in seen]
    assert figures == [read[0]["options_buying_power"]] * 2
    assert saved["context"]["draft_check"]["numbers_as_of"] == seen[0]["numbers_as_of"]
    assert not broker.sent


async def test_a_balance_that_changes_what_can_be_bought_during_review_stops_the_new_plan(engine):
    from test_core import Backend, make_llm

    from advisor.llm import DraftRejected, Reply

    broker, _, watch, previous = await a_live_plan(engine, holding=False)
    spot = engine.research.quote("NVDA")["price"]
    # Enough to buy the tranche when the writer was given the account; nothing at the review.
    drifting_account(broker, lambda a, n: a if n == 0 else a | {"buying_power": 1.0})
    base = analysis().model_dump()
    base["plan"]["entries"] = [
        {"price": round(spot + 5, 2), "weight_pct": 100, "why": "到价买入", "after": [], "until": []}
    ]
    reviews: list[dict] = []

    class Canned(Backend):
        async def complete(self, system, user, schema, job):
            keys = list(schema["properties"])
            if job.task == "draft_check":
                reviews.append(json.loads(user))
                body = {"issues": []}
            elif "entries" in keys:
                body = base["plan"]
            else:
                body = {k: base[k] for k in keys}
            return Reply(json.dumps(body, ensure_ascii=False), tokens=10)

    model = make_llm(Canned("test", []))
    engine.analyst._llm = model
    try:
        with pytest.raises(DraftRejected, match="账户资金的变化") as stopped:
            await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
    finally:
        await model.close()
    assert "正股买入" in str(stopped.value) and reviews == []
    assert engine.store.latest_advisory("NVDA")["id"] == previous["id"] and not broker.sent


async def test_the_draft_check_decides_the_same_in_either_language(engine, monkeypatch):
    from advisor import wording
    from advisor.llm import DraftRejected

    broker, _, watch, _ = await a_live_plan(engine, holding=False)
    spot = engine.research.quote("NVDA")["price"]
    plain = broker.account

    async def short_of_cash():
        return await plain() | {"buying_power": 1.0}

    broker.account = short_of_cash
    draft = analysis()
    raw = draft.model_dump()
    raw["plan"]["entries"] = [
        {"price": round(spot + 5, 2), "weight_pct": 100, "why": "买入", "after": [], "until": []},
    ]
    raw["plan"]["options"].update(protection="put", stock_replacement="NOT-LISTED")
    raw["plan"]["exits"] = [
        {"kind": "stop", "price": 90, "basis": "close", "sell_pct": 100, "why": "只退出短线仓。"}
    ]
    draft = type(draft).model_validate(raw)
    found = {}

    async def answer(schema, *, draft_check, **_):
        for language in ("zh", "en"):
            wording.use(language)
            found[language] = await draft_check(draft)
        raise DraftRejected("both read")

    monkeypatch.setattr(engine.llm, "answer", answer)
    with pytest.raises(DraftRejected, match="both read"):
        await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
    (facts, chinese), (same, english) = found["zh"], found["en"]
    assert facts["_rule_codes"] == same["_rule_codes"]
    assert {"equity", "options", "replacement", "exits"} <= set(facts["_rule_codes"])
    assert len(chinese) == len(english) == len(facts["_rule_codes"])
    assert facts["requires_plan_rewrite"] and same["requires_plan_rewrite"]
    assert not any("\u4e00" <= letter <= "\u9fff" for issue in english for letter in issue)


async def test_an_event_signed_over_to_its_document_is_no_longer_the_news_to_settle(engine, monkeypatch):
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ)
    point = asking(f"{due:%Y-%m-%d %H:%M}", "NVDA 10-Q", "是否按时提交且未重述？", "分批买入", "减持")
    broker, _, _, report = await a_live_plan(engine, checkpoints=[point])
    story = await a_story(engine, "sec-race", "Nvidia files 10-Q on time but restates prior financials")
    started, finish = asyncio.Event(), asyncio.Event()
    original = engine.llm.structured
    engine.llm.bearing = {"effect": "outcome", "event": "c1", "outcome": "a", "reason": "按时提交"}

    async def delayed(*args, **kwargs):
        if kwargs.get("task") == "gate":
            started.set()
            await finish.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(engine.llm, "structured", delayed)
    in_flight = asyncio.create_task(engine.planner.weigh("NVDA", [story]))
    await asyncio.wait_for(started.wait(), 3)
    # Signed over while the news was being read: the reading that comes back settles nothing.
    engine.planner.source_watched = lambda a, e: (a, e) == (report["id"], "c1")
    finish.set()
    assert (await in_flight)["effect"] == "rethink"
    assert "c1" not in engine.store.plan_states(report["id"]) and not broker.sent


EVENT_CHECKS = {
    "items": [
        {
            "id": "restated",
            "ask": "原文是否写明重述以前期间的财务报表？",
            "where": ["restate"],
            "absent": "no",
        },
        {
            "id": "weakness",
            "ask": "原文是否披露新的内部控制重大缺陷？",
            "where": ["Item 4"],
            "absent": "unknown",
        },
    ],
    "table": [
        {"when": {"restated": "yes"}, "outcome": "b"},
        {"when": {"restated": "no", "weakness": "no"}, "outcome": "a"},
    ],
    "else": "unknown",
}


async def test_a_key_event_is_settled_by_its_document_through_the_plans_own_outcomes(engine, monkeypatch):
    """The whole road from the dashboard: 40 shares held, the event's own two outcomes, a checklist
    written beforehand, "filed on time but restated" read off the text - the sale signed for that
    outcome goes once, the plan moves on by it, and a review that disagrees later sends nothing."""
    point = asking(None, "正式季报", "是否按时提交且没有新问题？", "买入", "减仓", id="e1")
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "确认重述，先降一半"}
    broker, _, _, report = await a_live_plan(
        engine, checkpoints=[point], exits=[sale | {"after": ["e1.b"], "until": []}]
    )
    engine.store.set_watch_identity("NVDA", "NVIDIA", "0001045810")
    read_quotes = broker.quotes

    async def fresh_book(symbols):
        return {s: q | {"quote_at": iso(utcnow())} for s, q in (await read_quotes(symbols)).items()}

    broker.quotes = fresh_book
    engine.settings.update({"sources": {"sec_filings": True}, "trading": {"standing": True}})
    monkeypatch.setattr(engine.jev, "mode", lambda use: "on" if use == "event_source" else "off")
    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: False)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    app = service_app(engine.config)
    asked: list[dict] = []

    finish = asyncio.Event()

    async def compiled(source, spec, *, event, judge="jev"):
        asked.append({"source": source, "spec": spec, "event": event})
        await finish.wait()
        return {"checks": EVENT_CHECKS, "rehearsal": {"outcome": "a"}, "reference": {"doc_id": "prior"}}

    monkeypatch.setattr(engine.event_watcher, "compile", compiled)
    base = "/api/stocks/NVDA/event-watch"
    price = engine.research.quote("NVDA")["price"]
    spec = {"form": "10-Q", "period": "2026-10-25", "due": "2099-01-01"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        named = {"advisory_id": report["id"], "event_id": "c1", "source": "sec_filing", "spec": spec}
        # Off until the reader throws the switch for it, and never by the model's switch.
        assert (await c.post(base + "/checks", json=named)).status_code == 409
        assert (await c.put("/api/settings", json={"trading": {"standing_on_source": True}})).is_success
        assert engine.settings["trading"]["standing_on_model"] is False
        start = await c.post(base + "/checks?background=true", json=named)
        assert start.status_code == 202
        token = start.json()["job_id"]
        path = f"{base}/checks/{token}"
        assert (await c.get(path)).status_code == 202
        # A lost start receipt or a page reload joins the in-flight rehearsal.
        retry = await c.post(base + "/checks?background=true", json=named)
        assert retry.json()["job_id"] == token
        assert (await c.get(base + "/checks/nonexistent")).status_code == 404
        finish.set()
        made = await c.post(base + "/checks", json=named)  # older callers can still wait
        assert (await c.get(path)).json() == made.json()
        assert len(asked) == 1
        fresh = await c.post(base + "/checks?background=true&after=" + token, json=named)
        next_id = fresh.json()["job_id"]
        assert next_id != token
        again = await c.post(base + "/checks?background=true&after=" + token, json=named)
        assert again.json()["job_id"] == next_id
        assert made.is_success, made.text
        # The company is the watchlist's to name, and the questions are the event's own.
        assert asked[0]["spec"]["cik"] == 1045810
        assert [row["key"] for row in asked[0]["event"]["outcomes"]] == ["a", "b"]
        body = named | {
            "checks_id": made.json()["checks_id"],
            "days": 1,
            "extended": True,
            "fresh_seconds": 180,
            "orders": {
                "a": None,
                "b": {"side": "sell", "type": "limit", "sell_pct": 50, "limit_price": round(price * 0.99, 2)},
            },
        }
        stale = body | {"spec": spec | {"period": "2026-07-26"}}
        assert (await c.post(base + "/confirmation", json=stale)).status_code == 409
        preview = await c.post(base + "/confirmation", json=body)
        assert preview.is_success, preview.text
        assert not (await c.get(base)).json()["watches"] and not broker.sent  # nothing before the click
        signed = await c.post(
            base + "/authorise", json={"confirmed": True, "confirmation": preview.json()["confirmation"]}
        )
        assert signed.is_success, signed.text
        (shown,) = (await c.get(base)).json()["watches"]
        assert shown["status"] == "armed" and "account_id" not in shown and shown["checks"] == EVENT_CHECKS
        # Its order is a row of the standing orders, under the event and the outcome, and no other
        # door sends it: not the plan's clock, not the reader's ordinary confirmation of that event.
        (filed,) = [row for row in engine.store.standing("NVDA") if row["status"] == "armed"]
        assert (filed["step_id"], filed["branch"], filed["watch_id"]) == ("c1", "b", shown["id"])
        assert await desk_of(app).fire("NVDA", report["id"], "c1", "b") is None
        with pytest.raises(ValueError, match="事件狙击"):
            engine.planner.standing_terms("NVDA", "c1", "a")
        await asyncio.sleep(1.01)  # the source's times are whole seconds: made public after the signing
        (live,) = engine.store.event_watches()
        receipt = {
            "source": "sec_filing",
            "doc_id": "0001045810-26-000096",
            "url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000096/nvda.htm",
            "sha256": "ab" * 32,
            "published_at": iso(utcnow()),
            "filed_on": utcnow().astimezone(MARKET_TZ).date().isoformat(),
            "outcome": "b",
            "reason": "按时提交，但原文写明要重述。",
            "spec": {"cik": 1045810, **spec},
            "evidence": [
                {"id": "restated", "answer": "yes", "by": "jev", "quote": "we must restate the financial"},
                {"id": "weakness", "answer": "no", "by": "jev", "quote": "Item 4 controls were effective"},
            ],
        }
        await engine.event_watcher.on_result(live, "fast", receipt)
        assert [(r["side"], r["type"], r["qty"]) for r in broker.sent] == [("sell", "limit", "20")]
        state = engine.store.plan_states(report["id"])["c1"]
        assert (state["status"], state["verdict"]["answer"], state["verdict"]["from"]) == (
            "done",
            "b",
            "source",
        )
        plan = (await engine.stock("NVDA"))["plan"]
        assert plan["graph"]["happened"] == ["c1.b"]  # the plan went the way of that outcome
        # The sale the plan wrote for that outcome is this order: nobody is asked to make it again.
        assert engine.store.plan_states(report["id"])["r1"]["status"] == "done"
        assert [row["status"] for row in plan["sells"]] == ["done"] and not engine.planner.pending()
        told = engine.store.alerts(limit=1)[0]
        assert told["level"] == "urgent" and "事件狙击" in told["title"] and "公告初判｜否" in told["body"]
        assert "已按你的预授权向券商提交" in told["body"] and "已由你预授权的订单处理" in told["body"]
        review = receipt | {
            "outcome": "a",
            "evidence": [{"outcome": "a", "quote": "no restatement was required"}],
        }
        await engine.event_watcher.on_result(live, "review", review)
        assert (await c.get(base)).json()["watches"][0]["disagreement"] and len(broker.sent) == 1


def desk_of(app):
    """The desk the app was built with (the planner's ``execute`` is its bound ``fire``)."""
    return app.state.engine.planner.execute.__self__


def service_app(config: Config):
    """The simulator's prices behind a real service's desk, for tests whose orders go to a stand-in broker."""
    app = create_app(config)
    desk_of(app)._demo = False
    return app


def test_the_doors_of_a_document_watch_want_a_session_a_click_and_take_no_verdict(tmp_path):
    app = create_app(config(tmp_path, password="for-this-test"))
    app.state.engine.store.add_watch("NVDA", "NVIDIA Corporation", "0001045810")
    path = "/api/stocks/NVDA/event-watch"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.post("/api/login", json={"password": "for-this-test"}).is_success
        got = client.get(path).json()
        assert int(got["cik"]) == 1045810 and not got["watches"] and got["blocked_reason"]
        # The switch wants orders and orders in advance switched on first.
        assert client.put("/api/settings", json={"trading": {"standing_on_source": True}}).status_code == 400
        for route in (path + "/authorise", path + "/orders/3/correction"):
            assert client.post(route, json={"confirmation": "unsigned"}).status_code == 400
        # Nobody on the network can hand in what a document says.
        assert client.post(path + "/result", json={"outcome": "a"}).status_code in (404, 405)
        assert not client.get(path).json()["watches"]


@pytest.mark.parametrize("patch_mode", ["correct", "duplicate", "still_conflicts"])
async def test_only_named_event_boundaries_can_change_before_second_full_review(patch_mode):
    from copy import deepcopy

    from test_core import Backend, make_llm

    from advisor.llm import Reply, ReviewConflict
    from advisor.schemas import Analysis

    case = asking(None, "季报", "两个指标哪一档？", "继续", "观察", id="e3")
    a, b = case["outcomes"]
    a.update(label="强", evidence="两项均达80%", probability=30)
    b.update(label="中", evidence="任一项在70%至80%之间", probability=40)
    case["outcomes"].append(
        b | dict(key="c", label="弱", then="退出", evidence="任一低于70%", probability=30)
    )
    base = analysis().model_dump()
    base["plan"]["events"] = [case | {"id": "e1"}, deepcopy(case)]
    base["plan"]["exits"] = [
        {
            "kind": "sell",
            "price": None,
            "sell_pct": 100,
            "basis": "touch",
            "after": ["e3.c"],
            "until": [],
            "why": "退出",
        }
    ]
    assembled = []
    kinds = []

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            fields = schema["properties"]
            if job.task == "draft_check":
                kinds.append("review")
                data = json.loads(user)
                assembled.append(data["draft"]["plan"])
                if len(assembled) == 2:
                    assert data["previous_findings"] == [["plan", "75%/65% 同时命中 b 和 c"]]
                body = {
                    "issues": [{"part": "plan", "boundary_event": "e3", "problem": "75%/65% 同时命中 b 和 c"}]
                    if len(assembled) == 1 or patch_mode == "still_conflicts"
                    else []
                }
            elif set(fields) == {"events"}:
                kinds.append("patch")
                assert not job.research and not job.counsel and job.tools is None
                body = {
                    "events": [
                        {
                            "event_id": "e3",
                            "cases": [
                                {"key": "c", "test": "任一项低于70%"},
                                {"key": "a", "test": "两项均达到80%"},
                            ],
                            "otherwise": "b" if patch_mode != "duplicate" else "c",
                        }
                    ]
                }
            elif "edits" in fields:
                kinds.append("edits")
                body = {"edits": [], "rewrite": []}
            elif "entries" in fields:
                kinds.append("plan")
                body = base["plan"]
            else:
                body = {k: base[k] for k in fields}
            return Reply(json.dumps(body, ensure_ascii=False))

    async def check(draft):
        return {}, []

    llm = make_llm(Writer("fixture", []))
    try:
        run = llm.answer(Analysis, user="materials", task="analysis", research=False, draft_check=check)
        if patch_mode == "correct":
            result, receipt = await run
            assert receipt.draft_verified
            after = result.plan.model_dump()
            expected = deepcopy(assembled[0])
            before = expected["events"][1]["outcomes"]
            updated = after["events"][1]["outcomes"]
            # The outcome that sells is judged first, whatever order it was written in.
            assert [o["key"] for o in updated] == ["c", "a", "b"]
            by_key = {o["key"]: o for o in updated}
            assert "c 不成立" in by_key["a"]["evidence"] and "80%" in by_key["a"]["evidence"]
            assert "c, a" in by_key["b"]["evidence"] and "材料不足" in by_key["b"]["evidence"]
            assert "低于70%" in by_key["c"]["evidence"]
            for old, new in zip(before, updated, strict=True):
                old["evidence"] = new["evidence"]
            assert expected == after == assembled[1]
        else:
            with pytest.raises(ReviewConflict, match="75%/65%"):
                await run
        assert kinds.count("patch") == kinds.count("plan") == 1
        assert len(assembled) == (1 if patch_mode == "duplicate" else 2)
    finally:
        await llm.close()


async def test_rejected_first_report_pauses_only_automatic_survey(engine, monkeypatch):
    from advisor.engine import REVIEW_PAUSE
    from advisor.llm import ReviewConflict

    store = engine.store
    store.add_watch("SNDK", "SNDK", None)
    before = utcnow().timestamp()

    async def reject(*args, **kwargs):
        raise ReviewConflict(
            "e3 的同一事实会同时触发退出和保留买单",
            draft={"headline": "草稿", "summary": "先观望", "plan": {"summary": "等财报", "events": []}},
            issues=[("plan", "e3 的同一事实会同时触发退出和保留买单")],
        )

    monkeypatch.setattr(engine.analyst, "analyse", reject)
    engine.request_analysis("SNDK", trigger="initial", news_ids=[], delay=0)
    await engine._analysis_cycle()
    await asyncio.gather(*tuple(engine._tasks))
    assert not engine._outage and not engine._queue and store.latest_advisory("SNDK") is None
    # The draft is there to read, with what was still found in it; it is no advisory and no plan.
    shown = engine.rejected_draft("SNDK")
    assert shown["headline"] == "草稿" and shown["plan_summary"] == "等财报"
    assert shown["issues"] == [{"part": "plan", "problem": "e3 的同一事实会同时触发退出和保留买单"}]
    assert engine.planner.view("SNDK", None) is None and store.standing("SNDK") == []
    assert not engine._review_due("SNDK") and engine._review_due("OTHER")
    await engine._market_cycle()
    assert "SNDK" not in engine._queue
    engine.request_analysis("SNDK", trigger="news", news_ids=[10], delay=0)
    engine.request_analysis("SNDK", trigger="manual", news_ids=[], delay=0)
    assert engine._queue["SNDK"]["trigger"] == "manual" and engine._queue["SNDK"]["news_ids"] == [10]
    engine._queue.pop("SNDK")
    monkeypatch.setattr("advisor.store.time.time", lambda: before + REVIEW_PAUSE + 60)
    assert engine._review_due("SNDK")


@pytest.mark.parametrize("third_review", ["clean", "stalls"])
async def test_text_corrections_converge_and_a_stalled_review_keeps_the_draft_to_read(third_review):
    from test_core import Backend, make_llm

    from advisor.llm import Reply, ReviewConflict
    from advisor.schemas import Analysis

    base = analysis().model_dump()
    reviews, kinds = [], []
    first, second = (
        ("judgment", "正文说先买 1 股，计划第一批是 2 股"),
        ("plan", "计划摘要与止损步骤不是同一个条件"),
    )

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            fields = schema["properties"]
            if job.task == "draft_check":
                asked = json.loads(user)
                reviews.append(asked)
                n = len(reviews)
                if n == 2:
                    assert asked["changed"] == ["summary"]
                    assert asked["previous_findings"] == [list(first), list(second)]
                if n == 3:
                    assert asked["changed"] == ["plan.summary"]
                found = {1: [first, second], 2: [second], 3: [] if third_review == "clean" else [second]}[n]
                body = {"issues": [{"part": part, "problem": problem} for part, problem in found]}
            elif "edits" in fields:
                kinds.append("edits")
                once = kinds.count("edits") == 1
                path, text = ("summary", "改正后的综合分析") if once else ("plan.summary", "改正后的计划")
                body = {"edits": [{"path": path, "text": text}], "rewrite": []}
            elif "entries" in fields:
                kinds.append("plan")
                body = base["plan"]
            else:
                kinds.append("judgment" if "headline" in fields else "horizon")
                body = {k: base[k] for k in fields}
            return Reply(json.dumps(body, ensure_ascii=False))

    async def check(draft):
        return {}, []

    llm = make_llm(Writer("fixture", []))
    try:
        run = llm.answer(Analysis, user="materials", task="analysis", research=False, draft_check=check)
        if third_review == "clean":
            result, receipt = await run
            assert receipt.draft_verified
            assert result.summary == "改正后的综合分析" and result.plan.summary == "改正后的计划"
            # Every other byte is the first draft's: nothing was written over again.
            expected = Analysis.model_validate(base).model_dump()
            expected["summary"], expected["plan"]["summary"] = result.summary, result.plan.summary
            assert result.model_dump() == expected
        else:
            # The third review found as much as the second: not converging, so it stops there, and
            # what was reviewed last is kept to read along with what was still found in it.
            with pytest.raises(ReviewConflict) as stopped:
                await run
            assert stopped.value.issues == [second]
            assert stopped.value.draft["plan"]["summary"] == "改正后的计划"
        assert kinds == ["judgment", "plan", "horizon", "edits", "edits"]
        assert len(reviews) == 3
    finally:
        await llm.close()


async def test_share_target_is_exact_per_advisory_and_never_rewrites_a_signed_buy(engine, monkeypatch):
    broker, _desk, _watch, advisory = await a_live_plan(engine, holding=False)
    engine.settings.update({"trading": {"standing": True}})
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    uri = "/api/stocks/NVDA"
    data = {"advisory_id": advisory["id"], "multiplier": 1}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        await client.post("/api/login", json={"password": "correct horse"})
        size = uri + "/plan/multiplier"
        for invalid in [True, 1.2, -1, "2", 2**53]:
            assert (await client.post(size, json=data | {"target_shares": invalid})).status_code == 422
        for conflict in ({"multiplier": 2}, {"lots": 1}):
            assert (await client.post(size, json=data | {"target_shares": 13} | conflict)).status_code == 409
        assert (await client.post(size, json=data | {"target_shares": 13})).status_code == 200
        current = (await client.get(uri)).json()
        entries = current["plan"]["entries"]
        assert sum(row["shares"] for row in entries) == 13
        assert current["plan"]["budget"]["deploying"] == pytest.approx(sum(e["value"] for e in entries))
        assert current["ticket"]["shares"] == entries[0]["advance"]["shares"] == entries[0]["shares"]
        first = entries[0]
        body = {
            "step": first["id"],
            "ticket": first["advance"],
            "branch": "due",
            "advisory_id": advisory["id"],
        }
        check = await client.post(uri + "/standing/confirmation", json=body)
        assert check.status_code == 200
        confirmation = check.json()["confirmation"]
        assert (
            await client.post(uri + "/standing", json={"confirmation": confirmation, "confirmed": True})
        ).status_code == 200
        original = engine.store.standing("NVDA")[0]
        assert (await client.post(size, json=data | {"target_shares": 17})).status_code == 200
        plan = (await client.get(uri)).json()["plan"]
        assert plan["reserved_shares"] == first["shares"]
        assert plan["entries"][0]["advance"] is None
        assert sum(e["shares"] or 0 for e in plan["entries"]) + first["shares"] == 17
        assert engine.store.standing("NVDA")[0] == original
        assert broker.sent == [] and engine.store.order_history("NVDA") == []
        with closing(Store(engine.config.data_dir / "advisor.sqlite3")) as reopened:
            assert reopened.latest_advisory("NVDA")["plan_target_shares"] == 17
        new_id = engine.store.add_advisory(advisory)
        assert engine.store.advisory(new_id)["plan_target_shares"] == 0
        assert (await client.post(size, json=data | {"target_shares": 12})).status_code == 409


async def test_suggestions_filter_unknown_symbols_bound_size_and_never_act(engine, monkeypatch):
    broker, _, _, advisory = await a_live_plan(engine, holding=False)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    engine.llm.shortlist = {
        "picks": [
            {"symbol": symbol, "additional_shares": count, "reason": "Test"}
            for symbol, count in [("OUTSIDE", 1), ("NVDA", -1), ("NVDA", 10**8), ("NVDA", 3)]
        ]
    }
    uri = "/api/plan/suggestions"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(engine.config)), base_url="http://advisor.test"
    ) as client:
        assert (await client.post(uri, json={})).status_code == 401
        await client.post("/api/login", json={"password": "correct horse"})
        before = engine.store.watchlist()
        result = await client.post(uri, json={})
        assert result.status_code == 200
        [suggestion] = result.json()["picks"]
        assert suggestion["symbol"] == "NVDA" and suggestion["limited"]
        assert 0 < suggestion["target_shares"] == suggestion["max_add"] < 10**8
        assert engine.llm.calls[-1] == "allocation"
        assert broker.account_id not in engine.llm.prompts[-1]
        assert engine.store.watchlist() == before
        assert not engine.store.latest_advisory("NVDA")["plan_target_shares"]
        assert not engine.store.standing("NVDA") and not broker.sent
        engine.research.account["cash"] = 0
        no_room = await client.post(uri, params={"symbol": "NVDA", "advisory_id": advisory["id"]}, json={})
        assert no_room.json()["picks"][0]["target_shares"] is None
        engine.store.add_advisory(advisory)
        stale = await client.post(uri, params={"symbol": "NVDA", "advisory_id": advisory["id"]}, json={})
        assert stale.status_code == 409
