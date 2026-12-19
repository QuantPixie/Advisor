"""Local operator for a dedicated simulated account. There is deliberately no HTTP server."""

from __future__ import annotations

import json
import math
import secrets
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from advisor.access import Gate
from advisor.research import Research
from advisor.settings import Settings
from advisor.sources.sec import Sec
from advisor.store import Store
from advisor.trading import Desk

from .broker import EASTERN, Paper, when
from .ledger import Book, binding, number, ratio, reconcile
from .model import MAX_POSITIONS, MAX_WEIGHT, UNIVERSE, require


def window(now: int) -> str:
    # At most three decisions per session. Skip a missed window instead of catching up.
    at = datetime.fromtimestamp(now, EASTERN)
    if at.weekday() < 5 and at.hour in (10, 11, 12) and 5 <= at.minute < 15:
        return at.strftime("%Y-%m-%d/%H")
    return ""


def quote_prices(quote: dict, now: int) -> tuple[Decimal, Decimal]:
    require(quote.get("quote_feed") == "sip", "missing consolidated book")
    for key in ("quote_at", "as_of"):
        require(-2 <= now - when(quote[key]) <= 30, "stale price")
    bid, ask, last = (number(quote[key]) for key in ("bid", "ask", "price"))
    require(1 <= bid <= ask <= bid * Decimal("1.004"), "spread or crossed quote")
    require(abs(1 - last / ask) < Decimal("0.01"), "trade outside spread")
    require(min(quote.get("ask_size", 0), quote.get("bid_size", 0)) > 0, "empty quote")
    return bid, ask


def proposal(book: Book, picks: dict[str, int], quotes: dict, now: int, used: set[str]):
    """Sells first. Never turn a zero-weight name into a one-share order."""
    require(not book.pending and len(picks) <= MAX_POSITIONS, "pending or too many targets")
    require(all(s in UNIVERSE and 0 <= w <= MAX_WEIGHT for s, w in picks.items()), "target outside mandate")
    buy = None
    for symbol in dict.fromkeys([*sorted(book.positions), *picks]):
        if symbol in used:
            continue
        weight = picks.get(symbol, 0)
        held = book.qty(symbol)
        if not held and (not weight or len(book.positions) >= MAX_POSITIONS):
            continue
        bid, ask = quote_prices(quotes[symbol], now)
        target = math.floor(book.equity * weight / 10000 / ask)
        delta = target - held
        if not delta or (held and target and abs(delta) * ask < book.equity / 100):
            continue
        if delta > 0:
            cost = delta * ask
            require(cost <= min(book.cash, number(book.account["buying_power"])), "insufficient cash")
            if cost + book.equity - book.cash > book.equity * Decimal("0.30"):
                continue
        else:
            require(-delta <= number(book.positions[symbol]["qty_available"]), "shares reserved")
        limit = ask if delta > 0 else bid
        require(limit == limit.quantize(Decimal("0.01")), "invalid tick")
        reason = "rotate" if not weight else "balance" if held else "trend"
        candidate = (
            symbol,
            {
                "type": "limit",
                "side": "buy" if delta > 0 else "sell",
                "time_in_force": "day",
                "limit_price": float(limit),
                "shares": abs(delta),
            },
            reason,
        )
        if delta < 0:
            return candidate
        if buy is None:
            buy = candidate
    return buy


