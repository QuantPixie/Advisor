"""Webull v3 signatures, 2FA and brokerage wire shapes from the official schemas."""

from __future__ import annotations

import json
import time
from datetime import date

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources.webull import (
    ACCOUNTS,
    AUTH,
    BALANCE,
    CANCEL,
    CONFIG,
    DETAIL,
    HISTORY,
    HOST,
    OPEN,
    PLACE,
    POSITIONS,
    Webull,
    client_order_id,
    signature,
)
from advisor.store import Store

ACCOUNT_ID = "fixture-account"
CID = "our-original-confirmation"
WEBULL_ID = "webull-order-id"
TOKEN = "fake-token-used-only-in-tests"


def test_hmac_matches_the_published_webull_example():
    headers = {
        "x-app-key": "776da210ab4a452795d74e726ebd74b6",
        "x-timestamp": "2022-01-04T03:55:31Z",
        "x-signature-version": "1.0",
        "x-signature-algorithm": "HMAC-SHA256",
        "x-signature-nonce": "48ef5afed43d4d91ae514aaeafbc29ba",
        "host": "api.webull.com",
    }
    params = {"a1": "webull", "a2": "123", "a3": "xxx", "q1": "yyy"}
    body = b'{"k1":123,"k2":"this is the api request body","k3":true,"k4":{"foo":[1,2]}}'
    secret = "0f50a2e853334a9aae1a783bee120c1f"  # public test vector
    assert signature("/trade/place_order", params, headers, body, secret) == (
        "WmKFpDtQMSUhCYjmgA66EX5dQo+pS4qOwu3Kl0tb6KU="
    )


def order(*, symbol="AAPL", order_id=WEBULL_ID, kind="EQUITY", status="PARTIAL_FILLED"):
    return {
        "combo_type": "NORMAL",
        "client_order_id": client_order_id(CID),
        "orders": [
            {
                "order_id": order_id,
                "client_order_id": client_order_id(CID),
                "instrument_type": kind,
                "symbol": symbol,
                "status": status,
                "side": "SELL",
                "total_quantity": "10",
                "filled_quantity": "3",
                "order_type": "STOP_LOSS_LIMIT",
                "time_in_force": "GTC",
                "support_trading_session": "CORE",
                "stop_price": "179",
                "limit_price": "178.5",
                "place_time_at": "2026-12-08T15:35:04.387Z",
            }
        ],
    }


def ticket(**changes):
    return {
        "type": "limit",
        "symbol": "AAPL",
        "side": "buy",
        "qty": "2",
        "limit_price": 182,
        "time_in_force": "day",
        "client_order_id": CID,
    } | changes


