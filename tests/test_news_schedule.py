"""Independent news schedules and the Alpaca push path through the running engine."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import aclosing
from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import FakeLLM, article
from test_sources import FEED, NewsExchange, NewsWire

from advisor import engine as engine_module
from advisor.config import Config
from advisor.connections import PROVIDERS
from advisor.engine import Engine
from advisor.sources import Http
from advisor.sources import rss as rss_module
from advisor.sources.alpaca import Alpaca
from advisor.sources.stream import NewsStream
from advisor.util import iso, parse_iso, utcnow


@pytest.fixture
async def engine(tmp_path) -> AsyncGenerator[Engine]:
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=False))
    engine.newsroom._llm = FakeLLM()
    engine.store.add_watch("NVDA", "NVIDIA", "0001045810")
    try:
        yield engine
    finally:
        await engine.stop()


async def test_revision_wakes_idle_triage_without_counting_as_a_new_article_or_repeating(engine):
    original = article("revised", "Demo Corp reports", summary="Report expected.")
    [saved] = engine.newsroom.ingest_watched([original])
    engine.store.set_news_status([saved["id"]], "analyzed")
    wake = engine._wakes["triage"]
    idle = asyncio.Event()
    finished = asyncio.Event()

    async def cycle():
        delay = await engine._triage_cycle()
        (finished if idle.is_set() else idle).set()
        return delay

    loop = asyncio.create_task(engine._forever("triage", cycle))
    try:
        await asyncio.wait_for(idle.wait(), 2)
        assert engine.newsroom.ingest_watched([original]) == [] and not wake.is_set()
        revised = original | {"summary": "Report released."}
        assert engine.newsroom.ingest_watched([revised]) == [] and wake.is_set()
        await asyncio.wait_for(finished.wait(), 2)
        assert engine.store.news(saved["id"])["status"] == "triaged"
        assert engine.newsroom.ingest_watched([revised, original]) == [] and not wake.is_set()
        assert engine.newsroom._llm.calls == ["triage"]
    finally:
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop


async def test_google_and_sec_keep_independent_start_to_start_schedules(engine, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    calls: list[tuple[str, float]] = []
    google_started, release_google = asyncio.Event(), asyncio.Event()

    async def poll(name: str, watchlist: list[dict[str, Any]], *, ingest) -> list[dict[str, Any]]:
        assert [watch["symbol"] for watch in watchlist] == ["NVDA"]
        calls.append((name, clock.now))
        if name == "google_news" and not google_started.is_set():
            google_started.set()
            await release_google.wait()
        return []

    monkeypatch.setattr(engine.newsroom, "poll_public", poll)
    engine.apply_settings({"sources": {"google_news_poll_seconds": 30, "sec_filings_poll_seconds": 60}})
    google = asyncio.create_task(engine._poll_news_source("google_news"))
    try:
        async with asyncio.timeout(2):
            await google_started.wait()
            clock.now = 105.0
            await engine._poll_news_source("sec_filings")
            clock.now = 117.0
            release_google.set()
            assert await google == pytest.approx(13)
        assert calls == [("google_news", 100), ("sec_filings", 105)]

        clock.now = 121.0
        engine.apply_settings({"analysis": {"debounce_seconds": 0}})  # wakes the background work
        assert await engine._poll_news_source("google_news") == pytest.approx(9)
        assert await engine._poll_news_source("sec_filings") == pytest.approx(44)
        assert len(calls) == 2

        # Shortening can make a source due immediately, while lengthening defers its own deadline.
        engine.apply_settings({"sources": {"google_news_poll_seconds": 20, "sec_filings_poll_seconds": 90}})
        await engine._poll_news_source("google_news")
        assert await engine._poll_news_source("sec_filings") == pytest.approx(74)
        assert calls[-1] == ("google_news", 121) and len(calls) == 3

        clock.now = 125.0
        engine.apply_settings({"sources": {"google_news": False}})
        clock.now = 126.0
        engine.apply_settings({"sources": {"google_news": True}})
        await engine._poll_news_source("google_news")
        assert calls[-1] == ("google_news", 126) and len(calls) == 4

        engine.apply_settings({"sources": {"google_news": False}})
        clock.now = 150.0
        await engine._poll_news_source("google_news")
        assert await engine._poll_news_source("sec_filings") == pytest.approx(45)
        assert len(calls) == 4
        engine.apply_settings({"sources": {"google_news": True}})
        await engine._poll_news_source("google_news")
        clock.now = 195.0
        await engine._poll_news_source("sec_filings")
        assert calls[-2:] == [("google_news", 150), ("sec_filings", 195)]
    finally:
        if not google.done():
            google.cancel()
            await asyncio.gather(google, return_exceptions=True)


@pytest.mark.parametrize("retry_after", ["seconds", "date"])
async def test_google_poll_keeps_partial_news_and_shares_retry_after_with_other_readers(
    engine, monkeypatch, retry_after
):
    clock = SimpleNamespace(now=100.0)
    wall = utcnow().replace(microsecond=0)
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    monkeypatch.setattr(rss_module, "monotonic", lambda: clock.now)
    monkeypatch.setattr(rss_module, "utcnow", lambda: wall + timedelta(seconds=clock.now - 100))

    async def advance(seconds):
        clock.now += seconds

    monkeypatch.setattr(rss_module, "sleep", advance)
    engine.store.add_watch("ORCL", "Oracle", None)
    engine.store.add_watch("TSLA", "Tesla", None)
    engine.apply_settings({"sources": {"google_news_poll_seconds": 60, "sec_filings": False}})
    requests = []

    def google(request: httpx.Request) -> httpx.Response:
        symbol = request.url.params["q"].split(" OR ")[-1].split(")")[0]
        requests.append((symbol, clock.now))
        if len(requests) == 2:
            header = (
                "150"
                if retry_after == "seconds"
                else format_datetime(wall + timedelta(seconds=151), usegmt=True)
            )
            return httpx.Response(429, headers={"Retry-After": header})
        if symbol == "ORCL":
            return httpx.Response(200, text="<rss><channel /></rss>")
        feed = FEED.format(now=format_datetime(wall))
        if symbol == "TSLA":
            feed = feed.replace("Nvidia raises guidance", "Tesla opens a new battery plant")
            feed = feed.replace("<guid>a1</guid>", "<guid>tsla</guid>")
        return httpx.Response(200, text=feed)

    http = Http("advisor tests", transport=httpx.MockTransport(google))
    monkeypatch.setattr(engine.newsroom._rss, "_http", http)
    try:
        await engine._poll_news_source("google_news")
        assert requests == [("NVDA", 100), ("ORCL", 101)]
        (partial,) = engine.store.search_news(source="google_news", include_noise=True)
        assert partial["symbols"] == ["NVDA"]
        assert not engine.status()["last_poll"].get("google_news")

        for tick in (160.0, 220.0):
            clock.now = tick
            await engine._poll_news_source("google_news")
        clock.now = 250.0
        assert await engine.newsroom.headlines("TSLA", "Tesla", wall - timedelta(hours=1)) == []
        await engine.newsroom.collect([engine.store.watch("TSLA")])
        assert len(requests) == 2  # a long Retry-After defers this query and all other Google queries
        assert len([row for row in engine.store.activity() if row["kind"] == "google_news"]) == 1

        clock.now = 280.0
        await engine._poll_news_source("google_news")
        assert requests[2:] == [("NVDA", 280), ("ORCL", 281), ("TSLA", 282)]
        assert engine.status()["last_poll"].get("google_news")
        assert "google_news" not in engine.newsroom.source_errors
        stored = engine.store.search_news(source="google_news", include_noise=True)
        assert {tuple(row["symbols"]) for row in stored} == {("NVDA",), ("TSLA",)}
    finally:
        await http.close()


async def test_google_poll_recovers_on_second_retry_and_keeps_two_minute_schedule(engine, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    monkeypatch.setattr(rss_module, "monotonic", lambda: clock.now)

    async def advance(seconds):
        clock.now += seconds
        await asyncio.sleep(0)  # give the queued symbol a chance to run during each wait

    monkeypatch.setattr(rss_module, "sleep", advance)
    engine.store.add_watch("ORCL", "Oracle", None)
    engine.apply_settings({"sources": {"google_news_poll_seconds": 120}})
    requests = []
    feed = FEED.format(now=format_datetime(utcnow()))

    def google(request: httpx.Request) -> httpx.Response:
        symbol = request.url.params["q"].split(" OR ")[-1].split(")")[0]
        requests.append((symbol, clock.now))
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "5"})
        if len(requests) == 2:
            return httpx.Response(429)
        return httpx.Response(200, text=feed if symbol == "NVDA" else "<rss><channel /></rss>")

    http = Http("advisor tests", transport=httpx.MockTransport(google))
    monkeypatch.setattr(engine.newsroom._rss, "_http", http)
    try:
        assert await engine._poll_news_source("google_news") == pytest.approx(84)
        assert requests == [("NVDA", 100), ("NVDA", 105), ("NVDA", 135), ("ORCL", 136)]
        assert engine.status()["last_poll"]["google_news"]
        assert not [row for row in engine.store.activity() if row["kind"] == "google_news"]
        assert len(engine.store.search_news(source="google_news", include_noise=True)) == 1

        clock.now = 219.0
        assert await engine._poll_news_source("google_news") == pytest.approx(1)
        assert len(requests) == 4
        clock.now = 220.0
        await engine._poll_news_source("google_news")
        assert requests[4:] == [("NVDA", 220), ("ORCL", 221)]
    finally:
        await http.close()


async def test_scheduled_sec_poll_reads_past_a_fresh_submissions_cache(engine, monkeypatch):
    recent_fields = (
        "accessionNumber",
        "acceptanceDateTime",
        "filingDate",
        "form",
        "items",
        "primaryDocument",
    )
    published = utcnow() - timedelta(minutes=5)
    original = {key: [] for key in recent_fields}
    updated = dict(
        zip(
            recent_fields,
            (
                ["0001045810-26-000001"],
                [iso(published)],
                [published.date().isoformat()],
                ["8-K"],
                ["2.02"],
                ["nvda.htm"],
            ),
            strict=True,
        )
    )
    requests = []

    def sec(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/submissions/CIK0001045810.json"
        requests.append(request)
        return httpx.Response(
            200, json={"name": "NVIDIA", "filings": {"recent": original if len(requests) == 1 else updated}}
        )

    http = Http("advisor tests", transport=httpx.MockTransport(sec))
    monkeypatch.setattr(engine.sec, "_http", http)
    try:
        since = utcnow() - timedelta(days=1)
        assert (await engine.sec.company("NVDA", "0001045810", since))["articles"] == []
        assert (await engine.sec.company("NVDA", "0001045810", since))["articles"] == []
        assert len(requests) == 1
        await engine._poll_news_source("sec_filings")
        assert len(requests) == 2
        (stored,) = engine.store.search_news(source="sec")
        assert stored["symbols"] == ["NVDA"]
        assert stored["published_at"] == iso(published)
    finally:
        await http.close()


class MockNews:
    """A quiet stream until pushed, able to send a late article for a removed symbol."""

    def __init__(self) -> None:
        self.opened: asyncio.Queue[tuple[str, Callable[[], Iterable[str]]]] = asyncio.Queue()
        self.closed: asyncio.Queue[str] = asyncio.Queue()
        self.frames: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue()

    async def events(
        self, source: Alpaca, following: Callable[[], Iterable[str]]
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        key = source._headers["APCA-API-KEY-ID"]
        self.opened.put_nowait((key, following))
        try:
            while True:
                yield await self.frames.get()
        finally:
            self.closed.put_nowait(key)


def market_credentials(key: str) -> dict[str, str]:
    return {"alpaca_key_id": key, "alpaca_secret_key": "mock-secret"}


@pytest.fixture
def stream(monkeypatch) -> MockNews:
    stream = MockNews()

    def events(source, following, *, on_subscribed=None):
        return stream.events(source, following)

    monkeypatch.setattr(Alpaca, "news_events", events)
    return stream


async def test_alpaca_push_enters_the_newsroom_once_and_notifies_the_dashboard(engine, monkeypatch, stream):
    now = iso(utcnow() - timedelta(minutes=5))
    historical = {
        "id": 41,
        "headline": "Nvidia publishes a new financial outlook after earnings",
        "created_at": now,
        "source": "benzinga",
        "symbols": ["NVDA"],
    }

    def rest(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta1/news"
        return httpx.Response(200, json={"news": [historical]})

    http = Http("advisor tests", transport=httpx.MockTransport(rest))
    monkeypatch.setattr(engine.connections, "_http", http)
    engine.apply_settings(
        {"sources": market_credentials("PKMARKET") | {"google_news": False, "sec_filings": False}}
    )
    await engine.newsroom.collect(engine.store.watchlist())
    (stored,) = engine.store.search_news(source="alpaca")
    engine.store.add_watch("AMD", "AMD", None)

    def pushed(uid: int, title: str, symbols: list[str]) -> dict[str, Any]:
        return {
            "uid": f"alpaca:{uid}",
            "title": title,
            "source": "alpaca",
            "publisher": "Benzinga",
            "summary": "",
            "content": "",
            "url": "",
            "published_at": now,
            "symbols": symbols,
        }

    listener = asyncio.create_task(engine._news_stream())
    try:
        async with asyncio.timeout(2), aclosing(engine.hub.stream()) as dashboard:
            assert (await anext(dashboard)).startswith("event: hello")
            key, following = await stream.opened.get()
            assert key == "PKMARKET" and set(following()) == {"NVDA", "AMD"}
            engine.store.remove_watch("AMD")
            assert set(following()) == {"NVDA"}
            fresh = pushed(42, "Nvidia will acquire a networking supplier for $8 billion", ["AMD", "NVDA"])
            stream.frames.put_nowait(
                [
                    pushed(41, historical["headline"], ["NVDA"]),
                    pushed(43, "AMD is building new data center processors", ["AMD"]),
                    fresh,
                    fresh,
                ]
            )
            while True:
                frame = await anext(dashboard)
                if frame.startswith("event: news\n"):
                    break
            assert json.loads(frame.splitlines()[1].removeprefix("data: "))["count"] == 1
            rows = engine.store.search_news(source="alpaca", include_noise=True)
            assert len(rows) == 2 and stored["id"] in {row["id"] for row in rows}
            assert engine.store.known_news_symbols(["alpaca:41", "alpaca:42", "alpaca:43"]) == {
                "alpaca:41": {"NVDA"},
                "alpaca:42": {"NVDA"},
            }
            await engine._triage_cycle()
            assert all(engine.store.news(row["id"])["status"] == "triaged" for row in rows)
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await http.close()


async def test_market_credential_changes_replace_a_quiet_news_stream(engine, monkeypatch, stream):
    confirmed = {"state": "live", "subscribed": ["NVDA"]}
    monkeypatch.setattr(Alpaca, "news_streaming", property(lambda _: confirmed))
    moomoo = SimpleNamespace(name="moomoo", label="moomoo", feeds={})
    monkeypatch.setitem(PROVIDERS, "moomoo", replace(PROVIDERS["moomoo"], build=lambda *_: moomoo))
    engine.apply_settings(
        {
            "sources": market_credentials("PKMARKET")
            | {
                "moomoo_app_key": "mock-key",
                "moomoo_private_key": "mock-pem",
                "market": "alpaca",
            },
            "broker": market_credentials("PKBROKER") | {"provider": "alpaca"},
        }
    )
    listener = asyncio.create_task(engine._news_stream())
    try:
        async with asyncio.timeout(2):
            assert (await stream.opened.get())[0] == "PKMARKET"
            engine.apply_settings({"sources": {"market": "moomoo"}})
            assert engine.research.market is moomoo
            assert engine.status()["alpaca_news_stream"] == confirmed
            engine.apply_settings({"broker": market_credentials("PKNEWBROKER")})
            for _ in range(5):
                await asyncio.sleep(0)
            assert stream.opened.empty() and stream.closed.empty()

            engine.apply_settings({"sources": market_credentials("PKREPLACEMENT")})
            assert await stream.closed.get() == "PKMARKET"
            assert (await stream.opened.get())[0] == "PKREPLACEMENT"
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)


async def test_alpaca_ack_recovers_recent_history_once_without_delaying_push(engine, monkeypatch):
    old_wire, new_wire = NewsWire(), NewsWire()
    exchange = NewsExchange(old_wire, new_wire)
    monkeypatch.setattr(NewsStream, "_connect", staticmethod(exchange))
    started, cancelled = asyncio.Event(), asyncio.Event()
    reads: list[tuple[str, str | None, str]] = []
    previous = utcnow() - timedelta(minutes=5)

    def article(uid: int, headline: str) -> dict[str, Any]:
        return {"T": "n", "id": uid, "headline": headline, "created_at": iso(previous), "symbols": ["NVDA"]}

    async def rest(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta1/news"
        params = request.url.params
        assert 0 < (utcnow() - parse_iso(params["start"])).total_seconds() <= 2 * 86400 + 5
        assert params["limit"] == "50"
        key, cursor = request.headers["APCA-API-KEY-ID"], params.get("page_token")
        reads.append((key, cursor, params["symbols"]))
        if key == "PKOLD":
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                # Even if the transport has a response when retired, it cannot write old history.
                return httpx.Response(200, json={"news": [article(81, "Nvidia wins a contract in Europe")]})
        story = article(83, "Nvidia publishes a new annual sustainability report")
        return httpx.Response(
            200, json={"news": [story], "next_page_token": "one" if cursor is None else "two"}
        )

    async def next_news(dashboard) -> None:
        while not (await anext(dashboard)).startswith("event: news\n"):
            pass

    http = Http("advisor tests", transport=httpx.MockTransport(rest))
    monkeypatch.setattr(engine.connections, "_http", http)
    engine.apply_settings({"sources": market_credentials("PKOLD")})
    listener = asyncio.create_task(engine._news_stream())
    try:
        async with asyncio.timeout(4), aclosing(engine.hub.stream()) as dashboard:
            assert (await anext(dashboard)).startswith("event: hello")
            assert (await old_wire.subscriptions.get())["news"] == ["NVDA"] and reads == []
            old_wire.say({"T": "subscription", "news": ["NVDA"]})
            await started.wait()

            engine.store.add_watch("AMD", "AMD", None)
            assert await old_wire.subscriptions.get() == {"action": "subscribe", "news": ["AMD"]}
            old_wire.say(
                {"T": "subscription", "news": ["NVDA", "AMD"]},
                article(82, "Nvidia increases dividends after board approval"),
            )
            await next_news(dashboard)
            assert engine.store.known_news_symbols(["alpaca:82"]) == {"alpaca:82": {"NVDA"}}
            assert reads == [("PKOLD", None, "NVDA")] and not cancelled.is_set()

            engine.store.remove_watch("AMD")
            assert await old_wire.subscriptions.get() == {"action": "unsubscribe", "news": ["AMD"]}
            old_wire.say(
                {"T": "subscription", "news": ["NVDA"]},
                article(84, "Chip exporter resumes shipments to Singapore"),
            )
            await next_news(dashboard)
            assert engine.status()["alpaca_news_stream"]["subscribed"] == ["NVDA"]
            assert reads == [("PKOLD", None, "NVDA")] and not cancelled.is_set()

            engine.apply_settings({"sources": market_credentials("PKREPLACEMENT")})
            await cancelled.wait()
            assert (await new_wire.subscriptions.get())["news"] == ["NVDA"]
            assert old_wire.closed.is_set()
            new_wire.say({"T": "subscription", "news": ["NVDA"]})
            await next_news(dashboard)
            assert reads == [
                ("PKOLD", None, "NVDA"),
                ("PKREPLACEMENT", None, "NVDA"),
                ("PKREPLACEMENT", "one", "NVDA"),
            ]
            assert engine.store.known_news_symbols(["alpaca:81", "alpaca:82", "alpaca:83"]) == {
                "alpaca:82": {"NVDA"},
                "alpaca:83": {"NVDA"},
            }
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await http.close()


@pytest.mark.parametrize("source", ["google_news", "sec_filings"])
async def test_public_poll_saves_first_stock_while_another_is_waiting(engine, monkeypatch, source):
    engine.store.remove_watch("NVDA")
    for symbol in ("DEMA", "DEMB"):
        engine.store.add_watch(symbol, "Demo", "0000000001")
    release = asyncio.Event()
    wake = engine._wakes["triage"]
    wake.clear()

    async def read(symbol, *args, **kwargs):
        if symbol == "DEMB":
            await release.wait()
        rows = [article(symbol, "Demo raises guidance", symbols=[symbol])]
        return rows if source == "google_news" else {"articles": rows}

    monkeypatch.setattr(engine.newsroom._rss, "google_news", read)
    monkeypatch.setattr(engine.newsroom._sec, "company", read)
    poll = asyncio.create_task(engine._poll_news_source(source))
    try:
        await asyncio.wait_for(wake.wait(), 2)
        assert not poll.done()
        assert [row["symbols"] for row in engine.store.search_news()] == [["DEMA"]]
        engine.store.remove_watch("DEMB")
    finally:
        release.set()
        await poll
    assert len(engine.store.search_news()) == 1


async def test_inflight_triage_cannot_settle_a_story_for_a_later_tag(engine, monkeypatch):
    engine.store.add_watch("DEMB", "Demo", None)
    original = article("shared", "Demo raises guidance")
    [saved] = engine.newsroom.ingest_watched([original])
    judge = engine.newsroom._llm.structured
    wake = engine._wakes["triage"]
    wake.clear()

    async def add_tag(*args, **kwargs):
        assert not engine.newsroom.ingest_watched([original | {"symbols": ["DEMB"]}])
        return await judge(*args, **kwargs)

    monkeypatch.setattr(engine.newsroom._llm, "structured", add_tag)
    assert await engine.newsroom.triage() == []
    assert wake.is_set() and engine.store.news(saved["id"])["status"] == "new"
    wake.clear()
    [judged] = await engine.newsroom.triage()
    assert "DEMB" in judged["symbols"] and not wake.is_set()
