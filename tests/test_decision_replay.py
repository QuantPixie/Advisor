from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
from conftest import article

from advisor.analytics.replay import at_horizon, outcomes, summary
from advisor.api import create_app
from advisor.config import Config
from advisor.replay import Replays, record_followup, record_stop
from advisor.store import Store
from advisor.util import iso

START = datetime(2026, 7, 10, 15, 30, tzinfo=UTC)
ADV = {"id": 80, "symbol": "NVDA"}
STOP = {"id": "s1", "price": 100, "basis": "touch"}


def book(price, at):
    return {
        "price": price,
        "bid": price - 0.01,
        "ask": price + 0.01,
        "as_of": iso(at),
        "quote_at": iso(at),
        "quote_feed": "test",
    }


def test_live_stop_evidence_is_idempotent_and_never_rewritten():
    store = Store(":memory:")
    store.company_facts = lambda symbol, as_of, limit: [
        {"news_id": 1, "received_at": iso(START), "origin": "feed"},
        {"news_id": 2, "received_at": iso(START + timedelta(seconds=5)), "origin": "feed"},
        {"news_id": 3, "received_at": iso(START), "legacy": True},
        {"news_id": 4, "received_at": iso(START), "superseded": True},
    ]
    record_stop(store, ADV, STOP, book(99, START), now=START)
    record_followup(store, ADV, STOP, "unconfirmed", book(99, START), now=START)
    later = START + timedelta(seconds=5)
    record_stop(store, ADV, STOP, book(95, later), now=later)
    record_followup(store, ADV, STOP, "recovered", book(101, later), now=later)
    record_followup(store, ADV, STOP, "recovered", book(103, later), now=later)
    (row,) = store.replay_episodes()
    assert row["evidence"]["market"]["bid"] == 98.99
    assert [fact["news_id"] for fact in row["evidence"]["facts"]] == [1]
    assert store.replay_marks([row["id"]])[row["id"]]["recovered"]["bid"] == 100.99
    later += timedelta(seconds=5)
    record_stop(store, ADV, STOP, book(98, later), now=later)
    assert len(store.replay_episodes()) == 2


def test_replay_never_uses_reentry_observed_after_the_horizon():
    first = START + timedelta(minutes=1)
    five = START + timedelta(minutes=5)
    result = outcomes(
        {"market": book(99, START), "level": 100},
        {
            "m1": {"seen_at": iso(first), **book(101, first)},
            "m5": {"seen_at": iso(five), **book(103, five)},
            "recovered": {"seen_at": iso(first + timedelta(seconds=1)), **book(102, first)},
            "event_confirmed": {"seen_at": iso(first + timedelta(seconds=30)), **book(101, first)},
        },
        start_at=START,
        now=five,
    )
    assert result["m1"]["returns_pct"]["stop_now"] == -0.05
    assert result["m1"]["returns_pct"]["stop_reenter"] is None
    assert result["m1"]["returns_pct"]["wait_event"] is None
    assert result["m5"]["returns_pct"]["stop_reenter"] > 0
    assert result["m5"]["returns_pct"]["wait_event"] > 0
    assert result["m5"]["returns_pct"]["wait_one_minute"] == result["m5"]["returns_pct"]["hold"]
    assert result["m30"]["status"] == "pending"
    assert at_horizon(START, datetime(2026, 7, 13, 13, 30, tzinfo=UTC), True) == ["next"]
    assert at_horizon(START, datetime(2026, 7, 14, 13, 30, tzinfo=UTC), True) == []


def test_mispricing_recovery_alert_requires_fresh_liquidity_and_is_written_once():
    store = Store(":memory:")
    store.company_facts = lambda symbol, as_of, limit: [
        {
            "news_id": 2,
            "relation": "withdrawn",
            "received_at": iso(START),
            "source": "example",
            "title": "Withdrawn",
        },
    ]
    monitor = Replays(store)
    source = SimpleNamespace(name="stocks", execution_quotes=True)
    alerts = []
    monitor.watch(source, "NVDA", book(100, START), START, alerts.append)
    shock = START + timedelta(seconds=30)
    monitor.watch(source, "NVDA", book(97, shock), shock, alerts.append)
    assert len(alerts) == 1
    bounce = shock + timedelta(seconds=30)
    monitor.watch(source, "NVDA", book(99, bounce) | {"quote_at": iso(START)}, bounce, alerts.append)
    assert len(alerts) == 1
    monitor.watch(source, "NVDA", book(99, bounce), bounce, alerts.append)
    monitor.watch(source, "NVDA", book(99, bounce), bounce, alerts.append)
    assert len(alerts) == len(store.alerts()) == 2
    assert "消息已撤回" in alerts[0]["body"]
    (row,) = store.replay_episodes()
    assert set(store.replay_marks([row["id"]])[row["id"]]) == {"signal", "recovered"}


