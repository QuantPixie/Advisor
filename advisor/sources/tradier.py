"""Tradier, over its REST API: prices and option chains as a market source, the account as a broker.

One access token reads and trades one Tradier account (https://docs.tradier.com). A token made for
the live account works at https://api.tradier.com, one made for the paper account at
https://sandbox.tradier.com, and the token does not say which: the live address is asked first, and
the sandbox's is asked when the live one does not know the token. The sandbox is the paper account,
its prices fifteen minutes late and without greeks (``delayed``). One class serves both roles, as
``alpaca.py`` does (``connections.py``).

What Tradier does differently, and what is therefore settled here and nowhere else:

- A list with one item comes back as that item, and an empty one as the string "null".
- Being throttled is HTTP 400 with "Quota Violation" in plain text, not 429.
- An order taken is HTTP 200 with its id, and may still be turned down by the brokerage after that:
  the order is read once by that id, and a refusal found there is reported as one.
- An order has no client id of its own: ours travels in its ``tag``, and only the day's orders can
  be listed and searched for it, so an order not found by its tag is never taken to be unsent.
- A changed order keeps its id and its tag, so a change whose answer was lost could not be told
  from the order it changed: prices are changed in Tradier, not from here.
- Orders for the hours before the open and after the close live only for the session they are sent
  in (7:00-9:24 and 16:00-19:55 in New York, limit orders only); nothing is sent for the night.

Written from the published documentation (read 2026-12-10) and tested against stand-ins of it;
not yet tried against a live or paper account. Two things that documentation leaves open are
marked where they matter: whether a minute bar's time is the minute it opens, and whether daily
history is adjusted for splits.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from typing import Any
from urllib.parse import quote

import httpx

from .. import wording
from ..util import MARKET_TZ, finite, iso, market_day, pct_change
from . import Http, SourceError, analysis_answer, analysis_contract, ensure_ok
from .balances import equity_days, history_start
from .wire import socket

LIVE_URL = "https://api.tradier.com"
SANDBOX_URL = "https://sandbox.tradier.com"
PACE = {LIVE_URL: 100, SANDBOX_URL: 50}  # requests a minute, under Tradier's 120 and the sandbox's 60
QUOTE_SYMBOLS = 200  # symbols asked for in one quote request
ORDER_PAGE, ORDER_PAGES = 100, 10
CHAIN_DAYS = 60  # expiries further out add little to a short-horizon read
CHAIN_STRIKE_WINDOW = 0.25
CHAIN_EXPIRIES = 20  # chain requests one window may cost
WHOLE_CHAIN_CALLS = 60  # chain requests one whole-chain read may cost
# What timesales takes, and how far back it reaches with the extended hours included (Tradier's
# table: one-minute bars ten days, five- and fifteen-minute bars eighteen). Longer bars are built
# here from fifteen-minute ones.
TIMESALES = {"1m": ("1min", 10), "5m": ("5min", 18), "15m": ("15min", 18)}
BUILT = {"30m": 30, "1h": 60, "4h": 240}
HISTORY = {"1d": "daily", "1mo": "monthly"}
OCC_SYMBOL = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
TAG = re.compile(r"^[A-Za-z0-9-]{1,255}$")
ORDER_TYPES = ("market", "limit", "stop", "stop_limit")
SIDES = {"buy": "buy", "buy_to_cover": "buy", "sell": "sell", "sell_short": "sell"}
# Tradier's word for how an order stands, as one of ``sources.ORDER_STATUSES``. A word not listed
# here is read as an order still working: it then counts against what can be sold, never for it.
STATUSES = {
    "open": "new",
    "pending": "new",
    "calculated": "new",
    "accepted_for_bidding": "new",
    "held": "new",
    "partially_filled": "partially_filled",
    "filled": "filled",
    "expired": "expired",
    "canceled": "canceled",
    "rejected": "rejected",
    "error": "rejected",
}
WORKING = frozenset({"new", "partially_filled"})
# The sessions an order for the extended hours may be sent in, by Tradier's own table, New York time.
PRE = (day_time(7, 0), day_time(9, 24))
POST = (day_time(16, 0), day_time(19, 55))

THROTTLED = "请求太频繁，被 Tradier 限流了，稍后会自动再试"
UNSIGNED = "Tradier 不认这个访问令牌：请到 Tradier 的 API 设置页复制实盘或模拟盘的 Access Token"


def _listed(value: Any) -> list[dict[str, Any]]:
    """Tradier's list: one item comes as itself, none as "null"."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    return []


def _moment(timestamp: Any) -> str | None:
    # Quotes use Unix milliseconds. Some documented options payloads use seconds.
    try:
        stamp = finite(timestamp)
        if not stamp or stamp <= 0:
            return None
        return iso(datetime.fromtimestamp(stamp / 1000 if stamp >= 10_000_000_000 else stamp, UTC))
    except (OverflowError, ValueError, OSError):
        return None


