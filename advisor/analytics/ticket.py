"""Drafting an order from an advisory: the numbers a reader would otherwise work out by hand.

The model says what to do and roughly where; these rules turn that into one concrete ticket
(side, limit, size, exits) and say how each number was reached. Nothing here places an order:
the ticket is a proposal the reader adjusts and then enters with their own broker.

The same goes for an order in listed options (``option_order``): only the few uses the plan card
offers, each checked against what the account holds, and nothing that could leave the account short
of shares or of cash it has promised.
"""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any

from .. import wording
from ..schemas import BULLISHNESS
from ..tuning import DEFAULTS
from ..util import cents, finite
from . import plan as plan_rules
from .overlays import LOT, NAMES, NEEDS

TRANCHES = 3  # "accumulate" means buying in thirds
STOP_ATR_MULTIPLE = 2.0
REWARD_MULTIPLE = 2.0  # fallback target when nothing better is known: twice the risk taken
MIN_TARGET_GAIN = 0.01
ORDER_TYPES = ("market", "limit", "stop", "stop_limit")
TIME_IN_FORCE = {
    "day": ("day", False),
    "gtc": ("gtc", False),
    "day_ext": ("day", True),
    "gtc_ext": ("gtc", True),
}  # -> (the request's, extended)


CLOSED = frozenset({"filled", "canceled", "expired", "replaced", "rejected"})  # no longer holding shares


def committed_to_sell(working: list[dict[str, Any]]) -> float:
    """Shares that open sell orders already lay claim to.

    The exits attached to one order are alternatives - whichever fills cancels the other - so of
    those only the larger counts. A holding's two exits sent as one order (an OCO) are alternatives
    as well: the order itself, which is the target, and its one leg, the stop.
    """

    def open_sale(order: dict[str, Any]) -> float:
        if order.get("side") != "sell" or order.get("status") in CLOSED:
            return 0.0
        return max((order.get("shares") or 0.0) - (order.get("filled") or 0.0), 0.0)

    def claimed(order: dict[str, Any]) -> float:
        attached = max((open_sale(leg) for leg in order.get("legs") or []), default=0.0)
        if order.get("order_class") == "oco":
            return max(open_sale(order), attached)
        return open_sale(order) + attached

    return sum(claimed(order) for order in working)


def stop_sellable(sellable: float, committed: float, cover: dict[str, Any] | None) -> float:
    """A stop may sell only free shares; resting sales claim uncovered shares first."""
    return max(0.0, min(sellable, cover["left_out"] - committed) if cover else sellable)


def _stop_loss(
    limit: float, action: dict[str, Any], market: dict[str, Any] | None, policy: dict
) -> tuple[float, str] | None:
    invalidation = action.get("invalidation_price")
    if invalidation and 0 < invalidation < limit:
        return cents(invalidation), wording.say("止损取研判给出的失效位：跌破它，原判断不再成立。")
    supports = [level for level in ((market or {}).get("levels") or {}).get("support", []) if level < limit]
    if supports:
        return cents(max(supports)), wording.say("研判没有给出可用的失效位，止损取下方最近的支撑位。")
    atr_pct = ((market or {}).get("volatility") or {}).get("atr_pct")
    if atr_pct:
        multiple = policy["ticket_atr_multiple"]
        distance = multiple * atr_pct / 100
        return cents(limit * (1 - distance)), wording.say(
            "止损取入场价下方 {multiple} 倍日均真实波幅。", multiple=f"{multiple:g}"
        )
    return None


def _take_profit(
    limit: float,
    stop: float | None,
    scenarios: list[dict[str, Any]],
    market: dict[str, Any] | None,
    policy: dict,
) -> tuple[float, str] | None:
    floor = limit * (1 + policy["ticket_target_gain_pct"] / 100)
    by_name = {scenario["name"]: scenario for scenario in scenarios}  # the model's names, kept in Chinese
    if (base := by_name.get("基准")) and base["price_high"] > floor:
        return cents(base["price_high"]), wording.say("止盈取基准情景的价格上沿。")
    if (bull := by_name.get("乐观")) and (middle := (bull["price_low"] + bull["price_high"]) / 2) > floor:
        return cents(middle), wording.say("基准情景没有上行空间，止盈取乐观情景的中点。")
    resistances = [
        level for level in ((market or {}).get("levels") or {}).get("resistance", []) if level > floor
    ]
    if resistances:
        return cents(min(resistances)), wording.say("止盈取上方最近的压力位。")
    if stop is not None:
        multiple = policy["ticket_reward_multiple"]
        target = limit + multiple * (limit - stop)
        return cents(target), wording.say("止盈按 {multiple} 倍风险距离设置。", multiple=f"{multiple:g}")
    return None


