"""Schwab's API boundary only receives stand-in OAuth, market and order responses."""

from __future__ import annotations

import asyncio
import base64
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
from advisor.sources import Http, SourceError
from advisor.sources import schwab as wire
from advisor.sources.schwab import SchwabLogin, SchwabMarket
from advisor.sources.schwab_broker import SchwabBroker
from advisor.store import Store
from advisor.trading import Desk, TradingRefused

APP = {"app_key": "APP_KEY", "app_secret": "APP_SECRET", "callback": "https://127.0.0.1:8182"}
ACCOUNT_PATH = "/trader/v1/accounts/localHash"
ORDER_PATH = f"{ACCOUNT_PATH}/orders"
OPTION = "SPY270115C00100000"
NATIVE = "SPY   270115C00100000"
NOW = datetime(2026, 12, 10, 16, tzinfo=UTC)
MILLIS = int(NOW.timestamp() * 1000)
REQUEST = {
    "client_order_id": "confirmed",
    "symbol": "SPY",
    "side": "buy",
    "qty": 2,
    "type": "stop_limit",
    "time_in_force": "gtc",
    "limit_price": 102.3,
    "stop_price": 102.2,
}
ROW = {
    "orderId": 1989,
    "orderType": "STOP_LIMIT",
    "duration": "GOOD_TILL_CANCEL",
    "session": "NORMAL",
    "status": "WORKING",
    "orderStrategyType": "SINGLE",
    "price": 102.3,
    "stopPrice": 102.2,
    "filledQuantity": 0,
    "enteredTime": "2026-12-10T16:00:00Z",
    "cancelable": True,
    "orderLegCollection": [
        {"instruction": "BUY", "quantity": 2, "instrument": {"assetType": "EQUITY", "symbol": "SPY"}}
    ],
}


def returned(auth: str, target: str = APP["callback"]) -> str:
    state = parse_qs(urlsplit(auth).query)["state"][0]
    return target + "?" + urlencode({"code": "CODE@%=", "state": state})


