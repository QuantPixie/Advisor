"""Webull US retail OpenAPI, as documented on 2026-12-11.

The app key and secret sign the exact REST request. If the application has token checking enabled,
the reader requests a token from Settings and authorizes it in the Webull App. No order write is
retried. The confirmation names one Webull client order ID, including when its response is lost.

Verified with stand-ins based on the official v3 schemas and HMAC-SHA256 example. Customer
credentials and sandbox execution are unverified. The retail stocks data subscription is for
Non-Display use, so this adapter is connected as a broker.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid
from collections import deque
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .. import wording
from ..util import finite, iso, utcnow
from . import Http, SourceError

if TYPE_CHECKING:
    from ..store import Store

HOST = "api.webull.com"
CONFIG = "/openapi/config"
AUTH = "/auth/tokens"
ACCOUNTS = "/trading/accounts/list"
BALANCE = "/trading/assets/balances/get"
POSITIONS = "/trading/assets/positions/list"
ORDERS = "/trading/orders"
OPEN = f"{ORDERS}/open-orders/list"
HISTORY = f"{ORDERS}/historical-orders/list"
DETAIL = f"{ORDERS}/get"
PLACE = f"{ORDERS}/place"
CANCEL = f"{ORDERS}/cancel"
WINDOWS = {ACCOUNTS: (10, 30), **dict.fromkeys((BALANCE, POSITIONS, OPEN, HISTORY, DETAIL), (2, 2))}
CASH_MARGIN = frozenset({"INDIVIDUAL_CASH", "INDIVIDUAL_MARGIN"})
ORDER_NAMESPACE = uuid.UUID("36b52a40-32ea-4c77-9187-ca05233faca3")
TYPES = {"limit": "LIMIT", "market": "MARKET", "stop": "STOP_LOSS", "stop_limit": "STOP_LOSS_LIMIT"}
TYPE_NAMES = {theirs: ours for ours, theirs in TYPES.items()}
STATUSES = {
    "PARTIAL_FILLED": "partially_filled",
    "PARTIALLY_FILLED": "partially_filled",
    "FILLED": "filled",
    "CANCELLED": "canceled",
    "CANCELED": "canceled",
    "EXPIRED": "expired",
    "REJECTED": "rejected",
    "FAILED": "rejected",
}
WORKING = {"new", "partially_filled"}
ANOTHER_PAGE_LIMIT = 20
BAD_REPLY = "无法识别 Webull 的答复"
NEEDS_TOKEN = "请在设置中完成 Webull App 验证，再读取账户"
ACCOUNT_REFUSED = "未能唯一识别 Webull 个人现金或保证金账户，请核对账户号尾号"
UNKNOWN_ORDER = "Webull 未确认订单结果，请按原编号核对"
TOKEN_STATES = frozenset({"NORMAL", "PENDING", "INVALID", "EXPIRED"})


def signature(path: str, params: dict[str, str], headers: dict[str, str], body: bytes, secret: str) -> str:
    """The Webull signature recipe; the body bytes here are the bytes sent over HTTP."""
    signed = params | headers
    contents = path + "&" + "&".join(f"{key}={value}" for key, value in sorted(signed.items()))
    if body:
        contents += "&" + hashlib.sha256(body).hexdigest().upper()
    digest = hmac.digest(f"{secret}&".encode(), quote(contents, safe="").encode(), "sha256")
    return base64.b64encode(digest).decode()


def client_order_id(confirmation: str) -> str:
    """One reproducible ID, within the vendor's 32-character limit."""
    return uuid.uuid5(ORDER_NAMESPACE, confirmation).hex


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SourceError("webull", wording.say(BAD_REPLY))
    return value


