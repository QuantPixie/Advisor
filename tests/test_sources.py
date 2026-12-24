"""Source adapters against canned provider responses."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpcore
import httpx
import pytest

from advisor import wording
from advisor.analytics.credibility import title_tokens
from advisor.pagereader import PAGE_CHARS, USER_AGENT, PageReader, Unreadable, words
from advisor.sources import Http, SourceError
from advisor.sources import rss as rss_module
from advisor.sources import stream as stream_module
from advisor.sources.alpaca import Alpaca, _filed
from advisor.sources.demo import DemoMarket
from advisor.sources.rss import Rss, short_company_name
from advisor.sources.sec import FORMS, ITEMS_8K, Sec, untranslated
from advisor.sources.stream import (
    BUSY_SECONDS,
    FREE_SYMBOLS,
    REFUSED_SECONDS,
    OrderStream,
    TradeStream,
    _Heard,
)
from advisor.util import market_day, utcnow


def http_with(handler) -> Http:
    return Http("test-agent", transport=httpx.MockTransport(handler))


async def test_alpaca_falls_back_to_the_feed_the_subscription_allows():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        assert request.headers["APCA-API-KEY-ID"] == "PK123"
        if request.url.params["feed"] == "sip" and "end" not in request.url.params:
            return httpx.Response(
                403, json={"message": "subscription does not permit querying recent SIP data"}
            )
        if "page_token" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "bars": {
                        "NVDA": [{"t": "2026-11-25T05:00:00Z", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10}]
                    },
                    "next_page_token": "p2",
                },
            )
        return httpx.Response(
            200,
            json={
                "bars": {"NVDA": [{"t": "2026-11-27T05:00:00Z", "o": 2, "h": 3, "l": 2, "c": 3, "v": 20}]},
                "next_page_token": None,
            },
        )

    alpaca = Alpaca(http_with(handler), "PK123", "secret")
    bars = await alpaca.daily_bars(["NVDA"], market_day() - timedelta(days=30))
    assert bars["NVDA"] == [["2026-11-25", 1, 2, 1, 2, 10], ["2026-11-27", 2, 3, 2, 3, 20]]
    assert "end" in seen[1] and seen[2]["page_token"] == "p2"  # delayed SIP, remembered for page two
    assert "延迟" in alpaca.feeds["stocks"]


async def test_alpaca_quote_measures_change_from_the_last_finished_session():
    today = utcnow().strftime("%Y-%m-%dT15:00:00Z")
    snapshots = {
        "LIVE": {
            "latestTrade": {"p": 110, "t": today},
            "dailyBar": {"t": today, "c": 109, "v": 500},
            "prevDailyBar": {"t": "2026-01-02T05:00:00Z", "c": 100},
        },
        "IDLE": {
            "latestTrade": {"p": 51, "t": "2026-01-02T21:00:00Z"},
            "dailyBar": {"t": "2026-01-02T05:00:00Z", "c": 50, "v": 900},
            "prevDailyBar": {"t": "2026-01-01T05:00:00Z", "c": 40},
        },
    }
    alpaca = Alpaca(http_with(lambda request: httpx.Response(200, json=snapshots)), "AK1", "s")
    quotes = await alpaca.quotes(["LIVE", "IDLE"])
    if utcnow().weekday() < 5 and market_day().isoformat() == today[:10]:
        assert quotes["LIVE"]["prev_close"] == 100 and round(quotes["LIVE"]["change_pct"]) == 10
    assert quotes["IDLE"]["prev_close"] == 50 and quotes["IDLE"]["change_pct"] == pytest.approx(2.0)


async def test_alpaca_quote_gives_the_sessions_close_once_it_is_over_and_never_a_print_of_the_evening(
    monkeypatch,
):
    """A line on a closing basis is judged by the session's own last price. Alpaca's latest trade goes
    on moving with what trades after the bell; its daily bar does not take those trades for its close.
    The quote gives that close once today's session is over, and none before or on a day without one."""
    session = {"open": True}
    monkeypatch.setattr("advisor.sources.alpaca.market_day", lambda: datetime(2026, 11, 30).date())
    monkeypatch.setattr("advisor.sources.alpaca.is_market_open", lambda: session["open"])
    snapshots = {
        "NVDA": {
            "latestTrade": {"p": 144.2, "t": "2026-11-30T23:10:00Z"},  # ten past six in the evening
            "dailyBar": {"t": "2026-11-30T05:00:00Z", "c": 146.1, "v": 500},
            "prevDailyBar": {"t": "2026-11-27T05:00:00Z", "c": 150},
        },
        "IDLE": {
            "latestTrade": {"p": 51, "t": "2026-11-27T21:00:00Z"},
            "dailyBar": {"t": "2026-11-27T05:00:00Z", "c": 50, "v": 900},
            "prevDailyBar": {"t": "2026-11-25T05:00:00Z", "c": 40},
        },
    }
    alpaca = Alpaca(http_with(lambda request: httpx.Response(200, json=snapshots)), "AK1", "s")
    assert (await alpaca.quotes(["NVDA", "IDLE"]))["NVDA"]["close"] is None  # the session is still on
    session["open"] = False
    quotes = await alpaca.quotes(["NVDA", "IDLE"])
    assert (quotes["NVDA"]["price"], quotes["NVDA"]["close"]) == (144.2, 146.1)
    assert quotes["IDLE"]["close"] is None  # no session today: yesterday's close is not today's


async def test_alpaca_option_chain_merges_open_interest_and_tolerates_a_data_only_key():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/options/contracts" in request.url.path:
            if request.url.host.startswith("paper"):
                return httpx.Response(401, json={"message": "unauthorized"})
            return httpx.Response(
                200,
                json={
                    "option_contracts": [{"symbol": "NVDA261218C00120000", "open_interest": "4321"}],
                    "next_page_token": None,
                },
            )
        return httpx.Response(
            200,
            json={
                "snapshots": {
                    "NVDA261218C00120000": {
                        "latestQuote": {"bp": 4.9, "ap": 5.1},
                        "impliedVolatility": 0.42,
                        "greeks": {"delta": 0.48},
                        "dailyBar": {"v": 1500},
                    },
                    "not-an-option": {},
                },
                "next_page_token": None,
            },
        )

    chain = await Alpaca(http_with(handler), "PK1", "s").option_chain("NVDA", 118.0)
    assert chain == [
        {
            "symbol": "NVDA261218C00120000",
            "kind": "call",
            "strike": 120.0,
            "expiry": "2026-12-18",
            "bid": 4.9,
            "ask": 5.1,
            "last": None,
            "iv": 0.42,
            "delta": 0.48,
            "gamma": None,
            "volume": 1500.0,
            "open_interest": 4321.0,
        }
    ]


async def test_alpaca_reads_any_window_of_the_chain_it_is_asked_for():
    asked: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        if "/options/contracts" in request.url.path:
            return httpx.Response(200, json={"option_contracts": [], "next_page_token": None})
        return httpx.Response(200, json={"snapshots": {}, "next_page_token": None})

    source = Alpaca(http_with(handler), "PK1", "s")
    window = {"expiries": (date(2027, 1, 15), date(2028, 1, 21)), "strikes": (90.0, 110.0)}
    assert await source.option_chain("NVDA", 118.0, **window) == []
    shown = ("expiration_date_gte", "expiration_date_lte", "strike_price_gte", "strike_price_lte")
    windows = {tuple(params[key] for key in shown) for params in asked}
    assert len(asked) == 2 and windows == {("2027-01-15", "2028-01-21", "90.0", "110.0")}


def whole_chain_of(pages: int):
    """A stand-in for Alpaca's two listings of one chain: ``pages`` pages of snapshots, a contract
    to each, and the terms of those contracts and of one more that nothing was quoted for."""
    expiries = [market_day() + timedelta(days=30 * (number + 1)) for number in range(pages + 1)]
    names = [f"NVDA{expiry:%y%m%d}C{(40 + number) * 1000:08d}" for number, expiry in enumerate(expiries)]
    asked: list[tuple[str, dict[str, str]]] = []

    def terms(number: int) -> dict[str, Any]:
        return {
            "symbol": names[number],
            "underlying_symbol": "NVDA",
            "expiration_date": expiries[number].isoformat(),
            "strike_price": str(40 + number),
            "type": "call",
            "status": "active",
            "tradable": True,
            "open_interest": "250",
            "open_interest_date": "2026-12-07",
        }

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        asked.append((request.url.path, params))
        if "/options/contracts" in request.url.path:
            return httpx.Response(
                200, json={"option_contracts": [terms(number) for number in range(pages + 1)]}
            )
        page = int(params.get("page_token", 0))
        snapshot = {
            "latestQuote": {"bp": 70.1, "ap": 70.9, "bs": 12, "as": 30, "t": "2026-12-08T15:00:00Z"},
            "latestTrade": {"p": 70.5, "t": "2026-12-08T14:30:00Z"},
            "impliedVolatility": 0.41,
            "greeks": {"delta": 0.93, "gamma": 0.002, "theta": -0.02, "vega": 0.11, "rho": 0.4},
            **({"dailyBar": {"v": 17}} if page else {}),  # the first has not traded today, or nobody said
        }
        return httpx.Response(
            200,
            json={
                "snapshots": {names[page]: snapshot},
                "next_page_token": str(page + 1) if page + 1 < pages else None,
            },
        )

    return handler, asked, names


async def test_alpaca_reads_a_whole_chain_to_its_last_page_with_no_window():
    handler, asked, names = whole_chain_of(pages=20)  # more than a window's read ever walks
    answer = await Alpaca(http_with(handler), "PK1", "s").analysis_chain("NVDA", 118.0)
    today = market_day().isoformat()
    quotes = [params for path, params in asked if "/snapshots/" in path]
    listings = [params for path, params in asked if "/options/contracts" in path]
    assert len(quotes) == 20 and len(listings) == 1
    # Neither listing is narrowed by strike, and only the terms are told how far out to look.
    assert all({"expiration_date_gte": today, "limit": "1000"}.items() <= params.items() for params in quotes)
    assert not any(key.startswith("strike_price") for params in quotes + listings for key in params)
    assert not any("expiration_date_lte" in params for params in quotes)
    assert listings[0]["expiration_date_gte"] == today
    assert listings[0]["expiration_date_lte"] == f"{market_day().year + 20}-12-31"

    contracts = answer["contracts"]
    assert [contract["symbol"] for contract in contracts] == names  # every one, nearest expiry first
    assert (answer["complete"], answer["scope"], answer["issues"]) == (True, "all", ["unquoted"])
    first, unquoted = contracts[0], contracts[-1]
    assert {key: first[key] for key in ("bid", "ask", "delta", "theta", "vega", "rho", "open_interest")} == {
        "bid": 70.1,
        "ask": 70.9,
        "delta": 0.93,
        "theta": -0.02,
        "vega": 0.11,
        "rho": 0.4,
        "open_interest": 250.0,
    }
    assert (first["quote_at"], first["trade_at"]) == ("2026-12-08T15:00:00Z", "2026-12-08T14:30:00Z")
    assert (first["bid_size"], first["ask_size"], first["open_interest_date"]) == (12.0, 30.0, "2026-12-07")
    assert first["feed"] == "opra" and first["plan_quote"]["underlying"] == "NVDA"
    # A day's volume is what was said of it, and nothing where nothing was said.
    assert [contract["volume"] for contract in contracts[:2]] == [None, 17.0]
    # Listed, and nothing quoted for it: it is there with its terms, and nothing is made up for it.
    assert (unquoted["bid"], unquoted["ask"], unquoted["volume"], unquoted["feed"]) == (
        None,
        None,
        None,
        None,
    )
    assert (unquoted["strike"], unquoted["open_interest"]) == (60.0, 250.0)
    assert set(first) == set(unquoted)


