"""tastytrade's Open API. Brokerage contract read 2026-12-11, quote contract 2026-12-16.

Uses the personal OAuth2 grant, not legacy sessions. The current order API (20261012)
documents older working GTC orders in /orders/live and names our submission by
external-identifier, which is a receipt search field and does not prevent duplicates.
The position guide leaves the short-quantity sign unspecified. Normalize the known
direction once and refuse contradictory or unrecognizable US stock/option positions.
No real account, including the sandbox, has been tested with this adapter.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import wording
from ..analytics.ticket import contract_terms
from ..util import finite, iso, market_day, parse_iso, pct_change, utcnow
from . import Http, SourceError
from .balances import equity_days, history_start
from .executions import Executions
from .header_rest import moment
from .restmarket import check_quote, positive
from .wire import socket

NAME = "tastytrade"
ORIGINS = {"production": "https://api.tastyworks.com", "sandbox": "https://api.cert.tastyworks.com"}
ORDER_API_VERSION = "20261012"
PAGE_SIZE, PAGE_LIMIT = 100, 25
ORDERS = {"limit": "Limit", "market": "Market", "stop": "Stop", "stop_limit": "Stop Limit"}
ORDER_TYPES = {name: key for key, name in ORDERS.items()}
SIDES = {
    "Buy to Open": "buy",
    "Buy to Close": "buy",
    "Buy": "buy",
    "Sell to Open": "sell",
    "Sell to Close": "sell",
    "Sell": "sell",
}
TERMINAL = {
    "Filled": "filled",
    "Cancelled": "canceled",
    "Canceled": "canceled",
    "Expired": "expired",
    "Rejected": "rejected",
    "Removed": "canceled",
    "Partially Removed": "canceled",
}
SAFE_ID = re.compile(r"[A-Za-z0-9-]{1,100}")
ACCOUNT = re.compile(r"[A-Za-z0-9]{1,40}")
TICKER = re.compile(r"[A-Z0-9][A-Z0-9./-]{0,19}")
ORDER_ID = re.compile(r"[0-9]{1,25}")
MALFORMED = "券商的答复无法识别"
POSITION_ERROR = "券商持仓列表不完整，无法确认持仓。"
NO_PREFLIGHT = "tastytrade 没有这笔订单的有效预检，订单没有发出"
PREVIEW_SECONDS = 30


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _date(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return parse_iso(value)
    except (ValueError, OverflowError):
        return None


def _credentials(value: str) -> bool:
    return bool(value and value.isascii() and all(32 < ord(char) < 127 for char in value))


def _position_quantity(row: dict[str, Any]) -> float:
    raw, direction = finite(row.get("quantity")), row.get("quantity-direction")
    if raw == 0 and direction in ("Long", "Short", "Zero", None):
        return 0.0
    if raw is None or direction not in ("Long", "Short") or (direction == "Long" and raw < 0):
        raise SourceError(NAME, wording.say(POSITION_ERROR))
    return raw if direction == "Long" else -abs(raw)


@dataclass(frozen=True)
class Reviewed:
    task: asyncio.Task[Any] | None
    expires: float
    account: str
    body: dict[str, Any]
    token: str


class Tastytrade:
    name = NAME
    fills_snapshot = True
    label = "tastytrade"
    execution_quotes = False

    def __init__(
        self,
        http: Http,
        client_secret: str,
        refresh_token: str,
        environment: str,
        account: str = "",
        client_id: str = "",
    ) -> None:
        environment = environment.strip().lower()
        if environment not in ORIGINS:
            raise ValueError(wording.say("tastytrade 环境请填写 sandbox 或 production"))
        if not all(_credentials(value) for value in (client_secret, refresh_token)) or (
            client_id and not _credentials(client_id)
        ):
            raise ValueError(wording.say("tastytrade 的 OAuth 凭证格式无效"))
        suffix = account.strip().upper()
        if suffix and not ACCOUNT.fullmatch(suffix):
            raise ValueError(wording.say("tastytrade 账户尾号格式无效"))
        self._http = http
        self._origin = ORIGINS[environment]
        self._environment = environment
        self._suffix = suffix
        self._grant = {
            "grant_type": "refresh_token",
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        }
        if client_id:
            self._grant["client_id"] = client_id
        self._token = ""
        self._token_until = 0.0
        self._next_request = 0.0
        self._oauth_lock = asyncio.Lock()
        self._account_lock = asyncio.Lock()
        self._chosen: dict[str, Any] = {}
        self._authority = ""
        self.order_stream_state = "off"
        self._held: list[dict[str, Any]] = []
        self._reviewed: ContextVar[Reviewed | None] = ContextVar("tastytrade_reviewed", default=None)

    def _message(self, error: Any) -> str:
        """Provider text is display data. Never repeat OAuth secrets, bearer tokens or account numbers."""
        row = _mapping(error)
        text = row.get("message") or row.get("code")
        said = " ".join(text.split()) if isinstance(text, str) else ""
        for value in (*self._grant.values(), self._token, self._chosen.get("account-number")):
            if value:
                said = said.replace(value, "••••")
        return said[:200]

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str = "",
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if time.monotonic() < self._next_request:
            raise SourceError(self.name, wording.say("请求过于频繁或额度已用完"), 429)
        headers = {"Accept": "application/json", "User-Agent": "QuantPixie-Advisor/1.0"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if path.startswith("/accounts/") and "/orders" in path:
            headers["Accept-Version"] = ORDER_API_VERSION
        response = await self._http.request(
            method,
            self._origin + path,
            source=self.name,
            params=params or {},
            json=body,
            headers=headers,
            follow_redirects=False,
            attempts=3 if method == "GET" else 1,
            return_statuses=(429,),
        )
        if response.status_code == 429:
            delay = finite(response.headers.get("Retry-After"))
            self._next_request = max(
                self._next_request, time.monotonic() + max(1, delay if delay is not None else 60)
            )
        return response

    def _json(self, response: httpx.Response, *, oauth: bool = False) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not response.is_success:
            error = _mapping(_mapping(payload).get("error"))
            detail = ""
            if not oauth:
                entries = error.get("errors")
                lines = [self._message(error)]
                if isinstance(entries, list):
                    lines.extend(self._message(row) for row in entries[:5])
                detail = "; ".join(dict.fromkeys(filter(None, lines)))
            if oauth and response.status_code in (400, 401, 403):
                detail = wording.say("tastytrade 拒绝了 OAuth 凭证，请核对环境和个人授权")
            raise SourceError(
                self.name, f"HTTP {response.status_code} {detail}".strip(), response.status_code
            )
        if not isinstance(payload, dict) or payload.get("error"):
            raise SourceError(self.name, wording.say(MALFORMED))
        return payload

    async def _access(self) -> str:
        async with self._oauth_lock:
            if self._token and time.monotonic() + 30 < self._token_until:
                return self._token
            response = await self._request("POST", "/oauth/token", body=self._grant)
            row = self._json(response, oauth=True)
            token = row.get("access_token")
            delay = finite(row.get("expires_in", 900))
            if not isinstance(token, str) or not _credentials(token) or delay is None or delay <= 30:
                raise SourceError(self.name, wording.say(MALFORMED))
            self._token, self._token_until = token, time.monotonic() + min(delay, 900)
            return token

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        token = await self._access()
        response = await self._request("GET", path, params=params, token=token)
        if response.status_code == 401:
            if self._token == token:
                self._token_until = 0
            response = await self._request("GET", path, params=params, token=await self._access())
        return self._json(response)

    def _data(self, payload: dict[str, Any]) -> dict[str, Any]:
        value = payload.get("data")
        if not isinstance(value, dict):
            raise SourceError(self.name, wording.say(MALFORMED))
        return value

    def _items(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        rows = self._data(payload).get("items")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SourceError(self.name, wording.say(MALFORMED))
        return rows

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": f"tastytrade · {self._environment}", "options": wording.say("不提供")}

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def chart_session(self) -> tuple[str, str]:
        """Only an entitled DXLink host receives a quote token. No OAuth bearer on this socket.
        https://developer.tastytrade.com/docs/guides/stream-market-data/
        """
        if self._environment != "production":
            raise SourceError(self.name, wording.say("tastytrade 模拟盘行情有延迟，不可用作实时图表"), 403)
        data = self._data(await self._get("/api-quote-tokens"))
        url, token = data.get("dxlink-url"), data.get("token")
        if (
            not isinstance(url, str)
            or not isinstance(token, str)
            or not _credentials(token)
            or data.get("level") == "demo"
        ):
            raise SourceError(self.name, wording.say(MALFORMED), 403)
        link = urlsplit(url)
        if (
            link.scheme != "wss"
            or not re.fullmatch(r"(?:[A-Za-z0-9-]+\.)+dxfeed\.com(?::443)?", link.netloc)
            or link.path.rstrip("/") != "/realtime"
            or link.query
            or link.fragment
        ):
            raise SourceError(self.name, wording.say(MALFORMED), 403)
        return url, token

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """https://developer.tastytrade.com/reference/market-data/getMarketDataByType/

        REST uses dashed keys. Its published example also uses camel case. Do not
        mix last, mark, theoretical price, last-ext or a previous close.
        """
        wanted = list(dict.fromkeys(symbols))
        found = {}
        for offset in range(0, len(wanted), 100):
            batch = wanted[offset : offset + 100]
            data = await self._get("/market-data/by-type", {"equity": ",".join(batch)})
            for row in self._items(data):
                symbol = row.get("symbol")
                price = positive(row.get("last"))
                if (
                    symbol not in batch
                    or not price
                    or row.get("instrument-type", row.get("instrumentType")) != "Equity"
                ):
                    continue
                previous = positive(row.get("prev-close", row.get("prevClose")))
                at = moment(row.get("last-trade-time", row.get("lastTradeTime")), 1000)
                updated = _date(row.get("updated-at", row.get("updatedAt")))
                found[symbol] = {
                    "price": price,
                    "prev_close": previous,
                    "change_pct": pct_change(price, previous),
                    "as_of": iso(at) if at else None,
                    "day_volume": finite(row.get("volume")),
                    "bid": positive(row.get("bid")),
                    "ask": positive(row.get("ask")),
                    "quote_at": iso(updated) if updated else None,
                }
        return found

    def _pages(self, payload: dict[str, Any]) -> int:
        pages = finite(_mapping(payload.get("pagination")).get("total-pages"))
        if pages is not None and (pages < 0 or not pages.is_integer()):
            raise SourceError(self.name, wording.say(MALFORMED))
        return int(pages or 0)

    async def _account(self, *, recheck: bool = False) -> str:
        async with self._account_lock:
            pinned = self._chosen.get("account-number")
            if pinned and not recheck:
                return pinned
            response = await self._get("/customers/me/accounts")
            if self._pages(response) > 1:
                raise SourceError(self.name, wording.say(MALFORMED))
            available = [
                (row, account)
                for row in self._items(response)
                if (account := _mapping(row.get("account"))).get("is-closed") is False
                and isinstance(account.get("account-number"), str)
                and ACCOUNT.fullmatch(account["account-number"])
                and (not self._suffix or account["account-number"].upper().endswith(self._suffix))
            ]
            if len(available) != 1 or (pinned and available[0][1]["account-number"] != pinned):
                raise SourceError(
                    self.name, wording.say("无法确定唯一的 tastytrade 账户，请核对账户尾号"), 409
                )
            access, self._chosen = available[0]
            self._authority = str(access.get("authority-level") or "").lower()
            return self._chosen["account-number"]

    def _may_trade(self) -> None:
        # One independently verified authority per personal account. Dry-run also checks the trade scope.
        if self._authority != "owner":
            raise SourceError(self.name, wording.say("tastytrade 下单和撤单需要账户所有者权限"), 403)

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """Subscribe to a single brokerage account. Only order notices wake a REST refresh.
        https://developer.tastytrade.com/docs/guides/stream-account-updates/
        """
        self.order_stream_state = "connecting"
        host = (
            "streamer.tastyworks.com" if self._environment == "production" else "streamer.cert.tastyworks.com"
        )
        try:
            account = await self._account()
            async with socket("wss://" + host) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "action": "connect",
                            "value": [account],
                            "auth-token": f"Bearer {await self._access()}",
                            "request-id": 2,
                        }
                    )
                )
                async with asyncio.timeout(15):
                    ack = json.loads(await ws.recv())
                if (
                    not isinstance(ack, dict)
                    or ack.get("action") != "connect"
                    or ack.get("status") != "ok"
                    or ack.get("value") != [account]
                ):
                    self.order_stream_state = "refused"
                    return
                self.order_stream_state = "connected"
                next_ping = time.monotonic() + 30
                while True:
                    if time.monotonic() >= next_ping:
                        await ws.send(
                            json.dumps(
                                {
                                    "action": "heartbeat",
                                    "auth-token": f"Bearer {await self._access()}",
                                    "request-id": 1,
                                }
                            )
                        )
                        next_ping = time.monotonic() + 30
                    try:
                        async with asyncio.timeout(max(0, next_ping - time.monotonic())):
                            frame = await ws.recv()
                    except TimeoutError:
                        continue
                    event = json.loads(frame)
                    if not isinstance(event, dict):
                        continue
                    if event.get("action") == "heartbeat" and event.get("status") != "ok":
                        return
                    data = event.get("data")
                    if (
                        event.get("type") == "Order"
                        and isinstance(data, dict)
                        and data.get("account-number") == account
                        and data.get("id")
                    ):
                        self.order_stream_state = "live"
                        symbol = data.get("underlying-symbol")
                        yield {
                            "event": "update",
                            "order": {"symbol": symbol if isinstance(symbol, str) else None},
                        }
        except SourceError as error:
            self.order_stream_state = "refused" if error.status in (401, 403) else "down"
        finally:
            if self.order_stream_state != "refused":
                self.order_stream_state = "down"

    async def history(self, period: str) -> list[dict[str, Any]]:
        """EOD snapshots only. The same envelope can also carry the current balance.
        https://developer.tastytrade.com/reference/balances-and-positions/getAccountsAccountNumberBalanceSnapshots/
        """
        number = await self._account()
        end = market_day()
        start = history_start(period, end)
        filters = {
            "time-of-day": "EOD",
            "start-date": start.isoformat(),
            "end-date": end.isoformat(),
            "per-page": PAGE_SIZE,
        }
        points = []
        for page in range(PAGE_LIMIT):
            result = await self._get(f"/accounts/{number}/balance-snapshots", filters | {"page-offset": page})
            rows = self._items(result)
            for row in rows:
                if row.get("account-number") != number:
                    raise SourceError(self.name, wording.say(MALFORMED))
                if row.get("time-of-day") == "EOD":
                    points.append((row.get("snapshot-date"), row.get("net-liquidating-value")))
            pages = self._pages(result)
            if (pages and page + 1 >= pages) or (not pages and len(rows) < PAGE_SIZE):
                return equity_days(self.name, points, start, end)
            if not rows:
                break
        raise SourceError(self.name, wording.say(MALFORMED))

    async def account(self) -> dict[str, Any]:
        number = await self._account(recheck=True)
        row = self._data(await self._get(f"/accounts/{number}/balances", {"currency": "USD"}))
        if row.get("account-number") != number or row.get("currency") not in (None, "USD"):
            raise SourceError(self.name, wording.say(MALFORMED))
        account = {
            "id": f"{self.name}:{self._environment}:{number}",
            "number": number,
            "paper": self._environment == "sandbox",
            "currency": "USD",
            "last_equity": None,
            "equity": finite(row.get("net-liquidating-value")),
            "cash": finite(row.get("cash-balance")),
            "buying_power": finite(row.get("equity-buying-power")),
            "maintenance_margin": finite(row.get("maintenance-requirement")),
            "options_buying_power": finite(row.get("derivative-buying-power")),
        }
        if self._chosen.get("margin-or-cash") == "Cash":
            account["margin_multiplier"] = 1
        return account

    async def positions(self) -> list[dict[str, Any]]:
        self._held = []  # a failed read must not leave a stale protective position in the adapter
        number = await self._account()
        response = await self._get(
            f"/accounts/{number}/positions",
            {
                "include-marks": "true",
                "net-positions": "true",
            },
        )
        if self._pages(response) > 1:
            raise SourceError(self.name, wording.say(POSITION_ERROR))
        shares, options = [], []
        for row in self._items(response):
            kind = row.get("instrument-type")
            if row.get("account-number") != number or not isinstance(kind, str):
                raise SourceError(self.name, wording.say(POSITION_ERROR))
            if kind not in ("Equity", "Equity Option"):
                continue
            quantity = _position_quantity(row)
            if not quantity:
                continue
            symbol = row.get("symbol")
            if not isinstance(symbol, str) or not symbol:
                raise SourceError(self.name, wording.say(POSITION_ERROR))
            multiplier = finite(row.get("multiplier"))
            mark = finite(row.get("mark-price")) or finite(row.get("mark"))
            cost = finite(row.get("average-open-price"))
            if kind == "Equity Option":
                contract = "".join(symbol.split())
                terms = contract_terms(contract)
                if (
                    terms is None
                    or multiplier != 100
                    or terms["underlying"] != row.get("underlying-symbol")
                    or row.get("deliverable-type") not in (None, "Equity")
                ):
                    # A nonstandard short call could encumber stock. Do not silently assume it is absent.
                    raise SourceError(self.name, wording.say(POSITION_ERROR))
                options.append(
                    terms
                    | {
                        "contract": contract,
                        "contracts": quantity,
                        "available": None,
                        "cost": cost,
                        "price": mark,
                        "market_value": mark * quantity * 100 if mark is not None else None,
                        "unrealised_pl": (mark - cost) * quantity * 100
                        if mark is not None and cost is not None
                        else None,
                    }
                )
            else:
                pl = (mark - cost) * quantity if mark is not None and cost is not None else None
                shares.append(
                    {
                        "symbol": symbol,
                        "shares": quantity,
                        "available": None,
                        "cost_basis": cost,
                        "price": mark,
                        "market_value": mark * quantity if mark is not None else None,
                        "unrealised_pl": pl,
                        "unrealised_pct": pl / (cost * abs(quantity)) * 100
                        if pl is not None and cost
                        else None,
                        "day_change_pct": None,
                    }
                )
        self._held = options
        return shares

    def held_options(self) -> list[dict[str, Any]]:
        return list(self._held)

    async def clock(self) -> dict[str, Any]:
        now = utcnow()
        data = self._data(
            await self._get("/market-time/equities/sessions/current", {"current-time": iso(now)})
        )
        opened, closed = _date(data.get("open-at")), _date(data.get("close-at"))
        if opened is None or closed is None or opened >= closed:
            raise SourceError(self.name, wording.say(MALFORMED))
        upcoming = opened if now < opened else _date(_mapping(data.get("next-session")).get("open-at"))
        return {"open": opened <= now < closed, "next_open": iso(upcoming) if upcoming else None}

    def _equity(self, row: dict[str, Any], number: str) -> list[dict[str, Any]]:
        legs = row.get("legs")
        if (
            row.get("account-number") != number
            or not isinstance(legs, list)
            or not legs
            or any(
                not isinstance(leg, dict)
                or not isinstance(leg.get("instrument-type"), str)
                or not leg["instrument-type"]
                for leg in legs
            )
        ):
            raise SourceError(self.name, wording.say(MALFORMED))
        return [leg for leg in legs if leg["instrument-type"] == "Equity"]

    def _order(self, row: dict[str, Any], leg: dict[str, Any]) -> dict[str, Any]:
        order_id, symbol = str(row.get("id") or ""), leg.get("symbol")
        side = SIDES.get(str(leg.get("action") or ""))
        quantity = finite(leg.get("quantity"))
        raw_status = row.get("status")
        if not (
            ORDER_ID.fullmatch(order_id)
            and isinstance(symbol, str)
            and symbol
            and side
            and quantity is not None
            and quantity > 0
            and isinstance(raw_status, str)
            and raw_status
        ):
            raise SourceError(self.name, wording.say(MALFORMED))
        status = TERMINAL.get(raw_status, "new")
        remaining = finite(leg.get("remaining-quantity"))
        if status == "filled":
            filled = quantity
        elif status == "new" and remaining is not None and 0 <= remaining <= quantity:
            filled = quantity - remaining
        elif status != "new":
            # At terminal cancellation the leg's remaining quantity need not represent unfilled shares.
            fills = leg.get("fills")
            if not isinstance(fills, list) or any(
                finite(_mapping(fill).get("quantity")) is None for fill in fills
            ):
                raise SourceError(self.name, wording.say(MALFORMED))
            filled = sum(finite(fill["quantity"]) or 0.0 for fill in fills)
        else:
            filled = 0.0  # reserve the entire amount when a working order omits remaining-quantity
        if not 0 <= filled <= quantity:
            raise SourceError(self.name, wording.say(MALFORMED))
        if status == "new" and 0 < filled < quantity:
            status = "partially_filled"
        if status == "canceled" and row.get("replacing-order-id"):
            status = "replaced"
        tif = str(row.get("time-in-force") or "")
        tag = row.get("external-identifier")
        complex_order = row.get("complex-order-id") or row.get("complex-order-tag") or len(row["legs"]) != 1
        placed = {
            "id": order_id,
            "client_order_id": tag if isinstance(tag, str) else None,
            "symbol": symbol,
            "side": side,
            "type": ORDER_TYPES.get(str(row.get("order-type") or ""), "other"),
            "status": status,
            "shares": quantity,
            "filled": filled,
            "limit_price": finite(row.get("price")) or None,
            "stop_price": finite(row.get("stop-trigger")) or None,
            "time_in_force": "gtc" if tif.startswith("GTC") else "day",
            "extended_hours": "Ext" in tif,
            "order_class": "complex" if complex_order else "simple",
            "submitted_at": row.get("received-at"),
            "legs": [],
        }
        if status == "rejected":
            reason = self._message({"message": row.get("reject-reason")})
            if reason:
                placed["detail"] = reason
        return placed

    async def _order_rows(
        self, path: str, filters: dict[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        seen: set[str] = set()
        for page in range(PAGE_LIMIT):
            payload = await self._get(path, (filters or {}) | {"page-offset": page, "per-page": PAGE_SIZE})
            rows = self._items(payload)
            ids = {str(row.get("id") or "") for row in rows}
            if "" in ids or seen.intersection(ids) or len(ids) != len(rows):
                raise SourceError(self.name, wording.say(MALFORMED))
            seen.update(ids)
            for row in rows:
                yield row
            pages = self._pages(payload)
            if (pages and page + 1 >= pages) or (not pages and len(rows) < PAGE_SIZE):
                return
            if not rows:
                break
        raise SourceError(self.name, wording.say("tastytrade 订单列表读取不完整"))

    async def fills(self, known: str = "", pages: int = 10) -> list[dict[str, Any]]:
        """Individual equity executions on orders in the last 30 days, including partials.
        https://developer.tastytrade.com/reference/orders/getAccountsAccountNumberOrders/
        https://developer.tastytrade.com/reference/orders/getAccountsAccountNumberOrdersId/
        """
        number = await self._account()
        filters = {
            "start-date": (market_day() - timedelta(days=30)).isoformat(),
            "underlying-instrument-type": "Equity",
            "sort": "Desc",
            "per-page": PAGE_SIZE,
        }
        found = Executions(self.name)
        for page in range(pages):
            result = await self._get(f"/accounts/{number}/orders", filters | {"page-offset": page})
            orders = self._items(result)
            for row in orders:
                for leg in self._equity(row, number):
                    for fill in found.rows(leg.get("fills")):
                        found.add(
                            execution=fill.get("fill-id") or fill.get("ext-exec-id"),
                            order=row.get("id"),
                            at=fill.get("filled-at"),
                            symbol=leg.get("symbol"),
                            side=SIDES.get(str(leg.get("action"))),
                            shares=fill.get("quantity"),
                            price=fill.get("fill-price"),
                        )
            total = self._pages(result)
            if (total and page + 1 >= total) or (not total and len(orders) < PAGE_SIZE):
                break
        return found.newest(known)

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        number = await self._account()
        orders = []
        async for row in self._order_rows(f"/accounts/{number}/orders/live"):
            if row.get("status") in TERMINAL:
                continue
            for leg in self._equity(row, number):
                if symbol and leg.get("symbol") != symbol:
                    continue
                orders.append(self._order(row, leg))
        return sorted(orders, key=lambda order: str(order["submitted_at"] or ""), reverse=True)

    def unsupported(self, request: dict[str, Any]) -> str | None:
        kind, tif = request.get("type"), request.get("time_in_force")
        if request.get("order_class", "simple") != "simple" or any(
            key in request for key in ("legs", "take_profit", "stop_loss", "replaces")
        ):
            return wording.say("tastytrade 看板只提交单腿股票委托，不支持组合单或随单止盈止损")
        if not isinstance(kind, str) or kind not in ORDERS or tif not in ("day", "gtc"):
            return wording.say("tastytrade 看板只支持当日有效或撤销前有效的市价、限价、止损和止损限价单")
        if kind == "market" and tif != "day":
            return wording.say("tastytrade 市价单只能当日有效")
        if request.get("extended_hours") and kind != "limit":
            return wording.say("tastytrade 看板的盘前盘后委托只支持限价单")
        quantity = finite(request.get("qty"))
        if quantity is None or quantity <= 0 or not quantity.is_integer():
            return wording.say("tastytrade 看板只提交整股委托")
        return None

    def _body(self, request: dict[str, Any]) -> dict[str, Any]:
        if problem := self.unsupported(request):
            raise SourceError(self.name, problem, 422)
        tag, symbol, side = (request.get(key) for key in ("client_order_id", "symbol", "side"))
        if (
            not isinstance(tag, str)
            or not SAFE_ID.fullmatch(tag)
            or not isinstance(symbol, str)
            or not TICKER.fullmatch(symbol)
            or side not in ("buy", "sell")
        ):
            raise SourceError(self.name, wording.say("tastytrade 股票委托缺少有效的代码、方向或编号"), 422)
        buying = side == "buy"
        gtc, extended = request["time_in_force"] == "gtc", bool(request.get("extended_hours"))
        tif = ("GTC Ext" if gtc else "Ext") if extended else ("GTC" if gtc else "Day")
        kind = request["type"]
        body = {
            "external-identifier": tag,
            "time-in-force": tif,
            "order-type": ORDERS[kind],
            "source": "QuantPixie-Advisor",
            "advanced-instructions": {"strict-position-effect-validation": True},
            "legs": [
                {
                    "instrument-type": "Equity",
                    "symbol": symbol,
                    "quantity": int(float(request["qty"])),
                    "action": "Buy to Open" if buying else "Sell to Close",
                }
            ],
        }
        for needs, source, dest in (
            (("limit", "stop_limit"), "limit_price", "price"),
            (("stop", "stop_limit"), "stop_price", "stop-trigger"),
        ):
            if kind in needs:
                amount = finite(request.get(source))
                if amount is None or amount <= 0:
                    raise SourceError(self.name, wording.say("tastytrade 委托的限价或止损触发价无效"), 422)
                body[dest] = str(request[source])
        if "price" in body:
            body["price-effect"] = "Debit" if buying else "Credit"
        return body

    def _same_order(self, row: dict[str, Any], body: dict[str, Any]) -> bool:
        """A broker preflight can rewrite terms; a different proposal cannot clear this ticket."""
        legs = row.get("legs")
        if not isinstance(legs, list) or len(legs) != 1 or not isinstance(legs[0], dict):
            return False
        leg, sent = legs[0], body["legs"][0]
        return (
            row.get("time-in-force") == body["time-in-force"]
            and row.get("order-type") == body["order-type"]
            and (finite(row.get("price")) or None) == finite(body.get("price"))
            and (finite(row.get("stop-trigger")) or None) == finite(body.get("stop-trigger"))
            and finite(leg.get("quantity")) == sent["quantity"]
            and all(leg.get(key) == sent[key] for key in ("instrument-type", "symbol", "action"))
            and ("price-effect" not in body or row.get("price-effect") == body["price-effect"])
        )

    async def review_order(self, request: dict[str, Any]) -> list[str]:
        """A clean dry run authorizes one exact wire body for the current desk task.

        Desk calls this before showing a confirmation and, separately, before making its final
        provider and enablement checks. No preflight/auth I/O is inserted after those checks.
        """
        self._reviewed.set(None)
        body = self._body(request)
        number = await self._account(recheck=True)
        self._may_trade()
        token = await self._access()
        data = self._data(
            self._json(
                await self._request(
                    "POST",
                    f"/accounts/{number}/orders/dry-run",
                    token=token,
                    body=body,
                )
            )
        )
        for key in ("warnings", "errors"):
            entries = data.get(key, [])
            if not isinstance(entries, list):
                raise SourceError(self.name, wording.say(MALFORMED))
            if entries:
                message = "; ".join(filter(None, (self._message(row) for row in entries[:5])))
                raise SourceError(
                    self.name,
                    wording.say(
                        "tastytrade 订单预检未通过：{reason}", reason=message or wording.say(MALFORMED)
                    ),
                    422,
                )
        if not self._same_order(_mapping(data.get("order")), body):
            raise SourceError(self.name, wording.say(MALFORMED))
        self._reviewed.set(
            Reviewed(asyncio.current_task(), time.monotonic() + PREVIEW_SECONDS, number, body, token)
        )
        return []

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        body = self._body(request)
        review = self._reviewed.get()
        self._reviewed.set(None)
        if (
            review is None
            or review.task is not asyncio.current_task()
            or review.expires < time.monotonic()
            or review.body != body
            or review.account != self._chosen.get("account-number")
            or self._token_until <= time.monotonic() + 5
            or review.token != self._token
        ):
            raise SourceError(self.name, wording.say(NO_PREFLIGHT), undelivered=True)
        self._may_trade()
        tag = body["external-identifier"]
        try:
            data = self._data(
                self._json(
                    await self._request(
                        "POST",
                        f"/accounts/{review.account}/orders",
                        token=review.token,
                        body=body,
                    )
                )
            )
            row = _mapping(data.get("order"))
            legs = self._equity(row, review.account)
            if len(legs) != 1 or row.get("external-identifier") != tag or not self._same_order(row, body):
                raise SourceError(self.name, wording.say(MALFORMED))
            order = self._order(row, legs[0])
        except SourceError as error:
            if error.refused or error.undelivered:
                raise
            try:
                order = await self.find_order(tag)
            except SourceError:
                order = None
            if order is None or (
                order["symbol"],
                order["side"],
                order["shares"],
                order["type"],
                order["limit_price"],
                order["stop_price"],
                order["time_in_force"],
                order["extended_hours"],
            ) != (
                request["symbol"],
                request["side"],
                finite(request["qty"]),
                request["type"],
                finite(request.get("limit_price")),
                finite(request.get("stop_price")),
                request["time_in_force"],
                bool(request.get("extended_hours")),
            ):
                raise SourceError(self.name, wording.say("提交后没有收到答复")) from error
        if order["status"] == "rejected":
            raise SourceError(self.name, order.get("detail") or wording.say("tastytrade 拒绝了这笔订单"), 422)
        return order

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        if not SAFE_ID.fullmatch(client_order_id):
            return None
        number = await self._account()
        paths = [
            (f"/accounts/{number}/orders/live", {}),
            (f"/accounts/{number}/orders", {"start-date": (market_day() - timedelta(days=101)).isoformat()}),
        ]
        for path, filters in paths:
            matched = []
            async for row in self._order_rows(path, filters):
                if row.get("external-identifier") != client_order_id:
                    continue
                legs = self._equity(row, number)
                if len(legs) != 1 or len(row["legs"]) != 1:
                    raise SourceError(self.name, wording.say(MALFORMED))
                matched.append(self._order(row, legs[0]))
            if len(matched) > 1:
                raise SourceError(self.name, wording.say("tastytrade 返回多笔相同编号的订单，无法核对结果"))
            if matched:
                return matched[0]
        return None  # being absent in these lists does not prove an order did not reach the broker

    async def cancel_order(self, order_id: str) -> None:
        if not ORDER_ID.fullmatch(order_id):
            raise SourceError(self.name, wording.say(MALFORMED), 422)
        try:
            number = await self._account(recheck=True)
            self._may_trade()
            path = f"/accounts/{number}/orders/{order_id}"
            row = self._data(await self._get(path))
            legs = self._equity(row, number)
            if (
                len(legs) != 1
                or str(row.get("id")) != order_id
                or row.get("cancellable") is not True
                or (self._order(row, legs[0])["order_class"] != "simple" or row.get("status") in TERMINAL)
            ):
                raise SourceError(self.name, wording.say("tastytrade 没有可从看板撤销的这笔股票订单"), 409)
            token = await self._access()
        except SourceError as error:
            if error.refused:
                raise
            raise SourceError(
                self.name, wording.say("撤单前没能读到券商订单，撤单没有发出"), undelivered=True
            ) from error
        response = self._json(await self._request("DELETE", path, token=token))
        reported = self._data(response)
        if (
            reported.get("account-number") != number
            or str(reported.get("id")) != order_id
            or reported.get("status") not in ("Cancel Requested", "Cancelled", "Canceled")
        ):
            raise SourceError(self.name, wording.say(MALFORMED))  # whether it cancelled stays unknown
