"""Test the official TradeStation v3 contract without sending a broker request."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.settings import Settings
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources import tradestation as wire
from advisor.sources.tradestation import TradeStationLogin, TradeStationMarket
from advisor.sources.tradestation_broker import TradeStationBroker
from advisor.store import Store
from advisor.trading import Desk, TradingRefused

APP = {"app_key": "KEY", "app_secret": "SECRET", "callback": "http://localhost:8080"}
NOW = datetime(2026, 12, 11, 16, tzinfo=UTC)
ACCOUNT = "123456782"
ACCOUNT_PATH = f"/v3/brokerage/accounts/{ACCOUNT}"
SEND = "/v3/orderexecution/orders"
ORDER = {
    "AccountID": ACCOUNT,
    "OrderID": "286179829",
    "Status": "OPN",
    "OrderType": "StopLimit",
    "LimitPrice": "216",
    "StopPrice": "215",
    "Duration": "GTC",
    "OpenedDateTime": "2026-12-11T16:00:00Z",
    "Legs": [
        {
            "AssetType": "STOCK",
            "Symbol": "MSFT",
            "BuyOrSell": "Sell",
            "QuantityOrdered": "10",
            "ExecQuantity": "0",
            "QuantityRemaining": "10",
        }
    ],
}
REQUEST = {
    "client_order_id": "advisor-confirmed",
    "symbol": "MSFT",
    "side": "sell",
    "type": "stop_limit",
    "qty": 10,
    "limit_price": 216,
    "stop_price": 215,
    "time_in_force": "gtc",
}


def callback(started: str, target: str = APP["callback"]) -> str:
    state = parse_qs(urlsplit(started).query)["state"][0]
    return f"{target}?{urlencode({'code': 'CODE@%=', 'state': state})}"


class Stand:
    def __init__(self):
        self.live = False
        self.lost = False
        self.refused = False
        self.quote_limited = False
        self.expired = False
        self.ambiguous_direction = False
        self.current_gone = False
        self.calls = []
        self.exchanges = []
        self.previews = []
        self.submitted = []
        self.canceled = []
        self.current = [ORDER, ORDER | {"OrderID": "286179830"}]

    def __call__(self, request: httpx.Request):
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/oauth/token":
            assert request.url.host == "signin.tradestation.com"
            posted = parse_qs(request.content.decode())
            self.exchanges.append(posted)
            assert posted["client_id"] == ["KEY"] and posted["client_secret"] == ["SECRET"]
            assert "Authorization" not in request.headers
            if posted["grant_type"] == ["authorization_code"]:
                assert posted["code"] == ["CODE@%="] and posted["redirect_uri"] == [APP["callback"]]
                return httpx.Response(
                    200,
                    json={
                        "access_token": "FIRST_ACCESS",
                        "refresh_token": "PRIVATE_REFRESH",
                        "expires_in": 1200,
                    },
                )
            assert posted["refresh_token"] in (["PRIVATE_REFRESH"], ["ROTATED_REFRESH"])
            if self.expired:
                return httpx.Response(403, json={"error": "invalid_grant", "error_description": "PRIVATE"})
            return httpx.Response(
                200,
                json={"access_token": "NEW_ACCESS", "refresh_token": "ROTATED_REFRESH", "expires_in": 1200},
            )

        assert request.url.host == ("api.tradestation.com" if self.live else "sim-api.tradestation.com")
        assert request.headers["Authorization"] in ("Bearer FIRST_ACCESS", "Bearer NEW_ACCESS")
        if path == "/v3/marketdata/quotes/SPY":
            if self.quote_limited:
                return httpx.Response(429, json={"Message": "PRIVATE"})
            return httpx.Response(
                200,
                json={
                    "Quotes": [
                        {
                            "Symbol": "SPY",
                            "Last": "213.65",
                            "PreviousClose": "212.65",
                            "Bid": "213.64",
                            "Ask": "213.66",
                            "Volume": "5852511",
                            "TradeTime": "2026-12-11T16:00:00Z",
                            "MarketFlags": {"IsDelayed": False},
                        }
                    ]
                },
            )
        if path == "/v3/marketdata/barcharts/SPY":
            assert request.url.params["firstdate"] < request.url.params["lastdate"]
            return httpx.Response(
                200,
                json={
                    "Bars": [
                        {
                            "Open": "214",
                            "High": "218.32",
                            "Low": "212.42",
                            "Close": "216.39",
                            "TimeStamp": "2026-12-11T16:00:00Z",
                            "TotalVolume": "42311777",
                            "BarStatus": "Closed",
                        }
                    ]
                },
            )
        if path == "/v3/brokerage/accounts":
            return httpx.Response(
                200,
                json={
                    "Accounts": [
                        {
                            "AccountID": ACCOUNT,
                            "AccountType": "Margin",
                            "Status": "Active",
                            "Currency": "USD",
                        },
                        {
                            "AccountID": "123456781",
                            "AccountType": "Futures",
                            "Status": "Active",
                            "Currency": "USD",
                        },
                    ]
                },
            )
        if path == f"{ACCOUNT_PATH}/balances":
            return httpx.Response(
                200,
                json={
                    "Balances": [
                        {
                            "AccountID": ACCOUNT,
                            "CashBalance": "2000.25",
                            "Equity": "50000",
                            "BuyingPower": "3000",
                        }
                    ]
                },
            )
        if path == f"{ACCOUNT_PATH}/positions":
            row = {"AccountID": ACCOUNT, "AveragePrice": "200", "Last": "213", "MarketValue": "21300"}
            return httpx.Response(
                200,
                json={
                    "Positions": [
                        row
                        | {"Symbol": "MSFT", "AssetType": "STOCK", "LongShort": "Long", "Quantity": "100"},
                        row
                        | {
                            "Symbol": "MSFT 261218C230.5",
                            "AssetType": "STOCKOPTION",
                            "LongShort": "" if self.ambiguous_direction else "Short",
                            "Quantity": "-1",
                        },
                    ]
                },
            )
        if path == f"{ACCOUNT_PATH}/orders":
            assert request.url.params["pageSize"] == "600"
            if request.url.params.get("nextToken") == "opaque page":
                return httpx.Response(200, json={"Orders": self.current[1:]})
            return httpx.Response(200, json={"Orders": self.current[:1], "NextToken": "opaque page"})
        if path.startswith(f"{ACCOUNT_PATH}/orders/"):
            orders = (
                []
                if self.current_gone
                else [row for row in self.current if row["OrderID"] == path.split("/")[-1]]
            )
            return httpx.Response(200, json={"Orders": orders})
        if path.startswith(f"{ACCOUNT_PATH}/historicalorders"):
            assert request.url.params["since"]
            return httpx.Response(200, json={"Orders": [ORDER | {"Status": "CAN"}]})
        if path == "/v3/orderexecution/orderconfirm":
            self.previews.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "Confirmations": [
                        {
                            "OrderAssetCategory": "EQUITY",
                            "AccountID": ACCOUNT,
                            "SummaryMessage": "Sell 10 MSFT @ Stop Limit",
                            "OrderConfirmID": "7CMygnFJXk+ihrJJfOPmVQ",
                            "EstimatedPrice": "216.32",
                            "EstimatedCost": "2163.2",
                            "EstimatedCommission": "0",
                        }
                    ]
                },
            )
        if path == SEND:
            body = json.loads(request.content)
            self.submitted.append(body)
            if self.lost:
                raise httpx.ReadTimeout("lost after sending", request=request)
            if self.refused:
                return httpx.Response(403, json={"Message": "PRIVATE"})
            return httpx.Response(
                200, json={"Orders": [{"OrderID": ORDER["OrderID"], "Message": "Sent order"}]}
            )
        if path == f"{SEND}/{ORDER['OrderID']}" and request.method == "DELETE":
            self.canceled.append(path)
            return httpx.Response(200, json={"OrderID": ORDER["OrderID"], "Message": "Cancel request sent"})
        raise AssertionError((request.method, path))


@pytest.fixture
def stand_in(tmp_path):
    store = Store(tmp_path / "tradestation.sqlite3")
    stand = Stand()
    yield store, stand
    store.close()


async def authorize(http, store, role, **fields):
    login = TradeStationLogin(http, store, role)
    await login.finish(callback(login.begin(APP | fields)))
    return login


def journal(store, account):
    assert store.open_order(
        {
            "symbol": REQUEST["symbol"],
            "account_id": account["id"],
            "paper": account["paper"],
            "request": REQUEST,
            "client_order_id": REQUEST["client_order_id"],
        }
    )


@pytest.mark.asyncio
async def test_oauth_binds_callback_uses_broker_scopes_and_keeps_rotated_refresh(stand_in):
    store, stand = stand_in
    http = Http("tests", httpx.MockTransport(stand))
    try:
        login = TradeStationLogin(http, store, "broker")
        started = login.begin(APP | {"environment": "live"})
        query = parse_qs(urlsplit(started).query)
        assert query["audience"] == ["https://api.tradestation.com"]
        assert set(query["scope"][0].split()) == {"openid", "offline_access", "ReadAccount", "Trade"}
        with pytest.raises(SourceError):
            await login.finish(callback(started, "http://localhost:8080/wrong"))
        with pytest.raises(SourceError):
            await login.finish(callback(started).replace("state=", "state=wrong-"))
        await login.finish(callback(started))
        assert login.status()["environment"] == "live" and "PRIVATE" not in str(login.status())
        with pytest.raises(SourceError):
            await login.finish(callback(started))
        stand.live = True
        login._keep(login._kept | {"access_until": 1})
        broker = TradeStationBroker(login, login.grant, store)
        one, other = await asyncio.gather(broker.account(), broker.account())
        assert one == other and not one["paper"] and len(stand.exchanges) == 2
        assert store.load_settings()["tradestation_broker"]["refresh_token"] == "ROTATED_REFRESH"
        login._keep(login._kept | {"access_until": 1})
        stand.expired = True
        with pytest.raises(SourceError) as error:
            await broker.account()
        assert error.value.status == 401 and "PRIVATE" not in str(error.value)
        assert login.status()["reauthorize"] and not login.grant
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_market_reads_snapshots_and_bars_without_execution_quotes(stand_in, monkeypatch):
    store, stand = stand_in
    http = Http("tests", httpx.MockTransport(stand))
    monkeypatch.setattr(wire, "utcnow", lambda: NOW + timedelta(hours=1))
    try:
        login = await authorize(http, store, "market")
        market = TradeStationMarket(login, login.grant)
        assert not execution_quotes(market)
        assert not hasattr(market, "option_chain")
        await market.check()
        assert (await market.quotes(["SPY"]))["SPY"]["bid"] == 213.64
        assert (await market.daily_bars(["SPY"], date(2026, 12, 11)))["SPY"] == [
            ["2026-12-11", 214, 218.32, 212.42, 216.39, 42311777]
        ]
        assert (await market.bars(["SPY"], NOW - timedelta(minutes=1), "1m"))["SPY"][0][0] == (
            int(NOW.timestamp()) - 60
        )
        stand.quote_limited = True
        with pytest.raises(SourceError) as error:
            await market.check()
        assert error.value.status == 429 and "PRIVATE" not in str(error.value)
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_chart_http_stream_reads_partial_joined_chunks_and_rejects_broker_grants(stand_in):
    store, stand = stand_in

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"IsRealtime":false,"IsEndOfHistory":true}\r\n{"IsReal'
            yield b'time":true,"Close":"22"}{"Heartbeat":"1"}\n{"IsRealtime":true,'
            yield b'"Close":"23"}\n{"StreamStatus":"GoAway"}'

    def receive(request):
        if request.url.path == "/v3/marketdata/stream/barcharts/MSFT":
            assert request.method == "GET" and request.url.params["interval"] == "1"
            assert request.headers["Authorization"] == "Bearer FIRST_ACCESS"
            return httpx.Response(200, stream=Chunks())
        return stand(request)

    http = Http("tests", httpx.MockTransport(receive))
    try:
        login = await authorize(http, store, "market")
        market = TradeStationMarket(login, login.grant)
        assert [row["Close"] if row else None async for row in market.chart_updates("MSFT")] == [
            None,
            "22",
            "23",
        ]
        other = await authorize(http, store, "broker")
        with pytest.raises(SourceError):
            await anext(other.minute_updates(other.grant, "MSFT"))
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_broker_previews_submits_queries_history_and_cancels_by_verified_order_id(stand_in):
    store, stand = stand_in
    http = Http("tests", httpx.MockTransport(stand))
    try:
        login = await authorize(http, store, "broker", account_tail="6782")
        broker = TradeStationBroker(login, login.grant, store)
        account = await broker.account()
        assert account["cash"] == 2000.25 and account["paper"] and account["number"] == "6782"
        assert ACCOUNT not in account["id"]
        assert (await broker.positions())[0]["shares"] == 100
        assert broker.held_options()[0]["contracts"] == -1
        assert broker.held_options()[0]["contract"] == "MSFT261218C00230500"
        stand.ambiguous_direction = True
        with pytest.raises(SourceError, match="多空方向"):
            await broker.positions()
        assert not broker.held_options()
        assert len(await broker.open_orders("MSFT")) == 2
        assert (await broker.historical_orders(date(2026, 12, 1)))[0]["status"] == "canceled"
        assert broker.unsupported(REQUEST | {"qty": 1.5})
        assert broker.unsupported(REQUEST | {"extended_hours": True})
        assert broker.unsupported(REQUEST | {"order_class": "oco"})
        assert not hasattr(broker, "replace_order")
        with pytest.raises(SourceError) as disabled:
            await broker.submit_order(REQUEST)
        assert disabled.value.undelivered and not stand.submitted
        broker.allow_write = lambda: True
        assert await broker.review_order(REQUEST) == [] and not stand.submitted
        assert stand.previews[0]["OrderType"] == "StopLimit" and stand.previews[0]["TimeInForce"] == {
            "Duration": "GTC"
        }
        journal(store, account)
        placed = await broker.submit_order(REQUEST)
        assert len(stand.submitted[0]["OrderConfirmID"]) == 22 and stand.submitted[0]["StopPrice"] == "215"
        assert placed["id"] == ORDER["OrderID"]
        assert store.settle_order(REQUEST["client_order_id"], "submitted", broker_order_id=placed["id"])
        assert (await broker.find_order(REQUEST["client_order_id"]))["status"] == "new"
        await broker.cancel_order(placed["id"])
        assert stand.canceled == [f"{SEND}/{placed['id']}"]
        stand.current_gone = True
        assert (await broker.find_order(REQUEST["client_order_id"]))["status"] == "canceled"
        stand.refused = True
        with pytest.raises(SourceError) as refused:
            await broker.submit_order(REQUEST | {"client_order_id": "another"})
        assert refused.value.refused and "PRIVATE" not in str(refused.value)
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_lost_submit_stays_unknown_when_two_orders_could_match_and_is_never_resent(stand_in):
    store, stand = stand_in
    http = Http("tests", httpx.MockTransport(stand))
    try:
        stand.lost = True
        login = await authorize(http, store, "broker")
        broker = TradeStationBroker(login, login.grant, store)
        broker.allow_write = lambda: True
        account = await broker.account()
        journal(store, account)
        desk = Desk(store, Settings(store), SimpleNamespace(broker=broker, account=account), lambda: True)
        with pytest.raises(TradingRefused) as lost:
            await desk._send(broker, account, REQUEST["symbol"], REQUEST)
        assert lost.value.status == 504 and store.order(REQUEST["client_order_id"])["status"] == "unknown"
        assert len(await broker.open_orders("MSFT")) == 2
        assert await broker.find_order(REQUEST["client_order_id"]) is None
        stand.current.pop()
        assert await broker.find_order(REQUEST["client_order_id"]) is None
        with pytest.raises(TradingRefused) as blocked:
            await desk._refuse_while_unsettled("MSFT", broker, account)
        assert blocked.value.status == 409 and len(stand.submitted) == 1
    finally:
        await http.close()


def test_settings_grants_are_role_specific_and_require_an_access_password(tmp_path, monkeypatch):
    async def no_background(engine):
        pass

    monkeypatch.setattr(Engine, "start", no_background)
    cfg = Config(host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="", demo=True)
    with TestClient(create_app(cfg)) as client:
        engine = client.app.state.engine
        http = Http("tests", httpx.MockTransport(Stand()))
        original = engine.http
        engine.http = http
        client.portal.call(original.close)
        for login in engine.connections.tradestation.values():
            login._http = http
        route = "/api/connections/tradestation/market"
        assert client.post(route, json=APP).status_code == 400
        assert client.post("/api/password", json={"new": "correct horse"}).status_code == 200
        start = client.post(route, json=APP)
        assert set(parse_qs(urlsplit(start.json()["url"]).query)["scope"][0].split()) == {
            "openid",
            "offline_access",
            "MarketData",
        }
        assert client.put(route, json={"returned": callback(start.json()["url"])}).json()["connected"]
        assert not engine.connections.tradestation["broker"].configured
        assert client.put("/api/settings", json={"sources": {"market": "tradestation"}}).status_code == 200
        assert engine.research.market.name == "tradestation"
        for endpoint in ("/api/settings", "/api/status"):
            reply = client.get(endpoint)
            assert reply.is_success and not any(
                secret in reply.text for secret in ("FIRST_ACCESS", "PRIVATE_REFRESH", '"SECRET"')
            )
        assert client.post("/api/password", json={"current": "correct horse", "new": ""}).status_code == 400
        assert client.delete(route).json()["configured"] is False


@pytest.mark.asyncio
async def test_streamed_orders_skip_the_snapshot_and_other_accounts(stand_in):
    store, stand = stand_in

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield json.dumps({"AccountID": ACCOUNT, "OrderID": "1"}).encode()
            yield b'{"StreamStatus":"EndSnapshot"}{"Heartbeat":5}{"AccountID":"another","OrderID":"2"}'
            yield json.dumps({"AccountID": ACCOUNT, "OrderID": "3"}).encode()
            yield b'{"StreamStatus":"GoAway"}'

    def respond(request):
        if request.url.path == f"/v3/brokerage/stream/accounts/{ACCOUNT}/orders":
            assert request.method == "GET"
            return httpx.Response(200, stream=Chunks())
        return stand(request)

    http = Http("tests", httpx.MockTransport(respond))
    try:
        login = await authorize(http, store, "broker", account_tail="6782")
        broker = TradeStationBroker(login, login.grant, store)
        assert [event async for event in broker.order_events()] == [{"event": "update", "order": {}}]
        other = await authorize(http, store, "market")
        with pytest.raises(SourceError):
            await anext(other.order_updates(other.grant, ACCOUNT))
    finally:
        await http.close()
