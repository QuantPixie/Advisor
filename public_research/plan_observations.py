"""Whether the market touched the buy prices a public plan stated, over a defined window.

A touch is a printed price. It is never a fill, a position or a result, and nothing here may be
worded as one. Only structured fields of the reviewed plan are read: the words for people without
shares (``action.non_holders``) are a separate text, and no number is ever taken from prose.

The public chart files are no evidence for this. Their Alpaca bars are adjusted for splits and
dividends, and the files do not say so. The caller supplies unadjusted, consolidated bars of the
regular session and says where they came from. Whatever is missing or ambiguous stays unknown.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from advisor.analytics.track import scheduled_closes
from advisor.util import MARKET_OPEN, finite, market_day

from .privacy import unmarked

INTERVALS = (60, 300)


class InvalidSteps(ValueError):
    """An old plan has no stable tranche identifiers."""


STATUSES = frozenset({"touched", "touched_before", "not_touched", "withdrawn", "conditional", "unknown"})
REASONS = frozenset(
    {
        "no_start",  # nobody defined where the observation begins
        "superseded",  # replaced before, or as, the observation began
        "source_unverified",  # not stated to be unadjusted and consolidated
        "data_ends_early",
        "splits_unchecked",
        "split",
        "invalid_bars",
        "no_complete_interval",
        "missing_bars",  # a hole, a conflict or a halt: the bars cannot tell which
        "missing_close",  # the closing auction is in no regular interval
        "boundary",  # touched in an interval only partly inside the window
        "closing_print",  # only the official close was at the price
        "stop_order_unclear",  # the stop may have spoken first
        "stop_unclear",
        "text_withheld",
        "price_missing",
        "plan_unclear",
    }
)


def _price(value: Any) -> float | None:
    number = finite(value) if type(value) in (int, float) else None
    return number if number is not None and number > 0 else None


def _second(value: Any) -> bool:
    return type(value) is int and value > 0


def _day(moment: int) -> date:
    return market_day(datetime.fromtimestamp(moment, UTC))


def _sessions(first: int, last: int) -> list[tuple[int, int]]:
    """Scheduled regular sessions. An exceptional closure has no bars and so ends as unknown."""
    closes = scheduled_closes(_day(first), _day(last) + timedelta(days=1))
    return [
        (int(datetime.combine(end.date(), MARKET_OPEN, end.tzinfo).timestamp()), int(end.timestamp()))
        for end in closes
    ]


def _readings(
    bars: Any, sessions: list[tuple[int, int]], interval: int
) -> dict[int, tuple[float, float]] | None:
    """Open and low by start time. A repeated or impossible bar is a hole, a foreign grid is refused."""
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)):
        return None
    if any(not isinstance(row, (list, tuple)) or not row or not _second(row[0]) for row in bars):
        return None
    counts = Counter(row[0] for row in bars)
    opens = {_day(begin): (begin, end) for begin, end in sessions}
    found = {}
    for row in bars:
        at = row[0]
        begin, end = opens.get(_day(at), (0, 0))
        if not begin <= at < end:
            continue  # outside the regular session
        if (at - begin) % interval:
            return None
        prices = [_price(value) for value in row[1:5]]
        if counts[at] != 1 or len(prices) != 4:
            continue
        first, high, low, last = prices
        if first is None or high is None or low is None or last is None:
            continue
        if not low <= min(first, last) <= max(first, last) <= high:
            continue
        if len(row) > 5 and _price(row[5]) is None:
            continue  # a filled-in interval, in which nothing traded
        found[at] = first, low
    return found


def minute_open(bars: list, minute: int) -> float | None:
    """Use exactly the specified minute, with the same price and volume checks as a touch."""
    if len(bars) != 1:
        return None
    readings = _readings(bars, _sessions(minute, minute + 60), 60)
    return readings[minute][0] if readings and minute in readings else None


def _split_problem(splits: Any, written: int, until: int) -> str | None:
    if not isinstance(splits, (list, tuple)):
        return "splits_unchecked"
    try:
        days = [date.fromisoformat(day) for day in splits]
    except (TypeError, ValueError):
        return "splits_unchecked"
    # The stated prices keep the unit of the day they were written, however late the window begins.
    # On the ex-date itself the unit the writer had in mind cannot be told.
    return "split" if any(_day(written) <= day <= _day(until - 1) for day in days) else None


def observed_levels(plan: dict, bars: list, start: int, until: int, interval: int) -> dict[str, int]:
    """A price alone, even when a withdrawal condition cannot be reconstructed.

    The caller already checked the unadjusted source and share units. Only a current tranche
    is eligible. Never use a price without its public reason, or one that must first activate.
    """
    readings = _readings(bars, _sessions(start, until), interval)
    if not readings:
        return {}
    found = {}
    for row in plan.get("entries") or []:
        price = _price(row.get("price"))
        if not price or not _shown(row) or not row.get("until") or row.get("after"):
            continue
        touched = [
            at for at, (_, low) in readings.items() if start <= at and at + interval <= until and low <= price
        ]
        if touched:
            found[row["id"]] = min(touched)
    return found


def _shown(row: Mapping[str, Any]) -> bool:
    """Whether the review left the reason whole. It may have held a condition that is now hidden."""
    why = row.get("why")
    return isinstance(why, str) and bool(why.strip()) and unmarked(why) == why


class _Stop:
    """The stop that ends all buying. With events that could change it, it can only raise doubt."""

    def __init__(self, plan: Mapping[str, Any]):
        first = plan.get("stop")
        later = (plan.get("later") or {}).get("stops") or []
        rows = [row for row in (first, *later) if row is not None]
        self.later = [_price(row.get("price")) for row in later]
        self.level = max((p for row in rows if (p := _price(row.get("price")))), default=None)
        self.clear = all(
            _price(row.get("price")) and row.get("basis") in ("touch", "close") and _shown(row)
            for row in rows
        )
        self.certain = not later and not (first or {}).get("until")
        self.close = any(row.get("basis") == "close" for row in rows)
        # Whether a price during the session can matter to it at all.
        self.intraday = bool(rows) and (not self.certain or not self.close)
        if not rows:
            self.kind = "none"
        elif not self.clear:
            self.kind = "unclear"
        elif not self.certain:
            self.kind = "changeable"
        else:
            self.kind = "close" if self.close else "touch"


def _row(entry: Mapping[str, Any], *, later: bool, stop: _Stop) -> dict[str, Any]:
    price = _price(entry.get("price"))
    row: dict[str, Any] = {
        "id": entry["id"],
        "price": price,
        "first": entry["id"] == "b1" and not later,
        "status": None,
        "reason": None,
        "at": None,
        "exact": None,
    }
    if later or entry.get("after") or entry.get("until"):
        return row | {"status": "conditional"}
    if price is None:
        return row | {"status": "unknown", "reason": "price_missing"}
    if not _shown(entry):
        return row | {"status": "unknown", "reason": "text_withheld"}
    if not stop.clear:
        return row | {"status": "unknown", "reason": "stop_unclear"}
    if any(level is not None and level >= price for level in stop.later):
        return row | {"status": "conditional"}  # an outcome can bring in a stop that withdraws it
    if stop.level is not None and stop.level >= price:
        return row | {"status": "unknown", "reason": "plan_unclear"}
    return row


def _rows(plan: Mapping[str, Any], stop: _Stop) -> list[dict[str, Any]]:
    now, later = plan.get("entries") or [], (plan.get("later") or {}).get("entries") or []
    ids = [entry.get("id") for entry in (*now, *later)]
    if any(not isinstance(key, str) or not re.fullmatch(r"b[1-9][0-9]?", key) for key in ids) or len(
        set(ids)
    ) != len(ids):
        raise InvalidSteps("invalid plan steps")
    return [
        *(_row(entry, later=False, stop=stop) for entry in now),
        *(_row(entry, later=True, stop=stop) for entry in later),
    ]


def _scan(
    pending: list[dict[str, Any]],
    stop: _Stop,
    readings: dict[int, tuple[float, float]],
    sessions: list[tuple[int, int]],
    closes: Mapping[str, Any],
    *,
    written: int,
    start: int,
    until: int,
    interval: int,
) -> None:
    """Walk the time from writing to the end once, settling each tranche at its first certain touch."""
    earlier: dict[str, str] = {}  # why a touch before this point cannot be ruled out
    doubt = stopped = complete = False

    def settle(row: dict[str, Any], status: str, reason: str | None = None) -> None:
        row.update(status=status, reason=reason)

    def waiting() -> list[dict[str, Any]]:
        return [row for row in pending if row["status"] is None]

    for opened, closed in sessions:
        for at in range(opened, closed, interval):
            end = at + interval
            if end <= written or at >= until or stopped:
                continue
            inside = at >= start and end <= until
            before = at >= written and end <= start
            complete |= inside
            reading = readings.get(at)
            if reading is None:
                for row in waiting():
                    earlier.setdefault(row["id"], "missing_bars")
                doubt |= stop.intraday
                continue
            begin, low = reading
            hit = stop.intraday and stop.level is not None and low <= stop.level
            through = hit and stop.level is not None and begin <= stop.level
            for row in waiting():
                price = row["price"]
                if low > price:
                    continue
                if doubt:
                    settle(row, "unknown", "stop_order_unclear")
                elif not inside and not before:
                    # Proves nothing by itself: the touch may lie on the other side of the boundary.
                    earlier.setdefault(row["id"], "boundary")
                elif through and stop.certain:
                    pass  # already through the stop when it first traded here: withdrawn below
                elif through or (hit and begin > price):
                    settle(row, "unknown", "stop_order_unclear")
                elif before:
                    settle(row, "touched_before")
                else:
                    settle(row, "touched")
                    row.update(at=at, exact=row["id"] not in earlier)
            if hit:
                if stop.certain and at >= written and end <= until:
                    stopped = True
                else:
                    doubt = True
        if stopped or not written < closed <= until:
            continue
        official = _price(closes.get(_day(closed).isoformat()))
        for row in waiting():
            if official is None:
                earlier.setdefault(row["id"], "missing_close")
            elif official <= row["price"]:
                earlier.setdefault(row["id"], "closing_print")
        if stop.level is None:
            continue
        if official is None:
            doubt = True
        elif official <= stop.level:
            if stop.certain:
                stopped = True
            else:
                doubt = True

    for row in waiting():
        if row["id"] in earlier:
            settle(row, "unknown", earlier[row["id"]])
        elif stopped:
            settle(row, "withdrawn")
        elif not complete:
            settle(row, "unknown", "no_complete_interval")
        else:
            settle(row, "not_touched")


def observe(
    plan: Mapping[str, Any] | None,
    bars: Any,
    start: int | None,
    until: int,
    *,
    written: int,
    interval: int = 300,
    source: Mapping[str, Any] | None = None,
    splits: Sequence[str] | None = None,
    closes: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What the market did at the stated buy prices from ``start`` until ``until``, in epoch seconds.

    ``plan`` is the reviewed Chinese ``analysis.plan``. ``start`` is where the caller defines the
    observation to begin: the confirmed publication, or an explicit look back at history, which the
    caller has to label as such. None is unknown. ``until`` is the end of the last settled session
    or the moment the next report replaced this one, whichever is earlier. ``written`` is when the
    plan was written: a stop or a touch before ``start`` counts too, so ``bars`` reach back to it.
    They are ``[time, open, high, low, close, volume?]``.

    ``source`` has to say ``{"feed": "sip", "adjustment": "raw", "asof": seconds}``. ``splits`` are
    the ex-dates found from ``written`` to ``until`` (the latest one is enough), an empty list when
    a complete check found none and None when nobody checked. ``closes`` are the unadjusted official
    closes by New York day. No tranche is called untouched without one for every session that ended.

    ``at`` is the beginning of the interval with the first certain touch. ``exact`` is False when
    an earlier one, even before ``start``, cannot be ruled out.
    """
    if interval not in INTERVALS or not _second(until) or not _second(written):
        raise ValueError("invalid observation window")
    if start is not None and (type(start) is not int or start < 0 or 0 < start < written):
        raise ValueError("invalid observation start")
    plan = plan or {}
    stop = _Stop(plan)
    rows = _rows(plan, stop)
    result = {"window": [start or None, until], "interval": interval, "stop": stop.kind, "entries": rows}
    pending = [row for row in rows if row["status"] is None]

    origin = source or {}
    reason = None
    readings: dict[int, tuple[float, float]] | None = None
    sessions: list[tuple[int, int]] = []
    if not start:
        reason = "no_start"
    elif until <= start:
        reason = "superseded"
    elif origin.get("feed") != "sip" or origin.get("adjustment") != "raw" or not _second(origin.get("asof")):
        reason = "source_unverified"
    elif origin["asof"] < until:
        reason = "data_ends_early"
    elif not (reason := _split_problem(splits, written, until)):
        sessions = _sessions(written, until)
        readings = _readings(bars, sessions, interval)
        reason = "invalid_bars" if readings is None else None
    if reason or readings is None or not start:
        for row in pending:
            row.update(status="unknown", reason=reason)
        return result
    _scan(
        pending,
        stop,
        readings,
        sessions,
        closes or {},
        written=written,
        start=start,
        until=until,
        interval=interval,
    )
    return result
