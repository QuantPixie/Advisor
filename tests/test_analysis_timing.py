"""What the scheduler can account for after a model fails, work is interrupted, or an alert is shown."""

import asyncio
import json
import sqlite3

import pytest
from conftest import article
from test_service import engine as engine

from advisor.llm import LLMError, LLMTimeout


async def dispatch(engine):
    await engine._analysis_cycle()
    await asyncio.gather(*tuple(engine._tasks))


async def test_failed_model_and_successful_retry_keep_one_jobs_history(engine, monkeypatch):
    engine.store.add_watch("NVDA", "Nvidia", None)
    news = engine.store.add_news(article("measured", "PRIVATE headline and filing details", status="triaged"))
    engine.request_analysis("NVDA", trigger="news", news_ids=[news], note="PRIVATE portfolio", delay=0)
    job = engine._queue["NVDA"]
    job["queued_clock"] -= 4
    with monkeypatch.context() as patch:

        async def timeout(*args, **kwargs):
            raise LLMTimeout("PRIVATE model diagnostic")

        patch.setattr(engine.llm, "answer", timeout)
        await dispatch(engine)
    pending = engine.store.one("SELECT * FROM analysis_jobs WHERE id = ?", (job["job_id"],))
    assert pending["state"] == "retry" and pending["news_at"] and pending["advisory_id"] is None
    assert pending["data_mode"] == "simulated" and pending["version"]
    job["due"] = 0
    job["queued_clock"] -= 8
    await dispatch(engine)

    (advisory,) = engine.store.advisories()
    assert engine.store.alerts()[0]["advisory_id"] == advisory["id"]
    trace = engine.store.advisory_timing(advisory["id"])
    assert trace["job_id"] == job["job_id"] and trace["state"] == "succeeded"
    assert trace["news_to_alert_seconds"] >= 0
    first, second = trace["attempts"]
    assert first["id"] != second["id"] and (first["number"], second["number"]) == (1, 2)
    assert (first["state"], second["state"]) == ("timeout", "succeeded")
    assert first["queue_seconds"] >= 4 and second["queue_seconds"] >= 8
    spans = {s["name"]: s for s in first["stages"]}
    assert spans["model"]["state"] == "timeout" and spans["model"]["tokens"] is None
    assert "alert" not in spans and "save" not in spans
    spans = {s["name"]: s for s in second["stages"]}
    assert {"admission", "sources", "preparation", "model", "validation", "save", "alert"} <= set(spans)
    assert spans["model"]["tokens"] == 1200 and second["model_seconds"] == spans["model"]["seconds"]
    assert spans["alert"]["state"] == "succeeded" and second["seconds"] >= second["model_seconds"]
    assert "PRIVATE" not in json.dumps(trace)


@pytest.mark.parametrize("ending", ["crash", "cancel", "before_start", "exhausted"])
async def test_every_dispatch_reaches_a_terminal_state(engine, monkeypatch, ending):
    engine.store.add_watch("NVDA", "", None)
    entered = asyncio.Event()

    async def stop_here(*args, **kwargs):
        entered.set()
        if ending == "crash":
            raise ValueError("PRIVATE")
        if ending == "exhausted":
            raise LLMError("PRIVATE")
        await asyncio.Future()

    monkeypatch.setattr(engine.analyst, "analyse", stop_here)
    engine.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)
    if ending == "exhausted":
        engine._queue["NVDA"]["failed_at"] = -1e10
    await engine._analysis_cycle()
    (task,) = engine._tasks
    if ending in ("before_start", "cancel"):
        if ending == "cancel":
            await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    state = "cancelled" if ending in ("before_start", "cancel") else "failed"
    assert engine.store.scalar("SELECT state FROM analysis_attempts") == state
    assert engine.store.scalar("SELECT state FROM analysis_jobs") == state
    assert not engine._queue and not engine._running


async def test_timing_storage_failure_cannot_duplicate_or_drop_an_advisory(engine, monkeypatch):
    engine.store.add_watch("NVDA", "", None)

    def disk_failure(*args):
        raise sqlite3.OperationalError("disk unavailable")

    for name in ("queue_timing", "start_attempt_timing", "saved_attempt_timing", "finish_attempt_timing"):
        monkeypatch.setattr(engine.store, name, disk_failure)
    engine.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)
    await dispatch(engine)
    assert not engine._running and not engine._queue
    (saved,) = engine.store.advisories()
    assert engine.store.alerts()[0]["advisory_id"] == saved["id"]


async def test_waiting_job_cancellation_and_interrupted_process_are_counted(engine):
    for symbol in ("NVDA", "AMD"):
        engine.store.add_watch(symbol, "", None)
        engine.request_analysis(symbol, trigger="manual", news_ids=[], delay=0)
    engine.remove_symbol("NVDA")
    assert engine.store.scalar("SELECT state FROM analysis_jobs WHERE symbol='NVDA'") == "cancelled"
    pending = engine._queue["AMD"]
    engine.store.start_attempt_timing(pending["job_id"], "interrupted-test", 1, pending["asked_at"], 0.5)
    engine.store.interrupt_analysis_timings()
    assert engine.store.scalar("SELECT state FROM analysis_jobs WHERE symbol='AMD'") == "interrupted"
    attempt = engine.store.one("SELECT state, model_seconds, seconds FROM analysis_attempts")
    assert attempt == {"state": "interrupted", "model_seconds": None, "seconds": None}


async def test_news_gate_that_skips_analysis_keeps_its_model_wait(engine, monkeypatch):
    from advisor.timing import stage

    async def no_new_developments(*args):
        with stage("model_call", task="gate"):
            await asyncio.sleep(0.001)
        return False

    monkeypatch.setattr(engine, "_called_for", no_new_developments)
    engine.request_analysis("NVDA", trigger="news", news_ids=[], delay=0)
    await dispatch(engine)
    row = engine.store.one("SELECT state, model_seconds, stages FROM analysis_attempts")
    assert row["state"] == "skipped"
    gate = next(s for s in row["stages"] if s["name"] == "model_call")
    assert row["model_seconds"] == gate["seconds"] > 0


def test_model_wait_counts_overlapping_and_nested_intervals_once():
    from advisor.timing import Attempt

    trace = Attempt()
    trace.stages = [
        {"name": name, "start_seconds": start, "seconds": elapsed}
        for name, start, elapsed in [
            ("model_call", 0, 1),  # gate
            ("sources", 1, 2),
            ("model", 3, 10),
            ("model_call", 4, 6),
            ("model_call", 6, 7),
            ("model_call", 13.5, 1),
        ]
    ]
    assert trace.model_seconds() == 12
