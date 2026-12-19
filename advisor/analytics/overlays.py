"""Listed options as another way to carry out a step of a plan, or to protect what is held.

Four plain uses, each the option market's counterpart of something a plan already does in stock:
a put under a holding where the plan has a stop (a floor that holds through a gap, which a stop
order does not), a call sold at a target where the plan has a limit sell, a put sold at a
tranche's price where the plan has a limit buy, and a call bought in place of the shares where a
tranche's price has come. Nothing here places an order. Nothing is offered that the chain cannot
price or that the holding is too small for, and what the account may not do is said so. Every
figure comes from quotes: a buy is priced at the ask and a sale at the bid, so what is shown errs
against the reader, never in their favour.

Protection bought to get past an event is weighed by that event's own outcomes: the analyst said how
likely each is and where the price would be after it, and an option that expires soon after the
event is worth what the price is then. That is the one place likelihoods are used. Beside it stands
what the option market's own prices put on the same thing, because the first is one analyst's view.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

from .. import wording
from ..tuning import DEFAULTS
from ..util import cents, finite, market_day

LOT = 100  # shares one standard contract stands for
POSITION = "position"  # the step a use is for when it is for the holding as a whole
PROTECT_BELOW = 0.95  # a protective put sits about this far under the price: it insures a fall, not a wobble
SPREAD_FLOOR = 0.85  # where a put spread stops protecting, when the plan has no stop to end it at
COLLAR_ABOVE = 1.10  # where a collar gives the upside away, when the plan has no target to give it at
INCOME_DAYS = (25, 50)  # a call or a put sold to wait at a price: long enough to pay, short enough to revisit
PAST_EVENT_DAYS = 2  # protection must outlive the event it is bought for, by a little
# An option that expires this soon after an event is worth what that event's outcome made of the
# price; one that expires later has had time to hear of other things, and is not weighed by it.
EVENT_REACH_DAYS = 10
RANGE_STEPS = 20  # how finely a price range the analyst gave is walked when a figure is averaged over it
PROTECTION_SPANS = (5, 14, 30)  # days out, roughly, at which a model is shown what a put costs
# A leg sold to pay for a put must pay at least this share of what the put costs. Under that, the
# spread or the collar gives up protection or upside for next to nothing, and is not offered.
WORTH_SELLING = 0.25
WIDE_SPREAD_PCT = 12.0  # bid to ask as a share of their middle: dearer than it looks to get in and out
THIN_INTEREST = 100  # open contracts under which a strike is hard to trade at the quote
# The broker's option level each use asks for: 1 selling against shares or cash, 2 buying, 3 spreads.
NEEDS = {
    "protective_put": 2,
    "put_spread": 3,
    "collar": 2,
    "covered_call": 1,
    "cash_secured_put": 1,
    "long_call": 2,
}
# The name of each use: fixed labels, said in the reader's language where they are shown.
NAMES = {
    "protective_put": "保护性看跌",
    "put_spread": "看跌价差",
    "collar": "领口",
    "covered_call": "备兑看涨",
    "cash_secured_put": "现金担保看跌",
    "long_call": "买入看涨",
}


def _tied(kind: str) -> str:
    """What a resting order lets the reader do at any moment, and an option sold in its place does not."""
    if kind == "covered_call":
        return wording.say(
            "到期前这些股票被合约占着：想提前卖出（比如跌到止损位），要先把这张看涨期权买回来。"
        )
    if kind == "cash_secured_put":
        return wording.say(
            "挂单随时可以撤；卖出的看跌要买回来才算撤，计划撤掉这一批时多半要亏着买回。"
            "到期时跌穿行权价，跌得再深也得按行权价买入。"
        )
    return wording.say(
        "正股可以一直拿着，看涨期权到期就没了：到期时股价不到行权价加权利金，这一笔就是亏的；"
        "想接着持有，要在到期前把它卖掉换成正股。"
    )


def _leaning(
    sold: list[tuple[float, float]], over: list[tuple[float, float]]
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Of the puts sold, how many of each lean on a put held at the same strike or a higher one
    (``over``), each put held bearing one, and how many are left over. All by ``(strike, contracts)``.
    Taken from the highest strike sold down: where a put held has two sold under it, its protection
    ends at the higher of the two."""
    leaning, spare, borne = [], [], 0.0
    for strike, count in sorted(sold, reverse=True):
        above = sum(contracts for higher, contracts in over if higher >= strike)
        taken = min(count, max(above - borne, 0.0))
        borne += taken
        leaning.append((strike, taken))
        spare.append((strike, count - taken))
    return leaning, spare


def held_protection(options: list[dict[str, Any]], at: float) -> float:
    """What the puts already held pay, in dollars, if the stock is at ``at`` when they expire - less
    what the puts sold under them take back, the other leg of a spread (``_spreads``)."""
    puts = [row for row in options if row["kind"] == "put"]
    held = [(row["strike"], row["contracts"]) for row in puts if row["contracts"] > 0]
    sold = [(row["strike"], -row["contracts"]) for row in puts if row["contracts"] < 0]
    leaning, _ = _leaning(sold, held)
    paid = sum(count * max(strike - at, 0.0) for strike, count in held)
    return LOT * (paid - sum(count * max(strike - at, 0.0) for strike, count in leaning))


def _spreads(
    options: list[dict[str, Any]], *, stop: float, today: date, closed: bool
) -> tuple[list[dict[str, Any]], list[tuple[float, float]]]:
    """The puts held that are struck at or above ``stop`` and not yet expired, and the puts sold
    that lean on them: ``(strike, contracts)`` of each such sale.

    A put sold at a strike no higher than a put held's takes back, at and under its own strike,
    what the put held pays, dollar for dollar, for as long as both are there: a share above it is
    protected down to there and no further, and at the same strike not at all. That is a spread,
    whether the two expire together - as ``ticket.option_order`` takes one - or not. The puts held
    below the stop, which stand in for nothing, bear the sales under them first; what is left leans
    on the others. A put sold at a higher strike than every put held is no leg of a spread: what it
    loses is its own, as the reader was told when they sold it.

    ``closed``: the bell has rung. Puts on their last day are then the broker's work of that
    evening (``at_the_bell``): one held is counted whole, whatever was sold under it, and one sold
    takes nothing back.
    """

    def settling(row: dict[str, Any]) -> bool:
        return bool(row.get("settling"))  # past the bell of its last day and not accounted for

    def tonight(row: dict[str, Any]) -> bool:
        return settling(row) or (closed and row["expiry"] == today.isoformat())

    live = [
        row
        for row in options
        if row["kind"] == "put" and (settling(row) or date.fromisoformat(row["expiry"]) >= today)
    ]
    # One being settled answers for its shares whatever its strike: exercised, it takes them.
    puts = [row for row in live if row["contracts"] > 0 and (row["strike"] >= stop or settling(row))]
    sold = [(row["strike"], -row["contracts"]) for row in live if row["contracts"] < 0 and not tonight(row)]
    _, spare = _leaning(
        sold,
        [
            (row["strike"], row["contracts"])
            for row in live
            if 0 < row["contracts"] and row["strike"] < stop and not settling(row)
        ],
    )
    leaning, _ = _leaning(spare, [(row["strike"], row["contracts"]) for row in puts if not tonight(row)])
    return puts, [(strike, count) for strike, count in leaning if count]


def _judged_at(price: float | None, stop: float) -> float:
    """The price a stop's protection is asked about: the price itself once it is under the stop,
    and the stop's own while it is not - the moment the stop would have to act. With no price to
    go by, the stop's own too: nothing is taken to be used up that was not seen to be."""
    return min(price, stop) if price else stop


