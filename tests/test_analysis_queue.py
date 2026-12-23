"""A pending analysis owns one concurrency slot and at most one place in the daily allowance."""

import asyncio
import sqlite3
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from test_service import engine as engine

from advisor.llm import LLMError
from advisor.util import iso, market_day, utcnow


@pytest.fixture(autouse=True)
def isolated_analyst(engine, monkeypatch):
    async def save(watch, *, trigger, **kwargs):
        record = {
            "symbol": watch["symbol"],
            "created_at": iso(utcnow()),
            "trigger": trigger,
            "news_ids": [],
            "headline": "test",
            "stance": "hold",
            "conviction": 50,
            "importance": 30,
            "analysis": {},
            "context": {},
        }
        record["id"] = engine.store.add_advisory(record)
        return record

    monkeypatch.setattr(engine.analyst, "analyse", save)
    monkeypatch.setattr(engine, "_alert_for_advisory", AsyncMock())


def ask(engine, symbol, trigger="anomaly"):
    engine.store.add_watch(symbol, symbol, None)
    engine.request_analysis(symbol, trigger=trigger, news_ids=[], delay=0)


async def cycle(engine):
    await engine._analysis_cycle()
    await asyncio.gather(*tuple(engine._tasks))


async def test_admission_error_releases_the_only_slot(engine, monkeypatch):
    engine.settings.update({"llm": {"concurrency": 1}})
    ask(engine, "NVDA", "news")
    ask(engine, "AMD")
    with monkeypatch.context() as patch:

        def faulty_read(*args):
            raise sqlite3.OperationalError("news read failed")

        patch.setattr(engine.store, "news_by_ids", faulty_read)
        await engine._analysis_cycle()
        await asyncio.gather(*tuple(engine._tasks), return_exceptions=True)
    assert engine.progress("NVDA") == {"state": None}
    assert list(engine._queue) == ["AMD"]
    await cycle(engine)
    assert [row["symbol"] for row in engine.store.advisories()] == ["AMD"]
    assert not engine._running and not engine._queue


async def test_two_ordinary_analyses_cannot_both_spend_the_last_place(engine, monkeypatch):
    engine.settings.update({"analysis": {"daily_deep_limit": 1}, "llm": {"concurrency": 2}})
    entered = []
    analyse = engine.analyst.analyse

    async def overlapping(watch, **given):
        entered.append(watch["symbol"])
        await asyncio.sleep(0)  # both admissions happen before either writes to SQLite
        return await analyse(watch, **given)

    monkeypatch.setattr(engine.analyst, "analyse", overlapping)
    ask(engine, "NVDA")
    ask(engine, "AMD")
    await cycle(engine)
    assert entered == ["NVDA"]
    assert [row["symbol"] for row in engine.store.advisories()] == ["NVDA"]
    assert not engine._running and not engine._progress


@pytest.mark.parametrize("when", ["before_start", "in_admission", "in_analysis"])
async def test_cancellation_releases_ownership(engine, monkeypatch, when):
    engine.settings.update({"analysis": {"daily_deep_limit": 1}, "llm": {"concurrency": 1}})
    entered = asyncio.Event()

    async def stalled(*args, **kwargs):
        entered.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        if when == "in_analysis":
            patch.setattr(engine.analyst, "analyse", stalled)
        else:
            patch.setattr(engine, "_called_for", stalled)
        ask(engine, "NVDA")
        await engine._analysis_cycle()
        (task,) = engine._tasks
        if when != "before_start":
            await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert engine.progress("NVDA") == {"state": None}
    ask(engine, "AMD")
    await cycle(engine)
    assert [row["symbol"] for row in engine.store.advisories()] == ["AMD"]


async def test_owed_analysis_keeps_one_place_until_it_is_written(engine, monkeypatch):
    engine.settings.update({"analysis": {"daily_deep_limit": 1}})
    ask(engine, "NVDA")
    with monkeypatch.context() as patch:

        async def unavailable(*args, **kwargs):
            raise LLMError("channel unavailable")

        patch.setattr(engine.analyst, "analyse", unavailable)
        await cycle(engine)
    assert engine._queue["NVDA"]["owed"]
    # Outstanding work can still be written after the market's midnight. The stored row then
    # takes over from the reservation on its actual day, with no additional retry charge.
    day = market_day()
    monkeypatch.setattr("advisor.engine.market_day", lambda: day + timedelta(days=1))
    ask(engine, "AMD")
    await cycle(engine)
    assert engine.store.advisories() == [] and set(engine._queue) == {"NVDA"}
    engine._queue["NVDA"]["due"] = 0
    written_at = utcnow() + timedelta(days=1)
    monkeypatch.setattr(__name__ + ".utcnow", lambda: written_at)
    await cycle(engine)
    assert engine._written_today() == 1
    ask(engine, "MU", "manual")
    await cycle(engine)
    assert engine._written_today() == 2 and not engine._running and not engine._queue


