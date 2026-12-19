"""The account's stress and the ways through an event, put together from what the service has read.

``analytics/stress.py``, ``valuation.py`` and ``alternatives.py`` are pure: they are given a
holding, a chain, a stop. This gathers those from the planner, the research and the store as they
stand - nothing is fetched for it but the earnings calendar's own cached answer - and hands back
what the pages show. It reads and never acts: no order is drafted, changed or sent from here, and
the one figure that goes anywhere else is the room the reader's budget leaves for a plan still to
be written (``room_pct``, which ``Engine`` hands to the analyst).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from . import wording
from .analytics import alternatives, overlays, stress, valuation
from .analytics.options import term
from .analytics.ticket import CLOSED
from .research import Research
from .settings import Settings
from .store import Store
from .util import finite, market_day

if TYPE_CHECKING:
    from .planner import Planner

AFTER_OPEN = "before_open"  # a calendar's word for results that are out before the session begins


def _position(research: Research, watch: dict[str, Any] | None, symbol: str, price: float | None) -> Any:
    """The reader's stake in a stock: as the page has it where the stock is watched, and else
    straight off the account."""
    if watch is not None:
        return research.position(watch, price)
    return research.holdings.get(symbol)


def _buys(
    symbol: str, working: list[dict[str, Any]], exposure: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The buys of one stock still to fill, each counted once: orders working at the broker, buys
    confirmed in advance, and of the plan's tranches still to come only the shares neither of those
    is already for - an order placed for a tranche is that tranche. They are told apart by count
    and from the dearest tranche down, which is the order a plan is carried out in."""
    buys = [
        {
            "shares": (finite(order.get("shares")) or 0.0) - (finite(order.get("filled")) or 0.0)
            if finite(order.get("shares"))
            else None,
            "price": finite(order.get("limit_price")) or finite(order.get("stop_price")),
            "source": "working",
        }
        for order in working
        if order.get("symbol") == symbol and order.get("side") == "buy" and order.get("status") not in CLOSED
    ]
    buys += [row | {"source": "standing"} for row in (exposure or {}).get("standing") or ()]
    spoken_for = sum(finite(row.get("shares")) or 0.0 for row in buys)
    tranches = sorted(
        (exposure or {}).get("entries") or (),
        key=lambda entry: -(entry["price"] if entry["price"] is not None else float("inf")),
    )
    for entry in tranches:
        taken = min(spoken_for, entry["shares"])
        spoken_for -= taken
        if entry["shares"] - taken > 0:
            buys.append({"shares": entry["shares"] - taken, "price": entry["price"], "source": "planned"})
    return buys


def lines(planner: Planner, research: Research, store: Store) -> list[dict[str, Any]]:
    """Every stock the account has something at stake in, as ``stress.portfolio`` takes it: what is
    held, the options on it, the buys still to fill and the plan's stop. Watched stocks with a plan
    that buys are among them even where nothing is held yet."""
    working = research.working or []
    watched = {watch["symbol"]: watch for watch in store.watchlist()}
    symbols = (
        set(research.holdings)
        | set(research.option_holdings)
        | {order["symbol"] for order in working if order.get("side") == "buy" and order.get("symbol")}
        | set(watched)
    )
    rows = []
    for symbol in sorted(symbols):
        watch = watched.get(symbol)
        held = research.holdings.get(symbol) or {}
        price = (research.quote(symbol) or {}).get("price") or finite(held.get("price"))
        position = _position(research, watch, symbol, price)
        exposure = planner.exposure(symbol, position) if watch else None
        rows.append(
            {
                "symbol": symbol,
                "shares": (position or {}).get("shares"),
                "price": price,
                "stop": (exposure or {}).get("stop"),
                "options": research.options_held(symbol),
                "settling": bool(planner.settling(symbol)),
                "group": research.sector_fund(symbol) or (watch or {}).get("sector_etf") or "",
                "buys": _buys(symbol, working, exposure),
                "watched": watch is not None,
                "planned": exposure is not None,
            }
        )
    return rows


def account_stress(
    planner: Planner, research: Research, store: Store, settings: Settings, *, without: str | None = None
) -> dict[str, Any]:
    """The account under stress as things stand (``stress.portfolio``). ``without`` leaves one
    stock out: what is at stake in everything else, which is what that stock's own plan has to fit
    beside."""
    rows = [row for row in lines(planner, research, store) if row["symbol"] != without]
    result = stress.portfolio(
        rows,
        equity=finite((research.account or {}).get("equity")),
        budget_pct=float(settings["plan"]["risk_budget_pct"]),
        today=market_day(),
        policy=settings["tuning"],
    )
    listed = {row["symbol"]: row for row in rows}
    for row in result["by_symbol"]:
        row["watched"], row["planned"] = listed[row["symbol"]]["watched"], listed[row["symbol"]]["planned"]
    return result | {
        "as_of": research.account_as_of if research.account else None,
        "simulated": research.account_mode == "simulated",
    }


