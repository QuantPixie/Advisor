"""An article about several stocks is held against the plan of each, and what it came to is kept for each."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import answered, article
from fastapi.testclient import TestClient
from test_service import a_plan_for, config
from test_service import engine as engine

from advisor.api import create_app
from advisor.assistant import Assistant
from advisor.event_checks import PlanChecks
from advisor.store import Store
from advisor.util import iso, utcnow

NOTHING = {"effect": "none", "event": "", "outcome": "", "reason": "只是预告，没有新结果。"}
AGAIN = {"effect": "rethink", "event": "", "outcome": "", "reason": "许可范围和计划假设不同。"}
TITLE = "Export rules for chipmakers published"


@pytest.fixture
async def desk(engine):
    """NVDA and AMD are watched, each with a plan in force. No event monitor runs."""
    advisory, _, _ = await a_plan_for(engine)
    engine.store.add_watch("AMD", "AMD Inc", None)
    engine.store.add_advisory(advisory | {"symbol": "AMD"})
    engine.settings.update({"analysis": {"web_research": False}})
    return engine


async def arrives(engine, *symbols, uid="gnews:1", title=TITLE, judged=True, **more):
    """A feed brings an article on these stocks."""
    row = article(uid, title, symbols=[*symbols], published_at=iso(utcnow())) | more
    engine._news_arrived(engine.newsroom.ingest_watched([row]))
    if judged:
        await engine._triage_cycle()
    return engine.store.news_of(uid)


async def answers(engine, symbol, bearing):
    """The question of this stock is answered so. Says whether that calls for an analysis."""
    engine.llm.bearing = bearing
    return await engine._called_for(symbol, engine._queue.pop(symbol))


def came_to(engine, row, symbol=""):
    return {of["symbol"]: of["state"] for of in engine.store.answers([row["id"]], symbol).get(row["id"], [])}


def restarted(engine):
    """The service begins again on the same data. What waited in memory is gone."""
    Store(engine.config.data_dir / "advisor.sqlite3").close()
    for waiting in (engine._queue, engine._follow_ups, engine._running):
        waiting.clear()
    engine.plan_checks = PlanChecks(engine)
    engine.plan_checks.resume()


async def test_each_stock_of_an_article_has_a_question_and_an_answer_of_its_own(desk):
    told = await arrives(desk, "NVDA", "AMD", "INTC")  # nobody watches INTC
    assert set(desk._queue) == {"NVDA", "AMD"}
    assert came_to(desk, told) == {"NVDA": "waiting", "AMD": "waiting"}
    assert not await answers(desk, "NVDA", NOTHING)
    desk._consider(desk.store.news(told["id"]))  # looked at once more, it is news to the other alone
    assert list(desk._queue) == ["AMD"] and came_to(desk, told) == {"NVDA": "left", "AMD": "waiting"}

    job = desk._queue["AMD"]
    assert await answers(desk, "AMD", AGAIN) and came_to(desk, told)["AMD"] == "called"
    await desk._analyse("AMD", job | {"owed": True})
    assert told["id"] in desk.store.latest_advisory("AMD")["news_ids"]
    assert came_to(desk, told) == {"NVDA": "left", "AMD": "read"}
    assert desk.store.read_for("AMD", told["id"]) and not desk.store.read_for("NVDA", told["id"])
    # The article goes on saying that some stock was analysed for it, whichever answer comes last.
    desk.store.weigh_news([told["id"]], NOTHING["reason"])
    assert desk.store.news(told["id"])["status"] == "analyzed"

    retold = await arrives(desk, "NVDA", "AMD", uid="gnews:2", publisher="AP")
    assert retold["cluster_id"] == told["cluster_id"] and not desk._queue  # news to neither
    assert came_to(desk, retold) == came_to(desk, told) and came_to(desk, told, "AMD") == {"AMD": "read"}


@pytest.mark.parametrize("found", ["before it is judged", "after", "while it is added"])
async def test_a_stock_that_an_article_is_linked_to_later_is_asked_about_it_alone(desk, monkeypatch, found):
    told = await arrives(desk, "NVDA", judged=found != "before it is judged")
    if found != "before it is judged":
        assert not await answers(desk, "NVDA", NOTHING)
    if found == "while it is added":  # its first analysis reads what there is by itself
        desk._onboarding.add("AMD")
    reviewed = []
    monkeypatch.setattr(desk.planner, "reviews", desk.reviews)
    monkeypatch.setattr(
        desk.reviews, "arrived", lambda rows: reviewed.extend((row["uid"], row["symbols"]) for row in rows)
    )
    again = await arrives(desk, "AMD")
    assert again["id"] == told["id"] and again["symbols"] == ["NVDA", "AMD"]
    asked = {"before it is judged": {"NVDA", "AMD"}, "after": {"AMD"}, "while it is added": set()}[found]
    assert set(desk._queue) == asked
    # The plan of that stock may await just this release.
    assert reviewed == ([] if found == "while it is added" else [("gnews:1", ["AMD"])])
    if found == "while it is added":
        restarted(desk)  # what it came to for one is no answer for the other afterwards either
        assert came_to(desk, told) == {"NVDA": "left"}
    if found == "after":
        assert not await answers(desk, "AMD", NOTHING)
        await arrives(desk, "NVDA", "AMD")  # nothing new about it any more
        assert not desk._queue and came_to(desk, told) == {"NVDA": "left", "AMD": "left"}


@pytest.mark.parametrize("stage", ["waiting", "called", "left", "read", "stale", "dropped"])
async def test_a_restart_loses_neither_a_question_nor_an_analysis_that_news_called_for(desk, stage):
    """Without any event monitor. What has had its answer is not asked about again."""
    told = await arrives(desk, "NVDA", "AMD")
    assert not await answers(desk, "AMD", NOTHING)
    if stage in ("called", "read"):
        assert await answers(desk, "NVDA", AGAIN)
    elif stage == "left":
        assert not await answers(desk, "NVDA", NOTHING)
    if stage == "read":
        desk.plan_checks.written("NVDA", [told["id"]])
    elif stage == "stale":
        desk.store.execute("UPDATE news SET published_at='2026-01-01T00:00:00Z'")
    elif stage == "dropped":
        desk.store.remove_watch("NVDA")
    restarted(desk)
    waiting = {symbol: job["news_ids"] for symbol, job in desk._waiting().items()}
    assert waiting == ({"NVDA": [told["id"]]} if stage in ("waiting", "called") else {})
    if stage == "called":  # it has been held against the plan already
        assert list(desk._follow_ups) == ["NVDA"] and AGAIN["reason"] in desk._follow_ups["NVDA"]["note"]
    if stage == "stale":
        assert came_to(desk, told) == {"AMD": "left"}


@pytest.mark.parametrize("since", ["a newer plan", "a retelling", "an earlier telling", "other news"])
@pytest.mark.parametrize("called_by", ["rethink", "outcome"])
async def test_an_analysis_that_was_lost_is_asked_about_again_where_something_came_after(
    desk, called_by, since
):
    """A new plan can end an order on file, so a restart does not write one that nobody may need any more."""
    told = await arrives(desk, "NVDA", "AMD")
    del desk._queue["NVDA"]
    page = filed_before(desk.store, "web:1", "triaged", "NVDA", source="web")  # by a monitor
    desk.store.settle_finding("NVDA", [told["id"], page], called_by, AGAIN["reason"])
    assert await answers(desk, "AMD", AGAIN)
    if since == "a newer plan":
        later = iso(utcnow() + timedelta(seconds=2))
        desk.store.execute("UPDATE advisories SET created_at=? WHERE symbol='NVDA'", (later,))
    else:
        title = "Nvidia opens a design centre in Munich" if since == "other news" else TITLE
        await arrives(desk, "NVDA", uid="gnews:2", title=title, publisher="AP")
        assert not await answers(desk, "NVDA", NOTHING)
    if since == "an earlier telling":
        desk.store.execute("UPDATE page_answers SET settled_at='2026-01-01' WHERE result='none'")
    restarted(desk)
    # The answer about how an event turned out outlasts a report that says nothing of it.
    state = {"a newer plan": "waiting", "a retelling": "left" if called_by == "rethink" else "called"}
    assert came_to(desk, told) == {"NVDA": state.get(since, "called"), "AMD": "called"}
    assert set(desk._queue) == ({"NVDA"} if since == "a newer plan" else set())
    assert set(desk._follow_ups) == {"AMD"} | ({"NVDA"} if state.get(since, "called") == "called" else set())
    assert came_to(desk, {"id": page}) == {"NVDA": "called"}  # no news of a feed, so it has no such question


async def test_what_the_daily_limit_leaves_out_is_skipped_for_that_stock_until_it_is_asked_again(desk):
    before = await arrives(desk, "NVDA", uid="gnews:0", title="Nvidia opens a design centre in Munich")
    desk._queue.clear()
    desk.plan_checks.written("NVDA", [before["id"]])
    told = await arrives(desk, "NVDA", "AMD")
    assert not await answers(desk, "AMD", NOTHING)
    limit = desk.settings["analysis"]["daily_deep_limit"]
    desk.settings.update({"analysis": {"daily_deep_limit": 0}})
    desk._queue["NVDA"]["news_ids"].append(before["id"])
    assert not await answers(desk, "NVDA", AGAIN)
    assert came_to(desk, told) == {"NVDA": "skipped", "AMD": "left"}
    assert came_to(desk, before) == {"NVDA": "read"}  # that has been read, whatever is left out now
    desk.settings.update({"analysis": {"daily_deep_limit": limit}})
    desk._consider(desk.store.news(told["id"]))
    assert list(desk._queue) == ["NVDA"] and came_to(desk, told) == {"NVDA": "waiting", "AMD": "left"}
    desk._queue.clear()
    await arrives(desk, "NVDA", "AMD", uid="gnews:2", publisher="AP")
    assert list(desk._queue) == ["NVDA"]


async def test_a_retelling_an_earlier_release_found_for_one_stock_is_news_to_the_other_alone(desk):
    before = await arrives(desk, "NVDA", uid="gnews:0", title="Nvidia opens a design centre in Munich")
    told = await arrives(desk, "NVDA", "AMD")
    desk.store.save_story_link(told["id"], "NVDA", before["id"], "restatement", True)
    desk.store.execute("DELETE FROM page_answers")  # it kept no answer with the stock
    restarted(desk)
    desk._consider(desk.store.news(told["id"]))
    assert list(desk._queue) == ["AMD"]


async def test_an_analysis_asked_for_otherwise_answers_what_it_has_read(desk):
    told = await arrives(desk, "NVDA", "AMD")
    assert not await answers(desk, "NVDA", NOTHING)
    desk._queue.clear()
    small = {"uid": "gnews:2", "title": "Nvidia opens a design centre in Munich"}
    desk.settings.update({"analysis": {"deep_threshold": 90}})
    unasked = await arrives(desk, "NVDA", **small)  # of no weight, so that nobody has asked about it
    assert not desk._queue and not came_to(desk, unasked)
    for symbol in ("NVDA", "AMD"):
        desk.plan_checks.written(symbol, [told["id"], unasked["id"]])
    assert came_to(desk, told) == {"NVDA": "read", "AMD": "read"} and came_to(desk, unasked) == {
        "NVDA": "read"
    }
    restarted(desk)
    assert not desk._waiting()


async def test_a_telling_that_an_analysis_read_stays_news_to_a_stock_linked_to_it_later(desk):
    """An analysis reads a story by its best telling, which need not be the one it was called for."""
    told = await arrives(desk, "NVDA")
    desk.plan_checks.written("NVDA", [told["id"]])
    retold = await arrives(desk, "NVDA", uid="gnews:2", publisher="AP")
    assert retold["cluster_id"] == told["cluster_id"] and not came_to(desk, retold, "AMD")
    desk.plan_checks.written("NVDA", [told["id"]])
    desk.store.execute("UPDATE news SET status='analyzed'")
    desk._onboarding.add("AMD")
    await arrives(desk, "AMD", uid="gnews:2", publisher="AP")
    desk._onboarding.clear()
    restarted(desk)
    assert came_to(desk, retold) == {"NVDA": "read"}
    assert desk.newsworthy(desk.store.news(retold["id"])) == ["AMD"]


async def test_news_of_the_others_that_is_judged_while_a_stock_is_added_has_its_question(desk):
    desk.store.add_watch("INTC", "Intel Corp", None)
    told = await arrives(desk, "NVDA", "INTC", judged=False)
    await desk._onboard("INTC")
    assert came_to(desk, told) == {"NVDA": "waiting"}  # its first analysis reads what there is by itself
    assert desk._queue["NVDA"]["news_ids"] == [told["id"]] and desk._queue["INTC"]["trigger"] == "initial"


async def test_of_several_answers_the_one_that_goes_furthest_is_told(desk):
    """The tellings of one story need not all have been through the same question."""
    told = await arrives(desk, "NVDA")
    retold = await arrives(desk, "NVDA", uid="gnews:2", publisher="AP")
    assert retold["cluster_id"] == told["cluster_id"]
    for result, state in (("none", "left"), ("rethink", "called")):
        desk.store.settle_finding("NVDA", [told["id"]], result, "原因")
        assert came_to(desk, told) == came_to(desk, retold) == {"NVDA": state}
    desk.plan_checks.written("NVDA", [retold["id"]])
    assert came_to(desk, told) == came_to(desk, retold) == {"NVDA": "read"}


async def test_a_revised_article_is_asked_about_anew_for_each_of_its_stocks(desk):
    told = await arrives(desk, "NVDA", "AMD")
    assert not await answers(desk, "NVDA", NOTHING) and await answers(desk, "AMD", AGAIN)
    revised = await arrives(desk, "NVDA", "AMD", title="Correction: export rules withdrawn", judged=False)
    assert revised["id"] == told["id"] and not came_to(desk, told) and not desk._queue
    await desk._triage_cycle()
    assert set(desk._queue) == {"NVDA", "AMD"} and set(came_to(desk, told).values()) == {"waiting"}


def filed_before(store, uid, status, *symbols, **more):
    """An article as an earlier release left it: with one status for all of its stocks."""
    row = article(uid, uid, symbols=[*symbols], status=status, importance=80, published_at=iso(utcnow()))
    news_id = store.add_news(row | more)
    if status == "weighed":
        store.weigh_news([news_id], "只是预告。")
    return news_id


def test_what_an_earlier_release_closed_stays_closed_for_all_its_stocks(tmp_path):
    path = tmp_path / "advisor.sqlite3"
    store = Store(path)
    alone = filed_before(store, "alone", "weighed", "NVDA")
    shared = filed_before(store, "shared", "weighed", "NVDA", "AMD")
    read = filed_before(store, "read", "analyzed", "NVDA", "AMD")
    waiting = filed_before(store, "waiting", "triaged", "NVDA", "AMD")
    page = filed_before(store, "web:1", "weighed", "NVDA", source="web")
    store.execute(
        "INSERT INTO advisories (symbol, created_at, trigger, news_ids, analysis, context, stance, "
        "conviction, importance, headline) VALUES ('AMD',?,'news',?,'{}','{}','hold',50,50,'')",
        (iso(utcnow()), json.dumps([read])),
    )
    assert not store.query("SELECT * FROM page_answers")
    store.close()
    for _ in range(2):  # the second time there is nothing left to fill in
        store = Store(path)
        kept = store.query(
            "SELECT symbol, news_id, result, note, owed FROM page_answers ORDER BY news_id, symbol"
        )
        assert [tuple(row.values()) for row in kept] == [
            ("NVDA", alone, "none", "只是预告。", 0),
            ("AMD", shared, "none", "", 0),
            ("NVDA", shared, "none", "", 0),
            ("AMD", read, "rethink", "", 0),
            ("NVDA", read, "none", "", 0),
        ]
        store.close()
    store = Store(path)
    closed = {news_id: store.answered_for(news_id) for news_id in (alone, shared, read, waiting, page)}
    assert closed[alone] == {"NVDA"} and closed[shared] == closed[read] == {"NVDA", "AMD"}
    assert not closed[waiting] and not closed[page]
    # Whose reason it was is not known, so the list goes on saying it as before.
    listed = {row["id"]: (row["status"], row["plan_note"]) for row in store.search_news(symbol="NVDA")}
    assert listed[alone] == listed[shared] == ("weighed", "只是预告。") and listed[read] == ("analyzed", "")
    # It is no reason to leave the plan of a stock alone when a monitor finds the article.
    assert store.finding_result("NVDA", [alone])["note"] == "只是预告。"
    assert store.finding_result("AMD", [shared]) is None
    store.close()


def test_only_what_a_feed_brought_waits_for_a_question_and_only_what_was_asked_has_an_answer(tmp_path):
    store = Store(tmp_path / "advisor.sqlite3")
    store.add_watch("NVDA", "NVDA", None)
    asked, unasked = (filed_before(store, uid, "triaged", "NVDA") for uid in ("asked", "unasked"))
    page = filed_before(store, "web:1", "triaged", "NVDA", source="web")
    store.await_answers("NVDA", [asked, page])
    assert store.unasked() == [{"symbol": "NVDA", "news_id": asked}]
    # Monitors that stop have found nothing out. The question of the news goes on.
    store.settle_finding("NVDA", [asked, page], "", "监测已停止，没有对照计划。")
    assert store.unasked() == [{"symbol": "NVDA", "news_id": asked}]
    store.settle_finding("NVDA", [asked, unasked, page], "none", "原因")
    left = [{"symbol": "NVDA", "state": "left", "note": "原因"}]
    assert store.answers([asked, unasked, page]) == {asked: left, page: left}
    store.close()


def test_the_pages_say_what_an_article_came_to_for_each_stock(tmp_path):
    app = create_app(config(tmp_path))
    with TestClient(app) as client:
        store = client.app.state.engine.store
        for symbol in ("NVDA", "AMD", "INTC"):
            store.add_watch(symbol, symbol, None)
        shared = filed_before(store, "shared", "weighed", "NVDA", "AMD", "INTC")
        alone = filed_before(store, "alone", "weighed", "NVDA")
        answered(store, alone)
        store.await_answers("INTC", [shared])
        store.await_answers("AMD", [shared])
        store.settle_finding("AMD", [shared], "none", "计划已经考虑到。")
        store.findings_read("NVDA", [shared])

        said = [
            {"symbol": "AMD", "state": "left", "note": "计划已经考虑到。"},
            {"symbol": "INTC", "state": "waiting", "note": ""},
            {"symbol": "NVDA", "state": "read", "note": ""},
        ]
        listed = {row["id"]: row for row in client.get("/api/news").json()["items"]}
        assert listed[shared]["answers"] == said and listed[alone]["answers"] == []
        assert client.get(f"/api/news/{shared}").json()["answers"] == said
        for symbol, status, note in (
            ("AMD", "weighed", "计划已经考虑到。"),
            ("INTC", "triaged", ""),
            ("NVDA", "analyzed", ""),
        ):
            for collapse in (True, False):
                query = {"symbol": symbol, "collapse": collapse}
                rows = {row["id"]: row for row in client.get("/api/news", params=query).json()["items"]}
                assert (rows[shared]["status"], rows[shared]["plan_note"]) == (status, note)
                assert rows[shared]["answers"] == []


async def test_the_assistant_is_told_what_an_article_came_to_for_each_stock(desk):
    told = await arrives(desk, "NVDA", "AMD")
    assert not await answers(desk, "AMD", NOTHING)
    tools = SimpleNamespace(_engine=desk, _store=desk.store)
    story = await Assistant.story(tools, None, told["id"])
    assert story["for_each_stock"] == [
        {
            "symbol": "AMD",
            "status": "compared with the plan: it does not change what to do",
            "why": NOTHING["reason"],
        },
        {"symbol": "NVDA", "status": "waiting to be compared with the plan", "why": None},
    ]
    assert "left_alone_because" not in story

    shared = filed_before(desk.store, "shared", "weighed", "NVDA", "AMD")
    restarted(desk)
    desk.store.settle_finding("NVDA", [shared], "rethink", "许可范围和计划假设不同。")
    story = await Assistant.story(tools, None, shared)
    assert story["for_each_stock"] == [
        {
            "symbol": "AMD",
            "status": "handled by an earlier version, with no conclusion kept for this stock",
            "why": None,
        },
        {
            "symbol": "NVDA",
            "status": "calls for a new analysis, which has not been written yet",
            "why": "许可范围和计划假设不同。",
        },
    ]
    assert story["left_alone_because"] == "只是预告。"  # which of them that was about is not known

    alone = filed_before(desk.store, "alone", "weighed", "NVDA")
    desk.store.await_answers("NVDA", [alone])
    desk.store.settle_finding("NVDA", [alone], "none", "只是预告。")
    story = await Assistant.story(tools, None, alone)
    assert "for_each_stock" not in story and story["left_alone_because"] == "只是预告。"
