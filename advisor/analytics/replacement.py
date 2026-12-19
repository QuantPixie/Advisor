"""Long calls compared with 100 shares, for research only. Never a ticket or a sizing input."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from ..tuning import DEFAULTS
from ..util import finite, is_market_open, market_day, parse_iso

MIN_DAYS = 365
MIN_DELTA = 0.80
# Compare different horizons without counting a long series of similar monthly expiries as alternatives.
HORIZONS = (365, 548, 913)
LOT = 100


def account_metrics(
    *,
    paid: float,
    equivalent: float,
    strike: float,
    spot: float,
    shares: float | None,
    account: dict | None,
    max_order_pct: float | None,
    policy: dict = DEFAULTS,
) -> dict:
    """Reprice a candidate's account exposure when checking the current account before publication."""
    account = account or {}
    equity, power, level = (
        finite(account.get(k)) for k in ("equity", "options_buying_power", "options_level")
    )

    def weight(amount: float) -> float | None:
        return round(amount / equity * 100, 2) if equity and equity > 0 else None

    exposure = equivalent * spot
    return {
        "premium_pct_equity": weight(paid),
        "delta_pct_equity": weight(exposure),
        "after_replacing_100_pct_equity": weight((shares - LOT) * spot + exposure)
        if shares is not None and shares >= LOT
        else None,
        "shares_plus_call_pct_equity": weight(shares * spot + exposure) if shares is not None else None,
        "account_checks": {
            "level": level >= 2 if level is not None else None,
            "premium_funded": paid <= power if power is not None else None,
            "within_order_cap": max(strike * LOT, paid) <= equity * max_order_pct / 100
            if equity and max_order_pct is not None
            else None,
        },
    }


def compare(
    rows: list[dict],
    *,
    symbol: str,
    spot: float,
    now: datetime,
    account: dict | None,
    shares: float | None,
    max_order_pct: float | None,
    policy: dict = DEFAULTS,
) -> dict[str, Any]:
    today = market_day(now)
    reasons: Counter[str] = Counter()
    choices = []

    def pnl(at: float, strike: float, ask: float) -> dict:
        at = round(at, 2)
        return {
            "stock_price": at,
            "shares_pl": round(LOT * (at - spot), 2),
            "call_pl": round(LOT * (max(at - strike, 0) - ask), 2),
        }

    for row in rows:
        if row.get("kind") != "call":
            continue
        meta = row.get("plan_quote") or {}
        try:
            days = (date.fromisoformat(row["expiry"]) - today).days
        except (KeyError, TypeError, ValueError):
            reasons["missing_expiry"] += 1
            continue
        k, bid, ask, delta = (finite(row.get(key)) for key in ("strike", "bid", "ask", "delta"))
        if days < policy["replacement_min_days"] or not k or not 0 < k < spot:
            reasons["not_long_itm"] += 1
            continue
        if meta.get("standard") is not True or meta.get("underlying") != symbol:
            reasons["unverified_terms"] += 1
            continue
        if delta is None or not policy["replacement_min_delta"] <= delta <= 1:
            reasons["missing_or_low_delta"] += 1
            continue
        intrinsic = spot - k
        if not bid or not ask or not 0 < bid <= ask < spot or ask < intrinsic:
            reasons["inconsistent_book"] += 1
            continue
        mid = (ask + bid) / 2
        if (ask - bid) / mid > 0.08:
            reasons["wide_spread"] += 1
            continue
        stamp = meta.get("quote_at")
        try:
            age = now - parse_iso(stamp)
        except (ValueError, AttributeError, TypeError):
            age = None
        if age is not None and not timedelta(0) <= age <= (
            timedelta(minutes=30) if is_market_open(now) else timedelta(days=4)
        ):
            reasons["old_quote"] += 1
            continue
        paid, equivalent = LOT * ask, LOT * delta

        choices.append(
            {
                "contract": row["symbol"],
                "expiry": row["expiry"],
                "days": days,
                "strike": k,
                "bid": bid,
                "ask": ask,
                "quote_at": stamp if age is not None else None,
                "feed": meta.get("quote_feed"),
                "delta": delta,
                "iv_pct": round(row["iv"] * 100, 2) if finite(row.get("iv")) else None,
                "open_interest": row.get("open_interest"),
                "volume": row.get("volume"),
                "spread_dollars": round(LOT * (ask - bid), 2),
                "premium_max_loss": round(paid, 2),
                "intrinsic_per_share": round(intrinsic, 2),
                "time_value": round(LOT * (ask - intrinsic), 2),
                "cash_retained_vs_100": round(LOT * spot - paid, 2),
                "exercise_cash": round(k * LOT, 2),
                "expiry_breakeven": round(k + ask, 2),
                "delta_shares": round(equivalent, 2),
                "local_leverage": round(delta * spot / ask, 2),
                **account_metrics(
                    paid=paid,
                    equivalent=equivalent,
                    strike=k,
                    spot=spot,
                    shares=shares,
                    account=account,
                    max_order_pct=max_order_pct,
                ),
                "expiry_cases": [
                    pnl(at, k, ask) for at in (min(k * 0.8, spot * 0.5), k, spot, k + ask, spot * 1.5)
                ],
            }
        )
    best = {}
    for candidate in choices:
        horizons = tuple(policy[f"replacement_{key}_days"] for key in ("near", "middle", "far"))
        bucket = min(horizons, key=lambda d: abs(candidate["days"] - d))
        # Match the horizon and a stock-like delta; prefer a tighter market at like terms.
        rank = (
            not bool(candidate["quote_at"]) or candidate["feed"] in (None, "indicative"),
            abs(candidate["days"] - bucket),
            abs(candidate["delta"] - 0.85),
            candidate["spread_dollars"],
            candidate["contract"],
        )
        if bucket not in best or rank < best[bucket][0]:
            best[bucket] = (rank, candidate)
    return {
        "status": "available" if choices else "no_match",
        "spot": spot,
        "calls_read": sum(row.get("kind") == "call" for row in rows),
        "qualified": len(choices),
        "excluded": dict(reasons),
        "candidates": [best[key][1] for key in sorted(best)],
        "all_qualified": {c["contract"]: c for c in choices},
    }


