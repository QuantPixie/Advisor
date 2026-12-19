"""Shared checks for the small REST market adapters."""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from datetime import time as day_time
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx

from .. import wording
from ..util import MARKET_TZ, finite, parse_iso
from . import Http, SourceError

_QUOTA = "行情请求已达到套餐额度，请稍后再试"
_BAD_REPLY = "行情接口的答复无法识别"
_EMPTY_QUOTE = "行情源没有返回 SPY 的报价"
_BAD_INTERVAL = "这个行情源不支持所选 K 线周期"
T = TypeVar("T")


class RequestBudget:
    """A local rolling limit; upstream still counts the key's use from other processes."""

    def __init__(self, source: str, *windows: tuple[int, int]) -> None:
        self.source = source
        self._windows = [(seconds, maximum, deque()) for seconds, maximum in windows]

    def check(self, credits: int) -> None:
        if credits < 1:
            raise ValueError("invalid request cost")
        now = time.monotonic()
        for seconds, maximum, calls in self._windows:
            while calls and now - calls[0] >= seconds:
                calls.popleft()
            if len(calls) + credits > maximum:
                raise SourceError(self.source, wording.say(_QUOTA), 429)

    def spend(self, credits: int = 1) -> None:
        self.check(credits)
        now = time.monotonic()
        for _, _, calls in self._windows:
            calls.extend([now] * credits)


def token(value: str) -> str:
    value = value.strip()
    if not value or not value.isascii() or any(not char.isprintable() or char.isspace() for char in value):
        raise ValueError(wording.say("API 密钥里不能有空格或换行"))
    return value


def minute_limit(value: str) -> int | None:
    if not value.strip():
        return None
    try:
        limit = int(value)
    except ValueError:
        limit = 0
    if not 1 <= limit <= 100_000:
        raise ValueError(wording.say("每分钟额度必须是 1 至 100000 之间的整数"))
    return limit


def is_limit(message: str) -> bool:
    return any(
        fragment in message.lower()
        for fragment in (
            "rate limit",
            "quota",
            "too many requests",
            "api credits",
            "calls per minute",
            "requests per day",
            "requests per minute",
            "higher api call volume",
        )
    )


async def read_response(
    http: Http, source: str, url: str, budget: RequestBudget, *, credits: int = 1, **kwargs: Any
) -> httpx.Response:
    """Count each HTTP read and keep upstream response bodies and credentials out of error messages."""
    budget.spend(credits)
    response = await http.request(
        "GET", url, source=source, attempts=1, return_statuses=(429,), follow_redirects=False, **kwargs
    )
    status = response.status_code
    if not 200 <= status < 300:
        if status == 429 or (status in (400, 403) and is_limit(response.text)):
            raise SourceError(source, wording.say(_QUOTA), 429)
        raise SourceError(source, f"HTTP {status}", status)
    return response


def response_json(response: httpx.Response, source: str) -> Any:
    try:
        return response.json()
    except ValueError as error:
        raise SourceError(source, wording.say(_BAD_REPLY)) from error


async def read_json(http: Http, source: str, url: str, budget: RequestBudget, **kwargs: Any) -> Any:
    return response_json(await read_response(http, source, url, budget, **kwargs), source)


def mover(symbol: Any, price: Any, change: Any, *, activity: Any = None) -> dict[str, Any] | None:
    """Use percentage points as reported by the ranking, without computing a new order."""
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        return None
    value = positive(price)
    percent = finite(str(change).strip().removesuffix("%"))
    if value is None or percent is None:
        # Some overnight activity lists still give volume but reset every price and change to zero.
        if positive(activity) is not None:
            return {"symbol": symbol, "price": value, "percent_change": None}
        return None
    return {"symbol": symbol, "price": value, "percent_change": percent}


def records(payload: Any, source: str) -> list[dict[str, Any]]:
    rows = expect(payload, list, source)
    if any(not isinstance(row, dict) for row in rows):
        raise SourceError(source, wording.say(_BAD_REPLY))
    return rows


def ohlcv(values: list[Any]) -> list[float] | None:
    """Drop malformed bars before consumers compare highs, lows or volumes."""
    opened, high, low, closed, volume = [finite(value) for value in values]
    if opened is None or high is None or low is None or closed is None or volume is None:
        return None
    if min(opened, high, low, closed) <= 0 or volume < 0:
        return None
    return [opened, high, low, closed, volume]


def expect[T](payload: Any, shape: type[T], source: str) -> T:
    if not isinstance(payload, shape):
        raise SourceError(source, wording.say(_BAD_REPLY))
    return payload


async def symbol_reads[T](
    symbols: list[str], read: Callable[[str], Awaitable[T]], missing: T
) -> dict[str, T]:
    """A missing symbol leaves the rest alone. Preserve data read before a quota or remote failure."""
    found: dict[str, T] = {}
    refusal: SourceError | None = None
    for symbol in dict.fromkeys(symbols):
        try:
            found[symbol] = await read(symbol)
        except SourceError as error:
            if error.status in (401, 403):
                raise
            if error.status != 404:
                refusal = error
            if error.status == 429:
                break
    if refusal and not any(found.values()):
        raise refusal
    return {symbol: found.get(symbol, missing) for symbol in symbols}


def check_quote(quotes: dict, source: str) -> None:
    if "SPY" not in quotes:
        raise SourceError(source, wording.say(_EMPTY_QUOTE))


def first_day(start: date | datetime) -> date:
    return start.astimezone(MARKET_TZ).date() if isinstance(start, datetime) else start


def first_moment(start: date | datetime) -> datetime:
    return start if isinstance(start, datetime) else datetime.combine(start, day_time(), MARKET_TZ)


def positive(value: Any) -> float | None:
    number = finite(value)
    return number if number is not None and number > 0 else None


def moment(value: Any) -> datetime | None:
    try:
        return parse_iso(value) if isinstance(value, str) else None
    except ValueError:
        return None


def epoch(value: Any) -> datetime | None:
    stamp = positive(value)
    try:
        return datetime.fromtimestamp(stamp, UTC) if stamp else None
    except (OverflowError, OSError, ValueError):
        return None


def news_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        address = urlsplit(value)
        if address.scheme in ("http", "https") and address.hostname and address.username is None:
            return value
    except ValueError:
        pass
    return None
