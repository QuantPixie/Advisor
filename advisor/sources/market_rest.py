"""Small helpers shared by the FMP and EODHD read-only HTTP adapters."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, tzinfo
from hashlib import sha256
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import wording
from ..util import finite, iso, pct_change
from . import Http, SourceError
from .restmarket import epoch, ohlcv
from .restmarket import positive as positive

timestamp = epoch


class MarketRest:
    """Rate-limited JSON requests using a provider key in the query string."""

    def __init__(self, http: Http, name: str, rate: int) -> None:
        self._http, self._name, self._rate = http, name, rate
        self._started: deque[float] = deque()
        self._blocked: dict[str, float] = {}

    async def read(self, url: str, params: dict[str, Any], *, group: str = "") -> httpx.Response:
        async def pace() -> None:
            while True:
                now = time.monotonic()
                if max(self._blocked.get(group, 0), self._blocked.get("", 0)) > now:
                    raise SourceError(self._name, wording.say("请求过于频繁或额度已用完"), 429)
                while self._started and now - self._started[0] >= 60:
                    self._started.popleft()
                if len(self._started) < self._rate:
                    self._started.append(now)
                    return
                await asyncio.sleep(60 - (now - self._started[0]))

        await pace()
        # Credentials are in the query string, so never follow redirects or expose the response body.
        return await self._http.request(
            "GET",
            url,
            params=params,
            source=self._name,
            follow_redirects=False,
            return_statuses=(429,),
            before_retry=pace,
        )

    def limited(self, response: httpx.Response, *, group: str = "", wait: float = 60) -> SourceError:
        delay = finite(response.headers.get("Retry-After"))
        backoff = time.monotonic() + (max(1, delay) if delay is not None else wait)
        self._blocked[group] = max(self._blocked.get(group, 0), backoff)
        return SourceError(self._name, wording.say("请求过于频繁或额度已用完"), 429)

    def json(self, response: httpx.Response) -> Any:
        if not response.is_success:
            raise SourceError(self._name, f"HTTP {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as error:
            raise SourceError(self._name, wording.say("无法识别行情源的答复")) from error


def dated(value: Any, zone: tzinfo = UTC) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=zone)


def quote_row(price: float, previous: float | None, volume: Any, stamp: datetime) -> dict[str, Any]:
    return {
        "price": price,
        "prev_close": previous,
        "change_pct": pct_change(price, previous),
        "day_volume": finite(volume),
        "as_of": iso(stamp),
    }


def bar(key: int | str, row: dict[str, Any]) -> list[Any] | None:
    values = ohlcv([row.get("open"), row.get("high"), row.get("low"), row.get("close"), row.get("volume")])
    return [key, *values] if values is not None else None


def aggregate(rows: Iterable[list[Any]], bucket: Callable[[Any], int | str]) -> list[list[Any]]:
    """Fold chronologically sorted, complete OHLCV bars."""
    found: dict[int | str, list[Any]] = {}
    for at, opened, high, low, close, volume in rows:
        key = bucket(at)
        earlier = found.get(key)
        if earlier is None:
            found[key] = [key, opened, high, low, close, volume]
            continue
        earlier[2], earlier[3] = max(earlier[2], high), min(earlier[3], low)
        earlier[4], earlier[5] = close, earlier[5] + volume
    return list(found.values())


def article(
    source: str,
    url: Any,
    title: Any,
    summary: Any,
    at: datetime | None,
    since: datetime,
    symbols: list[str],
    publisher: Any = None,
) -> dict[str, Any] | None:
    if at is None or at < since or not isinstance(url, str) or not isinstance(title, str):
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme not in ("https", "http") or not host or not title.strip():
        return None
    return {
        "uid": f"{source}:{sha256(url.encode()).hexdigest()}",
        "source": source,
        "publisher": publisher if isinstance(publisher, str) and publisher else host,
        "title": title,
        "summary": summary[:700] if isinstance(summary, str) else "",
        "content": "",
        "url": url,
        "published_at": iso(at),
        "symbols": symbols,
    }


def add_article(stored: dict[str, dict[str, Any]], story: dict[str, Any]) -> None:
    current = stored.setdefault(story["uid"], story)
    current["symbols"] = sorted(set(current["symbols"]) | set(story["symbols"]))
