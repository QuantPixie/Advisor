"""Replay HTTP and release contract. No live model, brokerage, scheduler or credentials."""

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import article

from advisor import calibration_policy as policy
from advisor.api import create_app
from advisor.config import Config
from advisor.jev import USES, Asked, Choice, Jev, Level
from advisor.settings import Settings
from advisor.util import iso, utcnow

MODEL = "liquid/d1.2"
ROOT = "/api/calibration"


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    monkeypatch.delenv("LIQUID_API_KEY", raising=False)
    config = Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True)
    app = create_app(config)
    e = app.state.engine
    e.settings.update(
        {
            "jev": {
                "provider": "liquid",
                "enabled": True,
                "model": "d1.2",
                "liquid_api_key": "demo-test-only",
                "uses": {"screen": "shadow"},
            }
        }
    )
    e.store.add_watch("NVDA", "NVIDIA", None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=config.public_url
        ) as client:
            yield e, client
    finally:
        await e.stop()


def seed(e, important=160, other=60):
    for idx in range(important + other):
        material = idx < important
        e.store.add_news(
            article(
                f"unique-{idx}",
                f"{'Contract' if material else 'Routine'} report {idx}",
                status="triaged",
                importance=80 if material else 15,
            )
        )


async def judge(use, model, state, questions):
    assert use == "screen" and model == MODEL and "importance" in questions
    skip = state["title"].startswith("Routine")
    return Asked(
        {
            "importance": Level(1 if skip else 4, 1),
            "relevant:NVDA": Choice("other", 1, 1, {"subject": 0, "affected": 0}),
        },
        20,
        model,
        123,
    )


async def preview(client, use="screen", model=MODEL, days=7):
    result = await client.post(ROOT + "/preview", json=dict(use=use, days=days, model=model))
    assert result.is_success, result.text
    assert "demo-test-only" not in result.text
    return result.json()


async def begin(e, client, **kwargs):
    ticket = await preview(client, **kwargs)
    assert ticket["can_start"], ticket
    r = await client.post(ROOT + "/start", json={"token": ticket["token"]})
    assert r.is_success, r.text
    assert r.json()["state"] == "running"
    await e.calibration._task
    return ROOT + "/" + r.json()["id"]


async def test_release_needs_independent_coverage_and_specific_explicit_activation(dashboard, monkeypatch):
    e, client = dashboard
    seed(e)
    mock = AsyncMock(side_effect=judge)
    monkeypatch.setattr(e.jev, "replay", mock)
    t = await preview(client)
    assert t["count"] == t["calls"] == 220 and t["tokens"] > 0 and t["usd"] > 0 and not t["unlabeled"]
    mock.assert_not_awaited()
    assert not e.jev.calibrated("screen") and e.jev.mode("screen") == "shadow"
    post = {"token": t["token"]}
    started = await client.post(ROOT + "/start", json=post)
    path = ROOT + "/" + started.json()["id"]
    await e.calibration._task
    assert (await client.post(ROOT + "/start", json=post)).status_code == 409
    r = (await client.get(path)).json()
    assert r["state"] == "passed" and r["protected"] == 160 and r["actions"] == 60 and not r["wrong"]
    assert r["calls"] == mock.await_count == 220 and r["used_tokens"] == 220 * 123
    assert not r["active"] and r["can_activate"] and e.jev.mode("screen") == "shadow"
    assert not e.store.jev_stats("")
    assert e.store.scalar("SELECT COUNT(*) FROM news WHERE status='triaged'") == 220
    assert all(
        e.store.scalar(f"SELECT COUNT(*) FROM {name}") == 0
        for name in (
            "advisories",
            "plan_steps",
            "standing_orders",
            "event_watches",
            "orders",
            "analysis_jobs",
        )
    )
    patch = {"jev": {"uses": {"screen": "on"}}}
    assert (await client.put("/api/settings", json=patch)).status_code == 400
    released = await client.post(path + "/activate")
    assert released.is_success and released.json()["active"] and released.json()["can_rollback"]
    assert (await client.post(path + "/activate")).status_code == 409
    assert e.jev.mode("screen") == "on" and not e.jev.calibrated("same_story")
    assert not e.jev.calibrated("screen", "liquid/d1.2-ultra")
    assert Jev(None, Settings(e.store), e.store).mode("screen") == "on"
    assert (await client.put("/api/settings", json=patch)).is_success
    assert next(u for u in e.decision_models()["uses"] if u["use"] == "screen")["calibrated"]
    e.settings.update({"analysis": {"deep_threshold": 65}})
    assert e.jev.mode("screen") == "shadow" and not e.calibration.report(r["id"])["can_activate"]
    e.settings.update({"analysis": {"deep_threshold": 60}})
    assert e.jev.mode("screen") == "shadow"
    assert (await client.post(path + "/activate")).is_success
    assert (await client.post(path + "/rollback")).is_success
    assert e.jev.mode("screen") == "shadow" and not e.jev.calibrated("screen")
    assert (await client.post(path + "/rollback")).status_code == 409
    assert (await client.put("/api/settings", json=patch)).status_code == 400
    assert e.store.scalar("SELECT COUNT(*) FROM calibration_changes") == 4