def _buy(
    advisory: dict[str, Any],
    quote: dict[str, Any],
    market: dict[str, Any] | None,
    account: dict[str, Any] | None,
    position: dict[str, Any] | None,
    policy: dict,
) -> dict[str, Any]:
    analysis = advisory["analysis"]
    tranches = policy["ticket_tranches"]
    action, staged = analysis["action"], advisory["stance"] == "accumulate"
    ask = quote.get("ask") or quote["price"]
    low, high = action.get("entry_low"), action.get("entry_high")
    basis, warnings = [], []

    if not (low and high and 0 < low <= high):
        limit = ask
        basis.append(wording.say("研判没有给出买入区间，限价取当前卖一价，避免成交价滑出预期。"))
    elif ask > high:
        limit = high
        zone = {"low": f"{low:g}", "high": f"{high:g}"}
        basis.append(
            wording.say("现价高于买入区间（{low}–{high}），限价挂在区间上沿，等回落再成交。", **zone)
        )
    elif staged and ask > (middle := (low + high) / 2):
        limit = middle
        zone = {"low": f"{low:g}", "high": f"{high:g}"}
        basis.append(wording.say("建议是逢低分批，第一笔挂在买入区间（{low}–{high}）的中点。", **zone))
    else:
        limit = ask
        zone = {"low": f"{low:g}", "high": f"{high:g}"}
        basis.append(wording.say("现价已在买入区间（{low}–{high}）内或更低，限价取当前卖一价。", **zone))
    limit = cents(limit)

    stop_loss, take_profit = None, None
    if found := _stop_loss(limit, action, market, policy):
        stop_loss, note = found
        basis.append(note)
    if found := _take_profit(limit, stop_loss, analysis["scenarios"], market, policy):
        take_profit, note = found
        basis.append(note)

    cap_pct, conviction = analysis["position_cap_pct"], advisory["conviction"]
    equity = (account or {}).get("equity")
    shares = None
    if equity and equity > 0:
        cap_value = equity * cap_pct / 100
        held_value = (position or {}).get("market_value") or 0.0
        wanted = cap_value * conviction / 100 / (tranches if staged else 1)
        shares = max(0, math.floor(min(wanted, cap_value - held_value) / limit))
        terms = {"cap": f"{cap_pct:g}", "conviction": conviction, "tranches": tranches}
        basis.append(
            wording.say(
                "数量 = 账户净值 × 仓位上限 {cap}% × 把握 {conviction}% ÷ {tranches}"
                "（分 {tranches} 批，这是第一批），且买入后不超过仓位上限。",
                **terms,
            )
            if staged
            else wording.say(
                "数量 = 账户净值 × 仓位上限 {cap}% × 把握 {conviction}%，且买入后不超过仓位上限。", **terms
            )
        )
        if shares == 0:
            warnings.append(
                wording.say("这只股票的持仓已达到仓位上限。")
                if held_value >= cap_value
                else wording.say("按仓位规则算下来不足 1 股。")
            )
    else:
        warnings.append(wording.say("读不到券商账户净值，无法按资金规模计算数量，请自行填写。"))

    return {
        "side": "buy",
        "type": "limit",
        "limit_price": limit,
        "shares": shares,
        "take_profit": take_profit,
        "stop_loss": stop_loss,
        # An order resting below the market has to outlive today to be of any use, and exits last
        # only as long as the order that carries them: a day order would leave tomorrow unprotected.
        "time_in_force": "gtc" if limit < ask or stop_loss or take_profit else "day",
        "basis": basis,
        "warnings": warnings,
    }


def _sell(advisory: dict[str, Any], quote: dict[str, Any], position: dict[str, Any]) -> dict[str, Any]:
    everything = advisory["stance"] == "avoid"
    held = math.floor(position["shares"])  # whole shares: a fraction cannot be sold from here
    shares = held if everything else math.ceil(held / 2)
    odd_lot = held != position["shares"]
    return {
        "side": "sell",
        "type": "limit",
        "limit_price": cents(quote.get("bid") or quote["price"]),
        "shares": shares,
        "take_profit": None,
        "stop_loss": None,
        "time_in_force": "day",
        "basis": [
            wording.say("建议是回避，卖出全部持仓。")
            if everything
            else wording.say("建议是减仓，先卖出一半持仓。"),
            wording.say("限价取当前买一价，避免成交价滑出预期。"),
        ],
        "warnings": [wording.say("持仓里有不足 1 股的零头：这里只能按整股下单，零头请到券商处理。")]
        if odd_lot
        else [],
    }


def draft_order(
    advisory: dict[str, Any] | None,
    *,
    quote: dict[str, Any] | None,
    market: dict[str, Any] | None,
    account: dict[str, Any] | None,
    position: dict[str, Any] | None,
    settled: frozenset[str] = frozenset(),
    plan: dict[str, Any] | None = None,
    policy: dict = DEFAULTS,
) -> dict[str, Any] | None:
    """The order this advisory implies right now, or None when it implies none.

    Where the advisory carries a plan with its tranches spelt out, the order is the first tranche
    the reader has not dealt with yet (``settled`` holds the steps they have); otherwise it is
    worked out from the entry zone as before. ``plan`` is that plan as it stands now, once events
    have moved it on from what was first written; left out, the plan is taken as it was written.
    """
    if not advisory or not quote or not quote.get("price"):
        return None
    leaning = BULLISHNESS[advisory["stance"]]
    written = advisory["analysis"].get("plan") or {}
    if plan is None and "stop" in written:
        plan = plan_rules.table(written)
    if leaning > 0 and plan and plan["entries"]:
        today = plan_rules.sized(
            plan,
            price=quote["price"],
            account=account,
            position=position,
            cap_pct=advisory["analysis"]["position_cap_pct"],
            conviction=advisory["conviction"],
            settled=settled,
            multiplier=advisory.get("plan_multiplier", 1),
            lots=advisory.get("plan_lots", 0),
            target_shares=advisory.get("plan_target_shares", 0),
            starting_shares=advisory.get("plan_starting_shares"),
            starting_settled=advisory.get("plan_starting_settled") or (),
            skipped=frozenset(plan.get("skipped", ())),
        )
        unavailable = settled.union(plan.get("committed_buys", ()))
        pending = next(
            (
                entry
                for entry in today["entries"]
                if entry["id"] not in unavailable
                and (not advisory.get("plan_target_shares") or entry.get("shares"))
            ),
            None,
        )
        if pending is None:
            return None  # every tranche is dealt with: nothing left to buy under this plan
        return plan_rules.step_order({**pending, "kind": "buy"}, today, quote=quote, position=position)
    if leaning > 0:
        return _buy(advisory, quote, market, account, position, policy)
    if leaning < 0 and position and position["shares"] > 0:
        return _sell(advisory, quote, position)
    return None  # hold and watch ask for no order; there is nothing to sell without a position


