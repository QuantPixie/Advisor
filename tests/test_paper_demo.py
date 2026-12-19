"""Only a local HTTP transport is used. No configured account or model is opened."""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

from advisor.store import Store
from paper_demo import __main__ as runner
from paper_demo.api import Operator, proposal, window
from paper_demo.broker import EASTERN, Paper, PaperHttp, iso
from paper_demo.ledger import binding, launch, reconcile
from paper_demo.model import UNIVERSE, SafetyStop, shortlist


class Exchange:
    def __init__(self):
        self.now = int(time.time())
        self.account = {
            "id": "fictional",
            "currency": "USD",
            "status": "ACTIVE",
            "account_blocked": False,
            "trading_blocked": False,
            "trade_suspended_by_user": False,
            "cash": "10000",
            "equity": "10000",
            "buying_power": "30000",
        }
        self.positions, self.orders, self.fills, self.writes = [], [], [], []
        self.open = False
        self.answer = 200

    def __call__(self, request):
        path = request.url.path
        assert request.url.scheme == "https"
        assert request.url.host == (
            "data.alpaca.markets" if "/stocks/" in path else "paper-api.alpaca.markets"
        )
        if request.method != "GET":
            assert path == "/v2/orders" and request.method == "POST"
            order = json.loads(request.content)
            self.writes.append(order)
            if self.answer != 200:
                return httpx.Response(self.answer, json={}, headers={"Location": "https://example.invalid/"})
            row = order | {
                "id": "order-" + str(len(self.writes)),
                "status": "new",
                "filled_qty": "0",
                "submitted_at": iso(self.now),
                "extended_hours": False,
            }
            self.orders.append(row)
            return httpx.Response(200, json=row)
        if path == "/v2/clock":
            value = {"timestamp": iso(self.now), "is_open": self.open}
        elif path == "/v2/account":
            value = self.account
        elif path == "/v2/positions":
            value = self.positions
        elif path == "/v2/orders":
            if request.url.params.get("status") == "open":
                value = [row for row in self.orders if row["status"] == "new"]
            else:
                assert request.url.params["after"] == iso(self.start)
                value = self.orders
        elif path == "/v2/orders:by_client_order_id":
            return httpx.Response(404, json={})
        elif path == "/v2/account/activities/FILL":
            assert request.url.params["after"] == iso(self.start)
            value = self.fills
        elif path == "/v2/stocks/snapshots":
            assert request.url.params["feed"] == "sip"
            value = {
                "MSFT": {
                    "latestTrade": {"p": 100, "t": iso(self.now)},
                    "latestQuote": {"bp": 99.99, "ap": 100, "t": iso(self.now), "as": 80, "bs": 100},
                },
            }
        else:
            raise AssertionError(path)
        return httpx.Response(200, json=value)

    def fill(self):
        row = self.orders[0]
        row.update(status="filled", filled_qty=row["qty"])
        self.fills.append(
            dict(
                id="sample-fill",
                order_id=row["id"],
                transaction_time=iso(self.now),
                symbol="MSFT",
                side="buy",
                qty=row["qty"],
                price="100",
            )
        )
        self.account["cash"] = "9200"
        self.positions.append(
            {
                "symbol": "MSFT",
                "asset_class": "us_equity",
                "side": "long",
                "qty": "8",
                "qty_available": "8",
                "market_value": "800",
                "unrealized_plpc": "0",
                "avg_entry_price": "100",
                "current_price": "100",
                "cost_basis": "800",
                "unrealized_pl": "0",
            }
        )


@pytest.fixture
async def setup(tmp_path, monkeypatch):
    exchange = Exchange()
    client = PaperHttp(httpx.MockTransport(exchange))
    paper = Paper(client, "fake", "fixture")
    store = Store(tmp_path / "stand-in.sqlite3")
    exchange.start = exchange.now
    await launch(store, paper, binding("fictional"))

    async def rank(now):
        return "sample", {"MSFT": 800}

    monkeypatch.setattr(paper, "rank", rank)
    monkeypatch.setattr("paper_demo.api.window", lambda _: "2026-01-05/10")
    operator = Operator(store, paper, tmp_path)
    try:
        yield exchange, operator
    finally:
        store.close()
        await client.close()


async def test_paper_scope_is_one_shot_and_receipts_are_the_only_source_of_fills(setup):
    exchange, op = setup
    now, opened, book = await op.observe()
    await op.act(now, opened, book)
    assert not exchange.writes and not opened
    assert not op.snapshot(now, opened, book)["fills"]
    exchange.open = True
    await op.act(*await op.observe())
    assert len(exchange.writes) == 1 and exchange.writes[0]["qty"] == "8"
    assert op.store.scalar("SELECT status FROM orders") == "submitted"
    assert (await reconcile(op.store, op.paper)).pending
    exchange.fill()
    now, opened, book = await op.observe()
    value = op.snapshot(now, opened, book)
    assert value["holdings"] == [["MSFT", 8, 800, 0]]
    assert value["fills"] == [[now, "MSFT", "buy", 8]]
    assert value["cash"] == 9200 and value["decisions"] == [[now, "buy", "MSFT", 800, "trend"]]
    assert "fictional" not in json.dumps(value) and "order-" not in json.dumps(value)
    restarted = Operator(op.store, op.paper, op.directory)
    await restarted.act(*await restarted.observe())
    assert len(exchange.writes) == 1
    exchange.fills[0]["transaction_time"] = iso(now - 300)
    with pytest.raises(SafetyStop):
        await restarted.observe()


