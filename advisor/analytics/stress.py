"""What the whole account loses if everything goes wrong at once, and the budget that is set against it.

One holding's risk is measured to its plan's stop (``overlays.risk``). An account is more than one
holding, and a stop is a hope about a price: so this adds up, for everything the account holds and
has promised to buy, what a bad day costs when it comes to all of it together - every stop reached,
the price a further gap under each, each sale a little worse than its price, the buy orders that
were waiting filled on the way down, and the puts that were sold paid for. Each part is a figure of
its own, so that the reader sees which assumption the total rests on, and whatever could not be
valued is named instead of being counted as nothing.

Nothing here acts: no order is changed, held back or sent by a total. The one thing a budget
changes is the ceiling of a plan still to be written (``fundamentals.position_cap_pct``).
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from .. import wording
from ..tuning import DEFAULTS
from ..util import finite

# How the options a holding has are valued against what they stand at now, and how far the puts
# held reach: the same reading the stock's own page takes (``overlays.risk``).
from .overlays import _option_change, stands_in

PARTS = ("stop", "gap", "slippage", "pending_buys", "assignment")
NAMES = {
    "stop": "各自跌到止损位",
    "gap": "再向下跳空",
    "slippage": "卖出滑点",
    "pending_buys": "未成交的买单成交后同跌",
    "assignment": "卖出的看跌期权",
}
UNGROUPED = ""  # the group of a holding nothing is known to move with


def _of(part: str) -> str:
    """The name a part goes by in a stock's own row: ``stop`` there is the plan's stop price."""
    return "stop_loss" if part == "stop" else part


def effective_stop_pct(at_risk_pct: float | None, *, gap_pct: float, slippage_pct: float) -> float | None:
    """How far under what is paid a stop really ends the loss, as a share of it, once the price
    has gapped ``gap_pct`` under the stop and the sale has cost ``slippage_pct`` more: what a
    ceiling held to the risk budget through an event is measured by. None where no stop ends it."""
    if not at_risk_pct or at_risk_pct <= 0:
        return None
    kept = (1 - at_risk_pct / 100) * (1 - gap_pct / 100) * (1 - slippage_pct / 100)
    return round((1 - kept) * 100, 2)


def _line(
    row: dict[str, Any], *, today: date, gap_pct: float, slippage_pct: float, unstopped_pct: float
) -> dict[str, Any]:
    """One stock's part in the stress: what each assumption costs it, and what could not be valued."""
    symbol = row["symbol"]
    shares = max(finite(row.get("shares")) or 0.0, 0.0)
    price, stop = finite(row.get("price")), finite(row.get("stop"))
    options, buys = row.get("options") or [], row.get("buys") or []
    missing: list[dict[str, str]] = []

    def lacking(what: str, said: str) -> None:
        missing.append({"symbol": symbol, "what": what, "said": said})

    empty = {_of(part): 0.0 for part in PARTS} | {"planned": 0.0}
    out = {
        "symbol": symbol,
        "group": row.get("group") or UNGROUPED,
        "shares": shares,
        "price": price,
        "value": round(shares * price, 2) if price else None,
        "stop": stop,
        "assumed_stop": False,
        "level": None,
        "missing": missing,
        **empty,
    }
    if row.get("settling"):
        # Shares an exercise may be taking are neither the stop's to sell nor known to be held.
        lacking(
            "settlement",
            wording.say("{symbol}：到期看跌期权的交割还没有核实，这只股票没有计入。", symbol=symbol),
        )
        return out
    if (finite(row.get("shares")) or 0.0) < 0:
        # A short loses on a rise, which is no part of this fall: said, so that it is not taken to be counted.
        lacking("short", wording.say("{symbol}：做空的持仓不在这个下跌情景里，没有计入。", symbol=symbol))
    if not price or price <= 0:
        if shares or options or buys:
            lacking("price", wording.say("{symbol}：读不到现价，这只股票没有计入。", symbol=symbol))
        return out
    if stop and stop > 0:
        level = min(stop, price)  # a stop the price is already under has nothing further to fall to
    else:
        level = price * (1 - unstopped_pct / 100)
        out["assumed_stop"] = True
        if shares or options:
            lacking(
                "stop",
                wording.say(
                    "{symbol}：没有计划的止损位，按下跌 {drop}% 估算。",
                    symbol=symbol,
                    drop=f"{unstopped_pct:g}",
                ),
            )
    gapped = level * (1 - gap_pct / 100)
    out["level"] = round(level, 2)

    sold = [leg for leg in options if leg.get("kind") == "put" and (finite(leg.get("contracts")) or 0) < 0]
    others = [leg for leg in options if leg not in sold]
    together, _, issue = _option_change(options, expiry=None, today=today)
    kept = written = None
    if options and together is None:
        said = {
            "expiry": wording.say(
                "{symbol}：持有的期权到期日不同或已过期，期权没有计入，只算了正股。", symbol=symbol
            ),
            "terms": wording.say(
                "{symbol}：有合约条款不标准或读不出，期权没有计入，只算了正股。", symbol=symbol
            ),
            "mark": wording.say(
                "{symbol}：有期权读不到现在的市值，期权没有计入，只算了正股。", symbol=symbol
            ),
        }
        lacking("options", said.get(issue or "", said["terms"]))
    elif options:
        kept, _, _ = _option_change(others, expiry=None, today=today)
        written, _, _ = _option_change(sold, expiry=None, today=today)

    def held(at: float) -> float:
        return (at - price) * shares + (kept(at) if kept else 0.0)

    out["stop_loss"] = round(held(level), 2)
    out["gap"] = round(held(gapped) - held(level), 2)
    # A sale at the stop is of the shares no put answers for; with no stop there is no sale to slip.
    if not out["assumed_stop"] and shares >= 1:
        cover = stands_in(options, shares=shares, stop=level, today=today, price=level) if kept else None
        selling = cover["left_out"] if cover else shares
        out["slippage"] = round(-selling * gapped * slippage_pct / 100, 2)
    out["assignment"] = round(written(gapped), 2) if written and sold else 0.0

    def filled(orders: list[dict[str, Any]]) -> float:
        """Buys that fill on the way down and fall on to the gapped level: one that waits under it
        does not fill in this fall, and loses nothing."""
        total = 0.0
        for order in orders:
            paid = finite(order.get("price")) or price
            total += min(gapped - min(paid, price), 0.0) * (finite(order.get("shares")) or 0.0)
        return round(total, 2)

    unread = [order for order in buys if not (finite(order.get("shares")) or 0) > 0]
    if unread:
        lacking("orders", wording.say("{symbol}：有读不出股数的未成交买单，没有计入。", symbol=symbol))
    counted = [order for order in buys if order not in unread]
    out["pending_buys"] = filled([order for order in counted if order.get("source") != "planned"])
    out["planned"] = filled([order for order in counted if order.get("source") == "planned"])
    return out


