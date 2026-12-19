"""Daily brokerage equity. Observations are dated as reported, with no invented market days."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from .. import wording
from ..util import finite
from . import SourceError

PERIODS = ("1W", "1M", "3M", "6M", "1Y")


def history_start(period: str, end: date) -> date:
    if period == "1W":
        return end - timedelta(weeks=1)
    months = {"1M": 1, "3M": 3, "6M": 6, "1Y": 12}[period]
    year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
    return date(year, month + 1, min(end.day, monthrange(year, month + 1)[1]))


def equity_days(
    source: str, values: Iterable[tuple[Any, Any]], start: date, end: date
) -> list[dict[str, Any]]:
    days: dict[date, float] = {}
    for stamp, raw in values:
        try:
            day = date.fromisoformat(stamp)
        except (ValueError, TypeError):
            raise SourceError(source, wording.say("券商的答复无法识别")) from None
        if start <= day <= end:
            value = finite(raw)
            if value is None or isinstance(raw, bool) or (day in days and value != days[day]):
                raise SourceError(source, wording.say("券商的答复无法识别"))
            days[day] = value
    return [{"day": day.isoformat(), "equity": value} for day, value in sorted(days.items())]
