"""The outbox replays a notification, never the action that created it."""

import asyncio
import json
import smtplib
import sqlite3
from contextlib import AsyncExitStack, aclosing, closing
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from advisor import alert_calendar, notify, wording
from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.store import Store
from advisor.util import MARKET_TZ, iso

NOTE = dict(level="urgent", symbol="QPX", title="Sample", body="Example")
URL = "https://sample.invalid/synthetic-secret"


@pytest.mark.parametrize(
    ("year", "holidays"),
    [
        (2026, "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225"),
        (2027, "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224"),
        (2028, "0117 0221 0414 0529 0619 0704 0904 1123 1225"),
        (2029, "0101 0115 0219 0330 0528 0619 0704 0903 1122 1225"),
    ],
)
def test_days_off_match_the_nyse_full_day_calendars_including_observed_dates(year, holidays):
    # Include every working date too: early closes and 2027-12-31 must stay eligible.
    start = date(year, 1, 1)
    for n in range((date(year + 1, 1, 1) - start).days):
        day = start + timedelta(days=n)
        assert alert_calendar.day_off(day) == (
            day.weekday() >= 5 or day.strftime("%m%d") in holidays.split()
        ), day


@pytest.fixture
def clock(monkeypatch):
    times = [datetime(2026, 3, 2, 12, tzinfo=UTC)]
    monkeypatch.setattr("advisor.engine.utcnow", lambda: times[0])
    return times


@pytest.fixture
async def rig(tmp_path, monkeypatch, clock):
    config = Config(
        host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=True
    )
    with closing(Store(tmp_path / "advisor.sqlite3")) as store:
        store.add_alert(NOTE | {"created_at": iso(clock[0])})  # historical blank result
    engine = Engine(config)
    engine.settings.update(
        {"channels": {"webhook": {"enabled": True, "webhook_url": URL}}, "alerts": {"quiet_enabled": False}}
    )
    calls = []
    replies = {}

    def answer(request):
        calls.append(request.url.host)
        result = replies.get(request.url.host, 204)
        if isinstance(result, Exception):
            raise result
        return httpx.Response(result, text=URL)

    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(
        notify,
        "httpx",
        SimpleNamespace(
            **(vars(httpx) | {"AsyncClient": lambda **kw: httpx.AsyncClient(transport=transport, **kw)})
        ),
    )
    async with AsyncExitStack() as resources:
        resources.push_async_callback(engine.stop)
        yield engine, calls, replies, resources


@pytest.mark.parametrize("level", ["urgent", "notice", "plan", "digest"])
@pytest.mark.parametrize("day", ["2026-11-26", "2026-11-28", "2026-11-29", "2026-12-25"])
async def test_weekends_and_full_holidays_stay_on_the_dashboard_without_replay(rig, clock, level, day):
    e, calls, *_ = rig
    e.settings.update({"alerts": {"timezone": "Asia/Shanghai"}, "plan": {"break_quiet_hours": True}})
    clock[0] = datetime.fromisoformat(day + "T23:59:59").replace(tzinfo=MARKET_TZ).astimezone(UTC)
    alert = await e.raise_alert(**(NOTE | {"level": level}), prompt=True)
    assert alert["silent"] and not alert["prompt"]
    assert e.store.alert(alert["id"])["deliveries"] == {"held": "美东周末或美股全天休市"}
    assert not e.store.delivery(alert["id"], "webhook") and not calls
    assert e.store.unread_alerts() == 2
    clock[0] = datetime(2026, 12, 28, 5, tzinfo=UTC)
    await e._notification_cycle()
    assert not calls and not e.store.delivery_problems()
    first = await e.raise_alert(**(NOTE | {"level": level}))
    assert not first["silent"] and calls == ["sample.invalid"]


async def test_open_tabs_from_before_the_upgrade_never_receive_a_day_off_interrupt(rig, clock):
    e, calls, *_ = rig
    async with aclosing(e.hub.stream()) as stream:
        assert (await anext(stream)).startswith("event: hello")
        clock[0] = datetime(2026, 12, 26, 12, tzinfo=UTC)
        await e.raise_alert(**NOTE)
        assert (await anext(stream)).startswith("event: silent-alert\n") and not calls
        e._replay_alert({"title": "Sample"})
        assert (await anext(stream)).startswith("event: silent-alert\n")
        clock[0] += timedelta(days=2)
        await e.raise_alert(**NOTE)
        assert (await anext(stream)).startswith("event: alert\n")