class Stand:
    def __init__(self, *, token_required=False):
        self.token_required = token_required
        self.normal = False
        self.stopped = False
        self.placed = False
        self.sent = []
        self.cursors = []
        self.lost = False
        self.visible = True
        self.refuse = False
        self.clock_until = int((time.time() + 3600) * 1000)

    def __call__(self, request):
        assert request.url.host == HOST
        assert "x-app-secret" not in request.headers
        assert request.headers["x-version"] == "v3"
        assert request.headers["x-app-key"] == "fixture-key"
        signed = {
            key: request.headers[key]
            for key in (
                "host",
                "x-app-key",
                "x-signature-version",
                "x-signature-algorithm",
                "x-signature-nonce",
                "x-timestamp",
            )
        }
        path = request.url.path
        assert signed["x-signature-algorithm"] == "HMAC-SHA256"
        assert request.headers["x-signature"] == signature(
            path, dict(request.url.params), signed, request.content, "fixture-secret"
        )
        self.sent.append(request)
        if path == CONFIG:
            return httpx.Response(200, json={"token_check_enabled": self.token_required})
        if path == f"{AUTH}/create":
            assert request.method == "POST" and not request.content
            return httpx.Response(
                200, json={"token": TOKEN, "status": "PENDING", "expires_at": self.clock_until}
            )
        if path == f"{AUTH}/check":
            assert json.loads(request.content) == {"token": TOKEN}
            return httpx.Response(
                200,
                json={
                    "token": TOKEN,
                    "status": "NORMAL" if self.normal else "PENDING",
                    "expires_at": self.clock_until,
                },
            )
        assert request.headers.get("x-access-token") == (TOKEN if self.token_required else None)
        if path == ACCOUNTS:
            return httpx.Response(
                200,
                json=[
                    {
                        "account_id": ACCOUNT_ID,
                        "account_number": "AB000001",
                        "account_type": "CASH",
                        "account_class": "INDIVIDUAL_CASH",
                    },
                    {
                        "account_id": "another",
                        "account_number": "AB000002",
                        "account_class": "INDIVIDUAL_MARGIN",
                    },
                    {"account_id": "crypto", "account_number": "AB000003", "account_class": "CRYPTO"},
                ],
            )
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["account_id"] == ACCOUNT_ID
        else:
            assert request.url.params["account_id"] == ACCOUNT_ID
        if path == BALANCE:
            return httpx.Response(
                200,
                json={
                    "total_net_liquidation_value": "100000",
                    "total_cash_balance": "22000",
                    "total_asset_currency": "USD",
                    "account_currency_assets": [{"currency": "USD", "buying_power": "22000"}],
                },
            )
        if path == POSITIONS:
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": "AAPL",
                        "instrument_type": "EQUITY",
                        "quantity": "20",
                        "last_price": "180.5",
                        "available_quantity": "12",
                        "cost_price": "169",
                        "unrealized_profit_loss": "230",
                    },
                    {"symbol": "AAPL271219P00160000", "instrument_type": "OPTION", "quantity": "-1"},
                ],
            )
        if path == OPEN:
            cursor = request.url.params.get("pagination_key")
            self.cursors.append(cursor)
            if cursor is None:
                return httpx.Response(200, json={"data": [order()], "pagination_key": "Yz0="})
            assert cursor == "Yz0="
            return httpx.Response(200, json={"data": [order(symbol="MSFT", order_id="other-id")]})
        if path == HISTORY:
            assert request.url.params["start_time"] == "2026-12-01"
            return httpx.Response(200, json={"data": [order(status="FILLED")]})
        if path == PLACE:
            (placed,) = body["new_orders"]
            assert placed["client_order_id"] == client_order_id(CID)
            assert placed["instrument_type"] == "EQUITY" and placed["market"] == "US"
            if self.refuse:
                return httpx.Response(
                    417, json={"error_code": "INVALID_PARAMETER", "message": "Invalid price"}
                )
            self.placed = True
            if self.lost:
                raise httpx.ReadTimeout("receipt lost")
            return httpx.Response(200, json={"order_id": WEBULL_ID, "client_order_id": client_order_id(CID)})
        if path == DETAIL:
            assert request.url.params["client_order_id"] == client_order_id(CID)
            if not self.placed or not self.visible:
                return httpx.Response(
                    417, json={"error_code": "OPENAPI_PARAM_ERR", "message": "Order not present."}
                )
            return httpx.Response(200, json=order())
        if path == CANCEL:
            assert body == {"account_id": ACCOUNT_ID, "client_order_id": client_order_id(CID)}
            self.stopped = True
            return httpx.Response(200, json={"order_id": WEBULL_ID, "client_order_id": client_order_id(CID)})
        raise AssertionError(f"Unexpected path {path}")


