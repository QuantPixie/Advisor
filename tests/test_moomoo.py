"""The moomoo adapter against a stand-in for its REST API, which checks the signature of every request."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import FakeLLM
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from advisor import wording
from advisor.config import Config
from advisor.engine import Engine
from advisor.sources import ORDER_STATUSES, Http, SourceError
from advisor.sources import moomoo as moomoo_module
from advisor.sources.alpaca import Alpaca
from advisor.sources.moomoo import KLINE_BARS, Moomoo, Pacer, Unavailable, keypair
from advisor.util import MARKET_TZ, iso, market_day, utcnow

API = "/api/v1.0"
NEWS = f"{API}/news/by-security"
ACCOUNT_ID = 281756476993717634  # larger than a JavaScript number holds, as moomoo's are
ACC = f"{API}/accounts/{ACCOUNT_ID}"
MARGIN = {
    "account_id": ACCOUNT_ID,
    "security_firm": "FUTUINC",
    "enable_market": [2],
    "acc_type": "margin",
    "account_card_number": "1001305036210273",
    "univs_account_card_number": "1001283068381087",
}
CASH = MARGIN | {
    "account_id": 281756479194114175,
    "acc_type": "cash",
    "account_card_number": "1001317823161276",
}
UNSIGNED = httpx.Response(401, json={"code": -12006, "trace_id": "t-1"})
MOMENT = 1_796_000_000  # in epoch seconds; moomoo counts prices in milliseconds, trading in microseconds
AT = iso(datetime.fromtimestamp(MOMENT, UTC))  # the same moment as every source words it


def ok(data: Any = None) -> dict[str, Any]:
    """An answer of the account's endpoints."""
    return {"s": "ok"} if data is None else {"s": "ok", "d": data}


def no(message: str, code: int = 344, **more: Any) -> dict[str, Any]:
    return {"s": "error", "errcode": code, "errmsg": message, **more}


def quoted(data: dict[str, Any], **more: Any) -> dict[str, Any]:
    """An answer of the price endpoints."""
    return {"ret_code": 0, "ret_msg": "success", "data": data, **more}


def refused(code: int, kind: str) -> dict[str, Any]:
    return {"ret_code": code, "ret_msg": kind, "error": {"code": kind, "message": f"{kind} in so many words"}}


@pytest.fixture(autouse=True)
def pacing_clock(monkeypatch):
    """Move the adapter's clock forward without waiting for pacing or cooldowns in real time."""
    now = 0.0

    def clock() -> float:
        return now

    async def pause(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(
        moomoo_module, "Pacer", lambda limit, window: Pacer(limit, window, clock=clock, pause=pause)
    )
    return clock


class Api:
    """A stand-in for webapi.moomoo.com.

    It takes a request only if its signature is the one the documentation describes, made with the
    key whose public half it holds and stamped within five seconds of its own clock. It notes what
    was asked and answers from ``routes``: an answer, a list of answers to give in turn (the last
    one from then on), or a function of what was asked.
    """

    def __init__(self) -> None:
        self.private, public = keypair()
        self._public = serialization.load_pem_public_key(public.encode())
        self.ahead = 0.0  # how many seconds this server's clock runs ahead of ours
        self.asked: list[tuple[str, str, Any]] = []  # (method, path, the query or the body)
        self.signed: list[str] = []  # the strings whose signatures were accepted
        self.nonces: list[str] = []
        self.clock_failures: list[httpx.Response] = []
        self.routes: dict[tuple[str, str], Any] = {
            ("GET", f"{API}/accounts/authorized_trd_accs"): ok({"accounts": [MARGIN]})
        }

    def client(self, account: str = "", private_key: str = "") -> Moomoo:
        http = Http("test-agent", transport=httpx.MockTransport(self))
        return Moomoo(http, "app-1", private_key or self.private, account)

    def sent(self, method: str, path: str) -> list[Any]:
        """What each request of that kind asked, in order."""
        return [told for verb, where, told in self.asked if (verb, where) == (method, path)]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "webapi.moomoo.com"
        path, _, query = request.url.raw_path.decode().partition("?")
        if path == f"{API}/server-time":
            self.asked.append(("GET", path, None))
            if self.clock_failures:
                return self.clock_failures.pop(0)
            return httpx.Response(200, json={"server_time_ms": str(int((time.time() + self.ahead) * 1000))})
        stamp, body = request.headers["X-Timestamp"], request.content
        signed = "\n".join(
            (stamp, request.method, path, query, hashlib.sha256(body).hexdigest() if body else "")
        )
        try:
            self._public.verify(base64.b64decode(request.headers["Authorization"]), signed.encode())
        except InvalidSignature:
            return UNSIGNED
        if request.headers["X-Api-Key"] != "app-1" or abs(int(stamp) / 1000 - time.time() - self.ahead) > 5:
            return UNSIGNED
        told = json.loads(body) if body else dict(request.url.params)
        self.asked.append((request.method, path, told))
        self.signed.append(signed)
        self.nonces.append(request.headers["X-Nonce"])
        answer = self.routes[request.method, path]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(told)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)


def snapshot(code: str, last: float, **more: Any) -> dict[str, Any]:
    return {
        "code": code,
        "last_price": last,
        "prev_close_price": 100.0,
        "volume": 5_000_000,
        "bid_price": last - 0.01,
        "ask_price": last + 0.01,
        "update_time": MOMENT * 1000,
        "data_date": market_day().isoformat(),
        **more,
    }


def kline(day: date, close: float, **more: Any) -> dict[str, Any]:
    """A daily bar as moomoo words it: stamped at that day's midnight in New York."""
    midnight = datetime.combine(day, clock_time(0), MARKET_TZ)
    return {
        "time_key": int(midnight.timestamp() * 1000),
        "date": int(f"{day:%Y%m%d}"),
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "volume": 1000,
        **more,
    }


def news_item(news_id: str, seconds: int = MOMENT, **more: Any) -> dict[str, Any]:
    return {
        "news_id": news_id,
        "news_type": "POST",
        "title": "Chipmakers raise their earnings outlook",
        "publish_time": seconds * 1000,
        "source": "Reuters",
        "abstract": "<p>Demand &amp; pricing rose.</p>",
        "content": "<p>Sales <strong>rose.</strong></p>",
        "url": f"https://www.moomoo.com/news/post/{news_id}",
        **more,
    }


def news_page(*rows: Any, flag: str = "", completed: bool = True) -> dict[str, Any]:
    return quoted({"items": list(rows)}, pagination={"completed": completed, "page_flag": flag})


def order(order_id: str, status: str = "SUBMITTED", **more: Any) -> dict[str, Any]:
    return {
        "side": "BUY",
        "order_type": "LIMIT",
        "order_status": status,
        "order_id": order_id,
        "code": "US.NVDA",
        "exchange": "US",
        "qty": "10",
        "price": "100.000",
        "create_time": MOMENT * 1_000_000,
        "dealt_qty": "0",
        "remark": "",
        "time_in_force": "GTC",
        "session": "RTH",
        "aux_price": "0.000",
        **more,
    }


def orders(*rows: dict[str, Any], flag: str = "") -> dict[str, Any]:
    return ok({"orders": list(rows), "page_flag": flag, "completed": not flag})


BUY = {
    "symbol": "NVDA",
    "side": "buy",
    "type": "limit",
    "qty": "10",
    "time_in_force": "gtc",
    "limit_price": "100.00",
    "client_order_id": "advisor-1",
}


def trading(post: Any, recent: Any = None, history: Any = None) -> tuple[Api, Moomoo]:
    """A stand-in whose order endpoint answers ``post``, and whose lists hold what the tests say."""
    api = Api()
    api.routes[("POST", f"{ACC}/orders")] = post
    api.routes[("GET", f"{ACC}/orders")] = recent or orders()
    api.routes[("GET", f"{ACC}/orders_history")] = history or orders()
    return api, api.client()


# --- signing ------------------------------------------------------------------------------


async def test_every_request_is_signed_as_the_documentation_describes():
    api = Api()
    api.routes[("POST", f"{API}/quote/snapshot")] = quoted({"snapshot_list": []})
    api.routes[("GET", f"{API}/quote/US.AAPL/history-kline")] = quoted({"kline_list": []})
    moomoo = api.client()
    await moomoo.quotes(["AAPL"])
    await moomoo.daily_bars(["AAPL"], date(2026, 1, 2))

    assert api.asked[0] == ("GET", f"{API}/server-time", None)  # its clock first, and that one unsigned
    body = hashlib.sha256(b'{"code_list":["US.AAPL"]}').hexdigest()  # the bytes that were sent, digested
    stamp = api.signed[0].split("\n")[0]
    assert api.signed[0] == f"{stamp}\nPOST\n{API}/quote/snapshot\n\n{body}"
    asked = f"start=2026-01-02&end={market_day()}&ktype=2&autype=1&num={KLINE_BARS}&extended_time=0"
    stamp = api.signed[1].split("\n")[0]
    assert api.signed[1] == f"{stamp}\nGET\n{API}/quote/US.AAPL/history-kline\n{asked}\n"
    assert len(set(api.nonces)) == 2 and all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n) for n in api.nonces)


