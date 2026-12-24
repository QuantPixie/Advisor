"""What is going on around a stock: the companies it is compared with, its sector, the market.

A stock rarely moves alone. Whether a fall is the stock's own or its group's changes what it means,
and so does whether the group it belongs to still rises together or has begun to come apart. All of
it is worked out here from daily bars of the market source: of the peers the reader named or the
agent found, of one sector ETF (falling back to the company's SIC code), and of market ETFs.

Every figure says what it rests on, and one that rests on too little is left out: with five peers
"sixty percent are above their average" is three companies, so it is given as three of five, and a
median of two is no median. Nothing is added up into a score. The figures are evidence for whoever
reads them - the analyst, the reader - and no rule acts on them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, timedelta
from itertools import pairwise
from statistics import median
from typing import Any

import numpy as np

from ..util import pct_change, rounded
from .market import market_metrics

MAX_PEERS = 8  # a group one can still name; more than this is a sector, and an ETF says that better
MIN_PEERS = 3  # under this there is no group to speak of
MIN_SHARED, SHARED_SHARE = (
    4,
    0.75,
)  # peers, and the share of them moving the stock's way, to call a move shared
SHARED_SIZE = 1 / 3  # of the stock's own move: what the group's must come to, to be the same move
QUIET_PCT = 2.0  # a day's move under this needs no explaining
WINDOWS = {"5d": 5, "1m": 21, "3m": 63}  # sessions
CORRELATED_SESSIONS, MIN_CORRELATED = 126, 120  # half a year of days, nearly all of them shared
TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z]{1,2})?")

# The ETFs the market is read by, and what one's return over another's says.
INDEXES = ("SPY", "QQQ", "IWM")
SPREADS: dict[str, tuple[str, str]] = {
    # Every stock of the index counted alike, against the index as it is weighted: how many take part.
    "equal_vs_cap_pct": ("RSP", "SPY"),
    "small_vs_large_pct": ("IWM", "SPY"),
    # High-yield bonds against Treasuries of about their duration: what lenders ask to carry risk.
    "credit_vs_treasuries_pct": ("HYG", "IEI"),
}
MARKET_ETFS = tuple(dict.fromkeys((*INDEXES, *(symbol for pair in SPREADS.values() for symbol in pair))))

# SIC code (first, last) -> the sector ETF a company is read beside. The first row that holds wins,
# so the particular comes before the general. SIC is how the SEC files a company, decades older
# than the sectors funds are built by: this is a rough match, said to be one wherever it is shown,
# and the reader may name another. A code no row holds has no sector here, which is said as well.
SECTORS: tuple[tuple[int, int, str], ...] = (
    (3674, 3674, "SMH"),  # semiconductors
    (7372, 7372, "IGV"),  # packaged software
    (8731, 8731, "XBI"),  # biological research
    (6324, 6324, "XLV"),  # health insurers
    (6798, 6798, "XLRE"),  # real estate investment trusts
    (1300, 1399, "XLE"),  # oil and gas extraction
    (2900, 2999, "XLE"),  # refining
    (4920, 4925, "XLE"),  # gas transmission
    (1520, 1531, "XLY"),  # homebuilders
    (3711, 3716, "XLY"),  # motor vehicles and parts
    (2000, 2199, "XLP"),  # food, drink, tobacco
    (2840, 2844, "XLP"),  # soap and cosmetics
    (5330, 5331, "XLP"),  # variety stores
    (5400, 5499, "XLP"),  # food stores
    (5910, 5912, "XLP"),  # drug stores
    (2830, 2836, "XLV"),  # drugs
    (3840, 3851, "XLV"),  # medical instruments
    (8000, 8099, "XLV"),  # health services
    (3570, 3579, "XLK"),  # computers
    (3660, 3679, "XLK"),  # communications equipment, electronic components
    (7370, 7379, "XLK"),  # computer services
    (4810, 4899, "XLC"),  # telephone, broadcasting, cable
    (2710, 2741, "XLC"),  # publishing
    (7810, 7841, "XLC"),  # films
    (4900, 4991, "XLU"),  # electricity, gas and water
    (6000, 6199, "XLF"),  # banks and lenders
    (6200, 6211, "XLF"),  # brokers
    (6300, 6411, "XLF"),  # insurers
    (1000, 1499, "XLB"),  # mining
    (2600, 2699, "XLB"),  # paper
    (2800, 2899, "XLB"),  # chemicals
    (3300, 3399, "XLB"),  # metals
    (1500, 1799, "XLI"),  # construction
    (3400, 3599, "XLI"),  # metal products, machinery
    (3600, 3699, "XLI"),  # electrical equipment
    (3700, 3799, "XLI"),  # aircraft, ships, rail
    (3800, 3829, "XLI"),  # instruments
    (4000, 4799, "XLI"),  # transport
    (8700, 8748, "XLI"),  # engineering and management services
    (5000, 5999, "XLY"),  # wholesale and retail
    (7000, 7099, "XLY"),  # hotels
    (7900, 7999, "XLY"),  # amusement
)


def sector_etf(sic: str | int | None) -> str | None:
    """The sector ETF a company filed under this SIC code is read beside, or None where no row holds."""
    try:
        code = int(sic or 0)
    except (TypeError, ValueError):
        return None
    return next((etf for first, last, etf in SECTORS if first <= code <= last), None)


# Theme ETFs: a company is read beside one of these as well as its sector's, where its business is a
# theme the market trades as a group - AI, nuclear, space - that no SIC code says. Only plain funds
# (none leveraged or inverse), each with two years of daily bars when it was put here. The words
# say what each follows, for the model that chooses among them; nothing is shown to the reader.
THEMES: dict[str, str] = {
    "AIQ": "artificial intelligence and big data (Global X)",
    "CHAT": "generative AI and large models (Roundhill)",
    "IGPT": "generative AI (Invesco)",
    "WTAI": "artificial intelligence and innovation (WisdomTree)",
    "THNQ": "artificial intelligence (ROBO Global)",
    "ARTY": "artificial intelligence and related technology (iShares)",
    "BOTZ": "robotics and artificial intelligence (Global X)",
    "ROBO": "robotics and automation (ROBO Global)",
    "LOUP": "frontier technology: AI, robotics, AR/VR",
    "QTUM": "quantum computing and machine learning",
    "SOXX": "semiconductors (iShares)",
    "WCLD": "cloud software (WisdomTree)",
    "SKYY": "cloud computing (First Trust)",
    "CLOU": "cloud computing (Global X)",
    "SRVR": "data centers and communications infrastructure",
    "FDN": "US internet companies",
    "SOCL": "social media",
    "CIBR": "cybersecurity (First Trust)",
    "HACK": "cybersecurity (Amplify)",
    "BUG": "cybersecurity (Global X)",
    "URA": "uranium mining and nuclear power (Global X)",
    "URNM": "uranium mining",
    "NLR": "nuclear power and uranium (VanEck)",
    "NUKZ": "the nuclear power supply chain",
    "TAN": "solar energy",
    "ICLN": "global clean energy",
    "GRID": "smart grids and electric power infrastructure",
    "LIT": "lithium batteries and lithium mining",
    "DRIV": "electric vehicles and autonomous driving",
    "UFO": "the space industry",
    "ARKX": "space exploration (ARK)",
    "ITA": "aerospace and defense (iShares)",
    "XAR": "aerospace and defense (SPDR)",
    "SHLD": "defense technology",
    "ARKK": "disruptive innovation (ARK)",
    "ARKQ": "automation and robotics (ARK)",
    "PAVE": "US infrastructure construction",
    "AIRR": "US manufacturing reshoring and industrials",
    "KWEB": "Chinese internet companies",
    "BLOK": "blockchain companies",
    "BITQ": "companies tied to crypto assets",
    "FINX": "financial technology",
    "IPAY": "digital payments",
    "GDX": "gold miners",
    "COPX": "copper miners",
    "IBB": "biotechnology (large and mid caps)",
    "ESPO": "video games and esports",
    "JETS": "airlines",
    "XRT": "retailers",
    "KRE": "regional banks",
    "XHB": "homebuilders and home furnishings",
    "XOP": "oil and gas exploration and production",
    "OIH": "oilfield services",
    "IYZ": "telecommunications",
}
# SEC codes funds and trusts file under: commodity trusts (6221), open-end funds (6722), unit trusts
# and closed-end funds (6726). A fund holds its group; it has no peers of its own to be compared with.
FUND_SICS = frozenset({"6221", "6722", "6726"})


def is_fund(symbol: str, sic: str | int | None = None, *, filed_as_fund: bool = False) -> bool:
    """Whether a symbol is a fund or a trust: one of the funds read here, filed under a fund's SIC
    code, or one the SEC holds no financial statements of for being a fund."""
    funds = {*MARKET_ETFS, *THEMES, *(etf for _, _, etf in SECTORS)}
    return symbol in funds or str(sic or "") in FUND_SICS or filed_as_fund


def named(symbols: Iterable[str], own: str) -> list[str]:
    """The peers a reader named, as they are kept: tickers in capitals, each once, never the stock
    itself. Raises ValueError for what is no ticker, or for more than a group."""
    kept: list[str] = []
    for raw in symbols:
        symbol = str(raw).strip().upper()
        if not symbol or symbol == own or symbol in kept:
            continue
        if not TICKER.fullmatch(symbol):
            raise ValueError(symbol)
        kept.append(symbol)
    if len(kept) > MAX_PEERS:
        raise ValueError(str(len(kept)))
    return kept


def at_day(bars: list[list[Any]], day: str) -> list[list[Any]]:
    """A series as it stood at the close of ``day``: its sessions up to then, where it has one on that
    very day; nothing otherwise. A company that did not trade, a fund whose bars did not come today:
    its last close belongs to another day, and every figure here sets one day beside the same day.
    Left out and said to be missing, it costs a figure; counted, it would make one up."""
    if bars and bars[-1][0] == day:
        return bars
    upto = [bar for bar in bars if bar[0] <= day]
    return upto if upto and upto[-1][0] == day else []


def last_move(bars: list[list[Any]], day: str, previous: str) -> float | None:
    """Percent gained from the close of ``previous`` to the close of ``day``, where the series has
    both sessions and none between them; None otherwise - a move over other days is another move."""
    cut = at_day(bars, day)
    if len(cut) < 2 or cut[-2][0] != previous:
        return None
    return pct_change(cut[-1][4], cut[-2][4])


def fresh(as_of: str | None, today: date) -> bool:
    """Whether a last finished session is near enough to ``today`` to be read as how things stand:
    the weekday before, or the one before that (a holiday lies between them now and then). Older
    than that, the bars did not come, and a reading off them would answer for a day long past."""
    if not as_of:
        return False
    earliest, weekdays = today, 0
    while weekdays < 2:
        earliest -= timedelta(days=1)
        weekdays += earliest.weekday() < 5
    return date.fromisoformat(as_of) >= earliest


def _gain(bars: list[list[Any]], sessions: int) -> float | None:
    """Percent gained over the last ``sessions`` sessions, where the history reaches that far."""
    return pct_change(bars[-1][4], bars[-1 - sessions][4]) if len(bars) > sessions else None


def _over_average(bars: list[list[Any]], window: int) -> float | None:
    """How far, in percent, the last close stands from the average of its last ``window`` closes."""
    if len(bars) < window:
        return None
    return pct_change(bars[-1][4], float(np.mean([bar[4] for bar in bars[-window:]])))


def _beside(own: list[list[Any]], other: list[list[Any]]) -> dict[str, float | None]:
    """The stock's gain less another's, window by window, each where both have the history for it."""
    gaps: dict[str, float | None] = {}
    for label, sessions in WINDOWS.items():
        mine, theirs = _gain(own, sessions), _gain(other, sessions)
        gaps[label] = None if mine is None or theirs is None else rounded(mine - theirs, 1)
    return gaps


def _daily_gains(bars: list[list[Any]]) -> dict[str, float]:
    """Day -> that day's gain as a fraction, over the last half year of sessions."""
    recent = bars[-CORRELATED_SESSIONS - 1 :]
    return {later[0]: later[4] / earlier[4] - 1 for earlier, later in pairwise(recent) if earlier[4] > 0}


