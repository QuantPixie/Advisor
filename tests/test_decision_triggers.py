"""When a decision-model use that is switched on is asked, and what is put on record when it is not.

A plan that waits for an event keeps its gate: the decision model is asked on the side and for the
record alone. Every other time a use is passed over, the reason is counted and nothing else changes.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from test_service import a_plan_for, a_story, asking
from test_service import engine as engine

from advisor import planner as planner_module
from advisor.jev import Asked, Choice, note_skip
from advisor.util import iso, parse_iso

REVIEW = ("review", 0.99, 0.99)
GATE_SAYS = {"effect": "rethink", "event": "", "outcome": "", "reason": "查原文"}
WAITING = [asking(None, "监管裁决", "监管机构公布结果了吗？", "重新评估", "继续观察")]


def decisions(engine, use="expedite") -> list[dict[str, Any]]:
    return engine.store.query(
        "SELECT use, outcome, news_id, symbol, note FROM jev_decisions WHERE use = ? ORDER BY id", (use,)
    )


def counted(engine, monkeypatch) -> list[tuple[str, str]]:
    """What the judge is told was skipped; the method itself is the decision model's own to keep."""
    skips: list[tuple[str, str]] = []
    monkeypatch.setattr(engine.jev, "skipped", lambda use, reason: skips.append((use, reason)), raising=False)
    return skips


async def waiting_plan(engine, monkeypatch, *, mode="on", checks=WAITING, minutes=1, uid="ruling"):
    """A plan that waits for an event, a story published after it, and the gate's own answer."""
    advisory, _, _ = await a_plan_for(engine, checks)
    assert engine.planner.expedite_coverage() == (1, int(bool(checks)))
    written = parse_iso(advisory["created_at"])
    monkeypatch.setattr("advisor.planner.utcnow", lambda: written + timedelta(minutes=2))
    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"expedite": mode}}})
    story = await a_story(
        engine, uid, "Nvidia: agency issues decision", published_at=iso(written + timedelta(minutes=minutes))
    )
    engine.llm.bearing = dict(GATE_SAYS)
    engine.llm.calls.clear()
    return advisory, story


@pytest.mark.parametrize(
    ("mode", "answer", "outcome"),
    [
        ("on", REVIEW, "shadow"),  # never "applied": the gate reads this news whatever is said
        ("shadow", REVIEW, "shadow"),
        ("on", ("review", 0.89, 0.99), "passed"),
        ("on", ("defer", 0.99, 0.99), "passed"),
        ("on", None, "unavailable"),
        ("on", RuntimeError("provider down"), "unavailable"),
    ],
)
async def test_a_waiting_plan_is_observed_on_the_side_and_the_gate_decides_alone(
    engine, monkeypatch, mode, answer, outcome
):
    advisory, story = await waiting_plan(engine, monkeypatch, mode=mode)
    states = engine.store.plan_states(advisory["id"])
    standing = engine.store.query("SELECT COUNT(*) AS n FROM standing_orders")
    asked, answering = [], asyncio.Event()

    async def decide(use, state, questions):
        asked.append((use, state, questions))
        await answering.wait()  # the gate has answered long before the decision model does
        if isinstance(answer, Exception):
            raise answer
        return Asked({"expedite": Choice(*answer, {})}, 15) if answer else None

    monkeypatch.setattr(engine.jev, "ask", decide)
    async with asyncio.timeout(2):
        weighed = await engine.planner.weigh("NVDA", [story])
    # The gate ran and its answer is the one returned, while the observer has not been heard from.
    assert weighed == GATE_SAYS and engine.llm.calls == ["gate"]
    assert decisions(engine) == []
    observers = list(engine.planner._observers)
    assert len(observers) == 1
    answering.set()
    await asyncio.gather(*observers)
    assert all(task.exception() is None for task in observers) and not engine.planner._observers
    [(_, state, questions)] = asked
    # The very question asked where nothing is awaited, so the two records can be read side by side.
    assert (state, questions) == planner_module.expedite_request("NVDA", [story], advisory)
    assert decisions(engine) == [
        {
            "use": "expedite",
            "outcome": outcome,
            "news_id": story["id"],
            "symbol": "NVDA",
            "note": "waiting_event",
        }
    ]
    # Nothing of the plan moved, no further model call was made, no order was put on file or taken off.
    assert engine.store.plan_states(advisory["id"]) == states
    assert engine.store.query("SELECT COUNT(*) AS n FROM standing_orders") == standing
    assert engine.llm.calls == ["gate"] and engine.store.latest_advisory("NVDA")["id"] == advisory["id"]