async def test_the_clock_is_moomoos_and_only_a_read_is_tried_again_when_a_signature_is_not_taken():
    api, moomoo = trading(ok({"order_id": "FH1"}))
    api.routes[("POST", f"{API}/quote/snapshot")] = quoted({"snapshot_list": [snapshot("US.SPY", 500.0)]})
    api.ahead = 3600.0  # this machine's clock is an hour slow
    assert (await moomoo.quotes(["SPY"]))["SPY"]["price"] == 500.0

    api.ahead = 7200.0  # and then moomoo's moves again: refused, its clock asked once more, signed afresh
    assert (await moomoo.quotes(["SPY"]))["SPY"]["price"] == 500.0
    assert (
        len(api.sent("GET", f"{API}/server-time")) == 2
        and len(api.sent("POST", f"{API}/quote/snapshot")) == 2
    )

    await moomoo.open_orders("")  # the account is known, so what follows is the order and nothing else
    api.ahead = 10800.0
    with pytest.raises(SourceError) as unsigned:
        await moomoo.submit_order(BUY)
    assert unsigned.value.refused and "公钥" in str(unsigned.value)  # an order is never signed a second time
    assert api.sent("POST", f"{ACC}/orders") == []  # the stand-in took none, and no other was sent
    assert len(api.sent("GET", f"{API}/server-time")) == 2
    assert (await moomoo.submit_order(BUY))[
        "id"
    ] == "FH1"  # the reader's next confirmation finds the clock again

    stranger = api.client(private_key=keypair()[0])  # a key whose public half moomoo was never given
    with pytest.raises(SourceError) as wrong_key:
        await stranger.quotes(["SPY"])
    assert wrong_key.value.status == 401 and "AppKey" in str(wrong_key.value)


def test_a_private_key_that_cannot_sign_is_refused_in_words_the_reader_can_act_on():
    api = Api()
    http = Http("test-agent", transport=httpx.MockTransport(api))
    one_line = " ".join(api.private.split())  # as pasted into a single-line field
    escaped = api.private.strip().replace("\n", "\\n")  # as written in an environment file
    for pasted in (api.private, one_line, escaped):
        assert Moomoo(http, " app-1 ", pasted).name == "moomoo"

    with pytest.raises(ValueError, match="PEM"):
        Moomoo(http, "app-1", "not a key at all")
    generated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = (serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8)
    with pytest.raises(ValueError, match="Ed25519"):
        Moomoo(http, "app-1", generated.private_bytes(*pem, serialization.NoEncryption()).decode())
    locked = serialization.load_pem_private_key(api.private.encode(), None).private_bytes(
        *pem, serialization.BestAvailableEncryption(b"passphrase")
    )
    with pytest.raises(ValueError, match="口令"):
        Moomoo(http, "app-1", locked.decode())


def test_a_generated_key_pair_is_one_pair():
    private, public = keypair()
    assert private.startswith("-----BEGIN PRIVATE KEY-----") and public.startswith(
        "-----BEGIN PUBLIC KEY-----"
    )
    signature = serialization.load_pem_private_key(private.encode(), None).sign(b"a request")
    serialization.load_pem_public_key(public.encode()).verify(signature, b"a request")  # raises if not
    assert keypair()[0] != private