class Stand:
    def __init__(self):
        self.exchanges = []
        self.posts = []
        self.deletes = []
        self.lost = False
        self.refused = False
        self.no_location = False
        self.complex = False
        self.closed_parent = False

    def __call__(self, request: httpx.Request):
        assert request.url.host == "api.schwabapi.com"
        path = request.url.path
        if path == "/v1/oauth/token":
            expected = base64.b64encode(b"APP_KEY:APP_SECRET").decode()
            assert request.headers["Authorization"] == f"Basic {expected}"
            data = parse_qs(request.content.decode())
            self.exchanges.append(data)
            if data["grant_type"] == ["authorization_code"]:
                assert data["code"] == ["CODE@%="] and data["redirect_uri"] == [APP["callback"]]
                return httpx.Response(
                    200,
                    json={
                        "token_type": "Bearer",
                        "access_token": "PRIVATE_ACCESS",
                        "refresh_token": "PRIVATE_REFRESH",
                        "expires_in": 1800,
                    },
                )
            assert data == {"grant_type": ["refresh_token"], "refresh_token": ["PRIVATE_REFRESH"]}
            return httpx.Response(200, json={"access_token": "NEW_ACCESS", "expires_in": 1800})
        assert request.headers["Authorization"] in {"Bearer PRIVATE_ACCESS", "Bearer NEW_ACCESS"}
        if path == "/trader/v1/accounts/accountNumbers":
            return httpx.Response(200, json=[{"accountNumber": "12345678", "hashValue": "localHash"}])
        if path == ACCOUNT_PATH:
            data = {
                "type": "MARGIN",
                "accountNumber": "12345678",
                "currentBalances": {"cashBalance": 2500, "liquidationValue": 10000, "buyingPower": 2600},
            }
            if request.url.params.get("fields") == "positions":
                data["positions"] = [
                    {
                        "instrument": {"assetType": "EQUITY", "symbol": "SPY"},
                        "shortQuantity": 0,
                        "longQuantity": 120,
                        "averagePrice": 100,
                        "marketValue": 12060,
                        "longOpenProfitLoss": 60,
                    },
                    {
                        "instrument": {"assetType": "OPTION", "symbol": NATIVE},
                        "shortQuantity": 1,
                        "longQuantity": 0,
                        "averagePrice": 0.5,
                        "marketValue": -60,
                        "shortOpenProfitLoss": -10,
                    },
                ]
            return httpx.Response(200, json={"securitiesAccount": data})
        if path == ORDER_PATH and request.method == "POST":
            self.posts.append(json.loads(request.content))
            if self.lost:
                raise httpx.ReadTimeout("read timeout", request=request)
            if self.refused:
                return httpx.Response(400, text="do not echo this message")
            headers = {} if self.no_location else {"Location": f"https://api.schwabapi.com{ORDER_PATH}/1989"}
            return httpx.Response(201, headers=headers)
        if path == ORDER_PATH:
            assert request.url.params["maxResults"] == "5000"
            assert request.url.params["fromEnteredTime"] < request.url.params["toEnteredTime"]
            order = ROW | {"orderStrategyType": "OCO", "childOrderStrategies": [ROW]} if self.complex else ROW
            if self.closed_parent:
                sale = ROW | {
                    "orderId": 1990,
                    "orderLegCollection": [ROW["orderLegCollection"][0] | {"instruction": "SELL"}],
                }
                order = ROW | {
                    "status": "FILLED",
                    "orderStrategyType": "TRIGGER",
                    "childOrderStrategies": [sale],
                }
            return httpx.Response(200, json=[order])
        if path == f"{ORDER_PATH}/1989":
            if request.method == "DELETE":
                self.deletes.append(path)
                return httpx.Response(200)
            return httpx.Response(200, json=ROW)
        if path == "/marketdata/v1/quotes":
            name = request.url.params["symbols"]
            assert request.url.params["indicative"] == "false"
            return httpx.Response(
                200,
                json={
                    name: {
                        "realtime": name != "DELAYED",
                        "quote": {
                            "lastPrice": 101.5,
                            "closePrice": 100,
                            "tradeTime": MILLIS,
                            "quoteTime": MILLIS,
                            "totalVolume": 500,
                            "bidPrice": 101.4,
                            "askPrice": 101.6,
                        },
                    },
                },
            )
        if path == "/marketdata/v1/pricehistory":
            return httpx.Response(
                200,
                json={
                    "candles": [
                        {
                            "datetime": MILLIS,
                            "open": 100,
                            "high": 103,
                            "low": 99,
                            "close": 101.5,
                            "volume": 500,
                        },
                    ]
                },
            )
        if path == "/marketdata/v1/markets":
            return httpx.Response(
                200,
                json={
                    "equity": {
                        "EQ": {
                            "isOpen": True,
                            "sessionHours": {
                                "regularMarket": [
                                    {"start": "2026-12-10T09:30:00-05:00", "end": "2026-12-10T16:00:00-05:00"}
                                ],
                            },
                        }
                    }
                },
            )
        if path == "/marketdata/v1/chains":
            return httpx.Response(
                200,
                json={
                    "status": "SUCCESS",
                    "isDelayed": False,
                    "callExpDateMap": {
                        "2027-01-15:36": {
                            "100.0": [
                                {
                                    "symbol": NATIVE,
                                    "strikePrice": 100,
                                    "bid": 1,
                                    "ask": 1.2,
                                    "last": 1.1,
                                    "volatility": 22,
                                    "delta": 0.5,
                                    "openInterest": 200,
                                    "totalVolume": 12,
                                    "quoteTimeInLong": MILLIS,
                                },
                            ]
                        }
                    },
                    "putExpDateMap": {},
                },
            )
        raise AssertionError((request.method, path))


@pytest.fixture
def test_data(tmp_path):
    store, stand = Store(tmp_path / "schwab.sqlite3"), Stand()
    yield store, stand
    store.close()


