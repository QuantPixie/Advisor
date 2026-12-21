"""One shutdown deadline for the whole desk and a probe independent of its event loop."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import test_service as fixture

from advisor import health
from advisor.engine import Hub
from advisor.trading import Desk, TradingRefused

engine_fixture = fixture.engine


async def test_shutdown_wakes_idle_sse_and_discards_queued_events():
    hub = Hub()
    idle, full = hub.stream(), hub.stream()
    assert "hello" in await anext(idle)
    waiting = asyncio.create_task(anext(idle, None))
    await asyncio.sleep(0)
    hub.close()
    assert await asyncio.wait_for(waiting, 1) is None
    assert await anext(full, None) is None and not hub._subscribers
    hub = Hub()
    stream = hub.stream()
    await anext(stream)
    for _ in range(201):
        hub.publish("quotes")
    hub.close()
    assert await asyncio.wait_for(anext(stream, None), 1) is None
    assert not hub._subscribers


async def test_detached_plan_saves_first_receipt_only_and_skips_refresh(engine_fixture, monkeypatch):
    engine = engine_fixture
    broker, desk, watch, _ = await fixture.a_live_plan(engine, holding=False)
    plan = (await engine.stock(watch["symbol"]))["plan"]
    token = (await desk.prepare_plan(watch, fixture.tranche_tickets(plan)))["confirmation"]
    sent, release = asyncio.Event(), asyncio.Event()
    accept = broker.submit_order

    async def slow(request):
        result = await accept(request)
        sent.set()
        await release.wait()
        return result

    monkeypatch.setattr(broker, "submit_order", slow)
    click = asyncio.create_task(desk.submit_plan(watch, token))
    await asyncio.wait_for(sent.wait(), 2)
    click.cancel()
    with pytest.raises(asyncio.CancelledError):
        await click
    monkeypatch.setattr(engine.research, "refresh_portfolio", AsyncMock())
    desk.begin_shutdown()
    draining = asyncio.create_task(desk.drain())
    await asyncio.sleep(0)
    assert not draining.done()
    release.set()
    await asyncio.wait_for(draining, 1)
    assert not desk._writers and not desk._sending
    assert len(broker.sent) == 1
    assert engine.store.order(token + "-1")["status"] == "submitted"
    assert not engine.store.order(token + "-2")
    engine.research.refresh_portfolio.assert_not_awaited()


@pytest.mark.parametrize("phase", ["before_claim", "before_write", "sent", "refresh"])
async def test_standing_shutdown_at_each_boundary(engine_fixture, phase, monkeypatch):
    engine = engine_fixture
    broker, desk, watch, advisory = await fixture.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    symbol = watch["symbol"]
    target = (await engine.stock(symbol))["plan"]["targets"][0]
    await fixture.confirmed_for(engine, desk, watch, target)
    fixture.priced(engine, target["price"] + 1)
    reached, release = asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await release.wait()

    if phase == "before_claim":
        desk.begin_shutdown()
        engine.begin_shutdown()
        plan = (await engine.stock(symbol))["plan"]
        await engine.planner._price_step_due(advisory, plan, target, target["price"] + 1)
        assert target["id"] not in engine.store.plan_states(advisory["id"])
    elif phase == "before_write":
        account = broker.account

        async def slow_read():
            await pause()
            return await account()

        monkeypatch.setattr(broker, "account", slow_read)
    elif phase == "sent":
        accept = broker.submit_order

        async def slow_write(request):
            response = await accept(request)
            await pause()
            return response

        monkeypatch.setattr(broker, "submit_order", slow_write)
    else:
        monkeypatch.setattr(engine.research, "refresh_portfolio", pause)
    fired = engine._spawn(desk.fire(symbol, advisory["id"], target["id"], "due"))
    if phase != "before_claim":
        await asyncio.wait_for(reached.wait(), 2)
    desk.begin_shutdown()
    with pytest.raises(TradingRefused, match="服务正在停止"):
        await desk.cancel("example")
    await asyncio.wait_for(desk.drain(seconds=0.01), 1)
    if phase == "sent":
        assert fired.cancelled() and not desk._writers
        assert engine.store.order(broker.sent[0]["client_order_id"])["status"] == "pending"
        Desk(engine.store, engine.settings, engine.research, lambda: True)
        assert engine.store.order(broker.sent[0]["client_order_id"])["status"] == "unknown"
    else:
        release.set()
        await fired
    assert len(broker.sent) == int(phase in {"sent", "refresh"})
    expected = {"before_claim": "armed", "before_write": "failed", "sent": "unknown", "refresh": "fired"}
    assert engine.store.standing(symbol)[0]["status"] == expected[phase]


def test_probe_alerts_once_on_stall_and_exit_and_only_recovers_after_progress(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=10000)
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    notify = Mock()
    monkeypatch.setattr(health.subprocess, "run", notify)

    def check():
        return health.check(tmp_path, desktop=True)

    pulse = health.Heartbeat(tmp_path)
    for job in health.LOOPS:
        pulse.completed(job, 900)
    pulse.write()
    assert check() == 0 and not notify.called
    clock.now += health.LATE + 5  # expected sleep is healthy
    pulse.begin("plan")
    pulse.write()
    assert check() == 0
    clock.now += health.LATE + 1
    pulse.begin("plan")  # a retry alone cannot heal it
    pulse.write()
    assert check() == check() == 1 and notify.call_count == 1
    assert "计划检查" in notify.call_args.args[0][2]
    pulse.completed("plan", 900)
    pulse.write()
    assert check() == check() == 0 and notify.call_count == 2
    clock.now += health.STALE + 1
    assert check() == check() == 1 and notify.call_count == 3
    restarted = health.Heartbeat(tmp_path)
    restarted.write()
    assert restarted.healthy == clock.now - health.STALE - 1
    check()
    assert notify.call_count == 3
    for job in health.LOOPS:
        restarted.completed(job, 10)
    restarted.write()
    assert check() == 0 and notify.call_count == 4
    assert not (tmp_path / health.HEARTBEAT).stat().st_mode & 0o077


def test_bad_heartbeat_and_failed_desktop_delivery_are_retried(tmp_path, monkeypatch):
    (tmp_path / health.HEARTBEAT).write_text("invalid")
    notify = Mock(side_effect=[OSError(), None])
    monkeypatch.setattr(health.subprocess, "run", notify)
    with pytest.raises(OSError):
        health.check(tmp_path, desktop=True)
    assert health.check(tmp_path, desktop=True) == 1
    assert notify.call_count == 2


async def test_restart_reports_last_healthy_check_without_replaying_orders(engine_fixture, monkeypatch):
    engine = engine_fixture
    engine.store.add_watch("EXMP", "Example", None)
    engine._heartbeat.path.write_text(json.dumps({"healthy": 1}))
    engine._heartbeat = health.Heartbeat(engine.config.data_dir)
    alert = AsyncMock()
    monkeypatch.setattr(engine, "raise_alert", alert)
    monkeypatch.setattr(engine, "_spawn", lambda coroutine: coroutine.close())
    await engine.start()
    body = alert.call_args.kwargs["body"]
    assert "1970-01-01T00:00:01Z" in body and "不会根据历史触线补下单" in body
    assert engine.store.order_history("EXMP") == []