def _together(own: list[list[Any]], peers: list[list[list[Any]]], minimum: int) -> float | None:
    """How closely the stock's days have followed the days of its peers taken together: the
    correlation of its daily gains with their average, over days nearly all of them traded."""
    mine, theirs = _daily_gains(own), [_daily_gains(bars) for bars in peers]
    pairs = [
        (mine[day], float(np.mean(held)))
        for day in sorted(mine)
        if len(held := [gains[day] for gains in theirs if day in gains]) >= minimum
    ]
    if len(pairs) < MIN_CORRELATED:
        return None
    left, right = (np.array(side) for side in zip(*pairs, strict=True))
    if not left.std() or not right.std():
        return None
    return rounded(float(np.corrcoef(left, right)[0, 1]))


def _fund(symbol: str, bars: list[list[Any]], own: list[list[Any]], chosen_by: str) -> dict[str, Any] | None:
    """The stock beside one fund, on the fund's sessions up to the stock's last."""
    listed = at_day(bars, own[-1][0])
    if len(listed) < 2:
        return None
    measured = market_metrics(listed) or {}
    return {
        "symbol": symbol,
        "chosen_by": chosen_by,
        "excess_pct": _beside(own, listed),
        "trend": (measured.get("trend") or {}).get("label"),
        "vs_ma50_pct": rounded(_over_average(listed, 50), 1),
        "from_high_pct": (measured.get("range_52w") or {}).get("from_high_pct"),
    }