def _reach(
    puts: list[dict[str, Any]], spreads: list[tuple[float, float]], held: int, level: float
) -> tuple[float, int]:
    """The puts held in a stop's place that answer with the price at ``level`` - those no put sold
    at or above it has used up - and the shares they answer for: a hundred to a contract, and never
    more than are held."""
    contracts = sum(row["contracts"] for row in puts) - sum(
        count for strike, count in spreads if strike >= level
    )
    return contracts, min(math.floor(contracts * LOT), held)


def stands_in(
    options: list[dict[str, Any]],
    *,
    shares: float,
    stop: float | None,
    today: date,
    price: float | None = None,
    closed: bool = False,
) -> dict[str, Any] | None:
    """The puts held that stand in for a plan's stop, and how far they reach: struck at or above it
    and not yet expired, each for a hundred shares.

    Under such a put a share loses no more than it would have at the stop, through a gap as well,
    which no stop order can promise: it needs no stop of its own while the put lasts. Says how many
    contracts there are, the lowest strike among them, the shares they answer for (``shares``: by
    the lot, and never more than are held), the day the first of them expires, and the whole shares
    held that none of them answers for (``left_out``). The stop is in effect for those and for no
    others: with none left out it sleeps, and where some are, its sale is of those alone - a share
    sold from under a put leaves the reader with a put and nothing it protects. None where no put
    stands in at all.

    A put with a put sold under it - a spread (``_spreads``) - protects down to the strike sold and
    no further, so it stands in only while the price is above that. ``price`` is the price the stop
    is judged by (``_judged_at``): at or under the strike sold, that put answers for nothing, and
    its shares are the stop's again. Where the puts would answer for fewer shares further down,
    ``down_to`` is the price at which that begins - the highest such strike sold under the price
    judged by - and ``below`` the shares they still answer for at and under it; neither is given
    where there is no such price. ``closed``: the bell has rung (``_spreads``).
    """
    held = math.floor(shares)
    if not stop or held < 1:
        return None
    puts, spreads = _spreads(options, stop=stop, today=today, closed=closed)
    at = _judged_at(price, stop)
    contracts, answered = _reach(puts, spreads, held, at)
    if contracts <= 0:
        return None
    cover = {
        "contracts": contracts,
        "strike": min(row["strike"] for row in puts),
        "shares": answered,
        "until": min(row["expiry"] for row in puts),
        "left_out": held - answered,
    }
    if doubted := [row for row in puts if row.get("settling")]:
        # Past the bell of their last day, with no proof yet of what became of them (``at_the_bell``).
        cover["settling"] = settling(doubted, answered)
    for level in sorted({strike for strike, _ in spreads if strike < at}, reverse=True):
        if (below := _reach(puts, spreads, held, level)[1]) < answered:
            return cover | {"down_to": level, "below": below}
    return cover


def used_up(
    options: list[dict[str, Any]],
    *,
    shares: float,
    stop: float | None,
    today: date,
    price: float | None = None,
    closed: bool = False,
) -> dict[str, Any] | None:
    """The puts held in the stop's place that answer for nothing with the price where it is,
    because of the put sold under each (``stands_in``), where that leaves shares to the stop that
    they would have answered for: how many contracts, and the highest strike sold under them
    (``down_to``) - what the reader was protected down to. None where there are none: this is for
    telling them why a stop acts over shares they hold a spread on."""
    held = math.floor(shares)
    if not stop or held < 1:
        return None
    puts, spreads = _spreads(options, stop=stop, today=today, closed=closed)
    at = _judged_at(price, stop)
    spent = [(strike, count) for strike, count in spreads if strike >= at]
    if not spent or _reach(puts, spreads, held, at)[1] >= _reach(puts, [], held, at)[1]:
        return None
    return {"contracts": sum(count for _, count in spent), "down_to": max(strike for strike, _ in spent)}


def at_the_bell(
    listed: list[dict[str, Any]],
    kept: list[dict[str, Any]] | None,
    *,
    today: date,
    closed: bool,
    day: str | None = None,
    events: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """The options to go by when asking what stands in for a stop (``stands_in``): those the account
    lists - and, once the bell of their last day (``day``; today where not given) has rung, the
    puts it held then (``kept``) for as long as nothing proves what became of them.

    What becomes of puts on their last day is the broker's work of that evening and the days after
    - exercised against the shares, or left to expire - and while it is under way the account may
    show the shares without the puts, or the puts a day past their date. A share sold then from
    under a put that is being exercised leaves the account short. So each such put goes on
    answering for its hundred shares (a row marked ``settling``, whatever its strike or the date)
    until one of these says it need not:

    - the broker's own record that it expired (``events``, as a broker's ``option_events`` gives
      them: ``kind`` expired) - it took no shares, and those it stood over are the stop's again;
    - its shares known to have left the account (``kind`` delivered, which ``delivered`` works
      out and whoever keeps the record adds): the broker's record that it was exercised, and the
      account that many shares down with no sale to explain it. Counting it on would take the
      same shares off twice. Either alone proves nothing: a record of exercise says the shares
      are owed, not that they have left, and fewer shares may be another sale.

    What nothing accounts for stays in doubt, and is not let go by the mere passing of time: the
    reader may say they have looked (``released``, by whoever keeps the record). ``kept`` None or
    empty: nothing is known of puts the account had, and what it lists is all there is.
    """
    day = day or today.isoformat()
    if not kept or day > today.isoformat() or (day == today.isoformat() and not closed):
        return listed
    mine = [row for row in kept if row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] == day]
    had: dict[float, float] = {}
    for row in mine:
        had[row["strike"]] = had.get(row["strike"], 0.0) + row["contracts"]
    still: dict[float, float] = {}
    for row in listed:
        if row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] == day:
            still[row["strike"]] = still.get(row["strike"], 0.0) + row["contracts"]
    over: dict[float, float] = {}  # expired, or exercised and the shares seen gone
    for event in events:
        if event.get("option") == "put" and event.get("expiry") == day:
            if event.get("kind") in ("expired", "delivered"):
                over[event["strike"]] = over.get(event["strike"], 0.0) + event["contracts"]
    # Gone from the listing and not accounted for: exercised, or nobody knows.
    gone = {
        strike: max(count - still.get(strike, 0.0) - over.get(strike, 0.0), 0.0)
        for strike, count in had.items()
    }
    doubted = {strike: max(still.get(strike, 0.0), 0.0) + gone.get(strike, 0.0) for strike in {*had, *still}}
    others = [
        row for row in listed if not (row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] == day)
    ]
    return others + [
        {"kind": "put", "strike": strike, "expiry": day, "contracts": count, "settling": True}
        for strike, count in sorted(doubted.items())
        if count > 0
    ]


def delivered(
    record: dict[str, Any], events: list[dict[str, Any]], *, shares: float, sold: float | None
) -> list[dict[str, Any]]:
    """The puts written down (``record``) whose shares have left the account, as events of
    ``kind`` delivered for ``at_the_bell``: those the broker's record (``events``) says were
    exercised, as far as the account is down by their shares.

    Down from the count kept beside the puts (the record's ``shares``) to ``shares`` now, less
    what the account's own executions since then say was sold on balance (``sold``; bought, if
    negative): a hundred to a contract, whole contracts only. Nothing where the count was not
    kept or the executions could not be read (``sold`` None): then nobody can say the shares
    that are gone were not sold, and what was exercised stays in doubt.
    """
    if record.get("shares") is None or sold is None:
        return []
    left = math.floor(max(record["shares"] - sold - shares, 0.0) / LOT)
    exercised: dict[float, float] = {}
    for event in events:
        if (event.get("kind"), event.get("option"), event.get("expiry")) == (
            "exercised",
            "put",
            record["day"],
        ):
            exercised[event["strike"]] = exercised.get(event["strike"], 0.0) + event["contracts"]
    found = []
    for row in sorted(record["puts"], key=lambda row: -row["strike"]):
        count = min(row["contracts"], exercised.get(row["strike"], 0.0), left)
        if count > 0:
            left -= count
            terms = {"option": "put", "strike": row["strike"], "expiry": record["day"]}
            found.append({"kind": "delivered", "contracts": count} | terms)
    return found