@pytest.mark.parametrize(
    ("change", "recorded"),
    [
        ({"jev": {"uses": {"expedite": "off"}}}, []),  # switched off meanwhile: nothing more on its record
        ({"jev": {"enabled": False}}, []),
        ({"jev": {"uses": {"expedite": "shadow"}}}, ["passed"]),
        ({"prompts": {"gate": {"text": "按我的规则重看每份公告"}}}, ["passed"]),
    ],
)
async def test_a_setting_changed_while_the_observer_waits_is_respected(engine, monkeypatch, change, recorded):
    _, story = await waiting_plan(engine, monkeypatch)

    async def decide(use, state, questions):
        engine.settings.update(change)
        return Asked({"expedite": Choice(*REVIEW, {})}, 15)

    monkeypatch.setattr(engine.jev, "ask", decide)
    assert await engine.planner.weigh("NVDA", [story]) == GATE_SAYS
    await asyncio.gather(*engine.planner._observers)
    assert [row["outcome"] for row in decisions(engine)] == recorded


async def test_a_newer_plan_than_the_one_asked_about_is_not_called_a_would_be_review(engine, monkeypatch):
    advisory, story = await waiting_plan(engine, monkeypatch)

    async def decide(use, state, questions):
        current = engine.planner._current("NVDA")
        monkeypatch.setattr(
            engine.planner, "_current", lambda symbol: (current[0] | {"id": advisory["id"] + 1}, current[1])
        )
        return Asked({"expedite": Choice(*REVIEW, {})}, 15)

    monkeypatch.setattr(engine.jev, "ask", decide)
    await engine.planner.weigh("NVDA", [story])
    await asyncio.gather(*engine.planner._observers)
    assert [row["outcome"] for row in decisions(engine)] == ["passed"]


async def test_a_record_that_fails_or_an_observer_that_hangs_stays_the_observers_own(engine, monkeypatch):
    _, story = await waiting_plan(engine, monkeypatch)
    monkeypatch.setattr(planner_module, "DECISION_TIMEOUT", -0.95)  # the observer's own deadline: 50 ms
    hung = asyncio.Event()

    async def never(use, state, questions):
        hung.set()
        await asyncio.Future()

    monkeypatch.setattr(engine.jev, "ask", never)
    assert await engine.planner.weigh("NVDA", [story]) == GATE_SAYS
    observers = list(engine.planner._observers)
    async with asyncio.timeout(2):
        await asyncio.gather(*observers)
    assert hung.is_set() and [row["outcome"] for row in decisions(engine)] == ["unavailable"]

    def broken(*args, **kwargs):
        raise RuntimeError("ledger unavailable")

    async def at_once(use, state, questions):
        return Asked({"expedite": Choice(*REVIEW, {})}, 15)

    monkeypatch.setattr(engine.jev, "ask", at_once)
    monkeypatch.setattr(engine.jev, "record", broken)
    assert await engine.planner.weigh("NVDA", [story]) == GATE_SAYS
    observers = list(engine.planner._observers)
    await asyncio.gather(*observers)
    assert all(task.exception() is None for task in observers)


