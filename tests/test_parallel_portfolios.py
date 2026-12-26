"""Generic private programs, original receipts, independent reader consent. No broker traffic."""

from __future__ import annotations

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from test_intraday import Market
from test_service import NO_ANSWER, config, connect, desk_of, engine, service_app, trading_desk  # noqa: F401
from test_sources import http_with

from advisor import intraday_portfolio as panel
from advisor import portfolio, trading
from advisor import portfolio_feed as wire
from advisor import portfolio_rules as rules
from advisor.sources import SourceError
from advisor.sources.alpaca import Alpaca
from advisor.store import online_backup
from advisor.util import MARKET_TZ

OPEN = int(datetime(2026, 2, 12, 9, 30, tzinfo=MARKET_TZ).timestamp())
START = OPEN + 200
DAY = "2026-02-12"
SESSION = "local"
FUNDS = rules.Funds(capital=750, reserve_usd=50, loss_limit=60)


class Feed:
    def __init__(self, root, key="demo", *, protective=False, divisor=1):
        self.key = key
        self.path = panel.directory_for(root, key)
        self.path.mkdir(parents=True)
        self.secret = Ed25519PrivateKey.generate()
        words = {"zh": "测试组合", "en": "Example"}
        history = b'{"days":[]}'
        self.profile = dict(
            format="portfolio-1",
            name=words,
            description=words,
            limitations=words,
            groups=[dict(code="wave", label=words, description=words, limit=500, shares=4)],
            capital=750,
            start="2024-06-03",
            through="2024-06-04",
            days=2,
            signals=1,
            history=wire.digest(history),
            policy="a" * 64,
        )
        (self.path / "profile.json").write_bytes(wire.canonical(self.profile))
        (self.path / "history.json").write_bytes(history)
        self.group = dict(
            code="wave",
            limit_units=500 * wire.UNIT,
            divisor=divisor,
            first=20,
            last=10000,
            hold_min=12,
            hold_max=120,
            lead=0,
            buy_every=6,
            buy_count=4,
            sell_every=4,
            sell_window=8,
            decision_age=2,
            spread_bp=12,
            ceiling_bp=30,
            clip_bp=11,
            buffer_bp=1,
            depth_pct=20,
            volume_pct=5,
            levels=[dict(from_cents=0, shares=2)],
            pricing="reference" if protective else "ask",
            stop_bp=120 if protective else 0,
            target_bp=180 if protective else 0,
            daily=2,
            uses_model=True,
        )
        self.contract = dict(
            format=wire.VERSION,
            key=key,
            verify_key=self.secret.public_key().public_bytes_raw().hex(),
            profile=wire.digest(wire.canonical(self.profile)),
            history=self.profile["history"],
            policy=self.profile["policy"],
            source="b" * 64,
            weights="c" * 64,
            trained_through="2025-11-03",
            valid_until="2026-04-01",
            close_buffer=45,
            groups=[self.group],
        )
        self.revision = self.sign("contract", self.contract)
        self.roster = dict(
            session=DAY,
            contract=self.revision,
            frozen=OPEN - 120.0,
            groups=[dict(code="wave", symbols=["NVDA", "MSFT", "ABC"])],
        )
        self.roster_id = self.sign("roster", self.roster)
        self.offer = dict(
            id="7" * 64,
            group="wave",
            symbol="NVDA",
            observed=START - 5.0,
            decision=START,
            exit=START + 60,
            budget_units=500 * wire.UNIT,
            reference=100.0 if protective else 0.0,
        )
        self.publish(START - 4)

    def sign(self, kind, data):
        body = wire.canonical(data)
        sig = self.secret.sign(f"{wire.VERSION}/{self.key}/{kind}\n".encode() + body).hex()
        (self.path / f"{kind}.signed").write_bytes(sig.encode() + b"\n" + body)
        return wire.digest(body)

    def publish(self, at, *, offers=None, available=True):
        self.frame = dict(
            session=DAY,
            contract=self.revision,
            roster=self.roster_id,
            written=float(at),
            available=available,
            offers=[self.offer] if offers is None else offers,
        )
        self.sign("signals", self.frame)


class LocalMarket(Market):
    def __init__(self):
        super().__init__()
        self.account_id = "offline-1234"
        self.paper = False
        self.now = START - 10
        self.shares = {}
        self.tick = None
        self.calls = 0
        self.attempts = []
        self.other_options = False
        self.volume = 200
        self.cancel_lost = False
        self.calendar = [(OPEN, OPEN + 23400)]
        self.warn = False
        self.check = None

    async def account(self):
        self.calls += 1
        return await super().account()

    async def positions(self):
        return [
            dict(symbol=k, shares=v, market_value=v * 100, available=self.available.get(k), avg_entry=100)
            for k, v in self.shares.items()
            if v
        ]

    async def intraday_calendar(self, *_):
        return self.calendar

    async def portfolio_option_conflict(self, symbol):
        return self.other_options

    async def portfolio_tape(self, symbol, after, until, **options):
        return {"volume": self.volume, "cross": self.tick if options else None}

    async def review_order(self, request):
        if self.check:
            self.check()
        return ["changed"] if self.warn else []

    async def submit_order(self, request):
        self.attempts.append(request)
        error, self.failure = self.failure, None
        if error and not self.arrives_anyway:
            raise error
        self.sent.append(request)
        ident = f"local-{len(self.sent)}"
        k = dict(
            id=ident,
            client_order_id=request["client_order_id"],
            symbol=request["symbol"],
            side=request["side"],
            type=request["type"],
            shares=int(request["qty"]),
            order_class="simple",
            filled=0,
            average=None,
            time_in_force="day",
            status="new",
            legs=[],
            limit_price=float(request["limit_price"]) if request.get("limit_price") else None,
        )
        self.known[request["client_order_id"]] = k
        self.receipts[ident] = k
        self.working.append(k)
        if error:
            raise error
        return k

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        if self.cancel_lost:
            raise NO_ANSWER

    def settle(self, n=None, status="filled", price=100.0, index=-1):
        k = self.known[self.sent[index]["client_order_id"]]
        qty = k["shares"] if n is None else n
        name = k["symbol"]
        self.shares[name] = self.shares.get(name, 0) + (qty - k["filled"]) * (1 if k["side"] == "buy" else -1)
        k.update(filled=qty, average=price if qty else None, status=status)
        if status in rules.TERMINAL and k in self.working:
            self.working.remove(k)
        return k


async def authorise(desk, feed, funds=FUNDS):
    preview = await desk.prepare_portfolio(feed.key, feed.revision, funds, SESSION)
    result = await desk.authorise_portfolio(
        feed.key, preview["confirmation"], preview["challenge"], SESSION, lambda: True
    )
    return desk._store.portfolio_grant(result["grant"])


@pytest.fixture
async def rig(engine, monkeypatch, tmp_path):  # noqa: F811
    broker = LocalMarket()
    desk, gate, _ = await trading_desk(engine, broker)
    engine.settings.update({"trading": {"standing": True}})
    board = portfolio.Board(engine.store, tmp_path, broker.at())
    desk.portfolios = board
    monkeypatch.setattr(trading, "utcnow", broker.at)
    return SimpleNamespace(
        root=tmp_path, store=engine.store, engine=engine, b=broker, d=desk, gate=gate, board=board
    )


def candidate(rig, feed, at=START):
    rig.b.now = at
    feed.publish(at)
    items, _ = rig.board.candidates(rig.b.at(), True)
    a = next(a for a in items if a.grant["strategy"] == feed.key)
    row = a.seed(rig.board.boot, DAY)
    row["context"]["roster"] = a.roster
    return row


async def begin(rig, **kwargs):
    feed = Feed(rig.root, **kwargs)
    grant = await authorise(rig.d, feed)
    row = candidate(rig, feed)
    outcomes = await asyncio.gather(*(rig.d.advance_portfolio(row) for _ in range(3)))
    assert len(rig.b.sent) == 1 and sum(x is not None for x in outcomes) == 1, outcomes
    return feed, grant, row["id"]


async def tick(rig, ident, offset):
    rig.b.now = START + offset
    row = rig.store.portfolio_position(ident)
    assert row
    await rig.d.advance_portfolio(row)
    return rig.store.portfolio_position(ident)


async def test_delayed_trigger_read_and_ambiguous_first_quote_do_not_disable_the_next_check(rig, monkeypatch):
    _, _, ident = await begin(rig, protective=True)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.45)
    seen = []

    async def tape(symbol, after, until, **kw):
        seen.append(after)
        return {"volume": 100, "cross": None if len(seen) == 1 else "target", "gap": len(seen) == 1}

    monkeypatch.setattr(b, "portfolio_tape", tape)

    async def slower_read(symbol):
        b.now += 1.14
        return False

    monkeypatch.setattr(b, "portfolio_option_conflict", slower_read)
    row = await tick(rig, ident, 1.1)
    assert seen == [START + 0.45] and row["context"]["guard_gap"] and row["context"]["done_buying"]
    assert "本轮已停止追加买入" in portfolio.display(row)["receipt_summary"]
    await tick(rig, ident, 1.4)
    assert len(seen) == 1
    row = await tick(rig, ident, 2.2)
    assert seen == [START + 0.45, START + 0.45]
    assert row["context"]["trigger"] == "target" and b.sent[-1]["side"] == "sell"


async def test_new_slice_does_not_use_a_preparation_quote(rig, monkeypatch):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    event = candidate(rig, f, START - 0.6)
    b = rig.b
    real_quotes = b.quotes
    records = []

    async def changed(names):
        records.append(b.now)
        result = await real_quotes(names)
        if b.now >= START:
            result["NVDA"]["ask_size"] = 1
        return result

    async def skip(delay):
        b.now += delay

    monkeypatch.setattr(b, "quotes", changed)
    monkeypatch.setattr(trading.asyncio, "sleep", skip)
    await rig.d.advance_portfolio(event)
    assert records == [START - 0.6, START]
    assert not b.sent


@pytest.mark.parametrize("offset", [0, 6, 60])
async def test_an_early_timer_waits_for_the_same_slice_and_reads_a_fresh_book(rig, monkeypatch, offset):
    b = rig.b
    due = START + offset
    if offset:
        feed, _, ident = await begin(rig)
        b.settle()
        row = await tick(rig, ident, 0.25)
        b.now = due - 0.5
        feed.publish(b.now)
    else:
        feed = Feed(rig.root)
        await authorise(rig.d, feed)
        row = candidate(rig, feed, due - 0.5)
    read = b.quotes
    quotes = []
    wakeups = iter([due - 0.0008, due - 0.0001])

    async def wake(delay):
        assert not rig.d._portfolio_cash.locked()
        b.now = next(wakeups, b.now + delay)

    async def book(symbols):
        quotes.append(b.now)
        return await read(symbols)

    monkeypatch.setattr(trading.asyncio, "sleep", wake)
    monkeypatch.setattr(b, "quotes", book)
    previous = len(b.attempts)
    result = await rig.d.advance_portfolio(row)
    assert result["state"] == ("exiting" if offset == 60 else "entry")
    assert len(quotes) == 2 and quotes[0] < due <= quotes[1] < due + rules.WINDOW
    child = result["context"]["children"][-1]
    assert due <= child["sent"] < due + rules.WINDOW
    assert child["quote_at"] >= due
    assert await rig.d.advance_portfolio(row) is None
    assert len(b.attempts) == previous + 1


@pytest.mark.parametrize(("wake_at", "issue"), [(START + rules.WINDOW, "window"), (START - 1, "checks")])
async def test_the_deadline_or_a_clock_rollback_cannot_extend_the_slice(rig, monkeypatch, wake_at, issue):
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    row = candidate(rig, feed, START - 0.5)

    async def wake(delay):
        rig.b.now = wake_at

    monkeypatch.setattr(trading.asyncio, "sleep", wake)
    result = await rig.d.advance_portfolio(row)
    assert result["state"] == "miss" and result["context"]["issue"] == issue
    assert not rig.b.attempts and not result["context"]["children"]
    assert portfolio.alert(row, result)["level"] == "urgent"


@pytest.mark.parametrize(("due", "following"), [(6, 12), (60, 64)])
async def test_a_late_check_only_spends_the_attempted_slice(rig, monkeypatch, due, following):
    feed, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)

    async def slow(symbol):
        b.now = START + following - 0.5
        return False

    with monkeypatch.context() as patch:
        patch.setattr(b, "portfolio_option_conflict", slow)
        late = await tick(rig, ident, due)
    assert late["context"]["issue"] == "window" and len(b.attempts) == 1
    feed.publish(START + following)
    row = await tick(rig, ident, following)
    assert len(b.attempts) == 2
    assert row["context"]["children"][-1]["sent"] == START + following