async def test_account_positions_working_orders_and_history():
    stand = Stand()
    http = Http("test", httpx.MockTransport(stand))
    try:
        not_chosen = Webull(http, "fixture-key", "fixture-secret")
        with pytest.raises(SourceError, match="尾号"):
            await not_chosen.account()
        broker = Webull(http, "fixture-key", "fixture-secret", "0001")
        account = await broker.account()
        assert account["id"] == ACCOUNT_ID and account["number"] == "AB000001"
        assert account["buying_power"] == 22000 and not account["paper"]
        (stock,) = await broker.positions()
        assert stock["shares"] == 20 and stock["available"] == 12 and stock["symbol"] == "AAPL"
        (resting,) = await broker.open_orders("AAPL")
        assert (
            resting["id"] == WEBULL_ID and resting["filled"] == 3 and resting["status"] == "partially_filled"
        )
        assert resting["submitted_at"] == "2026-12-08T15:35:04Z"
        assert stand.cursors == [None, "Yz0="]
        (history,) = await broker.order_history(date(2026, 12, 1))
        assert history["status"] == "filled"
        await broker.cancel_order(WEBULL_ID)
        assert stand.stopped
    finally:
        await http.close()


async def test_optional_app_verification_stores_token_on_server_and_survives_reconstruction(tmp_path):
    stand = Stand(token_required=True)
    http = Http("test", httpx.MockTransport(stand))
    store = Store(tmp_path / "test.sqlite3")
    try:
        broker = Webull(http, "fixture-key", "fixture-secret", "0001")
        broker.persist_tokens(store)
        with pytest.raises(SourceError, match="App 验证"):
            await broker.account()
        assert [call.url.path for call in stand.sent] == [CONFIG]
        assert await broker.verify_token(begin=True) == "PENDING"
        assert await broker.verify_token() == "PENDING"
        stand.normal = True
        assert await broker.verify_token() == "NORMAL"
        reopened = Webull(http, "fixture-key", "fixture-secret", "0001")
        reopened.persist_tokens(store)
        assert (await reopened.account())["id"] == ACCOUNT_ID
        changed = Webull(http, "fixture-key", "different-secret", "0001")
        changed.persist_tokens(store)
        assert changed._token_state() == "NONE"
        assert [call.url.path for call in stand.sent].count(f"{AUTH}/create") == 1
    finally:
        store.close()
        await http.close()


@pytest.mark.parametrize("visible", [True, False])
async def test_lost_write_only_looks_up_original_id_and_a_417_does_not_make_it_unsent(visible):
    stand = Stand()
    stand.lost, stand.visible = True, visible
    http = Http("test", httpx.MockTransport(stand))
    try:
        broker = Webull(http, "fixture-key", "fixture-secret", "0001")
        if visible:
            assert (await broker.submit_order(ticket()))["id"] == WEBULL_ID
        else:
            with pytest.raises(SourceError) as unknown:
                await broker.submit_order(ticket())
            assert not unknown.value.refused and not unknown.value.undelivered
            assert await broker.find_order(CID) is None
        paths = [call.url.path for call in stand.sent]
        assert paths.count(PLACE) == 1 and paths.index(DETAIL) > paths.index(PLACE)
    finally:
        await http.close()


async def test_local_refusals_and_explicit_provider_rejection_do_not_turn_into_retries():
    stand = Stand()
    stand.refuse = True
    http = Http("test", httpx.MockTransport(stand))
    try:
        broker = Webull(http, "fixture-key", "fixture-secret", "0001")
        for partial in (
            {"qty": "1.5"},
            {"order_class": "bracket"},
            {"time_in_force": "gtc", "extended_hours": True},
            {"type": "market", "extended_hours": True},
            {"overnight": True},
        ):
            with pytest.raises(SourceError) as rejected:
                await broker.submit_order(ticket(**partial))
            assert rejected.value.refused
        assert not stand.sent
        with pytest.raises(SourceError) as rejected:
            await broker.submit_order(ticket(extended_hours=True))
        assert rejected.value.status == 417 and rejected.value.refused
        (attempt,) = [call for call in stand.sent if call.url.path == PLACE]
        (submitted,) = json.loads(attempt.content)["new_orders"]
        assert submitted["support_trading_session"] == "ALL"
        assert not any(call.url.path == DETAIL for call in stand.sent)
    finally:
        await http.close()
