"""Scheduled days off for notifications and reporting. Order eligibility stays with the desk and broker."""

from datetime import date, timedelta
from functools import lru_cache


def _good_friday(year: int) -> date:
    """Gregorian Easter (Meeus/Jones/Butcher), less two days."""
    century, within = divmod(year, 100)
    cycle = year % 19
    correction = (century - (century + 8) // 25 + 1) // 3
    moon = (19 * cycle + century - century // 4 - correction + 15) % 30
    offset = (32 + 2 * (century % 4) + 2 * (within // 4) - moon - within % 4) % 7
    adjustment = (cycle + 11 * moon + 22 * offset) // 451
    month, day = divmod(moon + offset - 7 * adjustment + 114, 31)
    return date(year, month, day + 1) - timedelta(days=2)


@lru_cache(maxsize=4)
def _holidays(year: int) -> frozenset[date]:
    """Regular NYSE full-day holidays. https://www.nyse.com/markets/hours-calendars"""

    def observed(month: int, day: int) -> date:
        actual = date(year, month, day)
        # A Saturday New Year does not close the last trading day of the prior year.
        shift = {5: 0 if month == 1 else -1, 6: 1}.get(actual.weekday(), 0)
        return actual + timedelta(days=shift)

    def first_on_or_after(month: int, day: int, weekday: int = 0) -> date:
        start = date(year, month, day)
        return start + timedelta(days=(weekday - start.weekday()) % 7)

    days = {
        observed(1, 1),
        first_on_or_after(1, 15),  # Martin Luther King Jr. Day
        first_on_or_after(2, 15),  # Washington's Birthday
        _good_friday(year),
        first_on_or_after(5, 25),  # Memorial Day
        observed(7, 4),
        first_on_or_after(9, 1),  # Labor Day
        first_on_or_after(11, 22, 3),  # Thanksgiving
        observed(12, 25),
    }
    if year >= 2022:
        days.add(observed(6, 19))
    return frozenset(days)


def day_off(day: date) -> bool:
    """Use the New York civil date, including Sunday evening. Short days are trading days."""
    return day.weekday() >= 5 or day in _holidays(day.year)


def report_once[K](reported: dict[K, date], issue: K, today: date) -> bool:
    """Report each ongoing fault once. A local-only report still allows a fresh trading-day check."""
    previous = reported.get(issue)
    if previous is not None and (not day_off(previous) or day_off(today)):
        return False
    reported[issue] = today
    return True