@pytest.mark.asyncio
async def test_schwab_oauth_binds_callback_and_refreshes_once_without_extending_seven_days(
    test_data, monkeypatch
):
    store, stand = test_data
    http = Http("tests", httpx.MockTransport(stand))
    try:
        login = SchwabLogin(http, store, "market")
        address = login.begin(APP)
        assert APP["app_secret"] not in address
        with pytest.raises(SourceError):
            await login.finish(returned(address, "https://wrong.example"))
        await login.finish(returned(address))
        assert login.status()["connected"] and "PRIVATE" not in json.dumps(login.status())
        with pytest.raises(SourceError):
            await login.finish(returned(address))
        first_deadline = login._kept["refresh_until"]
        login._keep(login._kept | {"access_until": 1})
        source = SchwabMarket(SchwabLogin(http, store, "market"), login.grant)
        await asyncio.gather(source.check(), source.check())
        assert len(stand.exchanges) == 2
        kept = store.load_settings()["schwab_market"]
        assert kept["refresh_until"] == first_deadline and kept["access_token"] == "NEW_ACCESS"
        monkeypatch.setattr(wire.time, "time", lambda: first_deadline + 1)
        reopened = SchwabLogin(http, store, "market")
        with pytest.raises(SourceError) as error:
            await SchwabMarket(reopened, reopened.grant).check()
        assert error.value.status == 401 and reopened.status()["reauthorize"]
        assert len(stand.exchanges) == 2
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_schwab_market_returns_bars_chain_and_timestamped_option_book(test_data, monkeypatch):
    store, stand = test_data
    http = Http("tests", httpx.MockTransport(stand))
    monkeypatch.setattr(wire, "utcnow", lambda: NOW)
    monkeypatch.setattr(wire, "market_day", lambda at=None: (at or NOW).astimezone(wire.MARKET_TZ).date())
    try:
        login = SchwabLogin(http, store, "market")
        await login.finish(returned(login.begin(APP)))
        market = SchwabMarket(login, login.grant)
        assert not market.execution_quotes
        assert (await market.quotes(["SPY"]))["SPY"]["as_of"] == "2026-12-10T16:00:00Z"
        assert (await market.daily_bars(["SPY"], date(2026, 12, 10)))["SPY"] == [
            ["2026-12-10", 100, 103, 99, 101.5, 500],
        ]
        assert (await market.bars(["SPY"], NOW, "1m"))["SPY"][0][0] == MILLIS // 1000
        assert (await market.clock())["open"] is True
        chain = await market.analysis_chain("SPY", 101)
        assert chain["complete"] and chain["contracts"][0]["symbol"] == OPTION
        assert chain["contracts"][0]["iv"] == 0.22
        assert (await market.option_quotes([OPTION]))[OPTION]["as_of"] == "2026-12-10T16:00:00Z"
        monkeypatch.setattr(wire, "utcnow", lambda: NOW + timedelta(seconds=61))
        assert await market.option_quotes([OPTION]) == {}
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_schwab_broker_reads_account_and_checks_complex_orders_before_writing(test_data):
    store, stand = test_data
    http = Http("tests", httpx.MockTransport(stand))
    try:
        login = SchwabLogin(http, store, "broker")
        await login.finish(returned(login.begin(APP)))
        broker = SchwabBroker(login, login.grant, store)
        broker.allow_write = lambda: True
        account = await broker.account()
        assert account["cash"] == 2500 and account["number"] == "5678" and "12345678" not in account["id"]
        assert (await broker.positions())[0]["shares"] == 120 and broker.held_options()[0]["contracts"] == -1
        assert (await broker.open_orders("SPY"))[0]["id"] == "1989"
        stand.closed_parent = True
        assert [(order["id"], order["side"]) for order in await broker.open_orders("SPY")] == [
            ("1990", "sell")
        ]
        stand.closed_parent = False
        assert not hasattr(broker, "replace_order")
        stand.complex = True
        with pytest.raises(SourceError):
            await broker.open_orders("SPY")
        with pytest.raises(SourceError):
            await broker.submit_order(REQUEST | {"qty": 0.5})
        assert not stand.posts
        stand.complex = False
        assert store.open_order(
            {
                "symbol": "SPY",
                "account_id": account["id"],
                "paper": False,
                "request": REQUEST,
                "client_order_id": "confirmed",
            }
        )
        placed = await broker.submit_order(REQUEST)
        assert placed["id"] == "1989"
        assert stand.posts[0]["orderType"] == "STOP_LIMIT"
        assert stand.posts[0]["stopPrice"] == 102.2
        assert "client_order_id" not in stand.posts[0]
        assert store.settle_order("confirmed", "submitted", broker_order_id=placed["id"])
        assert (await broker.find_order("confirmed"))["status"] == "new"
        await broker.cancel_order("1989")
        assert stand.deletes == [f"{ORDER_PATH}/1989"]
        stand.refused = True
        with pytest.raises(SourceError) as error:
            await broker.submit_order(REQUEST | {"type": "limit", "extended_hours": True, "stop_price": None})
        assert error.value.refused and "do not echo" not in str(error.value)
        assert stand.posts[-1]["session"] == "SEAMLESS"
    finally:
        await http.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("no_location", [True, False])
