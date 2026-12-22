"""Small shared helpers: UTC timestamps, the US market clock, and safe number handling."""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

from . import wording

MARKET_TZ = ZoneInfo("America/New_York")
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
EXTENDED_OPEN = time(4, 0)  # stocks trade before the session from here ...
EXTENDED_CLOSE = time(20, 0)  # ... and after it until here


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    """Sortable UTC timestamp, the only format stored in the database."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def market_day(moment: datetime | None = None) -> date:
    return (moment or utcnow()).astimezone(MARKET_TZ).date()


def is_market_open(moment: datetime | None = None) -> bool:
    """Regular session only. Exchange holidays are not modelled; they just look quiet."""
    local = (moment or utcnow()).astimezone(MARKET_TZ)
    return local.weekday() < 5 and MARKET_OPEN <= local.time() < MARKET_CLOSE


def closes_early(day: date) -> bool:
    """Whether by the calendar the regular session ends at one o'clock: on the day after Thanksgiving,
    and on the day before Independence Day or Christmas from Monday to Thursday. Such a Friday is the
    holiday itself. Whether an order can go is for the broker's own clock to say."""
    if (day.month, day.day) in ((7, 3), (12, 24)):
        return day.weekday() < 4
    return day.month == 11 and day.weekday() == 4 and 23 <= day.day <= 29


def session_over(moment: datetime | None = None) -> bool:
    """Whether a weekday's regular session is over: from its closing bell until the day is out."""
    local = (moment or utcnow()).astimezone(MARKET_TZ)
    return local.weekday() < 5 and local.time() >= MARKET_CLOSE


def closed_for_the_day(session: dict[str, Any] | None, today: date) -> bool:
    """Whether a broker's clock (``{open, next_open}``) says the session of ``today`` is over, or
    that the day has none: it is not open, and opens next on a later day. A day that closes early
    is known to the broker alone - ``session_over`` rings at four o'clock whatever the day."""
    opens = (session or {}).get("next_open")
    if (session or {}).get("open") is not False or not isinstance(opens, str):
        return False
    try:
        return parse_iso(opens).astimezone(MARKET_TZ).date() > today
    except ValueError:
        return False


def stocks_trade(moment: datetime | None = None) -> bool:
    """Whether stocks trade at all, in the regular session or the hours around it: 4:00 to 20:00 in
    New York on a weekday. Holidays are not modelled here either."""
    local = (moment or utcnow()).astimezone(MARKET_TZ)
    return local.weekday() < 5 and EXTENDED_OPEN <= local.time() < EXTENDED_CLOSE


def is_extended_hours(moment: datetime | None = None) -> bool:
    """Before or after the regular session, while stocks still trade: 4:00 to 9:30 and 16:00 to 20:00."""
    return stocks_trade(moment) and not is_market_open(moment)


def night_began(moment: datetime | None = None) -> datetime | None:
    """When the night session under way began: 20:00 in New York on the evening before, for a night
    that runs until 4:00 - Sunday's to Thursday's. None outside those hours.

    That is the clock's share of it. A night before a holiday has no session, and which nights those
    are is the broker's to say: whoever acts on a night asks its clock as well.
    """
    local = (moment or utcnow()).astimezone(MARKET_TZ)
    if local.time() >= EXTENDED_CLOSE:
        evening = local
    elif local.time() < EXTENDED_OPEN:
        evening = local - timedelta(days=1)
    else:
        return None
    if evening.weekday() in (4, 5):  # Friday's and Saturday's evenings begin none
        return None
    return evening.replace(hour=EXTENDED_CLOSE.hour, minute=0, second=0, microsecond=0)


def is_overnight(moment: datetime | None = None) -> bool:
    """In the night session by the clock: 20:00 to 4:00, from Sunday evening to Friday morning."""
    return night_began(moment) is not None


def trade_day(moment: datetime | None = None) -> date:
    """The day a trade made at ``moment`` belongs to: the one it is in New York, and from 20:00 the
    next - what trades in the night is the coming day's, never the finished one's, and Sunday
    evening's is Monday's. ``market_day`` is the calendar's day and stays so."""
    local = (moment or utcnow()).astimezone(MARKET_TZ)
    return (local + timedelta(hours=24 - EXTENDED_CLOSE.hour)).date()


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def finite(value: object) -> float | None:
    """Coerce provider values (strings, None, NaN) to a float or None."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def cents(value: float) -> float:
    """A price in whole cents; stocks under a dollar trade in hundredths of a cent."""
    return round(value, 2 if value >= 1 else 4)


def rounded(value: float | None, digits: int = 2) -> float | None:
    return None if value is None or not math.isfinite(value) else round(float(value), digits)


def pct_change(current: float | None, base: float | None) -> float | None:
    if current is None or base is None or base == 0:
        return None
    return (current / base - 1.0) * 100.0


def usd_zh(amount: float | None) -> str:
    """Dollar amounts the way Chinese readers count them: 万 / 亿 / 万亿."""
    if amount is None:
        return "未知"
    sign, size = ("-" if amount < 0 else ""), abs(amount)
    for unit, scale in (("万亿", 1e12), ("亿", 1e8), ("万", 1e4)):
        if size >= scale:
            return f"{sign}{size / scale:.4g} {unit}美元"
    return f"{sign}{size:.0f} 美元"


def usd_said(amount: float) -> str:
    """A dollar amount in the reader's language: as ``usd_zh`` counts it in Chinese, and in English
    "$2.71T", "$237M" or, under a million, "$12,345"."""
    if wording.language() == wording.SOURCE:
        return usd_zh(amount)
    sign, size = ("-" if amount < 0 else ""), abs(amount)
    figure = float(f"{size:.3g}")  # three figures before the unit, so that 999.9 million is $1B, not $1000M
    for unit, scale in (("T", 1e12), ("B", 1e9), ("M", 1e6)):
        if figure >= scale:
            return f"{sign}${figure / scale:g}{unit}"
    return f"{sign}${size:,.0f}"


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


# Article bodies have their own ceiling. Short summaries and general HTML keep the smaller budget.
ARTICLE_CHARS = 240_000


def article_text(markup: str, title: str) -> str:
    """Keep speaker boundaries where the publisher has marked a transcript."""
    transcript = re.search(
        r"transcript|(?:earnings|conference|analyst) call|电话会|实录|业绩会|业绩说明会", title, re.I
    )
    return html_to_text(markup, ARTICLE_CHARS, paragraphs=bool(transcript))


def html_to_text(markup: str, limit: int = 6000, *, paragraphs: bool = False) -> str:
    """Strip tags from provider HTML and collapse whitespace."""
    if not markup:
        return ""
    extractor = _TextExtractor()
    if paragraphs:
        markup = re.sub(r"<(?:br\b[^>]*|/(?:p|li|tr|div)\s*)>", "\n", markup, flags=re.I)
    extractor.feed(markup)
    body = unescape(" ".join(extractor.parts))
    if paragraphs:
        return "\n".join(" ".join(line.split()) for line in body.splitlines() if line.strip())[:limit]
    return " ".join(body.split())[:limit]