def group(
    own: list[list[Any]],
    peers: dict[str, list[list[Any]]],
    *,
    asked: Iterable[str] = (),
    sector: tuple[str, list[list[Any]]] | None = None,
    sector_by: str = "rule",
    theme: tuple[str, list[list[Any]]] | None = None,
    theme_by: str = "reader",
    minimum: int = MIN_PEERS,
) -> dict[str, Any] | None:
    """The stock beside its peers, its sector and its theme, on settled daily bars (oldest first), all
    of them as they stood at the stock's own last session (``at_day``). ``peers`` holds the bars that could
    be had; ``asked`` every peer that was named, so that the ones with no bars, or none on that day,
    are said to be missing instead of quietly shrinking the group or being counted at an old close."""
    if len(own) < 2:
        return None
    as_of = own[-1][0]
    asked = list(asked) or list(peers)
    held = {symbol: cut for symbol, bars in peers.items() if len(cut := at_day(bars, as_of)) >= 2}
    beside: dict[str, Any] | None = None
    if asked:
        gaps: dict[str, float | None] = {}
        for label, sessions in WINDOWS.items():
            mine = _gain(own, sessions)
            theirs = [gain for bars in held.values() if (gain := _gain(bars, sessions)) is not None]
            enough = mine is not None and len(theirs) >= minimum
            gaps[label] = rounded(mine - median(theirs), 1) if enough else None

        def above(window: int) -> dict[str, int] | None:
            stands = [over for bars in held.values() if (over := _over_average(bars, window)) is not None]
            if len(stands) < minimum:
                return None
            return {"count": sum(over > 0 for over in stands), "of": len(stands)}

        stretched = [over for bars in held.values() if (over := _over_average(bars, 20)) is not None]
        beside = {
            "symbols": asked,
            "counted": len(held),
            "missing": [symbol for symbol in asked if symbol not in held],
            "excess_pct": gaps,
            "above_ma20": above(20),
            "above_ma50": above(50),
            "median_vs_ma20_pct": rounded(median(stretched), 1) if len(stretched) >= minimum else None,
            "correlation_6m": _together(own, list(held.values()), minimum) if len(held) >= minimum else None,
        }
    fund = sector and _fund(*sector, own, sector_by)
    themed = theme and _fund(*theme, own, theme_by)
    if beside is None and not fund and not themed:
        return None
    return {"as_of": as_of, "peers": beside, "sector": fund or None, "theme": themed or None}


