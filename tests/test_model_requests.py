"""Exercise the model-facing boundary with a local stand-in for each SDK turn."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import analysis

from advisor import codexrun, consult, llm, model_options, settings
from advisor.opencodex import catalogue
from advisor.schemas import DraftIssue, DraftReview

ASTRA = "combo/gpt-6.3-astra"
SOL = "combo/gpt-6.2-sol"
FABLE = "combo/claude-fable-5-2"


def test_priority_routes_keep_their_tier_but_match_the_underlying_family():
    sol, astra = SOL.removeprefix("combo/"), ASTRA.removeprefix("combo/")
    fast = [sol + "--fast", astra + "--fast"]
    for routes in (fast, fast[::-1]):
        chosen = llm.allocate(routes)
        assert chosen["analysis"] == chosen["research"] == fast[1]
        assert llm.strongest(routes) == [fast[1]]
    assert llm.allocate([*fast, sol])["analysis"] == sol
    assert llm.allocate(["p99/gpt-6.2-astra", astra])["analysis"] == astra
    assert not llm.strongest([SOL, ASTRA, FABLE])
    assert model_options.verbosity("brief", fast[0], "codex") == "low"
    assert model_options.verbosity("brief", fast[0], "claude") == ""


async def test_automatic_triage_ignores_even_a_chain_with_a_subscription_head(tmp_path):
    served = [
        {"id": name, "owned_by": "openai"}
        for name in (
            "gpt-6.3-astra",
            "combo/read",
            "combo/read--fast",
            "combo/gpt-9-sol",
            "combo/gpt-9-sol--fast",
            "openai-apikey/gpt-8-sol",
        )
    ]
    paid = {"provider": "openai-apikey", "model": "gpt-8-sol"}
    arranged = {
        "providerBilling": {"openai": "subscription", "openai-apikey": "consent"},
        "combos": [
            {
                "id": "read",
                "strategy": "failover",
                "targets": [{"provider": "openai", "model": "gpt-6.2-sol"}, paid],
            },
            {"id": "gpt-9-sol", "strategy": "failover", "targets": [paid]},
        ],
    }
    rows = catalogue(served, arranged)
    assert llm.on_offer(rows)[0] == ["gpt-6.3-astra"]
    proxy = SimpleNamespace(models=AsyncMock(return_value=rows))
    backend = llm.OpencodexBackend(proxy, {}, tmp_path)
    assert await backend.assign("triage") == ("gpt-6.3-astra", llm.TASKS["triage"].effort)
    backend = llm.OpencodexBackend(proxy, {"triage": {"model": "combo/read"}}, tmp_path)
    assert (await backend.assign("triage"))[0] == "combo/read"


async def test_effort_follows_the_first_model_in_a_named_chain(tmp_path):
    alias = "combo/reader"
    proxy = SimpleNamespace(
        models=AsyncMock(return_value=[{"id": alias, "strategy": "failover", "route": [{"id": SOL}]}])
    )
    choices = {"brief": {"model": alias + "--fast", "effort": "none"}}
    backend = llm.OpencodexBackend(proxy, choices, tmp_path)
    assert await backend.resolve("brief") == (alias + "--fast", "low", "effort")
    proxy.models.return_value = [{"id": "other"}]
    assert await backend.resolve("triage") == ("other", "medium", "no_match")
    assert llm.choice_problem("gpt-6-luna", "none", "claude")
    assert llm.choice_problem("claude-opus-4-6", "xhigh")
    assert not llm.choice_problem("gpt-6-luna", "none")


@pytest.mark.parametrize(
    ("task", "choice", "plan_effort"),
    [
        ("analysis", {}, "medium"),
        ("review", {"model": ASTRA}, "medium"),
        ("analysis", {"model": ASTRA, "effort": "high"}, "high"),
        ("review", {"effort": "xhigh"}, "xhigh"),
    ],
)
async def test_only_the_astra_plan_uses_a_lighter_default(tmp_path, monkeypatch, task, choice, plan_effort):
    runner = llm.LLM(settings.DEFAULTS["llm"], tmp_path)
    calls = []
    runner.ledger = calls.append
    proxy = SimpleNamespace(
        models=AsyncMock(
            return_value=[{"id": name} for name in ("gpt-6.3-astra", SOL, ASTRA, "anthropic/claude-opus-5-5")]
        ),
        ensure=AsyncMock(return_value="http://127.0.0.1:8009"),
    )
    runner._backends = [llm.OpencodexBackend(proxy, {task: choice}, tmp_path / "profile")]
    draft = analysis().model_dump()
    efforts = {}

    async def reply(**kw):
        fields = kw["schema"]["properties"]
        stage = "plan" if "exits" in fields else "judgment" if "stance" in fields else "horizon"
        efforts[stage] = kw["effort"]
        value = draft["plan"] if stage == "plan" else {k: draft[k] for k in fields}
        return codexrun.Ran(json.dumps(value), [], {"input_tokens": 8, "output_tokens": 2}, "completed")

    monkeypatch.setattr(codexrun, "available", lambda: True)
    monkeypatch.setattr(codexrun, "turn", reply)
    try:
        await runner.answer(llm.Analysis, user="material", task=task, research=False)
    finally:
        await runner.close()
    effort = choice.get("effort", "high")
    assert efforts == {"judgment": effort, "plan": plan_effort, "horizon": effort}
    assert len(calls) == 3 and all(
        row["model"] == choice.get("model", "gpt-6.3-astra") and row["task"] == task for row in calls
    )
    assert sorted(row["effort"] for row in calls) == sorted(efforts.values())


@pytest.mark.parametrize(
    ("status", "answer", "written", "state", "recorded"),
    [
        ("completed", '{"findings":[],"unverified":["filing"]}', "", "complete", "ok"),
        ("completed", '{"findings":[]}', "", "failed", "failed"),
        ("timeout", "", "partial notes", "interrupted", "timeout"),
    ],
)
async def test_research_isolated_and_only_a_valid_searched_memo_can_be_reused(
    tmp_path, monkeypatch, status, answer, written, state, recorded
):
    runner = llm.LLM(settings.DEFAULTS["llm"], tmp_path)
    rows = []
    runner.ledger = rows.append
    proxy = SimpleNamespace(
        models=AsyncMock(return_value=[]), ensure=AsyncMock(return_value="http://127.0.0.1:8009")
    )
    runner._backends = [
        llm.OpencodexBackend(
            proxy,
            {"analysis": {"model": ASTRA}, "research": {"model": SOL}},
            tmp_path / "profile",
            {"enabled": True, "models": [ASTRA + "--fast", FABLE], "effort": "xhigh"},
        )
    ]
    turns = AsyncMock(
        side_effect=[
            codexrun.Ran(
                answer,
                [{"who": "", "what": "query", "found": ""}],
                {"input_tokens": 7, "output_tokens": 2},
                status,
                written=written,
            ),
            codexrun.Ran('{"issues":[]}', [], {"input_tokens": 12, "output_tokens": 3}, "completed"),
        ]
    )
    monkeypatch.setattr(codexrun, "available", lambda: True)
    monkeypatch.setattr(codexrun, "turn", turns)
    reply, _ = await runner._complete(
        "only judge", "write the draft", {}, "analysis", True, research_material="raw news"
    )
    research, judgment = [call.kwargs for call in turns.await_args_list]
    assert research["system"] == runner.told("research") and research["research"]
    assert "raw news" in research["prompt"] and "write the draft" not in research["prompt"]
    assert not research["advisors"] and set(judgment["advisors"].values()) == {FABLE}
    assert not judgment["research"] and judgment["verbosity"] == "medium"
    assert reply.research_state == state and bool(reply.memo_at) == (state == "complete")
    assert reply.memo and reply.memo in judgment["prompt"] and written in reply.memo
    assert reply.tokens == 24 and [row["tokens"] for row in rows] == [9, 15]
    assert rows[0]["state"] == recorded and rows[1]["state"] == "ok"
    assert rows[0]["prompt_hash"] != rows[1]["prompt_hash"] and "raw news" not in json.dumps(rows)


def test_advisor_receipt_survives_an_incomplete_answer():
    query = consult._request(ASTRA, "evidence first", "question", "high")
    assert [message["role"] for message in query["input"]] == ["developer", "user"]
    assert query["text"]["verbosity"] == "low"
    assert "text" not in consult._request(FABLE, "evidence first", "question", "high")
    answer, usage = consult._answer(
        {
            "status": "incomplete",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "partial"}]}],
            "usage": {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 40}, "output_tokens": 2},
        }
    )
    assert not answer and usage["input_tokens"] == 80 and usage["cache_read_tokens"] == 40


def test_draft_issues_keep_distinct_steps_and_boundary_events():
    review = DraftReview(
        issues=[
            DraftIssue(part="plan", problem="buy: missing limit."),
            DraftIssue(part="plan", problem="sale: missing limit"),
            *(
                DraftIssue(part="plan", problem="missing source", boundary_event=event)
                for event in ("one", "two", "two")
            ),
        ]
    )
    counts = {}
    assert llm._review_issues(review, ["buy：missing limit"], counts=counts) == [
        ("plan", "buy：missing limit"),
        ("plan", "sale: missing limit"),
        ("plan", "missing source"),
        ("plan", "missing source"),
    ]
    assert counts == {"rule": 1, "review_plan": 1, "boundary": 2}


def test_cli_receipts_count_cache_once_and_keep_mixed_models_separate():
    rows = []
    token = llm._ledger.set(rows.append)
    try:
        with llm._model_call(llm.Job("analysis", ASTRA, "high", False), "codex"):
            usage = {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 10}
            llm._codex_searches(json.dumps({"type": "turn.completed", "usage": usage}))
        with llm._model_call(llm.Job("analysis", FABLE, "high", False), "claude"):
            run = {
                "type": "result",
                "result": "ok",
                "modelUsage": {
                    "claude-fable-5-2": {"inputTokens": 100, "outputTokens": 9},
                    "claude-opus-5-5": {"inputTokens": 30, "outputTokens": 5, "cacheReadInputTokens": 12},
                },
            }
            llm._claude_reply(json.dumps(run), "", 0, FABLE)
    finally:
        llm._ledger.reset(token)
    codex, claude = rows
    assert (codex["tokens"], codex["input_tokens"], codex["cache_read_tokens"]) == (110, 20, 80)
    assert claude["tokens"] == 156
    assert {part["model"]: part["input_tokens"] for part in claude["model_requests"]} == {
        "claude-fable-5-2": 100,
        "claude-opus-5-5": 30,
    }
