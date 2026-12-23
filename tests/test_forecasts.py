"""Invariant 21: a probability is scored as it stood before the official release, by another's verdict."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_service import config
from test_track import advised

from advisor import forecasts
from advisor.api import create_app
from advisor.store import Store
from advisor.util import iso, utcnow

NOW = utcnow()


def ago(**span) -> str:
    return iso(NOW - timedelta(**span))


def event(*chances, what="Q3 财报", at="2026-12-01", key="c1", **more):
    return {
        "id": key,
        "what": what,
        "question": "营收是否超预期？",
        "when": "财报后",
        "at": at,
        "outcomes": [
            {"key": name, "label": name, "evidence": f"原文写明 {name}", "probability": chance, "then": ""}
            for name, chance in zip("abc", chances, strict=False)
        ],
        **more,
    }


@pytest.fixture
def store():
    made = Store(":memory:")
    yield made
    made.close()


def planned(store, monkeypatch, when: str, *events, symbol="EXM", mode="live") -> int:
    """A plan saved at that moment by the clock."""
    record = {
        "symbol": symbol,
        "created_at": when,
        "trigger": "news",
        "news_ids": [],
        "headline": "t",
        "stance": "hold",
        "conviction": 50,
        "importance": 30,
        "model": "writer",
        "analysis": {"plan": {"checkpoints": list(events)}},
        "context": {"data_mode": mode},
    }
    with monkeypatch.context() as patch:
        patch.setattr("advisor.store.iso", lambda _: when)
        return store.add_advisory(record)


def judged(store, aid, by, answer, when, *, symbol="EXM", key="c1", **more):
    store.mark_step(
        aid,
        symbol,
        key,
        status="done",
        due_at=when,
        settled_at=when,
        verdict={"by": by, "answer": answer} | more,
    )


def released(store, aid, published, *, judge="jev", form="10-Q", key="c1", symbol="EXM"):
    store.execute(
        "INSERT INTO event_watches (armed_at, symbol, advisory_id, event_id, account_id, paper, source, "
        "spec, spec_key, outcomes, expires_at, sessions, fresh_seconds, status, published_at, judge) "
        "VALUES (?, ?, ?, ?, 'a', 1, 'sec_filing', ?, '', '[]', ?, 'regular', 180, 'decided', ?, ?)",
        (published, symbol, aid, key, json.dumps({"form": form}), published, published, judge),
    )


def card(store):
    return forecasts.score(*store.forecast_ledger("live"), NOW)


def gap(store) -> str:
    counted = card(store)
    named = [name for name, count in counted["gaps"].items() if count]
    assert counted["events"] == 1 and len(named) + counted["scored"] == 1
    return named[0] if named else "scored"


def chances(store, monkeypatch) -> dict:
    """What the one scored event was scored by."""
    seen = []
    real = forecasts._settle
    monkeypatch.setattr(forecasts, "_settle", lambda group: seen.append(real(group)) or seen[-1])
    card(store)
    return seen[0][1]["chances"]


def test_the_last_forecast_before_the_release_counts_once(store, monkeypatch):
    planned(store, monkeypatch, ago(days=9), event(30, 70))
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    judged(store, aid, "一手原文", "a", ago(days=2))
    released(store, aid, ago(days=2, minutes=1))
    # Written after the release, sure of itself, and handed the answer.
    done = store.plan_states(aid)["c1"]
    carried = {key: done[key] for key in ("status", "due_at", "told_at", "settled_at", "verdict")}
    later = planned(store, monkeypatch, ago(days=1), event(100, 0))
    store.carry_plan_states(later, "EXM", {"c1": carried})
    assert gap(store) == "scored" and card(store)["judges"] == {"rule": 0, "official": 1, "reader": 0}
    assert chances(store, monkeypatch) == {"a": 0.6, "b": 0.4}


def test_a_forecast_on_file_cannot_be_rewritten(store, monkeypatch):
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    with pytest.raises(sqlite3.IntegrityError, match="not rewritten"):
        store.execute("UPDATE forecast_locks SET chances='{}'")
    changed = {"plan": {"checkpoints": [event(99, 1)]}}
    store.execute("UPDATE advisories SET analysis=? WHERE id=?", (json.dumps(changed), aid))
    judged(store, aid, "一手原文", "b", ago(days=2))
    released(store, aid, ago(days=2, minutes=1))
    assert chances(store, monkeypatch) == {"a": 0.6, "b": 0.4}


def test_a_plan_saved_at_or_after_the_release_is_late_whatever_time_it_gives_itself(store, monkeypatch):
    aid = planned(store, monkeypatch, ago(days=2), event(60, 40))
    store.execute("UPDATE advisories SET created_at=? WHERE id=?", (ago(days=8), aid))
    judged(store, aid, "一手原文", "a", ago(days=1))
    released(store, aid, ago(days=2))
    assert gap(store) == "late"


@pytest.mark.parametrize(
    ("by", "judge", "form", "expected"),
    [
        ("模型", None, "", "dependent"),
        ("双媒体核实", "jev", "MEDIA-2", "dependent"),
        ("一手原文", "model", "10-Q", "dependent"),  # it may be the model that wrote the probabilities
        ("一手原文", "jev", "10-Q", "scored"),
        ("你", None, "", "untimed"),
        ("你", "model", "10-Q", "scored"),  # the reader's word, the document's time
        ("指标", None, "", "scored"),
    ],
)
def test_only_an_independent_verdict_with_an_official_time_counts(
    store, monkeypatch, by, judge, form, expected
):
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    judged(store, aid, by, "a", ago(days=1))
    if judge:
        released(store, aid, ago(days=1, minutes=1), judge=judge, form=form)
    assert gap(store) == expected


def test_the_readers_word_is_timed_by_the_official_document_a_review_read(store, monkeypatch):
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    judged(store, aid, "你", "b", ago(days=1), recommendation={"by": "模型"})
    documents = [
        {"source": "SEC EDGAR", "published_at": ago(days=2)},
        {"source": "Some Paper", "published_at": ago(days=6)},
    ]
    store.execute(
        "INSERT INTO checkpoint_reviews (advisory_id, step_id, symbol, issuer, fiscal_period, requested, "
        "review_at, review) VALUES (?, 'c1', 'EXM', 'EXM', '', 0, ?, ?)",
        (aid, ago(days=1), json.dumps({"documents": documents})),
    )
    assert gap(store) == "scored" and card(store)["suggested"] == 1


def test_a_verdict_for_other_words_and_two_that_disagree_are_not_scored(store, monkeypatch):
    first = planned(store, monkeypatch, ago(days=5), event(60, 40))
    second = planned(store, monkeypatch, ago(days=2), event(50, 50, question="毛利率是否回升？"))
    judged(store, first, "一手原文", "a", ago(days=3))
    released(store, first, ago(days=1))
    assert gap(store) == "changed"
    judged(store, second, "指标", "a", ago(days=1))
    assert gap(store) == "scored"
    third = planned(store, monkeypatch, ago(hours=20), event(50, 50, question="毛利率是否回升？"))
    judged(store, third, "指标", "b", ago(hours=2))
    assert gap(store) == "disputed"


def test_the_same_disclosure_in_other_words_and_plans_is_one_event():
    same = [
        event(60, 40, what="2031年第一财季财报"),
        event(60, 40, what="2031Q1 业绩发布", at="2030-05-20 16:00"),
    ]
    assert forecasts.fact(same[0], "NVDA") == forecasts.fact(same[1], "NVDA")
    assert forecasts.fact(same[0], "NVDA") != forecasts.fact(same[0], "AMD")
    prices = event(60, 40, what="2031年第一财季财报"), event(60, 40, what="美国 CPI", at="2030-05-20 08:30")
    assert forecasts.fact(prices[1], "NVDA") == forecasts.fact(prices[1], "AMD")
    assert forecasts.fact(prices[0], "NVDA") != forecasts.fact(prices[1], "NVDA")


@pytest.mark.parametrize(("count", "enough"), [(49, False), (50, True)])
def test_nothing_is_concluded_from_fewer_than_fifty(store, monkeypatch, count, enough):
    for number in range(count):
        aid = planned(store, monkeypatch, ago(days=5), event(90, 10), symbol=f"X{number}")
        judged(store, aid, "指标", "b" if number < 40 else "a", ago(days=1), symbol=f"X{number}")
    counted = card(store)
    assert (counted["scored"], counted["enough"]) == (count, enough)
    if not enough:
        assert counted["brier"] is counted["uniform"] is None and counted["bands"] == []
        return
    # Nine in ten was said, one in five came: worse than knowing nothing, and shown as that.
    assert counted["brier"] == pytest.approx((40 * 1.62 + 10 * 0.02) / 50) and counted["uniform"] == 0.5
    low, *_, high = counted["bands"]
    assert (low["count"], low["expected_pct"], low["actual_pct"]) == (50, 10.0, 80.0)
    assert (high["count"], high["expected_pct"], high["actual_pct"]) == (50, 90.0, 20.0)


def test_a_damaged_event_does_not_keep_a_plan_from_being_saved(store, monkeypatch):
    aid = planned(
        store,
        monkeypatch,
        ago(days=5),
        {"id": "c1"},
        {"outcomes": None},
        event(60, 30),
        event(60, 40, key="c4"),
    )
    assert [row["event_id"] for row in store.forecast_ledger("live")[0]] == ["c4"]
    assert store.advisory(aid)


def test_the_export_has_totals_and_nothing_of_the_reader(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        engine = client.app.state.engine
        advised(
            engine, "SECRET", "hold", 0, analysis={"plan": {"checkpoints": [event(60, 40, what="私密事件")]}}
        )
        answer = client.get("/api/scorecard/forecasts.json")
        assert "attachment" in answer.headers["content-disposition"]
        assert answer.json()["events"] == 1 and answer.json()["gaps"]["pending"] == 1
        assert not any(word in answer.text for word in ("SECRET", "私密", "c1", "营收"))
        assert client.get("/api/scorecard").json()["forecasts"]["needed"] == forecasts.ENOUGH
