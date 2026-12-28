"""Offline stages of the opt-in public display.

Run each stage in a separate filesystem and network namespace. Review can see
the read-only source database and a local model. Render can see only the
reviewed DB and market files. The tape never needs either DB. None of these
commands may have a delivery key, dashboard environment or network route.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import stat
import tempfile
import time
from pathlib import Path

from advisor.store import Store

from . import editions
from .archive import populate
from .bundle import TTL, follow, mark_review, seal
from .items import Rejected
from .presentation import read, render
from .results import activate
from .reviewer import LocalReview

EMPTY = (
    "orders",
    "standing_orders",
    "settings",
    "assistant",
    "discussion",
    "portfolio_grants",
    "intraday_runs",
    "model_calls",
    "plan_steps",
)


def _private(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("provide a separate owner-only directory")


def review(source: Path, model: Path, cache: Path, output: Path, device: str = "cuda") -> dict:
    """Atomically create a new file and refuse to overwrite any existing database."""
    _private(output.parent)
    _private(cache)
    if output.exists() or output.is_symlink() or any(output.parent.glob(output.name + "-*")):
        raise FileExistsError("provide an unused output path")
    if source.is_symlink() or not source.is_file() or os.access(source, os.W_OK):
        raise ValueError("mount the Advisor DB read-only")
    if cache.resolve() in (output.parent.resolve(), source.parent.resolve()):
        raise ValueError("keep review cache and database directories separate")
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        reviewer = LocalReview(model, cache / "qwen4.sqlite3", device=device)
        fresh = Path(work) / "advisor.sqlite3"
        store = Store(fresh)
        try:
            audit = populate(source, store, reviewer)
            if store.scalar("PRAGMA integrity_check") != "ok" or any(
                store.scalar("SELECT count(*) FROM " + table) for table in EMPTY
            ):
                raise ValueError("failed presentation database check")
        finally:
            store.close()
            reviewer.db.close()
        if Path(str(fresh) + "-wal").exists():
            raise ValueError("uncheckpointed presentation database")
        os.link(fresh, output)
        return audit


def prepare_display(
    reviewed: Path,
    market: Path,
    target: Path,
    *,
    selection: Path | None = None,
    previous: Path | None = None,
    candidate: Path | None = None,
    receipts: Path | None = None,
) -> None:
    """Build the unlocalized archive in a new, private, offline staging directory."""
    _private(target)
    if target.resolve() in (market.resolve(), reviewed.parent.resolve()) or any(target.iterdir()):
        raise ValueError("use a dedicated empty staging directory")
    if reviewed.is_symlink() or not reviewed.is_file() or os.access(reviewed, os.W_OK):
        raise ValueError("mount the reviewed database read-only")
    if previous and not selection:
        raise ValueError("a prior copy requires an item decision")
    if receipts and (
        os.access(receipts, os.W_OK)
        or receipts.resolve() in {target.resolve(), market.resolve(), reviewed.parent.resolve()}
    ):
        raise ValueError("mount the separate publication receipts read-only")
    if candidate:
        _private(candidate.parent)
        if candidate.parent.resolve() in (target.resolve(), market.resolve(), reviewed.parent.resolve()):
            raise ValueError("separate private candidate directory required")
    with tempfile.TemporaryDirectory() as data:
        snapshot, info = reviewed, {}
        interrupted: set[int] = set()
        if selection:
            if selection.is_symlink() or os.access(selection, os.W_OK):
                raise ValueError("mount the item decision read-only")
            snapshot = Path(data) / "selected.sqlite3"
            shutil.copyfile(reviewed, snapshot)
            info = editions.filter_copy(
                snapshot, json.loads(selection.read_bytes()), previous, interrupted=interrupted
            )
        shutil.copyfile(snapshot, Path(data) / "advisor.sqlite3")
        asof = info.get("request", {}).get("asof")
        asyncio.run(
            render(Path(data), market, target, confirmations=receipts, asof=asof, interrupted=interrupted)
        )
        editions.record(target, snapshot, info, candidate)


def publishable(reviewed: Path, market: Path, directory: Path, *, receipts: Path | None = None) -> dict:
    """Original single-archive deployment, for sites without an offline translator."""
    _private(directory)
    if directory.resolve() in (market.resolve(), reviewed.parent.resolve()):
        raise ValueError("use a dedicated display directory")
    with tempfile.TemporaryDirectory() as stage:
        prepare_display(reviewed, market, Path(stage), receipts=receipts)
        index = seal(Path(stage), directory)
        return {"documents": len(index["files"]), "asof": index["asof"]}


def localize(
    source: Path,
    cache: Path,
    queue: Path,
    directory: Path,
    *,
    state: Path | None = None,
    attempted: bool = False,
) -> dict:
    """Seal both languages or atomically leave a queue for a separate offline job.

    No source file, document key, database, record ID or delivery credentials
    are sent to the translation worker. The worker never writes the display.
    """
    from .localization import Languages, catalogue, read_targets

    for folder in (source, queue.parent, directory):
        _private(folder)
    roots = {p.resolve() for p in (source, queue.parent, directory, cache.parent)}
    if len(roots) != 4 or queue.is_symlink():
        raise ValueError("separate the archive, translation input, cache and display")
    if os.access(source, os.W_OK) or (cache.exists() and os.access(cache, os.W_OK)):
        raise ValueError("mount the source archive and translation cache read-only")
    rejected = Rejected() if state else None
    info = {}
    if state:
        _private(state)
        if state.resolve() in roots or queue.name == "ready.json":
            raise ValueError("separate the private review state")
        info = read(source, ".reviewed")
    elif attempted or "held" in read(source, "index"):
        raise ValueError("item review needs private state")
    prior_phrases = editions.approved_phrases(state, directory) if state else frozenset()
    languages = Languages(read_targets(cache), prior=prior_phrases)
    with tempfile.TemporaryDirectory() as stage:
        audit = catalogue(source, Path(stage), languages, rejected=rejected)
        if state:
            audit["ready"] = editions.ready(
                state, queue.parent, languages.pending, attempted=attempted, now=int(time.time())
            )
        # The filtered pass must not clear the unresolved original phrases.
        if "request" not in info or languages.pending:
            jobs = json.loads(queue.read_bytes()) if "request" in info else {}
            jobs.update(languages.pending)
            with tempfile.NamedTemporaryFile(dir=queue.parent, delete=False) as pending:
                pending.write(json.dumps(jobs, ensure_ascii=False).encode())
            os.replace(pending.name, queue)
        if languages.pending:
            if state and rejected is not None:
                audit["selectable"] = editions.select(state, source, directory, rejected)
            return audit
        if state:
            now = int(time.time())
            if not now - TTL + 90 <= read(source, "index")["asof"] <= now + 30:
                raise ValueError("stale review, prepare a fresh reading")
        if state and "request" in info:
            prior = info["request"]["prior"]
            if prior and editions.prior_edition(state, directory) != prior:
                raise ValueError("superseded prior edition")
            audit["held"] = read(source, "index")["held"]
        result = seal(Path(stage), directory)
        if state:
            editions.accept(state, source, directory, result, languages.verified)
        return {**audit, "documents": len(result["files"]), "asof": result["asof"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--licensed-display", action="store_true", required=True)
    stages = parser.add_subparsers(dest="stage", required=True)
    stages.add_parser("init-receipts").add_argument("--receipts", type=Path, required=True)
    first = stages.add_parser("review")
    for name in ("source", "model", "cache", "output"):
        first.add_argument("--" + name, type=Path, required=True)
    first.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    second = stages.add_parser("render")
    prepare = stages.add_parser("prepare")
    bilingual = stages.add_parser("localize")
    for name in ("selection", "previous", "candidate"):
        prepare.add_argument("--" + name, type=Path)
    bilingual.add_argument("--state", type=Path)
    bilingual.add_argument("--attempted", action="store_true")
    stages.add_parser("review-pending").add_argument("--directory", type=Path, required=True)
    for name in ("source", "cache", "queue", "directory"):
        bilingual.add_argument("--" + name, type=Path, required=True)
    for stage in (second, prepare):
        stage.add_argument("--reviewed", type=Path, required=True)
        stage.add_argument("--receipts", type=Path)
    for stage in (second, prepare, stages.add_parser("tape")):
        stage.add_argument("--market", type=Path, required=True)
        stage.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if any(interface != "lo" for _, interface in socket.if_nameindex()):
        parser.error("run in an isolated network namespace")
    if any(k.startswith(("ADVISOR_", "ALPACA_", "APCA_", "OPENAI_")) for k in os.environ):
        parser.error("clear the operator environment first")
    if args.stage == "init-receipts":
        activate(args.receipts, int(time.time()))
        return
    if args.stage == "review":
        result = review(args.source, args.model, args.cache, args.output, args.device)
    elif args.stage == "prepare":
        prepare_display(
            args.reviewed,
            args.market,
            args.directory,
            selection=args.selection,
            previous=args.previous,
            candidate=args.candidate,
            receipts=args.receipts,
        )
        return
    elif args.stage == "review-pending":
        _private(args.directory)
        result = {"retained": mark_review(args.directory)}
    elif args.stage == "localize":
        result = localize(
            args.source, args.cache, args.queue, args.directory, state=args.state, attempted=args.attempted
        )
    elif args.stage == "render":
        result = publishable(args.reviewed, args.market, args.directory, receipts=args.receipts)
    else:
        _private(args.directory)
        if args.directory.resolve() == args.market.resolve():
            parser.error("keep the display separate from the market source")
        follow(args.market, args.directory)
        return
    print(json.dumps(result, sort_keys=True))
    if result.get("missing"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
