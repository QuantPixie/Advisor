"""An enabled feed is filed like any other news source. Signed links never leave memory, and a
reader who switches filing off reads privately."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from test_connections import config

from advisor.api import create_app
from advisor.engine import Engine
from advisor.sources import Http, SourceError, rtpr

ITEM = {
    "ticker": "AAPL",
    "article_published_at": "2026-12-11T12:43:10-05:00",
    "article_url": "https://rtpr.io/a/acme_20261211_42?exp=1733&sig=signed",
}
ALERT = ITEM | {"type": "alert", "headline": "Personal item"}


async def test_rest_preserves_only_valid_matching_links_and_never_follows_redirects():
    replies = iter(
        [
            httpx.Response(
                200,
                json={
                    "articles": [
                        ITEM,
                        ITEM | {"ticker": "OTHER"},
                        ITEM | {"article_url": "https://rtpr.io@elsewhere.invalid/a/1"},
                        ITEM | {"article_url": "javascript:void(0)"},
                        ITEM | {"article_published_at": "2026-12-11"},
                    ]
                },
            ),
            httpx.Response(307, headers={"location": "https://elsewhere.invalid"}, text="Bearer private"),
            httpx.Response(200, json={"articles": [None, {"private": "secret"}]}),
            httpx.Response(200, json={"articles": []}),
        ]
    )

    def read(request):
        assert request.method == "GET" and request.headers["authorization"] == "Bearer private"
        assert request.url.host == "api.rtpr.io" and request.url.path == "/feed/articles/AAPL"
        assert request.url.query == b"limit=15"
        return next(replies)

    http = Http("tests", httpx.MockTransport(read))
    try:
        source = rtpr.Rtpr(http, "private")
        with pytest.raises(SourceError):
            await source.recent("../OTHER")
        (item,) = await source.recent("AAPL")
        assert item["url"] == ITEM["article_url"] and item["title"] == ""
        assert item["published_at"].startswith("2026-12-11T17:43:10")
        for _ in range(2):
            with pytest.raises(SourceError) as error:
                await source.recent("AAPL")
            assert "private" not in str(error.value) and "secret" not in str(error.value)
        assert await source.recent("AAPL") == []
        assert not source.items({"AAPL"})
    finally:
        await http.close()


async def test_socket_uses_saved_alert_rules_and_never_sends_a_subscription(monkeypatch):
    frames = iter(
        [
            {"type": "ping"},
            ALERT | {"ticker": "MSFT"},
            ALERT,
            ALERT | {"article_url": ITEM["article_url"].replace("signed", "renewed")},
        ]
    )
    sent = []

    class Socket:
        async def recv(self):
            return json.dumps(next(frames))

        async def send(self, payload):
            sent.append(json.loads(payload))

    @asynccontextmanager
    async def connect(url):
        assert url.startswith(rtpr.ALERTS + "?") and parse_qs(urlsplit(url).query) == {"apiKey": ["a+b="]}
        yield Socket()

    monkeypatch.setattr(rtpr, "socket", connect)
    source = rtpr.Rtpr(None, "a+b=")
    async with aclosing(source.alerts(lambda: {"AAPL"})) as stream:
        assert await anext(stream) is None and await anext(stream) is None
        (only,) = source.items({"AAPL", "MSFT"})
        assert only["url"].endswith("renewed") and only["title"] == "Personal item"
        assert sent == [{"type": "pong"}] and source.state == "live"
        assert not source.items({"MSFT"}) and not source.items({"AAPL"})


def test_personal_wire_requires_an_active_choice_and_a_watched_symbol(tmp_path, monkeypatch):
    async def no_tasks(self):
        pass

    monkeypatch.setenv("RTPR_API_KEY", "not-a-real-key")
    monkeypatch.setattr(Engine, "start", no_tasks)
    app = create_app(config(tmp_path))
    e = app.state.engine
    e.store.add_watch("AAPL", "Example", None)
    calls = []

    async def recent(self, symbol, limit=15):
        calls.append((symbol, limit))
        return [rtpr._link(ALERT)]

    monkeypatch.setattr(rtpr.Rtpr, "recent", recent)
    url = "/api/wire/rtpr"
    with TestClient(app) as client:
        assert client.get(url).status_code == 409
        private = {"rtpr_news": True, "rtpr_pipeline": False}
        assert client.put("/api/settings", json={"sources": private}).is_success
        assert e.research.market is None and not e.newsroom.feed("rtpr") and e._rtpr is None
        assert client.get(url + "?symbol=MSFT").status_code == 404 and not calls
        assert client.get(url).json()["items"] == [] and not calls
        reply = client.get(url + "?symbol=aapl")
        assert reply.headers["cache-control"] == "private, no-store"
        assert reply.json()["items"] == [rtpr._link(ALERT)]
        result = client.post("/api/settings/test-source?task=news.rtpr")
        assert result.json()["count"] == 1 and "signed" not in result.text
        assert calls == [("AAPL", 15), ("AAPL", 1)]
        assert not e.store.news(1)
        assert client.put("/api/settings", json={"sources": {"rtpr_push": True}}).is_success
        source = e.connections.rtpr
        assert source is e._rtpr
        source._recent = [rtpr._link(ALERT)]
        e.remove_symbol("AAPL")
        assert not source.items({"AAPL"})
        source._recent = [rtpr._link(ALERT)]
        assert client.put("/api/settings", json={"sources": {"rtpr_news": False}}).is_success
        assert not source.items({"AAPL"}) and not e._rtpr and not e.connections.rtpr
        assert "not-a-real-key" not in str(e.store.load_settings())
        assert "signed" not in str(e.store.activity()) and "Personal item" not in str(e.store.activity())
        assert client.get(url).status_code == 409


async def test_alert_broadcast_contains_no_vendor_data_and_no_article_is_stored(tmp_path, monkeypatch):
    e = Engine(config(tmp_path))
    private = {"rtpr_api_key": "secret", "rtpr_news": True, "rtpr_push": True, "rtpr_pipeline": False}
    e.apply_settings({"sources": private})
    e.store.add_watch("AAPL", "Example", None)

    async def alert(watched):
        assert watched() == {"AAPL"}
        e._rtpr._recent = [rtpr._link(ALERT)]
        yield None

    monkeypatch.setattr(e._rtpr, "alerts", alert)
    try:
        async with aclosing(e.hub.stream()) as events:
            await anext(events)
            await e._read_wire(e._rtpr)
            assert await asyncio.wait_for(anext(events), 1) == "event: rtpr\ndata: {}\n\n"
        assert not e.store.news(1) and not e.newsroom.feeds
    finally:
        await e.stop()


async def test_archive_reference_upgraded_once_by_push_without_saving_or_forwarding_links(
    tmp_path, monkeypatch
):
    from advisor.util import iso, utcnow

    e = Engine(config(tmp_path))
    assert not e.connections.rtpr and not e.newsroom.feed("rtpr")  # a key alone starts nothing
    # Switched on, it is a news source like the others: nothing more is asked before it is filed.
    e.apply_settings({"sources": {"rtpr_api_key": "private", "rtpr_news": True, "rtpr_push": True}})
    e.store.add_watch("AAPL", "Example", None)
    source = e._rtpr
    assert e.settings["sources"]["rtpr_pipeline"] is True and e.newsroom.feed("rtpr") is source
    current = ITEM | {"article_published_at": iso(utcnow())}
    release = current | {"headline": "Example raises full-year guidance after record contract"}

    def read(request):
        assert request.url.host == "api.rtpr.io" and "sig" not in str(request.url)
        return httpx.Response(200, json={"articles": [current]})

    async def alert(watched):
        for frame in (release, release | {"article_url": ITEM["article_url"].replace("signed", "renewed")}):
            source._recent = [rtpr._link(frame)]
            yield None

    monkeypatch.setattr(source, "alerts", alert)
    source._http = Http("tests", httpx.MockTransport(read))
    try:
        await e._poll_news_source("rtpr_news")
        (archived,) = e.store.search_news(source="rtpr")
        assert not archived["title"] and archived["status"] == "archived"
        assert e.store.intraday_news_start() is None
        e._wakes["triage"].clear()
        await e._read_wire(source)
        assert e._wakes["triage"].is_set()
        await e._poll_news_source("rtpr_news")
        e.newsroom.ingest_watched([rtpr.article(rtpr._link(current))])
        (saved,) = e.store.search_news(source="rtpr")
        assert saved["status"] == "new" and saved["title"] == release["headline"]
        assert saved["tier"] == 3  # same treatment as other company release wires
        assert saved["id"] == archived["id"]
        assert len(source.signals("AAPL")) == 1
        versions = e.store.query("SELECT * FROM news_versions")
        assert len(versions) == 2 and versions[0]["title"] == ""
        assert e.store.intraday_news_start() is None
        assert not e.store.intraday_news("2000", "2100")  # an existing watch cannot silently add a feed
        assert e.store.intraday_news_start(include_rtpr=True) == versions[1]["received_at"]
        (evidence,) = e.store.intraday_news("2000", "2100", include_rtpr=True)
        assert evidence["revision"] == "initial"
        assert evidence["title"] == release["headline"]
        for value in (versions, saved, e.store.activity(), source.signals("AAPL")):
            assert "sig=" not in str(value) and "rtpr.io/a/" not in str(value)
        tainted = release | {"headline": "Read " + ITEM["article_url"]}
        assert not rtpr.article(rtpr._link(tainted))["title"]
        e.apply_settings({"sources": {"rtpr_pipeline": False}})
        assert e.connections.rtpr and not e.newsroom.feed("rtpr") and not e.wire_source()
    finally:
        await source._http.close()
        await e.stop()


def test_a_headline_is_kept_as_first_pushed_and_a_reworded_push_is_never_read():
    source = rtpr.Rtpr(None, "key")
    first = rtpr._link(ALERT | {"headline": "Example  Receives Approval for Its First Plant"})
    source._recent = [first]
    (row,) = source.pushed({"AAPL"})
    (held,) = source.headlines("AAPL")
    assert held["title"] == first["title"] and set(held) == {*source.signals("AAPL")[0], "title"}
    assert source.headline("AAPL", row["uid"]) == first["title"] and not source.headlines("MSFT")
    # The same release under a renewed signature is the same headline, received when it first was.
    source._recent = [first | {"url": first["url"].replace("signed", "renewed")}]
    source.pushed({"AAPL"})
    assert source.headlines("AAPL") == [held]
    # Pushed again in other words, it is a revision: nothing is decided on either wording.
    source._recent = [first | {"title": "Example Does Not Receive Approval for Its First Plant"}]
    source.pushed({"AAPL"})
    assert not source.headlines("AAPL") and source.headline("AAPL", row["uid"]) is None
    assert len(source.signals("AAPL")) == 1  # the joint 8-K gate still has its dated receipt
    source.items(set())
    assert not source.signals("AAPL") and not source._headlines and not source._revised
