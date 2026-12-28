"""Optional local market display for a separate, read-only presentation.

No HTTP handler, subscriber credentials or publisher here. Only an operator can
opt in, using an existing private directory outside the web root. The service
continues to own the quote connection and its chart cache. A visitor can never
request an upstream read. The separate publisher has its own disclosure policy.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .analytics.track import scheduled_closes
from .config import WEB_DIR
from .research import BENCHMARK, CHART_INTERVALS, CHART_SERIES_KEPT, INTRADAY
from .util import MARKET_OPEN, MARKET_TZ, is_market_open, market_day, night_began

SYMBOLS = ("NVDA", "AAPL", "TSLA")
DATA = (
    "symbol",
    "name",
    "data_mode",
    "profile",
    "filings",
    "earnings",
    "market",
    "options",
    "fundamentals",
    "valuation",
    "holdability",
    "setting",
)
QUOTE = ("price", "prev_close", "change_pct", "as_of", "volume", "open", "high", "low", "bid", "ask")
log = logging.getLogger(__name__)


def _private(directory: Path) -> bool:
    if not directory.is_absolute() or directory.resolve() != directory:
        return False
    if directory.is_relative_to(WEB_DIR.resolve()) or not directory.is_dir():
        return False
    meta = directory.stat()
    return stat.S_IMODE(meta.st_mode) == 0o700 and meta.st_uid == os.getuid()


def _save(directory: Path, name: str, data: dict) -> None:
    if not _private(directory):
        raise ValueError("A private operator directory is required")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as staged:
        try:
            staged.write(
                json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            )
            staged.close()
            os.replace(staged.name, directory / f"{name}.json")
        finally:
            Path(staged.name).unlink(missing_ok=True)


def _selected(engine: Any) -> list[str]:
    if engine.research.data_mode != "live":
        return []
    return [s for s in SYMBOLS if engine.store.watch(s) is not None]


def stream_status(market: Any) -> dict | bool:
    """Forward only the market connection state. Drop order status, counts and errors."""
    stream = getattr(market, "streaming", None)
    if getattr(market, "name", None) != "alpaca" or not isinstance(stream, dict):
        return False
    state = stream.get("state")
    if state not in ("off", "connecting", "live", "busy", "refused", "down"):
        return False
    feed = str(stream.get("feed") or "").lower()
    return {"state": state, "feed": feed if feed in ("sip", "iex") else "", "provider": "alpaca"}


def pulse(engine: Any) -> dict:
    """The same last prices, stream minutes and day totals the dashboard receives."""
    selected = _selected(engine)
    now = engine.live.now()
    ticks = {}
    for symbol in [*selected, BENCHMARK] if selected else []:
        q = engine.research.quote(symbol) or {}
        ticks[symbol] = {
            "quote": {k: q[k] for k in QUOTE if k in q},
            "live": {
                "e": engine.live.epoch,
                "n": engine.live.seq(symbol),
                "s": engine.live.covered_since(symbol),
                "m": engine.live.minutes(symbol, now - 360, now + 60),
                "d": engine.live.day(symbol),
            },
        }
    return {
        "asof": int(time.time()),
        "day": market_day().isoformat(),
        "ticks": ticks,
        "open": is_market_open(),
        "stream": stream_status(engine.research.market),
    }


async def security(engine: Any, symbol: str) -> dict:
    """The public company and market side of Engine.stock, before any personal overlays."""
    if symbol not in SYMBOLS or not (watch := engine.store.watch(symbol)):
        raise ValueError("Unknown display symbol")
    # Keep the product’s comparison set for market calculations. No position, note or account input.
    public = {
        k: watch.get(k)
        for k in ("symbol", "name", "cik", "peers", "sector_etf", "theme_etf", "comparison", "added_at")
    }
    snapshot = await engine.research.snapshot(public)
    return {
        **{k: snapshot.get(k) for k in DATA},
        "moves": engine.analyst.moves(public, snapshot),
        "sparkline": engine.research.sparkline(symbol),
        "asof": int(time.time()),
    }


async def _prices(engine: Any, directory: Path) -> None:
    previous = None
    sent = 0.0
    while True:
        try:
            value = pulse(engine)
            current = (value["ticks"], value["stream"], value["day"], value["open"])
            if current != previous or time.monotonic() - sent >= 30:
                await asyncio.to_thread(_save, directory, "pulse", value)
                previous, sent = current, time.monotonic()
        except Exception as exc:
            log.warning("Local display price update skipped (%s)", type(exc).__name__)
        await asyncio.sleep(1)


async def settled_minutes(engine: Any, selected: list[str], day) -> dict | None:
    """One daily, read-only pass on an existing, verified SIP display. No provider fallback.

    These raw, prior-session minutes never go in the signed catalog. Only derived observations
    may be shown. Read the latest six weeks, independently of plan levels and order activity.
    """
    research = engine.research
    source, revision = research.history, research.market_revision

    def eligible():
        return (
            selected
            and selected == _selected(engine)
            and source is research.market is research.history
            and revision == research.market_revision
            and getattr(source, "name", "") == "alpaca"
            and getattr(source, "quotes_verified", False)
            and getattr(source, "matching_bars", False)
            and source.feeds.get("stocks") == "sip"
        )

    if not eligible():
        return None
    first = day - timedelta(days=42)
    dates = scheduled_closes(first, day)
    symbols = [*selected, BENCHMARK]
    opens = {
        int(datetime.combine(d.date(), MARKET_OPEN, MARKET_TZ).timestamp()): int(d.timestamp()) for d in dates
    }
    start, through = min(opens), max(opens.values())
    minutes = await source.intraday_minutes(symbols, start, through)
    if not eligible():
        return None
    splits = await source.stock_splits(symbols, first, dates[-1].date())
    closes = {}
    for symbol in symbols:
        if not eligible():
            return None
        closes[symbol] = {item["date"]: item["price"] for item in await source.session_closes(symbol, dates)}
    if not eligible():
        return None
    valid = {stamp for opening, end in opens.items() for stamp in range(opening, end, 60)}
    return {
        "source": {"feed": "sip", "adjustment": "raw", "asof": int(time.time())},
        "start": start,
        "through": through,
        "splits": splits,
        "closes": closes,
        "bars": {s: [bar for bar in minutes.get(s, []) if bar[0] in valid] for s in symbols},
    }


async def _observations(engine: Any, directory: Path) -> None:
    last = None
    while True:
        try:
            day, selected = market_day(), _selected(engine)
            if selected and (day, selected) != last:
                if data := await settled_minutes(engine, selected, day):
                    await asyncio.to_thread(_save, directory, "observations", data)
                    last = day, selected
        except Exception as exc:
            log.warning("Local observation update skipped (%s)", type(exc).__name__)
        await asyncio.sleep(1800)


async def _securities(engine: Any, directory: Path) -> None:
    while True:
        if selected := _selected(engine):
            try:
                history, revision = engine.research.history, engine.research.market_revision
                index = {
                    "market": await engine.research.market_view(BENCHMARK, overview=True),
                    "bars": await engine.research.bars(BENCHMARK),
                    # The scorecard uses completed daily series, never chart ticks.
                    "settled": await engine.research.reference_bars([*selected, BENCHMARK]),
                    "asof": int(time.time()),
                }
                if (
                    selected != _selected(engine)
                    or history is not engine.research.history
                    or revision != engine.research.market_revision
                ):
                    raise ValueError("display inputs changed")
                await asyncio.to_thread(_save, directory, "benchmark", index)
            except Exception as exc:
                log.warning("Local display index update skipped (%s)", type(exc).__name__)
        for symbol in _selected(engine):
            try:
                value = await security(engine, symbol)
                if symbol in _selected(engine) and value["data_mode"] == "live":
                    await asyncio.to_thread(_save, directory, "stock-" + symbol, value)
            except Exception as exc:
                log.warning("Local display stock update skipped for %s (%s)", symbol, type(exc).__name__)
            await asyncio.sleep(1)
        await asyncio.sleep(120 if is_market_open() else 300)


async def _history(engine: Any, directory: Path) -> None:
    """One series at a time. Share the product's locks, tail repair and feed selection."""
    intervals = ("1d", "1w", "1mo", *INTRADAY)
    assert set(intervals) == set(CHART_INTERVALS)
    while True:
        start = time.monotonic()
        for interval in intervals:
            for symbol in _selected(engine):
                for extended in (False, True) if interval in INTRADAY else (False,):
                    try:
                        # The chart API adds personal markers. The market reading precedes them.
                        bars, live = await engine._chart_data(symbol, interval, extended)
                        if bars and symbol in _selected(engine):
                            same = engine.research.chart_source(interval) is engine.research.market
                            previous = (engine.research.quote(symbol) or {}).get("prev_close")
                            value = {
                                "asof": int(time.time()),
                                "interval": interval,
                                "bars": bars,
                                "live": live,
                                "prev_close": previous
                                if same and getattr(engine.research.market, "matching_bars", True)
                                else None,
                            }
                            name = f"chart-{symbol}-{interval}" + ("-ext" if extended else "")
                            await asyncio.to_thread(_save, directory, name, value)
                    except Exception as exc:
                        log.warning(
                            "Local display chart update skipped for %s %s (%s)",
                            symbol,
                            interval,
                            type(exc).__name__,
                        )
                    await asyncio.sleep(0.12)
        active = is_market_open() or night_began() is not None
        await asyncio.sleep(max(2.0, (21 if active else 300) - (time.monotonic() - start)))


async def capture(engine: Any, directory: Path) -> None:
    if not _private(directory):
        log.error("Local market display disabled. Check directory permissions.")
        return
    # Leave the ordinary chart cache fully available to the reader. The morning,
    # regular and evening views share one series. Overnight has its own.
    engine.research.chart_series_kept = CHART_SERIES_KEPT + len(SYMBOLS) * (2 * len(INTRADAY) + 1)
    async with asyncio.TaskGroup() as group:
        group.create_task(_prices(engine, directory))
        group.create_task(_securities(engine, directory))
        group.create_task(_observations(engine, directory))
        group.create_task(_history(engine, directory))
