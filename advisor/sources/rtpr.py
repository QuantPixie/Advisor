"""RTPR Wire, https://rtpr.io/docs and /terms (2026-12-16).

Signed links stay in memory. An enabled feed exposes only the dated symbol and
headline. A link is neither a document nor proof of its contents. A pushed headline
is the only text there is: it is kept as it first arrived, and a later push of the
same release under other words is a revision nothing may be decided on.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

from websockets.exceptions import ConnectionClosed, InvalidStatus

from .. import wording
from ..util import iso, parse_iso, utcnow
from . import Http, SourceError
from .restmarket import token
from .wire import socket

FEED = "https://api.rtpr.io/feed/articles"
ALERTS = "wss://ws.rtpr.io/ws-alerts"
TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,14}")
KEEP = 40
WIRE_FORM = "RTPR+8-K"
HEADLINE_FORM = "RTPR"  # a pushed headline alone, signed for separately
HEADLINE_SOURCE = "rtpr_wire"
HEADLINE_MAX = 600  # a longer one was cut here, and what was cut may have qualified it


def article(link: dict[str, str]) -> dict:
    """An opaque path identifies a release across alerts and renewed link signatures."""
    uid = hashlib.sha256(urlsplit(link["url"]).path.encode()).hexdigest()
    title = link["title"]
    if re.search(r"rtpr\.io|(?:^|[?&])(?:sig|apiKey)=", title, re.I):
        title = ""
    return dict(
        uid="rtpr:" + uid,
        source="rtpr",
        publisher="RTPR",
        symbols=[link["symbol"]],
        published_at=link["published_at"],
        title=title,
        summary="",
        content="",
        url="",
    )


def _link(row: Any) -> dict[str, str] | None:
    if not isinstance(row, dict):
        return None
    symbol = str(row.get("ticker", "")).upper()
    url = row.get("article_url")
    if not TICKER.fullmatch(symbol) or not isinstance(url, str) or len(url) > 4096:
        return None
    try:
        parts = urlsplit(url)
        when = datetime.fromisoformat(row["article_published_at"])
        if (
            parts.scheme != "https"
            or parts.netloc != "rtpr.io"
            or not parts.path.startswith("/a/")
            or not parts.path[3:]
            or when.tzinfo is None
        ):
            return None
        published = iso(when.astimezone(UTC))
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    headline = row.get("headline")
    return {
        "symbol": symbol,
        "published_at": published,
        "url": url,
        "title": headline.strip()[:HEADLINE_MAX] if isinstance(headline, str) else "",
    }


class Rtpr:
    name = "rtpr"
    label = "RTPR"

    def __init__(self, http: Http, api_key: str) -> None:
        self._http = http
        self._key = token(api_key)
        self.state = "off"
        self._recent: list[dict[str, str]] = []
        self._signals: dict[tuple[str, str], dict] = {}
        self._headlines: dict[tuple[str, str], str] = {}
        self._revised: set[tuple[str, str]] = set()

    async def recent(self, symbol: str, limit: int = 15) -> list[dict[str, str]]:
        return (await self._page(symbol, limit))[0]

    async def _page(self, symbol: str, limit: int, cursor: str = "") -> tuple[list[dict[str, str]], str]:
        if not TICKER.fullmatch(symbol):
            raise SourceError(self.name, wording.say("股票代码无效"))
        response = await self._http.request(
            "GET",
            f"{FEED}/{symbol}",
            source=self.name,
            attempts=1,
            follow_redirects=False,
            headers={"Authorization": "Bearer " + self._key},
            params={"limit": limit, **({"next_token": cursor} if cursor else {})},
        )
        if response.status_code != 200:
            # Neither response body nor URL is safe to echo.
            raise SourceError(self.name, f"HTTP {response.status_code}", response.status_code)
        try:
            payload = response.json()
            rows = payload["articles"]
            following = payload.get("next_token") or ""
            if not isinstance(rows, list) or not isinstance(following, str) or len(following) > 4096:
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise SourceError(self.name, wording.say("无法识别 RTPR 的新闻稿列表")) from None
        links = [item for row in rows[:limit] if (item := _link(row)) and item["symbol"] == symbol]
        if rows and not links:
            raise SourceError(self.name, wording.say("无法识别 RTPR 的新闻稿列表"))
        return links, following

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 1) -> list[dict]:
        result = []
        for symbol in sorted(set(symbols)):
            cursor = ""
            for _ in range(min(max_pages, 10)):
                links, following = await self._page(symbol, 50, cursor)
                result.extend(article(x) for x in links if parse_iso(x["published_at"]) >= since)
                if (
                    not following
                    or following == cursor
                    or any(parse_iso(x["published_at"]) < since for x in links)
                ):
                    break
                cursor = following
        return result

    def pushed(self, watched: set[str]) -> list[dict]:
        """Only a newly received, titled push can supply the extra gate on a signed 8-K watch,
        or be the headline a watch signed for headlines reads. The words are those of the first
        push: the same release pushed again in other words is marked revised and never read."""
        links = self.items(watched)
        if not links:
            return []
        row = article(links[0])
        if row["title"]:
            key = (links[0]["symbol"], row["uid"])
            self._signals.setdefault(
                key,
                {
                    "symbol": key[0],
                    "uid": row["uid"],
                    "published_at": row["published_at"],
                    "received_at": iso(utcnow()),
                },
            )
            if self._headlines.setdefault(key, row["title"]) != row["title"]:
                self._revised.add(key)
            if len(self._signals) > 512:
                self._forget(next(iter(self._signals)))
        return [row]

    def signals(self, symbol: str) -> list[dict]:
        return [dict(v) for (ticker, _), v in self._signals.items() if ticker == symbol]

    def headlines(self, symbol: str) -> list[dict]:
        """The titled pushes for one stock, each with the words it first arrived in. One since
        pushed again in other words is left out."""
        return [
            dict(v) | {"title": self._headlines[key]}
            for key, v in self._signals.items()
            if key[0] == symbol and key in self._headlines and key not in self._revised
        ]

    def headline(self, symbol: str, uid: str) -> str | None:
        key = (symbol, uid)
        return None if key in self._revised or key not in self._signals else self._headlines.get(key)

    def _forget(self, key: tuple[str, str]) -> None:
        self._signals.pop(key, None)
        self._headlines.pop(key, None)
        self._revised.discard(key)

    def clear(self) -> None:
        self._recent.clear()
        self._signals.clear()
        self._headlines.clear()
        self._revised.clear()
        self.state = "off"

    def items(self, watched: set[str]) -> list[dict[str, str]]:
        for key in [k for k in self._signals if k[0] not in watched]:
            self._forget(key)
        self._recent = [item for item in self._recent if item["symbol"] in watched]
        return list(self._recent)

    async def alerts(self, watched: Callable[[], set[str]]) -> AsyncIterator[None]:
        """One explicit connection. Account alert rules live at RTPR. Do not send a subscribe frame."""
        self.state = "connecting"
        try:
            async with socket(ALERTS + "?" + urlencode({"apiKey": self._key})) as ws:
                self.state = "live"
                while True:
                    async with asyncio.timeout(75):
                        raw = await ws.recv()
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("type") == "ping":
                        await ws.send('{"type":"pong"}')
                    elif msg.get("type") == "alert" and (link := _link(msg)) and link["symbol"] in watched():
                        # Signed links can change. The same release may arrive as an alert and a score.
                        path = urlsplit(link["url"]).path
                        self._recent = [
                            link,
                            *(
                                item
                                for item in self._recent
                                if item["symbol"] != link["symbol"] or urlsplit(item["url"]).path != path
                            ),
                        ][:KEEP]
                        yield None
        except ConnectionClosed as error:
            code = error.rcvd.code if error.rcvd else None
            self.state = "refused" if code in (4001, 4004) else "busy" if code and code >= 4000 else "down"
        except InvalidStatus as error:
            self.state = "refused" if error.response.status_code in (401, 403) else "down"
        finally:
            if self.state in ("connecting", "live"):
                self.state = "down"
