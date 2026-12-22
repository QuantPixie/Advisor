"""Keyless news: the Google News RSS feed, which aggregates most publishers per company."""

from __future__ import annotations

import hashlib
import re
from asyncio import Lock, sleep
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Any
from urllib.parse import quote_plus
from xml.etree import ElementTree

from ..util import finite, iso, utcnow
from . import Http, SourceError, ensure_ok

GOOGLE_NEWS = "google_news"
GOOGLE_NEWS_URL = "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
GOOGLE_SPACING = 1.0
GOOGLE_SHORT_RETRIES = (10.0, 30.0)
GOOGLE_BACKOFF = 60.0
GOOGLE_MAX_BACKOFF = 900.0
COMPANY_SUFFIX = re.compile(
    r"[,.]?\s+(inc|corp|corporation|co|ltd|plc|holdings?|group|company|n\.?v|s\.?a|ag|se|limited|"
    r"class [a-c]|common stock|american depositary shares?|ads|/[a-z]{2,3}/?)\.?$",
    re.IGNORECASE,
)


def short_company_name(name: str) -> str:
    """'NVIDIA CORP' -> 'NVIDIA'; used to make news queries less ambiguous than a bare ticker."""
    shortened = name.strip()
    for _ in range(3):
        trimmed = COMPANY_SUFFIX.sub("", shortened).strip()
        if trimmed == shortened:
            break
        shortened = trimmed
    return shortened


def _parse_feed(xml_text: str, source: str) -> list[ElementTree.Element]:
    try:
        return ElementTree.fromstring(xml_text).findall("./channel/item")
    except ElementTree.ParseError as error:
        raise SourceError(source, f"malformed feed ({error})") from error


def _published(item: ElementTree.Element) -> datetime | None:
    try:
        return parsedate_to_datetime(item.findtext("pubDate") or "")
    except (TypeError, ValueError):
        return None


def _headline(item: ElementTree.Element) -> tuple[str, str]:
    """(title, publisher). Google ends every title with the publisher's name."""
    title = (item.findtext("title") or "").strip()
    publisher = (item.findtext("source") or "").strip()
    if publisher and title.endswith(f" - {publisher}"):
        title = title[: -len(publisher) - 3].strip()
    return title, publisher


def _retry_after(value: str) -> float:
    """An HTTP Retry-After can be a delay in seconds or an absolute date."""
    if (delay := finite(value)) is not None:
        return delay
    try:
        moment = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return 0.0
    return ((moment if moment.tzinfo else moment.replace(tzinfo=UTC)) - utcnow()).total_seconds()


class Rss:
    name = GOOGLE_NEWS
    label = "Google News"

    def __init__(self, http: Http) -> None:
        self._http = http
        self._lock = Lock()
        self._next_request = self._blocked_until = 0.0
        self._backoff = GOOGLE_BACKOFF

    async def _google_text(self, query: str) -> str:
        # Polling, backfills and on-demand headlines share this gate. Only one request can be
        # in flight, and queued symbols cannot jump ahead while a query waits to retry.
        async with self._lock:
            if monotonic() < self._blocked_until:
                raise SourceError(GOOGLE_NEWS, "HTTP 429", 429)
            url = GOOGLE_NEWS_URL.format(query=query)
            for short_delay in (*GOOGLE_SHORT_RETRIES, None):
                if (wait := self._next_request - monotonic()) > 0:
                    await sleep(wait)
                self._next_request = monotonic() + GOOGLE_SPACING
                response = await self._http.request("GET", url, source=GOOGLE_NEWS, return_statuses=(429,))
                if response.status_code != 429:
                    ensure_ok(response, GOOGLE_NEWS)
                    self._backoff = GOOGLE_BACKOFF
                    return response.text

                retry_after = _retry_after(response.headers.get("Retry-After", ""))
                # A longer wait belongs in the shared cooldown, not under the request lock.
                if short_delay is None or retry_after > GOOGLE_SHORT_RETRIES[-1]:
                    break
                delay = retry_after if retry_after > 0 else short_delay
                self._next_request = max(self._next_request, monotonic() + delay)

            self._blocked_until = monotonic() + max(self._backoff, retry_after)
            self._backoff = min(self._backoff * 2, GOOGLE_MAX_BACKOFF)
            raise SourceError(GOOGLE_NEWS, "HTTP 429", 429)

    async def event_search(self, query: str) -> list[dict]:
        """One public query through the same rate limiter as ordinary headline collection. ``key`` is
        the title as the feed spells it. All results are given, in the order of the feed."""
        xml = await self._google_text(quote_plus(f"({query}) when:1d"))
        found = []
        for item in _parse_feed(xml, self.name):
            title, publisher = _headline(item)
            stamp = _published(item)
            if title and stamp and stamp.tzinfo:
                url = (item.findtext("link") or "").partition("?")[0]
                if not re.fullmatch(r"https://news\.google\.com/rss/articles/[0-9a-zA-Z_-]{8,900}", url):
                    url = ""
                found.append(
                    {
                        "title": title[:320],
                        "publisher": publisher,
                        "published_at": iso(stamp),
                        "url": url,
                        "key": (item.findtext("title") or "").strip()[:320],
                    }
                )
        return found

    async def google_news(
        self, symbol: str, company: str, since: datetime, days: int
    ) -> list[dict[str, Any]]:
        name = short_company_name(company)
        subject = f'"{name}" OR {symbol}' if name and name.upper() != symbol else symbol
        query = quote_plus(f"({subject}) stock when:{max(1, days)}d")
        xml_text = await self._google_text(query)
        articles = []
        for item in _parse_feed(xml_text, GOOGLE_NEWS):
            published = _published(item)
            title, publisher = _headline(item)
            if published is None or published < since or not title:
                continue
            guid = item.findtext("guid") or item.findtext("link") or title
            articles.append(
                {
                    "uid": "gnews:" + hashlib.sha1(guid.encode()).hexdigest()[:20],
                    "source": GOOGLE_NEWS,
                    "publisher": publisher,
                    "title": title,
                    "summary": "",
                    "url": item.findtext("link") or "",
                    "published_at": iso(published),
                    "symbols": [symbol],
                }
            )
        return articles