def settling(options: list[dict[str, Any]], shares: float | None) -> dict[str, Any] | None:
    """The puts ``at_the_bell`` left in doubt among ``options``, whatever stop there is or is not:
    how many contracts, the shares held they may yet take (a hundred to a contract, never more
    than are held), and their last day. None where nothing is in doubt. For whoever must not sell
    those shares, or must tell the reader of them."""
    doubted = [row for row in options if row.get("settling") and row["contracts"] > 0]
    if not doubted:
        return None
    contracts = sum(row["contracts"] for row in doubted)
    held = math.floor(max(shares or 0.0, 0.0))
    return {
        "contracts": contracts,
        "shares": min(math.floor(contracts * LOT), held),
        "day": min(row["expiry"] for row in doubted),
    }


def counted(
    listed: list[dict[str, Any]],
    record: dict[str, Any] | None,
    *,
    account: str | None,
    today: date,
    closed: bool,
) -> list[dict[str, Any]]:
    """``at_the_bell`` for everything written down of a stock's puts (``Store.put_settlement``):
    those that expire first and, while they are in doubt, every later lot whose bell has rung as
    well (``later``) - one lot in doubt does not let the next go unwatched. Nothing is added
    where there is no record, where it was written of another account
    than ``account``, or where the reader has said they looked into it (``released``).
    """
    if not record or record.get("released") or not same_account(record, account):
        return listed
    events = record.get("events") or ()
    options = at_the_bell(
        listed, record["puts"], today=today, closed=closed, day=record["day"], events=events
    )
    for lot in record.get("later") or ():
        options = at_the_bell(options, lot["puts"], today=today, closed=closed, day=lot["day"], events=events)
    return options


def same_account(record: dict[str, Any], account: str | None) -> bool:
    """Whether a record of puts written down is of ``account``. One that names no account (written
    before that was kept) is taken to be: it is in doubt until someone has looked."""
    return not record.get("account") or not account or record["account"] == account


def settlement_token(record: dict[str, Any] | None, *, account: str | None, shares: float) -> str | None:
    """What names puts in doubt as the reader was shown them, for them to say "these" by: the
    account connected, the shares it holds, and all that is written down - every lot, the shares
    beside it, what the broker's record said. Any of it another, and it is another token: saying
    one has looked, of a page gone stale, lets nothing through that was not seen."""
    if not record or not account:
        return None
    told = json.dumps([account, shares, record], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(told.encode()).hexdigest()[:32]


def nearest_puts(options: list[dict[str, Any]], today: date) -> tuple[str | None, list[dict[str, Any]]]:
    """The puts held that expire first, today or later, counted by strike, and that day: what is
    written down ahead of their last day for ``at_the_bell`` to keep. (None, []) where none is held."""
    days = [
        row["expiry"]
        for row in options
        if row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] >= today.isoformat()
    ]
    if not days:
        return None, []
    return min(days), last_day_puts(options, date.fromisoformat(min(days)))


