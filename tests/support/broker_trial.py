"""Interactive, isolated Alpaca paper trial. See docs/limits.md. No service or dotenv."""

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx

from advisor.access import Gate
from advisor.research import Research
from advisor.settings import ENV_OVERRIDES, Settings
from advisor.sources import Http
from advisor.sources.alpaca import DATA_URL, PAPER_URL, Alpaca
from advisor.sources.sec import Sec
from advisor.store import Store
from advisor.trading import Desk

ROOT = Path(__file__).resolve().parents[2]
STEPS = ("account", "limit", "lookup", "replace", "cancel", "fill", "partial", "reconnect")


class Stop(Exception):
    """No further writes, even if the order might not have arrived."""


def require(condition):
    if not condition:
        raise Stop


class PaperHttp(Http):
    async def request(self, method, url, **kwargs):
        require(url.startswith(PAPER_URL + "/") or (method == "GET" and url.startswith(DATA_URL + "/")))
        kwargs.update(follow_redirects=False, attempts=1)
        return await super().request(method, url, **kwargs)


class Paper(Alpaca):
    def __init__(self, http, key, secret, identity):
        super().__init__(http, key, secret)
        self._trading_urls = [PAPER_URL]  # never probe live, even after a refusal
        self.identity = identity

    async def require_unused(self):
        # Ask for all statuses, including filled, expired and cancelled orders.
        history = await self._trading("/v2/orders", {"status": "all", "limit": 1})
        require(history == [[]])

    async def account(self):
        row = await super().account()
        require(row.get("paper") is True and self.identity and row.get("id") == self.identity)
        return row


def confirm(summary):
    require(input(f"Alpaca paper · {summary}\nType YES to confirm this action: ") == "YES")


def revision():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, env={"PATH": os.defpath}).strip()

    require(not git("status", "--porcelain=v1", "--untracked-files=normal"))
    return git("rev-parse", "HEAD")


async def trial(directory, symbol, cap, shares, prefix, *, transport=None, ask=confirm):
    require(
        directory.is_absolute() and directory.resolve() == directory and not directory.is_relative_to(ROOT)
    )
    commit = revision()
    directory.mkdir(mode=0o700)
    record = dict(
        id=uuid.uuid4().hex,
        date=datetime.now(UTC).date().isoformat(),
        environment="paper",
        broker="Alpaca",
        order_type="limit",
        commit=commit,
        steps={},
    )

    def save():
        (directory / "trial.json").write_text(json.dumps(record, indent=2) + "\n")

    @contextmanager
    def step(name):
        started = time.monotonic()
        result = record["steps"][name] = {"status": "unknown", "ms": None}
        save()
        try:
            yield
        except Stop:
            if name == "account":
                result["status"] = "failed"
            raise
        else:
            result["status"] = "passed"
        finally:
            result["ms"] = round(1000 * (time.monotonic() - started))
            save()

    def connect():
        return PaperHttp("Advisor paper trial", transport or httpx.AsyncHTTPTransport(trust_env=False))

    guard = ExitStack()
    http = connect()
    try:
        with step("account"):
            require(re.fullmatch(r"QP_TRIAL_[A-Z0-9_]+", prefix) and re.fullmatch("[A-Z]{1,5}", symbol))
            require(0 < cap <= 100 and shares in (1, 2))
            # Settings would read these automatically. Refuse by name before opening any secret.
            require(set(ENV_OVERRIDES.values()).isdisjoint(iter(os.environ)))
            key, secret, identity, password = (
                os.environ[prefix + "_" + k] for k in ("KEY", "SECRET", "ACCOUNT", "PASSWORD")
            )
            require(key.startswith("PK") and secret and identity and len(password) >= 12)
            broker = Paper(http, key, secret, identity)
            store = Store(directory / "private.sqlite3")
            guard.callback(store.close)
            settings = Settings(store)
            gate = Gate(store, password)
            research = Research(store, broker, Sec(http, store, ""), broker)
            _, positions = await research.read_positions(broker)
            require(not positions and not broker.held_options() and not await broker.open_orders(""))
            await broker.require_unused()
            require((await broker.clock())["open"])
            store.add_watch(symbol, symbol, None)
            watch = store.watch(symbol)
            desk = Desk(store, settings, research, lambda: gate.required)
            settings.update({"trading": {"enabled": True}})

        async def order(price, qty, old=None):
            require(0 < price * qty <= cap and (await broker.clock())["open"])
            if old:
                shown = await desk.prepare_change(watch, old, {"limit_price": price})
                send = desk.submit_change
            else:
                ticket = dict(side="buy", type="limit", shares=qty, limit_price=price, time_in_force="day")
                shown = await desk.prepare(watch, ticket)
                send = desk.submit
            require(shown["paper"] is True)
            ask("\n".join([shown["summary"], *shown["cautions"]]))
            client = shown["confirmation"]
            placed = await send(watch, client)
            require(
                placed.get("id")
                and placed.get("client_order_id") == client
                and placed.get("status")
                in {"new", "accepted", "pending_new", "pending_replace", "filled", "partially_filled"}
            )
            return client, placed["id"], price, qty

        async def verify(ref, statuses):
            client, ident, price, qty = ref
            row = await broker.find_order(client)
            require(
                row
                and row["id"] == ident
                and row["client_order_id"] == client
                and row["symbol"] == symbol
                and row["side"] == "buy"
                and row["type"] == "limit"
                and row["limit_price"] == price
                and row["shares"] == qty
                and row["status"] in statuses
                and row["filled"] is not None
            )
            return row

        with step("limit"):
            quote = (await broker.quotes([symbol]))[symbol]
            require(broker.execution_quotes)
            bid = quote["bid"]
            first = await order(round(bid * 0.95, 2), 1)
        with step("lookup"):
            require((await verify(first, {"new", "accepted"}))["filled"] == 0)
        with step("replace"):
            changed = await order(round(bid * 0.96, 2), 1, first[1])
            require((await verify(changed, {"new", "accepted"}))["filled"] == 0)
            require((await verify(first, {"replaced"}))["filled"] == 0)
        with step("cancel"):
            ask(f"Cancel {symbol} buy 1 @ {changed[2]:.2f}")
            await broker.account()
            await desk.cancel(changed[1])
            require((await verify(changed, {"canceled"}))["filled"] == 0)
        with step("fill"):
            quote = (await broker.quotes([symbol]))[symbol]
            last = await order(round(quote["ask"], 2), shares)
            for _ in range(30):
                lookup_start = time.monotonic()
                row = await verify(last, {"new", "accepted", "pending_new", "partially_filled", "filled"})
                if row["status"] == "filled":
                    require(row["filled"] == shares)
                    break
                if row["status"] == "partially_filled" and "partial" not in record["steps"]:
                    require(0 < row["filled"] < shares)
                    record["steps"]["partial"] = {
                        "status": "passed",
                        "ms": round(1000 * (time.monotonic() - lookup_start)),
                    }
                    save()
                await asyncio.sleep(1)
            else:
                raise Stop
        with step("reconnect"):
            await http.close()
            http = connect()
            broker = Paper(http, key, secret, identity)
            await broker.account()
            require((await verify(last, {"filled"}))["filled"] == shares)
    finally:
        guard.close()
        await http.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--cap", required=True, type=float, help="USD, use 10 for a small trial")
    parser.add_argument("--shares", type=int, default=1, choices=(1, 2))
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(trial(**vars(args)))
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            "Stopped. Check the original paper account and receipts before any further action."
        ) from None
