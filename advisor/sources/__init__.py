"""Data sources. Each adapter returns plain dictionaries in the shapes documented here.

Market data and brokerage use separate credentials (``connections.py``). The primary quote
provider prices the watchlist and, when qualified, orders. Independent providers can supply
daily and intraday history, live chart updates, news, calendars, options and movers. A single
broker provides the account and takes confirmed orders. A provider may serve several roles.

What a market source returns:

Bar       ``[day, open, high, low, close, volume]`` with ``day`` as ``YYYY-MM-DD``
Quote     ``{price, prev_close, change_pct, day_volume, as_of}`` and, where known, ``bid`` and ``ask``;
          a source that can tell a session's closing price from what trades after the bell also gives
          ``close``: today's regular session's last price once that session is over, None until then
Contract  ``{symbol, kind, strike, expiry, bid, ask, last, iv, delta, gamma, volume, open_interest}``;
          ``option_chain(symbol, spot)`` lists those expiring within about two months, struck within a
          quarter of the price, and ``expiries=(first, last)`` and ``strikes=(low, high)`` ask for
          another window of the same chain
AnalysisChain  ``{contracts, complete, scope, issues}``: what ``analysis_chain(symbol, spot)`` returns,
          the whole chain for an analysis to read, where ``option_chain`` is a window of it. ``scope``
          is ``all``: every contract the source lists that has not expired - every expiry, every
          strike, calls and puts - and nothing is left out for being far from the price or far off
          in time. ``contracts`` are Contracts, sorted by expiry, strike and kind, each with what an
          analysis needs beside the quote, None where the source does not say it: ``theta``,
          ``vega``, ``rho``, ``quote_at`` and ``trade_at`` (when the bid and ask, and the last trade,
          were made), ``bid_size``, ``ask_size``, ``open_interest_date`` and ``feed``. A contract the
          source lists and has no quote for is there all the same, its quote empty, and
          ``volume`` is None where nothing was said of the day's trading. ``complete`` says that
          every contract listed is known to be here and was asked after: it is False where a
          limit on pages, a budget of requests, a failure or a refusal left part of the listing
          or of the quotes unread - what was read before that is kept - where contracts were
          left out as unreadable, and where the source could say what is quoted but not what is
          listed. It is not made False by a figure the source simply does not have. ``issues``
          says which, in words that do not change (``ANALYSIS_ISSUES``) and are the caller's to
          put to the reader
Article   ``{uid, source, publisher, title, summary, content, url, published_at, symbols}``

What a broker returns, in the same words whichever broker it is:

Account   ``{id, number, paper, equity, last_equity, cash, buying_power, currency}`` and, where the
          broker says them, ``options_level`` (0 none, 1 covered calls and cash-secured puts, 2 buying
          calls and puts, 3 spreads) and ``options_buying_power``, ``maintenance_margin`` (the equity the
          broker requires the account to keep), ``margin_multiplier`` (1 for a cash account) and
          ``overnight_buying_power`` (what may be bought outside the regular session, where the day's
          leverage is not lent)
Position  ``{symbol, shares, available, cost_basis, price, market_value, unrealised_pl, unrealised_pct,
          day_change_pct}``; ``shares`` is negative for a short
Option    ``{underlying, contract, kind, strike, expiry, contracts, available, cost, price,
          market_value, unrealised_pl}``: one option position, where the broker lists them
          (``held_options``); ``contracts`` is negative for one sold short, ``available`` is how many
          of them no order has laid claim to, ``cost`` and ``price`` are per share
Order     ``{id, client_order_id, symbol, side, type, status, shares, filled, limit_price, stop_price,
          time_in_force, extended_hours, order_class, submitted_at, legs}``; ``type`` is one of
          ``analytics.ticket.ORDER_TYPES`` and ``status`` one of ``ORDER_STATUSES``
Fill      ``{id, at, symbol, side, shares, price, order_id}``: one execution; ``side`` is ``buy`` or ``sell``

What a broker is sent is the request ``analytics.ticket.broker_order`` builds, with the
``client_order_id`` the order will be known by: ``{symbol, side, type, qty, time_in_force}`` and, as
the order needs them, ``limit_price``, ``stop_price``, ``extended_hours``, ``take_profit``,
``stop_loss`` and ``order_class``. An adapter words that for its own broker and nothing else.

``order_class`` says what the exits are to the order. On a buy they take effect once it has filled
(``bracket``: both of them, ``oto``: one). On a sale the class is ``oco`` ("one cancels the other"):
a holding's two exits and no entry, ``{type: limit, take_profit: {limit_price}, stop_loss:
{stop_price}}`` with no ``limit_price`` of its own, of which whichever fills cancels the other. It
is read back as one Order - the target's limit order - with the stop as its one leg, each of class
``oco``. A broker that has no such order says so in ``unsupported``.

A broker that takes orders in listed options has ``submit_option_order`` and ``open_option_orders``,
and a market source that can price them at the moment has ``option_quotes`` (``{contract: {bid, ask,
as_of}}``). What it is sent is the request ``analytics.ticket.option_order`` builds: ``{underlying,
use, legs: [{contract, kind, strike, expiry, side, intent}], qty, type, limit_price, time_in_force}``,
where ``intent`` is ``open`` or ``close``, ``qty`` is in contracts and ``limit_price`` is per share:
one leg's own price, or the net of two legs, negative when the order is to bring money in. Two legs
are one order that fills as a whole or not at all. An option order still working comes back as
``{id, client_order_id, underlying, status, contracts, filled, limit_price, time_in_force,
submitted_at, legs}``.

A broker that documents what it does with options on their last day has ``option_expiry``:
``{reviewed_from, exercise_until, itm_by, source}``, the times in New York - from when it reviews
the positions that expire that day (and takes no orders that open or extend one), until when it
takes an exercise instruction - and by how much a long option has to be in the money to be
exercised for the holder, who is otherwise sold out of it while it still is when the account has
not the shares (a put) or the money (a call) to settle it. These are the broker's published rules,
for the analyst and the reader to plan by; nothing here exercises an option.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any

import httpx

RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
# What an AnalysisChain may say in ``issues``. Any of the first group makes it incomplete: part of
# what is listed was not read, was not asked after, or cannot be known to be there. The second
# group is what the source does not have for what it did answer, or what its figures are.
ANALYSIS_ISSUES = frozenset(
    {
        "snapshot_page_limit",  # the quotes were given up on with pages still on offer
        "snapshot_budget",  # the requests of one read ran out: some listed contracts were not asked after
        "snapshot_failed",  # the source failed part-way through the quotes: what was read before is kept
        "snapshot_refused",  # the source would not quote these contracts for this key
        "terms_page_limit",  # the contracts' terms were given up on with pages still on offer
        "terms_failed",  # the source failed over the terms: only what was read of them is known
        "terms_unavailable",  # this key reads no terms: what is quoted is known, what else is listed is not
        "expiry_page_limit",  # the expiries were given up on, or an answer did not move on to the next
        "expiry_page_failed",  # the source failed part-way through the expiries: those before are kept
        "unreadable_contracts",  # contracts are listed that could not be read, and are left out
        "indicative_quotes",  # the quotes are indicative and delayed, not the exchanges' own
        "unquoted",  # some contracts have neither a bid nor an ask
        "greeks_partial",  # some contracts that are quoted have no delta
        "greeks_unavailable",  # none has
        "open_interest_partial",  # some contracts that are quoted have no open interest
        "open_interest_unavailable",  # none has
        "simulated",  # nothing here was read from a market
    }
)
# How an order stands, in the words every adapter translates its broker's into. The last five are over.
ORDER_STATUSES = ("new", "partially_filled", "filled", "canceled", "expired", "replaced", "rejected")


class SourceError(RuntimeError):
    """A provider refused or failed; ``status`` is the HTTP status when there was one."""

    def __init__(
        self, source: str, message: str, status: int | None = None, *, undelivered: bool = False
    ) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source
        self.status = status
        self.undelivered = undelivered  # no connection could be made, so nothing was sent

    @property
    def refused(self) -> bool:
        """The provider understood the request and said no (a 4xx): it did not act on it.

        Everything else - no status at all, a timeout, any 5xx - may have come after it did.
        """
        return self.status is not None and 400 <= self.status < 500 and self.status != 408


def execution_quotes(source: Any) -> bool:
    """Whether a market source's prices may check an order and set one off.

    Adapters opt in explicitly for a documented, current consolidated feed. A value can
    change after the account's entitlements are known, so callers recheck after a read.
    Missing declarations and malformed flags allow display and research only.
    """
    return getattr(source, "execution_quotes", False) is True


def execution_options(source: Any) -> bool:
    """The execution feed is checked independently of any option chain selected for research."""
    return (
        execution_quotes(source)
        and callable(getattr(source, "option_quotes", None))
        and getattr(source, "execution_options", False) is True
    )


class Http:
    """One shared connection pool with bounded retries for transient failures."""

    def __init__(self, user_agent: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": user_agent},
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    @asynccontextmanager
    async def stream_get(
        self, url: str, *, source: str, headers: dict[str, str], params: dict[str, Any]
    ) -> AsyncIterator[httpx.Response]:
        """An authenticated read-only stream never follows a redirect. The caller owns retries."""
        try:
            async with self._client.stream(
                "GET",
                url,
                headers=headers,
                params=params,
                follow_redirects=False,
                timeout=httpx.Timeout(75, connect=10),
            ) as response:
                yield response
        except httpx.HTTPError as error:
            raise SourceError(source, f"network error ({type(error).__name__})") from None

    async def request(
        self,
        method: str,
        url: str,
        *,
        source: str,
        attempts: int = 3,
        return_statuses: tuple[int, ...] = (),
        before_retry: Callable[[], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Return ordinary responses and any requested statuses, retrying other transient failures."""
        failure = SourceError(source, "no attempt made")
        for attempt in range(attempts):
            if attempt and before_retry is not None:
                await before_retry()
            try:
                response = await self._client.request(method, url, **kwargs)
            except httpx.HTTPError as error:
                never_sent = isinstance(error, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout)
                failure = SourceError(
                    source, f"network error ({type(error).__name__})", undelivered=never_sent
                )
            else:
                if response.status_code in return_statuses or response.status_code not in RETRY_STATUSES:
                    return response
                failure = SourceError(source, f"HTTP {response.status_code}", response.status_code)
            if attempt < attempts - 1:
                await asyncio.sleep(1.5 * (attempt + 1))
        raise failure

    async def get_json(self, url: str, *, source: str, **kwargs: Any) -> Any:
        response = await self.request("GET", url, source=source, **kwargs)
        ensure_ok(response, source)
        return response.json()

    async def get_text(self, url: str, *, source: str, **kwargs: Any) -> str:
        response = await self.request("GET", url, source=source, **kwargs)
        ensure_ok(response, source)
        return response.text


