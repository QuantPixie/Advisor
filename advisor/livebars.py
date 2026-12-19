"""The newest bars of each followed stock as the trade stream tells them, so a chart moves as it trades.

A minute is kept as the broker sent it (``FINAL``) once it has; until then as built here from its
trades by the broker's own rules (``sources.barrules``): ``WHOLE`` when every trade of it was heard -
the stream had been following the stock since before the minute began, without a break - and
``PARTIAL`` otherwise. A bar of a longer interval is its minutes with a price folded together, as
the broker's own are: a minute of nothing but odd lots has volume and no bar, and is in no longer
bar either. Measured on 2026-12-10 against Alpaca's bars of six stocks, 480 minutes built from their
trades this way were the broker's to the share and the cent, and 190 bars of 5 to 60 minutes were
their minutes folded together - so the broker's minute is a check that, when the stream heard every
trade, changes nothing. Whether it does is counted as it happens (``report``).

The broker's daily bar comes once a minute after the open; the day's volume between two of them is
theirs plus the minutes heard since.

Only a few hours are kept, in memory: a chart reads everything older from the market source. And
nothing here is read by a plan: lines are judged by the prices the stream pushes, by their own rules.
"""

from __future__ import annotations

import secrets
import time
from collections import Counter
from datetime import datetime
from typing import Any

from .util import MARKET_TZ

FINAL, WHOLE, PARTIAL = 2, 1, 0
KEEP_SECONDS = 6 * 3600  # covers the longest intraday bar a chart is drawn in, and the one before it
QUIET_SECONDS = 5.0  # a stream that has not reported in this long may have missed trades
SAMPLES_KEPT = 20
FIELDS = ("open", "high", "low", "close", "volume")


def fold_minutes(rows: list[list[Any]], *, price_only: bool = False) -> list[Any] | None:
    """``[open, high, low, close, volume]`` of minutes ``[time, open, high, low, close, volume, ...]``
    in time order, counting only the minutes with a price; None when none has one."""
    bar: list[Any] | None = None
    for row in rows:
        if any(value is None for value in row[1:5]) or (not row[5] and not price_only):
            continue
        if bar is None:
            bar = list(row[1:6])
        else:
            bar[1], bar[2], bar[3] = max(bar[1], row[2]), min(bar[2], row[3]), row[4]
            if not price_only:
                bar[4] += row[5]
    if bar and price_only:
        bar[4] = None
    return bar


def in_night(start: int, seconds: int) -> bool:
    """Whether a bar beginning at ``start`` (epoch seconds) and lasting ``seconds`` reaches into the
    night session, 20:00 to 4:00 in New York, where the night venue trades what the stream never hears."""
    for moment in (*range(start, start + seconds, 3600), start + seconds - 60):
        hour = datetime.fromtimestamp(moment, MARKET_TZ).hour
        if hour >= 20 or hour < 4:
            return True
    return False


class _Symbol:
    __slots__ = ("amended", "built", "day", "minutes", "seq", "since")

    def __init__(self) -> None:
        self.minutes: dict[int, list[Any]] = {}  # minute -> [open, high, low, close, volume, kind]
        self.built: dict[int, list[Any]] = {}  # what was built for a minute the broker has since sent
        self.amended: set[int] = set()  # minutes a trade was corrected or cancelled in
        self.since = 0.0  # every trade has been heard from this moment on; 0 when the stock is not followed
        self.day: list[Any] | None = (
            None  # the broker's day bar: [day, open, high, low, close, volume, minute]
        )
        self.seq = 0