async def test_automatic_retry_due_on_saturday_expires_silently_even_after_a_restart(rig, clock, monkeypatch):
    e, calls, replies, resources = rig
    clock[0] = datetime(2026, 7, 11, 3, 59, 45, tzinfo=UTC)  # Friday in New York
    replies["sample.invalid"] = httpx.ConnectTimeout(URL)
    warning = await e.raise_alert(**NOTE)
    result = await e.raise_alert(**NOTE, trade_result=True)
    assert calls == ["sample.invalid"] * 2
    await resources.aclose()
    calls.clear()
    replies.clear()
    clock[0] += timedelta(days=3)
    restarted = Engine(e.config)
    try:
        events = []
        monkeypatch.setattr(restarted.hub, "publish", lambda kind, data: events.append((kind, data)))
        await restarted._notification_cycle()
        assert calls == ["sample.invalid"]
        assert restarted.store.delivery(warning["id"], "webhook")["status"] == "skipped"
        assert restarted.store.delivery(result["id"], "webhook")["status"] == "ok"
        assert not restarted.store.delivery_problems()
        assert all("urgent_failure" not in data for kind, data in events)
    finally:
        await restarted.stop()


async def test_queued_and_claimed_alerts_recheck_the_day_before_sending(rig, clock, monkeypatch):
    e, calls, *_ = rig
    clock[0] = datetime(2026, 7, 3, 3, 59, 59, tzinfo=UTC)  # Thursday before the observed holiday
    first, second = [e.store.add_alert(NOTE | {"created_at": iso(clock[0])}) for _ in range(2)]
    original = notify.dispatch

    async def cross_midnight(*args, **kwargs):
        clock[0] += timedelta(seconds=1)
        return await original(*args, **kwargs)

    monkeypatch.setattr("advisor.engine.dispatch", cross_midnight)
    await e._notification_cycle(first)
    await e._notification_cycle(second)
    for key in first, second:
        assert e.store.delivery(key, "webhook")["status"] == "skipped"
    assert not e.store.delivery_problems() and not calls and not e.store.activity()
    assert not e.store.last_pushed_alert("QPX")
    wording.use("en")
    local = await e.raise_alert(**NOTE)
    assert "market holiday" in local["deliveries"]["held"]
    assert (await e.raise_alert(**NOTE, trade_result=True))["deliveries"] == {"webhook": "ok"}
    assert calls == ["sample.invalid"]


async def test_sunday_evening_is_quiet_but_early_close_day_and_monday_midnight_are_not(rig, clock):
    e, calls, *_ = rig
    for at, silent in [
        ("2026-11-28T04:59:59", False),
        ("2026-11-28T05:00:00", True),
        ("2026-11-30T04:59:59", True),
        ("2026-11-30T05:00:00", False),
    ]:
        clock[0] = datetime.fromisoformat(at).replace(tzinfo=UTC)
        assert (await e.raise_alert(**NOTE))["silent"] is silent
    assert calls == ["sample.invalid"] * 2


async def test_a_holiday_never_advances_the_scheduled_digest(rig, clock):
    e, calls, *_ = rig
    e.store.add_watch("QPX", "Example", None)
    e.settings.update({"alerts": {"timezone": "UTC", "digest_times": ["14:00"]}})
    clock[0] = datetime(2026, 4, 3, 14, tzinfo=UTC)  # Good Friday
    await e._digest_cycle()
    assert not calls and not e.store.cache_get("digest:since") and not e.store.cache_get("digest:last")
    clock[0] += timedelta(days=3)
    await e._digest_cycle()
    assert calls == ["sample.invalid"] and e.store.cache_get("digest:last") == "2026-04-06 14:00"


async def test_legacy_queue_cannot_infer_a_fill_or_replay_a_warning_from_its_title(rig, clock):
    e, calls, _, resources = rig
    clock[0] = datetime(2026, 3, 6, 20, tzinfo=UTC)
    key = e.store.add_alert(NOTE | {"created_at": iso(clock[0]), "title": "平仓结果"})
    await resources.aclose()
    with closing(sqlite3.connect(e.config.data_dir / "advisor.sqlite3")) as old:
        old.execute("ALTER TABLE alert_outbox DROP COLUMN trade_result")
    clock[0] += timedelta(days=1)
    restarted = Engine(e.config)
    try:
        await restarted._notification_cycle()
        delivery = restarted.store.delivery(key, "webhook")
        assert not calls and delivery["status"] == "skipped" and not delivery["trade_result"]
    finally:
        await restarted.stop()


