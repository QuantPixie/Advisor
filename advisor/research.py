"""The measurable picture of a stock: price action, options, fundamentals, filing signals.

Every piece is cached (bars per market day, options for half an hour, fundamentals for a day)
so the dashboard reads from SQLite and memory, and only the background loops touch providers.
A failing provider degrades one section of the picture; it never blocks the others.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from . import community, wording
from .analytics import fundamentals as fundamental_metrics
from .analytics import funds as fund_metrics
from .analytics import peers as around
from .analytics import replacement, splits, stops
from .analytics.market import (
    annual_volatility,
    earnings_reactions,
    large_moves,
    market_metrics,
    regular_session,
    weekly_bars,
    with_live_quote,
    with_night,
)
from .analytics.options import history_row, options_metrics
from .analytics.overlays import indicative
from .analytics.quote_basis import quote_basis
from .analytics.track import settled
from .sources import SourceError
from .sources.market_rest import aggregate
from .sources.sec import Sec
from .store import Store, comparison_source
from .util import (
    MARKET_OPEN,
    MARKET_TZ,
    finite,
    is_market_open,
    iso,
    market_day,
    night_began,
    parse_iso,
    pct_change,
    trade_day,
    utcnow,
)

BENCHMARK = "SPY"
HISTORY_YEARS = 5
OPTIONS_TTL = 1800
FUNDAMENTALS_TTL = 86400
BARS_RETRY_SECONDS = 300
# When a company reports next, as a connected calendar lists it: read twice a day, since a listed
# date moves rarely and never within hours, and far enough ahead to hold the next report whichever
# week of the quarter it is. A calendar that did not answer is asked again after a while, not at once.
# Ask every enabled calendar. A second listing can confirm or contradict the first.
CALENDAR_TTL = 43200
CALENDAR_AHEAD = timedelta(days=180)
CALENDAR_RETRY_SECONDS = 900
# What a stock is only compared with (its peers, the ETFs of its sector and of the market) is kept
# apart from what is watched: two years of days are enough to compare by, a ticker nothing came back
# for is asked about again in an hour and not in five minutes, and a failure here never holds up the
# bars of the stocks themselves.
REFERENCE_YEARS = 2
REFERENCE_RETRY_SECONDS = 3600
REFERENCE_QUOTES_SECONDS = 60
STREAMED_SECONDS = 90  # a pushed price this recent is newer than anything a request brings back
FILL_PAGES = 10  # of a hundred executions each: how far back the account's trades are read the first time
SESSION_MINUTES = 390
# Chart intervals fetched on demand: minutes per bar, and how far back the first load reaches.
# Alpaca pages intraday bars by the minutes they span (about ten sessions a page), whatever the
# interval, so the reach is what a handful of requests can cover rather than a number of bars.
INTRADAY = {
    "1m": (1, timedelta(days=5)),
    "5m": (5, timedelta(days=30)),
    "15m": (15, timedelta(days=60)),
    "30m": (30, timedelta(days=92)),
    "1h": (60, timedelta(days=120)),
    "4h": (240, timedelta(days=180)),
}
CHART_INTERVALS = (*INTRADAY, "1d", "1w", "1mo")
CHART_TTL_OPEN, CHART_TTL_CLOSED = 20, 600  # seconds a fetched chart series stays fresh
CHART_SERIES_KEPT = 24
NIGHT_BARS_RETRY_SECONDS = (
    3600  # a subscription that may not read the night venue's bars is asked again after this
)
MONTHLY_SINCE = date(2015, 1, 1)
FINANCIAL_BLANKS = (
    "operating_cash_flow_ttm",
    "free_cash_flow_ttm",
    "cash",
    "debt",
    "net_cash",
    "current_ratio",
    "runway_months",
    "gross_margin_pct",
    "operating_margin_pct",
)


log = logging.getLogger("advisor")


class MarketProvider(Protocol):
    """Where prices come from. One that also carries news has ``news(symbols, since, max_pages)``,
    and one that can push prices as they trade has ``ticks(following)``."""

    name: str
    label: str  # what the reader calls it
    feeds: dict[str, str]

    async def check(self) -> None: ...
    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]: ...


class SeriesProvider(Protocol):
    """Historical series have their own permissions and need not provide a quote."""

    name: str
    label: str

    async def daily_bars(self, symbols: list[str], start: Any) -> dict[str, list[list[Any]]]: ...
    async def bars(self, symbols: list[str], start: Any, interval: str) -> dict[str, list[list[Any]]]: ...


class OptionsProvider(Protocol):
    """A source that can supply research chains. It need not read the underlying stock."""

    name: str
    label: str
    feeds: dict[str, str]

    async def check(self) -> None: ...
    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]: ...
    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]: ...


class Brokerage(Protocol):
    """The reader's brokerage account, as far as it is read here: whose it is, its balances and what
    it holds. One that can list its executions has ``fills``, and one that can say what it was worth
    over time has ``history``. What can be written to an account is ``trading.Broker``'s to say."""

    name: str
    label: str

    async def account(self) -> dict[str, Any]: ...
    async def positions(self) -> list[dict[str, Any]]: ...


class EarningsCalendar(Protocol):
    """A source that lists the days companies are due to report results. It need not be the source
    prices come from: its dates are a vendor's listing, said to be that wherever they are shown. A
    row may say ``confirmed``: whether the company itself has set the day. A source whose
    ``connected`` is false (a broker not signed in) is passed over."""

    name: str
    label: str

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]: ...


def _quoted_on(quote: dict[str, Any] | None) -> str | None:
    """The market day a price was last read on, or None where there is no saying: no price, or one a
    source gave without its time (some do, now and then). A price made in the night session is the
    coming day's (``trade_day``): it is not set beside one the day before closed on."""
    stamp = (quote or {}).get("as_of")
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return trade_day(parse_iso(stamp)).isoformat()
    except ValueError:
        return None


def _book_changed(reading: dict[str, Any]) -> datetime:
    """When the book of a night reading last changed; the beginning of time where it does not say."""
    try:
        return parse_iso(reading["quote_at"])
    except (KeyError, TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)


def session_fraction() -> float:
    """Share of the regular session elapsed, for judging intraday volume against a full day."""
    if not is_market_open():
        return 1.0
    now = utcnow().astimezone(MARKET_TZ)
    elapsed = (now.hour - MARKET_OPEN.hour) * 60 + now.minute - MARKET_OPEN.minute
    return max(0.0, min(1.0, elapsed / SESSION_MINUTES))


class SourceChanged(SourceError):
    """A single view must never combine answers from two configurations."""

    def __init__(self) -> None:
        super().__init__("market", wording.say("行情来源刚刚变更，请重新读取。"), 409)


