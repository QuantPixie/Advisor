"""Samples of one model, use and policy add up across batches. Local SQLite only, no model."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import article

from advisor import calibration_samples as samples
from advisor.store import Store
from advisor.util import iso

NOW = datetime(2026, 12, 12, 18, tzinfo=UTC)
MODEL, USE, VERSION = "liquid/d1.2", "same_story", '{"revision":1}'
POLICY = (MODEL, USE, VERSION)
JOB = dict(model=MODEL, use=USE, days=30, started_at=iso(NOW), version=VERSION, total=0, observations=0)


def case(index, *, actual=0, expected=None, needs_label=False, observed=False, **fields):
    row = dict(
        key=f"{index:064x}",
        at=iso(NOW - timedelta(days=20, minutes=-index)),
        title=f"NVDA · report {index}",
        detail="evidence" if needs_label else "",
        observed=observed,
        actual=actual,
        expected=expected,
        needs_label=needs_label,
    )
    return row | fields


def filed(store, run_id, cases, state="review", **fields):
    """A batch as it was written before batches shared a pool: each stood alone."""
    job = (
        JOB | {"id": run_id, "total": len(cases), "observations": sum(c["observed"] for c in cases)} | fields
    )
    columns = ("id", "model", "use", "days", "started_at", "version", "total", "observations")
    store.execute(
        f"INSERT INTO calibration_runs({','.join(columns)},state) VALUES (?,?,?,?,?,?,?,?,?)",
        (*(job[k] for k in columns), state),
    )
    for row in cases:
        store.execute(
            "INSERT INTO calibration_cases(run_id,key,at,title,detail,observed,actual,expected,needs_label,"
            "story,origin) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, *(row[k] for k in list(case(0))), row.get("story", ""), row.get("origin", "")),
        )


def batch(store, run_id, cases=(), state="review", **fields):
    """A batch opened the way the replay opens one: on top of the whole pool of its policy."""
    job = (
        JOB | {"id": run_id, "total": len(cases), "observations": sum(c["observed"] for c in cases)} | fields
    )
    store.calibration_start(job, store.calibration_pool(job["model"], job["use"], job["version"]))
    for row in cases:
        store.calibration_result(run_id, row, 0, 0)
    store.calibration_state(run_id, state)


def known_batch():
    """300 samples: 13 answered by a person, 3 of them "not allowed", and 68 still waiting."""
    errors = [case(i, actual=1, expected=0, needs_label=True) for i in range(3)]
    allowed = [case(i, actual=1, expected=1, needs_label=True) for i in range(3, 13)]
    waiting = [case(i, actual=1, needs_label=True) for i in range(13, 81)]
    silent = [case(i, actual=None) for i in range(81, 85)]
    return errors + allowed + waiting + silent + [case(i) for i in range(85, 300)]


def labels(rows):
    return {row["key"]: row["expected"] for row in rows if row["expected"] is not None}


def test_a_batch_filed_before_pooling_is_carried_whole_and_left_as_it_was(tmp_path):
    path = tmp_path / "old.sqlite3"
    Store(path).close()
    old = sqlite3.connect(path)
    for column in ("story", "origin"):
        old.execute(f"ALTER TABLE calibration_cases DROP COLUMN {column}")
    old.execute(
        "INSERT INTO calibration_runs(id,model,use,days,started_at,version,total,observations,state)"
        " VALUES ('old',?,?,30,?,?,300,0,'review')",
        (MODEL, USE, iso(NOW - timedelta(days=1)), VERSION),
    )
    old.executemany(
        "INSERT INTO calibration_cases VALUES ('old',?,?,?,?,?,?,?,?)",
        [tuple(row.values()) for row in known_batch()],
    )
    old.commit()
    old.close()

    store = Store(path)
    before = store.calibration_report("old")
    rows = store.query("SELECT * FROM calibration_cases WHERE run_id='old' ORDER BY key")
    assert (before["done"], before["pending_count"], before["wrong"], before["carried"]) == (300, 68, 3, 0)

    pool = store.calibration_pool(*POLICY)
    assert len(pool) == 300 and {row["origin"] for row in pool} == {"old"}
    assert sorted(labels(pool).values()) == [0] * 3 + [1] * 10
    assert store.calibration_latest(*POLICY) == "old"

    fresh = [case(300, actual=1, needs_label=True, story="s300"), case(301, story="s301")]
    batch(store, "new", fresh, days=7)
    report = store.calibration_report("new")
    assert (report["total"], report["done"], report["carried"]) == (302, 302, 300)
    assert (report["pending_count"], report["wrong"], report["unavailable"]) == (69, 3, 4)
    assert report["labeled"] == 13 and report["required"] == 82
    assert {r["key"] for r in store.calibration_examples("new", pending=False)} == {
        row["key"] for row in known_batch()[:3]
    }
    assert store.calibration_sources("new") == [
        {"id": "old", "days": 30, "started_at": iso(NOW - timedelta(days=1)), "cases": 300},
        {"id": "new", "days": 7, "started_at": iso(NOW), "cases": 2},
    ]
    assert store.calibration_latest(*POLICY) == "new"
    assert store.calibration_report("old") == before
    assert store.query("SELECT * FROM calibration_cases WHERE run_id='old' ORDER BY key") == rows

    # The next batch starts from 302 samples, each still filed under the batch that paid for it.
    pool = store.calibration_pool(*POLICY)
    assert len(pool) == 302 and sum(row["origin"] == "old" for row in pool) == 300
    assert sorted(labels(pool).values()) == [0] * 3 + [1] * 10


def test_answers_follow_the_evaluation_and_not_allowed_wins_a_disagreement(store):
    filed(store, "old", known_batch())
    batch(store, "new")
    waiting = [row["key"] for row in known_batch()[13:16]]
    assert store.calibration_label("new", waiting[0], True)
    assert store.calibration_label("old", waiting[1], False)
    assert store.calibration_label("new", waiting[2], True) and store.calibration_label(
        "old", waiting[2], False
    )
    # An answer changes the batch it was given in and no other.
    assert store.calibration_report("old")["pending_count"] == 66
    assert store.calibration_report("new")["pending_count"] == 66
    pool = {row["key"]: row for row in store.calibration_pool(*POLICY)}
    assert [pool[key]["expected"] for key in waiting] == [1, 0, 0]
    assert len(pool) == 300 and {row["origin"] for row in pool.values()} == {"old"}
    # No batch can relabel a known error: an answered sample takes no second answer.
    assert not store.calibration_label("new", known_batch()[0]["key"], True)
    batch(store, "third")
    assert store.calibration_report("third")["wrong"] == 5


@pytest.mark.parametrize("state", ["rejected", "insufficient", "review", "passed", "diagnostic"])
def test_every_finished_batch_is_pooled_however_far_its_review_got(store, state):
    filed(store, "old", known_batch(), state)
    assert len(store.calibration_pool(*POLICY)) == 300
    assert store.calibration_latest(*POLICY) == "old"


@pytest.mark.parametrize("state", ["running", "cancelled", "failed", "interrupted"])
def test_a_batch_that_did_not_finish_adds_nothing(store, state):
    filed(store, "old", known_batch()[:20])
    batch(store, "stopped", [case(500, actual=1, needs_label=True)], state)
    assert store.calibration_report("stopped")["carried"] == 20
    assert [row["origin"] for row in store.calibration_pool(*POLICY)] == ["old"] * 20
    assert store.calibration_latest(*POLICY) == "old"


def test_the_pool_never_crosses_a_model_a_use_or_a_policy_and_screening_stands_alone(store):
    filed(store, "old", known_batch()[:20])
    filed(store, "model", [case(400)], model="liquid/d1.3-ultra")
    filed(store, "use", [case(401)], use="research")
    filed(store, "policy", [case(402)], version='{"revision":2}')
    filed(store, "screen", [case(403, expected=0, actual=1)], "rejected", use="screen")
    assert {row["origin"] for row in store.calibration_pool(*POLICY)} == {"old"}
    assert [row["key"] for row in store.calibration_pool(MODEL, USE, '{"revision":2}')] == [case(402)["key"]]
    assert store.calibration_pool(MODEL, "screen", VERSION) == []
    assert store.calibration_latest(MODEL, "screen", VERSION) == "screen"
    assert store.calibration_latest(MODEL, "expedite", VERSION) is None
    # A screening batch needs nothing carried and takes nothing.
    store.calibration_start(JOB | {"id": "again", "use": "screen"})
    assert store.calibration_report("again")["total"] == 0


def test_a_batch_opens_on_the_whole_pool_or_not_at_all(store):
    filed(store, "old", known_batch())
    pool = store.calibration_pool(*POLICY)
    foreign = case(900) | {"story": "", "origin": "elsewhere"}
    for carried in ([], pool[3:], [*pool, foreign]):
        with pytest.raises(ValueError, match="pool changed"):
            store.calibration_start(JOB | {"id": "new"}, carried)
    assert store.calibration_report("new") is None
    assert store.scalar("SELECT COUNT(*) FROM calibration_cases WHERE run_id='new'") == 0
    # An answer given between the preview and the start is carried, whatever the preview held.
    key = known_batch()[13]["key"]
    assert store.calibration_label("old", key, False)
    store.calibration_start(JOB | {"id": "new", "total": 5, "observations": 1}, pool)
    report = store.calibration_report("new")
    assert (report["total"], report["observations"], report["done"], report["wrong"]) == (305, 1, 300, 4)


def test_one_event_asked_twice_keeps_one_whole_evaluation_and_never_loses_an_error(store):
    first = [
        case(0, actual=1, expected=1, needs_label=True, detail="first choice"),
        case(1, actual=None),
        case(2, actual=1, needs_label=True),
        case(3, story="event"),
        case(4, actual=1, needs_label=True, at="2026-11-01T00:00:00Z", title="NVDA · same receipt"),
        case(5),
        case(6, story="named first"),
    ]
    second = [
        case(0, actual=1, expected=0, needs_label=True, detail="second choice"),
        case(1, actual=0),
        case(2, actual=1, expected=1, needs_label=True),
        case(13, actual=1, story="event"),
        case(14, actual=1, at="2026-11-01T00:00:00Z", title="NVDA · same receipt", story="named later"),
        case(15, at=case(5)["at"]),
        case(16, actual=1, at=case(6)["at"], title=case(6)["title"]),
    ]
    filed(store, "first", first)
    filed(store, "second", second)
    pool = {row["key"]: row for row in store.calibration_pool(*POLICY)}
    kept = {key: (row["origin"], row["actual"], row["expected"]) for key, row in pool.items()}
    assert kept == {
        case(0)["key"]: ("second", 1, 0),  # the known error, with the earlier report it chose
        case(1)["key"]: ("second", 0, None),  # a reply before silence
        case(2)["key"]: ("second", 1, 1),  # a human answer before none
        case(3)["key"]: ("first", 0, None),  # one story, other evidence: the earlier batch
        case(4)["key"]: ("first", 1, None),  # no story on file: the scored version and title
        case(5)["key"]: ("first", 0, None),
        case(6)["key"]: ("first", 0, None),  # and the same the other way round
        case(15)["key"]: ("second", 0, None),  # another title at the same moment is another event
    }
    assert pool[case(0)["key"]]["detail"] == "second choice"
    batch(store, "new")
    assert store.calibration_report("new")["wrong"] == 1


@pytest.fixture
def history(store, monkeypatch):
    store.add_watch("NVDA", "NVIDIA", None)

    def add(name, hours):
        moment = NOW - timedelta(hours=hours)
        monkeypatch.setattr("advisor.store.utcnow", lambda: moment)
        fields = {"status": "triaged", "importance": 70, "published_at": iso(moment)}
        return store.add_news(article(name, name, **fields))

    store.add_advisory(
        {
            "symbol": "NVDA",
            "created_at": iso(NOW - timedelta(hours=40)),
            "trigger": "news",
            "news_ids": [],
            "stance": "buy",
            "conviction": 50,
            "importance": 70,
            "headline": "headline",
            "analysis": {"plan": {"stop": None, "checkpoints": []}},
            "context": {},
        }
    )
    return add


def answered(store, run_id, cases, *, stories=True):
    rows = [
        dict(key=c.key, at=c.at, title=c.title, detail=c.detail, observed=c.observation, actual=1)
        | dict(expected=None, needs_label=True, story=c.story if stories else "")
        for c in cases
    ]
    batch(store, run_id, rows, use="expedite")


def test_a_later_batch_asks_only_about_stories_the_pool_has_not_seen(store, history):
    policy = (MODEL, "expedite", VERSION)
    ids = [history(f"report {i}", 30 - i) for i in range(4)]
    plain = samples.build(store, "expedite", 7, NOW)
    assert len(plain) == 4 and len({c.story for c in plain}) == 4 and all(len(c.story) == 64 for c in plain)
    # The story is beside the key and never in it: a batch on file is still found by its key.
    for c in plain:
        evidence = ["expedite", "NVDA", c.requests, [], None, False]
        encoded = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
        assert c.key == hashlib.sha256(encoded).hexdigest()
    # An empty pool changes nothing of what is drawn.
    assert samples.build(store, "expedite", 7, NOW, 2, pool=samples.pool(store, *policy)) == samples.build(
        store, "expedite", 7, NOW, 2
    )

    answered(store, "old", samples.build(store, "expedite", 7, NOW, 2), stories=False)
    pool = samples.pool(store, *policy)
    assert [row["story"] for row in pool.rows] == ["", ""]
    assert pool.sources == [{"id": "old", "days": 30, "started_at": iso(NOW), "cases": 2}]
    more = samples.build(store, "expedite", 7, NOW, 300, pool=pool)
    assert len(more) == 2 and not {c.key for c in more} & {row["key"] for row in pool.rows}
    assert {c.key for c in more} | {row["key"] for row in pool.rows} == {c.key for c in plain}
    # Drawing the same events again named the stories of the rows filed without one.
    assert {row["story"] for row in pool.rows} == {c.story for c in plain} - {c.story for c in more}
    assert sum(c in pool for c in plain) == 2 and not any(c in pool for c in more)

    store.calibration_start(
        JOB | {"id": "new", "use": "expedite", "total": len(more), "observations": 0}, pool.rows
    )
    for c in more:
        row = dict(key=c.key, at=c.at, title=c.title, detail="", observed=False, actual=0, story=c.story)
        store.calibration_result("new", row | dict(expected=None, needs_label=False), 1, 10)
    store.calibration_state("new", "insufficient")
    filed_stories = store.query(
        "SELECT story,origin FROM calibration_cases WHERE run_id='new' ORDER BY story"
    )
    assert sorted(r["story"] for r in filed_stories) == sorted(c.story for c in plain)
    assert sorted(r["origin"] for r in filed_stories) == ["", "", "old", "old"]
    assert store.scalar("SELECT COUNT(*) FROM calibration_cases WHERE run_id='old' AND story!=''") == 0
    pool = samples.pool(store, *policy)
    assert len(pool.rows) == 4 and not samples.build(store, "expedite", 7, NOW, pool=pool)

    # Later evidence gives a known event another key. It is the same story and is not asked again.
    store.execute("UPDATE news SET title='reworded', summary='late summary' WHERE id=?", (ids[0],))
    reworded = samples.build(store, "expedite", 7, NOW)
    assert not {c.key for c in reworded} >= {c.key for c in plain}
    assert not samples.build(store, "expedite", 7, NOW, pool=samples.pool(store, *policy))
    history("report 4", 20)
    (added,) = samples.build(store, "expedite", 7, NOW, pool=samples.pool(store, *policy))
    assert added.title == "NVDA · report 4"


def test_a_row_without_a_story_is_known_by_the_version_it_scored(store, history):
    news_id = history("report", 30)
    history("other", 29)
    (first, second) = samples.build(store, "expedite", 7, NOW)
    answered(store, "old", [first], stories=False)
    store.execute("UPDATE news SET summary='late summary' WHERE id=?", (news_id,))
    pool = samples.pool(store, MODEL, "expedite", VERSION)
    (again, other) = samples.build(store, "expedite", 7, NOW)
    assert again.key != first.key and (again.at, again.title, again.story) == (
        first.at,
        first.title,
        first.story,
    )
    assert again in pool and other not in pool
    assert samples.build(store, "expedite", 7, NOW, pool=pool) == [other] == [second]
    assert pool.rows[0]["key"] == first.key and pool.rows[0]["story"] == first.story
