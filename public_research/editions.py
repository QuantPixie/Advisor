"""Private handoff between the isolated display renderer and bilingual verifier."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .bundle import DIGEST, digest, expected
from .items import Rejected, project
from .presentation import read, write


def fingerprint(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid review file")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def prior_edition(state: Path, directory: Path) -> dict:
    """Use only the local copy bound to the intact, currently approved bilingual seal."""
    receipt, manifest = state / "accepted.json", directory / "current.json"
    if not receipt.exists() or not manifest.exists():
        return {}
    prior = read(state, "accepted")
    if prior["manifest"] != fingerprint(manifest):
        return {}
    current = read(directory, "current")
    files = current.get("files")
    if not files:
        return {}
    library = directory / "library"
    for key in files.values():
        if not DIGEST.fullmatch(key) or fingerprint(library / (key + ".json")) != key:
            raise ValueError("broken prior publication seal")
    index = read(library, files["index"])
    if index.get("languages") != ["en", "zh"] or set(files) != expected(index):
        raise ValueError("incomplete prior edition")
    return prior


def select(state: Path, source: Path, directory: Path, rejected: Rejected) -> bool:
    """The translator must never see the item list or the database receipts."""
    decision = rejected.decision()
    info = read(source, ".reviewed")
    request = {}
    if decision:
        if "request" in info:
            # Filtering can expose older captions or a new comparison. Add
            # only their owners and retry from the same unmodified input.
            request = info["request"]
            for kind in ("news", "reports", "notes"):
                request["items"][kind] = sorted(set(request["items"][kind]) | set(decision[kind]))
                request["skip"][kind] = sorted(set(request["skip"][kind]) | set(decision[kind]))
        else:
            request = {
                "database": info["database"],
                "asof": read(source, "index")["asof"],
                "prior": prior_edition(state, directory),
                "items": decision,
                "skip": {"news": [], "reports": [], "notes": []},
            }
    write(state, "selection", request)
    return bool(request)


def filter_copy(
    database: Path, request: dict, previous: Path | None, *, interrupted: set[int] | None = None
) -> dict:
    if not request or fingerprint(database) != request["database"]:
        raise ValueError("review decision for another database")
    prior = request["prior"]
    if previous and (not prior or fingerprint(previous) != prior["database"]):
        previous = None
    if previous and os.access(previous, os.W_OK):
        raise ValueError("mount the retained copy read-only")
    rows = project(
        database, request["items"], previous=previous, skip=request["skip"], interrupted=interrupted
    )
    earlier = prior.get("since", {})
    identities = (f"{kind}-{key}" for kind, ids in rows.items() for key in ids)
    since = {key: earlier.get(key, request["asof"]) for key in identities}
    return {"since": since, "request": request, "rows": rows}


def record(stage: Path, database: Path, info: dict, candidate: Path | None) -> None:
    """Preserve the source reading time and the first continuous hold for each item."""
    if info:
        index = read(stage, "index")
        index["asof"] = info["request"]["asof"]
        counts = {kind: len(ids) for kind, ids in info.pop("rows").items()}
        index["held"] = {**counts, "since": min(info["since"].values())}
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            ids = [row[0] for row in db.execute("SELECT id FROM advisories ORDER BY id")]
        if ids and ids[-1] != len(ids):
            index["report_ids"] = ids
        expected(index)
        write(stage, "index", index)
    if candidate:
        # The rendered database is private, including when all its projected
        # documents pass. It is never placed in the archive or output folder.
        with database.open("rb") as src, candidate.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    write(stage, ".reviewed", {**info, "database": fingerprint(database)})


def _rules() -> str:
    """A code, interpreter or Unicode rules change requires fresh phrase checks."""
    policy = hashlib.sha256(sys.version.encode())
    for path in sorted(Path(__file__).parent.glob("*.py")):
        policy.update(path.name.encode())
        policy.update(fingerprint(path).encode())
    return policy.hexdigest()


def approved_phrases(state: Path, directory: Path) -> frozenset[str]:
    """A cache miss costs a full recheck. No text or model input is stored here."""
    try:
        current = fingerprint(directory / "current.json")
        prior = read(state, "accepted")
        if prior["manifest"] != current or prior.get("rules") != _rules():
            return frozenset()
        data = (state / "phrases.json").read_bytes()
        if digest(data) == prior.get("phrases"):
            return frozenset(json.loads(data))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return frozenset()


def accept(state: Path, source: Path, directory: Path, manifest: dict, verified: set[str]) -> None:
    info = read(source, ".reviewed")
    current = (directory / "current.json").read_bytes()
    if json.loads(current) != manifest:
        raise ValueError("superseded review")
    write(state, "phrases", sorted(verified))
    write(
        state,
        "accepted",
        {
            "database": info["database"],
            "manifest": digest(current),
            "rules": _rules(),
            "phrases": fingerprint(state / "phrases.json"),
            "since": info.get("since", {}),
        },
    )
    (state / "selection.json").unlink(missing_ok=True)


def ready(state: Path, folder: Path, pending: dict, *, attempted: bool, now: int) -> int:
    """Retry only unresolved phrases actually attempted, without delaying unseen work.

    The renderer still checks the entire translation cache every cycle. An
    approved correction therefore takes effect immediately, even during backoff.
    """
    attempted_jobs = read(folder, "ready") if attempted else {}
    retries = read(state, "retries") if (state / "retries.json").exists() else {}
    retries = {k: v for k, v in retries.items() if v["at"] >= now - 86400}
    due = {}
    for key, job in pending.items():
        entry = retries.get(key, {})
        if entry.get("private") != job[2]:
            entry = {}
        if attempted_jobs.get(key) == list(job):
            delay = min(86400, 2 * entry.get("delay", 1800))
            retries[key] = {"delay": delay, "at": now + delay, "private": job[2]}
        elif entry.get("at", 0) <= now:
            due[key] = job
    write(state, "retries", retries)
    write(folder, "ready", due)
    return len(due)
