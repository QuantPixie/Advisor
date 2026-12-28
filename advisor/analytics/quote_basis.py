"""What the latest price is, when it was made, and which regular close is known for certain.

The latest trade goes on moving after the bell and before the open, so it is never taken for a close.
Nothing missing is filled in: a price without its time has no session, whatever the clock says now.
The calendar is the scheduled one (full holidays and one o'clock closes); an unscheduled closure is
not known here, and nothing here decides whether an order can go.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from ..alert_calendar import day_off
from ..util import (
    EARLY_CLOSE,
    EXTENDED_CLOSE,
    EXTENDED_OPEN,
    MARKET_CLOSE,
    MARKET_OPEN,
    MARKET_TZ,
    closes_early,
    finite,
    iso,
    night_began,
    trade_day,
)

SETTLES = timedelta(minutes=5)  # the closing auction prints after the bell; as ``regular_closes`` waits
CLOCK_SKEW = timedelta(minutes=2)  # a time further ahead of ours than this is not believed
EARLY_EXTENDED_CLOSE = time(17, 0)


def session_end(day: date) -> datetime | None:
    """When the regular session of ``day`` is scheduled to end; None on a day without one."""
    if day_off(day):
        return None
    return datetime.combine(day, EARLY_CLOSE if closes_early(day) else MARKET_CLOSE, MARKET_TZ)


def phase(moment: datetime) -> str:
    """pre_market, regular, after_hours, overnight or closed, by the scheduled calendar."""
    local = moment.astimezone(MARKET_TZ)
    if night_began(moment) is not None:
        return "closed" if day_off(trade_day(moment)) else "overnight"
    end = session_end(local.date())
    if end is None or local.time() < EXTENDED_OPEN:
        return "closed"
    if local.time() < MARKET_OPEN:
        return "pre_market"
    if local < end:
        return "regular"
    last = EARLY_EXTENDED_CLOSE if closes_early(local.date()) else EXTENDED_CLOSE
    return "after_hours" if local.time() < last else "closed"


def last_completed_session(moment: datetime) -> date:
    day = moment.astimezone(MARKET_TZ).date()
    while (end := session_end(day)) is None or moment < end:
        day -= timedelta(days=1)
    return day


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def _observed(stamp: object, vendor_day: object, now: datetime) -> tuple[datetime | None, date | None, str]:
    """(time, New York date, precision). A bare date often comes as midnight: New York's names its day,
    and midnight UTC may be the day before in New York or the date meant, so it says neither."""
    if stamp is None or stamp == "":
        day = _day(vendor_day)
        return (None, day, "date") if day else (None, None, "missing")
    if day := _day(stamp):
        return None, day, "date"
    try:
        moment = datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        return None, None, "invalid"
    if moment > now + CLOCK_SKEW:
        return None, None, "future"
    if moment.astimezone(UTC).time() == time.min:
        return None, None, "ambiguous"
    local = moment.astimezone(MARKET_TZ)
    if local.time() == time.min:
        return None, local.date(), "date"
    return moment, local.date(), "time"


def _same(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return False
    return abs(left - right) < (0.005 if min(left, right) >= 1 else 0.00005)


def quote_basis(
    *,
    price: float | None,
    price_origin: str,
    quote: dict[str, Any] | None,
    quote_read_at: datetime | None,
    quote_source: str | None,
    quote_feed: str | None,
    bars: list[list[Any]],
    bars_read_on: str,
    bars_source: str | None,
    previous_close: float | None,
    previous_day: str | None,
    now: datetime,
) -> dict[str, Any]:
    """The basis of ``price``, for a model and a page to read. Keys and values are machine words.

    ``price_origin`` is ``quote`` or ``daily_bar`` (the last of ``bars``, where no quote could be
    used). ``bars`` are the history as fetched, without the live quote folded in. ``quote_read_at``
    is when the quote was asked for, which dates its ``close``; it never dates the price itself.

    A close is confirmed in one of two ways: the consolidated quote's own closing price, asked for
    after the auction has settled, or a finished day's bar that the quote's previous close agrees
    with. Daily history alone is not enough, since most sources adjust it for dividends.
    """
    quote, today = quote or {}, now.astimezone(MARKET_TZ).date()
    price = finite(price)
    if price_origin == "quote":
        at, on, precision = _observed(quote.get("as_of"), quote.get("trading_day"), now)
    else:
        at, on = None, _day(bars[-1][0]) if bars else None
        precision = "date" if on else "missing"

    single_venue = "iex" in (quote_feed or "").lower()
    read_on = _day(bars_read_on)
    over = min(today, read_on) if read_on else None  # a bar of the day it was fetched may be unfinished
    finished = [bar for bar in bars if over and (day := _day(bar[0])) and day < over and not day_off(day)]
    confirmed = None
    vendor_previous = finite(quote.get("prev_close"))
    if finished and not single_venue and _same(finite(finished[-1][4]), vendor_previous):
        confirmed = {
            "price": vendor_previous,
            "date": finished[-1][0],
            "evidence": "quote_previous_close_and_daily_bar",
            "source": quote_source,
            "history_source": bars_source,
        }
    closing = finite(quote.get("close"))
    if closing and quote_read_at and (quote_feed or "").lower() == "sip":
        read_day = quote_read_at.astimezone(MARKET_TZ).date()
        end = session_end(read_day)
        if end and quote_read_at >= end + SETTLES:
            confirmed = {
                "price": closing,
                "date": read_day.isoformat(),
                "evidence": "quote_regular_close",
                "source": quote_source,
                "history_source": None,
            }

    expected = last_completed_session(now).isoformat()
    if confirmed:
        confirmed["is_latest_completed_session"] = confirmed["date"] == expected
    session = trade_day(at) if at else on
    session = session if session and not day_off(session) else None
    previous = finite(previous_close)
    dated = previous_day
    if dated is None and confirmed and _same(previous, confirmed["price"]):
        dated = confirmed["date"]
    return {
        "evaluated_at": iso(now),
        "evaluated_new_york_date": today.isoformat(),
        "evaluated_phase": phase(now),
        "calendar": "scheduled_nyse",
        "last_completed_session": expected,
        "latest_price": {
            "price": price,
            "origin": price_origin if price is not None else None,
            "source": quote_source if price_origin == "quote" else bars_source,
            "feed": quote_feed if price_origin == "quote" else None,
            "observed_at": iso(at) if at else None,
            "time_precision": precision,
            "new_york_date": on.isoformat() if on else None,
            "session_date": session.isoformat() if session else None,
            "phase": phase(at) if at else "unknown",
            # None: the close of that session is not confirmed, so there is no saying.
            "equals_confirmed_close": _same(price, confirmed["price"])
            if confirmed and session and confirmed["date"] == session.isoformat()
            else None,
        },
        "last_confirmed_close": confirmed,
        "previous_close": {
            "price": previous,
            "date": dated,
            "confirmed": bool(
                confirmed and dated == confirmed["date"] and _same(previous, confirmed["price"])
            ),
        },
    }


# --- what a text says of it ------------------------------------------------------------------

_NUMBER = r"(?:US)?[$＄]?\s*(?<![\d.,])(?P<price>\d++(?:,\d{3}(?!\d))*+(?:\.\d++)?+)"
_NOT_A_LEVEL = (
    r"(?!\s*(?:美元|元|USD|dollars)?\s*"
    r"(?:[%％‰]|以上|以下|之上|之下|上方|下方|附近|左右|上下|[-–—~～至到]\s*[$＄]?\d))"
)
_ZH_DATE = r"(?:(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{2}-\d{2})"
_ZH_DAY = rf"(?P<day>今日|今天|当日|当天|本日|最新|{_ZH_DATE})\s*的?\s*(?:正式|官方|常规)?"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_EN_DATE = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,\s*\d{4})?"
_CLAIMS = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        rf"{_ZH_DAY}(?:收盘价格?|收盘|收盘报|收于|收在|收报)\s*(?:为|是|报|在|于|:|：)?\s*{_NUMBER}{_NOT_A_LEVEL}",
        rf"{_ZH_DAY}(?:上涨|下跌|涨|跌)\s*\d+(?:\.\d+)?[%％][，,]\s*收(?:在|于|报)\s*{_NUMBER}{_NOT_A_LEVEL}",
        rf"{_ZH_DAY}收[涨跌]\s*(?:约)?\d+(?:\.\d+)?[%％][，,]\s*报\s*{_NUMBER}{_NOT_A_LEVEL}",
        rf"{_NUMBER}\s*(?:美元|元)的(?P<day>)(?:常规)?收盘价(?:已|较|比|对应|反映)",
        rf"{_NUMBER}\s*(?:美元|元)?\s*(?:[（(]\s*(?:即|为|是)?|就是|即为|即|为|是)\s*{_ZH_DAY}收盘价"
        r"(?!格?\s*(?:[后前的上下]|为|是|报|:|：|[$＄]?\d))",
        rf"\bclosed\s+(?P<day>today|on\s+{_EN_DATE})\s+at\s+{_NUMBER}{_NOT_A_LEVEL}",
        rf"\bclosed\s+at\s+{_NUMBER}\s+(?P<day>today|on\s+{_EN_DATE})\b",
        rf"\b(?P<day>today['’]s|(?:the\s+)?latest)\s+(?:official\s+|regular\s+)?clos(?:e|ing\s+price)\s+"
        rf"(?:of|was|is)\s+{_NUMBER}{_NOT_A_LEVEL}",
    )
)
# Conditions, plans, denials, other days and other people's words. Any of them leaves the sentence alone.
_ASIDE = re.compile(
    r"[“”\"「」『』]|如|若|一旦|只要|除非|假设|假如|倘|需|须|必须|要求|等待|等到|将|会|预计|预期|目标|计划|触发|条件|情景|"
    r"站上|站稳|跌破|突破|高于|低于|不是|并非|而非|不能|不应|未|没有|尚|误|据|报道|表示|写道|称|昨|前一|上一|上个|"
    r"\b(?:if|when|once|unless|until|whether|should|would|could|may(?!\s+\d)|might|will|must|needs?|targets?|plans?|"
    r"triggers?|above|below|over|under|not|never|rather|instead|report(?:s|ed)?|said|says|according|"
    r"yesterday|previous|prior|assum\w+|expect\w*|scenario)\b|n['’]t\b",
    re.I,
)
_SENTENCES = re.compile(r"[。！？!?；;\n]+|\.(?=\s|$)(?<!\b[A-Z][a-z]{2}\.)")
_ANY_DATE = re.compile(rf"{_ZH_DATE}|\b{_EN_DATE}", re.I)


def eastern(stamp: str | None) -> str | None:
    """Use the source offset, including across midnight. A date alone has no session."""
    try:
        moment = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None
    if moment is None or moment.tzinfo is None:
        return None
    return moment.astimezone(MARKET_TZ).isoformat(timespec="seconds")


def displaced_news(text: str, items: list[dict], at: datetime) -> bool:
    """An already reported after-hours story dated tomorrow by reading its UTC date as New York's."""
    local = at.astimezone(MARKET_TZ).date()
    by_ref = {r["ref"]: r.get("published_et") for r in items}
    for sentence in _SENTENCES.split(text):
        # Qualify the reporting verb itself. Its object can discuss a *planned* cancellation.
        report = re.search(r"盘后[^。；]{0,20}?(?:报道|转述|发布|披露|宣布)了", sentence)
        if not report or re.search(r"将|如果|预计|可能|若|拟|计划|[“”「」]", sentence[: report.end()]):
            continue
        for ref in re.findall(r"\[(n\d+)\]", sentence):
            stamp = by_ref.get(ref)
            if not stamp:
                continue
            moment = datetime.fromisoformat(stamp)
            utc = moment.astimezone(UTC).date()
            if not (moment <= at and moment.date() == local < utc and phase(moment) == "after_hours"):
                continue
            when = rf"(?:{utc.year}年)?0?{utc.month}月0?{utc.day}日"
            if re.search(rf"(?<!\d){when}盘后[^。；]{{0,20}}(?:报道|转述|发布|披露|宣布)了", sentence):
                return True
    return False


