"""Invariant 1 of AGENTS.md, held against sequences of actions nobody wrote down.

The order tests in ``test_service.py`` are scenarios somebody thought of. Here Hypothesis makes
the sequences up: the reader previews and clicks, confirms in advance, takes back; prices cross the
plan's lines; the broker accepts, refuses, goes silent, answers 503, fills, cancels; the service
dies in the middle of a request and starts again on the same SQLite file; the plan is written
anew; the keys change. After every action the sentences of invariant 1 named in ``SAID`` are held
against two things only: what the stand-in broker was asked to do, at the instant it was asked,
and what the two tables say afterwards. A check that fails names the sentence it fails.

What the reader confirmed is kept here by hand (``Preview``, ``Advance``) and never read back from
the service: a model that asked the desk what is in service could not catch the desk being wrong.

    uv run pytest tests/test_order_sequences.py                    # as in CI: about a minute
    ORDER_SEQUENCES=deep uv run pytest tests/test_order_sequences.py   # many more, and longer
    uv run pytest tests/test_order_sequences.py --hypothesis-seed=7   # other sequences

A failure prints the shortest sequence Hypothesis could cut it down to, as the calls that make it
(``state = OrderSequences()``, ``state.set_up()``, ...), with a note over each call of what came
of it. Every action runs the checks itself, so those lines replayed as they stand fail the same
way. Saved as ``replay.py`` under ``from test_order_sequences import OrderSequences``:

    PYTHONPATH=tests uv run python replay.py

Two things the reader would do a little later are done for them, so that a sequence does not spend
itself waiting, and are noted in brackets where they happen: a switch they put off goes back on
after the number of actions the action names, and an order of unknown fate is looked into after
``PATIENCE`` actions, in the account it was sent to. What ends every order confirmed in advance
(other keys, a week, a plan with other lines) is kept ``UPHEAVALS_APART`` actions apart. So a
few orders of things are never drawn: two such upheavals back to back, and an order of unknown
fate still waiting long after the reader is back in the account it went to.

No network, no model, no brokerage account, real or paper: prices and the account are the
simulator's (``Broker`` of ``test_service.py``, answering as each action tells it to), the clock
is this module's, and a connection attempted from here is an error.

Of orders in options one is modelled, because it is where the atomic claim of a standing order
does its work: a put bought for the holding, confirmed in advance. Not modelled: any other order
in options, Robinhood's approval, a working order given another price, orders for the hours
around the session, events and their outcomes, the choice of a way for a step, several orders
confirmed in advance together, put spreads, calls sold over the shares, a session that is not
on, a broker's own count of what can be sold, and more than one stock. What is checked is that
nothing goes out that should not, and that the record says what happened: not that an order
which should go does go, nor what the reader is told, nor what becomes of the plan's steps.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeLLM
from hypothesis import HealthCheck, event, settings
from hypothesis import note as hypothesis_note
from hypothesis import strategies as st
from hypothesis.errors import InvalidArgument
from hypothesis.stateful import Bundle, RuleBasedStateMachine, initialize, multiple, precondition, rule
from test_service import NO_OPTIONS, Broker, config, connect, option_held, option_leg, planned, resting

from advisor import util
from advisor.access import Gate
from advisor.engine import Engine
from advisor.sources import SourceError
from advisor.sources.demo import DemoMarket
from advisor.trading import Desk, TradingRefused
from advisor.util import MARKET_TZ, iso, parse_iso

# The sentences of invariant 1 that are checked, word for word as agent-guide/orders.md has them (a test below
# says so): a check that fails quotes the one it fails.
SAID = {
    "confirmed": "An order is confirmed in one of two ways and there is no third",
    "as confirmed": "`Desk.submit` sends what was\n     confirmed",
    "one after another": "confirmed together, sent one after another, the run ending at the first "
    "that does not go through",
    "when due": "`Desk.fire` sends it when `planner.py` reports that step due",
    "standing switch": "It is off unless `trading.standing` is on",
    "sized": "sized at the moment it fires\n     (a sale is a share of what is held then)",
    "claimed once": "claimed atomically so it is sent once",
    "its account": "held to the account id it was given for",
    "out of service": "out of\n     service the instant its step is dealt with by hand, the reader "
    "chooses the other way for its\n     step (below), the keys change, or its date passes",
    "followed": "An order sent in the reader's absence is followed to its end",
    "used up": "The confirmation is used up all the same: it was for one order, sent\n     once, "
    "and nothing brings it back but the reader confirming again",
    "under a put": "where they answer for every share held,\n     nothing is written down and "
    "nothing sent, the claim is given back",
    "no others": "the order confirmed for\n     it goes as one sale of those shares and no others",
    "in reach": "no more than the broker\n     lets be sold, and no more than the shares no put answers "
    "for less those that sell orders\n     at the broker already lay claim to",
    "other keys": "Other keys change none of that: the stock stays blocked under them "
    "(`Desk._unsettled_elsewhere`),\n     and the order is asked after and dismissed only in the "
    "account it was sent to",
    "never worse": "a buy at the ask and a sale at the bid, never worse than the\n   limit confirmed",
    "new plan": "nothing confirmed for a plan outlives it unexamined",
    "switch": "Submitting also\n   requires a dashboard password and the `trading.enabled` "
    "setting, which switches itself off when the\n   brokerage account changes",
    "acted on once": "the confirmation is acted on once, as one task (`Desk._once`) that every "
    "repeat joins or is\n     answered from the record of, and is void if the provider or account "
    "changed",
    "written first": "the order is written to `orders` as `pending` (and flushed to disk) before "
    "the request leaves, and\n     `trading.enabled` is checked again just before that",
    "sent once": "the request is sent once and never retried or redirected",
    "unknown": "only `SourceError.refused` (a 4xx) or `.undelivered` (no connection was made) "
    "means nothing was\n     placed. Everything else - silence, any 5xx, an unreadable answer, an "
    "exception of our own - is\n     `unknown`: a lookup miss proves nothing, it is only ever "
    "looked up again, and it blocks further\n     orders for that stock until it is found or the "
    "reader dismisses it after one more lookup",
}


def said(key: str) -> str:
    return " ".join(SAID[key].split())


def test_the_sentences_checked_here_are_still_what_the_guide_says():
    """Each check quotes its sentence of invariant 1. A sentence that was reworded is one whose
    check wants reading again: this says which."""
    rule = Path(__file__).parent.parent / "agent-guide" / "orders.md"
    guide = " ".join(rule.read_text(encoding="utf-8").split())
    assert [key for key in SAID if said(key) not in guide] == []


SYMBOL = "NVDA"
START = datetime(2026, 11, 16, 16, 0, tzinfo=UTC)  # a Monday, eleven in the morning in New York
ACCOUNTS = ("acct-paper-1", "acct-paper-2")
BASES = (100.0, 104.0)  # the price a plan is written around: the lines of one are none of the other's
# Where the price goes, as a share of what the plan was written around: its lines are at 0.98, 0.94
# and 0.90 (the tranches), 0.85 (the stop) and 1.10 (the target).
PLACES = {
    "over the target": 1.12,
    "where the plan was written": 1.0,
    "under the first tranche": 0.97,
    "under the second tranche": 0.93,
    "under the third tranche": 0.89,
    "under the stop": 0.84,
}
STEPS = ("b1", "b2", "b3", "s1", "t1")
# Every plan here advises a put for the holding, so that one may be confirmed in advance.
PROTECTED = NO_OPTIONS | {"protection": "put", "why": "事件前买保护。"}
PUT_LIMIT = 3.10  # the most the reader will pay for it, a share
UPHEAVALS_APART = 8  # actions between two things that each end every order confirmed in advance
PATIENCE = 3  # actions the reader lets an order of unknown fate be, before they look into it
# How the broker answers a request to place an order. The first two place nothing; of the others
# nobody on this side can say - and "though it arrived" is what the broker alone knows.
ACCEPTED, REFUSED, UNDELIVERED = "accepted", "refused (403)", "no connection"
SILENCE, SILENCE_ARRIVED = "silence", "silence, though it arrived"
FAULT, FAULT_ARRIVED = "a 503", "a 503, though it arrived"
DIES, DIES_ARRIVED = "the service dies", "the service dies, though it arrived"
ANSWERS = (
    ACCEPTED,
    REFUSED,
    UNDELIVERED,
    SILENCE,
    SILENCE_ARRIVED,
    FAULT,
    FAULT_ARRIVED,
    DIES,
    DIES_ARRIVED,
)
NOT_PLACED = (REFUSED, UNDELIVERED)
ENDS = ("filled", "partly filled, then cancelled", "cancelled", "expired")  # of an order at the broker
SENT = ("fired", "filled", "unfilled", "replaced")  # a standing order whose order the broker took


class Clock:
    """The time of day, in the test's hands: always the same hour of a weekday, the session on."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


