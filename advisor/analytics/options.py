"""What the option market is pricing: implied move, skew, positioning and unusual activity."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date
from typing import Any

from ..tuning import DEFAULTS
from ..util import finite, rounded

MIN_FRONT_DAYS = 5  # nearer expiries are dominated by pin and gamma noise
UNUSUAL_MIN_VOLUME = 500
STRIKES_SHOWN = 21
GRID_DAYS = (14, 30, 45)  # about how far out the expiries a planner is shown strike by strike lie
GRID_MONEYNESS = (0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15, 1.2)  # and the strikes, as shares of the price
GRID_COLUMNS = ("strike", "put_bid", "put_ask", "put_delta", "call_bid", "call_ask", "call_delta", "iv_pct")


def _mid(contract: dict[str, Any]) -> float | None:
    bid, ask = contract.get("bid"), contract.get("ask")
    return (bid + ask) / 2 if bid and ask and ask >= bid else contract.get("last")


def _by_delta(contracts: list[dict[str, Any]], target: float) -> dict[str, Any] | None:
    priced = [contract for contract in contracts if contract.get("delta") is not None and contract.get("iv")]
    return min(priced, key=lambda contract: abs(contract["delta"] - target), default=None)


def _expiry_summary(expiry: str, contracts: list[dict[str, Any]], spot: float, today: date) -> dict | None:
    days = (date.fromisoformat(expiry) - today).days
    calls = {c["strike"]: c for c in contracts if c["kind"] == "call" and c.get("iv")}
    puts = {c["strike"]: c for c in contracts if c["kind"] == "put" and c.get("iv")}
    shared = calls.keys() & puts.keys()
    if days < 1 or not shared:
        return None
    strike = min(shared, key=lambda value: abs(value - spot))
    atm_iv = (calls[strike]["iv"] + puts[strike]["iv"]) / 2
    return {
        "expiry": expiry,
        "days": days,
        "atm_iv_pct": atm_iv * 100,
        "move_pct": atm_iv * math.sqrt(days / 365) * 100,
    }


def _thirty_day_iv(expiries: list[dict[str, Any]]) -> float | None:
    """Interpolate total variance to a constant 30-day maturity."""
    usable = [entry for entry in expiries if entry["days"] >= MIN_FRONT_DAYS] or expiries
    below = [entry for entry in usable if entry["days"] <= 30]
    above = [entry for entry in usable if entry["days"] > 30]
    if not below or not above:
        return min(usable, key=lambda entry: abs(entry["days"] - 30))["atm_iv_pct"] if usable else None
    near, far = below[-1], above[0]
    near_variance = (near["atm_iv_pct"] / 100) ** 2 * near["days"]
    far_variance = (far["atm_iv_pct"] / 100) ** 2 * far["days"]
    weight = (30 - near["days"]) / (far["days"] - near["days"])
    return math.sqrt((near_variance + weight * (far_variance - near_variance)) / 30) * 100


def term(contracts: list[dict[str, Any]], spot: float, today: date) -> list[dict[str, Any]]:
    """The at-the-money implied volatility of every expiry the chain lists, nearest first: what the
    market charges for each stretch of time, which is where an event's premium is read off
    (``valuation.event_premium``). The same figures ``options_metrics`` shows the first of."""
    by_expiry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for contract in contracts:
        by_expiry[contract["expiry"]].append(contract)
    return [
        summary
        for expiry in sorted(by_expiry)
        if (summary := _expiry_summary(expiry, by_expiry[expiry], spot, today))
    ]


def _max_pain(contracts: list[dict[str, Any]]) -> float | None:
    """Strike at which option holders collectively lose the most at expiry."""
    strikes = sorted({contract["strike"] for contract in contracts})
    if not strikes or not any(contract.get("open_interest") for contract in contracts):
        return None

    def payout(settle: float) -> float:
        return sum(
            (contract.get("open_interest") or 0)
            * max(
                settle - contract["strike"] if contract["kind"] == "call" else contract["strike"] - settle, 0
            )
            for contract in contracts
        )

    return min(strikes, key=payout)


def options_metrics(
    contracts: list[dict[str, Any]],
    spot: float,
    today: date,
    *,
    realised_vol_pct: float | None = None,
    iv_history: list[float] | None = None,
    policy: dict = DEFAULTS,
) -> dict[str, Any] | None:
    by_expiry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for contract in contracts:
        by_expiry[contract["expiry"]].append(contract)
    expiries = [
        summary
        for expiry in sorted(by_expiry)
        if (summary := _expiry_summary(expiry, by_expiry[expiry], spot, today))
    ]
    if not expiries:
        return None

    front = next((entry for entry in expiries if entry["days"] >= MIN_FRONT_DAYS), expiries[0])
    back = expiries[-1]
    iv_30d = _thirty_day_iv(expiries)
    slope = back["atm_iv_pct"] - front["atm_iv_pct"]
    term = "近高远低（近期有事件风险）" if slope < -3 else "近低远高（常态）" if slope > 3 else "平坦"

    def total(kind: str, field: str) -> float:
        return sum(contract.get(field) or 0 for contract in contracts if contract["kind"] == kind)

    call_volume, put_volume = total("call", "volume"), total("put", "volume")
    call_interest, put_interest = total("call", "open_interest"), total("put", "open_interest")
    has_interest = call_interest + put_interest > 0
    weight_field = "open_interest" if has_interest else "volume"

    month = min(expiries, key=lambda entry: abs(entry["days"] - 30))
    month_contracts = by_expiry[month["expiry"]]
    put_25 = _by_delta([c for c in month_contracts if c["kind"] == "put"], -0.25)
    call_25 = _by_delta([c for c in month_contracts if c["kind"] == "call"], 0.25)
    skew = (put_25["iv"] - call_25["iv"]) * 100 if put_25 and call_25 else None

    ladder: dict[float, dict[str, float]] = defaultdict(lambda: {"call": 0.0, "put": 0.0})
    for contract in contracts:
        ladder[contract["strike"]][contract["kind"]] += contract.get(weight_field) or 0
    nearest = sorted(sorted(ladder, key=lambda strike: abs(strike - spot))[: policy["option_shown_strikes"]])
    call_wall = max((s for s in ladder if s >= spot), key=lambda s: ladder[s]["call"], default=None)
    put_wall = max((s for s in ladder if s <= spot), key=lambda s: ladder[s]["put"], default=None)

    heaviest = max(by_expiry, key=lambda expiry: sum(c.get("open_interest") or 0 for c in by_expiry[expiry]))
    unusual = sorted(
        (
            {
                "contract": c["symbol"],
                "kind": c["kind"],
                "strike": c["strike"],
                "expiry": c["expiry"],
                "volume": int(volume),
                "open_interest": int(interest),
                "iv_pct": rounded((c.get("iv") or 0) * 100, 1),
                "notional": round(volume * (_mid(c) or 0) * 100),
            }
            for c in contracts
            if (volume := finite(c.get("volume"))) is not None
            and (interest := finite(c.get("open_interest"))) is not None
            and volume >= policy["option_unusual_volume"]
            and volume > 2 * interest
        ),
        key=lambda row: row["notional"],
        reverse=True,
    )[:5]

    history = [value for value in (iv_history or []) if value]
    iv_rank = None
    if iv_30d is not None and len(history) >= 20 and max(history) > min(history):
        iv_rank = (iv_30d - min(history)) / (max(history) - min(history)) * 100

    put_call_volume = put_volume / call_volume if call_volume else None
    cautious = (put_call_volume or 0) > 1.2 or (skew or 0) > 8
    upbeat = put_call_volume is not None and put_call_volume < 0.7 and (skew or 0) < 4
    return {
        "spot": rounded(spot),
        "contracts": len(contracts),
        "atm_iv_pct": rounded(iv_30d, 1),
        "expected_move": {
            "expiry": front["expiry"],
            "days": front["days"],
            "pct": rounded(front["move_pct"], 1),
            "low": rounded(spot * (1 - front["move_pct"] / 100)),
            "high": rounded(spot * (1 + front["move_pct"] / 100)),
        },
        "expiries": [
            {
                "expiry": entry["expiry"],
                "days": entry["days"],
                "atm_iv_pct": rounded(entry["atm_iv_pct"], 1),
                "move_pct": rounded(entry["move_pct"], 1),
            }
            for entry in expiries[:8]
        ],
        "term_structure": term,
        "iv_vs_realised": rounded(iv_30d / realised_vol_pct, 2) if iv_30d and realised_vol_pct else None,
        "iv_rank": rounded(iv_rank, 0),
        "iv_history_days": len(history),
        "put_call_volume": rounded(put_call_volume, 2),
        "put_call_oi": rounded(put_interest / call_interest, 2) if call_interest else None,
        "skew_25d": rounded(skew, 1),
        "ladder_basis": weight_field,
        "ladder": [
            {"strike": strike, "call": round(ladder[strike]["call"]), "put": round(ladder[strike]["put"])}
            for strike in nearest
        ],
        "call_wall": call_wall,
        "put_wall": put_wall,
        "max_pain": _max_pain(by_expiry[heaviest]) if has_interest else None,
        "max_pain_expiry": heaviest if has_interest else None,
        "unusual": unusual,
        "mood": "偏谨慎" if cautious else "偏乐观" if upbeat else "中性",
    }


def grid(
    contracts: list[dict[str, Any]], spot: float, today: date, *, policy: dict = DEFAULTS
) -> dict[str, Any] | None:
    """A few expiries of the chain, each at the listed strikes nearest a fixed set of distances from the
    price, put and call side by side: for a planner setting the price of a tranche, a target or a stop
    with what an option struck there costs or pays in view. Quotes as listed, nothing worked out from
    them; the furthest expiry the chain reaches is always among them."""
    by_expiry: dict[str, dict[float, dict[str, dict[str, Any]]]] = defaultdict(dict)
    for contract in contracts:
        by_expiry[contract["expiry"]].setdefault(contract["strike"], {})[contract["kind"]] = contract
    listed = sorted(day for day in by_expiry if (date.fromisoformat(day) - today).days >= MIN_FRONT_DAYS)
    if not listed:
        return None

    def days(expiry: str) -> int:
        return (date.fromisoformat(expiry) - today).days

    spans = [policy[f"option_grid_{name}_days"] for name in ("short", "mid", "far")]
    step = policy["option_grid_step_pct"]
    shifts = sorted({0, -20, 20, *range(-20 // step * step, 21, step)} & set(range(-20, 21)))
    ratios = [1 + shift / 100 for shift in shifts]
    chosen = {min(listed, key=lambda day, span=span: abs(days(day) - span)) for span in spans}
    expiries = []
    for day in sorted(chosen | {listed[-1]}):
        strikes = by_expiry[day]
        rows = []
        nearest = {min(strikes, key=lambda strike: abs(strike - spot * at)) for at in ratios}
        for strike in sorted(nearest):
            put, call = strikes[strike].get("put") or {}, strikes[strike].get("call") or {}
            # Each side's volatility is read where it trades: out of the money.
            iv = (put if strike < spot else call).get("iv") or put.get("iv") or call.get("iv")
            rows.append(
                [
                    strike,
                    put.get("bid"),
                    put.get("ask"),
                    rounded(put.get("delta")),
                    call.get("bid"),
                    call.get("ask"),
                    rounded(call.get("delta")),
                    rounded(iv * 100, 1) if iv else None,
                ]
            )
        expiries.append({"expiry": day, "days": days(day), "rows": rows})
    return {"columns": GRID_COLUMNS, "expiries": expiries}


def history_row(metrics: dict[str, Any]) -> dict[str, Any]:
    """The slice of today's metrics worth keeping to build an implied-volatility history."""
    return {
        "atm_iv": metrics["atm_iv_pct"],
        "expected_move_pct": metrics["expected_move"]["pct"],
        "put_call_volume": metrics["put_call_volume"],
        "put_call_oi": metrics["put_call_oi"],
        "skew": metrics["skew_25d"],
    }