def follow_alerts(rig, ident):
    """Tick the desk as the service does, keeping only what would be pushed as an exception."""
    urgent = []

    async def advance(offset):
        rig.b.now = START + offset
        before = rig.store.portfolio_position(ident)
        if after := await rig.d.advance_portfolio(before):
            alert = portfolio.alert(before, after)
            if alert["level"] == "urgent":
                urgent.append(alert["body"])
        return rig.store.portfolio_position(ident)

    return advance, urgent


@pytest.mark.parametrize("attempted", [True, False])
async def test_every_missed_buy_and_exit_slice_is_told_of_once(rig, monkeypatch, attempted):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    assert not urgent

    async def slow(symbol):
        b.now += rules.WINDOW
        return False

    if attempted:
        monkeypatch.setattr(b, "portfolio_option_conflict", slow)
    slices = (6, 12, 18, 60, 64)
    for count, due in enumerate(slices, 1):
        await advance(due + (0 if attempted else rules.WINDOW))
        assert len(urgent) == count, (due, urgent)
        side = "买入" if due < 60 else "退出"
        moment = datetime.fromtimestamp(START + due, MARKET_TZ)
        assert f"未发出的{side}批次（美东时间）{moment:%H:%M:%S}。" in urgent[-1]
        assert "已错过本批的下单时间窗" in urgent[-1]
        # The same slice stays quiet from then on.
        await advance(due + 1.2)
        await advance(due + 1.4)
        assert len(urgent) == count
    assert len(b.attempts) == 1
    missed = rig.store.portfolio_position(ident)["context"]["missed"]
    assert [m["at"] - START for m in missed] == list(slices)
    assert [m["kind"] for m in missed] == ["buy"] * 3 + ["sell"] * 2


async def test_an_exit_sent_after_missed_slices_still_tells_of_them(rig):
    _, _, ident = await begin(rig)
    rig.b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    row = await advance(64)
    assert row["state"] == "exiting" and len(rig.b.attempts) == 2 and len(urgent) == 1
    assert "买入批次（美东时间）09:33:26, 09:33:32, 09:33:38" in urgent[0]
    assert "退出批次（美东时间）09:33:50" not in urgent[0]
    assert "退出批次（美东时间）09:34:20" in urgent[0]


async def test_a_saved_miss_survives_an_interruption_and_queues_only_once(rig, monkeypatch):
    monkeypatch.setattr("advisor.engine.utcnow", rig.b.at)
    monkeypatch.setattr("advisor.store.utcnow", rig.b.at)
    _, _, ident = await begin(rig)
    rig.b.settle()
    await tick(rig, ident, 0.2)
    rig.engine.settings.update({"channels": {"email": {"enabled": True}}})

    async def interrupted(*_):
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(rig.b, "portfolio_option_conflict", interrupted)
        with pytest.raises(asyncio.CancelledError):
            await tick(rig, ident, 64)
    store = rig.store
    row = store.portfolio_position(ident)
    assert portfolio.pending_misses(row)
    assert not [a for a in store.alerts() if a["portfolio_id"] == ident]

    def unavailable(*_):
        raise OSError("outbox unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(store, "add_alert", unavailable)
        with pytest.raises(OSError):
            portfolio.record_misses(store, row, row)
    assert store.portfolio_position(ident) == row
    notice = portfolio.record_misses(store, row, row)
    assert notice["level"] == "urgent" and "09:34:20" in notice["body"]
    assert "09:33:26, 09:33:32, 09:33:38" in notice["body"]
    assert not portfolio.record_misses(store, row, row)  # a competing stale check
    refreshed = store.portfolio_position(ident)
    assert not portfolio.pending_misses(refreshed)
    assert not portfolio.record_misses(store, refreshed, refreshed)
    [job] = store.due_deliveries("9999", notice["alert_id"])
    assert job["channel"] == "email"
    assert len([a for a in store.alerts() if a["portfolio_id"] == ident]) == 1
    later = await tick(rig, ident, 65.5)
    follow = portfolio.record_misses(store, refreshed, later)
    assert "09:34:24" in follow["body"] and "09:34:20" not in follow["body"]
    assert len(rig.b.attempts) == 1


@pytest.mark.parametrize("when", ["saturday", "friday", "partly_delivered", "ambiguous"])
async def test_a_block_silenced_on_a_day_off_is_rechecked_once_after_restart(rig, monkeypatch, when):
    _, _, ident = await begin(rig)
    rig.b.settle()
    row = await tick(rig, ident, 0.2)
    assert rig.store.portfolio_step(row, "blocked", row["context"] | {"issue": "unsettled"})
    current = rig.store.portfolio_position(ident)
    now = datetime(2026, 2, 14, 10, tzinfo=MARKET_TZ)
    monkeypatch.setattr("advisor.engine.utcnow", lambda: now)
    channels = {"email": {"enabled": True}}
    if when in ("partly_delivered", "ambiguous"):
        channels["bark"] = {"enabled": True}
    rig.engine.settings.update({"channels": channels})

    async def dispatch(channels, message, **kwargs):
        assert now.weekday() == 4
        return {"email": "undelivered", "bark": "ok" if when == "partly_delivered" else "unknown"}

    monkeypatch.setattr("advisor.engine.dispatch", dispatch)
    if when != "saturday":
        now = datetime(2026, 2, 13, 23, 59, 50, tzinfo=MARKET_TZ)
    alert = await rig.engine.raise_alert(**portfolio.alert(row, current), portfolio_id=ident)
    if when == "saturday":
        assert alert["silent"] and "held" in alert["deliveries"]
    else:
        now += timedelta(seconds=30)
        await rig.engine._notification_cycle()
        assert rig.store.delivery(alert["id"], "email")["status"] == "skipped"
    assert not portfolio.recheck_blocked(rig.store, current, now)
    assert not rig.store.due_deliveries("9999")
    other = rig.root / "restart"
    other.mkdir()
    online_backup(rig.root / "advisor.sqlite3", other / "advisor.sqlite3")
    reopened = type(rig.engine)(config(other))
    try:
        store = reopened.store
        now += timedelta(days=2)  # Washington's Birthday
        assert not portfolio.recheck_blocked(store, current, now)
        now += timedelta(days=1)
        assert not portfolio.recheck_blocked(store, current | {"version": -1}, now)
        notice = portfolio.recheck_blocked(store, current, now)
        if when in ("partly_delivered", "ambiguous"):
            assert not notice and not store.due_deliveries("9999")
            return
        assert notice and "需立即接管" in notice["title"]
        assert not portfolio.recheck_blocked(store, current, now)
        [job] = store.due_deliveries("9999")
        assert job["alert_id"] == notice["alert_id"] and job["channel"] == "email"
        assert store.portfolio_position(ident) == current and len(rig.b.attempts) == 1
    finally:
        await reopened.stop()


async def test_an_unreported_miss_can_be_recovered_after_close_without_dispatch(rig):
    _, _, ident = await begin(rig)
    rig.b.settle()
    await tick(rig, ident, 0.2)
    await tick(rig, ident, 64)
    assert not rig.store.portfolio_final_misses()
    rig.b.settle()
    closed = await tick(rig, ident, 64.2)
    assert closed["state"] == "closed" and not rig.store.portfolio_open()
    [row] = rig.store.portfolio_final_misses()
    assert row == closed
    notice = portfolio.record_misses(rig.store, row, row)
    assert notice["level"] == "urgent" and "09:34:20" in notice["body"]
    assert not rig.store.portfolio_final_misses() and not rig.store.portfolio_open()
    assert rig.store.portfolio_position(ident)["state"] == "closed" and len(rig.b.sent) == 2


async def test_slices_no_longer_wanted_are_not_missed(rig):
    feed, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    feed.publish(START + 6)
    await advance(6)
    b.settle()
    await advance(6.2)
    row = await advance(19)
    assert row["context"]["bought"] == row["context"]["goal"] == 4
    assert not urgent and "missed" not in row["context"]


async def test_a_pause_does_not_turn_the_remaining_buys_into_missed_slices(rig):
    _, grant, ident = await begin(rig)
    rig.b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    assert rig.store.portfolio_suspend(grant["id"], revoke=False)
    row = await advance(19)
    assert row["context"]["done_buying"] and "missed" not in row["context"] and not urgent


@pytest.mark.parametrize("offset", [0, 6, 60])
@pytest.mark.parametrize("stage", ["account", "wake", "book", "review", "claim"])
async def test_a_clock_set_back_never_sends_after_the_real_window(rig, monkeypatch, stage, offset):
    b = rig.b
    due = START + offset
    if offset:
        feed, _, ident = await begin(rig)
        b.settle()
        await tick(rig, ident, 0.25)
        feed.publish(due - 0.5)
        row = rig.store.portfolio_position(ident)
        if offset == 60:
            row = await tick(rig, ident, 30)
        b.now = due - 0.5
    else:
        feed = Feed(rig.root)
        await authorise(rig.d, feed)
        row = candidate(rig, feed, due - 0.5)
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    previous = len(b.attempts)
    hits = []

    def back(to=None):
        # Two real seconds go by, and the system clock is set back over them.
        if not hits:
            real[0] += 2
            b.now = b.now if to is None else to
        hits.append(1)

    async def sleep(delay):
        real[0] += delay
        b.now += delay
        if stage == "wake":
            back()

    monkeypatch.setattr(trading.asyncio, "sleep", sleep)
    if stage == "account":
        read = b.account

        async def account():
            back()
            return await read()

        monkeypatch.setattr(b, "account", account)
    if stage == "book":
        quotes = b.quotes

        async def book(names):
            result = await quotes(names)
            if b.now >= due:
                back()
            return result

        monkeypatch.setattr(b, "quotes", book)
    if stage == "review":
        b.check = back
    if stage == "claim":
        step = rig.store.portfolio_step

        def claim(*args, check=None, **kwargs):
            if check:
                back()
            return step(*args, check=check, **kwargs)

        monkeypatch.setattr(rig.store, "portfolio_step", claim)
    after = await rig.d.advance_portfolio(row)
    assert hits and len(b.attempts) == previous
    assert portfolio.alert(row, after)["level"] == "urgent"
    if not offset:
        assert after["state"] == "miss"
        return
    # That slice alone is spent. It cannot come back, and the next one goes on its own time.
    assert after["state"] == "holding" and len(after["context"]["children"]) == 1
    assert after["context"]["missed"][-1]["at"] == due
    for again in (-0.4, 0.3):  # nor when the clock is set back to before it
        await tick(rig, ident, offset + again)
        assert len(b.attempts) == previous
    following = offset + (6 if offset == 6 else 4)
    # The two clocks advance together from here. Their offset remains different.
    real[0] += following - offset - 0.3
    feed.publish(START + following)
    row = await tick(rig, ident, following)
    assert len(b.attempts) == previous + 1
    assert row["context"]["children"][-1]["sent"] == START + following


@pytest.mark.parametrize("clock", ["real", "system"])
@pytest.mark.parametrize("offset", [0, 6, 60, 69.1])
async def test_a_claim_committed_too_late_is_never_sent_and_leaves_nothing_open(
    rig, monkeypatch, offset, clock
):
    b = rig.b
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    row = candidate(rig, feed)
    ident = row["id"]
    if offset:
        await rig.d.advance_portfolio(row)
        b.settle()
        await tick(rig, ident, 0.25)
        if offset > 60:
            b.other_options = True
            await tick(rig, ident, 68.5)  # the last exit is refused, which leaves the fallback
            b.other_options = False
        feed.publish(START + offset)
        row = rig.store.portfolio_position(ident)
    b.now = START + offset
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    previous = len(b.attempts)
    children = len(row["context"]["children"])
    step = rig.store.portfolio_step
    claims = []

    def slow(*args, record=None, **kwargs):
        result = step(*args, record=record, **kwargs)
        if record and result:
            claims.append(record["client_order_id"])
            if clock == "real":
                real[0] += 21.5 if offset > 60 else 1.0  # the system clock was set back over all of it
            else:
                b.now += 21.5 if offset > 60 else 1.0
        return result

    with monkeypatch.context() as patch:
        patch.setattr(rig.store, "portfolio_step", slow)
        after = await rig.d.advance_portfolio(row)
    assert len(claims) == 1 and len(b.attempts) == previous and not b.cancelled
    order = rig.store.order(claims[0])
    assert order["status"] == "rejected" and "本批未发出委托" in order["detail"]
    assert not order["broker_order_id"] and not rig.store.unresolved_orders()
    assert not rig.store.orphan_pending_orders()  # a restart finds nothing to ask the broker about
    assert len(after["context"]["children"]) == children
    assert portfolio.alert(row, after)["level"] == "urgent"
    if not offset:
        assert after["state"] == "miss" and not rig.store.portfolio_open()
        return
    if offset > 60:
        assert after["state"] == "blocked" and after["context"]["issue"] == "residual"
        assert (await tick(rig, ident, offset + 0.2))["state"] == "blocked"
        assert len(b.attempts) == previous
        return
    assert after["state"] == "holding" and after["context"]["missed"][-1]["at"] == START + offset
    await tick(rig, ident, offset + 0.3)
    assert len(b.attempts) == previous
    following = offset + (6 if offset == 6 else 4)
    feed.publish(START + following)
    await tick(rig, ident, following)
    assert len(b.attempts) == previous + 1


@pytest.mark.parametrize(("offset", "missed"), [(6, [6, 12, 18]), (60, [60, 64, 68])])
async def test_a_slow_commit_cannot_restore_any_elapsed_window(rig, monkeypatch, offset, missed):
    feed, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    step = rig.store.portfolio_step

    def slow(*args, record=None, **kwargs):
        result = step(*args, record=record, **kwargs)
        if record and result:
            real[0] += 30
        return result

    feed.publish(START + offset)
    with monkeypatch.context() as patch:
        patch.setattr(rig.store, "portfolio_step", slow)
        row = await tick(rig, ident, offset)
    assert [s["at"] - START for s in row["context"]["missed"] if s["at"] >= START + offset] == missed
    assert not rig.store.unresolved_orders()
    rig.d._portfolio_clocks.clear()
    for when in [*missed, *([72] if offset == 60 else [])]:
        feed.publish(START + when)
        await tick(rig, ident, when)
        assert len(b.attempts) == 1


async def test_a_claim_that_cannot_be_released_stays_blocked_and_unsent(rig, monkeypatch):
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    row = candidate(rig, feed)
    step = rig.store.portfolio_step

    def slow(*args, record=None, **kwargs):
        result = step(*args, record=record, **kwargs)
        if record:
            rig.b.now += 1
        return result

    def full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(rig.store, "portfolio_step", slow)
    monkeypatch.setattr(rig.store, "portfolio_unsent", full)
    after = await rig.d.advance_portfolio(row)
    assert after["state"] == "blocked" and after["context"]["issue"] == "unsettled"
    assert len(rig.store.unresolved_orders()) == 1 and not rig.b.attempts
    await tick(rig, row["id"], 6)
    assert not rig.b.attempts


async def test_a_clock_set_back_cannot_extend_the_fallback(rig, monkeypatch):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    b.other_options = True
    row = await advance(69.5)
    assert row["state"] == "holding" and len(b.attempts) == 1
    b.other_options = False
    real[0] += rules.GRACE
    for offset in (69.6, 69.8, 72):  # by the system clock the grace period has hardly begun
        row = await advance(offset)
        assert row["state"] == "blocked" and row["context"]["issue"] == "residual"
    assert len(b.attempts) == 1 and len(urgent) == 2


@pytest.mark.parametrize("during_check", [False, True])
async def test_an_observed_fallback_expiry_survives_clock_rollback_and_restart(
    rig, monkeypatch, during_check
):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)
    if during_check:

        async def delayed(symbol):
            b.now = START + 90
            return False

        with monkeypatch.context() as patch:
            patch.setattr(b, "portfolio_option_conflict", delayed)
            row = await tick(rig, ident, 72)
    else:
        row = await tick(rig, ident, 90)
    assert row["state"] == "blocked" and row["context"].get("fallback_expired")
    rig.d._portfolio_clocks.clear()
    for offset in (72, 68, 72):
        row = await tick(rig, ident, offset)
        assert row["state"] == "blocked" and len(b.attempts) == 1