async def test_schwab_unknown_order_stays_blocked_by_desk_without_a_resend(test_data, no_location):
    store, stand = test_data
    http = Http("tests", httpx.MockTransport(stand))
    stand.no_location, stand.lost = no_location, not no_location
    try:
        login = SchwabLogin(http, store, "broker")
        await login.finish(returned(login.begin(APP)))
        broker = SchwabBroker(login, login.grant, store)
        broker.allow_write = lambda: True
        account = await broker.account()
        desk = Desk(store, Settings(store), SimpleNamespace(broker=broker, account=account), lambda: True)
        assert store.open_order(
            {
                "symbol": "SPY",
                "account_id": account["id"],
                "paper": False,
                "request": REQUEST,
                "client_order_id": "confirmed",
            }
        )
        with pytest.raises(TradingRefused) as error:
            await desk._send(broker, account, "SPY", REQUEST)
        assert error.value.status == 504 and store.order("confirmed")["status"] == "unknown"
        assert await broker.find_order("confirmed") is None
        with pytest.raises(TradingRefused) as blocked:
            await desk._refuse_while_unsettled("SPY", broker, account)
        assert blocked.value.status == 409 and len(stand.posts) == 1
    finally:
        await http.close()


def test_schwab_settings_sign_in_requires_password_and_never_returns_credentials(tmp_path, monkeypatch):
    async def no_background(engine):
        pass

    monkeypatch.setattr(Engine, "start", no_background)
    cfg = Config(host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="", demo=True)
    with TestClient(create_app(cfg)) as client:
        engine = client.app.state.engine
        transport = httpx.MockTransport(Stand())
        market, broker = (engine.connections.schwab[role] for role in ("market", "broker"))
        original = engine.http
        http = Http("tests", transport)
        market._http = broker._http = http
        try:
            assert client.post("/api/connections/schwab/market", json=APP).status_code == 400
            assert client.post("/api/password", json={"new": "correct horse"}).status_code == 200
            begin = client.post("/api/connections/schwab/market", json=APP)
            complete = client.put(
                "/api/connections/schwab/market", json={"returned": returned(begin.json()["url"])}
            )
            assert complete.json()["connected"] and not broker.status()["configured"]
            assert client.put("/api/settings", json={"sources": {"market": "schwab"}}).status_code == 200
            assert engine.research.market.name == "schwab"
            for endpoint in ("/api/settings", "/api/status"):
                answer = client.get(endpoint)
                assert answer.is_success and all(
                    secret not in answer.text
                    for secret in ("PRIVATE_ACCESS", "PRIVATE_REFRESH", APP["app_secret"])
                )
            assert (
                client.post("/api/password", json={"current": "correct horse", "new": ""}).status_code == 400
            )
            assert client.delete("/api/connections/schwab/market").json()["configured"] is False
        finally:
            engine.http = http
            client.portal.call(original.close)
