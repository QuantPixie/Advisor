"""TradeStation OAuth and v3 REST snapshots, checked against official docs on 2026-12-11.

No real grant was used. Quote snapshots lack a consolidated realtime guarantee. The option
chain and spread quotes are streams. Entitlements and any custom rate limits are set by the key.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from .. import wording
from ..store import Store
from ..util import MARKET_TZ, finite, iso, market_day, pct_change, utcnow
from . import Http, SourceError
from .market_rest import aggregate
from .restmarket import (
    RequestBudget,
    check_quote,
    expect,
    first_day,
    first_moment,
    moment,
    ohlcv,
    positive,
    records,
    symbol_reads,
    token,
)

SOURCE = "tradestation"
LABEL = "TradeStation"
BASE = {"live": "https://api.tradestation.com", "sim": "https://sim-api.tradestation.com"}
SIGNIN = "https://signin.tradestation.com"
WANT_LOGIN = "请先在设置里登录 TradeStation 并授权"
INVALID = "TradeStation 返回的数据不完整，无法核对"
GRANT_CHANGED = "TradeStation 授权或账户已变更，请重新核对"
PASTE = "请粘贴 TradeStation 跳转后的完整地址"
FIELDS = ("app_key", "app_secret", "callback", "account_tail", "environment")
SCOPES = {"market": "MarketData", "broker": "ReadAccount Trade"}
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,14}")
MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 30, "4h": 30}
UNITS = {"1d": "Daily", "1w": "Weekly", "1mo": "Monthly"}
RATE = {
    "accounts": 320,
    "balances": 320,
    "positions": 320,
    "orders": 320,
    "bars": 500,
    "quotes": 500,
    "bar_stream": 500,
}


def fail(message: str = INVALID, status: int | None = None) -> SourceError:
    return SourceError(SOURCE, wording.say(message), status)


def payload(response: httpx.Response) -> dict[str, Any]:
    try:
        return expect(response.json(), dict, SOURCE)
    except ValueError as error:
        raise fail() from error


def _callback(url: str) -> tuple[str, str, int, str]:
    address = urlsplit(url)
    port = address.port
    loopback = address.hostname == "localhost" and port in (None, 80, 3000, 3001, 8080, 31022)
    if (
        address.fragment
        or not address.hostname
        or address.username is not None
        or (address.scheme != "https" and not (address.scheme == "http" and loopback))
    ):
        raise ValueError("invalid callback")
    return (
        address.scheme,
        address.hostname,
        port or (443 if address.scheme == "https" else 80),
        address.path or "/",
    )


class TradeStationLogin:
    """Authorize each role independently. Settings returns status and keeps tokens server-side."""

    def __init__(self, http: Http, store: Store, role: str) -> None:
        self._http, self._store, self._role = http, store, role
        self._section = f"{SOURCE}_{role}"
        self._kept: dict[str, Any] = store.load_settings().get(self._section) or {}
        self._pending: tuple[str, float, dict[str, str]] | None = None
        self._lock = asyncio.Lock()
        self._epoch = 0
        self._limits = {key: RequestBudget(SOURCE, (300, limit)) for key, limit in RATE.items()}

    @property
    def configured(self) -> bool:
        return bool(self._kept.get("app_key"))

    @property
    def grant(self) -> str | None:
        return self._kept.get("grant") if self._kept.get("refresh_token") else None

    @property
    def account_tail(self) -> str:
        return self._kept.get("account_tail", "")

    @property
    def environment(self) -> str:
        return self._kept.get("environment", "sim")

    def status(self) -> dict[str, Any]:
        return {
            "connected": bool(self.grant),
            "configured": self.configured,
            "reauthorize": self.configured and not self.grant,
            "environment": self.environment,
        }

    def _keep(self, data: dict[str, Any]) -> None:
        self._store.save_settings(self._section, data)
        self._kept = data

    def disconnect(self) -> None:
        self._epoch += 1
        self._pending = None
        self._keep({})

    def begin(self, fields: dict[str, Any]) -> str:
        if any(
            key not in FIELDS or not isinstance(val, str) or len(val) > 2048 for key, val in fields.items()
        ):
            raise fail("TradeStation 登录资料格式不正确", 400)
        if not fields and self.configured:
            fields = {key: self._kept[key] for key in FIELDS}
        given = {key: fields.get(key, "").strip() for key in FIELDS}
        given["environment"] = given["environment"] or "sim"
        if given["environment"] not in BASE:
            raise fail("TradeStation 账户环境只能选模拟盘或实盘", 400)
        try:
            token(given["app_key"])
            token(given["app_secret"])
        except ValueError:
            raise fail("请填写 TradeStation 的 API Key 和 Secret", 400) from None
        try:
            _callback(given["callback"])
            if urlsplit(given["callback"]).query:
                raise ValueError("query")
        except ValueError:
            raise fail("请填写已注册的 TradeStation 回调地址，地址不要带查询参数或片段", 400) from None
        if given["account_tail"] and not re.fullmatch(r"[0-9]{4}", given["account_tail"]):
            raise fail("账户尾号必须是四位数字", 400)
        nonce = secrets.token_urlsafe(32)
        self._pending = (nonce, time.monotonic() + 600, given)
        return (
            SIGNIN
            + "/authorize?"
            + urlencode(
                {
                    "response_type": "code",
                    "client_id": given["app_key"],
                    "audience": BASE["live"],
                    "redirect_uri": given["callback"],
                    "scope": "openid offline_access " + SCOPES[self._role],
                    "state": nonce,
                }
            )
        )

    async def finish(self, returned: str) -> None:
        if len(returned) > 8192:
            raise fail(PASTE, 400)
        pending = self._pending
        try:
            args = parse_qs(urlsplit(returned.strip()).query, max_num_fields=16)
            valid = (
                pending is not None
                and time.monotonic() < pending[1]
                and _callback(returned.strip()) == _callback(pending[2]["callback"])
                and len(args.get("state", ())) == 1
                and hmac.compare_digest(args["state"][0].encode(), pending[0].encode())
            )
        except ValueError:
            valid = False
        if not valid or pending is None:
            raise fail("返回地址与本次 TradeStation 登录不符，请重新打开授权页", 400)
        self._pending = None
        code = args.get("code", [])
        if len(code) != 1 or "error" in args:
            raise fail("TradeStation 未返回授权码，请重新登录并授权", 400)
        fields = pending[2]
        async with self._lock:
            epoch = self._epoch
            updated = await self._exchange(
                fields, grant_type="authorization_code", code=code[0], redirect_uri=fields["callback"]
            )
            if epoch != self._epoch:
                raise fail(WANT_LOGIN, 409)
            if not updated.get("refresh_token"):
                raise fail()
            self._epoch += 1
            self._keep(fields | updated | {"grant": secrets.token_hex(16)})

    async def _exchange(self, fields: dict[str, Any], **data: str) -> dict[str, Any]:
        response = await self._http.request(
            "POST",
            SIGNIN + "/oauth/token",
            source=SOURCE,
            attempts=1,
            return_statuses=(429,),
            follow_redirects=False,
            data=data | {"client_id": fields["app_key"], "client_secret": fields["app_secret"]},
        )
        if response.status_code in (400, 401, 403):
            raise fail("TradeStation 拒绝了授权，请检查应用凭证并重新授权", 401)
        if not response.is_success:
            raise SourceError(SOURCE, f"HTTP {response.status_code}", response.status_code)
        reply = payload(response)
        access, refresh = reply.get("access_token"), reply.get("refresh_token")
        lifetime = positive(reply.get("expires_in"))
        if not _valid_token(access) or not lifetime or (refresh is not None and not _valid_token(refresh)):
            raise fail()
        result = {"access_token": access, "access_until": time.time() + min(lifetime, 1200)}
        if refresh:
            result["refresh_token"] = refresh
        return result

    def require(self, grant: str) -> None:
        if not self.grant or grant != self.grant:
            raise fail(GRANT_CHANGED, 409)

    def bind_account(self, grant: str, identity: str) -> None:
        self.require(grant)
        prior = self._kept.get("account_id")
        if prior is None:
            self._keep(self._kept | {"account_id": identity})
        elif prior != identity:
            raise fail(GRANT_CHANGED, 409)

    async def _access(self, grant: str, refused: str = "") -> str:
        async with self._lock:
            self.require(grant)
            access = self._kept["access_token"]
            if access != refused and self._kept["access_until"] > time.time() + 45:
                return access
            try:
                updated = await self._exchange(
                    self._kept, grant_type="refresh_token", refresh_token=self._kept["refresh_token"]
                )
            except SourceError as error:
                self.require(grant)
                if error.status == 401:
                    self._keep({key: self._kept[key] for key in FIELDS})
                raise
            self.require(grant)
            self._keep(self._kept | updated)
            return updated["access_token"]

    async def request(
        self,
        grant: str,
        method: str,
        path: str,
        *,
        group: str = "",
        before_write: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            access = await self._access(grant)
            self.require(grant)
        except SourceError as error:
            if before_write is None:
                raise
            raise SourceError(
                SOURCE, str(error).removeprefix(f"{SOURCE}: "), error.status, undelivered=True
            ) from error
        if before_write is not None:
            before_write()
        response = await self._send(access, method, path, group, **kwargs)
        if response.status_code == 401 and method == "GET":
            renewed = await self._access(grant, access)
            self.require(grant)
            response = await self._send(renewed, method, path, group, **kwargs)
        self.require(grant)
        if not response.is_success:
            raise SourceError(SOURCE, f"HTTP {response.status_code}", response.status_code)
        return response

    async def _send(self, access: str, method: str, path: str, group: str, **kwargs: Any) -> httpx.Response:
        if group:
            self._limits[group].spend()
        return await self._http.request(
            method,
            BASE[self.environment] + "/v3" + path,
            source=SOURCE,
            attempts=1,
            follow_redirects=False,
            return_statuses=(429,),
            headers={"Authorization": "Bearer " + access, "Accept": "application/json"},
            **kwargs,
        )

    async def minute_updates(self, grant: str, symbol: str) -> AsyncIterator[dict[str, Any] | None]:
        """One minute stream per symbol. Chunk boundaries need not match JSON boundaries.
        https://api.tradestation.com/docs/fundamentals/http-streaming/
        """
        if self._role != "market" or not SYMBOL.fullmatch(symbol):
            raise fail(INVALID, 400)
        path = "/marketdata/stream/barcharts/" + quote(symbol, safe="")
        async with aclosing(
            self._stream(grant, path, "bar_stream", {"unit": "minute", "interval": 1})
        ) as stream:
            async for row in stream:
                if row is None or row.get("IsRealtime") is True:
                    yield row

    async def order_updates(self, grant: str, account: str) -> AsyncIterator[dict[str, Any] | None]:
        """Only changes after the initial v3 snapshot can wake an account refresh."""
        if self._role != "broker" or not re.fullmatch(r"[0-9]{4,22}", account):
            raise fail(INVALID, 400)
        path = f"/brokerage/stream/accounts/{account}/orders"
        live = False
        async with aclosing(self._stream(grant, path, "orders")) as stream:
            async for row in stream:
                if row is None or row.get("StreamStatus") == "EndSnapshot":
                    live = row is not None
                    yield None
                elif live and row.get("AccountID") == account and row.get("OrderID"):
                    yield row

    async def _stream(
        self, grant: str, path: str, group: str, params: dict[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any] | None]:
        refused = ""
        decoder = json.JSONDecoder()
        for attempt in range(2):
            access = await self._access(grant, refused)
            self.require(grant)
            self._limits[group].spend()
            url = BASE[self.environment] + "/v3" + path
            async with self._http.stream_get(
                url,
                source=SOURCE,
                headers={"Authorization": "Bearer " + access},
                params=params or {},
            ) as response:
                if response.status_code == 401 and not attempt:
                    refused = access
                    continue
                if response.status_code != 200:
                    raise SourceError(SOURCE, f"HTTP {response.status_code}", response.status_code)
                yield None  # HTTP success, distinct from a first live record
                pending = ""
                async for text in response.aiter_text():
                    self.require(grant)
                    pending = (pending + text).lstrip()
                    while pending:
                        try:
                            row, end = decoder.raw_decode(pending)
                        except ValueError:
                            if len(pending) > 65536:
                                raise fail() from None
                            break
                        pending = pending[end:].lstrip()
                        if not isinstance(row, dict) or row.get("Error"):
                            raise fail()
                        if row.get("StreamStatus") == "GoAway":
                            return
                        yield row
                return

    async def get(self, grant: str, path: str, group: str, **params: Any) -> dict[str, Any]:
        return payload(await self.request(grant, "GET", path, group=group, params=params))


def _valid_token(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value) and value.isascii() and all("!" <= ch <= "~" for ch in value)
    )


class TradeStationMarket:
    name = SOURCE
    label = LABEL
    execution_quotes = False

    def __init__(self, login: TradeStationLogin, grant: str) -> None:
        self._login, self._grant = login, grant
        self.series_tag = ":" + login.environment

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": LABEL, "options": "—"}

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), SOURCE)

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        found = {}
        requested = list(dict.fromkeys(symbol for symbol in symbols if SYMBOL.fullmatch(symbol)))
        for start in range(0, len(requested), 100):
            batch = requested[start : start + 100]
            reply = await self._login.get(self._grant, "/marketdata/quotes/" + ",".join(batch), "quotes")
            for row in records(reply.get("Quotes", []), SOURCE):
                symbol = row.get("Symbol")
                last, traded = positive(row.get("Last")), moment(row.get("TradeTime"))
                if symbol not in batch or last is None or traded is None:
                    continue
                prev = positive(row.get("PreviousClose"))
                found[symbol] = {
                    "price": last,
                    "prev_close": prev,
                    "change_pct": pct_change(last, prev),
                    "day_volume": finite(row.get("Volume")),
                    "bid": positive(row.get("Bid")),
                    "ask": positive(row.get("Ask")),
                    "as_of": iso(traded),
                }
        return found

    async def chart_updates(self, symbol: str) -> AsyncIterator[dict[str, Any] | None]:
        """Use only the current grant's live bars, never historical snapshots or a broker token."""
        async with aclosing(self._login.minute_updates(self._grant, symbol)) as stream:
            async for row in stream:
                yield row

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        if not SYMBOL.fullmatch(symbol):
            return []
        minutes = MINUTES.get(interval)
        first, last = first_moment(start), utcnow()
        if first >= last:
            return []
        path = "/marketdata/barcharts/" + quote(symbol, safe="")
        params = {"interval": minutes or 1, "unit": "Minute" if minutes else UNITS[interval]}
        found = {}
        cursor = first
        # At most 57,600 bars and three years per minute-bar date range.
        span = min(timedelta(minutes=57599 * minutes), timedelta(days=730)) if minutes else last - first
        while cursor < last:
            end = min(cursor + span, last)
            reply = await self._login.get(
                self._grant, path, "bars", firstdate=iso(cursor), lastdate=iso(end), **params
            )
            for row in records(reply.get("Bars"), SOURCE):
                stamp = moment(row.get("TimeStamp"))
                values = ohlcv([row.get(key) for key in ("Open", "High", "Low", "Close", "TotalVolume")])
                if stamp is None or values is None:
                    continue
                if minutes:
                    # Bar timestamps are interval ends. Chart rows are keyed by the beginning.
                    key = int((stamp - timedelta(minutes=minutes)).timestamp())
                    if key < first.timestamp():
                        continue
                else:
                    day = market_day(stamp)
                    if day < first_day(start):
                        continue
                    if interval == "1w":
                        day -= timedelta(days=day.weekday())
                    elif interval == "1mo":
                        day = day.replace(day=1)
                    key = day.isoformat()
                found[key] = [key, *values]
            cursor = end
        ordered = [found[key] for key in sorted(found)]
        if interval not in ("1h", "4h"):
            return ordered
        seconds = 3600 if interval == "1h" else 14400

        def bucket(epoch: int) -> int:
            local = datetime.fromtimestamp(epoch, MARKET_TZ)
            midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
            return int(midnight.timestamp()) + int((local - midnight).total_seconds()) // seconds * seconds

        return aggregate(ordered, bucket)

    async def bars(self, symbols: list[str], start: date | datetime, interval: str) -> dict[str, list]:
        if interval not in MINUTES and interval not in UNITS:
            raise fail("这个行情源不支持所选 K 线周期", 422)
        return await symbol_reads(symbols, lambda symbol: self._bars(symbol, start, interval), [])

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list]:
        return await self.bars(symbols, start, "1d")
