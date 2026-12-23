"""How the probabilities a plan gave its events compare with what happened, once an event is over.

A forecast counts only if it could not have known. Every plan's probabilities are put on file with the
plan (``locks``), in a table nothing updates, and an event is scored by the last of them from before the
official release. Who says how it turned out is not the writer: a rule off market data, the official
document as the decision model read it, or the reader. An event that comes back in plan after plan is one
event. Whatever cannot be scored is counted under the reason, so that nothing drops out unseen.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from . import event_policy
from .analytics import checkpoints, plan, track
from .metering import fingerprint

ENOUGH = 50  # events, before anything is concluded from them
BANDS = 5  # of twenty points each
GAPS = ("pending", "dependent", "untimed", "late", "changed", "disputed")
JUDGES = {"指标": "rule", "一手原文": "official", "你": "reader"}


def fact(point: dict[str, Any], symbol: str) -> str:
    """Which event this is, however a later plan words it: the reading a rule takes, or the disclosure.
    Two questions about one disclosure are one event."""
    if check := point.get("check"):
        return fingerprint(["check", symbol, check, point.get("at")])
    kind, issuer = event_policy.subject(point, symbol)
    if (
        (kind in (*event_policy.MACRO, "bis") and point.get("at"))
        or (kind == "court" and event_policy.CASE.search(checkpoints.subject(point)))
        or (kind != "market" and kind not in event_policy.MACRO and checkpoints.fiscal_period(point))
    ):
        return event_policy.key_for(point, kind, issuer)
    return fingerprint(["event", issuer, point.get("what"), point.get("at")])


def definition(point: dict[str, Any], symbol: str) -> str:
    """What was asked, word for word. A verdict given under other words is not this one's."""
    asked = [point.get(key) for key in ("what", "question", "when", "at", "check", "source", "after")]
    outcomes = [[row["key"], row.get("label"), row.get("evidence")] for row in point["outcomes"]]
    return fingerprint([symbol, asked, outcomes])


def locks(symbol: str, analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """The events of a plan that have a whole distribution, as they are put on file with it."""
    rows = []
    written = (analysis.get("plan") or {}).get("checkpoints")
    for order, point in enumerate(written if isinstance(written, list) else ()):
        try:
            if chances := track.probabilities(point):
                rows.append(
                    {
                        "event_id": point["id"],
                        "position": order,
                        "fact": fact(point, symbol),
                        "definition": definition(point, symbol),
                        "chances": chances,
                    }
                )
        except (KeyError, TypeError, AttributeError, ValueError):
            continue  # an event nobody can identify is not scored, and never keeps the plan from being saved
    return rows


def _moment(stamp: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def _verdict(row: dict[str, Any], event_id: str, now: datetime) -> dict[str, Any] | None:
    """What is on record for an event in one version of the plan, and when its answer became public."""
    state = row["states"].get(event_id) or {}
    verdict = state.get("verdict") or {}
    answer = verdict.get("answer")
    try:
        occurred = plan.happened({"checkpoints": row["checkpoints"]}, row["states"])
    except (KeyError, TypeError, AttributeError):
        return None
    # An answer handed on from the version before is that version's.
    if f"{event_id}.{answer}" not in occurred or not (due := track.recorded(row, state, now)):
        return None
    judge = JUDGES.get(str(verdict.get("by")), "")
    watch = row["watches"].get(event_id) or {}
    if judge == "official" and watch.get("judge") != "jev":
        judge = ""  # a standard model read it, which may be the one that wrote the probabilities
    published = [
        at for stamp in (watch.get("published_at"), row["released"].get(event_id)) if (at := _moment(stamp))
    ]
    return {
        "judge": judge,
        "answer": answer,
        "at": due if judge == "rule" else min(published, default=None),
        "suggested": judge == "reader" and bool(verdict.get("recommendation")),
    }


def _settle(group: list[dict[str, Any]]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """One event over all the plans that had it: why it is not scored, or the lock and verdict it is by."""
    known = [(lock, lock["verdict"]) for lock in group if lock["verdict"]]
    independent = [(lock, verdict) for lock, verdict in known if verdict["judge"]]
    if not independent:
        return "dependent" if known else "pending", {}, {}
    if not (moments := [verdict["at"] for _, verdict in independent if verdict["at"]]):
        return "untimed", {}, {}
    before = [lock for lock in group if (at := _moment(lock["locked_at"])) and at < min(moments)]
    if not before:
        return "late", {}, {}
    # Two events of one plan about the same thing: the first, whatever came of either.
    last = max(before, key=lambda lock: (lock["advisory_id"], -lock["position"]))
    about = [verdict for lock, verdict in independent if lock["definition"] == last["definition"]]
    if not about:
        return "changed", {}, {}
    if len({verdict["answer"] for verdict in about}) > 1:
        return "disputed", {}, {}
    return "", last, about[0]


def score(rows: list[dict[str, Any]], plans: dict[int, dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Totals only: no stock, no wording and no account, so that they can be handed on as they are."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        written = plans.get(row["advisory_id"])
        groups[row["fact"]].append(
            row | {"verdict": _verdict(written, row["event_id"], now) if written else None}
        )
    gaps, judges = dict.fromkeys(GAPS, 0), dict.fromkeys(JUDGES.values(), 0)
    bands: list[list[tuple[float, bool]]] = [[] for _ in range(BANDS)]
    loss = equal = 0.0
    scored = suggested = 0
    for group in groups.values():
        gap, lock, verdict = _settle(group)
        if gap:
            gaps[gap] += 1
            continue
        scored += 1
        judges[verdict["judge"]] += 1
        suggested += verdict["suggested"]
        equal += 1 - 1 / len(lock["chances"])
        for outcome, chance in lock["chances"].items():
            came = outcome == verdict["answer"]
            loss += (chance - came) ** 2
            bands[min(int(chance * BANDS + 1e-9), BANDS - 1)].append((chance, came))
    enough = scored >= ENOUGH
    return {
        "events": len(groups),
        "scored": scored,
        "needed": ENOUGH,
        "enough": enough,
        "judges": judges,
        "suggested": suggested,
        "gaps": gaps,
        "brier": round(loss / scored, 4) if enough else None,
        "uniform": round(equal / scored, 4) if enough else None,
        "bands": [
            {
                "from_pct": 100 * number // BANDS,
                "to_pct": 100 * (number + 1) // BANDS,
                "count": len(band),
                "expected_pct": round(100 * sum(chance for chance, _ in band) / len(band), 1)
                if band
                else None,
                "actual_pct": round(100 * sum(came for _, came in band) / len(band), 1) if band else None,
            }
            for number, band in enumerate(bands)
        ]
        if enough
        else [],
    }


def summary(card: dict[str, Any], mode: str, now: datetime) -> dict[str, Any]:
    """The export: the totals, how they were counted and the day."""
    return {
        "kind": "quantpixie-forecast-summary",
        "version": 1,
        "as_of": now.date().isoformat(),
        "data": mode,
        "method": {
            "forecast": "last probabilities stored before the official release",
            "brier": "sum of squared errors over an event's outcomes, averaged over events (0 to 2)",
            "uniform": "the same events with equal probabilities",
            "bands": "one entry for each outcome of a scored event",
        },
        **card,
    }
