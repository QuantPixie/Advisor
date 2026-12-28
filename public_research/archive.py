"""Prepare an offline Advisor database containing only material for the selected companies.

Run under a network namespace without a route, without a signing key and without
dashboard environment variables. The destination must be a newly created, empty
Store. The news archive is only for deployments licensed for those sources.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .english import quotable
from .privacy import MASK, SECRET, checked, clean_link, plain, sensitive_values
from .projection import COMPANIES, SYMBOLS, UNTITLED
from .prose import Rules, screen
from .reports import COLUMNS, HAN, library, public_id, reports
from .thresholds import relative_exits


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


# These phrases occur in third-party articles, not in Advisor's generated
# analysis. Screen the remaining text, including anything after the phrase.
# Keep the 'secret' expressions in sync with the Worker's pressTerms.
PRESS_TERMS = re.compile(
    r"\b(?:BestSecret|trade secret (?:dispute|theft|and supplier)|secret (?:testimony|demand for Apple|"
    r"technical order|agreement|China deal|deal|service|encryption (?:keys?|backdoors?|systems?|"
    r"methods?|loopholes?|secrets?))|(?:crypto |stock |AI )?token (?:costs?|crashes|generation|usage|"
    r"expenditure index|consumption|purchases|consumers|analysis|supply|plan|terminal data shows)|"
    r"defense authorization act|buyback authorization (?:as|boosted)|authorization (?:across the EU|"
    r"for its advanced|from the Arizona Department|in October))"
    r"""(?=$|[,.!?"'”’)](?:['”’])?(?:\s|$)| [A-Za-z])""",
    re.I,
)


def _press(text: str, *, article: bool = False) -> str:
    """Only vendor prose can supply a public term or a removable contact."""
    if not text:
        return ""
    if not article:
        return MASK if SECRET.search(plain(text)) else text
    # Never remove a URL's credentials and inadvertently make the URL public.
    # Treat a clipped address at the end of an excerpt as incomplete. Public
    # names (e.g. warrants with an @ between ticker and series) can contain @.
    if "@" in text:
        text = SECRET.sub(lambda m: "[…]" if "@" in m[0] and "://" not in m[0] else m[0], text)
        if re.search(r"[\w.+-]@[\w.-]*$", plain(text)):
            return MASK
    screened = plain(text)
    if SECRET.search(screened) and SECRET.search(PRESS_TERMS.sub("…", screened)):
        return MASK
    return text


def news(db: sqlite3.Connection, store: Any, symbols: list[str]) -> dict[int, str]:
    by_article: dict[int, list[str]] = {}
    for symbol in symbols:
        for (key,) in db.execute(
            "SELECT news_id FROM news_symbols WHERE symbol=? ORDER BY news_id", (symbol,)
        ):
            by_article.setdefault(key, []).append(symbol)
    ids = {i: public_id("news", i) for i in by_article}
    lines, versions, claims = [], [], []
    links: list[dict] = []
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
            row["content"] = _press(row["content"][:1801], article=True)
            for field in ("title", "publisher", "summary", "summary_zh"):
                row[field] = _press(row[field], article=field != "publisher")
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
                row[k] = _press(row[k], article=k == "title")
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
            row["claim"] = _press(row["claim"], article=True)
            claims.append(row)
    _copy(store, "fact_claims", claims)
    return {row["id"]: row["title"] for row in lines}


STAGES = frozenset(
    "admission sources preparation reuse model research webpage judgment parallel_writing plan horizon "
    "validation rewrite model_call plan_repair draft_check edits save alert".split()
)
STATES = frozenset("succeeded retry failed cancelled interrupted timeout skipped".split())


def timings(db, store, records) -> None:
    """Only elapsed time and outcome for jobs that produced a selected public report."""
    keys = {row["id"]: n for n, row in enumerate(records, 1)}
    jobs: list[dict] = []
    attempts: list[dict] = []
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
                stages: list[dict] = []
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


# The subject of "our" in a cited corporate release can be the issuer.
# Never whitelist a domain alone or copy a paragraph following a quotation.
ISSUER = re.compile(
    r"These material weaknesses (?:did|do) not result in (?:a )?misstatement of (?:our |the )?"
    r"(?:previously issued |historical |consolidated |condensed |financial statements| or the ){1,13}"
    r"|We (?:continue to )?increase production of our [0-9]{4} cells to support (?:the )?ramps? of "
    r"both (?:[A-Za-z]+ ){1,6}along with higher (?:[A-Za-z]+ ){1,3}volumes"
    r"|We expect our (?:first|second|third|fourth|January|February|March|April|May|June|July|"
    r"August|September|October|November|December) quarter (?:total company )?revenue to grow between "
    r"[0-9]{1,3}% and [0-9]{1,3}% year-over-year(?:, which reflects our best view of constrained supply)?",
    re.I,
)
BROKER_RULE = re.compile(
    r"(?:Long options ITM by at least|ITM long options by ≥) \$0\.0[1-9] "
    r"(?:versus the official close )?are (?:subject to automatic exercise"
    r"|generally exercised after the close if the account can support deliverables)",
    re.I,
)


def _recheck(text: str) -> str:
    try:
        return checked(text)
    except ValueError:
        return MASK


def cited_material(
    record: dict, original: dict, headlines: dict[int, str], numbers: frozenset[str] = frozenset()
) -> None:
    """Put back what is public by its origin. The model still reads every quotation."""
    ctx = record.get("context") or {}
    news_items = (original.get("context") or {}).get("news") or []
    for item, source in zip(ctx.get("news") or [], news_items, strict=True):
        # An exact match to an independently approved, rekeyed article.
        title = headlines.get(item.get("id"))
        if title and title != MASK and item.get("title") == MASK and title == source.get("title"):
            item["title"] = _recheck(title)

    def quote(item, source):
        if (
            item.get("quote") != MASK
            or not item.get("url")
            or item["url"] != clean_link(source.get("url") or "")
        ):
            return
        text = source.get("quote") or ""
        statement = text.removesuffix(".")
        if (
            (
                item["url"].startswith(("https://www.sec.gov/", "https://www.fool.com/"))
                and ISSUER.fullmatch(statement)
            )
            or (item["url"].startswith("https://docs.alpaca.markets/") and BROKER_RULE.fullmatch(statement))
            or (not HAN.search(text) and quotable(text, numbers))
        ):
            item["quote"] = _recheck(text)

    raw_sources = (original.get("context") or {}).get("sources") or {}
    for key, item in (ctx.get("sources") or {}).items():
        if item.get("kind") == "web":
            quote(item, raw_sources.get(key) or {})
    research = (record.get("analysis") or {}).get("research") or []
    raw = (original.get("analysis") or {}).get("research") or []
    for item, source in zip(research, raw, strict=True):
        quote(item, source)


def populate(db_path: Path, store: Any, reviewer: Any, *, include_news: bool = True) -> dict:
    if store.scalar("SELECT count(*) FROM watchlist") or store.scalar("SELECT count(*) FROM advisories"):
        raise ValueError("only a new presentation store may be populated")
    with library(db_path) as db:
        db.execute("SELECT symbol FROM watchlist LIMIT 1")
        records = reports(db, bilingual=True)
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
            store.add_watch(symbol, COMPANIES[symbol][0], None)
            rows = db.execute(
                "SELECT symbol,date,kind,text,created_at,archived_at,advisory_id FROM background_notes "
                "WHERE symbol=? AND advisory_id IS NOT NULL "
                "AND kind IN ('fact','event','question','resolved') ORDER BY id",
                (symbol,),
            )
            for note in rows:
                notes.append(dict(note) | {"advisory_id": public_id("analysis", note["advisory_id"])})
        headlines = news(db, store, active) if include_news else {}
    # Close SQLite before running any model code. A cache miss is never a reason
    # to put the raw material in a public document.
    reviewer_pass = Rules()

    def edit(record):
        reviewer_pass.numbers = protected[record["symbol"]]
        projected = reviewer_pass.prepare(record)
        cited_material(projected, record, headlines, reviewer_pass.numbers)
        relative_exits(projected, record)
        if "analysis" in projected:
            projected["analysis"] = reviewer_pass.note(projected["analysis"], record["analysis"])
        return projected

    edited = [edit(row) for row in records]
    keys = {row["id"] for row in records}
    reviewed_notes = [edit(note) for note in notes if note["advisory_id"] in keys]
    count, hidden = screen([*edited, *reviewed_notes], reviewer, reviewer_pass.standard)
    # A new sequence ordered by publication time, never the original database id.
    ids = {row["id"]: i for i, row in enumerate(records, 1)}
    # The public sequence can change when source rows are retired. Only the
    # offline renderer sees this correspondence, never the public catalog.
    store.execute(
        "CREATE TABLE display_origins (advisory_id INTEGER PRIMARY KEY "
        "REFERENCES advisories(id) ON DELETE CASCADE, origin INTEGER NOT NULL UNIQUE)"
    )
    for original_record, record in zip(records, edited, strict=True):
        record["context"]["trigger_label"] = original_record["context"]["trigger_label"]
        data = record["analysis"]
        outlook = data.get("outlook") or {}
        shock = outlook.get("shock") or {}
        if shock and any(not shock.get(k) or MASK in shock[k] for k in ("success", "delay", "failure")):
            # A numeric range without the reviewed condition could be mistaken for a target.
            outlook["shock"] = None
        if outlook and (not outlook.get("falsifier") or MASK in outlook["falsifier"]):
            outlook["review_below"] = outlook["review_above"] = None
        if not data["headline"].replace(MASK, "").strip(" ，,；;。！？：:、"):
            # A sentence taken from elsewhere would stand without what limits it there.
            english, chinese = UNTITLED[record["symbol"]]
            data["headline"] = chinese if HAN.search(original_record["analysis"]["headline"]) else english
        for field in ("holders", "non_holders"):
            if (data.get("action") or {}).get(field, "").rstrip("。，,;； !！") == MASK:
                original = original_record["analysis"]["action"][field]
                if re.fullmatch(r"不适用(?:（[^（）]*）)?。?", original):
                    data["action"][field] = "原研判未给出这一情形的单独建议。"
        record.update({k: data[k] for k in ("headline", "stance", "conviction", "importance")})
        record["id"] = ids[record["id"]]
    _copy(store, "advisories", edited)
    _copy(store, "display_origins", [{"advisory_id": i, "origin": key} for key, i in ids.items()])
    for symbol in active:
        latest = store.latest_advisory(symbol)
        if latest:
            store.set_background_brief(symbol, latest["analysis"].get("background_brief", ""))
    ready = [
        note | {"advisory_id": ids[note["advisory_id"]]}
        for note in reviewed_notes
        if note["advisory_id"] in ids
    ]
    _copy(store, "background_notes", ready)
    return {
        "reports": len(records),
        "sentences": count,
        "suppressed": hidden,
        "reviewed": reviewer.reviewed,
        "masked": reviewer_pass.masked,
        "anonymized": reviewer_pass.anonymized,
        "clauses": reviewer_pass.checked,
        "notes": len(ready),
        "articles": store.scalar("SELECT count(*) FROM news"),
    }
