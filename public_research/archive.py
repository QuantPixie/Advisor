"""Prepare an offline Advisor database containing only material for the selected companies.

Run under a network namespace without a route, without a signing key and without
dashboard environment variables. The destination must be a newly created, empty
Store. The news archive is only for deployments licensed for those sources.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .disclosure import collect_units
from .privacy import MASK, SECRET, Redactor, clean_link, collect, plain, sensitive_values
from .projection import SYMBOLS
from .reports import COLUMNS, library, public_id, reports


def _copy(store, table: str, records: list[dict]) -> None:
    if not records:
        return
    keys = tuple(records[0])
    statement = f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})"
    with store.transaction():
        store._conn.executemany(
            statement,
            (
                tuple(
                    json.dumps(row[k], ensure_ascii=False) if isinstance(row[k], (list, dict)) else row[k]
                    for k in keys
                )
                for row in records
            ),
        )


def _press(text: str) -> str:
    """Vendor-written material only. No per-reader notes or signed links."""
    if not text:
        return ""
    return MASK if SECRET.search(plain(text)) else text


def news(db: sqlite3.Connection, store: Any, symbols: list[str]) -> None:
    by_article: dict[int, list[str]] = {}
    for symbol in symbols:
        for (key,) in db.execute(
            "SELECT news_id FROM news_symbols WHERE symbol=? ORDER BY news_id", (symbol,)
        ):
            by_article.setdefault(key, []).append(symbol)
    ids = {i: public_id("news", i) for i in by_article}
    lines, links, versions, claims = [], [], [], []
    selected = sorted(ids)
    for start in range(0, len(selected), 400):
        keys = selected[start : start + 400]
        slots = ",".join("?" for _ in keys)
        query = f"SELECT {','.join(COLUMNS['news'].split())} FROM news WHERE id IN ({slots}) ORDER BY id"
        for item in db.execute(query, keys):
            row = dict(item)
            key = row.pop("id")
            row["id"] = ids[key]
            row["uid"] = str(ids[key])
            row["symbols"] = by_article[key]
            row["cluster_id"] = public_id("news", row["cluster_id"] or key)
            row["url"] = clean_link(row["url"])
            row["content"] = _press(row["content"][:1801])
            for field in ("title", "publisher", "summary", "summary_zh"):
                row[field] = _press(row[field])
            flags = json.loads(row["flags"])
            row["flags"] = [_press(v) for v in flags if isinstance(v, str)]
            lines.append(row)
            links.extend({"symbol": s, "news_id": ids[key]} for s in by_article[key])
        query = (
            f"SELECT {','.join(COLUMNS['news_versions'].split())} FROM news_versions "
            f"WHERE news_id IN ({slots}) ORDER BY id"
        )
        for item in db.execute(query, keys):
            row = dict(item)
            row["news_id"] = ids[row["news_id"]]
            row["url"] = clean_link(row["url"])
            for k in ("title", "origin"):
                row[k] = _press(row[k])
            row["digest"] = str(row["id"])
            row["body_hash"] = hashlib.sha256(row["title"].encode()).hexdigest()
            versions.append(row)
    _copy(store, "news", lines)
    _copy(store, "news_symbols", links)
    versions.sort(key=lambda r: r["id"])
    new_id = {row["id"]: i for i, row in enumerate(versions, 1)}
    for row in versions:
        row["id"] = new_id[row["id"]]
    _copy(store, "news_versions", versions)
    # One scan, even when the original installation has no index on a text column.
    columns = ",".join("c." + k for k in COLUMNS["fact_claims"].split())
    query = (
        f"SELECT {columns} FROM fact_claims c JOIN news_versions v ON c.version_id=v.id"
        " WHERE v.news_id IN (SELECT news_id FROM news_symbols WHERE symbol IN (?,?,?)) ORDER BY c.version_id"
    )
    for item in db.execute(query, SYMBOLS):
        row = dict(item)
        if row["version_id"] in new_id:
            row["version_id"] = new_id[row["version_id"]]
            row["claim"] = _press(row["claim"])
            claims.append(row)
    _copy(store, "fact_claims", claims)


STAGES = frozenset(
    "admission sources preparation reuse model research webpage judgment parallel_writing plan horizon "
    "validation rewrite model_call plan_repair draft_check edits save alert".split()
)
STATES = frozenset("succeeded retry failed cancelled interrupted timeout skipped".split())


def timings(db, store, records) -> None:
    """Only elapsed time and outcome for jobs that produced a selected public report."""
    keys = {row["id"]: n for n, row in enumerate(records, 1)}
    jobs, attempts = [], []
    for symbol in SYMBOLS:
        for job in db.execute(
            "SELECT id,advisory_id,queued_at,state,news_at,alert_at FROM analysis_jobs "
            "WHERE symbol=? AND advisory_id IS NOT NULL AND state='succeeded' ORDER BY queued_at",
            (symbol,),
        ):
            number = keys.get(public_id("analysis", job["advisory_id"]))
            if not number:
                continue
            report = records[number - 1]
            if report["symbol"] != symbol:
                raise ValueError("timing belongs to another symbol")
            job_id = str(len(jobs) + 1)
            jobs.append(
                {
                    "id": job_id,
                    "symbol": symbol,
                    "trigger": report["trigger"],
                    "version": "view",
                    "data_mode": report["context"]["data_mode"],
                    "advisory_id": number,
                    **{key: job[key] for key in ("queued_at", "state", "news_at", "alert_at")},
                }
            )
            for attempt in db.execute(
                "SELECT number,started_at,queue_seconds,state,seconds,model_seconds,stages "
                "FROM analysis_attempts WHERE job_id=? ORDER BY number",
                (job["id"],),
            ):
                if attempt["state"] not in STATES:
                    continue
                stages = []
                for item in json.loads(attempt["stages"]):
                    if item.get("name") not in STAGES or item.get("state") not in STATES:
                        continue
                    seconds = item.get("seconds")
                    if seconds is not None and type(seconds) not in (float, int):
                        raise ValueError("invalid duration")
                    stages.append(
                        {
                            "id": len(stages) + 1,
                            "name": item["name"],
                            "state": item["state"],
                            "seconds": seconds,
                        }
                    )
                attempts.append(
                    dict(attempt) | {"id": str(len(attempts) + 1), "job_id": job_id, "stages": stages}
                )
    _copy(store, "analysis_jobs", jobs)
    _copy(store, "analysis_attempts", attempts)


def populate(db_path: Path, store: Any, reviewer: Any, *, include_news: bool = True) -> dict:
    if store.scalar("SELECT count(*) FROM watchlist") or store.scalar("SELECT count(*) FROM advisories"):
        raise ValueError("only a new presentation store may be populated")
    with library(db_path) as db:
        db.execute("SELECT symbol FROM watchlist LIMIT 1")
        records = reports(db)
        timings(db, store, records)
        # Keep a local, per-symbol check for prose that states a cost or P&L
        # without naming the reader. This does not touch account or order tables.
        protected = {
            sym: sensitive_values(
                [
                    (json.loads(r[0]).get("position") or {})
                    for r in db.execute("SELECT context FROM advisories WHERE symbol=?", (sym,))
                ]
            )
            for sym in SYMBOLS
        }
        active = [
            s for s in SYMBOLS if db.execute("SELECT symbol FROM watchlist WHERE symbol=?", (s,)).fetchone()
        ]
        notes = []
        for symbol in active:
            store.add_watch(symbol, {"NVDA": "NVIDIA", "AAPL": "Apple", "TSLA": "Tesla"}[symbol], None)
            rows = db.execute(
                "SELECT symbol,date,kind,text,created_at,archived_at,advisory_id FROM background_notes "
                "WHERE symbol=? AND advisory_id IS NOT NULL "
                "AND kind IN ('fact','event','question','resolved') ORDER BY id",
                (symbol,),
            )
            for note in rows:
                notes.append(dict(note) | {"advisory_id": public_id("analysis", note["advisory_id"])})
        if include_news:
            news(db, store, active)
    # Close SQLite before running any model code. A cache miss is never a reason
    # to put the raw material in a public document.
    candidates: set[str] = set()
    collect([records, notes], candidates)
    units: set[str] = set()
    collect_units([records, notes], units)
    scores = reviewer.scores(candidates)
    decisions = reviewer.scores(units, executions=True)
    if decisions.keys() != units or any(not 0 <= s <= 1 for s in decisions.values()):
        raise ValueError("missing execution review")
    reviewer_pass = Redactor(scores, decisions)

    def edit(record):
        reviewer_pass.numbers = protected[record["symbol"]]
        return reviewer_pass.project(record)

    edited = [edit(row) for row in records]
    # A new sequence ordered by publication time, never the original database id.
    ids = {row["id"]: i for i, row in enumerate(records, 1)}
    for original_record, record in zip(records, edited, strict=True):
        record["context"]["trigger_label"] = original_record["context"]["trigger_label"]
        data = record["analysis"]
        if not data["headline"].replace(MASK, "").strip(" ，,；;。！？：:、"):
            # Use the report’s own first publishable statement, unchanged.
            import re

            safe = next(
                (
                    x
                    for x in (data["summary"], data["event"]["what"], data["short_term"]["reasoning"])
                    if x and MASK not in x
                ),
                None,
            )
            if not safe:
                raise ValueError("no safe headline")
            clean = re.sub(r"\[(?:d:|n|r)[^\]]+\]", "", safe.split("。")[0]).strip()
            data["headline"] = clean if len(clean) <= 65 else clean[:64] + "…"
        for field in ("holders", "non_holders"):
            if (data.get("action") or {}).get(field, "").rstrip("。，,;； !！") == MASK:
                original = original_record["analysis"]["action"][field]
                if original.startswith("不适用"):
                    data["action"][field] = "原研判未给出这一情形的单独建议。"
        record.update({k: data[k] for k in ("headline", "stance", "conviction", "importance")})
        record["id"] = ids[record["id"]]
    _copy(store, "advisories", edited)
    for symbol in active:
        latest = store.latest_advisory(symbol)
        if latest:
            store.set_background_brief(symbol, latest["analysis"].get("background_brief", ""))
    ready = [
        note | {"advisory_id": ids[note["advisory_id"]]}
        for note in map(edit, notes)
        if note["advisory_id"] in ids
    ]
    _copy(store, "background_notes", ready)
    return {
        "reports": len(records),
        "unique_clauses": len(candidates),
        "execution_checks": len(units),
        "reviewed": reviewer.reviewed,
        "masked": reviewer_pass.masked,
        "anonymized": reviewer_pass.anonymized,
        "clauses": reviewer_pass.checked,
        "notes": len(ready),
        "articles": store.scalar("SELECT count(*) FROM news"),
    }