@pytest.mark.parametrize("status", [302, 403, 503])
async def test_paper_broker_never_retries_follows_redirects_or_replays_unknowns(setup, status):
    exchange, op = setup
    exchange.open = True
    exchange.answer = status
    from advisor.trading import TradingRefused

    with pytest.raises(TradingRefused):
        await op.act(*await op.observe())
    assert len(exchange.writes) == 1 and op.pause.exists()
    assert op.store.scalar("SELECT status FROM orders") == ("rejected" if status == 403 else "unknown")
    with pytest.raises(SafetyStop):
        await reconcile(op.store, op.paper)
    assert not Operator(op.store, op.paper, op.directory).ready()


async def test_fail_closed_if_account_cannot_be_reconciled_or_published(setup, monkeypatch):
    exchange, op = setup
    exchange.open = True

    async def missing(*args):
        raise RuntimeError("unpublished")

    monkeypatch.setattr(runner, "publish", missing)
    with pytest.raises(RuntimeError, match="unpublished"):
        await runner.cycle(op, None)
    assert not exchange.writes
    with pytest.raises(SafetyStop):
        await launch(op.store, op.paper, binding("fictional"))
    sent = []

    async def capture(key, data):
        sent.append(data)

    monkeypatch.setattr(runner, "publish", capture)
    exchange.account["id"] = "someone-else"
    await runner.cycle(op, None)
    assert op.pause.exists() and not exchange.writes
    exchange.account["id"] = "fictional"
    await runner.cycle(op, None)
    assert sent[-1]["state"] == "paused" and not exchange.writes
    exchange.orders.append({"client_order_id": "other", "status": "new"})
    with pytest.raises(SafetyStop):
        await op.observe()


async def test_default_paper_transport_has_no_fallback_or_generic_write(setup):
    exchange, op = setup
    assert op.paper._trading_urls == ["https://paper-api.alpaca.markets"]
    for method, url in [
        ("GET", "https://api.alpaca.markets/v2/account"),
        ("POST", "https://api.alpaca.markets/v2/orders"),
        ("POST", "https://paper-api.alpaca.markets/v2/orders"),
        ("DELETE", "https://paper-api.alpaca.markets/v2/orders"),
    ]:
        with pytest.raises(SafetyStop):
            await op.paper.channel.request(method, url, source="alpaca")
    assert not exchange.writes


async def test_rejects_bad_quotes_borrowing_and_unbounded_targets(setup):
    _exchange, op = setup
    now, _, book = await op.observe()
    quotes = await op.paper.quotes(["MSFT"])
    assert proposal(book, {"MSFT": 0}, quotes, now, set()) is None
    assert proposal(book, {"MSFT": 800}, quotes, now, {"MSFT"}) is None
    for changed in [{"quote_at": iso(now - 120)}, {"ask": 200}, {"quote_feed": "iex"}, {"bid": 101}]:
        with pytest.raises(SafetyStop):
            proposal(book, {"MSFT": 800}, {"MSFT": quotes["MSFT"] | changed}, now, set())
    with pytest.raises(SafetyStop):
        proposal(book, {"MSFT": 1001}, quotes, now, set())
    book.account["cash"] = "12"
    with pytest.raises(SafetyStop):
        proposal(book, {"MSFT": 900}, quotes, now, set())


def test_paper_model_depends_on_completed_sessions_only():
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(120)]
    bars = {
        s: [[d.isoformat(), 0, 0, 0, 100 + i + (i % 4) * (j + 1) / 10, 1000] for i, d in enumerate(days)]
        for j, s in enumerate(UNIVERSE)
    }
    targets = shortlist(bars, days)
    assert len(targets) == 3 and all(0 <= x <= 1000 for x in targets.values())
    bars["SPY"].append(["2026-01-01", 0, 0, 0, 1, 1000])
    assert shortlist(bars, days) == targets
    bars["SPY"].pop(-2)
    with pytest.raises(SafetyStop):
        shortlist(bars, days)
    stamp = datetime(2026, 1, 5, 10, 5, tzinfo=EASTERN)
    assert window(int(stamp.timestamp())) == "2026-01-05/10"
    assert window(int(stamp.timestamp()) + 600) == ""


async def test_delayed_original_receipt_restores_observation_but_operator_stays_paused(setup):
    exchange, op = setup
    exchange.open = True
    exchange.answer = 503
    from advisor.trading import TradingRefused

    with pytest.raises(TradingRefused):
        await op.act(*await op.observe())
    exchange.orders.append(
        exchange.writes[0]
        | {
            "id": "late-original",
            "status": "new",
            "filled_qty": "0",
            "submitted_at": iso(exchange.now),
            "extended_hours": False,
        }
    )
    exchange.fill()
    restarted = Operator(op.store, op.paper, op.directory)
    reading = await restarted.observe()
    data = restarted.snapshot(*reading)
    assert data["state"] == "paused" and data["holdings"] == [["MSFT", 8, 800, 0]]
    assert len(data["fills"]) == 1 and len(exchange.writes) == 1
    assert op.store.scalar("SELECT broker_order_id FROM orders") == "late-original"


async def test_dedicated_account_must_be_unused_and_match_the_approved_identity(setup):
    exchange, op = setup
    store = Store(":memory:")
    try:
        with pytest.raises(SafetyStop, match="different paper account"):
            await launch(store, op.paper, binding("different"))
        exchange.positions.append({"symbol": "MSFT"})
        with pytest.raises(SafetyStop, match="existing position"):
            await launch(store, op.paper, binding("fictional"))
        exchange.positions.clear()
        exchange.orders.append({"status": "new"})
        with pytest.raises(SafetyStop, match="existing order"):
            await launch(store, op.paper, binding("fictional"))
        assert not exchange.writes and not store.scalar("SELECT 1 FROM sqlite_master WHERE name='demo'")
    finally:
        store.close()