def describe(ticket: dict[str, Any], symbol: str) -> str:
    """One line for an alert: what the drafted order is."""
    buy, sized = ticket["side"] == "buy", bool(ticket["shares"])
    terms = {"symbol": symbol, "limit": f"{ticket['limit_price']:g}"} | (
        {"shares": f"{ticket['shares']:g}"} if sized else {}
    )
    if buy and sized:
        parts = [wording.say("限价买入 {symbol} {shares} 股 @ ${limit}", **terms)]
    elif buy:
        parts = [wording.say("限价买入 {symbol} 数量待定 @ ${limit}", **terms)]
    elif sized:
        parts = [wording.say("限价卖出 {symbol} {shares} 股 @ ${limit}", **terms)]
    else:
        parts = [wording.say("限价卖出 {symbol} 数量待定 @ ${limit}", **terms)]
    if ticket["take_profit"]:
        parts.append(wording.say("止盈 ${price}", price=f"{ticket['take_profit']:g}"))
    if ticket["stop_loss"]:
        parts.append(wording.say("止损 ${price}", price=f"{ticket['stop_loss']:g}"))
    return wording.say("｜").join(parts)


STANDING_TYPES = ("market", "limit")  # an order sent later is sent as itself, never as another trigger
STANDING_TIFS = ("day", "gtc")
# How far past the price an order sent before or after the session may set its limit, in percent
# (``extended_pct``): the plan proposes ``plan.EXTENDED_PAST_PCT``, the reader may choose within these.
EXTENDED_PAST = (0.05, 2.0)


def standing_problems(ticket: dict[str, Any]) -> list[str]:
    """What is wrong with an order the reader wants sent later, as far as can be told in advance.

    A buy names its shares. A sale names a share of whatever is held when it fires, because the
    position it will sell may not exist yet, and carries no stop: a target and a stop as one order
    are left with the broker now, never sent later. Everything else is checked at that moment by
    ``broker_order``, against the account as it is then.
    """
    side, kind, tif = ticket.get("side"), ticket.get("type"), ticket.get("time_in_force")
    if side not in ("buy", "sell") or kind not in STANDING_TYPES or tif not in STANDING_TIFS:
        return [wording.say("预授权的订单只能是市价或限价的买卖单，有效期为当日有效或撤销前有效。")]
    problems = []
    limit = finite(ticket.get("limit_price"))
    if kind == "limit" and not (limit and limit > 0):
        problems.append(wording.say("限价单需要填写价格。"))
    low, high = EXTENDED_PAST
    if ticket.get("extended_pct") is not None and not low <= (finite(ticket["extended_pct"]) or 0.0) <= high:
        problems.append(
            wording.say(
                "盘前盘后的限价离当时价格的距离要在 {low}% 到 {high}% 之间。",
                low=f"{low:g}",
                high=f"{high:g}",
            )
        )
    if side == "buy":
        shares = finite(ticket.get("shares")) or 0.0
        if not 0 < shares <= plan_rules.MAX_SAFE_SHARES or shares != int(shares):
            problems.append(wording.say("买入需要填写股数（正整数）。"))
    else:
        share = finite(ticket.get("sell_pct")) or 0.0
        if not 1 <= share <= 100 or share != int(share):
            problems.append(wording.say("卖出需要填写卖出持仓的百分比（1 到 100 的整数）。"))
        if ticket.get("take_profit") is not None or ticket.get("stop_loss") is not None:
            problems.append(wording.say("预授权的卖出订单不能附带止盈止损。"))
    return problems


def standing_ticket(
    template: dict[str, Any], *, sellable: float, price: float | None = None
) -> dict[str, Any]:
    """The ticket a standing order comes to when it fires: a sale takes its share of what can be sold then.

    ``price`` is given when it fires before or after the regular session, as it was confirmed to
    (``extended_pct``): the price then on the side of the book it deals with - the offer for a buy,
    the bid for a sale - or the last trade where the book is empty. Nothing but a limit order fills
    there, so it goes as one that may fill in those hours, good for as long as ``plan.EXTENDED_TIF``
    says - till it is cancelled - its limit that many percent past the price on the side that fills:
    above it for a buy, below it for a sale. Where the market has turned back over the price the
    reader confirmed, the limit is counted from that price: it is never further from what they
    confirmed than the figure they confirmed. A stop cannot go with an order of this kind, so a buy
    is sent without the one it would have carried.
    """
    ticket = dict(template)
    if template["side"] == "sell":
        ticket["shares"] = math.floor(max(sellable, 0.0) * template["sell_pct"] / 100)
    if price is None:
        return ticket
    buying, past = template["side"] == "buy", template["extended_pct"] / 100
    if confirmed := finite(template.get("limit_price")) if template["type"] == "limit" else None:
        price = min(price, confirmed) if buying else max(price, confirmed)
    ticket |= {"type": "limit", "limit_price": cents(price * (1 + past if buying else 1 - past))}
    ticket |= {"time_in_force": plan_rules.EXTENDED_TIF, "stop_loss": None}
    return ticket


def describe_standing(template: dict[str, Any], *, stop: bool = False) -> str:
    """A standing order in one line, as the reader confirmed it: the order it is in the regular
    session and, where it was confirmed for the hours before and after it too, the order it is there.
    One in the stock's options is said as such an order is (``describe_option_standing``)."""
    if "legs" in template:
        return describe_option_standing(template)
    size = (
        wording.say("买入 {shares} 股", shares=int(template["shares"]))
        if template["side"] == "buy"
        else wording.say("卖出当时未受保护且可卖持股的 {share}%", share=int(template["sell_pct"]))
        if stop
        else wording.say("卖出当时持仓的 {share}%", share=int(template["sell_pct"]))
    )
    price = (
        wording.say("市价")
        if template["type"] == "market"
        else wording.say("限价 {price}", price=f"{template['limit_price']:g}")
    )
    exits = (
        wording.say("止损 {price}", price=f"{template['stop_loss']:g}") if template.get("stop_loss") else ""
    )
    lasts = wording.say("撤销前有效") if template["time_in_force"] == "gtc" else wording.say("当日有效")
    said = " ".join(part for part in (size, price, exits, lasts) if part)
    if not template.get("extended_pct"):
        return said
    past = f"{template['extended_pct']:g}"
    if TIME_IN_FORCE[plan_rules.EXTENDED_TIF][0] == "gtc":
        if template["side"] == "buy":
            return said + wording.say("；盘前盘后改发限价单（比当时价格高 {past}%，撤销前有效）", past=past)
        return said + wording.say("；盘前盘后改发限价单（比当时价格低 {past}%，撤销前有效）", past=past)
    if template["side"] == "buy":
        return said + wording.say("；盘前盘后改发限价单（比当时价格高 {past}%，当日有效）", past=past)
    return said + wording.say("；盘前盘后改发限价单（比当时价格低 {past}%，当日有效）", past=past)


