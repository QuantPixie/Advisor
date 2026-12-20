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
from pathlib import Path

from advisor.store import Store

from .archive import populate
from .bundle import follow, seal
from .presentation import render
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
        reviewer = LocalReview(model, cache / "scores.sqlite3", device=device)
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


def publishable(reviewed: Path, market: Path, directory: Path) -> dict:
    """Use the product read models on a disposable copy, then seal one complete set."""
    _private(directory)
    if directory.resolve() in (market.resolve(), reviewed.parent.resolve()):
        raise ValueError("use a dedicated display directory")
    if reviewed.is_symlink() or not reviewed.is_file() or os.access(reviewed, os.W_OK):
        raise ValueError("mount the reviewed database read-only")
    with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as stage:
        shutil.copyfile(reviewed, Path(data) / "advisor.sqlite3")
        asyncio.run(render(Path(data), market, Path(stage)))
        index = seal(Path(stage), directory)
        return {"documents": len(index["files"]), "asof": index["asof"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--licensed-display", action="store_true", required=True)
    stages = parser.add_subparsers(dest="stage", required=True)
    first = stages.add_parser("review")
    for name in ("source", "model", "cache", "output"):
        first.add_argument("--" + name, type=Path, required=True)
    first.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    second = stages.add_parser("render")
    second.add_argument("--reviewed", type=Path, required=True)
    for stage in (second, stages.add_parser("tape")):
        stage.add_argument("--market", type=Path, required=True)
        stage.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if any(interface != "lo" for _, interface in socket.if_nameindex()):
        parser.error("run in an isolated network namespace")
    if any(k.startswith(("ADVISOR_", "ALPACA_", "APCA_", "OPENAI_")) for k in os.environ):
        parser.error("clear the operator environment first")
    if args.stage == "review":
        result = review(args.source, args.model, args.cache, args.output, args.device)
    elif args.stage == "render":
        result = publishable(args.reviewed, args.market, args.directory)
    else:
        _private(args.directory)
        if args.directory.resolve() == args.market.resolve():
            parser.error("keep the display separate from the market source")
        follow(args.market, args.directory)
        return
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