REAL_CLOCK = util.utcnow
REAL_CONNECT = socket.socket.connect


def ours(name: str) -> bool:
    return name == "advisor" or name.startswith("advisor.") or name in ("conftest", "test_service")


def no_connection(*_: Any, **__: Any) -> None:
    raise AssertionError("a test of the order path tried to open a network connection")


class Book:
    """What the broker holds for one account, whichever keys are used to ask."""

    def __init__(self, account_id: str) -> None:
        self.id, self.paper = account_id, True
        self.shares: dict[str, float] = {SYMBOL: 140.0}
        self.working: list[dict] = []
        self.option_working: list[dict] = []
        self.known: dict[str, dict] = {}  # the orders that arrived, by the id they were sent under
        self.hidden: set[str] = set()  # arrived, and not yet shown to whoever asks after it
        self.puts: list[dict] = []


class Venue:
    """The broker's side of things: the price, the accounts, and how it answers next."""

    def __init__(self, clock: Clock, at_the_door: Callable[[StandIn, dict, str], None]) -> None:
        self.clock, self.at_the_door = clock, at_the_door
        self.price = BASES[0]
        self.books = {account_id: Book(account_id) for account_id in ACCOUNTS}
        self.answers: list[str] = []  # to the next requests, in turn; accepted once they run out
        self.reads_fail = 0  # how many of the next readings of the account fail
        self.calls = 0  # readings of the account so far: whether an action got as far as the broker
        self.taken = 0
        self.pace = self.turns = 0  # which of its calls take a turn longer than the others
        # Each order asked after: under which id, whether it was shown, and in which account.
        self.lookups: list[tuple[str, bool, str]] = []
        self.found: set[str] = set()

    def resting(self) -> list[tuple[Book, dict]]:
        return [
            (book, order) for book in self.books.values() for order in (*book.working, *book.option_working)
        ]

    def end(self, book: Book, order: dict, how: str) -> None:
        """An order resting at the broker is over: filled, or cancelled or expired with or without
        a part of it filled. An order for a put fills whole or not at all, and then the put is held."""
        ended = "filled" if how == "filled" else "expired" if how == "expired" else "canceled"
        if "contracts" in order:
            book.option_working.remove(order)
            filled = order["contracts"] if how == "filled" else 0.0
            if filled:
                book.puts.append(option_held(order["legs"][0]["contract"], filled))
        else:
            book.working.remove(order)
            filled = order["shares"] if how == "filled" else 1.0 if how.startswith("partly") else 0.0
            change = filled if order["side"] == "buy" else -filled
            book.shares[SYMBOL] = max(book.shares.get(SYMBOL, 0.0) + change, 0.0)
        book.known[order["client_order_id"]] |= {"status": ended, "filled": filled}

    def lots(self, book: Book, stop: float) -> float:
        """The puts an account holds that stand in for a stop at that price, in contracts: struck
        no lower, and not expired."""
        today = self.clock.now.astimezone(MARKET_TZ).date().isoformat()
        return sum(put["contracts"] for put in book.puts if put["expiry"] >= today and put["strike"] >= stop)

    def put_ask(self) -> float:
        """What a put is offered at: within the reader's limit while the stock is where the first
        plan was written or higher, and past it once the stock is lower."""
        return 3.00 if self.price >= BASES[0] else 3.40

    async def turn(self) -> None:
        """Every call gives way, as a call over the network does, so that two things under way at
        once do take turns - and some calls for a turn longer (``pace``), so that they do not
        always take them in the same order."""
        self.turns += 1
        for _ in range(1 + (self.pace >> self.turns % 3 & 1)):
            await asyncio.sleep(0)


class StandIn(Broker):
    """``test_service.Broker`` over a ``Book``: one object per set of keys, as an adapter is.

    Every call gives way (``Venue.turn``). A request to place an order is shown to the test before
    it is answered (``Venue.at_the_door``) and answered as the action under way said
    (``Venue.answers``).
    """

    def __init__(self, venue: Venue, book: Book) -> None:
        super().__init__(book.id, book.paper)
        self.venue = venue
        self.behind(book)

    def behind(self, book: Book) -> None:
        """Which account these keys answer for."""
        self.book = book
        self.account_id, self.paper = book.id, book.paper
        self.shares, self.working, self.known = book.shares, book.working, book.known

    async def account(self) -> dict:
        await self.venue.turn()
        self.venue.calls += 1
        if self.venue.reads_fail:
            self.venue.reads_fail -= 1
            raise SourceError("alpaca", "network error (ReadTimeout)")
        return {**await super().account(), "options_level": 3, "options_buying_power": 20_000.0}

    async def positions(self) -> list[dict]:
        await self.venue.turn()
        return await super().positions()

    async def clock(self) -> dict:
        await self.venue.turn()
        return {"open": True, "next_open": None}

    async def quotes(self, symbols: list[str]) -> dict:
        await self.venue.turn()
        quotes = await DemoMarket.quotes(self, symbols)
        at, price = iso(self.venue.clock.now), self.venue.price
        for symbol, quote in quotes.items():
            quote["as_of"] = quote["quote_at"] = at
            if symbol == SYMBOL:
                quote |= {"price": price, "bid": round(price - 0.01, 2), "ask": price}
        return quotes

    def held_options(self) -> list[dict]:
        today = self.venue.clock.now.astimezone(MARKET_TZ).date().isoformat()
        return [put for put in self.book.puts if put["expiry"] >= today]  # one that expired is gone

    async def open_option_orders(self, underlying: str) -> list[dict]:
        await self.venue.turn()
        return [dict(order) for order in self.book.option_working if order["underlying"] == underlying]

    async def option_quotes(self, contracts: list[str]) -> dict:
        await self.venue.turn()
        return {contract: {"bid": 2.90, "ask": self.venue.put_ask()} for contract in contracts}

    async def submit_option_order(self, request: dict) -> dict:
        return await self.submit_order(request)

    async def open_orders(self, symbol: str) -> list[dict]:
        await self.venue.turn()
        return [dict(order) for order in self.working if not symbol or order["symbol"] == symbol]

    async def submit_order(self, request: dict) -> dict:
        await self.venue.turn()
        venue = self.venue
        answer = venue.answers.pop(0) if venue.answers else ACCEPTED
        venue.at_the_door(self, request, answer)
        order_id = None
        if answer == ACCEPTED or answer.endswith("though it arrived"):
            order_id = self.take(request, hidden=answer != ACCEPTED)
        if answer == ACCEPTED:
            return {"id": order_id, "status": "accepted"}
        if answer == REFUSED:
            raise SourceError("alpaca", "insufficient buying power（HTTP 403）", 403)
        if answer == UNDELIVERED:
            raise SourceError("alpaca", "没有连上 Alpaca，订单没有发出", undelivered=True)
        if answer in (SILENCE, SILENCE_ARRIVED):
            raise SourceError("alpaca", "提交后没有收到答复")
        if answer in (FAULT, FAULT_ARRIVED):
            raise SourceError("alpaca", "HTTP 503", 503)
        raise asyncio.CancelledError  # the process is gone before any answer could be read

    def take(self, request: dict, hidden: bool) -> str:
        """The order has arrived. A market order fills at once; any other rests until it ends."""
        book, venue = self.book, self.venue
        venue.taken += 1
        order_id, sent_as = f"order-{venue.taken}", request["client_order_id"]
        shares = float(request["qty"])
        if "legs" in request:
            lying = {"id": order_id, "underlying": SYMBOL, "client_order_id": sent_as, "status": "new"}
            lying |= {"contracts": shares, "filled": 0.0, "limit_price": float(request["limit_price"])}
            book.option_working.append(lying | {"legs": [dict(leg) for leg in request["legs"]]})
            book.known[sent_as] = {"id": order_id, "shares": shares, "status": "accepted", "filled": 0.0}
            if hidden:
                book.hidden.add(sent_as)
            return order_id
        buying, at_once = request["side"] == "buy", request["type"] == "market"
        if at_once:
            held = book.shares.get(SYMBOL, 0.0) + (shares if buying else -shares)
            book.shares[SYMBOL] = max(held, 0.0)
        else:
            limit = float(request["limit_price"])
            lying = resting(order_id, request["side"], request["type"], shares, limit=limit)
            book.working.append(lying | {"client_order_id": sent_as})
        state = {"status": "filled" if at_once else "accepted", "filled": shares if at_once else 0.0}
        book.known[sent_as] = {"id": order_id, "shares": shares} | state
        if hidden:
            book.hidden.add(sent_as)
        return order_id

    async def find_order(self, client_order_id: str) -> dict | None:
        await self.venue.turn()
        shown = None if client_order_id in self.book.hidden else self.book.known.get(client_order_id)
        self.venue.lookups.append((client_order_id, shown is not None, self.book.id))
        if shown is not None:
            self.venue.found.add(client_order_id)
        return dict(shown) if shown else None

    async def cancel_order(self, order_id: str) -> None:
        await self.venue.turn()
        for order in [*self.book.working, *self.book.option_working]:
            if order["id"] == order_id:
                self.venue.end(self.book, order, "cancelled")


