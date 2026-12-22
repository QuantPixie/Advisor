"""Observed-quote counterfactuals per share. No result changes the live plan."""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import mean
from typing import Any

from ..util import MARKET_OPEN, MARKET_TZ, finite, market_day, parse_iso

WINDOWS = {"m1": 1, "m5": 5, "m30": 30}
GRACE = timedelta(seconds=45)
MAX_BOOK_AGE = timedelta(seconds=20)
COST_BPS = 5  # a disclosed sensitivity assumption per side, independent of spread


def expected_open(start: datetime) -> datetime:
    day = market_day(start) + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, MARKET_OPEN, MARKET_TZ)


def moment(value: object) -> datetime | None:
    try:
        return parse_iso(value) if isinstance(value, str) else None
    except ValueError:
        return None


def reading(quote: dict[str, Any], observed: datetime) -> dict[str, Any]:
    price, bid, ask = (finite(quote.get(field)) for field in ("price", "bid", "ask"))
    stamp = moment(quote.get("quote_at"))
    traded = moment(quote.get("as_of"))
    if not (bid and ask and 0 < bid < ask and stamp and timedelta(0) <= observed - stamp <= MAX_BOOK_AGE):
        bid = ask = None
    if not (price and price > 0 and traded and timedelta(0) <= observed - traded <= MAX_BOOK_AGE):
        price = None
    return {
        "price": price,
        "bid": bid,
        "ask": ask,
        "as_of": quote.get("as_of"),
        "quote_at": quote.get("quote_at"),
        "feed": quote.get("quote_feed"),
    }


def at_horizon(
    start: datetime, observed: datetime, market_open: bool, *, next_open: datetime | None = None
) -> list[str]:
    labels = [
        label
        for label, minutes in WINDOWS.items()
        if (elapsed := observed - start) >= timedelta(minutes=minutes)
        and elapsed <= timedelta(minutes=minutes) + GRACE
    ]
    opens = next_open or expected_open(start)
    if market_open and opens <= observed <= opens + timedelta(minutes=5):
        labels.append("next")
    return labels


def _bid(row: dict[str, Any] | None) -> float | None:
    return finite((row or {}).get("bid"))


def _ask(row: dict[str, Any] | None) -> float | None:
    return finite((row or {}).get("ask"))


def _sell(price: float) -> float:
    return price * (1 - COST_BPS / 10_000)


def _buy(price: float) -> float:
    return price * (1 + COST_BPS / 10_000)


def _returns(values: dict[str, float | None], base: float | None) -> dict[str, float | None]:
    return {
        name: round(100 * (value / base - 1), 4) if value is not None and base else None
        for name, value in values.items()
    }


def _observed_before(row: dict[str, Any] | None, at: datetime) -> dict[str, Any] | None:
    seen = moment((row or {}).get("seen_at"))
    return row if seen and seen <= at else None


def _after_minute(mark: dict[str, Any] | None, level: float | None, hold: float) -> float | None:
    """Recheck a stop once at the minute mark. An opportunity without a stop models a timed sale."""
    bid = _bid(mark)
    if not bid:
        return None
    if level is None:
        return _sell(bid)
    price = finite(mark.get("price")) if mark else None
    if not price or price <= 0:
        return None
    if max(price, bid) <= level:
        return _sell(bid)
    return hold if min(price, bid) > level else None


