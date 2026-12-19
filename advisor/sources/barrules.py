"""How one trade moves a bar, by the rules Alpaca builds its own bars with.

Alpaca's market-data FAQ ("How are bars aggregated?", read 2026-12-10) gives, for each sale
condition and tape, whether a trade updates a bar's open and close, its high and low, and its
volume - with some rules different for minute ('M') and daily ('D') bars. A trade with several
conditions takes the strictest rule of them. Built with the same rules from the same trades, a
minute bar is the one the broker sends a moment after the minute is over, so the newest bar can be
drawn as it trades and not only when the broker's arrives.

A rule is GREEN (updates), YELLOW (sets the open and close only if the bar has none yet) or RED.
A condition the table does not list restricts nothing.
"""

from __future__ import annotations

from collections.abc import Iterable

GREEN, YELLOW, RED = 2, 1, 0
Rule = tuple[int, int, int]  # (open/close, high/low, volume)

_ALL: Rule = (GREEN, GREEN, GREEN)
_VOLUME_ONLY: Rule = (RED, RED, GREEN)
_NOTHING: Rule = (RED, RED, RED)
_LATE_PRICE: Rule = (YELLOW, GREEN, GREEN)  # a daily bar takes its range, and its open only if first

# condition -> {"M": rule, "D": rule}
_RULES: dict[str, dict[str, Rule]] = {
    "C": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # cash sale
    "G": {"M": _VOLUME_ONLY, "D": _LATE_PRICE},  # bunched sold trade
    "H": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # price variation trade
    "I": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # odd lot
    "M": {"M": _NOTHING, "D": _NOTHING},  # market center official close
    "N": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # next day
    "P": {"M": _VOLUME_ONLY, "D": _LATE_PRICE},  # prior reference price
    "Q": {"M": _NOTHING, "D": _NOTHING},  # market center official open
    "R": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # seller
    "T": {"M": _ALL, "D": _VOLUME_ONLY},  # extended hours trade
    "U": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # extended trading hours, sold out of sequence
    "V": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # contingent trade
    "W": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # average price trade
    "Z": {"M": _VOLUME_ONLY, "D": _LATE_PRICE},  # sold out of sequence
    "4": {"M": _VOLUME_ONLY, "D": _LATE_PRICE},  # derivatively priced
    "7": {"M": _VOLUME_ONLY, "D": _VOLUME_ONLY},  # qualified contingent trade
    "9": {"M": _NOTHING, "D": (GREEN, GREEN, RED)},  # corrected consolidated close
}
# "B" is an average-price trade on the NYSE's tapes and a bunched trade on Nasdaq's.
_BY_TAPE: dict[tuple[str, str], Rule] = {("B", "A"): _VOLUME_ONLY, ("B", "B"): _VOLUME_ONLY}


def rule(conditions: Iterable[str] | None, tape: str | None = None, kind: str = "M") -> Rule:
    """The strictest of the rules of a trade's conditions, for a minute ('M') or daily ('D') bar."""
    open_close = high_low = volume = GREEN
    for code in conditions or ():
        found = _BY_TAPE.get((code, tape or "")) or _RULES.get(code, {}).get(kind, _ALL)
        open_close = min(open_close, found[0])
        high_low = min(high_low, found[1])
        volume = min(volume, found[2])
    return open_close, high_low, volume


def fold(bar: list[float | None] | None, price: float, size: float, moves: Rule) -> list[float | None]:
    """A bar ``[open, high, low, close, volume]`` with one more trade in it; prices stay None until a
    trade may set them. The bar is changed in place, and a new one started when it is None."""
    if bar is None:
        bar = [None, None, None, None, 0]
    open_close, high_low, volume = moves
    if open_close >= YELLOW and bar[0] is None:
        bar[0] = price
    if open_close == GREEN or (open_close == YELLOW and bar[3] is None):
        bar[3] = price
    if high_low == GREEN:
        if bar[1] is None or price > bar[1]:
            bar[1] = price
        if bar[2] is None or price < bar[2]:
            bar[2] = price
    if volume == GREEN:
        bar[4] = (bar[4] or 0) + size
    return bar


def priced(bar: list[float | None] | None) -> bool:
    """Whether a bar is one the broker would send: none of its prices unset and some volume.

    Alpaca emits a bar only when none of open, high, low, close and volume is zero - so a minute that
    only had odd lots in it has volume and no bar.
    """
    return bool(bar) and all(value is not None for value in bar[:4]) and bool(bar[4])