def shared_move(
    own_pct: float | None,
    sector_pct: float | None,
    peer_pcts: Iterable[float | None],
    *,
    theme_pct: float | None = None,
    shared_size: float = SHARED_SIZE,
    minimum: int = MIN_PEERS,
) -> dict[str, Any] | None:
    """One day's move beside the sector's, the theme's and the peers' on the same day: the figures,
    and, where the stock moved enough to ask, whether the move was the group's as well (``shared``)
    or its own.

    Shared: the sector or the theme fund moved the same way by a third of the stock's move or more;
    or, of four peers or more, three in four moved the same way and their median came to a third of
    it. ``shared`` is None where none can be told - no fund, too few peers - which is not the same as "alone".
    """
    if own_pct is None:
        return None
    moves = [move for move in peer_pcts if move is not None]
    same = [move for move in moves if move * own_pct > 0]
    middle = median(moves) if moves else None
    told: dict[str, Any] = {
        "own_pct": rounded(own_pct, 1),
        "sector_pct": rounded(sector_pct, 1),
        "theme_pct": rounded(theme_pct, 1),
        "peers_median_pct": rounded(middle, 1) if len(moves) >= minimum else None,
        "peers_same_way": {"count": len(same), "of": len(moves)} if len(moves) >= minimum else None,
        "shared": None,
    }
    if abs(own_pct) < QUIET_PCT:
        return told
    needed = abs(own_pct) * shared_size
    by_sector, by_theme = (
        None if pct is None else pct * own_pct > 0 and abs(pct) >= needed for pct in (sector_pct, theme_pct)
    )
    by_peers = (
        None
        if len(moves) < MIN_SHARED or middle is None
        else len(same) / len(moves) >= SHARED_SHARE and middle * own_pct > 0 and abs(middle) >= needed
    )
    if by_sector or by_theme or by_peers:
        told["shared"] = True
    elif by_sector is not None or by_theme is not None or by_peers is not None:
        told["shared"] = False
    return told


