"""Timing receipts follow physical calls and parallel branches without storing their inputs."""

import asyncio
import json
from contextvars import Context
from unittest.mock import AsyncMock

import pytest
from conftest import analysis

from advisor import llm as models
from advisor.llm import LLM, Job, LLMTimeout, OpencodexBackend, Reply
from advisor.pagereader import PageReader
from advisor.schemas import Analysis
from advisor.settings import DEFAULTS
from advisor.timing import Attempt, current_stage_id, stage, using_attempt


@pytest.mark.parametrize("research_exit", [0, None])
async def test_split_research_receipts_and_timeout_do_not_distort_the_judgment(
    tmp_path, monkeypatch, research_exit
):
    proxy = AsyncMock()
    proxy.ensure.return_value = "http://127.0.0.1:8009"
    backend = OpencodexBackend(proxy, {}, tmp_path, counsel={"enabled": False}, harness="claude")
    monkeypatch.setattr(models.shutil, "which", lambda _: "claude")
    backend.assign = AsyncMock(return_value=("researcher", "medium"))
    stream = json.dumps(
        {
            "type": "result",
            "result": json.dumps({"findings": [], "unverified": ["PRIVATE RESPONSE"]}),
            "modelUsage": {
                "assigned": {
                    "inputTokens": 5,
                    "cacheReadInputTokens": 20,
                    "cacheCreationInputTokens": 3,
                    "outputTokens": 6,
                }
            },
        }
    )
    monkeypatch.setattr(
        models,
        "_run",
        AsyncMock(
            side_effect=[
                (research_exit, "" if research_exit is None else stream, ""),
                (0, stream, ""),
                (None, "", ""),
            ]
        ),
    )

    trace = Attempt()
    with using_attempt(trace):
        await backend.complete("PRIVATE PROMPT", "PRIVATE NEWS", {}, Job("analysis", "judge", "high", True))
        with pytest.raises(LLMTimeout):
            await backend.complete(
                "PRIVATE PROMPT", "PRIVATE NEWS", {}, Job("analysis", "judge", "high", False)
            )
    research, first, _, second, _, third = trace.stages
    assert research["name"] == "research" and first["parent_id"] == research["id"]
    assert first["state"] == research["state"] == ("timeout" if research_exit is None else "succeeded")
    assert first["tokens"] == (None if research_exit is None else 34)
    assert research["start_seconds"] + research["seconds"] <= second["start_seconds"] + 0.000002
    assert (second["model"], second["effort"], second["cache_write_tokens"], second["cache_read_tokens"]) == (
        "judge",
        "high",
        3,
        20,
    )
    assert second["tokens"] == 34 and third["tokens"] is None and third["state"] == "timeout"
    assert "PRIVATE" not in json.dumps(trace.stages)


async def test_parallel_branches_and_validation_retries_have_their_own_intervals(tmp_path):
    runner = LLM(DEFAULTS["llm"], tmp_path)
    started_plan, started_horizon = asyncio.Event(), asyncio.Event()
    output = analysis().model_dump()

    async def complete(system, user, schema, job):
        keys = schema["properties"]
        if "exits" in keys:
            if not started_plan.is_set():
                started_plan.set()
                await started_horizon.wait()
                return Reply("{}", tokens=10)
            result = output["plan"]
        else:
            if "long_term" in keys:
                started_horizon.set()
                await started_plan.wait()
            result = {key: output[key] for key in keys}
        return Reply(json.dumps(result), tokens=10)

    backend = AsyncMock()
    backend.name, backend.can_research = "fixture", False
    backend.assign.return_value = "writer", "high"
    backend.complete.side_effect = complete
    runner._backends = [backend]
    trace = Attempt()
    try:
        with using_attempt(trace):
            async with asyncio.timeout(5):
                answer, receipt = await runner.answer(Analysis, task="analysis", user="PRIVATE")
        assert answer.model_dump() == output and receipt.tokens == 40
        spans = trace.stages
        [parallel] = [s for s in spans if s["name"] == "parallel_writing"]
        plan, horizon = [s for s in spans if s["parent_id"] == parallel["id"]]
        assert {plan["name"], horizon["name"]} == {"plan", "horizon"}
        assert max(s["start_seconds"] for s in (plan, horizon)) <= min(
            s["start_seconds"] + s["seconds"] for s in (plan, horizon)
        )
        assert any(s["name"] == "validation" and s["state"] == "failed" and s["attempt"] == 1 for s in spans)
        assert [s["attempt"] for s in spans if s["name"] == "rewrite"] == [2]
        assert sum(s["tokens"] for s in spans if s["name"] == "model_call") == 40
    finally:
        await runner.close()


async def test_webpage_subrequest_remembers_research_across_the_http_boundary():
    trace = Attempt()
    reader = PageReader(None, "http://127.0.0.1:8600/mcp/pages", lambda: "test")
    reader.read = AsyncMock(return_value=("PRIVATE PAGE", 30))
    try:
        with using_attempt(trace), stage("research"):
            parent = current_stage_id()
            async with reader.session() as door:
                # The HTTP request has a fresh context. Only its authorized door joins it to this run.
                answer, failed = await asyncio.create_task(
                    reader._asked(door, "https://example.org/private", "PRIVATE QUESTION"), context=Context()
                )
        assert not failed and answer == "PRIVATE PAGE"
        [_, page] = trace.stages
        assert page["name"] == "webpage" and page["parent_id"] == parent
        assert "private" not in json.dumps(trace.stages).lower()
    finally:
        await reader.close()


def test_local_deadline_keeps_received_usage_without_accepting_the_answer():
    stream = json.dumps(
        {
            "type": "result",
            "result": "PRIVATE RESPONSE",
            "modelUsage": {"judge": {"inputTokens": 31, "outputTokens": 8}},
        }
    )
    attempt = Attempt()
    with (
        using_attempt(attempt),
        pytest.raises(LLMTimeout),
        models._model_call(Job("review", "judge", "high", False), "opencodex"),
    ):
        models._claude_reply(stream, "", None, "judge")
    call = attempt.stages[-1]
    assert (call["state"], call["input_tokens"], call["output_tokens"], call["tokens"]) == (
        "timeout",
        31,
        8,
        39,
    )
    assert "PRIVATE" not in json.dumps(call)
