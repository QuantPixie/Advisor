"""Offline checks for reusing the original web research memo."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from conftest import FakeLLM, analysis, article
from test_core import claude_stream, make_llm

from advisor import llm as llm_module
from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.jev import Asked, Choice
from advisor.llm import OpencodexBackend, ReusedResearch
from advisor.reuse import COVERED_MIN, MEMO_CHARS, REUSE_CHAIN, REUSE_HOURS, reuse_request, reuse_verdict
from advisor.schemas import Analysis, parts
from advisor.util import iso, utcnow

QUOTE = "The Board approved the terms unanimously after a special meeting on Monday."
FINDING = {
    "claim": "董事会一致通过了该安排",
    "source": "SEC",
    "url": "https://example.org/filing",
    "quote": QUOTE,
}
UNKNOWN = "The exact closing date is unknown."
MEMO = "\n\n查证备忘。\n" + json.dumps(
    {"findings": [FINDING], "unverified": [UNKNOWN, "memo-only-hidden-sentence"]}, ensure_ascii=False
)


class Judge:
    def __init__(self, decision: str = "covered", probability: float = 0.95, *, mode: str = "on"):
        self.decision, self.probability, self.setting = decision, probability, mode
        self.requests, self.outcomes = [], []

    def mode(self, use):
        return self.setting if use == "research" else "off"

    async def ask(self, use, state, questions):
        self.requests.append((use, state, questions))
        if self.decision == "exception":
            raise RuntimeError("unavailable")
        if self.decision == "none":
            return None
        answer = Choice(self.decision, self.probability, 0.99, {})
        return Asked({"coverage": answer}, 45)

    def record(self, use, outcome, *, asked=None, symbol=""):
        self.outcomes.append((use, outcome, symbol))


@pytest.fixture
async def engine(tmp_path):
    config = Config(
        host="127.0.0.1",
        port=0,
        data_dir=tmp_path,
        public_url="http://advisor.test",
        password="",
        demo=True,
    )
    engine = Engine(config)
    await engine.llm.close()
    engine.llm = engine.analyst._llm = engine.dossier._llm = FakeLLM()
    engine.store.add_watch("NVDA", "NVIDIA", None)
    try:
        yield engine
    finally:
        await engine.stop()


async def run(engine, trigger="news", news_ids=(), *, web=True):
    return await engine.analyst.analyse(
        engine.store.watch("NVDA"),
        trigger=trigger,
        news_ids=list(news_ids),
        web_research=web,
    )


async def seed(engine, memo=MEMO):
    engine.llm.memo = memo
    engine.llm.reply = analysis(
        research=[FINDING, FINDING | {"claim": "另一家董事会表态", "quote": "never in the original memo"}]
    )
    return await run(engine, "initial")


async def test_the_second_analysis_keeps_the_memo_and_citations_but_skips_the_web(engine, monkeypatch):
    judge = engine.analyst._jev = Judge()
    first = await seed(engine)
    news_id = engine.store.add_news(
        article("new", "Board vote reported again", summary_zh="董事会表决", content="body-only")
    )
    second = await run(engine, news_ids=[news_id])

    assert engine.llm.calls[-2:] == ["analysis+web", "analysis"]
    assert '"web_research":"memo"' in engine.llm.prompts[-1]
    assert engine.llm.prompts[-1].endswith(MEMO)
    assert "the web has not been searched again this time" in engine.llm.prompts[-1]
    assert [finding["quote"] for finding in second["analysis"]["research"]] == [QUOTE, ""]
    log = second["context"]["research"]
    assert (log["reused_from"], log["reused_hours"], log["reuse_chain"]) == (first["id"], 0.0, 1)
    assert log["memo_at"] == first["context"]["research"]["memo_at"]
    assert log["searches"] == []
    assert judge.outcomes == [("research", "applied", "NVDA")]

    _, state, questions = judge.requests[0]
    assert state["trigger_news"][0]["summary"] == "董事会表决"
    assert "body-only" not in json.dumps(state)
    assert state["prior_evidence"]["unverified"][0] == UNKNOWN
    assert state["prior_evidence"]["verified_findings"][0]["claim"] == FINDING["claim"]
    assert set(questions["coverage"]["criteria"]) == {"covered", "needs_research"}

    for row in (first, second):
        assert engine.store.advisory_research_memo(row["id"]) == MEMO
    assert "research_memo" not in engine.store.latest_advisories()["NVDA"]
    assert all("research_memo" not in row for row in engine.store.advisories())
    monkeypatch.setattr("advisor.api.Engine", lambda _: engine)
    transport = httpx.ASGITransport(app=create_app(engine.config))
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        for path in (
            "/api/advisories",
            f"/api/advisories/{second['id']}",
            "/api/stocks/NVDA",
            f"/api/news/{news_id}",
            "/api/overview",
        ):
            response = await client.get(path)
            assert response.status_code == 200, (path, response.text)
            assert "research_memo" not in response.text and "memo-only-hidden-sentence" not in response.text
        response = await client.get(f"/api/advisories/{second['id']}")
        assert response.json()["context"]["research"]["reused_from"] == first["id"]


@pytest.mark.parametrize(
    ("decision", "probability", "mode", "outcome"),
    [
        ("needs_research", 0.98, "on", "passed"),
        ("covered", 0.89, "on", "passed"),
        ("none", 0.95, "on", "unavailable"),
        ("exception", 0.95, "on", "unavailable"),
        ("covered", 0.95, "shadow", "shadow"),
    ],
)
async def test_uncertain_or_shadow_decisions_keep_fresh_research(
    engine, decision, probability, mode, outcome
):
    judge = engine.analyst._jev = Judge(decision, probability, mode=mode)
    await seed(engine)
    second = await run(engine, "anomaly")
    assert judge.outcomes == [("research", outcome, "NVDA")]
    assert len(judge.requests) == 1 and engine.llm.calls[-1] == "analysis+web"
    assert "reused_from" not in second["context"]["research"]


@pytest.mark.parametrize(
    "reason",
    [
        "first",
        "empty",
        "interrupted",
        "old",
        "old_original",
        "wrong_market",
        "manual",
        "initial",
        "discussion",
        "scheduled",
        "plan",
        "analyst_prompt",
        "research_prompt",
        "disabled",
        "web_off",
    ],
)
async def test_ineligible_analyses_do_not_ask_jev(engine, reason):
    judge = engine.analyst._jev = Judge(mode="off" if reason == "disabled" else "on")
    if reason != "first":
        first = await seed(engine, {"empty": "", "interrupted": "partial search output"}.get(reason, MEMO))
        if reason in ("old", "old_original", "wrong_market"):
            context = first["context"]
            old = iso(utcnow() - timedelta(hours=REUSE_HOURS, seconds=10))
            if reason in ("old", "old_original"):
                context["research"]["memo_at"] = old
            engine.store.add_advisory(
                first
                | {
                    "created_at": old if reason == "old" else first["created_at"],
                    "context": context | ({"data_mode": "live"} if reason == "wrong_market" else {}),
                    "research_memo": MEMO,
                }
            )
    if reason.endswith("_prompt"):
        name = reason.removesuffix("_prompt")
        engine.settings.update({"prompts": {name: {"text": "custom"}}})
    trigger = reason if reason in ("manual", "initial", "discussion", "scheduled", "plan") else "news"
    await run(engine, trigger, web=reason != "web_off")
    assert judge.requests == judge.outcomes == []
    task = "review" if trigger == "scheduled" else "analysis"
    assert engine.llm.calls[-1] == task + ("" if reason == "web_off" else "+web")


async def test_the_same_memo_can_be_reused_at_most_three_times(engine):
    judge = engine.analyst._jev = Judge()
    previous = await seed(engine)
    original_clock = previous["context"]["research"]["memo_at"]
    for count in range(1, REUSE_CHAIN + 1):
        written = await run(engine)
        log = written["context"]["research"]
        assert (log["reused_from"], log["reuse_chain"], log["memo_at"]) == (
            previous["id"],
            count,
            original_clock,
        )
        previous = written

    refreshed = await run(engine)
    assert len(judge.requests) == REUSE_CHAIN and engine.llm.calls[-1] == "analysis+web"
    assert "reused_from" not in refreshed["context"]["research"]


def test_research_request_is_bounded_and_the_probability_threshold_is_inclusive():
    written = iso(utcnow())
    row = {
        "created_at": written,
        "context": {"research": {"memo_at": written}},
        "analysis": {"research": [FINDING]},
        "research_memo": MEMO[: MEMO.index("{")]
        + json.dumps({"findings": [FINDING], "unverified": [UNKNOWN, "字" * MEMO_CHARS]}),
    }
    state, _ = reuse_request([{"title": str(index)} for index in range(8)], row)
    assert len(state["trigger_news"]) == 6
    assert state["prior_evidence_omitted"] is True
    assert state["memo_at"] == written
    assert len(json.dumps(state["prior_evidence"], ensure_ascii=False)) <= MEMO_CHARS
    assert reuse_verdict({"coverage": Choice("covered", COVERED_MIN, 0.0, {})})
    assert not reuse_verdict({"coverage": Choice("covered", COVERED_MIN - 0.001, 1.0, {})})


async def test_opencodex_with_existing_memo_only_runs_the_answer_and_keeps_it_through_retries(
    tmp_path, monkeypatch
):
    class Proxy:
        async def ensure(self):
            return "http://127.0.0.1:10101"

        async def models(self):
            return [{"id": "gpt-6.2-sol"}]

    example = analysis().model_dump()
    runs = []

    async def fake_run(command, prompt, workdir, seconds, environment=None, heard=None):
        tools = command[command.index("--tools") + 1]
        runs.append((tools, prompt))
        assert tools == "" and prompt.count(MEMO) == 1
        assert "2.5 hours ago" in prompt and "This part cannot search the web again" in prompt
        schema = json.loads(command[command.index("--json-schema") + 1])
        shape = set(schema["properties"])
        if len(runs) == 1:
            return 0, claude_stream(answer={}), ""  # force the first part to retry
        for _, _, under in parts(Analysis):
            material = example[under] if under else example
            if shape <= material.keys():
                return 0, claude_stream(answer={key: material[key] for key in shape}), ""
        raise AssertionError(shape)

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", harness="claude")
    llm = make_llm(backend)
    _, receipt = await llm.answer(
        Analysis,
        user="新的材料",
        task="analysis",
        research=True,
        reused_research=ReusedResearch(MEMO, 2.5),
    )
    assert len(runs) == len(parts(Analysis)) + 1
    assert receipt.memo == MEMO and receipt.searches == ()


async def test_a_memo_used_again_keeps_what_was_found_on_its_pages(engine):
    engine.analyst._jev = Judge()
    engine.llm.page_checks = (
        {key: FINDING[key] for key in ("source", "url", "quote")} | {"status": "page", "at": "2026-12-01"},
    )
    first = await seed(engine)
    second = await run(engine, news_ids=[engine.store.add_news(article("new", "Board vote reported again"))])
    assert second["context"]["research"]["reused_from"] == first["id"]
    for row in (first, second):
        kept = engine.store.advisory(row["id"])
        found, invented = kept["analysis"]["research"]
        assert found["page_check"]["status"] == "page" and "page_check" not in invented
        assert kept["context"]["research"]["page_checks"][0]["at"] == "2026-12-01"