def _window(now: datetime | None = None) -> str | None:
    """``pre`` or ``post`` while Tradier takes orders for that session by the calendar, else None.
    Holidays are not modelled: the broker's clock is asked as well before anything is sent."""
    local = (now or datetime.now(UTC)).astimezone(MARKET_TZ)
    if local.weekday() >= 5:
        return None
    for name, (start, end) in (("pre", PRE), ("post", POST)):
        if start <= local.time() < end:
            return name
    return None


def _order(row: dict[str, Any]) -> dict[str, Any]:
    """A Tradier order in the words every broker's orders are shown in."""
    duration = str(row.get("duration") or "")
    status = STATUSES.get(str(row.get("status") or ""), "new")
    order = {
        "id": str(row.get("id") or ""),
        "client_order_id": row.get("tag") or None,  # where ``submit_order`` put ours
        "symbol": str(row.get("symbol") or ""),
        "side": SIDES.get(str(row.get("side") or ""), str(row.get("side") or "")),
        "type": str(row.get("type") or ""),
        "status": status,
        "shares": finite(row.get("quantity")),
        "filled": finite(row.get("exec_quantity")) or 0.0,
        "limit_price": finite(row.get("price")) or None,  # zero is Tradier's way of leaving a price out
        "stop_price": finite(row.get("stop_price")) or None,
        "time_in_force": "gtc" if duration == "gtc" else "day",
        "extended_hours": duration in ("pre", "post"),
        "order_class": "simple",
        "submitted_at": row.get("create_date"),
        "legs": [],
    }
    if status == "rejected" and row.get("reason_description"):
        order["detail"] = str(row["reason_description"])
    return order


