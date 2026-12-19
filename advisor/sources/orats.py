"""ORATS datav2 option research over REST.

Official delayed/live references and FAQ read on 2026-12-11 (orats.com/docs and
orats.com/faq); verified with mock replies. ORATS derives its underlying reference value
from options. It does not supply genuine stock prices, and this adapter returns neither
stock quotes nor bars. It is never an order-price source.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import date, timedelta
from typing import Any

from .. import wording
from ..util import finite, iso, market_day
from . import Http, SourceError, analysis_answer, analysis_contract
from .market_rest import dated, positive
from .restmarket import RequestBudget, expect, read_json, records, token

BASE = "https://api.orats.io/datav2"
OCC = re.compile(r"^[A-Z0-9.\-]{1,6}\d{6}[CP]\d{8}$")
TICKER = re.compile(r"^[A-Z0-9.\-]{1,16}$")
MAX_CACHED_CHAINS = 32
BATCH_QUOTES = 10


class Orats:
    name = "orats"
    label = "ORATS"
    chain_windows = True
    execution_quotes = False

    def __init__(self, http: Http, api_token: str, plan: str = "") -> None:
        self._http, self._token = http, token(api_token)
        level = plan.strip().lower() or "delayed"
        if level not in ("delayed", "live"):
            raise ValueError(wording.say("ORATS 套餐请填写 Delayed 或 Live"))
        self.cache_tag = level
        self._live = level == "live"
        # A conservative rolling month. Larger paid tiers can still use this integration at its cap.
        self._budget = RequestBudget(self.name, (60, 1000), (30 * 86400, 100000 if self._live else 20000))
        self._cached: dict[str, tuple[float, dict[str, Any]]] = {}
        self._chain_lock = asyncio.Lock()

    @property
    def feeds(self) -> dict[str, str]:
        return {
            "options": wording.say("ORATS 实时研究") if self._live else wording.say("ORATS 延迟约 15 分钟")
        }

    async def _get(self, path: str, **params: Any) -> list[dict[str, Any]]:
        api = BASE + ("/live" if self._live else "")
        data = await read_json(
            self._http, self.name, api + path, self._budget, params={"token": self._token, **params}
        )
        return records(expect(data, dict, self.name).get("data"), self.name)

    async def check(self) -> None:
        chain = await self._chain("SPY")
        if not chain["contracts"]:
            raise SourceError(self.name, wording.say("ORATS 没有返回 SPY 的期权链"))

    async def _chain(self, symbol: str) -> dict[str, Any]:
        if not TICKER.fullmatch(symbol):
            raise SourceError(self.name, wording.say("ORATS 股票代码格式不正确"), 400)
        async with self._chain_lock:
            cached = self._cached.get(symbol)
            if cached and time.monotonic() - cached[0] < (30 if self._live else 180):
                return cached[1]
            rows = await self._get("/strikes", ticker=symbol)
            answer = self._read_chain(rows, symbol)
            if len(self._cached) >= MAX_CACHED_CHAINS:
                self._cached.pop(next(iter(self._cached)))
            self._cached[symbol] = (time.monotonic(), answer)
            return answer

    def _read_chain(self, rows: list[dict[str, Any]], symbol: str) -> dict[str, Any]:
        found = {}
        # Paired strikes are research rows rather than a listing of distinct OPRA contracts.
        issues = ["terms_unavailable"]
        if not self._live:
            issues.append("indicative_quotes")
        for row in rows:
            try:
                expiry = date.fromisoformat(row["expirDate"])
            except (ValueError, KeyError, TypeError):
                issues.append("unreadable_contracts")
                continue
            strike = positive(row.get("strike"))
            if row.get("ticker") != symbol or strike is None:
                issues.append("unreadable_contracts")
                continue
            if expiry < market_day():
                continue
            call_delta = finite(row.get("delta"))
            if call_delta is not None and not 0 <= call_delta <= 1:
                call_delta = None
            quoted = dated(row.get("quoteDate"))
            settle = row.get("expiryTod")
            session = settle.lower() if isinstance(settle, str) and settle.lower() in ("am", "pm") else ""
            for side in ("call", "put"):
                # Do not invent an OCC root for a paired strike. E.g. SPX and SPXW are not
                # interchangeable, and the source may combine regular and adjusted series.
                identifier = f"ORATS:{symbol}:{expiry}:{strike}:{side}:{session}"
                if identifier in found:
                    issues.append("unreadable_contracts")
                    continue
                found[identifier] = analysis_contract(
                    {
                        "symbol": identifier,
                        "kind": side,
                        "expiry": expiry.isoformat(),
                        "strike": strike,
                        "bid": positive(row.get(f"{side}BidPrice")),
                        "ask": positive(row.get(f"{side}AskPrice")),
                        "last": None,  # the published callValue/putValue are theoretical values
                        "iv": positive(row.get("smvVol")) or positive(row.get(f"{side}MidIv")),
                        "delta": call_delta - 1 if call_delta is not None and side == "put" else call_delta,
                        "gamma": finite(row.get("gamma")),
                        "volume": finite(row.get(f"{side}Volume")),
                        "open_interest": finite(row.get(f"{side}OpenInterest")),
                    },
                    theta=finite(row.get("theta")),
                    vega=finite(row.get("vega")),
                    rho=finite(row.get("rho")),
                    quote_at=iso(quoted) if quoted else None,
                    bid_size=finite(row.get(f"{side}BidSize")),
                    ask_size=finite(row.get(f"{side}AskSize")),
                    feed=self.feeds["options"],
                )
        return analysis_answer(found.values(), complete=False, issues=issues)

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        return await self._chain(symbol)

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        first, last = (bound.isoformat() for bound in (expiries or (today, today + timedelta(days=60))))
        low, high = strikes or (spot * 0.75, spot * 1.25)
        return [
            row
            for row in (await self._chain(symbol))["contracts"]
            if first <= row["expiry"] <= last and low <= row["strike"] <= high
        ]

    async def option_quotes(self, contracts: list[str]) -> dict[str, dict[str, Any]]:
        """Research snapshots by exact OCC identity. Paired-strike identifiers cannot be quoted here."""
        names = {
            key: name for name in contracts if OCC.fullmatch(key := name.strip().replace(" ", "").upper())
        }
        symbols = list(names)
        found = {}
        for offset in range(0, len(symbols), BATCH_QUOTES):
            batch = symbols[offset : offset + BATCH_QUOTES]
            for row in await self._get("/strikes/options", tickers=",".join(batch)):
                key = str(row.get("optionSymbol", "")).replace(" ", "").upper()
                if key not in batch:
                    continue
                quote = dated(row.get("quoteDate"))
                found[names[key]] = {
                    "bid": positive(row.get("bidPrice")),
                    "ask": positive(row.get("askPrice")),
                    "as_of": iso(quote) if quote else None,
                }
        return found