def broker_order(
    symbol: str,
    ticket: dict[str, Any],
    *,
    quote: dict[str, Any] | None,
    account: dict[str, Any] | None,
    position: dict[str, Any] | None,
    market_open: bool,
    max_order_pct: float,
) -> tuple[dict[str, Any], list[str]]:
    """The reader's ticket as the request a broker is sent (in the words ``sources`` documents, which
    are Alpaca's; another broker's adapter translates them), or everything that is wrong with it.

    The ticket arrives from a browser, so nothing in it is trusted: every number is checked here,
    and the rules that keep an order from doing something the reader did not mean live here too.
    ``market_open`` is the regular session as the broker's clock has it.

    A buy may carry its exits (a bracket, or the stop alone). A sale may carry one thing, a stop
    under its own limit, and is then the two exits of a holding as one order (``order_class``
    ``oco``): sold at the limit or, should the price fall through the stop first, at the market.
    """
    side, kind, tif = ticket.get("side"), ticket.get("type"), ticket.get("time_in_force")
    if side not in ("buy", "sell") or kind not in ORDER_TYPES or tif not in TIME_IN_FORCE:
        return {}, [wording.say("订单的方向、类型或有效期不正确。")]
    buying, extended = side == "buy", TIME_IN_FORCE[tif][1]
    shares = finite(ticket.get("shares")) or 0.0
    limit = finite(ticket.get("limit_price")) if kind in ("limit", "stop_limit") else None
    stop = finite(ticket.get("stop_price")) if kind in ("stop", "stop_limit") else None
    take_profit, stop_loss = finite(ticket.get("take_profit")), finite(ticket.get("stop_loss"))
    reference = (quote or {}).get("ask" if buying else "bid") or (quote or {}).get("price")
    entry = limit if kind in ("limit", "stop_limit") else stop if kind == "stop" else reference

    problems = []
    if not 0 < shares <= plan_rules.MAX_SAFE_SHARES or shares != int(shares):
        problems.append(wording.say("股数必须是正整数。"))
    if kind in ("limit", "stop_limit") and not (limit and limit > 0):
        problems.append(wording.say("限价单需要填写价格。"))
    if kind in ("stop", "stop_limit") and not (stop and stop > 0):
        problems.append(wording.say("止损单需要填写触发价。"))
    if kind == "market" and not reference:
        problems.append(wording.say("没有当前报价，无法核对市价单的金额。"))
    elif kind == "market" and buying and not market_open:
        # It would wait for the open and fill at whatever the open brings: no cap can be checked.
        problems.append(
            wording.say("休市时不接受市价买单：它要等开盘才成交，价格可能远离现在的报价。请改用限价单。")
        )
    if take_profit is not None or stop_loss is not None:
        if extended:
            problems.append(wording.say("盘前盘后订单不能附带止盈止损。"))
        if buying and entry and take_profit is not None and take_profit <= entry:
            problems.append(wording.say("止盈价必须高于入场价。"))
        if buying and entry and stop_loss is not None and not 0 < stop_loss < entry:
            problems.append(wording.say("止损价必须低于入场价。"))
        # A sale has no exits of its own. One thing it may carry is an order in itself: a limit sale
        # with a stop under it is the two exits of a holding, of which the broker fills one and
        # cancels the other. The limit is where profit is taken, so there is no second target to name.
        if not buying and (take_profit is not None or kind != "limit"):
            problems.append(
                wording.say(
                    "卖出持仓的订单只能这样带止损：限价卖出，再加一个比限价低的止损价。"
                    "两头是同一张单，成交一头、另一头撤销。"
                )
            )
        elif not buying and limit and not 0 < cents(stop_loss) < cents(limit):
            problems.append(wording.say("止损价必须低于这张卖单的限价：限价是止盈的一头，止损是另一头。"))
        elif not buying and reference and stop_loss >= reference:
            problems.append(
                wording.say(
                    "止损价必须低于现在的价格（{price}）：已经到了止损位，就直接卖出，挂不上止损单。",
                    price=f"{reference:g}",
                )
            )
    if extended and kind != "limit":
        problems.append(wording.say("盘前盘后订单只能是限价单。"))
    held = max((position or {}).get("shares") or 0.0, 0.0)
    # ``sellable`` is what open sell orders have not already laid claim to; without it, all that is held.
    sellable = max(min(held, (position or {}).get("sellable", held)), 0.0)
    if not buying and shares > sellable:
        # Shares under a call that was sold are promised to its buyer until the call is bought back.
        covering = min(max((position or {}).get("covering") or 0.0, 0.0), held - sellable)
        taken = held - sellable - covering  # laid claim to by sell orders still working
        counts = {"held": f"{held:g}", "covering": f"{covering:g}", "taken": f"{taken:g}"}
        if covering and taken > 0:
            problems.append(
                wording.say(
                    "只能卖出已持有的股票（现持有 {held} 股，其中 {covering} 股担保着卖出的看涨期权"
                    "（要卖出它们，先把看涨期权买回来），{taken} 股已被未成交的卖单占用），本系统不做空。",
                    **counts,
                )
            )
        elif covering:
            problems.append(
                wording.say(
                    "只能卖出已持有的股票（现持有 {held} 股，其中 {covering} 股担保着卖出的看涨期权"
                    "（要卖出它们，先把看涨期权买回来）），本系统不做空。",
                    **counts,
                )
            )
        elif taken > 0:
            problems.append(
                wording.say(
                    "只能卖出已持有的股票（现持有 {held} 股，其中 {taken} 股已被未成交的卖单占用），"
                    "本系统不做空。",
                    **counts,
                )
            )
        else:
            problems.append(wording.say("只能卖出已持有的股票（现持有 {held} 股），本系统不做空。", **counts))
    equity = (account or {}).get("equity")
    if buying and not equity:
        problems.append(wording.say("读不到账户净值，无法核对单笔买入上限。"))
    elif buying and entry and shares * entry > equity * max_order_pct / 100:
        problems.append(
            wording.say(
                "订单金额超过了单笔上限（账户净值的 {pct}%），上限可以在设置里调整。",
                pct=f"{max_order_pct:g}",
            )
        )
    # Outside the regular session a buy that works in the hours around it is held to what the account
    # may borrow overnight, where the broker says what that is: the leverage of the day is not lent
    # then, and the broker turns the order down (Alpaca's 24/5 page, and its answer to two such
    # orders on 2026-12-06).
    overnight = finite((account or {}).get("overnight_buying_power"))
    if (
        buying
        and extended
        and not market_open
        and entry
        and overnight is not None
        and shares * entry > overnight
    ):
        problems.append(
            wording.say(
                "现在不在常规交易时段：含盘前盘后的买单只能用隔夜购买力（最多 2 倍，不能用日内的杠杆），"
                "这个账户现在的隔夜购买力是 {power}，这笔约 {amount}。可以改小数量，或等常规交易时段用"
                "不含盘前盘后的单买入（收盘时持仓仍要在隔夜购买力之内，否则会被追加保证金）；"
                "入金或卖出部分持仓也能腾出隔夜购买力。",
                power=f"{max(overnight, 0):,.0f}",
                amount=f"{shares * entry:,.0f}",
            )
        )
    if problems:
        return {}, problems

    def price(value: float) -> str:
        return f"{cents(value):.{2 if value >= 1 else 4}f}"

    request: dict[str, Any] = {
        "symbol": symbol,
        "side": side,
        "type": kind,
        "qty": str(int(shares)),
        "time_in_force": TIME_IN_FORCE[tif][0],
    }
    if limit:
        request["limit_price"] = price(limit)
    if stop:
        request["stop_price"] = price(stop)
    if extended:
        request["extended_hours"] = True
    legs: dict[str, Any] = {}
    if take_profit is not None:
        legs["take_profit"] = {"limit_price": price(take_profit)}
    if stop_loss is not None:
        legs["stop_loss"] = {"stop_price": price(stop_loss)}
    if legs and not buying:
        # The two exits of a holding and no entry ("one cancels the other"): the sale's own limit is
        # the take-profit's, and the request names it there and nowhere else.
        request.update(order_class="oco", take_profit={"limit_price": request.pop("limit_price")}, **legs)
    elif legs:  # on a buy both exits make a bracket; one alone is "one triggers other"
        request.update(order_class="bracket" if len(legs) == 2 else "oto", **legs)
    return request, []


