"""Local evidence of a change in share units. Never convert an order or infer a fill."""

from __future__ import annotations

from typing import Any

from ..util import finite, parse_iso


def reciprocal(before: dict[str, Any], after: dict[str, Any], price: float | None) -> bool:
    """A substantial quantity change and the opposite change in unit cost or quote.

    Compare *total* cost to tolerate rounding of the per-share amount. A trade
    normally changes total cost. Price alone, including a real crash, never
    disables a stop. The quote comparison also covers brokers reporting cost late.
    """
    old, new = finite(before.get("shares")), finite(after.get("shares"))
    if not old or not new or min(old, new) <= 0 or max(old, new) / min(old, new) < 1.15:
        return False
    factor = max(old, new) / min(old, new)
    for field, reading, tolerance in (
        ("cost_basis", after.get("cost_basis"), 0.015),
        ("price", price, 0.06 if factor >= 2 else 0.015),
    ):
        # Ordinary partial sales near a target and additions after a decline
        # frequently preserve market value. A quote is weaker than unit cost.
        # For small changes require the cost or a corporate action instead.
        if field == "price" and factor < 1.25:
            continue
        was, now = finite(before.get(field)), finite(reading)
        if was and now and min(was, now) > 0 and abs(new * now / (old * was) - 1) <= tolerance:
            return True
    return False


def _stamp(value: Any) -> float:
    if isinstance(value, str):
        try:
            return parse_iso(value).timestamp()
        except (ValueError, OSError, OverflowError):
            pass
    return 0


def advance(
    before: dict[str, Any],
    held: dict[str, Any],
    quote: dict[str, Any] | None,
    account_as_of: str | None,
    now: float,
) -> dict[str, Any]:
    """Advance a comparison only after checking the old one for a reciprocal change.

    A count can arrive hours before its cost and price. Elapsed time, another account
    read and re-fetching the same old quote cannot establish the new share unit.
    """
    price = finite((quote or {}).get("price"))
    quoted = _stamp((quote or {}).get("as_of"))
    current = 0 < quoted <= now + 5 and quoted >= before.get("mark_at", 0)
    if held["shares"] != before["shares"]:
        if before.get("next_shares") != held["shares"]:
            return before | {"next_shares": held["shares"], "since": now, "pending_price": price}
        if not (
            current
            and price
            and price > 0
            and quoted >= before["since"] + 300
            and price != before.get("pending_price", before.get("price"))
        ):
            return before
        return {
            "id": before["id"],
            "epoch": before["epoch"],
            "shares": held["shares"],
            "price": price,
            "cost_basis": held.get("cost_basis"),
            "mark_at": quoted,
        }

    base = before
    if "next_shares" in before:
        base = {k: v for k, v in before.items() if k not in ("next_shares", "since", "pending_price")}
    if not current or not price or price <= 0:
        return base
    last = finite(base.get("price"))
    if last and last > 0 and max(price, last) / min(price, last) >= 1.225:
        # A gap large enough to match the 1.25 quantity threshold (with rounding)
        # may be the first side of a split. Wait for a later, matching position
        # and market reading before accepting it as ordinary price movement.
        if "gap_since" not in base:
            return base | {"gap_since": now}
        confirmed = base["gap_since"] + 300
        broker_price = finite(held.get("price"))
        if (
            min(quoted, _stamp(account_as_of)) < confirmed
            or not broker_price
            or abs(broker_price / price - 1) > 0.015
        ):
            return base
    if "gap_since" in base:
        base = {k: v for k, v in base.items() if k != "gap_since"}
    # Record material price moves across restarts without writing every streamed tick.
    if last and last > 0 and abs(price / last - 1) < 0.005:
        return base
    return base | {"price": price, "mark_at": quoted}
