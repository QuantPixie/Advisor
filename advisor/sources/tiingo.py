"""Tiingo 24x5 reference prices, historical bars, and optional company news over REST.

Built from https://www.tiingo.com/documentation/ (read 2026-12-11). The 24x5 product reports
a derived reference price, which can be a midpoint, and a feed update time. We do not expose
its derived liquidity measures as executable bid/ask, use it for order checks, or promise
night-session execution. The intraday schema says the bar date is the time it pertains to;
we use it as the opening timestamp as on the other charts. Tested on documented response
shapes locally and checked with a free key on 2026-12-11.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote

from .. import wording
from ..util import finite, html_to_text, iso, pct_change
from . import Http, SourceError
from .restmarket import (
    _BAD_INTERVAL,
    RequestBudget,
    check_quote,
    first_day,
    first_moment,
    moment,
    news_url,
    ohlcv,
    positive,
    read_json,
    records,
    symbol_reads,
    token,
)

BASE = "https://api.tiingo.com"
INTRADAY = "/tiingo/equity/intraday"
INTRADAY_INTERVALS = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1hour",
    "4h": "4hour",
}
EOD_INTERVALS = {"1d": "daily", "1mo": "monthly"}
BATCH = 50


def _ticker(symbol: str) -> str:
    return symbol.replace(".", "-").upper()


class Tiingo:
    name = "tiingo"
    label = "Tiingo"
    execution_quotes = False
    matching_bars = False  # tngoLast can be a midpoint. It is not a trade in the EOD series.
    chart_prices_only = True
    chart_overnight = True

    def __init__(self, http: Http, api_key: str, plan: str = "") -> None:
        self._http = http
        self._auth = {"Authorization": f"Token {token(api_key)}"}
        plan = plan.strip().lower() or "starter"
        if plan not in ("starter", "power"):
            raise ValueError(wording.say("Tiingo 套餐请填写 Starter 或 Power"))
        self._budget = (
            RequestBudget(self.name, (3600, 50), (86400, 1000))
            if plan == "starter"
            else RequestBudget(self.name, (3600, 10000), (86400, 100000))
        )
        # News is advertised on Power. An account with an appropriate news entitlement uses
        # the Power setting, which also selects its larger hourly and daily budgets.
        if plan == "power":
            self.news = self._news

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": wording.say("Tiingo 24×5 参考价"), "options": wording.say("不提供")}

    async def _get(self, path: str, **params: Any) -> list[dict[str, Any]]:
        payload = await read_json(
            self._http, self.name, f"{BASE}{path}", self._budget, params=params, headers=self._auth
        )
        return records(payload, self.name)

    async def check(self) -> None:
        check_quote(await self.quotes(["SPY"]), self.name)

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        names = {_ticker(symbol): symbol for symbol in symbols}
        tickers = list(names)
        result = {}
        for offset in range(0, len(tickers), BATCH):
            tickers_csv = ",".join(quote(ticker, safe="") for ticker in tickers[offset : offset + BATCH])
            rows = await self._get(f"{INTRADAY}/{tickers_csv}")
            for row in rows:
                name = names.get(str(row.get("ticker", "")).upper())
                price = positive(row.get("tngoLast"))
                if name is None or price is None:
                    continue
                prior, at = positive(row.get("prevClose")), moment(row.get("timestamp"))
                result[name] = {
                    "price": price,
                    "prev_close": prior,
                    "change_pct": pct_change(price, prior),
                    "day_volume": finite(row.get("volume")),
                    "as_of": iso(at) if at else None,
                }
        return result

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        if interval not in EOD_INTERVALS and interval not in INTRADAY_INTERVALS:
            raise SourceError(self.name, wording.say(_BAD_INTERVAL))

        async def read(symbol: str) -> list[list[Any]]:
            ticker = quote(_ticker(symbol), safe="")
            day = first_day(start)
            if interval in EOD_INTERVALS:
                rows = await self._get(
                    f"/tiingo/daily/{ticker}/prices",
                    startDate=day.isoformat(),
                    resampleFreq=EOD_INTERVALS[interval],
                )
                columns = ("adjOpen", "adjHigh", "adjLow", "adjClose", "adjVolume")
            else:
                rows = await self._get(
                    f"{INTRADAY}/{ticker}/prices",
                    startDate=day.isoformat(),
                    resampleFreq=INTRADAY_INTERVALS[interval],
                    afterHours="true",
                    columns="open,high,low,close,volume",
                )
                columns = ("open", "high", "low", "close", "volume")
            result = {}
            for row in rows:
                at = moment(row.get("date"))
                bar = ohlcv([row.get(column) for column in columns])
                if at is None or bar is None:
                    continue
                if interval in EOD_INTERVALS:
                    when: str | int = at.date().isoformat()
                    if when < day.isoformat():
                        continue
                else:
                    if at < first_moment(start):
                        continue
                    when = int(at.timestamp())
                result[when] = [when, *bar]
            return [result[key] for key in sorted(result)]

        return await symbol_reads(symbols, read, [])

    async def _news(self, symbols: list[str], since: datetime, max_pages: int) -> list[dict[str, Any]]:
        if not symbols or max_pages < 1:
            return []
        names = {_ticker(symbol): symbol for symbol in symbols}
        first = since.astimezone(UTC).date().isoformat()
        size = 100
        found = {}
        for page in range(min(max_pages, 10)):
            rows = await self._get(
                "/tiingo/news",
                tickers=",".join(names),
                startDate=first,
                sortBy="publishedDate",
                limit=size,
                offset=page * size,
            )
            for row in rows:
                at, url = moment(row.get("publishedDate")), news_url(row.get("url"))
                tickers = row.get("tickers")
                matched = (
                    sorted({names[str(name).upper()] for name in tickers if str(name).upper() in names})
                    if isinstance(tickers, list)
                    else []
                )
                if (
                    at is None
                    or at < since
                    or not url
                    or not row.get("title")
                    or not row.get("id")
                    or not matched
                ):
                    continue
                uid = f"tiingo:{row['id']}"
                found[uid] = {
                    "uid": uid,
                    "source": self.name,
                    "publisher": str(row.get("source") or self.label),
                    "title": html_to_text(str(row["title"]), 500),
                    "summary": html_to_text(str(row.get("description") or ""), 1500),
                    "content": "",
                    "url": url,
                    "published_at": iso(at),
                    "symbols": matched,
                }
            if len(rows) < size:
                break
        return sorted(found.values(), key=lambda item: item["published_at"], reverse=True)
