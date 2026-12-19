"""Dashboard HTTP → Desk → the signed-in equity MCP contract. All accounts and orders are fixtures."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from advisor.api import create_app
from advisor.config import Config
from advisor.sources import SourceError, mcp, robinhood
from advisor.sources.robinhood_broker import RobinhoodBroker
from advisor.store import Store

ACCOUNT = "AGENTIC-1234"
ORDER = "12345678-1234-4321-8123-000000000001"
APPROVAL = "12345678-1234-4321-8123-000000000002"
STOCK = "/api/stocks/TEST/orders"
TICKET = {"side": "buy", "type": "limit", "shares": 2, "limit_price": 12.40, "time_in_force": "day"}
EQUITY = (
    "account_number symbol side type quantity dollar_amount limit_price stop_price time_in_force market_hours"
)
# The argument names, types, required fields and result envelopes used by the authenticated tools.
INPUTS = {
    "get_accounts": ("", ""),
    "get_portfolio": ("account_number", "account_number"),
    "get_equity_positions": ("account_number nonzero cursor", "account_number"),
    "get_equity_quotes": ("symbols", "symbols"),
    "get_equity_orders": (
        "account_number order_id state_group symbol agent_initiated cursor",
        "account_number",
    ),
    "get_trade_approvals": ("account_number approval_ids", "account_number"),
    "review_equity_order": (EQUITY, "account_number symbol side type"),
    "place_equity_order": (EQUITY + " ref_id", "account_number symbol side type"),
    "cancel_equity_order": ("account_number order_id", "account_number order_id"),
}
TYPED = {
    "nonzero": ["null", "boolean"],
    "agent_initiated": ["null", "boolean"],
    "approval_ids": ["null", "array"],
    "symbols": ["null", "array"],
}


class QuoteSource:
    name = label = "fixture"

    async def quotes(self, symbols):
        return {s: {"price": 12.5, "bid": 12.4, "ask": 12.6} for s in symbols}

    async def clock(self):
        return {"open": True, "next_open": None}


class TradingMCP:
    def __init__(self):
        self.catalog = []
        for name, (fields, required) in INPUTS.items():
            schema = {
                "type": "object",
                "properties": {k: {"type": TYPED.get(k, "string")} for k in fields.split()},
                "required": required.split(),
                "additionalProperties": False,
            }
            self.catalog.append({"name": name, "inputSchema": schema})
        enabled = {
            "account_number": ACCOUNT,
            "agentic_allowed": True,
            "state": "active",
            "deactivated": False,
            "permanently_deactivated": False,
        }
        self.accounts = [enabled | {"account_number": "MY-DEFAULT", "agentic_allowed": False}, enabled]
        self.calls = []
        self.order = None
        self.approval_state = None
        self.write_error = None
        self.alerts = {}
        self.positions = []
        self.approval_id = APPROVAL

    def data(self, tool, args):
        if tool == "get_accounts":
            return {"accounts": self.accounts}
        if tool == "get_equity_quotes":
            return {
                "results": [
                    {
                        "symbol": s,
                        "quote": {
                            "symbol": s,
                            "last_trade_price": "12.50",
                            "venue_last_trade_time": "2026-11-27T15:30:00Z",
                        },
                    }
                    for s in args["symbols"]
                ]
            }
        assert args["account_number"] == ACCOUNT
        if tool == "get_portfolio":
            return {
                "total_value": "20000.00",
                "cash": "1000",
                "currency": "USD",
                "buying_power": {"buying_power": "999.00", "display_currency": "USD"},
            }
        if tool == "get_equity_positions":
            return {"positions": self.positions}
        if tool == "get_equity_orders":
            return {"orders": [self.order] if self.order else []}
        if tool == "get_trade_approvals":
            assert args["approval_ids"] == [APPROVAL]
            return {"approvals": [self.approval()]}
        if tool == "review_equity_order":
            return {
                k: args[k]
                for k in ("symbol", "side", "type", "quantity", "limit_price", "stop_price")
                if k in args
            } | {"order_checks": self.alerts, "customer_approval_required": bool(self.approval_state)}
        if tool == "place_equity_order":
            if self.approval_state:
                return {"approval": self.approval()}
            self.order = {
                "id": ORDER,
                "ref_id": args["ref_id"],
                "symbol": args["symbol"],
                "side": args["side"],
                "type": "limit",
                "trigger": "immediate",
                "quantity": args["quantity"],
                "price": args.get("limit_price"),
                "cumulative_quantity": "0",
                "state": "queued",
                "time_in_force": args["time_in_force"],
                "market_hours": args["market_hours"],
            }
            return {"order": self.order}
        if tool == "cancel_equity_order":
            assert args["order_id"] == ORDER
            return {"accepted": True}
        raise AssertionError(tool)

    def approval(self):
        return {
            "account_number": ACCOUNT,
            "approval_id": self.approval_id,
            "asset_class": "ASSET_CLASS_EQUITY",
            "state": self.approval_state,
            "is_edited": False,
        }

    def __call__(self, request):
        message = json.loads(request.content)
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        if message["method"] == "initialize":
            result = {"protocolVersion": mcp.PROTOCOL}
        elif message["method"] == "tools/list":
            result = {"tools": self.catalog}
        else:
            args, tool = message["params"]["arguments"], message["params"]["name"]
            self.calls.append((tool, args))
            if tool == "place_equity_order" and self.write_error:
                return httpx.Response(self.write_error)
            result = {"structuredContent": {"data": self.data(tool, args), "guide": "fixture"}}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": message["id"], "result": result},
            headers={"Mcp-Session-Id": "fixture-session"},
        )


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    side = TradingMCP()
    monkeypatch.setattr(robinhood, "connection", lambda _: mcp.connection(httpx.MockTransport(side)))
    store = Store(tmp_path / "advisor.sqlite3")
    store.save_settings(
        "robinhood",
        {"access_token": "fixture-token", "client_id": "fixture", "since": "2026-11-27T10:00:00Z"},
    )  # existing pre-upgrade grant
    store.close()
    config = Config(
        host="127.0.0.1",
        port=0,
        data_dir=tmp_path,
        password="local-fixture",
        public_url="http://fixture",
        demo=False,
    )
    app = create_app(config)
    engine = app.state.engine
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        assert (await client.post("/api/login", json={"password": config.password})).is_success
        broker = {"broker": {"provider": "robinhood"}}
        assert (await client.put("/api/settings", json=broker)).is_success
        assert not engine.settings["trading"]["enabled"]
        account = (await client.post("/api/settings/test-broker")).json()
        assert account == {"broker": "Robinhood", "paper": False, "account": "1234", "ok": True}
        assert (await client.put("/api/settings", json={"trading": {"enabled": True}})).is_success
        engine.research.use(QuoteSource())
        engine.store.add_watch("TEST", "Test stock", None)
        yield client, engine, side
    await engine.stop()


async def prepare(client, ticket=TICKET):
    response = await client.post(STOCK + "/confirmation", json=ticket)
    assert response.is_success, response.text
    return response.json()


async def test_preview_confirm_and_cancel_through_dashboard_http(dashboard):
    client, engine, side = dashboard
    preview = await prepare(client)
    confirmation = preview["confirmation"]
    args = {
        "account_number": ACCOUNT,
        "symbol": "TEST",
        "side": "buy",
        "type": "limit",
        "quantity": "2",
        "time_in_force": "gfd",
        "market_hours": "regular_hours",
        "limit_price": "12.40",
    }
    assert preview["paper"] is False and preview["account"].endswith("1234")
    assert ("review_equity_order", args) in side.calls
    assert all(tool != "place_equity_order" for tool, _ in side.calls)
    assert (
        await client.post(STOCK, json={"confirmation": confirmation, "confirmed": False})
    ).status_code == 400
    confirmed = {"confirmation": confirmation, "confirmed": True}
    one, two = await asyncio.gather(client.post(STOCK, json=confirmed), client.post(STOCK, json=confirmed))
    assert one.json()["id"] == two.json()["id"] == ORDER
    assert [a for t, a in side.calls if t == "place_equity_order"] == [args | {"ref_id": confirmation}]
    assert engine.store.order(confirmation)["status"] == "submitted"
    assert (await client.delete("/api/orders/" + ORDER)).is_success
    assert [a for t, a in side.calls if t == "cancel_equity_order"] == [
        {"account_number": ACCOUNT, "order_id": ORDER}
    ]
    assert "place_equity_order" not in {t["name"] for t in await engine.connections.robinhood.offered()}


async def test_app_approval_is_not_an_order_and_recovers_with_original_approval_id(dashboard):
    client, engine, side = dashboard
    side.approval_state = "APPROVAL_STATE_PENDING"
    preview = await prepare(client)
    assert any("App" in w for w in preview["cautions"])
    answer = {"confirmation": preview["confirmation"], "confirmed": True}
    for _ in range(2):
        assert (await client.post(STOCK, json=answer)).json()["status"] == "awaiting_approval"
    assert (await client.post(STOCK + "/confirmation", json=TICKET)).status_code == 409
    assert engine.store.order(preview["confirmation"])["approval_id"] == APPROVAL
    side.approval_state = "APPROVAL_STATE_APPROVED"
    assert (await client.get(STOCK)).json()["unsettled"]  # order is not visible yet
    side.order = {
        "id": ORDER,
        "symbol": "TEST",
        "side": "buy",
        "type": "limit",
        "trigger": "immediate",
        "state": "filled",
        "quantity": "2",
        "cumulative_quantity": "2",
        "ref_id": APPROVAL,
    }
    assert not (await client.get(STOCK)).json()["unsettled"]
    assert engine.store.order(preview["confirmation"])["broker_order_id"] == ORDER
    assert sum(t == "place_equity_order" for t, _ in side.calls) == 1


@pytest.mark.parametrize("status", [401, 404, 503])
async def test_write_transport_does_not_retry_or_renew_after_dispatch(dashboard, status):
    client, engine, side = dashboard
    confirmation = (await prepare(client))["confirmation"]
    side.write_error = status
    answer = {"confirmation": confirmation, "confirmed": True}
    for _ in range(2):
        assert not (await client.post(STOCK, json=answer)).is_success
    assert sum(t == "place_equity_order" for t, _ in side.calls) == 1
    assert engine.store.order(confirmation)["status"] == ("unknown" if status == 503 else "rejected")


async def test_changed_schema_ambiguous_accounts_and_stale_grants_cannot_place(dashboard, monkeypatch):
    client, engine, side = dashboard
    old = engine.research.broker
    monkeypatch.setattr(robinhood, "TOOLS_SECONDS", -1)  # the authenticated catalog is due for a reread
    side.catalog[-2]["inputSchema"]["required"].append("new_field")
    assert not (await client.post(STOCK + "/confirmation", json=TICKET)).is_success
    side.catalog[-2]["inputSchema"]["required"].pop()
    original = old._account_number
    side.accounts[-1]["account_number"] = "OTHER-9876"
    with pytest.raises(SourceError, match="账户已变更"):
        await old.account()
    assert engine.research.broker is None and not engine.settings["trading"]["enabled"]
    assert engine.connections.robinhood.connected  # assistant queries remain available
    reopened = robinhood.Robinhood(engine.store, "")
    try:
        assert reopened.grant_id and reopened.broker_grant is None
        with pytest.raises(SourceError, match="重新登录"):
            await RobinhoodBroker(reopened).account()
    finally:
        await reopened.close()
    side.accounts.append(side.accounts[-1] | {"account_number": original})
    with pytest.raises(SourceError, match="唯一"):
        await old.account()
    engine.connections.robinhood.disconnect()
    with pytest.raises(SourceError):
        await old.submit_order({"symbol": "TEST"})
    assert not [t for t, _ in side.calls if t == "place_equity_order"]


async def test_equity_fields_and_a_reconciling_position(dashboard):
    client, engine, side = dashboard
    side.positions = [
        {"symbol": "TEST", "quantity": "4.25", "average_buy_price": None, "shares_available_for_sells": "3"}
    ]
    await engine.research.refresh_portfolio()
    assert engine.research.holdings["TEST"]["shares"] == 4.25
    engine.research._quotes["TEST"] = {"price": 12.52, "change_pct": 0.8}
    engine.research._mark("TEST")
    assert engine.research.holdings["TEST"]["unrealised_pl"] is None
    await prepare(
        client,
        TICKET
        | {
            "side": "sell",
            "type": "stop_limit",
            "limit_price": 9.8,
            "stop_price": 10,
            "time_in_force": "gtc",
        },
    )
    args = next(a for n, a in reversed(side.calls) if n == "review_equity_order")
    assert (args["type"], args["side"], args["stop_price"], args["time_in_force"]) == (
        "stop_limit",
        "sell",
        "10.00",
        "gtc",
    )
    assert not (
        await client.post(STOCK + "/confirmation", json=TICKET | {"side": "sell", "shares": 4})
    ).is_success
    await prepare(client, TICKET | {"time_in_force": "day_ext"})
    assert (
        next(a for n, a in reversed(side.calls) if n == "review_equity_order")["market_hours"]
        == "extended_hours"
    )
    assert not (await client.post(STOCK + "/confirmation", json=TICKET | {"take_profit": 14})).is_success
    # Nor a holding's target and stop as one order: said before the reader is asked, with no review made.
    reviews = sum(name == "review_equity_order" for name, _ in side.calls)
    pair = TICKET | {"side": "sell", "shares": 3, "limit_price": 14, "stop_loss": 11, "time_in_force": "gtc"}
    refused = await client.post(STOCK + "/confirmation", json=pair)
    assert refused.status_code == 422 and "不能把持仓的止盈和止损合成一张单" in refused.json()["detail"]
    assert sum(name == "review_equity_order" for name, _ in side.calls) == reviews
    assert isinstance(engine.research.broker, RobinhoodBroker)


async def test_withdrawal_while_a_confirmed_request_is_getting_its_token(dashboard, monkeypatch):
    client, engine, side = dashboard
    answer = {"confirmation": (await prepare(client))["confirmation"], "confirmed": True}
    active = engine.research.broker
    old_post = active._server._post
    waiting, proceed = asyncio.Event(), asyncio.Event()

    async def paused(message, *, before_send=None):
        if message.get("params", {}).get("name") == "place_equity_order":
            waiting.set()
            await proceed.wait()
        return await old_post(message, before_send=before_send)

    monkeypatch.setattr(active._server, "_post", paused)
    submitting = asyncio.create_task(client.post(STOCK, json=answer))
    await asyncio.wait_for(waiting.wait(), timeout=5)
    assert (await client.put("/api/settings", json={"broker": {"provider": ""}})).is_success
    proceed.set()
    assert not (await submitting).is_success
    assert not any(tool == "place_equity_order" for tool, _ in side.calls)
