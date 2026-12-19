"""What Alpaca pushes instead of being asked: prices, market news, and order updates.

``TradeStream`` listens to the market-data stream and folds the trades into one batch of latest
prices a second. Asking for prices over and over spends the account's request allowance and is
still minutes behind; the stream costs nothing per price and is never behind. Beside the prices,
each batch carries the bars of the minutes the trades fell in - built here by the broker's own
rules (``barrules``), so a chart's newest bar moves as it trades - and the minute and daily bars
the broker itself sent over the same connection, which settle those minutes. ``OrderStream``
listens to the account: a fill, a cancellation or a changed order is heard the moment it happens,
so the picture of the account is fetched then, and not minutes later.

Most subscriptions allow one market-data connection per account, so when another program holds it
we say so and ask again a couple of minutes later: we never fight for it. Keys a stream rejects, or
a feed the subscription does not include, are reported and left alone until something changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .. import wording
from ..util import MARKET_TZ, parse_iso
from .barrules import fold, rule

log = logging.getLogger("advisor")
news_wire_log = logging.Logger("advisor.alpaca.news.wire")
news_wire_log.addHandler(logging.NullHandler())  # WebSocket debug output can contain the auth frame.
STREAM_URL = "wss://stream.data.alpaca.markets/v2/{feed}"
NEWS_URL = "wss://stream.data.alpaca.markets/v1beta1/news"
ACCOUNT_URL = {
    True: "wss://paper-api.alpaca.markets/stream",
    False: "wss://api.alpaca.markets/stream",
}  # by "paper"
QUIET_SECONDS = 20.0  # an account with nothing happening still reports in this often
PACE_SECONDS = 1.0  # trades arrive faster than anyone can read: the latest of each symbol, once a second
RETRY_SECONDS = (2.0, 5.0, 15.0, 30.0, 60.0)  # waits between attempts after a dropped connection
BUSY_SECONDS = 120.0  # between attempts while somebody else holds the account's one connection
REFUSED_SECONDS = 600.0  # after an answer that will not change by itself
IDLE_SECONDS = 5.0  # between looks at an empty list of symbols
ANSWER_SECONDS = 15.0  # how long the server may take to greet us or to accept the keys
FREE_SYMBOLS = 30  # what a subscription with a symbol limit allows
# Conditions that make a trade a report about some other moment or some other price: average-price,
# cash, next-day and seller's-option trades, late and out-of-sequence prints, official opens and
# closes, derivatively priced and contingent trades. They never set the last price. An odd lot ("I")
# is a trade of fewer shares at the price of its moment, and it counts: before the open and after the
# close most of what a thin stock trades is odd lots, and without them the push heard next to nothing.
NOT_THE_PRICE = frozenset("BCGHMNPQRUVWZ479")

Batch = dict[str, tuple[float, str]]  # symbol -> (price, when it traded)
# The broker's bars come on channels of their own: the minute just over, a minute a late trade
# changed (half a minute on), and the day so far (every minute once the market is open).
BAR_CHANNELS = ("bars", "updatedBars", "dailyBars")
BUILT_MINUTES = 5  # minutes of each symbol a connection keeps building: a late print still lands in its own
# What the server answers a request it did not take with: a bad request, over the symbol limit, not in
# the subscription, not a channel of this feed. Any other error is about the connection, and ends it.
REQUEST_ERRORS = frozenset({400, 405, 409, 410})


def _bar_request(action: str, symbols: list[str]) -> str:
    """Ask for, or give up, the broker's bars of ``symbols`` on every bar channel at once."""
    return json.dumps({"action": action, **dict.fromkeys(BAR_CHANNELS, symbols)})


def minute_of(stamp: Any) -> int | None:
    """The minute (epoch seconds) a time the stream gave falls in; None when it is not a time."""
    try:
        return int(parse_iso(str(stamp)).timestamp()) // 60 * 60
    except ValueError:
        return None


