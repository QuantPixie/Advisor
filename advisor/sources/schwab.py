"""Schwab Trader API Individual OAuth and REST market data.

The official Developer Portal lists Market Data Production and Accounts and Trading Production.
Its protected schema pages could not be read anonymously on 2026-12-11. Request and response
shapes were cross-checked against public API client references; this has not used a real grant.
"""

from __future__ import annotations

import asyncio
import hmac
import re
import secrets
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .. import wording
from ..store import Store
from ..util import MARKET_TZ, finite, iso, market_day, pct_change, utcnow
from . import Http, SourceError, analysis_answer, analysis_contract
from .market_rest import aggregate, bar, dated, positive, timestamp
from .restmarket import check_quote, expect, first_day, first_moment, records, symbol_reads

SOURCE = "schwab"
LABEL = "Charles Schwab"
BASE = "https://api.schwabapi.com"
MARKET = "/marketdata/v1"
TOKEN = f"{BASE}/v1/oauth/token"
AUTHORIZE = f"{BASE}/v1/oauth/authorize"
PENDING_FOR = 600.0
RENEW_EARLY = 45.0
ACCESS_FOR = 1800.0
REFRESH_FOR = 7 * 86400.0
WANT_LOGIN = "请先在设置里登录 Charles Schwab 并授权"
LOGIN_EXPIRED = "Charles Schwab 登录已失效。刷新令牌最长有效 7 天，请重新登录并授权"
INVALID_REPLY = "Charles Schwab 返回的数据不完整，无法核对"
CONTRACT = re.compile(r"^([A-Z0-9.\-]{1,6})(\d{6})([CP])(\d{8})$")
INTRADAY = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 30, "4h": 30}


def _refuse(message: str, status: int | None = None) -> SourceError:
    return SourceError(SOURCE, wording.say(message), status)


def _callback(url: str) -> tuple[str, str, int, str]:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("invalid callback")
    return parsed.scheme, parsed.hostname, parsed.port or 443, parsed.path or "/"


def _ms(value: Any) -> datetime | None:
    millis = positive(value)
    return timestamp(millis / 1000) if millis is not None else None


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as error:
        raise _refuse(INVALID_REPLY) from error


