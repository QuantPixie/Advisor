"""Ways of taking the same idea through an event, each sized to lose the same money at the worst.

A plan sizes shares by rule. Before an event the reader may ask another question: with this much
to lose, what does each way of being there come to the morning after - shares with a stop, fewer
shares, shares under a put, a call, a call spread, or nothing at all? This lays them side by side:
every way sized by the one loss it cannot exceed (shares: the fall to the level the comparison is
held at; an option bought: what is paid for it), in whole shares and whole contracts, priced at the
side of the quote that errs against the reader, and then valued in the same cases by
``valuation.after_event``.

It is a comparison and nothing else: no way here is an order, a size the plan takes over, or
advice. What differs from an order the dashboard would draft is said with it (``differences``).
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from .. import wording
from ..tuning import DEFAULTS
from ..util import cents, finite

# The card's own picking and pricing of contracts (the first expiry past the event, the strike
# nearest a level, a buy at the ask and a sale at the bid), so that what is compared here is what
# the card would offer.
from .overlays import LOT, _at_expiry, _cash, _expiry, _leg, _pick, _play, protection
from .valuation import after_event

DIP_PCT = 10.0  # the fall of the case that comes back: far enough to take out most stops
ASSUMED_MOVE_PCT = 10.0  # the move of the up and down cases where the option market prices none


def protective_quote(
    contracts: list[dict[str, Any]],
    *,
    spot: float,
    stop: float | None,
    today: date,
    after: date | None = None,
    policy: dict = DEFAULTS,
) -> dict[str, Any] | None:
    """The put the card would offer under a hundred shares right now, as it is listed: the
    contract, its bid and ask and when they were read. No price of a model's is in it: what could
    have been bought is what was quoted. None where the chain lists no put to offer.

    ``stands_in`` says whether it is struck at or above ``stop``, which is what lets a put answer
    for a stop (``overlays.stands_in``); ``worst_per_share`` is the most a share under it loses
    from ``spot``, what is paid included.
    """
    plays = protection(
        contracts,
        today=today,
        spot=spot,
        shares=LOT,
        stop=stop,
        target=None,
        event_day=after,
        level=None,
        buying_power=None,
        policy=policy,
    )
    if not plays:
        return None
    leg = plays[0]["legs"][0]
    listed = next((row for row in contracts if row["symbol"] == leg["contract"]), {})
    terms = listed.get("plan_quote") or {}
    return {
        "contract": leg["contract"],
        "expiry": leg["expiry"],
        "strike": leg["strike"],
        "days": plays[0]["days"],
        "bid": leg["bid"],
        "ask": leg["ask"],
        "quote_at": terms.get("quote_at"),
        "feed": terms.get("quote_feed"),
        "iv": finite(listed.get("iv")),
        "spot": spot,
        "stop": stop,
        "cost_per_share": leg["ask"],
        "worst_per_share": cents(spot - leg["strike"] + leg["ask"]),
        "stands_in": bool(stop) and leg["strike"] >= stop,
    }


def cases(
    *, spot: float, move_pct: float | None, outcomes: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Where the stock may be the morning after: up, where it is, down, down and back, and the
    outcomes the analyst wrote for the event where each has a range.

    Up and down are one move of the size the option market prices for the event (``move_pct``,
    ``from``: ``market``), or ``ASSUMED_MOVE_PCT`` where it prices none (``assumed``). "Down and
    back" trades ``DIP_PCT`` under today's price and ends where it began (``low``): nothing is lost
    by whoever sat through it, and a stop on the way is taken out. An outcome of the analyst's is at
    the middle of its range, with the likelihood they gave it: shown, and weighed by nobody.
    """
    move, source = (move_pct, "market") if move_pct else (ASSUMED_MOVE_PCT, "assumed")
    shown = f"{move:g}"
    rows = [
        {
            "key": "up",
            "label": wording.say("上涨 {move}%", move=shown),
            "price": cents(spot * (1 + move / 100)),
            "from": source,
        },
        {"key": "flat", "label": wording.say("原地震荡"), "price": cents(spot), "from": source},
        {
            "key": "down",
            "label": wording.say("下跌 {move}%", move=shown),
            "price": cents(spot * (1 - move / 100)),
            "from": source,
        },
        {
            "key": "dip",
            "label": wording.say("先跌 {dip}% 再回到现价", dip=f"{DIP_PCT:g}"),
            "price": cents(spot),
            "low": cents(spot * (1 - DIP_PCT / 100)),
            "from": "assumed",
        },
    ]
    told = outcomes or []
    if told and all(finite(row.get("price_low")) and finite(row.get("price_high")) for row in told):
        rows += [
            {
                "key": f"outcome:{row.get('key') or number}",
                "label": row["label"],
                "price": cents((row["price_low"] + row["price_high"]) / 2),
                "probability": row.get("probability"),
                "from": "analyst",
            }
            for number, row in enumerate(told)
        ]
    return rows