def room_pct(
    planner: Planner, research: Research, store: Store, settings: Settings, symbol: str
) -> float | None:
    """What the reader's budget for the whole account leaves for one more stop, as a share of the
    account, with everything but ``symbol`` under stress: the most that stock's own plan may cost.
    None only when no budget is set. Incomplete exposure cannot free up buying room."""
    if float(settings["tuning"]["stress_portfolio_budget_pct"]) <= 0:
        return None
    return account_stress(planner, research, store, settings, without=symbol)["budget"]["room_pct"] or 0.0


def put_snapshot(
    research: Research, symbol: str, *, stop: float | None, after: date | None = None
) -> dict[str, Any] | None:
    """The protective put the card would offer for a stock at this moment, as it is quoted
    (``alternatives.protective_quote``), with when the chain was read. For a record made when a
    stop's price comes: what could have been held in the stop's place, in quotes that were there to
    be seen and no model's price. None where there is no chain, no price or no put to offer."""
    chain, price = research.chain(symbol), (research.quote(symbol) or {}).get("price")
    if not chain or chain.get("research_only") or not price:
        return None
    quote = alternatives.protective_quote(
        chain["contracts"], spot=price, stop=stop, today=market_day(), after=after, policy=research.policy()
    )
    return quote and quote | {"chain_at": chain.get("at"), "chain_feed": chain.get("feed")}


