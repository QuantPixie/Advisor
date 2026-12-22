"""Failover belongs to one standard-model execution, never to an order or a decision model."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from advisor import codexrun, llm, settings, tuning
from advisor.api import create_app
from advisor.config import Config
from advisor.opencodex import catalogue

SOL = "combo/gpt-6.2-sol"
ASTRA = "combo/gpt-6.3-astra"
OPUS = "combo/claude-opus-5-5"
DIRECT_ASTRA = "gpt-6.3-astra"
DIRECT_OPUS = "anthropic/claude-opus-5-6"
OK = codexrun.Ran('{"items":[]}', [], {"input_tokens": 4, "output_tokens": 2}, "completed")
BUSY = codexrun.Ran("", [], {}, "failed", "busy", "serverOverloaded", http_status=503)
TIMEOUT = codexrun.Ran("", [], {}, "timeout")


def subscriptions():
    return catalogue(
        [
            {"id": name, "owned_by": owner}
            for name, owner in (
                (DIRECT_ASTRA, "openai"),
                (DIRECT_OPUS, "anthropic"),
                (DIRECT_OPUS + "--fast", "anthropic"),
                ("anthropic-apikey/claude-opus-5-6", "anthropic-apikey"),
                ("cursor/claude-opus-5-6", "cursor"),
                ("combo/unlisted", "openai"),
            )
        ],
        {
            "providerBilling": {
                "openai": "subscription",
                "anthropic": "subscription",
                "anthropic-apikey": "consent",
                "cursor": "subscription",
            }
        },
    )


def test_default_backups_require_a_second_direct_subscription_and_exclude_order_readings():
    rows = subscriptions()
    defaults = settings.DEFAULTS["llm"]
    disabled = {
        "gate",
        "checkpoint",
        "checkpoint_fast",
        "checkpoint_source",
        "event_corroboration",
        "event_criteria",
        "event_judge",
        "event_review",
        "intraday",
        "calibration_judge",
    }
    assert set(defaults["fallbacks"]) == set(llm.TASKS)
    assert {key for key, value in defaults["fallbacks"].items() if not value} == disabled
    for task, chosen in defaults["fallbacks"].items():
        assert llm.backup_model(task, DIRECT_ASTRA, chosen, rows) == ("" if task in disabled else DIRECT_OPUS)
        assert llm.backup_model(task, DIRECT_OPUS, chosen, rows) == ("" if task in disabled else DIRECT_ASTRA)
        if task in disabled:
            assert llm.backup_candidates(task, rows) == {}

    def automatic(catalog, primary=DIRECT_ASTRA):
        return llm.backup_model("discussion", primary, llm.AUTO_BACKUP, catalog)

    assert not automatic(rows[:1] + rows[2:])  # priority, API, relay and combo are all ineligible
    assert not automatic(rows, "combo/unlisted")
    assert not automatic(rows, "missing/model")
    assert not automatic([rows[0], rows[1] | {"subscription": False}])
    assert not automatic([rows[0], rows[1] | {"metered": True}])
    assert not automatic([rows[0], rows[1] | {"route": []}])
    mixed = {"id": "combo/both", "route": [{"id": DIRECT_ASTRA}, {"id": DIRECT_OPUS}]}
    assert not automatic([*rows, mixed], mixed["id"])
    assert llm.strongest(llm.on_offer(rows)[0]) == [DIRECT_OPUS, DIRECT_ASTRA]


async def test_assignment_and_standby_do_not_depend_on_catalogue_order(tmp_path):
    rows = subscriptions()
    # A full catalogue contains other models by the same vendors as well as priority aliases.
    rows = [
        rows[1] | {"id": "anthropic/claude-sonnet-5-6"},
        rows[0] | {"id": "gpt-6.2-sol"},
        *rows,
    ]
    defaults = settings.DEFAULTS["llm"]
    proxy = AsyncMock()
    backend = llm.OpencodexBackend(proxy, defaults["tasks"], tmp_path, fallbacks=defaults["fallbacks"])
    for snapshot in (rows, rows[::-1]):
        proxy.models.return_value = snapshot
        for task in llm.PREFERENCES:
            model, effort = await backend.assign(task)
            opus = task in {"discussion", "reading", "draft_check", "brief", "assistant"}
            assert model == (DIRECT_OPUS if opus else DIRECT_ASTRA), task
            standby = await backend.standby(llm.Job(task, model, effort, False))
            if task in llm.AUTO_BACKUP_TASKS:
                assert standby and standby.model == (DIRECT_ASTRA if opus else DIRECT_OPUS), task
            else:
                assert standby is None, task


def test_backup_effort_validation_and_persistent_opt_out(tmp_path):
    config = Config("127.0.0.1", 0, tmp_path, "", "http://demo.invalid", True)
    app = create_app(config)
    app.state.engine.llm.opencodex._catalog = time.monotonic(), subscriptions()
    with TestClient(app) as client:

        def save(**values):
            return client.put("/api/settings", json={"llm": values})

        for invalid in (
            {"unknown": "low"},
            {"discussion": "ultra"},
            {"discussion": 2},
            {"discussion": "none"},
            {"intraday": "high"},
            [],
        ):
            assert save(fallback_efforts=invalid).status_code == 400
        assert save(fallbacks={"event_judge": llm.AUTO_BACKUP}).status_code == 400
        assert save(fallbacks={"event_corroboration": DIRECT_OPUS}).status_code == 400
        assert save(fallbacks={"event_search": DIRECT_OPUS + "--fast"}).status_code == 400
        assert save(fallbacks={"event_search": "anthropic-apikey/claude-opus-5-6"}).status_code == 400
        assert save(fallbacks={"event_search": DIRECT_OPUS}).status_code == 200
        assert (
            save(
                fallbacks={"event_judge": DIRECT_OPUS},
                tasks={"event_judge": {"model": DIRECT_ASTRA}},
                fallback_efforts={"event_judge": "medium"},
            ).status_code
            == 200
        )
        result = save(fallback_efforts={"discussion": "high"})
        assert result.json()["llm"]["fallback_efforts"]["discussion"] == "high"
        disabled = save(fallbacks={"discussion": ""})
        assert disabled.json()["llm"]["fallback_efforts"]["discussion"] == ""
        assert save(fallback_efforts={"discussion": "low"}).status_code == 400
    restarted = create_app(config)
    with TestClient(restarted) as client:
        current = client.get("/api/settings").json()["llm"]
        assert current["fallbacks"]["discussion"] == ""
        assert current["fallbacks"]["event_judge"] == DIRECT_OPUS
        assert current["fallback_efforts"]["event_judge"] == "medium"
        assert current["fallbacks"]["reading"] == llm.AUTO_BACKUP
        restored = client.put("/api/settings", json={"llm": {"fallbacks": {"discussion": llm.AUTO_BACKUP}}})
        assert restored.json()["llm"]["fallbacks"]["discussion"] == llm.AUTO_BACKUP


async def test_page_reader_prefers_medium_opus_and_low_astra_independently(tmp_path):
    catalog = subscriptions()
    proxy = AsyncMock()
    proxy.models.return_value = catalog
    backend = llm.OpencodexBackend(proxy, {}, tmp_path, fallbacks={"reading": llm.AUTO_BACKUP})
    assert await backend.recommend("reading") == await backend.assign("reading") == (DIRECT_OPUS, "medium")
    job = llm.Job("reading", DIRECT_OPUS, "medium", False)
    standby = await backend.standby(job)
    assert (standby.model, standby.effort) == (DIRECT_ASTRA, "low")
    assert (await backend.standby(job._replace(model=DIRECT_ASTRA, effort="low"))).effort == "medium"
    proxy.models.return_value = catalog[:1]
    assert await backend.assign("reading") == (DIRECT_ASTRA, "low")
    assert await backend.standby(job._replace(model=DIRECT_ASTRA)) is None


async def test_different_backup_effort_reaches_the_wire_and_the_ledger(runner, monkeypatch):
    backend = runner._backends[0]
    backend._choices["triage"] = {"model": DIRECT_ASTRA, "effort": "low"}
    backend.fallbacks["triage"] = llm.AUTO_BACKUP
    backend.fallback_efforts = {"triage": "high"}
    rows = subscriptions()
    runner.opencodex._catalog = time.monotonic(), rows
    runner.opencodex.models.return_value = rows
    calls = []
    runner.ledger = calls.append
    wire = AsyncMock(side_effect=[BUSY, OK])
    monkeypatch.setattr(codexrun, "turn", wire)
    await runner.probe("triage")
    expected = [(DIRECT_ASTRA, "low"), (DIRECT_OPUS, "high")]
    assert [(item.kwargs["model"], item.kwargs["effort"]) for item in wire.await_args_list] == expected
    assert [(call["model"], call["effort"]) for call in calls] == expected
    row = next(row for row in await runner.plan() if row["task"] == "triage")
    assert (row["backup_model"], row["backup_effort"]) == expected[-1]
    backend.fallback_efforts = {}
    job = llm.Job("triage", DIRECT_ASTRA, "xhigh", False)
    assert (await backend.standby(job)).effort == llm.TASKS["triage"].effort
    backend.fallbacks["triage"] = DIRECT_OPUS
    assert (await backend.standby(job)).effort == "xhigh"
    backend.fallback_efforts = {"triage": "none"}
    assert (await backend.standby(job)).effort == "low"


def routes():
    # The compatibility list reports OpenAI even for the Anthropic combo.
    return catalogue(
        [{"id": model, "owned_by": "openai"} for model in [SOL, ASTRA, OPUS, SOL + "--fast"]],
        {
            "combos": [
                {
                    "id": name.split("/")[1],
                    "strategy": "failover",
                    "targets": [
                        {"provider": owner + suffix, "model": name.split("/")[1], "metered": bool(suffix)}
                        for suffix in ("", "-apikey")
                    ],
                }
                for name, owner in [(SOL, "openai"), (ASTRA, "openai"), (OPUS, "anthropic")]
            ]
        },
    )


@pytest.fixture
async def runner(tmp_path, monkeypatch):
    obj = llm.LLM(
        settings.DEFAULTS["llm"]
        | {
            "tasks": {task: {"model": SOL} for task in llm.TASKS},
            "fallbacks": dict.fromkeys(llm.TASKS, OPUS),
            "advisors": {"enabled": False},
        },
        tmp_path,
    )
    monkeypatch.setattr(codexrun, "available", lambda: True)
    monkeypatch.setattr(obj.opencodex, "models", AsyncMock(return_value=routes()))
    monkeypatch.setattr(obj.opencodex, "ensure", AsyncMock(return_value="http://127.0.0.1:19399"))
    try:
        yield obj
    finally:
        await obj.close()


def test_fallback_checks_every_leg_and_priority_alias_and_never_changes_the_combo(tmp_path):
    rows = routes()
    assert llm.fallback_problem(SOL, ASTRA, rows)
    assert llm.fallback_problem(SOL + "--fast", SOL, rows)
    assert llm.fallback_problem("combo/unknown", OPUS, rows)
    assert llm.fallback_problem(SOL, "combo/missing", rows)
    assert not llm.fallback_problem(SOL, OPUS, rows)
    assert not llm.fallback_problem(OPUS, SOL + "--fast", rows)
    rows[0]["target_providers"][1] = "anthropic-apikey"
    assert llm.fallback_problem(SOL, OPUS, rows)


def test_settings_validate_the_pair_on_either_edit_and_retain_the_primary(tmp_path):
    app = create_app(Config("127.0.0.1", 0, tmp_path, "", "http://demo.invalid", True))
    app.state.engine.llm.opencodex._catalog = (
        time.monotonic(),
        [*routes(), {"id": "gpt-6.3-astra", "provider": "openai"}],
    )
    with TestClient(app) as client:

        def save(**values):
            return client.put("/api/settings", json={"llm": values})

        for value in [ASTRA, SOL, "--unsafe", 5, ["model"], "combo/none"]:
            assert save(fallbacks={"triage": value}).status_code == 400
        assert save(fallbacks={"not-a-task": OPUS}).status_code == 400
        result = save(fallbacks={"triage": OPUS})
        assert result.status_code == 200
        assert result.json()["llm"]["tasks"]["triage"] == {"model": "", "effort": ""}
        assert save(tasks={"triage": {"model": OPUS}}).status_code == 400
        saved = save(tasks={"triage": {"model": OPUS}}, fallbacks={"triage": ASTRA})
        assert saved.json()["llm"]["fallbacks"]["triage"] == ASTRA
        assert save(fallbacks={"triage": ""}).json()["llm"]["tasks"]["triage"]["model"] == OPUS


async def test_last_task_is_passive_and_scoped_to_the_current_configuration(runner, monkeypatch):
    wire = AsyncMock(side_effect=[BUSY, OK, TIMEOUT, BUSY])
    monkeypatch.setattr(codexrun, "turn", wire)
    assert runner.ready and runner.last_task is None and not wire.called
    await runner.probe("triage")
    assert runner.last_task["task"] == "triage" and runner.last_task["ok"] is True
    with pytest.raises(llm.ModelBusy):
        await runner.probe("triage")
    assert runner.ready and runner.last_task["ok"] is False
    runner.configure(settings.DEFAULTS["llm"])
    assert runner.last_task is None and wire.await_count == 4


@pytest.mark.parametrize("task", llm.TASKS)
async def test_each_standard_task_can_switch_once_and_records_both_attempts(runner, monkeypatch, task):
    calls = []
    runner.ledger = calls.append
    wire = AsyncMock(side_effect=[BUSY, OK, OK])
    monkeypatch.setattr(codexrun, "turn", wire)
    receipt = await runner.probe(task)
    first, second = (item.kwargs for item in wire.await_args_list)
    assert first["model"] == SOL and second["model"] == OPUS
    for field in ("prompt", "system", "schema", "research", "mcp"):
        assert first[field] == second[field]
    assert first["fail_fast"] and second["fail_fast"] and receipt.model.startswith(f"opencodex:{OPUS} ")
    assert [(row["state"], row["model"], row["task"]) for row in calls] == [
        ("failed", SOL, task),
        ("ok", OPUS, task),
    ]
    assert calls[-1]["fallback"] == "primary_busy"
    if task == "triage":
        assert first["seconds"] == 30 and second["seconds"] <= 45
    if task == "gate":
        assert first["seconds"] == 180
    assert (await runner.probe(task)).model.startswith(f"opencodex:{SOL} ")
    assert wire.await_count == 3


async def test_switch_is_bounded_and_cancellation_or_a_refusal_is_not_a_provider_outage(runner, monkeypatch):
    wire = AsyncMock(
        side_effect=[
            TIMEOUT,
            BUSY,
            asyncio.CancelledError(),
            BUSY._replace(error_kind="badRequest", http_status=400),
        ]
    )
    monkeypatch.setattr(codexrun, "turn", wire)
    with pytest.raises(llm.ModelBusy):
        await runner.probe("triage")
    with pytest.raises(asyncio.CancelledError):
        await runner.probe("triage")
    with pytest.raises(llm.RequestRefused):
        await runner.probe("triage")
    assert [call.kwargs["model"] for call in wire.await_args_list] == [SOL, OPUS, SOL, SOL]


async def test_combo_drift_disables_the_switch_and_a_pinned_repair_never_changes_models(runner, monkeypatch):
    wire = AsyncMock(side_effect=[BUSY, OK, BUSY])
    monkeypatch.setattr(codexrun, "turn", wire)
    with pytest.raises(llm.ModelBusy):
        await runner._complete("s", "u", {}, "analysis", False, required_model=f"opencodex:{SOL} · high")
    await runner._complete("s", "u", {}, "analysis", False, required_model=f"opencodex:{OPUS} · high")
    runner.opencodex.models.return_value[2]["target_providers"][0] = "openai"
    with pytest.raises(llm.ModelBusy):
        await runner.probe("triage")
    assert [call.kwargs["model"] for call in wire.await_args_list] == [SOL, OPUS, SOL]


async def test_disabling_a_backup_during_the_primary_prevents_a_second_request(runner, monkeypatch):
    async def disable(**kwargs):
        assert kwargs["model"] == SOL
        runner.configure(settings.DEFAULTS["llm"])
        return BUSY

    monkeypatch.setattr(codexrun, "turn", disable)
    with pytest.raises(llm.ModelBusy):
        await runner.probe("triage")


async def test_only_the_failed_stage_is_retried_and_the_valid_memo_is_used_twice(runner, monkeypatch):
    memo = OK._replace(
        text='{"findings":[],"unverified":["source"]}', lookups=[{"who": "", "what": "news", "found": ""}]
    )
    wire = AsyncMock(side_effect=[TIMEOUT, memo, BUSY, OK])
    monkeypatch.setattr(codexrun, "turn", wire)
    calls = []
    runner.ledger = calls.append
    reply, label = await runner._complete("write", "evidence", {}, "analysis", True)
    assert [r["task"] for r in calls] == ["research", "research", "analysis", "analysis"]
    assert calls[1]["fallback"] == "primary_timeout" and calls[3]["fallback"] == "primary_busy"
    assert OPUS in reply.researcher and OPUS in label and reply.research_state == "complete"
    assert reply.memo and all(reply.memo in c.kwargs["prompt"] for c in wire.await_args_list[2:])
    assert [c.kwargs["research"] for c in wire.await_args_list] == [True, True, False, False]


async def test_shared_batch_deadline_and_a_broken_fallback_cannot_loop(runner, monkeypatch):
    ledger = []
    runner.ledger = ledger.append

    async def slow(**kwargs):
        if kwargs["model"] == SOL:
            return BUSY
        await asyncio.Event().wait()

    runner.tuning = lambda: tuning.DEFAULTS | {"triage_seconds": 0.1}
    wire = AsyncMock(side_effect=slow)
    monkeypatch.setattr(codexrun, "turn", wire)
    with pytest.raises(llm.LLMTimeout):
        await asyncio.wait_for(runner.probe("triage"), 1)
    assert wire.await_count == 2
    assert [entry["state"] for entry in ledger] == ["failed", "timeout"]
    wire.side_effect = [BUSY, OK._replace(text="bad json"), OK]
    await runner.probe("triage")
    assert [c.kwargs["model"] for c in wire.await_args_list[2:]] == [SOL, OPUS, OPUS]


@pytest.mark.parametrize("second", [None, "newest evidence"])
async def test_a_one_time_refresh_is_not_lost_when_the_writer_fails(runner, monkeypatch, second):
    refresh = AsyncMock(side_effect=["new evidence", second])
    wire = AsyncMock(side_effect=[BUSY, OK])
    monkeypatch.setattr(codexrun, "turn", wire)
    await runner._complete("judge", "stale", {}, "analysis", False, refresh_material=refresh)
    assert [c.kwargs["prompt"] for c in wire.await_args_list] == ["new evidence", second or "new evidence"]


async def test_no_evidence_from_the_fallback_preserves_partial_research_and_its_source(runner, monkeypatch):
    wire = AsyncMock(side_effect=[TIMEOUT._replace(written="partial facts"), BUSY, OK])
    monkeypatch.setattr(codexrun, "turn", wire)
    reply, _ = await runner._complete("judge", "news", {}, "analysis", True)
    assert reply.research_state == "interrupted" and SOL in reply.researcher
    assert "partial facts" in wire.await_args_list[-1].kwargs["prompt"]


def test_provider_retries_only_disabled_when_the_caller_manages_failover():
    normal = codexrun.overrides("http://localhost", False, None)
    quick = codexrun.overrides("http://localhost", False, None, fail_fast=True)
    for key, value in [("request_max_retries", 1), ("stream_max_retries", 2)]:
        assert any(s.endswith(f".{key}={value}") for s in normal)
        assert any(s.endswith(f".{key}=0") for s in quick)
