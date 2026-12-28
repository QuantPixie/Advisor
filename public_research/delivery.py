"""Send the sealed display from a separate network process, never the private source.

No model, dashboard, original store or market credentials may be mounted here.
Only use this publisher for data licensed for redistribution to site visitors.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import stat
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .bundle import DIGEST, DOCUMENT, MAX_BYTES, TTL, digest, fixed, pending_review
from .presentation import read
from .results import acknowledge, assembled, identity, receipts

URL = "https://quantpixie.com/_publish/view"
SCOPE = "advisor-view-v2"
LIMIT = 3 * 1024 * 1024
BATCH = 1024 * 1024  # Keep validation work bounded even with many small reports.
MARKET_POLL = 10


def market_interval(name: str) -> int:
    # One quote snapshot, six 1-minute charts and 39 longer charts give a
    # steady rate of 28,512 market rows per day if all change continuously.
    if name == "pulse":
        return MARKET_POLL
    return 60 if name.endswith(("-1m", "-1m-ext")) else 300


def chunks(rows: Iterable[tuple[str, str]]) -> Iterator[list]:
    items: list = []
    used = 0
    for name, text in rows:
        size = len(json.dumps([name, text], ensure_ascii=False).encode()) + 1
        if size > LIMIT:
            raise ValueError("oversize document")
        if items and (used + size > BATCH or len(items) == 64):
            yield items
            items, used = [], 0
        used += size
        items.append([name, text])
    if items:
        yield items


def contents(path: Path) -> bytes:
    if path.is_symlink() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("unexpected display file")
    return path.read_bytes()


def recent(value: int) -> bool:
    return type(value) is int and int(time.time()) - TTL <= value <= int(time.time()) + 30


class TemporaryFailure(RuntimeError):
    """An idempotent update can be resumed from the server's missing-file list."""


class Publisher:
    def __init__(
        self,
        client: httpx.Client,
        key: Ed25519PrivateKey,
        *,
        follow: bool = False,
        confirmations: Path | None = None,
    ):
        self.client = client
        self.key = key
        self.follow = follow
        self.confirmations = confirmations
        self.due: dict[str, float] = {}
        self.committed = 0
        self.reviewed = 0
        self.seen: dict[str, int] = {}
        self.delivered: dict[str, tuple[str, int]] = {}

    def send(self, op: str, **payload):
        message = {"scope": SCOPE, "sent": int(time.time()), "op": op, **payload}
        body = gzip.compress(
            json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(),
            compresslevel=3,
            mtime=0,
        )
        if len(body) > MAX_BYTES:
            raise ValueError("unexpected batch size")
        signature = base64.b64encode(self.key.sign(body)).decode("ascii")
        reply = self.client.put(
            URL,
            content=body,
            headers={"X-Demo-Signature": signature, "Content-Type": "application/octet-stream"},
        )
        if reply.status_code != (200 if op == "begin" else 204):
            # Never log an upstream response body or the staged documents.
            code = " (CPU limit)" if b"1102" in reply.content[:8192] else ""
            failure = (
                TemporaryFailure if reply.status_code in {408, 429} or reply.is_server_error else RuntimeError
            )
            raise failure(f"{op} rejected ({reply.status_code}){code}")
        return reply.json() if op == "begin" else None

    def library(self, directory: Path) -> int:
        catalog = read(directory, "current")
        version, files = catalog["asof"], catalog["files"]
        if not all(fixed(k) and DIGEST.fullmatch(v) for k, v in files.items()):
            raise ValueError("invalid catalog")
        pending = pending_review(directory, catalog, int(time.time()))
        if pending and pending > self.reviewed:
            self.send("review", revision=version, index=files["index"], checked=pending)
            self.reviewed = pending
            return 0
        if pending:
            return 0
        if not recent(version):
            raise ValueError("stale or invalid catalog")
        if version <= self.committed:
            return 0

        def sealed(name):
            key = files[name]
            value = contents(directory / "library" / (key + ".json"))
            if digest(value) != key:
                raise ValueError("broken publication seal")
            return value.decode()

        record = json.loads(sealed("zh-scorecard")).get("record")
        if record != json.loads(sealed("en-scorecard")).get("record"):
            raise ValueError("inconsistent research records")
        if self.confirmations is None:
            if record and record["since"] is not None:
                raise ValueError("publisher needs the same --receipts as the renderer")
        else:
            if self.confirmations.resolve().is_relative_to(directory.resolve()):
                raise ValueError("keep receipts separate from the display")
            log = receipts(self.confirmations)
            if not record or record["since"] != log["since"]:
                raise ValueError("render with the current receipt directory")
            parts = json.loads(sealed("index")).get("result_parts", 0)
            record = assembled(record, [json.loads(sealed(f"results-{i}")) for i in range(1, parts + 1)])
            if any(
                row["confirmed"] and log["confirmed"].get(identity(row)) != row["confirmed"]
                for row in record["rows"]
            ):
                raise ValueError("publication log does not match the sealed receipts")

        requested = self.send("begin", revision=version, files=files)
        if (
            not isinstance(requested, list)
            or not all(type(k) is str and k in files for k in requested)
            or len(requested) != len(set(requested))
        ):
            raise ValueError("unexpected file request")

        for batch in chunks((name, sealed(name)) for name in requested):
            self.send("stage", revision=version, items=batch)
        if read(directory, "current") != catalog:
            raise ValueError("superseded render")
        self.send("commit", revision=version)
        if self.confirmations is not None:
            # A timeout is not a receipt. A later idempotent confirmation may
            # move the start forward, never back to the time the text was written.
            acknowledge(self.confirmations, record["rows"], int(time.time()))
        self.committed = version
        return len(requested)

    def market(self, directory: Path) -> int:
        started = time.monotonic()
        now = int(time.time())
        updates = {}
        sent = 0
        tape = directory / "pulse.json"
        if not tape.is_file():
            raise ValueError("display source withdrawn")

        def documents():
            for path in (tape, *sorted(directory.glob("chart-*.json"))):
                name = path.stem
                # Leave a deferred file unseen, so the next sweep sends the last
                # real reading even if no more events arrive in the meantime.
                if self.follow and started < self.due.get(name, started):
                    continue
                stamp = path.stat().st_mtime_ns
                if not DOCUMENT.fullmatch(name) or fixed(name) or self.seen.get(name) == stamp:
                    continue
                raw = contents(path)
                data = json.loads(raw)
                at = data.pop("asof")
                if not recent(at):
                    if name == "pulse":
                        raise ValueError("stale tape")
                    continue
                # Only the envelope time is redundant. The chart uses the
                # source's live.as_of to judge the first complete minute, even
                # when two consecutive reads have identical prices and volume.
                fingerprint = digest(json.dumps(data, separators=(",", ":")).encode())
                previous, last = self.delivered.get(name, ("", 0))
                if name != "pulse" and fingerprint == previous and 0 <= at - last < 300:
                    self.seen[name] = stamp
                    continue
                updates[name] = (stamp, fingerprint, at)
                yield name, raw.decode()

        for batch in chunks(documents()):
            self.send("market", items=batch)
            for name, _ in batch:
                self.seen[name], fingerprint, at = updates[name]
                self.delivered[name] = (fingerprint, at)
                if self.follow:
                    # A chart may be minutes old at startup. Count that time,
                    # but advance each slot by a full interval even on a late read.
                    period = market_interval(name)
                    age = 0 if name == "pulse" else min(period, max(0, now - at))
                    sampled = started - age
                    self.due[name] = max(self.due.get(name, sampled), sampled) + period
                sent += 1
        return sent