@pytest.mark.parametrize("pending", [True, False])
async def test_a_window_seen_closed_during_reconciliation_cannot_reopen(rig, pending):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    await advance(60)
    if pending:
        await advance(65.2)
    b.settle(0, "canceled")
    await advance(63.9 if pending else 65.2)
    rig.d._portfolio_clocks.clear()
    await advance(64.2)
    assert len(b.attempts) == 2
    assert sum("09:34:24" in body for body in urgent) == 1
    row = await advance(68)
    assert len(b.attempts) == 3 and row["context"]["children"][-1]["sent"] == START + 68


async def test_waiting_for_the_original_receipt_counts_against_the_fallback(rig, monkeypatch):
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)
    await tick(rig, ident, 68)
    b.settle(1, "canceled")
    read = rig.d._intraday_receipt

    async def delayed(*args):
        real[0] += rules.GRACE + 1
        return await read(*args)

    monkeypatch.setattr(rig.d, "_intraday_receipt", delayed)
    await tick(rig, ident, 69.5)
    row = await tick(rig, ident, 69.6)
    assert row["context"]["left"] == 1 and len(b.attempts) == 2
    assert row["state"] == "blocked" and row["context"]["fallback_expired"]


@pytest.mark.parametrize("delay", [1.5, 25.0, 35.0])
@pytest.mark.parametrize("protective", [True, False])
async def test_a_clock_change_between_checks_does_not_disable_new_exits(rig, monkeypatch, delay, protective):
    real = [1000.0]
    monkeypatch.setattr(trading, "monotonic", lambda: real[0])
    feed, _, ident = await begin(rig, protective=protective)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)
    feed.publish(START + 6)
    real[0] = 1006
    await tick(rig, ident, 6)
    b.settle()
    real[0] += 0.2
    await tick(rig, ident, 6.2)
    first = 22 if protective else 60
    if protective:
        b.tick = "stop"
    for when in (first, first + 4):
        # The system clock was corrected once. Both clocks now advance normally.
        real[0] = 1000 + delay + when
        row = await tick(rig, ident, when)
        assert row["state"] == "exiting"
        assert row["context"]["children"][-1]["kind"] == "sell"
        assert b.sent[-1]["qty"] == "2"
        b.settle()
        real[0] += 0.2
        row = await tick(rig, ident, when + 0.2)
    assert row["state"] == "closed" and len(b.attempts) == 4


@pytest.mark.parametrize("pending", [True, False])
async def test_close_reports_every_skipped_exit_after_original_receipts(rig, pending):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    advance, urgent = follow_alerts(rig, ident)
    await advance(0.2)
    if pending:
        await advance(60)
        b.settle(1, "canceled")
    urgent.clear()
    for offset in (23200, 23201, 23202):
        row = await advance(offset)
    assert row["state"] == "blocked" and row["context"]["issue"] == "suspended"
    assert [a["at"] - START for a in row["context"].get("missed", []) if a["kind"] == "sell"] == (
        [64, 68] if pending else [60, 64, 68]
    )
    assert sum("09:34:24, 09:34:28" in body for body in urgent) == 1
    assert len(b.attempts) == (2 if pending else 1)


async def test_guard_gap_survives_a_refused_exit_in_the_same_tick(rig, monkeypatch):
    _, _, ident = await begin(rig, protective=True)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.2)
    before = await tick(rig, ident, 29)

    async def gap(*args, **kwargs):
        b.now = START + 60
        return {"gap": True}

    monkeypatch.setattr(b, "portfolio_tape", gap)
    b.other_options = True
    after = await tick(rig, ident, 58)
    assert after["context"].get("guard_gap") and after["context"]["done_buying"]
    alert = portfolio.alert(before, after)
    assert alert["level"] == "urgent" and "保护监测曾中断" in alert["body"]
    assert len(b.attempts) == 1 and after["context"]["issue"] == "checks"
    b.other_options = False
    await tick(rig, ident, 64)
    assert len(b.attempts) == 2 and b.sent[-1]["side"] == "sell"


@pytest.mark.parametrize("firm_after", [0.2, None])
async def test_a_locked_book_at_the_decision_is_read_again_only_inside_the_window(
    rig, monkeypatch, firm_after
):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    event = candidate(rig, f, START - 0.6)
    b = rig.b
    real_quotes = b.quotes
    records = []

    async def flicker(names):
        records.append(b.now)
        result = await real_quotes(names)
        if b.now >= START and (firm_after is None or b.now < START + firm_after):
            result["NVDA"]["bid"] = result["NVDA"]["ask"]  # locked: bid == ask
        return result

    async def skip(delay):
        b.now += delay

    monkeypatch.setattr(b, "quotes", flicker)
    monkeypatch.setattr(trading.asyncio, "sleep", skip)
    await rig.d.advance_portfolio(event)
    assert all(t < START + rules.WINDOW for t in records)
    row = rig.store.portfolio_position(event["id"])
    if firm_after is None:
        assert not b.attempts and row["state"] == "miss" and row["context"]["issue"] == "book"
    else:
        assert len(b.sent) == 1 and b.sent[0]["side"] == "buy" and row["state"] == "entry"
        assert START + firm_after <= records[-1] < START + rules.WINDOW


async def test_newly_available_session_can_join_the_final_priority_check(rig):
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    rig.b.now = START - 1
    with rig.store._durable_watch():
        matches, unavailable = rig.board.candidates(rig.b.at(), True)
        assert not unavailable and len(matches) == 1
    assert rig.store.portfolio_session(feed.key, DAY, feed.revision, feed.roster_id)
    assert not rig.store.portfolio_session(feed.key, DAY, feed.revision, "f" * 64)


async def test_moving_buying_power_cannot_start_a_second_purchase_during_a_review(rig):
    b = rig.b
    before = await rig.d._account_now("MSFT")
    await begin(rig)
    other = dict(symbol="MSFT", account_id=b.account_id, request=dict(side="buy", qty="1", limit_price=1))
    with pytest.raises(trading.TradingRefused):
        rig.d._shared_order(before, other)
    rig.d._shared_order(await rig.d._account_now("MSFT"), other)
    b.power = 550
    now = await rig.d._account_now("MSFT")
    with pytest.raises(trading.TradingRefused):
        rig.d._shared_order(now, other)
    rig.d._shared_order(now, other | {"request": {"qty": "1", "side": "sell"}})


async def test_unanswered_child_cannot_hold_up_a_verified_exit_on_another_stock(rig):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    rig.b.failure = NO_ANSWER
    await rig.d.advance_portfolio(candidate(rig, f))
    assert rig.store.unresolved_orders()
    with pytest.raises(trading.TradingRefused):
        await rig.d.cancel("unverified")
    await rig.d._cancel_verified("previously-verified-leg")
    assert rig.b.cancelled == ["previously-verified-leg"]


async def test_both_preflight_reads_can_finish_before_either_submission(rig, monkeypatch):
    first = Feed(rig.root, "a")
    second = Feed(rig.root, "b")
    second.offer.update(symbol="MSFT")
    second.publish(START - 4)
    await authorise(rig.d, first)
    await authorise(rig.d, second)
    b = rig.b
    b.power = 1050
    names = set()
    both = asyncio.Event()

    async def synchronized(symbol):
        names.add(symbol)
        if len(names) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=1.0)
        return False

    monkeypatch.setattr(b, "portfolio_option_conflict", synchronized)
    await asyncio.gather(*(rig.d.advance_portfolio(candidate(rig, f)) for f in (first, second)))
    assert len(b.sent) == 2
    assert rig.board.funds(await b.account()) == 0


async def test_old_marks_and_reused_offer_ids_cannot_clear_risk(rig):
    f, g, ident = await begin(rig)
    rig.b.settle()
    await tick(rig, ident, 0.4)
    f.offer.update(symbol="MSFT")
    f.publish(START + 0.5)
    rig.b.now = START + 0.5
    assert not rig.board.candidates(rig.b.at(), True)[0]
    f.offer.update(id="f" * 64, decision=START + 62, exit=START + 122)
    new = candidate(rig, f, START + 62)
    old = rig.store.portfolio_position(ident)
    rule = portfolio.locked(g).group("wave")
    assert not rules.risk_ok(g, [old], [old], rule, new["context"], initial=True, at=START + 62)
    assert rules.exposure([old], START + 62, DAY)["loss"] is None
    assert rules.exposure([old], START + 12, DAY)["loss"] > 0
    # With ample room, an old mark still fails closed.
    g["funding"]["capital"] = 2000
    assert not rules.risk_ok(g, [old], [old], rule, new["context"], initial=True, at=START + 62)
    assert rules.risk_ok(g, [old], [old], rule, new["context"], initial=True, at=START + 50)


