"""What a model is told and shown: prompts told in pieces, what the research step hands on, how readily
advisors are asked, and material that begins with what stays the same and ends with this moment."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from test_service import a_live_plan, a_story, asking, settle
from test_service import engine as engine

from advisor import analyst, evidence, llm, metering, prompts, spending
from advisor.analytics import plan as plan_rules
from advisor.assistant import ROBINHOOD, Assistant
from advisor.pagereader import PageReader
from advisor.schemas import PARTS, Analysis, PlanEvent, Reading
from advisor.store import Store
from advisor.util import iso, utcnow

OURS = prompts.SYSTEM["analyst"].text


def test_a_part_is_told_what_every_part_shares_and_then_its_own():
    """The parts of one judgment begin with the same text, and each is spared what only another needs."""
    stages = prompts.STAGES["analyst"]
    assert stages == ("judgment", "plan", "horizon") and len(stages) == len(PARTS[Analysis])
    told = {stage: prompts.staged("analyst", stage, {}) for stage in stages}
    for stage, text in told.items():
        assert text == prompts.ANALYST_SHARED + prompts.ANALYST_STAGES[stage] and len(text) < len(OURS)
    # The whole of it is the pieces in order: what the Models page shows and a reader's version is of.
    assert OURS == prompts.ANALYST_SHARED + "".join(prompts.ANALYST_STAGES.values())
    assert prompts.staged("analyst", "", {}) == prompts.in_force("analyst", {}) == OURS
    assert sum(map(len, told.values())) < 3 * len(OURS) * 0.75  # a quarter less to read, at the least
    # What is said after the material names a part as that part's own section is headed.
    assert list(prompts.PART_NAMES) == [label for label, _ in PARTS[Analysis]]
    for stage, name in zip(stages, prompts.PART_NAMES.values(), strict=True):
        assert f"[The “{name}” part]" in prompts.ANALYST_STAGES[stage]
    # What is in which piece: looking things up and the fields of the judgment; the plan's own rules;
    # the background file. The numbers are the ones the prompt's caution names them by.
    assert "9. Check for yourself" in told["judgment"] and "About the output fields" in told["judgment"]
    assert "12. Turn the advice into a plan the reader can carry out" in told["plan"]
    assert "10. Use the background file and keep it up" in told["horizon"]
    for stage, own in (
        ("judgment", "9. Check for yourself"),
        ("plan", "12. Turn the advice"),
        ("horizon", "10. Use the background file"),
    ):
        assert all(own not in text for other, text in told.items() if other != stage)
    # What holds for every part is in every part: sources marked, the account's limits, the reader's choices.
    for shared in (
        "13. Give the source",
        "14. Look at the change as well as the level",
        "account_feasibility",
        prompts.HOLDING_UNKNOWN,
        "reader_way",
    ):
        assert shared in prompts.ANALYST_SHARED
    # An event left alone is copied with everything it is known again by (``plan.inherited``).
    kept = told["plan"][told["plan"].index("For an event that does not change") :][:240]
    assert all(name in kept for name in ("what", "at", "when", "question", "source", "metric", "evidence"))
    # The reader may confirm an order in advance: the analyst is no longer told nothing is sent for them.
    assert "never places an order" not in OURS and "confirm that step in advance" in prompts.ANALYST_SHARED
    # A prompt that is not told in pieces is the same whatever part is named.
    assert prompts.staged("triage", "plan", {}) == prompts.SYSTEM["triage"].text
    assert len(OURS) < prompts.MAX_CHARS * 0.8  # a reader's additions still fit beside it


def test_a_readers_own_wording_reaches_every_part_whole():
    added = {"analyst": prompts.revised("analyst", f"先说结论。\n\n{OURS}\n\n我只做长线。")}
    rewritten = {"analyst": prompts.revised("analyst", "我自己的研判提示词。")}
    outdated = {"analyst": {"text": "照旧版改写的提示词。", "base": "旧版内置提示词"}}
    assert prompts.state("analyst", added) == "added" and prompts.state("analyst", outdated) == "outdated"
    for stage in prompts.STAGES["analyst"]:
        # What they added stays around the two pieces a part is told ...
        ours = prompts.ANALYST_SHARED + prompts.ANALYST_STAGES[stage]
        assert prompts.staged("analyst", stage, added) == f"先说结论。\n\n{ours}\n\n我只做长线。"
        # ... and a wording of their own is sent exactly as written, none of it left out.
        assert prompts.staged("analyst", stage, rewritten) == "我自己的研判提示词。"
        assert prompts.staged("analyst", stage, outdated) == "照旧版改写的提示词。"
    assert prompts.in_force("analyst", added) == f"先说结论。\n\n{OURS}\n\n我只做长线。"


def test_the_research_step_is_briefed_and_its_memo_says_what_became_of_it():
    brief = prompts.research_brief(7)
    assert "never more than 7 searches" in brief and "Do not read local files" in brief
    assert "draw no investment conclusion" in brief
    # The researcher verifies and stops; it is not told how to write a judgment.
    told = prompts.SYSTEM["research"].text
    assert "When to stop" in told and "at most 12" in told and "at most 4 items" in told and "Output:" in told
    assert "stance" not in told and "This answer is written in" not in brief

    assert prompts.MEMO_STATES == ("complete", "interrupted", "failed", "reused", "disabled")
    done = prompts.memo_note("complete", '{"findings":[]}')
    closed = "This part cannot search the web again: "
    assert done.startswith("\n\nThe web research is done, and the research memo follows. " + closed)
    assert done.endswith('fill in the research field from the memo.\n{"findings":[]}')
    cut_short = prompts.memo_note("interrupted", "[hearing] Dec 3", error="timed out")
    assert "The web research was not finished (timed out)." in cut_short
    assert "only a set of leads" in cut_short and cut_short.endswith("\n[hearing] Dec 3")
    failed = prompts.memo_note("failed", error="no connection")
    assert "The web research did not succeed (no connection)." in failed
    assert failed.endswith("give an empty list for research.")
    again = prompts.memo_note("reused", "memo", hours=2.5)
    assert "2.5 hours ago" in again and "has not been searched again this time" in again and closed in again
    assert prompts.memo_note("disabled") == ""  # nothing was looked up and nothing is said of it
    with pytest.raises(TypeError):
        prompts.memo_note("reused", "memo")  # how old a borrowed memo is has to be said


def test_how_readily_advisors_are_asked_goes_by_the_weight_of_the_judgment():
    assert (
        list(prompts.CONSULT_WHEN) == ["hard", "weighty", "always"] and prompts.CONSULT_DEFAULT == "weighty"
    )
    told = prompts.consult_note("advisor-a (a), advisor-b (b)", "weighty")
    for tier in ("- Do not consult:", "- Ask one advisor:", "- Ask two advisors"):
        assert tier in told
    # An account nobody could read is not a holding, and advice merely kept is not asked about again.
    assert f"neither “{prompts.NOT_HELD}” nor “{prompts.HOLDING_UNKNOWN}” counts as holding" in told
    assert "you are only keeping the earlier advice" in told and "previous_advice" in told
    assert "Ask about one set of facts only once" in told and "mcp__advisors__consult" in told
    assert "subagent_type" in prompts.consult_note("a", "hard", "claude")
    assert "Consult every time before you conclude" in prompts.consult_note("a", "always")
    # The advisor looks for the other reading of the facts and says which step it would change.
    advisor = prompts.SYSTEM["advisor"].text
    assert "another account" in advisor and "which step of the plan" in advisor
    assert "within 190 words" in advisor
    # A later part does not ask again, and is held to the judgment it follows.
    assert "{opinions}" in prompts.PART_HEARD and "use their opinions as they are" in prompts.PART_HEARD
    later = prompts.PART_NEXT.format(count=3, first="Judgment", label="Operating plan", written="{}")
    assert "check its stance, action and if_wrong" in later
    assert later.endswith("What is already written:\n{}")


def test_a_judgment_an_order_may_wait_on_says_what_is_missing_and_guesses_nothing():
    checkpoint = prompts.SYSTEM["checkpoint"].text
    assert "Stop at the first yes or the first unknown" in checkpoint
    assert "not having read something does not mean it did not happen" in checkpoint
    assert "put unclear and say what is missing" in checkpoint
    assert "Quote specific figures." not in checkpoint  # quoted where the material has one, never demanded
    # The trader's readings of a signed text are as they were: verbatim proof, and unknown when unsure.
    judge, review = prompts.SYSTEM["event_judge"].text, prompts.SYSTEM["event_review"].text
    assert "copied verbatim" in judge and "answer unknown" in judge and "never name an outcome" in judge
    assert "verbatim source sentences" in review and "Otherwise silence is unknown" in review
    assert "never loosen the signed criteria" in prompts.SYSTEM["event_criteria"].text
    # What the rules already found is not counted again by the reviewer of a draft.
    draft = prompts.SYSTEM["draft_check"].text
    assert "rule_findings" in draft and "only once" in draft and "previous_findings" in draft
    # Short answers are asked for where a short answer is all that is used.
    triage = prompts.SYSTEM["triage"].text
    assert "at most 25 words (40 characters in Chinese)" in triage
    assert "Return exactly one result for each input" in triage
    assert "event_type" in triage and "40-59" in triage
    assert "Look at needed first" in prompts.SYSTEM["comparison"].text
    assert "after the page text" in prompts.SYSTEM["reading"].text


def test_an_event_left_alone_can_be_copied_whole_from_the_last_plan():
    """Invariant 1: an order confirmed for an event goes on only while the event is the same in every
    word and in what settles it. The analyst is shown all of that, as it would write it."""
    filing = {"kind": "sec_filing", "form": "10-Q", "period": "2026-09-27", "due": "2026-11-06"}
    outcomes = [
        {
            "key": "a",
            "label": "披露新调查",
            "probability": 30,
            "then": "卖出一半",
            "evidence": "10-Q 写明新调查",
        },
        {"key": "b", "label": "没有新调查", "probability": 70, "then": "按原计划继续[d:filings]"},
    ]
    event = {
        "at": None,
        "when": "10-Q 提交后",
        "what": "三季度 10-Q",
        "question": "有没有新调查？",
        "after": [],
    }
    plan = {
        "summary": "等 10-Q。",
        "entries": [],
        "stop": None,
        "targets": [],
        "checkpoints": [
            event | {"id": "c1", "outcomes": outcomes, "source": filing, "check": None},
            event
            | {"id": "c2", "what": "月末复查", "outcomes": outcomes, "source": None}
            | {"check": {"metric": "price", "op": "below", "value": 120.0}},
        ],
    }
    by_filing, by_price = plan_rules.outline(plan)["events"]
    assert by_filing["source"] == "10-Q|2026-09-27|2026-11-06" and "metric" not in by_filing
    assert (by_price["metric"], by_price["op"], by_price["value"]) == ("price", "below", 120.0)
    assert "source" not in by_price
    assert [row["evidence"] for row in by_filing["outcomes"] if "evidence" in row] == ["10-Q 写明新调查"]
    assert [row["key"] for row in by_filing["outcomes"]] == ["a", "b"]
    # Written back as shown, the filing is the one on file: what ``inherited`` compares.
    copied = PlanEvent.model_validate(
        {key: by_filing[key] for key in ("id", "at", "when", "what", "question", "after", "source")}
        | {"outcomes": [], "metric": "none", "op": "above", "value": 0}
    )
    assert copied.source.model_dump() == filing


def shown(prompt: str) -> dict[str, Any]:
    return json.loads(prompt.split("\n", 1)[1])


async def test_material_begins_with_what_stays_the_same_and_ends_with_this_moment(engine):
    """A model's cache reads a prefix: the plan, the advice and the talk so far come before the clock,
    the quote and what was just said."""
    point = asking(None, "投资者日", "是否披露了资金缺口？", "卖出一半", "按原计划继续", id="e1")
    await a_live_plan(engine, checkpoints=[point])
    given = shown(next(p for p in engine.llm.prompts if p.startswith(evidence.MATERIAL)))
    keys = list(given)
    steady = [key for key in analyst.STEADY if key in given]
    assert keys[: len(steady)] == steady and keys[len(steady)] == "as_of"
    assert {"symbol", "company", "fundamentals", "background", "previous_plan"} <= set(steady)
    late = ("trigger_news", "recent_news", "market", "options", "reader_position", "account", "web_research")
    assert all(keys.index(name) > keys.index("as_of") for name in late)

    # A story weighed against the plan: the plan first, then the clock, the quote and the story.
    engine._consider(await a_story(engine, "later", "Nvidia names a date for its investor day"))
    await settle(engine, "NVDA", 2)
    weighed = shown(
        next(
            p
            for p in engine.llm.prompts
            if p.startswith("The plan in force and the new stories to compare with it:")
        )
    )
    assert list(weighed)[:5] == ["symbol", "advice_in_force", "plan", "awaited_events", "as_of"]
    assert list(weighed)[5:8] == ["quote_now", "news", "observations"]

    # A talk about the analysis: the advice, the background and the talk so far, then now.
    engine.discuss("NVDA", "ask", "止损为什么放在这里？")
    await asyncio.gather(*list(engine._tasks))
    talk = list(shown(next(p for p in engine.llm.prompts if p.startswith("Material for this discussion:"))))
    assert talk == [
        "symbol",
        "company",
        "your_advice",
        "background",
        "conversation",
        "as_of",
        "now",
        "reader_now",
    ]


async def test_the_assistant_is_shown_the_talk_first_and_its_tools_in_one_order():
    rows = [
        {"id": 1, "role": "reader", "status": "done", "text": "英伟达贵吗？", "work": {}},
        {"id": 2, "role": "assistant", "status": "done", "text": "不便宜。", "work": {}},
        {"id": 3, "role": "reader", "status": "done", "text": "那 AMD 呢？", "work": {"pins": []}},
    ]

    class Robinhood:
        connected = True

        async def offered(self) -> list[dict[str, Any]]:
            return [
                {"name": name, "description": name} for name in ("get_quotes", "get_account", "get_orders")
            ]

    assistant = Assistant.__new__(Assistant)
    assistant._store = SimpleNamespace(
        assistant_message=lambda answer_id: {"thread": 1},
        assistant_question=lambda answer_id: rows[-1],
        assistant_thread=lambda thread: rows,
        watchlist=lambda: [{"symbol": "NVDA"}],
    )
    tuning = {"assistant_turns": 6, "assistant_turn_chars": 2000, "assistant_tool_seconds": 30}
    assistant._engine = SimpleNamespace(
        research=SimpleNamespace(account=None, data_mode="simulated"),
        settings={"alerts": {"timezone": "America/New_York"}, "tuning": tuning},
        connections=SimpleNamespace(robinhood=Robinhood()),
    )
    material = shown(assistant._material(4))
    assert list(material) == ["conversation", "dashboard", "market", "now", "reader_now"]
    assert material["reader_now"] == "那 AMD 呢？" and len(material["conversation"]) == 2

    # Robinhood's tools come by name, whatever order it lists them in, after the dashboard's own.
    own = SimpleNamespace(spec={"name": "watchlist", "description": "自选股"})
    assistant._tools, assistant._doors, assistant._endpoint = {"watchlist": own}, {}, "http://127.0.0.1/mcp"
    async with assistant.session(4, lambda note: None) as door:
        assert door.names == (
            "watchlist",
            *(ROBINHOOD + name for name in ("get_account", "get_orders", "get_quotes")),
        )


class Site:
    def __call__(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/plain"}, text="Hearing on December 3, 2026."
        )

    async def lookup(self, host: str) -> list[str]:
        return ["93.184.216.34"]


async def test_a_page_is_shown_before_the_question_asked_of_it():
    asked: list[str] = []

    class Reads:
        async def answer(self, schema_model: type, *, user: str, task: str, **_: Any) -> Any:
            asked.append(user)
            return Reading(answer="12 月 3 日。"), SimpleNamespace(tokens=10, model="sol")

    site = Site()
    reader = PageReader(
        Reads(),
        "http://127.0.0.1:8600/mcp/pages",
        lambda: "ua",
        transport=httpx.MockTransport(site),
        lookup=site.lookup,
    )
    await reader.read("https://www.banking.senate.gov/h", "听证是哪一天？")
    (material,) = asked
    assert material.startswith("Page address: https://www.banking.senate.gov/h\n")
    assert material.endswith("\n---\nHearing on December 3, 2026.\n---\n\nQuestion to answer: 听证是哪一天？")


async def test_page_reuse_counts_identical_prefixes_across_questions_and_never_stores_the_url():
    class Reads:
        async def answer(self, schema_model: type, *, user: str, task: str) -> Any:
            with llm._model_call(llm.Job(task, "sol", "low", False), "opencodex"):
                return Reading(answer="12 月 3 日。"), SimpleNamespace(tokens=10, model="sol")

    site = Site()
    reader = PageReader(
        Reads(),
        "http://127.0.0.1:8600/mcp/pages",
        lambda: "ua",
        transport=httpx.MockTransport(site),
        lookup=site.lookup,
    )
    store = Store(":memory:")
    ledger = llm._ledger.set(store.add_model_call)
    try:
        url = "https://www.banking.senate.gov/h"
        await reader.read(url, "听证是哪一天？")
        await reader.read(url, "是周几？")
        await reader.read(url + "2", "是周几？")
        assert metering.page_hash.get() is None
        rows = store.query("SELECT metering FROM model_calls")
        assert len(rows) == 3 and "banking" not in str(rows) and "Hearing" not in str(rows)
        report = spending.report(store, 7, "America/New_York")
        assert len(report["configurations"]) == 1 and "page_hash" not in str(report)
        cache = report["cache"]
        assert cache["page_reads"] == 3 and cache["repeat_page_reads"] == 1
        assert cache["repeat_page_rate"] == pytest.approx(1 / 3)
    finally:
        llm._ledger.reset(ledger)
        store.close()


def test_the_tools_an_attachment_offers_are_listed_in_one_order(tmp_path):
    rows = [[f"NVDA26{i:04d}", "call", "2026-12-18", 100.0 + i, 1.0, 1.2, 0.5] for i in range(6000)]
    chain = {"columns": ["contract", "kind", "expiry", "strike", "bid", "ask", "delta"], "rows": rows}
    news = [{"ref": f"n{i}", "headline": f"新闻 {i}", "summary": "报道摘要。" * 40} for i in range(400)]
    prompt = evidence.MATERIAL + json.dumps(
        {"as_of": iso(utcnow()), "options": {"full_chain": chain}, "recent_news": news}, ensure_ascii=False
    )
    _, server = evidence.attach(prompt, str(tmp_path))
    assert server["tools"] == sorted(server["tools"]) == [evidence.CATALOG, evidence.READ]
    assert set(server["tools"]) <= {tool["name"] for tool in evidence.TOOLS}