def _equity_orders(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The orders in shares among ``rows``, each as one Order. A pair of exits that cancel each other
    (``oco``) is shown as every broker's is: the limit sale, with the stop as its one leg. An entry
    with exits waiting on it shows as its entry. Orders in options are not orders in shares."""
    found = []
    for row in rows:
        kind = row.get("class")
        if kind == "equity":
            found.append(_order(row))
            continue
        legs = _listed(row.get("leg"))
        if kind == "oco" and len(legs) == 2 and all(leg.get("class") == "equity" for leg in legs):
            target = next((leg for leg in legs if leg.get("type") == "limit"), None)
            stop = next((leg for leg in legs if leg is not target), None)
            if target is None or stop is None:
                continue
            shown = _order(target | {"id": row.get("id"), "tag": row.get("tag") or target.get("tag")})
            found.append(shown | {"order_class": "oco", "legs": [_order(stop) | {"order_class": "oco"}]})
        elif kind in ("oto", "otoco") and legs and legs[0].get("class") == "equity":
            entry = _order(legs[0] | {"id": row.get("id"), "tag": row.get("tag") or legs[0].get("tag")})
            found.append(entry | {"order_class": "oto" if kind == "oto" else "bracket"})
    return found


def _built(rows: list[list[Any]], minutes: int) -> list[list[Any]]:
    """Longer bars from shorter ones, each starting at a multiple of ``minutes`` after midnight, New York."""
    built: dict[int, list[Any]] = {}
    for moment, opened, high, low, close, volume in rows:
        local = datetime.fromtimestamp(moment, UTC).astimezone(MARKET_TZ)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        offset = int((local - midnight).total_seconds()) // (minutes * 60) * minutes * 60
        start = int(midnight.timestamp()) + offset
        bar = built.get(start)
        if bar is None:
            built[start] = [start, opened, high, low, close, volume]
            continue
        highs = [value for value in (bar[2], high) if value is not None]
        lows = [value for value in (bar[3], low) if value is not None]
        bar[2], bar[3] = (max(highs) if highs else None), (min(lows) if lows else None)
        bar[4] = close
        bar[5] = (bar[5] or 0.0) + (volume or 0.0)
    return [built[start] for start in sorted(built)]


class Tradier:
    name = "tradier"
    label = "Tradier"
    chain_windows = True  # option_chain takes expiries= and strikes=

    def __init__(self, http: Http, token: str, account: str = "") -> None:
        """Raises ``ValueError``, in words for the reader, when the token cannot be one."""
        token = token.strip()
        if not token or any(character.isspace() for character in token):
            raise ValueError(wording.say("访问令牌里不能有空格或换行"))
        self._http = http
        self._token = token
        self._wanted = account.strip()  # which account, when the token sees several: the end of its number
        self._base: str | None = None  # the live address or the sandbox's, once the token has been tried
        self.order_stream_state = "off"
        self._accounts: list[dict[str, Any]] = []
        self._chosen: dict[str, Any] | None = None
        self._started: deque[float] = deque()
        self._held_options: list[dict[str, Any]] = []

    # --- requests ---------------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    async def _pace(self) -> None:
        """Let no more requests start in a minute than Tradier allows the address in use."""
        limit = PACE.get(self._base or LIVE_URL, 50)
        while True:
            now = time.monotonic()
            while self._started and now - self._started[0] >= 60:
                self._started.popleft()
            if len(self._started) < limit:
                self._started.append(now)
                return
            await asyncio.sleep(60 - (now - self._started[0]))

    def _ensure_ok(self, response: httpx.Response) -> None:
        if response.status_code == 400 and "quota violation" in response.text.lower():
            raise SourceError(self.name, wording.say(THROTTLED), 429)
        if response.status_code == 401:
            raise SourceError(self.name, wording.say(UNSIGNED), 401)
        if response.status_code >= 400:
            try:
                said = response.json().get("errors", {}).get("error")
            except (ValueError, AttributeError):
                said = None
            if said:
                detail = "; ".join(map(str, said if isinstance(said, list) else [said]))[:300]
                raise SourceError(self.name, f"HTTP {response.status_code} {detail}", response.status_code)
        ensure_ok(response, self.name)

    async def _environment(self) -> str:
        """The address this token works at, found once: the live one, else the sandbox's."""
        if self._base is None:
            for base in (LIVE_URL, SANDBOX_URL):
                response = await self._http.request(
                    "GET",
                    f"{base}/v1/user/profile",
                    source=self.name,
                    headers=self._headers(),
                    follow_redirects=False,
                )
                if response.status_code == 401:
                    continue
                self._ensure_ok(response)
                try:
                    profile = (response.json() or {}).get("profile") or {}
                except (ValueError, AttributeError) as error:
                    raise SourceError(self.name, wording.say("券商的答复无法识别")) from error
                self._accounts = _listed(profile.get("account"))
                self._base = base
                break
            else:
                raise SourceError(self.name, wording.say(UNSIGNED), 401)
        return self._base

    async def _get(self, path: str, query: dict[str, Any] | None = None) -> Any:
        base = await self._environment()
        await self._pace()
        response = await self._http.request(
            "GET",
            f"{base}{path}",
            source=self.name,
            params=query or {},
            headers=self._headers(),
            follow_redirects=False,
        )
        self._ensure_ok(response)
        try:
            return response.json()
        except ValueError as error:
            raise SourceError(self.name, wording.say("券商的答复无法识别")) from error

    # --- the market source ------------------------------------------------------------------

    @property
    def delayed(self) -> bool:
        """The sandbox's prices are fifteen minutes old."""
        return self._base == SANDBOX_URL

    @property
    def series_tag(self) -> str:
        # An untested token must not inherit a former token's real-time history.
        return ":pending" if self._base is None else ":sandbox" if self.delayed else ":live"

    @property
    def quotes_verified(self) -> bool:
        return self._base is not None

    @property
    def execution_quotes(self) -> bool:
        return self._base == LIVE_URL

    @property
    def execution_options(self) -> bool:
        return self._base == LIVE_URL

    async def chart_session(self) -> str:
        """Exchange a live token for a market-only session. Never connect to a returned URL.
        https://docs.tradier.com/brokerage-api/streaming/create-market-session
        """
        if await self._environment() != LIVE_URL:
            raise SourceError(self.name, wording.say("Tradier 模拟盘没有行情推送"), 403)
        return await self._stream_session(LIVE_URL, "markets")

    async def _stream_session(self, base: str, scope: str) -> str:
        await self._pace()
        response = await self._http.request(
            "POST",
            f"{base}/v1/{scope}/events/session",
            source=self.name,
            attempts=1,
            follow_redirects=False,
            headers=self._headers(),
        )
        if response.status_code != 200:
            raise SourceError(self.name, f"HTTP {response.status_code}", response.status_code)
        try:
            session = response.json()["stream"]["sessionid"]
            if not isinstance(session, str) or not session:
                raise ValueError
            return session
        except (TypeError, ValueError, KeyError):
            raise SourceError(self.name, "invalid stream session") from None

    @property
    def feeds(self) -> dict[str, str]:
        stocks = wording.say("{feed} (延迟15分钟)", feed="Tradier") if self.delayed else "Tradier"
        return {"stocks": stocks, "options": stocks}

    async def check(self) -> None:
        """Raise SourceError when the token does not work."""
        if not await self.quotes(["SPY"]):
            raise SourceError(self.name, wording.say("Tradier 没有返回 SPY 的报价"))

    async def _quotes(self, symbols: list[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for at in range(0, len(symbols), QUOTE_SYMBOLS):
            asked = ",".join(symbols[at : at + QUOTE_SYMBOLS])
            answer = await self._get("/v1/markets/quotes", {"symbols": asked, "greeks": "false"})
            quoted = (answer or {}).get("quotes")
            rows += _listed(quoted.get("quote")) if isinstance(quoted, dict) else []
        return rows

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        quotes = {}
        for row in await self._quotes(symbols):
            price, prev_close = finite(row.get("last")), finite(row.get("prevclose"))
            if not price or row.get("symbol") not in symbols:
                continue
            quotes[row["symbol"]] = {
                "price": price,
                "prev_close": prev_close or None,
                "change_pct": pct_change(price, prev_close),
                "day_volume": finite(row.get("volume")) or 0.0,
                "as_of": _moment(row.get("trade_date")),
                # Both sides must still be fresh when a stop is checked.
                "quote_at": _moment(min(finite(row.get("bid_date")) or 0, finite(row.get("ask_date")) or 0)),
                "bid": finite(row.get("bid")) or None,  # zero means no quote on that side
                "ask": finite(row.get("ask")) or None,
            }
        return quotes

    async def option_quotes(self, contracts: list[str]) -> dict[str, dict[str, Any]]:
        """Price exact OCC contracts on the brokerage production feed only.
        https://docs.tradier.com/brokerage-api/markets/get-quotes
        """
        if await self._environment() != LIVE_URL:
            raise SourceError(
                self.name, wording.say("现在的行情源无法提供可用来核对期权委托的即时报价。"), 403
            )
        requested = list(dict.fromkeys(code for code in contracts if OCC_SYMBOL.fullmatch(code)))
        found = {}
        for row in await self._quotes(requested):
            symbol = row.get("symbol")
            if (
                symbol not in requested
                or row.get("type") != "option"
                or finite(row.get("contract_size")) != 100
            ):
                continue
            bid, ask = finite(row.get("bid")), finite(row.get("ask"))
            bought, sold = _moment(row.get("bid_date")), _moment(row.get("ask_date"))
            if not bought or not sold or bid is None or not ask or not 0 <= bid <= ask:
                continue
            found[symbol] = {"bid": bid, "ask": ask, "as_of": min(bought, sold)}
        return found

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        """[time, open, high, low, close, volume]; time is a day for 1d and longer, else epoch seconds.

        History is asked for one stock at a time. A stock Tradier has no bars for is left empty, so
        that it cannot cost the others theirs; when none of them has any, the reason is raised.
        """
        bars: dict[str, list[list[Any]]] = {symbol: [] for symbol in symbols}
        failure: SourceError | None = None
        for symbol in symbols:
            try:
                bars[symbol] = await self._bars(symbol, start, interval)
            except SourceError as error:
                if error.status == 401:
                    raise
                failure = error
        if failure and not any(bars.values()):
            raise failure
        return bars

    async def _bars(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        if interval in HISTORY:
            first = start.astimezone(MARKET_TZ).date() if isinstance(start, datetime) else start
            answer = await self._get(
                "/v1/markets/history",
                {
                    "symbol": symbol,
                    "interval": HISTORY[interval],
                    "start": first.isoformat(),
                    "end": market_day().isoformat(),
                },
            )
            history = (answer or {}).get("history")
            rows = _listed(history.get("day")) if isinstance(history, dict) else []
            return [
                [row["date"], *(finite(row.get(key)) for key in ("open", "high", "low", "close", "volume"))]
                for row in sorted(rows, key=lambda row: str(row.get("date")))
                if row.get("date") and finite(row.get("close")) is not None
            ]
        wanted = BUILT.get(interval)
        asked, reach = TIMESALES["15m" if wanted else interval]
        now = datetime.now(UTC).astimezone(MARKET_TZ)
        begin = (
            start.astimezone(MARKET_TZ)
            if isinstance(start, datetime)
            else datetime.combine(start, day_time(0), MARKET_TZ)
        )
        begin = max(begin, now - timedelta(days=reach))  # what Tradier keeps; asking for more fails
        answer = await self._get(
            "/v1/markets/timesales",
            {
                "symbol": symbol,
                "interval": asked,
                "start": begin.strftime("%Y-%m-%d %H:%M"),
                "end": now.strftime("%Y-%m-%d %H:%M"),
                "session_filter": "all",
            },
        )
        series = (answer or {}).get("series")
        found: dict[int, list[Any]] = {}
        for row in _listed(series.get("data")) if isinstance(series, dict) else []:
            moment = finite(row.get("timestamp"))  # taken to be the minute the bar opens: not documented
            close = finite(row.get("close"))
            if moment is None or close is None:
                continue
            found[int(moment)] = [
                int(moment),
                *(finite(row.get(key)) for key in ("open", "high", "low")),
                close,
                finite(row.get("volume")) or 0.0,
            ]
        rows = [found[moment] for moment in sorted(found)]
        return _built(rows, wanted) if wanted else rows

    def _option_row(self, symbol: str, row: dict[str, Any]) -> dict[str, Any] | None:
        strike = finite(row.get("strike"))
        kind = row.get("option_type")
        named = row.get("symbol") and row.get("expiration_date")
        if not named or strike is None or kind not in ("call", "put"):
            return None
        greeks = row.get("greeks") if isinstance(row.get("greeks"), dict) else {}
        size = finite(row.get("contract_size"))
        quoted_at = max(finite(row.get("bid_date")) or 0, finite(row.get("ask_date")) or 0)
        return {
            "symbol": str(row["symbol"]),
            "kind": kind,
            "strike": strike,
            "expiry": str(row["expiration_date"]),
            "bid": finite(row.get("bid")),
            "ask": finite(row.get("ask")),
            "last": finite(row.get("last")),
            "iv": finite(greeks.get("mid_iv")) or None,  # ORATS's, refreshed about hourly
            "delta": finite(greeks.get("delta")),
            "gamma": finite(greeks.get("gamma")),
            "volume": finite(row.get("volume")) or 0.0,
            "open_interest": finite(row.get("open_interest")),
            "plan_quote": {
                "underlying": symbol if row.get("root_symbol") == symbol else None,
                "quote_at": _moment(quoted_at),
                "quote_feed": "tradier",
                "multiplier": size,
                "deliverable_shares": None,  # Tradier's chain does not say what a contract delivers
                "standard": row.get("root_symbol") == symbol and size == 100,
                "style": None,
            },
            "_greeks": greeks,
        }

    async def _expiries(self, symbol: str) -> list[str]:
        answer = await self._get(
            "/v1/markets/options/expirations", {"symbol": symbol, "includeAllRoots": "false"}
        )
        expirations = (answer or {}).get("expirations")
        dates = expirations.get("date") if isinstance(expirations, dict) else None
        listed = dates if isinstance(dates, list) else [dates] if isinstance(dates, str) else []
        return sorted(day for day in listed if isinstance(day, str))

    async def _chain(self, symbol: str, expiry: str) -> list[dict[str, Any]]:
        answer = await self._get(
            "/v1/markets/options/chains", {"symbol": symbol, "expiration": expiry, "greeks": "true"}
        )
        options = (answer or {}).get("options")
        return _listed(options.get("option")) if isinstance(options, dict) else []

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        first, last = expiries or (today + timedelta(days=1), today + timedelta(days=CHAIN_DAYS))
        low, high = strikes or (spot * (1 - CHAIN_STRIKE_WINDOW), spot * (1 + CHAIN_STRIKE_WINDOW))
        wanted = [day for day in await self._expiries(symbol) if first.isoformat() <= day <= last.isoformat()]
        contracts = []
        for expiry in wanted[:CHAIN_EXPIRIES]:
            for row in await self._chain(symbol, expiry):
                contract = self._option_row(symbol, row)
                # Only the stock's own contracts: one adjusted for a split or a merger has another root.
                if contract and row.get("root_symbol") == symbol and low <= contract["strike"] <= high:
                    contract.pop("_greeks")
                    contracts.append(contract)
        return contracts

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        """Every contract Tradier lists for ``symbol`` under its own root that has not expired."""
        listed = await self._expiries(symbol)
        contracts, issues = [], []
        unread = False
        for count, expiry in enumerate(listed):
            if count >= WHOLE_CHAIN_CALLS:
                issues.append("snapshot_budget")
                break
            try:
                rows = await self._chain(symbol, expiry)
            except SourceError as error:
                if error.status == 401:
                    raise
                issues.append("snapshot_failed")
                break
            for row in rows:
                if row.get("root_symbol") not in (None, symbol):
                    continue
                contract = self._option_row(symbol, row)
                if contract is None:
                    unread = True
                    continue
                greeks = contract.pop("_greeks")
                contracts.append(
                    analysis_contract(
                        contract,
                        theta=finite(greeks.get("theta")),
                        vega=finite(greeks.get("vega")),
                        rho=finite(greeks.get("rho")),
                        quote_at=contract["plan_quote"]["quote_at"],
                        trade_at=_moment(row.get("trade_date")),
                        feed="tradier",
                    )
                )
        if unread:
            issues.append("unreadable_contracts")
        return analysis_answer(contracts, complete=not issues, issues=issues)

    async def clock(self) -> dict[str, Any]:
        """Whether the regular session is open right now, as Tradier's clock has it."""
        answer = await self._get("/v1/markets/clock")
        told = answer.get("clock") if isinstance(answer, dict) else None
        state = told.get("state") if isinstance(told, dict) else None
        if state not in ("open", "premarket", "postmarket", "closed"):
            raise SourceError(self.name, wording.say("读不到 Tradier 的交易时钟"))
        return {"open": state == "open", "next_open": None, "state": state}

    # --- the broker -------------------------------------------------------------------------

    async def _account(self) -> dict[str, Any]:
        """The account every broker call is about, chosen once: the only active one the token sees,
        or the one whose number ends as the reader said."""
        if self._chosen is None:
            await self._environment()
            active = [row for row in self._accounts if row.get("status", "active") == "active"]
            mine = [row for row in active if str(row.get("account_number") or "").endswith(self._wanted)]
            if len(mine) != 1:
                seen = wording.joined(str(row.get("account_number") or "")[-4:] for row in active)
                if not active:
                    problem = wording.say("这个访问令牌名下没有可用的 Tradier 账户")
                elif not mine:
                    problem = wording.say(
                        "没有账户号以 {wanted} 结尾的 Tradier 账户，能看到的有：{seen}",
                        wanted=self._wanted,
                        seen=seen,
                    )
                else:
                    problem = wording.say(
                        "这个访问令牌名下有 {count} 个 Tradier 账户（尾号 {seen}）："
                        "请在设置的“账户”一栏填上要用的那个账户号的后几位",
                        count=len(mine),
                        seen=seen,
                    )
                raise SourceError(self.name, problem)
            (only,) = mine
            self._chosen = {"id": str(only["account_number"]), "type": only.get("type")}
        return self._chosen

    def _path(self, chosen: dict[str, Any], tail: str) -> str:
        return f"/v1/accounts/{quote(chosen['id'], safe='')}/{tail}"

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """Account WebSocket (beta). A hint to re-read the account, never a receipt.
        https://docs.tradier.com/brokerage-api/streaming/websocket-account-data-streaming
        """
        self.order_stream_state = "connecting"
        try:
            account = (await self._account())["id"]
            base = await self._environment()
            session = await self._stream_session(base, "accounts")
            exclude = [
                str(row["account_number"])
                for row in self._accounts
                if row.get("account_number") and str(row["account_number"]) != account
            ]
            host = "ws.tradier.com" if base == LIVE_URL else "sandbox-ws.tradier.com"
            async with socket(f"wss://{host}/v1/accounts/events") as ws:
                await ws.send(
                    json.dumps({"events": ["order"], "sessionid": session, "excludeAccounts": exclude})
                )
                self.order_stream_state = "connected"
                async for frame in ws:
                    message = json.loads(frame)
                    if not isinstance(message, dict):
                        continue
                    if message.get("error"):
                        self.order_stream_state = "refused"
                        return
                    # The server has an exclude list, no include list. Check every
                    # frame against the exact account even if the token gained access.
                    if (
                        message.get("event") == "order"
                        and message.get("account") == account
                        and message.get("id")
                    ):
                        self.order_stream_state = "live"
                        # Some frames do not identify a stock, nor any local order id.
                        yield {"event": "update", "order": {}}
        except SourceError as error:
            self.order_stream_state = "refused" if error.status in (401, 403) else "down"
        finally:
            if self.order_stream_state != "refused":
                self.order_stream_state = "down"

    async def history(self, period: str) -> list[dict[str, Any]]:
        """https://docs.tradier.com/brokerage-api/account-details/get-account-balance-overtime"""
        end = market_day()
        start = history_start(period, end)
        window = {"1W": "WEEK", "1M": "MONTH"}.get(period, "YEAR")
        path = self._path(await self._account(), "historical-balances")
        reply = await self._get(path, {"period": window})
        try:
            rows = reply["historical_balances"]["balances"]["balance"]
        except (KeyError, TypeError):
            raise SourceError(self.name, wording.say("券商的答复无法识别")) from None
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SourceError(self.name, wording.say("券商的答复无法识别"))
        return equity_days(self.name, ((row.get("date"), row.get("value")) for row in rows), start, end)

    async def account(self) -> dict[str, Any]:
        """Balances of the account the token trades in. Raises SourceError when it cannot read one."""
        chosen = await self._account()
        balances = ((await self._get(self._path(chosen, "balances"))) or {}).get("balances")
        if not isinstance(balances, dict):
            raise SourceError(self.name, wording.say("券商的答复无法识别"))
        kind = str(balances.get("account_type") or chosen.get("type") or "")
        detail = balances.get(kind) if isinstance(balances.get(kind), dict) else {}
        if kind == "cash":
            buying = options = finite(detail.get("cash_available"))
        else:
            buying = finite(detail.get("stock_buying_power"))
            options = finite(detail.get("option_buying_power"))
        account = {
            "id": chosen["id"],  # an order confirmed for one account must never reach another
            "number": chosen["id"],
            "paper": self._base == SANDBOX_URL,
            "equity": finite(balances.get("total_equity")),
            "last_equity": None,  # Tradier does not say what the account was worth at the last close
            "cash": finite(balances.get("total_cash")),
            "buying_power": buying,
            "currency": "USD",
            "options_buying_power": options,
            "maintenance_margin": finite(balances.get("current_requirement")),
        }
        if kind == "cash":
            account["margin_multiplier"] = 1
        return account

    async def positions(self) -> list[dict[str, Any]]:
        """Open stock positions; shares are negative for a short. Options held are kept for
        ``held_options``. Prices come from Tradier's quotes; a price that cannot be read is None."""
        chosen = await self._account()
        answer = await self._get(self._path(chosen, "positions"))
        held = (answer or {}).get("positions")
        if held not in (None, "null") and not isinstance(held, dict):
            raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
        rows = _listed(held.get("position")) if isinstance(held, dict) else []
        for row in rows:
            if not row.get("symbol") or finite(row.get("quantity")) is None:
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
        try:
            quoted = {row["symbol"]: row for row in await self._quotes([row["symbol"] for row in rows])}
        except SourceError:
            quoted = {}
        stocks, options = [], []
        for row in rows:
            symbol, shares = str(row["symbol"]), finite(row["quantity"]) or 0.0
            cost, now = finite(row.get("cost_basis")), quoted.get(symbol) or {}
            price = finite(now.get("last"))
            if listed := OCC_SYMBOL.match(symbol):
                underlying, year, month, day, kind, strike = listed.groups()
                value = price * shares * 100 if price is not None else None
                options.append(
                    {
                        "underlying": underlying,
                        "contract": symbol,
                        "kind": "call" if kind == "C" else "put",
                        "strike": int(strike) / 1000,
                        "expiry": f"20{year}-{month}-{day}",
                        "contracts": shares,  # negative for one sold short, as Tradier documents
                        "available": None,  # Tradier does not say how many no order has laid claim to
                        "cost": abs(cost) / abs(shares) / 100 if cost is not None and shares else None,
                        "price": price,
                        "market_value": value,
                        "unrealised_pl": value - cost if value is not None and cost is not None else None,
                    }
                )
                continue
            if not shares:
                continue
            each = abs(cost) / abs(shares) if cost is not None else None  # Tradier's cost is the total
            stocks.append(
                {
                    "symbol": symbol,
                    "shares": shares,
                    "available": None,
                    "cost_basis": each,
                    "price": price,
                    "market_value": price * shares if price is not None else None,
                    "unrealised_pl": (price - each) * shares if price is not None and each else None,
                    "unrealised_pct": pct_change(price, each) if shares > 0 else pct_change(each, price),
                    "day_change_pct": finite(now.get("change_percentage")),
                }
            )
        self._held_options = options
        return stocks

    def held_options(self) -> list[dict[str, Any]]:
        """The option positions seen when positions were last read: what is held, never what is working."""
        return list(self._held_options)

    async def _orders(self) -> list[dict[str, Any]]:
        """The day's orders as Tradier lists them, every page of them up to ``ORDER_PAGES``."""
        chosen = await self._account()
        found: list[dict[str, Any]] = []
        for page in range(1, ORDER_PAGES + 1):
            answer = await self._get(
                self._path(chosen, "orders"), {"includeTags": "true", "page": page, "limit": ORDER_PAGE}
            )
            orders = (answer or {}).get("orders")
            rows = _listed(orders.get("order")) if isinstance(orders, dict) else []
            found += rows
            if len(rows) < ORDER_PAGE:
                break
        return found

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Orders in shares still working for one symbol, or for every symbol when none is named."""
        working = [
            order
            for order in _equity_orders(await self._orders())
            if order["status"] in WORKING and (not symbol or order["symbol"] == symbol)
        ]
        return sorted(working, key=lambda order: order["submitted_at"] or "", reverse=True)

    def unsupported(self, request: dict[str, Any]) -> str | None:
        """Why Tradier would not take ``request``, said before the reader confirms it; None: it would."""
        if request.get("order_class") == "oco":
            return wording.say(
                "看板暂未接入 Tradier 的止盈止损合成单：请只挂其中一头，另一头由看板盯着、到价提醒你。"
            )
        attached = "take_profit" in request or "stop_loss" in request
        if request.get("order_class", "simple") != "simple" or attached:
            return wording.say("看板暂未接入 Tradier 的随单止盈止损：请去掉它们，买入成交后再单独挂止损单。")
        if request.get("type") not in ORDER_TYPES:
            return wording.say("Tradier 账户只支持市价、限价、止损和止损限价单。")
        if request.get("extended_hours"):
            if request.get("time_in_force") != "day":
                return wording.say(
                    "Tradier 的盘前盘后单只在下单的那个时段内有效："
                    "不能撤销前有效，也不能提前确认留到盘前盘后发出。"
                )
            if request.get("type") != "limit":
                return wording.say("Tradier 的盘前盘后只接受限价单。")
            if _window() is None:
                return wording.say(
                    "Tradier 只在盘前 7:00–9:24、盘后 16:00–19:55（纽约时间）接受当个时段的订单；"
                    "现在不在这两个时段内。常规时段请改用当日单。"
                )
        if request.get("time_in_force") == "gtc" and request.get("type") == "market":
            return wording.say("Tradier 的市价单只能当日有效。")
        if not TAG.match(str(request.get("client_order_id") or "")):
            return wording.say("这笔订单的编号不能作为 Tradier 的订单标签。")
        return None

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one order. ``request`` carries a ``client_order_id``, kept in the order's tag.

        A ``SourceError`` that is ``refused`` or ``undelivered`` means nothing was placed. Any other
        means nobody knows: the order is looked for once by its tag among the day's orders and, when
        it cannot be seen, reported as unanswered and never as safe to resend.
        """
        if problem := self.unsupported(request):
            raise SourceError(self.name, problem, 422)
        try:  # what must be known first is read first, so that no failure of it is taken for the order's
            chosen = await self._account()
            duration = "gtc" if request["time_in_force"] == "gtc" else "day"
            if request.get("extended_hours"):
                state = (await self.clock()).get("state")
                duration = {"premarket": "pre", "postmarket": "post"}.get(str(state), "")
        except SourceError as error:
            if error.refused:
                raise
            reason = str(error).removeprefix(f"{self.name}: ")
            raise SourceError(
                self.name,
                wording.say("下单前没能读到账户，订单没有发出：{reason}", reason=reason),
                undelivered=True,
            ) from error
        if not duration:
            raise SourceError(
                self.name, wording.say("Tradier 的时钟说现在不是盘前或盘后时段，订单没有发出。"), 422
            )
        form = {
            "class": "equity",
            "symbol": request["symbol"],
            "side": request["side"],
            "quantity": str(request["qty"]),
            "type": request["type"],
            "duration": duration,
            "tag": request["client_order_id"],
        }
        if "limit_price" in request:
            form["price"] = str(request["limit_price"])
        if "stop_price" in request:
            form["stop"] = str(request["stop_price"])
        try:
            await self._pace()
            response = await self._http.request(
                "POST",
                f"{self._base}{self._path(chosen, 'orders')}",
                source=self.name,
                attempts=1,  # an order is sent once
                follow_redirects=False,
                headers=self._headers(),
                data=form,
            )
            self._ensure_ok(response)
            try:
                placed = (response.json() or {}).get("order") or {}
            except (ValueError, AttributeError):
                placed = {}
            if not isinstance(placed, dict) or not placed.get("id"):
                raise SourceError(self.name, wording.say("券商的答复无法识别"))  # accepted, perhaps
        except SourceError as error:
            if error.undelivered:
                raise SourceError(
                    self.name, wording.say("没有连上 Tradier，订单没有发出"), undelivered=True
                ) from error
            if error.refused:
                raise  # a clear refusal: nothing was placed
            try:  # no answer came back: ask once whether the order exists before telling the reader
                found = await self.find_order(request["client_order_id"])
            except SourceError:
                found = None
            if found is None:
                raise SourceError(self.name, wording.say("提交后没有收到答复")) from error
            return found
        # Taken by Tradier; the brokerage may still turn it down, and says so on the order.
        order_path = self._path(chosen, f"orders/{quote(str(placed['id']), safe='')}")
        try:
            row = ((await self._get(order_path, {"includeTags": "true"})) or {}).get("order")
        except SourceError:
            row = None
        if isinstance(row, dict) and str(row.get("id")) == str(placed["id"]):
            return _order(row)
        return {
            "id": str(placed["id"]),
            "client_order_id": request["client_order_id"],
            "symbol": request["symbol"],
            "side": request["side"],
            "type": request["type"],
            "status": "new",
            "shares": finite(request["qty"]),
            "filled": 0.0,
            "limit_price": finite(request.get("limit_price")),
            "stop_price": finite(request.get("stop_price")),
            "time_in_force": request["time_in_force"],
            "extended_hours": bool(request.get("extended_hours")),
            "order_class": "simple",
            "submitted_at": iso(datetime.now(UTC)),
            "legs": [],
        }

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        """The order we sent under this id, or None when the day's orders show none. Read-only.

        Tradier lists only the day's orders and cannot be asked for one by its tag, so None proves
        nothing about an order sent on an earlier day: it is only ever looked up again.
        """
        if not client_order_id:
            return None
        for row in await self._orders():
            if row.get("tag") == client_order_id and row.get("class") == "equity":
                return _order(row)
        return None

    async def cancel_order(self, order_id: str) -> None:
        """Ask for a working order to be cancelled: once, and only an order this account shows as working."""
        working = next((order for order in await self.open_orders("") if order["id"] == order_id), None)
        if working is None:
            raise SourceError(self.name, wording.say("这笔挂单已经不在了：它可能刚成交，或者已经撤销"), 404)
        chosen = await self._account()
        await self._pace()
        response = await self._http.request(
            "DELETE",
            f"{self._base}{self._path(chosen, 'orders/' + quote(order_id, safe=''))}",
            source=self.name,
            attempts=1,
            follow_redirects=False,
            headers=self._headers(),
        )
        self._ensure_ok(response)
