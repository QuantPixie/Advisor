"""Documented tastytrade responses. No authenticated requests leave the test transport."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from advisor.connections import SECRET_FIELDS, describe_providers
from advisor.sources import Http, SourceError
from advisor.sources.tastytrade import Tastytrade

NUMBER = "5WX01234"
ROOT = f"/accounts/{NUMBER}"
TAG = "advisor-testorder"
TICKET = {
    "symbol": "AAPL",
    "side": "buy",
    "type": "limit",
    "time_in_force": "day",
    "qty": "2",
    "limit_price": "174.25",
    "client_order_id": TAG,
}


def wrap(data, *, status=200, **metadata):
    return httpx.Response(status, json={"data": data, **metadata})


def account(number=NUMBER, level="owner", closed=False):
    return {
        "account": {"account-number": number, "margin-or-cash": "Cash", "is-closed": closed},
        "authority-level": level,
    }


def equity(**extra):
    return {
        "account-number": NUMBER,
        "symbol": "AAPL",
        "underlying-symbol": "AAPL",
        "instrument-type": "Equity",
        "quantity": "4",
        "quantity-direction": "Long",
        "multiplier": 1,
        "average-open-price": "170",
        "mark-price": "175",
    } | extra


def option(symbol, direction, quantity):
    return equity(
        symbol=symbol,
        **{
            "instrument-type": "Equity Option",
            "quantity-direction": direction,
            "quantity": quantity,
            "multiplier": 100,
            "average-open-price": "5",
            "mark-price": "6",
        },
    )


def receipt(body, **extra):
    sell = {"fills": [], "remaining-quantity": "2"}
    return (
        body
        | {
            "id": 191,
            "account-number": NUMBER,
            "status": "Live",
            "cancellable": True,
            "legs": [body["legs"][0] | sell],
            "received-at": "2026-12-11T15:01:00Z",
        }
        | extra
    )


class BrokerApi:
    def __init__(self, run=lambda request: httpx.Response(404)):
        self.run = run
        self.tokens = 0
        self.environment = "api.cert.tastyworks.com"
        self.accounts = [account()]
        self.rotate = False

    def __call__(self, request):
        assert request.url.host == self.environment
        assert request.headers["user-agent"] == "QuantPixie-Advisor/1.0"
        if request.url.path == "/oauth/token":
            self.tokens += 1
            assert request.method == "POST" and not request.headers.get("authorization")
            assert json.loads(request.content) == {
                "grant_type": "refresh_token",
                "client_secret": "test-secret",
                "refresh_token": "test-grant",
            }
            return httpx.Response(200, json={"access_token": f"test-token-{self.tokens}", "expires_in": 900})
        assert request.headers["authorization"] == f"Bearer test-token-{self.tokens}"
        if request.url.path == "/customers/me/accounts":
            if self.rotate and self.tokens == 1:
                return httpx.Response(401)
            return wrap({"items": self.accounts})
        if "/orders" in request.url.path:
            assert request.headers["accept-version"] == "20261012"
        return self.run(request)


def adapter(api, environment="sandbox", account_suffix=""):
    http = Http("test", httpx.MockTransport(api))
    return http, Tastytrade(http, "test-secret", "test-grant", environment, account_suffix)


async def test_selects_exactly_one_open_account_keeps_token_and_never_mixes_hosts():
    def run(request):
        assert request.url.path == ROOT + "/balances"
        return wrap(
            {
                "account-number": NUMBER,
                "currency": "USD",
                "net-liquidating-value": "17000",
                "cash-balance": "325",
                "equity-buying-power": "300",
                "derivative-buying-power": "325",
                "maintenance-requirement": "1000",
            }
        )

    api = BrokerApi(run)
    api.accounts += [account("5WT99000"), account("5WT00111", closed=True)]
    http, tasty = adapter(api, account_suffix="1234")
    try:
        result = await tasty.account()
        assert result["paper"] and result["equity"] == 17000 and result["buying_power"] == 300
        assert result["id"] == f"tastytrade:sandbox:{NUMBER}" and result["margin_multiplier"] == 1
        assert await tasty.account() == result and api.tokens == 1
        api.accounts = [account("5WT01234")]  # a later matching suffix must not switch the bound account
        with pytest.raises(SourceError) as failed:
            await tasty.account()
        assert failed.value.status == 409
    finally:
        await http.close()
    api.environment = "api.tastyworks.com"
    http, tasty = adapter(api, "production")
    api.accounts = [account()]
    try:
        result = await tasty.account()
        assert not result["paper"] and result["id"] == f"tastytrade:production:{NUMBER}"
    finally:
        await http.close()
    roles = describe_providers()["tastytrade"]["capabilities"]
    assert {"market", "chart_stream", "order_stream"} <= set(roles)
    assert not {"history", "intraday"} & set(roles)
    assert describe_providers()["tastytrade"]["requires"]["chart_stream"]["values"] == ["production"]
    assert {"tastytrade_client_secret", "tastytrade_refresh_token"} <= SECRET_FIELDS


async def test_personal_read_grant_can_supply_quotes_without_opening_an_account():
    def run(request):
        assert request.url.path == "/market-data/by-type" and request.url.params["equity"] == "AAPL,MSFT"
        return wrap(
            {
                "items": [
                    {
                        "instrument-type": "Equity",
                        "symbol": "AAPL",
                        "last": "102.5",
                        "prev-close": "100",
                        "last-trade-time": 1745962405535,
                        "volume": "212.0",
                        "ask": "103",
                    },
                    {"instrumentType": "Equity", "symbol": "MSFT", "last": "50", "prevClose": "50"},
                    {"instrumentType": "Equity Option", "symbol": "MSFT", "last": "7"},
                ]
            }
        )

    api = BrokerApi(run)
    api.accounts = []
    api.environment = "api.tastyworks.com"
    http, tasty = adapter(api, environment="production")
    try:
        quotes = await tasty.quotes(["AAPL", "MSFT", "AAPL"])
        assert quotes["AAPL"]["price"] == 102.5 and quotes["AAPL"]["day_volume"] == 212
        assert quotes["AAPL"]["as_of"].startswith("2025-04-29T")
        assert quotes["MSFT"]["price"] == quotes["MSFT"]["prev_close"] == 50
        assert not tasty.execution_quotes and not tasty._chosen
    finally:
        await http.close()


async def test_401_refresh_is_for_reads_and_account_binding_does_not_pick_arbitrarily():
    api = BrokerApi(lambda request: wrap({"account-number": NUMBER, "currency": "USD"}))
    api.rotate = True
    http, tasty = adapter(api)
    try:
        assert (await tasty.account())["number"] == NUMBER
        assert api.tokens == 2
    finally:
        await http.close()

    api = BrokerApi()
    api.accounts += [account("5WX01235")]
    http, tasty = adapter(api)
    try:
        with pytest.raises(SourceError, match="唯一"):
            await tasty.positions()
    finally:
        await http.close()


async def test_positions_resolve_both_forms_of_short_quantity_once_and_clear_on_conflict():
    rows = [
        equity(),
        option("AAPL  270115P00170000", "Long", "1"),
        option("AAPL  270115C00190000", "Short", "2"),
        option("AAPL  270115C00200000", "Short", "-3"),
    ]

    def run(request):
        assert request.url.path == ROOT + "/positions"
        assert request.url.params["include-marks"] == request.url.params["net-positions"] == "true"
        return wrap({"items": rows})

    http, tasty = adapter(BrokerApi(run))
    try:
        held = await tasty.positions()
        assert held[0]["shares"] == 4 and held[0]["unrealised_pl"] == 20
        puts_and_calls = tasty.held_options()
        assert [row["contracts"] for row in puts_and_calls] == [1, -2, -3]
        assert puts_and_calls[0]["contract"] == "AAPL270115P00170000" and puts_and_calls[0]["strike"] == 170
        rows[1] = option("AAPL  270115P00170000", "Long", "-1")
        with pytest.raises(SourceError, match="持仓"):
            await tasty.positions()
        assert tasty.held_options() == []
    finally:
        await http.close()


async def test_only_eod_balance_snapshots_are_equity_history(monkeypatch):
    monkeypatch.setattr("advisor.sources.tastytrade.market_day", lambda: datetime(2024, 3, 31).date())

    def run(request):
        assert request.method == "GET" and request.url.path == ROOT + "/balance-snapshots"
        assert request.url.params["time-of-day"] == "EOD"
        assert request.url.params["start-date"] == "2024-02-29"
        page = int(request.url.params["page-offset"])
        row = {
            "account-number": NUMBER,
            "time-of-day": "EOD",
            "snapshot-date": "2024-02-29" if page else "2024-03-04",
            "net-liquidating-value": "322.40",
        }
        return wrap(
            {
                "items": [row, row | {"time-of-day": "BOD", "net-liquidating-value": 125}],
                "current-balances": {"net-liquidating-value": 1},
            },
            pagination={"total-pages": 2},
        )

    http, source = adapter(BrokerApi(run))
    try:
        assert await source.history("1M") == [
            {"day": "2024-02-29", "equity": 322.40},
            {"day": "2024-03-04", "equity": 322.40},
        ]
    finally:
        await http.close()


async def test_chart_reads_partial_equity_executions_across_order_pages_and_checks_account():
    number = NUMBER

    def run(request):
        assert request.method == "GET" and request.url.path == ROOT + "/orders"
        assert request.url.params["underlying-instrument-type"] == "Equity"
        assert request.url.params["start-date"] and request.url.params["sort"] == "Desc"
        offset = int(request.url.params["page-offset"])
        leg = {
            "instrument-type": "Equity",
            "symbol": "AAPL",
            "action": "Sell to Close",
            "fills": [
                {
                    "fill-id": f"f{offset}",
                    "quantity": "2",
                    "fill-price": "112.50",
                    "filled-at": f"2026-12-11T10:0{offset}:00-05:00",
                }
            ],
        }
        row = {
            "id": 191 + offset,
            "account-number": number,
            "status": "Cancelled",
            "legs": [leg, leg | {"instrument-type": "Equity Option", "symbol": "other"}],
        }
        return wrap({"items": [row]}, pagination={"total-pages": 2})

    http, source = adapter(BrokerApi(run))
    try:
        rows = await source.fills()
        assert [row["id"] for row in rows] == ["f1", "f0"]
        assert rows[0] == {
            "symbol": "AAPL",
            "order_id": "192",
            "id": "f1",
            "side": "sell",
            "shares": 2,
            "price": 112.5,
            "at": "2026-12-11T15:01:00Z",
        }
        assert await source.fills("f0") == rows[:1]
        number = "other"
        with pytest.raises(SourceError):
            await source.fills()
    finally:
        await http.close()


async def test_open_orders_keeps_old_gtc_partials_and_filters_terminal_and_option_orders():
    sell = {
        "action": "Sell to Close",
        "instrument-type": "Equity",
        "symbol": "AAPL",
        "quantity": 4,
        "remaining-quantity": "2",
    }
    live = {
        "id": 20,
        "account-number": NUMBER,
        "order-type": "Limit",
        "status": "Live",
        "price": "190",
        "time-in-force": "GTC",
        "received-at": "2026-10-02T14:00:00Z",
        "legs": [sell],
    }
    canceled = live | {"id": 21, "status": "Cancelled"}
    derivative = live | {"id": 22, "legs": [sell | {"instrument-type": "Equity Option"}]}

    def run(request):
        assert request.url.path == ROOT + "/orders/live"
        page = request.url.params["page-offset"]
        return wrap(
            {"items": [derivative, canceled] if page == "0" else [live]}, pagination={"total-pages": 2}
        )

    http, tasty = adapter(BrokerApi(run))
    try:
        (order,) = await tasty.open_orders("AAPL")
        assert order["time_in_force"] == "gtc" and order["id"] == "20"
        assert order["status"] == "partially_filled" and order["filled"] == 2
        assert order["side"] == "sell"
    finally:
        await http.close()


async def test_only_exact_account_ticket_within_the_review_task_gets_one_live_post():
    requests = []

    def run(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith("dry-run"):
            assert body["external-identifier"] == TAG and body["time-in-force"] == "GTC Ext"
            assert body["price-effect"] == "Credit" and body["legs"][0]["action"] == "Sell to Close"
            assert body["advanced-instructions"]["strict-position-effect-validation"]
        return wrap({"order": receipt(body)}, status=201)

    http, tasty = adapter(BrokerApi(run))
    ticket = TICKET | {"side": "sell", "time_in_force": "gtc", "extended_hours": True}
    try:
        with pytest.raises(SourceError) as failure:
            await tasty.submit_order(ticket)
        assert failure.value.undelivered and requests == []
        await tasty.review_order(ticket)
        with pytest.raises(SourceError):
            await asyncio.create_task(tasty.submit_order(ticket))
        assert len(requests) == 1
        with pytest.raises(SourceError):
            await tasty.submit_order(ticket | {"limit_price": "175"})
        await tasty.review_order(ticket)
        placed = await tasty.submit_order(ticket)
        assert placed["id"] == "191" and placed["status"] == "new"
        assert requests[-2][0] == ROOT + "/orders/dry-run" and requests[-1][0] == ROOT + "/orders"
        assert requests[-2][1] == requests[-1][1]
        with pytest.raises(SourceError):
            await tasty.submit_order(ticket)
        assert len(requests) == 3
    finally:
        await http.close()


@pytest.mark.parametrize("problem", ["warning", "changed", "422", "read-only"])
async def test_unclean_reviews_never_authorize_a_submission(problem):
    calls = []

    def run(request):
        calls.append(request.url.path)
        assert request.url.path.endswith("dry-run")
        body = json.loads(request.content)
        if problem == "422":
            return httpx.Response(
                422,
                json={
                    "error": {
                        "message": "Buying power exceeded",
                        "errors": [{"code": "preflight_failure", "message": "Auth test-secret"}],
                    }
                },
            )
        proposed = receipt(body)
        if problem == "changed":
            proposed["price"] = "175"
        data = {"order": proposed}
        if problem == "warning":
            data["warnings"] = [{"code": "tif.next_valid_session", "message": "Future session"}]
        return wrap(data, status=201)

    api = BrokerApi(run)
    if problem == "read-only":
        api.accounts = [account(level="read-only")]
    http, tasty = adapter(api)
    try:
        with pytest.raises(SourceError) as failed:
            await tasty.review_order(TICKET)
        assert "test-secret" not in str(failed.value)
        with pytest.raises(SourceError):
            await tasty.submit_order(TICKET)
        assert calls == ([] if problem == "read-only" else [ROOT + "/orders/dry-run"])
    finally:
        await http.close()


@pytest.mark.parametrize("find", [True, False])
async def test_lost_submit_is_searched_by_original_tag_across_history_and_never_replayed(find):
    sent = None
    posts = []
    searches = []

    def run(request):
        nonlocal sent
        if request.method == "POST":
            posts.append(request.url.path)
            body = json.loads(request.content)
            if request.url.path.endswith("dry-run"):
                return wrap({"order": receipt(body)}, status=201)
            sent = receipt(body, status="Filled")
            raise httpx.ReadTimeout("response disappeared", request=request)
        searches.append(request.url.path)
        if request.url.path.endswith("/orders/live"):
            return wrap({"items": []})
        assert request.url.path == ROOT + "/orders" and "start-date" in request.url.params
        other_id = sent | {"id": 192, "external-identifier": "another-request"}
        return wrap({"items": [other_id, sent] if find else [other_id]})

    http, tasty = adapter(BrokerApi(run))
    try:
        await tasty.review_order(TICKET)
        if find:
            order = await tasty.submit_order(TICKET)
            assert order["id"] == "191" and order["status"] == "filled" and order["filled"] == 2
        else:
            with pytest.raises(SourceError) as failure:
                await tasty.submit_order(TICKET)
            assert not failure.value.refused and not failure.value.undelivered
        assert posts == [ROOT + "/orders/dry-run", ROOT + "/orders"]
        assert searches == [ROOT + "/orders/live", ROOT + "/orders"]
    finally:
        await http.close()


async def test_cancel_only_cancellable_single_equity_order_and_never_retries_mutation():
    method = []
    row = {
        "id": 191,
        "account-number": NUMBER,
        "order-type": "Limit",
        "status": "Live",
        "time-in-force": "Day",
        "cancellable": True,
        "legs": [{"symbol": "AAPL", "instrument-type": "Equity", "quantity": 2, "action": "Buy to Open"}],
    }

    def run(request):
        method.append(request.method)
        assert request.url.path == ROOT + "/orders/191"
        if request.method == "GET":
            return wrap(row)
        return wrap(row | {"status": "Cancel Requested"})

    http, tasty = adapter(BrokerApi(run))
    try:
        await tasty.cancel_order("191")
        assert method == ["GET", "DELETE"]
        row["complex-order-id"] = "2022"
        with pytest.raises(SourceError):
            await tasty.cancel_order("191")
        assert method == ["GET", "DELETE", "GET"]
    finally:
        await http.close()


async def test_clock_uses_session_boundaries_and_rejects_unsupported_terms(monkeypatch):
    monkeypatch.setattr(
        "advisor.sources.tastytrade.utcnow", lambda: datetime(2026, 12, 11, 17, 41, tzinfo=UTC)
    )

    def run(request):
        assert request.url.path == "/market-time/equities/sessions/current"
        return wrap(
            {
                "open-at": "2026-12-11T14:30:00Z",
                "close-at": "2026-12-11T18:00:00Z",
                "next-session": {"open-at": "2026-12-14T14:30:00Z"},
            }
        )

    http, tasty = adapter(BrokerApi(run))
    try:
        assert await tasty.clock() == {"open": True, "next_open": "2026-12-14T14:30:00Z"}
        for extra in [
            {"type": "market", "time_in_force": "gtc"},
            {"type": "stop", "extended_hours": True},
            {"qty": "2.5"},
            {"order_class": "bracket"},
            {"legs": []},
        ]:
            assert tasty.unsupported(TICKET | extra)
        assert tasty.unsupported(TICKET | {"type": "stop", "time_in_force": "gtc"}) is None
    finally:
        await http.close()


async def test_real_submit_uses_once_only_request_on_expired_token_response():
    posts = []

    def run(request):
        posts.append(request.url.path)
        assert request.method == "POST"
        if request.url.path.endswith("dry-run"):
            return wrap({"order": receipt(json.loads(request.content))}, status=201)
        return httpx.Response(401, json={"error": {"code": "unauthorized"}})

    api = BrokerApi(run)
    http, tasty = adapter(api)
    try:
        await tasty.review_order(TICKET)
        with pytest.raises(SourceError) as failure:
            await tasty.submit_order(TICKET)
        assert failure.value.refused and api.tokens == 1
        assert posts == [ROOT + "/orders/dry-run", ROOT + "/orders"]
    finally:
        await http.close()


async def test_dxlink_checks_entitlement_and_destination_before_sending_any_token():
    def respond(request):
        assert request.url.path == "/api-quote-tokens"
        return wrap({"dxlink-url": url, "token": "quote-only", "level": "api"})

    api = BrokerApi(respond)
    api.environment = "api.tastyworks.com"
    http, source = adapter(api, environment="production")
    try:
        for candidate in [
            "wss://fake.invalid/realtime",
            "wss://demo.dxfeed.com/delayed",
            "wss://dxfeed.com.fake.invalid/realtime",
            "wss://name@stream.dxfeed.com/realtime",
            "ws://stream.dxfeed.com/realtime",
        ]:
            url = candidate
            with pytest.raises(SourceError):
                await source.chart_session()
        url = "wss://stream.dxfeed.com/realtime"
        assert await source.chart_session() == (url, "quote-only")
    finally:
        await http.close()


async def test_account_stream_watches_only_this_account_and_ignores_initial_balances(monkeypatch):
    from advisor.sources import tastytrade

    http, source = adapter(BrokerApi())

    class Stream:
        def __init__(self):
            self.messages = iter(
                [
                    {"action": "connect", "status": "ok", "value": [NUMBER]},
                    {"type": "Balance", "data": {"account-number": NUMBER, "id": "1"}},
                    {"type": "Order", "data": {"account-number": "other", "id": "1"}},
                    {
                        "type": "Order",
                        "data": {"account-number": NUMBER, "id": "2", "underlying-symbol": "MSFT"},
                    },
                ]
            )

        async def send(self, text):
            assert json.loads(text) == {
                "action": "connect",
                "value": [NUMBER],
                "auth-token": "Bearer test-token-1",
                "request-id": 2,
            }

        async def recv(self):
            return json.dumps(next(self.messages))

    @asynccontextmanager
    async def socket(url):
        assert url == "wss://streamer.cert.tastyworks.com"
        yield Stream()

    monkeypatch.setattr(tastytrade, "socket", socket)
    try:
        async with aclosing(source.order_events()) as stream:
            assert await anext(stream) == {"event": "update", "order": {"symbol": "MSFT"}}
            assert source.order_stream_state == "live"
    finally:
        await http.close()