async def _event(planner: Planner, research: Research, symbol: str) -> dict[str, Any] | None:
    """The event the comparison is for: the next dated one the plan waits for, or else the next
    day a calendar lists the company's results on. ``horizon`` is the first morning it is behind."""
    if ahead := planner.event_ahead(symbol):
        return {
            "what": ahead["what"],
            "day": ahead["day"],
            "horizon": ahead["day"] + timedelta(days=1),
            "outcomes": ahead["outcomes"],
            "from": "plan",
        }
    listed = await research.earnings_calendar(symbol)
    today = market_day()
    for row in (listed or {}).get("dates") or ():
        try:
            day = date.fromisoformat(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if day >= today and not row.get("reported"):
            early = row.get("session") == AFTER_OPEN
            return {
                "what": wording.say("财报"),
                "day": day,
                # Out before the open, the same morning is the morning after.
                "horizon": day if early and day > today else day + timedelta(days=1),
                "outcomes": [],
                "from": "calendar",
                "source": listed["source"],
            }
    return None


def _held_legs(held: list[dict[str, Any]], listed: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The options the account holds, as ``valuation.after_event`` takes a leg: what each stands
    at now is its mark in the account, and its quote and volatility are the chain's."""
    legs = []
    for row in held:
        count, value = finite(row.get("contracts")), finite(row.get("market_value"))
        mark = finite(row.get("price"))
        if mark is None and value is not None and count:
            mark = abs(value) / (abs(count) * overlays.LOT)
        legs.append(
            {key: row.get(key) for key in ("contract", "kind", "strike", "expiry", "contracts", "bid", "ask")}
            | {"mark": mark, "iv": (listed.get(row.get("contract")) or {}).get("iv")}
        )
    return legs


async def after_event(
    planner: Planner,
    research: Research,
    store: Store,
    settings: Settings,
    symbol: str,
    *,
    budget_pct: float | None = None,
    budget_usd: float | None = None,
) -> dict[str, Any]:
    """What the reader's holding comes to the morning after the stock's next event, and the ways of
    being there that risk the same money, side by side (``valuation``, ``alternatives``).

    The reader gives a dollar amount or a share of the account. By default use their
    budget for one stock. Where something it needs is not there - no price, no event with a date -
    the answer says which (``available`` false, ``why``) and estimates nothing.
    """
    watch, policy = store.watch(symbol), settings["tuning"]
    price = (research.quote(symbol) or {}).get("price")
    if not price:
        return {"available": False, "why": wording.say("读不到现价，无法估算。")}
    account = research.account or {}
    equity = finite(account.get("equity"))
    event = await _event(planner, research, symbol)
    if event is None:
        return {
            "available": False,
            "why": wording.say(
                "计划里没有带日期、还在等的事件，财报日历也没有列出下一次财报：没有可以估算的“事件之后”。"
            ),
        }
    today = market_day()
    chain = research.chain(symbol)
    usable = bool(chain) and not chain.get("research_only")
    contracts = chain["contracts"] if usable else []
    listed = {row["symbol"]: row for row in contracts}
    structure = term(contracts, price, today) if contracts else []
    event_days = (event["day"] - today).days
    premium = valuation.event_premium(structure, event_days=event_days)
    spanning = next((row for row in structure if row["days"] > event_days), None)
    if premium:
        move = {"pct": premium["move_pct"], "from": "event"}
    elif spanning:
        move = {"pct": round(spanning["move_pct"], 1), "from": "expiry", "expiry": spanning["expiry"]}
    else:
        move = {"pct": None, "from": "assumed"}
    shown = alternatives.cases(spot=price, move_pct=move["pct"], outcomes=event["outcomes"])
    if move["pct"] is None:
        move["pct"] = alternatives.ASSUMED_MOVE_PCT

    position = _position(research, watch, symbol, price)
    exposure = planner.exposure(symbol, position) if watch else None
    stop = (exposure or {}).get("stop")
    slippage = float(policy["stress_slippage_pct"])
    shares = max(finite((position or {}).get("shares")) or 0.0, 0.0)
    held = research.options_held(symbol)
    holding = None
    if shares or held:
        # A share under a put that stands in for the stop is not the stop's to sell (invariant 20).
        cover = overlays.stands_in(held, shares=shares, stop=stop, today=today, price=price) if stop else None
        selling = cover["left_out"] if cover else shares
        stopped: set[str] = set()

        def moved(case: dict[str, Any]) -> float:
            sold, gone = alternatives.stock_change(
                case, shares=selling, spot=price, stop=stop, slippage_pct=slippage
            )
            if gone and selling:
                stopped.add(case["key"])
            return sold + (case["price"] - price) * (shares - selling)

        holding = valuation.after_event(
            shares=shares,
            legs=_held_legs(held, listed),
            spot=price,
            cases=shown,
            today=today,
            horizon=event["horizon"],
            premium=premium,
            stock=moved,
        ) | {"shares": shares, "stop": stop, "stop_sells": selling}
        holding["stopped_in"] = sorted(stopped)

    share = float(settings["plan"]["risk_budget_pct"]) if budget_pct is None else budget_pct
    comparison = None
    amount = None
    if equity and equity > 0:
        amount = budget_usd if budget_usd is not None else equity * share / 100
        if budget_usd is not None:
            share = budget_usd / equity * 100
        comparison = alternatives.equal_risk(
            contracts,
            today=today,
            spot=price,
            budget=amount,
            stop=stop,
            shown=shown,
            horizon=event["horizon"],
            premium=premium,
            event_day=event["day"],
            held=shares,
            level=account.get("options_level"),
            buying_power=finite(account.get("options_buying_power")),
            slippage_pct=slippage,
            policy=policy,
        )
    notes = [
        wording.say(
            "估值日是事件后的第一个早晨（{day}）：各条腿按那时还剩的时间估值，到期日不同也放在同一天比。",
            day=event["horizon"].isoformat(),
        ),
        wording.say("“波动率回落”一列：事件的溢价在事后消失；“波动率不变”一列：隐含波动率和今天一样。"),
        wording.say(
            "退出按今天的买卖价差的一半扣减；“价差扩大”一列按今天的 {wider} 倍算。",
            wider=f"{valuation.WIDER:g}",
        ),
        wording.say(
            "“先跌再回到现价”：途中跌破止损位就按止损位卖出、再扣滑点，之后的回升与它无关；期权和不设止损的正股不受影响。"
        ),
    ]
    if premium is None:
        notes.append(
            wording.say(
                "期权链里读不出这次事件单独的溢价（需要事件后有两个相隔一周以上、近贵远便宜的到期日）：两列波动率给出的是同一个数。"
            )
        )
    if not usable:
        notes.append(wording.say("没有可用于下单比较的期权链：只估算了正股。"))
    return {
        "available": True,
        "symbol": symbol,
        "spot": price,
        "event": {key: event.get(key) for key in ("what", "from", "source")}
        | {"day": event["day"].isoformat(), "horizon": event["horizon"].isoformat()},
        "move": move,
        "premium": premium,
        "cases": [
            {key: case.get(key) for key in ("key", "label", "price", "low", "from", "probability")}
            for case in shown
        ],
        "holding": holding,
        "budget": {"pct": share, "amount": round(amount, 2) if amount is not None else None},
        "comparison": comparison,
        "no_comparison": None if comparison else wording.say("读不到账户净值，无法按风险预算比较。"),
        "assumptions": notes,
        "chain_at": chain.get("at") if usable else None,
        "chain_feed": chain.get("feed") if usable else None,
    }
