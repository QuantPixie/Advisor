"""The Public.com adapter against a stand-in for its documented REST API.

The stand-in follows public.com/api/docs as read on 2026-12-10.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources.public import Public, order_uuid

ACCOUNT = "5LF05438"
CID = "advisor-0123456789abcdef01234567"


class Stand:
    """Public as its documentation describes it, with the answers a test chooses."""

    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.tokens = 0
        self.accounts = [
            {"accountId": ACCOUNT, "accountType": "BROKERAGE", "brokerageAccountType": "CASH"},
            {"accountId": "IRA00001", "accountType": "TRADITIONAL_IRA"},
        ]
        self.placed: httpx.Response | Exception = httpx.Response(200, json={"orderId": order_uuid(CID)})
        self.known: dict[str, dict[str, Any]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        path = request.url.path
        if path == "/userapiauthservice/personal/access-tokens":
            body = json.loads(request.content)
            if body["secret"] != "secret":
                return httpx.Response(401)
            self.tokens += 1
            return httpx.Response(200, json={"accessToken": f"jwt-{self.tokens}"})
        if not request.headers.get("Authorization", "").startswith("Bearer jwt-"):
            return httpx.Response(401)
        if path == "/userapigateway/trading/account":
            return httpx.Response(200, json={"accounts": self.accounts})
        if path == f"/userapigateway/trading/{ACCOUNT}/portfolio/v2":
            return httpx.Response(
                200,
                json={
                    "accountId": ACCOUNT,
                    "buyingPower": {"buyingPower": "900.50", "optionsBuyingPower": "0"},
                    "cash": "900.50",
                    "totalAccountValue": "2500.00",
                    "positions": [
                        {
                            "instrument": {"symbol": "AAPL", "type": "EQUITY"},
                            "quantity": "8",
                            "currentValue": "1600",
                            "lastPrice": {"lastPrice": "200"},
                            "costBasis": {"unitCost": "150", "totalCost": "1200"},
                            "instrumentGain": {"gainValue": "400", "gainPercentage": "33.33"},
                            "positionDailyGain": {"gainPercentage": "1.2"},
                        },
                        {"instrument": {"symbol": "AAPL270115P00140000", "type": "OPTION"}, "quantity": "-1"},
                    ],
                    "orders": [
                        {
                            "orderId": "d82612db-2464-4ad5-9376-c6206ba351a7",
                            "instrument": {"symbol": "AAPL", "type": "EQUITY"},
                            "type": "LIMIT",
                            "side": "SELL",
                            "status": "NEW",
                            "quantity": "8",
                            "limitPrice": "220",
                            "expiration": {"timeInForce": "DAY"},
                            "createdAt": "2026-12-10T15:00:00Z",
                        },
                        {
                            "orderId": "x",
                            "instrument": {"symbol": "AAPL", "type": "EQUITY"},
                            "status": "FILLED",
                        },
                    ],
                },
            )
        if path == f"/userapigateway/trading/{ACCOUNT}/order":
            if isinstance(self.placed, Exception):
                raise self.placed
            return self.placed
        if path.startswith(f"/userapigateway/trading/{ACCOUNT}/order/"):
            named = path.rsplit("/", 1)[1]
            if named in self.known:
                return httpx.Response(200, json=self.known[named])
            return httpx.Response(404)
        return httpx.Response(404)

    def writes(self) -> list[httpx.Request]:
        return [
            request
            for request in self.sent
            if request.method in ("POST", "PUT") and "/trading/" in request.url.path
        ]


def adapter(stand: Stand, secret: str = "secret") -> Public:
    return Public(Http("test", transport=httpx.MockTransport(stand)), secret)


def request(**more: Any) -> dict[str, Any]:
    return {
        "symbol": "AAPL",
        "side": "buy",
        "type": "limit",
        "qty": "5",
        "time_in_force": "day",
        "limit_price": 190.0,
        "client_order_id": CID,
    } | more


async def test_public_chart_reads_individual_equity_trades_on_recent_orders():
    stand = Stand()
    trade = {
        "tradeId": "a",
        "price": "100.90",
        "quantity": ".75",
        "timestamp": "2026-12-11T15:05:00Z",
        "side": "BUY",
        "instrument": {"type": "EQUITY", "symbol": "AAPL"},
    }
    trades = [
        trade,
        trade,
        trade | {"instrument": {"type": "OPTION"}},
        trade | {"tradeId": "b", "price": "101.30", "timestamp": "2026-12-11T15:05:01Z"},
    ]

    def respond(request):
        if request.url.path.endswith("order/search"):
            assert request.url.path == f"/userapigateway/trading/{ACCOUNT}/order/search"
            assert request.method == "POST" and json.loads(request.content) == {"securityType": "EQUITY"}
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"orderId": "order", "status": "CANCELLED", "trades": trades},
                        {"orderId": "other", "averagePrice": 98, "filledQuantity": 4},
                    ]
                },
            )
        return stand(request)

    http = Http("test", transport=httpx.MockTransport(respond))
    try:
        source = Public(http, "secret")
        rows = await source.fills()
        assert [row["id"] for row in rows] == ["b", "a"]
        assert rows[1]["shares"] == 0.75 and rows[1]["side"] == "buy"
        assert await source.fills("a") == rows[:1]
        trades.append(trade | {"price": "110"})
        with pytest.raises(SourceError):
            await source.fills()
        assert not stand.writes()
    finally:
        await http.close()


def test_the_secret_buys_a_token_and_the_one_brokerage_account_is_read():
    stand = Stand()
    source = adapter(stand)
    account = asyncio.run(source.account())
    assert account["id"] == ACCOUNT and not account["paper"] and account["margin_multiplier"] == 1
    assert account["equity"] == 2500.0 and account["buying_power"] == 900.5
    (held,) = asyncio.run(source.positions())  # the option is not read as stock, nor at all
    assert held == {
        "symbol": "AAPL",
        "shares": 8.0,
        "available": None,
        "cost_basis": 150.0,
        "price": 200.0,
        "market_value": 1600.0,
        "unrealised_pl": 400.0,
        "unrealised_pct": 33.33,
        "day_change_pct": 1.2,
    }
    assert not hasattr(source, "held_options")
    (working,) = asyncio.run(source.open_orders("AAPL"))
    assert working["side"] == "sell" and working["limit_price"] == 220.0 and working["time_in_force"] == "day"
    assert stand.tokens == 1  # one token serves every read while it lasts


def test_a_wrong_secret_is_said_so():
    with pytest.raises(SourceError) as refused:
        asyncio.run(adapter(Stand(), "nope").account())
    assert refused.value.status == 401 and "Secret" in str(refused.value)


def test_an_order_goes_once_under_the_uuid_its_confirmation_names():
    stand = Stand()
    placed = asyncio.run(adapter(stand).submit_order(request(extended_hours=True)))
    (sent,) = stand.writes()
    body = json.loads(sent.content)
    assert body["orderId"] == order_uuid(CID) == placed["id"] and order_uuid(CID) == order_uuid(CID)
    assert body["equityMarketSession"] == "EXTENDED" and body["expiration"] == {"timeInForce": "DAY"}
    assert body["limitPrice"] == "190.0" and placed["status"] == "new"


def test_a_refusal_places_nothing_and_silence_is_asked_after_by_the_same_uuid():
    stand = Stand()
    stand.placed = httpx.Response(400)
    with pytest.raises(SourceError) as refused:
        asyncio.run(adapter(stand).submit_order(request()))
    assert refused.value.refused

    stand = Stand()
    stand.placed = httpx.ReadTimeout("no answer")
    with pytest.raises(SourceError) as unknown:  # not found yet: that proves nothing
        asyncio.run(adapter(stand).submit_order(request()))
    assert not unknown.value.refused and not unknown.value.undelivered and len(stand.writes()) == 1
    stand.known[order_uuid(CID)] = {
        "orderId": order_uuid(CID),
        "instrument": {"symbol": "AAPL", "type": "EQUITY"},
        "type": "LIMIT",
        "side": "BUY",
        "status": "REJECTED",
        "quantity": "5",
        "rejectReason": "Insufficient buying power",
    }
    found = asyncio.run(adapter(stand).find_order(CID))
    assert found["status"] == "rejected" and found["detail"] == "Insufficient buying power"
    assert found["client_order_id"] == CID


def test_what_public_would_not_take_is_said_before_anything_is_sent():
    source = adapter(Stand())
    assert source.unsupported(request(order_class="oco"))
    assert source.unsupported(request(take_profit={"limit_price": 250}))
    assert source.unsupported(request(time_in_force="gtc"))
    assert source.unsupported(request(time_in_force="gtc", extended_hours=True))
    assert source.unsupported(request()) is None


def test_a_price_change_is_a_new_order_named_by_the_changes_own_id():
    stand = Stand()
    original = "d82612db-2464-4ad5-9376-c6206ba351a7"
    stand.known[original] = {
        "orderId": original,
        "instrument": {"symbol": "AAPL", "type": "EQUITY"},
        "type": "LIMIT",
        "side": "SELL",
        "status": "NEW",
        "quantity": "8",
        "limitPrice": "220",
        "expiration": {"timeInForce": "DAY"},
        "equityMarketSession": "REGULAR",
    }
    change_id = "advisor-change-0001"
    stand.placed = httpx.Response(200, json={"orderId": order_uuid(change_id)})
    changed = asyncio.run(
        adapter(stand).replace_order(original, {"limit_price": 225.0, "client_order_id": change_id})
    )
    (sent,) = stand.writes()
    body = json.loads(sent.content)
    assert sent.method == "PUT" and body["orderId"] == original and body["requestId"] == order_uuid(change_id)
    assert (
        body["limitPrice"] == "225.0"
        and body["quantity"] == "8"
        and body["expiration"] == {"timeInForce": "DAY"}
    )
    assert changed["id"] == order_uuid(change_id) and changed["limit_price"] == 225.0

    stand.known[original] |= {"equityMarketSession": "REST_OF_DAY"}
    with pytest.raises(SourceError) as refused:  # the change request names no session
        asyncio.run(adapter(stand).replace_order(original, {"limit_price": 226.0, "client_order_id": "c2"}))
    assert refused.value.status == 409 and len(stand.writes()) == 1


def test_several_brokerage_accounts_need_the_reader_to_say_which():
    stand = Stand()
    stand.accounts.append({"accountId": "9ZZ00002", "accountType": "BROKERAGE"})
    with pytest.raises(SourceError) as asked:
        asyncio.run(adapter(stand).account())
    assert "2 个" in str(asked.value)
    chosen = Public(Http("test", transport=httpx.MockTransport(stand)), "secret", "5438")
    assert asyncio.run(chosen.account())["id"] == ACCOUNT