class Pushed(dict):
    """One batch of the stream: the latest price of each symbol that traded (a ``Batch``, and what
    the plans are judged by, with its own rules), and beside it the bars of the moment.

    ``built`` is, by symbol, each minute the batch's trades fell in as built from every trade of it
    heard so far - the whole minute, not what changed, so a batch that goes missing costs nothing
    the next one does not bring back. ``final`` is the minute bars the broker sent (after the minute,
    and again when a late trade changed one), ``daily`` the day's bar the broker sent with the
    minute it came in, ``since`` the moment from which every trade of a symbol has been heard (0
    when it no longer is), and ``amended`` the minutes a trade was corrected or cancelled in.
    """

    def __init__(self, prices: Batch | None = None) -> None:
        super().__init__(prices or {})
        self.built: dict[str, dict[int, list[Any]]] = {}
        # A minute spanning a reconnect also has a reading from just this connection.
        self.resumed: dict[tuple[str, int], list[Any]] = {}
        self.final: dict[str, dict[int, list[Any]]] = {}
        self.daily: dict[str, list[Any]] = {}
        self.since: dict[str, float] = {}
        self.amended: dict[str, set[int]] = {}


class _Heard:
    """What one connection has heard and not yet handed on. The minutes being built outlive the
    connection (``minutes``): one that drops and is made again carries on the minute it was in, and
    only the trades of the moments between the two are missing from it."""

    def __init__(self, minutes: dict[str, dict[int, list[Any]]] | None = None) -> None:
        self.latest: Batch = {}
        self.subscribed: set[str] = set()  # trades, as the server last listed them
        self.with_bars: set[str] = set()  # the symbols the broker sends minute bars of
        self.answers = 0  # how many times the server listed what it sends: once for each request it took
        self.errors: list[dict[str, Any]] = []
        self._minutes: dict[str, dict[int, list[Any]]] = {} if minutes is None else minutes
        self._resumed: dict[tuple[str, int], list[Any] | None] = {
            (symbol, minute): None for symbol, bars in self._minutes.items() for minute in bars
        }
        self._touched: dict[str, set[int]] = {}
        self._final: dict[str, dict[int, list[Any]]] = {}
        self._daily: dict[str, list[Any]] = {}
        self._since: dict[str, float] = {}
        self._amended: dict[str, set[int]] = {}

    def trade(self, message: dict[str, Any]) -> None:
        symbol, conditions = message["S"], message.get("c") or ()
        price = float(message["p"])
        if not NOT_THE_PRICE.intersection(conditions):
            self.latest[symbol] = (price, str(message["t"]))
        minute = minute_of(message.get("t"))
        if minute is None:
            return
        minutes = self._minutes.setdefault(symbol, {})
        newest = max(minutes, default=minute)
        if minute < newest - BUILT_MINUTES * 60:
            return  # too late for a minute no longer built here: the broker's updated bar carries it
        size = float(message.get("s") or 0)
        effects = rule(conditions, message.get("z"))
        minutes[minute] = fold(minutes.get(minute), price, size, effects)
        key = (symbol, minute)
        if key in self._resumed:
            self._resumed[key] = fold(self._resumed[key], price, size, effects)
        self._touched.setdefault(symbol, set()).add(minute)
        if minute > newest:
            for old in [kept for kept in minutes if kept < minute - BUILT_MINUTES * 60]:
                del minutes[old]
                self._resumed.pop((symbol, old), None)

    def bar(self, message: dict[str, Any]) -> None:
        minute = minute_of(message.get("t"))
        if minute is not None:
            self._final.setdefault(message["S"], {})[minute] = [
                float(message["o"]),
                float(message["h"]),
                float(message["l"]),
                float(message["c"]),
                float(message["v"]),
            ]

    def daily_bar(self, message: dict[str, Any]) -> None:
        try:
            day = parse_iso(str(message["t"])).astimezone(MARKET_TZ).date().isoformat()
        except ValueError:
            return
        bar = [float(message[field]) for field in ("o", "h", "l", "c", "v")]
        self._daily[message["S"]] = [day, *bar, int(time.time()) // 60 * 60]

    def amend(self, message: dict[str, Any]) -> None:
        minute = minute_of(message.get("t"))
        if minute is not None and message.get("S"):
            self._amended.setdefault(message["S"], set()).add(minute)

    def subscription(self, message: dict[str, Any]) -> None:
        listed = set(message.get("trades") or ())
        now = time.time()
        for symbol in listed - self.subscribed:
            self._since[symbol] = now
        for symbol in self.subscribed - listed:
            self._since[symbol] = 0.0
            for minute in self._minutes.get(symbol, {}):
                self._resumed[symbol, minute] = None
        self.subscribed = listed
        self.with_bars = set(message.get("bars") or ())
        self.answers += 1

    def take(self) -> Pushed:
        """Everything heard since the last batch, as one; the minutes are copied whole."""
        batch = Pushed(self.latest)
        batch.built = {}
        for symbol, minutes in self._touched.items():
            building = self._minutes.get(symbol, {})
            # A minute touched and then dropped for a newer one (a late print in the same second)
            # is not handed on.
            if kept := {minute: list(building[minute]) for minute in minutes if minute in building}:
                batch.built[symbol] = kept
                for minute in kept:
                    if (resumed := self._resumed.get((symbol, minute))) is not None:
                        batch.resumed[symbol, minute] = list(resumed)
        batch.final, batch.daily, batch.since, batch.amended = (
            self._final,
            self._daily,
            self._since,
            self._amended,
        )
        self.latest, self._touched, self._final, self._daily, self._since, self._amended = (
            {},
            {},
            {},
            {},
            {},
            {},
        )
        return batch


class Refused(Exception):
    """The stream answered with an error; ``code`` is Alpaca's."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code


class Stream:
    """A connection that is made again whenever it drops, and that says how it is doing."""

    name = "推送"

    def __init__(
        self,
        key_id: str,
        secret_key: str,
        *,
        opener: Any = connect,
        pause: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._credentials = {"action": "auth", "key": key_id, "secret": secret_key}
        self._open, self._pause = opener, pause
        self.on_failure: Callable[[str], None] | None = None
        self._last_failure = ""
        # What the dashboard says about the stream: off, connecting, live, busy, refused or down.
        self.status: dict[str, Any] = {"state": "off", "detail": "", "feed": "", "symbols": 0, "since": 0.0}

    def say(self, state: str, detail: str = "", **more: Any) -> None:
        if state != self.status["state"]:
            more["since"] = time.time()
            log.info("%s: %s %s", self.name, state, detail or more.get("feed", ""))
        self.status.update(state=state, detail=detail, **more)
        if state in ("down", "refused") and detail != self._last_failure:
            self._last_failure = detail
            if self.on_failure is not None:
                self.on_failure(detail)
        elif state in ("live", "off"):
            self._last_failure = ""

    def _refusal(self, refusal: Refused) -> tuple[str, str, float]:
        """What a refusal means for the state shown, in the reader's words, and how long to wait."""
        code = refusal.code
        if code == 406:
            busy = wording.say(
                "这个 Alpaca 账户的行情推送连接正被别的程序占用（每个账户只允许一个）；它断开后这里会自动接上"
            )
            return "busy", busy, BUSY_SECONDS
        if code in (401, 402):
            return "refused", wording.say("Alpaca 的行情推送没有接受密钥"), REFUSED_SECONDS
        if code == 409:
            return "refused", wording.say("这个 Alpaca 账户的行情套餐不包含这一路实时推送"), REFUSED_SECONDS
        said = wording.say("Alpaca {name}：{refusal}", name=wording.say(self.name), refusal=refusal)
        return "refused", said, REFUSED_SECONDS

    async def _forever(
        self,
        url: str,
        session: Callable[[Any], AsyncGenerator[Any]],
        wanted: Callable[[], bool] = lambda: True,
    ) -> AsyncGenerator[Any]:
        """Whatever ``session`` yields over one connection after another, without end."""
        attempt = 0
        while True:
            if not wanted():
                self.say("off", symbols=0)
                await self._pause(IDLE_SECONDS)
                continue
            wait = None
            if self.status["state"] in ("off", "live"):
                self.say("connecting")
            try:
                async with (
                    self._open(url, open_timeout=ANSWER_SECONDS) as socket,
                    contextlib.aclosing(session(socket)) as events,
                ):
                    async for item in events:
                        attempt = 0
                        yield item
                self.say("down", wording.say("{name}的连接断开了，正在重连", name=wording.say(self.name)))
            except Refused as refusal:
                state, detail, wait = self._refusal(refusal)
                self.say(state, detail)
            except (OSError, WebSocketException, TimeoutError, ValueError) as error:
                cut_off = wording.say(
                    "{name}连不上（{kind}），正在重试", name=wording.say(self.name), kind=type(error).__name__
                )
                self.say("down", cut_off)
            if wait is None:
                wait = RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)]
            attempt += 1
            await self._pause(wait)