class Research:
    def __init__(
        self,
        store: Store,
        market: MarketProvider | None,
        sec: Sec,
        broker: Brokerage | None = None,
        *,
        option_source: OptionsProvider | None = None,
        calendar_sources: Sequence[EarningsCalendar] = (),
    ) -> None:
        from .tuning import DEFAULTS

        self.policy: Callable = lambda: DEFAULTS
        self._store = store
        self.chart_series_kept = CHART_SERIES_KEPT
        self._sec = sec
        self.errors: dict[str, str] = {}
        # One request at a time for what is only compared with (``_warm_reference``), whichever
        # market source is in use: it outlives a change of source, so that whoever waited behind a
        # request to the old one takes its turn here and not beside those who came after.
        self._fetching_reference = asyncio.Lock()
        self._reading_positions = asyncio.Lock()
        self.on_exit_alert: Callable[[dict[str, Any]], Any] | None = None
        self.use(market)
        self.option_source = option_source
        self._follow_options = option_source is None
        self.calendar_sources: tuple[EarningsCalendar, ...] = tuple(calendar_sources)
        self._calendar_retry_at: dict[str, float] = {}
        self.attach(broker)

    def use(self, market: MarketProvider | None) -> None:
        """Switch market source. Nothing fetched from the previous one is ever reused."""
        self.market = market
        self._split_check: tuple[object, float] = (None, 0.0)
        self._split_days: dict[str, str] = {}
        self._unit_plans: dict[str, tuple[int, dict | None]] = {}
        self._checking_splits = asyncio.Lock()
        self.market_revision = getattr(self, "market_revision", 0) + 1
        # A crossing must be observed on one price connection for one account, including
        # when a reader switches away and back while another line is being processed.
        self.pricing_session = object()
        self.stop_observations: dict[str, stops.Observation] = {}
        self._quotes: dict[str, dict[str, Any]] = {}
        self._quotes_asked_at: dict[str, datetime] = {}  # dates a quote's own close, never its price
        # The option chains last read, as they came: what a plan's option uses are priced from.
        self._chains: dict[str, dict[str, Any]] = {}
        self._chain_feed = ""
        self._streamed: dict[str, float] = {}  # symbol -> when the source last pushed a price for it
        # symbol -> the night session's own trade and book as last read (``refresh_night``): kept
        # apart from the quotes, which stay what every page and every judgment of the day reads.
        self._night: dict[str, dict[str, Any]] = {}
        self.night_problem: str | None = None  # why the night's readings could not be had, if they could not
        self._use_series(
            market if hasattr(market, "daily_bars") else None,
            market if hasattr(market, "bars") else None,
        )
        for key in [key for key in self.errors if key not in ("account", "fills")]:
            del self.errors[key]

    def _use_series(self, history: SeriesProvider | None, intraday: SeriesProvider | None) -> None:
        self.history, self.intraday = history, intraday
        self._daily_tag = getattr(history, "series_tag", "")
        self._intraday_tag = getattr(intraday, "series_tag", "")
        self._history: dict[str, tuple[str, list[list[Any]]]] = {}
        self._reading_daily = asyncio.Lock()
        self._charts: dict[tuple[str, str], tuple[float, list[list[Any]]]] = {}
        self._chart_read_at: dict[tuple[str, str], float] = {}  # when each was last read, by the clock
        self._chart_reading: dict[tuple[str, str], asyncio.Lock] = {}
        self._night_bars_retry_at = 0.0  # when to ask for the night venue's bars again after a refusal
        self._retry_bars_at = 0.0
        self._barless: dict[str, float] = {}  # symbol -> when to ask again after an empty answer
        self._reference: dict[
            str, tuple[str, list[list[Any]]]
        ] = {}  # as ``_history``, for what is compared with
        self._retry_reference_at = 0.0
        self._unanswered: dict[str, float] = {}  # as ``_barless``, for the same
        self._reference_quotes: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})
        self._sector: dict[str, str] = {}  # symbol -> the sector fund it was last read beside
        for key in list(self.errors):
            if key in ("bars", "reference") or key.startswith(("chart:", "night_bars:")):
                del self.errors[key]

    def use_series(self, history: SeriesProvider | None, intraday: SeriesProvider | None) -> None:
        """Changing the chart alone must not disturb quote observations or account state."""
        if history is not self.history:
            self._use_series(history, intraday)
        elif intraday is not self.intraday:
            self.intraday = intraday
            self._intraday_tag = getattr(intraday, "series_tag", "")
            self._charts.clear()
            self._chart_read_at.clear()
            self._chart_reading.clear()
            self._night_bars_retry_at = 0.0
            for key in list(self.errors):
                if key.startswith(("chart:", "night_bars:")):
                    del self.errors[key]

    def chart_source(self, interval: str) -> SeriesProvider | None:
        return self.intraday if interval in INTRADAY else self.history

    def _check_series(self) -> None:
        """An adapter can learn its plan only on the first read or after a refusal.

        Disk keys carry that product. Drop in-memory copies as soon as it changes
        too, even though the configured connection itself is still the same.
        """
        daily = getattr(self.history, "series_tag", "")
        intraday = getattr(self.intraday, "series_tag", "")
        if daily != self._daily_tag:
            self._daily_tag = daily
            self._history.clear()
            self._reference.clear()
            self._barless.clear()
            self._unanswered.clear()
            self._retry_bars_at = self._retry_reference_at = 0.0
            self._charts.clear()
            self._chart_read_at.clear()
        if intraday != self._intraday_tag:
            self._intraday_tag = intraday
            self._charts.clear()
            self._chart_read_at.clear()

    @property
    def evidence_sources(self) -> tuple[Any, ...]:
        return (self.market, self.history, self.options_provider, *self.calendar_sources)

    def use_options(self, source: OptionsProvider | None, *, follow: bool = True) -> None:
        if source is self.option_source and follow == self._follow_options:
            return
        self._follow_options = follow
        self.option_source = source
        self._chains.clear()
        for key in [key for key in self.errors if key.startswith("options:")]:
            del self.errors[key]

    def use_calendars(self, sources: Sequence[EarningsCalendar]) -> None:
        sources = tuple(sources)
        if len(sources) == len(self.calendar_sources) and all(
            new is old for new, old in zip(sources, self.calendar_sources, strict=True)
        ):
            return
        self.calendar_sources = sources
        self._calendar_retry_at.clear()
        for key in [key for key in self.errors if key.startswith("earnings_calendar")]:
            del self.errors[key]

    @property
    def options_provider(self) -> MarketProvider | OptionsProvider | None:
        # A real option chain must never be compared with the simulator's made-up stock price.
        if self.data_mode != "live":
            return self.market
        if self._follow_options and not self.option_source:
            if getattr(self.market, "options_source", "") != "none" and hasattr(self.market, "option_chain"):
                return self.market
            return None
        return self.option_source

    def _option_feed(self) -> str:
        source = self.options_provider
        if source is None:
            return ""
        # Only public feed identifiers, never a credential or account id.
        plan = getattr(source, "cache_tag", "") or getattr(source, "series_tag", "")
        return f"{source.name}:{plan or getattr(source, 'feeds', {}).get('options', '')}"

    def _options_key(self, symbol: str) -> str:
        provider = self.options_provider
        if provider is None:
            return self._key("options:disabled", symbol)
        return self._key("options:" + self._option_feed(), symbol)

    def attach(self, broker: Brokerage | None) -> None:
        """Switch brokerage account. Nothing read from the previous one is ever shown as this one's."""
        self.broker = broker
        self.pricing_session = object()
        self.stop_observations.clear()
        self.account_as_of: str | None = None
        self.account: dict[str, Any] | None = None  # None: no brokerage account is readable
        self.holdings: dict[str, dict[str, Any]] = {}
        self.option_holdings: dict[str, list[dict[str, Any]]] = {}  # underlying -> the option positions held
        # Every order still working in the account, as last read with it; None: not known (the broker
        # lists none, or could not be read). For showing what a plan still lacks, never for a check.
        self.working: list[dict[str, Any]] | None = None
        self.working_as_of: str | None = None
        self._forget_fills()
        for key in ("account", "fills"):
            self.errors.pop(key, None)

    @property
    def data_mode(self) -> str:
        return "none" if self.market is None else "simulated" if self.market.name == "demo" else "live"

    @property
    def account_mode(self) -> str:
        """Whose account is attached: nobody's, the simulator's made-up one, or a real broker's."""
        return "none" if self.broker is None else "simulated" if self.broker.name == "demo" else "live"

    def _key(self, kind: str, symbol: str) -> str:
        """Cache keys carry the provider name, so simulated data can never pass for real data."""
        source = self.history if kind in ("bars", "reference") else self.market
        tag = getattr(source, "series_tag", "")
        if kind.startswith("options") and self.history is not self.market:
            tag += ":" + getattr(self.history, "name", "none") + getattr(self.history, "series_tag", "")
        return f"{kind}:{source.name if source else 'none'}{tag}:{symbol}"

    def _note(self, key: str, error: Exception | None) -> None:
        self._store.track_error(self.errors, key, str(error) if error is not None else None)

    # --- prices -----------------------------------------------------------------------

    def share_context(self, symbol: str, quote: dict) -> dict:
        """The share unit belongs to this account and this uninterrupted holding."""
        result: dict[str, Any] = {"price_day": _quoted_on(quote)}
        if self.account and self.broker:
            result["share_scope"] = community.account_key(self.broker.name, self.account)
            result["share_epoch"] = self._store.exit_epoch(self.account["id"], self.account["paper"], symbol)
        return result

    async def refresh_splits(self, symbols: list[str]) -> None:
        """One read for the watchlist, not a provider call for each quote or order."""
        provider = self.market
        read = getattr(provider, "stock_splits", None)
        if not read or not symbols:
            return
        day = trade_day()
        key = day, tuple(sorted(symbols))
        async with self._checking_splits:
            if provider is not self.market:
                return
            checked, until = self._split_check
            if checked == key and time.monotonic() < until:
                return
            try:
                async with asyncio.timeout(5):
                    days = await read(symbols, day - timedelta(days=90), day)
            except (SourceError, TimeoutError) as error:
                if provider is self.market:
                    self._split_check = key, time.monotonic() + 300
                    self._note(
                        "splits", error if str(error) else TimeoutError(wording.say("拆股与合股记录不完整。"))
                    )
                return
            if provider is self.market:
                self._split_check = key, time.monotonic() + 3600
                self._note("splits", None)
                self._split_days.update(days)
                for symbol in days:
                    self.check_units(symbol, self.quote(symbol))

    def check_units(self, symbol: str, quote: dict | None) -> bool:
        """Block an old price plan on a split or two independent indications of one.

        Account and quote updates may arrive in either order. Keep the pre-change
        share count through the next quote, scoped to this account and position.
        """
        action = self._split_days.get(symbol)
        held = self.holdings.get(symbol)
        if not action and not held:
            return False
        stamp = self._store.plan_stamp(symbol)
        if symbol not in self._unit_plans or self._unit_plans[symbol][0] != stamp:
            self._unit_plans[symbol] = stamp, self._store.price_basis(symbol)
        fact = self._unit_plans[symbol][1]
        if not fact or fact["data_mode"] != self.data_mode:
            return False
        if fact["split_at"]:
            return True
        evidence = ""
        if action and fact["price_day"] < action <= trade_day().isoformat():
            evidence = wording.say("行情源记录的拆股或合股生效日为 {day}。", day=action)
        if not evidence and held and self.account and self.broker:
            account = self.account
            scope = community.account_key(self.broker.name, account)
            epoch = self._store.exit_epoch(account["id"], account["paper"], symbol)
            key = f"share-units:{scope}:{symbol}"
            basis = self._store.cache_get(key)
            if not basis or basis["id"] != fact["id"] or basis["epoch"] != epoch:
                # For a pre-upgrade plan only use its old position with a matching
                # confirmation in this account. Never compare two different accounts.
                use_plan, planned = fact["scope"] == scope and fact["epoch"] == epoch, fact["price"]
                if not fact["scope"] and not epoch:
                    use_plan = self._store.has_standing_for(fact["id"], account["id"], account["paper"])
                    # Since then a target reached or a dip bought may have moved the count and the price
                    # in opposite ways, as a split does. Only the total cost can tell them apart.
                    planned = None
                basis = {
                    "id": fact["id"],
                    "epoch": epoch,
                    "shares": (fact["shares"] if use_plan else None) or held["shares"],
                    "cost_basis": fact["cost_basis"] if use_plan else held.get("cost_basis"),
                    "price": planned if use_plan and fact["shares"] else held.get("price"),
                    "price_day": fact["price_day"] if use_plan else None,
                }
                self._store.cache_put(key, basis)
            price = finite((quote or {}).get("price"))
            if splits.reciprocal(basis, held, price) or splits.reciprocal(basis, held, held.get("price")):
                evidence = wording.say("股数与每股成本或股价出现相反方向的成比例变化。")
            else:
                revised = splits.advance(basis, held, quote, self.account_as_of, time.time())
                if revised != basis:
                    self._store.cache_put(key, revised)
        if not evidence:
            return False
        alert = self._store.pause_for_split(symbol, fact["id"], evidence)
        if alert:
            self.pricing_session = object()
            self.stop_observations.pop(symbol, None)
            self._store.cache_put("event-stop:" + symbol, None)
            self._history.pop(symbol, None)
            self._store.cache_put(self._key("bars", symbol), None)
            self._chains.pop(symbol, None)
            self._store.cache_put(self._options_key(symbol), None)
            for key_pair in list(self._charts):
                if key_pair[0] == symbol:
                    del self._charts[key_pair]
            if self.on_exit_alert:
                self.on_exit_alert(alert)
        return True

    async def refresh_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        provider = self.market
        if provider is None or not symbols:
            return {}
        try:
            asked_at = utcnow()
            asked = await provider.quotes(sorted({*symbols, BENCHMARK}))
        except SourceError as error:
            if provider is self.market:
                self._note("quotes", error)
        else:
            if provider is not self.market:
                return self._quotes
            self._note("quotes", None)
            moment = time.monotonic()
            for symbol, quote in asked.items():
                pushed = self._quotes.get(symbol)
                if pushed and moment - self._streamed.get(symbol, -STREAMED_SECONDS) < STREAMED_SECONDS:
                    quote |= {
                        "price": pushed["price"],
                        "as_of": pushed["as_of"],
                    }  # the stream is ahead of this answer
                    quote["change_pct"] = pct_change(quote["price"], quote["prev_close"])
                self._quotes[symbol] = quote
                self._quotes_asked_at[symbol] = asked_at
                self.check_units(symbol, quote)
        return self._quotes

    def observing(self, symbol: str, *, recorded: bool = False) -> bool:
        """Pause automatic additions across restarts, never carry a timer across one."""
        run = self.stop_observations.get(symbol)
        if not recorded and run and run.start and run.hearing[1] == market_day():
            order = self._store.standing_order(run.order_id)
        else:
            pending = self._store.cache_get("event-stop:" + symbol)
            if not pending or pending["day"] != market_day().isoformat():
                return False
            order = self._store.standing_order(pending["order"])
        return bool(order and order["status"] in ("armed", "firing") and order["expires_at"] > iso(utcnow()))

    def quote(self, symbol: str) -> dict[str, Any] | None:
        return self._quotes.get(symbol)

    async def refresh_night(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Read the night session's own trade and book of ``symbols`` again, where the market source
        has them (``night_quotes``). What was read before is let go first: a night's reading is
        acted on fresh or not at all, so a symbol the source has nothing for, or a source that did
        not answer, leaves no reading behind."""
        provider = self.market
        for symbol in symbols:
            self._night.pop(symbol, None)
        read = getattr(provider, "night_quotes", None)
        if read is None or not symbols:
            return {}
        try:
            asked = await read(sorted(set(symbols)))
        except SourceError as error:
            if provider is self.market:
                self.night_problem = str(error)
            return {}
        if provider is not self.market:
            return {}
        self.night_problem = None
        fresh = {symbol: asked[symbol] for symbol in symbols if symbol in asked}
        for symbol, reading in fresh.items():
            # Two readings may be on their way at once (the minute's, and one asked for when an
            # order was confirmed): the one that answers later is not thereby the newer.
            held = self._night.get(symbol)
            if held is None or _book_changed(held) <= _book_changed(reading):
                self._night[symbol] = reading
        for symbol, reading in fresh.items():
            self.check_units(symbol, reading)
        return fresh

    def night_quote(self, symbol: str) -> dict[str, Any] | None:
        """The night session's own reading of ``symbol`` as last taken; None where there is none."""
        return self._night.get(symbol)

    def tick(self, prices: dict[str, tuple[float, str]]) -> dict[str, dict[str, Any]]:
        """Take prices the market source pushed. Returns the quotes they moved, for whoever is watching.

        A symbol with no quote yet is left for the next refresh: without yesterday's close there is
        nothing to measure the day's change against.
        """
        moved, moment = {}, time.monotonic()
        for symbol, (price, traded_at) in prices.items():
            quote = self._quotes.get(symbol)
            if quote is None or not price > 0:
                continue
            if symbol in self._streamed and quote.get("as_of"):
                try:
                    if parse_iso(traded_at) < parse_iso(quote["as_of"]):
                        continue
                except (AttributeError, ValueError):
                    continue
            self._streamed[symbol] = moment
            if price == quote["price"]:
                quote["as_of"] = traded_at
                continue
            change = pct_change(price, quote["prev_close"])
            moved[symbol] = self._quotes[symbol] = quote | {
                "price": price,
                "as_of": traded_at,
                "change_pct": change,
            }
            self._mark(symbol)
        return moved

    def _mark(self, symbol: str) -> None:
        """Value a position at the pushed price, and the account with it, until the broker next reports."""
        held, quote = self.holdings.get(symbol), self._quotes.get(symbol)
        if held is None or not quote or self.account is None or held.get("market_value") is None:
            return
        price, shares, cost = quote["price"], held["shares"], held["cost_basis"]
        value, gain = round(price * shares, 2), pct_change(price, cost)
        if self.account.get("equity") is not None:
            self.account = self.account | {
                "equity": round(self.account["equity"] + value - held["market_value"], 2)
            }
        self.holdings[symbol] = held | {
            "price": price,
            "market_value": value,
            "unrealised_pl": round((price - cost) * shares, 2) if cost is not None else None,
            "unrealised_pct": gain
            if shares > 0 or gain is None
            else -gain,  # a short gains as the price falls
            "day_change_pct": quote["change_pct"],
        }

    def recorded_sessions(self, symbols: set[str]) -> dict[str, set[str]]:
        """Dates with positive volume in existing history. No refresh or provisional quote."""
        return {
            symbol: {bar[0] for bar in self._daily(symbol)[1] if len(bar) > 5 and (finite(bar[5]) or 0) > 0}
            for symbol in symbols | {BENCHMARK}
        }

    def _daily(self, symbol: str) -> tuple[str, list[list[Any]]]:
        """(market day the history was fetched on, daily bars), parsed from SQLite once per process."""
        self._check_series()
        if symbol not in self._history:
            cached = self._store.cache_get(self._key("bars", symbol))
            self._history[symbol] = (cached["day"], cached["bars"]) if cached else ("", [])
        return self._history[symbol]

    async def warm(self, symbols: list[str]) -> None:
        """Fetch daily history for every symbol whose copy is from an earlier market day."""
        # A price cycle and several page views can miss the same daily cache at
        # once. Recheck it under this source's lock, never a replacement feed's.
        reading = self._reading_daily
        async with reading:
            if reading is self._reading_daily:
                await self._warm(symbols)

    async def _warm(self, symbols: list[str]) -> None:
        today, moment = market_day().isoformat(), time.monotonic()
        stale = [
            symbol
            for symbol in dict.fromkeys([*symbols, BENCHMARK])
            if self._daily(symbol)[0] != today and self._barless.get(symbol, 0.0) <= moment
        ]
        provider, target = self.history, self._history
        if provider is None or not stale or moment < self._retry_bars_at:
            return
        start = market_day() - timedelta(days=365 * self.policy()["history_years"] + 10)
        try:
            history = await provider.daily_bars(stale, start)
        except SourceError as error:
            if target is not self._history:
                return
            self._note("bars", error)
            self._retry_bars_at = (
                time.monotonic() + self.policy()["bars_retry_seconds"]
            )  # page views must not hammer it
            return
        if target is not self._history:
            return
        self._check_series()
        self._note("bars", None)
        for symbol in stale:
            bars = history.get(symbol)
            if not bars:
                # Nothing came back for this one: keep what we had and ask again soon, instead of
                # calling the stock dataless until the next market day.
                self._barless[symbol] = time.monotonic() + self.policy()["bars_retry_seconds"]
                continue
            self._barless.pop(symbol, None)
            self._history[symbol] = (today, bars)
            self._store.cache_put(self._key("bars", symbol), {"day": today, "bars": bars})

    async def bars(self, symbol: str) -> list[list[Any]]:
        """Never amend one venue's OHLCV with another venue's trade or volume."""
        await self.warm([symbol])
        return self._daily_view(symbol)

    def _daily_view(self, symbol: str) -> list[list[Any]]:
        rows = self._daily(symbol)[1]
        return with_live_quote(rows, self.quote(symbol)) if self._same_tape() else rows

    def _same_tape(self) -> bool:
        return self.history is self.market and getattr(self.market, "matching_bars", True)

    async def market_view(self, symbol: str, *, overview: bool = False) -> dict[str, Any] | None:
        return (await self._market_reading(symbol, overview=overview))[0]

    async def _market_reading(
        self, symbol: str, *, overview: bool = False
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The market view, and what its price rests on as read at the same moment (not on the overview)."""
        sources = self.evidence_sources
        bars = await self.bars(symbol)
        # A push or a refresh may replace the quote while the benchmark is read: keep the one folded
        # in, with the moment it was asked for.
        quote, asked_at = dict(self.quote(symbol) or {}), self._quotes_asked_at.get(symbol)
        fetched, rows = ("", bars) if overview else self._daily(symbol)
        benchmark = await self.bars(BENCHMARK) if symbol != BENCHMARK and not overview else None
        if sources != self.evidence_sources or self.market is None:
            return None, None
        split = not self._same_tape()
        fraction = 1.0 if split and bars and bars[-1][0] < market_day().isoformat() else session_fraction()
        view = market_metrics(bars, benchmark_bars=benchmark, session_fraction=fraction, overview=overview)
        if split and view:
            # Technical indicators and historical returns describe the chosen history. Spot and
            # its daily move are one quote, even when historical closes are split-adjusted.
            quote, asked_at = dict(self.quote(symbol) or {}), self._quotes_asked_at.get(symbol)
            if not quote.get("price"):
                return None, None
            view.update(
                price=quote["price"],
                prev_close=quote.get("prev_close"),
                change_pct=quote.get("change_pct"),
                quote_at=quote.get("as_of"),
                quote_source=self.market.name,
                history_source=self.history.name,
            )
        if overview:
            return view, None
        quoted = split or view is None or bars is not rows
        # Where the quote does not name its feed, the source's label may: "sip", "iex (...)".
        label = (getattr(self.market, "feeds", None) or {}).get("stocks") or ""
        feed = next((name for name in ("delayed_sip", "sip", "iex") if label.split()[:1] == [name]), None)
        basis = quote_basis(
            price=quote.get("price") if quoted else rows[-1][4],
            price_origin="quote" if quoted else "daily_bar",
            quote=quote,
            quote_read_at=asked_at,
            quote_source=self.market.name,
            quote_feed=quote.get("quote_feed") or feed,
            bars=rows,
            bars_read_on=fetched,
            bars_source=self.history.name if self.history else None,
            previous_close=quote.get("prev_close") if split or view is None else bars[-2][4],
            previous_day=bars[-2][0] if view and not split else None,
            now=utcnow(),
        )
        return view, basis

    # --- what a stock is compared with ----------------------------------------------------

    def _referenced(self, symbol: str) -> tuple[str, list[list[Any]]]:
        """(market day fetched on, daily bars) of a symbol that is only compared with."""
        self._check_series()
        if symbol not in self._reference:
            cached = self._store.cache_get(self._key("reference", symbol))
            self._reference[symbol] = (cached["day"], cached["bars"]) if cached else ("", [])
        return self._reference[symbol]

    async def _warm_reference(self, symbols: list[str]) -> None:
        """Fetch what is only compared with, where its copy is from an earlier market day. One request
        at a time: the market loop keeps these fetched while a page or an analysis may ask for the very
        same ones, and whoever comes second finds them here instead of asking the source again."""
        async with self._fetching_reference:
            await self._fetch_reference(symbols)

    async def _fetch_reference(self, symbols: list[str]) -> None:
        today, moment = market_day().isoformat(), time.monotonic()
        stale = [
            symbol
            for symbol in symbols
            if self._referenced(symbol)[0] != today and self._unanswered.get(symbol, 0.0) <= moment
        ]
        provider, target = self.history, self._reference
        if provider is None or not stale or moment < self._retry_reference_at:
            return
        start = market_day() - timedelta(days=365 * self.policy()["reference_years"] + 10)
        try:
            history = await provider.daily_bars(stale, start)
        except SourceError as error:
            if target is not self._reference:
                return  # the source was changed meanwhile: its failure is nothing to the one in use
            if not error.refused or len(stale) == 1:
                self._note("reference", error)
                self._retry_reference_at = time.monotonic() + self.policy()["bars_retry_seconds"]
                return
            # Turned down as a whole: one ticker the source does not know must not cost the rest
            # theirs. Each is asked for alone, once, and the one refused is left for an hour.
            history = {}
            for symbol in stale:
                if target is not self._reference:
                    return
                try:
                    history |= await provider.daily_bars([symbol], start)
                except SourceError:
                    continue
        if target is not self._reference:
            return  # answered by a source since replaced: nothing of it is kept or noted
        self._check_series()
        self._note("reference", None)
        for symbol in stale:
            bars = history.get(symbol)
            if not bars:
                self._unanswered[symbol] = time.monotonic() + self.policy()["reference_retry_seconds"]
                continue
            self._unanswered.pop(symbol, None)
            self._reference[symbol] = (today, bars)
            self._store.cache_put(self._key("reference", symbol), {"day": today, "bars": bars})

    async def reference_bars(self, symbols: list[str]) -> dict[str, list[list[Any]]]:
        """Settled daily bars of each symbol that has any: from its own history where it is watched,
        else from what is fetched to compare with (``_finished`` says which sessions count as over)."""
        return {symbol: bars for symbol, (_, bars) in (await self._finished(symbols)).items() if bars}

    async def _finished(self, symbols: list[str]) -> dict[str, tuple[str, list[list[Any]]]]:
        """(market day fetched on, the daily bars of sessions certainly over) for each symbol.

        Fetched today, every session before today is over. A series kept from an earlier day, because
        the source has not answered since, was read while its bar of that day was still being made:
        only the sessions before that day are certainly over, and its last bar is not taken for a close.
        """
        wanted, today = list(dict.fromkeys(symbols)), market_day()
        # What is watched has its own history, and so has whatever was looked at today in its own right.
        watched = [
            symbol
            for symbol in wanted
            if symbol == BENCHMARK or self._daily(symbol)[0] == today.isoformat() or self._store.watch(symbol)
        ]
        await self.warm(watched)
        await self._warm_reference([symbol for symbol in wanted if symbol not in watched])
        found = {}
        for symbol in wanted:
            fetched, series = (self._daily if symbol in watched else self._referenced)(symbol)
            over = min(today, date.fromisoformat(fetched)) if fetched else today
            found[symbol] = (fetched, settled(series, over))
        return found

    async def warm_beside(self, watches: list[dict[str, Any]]) -> None:
        """Keep what the watchlist is compared with fetched, so that a page finds it in memory and asks
        the source for nothing: every peer named, each sector fund chosen or last matched, the market's.
        Only what has no history of its own (``reference_bars``), and nothing where all of it is of
        today: the market loop asks on every round."""
        wanted = [*around.MARKET_ETFS]
        for watch in watches:
            chosen = (watch.get("sector_etf") or "").strip().upper()
            themed = (watch.get("theme_etf") or "").strip().upper()
            wanted += [*(watch.get("peers") or []), chosen or self._sector.get(watch["symbol"], ""), themed]
        own, today = {watch["symbol"] for watch in watches} | {BENCHMARK}, market_day().isoformat()
        await self._warm_reference(
            [
                symbol
                for symbol in dict.fromkeys(wanted)
                if symbol and symbol not in own and self._daily(symbol)[0] != today
            ]
        )

    async def reference_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """The day's price of each symbol, for setting one move beside the others: what the stream
        pushed where the symbol is watched, else one request for the rest, kept for a minute."""
        provider, moment = self.market, time.monotonic()
        if provider is None:
            return {}
        known = {symbol: quote for symbol in symbols if (quote := self._quotes.get(symbol))}
        rest = sorted(set(symbols) - known.keys())
        fetched_at, held = self._reference_quotes
        if rest and (
            moment - fetched_at > self.policy()["reference_quote_seconds"] or not set(rest) <= held.keys()
        ):
            try:
                held = await provider.quotes(rest)
            except SourceError as error:
                if provider is not self.market:
                    return {}  # the source was changed meanwhile: neither its prices nor its failure count
                self._note("reference", error)
                return known
            if provider is not self.market:
                return {}
            self._reference_quotes = (time.monotonic(), held)
        return known | {symbol: held[symbol] for symbol in rest if symbol in held}

    async def setting(
        self, watch: dict[str, Any], profile: dict[str, Any] | None, *, live: bool = False
    ) -> dict[str, Any] | None:
        """What is going on around a stock (``analytics/peers.py``): how it stands beside the peers
        the reader named and beside its sector's ETF, how the last day's move compares with theirs,
        and the market they all trade in. ``live`` sets today's move beside today's; otherwise it is
        the last finished session's, so that a page view asks the source for no prices."""
        if self.history is None:
            return None
        # With daily history alone we can compare finished sessions, never today's quotes.
        live = live and self.market is not None
        symbol, peers = watch["symbol"], list(watch.get("peers") or [])
        chosen = (watch.get("sector_etf") or "").strip().upper()
        etf = chosen or around.sector_etf((profile or {}).get("sic"))
        if etf in (symbol, BENCHMARK):
            etf = None  # nothing is read beside itself, and the benchmark already has its place
        self._sector[symbol] = etf or ""
        # The theme fund has no rule to fall back on: the reader names it, or the agent finds it.
        theme = (watch.get("theme_etf") or "").strip().upper() or None
        if theme in (symbol, BENCHMARK, etf):
            theme = None
        beside = [*peers, *([etf] if etf else []), *([theme] if theme else [])]
        kept = await self._finished([symbol, *beside, *around.MARKET_ETFS])
        bars = {name: series for name, (_, series) in kept.items() if series}
        own = bars.get(symbol) or []
        view = around.group(
            own,
            {peer: bars[peer] for peer in peers if peer in bars},
            asked=peers,
            sector=(etf, bars[etf]) if etf and etf in bars else None,
            sector_by=comparison_source(watch, "sector_etf") if chosen else "rule",
            theme=(theme, bars[theme]) if theme and theme in bars else None,
            theme_by=comparison_source(watch, "theme_etf"),
            minimum=self.policy()["peer_min_count"],
        )
        if view and view["peers"]:
            view["peers"]["chosen_by"] = comparison_source(watch, "peers")
            if view["peers"]["chosen_by"] == "agent":
                found = ((watch.get("comparison") or {}).get("peers") or {}).get("evidence") or []
                view["peers"]["kinds"] = {item["symbol"]: item["kind"] for item in found if item.get("kind")}
        market = around.backdrop({name: bars[name] for name in around.MARKET_ETFS if name in bars})
        if view is None and market is None:
            return None
        moves: dict[str, float | None]
        if live:
            # Today's move beside today's. A price last read on another day - a peer that has not
            # traded, a stream that fell silent - carries that day's move, and is left out as a
            # series with no bar on the day is.
            quotes = await self.reference_quotes([symbol, *beside])
            read_on = {name: _quoted_on(quotes.get(name)) for name in (symbol, *beside)}
            as_of = read_on[symbol]
            moves = {
                name: (quotes.get(name) or {}).get("change_pct") if as_of and read_on[name] == as_of else None
                for name in (symbol, *beside)
            }
        else:
            # The stock's last finished session beside the same session of the others: one that
            # did not trade that day, or the day before, has no move to set beside it.
            as_of, before = (own[-1][0], own[-2][0]) if len(own) > 1 else (None, None)
            moves = {
                name: around.last_move(bars.get(name) or [], as_of, before) if as_of and before else None
                for name in (symbol, *beside)
            }
        day = around.shared_move(
            moves[symbol],
            moves.get(etf) if etf else None,
            [moves[peer] for peer in peers],
            theme_pct=moves.get(theme) if theme else None,
            shared_size=self.policy()["peer_move_ratio"],
            minimum=self.policy()["peer_min_count"],
        )
        return {
            **(view or {"as_of": None, "peers": None, "sector": None, "theme": None}),
            # Named or matched, and not read: no bars at all, or none on the stock's last session.
            "sector_missing": etf if etf and len(own) > 1 and not (view or {}).get("sector") else None,
            "theme_missing": theme if theme and len(own) > 1 and not (view or {}).get("theme") else None,
            # Sessions of the stock's own history: one listed lately has too few for half a year's figures.
            "sessions": len(own),
            "day": day and {"as_of": as_of, "live": live, **day},
            "market": market,
            # The last session the market finished, by the benchmark's bars: what the stock's own
            # last session (``as_of``) is held against by whoever has to know that it is the latest.
            "last_session": bars[BENCHMARK][-1][0] if bars.get(BENCHMARK) else None,
            # The market day the stock's bars and the benchmark's were fetched on, the earlier of the two.
            "fetched": min(kept[name][0] for name in (symbol, BENCHMARK)) or None,
        }

    @staticmethod
    def current(setting: dict[str, Any] | None) -> bool:
        """Whether what goes on around a stock is read as how things stand: the stock's bars and the
        market's were fetched today, the stock's last finished session is the market's, and that
        session is near enough to today to be the last (``peers.fresh``). Where the stock sat a
        session out, or the source has not answered today, the figures are of an older day: fit to
        be shown with their date, not to answer a question put today."""
        if not setting or not setting["as_of"] or setting["as_of"] != setting["last_session"]:
            return False
        today = market_day()
        return setting["fetched"] == today.isoformat() and around.fresh(setting["as_of"], today)

    async def around(self, watch: dict[str, Any]) -> dict[str, Any] | None:
        """``setting`` for whoever has the watchlist row alone: the company's SIC code, which says
        which sector it is read beside, is looked up first."""
        company = await self.company(watch["symbol"], watch.get("cik"))
        return await self.setting(watch, company["profile"] if company else None)

    def sparkline(self, symbol: str, sessions: int = 60) -> list[float]:
        bars = self._daily_view(symbol)
        return [bar[4] for bar in bars[-sessions:]]

    async def chart_bars(
        self, symbol: str, interval: str, extended: bool = False, fresh_after: float | None = None
    ) -> list[list[Any]]:
        """Bars at any chart interval. Daily and weekly come from the stored history; the rest on demand.

        ``fresh_after`` (epoch seconds) asks for bars read from the source after that moment: a page
        checking a bar whose time is over. Pages asking at once share one request."""
        if interval == "1d":
            return await self.bars(symbol)
        if interval == "1w":
            return weekly_bars(await self.bars(symbol))
        provider = self.chart_source(interval)
        if provider is None:
            return []
        if interval == "1mo" and not hasattr(provider, "bars"):
            return aggregate(await self.bars(symbol), lambda day: day[:7] + "-01")
        async with self._chart_reading.setdefault((symbol, interval), asyncio.Lock()):
            if provider is not self.chart_source(interval):
                return []
            rows = await self._chart_rows(symbol, interval, fresh_after)
        if interval == "1mo":
            return rows
        if not extended:
            return regular_session(rows, INTRADAY[interval][0])
        night = await self._night_chart_bars(symbol, interval)
        return with_night(rows, night) if provider is self.intraday else []

    async def _chart_rows(self, symbol: str, interval: str, fresh_after: float | None) -> list[list[Any]]:
        """The selected history, read again when too old or the feed changes."""
        provider = self.chart_source(interval)
        if provider is None:
            return []
        self._check_series()
        product = getattr(provider, "series_tag", "")
        fetched_at, rows = self._charts.get((symbol, interval), (0.0, []))
        # The consolidated feed carries the exchanges' share of the night too: read as often then.
        trading = is_market_open() or night_began() is not None
        max_age = CHART_TTL_OPEN if trading and interval != "1mo" else CHART_TTL_CLOSED
        stale = fresh_after is not None and self._chart_read_at.get((symbol, interval), 0.0) < fresh_after
        if not fetched_at or time.monotonic() - fetched_at > max_age or stale:
            start: date | datetime = (
                MONTHLY_SINCE
                if interval == "1mo"
                else utcnow() - timedelta(days=self.policy()[f"chart_{interval}_days"])
            )
            if rows and interval != "1mo":
                # Already loaded: only the newest bars, from the one before the newest on - a late trade
                # can still change a bar for half a minute after it is over.
                start = datetime.fromtimestamp(rows[-min(2, len(rows))][0], UTC)
            try:
                fresh = (await provider.bars([symbol], start, interval)).get(symbol) or []
                if provider is not self.chart_source(interval):
                    return []
                if rows and getattr(provider, "series_tag", "") != product:
                    # The tail came from another product. Read its whole chart.
                    self._check_series()
                    return await self._chart_rows(symbol, interval, fresh_after)
            except SourceError as error:
                if provider is not self.chart_source(interval):
                    return []
                self._note(f"chart:{symbol}", error)  # keep showing what we had
                if getattr(provider, "series_tag", "") != product:
                    self._check_series()
                    return []
            else:
                self._check_series()
                self._note(f"chart:{symbol}", None)
                if fresh:
                    rows = [*(bar for bar in rows if bar[0] < fresh[0][0]), *fresh]
            while len(self._charts) >= self.chart_series_kept:
                self._chart_read_at.pop(evicted := next(iter(self._charts)), None)
                self._charts.pop(evicted)
            self._charts[symbol, interval] = (time.monotonic(), rows)
            self._chart_read_at[symbol, interval] = time.time()
        return rows

    async def _night_chart_bars(self, symbol: str, interval: str) -> list[list[Any]]:
        """The night venue's bars of a chart interval, where the market source has them
        (``night_bars``): kept like the chart's own, and read again as often while a night is on
        as the day's are while the session is. A source that cannot give them gives the chart no
        night of its own, and is not asked again for an hour (``night_bars_refused``)."""
        read = getattr(self.intraday, "night_bars", None)
        if read is None or time.monotonic() < self._night_bars_retry_at:
            return []
        key = (symbol, f"{interval}:night")
        fetched_at, rows = self._charts.get(key, (0.0, []))
        max_age = CHART_TTL_OPEN if night_began() is not None else CHART_TTL_CLOSED
        if not fetched_at or time.monotonic() - fetched_at > max_age:
            start = (
                datetime.fromtimestamp(rows[-1][0], UTC)
                if rows
                else utcnow() - timedelta(days=self.policy()[f"chart_{interval}_days"])
            )
            provider = self.intraday
            try:
                fresh = (await read([symbol], start, interval)).get(symbol) or []
            except SourceError as error:
                if provider is self.intraday:
                    self._note("night_chart", error)
                    self._night_bars_retry_at = time.monotonic() + NIGHT_BARS_RETRY_SECONDS
                return rows
            if provider is not self.intraday:
                return []
            self._note("night_chart", None)
            if fresh:
                rows = [*(bar for bar in rows if bar[0] < fresh[0][0]), *fresh]
            while len(self._charts) >= self.chart_series_kept:
                self._charts.pop(next(iter(self._charts)))
            self._charts[key] = (time.monotonic(), rows)
        return rows

    # --- the reader's own account -----------------------------------------------------

    async def refresh_portfolio(self) -> None:
        """Balances and positions of the brokerage account, if its credentials can read one, and the
        orders working in it where its broker lists them."""
        provider = self.broker  # one account for the whole refresh: the keys may change while we wait
        if provider is None:
            return
        try:
            account, positions = await self.read_positions(provider)
        except SourceError as error:
            if provider is not self.broker:
                return  # an answer about the previous account says nothing about this one
            if error.status in (401, 403, 404):  # credentials that open no account: none is shown
                self.account, self.holdings, self.option_holdings, self.working = None, {}, {}, None
            self._note("account", error)  # anything else is a hiccup: the last picture stays
            return
        adopted = self.holdings
        try:
            community.observe(self._store, provider.name, account, positions, market_day().isoformat())
        except Exception:
            # Optional history must never prevent an account refresh or affect order handling.
            log.warning("Unable to save local portfolio history")
        working = None
        if listed := getattr(provider, "open_orders", None):
            try:
                working = await listed("")
            except Exception:  # only ever shown: a list that cannot be read is a list not known
                log.debug("the account's working orders could not be read", exc_info=True)
        if provider is self.broker and self.holdings is adopted:
            self.working = working
            self.working_as_of = self.account_as_of if working is not None else None

    async def read_positions(self, provider: Brokerage) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Serialize complete position observations, and publish before waiting on any other I/O."""
        async with self._reading_positions:
            account = await provider.account()
            positions = await provider.positions()
            if (
                not isinstance(account, dict)
                or not account.get("id")
                or not isinstance(account.get("paper"), bool)
                or not isinstance(positions, list)
                or any(
                    not isinstance(p, dict) or not p.get("symbol") or finite(p.get("shares")) is None
                    for p in positions
                )
            ):
                raise SourceError(provider.label, wording.say("账户或持仓读数不完整。"))
            if not self.adopt(provider, account, positions):
                raise SourceError(provider.label, wording.say("账户读取期间券商已更换。"))
            return account, positions

    def adopt(self, provider: Brokerage, account: dict[str, Any], positions: list[dict[str, Any]]) -> bool:
        """Publish one picture of the account: who it is, its balances and its positions together.

        Refused when the broker changed while the picture was being fetched, so one account's
        balances can never sit next to another account's positions.
        """
        if provider is not self.broker:
            return False
        if not self.account or (account["id"], account["paper"]) != (
            self.account["id"],
            self.account["paper"],
        ):
            self._forget_fills()
            self.working = self.working_as_of = None
        self._note("account", None)
        longs = {p["symbol"] for p in positions if float(p["shares"]) > 0}
        alerts = self._store.observe_equities(account["id"], account["paper"], longs)
        if self.on_exit_alert:
            for alert in alerts:
                self.on_exit_alert(alert)
        account = account | {"broker": provider.label}  # whose account this is, in the reader's words
        self.account_as_of = iso(utcnow())
        self.account, self.holdings = account, {position["symbol"]: position for position in positions}
        # The options the account holds, where its broker lists them: protection already bought counts.
        self.option_holdings = {}
        for row in getattr(provider, "held_options", list)():
            self.option_holdings.setdefault(row["underlying"], []).append(row)
        for symbol in self.holdings:
            self.check_units(symbol, self.quote(symbol))
        self._fills_current = False  # a new picture of the account: something may have been traded
        moment = time.monotonic()
        for symbol in self.holdings:  # the broker's picture is a moment old; prices pushed since are newer
            if moment - self._streamed.get(symbol, -STREAMED_SECONDS) < STREAMED_SECONDS:
                self._mark(symbol)
        return True

    def _forget_fills(self) -> None:
        self._execution_ends: dict[str, dict] = {}
        self._fills: list[dict[str, Any]] = []  # the account's executions, newest first
        self._fills_current = False
        self._reading_fills = asyncio.Lock()
        self.errors.pop("fills", None)

    async def execution_ends(self, orders: list[dict], verify: bool) -> None:
        """Only the monthly report can read these terminal quantities. Never settle a desk receipt."""
        provider, known = self.broker, self._execution_ends
        lookup = getattr(provider, "find_order", None)
        if not lookup or self.account_mode != "live":
            return
        checks = 12 if verify else 0
        deadline = time.monotonic() + 5
        for row in orders:
            key, request = row["client_order_id"], row["request"]
            if not key or row["status"] != "submitted" or not row["broker_order_id"]:
                continue
            if known is not self._execution_ends or provider is not self.broker:
                return
            if key in known:
                row.update(known[key])
                continue
            remaining = deadline - time.monotonic()
            if not checks or remaining <= 0:
                continue
            checks -= 1
            try:
                found = await asyncio.wait_for(lookup(key), remaining)
                if known is not self._execution_ends or provider is not self.broker:
                    return
                if not isinstance(found, dict) or found.get("status") not in (
                    "filled",
                    "expired",
                    "canceled",
                    "rejected",
                    "replaced",
                ):
                    continue
                qty, filled = finite(request.get("qty")), finite(found.get("filled"))
                if (
                    found.get("id") != row["broker_order_id"]
                    or found.get("client_order_id") != key
                    or found.get("symbol") != row["symbol"]
                    or found.get("side") != request.get("side")
                    or not qty
                    or qty != finite(found.get("shares"))
                    or filled is None
                    or not 0 <= filled <= qty
                    or (found["status"] == "filled" and filled != qty)
                ):
                    continue
                at = iso(parse_iso(found["filled_at"])) if found.get("filled_at") else None
                known[key] = dict(terminal=found["status"], executed=filled, filled_at=at)
                row.update(known[key])
                if len(known) > 1000:
                    known.pop(next(iter(known)))
            except (SourceError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
                continue

    async def fills(self, symbol: str = "") -> list[dict[str, Any]]:
        """What the account bought and sold of one stock (no symbol: of every stock), oldest first.

        Some brokers list executions in order. Others list recent orders, whose individual
        executions may change even when the newest order did not. Replace the entire window
        for the latter. A failed read preserves the same account's last picture.
        """
        provider = self.broker
        if self.account is None or not hasattr(provider, "fills"):
            return []
        reading = self._reading_fills
        async with reading:
            if reading is not self._reading_fills or self.account is None:
                return []
            if not self._fills_current:
                await self._read_fills(provider)
            if reading is not self._reading_fills or self.account is None:
                return []
            return [fill for fill in reversed(self._fills) if symbol in ("", fill["symbol"])]

    async def _read_fills(self, provider: Any) -> None:
        reading, account = self._reading_fills, self.account
        snapshot = getattr(provider, "fills_snapshot", False)
        after = self._fills[0]["id"] if self._fills and not snapshot else ""
        try:
            newest = await provider.fills(after, FILL_PAGES)
        except SourceError as error:
            if reading is self._reading_fills and self.account:
                unread = wording.say("读不到账户的成交记录，图上的买卖点可能不全：{error}", error=error)
                self._store.track_error(self.errors, "fills", unread)
        else:
            if reading is not self._reading_fills or not self.account:
                return
            if snapshot:
                self._fills = newest
            else:
                known = {fill["id"] for fill in self._fills}
                self._fills = [fill for fill in newest if fill["id"] not in known] + self._fills
            self._fills_current = account is self.account
            self._note("fills", None)

    def position(self, watch: dict[str, Any], price: float | None) -> dict[str, Any] | None:
        """The reader's stake: what the brokerage account holds, or else what they typed in."""
        if self.account is not None:
            held = self.holdings.get(watch["symbol"])
            if held is None:
                return None
            gain = held["unrealised_pct"]
            return {
                "shares": held["shares"],
                "cost_basis": held["cost_basis"],
                "unrealised_pct": None if gain is None else round(gain, 1),
                "market_value": held["market_value"],
                "source": "broker",
            }
        if not (watch.get("shares") and watch.get("cost_basis")):
            return None
        return {
            "shares": watch["shares"],
            "cost_basis": watch["cost_basis"],
            "unrealised_pct": round((price / watch["cost_basis"] - 1) * 100, 1) if price else None,
            "market_value": round(price * watch["shares"], 2) if price else None,
            "source": "manual",
        }

    # --- options ----------------------------------------------------------------------

    def options_stale(self, symbol: str) -> bool:
        """Whether the option picture is due for a refresh by the market loop."""
        max_age = (
            self.policy()["options_ttl"] if is_market_open() else None
        )  # outside the session any copy will do
        # The chain itself is kept in memory only: after a restart it is read once more, whatever the hour.
        if self.chain(symbol) is None:
            return True
        return self._store.cache_get(self._options_key(symbol), max_age) is None

    def sector_fund(self, symbol: str) -> str:
        """The sector fund the stock was last read beside (``setting``): what it is taken to move
        with where the account's stress groups its holdings. "" where it was read beside none."""
        return self._sector.get(symbol, "")

    def chain(self, symbol: str) -> dict[str, Any] | None:
        """The stock's option chain as last read (``contracts``) and when (``at``); None before any read."""
        return self._chains.get(symbol) if self._chain_feed == self._option_feed() else None

    def options_held(self, symbol: str, rows: list[dict] | None = None) -> list[dict[str, Any]]:
        """The stock's options the account holds, each with what the chain as last read says of its
        contract: its bid and ask, how many shares one contract delivers, whether it is a standard
        contract of a hundred shares, and its style. A contract the chain did not list, or a market
        source that does not say, leaves those None: unknown, never taken to be standard."""
        for_analysis = rows is not None
        if rows is None:
            rows = (self.chain(symbol) or {}).get("contracts", [])
        listed = {row["symbol"]: row for row in rows}
        held = []
        for row in self.option_holdings.get(symbol, []):
            quoted = listed.get(row["contract"]) or {}
            terms = quoted.get("plan_quote") or {}
            sensitivity = {}
            if for_analysis:
                sensitivity = {k: quoted.get(k) for k in ("delta", "gamma", "theta", "vega", "iv")}
                delta, qty = finite(quoted.get("delta")), finite(row.get("contracts"))
                sensitivity.update(
                    quote_at=terms.get("quote_at"),
                    feed=terms.get("quote_feed"),
                    delta_shares=round(100 * qty * delta, 2)
                    if terms.get("standard") is True and delta is not None and qty is not None
                    else None,
                )
            held.append(
                row
                | sensitivity
                | {side: quoted.get(side) for side in ("bid", "ask")}
                | {key: terms.get(key) for key in ("deliverable_shares", "standard", "style")}
            )
        return held

    async def options_view(
        self, symbol: str, spot: float | None, realised_vol_pct: float | None, *, fresh: bool = False
    ) -> dict[str, Any] | None:
        market, provider = self.market, self.options_provider
        series = self._history
        if provider is None or not spot or not hasattr(provider, "option_chain"):
            return None
        key = self._options_key(symbol)
        # Outside the session the chain cannot change, so whatever we last computed stays valid.
        # An untested key cannot inherit another subscription's OPRA cache.
        cached = None
        if getattr(provider, "options_verified", True):
            cached = self._store.cache_get(key, self.policy()["options_ttl"] if is_market_open() else None)
        if cached is not None and not (fresh and (is_market_open() or self.chain(symbol) is None)):
            return cached or None
        try:
            policy = self.policy()
            if getattr(provider, "chain_windows", False):  # it reads the window this policy asks for
                today = market_day()
                width = policy["option_chain_strike_pct"] / 100
                chain = await provider.option_chain(
                    symbol,
                    spot,
                    expiries=(today + timedelta(days=1), today + timedelta(days=policy["option_chain_days"])),
                    strikes=(spot * (1 - width), spot * (1 + width)),
                )
            else:
                chain = await provider.option_chain(symbol, spot)
        except SourceError as error:
            if provider is self.options_provider and market is self.market and series is self._history:
                self._note(f"options:{symbol}", error)
                if getattr(provider, "options_verified", True):
                    return self._store.cache_get(self._options_key(symbol)) or None
            return None
        if provider is not self.options_provider or market is not self.market or series is not self._history:
            return None
        self._note(f"options:{symbol}", None)
        feed = provider.feeds.get("options", "")
        identity = self._option_feed()
        if self._chain_feed != identity:
            self._chains.clear()
            self._chain_feed = identity
        self._chains[symbol] = {"at": iso(utcnow()), "contracts": chain, "feed": feed}
        if provider is not market:
            self._chains[symbol]["research_only"] = True
        # A provider may have selected a permitted feed only after its first answer.
        key = self._options_key(symbol)
        history = [row["atm_iv"] for row in self._store.options_history(symbol, source=identity)]
        metrics = options_metrics(
            chain,
            spot,
            market_day(),
            realised_vol_pct=realised_vol_pct,
            iv_history=history,
            policy=self.policy(),
        )
        if metrics:
            metrics["feed"] = provider.feeds.get("options", "")
            if self.data_mode == "live":  # only daily summaries from this specific option product
                self._store.save_options_day(
                    symbol, market_day().isoformat(), history_row(metrics), source=identity
                )
        self._store.cache_put(key, metrics or {})  # an empty dict records "no listed options"
        return metrics

    async def working_options_for_analysis(self, symbol: str) -> list[dict] | None:
        broker = self.broker
        read = getattr(broker, "open_option_orders", None)
        if not read or self.account is None:
            return None
        try:
            async with asyncio.timeout(15):
                orders = await read(symbol)
        except (SourceError, TimeoutError):
            return None
        if broker is not self.broker:
            return None
        return [
            {k: r.get(k) for k in ("contracts", "filled", "limit_price", "status", "legs")} for r in orders
        ]

    async def analysis_options(
        self, symbol: str, snapshot: dict[str, Any], *, max_order_pct: float | None
    ) -> tuple[dict, dict, dict, list[dict]]:
        """One research-only broad read. No filtered row ever goes back into the desk or IV history."""
        stock_source, provider = self.market, self.options_provider
        market = snapshot.get("market") or {}
        spot = finite(market.get("price"))
        read = getattr(provider, "analysis_chain", None)
        near = self.chain(symbol) or {}
        source = getattr(provider, "name", None)
        result: dict = {"complete": False, "scope": "unavailable", "issues": [], "contracts": []}
        if read and spot and spot > 0:
            try:
                async with asyncio.timeout(90):
                    result = await read(symbol, spot)
            except (SourceError, TimeoutError) as error:
                result["issues"] = [
                    "timeout" if isinstance(error, TimeoutError) else f"source_error:{error.status}"
                ]
        else:
            result["issues"] = ["no_price" if not spot else "no_full_chain_source"]
        if self.options_provider is not provider or self.market is not stock_source:
            result = {
                "contracts": [],
                "complete": False,
                "scope": "unavailable",
                "issues": ["source_changed"],
            }
        elif not result["contracts"] and not result["complete"] and near.get("contracts"):
            result = result | {"contracts": near["contracts"], "scope": "cached_near_window"}
        rows = result["contracts"]
        now = utcnow()
        held = self.options_held(symbol, rows)
        shares = (
            finite(snapshot["position"].get("shares"))
            if snapshot.get("position")
            else (0 if self.account is not None else None)
        )
        summary = (
            replacement.compare(
                rows,
                symbol=symbol,
                spot=spot,
                now=now,
                account=self.account,
                shares=shares,
                max_order_pct=max_order_pct,
                policy=self.policy(),
            )
            if spot and spot > 0
            else {}
        )
        all_qualified = summary.pop("all_qualified", {})
        # A named-column table keeps every source field, including nullable terms and Greeks, without
        # repeating their names thousands of times. The prefix distinguishes fields in plan_quote.
        packed = []
        for row in rows:
            flat = {k: v for k, v in row.items() if k != "plan_quote"}
            flat.update({f"terms.{k}": v for k, v in (row.get("plan_quote") or {}).items()})
            c = all_qualified.get(row["symbol"])
            if c:
                for key in (
                    "premium_max_loss",
                    "premium_pct_equity",
                    "expiry_breakeven",
                    "time_value",
                    "delta_shares",
                    "local_leverage",
                    "shares_plus_call_pct_equity",
                    "after_replacing_100_pct_equity",
                ):
                    flat[f"replacement.{key}"] = c[key]
            packed.append(flat)
        columns = sorted({key for row in packed for key in row})
        expires = sorted({row["expiry"] for row in rows})
        receipt = {k: v for k, v in result.items() if k != "contracts"} | {
            "source": source,
            "feed": (provider.feeds if provider else {}).get("options"),
            "read_at": near.get("at") if result["scope"] == "cached_near_window" else iso(now),
            "contracts_read": len(rows),
            "fields_present": {
                k: sum(r.get(k) is not None for r in rows)
                for k in ("bid", "ask", "iv", "delta", "gamma", "theta", "vega", "volume", "open_interest")
            },
            "two_sided_quotes": sum(0 < (r.get("bid") or 0) <= (r.get("ask") or 0) for r in rows),
            "quote_timestamps": sum(bool((r.get("plan_quote") or {}).get("quote_at")) for r in rows),
            "expiry_count": len(expires),
            "first_expiry": expires[0] if expires else None,
            "last_expiry": expires[-1] if expires else None,
        }
        summary = {"candidates": [], **summary, "coverage": receipt, "spot_as_of": market.get("as_of")}
        if not result["complete"] and not summary["candidates"]:
            summary["status"] = "incomplete"
        return (
            receipt | {"columns": columns, "rows": [[r.get(k) for k in columns] for r in packed]},
            summary,
            all_qualified,
            held,
        )

    async def contracts(
        self, symbol: str, spot: float, *, expiries: tuple[date, date], strikes: tuple[float, float]
    ) -> dict[str, Any]:
        """One window of a stock's option chain, read from the market source now for whoever asked to
        look at it, with the feed it came from. It is kept nowhere: the chain the analyses read stays
        as it was."""
        market, provider = self.market, self.options_provider
        if market is None:
            raise SourceError("market", wording.say("未配置行情源"))
        if provider is None:
            if self._follow_options:
                raise SourceError(market.name, wording.say("{source} 不提供期权链", source=market.label))
            raise SourceError("options", wording.say("请在设置中选择并接入期权研究数据源。"))
        if not hasattr(provider, "option_chain"):
            raise SourceError(provider.name, wording.say("{source} 不提供期权链", source=provider.label))
        listed = await provider.option_chain(symbol, spot, expiries=expiries, strikes=strikes)
        if provider is not self.options_provider or market is not self.market:
            raise SourceError(provider.name, wording.say("行情来源刚刚变更，请重新读取。"), 409)
        return {"at": iso(utcnow()), "contracts": listed, "feed": provider.feeds.get("options", "")}

    # --- company ----------------------------------------------------------------------

    async def fundamentals(self, cik: str | None) -> dict[str, Any]:
        if not cik:
            return {
                "available": False,
                "reason": wording.say("没有 SEC 财务数据（ETF、基金或未在 SEC 注册的证券）"),
            }
        key = f"fundamentals:2:{cik}"  # 2: with the quarter-by-quarter trends
        cached = self._store.cache_get(key, self.policy()["fundamentals_ttl"])
        if cached is None:
            try:
                cached = fundamental_metrics.extract(
                    await self._sec.facts(cik), trend_quarters=self.policy()["financial_trend_quarters"]
                )
            except SourceError as error:
                if error.status != 404:
                    self._note("fundamentals", error)
                    return self._store.cache_get(key) or {
                        "available": False,
                        "reason": wording.say("暂时无法从 SEC 获取财务数据"),
                    }
                cached = {
                    "available": False,
                    "fund": True,
                    "reason": wording.say("SEC 没有这只证券的财务报表（通常是 ETF 或基金）"),
                }
            self._note("fundamentals", None)
            self._store.cache_put(key, cached)
        return cached

    async def company(self, symbol: str, cik: str | None) -> dict[str, Any] | None:
        if not cik:
            return None
        try:
            return await self._sec.company(symbol, cik, utcnow() - timedelta(days=2))
        except SourceError as error:
            self._note("sec", error)
            return None

    async def earnings_calendar(self, symbol: str, last: str | None = None) -> dict[str, Any] | None:
        """The days the connected calendars list the company's coming results on, with whose listing
        it is: ``{source, dates}``, as ``earnings_outlook`` reads it. Every calendar is asked, and
        what they say of the next day still to come after ``last`` (the day of the latest results on
        file) is put together (``_calendars_together``); where none lists one, the first that answered
        at all. None where no calendar is connected, prices are simulated, or none has
        answered and nothing was kept."""
        if self.data_mode == "simulated":
            return None
        today = market_day()
        answered = []
        selected = self.calendar_sources
        for source in selected:
            if not getattr(source, "connected", True):
                continue
            if (listed := await self._calendar_listing(source, symbol, today)) is not None:
                answered.append(listed)
            if selected is not self.calendar_sources:
                return None
        return _calendars_together(answered, today, last)

    async def _calendar_listing(
        self, source: EarningsCalendar, symbol: str, today: date
    ) -> dict[str, Any] | None:
        """One calendar's listing for a company, read twice a day; what was kept is given again while
        it does not answer, since a day already past is never read."""
        key = f"earnings_calendar:1:{source.name}:{symbol}"
        cached = self._store.cache_get(key, CALENDAR_TTL)
        if cached is not None or time.monotonic() < self._calendar_retry_at.get(source.name, 0.0):
            return cached if cached is not None else self._store.cache_get(key)
        try:
            listed = await source.earnings_dates([symbol], today, today + CALENDAR_AHEAD)
        except SourceError as error:
            if source not in self.calendar_sources:
                return None
            self._note(f"earnings_calendar:{source.name}", error)
            self._calendar_retry_at[source.name] = time.monotonic() + CALENDAR_RETRY_SECONDS
            return self._store.cache_get(key)
        if source not in self.calendar_sources:
            return None
        self._note(f"earnings_calendar:{source.name}", None)
        cached = {"source": source.label, "dates": listed.get(symbol) or []}
        self._store.cache_put(key, cached)
        return cached

    async def product(
        self, watch: dict[str, Any], profile: dict[str, Any] | None, fundamentals: dict[str, Any]
    ) -> dict[str, Any] | None:
        """What a fund or a trust is, as it files: ``{kind, name, report | trust, filed}``, for
        ``analytics.funds.holdability``. None for a company, and for what the SEC has nothing of.

        Which it is, is the SEC's to say and never the ticker's or the name's. A commodity or crypto
        trust reports the way a company does under an industry code of its own, and its facts say
        whether it holds the thing or contracts on it. A registered fund reports no such facts and
        files a portfolio report instead: found under its registrant where that is one fund, under
        its series where the SEC lists the ticker as a share class of one. A symbol with a
        registrant on file is looked for in the list of fund tickers only where that registrant
        files no statements, and only as that registrant's: the two lists share a few tickers.

        Read once a week: a portfolio report comes four times a year."""
        symbol, cik = watch["symbol"], watch.get("cik")
        registered = bool(fundamentals.get("fund"))
        entrusted = str((profile or {}).get("sic") or "") in fund_metrics.TRUST_SICS
        if cik and not registered and not entrusted:
            return None
        key = f"product:1:{symbol}:{cik or ''}"
        cached = self._store.cache_get(key, self.policy()["sec_directory_days"] * 86400)
        if cached is None:
            try:
                cached = await self._product(symbol, cik, registered) or {}
            except SourceError as error:
                self._note("funds", error)
                return self._store.cache_get(key) or None
            self._note("funds", None)
            self._store.cache_put(key, cached)  # an empty dict records "no fund the SEC knows"
        return cached or None

    async def _product(self, symbol: str, cik: str | None, registered: bool) -> dict[str, Any] | None:
        if cik and not registered:
            facts = await self._sec.facts(cik)
            shared = await self._sec.registrant_tickers(cik) > 1
            held = fund_metrics.trust(facts, shared=shared)
            return held and {"kind": "trust", "name": facts.get("entityName") or "", "trust": held}
        listed = await self._sec.fund_lookup(symbol)
        if cik:
            series = listed["series"] if listed and listed["cik"] == cik else ""
        elif listed:
            series = listed["series"]
        else:
            return None
        found = await self._sec.fund_report(series or cik)
        report = await asyncio.to_thread(fund_metrics.portfolio, found["document"]) if found else None
        if report and report["series"] != series:
            report = None  # another fund of the same registrant: nothing of this one
        # A fund with no report that could be read is still a fund: rated as one whose build is unknown.
        return {
            "kind": "fund",
            "name": (report or {}).get("name") or "",
            "report": report,
            "filed": found["filed"] if found and report else None,
        }

    async def snapshot(
        self, watch: dict[str, Any], *, fresh: bool = False, options: bool = True
    ) -> dict[str, Any]:
        """Everything measurable about one symbol, ready for the UI and the analyst.

        ``options`` False leaves the option market out, and what goes on around the stock with it: a
        chain is the costliest thing to fetch, and a side-by-side look at several stocks does
        without either. ``fresh`` reads the chain anew and sets today's move beside its peers' today.
        """
        sources, revision, broker = self.evidence_sources, self.market_revision, self.broker
        symbol, cik = watch["symbol"], watch.get("cik")
        market, basis = await self._market_reading(symbol)
        price = market["price"] if market else (self.quote(symbol) or {}).get("price")
        chain = annual_volatility(market, prefer="hv20_pct")
        options_view = await self.options_view(symbol, price, chain, fresh=fresh) if options else None
        company = await self.company(symbol, cik)
        fundamentals = await self.fundamentals(cik)
        if (
            company
            and str(company["profile"].get("sic", "")).startswith("6")
            and fundamentals.get("available")
        ):
            # Banks, insurers and REITs: deposits and loans make cash-flow and debt figures meaningless.
            # Nor has a lender stock that turns or a margin over cost of goods: no trends either.
            fundamentals = {
                **fundamentals,
                "financial_sector": True,
                **dict.fromkeys(FINANCIAL_BLANKS),
                "trends": {
                    "available": False,
                    "reason": wording.say("银行、保险和地产信托的报表口径不同，不算库存、收款和毛利率的变化"),
                },
            }
        ratios = fundamental_metrics.valuation(fundamentals, price)
        product = await self.product(watch, company["profile"] if company else None, fundamentals)
        bars = await self.bars(symbol)
        filings = company["signals"] if company else None
        # A known fund or trust has no earnings. A missing SEC profile must not
        # suppress a calendar that identifies the company by its ticker.
        last = ((filings or {}).get("earnings_days") or [None])[0]
        calendar = await self.earnings_calendar(symbol, last) if not product else None
        listed = self.chain(symbol) if options else None
        if options_view and listed and price:
            # What protection costs and what selling a call or a put pays right now, for whoever plans.
            options_view = options_view | {
                "overlay": indicative(
                    listed["contracts"], today=market_day(), spot=price, policy=self.policy()
                )
            }
        picture = {
            "symbol": symbol,
            "name": watch.get("name") or symbol,
            "data_mode": self.data_mode,
            "profile": company["profile"] if company else None,
            "filings": filings,
            "earnings": earnings_outlook(filings, bars, options_view, calendar),
            # The days it parted from the market, for whoever can say what was made public before each.
            "moves": large_moves(bars, await self.bars(BENCHMARK)) if symbol != BENCHMARK else [],
            "position": self.position(watch, price),
            "market": market,
            "quote_basis": basis,
            "options": options_view,
            "fundamentals": fundamentals,
            "valuation": ratios,
            "holdability": fund_metrics.holdability(product, market)
            if product
            else fundamental_metrics.holdability(fundamentals, ratios, market),
            "setting": await self.setting(watch, company["profile"] if company else None, live=fresh)
            if options
            else None,
        }
        if sources != self.evidence_sources or revision != self.market_revision or broker is not self.broker:
            raise SourceChanged()
        return picture


def earnings_outlook(
    filings: dict[str, Any] | None,
    bars: list[list[Any]] | None = None,
    options: dict[str, Any] | None = None,
    calendar: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """When the next results are due. With a ``calendar`` that lists a coming date
    (``Research.earnings_calendar``), that date, when in the day, and whose listing it is
    (``next_scheduled``): a vendor's listing, which may move until the company confirms it.
    Otherwise an estimate from the cadence of the filings past results came out in
    (``next_estimate``), which can be a week or two out. ``days_until`` counts to whichever of the
    two is given, and only one is.

    With ``bars``, what the stock did on the session that answered each of its last results
    (``reactions``); with ``options``, the move the chain prices up to the first expiry after that
    date (``priced``) - for results due after the close, the first expiry after that day, since the
    one of the day itself is over before the market answers. The two are not the same measure - one
    is a single day, the other every day until that expiry - and are set side by side for whoever
    weighs protection or a sale of options."""
    days = (filings or {}).get("earnings_days") or []
    today = market_day()
    scheduled = _scheduled(calendar, today, days[0] if days else None)
    if not days and not scheduled:
        return None
    outlook: dict[str, Any] = {"last": days[0]} if days else {}
    if scheduled:
        due = date.fromisoformat(scheduled["date"])
        outlook["next_scheduled"] = scheduled
    else:
        due = date.fromisoformat(days[0]) + timedelta(days=91)
        while due < today:
            due += timedelta(days=91)
        outlook["next_estimate"] = due.isoformat()
    outlook["days_until"] = (due - today).days
    reported = (filings or {}).get("earnings_at") or []
    if bars and reported and (reactions := earnings_reactions(settled(bars, today), reported)):
        outlook["reactions"] = reactions
    spans = (options or {}).get("expiries") or []
    # Results after the close are answered on the next session: that day's own expiry is over by then.
    first = due + timedelta(days=1) if scheduled and scheduled["session"] == "after_close" else due
    if after := next((span for span in spans if span["expiry"] >= first.isoformat()), None):
        outlook["priced"] = {key: after[key] for key in ("expiry", "days", "move_pct")}
    return outlook


def _scheduled(calendar: dict[str, Any] | None, today: date, last: str | None) -> dict[str, Any] | None:
    """The first day a calendar lists results for that is still to come: not before today, not one
    whose figures the calendar already carries, and not a day the company's results are already on
    file for (``last``, the day its latest results were filed). Where several calendars were put
    together, with the others that list the same day (``also``) and those that list another
    (``elsewhere``)."""
    for row in (calendar or {}).get("dates") or []:
        if row["date"] >= today.isoformat() and not row.get("reported") and (not last or row["date"] > last):
            scheduled = {"date": row["date"], "session": row.get("session"), "source": calendar["source"]}  # type: ignore[index]
            if "confirmed" in row:
                scheduled["confirmed"] = bool(row["confirmed"])
            for more in ("also", "elsewhere"):
                if calendar.get(more):  # type: ignore[union-attr]
                    scheduled[more] = calendar[more]  # type: ignore[index]
            return scheduled
    return None


def _calendars_together(
    listings: list[dict[str, Any]], today: date, last: str | None
) -> dict[str, Any] | None:
    """One listing out of what several calendars say of a company's next results, in the order the
    calendars are asked.

    The day is the first calendar's, unless another says the company itself has set a different
    one: the company's word outranks a vendor's guess. The calendars that list that same day
    stand behind it together (``also``): the day counts as confirmed where any of them says the
    company set it, and the hour is the first one any of them gives. A calendar that lists another
    day is not dropped: it is named with its day (``elsewhere``), since until the company speaks
    nobody can say which is right. Where only one lists a day to come, its listing as it is; where
    none does, the first that answered."""
    listing = [(listed, row) for listed in listings if (row := _scheduled(listed, today, last))]
    if not listing:
        return listings[0] if listings else None
    if len(listing) == 1:
        return listing[0][0]
    coming = [row for _, row in listing]
    lead = next((row for row in coming if row.get("confirmed")), coming[0])
    same = [row for row in coming if row["date"] == lead["date"]]
    day: dict[str, Any] = {
        "date": lead["date"],
        "session": lead["session"] or next((row["session"] for row in same if row["session"]), None),
        "reported": False,
    }
    if any("confirmed" in row for row in same):
        day["confirmed"] = any(row.get("confirmed") for row in same)
    together: dict[str, Any] = {"source": same[0]["source"], "dates": [day]}
    if also := [row["source"] for row in same[1:]]:
        together["also"] = also
    if elsewhere := [
        {"source": row["source"], "date": row["date"]} for row in coming if row["date"] != lead["date"]
    ]:
        together["elsewhere"] = elsewhere
    return together
