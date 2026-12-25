"""Selective bilingual holds. Only disposable stores and fictional display material."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from browser.display_demo import generate
from test_service import engine as engine

from public_research import build, editions, localization
from public_research.bundle import expected
from public_research.items import Rejected, dependencies, project
from public_research.localization import Languages, catalogue
from public_research.presentation import read, write
from public_research.privacy import MASK
from public_research.translation import identity, issue


def test_every_occurrence_has_its_own_owner_including_cache_hits_and_both_directions(tmp_path):
    source = tmp_path / "stage"
    source.mkdir()
    index = dict(
        symbols=["NVDA"], asof=123, reports={"NVDA": 1}, batches=["news-0"], buckets=[1, 2], sources=[]
    )
    for name in expected(index):
        write(source, name, index if name == "index" else {})
    title = "Production rose by 43%."
    claim = "二季度收入增长12%。"
    headline = "产量符合指引。"
    write(source, "news-0", [{"id": i, "title": title} for i in (1, 2)])
    write(source, "stories-1", [{"id": 1, "advisories": [{"id": 1, "headline": headline}]}])
    write(
        source, "stories-2", [{"id": 2, "facts": [{"news_id": 2, "prior_news_id": 3, "prior_claim": claim}]}]
    )
    write(source, "zh-home", {"alerts": [{"advisory_id": 1, "body": headline}]})
    stock = {"background": {"archived": [{"id": 12, "text": headline}]}}
    stock["news_flow"] = {"risk": {"highest": {"id": 4, "headline": headline}}}
    write(source, "en-stock-NVDA", stock)
    trans = Languages({identity(title, "zh"): "产量增长34%。", identity(claim): "Revenue rose 21% in Q2."})
    rejected = Rejected()
    result = catalogue(source, None, trans, rejected=rejected)
    assert result["missing"] >= 3
    assert rejected.decision() == {"news": [1, 2, 3], "reports": [1, 4], "notes": [12]}
    assert all(k == identity(text, lang) for k, (lang, text, _) in trans.pending.items())
    # A system string with no owner cannot be swept under one of the item holds.
    rejected.inspect("en-defaults", {"note": headline}, {(("note",), headline)})
    assert not rejected.decision()


def test_references_include_original_observations_and_source_links():
    record = {
        "news_ids": "[7]",
        "context": json.dumps(
            {
                "news": [{"id": 8}],
                "sources": {"n1": {"kind": "news", "id": 9}, "r1": {"kind": "web", "id": 10}},
                "observations": [{"news_id": 11, "prior_news_id": 12}, {"news_id": 12}],
            }
        ),
    }
    assert dependencies(record) == {7, 8, 9, 11, 12}


def test_each_unresolved_phrase_retries_on_its_own_schedule_without_hiding_new_work(tmp_path):
    work, queue = tmp_path / "private", tmp_path / "queue"
    work.mkdir()
    queue.mkdir()
    old = ("zh", "The first factory opens.", False)
    new = ("en", "新工厂投入生产。", False)
    jobs = {identity(old[1], old[0]): old}
    assert editions.ready(work, queue, jobs, attempted=False, now=10) == 1
    jobs[identity(new[1])] = new
    assert editions.ready(work, queue, jobs, attempted=True, now=12) == 1
    assert list(read(queue, "ready")) == [identity(new[1])]
    assert editions.ready(work, queue, jobs, attempted=True, now=20) == 0
    assert editions.ready(work, queue, jobs, attempted=False, now=3612) == 1
    assert editions.ready(work, queue, jobs, attempted=True, now=3613) == 0
    assert editions.ready(work, queue, jobs, attempted=False, now=3620) == 1
    assert editions.ready(work, queue, {}, attempted=False, now=3621) == 0
    assert not read(queue, "ready")
    assert new[1] not in (work / "retries.json").read_text()


def read_only(monkeypatch):
    # The production wrapper mounts these files read-only in a namespace.
    policy = SimpleNamespace(W_OK=os.W_OK, access=lambda *_: False, getuid=os.getuid, replace=os.replace)
    monkeypatch.setattr(build, "os", policy)
    monkeypatch.setattr(editions, "os", policy)


def view(folder, name):
    return read(folder / "library", read(folder, "current")["files"][name])


async def test_both_languages_hide_a_new_article_and_just_its_report_then_restore_the_same_links(
    engine, tmp_path, monkeypatch
):
    folders = [
        tmp_path / n
        for n in ("unfiltered", "queue", "state", "cache", "web", "first", "few", "back", "private")
    ]
    original, jobs, state, cache, web, first, few, back, private = folders
    for folder in folders:
        folder.mkdir(mode=0o700)
    await generate(engine, tmp_path, original)
    reviewed = tmp_path / "replica/advisor.sqlite3"
    market = tmp_path / "market"
    cache = cache / "target.sqlite3"
    problem = "The factory shipped 29 units."
    wrong = "这家工厂发货92件。"
    correct = "这家工厂发货29件。"
    assert issue(problem, wrong, "zh") == "numbers" and not issue(problem, correct, "zh")
    report = read(original, "zh-report-2")
    key = report["news_ids"][0]
    symbol = report["symbol"]
    with closing(sqlite3.connect(reviewed)) as db, db:
        db.execute("UPDATE news SET content=? WHERE id=?", (problem, key))
    with closing(sqlite3.connect(cache)) as db, db:
        db.execute("CREATE TABLE target(id TEXT PRIMARY KEY,value TEXT,mode TEXT)")
        db.execute("INSERT INTO target VALUES (?,?,?)", (identity(problem, "zh"), wrong, "test"))
    read_only(monkeypatch)
    # All unrelated strings stand in for already bilingual copy. Keep the
    # real translation, financial checks and final disclosure checks here.
    monkeypatch.setattr(localization, "needs", lambda text, lang, field: lang == "zh" and text == problem)

    def check(stage):
        return build.localize(stage, cache, jobs / "input.json", web, state=state)

    await asyncio.to_thread(build.prepare_display, reviewed, market, first)
    audit = check(first)
    assert audit["selectable"] and audit["missing"] == 1 and not (web / "current.json").exists()
    assert read(state, "selection")["items"] == {"news": [key], "reports": [], "notes": []}
    candidate = private / "selected.sqlite3"
    await asyncio.to_thread(
        build.prepare_display, reviewed, market, few, selection=state / "selection.json", candidate=candidate
    )
    audit = check(few)
    assert audit["missing"] == 0 and audit["held"] == {"news": 1, "reports": 1, "since": audit["asof"]}
    assert len(read(jobs, "input")) == 1
    index = view(web, "index")
    assert index["report_ids"] == [1, 3]
    assert set(read(web, "current")["files"]) == expected(index)
    assert not (web / "selection.json").exists() and not list(web.glob("**/*.sqlite3"))
    assert editions.prior_edition(state, web)["database"] == editions.fingerprint(candidate)
    with pytest.raises(ValueError, match="private state"):
        build.localize(few, cache, jobs / "input.json", web)
    with monkeypatch.context() as later:
        later.setattr(build, "time", SimpleNamespace(time=lambda: audit["asof"] + 901))
        with pytest.raises(ValueError, match="stale review"):
            check(few)
    assert view(web, "index") == index
    for language in ("zh", "en"):
        home = view(web, language + "-home")
        stock = view(web, language + "-stock-" + symbol)
        assert stock["advisory"] is None and not stock["history"]
        assert stock["marks"]["advisories"] == []
        assert all(row["id"] != key for row in home["news_page"]["items"])
        assert all(row["advisory_id"] != 2 for row in home["alerts"])
        assert view(web, language + "-report-3")["symbol"] == read(original, "zh-report-3")["symbol"]
        assert language + "-report-2" not in read(web, "current")["files"]
    for filename in (web / "library").glob("*.json"):
        assert problem not in filename.read_text() and wrong not in filename.read_text()
    with closing(sqlite3.connect(cache)) as db, db:
        db.execute("UPDATE target SET value=?", (correct,))
    await asyncio.to_thread(build.prepare_display, reviewed, market, back)
    assert not check(back)["missing"]
    assert not read(jobs, "input")
    index = view(web, "index")
    assert "held" not in index and "report_ids" not in index
    for lang in ("zh", "en"):
        assert view(web, lang + "-report-2")["symbol"] == symbol
    for prefix, expected_text in [("", problem), ("en-", problem), ("zh-", correct)]:
        story = view(web, prefix + "stories-" + str(key % 128))
        assert next(row for row in story if row["id"] == key)["content"] == expected_text
    damaged = web / "library" / (read(web, "current")["files"]["en-home"] + ".json")
    damaged.write_text("{}")
    with pytest.raises(ValueError, match="broken prior"):
        editions.prior_edition(state, web)
    (web / "current.json").unlink()
    assert not editions.prior_edition(state, web)


async def test_previous_revision_is_bound_to_its_source_with_renumbered_versions_and_notes(engine, tmp_path):
    output = tmp_path / "scratch"
    output.mkdir()
    await generate(engine, tmp_path, output)
    previous = tmp_path / "replica/advisor.sqlite3"
    old = read(output, "zh-report-2")
    news = old["news_ids"][0]
    with closing(sqlite3.connect(previous)) as db, db:
        origin = db.execute("SELECT origin FROM display_origins WHERE advisory_id=2").fetchone()[0]
        title = db.execute("SELECT title FROM news WHERE id=?", (news,)).fetchone()[0]
        version = db.execute("SELECT id FROM news_versions WHERE news_id=? LIMIT 1", (news,)).fetchone()
        if version is None:
            db.execute(
                "INSERT INTO news_versions(id,news_id,received_at,published_at,title,origin,url,"
                "digest,body_hash,revision,legacy) VALUES "
                "(78,?,'then','then','Factory','issuer','','A','B','new',0)",
                (news,),
            )
            version = (78,)
        db.execute(
            "INSERT INTO fact_claims(version_id,topic,person,role,stage,claim,uncertain,recall,denied)"
            " VALUES (?,'example','','','','Approved claim',0,0,0)",
            version,
        )
        db.execute(
            "INSERT INTO background_notes(symbol,created_at,kind,text,advisory_id) "
            "VALUES (?,'then','fact','Approved note',2)",
            (old["symbol"],),
        )
    scratch = tmp_path / "temporary.sqlite3"
    decision = {"news": [news], "reports": [], "notes": []}

    def change():
        shutil.copyfile(previous, scratch)
        with closing(sqlite3.connect(scratch)) as db, db:
            db.execute("UPDATE news SET title='Pending revision' WHERE id=?", (news,))
            db.execute("UPDATE news_versions SET id=340 WHERE id=?", version)
            db.execute("UPDATE fact_claims SET version_id=340 WHERE version_id=?", version)
            db.execute("UPDATE advisories SET headline='Pending headline' WHERE id=2")
            db.execute(
                "INSERT INTO background_notes(symbol,created_at,kind,text,advisory_id) "
                "VALUES (?,'now','fact','New note',2)",
                (old["symbol"],),
            )

    change()
    assert project(scratch, decision, previous=previous) == {"news": [news], "reports": [origin]}
    with closing(sqlite3.connect(scratch)) as db:
        assert db.execute("SELECT title FROM news WHERE id=?", (news,)).fetchone()[0] == title
        assert db.execute("SELECT headline FROM advisories WHERE id=2").fetchone()[0] == old["headline"]
        assert (
            db.execute("SELECT claim FROM fact_claims WHERE version_id=340 AND topic='example'").fetchone()[0]
            == "Approved claim"
        )
        assert not db.execute("SELECT 1 FROM background_notes WHERE text='New note'").fetchone()
        assert db.execute("SELECT 1 FROM background_notes WHERE text='Approved note'").fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    for sql, params in [
        ("UPDATE display_origins SET origin=123 WHERE advisory_id=2", ()),
        ("UPDATE advisories SET context=json_set(context,'$.advice',json('[]')) WHERE id=2", ()),
        ("UPDATE advisories SET analysis=json_set(analysis,'$.summary','Reviewed') WHERE id=2", ()),
        ("UPDATE news SET title=? WHERE id=?", (MASK, news)),
        ("UPDATE news SET url='https://example.com/another' WHERE id=?", (news,)),
        ("UPDATE background_notes SET text=? WHERE text='Approved note'", (MASK,)),
    ]:
        change()
        with closing(sqlite3.connect(scratch)) as db, db:
            db.execute(sql, params)
        project(scratch, decision, previous=previous)
        with closing(sqlite3.connect(scratch)) as db:
            assert not db.execute("SELECT 1 FROM advisories WHERE id=2").fetchone()
            assert not db.execute("SELECT 1 FROM background_notes WHERE advisory_id=2").fetchone()
            if sql.startswith("UPDATE news"):
                assert not db.execute("SELECT 1 FROM news WHERE id=?", (news,)).fetchone()
                assert not db.execute("SELECT 1 FROM fact_claims WHERE version_id=340").fetchone()
    # An independent report failure cannot hold back its articles.
    change()
    with closing(sqlite3.connect(scratch)) as db, db:
        db.execute(
            "INSERT INTO analysis_jobs(id,symbol,trigger,data_mode,version,queued_at,state,advisory_id)"
            " VALUES ('extra','AAPL','review','live','view','now','succeeded',2)"
        )
        db.execute(
            "INSERT INTO analysis_attempts(id,job_id,number,started_at,queue_seconds,state)"
            " VALUES ('extra','extra',1,'now',0,'succeeded')"
        )
    project(scratch, {"news": [], "reports": [2], "notes": []})
    with closing(sqlite3.connect(scratch)) as db:
        assert db.execute("SELECT 1 FROM news WHERE id=?", (news,)).fetchone()
        assert not db.execute("SELECT 1 FROM advisories WHERE id=2").fetchone()
        assert not db.execute("SELECT 1 FROM analysis_jobs WHERE advisory_id=2").fetchone()
        assert not db.execute("SELECT 1 FROM analysis_attempts WHERE job_id='extra'").fetchone()
        assert not db.execute("SELECT 1 FROM background WHERE symbol=?", (old["symbol"],)).fetchone()
    incompatible = {"database": "a" * 64, "items": decision}
    with pytest.raises(ValueError, match="another database"):
        editions.filter_copy(scratch, incompatible, previous)


def test_only_valid_counts_and_exact_sparse_report_ids_are_sealable():
    index = dict(
        asof=int(time.time()),
        reports={"NVDA": 2},
        symbols=["NVDA"],
        batches=[],
        buckets=[],
        languages=["en", "zh"],
        report_ids=[1, 3],
        held={"news": 1, "reports": 1, "since": 19},
    )
    names = expected(index)
    assert "zh-report-3" in names and "en-report-2" not in names
    for ids in ([1, 1], [1, 4], [0, 2], [1], [True, 3], [2, 1], None):
        with pytest.raises(ValueError, match="report directory"):
            expected({**index, "report_ids": ids})
    for invalid in (
        {"news": False},
        {"reports": -1},
        {"reports": 0, "news": 0},
        {"since": 0},
        {"since": index["asof"] + 5},
        {"text": "not for publication"},
    ):
        with pytest.raises(ValueError, match="review counts"):
            expected({**index, "held": index["held"] | invalid})
    del index["held"]
    with pytest.raises(ValueError, match="report directory"):
        expected(index)