def review(
    choice: str,
    *,
    candidate: dict | None,
    basis: str,
    whole_tranche: bool,
    stance: str,
    spot: float | None,
    quote: dict,
    now: datetime,
    free_shares: float | None,
    has_options: bool,
    settling: bool,
    options_known: bool,
    accounts_current: bool,
    account_as_of: str | None,
    orders_clear: bool,
    complete: bool,
    live: bool,
    cap_pct: float,
    budget_pct: float,
) -> dict:
    """Qualify a research preference against the actual account, post-guardrail plan and quote."""

    def recent(stamp: str | None, window: timedelta) -> bool:
        if not stamp:
            return False
        try:
            return timedelta(0) <= now - parse_iso(stamp) <= window
        except (TypeError, ValueError, AttributeError):
            return False

    checks = {}
    generic = choice in ("shares", "wait", "compare", "")
    if candidate:
        swapping = basis == "existing_shares"
        weight = candidate["after_replacing_100_pct_equity" if swapping else "shares_plus_call_pct_equity"]
        close_enough = timedelta(minutes=30) if is_market_open(now) else timedelta(days=4)
        price = finite(quote.get("price"))
        checks = {
            "lot_or_stance": ((free_shares or 0) >= LOT and stance in ("hold", "buy", "accumulate"))
            if swapping
            else whole_tranche and stance in ("buy", "accumulate"),
            "other_options_or_orders": not has_options and not settling and options_known and orders_clear,
            "account": accounts_current
            and recent(account_as_of, timedelta(minutes=15))
            and all(v is True for v in candidate["account_checks"].values()),
            "quotes": complete
            and live
            and candidate["feed"] not in (None, "indicative")
            and recent(candidate["quote_at"], close_enough)
            and price is not None
            and round(price, 2) == spot
            and recent(quote.get("as_of"), close_enough),
            "exposure": weight is not None and weight <= cap_pct,
            "risk_budget": candidate["premium_pct_equity"] is not None
            and candidate["premium_pct_equity"] <= budget_pct,
        }
    elif not generic:
        checks["unknown_contract"] = False
    failures = [k for k, v in checks.items() if not v]
    return {
        "preferred": (choice or None) if not failures else None,
        "whole_tranche": bool(whole_tranche),
        "conditional_only": bool(failures),
        "basis": basis if candidate else None,
        "limitations": failures,
    }