async def test_a_whole_chain_given_up_on_says_so_and_a_data_only_key_says_what_it_lacks(monkeypatch):
    handler, _, names = whole_chain_of(pages=5)
    monkeypatch.setattr("advisor.sources.alpaca.WHOLE_CHAIN_PAGES", 3)
    answer = await Alpaca(http_with(handler), "PK1", "s").analysis_chain("NVDA", 118.0)
    # The terms name every contract, so each is listed; three were quoted before the walk was given up.
    assert [contract["symbol"] for contract in answer["contracts"]] == names
    assert sum(contract["bid"] is not None for contract in answer["contracts"]) == 3
    assert (answer["complete"], answer["issues"]) == (False, ["snapshot_page_limit", "unquoted"])

    monkeypatch.setattr("advisor.sources.alpaca.WHOLE_CHAIN_PAGES", 300)
    monkeypatch.setattr("advisor.sources.alpaca.WHOLE_TERMS_PAGES", 1)
    cut_short = whole_chain_of(pages=2)[0]

    def more_terms(request: httpx.Request) -> httpx.Response:
        response = cut_short(request)
        if "/options/contracts" not in request.url.path:
            return response
        return httpx.Response(200, json=response.json() | {"next_page_token": "more"})

    answer = await Alpaca(http_with(more_terms), "PK1", "s").analysis_chain("NVDA", 118.0)
    assert (answer["complete"], answer["issues"]) == (False, ["terms_page_limit", "unquoted"])

    def data_only(request: httpx.Request) -> httpx.Response:
        if "/options/contracts" in request.url.path:
            return httpx.Response(403, json={"message": "forbidden"})
        if request.url.params["feed"] == "opra":
            return httpx.Response(403, json={"message": "OPRA agreement is not signed"})
        return handler(request)

    answer = await Alpaca(http_with(data_only), "PK1", "s").analysis_chain("NVDA", 118.0)
    # All that is quoted, read to the end - and no way to know what is listed and not quoted.
    assert len(answer["contracts"]) == 5 and not answer["complete"]
    assert answer["issues"] == ["terms_unavailable", "indicative_quotes", "open_interest_unavailable"]
    assert {contract["feed"] for contract in answer["contracts"]} == {"indicative"}