def _listed(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise SourceError("webull", wording.say(BAD_REPLY))
    return [_object(row) for row in value]


def _vendor_time(value: Any) -> str | None:
    if isinstance(value, str) and "T" in value:
        try:
            stamp = datetime.fromisoformat(value)
            return iso(stamp) if stamp.utcoffset() is not None else None
        except ValueError:
            return None
    stamp = finite(value)
    if stamp is not None and stamp > 0:
        try:
            return iso(datetime.fromtimestamp(stamp / 1000, UTC))
        except (ValueError, OverflowError, OSError):
            pass
    return None


class Webull:
    name = "webull"
    label = "Webull (US)"

    def __init__(self, http: Http, app_key: str, app_secret: str, account: str = "") -> None:
        key, secret = app_key.strip(), app_secret.strip()
        if not key or not secret or any(letter.isspace() for letter in key + secret):
            raise ValueError(wording.say("密钥里不能有空格或换行"))
        self._http, self._key, self._secret, self._wanted = http, key, secret, account.strip()
        self._chosen: dict[str, Any] | None = None
        self._store: Store | None = None
        self._token: dict[str, Any] = {}
        self._requires_token: bool | None = None
        self._verification = asyncio.Lock()
        self._started: dict[str, deque[float]] = {}
        self._clients: dict[str, str] = {}  # the broker's order ID -> the client ID it may cancel by

    def persist_tokens(self, store: Store) -> None:
        """The private database, bound to this exact application and vendor host."""
        self._store = store
        self._token = store.cache_get(self._token_slot()) or {}

    def _token_slot(self) -> str:
        key = hmac.digest(self._secret.encode(), f"{HOST}\n{self._key}".encode(), "sha256")
        return f"webull-auth:{key.hex()}"

    async def _pace(self, path: str) -> None:
        limit, seconds = WINDOWS.get(path, (8, 10))
        times = self._started.setdefault(path, deque())
        while True:
            now = time.monotonic()
            while times and now - times[0] >= seconds:
                times.popleft()
            if len(times) < limit:
                times.append(now)
                return
            await asyncio.sleep(seconds - (now - times[0]))

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        token: str = "",
    ) -> Any:
        await self._pace(path)
        query, data = (
            params or {},
            json.dumps(body, separators=(",", ":")).encode() if body is not None else b"",
        )
        signed = {
            "host": HOST,
            "x-app-key": self._key,
            "x-signature-version": "1.0",
            "x-signature-algorithm": "HMAC-SHA256",
            "x-signature-nonce": uuid.uuid4().hex,
            "x-timestamp": iso(utcnow()),
        }
        headers = signed | {
            "x-signature": signature(path, query, signed, data, self._secret),
            "x-version": "v3",
        }
        if token:
            headers["x-access-token"] = token
        if data:
            headers["Content-Type"] = "application/json"
        # Every request gets its own signed nonce. Writes never go twice even after a network error.
        response = await self._http.request(
            method,
            f"https://{HOST}{path}",
            source=self.name,
            attempts=1,
            follow_redirects=False,
            params=query,
            content=data or None,
            headers=headers,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.is_success:
            return payload
        code = (payload or {}).get("error_code") if isinstance(payload, dict) else None
        message = (payload or {}).get("message") if isinstance(payload, dict) else None
        status = response.status_code
        if (
            path == DETAIL
            and status == 417
            and code == "OPENAPI_PARAM_ERR"
            and message == "Order not present."
        ):
            return None  # the lookup found nothing; it says nothing about the original submission
        if path == PLACE and status == 417:
            # Webull uses 417 for business problems. A duplicate or otherwise unidentified result is
            # not sufficient evidence that there is nothing under the original confirmation ID.
            if code not in ("INVALID_PARAMETER", "ILLEGAL_PARAMETER") or "exist" in str(message).lower():
                raise SourceError(self.name, wording.say(UNKNOWN_ORDER))
        if status == 401 and path not in (CONFIG, f"{AUTH}/create", f"{AUTH}/check"):
            self._requires_token = None
        if code == "NO_AVAILABLE_DEVICE":
            raise SourceError(
                self.name, wording.say("Webull 没有可验证的设备，请在 Webull App 中绑定受信任的设备"), status
            )
        # Upstream error text can include account identifiers. Use only the documented code when safe.
        safe = code if isinstance(code, str) and len(code) <= 64 and code.replace("_", "").isalnum() else ""
        raise SourceError(self.name, f"HTTP {status} {safe}".rstrip(), status)

    async def _token_required(self) -> bool:
        if self._requires_token is None:
            body = _object(await self._send("GET", CONFIG))
            needed = body.get("token_check_enabled")
            if not isinstance(needed, bool):
                raise SourceError(self.name, wording.say(BAD_REPLY))
            self._requires_token = needed
        return self._requires_token

    def _token_state(self) -> str:
        if not self._token:
            return "NONE"
        received = finite(self._token.get("requested"))
        if self._token["status"] == "PENDING" and received is not None and time.time() > received + 300:
            return "EXPIRED"
        expires = finite(self._token.get("expires_at"))
        if expires is not None and expires <= time.time() * 1000:
            return "EXPIRED"
        return self._token["status"]

    def _save_token(self, payload: Any, *, requested: float) -> str:
        row = _object(payload)
        status, token = row.get("status"), row.get("token") or self._token.get("token")
        if not isinstance(status, str) or status not in TOKEN_STATES:
            raise SourceError(self.name, wording.say(BAD_REPLY))
        if status in ("PENDING", "NORMAL") and (not isinstance(token, str) or not token):
            raise SourceError(self.name, wording.say(BAD_REPLY))
        self._token = {
            "status": status,
            "token": token if status in ("PENDING", "NORMAL") else "",
            "expires_at": finite(row.get("expires_at")),
            "requested": requested,
        }
        if self._store:
            self._store.cache_put(self._token_slot(), self._token)
        return self._token_state()

    async def verify_token(self, *, begin: bool = False) -> str:
        """Begin an explicit Webull App verification, or check it. Return only the status."""
        async with self._verification:
            self._requires_token = None
            if not await self._token_required():
                return "NOT_REQUIRED"
            status = self._token_state()
            if begin and status not in ("PENDING", "NORMAL"):
                body = await self._send("POST", f"{AUTH}/create")
                return self._save_token(body, requested=time.time())
            if status not in ("PENDING", "NORMAL"):
                return status
            body = await self._send("POST", f"{AUTH}/check", body={"token": self._token["token"]})
            checked = self._save_token(body, requested=self._token["requested"])
            if begin and checked in ("INVALID", "EXPIRED"):
                body = await self._send("POST", f"{AUTH}/create")
                return self._save_token(body, requested=time.time())
            return checked

    async def _authenticated(
        self, path: str, params: dict[str, str] | None = None, *, body: dict[str, Any] | None = None
    ) -> Any:
        token = ""
        if await self._token_required():
            if self._token_state() != "NORMAL":
                raise SourceError(self.name, wording.say(NEEDS_TOKEN), 401)
            token = self._token["token"]
        return await self._send(
            "POST" if body is not None else "GET", path, params=params, body=body, token=token
        )

    # --- brokerage ----------------------------------------------------------------------------

    async def _account(self) -> dict[str, Any]:
        if self._chosen is None:
            accounts = _listed(await self._authenticated(ACCOUNTS))
            chosen = [
                row
                for row in accounts
                if row.get("account_class") in CASH_MARGIN
                and row.get("account_id")
                and str(row.get("account_number") or "").endswith(self._wanted)
            ]
            if len(chosen) != 1:
                raise SourceError(self.name, wording.say(ACCOUNT_REFUSED))
            self._chosen = chosen[0]
        return self._chosen

    async def _account_id(self) -> str:
        return str((await self._account())["account_id"])

    async def account(self) -> dict[str, Any]:
        chosen = await self._account()
        account_id = str(chosen["account_id"])
        body = _object(await self._authenticated(BALANCE, {"account_id": account_id}))
        if body.get("total_asset_currency") != "USD":
            raise SourceError(self.name, wording.say(BAD_REPLY))
        usd = next(
            (row for row in _listed(body.get("account_currency_assets")) if row.get("currency") == "USD"),
            {},
        )
        return {
            "id": account_id,
            "number": str(chosen.get("account_number") or ""),
            "paper": False,
            "equity": finite(body.get("total_net_liquidation_value")),
            "last_equity": None,
            "cash": finite(body.get("total_cash_balance")),
            "buying_power": finite(usd.get("buying_power")),
            "currency": "USD",
            "maintenance_margin": finite(body.get("maintenance_margin")),
            "margin_multiplier": 1 if chosen.get("account_type") == "CASH" else None,
        }

    async def positions(self) -> list[dict[str, Any]]:
        rows = _listed(await self._authenticated(POSITIONS, {"account_id": await self._account_id()}))
        positions = []
        for row in rows:
            kind = row.get("instrument_type")
            if not kind:
                raise SourceError(self.name, wording.say(BAD_REPLY))
            if kind != "EQUITY":
                continue
            quantity, symbol = finite(row.get("quantity")), row.get("symbol")
            if quantity is None or not isinstance(symbol, str) or not symbol:
                raise SourceError(self.name, wording.say(BAD_REPLY))
            if quantity:
                positions.append(
                    {
                        "symbol": symbol,
                        "shares": quantity,
                        "available": finite(row.get("available_quantity")),
                        "cost_basis": finite(row.get("cost_price")),
                        "price": finite(row.get("last_price")),
                        "market_value": finite(row.get("market_value")),
                        "unrealised_pl": finite(row.get("unrealized_profit_loss")),
                        "unrealised_pct": None,
                        "day_change_pct": None,
                    }
                )
        return positions

    def _orders(self, payload: Any) -> list[dict[str, Any]]:
        group = _object(payload)
        rows = []
        for row in _listed(group.get("orders")):
            if not row.get("instrument_type"):
                raise SourceError(self.name, wording.say(BAD_REPLY))
            if row["instrument_type"] != "EQUITY":
                continue
            order_id = row.get("order_id")
            simple = group.get("combo_type") == "NORMAL"
            cid = row.get("client_order_id") or (group.get("client_order_id") if simple else None)
            symbol, quantity = row.get("symbol"), finite(row.get("total_quantity"))
            status, side = row.get("status"), row.get("side")
            if (
                not order_id
                or not symbol
                or quantity is None
                or not status
                or side not in ("BUY", "SELL", "SHORT")
            ):
                raise SourceError(self.name, wording.say(BAD_REPLY))
            if simple and isinstance(cid, str) and cid:
                self._clients[order_id] = cid
            rows.append(
                {
                    "id": order_id,
                    "client_order_id": cid,
                    "symbol": symbol,
                    "side": "buy" if side == "BUY" else "sell",
                    "type": TYPE_NAMES.get(row.get("order_type"), str(row.get("order_type") or "").lower()),
                    "status": STATUSES.get(status, "new"),
                    "shares": quantity,
                    "filled": finite(row.get("filled_quantity")) or 0.0,
                    "limit_price": finite(row.get("limit_price")),
                    "stop_price": finite(row.get("stop_price")),
                    "time_in_force": str(row.get("time_in_force") or "").lower(),
                    "extended_hours": row.get("support_trading_session") in ("ALL", "ALL_DAY", "NIGHT"),
                    "order_class": "simple",
                    "submitted_at": _vendor_time(row.get("place_time_at") or row.get("place_time")),
                    "legs": [],
                }
            )
        return rows

    async def _pages(self, path: str, query: dict[str, str]) -> list[dict[str, Any]]:
        found, seen = {}, set()
        params = query | {"account_id": await self._account_id()}
        for _ in range(ANOTHER_PAGE_LIMIT):
            body = _object(await self._authenticated(path, params))
            for group in _listed(body.get("data")):
                found.update((row["id"], row) for row in self._orders(group))
            cursor = body.get("pagination_key")
            if not cursor:
                return sorted(found.values(), key=lambda row: row["submitted_at"] or "", reverse=True)
            if not isinstance(cursor, str) or cursor in seen:
                break
            seen.add(cursor)
            params["pagination_key"] = cursor
        raise SourceError(self.name, wording.say("Webull 订单列表没有读完，暂不能核对挂单"))

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        orders = await self._pages(OPEN, {})
        return [row for row in orders if row["status"] in WORKING and (not symbol or row["symbol"] == symbol)]

    async def order_history(self, start: date | None = None, end: date | None = None) -> list[dict[str, Any]]:
        query = {key: value.isoformat() for key, value in (("start_time", start), ("end_time", end)) if value}
        return await self._pages(HISTORY, query)

    async def find_order(self, confirmation: str) -> dict[str, Any] | None:
        cid = client_order_id(confirmation)
        body = await self._authenticated(
            DETAIL, {"account_id": await self._account_id(), "client_order_id": cid}
        )
        if body is None:
            return None
        for row in self._orders(body):
            if row["client_order_id"] == cid:
                return row | {"client_order_id": confirmation}
        raise SourceError(self.name, wording.say(UNKNOWN_ORDER))

    def unsupported(self, request: dict[str, Any]) -> str | None:
        if (
            request.get("order_class", "simple") != "simple"
            or "stop_loss" in request
            or "take_profit" in request
        ):
            return wording.say("看板暂未接入 Webull 的组合单和随单止盈止损")
        kind, tif = request.get("type"), request.get("time_in_force")
        if kind not in TYPES or request.get("side") not in ("buy", "sell"):
            return wording.say("看板只向 Webull 提交股票市价、限价、止损或止损限价单")
        shares = finite(request.get("qty"))
        if shares is None or shares <= 0 or not shares.is_integer():
            return wording.say("看板只向 Webull 提交整数股委托")
        if request.get("extended_hours"):
            if kind != "limit" or tif != "day":
                return wording.say("Webull 的盘前盘后只接当日有效限价单")
        elif tif not in ("day", "gtc") or (kind == "market" and tif != "day"):
            return wording.say("Webull 市价单须当日有效，其他委托可选当日有效或撤销前有效")
        if request.get("overnight") or request.get("night"):
            return wording.say("看板暂未接入 Webull 夜盘委托")
        return None

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        if why := self.unsupported(request):
            raise SourceError(self.name, why, 400)
        confirmation = request["client_order_id"]
        cid = client_order_id(confirmation)
        order = {
            "client_order_id": cid,
            "combo_type": "NORMAL",
            "symbol": request["symbol"],
            "instrument_type": "EQUITY",
            "market": "US",
            "order_type": TYPES[request["type"]],
            "quantity": str(request["qty"]),
            "side": request["side"].upper(),
            "time_in_force": request["time_in_force"].upper(),
            "support_trading_session": "ALL" if request.get("extended_hours") else "CORE",
            "entrust_type": "QTY",
        }
        for field in ("limit_price", "stop_price"):
            if request.get(field) is not None:
                order[field] = str(request[field])
        try:
            body = _object(
                await self._authenticated(
                    PLACE,
                    body={
                        "account_id": await self._account_id(),
                        "new_orders": [order],
                    },
                )
            )
            order_id = body.get("order_id")
            if not isinstance(order_id, str) or not order_id or body.get("client_order_id") != cid:
                raise SourceError(self.name, wording.say(UNKNOWN_ORDER))
        except SourceError as error:
            if error.refused or error.undelivered:
                raise
            try:
                found = await self.find_order(confirmation)
            except SourceError:
                raise error from None
            if found is None:
                raise
            return found
        self._clients[order_id] = cid
        return {"id": order_id, "client_order_id": confirmation, "status": "new"}

    async def cancel_order(self, order_id: str) -> None:
        cid = self._clients.get(order_id)
        if not cid:
            await self.open_orders("")
            cid = self._clients.get(order_id)
        if not cid:
            raise SourceError(self.name, wording.say("找不到这笔 Webull 订单的客户编号，不能撤单"), 409)
        body = _object(
            await self._authenticated(
                CANCEL,
                body={
                    "account_id": await self._account_id(),
                    "client_order_id": cid,
                },
            )
        )
        if body.get("order_id") != order_id or body.get("client_order_id") != cid:
            raise SourceError(self.name, wording.say(UNKNOWN_ORDER))
