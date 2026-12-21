"""Restart on the same SQLite file, with only the original fake broker remembering the send."""

import asyncio
from contextlib import asynccontextmanager

import pytest
import test_service as service

from advisor.engine import Engine
from advisor.trading import Desk, TradingRefused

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
