"""System One decisions run only on a validated, confident answer from the configured service."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from advisor import jev
from advisor.jev import Jev


def settings(enabled=True, key="fake-key"):
    return {"jev": {"enabled": enabled, "api_key": key}}


def choice(**changes):
    return {
        "type": "choice",
        "choice": "skip",
        "probabilities": {"skip": 0.98, "review": 0.02},
        "confidence": 0.92,
    } | changes


async def decide(judge, headline="a headline"):
    return await judge.choose(
        task="triage",
        state={"headline": headline},
        question="Which action applies?",
        choices={"skip": "Irrelevant", "review": "Needs review"},
    )


async def test_native_jev_sends_a_named_choice_without_other_client_credentials():
    def serve(request):
        assert request.method == "POST" and str(request.url) == "https://api.typesafe.ai/v1/systemone"
        assert request.headers["Authorization"] == "Bearer fake-key"
        assert "Cookie" not in request.headers and "X-Other-Key" not in request.headers
        assert json.loads(request.content) == {
            "model": "jev-latest",
            "state": {"headline": "a headline"},
            "questions": {
                "triage": {
                    "type": "choice",
                    "instructions": "Which action applies?",
                    "criteria": {"skip": "Irrelevant", "review": "Needs review"},
                }
            },
        }
        return httpx.Response(200, json={"answers": {"triage": choice()}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(serve),
        headers={"X-Other-Key": "another-key"},
        auth=("unrelated", "credentials"),
        cookies={"private": "session"},
    ) as client:
        assert await decide(Jev(client, settings())) == "skip"


@pytest.mark.parametrize(
    "answer",
    [
        choice(choice="unlisted"),
        choice(type="noul"),
        choice(confidence=True),
        choice(confidence=0.79),
        choice(probabilities={"skip": 0.87, "review": 0.13}),
        choice(probabilities={"skip": 0.98}),
        choice(probabilities={"skip": 0.98, "review": 0.9}),
        choice(probabilities={"skip": False, "review": True}),
        choice(probabilities={"skip": 0.02, "review": 0.98}),
        {"type": "choice", "choice": "skip"},
    ],
)
async def test_native_jev_defers_on_unusable_decisions(answer):
    def serve(request):
        return httpx.Response(200, json={"answers": {"triage": answer}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        assert await decide(Jev(client, settings())) is None


async def test_disabled_jev_may_test_its_key_but_sends_no_business_data():
    calls = []

    def serve(request):
        data = json.loads(request.content)
        calls.append(data)
        task = next(iter(data["questions"]))
        assert task == "probe" and "headline" not in data["state"]
        return httpx.Response(
            200,
            json={
                "answers": {
                    "probe": choice(choice="returns", probabilities={"returns": 0.97, "tracking": 0.03})
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, settings(enabled=False))
        assert not judge.enabled and await decide(judge) is None
        assert await judge.probe()
        assert not await Jev(client, settings(key="")).probe()
        assert len(calls) == 1


@pytest.mark.parametrize("failure", ["redirect", "http", "timeout", "oversize", "duplicate", "empty"])
async def test_failed_or_ambiguous_exchanges_never_retry_or_follow_redirects(failure):
    calls = []

    def serve(request):
        calls.append(request.url)
        if failure == "redirect":
            return httpx.Response(307, headers={"location": "https://elsewhere.example/path"})
        if failure == "timeout":
            raise httpx.ReadTimeout("deadline")
        if failure == "http":
            return httpx.Response(401)
        if failure == "oversize":
            return httpx.Response(
                200, content=b" " * jev.MAX_BYTES + json.dumps({"answers": {"triage": choice()}}).encode()
            )
        if failure == "duplicate":
            return httpx.Response(
                200, content=b'{"answers":{},"answers":{"triage":' + json.dumps(choice()).encode() + b"}}"
            )
        return httpx.Response(200, content=b"")

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), follow_redirects=True) as client:
        assert await decide(Jev(client, settings())) is None
        assert calls == [httpx.URL(jev.ENDPOINT)]


async def test_only_bounded_material_is_sent_and_a_live_change_can_withdraw_pending_decisions():
    cfg = settings()
    dispatched, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    async def serve(request):
        nonlocal calls
        calls += 1
        if calls == jev.PARALLEL:
            dispatched.set()
        await finish.wait()
        return httpx.Response(200, json={"answers": {"triage": choice()}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, cfg)
        assert await decide(judge, "字" * jev.MAX_REQUEST_BYTES) is None
        jobs = [asyncio.create_task(decide(judge)) for _ in range(jev.PARALLEL + 1)]
        await dispatched.wait()
        cfg["jev"]["enabled"] = False
        finish.set()
        assert await asyncio.gather(*jobs) == [None] * len(jobs)
        assert calls == jev.PARALLEL


MIXED_QUESTIONS = {
    "choice": jev.choice("Choose an action.", {"skip": "Irrelevant", "review": "Needs review"}),
    "score": jev.score("How important is it?", ["Low", "Medium", "High"]),
    "noul": jev.noul("This is about the company."),
}
MIXED_ANSWERS = {
    "choice": choice(confidence=0.5, probabilities={"skip": 0.6, "review": 0.4}),
    "score": {
        "type": "score",
        "score": 1.25,
        "confidence": 0.72,
        "legend": {"0": "Low", "1": "Medium", "2": "High"},
        "probabilities": {"0": 0, "1": 0.75, "2": 0.25},
    },
    "noul": {"type": "noul", "noul": 0},
}


async def test_ask_sends_mixed_questions_and_keeps_uncertain_but_valid_answers():
    def serve(request):
        assert json.loads(request.content) == {
            "model": "jev-latest",
            "state": "新闻原文",
            "questions": {
                "choice": {
                    "type": "choice",
                    "instructions": "Choose an action.",
                    "criteria": {"skip": "Irrelevant", "review": "Needs review"},
                },
                "score": {
                    "type": "score",
                    "instructions": "How important is it?",
                    "criteria": ["Low", "Medium", "High"],
                },
                "noul": {"type": "noul", "instructions": "This is about the company."},
            },
        }
        return httpx.Response(200, json={"answers": MIXED_ANSWERS})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        asked = await Jev(client, settings()).ask("screen", "新闻原文", MIXED_QUESTIONS)
    assert isinstance(asked, jev.Asked) and isinstance(asked.millis, int) and asked.millis >= 0
    assert asked.answers == {
        "choice": jev.Choice("skip", 0.6, 0.5, {"skip": 0.6, "review": 0.4}),
        "score": jev.Level(1.25, 0.72),
        "noul": 0.0,
    }
    assert isinstance(asked.answers["noul"], float)


@pytest.mark.parametrize(
    ("identifier", "patch"),
    [
        ("choice", {"probabilities": {"skip": 0.2, "review": 0.8}}),
        ("choice", {"choice": "unknown"}),
        ("score", {"score": -0.1}),
        ("score", {"score": 2.01}),
        ("score", {"score": True}),
        ("score", {"confidence": 1.1}),
        ("score", {"legend": ["Low", "Medium", "High"]}),
        ("score", {"legend": {"0": "High", "1": "Medium", "2": "Low"}}),
        ("score", {"probabilities": {"0": 0, "1": 1}}),
        ("score", {"probabilities": {"0": 0, "1": 1, "2": 1}}),
        ("score", {"probabilities": {"0": 0, "1": False, "2": True}}),
        ("noul", {"noul": True}),
        ("noul", {"noul": "0.99"}),
        ("noul", {"noul": -0.001}),
        ("noul", {"noul": 1.001}),
        ("noul", {"type": "choice"}),
    ],
)
async def test_ask_discards_entire_batch_on_one_invalid_answer(identifier, patch):
    def serve(request):
        answers = MIXED_ANSWERS | {identifier: MIXED_ANSWERS[identifier] | patch}
        return httpx.Response(200, json={"answers": answers})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        assert await Jev(client, settings()).ask("screen", {"text": "news"}, MIXED_QUESTIONS) is None


@pytest.mark.parametrize("unexpected", [False, True])
async def test_ask_requires_exact_answer_ids(unexpected):
    def serve(request):
        answers = MIXED_ANSWERS.copy()
        if unexpected:
            answers["extra"] = answers["noul"]
        else:
            del answers["noul"]
        return httpx.Response(200, json={"answers": answers})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        assert await Jev(client, settings()).ask("screen", {"text": "news"}, MIXED_QUESTIONS) is None


async def test_use_modes_allow_shadow_traffic_but_not_disabled_traffic():
    cfg = settings()
    cfg["jev"]["uses"] = {"screen": "shadow", "expedite": "off"}
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json={"answers": MIXED_ANSWERS})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, cfg)
        assert judge.mode("screen") == "shadow" and judge.mode("same_story") == "on"
        assert judge.mode("expedite") == "off" and judge.mode("unknown") == "off"
        assert await judge.ask("screen", {}, MIXED_QUESTIONS) is not None
        assert await judge.ask("same_story", {}, MIXED_QUESTIONS) is not None
        assert await judge.ask("expedite", {}, MIXED_QUESTIONS) is None
        cfg["jev"]["enabled"] = False
        assert all(judge.mode(use) == "off" for use in jev.USES)
        assert await judge.ask("screen", {}, MIXED_QUESTIONS) is None
        cfg["jev"].update(enabled=True, api_key="")
        assert not judge.enabled and judge.mode("screen") == "off"
        assert len(calls) == 2


async def test_use_mode_change_withdraws_reply_even_if_key_is_unchanged():
    cfg = settings()
    cfg["jev"]["uses"] = {"screen": "on"}

    def serve(request):
        cfg["jev"]["uses"]["screen"] = "shadow"
        return httpx.Response(200, json={"answers": MIXED_ANSWERS})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        assert await Jev(client, cfg).ask("screen", "text", MIXED_QUESTIONS) is None


async def test_size_limits_allow_larger_requests_without_raising_response_limit():
    def serve(request):
        assert jev.MAX_BYTES < len(request.content) < jev.MAX_REQUEST_BYTES
        return httpx.Response(200, json={"answers": {"triage": choice()}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, settings())
        assert await decide(judge, "a" * (jev.MAX_BYTES + 1)) == "skip"
        assert await decide(judge, "a" * jev.MAX_REQUEST_BYTES) is None


async def test_record_compacts_answers_and_does_not_raise_when_ledger_fails():
    from unittest.mock import Mock

    asked = jev.Asked(
        {
            " choice ": jev.Choice("skip", 0.92345, 0.87654, {"skip": 0.92345, "review": 0.07655}),
            "score": jev.Level(1.23456, 0.99999),
            "noul": 0.34789,
        },
        450,
    )
    store = Mock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
        judge = Jev(client, settings(), store)
        judge.record("screen", "applied", asked=asked, news_id=12, symbol="XYZ", note="classified")
        store.add_jev_decision.assert_called_once_with(
            "screen",
            "applied",
            news_id=12,
            symbol="XYZ",
            millis=450,
            answers='{" choice ":{"c":"skip","p":0.923,"k":0.877},"score":{"s":1.235,"k":1.0},"noul":0.348}',
            note="classified",
            model="typesafe/jev-latest",
        )
        store.add_jev_decision.side_effect = OSError("ledger is unavailable")
        judge.record("screen", "unavailable")
        Jev(client, settings()).record("screen", "unavailable")


async def test_decision_ledger_counts_four_outcomes_and_excludes_missing_latency(monkeypatch, store):
    from datetime import UTC, datetime

    from advisor import store as store_module

    timestamps = iter(datetime(2026, 12, day, tzinfo=UTC) for day in (1, 2, 2, 3, 3, 4, 4))
    monkeypatch.setattr(store_module, "utcnow", lambda: next(timestamps))
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
        judge = Jev(client, settings(), store)
        judge.record("screen", "passed", asked=jev.Asked({"n": 0.2}, 999))  # before the cutoff
        judge.record("screen", "passed", asked=jev.Asked({"n": 0.2}, 0))
        judge.record("screen", "unavailable")
        judge.record("screen", "shadow", asked=jev.Asked({"n": 0.9}, 100))
        judge.record("screen", "applied", asked=jev.Asked({"n": 0.9}, 300))
        judge.record("screen", "applied", asked=jev.Asked({"n": 0.9}, 700))
        judge.record("sentinel", "unavailable")

    assert store.jev_stats("2026-12-02T00:00:00Z") == [
        {
            "use": "screen",
            "total": 5,
            "applied": 2,
            "shadow": 1,
            "passed": 1,
            "unavailable": 1,
            "median_ms": 200,
            "latest": "2026-12-04T00:00:00Z",
        },
        {
            "use": "sentinel",
            "total": 1,
            "applied": 0,
            "shadow": 0,
            "passed": 0,
            "unavailable": 1,
            "median_ms": None,
            "latest": "2026-12-04T00:00:00Z",
        },
    ]


def test_decision_retention_keeps_only_latest_insertions_across_all_uses(monkeypatch, store):
    from datetime import UTC, datetime

    from advisor import store as store_module

    assert store_module.JEV_DECISIONS_KEEP == 50_000
    monkeypatch.setattr(store_module, "JEV_DECISIONS_KEEP", 3)
    # The first row was inserted when the wall clock was ahead; retention is by id, not by wall time.
    timestamps = iter(datetime(2026, 12, day, tzinfo=UTC) for day in (5, 1, 2, 3))
    monkeypatch.setattr(store_module, "utcnow", lambda: next(timestamps))
    for use in ("screen", "sentinel", "sentinel", "consistency"):
        store.add_jev_decision(use, "passed")
    stats = {row["use"]: row for row in store.jev_stats("2026-12-01T00:00:00Z")}
    assert {use: row["total"] for use, row in stats.items()} == {"sentinel": 2, "consistency": 1}


@pytest.mark.parametrize(
    "provider,key_field,endpoint,model",
    [
        ("openai", "openai_api_key", "https://api.openai.com/v1/decisions", "gpt-6-luna"),
        ("liquid", "liquid_api_key", "https://api.liquid.ai/decisions/v1/systemone", "d1.3-ultra"),
    ],
)
async def test_the_chosen_provider_is_asked_with_its_own_key_and_says_who_answered(
    provider, key_field, endpoint, model
):
    seen = []

    def serve(request):
        seen.append((str(request.url), request.headers["Authorization"], json.loads(request.content)))
        if provider == "openai":
            return httpx.Response(
                200,
                json={
                    "answers": [
                        {
                            "type": "choice",
                            "name": "triage",
                            "choice": "skip",
                            "probabilities": [
                                {"value": "skip", "probability": 0.98},
                                {"value": "review", "probability": 0.02},
                            ],
                            "confidence": 0.92,
                        }
                    ],
                    "usage": {"input_tokens": 77},
                },
            )
        return httpx.Response(200, json={"answers": {"triage": choice()}, "usage": {"input_tokens": 55}})

    chosen = {"jev": {"enabled": True, "api_key": "typesafe-key", "provider": provider, key_field: "own-key"}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, chosen)
        assert judge.model_id == f"{provider}/{model}"
        asked = await judge.ask(
            "screen",
            {"headline": "a headline"},
            {"triage": jev.choice("Which?", {"skip": "a", "review": "b"})},
        )
    assert [(url, key) for url, key, _ in seen] == [(endpoint, "Bearer own-key")]
    assert seen[0][2]["model"] == model
    assert asked.model == f"{provider}/{model}" and asked.tokens in (55, 77)
    assert asked.answers["triage"].choice == "skip"


async def test_a_provider_without_its_key_is_not_asked_and_testing_another_uses_that_ones_key():
    calls = []

    def serve(request):
        calls.append((str(request.url), request.headers["Authorization"]))
        return httpx.Response(
            200,
            json={
                "answers": {
                    "probe": choice(choice="returns", probabilities={"returns": 0.99, "tracking": 0.01})
                }
            },
        )

    section = {"enabled": True, "api_key": "typesafe-key", "provider": "liquid", "liquid_api_key": ""}
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, {"jev": section})
        assert not judge.enabled and judge.mode("screen") == "off"
        assert await decide(judge) is None and not calls
        assert await judge.probe("typesafe")  # a test of another provider, with that provider's key
    assert calls == [("https://api.typesafe.ai/v1/systemone", "Bearer typesafe-key")]


def test_a_use_that_changes_the_work_runs_for_real_only_where_the_model_was_calibrated():
    def judge(provider, model=""):
        keys = {"api_key": "k", "openai_api_key": "k", "liquid_api_key": "k"}
        return Jev(None, {"jev": {"enabled": True, "provider": provider, "model": model, **keys}})

    jev_latest, luna, ultra, small = (
        judge("typesafe"),
        judge("openai"),
        judge("liquid"),
        judge("liquid", "d1.2"),
    )
    assert [jev_latest.mode(use) for use in ("screen", "same_story", "expedite", "research")] == ["on"] * 4
    assert [luna.mode(use) for use in ("screen", "same_story", "expedite", "sentinel")] == ["shadow"] * 3 + [
        "on"
    ]
    assert ultra.mode("screen") == "on" and ultra.mode("same_story") == "shadow"
    assert small.mode("screen") == "shadow"
    assert jev.cutoffs("screen", jev.Asked({}, 1, "liquid/d1.3-ultra")) == {
        "max_importance": 1.5,
        "max_focus": 0.4,
    }
    assert jev.cutoffs("screen", jev.Asked({}, 1)) == {"max_importance": 1.5, "max_focus": 0.2}


async def test_a_key_tried_once_is_used_for_that_question_and_kept_nowhere():
    seen = []

    def serve(request):
        seen.append(request.headers["Authorization"])
        return httpx.Response(
            200,
            json={
                "answers": {
                    "probe": choice(choice="returns", probabilities={"returns": 0.99, "tracking": 0.01})
                }
            },
        )

    section = {"enabled": False, "api_key": "saved-key"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        judge = Jev(client, {"jev": section})
        assert await judge.probe("liquid", "d1.2", "trial-key")
        assert await judge.probe()
    assert seen == ["Bearer trial-key", "Bearer saved-key"] and section == {
        "enabled": False,
        "api_key": "saved-key",
    }
