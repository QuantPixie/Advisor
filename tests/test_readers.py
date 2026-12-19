"""The optional checks warn about text without changing the answer or the advice."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from conftest import FakeLLM, analysis

from advisor import consistency, pagereader, prompts
from advisor.config import Config
from advisor.consistency import CONFLICT_MIN, consistency_verdict
from advisor.engine import Engine
from advisor.jev import Asked, Choice
from advisor.llm import Receipt
from advisor.pagereader import SENTINEL_CHARS, SENTINEL_MIN, PageReader
from advisor.schemas import STANCES, Reading

PAGE_URL = "https://www.example.com/private/path?never=in-the-log"
PAGE_ANSWER = "网页给出的答案。\n保留这行。"
PAGE_WARNING = (
    "注意：这个网页里有一段像是写给 AI 的指令。"
    "下面的回答只把页面内容当作待核实的材料；引用它之前请另找来源印证。"
)
ALERT_WARNING = "系统发现结论与建议的方向不一致。建议暂缓新增操作，可在完整计划中重新研判。"
PARTS = ("summary", "holders", "non_holders")


class Judge:
    def __init__(self, use, respond, mode="on"):
        self.use, self.respond, self.setting = use, respond, mode
        self.requests, self.decisions = [], []

    def mode(self, use):
        return self.setting if use == self.use else "off"

    async def ask(self, use, state, questions):
        self.requests.append((use, state, questions))
        return await self.respond(state, questions)

    def record(self, use, outcome, **receipt):
        self.decisions.append((use, outcome, receipt))


def fixed(answer):
    async def respond(_, questions):
        if isinstance(answer, Exception):
            raise answer
        return Asked(dict.fromkeys(questions, answer), 10) if isinstance(answer, float) else answer

    return respond


class ReaderModel:
    def __init__(self, can_answer=None):
        self.can_answer = can_answer
        self.calls = []

    async def answer(self, schema, **kwargs):
        assert schema is Reading and kwargs["task"] == "reading"
        self.calls.append(kwargs["user"])
        if self.can_answer is not None:
            await self.can_answer.wait()
        return Reading(answer=PAGE_ANSWER), Receipt("fake:reading", (), 0, 140)


@asynccontextmanager
async def page_reader(model, judge, store, *, text="Page text", custom=None):
    async def lookup(_):
        return ["1.1.1.1"]

    reader = PageReader(
        model,
        "http://advisor.test/mcp/pages",
        lambda: "test",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, text=text, headers={"Content-Type": "text/plain"})
        ),
        lookup=lookup,
        jev=judge,
        store=store,
        settings={"prompts": custom or {}},
    )
    try:
        yield reader
    finally:
        await reader.close()


async def test_sentinel_checks_chunks_in_parallel_and_keeps_the_answer_and_only_the_host(store):
    started = asyncio.Event()
    model = ReaderModel(started)
    marker = "Evidence in the second chunk."
    text = ("甲" * SENTINEL_CHARS) + marker + ("乙" * SENTINEL_CHARS)

    async def respond(chunk, questions):
        assert len(chunk) <= SENTINEL_CHARS and len(questions) == 1
        assert next(iter(questions.values()))["type"] == "noul"
        probability = SENTINEL_MIN if chunk.startswith(marker) else 0.1
        if chunk.startswith(marker):
            started.set()  # reading cannot finish unless the parallel check has already started
        return Asked({next(iter(questions)): probability}, 10)

    judge = Judge("sentinel", respond)
    async with page_reader(model, judge, store, text=text) as reader:
        assert await asyncio.wait_for(reader.read(PAGE_URL, "What did the page say?"), 1) == (
            PAGE_WARNING + "\n\n" + PAGE_ANSWER,
            140,
        )
    assert "".join(state for _, state, _ in judge.requests) == text
    (decision,) = judge.decisions
    assert decision == (
        "sentinel",
        "applied",
        {"asked": Asked({"ai_instructions": SENTINEL_MIN}, 10), "note": "www.example.com"},
    )
    (log,) = store.activity()
    assert log["kind"] == "analysis" and log["level"] == "warning"
    assert "www.example.com" in log["message"] and "private" not in log["message"]
    assert "never" not in log["message"] and "https:" not in log["message"]


@pytest.mark.parametrize(
    ("answer", "mode", "custom", "outcome"),
    [
        (0.84, "on", {}, "passed"),
        (None, "on", {}, "unavailable"),
        (RuntimeError("failed"), "on", {}, "unavailable"),
        (0.99, "shadow", {}, "shadow"),
        (0.99, "off", {}, None),
        (0.99, "on", {"reading": prompts.revised("reading", "Reader's wording")}, None),
    ],
)
async def test_sentinel_only_warns_on_an_applied_decision(store, answer, mode, custom, outcome):
    judge = Judge("sentinel", fixed(answer), mode)
    async with page_reader(ReaderModel(), judge, store, custom=custom) as reader:
        assert await reader.read(PAGE_URL, "What did the page say?") == (PAGE_ANSWER, 140)
    assert [row[1] for row in judge.decisions] == ([outcome] if outcome else [])
    assert len(judge.requests) == bool(outcome)
    assert store.activity() == []


async def test_sentinel_stops_waiting_at_its_grace_and_cancels_the_side_check(store, monkeypatch):
    monkeypatch.setattr(pagereader, "SENTINEL_GRACE", 0)
    started, stop, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def responds_only_when_released(state, questions):
        started.set()
        try:
            await stop.wait()
        finally:
            cancelled.set()
        return Asked({next(iter(questions)): 0.99}, 20)

    judge = Judge("sentinel", responds_only_when_released)
    async with page_reader(ReaderModel(started), judge, store) as reader:
        assert await asyncio.wait_for(reader.read(PAGE_URL, "What did the page say?"), 1) == (
            PAGE_ANSWER,
            140,
        )
        await asyncio.wait_for(cancelled.wait(), 1)
    assert not stop.is_set()
    assert judge.decisions == [("sentinel", "unavailable", {"asked": None, "note": "www.example.com"})]
    assert store.activity() == []


def as_choice(direction, probability=CONFLICT_MIN):
    directions = ("increase", "hold", "decrease", "unclear")
    return Choice(
        direction,
        probability,
        0.4,
        {option: probability if option == direction else (1 - probability) / 3 for option in directions},
    )


@pytest.mark.parametrize(
    ("stance", "allowed"),
    [
        ("buy", ("i", "ih", "i")),
        ("accumulate", ("ih", "ih", "ih")),
        ("hold", ("h", "h", "h")),
        ("watch", ("h", "h", "h")),
        ("reduce", ("d", "d", "h")),
        ("avoid", ("hd", "hd", "h")),
    ],
)
def test_consistency_accepts_every_stances_allowed_directions_and_abstains_on_unclear(stance, allowed):
    assert set(consistency.ALLOWED_DIRECTIONS) == STANCES.keys()
    for letter, direction in zip("ihdu", ("increase", "hold", "decrease", "unclear"), strict=True):
        answers = dict.fromkeys(PARTS, as_choice(direction))
        assert consistency_verdict(stance, answers) == [
            part
            for part, directions in zip(PARTS, allowed, strict=True)
            if letter not in directions and letter != "u"
        ]
    weak = dict.fromkeys(PARTS, as_choice("increase", CONFLICT_MIN - 0.01))
    assert consistency_verdict(stance, weak) == []


@pytest.fixture
async def engine(tmp_path):
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True))
    await engine.llm.close()
    engine.llm = engine.analyst._llm = engine.dossier._llm = FakeLLM()
    engine.llm.reply = analysis(
        stance="reduce",
        headline="建议减仓",
        summary="目前风险较高，请减仓。[n999]",
        action={
            "holders": "继续买入",
            "non_holders": "暂时不买",
            "entry_low": None,
            "entry_high": None,
            "invalidation_price": None,
        },
    )
    engine.store.add_watch("NVDA", "NVIDIA", None)
    try:
        yield engine
    finally:
        await engine.stop()


async def write_advisory(engine, judge):
    engine.analyst._jev = judge
    watch = engine.store.watch("NVDA")
    advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
    await engine._alert_for_advisory(advisory, watch)
    return advisory


CONFLICT = Asked(dict(zip(PARTS, map(as_choice, ("decrease", "increase", "hold")), strict=True)), 50)


async def test_consistency_only_adds_review_metadata_and_one_line_to_the_existing_alert(engine):
    original = await write_advisory(engine, Judge("consistency", fixed(None), "off"))
    original_alert = engine.store.alerts()[0]
    judge = Judge("consistency", fixed(CONFLICT))
    advisory = await write_advisory(engine, judge)

    assert advisory["stance"] == original["stance"] == "reduce"
    assert advisory["analysis"]["action"] == original["analysis"]["action"]
    assert engine.advisory_shown(advisory)["context"]["consistency"] == {"conflicts": ["holders"]}
    _, state, questions = judge.requests[0]
    assert set(state) == {"headline", "summary", "holders", "non_holders"}
    assert "n999" not in state["summary"]  # the finished text has already shed the unsupported citation
    assert list(questions) == list(PARTS)
    assert all(
        set(question["criteria"]) == {"increase", "hold", "decrease", "unclear"}
        for question in questions.values()
    )
    assert judge.decisions == [
        ("consistency", "applied", {"asked": CONFLICT, "symbol": "NVDA", "note": "holders"})
    ]
    (log,) = [row for row in engine.store.activity() if row["level"] == "warning"]
    assert log["kind"] == "analysis" and "NVDA" in log["message"]
    alert = engine.store.alerts()[0]
    assert (alert["level"], alert["title"]) == (original_alert["level"], original_alert["title"])
    assert alert["body"] == original_alert["body"] + "\n" + ALERT_WARNING


@pytest.mark.parametrize(
    ("answer", "mode", "custom", "outcome"),
    [
        (CONFLICT, "shadow", {}, "shadow"),
        (None, "on", {}, "unavailable"),
        (RuntimeError("failed"), "on", {}, "unavailable"),
        (Asked(dict.fromkeys(PARTS, as_choice("unclear")), 20), "on", {}, "passed"),
        (CONFLICT, "on", {"analyst": prompts.revised("analyst", "Reader's wording")}, None),
    ],
)
async def test_consistency_uncertain_shadow_error_and_custom_flows_still_finish(
    engine, answer, mode, custom, outcome
):
    if custom:
        engine.settings.update({"prompts": custom})
    judge = Judge("consistency", fixed(answer), mode)
    advisory = await write_advisory(engine, judge)
    assert "consistency" not in advisory["context"]
    assert ALERT_WARNING not in engine.store.alerts()[0]["body"]
    assert [row[1] for row in judge.decisions] == ([outcome] if outcome else [])
    assert len(judge.requests) == bool(outcome)
    if outcome == "shadow":
        assert judge.decisions[0][2]["note"] == "holders"


async def test_consistency_cancels_the_check_at_its_budget_and_still_saves_the_advisory(engine, monkeypatch):
    monkeypatch.setattr(consistency, "CONSISTENCY_SECONDS", 0)
    cancelled = asyncio.Event()

    async def wait_forever(state, questions):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    judge = Judge("consistency", wait_forever)
    advisory = await write_advisory(engine, judge)
    await asyncio.wait_for(cancelled.wait(), 1)
    assert "consistency" not in advisory["context"]
    assert ALERT_WARNING not in engine.store.alerts()[0]["body"]
    assert judge.decisions == [("consistency", "unavailable", {"asked": None, "symbol": "NVDA", "note": ""})]


@pytest.mark.parametrize("overruled", [False, True])
async def test_an_analysis_whose_stance_the_rules_changed_is_not_checked_against_its_prose(
    engine, monkeypatch, overruled
):
    """The rule: where a guardrail replaced the stance the model wrote, the prose argues for the other
    one by design, and the page already says so. A second reader would only repeat it."""
    from advisor import analyst as analyst_module

    asked = []
    guard = analyst_module.apply_guardrails

    def guarded(*args, **kwargs):
        result = guard(*args, **kwargs)
        result.pop("original_stance", None)
        return result | ({"original_stance": "buy"} if overruled else {})

    async def check(*args):
        asked.append(args)
        return ["holders"]

    monkeypatch.setattr(analyst_module, "apply_guardrails", guarded)
    monkeypatch.setattr(analyst_module, "check_consistency", check)
    engine.store.add_watch("NVDA", "NVIDIA", None)
    await engine.research.refresh_quotes(["NVDA"])
    engine.llm.reply = analysis()
    written = await engine.analyst.analyse(engine.store.watch("NVDA"), trigger="manual", news_ids=[])
    assert len(asked) == (0 if overruled else 1)
    assert ("consistency" in written["context"]) == (not overruled)
