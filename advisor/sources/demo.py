"""Simulated market data for previewing the dashboard without an API key (ADVISOR_DEMO=1).

Prices and option chains are generated deterministically from the ticker, so history never
changes between restarts and is obviously not real. The UI shows a banner while this is active.
"""

from __future__ import annotations

import hashlib
import math
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from .. import wording
from ..util import MARKET_OPEN, MARKET_TZ, market_day, pct_change
from . import analysis_answer, analysis_contract

EPOCH = date(2021, 1, 4)
RISK_FREE = 0.04
TRADING_DAYS = 252
INDEX_FUNDS = frozenset({"SPY", "QQQ", "VOO", "IWM", "DIA"})
# The funds a stock is read beside (``analytics/peers.py``): each follows the market by its beta with
# a small wobble of its own and no jumps, so that what one's return over another's says is of a
# believable size - a bond fund that swung like a small stock would make the demo's market look broken.
QUIET_FUNDS: dict[str, tuple[float, float]] = {"RSP": (0.95, 0.04), "HYG": (0.30, 0.03), "IEI": (-0.05, 0.03)}
SECTOR_FUNDS = frozenset(
    {"SMH", "IGV", "XBI", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"}
)
SECTOR_FUND = (1.1, 0.09)
MARKET_VOL, MARKET_DRIFT = 0.16, 0.10
SESSION_MINUTES = 390
INTERVAL_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}
HOLDINGS = {"NVDA": 40, "AAPL": 25, "TSLA": 15}  # a made-up portfolio, bought 120 sessions ago
HOLDING_SESSIONS = 120
CASH = 60_000.0
# The chain this market lists: weekly expiries for two months, monthly ones for fifteen, and the
# Januaries of the years after, as far out as long-dated contracts are listed; strikes from well
# under the price to well over it. ``option_chain`` is a window of it and ``analysis_chain`` all of it.
LISTED_MONTHS = 15
LISTED_JANUARIES = 3
LISTED_STRIKES = (0.4, 1.8)


def _rng(*parts: object) -> np.random.Generator:
    digest = hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()
    return np.random.default_rng(int(digest[:12], 16))


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _black_scholes(spot: float, strike: float, years: float, vol: float, call: bool) -> tuple[float, float]:
    """Price and delta of a European option; plenty for a believable demo chain."""
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RISK_FREE + 0.5 * vol * vol) * years) / spread
    d2 = d1 - spread
    discount = math.exp(-RISK_FREE * years)
    if call:
        return spot * _normal_cdf(d1) - strike * discount * _normal_cdf(d2), _normal_cdf(d1)
    return strike * discount * _normal_cdf(-d2) - spot * _normal_cdf(-d1), _normal_cdf(d1) - 1.0


def _greeks(spot: float, strike: float, years: float, vol: float, call: bool) -> dict[str, float]:
    """Gamma, and theta for a day, vega for a point of volatility and rho for a point of interest."""
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RISK_FREE + 0.5 * vol * vol) * years) / spread
    d2 = d1 - spread
    density = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    discounted = strike * math.exp(-RISK_FREE * years)
    carry = -RISK_FREE * discounted * _normal_cdf(d2) if call else RISK_FREE * discounted * _normal_cdf(-d2)
    rho = discounted * years * (_normal_cdf(d2) if call else -_normal_cdf(-d2))
    return {
        "gamma": round(density / (spot * spread), 6),
        "theta": round((-spot * density * vol / (2.0 * math.sqrt(years)) + carry) / 365, 4),
        "vega": round(spot * density * math.sqrt(years) / 100, 4),
        "rho": round(rho / 100, 4),
    }