def price_change(
    order: dict[str, Any], prices: dict[str, Any], *, account: dict[str, Any] | None, max_order_pct: float
) -> tuple[dict[str, Any], list[str]]:
    """New prices for an order already working at the broker, as the change to ask for, or what is wrong.

    Only a price the order has can be changed: a limit order's limit, a stop's trigger, both for a
    stop-limit. Its side, its size and its kind stay as they are, so the one thing a change can make
    bigger is what a buy would cost: that is held to the same ceiling as a new order.
    """
    kind, buying = order.get("type"), order.get("side") == "buy"
    limited, stopped = kind in ("limit", "stop_limit"), kind in ("stop", "stop_limit")
    asked_limit, asked_stop = finite(prices.get("limit_price")), finite(prices.get("stop_price"))
    problems = []
    if not (limited or stopped):
        problems.append(wording.say("这类订单没有可以修改的价格。"))
    if (asked_limit is not None and not limited) or (asked_stop is not None and not stopped):
        problems.append(wording.say("只能修改这笔订单本来就有的价格。"))
    limit = (asked_limit if asked_limit is not None else order.get("limit_price")) if limited else None
    stop = (asked_stop if asked_stop is not None else order.get("stop_price")) if stopped else None
    if (limited and not (limit and limit > 0)) or (stopped and not (stop and stop > 0)):
        problems.append(wording.say("价格必须大于 0。"))
    if problems:
        return {}, problems
    limit, stop = limit and cents(limit), stop and cents(stop)
    if (limit, stop) == (order.get("limit_price"), order.get("stop_price")):
        problems.append(wording.say("价格没有变化。"))
    if limit and stop and (limit < stop if buying else limit > stop):
        problems.append(
            wording.say("止损限价单的限价要给触发后留出成交的余地：买入时不低于触发价，卖出时不高于触发价。")
        )
    remaining = max((order.get("shares") or 0.0) - (order.get("filled") or 0.0), 0.0)
    equity = (account or {}).get("equity")
    if buying and not equity:
        problems.append(wording.say("读不到账户净值，无法核对单笔买入上限。"))
    elif buying and remaining * (limit or stop) > equity * max_order_pct / 100:
        problems.append(
            wording.say(
                "改价后这笔买单的金额超过了单笔上限（账户净值的 {pct}%），上限可以在设置里调整。",
                pct=f"{max_order_pct:g}",
            )
        )
    if problems:
        return {}, problems
    change = {"limit_price": limit, "stop_price": stop}
    return {key: f"{value:.{2 if value >= 1 else 4}f}" for key, value in change.items() if value}, []


# --- orders in listed options ---------------------------------------------------------------

OCC_CONTRACT = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
PAST_QUOTE = 0.10  # a limit this far beyond the quote it would trade against looks like a slip of the finger
SLACK = 0.05  # dollars a share: what "beyond the quote" allows an option that costs next to nothing
COMBINED = 3  # the option level a broker asks for an order of two legs that fill together
# One leg, by what it does: the use it makes up when it stands alone.
ALONE = {
    ("open", "buy", "put"): "protective_put",
    ("open", "sell", "call"): "covered_call",
    ("open", "sell", "put"): "cash_secured_put",
    ("open", "buy", "call"): "long_call",
}
OPTION_ACTIONS = {("buy", "open"), ("sell", "open"), ("sell", "close"), ("buy", "close")}  # side, intent


