"""One shutdown deadline for the whole desk and a probe independent of its event loop."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import test_service as fixture
from conftest import FakeLLM
from test_standing_recovery import reopened

from advisor import health
from advisor.engine import Hub
from advisor.trading import Desk, TradingRefused
from advisor.util import MARKET_TZ, iso, utcnow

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
    monday = datetime(2026, 3, 2, 15, tzinfo=UTC).timestamp()
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: monday))
    (tmp_path / health.HEARTBEAT).write_text("invalid")
    notify = Mock(side_effect=[OSError(), None])
    monkeypatch.setattr(health.subprocess, "run", notify)
    with pytest.raises(OSError):
        health.check(tmp_path, desktop=True)
    assert health.check(tmp_path, desktop=True) == 1
    assert notify.call_count == 2


def test_health_probe_still_fails_silently_and_checks_again_on_the_next_trading_day(
    tmp_path, monkeypatch, capsys
):
    clock = SimpleNamespace(now=datetime(2026, 7, 3, 12, tzinfo=MARKET_TZ))
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock.now.timestamp()))
    notify = Mock()
    monkeypatch.setattr(health.subprocess, "run", notify)
    for _ in range(3):
        assert health.check(tmp_path, desktop=True) == 1
        assert not notify.called and not capsys.readouterr().out
        clock.now += timedelta(days=1)
    assert health.check(tmp_path, desktop=True) == health.check(tmp_path, desktop=True) == 1
    notify.assert_called_once()


@pytest.mark.parametrize("stopped", [health.LATE - 60, health.LATE + 60])
async def test_restart_reports_last_healthy_check_without_replaying_orders(
    engine_fixture, monkeypatch, stopped
):
    engine = engine_fixture
    engine.store.add_watch("EXMP", "Example", None)
    last = int(utcnow().timestamp()) - stopped
    engine._heartbeat.path.write_text(json.dumps({"healthy": last}))
    engine._heartbeat = health.Heartbeat(engine.config.data_dir)
    alert = AsyncMock()
    monkeypatch.setattr(engine, "raise_alert", alert)
    monkeypatch.setattr(engine, "_spawn", lambda coroutine: coroutine.close())
    await engine.start()
    assert alert.call_count == (stopped > health.LATE)  # an update asks nothing of the reader
    if alert.called:
        body = alert.call_args.kwargs["body"]
        assert iso(datetime.fromtimestamp(last, UTC)) in body and "不会根据历史触线补下单" in body
    assert engine.store.order_history("EXMP") == []


@pytest.mark.parametrize("restart", ["within", "late", "expired", "manual", "news", "changed"])
async def test_shutdown_while_reading_does_not_settle_a_signed_event(engine_fixture, monkeypatch, restart):
    engine = engine_fixture
    due = (utcnow() + timedelta(hours=23)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    point = fixture.asking(f"{due:%Y-%m-%d %H:%M}", "听证", "是否放量下跌？", "卖一半", "不动", id="e1")
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空"}
    broker, desk, watch, advisory = await fixture.a_live_plan(
        engine, checkpoints=[point], exits=[sale | {"after": ["e1.a"], "until": []}]
    )
    symbol, aid = watch["symbol"], advisory["id"]
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    view = (await engine.stock(symbol))["plan"]
    ticket = view["graph"]["events"][0]["outcomes"][0]["acts"][0]["advance"]
    for branch in ("a", "b") if restart in ("expired", "late") else ("a",):
        terms = engine.planner.standing_terms(symbol, "c1", branch)
        preview = await desk.prepare_standing(
            watch, ticket, step_id="c1", branch=branch, days=1 if restart == "expired" else 7, **terms
        )
        desk.authorise(watch, preview["confirmation"])
    await fixture.confirmed_for(engine, desk, watch, view["stop"])
    now = due + timedelta(minutes=1)
    monkeypatch.setattr("advisor.planner.utcnow", lambda: now)
    monkeypatch.setattr("advisor.store.utcnow", lambda: now)
    read = engine.llm.structured

    async def stopping(*args, **kwargs):
        answer = await read(*args, **kwargs)
        if restart == "manual":
            engine.planner.resolve(symbol, "c1", "b")
        desk.begin_shutdown()
        engine.begin_shutdown()
        return answer

    if restart == "news":
        story = await fixture.a_story(engine, "hearing", "Example hearing outcome")
        engine.llm.bearing = {"effect": "outcome", "event": "c1", "outcome": "a", "reason": "结果已公布。"}
    monkeypatch.setattr(engine.llm, "structured", stopping)
    if restart == "news":
        await engine.planner.weigh(symbol, [story])
    else:
        await engine.planner.tick()
    assert engine.planner.stopping
    await engine.planner.tick()
    assert not broker.sent
    assert not [a for a in engine.store.alerts() if a["plan_step"] == "c1"]
    state = engine.store.plan_states(aid).get("c1", {})
    row = next(row for row in engine.store.standing(symbol) if row["step_id"] == "c1")
    if restart == "manual":
        assert state["verdict"]["answer"] == "b" and row["status"] == "void"
    else:
        assert not state.get("verdict") and row["status"] == "armed" and not row["client_order_id"]

    now = due + timedelta(hours=7 if restart == "late" else 2)
    async with reopened(engine.config, broker) as (fresh, _):
        fresh.planner._llm = fake = FakeLLM()
        if restart == "changed":
            fake.verdict.update(
                answer="b", checks=[{"key": "a", "holds": "no"}, {"key": "b", "holds": "yes"}]
            )
        await fresh.research.refresh_portfolio()
        await fresh.research.refresh_quotes([symbol])
        await fresh.planner.tick()
        await fresh.planner.tick()
        rows = {r["step_id"]: r for r in fresh.store.standing(symbol)}
        assert rows["s1"]["status"] == "armed"
        event = fresh.store.plan_states(aid).get("c1", {})
        alerts = [a for a in fresh.store.alerts() if a["plan_step"] == "c1" and a["level"] == "urgent"]
        if restart in ("within", "news"):
            assert fake.calls == ["checkpoint"] and len(broker.sent) == 1
            assert event["verdict"]["answer"] == "a" and broker.sent[0]["qty"] == "20"
        elif restart == "changed":
            assert fake.calls == ["checkpoint"] and not broker.sent and event["verdict"]["answer"] == "b"
            assert rows["c1"]["status"] == "void"
        elif restart == "manual":
            assert not fake.calls and not broker.sent and not alerts
            assert event["verdict"]["answer"] == "b" and event["verdict"]["by"] == "你"
        else:
            assert not broker.sent and len(alerts) == 1 and "没有提交" in alerts[0]["body"]
            assert "2 笔" in alerts[0]["body"]
            if restart == "late":
                assert not fake.calls and event["status"] == "due" and not event["verdict"]
                assert rows["c1"]["status"] == "void" and "判断时间" in alerts[0]["body"]
            else:
                assert rows["c1"]["status"] == "expired" and "到期" in alerts[0]["body"]