def test_dashboard_password_rotation_turns_off_only_the_new_live_grant(tmp_path, monkeypatch):
    from advisor import api

    f = Feed(tmp_path)
    b = LocalMarket()
    monkeypatch.setattr(trading, "utcnow", b.at)
    monkeypatch.setattr(api, "utcnow", b.at)
    config_a = config(tmp_path, password="fixture-initial")
    url = "/api/intraday/portfolios/demo/"
    app = service_app(config_a)
    with TestClient(app) as client:
        e = app.state.engine
        connect(e, b)
        e.research.account = asyncio.run(b.account())
        e.settings.update({"trading": {"standing": True, "enabled": True}})
        assert client.post("/api/login", json={"password": config_a.password}).status_code == 200
        preview = client.post(
            url + "preview", json=dict(funding=FUNDS.model_dump(), revision=f.revision)
        ).json()
        assert (
            client.post(
                url + "authorise",
                json=dict(
                    confirmation=preview["confirmation"],
                    answer=preview["challenge"],
                    confirmed=True,
                    password=config_a.password,
                ),
            ).status_code
            == 200
        )
    same = service_app(config_a)
    with TestClient(same):
        assert len(same.state.engine.store.portfolio_grants()) == 1
    changed = service_app(config(tmp_path, password="fixture-changed"))
    with TestClient(changed):
        assert changed.state.engine.store.portfolio_grants() == []
    assert not b.sent


async def test_original_receipts_bound_both_sides_and_one_fallback(rig):
    feed, g, ident = await begin(rig)
    b, s = rig.b, rig.store
    assert b.sent[0]["type"] == "limit" and b.sent[0]["qty"] == "2"
    assert g["strategy"] == feed.key and s.order(b.sent[0]["client_order_id"])["status"] == "submitted"
    b.settle(1, "partially_filled")
    row = await tick(rig, ident, 0.3)
    assert row["context"]["left"] == 1 and not b.cancelled
    row = await tick(rig, ident, 1.2)
    assert row["state"] == "cancelling" and b.cancelled == ["local-1"]
    await tick(rig, ident, 2.3)
    assert b.cancelled == ["local-1"]
    b.settle(2, "filled")
    row = await tick(rig, ident, 2.6)
    assert row["context"]["left"] == 2 and row["state"] == "holding"
    feed.publish(START + 6)
    await tick(rig, ident, 6)
    assert len(b.sent) == 2
    b.settle(1, "canceled", 99.7)
    row = await tick(rig, ident, 6.2)
    assert row["context"]["left"] == 3
    await tick(rig, ident, 60)
    assert b.sent[-1]["side"] == "sell" and b.sent[-1]["qty"] == "2"
    b.settle(1, "canceled", 101)
    row = await tick(rig, ident, 60.4)
    assert row["context"]["left"] == 2 and row["context"]["pnl"] == pytest.approx(1.1)
    b.volume = 0
    await tick(rig, ident, 64)
    before = await tick(rig, ident, 68)
    assert len(b.sent) == 3
    row = await tick(rig, ident, 69.1)
    assert row["context"]["children"][-1]["kind"] == "fallback" and b.sent[-1]["qty"] == "2"
    assert portfolio.alert(before, row)["level"] == "urgent"
    b.settle(1, "partially_filled", 98.0)
    partial = await tick(rig, ident, 69.2)
    assert portfolio.alert(row, partial)["level"] == "info"
    b.settle(price=98.0)
    row = await tick(rig, ident, 69.3)
    assert row["state"] == "closed" and row["context"]["pnl"] == pytest.approx(-2.7)
    assert not s.portfolio_open() and len(b.sent) == 4
    await tick(rig, ident, 70)
    assert len(b.sent) == 4


@pytest.mark.parametrize("closed", [False, True])
async def test_only_entry_exit_results_and_exceptions_leave_the_dashboard(rig, monkeypatch, closed):
    from advisor import engine as engine_module

    pushes = []

    async def deliver(channels, message, **how):
        pushes.append(message)
        return dict.fromkeys(channels, "ok")

    monkeypatch.setattr(engine_module, "dispatch", deliver)
    # The receipt can be processed on a different day from the trades themselves.
    monkeypatch.setattr(engine_module, "utcnow", lambda: rig.b.at() + timedelta(days=2 if closed else 0))
    rig.engine.settings.update({"alerts": {"quiet_enabled": False}, "channels": {"email": {"enabled": True}}})
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    b = rig.b
    row = candidate(rig, feed)

    async def advance(offset):
        nonlocal row
        b.now = START + offset
        feed.publish(b.now)
        result = await rig.d.advance_portfolio(row)
        if result:
            await rig.engine.raise_alert(**portfolio.alert(row, result))
        row = rig.store.portfolio_position(row["id"])

    await advance(0)
    b.settle(1, "partially_filled")
    await advance(0.2)
    b.settle()
    await advance(0.4)
    assert not pushes
    b.volume = 0
    await advance(6)
    if closed:
        assert not pushes and "盘口" in rig.store.alerts()[0]["body"]
    else:
        assert [m.level for m in pushes] == ["urgent"] and "盘口" in pushes[0].body
    b.volume = 200
    await advance(12)
    b.settle()
    await advance(12.4)
    await advance(13)
    expected = [] if closed else ["urgent"]
    assert [m.level for m in pushes] == [*expected, "notice"]
    assert "建仓" in pushes[-1].body and "4 股" in pushes[-1].body
    await advance(60)
    b.settle()
    await advance(60.3)
    await advance(64)
    assert len(pushes) == len(expected) + 1
    b.settle()
    await advance(64.3)
    assert [m.level for m in pushes] == [*expected, "notice", "notice"]
    assert "平仓" in pushes[-1].body and "卖出 4 股" in pushes[-1].body
    alerts = list(reversed(rig.store.alerts()))
    assert len(alerts) == 10 and sum(a["level"] == "info" for a in alerts) == 7
    assert "委托 2 股，已成交 1 股" in alerts[1]["body"]
    local = {"info", "urgent"} if closed else {"info"}
    assert all(("held" in a["deliveries"]) == (a["level"] in local) for a in alerts)


async def test_partial_entry_has_one_result_when_the_remaining_windows_pass(rig):
    _, _, ident = await begin(rig)
    b = rig.b
    b.settle()
    before = await tick(rig, ident, 0.2)
    b.now = START + 19
    after = await rig.d.advance_portfolio(before)
    assert after and after["state"] == "holding"
    result = portfolio.alert(before, after)
    # The result, and in the same alert the three slices nobody attended to.
    assert result["level"] == "urgent" and "目标 4 股" in result["body"] and "成交 2 股" in result["body"]
    assert "未发出的买入批次（美东时间）09:33:26, 09:33:32, 09:33:38" in result["body"]
    b.now += 1
    assert await rig.d.advance_portfolio(after) is None
    assert len(b.attempts) == 1


@pytest.mark.parametrize("status", ["canceled", "external_cancel", "rejected", "expired"])
async def test_no_fill_is_a_result_and_a_broker_failure_stays_urgent(rig, status):
    _, _, ident = await begin(rig)
    before = rig.store.portfolio_position(ident)
    if status == "canceled":
        cancel = await tick(rig, ident, 1.2)
        assert cancel["state"] == "cancelling" and portfolio.alert(before, cancel)["level"] == "info"
        before = cancel
    rig.b.settle(0, "canceled" if status == "external_cancel" else status)
    after = await tick(rig, ident, 1.5)
    assert after["state"] == "miss"
    alert = portfolio.alert(before, after)
    assert alert["level"] == ("notice" if status == "canceled" else "urgent")
    assert "未能入场" in alert["body"] and "建仓结束" not in alert["body"]
    assert ("未发出撤单请求" in alert["body"]) == (status == "external_cancel")


async def test_unsettled_buy_and_protection_gap_are_not_ordinary_progress(rig, monkeypatch):
    _, _, ident = await begin(rig, protective=True)
    b = rig.b
    initial = rig.store.portfolio_position(ident)
    b.settle(1, "partially_filled")
    b.cancel_lost = True
    blocked = await tick(rig, ident, 1.5)
    alert = portfolio.alert(initial, blocked)
    assert alert["level"] == "urgent" and "请勿重复下单" in alert["body"] and "建仓结束" not in alert["body"]
    b.settle(1, "canceled")
    held = await tick(rig, ident, 2)
    assert portfolio.alert(blocked, held)["level"] == "notice"

    async def gap(*args, **kwargs):
        return {"gap": True}

    monkeypatch.setattr(b, "portfolio_tape", gap)
    broken = await tick(rig, ident, 3)
    warning = portfolio.alert(held, broken)
    assert warning["level"] == "urgent" and "保护监测曾中断" in warning["body"]
    exit_order = await tick(rig, ident, 60)
    assert portfolio.alert(broken, exit_order)["level"] == "info"
    b.settle()
    closed = await tick(rig, ident, 60.4)
    assert portfolio.alert(exit_order, closed)["level"] == "notice"


async def test_independent_grants_no_replay_cross_account_or_paper(rig):
    f = Feed(rig.root)
    d = rig.d
    assert rig.board.priority() == {"keys": ["watch", "demo"], "revision": 0}
    assert not rig.board.candidates(rig.b.at(), True)[0]
    p = await d.prepare_portfolio(f.key, f.revision, FUNDS, SESSION)
    assert p["account"] == "1234" and not rig.store.portfolio_grants()
    for wrong in ({"answer": "wrong"}, {"session": "different"}, {"valid": lambda: False}):
        args = dict(
            key=f.key, token=p["confirmation"], answer=p["challenge"], session=SESSION, valid=lambda: True
        )
        with pytest.raises(trading.TradingRefused):
            await d.authorise_portfolio(**(args | wrong))
    assert not rig.store.portfolio_grants()
    assert rig.board.rank(["demo", "watch"], 0)
    with pytest.raises(trading.TradingRefused):
        await d.authorise_portfolio(**args)
    assert not rig.board.rank(["watch", "demo"], 0)
    assert not rig.board.rank(["demo", "demo"], 1)
    rig.b.paper = True
    with pytest.raises(trading.TradingRefused):
        await d.prepare_portfolio(f.key, f.revision, FUNDS, SESSION)
    rig.b.paper = False
    p = await d.prepare_portfolio(f.key, f.revision, FUNDS, SESSION)
    (f.path / "history.json").write_text("different")
    with pytest.raises(trading.TradingRefused):
        await d.authorise_portfolio(f.key, p["confirmation"], p["challenge"], SESSION, lambda: True)
    assert not rig.store.portfolio_grants() and not rig.b.sent


async def test_parallel_grant_rechecks_primary_after_account_read(rig, monkeypatch):
    f = Feed(rig.root)
    preview = await rig.d.prepare_portfolio(f.key, f.revision, FUNDS, SESSION)
    read = rig.b.account

    async def changed():
        # Reconnecting the very same adapter still starts a new pricing session.
        rig.engine.research.use(rig.b)
        return await read()

    monkeypatch.setattr(rig.b, "account", changed)
    with pytest.raises(trading.TradingRefused):
        await rig.d.authorise_portfolio(
            f.key, preview["confirmation"], preview["challenge"], SESSION, lambda: True
        )
    assert not rig.store.portfolio_grants() and not rig.b.attempts