def backdrop(bars: dict[str, list[list[Any]]]) -> dict[str, Any] | None:
    """The market a stock trades in, read off a handful of ETFs: where the indexes stand, and what
    three pairs of them say - whether most stocks take part or a few carry the index, how small
    companies fare beside large, and what lenders ask to carry risk. All as of one day, the latest
    any of them has: a fund whose bars stop short of it is left out (``at_day``), and what would
    have been read off it with it."""
    days = [series[-1][0] for series in bars.values() if series]
    if not days:
        return None
    as_of = max(days)
    bars = {symbol: cut for symbol, series in bars.items() if (cut := at_day(series, as_of))}
    indexes = []
    for symbol in INDEXES:
        measured = market_metrics(bars.get(symbol) or [])
        if measured:
            indexes.append(
                {
                    "symbol": symbol,
                    "trend": measured["trend"]["label"],
                    "return_1m_pct": measured["returns_pct"]["1m"],
                    "vs_ma50_pct": rounded(_over_average(bars[symbol], 50), 1),
                    "from_high_pct": measured["range_52w"]["from_high_pct"],
                }
            )
    spreads = {
        name: {label: gap for label, gap in _beside(bars[first], bars[second]).items() if label != "5d"}
        for name, (first, second) in SPREADS.items()
        if len(bars.get(first) or []) >= 2 and len(bars.get(second) or []) >= 2
    }
    if not indexes and not spreads:
        return None
    return {"as_of": as_of, "indexes": indexes, **spreads}