async def test_smtp_crossing_into_a_holiday_never_hands_the_message_to_the_server(rig, clock, monkeypatch):
    e, *_ = rig
    clock[0] = datetime(2026, 12, 25, 4, 59, 59, tzinfo=UTC)
    server = MagicMock()

    def connect(*args, **kwargs):
        clock[0] += timedelta(seconds=1)
        return server

    monkeypatch.setattr(smtplib, "SMTP", connect)
    email = {"enabled": True, "smtp_host": "mail.invalid", "sender": "a@test", "recipients": "b@test"}
    e.settings.update({"channels": {"webhook": {"enabled": False}, "email": email}})
    alert = await e.raise_alert(**NOTE)
    server.starttls.assert_called_once()
    server.send_message.assert_not_called()
    assert e.store.delivery(alert["id"], "email")["status"] == "skipped"


@pytest.mark.parametrize("state", ["open", "closed", "entry", "closing", "miss", "expired", "blocked"])
async def test_only_clean_intraday_fills_qualify_on_days_off(rig, clock, monkeypatch, state):
    e, calls, *_ = rig
    clock[0] = datetime(2026, 7, 4, 12, tzinfo=UTC)
    monkeypatch.setattr(e.intraday, "review", AsyncMock())
    for context in [{}, {"problem": "Check the original order"}]:
        await e.intraday.notice(dict(id="test", symbol="QPX", state=state, context=context))
        await asyncio.gather(*list(e._tasks))
    assert len(calls) == int(state in ("open", "closed"))
    assert "held" in e.store.alerts()[0]["deliveries"]


async def test_day_off_exception_for_a_fill_still_obeys_quiet_hours_and_mute(rig, clock):
    e, calls, *_ = rig
    clock[0] = datetime(2026, 7, 4, 12, tzinfo=UTC)
    e.settings.update(
        {"alerts": {"quiet_enabled": True, "timezone": "UTC", "quiet_start": "11:00", "quiet_end": "13:00"}}
    )
    notice = NOTE | {"level": "notice", "trade_result": True}
    assert (await e.raise_alert(**notice))["deliveries"]["held"] == "处于免打扰时段"
    assert (await e.raise_alert(**notice, muted=True))["deliveries"]["held"] == "该股票已静音"
    assert not calls


async def test_option_expiry_on_monday_depends_on_a_fresh_read_of_the_holding(rig, clock, monkeypatch):
    e, calls, *_ = rig
    clock[0] = datetime(2026, 3, 7, 18, tzinfo=UTC)
    monkeypatch.setattr("advisor.planner.market_day", lambda: clock[0].astimezone(MARKET_TZ).date())
    contract = dict(expiry="2026-03-09", contracts=1, kind="put", strike=40)
    e.research.option_holdings = {"QPX": [contract | {"contract": k} for k in ["first", "second"]]}
    await e.planner._expiring()
    await e.planner._expiring()
    assert not calls and len(e.store.alerts()) == 3
    clock[0] += timedelta(days=2)
    e.research.option_holdings["QPX"].pop()
    await e.planner._expiring()
    await e.planner._expiring()
    assert calls == ["sample.invalid"] and "first" in e.store.alerts()[0]["body"]


async def test_restart_retries_only_the_disconnected_channel_and_never_an_interrupted_send(rig, clock):
    e, calls, replies, resources = rig
    e.settings.update({"channels": {"slack": {"enabled": True, "webhook_url": "https://chat.invalid/"}}})
    replies["sample.invalid"] = httpx.ConnectTimeout(URL)
    alert = await e.raise_alert(**NOTE)
    assert alert["deliveries"]["slack"] == "ok"
    assert e.store.delivery(alert["id"], "webhook")["status"] == "retry"
    with e.store.transaction():
        queued = e.store.add_alert(NOTE | {"created_at": iso(clock[0])})
    assert e.store.claim_delivery(queued, "webhook", 0, iso(clock[0]), manual=False)
    assert URL not in json.dumps(e.store.delivery(queued, "webhook"))
    calls.clear()
    replies.clear()
    await resources.aclose()
    restarted = Engine(e.config)
    try:
        await restarted._notification_cycle()
        assert calls == ["chat.invalid"]
        assert restarted.store.delivery(queued, "webhook")["status"] == "unknown"
        clock[0] += timedelta(seconds=30)
        await asyncio.gather(restarted._notification_cycle(), restarted._notification_cycle())
        assert calls == ["chat.invalid", "sample.invalid"]
        assert restarted.store.alert(alert["id"])["deliveries"] == {"webhook": "ok", "slack": "ok"}
        assert restarted.store.alert(1)["deliveries"] == {}
    finally:
        await restarted.stop()


