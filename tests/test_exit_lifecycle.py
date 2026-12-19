"""A local sell confirmation may not cross a confirmed liquidation into the next holding."""

from datetime import timedelta

import pytest
import test_service
from test_service import a_live_plan

from advisor.sources import SourceError
from advisor.store import Store
from advisor.trading import TradingRefused
from advisor.util import iso, utcnow

engine_fixture = test_service.engine


def test_only_unsent_equity_exits_end_and_the_boundary_survives_restart(tmp_path):
    path = tmp_path / "existing.sqlite3"
    store = Store(path)
    sale = {"side": "sell", "sell_pct": 100, "type": "market"}
    rec = dict(
        symbol="TSLA",
        advisory_id=1,
        step_id="s1",
        branch="due",
        account_id="a",
        paper=False,
        condition="TSLA 330",
        ticket=sale,
        expires_at=iso(utcnow() + timedelta(days=2)),
    )
    legacy = store.add_standing(rec)
    target = store.add_standing(rec | {"step_id": "t1"})
    event = store.add_standing(rec | {"step_id": "c1", "branch": "yes"})
    other = store.add_standing(rec | {"account_id": "b"})
    paper = store.add_standing(rec | {"paper": True})
    buy = store.add_standing(rec | {"ticket": {"side": "buy"}})
    option = store.add_standing(rec | {"ticket": {"side": "sell", "legs": [{}]}})
    protected = {}
    for status in ("firing", "unknown", "awaiting_approval", "fired"):
        pk = store.add_standing(rec)
        store.settle_standing(pk, status, client_order_id="original")
        protected[pk] = store.standing_order(pk)
    # First complete snapshot after migration is flat. No previous in-memory snapshot needed.
    alerts = store.observe_equities("a", False, set())
    assert len(alerts) == 3 and all(row["level"] == "urgent" for row in alerts)
    for pk in (legacy, target, event):
        assert (store.standing_order(pk)["status"], store.standing_order(pk)["exit_reason"]) == (
            "void",
            "position_closed",
        )
    for pk in (other, paper, buy, option):
        assert store.standing_order(pk)["status"] == "armed"
    for pk, before in protected.items():
        assert store.standing_order(pk) == before
    store.close()
    store = Store(path)
    assert store.observe_equities("a", False, {"TSLA"}) == []
    assert not store.claim_standing(legacy)
    assert not store.exit_current(protected[next(iter(protected))])
    assert store.exit_current(rec | {"account_id": "b"})
    store.close()


async def test_preview_and_authorisation_cannot_cross_a_liquidation(engine_fixture, monkeypatch):
    engine = engine_fixture
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    sale = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    terms = dict(step_id="s1", branch="due") | engine.planner.standing_terms("NVDA", "s1", "due")

    async def preview():
        return (await desk.prepare_standing(watch, sale, **terms))["confirmation"]

    old = await preview()
    broker.shares["NVDA"] = 0
    await engine.research.refresh_portfolio()
    broker.shares["NVDA"] = 40
    await engine.research.refresh_portfolio()
    with pytest.raises(TradingRefused, match="重新授权"):
        desk.authorise(watch, old)
    oid = desk.authorise(watch, await preview())[0]["id"]
    # Zero available does not mean the stock was liquidated. Nor does an unreadable account.
    broker.available["NVDA"] = 0
    await engine.research.refresh_portfolio()
    with monkeypatch.context() as m:

        async def unread():
            raise SourceError("stand-in", "offline", 503)

        m.setattr(broker, "positions", unread)
        await engine.research.refresh_portfolio()
    assert engine.store.standing_order(oid)["status"] == "armed"
    with monkeypatch.context() as m:

        async def incomplete():
            return [{"symbol": "NVDA", "shares": None, "market_value": 0}]

        m.setattr(broker, "positions", incomplete)
        await engine.research.refresh_portfolio()
    assert engine.research.errors.get("account") and engine.store.standing_order(oid)["status"] == "armed"

    broker.shares["NVDA"] = 0
    await engine.research.refresh_portfolio()
    assert desk.standing("NVDA")[0]["exit_reason"] == "position_closed"
    # An old preview cannot be replaced with a new authorization until shares are held again.
    with pytest.raises(TradingRefused, match="重新建仓"):
        await preview()
    broker.shares["NVDA"] = 2.5
    await engine.research.refresh_portfolio()
    future = desk.authorise(watch, await preview())[0]["id"]
    assert engine.store.standing_order(future)["status"] == "armed"
    broker.shares["NVDA"] = -1
    await engine.research.refresh_portfolio()
    assert engine.store.standing_order(future)["exit_reason"] == "position_closed"
    assert await desk.fire("NVDA", advisory["id"], "s1", "due") is None
    assert not broker.sent and not broker.cancelled
    broker.shares["NVDA"] = 7
    broker.available.clear()
    desk.authorise(watch, await preview())
    broker.last_trade = advisory["analysis"]["plan"]["stop"]["price"]
    assert (await desk.fire("NVDA", advisory["id"], "s1", "due"))["fired"]
    assert [order["qty"] for order in broker.sent] == ["7"]


@pytest.mark.parametrize("rebought", [False, True])
async def test_review_cannot_dispatch_a_claimed_exit_across_liquidation(
    engine_fixture, monkeypatch, rebought
):
    engine = engine_fixture
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    terms = dict(step_id="s1", branch="due") | engine.planner.standing_terms("NVDA", "s1", "due")
    sale = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    preview = await desk.prepare_standing(watch, sale, **terms)
    row = desk.authorise(watch, preview["confirmation"])[0]

    async def review(request):
        broker.shares["NVDA"] = 0
        if rebought:
            await engine.research.refresh_portfolio()
            assert engine.store.standing_order(row["id"])["status"] == "firing"
            broker.shares["NVDA"] = 40
            await engine.research.refresh_portfolio()
        return []

    monkeypatch.setattr(broker, "review_order", review, raising=False)
    broker.last_trade = advisory["analysis"]["plan"]["stop"]["price"]
    outcome = await desk.fire("NVDA", advisory["id"], "s1", "due")
    assert not outcome["fired"] and not broker.sent and not broker.cancelled
    assert desk.standing("NVDA")[0]["exit_reason"] == "position_closed"


async def test_liquidation_retires_due_sales_but_preserves_events_and_broker_receipts(engine_fixture):
    engine = engine_fixture
    broker, _, _, advisory = await a_live_plan(engine)
    store, aid = engine.store, advisory["id"]
    for step in ("s1", "t1", "r1", "b1", "c1"):
        store.mark_step(aid, "NVDA", step, status="due", due_at=iso(utcnow()))
    broker.working = [{"symbol": "NVDA", "id": "still-at-broker", "side": "sell", "type": "limit"}]
    broker.shares.clear()
    await engine.research.refresh_portfolio()
    broker.shares["NVDA"] = 12.0
    await engine.research.refresh_portfolio()
    states = store.plan_states(aid)
    assert states["s1"]["status"] == states["t1"]["status"] == "waiting"
    assert states["s1"]["verdict"]["spoke"] and states["s1"]["due_at"] is None
    assert states["r1"]["status"] == "skipped" and states["r1"]["verdict"]["flat"]
    assert states["c1"]["status"] == states["b1"]["status"] == "due"
    assert engine.research.working == broker.working and not broker.cancelled and not broker.sent
