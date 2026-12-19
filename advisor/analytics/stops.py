"""Evidence for an advance touch stop. Only the reader can select an event day."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..util import finite

MAX_AGE = 10
CONFIRM_SECONDS = 60
EXTREME_SECONDS = 3
EXTREME_FACTOR = 0.95
MAX_SPREAD = 0.02


def fresh(value: Any, now: datetime) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    if at.tzinfo is None or not 0 <= (now - at).total_seconds() <= MAX_AGE:
        return None
    return at


def confirmed(quote: dict[str, Any], line: float, now: datetime) -> bool:
    """Require a recent trade and an independently timed, usable exit bid."""
    price = finite(quote.get("price")) or 0
    bid = finite(quote.get("bid")) or 0
    ask = finite(quote.get("ask")) or 0
    return (
        0 < price <= line
        and 0 < bid <= line
        and bid <= ask <= bid * (1 + MAX_SPREAD)
        and fresh(quote.get("as_of"), now) is not None
        and fresh(quote.get("quote_at"), now) is not None
    )


@dataclass
class Observation:
    """One run of trades on one connection. Gaps restart both clocks.

    Measure both elapsed time and exchange time: replaying a cached print, or
    receiving a backlog of prints at once, cannot stand for a continuous breach.
    """

    order_id: int
    advisory_id: int
    line: float
    hearing: tuple[Any, date, bool]
    last: datetime | None = None
    heard: float | None = None
    start: tuple[datetime, float] | None = None
    extreme: tuple[datetime, float] | None = None
    notified: bool | None = None
    retry_after: float = 0.0

    def observe(self, quote: dict[str, Any], now: datetime, heard: float) -> bool:
        """True for a new, usable print. Ignore repeats, including those read by a poll."""
        at = fresh(quote.get("as_of"), now)
        price = finite(quote.get("price"))
        if not at or not price or price <= 0 or (self.last and at < self.last):
            return False
        if self.last == at:
            # Some providers round to seconds. A conflicting print can end a
            # breach within that second, but a repeat cannot lengthen it.
            if price > self.line:
                self.start = None
            if price > self.line * EXTREME_FACTOR:
                self.extreme = None
            return False
        if (
            self.last
            and self.heard is not None
            and ((at - self.last).total_seconds() > MAX_AGE or heard - self.heard > MAX_AGE)
        ):
            self.start = self.extreme = None
        self.last, self.heard = at, heard
        self.start = (self.start or (at, heard)) if price <= self.line else None
        self.extreme = (self.extreme or (at, heard)) if price <= self.line * EXTREME_FACTOR else None
        return True

    def threshold(self, now: datetime, heard: float) -> float | None:
        if not self.last or self.heard is None or not 0 <= heard - self.heard <= MAX_AGE:
            return None
        if not 0 <= (now - self.last).total_seconds() <= MAX_AGE:
            return None
        for start, seconds, line in (
            (self.start, CONFIRM_SECONDS, self.line),
            (self.extreme, EXTREME_SECONDS, self.line * EXTREME_FACTOR),
        ):
            if (
                start
                and (self.last - start[0]).total_seconds() >= seconds
                and self.heard - start[1] >= seconds
            ):
                return line
        return None


def event_days(advisory: dict[str, Any], plan: dict[str, Any], today: date) -> dict[str, Any]:
    """Only suggestions. Neither new estimates nor plan revisions move a signed date."""
    evidence = (advisory.get("context") or {}).get("evidence") or {}
    earnings = evidence.get("earnings") or {}
    days = {}
    for event in plan.get("checkpoints", ()):
        days[str(event.get("at"))[:10]] = "checkpoint"
    for key in ("next_estimate", "next_scheduled"):
        info = earnings.get(key)
        day = info.get("date") if isinstance(info, dict) else info
        if day:
            days[day] = key
    start = today.isoformat()
    return {"today": start, "dates": {k: days[k] for k in sorted(days) if len(k) == 10 and k >= start}}
