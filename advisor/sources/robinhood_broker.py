"""The selected Robinhood Agentic equity account, using its authenticated Trading MCP contract.

The assistant has no reference to this broker. Desk owns previews, confirmations, the written
order journal and recovery. Only place and cancel may dispatch a write, once per Desk request.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from .. import wording
from ..util import finite, parse_iso, pct_change
from . import SourceError
from .robinhood import Robinhood

SOURCE = "robinhood"
PAGE_LIMIT = 32
TYPES = {"market": "market", "limit": "limit", "stop": "stop_market", "stop_limit": "stop_limit"}
STATES = {
    "new": "new",
    "queued": "new",
    "unconfirmed": "new",
    "confirmed": "new",
    "locating": "new",
    "pending_cancelled": "pending_cancel",
    "partially_filled": "partially_filled",
    "filled": "filled",
    "cancelled": "canceled",
    "partially_filled_rest_cancelled": "canceled",
    "voided": "canceled",
    "failed": "rejected",
    "rejected": "rejected",
    "locate_failed": "rejected",
}
WRITES = frozenset({"place_equity_order", "cancel_equity_order"})


def _invalid(what: str) -> SourceError:
    """An answer that lacks ``what``: a field by Robinhood's name for it, or a part said for the reader."""
    return SourceError(SOURCE, wording.say("Robinhood 返回的{what}不完整，无法核对", what=what))


