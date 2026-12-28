"""On-demand evidence for unplanned names. No ingest, monitoring or model-side browsing."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import roles, wording
from .analytics import cite, track
from .analytics.credibility import noise_reason
from .event_sources import safe_link
from .research import BENCHMARK
from .sources import SourceError
from .sources.rss import GOOGLE_NEWS, short_company_name
from .util import finite, iso, market_day, parse_iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

MAX_NAMES = 6
NEWS_AGE = timedelta(days=7)
FILING_AGE = timedelta(days=30)
LINK = re.compile(r"(?:https?://|www\.|(?:access_token|signature|api[_-]?key)=)", re.I)


def enabled(engine: Engine) -> bool:
    return engine.research.data_mode == "live" and roles.may_search(engine.settings["team"], "allocation")


def fresh(stamp: Any, age: timedelta, now: datetime, *, skew: int = 0) -> bool:
    if not isinstance(stamp, str):
        return False
    try:
        return (
            stamp != ""
            and (at := datetime.fromisoformat(stamp)).tzinfo is not None
            and (timedelta(seconds=-skew) <= now - at <= age)
        )
    except (ValueError, OverflowError):
        return False


def priced(row: dict) -> bool:
    return (finite(row.get("price")) or 0) > 0 and fresh(
        row.get("as_of"), timedelta(days=4), utcnow(), skew=30
    )


def _text(value: Any, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) and not LINK.search(value) else ""


def _mentions(title: str, symbol: str, name: str) -> bool:
    """A provider may already have filtered a multi-ticker list to just this name."""
    company = short_company_name(name)
    if (
        len(company) >= 3
        and company.upper() != symbol
        and re.search(rf"(?<!\w){re.escape(company)}(?!\w)", title, re.I)
    ):
        return True
    # Short plain words such as NOW, ALL, KEY need an explicit ticker marker.
    prefix = r"(?<!\w)" if len(symbol) >= 4 else r"(?:\$|\(|\b(?:NASDAQ|NYSE)\s*:\s*)"
    return bool(re.search(rf"{prefix}{re.escape(symbol)}(?!\w)", title))


def _source(row: dict, symbol: str, name: str, filing: bool, now: datetime) -> dict | None:
    """Only public links from this requested symbol's own batch. Never open a link here."""
    symbols = row.get("symbols")
    if not isinstance(symbols, list) or symbol not in symbols or row.get("source") == "rtpr":
        return None
    title, publisher = _text(row.get("title"), 320), _text(row.get("publisher"), 100)
    if (
        not title
        or not publisher
        or not fresh(row.get("published_at"), FILING_AGE if filing else NEWS_AGE, now)
    ):
        return None
    link = row.get("url")
    if not isinstance(link, str):
        return None
    if row.get("source") == GOOGLE_NEWS:
        if not re.fullmatch(
            r"https://news\.google\.com/rss/articles/[\w-]{8,900}(?:\?oc=5)?", link, re.ASCII
        ):
            return None
        link = link.partition("?")[0]
    if not safe_link(link):
        return None
    url = urlsplit(link)
    if (
        not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", url.netloc)
        or url.netloc.endswith((".local", ".internal", ".localhost", ".lan", ".home", ".arpa"))
        or not url.path.strip("/")
        or not link.isprintable()
    ):
        return None
    if filing:
        if (
            row.get("source") != "sec"
            or not link.startswith("https://www.sec.gov/Archives/edgar/data/")
            or not re.fullmatch(r"SEC 8-K[:：]\s*\S.+", title)
        ):
            return None
    elif noise_reason(title) or not _mentions(title, symbol, name):
        return None
    return {
        "kind": "filing" if filing else "headline",
        "publisher": publisher,
        "title": title,
        "url": link,
        "published_at": iso(parse_iso(row["published_at"])),
        "summary": _text(row.get("summary"), 400),
    }