def test_same_id_correction_seen_before_after_hours_drop_is_in_replay(monkeypatch):
    start = datetime(2026, 12, 9, 21, 39, tzinfo=UTC)
    monkeypatch.setattr("advisor.store.utcnow", lambda: start)
    store = Store(":memory:")
    first = article("same", "CEO Alex Chen resigned", published_at=iso(start))
    store.add_news(first)
    store.add_news(first | {"title": "CORRECTION: CEO Alex Chen did not resign"})
    monitor, source, alerts = Replays(store), SimpleNamespace(name="stocks", execution_quotes=True), []
    monitor.watch(source, "NVDA", book(100, start), start, alerts.append)
    shock = start + timedelta(seconds=30)
    monitor.watch(source, "NVDA", book(97, shock), shock, alerts.append)
    assert len(alerts) == 1
    (row,) = store.replay_episodes()
    assert row["evidence"]["trigger_fact"]["relation"] in ("correction", "corrected")
    assert "消息已更正" in alerts[0]["body"]


async def test_stop_signal_recovery_requires_new_trade_and_liquid_book_and_alerts_once(monkeypatch):
    store = Store(":memory:")
    record_stop(store, ADV, STOP, book(99, START), now=START)
    record_followup(store, ADV, STOP, "due", book(99, START), now=START)
    now = START + timedelta(seconds=45)
    monkeypatch.setattr("advisor.replay.utcnow", lambda: now)
    quote = book(101, now)
    alerts = []

    async def quotes(symbols):
        return {"NVDA": quote}

    async def check():
        await Replays(store).sample(
            SimpleNamespace(name="stocks", execution_quotes=True, quotes=quotes),
            now,
            alerts.append,
            lambda: True,
        )

    for changed in ({"as_of": iso(START)}, {"ask": 102}, {"bid": 100}, {"price": 99}):
        quote = book(101, now) | changed
        await check()
        assert not alerts
    quote = book(101, now)
    # Some providers discover a downgrade only on the first quote request.
    fallback = SimpleNamespace(name="stocks", execution_quotes=True)

    async def downgraded(symbols):
        fallback.execution_quotes = False
        return await quotes(symbols)

    fallback.quotes = downgraded
    await Replays(store).sample(fallback, now, alerts.append, lambda: True)
    assert not alerts
    await check()
    await check()
    assert len(alerts) == len(store.alerts()) == 1
    assert "100.00" in alerts[0]["body"]
    assert "尚无可确认的止损成交记录" in alerts[0]["body"]


async def test_next_session_observation_survives_restart_and_uses_the_broker_calendar(tmp_path, monkeypatch):
    path = tmp_path / "replay.sqlite3"
    store = Store(path)
    record_stop(store, ADV, STOP, book(99, START), now=START)
    store.close()
    store = Store(path)
    monitor = Replays(store)
    holiday = datetime(2026, 7, 13, 13, 30, tzinfo=UTC)
    reopened = holiday + timedelta(days=1)
    time = {"now": holiday}
    monkeypatch.setattr("advisor.replay.utcnow", lambda: time["now"])

    async def quotes(symbols):
        return {symbol: book(101, time["now"]) for symbol in symbols}

    async def clock():
        return {"open": time["now"] == reopened, "next_open": iso(reopened)}

    source = SimpleNamespace(name="stocks", execution_quotes=True, quotes=quotes)
    await monitor.sample(source, holiday, lambda _: None, lambda: True, clock=clock)
    (row,) = store.replay_episodes()
    assert store.replay_marks([row["id"]])[row["id"]]["next_schedule"]["open_at"] == iso(reopened)
    time["now"] = reopened
    await monitor.sample(source, reopened, lambda _: None, lambda: True, clock=clock)
    assert monitor.report("NVDA")["items"][0]["outcomes"]["next"]["status"] == "observed"
    assert monitor.report("NVDA")["items"][0]["outcomes"]["m1"]["status"] == "missing"


async def test_api_serves_a_tickers_partial_replay_through_the_normal_router(tmp_path, monkeypatch):
    monkeypatch.setattr("advisor.replay.utcnow", lambda: START)
    config = Config(
        host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=True
    )
    with_data = Store(tmp_path / "advisor.sqlite3")
    record_stop(with_data, ADV, STOP, book(99, START), now=START)
    with_data.close()
    app = create_app(config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://advisor.test"
    ) as client:
        response = await client.get("/api/decision-replay", params={"symbol": "nvda"})
    assert response.status_code == 200
    (item,) = response.json()["items"]
    assert item["kind"] == "stop"
    assert item["outcomes"]["m1"]["status"] == "pending"


def test_event_replay_counts_a_small_advantage_before_display_rounding():
    first = START + timedelta(minutes=1)
    result = outcomes(
        {"market": {"bid": 100}}, {"m1": {"seen_at": iso(first), "bid": 99.94996}}, start_at=START, now=first
    )
    r = result["m1"]["returns_pct"]
    assert r["hold"] == r["stop_now"]
    assert summary([{"kind": "stop", "outcomes": result}])["matched"]["m1"]["stop_now"]["positive"] == 1
