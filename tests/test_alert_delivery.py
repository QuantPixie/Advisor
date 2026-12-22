"""The outbox replays a notification, never the action that created it."""

import asyncio
import json
import smtplib
from contextlib import AsyncExitStack, closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from advisor import notify
from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.store import Store
from advisor.util import iso

NOTE = dict(level="urgent", symbol="QPX", title="Sample", body="Example")
URL = "https://sample.invalid/synthetic-secret"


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
