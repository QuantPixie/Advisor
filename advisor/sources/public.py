"""Public.com over its individual REST API, for market data and brokerage.

A secret made in Public's settings (https://public.com/api/docs) is exchanged for an access token
that lasts an hour. The same token and account selection serve both roles when the same credentials
are filled in. Public has no paper account. Brokerage was written from docs read on 2026-12-10 and
market data from docs read on 2026-12-11. Both are tested against stand-ins, without a customer key.

Public describes the individual quote API as real-time but does not identify the exchanges covered by
the returned quote or guarantee consolidation. Snapshots are research prices. The bars docs do not
say whether historical prices are split-adjusted or what history each intraday aggregation retains.

What Public does differently, and what is therefore settled here and nowhere else:

- The caller names an order before sending it, with a UUID, and asks for it by that name. Ours is
  derived from the confirmation's ``client_order_id`` (``order_uuid``), so an order whose answer was
  lost is asked for by the very id it went out under. Public treats a second request under the same
  UUID as the first; it is never sent a second one from here all the same.
- Placing, changing and cancelling are asynchronous: an answer says the request was taken, not that
  it was done, and an order not found a moment later may still arrive. Only a refusal proves that
  nothing was placed.
- A changed order is a new order with an id of its own, also chosen by the caller, so a change
  whose answer was lost is asked for by that id.
- Extended hours (4:00 to 20:00 in New York) are for orders good for the day only; the night
  session Public offers is not used from here.

The portfolio docs do not specify the units of the gain percentage or how a short position is
signed. The adapter does not count option holdings as protection.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from .. import wording
from ..analytics.ticket import contract_terms
from ..util import MARKET_TZ, finite, iso, market_day, pct_change
from . import Http, SourceError, analysis_answer, analysis_contract, ensure_ok
from .executions import Executions
from .market_rest import aggregate, bar, positive
from .wire import socket

BASE_URL = "https://api.public.com"
TOKEN_PATH = "/userapiauthservice/personal/access-tokens"
TRADING = "/userapigateway/trading"
MARKET = "/userapigateway/marketdata"
HISTORY = "/userapigateway/historicdata"
AGGREGATIONS = {
    "1m": "ONE_MINUTE",
    "5m": "FIVE_MINUTES",
    "15m": "FIFTEEN_MINUTES",
    "30m": "THIRTY_MINUTES",
    "1h": "ONE_HOUR",
    "4h": "ONE_HOUR",
    "1d": "ONE_DAY",
    "1mo": "ONE_MONTH",
}
# Public takes a trailing period rather than dates. Choose the first one covering the requested
# start, with some margin for unequal month lengths and the last session in a holiday week.
PERIODS = (
    (0, "DAY"),
    (5, "WEEK"),
    (27, "MONTH"),
    (87, "QUARTER"),
    (176, "HALF_YEAR"),
    (361, "YEAR"),
    (1821, "FIVE_YEARS"),
    (3647, "TEN_YEARS"),
)
QUOTE_BATCH = 50  # local cap on a POST; the published endpoint does not specify a maximum
CHAIN_EXPIRIES = 60  # one vendor request per expiration; longer reads expose the budget
MARKET_REPLY = "Public 的行情答复无法识别"
TOKEN_MINUTES = 60
TOKEN_SPARE = 120  # seconds before a token runs out that another is asked for
PACE = 8  # requests a second, under Public's ten per account
# The namespace our order ids are made in: the same confirmation always names the same order.
ORDER_NAMESPACE = uuid.UUID("6f1d3a52-6c1e-5b8e-9a43-0d2b7f4c9e11")
ORDER_TYPES = {"market": "MARKET", "limit": "LIMIT", "stop": "STOP", "stop_limit": "STOP_LIMIT"}
TYPE_NAMES = {theirs: ours for ours, theirs in ORDER_TYPES.items()}
# Public's word for how an order stands, as one of ``sources.ORDER_STATUSES``. A word not listed here
# is read as an order still working: it then counts against what can be sold, never for it.
STATUSES = {
    "NEW": "new",
    "PARTIALLY_FILLED": "partially_filled",
    "PENDING_REPLACE": "new",
    "PENDING_CANCEL": "new",
    "QUEUED_CANCELLED": "new",
    "FILLED": "filled",
    "CANCELLED": "canceled",
    "REJECTED": "rejected",
    "EXPIRED": "expired",
    "REPLACED": "replaced",
}
WORKING = frozenset({"new", "partially_filled"})
REGULAR_SESSIONS = (None, "", "CORE", "REGULAR")

UNSIGNED = "Public 不认这个密钥：请到 Public 的 API 设置页重新生成 Secret"
GONE = "这笔挂单已经不在了：它可能刚成交，或者已经撤销"


def order_uuid(client_order_id: str) -> str:
    """The id Public knows the order sent under ``client_order_id`` by: the same one every time."""
    return str(uuid.uuid5(ORDER_NAMESPACE, client_order_id))


def _order(row: dict[str, Any], client_order_id: str | None = None) -> dict[str, Any]:
    """A Public order in the words every broker's orders are shown in."""
    instrument = row.get("instrument") if isinstance(row.get("instrument"), dict) else {}
    expiration = row.get("expiration") if isinstance(row.get("expiration"), dict) else {}
    kind = str(row.get("type") or "")
    status = STATUSES.get(str(row.get("status") or ""), "new")
    order = {
        "id": str(row.get("orderId") or ""),
        "client_order_id": client_order_id,
        "symbol": str(instrument.get("symbol") or ""),
        "side": str(row.get("side") or "").lower(),
        "type": TYPE_NAMES.get(kind, kind.lower()),
        "status": status,
        "shares": finite(row.get("quantity")),
        "filled": finite(row.get("filledQuantity")) or 0.0,
        "limit_price": finite(row.get("limitPrice")),
        "stop_price": finite(row.get("stopPrice")),
        "time_in_force": str(expiration.get("timeInForce") or "").lower(),
        "extended_hours": row.get("equityMarketSession") not in REGULAR_SESSIONS,
        "order_class": "simple",
        "submitted_at": row.get("createdAt"),
        "legs": [],
    }
    if status == "rejected" and row.get("rejectReason"):
        order["detail"] = str(row["rejectReason"])
    return order