class NewsStream(Stream):
    """The market-data news channel. Each subscription change waits for a full server ACK."""

    name = "新闻推送"

    def __init__(self, key_id: str, secret_key: str, *, pace: float = PACE_SECONDS, **wiring: Any) -> None:
        wiring.setdefault("opener", self._connect)
        super().__init__(key_id, secret_key, **wiring)
        self._pace = pace
        self.status["subscribed"] = []

    @staticmethod
    def _connect(url: str, **options: Any) -> Any:
        return connect(url, logger=news_wire_log, **options)

    async def events(
        self,
        following: Callable[[], Iterable[str]],
        *,
        on_subscribed: Callable[[list[str]], None] | None = None,
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        """Read news and notify once per connection after the first nonempty subscription ACK."""

        def wanted() -> set[str]:
            # Even a stray wildcard in the watchlist must never subscribe to all news.
            return {symbol for symbol in following() if symbol and symbol != "*"}

        try:
            async with contextlib.aclosing(
                self._forever(
                    NEWS_URL,
                    lambda socket: self._session(socket, wanted, on_subscribed),
                    lambda: bool(wanted()),
                )
            ) as batches:
                async for batch in batches:
                    yield batch
        finally:
            self.say("off", subscribed=[])

    def _refusal(self, refusal: Refused) -> tuple[str, str, float]:
        code = refusal.code
        if code == 406:
            return "busy", wording.say("Alpaca 的新闻推送连接已达该账户的上限"), BUSY_SECONDS
        if code in (401, 402):
            return "refused", wording.say("Alpaca 的新闻推送没有接受密钥"), REFUSED_SECONDS
        if code == 405:
            return "refused", wording.say("Alpaca 的新闻推送标的数量超过该账户的上限（405）"), REFUSED_SECONDS
        if code == 409:
            return "refused", wording.say("Alpaca 的行情套餐不包含实时新闻推送"), REFUSED_SECONDS
        if code in (404, 407, 500):
            return (
                "down",
                wording.say("Alpaca 的新闻推送断开了（{code}），正在重试", code=code),
                RETRY_SECONDS[0],
            )
        return "refused", wording.say("Alpaca 拒绝新闻推送请求（{code}）", code=code), REFUSED_SECONDS

    @staticmethod
    async def _receive(socket: Any) -> list[dict[str, Any]]:
        messages = json.loads(await socket.recv())
        if not isinstance(messages, list) or any(not isinstance(message, dict) for message in messages):
            raise ValueError("Invalid Alpaca news frame")
        for message in messages:
            if message.get("T") == "error":
                code = message.get("code")
                # Provider-supplied text may include parts of the original request.
                raise Refused(code if type(code) is int else 0, "")
        return messages

    async def _greeted(self, socket: Any, expected: str) -> None:
        async with asyncio.timeout(ANSWER_SECONDS):
            while True:
                if any(
                    msg.get("T") == "success" and msg.get("msg") == expected
                    for msg in await self._receive(socket)
                ):
                    return

    async def _session(
        self,
        socket: Any,
        wanted: Callable[[], set[str]],
        on_subscribed: Callable[[list[str]], None] | None,
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        await self._greeted(socket, "connected")
        await socket.send(json.dumps(self._credentials))
        await self._greeted(socket, "authenticated")
        subscribed: set[str] = set()
        notify = on_subscribed
        expected: set[str] | None = None
        deadline = 0.0
        clock = asyncio.get_running_loop()
        try:
            while True:
                target = wanted()
                if expected is None:
                    if drop := subscribed - target:
                        await socket.send(json.dumps({"action": "unsubscribe", "news": sorted(drop)}))
                        expected = subscribed - drop
                    elif add := target - subscribed:
                        if not subscribed:
                            self.say("connecting")
                        await socket.send(json.dumps({"action": "subscribe", "news": sorted(add)}))
                        expected = subscribed | add
                    else:
                        self.say("live" if subscribed else "off")
                    deadline = clock.time() + ANSWER_SECONDS
                elif clock.time() >= deadline:
                    raise TimeoutError("Alpaca news subscription confirmation")

                try:
                    timeout = self._pace if expected is None else min(self._pace, deadline - clock.time())
                    async with asyncio.timeout(timeout):
                        messages = await self._receive(socket)
                except TimeoutError:
                    # The connection handles WebSocket ping/pong. Check for watchlist changes
                    # even when Alpaca has no articles or acknowledgements to send.
                    continue
                batch = []
                for message in messages:
                    if message.get("T") == "subscription":
                        symbols = message.get("news")
                        if not isinstance(symbols, list) or any(not isinstance(s, str) for s in symbols):
                            raise ValueError("Invalid Alpaca news subscription confirmation")
                        before = subscribed
                        subscribed = set(symbols)
                        if "*" in subscribed or (expected is not None and subscribed != expected):
                            raise ValueError("Unexpected Alpaca news subscription confirmation")
                        if subscribed != before:
                            log.info("%s: Alpaca 确认订阅 %d 只标的", self.name, len(subscribed))
                        expected = None
                        confirmed_symbols = sorted(subscribed)
                        self.say("live" if subscribed else "off", subscribed=confirmed_symbols)
                        if confirmed_symbols and notify is not None:
                            notify(confirmed_symbols.copy())
                            notify = None
                    elif message.get("T") == "n" and isinstance(symbols := message.get("symbols"), list):
                        confirmed = [
                            symbol for symbol in symbols if isinstance(symbol, str) and symbol in subscribed
                        ]
                        if confirmed:
                            batch.append({**message, "symbols": confirmed})
                if batch:
                    yield batch
        finally:
            self.status["subscribed"] = []


class OrderStream(Stream):
    """Alpaca's account stream: one message for each thing that happens to an order."""

    name = "账户推送"

    async def events(self, paper: bool) -> AsyncIterator[dict[str, Any]]:
        """Each order event as the broker reports it, without end; ``{}`` when a while passed with none.

        The empty ones let whoever is listening notice that the keys were changed under a quiet account.
        """
        async for event in self._forever(ACCOUNT_URL[paper], self._session):
            yield event

    async def _session(self, socket: Any) -> AsyncGenerator[dict[str, Any]]:
        await socket.send(json.dumps(self._credentials))
        answer = json.loads(await asyncio.wait_for(socket.recv(), ANSWER_SECONDS))
        if (answer.get("data") or {}).get("status") != "authorized":
            raise Refused(402, "unauthorized")
        await socket.send(json.dumps({"action": "listen", "data": {"streams": ["trade_updates"]}}))
        self.say("live")
        while True:
            try:
                message = json.loads(await asyncio.wait_for(socket.recv(), QUIET_SECONDS))
            except TimeoutError:
                yield {}
                continue
            if message.get("stream") == "trade_updates":
                yield message.get("data") or {}


class TradeStream(Stream):
    """Alpaca's market-data stream: the trades of the followed symbols, and the broker's bars of them."""

    name = "行情推送"

    def __init__(self, key_id: str, secret_key: str, *, pace: float = PACE_SECONDS, **wiring: Any) -> None:
        super().__init__(key_id, secret_key, **wiring)
        self._pace = pace
        # Whether to ask for the broker's bars beside the trades. A subscription that will not send
        # them, or has no room for them beside the prices, is left with the trades alone, as before.
        self._bars_wanted = True
        self._minutes: dict[str, dict[int, list[Any]]] = {}  # being built, from one connection to the next

    async def batches(self, feed: str, following: Callable[[], Iterable[str]]) -> AsyncIterator[Pushed]:
        """The latest price of each followed symbol that traded, once a second, without end; each
        batch carries the bars of the moment beside the prices (``Pushed``).

        A second in which nothing traded yields an empty batch, so whoever is listening can tell a
        quiet market from a stream that has stopped. The connection is re-made whenever it drops.
        """
        self.status["feed"] = feed
        url, watching = STREAM_URL.format(feed=feed), lambda: bool(list(following()))
        async for batch in self._forever(
            url, lambda socket: self._session(socket, feed, following), watching
        ):
            yield batch

    async def _greeted(self, socket: Any, expected: str) -> None:
        """Wait for the server to say ``expected``; an error in its place is a refusal."""
        while True:
            for message in json.loads(await asyncio.wait_for(socket.recv(), ANSWER_SECONDS)):
                if message.get("T") == "error":
                    raise Refused(int(message.get("code") or 0), str(message.get("msg") or ""))
                if message.get("T") == "success" and message.get("msg") == expected:
                    return

    async def _session(
        self, socket: Any, feed: str, following: Callable[[], Iterable[str]]
    ) -> AsyncGenerator[Pushed]:
        """One connection: the trades of the followed symbols asked for, then the broker's bars of
        those the server took, one request at a time - each answered, by the list of what it sends or
        by a refusal, before the next goes - so that a refusal is always of the request it answers.
        Bars it will not send, or has no room for, are given up; the prices are never given up for them."""
        await self._greeted(socket, "connected")
        await socket.send(json.dumps(self._credentials))
        await self._greeted(socket, "authenticated")
        heard = _Heard(self._minutes)
        self.status.pop("last", None)
        asked: set[str] = set()  # the trades the server has, or was asked for in the request it is answering
        barred: set[str] = set()  # likewise the bars
        limit: int | None = None  # how many symbols this subscription turned out to allow
        # The request awaiting its answer: what it is for, how many answers there were then, and when.
        waiting: tuple[str, int, float] | None = None
        reader = asyncio.ensure_future(self._listen(socket, heard))

        async def request(kind: str, action: str, symbols: list[str]) -> None:
            nonlocal waiting
            if kind == "trades":
                await socket.send(json.dumps({"action": action, "trades": symbols}))
            else:
                await socket.send(_bar_request(action, symbols))
            waiting = (kind, heard.answers, time.monotonic())

        try:
            while not reader.done():
                refused = None
                for error in heard.errors:
                    code = int(error.get("code") or 0)
                    if waiting is None or code not in REQUEST_ERRORS or refused is not None:
                        raise Refused(code, str(error.get("msg") or ""))  # about the connection: as before
                    refused = code
                heard.errors.clear()
                if waiting is not None:
                    kind, answers, sent = waiting
                    if refused is not None:
                        waiting = None
                        if kind == "bars" or (refused == 405 and self._bars_wanted and heard.with_bars):
                            # Bars refused, or prices over the limit with bars beside them: prices alone.
                            log.info("%s: Alpaca 不推送 K 线（%s），只用逐笔成交", self.name, refused)
                            self._bars_wanted = False
                            asked, barred = set(heard.subscribed), set(heard.with_bars)
                        elif refused == 405:  # over the subscription's symbol limit: nothing of it was taken
                            limit = FREE_SYMBOLS if limit is None else len(heard.subscribed)
                            asked = set(heard.subscribed)
                        else:
                            raise Refused(refused, "")
                    elif heard.answers > answers:
                        waiting = None
                    elif time.monotonic() - sent > ANSWER_SECONDS:
                        raise TimeoutError("the stream did not answer a request")
                if waiting is None:
                    wanted = set(list(dict.fromkeys(following()))[:limit])  # first come, first kept
                    target = asked & heard.subscribed if self._bars_wanted else set()
                    if drop := sorted(asked - wanted):
                        await request("trades", "unsubscribe", drop)
                        asked -= set(drop)
                    elif add := sorted(wanted - asked):
                        await request("trades", "subscribe", add)
                        asked |= set(add)
                    elif drop := sorted(barred - target):
                        await request("bars", "unsubscribe", drop)
                        barred -= set(drop)
                    elif add := sorted(target - barred):
                        await request("bars", "subscribe", add)
                        barred |= set(add)
                await asyncio.wait([reader], timeout=self._pace)
                capped = (
                    wording.say("行情套餐只允许推送 {limit} 只股票，其余的仍按定时刷新", limit=limit)
                    if limit is not None
                    else ""
                )
                self.say("live", capped, feed=feed, symbols=len(heard.subscribed), bars=len(heard.with_bars))
                batch = heard.take()
                if batch.built or batch.final:
                    self.status["last"] = time.time()
                yield batch
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
        reader.result()  # whatever ended the connection is the caller's to report

    @staticmethod
    async def _listen(socket: Any, heard: _Heard) -> None:
        async for frame in socket:
            for message in json.loads(frame):
                kind = message.get("T")
                if kind == "t":
                    heard.trade(message)
                elif kind in ("b", "u"):
                    heard.bar(message)
                elif kind == "d":
                    heard.daily_bar(message)
                elif kind in ("c", "x"):  # a trade corrected or cancelled: the broker's bar will say how
                    heard.amend(message)
                elif kind == "subscription":
                    heard.subscription(message)
                elif kind == "error":
                    heard.errors.append(message)