@pytest.mark.parametrize(
    ("error", "status"), [(httpx.ReadTimeout(URL), "unknown"), (500, "unknown"), (403, "refused")]
)
async def test_ambiguous_and_refused_need_one_explicit_fresh_attempt(rig, clock, monkeypatch, error, status):
    e, calls, replies, _ = rig
    replies["sample.invalid"] = error
    events = []
    monkeypatch.setattr(e.hub, "publish", lambda kind, data: events.append((kind, data)))
    alert = await e.raise_alert(**NOTE)
    clock[0] += timedelta(hours=5)
    await e._notification_cycle()
    assert calls == ["sample.invalid"]
    assert events[-1][0] == "delivered" and events[-1][1]["urgent_failure"]
    assert URL not in json.dumps([alert, e.store.activity(), events])
    monkeypatch.setattr("advisor.api.Engine", lambda config: e)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(e.config)), base_url=e.config.public_url
    ) as client:
        response = (await client.get("/api/alerts")).json()
        (problem,) = response["delivery_problems"]
        assert problem["status"] == status and problem["level"] == "urgent"
        assert URL not in json.dumps(response)
        replies.clear()
        payload = dict(alert_id=alert["id"], channel="webhook", attempts=1, action="retry")
        assert (await client.post("/api/alerts/delivery", json=payload)).status_code == 200
        assert (await client.post("/api/alerts/delivery", json=payload)).status_code == 409
        assert (await client.post("/api/alerts/delivery", json=payload | {"attempts": 2})).status_code == 409
        assert calls == ["sample.invalid"] * 2 and not e.store.delivery_problems()


async def test_bounded_delays_and_dismissal_keep_the_failure_on_file(rig, clock):
    e, calls, replies, _ = rig
    replies["sample.invalid"] = httpx.ConnectError(URL)
    alert = await e.raise_alert(**NOTE)
    for n, delay in enumerate((30, 120, 480), 1):
        clock[0] += timedelta(seconds=delay - 1)
        await e._notification_cycle()
        assert len(calls) == n
        clock[0] += timedelta(seconds=1)
        await e._notification_cycle()
    clock[0] += timedelta(days=1)
    await e._notification_cycle()
    assert len(calls) == 4
    assert e.store.delivery_problems()[0]["status"] == "failed"
    assert await e.handle_delivery(alert["id"], "webhook", 4, "dismiss")
    assert not e.store.delivery_problems() and e.store.alert(alert["id"])["deliveries"]["webhook"] != "ok"


async def test_no_replay_of_held_or_redirected_alerts_and_urgent_exemption(rig, clock):
    e, calls, replies, _ = rig
    e.store.add_watch("QPX", "Example", None)
    for changes in [{"level": "info"}, {"muted": True}]:
        assert "held" in (await e.raise_alert(**(NOTE | changes)))["deliveries"]
    replies["sample.invalid"] = httpx.ConnectError(URL)
    first = await e.raise_alert(**(NOTE | {"level": "notice"}))
    e.settings.update(
        {
            "alerts": {
                "quiet_enabled": True,
                "timezone": "UTC",
                "quiet_start": "11:00",
                "quiet_end": "13:00",
            },
            "plan": {"break_quiet_hours": False},
        }
    )
    assert "held" in (await e.raise_alert(**(NOTE | {"level": "plan"})))["deliveries"]
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert len(calls) == 1 and e.store.delivery(first["id"], "webhook")["status"] == "blocked"
    e.store.update_watch("QPX", {"muted": True})
    urgent = await e.raise_alert(**NOTE)
    assert len(calls) == 2
    e.settings.update({"channels": {"webhook": {"webhook_url": "https://other.invalid/"}}})
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert len(calls) == 2 and e.store.delivery(urgent["id"], "webhook")["status"] == "blocked"


async def test_retry_preserves_the_saved_parallel_position_link(rig, clock, monkeypatch):
    e, _, _, _ = rig
    saved = e.store.alert
    monkeypatch.setattr(e.store, "alert", lambda key: saved(key) | {"portfolio_id": "row/one &two"})
    links = []

    async def capture(config, message, *, classified):
        links.append(message.url)
        return {"webhook": "undelivered" if len(links) == 1 else "ok"}

    monkeypatch.setattr("advisor.engine.dispatch", capture)
    await e.raise_alert(**NOTE)
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert links == ["http://advisor.test/#/intraday?tab=parallel&position=row%2Fone%20%26two"] * 2