def last_day_puts(options: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """The puts among ``options`` that are held and expire today, counted by strike: what
    ``at_the_bell`` is given to keep."""
    last_day, held = today.isoformat(), {}
    for row in options:
        if row["kind"] == "put" and row["contracts"] > 0 and row["expiry"] == last_day:
            held[row["strike"]] = held.get(row["strike"], 0.0) + row["contracts"]
    return [
        {"kind": "put", "strike": strike, "expiry": last_day, "contracts": contracts}
        for strike, contracts in sorted(held.items())
    ]


def delivery(shares: float, free: float | None, held: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What settling the options held in shares would take, beside the shares there are to do it.

    Every put held exercised delivers its contract's shares; every call sold, assigned, does the same.
    ``free`` is how many of the shares held no order lays claim to. A contract whose deliverable is
    not known is counted at a lot, and ``terms_known`` says whether any was. None while the account
    holds neither.
    """
    owed = {"put": 0.0, "call": 0.0}
    known = True
    for row in held:
        if (row["kind"], row["contracts"] > 0) in (("put", True), ("call", False)):
            each = row.get("deliverable_shares")
            known = known and bool(each)
            owed[row["kind"]] += abs(row["contracts"]) * (each or LOT)
    if not any(owed.values()):
        return None
    return {
        "puts_held_deliver": owed["put"],
        "calls_sold_deliver": owed["call"],
        "shares_held": shares,
        "shares_free": free,
        "short_by": max(owed["put"] + owed["call"] - shares, 0.0),
        "terms_known": known,
    }


def _option_change(
    held: list[dict[str, Any]], *, expiry: str | None, today: date | None = None
) -> tuple[Callable[[float], float] | None, str | None, str | None]:
    """Change from the current signed market value to settlement on ONE specified expiration.
    A single terminal stock price cannot value legs expiring on different dates."""
    legs = []
    for row in held:
        try:
            day = date.fromisoformat(row.get("expiry") or "")
        except (TypeError, ValueError):
            return None, None, "expiry"
        if (today is not None and day < today) or (expiry is not None and expiry != day.isoformat()):
            return None, None, "expiry"
        expiry = day.isoformat()
        count, strike = finite(row.get("contracts")), finite(row.get("strike"))
        if (
            row.get("standard") is False
            or row.get("deliverable_shares") not in (None, LOT)
            or row.get("kind") not in ("call", "put")
            or not count
            or not strike
        ):
            return None, None, "terms"
        value = finite(row.get("market_value"))
        if value is None:
            mark = finite(row.get("price"))
            if mark is None or mark < 0:
                return None, None, "mark"
            value = mark * count * LOT
        legs.append((row["kind"], strike, count, math.copysign(abs(value), count)))

    def change(at: float) -> float:
        return sum(
            max(strike - at if kind == "put" else at - strike, 0.0) * count * LOT - value
            for kind, strike, count, value in legs
        )

    return change, expiry, None


def risk(
    position: dict[str, Any] | None,
    *,
    price: float | None,
    stop: float | None,
    equity: float | None,
    budget_pct: float,
    options: list[dict[str, Any]] | None = None,
    today: date | None = None,
    settling: bool = False,
) -> dict[str, Any] | None:
    """How much of the account one holding is, and what reaching the plan's stop would cost it.

    ``over_budget`` says the loss at the stop is more of the account than the reader set as the most
    one stock may cost them. For a holding with options this is a stress at their common expiry,
    relative to current marks.
    """
    shares = finite((position or {}).get("shares")) or 0.0
    if shares <= 0 or not price:
        return None
    value = shares * price
    change, expiry, issue = _option_change(options or [], expiry=None, today=today or market_day())
    if settling:
        change, expiry, issue = None, None, "settlement"
    loss = round((stop - price) * shares + change(stop), 2) if stop and change is not None else None
    loss_pct = round(loss / equity * 100, 1) if loss is not None and equity else None
    return {
        "shares": shares,
        "value": round(value, 2),
        "weight_pct": round(value / equity * 100, 1) if equity else None,
        "stop": stop,
        "loss_at_stop": loss,
        "valuation_issue": issue,
        "valuation_expiry": expiry,
        "loss_at_stop_pct": loss_pct,
        "budget_pct": budget_pct,
        "over_budget": loss is not None and bool(equity) and -loss / equity * 100 > budget_pct,
    }


def _priced(contract: dict[str, Any]) -> bool:
    """Whether a contract can be bought and sold at a quote: both sides there, the right way round."""
    bid, ask = finite(contract.get("bid")), finite(contract.get("ask"))
    standard = (contract.get("plan_quote") or {}).get("standard")
    return bool(bid and ask and 0 < bid <= ask) and standard is not False


def _pick(
    chain: list[dict[str, Any]], kind: str, expiry: str, wanted: float, side: str = "nearest"
) -> dict[str, Any] | None:
    """The listed strike of one expiry closest to ``wanted``; ``below`` or ``above``: on that side only."""
    rows = [
        row
        for row in chain
        if row["kind"] == kind
        and row["expiry"] == expiry
        and _priced(row)
        and (side == "nearest" or (row["strike"] <= wanted if side == "below" else row["strike"] >= wanted))
    ]
    return min(rows, key=lambda row: (abs(row["strike"] - wanted), row["strike"]), default=None)


def _expiry(
    chain: list[dict[str, Any]], today: date, *, after: date | None = None, policy: dict = DEFAULTS
) -> str | None:
    """The expiry to use: the first that outlives ``after`` by a little, else the first a month or so out."""
    days = sorted({row["expiry"] for row in chain})
    earliest = (
        after + timedelta(days=policy["overlay_past_event_days"])
        if after
        else today + timedelta(days=policy["overlay_income_min_days"])
    ).isoformat()
    latest = (today + timedelta(days=policy["overlay_income_max_days"])).isoformat()
    chosen = next((day for day in days if day >= earliest), None)
    return chosen if chosen and (after or chosen <= latest) else None


def _leg(action: str, contract: dict[str, Any], quantity: int) -> dict[str, Any]:
    bid, ask = float(contract["bid"]), float(contract["ask"])
    middle = (bid + ask) / 2
    return {
        "action": action,
        "contract": contract["symbol"],
        "kind": contract["kind"],
        "strike": contract["strike"],
        "expiry": contract["expiry"],
        "quantity": quantity,
        "bid": bid,
        "ask": ask,
        "price": ask if action == "buy" else bid,  # the side that errs against the reader
        "spread_pct": round((ask - bid) / middle * 100, 1),
        "open_interest": contract.get("open_interest"),
        "odds_pct": _odds(contract),
    }


def _odds(contract: dict[str, Any]) -> int | None:
    """What the market's own pricing puts on a contract ending in the money, in whole per cent.

    An option's delta is close to that chance for one that expires soon. It is the market's view,
    with whatever it charges for bearing the risk folded in: a yardstick, not a forecast.
    """
    delta = finite(contract.get("delta"))
    return None if delta is None else round(abs(delta) * 100)


def _cash(legs: list[dict[str, Any]]) -> float:
    """What the legs come to at their quotes, for all contracts: negative is paid, positive received."""
    return round(
        sum(
            (leg["price"] if leg["action"] == "sell" else -leg["price"]) * leg["quantity"] * LOT
            for leg in legs
        ),
        2,
    )


def _at_expiry(legs: list[dict[str, Any]], at: float) -> float:
    """What the legs are worth to their holder, in dollars, with the stock at ``at`` when they expire."""
    total = 0.0
    for leg in legs:
        worth = max(leg["strike"] - at, 0.0) if leg["kind"] == "put" else max(at - leg["strike"], 0.0)
        total += worth * leg["quantity"] * LOT * (1 if leg["action"] == "buy" else -1)
    return total


def _leg_said(leg: dict[str, Any]) -> str:
    """One leg of an order in words: bought or sold, how many of which contract."""
    terms = {
        "quantity": leg["quantity"],
        "expiry": leg["expiry"],
        "strike": f"{leg['strike']:g}",
        "contract": leg["contract"],
    }
    if leg["action"] == "buy" and leg["kind"] == "put":
        return wording.say(
            "买入 {quantity} 张 {expiry} 到期、行权价 {strike} 的看跌期权（{contract}）", **terms
        )
    if leg["action"] == "buy":
        return wording.say(
            "买入 {quantity} 张 {expiry} 到期、行权价 {strike} 的看涨期权（{contract}）", **terms
        )
    if leg["kind"] == "put":
        return wording.say(
            "卖出 {quantity} 张 {expiry} 到期、行权价 {strike} 的看跌期权（{contract}）", **terms
        )
    return wording.say("卖出 {quantity} 张 {expiry} 到期、行权价 {strike} 的看涨期权（{contract}）", **terms)


def _said(legs: list[dict[str, Any]]) -> str:
    """The legs as an order someone could type in at their broker.

    One leg has its own limit. Two are one order that fills as a whole, at what the two come to:
    sent apart, the one could fill and leave the other behind.
    """
    lines = [_leg_said(leg) for leg in legs]
    if len(legs) == 1:
        return wording.say("，").join(
            [lines[0], wording.say("限价 {price}", price=f"{legs[0]['price']:.2f}")]
        )
    net = sum(leg["price"] if leg["action"] == "buy" else -leg["price"] for leg in legs)
    together = (
        wording.say("两腿作为一笔组合单一起成交，每股净付出不超过 {net}", net=f"{net:.2f}")
        if net >= 0
        else wording.say("两腿作为一笔组合单一起成交，每股净收入不少于 {net}", net=f"{-net:.2f}")
    )
    return wording.say("；").join([*lines, together])


def _lots(shares: float, free: int | None = None) -> tuple[int, str]:
    """Contracts for a step of ``shares``, and what to say when a contract is more than the step asks for.

    A contract is a hundred shares. A step for most of a hundred may still be done with one, as long
    as the reader is told it is more than the plan's figure; a step for less than half of one may not.
    """
    lots = int(shares // LOT) or (1 if shares >= LOT / 2 else 0)
    lots = lots if free is None else min(lots, free)
    if not lots or lots * LOT <= shares:
        return lots, ""
    return lots, wording.say(
        "一张合约是 100 股，比这一步计划的 {shares} 股多：用它，就是按 {counted} 股来做。",
        shares=f"{shares:g}",
        counted=lots * LOT,
    )


def _play(
    kind: str,
    step: str,
    legs: list[dict[str, Any]],
    today: date,
    *,
    level: int | None,
    buying_power: float | None,
    collateral: float = 0.0,
    policy: dict = DEFAULTS,
) -> dict[str, Any]:
    """One use of options, priced, with whether the account may do it and what to watch for."""
    cash, expiry = _cash(legs), legs[0]["expiry"]
    needed = max(-cash, 0.0) + collateral
    cautions = []
    if any(leg["spread_pct"] > policy["overlay_wide_spread_pct"] for leg in legs):
        cautions.append(wording.say("买卖价差偏大：实际成交价可能比这里算的差，下单用限价、不要用市价。"))
    if any(
        (leg["open_interest"] or 0) < policy["overlay_thin_interest"]
        for leg in legs
        if leg["open_interest"] is not None
    ):
        cautions.append(wording.say("这个行权价的持仓量很少，可能不容易按报价成交。"))
    why_not = ""
    if level is not None and level < NEEDS[kind]:
        why_not = wording.say(
            "券商给这个账户开的期权权限是 {level} 级，这种做法需要 {needed} 级。",
            level=level,
            needed=NEEDS[kind],
        )
    elif buying_power is not None and needed > buying_power:
        why_not = wording.say(
            "需要约 {needed} 美元的期权购买力，账户现在有 {available} 美元。",
            needed=f"{needed:,.0f}",
            available=f"{max(buying_power, 0):,.0f}",
        )
    elif level is None:
        cautions.append(wording.say("券商没有说明这个账户的期权权限，下单前先确认已经开通。"))
    return {
        "key": f"{step}:{kind}",
        "kind": kind,
        "name": wording.say(NAMES[kind]),
        "step": step,
        "contracts": legs[0]["quantity"],
        "expiry": expiry,
        "days": (date.fromisoformat(expiry) - today).days,
        "legs": legs,
        "cash": cash,
        "needs": {"level": NEEDS[kind], "buying_power": round(needed, 2)},
        "eligible": not why_not,
        "why_not": why_not,
        "cautions": cautions,
        "ticket": _said(legs),
    }


def protection(
    chain: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    shares: float,
    stop: float | None,
    target: float | None,
    event_day: date | None,
    level: int | None,
    buying_power: float | None,
    expiry: str | None = None,
    held_puts: int = 0,
    callable_lots: int | None = None,
    held_cover: int | None = None,
    policy: dict = DEFAULTS,
) -> list[dict[str, Any]]:
    """Ways to put a floor under a holding: a put, a put spread, a collar.

    How long the protection lasts is the analyst's to choose among the expiries it was shown
    (``expiry``); where it chose none, or its choice is no longer listed, the first expiry that
    outlives the next event by a little. Whole lots of a hundred shares only, less the lots the
    puts already held protect (``held_puts``); what is left over stays unprotected, and each way
    says so. A collar sells a call against the same shares, so it is offered only while none of them
    is under a call already (``callable_lots``).
    """
    lots = int(shares // LOT) - held_puts
    chosen = expiry and expiry > today.isoformat() and any(row["expiry"] == expiry for row in chain)
    expiry = expiry if chosen else _expiry(chain, today, after=event_day, policy=policy)
    floor = (
        _pick(chain, "put", expiry, spot * policy["overlay_protect_ratio"], "below")
        if expiry and lots > 0
        else None
    )
    if floor is None:
        return []
    existing = min(held_puts * LOT if held_cover is None else held_cover, shares - lots * LOT)
    covered = {
        "shares": lots * LOT,
        "already_covered": existing,
        "left_out": round(shares - existing - lots * LOT, 4),
        "floor": floor["strike"],
    }
    # Why this expiry: the analyst chose it, or it is the first past the event the plan waits for.
    covered |= {"chosen": bool(chosen), "spans": event_day.isoformat() if event_day and not chosen else None}
    put = _leg("buy", floor, lots)
    plays = [
        _play(
            "protective_put", "position", [put], today, level=level, buying_power=buying_power, policy=policy
        )
        | covered
    ]
    worth = float(floor["ask"]) * WORTH_SELLING
    lower = _pick(chain, "put", expiry, stop or spot * policy["overlay_spread_ratio"], "nearest")
    if lower and lower["strike"] < floor["strike"] and float(lower["bid"]) >= worth:
        legs = [put, _leg("sell", lower, lots)]
        spread = _play(
            "put_spread", "position", legs, today, level=level, buying_power=buying_power, policy=policy
        )
        plays.append(spread | covered | {"protects_down_to": lower["strike"]})
    above = _pick(chain, "call", expiry, max(target or 0.0, spot * policy["overlay_collar_ratio"]), "above")
    free = callable_lots is None or lots <= callable_lots
    if above and above["strike"] > spot and float(above["bid"]) >= worth and free:
        legs = [put, _leg("sell", above, lots)]
        collar = _play(
            "collar", "position", legs, today, level=level, buying_power=buying_power, policy=policy
        )
        collar["cautions"].append(
            wording.say(
                "卖出的看涨由持有的正股担保：到期或买回之前，这些股票卖不出去，止损单到时也卖不掉它们。"
            )
        )
        plays.append(collar | covered | {"cap": above["strike"]})
    return plays


def covered_calls(
    chain: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    shares: float,
    targets: list[dict[str, Any]],
    level: int | None,
    taken: int = 0,
    policy: dict = DEFAULTS,
) -> list[dict[str, Any]]:
    """A call sold at a target's price instead of a limit sell resting there, where a lot is to be sold.

    ``taken`` is how many lots are under calls that were sold already: only the rest can back another.
    """
    expiry, plays, free = _expiry(chain, today, policy=policy), [], int(shares // LOT) - taken
    for target in targets:
        lots, rounded = _lots(target.get("shares") or 0, free)
        strike = _pick(chain, "call", expiry, target["price"], "above") if expiry and lots else None
        if strike is None or strike["strike"] <= spot:
            continue
        free -= lots
        play = _play(
            "covered_call",
            target["id"],
            [_leg("sell", strike, lots)],
            today,
            level=level,
            buying_power=None,
            policy=policy,
        )
        play["cautions"] += [*([rounded] if rounded else []), _tied("covered_call")]
        plays.append(
            play | {"shares": lots * LOT, "instead_of": target["price"], "sells_at": strike["strike"]}
        )
    return plays


def cash_secured_puts(
    chain: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    entries: list[dict[str, Any]],
    level: int | None,
    buying_power: float | None,
    policy: dict = DEFAULTS,
) -> list[dict[str, Any]]:
    """A put sold at a tranche's price instead of a limit buy resting there, where the tranche is a lot."""
    expiry, plays = _expiry(chain, today, policy=policy), []
    for entry in entries:
        lots, rounded = _lots(entry.get("shares") or 0) if entry.get("price") else (0, "")
        strike = _pick(chain, "put", expiry, entry["price"], "below") if expiry and lots else None
        if strike is None or strike["strike"] >= spot:
            continue
        play = _play(
            "cash_secured_put",
            entry["id"],
            [_leg("sell", strike, lots)],
            today,
            level=level,
            buying_power=buying_power,
            collateral=strike["strike"] * lots * LOT,
            policy=policy,
        )
        play["cautions"] += [*([rounded] if rounded else []), _tied("cash_secured_put")]
        plays.append(play | {"shares": lots * LOT, "instead_of": entry["price"], "buys_at": strike["strike"]})
    return plays


def long_calls(
    chain: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    entries: list[dict[str, Any]],
    level: int | None,
    buying_power: float | None,
    policy: dict = DEFAULTS,
) -> list[dict[str, Any]]:
    """A call bought in place of the shares, for a tranche whose price has come.

    The same number of shares as the tranche, never more: the point is that no more can be lost than
    the call cost, not that more can be carried. Only a tranche that is to be bought now - one still
    waiting for its price is waited for with a put sold there, or with nothing - and the latest
    expiry that is listed, struck a little in the money, where most of what is paid is the stock's
    own worth and little of it is for time.
    """
    earliest = (today + timedelta(days=policy["overlay_income_min_days"])).isoformat()
    expiry = max((row["expiry"] for row in chain if row["expiry"] >= earliest), default=None)
    plays = []
    for entry in entries:
        due = entry.get("status") == "due" or not entry.get("price") or spot <= entry["price"]
        lots, rounded = _lots(entry.get("shares") or 0) if due else (0, "")
        strike = (
            _pick(chain, "call", expiry, spot * policy["overlay_protect_ratio"], "below")
            if expiry and lots
            else None
        )
        if strike is None:
            continue
        play = _play(
            "long_call",
            entry["id"],
            [_leg("buy", strike, lots)],
            today,
            level=level,
            buying_power=buying_power,
            policy=policy,
        )
        play["cautions"] += [*([rounded] if rounded else []), _tied("long_call")]
        for_time = float(strike["ask"]) - max(spot - strike["strike"], 0.0)
        plays.append(
            play
            | {
                "shares": lots * LOT,
                "instead_of": spot,  # buying the shares now, at the price now
                "strike": strike["strike"],
                "breakeven": cents(strike["strike"] + float(strike["ask"])),
                # What is paid for the floor and for time: the part that is gone if the price stands still.
                "for_time": round(for_time * lots * LOT, 2),
            }
        )
    return plays


def told_by(events: list[dict[str, Any]], expiry: str, *, policy: dict = DEFAULTS) -> dict[str, Any] | None:
    """The event whose outcomes say where the price may be when an option expires, or None.

    The last event before the expiry, and only where the expiry follows it closely and the analyst
    said, for every one of its outcomes, where the price would be.
    """
    day = date.fromisoformat(expiry)
    last = max(
        (event for event in events if event["day"] <= day), key=lambda event: event["day"], default=None
    )
    if (
        last is None
        or (day - last["day"]).days > policy["overlay_event_reach_days"]
        or len(last["outcomes"]) < 2
    ):
        return None
    priced = all(outcome.get("price_low") and outcome.get("price_high") for outcome in last["outcomes"])
    return last if priced and sum(outcome["probability"] or 0 for outcome in last["outcomes"]) > 0 else None


def compared(
    play: dict[str, Any],
    *,
    spot: float,
    shares: float,
    scenarios: list[dict[str, Any]],
    stop: float | None,
    event: dict[str, Any] | None = None,
    held: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A play with what it comes to against the plain way, row by row, at expiry, before costs.

    For protection the comparison is the whole holding with and without it - the holding as it is,
    so the puts already ``held`` pay on both sides; for an option in place of an order, the shares
    the contracts stand for, both ways.

    Without ``event`` the rows are the prices the analyst's scenarios name, and they say "if the
    stock is here when the option expires" and nothing about how likely that is: a scenario looks
    one to three months ahead, an option here may expire in days, so nothing is averaged.

    With ``event`` - protection that expires soon after an event of the plan - the rows are that
    event's outcomes, each averaged over the range the analyst put the price in after it, every price
    in the range taken as equally likely. The range matters and its middle will not do: what an
    option is worth bends where the price crosses its strike, so a put is worth more over a range
    than at the middle of it. These rows do share the option's horizon, so their likelihoods are
    used: what each way comes to on average, the worst of the rows, and what is gained on average
    for each dollar lost on average. They are the analyst's own estimates and are shown as such,
    beside the market's odds for the same floor.
    """
    lot_shares = play["shares"]
    held_change, _, issue = _option_change(
        held if held and play["step"] == "position" else [],
        expiry=play["expiry"],
    )

    def plain(at: float) -> float:
        if play["step"] == "position":
            return (at - spot) * shares + (held_change(at) if held_change else 0.0)
        level = play["instead_of"]
        if play["kind"] == "covered_call":  # a limit sell at the target: sold there if the price gets there
            return (min(at, level) - spot) * lot_shares
        if play["kind"] == "long_call":  # the shares bought now, at the price now
            return (at - spot) * lot_shares
        return (at - level) * lot_shares if at <= level else 0.0  # a limit buy: filled only at or under it

    def with_play(at: float) -> float:
        if play["step"] == "position":
            return plain(at) + _at_expiry(play["legs"], at) + play["cash"]
        strike = play["legs"][0]["strike"]
        if play["kind"] == "covered_call":
            return (min(at, strike) - spot) * lot_shares + play["cash"]
        if play["kind"] == "long_call":
            return _at_expiry(play["legs"], at) + play["cash"]
        return play["cash"] + ((at - strike) * lot_shares if at < strike else 0.0)

    def over(row: dict[str, Any], way: Any) -> float:
        """One way's figure for a row: at its price, or averaged evenly over its range where it has one."""
        low, high = row.get("price_low"), row.get("price_high")
        if low is None:
            return round(way(row["price"]), 2)
        walked = [low + (high - low) * (step + 0.5) / RANGE_STEPS for step in range(RANGE_STEPS)]
        return round(sum(way(at) for at in walked) / RANGE_STEPS, 2)

    told = event if play["step"] == "position" else None
    if told:
        rows = [
            {key: outcome[key] for key in ("label", "probability", "price_low", "price_high")}
            | {"price": cents((outcome["price_low"] + outcome["price_high"]) / 2)}
            for outcome in told["outcomes"]
        ]
    else:
        rows = [
            {
                "label": wording.say("{name}情景", name=wording.say(scenario["name"])),
                "price": cents((scenario["price_low"] + scenario["price_high"]) / 2),
            }
            for scenario in scenarios
        ]
    if stop and (play["step"] == "position" or play["kind"] == "long_call"):
        rows.append({"label": wording.say("跌到止损位"), "price": stop})
    for row in rows:
        if issue:
            # Incremental payoff of the NEW protection is independent of every existing leg.
            row |= {
                "plain": None,
                "with": None,
                "difference": over(row, lambda at: _at_expiry(play["legs"], at) + play["cash"]),
            }
        else:
            row |= {"plain": over(row, plain), "with": over(row, with_play)}
    if issue:
        return play | {"outcomes": rows, "weighed": None, "valuation_issue": issue}
    if not told:
        return play | {"outcomes": rows, "weighed": None}
    likely = [row for row in rows if row.get("probability")]
    total = sum(row["probability"] for row in likely)

    def mean(way: str) -> float:
        return round(sum(row[way] * row["probability"] for row in likely) / total, 2)

    def gain_per_loss(way: str) -> float | None:
        gained = sum(max(row[way], 0.0) * row["probability"] for row in likely)
        lost = sum(max(-row[way], 0.0) * row["probability"] for row in likely)
        return round(gained / lost, 2) if lost else None  # None: no outcome loses anything

    # How much of each outcome's range lies under the floor, by that outcome's likelihood.
    under = sum(
        row["probability"]
        * min(
            max((play["floor"] - row["price_low"]) / ((row["price_high"] - row["price_low"]) or 1.0), 0.0),
            1.0,
        )
        if row["price_high"] > row["price_low"]
        else row["probability"] * (row["price"] < play["floor"])
        for row in likely
    )
    return play | {
        "outcomes": rows,
        "weighed": {
            "event": told["what"],
            "day": told["day"].isoformat(),
            "expected": {"plain": mean("plain"), "with": mean("with")},
            "worst": {way: min(row[way] for row in likely) for way in ("plain", "with")},
            "gain_per_loss": {"plain": gain_per_loss("plain"), "with": gain_per_loss("with")},
            # The price under the floor when the option expires: the analyst's outcomes say this often,
            # the market's own pricing that often. Where the two differ, the page shows both.
            "analyst_odds_pct": round(under / total * 100),
            "market_odds_pct": play["legs"][0]["odds_pct"],
        },
    }


def indicative(
    chain: list[dict[str, Any]], *, today: date, spot: float, policy: dict = DEFAULTS
) -> dict[str, Any] | None:
    """What the usual uses cost or pay right now, as a share of the price, for a model weighing them.

    Protection is priced at a few distances, nearest first, because what it must outlive is an event
    the model is about to write into its plan: a put a month out says little about what it costs to
    get past a hearing the day after tomorrow. A call or a put sold to wait at a price, and the collar,
    are priced about a month out (``sold_expiry``), as the plan card would offer them. Each use comes
    with what the market's own prices put on the stock ending beyond its strike (``market_odds_pct``),
    so that the comparison with the plain order can rest on a likelihood somebody has paid for.
    """

    def share_of_price(contract: dict[str, Any], side: str) -> float:
        return round(float(contract[side]) / spot * 100, 2)

    listed, puts = sorted({row["expiry"] for row in chain}), {}
    for span in (policy["overlay_span_short"], policy["overlay_span_mid"], policy["overlay_span_far"]):
        earliest = (today + timedelta(days=span)).isoformat()
        day = next((day for day in listed if day >= earliest), None)
        if (
            day
            and day not in puts
            and (put := _pick(chain, "put", day, spot * policy["overlay_protect_ratio"], "below"))
        ):
            puts[day] = {
                "expiry": day,
                "days": (date.fromisoformat(day) - today).days,
                "strike": put["strike"],
                "cost_pct_of_price": share_of_price(put, "ask"),
                # How likely the market's own prices make it that the stock ends under this strike.
                "market_odds_pct": _odds(put),
            }
    expiry = _expiry(chain, today, policy=policy)
    if not puts and not expiry:
        return None
    put = _pick(chain, "put", expiry, spot * policy["overlay_protect_ratio"], "below") if expiry else None
    call = _pick(chain, "call", expiry, spot * policy["overlay_collar_ratio"], "above") if expiry else None
    under = _pick(chain, "put", expiry, spot * 0.9, "below") if expiry else None
    furthest = max(
        (
            day
            for day in listed
            if day >= (today + timedelta(days=policy["overlay_income_min_days"])).isoformat()
        ),
        default=None,
    )
    instead = (
        _pick(chain, "call", furthest, spot * policy["overlay_protect_ratio"], "below") if furthest else None
    )
    return {
        "protective_put": list(puts.values()),
        # A call in place of the shares: what it costs, and how much of that is for time and the floor.
        "long_call": instead
        and {
            "expiry": furthest,
            "days": (date.fromisoformat(furthest) - today).days,
            "strike": instead["strike"],
            "cost_pct_of_price": share_of_price(instead, "ask"),
            "for_time_pct_of_price": round(
                (float(instead["ask"]) - max(spot - instead["strike"], 0.0)) / spot * 100, 2
            ),
            # Where the stock must end for the call to have paid for itself, and the market's odds
            # of its ending above the strike at all.
            "breakeven": cents(instead["strike"] + float(instead["ask"])),
            "market_odds_pct": _odds(instead),
        },
        "sold_expiry": expiry,
        "sold_days": (date.fromisoformat(expiry) - today).days if expiry else None,
        # The market's odds of the shares being called away, and of the put ending in shares bought.
        "covered_call": call
        and {
            "strike": call["strike"],
            "premium_pct_of_price": share_of_price(call, "bid"),
            "market_odds_pct": _odds(call),
        },
        "cash_secured_put": under
        and {
            "strike": under["strike"],
            "premium_pct_of_price": share_of_price(under, "bid"),
            "market_odds_pct": _odds(under),
        },
        "collar_net_cost_pct_of_price": round((float(put["ask"]) - float(call["bid"])) / spot * 100, 2)
        if put and call
        else None,
    }


def _stands_for(play: dict[str, Any]) -> float:
    """What one order for a play comes to against the reader's ceiling for one order, in dollars:
    the shares a put sold may have to buy or a call bought stands in for, at the strike; for
    anything else, what is paid for it (``ticket.option_order`` holds an order to the same)."""
    if play["kind"] in ("cash_secured_put", "long_call"):
        return play["legs"][0]["strike"] * play["contracts"] * LOT
    return max(-play["cash"], 0.0)


def _capped(play: dict[str, Any], *, equity: float | None, max_order_pct: float | None) -> dict[str, Any]:
    """A play barred where its order would be past the reader's own ceiling for one order.

    The desk refuses such an order (``ticket.option_order``), so the card may not offer it as
    possible: what the account may not do is said, with the reason, before the reader chooses.
    """
    if not play["eligible"] or not equity or max_order_pct is None:
        return play
    comes_to = _stands_for(play)
    if comes_to <= equity * max_order_pct / 100:
        return play
    why = wording.say(
        "这一笔按行权价算约 {value} 美元，超过了单笔上限（账户净值的 {pct}%）；上限可以在设置里调整。",
        value=f"{comes_to:,.0f}",
        pct=f"{max_order_pct:g}",
    )
    return play | {"eligible": False, "why_not": why}


def short_of(
    wanted: list[str],
    plays: list[dict[str, Any]],
    *,
    listed: bool,
    spot: float | None,
    position: dict[str, Any] | None,
    plan: dict[str, Any],
    account: dict[str, Any] | None,
    held: list[dict[str, Any]] | None = None,
    max_order_pct: float | None = None,
) -> list[dict[str, Any]]:
    """The uses of options the analyst advised that cannot be offered as things stand, each with
    the reason in the reader's words and the figures behind it.

    Advice may never point at something the card does not show, and "it cannot be priced" tells a
    reader nothing: what one contract would take - a hundred shares, at what price, how much of
    the account - beside what the step is planned at says at once whether this is a matter of
    bringing the position to whole lots (``fits``: the account could carry one contract) or
    something this account cannot do at all. One row for each step the use would be for; ``step``
    is its id, ``position`` for the holding, None where the plan has no such step.
    """
    offered = {play["kind"] for play in plays}
    account, held = account or {}, held or []
    equity = finite(account.get("equity"))
    power = finite(account.get("options_buying_power"))
    level = account.get("options_level")
    shares = max(finite((position or {}).get("shares")) or 0.0, 0.0)
    rows: list[dict[str, Any]] = []

    def row(kind: str, step: str | None, why: str, **more: Any) -> None:
        rows.append(
            {"kind": kind, "name": wording.say(NAMES[kind]), "step": step, "why": why, "fits": False} | more
        )

    def carried(kind: str, value: float) -> str:
        """Why the account cannot carry one contract that comes to ``value``; empty when it can."""
        if level is not None and level < NEEDS[kind]:
            return wording.say(
                "券商给这个账户开的期权权限是 {level} 级，这种做法需要 {needed} 级。",
                level=level,
                needed=NEEDS[kind],
            )
        if kind == "cash_secured_put" and power is not None and value > power:
            return wording.say(
                "账户的期权购买力现在是 {power} 美元，担保不了一张。", power=f"{max(power, 0):,.0f}"
            )
        if equity and max_order_pct is not None and value > equity * max_order_pct / 100:
            return wording.say(
                "这超过了单笔上限（账户净值的 {pct}%）；上限可以在设置里调整。", pct=f"{max_order_pct:g}"
            )
        return ""

    def for_a_tranche(kind: str, entry: dict[str, Any], level_price: float) -> None:
        planned, value = entry.get("shares"), level_price * LOT
        terms = {"price": f"{level_price:g}", "value": f"{value:,.0f}"}
        if planned is None:
            row(kind, entry["id"], wording.say("读不到账户净值，算不出这一批的股数，也就给不出合约的张数。"))
            return
        if planned >= LOT / 2:
            row(kind, entry["id"], wording.say("这一批的股数够了，但期权链上现在没有合适的到期日或行权价。"))
            return
        barred = carried(kind, value)
        then = barred or wording.say("把仓位凑成整手之后，这种做法才用得上。")
        more = {"fits": not barred, "planned": planned, "takes": round(value, 2)}
        if planned < 1:
            fact = wording.say(
                "一张合约是 100 股，按 {price} 算约 {value} 美元；按计划的仓位，这一批还不足 1 股。", **terms
            )
            row(kind, entry["id"], f"{fact}{then}", **more)
            return
        if kind == "cash_secured_put" and equity:
            fact = wording.say(
                "一张合约是 100 股：到期时跌破行权价，要按 {price} 买入 100 股，约 {value} 美元，"
                "相当于账户净值的 {pct}%；计划这一批是 {planned} 股。",
                pct=f"{value / equity * 100:.0f}",
                planned=f"{planned:g}",
                **terms,
            )
        elif kind == "cash_secured_put":
            fact = wording.say(
                "一张合约是 100 股：到期时跌破行权价，要按 {price} 买入 100 股，约 {value} 美元；"
                "计划这一批是 {planned} 股。",
                planned=f"{planned:g}",
                **terms,
            )
        else:
            fact = wording.say(
                "一张看涨期权对应 100 股，按行权价约 {value} 美元；计划这一批是 {planned} 股。",
                planned=f"{planned:g}",
                **terms,
            )
        row(kind, entry["id"], f"{fact}{then}", **more)

    waiting = [entry for entry in plan.get("entries") or [] if entry.get("status") not in ("done", "skipped")]
    targets = [
        target for target in plan.get("targets") or [] if target.get("status") not in ("done", "skipped")
    ]
    budget = plan.get("budget") or {}
    full = budget.get("to_buy") == 0 and (budget.get("held_shares") or 0) > 0  # nothing left to buy
    for kind in wanted:
        if kind in offered:
            continue
        if not listed or not spot:
            row(kind, None, wording.say("还没有读到这只股票的期权报价。"))
        elif kind in ("cash_secured_put", "long_call") and full:
            row(kind, None, wording.say("持仓已经达到计划的仓位，没有还要买入的批次。"))
        elif kind == "cash_secured_put":
            below = [entry for entry in waiting if entry.get("price") and entry["price"] < spot]
            if not below:
                row(kind, None, wording.say("计划里没有还在等价位的买入批次。"))
            for entry in below:
                for_a_tranche(kind, entry, entry["price"])
        elif kind == "long_call":
            due = [
                entry
                for entry in waiting
                if entry.get("status") == "due" or not entry.get("price") or spot <= entry["price"]
            ]
            if not due:
                row(kind, None, wording.say("看涨期权代替的是到价该买入的那一批：现在还没有到价的批次。"))
            for entry in due:
                for_a_tranche(kind, entry, spot)
        elif kind == "covered_call":
            under = sum(
                -option["contracts"]
                for option in held
                if option["kind"] == "call" and option["contracts"] < 0
            )
            if shares // LOT - under < 1:
                row(
                    kind,
                    None,
                    wording.say(
                        "卖出备兑看涨要有整手正股担保：现在持有 {shares} 股，没有空着的整手（100 股）。",
                        shares=f"{shares:g}",
                    ),
                )
            elif not targets:
                row(kind, None, wording.say("计划里没有还在等的止盈价位。"))
            else:
                row(
                    kind,
                    targets[0]["id"],
                    wording.say("止盈要卖出的不足半手（50 股），或者期权链上现在没有合适的到期日和行权价。"),
                )
        else:  # protection for the holding
            puts = sum(
                option["contracts"] for option in held if option["kind"] == "put" and option["contracts"] > 0
            )
            if shares < LOT:
                row(
                    kind,
                    POSITION,
                    wording.say(
                        "保护按整手买，一张保 100 股：现在持有 {shares} 股，买满 100 股之后才用得上。",
                        shares=f"{shares:g}",
                    ),
                )
            elif shares // LOT - puts < 1:
                row(
                    kind,
                    POSITION,
                    wording.say(
                        "每手正股都已有一张买入的看跌期权，不再建议叠加；止损线实际覆盖多少股，要看行权价、到期日及卖出的期权。"
                    ),
                )
            elif kind != "protective_put" and "protective_put" in offered:
                row(
                    kind,
                    POSITION,
                    wording.say(
                        "卖出的那一腿收不回多少成本（不到买入看跌的四分之一），这样配不划算；只买看跌是可以的。"
                    ),
                )
            else:
                row(kind, POSITION, wording.say("期权链上现在没有合适的到期日或行权价。"))
    return rows


def overlays(
    chain: list[dict[str, Any]],
    *,
    today: date,
    spot: float,
    position: dict[str, Any] | None,
    plan: dict[str, Any],
    account: dict[str, Any] | None,
    scenarios: list[dict[str, Any]],
    event_day: date | None,
    expiry: str | None = None,
    held: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    max_order_pct: float | None = None,
    policy: dict = DEFAULTS,
) -> list[dict[str, Any]]:
    """Every use of options a sized plan and a holding allow right now, each compared with the plain way.

    ``held`` are the stock's options the account has already: a put held protects its lot, and a
    call sold has its lot spoken for. ``events`` are the dated events the plan still waits for
    (``what``, ``day``, ``outcomes``): protection that expires soon after one is weighed by its outcomes.
    ``max_order_pct`` is the reader's ceiling for one order, as a share of the account: a use whose
    order would be past it is barred, with the reason (``_capped``).
    """
    account, held = account or {}, held or []
    held_puts = int(sum(row["contracts"] for row in held if row["kind"] == "put" and row["contracts"] > 0))
    under_calls = int(
        sum(-row["contracts"] for row in held if row["kind"] == "call" and row["contracts"] < 0)
    )
    level = account.get("options_level")
    buying_power = finite(account.get("options_buying_power"))
    shares = max(finite((position or {}).get("shares")) or 0.0, 0.0)
    stop = (plan.get("stop") or {}).get("price")
    targets = [
        target for target in plan.get("targets") or [] if target.get("status") not in ("done", "skipped")
    ]
    entries = [entry for entry in plan.get("entries") or [] if entry.get("status") not in ("done", "skipped")]
    # Reserve every existing long put's lot so a display change never increases an order.
    # Only credit coverage actually in force at this stop; counts and payoffs answer different questions.
    try:
        qualified = stands_in(held, shares=shares, stop=stop, today=today, price=spot) if stop else None
    except (KeyError, ValueError, TypeError):
        # Incomplete terms (including a short leg) do not establish effective coverage.
        qualified = None
    plays = [
        *protection(
            chain,
            today=today,
            spot=spot,
            shares=shares,
            stop=stop,
            target=targets[0]["price"] if targets else None,
            event_day=event_day,
            level=level,
            buying_power=buying_power,
            expiry=expiry,
            held_puts=held_puts,
            held_cover=(qualified or {}).get("shares", 0),
            callable_lots=int(shares // LOT) - under_calls,
            policy=policy,
        ),
        *covered_calls(
            chain,
            today=today,
            spot=spot,
            shares=shares,
            targets=targets,
            level=level,
            taken=under_calls,
            policy=policy,
        ),
        *cash_secured_puts(
            chain,
            today=today,
            spot=spot,
            entries=entries,
            level=level,
            buying_power=buying_power,
            policy=policy,
        ),
        *long_calls(
            chain,
            today=today,
            spot=spot,
            entries=entries,
            level=level,
            buying_power=buying_power,
            policy=policy,
        ),
    ]
    return [
        compared(
            _capped(play, equity=finite(account.get("equity")), max_order_pct=max_order_pct),
            spot=spot,
            shares=shares,
            scenarios=scenarios,
            stop=stop,
            event=told_by(events or [], play["expiry"], policy=policy),
            held=held,
        )
        for play in plays
    ]