def contract_terms(contract: Any) -> dict[str, Any] | None:
    """What a standard US option symbol says of itself: the stock, the expiry, call or put, the strike.

    A contract adjusted for a split or a merger carries a figure in its root and does not read as
    one of these: it no longer stands for a hundred shares, so nothing here deals in it.
    """
    found = OCC_CONTRACT.match(contract if isinstance(contract, str) else "")
    if not found:
        return None
    underlying, year, month, day, kind, strike = found.groups()
    try:
        expiry = date(2000 + int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None
    return {
        "underlying": underlying,
        "expiry": expiry,
        "kind": "call" if kind == "C" else "put",
        "strike": int(strike) / 1000,
    }


def _use(legs: list[dict[str, Any]]) -> str | None:
    """Which of the uses taken here the legs make up, or None when they are none of them."""
    intents = {leg["intent"] for leg in legs}
    if len(legs) == 1:
        leg = legs[0]
        return "close" if intents == {"close"} else ALONE.get((leg["intent"], leg["side"], leg["kind"]))
    if len(legs) != 2 or len({leg["expiry"] for leg in legs}) != 1 or len(intents) != 1:
        return None
    bought, sold = (next((leg for leg in legs if leg["side"] == side), None) for side in ("buy", "sell"))
    if bought is None or sold is None:
        return None
    if intents == {"close"}:  # a pair that was opened together, taken off together
        return "close"
    if bought["kind"] != "put":
        return None
    if sold["kind"] == "put":
        return "put_spread" if sold["strike"] < bought["strike"] else None
    return "collar" if sold["strike"] > bought["strike"] else None


def _leg(leg: dict[str, Any], **terms: Any) -> str:
    """One leg of an option order in words: a whole sentence for each thing a leg can do."""
    terms |= {"expiry": leg["expiry"], "strike": f"{leg['strike']:g}"}
    action, put = (leg["side"], leg["intent"]), leg["kind"] == "put"
    if action == ("buy", "open") and put:
        return wording.say("买入 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看跌期权", **terms)
    if action == ("buy", "open"):
        return wording.say("买入 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看涨期权", **terms)
    if action == ("sell", "open") and put:
        return wording.say("卖出 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看跌期权", **terms)
    if action == ("sell", "open"):
        return wording.say("卖出 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看涨期权", **terms)
    if action == ("sell", "close") and put:
        return wording.say("卖出平仓 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看跌期权", **terms)
    if action == ("sell", "close"):
        return wording.say("卖出平仓 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看涨期权", **terms)
    if put:
        return wording.say("买回平仓 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看跌期权", **terms)
    return wording.say("买回平仓 {count} 张 {symbol} {expiry} 到期、行权价 {strike} 的看涨期权", **terms)


def describe_option(request: dict[str, Any]) -> str:
    """An option order in one line, as the confirmation dialog and the record word it."""
    legs = [_leg(leg, count=request["qty"], symbol=request["underlying"]) for leg in request["legs"]]
    limit = float(request["limit_price"])
    if len(legs) == 1:
        price = wording.say("限价 {price}", price=f"{limit:.2f}")
    elif limit >= 0:  # one price for the pair: what is paid for one less what is received for the other
        price = wording.say("两腿一起成交，每股净付出不超过 {price}", price=f"{limit:.2f}")
    else:
        price = wording.say("两腿一起成交，每股净收入不少于 {price}", price=f"{-limit:.2f}")
    return wording.say("，").join((wording.say("；").join(legs), price, wording.say("当日有效")))


def describe_option_standing(template: dict[str, Any]) -> str:
    """An option order confirmed in advance in one line, as the reader confirmed it: its limit is the
    worst price it may be sent at, not the price it will be sent at."""
    legs = [leg | contract_terms(leg["contract"]) for leg in template["legs"]]  # type: ignore[operator]
    said = [_leg(leg, count=template["contracts"], symbol=leg["underlying"]) for leg in legs]
    limit = float(template["limit_price"])
    if len(legs) > 1 and limit >= 0:
        price = wording.say("两腿一起成交，每股净付出不超过 {price}", price=f"{limit:.2f}")
    elif len(legs) > 1:
        price = wording.say("两腿一起成交，每股净收入不少于 {price}", price=f"{-limit:.2f}")
    elif legs[0]["side"] == "buy":
        price = wording.say("限价不高于 {price}", price=f"{limit:.2f}")
    else:
        price = wording.say("限价不低于 {price}", price=f"{limit:.2f}")
    return wording.say("，").join((wording.say("；").join(said), price, wording.say("当日有效")))


def option_standing_ticket(
    template: dict[str, Any], quotes: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], bool]:
    """The ticket an option order confirmed in advance comes to when it is sent, and whether it goes
    at the limit confirmed because the quotes are past it.

    The reader confirmed the contracts, how many, and the worst price it may be sent at. It is priced
    as the card prices every use - a buy at the ask, a sale at the bid, as ``quotes`` have them at
    that moment - and never worse than the limit confirmed: where the quotes then are worse than
    that, it goes at the limit confirmed and waits there, which the reader is told. Per share, above
    nought money out: for two legs their net, for one leg sold its own price the other way round. A
    quote that cannot be read leaves the ticket as confirmed; ``option_order`` then says that it
    cannot be checked.
    """
    legs, at_quotes = template["legs"], 0.0
    for leg in legs:
        bid, ask = (finite((quotes.get(leg["contract"]) or {}).get(side)) for side in ("bid", "ask"))
        if not (bid is not None and ask and 0 <= bid <= ask):
            return dict(template), False
        at_quotes += ask if leg["side"] == "buy" else -bid
    selling_one = len(legs) == 1 and legs[0]["side"] == "sell"
    confirmed = float(template["limit_price"])
    bound = -confirmed if selling_one else confirmed
    net = min(bound, at_quotes)
    return template | {"limit_price": round(-net if selling_one else net, 2)}, round(at_quotes - bound, 2) > 0


