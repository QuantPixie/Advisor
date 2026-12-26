"""Analysis retries and budget reminders are views of the same list-price ledger."""

import time
from datetime import UTC, datetime, timedelta

import httpx
from test_service import config

from advisor import llm, spending, timing
from advisor.api import create_app
from advisor.store import Store
from advisor.util import MARKET_TZ, iso, utcnow

CALL = {
    "task": "analysis",
    "model": "combo/gpt-6.2-sol",
    "state": "ok",
    "tokens": 1_000_000,
    "input_tokens": 1_000_000,
    "output_tokens": 0,
}


def test_old_calls_stay_unlinked_and_retries_include_failed_calls_and_advisors(tmp_path):
    path = tmp_path / "old.db"
    old = Store(path)
    old.add_model_call(CALL)
    old.execute("DROP INDEX model_calls_by_job")
    old.execute("ALTER TABLE model_calls DROP COLUMN job_id")
    old.execute("ALTER TABLE model_calls DROP COLUMN attempt_id")
    old.close()
    store = Store(path)
    job = {"job_id": "sample", "queued_clock": time.monotonic()}
    store.queue_timing("sample", "EX", "manual", "simulated", "revision", iso(utcnow()), [])
    with timing.measure(store, job) as first:
        first.state, first.requeued = "timeout", True
        store.add_model_call(CALL | {"state": "timeout"})
        store.add_model_call({"task": "reading", "model": "missing", "state": "failed"})
        store.add_model_call({"task": "analysis", "model": "missing", "state": "invalid"})
    with timing.measure(store, job) as last:
        token = llm._ledger.set(store.add_model_call)
        try:
            with llm._model_call(llm.Job("analysis", CALL["model"], "high", False), "opencodex") as fields:
                fields.update(
                    input_tokens=500_000,
                    output_tokens=0,
                    advisors=[{"model": "unknown", "usage": {"tokens": 33}}],
                )
        finally:
            llm._ledger.reset(token)
        timing.saved(store, 27)
    assert store.advisory_usage_job(27) == "sample"
    assert {r["attempt_id"] for r in store.job_receipts("sample")} == {first.id, last.id}
    usage = spending.report(store, 7, "UTC")
    jobs = usage["analyses"]
    assert jobs["unlinked"]["calls"] == 1
    (group,) = jobs["groups"]
    assert (group["trigger"], group["state"], group["jobs"]) == ("manual", "succeeded", 1)
    assert group["cost"] + jobs["unlinked"]["cost"] == usage["totals"]["cost"] == 5
    detail = jobs["recent"][0]["usage"]
    assert detail["total"] == {
        "calls": 4,
        "cost": 3,
        "tokens": 1_500_033,
        "unreported": 1,
        "unpriced_tokens": 33,
    }
    assert detail["last"]["cost"] == 1
    assert [a["cost"] for a in detail["attempts"]] == [2, 1]
    store.execute(
        "UPDATE model_calls SET at=? WHERE attempt_id=?", (iso(utcnow() - timedelta(days=10)), first.id)
    )
    jobs = spending.report(store, 7, "UTC")["analyses"]
    assert jobs["groups"][0]["cost"] == 1
    assert jobs["recent"][0]["usage"] == detail
    store.close()


async def test_daily_budget_is_optional_persistent_and_does_not_change_model_settings(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    app = create_app(cfg)
    engine = app.state.engine
    now = datetime(2026, 3, 8, 5, 0, tzinfo=UTC)
    monkeypatch.setattr("advisor.engine.utcnow", lambda: now)
    store = engine.store
    store.add_model_call(CALL | {"at": iso(now - timedelta(seconds=1))})
    store.add_model_call(CALL | {"at": iso(now)})
    store.add_model_call({"task": "reading", "state": "timeout", "model": "missing", "at": iso(now)})
    store.add_model_call({"task": "reading", "state": "ok", "model": "missing", "at": iso(now), "tokens": 77})
    # Spring forward. The next New York midnight is 23 hours later.
    store.add_model_call(CALL | {"at": iso(now + timedelta(hours=23))})
    await engine._model_budget_cycle()
    assert not store.alerts()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=cfg.public_url) as client:

        async def set_limit(value):
            return await client.put("/api/settings", json={"alerts": {"daily_model_budget_usd": value}})

        for value in (-1, True, "inf", "", None):
            assert (await set_limit(value)).status_code == 400
        assert (await set_limit("2.01")).status_code == 200
        await engine._model_budget_cycle()
        assert not store.alerts()
        assert (await set_limit(2)).status_code == 200
        models = engine.settings["llm"].copy()
        await engine._model_budget_cycle()
        (alert,) = store.alerts()
        assert alert["level"] == "notice"
        assert "API 标价" in alert["body"] and "1 次调用" in alert["body"] and "77 tokens" in alert["body"]
        assert engine.settings["llm"] == models
    await engine.stop()
    engine = create_app(cfg).state.engine
    assert engine.settings["alerts"]["daily_model_budget_usd"] == 2
    await engine._model_budget_cycle()
    assert len(engine.store.alerts()) == 1
    now += timedelta(hours=23)
    assert now.astimezone(MARKET_TZ).hour == 0
    await engine._model_budget_cycle()
    assert len(engine.store.alerts()) == 2
    now += timedelta(hours=24)
    await engine._model_budget_cycle()
    engine.store.add_model_call(CALL | {"at": iso(now + timedelta(days=1, seconds=-1))})
    now += timedelta(hours=24)
    await engine._model_budget_cycle()
    assert len(engine.store.alerts()) == 3
    assert "2026-03-10" in engine.store.alerts()[0]["body"]
    await engine.stop()


async def test_a_late_sunday_budget_crossing_does_not_send_a_monday_reminder(tmp_path, monkeypatch):
    engine = create_app(config(tmp_path)).state.engine
    now = datetime(2026, 3, 9, 3, 59, tzinfo=UTC)
    monkeypatch.setattr("advisor.engine.utcnow", lambda: now)
    engine.settings.update({"alerts": {"daily_model_budget_usd": 2}})
    await engine._model_budget_cycle()
    sunday = engine._budget_start
    engine.store.add_model_call(CALL | {"at": iso(now + timedelta(seconds=59))})
    now += timedelta(minutes=1)
    await engine._model_budget_cycle()
    assert spending.budget_usage(engine.store, sunday)["cost"] == 2
    assert not engine.store.alerts()
    await engine.stop()


def test_read_started_during_an_attempt_can_report_after_it_closed(store):
    job = {"job_id": "sample", "queued_clock": time.monotonic()}
    store.queue_timing("sample", "EX", "manual", "simulated", "revision", iso(utcnow()), [])
    token = llm._ledger.set(store.add_model_call)
    try:
        with timing.measure(store, job) as attempt:
            with llm._model_call(llm.Job("reading", CALL["model"], "high", False), "opencodex") as fields:
                attempt.finish()
                fields.update(input_tokens=12, output_tokens=8)
            store.add_model_call(CALL)
    finally:
        llm._ledger.reset(token)
    assert spending.job_usage(store, "sample")["total"]["tokens"] == 20
    assert spending.report(store, 7, "UTC")["analyses"]["unlinked"]["calls"] == 1