class Operator:
    def __init__(self, store: Store, paper: Paper, directory: Path):
        self.store, self.paper, self.directory = store, paper, directory
        self.inception = store.one("SELECT * FROM demo")
        require(self.inception and self.inception["start"] > 0, "no paper mandate")
        self.pause = directory / "PAUSE"
        self.gate = Gate(store, fixed_password=secrets.token_urlsafe(48))
        self.settings = Settings(store)
        self.settings.update({"trading": {"enabled": False}})
        self.research = Research(store, paper, Sec(paper.channel, store, "QuantPixie/Advisor"), paper)
        self.desk = Desk(store, self.settings, self.research, self.ready)
        if store.unresolved_orders():
            self.stop()
        self.day = ""
        self.ranked_at = 0
        self.picks = {}

    def ready(self) -> bool:
        return self.gate.required and not self.pause.exists() and self.paper is self.research.broker

    def stop(self) -> None:
        self.pause.touch(mode=0o600)
        self.paper.channel.authorize = None

    def decision(self, slot, now, side="hold", symbol=None, reason="wait", confirmation=None):
        self.store.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
            (slot, now, side, symbol, self.picks.get(symbol, 0), reason, confirmation),
        )

    async def observe(self) -> tuple[int, bool, Book]:
        now, opened = await self.paper.time_now()
        book = await reconcile(self.store, self.paper)
        today = datetime.fromtimestamp(now, EASTERN).date().isoformat()
        if today != self.day or now - self.ranked_at >= 1800:
            completed, self.picks = await self.paper.rank(now)
            if not any(self.picks.values()) and self.ready() and not book.positions:
                tag = "rank/" + completed
                if not self.store.scalar("SELECT 1 FROM decisions WHERE slot=?", (tag,)):
                    self.decision(tag, now)
            self.ranked_at, self.day = now, today
        if not self.ready() or book.pending:
            return now, opened, book
        if book.equity <= number(self.inception["initial"]) * Decimal("0.95"):
            self.stop()
        return now, opened, book

    async def act(self, now: int, opened: bool, book: Book):
        slot = window(now)
        if not opened or not slot or book.pending or not self.ready():
            return
        if self.store.scalar("SELECT 1 FROM decisions WHERE slot=?", (slot,)):
            return
        symbols = sorted(set(self.picks) | set(book.positions))
        used = {
            r["symbol"]
            for r in self.store.query(
                "SELECT symbol FROM decisions WHERE slot LIKE ? AND symbol IS NOT NULL", (slot[:10] + "/%",)
            )
        }
        quotes = await self.paper.quotes(symbols) if symbols else {}
        plan = proposal(book, self.picks, quotes, now, used)
        if plan is None:
            self.decision(slot, now)
            return
        symbol, ticket, reason = plan
        account, _ = await self.research.read_positions(self.paper)
        require(
            account["paper"] is True and binding(account["id"]) == self.inception["binding"],
            "account mismatch",
        )
        self.settings.update({"trading": {"enabled": True, "max_order_pct": 10.0}})
        try:
            watch = {"symbol": symbol}
            preview = await self.desk.prepare(watch, ticket)
            require(preview["paper"] is True and not preview["cautions"], "unsafe preview")
            key = preview["confirmation"]
            expected = {
                "symbol": symbol,
                "type": "limit",
                "side": ticket["side"],
                "time_in_force": "day",
                "limit_price": f"{ticket['limit_price']:.2f}",
                "qty": str(ticket["shares"]),
                "client_order_id": key,
            }

            async def check(body: dict):
                require(body == expected and self.ready(), "ticket changed")
                local = self.store.order(key)
                require(local and local["paper"] == 1 and local["request"] == body, "missing paper order")
                require(local["account_id"] == account["id"], "wrong account")
                current = await reconcile(self.store, self.paper, sending=key)
                fresh = (await self.paper.quotes([symbol]))[symbol]
                stamp, live_session = await self.paper.time_now()
                require(live_session and window(stamp) == slot and 0 <= stamp - now <= 30, "window elapsed")
                bid, ask = quote_prices(fresh, stamp)
                limit = number(body["limit_price"])
                require(
                    abs(1 - limit / (ask if body["side"] == "buy" else bid)) <= Decimal("0.001"),
                    "price moved",
                )
                require(current.qty(symbol) == book.qty(symbol) and not current.pending, "position changed")
                require(current.equity > number(self.inception["initial"]) * Decimal("0.95"), "drawdown")
                qty = int(body["qty"])
                if body["side"] == "buy":
                    require(qty * limit <= min(current.cash, number(current.account["buying_power"])), "cash")
                    require(
                        (current.qty(symbol) + qty) * limit <= self.picks[symbol] * current.equity / 10000,
                        "target exceeded",
                    )
                    require(
                        qty * limit + current.equity - current.cash <= current.equity * Decimal("0.30"),
                        "gross",
                    )
                else:
                    require(
                        qty <= current.qty(symbol)
                        and qty <= number(current.positions[symbol]["qty_available"]),
                        "short sale",
                    )
                require(self.ready() and self.settings["trading"]["enabled"], "stopped")

            require(self.ready(), "operator paused")
            self.decision(slot, now, ticket["side"], symbol, reason, key)
            self.paper.channel.authorize = check
            result = await self.desk.submit(watch, key)
            require(
                result["client_order_id"] == key
                and result["status"] in {"new", "accepted", "pending_new", "partially_filled", "filled"},
                "unexpected receipt",
            )
        except BaseException:
            self.stop()
            raise
        finally:
            self.paper.channel.authorize = None
            self.settings.update({"trading": {"enabled": False}})

    def snapshot(self, now: int, opened: bool, book: Book) -> dict:
        start = self.inception["start"]
        initial = number(self.inception["initial"])
        require(now >= start, "backdated snapshot")
        gain = ratio(book.equity - initial, initial)
        date = datetime.fromtimestamp(now, EASTERN).date().isoformat()
        if now > start:
            self.store.execute("INSERT OR REPLACE INTO curve VALUES (?,?,?)", (date, now, gain))
        samples = self.store.query("SELECT stamp,gain FROM curve ORDER BY stamp DESC LIMIT 127")
        decisions = self.store.query(
            "SELECT stamp,side,symbol,weight,reason FROM decisions ORDER BY stamp DESC LIMIT 12"
        )
        value = {
            "v": 1,
            "start": start,
            "asof": now,
            "state": (
                "paused"
                if not self.ready()
                else "pending"
                if book.pending
                else "open"
                if opened
                else "closed"
            ),
            "gain": gain,
            "cash": ratio(book.cash, book.equity),
            "curve": [[start, 0]] + [[r["stamp"], r["gain"]] for r in reversed(samples)],
            "holdings": book.public_positions(),
            "picks": [[s, w] for s, w in self.picks.items()],
            "decisions": [list(row.values()) for row in decisions],
            "fills": book.fills,
        }
        self.store.execute("INSERT OR REPLACE INTO publications VALUES(1,?)", (json.dumps(value),))
        return value
