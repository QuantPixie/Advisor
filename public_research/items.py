"""Attribute failed display phrases to items, then project a clean, coherent edition.

Only used on a disposable copy of the reviewed database. Nothing from the
decision file, the database or the translation queue goes into a web directory.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from .privacy import MASK


@dataclass
class Rejected:
    news: set[int] = field(default_factory=set)
    reports: set[int] = field(default_factory=set)
    notes: set[int] = field(default_factory=set)
    unassigned: bool = False

    def inspect(self, name: str, raw, failures: set[tuple[tuple[str, ...], str]]) -> None:
        """Follow the actual occurrence, including cached text and captions in other records."""
        part = name[3:]
        if part.startswith("report-"):
            self.reports.add(int(part[7:]))
            return

        def owner(path, ancestors):
            root, row = ancestors[0], ancestors[-1]
            key = path[-1]
            if part.startswith("news-"):
                return self.news, root.get("id")
            if part.startswith("stories-"):
                if path[0] == "advisories":
                    return self.reports, ancestors[1].get("id")
                if path[0] == "signals" and root.get("advisories"):
                    return self.reports, root["advisories"][0].get("id")
                if path[0] != "facts":
                    return self.news, root.get("id")
            if path[0] == "facts":
                ref = {"prior_claim": "prior_news_id", "later_claim": "latest_news_id"}.get(key)
                return self.news, (ref and row.get(ref)) or row.get("news_id")
            if path[:2] in (("news_page", "items"), ("recent", "items")):
                return self.news, row.get("id")
            if part == "scorecard" and path[0] == "rows":
                return self.reports, ancestors[1].get("id")
            if part == "home":
                if path[0] in ("advisories", "alerts"):
                    record = ancestors[1]
                    return self.reports, record.get("advisory_id") or record.get("id")
                if path[0] == "watchlist" and path[1] == "advisory":
                    return self.reports, ancestors[2].get("id")
                if path[0] == "plan":
                    for stock in root["watchlist"]:
                        if stock["symbol"] == ancestors[1]["symbol"]:
                            return self.reports, (stock.get("advisory") or {}).get("id")
            if part.startswith("stock-"):
                if path[:2] in (("background", "notes"), ("background", "archived")):
                    return self.notes, row.get("id")
                if path[0] == "history":
                    return self.reports, ancestors[1].get("id")
                if path[0] in ("advisory", "plan") or path[:2] == ("background", "brief"):
                    return self.reports, (root.get("advisory") or {}).get("id")
                if path[:3] == ("news_flow", "risk", "highest"):
                    return self.reports, row.get("id")
            return None, None

        def visit(node, path=(), ancestors=()):
            if isinstance(node, dict):
                for key, child in node.items():
                    visit(child, (*path, key), (*ancestors, node))
            elif isinstance(node, list):
                for child in node:
                    visit(child, path, ancestors)
            elif isinstance(node, str) and (path, node) in failures:
                group, number = owner(path, ancestors)
                if group is None or type(number) is not int or number <= 0:
                    self.unassigned = True
                else:
                    group.add(number)

        visit(raw)

    def decision(self) -> dict:
        if self.unassigned or not (self.news or self.reports or self.notes):
            return {}
        return {"news": sorted(self.news), "reports": sorted(self.reports), "notes": sorted(self.notes)}


def dependencies(report) -> set[int]:
    """All cited articles, including old observations outside the recent-story sidebar."""
    ctx = json.loads(report["context"])
    ids = set(json.loads(report["news_ids"]))
    ids.update(row["id"] for row in ctx.get("news") or [])
    ids.update(
        row["id"] for row in (ctx.get("sources") or {}).values() if row["kind"] == "news" and row.get("id")
    )
    for row in ctx.get("observations") or []:
        ids.update(row[k] for k in ("news_id", "prior_news_id") if row.get(k))
    return ids


def _changed_mask(new, old) -> bool:
    # A newly hidden passage must never be replaced by an earlier reading.
    return any(isinstance(v, str) and MASK in v and old[k] != v for k, v in dict(new).items())


def _insert(db, table, row):
    fields = ",".join(row)
    placeholders = ",".join("?" for _ in row)
    db.execute(f"INSERT INTO {table} ({fields}) VALUES ({placeholders})", tuple(row.values()))


def _restore_news(db, previous, new) -> bool:
    """Keep the previous story with its own versions and claims or keep none of it."""
    key = new["id"]
    old = previous.execute("SELECT * FROM news WHERE id=?", (key,)).fetchone()
    identity = ("uid", "source", "published_at", "url", "symbols")
    if not old or any(old[k] != new[k] for k in identity) or _changed_mask(new, old):
        return False
    if not old["url"] and old["fetched_at"] != new["fetched_at"]:
        return False
    # Version numbers are local to the export. Match the original version
    # within this article and map its claims to the current display sequence.
    sql = "SELECT * FROM news_versions WHERE news_id=? ORDER BY id"
    current = {r["digest"]: r for r in db.execute(sql, (key,))}
    versions = []
    for row in previous.execute(sql, (key,)):
        match = current.get(row["digest"])
        if not match or _changed_mask(match, row):
            return False
        claims = "SELECT * FROM fact_claims WHERE version_id=?"
        if any(MASK in c["claim"] for c in db.execute(claims, (match["id"],))):
            return False
        versions.append((dict(row) | {"id": match["id"]}, list(previous.execute(claims, (row["id"],)))))
    db.execute("DELETE FROM news WHERE id=?", (key,))
    _insert(db, "news", dict(old))
    for symbol in json.loads(old["symbols"]):
        db.execute("INSERT INTO news_symbols VALUES (?,?)", (symbol, key))
    for version, facts in versions:
        _insert(db, "news_versions", version)
        for fact in facts:
            _insert(db, "fact_claims", dict(fact) | {"version_id": version["id"]})
    return True


def _restore_report(db, previous, new, origin, missing) -> bool:
    # A sequence number on its own is never a match. Do not resurrect
    # removed sources or a different privacy projection.
    old = previous.execute(
        "SELECT a.* FROM advisories a JOIN display_origins o ON o.advisory_id=a.id WHERE o.origin=?",
        (origin,),
    ).fetchone()
    if (
        not old
        or any(old[k] != new[k] for k in ("symbol", "created_at", "trigger", "news_ids"))
        or dependencies(old) != dependencies(new)
        or dependencies(old) & missing
        # A stricter review can drop fields or sentences with no MASK.
        # Never restore the prose that failed the current review.
        or any(old[k] != new[k] for k in ("analysis", "context"))
        or _changed_mask(new, old)
    ):
        return False
    # Use current local note numbers. A note that was withdrawn or edited
    # after approval must never be restored from a previous copy.
    note_sql = "SELECT symbol,created_at,date,kind,text,id FROM background_notes WHERE advisory_id=?"
    live = {tuple(row)[:-1]: row["id"] for row in db.execute(note_sql, (new["id"],))}
    retained = {tuple(row)[:-1] for row in previous.execute(note_sql, (old["id"],))}
    if not retained <= live.keys():
        return False
    # Only the independently reviewed, public columns. The generic store
    # also has private plan overrides which are never eligible for reuse.
    fields = "stance conviction importance headline price benchmark_price analysis context model".split()
    assignments = ",".join(k + "=?" for k in fields)
    db.execute(f"UPDATE advisories SET {assignments} WHERE id=?", (*[old[k] for k in fields], new["id"]))
    db.executemany(
        "DELETE FROM background_notes WHERE id=?", ((live[key],) for key in live.keys() - retained)
    )
    return True


def _ids(values):
    if not isinstance(values, list) or any(type(v) is not int or v <= 0 for v in values):
        raise ValueError("invalid review decision")
    return set(values)


def project(
    path: Path,
    rejected: dict,
    *,
    previous: Path | None = None,
    skip: dict | None = None,
    interrupted: set[int] | None = None,
) -> dict[str, list[int]]:
    """Filter only a temporary render copy. Preserve holes so links cannot change meaning."""
    news = _ids(rejected["news"])
    reports = _ids(rejected["reports"])
    notes = _ids(rejected["notes"])
    skip = skip or {"news": [], "reports": [], "notes": []}
    skip_reports = set(skip["reports"])
    if not (news or reports or notes):
        raise ValueError("empty review decision")
    prior = (
        closing(sqlite3.connect(previous.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))
        if previous
        else nullcontext()
    )
    with closing(sqlite3.connect(path)) as db, prior as old, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if old:
            old.row_factory = sqlite3.Row
            old.execute("PRAGMA trusted_schema=OFF")
        origins = dict(db.execute("SELECT advisory_id,origin FROM display_origins"))
        for key in notes:
            note = db.execute("SELECT advisory_id FROM background_notes WHERE id=?", (key,)).fetchone()
            if not note:
                raise ValueError("unknown background note")
            reports.add(note[0])
            if key in skip["notes"]:
                skip_reports.add(note[0])
        if not reports <= origins.keys():
            raise ValueError("unknown report")
        missing = set()
        for key in sorted(news):
            row = db.execute("SELECT * FROM news WHERE id=?", (key,)).fetchone()
            if not row:
                raise ValueError("unknown article")
            if not old or key in skip["news"] or not _restore_news(db, old, row):
                missing.add(key)
                db.execute("DELETE FROM news WHERE id=?", (key,))
        latest_visible: dict[str, int] = {}
        for row in db.execute("SELECT * FROM advisories ORDER BY id").fetchall():
            key = row["id"]
            if key not in reports and not dependencies(row) & news:
                latest_visible[row["symbol"]] = key
                continue
            reports.add(key)
            if old and key not in skip_reports and _restore_report(db, old, row, origins[key], missing):
                latest_visible[row["symbol"]] = key
                continue
            # Mark only the prior visible row, never the hidden report's identity or clock.
            if interrupted is not None and row["symbol"] in latest_visible:
                interrupted.add(latest_visible[row["symbol"]])
            db.execute("DELETE FROM background_notes WHERE advisory_id=?", (key,))
            db.execute(
                "DELETE FROM analysis_attempts WHERE job_id IN "
                "(SELECT id FROM analysis_jobs WHERE advisory_id=?)",
                (key,),
            )
            db.execute("DELETE FROM analysis_jobs WHERE advisory_id=?", (key,))
            db.execute("DELETE FROM advisories WHERE id=?", (key,))
        # Let the product rebuild the rest (plans, alerts, search, timing,
        # markers and statistics) from just the selected rows.
        for (symbol,) in db.execute("SELECT symbol FROM watchlist ORDER BY symbol"):
            latest = db.execute(
                "SELECT analysis,created_at FROM advisories WHERE symbol=? ORDER BY id DESC LIMIT 1",
                (symbol,),
            ).fetchone()
            db.execute("DELETE FROM background WHERE symbol=?", (symbol,))
            if latest:
                db.execute(
                    "INSERT INTO background(symbol,brief,updated_at) VALUES (?,?,?)",
                    (symbol, json.loads(latest[0]).get("background_brief", "").strip(), latest[1]),
                )
        if (
            db.execute("PRAGMA foreign_key_check").fetchone()
            or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        ):
            raise ValueError("broken review projection")
        return {"news": sorted(news), "reports": sorted(origins[k] for k in reports)}
