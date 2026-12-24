"""The plan's own closing stop, checked alongside an earnings finding.

This is action context. It must not decide what the issuer said, settle a recurring
price question, re-arm a line, cancel an order or change any prior approval.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

from . import wording
from .analytics import checkpoints, plan, position_checks
from .analytics.disclosures import digest
from .checkpoint_evidence import EXPECTED
from .util import MARKET_CLOSE, MARKET_OPEN, MARKET_TZ, finite, iso, market_day, parse_iso


def needed(point: dict) -> bool:
    """A condition on the proposed action can be absent from the disclosure question."""
    return checkpoints.kind(point) == "earnings" and any(
        re.search(
            r"止损|\b(?:stop[- ]?loss|closing stop|close[- ]based stop|stop on (?:the )?close|"
            r"(?:daily |official )?close (?:is |falls? |remains? )?(?:at or )?(?:below|above|under|over) "
            r"(?:the )?stop|stop (?:at \$?\d+(?:\.\d+)? )?"
            r"(?:(?:has |was |is )(?:not )?(?:been )?)?(?:hit|triggered|breached)|"
            r"stop (?:at |of )?\$?\d+(?:\.\d+)? (?:on|at) (?:the )?close)\b",
            row.get("then") or "",
            re.I,
        )
        for row in point.get("outcomes", ())
    )


def sessions(calendar: list, start: datetime, now: datetime) -> tuple[list[datetime], datetime]:
    """Require a calendar covering both boundaries, including short days and holidays."""
    ends = []
    for opened, closed in calendar:
        opening = datetime.fromtimestamp(opened, UTC)
        end = datetime.fromtimestamp(closed, UTC)
        if (
            market_day(opening) != market_day(end)
            or opening >= end
            or opening.astimezone(MARKET_TZ).time() < MARKET_OPEN
            or end.astimezone(MARKET_TZ).time() > MARKET_CLOSE
            or end.astimezone(MARKET_TZ).weekday() >= 5
            or (ends and market_day(end) <= market_day(ends[-1]))
        ):
            raise ValueError("invalid trading session")
        ends.append(end)
    if not ends or ends[0] > start or ends[-1] <= now or start > now:
        raise ValueError("incomplete calendar")
    return [end for end in ends if start < end <= now], next(end for end in ends if end > now)


def compare(scope: dict, expected: list[datetime], rows: list[dict]) -> dict:
    """One close per calendar session, exactly in order. Preserve an earlier crossing on a rebound."""
    if not expected or len(rows) != len(expected):
        raise ValueError("missing close")
    for row, end in zip(rows, expected, strict=True):
        if (
            row.get("symbol") != scope["symbol"]
            or row.get("source") != "Alpaca SIP"
            or row.get("date") != market_day(end).isoformat()
            or row.get("session_end") != iso(end)
            or (finite(row.get("price")) or 0) <= 0
        ):
            raise ValueError("mismatched close")
    hit = next((r for r in rows if r["price"] <= scope["price"]), None)
    low = min(rows, key=lambda r: r["price"])
    return {
        "status": "hit" if hit else "clear",
        "source": rows[-1]["source"],
        "sessions": len(rows),
        "first": rows[0]["date"],
        "last": rows[-1]["date"],
        "last_close": rows[-1]["price"],
        "low": low["price"],
        "low_day": low["date"],
        "hit_day": hit["date"] if hit else None,
        "hit_close": hit["price"] if hit else None,
        "digest": digest(rows),
    }


def describe(item: dict) -> str:
    symbol, line = item["symbol"], f"{item['price']:g}"
    if item["status"] == "spoken":
        return wording.say("{symbol} 的计划已记录止损，不能因财报通过而恢复买入。", symbol=symbol)
    if item["status"] == "hit":
        return wording.say(
            "{symbol} 在 {day} 首次触及 {line} 美元收盘止损线，当天收盘 {close} 美元。暂缓买入。",
            symbol=symbol,
            day=item["hit_day"],
            close=f"{item['hit_close']:.2f}",
            line=line,
        )
    if item["status"] == "clear":
        return wording.say(
            "{symbol} 在 {day} 收盘 {close} 美元。自计划生效已核对 {count} 个交易日，"
            "最低收盘价 {low} 美元，高于 {line} 美元止损线。",
            symbol=symbol,
            day=item["last"],
            close=f"{item['last_close']:.2f}",
            count=item["sessions"],
            low=f"{item['low']:.2f}",
            line=line,
        )
    if item["status"] == "before":
        return wording.say("{symbol} 计划生效后尚未迎来首个正式收盘。", symbol=symbol)
    return wording.say("{symbol} 的正式收盘记录不完整，尚不能排除止损，建议暂缓买入。", symbol=symbol)


class ClosingStops:
    """A separate, expiring receipt for the active plan. Never rewrite the original verdict."""

    def __init__(self, reviews):
        self.reviews = reviews
        self.app, self.reader = reviews.app, reviews.reader
        self._running: set[int] = set()
        self._slots = asyncio.Semaphore(2)
        self._latest: dict[str, tuple] = {}

    def scope(self, advisory: dict, point: dict) -> dict | None:
        if not needed(point) or not self.reviews.enabled(point):
            return None
        aid = advisory["id"]
        states = self.app.store.plan_states(aid)
        written = advisory["analysis"]["plan"]
        table = plan.table(written, plan.happened(written, states))
        stop = table.get("stop")
        if not stop or stop.get("basis") != "close" or (finite(stop.get("price")) or 0) <= 0:
            return None
        start = position_checks.active_since(advisory, stop, states)
        if not start:
            return None
        return {
            "symbol": advisory["symbol"],
            "advisory_id": aid,
            "since": start,
            "step": stop["id"],
            "price": stop["price"],
            "spoken": plan.spoken(table, states),
        }

    def latest(self, scope: dict, now: datetime) -> dict | None:
        entry = self._latest.get(scope["symbol"])
        if entry:
            prior, revision, item = entry
            if (
                scope == prior
                and revision == self.reader.revision()
                and item["checked_at"] <= iso(now) < item["next_check"]
            ):
                return item
        return None

    async def _measure(self, scope: dict, now: datetime) -> dict:
        if scope["spoken"]:
            return {"status": "spoken"}
        source = self.app.research.history
        if not (hasattr(source, "session_closes") and hasattr(source, "intraday_calendar")):
            return {"status": "missing"}
        start = parse_iso(scope["since"])
        first = market_day(start) - timedelta(days=10)
        through = market_day(now) + timedelta(days=10)
        calendar = await self.reader.shared(
            ("stop-calendar", id(source), first, through),
            300,
            lambda: source.intraday_calendar(first, through),
        )
        ends, next_end = sessions(calendar, start, now)
        if source is not self.app.research.history:
            return {"status": "missing"}
        if not ends:
            return {"status": "before", "next_close": iso(next_end)}
        if now < ends[-1] + timedelta(minutes=5):
            return {"status": "missing", "available_at": iso(ends[-1] + timedelta(minutes=5))}
        symbol = scope["symbol"]
        rows = await self.reader.shared(
            ("stop-closes", id(source), symbol, tuple(ends)), 120, lambda: source.session_closes(symbol, ends)
        )
        return {**compare(scope, ends, rows), "next_close": iso(next_end)}

    async def read(self, advisory: dict, point: dict, now: datetime) -> dict | None:
        scope = self.scope(advisory, point)
        if not scope:
            return None
        if item := self.latest(scope, now):
            return item
        revision = self.reader.revision()
        try:
            async with asyncio.timeout(4), self._slots:
                data = await self._measure(scope, now)
        except EXPECTED:
            data = {"status": "missing"}
        if revision != self.reader.revision() or scope != self.scope(advisory, point):
            return None
        again = now + timedelta(minutes=3 if data["status"] == "missing" else 30)
        if data.get("available_at"):
            again = parse_iso(data["available_at"])
        if data.get("next_close"):
            again = min(again, parse_iso(data["next_close"]))
        item = {**scope, **data, "checked_at": iso(now), "next_check": iso(again)}
        if self.reviews._current(advisory, point):
            self._latest[scope["symbol"]] = (scope, revision, item)
            self.app.store.cache_put("review:stop:" + scope["symbol"], item)
            self.app.hub.publish("plan", {"symbol": scope["symbol"]})
        return item

    def follow(self, advisory: dict, table: dict, registered: dict, now: datetime, oldest: datetime) -> None:
        """Refresh even a finding made before an upgrade, without reopening an approved answer."""
        aid = advisory["id"]
        if aid in self._running or (table.get("stop") or {}).get("basis") != "close":
            return
        for point in table["checkpoints"]:
            row = registered.get(point["id"])
            if not row or row["status"] != "complete" or parse_iso(row["review_at"]) < oldest:
                continue
            if (row.get("review") or {}).get("declined_at") or self.app.planner.source_watched(
                aid, point["id"]
            ):
                continue
            if (scope := self.scope(advisory, point)) and not self.latest(scope, now):
                self._running.add(aid)
                self.app._spawn(self._refresh(advisory, point, now))
                return

    async def _refresh(self, advisory, point, now):
        try:
            await self.read(advisory, point, now)
        finally:
            self._running.discard(advisory["id"])