def _market_time(value: Any) -> datetime | None:
    """The provider's ISO timestamp, when it specifies a time and a UTC offset."""
    if not isinstance(value, str) or len(value) <= 10:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.utcoffset() is not None else None


def _daily_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
    except ValueError:
        return None
    if stamp := _market_time(value):
        # Some historical series timestamp dates at midnight UTC. A session timestamp with a time
        # belongs to the exchange date instead.
        if stamp.utcoffset() == timedelta(0) and stamp.time() == day_time.min:
            return stamp.date().isoformat()
        return market_day(stamp).isoformat()
    return None


def _four_hour_bucket(at: int) -> int:
    local = datetime.fromtimestamp(at, MARKET_TZ)
    opens = local.replace(hour=9, minute=30, second=0, microsecond=0)
    number = (local - opens).total_seconds() // (4 * 3600)
    return int((opens + timedelta(hours=4 * number)).timestamp())


def _quote_symbol(row: dict[str, Any]) -> str:
    instrument = row.get("instrument")
    return str(instrument.get("symbol") or "") if isinstance(instrument, dict) else ""


def _book(row: dict[str, Any]) -> dict[str, Any]:
    """Take the older timestamp of the priced sides, only where both timestamps are known."""
    bid, ask = positive(row.get("bid")), positive(row.get("ask"))
    stamps = [
        _market_time(row.get(f"{side}Timestamp"))
        for side, price in (("bid", bid), ("ask", ask))
        if price is not None
    ]
    known = [stamp for stamp in stamps if stamp is not None]
    return {"bid": bid, "ask": ask, "as_of": iso(min(known)) if known and len(known) == len(stamps) else None}


def _contract(row: dict[str, Any], expiry: date, kind: str, feed: str) -> dict[str, Any] | None:
    symbol = _quote_symbol(row)
    terms = contract_terms(symbol)
    if terms is None or terms["expiry"] != expiry.isoformat() or terms["kind"] != kind:
        return None
    if row.get("outcome") != "SUCCESS":
        row = {}  # retain the listed contract even if Public could not price it
    details = row.get("optionDetails") if isinstance(row.get("optionDetails"), dict) else {}
    greeks = details.get("greeks") if isinstance(details.get("greeks"), dict) else {}
    book = _book(row)
    trade = _market_time(row.get("lastTimestamp"))
    return analysis_contract(
        {
            "symbol": symbol,
            "kind": kind,
            "strike": terms["strike"],
            "expiry": terms["expiry"],
            "bid": book["bid"],
            "ask": book["ask"],
            "last": positive(row.get("last")),
            "iv": positive(greeks.get("impliedVolatility")),
            "delta": finite(greeks.get("delta")),
            "gamma": finite(greeks.get("gamma")),
            "volume": finite(row.get("volume")),
            "open_interest": finite(row.get("openInterest")),
        },
        theta=finite(greeks.get("theta")),
        vega=finite(greeks.get("vega")),
        rho=finite(greeks.get("rho")),
        quote_at=book["as_of"],
        trade_at=iso(trade) if trade else None,
        bid_size=finite(row.get("bidSize")),
        ask_size=finite(row.get("askSize")),
        feed=feed,
    )