def portfolio(
    lines: list[dict[str, Any]],
    *,
    equity: float | None,
    budget_pct: float,
    today: date,
    policy: dict = DEFAULTS,
) -> dict[str, Any]:
    """The account under stress: every part's dollars and share of the account, by stock and by
    group, what could not be valued, and what each figure assumes.

    A line is one stock: ``symbol``, ``shares`` and ``price``, the ``stop`` of its plan (None:
    none), the ``options`` the account holds on it, whether a put's settlement is in doubt
    (``settling``), the ``group`` it moves with (a sector fund, say), and its ``buys`` still to
    fill - each ``shares``, ``price`` (None: at the market) and where it stands (``source``:
    ``working`` at the broker, ``standing`` confirmed in advance, ``planned`` a tranche of the plan
    nothing is ordered for). The caller counts a tranche once: an order working for it is the
    tranche. What is only planned is kept apart (``planned``): it is no commitment, and the total
    with it says what finishing every plan would add.

    The parts add up. ``stop``: each holding at its stop (or, with none, ``stress_unstopped_pct``
    down), the options held with it at their worth at expiry there, against what all of it stands
    at now. ``gap``: the price ``stress_gap_pct`` further under that. ``slippage``: the shares a
    stop sells going for ``stress_slippage_pct`` less. ``pending_buys``: buy orders filled on the
    way and carried down. ``assignment``: the puts sold, at that price. Amounts are changes in the
    account's worth: a loss is negative.

    ``budget`` is the reader's own for the whole account (``stress_portfolio_budget_pct``; 0: none
    set) and ``excess`` what the total is past it; ``over`` lists the stocks whose own stop costs
    more than the budget for one stock (``budget_pct``).
    """
    gap_pct, slippage_pct = float(policy["stress_gap_pct"]), float(policy["stress_slippage_pct"])
    unstopped_pct, whole_pct = (
        float(policy["stress_unstopped_pct"]),
        float(policy["stress_portfolio_budget_pct"]),
    )
    worth = equity if equity and equity > 0 else None

    def share(amount: float | None) -> float | None:
        return round(amount / worth * 100, 2) if worth and amount is not None else None

    rows = [
        _line(line, today=today, gap_pct=gap_pct, slippage_pct=slippage_pct, unstopped_pct=unstopped_pct)
        for line in sorted(lines, key=lambda line: line["symbol"])
    ]
    missing = [gap for row in rows for gap in row.pop("missing")]
    if worth is None:
        missing.insert(
            0,
            {
                "symbol": "",
                "what": "equity",
                "said": wording.say("读不到账户净值：只给出金额，没有占比和预算。"),
            },
        )
    for row in rows:
        row["total"] = round(sum(row[_of(part)] for part in PARTS), 2)
        row["total_pct"] = share(row["total"])
        row["weight_pct"] = share(row["value"])
        row["over_budget"] = bool(worth) and -row["stop_loss"] / worth * 100 > budget_pct
    said = {
        "stop": wording.say(
            "每只持仓同时跌到计划的止损位；没有止损位的按下跌 {drop}% 算。", drop=f"{unstopped_pct:g}"
        ),
        "gap": wording.say(
            "到止损位之后再低开 {gap}%：止损单挡不住跳空，持有的看跌期权照常赔付。", gap=f"{gap_pct:g}"
        ),
        "slippage": wording.say(
            "止损卖出的成交价比触发价再差 {slip}%；看跌期权保护着的股票不卖，不算滑点。",
            slip=f"{slippage_pct:g}",
        ),
        "pending_buys": wording.say(
            "券商里未成交的买单和在案的预授权买单在下跌途中全部成交，再跌到同一价位。"
        ),
        "assignment": wording.say("卖出的看跌期权按那个价位到期计算：被指派，或者抵掉持有的看跌期权的赔付。"),
    }
    components = []
    for part in PARTS:
        amount = round(sum(row[_of(part)] for row in rows), 2)
        components.append(
            {
                "key": part,
                "name": wording.say(NAMES[part]),
                "amount": amount,
                "pct_of_equity": share(amount),
                "assumption": said[part],
            }
        )
    total = round(sum(part["amount"] for part in components), 2)
    planned = round(sum(row["planned"] for row in rows), 2)
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not row["total"] and not row["planned"]:
            continue
        group = groups.setdefault(row["group"], {"group": row["group"], "symbols": [], "amount": 0.0})
        group["symbols"].append(row["symbol"])
        group["amount"] = round(group["amount"] + row["total"], 2)
    by_group = sorted(groups.values(), key=lambda group: group["amount"])
    for group in by_group:
        group["pct_of_equity"] = share(group["amount"])
    budget = round(worth * whole_pct / 100, 2) if worth and whole_pct > 0 else None
    # A missing stop already has a loss estimate. Omitted positions or orders cannot free up room.
    incomplete = any(gap["what"] != "stop" for gap in missing)
    room = None
    if whole_pct > 0:
        room = 0.0
        if budget is not None and worth and not incomplete:
            room = math.floor(max(budget + total, 0.0) / worth * 10_000) / 100
    return {
        "equity": worth,
        "components": components,
        "total": {"amount": total, "pct_of_equity": share(total)},
        # What finishing every plan would add: the tranches nothing is ordered for, filled and carried down.
        "planned": {"amount": planned, "pct_of_equity": share(planned)},
        "with_planned": {"amount": round(total + planned, 2), "pct_of_equity": share(total + planned)},
        "budget": {
            "pct": whole_pct if whole_pct > 0 else None,
            "amount": budget,
            "excess": None if budget is None else round(max(-total - budget, 0.0), 2),
            "excess_with_planned": None if budget is None else round(max(-total - planned - budget, 0.0), 2),
            # What a plan still to be written may add at its stop: none of it once the budget is spent.
            # Brought down to a hundredth, never up: room that is not there is not handed on.
            "room_pct": room,
            "incomplete": incomplete,
            "per_stock_pct": budget_pct,
        },
        "over": [row["symbol"] for row in rows if row["over_budget"]],
        "by_symbol": [row for row in rows if row["value"] or row["total"] or row["planned"]],
        # Stocks that move together reach their stops together: the groups, the heaviest loss first.
        "by_group": by_group,
        "missing": missing,
        "assumptions": [
            wording.say("所有持仓在同一天一起出事：这是压力情景，不是预测。"),
            wording.say("金额是相对现在市值的变化；期权按那个价位到期时的价值算，不计剩余时间价值。"),
            wording.say("只在计划里、还没有下单也没有预授权的买入不算承诺，单列在“计划买完”里。"),
        ],
    }