async def test_requests_wait_their_turn_instead_of_tripping_the_rate_limit():
    now, waits = [0.0], []

    async def pause(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    pacer = Pacer(3, 10.0, clock=lambda: now[0], pause=pause)
    for _ in range(3):
        await pacer.wait()
    assert waits == []  # the allowance is there to be used at once
    now[0] = 4.0
    await pacer.wait()
    assert waits == [6.0]  # the fourth starts when the first is ten seconds old
    await pacer.wait()
    await pacer.wait()
    assert waits == [6.0]  # two more places had come free with it
    await pacer.wait()
    assert waits == [6.0, 10.0] and now[0] == 20.0


# --- the market source --------------------------------------------------------------------


async def test_quotes_are_read_in_one_request_and_worded_like_every_other_source():
    api = Api()
    yesterday = (market_day() - timedelta(days=1)).isoformat()
    api.routes[("POST", f"{API}/quote/snapshot")] = quoted(
        {
            "snapshot_list": [
                snapshot("US.AAPL", 110.0),
                snapshot("US.NVDA", 120.0, data_date=yesterday),  # today's session has not printed yet
                snapshot("US.BRK.B", 480.0, bid_price=0, ask_price=0),
                snapshot("US.HALT", 0),  # no price, no quote
                snapshot("US.UNASKED", 5.0),
            ]
        }
    )
    quotes = await api.client().quotes(["AAPL", "NVDA", "BRK-B", "HALT", "GONE"])
    assert api.sent("POST", f"{API}/quote/snapshot") == [
        {"code_list": ["US.AAPL", "US.NVDA", "US.BRK.B", "US.HALT", "US.GONE"]}
    ]
    assert quotes["AAPL"] == {
        "price": 110.0,
        "prev_close": 100.0,
        "change_pct": pytest.approx(10.0),
        "day_volume": 5_000_000.0,
        "as_of": AT,
        "bid": 109.99,
        "ask": 110.01,
    }
    # Before the open the snapshot is yesterday's: its last price is the close, and nothing has traded.
    assert (quotes["NVDA"]["prev_close"], quotes["NVDA"]["change_pct"], quotes["NVDA"]["day_volume"]) == (
        120.0,
        0.0,
        0.0,
    )
    assert quotes["BRK-B"]["bid"] is None and quotes["BRK-B"]["ask"] is None  # asked as BRK-B, answered as it
    assert set(quotes) == {"AAPL", "NVDA", "BRK-B"}


async def test_a_long_list_of_symbols_is_asked_for_four_hundred_at_a_time():
    api = Api()
    api.routes[("POST", f"{API}/quote/snapshot")] = lambda told: (
        httpx.Response(200, json=refused(-7, "invalid_symbol"))  # not one of these exists: an empty answer
        if len(told["code_list"]) == 1
        else quoted({"snapshot_list": [snapshot(code, 10.0) for code in told["code_list"]]})
    )
    symbols = [f"S{number}" for number in range(401)]
    quotes = await api.client().quotes(symbols)
    assert [len(told["code_list"]) for told in api.sent("POST", f"{API}/quote/snapshot")] == [400, 1]
    assert len(quotes) == 400 and "S400" not in quotes

    api.routes[("POST", f"{API}/quote/snapshot")] = quoted({"snapshot_list": []})
    with pytest.raises(SourceError, match="行情权限"):
        await api.client().check()  # connected, and still no US prices: say so
    api.routes[("POST", f"{API}/quote/snapshot")] = quoted({"snapshot_list": [snapshot("US.SPY", 500.0)]})
    await api.client().check()


async def test_daily_history_is_walked_back_page_by_page_and_handed_over_oldest_first():
    api = Api()
    today = market_day()
    days = [today - timedelta(days=back) for back in range(4, -1, -1)]  # oldest first
    unnamed = kline(days[0], 10.0)
    del unnamed["date"]  # then the bar is filed under the New York day of its timestamp
    pages = [
        # The newest page first, its bars in no promised order, and one bar told again on the next page.
        quoted(
            {
                "kline_list": [kline(days[4], 14.0), kline(days[2], 12.0), kline(days[3], 13.0)],
                "next_time": 222,
            },
            pagination={"has_more": True},
        ),
        quoted(
            {"kline_list": [unnamed, kline(days[1], 11.0), kline(days[2], 12.0)]},
            pagination={"has_more": False},
        ),
    ]
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = pages
    bars = await api.client().daily_bars(["NVDA"], days[0])
    assert [bar[0] for bar in bars["NVDA"]] == [day.isoformat() for day in days]
    assert bars["NVDA"][0] == [days[0].isoformat(), 9.0, 11.0, 8.0, 10.0, 1000]
    first, second = api.sent("GET", f"{API}/quote/US.NVDA/history-kline")
    assert first == {
        "start": days[0].isoformat(),
        "end": today.isoformat(),  # a daily bar belongs to its own date
        "ktype": "2",
        "autype": "1",
        "num": str(KLINE_BARS),
        "extended_time": "0",
    }
    assert second == first | {"next_time": "222"}


async def test_history_follows_moomoos_own_page_token_and_never_pages_without_end(monkeypatch):
    api = Api()
    token = "ab" * 24
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = [
        quoted(
            {"kline_list": [kline(market_day(), 14.0)], "next_time": 222},
            pagination={"has_more": True, "next_page_token": token},
        ),
        quoted(
            {"kline_list": [kline(market_day() - timedelta(days=1), 13.0)]}, pagination={"has_more": False}
        ),
    ]
    assert len((await api.client().daily_bars(["NVDA"], date(2026, 1, 2)))["NVDA"]) == 2
    carried = api.sent("GET", f"{API}/quote/US.NVDA/history-kline")[1]
    assert carried["page_token"] == token and "next_time" not in carried  # the token where one is issued

    # A cursor that does not move is not followed, and one that always moves is followed only so far.
    api = Api()
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = quoted(
        {"kline_list": [kline(market_day(), 14.0)], "next_time": 222}, pagination={"has_more": True}
    )
    await api.client().daily_bars(["NVDA"], date(2026, 1, 2))
    assert len(api.sent("GET", f"{API}/quote/US.NVDA/history-kline")) == 2
    api, cursor = Api(), iter(range(1000, 2000))
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = lambda told: quoted(
        {"kline_list": [], "next_time": next(cursor)}, pagination={"has_more": True}
    )
    monkeypatch.setattr(moomoo_module, "KLINE_PAGES", 3)
    await api.client().daily_bars(["NVDA"], date(2026, 1, 2))
    assert len(api.sent("GET", f"{API}/quote/US.NVDA/history-kline")) == 3


async def test_minute_and_monthly_bars_are_named_as_the_chart_expects():
    api = Api()
    today = market_day()
    opened = datetime.combine(today, clock_time(9, 30), MARKET_TZ)
    minutes = [
        {
            "time_key": int((opened + timedelta(minutes=offset)).timestamp() * 1000),
            "date": int(f"{today:%Y%m%d}"),
            "open": 10,
            "high": 11,
            "low": 9,
            "close": 10.5,
            "volume": 250_000,
        }
        for offset in (-5, 0, 5)
    ]
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = quoted(
        {"kline_list": minutes, "volume_precision": 2}, pagination={"has_more": False}
    )
    bars = await api.client().bars(["NVDA"], opened.astimezone(UTC), "5m")
    # Named by their moment in epoch seconds; what came before the moment asked for is left out; and a
    # volume moomoo sent magnified is the real one again.
    assert bars["NVDA"] == [
        [int(opened.timestamp()), 10, 11, 9, 10.5, 2500.0],
        [int(opened.timestamp()) + 300, 10, 11, 9, 10.5, 2500.0],
    ]
    asked = api.sent("GET", f"{API}/quote/US.NVDA/history-kline")[0]
    assert (asked["ktype"], asked["extended_time"]) == (
        "6",
        "1",
    )  # with the extended hours, for the chart to choose
    assert (
        asked["end"] == (today + timedelta(days=1)).isoformat()
    )  # a day's minutes end where the next day begins

    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = quoted(
        {"kline_list": [kline(date(2026, 10, 30), 100.0), kline(date(2026, 11, 27), 120.0)]},
        pagination={"has_more": False},
    )
    months = await api.client().bars(["NVDA"], date(2015, 1, 1), "1mo")
    assert [bar[0] for bar in months["NVDA"]] == ["2026-10-01", "2026-11-01"]
    assert api.sent("GET", f"{API}/quote/US.NVDA/history-kline")[-1]["ktype"] == "4"


async def test_a_stock_without_history_does_not_cost_the_others_theirs():
    api = Api()
    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = quoted(
        {"kline_list": [kline(market_day(), 14.0)]}, pagination={"has_more": False}
    )
    api.routes[("GET", f"{API}/quote/US.NOPE/history-kline")] = refused(-7, "invalid_symbol")
    api.routes[("GET", f"{API}/quote/US.FULL/history-kline")] = refused(-12, "history_quota_exceeded")
    moomoo = api.client()
    bars = await moomoo.daily_bars(["NOPE", "NVDA", "FULL"], date(2026, 1, 2))
    assert len(bars["NVDA"]) == 1 and bars["NOPE"] == [] and bars["FULL"] == []

    with pytest.raises(Unavailable) as unknown:  # asked for alone, the reason is the answer
        await moomoo.daily_bars(["NOPE"], date(2026, 1, 2))
    assert unknown.value.status == 404
    with pytest.raises(SourceError, match="额度") as full:
        await moomoo.bars(["FULL"], date(2026, 1, 2), "1d")
    assert full.value.status == 429

    api.routes[("GET", f"{API}/quote/US.NVDA/history-kline")] = refused(-11, "rate_limited")
    with pytest.raises(SourceError, match="限流") as throttled:  # that one is about every stock
        await moomoo.daily_bars(["NVDA", "NOPE"], date(2026, 1, 2))
    assert throttled.value.status == 429 and not isinstance(throttled.value, Unavailable)


def chain(expiry: date, strike: float, kind: str = "CALL") -> dict[str, Any]:
    return {
        "code": f"US.NVDA{expiry:%y%m%d}{kind[0]}{int(strike * 1000)}",
        "option_type": kind,
        "strike_time": expiry.isoformat(),
        "strike_price": strike,
    }


async def test_an_option_chain_is_listed_first_and_then_quoted_in_one_go():
    api = Api()
    today = market_day()
    near, far = today + timedelta(days=9), today + timedelta(days=37)
    listed = [
        chain(near, 100.0),
        chain(near, 100.0, "PUT"),
        chain(far, 110.0),
        chain(near, 74.0),
        chain(far, 126.0),
    ]
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = quoted({"option_chain": listed})
    call, put, later = (row["code"] for row in listed[:3])
    api.routes[("POST", f"{API}/quote/snapshot")] = quoted(
        {
            "snapshot_list": [
                snapshot(
                    call,
                    4.2,
                    bid_price=4.1,
                    ask_price=4.3,
                    volume=321,
                    option_implied_volatility=33.718,
                    delta=0.52,
                    gamma=0.018,
                    option_open_interest=243,
                ),
                snapshot(put, 3.9, option_implied_volatility=0, delta=-0.48, gamma=0.018, volume=0),
            ]
        }
    )
    contracts = await api.client().option_chain("NVDA", 100.0)
    assert api.sent("GET", f"{API}/quote/US.NVDA/option-chain") == [
        {"start": (today + timedelta(days=1)).isoformat(), "end": (today + timedelta(days=60)).isoformat()}
    ]
    # Only strikes within a quarter of the price are quoted, all of them in one request.
    assert api.sent("POST", f"{API}/quote/snapshot") == [{"code_list": [call, put, later]}]
    assert contracts[0] == {
        "symbol": call.removeprefix("US."),
        "kind": "call",
        "strike": 100.0,
        "expiry": near.isoformat(),
        "bid": 4.1,
        "ask": 4.3,
        "last": 4.2,
        "iv": pytest.approx(0.33718),  # a fraction here, a percentage there
        "delta": 0.52,
        "gamma": 0.018,
        "volume": 321.0,
        "open_interest": 243.0,
    }
    assert (contracts[1]["kind"], contracts[1]["iv"], contracts[1]["volume"]) == ("put", None, 0.0)
    assert len(contracts) == 2  # a contract moomoo would not quote is not made up

    api.routes[("GET", f"{API}/quote/US.SPY/option-chain")] = refused(-10, "no_data")
    assert await api.client().option_chain("SPY", 500.0) == []  # nothing listed is an answer, not a failure


async def test_a_chain_with_many_expiries_is_asked_for_in_turn_and_kept_to_a_size(monkeypatch):
    api = Api()
    today = market_day()
    expiries = [today + timedelta(days=day) for day in range(1, 31)]
    api.routes[("GET", f"{API}/quote/US.SPY/option-chain")] = lambda told: quoted(
        {
            "option_chain": [
                chain(expiry, strike)
                for expiry in [day for day in expiries if day.isoformat() >= told["start"]][:20]
                for strike in (480.0, 500.0, 510.0)
            ]
        }
    )
    api.routes[("POST", f"{API}/quote/snapshot")] = lambda told: quoted(
        {"snapshot_list": [snapshot(code, 1.0, option_implied_volatility=20.0) for code in told["code_list"]]}
    )
    monkeypatch.setattr(moomoo_module, "CHAIN_CONTRACTS", 60)  # two contracts an expiry
    contracts = await api.client().option_chain("SPY", 501.0)
    asked = api.sent("GET", f"{API}/quote/US.SPY/option-chain")
    assert [told["start"] for told in asked] == [expiries[0].isoformat(), expiries[20].isoformat()]
    assert len({contract["expiry"] for contract in contracts}) == 30  # every expiry is still there
    assert {contract["strike"] for contract in contracts} == {500.0, 510.0}  # each keeps its nearest strikes


def whole_chain(api: Api, expiries: list[date], strikes: tuple[float, ...]) -> list[str]:
    """Stand in for a chain of those expiries and strikes, twenty expiries to an answer; its codes."""
    listed = [chain(expiry, strike) for expiry in expiries for strike in strikes]
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = lambda told: quoted(
        {
            "option_chain": [
                chain(expiry, strike)
                for expiry in [day for day in expiries if day.isoformat() >= told["start"]][:20]
                for strike in strikes
            ]
        }
    )
    return [row["code"] for row in listed]


async def test_a_whole_chain_is_listed_to_its_end_and_no_contract_listed_is_left_out(monkeypatch):
    api = Api()
    today = market_day()
    expiries = [today + timedelta(days=7 * week) for week in range(45)]  # the last of them 300 days off
    codes = whole_chain(api, expiries, (30.0, 100.0, 400.0))
    api.routes[("POST", f"{API}/quote/snapshot")] = lambda told: quoted(
        {
            "snapshot_list": [
                snapshot(
                    code,
                    1.0,
                    bid_price=0.9,
                    ask_price=1.1,
                    option_implied_volatility=40.0,
                    delta=0.5,
                    gamma=0.01,
                    theta=-0.02,
                    vega=0.12,
                    rho=0.3,
                    option_open_interest=77,
                )
                for code in told["code_list"]
                if not code.endswith("C400000")  # moomoo has no quote for the far strike
            ]
        }
    )
    monkeypatch.setattr(moomoo_module, "CHAIN_CONTRACTS", 6)  # what trims a window trims nothing here
    answer = await api.client().analysis_chain("NVDA", 100.0)
    asked = api.sent("GET", f"{API}/quote/US.NVDA/option-chain")
    # From today, with no last day, each answer taken up where the one before ended; an empty one ends it.
    assert asked == [
        {"start": day.isoformat()}
        for day in (today, *(expiries[last] + timedelta(days=1) for last in (19, 39, 44)))
    ]
    contracts = answer["contracts"]
    assert sorted(contract["symbol"] for contract in contracts) == sorted(
        code.removeprefix("US.") for code in codes
    )
    assert [(contract["expiry"], contract["strike"]) for contract in contracts[:4]] == [
        (today.isoformat(), 30.0),
        (today.isoformat(), 100.0),
        (today.isoformat(), 400.0),
        (expiries[1].isoformat(), 30.0),
    ]
    assert (answer["complete"], answer["scope"], answer["issues"]) == (True, "all", ["unquoted"])
    near, far = contracts[1], contracts[2]
    assert {key: near[key] for key in ("bid", "ask", "iv", "delta", "theta", "vega", "rho")} == {
        "bid": 0.9,
        "ask": 1.1,
        "iv": pytest.approx(0.4),
        "delta": 0.5,
        "theta": -0.02,
        "vega": 0.12,
        "rho": 0.3,
    }
    assert (near["open_interest"], near["volume"], near["feed"]) == (77.0, 5_000_000.0, "moomoo_snapshot")
    assert near["quote_at"] is None  # the snapshot does not say when its bid and ask were made
    assert (far["bid"], far["ask"], far["volume"], far["delta"], far["feed"]) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert set(near) == set(far)
    # Every contract was asked after, those nearest the price first.
    sent = api.sent("POST", f"{API}/quote/snapshot")
    assert sum(len(told["code_list"]) for told in sent) == len(codes) == 135
    assert all(code.endswith("C100000") for code in sent[0]["code_list"][:45])


async def test_a_whole_chain_the_requests_do_not_reach_keeps_every_contract_and_says_so(monkeypatch):
    api = Api()
    today = market_day()
    codes = whole_chain(api, [today + timedelta(days=30), today + timedelta(days=400)], (60.0, 100.0, 140.0))

    def answers(told: dict[str, Any]) -> dict[str, Any]:
        rows = [snapshot(code, 1.0, delta=0.5, option_open_interest=9) for code in told["code_list"]]
        return quoted({"snapshot_list": rows})

    monkeypatch.setattr(moomoo_module, "SNAPSHOT_CODES", 2)
    monkeypatch.setattr(moomoo_module, "WHOLE_CHAIN_SNAPSHOTS", 1)
    api.routes[("POST", f"{API}/quote/snapshot")] = answers
    answer = await api.client().analysis_chain("NVDA", 100.0)
    assert len(answer["contracts"]) == len(codes) == 6
    assert [row["strike"] for row in answer["contracts"] if row["bid"] is not None] == [100.0, 100.0]
    assert (answer["complete"], answer["issues"]) == (False, ["snapshot_budget", "unquoted"])

    # A refusal, or a failure part-way, costs the quotes not yet read and nothing that was.
    monkeypatch.setattr(moomoo_module, "WHOLE_CHAIN_SNAPSHOTS", 150)
    for refusal, said in (
        (refused(-9, "no_permission"), "snapshot_refused"),
        (refused(-11, "busy"), "snapshot_failed"),
    ):
        api.asked.clear()
        api.routes[("POST", f"{API}/quote/snapshot")] = [answers, refusal]
        answer = await api.client().analysis_chain("NVDA", 100.0)
        assert len(api.sent("POST", f"{API}/quote/snapshot")) == 2  # and it is not pressed further
        assert len(answer["contracts"]) == 6
        assert sum(row["bid"] is not None for row in answer["contracts"]) == 2
        assert (answer["complete"], answer["issues"]) == (False, [said, "unquoted"])


async def test_a_listing_that_cannot_be_walked_to_its_end_is_not_called_whole():
    api = Api()
    today = market_day()
    expiries = [today + timedelta(days=7 * week) for week in range(25)]
    api.routes[("POST", f"{API}/quote/snapshot")] = lambda told: quoted(
        {
            "snapshot_list": [
                snapshot(code, 1.0, delta=0.5, option_open_interest=9) for code in told["code_list"]
            ]
        }
    )
    page = quoted({"option_chain": [chain(expiry, 100.0) for expiry in expiries[:20]]})
    # An answer that starts over instead of moving on proves nothing about the end.
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = page
    answer = await api.client().analysis_chain("NVDA", 100.0)
    assert len(api.sent("GET", f"{API}/quote/US.NVDA/option-chain")) == 2
    assert len(answer["contracts"]) == 20
    assert (answer["complete"], answer["issues"]) == (False, ["expiry_page_limit"])

    # A page that fails after the first: the expiries before it are kept and quoted.
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = [page, refused(-12301, "timeout")]
    answer = await api.client().analysis_chain("NVDA", 100.0)
    assert len(answer["contracts"]) == 20 and all(row["bid"] is not None for row in answer["contracts"])
    assert (answer["complete"], answer["issues"]) == (False, ["expiry_page_failed"])

    # A row that names no contract is left out, and the chain is not called whole for it.
    broken = quoted(
        {"option_chain": [chain(expiries[0], 100.0), {"code": "US.NVDA?", "strike_time": "soon"}]}
    )
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = [broken, quoted({"option_chain": []})]
    answer = await api.client().analysis_chain("NVDA", 100.0)
    assert len(answer["contracts"]) == 1
    assert (answer["complete"], answer["issues"]) == (False, ["unreadable_contracts"])

    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = quoted({"unexpected": []})
    malformed = await api.client().analysis_chain("NVDA", 100.0)
    assert not malformed["complete"] and "expiry_page_failed" in malformed["issues"]
    # Nothing listed at all is an answer, and a whole one; the first page failing is not.
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = refused(-10, "no_data")
    answer = await api.client().analysis_chain("NVDA", 100.0)
    assert answer == {"contracts": [], "complete": True, "scope": "all", "issues": []}
    api.routes[("GET", f"{API}/quote/US.NVDA/option-chain")] = refused(-12301, "timeout")
    with pytest.raises(SourceError):
        await api.client().analysis_chain("NVDA", 100.0)


# --- news -----------------------------------------------------------------------------------


async def test_news_uses_the_signed_security_query_and_filters_each_row_on_unordered_pages():
    api = Api()
    cursor = "next /+="
    post_id = "09007199254740993"  # preserve the provider's string exactly
    flash_id = "news-0002"
    post = news_item(post_id, source_url="https://www.reuters.example/report")
    flash = news_item(flash_id, MOMENT + 1, news_type="FLASH", source_url="javascript:alert(1)")
    api.routes[("GET", NEWS)] = [
        news_page(
            news_item("old", MOMENT - 1),
            None,
            news_item("", MOMENT),
            news_item("bad-time", publish_time="not a timestamp"),
            news_item("overflowing-time", publish_time=10**100),
            post,
            flag=cursor,
            completed=False,
        ),
        news_page(flash, news_item("older", MOMENT - 2), flag="still more", completed=False),
        news_page(news_item("outside-page-budget", MOMENT + 2)),
    ]

    rows = await api.client().news(["AAPL"], datetime.fromtimestamp(MOMENT, UTC), max_pages=2)

    assert api.sent("GET", NEWS) == [{"code": "US.AAPL"}, {"code": "US.AAPL", "page_flag": cursor}]
    assert len(rows) == 2
    by_id = {row["uid"].rsplit(":", 1)[-1]: row for row in rows}
    normalized = by_id[post_id]
    assert normalized["uid"].startswith("moomoo:") and normalized["source"] == "moomoo"
    assert normalized["publisher"] == "Reuters" and normalized["title"] == post["title"]
    assert normalized["summary"] == "Demand & pricing rose." and normalized["content"] == "Sales rose."
    assert normalized["url"] == post["source_url"] and normalized["published_at"] == AT
    assert normalized["symbols"] == ["AAPL"]
    assert by_id[flash_id]["url"] == flash["url"]
    assert by_id[flash_id]["published_at"] == iso(datetime.fromtimestamp(MOMENT + 1, UTC))


@pytest.mark.parametrize(
    ("replies", "cursors"),
    [
        ([news_page(flag="unused", completed=True)], []),
        ([news_page(completed=False)], []),
        ([quoted({"items": []}, pagination={"page_flag": "unused"})], []),
        ([news_page(flag="next", completed=False), news_page(flag="next", completed=False)], ["next"]),
        (
            [
                news_page(flag="one", completed=False),
                news_page(flag="two", completed=False),
                news_page(flag="one", completed=False),
            ],
            ["one", "two"],
        ),
    ],
    ids=["completed", "missing-cursor", "missing-completed", "repeated-cursor", "cursor-cycle"],
)
async def test_news_only_follows_an_uncompleted_page_with_a_new_cursor(replies, cursors):
    api = Api()
    api.routes[("GET", NEWS)] = list(replies)
    assert await api.client().news(["AAPL"], datetime.fromtimestamp(MOMENT, UTC), max_pages=8) == []
    assert api.sent("GET", NEWS) == [
        {"code": "US.AAPL"},
        *[{"code": "US.AAPL", "page_flag": cursor} for cursor in cursors],
    ]


async def test_news_keeps_post_and_flash_with_the_same_id_distinct_and_never_returns_an_unsafe_link():
    api = Api()
    api.routes[("GET", NEWS)] = news_page(
        news_item("123", source_url="http://publisher.example/story"),
        news_item("123", news_type="FLASH", source_url="javascript:alert(1)", url="//unknown.example/"),
    )

    articles = await api.client().news(["AAPL"], datetime.fromtimestamp(MOMENT, UTC))

    assert len({row["uid"] for row in articles}) == 2
    assert {row["url"] for row in articles} == {"http://publisher.example/story", ""}


@pytest.mark.parametrize(
    ("status", "body", "headers", "delay"),
    [
        (429, {}, {"Retry-After": "75"}, 75),
        (200, refused(-11, "rate_limited"), {"Retry-After": "7"}, 7),
        (200, {"code": -11, "message": "rate limited"}, {}, 60),
    ],
    ids=["http", "legacy-business-code", "new-business-code-without-retry-after"],
)
async def test_news_spaces_requests_and_retries_the_same_page_after_rate_limiting(
    pacing_clock, status, body, headers, delay
):
    api = Api()
    client = api.client()
    times = []
    replies = iter(
        [
            news_page(flag="next", completed=False),
            httpx.Response(status, json=body, headers=headers),
            news_page(news_item("after-retry")),
            news_page(),
        ]
    )

    def answer(query):
        times.append(pacing_clock())
        return next(replies)

    api.routes[("GET", NEWS)] = answer
    articles = await client.news(["AAPL", "NVDA"], datetime.fromtimestamp(MOMENT - 1, UTC))

    assert times == [0, 2, 2 + delay, 4 + delay]
    assert api.sent("GET", NEWS) == [
        {"code": "US.AAPL"},
        {"code": "US.AAPL", "page_flag": "next"},
        {"code": "US.AAPL", "page_flag": "next"},
        {"code": "US.NVDA"},
    ]
    assert len(set(api.nonces)) == 4
    assert len(articles) == 1 and articles[0]["uid"].endswith(":after-retry")


async def test_a_repeated_news_rate_limit_cools_down_the_next_read_without_delaying_quotes(pacing_clock):
    api = Api()
    client = api.client()
    since = datetime.fromtimestamp(MOMENT, UTC)
    api.routes[("GET", NEWS)] = refused(-12011, "rate_limited")

    with pytest.raises(SourceError, match="限流") as error:
        await client.news(["AAPL"], since)
    assert error.value.status == 429
    assert len(api.sent("GET", NEWS)) == 2 and pacing_clock() == 60

    api.routes[("POST", f"{API}/quote/snapshot")] = quoted({"snapshot_list": [snapshot("US.AAPL", 100)]})
    assert "AAPL" in await client.quotes(["AAPL"])
    assert pacing_clock() == 60

    api.routes[("GET", NEWS)] = news_page()
    assert await client.news(["NVDA"], since) == []
    assert pacing_clock() == 120


async def test_news_retries_a_gateway_timeout_during_initial_clock_sync():
    api = Api()
    api.clock_failures = [httpx.Response(504)]
    api.routes[("GET", NEWS)] = news_page(news_item("after-sync"))

    articles = await api.client().news(["AAPL"], datetime.fromtimestamp(MOMENT, UTC))

    assert api.sent("GET", f"{API}/server-time") == [None, None]
    assert api.sent("GET", NEWS) == [{"code": "US.AAPL"}]
    assert [article["uid"] for article in articles] == ["moomoo:post:after-sync"]


@pytest.mark.parametrize(("code", "status", "detail"), [(-12006, 401, "AppKey"), (-9, 403, "权限")])
async def test_news_explains_signing_and_market_permissions(code, status, detail):
    api = Api()
    api.routes[("GET", NEWS)] = refused(code, "DENIED")

    with pytest.raises(SourceError, match=detail) as error:
        await api.client().news(["AAPL"], datetime.fromtimestamp(MOMENT, UTC))
    assert error.value.source == "moomoo" and error.value.status == status


@pytest.fixture
async def news_engine(tmp_path, monkeypatch):
    api = Api()
    article = news_item("shared-001", int(utcnow().timestamp()) - 60)
    api.routes[("GET", NEWS)] = news_page(article)
    alpaca_asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "data.alpaca.markets":
            assert request.method == "GET" and request.url.path == "/v1beta1/news"
            alpaca_asked.append(request.url.params["symbols"])
            return httpx.Response(200, json={"news": []})
        return api(request)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr("advisor.engine.Http", lambda user_agent: Http(user_agent, transport=transport))
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", False))
    engine.newsroom._llm = FakeLLM()
    try:
        yield engine, api, article, alpaca_asked
    finally:
        await engine.stop()


@pytest.mark.parametrize("timeout_form", ["http", "business-code"])
async def test_news_poll_retries_the_same_page_after_gateway_timeout(news_engine, pacing_clock, timeout_form):
    engine, api, article, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    engine.store.add_watch("AAPL", "Apple", "0000320193")
    replies = iter(
        [
            news_page(flag="next", completed=False),
            httpx.Response(504) if timeout_form == "http" else {"code": -12301},
            news_page(article),
        ]
    )
    starts = []

    def answer(_query):
        starts.append(pacing_clock())
        return next(replies)

    api.routes[("GET", NEWS)] = answer
    await engine._poll_news_source("moomoo_news")

    assert api.sent("GET", NEWS) == [
        {"code": "US.AAPL"},
        {"code": "US.AAPL", "page_flag": "next"},
        {"code": "US.AAPL", "page_flag": "next"},
    ]
    assert len(set(api.nonces)) == 3 and starts == [0, 2, 4]
    assert len(engine.store.search_news()) == 1
    status = engine.status()
    assert "moomoo" not in status["errors"] and status["last_poll"]["moomoo_news"] > 0


async def test_news_poll_reports_a_gateway_timeout_that_persists_after_one_retry(news_engine):
    engine, api, _, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    engine.store.add_watch("AAPL", "Apple", "0000320193")
    api.routes[("GET", NEWS)] = httpx.Response(504)

    await engine._poll_news_source("moomoo_news")

    assert api.sent("GET", NEWS) == [{"code": "US.AAPL"}] * 2
    status = engine.status()
    assert status["errors"]["moomoo"] == "moomoo: HTTP 504"
    assert status["last_poll"]["moomoo_news"] == 0


async def test_news_poll_keeps_moomoo_with_either_price_source_and_stores_one_story(news_engine, monkeypatch):
    engine, api, article, alpaca_asked = news_engine
    now = 1000.0
    monkeypatch.setattr("advisor.engine.time", SimpleNamespace(time=time.time, monotonic=lambda: now))
    engine.apply_settings(
        {
            "sources": {
                "market": "alpaca",
                "alpaca_key_id": "PKDATA",
                "alpaca_secret_key": "data-secret",
                "moomoo_app_key": "app-1",
                "moomoo_private_key": api.private,
                "google_news": False,
                "sec_filings": False,
                "news_poll_seconds": 240,
            }
        }
    )
    engine.store.add_watch("AAPL", "Apple", "0000320193")
    engine.store.add_watch("NVDA", "Nvidia", "0001045810")

    assert isinstance(engine.research.market, Alpaca)
    assert await engine._poll_news_source("moomoo_news") == 90
    assert not alpaca_asked and not engine.newsroom._llm.calls
    await engine._triage_cycle()
    assert sorted(query["code"] for query in api.sent("GET", NEWS)) == ["US.AAPL", "US.NVDA"]

    (stored,) = engine.store.search_news()
    story = engine.store.news(stored["id"])
    assert story["uid"].startswith("moomoo:") and story["uid"].endswith(":shared-001")
    assert story["url"] == article["url"] and set(story["symbols"]) == {"AAPL", "NVDA"}
    for symbol in ("AAPL", "NVDA"):
        assert [row["id"] for row in engine.store.search_news(symbol=symbol)] == [story["id"]]

    engine.apply_settings({"sources": {"market": "moomoo"}})
    assert isinstance(engine.research.market, Moomoo)
    now += 90
    await engine._poll_news_source("moomoo_news")
    await engine._triage_cycle()
    assert [row["id"] for row in engine.store.search_news()] == [story["id"]]
    assert engine.newsroom._llm.calls == ["triage"]
    assert alpaca_asked == []  # automatic Alpaca news arrives over its own WebSocket
    assert sorted(query["code"] for query in api.sent("GET", NEWS)) == [
        "US.AAPL",
        "US.AAPL",
        "US.NVDA",
        "US.NVDA",
    ]
    assert not engine.newsroom.source_errors

    await engine.newsroom.collect([engine.store.watch("AAPL")], since=utcnow() - timedelta(days=8))
    assert alpaca_asked[-1] == "AAPL" and api.sent("GET", NEWS)[-1] == {"code": "US.AAPL"}
    assert len(alpaca_asked) == 1 and len(api.sent("GET", NEWS)) == 5

    api.routes[("GET", NEWS)] = refused(-9, "DENIED")
    now += 90
    await engine._poll_news_source("moomoo_news")
    assert "权限" in engine.status()["errors"]["moomoo"]
    assert [row["id"] for row in engine.store.search_news()] == [story["id"]]


@pytest.mark.parametrize("with_credentials", [False, True], ids=["no-credentials", "empty-watchlist"])
async def test_moomoo_poll_skips_http_until_credentials_and_watchlist_exist(news_engine, with_credentials):
    engine, api, _, _ = news_engine
    if with_credentials:
        engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    else:
        engine.store.add_watch("AAPL", "Apple", "0000320193")

    await engine._poll_news_source("moomoo_news")
    assert api.asked == []


async def test_moomoo_background_poll_is_paced_from_its_start_even_during_slow_triage(
    news_engine, monkeypatch
):
    engine, api, article, _ = news_engine
    engine.apply_settings(
        {
            "sources": {
                "moomoo_app_key": "app-1",
                "moomoo_private_key": api.private,
                "google_news": False,
                "sec_filings": False,
            }
        }
    )
    engine.store.add_watch("AAPL", "Apple", "0000320193")
    now = 1000.0
    monkeypatch.setattr("advisor.engine.time", SimpleNamespace(time=time.time, monotonic=lambda: now))
    starts = []

    def answer(query):
        nonlocal now
        assert query == {"code": "US.AAPL"}
        starts.append(now)
        if len(starts) == 1:
            now += 17  # The first GET consumes 17 seconds of the interval.
        return news_page(article)

    api.routes[("GET", NEWS)] = answer

    forever, real_wait_for = engine._forever, asyncio.wait_for
    scheduled_waits = asyncio.Queue()
    poll_task = None

    async def run_moomoo_loop(name, cycle):
        nonlocal poll_task
        if name == "moomoo_news":
            poll_task = asyncio.current_task()
            await forever(name, cycle)

    async def wait_for(awaitable, delay):
        if asyncio.current_task() is not poll_task:
            return await real_wait_for(awaitable, delay)
        timer = asyncio.get_running_loop().create_future()
        wake = asyncio.create_task(awaitable)
        scheduled_waits.put_nowait((delay, timer))
        try:
            done, _ = await asyncio.wait((timer, wake), return_when=asyncio.FIRST_COMPLETED)
            if timer in done:
                raise TimeoutError
        finally:
            timer.cancel()
            wake.cancel()
            await asyncio.gather(wake, return_exceptions=True)

    async def inactive_stream():
        pass

    monkeypatch.setattr(engine, "_forever", run_moomoo_loop)
    monkeypatch.setattr(engine, "_price_stream", inactive_stream)
    monkeypatch.setattr(engine, "_order_stream", inactive_stream)
    monkeypatch.setattr("advisor.engine.asyncio.wait_for", wait_for)

    triage_started, finish_triage = asyncio.Event(), asyncio.Event()
    fake = engine.newsroom._llm
    structured = fake.structured

    async def slow_triage(*args, **kwargs):
        triage_started.set()
        await finish_triage.wait()
        return await structured(*args, **kwargs)

    monkeypatch.setattr(fake, "structured", slow_triage)
    await engine.start()
    delay, timer = await real_wait_for(scheduled_waits.get(), 1)
    assert starts == [1000] and delay == 73
    engine._spawn(engine._triage_cycle())
    await real_wait_for(triage_started.wait(), 1)

    for moment, expected in ((1020, 70), (1089, 1)):
        now = moment
        engine.wake()
        if engine._wakes["moomoo_news"].is_set():
            delay, timer = await real_wait_for(scheduled_waits.get(), 1)
            assert delay == expected
        assert starts == [1000]

    now = 1090
    timer.set_result(None)
    delay, _ = await real_wait_for(scheduled_waits.get(), 1)
    assert starts == [1000, 1090] and delay == 90
    assert fake.calls == []
    finish_triage.set()


# --- the broker -----------------------------------------------------------------------------


async def test_the_account_is_the_one_the_key_can_trade_us_stocks_in_and_never_a_guess():
    api = Api()
    api.routes[("GET", f"{ACC}/funds")] = ok(
        {"power": "12748.52964", "total_assets": "346207.1650", "cash": "242451.68", "currency": "USD"}
    )
    moomoo = api.client()
    assert await moomoo.account() == {
        "id": str(ACCOUNT_ID),
        "number": "1001305036210273",
        "paper": False,
        "equity": 346207.165,
        "last_equity": None,
        "cash": 242451.68,
        "buying_power": 12748.52964,
        "currency": "USD",
    }
    await moomoo.account()
    assert len(api.sent("GET", f"{API}/accounts/authorized_trd_accs")) == 1  # settled once
    assert api.sent("GET", f"{ACC}/funds")[0] == {"currency": "USD"}

    futures = MARGIN | {"account_id": 7, "enable_market": [5], "account_card_number": "1001000000000007"}
    api.routes[("GET", f"{API}/accounts/authorized_trd_accs")] = ok({"accounts": [futures, MARGIN, CASH]})
    with pytest.raises(SourceError, match="2 个美股账户") as several:  # moomoo's advice: never the first row
        await api.client().account()
    assert "…0273（margin）" in str(several.value) and "…1276（cash）" in str(several.value)
    assert len(api.sent("GET", f"{ACC}/funds")) == 2  # nothing was read from an account nobody chose

    api.routes[("GET", f"{API}/accounts/{CASH['account_id']}/funds")] = ok({"total_assets": "10"})
    assert (await api.client(account="1276").account())["id"] == str(CASH["account_id"])
    with pytest.raises(SourceError, match="以 9999 结尾"):
        await api.client(account="9999").account()
    api.routes[("GET", f"{API}/accounts/authorized_trd_accs")] = ok({"accounts": [futures]})
    with pytest.raises(SourceError, match="没有可以交易美股的账户"):
        await api.client().account()


async def test_the_accounts_to_choose_from_are_listed_in_the_readers_language(monkeypatch):
    several = (
        "这个 AppKey 名下有 {count} 个美股账户（{seen}）：请在设置的“账户”一栏填上要用的那个卡号的后几位"
    )
    api = Api()
    api.routes[("GET", f"{API}/accounts/authorized_trd_accs")] = ok(
        {"accounts": [MARGIN, CASH | {"acc_type": ""}]}
    )
    with pytest.raises(SourceError) as chinese:
        await api.client().account()
    assert str(chinese.value) == "moomoo: " + several.format(count=2, seen="…0273（margin）、…1276（账户）")

    english = {
        **wording.table("en"),
        "…{number}（{kind}）": "…{number} ({kind})",
        "…{number}（账户）": "…{number} (account)",
        several: "{count} {count|account|accounts} ({seen})",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    wording.use("en")
    with pytest.raises(SourceError) as told:
        await api.client().account()
    assert str(told.value) == "moomoo: 2 accounts (…0273 (margin), …1276 (account))"


async def test_positions_are_the_accounts_us_stocks_with_a_short_counted_below_zero():
    api = Api()
    held = {
        "position_side": "LONG",
        "code": "US.NVDA",
        "security_type": "STOCK",
        "qty": "40",
        "can_sell_qty": "30",
        "nominal_price": "120.50",
        "cost_price": "100.25",
        "cost_price_valid": True,
        "market_val": "4820.00",
        "pl_ratio": "20.2",
        "pl_ratio_valid": True,
        "pl_val": "810.0000",
        "pl_val_valid": True,
    }
    short = held | {"position_side": "SHORT", "code": "US.TSLA", "qty": "5", "market_val": "1500.00"}
    api.routes[("GET", f"{ACC}/positions")] = ok(
        [
            held,
            short | {"pl_val_valid": False, "pl_ratio_valid": False},
            held | {"code": "HK.00700"},  # another market
            held | {"code": "US.NVDA270115C120000", "security_type": "OPTION"},
            held | {"code": "US.GIFT", "cost_price": "0"},  # no cost to measure a gain against
        ]
    )
    positions = await api.client().positions()
    assert positions[0] == {
        "symbol": "NVDA",
        "shares": 40.0,
        "available": 30.0,
        "cost_basis": 100.25,
        "price": 120.5,
        "market_value": 4820.0,
        "unrealised_pl": 810.0,
        "unrealised_pct": 20.2,  # moomoo's "20.2" is already a percentage
        "day_change_pct": None,
    }
    assert [(row["symbol"], row["shares"], row["market_value"]) for row in positions] == [
        ("NVDA", 40.0, 4820.0),
        ("TSLA", -5.0, -1500.0),
        ("GIFT", 40.0, 4820.0),
    ]
    assert positions[1]["unrealised_pl"] is None and positions[1]["unrealised_pct"] is None


@pytest.mark.parametrize("broken", [{}, [{"code": "US.TSLA", "security_type": "STOCK", "qty": None}]])
async def test_unreadable_stock_positions_do_not_confirm_a_flat_account(broken):
    api = Api()
    api.routes[("GET", f"{ACC}/positions")] = ok(broken)
    with pytest.raises(SourceError):
        await api.client().positions()


async def test_working_orders_are_told_in_the_words_every_broker_is_told_in():
    api = Api()
    flag = "a+b/c=="  # moomoo's to choose: it must travel, and be signed, exactly as it will arrive
    api.routes[("GET", f"{ACC}/orders")] = [
        orders(
            order("o1", "SUBMITTED", remark="advisor-1", create_time=MOMENT * 1_000_000),
            order("o2", "FILLED_ALL"),
            order("o3", "CANCELLED_PART"),
            order("o4", "FAILED"),
            flag=flag,
        ),
        orders(
            order(
                "o5",
                "FILLED_PART",
                code="US.BRK.B",
                side="SELL",
                order_type="STOP_LIMIT",
                aux_price="470.000",
                price="469.000",
                dealt_qty="4",
                time_in_force="DAY",
                session="RTH+Pre/Post-Mkt",
                create_time=(MOMENT + 600) * 1_000_000,
            ),
            order(
                "o6",
                "SOMETHING_NEW",
                order_type="TRAILING_STOP",
                price="0",
                create_time=(MOMENT - 600) * 1_000_000,
            ),
            order("o7", "DISABLED"),
            order("o8", "DELETED"),
        ),
    ]
    moomoo = api.client()
    working = await moomoo.open_orders("")
    assert [row["id"] for row in working] == ["o5", "o1", "o6"]  # those not over, newest first
    assert all(row["status"] in ORDER_STATUSES for row in working)
    assert working[1] == {
        "id": "o1",
        "client_order_id": "advisor-1",  # ours, read back from the order's remark
        "symbol": "NVDA",
        "side": "buy",
        "type": "limit",
        "status": "new",
        "shares": 10.0,
        "filled": 0.0,
        "limit_price": 100.0,
        "stop_price": None,
        "time_in_force": "gtc",
        "extended_hours": False,
        "order_class": "simple",
        "submitted_at": AT,
        "legs": [],
    }
    partly = working[0]
    assert (partly["status"], partly["type"], partly["side"]) == ("partially_filled", "stop_limit", "sell")
    assert (partly["stop_price"], partly["limit_price"], partly["filled"]) == (470.0, 469.0, 4.0)
    assert partly["extended_hours"] and partly["time_in_force"] == "day" and partly["symbol"] == "BRK.B"
    # A status never heard of is an order still working: it counts against what can be sold, not for it.
    assert (working[2]["status"], working[2]["type"], working[2]["limit_price"]) == (
        "new",
        "trailing_stop",
        None,
    )
    pages = api.sent("GET", f"{ACC}/orders")
    assert pages[0] == {"trd_market": "US", "page_size": "100"} and pages[1]["page_flag"] == flag

    api.routes[("GET", f"{ACC}/orders")] = orders(order("o1"), order("o5", code="US.BRK.B"))
    assert [row["id"] for row in await moomoo.open_orders("BRK-B")] == ["o5"]
    assert [row["id"] for row in await moomoo.open_orders("NVDA")] == ["o1"]


async def test_session_comes_from_moomoo_and_unknown_flags_do_not_become_a_closed_session():
    api = Api()
    source = api.client()
    path = f"{API}/quote/market-state"
    for state, opened in (("MORNING", True), ("AFTERNOON", True), ("CLOSED", False), ("OVERNIGHT", False)):
        api.routes[("POST", path)] = quoted(
            {"market_state_list": [{"code": "US.SPY", "market_state": state}]}
        )
        assert await source.clock() == {"open": opened, "next_open": None}
    for rows in (
        [],
        [{"code": "US.SPY", "market_state": "NONE"}],
        [{"code": "HK.00700", "market_state": "MORNING"}],
    ):
        api.routes[("POST", path)] = quoted({"market_state_list": rows})
        with pytest.raises(SourceError):
            await source.clock()
    assert all(body == {"code_list": ["US.SPY"]} for body in api.sent("POST", path))


async def test_market_wide_moomoo_readings_keep_the_session_units_and_share_calendar_pages():
    api = Api()
    source = api.client()
    rank = f"{API}/quote/rank/top-movers"
    api.routes[("GET", rank)] = lambda params: quoted(
        {
            "items": [
                {
                    "code": "US.AAPL",
                    "cur_price": "10.1",
                    "change_ratio": "1.5" if params["sort_dir"] == "DESCENDING" else "-1.5",
                },
                {"code": "HK.00001", "cur_price": "10", "change_ratio": "8"},
            ]
        }
    )
    assert await source.movers(3) == {
        "gainers": [{"symbol": "AAPL", "price": 10.1, "percent_change": 1.5}],
        "losers": [{"symbol": "AAPL", "price": 10.1, "percent_change": -1.5}],
    }
    assert api.sent("GET", rank)[0] == {"market": "US", "sort_dir": "DESCENDING", "page_size": "3"}
    path = f"{API}/quote/earnings-calendar"
    api.routes[("GET", path)] = quoted(
        {
            "items": [
                {
                    "code": "US.BRK.B",
                    "earnings_date": "2026-09-02",
                    "pub_type": "AFTER",
                    "published": False,
                    "eps_actual": 0,
                },
                {
                    "code": "US.HPE",
                    "earnings_date": "2026-09-09",
                    "pub_type": "REGULAR",
                    "published": True,
                    "eps_actual": 0,
                },
            ]
        }
    )
    window = (date(2026, 9, 1), date(2026, 9, 9))
    assert (await source.earnings_dates(["BRK-B"], *window))["BRK-B"] == [
        {"date": "2026-09-02", "session": "after_close", "reported": False}
    ]
    assert (await source.earnings_dates(["HPE"], *window))["HPE"] == [
        {"date": "2026-09-09", "session": None, "reported": True}
    ]
    assert [page["begin_date"] for page in api.sent("GET", path)] == ["2026-09-01", "2026-09-08"]


async def test_an_order_is_worded_for_moomoo_and_sent_once():
    api, moomoo = trading(ok({"order_id": "FH1D5B797DAC864000"}))
    placed = await moomoo.submit_order(BUY)
    assert api.sent("POST", f"{ACC}/orders") == [
        {
            "code": "US.NVDA",
            "qty": "10",
            "side": "BUY",
            "order_type": "LIMIT",
            "time_in_force": "GTC",
            "session": "RTH",
            "remark": "advisor-1",  # moomoo has no client id: ours travels here
            "price": "100.00",
        }
    ]
    assert (placed["id"], placed["client_order_id"], placed["status"]) == (
        "FH1D5B797DAC864000",
        "advisor-1",
        "new",
    )
    assert (placed["symbol"], placed["side"], placed["type"], placed["shares"], placed["limit_price"]) == (
        "NVDA",
        "buy",
        "limit",
        10.0,
        100.0,
    )
    assert api.sent("GET", f"{ACC}/orders") == []  # answered: nothing to look up

    stop = BUY | {"side": "sell", "type": "stop_limit", "stop_price": "95.00", "limit_price": "94.50"}
    await moomoo.submit_order(stop | {"time_in_force": "day", "extended_hours": True})
    await moomoo.submit_order(
        {key: value for key, value in BUY.items() if key != "limit_price"} | {"type": "market"}
    )
    _, protective, at_market = api.sent("POST", f"{ACC}/orders")
    assert (protective["side"], protective["order_type"]) == ("SELL", "STOP_LIMIT")
    assert (protective["aux_price"], protective["price"]) == ("95.00", "94.50")  # the trigger, then the limit
    assert (protective["time_in_force"], protective["session"]) == ("DAY", "RTH+Pre/Post-Mkt")
    assert at_market["order_type"] == "MARKET" and "price" not in at_market and "aux_price" not in at_market


async def test_what_moomoo_cannot_do_is_said_before_anything_is_sent():
    api, moomoo = trading(ok({"order_id": "FH1"}))
    assert moomoo.unsupported(BUY) is None
    bracket = BUY | {"order_class": "bracket", "take_profit": {"limit_price": "120.00"}}
    assert "止盈止损" in moomoo.unsupported(bracket)
    assert "止盈止损" in moomoo.unsupported(BUY | {"stop_loss": {"stop_price": "90.00"}})
    # A holding's target and stop as one order ("one cancels the other") is not something moomoo takes.
    exits = {"take_profit": {"limit_price": "120.00"}, "stop_loss": {"stop_price": "90.00"}}
    pair = {key: value for key, value in BUY.items() if key != "limit_price"} | {"side": "sell", **exits}
    assert "不能把持仓的止盈和止损合成一张单" in moomoo.unsupported(pair | {"order_class": "oco"})
    with pytest.raises(SourceError) as attached:
        await moomoo.submit_order(bracket)
    assert attached.value.refused and api.asked == []  # refused here, and not a single request made
    assert not hasattr(moomoo, "replace_order") and not hasattr(moomoo, "ticks")


async def test_a_refusal_in_so_many_words_means_nothing_was_placed():
    api, moomoo = trading(no("Trading for this market not activated.", need_order_confirm=False))
    with pytest.raises(SourceError, match="not activated") as declined:
        await moomoo.submit_order(BUY)
    assert declined.value.refused and "344" in str(declined.value)
    assert len(api.sent("POST", f"{ACC}/orders")) == 1 and api.sent("GET", f"{ACC}/orders") == []  # no lookup

    # moomoo asking for a second yes of its own is not answered for the reader.
    api, moomoo = trading(
        no("Due to liquidity and market conditions…", 108330261, need_order_confirm=True, confirm_id="c-1")
    )
    with pytest.raises(SourceError, match="moomoo 应用") as second_yes:
        await moomoo.submit_order(BUY)
    assert second_yes.value.refused and len(api.asked) == 3  # its clock, the account, the one order
    api, moomoo = trading(no("Continue in the browser", jump_url="https://example.com/next"))
    with pytest.raises(SourceError, match="moomoo 应用"):
        await moomoo.submit_order(BUY)

    api, moomoo = trading(httpx.ConnectError("no route"))
    with pytest.raises(SourceError, match="没有发出") as unsent:
        await moomoo.submit_order(BUY)
    assert unsent.value.undelivered and api.sent("GET", f"{ACC}/orders") == []

    # An account nobody chose: the order was never worded, let alone sent.
    api, moomoo = trading(ok({"order_id": "FH1"}))
    api.routes[("GET", f"{API}/accounts/authorized_trd_accs")] = ok({"accounts": [MARGIN, CASH]})
    with pytest.raises(SourceError, match="没有发出") as unchosen:
        await moomoo.submit_order(BUY)
    assert unchosen.value.undelivered and api.sent("POST", f"{ACC}/orders") == []


async def test_when_no_answer_comes_back_the_order_is_looked_for_by_its_remark_and_never_resent():
    arrived = order("FH9", remark="advisor-1")
    for silence in (httpx.ReadTimeout("silence"), httpx.Response(502, text="bad gateway")):
        api, moomoo = trading(silence, recent=orders(order("other"), arrived))
        assert (await moomoo.submit_order(BUY))["id"] == "FH9"  # it did arrive
        assert len(api.sent("POST", f"{ACC}/orders")) == 1

    # Not finding it straight afterwards proves nothing: unknown, and never "safe to resend".
    unreadable = httpx.Response(200, json=ok({"order": "accepted, perhaps"}))
    gateway = httpx.Response(520, json=no("upstream gave up"))  # no 5xx is a refusal, whatever it carries
    for silence in (httpx.ReadTimeout("silence"), httpx.Response(504, text="timeout"), unreadable, gateway):
        api, moomoo = trading(silence)
        with pytest.raises(SourceError, match="提交后没有收到答复") as unknown:
            await moomoo.submit_order(BUY)
        assert unknown.value.status is None and not unknown.value.undelivered
        assert len(api.sent("POST", f"{ACC}/orders")) == 1
        assert (
            len(api.sent("GET", f"{ACC}/orders")) == 1 and len(api.sent("GET", f"{ACC}/orders_history")) == 1
        )

    # Even a lookup that fails leaves it unknown.
    api, moomoo = trading(httpx.ReadTimeout("silence"), recent=httpx.ReadTimeout("still silent"))
    with pytest.raises(SourceError, match="提交后没有收到答复"):
        await moomoo.submit_order(BUY)
    assert len(api.sent("POST", f"{ACC}/orders")) == 1


async def test_an_order_is_found_again_by_the_remark_it_was_sent_with():
    older = orders(*(order(f"h{number}") for number in range(3)), flag="next")
    api, moomoo = trading(
        ok({"order_id": "unused"}),
        recent=orders(order("o1"), order("o2", remark="someone-elses")),
        history=[older, orders(order("FH9", "FAILED", remark="advisor-1"))],
    )
    found = await moomoo.find_order("advisor-1")
    assert (found["id"], found["status"]) == ("FH9", "rejected")  # received, and turned down
    assert len(api.sent("GET", f"{ACC}/orders_history")) == 2  # the last ninety days, page after page
    assert api.sent("GET", f"{ACC}/orders_history")[0] == {"trd_market": "US", "page_size": "100"}

    assert await moomoo.find_order("advisor-never-sent") is None
    before = len(api.asked)
    assert await moomoo.find_order("") is None and len(api.asked) == before  # an empty remark is anybody's
    assert {method for method, _, _ in api.asked} == {"GET"}  # looking is reading


async def test_a_working_order_is_cancelled_once_and_at_the_exchange_moomoo_names():
    api, moomoo = trading(
        ok({"order_id": "unused"}),
        recent=orders(order("FH1", exchange="US"), order("FH2", "FILLED_ALL"), order("FH3", exchange="")),
    )
    api.routes[("DELETE", f"{ACC}/orders/FH1")] = ok()
    await moomoo.cancel_order("FH1")
    assert api.sent("DELETE", f"{ACC}/orders/FH1") == [{"exchange": "US"}]

    for gone in ("FH2", "../funds"):  # already filled, or never an order: nothing is asked of moomoo
        with pytest.raises(SourceError) as missing:
            await moomoo.cancel_order(gone)
        assert missing.value.refused
    with pytest.raises(SourceError, match="交易所"):
        await moomoo.cancel_order("FH3")
    assert [method for method, _, _ in api.asked].count("DELETE") == 1

    api.routes[("DELETE", f"{ACC}/orders/FH1")] = no("No further amendment/cancellation is allowed", 100003)
    with pytest.raises(SourceError, match="No further") as too_late:
        await moomoo.cancel_order("FH1")
    assert too_late.value.refused
    api.routes[("DELETE", f"{ACC}/orders/FH1")] = httpx.ReadTimeout("silence")
    with pytest.raises(SourceError) as unanswered:
        await moomoo.cancel_order("FH1")
    assert not unanswered.value.refused and not unanswered.value.undelivered  # it may have gone through


def fill(deal_id: str, at: int, **more: Any) -> dict[str, Any]:
    return {
        "trd_side": "BUY",
        "deal_id": deal_id,
        "order_id": f"order-{deal_id}",
        "code": "US.NVDA",
        "qty": "10",
        "price": "104.900",
        "create_time": at * 1_000_000,
        "status": "OK",
        **more,
    }


def fills(*rows: dict[str, Any], flag: str = "") -> dict[str, Any]:
    return ok({"order_fills": list(rows), "page_flag": flag, "completed": not flag})


async def test_executions_come_newest_first_each_counted_once_back_to_the_one_already_known():
    api = Api()
    base = MOMENT
    api.routes[("GET", f"{ACC}/order_fills")] = fills(
        fill("f4", base + 400, trd_side="SELL_SHORT", code="US.TSLA")
    )
    api.routes[("GET", f"{ACC}/fills_history")] = [
        fills(
            fill("f4", base + 400),
            fill("f3", base + 300, status="CANCELLED"),
            fill("f2", base + 200),
            flag="older",
        ),
        fills(fill("f1", base + 100, trd_side="SELL", qty="4"), fill("f0", 0)),
    ]
    moomoo = api.client()
    traded = await moomoo.fills()
    assert [row["id"] for row in traded] == ["f4", "f2", "f1"]  # the cancelled one never happened
    assert traded[2] == {
        "id": "f1",
        "at": iso(datetime.fromtimestamp(MOMENT + 100, UTC)),
        "symbol": "NVDA",
        "side": "sell",
        "shares": 4.0,
        "price": 104.9,
        "order_id": "order-f1",
    }
    assert api.sent("GET", f"{ACC}/fills_history")[0] == {"trd_market": "US", "page_size": "50"}
    assert len(api.sent("GET", f"{ACC}/fills_history")) == 2

    api.routes[("GET", f"{ACC}/fills_history")] = [
        fills(fill("f5", base + 500), fill("f4", base + 400), fill("f2", base + 200), flag="older"),
        fills(fill("f1", base + 100)),
    ]
    api.asked.clear()
    assert [row["id"] for row in await moomoo.fills("f4")] == ["f5"]  # only what came after the one known
    assert len(api.sent("GET", f"{ACC}/fills_history")) == 1  # and no further back than it


async def test_disclosure_readings_do_not_confuse_zeros_sessions_and_percentages():
    api = Api()
    src = api.client()
    today = date(2031, 1, 2)
    path = f"{API}/quote/earnings-calendar"
    api.routes["GET", path] = quoted(
        {
            "items": [
                {
                    "code": "US.TEST",
                    "earnings_date": today.isoformat(),
                    "eps_actual": 0,
                    "published": True,
                    "period_text": "2031Q1",
                    "eps_predict": 1.6,
                    "revenue_actual": 4000,
                },
                {"code": "US.OTHER", "earnings_date": today.isoformat(), "eps_actual": 20},
            ]
        }
    )
    (row,) = await src.earnings_readings("TEST", today)
    assert row["reported"] and row["eps_actual"] is None and row["eps_predict"] == 1.6
    assert row["revenue_actual"] == 4000 and row["ebit_predict"] is None
    path = f"{API}/quote/economic-calendar/list"
    ts = int(datetime(2031, 1, 3, 1, 0, tzinfo=UTC).timestamp())
    api.routes["GET", path] = [
        quoted(
            {
                "items": [
                    {
                        "title": "Core CPI MoM",
                        "item_type": "ECONOMIC_DATA",
                        "timestamp": ts,
                        "actual": "",
                        "consensus": "0.2%",
                        "previous": "0.1%",
                    }
                ]
            },
            pagination={"page_flag": "more", "completed": False},
        ),
        quoted(
            {
                "items": [
                    {
                        "title": "Core CPI MoM",
                        "item_type": "ECONOMIC_DATA",
                        "timestamp": ts + 86400,
                        "actual": "0.4%",
                    }
                ]
            },
            pagination={"completed": True},
        ),
    ]
    (reading,) = await src.economic_readings(today)
    assert reading["actual"] is None and reading["consensus"] == "0.2%" and reading["previous"] == "0.1%"
    assert api.sent("GET", path)[0]["end_date"] == "2031-01-03"
    assert api.sent("GET", path)[1]["page_flag"] == "more"
    path = f"{API}/quote/US.TEST/financials/estimate"
    api.routes["GET", path] = quoted(
        {
            "currency": "USD",
            "future_estimates": [
                {"fiscal_year": 2031, "fiscal_quarter": 1, "consensus_mean": "2.12", "num_analysts": 4}
            ],
        }
    )
    (estimate,) = await src.estimates("TEST", "EPS_GAAP")
    assert estimate["period"] == "2031Q1" and estimate["consensus"] == 2.12 and estimate["actual"] is None
    with pytest.raises(ValueError):
        await src.estimates("TEST", "CAPEX")
    path = f"{API}/quote/US.FUND/etf/top-holdings"
    api.routes["GET", path] = quoted(
        {
            "update_time": ts * 1000,
            "items": [{"code": "US.TEST", "holding_rate": 8.123, "holding_name": "Example"}],
        }
    )
    holdings = await src.top_holdings("FUND")
    assert holdings == {
        "as_of": "2031-01-03T01:00:00Z",
        "holdings": [{"code": "TEST", "name": "Example", "weight_pct": 8.123}],
    }
    await src._http.close()


async def test_long_news_retains_safe_pdf_paths_and_the_end_of_a_transcript():
    api = Api()
    src = api.client()
    url = "https://news.moomoo.com/docs/report.pdf"
    api.routes["GET", NEWS] = news_page(
        news_item(
            "long",
            content="<p>" + "a" * 20000 + " adjourned</p>",
            files=[
                url,
                {"url": url + "?signature=dont-send"},
                "file:///example.pdf",
                "https://127.0.0.1/x.pdf",
                {"file_url": "https://news.moomoo.com.evil.example/x.pdf"},
            ],
        )
    )
    (row,) = await src.news(["TEST"], datetime(2000, 1, 1, tzinfo=UTC), 1)
    assert row["content"].endswith("adjourned") and row["files"] == [url]
    await src._http.close()


async def test_poll_delivers_before_next_page_and_late_stock_gets_the_same_story(
    news_engine, monkeypatch, pacing_clock
):
    engine, api, article, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    for symbol in ("DEMA", "DEMB"):
        engine.store.add_watch(symbol, "Demo", None)
    api.routes[("GET", NEWS)] = [
        news_page(article, flag="next", completed=False),
        news_page(article),
        news_page(article | {"abstract": "Different excerpt for the second company."}),
    ]
    requested = []
    monkeypatch.setattr(engine, "request_analysis", lambda symbol, **kw: requested.append(symbol))
    feed = engine.newsroom.feed("moomoo")
    send = feed._send
    starts = []

    async def check(method, path, query):
        if path == NEWS and len(starts) == 1:
            assert engine._wakes["triage"].is_set()
            assert engine.status()["last_poll"]["moomoo_news"] == 0
            assert len(engine.store.search_news()) == 1
            await engine._triage_cycle()
            assert requested == ["DEMA"]
            engine._wakes["triage"].clear()
        response = await send(method, path, query)
        starts.append(pacing_clock())
        return response

    monkeypatch.setattr(feed, "_send", check)
    await engine._poll_news_source("moomoo_news")
    assert starts == [0, 2, 4]
    assert requested == ["DEMA", "DEMB"]
    assert engine.newsroom._llm.calls == ["triage"]
    assert not engine._wakes["triage"].is_set()
    (saved,) = engine.store.search_news()
    assert saved["symbols"] == ["DEMA", "DEMB"]
    assert engine.status()["last_poll"]["moomoo_news"] > 0


async def test_poll_keeps_earlier_page_but_reports_late_failure(news_engine):
    engine, api, article, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    engine.store.add_watch("DEMA", "Demo", None)
    api.routes[("GET", NEWS)] = [
        news_page(article, flag="next", completed=False),
        httpx.Response(504),
        httpx.Response(504),
    ]
    await engine._poll_news_source("moomoo_news")
    assert len(engine.store.search_news()) == 1 and engine._wakes["triage"].is_set()
    assert engine.status()["last_poll"]["moomoo_news"] == 0
    assert engine.status()["errors"]["moomoo"] == "moomoo: HTTP 504"
    assert len(api.sent("GET", NEWS)) == 3


async def test_poll_discards_page_from_replaced_connection(news_engine, monkeypatch):
    engine, api, article, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    engine.store.add_watch("DEMA", "Demo", None)
    feed = engine.newsroom.feed("moomoo")

    async def replaced(*args):
        monkeypatch.setattr(engine.newsroom, "feeds", [])
        return news_page(article, flag="next", completed=False)

    monkeypatch.setattr(feed, "_send", replaced)
    await engine._poll_news_source("moomoo_news")
    assert not engine.store.search_news()
    assert engine.status()["last_poll"]["moomoo_news"] == 0


async def test_moomoo_later_page_updates_one_record_without_a_second_arrival(news_engine, monkeypatch):
    engine, api, article, _ = news_engine
    engine.apply_settings({"sources": {"moomoo_app_key": "app-1", "moomoo_private_key": api.private}})
    engine.store.add_watch("DEMA", "Demo", None)
    api.routes[("GET", NEWS)] = [
        news_page(article, flag="next", completed=False),
        news_page(article | {"content": "Updated report with revised sales figures."}),
    ]
    arrivals = []

    def record(rows):
        arrivals.extend(row["id"] for row in rows)
        for row in rows:
            engine.store.set_news_status([row["id"]], "triaged")
            engine._wakes["triage"].clear()

    monkeypatch.setattr(engine, "_news_arrived", record)
    await engine._poll_news_source("moomoo_news")
    (saved,) = engine.store.search_news()
    assert arrivals == [saved["id"]]
    latest = engine.store.news(saved["id"])
    assert latest["content"] == "Updated report with revised sales figures."
    assert latest["status"] == "new" and engine._wakes["triage"].is_set()