async def test_delivery_is_atomic_with_the_outer_receipt_and_honours_a_later_mute(rig, clock):
    e, calls, replies, _ = rig
    with pytest.raises(RuntimeError), e.store.transaction():
        e.store.add_alert(NOTE | {"created_at": iso(clock[0])})
        raise RuntimeError("rollback")
    assert e.store.due_deliveries(iso(clock[0])) == []
    assert len(e.store.alerts()) == 1
    e.store.add_watch("QPX", "Example", None)
    replies["sample.invalid"] = httpx.ConnectError(URL)
    alert = await e.raise_alert(**NOTE, obey_mute=True)
    e.store.update_watch("QPX", {"muted": True})
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert len(calls) == 1
    assert e.store.delivery(alert["id"], "webhook")["status"] == "blocked"


@pytest.mark.parametrize("error", [httpx.ConnectError(URL), httpx.ReadTimeout(URL), 403])
async def test_only_success_starts_cooldown_and_blocks_older_retries(rig, clock, error):
    e, calls, replies, _ = rig
    notice = NOTE | {"level": "notice"}
    replies["sample.invalid"] = error
    first = await e.raise_alert(**notice)
    assert e.store.last_pushed_alert("QPX") is None
    replies.clear()
    second = await e.raise_alert(**(notice | {"title": "Recovered"}))
    assert second["deliveries"] == {"webhook": "ok"}
    assert e.store.last_pushed_alert("QPX")["id"] == second["id"]
    assert "held" in (await e.raise_alert(**notice))["deliveries"]
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert calls == ["sample.invalid"] * 2
    if isinstance(error, httpx.ConnectError):
        assert e.store.delivery(first["id"], "webhook")["status"] == "blocked"


@pytest.mark.parametrize("outcome", ["ok", "refused"])
async def test_concurrent_notices_wait_for_receipts_without_serializing_channels(
    rig, clock, monkeypatch, outcome
):
    e, _, _, _ = rig
    e.settings.update({"channels": {"slack": {"enabled": True, "webhook_url": "https://chat.invalid/"}}})
    notice = NOTE | {"level": "notice", "created_at": iso(clock[0])}
    first = e.store.add_alert(notice)
    second = e.store.add_alert(notice | {"title": "Next"})
    assert e.store.last_pushed_alert("QPX") is None
    calls = []

    async def capture(config, message, *, classified):
        key = next(iter(config))
        calls.append((message.title, key))
        await asyncio.sleep(0)
        return {key: outcome if message.title.endswith("Sample") else "ok"}

    monkeypatch.setattr("advisor.engine.dispatch", capture)
    await asyncio.gather(e._notification_cycle(), e._notification_cycle())
    assert len(calls) == 2
    assert e.store.delivery(first, "webhook")["status"] == outcome
    assert e.store.delivery(first, "slack")["status"] == outcome
    assert e.store.delivery(second, "webhook")["attempts"] == 0
    await e._notification_cycle()
    assert len(calls) == (2 if outcome == "ok" else 4)
    for key in ("webhook", "slack"):
        assert e.store.delivery(second, key)["status"] == ("blocked" if outcome == "ok" else "ok")


@pytest.mark.parametrize(
    ("error", "status", "attempts"),
    [
        (smtplib.SMTPConnectError(554, b"Rejected"), "refused", 1),
        (smtplib.SMTPServerDisconnected("Interrupted"), "unknown", 1),
        (ConnectionRefusedError(), "retry", 2),
    ],
)
async def test_smtp_only_retries_connection_failures(rig, clock, monkeypatch, error, status, attempts):
    e, _, _, _ = rig
    calls = []

    def connect(*args, **kwargs):
        calls.append(args)
        raise error

    monkeypatch.setattr(smtplib, "SMTP", connect)
    email = {
        "enabled": True,
        "smtp_host": "mail.invalid",
        "sender": "from@mail.invalid",
        "recipients": "to@mail.invalid",
    }
    e.settings.update({"channels": {"webhook": {"enabled": False}, "email": email}})
    alert = await e.raise_alert(**NOTE)
    clock[0] += timedelta(seconds=30)
    await e._notification_cycle()
    assert len(calls) == attempts
    assert e.store.delivery(alert["id"], "email")["status"] == status