@pytest.mark.parametrize(
    "case",
    [
        "core",
        "orders",
        "short",
        "power",
        "calendar",
        "feed",
        "quote",
        "late",
        "options",
        "account",
        "stale_profile",
        "no_consent",
        "warning",
        "switch",
        "primary_reconnected",
        "price_permission_lost",
        "role",
        "suspend",
        "smaller",
        "crossed",
        "changed_offer",
        "revision",
        "corrupt",
        "roster",
    ],
)
async def test_never_entry_when_last_check_fails(rig, case):
    f = Feed(rig.root)
    b = rig.b
    funding = FUNDS.model_copy(update={"capital": 299}) if case == "smaller" else FUNDS
    g = await authorise(rig.d, f, funding)
    event = candidate(rig, f)
    if case == "core":
        b.shares["NVDA"] = 1
    if case == "orders":
        b.working.append(dict(id="external", symbol="NVDA", side="buy", shares=1, filled=0, type="limit"))
    if case == "short":
        b.shares["NVDA"] = -2
    if case == "power":
        b.power = 549
    if case == "calendar":
        b.calendar = [(OPEN, OPEN + 12600)]
    if case == "feed":
        b.book = "iex"
    if case == "quote":
        b.age = 3
    if case == "late":
        b.now += 1.1
    if case == "options":
        b.other_options = True
    if case == "account":
        b.account_id = "other"
    if case == "stale_profile":
        (f.path / "profile.json").write_bytes(b"{}")
    if case == "no_consent":
        rig.store.portfolio_suspend(g["id"])
    if case == "warning":
        b.warn = True
    if case == "switch":
        b.check = lambda: rig.engine.settings.update({"trading": {"standing": False}})
    if case == "primary_reconnected":
        b.check = lambda: rig.engine.research.use(b)
    if case == "price_permission_lost":
        b.check = lambda: setattr(b, "execution_quotes", False)
    if case == "role":
        b.check = lambda: rig.engine.settings.update({"team": {"permissions": {"trader": {"jev": False}}}})
    if case == "suspend":
        b.check = lambda: rig.store.portfolio_suspend(g["id"], revoke=False)
    if case == "crossed":
        b.session = {"open": False}
    if case == "changed_offer":
        f.publish(b.now, offers=[f.offer | dict(budget_units=60 * wire.UNIT)])
    if case == "revision":
        f.sign("contract", f.contract | {"source": "4" * 64})
    if case == "corrupt":
        path = f.path / "signals.signed"
        path.write_bytes(path.read_bytes() + b" ")
    if case == "roster":
        f.roster_id = f.sign("roster", f.roster | {"frozen": OPEN - 10.0})
        f.publish(b.now)
    await rig.d.advance_portfolio(event)
    assert not b.attempts and not b.cancelled and not rig.store.portfolio_open()
    assert rig.store.portfolio_position(event["id"])["state"] == "miss"


@pytest.mark.parametrize("reason", ["stop", "target"])
async def test_early_protection_discontinues_buys_and_keeps_the_original_sale_size(rig, reason):
    _, _, ident = await begin(rig, protective=True)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.25)
    b.tick = reason
    row = await tick(rig, ident, 2.1)
    assert row["context"]["trigger"] == reason and row["context"]["exit_last"] == pytest.approx(START + 10.1)
    assert len(b.sent) == 2 and b.sent[-1]["side"] == "sell" and b.sent[-1]["qty"] == "2"
    b.settle(price=99.5)
    end = await tick(rig, ident, 2.4)
    assert end["state"] == "closed" and end["context"]["pnl"] == -1


@pytest.mark.parametrize("what", ["unknown", "lost", "crash", "changed", "regression", "different", "cancel"])
async def test_uncertain_children_keep_shares_and_reservation_until_confirmed(rig, what):
    b = rig.b
    if what in ("unknown", "lost"):
        b.failure = NO_ANSWER
        b.arrives_anyway = what == "unknown"
    if what == "lost":
        feed = Feed(rig.root)
        await authorise(rig.d, feed)
        event = candidate(rig, feed)
        await rig.d.advance_portfolio(event)
        ident = event["id"]
        for t in (2, 6, 70, 150):
            assert (await tick(rig, ident, t))["state"] == "blocked"
        assert len(b.attempts) == 1 and not b.sent and len(b.lookups) == 4
        with pytest.raises(trading.TradingRefused):
            await rig.d.dismiss("NVDA", b.attempts[0]["client_order_id"])
        return
    _, _, ident = await begin(rig)
    if what == "cancel":
        b.cancel_lost = True
        b.settle(1, "partially_filled")
        await tick(rig, ident, 1.2)
        await tick(rig, ident, 9)
        assert b.cancelled == ["local-1"]
        row = await tick(rig, ident, 70)
        assert row["state"] == "blocked"
        summary = portfolio.display(row)["receipt_summary"]
        assert "差额 1 股" in summary and "尚有 1 股未确认最终结果" in summary
        assert "已全部结束" not in summary
        assert len(b.sent) == 1 and len(b.cancelled) == 1
        return
    if what == "crash":
        rig.d.portfolios = portfolio.Board(rig.store, rig.root, b.at())
    if what == "regression":
        b.settle(1, "partially_filled")
        await tick(rig, ident, 0.2)
        b.settle(0, "canceled")
    else:
        k = b.settle()
        if what == "changed":
            k["replaced_by"] = "changed"
        if what == "different":
            k["client_order_id"] = "unrelated"
    row = await tick(rig, ident, 0.6)
    if what in ("changed", "regression", "different"):
        assert row["state"] == "blocked"
        await tick(rig, ident, 72)
        assert len(b.sent) == 1 and not b.cancelled
        assert rules.exposure(rig.store.portfolio_open(), START + 72, DAY)["reserved"] == 500
    else:
        assert row["state"] == "holding" and row["context"]["left"] == 2
        await tick(rig, ident, 6)
        assert len(b.sent) == 1
        await tick(rig, ident, 60)
        assert len(b.sent) == 2 and b.sent[-1]["side"] == "sell"


@pytest.mark.parametrize(
    "other", ["holding", "pending", "revoked", "unavailable", "partial", "rejected", "timeout", "stale"]
)
async def test_fallback_never_crosses_ownership_and_is_never_repeated(rig, other):
    _, g, ident = await begin(rig)
    b = rig.b
    b.settle()
    await tick(rig, ident, 0.4)
    assert rig.store.portfolio_suspend(g["id"], revoke=other == "revoked")
    if other == "holding":
        b.shares["NVDA"] = 20
    if other == "pending":
        b.working.append(dict(symbol="NVDA", id="other", side="buy", shares=4, filled=0))
    if other == "unavailable":
        b.available["NVDA"] = 1
    if other == "stale":
        b.age = 9
    if other == "timeout":
        b.failure = NO_ANSWER
    if other == "rejected":
        b.failure = SourceError("alpaca", "no", 403)
    await tick(rig, ident, 69)
    if other == "partial":
        assert len(b.sent) == 2 and b.sent[1]["qty"] == "2"
        b.settle(1, "canceled")
    for t in (69.2, 70, 74, 115):
        await tick(rig, ident, t)
    assert len(b.attempts) == (2 if other in ("timeout", "rejected", "partial") else 1)
    assert not b.cancelled and rig.store.portfolio_position(ident)["state"] == "blocked"
    if other == "partial":
        summary = portfolio.display(rig.store.portfolio_position(ident))["receipt_summary"]
        assert "差额 1 股" in summary and "已全部结束" in summary and "不能作为可卖数量" in summary


async def test_shared_power_and_distinct_budgets_on_concurrent_symbols(rig):
    a = Feed(rig.root, "a")
    b = Feed(rig.root, "b")
    b.offer.update(symbol="MSFT")
    b.publish(START - 4)
    ga, gb = await authorise(rig.d, a), await authorise(rig.d, b)
    rig.b.power = 1050
    left, right = candidate(rig, a), candidate(rig, b)
    await asyncio.gather(rig.d.advance_portfolio(left), rig.d.advance_portfolio(right))
    assert len(rig.b.sent) == 2 and len(rig.store.portfolio_open()) == 2
    assert {r["grant_id"] for r in rig.store.portfolio_open()} == {ga["id"], gb["id"]}
    assert not rig.board.funds(await rig.b.account())
    assert rig.store.portfolio_suspend(ga["id"], revoke=False)
    rig.b.settle(index=0)
    rig.b.settle(index=1)
    await tick(rig, left["id"], 0.4)
    await tick(rig, right["id"], 0.7)
    b.publish(START + 6)
    rig.b.power = 650
    await tick(rig, left["id"], 6)
    await tick(rig, right["id"], 6)
    assert len(rig.b.sent) == 3 and rig.b.sent[-1]["symbol"] == "MSFT"
    assert not rig.store.portfolio_grant(gb["id"])["paused_at"]


async def test_ledger_blocks_different_symbol_when_cash_is_reserved(rig):
    a = Feed(rig.root, "a")
    b = Feed(rig.root, "b")
    b.offer.update(symbol="MSFT")
    b.publish(START - 4)
    await authorise(rig.d, a)
    await authorise(rig.d, b)
    rig.b.power = 1049
    left, right = candidate(rig, a), candidate(rig, b)
    await asyncio.gather(rig.d.advance_portfolio(left), rig.d.advance_portfolio(right))
    assert len(rig.b.sent) == 1 and len(rig.store.portfolio_open()) == 1


async def test_only_owner_can_act_after_reordering(rig):
    a, b = Feed(rig.root, "oak"), Feed(rig.root, "elm")
    g = await authorise(rig.d, a)
    await authorise(rig.d, b)
    left, right = candidate(rig, a), candidate(rig, b)
    assert rig.board.rank(["oak", "elm", "watch"], 0)
    await rig.d.advance_portfolio(right)
    assert not rig.b.sent
    await rig.d.advance_portfolio(left)
    assert rig.store.portfolio_owner("NVDA")["grant_id"] == g["id"]
    assert rig.board.rank(["elm", "watch", "oak"], 1)
    with pytest.raises(trading.TradingRefused):
        await rig.d.cancel("local-1")
    with pytest.raises(trading.TradingRefused):
        await rig.d.prepare(
            {"symbol": "NVDA"}, dict(type="limit", side="buy", time_in_force="day", shares=1, limit_price=90)
        )
    assert not rig.b.cancelled and len(rig.b.sent) == 1


@pytest.mark.parametrize(
    "winner", ["legacy", "new", "personal", "held", "insufficient", "expired", "distant"]
)
async def test_overlap_with_original_mandate_never_rewrites_it(rig, winner):
    f = Feed(rig.root)
    s = rig.store
    b = rig.b
    s.intraday_create("prior", dict(strategy={"name": "demo"}), {})
    s.intraday_progress("prior", {}, "complete")
    grant = dict(
        id="prior-scope",
        revision=1,
        account_id=b.account_id,
        paper=False,
        terms="0" * 64,
        signed_at=b.at().isoformat(),
    )
    funds = dict(ticket_usd=350, max_shares=3, daily_loss=33, reserve_usd=80)
    assert s.intraday_activate("prior", funds, mandate=grant)
    before = s.intraday_mandate()
    context = dict(
        account_id=b.account_id, paper=False, due=START - 1, ticket=dict(shares=2, limit_price=100.0)
    )
    if winner == "distant":
        context["due"] = START + 100
    if winner != "personal":
        context["mandate_id"] = grant["id"]
    old = dict(
        id="old",
        run_id="prior",
        day=DAY,
        symbol="NVDA",
        state="open" if winner == "held" else "armed",
        context=context,
    )
    s.intraday_add(old)
    await authorise(rig.d, f)
    if winner != "legacy":
        assert rig.board.rank([f.key, "watch"], 0)
    row = candidate(rig, f, START - 1)
    if winner in ("insufficient", "distant"):
        b.power = 575
    if winner == "expired":
        f.publish(START - 1, available=False)
    if winner not in ("held", "personal"):
        snap = await rig.d._account_now("NVDA")
        if winner == "new":
            with pytest.raises(trading.TradingRefused):
                rig.d._watch_priority(old, snap)
        else:
            rig.d._watch_priority(old, snap)
    b.now = START
    await rig.d.advance_portfolio(row)
    assert s.intraday_active()["funding"] == funds and s.intraday_mandate() == before
    assert len(b.sent) == int(winner == "new")
    assert s.intraday_live("old")["state"] == ("miss" if winner == "new" else old["state"])


async def test_only_matching_zero_allows_release_and_does_not_manufacture_proceeds(rig):
    _, grant, ident = await begin(rig)
    rig.b.settle()
    row = await tick(rig, ident, 0.3)
    assert rig.store.portfolio_suspend(grant["id"])
    with pytest.raises(trading.TradingRefused):
        await rig.d.release_portfolio(ident, row["version"], row["symbol"], lambda: True)
    rig.b.shares.clear()
    await rig.d.release_portfolio(ident, row["version"], row["symbol"], lambda: True)
    end = rig.store.portfolio_position(ident)
    assert not rig.store.portfolio_open() and end["state"] == "manual"
    assert not end["context"]["proceeds"] and not end["context"]["sold"]


async def test_holdback_persists_if_exact_child_claim_cannot_be_saved(rig):
    _, _, ident = await begin(rig)
    row = rig.store.portfolio_position(ident)
    before = copy.deepcopy(row["context"])
    assert rig.store.portfolio_step(row, "blocked", before | {"issue": "unknown"})
    assert not rig.store.portfolio_step(row, "closed", before)
    assert rig.store.portfolio_owner("NVDA")["state"] == "blocked"