async def test_side_observations_are_bounded_and_given_up_on_close(engine, monkeypatch):
    _, story = await waiting_plan(engine, monkeypatch)
    skips = counted(engine, monkeypatch)
    asked = []

    async def never(use, state, questions):
        asked.append(use)
        await asyncio.Future()

    monkeypatch.setattr(engine.jev, "ask", never)
    weighings = planner_module.WAITING_OBSERVERS + 2
    for _ in range(weighings):
        assert await engine.planner.weigh("NVDA", [story]) == GATE_SAYS  # each of them by the gate
    await asyncio.sleep(0)
    assert engine.llm.calls == ["gate"] * weighings
    assert len(asked) == len(engine.planner._observers) == planner_module.WAITING_OBSERVERS
    assert skips == [("expedite", "too_many")] * 2
    observers = list(engine.planner._observers)
    await engine.planner.close()
    assert all(task.cancelled() for task in observers) and not engine.planner._observers
    assert decisions(engine) == []


@pytest.mark.parametrize("waits", [True, False])
@pytest.mark.parametrize(
    ("why", "reason"),
    [("custom", "custom_prompt"), ("old", "stale_news"), ("future", "stale_news"), ("off", None)],
)
async def test_what_keeps_the_question_from_being_asked_is_counted_and_the_gate_decides(
    engine, monkeypatch, waits, why, reason
):
    _, story = await waiting_plan(
        engine,
        monkeypatch,
        mode="off" if why == "off" else "on",
        checks=WAITING if waits else [],
        minutes={"old": 0, "future": 3}.get(why, 1),
    )
    if why == "custom":
        engine.settings.update({"prompts": {"gate": {"text": "按我的规则重看每份公告"}}})
    skips = counted(engine, monkeypatch)

    async def unexpected(*_):
        raise AssertionError("the decision model was asked")

    monkeypatch.setattr(engine.jev, "ask", unexpected)
    assert await engine.planner.weigh("NVDA", [story]) == GATE_SAYS
    assert engine.llm.calls == ["gate"] and not engine.planner._observers
    assert skips == ([("expedite", reason)] if reason else []) and decisions(engine) == []


@pytest.mark.parametrize("judge", ["counts", "cannot_count", "fails", "off"])
async def test_news_about_a_stock_without_a_plan_is_counted_and_left_to_the_analysis(
    engine, monkeypatch, judge
):
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    mode = "off" if judge == "off" else "on"
    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"expedite": mode}}})
    story = await a_story(engine, "first", "Nvidia announces a new chip")
    skips: list[tuple[str, str]] = []
    if judge in ("counts", "off"):
        skips = counted(engine, monkeypatch)
    elif judge == "fails":
        monkeypatch.setattr(engine.jev, "skipped", lambda *_: 1 / 0, raising=False)
    engine.llm.calls.clear()
    assert await engine.planner.weigh("NVDA", [story]) is None
    assert await engine.planner.weigh("NVDA", []) is None  # nothing to weigh is not a skip
    assert engine.llm.calls == [] and skips == ([("expedite", "no_plan")] if judge == "counts" else [])


def test_the_helper_only_counts_for_a_use_that_is_on():
    class Judge:
        def __init__(self, mode):
            self._mode, self.skips = mode, []

        def mode(self, use):
            if isinstance(self._mode, Exception):
                raise self._mode
            return self._mode

        def skipped(self, use, reason):
            self.skips.append((use, reason))

    for mode, expected in (("on", 1), ("shadow", 1), ("off", 0), (RuntimeError("settings"), 0)):
        judge = Judge(mode)
        note_skip(judge, "expedite", "stale_news")
        assert len(judge.skips) == expected
    note_skip(None, "expedite", "stale_news")
    note_skip(object(), "expedite", "stale_news")


def earlier(engine, **research: Any) -> dict[str, Any]:
    """An earlier judgment as ``_reuse_research`` is handed it, with what is on file about its research."""
    made = iso(parse_iso(iso(planner_module.utcnow())) - timedelta(minutes=30))
    return {"id": 1, "created_at": made, "analysis": {"research": []}, "context": {"research": research}}