def stock_change(
    case: dict[str, Any], *, shares: float, spot: float, stop: float | None, slippage_pct: float
) -> tuple[float, bool]:
    """What ``shares`` come to in one case, and whether the stop sold them on the way.

    An event moves the price overnight, so a stop the case ends under is filled where the stock
    opens, not at the stop: that is the gap no stop order holds through. A case that only trades
    through the stop (``low``) fills at the stop. Either way the sale loses ``slippage_pct`` more,
    and what is sold stays sold: a stop taken out by a dip has no part in the way back.
    """
    if stop and case["price"] <= stop:
        return (case["price"] * (1 - slippage_pct / 100) - spot) * shares, True
    if stop and case.get("low") is not None and case["low"] <= stop:
        return (stop * (1 - slippage_pct / 100) - spot) * shares, True
    return (case["price"] - spot) * shares, False


def _valued(
    way: dict[str, Any],
    *,
    spot: float,
    stop: float | None,
    shown: list[dict[str, Any]],
    today: date,
    horizon: date,
    premium: dict[str, Any] | None,
    slippage_pct: float,
) -> dict[str, Any]:
    """A way with what it comes to in every case: the morning after (``after``, by the model) and,
    for a way with options that all expire together, on that day with no model at all (``expiry``)."""
    shares, legs = way.get("shares") or 0, way.get("legs") or []
    stopped: list[str] = []

    def moved(case: dict[str, Any]) -> float:
        change, sold = stock_change(
            case, shares=shares, spot=spot, stop=stop if way["stops"] else None, slippage_pct=slippage_pct
        )
        if sold and shares:
            stopped.append(case["key"])
        return change

    valued = after_event(
        shares=shares,
        legs=[
            {
                "contract": leg["contract"],
                "kind": leg["kind"],
                "strike": leg["strike"],
                "expiry": leg["expiry"],
                "contracts": leg["quantity"] if leg["action"] == "buy" else -leg["quantity"],
                "bid": leg["bid"],
                "ask": leg["ask"],
                "iv": leg.get("iv"),
                "entry": leg["price"],
            }
            for leg in legs
        ],
        spot=spot,
        cases=shown,
        today=today,
        horizon=horizon,
        premium=premium,
        stock=moved,
    )
    at_expiry = None
    if legs:
        at_expiry = [
            {
                "key": case["key"],
                "price": case["price"],
                "total": round(
                    (case["price"] - spot) * shares + _at_expiry(legs, case["price"]) + _cash(legs), 2
                ),
            }
            for case in shown
        ]
    return way | {
        "after": valued["cases"],
        "legs_valued": valued["legs"],
        "missing": valued["missing"],
        "unquoted": valued["unquoted"],
        "stopped_in": sorted(set(stopped)),
        "expiry": at_expiry,
    }