async def _read(engine: Engine, symbol: str) -> list[dict]:
    """The SEC's filing index and enabled news feeds can succeed independently."""
    watch = engine.store.watch(symbol) or {}
    name = watch.get("name") or symbol
    now = utcnow()
    filings: list[dict] = []
    if engine.settings["sources"]["sec_filings"] and enabled(engine):
        try:
            async with asyncio.timeout(5):
                issuer = watch if watch.get("cik") else await engine.sec.lookup(symbol.replace(".", "-"))
                if (
                    issuer
                    and issuer.get("cik")
                    and enabled(engine)
                    and engine.settings["sources"]["sec_filings"]
                ):
                    name = issuer.get("name") or name
                    company = await engine.sec.company(symbol, issuer["cik"], now - FILING_AGE)
                    filings = company["articles"]
        except (TimeoutError, SourceError):
            pass
    if not enabled(engine):
        return []
    try:
        news = await engine.newsroom.headlines(symbol, name, now - NEWS_AGE, source_timeout=8)
    except (TimeoutError, SourceError):
        news = []
    # Keep both kinds when available, with no duplicate headlines or links.
    found: list[dict] = []
    for batch, filing in ((filings, True), (news, False)):
        usable = (item for row in batch if (item := _source(row, symbol, name, filing, now)))
        for item in sorted(usable, key=lambda item: item["published_at"], reverse=True):
            if any(item["url"] == old["url"] or item["title"] == old["title"] for old in found):
                continue
            found.append(item | {"ref": f"{symbol}:{len(found) + 1}"})
            if filing or len(found) >= 3:
                break
    return found


async def collect(engine: Engine, names: list[str]) -> dict[str, dict]:
    slots = asyncio.Semaphore(3)

    async def one(symbol: str) -> list[dict]:
        async with slots:
            return await _read(engine, symbol)

    rows = await asyncio.gather(*(one(symbol) for symbol in names))
    research: dict[str, dict[str, Any]] = {
        symbol: {"sources": items} for symbol, items in zip(names, rows, strict=True) if items
    }
    history = engine.research.history
    if research and history is not None and enabled(engine):
        try:
            async with asyncio.timeout(8):
                bars = await engine.research.reference_bars([*research, BENCHMARK])
        except (TimeoutError, SourceError):
            bars = {}
        for symbol, row in research.items():
            if symbol != BENCHMARK and (
                week := track.last_week(bars.get(symbol, []), bars.get(BENCHMARK, []), market_day())
            ):
                row["week"] = week | {"benchmark": BENCHMARK, "provider": history.label}
    return research


def _grounded_numbers(words: str, source: dict) -> bool:
    # The rules print the measured quote and comparison beside the prose. A
    # number claimed *in* the prose must be in the selected public material.
    number = re.compile(r"[+$−-]?\d+(?:,\d{3})*(?:\.\d+)?\s*[%％]?")

    def readings(text: str) -> set[str]:
        return {re.sub(r"\s", "", n).replace("％", "%").replace("−", "-") for n in number.findall(text)}

    return readings(words) <= readings(source["title"] + " " + source["summary"])


def evidence(row: dict, ref: str, reason: str, invalidation: str) -> dict | None:
    """Resolve a single ticker-scoped reference, never a source supplied by the model."""
    now = utcnow()
    current = [
        item
        for item in row.get("sources", [])
        if fresh(item["published_at"], FILING_AGE if item["kind"] == "filing" else NEWS_AGE, now)
    ]
    source = next((item for item in current if item["ref"] == ref), None)
    if not source:
        return None
    condition = " ".join(invalidation.split())
    if (
        not condition
        or len(condition) > wording.room(480)
        or len(reason) > wording.room(480)
        or not _grounded_numbers(reason + " " + condition, source)
        or condition.casefold() == reason.strip().casefold()
        or LINK.search(condition + " " + reason)
        or cite.plain(condition) != condition
        or cite.plain(reason) != reason.strip()
        or len(re.findall(r"[\u3400-\u9fff]|[a-zA-Z]+|\d+(?:\.\d+)?", condition)) < 4
        or re.search(
            r"暂无|不适用|无法判断|(?:没有|并无|不存在).{0,12}(?:失效|条件)|市场有风险|"
            r"\b(?:not applicable|unknown|no (?:clear |specific |known )?(?:condition|invalidation))\b",
            condition,
            re.I,
        )
        or re.fullmatch(
            r"(?:若|如果|请)?(?:(?:股价|价格|市场|大盘)(?:大幅|出现|持续|剧烈)?(?:下跌|回撤|波动|走弱|下行)"
            r"|(?:持续|继续)?(?:关注|观察|跟踪|留意|等待|查看).{0,12}"
            r"|(?:if )?(?:(?:the )?(?:stock |share )?price (?:falls|drops|declines|moves)(?: sharply)?"
            r"|(?:keep )?(?:watch|monitor|follow|check)(?:ing)? .+))[\s.。]*",
            condition,
            re.I,
        )
    ):
        return None
    return {
        "source": source,
        "other_sources": [item for item in current if item["ref"] != ref],
        "invalidation": condition,
        "week": row.get("week"),
    }