def outcomes(
    evidence: dict[str, Any], marks: dict[str, dict[str, Any]], *, start_at: datetime, now: datetime
) -> dict[str, dict[str, Any]]:
    start = evidence.get("market") or {}
    base = _bid(start)
    immediate = _sell(base) if base else None
    put = evidence.get("put") or {}
    premium = _ask(put)
    level = finite(evidence.get("level"))
    result = {}
    for label in (*WINDOWS, "next"):
        target = marks.get(label)
        at = moment((target or {}).get("seen_at"))
        hold = _bid(target)
        if not at or not hold:
            opens = moment(marks.get("next_schedule", {}).get("open_at")) or expected_open(start_at)
            deadline = (
                opens + timedelta(minutes=5)
                if label == "next"
                else start_at + timedelta(minutes=WINDOWS[label]) + GRACE
            )
            result[label] = {"status": "pending" if now <= deadline else "missing", "returns_pct": {}}
            continue
        recovered = _observed_before(marks.get("recovered"), at)
        rebound = _ask(recovered)
        minute = _observed_before(marks.get("m1"), at)
        event = _bid(_observed_before(marks.get("event_confirmed"), at))
        advised = _bid(_observed_before(marks.get("due"), at))
        pre = _bid(evidence.get("pre_market"))
        put_mark = (target or {}).get("put") or {}
        put_bid = _bid(put_mark) if put_mark.get("contract") == put.get("contract") else None
        values = {
            "hold": hold,
            "ai_plan": _sell(advised) if advised else None,
            "stop_now": immediate,
            "wait_one_minute": _after_minute(minute, level, hold),
            "wait_event": _sell(event) if event else None,
            "reduce_half_before": (_sell(pre) + hold) / 2 if pre else None,
            "protect_put": hold + _sell(put_bid) - _buy(premium) if put_bid and premium else None,
            "stop_reenter": hold + immediate - _buy(rebound) if immediate is not None and rebound else None,
        }
        result[label] = {
            "status": "observed",
            "returns_pct": _returns(values, base),
            # Keep the original difference: two displayed returns can round to the same value.
            "excess_pct": {
                name: 100 * (value - hold) / base
                for name, value in values.items()
                if value is not None and base
            },
            "trigger_to_bid_bps": round((base / level - 1) * 10_000, 2) if base and level else None,
            "stop_underperformed_hold": immediate < hold if immediate is not None else None,
            "hold_underperformed_stop": hold < immediate if immediate is not None else None,
        }
    return result


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Match every policy to hold on the same episode and horizon."""
    comparisons: dict[str, dict[str, list[float]]] = {}
    tails: dict[str, dict[str, list[float]]] = {}
    source_counts: dict[str, dict[str, Any]] = {}
    stop_errors: dict[str, dict[str, int]] = {}
    sources_seen: set[tuple[str, str, str]] = set()
    for row in rows:
        for label, horizon in row["outcomes"].items():
            if row["kind"] == "stop" and horizon.get("stop_underperformed_hold") is not None:
                counts = stop_errors.setdefault(label, {"n": 0, "missed_exit": 0, "premature_exit": 0})
                counts["n"] += 1
                counts["missed_exit"] += bool(horizon["hold_underperformed_stop"])
                counts["premature_exit"] += bool(horizon["stop_underperformed_hold"])
            returns = horizon["returns_pct"]
            hold = returns.get("hold")
            if hold is None:
                continue
            for method, value in returns.items():
                if method != "hold" and value is not None:
                    comparisons.setdefault(label, {}).setdefault(method, []).append(
                        horizon.get("excess_pct", {}).get(method, value - hold)
                    )
                    tails.setdefault(label, {}).setdefault(method, []).append(value)
        if row["kind"] == "opportunity":
            fact = row["evidence"].get("trigger_fact") or {}
            if not fact:
                continue
            source = str(fact.get("origin") or fact.get("publisher") or fact.get("source") or "unknown")
            bucket = source_counts.setdefault(
                source, {"signals": 0, "duplicates": 0, "observed": 0, "without_recovery": 0}
            )
            bucket["signals"] += 1
            fact_key = fact.get("fact_key") or fact.get("prior_news_id") or fact.get("news_id")
            key = source, row["symbol"], str(fact_key)
            bucket["duplicates"] += key in sources_seen or fact.get("relation") == "restatement"
            sources_seen.add(key)
            if row["outcomes"]["m30"]["status"] == "observed":
                bucket["observed"] += 1
                recovered = moment((row["marks"].get("recovered") or {}).get("seen_at"))
                observed = moment((row["marks"].get("m30") or {}).get("seen_at"))
                bucket["without_recovery"] += not (observed and recovered and recovered <= observed)
    return {
        "matched": {
            horizon: {
                policy: {
                    "n": len(values),
                    "mean_excess_pct": round(mean(values), 4),
                    "positive": sum(value > 0 for value in values),
                    "worst_return_pct": min(tails[horizon][policy]),
                    "tail_mean_pct": round(
                        mean(sorted(tails[horizon][policy])[: max(1, (len(values) + 19) // 20)]),
                        4,
                    ),
                }
                for policy, values in policies.items()
            }
            for horizon, policies in comparisons.items()
        },
        "sources": source_counts,
        "stop_regret": stop_errors,
    }