def equal_risk(
    contracts: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    budget: float,
    stop: float | None,
    shown: list[dict[str, Any]],
    horizon: date,
    premium: dict[str, Any] | None,
    event_day: date | None = None,
    held: float = 0.0,
    level: int | None = None,
    buying_power: float | None = None,
    slippage_pct: float = 0.0,
    policy: dict = DEFAULTS,
) -> dict[str, Any]:
    """Six ways of being in a stock through an event, sized against one loss budget.

    The level every way is held to (``level``) is the lower of the plan's stop and the down case:
    shares are sized so that a fall to it costs the budget, since through an event a stop fills
    where the stock opens. A put bought under shares and a call bought are sized by the most they
    can lose whatever happens - for shares under a put, the fall to its strike and what it cost;
    for a call or a call spread, what is paid. Whole shares and whole contracts, never rounded up:
    what the budget is short of is said (``unused``), and a way the budget does not reach one
    contract of says what one would take (``one_takes``).

    ``shown`` are the cases (``cases``); ``held`` the shares held now, which is what "fewer
    shares" is measured against. Each way says how it differs from an order of the dashboard's.
    """
    down = min((case["price"] for case in shown if case["key"] != "dip"), default=spot)
    floor = min(stop, down) if stop and stop < spot else down
    exit_price = floor * (1 - slippage_pct / 100) if stop and floor <= stop else floor
    per_share = spot - exit_price
    terms = {
        "spot": spot,
        "stop": stop,
        "today": today,
        "horizon": horizon,
        "premium": premium,
        "shown": shown,
        "slippage_pct": slippage_pct,
    }
    ways: list[dict[str, Any]] = []

    def add(way: dict[str, Any]) -> None:
        most = way.get("max_loss")
        way.setdefault("stops", False)
        way["unused"] = None if most is None else round(max(budget - most, 0.0), 2)
        ways.append(_valued(way, **terms))

    add(
        {
            "key": "cash",
            "name": wording.say("不参与（现金）"),
            "sized_by": wording.say("什么都不买：不亏，也不赚。"),
            "shares": 0,
            "outlay": 0.0,
            "max_loss": 0.0,
            "order": "none",
        }
    )
    count = math.floor(budget / per_share) if per_share > 0 else 0
    sized = wording.say(
        "按估算退出价 {level} 定量，{budget} ÷（{spot} − {level}）。",
        level=f"{exit_price:g}",
        budget=f"{budget:,.0f}",
        spot=f"{spot:g}",
    )
    add(
        {
            "key": "stock",
            "name": wording.say("正股加止损") if stop else wording.say("正股"),
            "sized_by": sized,
            "shares": count,
            "outlay": round(count * spot, 2),
            # Under the level it goes on losing: a figure at the level, and said to be no more than that.
            "max_loss": round(count * per_share, 2),
            "bounded": False,
            "stops": bool(stop),
            "order": "plan",
        }
    )
    if held > count:
        add(
            {
                "key": "reduce",
                "name": wording.say("减仓"),
                "sized_by": wording.say(
                    "按估算退出价 {level}，现有 {held} 股减到 {kept} 股。",
                    held=f"{held:g}",
                    kept=count,
                    level=f"{exit_price:g}",
                ),
                "shares": count,
                "sells_now": round(held - count, 4),
                "outlay": round(count * spot, 2),
                "max_loss": round(count * per_share, 2),
                "bounded": False,
                "stops": bool(stop),
                "order": "plan",
            }
        )

    expiry = _expiry(contracts, today, after=event_day, policy=policy)
    put = _pick(contracts, "put", expiry, spot * policy["overlay_protect_ratio"], "below") if expiry else None
    call = _pick(contracts, "call", expiry, spot, "nearest") if expiry else None
    # The call sold caps the spread about where the up case ends: past that it pays for nothing the
    # comparison shows. The listed strike nearest it, and above the one bought.
    up = next((case["price"] for case in shown if case["key"] == "up"), spot * policy["overlay_collar_ratio"])
    sold = _pick(contracts, "call", expiry, up, "nearest") if call else None
    if sold and sold["strike"] <= call["strike"]:
        sold = _pick(contracts, "call", expiry, call["strike"] * policy["overlay_collar_ratio"], "above")

    def iv(leg: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
        return leg | {"iv": finite(contract.get("iv"))}

    def allowed(kind: str, legs: list[dict[str, Any]]) -> dict[str, Any]:
        play = _play(kind, "compare", legs, today, level=level, buying_power=buying_power, policy=policy)
        return {key: play[key] for key in ("eligible", "why_not", "cautions", "ticket")}

    if put:
        each = (spot - put["strike"] + float(put["ask"])) * LOT  # the fall to the strike, and the put
        lots = math.floor(budget / each) if each > 0 else 0
        legs = [iv(_leg("buy", put, max(lots, 1)), put)]
        way = {
            "key": "protective_put",
            "name": wording.say("正股加保护性看跌"),
            "sized_by": wording.say(
                "每 100 股最多亏（{spot} − {strike} + {paid}）× 100 = {each}，跌得再深也不再多。",
                spot=f"{spot:g}",
                strike=f"{put['strike']:g}",
                paid=f"{float(put['ask']):.2f}",
                each=f"{each:,.0f}",
            ),
            "one_takes": round(each, 2),
            "order": "desk",
        }
        if lots:
            way |= {
                "shares": lots * LOT,
                "contracts": lots,
                "legs": legs,
                "outlay": round(lots * LOT * spot - _cash(legs), 2),
                "max_loss": round(lots * each, 2),
                "bounded": True,
            } | allowed("protective_put", legs)
        else:
            way |= {"shares": 0, "contracts": 0, "outlay": 0.0, "max_loss": 0.0, "short": True}
        add(way)
    if call:
        each = float(call["ask"]) * LOT
        lots = math.floor(budget / each) if each > 0 else 0
        legs = [iv(_leg("buy", call, max(lots, 1)), call)]
        way = {
            "key": "long_call",
            "name": wording.say("买入看涨"),
            "sized_by": wording.say(
                "每张最多亏掉付出的权利金 {each}：到期时股价不到 {breakeven} 就是亏的。",
                each=f"{each:,.0f}",
                breakeven=f"{cents(call['strike'] + float(call['ask'])):g}",
            ),
            "one_takes": round(each, 2),
            "order": "desk",
        }
        if lots:
            way |= {
                "contracts": lots,
                "legs": legs,
                "outlay": round(-_cash(legs), 2),
                "max_loss": round(lots * each, 2),
                "bounded": True,
            } | allowed("long_call", legs)
        else:
            way |= {"contracts": 0, "outlay": 0.0, "max_loss": 0.0, "short": True}
        add(way)
    if call and sold and sold["strike"] > call["strike"] and float(call["ask"]) > float(sold["bid"]):
        each = (float(call["ask"]) - float(sold["bid"])) * LOT
        lots = math.floor(budget / each)
        legs = [iv(_leg("buy", call, max(lots, 1)), call), iv(_leg("sell", sold, max(lots, 1)), sold)]
        way = {
            "key": "call_spread",
            "name": wording.say("牛市看涨价差"),
            "sized_by": wording.say(
                "每组最多亏掉净付出的 {each}，最多赚到 {most}（股价到 {cap} 及以上）。",
                each=f"{each:,.0f}",
                most=f"{(sold['strike'] - call['strike']) * LOT - each:,.0f}",
                cap=f"{sold['strike']:g}",
            ),
            "one_takes": round(each, 2),
            # The desk takes no such order (invariant 20): it is here to be compared, not sent.
            "order": "research",
        }
        if lots:
            way |= {
                "contracts": lots,
                "legs": legs,
                "outlay": round(-_cash(legs), 2),
                "max_loss": round(lots * each, 2),
                "bounded": True,
            }
        else:
            way |= {"contracts": 0, "outlay": 0.0, "max_loss": 0.0, "short": True}
        add(way)
    return {
        "budget": round(budget, 2),
        "level": floor,
        "expiry": expiry,
        "ways": ways,
        "unlisted": []
        if expiry
        else [wording.say("期权链里没有事件之后到期、报价齐全的合约：只比较正股和现金。")],
        "differences": differences(),
    }


def differences() -> list[str]:
    """How a row of the comparison differs from an order the dashboard would draft, said with it."""
    return [
        wording.say(
            "这里每种做法都按同一笔可亏金额定量。计划默认按仓位上限和把握程度的最终分计算买入数量，两者通常不同。把握程度是主观评分，不代表胜率。"
        ),
        wording.say(
            "期权按整张（100 股）算，买入按卖一价、卖出按买一价；"
            "实际下单是限价单，可能不成交，也可能成交在别的价位。"
        ),
        wording.say(
            "事件之后的数字是模型估算（Black-Scholes，不计利率和股息，只在到期行权）：提前行权、报价跳动和流动性都不在里面。"
            "到期当天的数字不用模型。"
        ),
        wording.say("止损挡不住跳空：收在止损位以下的情景，正股按开盘价成交计算，再扣滑点。"),
        wording.say("牛市看涨价差只用来比较：看板不发这种单。"),
    ]
