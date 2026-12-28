"""Frozen five-close research protocol. Descriptive, never a portfolio simulation or trading input."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import fmean
from typing import Any

from ..schemas import BULLISHNESS
from ..util import finite, market_day, parse_iso
from . import outlook, track

PERIODS = (1, 3, 5)
BUCKETS = (0, 20, 40, 60, 80)
Numbers = list[int | float]


def observation(row: dict) -> dict:
    study = row.get("context") or {}
    view = row.get("analysis")
    shock = (view or {}).get("shock") or {}
    pair = study.get("paired") or {}
    values = prediction(view)
    return {
        "id": row["id"],
        "symbol": row["symbol"],
        "stance": row["stance"],
        "written": int(parse_iso(row["created_at"]).timestamp()),
        "prediction": values,
        "comparable": bool(
            pair.get("material")
            and pair.get("cutoff") == study.get("cutoff")
            and pair.get("trigger") == row["trigger"]
            and pair.get("advice_v1") == row["stance"]
            and pair.get("forecast_v1") == values
        ),
        "origins": study.get("event_keys", []),
        "sector": row.get("sector"),
        "event": shock.get("kind") or row["trigger"],
        "update": study.get("changes") == ["evidence"],
    }


def prediction(view: dict | None) -> Numbers | None:
    """The only numeric forecast fields allowed onto the public ledger. No inference from old text."""
    if view is None:
        return None
    if not isinstance(view, dict):
        raise ValueError("invalid outlook")
    values = [view.get(k) for k in outlook.BANDS]
    validate(values)
    return values  # type: ignore[return-value]


def validate(values: Any) -> None:
    if not (
        isinstance(values, list)
        and len(values) == 6
        and type(values[0]) is int
        and 0 <= values[0] <= 100
        and all(type(x) in (int, float) and -1000 <= x <= 1000 for x in values[1:])
    ):
        raise ValueError("invalid five-session prediction")
    p, lo, central, hi, floor, cap = values
    if not (
        lo <= central <= hi
        and lo < hi
        and -100 <= floor < cap
        and (lo <= 0 or p >= 90)
        and (hi >= 0 or p <= 10)
        and (lo >= 0 or p <= 90)
        and (hi <= 0 or p >= 10)
    ):
        raise ValueError("inconsistent prediction intervals")


def clean(daily: dict[str, list]) -> dict[str, dict[str, float]]:
    """A duplicate date or invalid price is a gap. Never move a window to fill it."""
    result = {}
    for symbol, bars in daily.items():
        counts = Counter(bar[0] for bar in bars if bar)
        result[symbol] = {
            bar[0]: price
            for bar in bars
            if len(bar) >= 5
            and counts[bar[0]] == 1
            and type(bar[4]) in (int, float)
            and (price := finite(bar[4]))
            and price > 0
        }
    return result


def _path(series: dict, days: list[str]) -> list[float]:
    if any(day not in series for day in days):
        return []
    path = [(series[day] / series[days[0]] - 1) * 100 for day in days]
    return path if all(finite(point) is not None for point in path) else []


def _mean(values) -> float | None:
    numbers = [value for value in values if value is not None]
    return round(fmean(numbers), 6) if numbers else None


def _side(score: int) -> int:
    return (score > 0) - (score < 0)


def _compare(rows: list[dict]) -> dict:
    """Only compare co-issued decisions about the same security, window and evidence."""
    calls = [r for r in rows if r["direction"] and r["baseline"] and r.get("comparable", True)]
    judged = [r for r in calls if r["excess"]]
    return {
        "n": len(calls),
        "incomparable": sum(not r.get("comparable", True) for r in rows),
        "judged": len(judged),
        **{
            key: {
                "right": sum(r[key] * r["excess"] > 0 for r in judged),
                "signed_pp": _mean(r[key] * r["excess"] for r in calls),
                "adverse_pp": _mean(min(r[key] * v for v in r["relative_path"]) for r in calls),
            }
            for key in ("baseline", "direction")
        },
    }


def score(rows: list[dict]) -> dict:
    """Ties are not directional verdicts. They are a zero for the event 'strictly beat SPY'."""
    judged = [r for r in rows if r["direction"] and r["excess"]]
    return {
        "n": len(rows),
        "abstained": sum(not r["direction"] for r in rows),
        "ties": sum(not r["excess"] for r in rows),
        "judged": len(judged),
        "right": sum(r["excess"] * r["direction"] > 0 for r in judged),
        "signed_pp": _mean(r["excess"] * r["direction"] for r in rows if r["direction"]),
        "stock_pct": _mean(r["stock"] for r in rows),
        "excess_pp": _mean(r["excess"] for r in rows),
        "sector_pp": _mean(r.get("sector_pp") for r in rows),
        "sector_n": sum(r.get("sector_pp") is not None for r in rows),
        "brier": _mean((r["p"] / 100 - int(r["excess"] > 0)) ** 2 for r in rows),
        "mae_pp": _mean(abs(r["excess"] - r["central"]) for r in rows),
        "covered": sum(r["low"] - 1e-9 <= r["excess"] <= r["high"] + 1e-9 for r in rows),
        "width_pp": _mean(r["high"] - r["low"] for r in rows),
        "stock_covered": sum(r["floor"] - 1e-9 <= r["stock"] <= r["cap"] + 1e-9 for r in rows),
        "stock_width_pct": _mean(r["cap"] - r["floor"] for r in rows),
        "paired": _compare(rows),
    }


def _by(rows: list[dict], key: str) -> dict:
    groups: dict[Any, list] = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return {name: score(group) for name, group in groups.items()}


def _bands(rows: list[dict]) -> list[dict]:
    bands = []
    for low in BUCKETS:
        band = [r for r in rows if low <= r["p"] <= (100 if low == 80 else low + 19)]
        if band:
            bands.append(
                {
                    "low": low,
                    "n": len(band),
                    "probability": _mean(r["p"] for r in band),
                    "frequency": _mean(100 * int(r["excess"] > 0) for r in band),
                }
            )
    return bands


def _spaced(rows: list[dict]) -> list[dict]:
    """Sensitivity check: skip overlapping time blocks and repeated documents."""
    chosen = []
    seen: set[str] = set()
    last = ""
    for r in sorted(rows, key=lambda item: (item["from"], item["clock"], item["symbol"])):
        if r["from"] < last or seen.intersection(r["origins"]):
            continue
        chosen.append(r)
        seen.update(r["origins"])
        last = r["to"]
    return chosen


def _pick(rows: list[dict], key: str) -> tuple[list[dict], int]:
    """Select *before* checking returns. Do not reach back past abstentions or missing data."""
    groups: dict[tuple, list] = defaultdict(list)
    for row in rows:
        groups[row["symbol"], row["from"]].append(row)
    ordered, conflicts = [], 0
    for items in groups.values():
        at = (max if key == "last" else min)((r["clock"], r["written"]) for r in items)
        tied = [r for r in items if (r["clock"], r["written"]) == at]
        if len({(r["baseline"], tuple(r["prediction"])) for r in tied}) > 1:
            conflicts += 1
        else:
            ordered.append(tied[0])
    return ordered, conflicts


def _heads(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        groups[r["symbol"], r["clock"], r["written"]].append(r)
    heads = []
    last: dict[str, int] = {}
    for (symbol, _, _), tied in sorted(groups.items()):
        signs = {r["direction"] for r in tied}
        side = next(iter(signs)) if len(signs) == 1 else 0
        if side and last.get(symbol) != side and len({tuple(r["prediction"]) for r in tied}) == 1:
            heads.append(tied[0])
        last[symbol] = side
    return heads


def evaluate(ledger: list[dict], daily: dict[str, list], asof: int) -> tuple[dict, dict[int, dict]]:
    """One clock per cohort: writing (private or historical), first receipt (public), never mixed."""
    if len({row.get("confirmed") is None for row in ledger}) > 1:
        raise ValueError("separate publication and writing clocks")
    today = market_day(datetime.fromtimestamp(asof, UTC))
    first = min((market_day(datetime.fromtimestamp(row["written"], UTC)) for row in ledger), default=today)
    closes = track.scheduled_closes(first, today + timedelta(days=20))
    tape = clean(daily)
    cases: list[dict] = []
    details = {}
    unconfirmed = missing = updates = delayed = 0
    for record in ledger:
        view = record.get("prediction")
        if view is None:
            missing += 1
        else:
            validate(view)
        if record.get("confirmed") == 0:
            unconfirmed += 1
            continue
        clock = record.get("confirmed") or record["written"]
        if not 0 < record["written"] <= clock <= asof:
            raise ValueError("invalid research clock")
        start = bisect_right(closes, datetime.fromtimestamp(clock, UTC))
        days = [market_day(end).isoformat() for end in closes[start : start + 6]]
        if len(days) < 6:
            raise ValueError("future or incomplete research clock")
        symbol = record["symbol"]
        case: dict[str, Any] = {
            "symbol": symbol,
            "clock": clock,
            "written": record["written"],
            "from": days[0],
            "to": days[5],
            "month": days[0][:7],
            "origins": record.get("origins", []),
            "comparable": record.get("comparable", True),
            "baseline": _side(BULLISHNESS[record["stance"]]),
            "event": record.get("event") or "other",
            "curve": {},
        }
        if view is not None:
            p, low, central, high, floor, cap = view
            case.update(
                prediction=view,
                p=p,
                low=low,
                high=high,
                central=central,
                floor=floor,
                cap=cap,
                direction=_side(p - 50),
            )
            if record.get("update"):
                updates += 1
            if start != bisect_right(closes, datetime.fromtimestamp(record["written"], UTC)):
                delayed += 1
            # Even an unchanged call may be the first public copy or the last in a new window.
            cases.append(case)
        for n in PERIODS:
            if days[n] >= today.isoformat():
                case["state"] = "pending"
                break
            span = days[: n + 1]
            stock = _path(tape.get(symbol, {}), span)
            market = _path(tape.get("SPY", {}), span)
            if not stock or not market:
                case["state"] = "gap"
                continue
            path = [a - b for a, b in zip(stock, market, strict=True)]
            case["curve"][n] = {"stock": stock[-1], "excess": path[-1], "relative_path": path}
            if n == 5:
                sector = _path(tape.get(record.get("sector") or "", {}), span)
                drawdown = min(
                    (100 + value) / (100 + max(stock[: i + 1])) - 1 for i, value in enumerate(stock)
                )
                case.update(
                    case["curve"][n],
                    state="matched",
                    drawdown_pct=100 * drawdown,
                    sector_pp=stock[-1] - sector[-1] if sector else None,
                )
        details[record["id"]] = {
            "from": days[0],
            "to": days[5],
            "state": case["state"],
            "drawdown_pct": case.get("drawdown_pct"),
            "sector_pp": case.get("sector_pp"),
            "path": [[n, point["stock"], point["excess"]] for n, point in case["curve"].items()],
        }

    last, conflicts = _pick(cases, "last")
    firsts, _ = _pick(cases, "first")
    chosen = [r for r in last if r["state"] == "matched"]
    result = {
        "version": outlook.VERSION,
        "n": len(ledger),
        "missing": missing,
        "unconfirmed": unconfirmed,
        "updates": updates,
        "delayed": delayed,
        "eligible": len(cases),
        "abstained": sum(r["direction"] == 0 for r in cases),
        "conflicts": conflicts,
        "windows": len(last),
        "pending": sum(r["state"] == "pending" for r in last),
        "gaps": sum(r["state"] == "gap" for r in last),
        "last": score(chosen),
        "bands": _bands(chosen),
        "first": score([r for r in firsts if r["state"] == "matched"]),
        "runs": score([r for r in _heads(cases) if r["state"] == "matched"]),
        "spaced": score(_spaced(chosen)),
        "checkpoints": {n: _compare([r | r["curve"][n] for r in last if n in r["curve"]]) for n in PERIODS},
        "symbols": _by(chosen, "symbol"),
        "months": _by(chosen, "month"),
        "events": _by(chosen, "event"),
    }
    return result, details
