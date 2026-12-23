"""Local observations only. No titles, symbols, links, account details or order state."""

from collections import defaultdict
from datetime import datetime, timedelta
from math import ceil
from statistics import median

from .util import EARLY_CLOSE, MARKET_CLOSE, MARKET_OPEN, MARKET_TZ, closes_early, market_day, stocks_trade

SOURCES = frozenset(
    {
        "sec",
        "exhibit",
        "ir",
        "agency",
        "court",
        "page",
        "sec_filing",
        "sec_event",
        "rtpr_wire",
        "event_bundle",
    }
)


def timestamp(value):
    try:
        at = datetime.fromisoformat(value)
        return at if at.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def session(at):
    if not at:
        return "unknown"
    if not stocks_trade(at):
        return "closed"
    local = at.astimezone(MARKET_TZ)
    if local.time() < MARKET_OPEN:
        return "pre"
    close = EARLY_CLOSE if closes_early(local.date()) else MARKET_CLOSE
    return "regular" if local.time() < close else "post"


def distribution(samples):
    samples.sort()
    return {
        "n": len(samples),
        "median": median(samples) if samples else None,
        "p95": samples[ceil(0.95 * len(samples)) - 1] if samples else None,
    }


def monday(at):
    day = market_day(at)
    return day - timedelta(days=day.weekday())


def weekly(rows, now):
    groups = defaultdict(list)
    for row in rows:
        found = timestamp(row["detected_at"])
        if not found or found > now or row["source"] not in SOURCES:
            continue
        published = timestamp(row["published_at"])
        if published and published > found:
            published = None
        read = timestamp(row["judged_at"])
        bucket = ("backlog" if row["backlog"] else "current") if published else "unknown"
        groups[monday(found), row["source"], session(published), bucket].append(
            (published, found, read, row.get("missing_added", 0))
        )
    result = []
    for (week, source, period, bucket), items in sorted(groups.items(), reverse=True):
        detected = [(f - p).total_seconds() for p, f, _, _ in items if p]
        judged = [(r - p).total_seconds() for p, f, r, _ in items if p and r and f <= r <= now]
        result.append(
            dict(
                start=week.isoformat(),
                end=min(week + timedelta(days=6), market_day(now)).isoformat(),
                source=source,
                session=period,
                group=bucket,
                count=len(items),
                missing_added=sum(item[3] for item in items),
                discovery=distribution(detected),
                reading=distribution(judged),
            )
        )
    return {"as_of": now.isoformat(), "timezone": "America/New_York", "unit": "seconds", "weeks": result}
