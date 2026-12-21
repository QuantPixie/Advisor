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

from ..util import MARKET_CLOSE, MARKET_TZ, finite, market_day, pct_change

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


def closes_from_bars(series: list[list[list[Any]]]) -> list[datetime]:
    """For daily-only providers, approximate session dates jointly, never on one stock alone."""
    return [
        datetime.combine(date.fromisoformat(day), MARKET_CLOSE, MARKET_TZ)
        for day in sorted({bar[0] for bars in series for bar in bars})
    ]


def change(end: Any, start: Any) -> float | None:
    end, start = finite(end), finite(start)
    return pct_change(end, start) if end and start and min(start, end) > 0 else None


def returns(gain: float | None, market: float | None) -> dict[str, Any]:
    return {
        "return_pct": gain,
        "benchmark_pct": market,
        "excess_pct": None if gain is None or market is None else gain - market,
    }


def displayed(span: dict[str, Any]) -> dict[str, Any]:
    return {k: round(v, 1) if k.endswith("_pct") and v is not None else v for k, v in span.items()}


def aged(
    bars: list[list[Any]],
    benchmark: list[list[Any]],
    written: datetime,
    horizons: tuple[int, ...] = HORIZONS,
    *,
    closes: list[datetime] | None = None,
    raw: bool = False,
) -> dict[int, dict[str, Any] | None]:
    """Keep the target session fixed even when prices are missing. Only a future close is pending."""
    if closes is None:
        closes = closes_from_bars([bars, benchmark])
    start = bisect_right(closes, written)
    stock = {bar[0]: bar[4] for bar in bars}
    market = {bar[0]: bar[4] for bar in benchmark}
    spans: dict[int, dict[str, Any] | None] = {}
    for sessions in horizons:
        if not closes:
            spans[sessions] = {"no_calendar": True, **returns(None, None)}
            continue
        if start + sessions >= len(closes):
            spans[sessions] = None
            continue
        days = [market_day(end).isoformat() for end in closes[start : start + sessions + 1]]
        first, last = days[0], days[-1]
        gain = change(stock.get(last), stock.get(first))
        beside = change(market.get(last), market.get(first))
        span = {"from": first, "to": last, **returns(gain, beside)}
        if any(day not in stock or day not in market for day in days[1:-1]):
            span["interior_gap"] = True
        # Older callers consume rounded fields and may pass them straight on to tally.
        spans[sessions] = span if raw else displayed(span) | {"raw_excess_pct": span["excess_pct"]}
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


def correct(direction: int, excess: float | None) -> bool | None:
    """Neutral advice and exact ties have no directional verdict."""
    return (direction > 0) == (excess > 0) if direction and excess else None


def tally(views: list[dict[str, Any]], sessions: int | None = None) -> dict[str, Any]:
    """Use separate denominators for returns, matched returns and directional verdicts.
    Views arrive oldest first. Touching windows share a price, but no return interval."""
    gains, over, leaned = [], [], []
    last: dict[str, str] = {}
    symbols = set()
    pending = missing = ties = overlap = gaps = unknown = 0
    for view in views:
        span = view["horizons"].get(sessions) if sessions is not None else view["current"]
        if span is None:
            pending += 1
            continue
        if span.get("no_calendar"):
            unknown += 1
            continue
        if span["return_pct"] is None:
            missing += 1
            continue
        gains.append(span["return_pct"])
        symbol = view["symbol"]
        symbols.add(symbol)
        if "from" in span:
            overlap += span["from"] < last.get(symbol, "")
            last[symbol] = span["to"]
            gaps += bool(span.get("interior_gap"))
        excess = span.get("raw_excess_pct", span["excess_pct"])
        if excess is None:
            continue
        over.append(excess)
        ties += bool(view["direction"] and excess == 0)
        verdict = correct(view["direction"], excess)
        if verdict is not None:
            leaned.append(verdict)
    return {
        "count": len(gains),
        "matched": len(over),
        "pending": pending,
        "missing_price": missing,
        "missing_benchmark": len(gains) - len(over),
        "unknown_calendar": unknown,
        "ties": ties,
        "symbols": len(symbols),
        "overlap": overlap,
        "interior_gaps": gaps,
        "average_return_pct": round(sum(gains) / len(gains), 1) if gains else None,
        "average_excess_pct": round(sum(over) / len(over), 1) if over else None,
        "right": sum(leaned) if leaned else None,
        "leaned": len(leaned),
    }