FOUND = '{"findings":[{"claim":"公司确认了指引","source":"公司公告","url":"https://example.com/a","quote":""}],"unverified":[]}'


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("too_many", "too_many"),
        ("custom", "custom_prompt"),
        ("never_researched", "no_memo"),
        ("too_old", "expired_memo"),
        ("used_up", "expired_memo"),
        ("memo_gone", "no_memo"),
        ("nothing_verified", "missing_evidence"),
        ("evidence_cut", "missing_evidence"),
        ("off", None),
    ],
)
async def test_research_that_cannot_be_reused_says_why(engine, monkeypatch, why, reason):
    engine.settings.update(
        {
            "jev": {
                "enabled": True,
                "api_key": "test-only",
                "uses": {"research": "off" if why == "off" else "shadow"},
            }
        }
    )
    skips = counted(engine, monkeypatch)
    previous = earlier(engine, available=True, memo_at="")
    previous["context"]["research"]["memo_at"] = previous["created_at"]
    memo = FOUND
    articles = [{"title": "Nvidia: agency issues decision", "summary": "", "publisher": "Reuters"}]
    if why == "too_many":
        articles = articles * (engine.settings["tuning"]["reuse_news"] + 1)
    elif why == "custom":
        engine.settings.update({"prompts": {"research": {"text": "只查公司公告"}}})
    elif why == "never_researched":
        previous["context"]["research"] = {"available": False}
    elif why == "too_old":
        long_ago = iso(parse_iso(previous["created_at"]) - timedelta(days=2))
        previous["created_at"] = previous["context"]["research"]["memo_at"] = long_ago
    elif why == "used_up":
        previous["context"]["research"] |= {
            "reuse_chain": engine.settings["tuning"]["reuse_chain"],
            "reused_from": 1,
        }
    elif why == "memo_gone":
        memo = ""
    elif why == "nothing_verified":
        memo = "查证中途停下，只有线索。"
    elif why == "evidence_cut":
        engine.settings.update({"tuning": {"reuse_memo_chars": 1000}})
        memo = FOUND.replace("公司确认了指引", "公司确认了指引" * 400)
    monkeypatch.setattr(engine.store, "advisory_research_memo", lambda advisory_id: memo)

    async def unexpected(*_):
        raise AssertionError("the decision model was asked")

    monkeypatch.setattr(engine.jev, "ask", unexpected)
    assert await engine.analyst._reuse_research("NVDA", articles, previous) == (None, {})
    assert skips == ([("research", reason)] if reason else [])
    assert decisions(engine, "research") == []


async def test_research_that_can_be_reused_is_asked_about_and_counts_no_skip(engine, monkeypatch):
    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"research": "shadow"}}})
    skips = counted(engine, monkeypatch)
    previous = earlier(engine, available=True)
    previous["context"]["research"]["memo_at"] = previous["created_at"]
    monkeypatch.setattr(engine.store, "advisory_research_memo", lambda advisory_id: FOUND)
    asked = []

    async def decide(use, state, questions):
        asked.append(use)
        return None

    monkeypatch.setattr(engine.jev, "ask", decide)
    articles = [{"title": "Nvidia: agency issues decision", "summary": "", "publisher": "Reuters"}]
    assert await engine.analyst._reuse_research("NVDA", articles, previous) == (None, {})
    assert asked == ["research"] and skips == []
    assert [row["outcome"] for row in decisions(engine, "research")] == ["unavailable"]


@pytest.mark.parametrize(("trigger", "web"), [("news", True), ("news", False), ("manual", True)])
async def test_a_first_judgment_has_no_research_to_reuse(engine, monkeypatch, trigger, web):
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"research": "shadow"}}})
    story = await a_story(engine, "first", "Nvidia announces a new chip")
    skips = counted(engine, monkeypatch)
    await engine.analyst.analyse(
        engine.store.watch("NVDA"),
        trigger=trigger,
        news_ids=[story["id"]] if trigger == "news" else [],
        web_research=web,
        availability=engine.planner.availability(),
    )
    expected = [("research", "no_plan")] if trigger == "news" and web else []
    assert [skip for skip in skips if skip[0] == "research"] == expected
