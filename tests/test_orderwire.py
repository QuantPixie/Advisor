"""Account streams are opt-in refresh hints. Only the active account's REST receipts count."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, asynccontextmanager

import httpx
import pytest
import test_public
import test_service

from advisor.sources import Http, moomoo, public, tradier

engine_fixture = test_service.engine


async def test_moomoo_receives_all_accounts_but_only_wakes_for_the_selected_one(monkeypatch):
    account = 987654321098765432
    source = moomoo.Moomoo(None, "broker-key", moomoo.keypair()[0])
    source._chosen = {"id": str(account), "number": "test"}
    source._ahead_ms = 0
    source.push_refresh_seconds = 0.02
    ack, sent = {"session_id": "sample"}, []
    event = {
        "event_id": "mine",
        "event_type": "EVENT_FILL",
        "user_info": {"acc_id": account},
        "order_info": {"order_id": "broker-id", "code": "US.AAPL", "remark": "untrusted"},
    }
    answers = [
        ack,
        ack,
        event | {"user_info": {"acc_id": account + 1}},
        event | {"user_info": {}},
        event,
        event,
        event | {"event_id": "second", "order_info": {"order_id": "another", "code": "US.MSFT"}},
    ]

    class Socket:
        async def send(self, raw):
            sent.append(json.loads(raw))

        async def recv(self):
            if len(sent) == 1 and len(answers) == 6:
                await asyncio.Event().wait()  # renew the session even if there are no trades
            return json.dumps(answers.pop(0))

    @asynccontextmanager
    async def connect(url):
        assert url == "wss://webapi-trade.moomoo.com/ws"
        yield Socket()

    monkeypatch.setattr(moomoo, "socket", connect)
    async with aclosing(source.order_events()) as stream:
        for symbol in ("AAPL", "MSFT"):
            update = await asyncio.wait_for(anext(stream), 1)
            assert update == {"event": "update", "order": {"symbol": symbol}}
        assert source.order_stream_state == "live"
    assert [msg["action"] for msg in sent] == ["auth", "refresh"]  # implicit subscription
    assert sent[0]["data"]["nonce"] != sent[1]["data"]["nonce"]
    answers[:] = [{"code": 4003, "msg": "private error"}]
    assert not [event async for event in source.order_events()]
    assert source.order_stream_state == "refused"


async def test_public_uses_a_private_handshake_and_only_local_receipt_ids(monkeypatch):
    http = Http("test", httpx.MockTransport(test_public.Stand()))
    broker = public.Public(http, "secret")
    broker._named["known"] = "our-request"
    target = test_public.ACCOUNT

    def update(account, order, kind="ORDER_UPDATE"):
        return json.dumps(
            {
                "channel": "order",
                "type": kind,
                "data": {
                    "accountNumber": account,
                    "orderId": order,
                    "status": "FILLED",
                    "client_order_id": "do-not-trust",
                    "instrument": {"type": "EQUITY", "symbol": "MSFT"},
                },
            }
        )

    frames = iter(
        [
            '{"type":"PONG"}',
            update("unrelated", "known"),
            update(target, "known", "OTHER"),
            update(target, "unknown"),
            update(target, "known"),
        ]
    )

    class Connection:
        async def recv(self):
            return next(frames)

    @asynccontextmanager
    async def socket(url, *, headers):
        assert url == f"wss://api.public.com/userapigateway?accountIds={target}&channels=order"
        assert headers == {"Authorization": "Bearer jwt-1"}
        yield Connection()

    monkeypatch.setattr(public, "socket", socket)
    try:
        async with aclosing(broker.order_events()) as events:
            for request in (None, "our-request"):
                assert await anext(events) == {
                    "event": "update",
                    "order": {"symbol": "MSFT", "client_order_id": request},
                }
                assert broker.order_stream_state == "live"
    finally:
        await http.close()


@pytest.mark.parametrize("sandbox", [True, False])
async def test_tradier_excludes_other_accounts_and_checks_every_frame(monkeypatch, sandbox):
    base = tradier.SANDBOX_URL if sandbox else tradier.LIVE_URL

    def respond(request):
        assert str(request.url) == base + "/v1/accounts/events/session"
        assert request.method == "POST"
        return httpx.Response(
            200, json={"stream": {"url": "wss://untrusted.invalid", "sessionid": "temporary"}}
        )

    class Connection:
        async def send(self, payload):
            assert json.loads(payload) == {
                "events": ["order"],
                "sessionid": "temporary",
                "excludeAccounts": ["Other2"],
            }

        async def __aiter__(self):
            for account in ("Other2", "New3", None, "Mine1"):
                yield json.dumps({"account": account, "event": "order", "status": "filled", "id": 88})

    @asynccontextmanager
    async def socket(url):
        host = "sandbox-ws" if sandbox else "ws"
        assert url == f"wss://{host}.tradier.com/v1/accounts/events"
        yield Connection()

    monkeypatch.setattr(tradier, "socket", socket)
    http = Http("test", httpx.MockTransport(respond))
    try:
        broker = tradier.Tradier(http, "token", account="1")
        broker._base = base
        broker._accounts = [{"account_number": "Mine1"}, {"account_number": "Other2"}]
        assert [event async for event in broker.order_events()] == [{"event": "update", "order": {}}]
    finally:
        await http.close()


async def test_order_switch_keeps_account_and_old_updates_cannot_cross_accounts(engine_fixture, monkeypatch):
    e = engine_fixture
    e.apply_settings({"broker": {"provider": "public", "public_secret": "test"}})
    first = e.research.broker
    assert first and not e._listeners()["broker"]
    e.apply_settings({"broker": {"public_order_stream": True}})
    assert e._listeners()["broker"] is first and e.status()["order_stream"]["label"] == first.label

    async def stream():
        yield {"event": "update", "order": {"client_order_id": "old-account"}}

    changed = asyncio.Event()

    async def refresh():
        e.apply_settings({"broker": {"provider": "tradier", "tradier_access_token": "token"}})
        changed.set()

    followed = []

    async def follow(receipt):
        followed.append(receipt)

    monkeypatch.setattr(first, "order_events", stream)
    monkeypatch.setattr(e.research, "refresh_portfolio", refresh)
    monkeypatch.setattr(e.planner, "follow", follow)
    listening = asyncio.create_task(e._order_stream())
    try:
        await asyncio.wait_for(changed.wait(), 2)
        assert not followed and e._listeners()["broker"] is None
        assert e.status()["order_stream"] is None
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
