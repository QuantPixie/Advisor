"""Attribution by original receipts. A broker position is never evidence that a leg filled."""

from __future__ import annotations

from typing import Any

from ..util import finite, parse_iso

TERMINAL = {"canceled", "expired", "rejected", "filled"}


def _verify(ok: bool) -> None:
    if not ok:
        raise ValueError("inconsistent intraday receipt")


def _executed(row: dict, name: str, side: str, maximum: int) -> int:
    qty = finite(row.get("filled"))
    _verify(
        bool(row.get("id"))
        and row.get("symbol") == name
        and row.get("side") == side
        and bool(row.get("status"))
    )
    _verify(not row.get("replaced_by") and not row.get("replaces"))
    _verify(row.get("time_in_force", "day") == "day" and not row.get("extended_hours"))
    _verify(
        row["status"]
        in TERMINAL
        | {
            "new",
            "accepted",
            "pending_new",
            "accepted_for_bidding",
            "held",
            "partially_filled",
            "pending_cancel",
            "stopped",
            "calculated",
        }
    )
    shares = finite(row.get("shares"))
    _verify(shares is not None and shares > 0 and shares == int(shares))
    _verify(qty is not None and 0 <= qty <= min(maximum, shares) and qty == int(qty))
    _verify(not qty or (finite(row.get("average")) or 0) > 0)
    if row["status"] == "filled":
        _verify(qty == shares and qty > 0)
    elif row["status"] not in TERMINAL:
        _verify(qty < shares)
    if row["status"] == "partially_filled":
        _verify(qty > 0)
    if row["status"] == "rejected":
        _verify(qty == 0)
    return int(qty)


def reconcile(row: dict, parent: dict, close: dict | None = None) -> dict:
    """For this exact bracket, how much is left, and which parts can still execute?"""
    name, c = row["symbol"], row["context"]
    order = c["ticket"]
    qty = order["shares"]
    _verify(parent.get("client_order_id") == c["entry_id"] and parent.get("shares") == qty)
    _verify(
        parent.get("type") == "limit"
        and parent.get("order_class") == "bracket"
        and parent.get("limit_price") == order["limit_price"]
    )
    filled = _executed(parent, name, "buy", qty)
    legs = parent.get("legs") or []
    _verify(len(legs) == 2 and {r.get("type") for r in legs} == {"limit", "stop"})
    ids = {x["id"] for x in [parent, *legs]}
    _verify(len(ids) == 3 and not ids.intersection(r[0] for r in c.get("baseline_orders", [])))
    leg_ids = {leg["type"]: leg["id"] for leg in legs}
    _verify("leg_ids" not in c or c["leg_ids"] == leg_ids)
    sold = 0
    proceeds = 0.0
    reason = ""
    last = ""
    for leg in legs:
        target = leg["type"] == "limit"
        _verify(
            (leg.get("limit_price") if target else leg.get("stop_price"))
            == order["take_profit" if target else "stop_loss"]
        )
        _verify(not leg.get("legs") and 0 < (finite(leg.get("shares")) or 0) <= qty)
        n = _executed(leg, name, "sell", filled)
        if n:
            sold += n
            proceeds += n * leg["average"]
            reason = "target" if target else "stop"
            last = max(last, leg.get("filled_at") or "")
    working = [leg["id"] for leg in legs if leg["status"] not in TERMINAL]
    pending = parent["status"] not in TERMINAL
    # A partial take-profit should shrink the stop to exactly the shares still at risk.
    # Do not tear down exits when either working leg could sell a different quantity.
    active = [leg for leg in legs if leg["id"] in working]
    if parent["status"] == "filled" and filled > sold:
        _verify(all(leg["shares"] - leg["filled"] == filled - sold for leg in active))
    if close is not None:
        _verify(close.get("id") not in ids and not close.get("legs"))
        _verify(
            not pending
            and not working
            and close.get("client_order_id") == c["exit_id"]
            and close["type"] == "market"
        )
        _verify(close.get("shares") == c["exit_qty"] == filled - sold)
        n = _executed(close, name, "sell", filled - sold)
        sold += n
        if n:
            proceeds += n * close["average"]
            last = close.get("filled_at") or ""
            reason = "partial" if filled < qty else "time"
    _verify(0 <= sold <= filled)
    return {
        "leg_ids": leg_ids,
        "filled": filled,
        "sold": sold,
        "remaining": filled - sold,
        "average": parent.get("average"),
        "proceeds": proceeds,
        "reason": reason,
        "pending": pending,
        "cancelling": any(x["status"] == "pending_cancel" for x in [parent, *active]),
        "working": working,
        "in_time": parent.get("filled_at"),
        "out_time": last,
    }


def result(facts: dict, fee_bp: float) -> dict[str, Any]:
    """Reconstructed round-trip P&L from broker fills, with explicitly estimated transaction fees."""
    _verify(
        facts["filled"] == facts["sold"]
        and facts["filled"] > 0
        and not facts["pending"]
        and not facts["working"]
    )
    basis = facts["average"] * facts["filled"]
    gross = facts["proceeds"] - basis
    fees = fee_bp * (facts["proceeds"] + basis) / 10000
    duration = None
    if facts["out_time"] and facts["in_time"]:
        duration = round((parse_iso(facts["out_time"]) - parse_iso(facts["in_time"])).total_seconds() / 60, 2)
    return {
        "quantity": facts["filled"],
        "buy": facts["average"],
        "sell": facts["proceeds"] / facts["sold"],
        "gross": round(gross, 6),
        "fees": round(fees, 6),
        "pnl": round(gross - fees, 6),
        "bp": round(10000 * (gross - fees) / basis, 2),
        "reason": facts["reason"],
        "duration": duration,
        "bought_at": facts["in_time"],
        "sold_at": facts["out_time"],
    }


def resting(orders: list[dict], exclude: tuple = ()) -> list:
    """A price change, partial fill, cancellation or replacement of a core order is a new book."""
    out = []
    for o in orders:
        if o.get("id") in exclude:
            continue
        _verify(bool(o.get("id")) and o.get("side") in ("sell", "buy"))
        out.append(
            [
                o["id"],
                o["side"],
                o.get("type"),
                o.get("order_class"),
                o.get("time_in_force"),
                o.get("extended_hours"),
                o.get("status"),
                o.get("shares"),
                o.get("filled"),
                o.get("limit_price"),
                o.get("stop_price"),
                resting(o.get("legs") or [], exclude),
            ]
        )
    return sorted(out)