async def test_a_merged_plan_request_keeps_its_exemption_when_absorbed_by_a_retry(engine, monkeypatch):
    ask(engine, "NVDA")
    with monkeypatch.context() as patch:

        async def interrupted(*args, **kwargs):
            engine.request_analysis("NVDA", trigger="plan", news_ids=[], delay=0)
            engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
            raise LLMError("channel unavailable")

        patch.setattr(engine.analyst, "analyse", interrupted)
        await cycle(engine)
    (job,) = engine._queue.values()
    assert job["trigger"] == "news" and job["uncapped"] and "owed" not in job
    assert engine._reserved_analyses() == 0
    engine.settings.update({"analysis": {"daily_deep_limit": 0}})
    await cycle(engine)
    assert [row["symbol"] for row in engine.store.advisories()] == ["NVDA"]


@pytest.mark.parametrize("trigger", ["scheduled", "initial", "anomaly"])
async def test_budget_holds_only_routine_work_until_new_york_midnight(engine, monkeypatch, trigger):
    from datetime import UTC, datetime

    from test_model_budget import CALL

    now = datetime(2026, 3, 8, 5, tzinfo=UTC)
    monkeypatch.setattr("advisor.engine.utcnow", lambda: now)
    engine.settings.update({"alerts": {"daily_model_budget_usd": 2, "pause_routine": True}})
    engine.store.add_model_call(CALL | {"at": iso(now), "model": "unknown"})
    assert engine.model_budget()["unpriced_calls"] == 1
    assert engine.model_budget()["cost"] is None
    engine.store.add_model_call(CALL | {"at": iso(now)})
    ask(engine, "AMD", trigger)
    ask(engine, "NVDA", "manual")
    await cycle(engine)
    assert [r["symbol"] for r in engine.store.advisories()] == ["NVDA"]
    (row,) = engine.queue()["rows"]
    assert row["waits"] == "budget" and row["until"] == "2026-03-09T04:00:00Z"
    assert engine.job_state("AMD") is None
    now += timedelta(hours=23)
    await cycle(engine)
    assert not engine.queue()["rows"]
    assert engine.store.latest_advisory("AMD")["trigger"] == trigger


async def test_budget_does_not_block_manual_upgrade_or_default_operation(engine):
    from test_model_budget import CALL

    engine.store.add_model_call(CALL)
    engine.settings.update({"alerts": {"daily_model_budget_usd": 2}})
    ask(engine, "AMD", "scheduled")
    await cycle(engine)
    assert engine.store.latest_advisory("AMD")
    engine.settings.update({"alerts": {"pause_routine": True}})
    ask(engine, "NVDA", "scheduled")
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    await cycle(engine)
    assert engine.store.latest_advisory("NVDA")["trigger"] == "manual"


@pytest.mark.parametrize("trigger", ["scheduled", "initial", "anomaly"])
@pytest.mark.parametrize("absorbed", [True, False])
async def test_budget_cannot_hold_a_retry_owing_important_news(engine, monkeypatch, trigger, absorbed):
    from test_model_budget import CALL
    from test_service import a_story

    engine.settings.update({"alerts": {"daily_model_budget_usd": 2, "pause_routine": True}})
    ask(engine, "NVDA", trigger)
    story = await a_story(engine, "material", "Nvidia raises full-year guidance")
    save = engine.analyst.analyse
    seen = []

    async def fail_twice(watch, *, take_news, news_ids, **kwargs):
        if not seen:
            engine._consider(story)
            engine.store.add_model_call(CALL)
        if seen or absorbed:
            await take_news()
        seen.append(list(news_ids))
        if len(seen) < 3:
            raise LLMError("temporary failure")
        return await save(watch, **kwargs)

    monkeypatch.setattr(engine.analyst, "analyse", fail_twice)
    for _ in range(2):
        await cycle(engine)
        assert engine.waiting("NVDA")["waits"] == "retry"
        engine._queue["NVDA"]["due"] = 0
    await cycle(engine)
    assert seen == [[story["id"]] if absorbed else [], [story["id"]], [story["id"]]]
    assert engine.store.latest_advisory("NVDA")


@pytest.mark.parametrize("material", [True, False])
async def test_initial_review_with_a_fresh_material_backfill_runs_through_a_budget_pause(
    engine, monkeypatch, material
):
    from conftest import article
    from test_model_budget import CALL

    engine.settings.update({"alerts": {"daily_model_budget_usd": 2, "pause_routine": True}})
    engine.store.add_model_call(CALL)
    engine.store.add_watch("NVDA", "Nvidia", None)

    async def backfill(*args, **kwargs):
        age = timedelta(hours=1 if material else 72)
        engine.newsroom._store_articles(
            [article("backfill", "Nvidia raises guidance", published_at=iso(utcnow() - age))]
        )

    monkeypatch.setattr(engine.newsroom, "collect", backfill)
    await engine._onboard("NVDA")
    assert engine._queue["NVDA"]["trigger"] == "initial"
    if material:
        assert engine._queue["NVDA"]["news_ids"]
        await cycle(engine)
        assert engine.store.latest_advisory("NVDA")
    else:
        assert engine.waiting("NVDA")["waits"] == "budget"