@pytest.mark.parametrize(
    "flag",
    [
        "stop",
        "target",
        "off",
        "missing",
        "ineligible",
        "partial",
        "burst",
        "locked",
        "nanoseconds",
        "nano_locked",
        "nano_stale",
    ],
)
async def test_sip_cross_requires_prior_book_and_eligible_print(flag):
    def stamp(offset):
        return datetime.fromtimestamp(START + offset, UTC).isoformat()

    def handle(req):
        assert (
            req.method == "GET" and req.url.host == "data.alpaca.markets" and req.url.params["feed"] == "sip"
        )
        if req.url.path.endswith("/trades"):
            px = 102.0 if flag == "target" else 98.0
            tick = dict(t=stamp(0.5), s=7, p=px, c=["Z"] if flag == "ineligible" else ["I"], i=2, x="Q")
            if flag.startswith("nano"):
                tick["t"] = stamp(0.5).replace(".500000", ".500000805")
            extra = (
                [dict(tick, t=stamp(0.7), i=n) for n in range(10, 24)] if flag in ("burst", "locked") else []
            )
            return httpx.Response(
                200,
                json=dict(
                    trades={"ABC": [tick, tick, *extra]},
                    next_page_token="same" if flag == "partial" else None,
                ),
            )
        assert req.url.path.endswith("/quotes") and req.url.params["sort"] == "desc"
        book = {"bp": 100 if flag == "off" else 97, "ap": 103, "bs": 4, "as": 3, "c": ["R"], "t": stamp(0.3)}
        rows = [book]
        if flag.startswith("nano"):
            end = stamp(0.5).replace(".500000", ".500000805")
            assert req.url.params["end"] == end
            # An older book would give the opposite answer. The print itself is too late.
            recent = dict(book, t=end.replace("805+", "804+"), bp=103 if flag == "nano_locked" else 97)
            rows = [dict(book, t=end), recent, dict(book, bp=100 if flag == "nanoseconds" else 97)]
            if flag == "nano_stale":
                rows = [dict(book, t=stamp(-4.5).replace(".500000", ".500000804"))]
        if flag == "locked":
            rows = [dict(book, t=stamp(0.6)), dict(book, bp=103), dict(book, t=stamp(0.2))]
        return httpx.Response(200, json={"quotes": {"ABC": [] if flag == "missing" else rows}})

    http = http_with(handle)
    try:
        source = Alpaca(http, "offline", "fixture")

        async def read():
            return await source.portfolio_tape("ABC", START, START + 1, stop=99.0, target=101.0)

        if flag == "partial":
            with pytest.raises(ValueError):
                await read()
        else:
            result = await read()
            assert result["cross"] == (
                "stop"
                if flag in ("burst", "locked", "nanoseconds")
                else flag
                if flag in ("stop", "target")
                else None
            )
            assert bool(result.get("gap")) == (flag in ("missing", "locked", "nano_stale", "nano_locked"))
            if flag == "nanoseconds":
                assert "500000804" in result["quote_at"] and "500000805" in result["print_at"]
            if flag == "locked":
                assert result["at"] == START + 0.7
            assert result["volume"] == (
                105 if flag in ("burst", "locked") else 0 if flag == "ineligible" else 7
            )
    finally:
        await http.close()