def option_order(
    underlying: str,
    ticket: dict[str, Any],
    *,
    quotes: dict[str, dict[str, Any]],
    account: dict[str, Any] | None,
    shares: float,
    free_shares: float,
    held: list[dict[str, Any]],
    working: list[dict[str, Any]],
    market_open: bool,
    today: date,
    max_order_pct: float,
) -> tuple[dict[str, Any], list[str]]:
    """The reader's option ticket as the request a broker is sent, or everything that is wrong with it.

    The ticket arrives from a browser and nothing in it is trusted. It names one or two legs
    (``contract``, ``side``, ``intent``: open or close), how many ``contracts`` and one
    ``limit_price`` per share - for two legs their net, negative when money is to be received.
    Only the uses the plan card offers are taken, and each only as far as the account covers it:

    - a put bought for shares that are held, alone or paid for in part by a lower put sold with it
      (a spread) or by a call sold above it against the same shares (a collar);
    - a call sold against shares that are held and promised to nothing else;
    - a put sold against buying power the broker says is there to buy the shares with;
    - a call bought in place of buying the shares, for no more shares than one order may buy;
    - what is already held, closed: a long option sold, a short one bought back.

    ``quotes`` are the legs' bids and asks read a moment ago; ``held`` and ``working`` are the
    account's option positions and option orders in this stock, ``free_shares`` the shares neither
    a sell order nor a call already sold lays claim to. Limit orders, for the day, in the regular
    session: an option has no price outside it.
    """
    rows = ticket.get("legs")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2:
        return {}, [wording.say("期权委托只能是一腿或两腿。")]
    legs = []
    for row in rows:
        terms = contract_terms(row.get("contract")) if isinstance(row, dict) else None
        action = (row.get("side"), row.get("intent")) if isinstance(row, dict) else None
        if terms is None or action not in OPTION_ACTIONS or terms["underlying"] != underlying:
            return {}, [wording.say("委托里的期权合约、买卖方向或开平仓不正确。")]
        legs.append({"contract": row["contract"], "side": action[0], "intent": action[1]} | terms)
    use = _use(legs)
    if use is None or len({leg["contract"] for leg in legs}) != len(legs):
        return {}, [
            wording.say(
                "看板只下这几种期权单：给持仓买入看跌（可以配上卖出更低的看跌或更高的看涨）、卖出备兑看涨、"
                "卖出现金担保看跌、买入看涨代替买入正股，以及把已有的期权平掉。"
            )
        ]

    problems: list[str] = []
    contracts = finite(ticket.get("contracts")) or 0.0
    limit = finite(ticket.get("limit_price"))
    if contracts <= 0 or contracts != int(contracts):
        problems.append(wording.say("张数必须是正整数。"))
    if limit is None or (len(legs) == 1 and limit <= 0):
        problems.append(wording.say("期权委托需要填写限价。"))
    if not market_open:
        problems.append(wording.say("期权只在常规交易时段成交，也只在这个时段有报价：请在开盘后下单。"))
    if use != "close" and any(leg["expiry"] <= today.isoformat() for leg in legs):
        problems.append(wording.say("合约今天到期或已经到期，不能再开新仓。"))
    books = {}
    for leg in legs:
        bid, ask = (finite((quotes.get(leg["contract"]) or {}).get(side)) for side in ("bid", "ask"))
        if not (bid is not None and ask and 0 <= bid <= ask):
            problems.append(
                wording.say("读不到 {contract} 现在的买卖报价，没法核对价格。", contract=leg["contract"])
            )
        books[leg["contract"]] = (bid or 0.0, ask or 0.0)
    if problems:
        return {}, problems
    contracts = int(contracts)

    # What the order pays a share, at its limit and at the quotes as they stand (a buy at the ask, a
    # sale at the bid): above nought is money out, below it money in.
    net = limit if len(legs) > 1 or legs[0]["side"] == "buy" else -limit
    at_quotes = sum(
        books[leg["contract"]][1] if leg["side"] == "buy" else -books[leg["contract"]][0] for leg in legs
    )
    if net > at_quotes + max(abs(at_quotes) * PAST_QUOTE, SLACK):
        if len(legs) > 1 and at_quotes >= 0:
            problems.append(
                wording.say(
                    "限价比现在的报价差得太多（按报价是每股净付出 {price}）：像是输错了。",
                    price=f"{at_quotes:.2f}",
                )
            )
        elif len(legs) > 1:
            problems.append(
                wording.say(
                    "限价比现在的报价差得太多（按报价是每股净收入 {price}）：像是输错了。",
                    price=f"{-at_quotes:.2f}",
                )
            )
        elif legs[0]["side"] == "buy":
            problems.append(
                wording.say(
                    "限价 {limit} 比现在的卖价 {ask} 高出太多：像是输错了。",
                    limit=f"{limit:.2f}",
                    ask=f"{at_quotes:.2f}",
                )
            )
        else:
            problems.append(
                wording.say(
                    "限价 {limit} 比现在的买价 {bid} 低太多：像是输错了。",
                    limit=f"{limit:.2f}",
                    bid=f"{-at_quotes:.2f}",
                )
            )

    def position(contract: str) -> float:
        """Contracts of one option the account holds free of any order: negative for one sold short."""
        row = next((row for row in held if row["contract"] == contract), None)
        return 0.0 if row is None else float(row.get("available", row["contracts"]) or 0.0)

    def resting(side: str, intent: str, kind: str) -> float:
        """Contracts that option orders still working would add on that side."""
        return sum(
            (order.get("contracts") or 0.0) - (order.get("filled") or 0.0)
            for order in working
            for leg in order.get("legs") or []
            if (leg["side"], leg["intent"], leg["kind"]) == (side, intent, kind)
        )

    level, buying_power = (
        (account or {}).get("options_level"),
        finite((account or {}).get("options_buying_power")),
    )
    equity = (account or {}).get("equity")
    opening = [leg for leg in legs if leg["intent"] == "open"]
    if use != "close":
        if level is None:
            problems.append(wording.say("券商没有说明这个账户的期权权限，不能从看板下期权单。"))
        elif level < NEEDS[use]:
            problems.append(
                wording.say(
                    "券商给这个账户开的期权权限是 {level} 级，{use}需要 {needs} 级。",
                    level=level,
                    use=wording.say(NAMES[use]),
                    needs=NEEDS[use],
                )
            )
        if buying_power is None or not equity:
            problems.append(wording.say("读不到账户的期权购买力或净值，没法核对这笔委托。"))
    # Two legs leave as one order, and a broker keeps such orders for its highest level: an account that
    # may do each leg alone still cannot send them together. (Where a leg alone is beyond it, that was said.)
    each_alone = use == "close" or (level is not None and level >= NEEDS[use])
    if len(legs) > 1 and level is not None and level < COMBINED and each_alone:
        problems.append(
            wording.say(
                "两腿一起成交的组合单需要 {combined} 级期权权限，这个账户是 {level} 级："
                "可以把两腿分开，各下一笔。",
                combined=COMBINED,
                level=level,
            )
        )
    lots = int(max(shares, 0.0) // LOT)
    for leg in opening:
        if (leg["side"], leg["kind"]) == ("buy", "put"):
            puts = sum(row["contracts"] for row in held if row["kind"] == "put" and row["contracts"] > 0)
            room = lots - int(puts + resting("buy", "open", "put"))
            if contracts > room:
                problems.append(
                    wording.say(
                        "买入的看跌是给持仓加保护用的：现持有 {shares} 股，最多保 {lots} 张，"
                        "已有或在途的看跌占了 {taken} 张。",
                        shares=f"{shares:g}",
                        lots=lots,
                        taken=lots - max(room, 0),
                    )
                    if lots
                    else wording.say("买入的看跌是给持仓加保护用的：现在的持仓不足一手（100 股）。")
                )
        elif (leg["side"], leg["kind"]) == ("sell", "call"):
            room = int(max(free_shares, 0.0) // LOT)
            if contracts > room:
                problems.append(
                    wording.say(
                        "卖出的看涨必须有正股担保：没有被占用的持仓是 {free} 股，最多卖 {room} 张。",
                        free=f"{max(free_shares, 0.0):g}",
                        room=room,
                    )
                )
        elif (leg["side"], leg["kind"]) == ("sell", "put") and use == "cash_secured_put":
            promised = leg["strike"] * LOT * contracts  # what buying the shares at the strike would take
            if buying_power is not None and promised > buying_power:
                problems.append(
                    wording.say(
                        "卖出的看跌要有资金担保：按行权价买入需要 {promised} 美元，"
                        "账户的期权购买力现在是 {power} 美元。",
                        promised=f"{promised:,.0f}",
                        power=f"{max(buying_power, 0):,.0f}",
                    )
                )
            if equity and promised > equity * max_order_pct / 100:
                problems.append(
                    wording.say(
                        "按行权价买入的金额超过了单笔上限（账户净值的 {pct}%），上限可以在设置里调整。",
                        pct=f"{max_order_pct:g}",
                    )
                )
        elif (leg["side"], leg["kind"]) == ("buy", "call"):
            # A call stands in for buying that many shares: it is held to the ceiling on buying them,
            # however little it costs. What it costs is held to the buying power below, like any buy.
            stands_for = leg["strike"] * LOT * contracts
            if equity and stands_for > equity * max_order_pct / 100:
                problems.append(
                    wording.say(
                        "这些看涨期权对应 {shares} 股、按行权价约 {value} 美元，"
                        "超过了单笔上限（账户净值的 {pct}%），上限可以在设置里调整。",
                        shares=contracts * LOT,
                        value=f"{stands_for:,.0f}",
                        pct=f"{max_order_pct:g}",
                    )
                )
    for leg in legs:
        if leg["intent"] != "close":
            continue
        have = position(leg["contract"])
        closable = {"count": f"{abs(have):g}"}
        if leg["side"] == "sell" and have < contracts:
            problems.append(
                wording.say("平仓的张数超过了账户里持有的这张合约（{count} 张可平）。", **closable)
            )
        elif leg["side"] != "sell" and -have < contracts:
            problems.append(
                wording.say("平仓的张数超过了账户里卖出过的这张合约（{count} 张可平）。", **closable)
            )
    if use == "close" and len(legs) == 1 and legs[0]["side"] == "sell" and legs[0]["kind"] == "put":
        # A put sold under this one leans on it: sold alone, it would leave that sale standing on nothing.
        leg = legs[0]
        leaning = sum(
            -row["contracts"]
            for row in held
            if row["kind"] == "put"
            and row["contracts"] < 0
            and row["expiry"] == leg["expiry"]
            and row["strike"] < leg["strike"]
        )
        covering = sum(
            row["contracts"]
            for row in held
            if row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] == leg["expiry"]
        )
        if covering - contracts < leaning:
            problems.append(
                wording.say(
                    "这张看跌下面还有一张卖出的看跌靠它担保：先把卖出的那张买回来，或者两张作为一笔一起平掉。"
                )
            )
    paid = max(net, 0.0) * LOT * contracts  # what the order may take out of the account
    if use != "close" and buying_power is not None and paid > buying_power:
        problems.append(
            wording.say(
                "这笔委托最多付出 {paid} 美元，账户的期权购买力现在是 {power} 美元。",
                paid=f"{paid:,.0f}",
                power=f"{max(buying_power, 0):,.0f}",
            )
        )
    if use != "close" and equity and paid > equity * max_order_pct / 100:
        problems.append(
            wording.say(
                "委托金额超过了单笔上限（账户净值的 {pct}%），上限可以在设置里调整。",
                pct=f"{max_order_pct:g}",
            )
        )
    if problems:
        return {}, list(dict.fromkeys(problems))
    return {
        "underlying": underlying,
        "use": use,
        "legs": legs,
        "qty": str(contracts),
        "type": "limit",
        # Per share, as an option is quoted. For two legs it is their net: negative when the order
        # is to bring money in. One leg carries its own price, and its side says which way it goes.
        "limit_price": f"{limit:.2f}",
        "time_in_force": "day",
    }, []