async def test_replay_low_availability_and_false_skip_are_not_release_evidence(dashboard, monkeypatch):
    e, client = dashboard
    seed(e)

    async def unsafe(use, model, state, questions):
        return await judge(use, model, state | {"title": "Routine"}, questions)

    monkeypatch.setattr(e.jev, "replay", unsafe)
    path = await begin(e, client)
    report = (await client.get(path)).json()
    assert report["state"] == "rejected" and report["wrong"] == 1 and len(report["errors"]) == 1
    assert report["early_stop"] and report["done"] < report["total"]
    assert report["more_errors"] == 0 and report["errors"][0]["expected"] is False
    assert (await client.post(path + "/activate")).status_code == 409
    monkeypatch.setattr(e.jev, "replay", AsyncMock(return_value=None))
    path = await begin(e, client)
    r = (await client.get(path)).json()
    assert r["state"] == "failed" and r["calls"] == 5 and r["unavailable"] == 5
    assert not e.jev.calibrated("screen")


async def test_blind_labels_are_final_unjudged_and_uncertain_cannot_enable(dashboard, monkeypatch):
    e, client = dashboard
    # A real, isolated news history with a plan, and no pending event.
    e.store.add_advisory(
        dict(
            symbol="NVDA",
            created_at=iso(utcnow() - timedelta(hours=3)),
            trigger="manual",
            news_ids=[],
            stance="hold",
            conviction=50,
            importance=70,
            headline="keep this private",
            analysis={"plan": {"stop": None, "checkpoints": []}},
            context={"account": "private"},
        )
    )
    seed(e, 50, 0)

    async def respond(request):
        body = json.loads(request.content)
        assert "private" not in str(body) and body["model"] == "d1.2"
        return httpx.Response(
            200,
            json={
                "answers": {
                    "expedite": {
                        "type": "choice",
                        "choice": "review",
                        "confidence": 0.95,
                        "probabilities": {"review": 0.97, "defer": 0.03},
                    }
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(e.jev, "_http", transport)
        path = await begin(e, client, use="expedite")
    detail = (await client.get(path)).json()
    assert detail["state"] == "review" and detail["pending_count"] == 50
    assert detail["mode"] == "mixed" and not detail["can_label"] and not detail["pending"]
    detail = (await client.post(path + "/mode", json=dict(mode="manual"))).json()
    assert e.store.scalar("SELECT COUNT(*) FROM model_calls WHERE task='decision:calibration'") == 50
    assert not e.store.jev_stats("") and not detail["can_activate"]
    assert (await client.post(path + "/activate")).status_code == 409
    assert (await client.post(path + "/label", json={"key": "forged", "allow": True})).status_code == 409
    seen = 0
    while detail["pending_count"]:
        case = detail["pending"][0]
        assert set(case) == {"key", "title", "detail", "at"} and "private" not in str(case)
        assert detail["wrong"] is detail["actions"] is None and not detail["errors"]
        body = dict(key=case["key"], allow=None if seen < 6 else True)
        detail = (await client.post(path + "/label", json=body)).json()
        seen += 1
    assert detail["state"] == "rejected" and detail["wrong"] == 6 and len(detail["errors"]) == 6
    assert (await client.post(path + "/label", json=body | {"allow": True})).status_code == 409
    assert (await client.post(path + "/activate")).status_code == 409


async def test_cancel_and_stale_confirmation_never_retry_or_release(dashboard, monkeypatch):
    e, client = dashboard
    seed(e, 3, 2)
    started = asyncio.Event()

    async def pause(*a):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(e.jev, "replay", AsyncMock(side_effect=pause))
    ticket = await preview(client)
    assert ticket["note"]
    body = {"token": ticket["token"]}
    r = (await client.post(ROOT + "/start", json=body)).json()
    await asyncio.wait_for(started.wait(), 2)
    assert (await client.post(ROOT + "/start", json=body)).status_code == 409
    path = ROOT + "/" + r["id"]
    cancelled = (await client.post(path + "/cancel")).json()
    assert cancelled["state"] == "cancelled" and cancelled["calls"] == 1 and cancelled["done"] == 0
    assert (await client.post(path + "/activate")).status_code == 409
    new = await preview(client)
    e.settings.update({"jev": {"uses": {"screen": "off"}}})
    assert (await client.post(ROOT + "/start", json={"token": new["token"]})).status_code == 409
    assert e.jev.replay.await_count == 1
    e.store.calibration_start(r | {"id": "orphan", "version": policy.version("screen", MODEL, e.settings)})
    e.store.interrupt_calibrations()
    assert e.calibration.report("orphan")["state"] == "interrupted"


async def test_preview_guardrails_and_no_synthetic_traffic(dashboard, monkeypatch):
    e, client = dashboard
    mock = AsyncMock(side_effect=AssertionError("external request"))
    monkeypatch.setattr(e.jev, "replay", mock)
    for body in (
        {"days": 8},
        {"limit": 1001},
        {"use": "event_source"},
        {"use": "plan_basis"},
        {"state": {"text": "untrusted"}},
        {"use": "sentinel"},
        {"model": "unlisted/model"},
    ):
        assert (
            await client.post(ROOT + "/preview", json={"model": MODEL, "use": "screen", "days": 7} | body)
        ).status_code in (400, 422)
    empty = await preview(client)
    assert not empty["can_start"] and empty["reason"] and not empty["note"]
    seed(e, 3, 1)
    no_key = await preview(client, model="typesafe/jev-latest")
    assert not no_key["can_start"] and no_key["reason"] and not no_key["note"]
    e.settings.update({"team": {"permissions": {"researcher": {"jev": False}}}})
    assert not (await preview(client))["can_start"]
    assert (await client.post(ROOT + "/start", json={"token": "forged", "passed": True})).status_code == 422
    assert (await client.get(ROOT + "/unknown")).status_code == 404
    assert not e.store.calibration_history()
    mock.assert_not_awaited()
    e.jev.skipped("expedite", "stale_news")
    e.jev.record("expedite", "shadow", note="waiting_event")
    # Merely opening the page must not run the expiry sweep on standing orders.
    monkeypatch.setattr(e.store, "_expire_event_watches", lambda: pytest.fail("expiry on a read"))
    assert e.decision_models()["watches"] == 0
    r = await client.get(ROOT)
    assert "demo-test-only" not in r.text
    uses = r.json()["uses"]
    assert {x["use"] for x in uses} == set(USES)
    assert all(x["rule"] and x["reason"] for x in uses)
    assert len(next(x["skips"] for x in uses if x["use"] == "expedite")) == 2
    assert not next(x for x in uses if x["use"] == "plan_basis")["calibrated"]


@pytest.mark.parametrize(
    ("use", "n", "actions", "wrong", "observed", "valid", "state"),
    [
        ("screen", 200, 20, 0, 0, 200, "passed"),
        ("screen", 200, 20, 1, 0, 200, "rejected"),
        ("same_story", 200, 99, 0, 0, 200, "insufficient"),
        ("same_story", 200, 100, 0, 0, 196, "passed"),
        ("same_story", 200, 100, 0, 0, 195, "rejected"),
        ("research", 110, 100, 1, 0, 110, "rejected"),
        ("research", 100, 100, 0, 0, 100, "passed"),
        ("expedite", 50, 50, 5, 0, 50, "passed"),
        ("expedite", 50, 50, 6, 0, 50, "rejected"),
        ("expedite", 300, 0, 0, 300, 0, "insufficient"),
    ],
)
def test_predeclared_acceptance_boundaries(use, n, actions, wrong, observed, valid, state):
    row = dict(
        use=use,
        total=n,
        done=n,
        observations=observed,
        valid=valid,
        protected=150,
        actions=actions,
        wrong=wrong,
        pending_count=0,
    )
    assert policy.grade(row)[0] == state


async def test_fail_closed_when_writes_fail_and_no_automatic_reactivation(dashboard, monkeypatch):
    e, client = dashboard
    seed(e)
    monkeypatch.setattr(e.jev, "replay", judge)
    path = await begin(e, client)
    run = path.split("/")[-1]

    def fail(*args):
        raise OSError("cannot store settings")

    with monkeypatch.context() as patch:
        patch.setattr(e.store, "save_settings", fail)
        with pytest.raises(OSError):
            e.calibration.set_active(run, True)
    assert not e.store.calibration_releases() and e.jev.chosen("screen") == "shadow"
    assert not e.store.scalar("SELECT count(*) FROM calibration_changes")
    for change, restore in (
        ({"model": "d1.2-ultra"}, {"model": "d1.2"}),
        ({"enabled": False}, {"enabled": True}),
        ({"uses": {"screen": "off"}}, {"uses": {"screen": "shadow"}}),
    ):
        assert (await client.post(path + "/activate")).is_success
        assert e.jev.mode("screen") == "on"
        for update in (change, restore):
            assert (await client.put("/api/settings", json={"jev": update})).is_success
            assert e.jev.mode("screen") != "on" and not e.store.calibration_releases()
        assert (await client.get(path)).json()["can_activate"]


def review_batch(e, *, use="expedite", n=50, answered=0, denied=0, run_id="first"):
    version = policy.version(use, MODEL, e.settings)
    carried = e.store.calibration_pool(MODEL, use, version)
    e.store.calibration_start(
        dict(
            id=run_id,
            model=MODEL,
            use=use,
            version=version,
            days=30,
            total=n,
            observations=0,
            started_at=iso(utcnow()),
        ),
        carried,
    )
    for i in range(n):
        e.store.calibration_result(
            run_id,
            dict(
                key=f"{run_id}-{i:03}",
                at=iso(utcnow()),
                title=f"report {run_id}-{i}",
                detail=f"evidence {i}",
                observed=False,
                actual=True,
                expected=(i >= denied) if i < answered else None,
                needs_label=True,
            ),
            i + 1,
            10 * i,
        )
    e.store.calibration_state(run_id, "review")
    return ROOT + "/" + run_id


def panel(e, monkeypatch, verdict=lambda i, slot: True):
    calls = []

    async def quote(use, cases):
        assert all(set(c) == {"title", "detail"} for c in cases)
        return dict(
            models=["first-model", "second-model"],
            routes=[["a"], ["b"]],
            metered=False,
            stamp="stable",
            calls=len(cases) * 2,
            tokens=42,
            usd=0.2,
            max_output_tokens=1024,
        )

    async def ask(model, use, title, detail, *, stamp):
        assert stamp == "stable"
        i = int(detail.split()[-1])
        calls.append((model, i))
        allow = verdict(i, int(model == "second-model"))
        return dict(model=model, allow=allow, reason="hidden", error="", tokens=5)

    monkeypatch.setattr(e.calibration.judges, "preview", quote)
    monkeypatch.setattr(e.calibration.judges, "ask", ask)
    return calls


async def run_review(e, client, path, expected):
    preview = (await client.post(path + "/review/preview")).json()
    assert preview["can_start"] and preview["calls"] == expected
    assert "stamp" not in preview and "evidence" not in str(preview)
    token = {"token": preview["token"]}
    started = await client.post(path + "/review/start", json=token)
    assert started.json()["ai"]["state"] == "running" and not started.json()["can_label"]
    await e.calibration._task
    assert (await client.post(path + "/review/start", json=token)).status_code == 409
    return (await client.get(path)).json()


async def test_legacy_13_answers_stay_immutable_and_early_stop_needs_explicit_diagnosis(
    dashboard, monkeypatch
):
    e, client = dashboard
    path = review_batch(e, use="same_story", n=68, answered=13, denied=2)
    calls = panel(e, monkeypatch)
    row = (await client.get(path)).json()
    assert row["mode"] == "mixed" and row["state"] == "rejected" and row["human"] == 13
    assert row["early_stop"] and row["remaining"] == 55 and row["pending"] == []
    assert row["wrong"] == 2 and len(row["errors"]) == 2
    assert (await client.post(path + "/review/preview")).status_code == 409
    assert not calls
    assert (await client.post(path + "/mode", json=dict(mode="mixed", diagnose=True))).json()["diagnose"]
    row = await run_review(e, client, path, 110)
    assert len(calls) == 110 and all(i >= 13 for model, i in calls)
    assert row["human"] == 13 and row["human_pending"] == 10 and not row["can_activate"]
    assert (await client.post(path + "/mode", json=dict(mode="manual"))).json()["human_pending"] == 55
    assert (await client.post(path + "/label", json=dict(key="first-000", allow=True))).status_code == 409
    assert [r["expected"] for r in e.store.review_cases("first")][:13] == [0] * 2 + [1] * 11
    assert (await client.post(path + "/activate")).status_code == 409


async def test_auto_grades_disputes_as_denials_and_mixed_still_requires_an_audit(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e)
    calls = panel(
        e, monkeypatch, lambda i, slot: None if i == 0 else False if i == 1 or (i == 2 and slot) else True
    )
    stale = (await client.post(path + "/review/preview")).json()
    assert not calls
    assert (await client.post(path + "/mode", json={"mode": "auto"})).status_code == 200
    assert (await client.post(path + "/review/start", json={"token": stale["token"]})).status_code == 409
    row = await run_review(e, client, path, 100)
    assert row["state"] == "passed" and row["wrong"] == 3 and len(calls) == 100
    assert row["can_activate"] and not row["pending"] and not row["errors"]
    assert row["human"] == row["human_pending"] == row["ai"]["audit"] == 0
    assert row["ai"]["reviewed"] == 50 and not row["active"]
    assert (await client.post(path + "/review/preview")).status_code == 409
    row = (await client.post(path + "/mode", json={"mode": "mixed"})).json()
    assert row["human_pending"] == 13 and row["ai"]["audit"] == 10
    assert row["pending"] == (await client.get(path)).json()["pending"]
    assert not row["can_activate"] and row["actions"] is None
    assert {r["key"] for r in row["pending"]} >= {"first-000", "first-001", "first-002"}
    assert "hidden" not in str(row)
    for r in row["pending"]:
        assert set(r) == {"title", "detail", "key", "at"}
        row = (
            await client.post(path + "/label", json=dict(key=r["key"], allow=r["key"] != "first-001"))
        ).json()
    assert row["human"] == 13 and row["wrong"] == 1 and row["can_activate"]
    assert len(calls) == 100 and not row["active"]
    assert (await client.post(path + "/activate")).json()["active"]
    assert (await client.post(path + "/mode", json={"mode": "auto"})).status_code == 409
    assert not (await client.post(path + "/rollback")).json()["active"]


async def test_auto_release_requires_confirmation_and_survives_reload_without_human_labels(
    dashboard, monkeypatch
):
    e, client = dashboard
    path = review_batch(e, use="research", n=100)
    calls = panel(e, monkeypatch)
    await client.post(path + "/mode", json={"mode": "auto"})
    assert (await client.post(path + "/activate")).status_code == 409
    assert not (await client.post(path + "/review/preview")).json()["note"]
    row = await run_review(e, client, path, 200)
    assert row["state"] == "passed" and row["can_activate"] and not row["active"]
    assert not row["can_label"] and row["ai"]["reviewed"] == 100 and row["human"] == 0
    assert all(c["expected"] is None for c in e.store.review_cases("first"))
    assert not e.store.calibration_releases() and e.jev.mode("research") == "shadow"
    assert (await client.post(path + "/activate")).json()["active"]
    assert Jev(None, Settings(e.store), e.store).mode("research") == "on"
    assert not e.jev.calibrated("same_story")
    assert (await client.post(path + "/mode", json={"mode": "mixed"})).status_code == 409
    assert not (await client.post(path + "/rollback")).json()["active"]
    assert e.jev.mode("research") == "shadow" and len(calls) == 200


@pytest.mark.parametrize(
    ("use", "n", "denied", "state"),
    [
        ("research", 99, 0, "insufficient"),
        ("same_story", 100, 1, "rejected"),
        ("expedite", 50, 6, "rejected"),
    ],
)
async def test_auto_review_cannot_bypass_sample_and_error_limits(
    dashboard, monkeypatch, use, n, denied, state
):
    e, client = dashboard
    path = review_batch(e, use=use, n=n)
    panel(e, monkeypatch, lambda i, slot: not slot or i >= denied)
    await client.post(path + "/mode", json={"mode": "auto"})
    row = await run_review(e, client, path, n * 2)
    assert row["state"] == state and row["wrong"] == denied and not row["can_activate"]
    if use == "same_story" and denied:
        assert not row["can_extend"]
    assert (await client.post(path + "/activate")).status_code == 409


async def test_auto_requires_both_responses_and_reuses_successful_votes_on_retry(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e)
    calls = panel(e, monkeypatch)
    ask = e.calibration.judges.ask

    async def miss_one(*args, **kwargs):
        vote = await ask(*args, **kwargs)
        if len(calls) == 1:
            vote.update(allow=None, error="timeout")
        return vote

    monkeypatch.setattr(e.calibration.judges, "ask", miss_one)
    await client.post(path + "/mode", json={"mode": "auto"})
    row = await run_review(e, client, path, 100)
    assert row["pending_count"] == 1 and not row["human_pending"] and not row["can_activate"]
    assert row["ai"]["errors"] == 1 and row["ai"]["disputed"] == 0
    assert (await client.post(path + "/activate")).status_code == 409
    row = await run_review(e, client, path, 1)
    assert row["can_activate"] and not row["pending_count"] and len(calls) == 101


async def test_old_auto_diagnostics_require_current_evidence_and_explicit_activation(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e, answered=1, denied=1)
    calls = panel(e, monkeypatch)
    await client.post(path + "/mode", json={"mode": "auto"})
    await run_review(e, client, path, 98)
    # This is how the previous dashboard stored a completed automatic review.
    e.store.calibration_state("first", "diagnostic")
    row = (await client.get(path)).json()
    assert row["can_activate"] and row["human"] == row["wrong"] == 1
    assert e.store.calibration_report("first")["state"] == "diagnostic"
    assert not e.store.calibration_releases()
    assert (await client.post(path + "/activate")).json()["active"]
    assert e.store.calibration_report("first")["state"] == "passed"
    assert Jev(None, Settings(e.store), e.store).mode("expedite") == "on" and len(calls) == 98
    assert not (await client.post(path + "/rollback")).json()["active"]
    e.store.calibration_state("first", "diagnostic")
    e.settings.update({"analysis": {"deep_threshold": 65}})
    assert (await client.post(path + "/activate")).status_code == 409
    e.settings.update({"analysis": {"deep_threshold": 60}})
    # Two votes from one model cannot release a case, even when both say yes.
    e.store.execute("UPDATE calibration_votes SET model='first-model' WHERE key='first-001' AND slot=1")
    assert (await client.post(path + "/activate")).status_code == 409
    assert not e.store.calibration_releases()


async def test_audit_disagreement_requires_all_remaining_human_answers(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e)
    panel(e, monkeypatch)
    row = await run_review(e, client, path, 100)
    assert row["human_pending"] == 10
    key = row["pending"][0]["key"]
    row = (await client.post(path + "/label", json=dict(key=key, allow=None))).json()
    assert row["ai"]["expanded"] and row["human_pending"] == 49
    assert not row["can_activate"] and row["state"] == "review"
    assert (await client.post(path + "/label", json=dict(key=key, allow=True))).status_code == 409


async def test_cancel_and_resume_reuses_exact_votes_and_does_not_review_older_batch(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e)
    calls = panel(e, monkeypatch)
    real = e.calibration.judges.ask
    waiting = asyncio.Event()

    async def delayed(*args, **kwargs):
        if calls:
            waiting.set()
            await asyncio.Event().wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(e.calibration.judges, "ask", delayed)
    p = (await client.post(path + "/review/preview")).json()
    await client.post(path + "/review/start", json={"token": p["token"]})
    await asyncio.wait_for(waiting.wait(), 2)
    assert (await client.post(path + "/mode", json={"mode": "manual"})).status_code == 409
    row = (await client.post(path + "/cancel")).json()
    assert row["ai"]["state"] == "cancelled" and row["state"] == "review"
    monkeypatch.setattr(e.calibration.judges, "ask", real)
    row = await run_review(e, client, path, 99)
    assert row["ai"]["calls"] == 101 and len(calls) == 100 and len(set(calls)) == 100
    newer = review_batch(e, n=1, run_id="later")
    assert (
        await client.post(path + "/label", json=dict(key=row["pending"][0]["key"], allow=True))
    ).status_code == 409
    row = await run_review(e, client, newer, 2)
    assert row["inherited"] == 50 and row["ai"]["agreed"] == 51 and len(calls) == 102


async def test_review_stale_permissions_and_manual_mode_never_call_models(dashboard, monkeypatch):
    e, client = dashboard
    path = review_batch(e)
    calls = panel(e, monkeypatch)
    await client.post(path + "/mode", json={"mode": "manual"})
    assert (await client.post(path + "/review/preview")).status_code == 409
    await client.post(path + "/mode", json={"mode": "mixed"})
    p = (await client.post(path + "/review/preview")).json()
    e.settings.update({"team": {"permissions": {"researcher": {"jev": False}}}})
    assert (await client.post(path + "/review/start", json={"token": p["token"]})).status_code == 409
    assert (await client.post(path + "/review/preview")).status_code == 409
    assert not calls


async def test_pre_pooling_independent_pass_cannot_hide_older_errors_and_can_merge_without_calls(dashboard):
    e, client = dashboard
    review_batch(e, use="research", n=1, answered=1, denied=1)
    # Pre-pooling history stored independent batches. Reproduce it without changing the first.
    e.store.calibration_state("first", "interrupted")
    path = review_batch(e, use="research", run_id="latest", n=100, answered=100)
    e.store.calibration_state("latest", "passed")
    e.store.calibration_state("first", "rejected")
    assert not (await client.get(path)).json()["can_activate"]
    assert (await client.post(path + "/activate")).status_code == 409
    row = await preview(client, use="research")
    assert row["can_start"] and row["calls"] == 0 and row["inherited_labels"] == 101
    started = await client.post(ROOT + "/start", json={"token": row["token"]})
    await e.calibration._task
    merged = (await client.get(ROOT + "/" + started.json()["id"])).json()
    assert merged["early_stop"] and merged["wrong"] == 1 and not merged["can_activate"]