@pytest.mark.parametrize("during", ["lookup", "open", "inspect", "read"])
async def test_atomic_signal_handoff_uses_only_the_new_whole_packet(rig, monkeypatch, during):
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    rig.b.now = START - 1
    file = feed.path / "signals.signed"
    next_file = feed.path / "next"
    # A publisher can withdraw the old nomination while the desk is reading.
    feed.publish(START - 1, offers=[])
    file.replace(next_file)
    feed.publish(START - 2)
    original_open, original_stat = panel.os.open, panel.os.fstat
    original_lookup = panel.Path.lstat
    opened = []

    def lookup(path):
        if path == file and during == "lookup" and next_file.exists():
            with file.open("rb") as old:
                next_file.replace(file)
                return original_stat(old.fileno())
        return original_lookup(path)

    def rotate(path, flags, *args, **kwargs):
        if path == file and not opened and during == "open":
            next_file.replace(file)
        fd = original_open(path, flags, *args, **kwargs)
        if path == file:
            opened.append(fd)
            if len(opened) == 1 and during == "inspect":
                next_file.replace(file)
        return fd

    def reading(fd):
        observed = original_stat(fd)
        if during == "read" and opened == [fd] and next_file.exists():
            next_file.replace(file)
        return observed

    with monkeypatch.context() as patch:
        patch.setattr(panel.Path, "lstat", lookup)
        patch.setattr(panel.os, "open", rotate)
        patch.setattr(panel.os, "fstat", reading)
        items, unavailable = rig.board.candidates(rig.b.at(), True)
    assert not unavailable and not items
    assert len(opened) == (1 if during == "lookup" else 2)
    assert not rig.b.sent


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("twice", "replaced"),
        ("tampered", "packet"),
        ("future", "age"),
        ("old", "age"),
        ("off", "publisher"),
        ("link", "packet"),
    ],
)
async def test_atomic_signal_retry_is_bounded_and_cannot_clear_a_fault(rig, monkeypatch, fault, reason):
    feed = Feed(rig.root)
    await authorise(rig.d, feed)
    file = feed.path / "signals.signed"
    rig.b.now = START
    good = file.read_bytes()
    at = START + {"future": 1, "old": -wire.MAX_AGE - 1}.get(fault, 0)
    feed.publish(at, available=fault != "off")
    packet = file.read_bytes()
    file.write_bytes(good)
    original = panel.os.open
    count = 0

    def rotate(path, flags, *args, **kwargs):
        nonlocal count
        if path == file:
            count += 1
            if count == 1 or fault == "twice":
                replacement = feed.path / "next"
                replacement.write_bytes(packet + b" " if fault == "tampered" else packet)
                if fault == "link":
                    (feed.path / "other").hardlink_to(replacement)
                replacement.replace(file)
        return original(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(panel.os, "open", rotate)
        assert rig.board.candidates(rig.b.at(), True) == ([], {feed.key: reason})
    assert count == (1 if fault == "link" else 2)
    assert not rig.b.sent


async def test_only_failed_program_is_withheld_and_failure_reasons_are_fixed(rig):
    f = Feed(rig.root)
    other = Feed(rig.root, "another")
    for feed in (f, other):
        await authorise(rig.d, feed)
    rig.b.now = START
    assert rig.board.candidates(rig.b.at(), False) == ([], {f.key: "model", other.key: "model"})
    f.publish(START, available=False)
    active, issues = rig.board.candidates(rig.b.at(), True)
    assert [a.grant["strategy"] for a in active] == [other.key]
    assert issues == {f.key: "publisher"}
    f.publish(START)
    assert len(rig.board.candidates(rig.b.at(), True)[0]) == 2
    f.publish(START - 1)
    assert rig.board.candidates(rig.b.at(), True)[1] == {f.key: "replay"}
    f.publish(START, offers=[f.offer | {"budget_units": 2}])
    assert rig.board.candidates(rig.b.at(), True)[1] == {f.key: "offer"}
    f.sign("contract", f.contract | {"close_buffer": 55})
    assert rig.board.candidates(rig.b.at(), True)[1] == {f.key: "terms"}
    assert not rig.b.sent


def test_scheduler_identifies_each_outage_once_and_keeps_the_grant(tmp_path, monkeypatch):
    from threading import Event

    from advisor import api

    b = LocalMarket()
    f = Feed(tmp_path)
    monkeypatch.setattr(api, "utcnow", b.at)
    monkeypatch.setattr(trading, "utcnow", b.at)
    app = service_app(config(tmp_path, password="local-fixture"))
    e, d = app.state.engine, desk_of(app)
    received = Event()
    delivered = []
    original = d.portfolios.candidates
    scans = iter(["off", "off", "good", "old"])

    async def start():
        connect(e, b)
        e.research.account = await b.account()
        e.settings.update({"trading": {"enabled": True, "standing": True}})
        await authorise(d, f)

    def scan(now, models):
        state = next(scans, "old")
        f.publish(b.now - (wire.MAX_AGE + 1 if state == "old" else 0), offers=[], available=state != "off")
        return original(now, models)

    async def record(**data):
        delivered.append(data)
        if len(delivered) == 2:
            received.set()

    monkeypatch.setattr(e, "start", start)
    monkeypatch.setattr(d.portfolios, "candidates", scan)
    monkeypatch.setattr(e, "_deliver_alert", record)
    with TestClient(app):
        assert received.wait(6)
        assert len(delivered) == 2 and all(a["level"] == "urgent" for a in delivered)
        assert "信号源报告当前不可用" in delivered[0]["body"]
        assert "信号已过期" in delivered[1]["body"]
        assert all(f.key in a["body"] and str(tmp_path) not in a["body"] for a in delivered)
        assert not e.store.portfolio_grants()[0]["paused_at"] and not b.attempts


@pytest.mark.parametrize("still_bad", [True, False])
def test_parallel_outage_on_a_holiday_can_only_push_a_fresh_weekday_failure(tmp_path, monkeypatch, still_bad):
    from threading import Event

    from advisor import api
    from advisor import engine as engine_module

    clock = [datetime(2026, 2, 16, 10, tzinfo=MARKET_TZ)]  # Washington's Birthday
    monkeypatch.setattr(api, "utcnow", lambda: clock[0])
    monkeypatch.setattr(engine_module, "utcnow", lambda: clock[0])
    app = service_app(config(tmp_path, password="local-fixture"))
    e, desk = app.state.engine, desk_of(app)
    pushes, seen, ready = [], [], Event()

    async def start():
        e.settings.update({"channels": {"bark": {"enabled": True}}})

    async def dispatch(channels, message, **kwargs):
        pushes.append((clock[0], message))
        return {"bark": "ok"}

    def scan(now, models):
        if len(seen) == 1:
            clock[0] = datetime(2026, 2, 17, 4, tzinfo=MARKET_TZ)
        if len(seen) >= 3:
            ready.set()
        seen.append(now)
        return [], {"example": "age"} if now.day == 16 or still_bad else {}

    monkeypatch.setattr(e, "start", start)
    monkeypatch.setattr(engine_module, "dispatch", dispatch)
    monkeypatch.setattr(desk.portfolios, "candidates", scan)
    with TestClient(app):
        assert ready.wait(8)
        alerts = list(reversed(e.store.alerts()))
        assert len(alerts) == 1 + still_bad
        assert "信号已过期" in alerts[0]["body"] and "held" in alerts[0]["deliveries"]
        assert len(pushes) == int(still_bad)
        if still_bad:
            assert pushes[0][0].day == 17 and alerts[1]["deliveries"] == {"bark": "ok"}


def test_a_displaced_read_alerts_only_once_it_outlasts_a_packet(tmp_path, monkeypatch):
    """One slow rename can defeat both reads of a scan. Buys wait at once, the reader hears of it only
    when no stable version turned up for as long as a signal packet stays valid."""
    from threading import Event

    from advisor import api

    b = LocalMarket()
    f = Feed(tmp_path)
    # What each scan finds, and the seconds until the next one.
    steps = [
        ("off", 1),  # alerts: the publisher says so itself
        ("moving", 1),  # a passing collision is no new cause
        ("off", 1),  # nor does it make the same outage a new one
        ("good", 1),
        ("moving", wire.MAX_AGE - 0.5),
        ("moving", 1),
        ("good", 1),  # a stable read starts the count over
        ("moving", wire.MAX_AGE - 1),
        ("broken", 1),  # alerts: in its own words. It has not seen the file, so the count starts over
        ("moving", wire.MAX_AGE - 1),
        ("moving", 1),
        ("moving", 1),  # alerts: it has lasted
        ("moving", 1),  # once
    ]
    clock, scanned, alerts, done = [1000.0], [], [], Event()
    monkeypatch.setattr(api, "utcnow", b.at)
    monkeypatch.setattr(trading, "utcnow", b.at)
    monkeypatch.setattr(api, "monotonic", lambda: clock[0])
    app = service_app(config(tmp_path, password="local-fixture"))
    e, d = app.state.engine, desk_of(app)
    original, read = d.portfolios.candidates, wire._read

    async def start():
        connect(e, b)
        e.research.account = await b.account()
        e.settings.update({"trading": {"enabled": True, "standing": True}})
        await authorise(d, f)

    def displaced(root, filename, *rest):
        if filename == "signals.signed":
            raise panel.Replaced("replaced")
        return read(root, filename, *rest)

    def scan(now, models):
        if len(scanned) == len(steps):
            done.set()
            return [], {}
        state, pause = steps[len(scanned)]
        if state == "broken":
            scanned.append(([], {}))
            clock[0] += pause
            raise RuntimeError("scan")
        f.publish(b.now, offers=[], available=state != "off")
        with monkeypatch.context() as patch:
            if state == "moving":
                patch.setattr(wire, "_read", displaced)
            scanned.append(original(now, models))
        clock[0] += pause
        return scanned[-1]

    def raised(**data):
        alerts.append((len(scanned) - 1, data["level"], data["body"]))
        return asyncio.sleep(0)

    monkeypatch.setattr(e, "start", start)
    monkeypatch.setattr(d.portfolios, "candidates", scan)
    monkeypatch.setattr(e, "raise_alert", raised)
    with TestClient(app):
        assert done.wait(15)
    why = {"off": {f.key: "publisher"}, "moving": {f.key: "replaced"}, "good": {}, "broken": {}}
    assert scanned == [([], why[state]) for state, _ in steps]
    assert [(at, level) for at, level, _ in alerts] == [(0, "urgent"), (8, "urgent"), (11, "urgent")]
    said = ("信号源报告当前不可用", "并行策略读取异常", "读取期间文件发生替换")
    assert all(words in body for words, (_, _, body) in zip(said, alerts, strict=True))
    assert not b.attempts


def _rollover(feed, now, **changes):
    day = datetime.fromtimestamp(now, MARKET_TZ).date()
    state = dict(
        contract=feed.revision,
        session=str(day),
        roster="0" * 64,
        written=float(now),
        offers=[],
        available=False,
    )
    feed.sign("signals", state | changes)


@pytest.mark.parametrize("kind", ["time", "signature", "model", "changed", "locked", "open", "invalid"])
async def test_waiting_for_the_new_roster_never_admits_an_offer_or_masks_an_error(rig, kind):
    if kind == "open":
        feed, _, ident = await begin(rig)
    else:
        feed = Feed(rig.root)
        await authorise(rig.d, feed)
        feed.publish(START, offers=[])
        rig.b.now = START
        assert rig.board.candidates(rig.b.at(), True) == ([], {})
    sent = list(rig.b.attempts)
    midnight = OPEN + 86400 - 34200
    rig.b.now = midnight
    feed.publish(midnight - 1, offers=[])
    stamp = rig.b.at()
    if kind == "open":
        assert rig.store.portfolio_position(ident)
        assert rig.board.candidates(stamp, True)[1][feed.key] == "roster_open"
        _rollover(feed, midnight)
        assert rig.board.candidates(stamp, True)[1][feed.key] == "roster_open"
    else:
        assert rig.board.candidates(stamp, True) == ([], {feed.key: "waiting"})
        _rollover(feed, midnight)
        assert rig.board.candidates(stamp, True) == ([], {feed.key: "waiting"})
        # Waiting is never a live bulletin or a way of committing a roster.
        with pytest.raises(wire.Unavailable):
            wire.bulletin(rig.root, wire.program(rig.root, feed.key, stamp), stamp)
        assert not rig.store.scalar("SELECT 1 FROM portfolio_sessions WHERE day=?", ("2026-02-13",))
        if kind == "time":
            for z in (-wire.MAX_AGE - 0.01, 0.01):
                _rollover(feed, midnight, written=midnight + z)
                assert rig.board.candidates(stamp, True)[1][feed.key] == "age"
        elif kind == "signature":
            path = feed.path / "signals.signed"
            path.write_bytes(b"x" + path.read_bytes()[1:])
        elif kind == "changed":
            _rollover(feed, midnight, contract="d" * 64)
        elif kind == "locked":
            assert rig.store.portfolio_session(feed.key, "2026-02-13", feed.revision, "e" * 64)
        elif kind == "invalid":
            _rollover(feed, midnight, offers=[feed.offer])
        active, why = rig.board.candidates(stamp, kind != "model")
        assert not active and why[feed.key] != "waiting"
    assert rig.b.attempts == sent


@pytest.mark.parametrize(
    ("day", "hour", "minute", "status"),
    [
        (13, 3, 59, "waiting"),
        (13, 4, 0, "roster"),
        (14, 10, 0, "waiting"),
        (15, 20, 0, "waiting"),
        (16, 4, 0, "waiting"),  # Washington's Birthday
        (17, 4, 0, "roster"),
    ],
)
async def test_new_roster_alert_deadline_is_local_and_survives_restart(rig, day, hour, minute, status):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    rig.b.now = START
    f.publish(START, offers=[])
    assert rig.board.candidates(rig.b.at(), True) == ([], {})
    when = datetime(2026, 2, day, hour, minute, tzinfo=MARKET_TZ)
    _rollover(f, when.timestamp())
    board = portfolio.Board(rig.store, rig.root, when)
    assert board.candidates(when.astimezone(UTC), True) == ([], {f.key: status})
    card = next(x for x in board.view(when)["strategies"] if x["key"] == f.key)
    assert card["verified"] and card["grant"] and not card["available"]
    assert card["roster_status"] == status
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == 1
    # Even a correctly signed past list has to be exactly the one on record.
    f.sign("roster", f.roster | {"frozen": OPEN - 130.0})
    assert board.candidates(when, True) == ([], {f.key: "replay"})
    assert not rig.b.attempts


async def test_weekend_before_first_session_checks_a_signed_empty_roster_and_real_faults(rig):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    saturday = datetime(2026, 2, 14, 13, 0, tzinfo=MARKET_TZ)
    _rollover(f, saturday.timestamp())
    assert rig.board.candidates(saturday, True) == ([], {f.key: "waiting"})
    assert not rig.store.portfolio_latest_session(f.key)
    # A damaged file is never just a calendar delay.
    (f.path / "roster.signed").write_bytes(b"damaged")
    assert rig.board.candidates(saturday, True) == ([], {f.key: "packet"})
    assert not rig.b.attempts


async def test_midnight_during_a_read_withholds_both_days_and_never_masks_clock_rollback(rig):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    before = datetime(2026, 2, 12, 23, 59, 59, 980000, tzinfo=MARKET_TZ)
    after = before + timedelta(milliseconds=40)
    f.publish(before.timestamp(), offers=[])
    assert rig.board.candidates(before, True) == ([], {})
    rig.board.clock = lambda: after
    assert rig.board.candidates(before, True) == ([], {f.key: "waiting"})
    rig.board.clock = lambda: before
    assert rig.board.candidates(after, True) == ([], {f.key: "clock"})
    rig.board.clock = lambda: after
    current = f.sign("roster", f.roster | {"session": str(after.date()), "frozen": after.timestamp()})
    _rollover(f, after.timestamp(), available=True, roster=current)
    assert rig.board.candidates(before, True) == ([], {f.key: "clock"})
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == 1
    assert not rig.b.attempts


async def test_swapping_in_a_new_roster_alone_cannot_lock_or_reopen_the_session(rig):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    rig.b.now = START
    f.publish(START, offers=[])
    assert rig.board.candidates(rig.b.at(), True) == ([], {})
    when = datetime(2026, 2, 13, 1, 12, tzinfo=MARKET_TZ)
    at = when.timestamp()
    _rollover(f, at - 1)
    today = f.roster | {"session": str(when.date()), "frozen": at}
    f.sign("roster", today | {"frozen": at + 30})
    assert rig.board.candidates(when, True)[1][f.key] != "waiting"
    f.sign("roster", today | {"groups": [dict(code="wrong", symbols=["ABC"])]})
    assert rig.board.candidates(when, True)[1][f.key] != "waiting"
    current = f.sign("roster", today)
    assert rig.board.candidates(when, True) == ([], {f.key: "waiting"})
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == 1
    late = when + timedelta(seconds=wire.MAX_AGE + 1)
    _rollover(f, late.timestamp())
    assert rig.board.candidates(late, True) == ([], {f.key: "binding"})
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == 1
    when = late
    at = when.timestamp()
    # With today's list bound, an explicit failure is no longer a missing list.
    _rollover(f, at, roster=current)
    assert rig.board.candidates(when, True) == ([], {f.key: "publisher"})
    _rollover(f, at, available=True, roster=current)
    assert rig.board.candidates(when, True) == ([], {})
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == 2
    card = next(x for x in rig.board.view(when)["strategies"] if x["key"] == f.key)
    assert card["available"] and card["roster_status"] is None
    _rollover(f, at)
    assert rig.board.candidates(when, True) == ([], {f.key: "replay"})
    assert not rig.b.attempts


def test_roster_wait_across_midnight_cannot_consume_an_outage_alert(tmp_path, monkeypatch):
    from threading import Event

    from advisor import api

    b = LocalMarket()
    f = Feed(tmp_path)
    monkeypatch.setattr(api, "utcnow", b.at)
    monkeypatch.setattr(trading, "utcnow", b.at)
    app = service_app(config(tmp_path, password="local-fixture"))
    e, d = app.state.engine, desk_of(app)
    done = Event()
    delivered = []
    original = d.portfolios.candidates
    midnight = OPEN + 86400 - 34200
    deadline = midnight + 4 * 3600
    scans = iter(
        [
            midnight - 1,
            midnight,
            midnight + 1,
            midnight + 2,
            midnight + 3,
            deadline - 1,
            deadline,
            deadline + 1,
            deadline + 2,
            deadline + 3,
        ]
    )

    async def start():
        connect(e, b)
        e.research.account = await b.account()
        e.settings.update({"trading": {"enabled": True, "standing": True}})
        await authorise(d, f)
        b.now = next(scans)
        f.publish(b.now, offers=[])

    def scan(now, models):
        if b.now > midnight:
            stale = b.now in (midnight + 2, deadline - 1, deadline + 2)
            _rollover(f, b.now, written=float(b.now - (10 if stale else 0)))
            if b.now == deadline + 1:
                (f.path / "signals.signed").write_bytes(b"bad signature")
        result = original(now, models)
        b.now = next(scans, deadline + 4)
        if b.now == deadline + 4:
            done.set()
        return result

    async def record(**data):
        delivered.append(data)

    monkeypatch.setattr(e, "start", start)
    monkeypatch.setattr(d.portfolios, "candidates", scan)
    monkeypatch.setattr(e, "_deliver_alert", record)
    with TestClient(app):
        assert done.wait(8)
        assert [x["level"] for x in delivered] == ["urgent"] * 4
        assert "信号已过期" in delivered[0]["body"]
        assert "信号已过期" in delivered[1]["body"]
        assert "新名单" in delivered[2]["body"]
        assert "签名、格式" in delivered[3]["body"]
        assert not e.store.portfolio_grants()[0]["paused_at"] and not b.attempts


@pytest.mark.parametrize(
    "during", ["between", "replace", "tamper", "repeat", "offer", "aging", "pending", "regular", "bad_signal"]
)
async def test_roster_handoff_must_obtain_one_bound_pair_before_the_open(rig, monkeypatch, during):
    f = Feed(rig.root)
    await authorise(rig.d, f)
    f.publish(START, offers=[])
    rig.b.now = START
    assert rig.board.candidates(rig.b.at(), True) == ([], {})
    when = (
        datetime(2026, 2, 13, 9, 30, tzinfo=MARKET_TZ)
        if during == "regular"
        else datetime(2026, 2, 13, 1, 12, tzinfo=MARKET_TZ)
    )
    at = when.timestamp()
    _rollover(f, at - 1)
    calls = 0
    original = wire._read

    def exchange(root, filename, limit, key):
        nonlocal calls
        old = original(root, filename, limit, key)
        if filename != "roster.signed":
            return old
        calls += 1
        if calls == 1:
            roster = f.sign("roster", f.roster | {"session": str(when.date()), "frozen": at})
            if during != "pending":
                _rollover(f, at, roster=roster, available=True, offers=[f.offer] if during == "offer" else [])
            if during == "bad_signal":
                (f.path / "signals.signed").write_bytes(b"bad signature")
            if during == "tamper":
                (f.path / filename).write_bytes(b"damaged")
            if during != "between":
                raise panel.Replaced("replaced")
        if during == "repeat":
            raise panel.Replaced("replaced")
        return old

    monkeypatch.setattr(wire, "_read", exchange)
    rig.board.clock = lambda: (
        when + timedelta(seconds=wire.MAX_AGE + 1 if during == "aging" and calls == 2 else 0)
    )
    accepted, issues = rig.board.candidates(when, True)
    why = {
        "regular": "replaced",
        "bad_signal": "packet",
        "tamper": "packet",
        "repeat": "replaced",
        "offer": "replaced",
        "aging": "age",
        "pending": "waiting",
    }.get(during)
    assert not accepted and not rig.b.attempts
    assert issues == ({f.key: why} if why else {})
    assert calls == (1 if during in ("offer", "regular", "bad_signal") else 2)
    assert rig.store.scalar("SELECT count(*) FROM portfolio_sessions") == (1 if why else 2)


def test_signed_bulletin_uses_time_after_read_without_allowing_future_or_stale_data(tmp_path):
    feed = Feed(tmp_path, "pine")
    scan = datetime.fromtimestamp(START - 2, UTC)
    p = wire.program(tmp_path, "pine", scan)
    feed.publish(scan.timestamp() + 0.001)
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, scan, clock=lambda: scan)
    msg = wire.bulletin(tmp_path, p, scan, clock=lambda: scan + timedelta(milliseconds=2))
    assert msg.written == scan.timestamp() + 0.001
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, scan, clock=lambda: scan + timedelta(seconds=wire.MAX_AGE + 1))
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, scan, clock=lambda: scan - timedelta(seconds=2))