@dataclass
class Preview:
    """An order, or the buy orders of a plan, as the reader was shown them: theirs to confirm."""

    token: str
    kind: str  # order | plan
    tickets: list[dict]
    account: str
    keys: int
    clicked: bool = False  # the reader confirmed it
    begun: bool = False  # acting on it got as far as the broker
    over: bool = False  # and that is over: from here on a repeat is answered from the record
    answers: list[str] = field(default_factory=list)  # how each of its requests was answered


@dataclass
class Advance:
    """An order the reader confirmed in advance for one line of the plan."""

    id: int
    step: str
    kind: str  # buy | stop | target; put: one bought for the holding, sent once the session is on
    line: float
    ticket: dict
    account: str
    expires: datetime
    out: str = ""  # why it is out of service, once it is
    sent_as: str = ""  # the id its one request went out under
    answer: str = ""


@dataclass
class Attempt:
    """One request to place an order, as it reached the stand-in broker."""

    sent_as: str
    account: str
    answer: str
    request: dict


def note(text: str) -> None:
    """What came of an action: printed over its call when a failure is reported, and as it happens
    when a sequence is replayed by hand, where Hypothesis takes no notes."""
    try:
        hypothesis_note(text)
    except InvalidArgument:
        print(text)


def seen(what: str) -> None:
    """Counted for ``--hypothesis-show-statistics``, and for the test at the end."""
    TALLY[what] += 1
    try:
        event(what)
    except InvalidArgument:
        pass


def checked(action: Callable[..., Any]) -> Callable[..., Any]:
    """Every action ends with the checks, so that a sequence replayed by hand fails where it failed."""

    @functools.wraps(action)
    def step(self: OrderSequences, *args: Any, **kwargs: Any) -> Any:
        TALLY["actions"] += 1
        self.calm = max(self.calm - 1, 0)
        result = action(self, *args, **kwargs)
        self.as_the_reader_meant()
        self.check()
        return result

    return step


# Accepted as often as not: an order nobody knows the fate of keeps the stock from every further one.
answers = st.lists(st.sampled_from((ACCEPTED,) * 8 + ANSWERS[1:]), max_size=3)
which = st.integers(min_value=0, max_value=5)
strikes = st.sampled_from((200, 200, 50))  # of a put the reader holds: over any stop here, or under every one
orders = st.sampled_from(("buy at a limit", "sell at a limit", "sell at the market"))
clicks = st.sampled_from(("once", "twice at once", "twice in turn"))
TALLY: Counter[str] = Counter()  # what the sequences of this run came to, for the test at the end