def ensure_ok(response: httpx.Response, source: str) -> None:
    if response.is_redirect:
        # A redirect is neither market data nor a receipt. It never establishes refusal.
        raise SourceError(source, f"HTTP {response.status_code}")
    if response.status_code >= 400:
        detail = " ".join(response.text.split())[:160]
        raise SourceError(source, f"HTTP {response.status_code} {detail}".strip(), response.status_code)


def analysis_contract(
    contract: dict[str, Any],
    *,
    theta: float | None = None,
    vega: float | None = None,
    rho: float | None = None,
    quote_at: str | None = None,
    trade_at: str | None = None,
    bid_size: float | None = None,
    ask_size: float | None = None,
    open_interest_date: str | None = None,
    feed: str | None = None,
) -> dict[str, Any]:
    """A Contract as an AnalysisChain lists it: the same keys from every source, None where it has nothing."""
    return contract | {
        "theta": theta,
        "vega": vega,
        "rho": rho,
        "quote_at": quote_at,
        "trade_at": trade_at,
        "bid_size": bid_size,
        "ask_size": ask_size,
        "open_interest_date": open_interest_date,
        "feed": feed,
    }


def analysis_answer(
    contracts: Iterable[dict[str, Any]], *, complete: bool, issues: Iterable[str] = ()
) -> dict[str, Any]:
    """An AnalysisChain of ``contracts``: sorted, and with what they are seen to lack added to ``issues``."""
    listed = sorted(contracts, key=lambda row: (row["expiry"], row["strike"], row["kind"], row["symbol"]))
    quoted = [row for row in listed if row.get("bid") is not None or row.get("ask") is not None]
    found = list(issues)
    if len(quoted) < len(listed):
        found.append("unquoted")
    for key, name in (("delta", "greeks"), ("open_interest", "open_interest")):
        missing = sum(row.get(key) is None for row in quoted)
        if missing:
            found.append(f"{name}_unavailable" if missing == len(quoted) else f"{name}_partial")
    unknown = set(found) - ANALYSIS_ISSUES
    if unknown:
        raise ValueError(f"unknown analysis-chain issues: {sorted(unknown)}")
    return {"contracts": listed, "complete": complete, "scope": "all", "issues": list(dict.fromkeys(found))}