async def test_a_whole_chain_keeps_what_was_read_before_a_page_that_fails(monkeypatch):
    async def at_once(seconds: float) -> None:
        """The retries of a failing page, without their waits."""

    monkeypatch.setattr("advisor.sources.asyncio.sleep", at_once)
    handler, _, names = whole_chain_of(pages=4)

    def quotes_fail(request: httpx.Request) -> httpx.Response:
        if "/snapshots/" in request.url.path and request.url.params.get("page_token") == "2":
            return httpx.Response(503, text="upstream unavailable")
        return handler(request)

    answer = await Alpaca(http_with(quotes_fail), "PK1", "s").analysis_chain("NVDA", 118.0)
    assert [contract["symbol"] for contract in answer["contracts"]] == names
    assert [contract["bid"] is not None for contract in answer["contracts"]] == [
        True,
        True,
        False,
        False,
        False,
    ]
    assert (answer["complete"], answer["issues"]) == (False, ["snapshot_failed", "unquoted"])

    def terms_fail(request: httpx.Request) -> httpx.Response:
        if "/options/contracts" in request.url.path:
            return httpx.Response(503, text="upstream unavailable")
        return handler(request)

    answer = await Alpaca(http_with(terms_fail), "PK1", "s").analysis_chain("NVDA", 118.0)
    # The quotes read are kept; that they are the whole listing is not claimed.
    assert [contract["symbol"] for contract in answer["contracts"]] == names[:4]
    assert (answer["complete"], answer["issues"]) == (False, ["terms_failed", "open_interest_unavailable"])

    def unreadable(request: httpx.Request) -> httpx.Response:
        response = handler(request)
        if "/snapshots/" not in request.url.path or request.url.params.get("page_token"):
            return response
        return httpx.Response(200, json=response.json() | {"snapshots": {"NVDA1 adjusted": {}}})

    answer = await Alpaca(http_with(unreadable), "PK1", "s").analysis_chain("NVDA", 118.0)
    assert (
        len(answer["contracts"]) == 5
    )  # the terms still name the contract the first page should have quoted
    assert not answer["complete"] and answer["issues"] == ["unreadable_contracts", "unquoted"]

    def first_page_fails(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream unavailable")

    with pytest.raises(SourceError):  # nothing was read: there is nothing to keep
        await Alpaca(http_with(first_page_fails), "PK1", "s").analysis_chain("NVDA", 118.0)


async def test_the_simulated_chain_is_whole_and_agrees_with_every_window_of_it():
    market, spot, today = DemoMarket(), 118.0, market_day()
    answer = await market.analysis_chain("NVDA", spot)
    contracts = answer["contracts"]
    assert (answer["complete"], answer["scope"], answer["issues"]) == (True, "all", ["simulated"])
    order = [(row["expiry"], row["strike"], row["kind"]) for row in contracts]
    assert order == sorted(order) and len(set(order)) == len(order)
    assert (
        min(row["strike"] for row in contracts)
        < spot * 0.45
        < spot * 1.75
        < max(row["strike"] for row in contracts)
    )
    # Long-dated calls deep in the money are there to be read, with the Greeks of their own pricing.
    far = [
        row
        for row in contracts
        if row["kind"] == "call" and date.fromisoformat(row["expiry"]) >= today + timedelta(days=365)
    ]
    assert {row["expiry"][:4] for row in far} >= {str(today.year + 2)}
    assert any(row["delta"] >= 0.8 and row["theta"] < 0 < row["vega"] and row["gamma"] > 0 for row in far)
    # A contract is the same in the whole chain as in a window of it, near or far.
    whole = {row["symbol"]: row for row in contracts}
    windows = [
        await market.option_chain("NVDA", spot),
        await market.option_chain(
            "NVDA",
            spot,
            expiries=(today + timedelta(days=300), today + timedelta(days=900)),
            strikes=(spot * 0.4, spot * 0.6),
        ),
    ]
    for window in windows:
        assert window
        for row in window:
            assert {key: whole[row["symbol"]][key] for key in row if key != "gamma"} == {
                key: value for key, value in row.items() if key != "gamma"
            }


async def test_missing_cost_does_not_hide_a_holding_and_bad_quantity_is_not_a_flat_snapshot():
    row = {"asset_class": "us_equity", "symbol": "TSLA", "side": "long", "qty": "4"}
    alpaca = Alpaca(http_with(lambda request: httpx.Response(200, json=[row])), "key", "secret")
    (held,) = await alpaca.positions()
    assert (held["symbol"], held["shares"], held["cost_basis"]) == ("TSLA", 4, None)
    row["qty"] = "unreadable"
    with pytest.raises(SourceError):
        await alpaca.positions()


async def test_alpaca_reads_the_account_it_belongs_to_and_never_writes():
    methods = set()

    def handler(request: httpx.Request) -> httpx.Response:
        methods.add(request.method)
        if request.url.host == "paper-api.alpaca.markets":
            return httpx.Response(401, text="unauthorized")  # live keys are unknown to the paper API
        if request.url.path == "/v2/account":
            balances = {"equity": "120000.5", "cash": "20000", "buying_power": "40000"}
            return httpx.Response(
                200, json={"id": "0d18ae51-live", "account_number": "9034005019", **balances}
            )
        return httpx.Response(
            200,
            json=[
                {
                    "symbol": "NVDA",
                    "asset_class": "us_equity",
                    "side": "long",
                    "qty": "60",
                    "qty_available": "45",
                    "avg_entry_price": "140.25",
                    "current_price": "149.8",
                    "market_value": "8988",
                    "unrealized_pl": "573",
                    "unrealized_plpc": "0.0681",
                    "change_today": "-0.012",
                },
                {
                    "symbol": "TSLA",
                    "asset_class": "us_equity",
                    "side": "short",
                    "qty": "5",
                    "avg_entry_price": "300",
                },
                {
                    "symbol": "BTCUSD",
                    "asset_class": "crypto",
                    "side": "long",
                    "qty": "1",
                    "avg_entry_price": "9",
                },
            ],
        )

    alpaca = Alpaca(http_with(handler), "PK-looks-like-paper", "s")
    account = await alpaca.account()
    assert account["equity"] == 120000.5 and account["paper"] is False  # found on the live API
    assert account["id"] == "0d18ae51-live"  # which account: a confirmed order is tied to it
    long, short = await alpaca.positions()
    assert (long["symbol"], long["shares"], long["cost_basis"]) == ("NVDA", 60.0, 140.25)
    assert long["available"] == 45.0 and short["available"] is None  # what open orders have not claimed
    assert long["unrealised_pct"] == pytest.approx(6.81) and long["day_change_pct"] == pytest.approx(-1.2)
    assert short["shares"] == -5.0  # stocks only: the crypto position is left out
    assert methods == {"GET"}


async def test_alpaca_intraday_bars_carry_timestamps_and_quotes_carry_the_book():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/bars"):
            assert request.url.params["timeframe"] == "5Min" and "T" in request.url.params["start"]
            rows = [{"t": "2026-11-27T14:30:00Z", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10}]
            return httpx.Response(200, json={"bars": {"NVDA": rows}, "next_page_token": None})
        quote = {
            "latestTrade": {"p": 149.8, "t": "2026-11-27T20:00:00Z"},
            "latestQuote": {"bp": 149.8, "ap": 0},
        }
        return httpx.Response(200, json={"NVDA": quote})

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    bars = await alpaca.bars(["NVDA"], utcnow() - timedelta(days=2), "5m")
    assert bars["NVDA"] == [[1795789800, 1, 2, 1, 2, 10]]
    quote = (await alpaca.quotes(["NVDA"]))["NVDA"]
    assert quote["bid"] == 149.8 and quote["ask"] is None  # a zero ask means nobody is offering


ORDER_ID = "61e69015-8549-4bfd-b9c3-01e75843f47d"
ACCEPTED = {
    "id": ORDER_ID,
    "client_order_id": "advisor-1",
    "symbol": "NVDA",
    "side": "buy",
    "type": "limit",
    "qty": "10",
    "filled_qty": "0",
    "limit_price": "100",
    "status": "accepted",
    "order_class": "bracket",
    "legs": [{"id": "leg-1", "type": "limit", "limit_price": "110", "qty": "10", "status": "held"}],
}


def broker(post: list, lookup: httpx.Response | None = None):
    """A stand-in for Alpaca's trading API; ``post`` holds what each POST should do, in order."""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.host == "paper-api.alpaca.markets":
            return httpx.Response(401, text="unauthorized")  # these keys belong to the live API
        if request.url.path == "/v2/account":
            return httpx.Response(200, json={"equity": "100000"})
        if request.method == "POST":
            outcome = post.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        if request.url.path == "/v2/orders:by_client_order_id":
            assert request.url.params["client_order_id"] == "advisor-1"
            return lookup or httpx.Response(404, json={"message": "order not found"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json=[ACCEPTED])

    return Alpaca(http_with(handler), "AK1", "s"), seen


async def test_an_order_is_sent_once_and_to_the_account_the_keys_belong_to():
    alpaca, seen = broker([httpx.Response(200, json=ACCEPTED)])
    order = await alpaca.submit_order({"symbol": "NVDA", "client_order_id": "advisor-1"})
    assert (order["id"], order["status"], order["shares"], order["legs"][0]["limit_price"]) == (
        ORDER_ID,
        "accepted",
        10.0,
        110.0,
    )
    assert seen == [("GET", "/v2/account"), ("POST", "/v2/orders")]  # resolved first, then one POST

    assert (await alpaca.open_orders("NVDA"))[0]["order_class"] == "bracket"
    await alpaca.cancel_order(ORDER_ID)
    assert seen[-1] == ("DELETE", f"/v2/orders/{ORDER_ID}")
    with pytest.raises(ValueError):
        await alpaca.cancel_order("../v2/positions")  # only a real order id reaches the URL


# What Alpaca's paper API answered for orders in options on 2026-12-01, cut down to what is read here.
PUT, CALL, LOW_PUT = "NVDA261209P00150000", "NVDA261209C00172500", "NVDA261209P00143000"


def option_row(contract: str, side: str, intent: str, **more) -> dict:
    row = {"symbol": contract, "asset_class": "us_option", "side": side}
    return (
        row | {"position_intent": f"{side}_to_{intent}", "type": "limit", "qty": "1", "status": "new"} | more
    )


RESTING_PUT = option_row(PUT, "buy", "open", id="order-put", order_class="simple", limit_price="0.1")
RESTING_PUT |= {"client_order_id": "advisor-put", "filled_qty": "0", "time_in_force": "day"}
COLLAR = {
    "id": "order-collar",
    "client_order_id": "advisor-collar",
    "symbol": "",  # a multi-leg order is filed under no symbol at all
    "asset_class": "",
    "side": "",
    "order_class": "mleg",
    "type": "limit",
    "qty": "2",
    "filled_qty": "0",
    "limit_price": "0.47",
    "time_in_force": "day",
    "status": "new",
    "legs": [
        option_row(PUT, "buy", "open", order_class="mleg", ratio_qty="1"),
        option_row(CALL, "sell", "open", order_class="mleg", ratio_qty="1"),
    ],
}
ELSEWHERE = option_row("AAPL261209P00150000", "buy", "open", id="order-aapl", order_class="simple")


async def test_an_option_order_is_worded_for_alpaca_and_found_again_under_its_stock():
    sent: list[dict] = []
    asked: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v2/account":
            return httpx.Response(200, json={"id": "paper-1"})
        if path == "/v2/orders" and request.method == "POST":
            sent.append(json.loads(request.content))
            return httpx.Response(200, json=RESTING_PUT | {"status": "pending_new"})
        if path == "/v2/orders":
            asked.append(dict(request.url.params))
            if "symbols" in request.url.params:  # by a stock's symbol: its orders in shares, nothing else
                return httpx.Response(200, json=[ACCEPTED])
            return httpx.Response(200, json=[COLLAR, RESTING_PUT, ELSEWHERE, ACCEPTED])
        if path == "/v2/positions":
            shares = {"symbol": "NVDA", "asset_class": "us_equity", "side": "long", "qty": "200"}
            shares |= {"avg_entry_price": "157", "qty_available": "100"}  # a hundred are held for the call
            call = {"symbol": CALL, "asset_class": "us_option", "side": "short", "qty": "-1"}
            call |= {"avg_entry_price": "1.5", "qty_available": "-1"}
            put = {"symbol": PUT, "asset_class": "us_option", "side": "long", "qty": "2"}
            return httpx.Response(
                200, json=[shares, call, put | {"avg_entry_price": "3", "qty_available": "1"}]
            )
        assert path == "/v1beta1/options/quotes/latest" and request.url.params["symbols"] == f"{PUT},{CALL}"
        quotes = {PUT: {"bp": 3.1, "ap": 3.25, "t": "2026-12-01T17:20:06Z"}, CALL: {"bp": 1.5, "ap": 1.62}}
        return httpx.Response(200, json={"quotes": quotes})

    alpaca = Alpaca(http_with(handler), "PK1", "s")
    order = {"qty": "2", "type": "limit", "time_in_force": "day", "client_order_id": "advisor-put"}
    legs = [
        {
            "contract": PUT,
            "side": "buy",
            "intent": "open",
            "kind": "put",
            "strike": 150.0,
            "expiry": "2026-12-09",
        },
        {"contract": CALL, "side": "sell", "intent": "open", "kind": "call", "strike": 172.5},
    ]
    # One leg is an order for that contract, and says whether it opens or closes: Alpaca refuses one
    # that would do the other.
    placed = await alpaca.submit_option_order(
        order | {"underlying": "NVDA", "legs": legs[:1], "limit_price": "3.25"}
    )
    assert placed["id"] == "order-put" and placed["status"] == "pending_new"
    # Two legs are one order that fills as a whole, at one net price; a credit is written negative.
    await alpaca.submit_option_order(order | {"underlying": "NVDA", "legs": legs, "limit_price": "-0.10"})
    assert sent == [
        order | {"symbol": PUT, "side": "buy", "position_intent": "buy_to_open", "limit_price": "3.25"},
        order
        | {
            "order_class": "mleg",
            "limit_price": "-0.10",
            "legs": [
                {"symbol": PUT, "side": "buy", "position_intent": "buy_to_open", "ratio_qty": "1"},
                {"symbol": CALL, "side": "sell", "position_intent": "sell_to_open", "ratio_qty": "1"},
            ],
        },
    ]

    # Asking for the stock's orders by its symbol finds none of these, so every open order is read
    # and the stock's are picked out by their contracts: not another stock's, and no order in shares.
    collar, put = await alpaca.open_option_orders("NVDA")
    assert "symbols" not in asked[0] and asked[0]["status"] == "open"
    assert (collar["id"], collar["contracts"], collar["limit_price"]) == ("order-collar", 2.0, 0.47)
    assert [
        (leg["contract"], leg["kind"], leg["strike"], leg["side"], leg["intent"]) for leg in collar["legs"]
    ] == [
        (PUT, "put", 150.0, "buy", "open"),
        (CALL, "call", 172.5, "sell", "open"),
    ]
    assert (put["id"], put["underlying"], put["legs"][0]["expiry"]) == ("order-put", "NVDA", "2026-12-09")
    assert await alpaca.open_orders("NVDA")  # the orders in shares are read as before

    assert await alpaca.option_quotes([PUT, CALL]) == {
        PUT: {"bid": 3.1, "ask": 3.25, "as_of": "2026-12-01T17:20:06Z"},
        CALL: {"bid": 1.5, "ask": 1.62, "as_of": None},
    }
    assert await alpaca.option_quotes([]) == {}

    # What happens to an option order is told under its stock, where a page is watching for it.
    for order in (RESTING_PUT, COLLAR):
        assert _filed({"event": "fill", "order": order})["order"]["symbol"] == "NVDA"
    assert _filed({"event": "fill", "order": ACCEPTED})["order"]["symbol"] == "NVDA"  # shares: as it was
    assert _filed({}) == {}  # the quiet minute's empty event

    # What no order has laid claim to, counted the way the position itself is: a short stays negative.
    (stock,) = await alpaca.positions()
    assert (stock["shares"], stock["available"]) == (200.0, 100.0)
    call, held_put = alpaca.held_options()
    assert (call["contracts"], call["available"]) == (-1.0, -1.0)
    assert (held_put["contracts"], held_put["available"]) == (2.0, 1.0)  # one of the two is being sold


async def test_when_no_answer_comes_back_the_order_is_looked_up_instead_of_resent():
    alpaca, seen = broker([httpx.Response(503, text="busy")], lookup=httpx.Response(200, json=ACCEPTED))
    assert (await alpaca.submit_order({"client_order_id": "advisor-1"}))["id"] == ORDER_ID  # it did arrive
    assert [method for method, _ in seen].count("POST") == 1

    # Not finding it straight afterwards proves nothing (Alpaca says so): unknown, never "safe to resend".
    for lookup in (None, httpx.Response(500, text="down")):
        alpaca, seen = broker([httpx.ReadTimeout("silence")], lookup=lookup)
        with pytest.raises(SourceError) as unknown:
            await alpaca.submit_order({"client_order_id": "advisor-1"})
        assert unknown.value.status is None and "重新提交" not in str(unknown.value)
        assert [method for method, _ in seen].count("POST") == 1

    # Looking again later is a read; it finds the order, or says there is none to be seen yet.
    alpaca, seen = broker([], lookup=httpx.Response(200, json=ACCEPTED))
    assert (await alpaca.find_order("advisor-1"))["id"] == ORDER_ID
    for qty, expected in ((None, None), ("0", 0.0)):
        response = ACCEPTED | {"status": "expired", "filled_qty": qty}
        alpaca, _ = broker([], lookup=httpx.Response(200, json=response))
        assert (await alpaca.find_order("advisor-1"))["filled"] == expected
    alpaca, seen = broker([])
    assert await alpaca.find_order("advisor-1") is None
    assert {method for method, _ in seen} == {"GET"}

    alpaca, seen = broker([httpx.Response(422, json={"message": "insufficient buying power"})])
    with pytest.raises(SourceError) as refused:
        await alpaca.submit_order({"client_order_id": "advisor-1"})
    assert refused.value.status == 422 and "insufficient buying power" in str(refused.value)
    assert ("GET", "/v2/orders:by_client_order_id") not in seen  # a clear refusal needs no lookup


async def test_only_a_4xx_means_the_broker_said_no():
    # A gateway that gave up waiting (Cloudflare's 524, say) may answer after the order was accepted.
    for status in (500, 502, 503, 504, 520, 522, 524, 408):
        alpaca, seen = broker([httpx.Response(status, text="upstream timed out")])
        with pytest.raises(SourceError) as unknown:
            await alpaca.submit_order({"client_order_id": "advisor-1"})
        assert unknown.value.status is None, status  # nobody knows; never "rejected"
        assert ("GET", "/v2/orders:by_client_order_id") in seen  # and it was looked for, once
        assert [method for method, _ in seen].count("POST") == 1
    for status in (400, 403, 422, 429):
        alpaca, seen = broker([httpx.Response(status, json={"message": "no"})])
        with pytest.raises(SourceError) as refused:
            await alpaca.submit_order({"client_order_id": "advisor-1"})
        assert refused.value.status == status and ("GET", "/v2/orders:by_client_order_id") not in seen


async def test_a_request_that_never_left_is_told_apart_from_one_nobody_answered():
    # No connection could be made: nothing was sent, so there is nothing to look for.
    for failure in (httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.PoolTimeout("busy")):
        alpaca, seen = broker([failure])
        with pytest.raises(SourceError) as never_sent:
            await alpaca.submit_order({"client_order_id": "advisor-1"})
        assert never_sent.value.undelivered and not never_sent.value.refused
        assert "没有发出" in str(never_sent.value) and ("GET", "/v2/orders:by_client_order_id") not in seen

    # It went out and then the line broke, or the answer cannot be read: nobody knows.
    for failure in (
        httpx.ReadTimeout("silence"),
        httpx.RemoteProtocolError("cut off"),
        httpx.Response(200, text="<html>a gateway's page</html>"),
        httpx.Response(200, json={}),
        httpx.Response(200, text=""),
    ):
        alpaca, seen = broker([failure])
        with pytest.raises(SourceError) as unknown:
            await alpaca.submit_order({"client_order_id": "advisor-1"})
        assert not unknown.value.undelivered and not unknown.value.refused and unknown.value.status is None
        assert ("GET", "/v2/orders:by_client_order_id") in seen  # looked for, once
        assert [method for method, _ in seen].count("POST") == 1

    # ...unless it can be found: then it was placed, whatever the answer looked like.
    alpaca, _ = broker([httpx.Response(200, text="")], lookup=httpx.Response(200, json=ACCEPTED))
    assert (await alpaca.submit_order({"client_order_id": "advisor-1"}))["id"] == ORDER_ID

    # A cancellation is classified the same way, so the desk can say which it was.
    for outcome, refused, undelivered in (
        (httpx.Response(422, json={"message": "order is not cancelable"}), True, False),
        (httpx.Response(504, text="gateway timeout"), False, False),
        (httpx.ReadTimeout("silence"), False, False),
        (httpx.ConnectError("refused"), False, True),
    ):

        def handler(request: httpx.Request, outcome=outcome) -> httpx.Response:
            if request.method != "DELETE":
                return httpx.Response(200, json={"id": "acct", "equity": "1"})
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with pytest.raises(SourceError) as failed:
            await Alpaca(http_with(handler), "PK1", "s").cancel_order(ORDER_ID)
        assert (failed.value.refused, failed.value.undelivered) == (refused, undelivered)


async def test_an_order_is_never_sent_on_to_wherever_a_redirect_points():
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.path == "/v2/account":
            return httpx.Response(200, json={"id": "acct", "equity": "1"})
        if request.method == "POST":
            return httpx.Response(307, headers={"Location": "https://elsewhere.example/v2/orders"})
        return httpx.Response(404, json={"message": "order not found"})

    alpaca = Alpaca(http_with(handler), "PK1", "s")
    with pytest.raises(SourceError) as unknown:
        await alpaca.submit_order({"client_order_id": "advisor-1"})
    assert unknown.value.status is None and "elsewhere.example" not in hosts  # keys and order stay put


async def test_working_orders_include_the_live_exits_of_an_entry_that_has_filled():
    def order(order_id: str, side: str, status: str, **extra) -> dict:
        return {"id": order_id, "symbol": "NVDA", "side": side, "status": status, "qty": "10", **extra}

    take, stop = (
        order("tp", "sell", "new", type="limit", limit_price="120"),
        order("sl", "sell", "new", type="stop"),
    )
    resting = order(
        "entry-2", "buy", "new", legs=[order("tp2", "sell", "held"), order("sl2", "sell", "held")]
    )
    listings = {
        # Alpaca may nest the live exits under their finished entry...
        "nested": [order("entry-1", "buy", "filled", legs=[take, order("old", "sell", "canceled")]), resting],
        # ...or report them only in the flat listing. Either way they are orders the reader must see.
        "flat": [take, stop, {key: value for key, value in resting.items() if key != "legs"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "paper-api.alpaca.markets":
            return httpx.Response(401, text="unauthorized")
        if request.url.path == "/v2/clock":
            return httpx.Response(200, json={"is_open": False, "next_open": "2026-11-30T09:30:00-05:00"})
        assert request.url.params["status"] == "open" and request.url.params["symbols"] == "NVDA"
        return httpx.Response(200, json=listings["nested" if "nested" in request.url.params else "flat"])

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    working = await alpaca.open_orders("NVDA")
    assert [(row["id"], row["side"], len(row["legs"])) for row in working] == [
        ("tp", "sell", 0),  # the filled entry is gone; its live exit stands on its own
        ("entry-2", "buy", 2),  # an entry still working keeps its exits attached
        ("sl", "sell", 0),  # seen only in the flat listing, still listed once
    ]
    assert await alpaca.clock() == {"open": False, "next_open": "2026-11-30T09:30:00-05:00"}


async def test_a_holdings_two_exits_go_to_alpaca_as_one_order_and_come_back_as_one():
    """Alpaca's "one cancels the other" as its documentation words it, and as its paper API took and
    answered it on 2026-12-01: the target's limit under ``take_profit`` and none of the order's own;
    listed, the target is the order and the stop, held until it is triggered, its one leg."""
    stop_id = "0b6a2c1e-7d1f-4f0c-9a53-5d0c8e3b1f77"
    request = {
        "symbol": "NVDA",
        "side": "sell",
        "type": "limit",
        "qty": "40",
        "time_in_force": "gtc",
        "order_class": "oco",
        "take_profit": {"limit_price": "175.00"},
        "stop_loss": {"stop_price": "121.00"},
        "client_order_id": "advisor-1",
    }
    exits = {"symbol": "NVDA", "side": "sell", "qty": "40", "filled_qty": "0", "order_class": "oco"}
    exits |= {"position_intent": "sell_to_close", "extended_hours": False}
    target = exits | {"id": ORDER_ID, "client_order_id": "advisor-1", "type": "limit", "status": "accepted"}
    target |= {"limit_price": "175", "stop_price": None, "time_in_force": "gtc"}
    stop = exits | {"id": stop_id, "type": "stop", "status": "held", "limit_price": None, "stop_price": "121"}
    sent: list[dict] = []
    # Listed flat, the paper API showed the target alone while its stop was held; the documentation
    # has each order of a group listed by itself. Either way the pair is handed on once, as one order.
    flat = [target]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "paper-api.alpaca.markets":
            return httpx.Response(401, text="unauthorized")
        if request.url.path == "/v2/account":
            return httpx.Response(200, json={"equity": "100000"})
        if request.method == "POST":
            sent.append(json.loads(request.content))
            return httpx.Response(200, json=target | {"legs": [stop]})
        if "nested" in request.url.params:
            return httpx.Response(200, json=[target | {"legs": [stop]}])
        return httpx.Response(200, json=flat)

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    placed = await alpaca.submit_order(request)
    assert sent == [request]  # already in Alpaca's own words: nothing added, renamed or left out
    assert (placed["order_class"], placed["type"], placed["limit_price"]) == ("oco", "limit", 175.0)
    (working,) = await alpaca.open_orders("NVDA")  # listed once, and as the one order it is
    flat.append(stop)
    assert await alpaca.open_orders("NVDA") == [working]
    assert (working["id"], working["order_class"], working["shares"]) == (ORDER_ID, "oco", 40.0)
    (leg,) = working["legs"]
    assert (leg["id"], leg["type"], leg["stop_price"], leg["status"], leg["order_class"]) == (
        stop_id,
        "stop",
        121.0,
        "held",
        "oco",
    )


async def test_the_accounts_executions_are_read_newest_first_back_to_the_last_one_known():
    def execution(number: int) -> dict:
        return {
            "id": f"20261130150000::{number:04d}",
            "activity_type": "FILL",
            "type": "fill",
            "transaction_time": f"2026-11-30T15:{number % 60:02d}:00Z",
            "symbol": "NVDA",
            "side": "buy",
            "qty": "5",
            "price": "104.5",
            "order_id": f"o{number}",
        }

    book = [execution(number) for number in range(230, 0, -1)]  # as Alpaca lists them: newest first
    book[1] |= {"side": "sell_short", "qty": "3"}
    book[2] |= {"symbol": "AAPL"}
    book[3] |= {"price": None}  # nothing a chart could place
    asked: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "paper-api.alpaca.markets":
            return httpx.Response(401, text="unauthorized")
        assert request.url.path == "/v2/account/activities/FILL" and request.url.params["direction"] == "desc"
        token = request.url.params.get("page_token")
        asked.append(token)
        start = next((at + 1 for at, row in enumerate(book) if row["id"] == token), 0)
        return httpx.Response(200, json=book[start : start + int(request.url.params["page_size"])])

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    everything = await alpaca.fills()
    assert len(everything) == 229 and asked == [None, book[99]["id"], book[199]["id"]]  # page after page
    assert everything[0] == {
        "id": "20261130150000::0230",
        "at": "2026-11-30T15:50:00Z",
        "symbol": "NVDA",
        "side": "buy",
        "shares": 5.0,
        "price": 104.5,
        "order_id": "o230",
    }
    assert (everything[1]["side"], everything[1]["shares"]) == ("sell", 3.0)  # a short sale is a sale
    assert everything[2]["symbol"] == "AAPL"  # the whole account: the caller picks its stock out
    asked.clear()
    newer = await alpaca.fills(known=book[5]["id"])  # only what came after the one already known
    assert [row["id"] for row in newer] == [book[at]["id"] for at in (0, 1, 2, 4)] and asked == [None]
    asked.clear()
    assert len(await alpaca.fills(pages=1)) == 99 and asked == [None]  # no further back than it is told to go


async def test_only_executed_long_contract_events_can_release_expiring_puts():
    row = {
        "activity_type": "OPEXP",
        "symbol": "NVDA261207P00149000",
        "status": "executed",
        "date": "2026-12-07",
        "qty": "-2",
        "id": "expired",
    }
    rows = [
        row,
        row,
        row | {"id": "short", "qty": "2"},
        row | {"id": "not-posted", "status": "pending"},
        row | {"id": "early", "date": "2026-12-06", "activity_type": "OPEXC"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert (
            request.url.path == "/v2/account/activities" and "OPEXP" in request.url.params["activity_types"]
        )
        return httpx.Response(200, json=rows)

    events = await Alpaca(http_with(handler), "AK1", "s").option_events("NVDA", "2026-12-07")
    assert [(e["kind"], e["option"], e["strike"], e["contracts"]) for e in events] == [
        ("expired", "put", 149, 2)
    ]


async def test_settlement_counts_only_complete_equity_fills_for_this_symbol(monkeypatch):
    since = "2026-12-07T20:59:00Z"
    rows = [
        {"id": "a", "symbol": "NVDA", "side": "sell", "qty": "40"},
        {"id": "b", "symbol": "OTHER", "side": "buy", "qty": "200"},
        {"id": "c", "symbol": "NVDA", "side": "buy", "qty": "5"},
    ]
    monkeypatch.setattr("advisor.sources.alpaca.FILL_PAGE", 2)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/account/activities/FILL" and request.url.params["after"] == since
        return httpx.Response(200, json=rows[2:] if request.url.params.get("page_token") == "b" else rows[:2])

    alpaca = Alpaca(http_with(handler), "AK1", "s")
    assert await alpaca.settlement_sales("NVDA", since) == 35
    rows[-1]["qty"] = "unknown"
    assert await alpaca.settlement_sales("NVDA", since) is None
    monkeypatch.setattr("advisor.sources.alpaca.MAX_PAGES", 1)
    assert await alpaca.settlement_sales("NVDA", since) is None


async def test_bad_credentials_surface_as_a_source_error():
    alpaca = Alpaca(http_with(lambda request: httpx.Response(401, text="Authorization Required")), "PK1", "s")
    with pytest.raises(SourceError) as failure:
        await alpaca.check()
    assert failure.value.status == 401 and "密钥被拒绝" in str(failure.value)  # not the provider's HTML


async def test_connection_check_reports_the_feeds_a_free_account_may_read():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["feed"] in ("sip", "opra"):
            return httpx.Response(403, json={"message": "subscription does not permit this feed"})
        return httpx.Response(200, json={"snapshots": {}})

    alpaca = Alpaca(http_with(handler), "PK1", "s")
    await alpaca.check()
    assert alpaca.feeds == {"stocks": "delayed_sip (延迟15分钟)", "options": "indicative"}


SUBMISSIONS = {
    "name": "ACME CORP",
    "sicDescription": "Widgets",
    "sic": "3674",
    "category": "Large accelerated filer",
    "filings": {
        "recent": {
            "accessionNumber": ["0001-26-000003", "0001-26-000002", "0001-26-000001"],
            "acceptanceDateTime": [utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")] * 3,
            "filingDate": [utcnow().strftime("%Y-%m-%d")] * 3,
            "form": ["8-K", "424B5", "4"],
            "items": ["2.02,9.01", "", ""],
            "primaryDocument": ["a.htm", "b.htm", "c.xml"],
        }
    },
}


async def test_sec_reads_filings_by_rule_and_ranks_search_results(store):
    directory = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1, "ticker": "MLP", "title": "MAUI LAND & PINEAPPLE CO INC"},
        "2": {"cik_str": 2, "ticker": "APLE", "title": "Apple Hospitality REIT, Inc."},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=directory if "company_tickers" in request.url.path else SUBMISSIONS)

    sec = Sec(http_with(handler), store, "test-agent")
    assert [row["symbol"] for row in await sec.search("apple")] == ["AAPL", "APLE", "MLP"]
    assert (await sec.lookup("aapl"))["cik"] == "0000320193"

    company = await sec.company("ACME", "0000000001", utcnow() - timedelta(days=1))
    earnings, offering = company["articles"]
    assert earnings["title"] == "SEC 8-K：披露经营业绩" and earnings["importance"] == 80
    assert earnings["status"] == "triaged" and earnings["url"].endswith("/000126000003/a.htm")
    assert offering["event_type"] == "financing" and offering["sentiment"] < 0
    assert company["signals"]["offering_filings_90d"] == 1 and company["signals"]["earnings_days"]
    assert company["profile"]["sic"] == "3674"
    # Three filings are all there are: the 8-Ks handed on reach as far back as anyone asks.
    assert len(company["signals"]["disclosures"]) == 1 and company["signals"]["disclosures_from"] is None


async def test_the_filings_on_file_say_how_far_back_they_reach(store):
    """A company that files by the hundred a quarter: its newest 400 filings are a matter of weeks,
    and of the days before them nobody can say that no 8-K was filed."""

    def submissions(forms: list[str]) -> dict:
        stamps = [utcnow() - timedelta(hours=6 * place) for place in range(len(forms))]  # newest first
        recent = {
            "accessionNumber": [f"0001-26-{place:06d}" for place in range(len(forms))],
            "acceptanceDateTime": [stamp.strftime("%Y-%m-%dT%H:%M:%S.000Z") for stamp in stamps],
            "filingDate": [stamp.strftime("%Y-%m-%d") for stamp in stamps],
            "form": forms,
            "items": ["8.01" if form == "8-K" else "" for form in forms],
            "primaryDocument": ["a.htm"] * len(forms),
        }
        return SUBMISSIONS | {"filings": {"recent": recent}}, recent["acceptanceDateTime"]

    # Five hundred prospectus supplements with an 8-K now and then: the list on file stops at the 400th.
    busy, stamps = submissions(["8-K" if place % 50 == 0 else "424B2" for place in range(500)])
    sec = Sec(http_with(lambda request: httpx.Response(200, json=busy)), store, "test-agent")
    signals = (await sec.company("BANK", "0000000002", utcnow()))["signals"]
    assert len(signals["disclosures"]) == 8 and signals["disclosures_from"] == stamps[399]
    # One that files an 8-K every few hours: the forty handed on are whole from the fortieth.
    chatty, stamps = submissions(["8-K"] * 60)
    sec = Sec(http_with(lambda request: httpx.Response(200, json=chatty)), store, "test-agent")
    signals = (await sec.company("CHAT", "0000000003", utcnow()))["signals"]
    assert len(signals["disclosures"]) == 40 and signals["disclosures_from"] == stamps[39]


async def test_a_quarter_with_no_results_8k_is_dated_by_its_periodic_report(store):
    """Some companies send no 8-K for their results: the 10-Q or 10-K is where they first reach the
    SEC. One with an 8-K the same days is counted once, and a trust's reports are not results."""

    def submissions(rows: list[tuple[str, str, str]], sic: str = "4911") -> dict:
        recent = {
            "accessionNumber": [f"0001-26-{place:06d}" for place in range(len(rows))],
            "acceptanceDateTime": [f"{day}T21:05:00.000Z" for day, _, _ in rows],
            "filingDate": [day for day, _, _ in rows],
            "form": [form for _, form, _ in rows],
            "items": [items for _, _, items in rows],
            "primaryDocument": ["a.htm"] * len(rows),
        }
        return SUBMISSIONS | {"sic": sic, "filings": {"recent": recent}}

    rows = [  # newest first, as EDGAR lists them
        ("2026-11-06", "10-Q", ""),  # no 8-K for the quarter: the report is the results
        ("2026-08-10", "8-K", "2.02,9.01"),  # the release, a business day after the report
        ("2026-08-07", "10-Q", ""),
        ("2026-05-12", "10-Q", ""),
        ("2026-05-12", "8-K", "2.02,9.01"),  # the release and the report on one day
        ("2026-03-17", "10-K", ""),
        ("2026-03-02", "8-K", "8.01"),  # an 8-K, but not one with results
        ("2025-11-14", "10-Q/A", ""),  # an amended report restates: it is not the results
    ]
    filed = {"0000000004": submissions(rows), "0000000005": submissions(rows, sic="6221")}
    # The list on file stops at the 400th filing. Where that is weeks before the oldest report, an
    # 8-K with its results may lie beyond: nobody can say the report was the first word.
    filler = [("2026-10-20", "4", "")] * 398
    filed["0000000006"] = submissions([rows[0], *filler, ("2026-10-01", "4", "")])
    filed["0000000007"] = submissions([rows[0], *filler, ("2026-09-01", "4", "")])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=filed[request.url.path.removesuffix(".json")[-10:]])

    sec = Sec(http_with(handler), store, "test-agent")
    since = utcnow()
    signals = (await sec.company("OKLO", "0000000004", since))["signals"]
    assert signals["earnings_days"] == ["2026-11-06", "2026-08-10", "2026-05-12", "2026-03-17"]
    assert signals["last_earnings_day"] == "2026-11-06"
    assert signals["earnings_at"] == [f"{day}T21:05:00.000Z" for day in signals["earnings_days"]]
    trust = (await sec.company("GLD", "0000000005", since))["signals"]
    assert trust["earnings_days"] == ["2026-08-10", "2026-05-12"]
    assert (await sec.company("BUSY", "0000000006", since))["signals"]["earnings_days"] == []
    assert (await sec.company("BUSY", "0000000007", since))["signals"]["earnings_days"] == ["2026-11-06"]


def test_a_filing_is_written_in_the_language_in_force_when_it_is_collected(store, monkeypatch):
    english = {
        **wording.table("en"),
        "SEC 8-K：{label}": "SEC 8-K: {label}",
        "{form}：{label}": "{form}: {label}",
    }
    english |= {"披露经营业绩": "results of operations", "Reg FD 信息披露": "Reg FD disclosure"}
    english |= {
        "{company} 于 {day} 向美国证监会提交 {form}（{label}）。这是具有法律效力的一手披露。": (
            "{company} filed a Form {form} ({label}) with the SEC on {day}. This is a first-hand disclosure "
            "with legal force."
        )
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    sec = Sec(http_with(lambda request: httpx.Response(404)), store, "test-agent")

    def filed(form: str, items: str = "") -> dict[str, Any] | None:
        row = {"form": form, "items": items, "accessionNumber": "1", "filingDate": "2026-12-01"}
        return sec._article("ACME", "1", "ACME CORP", row | {"primaryDocument": "a.htm"}, utcnow())

    chinese = filed("8-K", "2.02,7.01,9.01")
    assert chinese["title"] == "SEC 8-K：披露经营业绩、Reg FD 信息披露"
    assert chinese["summary"] == (
        "ACME CORP 于 2026-12-01 向美国证监会提交 8-K（披露经营业绩、Reg FD 信息披露）。"
        "这是具有法律效力的一手披露。"
    )
    wording.use("en")
    written = filed("8-K", "2.02,7.01,9.01")
    assert written["title"] == "SEC 8-K: results of operations, Reg FD disclosure"
    assert written["summary"].startswith(
        "ACME CORP filed a Form 8-K (results of operations, Reg FD disclosure)"
    )
    assert written["summary_zh"] == "8-K: results of operations, Reg FD disclosure"

    # A story is matched by what a filing's title says in every language. In Chinese that is every word
    # the title gives the matching, so it is matched exactly as it always was.
    assert untranslated(chinese["title"]) == untranslated(written["title"]) == "SEC 8-K reg fd"
    wording.use("zh")
    titles = [filed("8-K", code)["title"] for code in ITEMS_8K if code != "9.01"]
    titles += [filed(form)["title"] for form in FORMS]
    assert all(title_tokens(untranslated(title)) == title_tokens(title) for title in titles)


FEED = """<?xml version="1.0"?><rss><channel>
<item><title>Nvidia raises guidance - Reuters</title><link>https://news.example/a</link><guid>a1</guid>
<pubDate>{now}</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Old story - CNBC</title><link>https://news.example/b</link><guid>b1</guid>
<pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate><source url="https://cnbc.com">CNBC</source></item>
</channel></rss>"""


async def test_google_news_feed_is_parsed_and_filtered_by_time():
    now = utcnow().strftime("%a, %d %b %Y %H:%M:%S GMT")
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["q"])
        return httpx.Response(200, text=FEED.format(now=now))

    articles = await Rss(http_with(handler)).google_news(
        "NVDA", "NVIDIA CORP", utcnow() - timedelta(days=2), 2
    )
    assert requested == ['("NVIDIA" OR NVDA) stock when:2d']
    assert [(a["title"], a["publisher"]) for a in articles] == [("Nvidia raises guidance", "Reuters")]
    assert articles[0]["uid"].startswith("gnews:") and articles[0]["symbols"] == ["NVDA"]
    assert short_company_name("Alphabet Inc. Class A") == "Alphabet"


async def test_google_news_retries_twice_before_backoff_and_resets_after_recovery(monkeypatch):
    now = 100.0
    monkeypatch.setattr(rss_module, "monotonic", lambda: now)
    replies = iter([429] * 6 + [200] + [429] * 3 + [200])
    attempts = []

    async def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(rss_module, "sleep", advance)

    def google(request):
        attempts.append(now)
        return httpx.Response(next(replies), text="<rss><channel /></rss>")

    http = http_with(google)
    rss = Rss(http)
    since = utcnow() - timedelta(days=2)
    try:
        for tick, count in [(100, 3), (199, 3), (200, 6), (359, 6)]:
            now = tick
            with pytest.raises(SourceError) as failure:
                await rss.google_news("NVDA", "NVIDIA", since, 2)
            assert failure.value.status == 429 and len(attempts) == count
        now = 360
        assert await rss.google_news("NVDA", "NVIDIA", since, 2) == []
        now = 362
        with pytest.raises(SourceError, match="HTTP 429"):
            await rss.google_news("NVDA", "NVIDIA", since, 2)
        now = 461
        with pytest.raises(SourceError, match="HTTP 429"):
            await rss.google_news("NVDA", "NVIDIA", since, 2)
        now = 462
        assert await rss.google_news("NVDA", "NVIDIA", since, 2) == []
        assert attempts == [100, 110, 140, 200, 210, 240, 360, 362, 372, 402, 462]
    finally:
        await http.close()


async def test_transient_failures_are_retried_then_reported(monkeypatch):
    monkeypatch.setattr("advisor.sources.asyncio.sleep", lambda seconds: _instant())
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return (
            httpx.Response(503) if len(attempts) < 3 else httpx.Response(200, text=json.dumps({"ok": True}))
        )

    assert await http_with(handler).get_json("https://x.test/", source="x") == {"ok": True}
    assert len(attempts) == 3


async def _instant() -> None:
    return None


STORY = """<!doctype html><html><head><title>Gigabyte statement</title><style>p { color: red }</style>
<script>track("reader")</script></head><body>
<nav><a href="/home">Home</a> <a href="/markets">Markets</a></nav>
<article><h1>Gigabyte traces servers</h1>
<p>Gigabyte said the equipment <b>should not</b> have ended up in Shanghai,
   according to <a href="/filing/123">its filing</a>.</p>
<table><tr><th>Item</th><th>Units</th></tr><tr><td>GB300</td><td>1</td></tr></table></article>
<footer>Terms of use</footer></body></html>"""


def test_a_page_is_reduced_to_the_words_a_person_would_read():
    text = words(STORY, "https://news.example.com/story")
    assert text.startswith("Gigabyte statement\n\nGigabyte traces servers")
    assert "Gigabyte said the equipment should not have ended up in Shanghai" in text
    assert "its filing (https://news.example.com/filing/123)" in text  # a link keeps where it leads
    assert "Item | Units |" in text and "GB300 | 1 |" in text
    assert not any(noise in text for noise in ("track(", "color: red", "Markets", "Terms of use"))
    # A page that is nothing but navigation is still read, rather than reported as empty.
    assert "Markets" in words("<nav><a href='/markets'>Markets</a></nav>", "https://news.example.com/")


async def test_issuers_sharing_a_public_address_never_share_tls_or_cookies(monkeypatch):
    # Exercise actual HTTP pooling. A MockTransport would see the right Host header even
    # when no new handshake took place for the second issuer.
    names, headers = [], []
    page = (
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: text/plain\r\n"
        b"Set-Cookie: example=one; Path=/\r\n\r\nnews"
    )

    class Issuer(httpcore.AsyncMockStream):
        async def start_tls(self, ssl_context, server_hostname=None, **kwargs):
            names.append(server_hostname)
            return self

        async def write(self, buffer, **kwargs):
            if buffer:
                headers.append(buffer.lower())

    async def connect(self, host, port, **kwargs):
        assert host == "93.184.216.34" and port == 443
        return Issuer([page, page])

    async def lookup(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    reader = PageReader(None, "http://advisor.test/pages", lambda: "test", lookup=lookup)
    try:
        for host in ("first.example.com", "second.example.com"):
            assert (await reader.fetch(f"https://{host}/news")).text == "news"
    finally:
        await reader.close()
    assert names == ["first.example.com", "second.example.com"]
    assert b"cookie:" not in b"".join(headers)


async def test_the_page_reader_fetches_only_from_the_public_web():
    seen: list[dict[str, str]] = []
    homes = {
        "news.example.com": ["2001:4860:4860::8888", "93.184.216.34"],
        "www.sec.gov": ["23.1.2.3"],
        "intranet.example.com": ["10.0.0.5"],
        "rebound.example.com": ["93.184.216.34", "127.0.0.1"],
        "disguised.example.com": ["::ffff:192.168.1.9"],
    }

    async def lookup(host: str) -> list[str]:
        if host not in homes:
            raise OSError("no such host")
        return homes[host]

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "url": str(request.url),
                "host": request.headers["host"],
                "agent": request.headers["user-agent"],
                "sni": request.extensions.get("sni_hostname", ""),
            }
        )
        page = {"content-type": "text/html; charset=utf-8"}
        match request.url.path:
            case "/moved":
                return httpx.Response(302, headers={"location": "/story"})
            case "/inward":
                return httpx.Response(302, headers={"location": "http://intranet.example.com/payroll"})
            case "/round":
                return httpx.Response(302, headers={"location": "/round"})
            case "/paper.pdf":
                return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7")
            case "/members":
                return httpx.Response(403, text="no robots")
            case "/long":
                return httpx.Response(200, headers=page, text="<p>" + "字" * (PAGE_CHARS + 50) + "</p>")
            case "/big5":
                body = "<meta charset=big5><p>經查證該序列號產品為樣本機器</p>".encode("big5")
                return httpx.Response(200, headers={"content-type": "text/html"}, content=body)
            case "/blank":
                return httpx.Response(200, headers=page, text="<script>render()</script>")
            case _:
                return httpx.Response(200, headers=page, text=STORY)

    reader = PageReader(
        None, "http://127.0.0.1:8600/mcp/pages", lambda: "MyDesk/1.0 me@example.com",
        transport=httpx.MockTransport(site), lookup=lookup,
    )  # fmt: skip

    async def refused(url: str) -> str:
        with pytest.raises(Unreadable) as failure:
            await reader.fetch(url)
        return str(failure.value)

    page = await reader.fetch("https://news.example.com/moved")
    assert (
        page.url == "https://news.example.com/story" and "should not have ended up in Shanghai" in page.text
    )
    assert not page.cut
    # The address the name was checked against is the one connected to, under the site's own name.
    assert [call["url"] for call in seen] == ["https://93.184.216.34/moved", "https://93.184.216.34/story"]
    assert {(call["host"], call["sni"], call["agent"]) for call in seen} == {
        ("news.example.com", "news.example.com", USER_AGENT)
    }
    await reader.fetch("https://news.example.com/moved")
    assert len(seen) == 2  # asked about twice, fetched once

    await reader.fetch("https://www.sec.gov/Archives/edgar/data/1045810/q3.htm")
    assert seen[-1]["agent"] == "MyDesk/1.0 me@example.com"  # SEC is told who is asking, and only SEC
    await reader.fetch("https://news.example.com/big5")
    assert "經查證該序列號產品為樣本機器" in (await reader.fetch("https://news.example.com/big5")).text
    long = await reader.fetch("https://news.example.com/long")
    assert long.cut and len(long.text) == PAGE_CHARS

    sent = len(seen)
    for inward in (
        "http://127.0.0.1/admin",
        "http://localhost/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://intranet.example.com/payroll",
        "https://rebound.example.com/",  # one of its addresses is this machine
        "https://disguised.example.com/",  # a private address dressed as IPv6
        "https://news.example.com:8443/",
        "https://reader:secret@news.example.com/",
        "ftp://news.example.com/file",
        "file:///etc/passwd",
        "https://nowhere.example.com/",
        "not a url",
    ):
        await refused(inward)
    assert len(seen) == sent  # none of them was sent anything
    # Every redirect is checked again.
    assert "not on the public internet" in await refused("https://news.example.com/inward")
    assert seen[-1]["url"] == "https://93.184.216.34/inward"  # and the page it pointed inward to never asked
    assert "too many redirects" in await refused("https://news.example.com/round")
    assert "application/pdf" in await refused("https://news.example.com/paper.pdf")
    assert "refused automated access" in await refused("https://news.example.com/members")
    assert "no readable text" in await refused("https://news.example.com/blank")
    await reader.close()


class Wire:
    """One connection to a stand-in for Alpaca's trade stream: it greets, answers, and records.

    Its symbol limit, where it has one, counts each symbol once whatever it is asked for, unless
    ``count_channels``; ``no_bars`` is a subscription that does not send bars (Alpaca's 409)."""

    def __init__(
        self,
        refuse: dict[str, Any] | None = None,
        symbol_limit: int | None = None,
        no_bars: bool = False,
        count_channels: bool = False,  # the limit counts a symbol once for each channel it is asked for on
        slow_bars: bool = False,  # what it answers a request for bars waits for ``answer_bars``
    ) -> None:
        self.refuse, self.symbol_limit, self.no_bars = refuse, symbol_limit, no_bars
        self.count_channels, self.slow_bars, self._held = count_channels, slow_bars, []
        self.sent: list[dict[str, Any]] = []
        self.subscribed: set[str] = set()
        self.bars: set[str] = set()
        self._frames: asyncio.Queue[str | None] = asyncio.Queue()
        self.say({"T": "success", "msg": "connected"})

    def say(self, *messages: dict[str, Any]) -> None:
        self._frames.put_nowait(json.dumps(list(messages)))

    def trade(
        self, symbol: str, price: float, *conditions: str, size: int = 100, at: str = "2026-11-30T15:30:00.5Z"
    ) -> None:
        self.say({"T": "t", "S": symbol, "p": price, "s": size, "c": ["@", *conditions], "z": "C", "t": at})

    def bar(
        self, symbol: str, minute: str, o: float, h: float, low: float, c: float, v: int, kind: str = "b"
    ) -> None:
        self.say({"T": kind, "S": symbol, "o": o, "h": h, "l": low, "c": c, "v": v, "t": minute})

    def hang_up(self) -> None:
        self._frames.put_nowait(None)

    def answer_bars(self) -> None:
        while self._held:
            self.say(self._held.pop(0))

    async def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        if message["action"] == "auth":
            self.say(self.refuse or {"T": "success", "msg": "authenticated"})
            return
        adding = message["action"] == "subscribe"
        trades, bars = set(message.get("trades") or ()), set(message.get("bars") or ())
        if adding and bars and self.no_bars:
            refusal = {"T": "error", "code": 409, "msg": "insufficient subscription"}
            if self.slow_bars:
                self._held.append(refusal)
            else:
                self.say(refusal)
            return
        taken = (
            len(self.subscribed | trades) + len(self.bars | bars)
            if self.count_channels
            else len(self.subscribed | self.bars | trades | bars)
        )
        if adding and self.symbol_limit is not None and taken > self.symbol_limit:
            self.say({"T": "error", "code": 405, "msg": "symbol limit exceeded"})
            return
        if adding:
            self.subscribed, self.bars = self.subscribed | trades, self.bars | bars
        else:
            self.subscribed, self.bars = self.subscribed - trades, self.bars - bars
        self.say(
            {
                "T": "subscription",
                "trades": sorted(self.subscribed),
                "quotes": [],
                "bars": sorted(self.bars),
                "updatedBars": sorted(self.bars),
                "dailyBars": sorted(self.bars),
            }
        )

    async def recv(self) -> str:
        frame = await self._frames.get()
        if frame is None:
            raise OSError("connection reset")
        return frame

    def __aiter__(self) -> Wire:
        return self

    async def __anext__(self) -> str:
        frame = await self._frames.get()
        if frame is None:
            raise StopAsyncIteration
        return frame


class Exchange:
    """Hands out the scripted connections in order, and remembers where each one was asked for."""

    def __init__(self, *wires: Wire) -> None:
        self.wires, self.dialled, self.waits = list(wires), [], []

    @contextlib.asynccontextmanager
    async def __call__(self, url: str, **options: Any):
        self.dialled.append(url)
        yield self.wires[len(self.dialled) - 1]

    async def wait(self, seconds: float) -> None:  # stands in for the pause between attempts
        self.waits.append(seconds)
        await asyncio.sleep(0)


async def batch_with(batches: Any, symbol: str) -> dict[str, tuple[float, str]]:
    async for batch in batches:
        if symbol in batch:
            return batch
    raise AssertionError("the stream ended")


async def test_the_trade_stream_hands_on_the_latest_price_of_each_symbol():
    wire, following = Wire(), ["NVDA", "SPY"]
    exchange = Exchange(wire)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    batches = stream.batches("sip", lambda: following)
    assert await anext(batches) == {} and stream.status["state"] == "live"  # a quiet second still reports in
    assert exchange.dialled == ["wss://stream.data.alpaca.markets/v2/sip"]
    assert wire.sent == [
        {"action": "auth", "key": "PK123", "secret": "secret"},
        {"action": "subscribe", "trades": ["NVDA", "SPY"]},
    ]

    wire.trade("NVDA", 152.60)
    wire.trade("NVDA", 152.59, "I")  # an odd lot is a trade at its moment's price: after hours, most are
    wire.trade("NVDA", 152.61, "I")  # the latest of a symbol is the one handed on
    wire.trade("NVDA", 149.00, "Z")  # a print reported out of sequence does not set the price
    wire.trade("SPY", 600.10, "T")  # an extended-hours trade does: before the bell it is the price
    assert await batch_with(batches, "SPY") == {
        "NVDA": (152.61, "2026-11-30T15:30:00.5Z"),
        "SPY": (600.10, "2026-11-30T15:30:00.5Z"),
    }
    assert await anext(batches) == {}  # handed on once, not again
    assert (stream.status["feed"], stream.status["symbols"]) == ("sip", 2)
    # Once the server has confirmed the trades, the broker's bars of the same stocks are asked for too.
    assert wire.sent[2] == {
        "action": "subscribe",
        "bars": ["NVDA", "SPY"],
        "updatedBars": ["NVDA", "SPY"],
        "dailyBars": ["NVDA", "SPY"],
    }

    following[:] = ["NVDA", "AMD"]  # the watchlist changed: only the difference is asked for
    for _ in range(4):
        await anext(batches)
    assert wire.sent[3:] == [
        {"action": "unsubscribe", "trades": ["SPY"]},
        {"action": "subscribe", "trades": ["AMD"]},
        {"action": "unsubscribe", "bars": ["SPY"], "updatedBars": ["SPY"], "dailyBars": ["SPY"]},
        {"action": "subscribe", "bars": ["AMD"], "updatedBars": ["AMD"], "dailyBars": ["AMD"]},
    ]
    assert wire.subscribed == wire.bars == {"NVDA", "AMD"}
    await batches.aclose()


async def test_each_batch_carries_the_minutes_built_from_the_trades_and_the_brokers_bars():
    wire = Wire()
    exchange = Exchange(wire)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    batches = stream.batches("sip", lambda: ["NVDA"])
    confirmed = await anext(batches)
    # Said once, with the batch in which the server confirmed the trades: from then on every trade is heard.
    assert confirmed.since["NVDA"] > 0
    minute = 1796052600  # 2026-11-30 15:30 UTC, when the stand-in trades
    wire.trade("NVDA", 152.60, size=200)
    wire.trade("NVDA", 153.10, "I", size=7)  # an odd lot: the volume, and none of the prices
    wire.trade("NVDA", 149.00, "Z", size=50)  # out of sequence: in a minute's volume only
    wire.trade("NVDA", 152.80, "F", size=100)  # an intermarket sweep: a trade like any other
    batch = await batch_with(batches, "NVDA")
    assert batch["NVDA"] == (152.80, "2026-11-30T15:30:00.5Z")  # the price, by its own rules, as before
    assert batch.built == {"NVDA": {minute: [152.60, 152.80, 152.60, 152.80, 357.0]}}
    assert not batch.since and not batch.final

    # A minute is handed on whole each time it changes: a batch that went missing costs nothing.
    wire.trade("NVDA", 152.40, size=10, at="2026-11-30T15:30:40Z")
    batch = await batch_with(batches, "NVDA")
    assert batch.built["NVDA"][minute] == [152.60, 152.80, 152.40, 152.40, 367.0]

    # The broker's minute when it is over, again when a late trade changed it, and the day so far.
    wire.bar("NVDA", "2026-11-30T15:30:00Z", 152.6, 152.8, 152.4, 152.4, 367)
    wire.bar("NVDA", "2026-11-30T15:30:00Z", 152.6, 152.8, 152.4, 152.5, 467, kind="u")
    wire.bar("NVDA", "2026-11-30T05:00:00Z", 150.0, 153.0, 149.5, 152.5, 1_000_000, kind="d")
    while not (batch := await anext(batches)).final:
        pass
    assert batch.final == {"NVDA": {minute: [152.6, 152.8, 152.4, 152.5, 467.0]}}
    assert batch.daily["NVDA"][:6] == ["2026-11-30", 150.0, 153.0, 149.5, 152.5, 1_000_000.0]
    await batches.aclose()


async def test_a_minute_being_built_carries_on_over_a_new_connection():
    first, second = Wire(), Wire()
    exchange = Exchange(first, second)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    batches = stream.batches("sip", lambda: ["NVDA"])
    await anext(batches)
    first.trade("NVDA", 152.60, size=100)
    await batch_with(batches, "NVDA")
    first.hang_up()
    since = []
    while len(exchange.dialled) < 2 or not since:
        since += [batch.since["NVDA"] for batch in [await anext(batches)] if "NVDA" in batch.since]
    second.trade("NVDA", 151.90, size=40)
    batch = await batch_with(batches, "NVDA")
    # The open heard before the drop stays the open; only what traded between the two is missing.
    assert batch.built["NVDA"][1796052600] == [152.60, 152.60, 151.90, 151.90, 140.0]
    # A chart that settles against a separate product only uses the observed part since reconnect.
    assert batch.resumed["NVDA", 1796052600] == [151.90, 151.90, 151.90, 151.90, 40.0]
    assert stream.status["last"] > 0
    assert since[-1] > 0  # and the stock is heard whole again only from the new connection on
    await batches.aclose()


async def test_a_refusal_answers_the_request_it_was_given_for_and_no_other():
    wire = Wire(no_bars=True, slow_bars=True)
    exchange = Exchange(wire)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    following = ["NVDA"]
    batches = stream.batches("sip", lambda: following)
    while not any("bars" in message for message in wire.sent):
        await anext(batches)
    following.append("AMD")  # the watchlist changes while the bars are still being answered
    for _ in range(3):
        await anext(batches)
    assert not any(message.get("trades") == ["AMD"] for message in wire.sent)  # it waits its turn
    wire.answer_bars()  # the plan has no bars: that is the bars' answer, not the prices'
    while "AMD" not in wire.subscribed:
        await anext(batches)
    assert stream.status["state"] == "live" and exchange.waits == [] and not wire.bars
    await batches.aclose()


def test_a_late_print_dropped_for_a_newer_minute_is_not_handed_on():
    heard = _Heard()
    heard.trade({"S": "NVDA", "p": 10.0, "s": 100, "c": ["@"], "t": "2026-11-30T15:30:10Z"})
    heard.trade({"S": "NVDA", "p": 10.1, "s": 100, "c": ["@"], "t": "2026-11-30T15:27:00Z"})  # a late print
    heard.trade({"S": "NVDA", "p": 10.2, "s": 100, "c": ["@"], "t": "2026-11-30T15:33:00Z"})  # and a jump
    assert sorted(heard.take().built["NVDA"]) == [1796052600, 1796052780]  # 15:27 was let go meanwhile


async def test_a_subscription_without_bars_keeps_its_prices():
    for wire in (Wire(no_bars=True), Wire(symbol_limit=2, count_channels=True)):
        exchange = Exchange(wire)
        stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
        batches = stream.batches("iex", lambda: ["NVDA", "SPY"])
        for _ in range(4):
            await anext(batches)
        # Refused bars (not in the plan, or no room for them) are given up; the prices stay as they were.
        assert wire.subscribed == {"NVDA", "SPY"} and not wire.bars
        assert stream.status["state"] == "live" and stream.status["detail"] == ""
        asked_for_bars = [message for message in wire.sent if "bars" in message]
        assert [message["action"] for message in asked_for_bars] in (
            ["subscribe"],
            ["subscribe", "unsubscribe"],
        )
        wire.trade("NVDA", 152.60)
        assert (await batch_with(batches, "NVDA"))["NVDA"][0] == 152.60
        for _ in range(3):
            await anext(batches)
        assert [message for message in wire.sent if "bars" in message] == asked_for_bars  # not asked again
        await batches.aclose()


async def test_the_trade_stream_never_fights_for_the_connection_and_comes_back_after_a_drop():
    taken = Wire(refuse={"T": "error", "code": 406, "msg": "connection limit exceeded"})
    working, again = Wire(), Wire()
    exchange = Exchange(taken, working, again)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    batches = stream.batches("iex", lambda: ["NVDA"])
    assert await anext(batches) == {}
    # Somebody else held the account's one connection: we waited, said why, and asked once more.
    assert exchange.waits == [BUSY_SECONDS] and len(exchange.dialled) == 2
    assert stream.status["state"] == "live" and stream.status["detail"] == ""
    working.trade("NVDA", 152.60)
    assert (await batch_with(batches, "NVDA"))["NVDA"][0] == 152.60

    working.hang_up()  # the connection drops: the stream is re-made and subscribed afresh
    while len(exchange.dialled) < 3:
        await anext(batches)
    assert exchange.waits[1] < BUSY_SECONDS and again.sent[-1] == {"action": "subscribe", "trades": ["NVDA"]}
    again.trade("NVDA", 152.70)
    assert (await batch_with(batches, "NVDA"))["NVDA"][0] == 152.70
    await batches.aclose()

    rejected = Exchange(Wire(refuse={"T": "error", "code": 402, "msg": "auth failed"}), Wire())
    stream = TradeStream("PK123", "wrong", opener=rejected, pace=0.01, pause=rejected.wait)
    batches = stream.batches("sip", lambda: ["NVDA"])
    await anext(batches)
    assert rejected.waits == [REFUSED_SECONDS]  # keys that are refused are not hammered
    await batches.aclose()

    nobody = Exchange()
    stream = TradeStream("PK123", "secret", opener=nobody, pace=0.01, pause=nobody.wait)
    idle = asyncio.ensure_future(anext(stream.batches("sip", lambda: [])))
    await asyncio.sleep(0.05)
    assert nobody.dialled == [] and stream.status["state"] == "off"  # nothing to follow: nothing is opened
    idle.cancel()


async def test_the_trade_stream_keeps_to_the_number_of_symbols_the_subscription_allows():
    wire = Wire(symbol_limit=FREE_SYMBOLS)
    exchange = Exchange(wire)
    stream = TradeStream("PK123", "secret", opener=exchange, pace=0.01, pause=exchange.wait)
    symbols = [f"S{number:02d}" for number in range(40)]  # in order of importance
    batches = stream.batches("iex", lambda: symbols)
    for _ in range(4):
        await anext(batches)
    assert wire.subscribed == set(symbols[:FREE_SYMBOLS])  # the first thirty, not none at all
    assert stream.status["state"] == "live" and "只允许推送 30 只" in stream.status["detail"]
    # The keys, the request that was too big, the one that fitted, and the bars of those: no repeats.
    assert len(wire.sent) == 4 and wire.sent[3]["bars"] == sorted(symbols[:FREE_SYMBOLS])
    await batches.aclose()


class AccountWire:
    """One connection to a stand-in for Alpaca's account stream; it speaks in bytes, as the paper one does."""

    def __init__(self, authorised: bool = True) -> None:
        self.authorised, self.sent = authorised, []
        self._frames: asyncio.Queue[bytes | None] = asyncio.Queue()

    def _say(self, stream: str, data: dict[str, Any]) -> None:
        self._frames.put_nowait(json.dumps({"stream": stream, "data": data}).encode())

    def happen(self, event: str, **order: Any) -> None:
        self._say("trade_updates", {"event": event, "order": order})

    def hang_up(self) -> None:
        self._frames.put_nowait(None)

    async def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        if message["action"] == "auth":
            self._say("authorization", {"status": "authorized" if self.authorised else "unauthorized"})
        else:
            self._say("listening", {"streams": message["data"]["streams"]})

    async def recv(self) -> bytes:
        frame = await self._frames.get()
        if frame is None:
            raise OSError("connection reset")
        return frame


async def test_the_account_stream_reports_each_thing_that_happens_to_an_order(monkeypatch):
    monkeypatch.setattr(stream_module, "QUIET_SECONDS", 0.02)
    first, second = AccountWire(), AccountWire()
    exchange = Exchange(first, second)
    stream = OrderStream("PK123", "secret", opener=exchange, pause=exchange.wait)
    events = stream.events(paper=True)
    assert await anext(events) == {}  # nothing happening still reports in, and asks nothing of anyone
    assert exchange.dialled == ["wss://paper-api.alpaca.markets/stream"] and stream.status["state"] == "live"
    assert first.sent == [
        {"action": "auth", "key": "PK123", "secret": "secret"},
        {"action": "listen", "data": {"streams": ["trade_updates"]}},
    ]
    first.happen("fill", symbol="NVDA", id="o1")
    assert await anext(events) == {"event": "fill", "order": {"symbol": "NVDA", "id": "o1"}}

    first.hang_up()  # dropped: made again, and listening again
    while len(exchange.dialled) < 2:
        await anext(events)
    second.happen("canceled", symbol="NVDA", id="o2")
    happened = [event async for event in limited(events, 5) if event]
    assert [event["event"] for event in happened] == ["canceled"] and second.sent[-1]["action"] == "listen"
    await events.aclose()

    real = Exchange(AccountWire(authorised=False), AccountWire())
    stream = OrderStream("AK123", "wrong", opener=real, pause=real.wait)
    events = stream.events(paper=False)
    await anext(events)
    assert real.dialled[0] == "wss://api.alpaca.markets/stream" and real.waits == [REFUSED_SECONDS]
    await events.aclose()


async def limited(events: Any, count: int) -> Any:
    """The next few things a stream yields."""
    for _ in range(count):
        yield await anext(events)


class NewsWire(Wire):
    """Market news frames over one scripted WebSocket with manually timed subscription ACKs."""

    def __init__(self, refuse: dict[str, Any] | None = None) -> None:
        super().__init__(refuse=refuse)
        self.subscriptions: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.closed = asyncio.Event()

    async def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        if message["action"] == "auth":
            self.say(self.refuse or {"T": "success", "msg": "authenticated"})
        else:
            self.subscriptions.put_nowait(message)


class NewsExchange(Exchange):
    @contextlib.asynccontextmanager
    async def __call__(self, url: str, **options: Any):
        async with super().__call__(url, **options) as wire:
            try:
                yield wire
            finally:
                wire.closed.set()


def alpaca_article(article_id: int, *symbols: str) -> dict[str, Any]:
    return {
        "T": "n",
        "id": article_id,
        "headline": " Nvidia raises guidance ",
        "created_at": "2026-11-30T10:30:00.5-05:00",
        "updated_at": "2026-11-30T16:30:00Z",
        "source": "benzinga",
        "summary": "<p>Revenue outlook</p>",
        "content": "<p>Reported <b>on Monday</b>.</p>",
        "url": "https://example.com/news",
        "symbols": list(symbols),
    }


async def test_alpaca_news_stream_waits_for_ack_and_matches_historical_articles():
    first = alpaca_article(121, "NVDA", "SPY", "AMD")
    second = alpaca_article(122, "SPY")

    def rest(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta1/news" and request.url.params["symbols"] == "NVDA,SPY"
        rows = [{key: value for key, value in row.items() if key != "T"} for row in (first, second)]
        return httpx.Response(200, json={"news": rows})

    wire = NewsWire()
    exchange = NewsExchange(wire)
    alpaca = Alpaca(http_with(rest), "PK123", "secret")
    alpaca._news = stream_module.NewsStream("PK123", "secret", opener=exchange, pace=0.01)
    following = ["*", "NVDA", "SPY", "NVDA"]
    confirmations: list[list[str]] = []
    events = alpaca.news_events(lambda: following, on_subscribed=confirmations.append)
    request = asyncio.create_task(anext(events))
    try:
        async with asyncio.timeout(2):
            assert await wire.subscriptions.get() == {"action": "subscribe", "news": ["NVDA", "SPY"]}
            assert alpaca.news_streaming["state"] == "connecting"
            assert alpaca.news_streaming["subscribed"] == []
            assert confirmations == []
            wire.say(first)  # pre-ACK article is not delivered
            wire.say()  # a quiet/control-only application frame contributes no article
            wire.say({"T": "subscription", "news": ["SPY", "NVDA"]})
            wire.say(alpaca_article(999, "MSFT"), {**first, "id": None}, first, second)
            batch = await request
            assert batch == await alpaca.news(["NVDA", "SPY"], datetime(2026, 11, 30, tzinfo=UTC))
            assert [article["uid"] for article in batch] == ["alpaca:121", "alpaca:122"]
            assert batch[0]["symbols"] == ["NVDA", "SPY"]
            assert batch[0]["title"] == "Nvidia raises guidance"
            assert batch[0]["summary"] == "Revenue outlook"
            assert batch[0]["published_at"] == "2026-11-30T15:30:00Z"
            assert alpaca.news_streaming["state"] == "live"
            assert alpaca.news_streaming["subscribed"] == ["NVDA", "SPY"]
            assert confirmations == [["NVDA", "SPY"]]
            assert exchange.dialled == ["wss://stream.data.alpaca.markets/v1beta1/news"]
    finally:
        await events.aclose()
    assert wire.closed.is_set()
    assert alpaca.news_streaming["state"] == "off" and alpaca.news_streaming["subscribed"] == []


async def test_alpaca_news_stream_reconciles_each_watchlist_change_using_actual_acks(monkeypatch):
    monkeypatch.setattr(stream_module, "IDLE_SECONDS", 0.01)
    wire = NewsWire()
    exchange = NewsExchange(wire)
    alpaca = Alpaca(http_with(lambda _: httpx.Response(500)), "PK123", "secret")
    alpaca._news = stream_module.NewsStream("PK123", "secret", opener=exchange, pace=0.01)
    following = ["*"]
    confirmations: list[list[str]] = []
    events = alpaca.news_events(lambda: following, on_subscribed=confirmations.append)
    request = asyncio.create_task(anext(events))
    try:
        async with asyncio.timeout(2):
            await asyncio.sleep(0.03)
            assert exchange.dialled == [] and alpaca.news_streaming["state"] == "off"
            following[:] = ["NVDA"]
            assert await wire.subscriptions.get() == {"action": "subscribe", "news": ["NVDA"]}
            wire.say({"T": "subscription", "news": ["NVDA"]}, alpaca_article(201, "NVDA"))
            assert (await request)[0]["uid"] == "alpaca:201"

            following[:] = ["AMD"]
            request = asyncio.create_task(anext(events))
            assert await wire.subscriptions.get() == {"action": "unsubscribe", "news": ["NVDA"]}
            wire.say(alpaca_article(202, "NVDA", "AMD"), alpaca_article(203, "AMD"))
            await asyncio.sleep(0.03)
            assert not request.done() and wire.subscriptions.empty()
            assert alpaca.news_streaming["subscribed"] == ["NVDA"]
            wire.say({"T": "subscription", "news": []})
            assert await wire.subscriptions.get() == {"action": "subscribe", "news": ["AMD"]}
            assert alpaca.news_streaming["subscribed"] == []
            wire.say({"T": "subscription", "news": ["AMD"]}, alpaca_article(204, "AMD"))
            assert (await request)[0]["uid"] == "alpaca:204"

            following.clear()
            request = asyncio.create_task(anext(events))
            assert await wire.subscriptions.get() == {"action": "unsubscribe", "news": ["AMD"]}
            wire.say({"T": "subscription", "news": []}, alpaca_article(205, "AMD"))
            await asyncio.sleep(0.03)
            assert not request.done()
            assert alpaca.news_streaming["state"] == "off" and alpaca.news_streaming["subscribed"] == []
            assert len(exchange.dialled) == 1
            assert confirmations == [["NVDA"]]
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert wire.closed.is_set()
    finally:
        if not request.done():
            request.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await request
        await events.aclose()


async def test_alpaca_news_stream_reports_refusal_and_reconnects_without_logging_provider_text(caplog):
    sensitive = "secret echoed by provider"
    refused = NewsWire(refuse={"T": "error", "code": 402, "msg": sensitive})
    busy = NewsWire(refuse={"T": "error", "code": 406, "msg": sensitive})
    dropped, silent, restored = NewsWire(), NewsWire(), NewsWire()
    exchange = NewsExchange(refused, busy, dropped, silent, restored)
    stream = stream_module.NewsStream("PK123", "secret", opener=exchange, pace=0.01)
    states = []

    async def capture_pause(seconds: float) -> None:
        states.append((stream.status["state"], stream.status["subscribed"][:], seconds))
        await exchange.wait(seconds)

    stream._pause = capture_pause
    confirmations: list[list[str]] = []
    events = stream.events(lambda: ["NVDA"], on_subscribed=confirmations.append)
    request = asyncio.create_task(anext(events))
    try:
        with caplog.at_level("INFO", logger="advisor"):
            async with asyncio.timeout(2):
                assert (await dropped.subscriptions.get())["news"] == ["NVDA"]
                dropped.say({"T": "subscription", "news": ["NVDA"]}, alpaca_article(301, "NVDA"))
                assert (await request)[0]["id"] == 301
                dropped.hang_up()
                request = asyncio.create_task(anext(events))
                assert (await silent.subscriptions.get())["news"] == ["NVDA"]
                silent.say({"T": "error", "code": 405, "msg": sensitive})
                assert (await restored.subscriptions.get())["news"] == ["NVDA"]
                restored.say({"T": "subscription", "news": ["NVDA"]}, alpaca_article(301, "NVDA"))
                assert (await request)[0]["id"] == 301
                assert confirmations == [["NVDA"], ["NVDA"]]
                assert states == [
                    ("refused", [], REFUSED_SECONDS),
                    ("busy", [], BUSY_SECONDS),
                    ("down", [], stream_module.RETRY_SECONDS[0]),
                    ("refused", [], REFUSED_SECONDS),
                ]
                assert "405" in caplog.text and sensitive not in caplog.text
    finally:
        if not request.done():
            request.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await request
        await events.aclose()
    assert restored.closed.is_set()


async def test_alpaca_news_stream_retries_a_missing_subscription_ack(monkeypatch):
    monkeypatch.setattr(stream_module, "ANSWER_SECONDS", 0.05)
    silent, restored = NewsWire(), NewsWire()
    exchange = NewsExchange(silent, restored)
    stream = stream_module.NewsStream("PK123", "secret", opener=exchange, pause=exchange.wait, pace=0.01)
    events = stream.events(lambda: ["NVDA"])
    request = asyncio.create_task(anext(events))
    try:
        async with asyncio.timeout(2):
            assert (await silent.subscriptions.get())["news"] == ["NVDA"]
            silent.say(alpaca_article(401, "NVDA"))
            assert (await restored.subscriptions.get())["news"] == ["NVDA"]
            assert silent.closed.is_set() and stream.status["subscribed"] == []
            restored.say({"T": "subscription", "news": ["NVDA"]}, alpaca_article(402, "NVDA"))
            assert (await request)[0]["id"] == 402
            assert exchange.waits == [stream_module.RETRY_SECONDS[0]]
    finally:
        if not request.done():
            request.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await request
        await events.aclose()
