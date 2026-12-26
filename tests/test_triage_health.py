"""Standard news triage measures committed work, independently of the optional screen."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import FakeLLM, article
from test_jev_newsroom import Decisions
from test_model_failover import BUSY, OK
from test_model_failover import runner as runner
from test_service import config
from test_service import engine as engine

from advisor.engine import Engine
from advisor.llm import LLMError
from advisor.settings import Settings


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(seconds=0)
    start = datetime(2026, 1, 5, 12, tzinfo=UTC)
    for module in ("advisor.engine", "advisor.newsroom", "advisor.store"):
        monkeypatch.setattr(module + ".utcnow", lambda: start + timedelta(seconds=clock.seconds))
    for module in ("advisor.engine", "advisor.newsroom"):
        monkeypatch.setattr(module + ".time", SimpleNamespace(monotonic=lambda: clock.seconds))
    return clock


def add(e, uid, **changes):
    row = article(uid, uid, symbols=["DEMO"], **changes)
    news_id = e.store.add_news(row)
    return e.store.news(news_id)


def broken(e):
    e.newsroom._llm.structured = AsyncMock(side_effect=LLMError("unavailable"))


async def test_holiday_triage_outage_stays_local_until_another_failed_round(engine, clock, monkeypatch):
    push = AsyncMock(return_value={"email": "ok"})
    monkeypatch.setattr("advisor.engine.dispatch", push)
    engine.settings.update({"channels": {"email": {"enabled": True}}})
    clock.seconds = 5 * 86400  # Saturday
    add(engine, "offline")
    broken(engine)
    for _ in range(4):
        await engine._triage_cycle()
        clock.seconds += 180
    await asyncio.gather(*engine._tasks)
    [local] = engine.store.alerts()
    assert "held" in local["deliveries"] and not push.called
    clock.seconds += 2 * 86400
    engine._triage_round()  # The clock alone cannot authorize a catch-up message.
    assert engine.store.alerts() == [local]
    for _ in range(3):
        await engine._triage_cycle()
        clock.seconds += 180
    await asyncio.gather(*engine._tasks)
    push.assert_awaited_once()
    assert len(engine.store.alerts()) == 2


async def test_rounds_not_batches_and_one_notice_across_restarts(tmp_path, clock, monkeypatch):
    push = AsyncMock(return_value={"email": "ok"})
    monkeypatch.setattr("advisor.engine.dispatch", push)
    for stage in range(3):
        e = Engine(config(tmp_path))
        try:
            await e.llm.close()
            e.llm = e.newsroom._llm = FakeLLM()
            if stage == 0:
                e.settings.update({"channels": {"email": {"enabled": True}}})
                clock.seconds += 86400
                await e._triage_cycle()
                assert not e.store.alerts()
                e.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 3}})
                for i in range(3):
                    add(e, str(i))
                broken(e)
                assert await e._triage_cycle() == 30
                assert e._triage_status()["failures"] == 1
                clock.seconds += 30
                assert await e._triage_cycle() == 30  # check age before the retry in 60 s
                assert not e.store.alerts()
                clock.seconds += 30
                assert await e._triage_cycle() == 30
                assert e.llm.structured.await_count == 6
                for _ in range(16):
                    clock.seconds += 180
                    await e._triage_cycle()
                status = (await e.overview())["triage"]
                assert status["failures"] == 18 and status["failed"] == 3 and status["told"]
                assert len(e.store.alerts()) == 1 and not e.outage()
            elif stage == 1:
                broken(e)
                await e._triage_cycle()
                assert len(e.store.alerts()) == 1
                e.llm = e.newsroom._llm = FakeLLM()
                add(e, "other")
                await e._triage_cycle()
                assert e._triage_status()["progress"] and e._triage_status()["failed"] == 3
                assert len(e.store.alerts()) == 1
                clock.seconds += 30
                await e._triage_cycle()
                assert not e._triage_status()["told"]
            else:
                add(e, "healthy")
                await e._triage_cycle()
            await asyncio.gather(*e._tasks)
            [alert] = e.store.alerts()  # that it works again asks nothing of the reader
            assert push.await_count == 1 and alert["level"] == "notice" and not alert["symbol"]
            assert len([row for row in e.store.activity() if "已恢复" in row["message"]]) == bool(stage)
        finally:
            await e.stop()


@pytest.mark.parametrize("late", ["failure", "success"])
async def test_parallel_partial_failure_and_independent_screen(engine, clock, late):
    engine.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 2}})
    original = engine.llm.structured

    async def mixed(*args, **kwargs):
        fails = "blocked" in kwargs["user"]
        if fails == (late == "failure"):
            await asyncio.sleep(0)
        if fails:
            raise LLMError("busy")
        return await original(*args, **kwargs)

    engine.llm.structured = mixed
    add(engine, "blocked")
    for uid in ("first", "second"):
        add(engine, uid)
        clock.seconds += 90
        await engine._triage_cycle()
        assert not engine.store.alerts()
        assert engine._triage_status()["failures"] == 0
    engine.settings.update({"alerts": {"quiet_enabled": True, "quiet_start": "00:00", "quiet_end": "23:59"}})
    for _ in range(3):
        clock.seconds += 180
        await engine._triage_cycle()
    await asyncio.gather(*engine._tasks)
    [alert] = engine.store.alerts()
    assert "held" in alert["deliveries"]
    engine.store.add_watch("DEMO", "Demo Corp", None)
    engine.newsroom._jev = Decisions()
    clock.seconds += 180
    await engine._triage_cycle()
    assert not engine._triage_status()["stories"] and engine._triage_status()["told"]
    assert len(engine.store.alerts()) == 1


async def test_reopened_version_has_its_own_wait_and_stale_failure_does_not_count(engine, clock):
    row = add(engine, "original")
    clock.seconds += 900
    revised = row | {"summary": "Replacement"}

    async def outdated(*args, **kwargs):
        engine.store.refresh_news(revised)
        raise LLMError("old")

    engine.llm.structured = outdated
    await engine._triage_cycle()
    assert not engine._triage_status()["failed"]
    broken(engine)
    await engine._triage_cycle()
    assert engine._triage_status()["waiting_since"] != row["fetched_at"]
    clock.seconds += 30
    await engine._triage_cycle()
    assert not engine.store.alerts()


async def test_first_arrival_deadline_and_actual_story_count(engine, clock):
    assert engine.settings["tuning"]["triage_wait_seconds"] == 0
    with pytest.raises(ValueError):
        engine.settings.update({"tuning": {"triage_wait_seconds": 4}})
    engine.settings.update({"tuning": {"triage_wait_seconds": 3, "triage_batch": 3}})
    lead = add(engine, "one")
    engine._news_arrived([lead])
    assert await engine._triage_cycle() == 3
    clock.seconds += 2
    engine._news_arrived([add(engine, "two"), add(engine, "retelling", cluster_id=lead["id"])])
    assert await engine._triage_cycle() == 1 and not engine.llm.calls
    clock.seconds += 1
    await engine._triage_cycle()
    assert engine.llm.calls == ["triage"]
    assert engine.store.scalar("SELECT stories FROM triage_batches") == 2


@pytest.mark.parametrize("case", ["full", "rtpr", "sec", "10-Q", "revision", "backlog", "retry"])
async def test_no_batch_wait_for_priority_or_ready_work(engine, clock, case):
    engine.settings.update({"tuning": {"triage_wait_seconds": 3, "triage_batch": 2 if case == "full" else 4}})
    if case in ("backlog", "retry"):
        add(engine, "older")
        if case == "retry":
            broken(engine)
            await engine._triage_cycle()
            clock.seconds += 30
            engine.llm = engine.newsroom._llm = FakeLLM()
    first = add(engine, "ordinary")
    engine._news_arrived([first])
    if case == "revision":
        engine.store.refresh_news(first | {"summary": "Changed"})
    elif case not in ("backlog", "retry"):
        engine._news_arrived([add(engine, case, source=case if case in ("rtpr", "sec") else "google_news")])
    await engine._triage_cycle()
    assert engine.llm.calls == ["triage"] and not engine.store.pending_triage(1)


async def test_six_rounds_yield_then_resume_only_immediately_eligible_work(engine, clock):
    engine.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 1}})
    for i in range(7):
        add(engine, str(i))
    assert await engine._triage_cycle() == 0
    assert len(engine.llm.calls) == 6
    assert await engine._triage_cycle() == 180
    assert len(engine.llm.calls) == 7
    add(engine, "not ready")
    engine.llm.ready = False
    assert await engine._triage_cycle() == 180
    assert not engine.store.alerts()


async def test_analysis_wait_defaults_to_ninety_and_keeps_stored_override(tmp_path, clock):
    e = Engine(config(tmp_path))
    try:
        e.request_analysis("DEMO", trigger="news", news_ids=[1])
        clock.seconds += 70
        e.request_analysis("DEMO", trigger="news", news_ids=[2])
        assert e._queue["DEMO"]["due"] == 90 and e._queue["DEMO"]["news_ids"] == [1, 2]
        e.settings.update({"analysis": {"debounce_seconds": 180}})
        assert Settings(e.store)["analysis"]["debounce_seconds"] == 180
    finally:
        await e.stop()


async def test_skipped_admission_returns_new_story_and_retelling_needs_no_second_gate(engine, monkeypatch):
    engine.store.add_watch("DEMO", "Demo Corp", None)
    first = add(engine, "first")["id"]
    later = add(engine, "later")["id"]
    same = add(engine, "same", cluster_id=first)["id"]
    gate = AsyncMock()
    monkeypatch.setattr(engine, "_weigh_news", gate)
    running = {"news_ids": [first], "incoming_news": [same], "note": ""}
    assert await engine._take_news("DEMO", running) == ([], "")
    gate.assert_not_awaited()

    async def skip(symbol, job):
        engine.request_analysis(symbol, trigger="news", news_ids=[later, later])
        return False

    monkeypatch.setattr(engine, "_weigh_news", skip)
    engine.request_analysis("DEMO", trigger="news", news_ids=[first])
    await engine._analysis_cycle()
    await asyncio.gather(*engine._tasks)
    assert engine._queue["DEMO"]["news_ids"] == [later]


async def test_only_backoff_left_after_six_rounds_does_not_spin(engine, clock):
    engine.settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 1}})
    add(engine, "blocked")
    broken(engine)
    await engine._triage_cycle()
    engine.llm = engine.newsroom._llm = FakeLLM()
    for n in range(6):
        add(engine, str(n))
    assert await engine._triage_cycle() == 30
    assert len(engine.llm.calls) == 6


async def test_primary_busy_then_backup_files_noise_as_one_success(engine, runner, monkeypatch):
    noise = OK._replace(
        text='{"items":[{"id":1,"relevant":false,"importance":2,"sentiment":0,"event_type":"other",'
        '"novelty":"new","promotional":false,"summary_zh":"与公司无关"}]}'
    )
    wire = AsyncMock(side_effect=[BUSY, noise])
    monkeypatch.setattr("advisor.codexrun.turn", wire)
    engine.newsroom._llm = runner
    row = add(engine, "local")
    await engine._triage_cycle()
    assert wire.await_count == 2 and engine.store.news(row["id"])["status"] == "noise"
    assert engine._triage_status()["progress"] and not engine._triage_status()["failures"]
    assert not engine.store.alerts()


async def test_more_stock_tags_during_a_failure_do_not_put_the_new_tags_in_backoff(engine, clock):
    row = add(engine, "shared")
    normal = engine.llm.structured

    async def outdated(*args, **kwargs):
        engine.store.link_news_symbols("shared", ["EXTRA"])
        raise LLMError("old")

    engine.llm.structured = outdated
    await engine._triage_cycle()
    assert not engine._triage_status()["failed"]
    assert engine.newsroom.ready_backlog()
    engine.llm.structured = normal
    await engine._triage_cycle()
    assert engine.store.news(row["id"])["status"] == "triaged"
    assert not engine.store.alerts()
