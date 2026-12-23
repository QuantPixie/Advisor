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


def released(
    store,
    aid,
    published,
    *,
    judge="jev",
    form="10-Q",
    key="c1",
    symbol="EXM",
    kind="sec_filing",
    doc="",
    wire="",
    status="decided",
):
    fast = json.dumps({"wire": {"published_at": wire}} if wire else {})
    store.execute(
        "INSERT INTO event_watches (armed_at, symbol, advisory_id, event_id, account_id, paper, source, "
        "spec, spec_key, outcomes, expires_at, sessions, fresh_seconds, status, published_at, judge, "
        "doc_id, fast) "
        "VALUES (?, ?, ?, ?, 'a', 1, ?, ?, '', '[]', ?, 'regular', 180, ?, ?, ?, ?, ?)",
        (
            *(published, symbol, aid, key, kind, json.dumps({"form": form})),
            *(published, status, published, judge, doc or None, fast),
        ),
    )


def reviewed(store, aid, *documents, key="c1", symbol="EXM"):
    store.execute(
        "INSERT INTO checkpoint_reviews (advisory_id, step_id, symbol, issuer, fiscal_period, requested, "
        "review_at, review) VALUES (?, ?, ?, ?, '', 0, ?, ?)",
        (aid, key, symbol, symbol, ago(days=1), json.dumps({"documents": list(documents)})),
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
        ("指标", None, "", "untimed"),  # when a rule looked is not when it was made public
        ("指标", "jev", "10-Q", "scored"),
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


@pytest.mark.parametrize(
    ("kind", "form", "expected"),
    [
        ("sec_filing", "10-K", "scored"),
        ("sec_event", "8-K", "scored"),
        ("sec_event", "RTPR+8-K", "scored"),  # the text judged is the company's 8-K
        ("event_bundle", "CPI", "scored"),
        ("event_bundle", "BIS", "scored"),
        ("event_bundle", "EX-99.1", "scored"),
        ("event_bundle", "ISSUER-8-K", "scored"),
        ("event_bundle", "IR", "scored"),  # the company's own release, from its own site
        ("event_bundle", "MEDIA-2", "dependent"),
        ("rtpr_wire", "RTPR", "dependent"),  # a headline somebody pushed
        ("event_bundle", "ANYTHING-NEW", "dependent"),  # a source is official once it is listed
        ("some_new_source", "10-Q", "dependent"),
    ],
)
def test_only_sources_named_as_official_give_an_official_verdict(store, monkeypatch, kind, form, expected):
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    judged(store, aid, "一手原文", "a", ago(days=1))
    released(store, aid, ago(days=1, minutes=1), kind=kind, form=form)
    assert gap(store) == expected


def test_what_a_headline_told_first_is_public_from_the_headline(store, monkeypatch):
    aid = planned(store, monkeypatch, ago(days=1, minutes=5), event(60, 40))
    judged(store, aid, "一手原文", "a", ago(days=1))
    released(
        *(store, aid, ago(days=1, minutes=1)), kind="sec_event", form="RTPR+8-K", wire=ago(days=1, minutes=9)
    )
    assert gap(store) == "late"


@pytest.mark.parametrize("by", ["review", "watch"])
def test_a_release_a_plan_knew_of_without_a_verdict_ends_the_forecasts_of_every_plan(store, monkeypatch, by):
    """Rule: a probability written after any official release about the event is never the one scored."""
    first = planned(store, monkeypatch, ago(days=6), event(60, 40))
    if by == "review":  # what it read was not enough to settle the event
        release = {"source": "Investor Relations", "published_at": ago(days=5), "url": "https://ir.test/x"}
        reviewed(store, first, release)
    else:  # the text arrived and was read, and the watch ended without a finding
        released(store, first, ago(days=5), status="void")
    second = planned(store, monkeypatch, ago(days=4), event(95, 5))  # it could have known
    judged(store, second, "一手原文", "a", ago(days=1))
    released(store, second, ago(days=2))
    assert gap(store) == "scored"
    assert chances(store, monkeypatch) == {"a": 0.6, "b": 0.4}


def filing(what, *, period="2030-04-30", key="c1", **more):
    source = {"kind": "sec_filing", "form": "10-Q", "period": period, "due": "2030-06-10"}
    return event(60, 40, what=what, source=source, key=key, **more)


def test_one_report_asked_about_under_two_titles_is_one_event(store, monkeypatch):
    first = planned(store, monkeypatch, ago(days=6), filing("正式季报"))
    second = planned(store, monkeypatch, ago(days=5), filing("10-Q 披露", question="是否重述？"))
    for aid in (first, second):
        judged(store, aid, "一手原文", "a", ago(days=5, hours=12) if aid == first else ago(days=1))
        released(store, aid, ago(days=1, minutes=1))
    assert gap(store) == "scored"
    assert forecasts.fact(filing("甲"), "EXM") != forecasts.fact(filing("甲", period="2030-07-31"), "EXM")
    assert forecasts.fact(filing("甲"), "EXM") != forecasts.fact(filing("甲"), "OTH")


def test_a_quarter_and_the_day_it_ended_are_one_period_where_a_plan_names_both(store, monkeypatch):
    planned(store, monkeypatch, ago(days=6), event(60, 40, what="2031Q1 业绩"))
    planned(store, monkeypatch, ago(days=5), filing("正式季报"))
    assert card(store)["events"] == 2  # nothing on file says that they are the same
    planned(store, monkeypatch, ago(days=4), filing("2031Q1 季报"))
    assert card(store)["events"] == 1
    planned(store, monkeypatch, ago(days=3), filing("2031Q2 季报", period="2030-07-31"))
    # A closing price asked for after the report is a question about the market.
    check = {"metric": "price", "op": ">=", "value": 5}
    planned(store, monkeypatch, ago(days=2), event(60, 40, what="2031Q1 财报后收盘", check=check))
    assert card(store)["events"] == 3


@pytest.mark.parametrize("by", ["watch", "review"])
def test_two_events_answered_from_the_same_document_are_one(store, monkeypatch, by):
    said = {"source": "SEC EDGAR", "url": "https://www.sec.gov/x.htm", "published_at": ago(days=1)}
    for symbol, what in (("EXM", "并购是否完成"), ("OTH", "对方是否签约"), ("THR", "另一件事")):
        aid = planned(store, monkeypatch, ago(days=5), event(60, 40, what=what), symbol=symbol)
        judged(store, aid, "你", "a", ago(hours=20), symbol=symbol)
        own = symbol == "THR"
        if by == "watch":
            doc = "0000000001-30-000002" if own else "0000000001-30-000001"
            released(store, aid, ago(days=1), symbol=symbol, kind="sec_event", form="8-K", doc=doc)
        else:
            reviewed(store, aid, said | ({"url": "https://www.sec.gov/y.htm"} if own else {}), symbol=symbol)
    counted = card(store)
    assert (counted["events"], counted["scored"]) == (2, 2)


def test_the_readers_word_is_timed_by_the_official_document_a_review_read(store, monkeypatch):
    aid = planned(store, monkeypatch, ago(days=5), event(60, 40))
    judged(store, aid, "你", "b", ago(days=1), recommendation={"by": "模型"})
    documents = [
        {"source": "SEC EDGAR", "published_at": ago(days=2)},
        {"source": "Some Paper", "published_at": ago(days=6)},
    ]
    reviewed(store, aid, *documents)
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
        judged(store, aid, "一手原文", "b" if number < 40 else "a", ago(days=1), symbol=f"X{number}")
        released(store, aid, ago(days=1, minutes=1), symbol=f"X{number}")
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
