"""Run separately on a trusted operator host. No incoming socket and no dashboard settings."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import time
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from advisor.sources import SourceError
from advisor.store import Store

from .api import Operator
from .broker import Paper, PaperHttp
from .ledger import launch
from .model import SafetyStop, require


async def publish(key: Ed25519PrivateKey, snapshot: dict) -> None:
    payload = json.dumps(snapshot, separators=(",", ":"), allow_nan=False).encode()
    signature = base64.b64encode(key.sign(payload)).decode("ascii")
    # Never use a broker client or broker headers to publish.
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=12) as client:
        response = await client.put(
            "https://quantpixie.com/_publish/demo",
            content=payload,
            headers={"X-Demo-Signature": signature, "Content-Type": "application/json"},
        )
        if response.status_code != 204:
            raise RuntimeError(f"snapshot rejected (HTTP {response.status_code})")


async def cycle(operator: Operator, key: Ed25519PrivateKey) -> int:
    """A failed read or publication prevents execution. A conflict latches PAUSE."""
    try:
        now, opened, book = await operator.observe()
        value = operator.snapshot(now, opened, book)
    except Exception as error:
        if not isinstance(error, (SourceError, httpx.HTTPError)):
            operator.stop()
        print("paper read suspended", type(error).__name__, flush=True)
        previous = operator.store.one("SELECT value FROM publications WHERE id=1")
        if previous and int(time.time()) > previous["value"]["asof"]:
            await publish(key, previous["value"] | {"asof": int(time.time()), "state": "paused"})
        return 60
    await publish(key, value)
    if opened:
        try:
            await operator.act(now, opened, book)
        except Exception as error:
            operator.stop()
            print("paper execution suspended", type(error).__name__, flush=True)
    print("published", value["asof"], value["state"], flush=True)
    return 60 if opened else 180


def ledger_path(directory: Path, mode: str) -> Path:
    require(directory.is_dir() and not directory.stat().st_mode & 0o077, "state directory must be private")
    path = directory / "paper.sqlite3"
    require(mode == "launch" or path.is_file(), "launch first")
    require(not path.is_symlink(), "unsafe state location")
    return path


async def run(directory: Path, mode: str) -> None:
    import fcntl

    path = ledger_path(directory, mode)
    with (directory / "operator.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        http = PaperHttp()
        store = Store(path)
        try:
            store.execute("PRAGMA synchronous=FULL")
            paper = Paper(http, os.environ.pop("DEMO_PAPER_KEY"), os.environ.pop("DEMO_PAPER_SECRET"))
            if mode == "launch":
                await launch(store, paper, os.environ["DEMO_ACCOUNT_DIGEST"])
                print("Inception recorded. No orders sent.")
                return
            operator = Operator(store, paper, directory)
            if mode == "check":
                stamp, opened, book = await operator.observe()
                print(
                    "paper account verified",
                    stamp,
                    "open" if opened else "closed",
                    "paused" if not operator.ready() else "ready",
                    len(book.positions),
                    "positions",
                )
                return
            key_file = directory / "publish.key"
            require(not key_file.stat().st_mode & 0o077, "unsafe signing key permissions")
            key = Ed25519PrivateKey.from_private_bytes(key_file.read_bytes())
            while True:
                try:
                    delay = await cycle(operator, key)
                except (httpx.HTTPError, RuntimeError) as error:
                    print(
                        "publication unavailable; skipping paper decisions", type(error).__name__, flush=True
                    )
                    delay = 60
                await asyncio.sleep(delay)
        finally:
            store.close()
            await http.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["launch", "check", "operate"])
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    try:
        asyncio.run(run(args.state.resolve(), args.mode))
    except SafetyStop as error:
        raise SystemExit(f"paper operation blocked: {error}") from None
    except Exception as error:
        raise SystemExit(f"paper operation unavailable ({type(error).__name__})") from None


if __name__ == "__main__":
    main()
