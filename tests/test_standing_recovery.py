"""Restart on the same SQLite file, with only the original fake broker remembering the send."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
import test_service as service

from advisor.engine import Engine
from advisor.trading import Desk, TradingRefused
from advisor.util import iso, parse_iso

engine = service.engine
session_open = service.session_open


class Interrupted(BaseException):
    """Stop at the persistence boundary without running an ordinary rejection handler."""


@asynccontextmanager
async def reopened(config, broker):
    fresh = Engine(config)
    try:
        service.connect(fresh, broker)
        desk = Desk(fresh.store, fresh.settings, fresh.research, lambda: True)
        fresh.planner.execute, fresh.planner.ended = desk.fire, desk.ended
        yield fresh, desk
    finally:
        await fresh.stop()


async def target_order(engine):
    broker, desk, watch, advisory = await service.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    target = (await engine.stock("NVDA"))["plan"]["targets"][0]
    await service.confirmed_for(engine, desk, watch, target)
    service.priced(engine, target["price"] + 0.5)
    return broker, desk, advisory["id"]


@pytest.mark.parametrize(
    "cut, initial, final, sent, urgent",
    [
        ("claim_standing", "failed", "failed", 0, 1),
        ("open_order", "unknown", "unknown", 0, 1),
        ("submit_order", "unknown", "unfilled", 1, 3),
        ("before_receipt", "unknown", "unfilled", 1, 3),
        ("settle_order", "fired", "unfilled", 1, 2),
        ("settle_standing", "fired", "unfilled", 1, 2),
    ],
)
async def test_interrupted_order_is_only_read_after_two_restarts(
    engine,
    session_open,
    monkeypatch,
    cut,
    initial,
    final,
    sent,
    urgent,
):
    broker, desk, aid = await target_order(engine)
    if cut == "submit_order":
        send = broker.submit_order

        async def interrupt(request):
            await send(request)
            raise Interrupted

        monkeypatch.setattr(broker, cut, interrupt)
    else:
        method = "settle_order" if cut == "before_receipt" else cut
        original = getattr(engine.store, method)

        def interrupt(*args, **kwargs):
            if cut != "before_receipt":
                original(*args, **kwargs)
            raise Interrupted

        monkeypatch.setattr(engine.store, method, interrupt)
    with pytest.raises(Interrupted):
        await desk.fire("NVDA", aid, "t1", "due")
    key = engine.store.standing("NVDA")[0]["client_order_id"]
    if sent:
        broker.known[key] |= {"status": "expired", "filled": 0, "shares": 20}
    for expected in (initial, final):
        async with reopened(engine.config, broker) as (fresh, desk):
            assert fresh.store.standing("NVDA")[0]["status"] == expected
            await fresh.research.refresh_portfolio()
            await fresh.planner.follow()  # no orders page or client id
            assert fresh.store.standing("NVDA")[0]["status"] == final
            assert await desk.fire("NVDA", aid, "t1", "due") is None
            assert len([a for a in fresh.store.alerts() if a["level"] == "urgent"]) == urgent
            if final == "unknown":
                with pytest.raises(TradingRefused) as blocked:
                    await desk.prepare(fresh.store.watch("NVDA"), service.BUY)
                assert blocked.value.status == 409
            assert len(broker.sent) == sent and not broker.cancelled and not broker.replaced


@pytest.mark.parametrize(
    "manual,filled,expected",
    [(None, 0, "waiting"), ("done", 0, "done"), ("skipped", 0, "skipped"), (None, 3, "done")],
)
async def test_terminal_result_survives_a_second_crash_inside_plan_and_alert_transaction(
    engine,
    session_open,
    monkeypatch,
    manual,
    filled,
    expected,
):
    broker, desk, aid = await target_order(engine)
    await engine.planner.watch(["NVDA"])
    key = broker.sent[0]["client_order_id"]
    assert engine.store.plan_states(aid)["t1"]["done_by"] == key
    if manual:
        engine.planner.settle("NVDA", "t1", manual)
        assert engine.store.plan_states(aid)["t1"]["done_by"] is None
    broker.known[key] |= {"status": "expired", "shares": 20}
    await engine.planner.follow(key)  # missing cumulative quantity is not zero
    assert engine.store.standing("NVDA")[0]["status"] == "fired"
    broker.known[key]["filled"] = filled
    await desk.ended(key)  # interruption before the planner sees the receipt
    assert engine.store.standing_ends()
    before = len(engine.store.alerts())
    for crash in (True, False, False):
        async with reopened(engine.config, broker) as (fresh, _):
            if crash:
                persist = fresh.store.add_alert

                def fail(alert, persist=persist):
                    persist(alert)
                    raise Interrupted

                monkeypatch.setattr(fresh.store, "add_alert", fail)
                with pytest.raises(Interrupted):
                    await fresh.planner.follow()
                assert fresh.store.standing_ends()
            else:
                await fresh.planner.follow()  # no account refresh yet
                assert not fresh.store.standing_ends()
            assert fresh.store.plan_states(aid)["t1"]["status"] == ((manual or "done") if crash else expected)
            assert len(fresh.store.alerts()) == before + int(not crash)
            assert len(broker.sent) == 1


@pytest.mark.parametrize("since", ["restart", "new plan", "own mark"])
async def test_an_order_an_earlier_release_sent_gives_its_step_back(engine, session_open, since):
    """That release noted neither the order on the step nor a stage on the order. It marked the
    step as the order went, so a mark the reader made well after that is theirs and stays."""
    broker, _, aid = await target_order(engine)
    await engine.planner.watch(["NVDA"])
    [sold] = broker.sent
    store = engine.store
    store.execute("UPDATE plan_steps SET done_by=NULL")
    store.execute("UPDATE standing_orders SET notice=NULL")
    if since == "new plan":
        service.priced(engine, store.advisory(aid)["price"])
        aid = (await engine.analyst.analyse(store.watch("NVDA"), trigger="manual", news_ids=[]))["id"]
    if since == "own mark":
        went = parse_iso(store.standing("NVDA")[0]["settled_at"]) - timedelta(minutes=5)
        store.execute("UPDATE standing_orders SET settled_at=?", (iso(went),))
        engine.planner.settle("NVDA", "t1", "done")
    assert store.plan_states(aid)["t1"]["status"] == "done"
    broker.known[sold["client_order_id"]] |= {"status": "expired", "filled": 0, "shares": 20}
    async with reopened(engine.config, broker) as (fresh, _):
        await fresh.research.refresh_portfolio()
        await fresh.planner.follow()
        await fresh.planner.follow()
        assert fresh.store.standing("NVDA")[0]["status"] == "unfilled"
        step = fresh.store.plan_states(aid)["t1"]["status"]
        assert step == ("done" if since == "own mark" else "waiting")
        [alert] = [row for row in fresh.store.alerts() if "到期作废" in row["title"]]
        assert ("恢复为等待" in alert["body"]) is (since != "own mark")
        assert len(broker.sent) == 1


async def test_approval_is_polled_by_original_account_then_followed_by_approval_reference(engine):
    _, desk, watch, advisory = await service.a_live_plan(engine)
    broker = service.ApprovalBroker()
    engine.research.attach(broker)
    await engine.research.refresh_portfolio()
    engine.settings.update({"trading": {"standing": True}})
    terms = engine.planner.standing_terms("NVDA", "b1", "due")
    shown = await desk.prepare_standing(watch, service.BUY, step_id="b1", branch="due", **terms)
    desk.authorise(watch, shown["confirmation"])
    engine.store.mark_step(advisory["id"], "NVDA", "b1", status="due")
    await desk.fire("NVDA", advisory["id"], "b1", "due")
    key = broker.sent[0]["client_order_id"]
    async with reopened(engine.config, broker) as (fresh, desk):
        broker.paper = False
        await fresh.research.refresh_portfolio()
        await fresh.planner.follow()
        assert not broker.approval_lookups
        broker.paper = True
        await fresh.research.refresh_portfolio()
        await fresh.planner.follow()
        assert fresh.store.order(key)["status"] == "awaiting_approval"
        broker.receipt = {"id": "broker-order", "status": "accepted"}
        await fresh.planner.follow("approval-1")
        assert fresh.store.order(key)["broker_order_id"] == "broker-order"
    async with reopened(engine.config, broker) as (fresh, _):
        await fresh.research.refresh_portfolio()
        broker.known["approval-1"] = {"id": "broker-order", "status": "filled", "filled": 10, "shares": 10}
        await fresh.planner.follow("broker-order")
        assert broker.lookups == ["approval-1"]
        assert fresh.store.standing("NVDA")[0]["status"] == "filled"
        assert fresh.store.plan_states(advisory["id"])["b1"]["status"] == "due"
        assert len(broker.sent) == 1


@pytest.mark.parametrize("conflict", ["no_id", "wrong_account", "same_id", "legacy"])
async def test_ambiguous_claim_blocks_without_a_lookup(engine, conflict):
    broker, _, _ = await target_order(engine)
    store = engine.store
    row = store.standing("NVDA")[0]
    key = None if conflict == "no_id" else "attempt"
    assert store.claim_standing(row["id"], key)
    if conflict == "same_id":
        assert store.claim_standing(store.add_standing(row), key)
    elif conflict == "wrong_account":
        assert store.open_order(
            dict(
                symbol="NVDA",
                client_order_id=key,
                account_id="other",
                paper=True,
                request=service.BUY | {"client_order_id": key, "symbol": "NVDA"},
            )
        )
    elif conflict == "legacy":
        store.execute("UPDATE standing_orders SET notice=NULL")
    async with reopened(engine.config, broker) as (fresh, desk):
        await fresh.research.refresh_portfolio()
        await fresh.planner.follow()
        assert fresh.store.standing("NVDA")[0]["status"] == "unknown"
        with pytest.raises(TradingRefused) as blocked:
            await desk.prepare(fresh.store.watch("NVDA"), service.BUY)
        assert blocked.value.status == 409
        assert not broker.lookups and not broker.sent


async def test_inflight_lookup_is_shared_and_discarded_when_the_account_changes(
    engine,
    session_open,
    monkeypatch,
):
    broker, desk, _ = await target_order(engine)
    broker.failure, broker.arrives_anyway = service.NO_ANSWER, True
    await engine.planner.watch(["NVDA"])
    key = broker.sent[0]["client_order_id"]
    reading, release = asyncio.Event(), asyncio.Event()
    original = broker.find_order

    async def slow(identity):
        reading.set()
        await release.wait()
        return await original(identity)

    monkeypatch.setattr(broker, "find_order", slow)
    lookup = asyncio.create_task(engine.planner.follow())
    await asyncio.wait_for(reading.wait(), 3)
    await engine.planner.follow(key)
    await desk.orders("NVDA", fills=False)
    broker.account_id = "elsewhere"
    await engine.research.refresh_portfolio()
    release.set()
    await lookup
    assert broker.lookups == [key]
    assert engine.store.order(key)["status"] == "unknown"
    assert engine.store.standing("NVDA")[0]["status"] == "unknown"


LEGACY_KEY = "advisor-auto-0123456789abcdef0123"


async def missing_receipt(engine):
    broker, desk, _ = await target_order(engine)
    broker.name, broker.account_id = "tastytrade", "tastytrade:sandbox:TEST1234"
    await engine.research.refresh_portfolio()
    row = engine.store.standing("NVDA")[0]
    engine.store.execute(
        "UPDATE standing_orders SET status='unknown', client_order_id=?, account_id=?, notice=NULL "
        "WHERE id=?",
        (LEGACY_KEY, broker.account_id, row["id"]),
    )
    return broker, desk, row["id"]


async def test_unpaired_receipt_needs_explicit_verification_and_atomic_urgent_alert(engine, monkeypatch):
    broker, desk, ident = await missing_receipt(engine)
    store = engine.store
    (shown,) = (await desk.orders("NVDA", fills=False))["unsettled"]
    assert shown["may_confirm"] and shown["client_order_id"] == LEGACY_KEY
    assert "1234" in shown["summary"] and "TEST" not in str(shown)
    with pytest.raises(TradingRefused):
        await desk.confirm_non_delivery("NVDA", ident, LEGACY_KEY, verified_with_broker=False)
    with pytest.raises(TradingRefused):
        await desk.confirm_non_delivery("NVDA", ident, "other", verified_with_broker=True)
    assert not broker.lookups and store.standing_blocked("NVDA")
    before = len(store.alerts())
    persist = store.add_alert

    def fail(alert):
        persist(alert)
        raise Interrupted

    async def verify():
        await desk.confirm_non_delivery("NVDA", ident, LEGACY_KEY, verified_with_broker=True)

    with monkeypatch.context() as patch:
        patch.setattr(store, "add_alert", fail)
        with pytest.raises(Interrupted):
            await verify()
    assert len(store.alerts()) == before and store.standing_blocked("NVDA")
    outcomes = await asyncio.gather(verify(), verify(), return_exceptions=True)
    assert outcomes.count(None) == 1 and sum(isinstance(v, TradingRefused) for v in outcomes) == 1
    assert broker.lookups == [LEGACY_KEY, LEGACY_KEY]
    store.orphan_firing_standing()
    assert store.standing_order(ident)["status"] == "failed"
    assert not store.standing_blocked("NVDA") and not store.order(LEGACY_KEY)
    assert len(store.alerts()) == before + 1 and store.alerts()[0]["level"] == "urgent"
    assert not broker.sent and not broker.cancelled and not broker.replaced


@pytest.mark.parametrize(
    "case",
    ["approval", "prior_approval", "source", "duplicate", "mode", "broker", "legacy", "old", "missing"],
)
async def test_unverifiable_pre_authorisation_is_visible_but_never_dismissed(engine, case):
    broker, desk, ident = await missing_receipt(engine)
    store = engine.store
    if case == "duplicate":
        assert store.claim_standing(store.add_standing(store.standing_order(ident)), LEGACY_KEY)
    elif case == "approval":
        store.execute("UPDATE standing_orders SET status='awaiting_approval'")
    elif case == "prior_approval":
        store.execute("UPDATE standing_orders SET notice='awaiting_approval'")
    elif case == "source":
        store.execute("UPDATE standing_orders SET watch_id=1")
    elif case == "mode":
        broker.paper = False
        await engine.research.refresh_portfolio()
    elif case == "broker":
        broker.name = "alpaca"
    elif case == "legacy":
        store.execute("UPDATE standing_orders SET account_id='acct-paper-1'")
    elif case == "old":
        store.execute("UPDATE standing_orders SET created_at='2001-01-01T00:00:00Z'")
    else:
        store.execute("UPDATE standing_orders SET client_order_id='old-attempt'")
    store.orphan_firing_standing()
    shown = (await desk.orders("NVDA", fills=False))["unsettled"]
    assert shown and all(not r["may_confirm"] and r["reason"] for r in shown)
    key = store.standing_order(ident)["client_order_id"]
    with pytest.raises(TradingRefused):
        await desk.confirm_non_delivery("NVDA", ident, key, verified_with_broker=True)
    assert store.standing_blocked("NVDA") and not broker.lookups and not broker.sent


@pytest.mark.parametrize("case", ["found", "unreadable", "changed", "conflict"])
async def test_last_look_must_be_a_miss_on_the_same_account_without_new_conflicts(engine, case, monkeypatch):
    broker, desk, ident = await missing_receipt(engine)
    store = engine.store

    async def lookup(key):
        assert key == LEGACY_KEY
        assert desk._turns[(broker.account_id, "NVDA")].locked()
        if case == "found":
            return {"id": "original"}
        if case == "unreadable":
            raise service.NO_ANSWER
        if case == "changed":
            broker.account_id = "elsewhere"
        else:
            store.open_order(
                dict(symbol="NVDA", client_order_id=key, account_id="other", paper=True, request=service.BUY)
            )

    monkeypatch.setattr(broker, "find_order", lookup)
    with pytest.raises(TradingRefused):
        await desk.confirm_non_delivery("NVDA", ident, LEGACY_KEY, verified_with_broker=True)
    assert store.standing_order(ident)["status"] == "unknown" and not broker.sent
    if case == "found":
        store.orphan_firing_standing()
        (shown,) = (await desk.orders("NVDA", fills=False))["unsettled"]
        assert not shown["may_confirm"] and "查到了" in shown["reason"]