class SchwabLogin:
    """One independently authorized role. Only status, never its tokens, leaves this server."""

    def __init__(self, http: Http, store: Store, role: str) -> None:
        self._http, self._store = http, store
        self._section = f"schwab_{role}"
        self._kept: dict[str, Any] = store.load_settings().get(self._section) or {}
        self._pending: tuple[str, float, dict[str, str]] | None = None
        self._lock = asyncio.Lock()
        self._epoch = 0

    @property
    def configured(self) -> bool:
        return bool(self._kept.get("app_key"))

    @property
    def grant(self) -> str | None:
        return self._kept.get("grant") if self._kept.get("refresh_token") else None

    @property
    def account_tail(self) -> str:
        return self._kept.get("account_tail", "")

    def status(self) -> dict[str, Any]:
        end = self._kept.get("refresh_until") or 0
        connected = bool(self.grant and end > time.time())
        return {
            "connected": connected,
            "configured": self.configured,
            "reauthorize": self.configured and not connected,
            "refresh_until": iso(datetime.fromtimestamp(end, UTC)) if connected else None,
        }

    def _keep(self, data: dict[str, Any]) -> None:
        self._store.save_settings(self._section, data)
        self._kept = data

    def disconnect(self) -> None:
        self._epoch += 1
        self._pending = None
        self._keep({})

    def begin(self, fields: dict[str, Any]) -> str:
        keys = ("app_key", "app_secret", "callback", "account_tail")
        if not all(
            key in keys and isinstance(value, str) and len(value) <= 2048 for key, value in fields.items()
        ):
            raise _refuse("Charles Schwab 登录资料格式不正确", 400)
        given = {key: fields.get(key, "").strip() for key in keys}
        if not any(given.values()) and self.configured:
            given = {key: self._kept.get(key, "") for key in keys}
        app_key, secret, redirect = (given[key] for key in keys[:3])
        try:
            _callback(redirect)
            address = urlsplit(redirect)
            if address.query or address.fragment:
                raise ValueError("query or fragment")
        except ValueError:
            raise _refuse("请填写应用注册的 HTTPS 回调地址，地址不要带查询参数或片段", 400) from None
        if ":" in app_key or any(
            not value
            or not value.isascii()
            or not value.isprintable()
            or any(char.isspace() for char in value)
            for value in (app_key, secret)
        ):
            raise _refuse("请填写 Charles Schwab 的 App Key 和 App Secret", 400)
        tail = given["account_tail"]
        if tail and not re.fullmatch(r"[0-9]{4}", tail):
            raise _refuse("账户尾号必须是四位数字", 400)
        nonce = secrets.token_urlsafe(32)
        self._pending = (nonce, time.monotonic() + PENDING_FOR, given)
        return (
            AUTHORIZE
            + "?"
            + urlencode(
                {
                    "response_type": "code",
                    "client_id": app_key,
                    "redirect_uri": redirect,
                    "state": nonce,
                }
            )
        )

    async def finish(self, url: str) -> None:
        if len(url) > 8192:
            raise _refuse("请粘贴 Schwab 跳转后的完整地址", 400)
        pending = self._pending
        try:
            address = urlsplit(url.strip())
            args = parse_qs(address.query, max_num_fields=16)
            valid = (
                pending is not None
                and pending[1] > time.monotonic()
                and _callback(url.strip()) == _callback(pending[2]["callback"])
                and not address.fragment
                and len(args.get("state", ())) == 1
                and hmac.compare_digest(args["state"][0].encode(), pending[0].encode())
            )
        except ValueError:
            valid = False
        if not valid or not pending:
            raise _refuse("返回地址与本次 Charles Schwab 登录不符，请重新打开授权页", 400)
        self._pending = None
        code = args.get("code", [])
        if len(code) != 1 or "error" in args:
            raise _refuse("Charles Schwab 未返回授权码，请重新登录并授权", 400)
        fields = pending[2]
        async with self._lock:
            epoch = self._epoch
            data = await self._exchange(
                fields,
                {
                    "grant_type": "authorization_code",
                    "code": code[0],
                    "redirect_uri": fields["callback"],
                },
            )
            if epoch != self._epoch:
                raise _refuse(WANT_LOGIN, 409)
            if not data.get("refresh_token"):
                raise _refuse(INVALID_REPLY)
            self._epoch += 1
            self._keep(
                fields | data | {"grant": secrets.token_hex(16), "refresh_until": time.time() + REFRESH_FOR}
            )

    async def _exchange(self, creds: dict[str, Any], data: dict[str, str]) -> dict[str, Any]:
        response = await self._http.request(
            "POST",
            TOKEN,
            source=SOURCE,
            attempts=1,
            return_statuses=(429,),
            follow_redirects=False,
            auth=(creds["app_key"], creds["app_secret"]),
            data=data,
        )
        if response.status_code in (400, 401, 403):
            raise _refuse("Charles Schwab 拒绝了授权，请核对应用凭证后重新登录", 401)
        if not response.is_success:
            raise SourceError(SOURCE, f"HTTP {response.status_code}", response.status_code)
        reply = expect(_json(response), dict, SOURCE)
        access = reply.get("access_token")
        refresh = reply.get("refresh_token")
        lifetime = positive(reply.get("expires_in"))
        if not isinstance(access, str) or not access or lifetime is None:
            raise _refuse(INVALID_REPLY)
        if refresh is not None and (not isinstance(refresh, str) or not refresh):
            raise _refuse(INVALID_REPLY)
        kept = {"access_token": access, "access_until": time.time() + min(lifetime, ACCESS_FOR)}
        if refresh:
            kept["refresh_token"] = refresh
        return kept

    def require(self, grant: str) -> None:
        if self.grant != grant:
            raise _refuse(WANT_LOGIN if not self.grant else "Charles Schwab 授权已变更，请重新核对账户", 409)
        if self._kept["refresh_until"] <= time.time():
            raise _refuse(LOGIN_EXPIRED, 401)

    def bind_account(self, grant: str, identity: str) -> None:
        self.require(grant)
        prior = self._kept.get("account_id")
        if prior is not None and prior != identity:
            raise _refuse("Charles Schwab 授权已变更，请重新核对账户", 409)
        if prior is None:
            self._keep(self._kept | {"account_id": identity})

    async def _token(self, grant: str, refused: str = "") -> str:
        async with self._lock:
            self.require(grant)
            live = self._kept["access_token"]
            if live != refused and self._kept["access_until"] > time.time() + RENEW_EARLY:
                return live
            try:
                updated = await self._exchange(
                    self._kept,
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": self._kept["refresh_token"],
                    },
                )
            except SourceError as error:
                self.require(grant)
                if not error.refused or error.status == 429:
                    raise
                self._keep(
                    {key: self._kept[key] for key in ("app_key", "app_secret", "callback", "account_tail")}
                )
                raise _refuse(LOGIN_EXPIRED, 401) from None
            self.require(grant)
            self._keep(self._kept | updated)
            return updated["access_token"]

    async def request(
        self,
        grant: str,
        method: str,
        path: str,
        *,
        before_write: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            access = await self._token(grant)
        except SourceError as error:
            if before_write is not None:
                raise SourceError(
                    SOURCE, str(error).removeprefix(f"{SOURCE}: "), error.status, undelivered=True
                ) from error
            raise
        self.require(grant)
        if before_write is not None:
            before_write()
        response = await self._send(access, method, path, **kwargs)
        if response.status_code == 401 and method == "GET":
            # It is safe to renew and look again; a write is sent at most once.
            renewed = await self._token(grant, access)
            self.require(grant)
            response = await self._send(renewed, method, path, **kwargs)
        if method == "GET":
            self.require(grant)
        if not response.is_success:
            raise SourceError(SOURCE, f"HTTP {response.status_code}", response.status_code)
        return response

    async def _send(self, access: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        return await self._http.request(
            method,
            BASE + path,
            source=SOURCE,
            attempts=1,
            return_statuses=(429,),
            follow_redirects=False,
            headers={"Authorization": f"Bearer {access}", "Accept": "application/json"},
            **kwargs,
        )

    async def get(self, grant: str, path: str, **params: Any) -> Any:
        return _json(await self.request(grant, "GET", path, params=params))


def chain_symbol(value: str) -> str:
    return value.replace(" ", "").upper()


def native_contract(value: str) -> str | None:
    match = CONTRACT.fullmatch(chain_symbol(value))
    return f"{match[1]:<6}{match[2]}{match[3]}{match[4]}" if match else None


async def market_clock(login: SchwabLogin, grant: str) -> dict[str, Any]:
    now = utcnow()
    day = market_day(now)
    wire = await login.get(grant, MARKET + "/markets", markets="equity", date=day.isoformat())
    equity = expect(expect(wire, dict, SOURCE).get("equity"), dict, SOURCE)
    hours = expect(equity.get("EQ"), dict, SOURCE)
    if hours.get("isOpen") is False:
        return {"open": False}
    sessions = expect(hours.get("sessionHours"), dict, SOURCE)
    regular = records(sessions.get("regularMarket"), SOURCE)
    windows = [(dated(row.get("start"), MARKET_TZ), dated(row.get("end"), MARKET_TZ)) for row in regular]
    if not windows or any(start is None or end is None or end <= start for start, end in windows):
        raise _refuse(INVALID_REPLY)
    return {
        "open": any(start <= now < end for start, end in windows),
        "next_open": next((iso(start) for start, _ in windows if now < start), None),
    }


class SchwabMarket:
    name = SOURCE
    label = LABEL
    chain_windows = True
    # This flag applies to the entire connection. Realtime is available, but per-symbol
    # entitlement and session behavior have not been verified with a user key.
    execution_quotes = False

    def __init__(self, login: SchwabLogin, grant: str) -> None:
        self._login, self._grant = login, grant

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": LABEL, "options": LABEL}

    async def _get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        reply = await self._login.get(self._grant, MARKET + "/" + endpoint, **params)
        return expect(reply, dict, SOURCE)

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), SOURCE)

    async def clock(self) -> dict[str, Any]:
        return await market_clock(self._login, self._grant)

    async def _quotes(self, names: dict[str, str]) -> dict[str, dict[str, Any]]:
        found = {}
        wire_names = list(names)
        for offset in range(0, len(wire_names), 100):
            part = wire_names[offset : offset + 100]
            answer = await self._get("quotes", symbols=",".join(part), fields="quote", indicative="false")
            for key, row in answer.items():
                if key in names and isinstance(row, dict) and isinstance(row.get("quote"), dict):
                    found[names[key]] = row
        return found

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        result = {}
        for symbol, row in (await self._quotes({symbol: symbol for symbol in symbols})).items():
            quote = row["quote"]
            price, prior = positive(quote.get("lastPrice")), positive(quote.get("closePrice"))
            at = _ms(quote.get("tradeTime"))
            if not price:
                continue
            result[symbol] = {
                "price": price,
                "prev_close": prior,
                "change_pct": pct_change(price, prior),
                "day_volume": finite(quote.get("totalVolume")),
                "as_of": iso(at) if at else None,
                "bid": positive(quote.get("bidPrice")),
                "ask": positive(quote.get("askPrice")),
            }
        return result

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in {*INTRADAY, "1d", "1mo"}:
            raise _refuse("这个行情源不支持所选 K 线周期")
        return await symbol_reads(symbols, lambda symbol: self._bars(symbol, start, interval), [])

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        daily = interval in ("1d", "1mo")
        first, day = first_moment(start), first_day(start)
        data = await self._get(
            "pricehistory",
            symbol=symbol,
            periodType="year" if daily else "day",
            frequencyType="daily" if daily else "minute",
            frequency=1 if daily else INTRADAY[interval],
            startDate=int(first.timestamp() * 1000),
            endDate=int(utcnow().timestamp() * 1000),
            needExtendedHoursData="false" if daily else "true",
        )
        found = {}
        for row in records(data.get("candles"), SOURCE):
            at = _ms(row.get("datetime"))
            if at is None:
                continue
            if daily:
                seen = market_day(at)
                if seen < day:
                    continue
                key: str | int = seen.isoformat()
            else:
                if at < first:
                    continue
                key = int(at.timestamp())
            if parsed := bar(key, row):
                found[key] = parsed
        rows = [found[key] for key in sorted(found)]
        if interval == "1mo":
            return aggregate(rows, lambda key: str(key)[:7] + "-01")
        if interval not in ("1h", "4h"):
            return rows
        seconds = 3600 if interval == "1h" else 14400

        def bucket(key: int) -> int:
            local = datetime.fromtimestamp(key, MARKET_TZ)
            midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
            return int(midnight.timestamp()) + int((local - midnight).total_seconds()) // seconds * seconds

        return aggregate(rows, bucket)

    async def _chain(
        self,
        symbol: str,
        expiries: tuple[date, date] | None = None,
    ) -> dict[str, Any]:
        today = market_day()
        params: dict[str, Any] = {"symbol": symbol, "contractType": "ALL", "strategy": "SINGLE"}
        if expiries:
            params |= {"fromDate": expiries[0].isoformat(), "toDate": expiries[1].isoformat()}
        data = await self._get("chains", **params)
        if data.get("status") != "SUCCESS":
            raise _refuse(INVALID_REPLY)
        found: dict[str, dict[str, Any]] = {}
        issues = []
        if data.get("isDelayed") is True:
            issues.append("indicative_quotes")
        partial = False
        for root, kind in (("callExpDateMap", "call"), ("putExpDateMap", "put")):
            expirations = data.get(root)
            if not isinstance(expirations, dict):
                partial = True
                continue
            for key, strikes in expirations.items():
                try:
                    expires = date.fromisoformat(key.split(":", 1)[0])
                except ValueError:
                    partial = True
                    continue
                if expires < today:
                    continue
                if not isinstance(strikes, dict):
                    partial = True
                    continue
                for group in strikes.values():
                    if not isinstance(group, list):
                        partial = True
                        continue
                    for row in group:
                        if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
                            partial = True
                            continue
                        contract = chain_symbol(row["symbol"])
                        strike = positive(row.get("strikePrice"))
                        if not native_contract(contract) or strike is None:
                            partial = True
                            continue
                        found[contract] = _chain_row(row, contract, expires, strike, kind)
        if partial:
            issues.append("unreadable_contracts")
        return analysis_answer(found.values(), complete=not partial, issues=issues)

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        return await self._chain(symbol)

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        first, last = expiries or (today, today + timedelta(days=60))
        low, high = strikes or (spot * 0.75, spot * 1.25)
        return [
            row
            for row in (await self._chain(symbol, (first, last)))["contracts"]
            if first.isoformat() <= row["expiry"] <= last.isoformat() and low <= row["strike"] <= high
        ]

    async def option_quotes(self, contracts: list[str]) -> dict[str, dict[str, Any]]:
        names = {native: identifier for identifier in contracts if (native := native_contract(identifier))}
        found = {}
        for symbol, row in (await self._quotes(names)).items():
            quote = row["quote"]
            at = _ms(quote.get("quoteTime"))
            if row.get("realtime") is not True or not at or not 0 <= (utcnow() - at).total_seconds() <= 60:
                continue
            found[symbol] = {
                "bid": positive(quote.get("bidPrice")),
                "ask": positive(quote.get("askPrice")),
                "as_of": iso(at),
            }
        return found


def _chain_row(row: dict[str, Any], contract: str, expires: date, strike: float, kind: str) -> dict[str, Any]:
    quoted, traded = _ms(row.get("quoteTimeInLong")), _ms(row.get("tradeTimeInLong"))
    volatility = positive(row.get("volatility"))
    return analysis_contract(
        {
            "symbol": contract,
            "kind": kind,
            "strike": strike,
            "expiry": expires.isoformat(),
            "bid": positive(row.get("bid")),
            "ask": positive(row.get("ask")),
            "last": positive(row.get("last")),
            "iv": volatility / 100 if volatility else None,
            "delta": finite(row.get("delta")),
            "gamma": finite(row.get("gamma")),
            "volume": finite(row.get("totalVolume")),
            "open_interest": finite(row.get("openInterest")),
        },
        theta=finite(row.get("theta")),
        vega=finite(row.get("vega")),
        rho=finite(row.get("rho")),
        quote_at=iso(quoted) if quoted else None,
        trade_at=iso(traded) if traded else None,
        bid_size=finite(row.get("bidSize")),
        ask_size=finite(row.get("askSize")),
        feed=SOURCE,
    )
