"""Reconcile the isolated account to its own post-launch paper orders and actual fills."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from advisor.store import Store

from .broker import Paper, iso, when
from .model import UNIVERSE, require

WORKING = {"accepted", "new", "pending_new", "partially_filled"}
FINAL = {"filled", "canceled", "expired"}
ZERO = Decimal(0)


def number(value) -> Decimal:
    result = Decimal(str(value))
    require(result.is_finite(), "bad number")
    return result


def whole(value, *, allow_zero=False) -> int:
    n = number(value)
    require(int(n) == n and (0 if allow_zero else 1) <= n <= 1_000_000, "invalid number of shares")
    return int(n)


def ratio(value: Decimal, total: Decimal) -> int:
    return round(value * 10000 / total)


def binding(account_id: str) -> str:
    require(isinstance(account_id, str) and account_id, "missing account")
    return hashlib.sha256(("Alpaca paper v1:" + account_id).encode()).hexdigest()


async def balances(paper: Paper, expected: str) -> dict:
    account = await paper.read("account")
    require(binding(account["id"]) == expected, "different paper account")
    require(account["status"] == "ACTIVE" and account["currency"] == "USD", "inactive account")
    for key in ("trading_blocked", "account_blocked", "trade_suspended_by_user"):
        require(account[key] is False, "blocked account")
    require(number(account["equity"]) > 0 and number(account["cash"]) >= 0, "non-cash account")
    require(number(account["buying_power"]) >= 0, "buying power unavailable")
    return account


async def launch(store: Store, paper: Paper, expected: str) -> None:
    """An explicit, one-time operator action. A restart cannot reset inception."""
    require(not store.scalar("SELECT COUNT(*) FROM orders"), "existing ledger")
    require(not store.scalar("SELECT 1 FROM sqlite_master WHERE name='demo'"), "already launched")
    account = await balances(paper, expected)
    require(number(account["equity"]) == number(account["cash"]), "account not flat")
    require(await paper.read("positions") == [], "existing position")
    require(await paper.read("orders", status="open", limit=500) == [], "existing order")
    start, _ = await paper.time_now()
    with store.transaction():
        store.execute("CREATE TABLE demo (start INTEGER, initial TEXT, binding TEXT)")
        store.execute("INSERT INTO demo VALUES (?,?,?)", (start, str(account["equity"]), expected))
        store.execute("CREATE TABLE curve (day TEXT PRIMARY KEY, stamp INTEGER, gain INTEGER)")
        store.execute("""CREATE TABLE decisions (
           slot TEXT PRIMARY KEY, stamp INTEGER, side TEXT, symbol TEXT, weight INTEGER, reason TEXT,
           confirmation TEXT UNIQUE)""")
        store.execute("CREATE TABLE publications (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")


async def orders_since(paper: Paper, start: int) -> list[dict]:
    rows, cursor = [], iso(start)
    while True:
        page = await paper.read("orders", status="all", after=cursor, limit=500, direction="asc")
        require(isinstance(page, list), "missing order list")
        rows.extend(page)
        if len(page) < 500:
            return rows
        next_cursor = page[-1]["submitted_at"]
        require(when(next_cursor) > when(cursor), "out-of-order page")
        cursor = next_cursor


async def fills_since(paper: Paper, start: int) -> list[dict]:
    rows, seen, cursor = [], set(), {}
    while True:
        page = await paper.read(
            "account/activities/FILL", after=iso(start), direction="asc", page_size=100, **cursor
        )
        require(isinstance(page, list), "missing fill list")
        for row in page:
            require(row["id"] not in seen, "duplicate fill")
            rows.append(row)
            seen.add(row["id"])
        if len(page) < 100:
            return rows
        cursor = {"page_token": page[-1]["id"]}


@dataclass
class Book:
    account: dict
    positions: dict[str, dict]
    fills: list[list]
    pending: bool

    @property
    def equity(self):
        return number(self.account["equity"])

    @property
    def cash(self):
        return number(self.account["cash"])

    def qty(self, symbol: str) -> int:
        return whole(self.positions[symbol]["qty"]) if symbol in self.positions else 0

    def public_positions(self) -> list[list]:
        return [
            [
                s,
                self.qty(s),
                ratio(number(p["market_value"]), self.equity),
                round(number(p["unrealized_plpc"]) * 10000),
            ]
            for s, p in sorted(self.positions.items())
        ]


def verify_order(receipt: dict, local: dict, account_id: str, start: int) -> None:
    request = local["request"]
    require(local["paper"] == 1 and local["account_id"] == account_id, "unexpected ledger")
    require(local["status"] == "submitted" and local["broker_order_id"] == receipt["id"], "unknown order")
    require(when(receipt["submitted_at"]) >= start, "pre-launch order")
    require(receipt["symbol"] in UNIVERSE and receipt["side"] in ("buy", "sell"), "unknown stock or side")
    require(all(receipt[k] == request[k] for k in ("symbol", "side", "client_order_id")), "changed order")
    require(receipt["type"] == "limit" and receipt["time_in_force"] == "day", "changed order type")
    require(receipt["extended_hours"] is False and not receipt.get("legs"), "extended or complex order")
    require(whole(receipt["qty"]) == whole(request["qty"]), "changed quantity")
    require(number(receipt["limit_price"]) == number(request["limit_price"]), "changed limit")
    require(receipt["status"] in WORKING | FINAL, "irregular order status")


async def reconcile(store: Store, paper: Paper, *, sending: str = "") -> Book:
    demo = store.one("SELECT * FROM demo")
    account = await balances(paper, demo["binding"])
    start = demo["start"]
    local = {row["client_order_id"]: row for row in store.query("SELECT * FROM orders")}
    claims = {
        r["confirmation"]
        for r in store.query("SELECT confirmation FROM decisions WHERE confirmation IS NOT NULL")
    }
    require(set(local) == claims, "unsettled confirmation")
    if sending:
        require(sending in local and local.pop(sending)["status"] == "pending", "missing durable claim")
    orders, active = {}, set()
    for row in await orders_since(paper, start):
        key = row["client_order_id"]
        require(key in local and row["id"] not in orders, "unrecognised order")
        recorded = local.pop(key)
        if recorded["status"] == "unknown" and not sending:
            # An original delayed receipt can restore the read-only ledger, never the mandate.
            matched = recorded | {"status": "submitted", "broker_order_id": row["id"]}
            verify_order(row, matched, account["id"], start)
            require(
                store.settle_order(key, "submitted", broker_order_id=row["id"], expected="unknown"),
                "order changed",
            )
        else:
            verify_order(row, recorded, account["id"], start)
        orders[row["id"]] = row
        if row["status"] in WORKING:
            active.add(row["id"])
    require(not local, "missing broker receipt")
    open_orders = await paper.read("orders", status="open", limit=500)
    require(
        isinstance(open_orders, list) and {r["id"] for r in open_orders} == active, "unexpected open order"
    )
    shares, totals, fills = Counter(), Counter(), []
    expected_cash = number(demo["initial"])
    sales = 0
    for event in await fills_since(paper, start):
        at = int(when(event["transaction_time"]))
        require(at >= start and event["order_id"] in orders, "foreign or historical fill")
        order = orders[event["order_id"]]
        symbol, side, qty = event["symbol"], event["side"], whole(event["qty"])
        require((symbol, side) == (order["symbol"], order["side"]), "fill mismatch")
        price, limit = number(event["price"]), number(order["limit_price"])
        require(price > 0 and (price <= limit if side == "buy" else price >= limit), "fill through limit")
        signed = qty if side == "buy" else -qty
        shares[symbol] += signed
        require(shares[symbol] >= 0, "short position")
        totals[order["id"]] += qty
        expected_cash -= price * signed
        sales += int(side == "sell")
        fills.append([at, symbol, side, qty])
    for key, row in orders.items():
        require(
            totals[key] == whole(row["filled_qty"], allow_zero=True) <= whole(row["qty"]), "unsettled fill"
        )
        require((row["status"] == "filled") == (totals[key] == whole(row["qty"])), "incomplete receipt")
    positions = {}
    raw = await paper.read("positions")
    require(isinstance(raw, list), "missing positions")
    for row in raw:
        symbol = row["symbol"]
        require(symbol in UNIVERSE and symbol not in positions, "unexpected holding")
        require(row["asset_class"] == "us_equity" and row["side"] == "long", "unsupported holding")
        require(number(row["market_value"]) > 0, "missing market value")
        positions[symbol] = row
    require({s: whole(p["qty"]) for s, p in positions.items()} == dict(+shares), "position discrepancy")
    book = Book(account, positions, list(reversed(fills[-25:])), bool(active))
    # Cash may be lower by small regulatory fees on sales. No resets or deposits.
    require(Decimal("-0.05") <= expected_cash - book.cash <= Decimal("0.05") + sales * 2, "cash discrepancy")
    value = sum((number(p["market_value"]) for p in positions.values()), ZERO)
    require(abs(book.cash + value - book.equity) <= max(Decimal("0.05"), value / 1000), "equity discrepancy")
    return book
