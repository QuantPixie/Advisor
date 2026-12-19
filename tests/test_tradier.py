"""The Tradier adapter against a stand-in for its documented REST API (docs.tradier.com, read 2026-12-10)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources import tradier as tradier_module
from advisor.sources.tradier import LIVE_URL, Tradier
from advisor.util import MARKET_TZ

ACCOUNT = "6YA00001"
PROFILE = {"profile": {"account": {"account_number": ACCOUNT, "type": "margin", "status": "active"}}}
ORDER = {
    "id": 228175,
    "type": "limit",
    "symbol": "AAPL",
    "side": "buy",
    "quantity": 10.0,
    "status": "open",
    "duration": "day",
    "price": 150.0,
    "exec_quantity": 0.0,
    "create_date": "2026-12-10T15:00:00.000Z",
    "class": "equity",
    "tag": "advisor-0123456789abcdef01234567",
}


class Stand:
    """Tradier as its documentation describes it, with the answers a test chooses."""

    def __init__(self, *, live: bool = True) -> None:
        self.live = live
        self.sent: list[httpx.Request] = []
        self.orders: list[dict[str, Any]] = [ORDER]
        self.placed: httpx.Response | Exception = httpx.Response(
            200, json={"order": {"id": 228176, "status": "ok"}}
        )
        self.after: dict[str, Any] | None = None
        self.clock = "open"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        base = f"{request.url.scheme}://{request.url.host}"
        if request.headers.get("Authorization") != "Bearer token":
            return httpx.Response(401, text="Invalid Access Token")
        if (base == LIVE_URL) != self.live:
            return httpx.Response(401, text="Invalid Access Token")
        path = request.url.path
        if path == "/v1/user/profile":
            return httpx.Response(200, json=PROFILE)
        if path == "/v1/markets/quotes":
            return httpx.Response(
                200,
                json={
                    "quotes": {
                        "quote": {
                            "symbol": "SPY",
                            "last": 600.0,
                            "prevclose": 594.0,
                            "volume": 1000,
                            "trade_date": 1796000000000,
                            "bid_date": 1796000000000,
                            "ask_date": 1796000001000,
                            "bid": 0,
                            "ask": 600.1,
                        }
                    }
                },
            )
        if path == "/v1/markets/clock":
            return httpx.Response(200, json={"clock": {"state": self.clock}})
        if path == f"/v1/accounts/{ACCOUNT}/orders" and request.method == "GET":
            return httpx.Response(200, json={"orders": {"order": self.orders} if self.orders else "null"})
        if path == f"/v1/accounts/{ACCOUNT}/orders" and request.method == "POST":
            if isinstance(self.placed, Exception):
                raise self.placed
            return self.placed
        if path == f"/v1/accounts/{ACCOUNT}/orders/228176":
            return httpx.Response(200, json={"order": self.after or ORDER | {"id": 228176}})
        if path == f"/v1/accounts/{ACCOUNT}/balances":
            return httpx.Response(
                200,
                json={
                    "balances": {
                        "account_type": "margin",
                        "total_equity": 1000.0,
                        "total_cash": 200.0,
                        "current_requirement": 50.0,
                        "margin": {"stock_buying_power": 400.0, "option_buying_power": 200.0},
                    }
                },
            )
        if path == f"/v1/accounts/{ACCOUNT}/positions":
            return httpx.Response(200, json={"positions": "null"})
        return httpx.Response(404, text="not found")

    def posts(self) -> list[dict[str, list[str]]]:
        return [parse_qs(request.content.decode()) for request in self.sent if request.method == "POST"]


def adapter(stand: Stand) -> Tradier:
    return Tradier(Http("test", transport=httpx.MockTransport(stand)), "token")


def request(**more: Any) -> dict[str, Any]:
    return {
        "symbol": "AAPL",
        "side": "buy",
        "type": "limit",
        "qty": "10",
        "time_in_force": "day",
        "limit_price": 150.0,
        "client_order_id": "advisor-fedcba9876543210fedcba98",
    } | more


async def test_historical_balances_use_exact_dates_for_three_months(monkeypatch):
    monkeypatch.setattr(tradier_module, "market_day", lambda: datetime(2026, 12, 9).date())
    rows = [
        {"date": "2026-09-08", "value": 1},
        {"date": "2026-12-08", "value": 114},
        {"date": "2026-09-09", "value": "132.10"},
    ]

    def read(request):
        assert request.method == "GET"
        if request.url.path == "/v1/user/profile":
            return httpx.Response(200, json=PROFILE)
        assert request.url.path == f"/v1/accounts/{ACCOUNT}/historical-balances"
        assert request.url.params["period"] == "YEAR"
        return httpx.Response(200, json={"historical_balances": {"balances": {"balance": rows}}})

    http = Http("test", transport=httpx.MockTransport(read))
    source = Tradier(http, "token")
    try:
        assert await source.history("3M") == [
            {"day": "2026-09-09", "equity": 132.1},
            {"day": "2026-12-08", "equity": 114},
        ]
        rows.append({"date": "2026-12-08", "value": 82})
        with pytest.raises(SourceError):
            await source.history("3M")
    finally:
        await http.close()


def test_a_token_is_tried_live_first_and_then_on_the_sandbox_whose_prices_are_late():
    stand = Stand(live=False)
    source = adapter(stand)
    quotes = asyncio.run(source.quotes(["SPY"]))
    assert quotes["SPY"]["price"] == 600.0 and quotes["SPY"]["bid"] is None  # zero is no bid
    assert quotes["SPY"]["quote_at"] == quotes["SPY"]["as_of"] is not None
    assert quotes["SPY"]["change_pct"] == pytest.approx(1.0101, rel=1e-3)
    assert [request.url.host for request in stand.sent[:2]] == ["api.tradier.com", "sandbox.tradier.com"]
    assert source.delayed and "15" in source.feeds["stocks"]
    account = asyncio.run(source.account())
    assert account["paper"] and account["id"] == ACCOUNT and account["buying_power"] == 400.0
    assert account["maintenance_margin"] == 50.0 and "margin_multiplier" not in account


def test_a_token_no_address_knows_is_said_so():
    source = Tradier(Http("test", transport=httpx.MockTransport(Stand())), "wrong")
    with pytest.raises(SourceError) as refused:
        asyncio.run(source.quotes(["SPY"]))
    assert refused.value.status == 401 and "Access Token" in str(refused.value)


def test_an_order_is_sent_once_with_our_id_as_its_tag_and_read_back():
    stand = Stand()
    stand.after = ORDER | {
        "id": 228176,
        "status": "rejected",
        "reason_description": "Not enough buying power",
    }
    placed = asyncio.run(adapter(stand).submit_order(request()))
    (form,) = stand.posts()
    assert form["tag"] == ["advisor-fedcba9876543210fedcba98"] and form["duration"] == ["day"]
    assert form["class"] == ["equity"] and form["price"] == ["150.0"]
    # Taken with HTTP 200, then turned down by the brokerage: that is a refusal on the order.
    assert placed["status"] == "rejected" and placed["detail"] == "Not enough buying power"


def test_a_refusal_places_nothing_and_silence_is_looked_up_once_never_resent():
    stand = Stand()
    stand.placed = httpx.Response(400, json={"errors": {"error": ["Backoffice rejected override"]}})
    with pytest.raises(SourceError) as refused:
        asyncio.run(adapter(stand).submit_order(request()))
    assert refused.value.refused and "Backoffice" in str(refused.value)

    stand = Stand()
    stand.placed = httpx.ReadTimeout("no answer")
    stand.orders = [ORDER | {"id": 228177, "tag": "advisor-fedcba9876543210fedcba98"}]
    found = asyncio.run(adapter(stand).submit_order(request()))
    assert found["id"] == "228177" and len(stand.posts()) == 1

    stand.orders = []  # the day's list does not show it: nobody knows, and nothing is sent again
    with pytest.raises(SourceError) as unknown:
        asyncio.run(adapter(stand).submit_order(request()))
    assert not unknown.value.refused and not unknown.value.undelivered
    assert len(stand.posts()) == 2  # one for each order asked for, none repeated


def test_throttling_is_a_refusal_in_plain_text():
    stand = Stand()
    stand.placed = httpx.Response(400, text="Quota Violation")
    with pytest.raises(SourceError) as refused:
        asyncio.run(adapter(stand).submit_order(request()))
    assert refused.value.status == 429 and refused.value.refused


def test_what_tradier_would_not_take_is_said_before_anything_is_sent(monkeypatch):
    source = adapter(Stand())
    assert "合成单" in source.unsupported(request(order_class="oco"))
    assert source.unsupported(request(stop_loss={"stop_price": 140}))
    assert source.unsupported(request(time_in_force="gtc", extended_hours=True))
    assert source.unsupported(request(type="market", extended_hours=True))
    assert source.unsupported(request(type="market", time_in_force="gtc"))
    assert source.unsupported(request(client_order_id="advisor_bad id"))
    noon = datetime(2026, 12, 10, 12, 0, tzinfo=MARKET_TZ)
    evening = datetime(2026, 12, 10, 17, 0, tzinfo=MARKET_TZ)
    assert tradier_module._window(noon) is None and tradier_module._window(evening) == "post"
    monkeypatch.setattr(tradier_module, "_window", lambda now=None: "post")
    assert source.unsupported(request(extended_hours=True)) is None


def test_an_extended_hours_order_goes_for_the_session_the_brokers_clock_says_is_on(monkeypatch):
    monkeypatch.setattr(tradier_module, "_window", lambda now=None: "pre")
    stand = Stand()
    stand.clock = "premarket"
    asyncio.run(adapter(stand).submit_order(request(extended_hours=True)))
    assert stand.posts()[0]["duration"] == ["pre"]
    stand = Stand()
    stand.clock = "closed"  # a holiday the calendar did not know of
    with pytest.raises(SourceError) as refused:
        asyncio.run(adapter(stand).submit_order(request(extended_hours=True)))
    assert refused.value.refused and stand.posts() == []


def test_positions_cost_per_share_and_options_held_with_their_sign():
    stand = Stand()
    rows = [
        {"symbol": "AAPL", "quantity": 10.0, "cost_basis": 1500.0},
        {"symbol": "AAPL270115P00140000", "quantity": -2.0, "cost_basis": -400.0},
    ]
    original = stand.__call__

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/positions"):
            return httpx.Response(200, json={"positions": {"position": rows}})
        if request.url.path == "/v1/markets/quotes":
            return httpx.Response(200, json={"quotes": {"quote": [{"symbol": "AAPL", "last": 160.0}]}})
        return original(request)

    source = Tradier(Http("test", transport=httpx.MockTransport(answer)), "token")
    (held,) = asyncio.run(source.positions())
    assert held["cost_basis"] == 150.0 and held["unrealised_pl"] == 100.0 and held["available"] is None
    (option,) = source.held_options()
    assert option["contracts"] == -2.0 and option["kind"] == "put" and option["strike"] == 140.0
    assert option["cost"] == 2.0 and option["price"] is None


def test_the_days_orders_list_one_order_as_itself_and_none_as_null():
    stand = Stand()
    stand.orders = [ORDER]
    (working,) = asyncio.run(adapter(stand).open_orders("AAPL"))
    assert working["client_order_id"] == ORDER["tag"] and working["status"] == "new"
    stand.orders = []
    assert asyncio.run(adapter(stand).open_orders("")) == []
    assert asyncio.run(adapter(stand).find_order("advisor-x")) is None


def test_longer_bars_are_built_from_fifteen_minute_ones():
    start = int(datetime(2026, 12, 10, 9, 30, tzinfo=MARKET_TZ).timestamp())
    rows = [[start + 900 * step, 10 + step, 11 + step, 9 + step, 10.5 + step, 100] for step in range(4)]
    built = tradier_module._built(rows, 30)
    assert [bar[0] - start for bar in built] == [0, 1800]
    assert built[0][1:] == [10, 12, 9, 11.5, 200]
