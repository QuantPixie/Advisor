"""Additional accounts have no path into Research, plan budgets, or broker writes."""

from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from test_service import Broker, config, connect

from advisor import combined_accounts, riskbook
from advisor.api import create_app
from advisor.sources import Http
from advisor.util import iso, utcnow

FOUR = {"provider": "alpaca", "label": "Other", "key": "PK-example", "secret": "private-example"}


@pytest.fixture
async def dashboard(tmp_path):
    cfg = config(tmp_path)
    app = create_app(cfg)
    engine = app.state.engine
    broker = Broker()
    connect(engine, broker)
    await engine.research.refresh_portfolio()
    calls = []

    def reply(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/v2/account":
            return httpx.Response(200, json={"id": "second", "equity": "7000"})
        if request.url.path == "/v2/positions":
            return httpx.Response(
                200, json=[{"symbol": "NVDA", "qty": "4", "asset_class": "us_equity", "current_price": "100"}]
            )
        return httpx.Response(403, text="private-example")

    await engine.http.close()
    engine.http = Http("tests", transport=httpx.MockTransport(reply))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=cfg.public_url) as client:
        yield client, engine, calls
    await engine.stop()


async def test_combined_display_only_reads_and_never_changes_the_trading_account(dashboard):
    client, engine, calls = dashboard
    broker = engine.research.broker
    before = riskbook.account_stress(engine.planner, engine.research, engine.store, engine.settings)
    assert not hasattr(combined_accounts.Reader(engine.http, FOUR), "submit_order")
    saved = await client.post("/api/read-accounts", json=FOUR)
    key = saved.json()["accounts"][0]["id"]
    assert not calls
    totals = await client.get("/api/read-accounts/combined")
    for reply in [saved, await client.get("/api/read-accounts"), await client.get("/api/settings"), totals]:
        assert reply.status_code == 200
        assert FOUR["key"] not in reply.text and FOUR["secret"] not in reply.text
    view = totals.json()
    assert calls == [("GET", "/v2/account"), ("GET", "/v2/positions")]
    assert view["complete"] and view["positions"]["NVDA"] == 44
    assert view["equity"] == engine.research.account["equity"] + 7000
    assert view["stress"]["amount"] < before["total"]["amount"]
    assert all(row["as_of"] for row in view["accounts"])
    assert engine.research.broker is broker and not broker.sent
    assert riskbook.account_stress(engine.planner, engine.research, engine.store, engine.settings) == before
    assert (await client.delete(f"/api/read-accounts/{key}")).json() == {"accounts": []}


@pytest.mark.parametrize("reason", ["stale", "duplicate", "unavailable", "mode"])
async def test_missing_or_stale_accounts_never_contribute_zero(dashboard, reason, monkeypatch):
    client, engine, calls = dashboard
    await client.post("/api/read-accounts", json=FOUR)
    if reason == "stale":
        engine.research.account_as_of = iso(utcnow() - timedelta(minutes=6))
        monkeypatch.setattr(engine.research.broker, "positions", AsyncMock(side_effect=TimeoutError))
    elif reason == "duplicate":
        await client.post("/api/read-accounts", json=FOUR | {"label": "Same"})
    elif reason == "mode":
        engine.research.account["paper"] = False
    else:
        await client.post("/api/read-accounts", json=FOUR | {"label": "Broken", "provider": "tradier"})
    result = await client.get("/api/read-accounts/combined")
    assert FOUR["secret"] not in result.text
    data = result.json()
    assert reason in [row["status"] for row in data["accounts"]]
    assert not data["complete"] and data["stress"] is data["equity"] is data["positions"] is None
    assert all(method == "GET" for method, _ in calls)


async def test_malformed_credentials_never_appear_in_errors(dashboard):
    client, _, calls = dashboard
    for body in ([FOUR], FOUR | {"label": FOUR["secret"]}, FOUR | {"provider": "bad"}):
        response = await client.post("/api/read-accounts", json=body)
        assert response.status_code == 400
        assert FOUR["secret"] not in response.text and FOUR["key"] not in response.text
    assert not calls


async def test_removed_account_is_discarded_during_a_read(dashboard, monkeypatch):
    client, engine, _ = dashboard
    key = (await client.post("/api/read-accounts", json=FOUR)).json()["accounts"][0]["id"]
    read = combined_accounts.Reader.read

    async def changed(reader):
        response = await read(reader)
        combined_accounts.remove(engine.store, key)
        return response

    monkeypatch.setattr(combined_accounts.Reader, "read", changed)
    assert (await client.get("/api/read-accounts/combined")).status_code == 409


async def test_tradier_alongside_alpaca_counts_only_the_selected_accounts(dashboard):
    client, engine, _ = dashboard
    token = "private-demo"
    alpaca = engine.http
    await client.post("/api/read-accounts", json=FOUR)
    await client.post(
        "/api/read-accounts", json={"provider": "tradier", "label": "Third", "secret": token, "key": "001"}
    )

    async def reply(request):
        if request.url.path.startswith("/v2/"):
            return await alpaca._client.send(request)
        assert request.method == "GET"
        if request.url.path == "/v1/user/profile":
            if "sandbox" not in request.url.host:
                return httpx.Response(401)
            return httpx.Response(
                200, json={"profile": {"account": [{"account_number": "T001"}, {"account_number": "T002"}]}}
            )
        if request.url.path == "/v1/accounts/T001/balances":
            return httpx.Response(200, json={"balances": {"total_equity": 900}})
        if request.url.path == "/v1/accounts/T001/positions":
            return httpx.Response(200, json={"positions": "null"})
        return httpx.Response(403)

    engine.http = Http("test", transport=httpx.MockTransport(reply))
    try:
        response = await client.get("/api/read-accounts/combined")
        assert token not in response.text and "T001" not in response.text
        data = response.json()
        assert data["complete"] and len(data["accounts"]) == 3
        assert data["equity"] == engine.research.account["equity"] + 7900
    finally:
        await alpaca.close()


async def test_combining_refreshes_stale_trading_positions_without_adopting_them(dashboard, monkeypatch):
    client, engine, _ = dashboard
    await client.post("/api/read-accounts", json=FOUR)
    research = engine.research
    research.account_as_of = old = iso(utcnow() - timedelta(minutes=10))
    before = riskbook.account_stress(engine.planner, research, engine.store, engine.settings)
    research.broker.shares["NVDA"] = 21

    def reject_adoption(*args):
        pytest.fail("the combined display must not record a position observation or retire an order")

    monkeypatch.setattr(research, "adopt", reject_adoption)
    data = (await client.get("/api/read-accounts/combined")).json()
    assert data["complete"] and data["positions"]["NVDA"] == 25
    assert data["accounts"][0]["as_of"] > old
    assert research.account_as_of == old and research.holdings["NVDA"]["shares"] == 40
    assert riskbook.account_stress(engine.planner, research, engine.store, engine.settings) == before
    assert not research.broker.sent


async def test_refresh_cannot_display_a_different_account_under_the_existing_plan(dashboard):
    client, engine, _ = dashboard
    await client.post("/api/read-accounts", json=FOUR)
    engine.research.account_as_of = iso(utcnow() - timedelta(minutes=6))
    engine.research.broker.account_id = "changed"
    data = (await client.get("/api/read-accounts/combined")).json()
    assert not data["complete"] and data["stress"] is data["equity"] is None
