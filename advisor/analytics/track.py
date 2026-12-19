"""How advice aged over a fixed span, so that advice given on different days is measured alike.

"Where is the price today" flatters old advice in a rising market and says nothing of advice given
last week. Here each piece of advice is followed from the first close after it was written - when a
reader who cannot watch the market could first have acted on it - for the same number of sessions,
beside the benchmark over those very sessions. Both ends of a return come from one daily series, as
the source adjusts it for splits and dividends, never from a price written down at the time: that
one is unadjusted, and a split between the two would pass for a crash.

Advice is not counted by the piece either. A stock analysed twenty times in a week while the view of
it stayed the same is one view, held for a week: ``calls`` keeps the advice that began each view,
and it is these that a hit rate is counted over.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date, datetime
from typing import Any

from ..util import MARKET_CLOSE, MARKET_TZ, pct_change

HORIZONS = (5, 20, 60)  # sessions after the first close: a week, a month, a quarter


def settled(bars: list[list[Any]], today: date) -> list[list[Any]]:
    """The daily bars whose session is certainly over: every day before ``today``. Today's bar may
    still be forming, and one fetched while it was is not put right until the next day's fetch."""
    return [bar for bar in bars if bar[0] < today.isoformat()]


def first_close(days: list[str], written: datetime) -> int | None:
    """Where in ``days`` (session days, oldest first) the first close after ``written`` is: that
    day's own while its session was not over, else the next session's. None while that close is
    still to come."""
    local = written.astimezone(MARKET_TZ)
    day = local.date().isoformat()
    at = bisect_left(days, day)
    if at < len(days) and days[at] == day and local.time() < MARKET_CLOSE:
        return at
    after = bisect_right(days, day)
    return after if after < len(days) else None


def aged(
    bars: list[list[Any]],
    benchmark: list[list[Any]],
    written: datetime,
    horizons: tuple[int, ...] = HORIZONS,
) -> dict[int, dict[str, Any] | None]:
    """For each horizon, what the stock and the benchmark did from the first close after ``written``
    to the close that many sessions later; None for a horizon that has not run its course."""
    start = first_close([bar[0] for bar in bars], written)
    market = {bar[0]: bar[4] for bar in benchmark}
    spans: dict[int, dict[str, Any] | None] = {}
    for sessions in horizons:
        if start is None or start + sessions >= len(bars):
            spans[sessions] = None
            continue
        opened, closed = bars[start], bars[start + sessions]
        gain = pct_change(closed[4], opened[4])
        beside = pct_change(market.get(closed[0]), market.get(opened[0]))
        spans[sessions] = (
            None
            if gain is None
            else {
                "from": opened[0],
                "to": closed[0],
                "return_pct": round(gain, 1),
                "benchmark_pct": None if beside is None else round(beside, 1),
                "excess_pct": None if beside is None else round(gain - beside, 1),
            }
        )
    return spans


def calls(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The advice that began a view, oldest first: for each stock, the first of every run of advice
    leaning the same way (``direction``: above, at or below zero)."""
    leaning: dict[str, int] = {}
    began = []
    for row in rows:
        side = (row["direction"] > 0) - (row["direction"] < 0)
        if leaning.get(row["symbol"]) != side:
            began.append(row)
        leaning[row["symbol"]] = side
    return began


def tally(views: list[dict[str, Any]], sessions: int) -> dict[str, Any]:
    """What a set of views came to over one horizon: how many have run it and how many are still to,
    their average return and return over the benchmark, and how often the lean was the right way -
    counted only over views that leaned, and had a benchmark to be measured against."""
    run = [view["horizons"][sessions] for view in views if view["horizons"].get(sessions)]
    over = [span["excess_pct"] for span in run if span["excess_pct"] is not None]
    leaned = [
        (view["horizons"][sessions]["excess_pct"] > 0) == (view["direction"] > 0)
        for view in views
        if view["direction"] and (view["horizons"].get(sessions) or {}).get("excess_pct") is not None
    ]
    return {
        "count": len(run),
        "pending": len(views) - len(run),
        "average_return_pct": round(sum(span["return_pct"] for span in run) / len(run), 1) if run else None,
        "average_excess_pct": round(sum(over) / len(over), 1) if over else None,
        "right": sum(leaned) if leaned else None,
        "leaned": len(leaned),
    }