def _named_day(text: str, today: date) -> date | None:
    """A date as written; without a year, the latest such day that is not ahead of ``today``."""
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if word := re.search(r"[A-Za-z]{3}", text):
        numbers = [*numbers[1:], _MONTHS.index(word[0].lower()) + 1, numbers[0]]
    try:
        if len(numbers) == 3:
            return date(*numbers)
        found = date(today.year, *numbers)
        return found if found <= today else date(today.year - 1, *numbers)
    except ValueError:
        return None


def close_conflicts(
    text: str, basis: dict[str, Any] | None, *, written_at: datetime | None = None
) -> list[dict[str, Any]]:
    """Where ``text`` gives the latest price as a known official close, and the basis proves it is not.

    Only a plain statement of the very price in ``basis`` counts, and only against proof: the latest
    completed session's confirmed close is another price, or the session was still on. An unconfirmed
    close is no contradiction, so an empty answer does not say that the text is right.
    ``written_at`` is when the text was written, if the bell may have rung since the price was read.
    """
    latest = (basis or {}).get("latest_price") or {}
    price = latest.get("price")
    if not text or basis is None or price is None or latest.get("origin") != "quote":
        return []
    known = basis.get("last_confirmed_close")
    if known and _same(price, known["price"]):
        return []  # whichever day is meant, the figure is a real close
    proof = known if known and known["is_latest_completed_session"] else None
    today = date.fromisoformat(basis["evaluated_new_york_date"])
    in_session = (
        basis["evaluated_phase"] == latest["phase"] == "regular"
        and latest["new_york_date"] == today.isoformat()
        and not _same(price, (basis.get("previous_close") or {}).get("price"))
    )
    if in_session and written_at is not None:
        local = written_at.astimezone(MARKET_TZ)
        in_session = local.date() == today and phase(written_at) == "regular"
    if proof is None and not in_session:
        return []

    found: list[dict[str, Any]] = []
    for sentence in _SENTENCES.split(text):
        if _ASIDE.search(sentence):
            continue
        dates = {_named_day(match[0], today) for match in _ANY_DATE.finditer(sentence)}
        proven = {date.fromisoformat(proof["date"])} if proof else set()
        if dates - proven - ({today} if in_session else set()):
            continue  # the sentence speaks of another day
        for pattern in _CLAIMS:
            for claim in pattern.finditer(sentence):
                if not _same(float(claim["price"].replace(",", "")), price):
                    continue
                if not claim["day"] and not (
                    proof
                    and latest.get("new_york_date") == proof["date"]
                    and latest["phase"] == "after_hours"
                ):
                    continue
                said = _ANY_DATE.search(claim["day"])
                day = _named_day(said[0], today) if said else None
                differs = proof is not None and (day is None or day in proven)
                found.append(
                    {
                        "code": "latest_price_called_official_close",
                        "reason": "differs_from_confirmed_close" if differs else "session_not_closed",
                        "claim": claim[0].strip(),
                        "price": price,
                        "observed_at": latest["observed_at"],
                        "phase": latest["phase"],
                        "confirmed_close": proof["price"] if differs and proof else None,
                        "confirmed_close_date": proof["date"] if differs and proof else None,
                    }
                )
    return found
