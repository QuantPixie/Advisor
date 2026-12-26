"""The one place an order leaves the dashboard, and only because the reader confirmed that order.

Nothing in the engine, the analyst or the alert path imports this module: the background loops
can read the brokerage account but have no way to trade in it. There are two ways the reader
confirms an order, and no third:

- At the moment. ``prepare`` checks a ticket against the broker as it answers right then and
  returns a confirmation naming the account and the exact order; ``submit`` sends what was
  confirmed. ``prepare_plan`` / ``submit_plan`` do the same for the buy orders of one plan,
  confirmed together and sent one after another.
- In advance, for one step of the plan they are looking at. ``prepare_standing`` / ``authorise``
  put a standing order on file; ``fire`` sends it when the planner reports that step due. It is
  checked against the account at that moment like any other order, sent once, held to the account
  it was given for, and void the instant the plan is replaced, the keys change or its date passes.
  Intraday advance consent covers one exact plan by default. A separate signature can cover
  recurring rules-only brackets for one replay, account and set of live limits. Each occurrence
  has its own claim, rechecks and receipts. A model can never sign or widen that grant.

An order already working at the broker can be given another price the same way an order is placed:
``prepare_change`` checks the new price against the account and the order as they are right then,
``submit_change`` asks the broker for exactly that change, once. Nothing else about an order can be
changed from here, and nothing is changed that the reader did not confirm.

An order in listed options is confirmed the same two ways. At the moment: ``prepare_option`` checks
it (``analytics.ticket.option_order``) against the account, its option positions and orders and the
contracts' quotes as they are right then, ``submit_option`` sends what was confirmed. In advance,
for one use the plan's card offers: ``prepare_option_standing`` checks it the same way as far as
today can tell and ``authorise`` puts it on file; ``fire`` sends it once the regular session is
open, priced from the quotes as they then are and never worse than the limit confirmed, after the
same checks made then. It is never confirmed together with others, it needs a switch of its own on
top of the one for orders, and everything below holds for it.

What keeps an order from going out twice, to the wrong account, or beyond what is held:

- The confirmation is the order's ``client_order_id`` and is written to the ``orders`` table before
  anything is sent. It is acted on once, as one piece of work: a second click, a lost response or
  a restart is answered by that work or from its record, never by sending again.
- An order nobody answered is ``unknown`` and stays so. It is looked up again by its id, read-only,
  and never offered for resending; until it is settled the stock takes no further order from here.
- A confirmation is void once the keys or the account behind them change.
- Every check reads the broker at that moment - the account, what can be sold, the session, the
  price - never a cached copy, and an order that cannot be checked is not sent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from time import monotonic
from typing import Any, NamedTuple, Protocol

from . import event_bundles, portfolio, position_reviews, roles, uses, wording
from . import intraday_portfolio as feeds
from . import portfolio_feed as wire
from . import portfolio_rules as clips
from .analytics import intraday, intraday_fills, stops
from .analytics.overlays import LOT, WIDE_SPREAD_PCT, counted, settling, stands_in, used_up
from .analytics.overlays import NAMES as OPTION_NAMES
from .analytics.plan import (
    EXTENDED_TIF,
    NIGHT_BOOK_SECONDS,
    OPTION_STEP,
    POSITION,
    WAYS,
    advisory,
    checkpoint_time,
    events,
    happened,
    in_options,
    judged_by,
    night_book,
    night_reached,
    placed,
    spoken,
    steps,
    stop_of,
    table,
    way_of,
    written,
)
from .analytics.ticket import (
    CLOSED,
    TIME_IN_FORCE,
    broker_order,
    committed_to_sell,
    contract_terms,
    describe_option,
    describe_standing,
    option_order,
    option_standing_ticket,
    price_change,
    standing_problems,
    standing_ticket,
    stop_sellable,
)
from .event_policy import BUNDLE, PAIR
from .event_watch import (
    CURRENT_SOURCES,
    EVENT_FORMS,
    MAX_AGE,
    MODEL_SECONDS,
    SOURCE_JUDGES,
    WAIT_SECONDS,
    clock_at,
    day,
    event_checks,
    headline_names,
    headline_problem,
    squeezed,
    validated_checks,
    wire_matches,
)
from .jev import active_model
from .research import Brokerage, Research
from .settings import Settings
from .sources import SourceError, execution_options, execution_quotes
from .sources.rtpr import HEADLINE_FORM, HEADLINE_SOURCE, WIRE_FORM, Rtpr
from .sources.sec import Sec
from .sources.sec_litigation import litigation_url
from .store import Store
from .util import (
    MARKET_TZ,
    cents,
    clamp,
    closed_for_the_day,
    finite,
    is_overnight,
    iso,
    market_day,
    night_began,
    parse_iso,
    session_over,
    stocks_trade,
    utcnow,
)

log = logging.getLogger("advisor")

CONFIRM_SECONDS = 180.0  # how long a prepared order waits for the reader's confirmation
STALE_QUOTE_MINUTES = 20  # during the session, a last trade older than this is worth a word of caution
OFF_MARKET_PCT = 5.0  # a limit this far through the market looks like a slip of the finger
REPEAT_MINUTES = 10  # the same order again this soon is more often a second click than a second thought
RECENT_ORDERS = 6  # how much of the record the stock page shows
MAX_PLAN_ORDERS = 4  # orders one confirmation may cover: the tranches of a plan
MAX_STANDING = 8  # standing orders one stock may have armed at a time
STANDING_DAYS = (1, 60)  # how long a standing order may wait for its step
# An order in options confirmed in advance waits for the session, not for a price: this many days at
# the most, should the session not come (or this service not be there when it does).
OPTION_STANDING_DAYS = 7
STANDING_KEYS = (
    "side",
    "type",
    "shares",
    "sell_pct",
    "limit_price",
    "stop_loss",
    "time_in_force",
    "extended_pct",  # confirmed for the hours before and after the session too: see ``standing_ticket``
)
# An event whose outcome is read off a first-hand text (``prepare_watch``): how long the text may
# be waited for, how old it may be when the finding arrives (bounds, and where the reader names
# none), how old the book an order is priced against may be, how many questions a text is read by
# and what an answer to one may be.
WATCH_DAYS = 14.0
WATCH_FRESH = (15, 600)
WATCH_FRESH_DEFAULT = 180
WATCH_QUOTE_SECONDS = 60.0
WATCH_ITEMS = 6
ANSWERS = ("yes", "no", "unknown")
SEC_FORMS = ("10-Q", "10-K")
ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")
# A watch's order that left this process, and of those the ones whose fill can be undone.
SENT = ("firing", "fired", "unknown", "awaiting_approval", "filled", "unfilled", "replaced")
CORRECTABLE = ("fired", "filled")
# Bound the clock's work, oldest query first. An old unanswered order is still unanswered.
FOLLOW_BATCH = 8
ASK_AGAIN_SECONDS = 300.0
# A locked or crossed SIP book is a moment of the feed, not a price. Within a slice's own
# window the desk reads the book again this often; every other refusal still ends the slice.
BOOK_PAUSE = 0.1
# Why a slice was not sent, as a fixed code the page and the push can word. Never the text
# of an exception: the reader is told which check stopped it, and nothing else.
SLICE_REFUSALS = {
    "book": "book",
    "stale": "stale",
    "spread or stop": "spread",
    "ceiling": "ceiling",
    "depth": "depth",
    "power": "power",
    "uncertain power": "power",
    "missed": "window",
}


# What the reader is told in the same words wherever it comes up: said in their language at that moment.
def no_answer(broker: str) -> str:
    return wording.say(
        "没有收到 {broker} 的答复：这笔订单可能已经提交，也可能没有。请不要重新提交。"
        "系统会按原订单号继续核对；有结果之前，这只股票不能再从看板下单。",
        broker=broker,
    )


def approval_wait() -> str:
    return wording.say("请在券商 App 审批；审批有结果前，请勿为同一只股票重复下单。")


def stale() -> str:
    return wording.say("这次确认已经失效，请重新确认订单。")


def refusal_hints() -> tuple[tuple[str, str], ...]:
    """Refusals the broker words in a way a part-time investor cannot act on, and what they mean here."""
    return (
        (
            "wash trade",
            wording.say(
                "这是券商的防对敲规则：同一只股票不能同时挂着方向相反、可能互相成交的订单，"
                "常见于已经挂着止损卖单时再挂买单，或者挂着买单时再发市价卖单。"
                "可以等这一批的价位到了再下单，或者先撤掉对面那张单（比如先撤掉止损、买入成交后再把止损挂回去）。"
            ),
        ),
        (
            "replace order in accepted status",
            wording.say(
                "这笔挂单还在排队等开盘：券商已经收下，但还没有送到交易所，这时改不了价。"
                "等下一次开盘后再改，或者撤掉它重新挂。"
            ),
        ),
    )


class Broker(Brokerage, Protocol):
    """A brokerage account the desk can act in, whichever broker it is with.

    What a broker cannot do it simply does not have: ``replace_order`` (another price for a working
    order), ``order_events`` (a stream of what happens to its orders), ``unsupported`` (why it
    would not take a request, said before the reader is asked to confirm it), and
    ``submit_option_order`` with ``open_option_orders`` (orders in listed options).
    """

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]: ...
    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]: ...
    async def find_order(self, client_order_id: str) -> dict[str, Any] | None: ...
    async def cancel_order(self, order_id: str) -> None: ...


class TradingRefused(Exception):
    """The order was not sent; ``problems`` says why in the reader's language."""

    def __init__(self, problems: list[str], status: int = 422) -> None:
        super().__init__(wording.say("；").join(problems))
        self.problems, self.status = problems, status


class HeldBack(TradingRefused):
    """An order confirmed in advance was not sent because this is not its moment. Nothing is wrong
    with it: it stays on file, in service. ``cover`` is the puts that stand in for it, for every
    share held."""

    def __init__(self, cover: dict[str, Any]) -> None:
        doubt = cover.get("settling")
        super().__init__(
            [
                wording.say(
                    "{day} 到期的 {contracts} 张看跌期权是否已经行权交割还没有核实，"
                    "账户里的 {shares} 股可能正在被交割走：这笔卖单没有发出，继续有效。"
                    "建议等交割回执和剩余股数核实后再决定，避免重复卖出。",
                    contracts=f"{doubt['contracts']:g}",
                    shares=doubt["shares"],
                    day=doubt["day"],
                )
                if doubt
                else wording.say(
                    "账户持有的 {contracts} 张看跌期权保护着全部 {shares} 股到 {until}："
                    "止损单没有发出，继续有效。",
                    contracts=f"{cover['contracts']:g}",
                    shares=cover["shares"],
                    until=cover["until"],
                )
            ],
            status=409,
        )
        self.cover = cover


class NotYet(TradingRefused):
    """An advance order has no moment after all, before anything was written down or sent.
    Nothing is wrong with it and
    nothing of it is used up: it stays on file, in service, and its line waits."""

    def __init__(self, reason: str) -> None:
        super().__init__([reason], status=409)


class Snapshot(NamedTuple):
    """What the broker answered a moment ago: everything an order is checked against."""

    provider: Broker
    account: dict[str, Any]
    position: dict[str, Any]  # shares held, how many of them can be sold, and what they are worth
    working: list[dict[str, Any]]
    session: dict[str, Any]  # {open, next_open}: the regular session, by the broker's own clock
    quote: dict[str, Any] | None  # None when no price could be read
    options: list[dict[str, Any]]  # the stock's options the account holds, where the broker lists them
    exit_epoch: int
    market_revision: int
    power_epoch: int | None = None


class OptionBook(NamedTuple):
    """What an option order is checked against besides the account: read a moment ago, like it."""

    quotes: dict[str, dict[str, Any]]  # contract -> its bid and ask
    working: list[dict[str, Any]]  # the stock's option orders still at the broker
    free_shares: float  # shares neither a sell order nor a call already sold lays claim to


class _PortfolioClock:
    """A check's UTC deadlines can move earlier on the monotonic clock, never later.

    Only the actual wall clock can open a slice. Either clock can close one, including
    while waiting for another order's receipt or a durable commit.
    """

    offset = -math.inf
    fallback = False

    def read(self) -> float:
        before = monotonic()
        at = utcnow().timestamp()
        self.offset = max(self.offset, at - before)
        return at

    def elapsed(self) -> float:
        return monotonic() + self.offset


def _limit(order: dict[str, Any]) -> float | None:
    """The limit an order names. A request for a holding's two exits as one order (an OCO) is a
    limit order whose limit is its take-profit's: that is where the broker's request carries it."""
    if order.get("order_class") == "oco" and "take_profit" in order:
        return finite(order["take_profit"].get("limit_price"))
    return finite(order.get("limit_price"))


def _terms(order: dict[str, Any]) -> tuple[Any, ...]:
    """What makes two orders the same order: side, type, size and prices."""
    return (
        order.get("side"),
        order.get("type"),
        finite(order.get("qty", order.get("shares"))),
        _limit(order),
        finite(order.get("stop_price")),
    )


def _compatible(request: dict, order: dict) -> bool:
    """After matching the basic terms, rule out known differences in duration, session or exits."""
    for field, default in (("time_in_force", None), ("extended_hours", False), ("order_class", "simple")):
        if order.get(field) is not None and order[field] != request.get(field, default):
            return False
    for exit_name, price in (("take_profit", "limit_price"), ("stop_loss", "stop_price")):
        wanted = finite((request.get(exit_name) or {}).get(price))
        actual = finite((order.get(exit_name) or {}).get(price))
        for leg in order.get("legs") or []:
            if (leg.get("type") == "limit") == (exit_name == "take_profit"):
                actual = finite(leg.get(price))
        if actual is not None and actual != wanted:
            return False
    return True


def no_orders() -> str:
    return wording.say("演示模式不下单。")