def _drawn(*parts: object) -> tuple[float, float]:
    """Two numbers between 0 and 1 that are one contract's own, whichever window it is read in."""
    digest = hashlib.sha1("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8]) / 2**64, int.from_bytes(digest[8:16]) / 2**64


def _listed_expiries(today: date) -> list[date]:
    """Every expiry the simulated chain lists, nearest first."""
    first_friday = today + timedelta(days=(4 - today.weekday()) % 7 or 7)
    weekly = [first_friday + timedelta(weeks=week) for week in range(8)]
    monthly = [day for day in _third_fridays(today, months=LISTED_MONTHS) if day > weekly[-1]]
    januaries = []
    for year in range(today.year + 1, today.year + 1 + LISTED_JANUARIES):
        first = date(year, 1, 1)
        januaries.append(first + timedelta(days=(4 - first.weekday()) % 7 + 14))
    return weekly + monthly + [day for day in januaries if day > monthly[-1]]


def _third_fridays(today: date, months: int) -> list[date]:
    """The monthly expiries of the next ``months`` months, where the longer-dated contracts are listed."""
    days = []
    for ahead in range(months + 1):
        first = date(today.year + (today.month - 1 + ahead) // 12, (today.month - 1 + ahead) % 12 + 1, 1)
        days.append(first + timedelta(days=(4 - first.weekday()) % 7 + 14))
    return days


def _strike_step(spot: float) -> float:
    return next(
        step for limit, step in ((25, 0.5), (60, 1), (150, 2.5), (400, 5), (math.inf, 10)) if spot < limit
    )


class DemoMarket:
    name = "demo"

    @property
    def label(self) -> str:  # what the Settings and stock pages call it, in the reader's language
        return wording.say("演示")

    @property
    def feeds(self) -> dict[str, str]:
        simulated = wording.say("模拟数据")
        return {"stocks": simulated, "options": simulated}

    def __init__(self) -> None:
        self._paths: dict[tuple[str, date], list[list[Any]]] = {}

    async def check(self) -> None:
        return None

    @staticmethod
    def _fund(symbol: str) -> tuple[float, float] | None:
        """(beta to the market, a volatility of its own) of a fund that is read beside stocks."""
        return QUIET_FUNDS.get(symbol) or (SECTOR_FUND if symbol in SECTOR_FUNDS else None)

    @classmethod
    def _volatility(cls, symbol: str) -> float:
        if symbol in INDEX_FUNDS:
            return MARKET_VOL
        if fund := cls._fund(symbol):
            return math.hypot(fund[0] * MARKET_VOL, fund[1])
        return float(_rng(symbol, "volatility").uniform(0.22, 0.75))

    def _path(self, symbol: str) -> list[list[Any]]:
        """Full daily history from EPOCH; each quantity has its own stream so history is append-only."""
        today = market_day()
        if (symbol, today) not in self._paths:
            days = [EPOCH + timedelta(days=offset) for offset in range((today - EPOCH).days + 1)]
            days = [day for day in days if day.weekday() < 5]
            count, annual_vol = len(days), self._volatility(symbol)
            # One shared market factor, so simulated stocks carry a believable beta to the index.
            steps = _rng("market").normal(
                (MARKET_DRIFT - 0.5 * MARKET_VOL**2) / TRADING_DAYS,
                MARKET_VOL / math.sqrt(TRADING_DAYS),
                count,
            )
            if fund := self._fund(symbol):
                steps = fund[0] * steps + _rng(symbol, "steps").normal(
                    -0.5 * fund[1] ** 2 / TRADING_DAYS, fund[1] / math.sqrt(TRADING_DAYS), count
                )
            elif symbol not in INDEX_FUNDS:
                beta = float(_rng(symbol, "beta").uniform(0.6, 1.7))
                own_vol = math.sqrt(max(annual_vol**2 - (beta * MARKET_VOL) ** 2, 0.01))
                own_drift = float(_rng(symbol, "drift").uniform(-0.10, 0.20))
                steps = beta * steps + _rng(symbol, "steps").normal(
                    (own_drift - 0.5 * own_vol**2) / TRADING_DAYS, own_vol / math.sqrt(TRADING_DAYS), count
                )
                steps += (_rng(symbol, "jump-days").random(count) < 0.015) * _rng(symbol, "jumps").normal(
                    0, 0.09, count
                )
            closes = float(_rng(symbol, "start").uniform(8, 90)) * np.exp(np.cumsum(steps))
            opens = np.concatenate([[closes[0]], closes[:-1]])
            opens = opens * np.exp(_rng(symbol, "gaps").normal(0, annual_vol / 60, count))
            wiggle = np.abs(_rng(symbol, "range").normal(0, annual_vol / 45, count))
            highs, lows = np.maximum(opens, closes) * (1 + wiggle), np.minimum(opens, closes) * (1 - wiggle)
            base_volume = float(_rng(symbol, "volume-base").uniform(2e6, 4e7))
            volumes = (
                base_volume * _rng(symbol, "volume").lognormal(0, 0.35, count) * (1 + 12 * np.abs(steps))
            )
            self._paths = {key: path for key, path in self._paths.items() if key[1] == today}
            self._paths[symbol, today] = [
                [
                    day.isoformat(),
                    round(float(o), 2),
                    round(float(h), 2),
                    round(float(low), 2),
                    round(float(c), 2),
                    int(v),
                ]
                for day, o, h, low, c, v in zip(days, opens, highs, lows, closes, volumes, strict=True)
            ]
        return self._paths[symbol, today]

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        first_day = start.isoformat()
        return {symbol: [bar for bar in self._path(symbol) if bar[0] >= first_day] for symbol in symbols}

    async def intraday_calendar(self, start: date, end: date) -> list[tuple[int, int]]:
        sessions = []
        while start <= end:
            if start.weekday() < 5 and start >= EPOCH:
                t = int(datetime.combine(start, MARKET_OPEN, MARKET_TZ).timestamp())
                sessions.append((t, t + SESSION_MINUTES * 60))
            start += timedelta(days=1)
        return sessions

    async def intraday_minutes(self, symbols: list[str], start: int, end: int) -> dict[str, list]:
        return {
            name: [
                r
                for day in self._path(name)
                if start - SESSION_MINUTES * 60
                < int(datetime.combine(date.fromisoformat(day[0]), MARKET_OPEN, MARKET_TZ).timestamp())
                < end
                for r in self._session(name, day, 1)
                if start <= r[0] < end
            ]
            for name in symbols
        }

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        first_day = (start.astimezone(MARKET_TZ).date() if isinstance(start, datetime) else start).isoformat()
        if interval == "1d":
            return await self.daily_bars(symbols, date.fromisoformat(first_day))
        if interval == "1mo":
            months: dict[str, dict[str, list[Any]]] = {symbol: {} for symbol in symbols}
            for symbol in symbols:
                for day, opened, high, low, close, volume in self._path(symbol):
                    bar = months[symbol].setdefault(day[:7], [f"{day[:7]}-01", opened, high, low, close, 0])
                    bar[2:] = [max(bar[2], high), min(bar[3], low), close, bar[5] + volume]
            return {symbol: list(months[symbol].values()) for symbol in symbols}
        return {
            symbol: [
                bar
                for day in self._path(symbol)
                if day[0] >= first_day
                for bar in self._session(symbol, day, INTERVAL_MINUTES[interval])
            ]
            for symbol in symbols
        }

    @staticmethod
    def _session(symbol: str, day: list[Any], minutes: int) -> list[list[Any]]:
        """One regular session cut into bars that open, close and range exactly like the daily bar."""
        session_day, opened, high, low, close, volume = day
        count = math.ceil(SESSION_MINUTES / minutes)
        rng = _rng(symbol, session_day, minutes)
        walk = np.concatenate([[0.0], np.cumsum(rng.normal(0, 1, count))])
        walk -= np.linspace(0, walk[-1], count + 1)  # a bridge: ends where it began
        span = float(walk.max() - walk.min()) or 1.0
        path = np.linspace(opened, close, count + 1) + walk / span * (high - low) * 0.6
        path = np.clip(path, low, high)
        shape = 1.6 - np.sin(np.linspace(0, math.pi, count))  # busy open and close, quiet lunch
        volumes = volume * shape / shape.sum()
        first = datetime.combine(date.fromisoformat(session_day), MARKET_OPEN, MARKET_TZ)
        bars = []
        for index in range(count):
            start_price, end_price = float(path[index]), float(path[index + 1])
            wick = abs(float(rng.normal(0, (high - low) * 0.04)))
            bars.append(
                [
                    int((first + timedelta(minutes=index * minutes)).timestamp()),
                    round(start_price, 2),
                    round(min(high, max(start_price, end_price) + wick), 2),
                    round(max(low, min(start_price, end_price) - wick), 2),
                    round(end_price, 2),
                    int(volumes[index]),
                ]
            )
        return bars

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        quotes = {}
        for symbol in symbols:
            last, previous = self._path(symbol)[-1], self._path(symbol)[-2]
            quotes[symbol] = {
                "price": last[4],
                "prev_close": previous[4],
                "change_pct": pct_change(last[4], previous[4]),
                "day_volume": float(last[5]),
                "as_of": f"{last[0]}T20:00:00Z",
                "bid": round(last[4] - 0.01, 2),
                "ask": last[4],
            }
        return quotes

    async def positions(self) -> list[dict[str, Any]]:
        positions = []
        for symbol, shares in HOLDINGS.items():
            path = self._path(symbol)
            price, cost, previous = path[-1][4], path[-HOLDING_SESSIONS][4], path[-2][4]
            positions.append(
                {
                    "symbol": symbol,
                    "shares": float(shares),
                    "available": float(shares),
                    "cost_basis": cost,
                    "price": price,
                    "market_value": round(price * shares, 2),
                    "unrealised_pl": round((price - cost) * shares, 2),
                    "unrealised_pct": pct_change(price, cost),
                    "day_change_pct": pct_change(price, previous),
                }
            )
        return positions

    async def account(self) -> dict[str, Any]:
        held = sum(position["market_value"] for position in await self.positions())
        return {
            "id": "demo",
            "paper": True,
            "equity": round(CASH + held, 2),
            "last_equity": None,
            "cash": CASH,
            "buying_power": CASH,
            "currency": "USD",
        }

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        first, last = expiries or (today + timedelta(days=1), today + timedelta(days=60))
        low, high = strikes or (spot * 0.75, spot * 1.25)
        return [contract for contract, _ in self._chain(symbol, spot, today, (first, last), (low, high))]

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        """Every contract the simulated chain lists, for an analysis to read (``sources``: AnalysisChain).

        The same contracts at the same quotes as ``option_chain`` gives for a window, with the
        Greeks the same pricing gives. Nobody quoted or traded any of it, so no time and no size
        is made up for a quote, and ``issues`` says ``simulated``.
        """
        today = market_day()
        low, high = (spot * edge for edge in LISTED_STRIKES)
        contracts = [
            analysis_contract(
                contract | {"gamma": greeks["gamma"]},
                theta=greeks["theta"],
                vega=greeks["vega"],
                rho=greeks["rho"],
                feed="simulated",
            )
            for contract, greeks in self._chain(symbol, spot, today, (today, date.max), (low, high))
        ]
        return analysis_answer(contracts, complete=True, issues=["simulated"])

    def _chain(
        self,
        symbol: str,
        spot: float,
        today: date,
        expiries: tuple[date, date],
        strikes: tuple[float, float],
    ) -> list[tuple[dict[str, Any], dict[str, float]]]:
        """The listed contracts of a window, each with the Greeks its own pricing gives.

        A contract is the same whichever window it is read in: its quote follows from the price
        and its terms, and its open interest and volume are drawn for it alone.
        """
        step, annual_vol = _strike_step(spot), self._volatility(symbol)
        first_friday = today + timedelta(days=(4 - today.weekday()) % 7 or 7)
        (first, last), (low, high) = expiries, strikes
        low, high = max(low, spot * LISTED_STRIKES[0]), min(high, spot * LISTED_STRIKES[1])
        listed = [round(step * index, 2) for index in range(max(int(low / step), 1), int(high / step) + 2)]
        contracts = []
        for expiry in _listed_expiries(today):
            if not first <= expiry <= last:
                continue
            years = max((expiry - today).days, 1) / 365
            term_vol = annual_vol * max(1.12 - 0.02 * (expiry - first_friday).days / 7, 0.85)
            for strike in listed:
                moneyness = math.log(strike / spot)
                vol = term_vol * (1 + 0.9 * moneyness**2 - 0.35 * moneyness)
                crowd = math.exp(-((moneyness / 0.09) ** 2)) * (1.6 if strike % (step * 5) == 0 else 1.0)
                strike_code = f"{round(strike * 1000):08d}"
                for call in (True, False):
                    price, delta = _black_scholes(spot, strike, years, vol, call)
                    lean = 1.15 if call == (moneyness > 0) else 0.75
                    contract_symbol = f"{symbol}{expiry:%y%m%d}{'C' if call else 'P'}{strike_code}"
                    held, traded = _drawn(contract_symbol, "chain", today)
                    interest = int(crowd * lean * (600 + held * 4600))
                    contracts.append(
                        (
                            {
                                "symbol": contract_symbol,
                                "kind": "call" if call else "put",
                                "strike": strike,
                                "expiry": expiry.isoformat(),
                                "bid": round(max(price * 0.97, 0.01), 2),
                                "ask": round(max(price * 1.03, 0.02), 2),
                                "last": round(max(price, 0.01), 2),
                                "iv": round(vol, 4),
                                "delta": round(delta, 4),
                                "gamma": None,
                                "volume": float(int(interest * (0.05 + traded * 0.85))),
                                "open_interest": float(interest),
                                "plan_quote": {
                                    "underlying": symbol,
                                    "quote_at": None,
                                    "quote_feed": "simulated",
                                    "multiplier": 100,
                                    "deliverable_shares": 100,
                                    "standard": True,
                                    "style": "european",
                                },
                            },
                            _greeks(spot, strike, years, vol, call),
                        )
                    )
        return contracts

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 1) -> list[dict[str, Any]]:
        return []
