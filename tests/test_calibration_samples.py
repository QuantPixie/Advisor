"""Point-in-time replay with real SQLite records and local, deterministic answers."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import article

from advisor import newsroom, sameness
from advisor.analytics.credibility import JEV_UNRELATED
from advisor.calibration_samples import build, predict
from advisor.jev import Asked, Choice, Level
from advisor.util import iso

NOW = datetime(2026, 12, 12, 18, tzinfo=UTC)


@pytest.fixture
def history(store, monkeypatch):
    store.add_watch("NVDA", "NVIDIA", None)
    store.add_watch("AMD", "Advanced Micro Devices", None)

    def add(name, hours=1, **fields):
        moment = NOW - timedelta(hours=hours)
        monkeypatch.setattr("advisor.store.utcnow", lambda: moment)
        opts = {"status": "triaged", "importance": 70, "published_at": iso(moment)} | fields
        return store.add_news(article(name, name, **opts))

    return add


def plan(store, hours, *, news=(), events=(), memo="", log=None):
    return store.add_advisory(
        {
            "symbol": "NVDA",
            "created_at": iso(NOW - timedelta(hours=hours)),
            "trigger": "news",
            "news_ids": list(news),
            "stance": "buy",
            "conviction": 50,
            "importance": 70,
            "headline": "private headline",
            "analysis": {
                "plan": {"stop": None, "checkpoints": list(events)},
                "research": [{"claim": "analyst context", "quote": "private quote"}],
            },
            "context": {"account": "private account", "research": log or {}},
            "research_memo": memo,
        }
    )


def answer(name, value, probability=0.95):
    return Asked({name: Choice(value, probability, 0.9, {value: probability})}, 10)


async def unavailable(*_):
    return None


async def test_screen_requires_standard_triage_and_one_scored_version_per_story(store, history):
    store.save_settings("analysis", {"deep_threshold": 70})
    first = history("chip supply", importance=69, content="visible")
    history("later copy", 0.5, cluster_id=first, symbols=["AMD"])
    history("price update", importance=70)
    history("commentary", importance=15, status="noise")
    history("Shareholder Alert", importance=5, status="noise")
    history("old noise rule", importance=5, status="noise", flags=["old rule"])
    history("screened", importance=None, status="noise", flags=[JEV_UNRELATED])
    history("unused", status="archived")
    history("filing", source="sec")
    history("delayed publication", published_at=iso(NOW))
    history("old", 24 * 8)
    old = history("revised", 24 * 40)
    store.execute("PRAGMA query_only=ON")
    cases = build(store, "screen", 7, NOW)
    assert {case.title: case.reference for case in cases} == {
        "NVDA · chip supply": True,
        "NVDA · price update": False,
        "NVDA · commentary": True,
    }
    assert len(build(store, "screen", 30, NOW)) == 4
    assert len(build(store, "screen", 90, NOW)) == len(build(store, "screen", 0, NOW)) == 5
    assert build(store, "screen", 7, NOW, 2) == build(store, "screen", 7, NOW, 2)
    case = next(c for c in cases if "chip" in c.title)
    assert case.calls == 1 and case.tokens > 0
    assert "later copy" not in case.detail

    async def ask(state, questions):
        assert (state, questions) == newsroom.screen_request(
            store.news(first), [store.news(first)], {"NVDA": "NVIDIA"}
        )
        return Asked(
            {
                "importance": Level(1.45, 0.99),
                "relevant:NVDA": Choice("other", 0.7, 0.9, {"subject": 0.25, "affected": 0.05}),
            },
            1,
        )

    assert (await predict(case, ask, {"max_focus": 0.4})).action is True
    assert (await predict(case, ask, {})).action is False
    assert (await predict(case, unavailable, {})).action is None
    assert store.news(old)["status"] == "triaged"


def test_late_body_is_not_backdated_to_original_receipt(store, history, monkeypatch):
    news_id = history("first report", 24 * 20)
    assert not build(store, "screen", 7, NOW)
    monkeypatch.setattr("advisor.store.utcnow", lambda: NOW)
    store.set_news_content(news_id, "late body")
    assert not build(store, "screen", 7, NOW)
    store.save_triage(
        news_id, dict(status="triaged", importance=60, sentiment=0, event_type="", summary_zh="", flags=[])
    )
    assert not build(store, "screen", 30, NOW - timedelta(seconds=1))
    (case,) = build(store, "screen", 7, NOW)
    assert case.at == iso(NOW)
    assert "late body" in case.detail


async def test_expedite_uses_preceding_plan_and_separates_observations(store, history):
    plan(store, 6, events=[{"id": "c1"}])
    history("new terms", 5)
    prior = plan(store, 4)
    history("agreement", 3)
    history("late copy", 3, published_at=iso(NOW - timedelta(hours=4)))
    plan(store, 2, events=[{"id": "c2"}])
    history("next terms", 1)
    cases = build(store, "expedite", 7, NOW)
    assert [case.observation for case in cases] == [True, False, True]
    assert all(case.reference is None for case in cases)
    (case,) = build(store, "expedite", 7, NOW, 1)
    assert "agreement" in case.title and "private" not in case.detail

    async def ask(state, questions):
        assert state["last_review_at"] == store.advisory(prior)["created_at"]
        assert set(state) == {"symbol", "last_review_at", "reports"}
        return answer("expedite", "review")

    assert (await predict(case, ask, {})).action is True
    assert (await predict(case, ask, {"min_probability": 0.99})).action is False
    assert (await predict(case, unavailable, {})).action is None


async def test_research_requires_original_clock_and_complete_sanitized_evidence(store, history):
    log = {"available": True, "memo_at": iso(NOW - timedelta(hours=8))}
    finding = {
        "source": "SEC",
        "claim": "first claim",
        "url": "https://example.org",
        "quote": "private quote",
    }
    memo = json.dumps({"findings": [finding], "unverified": ["open question"]})
    plan(store, 5, memo=memo, log=log)
    history("stock split", 2, summary="new ratio")
    history("after expiry", 1)
    plan(store, 0, memo=memo.replace("first claim", "future claim"), log=log)
    (case,) = build(store, "research", 7, NOW)
    assert all(s in case.detail for s in ("first claim", "open question", "analyst context", "new ratio"))
    assert "private" not in case.detail and "future" not in case.detail
    assert case.reference is None

    async def ask(state, questions):
        assert set(state) == {"trigger_news", "memo_at", "prior_evidence", "prior_evidence_omitted"}
        assert "private" not in json.dumps(state)
        return answer("coverage", "covered")

    assert (await predict(case, ask, {})).action is True
    assert (await predict(case, ask, {"covered_min": 0.99})).action is False
    store.save_settings("tuning", {"reuse_hours": 7})
    assert len(build(store, "research", 7, NOW)) == 2
    store.save_settings("tuning", {"reuse_hours": 5})
    assert not build(store, "research", 7, NOW)


@pytest.mark.parametrize("reason", ["interrupted", "too_long", "exhausted", "unavailable"])
def test_research_has_no_partial_evidence_or_fallback_to_an_older_memo(store, history, reason):
    log = {"available": True, "memo_at": iso(NOW - timedelta(hours=5))}
    finding = {"source": "SEC", "claim": "claim", "url": "https://example.org"}
    memo = json.dumps({"findings": [finding], "unverified": []})
    plan(store, 4, memo=memo, log=log)
    if reason == "interrupted":
        memo = "partial search"
    elif reason == "too_long":
        store.save_settings("tuning", {"reuse_memo_chars": 1000})
        memo = memo.replace('"claim": "claim"', '"claim": "' + "a" * 1000 + '"')
    elif reason == "exhausted":
        store.save_settings("tuning", {"reuse_chain": 1})
        log.update(reuse_chain=1, reused_from=1)
    else:
        log["available"] = False
    plan(store, 3, memo=memo, log=log)
    history("announcement")
    assert not build(store, "research", 7, NOW)


async def test_same_story_must_compare_the_winner_of_all_historical_batches(store, history):
    old = [history(f"earlier {i}", hours=4 + i, importance=35, status="analyzed") for i in range(16)]
    history("old context", 3, cluster_id=old[-1], importance=35)
    history("future context", 0.5, cluster_id=old[-1], importance=35)
    old.append(history("too old", 74, importance=35))
    plan(store, 2, news=old)
    history("no evidence when weighed", 1.75, status="weighed", importance=35)
    after = history("not handled yet", 1.5, status="analyzed", importance=35)
    history("new report", 1, summary_zh="原始摘要" * 110)
    history("major event", 1, importance=85)
    history("SEC", 1, source="sec")
    plan(store, 0.5, news=[after])
    store.execute("PRAGMA query_only=ON")
    (case,) = build(store, "same_story", 7, NOW)
    assert case.calls == 3 and case.reference is None and "earlier" not in case.detail
    seen = []

    async def ask(state, questions):
        seen.append(state)
        if "match" in questions:
            return answer("match", "1", 0.65 if len(seen) == 1 else 0.97)
        return answer("relation", "restatement", 0.95)

    result = await predict(case, ask, {})
    assert result.action is True and result.reference is None
    assert "earlier 15" in result.detail and "old context" in result.detail
    assert "earlier 0" not in result.detail
    assert len(seen) == case.calls
    assert seen[2]["new_report"] == seen[0]["new_report"]
    assert not any(s in json.dumps(seen) for s in ("future", "too old", "not handled", "no evidence"))
    assert (await predict(case, ask, {"restatement_min": 0.99})).action is False

    async def miss(*_):
        return answer("match", "none")

    missed = await predict(case, miss, {})
    assert missed.action is False and not missed.detail
    assert (await predict(case, unavailable, {})).action is None


async def test_same_story_link_is_evidence_of_prior_handling_only(store, history):
    plan(store, 6)
    old = history("handled", 5, status="weighed", importance=35)
    linked = history("linked", 4, importance=35)
    store.save_story_link(linked, "NVDA", old, "restatement", True)
    history("trigger", 2)
    (case,) = build(store, "same_story", 7, NOW)
    assert case.calls == 2 and case.reference is None

    async def ask(state, questions):
        if "match" in questions:
            assert len(state["earlier_reports"]) == 1
            return answer("match", "1")
        return None

    assert (await predict(case, ask, {})).action is None
    assert case.calls <= sameness.CANDIDATE_LIMIT // sameness.MATCH_BATCH + 1


def test_screen_stratifies_the_whole_period_without_showing_labels(store, history):
    for i in range(13):
        history(f"ordinary {i}", 15 * 24, importance=25)
    for i in range(10):
        history(f"material {i}", importance=65)
    cases = build(store, "screen", 30, NOW, 10)
    assert len(cases) == 10 and sum(c.reference is False for c in cases) == 6
    assert len({c.key for c in cases}) == 10
    assert all("importance" not in c.requests[0][0] for c in cases)
    assert len(build(store, "screen", 7, NOW, 10)) == 10
    assert len(build(store, "screen", 30, NOW, 20)) == 20


def test_expedite_requires_every_checkpoint_settled_before_publication(store, history):
    previous = plan(store, 9, events=[{"id": "c1"}])
    store.mark_step(previous, "NVDA", "c1", status="done", settled_at=iso(NOW - timedelta(hours=8)))
    current = plan(store, 7, events=[{"id": "c1"}, {"id": "c2"}])
    store.mark_step(current, "NVDA", "c2", status="skipped", settled_at=iso(NOW - timedelta(hours=4)))
    # A backfilled report arrived after both settlements, but was published before the second one.
    history("late arrival", 1, published_at=iso(NOW - timedelta(hours=5)))
    history("at settlement", 4)
    history("after settlement", 3)
    assert all(c.observation for c in build(store, "expedite", 7, NOW))
    # A carried event retains the old timestamp, now explicitly matched under this plan's own id.
    prior = store.plan_states(previous)["c1"]
    store.carry_plan_states(current, "NVDA", {"c1": {"status": "done", "settled_at": prior["settled_at"]}})
    eligible = [c for c in build(store, "expedite", 7, NOW) if not c.observation]
    assert [c.title for c in eligible] == ["NVDA · after settlement"]
    assert "settled_at" not in json.dumps(eligible[0].requests)
    store.mark_step(current, "NVDA", "c1", status="waiting", settled_at=None)
    assert all(c.observation for c in build(store, "expedite", 7, NOW))


@pytest.mark.parametrize(
    ("events", "symbol", "step_id", "status", "stamp"),
    [
        ([{"id": "c1"}], "NVDA", "c1", "due", "2026-12-12T15:00:00Z"),
        ([{"id": "c1"}], "NVDA", "c1", "done", None),
        ([{"id": "c1"}], "NVDA", "c1", "done", "2026-12-12"),
        ([{"id": "c1"}], "NVDA", "c1", "done", "2026-12-01T99:00:00Z"),
        ([{"id": "c1"}], "NVDA", "c1", "done", "2026-12-12T17:10:00Z"),
        ([{"id": "c1"}], "AMD", "c1", "done", "2026-12-12T15:00:00Z"),
        ([{"id": "c1"}], "NVDA", "c2", "done", "2026-12-12T15:00:00Z"),
        ([{"id": "c1"}, {"id": "c1"}], "NVDA", "c1", "done", "2026-12-12T15:00:00Z"),
        ([{}], "NVDA", "c1", "done", "2026-12-12T15:00:00Z"),
        ([{"id": "b1"}], "NVDA", "b1", "done", "2026-12-12T15:00:00Z"),
        ([{"id": ""}], "NVDA", "", "done", "2026-12-12T15:00:00Z"),
    ],
)
def test_expedite_unproven_settlement_remains_observation(
    store, history, events, symbol, step_id, status, stamp
):
    current = plan(store, 5, events=events)
    store.mark_step(current, symbol, step_id, status=status, settled_at=stamp)
    history("agreement", 1)
    (case,) = build(store, "expedite", 7, NOW)
    assert case.observation
