"""Price-action metrics from daily bars: trend, volatility, drawdowns and relative strength.

Everything here is deterministic arithmetic. The model reads these numbers; it never invents them.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from itertools import pairwise
from typing import Any

import numpy as np

from ..util import MARKET_CLOSE, MARKET_OPEN, MARKET_TZ, clamp, parse_iso, pct_change, rounded, trade_day

YEAR = 252
SEASONED_SESSIONS = 30  # fewer daily bars than this and the stock has only just listed
DRAWDOWN_EPISODE = 0.15  # a fall this deep counts as an episode worth remembering
VOL_GAUGE = ((0, 0), (20, 25), (40, 50), (70, 75), (120, 100))  # annualised vol % -> 0-100 gauge
# A day on which the stock parted from the benchmark by this many of its usual days, and by no less
# than this many percent, is a move to ask the reason of; they are listed this far back, this many.
MOVE_SIGMAS, MOVE_FLOOR_PCT = 2.5, 3.0
MOVE_SESSIONS, MOVES_SHOWN = 60, 6
# Two results filings within this many days are one set of results, amended. Not longer: a company
# that reports its deliveries or a first look three weeks before its earnings has made two
# disclosures, and the market answered each.
RESULTS_APART_DAYS = 10
REACTIONS_KEPT = 8


def with_live_quote(bars: list[list[Any]], quote: dict[str, Any] | None) -> list[list[Any]]:
    """Fold the latest trade into the daily series so the last bar always means "now".

    A trade on a day the series does not cover yet (pre-market, or bars not refreshed) opens a
    new bar; a trade from an older day changes nothing, so weekends never invent a session. A
    trade made in the night session (from 20:00) is the coming day's (``trade_day``): it leaves
    the finished day's close alone, and Sunday evening's opens Monday's bar, not one for Sunday.
    A quote that does not say the day's volume (a feed whose quotes carry none) refreshes a bar the
    series has but never opens one, so no day is shown as traded on no volume at all.
    """
    if not bars or not quote or not quote.get("price") or not quote.get("as_of"):
        return bars
    traded_at = parse_iso(quote["as_of"])
    traded_on = trade_day(traded_at).isoformat()
    price, volume = float(quote["price"]), float(quote.get("day_volume") or 0)
    if traded_on != traded_at.astimezone(MARKET_TZ).date().isoformat():
        volume = 0.0  # made at night: the day's volume a quote carries then is the finished day's
    if traded_on == bars[-1][0]:
        day, opened, high, low, _, bar_volume = bars[-1]
        return [*bars[:-1], [day, opened, max(high, price), min(low, price), price, max(bar_volume, volume)]]
    if traded_on > bars[-1][0]:
        if quote.get("day_volume") is None:
            return bars
        return [*bars, [traded_on, price, price, price, price, volume]]
    return bars


def weekly_bars(bars: list[list[Any]]) -> list[list[Any]]:
    """Daily bars folded into calendar weeks, each stamped with its first session."""
    weeks: dict[tuple[int, int], list[Any]] = {}
    for day, opened, high, low, close, volume in bars:
        week = weeks.setdefault(date.fromisoformat(day).isocalendar()[:2], [day, opened, high, low, close, 0])
        week[2:] = [max(week[2], high), min(week[3], low), close, week[5] + volume]
    return list(weeks.values())


def with_night(bars: list[list[Any]], night: list[list[Any]]) -> list[list[Any]]:
    """Intraday bars of the consolidated feed with the night venue's bars of the same interval
    folded in, as one series in time order.

    The two feeds carry different trades - the consolidated one the exchanges', the night venue's
    its own - so a bar both have for one moment is the trades of both: its high the higher, its
    low the lower, its volume the two together, and its open and close those of the feed that
    traded more then (which came first between the two is not said by either). A moment only one
    of them has is that one's bar as it is.
    """
    merged = {bar[0]: list(bar) for bar in bars}
    for bar in night:
        held = merged.get(bar[0])
        if held is None:
            merged[bar[0]] = list(bar)
            continue
        larger = bar if (bar[5] or 0) > (held[5] or 0) else held
        high, low = max(held[2], bar[2]), min(held[3], bar[3])
        merged[bar[0]] = [bar[0], larger[1], high, low, larger[4], (held[5] or 0) + (bar[5] or 0)]
    return [merged[moment] for moment in sorted(merged)]


def regular_session(bars: list[list[Any]], minutes: int) -> list[list[Any]]:
    """Intraday bars (epoch seconds) that overlap 09:30-16:00 New York time."""
    opens, closes = MARKET_OPEN.hour * 60 + MARKET_OPEN.minute, MARKET_CLOSE.hour * 60
    kept = []
    for bar in bars:
        local = datetime.fromtimestamp(bar[0], UTC).astimezone(MARKET_TZ)
        start = local.hour * 60 + local.minute
        if start < closes and start + minutes > opens:
            kept.append(bar)
    return kept


def _annualised_vol(log_returns: np.ndarray, window: int) -> float | None:
    if len(log_returns) < window:
        return None
    return float(np.std(log_returns[-window:], ddof=1) * np.sqrt(YEAR) * 100)


def _rsi(closes: np.ndarray, period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    changes = np.diff(closes)
    gains, losses = np.clip(changes, 0, None), np.clip(-changes, 0, None)
    average_gain, average_loss = gains[:period].mean(), losses[:period].mean()
    for gain, loss in zip(gains[period:], losses[period:], strict=True):  # Wilder smoothing
        average_gain = (average_gain * (period - 1) + gain) / period
        average_loss = (average_loss * (period - 1) + loss) / period
    if average_loss == 0:
        return 100.0
    return float(100 - 100 / (1 + average_gain / average_loss))


def drawdown_episodes(days: list[str], closes: np.ndarray) -> list[dict[str, Any]]:
    """Every fall of 15%+ from a prior high, and how long the stock stayed under water."""
    episodes: list[dict[str, Any]] = []
    peak = trough = 0

    def record(recovered_at: int | None) -> None:
        depth = 1 - closes[trough] / closes[peak]
        if depth >= DRAWDOWN_EPISODE:
            underwater = (
                None
                if recovered_at is None
                else (date.fromisoformat(days[recovered_at]) - date.fromisoformat(days[peak])).days
            )
            episodes.append(
                {
                    "peak_day": days[peak],
                    "trough_day": days[trough],
                    "depth_pct": round(float(-depth * 100), 1),
                    "underwater_days": underwater,
                }
            )

    for index in range(1, len(closes)):
        if closes[index] >= closes[peak]:
            record(index)
            peak = trough = index
        elif closes[index] < closes[trough]:
            trough = index
    record(None)
    return episodes


def annual_volatility(market: dict[str, Any] | None, *, prefer: str = "hv60_pct") -> float | None:
    """The best annualised volatility the history supports: the preferred window, else a shorter one."""
    measured = (market or {}).get("volatility") or {}
    return next(
        (measured[key] for key in (prefer, "hv60_pct", "hv20_pct", "hv_recent_pct") if measured.get(key)),
        None,
    )


def volatility_gauge(annual_vol_pct: float | None) -> int | None:
    if annual_vol_pct is None:
        return None
    xs, ys = zip(*VOL_GAUGE, strict=True)
    return round(float(np.interp(annual_vol_pct, xs, ys)))


def market_metrics(
    bars: list[list[Any]],
    *,
    benchmark_bars: list[list[Any]] | None = None,
    session_fraction: float = 1.0,
    overview: bool = False,
) -> dict[str, Any] | None:
    """Summarise daily bars, oldest first; the last bar is treated as the current price.

    A stock that has only just listed still gets every number its short history supports:
    ``history_sessions`` says how short it is, and the windows that do not fit yet are None.
    The overview needs only the latest price and change, trend and volatility gauge.
    """
    if len(bars) < 2:
        return None
    # The longest window on the overview is the 200-session moving average.
    if overview:
        bars = bars[-200:]
    closes = np.array([bar[4] for bar in bars], dtype=float)
    price, prev_close = float(closes[-1]), float(closes[-2])

    def back(sessions: int) -> float | None:
        return pct_change(price, float(closes[-1 - sessions])) if len(closes) > sessions else None

    def average(window: int) -> float | None:
        return float(closes[-window:].mean()) if len(closes) >= window else None

    ma20, ma50, ma200, month = average(20), average(50), average(200), back(21)
    trend_score = sum(
        weight * (1 if left > right else -1)
        for left, right, weight in (
            (price, ma20, 15),
            (price, ma50, 25),
            (price, ma200, 30),
            (ma50, ma200, 20),
        )
        if left is not None and right is not None
    ) + (0 if month is None else 10 if month > 0 else -10)
    trend_label = "上升趋势" if trend_score >= 40 else "下降趋势" if trend_score <= -40 else "震荡"
    if len(bars) < SEASONED_SESSIONS:
        trend_label = "上市不久"  # a few sessions are not a trend

    log_returns = np.diff(np.log(closes))
    hv20, hv60 = _annualised_vol(log_returns, 20), _annualised_vol(log_returns, 60)
    # No twenty-session window yet: the handful of sessions there are still say how wild it is.
    hv_recent = (
        _annualised_vol(log_returns, len(log_returns)) if hv20 is None and len(log_returns) >= 5 else None
    )
    gauge = volatility_gauge(max(filter(None, (hv20, hv60, hv_recent)), default=None))
    spot = {
        "price": rounded(price),
        "prev_close": rounded(prev_close),
        "change_pct": rounded(pct_change(price, prev_close)),
    }
    trend = {
        "score": int(clamp(trend_score, -100, 100)),
        "label": trend_label,
        "ma20": rounded(ma20),
        "ma50": rounded(ma50),
        "ma200": rounded(ma200),
    }
    if overview:
        return {**spot, "trend": trend, "volatility": {"gauge": gauge}}

    days = [bar[0] for bar in bars]
    opens, highs, lows, volumes = (
        np.array([bar[column] for bar in bars], dtype=float) for column in (1, 2, 3, 5)
    )
    year_high, year_low = float(highs[-YEAR:].max()), float(lows[-YEAR:].min())
    # Over every session there is: what a fund is rated on, because sixty sessions say how the
    # market has been lately and not how the thing swings.
    hv_long = _annualised_vol(log_returns, len(log_returns)) if len(log_returns) >= 60 else None
    true_range = np.maximum(highs[1:], closes[:-1]) - np.minimum(lows[1:], closes[:-1])
    gaps = np.abs(opens[1:] / closes[:-1] - 1) * 100

    episodes = drawdown_episodes(days, closes)
    recovered = [episode["underwater_days"] for episode in episodes if episode["underwater_days"]]
    running_peak = np.maximum.accumulate(closes[-YEAR:])
    usual_volume = float(volumes[-21:-1].mean())

    relative: dict[str, Any] = {
        "beta_1y": None,
        "correlation_1y": None,
        "excess_return_1m_pct": None,
        "excess_return_3m_pct": None,
    }
    if benchmark_bars:
        benchmark = {bar[0]: bar[4] for bar in benchmark_bars}
        paired = [
            (close, benchmark[day]) for day, close in zip(days, closes, strict=True) if day in benchmark
        ]
        if len(paired) > 70:
            own, market = (
                np.diff(np.log(np.array(series, dtype=float)[-YEAR - 1 :]))
                for series in zip(*paired, strict=True)
            )
            variance = float(np.var(market, ddof=1))
            if variance > 0:
                relative["beta_1y"] = rounded(float(np.cov(own, market, ddof=1)[0, 1] / variance))
                relative["correlation_1y"] = rounded(float(np.corrcoef(own, market)[0, 1]))
            for label, sessions in (("excess_return_1m_pct", 21), ("excess_return_3m_pct", 63)):
                then = paired[-1 - sessions]
                relative[label] = rounded((paired[-1][0] / then[0] - paired[-1][1] / then[1]) * 100, 1)

    candidates = sorted(
        {
            level
            for level in (
                ma20,
                ma50,
                ma200,
                year_high,
                year_low,
                float(highs[-21:-1].max()),
                float(lows[-21:-1].min()),
            )
            if level is not None
        }
    )
    windows = {
        "5d": 5,
        "1m": 21,
        "3m": 63,
        "6m": 126,
        **{f"{years}y": years * YEAR for years in (1, 2, 3, 5)},
    }
    return {
        **spot,
        "as_of": days[-1],
        "history_sessions": len(bars),
        "history_from": days[0],
        "return_from": {
            label: days[-1 - size] if len(bars) > size else None for label, size in windows.items()
        },
        "returns_pct": {label: rounded(back(sessions), 1) for label, sessions in windows.items()},
        "trend": trend,
        "range_52w": {
            "high": rounded(year_high),
            "low": rounded(year_low),
            "position_pct": rounded((price - year_low) / (year_high - year_low) * 100, 0)
            if year_high > year_low
            else None,
            "from_high_pct": rounded(pct_change(price, year_high), 1),
        },
        "rsi14": rounded(_rsi(closes), 0),
        "volatility": {
            "hv20_pct": rounded(hv20, 1),
            "hv60_pct": rounded(hv60, 1),
            "hv_long_pct": rounded(hv_long, 1),
            "hv_recent_pct": rounded(hv_recent, 1),  # from every session there is, while there are too few
            "daily_sigma_pct": rounded((hv20 or hv_recent) / np.sqrt(YEAR), 2) if hv20 or hv_recent else None,
            "atr_pct": rounded(float(true_range[-14:].mean()) / price * 100, 2),
            "average_gap_pct": rounded(float(gaps[-60:].mean()), 2),
            "gauge": gauge,
        },
        "drawdown": {
            "max_1y_pct": rounded(float((closes[-YEAR:] / running_peak - 1).min() * 100), 1),
            "max_pct": rounded(float((closes / np.maximum.accumulate(closes) - 1).min() * 100), 1),
            "worst": sorted(episodes, key=lambda episode: episode["depth_pct"])[:3],
            "episodes": len(episodes),
            "median_underwater_days": int(np.median(recovered)) if recovered else None,
            "history_years": rounded(len(closes) / YEAR, 1),
        },
        "relative": relative,
        "liquidity": {
            "dollar_volume_20d": rounded(float((closes[-21:-1] * volumes[-21:-1]).mean()), 0),
            "volume_ratio": rounded(float(volumes[-1]) / (usual_volume * max(session_fraction, 0.1)), 2)
            if volumes[-1] > 0 and usual_volume > 0
            else None,
        },
        "levels": {
            "support": [rounded(level) for level in candidates if level < price][-2:],
            "resistance": [rounded(level) for level in candidates if level > price][:2],
        },
    }


def run_up_before(bars: list[list[Any]], day: str, sessions: int = 3) -> dict[str, Any] | None:
    """Price and volume behaviour in the sessions just before ``day``.

    A stock that already moved hard before the headline suggests the news leaked, was
    front-run, or is being used to explain a move that someone manufactured.
    """
    index = next((position for position, bar in enumerate(bars) if bar[0] >= day), len(bars))
    if index < 45:
        return None
    closes = np.array([bar[4] for bar in bars[:index]], dtype=float)
    volumes = np.array([bar[5] for bar in bars[:index]], dtype=float)
    daily_sigma = float(np.std(np.diff(np.log(closes[-41:-sessions])), ddof=1))
    move = float(np.log(closes[-1] / closes[-1 - sessions]))
    baseline_volume = float(volumes[-23:-sessions].mean())
    return {
        "sessions": sessions,
        "return_pct": rounded(float(np.exp(move) - 1) * 100, 1),
        "sigmas": rounded(move / (daily_sigma * float(np.sqrt(sessions))), 1) if daily_sigma > 0 else None,
        "volume_ratio": rounded(float(volumes[-sessions:].mean()) / baseline_volume, 1)
        if baseline_volume > 0
        else None,
    }


def large_moves(
    bars: list[list[Any]], benchmark_bars: list[list[Any]], *, sessions: int = MOVE_SESSIONS
) -> list[dict[str, Any]]:
    """The days, newest first, on which the stock left the benchmark far behind or far ahead.

    What the whole market did that day is taken out first: a stock that fell four percent with an
    index that fell three did little of its own. What is left is measured against the stock's own
    usual day, read off the middle of its days (the median distance from their median), so that the
    large moves themselves do not stretch the yardstick they are measured by.
    """
    market = {bar[0]: bar[4] for bar in benchmark_bars}
    days = [bar for bar in bars[-YEAR - 1 :] if bar[0] in market]
    apart = [
        (later, (later[4] / earlier[4] - market[later[0]] / market[earlier[0]]) * 100)
        for earlier, later in pairwise(days)
        if earlier[4] > 0 and market[earlier[0]] > 0
    ]
    if len(apart) < SEASONED_SESSIONS:
        return []
    gaps = np.array([gap for _, gap in apart])
    usual = float(np.median(np.abs(gaps - np.median(gaps)))) * 1.4826  # the sigma of a normal day
    place = {bar[0]: index for index, bar in enumerate(bars)}
    moves = []
    for bar, gap in apart[-sessions:]:
        if usual <= 0 or abs(gap) < max(MOVE_SIGMAS * usual, MOVE_FLOOR_PCT):
            continue
        at = place[bar[0]]
        before = [row[5] for row in bars[max(at - 20, 0) : at] if row[5]]
        moves.append(
            {
                "day": bar[0],
                "previous": bars[at - 1][0],  # the session before: a move's hours run from its close
                "change_pct": rounded(pct_change(bar[4], bars[at - 1][4]), 1),
                "excess_pct": rounded(gap, 1),
                "sigmas": rounded(gap / usual, 1),
                "volume_ratio": rounded(bar[5] / float(np.mean(before)), 1) if before and bar[5] else None,
            }
        )
    return moves[::-1][:MOVES_SHOWN]


def reaction_day(days: list[str], reported: datetime) -> int | None:
    """Where in ``days`` (sessions, oldest first) the market first answered something made public at
    ``reported``: that day's session where it was out before the close, else the next one's."""
    local = reported.astimezone(MARKET_TZ)
    day = local.date().isoformat()
    at = next((index for index, session in enumerate(days) if session >= day), None)
    if at is None:
        return None
    if days[at] == day and local.time() >= MARKET_CLOSE:
        at += 1
    return at if at < len(days) else None


def earnings_reactions(bars: list[list[Any]], reported: list[str]) -> dict[str, Any] | None:
    """What the stock did on the session that first answered each of its last results: close on
    close, newest first, and how large those days have been. ``reported`` is when each results
    filing was accepted (UTC), which says whether the answer came that day or the next."""
    days = [bar[0] for bar in bars]
    firsts: list[datetime] = []
    for moment in sorted(parse_iso(stamp) for stamp in reported):
        # The same results again within days - an amendment - are not another set of results: the
        # market answered the first.
        if not firsts or (moment - firsts[-1]).days >= RESULTS_APART_DAYS:
            firsts.append(moment)
    moves: list[dict[str, Any]] = []
    for moment in reversed(firsts):
        at = reaction_day(days, moment)
        if at is None or at == 0:
            continue
        moves.append({"day": days[at], "change_pct": rounded(pct_change(bars[at][4], bars[at - 1][4]), 1)})
        if len(moves) == REACTIONS_KEPT:
            break
    sizes = [abs(move["change_pct"]) for move in moves if move["change_pct"] is not None]
    if not sizes:
        return None
    return {
        "count": len(sizes),
        "moves": moves,
        "average_abs_pct": rounded(float(np.mean(sizes)), 1),
        "largest_abs_pct": rounded(max(sizes), 1),
        "up": sum(move["change_pct"] > 0 for move in moves if move["change_pct"] is not None),
    }
