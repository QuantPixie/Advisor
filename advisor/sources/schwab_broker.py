"""The Schwab equity order subset. Desk owns confirmation, journaling and recovery.

Schwab assigns the ID at submission (HTTP 201 Location). A submission that did not return
a trustworthy ID cannot be matched by an Advisor confirmation ID, even if a similar order
appears later. Replacing a working order creates a new one with the same ambiguity, so it
is not exposed by the adapter. The order wire contract has only been exercised on fixtures.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from .. import wording
from ..store import Store
from ..util import finite, iso, utcnow
from . import SourceError
from .market_rest import positive
from .restmarket import expect, records
from .schwab import (
    CONTRACT,
    INVALID_REPLY,
    LABEL,
    SOURCE,
    SchwabLogin,
    chain_symbol,
    market_clock,
)

ACCOUNT_NUMBERS = "/trader/v1/accounts/accountNumbers"
ACCOUNT = "/trader/v1/accounts"
MAX_ORDERS = 5000
OPEN_LOOKBACK = 200  # exceeds Schwab's regular and seamless GTC lifetime of 180 calendar days
TYPES = {"market": "MARKET", "limit": "LIMIT", "stop": "STOP", "stop_limit": "STOP_LIMIT"}
DURATIONS = {"day": "DAY", "gtc": "GOOD_TILL_CANCEL"}
CLOSED = {
    "FILLED": "filled",
    "CANCELED": "canceled",
    "EXPIRED": "expired",
    "REPLACED": "replaced",
    "REJECTED": "rejected",
}
EQUITY = frozenset({"EQUITY", "ETF"})
SELLS = frozenset({"SELL", "SELL_SHORT"})
BUYS = frozenset({"BUY", "BUY_TO_COVER"})
NO_ACK = "没有收到可核实的 Charles Schwab 订单编号，请到券商核对原订单"


def _error(message: str = INVALID_REPLY, status: int | None = None) -> SourceError:
    return SourceError(SOURCE, wording.say(message), status)


def _amount(value: Any) -> float:
    result = finite(value)
    if isinstance(value, bool) or result is None or result < 0:
        raise _error()
    return result


def _order_key(value: Any) -> str | None:
    if type(value) not in (str, int):
        return None
    key = str(value)
    return key if re.fullmatch(r"[0-9]+", key) else None


def _legs(row: dict[str, Any]) -> list[dict[str, Any]]:
    raw = row.get("orderLegCollection")
    return [] if raw is None else records(raw, SOURCE)


def _option_terms(value: str) -> tuple[str, str, str, float]:
    parsed = CONTRACT.fullmatch(chain_symbol(value))
    if not parsed:
        raise _error()
    try:
        expiry = datetime.strptime(parsed[2], "%y%m%d").date().isoformat()
    except ValueError as error:
        raise _error() from error
    return parsed[1], ("call" if parsed[3] == "C" else "put"), expiry, int(parsed[4]) / 1000


def _equities(row: dict[str, Any]) -> set[str]:
    """Find impacted shares even inside manually placed complex orders."""
    result = set()
    for leg in _legs(row):
        instrument = expect(leg.get("instrument"), dict, SOURCE)
        asset, symbol = instrument.get("assetType"), instrument.get("symbol")
        if asset in EQUITY:
            if not isinstance(symbol, str) or not symbol:
                raise _error()
            result.add(symbol)
        elif asset == "OPTION" and leg.get("instruction") == "SELL_TO_OPEN":
            if not isinstance(symbol, str):
                raise _error()
            underlying, kind, _, _ = _option_terms(symbol)
            if kind == "call":
                result.add(instrument.get("underlyingSymbol") or underlying)
    children = row.get("childOrderStrategies")
    if children is not None:
        for child in records(children, SOURCE):
            result |= _equities(child)
    return result


def _order(row: dict[str, Any]) -> dict[str, Any]:
    legs = _legs(row)
    if len(legs) != 1 or row.get("childOrderStrategies") or row.get("orderStrategyType") != "SINGLE":
        raise _error("Charles Schwab 有一笔未能核对的组合挂单，请先到券商查看", 409)
    leg = legs[0]
    instrument = expect(leg.get("instrument"), dict, SOURCE)
    symbol, order_id = instrument.get("symbol"), _order_key(row.get("orderId"))
    kind = next((local for local, vendor in TYPES.items() if vendor == row.get("orderType")), None)
    side = "sell" if leg.get("instruction") in SELLS else "buy" if leg.get("instruction") in BUYS else None
    if (
        instrument.get("assetType") not in EQUITY
        or not isinstance(symbol, str)
        or not symbol
        or order_id is None
        or not kind
        or not side
        or not row.get("status")
    ):
        raise _error("Charles Schwab 有一笔未能核对的组合挂单，请先到券商查看", 409)
    shares, filled = _amount(leg.get("quantity")), _amount(row.get("filledQuantity"))
    if filled > shares:
        raise _error()
    return {
        "id": order_id,
        "client_order_id": None,
        "symbol": symbol,
        "side": side,
        "type": kind,
        "status": CLOSED.get(row["status"], "partially_filled" if filled else "new"),
        "shares": shares,
        "filled": filled,
        "limit_price": positive(row.get("price")),
        "stop_price": positive(row.get("stopPrice")),
        "time_in_force": "gtc" if row.get("duration") == "GOOD_TILL_CANCEL" else "day",
        "extended_hours": row.get("session") in ("AM", "PM", "SEAMLESS"),
        "order_class": "simple",
        "submitted_at": row.get("enteredTime"),
        "legs": [],
    }


class SchwabBroker:
    name = SOURCE
    label = LABEL

    def __init__(self, login: SchwabLogin, grant: str, store: Store) -> None:
        self._login, self._grant, self._store = login, grant, store
        self._options: list[dict[str, Any]] = []
        self.allow_write: Callable[[], bool] = lambda: False

    async def _chosen(self) -> tuple[str, str, str]:
        found = records(await self._login.get(self._grant, ACCOUNT_NUMBERS), SOURCE)
        tail = self._login.account_tail
        matches = []
        for item in found:
            number, address = item.get("accountNumber"), item.get("hashValue")
            if (
                not isinstance(number, str)
                or not re.fullmatch(r"[0-9]{4,20}", number)
                or not isinstance(address, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", address)
            ):
                raise _error()
            if not tail or number.endswith(tail):
                identity = f"{SOURCE}:" + hashlib.sha256(number.encode()).hexdigest()
                matches.append((identity, address, number[-4:]))
        if len(matches) != 1:
            raise _error("Charles Schwab 需要选定唯一账户，多个账户时请用尾号重新登录", 409)
        identity, address, tail = matches[0]
        self._login.bind_account(self._grant, identity)
        return identity, address, tail

    async def _portfolio(self, *, positions: bool = False) -> tuple[str, str, dict[str, Any]]:
        identity, address, tail = await self._chosen()
        args = {"fields": "positions"} if positions else {}
        row = await self._login.get(self._grant, f"{ACCOUNT}/{address}", **args)
        securities = expect(expect(row, dict, SOURCE).get("securitiesAccount"), dict, SOURCE)
        number = securities.get("accountNumber")
        if (
            not isinstance(number, str)
            or f"{SOURCE}:" + hashlib.sha256(number.encode()).hexdigest() != identity
        ):
            raise _error("Charles Schwab 授权已变更，请重新核对账户", 409)
        return identity, tail, securities

    async def account(self) -> dict[str, Any]:
        identity, tail, securities = await self._portfolio()
        current = expect(securities.get("currentBalances"), dict, SOURCE)
        equity = finite(current.get("liquidationValue"))
        cash = finite(current.get("cashBalance"))
        buying = finite(current.get("buyingPower"))
        if securities.get("type") == "CASH" and buying is None:
            buying = finite(current.get("cashAvailableForTrading"))
        if equity is None or cash is None or buying is None:
            raise _error()
        return {
            "id": identity,
            "number": tail,
            "paper": False,
            "equity": equity,
            "last_equity": None,
            "cash": cash,
            "buying_power": buying,
            "currency": "USD",
        }

    async def positions(self) -> list[dict[str, Any]]:
        self._options = []
        _, _, securities = await self._portfolio(positions=True)
        # This endpoint omits positions when there are none. If positions is present, it must validate.
        rows = records(securities.get("positions", []), SOURCE)
        equities, options = [], []
        for row in rows:
            inst = expect(row.get("instrument"), dict, SOURCE)
            asset = inst.get("assetType")
            if asset not in EQUITY and asset != "OPTION":
                continue
            symbol = inst.get("symbol")
            if not isinstance(symbol, str) or not symbol:
                raise _error()
            shares = _amount(row.get("longQuantity")) - _amount(row.get("shortQuantity"))
            if shares == 0:
                continue
            cost, value = finite(row.get("averagePrice")), finite(row.get("marketValue"))
            side = "long" if shares > 0 else "short"
            pl = finite(row.get(side + "OpenProfitLoss"))
            if asset == "OPTION":
                underlying, kind, expiry, strike = _option_terms(symbol)
                if (
                    kind == "call"
                    and shares < 0
                    and (
                        inst.get("type") == "NON_STANDARD"
                        or finite(inst.get("optionMultiplier")) not in (None, 100)
                    )
                ):
                    raise _error("无法核对 Charles Schwab 非标准备兑期权的股数", 409)
                options.append(
                    {
                        "underlying": inst.get("underlyingSymbol") or underlying,
                        "contract": chain_symbol(symbol),
                        "kind": kind,
                        "expiry": expiry,
                        "strike": strike,
                        "contracts": shares,
                        "available": None,
                        "cost": cost,
                        "price": abs(value / (shares * 100)) if value is not None else None,
                        "market_value": value,
                        "unrealised_pl": pl,
                    }
                )
                continue
            equities.append(
                {
                    "symbol": symbol,
                    "shares": shares,
                    "available": None,
                    "cost_basis": cost,
                    "price": abs(value / shares) if value is not None else None,
                    "market_value": value,
                    "unrealised_pl": pl,
                    "unrealised_pct": None,
                    "day_change_pct": finite(row.get("currentDayProfitLossPercentage")),
                }
            )
        self._options = options
        return equities

    def held_options(self) -> list[dict[str, Any]]:
        return self._options.copy()

    async def clock(self) -> dict[str, Any]:
        return await market_clock(self._login, self._grant)

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        _, address, _ = await self._chosen()
        now = utcnow()
        answer = await self._login.get(
            self._grant,
            f"{ACCOUNT}/{address}/orders",
            maxResults=MAX_ORDERS,
            fromEnteredTime=iso(now - timedelta(days=OPEN_LOOKBACK)),
            toEnteredTime=iso(now),
        )
        orders = records(answer, SOURCE)
        if len(orders) >= MAX_ORDERS:
            raise _error("Charles Schwab 的委托列表超过查询上限，无法安全核对挂单", 409)
        found = []
        pending = list(orders)
        while pending:
            order = pending.pop()
            state = order.get("status")
            if not isinstance(state, str) or not state:
                raise _error()
            children = records(order.get("childOrderStrategies", []), SOURCE)
            if state in CLOSED:
                pending.extend(children)  # a filled entry may still have working exits
                continue
            if not children and not _legs(order):
                raise _error()
            related = _equities(order)
            if related and (not symbol or symbol in related):
                try:
                    found.append(_order(order))
                except SourceError:
                    if symbol:  # Any unaccounted sale would make the sellable share count unreliable.
                        raise
        return sorted(found, key=lambda item: item["submitted_at"] or "", reverse=True)

    def unsupported(self, request: dict[str, Any]) -> str | None:
        if request.get("order_class", "simple") != "simple" or {"take_profit", "stop_loss"} & request.keys():
            return wording.say("Charles Schwab 现只接入单笔股票订单，不支持组合止盈止损")
        kind, duration = request.get("type"), request.get("time_in_force")
        if (
            kind not in TYPES
            or duration not in DURATIONS
            or request.get("side") not in ("buy", "sell")
            or not isinstance(request.get("symbol"), str)
            or not re.fullmatch(r"[A-Z0-9.\-]{1,15}", request["symbol"])
        ):
            return wording.say("Charles Schwab 只接入股票市价、限价、止损和止损限价单")
        qty = positive(request.get("qty"))
        if isinstance(request.get("qty"), bool) or qty is None or not qty.is_integer():
            return wording.say("Charles Schwab 下单股数必须是正整数")
        if kind == "market" and duration != "day":
            return wording.say("Charles Schwab 市价单只能当日有效")
        if request.get("extended_hours") and kind != "limit":
            return wording.say("Charles Schwab 盘前盘后只接受限价单")
        if (kind in ("limit", "stop_limit") and not positive(request.get("limit_price"))) or (
            kind in ("stop", "stop_limit") and not positive(request.get("stop_price"))
        ):
            return wording.say("Charles Schwab 需要有效的限价或止损价")
        return None

    def _permitted(self) -> None:
        if not self.allow_write():
            raise _error("Charles Schwab 账户或交易开关已变更，订单没有提交", 409)

    async def _before_write(self) -> tuple[str, str, str]:
        try:
            chosen = await self._chosen()
        except SourceError as error:
            raise SourceError(
                SOURCE, str(error).removeprefix(f"{SOURCE}: "), error.status, undelivered=True
            ) from error
        self._permitted()
        return chosen

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        if problem := self.unsupported(request):
            raise SourceError(SOURCE, problem, 422)
        _, address, _ = await self._before_write()
        body: dict[str, Any] = {
            "orderType": TYPES[request["type"]],
            "duration": DURATIONS[request["time_in_force"]],
            "orderStrategyType": "SINGLE",
            "session": "SEAMLESS" if request.get("extended_hours") else "NORMAL",
            "orderLegCollection": [
                {
                    "instruction": request["side"].upper(),
                    "quantity": int(float(request["qty"])),
                    "instrument": {"symbol": request["symbol"], "assetType": "EQUITY"},
                }
            ],
        }
        for field, name in (("limit_price", "price"), ("stop_price", "stopPrice")):
            if (value := positive(request.get(field))) is not None:
                body[name] = value
        path = f"{ACCOUNT}/{address}/orders"
        response = await self._login.request(
            self._grant, "POST", path, json=body, before_write=self._permitted
        )
        try:
            returned = urlsplit(response.headers.get("Location", ""))
            parent, _, order_id = returned.path.rpartition("/")
            allowed = not returned.netloc or (
                returned.netloc == "api.schwabapi.com" and returned.scheme == "https"
            )
        except ValueError:
            raise _error(NO_ACK) from None
        if response.status_code != 201 or parent != path or not _order_key(order_id) or not allowed:
            raise _error(NO_ACK)
        return {
            "id": order_id,
            "client_order_id": request.get("client_order_id"),
            "symbol": request["symbol"],
            "side": request["side"],
            "type": request["type"],
            "status": "new",
            "shares": int(float(request["qty"])),
            "filled": 0,
            "limit_price": positive(request.get("limit_price")),
            "stop_price": positive(request.get("stop_price")),
            "time_in_force": request["time_in_force"],
            "extended_hours": bool(request.get("extended_hours")),
            "order_class": "simple",
            "submitted_at": iso(utcnow()),
            "legs": [],
        }

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        known = self._store.order(client_order_id)
        order_id = _order_key((known or {}).get("broker_order_id"))
        if order_id is None or known is None:
            return None  # An unacknowledged order is not identifiable by symbol, time or price.
        identity, address, _ = await self._chosen()
        if known.get("account_id") != identity:
            return None
        try:
            row = expect(
                await self._login.get(self._grant, f"{ACCOUNT}/{address}/orders/{order_id}"), dict, SOURCE
            )
        except SourceError as error:
            if error.status == 404:
                return None
            raise
        read = _order(row)
        if read["id"] != order_id or read["symbol"] != known.get("symbol"):
            raise _error()
        return read | {"client_order_id": client_order_id}

    async def cancel_order(self, order_id: str) -> None:
        if _order_key(order_id) is None:
            raise _error("Charles Schwab 订单编号无效", 400)
        _, address, _ = await self._before_write()
        path = f"{ACCOUNT}/{address}/orders/{order_id}"
        try:
            row = expect(await self._login.get(self._grant, path), dict, SOURCE)
        except SourceError as error:
            raise SourceError(
                SOURCE, str(error).removeprefix(f"{SOURCE}: "), error.status, undelivered=True
            ) from error
        if _order(row)["id"] != order_id or row.get("status") in CLOSED or row.get("cancelable") is not True:
            raise _error("这笔 Charles Schwab 订单已经不可撤销", 409)
        await self._login.request(self._grant, "DELETE", path, before_write=self._permitted)