class OrderSequences(RuleBasedStateMachine):
    previews = Bundle("previews")

    def __init__(self) -> None:
        super().__init__()
        self.dir = Path(tempfile.mkdtemp(prefix="order-sequences-"))
        self.loop = asyncio.new_event_loop()
        self.clock = Clock()
        for name, module in list(sys.modules.items()):
            if ours(name) and getattr(module, "utcnow", None) is REAL_CLOCK:
                module.utcnow = self.clock  # type: ignore[attr-defined]
        socket.socket.connect = no_connection  # type: ignore[method-assign]
        self.venue = Venue(self.clock, self.at_the_door)
        self.engine: Engine | None = None
        self.base = BASES[0]
        self.lines: dict[str, tuple[str, float]] = {}  # the plan in force: step -> its kind and price
        # What the reader has done, kept by hand.
        self.enabled = self.standing_on = True
        self.keys = 0  # how often the keys were changed
        self.shown: dict[str, Preview] = {}
        self.advances: dict[int, Advance] = {}
        self.attempts: dict[str, Attempt] = {}
        self.open: dict[str, str] = {}  # requests nobody knows the fate of: the id -> its account
        self.patience: dict[str, int] = {}  # and how many more actions the reader leaves each alone
        self.dismissed: set[str] = set()
        self.statuses: dict[int, str] = {}  # each standing order as the table last had it
        self.back_on: dict[str, int] = {}  # switches the reader means to put back on: after how many actions
        # What ends every order confirmed in advance - other keys, a week gone, a plan whose lines
        # have all moved - comes no sooner than this many actions after the last such thing.
        self.calm = 0
        self.broken: list[str] = []
        TALLY["sequences"] += 1

    # --- the service -------------------------------------------------------------------

    def run(self, work: Any) -> Any:
        return self.loop.run_until_complete(work)

    def start(self, first: bool = False) -> None:
        """Start the service on this example's SQLite file: at first, or again."""
        engine = self.engine = Engine(config(self.dir))
        self.run(engine.llm.close())
        fake = FakeLLM()
        engine.llm = engine.newsroom._llm = engine.analyst._llm = engine.dossier._llm = fake
        engine.planner._llm = engine.discussion._llm = fake

        async def offline(*args: Any, **kwargs: Any) -> Any:
            raise SourceError("sec", "offline in tests", 503)

        engine.sec.lookup = engine.sec.company = engine.sec.facts = offline  # type: ignore[method-assign]
        gate = Gate(engine.store)
        self.desk = Desk(engine.store, engine.settings, engine.research, lambda: gate.required)
        engine.planner.execute, engine.planner.ended = self.desk.fire, self.desk.ended
        if first:
            engine.settings.update(
                {"sources": {"google_news": False, "sec_filings": False}, "analysis": {"debounce_seconds": 0}}
            )
            engine.store.add_watch(SYMBOL, "NVIDIA CORP", None)
            gate.set_password("correct horse")
            engine.settings.update({"trading": {"enabled": True, "standing": True, "options": True}})
            engine.settings.update({"plan": {"availability": "anytime"}})
            book = self.venue.books[ACCOUNTS[0]]
        else:
            book = self.adapter.book
        self.adapter = StandIn(self.venue, book)
        connect(engine, self.adapter)
        self.run(self.look())
        self.watch = engine.store.watch(SYMBOL)
        fake.reply = planned(self.base, options=PROTECTED)
        if first:
            self.run(engine.analyst.analyse(self.watch, trigger="manual", news_ids=[]))
            self.lines = self.read_lines()

    def stop(self) -> None:
        if self.engine is not None:
            self.run(self.engine.stop())
            self.engine = None

    def dies(self) -> None:
        """The process is gone: nothing more is written, and what was in memory is lost."""
        engine, self.engine = self.engine, None
        assert engine is not None
        for closing in (engine._jev_http.aclose, engine.pages.close, engine.http.close):
            self.run(closing())
        self.run(engine.connections.robinhood.close())
        engine.store.close()

    async def look(self) -> None:
        """What a market cycle does for the plans: the account, the prices, the lines, and the
        orders sent in the reader's absence."""
        engine = self.engine
        assert engine is not None
        await engine.research.refresh_portfolio()
        await engine.research.refresh_quotes([SYMBOL])
        await engine.planner.watch([SYMBOL])
        await engine.planner.follow()

    def act(self, work: Any, answers: list[str] | None = None, reads_fail: int = 0) -> tuple[str, Any]:
        """Do one thing with the service, the broker answering as told; if the service dies in
        the middle of it, start it again."""
        self.venue.answers, self.venue.reads_fail = list(answers or ()), reads_fail
        try:
            return "done", self.run(work)
        except TradingRefused as refusal:
            return "refused", refusal
        except asyncio.CancelledError:
            self.restart_after_dying()
            return "died", None
        finally:
            self.venue.answers, self.venue.reads_fail = [], 0

    def restart_after_dying(self) -> None:
        TALLY["the service died in the middle of a request"] += 1
        self.dies()
        self.start()

    def as_the_reader_meant(self) -> None:
        """A switch the reader put off for a few actions goes back on once they are over."""
        for what, left in list(self.back_on.items()):
            if left > 1:
                self.back_on[what] = left - 1
                continue
            del self.back_on[what]
            assert self.engine is not None
            self.engine.settings.update({"trading": {what: True}})
            if what == "enabled":
                self.enabled = True
            else:
                self.standing_on = True
            note(f"    (the reader switches {what} back on)")
        self.looked_into()

    def looked_into(self) -> None:
        """An order of unknown fate the reader has let be long enough: by now the broker shows it
        if it arrived, and they open the stock's orders, where it is found - or, if it never
        arrived, say so. Only in the account it was sent to: under other keys it stays as it is,
        until the reader, who is told as much whenever an order is refused for it, has had enough
        and connects that account again."""
        for sent_as in [one for one in self.open if one not in self.venue.found | self.dismissed]:
            self.patience[sent_as] -= 1
            if self.patience[sent_as] > 0 or self.engine is None:
                continue
            if self.open[sent_as] != self.adapter.book.id:
                if self.patience[sent_as] > -PATIENCE or self.open[sent_as] not in self.venue.books:
                    continue
                note(f"    (the reader connects {self.open[sent_as]} again, to look into {sent_as})")
                TALLY["account changes: other keys"] += 1
                self.calm = UPHEAVALS_APART
                self.other_keys(0)
            book = self.adapter.book
            book.hidden.discard(sent_as)
            if sent_as in book.known:
                self.act(self.desk.orders(SYMBOL))
                note(f"    (the broker shows {sent_as}, and the reader opens the orders)")
            elif self.enabled:
                self.dismissing(sent_as)

    def read(self, sql: str, *values: Any) -> list[dict]:
        """The tables as they are on disk, read over a connection of the test's own."""
        with sqlite3.connect(f"file:{self.dir / 'advisor.sqlite3'}?mode=ro", uri=True) as reading:
            reading.row_factory = sqlite3.Row
            return [dict(row) for row in reading.execute(sql, values)]

    def read_lines(self) -> dict[str, tuple[str, float]]:
        assert self.engine is not None
        plan = self.run(self.engine.stock(SYMBOL))["plan"]
        steps = [*plan["entries"], plan["stop"], *plan["targets"]]
        return {step["id"]: (step["kind"], step["price"]) for step in steps if step}

    def reached(self, kind: str, line: float) -> bool:
        """Whether the moment an order was confirmed in advance for has come: the price beyond its
        line - or, for a put, the session on, which here it always is."""
        if kind == "put":
            return True
        return self.venue.price >= line if kind == "target" else self.venue.price <= line

    def left_to_the_stop(self, book: Book, stop: float) -> float:
        """The shares held that no put answers for, for a stop at that price: a hundred shares to
        each contract struck no lower, until it expires."""
        return max(int(book.shares.get(SYMBOL, 0.0)) - 100 * self.venue.lots(book, stop), 0.0)

    @staticmethod
    def spoken_for(book: Book) -> float:
        """The shares that sell orders resting at the broker already lay claim to."""
        return sum(order["shares"] - order["filled"] for order in book.working if order["side"] == "sell")

    def breaks(self, key: str, what: str) -> None:
        self.broken.append(f"{what}\n    agent-guide/orders.md, invariant 1: “{said(key)}”")

    # --- the instant a request reaches the broker --------------------------------------

    def at_the_door(self, adapter: StandIn, request: dict, answer: str) -> None:
        sent_as, book = request["client_order_id"], adapter.book
        if "legs" in request:
            order = f"buy {request['qty']} put at no more than {request['limit_price']}"
        else:
            order = f"{request['side']} {request['qty']} {request['type']} {request.get('limit_price', '')}"
        order = f"{order.strip()} as {sent_as} on {book.id}"
        if sent_as in self.attempts:
            self.breaks("sent once", f"{order}: a request under this id had been sent before")
        on_file = self.read("SELECT * FROM orders WHERE client_order_id = ?", sent_as)
        if not on_file or on_file[0]["status"] != "pending":
            found = on_file[0]["status"] if on_file else "no row at all"
            self.breaks("written first", f"{order}: as the request left, orders had {found} for it")
        elif on_file[0]["account_id"] != book.id or json.loads(on_file[0]["request"]) != request:
            self.breaks("written first", f"{order}: what orders has for it is another order")
        if not self.enabled:
            self.breaks("switch", f"{order}: sent while the reader had orders switched off")
        # Whichever account it went to: the sentence says the stock, and names no account.
        if waiting := [one for one in self.open if one not in self.venue.found | self.dismissed]:
            key = "unknown" if any(self.open[one] == book.id for one in waiting) else "other keys"
            self.breaks(key, f"{order}: sent while nobody knew what became of {waiting}")
        way = "in advance" if sent_as.startswith("advisor-auto-") else "at the moment"
        seen(f"requests for an order confirmed {way}")
        seen(f"requests answered: {answer}")
        if "legs" in request:
            seen("requests for a put confirmed in advance")
        if way == "in advance":
            self.in_advance(adapter, request, answer, order)
        else:
            self.at_the_moment(adapter, request, answer, order)
        self.attempts[sent_as] = Attempt(sent_as, book.id, answer, request)
        if answer not in (ACCEPTED, *NOT_PLACED):
            self.open[sent_as], self.patience[sent_as] = book.id, PATIENCE

    def at_the_moment(self, adapter: StandIn, request: dict, answer: str, order: str) -> None:
        sent_as = request["client_order_id"]
        token, _, number = sent_as.rpartition("-")
        if sent_as in self.shown:
            preview, leg = self.shown[sent_as], 1
        elif token in self.shown and self.shown[token].kind == "plan" and number.isdigit():
            preview, leg = self.shown[token], int(number)
        else:
            return self.breaks("confirmed", f"{order}: nothing the reader was shown has this id")
        if not preview.clicked:
            self.breaks("confirmed", f"{order}: the reader was shown it and had not confirmed it")
        if preview.over:
            self.breaks("acted on once", f"{order}: acting on this confirmation was over already")
        if (preview.keys, preview.account) != (self.keys, adapter.book.id) or adapter is not self.adapter:
            self.breaks("acted on once", f"{order}: confirmed for {preview.account}, before the change")
        if leg != len(preview.answers) + 1 or any(before != ACCEPTED for before in preview.answers):
            self.breaks("one after another", f"{order}: sent after {preview.answers or 'nothing'}")
        if 1 <= leg <= len(preview.tickets):
            ticket = preview.tickets[leg - 1]
            asked = (ticket["side"], ticket["type"], float(ticket["shares"]), ticket.get("limit_price"))
            limit = float(request["limit_price"]) if "limit_price" in request else None
            sent = (request["side"], request["type"], float(request["qty"]), limit)
            more = {"order_class", "stop_loss", "take_profit", "extended_hours"} & set(request)
            if (*asked, ticket["time_in_force"]) != (*sent, request["time_in_force"]) or more:
                self.breaks(
                    "as confirmed", f"{order}: the reader confirmed {asked}, {ticket['time_in_force']}"
                )
        else:
            self.breaks("confirmed", f"{order}: the confirmation had {len(preview.tickets)} orders")
        preview.answers.append(answer)
        TALLY["requests for an order of several confirmed together"] += preview.kind == "plan"

    def in_advance(self, adapter: StandIn, request: dict, answer: str, order: str) -> None:
        def asks_for(advance: Advance) -> bool:
            ticket = advance.ticket
            if "legs" in request or advance.kind == "put":
                mine = [leg["contract"] for leg in ticket.get("legs", ())]
                return mine == [leg["contract"] for leg in request.get("legs", ())]
            limit = float(request["limit_price"]) if "limit_price" in request else None
            return (ticket["side"], ticket["type"], ticket.get("limit_price")) == (
                request["side"],
                request["type"],
                limit,
            )

        alike = [advance for advance in self.advances.values() if asks_for(advance)]
        serving = [advance for advance in alike if not advance.out]
        if not serving:
            if used := [advance for advance in alike if advance.sent_as]:
                was = f"the order confirmed for {used[-1].step} had gone out as {used[-1].sent_as}"
                return self.breaks("claimed once", f"{order}: {was}")
            why = [f"{advance.step}: {advance.out}" for advance in alike] or "none was ever confirmed"
            key = "new plan" if any("plan" in advance.out for advance in alike) else "out of service"
            return self.breaks(
                key if alike else "confirmed", f"{order}: nothing in service asks for it ({why})"
            )
        advance, book, shares = serving[0], adapter.book, float(request["qty"])
        if advance.account != book.id or adapter is not self.adapter:
            self.breaks("its account", f"{order}: confirmed for {advance.account}")
        if self.clock.now >= advance.expires:
            self.breaks("out of service", f"{order}: its date passed at {iso(advance.expires)}")
        if not self.standing_on:
            self.breaks("standing switch", f"{order}: sent with that switch off")
        if not self.reached(advance.kind, advance.line):
            where = f"the price is {self.venue.price:g} and its line {advance.line:g}"
            self.breaks("when due", f"{order}: {where}")
        held, free = book.shares.get(SYMBOL, 0.0), book.shares.get(SYMBOL, 0.0) - self.spoken_for(book)
        if advance.kind == "put":
            priced = min(self.venue.put_ask(), PUT_LIMIT)  # at the ask, and never past the limit confirmed
            if shares != advance.ticket["contracts"] or float(request["limit_price"]) != priced:
                self.breaks(
                    "never worse", f"{order}: confirmed as {advance.ticket}, the ask {self.venue.put_ask()}"
                )
        elif advance.kind == "buy":
            if (shares, request["time_in_force"]) != (float(advance.ticket["shares"]), "gtc"):
                self.breaks("as confirmed", f"{order}: the reader confirmed {advance.ticket}")
        elif not 0 < shares <= held * advance.ticket["sell_pct"] / 100:
            share = f"{advance.ticket['sell_pct']}%"
            self.breaks("sized", f"{order}: {held:g} shares were held, to sell {share} of")
        elif shares > free:
            self.breaks(
                "in reach", f"{order}: of {held:g} shares held, sell orders spoke for {held - free:g}"
            )
        elif advance.kind == "stop":
            left = self.left_to_the_stop(book, advance.line)
            if not left:
                self.breaks(
                    "under a put", f"{order}: puts answered for every one of the {held:g} shares held"
                )
            elif shares > left:
                self.breaks("no others", f"{order}: no put answered for {left:g} of the {held:g} shares held")
            elif shares > max(left - (held - free), 0.0):
                self.breaks("in reach", f"{order}: {left:g} shares under no put, {held - free:g} spoken for")
        advance.out, advance.sent_as, advance.answer = (
            "its one order was sent",
            request["client_order_id"],
            answer,
        )

    # --- after every action ------------------------------------------------------------

    def check(self) -> None:
        if self.engine is None:
            return
        orders = {row["client_order_id"]: row for row in self.read("SELECT * FROM orders")}
        for sent_as, row in orders.items():
            if row["status"] == "pending":
                self.breaks("unknown", f"{sent_as}: nothing is under way, and orders has it as pending")
            if sent_as not in self.attempts and row["status"] == "submitted":
                self.breaks("unknown", f"{sent_as}: on record as submitted, and the broker was never asked")
        for sent_as, attempt in self.attempts.items():
            status = orders[sent_as]["status"] if sent_as in orders else "no row at all"
            if attempt.answer == ACCEPTED:
                right = {"submitted"}
            elif attempt.answer in NOT_PLACED:
                right = {"rejected"}
            elif sent_as in self.dismissed:
                right = {"dismissed"}
            else:
                right = {"unknown", "submitted"} if sent_as in self.venue.found else {"unknown"}
            if status not in right:
                was = f"{sent_as} was answered with {attempt.answer}: on record as {status}"
                self.breaks("unknown", f"{was}, not {sorted(right)}")
        now = iso(self.clock.now)
        for row in self.read("SELECT * FROM standing_orders"):
            advance, status = self.advances.get(row["id"]), row["status"]
            if advance is None:
                self.breaks("confirmed", f"standing order {row['id']} is on file: nobody confirmed it")
                continue
            where = f"the order confirmed in advance for {advance.step} (standing order {row['id']})"
            if status == "firing":
                self.breaks("claimed once", f"{where} is still being sent, and nothing is under way")
            if status == "armed" and self.statuses.get(row["id"], "armed") != "armed":
                was = self.statuses[row["id"]]
                self.breaks("used up", f"{where} is in service again: it was {was}")
            if status == "armed" and row["expires_at"] > now and advance.out:
                key = (
                    "used up"
                    if advance.sent_as
                    else "new plan"
                    if "plan" in advance.out
                    else "out of service"
                )
                self.breaks(key, f"{where} is still in service: {advance.out}")
            if advance.sent_as:
                # What its one order came to, as the record of that order has it by now: placed
                # (accepted, or found since), not placed (refused, never connected, or dismissed
                # by the reader since), or still not known.
                came_to = (orders.get(advance.sent_as) or {}).get("status")
                if advance.answer == ACCEPTED or came_to == "submitted":
                    right = set(SENT)
                else:
                    right = (
                        {"failed"} if advance.answer in NOT_PLACED or came_to == "dismissed" else {"unknown"}
                    )
                if status not in right:
                    was = f"went out as {advance.sent_as} and was answered with {advance.answer}"
                    self.breaks("followed", f"{where} {was}: on file as {status}, not {sorted(right)}")
            elif status in (*SENT, "unknown") and self.statuses.get(row["id"]) != "firing":
                self.breaks("claimed once", f"{where} is on file as {status}: the broker was never asked")
            if status != "armed" and not advance.out:
                advance.out = f"on file as {status}"
            self.statuses[row["id"]] = status
        if self.broken:
            TALLY["sequences that broke invariant 1"] += 1
            raise AssertionError("invariant 1 does not hold:\n" + "\n".join(self.broken))

    # --- what the reader does ----------------------------------------------------------

    @initialize()
    @checked
    def set_up(self) -> None:
        """The service starts: NVDA watched and held, a plan for it, orders and orders confirmed
        in advance switched on."""
        self.start(first=True)

    def ticket(self, what: str) -> dict:
        price = self.venue.price
        return {
            "buy at a limit": {"side": "buy", "type": "limit", "shares": 2, "limit_price": price}
            | {"time_in_force": "gtc"},
            "sell at a limit": {"side": "sell", "type": "limit", "shares": 3, "limit_price": price + 1}
            | {"time_in_force": "gtc"},
            "sell at the market": {"side": "sell", "type": "market", "shares": 3, "time_in_force": "day"},
        }[what]

    def tranches(self, count: int) -> list[dict]:
        lines = [line for kind, line in self.lines.values() if kind == "buy"][:count]
        return [
            {"side": "buy", "type": "limit", "shares": 1, "limit_price": line, "time_in_force": "gtc"}
            for line in lines
        ]

    def previewed(self, kind: str, tickets: list[dict]) -> str | None:
        """The reader is shown an order, or (``plan``) the plan's resting buy orders together."""
        if kind == "plan" and len(tickets) < 2:
            return note("    the plan in force has fewer than two tranches")
        work = self.desk.prepare_plan if kind == "plan" else self.desk.prepare
        how, shown = self.act(work(self.watch, tickets if kind == "plan" else tickets[0]))
        if how != "done":
            waiting = [one for one in self.open if one not in self.venue.found | self.dismissed]
            if waiting and self.enabled and all(self.open[one] != self.adapter.book.id for one in waiting):
                TALLY["orders not offered for one of unknown fate under other keys"] += 1
            return note(f"    not offered: {shown}")
        token = shown["confirmation"]
        self.shown[token] = Preview(token, kind, tickets, self.adapter.book.id, self.keys)
        return token

    def confirmed(self, token: str, answers: list[str], reads_fail: bool, clicks: str) -> None:
        """The reader clicks: once, twice at the same instant, or once and then again."""
        shown = self.shown[token]
        submit = self.desk.submit_plan if shown.kind == "plan" else self.desk.submit
        shown.clicked = True
        before, calls = len(self.attempts), self.venue.calls

        async def at_once() -> list[Any]:
            both = (submit(self.watch, token), submit(self.watch, token))
            return await asyncio.gather(*both, return_exceptions=True)

        if clicks == "twice at once":
            how, outcomes = self.act(at_once(), answers, int(reads_fail))
            how = self.together(how, outcomes)
            if how == "done":
                first, second = (
                    (outcome.status, str(outcome)) if isinstance(outcome, TradingRefused) else outcome
                    for outcome in outcomes
                )
                if first != second:
                    self.breaks("acted on once", f"two clicks at once were answered {first} and {second}")
                note(f"    both: {first}")
        else:
            how, outcome = self.act(submit(self.watch, token), answers, int(reads_fail))
            note(f"    {how}: {outcome}")
            self.told(shown, before, how, outcome)
        shown.begun = shown.begun or self.venue.calls > calls
        shown.over = shown.begun
        if clicks == "twice in turn" and how != "died":
            again, outcome = self.act(submit(self.watch, token), answers[len(self.attempts) - before :])
            note(f"    and again, {again}: {outcome}")

    def together(self, how: str, outcomes: Any) -> str:
        """What came of two things done at the same instant: the service died under one of them,
        or both came to an end - in a refusal, which is an answer, or in a fault, which is not."""
        if how == "done" and any(isinstance(outcome, asyncio.CancelledError) for outcome in outcomes):
            self.restart_after_dying()
            return "died"
        for outcome in outcomes if how == "done" else ():
            if isinstance(outcome, Exception) and not isinstance(outcome, TradingRefused):
                raise outcome
        return how

    def told(self, shown: Preview, before: int, how: str, outcome: Any) -> None:
        """What the reader is told of the one order they confirmed is what its answer means."""
        made = list(self.attempts.values())[before:]
        if shown.kind != "order" or len(made) != 1 or how == "died":
            return
        answer = made[0].answer
        status = outcome.status if how == "refused" else None
        right = None if answer == ACCEPTED else 502 if answer in NOT_PLACED else 504
        if status != right:
            self.breaks(
                "unknown", f"the broker answered with {answer}, and the reader was told {how} {status}"
            )

    @rule(target=previews, what=orders, answers=answers, reads_fail=st.booleans(), clicks=clicks)
    @checked
    def order(self, what: str, answers: list[str], reads_fail: bool, clicks: str) -> Any:
        """The reader fills in a ticket, is shown the order and confirms it.
        ``reads_fail``: the account cannot be read at the first try."""
        token = self.previewed("order", [self.ticket(what)])
        if token is None:
            return multiple()
        self.confirmed(token, answers, reads_fail, clicks)
        return token

    @rule(target=previews, count=st.integers(min_value=2, max_value=3), answers=answers, clicks=clicks)
    @checked
    def plan_orders(self, count: int, answers: list[str], clicks: str) -> Any:
        """The reader has the plan's resting buy orders shown together, and confirms them."""
        token = self.previewed("plan", self.tranches(count))
        if token is None:
            return multiple()
        self.confirmed(token, answers, False, clicks)
        return token

    @rule(target=previews, what=orders)
    @checked
    def preview_order(self, what: str) -> Any:
        """The reader is shown an order, and does not confirm it yet."""
        return self.previewed("order", [self.ticket(what)]) or multiple()

    @rule(target=previews, count=st.integers(min_value=2, max_value=3))
    @checked
    def preview_plan(self, count: int) -> Any:
        """The reader is shown the plan's resting buy orders together, and does not confirm yet."""
        return self.previewed("plan", self.tranches(count)) or multiple()

    @rule(preview=previews, answers=answers, reads_fail=st.booleans(), clicks=clicks)
    @checked
    def click(self, preview: str, answers: list[str], reads_fail: bool, clicks: str) -> None:
        """The reader confirms what they were shown earlier - or confirms again what they
        confirmed already, whatever has happened since."""
        self.confirmed(preview, answers, reads_fail, clicks)

    @rule(
        steps=st.lists(st.sampled_from(STEPS), min_size=1, max_size=3, unique=True),
        days=st.sampled_from((3, 30)),
        comes=st.booleans(),
        answers=answers,
    )
    @checked
    def confirm_in_advance(self, steps: list[str], days: int, comes: bool, answers: list[str]) -> None:
        """The reader confirms an order for a line of the plan, or for a few of its lines one after
        another, each to be sent when its price comes - and, as at the door in ``api.py``, the
        lines are judged at once. ``comes``: the price is beyond the last of them by then."""
        assert self.engine is not None
        last = None
        for step in steps:
            if step not in self.lines:
                note(f"    the plan in force has no {step}")
                continue
            kind, line = self.lines[step]
            ticket = {
                "buy": {"side": "buy", "type": "limit", "shares": 2, "limit_price": line}
                | {"time_in_force": "gtc"},
                "target": {"side": "sell", "type": "limit", "sell_pct": 50, "limit_price": line}
                | {"time_in_force": "gtc"},
                "stop": {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"},
            }[kind]
            try:
                terms = self.engine.planner.standing_terms(SYMBOL, step, "due")
            except ValueError as refusal:
                note(f"    {step} not offered: {refusal}")
                continue
            terms |= {"step_id": step, "branch": "due", "days": days}
            asked = self.desk.prepare_standing(self.watch, ticket, **terms)
            last = self.filed(step, kind, line, ticket, asked) or last
        if comes and last is not None:
            self.beyond(last)
        self.act(self.look(), answers)

    @rule(
        then=st.sampled_from(("nothing yet", "the desk", "the desk twice", "the desk and the planner")),
        answers=answers,
    )
    @checked
    def confirm_a_put_in_advance(self, then: str, answers: list[str]) -> None:
        """The reader confirms an order for the put the plan advises for the holding, to be sent
        once the regular session is on - which it is, so that it is due as soon as it is reported:
        by nobody yet (``reported_due_twice`` may), by the desk's caller, or by two at once."""
        assert self.engine is not None
        day = self.clock.now.astimezone(MARKET_TZ).date() + timedelta(days=24)
        contract = f"{SYMBOL}{day:%y%m%d}P{100 * 1000:08d}"
        ticket = {"legs": [option_leg(contract, "buy")], "contracts": 1, "limit_price": PUT_LIMIT}
        try:
            terms = self.engine.planner.option_terms(SYMBOL, "position", "protective_put")
        except ValueError as refusal:
            return note(f"    not offered: {refusal}")
        asked = self.desk.prepare_option_standing(self.watch, ticket, branch="protective_put", **terms)
        put = self.filed("position", "put", 0.0, ticket, asked)
        if put is not None and then != "nothing yet":
            self.reported(put, then, answers)

    def filed(self, step: str, kind: str, line: float, ticket: dict, asked: Any) -> Advance | None:
        """The reader is shown an order to confirm in advance, and confirms it."""
        how, shown = self.act(asked)
        if how != "done":
            return note(f"    {step} not offered: {shown}")
        try:
            filed = self.desk.authorise(self.watch, shown["confirmation"])[0]
        except TradingRefused as refusal:
            return note(f"    {step} not filed: {refusal}")
        expires, account = parse_iso(shown["valid_until"]), self.adapter.book.id
        advance = Advance(filed["id"], step, kind, line, ticket, account, expires)
        self.advances[advance.id] = advance
        TALLY["orders confirmed in advance"] += 1
        TALLY["orders for a put confirmed in advance"] += kind == "put"
        note(f"    {step}: standing order {filed['id']}, until {shown['valid_until']}")
        return advance

    def one_of(self, which: int) -> Advance:
        """An order confirmed in advance: one still in service where there is one."""
        serving = [advance for advance in self.advances.values() if not advance.out]
        among = serving or list(self.advances.values())
        return among[which % len(among)]

    def beyond(self, advance: Advance) -> None:
        """The price goes just beyond the line an order was confirmed for, if it is not there."""
        if not self.reached(advance.kind, advance.line):
            self.venue.price = round(advance.line * (1.01 if advance.kind == "target" else 0.99), 2)

    @precondition(lambda self: self.advances)
    @rule(which=which)
    @checked
    def take_back(self, which: int) -> None:
        """The reader takes back an order they confirmed in advance."""
        advance = self.one_of(which)
        try:
            self.desk.revoke(SYMBOL, advance.id)
        except TradingRefused as refusal:
            return note(f"    {advance.step}: {refusal}")
        advance.out = advance.out or "the reader took it back"

    @rule(step=st.sampled_from(STEPS), how=st.sampled_from(("done", "skipped", "waiting")))
    @checked
    def deal_with(self, step: str, how: str) -> None:
        """The reader says what they did about a step of the plan."""
        assert self.engine is not None
        if step not in self.lines:
            return note(f"    the plan in force has no {step}")
        self.engine.planner.settle(SYMBOL, step, how)
        for advance in self.advances.values():
            if how != "waiting" and not advance.out and (advance.kind, advance.line) == self.lines[step]:
                advance.out = "the reader dealt with its step by hand"

    @rule(what=st.sampled_from(("enabled", "standing")), actions=st.integers(min_value=1, max_value=4))
    @checked
    def switch_off(self, what: str, actions: int) -> None:
        """The reader switches orders, or orders confirmed in advance, off - and on again once
        that many more actions are over."""
        assert self.engine is not None
        self.engine.settings.update({"trading": {what: False}})
        if what == "enabled":
            self.enabled = False
        else:
            self.standing_on = False
        self.back_on[what] = actions + 1

    @rule()
    @checked
    def open_the_orders(self) -> None:
        """The reader opens the stock's orders: what is unaccounted for is asked after."""
        self.act(self.desk.orders(SYMBOL))

    @precondition(lambda self: self.open)
    @rule(which=which)
    @checked
    def dismiss(self, which: int) -> None:
        """The reader says an order of unknown fate never arrived."""
        # In the order they were sent: their ids are drawn afresh each time a sequence is run.
        waiting = [one for one in self.open if one not in self.dismissed] or list(self.open)
        self.dismissing(waiting[which % len(waiting)])

    def dismissing(self, sent_as: str) -> None:
        asked = len(self.venue.lookups)
        how, outcome = self.act(self.desk.dismiss(SYMBOL, sent_as))
        note(f"    (the reader says {sent_as} never arrived: {how} {outcome or ''})")
        if how == "done":
            # The look that goes with the reader's word is one in the account the order went to.
            if (sent_as, False, self.open[sent_as]) not in self.venue.lookups[asked:]:
                looked = self.venue.lookups[asked:] or "nowhere"
                self.breaks("other keys", f"{sent_as} was dismissed, and was looked for {looked}")
            self.dismissed.add(sent_as)
            TALLY["orders of unknown fate the reader dismissed"] += 1

    @precondition(lambda self: self.adapter.book.working)
    @rule(which=which)
    @checked
    def cancel(self, which: int) -> None:
        """The reader cancels an order working at the broker."""
        assert self.engine is not None
        order = self.adapter.book.working[which % len(self.adapter.book.working)]
        self.act(self.desk.cancel(order["id"]))
        if order not in self.adapter.book.working:
            self.followed(self.adapter.book, order)

    # --- what happens to them ------------------------------------------------------------

    @rule(to=st.sampled_from(sorted(PLACES)), answers=answers)
    @checked
    def price_moves(self, to: str, answers: list[str]) -> None:
        """The price goes somewhere, and the next market cycle sees it."""
        self.venue.price = round(self.base * PLACES[to], 2)
        self.act(self.look(), answers)

    @precondition(lambda self: self.advances)
    @rule(which=which, answers=answers)
    @checked
    def price_reaches(self, which: int, answers: list[str]) -> None:
        """The price goes beyond the line an order was confirmed for, and the next market cycle
        sees it."""
        self.beyond(self.one_of(which))
        self.act(self.look(), answers)

    @precondition(lambda self: self.advances)
    @rule(which=which, answers=answers, by=st.sampled_from(("the desk twice", "the desk and the planner")))
    @checked
    def reported_due_twice(self, which: int, answers: list[str], by: str) -> None:
        """The price is beyond a line an order was confirmed for, and that is reported twice at the
        same instant: by two callers of the desk, or by one and the planner's own round."""
        advance = self.one_of(which)
        self.beyond(advance)
        self.reported(advance, by, answers)
        TALLY["steps reported due twice at once"] += 1

    @rule(contracts=st.integers(min_value=1, max_value=2), strike=strikes, answers=answers)
    @checked
    def stop_due_under_puts_the_planner_has_not_seen(
        self, contracts: int, strike: int, answers: list[str]
    ) -> None:
        """An order is confirmed in advance for the stop (if none is in service). Then the reader
        buys puts at their broker - a hundred shares to each - and the price falls through the
        stop before the planner has read the account again: it reports the stop due, and the desk
        is the one to find the puts."""
        engine, step = (
            self.engine,
            next((step for step, (kind, _) in self.lines.items() if kind == "stop"), ""),
        )
        assert engine is not None
        stops = [one for one in self.advances.values() if not one.out and one.kind == "stop"]
        if not stops and step:
            ticket = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
            try:
                terms = engine.planner.standing_terms(SYMBOL, step, "due") | {
                    "step_id": step,
                    "branch": "due",
                }
            except ValueError as refusal:
                return note(f"    {step} not offered: {refusal}")
            asked = self.desk.prepare_standing(self.watch, ticket, **terms)
            stops = [self.filed(step, "stop", self.lines[step][1], ticket, asked)]
        if not stops or stops[0] is None:
            return
        self.adapter.book.puts[:] = [self.put(strike, contracts)]
        self.beyond(stops[0])
        self.reported(stops[0], "the desk", answers)

    def reported(self, advance: Advance, by: str, answers: list[str]) -> None:
        """The step an order was confirmed for is reported due to the desk - and, at the same
        instant, a second time: by another caller, or by the planner's own round."""
        engine = self.engine
        assert engine is not None
        row = engine.store.standing_order(advance.id)
        report = (SYMBOL, row["advisory_id"], row["step_id"], row["branch"])
        before, book = len(self.attempts), self.adapter.book
        # A stop in service whose every share is under a put: it is to stay on file as it is.
        sleeps = advance.kind == "stop" and not advance.out and not self.left_to_the_stop(book, advance.line)
        sleeps = sleeps and self.enabled and self.standing_on and advance.account == book.id
        sleeps = sleeps and self.clock.now < advance.expires and book.shares.get(SYMBOL, 0.0) >= 1

        async def reports() -> list[Any]:
            await engine.research.refresh_quotes([SYMBOL])
            made = [self.desk.fire(*report)]
            if by == "the desk twice":
                made.append(self.desk.fire(*report))
            elif by == "the desk and the planner":  # by the price for a line, by the clock for a put
                made.append(
                    engine.planner.tick() if advance.kind == "put" else engine.planner.watch([SYMBOL])
                )
            return await asyncio.gather(*made, return_exceptions=True)

        how, outcomes = self.act(reports(), answers)
        if self.together(how, outcomes) != "done":
            return
        note(f"    {advance.step}: {[outcome and (outcome['reason'] or 'sent') for outcome in outcomes]}")
        after = engine.store.standing_order(advance.id)
        if sleeps and after["status"] != "armed":
            self.breaks("under a put", f"standing order {advance.id} is on file as {after['status']}")
        if row["status"] == "armed" and after["status"] == "armed" and len(self.attempts) == before:
            # Reported due and in service as before, with nothing sent: only a stop under puts is.
            if not sleeps:
                self.breaks(
                    "used up", f"standing order {advance.id} was reported due and is in service still"
                )
            else:
                TALLY["stops held back for the puts over them"] += 1

    @rule(what=orders, which=which, answers=answers)
    @checked
    def order_as_the_price_moves(self, what: str, which: int, answers: list[str]) -> None:
        """The reader confirms an order at the instant a market cycle finds the price beyond a
        line an order was confirmed for in advance."""
        token = self.previewed("order", [self.ticket(what)])
        if token is None:
            return
        if self.advances:
            self.beyond(self.one_of(which))
        shown = self.shown[token]
        shown.clicked = True
        calls = self.venue.calls

        async def both() -> list[Any]:
            return await asyncio.gather(
                self.desk.submit(self.watch, token), self.look(), return_exceptions=True
            )

        how, outcomes = self.act(both(), answers)
        self.together(how, outcomes)
        shown.begun = shown.begun or self.venue.calls > calls
        shown.over = shown.begun

    @precondition(lambda self: self.venue.resting())
    @rule(which=which, how=st.sampled_from(ENDS[:2]))
    @checked
    def order_fills(self, which: int, how: str) -> None:
        """An order resting at the broker fills - or fills in part, and the rest is cancelled -
        and the account's stream says so."""
        self.ended(which, how)

    @precondition(lambda self: self.venue.resting())
    @rule(which=which, how=st.sampled_from(ENDS[2:]))
    @checked
    def order_lapses(self, which: int, how: str) -> None:
        """An order resting at the broker is cancelled there, or expires, with nothing filled,
        and the account's stream says so."""
        self.ended(which, how)

    def ended(self, which: int, how: str) -> None:
        assert self.engine is not None
        book, order = self.venue.resting()[which % len(self.venue.resting())]
        self.venue.end(book, order, how)
        TALLY[f"orders at the broker that ended: {how}"] += 1
        self.followed(book, order)

    def followed(self, book: Book, order: dict) -> None:
        """An order is over at the broker, and the account's stream says so. One that was sent for
        an order confirmed in advance and is on record as placed - accepted, or found since - is on
        file from then on as what became of it, where the account in use is the one it went to,
        which is the only place to ask."""
        engine, sent_as = self.engine, order["client_order_id"]
        assert engine is not None
        self.act(engine.planner.follow(sent_as))
        sent = next((one for one in self.advances.values() if one.sent_as == sent_as), None)
        here = self.adapter.book is book and (engine.research.account or {}).get("id") == book.id
        placed = self.read("SELECT 1 FROM orders WHERE client_order_id = ? AND status = 'submitted'", sent_as)
        if sent is None or not placed or not here or self.engine is None:
            return
        right = "filled" if book.known[sent_as]["filled"] else "unfilled"
        status = self.engine.store.standing_order(sent.id)["status"]
        if status != right:
            where = f"the order sent for {sent.step} as {sent_as} ended {book.known[sent_as]['status']}"
            self.breaks("followed", f"{where}: on file as {status}, not {right}")

    @rule(pace=st.integers(min_value=0, max_value=7))
    @checked
    def broker_keeps_another_pace(self, pace: int) -> None:
        """Which of the broker's answers take a turn longer: two things done at the same instant
        take their turns in another order from here on."""
        self.venue.pace = pace

    @rule()
    @checked
    def broker_catches_up(self) -> None:
        """The broker now shows the orders that arrived while it said nothing, and the reader
        opens the stock's orders."""
        for book in self.venue.books.values():
            book.hidden.clear()
        self.act(self.desk.orders(SYMBOL))

    @rule(contracts=st.integers(min_value=0, max_value=2), strike=strikes)
    @checked
    def puts(self, contracts: int, strike: int) -> None:
        """The reader bought puts at their broker for the shares they hold - for a part of them,
        or for all; struck over any stop here, or under every one - or the puts they had are gone."""
        self.adapter.book.puts[:] = [self.put(strike, contracts)] if contracts else []

    def put(self, strike: int, contracts: float) -> dict:
        day = self.clock.now.astimezone(MARKET_TZ).date() + timedelta(days=24)
        return option_held(f"{SYMBOL}{day:%y%m%d}P{strike * 1000:08d}", contracts)

    @rule(moved=st.booleans())
    @checked
    def new_plan(self, moved: bool) -> None:
        """The stock is analysed again: the same plan, or - not too soon after the last upheaval -
        one whose every line has moved."""
        assert self.engine is not None
        if moved and not self.calm:
            self.base, self.calm = BASES[1 - BASES.index(self.base)], UPHEAVALS_APART
        self.engine.llm.reply = planned(self.base, options=PROTECTED)
        self.act(self.engine.analyst.analyse(self.watch, trigger="manual", news_ids=[]))
        self.lines = self.read_lines()
        # The page hides exits when the displayed account holds no shares. An order may
        # still belong to a different account that holds the stock. Check the lines the
        # new plan actually contains. These fixtures have no conditional steps.
        advisory = self.engine.store.latest_advisory(SYMBOL)
        assert advisory is not None
        plan = advisory["analysis"]["plan"]
        asked_for = {("buy", entry["price"]) for entry in plan["entries"]}
        asked_for.update(("target", target["price"]) for target in plan["targets"])
        if plan["stop"]:
            asked_for.add(("stop", plan["stop"]["price"]))
        TALLY["new plans"] += 1
        for advance in self.advances.values():
            # The put is for the holding, and every plan here advises it: only a line can go.
            if not advance.out and advance.kind != "put" and (advance.kind, advance.line) not in asked_for:
                advance.out = "the new plan has no such line"

    @rule()
    @checked
    def restart(self) -> None:
        """The service is stopped and started again on the same SQLite file."""
        self.stop()
        self.start()
        TALLY["restarts"] += 1

    @precondition(lambda self: not self.calm)
    @rule()
    @checked
    def a_week_passes(self) -> None:
        """The same hour of the same weekday, a week on."""
        self.clock.now, self.calm = self.clock.now + timedelta(days=7), UPHEAVALS_APART
        for advance in self.advances.values():
            if not advance.out and self.clock.now >= advance.expires:
                advance.out = "its date passed"
                TALLY["orders confirmed in advance whose date passed"] += 1

    @precondition(lambda self: not self.calm)
    @rule(
        how=st.sampled_from(("other keys", "the same keys answer for another account")),
        actions=st.integers(min_value=0, max_value=3),
    )
    @checked
    def account_changes(self, how: str, actions: int) -> None:
        """Other keys are saved in Settings, for the other account, and the reader switches orders
        on again once that many more actions are over - or, which should not happen, the keys in
        use begin to answer for the other account."""
        TALLY[f"account changes: {how}"] += 1
        self.calm = UPHEAVALS_APART
        if how == "other keys":
            return self.other_keys(actions)
        self.adapter.behind(next(book for book in self.venue.books.values() if book is not self.adapter.book))

    @precondition(lambda self: not self.calm)
    @rule(
        what=orders,
        arrived=st.booleans(),
        how=st.sampled_from(("other keys", "the same keys answer for another account")),
        then=orders,
    )
    @checked
    def account_changes_over_an_order_of_unknown_fate(
        self, what: str, arrived: bool, how: str, then: str
    ) -> None:
        """The broker says nothing to an order, and the account changes before anybody has looked
        into it: other keys are saved and orders switched on again at once, or the keys in use begin
        to answer for the other account. The reader says the order never arrived, and asks for
        another in the account now connected - and confirms that, if they are let."""
        engine = self.engine
        assert engine is not None
        lost = self.previewed("order", [self.ticket(what)])
        if lost is None:
            return
        self.confirmed(lost, [SILENCE_ARRIVED if arrived else SILENCE], False, "once")
        if self.engine is not engine or lost not in self.open:  # it never left, or the service died
            return
        TALLY[f"account changes: {how}"] += 1
        self.calm = UPHEAVALS_APART
        if how == "other keys":
            self.other_keys(0)
            self.as_the_reader_meant()
        else:
            self.adapter.behind(
                next(book for book in self.venue.books.values() if book is not self.adapter.book)
            )
        self.dismissing(lost)
        if (token := self.previewed("order", [self.ticket(then)])) is not None:
            self.confirmed(token, [], False, "once")

    def other_keys(self, actions: int) -> None:
        """Other keys are saved in Settings, for the other account; the reader switches orders on
        again once that many more actions are over."""
        engine = self.engine
        assert engine is not None
        other = next(book for book in self.venue.books.values() if book is not self.adapter.book)
        adapter = self.adapter = StandIn(self.venue, other)
        engine.connections.wired = lambda: (adapter, engine.newsroom.feeds, adapter)  # type: ignore[method-assign]
        engine.rewire()
        self.keys += 1
        self.enabled = False
        self.back_on["enabled"] = actions + 1
        for advance in self.advances.values():
            advance.out = advance.out or "the keys changed"
        if engine.settings["trading"]["enabled"]:
            self.breaks("switch", "other keys were saved, and orders are still switched on")
        self.run(engine.research.refresh_portfolio())
        self.run(engine.research.refresh_quotes([SYMBOL]))

    def teardown(self) -> None:
        try:
            for status in self.statuses.values():
                TALLY[f"orders confirmed in advance that ended up: {status}"] += 1
            self.stop()
        finally:
            self.loop.close()
            socket.socket.connect = REAL_CONNECT  # type: ignore[method-assign]
            for name, module in list(sys.modules.items()):
                if ours(name) and getattr(module, "utcnow", None) is self.clock:
                    module.utcnow = REAL_CLOCK  # type: ignore[attr-defined]
            shutil.rmtree(self.dir, ignore_errors=True)
            if tally := os.environ.get("ORDER_SEQUENCES_TALLY"):
                Path(tally).write_text(json.dumps(dict(sorted(TALLY.items())), indent=1), encoding="utf-8")


# In CI: the same sequences every run, about a minute of them. ``ORDER_SEQUENCES=deep``: many more,
# longer, and different ones each time.
PROFILES = {
    "ci": settings(
        max_examples=150,
        stateful_step_count=40,
        deadline=None,
        derandomize=True,
        print_blob=True,
        suppress_health_check=list(HealthCheck),
    ),
    "deep": settings(
        max_examples=1000,
        stateful_step_count=60,
        deadline=None,
        print_blob=True,
        suppress_health_check=list(HealthCheck),
    ),
}

PROFILE = os.environ.get("ORDER_SEQUENCES", "ci")
FEWEST = (
    200,
    70,
)  # requests CI's sequences make at the least, at the moment and in advance: half of what they do
TestOrderSequences = OrderSequences.TestCase
TestOrderSequences.settings = PROFILES[PROFILE]


# What a run of the sequences has to have come to, for its passing to mean anything.
REACHED = (
    "requests for an order confirmed at the moment",
    "requests for an order confirmed in advance",
    "requests for a put confirmed in advance",
    "requests for an order of several confirmed together",
    *(f"requests answered: {answer}" for answer in ANSWERS),
    "the service died in the middle of a request",
    "restarts",
    "new plans",
    "account changes: other keys",
    "account changes: the same keys answer for another account",
    "steps reported due twice at once",
    "stops held back for the puts over them",
    "orders confirmed in advance whose date passed",
    "orders of unknown fate the reader dismissed",
    "orders not offered for one of unknown fate under other keys",
    *(f"orders at the broker that ended: {how}" for how in ENDS),
)


def test_expired_advance_order_stays_unsent_when_the_price_arrives():
    """Always cover expiry even when the generated orders all fire or retire before a week passes."""
    state = OrderSequences()
    try:
        state.set_up()
        state.confirm_in_advance(steps=["b1"], days=3, comes=False, answers=[])
        (advance,) = state.advances.values()
        assert not advance.out
        state.a_week_passes()
        state.price_reaches(which=0, answers=[ACCEPTED])
        assert advance.out == "its date passed"
        assert not state.attempts
    finally:
        state.teardown()


def test_the_sequences_reached_the_broker_in_every_way_they_are_meant_to():
    """Sequences that never get as far as the broker pass whatever the desk does. This counts
    what the run above came to: each kind of request, each answer, each thing that can happen in
    between, at least once - and, for the sequences CI runs, which are the same every time, no
    fewer requests than they were written to make."""
    if not TALLY["sequences"]:
        pytest.skip("the sequences did not run in this session")
    if TALLY["sequences that broke invariant 1"]:
        pytest.skip("the sequences failed, and stopped where they did: that failure is the one to read")
    assert [what for what in REACHED if not TALLY[what]] == []
    if PROFILE == "ci":
        assert TALLY["requests for an order confirmed at the moment"] >= FEWEST[0]
        assert TALLY["requests for an order confirmed in advance"] >= FEWEST[1]
