"""Jev screens a complete story before any ordinary triage batches are formed."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import FakeLLM, article

from advisor import newsroom, prompts
from advisor.analytics.credibility import JEV_UNRELATED
from advisor.jev import Asked, Choice, Level
from advisor.newsroom import Newsroom, screen_verdict
from advisor.settings import Settings
from advisor.util import iso, utcnow


def focus_choice(focus, *, kind="unrelated"):
    probabilities = {
        "subject": focus / 2,
        "affected": focus / 2,
        "mention": 0.0,
        "commentary": 0.0,
        "unrelated": 0.0,
    }
    probabilities[kind] = 1.0 - focus
    top = max(probabilities, key=probabilities.__getitem__)
    return Choice(top, probabilities[top], 1.0, probabilities)


def answer(questions, focus=0.01, *, importance=1.0, kind="unrelated"):
    return Asked(
        {key: focus_choice(focus, kind=kind) for key in questions if key.startswith("relevant:")}
        | {
            # A "new" rating and neutral wording cannot overturn the relevance and importance verdict.
            "novelty": Choice("new", 1.0, 1.0, {"new": 1.0, "follow_up": 0.0, "rehash": 0.0}),
            "promotional": 0.01,
            "importance": Level(importance, 1.0),
        },
        10,
    )


class Decisions:
    def __init__(self):
        self.use_mode = "on"
        self.seen = []
        self.records = []
        self.answer = lambda state, questions: answer(questions)

    def mode(self, use):
        assert use == "screen"
        return self.use_mode

    async def ask(self, use, state, questions):
        assert use == "screen"
        self.seen.append((state, questions))
        await asyncio.sleep(0)
        return self.answer(state, questions)

    def record(self, use, outcome, *, asked=None, news_id=None):
        assert use == "screen"
        self.records.append((news_id, outcome, asked))


@pytest.fixture
def desk(store):
    for symbol, name in (("NVDA", "Nvidia"), ("AMD", "Advanced Micro Devices")):
        store.add_watch(symbol, name, None)
    return Newsroom(store, Settings(store), None, None, [], FakeLLM(), Decisions())


def payload(desk):
    return [item for prompt in desk._llm.prompts for item in json.loads(prompt.split("\n", 1)[1])]


def test_screen_requires_every_stock_at_most_point_two_and_importance_at_most_one_point_five():
    answers = {
        "relevant:NVDA": focus_choice(0.2),
        "relevant:AMD": focus_choice(0),
        "importance": Level(1.5, 1),
    }
    assert screen_verdict(answers, ["AMD", "NVDA"])
    assert not screen_verdict(answers, [])
    assert not screen_verdict(answers, ["AMD", "MISSING"])
    for value in (focus_choice(0.200001), focus_choice(-0.1), 0.01, None, Choice("mention", 1.0, 1.0, {})):
        assert not screen_verdict(answers | {"relevant:NVDA": value}, ["NVDA"])
    for value in (Level(1.50001, 1), Level(float("nan"), 1), 1.0, None):
        assert not screen_verdict(answers | {"importance": value}, ["NVDA"])


async def test_one_request_covers_whole_story_and_novelty_and_promotion_cannot_change_the_verdict(
    store, desk
):
    content = "正文" * 3050
    lead = store.add_news(
        article(
            "dance",
            "Dancers win a county talent show",
            tier=2,
            summary="County news",
            content=content,
            symbols=["NVDA", "OUTSIDE"],
            url="private-link",
        )
    )
    other = store.add_news(article("retold", "County competition", cluster_id=lead, symbols=["AMD", "NVDA"]))
    results = {row["id"]: row for row in await desk.triage()}
    assert set(results) == {lead, other} and not desk._llm.calls
    [(state, questions)] = desk._jev.seen
    assert state == {
        "companies": {"AMD": "Advanced Micro Devices", "NVDA": "Nvidia"},
        "publisher": "Reuters",
        "published_at": store.news(lead)["published_at"],
        "title": "Dancers win a county talent show",
        "summary": "County news",
        "content": content[:6000],
    }
    assert {name: question["type"] for name, question in questions.items()} == {
        "relevant:AMD": "choice",
        "relevant:NVDA": "choice",
        "novelty": "choice",
        "promotional": "noul",
        "importance": "score",
    }
    assert set(questions["relevant:AMD"]["criteria"]) == {
        "subject",
        "affected",
        "mention",
        "commentary",
        "unrelated",
    }
    assert set(questions["novelty"]["criteria"]) == {"new", "follow_up", "rehash"}
    assert len(questions["importance"]["criteria"]) == 5
    assert desk._jev.records == [(lead, "applied", answer(questions))]
    for news_id in (lead, other):
        saved = store.news(news_id)
        assert saved["status"] == "noise" and saved["flags"] == [JEV_UNRELATED]
        assert saved["importance"] is saved["sentiment"] is None
        assert saved["summary_zh"] == saved["event_type"] == ""


@pytest.mark.parametrize("probability", [0.21, 0.99])
async def test_one_relevant_or_uncertain_stock_passes_the_story_to_the_model(store, desk, probability):
    lead = store.add_news(article("one", "Council announces its decision", tier=2))
    other = store.add_news(article("two", "Electricity costs rise", cluster_id=lead, symbols=["AMD"]))

    def relevant(state, questions):
        asked = answer(questions)
        asked.answers["relevant:AMD"] = focus_choice(probability)
        asked.answers.update(
            novelty=Choice("rehash", 1.0, 1.0, {"new": 0.0, "follow_up": 0.0, "rehash": 1.0}),
            promotional=1.0,
            importance=Level(0, 1),
        )
        return asked

    desk._jev.answer = relevant
    assert {row["id"] for row in await desk.triage()} == {lead, other}
    assert desk._llm.calls == ["triage"] and len(payload(desk)) == 1
    assert all(store.news(i)["status"] == "triaged" for i in (lead, other))
    [(news_id, outcome, asked)] = desk._jev.records
    assert (news_id, outcome) == (lead, "passed") and asked.answers["relevant:AMD"] == focus_choice(
        probability
    )


async def test_importance_above_cutoff_passes_to_the_model_even_if_the_stock_is_only_commentary(store, desk):
    news_id = store.add_news(article("comment", "Someone has an opinion on Nvidia"))
    desk._jev.answer = lambda state, questions: answer(questions, importance=1.88, kind="commentary")
    assert (await desk.triage())[0]["status"] == "triaged"
    assert desk._llm.calls == ["triage"]
    [(recorded_id, outcome, asked)] = desk._jev.records
    assert (recorded_id, outcome) == (news_id, "passed")
    assert asked.answers["relevant:NVDA"].choice == "commentary"


async def test_screen_reads_story_members_beyond_the_pending_page(store, desk):
    desk._settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 1}})
    lead = store.add_news(article("lead", "Council announces its decision"))
    older = store.add_news(
        article(
            "older",
            "Electricity costs rise",
            cluster_id=lead,
            symbols=["AMD"],
            published_at=iso(utcnow() - timedelta(hours=3)),
        )
    )
    for i in range(5):
        store.add_news(article(f"filler-{i}", f"Filler {i}", published_at=iso(utcnow() - timedelta(hours=2))))

    await desk.triage()
    assert all(store.news(i)["status"] == "noise" for i in (lead, older))
    state = next(state for state, _ in desk._jev.seen if state["title"] == "Council announces its decision")
    assert set(state["companies"]) == {"AMD", "NVDA"}
    assert len(desk._jev.seen) == 2


@pytest.mark.parametrize("mode,outcome", [("shadow", "shadow"), ("off", None)])
async def test_shadow_records_without_applying_and_off_never_asks(store, desk, mode, outcome):
    desk._jev.use_mode = mode
    news_id = store.add_news(article("concert", "Concert announced"))
    assert (await desk.triage())[0]["status"] == "triaged"
    assert desk._llm.calls == ["triage"] and store.news(news_id)["flags"] == []
    assert [(i, recorded) for i, recorded, _ in desk._jev.records] == (
        [(news_id, outcome)] if outcome else []
    )


async def test_unavailable_falls_back_and_backs_off_for_thirty_seconds(store, desk, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(newsroom, "time", SimpleNamespace(monotonic=lambda: clock.now))
    desk._jev.answer = lambda state, questions: None
    first = store.add_news(article("a", "Concert announced"))
    assert (await desk.triage())[0]["status"] == "triaged"
    assert desk._jev.records == [(first, "unavailable", None)]
    clock.now += 29
    store.add_news(article("b", "Opera announced"))
    assert (await desk.triage())[0]["status"] == "triaged"
    assert len(desk._jev.seen) == 1

    clock.now += 1
    desk._jev.answer = lambda state, questions: answer(questions)
    store.add_news(article("c", "Exhibition announced"))
    assert (await desk.triage())[0]["status"] == "noise"
    assert len(desk._jev.seen) == 2 and desk._llm.calls == ["triage"] * 2


async def test_round_deadline_passes_slow_requests_on_without_waiting_for_cancellation(
    store, desk, monkeypatch
):
    monkeypatch.setattr(newsroom, "SCREEN_SECONDS", 0.02)
    release = asyncio.Event()
    cleaned = asyncio.Event()
    original = desk._jev.ask

    async def delay(use, state, questions):
        suggested = await original(use, state, questions)
        if state["title"] == "Fast":
            return suggested
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()  # cancellation itself need not be immediate
        finally:
            cleaned.set()
        return suggested

    desk._jev.ask = delay
    fast = store.add_news(article("fast", "Fast"))
    slow = store.add_news(article("slow", "Slow"))
    try:
        result = await asyncio.wait_for(desk.triage(), timeout=1.0)
        assert {row["id"]: row["status"] for row in result} == {fast: "noise", slow: "triaged"}
        assert not cleaned.is_set()
        assert [item["title"] for item in payload(desk)] == ["Slow"]
        assert {(i, outcome) for i, outcome, _ in desk._jev.records} == {
            (fast, "applied"),
            (slow, "unavailable"),
        }
    finally:
        release.set()
        await asyncio.wait_for(cleaned.wait(), timeout=1.0)
    assert len(desk._jev.records) == 2  # a late answer may never apply or record again


async def test_screening_then_repacking_twenty_stories_only_calls_the_model_once(store, desk):
    for i in range(20):
        store.add_news(article(str(i), f"{'Local' if i % 2 else 'Company'} story {i}"))
    desk._jev.answer = lambda state, questions: answer(
        questions, focus=0.01 if state["title"].startswith("Local") else 0.8
    )
    results = await desk.triage()
    assert len(results) == 20 and len(desk._jev.seen) == 20
    assert sum(row["status"] == "noise" for row in results) == 10
    assert desk._llm.calls == ["triage"] and len(payload(desk)) == 10


async def test_active_screening_requests_at_most_twice_the_ordinary_round_size(store, desk):
    for i in range(75):
        store.add_news(article(str(i), f"Local story {i}"))
    assert len(await desk.triage()) == len(desk._jev.seen) == 72
    assert not desk._llm.calls
    assert len(await desk.triage()) == 3 and len(desk._jev.records) == 75


@pytest.mark.parametrize("changed", ["links", "body", "status", "new_member"])
async def test_membership_or_member_changes_during_screening_defer_the_whole_story(store, desk, changed):
    lead = store.add_news(article("lead", "Council votes", tier=2))
    member = store.add_news(article("member", "Power rates approved", cluster_id=lead))

    def while_in_flight(state, questions):
        if changed == "links":
            store.link_news_symbols("member", ["AMD"])
        elif changed == "body":
            store.set_news_content(member, "The full body arrived while Jev was reading.")
        elif changed == "status":
            store.set_news_status([member], "archived")
        else:
            store.add_news(article("new source", "Rates change", cluster_id=lead, symbols=["AMD"]))
        return answer(questions)

    desk._jev.answer = while_in_flight
    assert await desk.triage() == [] and not desk._llm.calls
    assert store.news(lead)["status"] == "new"
    assert store.news(member)["status"] == ("archived" if changed == "status" else "new")
    assert [(i, outcome) for i, outcome, _ in desk._jev.records] == [(lead, "passed")]


@pytest.mark.parametrize("changed", ["links", "body"])
def test_new_stock_or_body_reopens_jev_noise(store, changed):
    signals = []
    store.on_triage_reopened = lambda: signals.append("triage")
    news_id = store.add_news(article("reopen", "A news story", status="noise", flags=[JEV_UNRELATED]))
    if changed == "links":
        store.link_news_symbols("reopen", ["AMD"])
    else:
        store.set_news_content(news_id, "New evidence in the body")
    saved = store.news(news_id)
    assert saved["status"] == "new" and saved["flags"] == []
    assert signals == ["triage"]


async def test_sec_unknown_company_and_custom_prompt_bypass_jev(store, desk):
    store.add_watch("OTHER", "", None)
    store.add_watch("TICKER", "Ticker", None)
    sec = store.add_news(article("sec", "SEC results filing", source="sec", status="triaged", importance=90))
    unnamed = store.add_news(article("unnamed", "Export plan", symbols=["NVDA", "OTHER"]))
    placeholder = store.add_news(article("placeholder", "Retold plan", symbols=["TICKER"]))
    about_filing = store.add_news(article("about", "Article about the filing", cluster_id=sec))
    assert {row["id"] for row in await desk.triage()} == {unnamed, placeholder, about_filing}
    assert desk._jev.seen == [] and desk._llm.calls == ["triage"]
    assert store.news(sec)["importance"] == 90

    custom = store.add_news(article("custom", "Concert announced"))
    desk._settings.update({"prompts": {"triage": prompts.revised("triage", "Cover local arts")}})
    assert [row["id"] for row in await desk.triage()] == [custom]
    assert desk._jev.seen == [] and desk._llm.calls == ["triage"] * 2


async def test_absent_llm_walks_publication_cursor_and_does_not_reask_recent_passes(store, desk):
    desk._settings.update({"tuning": {"triage_batch": 1, "triage_lanes": 1}})
    desk._llm.ready = False
    desk._jev.answer = lambda state, questions: answer(
        questions, focus=0.01 if state["title"] == "Arts" else 0.3
    )
    same_time = iso(utcnow())
    ids = [
        store.add_news(article(title, title, published_at=same_time)) for title in ("Arts", "Export", "Tax")
    ]
    assert await desk.triage() == []
    assert [row["id"] for row in await desk.triage()] == [ids[0]]
    assert await desk.triage() == [] and len(desk._jev.seen) == 3
    assert [store.news(k)["status"] for k in ids] == ["noise", "new", "new"]
    desk._llm.ready = True
    assert {row["id"] for _ in range(2) for row in await desk.triage()} == set(ids[1:])
    assert len(desk._jev.seen) == 3