class Public:
    name = "public"
    label = "Public.com"
    feeds: ClassVar[dict[str, str]] = {"stocks": label, "options": label}
    execution_quotes = False
    fills_snapshot = True
    chain_windows = True

    def __init__(self, http: Http, secret: str, account: str = "") -> None:
        """Raises ``ValueError``, in words for the reader, when the secret cannot be one."""
        secret = secret.strip()
        if not secret or any(character.isspace() for character in secret):
            raise ValueError(wording.say("密钥里不能有空格或换行"))
        self._http = http
        self._secret = secret
        self._wanted = account.strip()  # which account, when the secret sees several: the end of its id
        self._token: str | None = None
        self._token_until = 0.0
        self._authorizing = asyncio.Lock()
        self._chosen: dict[str, Any] | None = None
        self._started: deque[float] = deque()
        self.order_stream_state = "off"
        self._named: dict[str, str] = {}  # Public's order id -> the client_order_id it was sent under

    # --- requests ---------------------------------------------------------------------------

    async def _pace(self) -> None:
        while True:
            now = time.monotonic()
            while self._started and now - self._started[0] >= 1:
                self._started.popleft()
            if len(self._started) < PACE:
                self._started.append(now)
                return
            await asyncio.sleep(1 - (now - self._started[0]))

    async def _access(self, *, rejected: str | None = None) -> str:
        """A token shared across market and broker reads, refreshed once per expiration or refusal."""
        async with self._authorizing:
            if self._token is not None and self._token != rejected and time.monotonic() < self._token_until:
                return self._token
            await self._pace()
            response = await self._http.request(
                "POST",
                f"{BASE_URL}{TOKEN_PATH}",
                source=self.name,
                json={"validityInMinutes": TOKEN_MINUTES, "secret": self._secret},
                follow_redirects=False,
                before_retry=self._pace,
            )
            if response.status_code in (401, 403):
                raise SourceError(self.name, wording.say(UNSIGNED), response.status_code)
            ensure_ok(response, self.name)
            try:
                token = (response.json() or {}).get("accessToken")
            except (ValueError, AttributeError):
                token = None
            if not isinstance(token, str) or not token:
                raise SourceError(self.name, wording.say("券商的答复无法识别"))
            self._token, self._token_until = token, time.monotonic() + TOKEN_MINUTES * 60 - TOKEN_SPARE
            return token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        once: bool = False,
    ) -> httpx.Response:
        """A refused read may try a new token. Account writes leave a single time."""
        rejected = None
        while True:
            token = await self._access(rejected=rejected)
            await self._pace()
            response = await self._http.request(
                method,
                f"{BASE_URL}{path}",
                source=self.name,
                attempts=1 if once else 3,
                follow_redirects=False,
                before_retry=self._pace,
                headers={"Authorization": f"Bearer {token}"},
                json=body,
                params=params,
            )
            if response.status_code == 401 and not once and rejected is None:
                rejected = token
                continue
            return response

    def _ensure_ok(self, response: httpx.Response) -> None:
        if response.status_code == 401:
            raise SourceError(self.name, wording.say(UNSIGNED), 401)
        ensure_ok(response, self.name)

    async def _get(self, path: str, *, missing: bool = False) -> Any:
        """What a read carried; with ``missing``, None for a 404."""
        response = await self._request("GET", path)
        if missing and response.status_code == 404:
            return None
        self._ensure_ok(response)
        try:
            return response.json()
        except ValueError as error:
            raise SourceError(self.name, wording.say("券商的答复无法识别")) from error

    # --- market data ------------------------------------------------------------------------

    async def _market_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        response = await self._request(method, path, body=body, params=params)
        if response.status_code == 401:
            raise SourceError(self.name, wording.say(UNSIGNED), 401)
        if not response.is_success:
            raise SourceError(self.name, f"HTTP {response.status_code}", response.status_code)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise SourceError(self.name, wording.say(MARKET_REPLY))
        return payload

    async def _market_post(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        account = await self._account()
        return await self._market_json(
            "POST", f"{MARKET}/{quote(account['id'], safe='')}/{endpoint}", body=body
        )

    async def check(self) -> None:
        if not await self.quotes(["SPY"]):
            raise SourceError(self.name, wording.say("Public 没有返回 SPY 的报价"))

    async def _quotes(self, symbols: list[str], kind: str) -> dict[str, dict[str, Any]]:
        asked = list(dict.fromkeys(symbols))
        result = {}
        failure = None
        for at in range(0, len(asked), QUOTE_BATCH):
            batch = asked[at : at + QUOTE_BATCH]
            # The documented 400 can reject the entire batch if one instrument was not found. Try
            # each in that batch once so an invalid symbol cannot hide the rest of the watchlist.
            try:
                result.update(await self._quote_batch(batch, kind))
                continue
            except SourceError as error:
                if error.status != 400:
                    raise
                failure = error
            if len(batch) == 1:
                continue
            for symbol in batch:
                try:
                    result.update(await self._quote_batch([symbol], kind))
                except SourceError as error:
                    if error.status != 400:
                        raise
        if not result and failure:
            raise failure
        return result

    async def _quote_batch(self, symbols: list[str], kind: str) -> dict[str, dict[str, Any]]:
        payload = await self._market_post(
            "quotes", {"instruments": [{"symbol": symbol, "type": kind} for symbol in symbols]}
        )
        rows = payload.get("quotes")
        if not isinstance(rows, list):
            raise SourceError(self.name, wording.say(MARKET_REPLY))
        result = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("outcome") != "SUCCESS":
                continue
            symbol = _quote_symbol(row)
            if symbol in symbols:
                result[symbol] = row
        return result

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        quotes = {}
        for symbol, row in (await self._quotes(symbols, "EQUITY")).items():
            if (price := positive(row.get("last"))) is None:
                continue
            last, previous = _market_time(row.get("lastTimestamp")), positive(row.get("previousClose"))
            book = _book(row)
            quotes[symbol] = {
                "price": price,
                "prev_close": previous,
                "change_pct": pct_change(price, previous),
                "day_volume": finite(row.get("volume")),
                "as_of": iso(last) if last else None,
                "bid": book["bid"],
                "ask": book["ask"],
            }
        return quotes

    async def option_quotes(self, contracts: list[str]) -> dict[str, dict[str, Any]]:
        return {symbol: _book(row) for symbol, row in (await self._quotes(contracts, "OPTION")).items()}

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in AGGREGATIONS:
            raise SourceError(
                self.name,
                wording.say("{source} 不提供 {interval} 周期", source=self.label, interval=interval),
            )
        day = market_day(start) if isinstance(start, datetime) else start
        days = (market_day() - day).days
        if days < 0:
            return {symbol: [] for symbol in symbols}
        period = next((name for window, name in PERIODS if days <= window), "ALL")
        params = {"tradingSessionToggle": "REGULAR_HOURS"} if period in ("DAY", "WEEK") else None
        result: dict[str, list[list[Any]]] = {}
        failure = None
        for symbol in dict.fromkeys(symbols):
            path = f"{HISTORY}/EQUITY/{quote(symbol, safe='')}/{period}/{AGGREGATIONS[interval]}"
            try:
                payload = await self._market_json("GET", path, params=params)
                result[symbol] = self._bars(payload, start, day, interval)
            except SourceError as error:
                if error.status not in (400, 404):
                    raise
                failure, result[symbol] = error, []
        if failure and not any(result.values()):
            raise failure
        return result

    def _bars(
        self, payload: dict[str, Any], start: date | datetime, day: date, interval: str
    ) -> list[list[Any]]:
        regular = payload.get("regularMarket")
        rows = regular.get("bars") if isinstance(regular, dict) else None
        if not isinstance(rows, list):
            raise SourceError(self.name, wording.say(MARKET_REPLY))
        intraday = interval not in ("1d", "1mo")
        start_at = start if isinstance(start, datetime) else datetime.combine(day, day_time.min, MARKET_TZ)
        earliest = day.isoformat() if interval != "1mo" else day.replace(day=1).isoformat()
        by_time = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            if intraday:
                stamp = _market_time(row.get("timestamp"))
                if stamp is None or stamp < start_at:
                    continue
                key: int | str = int(stamp.timestamp())
            else:
                key = _daily_key(row.get("timestamp"))
                if key is None or key < earliest:
                    continue
            if formatted := bar(key, row):
                by_time[key] = formatted
        result = [by_time[key] for key in sorted(by_time)]
        return aggregate(result, _four_hour_bucket) if interval == "4h" else result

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
        contracts, _ = await self._chain(symbol, max(first, today), last, strict=True)
        low, high = strikes or (spot * 0.75, spot * 1.25)
        return [row for row in contracts if low <= row["strike"] <= high]

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        contracts, issues = await self._chain(symbol, market_day(), None, strict=False)
        return analysis_answer(contracts, complete=not issues, issues=issues)

    async def _chain(
        self, symbol: str, first: date, last: date | None, *, strict: bool
    ) -> tuple[list[dict[str, Any]], set[str]]:
        instrument = {"instrument": {"symbol": symbol, "type": "EQUITY"}}
        expirations = (await self._market_post("option-expirations", instrument)).get("expirations")
        if not isinstance(expirations, list):
            raise SourceError(self.name, wording.say(MARKET_REPLY))
        available: set[date] = set()
        issues: set[str] = set()
        for value in expirations:
            try:
                expiry = date.fromisoformat(value)
            except (TypeError, ValueError):
                issues.add("unreadable_contracts")
                continue
            if expiry >= first and (last is None or expiry <= last):
                available.add(expiry)
        if len(available) > CHAIN_EXPIRIES:
            if strict:
                raise SourceError(self.name, wording.say("Public 的期权到期日太多，请缩小查询范围"))
            issues.add("snapshot_budget")
        contracts: dict[str, dict[str, Any]] = {}
        for expiry in sorted(available)[:CHAIN_EXPIRIES]:
            try:
                body = await self._market_post(
                    "option-chain", instrument | {"expirationDate": expiry.isoformat()}
                )
                if not all(isinstance(body.get(key), list) for key in ("calls", "puts")):
                    raise SourceError(self.name, wording.say(MARKET_REPLY))
            except SourceError as error:
                if strict:
                    raise
                issues.add("snapshot_failed")
                if error.status in (401, 403, 429):
                    break
                continue
            for key, kind in (("calls", "call"), ("puts", "put")):
                for row in body[key]:
                    parsed = _contract(row, expiry, kind, self.label) if isinstance(row, dict) else None
                    if parsed:
                        contracts[parsed["symbol"]] = parsed
                    else:
                        issues.add("unreadable_contracts")
        return sorted(contracts.values(), key=lambda row: (row["expiry"], row["strike"], row["kind"])), issues

    # --- the broker -------------------------------------------------------------------------

    async def _account(self) -> dict[str, Any]:
        """The brokerage account every call is about, chosen once: the only one the secret sees, or
        the one whose id ends as the reader said. Retirement and cash accounts are not traded here."""
        if self._chosen is None:
            listed = ((await self._get(f"{TRADING}/account")) or {}).get("accounts") or []
            brokerage = [
                row
                for row in listed
                if isinstance(row, dict) and row.get("accountType") == "BROKERAGE" and row.get("accountId")
            ]
            mine = [row for row in brokerage if str(row["accountId"]).endswith(self._wanted)]
            if len(mine) != 1:
                seen = wording.joined(str(row["accountId"])[-4:] for row in brokerage)
                if not brokerage:
                    problem = wording.say("这个密钥名下没有 Public 证券账户")
                elif not mine:
                    problem = wording.say(
                        "没有账户号以 {wanted} 结尾的 Public 证券账户，能看到的有：{seen}",
                        wanted=self._wanted,
                        seen=seen,
                    )
                else:
                    problem = wording.say(
                        "这个密钥名下有 {count} 个 Public 证券账户（尾号 {seen}）："
                        "请在设置的“账户”一栏填上要用的那个账户号的后几位",
                        count=len(mine),
                        seen=seen,
                    )
                raise SourceError(self.name, problem)
            (only,) = mine
            self._chosen = {"id": str(only["accountId"]), "type": only.get("brokerageAccountType")}
        return self._chosen

    def _path(self, chosen: dict[str, Any], tail: str) -> str:
        return f"{TRADING}/{quote(chosen['id'], safe='')}/{tail}"

    async def _portfolio(self) -> dict[str, Any]:
        portfolio = await self._get(self._path(await self._account(), "portfolio/v2"))
        if not isinstance(portfolio, dict):
            raise SourceError(self.name, wording.say("券商的答复无法识别"))
        return portfolio

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """An order update only invalidates a snapshot. Never take an outcome from a pushed event.
        https://public.com/api/docs/streaming/order-updates
        """
        self.order_stream_state = "connecting"
        try:
            account = (await self._account())["id"]
            url = f"wss://api.public.com/userapigateway?accountIds={quote(account, safe='')}&channels=order"
            headers = {"Authorization": f"Bearer {await self._access()}"}
            async with socket(url, headers=headers) as ws:
                self.order_stream_state = "connected"
                ping = time.monotonic() + 60
                while True:
                    if time.monotonic() >= ping:
                        await ws.send('{"action":"ping"}')
                        ping = time.monotonic() + 60
                    try:
                        async with asyncio.timeout(max(0, ping - time.monotonic())):
                            frame = await ws.recv()
                    except TimeoutError:
                        continue
                    message = json.loads(frame)
                    if (
                        not isinstance(message, dict)
                        or message.get("channel") != "order"
                        or message.get("type") != "ORDER_UPDATE"
                    ):
                        continue
                    data = message.get("data")
                    if (
                        not isinstance(data, dict)
                        or data.get("accountNumber") != account
                        or not data.get("orderId")
                    ):
                        continue
                    self.order_stream_state = "live"
                    instrument = data.get("instrument")
                    symbol = (
                        instrument.get("symbol")
                        if isinstance(instrument, dict) and instrument.get("type") == "EQUITY"
                        else None
                    )
                    yield {
                        "event": "update",
                        "order": {
                            "symbol": symbol if isinstance(symbol, str) else None,
                            "client_order_id": self._named.get(str(data["orderId"])),
                        },
                    }
        except SourceError as error:
            self.order_stream_state = "refused" if error.status in (401, 403) else "down"
        finally:
            if self.order_stream_state != "refused":
                self.order_stream_state = "down"

    async def account(self) -> dict[str, Any]:
        """Balances of the account. Raises SourceError when it cannot read one."""
        chosen = await self._account()
        portfolio = await self._portfolio()
        power = portfolio.get("buyingPower") if isinstance(portfolio.get("buyingPower"), dict) else {}
        account = {
            "id": chosen["id"],  # an order confirmed for one account must never reach another
            "number": chosen["id"],
            "paper": False,  # Public has no paper account
            "equity": finite(portfolio.get("totalAccountValue")),
            "last_equity": None,  # Public does not say what the account was worth at the last close
            "cash": finite(portfolio.get("cash")),
            "buying_power": finite(power.get("buyingPower")),
            "currency": "USD",
            "options_buying_power": finite(power.get("optionsBuyingPower")),
        }
        if chosen.get("type") == "CASH":
            account["margin_multiplier"] = 1
        return account

    async def positions(self) -> list[dict[str, Any]]:
        """Open stock positions, as Public's portfolio lists them. Other holdings are not read here."""
        rows = (await self._portfolio()).get("positions")
        if not isinstance(rows, list):
            raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
        positions = []
        for row in rows:
            instrument = row.get("instrument") if isinstance(row, dict) else None
            if not isinstance(instrument, dict) or not instrument.get("type"):
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            if instrument["type"] != "EQUITY":
                continue
            shares = finite(row.get("quantity"))
            if shares is None or not instrument.get("symbol"):
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            if not shares:
                continue

            def part(key: str, field: str, row: dict[str, Any] = row) -> float | None:
                block = row.get(key)
                return finite(block.get(field)) if isinstance(block, dict) else None

            positions.append(
                {
                    "symbol": str(instrument["symbol"]),
                    "shares": shares,
                    "available": None,  # Public does not say how many no order has laid claim to
                    "cost_basis": part("costBasis", "unitCost"),
                    "price": part("lastPrice", "lastPrice"),
                    "market_value": finite(row.get("currentValue")),
                    "unrealised_pl": part("instrumentGain", "gainValue"),
                    "unrealised_pct": part("instrumentGain", "gainPercentage"),  # taken to be percent
                    "day_change_pct": part("positionDailyGain", "gainPercentage"),
                }
            )
        return positions

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Orders in shares still working for one symbol, or for every symbol when none is named."""
        rows = (await self._portfolio()).get("orders") or []
        working = []
        for row in rows:
            if not isinstance(row, dict) or (row.get("instrument") or {}).get("type") != "EQUITY":
                continue
            order = _order(row, self._named.get(str(row.get("orderId"))))
            if order["status"] in WORKING and (not symbol or order["symbol"] == symbol):
                working.append(order)
        return sorted(working, key=lambda order: order["submitted_at"] or "", reverse=True)

    async def fills(self, known: str = "", pages: int = 10) -> list[dict[str, Any]]:
        """Public's read-only search covers up to 500 orders created within 30 days.
        https://public.com/api/docs/resources/order-placement/search-orders
        https://public.com/api/docs/additional-info/order-lifecycle
        """
        path = self._path(await self._account(), "order/search")
        reply = await self._market_json("POST", path, body={"securityType": "EQUITY"})
        rows = reply.get("orders")
        if not isinstance(rows, list):
            raise SourceError(self.name, wording.say("券商的答复无法识别"))
        found = Executions(self.name)
        for order in rows:
            if not isinstance(order, dict):
                raise SourceError(self.name, wording.say("券商的答复无法识别"))
            for trade in found.rows(order.get("trades")):
                instrument = trade.get("instrument")
                if not isinstance(instrument, dict):
                    raise SourceError(self.name, wording.say("券商的答复无法识别"))
                if instrument.get("type") != "EQUITY":
                    continue
                found.add(
                    execution=trade.get("tradeId"),
                    order=order.get("orderId"),
                    at=trade.get("timestamp"),
                    symbol=instrument.get("symbol"),
                    side=str(trade.get("side")).lower(),
                    shares=trade.get("quantity"),
                    price=trade.get("price"),
                )
        return found.newest(known)

    # No broker clock is documented. The desk must ask the selected primary quote
    # source for market hours. A local weekday guess cannot verify holidays or early closes.
    def unsupported(self, request: dict[str, Any]) -> str | None:
        """Why Public would not take ``request``, said before the reader confirms it; None: it would."""
        if request.get("order_class") == "oco":
            return wording.say(
                "看板暂未接入 Public 的止盈止损合成单：请只挂其中一头，另一头由看板盯着、到价提醒你。"
            )
        attached = "take_profit" in request or "stop_loss" in request
        if request.get("order_class", "simple") != "simple" or attached:
            return wording.say("看板暂未接入 Public 的随单止盈止损：请去掉它们，买入成交后再单独挂止损单。")
        if request.get("type") not in ORDER_TYPES:
            return wording.say("Public 账户只支持市价、限价、止损和止损限价单。")
        if request.get("time_in_force") != "day":
            return wording.say(
                "看板发往 Public 的订单只用当日有效：它的接口文档没有写明撤销前有效的写法，"
                "盘前盘后单也只能当日有效。"
            )
        return None

    def _body(self, request: dict[str, Any]) -> dict[str, Any]:
        body = {
            "orderId": order_uuid(request["client_order_id"]),
            "instrument": {"symbol": request["symbol"], "type": "EQUITY"},
            "orderSide": "BUY" if request["side"] == "buy" else "SELL",
            "orderType": ORDER_TYPES[request["type"]],
            "expiration": {"timeInForce": "DAY"},
            "quantity": str(request["qty"]),
            "equityMarketSession": "EXTENDED" if request.get("extended_hours") else "CORE",
        }
        if "limit_price" in request:
            body["limitPrice"] = str(request["limit_price"])
        if "stop_price" in request:
            body["stopPrice"] = str(request["stop_price"])
        return body

    async def _write(self, method: str, path: str, body: dict[str, Any], client_order_id: str) -> str:
        """One write that brings an order into being under ``client_order_id``; Public's id for it.

        A ``SourceError`` that is ``refused`` or ``undelivered`` means nothing was placed. Any other means
        nobody knows; the order is then asked for once by its id, and a miss proves nothing.
        """
        try:
            response = await self._request(method, path, body=body, once=True)
            self._ensure_ok(response)
            try:
                placed = (response.json() or {}).get("orderId")
            except (ValueError, AttributeError):
                placed = None
            if not isinstance(placed, str) or not placed:
                raise SourceError(self.name, wording.say("券商的答复无法识别"))  # accepted, perhaps
            self._named[placed] = client_order_id
            return placed
        except SourceError as error:
            if error.undelivered:
                raise SourceError(
                    self.name, wording.say("没有连上 Public，订单没有发出"), undelivered=True
                ) from error
            if error.refused:
                raise  # a clear refusal: nothing was placed
            try:
                found = await self.find_order(client_order_id)
            except SourceError:
                found = None
            if found is None:
                raise SourceError(self.name, wording.say("提交后没有收到答复")) from error
            return found["id"]

    async def _before_write(self) -> dict[str, Any]:
        """The account and a token good for the write, read first so no failure of theirs is the order's."""
        try:
            chosen = await self._account()
            await self._access()
            return chosen
        except SourceError as error:
            if error.refused:
                raise
            reason = str(error).removeprefix(f"{self.name}: ")
            raise SourceError(
                self.name,
                wording.say("下单前没能读到账户，订单没有发出：{reason}", reason=reason),
                undelivered=True,
            ) from error

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one order, named by ``order_uuid`` of its client id; errors mean what ``_write``'s do."""
        if problem := self.unsupported(request):
            raise SourceError(self.name, problem, 422)
        chosen = await self._before_write()
        placed = await self._write(
            "POST", self._path(chosen, "order"), self._body(request), request["client_order_id"]
        )
        return {
            "id": placed,
            "client_order_id": request["client_order_id"],
            "symbol": request["symbol"],
            "side": request["side"],
            "type": request["type"],
            "status": "new",  # taken by Public; what became of it is read later
            "shares": finite(request["qty"]),
            "filled": 0.0,
            "limit_price": finite(request.get("limit_price")),
            "stop_price": finite(request.get("stop_price")),
            "time_in_force": "day",
            "extended_hours": bool(request.get("extended_hours")),
            "order_class": "simple",
            "submitted_at": iso(datetime.now(UTC)),
            "legs": [],
        }

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        """The order we sent under this id, or None when Public shows none (yet). Read-only.

        Public keeps an order for thirty days and takes a moment to show a new one, so None proves
        nothing: it is only ever looked up again.
        """
        if not client_order_id:
            return None
        named = order_uuid(client_order_id)
        row = await self._get(self._path(await self._account(), f"order/{named}"), missing=True)
        if not isinstance(row, dict) or str(row.get("orderId")) != named:
            return None
        self._named[named] = client_order_id
        return _order(row, client_order_id)

    async def cancel_order(self, order_id: str) -> None:
        """Ask for a working order to be cancelled: once, and only an order this account shows as working."""
        working = next((order for order in await self.open_orders("") if order["id"] == order_id), None)
        if working is None:
            raise SourceError(self.name, wording.say(GONE), 404)
        path = self._path(await self._account(), f"order/{quote(order_id, safe='')}")
        self._ensure_ok(await self._request("DELETE", path, once=True))

    async def replace_order(self, order_id: str, change: dict[str, Any]) -> dict[str, Any]:
        """Ask for a working order to be replaced by one with other prices, named by ``order_uuid`` of
        the change's client id; errors mean what ``_write``'s do.

        Only an order in shares for the regular session, nothing of it filled and no part of a bracket,
        is changed from here: Public's change request names no session, so an order for the extended
        hours is left to be changed in Public. Being accepted is not yet being done.
        """
        chosen = await self._account()
        row = await self._get(self._path(chosen, f"order/{quote(order_id, safe='')}"), missing=True)
        if not isinstance(row, dict) or str(row.get("orderId")) != order_id:
            raise SourceError(self.name, wording.say(GONE), 404)
        instrument = row.get("instrument") if isinstance(row.get("instrument"), dict) else {}
        if (
            instrument.get("type") != "EQUITY"
            or row.get("status") != "NEW"
            or finite(row.get("filledQuantity"))
            or row.get("bracketId")
            or row.get("equityMarketSession") not in REGULAR_SESSIONS
            or finite(row.get("quantity")) is None
        ):
            raise SourceError(
                self.name,
                wording.say(
                    "这笔 Public 订单不能从看板改价（已部分成交、属于组合单或不在常规时段）："
                    "请到 Public 应用里修改。"
                ),
                409,
            )
        expiration = row.get("expiration") if isinstance(row.get("expiration"), dict) else {}
        body: dict[str, Any] = {
            "orderId": order_id,
            "requestId": order_uuid(change["client_order_id"]),
            "orderType": row.get("type"),
            "expiration": {
                key: expiration[key] for key in ("timeInForce", "expirationTime") if expiration.get(key)
            },
            "quantity": str(row["quantity"]),
        }
        for ours, theirs in (("limit_price", "limitPrice"), ("stop_price", "stopPrice")):
            given = change.get(ours) if change.get(ours) is not None else row.get(theirs)
            if given is not None:
                body[theirs] = str(given)
        await self._before_write()
        placed = await self._write("PUT", self._path(chosen, "order"), body, change["client_order_id"])
        return _order(row, change["client_order_id"]) | {
            "id": placed,
            "status": "new",
            "limit_price": finite(body.get("limitPrice")),
            "stop_price": finite(body.get("stopPrice")),
            "submitted_at": iso(datetime.now(UTC)),
        }