def test_a_quote_mark_benchmark_cannot_be_authorised_even_with_a_signed_contract(tmp_path):
    feed = Feed(tmp_path, "demo")
    now = datetime.fromtimestamp(START, UTC)
    assert wire.program(tmp_path, feed.key, now)
    feed.profile["policy"] = panel.MARK_POLICY
    body = wire.canonical(feed.profile)
    (feed.path / "profile.json").write_bytes(body)
    feed.contract.update(profile=wire.digest(body), policy=panel.MARK_POLICY)
    feed.sign("contract", feed.contract)
    with pytest.raises(ValueError, match="ineligible contract"):
        wire.program(tmp_path, feed.key, now)


def test_read_paths_isolate_installed_programs_and_reject_disguised_files(tmp_path):
    main = Feed(tmp_path, "primary")
    other = Feed(tmp_path, "pine")
    mirror = panel.directory_for(tmp_path, "alias")
    mirror.symlink_to(other.path, target_is_directory=True)
    assert panel.installed(tmp_path) == ["primary", "pine"]
    when = datetime.fromtimestamp(START - 2, UTC)
    p = wire.program(tmp_path, "pine", when, check_history=True)
    assert p.revision == other.revision and wire.bulletin(tmp_path, p, when).written == START - 4
    assert wire.program(tmp_path, "primary", when).revision == main.revision
    for key in ("..", "watch", "alias", "x/../pine", "PINE"):
        with pytest.raises((OSError, ValueError)):
            wire.program(tmp_path, key, when)
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, when + timedelta(seconds=10))
    other.publish(START - 3, offers=[other.offer | dict(side="sell")])
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, when)
    other.publish(START - 3, offers=[other.offer | dict(symbol="OTHER")])
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, when)
    (other.path / "signals.signed").write_bytes((main.path / "signals.signed").read_bytes())
    with pytest.raises(ValueError):
        wire.bulletin(tmp_path, p, when)


def test_separately_approved_clock_through_the_real_http_adapter_and_ledger(tmp_path, monkeypatch):
    """In-process HTTP only. Check the app's scheduler, transport shapes and receipt attribution together."""
    import json
    import time

    from test_service import AlpacaApi

    from advisor import api
    from advisor import engine as engine_module
    from advisor.sources import alpaca

    instant = START - 10

    def clock():
        return datetime.fromtimestamp(instant, UTC)

    rows = {}
    sent = []
    pushes = []

    async def deliver(channels, message, **how):
        pushes.append(message)
        return dict.fromkeys(channels, "ok")

    monkeypatch.setattr(engine_module, "dispatch", deliver)
    fixture = AlpacaApi()
    feed = Feed(tmp_path, protective=True)

    def http_only(req):
        assert req.url.host == "offline.invalid"
        path = req.url.path
        if req.method == "POST" and path == "/v2/orders":
            ticket = json.loads(req.content)
            row = fixture._order(ticket)
            assert ticket["time_in_force"] == "day"
            assert ticket["client_order_id"].startswith("clip-")
            sent.append(ticket)
            row.update(
                filled_qty=row["qty"],
                status="filled",
                filled_at=clock().isoformat(),
                filled_avg_price="100" if ticket["side"] == "buy" else "99.50",
            )
            rows[row["id"]] = row
            return httpx.Response(200, json=row)
        assert req.method == "GET"
        if path.startswith("/v2/orders/"):
            return httpx.Response(200, json=rows[path.rsplit("/", 1)[1]])
        if path == "/v2/account":
            return httpx.Response(
                200, json={"id": "test-1357", "buying_power": "24000", "equity": "100000", "cash": "24000"}
            )
        if path == "/v2/positions":
            held = sum(int(o["filled_qty"]) * (1 if o["side"] == "buy" else -1) for o in rows.values())
            record = dict(
                symbol="NVDA",
                asset_class="us_equity",
                qty=str(held),
                qty_available=str(held),
                avg_entry_price="100.0",
                market_value=str(held * 100),
            )
            return httpx.Response(200, json=[record] if held else [])
        if path == "/v2/calendar":
            return httpx.Response(200, json=[{"date": DAY, "open": "09:30", "close": "16:00"}])
        if path == "/v2/orders":
            return httpx.Response(200, json=[])
        if path == "/v2/clock":
            return httpx.Response(200, json={"is_open": True})
        if path == "/v2/stocks/snapshots":
            when = clock().isoformat()
            quote = {"t": when, "bp": 99.99, "ap": 100.01, "as": 120, "bs": 130, "c": ["R"]}
            return httpx.Response(
                200, json={"NVDA": {"latestTrade": {"p": 100, "t": when}, "latestQuote": quote}}
            )
        if path == "/v2/stocks/trades":
            return httpx.Response(200, json={"trades": {}})
        raise AssertionError(path)

    monkeypatch.setattr(trading, "utcnow", clock)
    monkeypatch.setattr(api, "utcnow", clock)
    monkeypatch.setattr(engine_module, "utcnow", clock)
    monkeypatch.setattr("advisor.store.utcnow", clock)
    monkeypatch.setattr(alpaca, "DATA_URL", "https://offline.invalid")
    monkeypatch.setattr(alpaca, "LIVE_URL", "https://offline.invalid")
    http = http_with(http_only)
    service = Alpaca(http, "test-id", "fixture")
    app = service_app(config(tmp_path, password="local-fixture"))
    e = app.state.engine

    async def start():
        connect(e, service)
        e.research.account = await service.account()
        e.settings.update({"trading": {"enabled": True, "standing": True}})
        e.settings.update({"alerts": {"quiet_enabled": False}, "channels": {"email": {"enabled": True}}})

    monkeypatch.setattr(e, "start", start)

    def until(ok):
        end = time.monotonic() + 5
        while not ok():
            assert time.monotonic() < end, (sent, e.store.portfolio_today(DAY))
            time.sleep(0.04)

    url = "/api/intraday/portfolios/demo/"
    try:
        with TestClient(app) as c:
            assert c.post("/api/login", json={"password": "local-fixture"}).status_code == 200
            terms = c.post(url + "preview", json=dict(funding=FUNDS.model_dump(), revision=feed.revision))
            assert terms.status_code == 200, terms.text
            preview = terms.json()
            assert not sent and not e.store.portfolio_grants()
            result = c.post(
                url + "authorise",
                json=dict(
                    confirmation=preview["confirmation"],
                    answer=preview["challenge"],
                    confirmed=True,
                    password="local-fixture",
                ),
            )
            assert result.status_code == 200, result.text
            # A new opportunity observed after approval, no foreground tab or order request.
            feed.publish(START)
            instant = START
            until(lambda: e.store.portfolio_open() and e.store.portfolio_open()[0]["state"] == "holding")
            assert len(sent) == 1 and sent[0]["qty"] == "2" and sent[0]["type"] == "limit"
            until(lambda: sum("NVDA" in a["title"] for a in e.store.alerts()) >= 2)
            assert not any("NVDA" in m.title for m in pushes)
            feed.publish(START + 19)
            instant = START + 19
            until(lambda: any("建仓结束" in m.body for m in pushes))
            feed.publish(START + 60)
            instant = START + 60
            until(lambda: not e.store.portfolio_open())
            [result] = c.get(url + "ledger").json()["rows"]
            assert result["state"] == "closed" and result["left"] == 0 and result["pnl"] == -1.0
            assert len(sent) == 2 and sent[-1]["side"] == "sell" and sent[-1]["type"] == "market"
            assert [k["order"] for k in result["children"]] == list(rows)
            until(lambda: any("平仓" in m.body for m in pushes))
            alerts = c.get("/api/alerts").json()["items"]
            levels = [a["level"] for a in reversed(alerts) if "NVDA" in a["title"]]
            # The clock went straight past three buy slices, which the entry's result says too.
            assert levels == ["info", "info", "urgent", "info", "notice"]
            assert [m.level for m in pushes if "NVDA" in m.title] == ["urgent", "notice"]
            recorded = [a for a in e.store.alerts() if a["portfolio_id"] == result["id"]]
            assert len(recorded) == len(levels) and not any(a["symbol"] for a in recorded)
            assert recorded[0]["title"].startswith("已平仓｜")
            assert recorded[-1]["title"].startswith("系统跟踪中｜")
            path = "/api/intraday/portfolios/positions/"
            record = c.get(path + result["id"])
            assert record.json() == result and "no-store" in record.headers["cache-control"]
            assert c.get(path + "missing").status_code == 404
            c.cookies.clear()
            assert c.get(path + result["id"]).status_code == 401
            assert len(sent) == 2
    finally:
        asyncio.run(http.close())


def test_explicit_account_bound_doors_and_observation_alone_never_calls_broker(tmp_path, monkeypatch):
    a = Feed(tmp_path, "primary")
    f = Feed(tmp_path, "pine")
    b = LocalMarket()
    monkeypatch.setattr(trading, "utcnow", b.at)
    from advisor import api

    monkeypatch.setattr(api, "utcnow", b.at)
    url = "/api/intraday/portfolios"
    app = service_app(config(tmp_path, password="for-this-test"))
    e = app.state.engine
    with TestClient(app) as client:
        assert client.get(url).status_code == 401
        assert client.post("/api/login", json={"password": "for-this-test"}).status_code == 200
        connect(e, b)
        e.research.account = asyncio.run(b.account())
        e.settings.update({"trading": {"standing": True, "enabled": True}})
        before = b.calls
        result = client.get(url)
        assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
        assert result.json()["priority"]["keys"] == ["watch", "primary", "pine"]
        assert client.get("/api/intraday/portfolio?key=pine").json()["key"] == f.key
        assert client.get("/api/intraday/portfolio").json()["key"] == a.key
        assert client.get("/api/intraday/portfolio?key=..").status_code == 404
        assert client.get(url + "/pine/ledger").json() == {"rows": [], "more": False}
        assert not e.store.portfolio_grants() and b.calls == before
        rank = dict(revision=0, keys=["pine", "primary", "watch"], confirmed=True)
        assert client.post(url + "/priority", json=rank).status_code == 200
        assert client.post(url + "/priority", json=rank).status_code == 409
        settings = dict(funding=FUNDS.model_dump(), revision=f.revision)
        preview = client.post(url + "/pine/preview", json=settings)
        assert preview.status_code == 200, preview.text
        p = preview.json()
        assert not e.store.portfolio_grants()
        body = dict(confirmation=p["confirmation"], answer=p["challenge"], confirmed=True)
        assert client.post(url + "/pine/authorise", json=body).status_code == 422
        assert client.post(url + "/pine/authorise", json=body | dict(password="wrong")).status_code == 403
        assert not e.store.portfolio_grants()
        body["password"] = "for-this-test"
        invalid = client.post(url + "/pine/authorise", json=body | dict(confirmed=False))
        assert invalid.status_code == 422 and body["password"] not in invalid.text
        assert client.post(url + "/primary/authorise", json=body).status_code == 409
        assert client.post(url + "/pine/authorise", json=body).status_code == 200
        assert client.post(url + "/pine/authorise", json=body).status_code == 409
        assert not b.sent and desk_of(app)._store.portfolio_grants()[0]["strategy"] == "pine"
        control = dict(grant=e.store.portfolio_grants()[0]["id"], action="pause", confirmed=True)
        assert client.post(url + "/pine/control", json=control).status_code == 200
        assert client.post(url + "/primary/control", json=control | dict(action="revoke")).status_code == 409
        e.apply_settings({"trading": {"standing": False}})
        assert not e.store.portfolio_grants()