def _rows(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = data.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise _invalid(key)
    return rows


def _number(value: Any, field: str) -> float:
    result = finite(value)
    if isinstance(value, bool) or result is None:
        raise _invalid(field)
    return result


def _order(row: dict[str, Any]) -> dict[str, Any]:
    side, kind, trigger = row.get("side"), row.get("type"), row.get("trigger")
    state, symbol, order_id = STATES.get(row.get("state")), row.get("symbol"), row.get("id")
    if not (isinstance(order_id, str) and order_id and isinstance(symbol, str) and symbol and state):
        raise _invalid(wording.say("订单编号、股票或状态"))
    if (
        side not in ("buy", "sell", "sell_short")
        or kind not in ("market", "limit")
        or trigger
        not in (
            "stop",
            "immediate",
        )
    ):
        raise _invalid(wording.say("订单方向或类型"))
    quantity = finite(row.get("quantity"))
    filled = _number(row.get("cumulative_quantity"), wording.say("成交股数"))
    if quantity is None and not row.get("dollar_based_amount"):
        raise _invalid(wording.say("订单数量"))
    return {
        "id": order_id,
        "client_order_id": row.get("ref_id"),
        "symbol": symbol,
        "side": side,
        "type": ("stop" if kind == "market" else "stop_limit") if trigger == "stop" else kind,
        "status": state,
        "shares": quantity,
        "filled": filled,
        "limit_price": finite(row.get("price")),
        "stop_price": finite(row.get("stop_price")),
        "time_in_force": {"gfd": "day", "gtc": "gtc"}.get(row.get("time_in_force"), row.get("time_in_force")),
        "extended_hours": row.get("market_hours") in ("extended_hours", "all_day_hours"),
        "submitted_at": row.get("created_at"),
        "order_class": "simple",
        "legs": [],
    }


def _arguments_fit(schema: Any, args: dict[str, Any]) -> bool:
    """Refuse a missing or changed field before sending. Only the flat inputs this adapter uses."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return False
    props, required = schema.get("properties", {}), schema.get("required", [])
    if not isinstance(props, dict) or not isinstance(required, list) or not set(required) <= args.keys():
        return False
    for key, value in args.items():
        field = props.get(key)
        if not isinstance(field, dict):
            return False
        kind = {str: "string", bool: "boolean", list: "array"}.get(type(value))
        kinds = field.get("type")
        if not kind or kind not in (kinds if isinstance(kinds, list) else [kinds]):
            return False
        if "enum" in field and value not in field["enum"]:
            return False
    return True


class RobinhoodBroker:
    name = SOURCE
    label = "Robinhood"

    def __init__(self, connection: Robinhood) -> None:
        self._connection = connection
        self._grant = connection.grant_id
        self._server = connection.session(self._grant)
        self._account_number: str | None = None
        self._account_id: str | None = None
        self.allow_write: Callable[[], bool] = lambda: False

    def _can_write(self) -> None:
        self._connection.require_grant(self._grant)
        if self._connection.broker_grant != self._grant or not self.allow_write():
            raise SourceError(SOURCE, wording.say("账户选择或下单权限已变更，请重新核对"), 403)

    async def _check_tool(self, name: str, args: dict[str, Any]) -> None:
        self._connection.require_grant(self._grant)
        schemas = [t["inputSchema"] for t in await self._connection.catalog() if t["name"] == name]
        self._connection.require_grant(self._grant)
        if len(schemas) != 1 or not _arguments_fit(schemas[0], args):
            raise SourceError(
                SOURCE, wording.say("当前授权没有提供兼容的 {name} 工具，无法执行这次操作", name=name), 422
            )

    async def _call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            await self._check_tool(name, args)
        except SourceError as error:
            if name in WRITES:
                raise SourceError(
                    SOURCE, wording.say("发送前工具核对失败：{error}", error=error), undelivered=True
                ) from error
            raise
        try:
            result = await self._server.call_data(
                name, args, before_send=self._can_write if name in WRITES else None
            )
        except SourceError as error:
            number = args.get("account_number")
            if number and number in str(error):
                message = str(error).removeprefix("robinhood: ").replace(number, "••••" + number[-4:])
                raise SourceError(SOURCE, message, error.status, undelivered=error.undelivered) from None
            raise
        if name not in WRITES:
            self._connection.require_grant(self._grant)
        return result

    async def _selected(self, *, fresh: bool = False) -> str:
        self._connection.require_grant(self._grant)
        if self._account_number and not fresh:
            return self._account_number
        accounts = _rows(await self._call("get_accounts", {}), "accounts")
        eligible = [a for a in accounts if a.get("agentic_allowed") is True]
        if len(eligible) != 1:
            raise SourceError(
                SOURCE, wording.say("当前登录没有唯一可交易的 Agentic 账户，请在 Robinhood 核对授权"), 403
            )
        account = eligible[0]
        if (
            account.get("state") != "active"
            or account.get("deactivated") is not False
            or account.get("permanently_deactivated") is not False
        ):
            raise SourceError(SOURCE, wording.say("这个 Agentic 账户当前不可交易"), 403)
        number = account.get("account_number")
        if not isinstance(number, str) or not number or number != number.strip():
            raise _invalid(wording.say("账户编号"))
        self._account_id = self._connection.bind_equity_account(self._grant, number)
        self._account_number = number
        return number

    async def account(self) -> dict[str, Any]:
        number = await self._selected(fresh=True)
        value = await self._call("get_portfolio", {"account_number": number})
        if value.get("currency") != "USD":
            raise SourceError(
                SOURCE, wording.say("看板当前按美元核对账户净值，Robinhood 未返回美元账户"), 422
            )
        power = value.get("buying_power")
        return {
            "id": self._account_id,
            "number": "••••" + number[-4:],
            "paper": False,
            "currency": "USD",
            "equity": _number(value.get("total_value"), wording.say("净值")),
            "cash": _number(value.get("cash"), wording.say("现金")),
            "buying_power": finite(power.get("buying_power"))
            if isinstance(power, dict) and power.get("display_currency") == "USD"
            else None,
            "last_equity": None,
        }

    async def _pages(
        self, key: str, args: dict[str, Any], *, max_pages: int = PAGE_LIMIT
    ) -> AsyncIterator[list[dict[str, Any]]]:
        params = {"account_number": await self._selected(), **args}
        cursors: set[str] = set()
        for _ in range(max_pages):
            page = await self._call("get_equity_" + key, params)
            yield _rows(page, key)
            cursor = page.get("next")
            if cursor is None or cursor == "":
                return
            if not isinstance(cursor, str) or cursor in cursors:
                raise _invalid(wording.say("分页游标"))
            cursors.add(cursor)
            params = params | {"cursor": cursor}
        raise SourceError(SOURCE, wording.say("券商记录分页超出读取上限，无法确认记录完整"))

    async def positions(self) -> list[dict[str, Any]]:
        holdings: dict[str, dict[str, Any]] = {}
        async for rows in self._pages("positions", {"nonzero": True}):
            for row in rows:
                symbol = row.get("symbol")
                shares = _number(row.get("quantity"), wording.say("持仓数量"))
                if not isinstance(symbol, str) or not symbol or symbol in holdings:
                    raise _invalid(wording.say("持仓股票"))
                if shares:
                    holdings[symbol] = {
                        "symbol": symbol,
                        "shares": shares,
                        "available": _number(row.get("shares_available_for_sells"), wording.say("可卖数量")),
                        "cost_basis": finite(row.get("average_buy_price")),
                        "price": None,
                        "market_value": None,
                        "unrealised_pl": None,
                        "unrealised_pct": None,
                        "day_change_pct": None,
                    }
        symbols = list(holdings)
        for start in range(0, len(symbols), 20):
            chunk = symbols[start : start + 20]
            result = await self._call("get_equity_quotes", {"symbols": chunk})
            for entry in _rows(result, "results"):
                symbol, quote = entry.get("symbol"), entry.get("quote")
                if symbol not in chunk or not isinstance(quote, dict) or quote.get("symbol") != symbol:
                    raise _invalid(wording.say("持仓报价"))
                # The most recent observed trade, regular or extended. Missing valuation stays unknown.
                prices = []
                for field, clock in (
                    ("last_trade_price", "venue_last_trade_time"),
                    ("last_non_reg_trade_price", "venue_last_non_reg_trade_time"),
                ):
                    price = finite(quote.get(field))
                    if price and price > 0 and quote.get(clock):
                        try:
                            prices.append((parse_iso(quote[clock]), price))
                        except (ValueError, TypeError, AttributeError):
                            raise _invalid(wording.say("持仓报价时间")) from None
                if not prices:
                    continue
                price = max(prices)[1]
                held = holdings[symbol]
                shares, cost = held["shares"], held["cost_basis"]
                gain = pct_change(price, cost)
                held.update(
                    price=price,
                    market_value=round(price * shares, 2),
                    unrealised_pl=round((price - cost) * shares, 2) if cost is not None else None,
                    unrealised_pct=-gain if shares < 0 and gain is not None else gain,
                    day_change_pct=pct_change(price, finite(quote.get("adjusted_previous_close"))),
                )
        return list(holdings.values())

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        args = {"state_group": "open"}
        if symbol:
            args["symbol"] = symbol
        working = []
        async for rows in self._pages("orders", args):
            for row in rows:
                if symbol and row.get("symbol") != symbol:
                    raise _invalid(wording.say("挂单股票"))
                working.append(_order(row))
        return working

    def unsupported(self, request: dict[str, Any]) -> str | None:
        if request.get("order_class") == "oco":
            return wording.say(
                "Robinhood 看板只支持单笔股票订单，不能把持仓的止盈和止损合成一张单："
                "请只挂其中一头，另一头由看板盯着、到价提醒你。"
            )
        if (
            request.get("order_class", "simple") != "simple"
            or "take_profit" in request
            or "stop_loss" in request
        ):
            return wording.say("Robinhood 看板支持单笔股票订单。请移除附带止盈止损后重新预览。")
        if request.get("type") not in TYPES or request.get("time_in_force") not in ("day", "gtc"):
            return wording.say("Robinhood 看板支持当日或撤销前有效的市价、限价、止损及止损限价单。")
        if request.get("extended_hours") and request["type"] != "limit":
            return wording.say("Robinhood 盘前盘后仅接受限价单。")
        return None

    def _equity(self, number: str, request: dict[str, Any]) -> dict[str, Any]:
        if problem := self.unsupported(request):
            raise SourceError(SOURCE, problem, 422)
        return {
            "account_number": number,
            "symbol": request["symbol"],
            "side": request["side"],
            "type": TYPES[request["type"]],
            "quantity": request["qty"],
            "time_in_force": "gtc" if request["time_in_force"] == "gtc" else "gfd",
            "market_hours": "extended_hours" if request.get("extended_hours") else "regular_hours",
            **{key: request[key] for key in ("limit_price", "stop_price") if key in request},
        }

    async def review_order(self, request: dict[str, Any]) -> list[str]:
        args = self._equity(await self._selected(), request)
        await self._check_tool("place_equity_order", args | {"ref_id": request["client_order_id"]})
        result = await self._call("review_equity_order", args)
        for field in ("side", "symbol", "type"):
            if result.get(field) != args[field]:
                raise _invalid(wording.say("预览订单"))
        for field in ("quantity", "limit_price", "stop_price"):
            if field in args and _number(result.get(field), field) != _number(args[field], field):
                raise _invalid(wording.say("预览数量或价格"))
            if field not in args and result.get(field) is not None:
                raise _invalid(wording.say("预览价格"))
        alerts = result.get("order_checks")
        if not isinstance(alerts, dict):
            raise _invalid(wording.say("订单检查"))
        checks = json.dumps(alerts, ensure_ascii=False, sort_keys=True)
        warnings = [wording.say("Robinhood：{checks}", checks=checks)] if alerts else []
        if result.get("customer_approval_required") is True:
            warnings.append(wording.say("提交后还需在 Robinhood App 批准这笔订单。"))
        return warnings

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        self._can_write()
        try:
            args = self._equity(await self._selected(fresh=True), request)
            args["ref_id"] = request["client_order_id"]
        except SourceError as error:
            raise SourceError(
                SOURCE, wording.say("下单前账户或工具核对失败：{error}", error=error), undelivered=True
            ) from error
        data = await self._call("place_equity_order", args)
        order, approval = data.get("order"), data.get("approval")
        if isinstance(order, dict) and approval is None:
            parsed = _order(order)
            if (parsed["symbol"], parsed["side"], parsed["type"]) != (
                request["symbol"],
                request["side"],
                request["type"],
            ) or parsed["shares"] != finite(request["qty"]):
                raise _invalid(wording.say("订单回执"))
            return parsed
        if (
            order is None
            and isinstance(approval, dict)
            and approval.get("account_number") == args["account_number"]
        ):
            approval_id = approval.get("approval_id")
            if (
                approval.get("state") == "APPROVAL_STATE_PENDING"
                and approval.get("asset_class") == "ASSET_CLASS_EQUITY"
                and isinstance(approval_id, str)
                and approval_id
            ):
                return {"id": approval_id, "status": "awaiting_approval"}
        raise _invalid(wording.say("订单或审批回执"))

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        if client_order_id:
            async for rows in self._pages("orders", {"agent_initiated": True}):
                for row in rows:
                    if row.get("ref_id") == client_order_id:
                        return _order(row)
        return None

    async def find_approval(self, approval_id: str) -> dict[str, Any] | None:
        number = await self._selected()
        args = {"account_number": number, "approval_ids": [approval_id]}
        rows = _rows(await self._call("get_trade_approvals", args), "approvals")
        if not rows:
            return None
        if len(rows) != 1 or (
            rows[0].get("account_number"),
            rows[0].get("approval_id"),
            rows[0].get("asset_class"),
        ) != (number, approval_id, "ASSET_CLASS_EQUITY"):
            raise _invalid(wording.say("审批身份"))
        state = rows[0].get("state")
        if state == "APPROVAL_STATE_PENDING":
            return {"id": approval_id, "status": "awaiting_approval"}
        if state in ("APPROVAL_STATE_DECLINED", "APPROVAL_STATE_EXPIRED"):
            return {"id": approval_id, "status": "rejected"}
        if state in ("APPROVAL_STATE_APPROVED", "APPROVAL_STATE_AUTO_APPROVED"):
            return await self.find_order(
                approval_id
            )  # orders placed through an approval carry its ID as ref_id
        raise _invalid(wording.say("审批状态"))

    async def cancel_order(self, order_id: str) -> None:
        self._can_write()
        number = await self._selected(fresh=True)
        rows = [
            row
            async for page in self._pages("orders", {"order_id": order_id, "state_group": "open"})
            for row in page
        ]
        if (
            len(rows) != 1
            or rows[0].get("id") != order_id
            or STATES.get(rows[0].get("state")) not in ("new", "partially_filled", "pending_cancel")
        ):
            raise SourceError(SOURCE, wording.say("原账户没有这笔可撤的挂单，请刷新订单"), 409)
        data = await self._call("cancel_equity_order", {"account_number": number, "order_id": order_id})
        if data.get("accepted") is False:
            raise SourceError(SOURCE, wording.say("Robinhood 未接受撤单"), 422)
        if data.get("accepted") is not True:
            raise _invalid(wording.say("撤单回执"))
