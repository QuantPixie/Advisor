"""Local evidence of a change in share units. Never convert an order or infer a fill."""

from __future__ import annotations

from typing import Any

from ..util import finite


def reciprocal(before: dict[str, Any], after: dict[str, Any], price: float | None) -> bool:
    """A substantial quantity change and the opposite change in unit cost or quote.

    Compare *total* cost to tolerate rounding of the per-share amount. A trade
    normally changes total cost. Price alone, including a real crash, never
    disables a stop. The quote comparison also covers brokers reporting cost late.
    """
    old, new = finite(before.get("shares")), finite(after.get("shares"))
    if not old or not new or min(old, new) <= 0 or max(old, new) / min(old, new) < 1.15:
        return False
    for field, reading, tolerance in (
        ("cost_basis", after.get("cost_basis"), 0.015),
        ("price", price, 0.06),
    ):
        was, now = finite(before.get(field)), finite(reading)
        if was and now and min(was, now) > 0 and abs(new * now / (old * was) - 1) <= tolerance:
            return True
    return False
