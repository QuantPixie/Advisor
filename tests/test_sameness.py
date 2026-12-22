"""Real queue and SQLite state, with closed-choice answers supplied locally."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest
from conftest import answered, article
from test_service import a_plan_for
from test_service import engine as engine

from advisor.jev import Asked, Choice
from advisor.sameness import CANDIDATE_LIMIT, MATCH_BATCH
from advisor.util import iso, parse_iso, utcnow


def reply(question, option, probability=0.98):
    return Asked({question: Choice(option, probability, 0.95, {option: probability})}, 5)


class FakeJev:
    def __init__(self, answers=(), mode="on"):
        self.answers = iter(answers)
        self.active = mode
        self.requests = []
        self.records = []

    def mode(self, use):
        return self.active if use == "same_story" else "off"

    async def ask(self, use, state, questions):
        self.requests.append((use, state, questions))
        return next(self.answers)

    def record(self, use, outcome, **facts):
        self.records.append((use, outcome, facts))


def fake(engine, *answers, mode="on"):
    client = FakeJev(answers, mode)
    engine.jev = engine.planner._jev = client
    return client


def news(engine, uid, title, **fields):
    item = article(
        uid,
        title,
        **(
            {
                "status": "triaged",
                "published_at": iso(utcnow()),
                "importance": 80,
                "summary": "原始摘要",
                "summary_zh": "中文摘要",
            }
            | fields
        ),
    )
    news_id = engine.store.add_news(item)
    if "plan_note" in fields:
        engine.store.weigh_news([news_id], fields["plan_note"])
    return answered(engine.store, news_id)


def job(*reports, trigger="news"):
    return {"trigger": trigger, "news_ids": [row["id"] for row in reports], "uncapped": False, "note": ""}


def links(engine):
    return engine.store.query("SELECT * FROM story_links ORDER BY news_id, symbol")


async def test_a_retelling_with_no_new_fact_is_not_analysed_again(engine, monkeypatch):
    await a_plan_for(engine)
    before = news(engine, "heard", "Nvidia CEO testifies before Congress", status="analyzed")
    repeated = news(engine, "retold", "黄仁勋在美国国会介绍芯片行业", content="甲" * 5_000)
    member = news(engine, "retold-twice", "英伟达 CEO 就芯片作证", cluster_id=repeated["cluster_id"])
    jev = fake(engine, reply("match", "1", 0.8), reply("relation", "restatement", 0.9))
    events = []
    monkeypatch.setattr(engine.hub, "publish", lambda kind, payload: events.append((kind, payload)))
    engine.llm.calls.clear()
    await engine._analyse("NVDA", job(repeated, member))
    assert not engine.llm.calls
    for row in (repeated, member):
        saved = engine.store.news(row["id"])
        assert saved["status"] == "weighed"
        assert (
            saved["plan_note"]
            == "与已经处理过的《Nvidia CEO testifies before Congress》是同一件事，没有新的事实。"
        )
    (link,) = links(engine)
    assert (link["news_id"], link["earlier_id"], link["relation"], link["applied"]) == (
        repeated["id"],
        before["id"],
        "restatement",
        1,
    )
    assert ("news", {"count": 2}) in events
    assert engine.store.activity(limit=1)[0]["message"] == "NVDA：2 条报道是已处理消息的复述，不再重复研判"
    assert jev.requests[0][1]["new_report"]["content"] == "甲" * 4_000
    [(use, outcome, facts)] = jev.records
    assert (use, outcome, facts["news_id"], facts["symbol"]) == (
        "same_story",
        "applied",
        repeated["id"],
        "NVDA",
    )


async def test_a_result_is_a_development_and_prior_handling_goes_to_the_gate(engine):
    await a_plan_for(engine)
    preview = news(engine, "preview", "Nvidia chief scheduled to testify")
    engine.store.weigh_news([preview["id"]], "尚未举行")
    answered(engine.store, preview["id"])
    news(engine, "preview-translation", "国会下周举行听证会", cluster_id=preview["cluster_id"])
    result = news(engine, "result", "Hearing reveals new export license terms")
    jev = fake(engine, reply("match", "1"), reply("relation", "development"))
    pending = job(result)
    assert await engine._called_for("NVDA", pending)
    expected = [
        {
            "title": result["title"],
            "earlier": preview["title"],
            "earlier_handled": "weighed",
            "earlier_note": "尚未举行",
        }
    ]
    assert json.loads(engine.llm.prompts[-1].split("\n", 1)[1])["earlier_coverage"] == expected
    assert pending["continues"] == expected and pending["news_ids"] == [result["id"]]
    assert links(engine)[0]["relation"] == "development"
    assert links(engine)[0]["applied"] == 1 and jev.records[0][1] == "passed"
    assert len(jev.requests[1][1]["earlier_coverage"]) == 2


@pytest.mark.parametrize(
    ("answer1", "answer2", "outcome", "requests"),
    [
        (reply("match", "1", 0.599), None, "passed", 1),
        (reply("match", "none"), None, "passed", 1),
        (reply("match", "1"), reply("relation", "restatement", 0.899), "passed", 2),
        (reply("match", "1"), reply("relation", "different"), "passed", 2),
        (None, None, "unavailable", 1),
        (reply("match", "1"), None, "unavailable", 2),
    ],
)
async def test_weak_different_or_unanswered_comparisons_leave_the_gate_in_charge(
    engine, answer1, answer2, outcome, requests
):
    await a_plan_for(engine)
    news(engine, "earlier", "Washington schedules chip trade hearing", status="analyzed")
    fresh = news(engine, "fresh", "Legislators press Nvidia on exports")
    jev = fake(engine, answer1, answer2)
    engine.llm.calls.clear()
    pending = job(fresh)
    assert await engine._called_for("NVDA", pending)
    assert engine.llm.calls == ["gate"] and pending == job(fresh)
    assert not links(engine)
    assert len(jev.requests) == requests and jev.records[0][1] == outcome
    assert jev.records[0][2]["asked"] == (answer2 or answer1)


@pytest.mark.parametrize("relation", ["restatement", "development"])
async def test_shadow_records_the_relationship_without_changing_news_or_job(engine, relation):
    await a_plan_for(engine)
    news(engine, "earlier", "Washington schedules chip trade hearing", status="analyzed")
    fresh = news(engine, "fresh", "Legislators press Nvidia on exports")
    jev = fake(engine, reply("match", "1"), reply("relation", relation), mode="shadow")
    pending = job(fresh)
    assert await engine._called_for("NVDA", pending)
    assert pending == job(fresh) and engine.store.news(fresh["id"]) == fresh
    assert (links(engine)[0]["relation"], links(engine)[0]["applied"]) == (relation, 0)
    assert jev.records[0][1] == ("shadow" if relation == "restatement" else "passed")
    assert "earlier_coverage" not in json.loads(engine.llm.prompts[-1].split("\n", 1)[1])


async def test_candidates_exclude_outside_72_hours_and_weighed_under_an_old_plan(engine):
    plan, _, _ = await a_plan_for(engine)
    latest = parse_iso(plan["created_at"])
    eligible = news(
        engine,
        "old-analyzed",
        "Already analyzed",
        status="analyzed",
        published_at=iso(latest - timedelta(hours=70)),
    )
    news(
        engine,
        "too-old",
        "Outside the window",
        status="analyzed",
        published_at=iso(latest - timedelta(hours=73)),
    )
    news(
        engine,
        "old-weighed",
        "Weighed under the old plan",
        status="weighed",
        published_at=iso(latest - timedelta(seconds=1)),
    )
    current = news(
        engine, "now-weighed", "Weighed against this plan", status="weighed", published_at=iso(latest)
    )
    retold = news(engine, "linked", "Handled as a retelling", status="weighed", published_at=iso(latest))
    engine.store.save_story_link(retold["id"], "NVDA", eligible["id"], "restatement", True)
    fresh = news(engine, "fresh", "Legislators press Nvidia on exports")
    jev = fake(engine, reply("match", "none"))
    assert await engine._called_for("NVDA", job(fresh))
    candidates = list(jev.requests[0][1]["earlier_reports"].values())
    assert [item["title"] for item in candidates] == [current["title"], eligible["title"]]


async def test_a_report_is_compared_only_with_what_this_stock_has_been_through(engine):
    await a_plan_for(engine)
    both, reason = ["NVDA", "AMD"], "与它的计划无关。"
    theirs = news(engine, "theirs", "AMD chief testifies", symbols=both)
    engine.store.weigh_news([theirs["id"]], reason)
    answered(engine.store, theirs["id"], "AMD")
    ours = news(engine, "ours", "Chip hearing opens", symbols=both, status="weighed", plan_note=reason)
    jev = fake(engine, reply("match", "1"), reply("relation", "development"))
    pending = job(news(engine, "fresh", "Legislators press Nvidia on exports"))
    assert await engine._called_for("NVDA", pending)
    assert [r["title"] for r in jev.requests[0][1]["earlier_reports"].values()] == [ours["title"]]
    (before,) = pending["continues"]
    assert (before["earlier_handled"], before["earlier_note"]) == ("weighed", reason)


async def test_only_90_candidates_are_sent_in_parallel_batches_and_highest_match_wins(engine, monkeypatch):
    await a_plan_for(engine)
    now = utcnow()
    candidates = [
        news(
            engine,
            f"old-{i}",
            f"Earlier headline {i}",
            status="analyzed",
            published_at=iso(now - timedelta(minutes=i)),
        )
        for i in range(1, CANDIDATE_LIMIT + 3)
    ]
    fresh = news(engine, "fresh", "Legislators press Nvidia on exports")
    jev = fake(engine)
    arrived = asyncio.Event()
    batches = 0

    async def answer(use, state, questions):
        nonlocal batches
        if "relation" in questions:
            assert state["earlier_coverage"][0]["title"] == candidates[MATCH_BATCH]["title"]
            return reply("relation", "restatement")
        reports = state["earlier_reports"]
        assert len(reports) == MATCH_BATCH and len(questions["match"]["criteria"]) == 16
        first_title = reports["1"]["title"]
        batch_number = batches
        batches += 1
        if batches == CANDIDATE_LIMIT // MATCH_BATCH:
            arrived.set()
        await arrived.wait()  # a serial implementation cannot reach the second stage
        assert int(first_title.split()[-1]) <= CANDIDATE_LIMIT
        return reply("match", "1", 0.98 if batch_number == 1 else 0.82)

    monkeypatch.setattr(jev, "ask", answer)
    assert not await engine._called_for("NVDA", job(fresh))
    assert batches == 6 and links(engine)[0]["earlier_id"] == candidates[MATCH_BATCH]["id"]


def test_one_event_told_by_several_earlier_reports_still_matches_the_likeliest_of_them():
    """The rule: numbered reports count together, because outlets retelling one event split the answer."""
    from advisor.sameness import match_verdict

    split = Choice("1", 0.45, 0.5, {"1": 0.45, "2": 0.35, "none": 0.2})
    assert match_verdict({"match": split}, [11, 12]) == (pytest.approx(0.8), 11)
    undecided = Choice("none", 0.5, 0.5, {"1": 0.3, "2": 0.2, "none": 0.5})
    assert match_verdict({"match": undecided}, [11, 12]) is None


@pytest.mark.parametrize("also_retells", [False, True])
async def test_a_shared_article_is_weighed_only_after_all_watched_stocks_call_it_a_retelling(
    engine, also_retells
):
    advisory, _, _ = await a_plan_for(engine)
    engine.store.add_watch("AMD", "AMD", None)
    engine.store.add_advisory(advisory | {"symbol": "AMD"})
    earlier = news(
        engine, "earlier", "Chipmakers testify before Congress", status="analyzed", symbols=["NVDA", "AMD"]
    )
    first = news(engine, "shared", "芯片巨头参加产业听证会", symbols=["NVDA", "AMD", "INTC"])
    amd_reply = "restatement" if also_retells else "different"
    fake(
        engine,
        reply("match", "1"),
        reply("relation", "restatement"),
        reply("match", "1"),
        reply("relation", amd_reply),
    )
    assert not await engine._called_for("NVDA", job(first))
    assert engine.store.news(first["id"])["status"] == "triaged"
    (said,) = engine.store.answers([first["id"]])[first["id"]]
    assert (said["symbol"], said["state"]) == ("NVDA", "left") and earlier["title"] in said["note"]
    engine._consider(engine.store.news(first["id"]))
    assert set(engine._queue) == {"AMD"}
    assert await engine._called_for("AMD", engine._queue.pop("AMD")) is not also_retells
    assert engine.store.news(first["id"])["status"] == ("weighed" if also_retells else "triaged")
    assert {row["symbol"] for row in links(engine)} == ({"NVDA", "AMD"} if also_retells else {"NVDA"})
    assert all(row["earlier_id"] == earlier["id"] for row in links(engine))
    engine.remove_symbol("NVDA")
    assert all(row["symbol"] != "NVDA" for row in links(engine))


@pytest.mark.parametrize("why", ["important", "sec", "custom", "no_advisory", "not_news", "off"])
async def test_protected_or_non_news_jobs_never_ask_about_restatements(engine, why):
    if why != "no_advisory":
        await a_plan_for(engine)
    else:
        engine.store.add_watch("NVDA", "NVDA", None)
    if why == "custom":
        engine.settings.update({"prompts": {"gate": {"text": "使用我自己的规则"}}})
    news(engine, "earlier", "Earlier coverage", status="analyzed")
    fresh = news(
        engine,
        "fresh",
        "Chip company update",
        importance=85 if why == "important" else 80,
        source="sec" if why == "sec" else "google_news",
    )
    jev = fake(engine, mode="off" if why == "off" else "on")
    assert await engine._called_for("NVDA", job(fresh, trigger="manual" if why == "not_news" else "news"))
    assert not jev.requests and not jev.records and not links(engine)


async def test_only_the_restated_stories_are_removed_from_a_mixed_job(engine):
    await a_plan_for(engine)
    news(engine, "earlier", "Home market approval announced", status="analyzed")
    repeated = news(
        engine, "repeat", "Regulator approves merger", published_at=iso(utcnow() - timedelta(seconds=10))
    )
    fresh = news(engine, "truly-new", "New corporate partnership disclosed")
    fake(engine, reply("match", "none"), reply("match", "1"), reply("relation", "restatement"))
    pending = job(repeated, fresh)
    assert await engine._called_for("NVDA", pending)
    assert pending["news_ids"] == [fresh["id"]]
    material = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert [row["title"] for row in material["news"]] == [fresh["title"]]
    assert engine.store.news(repeated["id"])["status"] == "weighed"


async def test_what_another_question_found_to_be_a_retelling_is_left_out_with_a_reason(engine):
    await a_plan_for(engine)
    earlier = news(engine, "earlier", "Home market approval announced", status="analyzed")
    repeated = news(engine, "repeat", "Regulator approves merger")
    engine.store.save_story_link(repeated["id"], "NVDA", earlier["id"], "restatement", True)
    jev = fake(engine)
    assert not await engine._called_for("NVDA", job(repeated)) and not jev.requests
    said = {"symbol": "NVDA", "state": "left", "note": "是已处理消息的复述。"}
    assert engine.store.answers([repeated["id"]]) == {repeated["id"]: [said]}


async def test_the_job_timeout_discards_retellings_even_if_one_story_already_finished(engine, monkeypatch):
    await a_plan_for(engine)
    news(engine, "earlier", "Home market approval announced", status="analyzed")
    first = news(engine, "first", "Regulator approves merger")
    second = news(
        engine, "second", "Corporation forms partnership", published_at=iso(utcnow() - timedelta(seconds=10))
    )
    jev = fake(engine)
    matched = reply("match", "1")
    turns = iter([matched, reply("relation", "restatement"), matched])

    async def stall_last(*_):
        given = next(turns, None)
        if given is None:
            await asyncio.Event().wait()
        return given

    monkeypatch.setattr("advisor.sameness.CHECK_SECONDS", 0.05)
    monkeypatch.setattr(jev, "ask", stall_last)
    pending = job(first, second)
    assert await engine._called_for("NVDA", pending)
    assert pending == job(first, second) and not links(engine)
    assert {(outcome, data["news_id"]) for _, outcome, data in jev.records} == {
        ("passed", first["id"]),
        ("unavailable", second["id"]),
    }
    assert jev.records[-1][2]["asked"] == matched
