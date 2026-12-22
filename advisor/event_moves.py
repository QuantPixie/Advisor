"""Whether a stock has moved, or one trade was only reported far from its market.

The tape carries prints nobody could have traded at when they arrived, most often small off-exchange
lots before the open and after the close. A jump is therefore held against both quotes of the moment
first and, where these cannot tell, against the next print. Nothing here looks anything up, alerts
anyone or knows of a plan.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from statistics import median
from typing import Any

from .event_watch import clock_at
from .util import finite

MINUTE, FIVE = 60, 300
SLACK = 15  # seconds an older price may lie outside its window
SUPPORT = 3  # prints whose middle stands for the older price, so that no single one sets it
REACH = 300  # seconds before the window these prints may go back, never into another session
KEPT = 0.75  # the share of a jump the next print has to keep
QUOTE_LEAD = 5  # seconds a quote may be older than the print it judges
QUOTE_AGE = 30
WAIT = 120  # seconds a jump waits for another print where the quotes cannot tell
ASK_AGAIN = 3


@dataclass
class Jump:
    at: int  # the second it was printed
    price: float
    base: float  # what the stock traded at before
    window: int  # whose threshold it passed
    seconds: int  # over how long, which is longer than the window after a pause in trading
    backed: bool = False  # the next print kept it
    untold: bool = False  # the quotes were asked and could not tell

    def change(self, level: float) -> float:
        return 100 * (level / self.base - 1)

    def sides(self, sides: tuple[float, float]) -> list[float]:
        """How far each side of the quotes has gone the way of the jump."""
        return [self.change(side) if self.price > self.base else -self.change(side) for side in sides]

    def borne_out(self, quote: dict[str, Any] | None, now: float, gate: float) -> bool:
        """Whether both sides of a quote made since then lie beyond the threshold."""
        sides = book(quote, self.at, now)
        return bool(sides) and min(self.sides(sides)) >= gate


def book(quote: dict[str, Any] | None, since: float, now: float) -> tuple[float, float] | None:
    """The lower and the higher side of a quote made around ``since``, None where there is none."""
    quote = quote or {}
    bid, ask, at = finite(quote.get("bid")), finite(quote.get("ask")), clock_at(quote.get("quote_at"))
    if not bid or not ask or bid <= 0 or ask <= 0 or not at:
        return None
    stamp = at.timestamp()
    if stamp < since - QUOTE_LEAD or not -SLACK <= now - stamp <= QUOTE_AGE:
        return None
    return min(bid, ask), max(bid, ask)


class Tape:
    """The last price of every followed stock by the second, and the jumps still in doubt."""

    def __init__(self) -> None:
        self.prints: defaultdict[str, deque[tuple[int, float]]] = defaultdict(lambda: deque(maxlen=400))
        self.jumps: dict[str, Jump] = {}
        self._asked: dict[str, float] = {}

    def clear(self) -> None:
        self.prints.clear()
        self.jumps.clear()
        self._asked.clear()

    def keep(self, symbols: set[str]) -> None:
        for kept in (self.prints, self.jumps, self._asked):
            for symbol in [s for s in kept if s not in symbols]:
                del kept[symbol]

    def add(self, symbol: str, second: int, price: float) -> bool:
        """Take a print down. Prints of one second replace each other, and an older one is no news."""
        series = self.prints[symbol]
        if series and series[-1][0] > second:
            return False
        if series and series[-1][0] == second:
            series.pop()
        series.append((second, price))
        return True

    def last(self, symbol: str) -> tuple[int, float] | None:
        series = self.prints.get(symbol)
        return series[-1] if series else None

    def _before(self, symbol: str, second: int, window: int) -> float | None:
        start = second - window
        earlier = [(at, price) for at, price in self.prints[symbol] if start - REACH <= at <= start]
        if len(earlier) < SUPPORT or second - earlier[-1][0] > window + SLACK:
            return None
        return median(price for _, price in earlier[-SUPPORT:])

    def _paused(self, symbol: str, second: int, opened: int | None) -> tuple[float, int] | None:
        """(price before, seconds) of a stretch of today's session in which nothing traded. A halt
        ends with a print nothing in the last five minutes compares with."""
        if opened is None:
            return None
        earlier = [(at, price) for at, price in self.prints[symbol] if opened <= at < second]
        if len(earlier) < SUPPORT or second - earlier[-1][0] <= FIVE + SLACK:
            return None
        return median(price for _, price in earlier[-SUPPORT:]), second - earlier[-1][0]

    def change(self, symbol: str, around: int, seconds: int, level: float | None = None) -> float | None:
        """Per cent of change over ``seconds``, up to the last print near ``around`` or to ``level``."""
        last = self.last(symbol)
        if last is None or abs(around - last[0]) > SLACK:
            return None
        base = self._before(symbol, last[0], seconds)
        return None if base is None else 100 * ((level or last[1]) / base - 1)

    def suspect(
        self, symbol: str, now: float, gate: Callable[[int, int], float], opened: int | None
    ) -> Jump | None:
        """Open a doubt over the newest print where it lies beyond a threshold, for the quotes to judge."""
        second, price = self.prints[symbol][-1]
        if symbol in self.jumps or now - self._asked.get(symbol, 0) < ASK_AGAIN:
            return None
        spans = [
            (window, window, base)
            for window in (MINUTE, FIVE)
            if (base := self._before(symbol, second, window)) is not None
        ]
        if not any(window == FIVE for window, _, _ in spans) and (
            pause := self._paused(symbol, second, opened)
        ):
            spans.append((FIVE, pause[1], pause[0]))
        for window, seconds, base in spans:
            jump = Jump(second, price, base, window, seconds)
            if abs(jump.change(price)) >= gate(window, seconds):
                self.jumps[symbol] = jump
                self._asked[symbol] = now
                return jump
        return None

    def strike(self, symbol: str) -> None:
        """Drop a print the market did not follow, so that nothing is measured against it later."""
        jump = self.jumps.pop(symbol)
        series = self.prints[symbol]
        kept = [row for row in series if row[0] != jump.at]
        series.clear()
        series.extend(kept)

    def printed(self, symbol: str) -> tuple[Jump, float] | None:
        """Hold the newest print against a jump in doubt. One that stood alone is struck off, one
        the quotes could not judge is settled here: (the jump, the price now)."""
        jump, last = self.jumps.get(symbol), self.last(symbol)
        if jump is None or last is None or last[0] <= jump.at:
            return None
        if last[0] - jump.at > WAIT or jump.change(last[1]) / jump.change(jump.price) < KEPT:
            self.strike(symbol)
            return None
        jump.backed = True
        return (self.jumps.pop(symbol), last[1]) if jump.untold else None

    def quoted(
        self, symbol: str, quote: dict[str, Any] | None, now: float, gate: float
    ) -> tuple[Jump, float] | None:
        """Hold a jump against the quotes. Both sides beyond the threshold is a move, both short of
        it strikes the print off, and anything between leaves it to the next print."""
        jump = self.jumps.get(symbol)
        if jump is None:
            return None
        if sides := book(quote, jump.at, now):
            moves = jump.sides(sides)
            if min(moves) >= gate:
                return self.jumps.pop(symbol), sum(sides) / 2
            if max(moves) < gate:
                self.strike(symbol)
                return None
        jump.untold = True
        last = self.last(symbol)
        return (self.jumps.pop(symbol), last[1]) if jump.backed and last else None
