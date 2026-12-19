"""TradeStation v3 brokerage from the official specification checked on 2026-12-11.

The write accepts a deduplication key (OrderConfirmID), but readable orders expose only the
broker's OrderID. Lost acknowledgements stay unknown. No real account has been used.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from .. import wording
from ..store import Store
from ..util import finite, iso, market_day, utcnow
from . import SourceError
from .restmarket import positive, records
from .tradestation import GRANT_CHANGED, LABEL, SOURCE, SYMBOL, TradeStationLogin, fail, payload

ACCOUNTS = "/brokerage/accounts"
ORDERS = "/orderexecution/orders"
ORDER_TYPE = {"market": "Market", "limit": "Limit", "stop": "StopMarket", "stop_limit": "StopLimit"}
DURATION = {"day": "DAY", "gtc": "GTC"}
CLOSED = {
    "CAN": "canceled",
    "EXP": "expired",
    "OUT": "canceled",
    "SCN": "canceled",
    "TSC": "canceled",
    "UCH": "replaced",
    "REJ": "rejected",
    "FLL": "filled",
    "FLP": "canceled",  # part-filled, then taken out of the market
}
NO_ACK = "没有收到可核实的 TradeStation 订单编号，请到券商核对原订单"
OPEN_UNREADABLE = "有 TradeStation 挂单无法核对，请先到券商查看"
OPTION = re.compile(r"([A-Z0-9.\-]{1,6}) (\d{6})([CP])(\d{1,5}(?:\.\d{1,3})?)")


def _key(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,22}", value) else None


def _order_confirm_id(client_id: str) -> str:
    digest = hashlib.sha256(client_id.encode()).digest()[:16]
    return base64.b64encode(digest).decode().rstrip("=")


def _rows(answer: dict[str, Any], field: str) -> list[dict[str, Any]]:
    if records(answer.get("Errors", []), SOURCE):
        raise fail()
    return records(answer.get(field), SOURCE)


def _legs(row: dict[str, Any]) -> list[dict[str, Any]]:
    legs = records(row.get("Legs"), SOURCE)
    if not legs:
        raise fail(OPEN_UNREADABLE, 409)
    return legs


def _option(value: Any) -> tuple[str, str, str, float, str] | None:
    match = OPTION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    root, stamp, side, price = match.groups()
    try:
        expiry = datetime.strptime(stamp, "%y%m%d").date().isoformat()
    except ValueError:
        return None
    strike = Decimal(price)
    if not strike or strike >= 100000:
        return None
    return (
        root,
        "call" if side == "C" else "put",
        expiry,
        float(strike),
        f"{root}{stamp}{side}{int(strike * 1000):08d}",
    )


def _order(row: dict[str, Any]) -> dict[str, Any]:
    legs = _legs(row)
    leg = legs[0]
    kind = next((local for local, wire in ORDER_TYPE.items() if wire == row.get("OrderType")), None)
    side, symbol = leg.get("BuyOrSell"), leg.get("Symbol")
    quantity, filled = finite(leg.get("QuantityOrdered")), finite(leg.get("ExecQuantity"))
    duration, state, order_id = row.get("Duration"), row.get("Status"), _key(row.get("OrderID"))
    if (
        len(legs) != 1
        or row.get("ConditionalOrders")
        or row.get("GroupName")
        or leg.get("AssetType") != "STOCK"
        or side not in ("Buy", "Sell")
        or not isinstance(symbol, str)
        or not symbol
        or not kind
        or not order_id
        or quantity is None
        or filled is None
        or not 0 <= filled <= quantity
        or not isinstance(state, str)
        or not state
    ):
        raise fail(OPEN_UNREADABLE, 409)
    return {
        "id": order_id,
        "client_order_id": None,
        "symbol": symbol,
        "side": side.lower(),
        "type": kind,
        "status": CLOSED.get(state, "partially_filled" if filled else "new"),
        "shares": quantity,
        "filled": filled,
        "limit_price": positive(row.get("LimitPrice")),
        "stop_price": positive(row.get("StopPrice")),
        "time_in_force": "gtc" if duration in ("GTC", "GTC+", "GCP") else "day",
        "extended_hours": duration in ("Day+", "GTC+", "GTD+", "DYP", "GCP", "GDP"),
        "order_class": "simple",
        "submitted_at": row.get("OpenedDateTime"),
        "legs": [],
    }


def _touches(leg: dict[str, Any], symbol: str) -> bool:
    asset, native = leg.get("AssetType"), leg.get("Symbol")
    if not isinstance(native, str) or not native or asset in (None, "UNKNOWN"):
        raise fail(OPEN_UNREADABLE, 409)
    if asset == "STOCK":
        return not symbol or native == symbol
    if asset == "STOCKOPTION" and leg.get("BuyOrSell") != "Buy":
        # A working (or manually entered) short call may commit the same shares.
        terms = _option(native)
        if terms is None:
            raise fail(OPEN_UNREADABLE, 409)
        root, kind = terms[:2]
        if kind == "call" and symbol and symbol in (root, leg.get("Underlying")):
            raise fail(OPEN_UNREADABLE, 409)
    return False


class TradeStationBroker:
    name = SOURCE
    label = LABEL

    def __init__(self, login: TradeStationLogin, grant: str, store: Store) -> None:
        self._login, self._grant, self._store = login, grant, store
        self._options: list[dict[str, Any]] = []
        self.order_stream_state = "off"
        self.allow_write: Callable[[], bool] = lambda: False

    async def _chosen(self) -> tuple[str, str, str]:
        self._login.require(self._grant)
        environment = self._login.environment
        answer = await self._login.get(self._grant, ACCOUNTS, "accounts")
        matches = []
        for row in _rows(answer, "Accounts"):
            if row.get("AccountType") not in ("Cash", "Margin") or row.get("Status") != "Active":
                continue
            account = _key(row.get("AccountID"))
            if not account or len(account) < 4 or row.get("Currency") != "USD":
                raise fail()
            if not self._login.account_tail or account.endswith(self._login.account_tail):
                matches.append((account, row["Currency"]))
        if len(matches) != 1:
            raise fail("TradeStation 需要选定唯一的美元股票账户，多个账户时请用尾号重新登录", 409)
        account, currency = matches[0]
        identity = f"{SOURCE}:{environment}:" + hashlib.sha256(account.encode()).hexdigest()
        self._login.bind_account(self._grant, identity)
        return account, identity, currency

    async def _read(self, account: str, endpoint: str, group: str, **params: Any) -> dict[str, Any]:
        return await self._login.get(self._grant, f"{ACCOUNTS}/{account}/{endpoint}", group, **params)

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """An HTTP update wakes a fresh read. Never infer a receipt from an order id."""
        self.order_stream_state = "connecting"
        try:
            account, _, _ = await self._chosen()
            async with aclosing(self._login.order_updates(self._grant, account)) as stream:
                async for row in stream:
                    self.order_stream_state = "connected" if row is None else "live"
                    if row:
                        yield {"event": "update", "order": {}}
        except SourceError as error:
            self.order_stream_state = "refused" if error.status in (401, 403) else "down"
        finally:
            if self.order_stream_state != "refused":
                self.order_stream_state = "down"

    async def account(self) -> dict[str, Any]:
        account, identity, currency = await self._chosen()
        balances = _rows(await self._read(account, "balances", "balances"), "Balances")
        if len(balances) != 1 or balances[0].get("AccountID") != account:
            raise fail()
        row = balances[0]
        cash, equity, buying = (finite(row.get(key)) for key in ("CashBalance", "Equity", "BuyingPower"))
        if None in (cash, equity, buying):
            raise fail()
        return {
            "id": identity,
            "number": account[-4:],
            "paper": self._login.environment == "sim",
            "equity": equity,
            "last_equity": None,
            "cash": cash,
            "buying_power": buying,
            "currency": currency,
        }

    async def positions(self) -> list[dict[str, Any]]:
        self._options = []
        account, _, _ = await self._chosen()
        reply = await self._read(account, "positions", "positions")
        stocks, options = [], []
        for row in _rows(reply, "Positions"):
            if row.get("AccountID") != account:
                raise fail(GRANT_CHANGED, 409)
            symbol, asset = row.get("Symbol"), row.get("AssetType")
            if asset not in ("STOCK", "STOCKOPTION", "INDEXOPTION"):
                continue
            quantity, side = finite(row.get("Quantity")), row.get("LongShort")
            if quantity is None or side not in ("Long", "Short") or (side == "Long" and quantity < 0):
                raise fail("无法核对 TradeStation 持仓的多空方向", 409)
            if quantity == 0:
                continue
            signed = abs(quantity) if side == "Long" else -abs(quantity)
            cost, price = finite(row.get("AveragePrice")), positive(row.get("Last"))
            value, pnl = finite(row.get("MarketValue")), finite(row.get("UnrealizedProfitLoss"))
            if asset == "STOCK":
                if not isinstance(symbol, str) or not symbol:
                    raise fail()
                stocks.append(
                    {
                        "symbol": symbol,
                        "shares": signed,
                        "available": None,
                        "cost_basis": cost,
                        "price": price,
                        "market_value": value,
                        "unrealised_pl": pnl,
                        "unrealised_pct": finite(row.get("UnrealizedProfitLossPercent")),
                        "day_change_pct": None,
                    }
                )
                continue
            terms = _option(symbol)
            if not terms or not signed.is_integer():
                raise fail("无法核对 TradeStation 期权持仓的合约", 409)
            root, kind, expiry, strike, contract = terms
            if asset == "STOCKOPTION" and not root.isalpha():
                # An adjusted root may have a nonstandard deliverable; do not certify coverage.
                if signed < 0 and kind == "call":
                    raise fail("无法核对 TradeStation 期权持仓的合约", 409)
                continue
            options.append(
                {
                    "underlying": root,
                    "kind": kind,
                    "contract": contract,
                    "expiry": expiry,
                    "strike": strike,
                    "contracts": signed,
                    "available": None,
                    "cost": cost,
                    "price": price,
                    "market_value": value,
                    "unrealised_pl": pnl,
                }
            )
        self._options = options
        return stocks

    def held_options(self) -> list[dict[str, Any]]:
        return self._options.copy()

    async def _orders(self, account: str, endpoint: str, **params: Any) -> list[dict[str, Any]]:
        rows, tokens, seen = [], set(), set()
        for _ in range(25):
            answer = await self._read(account, endpoint, "orders", **params)
            for row in _rows(answer, "Orders"):
                order_id = _key(row.get("OrderID"))
                if row.get("AccountID") != account or order_id is None or order_id in seen:
                    raise fail(OPEN_UNREADABLE, 409)
                seen.add(order_id)
                rows.append(row)
            next_token = answer.get("NextToken")
            if next_token is None or next_token == "":
                return rows
            if not isinstance(next_token, str) or next_token in tokens:
                break
            tokens.add(next_token)
            params["nextToken"] = next_token
        raise fail(OPEN_UNREADABLE, 409)

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        account, _, _ = await self._chosen()
        orders = await self._orders(account, "orders", pageSize=600)
        found = []
        for row in orders:
            if row.get("Status") in CLOSED:
                continue
            if any([_touches(leg, symbol) for leg in _legs(row)]):
                try:
                    found.append(_order(row))
                except SourceError:
                    if symbol:
                        raise
        return found

    async def historical_orders(self, since: date) -> list[dict[str, Any]]:
        account, _, _ = await self._chosen()
        orders = await self._orders(account, "historicalorders", since=since.isoformat(), pageSize=600)
        return [
            _order(row)
            for row in orders
            if len(_legs(row)) == 1 and _legs(row)[0].get("AssetType") == "STOCK"
        ]

    def unsupported(self, request: dict[str, Any]) -> str | None:
        if (
            request.get("order_class", "simple") != "simple"
            or {"take_profit", "stop_loss", "legs"} & request.keys()
        ):
            return wording.say("TradeStation 只接入单笔股票订单，不支持组合订单或期权下单")
        order = request.get("type")
        duration, symbol = request.get("time_in_force"), request.get("symbol")
        if (
            order not in ORDER_TYPE
            or duration not in DURATION
            or request.get("side") not in ("buy", "sell")
            or not isinstance(symbol, str)
            or not SYMBOL.fullmatch(symbol)
        ):
            return wording.say("TradeStation 只接入股票市价、限价、止损和止损限价单")
        if request.get("extended_hours") or (order == "market" and duration != "day"):
            return wording.say("TradeStation 只接入常规交易时段，市价单只能当日有效")
        quantity = positive(request.get("qty"))
        if isinstance(request.get("qty"), bool) or quantity is None or not quantity.is_integer():
            return wording.say("TradeStation 下单股数必须是正整数")
        if (order in ("limit", "stop_limit") and not positive(request.get("limit_price"))) or (
            order in ("stop", "stop_limit") and not positive(request.get("stop_price"))
        ):
            return wording.say("TradeStation 需要有效的限价或止损价")
        return None

    def _body(self, request: dict[str, Any], account: str) -> dict[str, Any]:
        if problem := self.unsupported(request):
            raise SourceError(SOURCE, problem, 422, undelivered=True)
        body: dict[str, Any] = {
            "AccountID": account,
            "Symbol": request["symbol"],
            "Quantity": str(int(float(request["qty"]))),
            "TradeAction": request["side"].upper(),
            "OrderType": ORDER_TYPE[request["type"]],
            "TimeInForce": {"Duration": DURATION[request["time_in_force"]]},
            "Route": "Intelligent",
        }
        for modes, key, field in (
            (("limit", "stop_limit"), "LimitPrice", "limit_price"),
            (("stop", "stop_limit"), "StopPrice", "stop_price"),
        ):
            if request["type"] in modes:
                body[key] = str(request[field])
        return body

    async def review_order(self, request: dict[str, Any]) -> list[str]:
        account, _, _ = await self._chosen()
        body = self._body(request, account)
        reply = payload(
            await self._login.request(self._grant, "POST", "/orderexecution/orderconfirm", json=body)
        )
        confirmed = _rows(reply, "Confirmations")
        if len(confirmed) != 1:
            raise fail()
        row = confirmed[0]
        if (
            row.get("AccountID") != account
            or row.get("OrderAssetCategory") != "EQUITY"
            or not isinstance(row.get("SummaryMessage"), str)
            or not row["SummaryMessage"].strip()
            or row.get("Error")
        ):
            raise fail()
        # The response is a cost estimate, not a submission or an assigned broker OrderID.
        return []

    def _permitted(self) -> None:
        if not self.allow_write():
            raise SourceError(
                SOURCE, wording.say("TradeStation 账户或交易开关已变更，订单没有提交"), 409, undelivered=True
            )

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
        account, _, _ = await self._before_write()
        body = self._body(request, account)
        client_id = request.get("client_order_id")
        if not isinstance(client_id, str) or not client_id:
            raise fail("TradeStation 订单缺少确认编号", 422)
        body["OrderConfirmID"] = _order_confirm_id(client_id)
        try:
            answer = payload(
                await self._login.request(
                    self._grant, "POST", ORDERS, before_write=self._permitted, json=body
                )
            )
        except SourceError as error:
            if error.status in (404, 409) and not error.undelivered:
                raise fail(NO_ACK) from error
            raise
        sent = records(answer.get("Orders", []), SOURCE)
        errors = records(answer.get("Errors", []), SOURCE)
        if len(sent) != 1 or errors or sent[0].get("Error") or not (order_id := _key(sent[0].get("OrderID"))):
            # A duplicate or malformed reply never lets the desk assume that no order exists.
            raise fail(NO_ACK)
        return {
            "id": order_id,
            "client_order_id": client_id,
            "symbol": request["symbol"],
            "side": request["side"],
            "type": request["type"],
            "status": "new",
            "shares": int(body["Quantity"]),
            "filled": 0,
            "limit_price": positive(body.get("LimitPrice")),
            "stop_price": positive(body.get("StopPrice")),
            "time_in_force": request["time_in_force"],
            "extended_hours": False,
            "order_class": "simple",
            "submitted_at": iso(utcnow()),
            "legs": [],
        }

    async def _by_id(self, account: str, order_id: str, since: date | None = None) -> dict[str, Any] | None:
        endpoint = ("orders" if since is None else "historicalorders") + "/" + order_id
        try:
            reply = await self._read(
                account, endpoint, "orders", **({"since": since.isoformat()} if since else {})
            )
        except SourceError as error:
            if error.status == 404:
                return None
            raise
        rows = _rows(reply, "Orders")
        if not rows:
            return None
        if len(rows) != 1 or rows[0].get("OrderID") != order_id or rows[0].get("AccountID") != account:
            raise fail()
        return rows[0]

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        known = self._store.order(client_order_id)
        if not known or not (order_id := _key(known.get("broker_order_id"))):
            return None  # Neither a similar order nor absence in an order list settles an unknown write.
        account, identity, _ = await self._chosen()
        if known.get("account_id") != identity:
            return None
        row = await self._by_id(account, order_id)
        if row is None:
            row = await self._by_id(account, order_id, market_day() - timedelta(days=729))
        if row is None:
            return None
        order = _order(row)
        if order["symbol"] != known.get("symbol"):
            raise fail()
        return order | {"client_order_id": client_order_id}

    async def cancel_order(self, order_id: str) -> None:
        if _key(order_id) is None:
            raise fail("TradeStation 订单编号无效", 422)
        account, _, _ = await self._before_write()
        row = await self._by_id(account, order_id)
        if row is None or _order(row)["status"] in CLOSED.values():
            raise fail("这笔 TradeStation 订单已经不可撤销", 409)
        answer = payload(
            await self._login.request(
                self._grant, "DELETE", f"{ORDERS}/{order_id}", before_write=self._permitted
            )
        )
        if answer.get("OrderID") != order_id or answer.get("Error"):
            raise fail()
