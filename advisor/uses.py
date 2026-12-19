"""Option orders sent for a step of a plan, and what stands for that step while they last.

A step of a plan is one order. Where the reader chose to carry a step out with its counterpart in
options (``plan.WAYS``: a put sold at a tranche's price, a call bought in place of its shares, a
call sold at a target, protection for the holding), the order sent for it is written down with the
step it was sent for (``orders.step_kind`` and ``step_price``, in the very row that is flushed to
disk before the request leaves). It stands for that step for as long as it may still do what the
step would have done: while nobody knows what became of it, through the day it works at the broker
(an option order is good for its day), and while the account holds what it opened. After that it
is over, the step is its own again, and the reader is told (``Planner._uses``).

For a tranche this matters twice over. A put sold at its price and a limit buy there are two ways
of waiting for one thing, and so are a call and the shares it is bought in place of: with both in
place the reader buys two tranches where the plan has one. So while an option order stands for a
tranche - or one is confirmed for it in advance - nothing in shares is confirmed for it, sent for
it, or reported due; and while an order in shares is confirmed for it or rests at the broker,
nothing in options is. ``standing_for`` and ``in_shares`` are the one answer to "what is in place
for this step", and the planner and the desk both ask them.

Which order stands for which step is said by what was sent from here for that step, never guessed
from a strike: a put the reader sold at their broker is theirs, and nothing here speaks for it.
Nothing here places or cancels an order.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .analytics.plan import OPTION_STEP
from .util import MARKET_TZ, finite, parse_iso

# An order confirmed in advance that holds its step: on file, on its way, or of a fate nobody knows.
HOLDING = ("armed", "firing", "unknown", "awaiting_approval")
# An order sent whose fate at the broker is not known: it may be there.
UNRESOLVED = ("pending", "unknown", "awaiting_approval")
NEAR = 0.005  # two prices of a plan are the same price within half a cent


def same_step(step: dict[str, Any], kind: str | None, price: float | None) -> bool:
    """Whether ``step`` is the step of that kind at that price: what makes a step of one plan the
    same step in the next (``plan.same``). The holding as a whole (``position``) has no price."""
    if kind == "position":
        return step.get("id") == "position" or step.get("kind") == "position"
    level = step.get("price")
    return step.get("kind") == kind and level is not None and price is not None and abs(level - price) < NEAR


def state(row: dict[str, Any], held: list[dict[str, Any]], *, today: date, readable: bool) -> str | None:
    """Where an option order sent for a step stands: ``unresolved`` (nobody knows whether it is at
    the broker), ``working`` (at the broker, for its day), ``held`` (the account holds what it
    opened) - or None once it stands for its step no longer.

    ``held`` are the stock's options as the account last listed them, and ``readable`` whether the
    account could be read at all: where it could not, nothing is taken to have ended. An order
    that was turned down placed nothing. One that was sent is good for its day: once that day is
    out and the account does not hold what it would have opened, it never filled. What was held
    and is gone - expired, assigned, exercised or closed - is over as well.
    """
    if row["status"] in UNRESOLVED:
        return "unresolved"
    if row["status"] != "submitted":
        return None
    leg = row["request"]["legs"][0]  # the leg that opens what the use is
    if not readable:
        return "held" if row.get("held_at") else "working"
    if leg["expiry"] < today.isoformat():
        return None
    sign = -1 if leg["side"] == "sell" else 1
    if any(option["contract"] == leg["contract"] and option["contracts"] * sign > 0 for option in held):
        return "held"
    if row.get("held_at"):
        return None
    sent = parse_iso(row["created_at"]).astimezone(MARKET_TZ).date()
    return "working" if sent >= today else None


def expiry_activity(row: dict, events: list[dict], today: date) -> str | None:
    """Only describe a matching contract activity. This cannot prove a particular order filled.

    The expiry feed reports expiration/exercise for longs and assignment for shorts. A
    different quantity, a spread, an early event or more than one explanation is ambiguous.
    """
    request = row["request"]
    if len(request["legs"]) != 1:
        return None
    leg = request["legs"][0]
    count = finite(request["qty"])
    if not count or count <= 0 or count != int(count) or not isinstance(events, list):
        return None
    allowed = {"sell": {"assigned"}, "buy": {"expired", "exercised"}}.get(leg["side"], set())
    kinds, total = set(), 0.0
    for event in events:
        if not isinstance(event, dict):
            return None
        if (
            event.get("expiry") != leg["expiry"]
            or event.get("option") != leg["kind"]
            or finite(event.get("strike")) != finite(leg["strike"])
        ):
            continue
        quantity = finite(event.get("contracts"))
        try:
            when = date.fromisoformat(str(event.get("on"))[:10])
        except ValueError:
            return None
        if (
            not leg["expiry"] <= when.isoformat() <= today.isoformat()
            or event.get("kind") not in allowed
            or not quantity
            or quantity <= 0
            or quantity != int(quantity)
        ):
            return None
        kinds.add(event["kind"])
        total += quantity
    return next(iter(kinds)) if len(kinds) == 1 and total == count else None


def said(row: dict[str, Any], where: str | None) -> dict[str, Any]:
    """An option order sent for a step, as the plan shows it: the use, the contract, and where it stands."""
    request = row["request"]
    leg = request["legs"][0]
    return {
        "state": where,
        "use": request["use"],
        "step_kind": row["step_kind"],
        "step_price": row["step_price"],
        "client_order_id": row["client_order_id"],
        "contracts": int(float(request["qty"])),
        **{key: leg[key] for key in ("contract", "side", "kind", "strike", "expiry")},
    }


def in_force(
    store: Any,
    symbol: str,
    *,
    account: dict[str, Any] | None,
    held: list[dict[str, Any]],
    today: date,
) -> list[dict[str, Any]]:
    """The option orders sent for steps of this stock's plans that still stand for their step, each
    as ``said`` gives it. ``account`` and ``held`` are the account and the stock's options as
    whoever asks read them: the planner as last read, the desk at that instant. Only for the
    account they were sent to: another account's are not this one's to count."""
    live = []
    for row in store.option_uses(symbol):
        if account is not None and row["account_id"] != account.get("id"):
            continue
        where = state(row, held, today=today, readable=account is not None)
        if where is not None:
            live.append(said(row, where))
    return live


def standing_for(
    step: dict[str, Any],
    *,
    uses: list[dict[str, Any]],
    standing: list[dict[str, Any]],
    advisory_id: int,
) -> dict[str, Any] | None:
    """What stands for a step in options, or None: an option order confirmed in advance for it under
    the plan in force (``state``: ``armed``, or ``unresolved`` once it is on its way or of unknown
    fate), or one sent for it that is still in force (``uses``, as ``in_force`` gives them).

    ``step`` is a step of the plan in force (its ``id``, ``kind`` and ``price``), or the holding:
    ``{"id": "position", "kind": "position"}``.
    """
    filed = f"{OPTION_STEP}{step['id']}"
    for row in standing:
        if row["advisory_id"] == advisory_id and row["step_id"] == filed and row["status"] in HOLDING:
            ticket = row["ticket"]
            return {
                "state": "armed" if row["status"] == "armed" else "unresolved",
                "use": row["branch"],
                "standing_id": row["id"],
                "contract": ticket["legs"][0]["contract"],
                "side": ticket["legs"][0]["side"],
                "contracts": ticket["contracts"],
                "expiry": ticket.get("expiry"),
            }
    return next(
        (use for use in uses if same_step(step, use["step_kind"], use["step_price"])),
        None,
    )


def in_shares(step_id: str, *, standing: list[dict[str, Any]], advisory_id: int) -> dict[str, Any] | None:
    """The order in shares confirmed in advance for a step's own price under the plan in force that
    still holds the step - on file, on its way, or of unknown fate - or None."""
    return next(
        (
            row
            for row in standing
            if (row["advisory_id"], row["step_id"], row["branch"]) == (advisory_id, step_id, "due")
            and row["status"] in HOLDING
        ),
        None,
    )
