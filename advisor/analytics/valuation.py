"""What an option is worth before it expires, by a model, and what a position comes to after an event.

Everything else in ``analytics`` values an option at its expiry, where no model is needed. An event
is over long before most options expire, so what the reader holds the morning after is a price with
time left in it, and that takes a model. This one is the plainest there is (Black-Scholes, no interest
and no dividend, exercised only at the end), read off each contract's own quote so that it gives
today's price back exactly. It is an estimate and every figure made with it says so: nothing here
prices an order, sizes a position or decides anything.

Three things move an option through an event, and each is said apart: where the stock is afterwards
(``cases``), what the market still charges for time (``event_premium``: the part of the price that
was for the event is gone the day after, which is why a put can lose money on a fall), and what it
costs to get out (half of today's quoted spread, and the same with the spread wider).
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from ..util import finite

YEAR = 365.0
LOT = 100
VOL_RANGE = (0.01, 5.0)  # the volatilities a quote is searched for between: 1% to 500% a year
BACK_APART_DAYS = 7  # how much further out the second expiry lies that an event's premium is read against
WIDER = 2.0  # the spread of the "wider" case, as a multiple of today's


def _cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def intrinsic(kind: str, spot: float, strike: float) -> float:
    return max(spot - strike, 0.0) if kind == "call" else max(strike - spot, 0.0)


def price(kind: str, *, spot: float, strike: float, years: float, vol: float) -> float:
    """One share's worth of an option by the model: no interest, no dividend, exercised at the end.
    With no time or no volatility left it is what exercising it now would pay."""
    if years <= 0 or vol <= 0 or spot <= 0 or strike <= 0:
        return intrinsic(kind, spot, strike)
    spread = vol * math.sqrt(years)
    upper = math.log(spot / strike) / spread + spread / 2
    call = spot * _cdf(upper) - strike * _cdf(upper - spread)
    return call if kind == "call" else call - spot + strike


def implied(kind: str, *, spot: float, strike: float, years: float, premium: float) -> float | None:
    """The volatility at which the model gives ``premium`` back; None where none does - no time
    left, or a price at or under what exercising now would pay, which says nothing of volatility."""
    if years <= 0 or spot <= 0 or strike <= 0 or premium <= 0:
        return None
    low, high = VOL_RANGE
    if not (
        price(kind, spot=spot, strike=strike, years=years, vol=low)
        < premium
        < price(kind, spot=spot, strike=strike, years=years, vol=high)
    ):
        return None
    for _ in range(60):
        middle = (low + high) / 2
        if price(kind, spot=spot, strike=strike, years=years, vol=middle) < premium:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def quoted_vol(leg: dict[str, Any], *, spot: float, today: date) -> tuple[float | None, str | None]:
    """The volatility one contract is valued at, and where it was read: off its own bid and ask
    (``quote``), else the figure the chain gives (``chain``), else its mark in the account
    (``mark``). (None, None) where none of the three can be had: that leg is not valued."""
    try:
        years = (date.fromisoformat(leg["expiry"]) - today).days / YEAR
    except (KeyError, TypeError, ValueError):
        return None, None
    kind, strike = leg.get("kind"), finite(leg.get("strike"))
    if kind not in ("call", "put") or not strike or years <= 0:
        return None, None
    bid, ask = finite(leg.get("bid")), finite(leg.get("ask"))
    if bid and ask and 0 < bid <= ask:
        found = implied(kind, spot=spot, strike=strike, years=years, premium=(bid + ask) / 2)
        if found:
            return found, "quote"
    if (listed := finite(leg.get("iv"))) and listed > 0:
        return listed, "chain"
    if (mark := finite(leg.get("mark"))) and mark > 0:
        found = implied(kind, spot=spot, strike=strike, years=years, premium=mark)
        if found:
            return found, "mark"
    return None, None


def event_premium(term: list[dict[str, Any]], *, event_days: int) -> dict[str, Any] | None:
    """What the option market charges for one event, read off two expiries that both outlive it.

    ``term`` is the at-the-money volatility of each expiry (``options.term``). The first expiry
    after the event carries the event and little else; one at least ``BACK_APART_DAYS`` further out
    carries the same event and more ordinary days. Taking each price as so much variance a day plus
    one lump for the event, the two give both: the everyday volatility (``base_vol``) and the lump
    (``event_var``; ``move_pct`` is the one-day move it stands for). None where the chain has no
    such pair, or where the nearer expiry is not the dearer one: then no premium can be read, and
    nothing is taken to fall away.
    """
    after = [row for row in term if row["days"] > event_days and row.get("atm_iv_pct")]
    if not after:
        return None
    front = after[0]
    back = next((row for row in after if row["days"] >= front["days"] + BACK_APART_DAYS), None)
    if back is None:
        return None
    near, far = front["days"] / YEAR, back["days"] / YEAR
    near_var, far_var = (front["atm_iv_pct"] / 100) ** 2 * near, (back["atm_iv_pct"] / 100) ** 2 * far
    everyday = (far_var - near_var) / (far - near)
    lump = near_var - everyday * near
    if everyday <= 0 or lump <= 0:
        return None
    return {
        "base_vol": math.sqrt(everyday),
        "event_var": lump,
        "move_pct": round(math.sqrt(lump) * 100, 1),
        "front": front["expiry"],
        "back": back["expiry"],
        "front_iv_pct": round(front["atm_iv_pct"], 1),
        "base_iv_pct": round(math.sqrt(everyday) * 100, 1),
    }


def vol_after(vol: float, *, days: int, elapsed: int, premium: dict[str, Any] | None) -> float:
    """The volatility a contract is valued at once the event is behind it.

    Its price today is so much variance to its expiry. The event's lump is gone afterwards, and so
    are the days that passed, at the everyday rate; what is left is spread over the days that remain.
    Never above what it is today - nothing here assumes volatility rises - and never under the
    everyday level, or under today's own where that is lower already. Without a premium to go by,
    it stays as it is.
    """
    left = (days - elapsed) / YEAR
    if premium is None or left <= 0:
        return vol
    remaining = vol**2 * days / YEAR - premium["event_var"] - premium["base_vol"] ** 2 * elapsed / YEAR
    after = math.sqrt(max(remaining, 0.0) / left)
    return min(max(after, min(premium["base_vol"], vol)), vol)


def after_event(
    *,
    shares: float,
    legs: list[dict[str, Any]],
    spot: float,
    cases: list[dict[str, Any]],
    today: date,
    horizon: date,
    premium: dict[str, Any] | None,
    stock: Any = None,
) -> dict[str, Any]:
    """What shares and options come to, against what they stand at now, on ``horizon`` - the day
    after an event - in each of ``cases`` (``price``: where the stock is then).

    A leg is ``kind``, ``strike``, ``expiry``, ``contracts`` (negative: sold), its ``bid`` and
    ``ask`` and the chain's ``iv`` where they are known, and what it stands at now, a share:
    ``entry`` for one that would be opened (its ask when bought, its bid when sold: the side that
    errs against the reader) or ``mark`` for one already held. Legs that expire on different days
    are all valued on the same day, each with the time it has left then: that is what the model is
    for, and why the result is an estimate where a figure at one common expiry is not.

    Every case is worked out three ways. ``total``: the event's premium gone from the volatility
    (``premium``; where none could be read this is the same as the next) and getting out costs half
    of today's spread a leg - a leg held is sold toward its bid, a leg sold is bought back toward
    its ask. ``total_iv_unchanged``: the volatility as it is today. ``total_wide_spread``: as the
    first, with the spread ``WIDER`` times today's, which the morning after an event it often is.

    ``stock`` gives the shares' own change for a case where that is not simply the move in price (a
    stop taken out on the way: ``alternatives``). A leg that cannot be valued - no volatility to be
    had, no mark to start from, or gone before ``horizon`` - is named in ``missing`` and the option
    figures are None: half a position valued is a wrong total, not a careful one.
    """
    elapsed = (horizon - today).days
    valued, missing = [], []
    for leg in legs:
        try:
            days = (date.fromisoformat(leg["expiry"]) - today).days
        except (KeyError, TypeError, ValueError):
            days = None
        count, strike = finite(leg.get("contracts")), finite(leg.get("strike"))
        start = finite(leg.get("entry")) if leg.get("entry") is not None else finite(leg.get("mark"))
        bid, ask = finite(leg.get("bid")), finite(leg.get("ask"))
        quoted = bool(bid and ask and 0 < bid <= ask)
        if start is None and quoted:
            start = (bid + ask) / 2
        vol, source = quoted_vol(leg, spot=spot, today=today) if days else (None, None)
        issue = (
            "terms"
            if days is None or not count or not strike or leg.get("kind") not in ("call", "put")
            else "expires_first"
            if days <= elapsed
            else "mark"
            if start is None
            else "volatility"
            if vol is None
            else None
        )
        row = {key: leg.get(key) for key in ("contract", "kind", "strike", "expiry", "contracts")} | {
            "days_left": None if days is None else days - elapsed,
            "issue": issue,
        }
        if issue:
            missing.append(row)
            continue
        later = vol_after(vol, days=days, elapsed=elapsed, premium=premium)
        row |= {
            "iv_pct": round(vol * 100, 1),
            "iv_after_pct": round(later * 100, 1),
            "iv_from": source,
            # Half of what it costs to turn round: None where no quote says, and then getting out is free.
            "half_spread": round((ask - bid) / 2, 4) if quoted else None,
        }
        valued.append((row, leg["kind"], strike, count, start, days - elapsed, vol, later))

    def options(at: float, *, crushed: bool, wider: float) -> float:
        total = 0.0
        for row, kind, strike, count, start, left, vol, later in valued:
            worth = price(kind, spot=at, strike=strike, years=left / YEAR, vol=later if crushed else vol)
            cost = (row["half_spread"] or 0.0) * wider
            # Held, it is sold toward the bid and never for less than exercising it pays; sold, it
            # is bought back toward the ask.
            out = max(worth - cost, intrinsic(kind, at, strike)) if count > 0 else worth + cost
            total += (out - start) * count * LOT
        return total

    rows = []
    for case in cases:
        at = case["price"]
        moved = stock(case) if stock else (at - spot) * shares
        row = dict(case) | {"stock": round(moved, 2)}
        if missing:
            row |= {"options": None, "total": None, "total_iv_unchanged": None, "total_wide_spread": None}
        else:
            with_fall = options(at, crushed=True, wider=1.0)
            row |= {
                "options": round(with_fall, 2),
                "total": round(moved + with_fall, 2),
                "total_iv_unchanged": round(moved + options(at, crushed=False, wider=1.0), 2),
                "total_wide_spread": round(moved + options(at, crushed=True, wider=WIDER), 2),
            }
        rows.append(row)
    return {
        "horizon": horizon.isoformat(),
        "cases": rows,
        "legs": [row for row, *_ in valued],
        "missing": missing,
        "unquoted": [row["contract"] for row, *_ in valued if row["half_spread"] is None],
    }