class Desk:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        research: Research,
        password_set: Callable[[], bool],
        *,
        demo: bool = False,
    ) -> None:
        self._demo = demo  # the demo reads and never writes to a broker, whatever is switched on
        self._store = store
        self._settings = settings
        self._research = research
        self._password_set = password_set
        self._prepared: dict[str, dict[str, Any]] = {}  # confirmation -> what the reader was shown
        # A proposed reversal is a short-lived observation, never a confirmation.
        self._correction_checks: dict[int, tuple[tuple, float, dict]] = {}
        self._checking_corrections: set[int] = set()
        self._correction_slots = asyncio.Semaphore(2)
        self._sending: dict[str, asyncio.Future[dict[str, Any]]] = {}  # confirmations being acted on now
        self.intraday_present: Callable[..., bool] = lambda track="": False
        self.intraday_feeds_ready: Callable[[dict | None], bool] = lambda run: not intraday.uses_rtpr(run)
        self.wire: Callable[[], Rtpr | None] = lambda: None
        self.bundles: event_bundles.Bundles | None = None
        self.intraday_check: Any = None
        self.portfolios: portfolio.Board | None = None
        self._portfolio_cash = asyncio.Lock()
        self.track_epoch: Callable[[], int] = lambda: 0
        self._track_previews: dict[str, dict] = {}
        self.portfolio_seal: Callable[[str, str], str] | None = None
        self._day_sources: dict[str, tuple] = {}
        # A short-lived display of already verified receipts, one per watch. Not an execution input.
        self._day_receipts: dict[str, tuple] = {}
        self._shutdown_at: float | None = None
        self._writers: set[asyncio.Task[Any]] = set()
        self._idle = asyncio.Event()
        self._dispatching: set[str] = set()  # broker writes in flight, including individual plan orders
        self._turns: dict[tuple[str, str], asyncio.Lock] = {}  # one order at a time per account and stock
        self._portfolio_clocks: dict[str, _PortfolioClock] = {}
        self._asked: dict[
            str, float
        ] = {}  # orders sent in advance being followed: when each was last asked after
        # Orders confirmed in advance that the night gave no moment after all: why, as last said.
        self._deferred: dict[int, str] = {}
        self._looking: set[str] = set()
        if store.orphan_firing_standing(describe):
            store.log(
                "trade",
                wording.say(
                    "上次运行有订单在提交途中中断，已核对本地记录。尚未查明的订单请到原券商账户核实。"
                ),
                "warning",
            )

    def begin_shutdown(self) -> None:
        """Close the claim gate synchronously, before the server waits on HTTP requests."""
        if self._shutdown_at is None:
            self._shutdown_at = monotonic()

    def _accepting(self) -> None:
        if self._demo:
            raise TradingRefused([no_orders()], 403)
        if self._shutdown_at is not None:
            raise TradingRefused([wording.say("服务正在停止，本次请求未发出。重启后请先核对原订单。")], 503)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        if self._demo:  # the last door before any broker, for a way in nobody thought of
            raise TradingRefused([no_orders()], 403)
        # No task switch between the final check, the durable claim and the broker call.
        # Track the task only through recording its answer, not the loop which owns it.
        task = asyncio.current_task()
        assert task is not None
        self._writers.add(task)
        self._idle.clear()
        try:
            yield
        finally:
            self._writers.discard(task)
            if not self._writers:
                self._idle.set()

    async def drain(self, seconds: float = 10) -> None:
        """One shared deadline including HTTP shutdown. Never retry an interrupted write."""
        self.begin_shutdown()
        assert self._shutdown_at is not None
        if self._writers:
            try:
                await asyncio.wait_for(self._idle.wait(), self._shutdown_at + seconds - monotonic())
            except TimeoutError:
                log.warning("Shutdown interrupted %d broker request(s)", len(self._writers))
        # _once can outlive the HTTP request that started it, including during preflight.
        remaining = {*self._writers, *self._sending.values()}
        for task in remaining:
            task.cancel()
        if remaining:
            _, pending = await asyncio.wait(remaining, timeout=1)
            if pending:
                raise RuntimeError("Broker tasks still active: refusing to close shared resources")

    @property
    def _at(self) -> str:
        """The broker the account is with, as the reader calls it."""
        broker = self._research.broker
        return broker.label if broker else wording.say("券商")

    def state(self) -> dict[str, Any]:
        """Whether orders can be submitted right now and, if not, the one thing standing in the way."""
        account, reason = self._research.account, None
        if self._demo:
            reason = no_orders()
        elif self._research.account_mode != "live":
            reason = wording.say("下单需要先在设置里接入券商账户。")
        elif self._research.data_mode != "live":
            reason = wording.say("每笔订单都要按当时的报价核对：请先在设置里接入行情数据。")
        elif account is None:
            reason = wording.say("这组 {broker} 凭证读不到交易账户，所以不能下单。", broker=self._at)
        elif not self._password_set():
            reason = wording.say("下单前需要先给看板设置访问密码。")
        elif not self._settings["trading"]["enabled"]:
            reason = wording.say("还没有在设置里开启“从看板提交订单”。")
        # An order in listed options asks for more: a switch of its own, a broker that takes such
        # orders and a market source that can price a contract at the moment it is checked.
        no_options = reason
        if no_options is None and not self._settings["trading"]["options"]:
            no_options = wording.say("还没有在设置里开启“从看板提交期权委托”。")
        elif no_options is None and not hasattr(self._research.broker, "submit_option_order"):
            no_options = wording.say(
                "{broker} 的账户不能从看板下期权单：请照卡片上的委托单到券商下单。", broker=self._at
            )
        elif no_options is None and not execution_options(self._research.market):
            no_options = wording.say("现在的行情源无法提供可用来核对期权委托的即时报价。")
        return {
            "enabled": reason is None,
            "reason": reason,
            "options": no_options is None,
            "options_reason": no_options,
            "broker": self._at,
            "paper": account["paper"] if account else None,
            # A working order's price can be changed only where the broker has a way to ask for it.
            "replaces": hasattr(self._research.broker, "replace_order"),
            "max_order_pct": self._settings["trading"]["max_order_pct"],
            # Whether an order confirmed in advance may be sent when its step comes due.
            "standing": reason is None and bool(self._settings["trading"]["standing"]),
            # The night session: whether this broker's extended-hours orders work in it
            # (``overnight``), and whether orders confirmed in advance are sent in it (``night``).
            "overnight": self.overnight(),
            "night": reason is None and self.night(),
            "night_reason": self.night_reason(),
        }

    def overnight(self) -> bool:
        """Whether the broker takes its extended-hours limit orders in the night session as well
        (20:00 to 4:00 in New York): then such an order may fill there whoever sent it and
        whenever, and everything said of one says so."""
        return hasattr(self._research.broker, "night_session")

    def night_reason(self) -> str | None:
        """Why orders confirmed in advance cannot be sent in the night session with this broker
        and this market source, whatever the reader switches on; None: they can."""
        if not self.overnight():
            return wording.say("{broker} 的账户这一版还没有接入夜盘。", broker=self._at)
        if not hasattr(self._research.market, "night_quotes"):
            return wording.say("现在的行情来源读不到夜盘自己的成交和报价，夜盘里判断不了价位。")
        return None

    def night(self) -> bool:
        """Whether an order confirmed in advance for the hours around the session is sent in the
        night session too: the reader switched that on, orders may be confirmed in advance at
        all, and the broker and the market source have a night to speak of."""
        trading = self._settings["trading"]
        switched = trading["enabled"] and trading["standing"] and trading["overnight"]
        return bool(switched) and self.night_reason() is None

    def _night_orders(self) -> list[dict[str, Any]]:
        """The orders on file that the night switch is about: those confirmed in advance for the
        hours around the session, still in service, of the kind that has a moment at night (a
        limit - a buy or a target), in this account."""
        account = self._research.account or {}
        return [
            row
            for watch in self._store.watchlist()
            for row in self._store.standing(watch["symbol"])
            if row["status"] == "armed"
            and row["account_id"] == account.get("id")
            and row["ticket"].get("extended_pct")
            and row["ticket"].get("type") == "limit"
        ]

    @staticmethod
    def _overnight_short(template: dict[str, Any], account: dict[str, Any]) -> list[str]:
        """A word for a buy confirmed in advance for the hours around the session that the account's
        overnight buying power would not cover now: sent there, the broker would turn it down
        (``broker_order`` holds it back first), though in the session it may go."""
        overnight = finite(account.get("overnight_buying_power"))
        limit = finite(template.get("limit_price"))
        if (
            template.get("side") != "buy"
            or not template.get("extended_pct")
            or overnight is None
            or not limit
        ):
            return []
        amount = (finite(template.get("shares")) or 0.0) * limit
        if amount <= overnight:
            return []
        return [
            wording.say(
                "这个账户现在的隔夜购买力只有 {power}，不够这笔约 {amount} 的买单：常规时段以外"
                "（盘前、盘后、夜盘）到价时它不会发出，这条预授权随之用掉，看板会立刻通知你；"
                "常规交易时段到价不受影响。想留着它在常规时段用，就把“盘前盘后到价”改成“不执行”。",
                power=f"{max(overnight, 0):,.0f}",
                amount=f"{amount:,.0f}",
            )
        ]

    def night_affected(self) -> list[str]:
        """Those orders (``_night_orders``), each in one line as the reader confirmed it."""
        return [
            wording.say(
                "{symbol}：{condition} → {order}",
                symbol=row["symbol"],
                condition=row["condition"],
                order=describe_standing(row["ticket"]),
            )
            for row in self._night_orders()
        ]

    def night_seen(self) -> str:
        """What the night switch reaches, as one word to compare by: the account and those orders.
        Whoever throws the switch hands back the word of the list they were shown, and it is
        thrown only if that is still the list."""
        account = self._research.account or {}
        # The very orders, not their wording: one taken back and confirmed again is another order.
        orders = [
            [row["id"], row["symbol"], row["step_id"], row["expires_at"], row["ticket"]]
            for row in self._night_orders()
        ]
        said = json.dumps([account.get("id"), account.get("paper"), orders], sort_keys=True, default=str)
        return hashlib.sha256(said.encode()).hexdigest()[:16]

    def _require_enabled(self) -> None:
        self._accepting()
        state = self.state()
        if not state["enabled"]:
            raise TradingRefused([state["reason"]], status=403)

    def _require_provider(self, provider: Broker, account: dict[str, Any]) -> None:
        active = self._research.account or {}
        if provider is not self._research.broker or (active.get("id"), active.get("paper")) != (
            account["id"],
            account["paper"],
        ):
            raise TradingRefused(
                [wording.say("券商或交易账户刚刚发生变化，请核对账户后重新预览。")], status=409
            )

    def _require_market(self, revision: int) -> None:
        if revision != self._research.market_revision:
            raise TradingRefused([wording.say("行情来源刚刚变更，请重新预览订单。")], status=409)

    def _require_current(self, now: Snapshot) -> None:
        self._require_provider(now.provider, now.account)
        self._require_market(now.market_revision)
        # A feed can downgrade on a permission response while the broker reviews a ticket.
        if now.quote and not execution_quotes(self._research.market):
            raise TradingRefused([wording.say("行情来源刚刚变更，请重新预览订单。")], status=409)

    async def _review_order(self, provider: Broker, request: dict[str, Any]) -> list[str]:
        review = getattr(provider, "review_order", None)
        if review is None:
            return []
        try:
            return await review(request)
        except SourceError as error:
            raise TradingRefused(
                [wording.say("券商未通过订单检查：{error}", error=error)], status=502
            ) from error

    # --- what the broker says this instant --------------------------------------------

    async def _account_now(self, symbol: str) -> Snapshot:
        """The account, what of ``symbol`` can be sold, the session and the price, read just now.

        The account is the broker's to describe; the price is the market source's, the one the
        reader has been looking at.
        """
        provider, market = self._research.broker, self._research.market
        revision = self._research.market_revision
        try:
            power_epoch = self._store.portfolio_order_epoch()
            if self._shares_power() and self._store.unresolved_orders():
                power_epoch = -1
            account, positions = await self._research.read_positions(provider)  # type: ignore[arg-type]
            epoch = self._store.exit_epoch(account["id"], account["paper"], symbol)
            options = [
                row for row in getattr(provider, "held_options", list)() if row["underlying"] == symbol
            ]
            working = await provider.open_orders(symbol)  # type: ignore[union-attr]
            read_clock = getattr(provider, "clock", None) or getattr(market, "clock", None)
            if read_clock is None:
                raise TradingRefused(
                    [wording.say("当前券商和行情源无法提供交易时段，不能下单。")], status=502
                )
            session = await read_clock()
            if not isinstance(session, dict) or not isinstance(session.get("open"), bool):
                raise TradingRefused([wording.say("读不到当前交易时段，不能下单。")], status=502)
        except SourceError as error:
            raise TradingRefused(
                [wording.say("读不到账户的最新状态，现在不能下单：{error}", error=error)], status=502
            ) from error
        try:
            # A source whose prices may not stand for an order's is not asked: no price, as when none is read.
            quote = (
                (await market.quotes([symbol])).get(symbol)  # type: ignore[union-attr]
                if execution_quotes(market)
                else None
            )
        except SourceError:
            quote = None  # an order that needs a price to be checked is refused; any other is told so
        if not execution_quotes(market):
            quote = None
        self._require_provider(provider, account)  # type: ignore[arg-type]
        self._require_market(revision)
        if market is not self._research.market:
            raise TradingRefused([wording.say("行情来源刚刚变更，请重新预览订单。")], status=409)
        held = next((position for position in positions if position["symbol"] == symbol), None) or {}
        shares = max(held.get("shares") or 0.0, 0.0)
        # Options of this stock the account holds, as that same reading of its positions listed them.
        # Shares under a call that was sold are promised to its buyer: they cannot be sold from under it.
        covering = LOT * sum(
            -row["contracts"] for row in options if row["kind"] == "call" and row["contracts"] < 0
        )
        free = held.get("available")  # the broker's own count where it gives one, else ours
        sellable = min(shares, free) if free is not None else shares - committed_to_sell(working) - covering
        position = {
            "shares": shares,
            "short": (held.get("shares") or 0) < 0,
            "sellable": max(sellable, 0.0),
            "market_value": max(held.get("market_value") or 0.0, 0.0),
            "covering": min(covering, shares),
            "counted": free is not None,  # whether ``sellable`` is the broker's own count
        }
        self._research.check_units(symbol, quote)
        return Snapshot(
            provider,
            account,
            position,
            working,
            session,
            quote,
            options,
            epoch,
            market_revision=revision,
            power_epoch=power_epoch,
        )

    def _allocation(self, symbol: str, ticket: dict, now: Snapshot) -> dict:
        try:
            return position_reviews.validate(
                self._store, self._research, symbol, ticket, now, bool(self.settling(symbol, now))
            )
        except (ValueError, KeyError, TypeError) as error:
            raise TradingRefused([position_reviews.stale()], status=409) from error

    async def _after_position_review(self, symbol: str, ticket: dict, now: Snapshot) -> Snapshot:
        """The broker may have taken time to review this split. Recheck before preview or dispatch."""
        if not ticket.get("position_review") or not getattr(now.provider, "review_order", None):
            return now
        latest = await self._account_now(symbol)
        self._require_current(now)
        if (latest.account["id"], latest.account["paper"]) != (now.account["id"], now.account["paper"]):
            raise TradingRefused([position_reviews.stale()], status=409)
        self._check(symbol, ticket, latest)
        return latest

    def _check(
        self,
        symbol: str,
        ticket: dict[str, Any],
        now: Snapshot,
        *,
        day_exit: bool = False,
        portfolio_id: str | None = None,
        watch_entry: bool = False,
    ) -> dict[str, Any]:
        if portfolio_id is None:
            self._portfolio_guard(symbol)
            if ticket.get("side") == "buy" and self._shares_power():
                price = finite(ticket.get("limit_price")) or finite((now.quote or {}).get("ask")) or math.inf
                self._portfolio_power(
                    now,
                    price * (finite(ticket.get("shares")) or 0.0),
                    own_watch=symbol if watch_entry else "",
                )
        elif (owner := self._store.portfolio_owner(symbol)) and owner["id"] != portfolio_id:
            raise TradingRefused([stale()], 409)
        if ticket.get("side") == "sell" and not day_exit:
            # Do not let a core sale consume this trade's incremental shares, especially
            # between the release of the bracket and its scheduled market exit.
            day = self._store.intraday_owner(symbol)
            if day and day["symbol"] == symbol and day["state"] != "armed":
                c = day["context"]
                if (c["account_id"], c["paper"]) == (now.account["id"], now.account["paper"]):
                    # Deduct other sales already resting, and reserve the incremental shares
                    # even in the interval after the bracket has released them at the broker.
                    legs = set(c.get("leg_ids", {}).values())
                    other = [
                        o
                        for o in now.working
                        if o["id"] not in legs and o.get("client_order_id") != c["entry_id"]
                    ]
                    room = min(
                        c["baseline"], now.position["shares"] - c.get("remaining", c["ticket"]["shares"])
                    )
                    room -= committed_to_sell(other) + now.position["covering"]
                    if (finite(ticket.get("shares")) or 0) > max(0, room):
                        raise TradingRefused(
                            [
                                wording.say(
                                    "这笔卖单会动用单独授权的日内仓。扣除日内预留、其他卖单和期权占用，"
                                    "按这项限制最多可卖 {shares} 股。建议等日内原单结束后再评估。",
                                    shares=math.floor(max(0, min(room, now.position["sellable"]))),
                                )
                            ]
                        )
        if ticket.get("side") == "sell" and (pending := self.settling(symbol, now)):
            free = self._in_reach(now, {"left_out": max(0, now.position["shares"] - pending["shares"])})
            if (finite(ticket.get("shares")) or 0) > free:
                raise TradingRefused(
                    [
                        wording.say(
                            "有 {reserved} 股可能正在交割。扣除预留和已有委托后，"
                            "按这项限制最多可卖 {free} 股。"
                            "建议等交割回执和剩余股数核实后再预览。",
                            reserved=pending["shares"],
                            free=math.floor(free),
                        )
                    ],
                    status=409,
                )
        if (ref := ticket.get("plan_stop")) is not None:
            latest = self._store.latest_advisory(symbol)
            aid, sid = ref["advisory_id"], ref["step_id"]
            if (
                not latest
                or latest["id"] != aid
                or not self._live(aid, sid)
                or stop_of(latest["analysis"].get("plan"), sid) is None
                or self._store.plan_states(aid).get(sid, {}).get("status") in ("skipped", "done")
                or ticket["side"] != "sell"
            ):
                raise TradingRefused([wording.say("这条止损已变更，请刷新计划并重新拟单。")], status=409)
            cover, _ = self._stood_in({**ref, "symbol": symbol, "ticket": ticket}, now)
            if (finite(ticket.get("shares")) or 0) > self._in_reach(now, cover):
                raise TradingRefused(
                    [wording.say("这张计划止损单超过当前未受保护且可卖的股数，请刷新计划并重新拟单。")],
                    status=409,
                )
        request, problems = broker_order(
            symbol,
            ticket,
            quote=now.quote,
            account=now.account,
            position=now.position,
            market_open=bool(now.session["open"]),
            max_order_pct=self._settings["trading"]["max_order_pct"],
        )
        if problems:
            raise TradingRefused(problems)
        if refusal := getattr(now.provider, "unsupported", lambda _: None)(request):
            raise TradingRefused([refusal])  # an order this broker has no way to take is not offered to it
        return request

    def _record_found(self, row: dict[str, Any], found: dict[str, Any]) -> str:
        """Record the broker order or the original approval without promoting an unfinished request."""
        status, broker_id = found.get("status"), found.get("id")
        if not broker_id or not status or status in ("pending", "unknown"):
            return row["status"]
        if status == "awaiting_approval":
            if row["status"] != status:
                self._store.settle_order(
                    row["client_order_id"],
                    status,
                    approval_id=broker_id,
                    detail=approval_wait(),
                    expected=row["status"],
                )
            return status
        outcome = "rejected" if status == "rejected" else "submitted"
        # A rejection of the approval may repeat the approval id rather than name an order.
        order_id = broker_id if broker_id != row.get("approval_id") else None
        detail = (
            str(found.get("detail") or wording.say("{broker} 拒绝了这笔订单", broker=self._at))
            if outcome == "rejected"
            else wording.say("核对后确认已提交")
        )
        changed = self._store.settle_order(
            row["client_order_id"],
            outcome,
            broker_order_id=order_id,
            detail=detail,
            summary=describe(row["request"]) if outcome == "submitted" else "",
            expected=row["status"],
        )
        if changed:
            self._store.log(
                "trade", wording.say("{symbol} 的订单经核对：{detail}", symbol=row["symbol"], detail=detail)
            )
        return outcome

    @staticmethod
    def _same_account(row: dict, account: dict) -> bool:
        return bool(row["account_id"]) and (row["account_id"], row["paper"]) == (
            account.get("id"),
            account.get("paper"),
        )

    async def _lookup(self, order: dict, provider: Broker | None) -> dict | None:
        """Read only the original request, including after approval. A stream event, the page
        and the clock may all ask at once. A concurrent check leaves the request blocked."""
        key = order["client_order_id"]
        if not provider or key in self._looking or key in self._dispatching:
            return None
        if provider is not self._research.broker or not self._same_account(
            order, self._research.account or {}
        ):
            return None
        self._looking.add(key)
        try:
            approval = order.get("approval_id")
            if order["status"] == "awaiting_approval":
                lookup = getattr(provider, "find_approval", None)
                found = await lookup(approval) if lookup and approval else None
            else:
                # Once the approval yields an order its ref_id is the approval id.
                found = await provider.find_order(approval or key)
        except SourceError:
            return None
        finally:
            self._looking.discard(key)
        if (
            not found
            or not found.get("id")
            or found.get("status") == "approved"
            or provider is not self._research.broker
            or not self._same_account(order, self._research.account or {})
            or found.get("client_order_id") not in (None, approval or key)
            or (order.get("broker_order_id") and order["broker_order_id"] != found["id"])
            or ("legs" not in order["request"] and found.get("symbol") not in (None, order["symbol"]))
            or (
                approval
                and found["id"] == approval
                and found.get("status") not in ("awaiting_approval", "rejected")
            )
        ):
            return None
        if order["status"] != "submitted":
            self._record_found(order, found)
        return found

    async def _unsettled(
        self, symbol: str, provider: Broker | None, account: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Reconcile this account's unfinished requests using only their original identities."""
        rows = self._store.unresolved_orders(symbol)
        for row in rows:
            if self._same_account(row, account):
                await self._lookup(row, provider)
        return [
            row for row in self._store.unresolved_orders(symbol) if row["account_id"] == account.get("id")
        ]

    async def _refuse_while_unsettled(self, symbol: str, provider: Broker, account: dict[str, Any]) -> None:
        rows = await self._unsettled(symbol, provider, account)
        if any(row["status"] == "awaiting_approval" for row in rows):
            raise TradingRefused(
                [wording.say("{symbol} 有一笔订单待审批。{wait}", symbol=symbol, wait=approval_wait())],
                status=409,
            )
        if rows:
            raise TradingRefused(
                [
                    wording.say(
                        "{symbol} 有一笔订单正在提交或结果未知。先到 {broker} 核对它，再从看板提交新的订单。",
                        symbol=symbol,
                        broker=self._at,
                    )
                ],
                status=409,
            )
        if elsewhere := self._unsettled_elsewhere(symbol, account):
            raise TradingRefused(
                [
                    wording.say(
                        "{symbol} 有一笔在另一个账户（尾号 {account}）下提交的订单还没有结果。"
                        "有结果之前，这只股票不能再从看板下单：请先在设置里接回那个账户，在那里把它查明。",
                        symbol=symbol,
                        account=elsewhere[0]["account_id"][-6:],
                    )
                ],
                status=409,
            )

        if self._store.standing_blocked(symbol):
            raise TradingRefused(
                [wording.say("原订单结果未知，同一股票的新订单已暂停。请到原券商账户核实，切勿重复下单。")],
                status=409,
            )

    def _unsettled_elsewhere(self, symbol: str, account: dict[str, Any]) -> list[dict[str, Any]]:
        """This stock's unfinished requests that were sent under another account than the one in use.

        What became of such an order is no better known for the keys having changed, so it goes on
        keeping the stock from every further order. It cannot be settled from here: an order is
        asked after, and dismissed after one more lookup, only in the account it was sent to, so
        the reader is told to connect that account again. A row that names no account was written
        before orders recorded theirs; there is no account to go back to for it, and it is left be.
        """
        return [
            row
            for row in self._store.unresolved_orders(symbol)
            if row["account_id"] and row["account_id"] != account.get("id")
        ]

    # --- the two steps of an order ----------------------------------------------------

    # --- A separate scoped authorisation per installed, signed program. ---

    def _parallel(self) -> portfolio.Board:
        if self.portfolios is None:
            raise TradingRefused([stale()], 409)
        return self.portfolios

    def _models_allowed(self) -> bool:
        return roles.may_use_jev(self._settings["team"], "intraday")

    def _program_source(self, provider: Any, market: Any) -> None:
        self._intraday_source(provider)
        if (
            provider is not self._research.broker
            or market is not self._research.market
            or not all(hasattr(provider, n) for n in ("portfolio_option_conflict", "intraday_calendar"))
            or not hasattr(market, "portfolio_tape")
        ):
            raise TradingRefused([stale()], 409)

    def _portfolio_plan(self, key: str, revision: str, funds: clips.Funds) -> wire.Program:
        try:
            p = wire.program(self._parallel().root, key, utcnow(), check_history=True)
        except (ValueError, OverflowError, OSError):
            raise TradingRefused(
                [wording.say("策略文件、回测或模型版本无法核实，请先检查配置。")], 409
            ) from None
        if (
            revision != p.revision
            or funds.capital > p.profile.capital
            or any(g["strategy"] == key for g in self._store.portfolio_grants())
            or any(r["strategy"] == key for r in self._store.portfolio_open())
        ):
            raise TradingRefused([stale()], 409)
        if any(r.uses_model for r in p.contract.groups) and not self._models_allowed():
            raise TradingRefused([wording.say("交易员的决策模型权限已关闭，不能授权这套策略。")], 403)
        return p

    async def prepare_portfolio(self, key: str, revision: str, funds: clips.Funds, session: str) -> dict:
        self._accepting()
        p = self._portfolio_plan(key, revision, funds)
        account, paper, broker, market = await self.intraday_account()
        if paper or not session:
            raise TradingRefused([wording.say("并行授权仅适用于已登录的实盘账户。")], 403)
        self._program_source(broker, market)
        token = f"parallel-{uuid.uuid4().hex}"
        scope = p.terms()
        funding = funds.model_dump()
        priority = self._parallel().priority()
        if key not in priority["keys"]:
            raise TradingRefused([stale()], 409)
        challenge = f"LIVE {key} {account[-4:]}"
        agreement = clips.terms(account, scope, funding)
        snap = Snapshot(
            broker,
            {"id": account, "paper": False},
            {},
            [],
            {},
            None,
            [],
            0,
            market_revision=self._research.market_revision,
        )
        self._hold(
            token,
            "portfolio",
            snap,
            symbol=f"program/{key}",
            market=market,
            funding=funding,
            scope=scope,
            terms=agreement,
            priority=priority,
            challenge=challenge,
            session=session,
        )
        return dict(
            confirmation=token,
            challenge=challenge,
            account=account[-4:],
            broker=broker.label,
            live=True,
            expires_in=int(CONFIRM_SECONDS),
            terms=agreement,
            funding=funding,
            priority=priority,
            **scope,
            cancel=clips.CANCEL_AFTER,
            window=clips.WINDOW,
            prepare=clips.PREPARE,
            grace=clips.GRACE,
            conflict=clips.CONFLICT,
        )

    async def authorise_portfolio(
        self, key: str, token: str, answer: str, session: str, valid: Callable[[], bool]
    ) -> dict:
        self._accepting()
        prepared = self._prepared.get(token)
        if (
            not prepared
            or prepared.get("session") != session
            or not session
            or not valid()
            or prepared.get("challenge") != answer
            or prepared.get("symbol") != f"program/{key}"
        ):
            raise TradingRefused([stale()], 409)

        async def sign(_: str, held: dict) -> dict:
            account, paper, broker, market = await self.intraday_account()
            self._program_source(broker, market)
            self._require_market(held["market_revision"])
            funding = held["funding"]
            p = self._portfolio_plan(key, held["scope"]["revision"], clips.Funds.model_validate(funding))
            if (
                paper
                or not valid()
                or (account, broker, market) != (held["account_id"], held["provider"], held["market"])
                or p.terms() != held["scope"]
                or self._parallel().priority() != held["priority"]
                or held["terms"] != clips.terms(account, p.terms(), funding)
                or held["expires"] < time.monotonic()
            ):
                raise TradingRefused([stale()], 409)
            grant = dict(
                id=uuid.uuid4().hex,
                strategy=key,
                account_id=account,
                paper=False,
                funding=funding,
                terms=held["terms"],
                context=held["scope"],
                signed_at=utcnow().isoformat(),
            )
            grant["seal"] = self.portfolio_seal(grant["id"], grant["terms"]) if self.portfolio_seal else ""
            if not self._store.portfolio_authorise(grant):
                raise TradingRefused([stale()], 409)
            return {"key": key, "grant": grant["id"]}

        def spent(*_) -> dict:
            raise TradingRefused([stale()], 409)

        return await self._once(f"program/{key}", token, "portfolio", sign, spent)

    def _portfolio_guard(self, symbol: str) -> None:
        if self._store.portfolio_owner(symbol):
            raise TradingRefused(
                [wording.say("这只股票由一笔独立授权的日内交易占用，请先在并行策略中核对。")], 409
            )

    def _shares_power(self) -> bool:
        # A pause retires the grant, not a buy still awaiting its original receipt.
        return bool(
            self.portfolios
            and (
                self._store.portfolio_open()
                or self._store.intraday_tracks()
                or any(row["context"].get("track") for row in self._store.intraday_positions())
            )
        )

    def _portfolio_power(self, now: Snapshot, amount: float, *, own_watch: str = "") -> None:
        if (
            self._shares_power()
            and amount > float(self._parallel().funds(now.account, own_watch=own_watch)) + 1.0e-7
        ):
            raise TradingRefused([wording.say("扣除其他日内策略预留资金后，购买力不足。")], 409)

    def _shared_order(self, now: Snapshot, record: dict, *, watch: bool = False) -> None:
        """Last synchronous check before the common durable order claim.

        A review may have awaited a broker while another symbol spent the buying
        power we read. Reject a stale purchasing snapshot without holding up sales.
        """
        self._accepting()
        self._portfolio_guard(record["symbol"])
        if not self._shares_power():
            return
        order = record["request"]
        quantity = float(order["qty"])
        if legs := order.get("legs"):
            cost = float(order["limit_price"])
            if len(legs) == 1 and legs[0]["side"] == "sell":
                cost = legs[0]["strike"] if order["use"] == "cash_secured_put" else 0.0
            amount = quantity * LOT * max(cost, 0.0)
        elif order["side"] == "buy":
            price = finite(order.get("limit_price")) or max(
                finite(order.get("stop_price")) or 0.0,
                finite((now.quote or {}).get("ask")) or finite((now.quote or {}).get("price")) or math.inf,
            )
            amount = price * quantity
            if order.get("replaces"):
                prior = self._resting(now.working, order["replaces"])
                if not prior or prior["side"] != "buy":
                    raise TradingRefused([stale()], 409)
                previous = finite(prior.get("limit_price")) or 0.0
                amount = max(0.0, price - previous) * max(
                    0.0, quantity - (finite(prior.get("filled")) or 0.0)
                )
        else:
            return
        if amount > 0:
            if (
                now.power_epoch != self._store.portfolio_order_epoch()
                or now.account["id"] != record["account_id"]
            ):
                raise TradingRefused([stale()], 409)
            self._portfolio_power(now, amount, own_watch=record["symbol"] if watch else "")

    def _watch_priority(self, row: dict, now: Snapshot) -> None:
        if not self.portfolios or not row["context"].get("mandate_id") or not self._store.portfolio_grants():
            return
        # Only an automatic, unsent entry can yield. Never touch a live bracket or a manual ticket.
        items, _ = self.portfolios.candidates(utcnow(), self._models_allowed())
        if (
            items
            and not now.working
            and not now.options
            and not now.position["shares"]
            and not self._store.portfolio_core(row["symbol"])
            and self.portfolios.preferred(items, row["symbol"], now.account, utcnow())
            not in (None, row["context"].get("track", feeds.WATCH))
        ):
            raise TradingRefused([wording.say("同股机会按当前排序让给优先级更高的策略，本次不入场。")], 409)

    def _portfolio_authority(self, row: dict, now: Snapshot, market: Any, *, buy: bool = False) -> dict:
        self._require_standing()
        self._require_current(now)
        self._program_source(now.provider, market)
        grant = self._store.portfolio_grant(row["grant_id"])
        c = row["context"]
        if (
            not grant
            or grant["revoked_at"]
            or grant["strategy"] != row["strategy"]
            or now.account.get("paper") is not False
            or c["paper"]
            or not now.session.get("open")
            or grant["account_id"] != row["account_id"]
            or now.account["id"] != c["account_id"]
            or row["account_id"] != c["account_id"]
            or str(market_day(utcnow())) != row["day"]
            or not c["open"] <= self._portfolio_clocks[row["id"]].read() < c["close"]
            or c["offer"]["symbol"] != row["symbol"]
            or c["offer"]["id"] != row["signal"]
        ):
            raise TradingRefused([stale()], 409)
        if self.portfolio_seal and (
            not grant["seal"] or self.portfolio_seal(grant["id"], grant["terms"]) != grant["seal"]
        ):
            raise TradingRefused([stale()], 409)
        p = portfolio.locked(grant)
        if buy:
            if grant["paused_at"] or c["boot"] != self._parallel().boot:
                raise TradingRefused([stale()], 409)
            p.validate(utcnow())
            if any(r.uses_model for r in p.contract.groups) and not self._models_allowed():
                raise TradingRefused([stale()], 409)
        return grant

    def _portfolio_check_buy(self, row: dict, now: Snapshot, grant: dict, rule: wire.Bounds) -> bool:
        board = self._parallel()
        c = row["context"]
        initial = "version" not in row
        if self._store.portfolio_core(row["symbol"]) or not clips.risk_ok(
            grant,
            self._store.portfolio_today(row["day"]),
            self._store.portfolio_open(),
            rule,
            c,
            initial=initial,
            at=utcnow().timestamp(),
        ):
            return False
        if initial:
            items, _ = board.candidates(utcnow(), self._models_allowed())
            if not any(a.grant["id"] == grant["id"] and a.item.model_dump() == c["offer"] for a in items):
                return False
            if board.preferred(items, row["symbol"], now.account, utcnow()) != row["strategy"]:
                return False
            old = self._store.intraday_owner(row["symbol"])
            if old and old["symbol"] == row["symbol"]:
                # Never displace a claimed entry. An unsent recurring nomination
                # may yield with the same CAS used for all other watch transitions.
                if old["state"] != "armed" or not old["context"].get("mandate_id"):
                    return False
                if abs(old["context"]["due"] - c["offer"]["decision"]) > clips.CONFLICT:
                    return False
                c["yields"] = old["id"]
        else:
            p = wire.program(board.root, row["strategy"], utcnow())
            if p.terms() != grant["context"]:
                return False
            frame = wire.bulletin(board.root, p, utcnow(), clock=utcnow)
            if frame.roster != c["roster"] or not any(o.model_dump() == c["offer"] for o in frame.offers):
                return False
        return True

    async def _portfolio_snapshot(self, row: dict, market: Any, *, buy: bool) -> Snapshot:
        c, name = row["context"], row["symbol"]
        provider = self._research.broker
        self._require_standing()
        self._program_source(provider, market)
        if (self._research.account or {}).get("id") != row["account_id"]:
            raise TradingRefused([stale()], 409)
        if not c["open"] - clips.PREPARE <= self._portfolio_clocks[row["id"]].read() < c["close"]:
            raise TradingRefused([stale()], 409)
        if buy and not c.get("children"):
            day = market_day(utcnow())
            if await provider.intraday_calendar(day, day) != [(c["open"], c["close"])]:
                raise TradingRefused([stale()], 409)
        if await provider.portfolio_option_conflict(name):
            raise TradingRefused([stale()], 409)
        now = await self._account_now(name)
        if now.provider is not provider:
            raise TradingRefused([stale()], 409)
        await self._refuse_while_unsettled(name, now.provider, now.account)
        self._portfolio_authority(row, now, market, buy=buy)
        if self.settling(name, now):
            raise TradingRefused([stale()], 409)
        return now

    async def _portfolio_dispatch(
        self, row: dict, rule: wire.Bounds, slot: clips.Slot, clock: _PortfolioClock
    ) -> None:
        """Read the account, clock and book anew. No await between the durable claim and dispatch.

        Keep the original deadline through every await. Setting the clock back cannot extend it.
        """
        market = self._research.market
        buying = slot.kind == "buy"
        c, name = row["context"], row["symbol"]
        start = clock.read()
        if clock.elapsed() >= slot.end:
            raise ValueError("missed")
        if start < slot.at - clips.PREPARE:
            raise ValueError("slot")
        prior = clips.prior(c, buying)
        volume = 0
        if prior and slot.kind != "fallback":
            until = min(start, slot.at - 1)
            if until > prior["settled"]:
                volume = (await market.portfolio_tape(name, prior["settled"], until))["volume"]
        now = await self._portfolio_snapshot(row, market, buy=buying)
        if not clips.matching(c, now):
            raise ValueError("position")
        # Event-loop timers can wake just before the requested instant. Recheck
        # the clock outside the cash lock, without extending the original window
        # or spinning on a delay rounded down to zero by a millisecond timer.
        while (delay := slot.at - clock.read()) > 0:
            if delay > slot.at - start or clock.elapsed() + delay >= slot.end:
                raise ValueError("clock")
            await asyncio.sleep(max(delay, 0.001))

        # Calendar, order inventory and the account can be read while
        # other symbols prepare. Quotes and cash are checked at dispatch.
        async def finish():
            epoch = now.power_epoch
            snap = now
            if buying:
                if epoch != self._store.portfolio_order_epoch():
                    # Another child or a manual order took its place first.
                    epoch = self._store.portfolio_order_epoch()
                    account = await now.provider.account()
                    self._require_provider(now.provider, account)
                    if account.get("id") != now.account["id"] or account.get("paper") is not False:
                        raise ValueError("account")
                    snap = snap._replace(account=account, power_epoch=epoch)
                if any(o["account_id"] == row["account_id"] for o in self._store.unresolved_orders()):
                    raise ValueError("uncertain power")
            if not slot.at <= clock.read() < slot.end or clock.elapsed() >= slot.end:
                raise ValueError("missed")
            if start < slot.at or snap is not now:
                snap = snap._replace(quote=(await market.quotes([name])).get(name))
            snap = await self._firm_book(snap, market, name, rule, slot, clock)
            await self._portfolio_place(row, rule, slot, market, snap, start, volume, clock)

        if buying:
            async with self._portfolio_cash:
                await finish()
        else:
            await finish()

    async def _firm_book(
        self,
        snap: Snapshot,
        market: Any,
        name: str,
        rule: wire.Bounds,
        slot: clips.Slot,
        clock: _PortfolioClock,
    ) -> Snapshot:
        """Read the SIP book again while it is locked or crossed, and only inside the slice's window.

        The replay only ever takes a firm two-sided book. A quote that flickers to bid == ask for a
        few milliseconds at the decision instant must not end the day's entry when a firm book is
        there a moment later. Nothing else is retried: a stale, wide, thin or too dear book still
        ends the slice, and `_portfolio_place` checks whatever is returned in full.
        """
        for _ in range(math.ceil(clips.WINDOW / BOOK_PAUSE)):
            try:
                clips.book(snap.quote, rule, clock.read())
                return snap
            except ValueError as error:
                if str(error) != "book" or clock.elapsed() + BOOK_PAUSE >= slot.end:
                    return snap
            await asyncio.sleep(BOOK_PAUSE)
            if clock.read() >= slot.end or clock.elapsed() >= slot.end:
                return snap
            snap = snap._replace(quote=(await market.quotes([name])).get(name))
        return snap

    async def _portfolio_place(
        self,
        row: dict,
        rule: wire.Bounds,
        slot: clips.Slot,
        market: Any,
        now: Snapshot,
        start: float,
        volume: int,
        clock: _PortfolioClock,
    ) -> None:
        c, name = row["context"], row["symbol"]
        buying = slot.kind == "buy"
        epoch = now.power_epoch
        self._portfolio_authority(row, now, market, buy=buying)
        # The receipt and quantity are checked against the position, which
        # itself can never create shares to sell. Never size up on a retry.
        stamp = clock.read()
        if (
            not slot.at <= stamp < slot.end
            or stamp - start > clips.PREPARE + clips.WINDOW
            or clock.elapsed() >= slot.end
        ):
            raise ValueError("missed")
        q = now.quote or {}
        ticket = clips.quantity(c, rule, slot, q, stamp, volume)
        client = f"clip-{uuid.uuid4().hex}"
        request = self._check(name, ticket, now, portfolio_id=row["id"]) | {"client_order_id": client}
        if await self._review_order(now.provider, request):
            raise ValueError("new warning")
        grant = self._portfolio_authority(row, now, market, buy=buying)
        if buying:
            free = self._parallel().funds(now.account, except_symbol=name, decision=c["offer"]["decision"])
            if (
                free < float(clips.commitment(c)) - c["spent"] - 1.0e-7
                or epoch != self._store.portfolio_order_epoch()
            ):
                raise ValueError("power")
        stamp = clock.read()
        clips.book(q, rule, stamp)
        clips.claim(c, rule, slot, ticket, client, stamp, volume)
        record = dict(
            symbol=name, client_order_id=client, request=request, paper=False, account_id=row["account_id"]
        )
        c["issue"] = ""

        def authorised() -> bool:
            if buying and not self._portfolio_check_buy(row, now, grant, rule):
                return False
            self._portfolio_authority(row, now, market, buy=buying)
            at = clock.read()
            clips.book(q, rule, at)
            if buying and epoch != self._store.portfolio_order_epoch():
                return False
            # The last word before the claim. Raising rolls the transaction back.
            if (
                not slot.at <= at < slot.end
                or at - start > clips.PREPARE + clips.WINDOW
                or clock.elapsed() >= slot.end
            ):
                raise ValueError("missed")
            return True

        if not self._store.portfolio_step(
            row, "entry" if buying else "exiting", c, record=record, check=authorised
        ):
            raise TradingRefused([stale()], 409)
        # The commit waits for the disk. If the window closed meanwhile, nothing has left yet and
        # nothing will. No await stands between this check and the call that sends the order.
        if not slot.at <= clock.read() < slot.end or clock.elapsed() >= slot.end:
            self._portfolio_unsent(row["id"], rule, slot, client)
            return
        await self._send(now.provider, now.account, name, request)

    def _portfolio_unsent(self, ident: str, rule: wire.Bounds, slot: clips.Slot, client: str) -> None:
        """Release a claim that was never sent. Keep every deadline that passed during the commit."""
        row = self._store.portfolio_position(ident)
        c = row["context"]
        if c["children"][-1]["client"] != client:
            raise ValueError("child")
        c["children"].pop()
        c["issue"] = "window"
        state = "holding" if c["left"] else "miss"
        if slot.kind == "fallback":
            c.update(fallback_expired=True, issue="residual")
            state = "blocked"
        elif c["left"]:
            clips.miss(c, rule, slot, "window")
            clock = self._portfolio_clocks[ident]
            clock.read()
            clips.expire(c, rule, clock.elapsed())
            if c.get("fallback_expired"):
                c.update(issue="residual", done_buying=True)
                state = "blocked"
            elif (
                slot.kind == "buy"
                and (following := clips.next_slot(c, rule, clock.elapsed(), True))
                and following.kind != "buy"
            ):
                c["done_buying"] = True
        self._store.portfolio_unsent(
            row, state, c, client, wording.say("已错过本批的下单时间窗，本批未发出委托。")
        )

    async def _portfolio_reconcile(self, row: dict) -> None:
        """Read the original child even without trading authority. Never resubmit on silence."""
        c = row["context"]
        k = clips.latest(c)
        if not k:
            return
        broker = self._research.broker
        record = self._store.order(k["client"])
        if not record or not self._store.portfolio_child(k["client"]):
            raise ValueError("child")
        clock = self._portfolio_clocks[row["id"]]
        if record["status"] == "rejected":
            stamp = clock.read()
            clips.while_pending(c, clock.elapsed())
            clips.rejected(c, stamp)
        else:
            if getattr(broker, "name", "") != "alpaca":
                raise ValueError("provider")
            account = await broker.account()
            self._require_provider(broker, account)
            if account.get("id") != row["account_id"] or account.get("paper") is not False:
                raise ValueError("account")
            receipt = await self._intraday_receipt(broker, row, k["client"])
            self._require_provider(broker, account)
            stamp = clock.read()
            clips.while_pending(c, clock.elapsed())
            clips.reconcile(c, row["symbol"], receipt, stamp)
            if k["status"] == "rejected" and k["side"] == "buy":
                c["done_buying"] = True
        at = clock.read()
        state = clips.outcome(c)
        c["issue"] = ""
        if not clips.latest(c):
            if state == "blocked":
                c["issue"] = "residual"
            elif k["status"] != "filled":
                c["issue"] = "partial" if k["filled"] else "empty"
            self._store.portfolio_step(row, state, c)
            return
        if k["cancel"] or k["kind"] == "fallback" or k["status"] == "pending_cancel":
            if at - (k["cancel"] or k["sent"]) >= clips.RECEIPT_WAIT:
                c["issue"] = "unsettled"
                state = "blocked"
        elif at - k["sent"] >= clips.CANCEL_AFTER:
            market = self._research.market
            try:
                snap = await self._portfolio_snapshot(row, market, buy=False)
                if not clips.matching(c, snap, cancelling=True):
                    raise ValueError("orders")
                k["cancel"] = clock.read()
                clips.while_pending(c, clock.elapsed())
                if not self._store.portfolio_step(
                    row,
                    "cancelling",
                    c,
                    cancelling=True,
                    check=lambda: bool(self._portfolio_authority(row, snap, market)),
                ):
                    return
            except Exception:
                k["cancel"] = None
                clock.read()
                clips.while_pending(c, clock.elapsed())
                c["issue"] = "cancel_blocked"
                self._store.portfolio_step(row, "blocked", c)
                return
            # Any interruption from this point, including before the HTTP request,
            # leaves the claim on file. Only an original receipt can release it.
            with self._writing():
                await snap.provider.cancel_order(k["order"])
            return
        if c != self._store.portfolio_position(row["id"])["context"] or state != row["state"]:
            self._store.portfolio_step(row, state, c)

    async def _portfolio_protect(self, row: dict, r: wire.Bounds) -> None:
        c = row["context"]
        at = utcnow().timestamp()
        if not (c["left"] and (r.stop_bp or r.target_bp) and not c.get("trigger") and at < c["exit_start"]):
            return
        if at - c.get("guard_checked", 0) < 1.0 or c["exit_start"] - at <= clips.PREPARE:
            return
        market = self._research.market
        self._program_source(self._research.broker, market)
        c["guard_checked"] = at
        start = max(c["first_fill"], c.get("guard_at", 0) - 4.0)
        # A transport outage must not leave us continually querying an
        # unbounded, unreadable interval at the expense of the next exit.
        if at - start > 30:
            c.update(done_buying=True, issue="guard", guard_gap=True)
            start = at - 30
        if at <= start:
            return
        async with asyncio.timeout(min(2.5, c["exit_start"] - at - clips.PREPARE)):
            hits = await market.portfolio_tape(row["symbol"], start, at, stop=c["stop"], target=c["target"])
        if market is not self._research.market:
            raise ValueError("source")
        c["guard_at"] = at
        if hits.get("gap"):
            c.update(done_buying=True, issue="guard", guard_gap=True)
        if hits.get("cross"):
            clips.crossed(c, hits["cross"], utcnow().timestamp(), r)
            c["evidence"] = hits

    async def _portfolio_manage(self, row: dict) -> tuple[dict, wire.Bounds, clips.Slot] | None:
        """Reconcile or monitor a position, returning the exact slice ready for checks."""
        c = row["context"]
        if clips.latest(c):
            await self._portfolio_reconcile(row)
            return
        clock = self._portfolio_clocks[row["id"]]
        at = clock.read()
        grant = self._store.portfolio_grant(row["grant_id"])
        suspended = (
            not grant
            or grant["revoked_at"]
            or not self.state()["enabled"]
            or not self._settings["trading"]["standing"]
        )
        if not suspended:
            r = portfolio.locked(grant).group(c["offer"]["group"])
            if row["state"] == "blocked" and c.get("issue") == "residual":
                # A position blocked after expiry by an earlier release stays blocked.
                c["fallback_expired"] = True
            if grant["paused_at"] or (r.uses_model and not self._models_allowed()):
                c["done_buying"] = True
            # Even after close, tell the reader which exits went by while a receipt was outstanding.
            clips.expire(c, r, clock.elapsed())
        if suspended or row["day"] != str(market_day(utcnow())) or at >= c["close"]:
            c.update(issue="suspended", done_buying=True)
            if row["state"] != "blocked" or c != self._store.portfolio_position(row["id"])["context"]:
                self._store.portfolio_step(row, "blocked", c)
            return
        if c["boot"] != self._parallel().boot:
            c["done_buying"] = True
        try:
            if not c.get("fallback_expired"):
                await self._portfolio_protect(row, r)
        except Exception:
            # An unread protective interval never proves an exit. Stop buying,
            # report the gap, revisit it and keep the already confirmed timed sale.
            c.update(done_buying=True, issue="guard", guard_gap=True)
        at = clock.read()
        clips.expire(c, r, clock.elapsed())
        slot = clips.next_slot(c, r, at, True)
        if slot is None or at >= slot.end:
            c.update(issue="residual", done_buying=True, fallback_expired=True)
            if row["state"] != "blocked" or c != self._store.portfolio_position(row["id"])["context"]:
                self._store.portfolio_step(row, "blocked", c)
            return
        if slot.kind != "buy" and c["bought"] < c["goal"]:
            # The last buy window can pass without a new receipt. Record that
            # transition once, even if the next sell is still hours away.
            c["done_buying"] = True
        if at >= slot.at - clips.PREPARE:
            # Neither a failed check nor an interruption may erase a trigger, a gap or a missed slice.
            if c.get("trigger") or c.get("guard_gap") or c.get("missed"):
                saved = self._store.portfolio_position(row["id"])["context"]
                if any(c.get(k) != saved.get(k) for k in ("trigger", "guard_gap", "missed")):
                    if not self._store.portfolio_step(row, "holding", c):
                        return
                    row = self._store.portfolio_position(row["id"])
            return row, r, slot
        if at - c.get("mark_checked", 0) > 30 and at + 3 < slot.at and not c.get("trigger"):
            c["mark_checked"] = at
            try:
                market = self._research.market
                self._program_source(self._research.broker, market)
                q = (await market.quotes([row["symbol"]])).get(row["symbol"])
                bid, _, stamp = clips.book(q, r, utcnow().timestamp())
                if market is not self._research.market:
                    raise ValueError("market")
                c.update(mark=bid, mark_at=stamp)
            except Exception:
                c.update(mark=None, mark_at=None)
        if c != self._store.portfolio_position(row["id"])["context"]:
            self._store.portfolio_step(row, "holding", c)

    def _portfolio_failure(
        self, original: dict, reason: str, *, initial: bool, attempted: clips.Slot | None = None
    ) -> None:
        current = self._store.portfolio_position(original["id"])
        clock = self._portfolio_clocks[original["id"]]
        at = clock.read()
        if not current:
            if initial:
                self._store.portfolio_miss(original, original["context"] | {"issue": reason})
            return
        if current["state"] in clips.FINAL:
            return
        c = current["context"]
        if k := clips.latest(c):
            clips.while_pending(c, clock.elapsed())
            record = self._store.order(k["client"])
            if record and record["status"] == "rejected":
                clips.rejected(c, at)
                self._store.portfolio_step(current, clips.outcome(c), c | {"issue": "refused"})
            elif (
                c["issue"] != "unsettled"
                or current["state"] != "blocked"
                or c != self._store.portfolio_position(current["id"])["context"]
            ):
                self._store.portfolio_step(
                    current, "blocked", c | {"issue": "unsettled", "done_buying": True}
                )
            return
        if current["version"] != original.get("version"):
            return
        grant = self._store.portfolio_grant(current["grant_id"])
        if not grant:
            return
        rule = portfolio.locked(grant).group(c["offer"]["group"])
        # A slow check may end in the next slice's preparation period. Only
        # the attempted slice failed. Never consume its successor on that basis.
        if attempted:
            clips.miss(c, rule, attempted, reason)
        # That check may also have outlasted later windows. Count them before the buying ends.
        clips.expire(c, rule, clock.elapsed())
        slot = clips.next_slot(c, rule, at, True)
        if not slot or (slot.kind == "fallback" and at >= slot.end):
            self._store.portfolio_step(
                current, "blocked", c | {"issue": "residual", "done_buying": True, "fallback_expired": True}
            )
        else:
            if slot.kind != "buy" and c["bought"] < c["goal"]:
                c["done_buying"] = True
            if c["issue"] != reason or c != self._store.portfolio_position(current["id"])["context"]:
                self._store.portfolio_step(current, "holding", c | {"issue": reason})

    async def advance_portfolio(self, original: dict) -> dict | None:
        """One task per symbol. No pre-existing ticket can be used across accounts."""
        if self._demo:
            return None
        # Count the lock and the original order's receipt against every later deadline.
        clock = self._portfolio_clocks.get(original["id"])
        if not clock or not clock.fallback:
            # A correction between checks must not shorten every later slice.
            # Only the one fallback window may be retried on a subsequent check.
            clock = _PortfolioClock()
        clock.read()
        initial = "version" not in original
        name = original["symbol"]
        async with self._turns.setdefault((original["account_id"], name), asyncio.Lock()):
            before = self._store.portfolio_position(original["id"])
            if (initial and before) or (not initial and before != original):
                return None
            self._portfolio_clocks[original["id"]] = clock
            row = {**original, "context": json.loads(json.dumps(original["context"]))}
            slot = None
            try:
                if initial:
                    grant = self._store.portfolio_grant(row["grant_id"])
                    p = portfolio.locked(grant)
                    rule = p.group(row["context"]["offer"]["group"])
                    slot = clips.next_slot(row["context"], rule, utcnow().timestamp(), True)
                    if not slot:
                        self._portfolio_failure(original, "late", initial=True)
                elif due := await self._portfolio_manage(row):
                    row, rule, slot = due
                if slot:
                    if slot.kind == "fallback":
                        clock.fallback = True
                    await self._portfolio_dispatch(row, rule, slot, clock)
            except Exception as error:
                if not isinstance(error, (ValueError, SourceError, TradingRefused)):
                    log.warning("portfolio check failed (%s)", type(error).__name__)
                reason = "conflict" if (self._store.portfolio_owner(name) and initial) else "checks"
                if reason == "checks" and type(error) is ValueError and error.args:
                    reason = SLICE_REFUSALS.get(str(error.args[0]), "checks")
                self._portfolio_failure(original if initial else row, reason, initial=initial, attempted=slot)
            finally:
                # Checking an earlier order can itself consume the grace period.
                if clock.elapsed() >= row["context"]["exit_last"] + clips.WINDOW:
                    clock.fallback = True
        after = self._store.portfolio_position(original["id"])
        if not after:
            return None
        prior = (before or {}).get("context") or {}
        current = after["context"]
        changed = (
            not before
            or before["state"] != after["state"]
            or any(
                prior.get(k) != current.get(k)
                for k in ("children", "issue", "trigger", "guard_gap", "done_buying", "missed")
            )
        )
        if after["state"] in clips.FINAL:
            self._portfolio_clocks.pop(original["id"], None)
        return after if changed else None

    async def release_portfolio(
        self, ident: str, version: int, symbol: str, valid: Callable[[], bool]
    ) -> None:
        """End ownership after a reader takeover. Never count off-desk shares as our own fills."""
        row = self._store.portfolio_position(ident)
        if (
            not row
            or row["symbol"] != symbol
            or row["version"] != version
            or row["state"] in clips.FINAL
            or clips.latest(row["context"])
            or not self._store.portfolio_grant(row["grant_id"])["revoked_at"]
        ):
            raise TradingRefused([stale()], 409)
        async with self._turns.setdefault((row["account_id"], symbol), asyncio.Lock()):
            now = await self._account_now(symbol)
            if (
                not valid()
                or getattr(now.provider, "name", "") != "alpaca"
                or now.account.get("paper") is not False
                or now.account["id"] != row["account_id"]
                or self._store.unresolved_orders(symbol)
                or now.position["shares"]
                or now.position["short"]
                or now.working
                or not self._store.portfolio_step(row, "manual", row["context"] | {"issue": "manual"})
            ):
                raise TradingRefused([wording.say("需先撤销授权，并在原账户核清所有回执、持仓和挂单。")], 409)
            self._portfolio_clocks.pop(ident, None)

    # --- One reader-approved intraday bracket. These tickets never replace a core plan. ---

    def _check_track(self, grant: dict, *, signing: bool = False) -> dict:
        run = self._store.intraday_run(grant["run_id"])
        if not run or run["active"] or not self.portfolio_seal or not self.portfolios:
            raise TradingRefused([stale()], 409)
        try:
            selected = intraday.track_run(run, grant["member"])
            terms = intraday.track_terms(run, grant)
        except (KeyError, ValueError, TypeError, IndexError) as error:
            raise TradingRefused([stale()], 409) from error
        if (
            not terms
            or not self.intraday_feeds_ready(selected)
            or (
                not signing
                and (
                    terms != grant["terms"]
                    or not grant["seal"]
                    or grant["seal"] != self.portfolio_seal(grant["id"] + grant["signed_at"], terms)
                )
            )
        ):
            raise TradingRefused([stale()], 409)
        return selected

    async def prepare_track(
        self, key: str, member: int, funds: intraday.LiveFunds, automatic: bool, revision: int, session: str
    ) -> dict:
        """An independent bracket strategy has no permission from a replay or another watch."""
        self._accepting()
        track = intraday.track_key(key, member)
        current = self._store.intraday_track(track)
        if not session or self._store.intraday_busy(track) or revision != (current or {}).get("revision", 0):
            raise TradingRefused([stale()], 409)
        epoch = self.track_epoch()
        generation = self._store.track_revision(track)
        account = await self.intraday_account()
        grant = dict(
            id=uuid.uuid4().hex,
            track=track,
            run_id=key,
            member=member,
            automatic=automatic,
            account_id=account[0],
            paper=account[1],
            funding=funds.model_dump(),
            revision=generation + 1,
            signed_at=iso(utcnow()),
        )
        selected = self._check_track(grant, signing=True)
        token = uuid.uuid4().hex
        terms = intraday.track_terms(self._store.intraday_run(key), grant)
        answer = ("AUTO" if automatic else "WATCH") + " " + terms[:8]
        self._track_previews = {k: v for k, v in self._track_previews.items() if v["expires"] > monotonic()}
        if len(self._track_previews) >= 32:
            self._track_previews.pop(next(iter(self._track_previews)))
        self._track_previews[token] = dict(
            grant=grant,
            epoch=epoch,
            terms=terms,
            previous=current,
            session=session,
            answer=answer,
            account=account,
            expires=monotonic() + 180,
        )
        return dict(
            confirmation=token,
            answer=answer,
            account=account[0][-6:],
            paper=account[1],
            track=track,
            automatic=automatic,
            member=member,
            funding=funds.model_dump(),
            strategy=selected["spec"]["strategy"],
            terms=terms[:12],
            grace=intraday.LATE,
            cancel_after=intraday.ENTRY_LIFE,
        )

    async def authorise_track(
        self,
        key: str,
        member: int,
        token: str,
        answer: str,
        session: str,
        current_session: Callable[[], bool],
    ) -> None:
        self._accepting()
        held = self._track_previews.pop(token, None)
        track = intraday.track_key(key, member)
        if (
            not held
            or held["grant"]["track"] != track
            or not session
            or session != held["session"]
            or answer != held["answer"]
            or monotonic() >= held["expires"]
        ):
            raise TradingRefused([stale()], 409)
        grant = held["grant"]
        account = await self.intraday_account()
        self._check_track(grant, signing=True)
        run = self._store.intraday_run(key)
        if (
            not current_session()
            or held["account"] != account
            or monotonic() >= held["expires"]
            or held["epoch"] != self.track_epoch()
            or held["previous"] != self._store.intraday_track(track)
            or held["terms"] != intraday.track_terms(run, grant)
        ):
            raise TradingRefused([stale()], 409)
        # Never pick up an observation made between preview and signature.
        grant["signed_at"] = iso(utcnow())
        grant["terms"] = intraday.track_terms(run, grant)
        grant["seal"] = (
            self.portfolio_seal(grant["id"] + grant["signed_at"], grant["terms"])
            if self.portfolio_seal
            else ""
        )
        if not self._store.sign_track(grant):
            raise TradingRefused([stale()], 409)

    def _intraday_spec(self, row: dict) -> intraday.Strategy:
        run = self._store.intraday_run(row["run_id"])
        if not run or run["state"] != "complete" or run["context"]["source"] != "alpaca":
            raise TradingRefused([wording.say("日内下单只支持用 Alpaca 真实行情完整回放过的计划。")])
        if row["context"].get("track"):
            run = intraday.track_run(run, row["context"]["member"])
            if run["track"] != row["context"]["track"]:
                raise TradingRefused([stale()], 409)
        return intraday.Study.model_validate(run["spec"]).strategy.at(row["context"]["signal"]["slot"])

    def _intraday_source(self, provider: Any) -> None:
        market = self._research.market
        if (
            getattr(provider, "name", "") != "alpaca"
            or not hasattr(provider, "intraday_receipt")
            or getattr(market, "name", "") != "alpaca"
            or market.feeds.get("stocks") != "sip"
        ):
            raise TradingRefused([wording.say("日内委托需要 Alpaca 账户和实时 SIP 行情。")])

    async def intraday_account(self) -> tuple:
        """Bind both confirmation steps to a fresh account even outside trading hours."""
        self._require_standing()
        provider, market = self._research.broker, self._research.market
        self._intraday_source(provider)
        try:
            account = await provider.account()
        except SourceError as error:
            raise TradingRefused([stale()], 502) from error
        self._require_standing()
        self._intraday_source(provider)
        if (
            market is not self._research.market
            or not account.get("id")
            or not isinstance(account.get("paper"), bool)
        ):
            raise TradingRefused([stale()], 409)
        self._require_provider(provider, account)
        return account["id"], account["paper"], provider, market

    def _intraday_authority(self, row: dict, now: Snapshot, *, entry: bool = False) -> None:
        self._require_standing()
        self._require_current(now)
        market = self._research.market
        self._intraday_source(now.provider)
        c = row["context"]
        if "account_id" in c and (now.account["id"], now.account["paper"]) != (c["account_id"], c["paper"]):
            raise TradingRefused([stale()], 409)
        if (
            not now.session["open"]
            or utcnow().timestamp() >= c["close"]
            or market_day().isoformat() != row["day"]
        ):
            raise TradingRefused([wording.say("日内计划仅限当天常规时段。")])
        if entry:
            track = c.get("track", "")
            active = self._store.intraday_active(track)
            grant = self._store.intraday_mandate(track)
            if track:
                signed = self._store.intraday_track(track)
                if (
                    not signed
                    or (signed["account_id"], bool(signed["paper"]))
                    != (now.account["id"], now.account["paper"])
                    or signed["member"] != c["member"]
                ):
                    raise TradingRefused([stale()], 409)
                self._check_track(signed)
            if (
                not intraday.same_watch(active, row)
                or not self.intraday_feeds_ready(active)
                or (not grant and not (self.intraday_present(track) if track else self.intraday_present()))
            ):
                raise TradingRefused([wording.say("日内策略已暂停，或交易台已失去前台连接。")])
            if c.get("mandate_id") != (grant or {}).get("id") or (
                grant and not track and not intraday.mandate_matches(active, grant, now.account)
            ):
                raise TradingRefused([stale()], 409)
            if row["state"] == "armed" and self._day_sources.get(row["id"]) != (now.provider, market):
                raise TradingRefused([stale()], 409)

    @staticmethod
    def _intraday_price(now: Snapshot) -> tuple[float, float]:
        q = now.quote or {}
        try:
            age = (utcnow() - parse_iso(q["quote_at"])).total_seconds()
        except (ValueError, TypeError, KeyError, AttributeError):
            age = math.inf
        bid, ask = finite(q.get("bid")), finite(q.get("ask"))
        if not (-1 <= age <= 5 and bid and ask and 0 < bid < ask and q.get("quote_feed") == "sip"):
            raise TradingRefused([wording.say("买卖报价过期或不完整，无法执行日内计划。")])
        return bid, ask

    async def _intraday_entry(self, row: dict, ticket: dict, ident: str) -> tuple[Snapshot, dict, list, dict]:
        self._require_standing()
        name, c = row["symbol"], row["context"]
        s = self._intraday_spec(row)
        track = c.get("track", "")
        active = self._store.intraday_active(track)
        if not active or not intraday.same_watch(active, row):
            raise TradingRefused([stale()], 409)
        funds = intraday.watch_funds(active, s)
        if c.get("funding") != funds.model_dump():
            raise TradingRefused([stale()], 409)
        completed = self._store.intraday_closed(row["day"], track, row["run_id"])
        loss = sum(max(0, -r["context"]["pnl"]) for r in completed)
        ceiling = intraday.envelope(s, c["signal"], c["decision"]["hold"], loss, funds=funds)
        if c.get("mandate_id"):
            signal = c["signal"]
            slot = s.signals[signal["slot"]]
            if (
                ticket != ceiling
                or row["symbol"] != signal["symbol"]
                or row["symbol"] not in (slot.symbols or s.symbols)
                or (signal["minute"], signal["slot"]) not in s.schedule(390)
                or c["decision"]["hold"] != s.hold
                or c["until"] != c["due"] + s.hold * 60
                or c["until"] > c["close"] - intraday.BUFFER * 60
                or any(
                    step.agent != "rule"
                    or (intraday.applicable(step, signal) and not intraday.rule(step, signal))
                    for step in s.steps
                )
            ):
                raise TradingRefused([stale()], 409)
        if (
            not ceiling
            or not c["decision"]["eligible"]
            or len(completed) >= s.daily_trades
            or not 0 < ticket["shares"] <= ceiling["shares"]
            or (ticket | {"shares": ceiling["shares"]}) != ceiling
        ):
            raise TradingRefused([wording.say("这笔计划已超过日内金额、笔数或亏损限制。")])
        now = await self._account_now(name)
        self._intraday_authority(row, now, entry=True)
        await self._refuse_while_unsettled(name, now.provider, now.account)
        bid, ask = self._intraday_price(now)
        quote = now.quote or {}
        if (
            not intraday.allowed_book(ticket, bid, ask, s.spread_bp, s.slippage_bp)
            or quote.get("quote_regular") is not True
            or (finite(quote.get("ask_size")) or 0) < ticket["shares"]
        ):
            raise TradingRefused([wording.say("价格或点差已超出计划，放弃本次机会。")])
        available = finite(now.account.get("buying_power"))
        if available is None or ticket["shares"] * ticket["limit_price"] > available - funds.reserve_usd:
            raise TradingRefused([wording.say("扣除主策略预留金额后，可用购买力不足。")])
        if now.position.get("short"):
            raise TradingRefused([wording.say("已有空头仓位，不能把回补当作新开的日内多仓。")])
        # Existing orders need not be withdrawn. Never try to cross one's own resting sale.
        for order in now.working:
            # Alpaca rejects a timed market exit against an open bid. Never remove a core
            # order to make room for a new trade. Plans remain available for the same symbol.
            if order.get("side") == "buy":
                raise TradingRefused([wording.say("同股买单可能阻止到时市价平仓。保留主单，本次不入场。")])
            if order.get("side") != "sell" or (
                order.get("type") != "limit"
                or order.get("legs")
                or order.get("order_class", "simple") != "simple"
                or not order.get("id")
                or order.get("symbol") != name
                or order.get("status") in {"pending_cancel", "pending_replace"}
                or (finite(order.get("limit_price")) or 0) <= ticket["limit_price"]
            ):
                raise TradingRefused([wording.say("已有同股卖单可能与日内买单冲突，请在券商核对。")])
        if len(now.working) >= 100:
            raise TradingRefused([wording.say("同股挂单过多，无法核实完整清单。")])
        baseline = {
            "baseline": now.position["shares"],
            "baseline_orders": intraday_fills.resting(now.working),
        }
        if any(k in c and c[k] != v for k, v in baseline.items()):
            raise TradingRefused([wording.say("已有仓位或挂单发生变化，请核实后重新制定计划。")])
        request = self._check(name, ticket, now, watch_entry=True) | {"client_order_id": ident}
        warnings = await self._review_order(now.provider, request)
        self._intraday_authority(row, now, entry=True)
        return now, request, warnings, baseline

    async def prepare_intraday(self, key: str, shares: int | None) -> dict:
        self._accepting()
        row = self._store.intraday_live(key)
        if (
            not row
            or row["state"] != "idea"
            or row["context"].get("mandate_id")
            or self._store.intraday_busy(row["context"].get("track", ""))
            or self._store.intraday_owner(row["symbol"])
        ):
            raise TradingRefused([stale()], 409)
        c = row["context"]
        ticket = dict(c["ticket"])
        if shares is not None:
            if type(shares) is not int or not 1 <= shares <= ticket["shares"]:
                raise TradingRefused([wording.say("只能减少本次入场的整股数量。")])
            ticket["shares"] = shares
        token = f"day-{uuid.uuid4().hex}"
        now, request, warnings, baseline = await self._intraday_entry(row, ticket, token)
        if utcnow().timestamp() >= c["due"]:
            raise TradingRefused([stale()], 409)
        self._hold(
            token,
            "intraday",
            now,
            symbol=row["symbol"],
            idea=row,
            ticket=ticket,
            request=request,
            warnings=warnings,
            baseline=baseline,
            market=self._research.market,
        )
        return {
            "id": key,
            "confirmation": token,
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "paper": now.account["paper"],
            "baseline": baseline["baseline"],
            "resting": len(now.working),
            "buying_power": now.account["buying_power"],
            "reserve": c["funding"]["reserve_usd"],
            "risk": round(ticket["shares"] * (ticket["limit_price"] - ticket["stop_loss"]), 2),
            "ticket": ticket,
            "summary": describe(request),
            "due": c["due"],
            "until": c["until"],
            "cancel_after": intraday.ENTRY_LIFE,
            "grace": intraday.LATE,
            "notional": round(ticket["shares"] * ticket["limit_price"], 2),
            "cautions": list(dict.fromkeys([*self._cautions(request, now), *warnings])),
        }

    async def authorise_intraday(self, key: str, token: str) -> dict:
        self._accepting()
        row = self._store.intraday_live(key)
        if not row:
            raise TradingRefused([stale()], 409)

        def replay(name: str, receipt: str) -> dict:
            current = self._store.intraday_live(key)
            if not current or current["context"].get("entry_id") != receipt:
                raise TradingRefused([stale()], 409)
            return {"id": key, "state": current["state"]}

        async def arm(name: str, held: dict) -> dict:
            if held["idea"] != row or row["state"] != "idea":
                raise TradingRefused([stale()], 409)
            now, request, warnings, baseline = await self._intraday_entry(row, held["ticket"], token)
            if (
                held["provider"] is not now.provider
                or held["market"] is not self._research.market
                or (held["account_id"], held["paper"]) != (now.account["id"], now.account["paper"])
                or request != held["request"]
                or baseline != held["baseline"]
                or set(warnings) - set(held["warnings"])
                or utcnow().timestamp() >= row["context"]["due"]
            ):
                raise TradingRefused([stale()], 409)
            self._arm_intraday(row, held["ticket"], now, request, warnings, baseline)
            return {"id": key, "state": "armed"}

        held = self._prepared.get(token)
        if held and held.get("idea", {}).get("id") != key:
            raise TradingRefused([stale()], 409)
        result = await self._once(row["symbol"], token, "intraday", arm, replay)
        if result.get("id") != key:
            raise TradingRefused([stale()], 409)
        return result

    def _arm_intraday(
        self, row: dict, ticket: dict, now: Snapshot, request: dict, warnings: list, baseline: dict
    ) -> None:
        self._intraday_authority(row, now, entry=True)
        if (
            row["context"].get("mandate_id")
            and self.portfolios
            and self.portfolios.watch_winner(row["symbol"], row["context"]["due"])
            != row["context"].get("track", feeds.WATCH)
        ):
            raise TradingRefused([wording.say("同股机会按当前排序让给优先级更高的策略，本次不入场。")], 409)
        self._portfolio_power(now, ticket["shares"] * ticket["limit_price"], own_watch=row["symbol"])
        if utcnow().timestamp() >= row["context"]["due"] or not self._store.intraday_change(
            row,
            "armed",
            ticket=ticket,
            entry_id=request["client_order_id"],
            exit_id=f"day-out-{uuid.uuid4().hex}",
            intent=request,
            warnings=warnings,
            account_id=now.account["id"],
            paper=now.account["paper"],
            signed_at=iso(utcnow()),
            fee_bp=self._intraday_spec(row).fee_bp,
            **baseline,
        ):
            raise TradingRefused([stale()], 409)
        # Discard leases for declined or paused entries, which are never advanced again.
        self._day_sources = {
            key: value
            for key, value in self._day_sources.items()
            if (self._store.intraday_live(key) or {}).get("state") == "armed"
        }
        self._day_sources[row["id"]] = (now.provider, self._research.market)

    async def arm_from_mandate(self, track: str = "") -> dict | None:
        """Materialise one future bracket. No broker write or artificial foreground lease."""
        if self._demo:
            return None
        grant = self._store.intraday_mandate(track)
        if not grant or self._store.intraday_busy(track):
            return None
        row = self._store.intraday_pending_idea(track)
        if not row or row["context"].get("mandate_id") != grant["id"]:
            return None
        c = row["context"]
        async with self._turns.setdefault((grant["account_id"], row["symbol"]), asyncio.Lock()):
            if self._store.intraday_live(row["id"]) != row or self._store.intraday_busy(track):
                return None
            try:
                s = self._intraday_spec(row)
                if self._store.intraday_owner(row["symbol"]) or (
                    self.portfolios
                    and self.portfolios.watch_winner(row["symbol"], c["due"]) != (track or feeds.WATCH)
                ):
                    raise TradingRefused(
                        [wording.say("同股机会按当前排序让给优先级更高的策略，本次不入场。")], 409
                    )
                if (
                    utcnow().timestamp() >= c["due"]
                    or c["due"] - s.delay * 60 < parse_iso(grant["signed_at"]).timestamp()
                ):
                    raise TradingRefused([stale()], 409)
                now, request, warnings, baseline = await self._intraday_entry(
                    row, c["ticket"], f"day-{uuid.uuid4().hex}"
                )
                if warnings:
                    raise TradingRefused([wording.say("券商返回了新的警告，本次不自动入场。")])
                self._arm_intraday(row, c["ticket"], now, request, [], baseline)
            except Exception as error:
                reason = (
                    str(error)
                    if isinstance(error, TradingRefused)
                    else wording.say("日内计划的最终核对未通过，放弃本次机会。")
                )
                if not self._store.intraday_change(
                    row, "miss", problem=reason, resolved_at=utcnow().timestamp()
                ):
                    return None
            return self._store.intraday_live(row["id"])

    async def _intraday_start(self, row: dict) -> None:
        c = row["context"]
        token = c["entry_id"]
        now, request, warnings, _ = await self._intraday_entry(row, c["ticket"], token)
        if (
            request != c["intent"]
            or set(warnings) - set(c["warnings"])
            or not c["due"] <= utcnow().timestamp() <= c["due"] + intraday.LATE
        ):
            raise TradingRefused([stale()], 409)
        self._intraday_price(now)
        self._intraday_authority(row, now, entry=True)
        self._watch_priority(row, now)
        self._shared_order(
            now, dict(symbol=row["symbol"], account_id=c["account_id"], request=request), watch=True
        )
        if not self._store.intraday_change(row, "entry", dispatched_at=iso(utcnow())):
            return
        await self._intraday_send(now, request)

    async def _intraday_send(self, now: Snapshot, request: dict) -> None:
        self._require_current(now)
        self._require_standing()
        record = {
            "symbol": request["symbol"],
            "client_order_id": request["client_order_id"],
            "request": request,
            "paper": now.account["paper"],
            "account_id": now.account["id"],
        }
        self._shared_order(now, record, watch=True)
        if not self._store.open_order(record):
            raise TradingRefused([stale()], 409)
        await self._send(now.provider, now.account, request["symbol"], request)

    async def _intraday_receipt(self, provider: Broker, row: dict, ident: str) -> dict:
        record = self._store.order(ident)
        if (
            not record
            or record["symbol"] != row["symbol"]
            or (record["account_id"], bool(record["paper"]))
            != (row["context"]["account_id"], row["context"]["paper"])
        ):
            raise TradingRefused([stale()], 409)
        if record["status"] in {"pending", "unknown"}:
            if ident in self._dispatching:
                raise TradingRefused([no_answer(provider.label)], 409)
            found = await provider.find_order(ident)
            if not found or found.get("client_order_id") != ident or found.get("symbol") != row["symbol"]:
                raise TradingRefused([no_answer(provider.label)], 409)
            self._require_provider(provider, {"id": record["account_id"], "paper": bool(record["paper"])})
            self._record_found(record, found)
            record = self._store.order(ident)
        if record["status"] != "submitted" or not record.get("broker_order_id"):
            raise TradingRefused([no_answer(provider.label)], 409)
        receipt = await provider.intraday_receipt(record["broker_order_id"])
        if receipt.get("id") != record["broker_order_id"]:
            raise TradingRefused([stale()], 409)
        return receipt

    async def _intraday_remaining(self, row: dict, remaining: int, exclude: tuple = ()) -> Snapshot:
        name, c = row["symbol"], row["context"]
        now = await self._account_now(name)
        self._intraday_authority(row, now)
        await self._refuse_while_unsettled(name, now.provider, now.account)
        if (
            now.position["shares"] != c["baseline"] + remaining
            or intraday_fills.resting(now.working, exclude) != c["baseline_orders"]
        ):
            raise TradingRefused([wording.say("同股持仓或挂单已变，不能安全区分主仓与日内仓。")])
        self._intraday_price(now)
        if exclude:
            # While protection is in place, require evidence of a market for the entire
            # remaining lot before requesting cancellation. Do not impose a new size
            # test on the signed exit after the broker has already released the shares.
            q = now.quote or {}
            if q.get("quote_regular") is not True or (finite(q.get("bid_size")) or 0) < remaining:
                raise TradingRefused([wording.say("买卖报价过期或不完整，无法执行日内计划。")])
        return now

    def intraday_report(self, row: dict) -> str:
        """Explain a blocked plan from this watch's last verified receipts. No broker call here."""
        if row["state"] != "blocked":
            return ""
        missing = wording.say("暂未核齐本计划的原始回执，无法确认余股。请勿重复下单。")
        c = row["context"]
        reading = self._day_receipts.get(c.get("track", ""))
        if not reading:
            return missing
        key, provider, identity, checked, facts, closing = reading
        account = self._research.account or {}
        if (
            key != row["id"]
            or provider is not self._research.broker
            or identity != (account.get("id"), account.get("paper"))
            or not 0 <= (utcnow() - checked).total_seconds() < 35
            or bool(c.get("exit_qty")) != bool(closing)
        ):
            return missing
        message = wording.say(
            "截至 {at} ET，本计划原回执确认买入 {bought} 股、卖出 {sold} 股，差额 {left} 股。",
            at=checked.astimezone(MARKET_TZ).strftime("%H:%M:%S"),
            bought=facts["filled"],
            sold=facts["sold"],
            left=facts["remaining"],
        )
        if facts["pending"]:
            message += wording.say("入场单尚未结束。")
        for kind, text in [
            ("limit", wording.say("止盈单尚未结束。")),
            ("stop", wording.say("止损单尚未结束。")),
        ]:
            if facts["leg_ids"][kind] in facts["working"]:
                message += text
        if closing and closing not in intraday_fills.TERMINAL:
            message += wording.say("平仓单尚未结束。")
        if facts["pending"] or facts["working"] or (closing and closing not in intraday_fills.TERMINAL):
            return message + wording.say("委托仍可能成交，请勿重复下单。")
        return message + wording.say("本计划原单已全部结束。差额未计其他交易，不能作为可卖数量。")

    async def _intraday_manage(self, row: dict) -> None:
        """Observe original receipts before acting. Never retry a write, even across a restart."""
        c = row["context"]
        name = row["symbol"]
        provider = self._research.broker
        if getattr(provider, "name", "") != "alpaca":
            raise TradingRefused([stale()], 409)
        account = await provider.account()
        self._require_provider(provider, account)
        if (account.get("id"), account.get("paper")) != (c["account_id"], c["paper"]):
            raise TradingRefused([stale()], 409)
        entry = self._store.order(c["entry_id"])
        if entry and entry["status"] in {"rejected", "dismissed"}:
            self._store.intraday_change(row, "miss", resolved_at=utcnow().timestamp())
            return
        parent = await self._intraday_receipt(provider, row, c["entry_id"])
        close = await self._intraday_receipt(provider, row, c["exit_id"]) if c.get("exit_qty") else None
        facts = intraday_fills.reconcile(row, parent, close)
        self._require_provider(provider, account)
        self._day_receipts[c.get("track", "")] = (
            row["id"],
            provider,
            (account["id"], account["paper"]),
            utcnow(),
            facts,
            (close or {}).get("status"),
        )
        left = facts["remaining"]
        working = facts["working"]
        now = utcnow().timestamp()
        if not facts["pending"] and not working and not left:
            if not facts["filled"]:
                self._store.intraday_change(row, "miss", resolved_at=utcnow().timestamp())
            else:
                self._store.intraday_change(
                    row, "closed", resolved_at=now, **intraday_fills.result(facts, c["fee_bp"])
                )
            return
        # Ambiguous writes are followed, but never retried or converted into a different order.
        if row["state"] == "blocked":
            return
        if close:
            if close["status"] in intraday_fills.TERMINAL or now > c["until"] + 60:
                raise TradingRefused([wording.say("日内平仓尚未全部成交，请立即核实。")])
            return
        if row["state"] == "cancel":
            if working or facts["pending"]:
                if now > c["cancel_at"] + 15:
                    raise TradingRefused([no_answer(provider.label)], 409)
                return
            if now >= min(c["close"] - 30, c["until"] + 60) or not 0 < left <= c["ticket"]["shares"]:
                raise TradingRefused([stale()], 409)
            # Only after every original leg is terminal and the broker has released these shares.
            snap = await self._intraday_remaining(row, left)
            ticket = {"side": "sell", "type": "market", "shares": left, "time_in_force": "day"}
            request = self._check(name, ticket, snap, day_exit=True) | {"client_order_id": c["exit_id"]}
            warnings = await self._review_order(snap.provider, request)
            if warnings:
                raise TradingRefused(warnings)
            self._intraday_authority(row, snap)
            self._intraday_price(snap)
            if snap.provider is not provider or utcnow().timestamp() >= min(c["close"] - 30, c["until"] + 60):
                raise TradingRefused([stale()], 409)
            if not self._store.intraday_change(row, "closing", exit_qty=left):
                return
            await self._intraday_send(snap, request)
            return
        if not facts["pending"] and not left and working:
            # A sibling may still be cancelling after a fill. Never issue another write.
            # A zero-quantity entry with live sales is never an open, protected position.
            if facts["filled"] and now < c.get("settling_at", now) + 15:
                if "settling_at" not in c:
                    self._store.intraday_change(row, row["state"], settling_at=now, leg_ids=facts["leg_ids"])
                return
            raise TradingRefused([wording.say("日内仓位的保护单不完整，请立即到券商核实。")])
        if facts["cancelling"] or (
            not facts["pending"] and (parent["status"] != "filled" or len(working) != 2)
        ):
            raise TradingRefused([wording.say("日内仓位的保护单不完整，请立即到券商核实。")])
        if facts["pending"]:
            if now < c["due"] + intraday.ENTRY_LIFE and not facts["filled"]:
                return
            # Cancel an entry that has not filled, or the remainder of a partial fill immediately.
            target = parent["id"]
            snap = await self._account_now(name)
        elif left and working and now >= c["until"]:
            if now >= min(c["close"] - 30, c["until"] + 45):
                raise TradingRefused([stale()], 409)
            snap = await self._intraday_remaining(row, left, (parent["id"], *working))
            # Cancelling either bracket exit cancels the other. Wait for BOTH original receipts.
            target = working[0]
        else:
            if row["state"] == "entry" or c.get("remaining") != left:
                self._store.intraday_change(
                    row,
                    "open",
                    remaining=left,
                    buy=facts["average"],
                    quantity=facts["filled"],
                    leg_ids=facts["leg_ids"],
                )
            return
        self._intraday_authority(row, snap)
        if snap.provider is not provider:
            raise TradingRefused([stale()], 409)
        if not self._store.intraday_change(
            row,
            "cancel",
            cancel_id=target,
            cancel_at=utcnow().timestamp(),
            leg_ids=facts["leg_ids"],
            remaining=left,
        ):
            return
        await self._cancel_verified(target)

    async def advance_intraday(self, track: str = "") -> dict | None:
        """Tick one independently confirmed bracket and report changes."""
        if self._demo:
            return None
        row = self._store.intraday_busy(track)
        if not row:
            return None
        name, c = row["symbol"], row["context"]
        if row["state"] == "armed" and utcnow().timestamp() < c["due"]:
            return None
        async with self._turns.setdefault((c["account_id"], name), asyncio.Lock()):
            if self._store.intraday_live(row["id"]) != row:
                return None
            previous = self._day_receipts.get(track)
            try:
                if row["state"] == "armed":
                    if utcnow().timestamp() > c["due"] + intraday.LATE:
                        raise TradingRefused([stale()], 409)
                    # A possible model veto must not hold the shared purchase lock.
                    if not await self.intraday_check(row):
                        raise TradingRefused([wording.say("日内计划的最终核对未通过，放弃本次机会。")])
                    async with self._portfolio_cash:
                        await self._intraday_start(row)
                else:
                    await self._intraday_manage(row)
            except Exception as error:
                if self._day_receipts.get(track) is previous:
                    self._day_receipts.pop(track, None)  # This attempt could not verify the receipts.
                current = self._store.intraday_live(row["id"])
                if current["state"] in ("armed", "entry", "open", "cancel", "closing"):
                    original = self._store.order(c["entry_id"])
                    state = (
                        "miss"
                        if current["state"] == "armed" or (original and original["status"] == "rejected")
                        else "blocked"
                    )
                    reason = (
                        str(error)
                        if isinstance(error, TradingRefused)
                        else wording.say("无法核实成交状态，请立即到券商核对。")
                    )
                    released = {"resolved_at": utcnow().timestamp()} if state == "miss" else {}
                    self._store.intraday_change(current, state, problem=reason, **released)
                if not isinstance(error, (TradingRefused, SourceError)):
                    log.warning("intraday receipt requires attention (%s)", type(error).__name__)
            finally:
                self._day_sources.pop(row["id"], None)
        after = self._store.intraday_live(row["id"])
        if after["state"] != "blocked":
            self._day_receipts.pop(track, None)
        return after if after != row else None

    async def prepare(self, watch: dict[str, Any], ticket: dict[str, Any]) -> dict[str, Any]:
        """Check the reader's ticket against the account as it is, and hold it for their confirmation."""
        self._require_enabled()
        symbol = watch["symbol"]
        now = await self._account_now(symbol)
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        confirmation = f"advisor-{uuid.uuid4().hex[:24]}"
        request = self._check(symbol, ticket, now) | {"client_order_id": confirmation}
        if ticket.get("position_review"):
            self._allocation(symbol, ticket, now)
        warnings = await self._review_order(now.provider, request)
        self._require_current(now)
        now = await self._after_position_review(symbol, ticket, now)
        buying, quote, account = request["side"] == "buy", now.quote or {}, now.account
        at_market = quote.get("ask" if buying else "bid") or quote.get("price")
        entry = float(_limit(request) or request.get("stop_price") or at_market or 0.0)
        notional, equity = entry * float(request["qty"]), account.get("equity")
        allocation = []
        if ticket.get("position_review"):
            result = self._allocation(symbol, ticket, now)
            allocation.append(
                wording.say(
                    "本次只卖正股。成交后剩 {left} 股，全部档位成交后预计留底仓 {core} 股。分仓按计划推算。",
                    left=f"{result['remaining']:g}",
                    core=f"{result['core']:g}",
                )
            )
            if result["unmatched_puts"]:
                allocation.append(
                    wording.say(
                        "届时有 {count} 张看跌期权缺少对应的整手正股。本单不会平掉期权。",
                        count=result["unmatched_puts"],
                    )
                )
        repeats = {}
        cautions = self._cautions(request, now, repeats)
        self._hold(
            confirmation,
            "order",
            now,
            repeats=repeats,
            symbol=symbol,
            orders=[(ticket, request)],
            warnings={confirmation: warnings},
        )
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": account["paper"],
            # Enough of the account's name to notice that it is not the account expected.
            "account": (account.get("number") or account["id"])[-6:],
            "summary": describe(request),
            "notional": round(notional, 2) or None,
            "weight_after_pct": (
                round((now.position["market_value"] + notional) / equity * 100, 1)
                if buying and equity and notional
                else None
            ),
            "cautions": list(dict.fromkeys(allocation + cautions + warnings)),
            "sellable": now.position["sellable"],
        }

    def _repeats(self, request: dict, now: Snapshot) -> tuple[set[str], int]:
        """Count similar orders once, retaining only possible duplicates for a fresh confirmation."""
        since = iso(utcnow() - timedelta(minutes=REPEAT_MINUTES))
        rows = self._store.recent_submissions(request["symbol"], now.account, since)
        # A receipt (including one obtained after app approval) links our client ID to the
        # broker ID. The same order can appear in either reading or both as it fills.
        ids = {row["client_order_id"]: row["broker_order_id"] for row in rows}
        local = [
            {"extended_hours": False, "order_class": "simple"}
            | row["request"]
            | {"id": row["broker_order_id"], "client_order_id": row["client_order_id"]}
            for row in rows
        ]
        similar, matches = set(), set()
        terms = _terms(request)
        for order in [*local, *now.working]:
            if order.get("status") in CLOSED or _terms(order) != terms:
                continue
            client = order.get("client_order_id")
            key = order.get("id") or ids.get(client) or f"client:{client}"
            similar.add(key)
            if _compatible(request, order):
                matches.add(key)
        return matches, len(similar)

    def _cautions(self, request: dict[str, Any], now: Snapshot, shown: dict | None = None) -> list[str]:
        """What the reader should know before confirming; none of it stops the order."""
        session, quote = now.session, now.quote or {}
        buying, kind = request["side"] == "buy", request["type"]
        matches, count = self._repeats(request, now)
        if shown is not None:
            shown[request["client_order_id"]] = matches
        cautions = []
        if count:
            cautions.append(
                wording.say(
                    "券商挂单和看板近 {minutes} 分钟提交的订单中，有 {count} 笔方向、类型、数量和价格相同，"
                    "其中 {possible} 笔可能与本单重复。请核对后再决定是否加单。",
                    minutes=REPEAT_MINUTES,
                    count=count,
                    possible=len(matches),
                )
            )
        if request.get("order_class") == "oco":
            cautions.append(
                wording.say(
                    "止盈和止损是同一张单的两头，同时挂在券商：一头成交，另一头由券商撤销；撤掉其中一头，另一头也一起撤掉。"
                    "行情极快时，券商可能来不及撤销，两头都成交。"
                )
            )
        if not session["open"] and not request.get("extended_hours"):
            # One caution, which tells an order at the market what the open does to its price as well.
            if not session.get("next_open"):
                closed = (
                    wording.say(
                        "现在不在常规交易时段，这笔订单要排队到下一次开盘才会执行。"
                        "市价单会按开盘时的市价成交，可能和现在看到的价格差得很远。"
                    )
                    if kind == "market"
                    else wording.say("现在不在常规交易时段，这笔订单要排队到下一次开盘才会执行。")
                )
            elif kind == "market":
                closed = wording.say(
                    "现在不在常规交易时段，这笔订单要排队到下一次开盘（美东时间 {opens}）才会执行。"
                    "市价单会按开盘时的市价成交，可能和现在看到的价格差得很远。",
                    opens=parse_iso(session["next_open"]).astimezone(MARKET_TZ).strftime("%m-%d %H:%M"),
                )
            else:
                closed = wording.say(
                    "现在不在常规交易时段，这笔订单要排队到下一次开盘（美东时间 {opens}）才会执行。",
                    opens=parse_iso(session["next_open"]).astimezone(MARKET_TZ).strftime("%m-%d %H:%M"),
                )
            cautions.append(closed)
        elif not session["open"] and not stocks_trade():
            cautions.append(
                wording.say(
                    "现在是夜盘时段（美东时间 20:00 到次日 4:00）：{broker} 的含盘前盘后限价单在夜盘"
                    "也能成交，这张单提交后现在就可能成交。夜盘成交稀薄，价格可能离白天很远；"
                    "假日前一晚没有夜盘，订单会排队到下一个可以交易的时段。",
                    broker=self._at,
                )
                if self.overnight() and is_overnight()
                else wording.say("现在也不在盘前盘后时段，这笔订单要排队到下一个可以交易的时段。")
            )
        if request.get("extended_hours") and request["time_in_force"] == "gtc":
            cautions.append(
                wording.say(
                    "这张限价单撤销前有效，盘前盘后和夜盘也能成交：在 {broker}，除了周五 20:00 到周日 20:00"
                    "（美东时间）和假日，它全天都可能成交。常规时段以外成交稀薄，夜盘尤其如此，"
                    "价格短暂碰到限价也会成交。",
                    broker=self._at,
                )
                if self.overnight()
                else wording.say(
                    "这张限价单撤销前有效，盘前盘后（美东时间 4:00–9:30、16:00–20:00）也能成交："
                    "那两段时间成交稀薄，价格短暂碰到限价也会成交。"
                )
            )
        elif request.get("extended_hours") and self.overnight():
            cautions.append(
                wording.say(
                    "这张限价单当日有效，盘前盘后和夜盘也能成交：在 {broker}，夜盘（美东时间 20:00 起）"
                    "算作下一个交易日，夜盘里提交的单一直有效到那个交易日的 20:00。"
                    "常规时段以外成交稀薄，价格短暂碰到限价也会成交。",
                    broker=self._at,
                )
            )
        if request["time_in_force"] == "day" and ("take_profit" in request or "stop_loss" in request):
            cautions.append(
                wording.say(
                    "这笔订单当日有效，附带的止盈止损也一样：今天收盘后它们会失效，之后这笔持仓就没有止损保护。"
                    "想让它们一直挂着，请把有效期改成“撤销前有效”。"
                )
            )
        if buying and kind == "stop":
            cautions.append(
                wording.say(
                    "触发后按市价买入：遇到跳空，成交价会高于触发价，订单金额也会跟着超出。"
                    "想封住价格，请改用“止损限价”。"
                )
            )
        if "stop_loss" in request or (not buying and kind in ("stop", "stop_limit")):
            cautions.append(
                wording.say(
                    "止损只在常规交易时段触发：隔夜或盘前盘后的跳空要等开盘才轮到它，那时的价格可能已经远离止损价。"
                )
            )
        price = quote.get("ask" if buying else "bid") or quote.get("price")
        if not execution_quotes(self._research.market):
            market = self._research.market
            cautions.append(
                wording.say(
                    "现在的行情源（{source}）的报价不能用来核对订单：看板无法确认它可用于交易核价。以券商给出的价格为准。",
                    source=getattr(market, "label", ""),
                )
            )
            return cautions
        if not price:
            cautions.append(wording.say("读不到当前报价，没法替你核对这个价格是否合理。"))
            return cautions
        if getattr(self._research.market, "delayed", False):
            cautions.append(
                wording.say(
                    "现在用的行情有 15 分钟延迟：核对用的报价（{price}）不是此刻的价格。",
                    price=f"{price:.2f}",
                )
            )
        elif session["open"] and quote.get("as_of"):
            minutes = (utcnow() - parse_iso(quote["as_of"])).total_seconds() / 60
            if minutes > STALE_QUOTE_MINUTES:
                cautions.append(
                    wording.say(
                        "最近一笔成交是 {minutes} 分钟前的（{price}）："
                        "这只股票交易清淡，实际成交价可能不同。",
                        minutes=f"{minutes:.0f}",
                        price=f"{price:.2f}",
                    )
                )
        limit = _limit(request) if kind == "limit" else None
        through = 0.0 if limit is None else (limit / price - 1) * 100 * (1 if buying else -1)
        if through > OFF_MARKET_PCT:
            terms = {"limit": f"{limit:.2f}", "price": f"{price:.2f}", "through": f"{through:.0f}"}
            cautions.append(
                wording.say(
                    "限价 {limit} 比当前卖一价 {price} 高出 {through}%，"
                    "订单会立刻按市场价成交。请确认价格没有输错。",
                    **terms,
                )
                if buying
                else wording.say(
                    "限价 {limit} 比当前买一价 {price} 低出 {through}%，"
                    "订单会立刻按市场价成交。请确认价格没有输错。",
                    **terms,
                )
            )
        # An option order that stands for a tranche of the plan is waiting to buy it: shares bought
        # by hand meanwhile come on top of that tranche, which is the reader's to decide knowingly.
        waited_for = [
            use
            for use in uses.in_force(
                self._store, request["symbol"], account=now.account, held=now.options, today=market_day()
            )
            if use["step_kind"] == "buy"
        ]
        if buying and waited_for:
            cautions.append(
                wording.say(
                    "计划里价位 {price} 的那一批买入，已经有一笔期权委托在替它等着（一张对应 100 股）："
                    "现在再买入正股，是在那一批之外另买一份。",
                    price=wording.joined(f"{use['step_price']:g}" for use in waited_for),
                )
            )
        return cautions

    def _require_price_units(self, symbol: str) -> None:
        if self._store.split_hold(symbol):
            raise TradingRefused(
                [wording.say("疑似拆股或合股，旧计划已暂停。请先核对股数和报价，重新研判后再确认。")],
                status=409,
            )

    def _check_preview_units(self, symbol: str, preview: dict) -> None:
        if "last_split" in preview and preview["last_split"] != self._store.last_split(symbol):
            raise TradingRefused(
                [wording.say("预览后发现拆股或合股迹象。请核实股数和价格，重新预览。")], status=409
            )

    def _hold(self, confirmation: str, kind: str, now: Snapshot, **shown: Any) -> None:
        """Keep what the reader was shown until they confirm it, tied to the account it was checked for."""
        self._require_current(now)
        if kind in {"plan", "standing", "watch", "correction"} or shown.get("filed"):
            self._require_price_units(shown["symbol"])
        if kind in {"order", "plan", "option", "change", "correction"}:
            shown["last_split"] = self._store.last_split(shown["symbol"])
        moment = time.monotonic()
        self._prepared = {key: held for key, held in self._prepared.items() if held["expires"] > moment}
        self._prepared[confirmation] = shown | {
            "kind": kind,
            "market_revision": now.market_revision,
            "provider": now.provider,
            "account_id": now.account["id"],
            "paper": now.account["paper"],
            "expires": moment + CONFIRM_SECONDS,
        }

    async def _once(self, symbol: str, confirmation: str, kind: str, work: Any, replay: Any) -> Any:
        """Act on a confirmation exactly once.

        The first request to bring it starts ``work`` and every later one joins that same work, so
        however often the button is pressed there is one outcome. Once the work is over, a repeat
        is answered from the record by ``replay``.
        """
        self._require_enabled()
        at_work = self._sending.get(confirmation)
        if at_work is None:
            held = self._prepared.get(confirmation)
            if held is None or held["symbol"] != symbol or held["kind"] != kind:
                return replay(symbol, confirmation)
            del self._prepared[confirmation]  # used: from here on it is this one piece of work

            async def run() -> Any:
                try:
                    async with self._turns.setdefault((held["account_id"], symbol), asyncio.Lock()):
                        if held["expires"] < time.monotonic():
                            raise TradingRefused(
                                [wording.say("这次确认已经过期，请重新确认订单。")], status=409
                            )
                        if held["provider"] is not self._research.broker:
                            raise TradingRefused(
                                [
                                    wording.say(
                                        "账户或它的设置在你确认之后有过变动，这笔订单没有提交。请核对账户后重新确认。"
                                    )
                                ],
                                status=409,
                            )
                        self._require_market(held["market_revision"])
                        return await work(symbol, held)
                finally:
                    self._sending.pop(confirmation, None)

            at_work = asyncio.ensure_future(run())
            self._sending[confirmation] = at_work
            at_work.add_done_callback(lambda done: done.cancelled() or done.exception())
        # Shielded: the work is seen through whatever becomes of the reader's connection, because
        # the broker's answer belongs in the record either way.
        return await asyncio.shield(at_work)

    async def submit(self, watch: dict[str, Any], confirmation: str) -> dict[str, Any]:
        """Send the order the reader confirmed: once, and only to the account it was confirmed for."""
        return await self._once(watch["symbol"], confirmation, "order", self._carry_out, self._replay)

    async def _carry_out(self, symbol: str, held: dict[str, Any]) -> dict[str, Any]:
        ((ticket, request),) = held["orders"]
        return await self._place(symbol, ticket, held, request=request)

    async def _place(
        self,
        symbol: str,
        ticket: dict[str, Any],
        confirmed: dict[str, Any],
        *,
        request: dict[str, Any] | None = None,
        client_order_id: str = "",
    ) -> dict[str, Any]:
        """One order the reader confirmed: checked against the account this instant, written down, sent.

        ``request`` is the order they were shown, when it was the order itself they confirmed and
        what is sent must be exactly that. A standing order was confirmed as a rule; its request
        is worked out here, at the moment the rule applies. ``confirmed`` names the account the
        confirmation was given for and, for one given moments ago, the provider it was read from.
        """
        self._require_market(confirmed.get("market_revision", self._research.market_revision))
        night = confirmed.get("night") if request is None else None
        touch = self._touch_stop(confirmed.get("standing"))
        try:
            now = await self._account_now(symbol)
        except TradingRefused as unread:
            if (night is None and not touch) or unread.status != 502:
                raise
            # An account that could not be read this minute is no reason to use the order up: at
            # night it waits, as it does for everything else that gives it no moment.
            raise NotYet(str(unread)) from unread
        same_account = (now.account["id"], now.account["paper"]) == (
            confirmed["account_id"],
            confirmed["paper"],
        )
        if (confirmed.get("provider") or now.provider) is not now.provider or not same_account:
            raise TradingRefused(
                [wording.say("账户或它的设置在你确认之后有过变动，这笔订单没有提交。请核对账户后重新确认。")],
                status=409,
            )
        if standing := confirmed.get("standing"):
            if not execution_quotes(self._research.market):
                raise TradingRefused(
                    [
                        wording.say(
                            "现在的行情源的报价不能用来触发订单（收盘价、延迟或参考价），预授权的订单不会按它提交"
                        )
                    ]
                )
            self._check_exit_life(standing)
        # A stop and the puts that stand in for it: a share a put answers for is not this sale's to sell.
        cover, worn = self._stood_in(confirmed.get("standing"), now) if request is None else (None, None)
        if cover and not cover["left_out"]:
            raise HeldBack(cover)  # every share held is under them: not its moment
        if touch:
            self._verify_stop(standing, touch, now)
        try:
            await self._refuse_while_unsettled(symbol, now.provider, now.account)
        except TradingRefused as blocked:
            if night is None:
                raise
            # An order of unknown fate holds the stock back, and goes on doing so: this one waits
            # behind it without being used up, and has its moment again once that one is settled.
            raise NotYet(str(blocked)) from blocked
        if night is not None:
            # Found due in the night session, by the night's own reading. Whether this instant is
            # still that night's, and the line still reached in it, is judged here over again, from
            # readings taken now: where it is not, nothing is sent in any wording (``NotYet``).
            early, latest = True, await self._night_price(symbol, ticket, confirmed, now, night)
        if request is None:
            # Before the open and after the close nothing fills but a limit order. An order confirmed
            # for those hours too is priced there from the price as it stands this instant. Whether the
            # session is on is the broker's clock to say (a day that closes early is known to it alone).
            if night is None:
                early = bool(ticket.get("extended_pct")) and not now.session["open"] and stocks_trade()
                # Priced from the side of the book it deals with - the offer for a buy, the bid for a
                # sale - where there is one: there the last trade may be either side of a wide spread.
                book = now.quote or {}
                facing = finite(book.get("ask" if ticket["side"] == "buy" else "bid")) if early else None
                latest = (facing or book.get("price")) if early else None
            if early and not latest:
                raise TradingRefused(
                    [
                        wording.say(
                            "到了该执行的时候读不到当前价格，盘前盘后的限价无从确定，预授权的订单没有提交。"
                        )
                    ]
                )
            confirmed["early"] = early
            # Where puts stand in for a part of the holding, the stop is in effect for the rest alone.
            within_reach = self._in_reach(now, cover)
            ticket = standing_ticket(ticket, sellable=within_reach, price=latest)
            # Shares an open sell order or a call that was sold lays claim to are out of this sale's
            # reach: of all that is held, or of the shares no put answers for where the sale is for those.
            meant = cover["left_out"] if cover else now.position["shares"]
            confirmed["out_of_reach"] = max(meant - within_reach, 0.0) if ticket["side"] == "sell" else 0.0
            confirmed["spared"], confirmed["used_up"] = cover, worn
            if ticket["side"] == "sell" and ticket["shares"] < 1:
                # Held, but under a call that was sold: say so, or the reader looks for shares that are there.
                tied = now.position["shares"] >= 1 and now.position["covering"] >= 1
                why = (
                    wording.say(
                        "到了该执行的时候，账户持有的看跌期权保护着 {shares} 股到 {until}；"
                        "没有被保护的股票已经被挂在券商的卖单或卖出的看涨期权占着，"
                        "预授权的卖单没有提交，以免卖到被保护的股票。",
                        shares=cover["shares"],
                        until=cover["until"],
                    )
                    if cover
                    else wording.say(
                        "到了该执行的时候，持仓担保着卖出的看涨期权、要先把期权买回来才卖得出，预授权的卖单没有提交。"
                    )
                    if tied
                    else wording.say("到了该执行的时候，这只股票没有可以卖出的持仓，预授权的卖单没有提交。")
                )
                raise TradingRefused([why])
        checked = self._check(symbol, ticket, now)  # the account and the price may have moved since
        if ticket.get("position_review"):
            self._allocation(symbol, ticket, now)
        request = request or checked | {"client_order_id": client_order_id}
        self._require_current(now)
        allowed = confirmed.get("warnings", {}).get(request["client_order_id"], [])
        warnings = await self._review_order(now.provider, request)
        if new := [warning for warning in warnings if warning not in allowed]:
            raise TradingRefused(
                [wording.say("券商返回了未经确认的提醒，请重新预览后确认。"), *new], status=409
            )
        now = await self._after_position_review(symbol, ticket, now)
        standing = confirmed.get("standing")
        if standing and self._store.equity_exit(standing):
            # Review/quotes may have waited while the reader liquidated or bought again. Re-read
            # positions after review: the old epoch cannot dispatch even when the share count matches.
            try:
                latest = await self._account_now(symbol)
            except TradingRefused as unread:
                if (night is not None or touch) and unread.status == 502:
                    raise NotYet(str(unread)) from unread
                raise
            self._require_current(now)
            self._check_exit_life(standing)
            new_cover, _ = self._stood_in(standing, latest)
            if new_cover and not new_cover["left_out"]:
                raise HeldBack(new_cover)
            if touch:
                if latest.session["open"] != now.session["open"]:
                    raise NotYet(wording.say("当前时段不在这条止损的授权范围内。"))
                self._verify_stop(standing, touch, latest)
            reachable = self._in_reach(latest, new_cover)
            if float(request["qty"]) > standing_ticket(standing["ticket"], sellable=reachable)["shares"]:
                raise TradingRefused([wording.say("提交前可卖股数已变化，这笔预授权卖单没有提交。")])
        if night is not None and (not self.state()["enabled"] or not self.night() or night_began() != night):
            # Asked once more after everything that was awaited, at the last step before the write,
            # and before the switches are asked for as at any hour: one thrown while the night was
            # being read leaves the order waiting, not refused.
            raise NotYet(wording.say("下单的开关或夜盘预授权刚刚被关闭，或这一场夜盘已经结束"))
        if night is not None and not self._live(
            confirmed["standing"]["advisory_id"], confirmed["standing"]["step_id"]
        ):
            raise NotYet(wording.say("这条线已经不在计划里"))  # withdrawn while the night was read
        self._require_current(now)
        self._require_enabled()
        if confirmed.get("expires", float("inf")) < time.monotonic():
            raise TradingRefused([wording.say("这次确认已经过期，请重新预览订单。")], status=409)
        self._check_preview_units(symbol, confirmed)
        if confirmed.get("kind") in {"plan", "correction"} or ticket.get("position_review"):
            self._require_price_units(symbol)
        if confirmed.get("standing"):
            self._require_still_standing(symbol, confirmed)
            # A tranche is bought one way: not in shares while an option order stands for it.
            self._one_way(symbol, confirmed["standing"], now.account, now.options, now.working)
        record = {"symbol": symbol, "client_order_id": request["client_order_id"], "request": request}
        record |= {"paper": now.account["paper"], "account_id": now.account["id"]}
        if ref := ticket.get("position_review"):
            self._allocation(symbol, ticket, now)
            record["position_review"] = ref
        self._shared_order(now, record)
        if confirmed.get("kind") in ("order", "plan"):
            matches, _ = self._repeats(request, now)
            shown = confirmed["repeats"][request["client_order_id"]]
            if matches - shown:
                raise TradingRefused(
                    [wording.say("预览后发现新的可能重复订单，本单未发出。请重新预览，核对后再确认。")],
                    status=409,
                )
        if not self._store.open_order(record):
            return self._replay(symbol, request["client_order_id"])
        return await self._send(now.provider, now.account, symbol, request)

    async def _night_price(
        self,
        symbol: str,
        ticket: dict[str, Any],
        confirmed: dict[str, Any],
        now: Snapshot,
        night: datetime,
    ) -> float:
        """The price an order found due in the night session is priced from - the side of the
        night's book it deals with - or ``NotYet``: this is not its moment after all.

        The planner said so from a reading up to a minute old. Here, with the account just read,
        everything it went by is asked again and nothing is taken from it: that the reader has the
        night switched on and the order is of the kind and was confirmed for the hours around the
        session; that it is still the night that began at ``night``, by the calendar and by the
        broker's own clock, asked now; and that the night's own reading, taken now, shows the line
        reached as ``plan.night_reached`` has it. A reading that cannot be had is no reading.
        """
        standing = confirmed["standing"]
        step = self._step(self._store.advisory(standing["advisory_id"]), standing["step_id"])
        # Only an order with a limit of its own goes at night: what is sent there is then never
        # further from the price the reader confirmed than the margin they confirmed.
        fit = ticket.get("extended_pct") and ticket.get("type") == "limit" and step is not None
        if not self.night() or not fit:
            raise NotYet(wording.say("夜盘预授权没有开启，或这条预授权不是为盘前盘后确认的限价单"))
        if not self._live(standing["advisory_id"], standing["step_id"]):
            raise NotYet(wording.say("这条线已经不在计划里"))
        if now.session["open"] or night_began() != night:
            raise NotYet(wording.say("这一场夜盘已经结束"))
        # Whatever goes wrong asking about the night - a source that fails, an answer nobody
        # foresaw - is no answer, and no answer is no moment: nothing of it uses the order up.
        try:
            on = (await now.provider.night_session()) is True  # type: ignore[attr-defined]
        except Exception as error:
            log.warning("the night session could not be asked after for %s: %r", symbol, error)
            on = False
        if not on:
            raise NotYet(wording.say("{broker} 的时钟没有确认夜盘开着", broker=self._at))
        # A stock halted at night has its order accepted and held for a later session, and a book
        # from just before the halt still looks fresh: the broker is asked about the stock itself.
        try:
            listed = (await now.provider.night_tradable(symbol)) is True  # type: ignore[attr-defined]
        except Exception as error:
            log.warning("whether %s trades tonight could not be asked: %r", symbol, error)
            listed = False
        if not listed:
            raise NotYet(
                wording.say(
                    "{broker} 没有确认 {symbol} 今晚能在夜盘交易（不在夜盘名单里，或在夜盘停牌）",
                    broker=self._at,
                    symbol=symbol,
                )
            )
        market = self._research.market
        try:
            reading = (await market.night_quotes([symbol])).get(symbol)  # type: ignore[union-attr]
        except SourceError as error:
            raise NotYet(wording.say("读不到夜盘的行情（{error}）", error=error)) from error
        except Exception as error:
            log.exception("reading the night's prices of %s failed", symbol)
            raise NotYet(wording.say("读不到夜盘的行情（{error}）", error=type(error).__name__)) from error
        if market is not self._research.market:
            raise NotYet(wording.say("行情来源刚刚变更"))
        self._research.check_units(symbol, reading)
        self._require_price_units(symbol)
        moment = utcnow()
        book = night_book(reading, began=night, now=moment)
        if book is None or not night_reached(step, reading, ticket["extended_pct"], began=night, now=moment):
            raise NotYet(wording.say("按发单前重新读到的夜盘成交和买卖报价，这条线此刻没有到价"))
        if ticket["side"] == "buy":
            # Under its stop the plan buys nothing: by this reading too, whatever the planner's
            # showed. The stop is the one in force now - an outcome may have brought in another -
            # and it is its price that counts here, whether it waits for a touch or for a close.
            plan = (self._store.advisory(standing["advisory_id"]) or {}).get("analysis", {}).get("plan")
            states = self._store.plan_states(standing["advisory_id"])
            now_stands = table(plan, happened(plan, states)) if plan and "stop" in plan else None
            stop = finite(((now_stands or {}).get("stop") or {}).get("price"))
            price = finite(reading.get("price"))  # type: ignore[union-attr]
            if now_stands is None or spoken(now_stands, states) or (stop and price and price <= stop):
                raise NotYet(
                    wording.say("按发单前重新读到的夜盘成交价，价格已经在止损位或以下：夜盘里不买入")
                )
        return book[1] if ticket["side"] == "buy" else book[0]

    def _live(self, advisory_id: int, step_id: str) -> bool:
        """Whether a price line is still among the steps of its plan as the plan stands now: an
        event's outcome may have withdrawn it since its order was claimed, and what takes orders
        out of service then reaches those on file, not the one being judged."""
        current = self._store.advisory(advisory_id) or {}
        plan = (current.get("analysis") or {}).get("plan")
        if not plan or "stop" not in plan or current.get("split_at"):
            return False
        now_stands = table(plan, happened(plan, self._store.plan_states(advisory_id)))
        return any(step["id"] == step_id for step in steps(now_stands))

    def _step(self, advisory: dict[str, Any] | None, step_id: str) -> dict[str, Any] | None:
        """The step of a plan as it was written that an order is filed under - for an order in
        options, the step its use is the counterpart of, ``position`` for the holding - with its
        kind and its price; None when the plan has no such step."""
        key = step_id.removeprefix(OPTION_STEP)
        if key == POSITION:
            return {"id": POSITION, "kind": POSITION, "price": None}
        plan = ((advisory or {}).get("analysis") or {}).get("plan")
        return next((step for step in written(plan) if step["id"] == key), None)

    def _on_a_reading(self, advisory_id: int, step_id: str) -> bool:
        """Whether a step is an event of the slower kind (``plan.advisory``) in the plan it belongs to."""
        plan = ((self._store.advisory(advisory_id) or {}).get("analysis") or {}).get("plan") or {}
        return advisory(next((event for event in events(plan) if event["id"] == step_id), None))

    def _never_on_a_reading(self, advisory_id: int, step_id: str) -> None:
        """An event decided by an indicator of the slower kind (``plan.ADVISORY_METRICS``) tells the
        reader what came of it and sends nothing: no order is taken to be confirmed in advance for
        one of its outcomes, and none is put on file. Held here as well as where the reader is told
        why (``Planner.standing_terms``), so that no other way in reaches the file; and once more
        in ``fire``, so that one which reached the file all the same is not sent from it."""
        if self._on_a_reading(advisory_id, step_id):
            raise TradingRefused(
                [wording.say("这件事按趋势类指标判断，只用来提醒你：不能为它的结果预授权订单。")], status=409
            )

    def _one_way(
        self,
        symbol: str,
        filed: dict[str, Any],
        account: dict[str, Any] | None,
        held: list[dict[str, Any]],
        working: list[dict[str, Any]],
    ) -> None:
        """A tranche is bought one way, and this is where that is held to: before an order for one
        is taken to be confirmed, before it is put on file, and at the last step before it is sent.

        A put sold at a tranche's price and a limit buy there wait for the same thing, and so do a
        call and the shares it is bought in place of: with both in place the reader buys two
        tranches where the plan has one. Which way a tranche is done is theirs to choose
        (``Planner.set_ways``), and an order is taken only for the way chosen: in shares while no
        option order stands for it (``uses.standing_for``: confirmed in advance, on its way, working
        for its day, or the contract it opened still held); in options only as the use chosen, and
        while no order in shares is confirmed for it in advance (``uses.in_shares``), none rests for
        it at the broker (``plan.placed``), and no other option order stands for it.

        ``filed`` is the order as it is, or would be, filed: the plan, the step - for an order in
        options ``OPTION_STEP`` and the step its use is the counterpart of - which condition, and
        the ticket. ``account``, ``held`` and ``working`` are the account, the stock's options and
        its orders at the broker as whoever asks read them. Only a tranche can be bought twice: a
        sale lays claim to its shares already (invariants 1 and 20), and a stop and a put are
        meant to be had together. Raises ``TradingRefused``, with the reason, where it does not hold.
        """
        advisory = self._store.advisory(filed["advisory_id"])
        step = self._step(advisory, filed["step_id"])
        if step is None or step["kind"] != "buy" or step.get("price") is None:
            return
        ways = (advisory or {}).get("plan_ways")
        rows = self._store.standing(symbol)
        live = uses.in_force(self._store, symbol, account=account, held=held, today=market_day())
        mine = [row for row in rows if row["id"] != filed.get("id")]  # an order is not in its own way
        other = uses.standing_for(step, uses=live, standing=mine, advisory_id=filed["advisory_id"])
        if not filed["step_id"].startswith(OPTION_STEP):
            if filed["branch"] != "due" or filed["ticket"].get("side") != "buy":
                return
            if use := in_options(ways, step["id"]):
                raise TradingRefused(
                    [
                        wording.say(
                            "这一批你选的是用期权来做（{use}）。一批只用一种做法买："
                            "想预授权正股订单，先把这一步的做法改回正股。",
                            use=wording.say(OPTION_NAMES[use]),
                        )
                    ],
                    status=409,
                )
            if other:
                raise TradingRefused(
                    [
                        wording.say(
                            "这一批已经有期权委托在替它等着：它结束之前，不能再为这一批预授权正股订单。"
                        )
                    ],
                    status=409,
                )
            return
        use = filed["branch"]
        if way_of(ways, step["id"]) != use:
            raise TradingRefused(
                [
                    wording.say(
                        "这一批现在不是按“{use}”来做的：做法在计划里改过，请按现在的做法重新确认。",
                        use=wording.say(OPTION_NAMES[use]),
                    )
                ],
                status=409,
            )
        if uses.in_shares(step["id"], standing=mine, advisory_id=filed["advisory_id"]):
            raise TradingRefused(
                [wording.say("这一批还有一条正股预授权在生效：先撤销它，再用期权来做，否则到价会买两份。")],
                status=409,
            )
        if placed(step, working):
            raise TradingRefused(
                [wording.say("这一批在券商已经挂着买单：先撤掉它，再用期权来做，否则到价会买两份。")],
                status=409,
            )
        if other:
            raise TradingRefused(
                [wording.say("这一批已经有一笔期权委托在替它等着：一批只下一张，等它有了结果再说。")],
                status=409,
            )

    def _touch_stop(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row or row["branch"] != "due" or row["ticket"].get("side") != "sell":
            return None
        step = self._step(self._store.advisory(row["advisory_id"]), row["step_id"])
        if step and step["kind"] == "stop" and step.get("basis") != "close":
            return step
        return None

    def _verify_stop(self, row: dict[str, Any], step: dict[str, Any], now: Snapshot) -> None:
        """Both reads must still support the sale, including the last one after broker review."""
        symbol, ticket = row["symbol"], row["ticket"]
        regular = bool(now.session["open"])
        if not regular and not (ticket.get("extended_pct") and stocks_trade()):
            raise NotYet(wording.say("当前时段不在这条止损的授权范围内。"))
        line, today = step["price"], market_day()
        cover = stands_in(
            self._at_the_bell(symbol, now),
            shares=now.position["shares"],
            price=line,
            stop=line,
            today=today,
            closed=session_over() or closed_for_the_day(now.session, today),
        )
        if cover and not cover["left_out"] and cover.get("down_to"):
            line = cover["down_to"]
        if ticket.get("event_day") == today.isoformat():
            run = self._research.stop_observations.get(symbol)
            stream = getattr(self._research.market, "streaming", None) or {}
            if (
                not run
                or run.order_id != row["id"]
                or run.advisory_id != row["advisory_id"]
                or run.line != line
                or run.hearing != (stream.get("since"), today, regular)
                or stream.get("state") != "live"
                or (threshold := run.threshold(utcnow(), monotonic())) is None
            ):
                raise NotYet(wording.say("事件止损还缺少连续、实时的成交确认。"))
            line = threshold
        if not stops.confirmed(now.quote or {}, line, utcnow()):
            raise NotYet(wording.say("触价止损复核未通过，价格已收复或新鲜的双边报价不足以确认。"))

    def _stood_in(
        self, standing: dict[str, Any] | None, now: Snapshot
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The puts the account holds, as read this instant, that stand in for the stop a sale
        confirmed in advance is for, and how far they reach (``overlays.stands_in``) - and those
        that would but for the put sold under each, used up at this price (``overlays.used_up``).
        Neither for any other order.

        A stop and a put are two ways of doing one thing. A share under a put struck no lower than
        the stop and not yet expired loses no more than it would have at the stop, and selling it
        from under the put would leave the reader with a put and nothing it protects. So such a
        share is not this sale's to sell: where the puts answer for every share held nothing is
        sent (the planner does not report such a stop due), and where they answer for a part, what
        is sold is the rest. Here the rule is held to at the last step before the write and against
        the very reading the order is checked by, so that nothing the planner could not read, or
        got wrong, sells a share from under a put.

        A put with one sold under it, whatever the two expire, protects down to that strike and no
        further: at and under it, its shares are this sale's again. That is asked of the price as
        the market source gives it at this instant, by the price the stop itself is judged by
        (``plan.judged_by``) - and where no price can be read, as at the stop: nothing is taken to
        be used up that was not seen to be, and the order stays on file.

        On the evening of the puts' last day the account may show the shares without them, while
        the broker is still exercising them: then the puts it had when the bell rang count, whole,
        as the planner wrote them down (``overlays.at_the_bell``, ``Store.put_settlement``) -
        that evening and after, for as long as nothing proves what became of them, whatever their
        strike: an exercise takes the shares of a put struck under the stop as well. The
        bell is four o'clock, or earlier where the broker's own clock says that day's session is
        over: a day that closes early is known to it alone.
        """
        if not standing or standing["ticket"].get("side") != "sell":
            return None, None
        advisory = self._store.advisory(standing["advisory_id"]) or {}
        stop = stop_of((advisory.get("analysis") or {}).get("plan"), standing["step_id"])
        today = market_day()
        closed = session_over() or closed_for_the_day(now.session, today)
        options = self._at_the_bell(standing["symbol"], now)
        if stop is None:
            # No stop's sale, so no put stands in for it - but shares an exercise may be taking
            # are no sale's to sell, a target's no more than a stop's.
            doubt = settling(options, now.position["shares"])
            if doubt is None:
                return None, None
            held = int(now.position["shares"] // 1)
            cover = {"contracts": doubt["contracts"], "shares": doubt["shares"], "until": doubt["day"]}
            return cover | {"left_out": held - doubt["shares"], "settling": doubt}, None
        asked = {"shares": now.position["shares"], "stop": stop["price"], "today": today, "closed": closed}
        asked |= {"price": finite(judged_by(stop, now.quote or {}))}
        return stands_in(options, **asked), used_up(options, **asked)

    def _at_the_bell(self, symbol: str, now: Snapshot) -> list[dict[str, Any]]:
        """The stock's options in this reading of the account and, from the bell of their last
        day, the puts written down that nothing has accounted for yet (``overlays.at_the_bell``,
        ``Store.put_settlement``), for this account."""
        today = market_day()
        return counted(
            now.options,
            self._store.put_settlement(symbol, now.account["id"]),
            account=now.account["id"],
            today=today,
            closed=session_over() or closed_for_the_day(now.session, today),
        )

    def settling(self, symbol: str, now: Snapshot) -> dict[str, Any] | None:
        """Puts past the bell of their last day that nothing has accounted for, in this reading of
        the account (``overlays.settling``: ``contracts``, ``shares`` an exercise may yet take,
        ``day``). None where nothing is in doubt. Whatever order is asked about: for whoever must
        not sell those shares, or must say so before the reader does."""
        return settling(self._at_the_bell(symbol, now), now.position["shares"])

    @staticmethod
    def _in_reach(now: Snapshot, cover: dict[str, Any] | None) -> float:
        """The shares a sale confirmed in advance may sell at this instant: what the broker lets be
        sold and, for a stop that puts stand in for a part of the holding for (``cover``), no more
        than the shares no put answers for.

        Shares an open sell order already lays claim to come off those first. Were they taken to
        be the puts' own, a stop left resting at the broker and this sale would sell the same
        shares twice over, the second time from under a put: so with every order at the broker
        filled and this one too, the shares the puts answer for are still there. A call that was
        sold is taken to lie over the shares the puts answer for, as in a collar - the shares it
        holds are out of what the broker lets be sold already, and are not taken off twice.
        """
        return stop_sellable(now.position["sellable"], committed_to_sell(now.working), cover)

    def _check_exit_life(self, row: dict[str, Any]) -> None:
        if not self._store.exit_current(row):
            raise TradingRefused([self._store.exit_ended()], status=409)

    def _require_still_standing(self, symbol: str, confirmed: dict[str, Any]) -> None:
        """An order confirmed in advance goes out only while what it was confirmed for still stands:
        its plan in force, the order itself claimed for this one attempt, its step - for an order in
        options, the step its use is the counterpart of - not dealt with, and its date not passed."""
        standing = confirmed["standing"]
        self._require_standing()
        self._require_price_units(symbol)
        self._check_exit_life(standing)
        if (
            standing["ticket"].get("side") == "buy" or standing["branch"] in ("long_call", "cash_secured_put")
        ) and self._research.observing(symbol):
            raise TradingRefused([wording.say("事件止损观察中，已阻止本次自动加仓。")])
        latest = self._store.latest_advisory(symbol)
        active = self._store.standing_order(standing["id"])
        states = self._store.plan_states(standing["advisory_id"])
        step = states.get(standing["step_id"].removeprefix(OPTION_STEP), {})
        if (
            latest is None
            or latest["id"] != standing["advisory_id"]
            or active is None
            or active["status"] != "firing"
            or step.get("status") in ("done", "skipped")
            or parse_iso(standing["expires_at"]) <= utcnow()
            or (confirmed["by_model"] and not self._settings["trading"]["standing_on_model"])
        ):
            raise TradingRefused([wording.say("预授权条件已经变化，这笔订单没有提交。")], status=409)

    # --- an order in listed options: confirmed at the moment, or in advance for the next session ---

    def _require_options(self) -> None:
        self._accepting()
        state = self.state()
        if not state["options"]:
            raise TradingRefused([state["options_reason"]], status=403)

    async def _options_now(self, symbol: str, ticket: dict[str, Any], now: Snapshot) -> OptionBook:
        """The legs' quotes and the stock's option orders still working, read just now; fails closed."""
        rows = ticket.get("legs") if isinstance(ticket.get("legs"), list) else []
        contracts = [row.get("contract") for row in rows if isinstance(row, dict)]
        # Only what reads as a contract is asked about, and no more of them than an order may have legs.
        contracts = [contract for contract in contracts if contract_terms(contract)][:2]
        market = self._research.market
        if not execution_options(market):
            raise TradingRefused(
                [wording.say("现在的行情源无法提供可用来核对期权委托的即时报价。")], status=403
            )
        try:
            working = await now.provider.open_option_orders(symbol)  # type: ignore[attr-defined]
            quotes = await market.option_quotes(contracts)  # type: ignore[union-attr]
        except SourceError as error:
            raise TradingRefused(
                [wording.say("读不到期权此刻的报价或挂单，现在不能下期权单：{error}", error=error)],
                status=502,
            ) from error
        self._require_current(now)
        if market is not self._research.market:
            raise TradingRefused([wording.say("行情来源刚刚变更，请重新预览订单。")], status=409)
        if not execution_options(market):
            raise TradingRefused(
                [wording.say("现在的行情源无法提供可用来核对期权委托的即时报价。")], status=403
            )
        free = now.position["sellable"]
        if not now.position["counted"]:  # our own count: a call still being sold takes its shares as well
            free -= LOT * sum(
                (order.get("contracts") or 0.0) - (order.get("filled") or 0.0)
                for order in working
                for leg in order["legs"]
                if (leg["side"], leg["intent"], leg["kind"]) == ("sell", "open", "call")
            )
        return OptionBook(quotes, working, max(free, 0.0))

    def _check_option(
        self, symbol: str, ticket: dict[str, Any], now: Snapshot, book: OptionBook
    ) -> dict[str, Any]:
        self._portfolio_guard(symbol)
        request, problems = option_order(
            symbol,
            ticket,
            quotes=book.quotes,
            account=now.account,
            shares=now.position["shares"],
            free_shares=book.free_shares,
            held=now.options,
            working=book.working,
            market_open=bool(now.session["open"]),
            today=market_day(),
            max_order_pct=self._settings["trading"]["max_order_pct"],
        )
        if problems:
            raise TradingRefused(problems)
        return request

    def _option_cautions(self, request: dict[str, Any], now: Snapshot, book: OptionBook) -> list[str]:
        """What the reader should know before confirming an option order; none of it stops the order."""
        legs, contracts = request["legs"], int(request["qty"])
        cautions = []
        same = [(leg["contract"], leg["side"], leg["intent"]) for leg in legs]
        if any(
            [(leg["contract"], leg["side"], leg["intent"]) for leg in order["legs"]] == same
            for order in book.working
        ):
            cautions.append(
                wording.say(
                    "{broker} 上已经挂着一笔同样合约、同样方向的期权委托。"
                    "请确认是要再下一笔，而不是重复提交。",
                    broker=self._at,
                )
            )
        for leg in legs:
            bid, ask = (book.quotes[leg["contract"]][side] or 0.0 for side in ("bid", "ask"))
            if ask and (ask - bid) / ((ask + bid) / 2) * 100 > WIDE_SPREAD_PCT:
                cautions.append(
                    wording.say(
                        "{expiry} 行权价 {strike} 这张合约的买卖价差偏大（{bid} / {ask}）："
                        "成交价可能比你看到的差，限价单也可能挂着不成交。",
                        expiry=leg["expiry"],
                        strike=f"{leg['strike']:g}",
                        bid=f"{bid:.2f}",
                        ask=f"{ask:.2f}",
                    )
                )
        opened = {(leg["side"], leg["kind"]) for leg in legs if leg["intent"] == "open"}
        if ("sell", "call") in opened:
            cautions.append(
                wording.say(
                    "卖出看涨后，担保它的 {shares} 股在到期或买回之前卖不出去："
                    "挂在券商的止损单、预授权的卖单到时都不会成交。到期时高于行权价，这些股票按行权价卖出。",
                    shares=contracts * LOT,
                )
            )
        if request["use"] == "cash_secured_put":
            cautions.append(
                wording.say(
                    "到期时跌穿行权价，要按行权价买入 {shares} 股，跌得再深也一样；"
                    "担保的资金在那之前被占用。",
                    shares=contracts * LOT,
                )
            )
        if ("buy", "put") in opened:
            cautions.append(
                wording.say("付出的权利金是保护的成本：到期时股价在行权价以上，这笔钱就全部花掉了。")
            )
        if request["use"] == "put_spread":
            cautions.append(
                wording.say("跌到卖出的那张看跌的行权价以下，这个做法就不再保护：那以下的亏损仍由持仓承担。")
            )
        if any(leg["expiry"] == market_day().isoformat() for leg in legs):
            cautions.append(
                wording.say("这张合约今天到期：收盘后没有平掉的部分会按券商的规则自动行权或作废。")
            )
        return cautions

    async def prepare_option(
        self,
        watch: dict[str, Any],
        ticket: dict[str, Any],
        *,
        advisory_id: int | None = None,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        """Check an option order against the account and the quotes as they are; hold it for confirmation.

        ``advisory_id`` and ``step_id`` say which step of which plan it is for, as the planner files
        an order in options (``Planner.option_terms``): it is then written down with that step and
        stands for it while it lasts (``uses.py``). An order that buys a tranche another way - a put
        sold at its price, a call in place of its shares - is taken only so: for a tranche named,
        and as the way the reader chose for it (``_one_way``).
        """
        self._require_options()
        symbol = watch["symbol"]
        now = await self._account_now(symbol)
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        book = await self._options_now(symbol, ticket, now)
        confirmation = f"advisor-{uuid.uuid4().hex[:24]}"
        request = self._check_option(symbol, ticket, now, book) | {"client_order_id": confirmation}
        filed = None
        if step_id is not None and request["use"] != "close":
            filed = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id}
            filed |= {"branch": request["use"], "ticket": ticket}
            self._for_its_step(filed)
            self._one_way(symbol, filed, now.account, now.options, now.working)
        elif request["use"] in WAYS["buy"]:
            raise TradingRefused(
                [wording.say("这种期权单是计划里某一批买入的另一种做法：请从计划里的那一步下单。")]
            )
        self._hold(confirmation, "option", now, symbol=symbol, orders=[(ticket, request)], filed=filed)
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "summary": describe(request),
            "cash": option_cash(request),
            "cautions": [
                *self._option_cautions(request, now, book),
                wording.say("委托当日有效：今天收盘前没有成交就自动作废，不会留到明天。"),
            ],
        }

    async def submit_option(self, watch: dict[str, Any], confirmation: str) -> dict[str, Any]:
        """Send the option order the reader confirmed: once, and only to the account it was confirmed for."""
        return await self._once(watch["symbol"], confirmation, "option", self._carry_out_option, self._replay)

    async def _carry_out_option(self, symbol: str, held: dict[str, Any]) -> dict[str, Any]:
        ((ticket, request),) = held["orders"]
        now = await self._account_now(symbol)
        same_account = (now.account["id"], now.account["paper"]) == (held["account_id"], held["paper"])
        if held["provider"] is not now.provider or not same_account:
            raise TradingRefused(
                [wording.say("账户或它的设置在你确认之后有过变动，这笔委托没有提交。请核对账户后重新确认。")],
                status=409,
            )
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        book = await self._options_now(symbol, ticket, now)
        self._check_option(symbol, ticket, now, book)  # the account and the quotes may have moved since
        self._require_current(now)
        self._require_options()
        if held["expires"] < time.monotonic():
            raise TradingRefused([wording.say("这次确认已经过期，请重新预览委托。")], status=409)
        record = {"symbol": symbol, "client_order_id": request["client_order_id"], "request": request}
        record |= {"paper": now.account["paper"], "account_id": now.account["id"]}
        self._check_preview_units(symbol, held)
        if filed := held.get("filed"):  # for a step of the plan: as it stands this instant, like the rest
            self._require_price_units(symbol)
            record["step"] = self._for_its_step(filed)
            self._one_way(symbol, filed, now.account, now.options, now.working)
        self._shared_order(now, record)
        if not self._store.open_order(record):
            return self._replay(symbol, request["client_order_id"])
        return await self._send(now.provider, now.account, symbol, request)

    def _for_its_step(self, filed: dict[str, Any]) -> dict[str, Any]:
        """The step an option order is for, as it is written down with the order (``Store.open_order``):
        its kind and its price. The plan it names has to be the one in force, have that step, and the
        order has to be a use that is that kind of step's counterpart (``plan.WAYS``)."""
        latest = self._store.latest_advisory(filed["symbol"])
        step = (
            self._step(latest, filed["step_id"]) if latest and latest["id"] == filed["advisory_id"] else None
        )
        if step is None or filed["branch"] not in WAYS.get(step["kind"], ()):
            raise TradingRefused(
                [wording.say("这一步所属的计划已替换，或者这张期权单不是这一步的做法，没有提交。")],
                status=409,
            )
        return {"kind": step["kind"], "price": step.get("price")}

    async def prepare_option_standing(
        self,
        watch: dict[str, Any],
        ticket: dict[str, Any],
        *,
        advisory_id: int,
        step_id: str,
        branch: str,
        condition: str,
        notes: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Check an option order the reader wants sent once the regular session is open, and hold it.

        It is checked today as an order sent now would be (``option_order``), taking the session to
        be open: the account's level and buying power, the shares behind it, and its limit against
        the quotes as they can be read - that limit is the worst price it may go at. What it meets
        when it is sent is checked then (``_place_option``). ``step_id`` and ``branch`` are where
        the planner files it: under the step its use is the counterpart of, as that use. Only a use
        that opens a position is taken: what is held is closed at the moment, by the reader's hand.
        """
        self._require_standing()
        self._require_options()
        symbol = watch["symbol"]
        now = await self._account_now(symbol)
        book = await self._options_now(symbol, ticket, now)
        request = self._check_option(
            symbol, ticket, now._replace(session={"open": True, "next_open": None}), book
        )
        if request["use"] != branch:
            raise TradingRefused([wording.say("这笔委托不是计划卡片上这种做法的委托，不能为它预授权。")])
        filed = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id}
        self._one_way(
            symbol, filed | {"branch": branch, "ticket": ticket}, now.account, now.options, now.working
        )
        armed = [row for row in self._store.standing(symbol) if row["status"] == "armed"]
        if any((row["advisory_id"], row["step_id"]) == (advisory_id, step_id) for row in armed):
            raise TradingRefused(
                [wording.say("这里已经有一条期权预授权：先撤销它，再重新授权。")], status=409
            )
        if len(armed) >= MAX_STANDING:
            raise TradingRefused(
                [wording.say("一只股票最多同时有 {most} 条预授权。", most=MAX_STANDING)], status=409
            )
        template = {
            "legs": [{key: leg[key] for key in ("contract", "side", "intent")} for leg in request["legs"]],
            "contracts": int(request["qty"]),
            "limit_price": float(request["limit_price"]),
            "expiry": request["legs"][0]["expiry"],
        }
        # It may wait for the session a few days, and never into the day its contract expires: an
        # order that opens a position is not taken then.
        last_day = datetime.combine(date.fromisoformat(template["expiry"]), datetime.min.time(), MARKET_TZ)
        expires = min(utcnow() + timedelta(days=OPTION_STANDING_DAYS), last_day)
        opens = now.session.get("next_open")
        if not now.session["open"] and opens and parse_iso(opens) >= expires:
            raise TradingRefused(
                [
                    wording.say(
                        "这张合约到期之前已经没有可以提交的交易时段（到期当天不能再开新仓）：请选更远的到期日。"
                    )
                ]
            )
        confirmation = f"standing-{uuid.uuid4().hex[:20]}"
        record = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id, "branch": branch}
        record |= {"account_id": now.account["id"], "paper": now.account["paper"], "ticket": template}
        self._hold(
            confirmation,
            "standing",
            now,
            symbol=symbol,
            record=record | {"condition": condition, "expires_at": iso(expires)},
        )
        cash = option_cash(request)
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "condition": condition,
            "summary": describe_standing(template),
            "estimate": (
                wording.say("按你确认的限价，最多付出 {cash} 美元", cash=f"{-cash:,.0f}")
                if cash < 0
                else wording.say("按你确认的限价，至少收入 {cash} 美元", cash=f"{cash:,.0f}")
            ),
            "valid_until": iso(expires),
            "cautions": [
                wording.say(
                    "常规交易时段开盘后，系统会直接向 {broker} 提交这笔期权委托，不会再问你。",
                    broker=self._at,
                ),
                wording.say(
                    "提交之前仍会按当时的账户和报价核对：期权权限或购买力不够、担保它的持仓不在了、"
                    "读不到报价、账户或密钥变了，都不会提交，并且会通知你。"
                ),
                wording.say(
                    "价格按提交时的报价定（买入按卖价、卖出按买价），不会比你确认的限价差；"
                    "到时报价比你的限价差，就按你的限价挂出，可能不成交。"
                ),
                wording.say(
                    "委托当日有效，只发一次：当天收盘前没有成交就作废，这条预授权也就用掉了。"
                    "看板会提醒你，不会重发。"
                ),
                wording.say(
                    "新的研判写出新计划时：新计划仍然建议这种做法（保护要还是同一个到期日，"
                    "卖出或买入期权所对应的那一步还在原来的价位），这条预授权继续有效；"
                    "否则立刻作废，并且马上通知你。你也可以随时撤销。"
                ),
                *self._option_cautions(request, now, book),
                *notes,
            ],
        }

    async def _session_open(self) -> bool:
        """Whether the regular session is on, by the broker's clock (the market source's where the
        broker has none); False when nobody can say."""
        read_clock = getattr(self._research.broker, "clock", None) or getattr(
            self._research.market, "clock", None
        )
        try:
            session = await read_clock() if read_clock else None
        except SourceError:
            return False
        return isinstance(session, dict) and session.get("open") is True

    async def _place_option(
        self, symbol: str, template: dict[str, Any], confirmed: dict[str, Any], client_order_id: str
    ) -> dict[str, Any]:
        """An option order the reader confirmed in advance: priced and checked this instant, written
        down, sent.

        They confirmed the contracts, how many, and the worst price it may go at. Here it is priced
        from the quotes as they are (``option_standing_ticket``) and checked as an order confirmed
        at the moment is checked just before it leaves: against the account, the options it holds,
        its option orders still working and those quotes.
        """
        now = await self._account_now(symbol)
        same_account = (now.account["id"], now.account["paper"]) == (
            confirmed["account_id"],
            confirmed["paper"],
        )
        if confirmed["provider"] is not now.provider or not same_account:
            raise TradingRefused(
                [wording.say("账户或它的设置在你确认之后有过变动，这笔委托没有提交。请核对账户后重新确认。")],
                status=409,
            )
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        book = await self._options_now(symbol, template, now)
        ticket, confirmed["at_its_limit"] = option_standing_ticket(template, book.quotes)
        request = self._check_option(symbol, ticket, now, book) | {"client_order_id": client_order_id}
        self._require_current(now)
        self._require_options()
        self._require_still_standing(symbol, confirmed)
        self._one_way(symbol, confirmed["standing"], now.account, now.options, now.working)
        record = {"symbol": symbol, "client_order_id": client_order_id, "request": request}
        record |= {"paper": now.account["paper"], "account_id": now.account["id"]}
        # Written down with the step it is for: it stands for that step while it lasts (``uses.py``).
        record["step"] = self._for_its_step(confirmed["standing"])
        self._shared_order(now, record)
        if not self._store.open_order(record):
            return self._replay(symbol, client_order_id)
        return await self._send(now.provider, now.account, symbol, request)

    # --- another price for an order that is already working ----------------------------

    @staticmethod
    def _resting(working: list[dict[str, Any]], order_id: str) -> dict[str, Any] | None:
        """The working order of that id, whether it stands alone or is attached to another."""
        every = (order for entry in working for order in (entry, *(entry.get("legs") or [])))
        return next((order for order in every if order["id"] == order_id), None)

    def _changed(self, order: dict[str, Any], prices: dict[str, Any], now: Snapshot) -> dict[str, Any]:
        self._portfolio_guard(order.get("symbol", ""))
        change, problems = price_change(
            order, prices, account=now.account, max_order_pct=self._settings["trading"]["max_order_pct"]
        )
        if problems:
            raise TradingRefused(problems)
        return change

    async def prepare_change(
        self, watch: dict[str, Any], order_id: str, prices: dict[str, Any]
    ) -> dict[str, Any]:
        """Check new prices for a working order against things as they are, and hold them for confirmation."""
        self._require_enabled()
        if not hasattr(self._research.broker, "replace_order"):
            raise TradingRefused(
                [
                    wording.say(
                        "{broker} 的账户不能从看板改价：要换价格，请撤掉这笔挂单再重新下单。", broker=self._at
                    )
                ]
            )
        symbol = watch["symbol"]
        now = await self._account_now(symbol)
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        order = self._resting(now.working, order_id)
        if order is None:
            raise TradingRefused(
                [wording.say("这笔挂单已经不在了：它可能刚成交、被撤销，或者已经改过。请刷新后再看。")],
                status=409,
            )
        change = self._changed(order, prices, now)
        confirmation = f"advisor-{uuid.uuid4().hex[:24]}"
        # The order is kept as it stood when the reader was shown it, to be compared with how it stands later.
        self._hold(
            confirmation, "change", now, symbol=symbol, order=dict(order), prices=prices, id=confirmation
        )
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "summary": describe_change(order, change),
            "cautions": self._change_cautions(order, change, now),
        }

    def _change_cautions(self, order: dict[str, Any], change: dict[str, Any], now: Snapshot) -> list[str]:
        """What the reader should know before confirming a new price; none of it stops the change."""
        buying, quote = order["side"] == "buy", now.quote or {}
        limit, stop = finite(change.get("limit_price")), finite(change.get("stop_price"))
        cautions = []
        if order.get("order_class") in ("bracket", "oco", "oto"):
            cautions.append(wording.say("这笔订单属于一组止盈止损：只改它自己的价格，同组的另一笔不变。"))
        if not buying and stop and stop < (order.get("stop_price") or 0):
            cautions.append(
                wording.say(
                    "止损价从 {was} 下移到 {now}：这笔持仓可能亏损的幅度变大了。",
                    was=f"{order['stop_price']:.2f}",
                    now=f"{stop:.2f}",
                )
            )
        price = quote.get("ask" if buying else "bid") or quote.get("price")
        if not price:
            return [*cautions, wording.say("读不到当前报价，没法替你核对这个价格是否合理。")]
        if order["type"] == "limit" and limit and (limit >= price if buying else limit <= price):
            terms = {"limit": f"{limit:.2f}", "price": f"{price:.2f}"}
            cautions.append(
                wording.say("新的限价 {limit} 已经不低于卖一价 {price}：改价后会立刻成交。", **terms)
                if buying
                else wording.say("新的限价 {limit} 已经不高于买一价 {price}：改价后会立刻成交。", **terms)
            )
        if stop and (stop <= price if buying else stop >= price):
            terms = {"stop": f"{stop:.2f}", "price": f"{price:.2f}"}
            cautions.append(
                wording.say("新的触发价 {stop} 已经被现价 {price} 越过：改价后会立刻触发。", **terms)
                if buying
                else wording.say("新的触发价 {stop} 已经被现价 {price} 跌破：改价后会立刻触发。", **terms)
            )
        if not now.session["open"]:
            cautions.append(wording.say("现在不在常规交易时段：改后的订单要到下一个可以交易的时段才会执行。"))
        return cautions

    async def submit_change(self, watch: dict[str, Any], confirmation: str) -> dict[str, Any]:
        """Ask the broker for the change the reader confirmed: once, and for the order as they saw it."""
        return await self._once(watch["symbol"], confirmation, "change", self._carry_out_change, self._replay)

    async def _carry_out_change(self, symbol: str, held: dict[str, Any]) -> dict[str, Any]:
        now = await self._account_now(symbol)
        same_account = (now.account["id"], now.account["paper"]) == (held["account_id"], held["paper"])
        if held["provider"] is not now.provider or not same_account:
            raise TradingRefused(
                [wording.say("账户或它的设置在你确认之后有过变动，所以没有改价。请核对账户后重新操作。")],
                status=409,
            )
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        order, shown = self._resting(now.working, held["order"]["id"]), held["order"]
        if order is None or (_terms(order), order.get("filled")) != (_terms(shown), shown.get("filled")):
            raise TradingRefused(
                [
                    wording.say(
                        "这笔挂单在你确认之后变了（成交了一部分、被撤销，或者已经改过），所以没有改价。"
                        "请刷新后重新操作。"
                    )
                ],
                status=409,
            )
        self._check_preview_units(symbol, held)
        change = self._changed(order, held["prices"], now)  # the account may have moved since
        self._require_current(now)
        self._require_enabled()
        request = {
            "symbol": symbol,
            "side": order["side"],
            "type": order["type"],
            "qty": f"{order['shares']:g}",
            "time_in_force": order.get("time_in_force"),
            **{key: f"{order[key]:g}" for key in ("limit_price", "stop_price") if order.get(key)},
            **change,
            "replaces": order["id"],
            "client_order_id": held["id"],
        }
        record = {"symbol": symbol, "client_order_id": held["id"], "request": request}
        record |= {"paper": now.account["paper"], "account_id": now.account["id"]}
        self._shared_order(now, record)
        if not self._store.open_order(record):
            return self._replay(symbol, held["id"])
        return await self._send(now.provider, now.account, symbol, request)

    # --- several orders under one confirmation: the tranches of a plan ------------------

    async def prepare_plan(self, watch: dict[str, Any], tickets: list[dict[str, Any]]) -> dict[str, Any]:
        """Check the resting buy orders of a plan together, and hold them all for one confirmation."""
        self._require_enabled()
        symbol = watch["symbol"]
        if not 2 <= len(tickets) <= MAX_PLAN_ORDERS:
            raise TradingRefused(
                [wording.say("一次挂出的订单应在 2 到 {most} 笔之间。", most=MAX_PLAN_ORDERS)]
            )
        now = await self._account_now(symbol)
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        confirmation = f"advisor-{uuid.uuid4().hex[:20]}"
        orders = []
        for number, ticket in enumerate(tickets, 1):
            try:
                request = self._check(symbol, ticket, now)
            except TradingRefused as refusal:
                problems = [
                    wording.say("第 {number} 笔：{note}", number=number, note=problem)
                    for problem in refusal.problems
                ]
                raise TradingRefused(problems, refusal.status) from refusal
            resting = (request["side"], request["type"], request["time_in_force"]) == ("buy", "limit", "gtc")
            if not resting:
                raise TradingRefused(
                    [wording.say("第 {number} 笔：一次挂出只用于计划里撤销前有效的限价买单。", number=number)]
                )
            orders.append((ticket, request | {"client_order_id": f"{confirmation}-{number}"}))
        # One confirmation is one decision, so the guard against a slip applies to the whole of it.
        total = sum(float(request["limit_price"]) * float(request["qty"]) for _, request in orders)
        equity, ceiling = now.account["equity"], self._settings["trading"]["max_order_pct"]
        if total > equity * ceiling / 100:
            raise TradingRefused(
                [
                    wording.say(
                        "这 {count} 笔合计 {total} 美元，超过了单笔上限（账户净值的 {ceiling}%）："
                        "一次确认的几笔订单按一笔来限制。上限可以在设置里调整。",
                        count=len(orders),
                        total=f"{total:,.0f}",
                        ceiling=f"{ceiling:g}",
                    )
                ]
            )
        warnings = {
            request["client_order_id"]: await self._review_order(now.provider, request)
            for _, request in orders
        }
        self._require_current(now)
        repeats, twins, cautions = {}, {}, []
        for number, (_, request) in enumerate(orders, 1):
            notes = self._cautions(request, now, repeats)
            for earlier, (_, prior) in enumerate(orders[: number - 1], 1):
                if prior | {"client_order_id": request["client_order_id"]} == request:
                    twins.setdefault(prior["client_order_id"], []).append(request["client_order_id"])
                    notes.append(
                        wording.say("与同批第 {earlier} 笔相同，确认后会分别提交。", earlier=earlier)
                    )
            cautions.extend(wording.say("第 {number} 笔：{note}", number=number, note=note) for note in notes)
        self._hold(
            confirmation,
            "plan",
            now,
            symbol=symbol,
            orders=orders,
            warnings=warnings,
            repeats=repeats,
            twins=twins,
        )
        cautions += [
            wording.say("第 {number} 笔：{note}", number=number, note=warning)
            for number, notices in enumerate(warnings.values(), 1)
            for warning in notices
        ]
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "orders": [describe(request) for _, request in orders],
            "notional": round(total, 2),
            "weight_after_pct": round((now.position["market_value"] + total) / equity * 100, 1),
            "cautions": list(dict.fromkeys(cautions)),
        }

    async def submit_plan(self, watch: dict[str, Any], confirmation: str) -> dict[str, Any]:
        """Send the orders the reader confirmed together, one after another.

        Each is checked, written down and sent like any single order. The first that does not go
        through ends the run: what follows it is not sent, and the answer says which is which.
        """
        return await self._once(
            watch["symbol"], confirmation, "plan", self._carry_out_plan, self._replay_plan
        )

    async def _carry_out_plan(self, symbol: str, held: dict[str, Any]) -> dict[str, Any]:
        outcomes: list[dict[str, Any]] = []
        for ticket, request in held["orders"]:
            outcome = {"summary": describe(request), "status": "submitted", "detail": "", "id": None}
            if outcomes and outcomes[-1]["status"] != "submitted":
                outcome |= {
                    "status": "not_sent",
                    "detail": wording.say("前一笔没有提交成功，这一笔没有发出。"),
                }
            else:
                try:
                    self._accepting()
                    placed = await self._place(symbol, ticket, held, request=request)
                    if placed["status"] == "awaiting_approval":
                        outcome |= {"status": "awaiting_approval", "detail": approval_wait()}
                    else:
                        outcome["id"] = placed["id"]
                        for twin in held["twins"].get(request["client_order_id"], []):
                            held["repeats"][twin].add(placed["id"])
                except TradingRefused as refusal:
                    outcome |= {
                        "status": "unknown" if refusal.status == 504 else "refused",
                        "detail": str(refusal),
                    }
            outcomes.append(outcome)
        return {"orders": outcomes}

    def _replay_plan(self, symbol: str, confirmation: str) -> dict[str, Any]:
        """Answer a repeat of a plan's confirmation from the record of what it sent the first time."""
        rows = [row for row in self._store.orders_of(confirmation) if row["symbol"] == symbol]
        if not rows:
            raise TradingRefused([stale()], status=409)
        outcome = {
            "submitted": "submitted",
            "rejected": "refused",
            "dismissed": "refused",
            "awaiting_approval": "awaiting_approval",
        }
        return {
            "orders": [
                {
                    "summary": describe(row["request"]),
                    "status": outcome.get(row["status"], "unknown"),
                    "detail": row["detail"],
                    "id": row["broker_order_id"],
                }
                for row in rows
            ]
        }

    # --- orders confirmed in advance, for one step of the plan --------------------------

    def _require_standing(self) -> None:
        self._require_enabled()
        if not self._settings["trading"]["standing"]:
            raise TradingRefused(
                [wording.say("还没有在设置里开启“预授权：条件满足时自动提交”。")], status=403
            )

    async def prepare_standing(
        self,
        watch: dict[str, Any],
        ticket: dict[str, Any],
        *,
        advisory_id: int,
        step_id: str,
        branch: str,
        condition: str,
        days: float | None = None,
        notes: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Check an order the reader wants sent when a step of their plan comes due, and hold it.

        ``condition`` says, in the words they will be shown, when that is. What can be told today
        is checked today; the account it meets when it fires is checked then.
        """
        self._require_standing()
        symbol = watch["symbol"]
        self._never_on_a_reading(advisory_id, step_id)
        self._not_a_watched_event(advisory_id, step_id)
        if problems := standing_problems(ticket):
            raise TradingRefused(problems)
        template = {key: ticket.get(key) for key in STANDING_KEYS if ticket.get(key) is not None}
        if "extended_pct" in template:
            template["extended_pct"] = float(template["extended_pct"])
        now = await self._account_now(symbol)
        if template["side"] == "sell" and now.exit_epoch and not now.position["shares"]:
            raise TradingRefused(
                [wording.say("这次持仓已清仓，重新建仓后才能确认新的卖出预授权。")], status=409
            )
        filed = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id}
        self._one_way(
            symbol, filed | {"branch": branch, "ticket": template}, now.account, now.options, now.working
        )
        armed = [row for row in self._store.standing(symbol) if row["status"] == "armed"]
        if any(
            (row["advisory_id"], row["step_id"], row["branch"]) == (advisory_id, step_id, branch)
            for row in armed
        ):
            raise TradingRefused([wording.say("这一步已经有一条预授权：先撤销它，再重新授权。")], status=409)
        if len(armed) >= MAX_STANDING:
            raise TradingRefused(
                [wording.say("一只股票最多同时有 {most} 条预授权。", most=MAX_STANDING)], status=409
            )
        cover = worn = None
        if template["side"] == "buy":
            # As far as today can tell, taking the session to be open: it fires when its step comes due.
            self._check(symbol, template, now._replace(session={"open": True, "next_open": None}))
            estimate = ""
        else:
            # A stop's sale is of the shares no put answers for (``_stood_in``): estimated the same way.
            filed_as = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id, "ticket": template}
            cover, worn = self._stood_in(filed_as, now)
            sellable = standing_ticket(template, sellable=self._in_reach(now, cover))["shares"]
            estimate = (
                wording.say(
                    "有 {shares} 股可能正在交割。按当前可卖持仓，这笔订单约卖 {sellable} 股。",
                    shares=cover["settling"]["shares"],
                    sellable=sellable,
                )
                if cover and cover.get("settling")
                else wording.say(
                    "现在全部 {shares} 股都由看跌期权保护到 {until}，其中的价差只保护到 {floor}："
                    "价格跌到 {floor} 或以下，这笔订单卖出那时没有被保护的 {left} 股，在那之前不会发出",
                    shares=cover["shares"],
                    until=cover["until"],
                    floor=f"{cover['down_to']:g}",
                    left=cover["shares"] - cover["below"],
                )
                if cover and not cover["left_out"] and "down_to" in cover
                else wording.say(
                    "现在全部 {shares} 股都由看跌期权保护到 {until}：保护期间这笔订单不会发出",
                    shares=cover["shares"],
                    until=cover["until"],
                )
                if cover and not cover["left_out"]
                else wording.say(
                    "按现在的持仓算，约 {sellable} 股："
                    "另有 {shares} 股由看跌期权保护到 {until}，这笔订单不卖它们",
                    sellable=sellable,
                    shares=cover["shares"],
                    until=cover["until"],
                )
                if cover and sellable
                else wording.say(
                    "现在没有可卖的：{shares} 股由看跌期权保护到 {until}，"
                    "其余的被挂在券商的卖单或卖出的看涨期权占着；到时按当时的账户计算",
                    shares=cover["shares"],
                    until=cover["until"],
                )
                if cover
                else wording.say("按现在可卖的持仓算，约 {sellable} 股", sellable=sellable)
                if sellable
                else wording.say("现在还没有可卖的持仓：到时按当时的持仓计算")
            )
        low, high = STANDING_DAYS
        valid_for = clamp(finite(days) or self._settings["trading"]["standing_days"], low, high)
        expires = utcnow() + timedelta(days=valid_for)
        # A stop that sleeps under puts for every share takes effect the day after their last: an
        # order that is out of service by then was confirmed for nothing, and the reader is told so.
        # Not where a spread is among them: that one ends at a price, which may come any day.
        lapses = expires.astimezone(MARKET_TZ).date().isoformat()
        step = self._step(self._store.advisory(advisory_id), step_id) or {}
        touch = step.get("kind") == "stop" and step.get("basis") != "close" and branch == "due"
        if ticket.get("event_day") is not None:
            try:
                day = date.fromisoformat(ticket["event_day"])
            except (ValueError, TypeError) as error:
                raise TradingRefused([wording.say("请选择有效的事件日期。")]) from error
            if (
                not touch
                or template["side"] != "sell"
                or getattr(self._research.market, "streaming", None) is None
                or ticket["event_day"] != day.isoformat()
                or day.weekday() >= 5
                or not market_day() <= day <= market_day(expires)
            ):
                raise TradingRefused(
                    [wording.say("事件保护仅用于有行情推送的触价止损。请选择授权期内的工作日（美东）。")]
                )
            template["event_day"] = day.isoformat()
            condition += wording.say(
                "（美东 {day} 须连续触线 60 秒，低于或等于有效止损价的 95% 时连续 3 秒）",
                day=template["event_day"],
            )
            notes = (
                *notes,
                wording.say(
                    "仅这一天按事件规则判断。触线后紧急提醒，暂停本股自动加仓。成交间隔超过 10 秒"
                    "或推送重连后重新计时，收复后解除观察。等待可能扩大亏损。盘前盘后需另选，券商挂单仍可成交。"
                ),
            )
        if touch:
            if now.quote:
                template["pre_quote"] = {
                    key: now.quote.get(key)
                    for key in ("price", "bid", "ask", "as_of", "quote_at", "quote_feed")
                } | {"seen_at": iso(utcnow())}
            notes = (
                *notes,
                wording.say(
                    "发单前复核成交和盘口。成交价与买一均须在触发价或以下，两者均在 10 秒内，"
                    "买卖价差不超过买一的 2%。未通过时暂缓发单，预授权继续等待。"
                ),
            )
            if not (now.quote or {}).get("quote_at"):
                notes = (*notes, wording.say("当前行情缺少独立盘口时间，无法通过触价止损复核。"))
        asleep_whatever = (
            bool(cover) and not cover.get("settling") and not cover["left_out"] and "down_to" not in cover
        )
        outlived = asleep_whatever and lapses <= cover["until"]
        confirmation = f"standing-{uuid.uuid4().hex[:20]}"
        record = {"symbol": symbol, "advisory_id": advisory_id, "step_id": step_id, "branch": branch}
        record |= {"account_id": now.account["id"], "paper": now.account["paper"], "ticket": template}
        if self._store.equity_exit(record):
            record["exit_epoch"] = now.exit_epoch
        self._hold(
            confirmation,
            "standing",
            now,
            symbol=symbol,
            record=record | {"condition": condition, "expires_at": iso(expires)},
        )
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "condition": condition,
            "summary": describe_standing(
                template,
                stop=(self._step(self._store.advisory(advisory_id), step_id) or {}).get("kind") == "stop",
            ),
            "estimate": estimate,
            "valid_until": iso(expires),
            "cautions": [
                wording.say("条件满足时，系统会直接向 {broker} 提交这笔订单，不会再问你。", broker=self._at),
                *(
                    [wording.say("确认清仓后，这条卖出预授权失效；重新买入须重新授权。")]
                    if self._store.equity_exit(record)
                    else []
                ),
                wording.say(
                    "提交之前仍会按当时的账户核对：超出单笔上限、没有可卖的持仓、账户或密钥变了，都不会提交，并且会通知你。"
                ),
                wording.say(
                    "新的研判写出新计划时：这一步原样还在（同一个条件、同样的做法），这条预授权继续有效；"
                    "这一步被改了或撤了，它立刻作废，并且马上通知你。你也可以随时撤销。"
                ),
                *(
                    [
                        wording.say(
                            "这条预授权有效到 {lapses}，看跌期权保护到 {until}：保护期间它不会发出，"
                            "保护结束之前它就过期了，等于没有授权。想让它在保护结束之后接手，"
                            "先到设置里把“预授权默认有效天数”调长（最长 {most} 天）再来确认，"
                            "或者到时重新预授权。",
                            lapses=lapses,
                            until=cover["until"],
                            most=STANDING_DAYS[1],
                        )
                    ]
                    if outlived
                    else []
                ),
                *(
                    [
                        wording.say(
                            "其中有看跌价差，下面卖出的那张行权价 {floor}，保护只到那里：这笔订单发出时价格"
                            "已经在 {floor} 或以下的话，它名下的 {more} 股也一并卖出；在那之前发出的话，"
                            "只卖没有被保护的部分，价格之后再跌到 {floor} 或以下时看板会再提醒你。",
                            floor=f"{cover['down_to']:g}",
                            more=cover["shares"] - cover["below"],
                        )
                    ]
                    if cover and cover["left_out"] and "down_to" in cover
                    else []
                ),
                *(
                    [
                        wording.say(
                            "账户里有 {contracts} 张看跌期权是价差，下面卖出的那张行权价 {floor}，"
                            "保护只到那里：价格在 {floor} 或以下时它们不算保护，这笔订单把它们名下的"
                            "股票一并卖出。价差本身还留在账户里，平掉还是留着由你决定。",
                            contracts=f"{worn['contracts']:g}",
                            floor=f"{worn['down_to']:g}",
                        )
                    ]
                    if worn
                    else []
                ),
                *(
                    [wording.say("市价单按触发时的市场价成交，价格没有保证。")]
                    if template["type"] == "market"
                    else []
                ),
                *(
                    [
                        wording.say(
                            "这只股票现在挂着买单。{broker} 可能不接受和自己的买单方向相反的市价卖单"
                            "（防对敲规则）：到时那些买单还挂着的话，这笔订单可能被拒绝，被拒时系统会立刻通知你。"
                            "想避免，把它改成限价，或者别让买单一直挂到那时。",
                            broker=self._at,
                        )
                    ]
                    if (template["side"], template["type"]) == ("sell", "market")
                    and any(order["side"] == "buy" for order in now.working)
                    else []
                ),
                *(
                    [
                        wording.say(
                            "这只股票现在有一部分持仓被未成交的卖单（比如挂在券商的止损单）或卖出的看涨期权占着。"
                            "被占着的股票卖不出去：到时如果它们还被占着，这笔订单只能卖出没被占用的部分，"
                            "一股都不剩时就不会提交。"
                        )
                    ]
                    if template["side"] == "sell" and now.position["sellable"] < now.position["shares"]
                    else []
                ),
                *(
                    [wording.say("触发时如果券商返回新的提醒，订单会停止，等你在看板重新预览并确认。")]
                    if hasattr(now.provider, "review_order")
                    else []
                ),
                *(
                    early_cautions(template, overnight=self.overnight(), night=self.night())
                    if template.get("extended_pct")
                    else []
                ),
                *self._overnight_short(template, now.account),
                *notes,
            ],
        }

    def authorise(self, watch: dict[str, Any], confirmation: str) -> list[dict[str, Any]]:
        """Put on file the standing order the reader just confirmed; returns the stock's standing orders."""
        self._require_standing()
        symbol, account = watch["symbol"], self._research.account or {}
        held = self._prepared.pop(confirmation, None)
        fresh = held is not None and held["kind"] == "standing" and held["symbol"] == symbol
        if not fresh or held["expires"] < time.monotonic():  # type: ignore[index]
            raise TradingRefused([stale()], status=409)
        self._require_market(held["market_revision"])  # type: ignore[index]
        if (
            held["provider"] is not self._research.broker  # type: ignore[index]
            or (account.get("id"), account.get("paper")) != (held["account_id"], held["paper"])  # type: ignore[index]
        ):
            raise TradingRefused([wording.say("账户在你确认之后有过变动，这条预授权没有保存。")], status=409)
        record = held["record"]  # type: ignore[index]
        latest = self._store.latest_advisory(symbol)
        states = self._store.plan_states(record["advisory_id"])
        step = states.get(record["step_id"].removeprefix(OPTION_STEP), {})
        if (
            latest is None
            or latest["id"] != record["advisory_id"]
            or step.get("status") in ("done", "skipped")
        ):
            raise TradingRefused(
                [wording.say("这一步所属的计划已替换，或这一步已处理，预授权没有保存。")], status=409
            )
        self._require_price_units(symbol)
        self._never_on_a_reading(record["advisory_id"], record["step_id"])
        self._not_a_watched_event(record["advisory_id"], record["step_id"])
        # The way of its step may have been changed since it was checked: by the account as last read.
        orders = [order for order in self._research.working or () if order.get("symbol") == symbol]
        self._one_way(symbol, record, account, self._research.option_holdings.get(symbol, []), orders)
        self._check_exit_life(record)
        active = [row for row in self._store.standing(symbol) if row["status"] in ("armed", "firing")]
        if any(all(row[k] == record[k] for k in ("advisory_id", "step_id", "branch")) for row in active):
            raise TradingRefused([wording.say("这一步已经有一条预授权：先撤销它，再重新授权。")], status=409)
        if len(active) >= MAX_STANDING:
            raise TradingRefused(
                [wording.say("一只股票最多同时有 {most} 条预授权。", most=MAX_STANDING)], status=409
            )
        self._store.add_standing(record)
        self._store.log(
            "trade",
            wording.say(
                "{symbol} 新增预授权：{condition} → {order}",
                symbol=symbol,
                condition=record["condition"],
                order=describe_standing(record["ticket"]),
            ),
        )
        return self.standing(symbol)

    async def prepare_standing_together(
        self, watch: dict[str, Any], items: list[dict[str, Any]], left_out: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Check several orders the reader wants on file at once - the lines of one plan, each for
        its own step - and hold them all for one confirmation.

        Each is checked exactly as one confirmed alone is, by the same door (``prepare_standing``,
        or ``prepare_option_standing`` for an order in options): being asked for together relaxes
        nothing. What they are shown is every order in full - when it goes, what is sent, until
        when it holds, what to know of it - and one click then confirms those and no others. One
        that does not pass is no part of the confirmation: it is listed with the reason
        (``refused``, after ``left_out``, the ones the planner had already turned down), and the
        rest stand. No two of them may be for one step, and with them the stock may not have more
        than ``MAX_STANDING`` on file.

        ``items``: each the ``ticket`` and where it is filed (``advisory_id``, ``step_id``,
        ``branch``, ``condition``, ``notes``, and for an order in shares ``days``), with the
        ``label`` its line goes by on the page.
        """
        self._require_standing()
        symbol, refused = watch["symbol"], list(left_out or ())
        if not items:
            raise TradingRefused([wording.joined(row["why"] for row in refused) or stale()])
        steps = [item["step_id"].removeprefix(OPTION_STEP) for item in items]
        if len(set(steps)) != len(steps):
            raise TradingRefused([wording.say("一次确认里，同一步只能有一张单。")])
        armed = sum(row["status"] == "armed" for row in self._store.standing(symbol))
        if armed + len(items) > MAX_STANDING:
            raise TradingRefused(
                [
                    wording.say(
                        "一只股票最多同时有 {most} 条预授权：现在已有 {armed} 条，这次最多再加 {room} 条。",
                        most=MAX_STANDING,
                        armed=armed,
                        room=max(MAX_STANDING - armed, 0),
                    )
                ],
                status=409,
            )
        parts = []
        for item in items:
            in_options = "legs" in item["ticket"]
            filed = {key: item[key] for key in ("advisory_id", "step_id", "branch", "condition")}
            try:
                if in_options:
                    shown = await self.prepare_option_standing(
                        watch, item["ticket"], notes=item.get("notes", ()), **filed
                    )
                else:
                    shown = await self.prepare_standing(
                        watch, item["ticket"], days=item.get("days"), notes=item.get("notes", ()), **filed
                    )
            except TradingRefused as refusal:
                if refusal.status in (403, 502):
                    raise  # nothing can be confirmed as things stand: said once, for all of them
                refused.append({"step": item["step_id"], "label": item.get("label", ""), "why": str(refusal)})
                continue
            parts.append(shown | {"step": item["step_id"], "label": item.get("label", "")})
            parts[-1] |= {"in_options": in_options, "ticket": item["ticket"]}
        if not parts:
            raise TradingRefused(
                [wording.say("{label}：{why}", label=row["label"], why=row["why"]) for row in refused]
            )
        held = [self._prepared[part["confirmation"]] for part in parts]
        if len({(row["account_id"], row["paper"], id(row["provider"])) for row in held}) != 1:
            raise TradingRefused([wording.say("账户在核对途中有过变动，请重新核对。")], status=409)
        confirmation = f"standing-set-{uuid.uuid4().hex[:20]}"
        self._prepared[confirmation] = {
            "kind": "standing-set",
            "symbol": symbol,
            "parts": [part["confirmation"] for part in parts],
            "provider": held[0]["provider"],
            "account_id": held[0]["account_id"],
            "paper": held[0]["paper"],
            "expires": min(row["expires"] for row in held),
        }
        # What is said of every order of a kind - those in options, those in shares - is said once,
        # over that kind; the rest stays with its order.
        shared: dict[bool, list[str]] = {}
        for kind in (True, False):
            alike = [part for part in parts if part["in_options"] is kind]
            shared[kind] = [
                caution
                for caution in (alike[0]["cautions"] if alike else ())
                if all(caution in part["cautions"] for part in alike)
            ]
        # What the buys come to if every one of them fills, and what puts sold may have to buy:
        # each order is held to the ceiling for one order when it is sent, so this is for the eye.
        buying = sum(
            float(part["ticket"].get("limit_price") or 0.0) * float(part["ticket"].get("shares") or 0.0)
            for part in parts
            if not part["in_options"] and part["ticket"].get("side") == "buy"
        )
        promised = sum(
            float(leg["strike"]) * LOT * float(order["contracts"])
            for part in parts
            if part["in_options"]
            for order in [self._prepared[part["confirmation"]]["record"]["ticket"]]
            for leg in [contract_terms(order["legs"][0]["contract"]) | order["legs"][0]]  # type: ignore[operator]
            if (leg["side"], leg["kind"]) == ("sell", "put")
        )
        equity = finite((self._research.account or {}).get("equity"))
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": parts[0]["paper"],
            "account": parts[0]["account"],
            "orders": [
                {key: part[key] for key in ("step", "label", "in_options", "condition", "summary")}
                | {"estimate": part["estimate"], "valid_until": part["valid_until"]}
                | {
                    "cautions": [
                        caution for caution in part["cautions"] if caution not in shared[part["in_options"]]
                    ]
                }
                for part in parts
            ],
            "refused": refused,
            "cautions": {"options": shared[True], "shares": shared[False]},
            "buying": round(buying, 2),
            "promised": round(promised, 2),
            "equity_pct": round((buying + promised) / equity * 100, 1) if equity else None,
        }

    def authorise_together(self, watch: dict[str, Any], confirmation: str) -> dict[str, Any]:
        """Put on file the orders the reader just confirmed together, one after another: each as
        one confirmed alone is (``authorise``), so each is checked once more against the plan and
        the way of its step as they stand, and answers for itself. Returns what became of each,
        in the order they were shown, and the stock's standing orders."""
        self._require_standing()
        symbol = watch["symbol"]
        held = self._prepared.pop(confirmation, None)
        fresh = held is not None and held["kind"] == "standing-set" and held["symbol"] == symbol
        if not fresh or held["expires"] < time.monotonic():  # type: ignore[index]
            raise TradingRefused([stale()], status=409)
        outcomes = []
        for part in held["parts"]:  # type: ignore[index]
            try:
                self.authorise(watch, part)
                outcomes.append({"status": "armed", "detail": ""})
            except TradingRefused as refusal:
                outcomes.append({"status": "refused", "detail": str(refusal)})
        return {"orders": outcomes, "standing": self.standing(symbol)}

    def standing(self, symbol: str) -> list[dict[str, Any]]:
        """The stock's standing orders as the page shows them, newest first."""
        return [
            {
                key: row[key]
                for key in ("id", "created_at", "advisory_id", "step_id", "branch", "status", "exit_reason")
            }
            | {"watch_id": row.get("watch_id")}
            | {"condition": row["condition"], "summary": describe_standing(row["ticket"])}
            | {"expires_at": row["expires_at"], "detail": row["detail"], "paper": bool(row["paper"])}
            for row in self._store.standing(symbol)
        ]

    def revoke(self, symbol: str, standing_id: int) -> None:
        """The reader takes a standing order back. Always allowed, whatever the switches say."""
        row = self._store.standing_order(standing_id)
        if row is None or row["symbol"] != symbol or row["status"] != "armed":
            raise TradingRefused([wording.say("没有这样一条生效中的预授权。")], status=404)
        self._store.settle_standing(standing_id, "revoked", wording.say("由你撤销"))
        self._store.log(
            "trade",
            wording.say("{symbol} 撤销预授权：{condition}", symbol=symbol, condition=row["condition"]),
        )

    async def fire(
        self,
        symbol: str,
        advisory_id: int,
        step_id: str,
        branch: str,
        by_model: bool = False,
        *,
        night: datetime | None = None,
    ) -> dict[str, Any] | None:
        """A step of the plan has come due: send the order the reader confirmed for it, if there is one.

        Returns None when nothing was authorised for this step. Otherwise says whether an order
        went out and, if not, why; it never raises, because the caller is a background loop.

        ``night``: the step was found due in the night session that began then. The desk judges
        that night for itself before anything is written (``_night_price``); where it finds the
        order has no moment there after all, nothing is sent and nothing used up - the order is
        back on file as it was, and the answer says ``deferred``.

        An order in options is reported by the clock, not by a price: it goes once the regular
        session is on, and whether it is on is the broker's to say - a holiday is known to it alone.
        Until then the order stays as it is (None), to be reported again.
        """
        row = next(
            (
                row
                for row in self._store.standing(symbol)
                if row["status"] == "armed"
                and (row["advisory_id"], row["step_id"], row["branch"]) == (advisory_id, step_id, branch)
                # An order that names an event watch goes on that watch's own finding and no other:
                # to a step come due, an event answered at its time or read off the news, it is not there.
                and not row.get("watch_id")
            ),
            None,
        )
        if row is None or self._demo or self._shutdown_at is not None:
            return None
        in_options = "legs" in row["ticket"]
        if in_options and not await self._session_open():
            return None
        summary, rules = describe_standing(row["ticket"]), self._settings["trading"]

        def stood_down(
            reason: str, status: str = "failed", *, level: str = "warning", exit_reason: str | None = None
        ) -> dict[str, Any]:
            self._store.settle_standing(row["id"], status, reason, exit_reason=exit_reason)
            self._store.log(
                "trade",
                wording.say("{symbol} 的预授权订单没有提交：{reason}", symbol=symbol, reason=reason),
                level,
            )
            return {
                "standing_id": row["id"],
                **({"exit_reason": exit_reason} if exit_reason else {}),
                "fired": False,
                "unknown": False,
                "summary": summary,
                "reason": reason,
                "broker": self._at,
            }

        latest = self._store.latest_advisory(symbol)
        if latest is None or latest["id"] != advisory_id or latest.get("split_at"):
            return stood_down(wording.say("它属于已经被替换的旧计划"), "void")
        if self._on_a_reading(advisory_id, step_id):
            # None can be confirmed for such an event, and the planner reports none due: held here
            # all the same, at the last step before the claim, whoever asks and however it got on file.
            return stood_down(
                wording.say("这件事按趋势类指标判断，只用来提醒：为它预授权的订单不会提交"), "void"
            )
        if night is not None and not in_options and (not self.state()["enabled"] or not self.night()):
            # The night is one more stretch of hours the order may go in, not the one it was
            # confirmed for: with a switch off it has no moment at night and is not used up by one.
            waits = wording.say("“从看板提交订单”“预授权”或“夜盘里也执行预授权”现在是关闭的")
            return {"fired": False, "unknown": False, "summary": summary, "reason": waits} | {
                "deferred": True,
                "broker": self._at,
            }
        if not self.state()["enabled"] or not rules["standing"]:
            return stood_down(wording.say("“从看板提交订单”或“预授权”在设置里是关闭的"))
        if in_options and not self.state()["options"]:
            return stood_down(wording.say("现在不能从看板提交期权委托（设置里关闭了，或者券商、行情源变了）"))
        if by_model and not rules["standing_on_model"]:
            return stood_down(wording.say("这个节点的结论来自模型，而设置里没有允许模型的判断触发预授权订单"))
        if not execution_quotes(self._research.market):
            return stood_down(
                wording.say(
                    "现在的行情源的报价不能用来触发订单（收盘价、延迟或参考价），预授权的订单不会按它提交"
                )
            )
        provider = self._research.broker
        account = self._research.account or {}
        if provider is None or account.get("id") != row["account_id"]:
            return stood_down(wording.say("当前券商账户与预授权时的账户不同"), "void")
        client_order_id = f"advisor-auto-{uuid.uuid4().hex[:20]}"
        if self._shutdown_at is not None or not self._store.claim_standing(row["id"], client_order_id):
            return None  # another caller has it
        confirmed = {
            "market_revision": self._research.market_revision,
            "provider": provider,
            "account_id": row["account_id"],
            "paper": bool(row["paper"]),
            "standing": row,
            "by_model": by_model,
            "night": None if in_options else night,
        }
        try:
            async with self._turns.setdefault((row["account_id"], symbol), asyncio.Lock()):
                if in_options:
                    order = await self._place_option(symbol, row["ticket"], confirmed, client_order_id)
                else:
                    order = await self._place(
                        symbol, row["ticket"], confirmed, client_order_id=client_order_id
                    )
        except NotYet as waiting:
            if self._store.last_split(symbol) == advisory_id:
                return stood_down(
                    wording.say("疑似拆股或合股，旧价位不能沿用。请核实后重新研判并重新授权。"), "void"
                )
            if not self._store.exit_current(row):
                return stood_down(self._store.exit_ended(), "void", exit_reason="position_closed")
            # Not its moment in the night after all, and nothing was written down or sent: back on
            # file as it was. Said in the record once for each reason, not once a minute.
            # While it was being judged it was not among the orders a hand on the plan, a new plan
            # or another account takes out of service (those on file, not the one claimed): what
            # was dealt with meanwhile is not put back in service by this. It is void, as it would
            # have been had it been on file then.
            dealt = self._store.plan_states(advisory_id).get(step_id, {}).get("status") in ("done", "skipped")
            newest = self._store.latest_advisory(symbol)
            moved = (
                self._research.broker is not provider
                or (self._research.account or {}).get("id") != (row["account_id"])
            )
            gone = newest is None or newest["id"] != advisory_id or not self._live(advisory_id, step_id)
            if dealt or moved or gone:
                # Void, and nothing for the planner to do about its step: whoever dealt with the
                # step, the plan or the account has said so already.
                reason = wording.say("它被核对的这一刻，这一步已经处理过或撤下、计划已经更新或账户已经更换")
                return stood_down(reason, "void") | {"deferred": True}
            self._store.release_standing(row["id"], client_order_id)
            first = self._deferred.get(row["id"]) != str(waiting)
            if first:
                self._deferred[row["id"]] = str(waiting)
                self._store.log(
                    "trade",
                    wording.say(
                        "{symbol} 的预授权订单夜盘里暂时没有提交，继续有效：{reason}",
                        symbol=symbol,
                        reason=waiting,
                    )
                    if night is not None
                    else wording.say(
                        "{symbol} 的预授权订单暂时没有提交，继续有效：{reason}",
                        symbol=symbol,
                        reason=waiting,
                    ),
                )
            said = {"fired": False, "unknown": False, "summary": summary, "reason": str(waiting)}
            return said | {"deferred": True, "broker": self._at, "first": first}
        except HeldBack as held:
            if self._store.last_split(symbol) == advisory_id:
                return stood_down(
                    wording.say("疑似拆股或合股，旧价位不能沿用。请核实后重新研判并重新授权。"), "void"
                )
            if not self._store.exit_current(row):
                return stood_down(self._store.exit_ended(), "void", exit_reason="position_closed")
            # Not its moment, and nothing was written down or sent: back on file as it was.
            self._store.release_standing(row["id"], client_order_id)
            self._store.log(
                "trade", wording.say("{symbol} 预授权的止损单没有提交：{reason}", symbol=symbol, reason=held)
            )
            said = {"fired": False, "unknown": False, "summary": summary, "reason": str(held)}
            return said | {"asleep": held.cover, "broker": self._at}
        except TradingRefused as refusal:
            if (
                refusal.status != 504
                and not self._store.order(client_order_id)
                and not self._store.exit_current(row)
            ):
                return stood_down(self._store.exit_ended(), "void", exit_reason="position_closed")
            unknown = refusal.status == 504  # sent, and nobody knows what became of it
            self._store.settle_standing(
                row["id"],
                "unknown" if unknown else "failed",
                str(refusal),
                client_order_id if unknown else None,
            )
            said = {"fired": False, "unknown": unknown, "summary": summary, "reason": str(refusal)}
            return said | {"broker": self._at, "standing_id": row["id"]}
        except Exception as error:  # nothing left this process: _send turns its own failures into refusals
            log.exception("standing order %s could not be acted on", row["id"])
            return stood_down(wording.say("执行时出错（{error}）", error=type(error).__name__), level="error")
        placed = self._store.order(client_order_id)
        sent = describe(placed["request"]) if placed else summary
        if order["status"] == "awaiting_approval":
            return {
                "standing_id": row["id"],
                "fired": False,
                "awaiting_approval": True,
                "unknown": False,
                "summary": sent,
                "reason": approval_wait(),
                "broker": provider.label,
            }
        self._store.settle_standing(row["id"], "fired", sent, client_order_id)
        self._store.log(
            "trade",
            wording.say(
                "{symbol} 按预授权提交了订单（{condition}）：{order}",
                symbol=symbol,
                condition=row["condition"],
                order=sent,
            ),
        )
        said = {
            "fired": True,
            "unknown": False,
            "summary": sent,
            "order_id": order["id"],
            "reason": "",
            "standing_id": row["id"],
            "client_order_id": client_order_id,
        }
        notes = []  # what the reader should know of the order that went out, beyond the order itself
        if in_options:
            notes.append(
                wording.say(
                    "委托当日有效：今天收盘前没有成交就自动作废，看板会提醒你。这条预授权已经用掉，不会重发。"
                )
            )
            if confirmed.get("at_its_limit"):
                notes.append(
                    wording.say(
                        "提交时的报价已经比你确认的限价差，委托按你确认的限价挂出：报价回到那里才会成交。"
                    )
                )
        if confirmed.get("early"):
            notes.append(
                wording.say(
                    "现在是夜盘（美东时间 20:00 到次日 4:00），发出的是含盘前盘后的限价单，撤销前有效："
                    "夜盘里没有成交就一直挂在券商，之后的盘前、盘中、盘后和夜盘都可能成交，"
                    "直到成交或被撤掉；不想要了，请到看板的挂单里改价或撤掉。这条预授权已经用掉。"
                )
                if confirmed.get("night") is not None and lasting()
                else wording.say(
                    "现在不在常规交易时段，发出的是含盘前盘后的限价单，撤销前有效：没有成交就一直挂在券商，"
                    "直到成交或被撤掉；不想要了，请到看板的挂单里改价或撤掉。这条预授权已经用掉。"
                )
                if lasting()
                else wording.say(
                    "现在不在常规交易时段，发出的是含盘前盘后的当日限价单：到美东时间 20:00 还没成交，"
                    "券商会把它撤掉。这条预授权已经用掉；没成交的话看板会提醒你，并把这一步恢复为等待。"
                )
            )
            if confirmed.get("night") is None and lasting() and self.overnight():
                notes.append(
                    wording.say(
                        "在 {broker}，这张单在夜盘（美东时间 20:00 到次日 4:00）里也可能成交。",
                        broker=self._at,
                    )
                )
            if row["ticket"].get("stop_loss"):
                notes.append(
                    wording.say(
                        "盘前盘后的订单带不了止损：你确认的止损 {stop} 没有随单挂出，"
                        "买入成交后请为止损线另行预授权。",
                        stop=f"{row['ticket']['stop_loss']:g}",
                    )
                )
        spared = confirmed.get("spared")
        if spared and (doubt := spared.get("settling")):  # shares an exercise may be taking were left
            notes.append(
                wording.say(
                    "{day} 到期的 {contracts} 张看跌期权是否已经行权交割还没有核实，账户里有 {shares} 股"
                    "可能正在被交割走。这笔订单没有卖它们，这条预授权已经用掉。"
                    "建议等交割回执和剩余股数核实后，再决定是否为余股重新预授权。",
                    contracts=f"{doubt['contracts']:g}",
                    shares=doubt["shares"],
                    day=doubt["day"],
                )
            )
        elif spared:  # a stop that left shares to the puts says so
            notes.append(
                wording.say(
                    "账户持有的 {contracts} 张看跌期权保护着 {shares} 股到 {until}：这笔订单没有卖它们，"
                    "只卖出没有被保护的部分。这条预授权已经用掉；这笔订单成交之后，止损线回到等待，"
                    "保护期间不执行。保护结束之后还要它自动卖出的话，请为止损线重新预授权。",
                    contracts=f"{spared['contracts']:g}",
                    shares=spared["shares"],
                    until=spared["until"],
                )
            )
        if spared and "down_to" in spared:  # and of those puts, a spread protects down to a price only
            notes.append(
                wording.say(
                    "其中的看跌价差只保护到 {floor}：价格跌到 {floor} 或以下，止损线会再次到价并提醒你，"
                    "那时它名下的 {more} 股需要你重新预授权或自己处理。",
                    floor=f"{spared['down_to']:g}",
                    more=spared["shares"] - spared["below"],
                )
            )
        if (left := confirmed.get("out_of_reach") or 0.0) >= 1:  # a stop that sold less than all says so
            notes.append(
                wording.say(
                    "另有 {left} 股被未成交的卖单或卖出的看涨期权占着，这笔订单卖不到它们："
                    "还想卖出的话，先撤掉占着它们的那张单。",
                    left=f"{left:g}",
                )
            )
        told = {"notes": notes, "spared": confirmed.get("spared"), "used_up": confirmed.get("used_up")}
        return said | {"broker": self._at} | told

    # --- an event whose outcome is read off a first-hand text ---------------------------------

    def _require_source(self) -> None:
        """Two switches, each the reader's: orders in advance, and a finding read off a first-hand
        text sending one. The second opens this door and no other."""
        self._require_standing()
        if not self._settings["trading"].get("standing_on_source"):
            raise TradingRefused([wording.say("请在设置中开启“允许事件狙击”。")], status=403)

    def _require_waiting_event(self, advisory_id: int, event_id: str) -> None:
        """A withdrawn result returns to the reader, even if a previous preview is still open."""
        state = self._store.plan_states(advisory_id).get(event_id, {})
        if (state.get("verdict") or {}).get("held"):
            raise TradingRefused([wording.say("你已撤回结果。请在本计划中手动确认这件事。")], status=409)
        if state.get("status", "waiting") != "waiting":
            raise TradingRefused([wording.say("这件事已经有了结果或已处理，不能再为它预授权。")], status=409)

    def _wire_for(self, spec: dict) -> Rtpr | None:
        """The live push connection a watch that needs one reads, or a refusal; None for a watch
        that needs none. A headline alone is behind a switch of its own, the reader's as the others
        are: it has no body to be proved by."""
        if spec.get("form") not in (WIRE_FORM, HEADLINE_FORM):
            return None
        if spec["form"] == HEADLINE_FORM and self._settings["trading"].get("standing_on_wire") is not True:
            raise TradingRefused([wording.say("请在设置中开启“RTPR 标题单独触发”。")], status=403)
        source = self.wire()
        if not source:
            raise TradingRefused([wording.say("请启用 RTPR 入库与提醒，并等待推送连接就绪。")], status=409)
        return source

    def _not_a_watched_event(self, advisory_id: int, step_id: str) -> None:
        """An event a watch speaks for takes no other order confirmed in advance: two orders would
        wait for the one thing, each judged its own way."""
        if self._store.event_watch_on(advisory_id, step_id.removeprefix(OPTION_STEP)):
            raise TradingRefused(
                [wording.say("这个事件已有事件狙击授权。先撤销它，再为这一步另行预授权。")], status=409
            )

    @staticmethod
    def _book(now: Snapshot) -> tuple[float, float] | None:
        """Both sides of the book, the bid no higher than the ask, as it stood no longer ago than
        ``WATCH_QUOTE_SECONDS``; None otherwise. A last trade is not a price anything fills at."""
        quote = now.quote or {}
        # ``quote_at`` is the book's own time; ``as_of`` is the last trade's and says nothing of it.
        bid, ask, at = finite(quote.get("bid")), finite(quote.get("ask")), quote.get("quote_at")
        try:
            age = (utcnow() - parse_iso(at)).total_seconds()
        except (TypeError, ValueError):
            return None
        if not bid or not ask or bid <= 0 or bid > ask or not -5 <= age <= WATCH_QUOTE_SECONDS:
            return None
        return bid, ask

    def _watch_size(self, template: dict[str, Any], now: Snapshot, advisory_id: int) -> tuple[int, str]:
        """How many shares an order confirmed for an outcome comes to against the account as read
        just now, and what held it under what was confirmed.

        A buy is no more than was confirmed, than the plan leaves room for, and than the account
        can pay for. Where the reader set the plan in whole lots (``plan_lots``), the room is in
        shares: what is held, what buy orders still working would add and this order come to no
        more than that many hundred. Otherwise it is the plan's position ceiling
        (``position_cap_pct`` of the account's worth), with what is held and what is working
        counted at the confirmed limit - the worst this order fills at. A sale is its share of
        what can be sold. Nothing is rounded up.
        """
        if template["side"] == "sell":
            return math.floor(max(now.position["sellable"], 0.0) * template["sell_pct"] / 100), ""
        limit, wanted = float(template["limit_price"]), int(template["shares"])
        buys = [o for o in now.working if o.get("side") == "buy" and o.get("status") not in CLOSED]
        if any(not (finite(order.get("shares")) or 0.0) > 0 for order in buys):
            # One placed by its amount, or whose size cannot be read: what it would add is not known.
            return 0, wording.say("这只股票有一张读不出股数的未成交买单，仓位无从核对")
        waiting = [max(order["shares"] - (finite(order.get("filled")) or 0.0), 0.0) for order in buys]
        plan = self._store.advisory(advisory_id) or {}
        shares, note = wanted, ""
        if (lots := int(plan.get("plan_lots") or 0)) > 0:
            most = math.floor(lots * LOT - now.position["shares"] - sum(waiting))
            if most < shares:
                shares = max(most, 0)
                note = wording.say(
                    "计划定的是 {lots} 手（{total} 股），扣掉现有持股和未成交的买单，这笔最多买 {shares} 股",
                    lots=lots,
                    total=lots * LOT,
                    shares=shares,
                )
        else:
            cap = finite((plan.get("analysis") or {}).get("position_cap_pct"))
            equity = finite(now.account.get("equity"))
            if cap is None or not equity or equity <= 0:
                return 0, wording.say("读不到计划的仓位上限或账户净值，买入数量无从核对")
            resting = sum(
                left * max(finite(order.get("limit_price")) or 0.0, limit)
                for left, order in zip(waiting, buys, strict=True)
            )
            # What is held counts at the dearer of the broker's own figure and the confirmed limit.
            held = max(now.position["market_value"], now.position["shares"] * limit)
            if (most := math.floor(max(cap / 100 * equity - held - resting, 0.0) / limit)) < shares:
                shares = most
                note = wording.say(
                    "计划的仓位上限是净值的 {cap}%，扣掉现有持仓和未成交的买单，这笔最多买 {shares} 股",
                    cap=f"{cap:g}",
                    shares=most,
                )
        power = finite(now.account.get("buying_power"))
        if power is None:
            return 0, wording.say("读不到账户的购买力，买入数量无从核对")
        if (afford := math.floor(max(power, 0.0) / limit)) < shares:
            shares, note = afford, wording.say("账户的购买力只够买 {shares} 股", shares=afford)
        return shares, note

    @staticmethod
    def _watch_template(ticket: Any) -> tuple[dict[str, Any], list[str]]:
        """An order as it is kept: a limit order in shares, a buy by its count, a sale by its share."""
        if (
            not isinstance(ticket, dict)
            or ticket.get("side") not in ("buy", "sell")
            or ticket.get("type") != "limit"
        ):
            return {}, [wording.say("事件狙击只支持股票限价单。")]
        limit = finite(ticket.get("limit_price"))
        if not limit or limit <= 0:
            return {}, [wording.say("限价单需要填写价格。")]
        template: dict[str, Any] = {"side": ticket["side"], "type": "limit", "limit_price": cents(limit)}
        template["time_in_force"] = "day"
        if ticket["side"] == "buy":
            shares = finite(ticket.get("shares")) or 0.0
            if not 0 < shares <= 1_000_000 or shares != int(shares):
                return {}, [wording.say("买入需要填写股数（正整数）。")]
            return template | {"shares": int(shares)}, []
        share = finite(ticket.get("sell_pct")) or 0.0
        if not 1 <= share <= 100 or share != int(share):
            return {}, [wording.say("卖出需要填写卖出持仓的百分比（1 到 100 的整数）。")]
        return template | {"sell_pct": int(share)}, []

    @staticmethod
    def _watch_said(template: dict[str, Any]) -> str:
        if template["side"] == "buy":
            return wording.say(
                "限价 {price} 美元，买入至多 {shares} 股",
                price=f"{template['limit_price']:.2f}",
                shares=template["shares"],
            )
        return wording.say(
            "限价 {price} 美元，卖出当时可卖持仓的 {share}%",
            price=f"{template['limit_price']:.2f}",
            share=template["sell_pct"],
        )

    async def prepare_watch(
        self,
        watch: dict[str, Any],
        *,
        advisory_id: int,
        event_id: str,
        source: str,
        spec: dict[str, Any],
        orders: dict[str, Any],
        days: float,
        extended: bool = False,
        fresh_seconds: int = WATCH_FRESH_DEFAULT,
        event: dict[str, Any] | None = None,
        checks: dict[str, Any] | None = None,
        rehearsal: Any = None,
        replace_conflicts: bool = False,
        wait_review: bool = False,
    ) -> dict[str, Any]:
        """Check the orders the reader wants sent on how one event of their plan turns out, as read
        off one first-hand text, and hold them.

        The event is one the plan in force awaits; the text is named in its kind's own terms
        (``source``, ``spec``); ``orders`` has at most one order for each of the event's outcomes,
        and at most one of them ever goes. Each is a limit order in the stock itself, and its limit
        is the worst price it goes at: it is never raised to follow the market. ``checks`` is the
        list of questions the text will be read by, as the reader is shown it and as it is kept;
        ``event`` the words they are shown for the event and its outcomes; ``rehearsal`` is shown
        back and not kept. An outcome the list says no such text can show (``checks.beyond``)
        takes no order here, and no finding that names it is heard. ``wait_review``: a periodic
        report's order goes only once the independent review has named the same outcome. It is part
        of what is signed, kept with the watch and changed by nothing afterwards.
        """
        self._require_source()
        symbol = watch["symbol"]
        latest = self._store.latest_advisory(symbol)
        plan = ((latest or {}).get("analysis") or {}).get("plan") or {}
        awaited = next((e for e in events(plan) if e["id"] == event_id), None)
        if latest is None or latest["id"] != advisory_id or awaited is None:
            raise TradingRefused([wording.say("这件事不在现在的计划里，请刷新后重新授权。")], status=409)
        self._never_on_a_reading(advisory_id, event_id)
        self._require_waiting_event(advisory_id, event_id)
        written = {row["key"]: row for row in awaited["outcomes"]}
        shown = {
            row.get("key"): row
            for row in (event or {}).get("outcomes") or ()
            if isinstance(row, dict) and row.get("key") in written
        }
        outcomes = [
            {
                "key": key,
                "label": str(row.get("label") or ""),
                "criteria": str(
                    (shown.get(key) or {}).get("criteria")
                    or row.get("evidence")
                    or "：".join(part for part in (row.get("label"), row.get("then")) if part)
                ),
            }
            for key, row in written.items()
        ]
        problems: list[str] = []
        kind = WATCH_SOURCES.get(source)
        if kind is None:
            raise TradingRefused([wording.say("这个公告来源暂不支持。")])
        if wait_review and source in CURRENT_SOURCES:
            raise TradingRefused([wording.say("这类公告本来就要两次判读一致才提交，不用另选。")])
        named, wrong = kind.spec(watch, spec)
        wire = self._wire_for(named)
        if source == BUNDLE and (
            not self.bundles
            or not self.bundles.current(named)
            or (named.get("advisory_id"), named.get("event_id")) != (advisory_id, event_id)
        ):
            raise TradingRefused([wording.say("事件主体、来源或判读模型已变化，请重新演练。")], status=409)
        problems += wrong
        span = finite(days) or 0.0
        if not 0 < span <= WATCH_DAYS:
            problems.append(wording.say("公告监测有效期最长为 {most} 天。", most=f"{WATCH_DAYS:g}"))
        low, high = WATCH_FRESH
        if not isinstance(fresh_seconds, int) or not low <= fresh_seconds <= high:
            problems.append(
                wording.say("公告发布至判定的时限须在 {low} 至 {high} 秒之间。", low=low, high=high)
            )
        if wrong := checks_problem(checks, list(written)):
            problems.append(wrong)
        templates: dict[str, dict[str, Any]] = {}
        beyond = beyond_of(checks)
        if not isinstance(orders, dict) or set(orders) - set(written):
            problems.append(wording.say("订单只能对应这件事在计划里的走向。"))
        elif unreadable := [key for key in beyond if orders.get(key) is not None]:
            problems.append(
                wording.say(
                    "公告无法判定“{label}”（{why}）。你可以使用普通预授权，或在事件发生时手动处理。",
                    label=written[unreadable[0]].get("label") or unreadable[0],
                    why=beyond[unreadable[0]],
                )
            )
        else:
            for key in written:
                if orders.get(key) is not None:
                    templates[key], wrong_order = self._watch_template(orders[key])
                    problems += wrong_order
            if not templates:
                problems.append(wording.say("至少要为一种走向确认一笔订单。"))
        if problems:
            raise TradingRefused(list(dict.fromkeys(problems)))
        current, headline = source in CURRENT_SOURCES, source == HEADLINE_SOURCE
        if current:
            try:
                event_checks(validated_checks(checks, set(written)))
            except (ValueError, TypeError, KeyError) as error:
                raise TradingRefused(
                    [wording.say("临时公告必须有直接证据才能触发，请重新生成清单。")]
                ) from error
        # A dual-source watch overlaps either single-source watch. Reserve one window per
        # issuer/account, not one per choice of channels. The signed terms stay in spec. A
        # headline watch is one more channel for the same stock (``Store.watch_conflicts``).
        identity_spec = (
            {"symbol": symbol, "fact": named["fact"]}
            if source == BUNDLE
            else {"symbol": symbol, "form": HEADLINE_FORM}
            if headline
            else {"cik": named["cik"]}
            if current
            else named
        )
        spec_key = json.dumps(identity_spec, ensure_ascii=False, sort_keys=True)
        armed = [row for row in self._store.standing(symbol) if row["status"] == "armed"]
        now = await self._account_now(symbol)
        identity = dict(
            symbol=symbol,
            advisory_id=advisory_id,
            event_id=event_id,
            source=source,
            spec_key=spec_key,
            account_id=now.account["id"],
            paper=now.account["paper"],
        )
        old = self._store.watch_conflicts(identity)
        for previous in (
            self._store.event_watch_on(advisory_id, event_id),
            self._store.event_watch_for(now.account["id"], now.account["paper"], source, spec_key),
        ):
            if previous and (
                previous["status"] != "armed" or not any(r["watch_id"] == previous["id"] for r in old)
            ):
                raise TradingRefused([wording.say("原文已经判定或关联授权已变化，请刷新计划。")], status=409)
        if not replace_conflicts and any(r["step_id"] != event_id for r in old):
            raise TradingRefused(
                [
                    wording.say(
                        "这个账户已经为这份原文（{named}）确认过预授权：同一份原文只等一次，不能在计划的另一步再签一份。",
                        named=kind.said(named),
                    )
                ],
                status=409,
            )
        if old and (
            not replace_conflicts
            or any(
                r["status"] != "armed"
                or r["seen"]
                or r["account_id"] != now.account["id"]
                or bool(r["paper"]) != now.account["paper"]
                for r in old
            )
        ):
            raise TradingRefused(
                [wording.say("已经有一条冲突授权，不能直接替换，请刷新并重新核对。")], status=409
            )
        displaced = {r["id"] for r in old}
        if sum(row["id"] not in displaced for row in armed) + len(templates) > MAX_STANDING:
            raise TradingRefused(
                [wording.say("一只股票最多同时有 {most} 条预授权。", most=MAX_STANDING)], status=409
            )
        if any(leg["side"] == "sell" for leg in templates.values()) and not now.position["shares"]:
            raise TradingRefused(
                [wording.say("现在没有持仓：卖出只能为已经持有的这一仓确认，不能为以后新开的仓位预先确认。")],
                status=409,
            )
        previews = []
        what = str((event or {}).get("what") or awaited.get("what") or "")
        for outcome in outcomes:
            line = {"key": outcome["key"], "label": outcome["label"], "criteria": outcome["criteria"]}
            line["beyond"] = beyond.get(outcome["key"])  # why no text can show it, where none can
            template = templates.get(outcome["key"])
            if template is None:
                previews.append(line | {"summary": None, "shares_now": None, "notional": None, "note": ""})
                continue
            shares, note = self._watch_size(template, now, advisory_id)
            if shares >= 1:
                # As far as today can tell, taking the session to be on: it goes when the text is read.
                self._check(
                    symbol,
                    template | {"shares": shares},
                    now._replace(session={"open": True, "next_open": None}),
                )
            elif not note:
                note = wording.say("现在没有可以卖出的持仓")
            if shares < 1:
                note = wording.say("{why}：按现在的账户，这笔订单到时不会提交。", why=note)
            previews.append(
                line
                | {
                    "summary": self._watch_said(template),
                    "shares_now": shares,
                    "notional": round(shares * template["limit_price"], 2),
                    "note": note,
                }
            )
        expires = utcnow() + timedelta(days=span)
        if current:
            after_due = datetime.fromisoformat(named["due"]).replace(tzinfo=MARKET_TZ) + timedelta(days=1)
            expires = min(expires, after_due)
            if awaited.get("at"):
                deadline = clock_at((event or {}).get("due")) or checkpoint_time(awaited)
                if source == BUNDLE and named.get("target"):
                    deadline = min(deadline, parse_iso(named["target"])) + timedelta(seconds=fresh_seconds)
                expires = min(expires, deadline)
            if expires <= utcnow():
                raise TradingRefused([wording.say("事件监测时间已结束，请核对当前计划。")])
        record = {
            "symbol": symbol,
            "advisory_id": advisory_id,
            "event_id": event_id,
            "account_id": now.account["id"],
            "paper": now.account["paper"],
            "source": source,
            "spec": named,
            "spec_key": spec_key,
            "question": str((event or {}).get("question") or awaited.get("question") or ""),
            "what": what,
            "outcomes": outcomes,
            "checks": checks,
            "expires_at": iso(expires),
            "sessions": "extended" if extended else "regular",
            "fresh_seconds": fresh_seconds,
            "wait_review": wait_review is True,
            "exit_epoch": now.exit_epoch,
            # Who gives the quick reading: the watch is read by this one and no other - with a decision
            # model, by the very model the checklist was rehearsed on (``jev.active_model``).
            "judge": self._settings["trading"].get("source_judge") or "jev",
            "decision_model": active_model(self._settings["jev"])
            if (self._settings["trading"].get("source_judge") or "jev") == "jev"
            else "",
        }
        labels = {outcome["key"]: outcome["label"] for outcome in outcomes}
        filed = {
            key: {
                "ticket": template,
                "condition": wording.say(
                    "{what}｜公告判定为“{label}”", what=what or event_id, label=labels[key] or key
                ),
            }
            for key, template in templates.items()
        }
        confirmation = f"watch-{uuid.uuid4().hex[:24]}"
        exposure = self._event_exposure(record, filed) if source == BUNDLE else None
        self._hold(
            confirmation,
            "watch",
            now,
            symbol=symbol,
            record=record,
            orders=filed,
            replaces=old,
            wire=wire,
            exposure=exposure,
        )
        public = ("source", "spec", "what", "question", "expires_at", "sessions", "fresh_seconds", "judge")
        public += ("wait_review",)
        return {
            "confirmation": confirmation,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "watch": {key: record[key] for key in public},
            "orders": previews,
            **({"exposure": exposure} if exposure else {}),
            "replaces": [
                {
                    "id": r["id"],
                    "symbol": r["symbol"],
                    "condition": r["condition"],
                    "summary": describe_standing(r["ticket"]),
                }
                for r in old
            ],
            "checks": checks,
            "rehearsal": rehearsal,
            "cautions": [
                wording.say(
                    "仅接受你确认后发布的{named}。检索结果、单条转载、行情异动和演练样本均不能触发。",
                    named=kind.said(named),
                )
                if source == BUNDLE
                else wording.say(
                    "只认这份原文：{named}，且公开时间晚于你确认的此刻。新闻转述和别的文件都不会触发。",
                    named=kind.said(named),
                ),
                wording.say("两家机构须各自直接证实同一事实，逐篇初判和独立复核须一致。时限从首篇发布算起。")
                if source == BUNDLE and named["form"] == PAIR
                else wording.say(
                    "这份原文须直接证实所选走向，且初判与独立复核一致。过时、修订或缺失的材料不补发。"
                )
                if source == BUNDLE
                else wording.say(
                    "只有标题本身写明所选走向，且初判与独立复核一致才提交。"
                    "预告、日程、疑问句和律所征集类标题由规则略过，不交给模型判读。"
                )
                if headline
                else wording.say(
                    "只有公告正文直接证明所选走向，且初判与独立复核一致才提交。"
                    "其他公告、附件、新闻转述和截至到期仍未披露均不能触发。"
                )
                if current
                else wording.say(
                    "你选了「一致后再提交」：{judge}按上面的核对清单读原文，更强的模型同时独立复核。"
                    "两边认定同一走向才提交。复核没完成、没有结论、出错或与初判不同，订单都不提交，看板会告诉你原因。",
                    judge=wording.say(SOURCE_JUDGES.get(record["judge"], record["judge"])),
                )
                if wait_review
                else wording.say(
                    "走向由{judge}按上面的核对清单逐条读原文得出，更强的模型同时独立复核：复核先到且不同意或没有结论，"
                    "订单不提交；订单发出后复核才不同意，看板只提醒你，是否反向由你确认，系统不会自动平仓或买回。",
                    judge=wording.say(SOURCE_JUDGES.get(record["judge"], record["judge"])),
                ),
                *(
                    [
                        wording.say(
                            "等复核最多多花约 {wait} 秒，这段时间价格可能变化。"
                            "从公告发布算起的 {seconds} 秒时限不变，超时不提交。",
                            wait=WAIT_SECONDS,
                            seconds=fresh_seconds,
                        )
                    ]
                    if wait_review
                    else []
                ),
                wording.say("这份事件狙击授权绑定当前判读模型。更换模型后，需重新确认。"),
                *(
                    [
                        wording.say("判定仅依据一条标题，没有正文可核对。标题未写明的条件视为无法判定。"),
                        wording.say(
                            "RTPR 按股票代码归类，其他公司发布的稿件也可能标注这只股票。"
                            "标题须出现你确认的公司名称（{names}），出现名称不代表稿件由该公司发布。",
                            names=wording.say("、").join(named["names"]),
                        ),
                        wording.say(
                            "推送中断或服务重启期间发布的稿件不补发，也不触发订单。"
                            "同一稿件改写标题后重新推送的，不再判读。"
                        ),
                    ]
                    if headline
                    else []
                ),
                wording.say(
                    "限价就是最差成交价：到时对手价已经越过它，订单不提交，也不会抬价追单。"
                    "原文公开超过 {seconds} 秒才有结论、读不到双边报价、或不在授权的时段，"
                    "同样不提交，不会留到之后再发。",
                    seconds=fresh_seconds,
                ),
                wording.say(
                    "发出的是含盘前盘后的当日限价单（美东 4:00 到 20:00），夜盘不发；"
                    "盘前盘后价差大、成交量小。"
                )
                if extended
                else wording.say("只在常规交易时段提交：原文在盘前、盘后或夜里出来，这些订单都不会提交。"),
                wording.say(
                    "各走向的订单至多提交一笔，只发一次。计划更新、账户更换、这件事被另行处理、"
                    "或到 {until} 仍没有原文，全部作废。",
                    until=expires.astimezone(MARKET_TZ).strftime("%m-%d %H:%M"),
                ),
                *(
                    [wording.say("触发时如果券商返回任何提醒，订单会停止，等你在看板自己处理。")]
                    if hasattr(now.provider, "review_order")
                    else []
                ),
            ],
        }

    def _event_exposure(self, record: dict, orders: dict) -> dict:
        try:
            return event_bundles.group_risk(self._store, record, orders)
        except ValueError as error:
            raise TradingRefused([str(error)], status=409) from error

    def prepared_source(self, confirmation: str) -> str:
        held = self._prepared.get(confirmation) or {}
        return held["record"]["source"] if held.get("kind") == "watch" else ""

    def authorise_watch(self, watch: dict[str, Any], confirmation: str) -> list[dict[str, Any]]:
        """Put on file the watch the reader just confirmed, with the order for each outcome that
        has one, in one transaction; returns the stock's watches."""
        self._require_source()
        symbol, account = watch["symbol"], self._research.account or {}
        held = self._prepared.pop(confirmation, None)
        fresh = held is not None and held["kind"] == "watch" and held["symbol"] == symbol
        if not fresh or held["expires"] < time.monotonic():  # type: ignore[index]
            raise TradingRefused([stale()], status=409)
        self._require_market(held["market_revision"])  # type: ignore[index]
        if (
            held["provider"] is not self._research.broker  # type: ignore[index]
            or (account.get("id"), account.get("paper")) != (held["account_id"], held["paper"])  # type: ignore[index]
        ):
            raise TradingRefused([wording.say("账户在你确认之后有过变动，这条预授权没有保存。")], status=409)
        self._require_price_units(symbol)
        record, orders = held["record"], held["orders"]  # type: ignore[index]
        if record["source"] == BUNDLE and (
            not self.bundles
            or not self.bundles.current(record["spec"])
            or held.get("exposure") != self._event_exposure(record, orders)
        ):
            raise TradingRefused(
                [wording.say("来源或同一事件的授权顺序已变化，请刷新后重新确认。")], status=409
            )
        if self._wire_for(record["spec"]) is not held.get("wire"):
            raise TradingRefused([wording.say("RTPR 来源已更换或关闭，请重新核对触发条件。")], status=409)
        if record["source"] in CURRENT_SOURCES and (
            parse_iso(record["expires_at"]) <= utcnow()
            or (
                record["source"] == "sec_event"
                and str(watch.get("cik") or "").lstrip("0") != str(record["spec"]["cik"])
            )
        ):
            raise TradingRefused([wording.say("监测期限已过或公司编号已变更，未保存预授权。")], status=409)
        if record.get("judge", "jev") != (self._settings["trading"].get("source_judge") or "jev"):
            raise TradingRefused(
                [wording.say("判读模型已更换，事件狙击授权未保存。请重新确认。")], status=409
            )
        if record.get("judge", "jev") == "jev" and record.get("decision_model") != active_model(
            self._settings["jev"]
        ):
            raise TradingRefused(
                [wording.say("决策模型已更换，事件狙击授权未保存。请重新确认。")], status=409
            )
        latest = self._store.latest_advisory(symbol)
        armed = [row for row in self._store.standing(symbol) if row["status"] == "armed"]
        old = held["replaces"]
        displaced = {r["id"] for r in old}
        self._require_waiting_event(record["advisory_id"], record["event_id"])
        if (
            latest is None
            or latest["id"] != record["advisory_id"]
            or sum(row["id"] not in displaced for row in armed) + len(orders) > MAX_STANDING
        ):
            raise TradingRefused(
                [wording.say("这一步所属的计划已替换，或这一步已处理，预授权没有保存。")], status=409
            )
        if any(o["ticket"]["side"] == "sell" for o in orders.values()) and record[
            "exit_epoch"
        ] != self._store.exit_epoch(record["account_id"], record["paper"], symbol):
            raise TradingRefused([self._store.exit_ended()], status=409)
        try:
            self._store.add_event_watch(record, orders, replace=old)
        except ValueError as error:
            raise TradingRefused([str(error)], status=409) from None
        except sqlite3.IntegrityError:
            raise TradingRefused(
                [wording.say("这个事件或文件已有事件狙击授权。先撤销原有授权，再重新确认。")], status=409
            ) from None
        said = "；".join(self._watch_said(order["ticket"]) for order in orders.values())
        self._store.log(
            "trade",
            wording.say(
                "{symbol} 新增事件狙击授权（{named}）｜{orders}",
                symbol=symbol,
                named=WATCH_SOURCES[record["source"]].said(record["spec"]),
                orders=said,
            ),
        )
        return self.watches(symbol)

    def watches(self, symbol: str) -> list[dict[str, Any]]:
        """The stock's event watches as the page shows them, newest first; no account is named."""
        keys = ("id", "event_id", "advisory_id", "source", "spec", "what", "question", "outcomes", "checks")
        keys += ("armed_at", "expires_at", "sessions", "fresh_seconds", "status", "detail", "doc_id", "url")
        keys += ("published_at", "fast", "review", "decided", "decided_at", "disagreement", "paper")
        keys += ("judge", "shadow", "wait_review")
        self._store.settle_watch_orders()
        return [
            {key: row[key] for key in keys}
            | {
                **(
                    {"last_attempt": self._store.last_event_attempt(row["id"])}
                    if row["source"] == BUNDLE
                    else {}
                ),
                "orders": [
                    {key: order[key] for key in ("id", "branch", "status", "detail", "client_order_id")}
                    | {
                        "summary": self._watch_said(order["ticket"]),
                        **self._correction_view(row, order),
                    }
                    for order in row["orders"]
                ],
            }
            for row in self._store.event_watches(symbol, live=False)
        ]

    def revoke_watch(self, symbol: str, watch_id: int) -> None:
        """The reader takes a watch back, with its orders. Always allowed, whatever the switches say."""
        row = self._store.event_watch(watch_id)
        if (
            row is None
            or row["symbol"] != symbol
            or not self._store.stop_event_watch(watch_id, "revoked", wording.say("由你撤销"))
        ):
            raise TradingRefused([wording.say("没有这样一条生效中的预授权。")], status=404)
        self._store.log("trade", wording.say("{symbol} 已撤销事件狙击授权", symbol=symbol))

    def _receipt_problem(self, row: dict[str, Any], stage: str, receipt: Any) -> str | None:
        """Why a finding is not about the text this watch waits for, or cannot be acted on; None
        where it is and can.

        A finding that says ``unknown`` is taken down with less - a reading that failed has no
        text to give a digest or a passage of - because it sends nothing and the record of it is
        the reader's to see. One that names an outcome names the text it read and its digest, and
        what it rests on. The quick finding rests on the list the reader was shown (``checks``):
        an answer to every item, by which the list's own table comes to the outcome named -
        worked out here over again, never taken on its word. The review rests on a passage of
        the text for the outcome it names. What a kind of text has to say of itself besides - an
        SEC filing: its place under the company's own directory at sec.gov, the form, the period
        and the day it was filed - is that kind's to check (``WATCH_SOURCES``).
        """
        keys = {outcome["key"] for outcome in row["outcomes"]}
        if not isinstance(receipt, dict) or receipt.get("outcome") not in (*keys, "unknown"):
            return wording.say("结论的格式不对")
        if receipt["outcome"] in beyond_of(row["checks"]):
            return wording.say("公告无法判定这个走向，结论不予采纳")
        doc, digest = receipt.get("doc_id"), receipt.get("sha256")
        if receipt.get("source") != row["source"] or not isinstance(doc, str) or not doc:
            return wording.say("不是所等的那种原文")
        try:
            published = parse_iso(receipt.get("published_at"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return wording.say("原文的公开时间读不出来")
        if not parse_iso(row["armed_at"]) < published <= utcnow() + timedelta(seconds=5):
            return wording.say("原文的公开时间早于这条预授权，或晚于现在")
        if published >= parse_iso(row["expires_at"]):
            return wording.say("原文的公开时间晚于这条预授权的期限")
        if digest and row["sha256"] and digest != row["sha256"]:
            return wording.say("两次判断读的不是同一份原文")
        kind = WATCH_SOURCES[row["source"]]
        if row["source"] == BUNDLE:
            if not self.bundles or not self.bundles.holds(row, stage, receipt):
                return wording.say("缺少本轮重新核验过的原文和判读记录。")
            proofs = receipt.get("per_document")
            if (
                not isinstance(proofs, list)
                or len(proofs) != len(receipt["documents"])
                or not proofs
                or proofs[0] != receipt.get("evidence")
            ):
                return wording.say("有原文缺少独立的判据。")
            for proof in proofs:
                if (
                    stage == "fast"
                    and checked_outcome(row["checks"], proof, judge=row["judge"]) != receipt["outcome"]
                ):
                    return wording.say("逐条核对的回答推不出这个走向，或没有答全")
                if stage == "review" and not any(
                    item.get("outcome") == receipt["outcome"] and item.get("quote") for item in proof
                ):
                    return wording.say("结论没有附上原文里的依据")
        if problem := kind.receipt(row, receipt, decided=receipt["outcome"] != "unknown"):
            return problem
        if row["spec"]["form"] == WIRE_FORM:
            wire = self.wire()
            if not wire or receipt.get("wire") not in wire.signals(row["symbol"]):
                return wording.say("没有可核实的同股 RTPR 提醒。")
        if receipt["outcome"] == "unknown":
            return None
        if row["source"] == HEADLINE_SOURCE and not self._headline_held(row["symbol"], doc, receipt):
            return wording.say("推送连接里已核对不到这条标题，或标题已被改写。")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return wording.say("原文没有校验值")
        evidence = receipt.get("evidence")
        evidence = evidence if isinstance(evidence, list) else []
        if stage == "review":
            cited = any(
                isinstance(item, dict)
                and item.get("outcome") == receipt["outcome"]
                and isinstance(item.get("quote"), str)
                and item["quote"].strip()
                for item in evidence
            )
            return None if cited else wording.say("结论没有附上原文里的依据")
        return (
            None
            if checked_outcome(row["checks"], evidence, judge=row.get("judge") or "jev") == receipt["outcome"]
            else wording.say("逐条核对的回答推不出这个走向，或没有答全")
        )

    async def on_verdict(self, watch_id: int, stage: str, receipt: dict[str, Any]) -> dict[str, Any]:
        """A finding about the text a watch waits for: write it down and, where the rules say so,
        send the order the reader confirmed for the outcome it names. It never raises.

        ``stage`` is ``fast`` (the quick reading) or ``review`` (the independent one). A current
        disclosure requires both to agree before dispatch, and so does a periodic report signed
        that way (``wait_review``). For the other periodic reports an order
        goes on the quick reading alone, when it names an outcome and the review has either not
        spoken or names the same. A review that spoke first and says otherwise, or says nothing
        certain, stops it. A review never sends an order, and one that disagrees after the order
        went out is put on record for the reader (``disagreement``): what was bought is sold
        again, or what was sold bought back, only by an order they confirm (``prepare_correction``).

        A quick reading that names an outcome decides the watch whether or not an order was
        confirmed for that outcome (``outcome`` in the answer; the plan is the caller's to move).
        Whatever then keeps the order from going - a switch, the hour, the book, the size, the
        account - uses it up: nothing is kept to be sent at a later moment.
        """
        quiet = {"recorded": False, "fired": False, "unknown": False, "disagreement": False}
        quiet |= {"summary": "", "outcome": None, "standing_id": None, "decided": False}
        if self._demo:
            return quiet | {"reason": no_orders()}
        try:
            row = self._store.event_watch(watch_id)
            if row is None or stage not in ("fast", "review"):
                return quiet | {"reason": wording.say("没有这样一条预授权")}
            if problem := self._receipt_problem(row, stage, receipt):
                return quiet | {"reason": problem}
            said = self._store.record_event_verdict(watch_id, stage, receipt)
            if said != "recorded":
                return quiet | {"reason": said}
            row = self._store.event_watch(watch_id) or row
            heard = quiet | {"recorded": True, "reason": "", "outcome": receipt["outcome"]}
            if stage == "review":
                return heard | self._reviewed(row)
            outcome, review = receipt["outcome"], row["review"]
            if row["wait_review"] and (why := self._not_agreed(row)):
                return heard | self._stand_down(row, why)
            if outcome == "unknown":
                return heard | self._stand_down(row, wording.say("公告初判未能确认事件走向"))
            if row["source"] in CURRENT_SOURCES and review is None:
                return heard | self._stand_down(row, wording.say("未收到同一公告的独立复核，订单未提交。"))
            if review is not None and review["outcome"] != outcome:
                return heard | self._stand_down(row, wording.say("独立复核先完成，未能确认或与初判结果不同"))
            return heard | await self._fire_watch(row, outcome)
        except Exception as error:  # the caller is a background loop
            log.exception("event watch %s: a finding could not be acted on", watch_id)
            return quiet | {"reason": wording.say("执行时出错（{error}）", error=type(error).__name__)}

    def _headline_held(self, symbol: str, doc: str, receipt: Any) -> bool:
        """Whether the live push connection still holds this release in the very words a finding
        read. A headline is all there is of it: one no longer there, or pushed again in other
        words since, is no ground for an order."""
        wire = self.wire()
        held = wire.headline(symbol, doc) if wire else None
        said = receipt.get("headline") if isinstance(receipt, dict) else None
        return bool(held) and isinstance(said, str) and squeezed(held) == said

    @staticmethod
    def _not_agreed(row: dict[str, Any]) -> str:
        """Why the two readings of a report signed to wait for both do not come to one outcome, in
        the reader's words; empty where they do."""
        fast, review = row["fast"], row["review"]
        if review is None:
            return wording.say("你选了「一致后再提交」，但没有收到独立复核的结果。")
        if review["outcome"] == "unknown":
            failed = str(review.get("reason") or "")
            if failed == "review: TimeoutError":
                return wording.say("独立复核在 {seconds} 秒内没有完成。", seconds=MODEL_SECONDS)
            if failed.startswith("review: "):
                return wording.say("独立复核出错，没有结果。")
            if fast["outcome"] != "unknown":
                return wording.say("独立复核没能确认走向。")
        if fast["outcome"] == "unknown":
            return wording.say("公告初判未能确认事件走向")
        return "" if review["outcome"] == fast["outcome"] else wording.say("独立复核与初判的走向不同。")

    def _stand_down(self, row: dict[str, Any], reason: str) -> dict[str, Any]:
        """Nothing goes for this text: the watch and its orders are out of service, and the record
        says why."""
        self._store.stop_event_watch(row["id"], "void", reason)
        self._store.log(
            "trade",
            wording.say("{symbol} 事件狙击未提交订单。{reason}", symbol=row["symbol"], reason=reason),
            "warning",
        )
        return {"fired": False, "unknown": False, "reason": reason, "broker": self._at}

    def _reviewed(self, row: dict[str, Any]) -> dict[str, Any]:
        """The review has spoken. It sends nothing; where an order went out on another finding it
        is said so, once."""
        sent = next((order for order in row["orders"] if order["status"] in SENT), None)
        if sent is None or row["review"]["outcome"] == row["decided"]:
            return {}
        if self._store.mark_event_disagreement(row["id"]):
            self._store.log(
                "trade",
                wording.say(
                    "{symbol} 的独立复核与触发订单的初判结果不同。是否纠偏由你在看板确认。",
                    symbol=row["symbol"],
                ),
                "warning",
            )
        available = sent["status"] in CORRECTABLE
        return {"disagreement": True, "correction_available": available, "standing_id": sent["id"]}

    async def _fire_watch(self, row: dict[str, Any], outcome: str) -> dict[str, Any]:
        symbol = row["symbol"]
        try:
            self._require_source()
            self._require_waiting_event(row["advisory_id"], row["event_id"])
        except TradingRefused as off:
            return self._stand_down(row, str(off))
        provider, account = self._research.broker, self._research.account or {}
        if provider is None or (account.get("id"), account.get("paper")) != (row["account_id"], row["paper"]):
            return self._stand_down(row, wording.say("当前券商账户与预授权时的账户不同"))
        latest = self._store.latest_advisory(symbol)
        if latest is None or latest["id"] != row["advisory_id"]:
            return self._stand_down(row, wording.say("它属于已经被替换的旧计划"))
        client_order_id = f"advisor-src-{uuid.uuid4().hex[:20]}"
        order = self._store.claim_event_watch(row["id"], outcome, client_order_id)
        if order is None:
            return {"fired": False, "unknown": False, "reason": wording.say("这条预授权已经不在生效中")}
        if not order:
            reason = wording.say("你没有为这种走向确认订单")
            self._store.log(
                "trade", wording.say("{symbol} 公告判定结果｜{reason}", symbol=symbol, reason=reason)
            )
            return {"fired": False, "unknown": False, "reason": reason, "decided": True}
        summary = self._watch_said(order["ticket"])
        told = {
            "standing_id": order["id"],
            "client_order_id": client_order_id,
            "decided": True,
            "broker": self._at,
        }
        try:
            async with self._turns.setdefault((row["account_id"], symbol), asyncio.Lock()):
                placed = await self._place_watch(provider, row, order, client_order_id)
        except TradingRefused as refusal:
            unknown = refusal.status == 504  # sent, and nobody knows what became of it
            self._store.settle_standing(
                order["id"],
                "unknown" if unknown else "failed",
                str(refusal),
                client_order_id if unknown else None,
            )
            if not unknown:
                if (
                    row["source"] == BUNDLE
                    and (
                        not self.bundles
                        or not self.bundles.fresh(row["id"])
                        or not self.bundles.holds(row, "fast", row["fast"])
                        or not self.bundles.holds(row, "review", row["review"])
                    )
                    and self._store.invalidate_unsubmitted(row["id"], str(refusal))
                ):
                    told.update(decided=False)
                self._store.log(
                    "trade",
                    wording.say("{symbol} 事件狙击未提交订单。{reason}", symbol=symbol, reason=refusal),
                    "warning",
                )
            return told | {"fired": False, "unknown": unknown, "summary": summary, "reason": str(refusal)}
        except Exception as error:  # nothing left this process: _send turns its own failures into refusals
            log.exception("watch order %s could not be acted on", order["id"])
            reason = wording.say("执行时出错（{error}）", error=type(error).__name__)
            self._store.settle_standing(order["id"], "failed", reason)
            if row["source"] == BUNDLE and self._store.invalidate_unsubmitted(row["id"], reason):
                told.update(decided=False)
            return told | {"fired": False, "unknown": False, "summary": summary, "reason": reason}
        on_file = self._store.order(client_order_id)
        sent = describe(on_file["request"]) if on_file else summary
        if placed["status"] == "awaiting_approval":
            said = {"fired": False, "awaiting_approval": True, "unknown": False, "summary": sent}
            return told | said | {"reason": approval_wait(), "broker": provider.label}
        self._store.settle_standing(order["id"], "fired", sent, client_order_id)
        self._store.log(
            "trade",
            wording.say(
                "{symbol} 已按事件狙击提交订单（{doc}）｜{order}",
                symbol=symbol,
                doc=row["doc_id"],
                order=sent,
            ),
        )
        notes = [
            wording.say("这是当日有效的限价单：今天没有成交，券商会撤掉它。这条预授权已经用掉，不会重发。"),
            *(
                []
                if row["wait_review"]
                else [
                    wording.say("独立复核的结论出来后，如果与这次判断不同，看板会提醒你，由你决定是否反向。")
                ]
            ),
        ]
        said = {"fired": True, "unknown": False, "summary": sent, "order_id": placed["id"], "reason": ""}
        return told | said | {"notes": notes}

    def _watch_session(self, row: dict[str, Any] | None, now: Snapshot) -> str:
        """The order's lifetime for this instant: ``day`` in the regular session, ``day_ext`` in
        the hours around it where that was confirmed (``row`` None: an order confirmed now).
        Whether the session is on is the broker's clock to say. Never the night."""
        if now.session["open"]:
            return "day"
        around = stocks_trade() and not is_overnight()
        if around and (row is None or row["sessions"] == "extended"):
            return "day_ext"
        raise TradingRefused(
            [wording.say("现在不在这笔订单可以提交的交易时段（夜盘不提交），订单没有提交。")]
        )

    async def _place_watch(
        self, provider: Broker, row: dict[str, Any], order: dict[str, Any], client_order_id: str
    ) -> dict[str, Any]:
        """The one order claimed for an outcome: checked against the account, the clock and the
        book as they are this instant, written down, sent once."""
        symbol, template = row["symbol"], order["ticket"]

        def too_old() -> bool:
            earliest = parse_iso(row["published_at"])
            if row["spec"]["form"] == WIRE_FORM:
                earliest = min(earliest, parse_iso(row["fast"]["wire"]["published_at"]))
            return (utcnow() - earliest).total_seconds() > row["fresh_seconds"]

        if too_old():
            raise TradingRefused([wording.say("原文公开已经超过你确认的时限，订单没有提交。")])
        now = await self._account_now(symbol)

        def same_account(read: Snapshot) -> bool:
            return read.provider is provider and (read.account["id"], read.account["paper"]) == (
                row["account_id"],
                row["paper"],
            )

        if not same_account(now):
            raise TradingRefused([wording.say("当前券商账户与预授权时的账户不同")], status=409)
        self._check_exit_life(order)  # a sale is for the holding it was confirmed for
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        tif = self._watch_session(row, now)
        book = self._book(now)
        if book is None:
            raise TradingRefused([wording.say("读不到新鲜的双边报价，限价无从核对，订单没有提交。")])
        buying, limit = template["side"] == "buy", float(template["limit_price"])

        def past_the_limit(sides: tuple[float, float]) -> bool:
            return sides[1] > limit if buying else sides[0] < limit

        if past_the_limit(book):
            raise TradingRefused(
                [
                    wording.say(
                        "对手价 {facing} 已经越过你确认的限价 {limit}，订单没有提交，也不会追价。",
                        facing=f"{book[1] if buying else book[0]:g}",
                        limit=f"{limit:g}",
                    )
                ]
            )
        shares, note = self._watch_size(template, now, row["advisory_id"])
        if shares < 1:
            why = note or wording.say("没有可以卖出的持仓")
            raise TradingRefused([wording.say("{why}：订单没有提交。", why=why)])
        ticket = {"side": template["side"], "type": "limit", "limit_price": limit, "shares": shares}
        ticket |= {"time_in_force": tif}
        request = self._check(symbol, ticket, now) | {"client_order_id": client_order_id}
        if warnings := await self._review_order(now.provider, request):
            raise TradingRefused(
                [wording.say("券商返回了未经确认的提醒，订单没有提交。"), *warnings], status=409
            )
        if row["source"] == BUNDLE and (not self.bundles or not await self.bundles.recheck(row)):
            raise TradingRefused([wording.say("原文或签署条件已变化，这笔订单没有提交。")], status=409)
        if hasattr(now.provider, "review_order") or row["source"] == BUNDLE:
            # The final document and broker review took time. Check the very same order again.
            later = await self._account_now(symbol)
            again = self._book(later)
            if not same_account(later):
                raise TradingRefused([wording.say("券商检查订单期间，账户有了变化，订单没有提交。")])
            self._check_exit_life(order)
            if self._watch_session(row, later) != tif or again is None or past_the_limit(again):
                raise TradingRefused(
                    [wording.say("券商检查订单期间，交易时段或报价有了变化，订单没有提交。")]
                )
            unchanged = self._check(symbol, ticket, later) | {"client_order_id": client_order_id}
            if self._watch_size(template, later, row["advisory_id"])[0] < shares or unchanged != request:
                raise TradingRefused([wording.say("券商检查订单期间，可以买卖的股数变少了，订单没有提交。")])
        if too_old():
            raise TradingRefused([wording.say("核对账户期间已经超过你确认的时限，订单没有提交。")])
        # Asked once more after everything that was awaited, at the last step before the write.
        self._require_current(now)
        self._require_source()
        wire = self._wire_for(row["spec"])
        if row["spec"]["form"] == WIRE_FORM and row["fast"]["wire"] not in wire.signals(symbol):  # type: ignore[union-attr]
            raise TradingRefused([wording.say("没有可核实的同股 RTPR 提醒。")], status=409)
        if row["source"] == HEADLINE_SOURCE and not self._headline_held(symbol, row["doc_id"], row["fast"]):
            raise TradingRefused([wording.say("推送连接里已核对不到这条标题，或标题已被改写。")], status=409)
        if buying and self._research.observing(symbol):
            raise TradingRefused([wording.say("事件止损观察中，已阻止本次自动加仓。")])
        self._check_exit_life(order)
        current, claimed = self._store.event_watch(row["id"]), self._store.standing_order(order["id"])
        latest = self._store.latest_advisory(symbol)
        review = (current or {}).get("review")
        self._require_waiting_event(row["advisory_id"], row["event_id"])
        if (
            current is None
            or self._store.watch(symbol) is None
            or claimed is None
            or (claimed["status"], claimed["client_order_id"]) != ("firing", client_order_id)
            or current["status"] != "decided"
            or (row["wait_review"] and not (current["wait_review"] and review))
            or (
                row["source"] in CURRENT_SOURCES
                and (
                    not review
                    or (
                        row["source"] == "sec_event"
                        and str((self._store.watch(symbol) or {}).get("cik") or "").lstrip("0")
                        != str(row["spec"]["cik"])
                    )
                    or row["judge"] != self._settings["trading"]["source_judge"]
                    or (
                        row["judge"] == "jev" and row["decision_model"] != active_model(self._settings["jev"])
                    )
                )
            )
            or latest is None
            or latest["id"] != row["advisory_id"]
            or parse_iso(row["expires_at"]) <= utcnow()
        ):
            raise TradingRefused([wording.say("预授权条件已经变化，这笔订单没有提交。")], status=409)
        self._require_price_units(symbol)
        if row["source"] == BUNDLE:
            if (
                not self.bundles
                or not self.bundles.fresh(row["id"])
                or not self.bundles.holds(current, "review", review)
                or not self.bundles.holds(current, "fast", current["fast"])
            ):
                raise TradingRefused([wording.say("原文或签署条件已变化，这笔订单没有提交。")], status=409)
            if not self.bundles.reserve_buy(
                current, later.account.get("buying_power"), shares * limit if buying else 0
            ):
                raise TradingRefused(
                    [wording.say("扣除同一事件已提交的买单后，剩余购买力不足。")], status=409
                )
        if review is not None and review["outcome"] != current["decided"]:
            raise TradingRefused(
                [wording.say("独立复核刚刚给出了不同的结论或没有结论，订单没有提交。")], status=409
            )
        record = {"symbol": symbol, "client_order_id": client_order_id, "request": request}
        record |= {"paper": now.account["paper"], "account_id": now.account["id"]}
        self._shared_order(now, record)
        if not self._store.open_order(record):
            raise TradingRefused([stale()], status=409)
        return await self._send(now.provider, now.account, symbol, request)

    def _correction_key(self, order: dict) -> tuple:
        account = self._research.account or {}
        return (
            self._research.broker,
            self._research.pricing_session,
            account.get("id"),
            account.get("paper"),
            self._settings["trading"]["enabled"],
            self._settings["trading"]["max_order_pct"],
            order["client_order_id"],
            order["status"],
            order.get("correction_id"),
        )

    def _correction_view(self, watch: dict, order: dict) -> dict:
        if not watch["disagreement"] or order["status"] not in CORRECTABLE:
            return {"correction_available": False}
        if prior := order.get("correction_id"):
            sent = self._store.order(prior)
            if sent and sent["status"] not in ("rejected", "dismissed"):
                return {"correction_available": False, "correction_sent": True}
        view: dict[str, Any] = {"correction_available": True}
        cached = self._correction_checks.get(order["id"])
        if cached and cached[0] == self._correction_key(order) and cached[1] > time.monotonic():
            view["assessment"] = cached[2]
        return view

    async def assess_correction(self, symbol: str, standing_id: int) -> bool:
        """Read the original receipt and current account. No preview token, broker write or grant."""
        order = self._store.standing_order(standing_id)
        if not order or order["symbol"] != symbol or standing_id in self._checking_corrections:
            return False
        cached = self._correction_checks.get(standing_id)
        if cached and cached[0] == self._correction_key(order) and cached[1] > time.monotonic():
            return False
        provider, session = self._research.broker, self._research.pricing_session
        self._checking_corrections.add(standing_id)
        try:
            try:
                async with self._correction_slots, asyncio.timeout(4):
                    if provider is None or self._research.account_mode != "live":
                        raise TradingRefused([wording.say("尚未连接原券商账户，暂缓纠偏。")])
                    order, now, filled, ticket = await self._correction_terms(symbol, standing_id)
                    self._require_enabled()
                    request = self._check(symbol, ticket, now)
                    report = {
                        "ready": True,
                        "filled": filled,
                        "shares": ticket["shares"],
                        "summary": describe(request),
                        "held": now.position["shares"],
                        "sellable": now.position["sellable"],
                    }
            except TradingRefused as refusal:
                report = {"ready": False, "reason": str(refusal)}
            except (SourceError, TimeoutError, ValueError, TypeError, KeyError, OSError, AttributeError):
                report = {
                    "ready": False,
                    "reason": wording.say("暂未取得完整的原单回执和账户读数，建议暂缓纠偏。"),
                }
            if provider is not self._research.broker or session is not self._research.pricing_session:
                return False
            current = self._store.standing_order(standing_id)
            if not current or self._correction_key(current) != self._correction_key(order):
                return False
            if report["ready"]:
                account = self._research.account or {}
                if (account.get("id"), account.get("paper")) != (order["account_id"], order["paper"]):
                    return False
            self._correction_checks[standing_id] = (
                self._correction_key(order),
                time.monotonic() + 30,
                report | {"checked_at": iso(utcnow())},
            )
            while len(self._correction_checks) > 64:
                self._correction_checks.pop(next(iter(self._correction_checks)))
            return True
        finally:
            self._checking_corrections.discard(standing_id)

    async def _first_fill(self, provider: Broker, order: dict[str, Any]) -> float:
        """How many shares the order sent for an outcome really filled, by the broker's own record
        of that order, once it is over there. Refused while any of it could still fill."""
        try:
            found = await provider.find_order(order["client_order_id"])
        except SourceError as error:
            raise TradingRefused(
                [wording.say("读不到首单在券商的结果，现在不能纠偏：{error}", error=error)], status=502
            ) from error
        if not found:
            raise TradingRefused([wording.say("在券商查不到首单，现在不能纠偏。")], status=409)
        original = self._store.order(order["client_order_id"])
        wanted = finite((original or {}).get("request", {}).get("qty"))
        filled = finite(found.get("filled"))
        if (
            not original
            or original["status"] != "submitted"
            or not original.get("broker_order_id")
            or original["broker_order_id"] != found.get("id")
            or original["symbol"] != order["symbol"]
            or original["account_id"] != order["account_id"]
            or original["paper"] != order["paper"]
            or found.get("client_order_id", order["client_order_id"]) != order["client_order_id"]
            or found.get("symbol", order["symbol"]) != order["symbol"]
            or found.get("side", order["ticket"]["side"]) != order["ticket"]["side"]
            or not wanted
            or wanted != finite(found.get("shares", wanted))
            or (filled is not None and not 0 <= filled <= wanted)
            or (found.get("status") == "filled" and filled != wanted)
            or found.get("status") == "replaced"
        ):
            raise TradingRefused([wording.say("首单回执与原委托不一致，暂缓纠偏。")], status=409)
        if found.get("status") not in CLOSED:
            raise TradingRefused(
                [wording.say("首单还有未成交的部分挂在券商。等原单结束后再按实际成交量核算纠偏。")],
                status=409,
            )
        if filled is None:
            raise TradingRefused([wording.say("券商尚未确认首单的成交股数，暂缓纠偏。")], status=409)
        return float(math.floor(filled))

    def _correctable(self, symbol: str, standing_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        self._store.settle_watch_orders()  # an order since found at the broker is on file as placed
        order = self._store.standing_order(standing_id)
        row = self._store.event_watch(order["watch_id"]) if order and order.get("watch_id") else None
        if row is None or order["symbol"] != symbol or order["status"] not in CORRECTABLE:  # type: ignore[index]
            raise TradingRefused([wording.say("这份事件狙击授权没有可纠偏的订单。")], status=404)
        review = row["review"]
        if review is None or review["outcome"] == row["decided"]:
            raise TradingRefused(
                [wording.say("独立复核没有给出不同的结论，没有需要纠偏的订单。")], status=409
            )
        before = self._store.order(order["correction_id"]) if order["correction_id"] else None  # type: ignore[index]
        if before and before["status"] not in ("rejected", "dismissed"):
            raise TradingRefused([wording.say("这笔订单已经纠偏过一次，不能再纠偏。")], status=409)
        return row, order  # type: ignore[return-value]

    async def _correction_terms(self, symbol: str, standing_id: int) -> tuple[dict, Snapshot, float, dict]:
        """At most the original order's actual fills, priced at the current opposing quote."""
        row, order = self._correctable(symbol, standing_id)
        now = await self._account_now(symbol)
        if (now.account["id"], now.account["paper"]) != (row["account_id"], row["paper"]):
            raise TradingRefused([wording.say("当前券商账户与预授权时的账户不同")], status=409)
        await self._refuse_while_unsettled(symbol, now.provider, now.account)
        filled = await self._first_fill(now.provider, order)
        self._require_current(now)
        first = order["ticket"]["side"]
        shares = filled if first == "sell" else min(filled, float(math.floor(now.position["sellable"])))
        if shares < 1:
            raise TradingRefused(
                [
                    wording.say("首单没有成交，没有需要纠偏的股数。")
                    if filled < 1
                    else wording.say("首单买入的股票现在没有可以卖出的部分。")
                ],
                status=409,
            )
        tif = self._watch_session(None, now)
        book = self._book(now)
        if book is None:
            raise TradingRefused([wording.say("读不到新鲜的双边报价，纠偏的限价无从确定。")])
        bid, ask = book
        ticket = {"side": "buy" if first == "sell" else "sell", "type": "limit", "shares": int(shares)}
        ticket |= {"limit_price": ask if first == "sell" else bid, "time_in_force": tif}
        return order, now, filled, ticket

    async def prepare_correction(self, watch: dict[str, Any], standing_id: int) -> dict[str, Any]:
        """Recheck a possible correction at preview. Only submit_correction can send it."""
        self._require_enabled()
        symbol = watch["symbol"]
        order, now, filled, ticket = await self._correction_terms(symbol, standing_id)
        first, shares = order["ticket"]["side"], ticket["shares"]
        token = f"advisor-fix-{uuid.uuid4().hex[:20]}"
        request = self._check(symbol, ticket, now) | {"client_order_id": token}
        warnings = await self._review_order(now.provider, request)
        self._require_current(now)
        self._hold(
            token,
            "correction",
            now,
            symbol=symbol,
            orders=[(ticket, request)],
            warnings={token: warnings},
            standing_id=standing_id,
            filled=filled,
            previous=order["correction_id"],
        )
        return {
            "confirmation": token,
            "token": token,
            "expires_in": int(CONFIRM_SECONDS),
            "paper": now.account["paper"],
            "account": (now.account.get("number") or now.account["id"])[-6:],
            "summary": describe(request),
            "notional": round(float(request["limit_price"]) * shares, 2),
            "cautions": list(dict.fromkeys(self._cautions(request, now) + warnings)),
            "sellable": now.position["sellable"],
            "correction": {"first_side": first, "filled": filled, "shares": int(shares)},
        }

    async def submit_correction(self, watch: dict[str, Any], standing_id: int, token: str) -> dict[str, Any]:
        """Send the correction the reader confirmed: once, for the order it was shown for."""
        self._accepting()
        held = self._prepared.get(token)
        if held is not None and (held["kind"] != "correction" or held.get("standing_id") != standing_id):
            raise TradingRefused([stale()], status=409)
        return await self._once(
            watch["symbol"], token, "correction", self._carry_out_correction, self._replay
        )

    async def _carry_out_correction(self, symbol: str, held: dict[str, Any]) -> dict[str, Any]:
        _, order = self._correctable(symbol, held["standing_id"])
        ((ticket, request),) = held["orders"]
        # What the first order filled is read once more: the correction is for exactly that.
        if await self._first_fill(held["provider"], order) != held["filled"]:
            raise TradingRefused(
                [wording.say("首单的成交数量在你确认之后有变化，请重新预览纠偏。")], status=409
            )
        self._require_market(held["market_revision"])
        self._accepting()
        if not self._store.bind_correction(order["id"], request["client_order_id"], held["previous"]):
            raise TradingRefused([wording.say("这笔订单已经纠偏过一次，不能再纠偏。")], status=409)
        return await self._place(symbol, ticket, held, request=request)

    async def _send(
        self,
        provider: Broker,
        account: dict[str, Any],
        symbol: str,
        request: dict[str, Any],
    ) -> dict[str, Any]:
        """The one request that places the order, and the record of how it was answered.

        A request that ``replaces`` an order asks for that order's prices to be changed; it is one
        request like any other, known afterwards by its own id.
        """
        with self._writing():
            placed = await self._write_order(provider, account, symbol, request)
        if placed["status"] != "awaiting_approval" and self._shutdown_at is None:
            try:
                await self._research.refresh_portfolio()
            except Exception:
                log.exception(
                    "order %s is placed, but the portfolio refresh failed", request["client_order_id"]
                )
                self._store.log_error(
                    "trade", wording.say("{symbol} 订单已提交，更新本地记录失败", symbol=symbol)
                )
        return placed

    async def _write_order(
        self, provider: Broker, account: dict[str, Any], symbol: str, request: dict[str, Any]
    ) -> dict[str, Any]:
        confirmation, changing = request["client_order_id"], "replaces" in request
        self._dispatching.add(confirmation)
        try:
            if changing:
                sent = {
                    key: request[key]
                    for key in ("limit_price", "stop_price", "client_order_id")
                    if key in request
                }
                order = await provider.replace_order(request["replaces"], sent)  # type: ignore[attr-defined]
            elif "legs" in request:  # an order in listed options
                order = await provider.submit_option_order(request)  # type: ignore[attr-defined]
            else:
                order = await provider.submit_order(request)  # type: ignore[attr-defined]
            if not order.get("id") or not order.get("status") or order["status"] in ("pending", "unknown"):
                raise ValueError(wording.say("券商回执没有明确的订单或审批结果"))
        except Exception as error:
            # A refusal in so many words, or a connection that was never made, placed nothing. Anything
            # else - silence, a broken answer, a fault of our own - leaves the order's fate open.
            not_placed = isinstance(error, SourceError) and (error.refused or error.undelivered)
            self._store.settle_order(confirmation, "rejected" if not_placed else "unknown", detail=str(error))
            self._store.log(
                "trade",
                wording.say("{symbol} 改价未成功提交：{error}", symbol=symbol, error=error)
                if changing
                else wording.say("{symbol} 订单未成功提交：{error}", symbol=symbol, error=error),
                "error",
            )
            if not_placed:
                said = str(error).lower()
                hints = [hint for needle, hint in refusal_hints() if needle in said]
                refused = (
                    wording.say("改价没有提交：{error}", error=error)
                    if changing
                    else wording.say("订单没有提交：{error}", error=error)
                )
                raise TradingRefused([refused, *hints], status=502) from error
            if not isinstance(error, SourceError):  # a fault of our own: leave the trace for whoever looks
                log.exception("order %s: sending it failed in an unexpected way", confirmation)
            raise TradingRefused([no_answer(provider.label)], status=504) from error
        finally:
            self._dispatching.discard(confirmation)
        if order.get("status") == "awaiting_approval":
            try:
                if not self._store.settle_order(
                    confirmation,
                    "awaiting_approval",
                    approval_id=order["id"],
                    detail=approval_wait(),
                ):
                    raise ValueError("Order is no longer pending")
            except Exception as error:
                log.exception("order %s requires approval, but saving the receipt failed", confirmation)
                self._store.log_error("trade", wording.say("{symbol} 订单的审批回执保存失败", symbol=symbol))
                raise TradingRefused([no_answer(provider.label)], status=504) from error
            try:
                self._store.log(
                    "trade",
                    wording.say(
                        "{symbol} 等待 {broker} 审批：{order}",
                        symbol=symbol,
                        broker=provider.label,
                        order=describe(request),
                    ),
                )
            except Exception:
                log.exception("order %s awaits approval, but logging it failed", confirmation)
                self._store.log_error("trade", wording.say("{symbol} 订单的审批状态记录失败", symbol=symbol))
            return {
                "id": order["id"],
                "approval_id": order["id"],
                "status": "awaiting_approval",
                "client_order_id": confirmation,
            }
        if order.get("status") == "rejected":
            rejection = (
                wording.say("{broker} 拒绝了这笔改价", broker=provider.label)
                if changing
                else wording.say("{broker} 拒绝了这笔订单", broker=provider.label)
            )
            detail = str(order.get("detail") or rejection)
            self._store.settle_order(confirmation, "rejected", broker_order_id=order["id"], detail=detail)
            self._store.log(
                "trade",
                wording.say("{symbol} 改价被拒绝：{detail}", symbol=symbol, detail=detail)
                if changing
                else wording.say("{symbol} 订单被拒绝：{detail}", symbol=symbol, detail=detail),
                "warning",
            )
            raise TradingRefused([detail], status=502)
        try:  # the order is placed: nothing that goes wrong from here may be reported as a failure
            self._store.settle_order(confirmation, "submitted", broker_order_id=order["id"])
            self._store.log(
                "trade", _sent_line(provider.label, account["paper"], changing, describe(request))
            )
        except Exception:
            log.exception("order %s is placed, but noting it down failed", confirmation)
            self._store.log_error(
                "trade", wording.say("{symbol} 订单已提交，更新本地记录失败", symbol=symbol)
            )
        return {**order, "client_order_id": confirmation}

    def _replay(self, symbol: str, confirmation: str) -> dict[str, Any]:
        """Answer a repeat of a confirmation from the record of its first use; nothing is sent again."""
        row = self._store.order(confirmation)
        if row is None or row["symbol"] != symbol:
            raise TradingRefused([stale()], status=409)
        if row["status"] == "submitted":
            return {"id": row["broker_order_id"], "client_order_id": confirmation, "status": "accepted"}
        if row["status"] == "awaiting_approval":
            return {
                "id": row["approval_id"],
                "approval_id": row["approval_id"],
                "client_order_id": confirmation,
                "status": "awaiting_approval",
            }
        if row["status"] in ("rejected", "dismissed"):
            raise TradingRefused(
                [wording.say("这笔订单此前没有提交成功：{detail}", detail=row["detail"] or stale())],
                status=409,
            )
        raise TradingRefused([no_answer(self._at)], status=504)

    # --- afterwards -------------------------------------------------------------------

    def _receipt_obstacle(self, row: dict) -> str:
        """Legacy rows lack a broker field. Only tastytrade embeds broker and mode in the
        account id AND searches the original external identifier without a local order."""
        key = row["client_order_id"]
        if row["watch_id"] is not None:
            return wording.say("公告委托请对照原公告和券商回执核实，不能在这里结案。")
        if row["notice"] == "lookup_found":
            return wording.say("原券商查到了订单，请向券商核对成交和剩余委托，保留锁定。")
        if row["status"] != "unknown" or row["notice"] not in (None, "unknown"):
            return wording.say("请在原券商 App 核实审批和订单结果，不能按未送达处理。")
        if not key or not re.fullmatch(r"advisor-auto-[0-9a-f]{20}", key):
            return wording.say("缺少可核实的原客户单号，请向原券商索取回执并核对原始记录。")
        if (
            row["pending_end"] is not None
            or row["correction_id"] is not None
            or key in self._dispatching
            or key in self._looking
            or not self._store.isolated_attempt(row)
        ):
            return wording.say("原单号有冲突或仍在核对，请核对原始记录和券商回执。")
        match = re.fullmatch(r"tastytrade:(sandbox|production):[A-Za-z0-9]{1,40}", row["account_id"])
        if (
            not match
            or row["paper"] != (match[1] == "sandbox")
            or "legs" in row["ticket"]
            or row["step_id"].startswith(OPTION_STEP)
        ):
            return wording.say("旧记录无法核实原券商、模式或查单方式，请向原券商核对订单和审批记录。")
        try:
            created = parse_iso(row["created_at"])
            recent = created <= utcnow() and market_day(created) >= market_day() - timedelta(days=101)
        except (ValueError, OverflowError, AttributeError):
            recent = False
        if not recent:
            return wording.say("无法确认原单在可查时段内，请向原券商索取历史回执。")
        provider = self._research.broker
        if (
            getattr(provider, "name", None) != "tastytrade"
            or hasattr(provider, "find_approval")
            or not self._same_account(row, self._research.account or {})
        ):
            return wording.say("请接回原 tastytrade 账户和原交易模式，向券商核实原单。")
        return ""

    def _missing_receipts(self, symbol: str) -> list[dict]:
        listed = []
        for row in self._store.unpaired_standing(symbol):
            reason = self._receipt_obstacle(row)
            key = row["client_order_id"] or ""
            account = row["account_id"].split(":")[-1]
            listed.append(
                dict(
                    standing_id=row["id"],
                    status=row["status"],
                    created_at=row["created_at"],
                    client_order_id=key if re.fullmatch(r"advisor-auto-[0-9a-f]{20}", key) else None,
                    summary=wording.say(
                        "预授权 #{number} · {mode} · 账户尾号 {suffix} · {order}",
                        number=row["id"],
                        mode=wording.say("模拟盘") if row["paper"] else wording.say("实盘"),
                        suffix=account[-4:] if len(account) > 4 else "—",
                        order=describe_standing(row["ticket"], stop=row["step_id"].startswith("s")),
                    ),
                    reason=reason
                    or wording.say(
                        "请先向原 tastytrade 账户的客服核实未收到原单。仅查无结果或未成交都不能结案。"
                    ),
                    may_confirm=not reason and self.state()["enabled"],
                )
            )
        return listed

    async def confirm_non_delivery(
        self, symbol: str, standing_id: int, key: str, *, verified_with_broker: bool
    ) -> None:
        """A reader's independent verification, never a finding inferred from a search miss."""
        self._require_enabled()
        row = self._store.standing_order(standing_id)
        provider = self._research.broker
        session = self._research.pricing_session
        if (
            verified_with_broker is not True
            or not row
            or row["symbol"] != symbol
            or not key
            or key != row["client_order_id"]
            or provider is None
        ):
            raise TradingRefused([wording.say("请先向原券商核实这笔预授权订单确实未送达。")], 409)

        def check(account: dict) -> None:
            self._require_enabled()
            if issue := self._receipt_obstacle(row):
                raise TradingRefused([issue], 409)
            if (
                provider is not self._research.broker
                or session is not self._research.pricing_session
                or not isinstance(account, dict)
                or not self._same_account(row, account)
            ):
                raise TradingRefused([stale()], 409)

        async with self._turns.setdefault((row["account_id"], symbol), asyncio.Lock()):
            check(self._research.account or {})
            try:
                check(await provider.account())
                found = await provider.find_order(key)
                check(await provider.account())
            except SourceError as error:
                raise TradingRefused(
                    [wording.say("无法完整核对原账户和订单，保留锁定。请稍后再试。")], 502
                ) from error
            detail = (
                wording.say("原券商查到了订单，请向券商核对成交和剩余委托，保留锁定。")
                if found is not None
                else wording.say("你已向原券商核实未收到原单。看板不会补发。")
            )
            if not self._store.record_missing_receipt(row, found=found is not None, detail=detail):
                raise TradingRefused([stale()], 409)
            if found is not None:
                raise TradingRefused([detail], 409)

    async def orders(self, symbol: str, *, fills: bool = True) -> dict[str, Any]:
        """Orders working at the broker for this symbol, those still unaccounted for, and the record:
        what was sent from here, and what the account has bought and sold of the stock."""
        working: list[dict[str, Any]] = []
        option_orders: list[dict[str, Any]] = []
        unsettled: list[dict[str, Any]] = []
        unreadable = False
        provider, account = self._research.broker, self._research.account
        if self._research.account_mode == "live" and account is not None:
            try:
                working = await provider.open_orders(symbol)  # type: ignore[union-attr]
                if hasattr(provider, "open_option_orders"):
                    option_orders = await provider.open_option_orders(symbol)  # type: ignore[union-attr]
            except SourceError as error:
                unreadable = True
                self._store.log(
                    "trade",
                    wording.say("读取 {symbol} 的未成交订单失败：{error}", symbol=symbol, error=error),
                    "warning",
                )
            unsettled = await self._unsettled(symbol, provider, account)
        return {
            "working": working,
            # Orders in the stock's options still at the broker, each in the words its record would use.
            "options": [
                order
                | {
                    "summary": describe_option(
                        {
                            "underlying": symbol,
                            "legs": order["legs"],
                            "qty": f"{order['contracts'] or 0:g}",
                            "limit_price": order["limit_price"] or 0.0,
                        }
                    )
                }
                for order in option_orders
            ],
            "unreadable": unreadable,  # the lists above may be missing orders the broker does hold
            **({"fills": await self._research.fills(symbol)} if fills else {}),
            "unsettled": [
                {
                    "client_order_id": row["client_order_id"],
                    "created_at": row["created_at"],
                    "summary": describe(row["request"]),
                    "sending": row["client_order_id"] in self._dispatching,
                    "status": row["status"],
                }
                for row in unsettled
            ]
            + self._missing_receipts(symbol),
            "history": [
                {
                    "client_order_id": row["client_order_id"],
                    "created_at": row["created_at"],
                    "status": row["status"],
                    "detail": row["detail"],
                    "summary": describe(row["request"]),
                    "paper": bool(row["paper"]),
                }
                for row in self._store.order_history(symbol, RECENT_ORDERS)
            ],
        }

    async def ended(self, client_order_id: str | None = None) -> list[dict[str, Any]]:
        """How the orders sent for orders confirmed in advance ended at the broker, each said once.

        An order sent in the reader's absence is followed until it is over: filled, or cancelled,
        expired or turned down with some of it filled or none. The planner asks, so that a step
        whose order came to nothing does not stay marked as carried out (``Planner.follow``). This
        only reads: the order is looked up by the id it was sent under; nothing is sent, changed or
        cancelled, and an order that cannot be read or is not over is asked after again later.

        ``client_order_id``: the account's stream said something happened to this order, which is
        a reason to look now. The periodic pass checks all ages, including missed approvals and
        unknown submissions. Neither a cached working order nor its absence is a receipt.
        """
        provider, account = self._research.broker, self._research.account or {}
        if provider is None or not account.get("id") or self._research.account_mode != "live":
            return []
        over, moment = [], time.monotonic()
        rows = self._store.sent_standing(client_order_id)
        rows.sort(key=lambda row: self._asked.get(row["client_order_id"], -ASK_AGAIN_SECONDS))
        budget = FOLLOW_BATCH
        for row in rows:
            key = row["client_order_id"]
            if not self._same_account(row, account) or key in self._dispatching or key in self._looking:
                continue
            if not client_order_id and moment - self._asked.get(key, -ASK_AGAIN_SECONDS) < ASK_AGAIN_SECONDS:
                continue
            if not (order := self._store.original_order(row)):
                continue
            if not budget:
                break
            budget -= 1
            self._asked[key] = moment
            found = await self._lookup(order, provider)
            if not found or found.get("status") not in CLOSED:
                continue
            # An unanswered order may have been found and settled by this very lookup.
            row = self._store.standing_order(row["id"])
            if not row or row["status"] != "fired" or row["client_order_id"] != key:
                continue
            filled, wanted = finite(found.get("filled")), finite(found.get("shares"))
            ended = found["status"]
            if (
                filled is None
                or wanted is None
                or not 0 <= filled <= wanted
                or wanted <= 0
                or (ended == "filled" and filled != wanted)
            ):
                continue
            done = filled == wanted
            outcome = "replaced" if ended == "replaced" else "filled" if filled > 0 else "unfilled"
            end = {"standing": row, "outcome": outcome, "ended": ended, "filled": filled, "shares": wanted}
            detail = _end_said(row["detail"], "filled" if done else ended, filled, wanted)
            if not self._store.conclude_standing(end, detail):
                continue
            self._asked.pop(key, None)
            self._store.log(
                "trade",
                wording.say(
                    "{symbol} 按预授权提交的订单有了结果：{detail}", symbol=row["symbol"], detail=detail
                ),
                "info" if done or outcome == "replaced" else "warning",
            )
            over.append(end)
        return over

    async def dismiss(self, symbol: str, client_order_id: str) -> None:
        """The reader checked with the broker and says this order was never placed there.

        Their word is taken only after one more look of our own: an order the broker can show is
        recorded as placed, whatever was clicked.
        """
        self._require_enabled()
        provider, account = self._research.broker, self._research.account or {}
        if self._store.portfolio_child(client_order_id):
            raise TradingRefused([wording.say("分批委托回执未核实，不能按未送达处理。")], 409)
        row = self._store.order(client_order_id)
        waiting = (
            row is not None
            and row["symbol"] == symbol
            and row["status"] in ("pending", "unknown")
            and self._same_account(row, account)
            and client_order_id not in self._dispatching
        )
        if not waiting:
            if (
                row is not None
                and row["symbol"] == symbol
                and row["account_id"] == account.get("id")
                and row["status"] == "awaiting_approval"
            ):
                raise TradingRefused([approval_wait()], status=409)
            raise TradingRefused([wording.say("没有这样一笔等待核对的订单。")], status=404)
        try:
            # The look that goes with the reader's word has to be one in the account the order was
            # sent to. Whose account the keys answer for is asked of the broker, before the look
            # and after it, and not remembered: a miss anywhere else proves nothing at all.
            before = await provider.account()  # type: ignore[union-attr]
            found = await provider.find_order(client_order_id)  # type: ignore[union-attr]
            after = await provider.account()  # type: ignore[union-attr]
        except SourceError as error:
            raise TradingRefused(
                [
                    wording.say(
                        "现在连不上 {broker}，没法替你再核对一次，所以没有标记。请稍后再试：{error}",
                        broker=self._at,
                        error=error,
                    )
                ],
                status=502,
            ) from error
        self._require_provider(provider, account)  # type: ignore[arg-type]
        if not self._same_account(row, before) or not self._same_account(row, after):  # type: ignore[index]
            raise TradingRefused(
                [
                    wording.say(
                        "{broker} 现在答复的不是提交这笔订单的那个账户，没法替你再核对一次，所以没有标记。"
                        "请先在设置里接回那个账户。",
                        broker=self._at,
                    )
                ],
                status=409,
            )
        if found is None:
            if not self._store.settle_order(
                client_order_id,
                "dismissed",
                detail=wording.say("读者已核实券商未收到订单"),
                expected=row["status"],  # type: ignore[index]
            ):
                raise TradingRefused([wording.say("订单状态刚刚更新，请刷新后查看。")], status=409)
            # settle_order also retires the matching standing order in that transaction.
            self._store.log(
                "trade",
                wording.say("{symbol} 一笔结果未知的订单经读者核实，标记为券商未收到", symbol=symbol),
                "warning",
            )
        elif (status := self._record_found(row, found)) != "rejected":  # type: ignore[arg-type]
            if status == "awaiting_approval":
                raise TradingRefused([approval_wait()], status=409)
            if status != "submitted":
                raise TradingRefused([wording.say("券商仍未提供明确的订单状态，请刷新后查看。")], status=409)
            raise TradingRefused(
                [
                    wording.say(
                        "{broker} 上查得到这笔订单（状态：{status}）：它已经提交，已按“已提交”记录。",
                        broker=self._at,
                        status=found.get("status"),
                    )
                ],
                status=409,
            )

    async def cancel(self, order_id: str) -> None:
        self._require_enabled()
        if getattr(self._research.broker, "name", "") == "alpaca":
            try:
                order_id = str(uuid.UUID(order_id))
            except ValueError:
                pass
        if self._store.portfolio_protected_order(order_id):
            raise TradingRefused(
                [wording.say("分批委托仍在核对，请在并行策略中查看，必要时到券商接管。")], 409
            )
        await self._cancel_verified(order_id)

    async def _cancel_verified(self, order_id: str) -> None:
        self._require_enabled()
        with self._writing():
            await self._write_cancel(order_id)

    async def _write_cancel(self, order_id: str) -> None:
        try:
            await self._research.broker.cancel_order(order_id)  # type: ignore[union-attr]
        except SourceError as error:
            if error.refused or error.undelivered:
                raise TradingRefused(
                    [wording.say("撤单没有成功：{error}", error=error)], status=502
                ) from error
            self._store.log(
                "trade",
                wording.say(
                    "订单 {order_id} 的撤单请求没有得到答复：{error}", order_id=order_id, error=error
                ),
                "warning",
            )
            raise TradingRefused(
                [
                    wording.say(
                        "没有收到 {broker} 的答复：撤单可能已经生效，也可能没有。"
                        "请刷新后看这笔订单还在不在。",
                        broker=self._at,
                    )
                ],
                status=504,
            ) from error
        self._store.log("trade", wording.say("已请求撤销订单 {order_id}", order_id=order_id))


def lasting() -> bool:
    """Whether the order sent for the hours around the session stays at the broker till it is
    cancelled (``plan.EXTENDED_TIF``), and is not just good for its day."""
    return TIME_IN_FORCE[EXTENDED_TIF][0] == "gtc"


def _end_said(order: str, ended: str, filled: float, wanted: float) -> str:
    """How an order sent in the reader's absence ended, for its record: the order, then what became of it."""
    part = {"order": order, "filled": f"{filled:g}", "wanted": f"{wanted:g}"}
    if ended == "filled":
        return wording.say("{order}；已全部成交", order=order)
    if ended == "replaced":
        return wording.say("{order}；这张单后来改过价，改价后的订单由你自己跟进", order=order)
    if ended == "expired":
        if filled > 0:
            return wording.say("{order}；只成交了 {filled}/{wanted}，其余到期作废", **part)
        return wording.say("{order}；到期作废，没有成交", order=order)
    if ended == "rejected":
        if filled > 0:
            return wording.say("{order}；只成交了 {filled}/{wanted}，其余被券商拒绝", **part)
        return wording.say("{order}；被券商拒绝，没有成交", order=order)
    if filled > 0:
        return wording.say("{order}；只成交了 {filled}/{wanted}，其余已撤销", **part)
    return wording.say("{order}；已撤销，没有成交", order=order)


def night_cautions(template: dict[str, Any], *, night: bool) -> list[str]:
    """What the reader should know of the night session before they confirm an order for the hours
    around the regular one, at a broker whose extended-hours orders work at night as well.
    ``night``: orders confirmed in advance are sent in the night session too (the reader's switch)."""
    said = [
        wording.say(
            "那张限价单在夜盘（美东时间 20:00 到次日 4:00，周日晚到周五凌晨）也能成交："
            "券商不区分盘前盘后和夜盘，挂着的单全天都可能成交，夜盘成交尤其稀薄。"
        )
    ]
    if not night:
        said.append(
            wording.say(
                "夜盘里到价，看板不会为这条预授权发单（设置里的“夜盘里也执行预授权”没有开启）："
                "等到盘前（4:00）再判断。以后开启那个开关，这条预授权会随之在夜盘执行，不再另行确认。"
            )
        )
    elif template["type"] == "limit":
        said.append(
            wording.say(
                "夜盘里到价时，看板也会为它发出同样的限价单。夜盘不看推送，每分钟读一次夜盘自己的行情"
                "（Blue Ocean 的实时成交和报价）：这一场夜盘里的最新成交越过这条线、买卖报价是 "
                "{minutes} 分钟内更新过的、而且发出的限价单能和它立即成交，才算到价；"
                "券商的时钟还要确认当晚有夜盘。"
                "发单前会重新读一遍再判断，对不上就不发，这条预授权继续有效。",
                minutes=f"{NIGHT_BOOK_SECONDS / 60:g}",
            )
        )
    else:
        said.append(
            wording.say(
                "夜盘里这条线不执行：它到价要按当时的买入报价把持仓全部卖出，夜盘的报价太稀薄。"
                "夜盘里跌破它，要等盘前（4:00）才判断。"
            )
        )
    return said


def early_cautions(template: dict[str, Any], *, overnight: bool = False, night: bool = False) -> list[str]:
    """What the reader should know of an order they confirm for the hours before and after the session
    too (``extended_pct``): what is sent there in place of the order they see, and how it can fail.
    ``overnight``: the broker's extended-hours orders work in the night session as well, which is
    then said too (``night_cautions``, with ``night``)."""
    buying, past = template["side"] == "buy", template["extended_pct"]
    bound = finite(template.get("limit_price")) if template["type"] == "limit" else None
    # The limit sent there never strays from the one confirmed by more than the same margin.
    furthest = cents((bound or 0.0) * (1 + past / 100 if buying else 1 - past / 100))
    terms = {"past": f"{past:g}", "bound": f"{furthest:g}"}
    if buying and bound:
        priced = wording.say(
            "盘前盘后（美东时间 4:00–9:30、16:00–20:00）到价时，发出的是含盘前盘后的限价单："
            "限价取当时的卖出报价（没有报价时取最新成交价）再高 {past}%，最高 {bound}。",
            **terms,
        )
    elif buying:
        priced = wording.say(
            "盘前盘后（美东时间 4:00–9:30、16:00–20:00）到价时，发出的是含盘前盘后的限价单："
            "限价取当时的卖出报价（没有报价时取最新成交价）再高 {past}%。",
            **terms,
        )
    elif bound:
        priced = wording.say(
            "盘前盘后（美东时间 4:00–9:30、16:00–20:00）到价时，发出的是含盘前盘后的限价单："
            "限价取当时的买入报价（没有报价时取最新成交价）再低 {past}%，最低 {bound}。",
            **terms,
        )
    else:
        priced = wording.say(
            "盘前盘后（美东时间 4:00–9:30、16:00–20:00）到价时，发出的是含盘前盘后的限价单："
            "限价取当时的买入报价（没有报价时取最新成交价）再低 {past}%。",
            **terms,
        )
    cautions = [
        priced,
        wording.say(
            "那张限价单撤销前有效：没有成交就一直挂在券商，之后的盘前、盘中、盘后都可能成交，"
            "直到成交或被撤掉，哪怕那时计划已经变了；不想要了，请到看板的挂单里改价或撤掉。"
            "这条预授权发出后就用掉了。"
        )
        if lasting()
        else wording.say(
            "那张限价单当日有效：到美东时间 20:00 还没成交，券商会把它撤掉，这条预授权也就用掉了；"
            "看板会提醒你，并把这一步恢复为等待。"
        ),
    ]
    if buying and template.get("stop_loss"):
        cautions.append(
            wording.say(
                "盘前盘后的订单带不了止损：在那里成交的买入不会随单挂出止损 {stop}，要为止损线另行预授权。",
                stop=f"{template['stop_loss']:g}",
            )
        )
    if not buying and not bound:
        cautions.append(
            wording.say(
                "盘前盘后成交稀薄：价格短暂跌破这条线也会触发卖出；急跌时限价单又可能追不上、卖不出去，"
                "那张卖单就一直挂在它的限价上，价格回到那里才成交。"
                "不想这样，就把“盘前盘后到价”改成“不执行”，它只在常规交易时段按市价卖出。"
            )
            if lasting()
            else wording.say(
                "盘前盘后成交稀薄：价格短暂跌破这条线也会触发卖出；急跌时限价单又可能追不上、卖不出去。"
                "不想这样，就把“盘前盘后到价”改成“不执行”，它只在常规交易时段按市价卖出。"
            )
        )
    if overnight:
        cautions += night_cautions(template, night=night)
    return cautions


def _sent_line(broker: str, paper: bool, changing: bool, order: str) -> str:
    """The activity log's line for an order, or a new price, that the broker has taken."""
    terms = {"broker": broker, "order": order}
    if changing:
        return (
            wording.say("已向 {broker} 模拟盘提交改价：{order}", **terms)
            if paper
            else wording.say("已向 {broker} 实盘提交改价：{order}", **terms)
        )
    return (
        wording.say("已向 {broker} 模拟盘提交订单：{order}", **terms)
        if paper
        else wording.say("已向 {broker} 实盘提交订单：{order}", **terms)
    )


def option_cash(request: dict[str, Any]) -> float:
    """What an option order comes to at its limit, all contracts: negative is paid, positive received."""
    limit = float(request["limit_price"])
    received = limit if len(request["legs"]) == 1 and request["legs"][0]["side"] == "sell" else -limit
    return round(received * LOT * int(request["qty"]), 2)


def describe(request: dict[str, Any]) -> str:
    """The order in one line, as the confirmation dialog and the activity log word it."""
    if "legs" in request:
        return describe_option(request)
    terms = {"symbol": request["symbol"], "qty": request["qty"]}
    size = (
        wording.say("买入 {symbol} {qty} 股", **terms)
        if request["side"] == "buy"
        else wording.say("卖出 {symbol} {qty} 股", **terms)
    )
    # A holding's two exits as one order have no price of their own: the exits are all there is to say.
    paired, kind = request.get("order_class") == "oco", request["type"]
    limit, trigger = request.get("limit_price"), request.get("stop_price")
    if kind == "market":
        price = wording.say("市价")
    elif kind == "limit":
        price = "" if paired else wording.say("限价 {price}", price=limit)
    elif kind == "stop":
        price = wording.say("触发价 {price}", price=trigger)
    else:
        price = wording.say("触发价 {trigger} / 限价 {limit}", trigger=trigger, limit=limit)
    exits = [
        wording.say("止盈 {price}", price=request["take_profit"]["limit_price"])
        if "take_profit" in request
        else "",
        wording.say("止损 {price}", price=request["stop_loss"]["stop_price"])
        if "stop_loss" in request
        else "",
    ]
    exits[-1] += wording.say("（成交一头，另一头撤销）") if paired else ""
    lasts = {"day": wording.say("当日有效"), "gtc": wording.say("撤销前有效")}.get(
        request.get("time_in_force"), ""
    )
    lasts += wording.say("（含盘前盘后）") if request.get("extended_hours") else ""
    changed = wording.say("改价为") if request.get("replaces") else ""  # a working order given another price
    return " ".join(part for part in (changed, size, price, *exits, lasts) if part)


def describe_change(order: dict[str, Any], change: dict[str, Any]) -> str:
    """A change of price in one line: which order, and each price before and after."""
    moved = [
        wording.say("限价从 {was} 改为 {now}", was=f"{order[key]:.2f}", now=change[key])
        if key == "limit_price"
        else wording.say("触发价从 {was} 改为 {now}", was=f"{order[key]:.2f}", now=change[key])
        for key in ("limit_price", "stop_price")
        if key in change and float(change[key]) != order.get(key)
    ]
    terms = {
        "symbol": order["symbol"],
        "shares": f"{order['shares']:g}",
        "moved": wording.say("，").join(moved),
    }
    return (
        wording.say("买入 {symbol} {shares} 股的挂单：{moved}", **terms)
        if order["side"] == "buy"
        else wording.say("卖出 {symbol} {shares} 股的挂单：{moved}", **terms)
    )


# --- kinds of first-hand text an event's outcome may be read off ------------------------------


def beyond_of(checks: Any) -> dict[str, str]:
    """The outcomes of an event that no text of the kind waited for can show (``checks.beyond``:
    the filing "still not filed" is the plain case), each with why, as the reader is told it."""
    named = checks.get("beyond") if isinstance(checks, dict) else None
    return {
        row["outcome"]: str(row.get("why") or "")
        for row in (named if isinstance(named, list) else ())
        if isinstance(row, dict) and isinstance(row.get("outcome"), str)
    }


def checks_problem(checks: Any, outcomes: list[str]) -> str | None:
    """What is wrong with a list of questions a text is to be read by, as far as its shape goes:
    ``{items: [{id, ask, ...}], table: [{when: {item id: answer}, outcome}], beyond: [{outcome,
    why}]}``, at most ``WATCH_ITEMS`` items, every row of the table about items of the list and
    for an outcome of the event. An outcome the text cannot show is named in ``beyond`` with the
    reason and has no row; every other outcome is reached by some row, and at least one is. None
    where nothing is wrong."""
    items = checks.get("items") if isinstance(checks, dict) else None
    table_rows = checks.get("table") if isinstance(checks, dict) else None
    if not isinstance(items, list) or not isinstance(table_rows, list) or not 1 <= len(items) <= WATCH_ITEMS:
        return wording.say("核对清单的格式不对，请重新生成。")
    ids = [item.get("id") if isinstance(item, dict) else None for item in items]
    asked = all(isinstance(item, dict) and str(item.get("ask") or "").strip() for item in items)
    if not asked or len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
        return wording.say("核对清单的格式不对，请重新生成。")
    named = checks.get("beyond", [])
    beyond = beyond_of(checks)
    if (
        not isinstance(named, list)
        or len(beyond) != len(named)
        or set(beyond) - set(outcomes)
        or not all(why.strip() for why in beyond.values())
    ):
        return wording.say("核对清单里“原文无法判定的走向”与这件事的走向对不上，请重新生成。")
    within = [key for key in outcomes if key not in beyond]
    reached = set()
    for row in table_rows:
        when = row.get("when") if isinstance(row, dict) else None
        sound = isinstance(when, dict) and when and set(when) <= set(ids)
        if (
            not sound
            or any(answer not in ANSWERS for answer in when.values())
            or row.get("outcome") not in within
        ):
            return wording.say("核对清单的判定表与这件事的走向对不上，请重新生成。")
        reached.add(row["outcome"])
    if not within or reached != set(within):
        return wording.say("核对清单的判定表到不了这件事里原文能判定的每一种走向，请重新生成。")
    return None


def checked_outcome(checks: Any, evidence: list[Any], *, judge: str = "jev") -> str:
    """The outcome a list's own table comes to on the answers given, or ``unknown``: no answer
    is taken for an item that is not on the list, every item has to be answered once, an answer
    a rule gave for want of any passage has to be the one the list names for that (``absent``),
    one a model gave has to come with the passage it was asked about, and one given because
    nothing new was written (``baseline``) holds for an item that asks after something new, says
    "no", and names the text the list was signed against (``checks.baseline.doc_id``). The first row of the
    table whose every condition holds says the outcome."""
    items = {item["id"]: item for item in (checks or {}).get("items") or ()}
    answers: dict[str, str] = {}
    for given in evidence:
        if not isinstance(given, dict) or given.get("id") not in items or given["id"] in answers:
            return "unknown"
        answer, by, quote = given.get("answer"), given.get("by"), given.get("quote")
        if answer not in ANSWERS or judge not in SOURCE_JUDGES or by not in ("rule", judge, "baseline"):
            return "unknown"
        if by == "baseline":
            # Nothing new was written: the passages are, sentence for sentence, those of the text
            # the list was signed against. Only an item that asks after something new may be
            # answered so, only with "no", and only against that very text.
            signed = (checks or {}).get("baseline")
            against = signed.get("doc_id") if isinstance(signed, dict) else None
            item = items[given["id"]]
            if item.get("new_only") is not True or answer != "no" or not against:
                return "unknown"
            if given.get("baseline_doc_id") != against:
                return "unknown"
        if by == "rule" and answer != items[given["id"]].get("absent"):
            return "unknown"
        if (
            by == "model"
            and answer in ("yes", "no")
            and not (
                isinstance(quote, str)
                and len(quote.strip()) >= 12
                and isinstance(given.get("quotes"), list)
                and any(
                    isinstance(block, str) and quote in " ".join(block.split()) for block in given["quotes"]
                )
            )
        ):
            return "unknown"
        if by == "jev" and not (isinstance(quote, str) and quote.strip()):
            return "unknown"
        answers[given["id"]] = answer
    if set(answers) != set(items):
        return "unknown"
    for row in (checks or {}).get("table") or ():
        if all(answers.get(item) == wanted for item, wanted in row["when"].items()):
            return row["outcome"]
    return "unknown"


def _sec_spec(watch: dict[str, Any], spec: Any) -> tuple[dict[str, Any], list[str]]:
    """An SEC filing as it is waited for: the company by the CIK the watched stock is on file
    with - never by one a model or a page named - the form, the fiscal period, the last day it
    is timely."""
    try:
        company = int(spec["cik"]) if spec.get("cik") is not None else int(watch.get("cik") or 0)
        named = {"cik": company, "form": spec["form"], "period": spec["period"], "due": spec["due"]}
        date.fromisoformat(named["period"]), date.fromisoformat(named["due"])
        if company <= 0 or company != int(watch.get("cik") or 0):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}, [wording.say("公告的公司编号（CIK）、财期或截止日不正确。")]
    if named["form"] not in SEC_FORMS:
        return {}, [wording.say("SEC 定期报告目前只支持 10-Q 和 10-K。")]
    return named, []


def _sec_receipt(row: dict[str, Any], receipt: dict[str, Any], *, decided: bool) -> str | None:
    """What a finding about an SEC filing has to say of the filing: the accession it goes by, the
    company, form and period waited for and, where it names an outcome, the text's place under
    that filing's own directory at sec.gov and the day it was filed, no later than the day
    confirmed."""
    spec, said, doc, url = row["spec"], receipt.get("spec"), receipt["doc_id"], receipt.get("url")
    if not ACCESSION.fullmatch(doc):
        return wording.say("公告的受理编号不对")
    try:
        same = isinstance(said, dict) and (int(said.get("cik")), said.get("form"), said.get("period")) == (  # type: ignore[arg-type]
            spec["cik"],
            spec["form"],
            spec["period"],
        )
    except (TypeError, ValueError):
        same = False
    if not same:
        return wording.say("不是所等的那家公司那一期的那种公告")
    if not decided:
        return None
    home = f"https://www.sec.gov/Archives/edgar/data/{spec['cik']}/{doc.replace('-', '')}/"
    if not isinstance(url, str) or not url.startswith(home) or not re.fullmatch(r"[\w.-]+", url[len(home) :]):
        return wording.say("原文不在 sec.gov 上这份公告的目录里")
    try:
        late = date.fromisoformat(receipt.get("filed_on")) > date.fromisoformat(spec["due"])  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return wording.say("公告没有申报日期")
    return wording.say("公告晚于你确认的截止日") if late else None


def _sec_said(spec: dict[str, Any]) -> str:
    return wording.say(
        "sec.gov 上 CIK {cik}、财期 {period} 的 {form} 原文",
        cik=spec["cik"],
        period=spec["period"],
        form=spec["form"],
    )


def _event_spec(watch, spec):
    try:
        cik = int(watch.get("cik") or 0)
        issuer = spec["issuer"]
        if (
            cik < 1
            or cik != spec["cik"]
            or not isinstance(issuer, str)
            or not issuer.strip()
            or spec["form"] not in EVENT_FORMS
            or spec.get("period")
            or not day(spec["due"])
            or day(spec["due"]) < market_day()
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {}, [wording.say("无法核实临时公告的发行人、文件类型或监测截止日。")]
    return {"cik": cik, "issuer": issuer, "form": spec["form"], "period": "", "due": spec["due"]}, []


def _event_receipt(row, receipt, *, decided):
    spec, doc = row["spec"], receipt["doc_id"]
    stamp = clock_at(receipt.get("published_at"))
    seen = clock_at(receipt.get("detected_at"))
    filed = day(receipt.get("filed_on"))
    form = receipt.get("form")
    if spec["form"] == WIRE_FORM and (
        form != "8-K" or not seen or not wire_matches(row, receipt.get("wire"), seen)
    ):
        return wording.say("没有可核实的同股 RTPR 提醒。")
    if (
        receipt.get("spec") != spec
        or form not in spec["form"].split("+")
        or not stamp
        or not seen
        or not 0 <= (seen - stamp).total_seconds() <= MAX_AGE
        or seen > utcnow() + timedelta(seconds=5)
        or not filed
        or filed > day(spec["due"])
        or market_day(stamp) > day(spec["due"])
    ):
        return wording.say("公告类型、主体或发布时间与预授权不符。")
    try:
        if form == "8-K":
            url = Sec.primary_url(str(spec["cik"]), doc, receipt["url"].rsplit("/", 1)[-1])
            report = day(receipt.get("report_date"))
            if not report or report > filed or not receipt.get("items"):
                raise ValueError
        else:
            url = litigation_url(doc)
            if market_day(stamp) != filed:
                raise ValueError
        if url != receipt["url"]:
            raise ValueError
    except (KeyError, AttributeError, ValueError, TypeError):
        return wording.say("无法核实公告编号、日期或 SEC 原文地址。")
    other = row.get("review") or row.get("fast")
    if other and any(
        other.get(k) != receipt.get(k)
        for k in (
            "doc_id",
            "form",
            "url",
            "published_at",
            "filed_on",
            "report_date",
            "items",
            "sha256",
            "wire",
        )
    ):
        return wording.say("初判和独立复核对应的公告不同。")
    return None


def _event_said(spec):
    source = {
        "8-K": wording.say("公司 8-K 临时报告正文"),
        WIRE_FORM: wording.say("RTPR 同股提醒和公司 8-K 正文，缺一不可"),
        "SEC-LR": wording.say("列明公司为被告的 SEC 民事诉讼公告"),
        "8-K+SEC-LR": wording.say("公司 8-K 临时报告正文或列明公司为被告的 SEC 民事诉讼公告"),
    }[spec["form"]]
    return wording.say(
        "{issuer}（CIK {cik}）的{source}", issuer=spec["issuer"], cik=spec["cik"], source=source
    )


def _headline_spec(watch: dict[str, Any], spec: Any) -> tuple[dict[str, Any], list[str]]:
    """A press-release headline as it is waited for: for the watched stock itself - never one a
    page or a model named - under the names the reader signs for the company, until the day
    confirmed."""
    try:
        names = headline_names(spec["names"])
        symbol = watch["symbol"]
        if (
            spec["form"] != HEADLINE_FORM
            or spec.get("period")
            or spec.get("symbol") not in (None, symbol)
            or not day(spec["due"])
            or day(spec["due"]) < market_day()
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}, [wording.say("无法核实新闻稿标题的股票、公司名称或监测截止日。")]
    return {"symbol": symbol, "form": HEADLINE_FORM, "period": "", "due": spec["due"], "names": names}, []


def _headline_receipt(row: dict[str, Any], receipt: dict[str, Any], *, decided: bool) -> str | None:
    """What a finding about a pushed headline has to say of it: the release it goes by, the stock
    and names waited for, when it was published, received and found - in that order, give or take
    the few seconds two clocks may differ by, and within ``MAX_AGE`` - and, where it names an
    outcome, the headline itself: one the rules let be read, whose digest is the one given, and
    which every sentence the finding rests on is taken from."""
    spec, doc = row["spec"], receipt["doc_id"]
    stamp, got = clock_at(receipt.get("published_at")), clock_at(receipt.get("received_at"))
    seen, filed = clock_at(receipt.get("detected_at")), day(receipt.get("filed_on"))
    if (
        receipt.get("spec") != spec
        or receipt.get("form") != HEADLINE_FORM
        or not re.fullmatch(r"rtpr:[0-9a-f]{64}", doc)
        or not stamp
        or not got
        or not seen
        or not stamp - timedelta(seconds=5) <= got <= seen
        or not 0 <= (seen - stamp).total_seconds() <= MAX_AGE
        or seen > utcnow() + timedelta(seconds=5)
        or filed != market_day(stamp)
        or filed > day(spec["due"])
    ):
        return wording.say("新闻稿标题的股票、发布时间或接收时间与预授权不符。")
    other = row.get("review") or row.get("fast")
    if other and any(
        other.get(k) != receipt.get(k)
        for k in ("doc_id", "form", "published_at", "received_at", "filed_on", "sha256", "headline")
    ):
        return wording.say("初判和独立复核对应的公告不同。")
    if not decided:
        return None
    headline = receipt.get("headline")
    if (
        not isinstance(headline, str)
        or headline_problem(headline, spec["names"])
        or hashlib.sha256(headline.encode()).hexdigest() != receipt.get("sha256")
    ):
        return wording.say("结论对应的不是规则放行的那条标题。")
    for item in receipt.get("evidence") or ():
        cited = item if isinstance(item, dict) else {}
        quotes = [cited.get("quote"), *(cited.get("quotes") if isinstance(cited.get("quotes"), list) else [])]
        if any(quote and (not isinstance(quote, str) or quote not in headline) for quote in quotes):
            return wording.say("结论引用的不是这条标题的原文。")
    return None


def _headline_said(spec: dict[str, Any]) -> str:
    return wording.say(
        "RTPR 推送的 {symbol} 新闻稿标题（须出现公司名称：{names}）",
        symbol=spec["symbol"],
        names=wording.say("、").join(spec["names"]),
    )


class WatchSource(NamedTuple):
    """One kind of first-hand text: how a text of it is named, what a finding has to say of the
    text, and how the reader is told which text it is. Another kind is another entry below."""

    spec: Callable[[dict[str, Any], Any], tuple[dict[str, Any], list[str]]]
    receipt: Callable[..., str | None]
    said: Callable[[dict[str, Any]], str]


WATCH_SOURCES = {
    BUNDLE: WatchSource(event_bundles.spec_check, event_bundles.receipt_check, event_bundles.named),
    "sec_filing": WatchSource(_sec_spec, _sec_receipt, _sec_said),
    "sec_event": WatchSource(_event_spec, _event_receipt, _event_said),
    HEADLINE_SOURCE: WatchSource(_headline_spec, _headline_receipt, _headline_said),
}
