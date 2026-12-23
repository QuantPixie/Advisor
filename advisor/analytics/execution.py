"""Read-only monthly review of retained triggers and the account's stock receipts."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from ..util import MARKET_TZ, finite, market_day, parse_iso


def bounds(month: str) -> tuple[datetime, datetime]:
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=MARKET_TZ)
    return start, (start + timedelta(days=32)).replace(day=1)


def _basis(row: dict) -> dict:
    """The original draft is not a trigger-time position. Leave unrecorded quantities unknown."""
    plan, ticket = row["analysis"] or {}, row["ticket"] or {}
    later = plan.get("later") or {}
    kind = {"s": "stop", "b": "buy", "t": "target", "r": "sell"}[row["step_id"][0]]
    entries = plan.get("entries") or []
    lines = [*entries, plan.get("stop"), *plan.get("targets", [])]
    for key in ("entries", "targets", "sells", "stops"):
        lines.extend(later.get(key, []))
    step = next((r for r in lines if r and r["id"] == row["step_id"]), {})
    qty = finite(row.get("trigger_qty"))
    event = row.get("event_ref")
    after = (step.get("after") or []) if step.get("price") is None else []
    return dict(
        kind=kind,
        events=[event] if event else after,
        multiplier=row.get("plan_multiplier"),
        lots=row.get("plan_lots"),
        price=finite(step.get("price")),
        shares=qty,
        stop=finite(ticket.get("stop_loss")) if kind == "buy" and qty else None,
        target=finite(ticket.get("take_profit")) if kind == "buy" and qty else None,
    )


def _classify(row: dict, complete: bool, elapsed: bool) -> str:
    orders = row["receipts"]
    if row["split_at"] or row.get("ambiguous") or row.get("missing_ref") or row["blocked"]:
        return "unknown"
    if not orders:
        if not elapsed:
            return "waiting"
        return "idle" if complete and row["status"] != "done" else "unknown"
    if any(r["status"] in ("rejected", "failed") for r in orders):
        return "rejected"
    if any(
        r["status"]
        not in ("submitted", "canceled", "expired", "filled", "unfilled", "partially_filled", "replaced")
        for r in orders
    ):
        return "unknown"
    # A canceled remainder is not a second trade, and an unanswered lookup cannot prove cancellation.
    active = [r for r in orders if r["executed"] != 0]
    if not active:
        return "unfilled"
    if any(r["executed"] is None for r in active):
        return "unknown"
    buying = row["kind"] == "buy"
    if any(r["side"] != ("buy" if buying else "sell") for r in active):
        return "changed"
    qty = sum(r["executed"] for r in active)
    row["filled"] = qty
    fills = [f for r in active for f in r["fills"]]
    price = row["price"]
    if price and sum(f["shares"] for f in fills) == qty:
        difference = sum((price - f["price"]) * f["shares"] for f in fills)
        row["difference"] = round(difference * (1 if buying else -1), 2)
    if any(r["partial"] for r in active) and (len(active) == 1 or not row["shares"] or qty < row["shares"]):
        return "partial"
    if all(r["linked"] and r["executed"] == r["qty"] for r in active):
        return "followed"
    if any(r["replaced"] for r in active):
        return "changed"
    if row["kind"] == "stop" and any(r["stop"] and r["stop"] != price for r in active):
        return "changed"
    if buying and any(row[k] and r[k] and row[k] != r[k] for r in active for k in ("stop", "target")):
        return "changed"
    if not row["shares"]:
        return "unknown"
    if abs(qty - row["shares"]) > row["shares"] * 0.1:
        return "changed"
    if price and row["kind"] != "stop":
        for order in active:
            prices = [f["price"] for f in order["fills"]]
            if sum(f["shares"] for f in order["fills"]) < order["executed"]:
                prices.append(order["limit"])
            if None in prices:
                return "unknown"
            if any(p > price if buying else p < price for p in prices):
                return "changed"
    return "followed"


def _settled(order: dict, receipt: dict, cutoff: str, now: datetime) -> None:
    """Keep local submission, terminal status and actual fills distinct."""
    actual = sum(f["shares"] for f in receipt["fills"])
    wanted = receipt["qty"]
    terminal = order.get("terminal")
    standing = order.get("standing_status")
    executed = finite(order.get("executed"))
    if receipt["status"] == "submitted":
        if terminal:
            receipt["status"] = terminal
        elif standing in ("failed", "unknown", "unfilled", "replaced"):
            receipt["status"] = standing
    if receipt["status"] == "unfilled":
        executed = 0
    if executed:
        stamp = order.get("filled_at")
        when = parse_iso(stamp) if stamp else now
        if not parse_iso(order["created_at"]) <= when <= now or market_day(when).isoformat() > cutoff:
            executed = None
    if executed is None and actual:
        executed = actual
    if executed is not None and (not wanted or not actual <= executed <= wanted):
        receipt["status"] = "unknown"
        executed = None
    receipt["executed"] = executed
    receipt["partial"] = bool(executed and wanted and executed < wanted)


def monthly(
    month: str,
    now: datetime,
    triggers: list[dict],
    orders: list[dict],
    fills: list[dict],
    days: dict[str, set[str]],
    connected: bool,
) -> dict:
    """Attribute once, across month boundaries. Overlapping windows alone prove no link."""
    sessions = sorted(days.get("SPY", set()))
    today = market_day(now).isoformat()
    rows = []
    by_symbol = defaultdict(list)
    for trigger in triggers:
        trigger_day = market_day(parse_iso(trigger["due_at"]))
        start = trigger_day.isoformat()
        cutoff = (trigger_day + timedelta(days=7)).isoformat()
        window = [d for d in sessions if start < d <= cutoff][:3]
        end = window[-1] if len(window) == 3 else None
        complete = bool(connected and end and set(window) <= days.get(trigger["symbol"], set()))
        row = {
            key: trigger[key]
            for key in ("symbol", "advisory_id", "step_id", "status", "due_at", "split_at", "done_by")
        }
        row.update(
            _basis(trigger),
            receipts=[],
            start=start,
            end=end,
            cutoff=end or cutoff,
            complete=complete,
            blocked=bool(trigger.get("blocked")),
        )
        rows.append(row)
        by_symbol[row["symbol"]].append(row)
    by_order = defaultdict(list)
    for f in fills:
        if f.get("order_id") and (finite(f.get("price")) or 0) > 0 and (finite(f.get("shares")) or 0) > 0:
            by_order[(f["symbol"], str(f["order_id"]), f["side"])].append(f)
    outside = []
    for order in orders:
        symbol, request = order["symbol"], order["request"]
        side = request.get("side")
        if side not in ("buy", "sell") or request.get("symbol") != symbol or request.get("legs"):
            continue
        at = parse_iso(order["created_at"])
        day = market_day(at).isoformat()
        linked = order.get("origin") is not None
        candidates = []
        for row in by_symbol[symbol]:
            exact = bool(row["done_by"] and row["done_by"] == order["client_order_id"])
            same = linked and row["advisory_id"] == order["origin"]
            ref = f"{order.get('linked')}.{order.get('branch')}"
            event = same and ref in row["events"]
            direct = exact or (same and (row["step_id"] == order["linked"] or event))
            # Older records can lack a branch. Show a possible receipt without claiming a match.
            possible = (
                same
                and str(order.get("linked")).startswith("c")
                and not row["events"]
                and row["kind"] in ("buy", "sell")
                and row["price"] is None
            )
            if linked and not direct and not possible:
                continue
            if not linked and not direct and order["created_at"] < row["due_at"]:
                continue
            if day > row["cutoff"]:
                continue
            if exact:
                candidates = [row]
                break
            if linked and row["done_by"]:
                continue
            if linked and at < parse_iso(row["due_at"]) - timedelta(minutes=10):
                continue
            if possible:
                row["missing_ref"] = True
            candidates.append(row)
        receipt = dict(
            id=order["id"],
            at=order["created_at"],
            symbol=symbol,
            side=side,
            status=order["status"],
            qty=finite(request.get("qty")),
            limit=finite(request.get("limit_price")),
            linked=linked,
            replaced=bool(request.get("replaces")),
            stop=finite(request.get("stop_price") or (request.get("stop_loss") or {}).get("stop_price")),
            target=finite((request.get("take_profit") or {}).get("limit_price")),
            broker_order_id=order["broker_order_id"],
            fills=[],
        )
        if not candidates:
            if not linked and day.startswith(month):
                outside.append(receipt)
            continue
        if len(candidates) > 1:
            for candidate in candidates:
                candidate["ambiguous"] = True
        row = candidates[-1]
        for f in by_order[(symbol, str(order["broker_order_id"]), side)]:
            if not order["broker_order_id"] or not f.get("at"):
                continue
            when = parse_iso(f["at"])
            if at <= when <= now and market_day(when).isoformat() <= row["cutoff"]:
                receipt["fills"].append(
                    dict(at=f["at"], shares=finite(f["shares"]), price=finite(f["price"]))
                )
        _settled(order, receipt, row["cutoff"], now)
        for candidate in candidates:
            candidate["receipts"].append(receipt)
    result = []
    for row in rows:
        if row["start"].startswith(month):
            elapsed = today > row.pop("cutoff")
            row["result"] = _classify(row, row.pop("complete"), elapsed)
            row.pop("done_by")
            result.append(row)
    return dict(month=month, triggers=result, outside=outside, connected=connected)