class LiveBars:
    """What the stream told of the newest minutes of each followed stock."""

    def __init__(self, clock: Any = time.time) -> None:
        self._clock = clock
        # Which table this is: one made afresh (the service started again, another market source)
        # numbers what it tells from one again, and a page that heard the old one must read anew.
        self.epoch = secrets.token_hex(4)
        self._symbols: dict[str, _Symbol] = {}
        self._heard_at = 0.0
        self._counts: Counter[str] = Counter()
        self._samples: list[dict[str, Any]] = []
        self._counting_since = 0.0

    # --- taking in what the stream pushed ---------------------------------------------------

    def take(self, pushed: Any, *, provisional: bool = False) -> dict[str, dict[str, Any]]:
        """Fold in one batch of the stream (``sources.stream.Pushed``); every batch counts, an empty
        one too, as a sign the stream is still there. Returns, by symbol, what pages should redraw:
        ``m`` the minutes that changed ``[time, open, high, low, close, volume, kind]``, ``d`` the day
        bar ``[day, open, high, low, close, volume]`` when it moved, ``s`` the moment from which every
        trade of the stock has been heard (None when that cannot be said), ``n`` a number that goes
        up by one with each, so a page can tell it missed one, and ``e`` this table's ``epoch``.
        A minute older than is kept is left out: its chart is read from the source."""
        now = self._clock()
        oldest = now - KEEP_SECONDS
        if now - self._heard_at > QUIET_SECONDS:
            # The stream was away: what it builds from here is whole only from here.
            for state in self._symbols.values():
                state.since = 0.0
        self._heard_at = now
        changed: dict[str, set[int]] = {}
        day_moved: set[str] = set()
        for symbol, since in getattr(pushed, "since", {}).items():
            state = self._state(symbol)
            if provisional and (not since or since != state.since):
                # Accumulated chart trades cover only this connection. The next snapshot
                # cannot fill a gap with the previous connection's partial volume.
                if state.minutes:
                    changed.setdefault(symbol, set())
                state.minutes.clear()
                state.built.clear()
                state.amended.clear()
            if state.since and not since:
                changed.setdefault(symbol, set())
            state.since = since
        for symbol, minutes in getattr(pushed, "amended", {}).items():
            self._state(symbol).amended.update(minutes)
        for symbol, minutes in getattr(pushed, "built", {}).items():
            state = self._state(symbol)
            for minute, bar in minutes.items():
                if minute < oldest:
                    continue
                if provisional:
                    bar = getattr(pushed, "resumed", {}).get((symbol, minute), bar)
                held = state.minutes.get(minute)
                if held is not None and held[5] == FINAL:
                    state.built[minute] = list(bar[:5])  # a late trade after the broker's: its update follows
                    continue
                whole = bool(state.since) and state.since <= minute
                state.minutes[minute] = [*bar[:5], WHOLE if whole else PARTIAL]
                changed.setdefault(symbol, set()).add(minute)
                if state.day and minute >= state.day[6]:
                    day_moved.add(symbol)
        for symbol, minutes in getattr(pushed, "final", {}).items():
            state = self._state(symbol)
            for minute, bar in minutes.items():
                if minute < oldest:
                    continue
                held = state.minutes.get(minute)
                if held is None or held[5] != FINAL:
                    self._count(symbol, minute, held, bar, state)
                elif held[:5] != list(bar[:5]):
                    self._counts["updated"] += 1
                if held is None or held[:5] != list(bar[:5]) or held[5] != FINAL:
                    changed.setdefault(symbol, set()).add(minute)
                state.minutes[minute] = [*bar[:5], FINAL]
        for symbol, bar in getattr(pushed, "daily", {}).items():
            self._state(symbol).day = list(bar)
            day_moved.add(symbol)
        self._prune(now)
        redraw: dict[str, dict[str, Any]] = {}
        for symbol in changed.keys() | day_moved:
            state = self._symbols[symbol]
            state.seq += 1
            entry: dict[str, Any] = {"n": state.seq, "s": state.since or None, "e": self.epoch}
            if symbol in changed:
                kept = [minute for minute in sorted(changed[symbol]) if minute in state.minutes]
                entry["m"] = [[minute, *state.minutes[minute]] for minute in kept]
            if symbol in day_moved and (day := self.day(symbol)) is not None:
                entry["d"] = day
            redraw[symbol] = entry
        return redraw

    def _state(self, symbol: str) -> _Symbol:
        state = self._symbols.get(symbol)
        if state is None:
            state = self._symbols[symbol] = _Symbol()
        return state

    def _count(
        self, symbol: str, minute: int, held: list[Any] | None, bar: list[Any], state: _Symbol
    ) -> None:
        """Set the broker's minute beside the one built here, where every trade of it was heard."""
        if not self._counting_since:
            self._counting_since = self._clock()
        if held is None:
            self._counts["unheard" if state.since and state.since <= minute else "partial"] += 1
            return
        if held[5] != WHOLE:
            self._counts["partial"] += 1
            return
        if minute in state.amended:
            self._counts["amended"] += 1
            return
        self._counts["compared"] += 1
        differ = [
            name for name, ours, theirs in zip(FIELDS, held[:5], bar[:5], strict=True) if ours != theirs
        ]
        if not differ:
            self._counts["identical"] += 1
            return
        for name in differ:
            self._counts[f"differ_{name}"] += 1
        self._samples.append({"symbol": symbol, "minute": minute, "built": held[:5], "broker": list(bar[:5])})
        del self._samples[:-SAMPLES_KEPT]

    def _prune(self, now: float) -> None:
        oldest = now - KEEP_SECONDS
        for state in self._symbols.values():
            if state.minutes and min(state.minutes) < oldest:
                state.minutes = {minute: bar for minute, bar in state.minutes.items() if minute >= oldest}
                state.built = {minute: bar for minute, bar in state.built.items() if minute >= oldest}
                state.amended = {minute for minute in state.amended if minute >= oldest}

    # --- reading -------------------------------------------------------------------------

    def covered_since(self, symbol: str) -> float | None:
        """From when every trade of ``symbol`` has been heard, while the stream is still reporting;
        None when nothing can be said for it."""
        state = self._symbols.get(symbol)
        if state is None or not state.since or self._clock() - self._heard_at > QUIET_SECONDS:
            return None
        return state.since

    def minutes(self, symbol: str, start: float, end: float) -> list[list[Any]]:
        """The minutes of ``symbol`` from ``start`` up to ``end``, each
        ``[time, open, high, low, close, volume, kind]``."""
        state = self._symbols.get(symbol)
        if state is None:
            return []
        return [[minute, *bar] for minute, bar in sorted(state.minutes.items()) if start <= minute < end]

    def day(self, symbol: str) -> list[Any] | None:
        """``[day, open, high, low, close, volume]``: the broker's day bar as last sent, with the volume
        of the minutes heard since it came; None before the broker has sent one."""
        state = self._symbols.get(symbol)
        if state is None or state.day is None:
            return None
        day, opened, high, low, close, volume, sent_in = state.day
        later = sum(
            bar[4] or 0
            for minute, bar in state.minutes.items()
            if minute >= sent_in and datetime.fromtimestamp(minute, MARKET_TZ).date().isoformat() == day
        )
        return [day, opened, high, low, close, volume + later]

    def seq(self, symbol: str) -> int:
        """The number of the last thing told of ``symbol`` (``take``'s ``n``)."""
        state = self._symbols.get(symbol)
        return state.seq if state else 0

    def now(self) -> float:
        """The moment by this table's clock: the one the minutes it keeps are told by."""
        return self._clock()

    def heard(self) -> bool:
        """Whether the stream reported in a moment ago."""
        return self._clock() - self._heard_at <= QUIET_SECONDS

    def report(self) -> dict[str, Any]:
        """How the minutes built here compared with the broker's, since the first came in."""
        counts = dict(self._counts)
        compared = counts.get("compared", 0)
        return {
            "since": self._counting_since or None,
            "compared": compared,
            "identical": counts.get("identical", 0),
            "differ": {name: counts[f"differ_{name}"] for name in FIELDS if counts.get(f"differ_{name}")},
            "partial": counts.get("partial", 0),
            "unheard": counts.get("unheard", 0),
            "amended": counts.get("amended", 0),
            "updated": counts.get("updated", 0),
            "samples": self._samples[-5:],
        }