def deliver_forever(deliver, directory: Path, channel: str) -> None:
    """Recover from a failed batch by re-reading the most recent local version.

    A new begin only requests missing hashes. A duplicate commit is idempotent.
    Do not continue with old bytes if a newer version was sealed during a delay.
    """
    delay = 2
    while True:
        try:
            count = deliver(directory)
        except (TemporaryFailure, httpx.TransportError) as exc:
            # send() builds this message solely from the operation and HTTP
            # status. Transport exceptions may contain a URL or other details.
            reason = str(exc) if isinstance(exc, TemporaryFailure) else type(exc).__name__
            print(f"{channel} temporarily unavailable ({reason}), retry in {delay}s", flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 60)
            continue
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            # An absent, withdrawn, stale or locally damaged document must not
            # keep an old set fresh. A corrected generation may arrive later.
            print(f"{channel} held ({type(exc).__name__})", flush=True)
            time.sleep(30)
            continue
        delay = 2
        if channel == "library" and count:
            print(f"Updated {count} reviewed files", flush=True)
        time.sleep(2.0 if channel == "library" else MARKET_POLL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=("market", "library", "withdraw"))
    parser.add_argument("--licensed-display", action="store_true")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--follow", action="store_true")
    args = parser.parse_args()
    if args.channel != "withdraw" and (not args.licensed_display or not args.directory):
        parser.error("display authorization and an isolated presentation directory are required")
    if args.receipts and args.channel != "library":
        parser.error("only the library publisher may record acknowledgements")
    info = args.key.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        parser.error("expected a private signing key")
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    with httpx.Client(timeout=40, follow_redirects=False, trust_env=False) as client:
        publisher = Publisher(client, key, follow=args.follow, confirmations=args.receipts)
        if args.channel == "withdraw":
            publisher.send("withdraw")
            return
        deliver = publisher.library if args.channel == "library" else publisher.market
        if args.follow:
            deliver_forever(deliver, args.directory, args.channel)
        else:
            count = deliver(args.directory)
            print(f"Updated {count} reviewed files", flush=True)


if __name__ == "__main__":
    main()
