"""The price lines of a plan cannot survive a change in the unit of a share."""

import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import test_service as svc
from test_standing_recovery import reopened

from advisor.analytics.splits import advance, reciprocal
from advisor.llm import DraftRejected
from advisor.sources import Http, SourceError
from advisor.sources.alpaca import Alpaca
from advisor.trading import TradingRefused
from advisor.util import iso, trade_day

engine = svc.engine
session_open = svc.session_open


@pytest.mark.parametrize("factor", [10, 4, 1.5, 1.25, 0.1, 0.25])
async def test_split_or_consolidation_retires_the_price_plan_before_dispatch(engine, session_open, factor):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    step = plan["stop"] if factor > 1 else plan["targets"][0]
    await svc.confirmed_for(engine, desk, watch, step)
    broker.shares["NVDA"] *= factor
    broker.last_trade = round(old["price"] / factor, 2)
    await engine._market_cycle()
    await engine.planner.watch(["NVDA"])
    assert not broker.sent
    assert engine.store.standing("NVDA")[0]["status"] == "void"
    assert not engine.store.plan_states(old["id"]).get(step["id"])
    page = await engine.stock("NVDA")
    assert page["split_at"] and page["plan"] is page["ticket"] is None
    assert engine.action_card(watch)["plan"] is None
    messages = [a for a in engine.store.alerts(limit=10) if "疑似拆股" in a["title"]]
    assert len(messages) == 1 and messages[0]["level"] == "urgent"
    with pytest.raises(DraftRejected):
        await engine.analyst.analyse(watch, trigger="scheduled", news_ids=[])
    engine.llm.reply = svc.planned(broker.last_trade)
    new = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert new["id"] != old["id"] and not new["split_at"]
    assert engine.store.advisory(old["id"])["split_at"]
    assert engine.store.standing("NVDA")[0]["status"] == "void"
    assert not broker.sent


async def test_share_change_after_preview_and_before_authorising(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    step = (await engine.stock("NVDA"))["plan"]["stop"]
    terms = engine.planner.standing_terms("NVDA", step["id"], "due")
    preview = await desk.prepare_standing(watch, step["advance"], step_id=step["id"], branch="due", **terms)
    broker.shares["NVDA"] *= 4
    broker.last_trade = old["price"] / 4
    await engine.research.refresh_portfolio()
    await engine.research.refresh_quotes(["NVDA"])
    with pytest.raises(TradingRefused, match="合股"):
        desk.authorise(watch, preview["confirmation"])
    assert not broker.sent and not engine.store.standing("NVDA")


async def test_desk_rechecks_the_share_unit_even_when_the_planner_only_saw_a_crash(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await svc.confirmed_for(engine, desk, watch, stop)
    # The planner's holding is still unchanged. The broker's read at dispatch is newer.
    svc.priced(engine, old["price"] / 10)
    broker.shares["NVDA"] *= 10
    await engine.planner.watch(["NVDA"])
    assert not broker.sent
    assert engine.store.split_hold("NVDA")
    assert not any(o["status"] == "armed" for o in engine.store.standing("NVDA"))


async def test_price_crash_alone_is_not_a_split(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await svc.confirmed_for(engine, desk, watch, stop)
    svc.priced(engine, old["price"] * 0.4)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == 1
    assert not engine.store.split_hold("NVDA")


async def test_confirmed_ex_date_pauses_a_flat_plan_and_no_order_is_inferred(
    engine, monkeypatch, session_open
):
    broker, _, _, old = await svc.a_live_plan(engine, holding=False)
    calls = []

    async def notices(symbols, start, end):
        calls.append(symbols)
        return {"NVDA": trade_day().isoformat()}

    monkeypatch.setattr(broker, "stock_splits", notices, raising=False)
    engine.store.execute(
        "UPDATE advisories SET context=json_set(context, '$.price_day', ?) WHERE id=?",
        ((trade_day() - timedelta(days=1)).isoformat(), old["id"]),
    )
    await engine._market_cycle()
    await engine._market_cycle()
    assert len(calls) == 1 and not broker.sent and engine.store.split_hold("NVDA")
    assert not engine.store.plan_states(old["id"])
    assert not engine.job_state("NVDA")


def test_reciprocal_requires_two_signals():
    before = {"shares": 80, "price": 92.0, "cost_basis": 70}
    assert reciprocal(before, {"shares": 100, "cost_basis": 56}, None)
    assert reciprocal(before, {"shares": 8}, 925)
    assert not reciprocal(before, {"shares": 80}, 46)
    assert not reciprocal(before, {"shares": 160}, 92)
    assert not reciprocal(before, {"shares": 0}, 46)


async def test_alpaca_split_feed_filters_future_ex_dates_and_handles_pagination():
    def handler(request):
        assert request.url.path == "/v1/corporate-actions"
        assert request.url.params["types"] == "forward_split,reverse_split"
        row = {"symbol": "X", "ex_date": "2026-03-02", "old_rate": 1, "new_rate": 2}
        if request.url.params.get("page_token") == "end":
            other = row | {"symbol": "Y", "old_rate": 10, "new_rate": 1}
            return httpx.Response(200, json={"corporate_actions": {"reverse_splits": [other]}})
        future = row | {"ex_date": "2026-04-01"}
        return httpx.Response(
            200, json={"corporate_actions": {"forward_splits": [row, future]}, "next_page_token": "end"}
        )

    source = Alpaca(Http("demo", transport=httpx.MockTransport(handler)), "PK123", "demo")
    assert await source.stock_splits(["X", "Y"], date(2026, 3, 1), date(2026, 3, 20)) == {
        "X": "2026-03-02",
        "Y": "2026-03-02",
    }
    broken = Alpaca(
        Http("demo", transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))), "PK123", "demo"
    )
    with pytest.raises(SourceError):
        await broken.stock_splits(["X"], date(2026, 3, 1), date(2026, 3, 20))


async def test_old_preview_is_invalid_even_after_a_fresh_plan(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    ticket = {"side": "sell", "type": "market", "shares": 2, "time_in_force": "day"}
    shown = await desk.prepare(watch, ticket)
    broker.shares["NVDA"] *= 2
    broker.last_trade = old["price"] / 2
    await engine.research.refresh_portfolio()
    await engine.research.refresh_quotes(["NVDA"])
    assert engine.store.split_hold("NVDA")
    engine.llm.reply = svc.planned(broker.last_trade)
    await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert not engine.store.split_hold("NVDA")
    with pytest.raises(TradingRefused, match="预览后"):
        await desk.submit(watch, shown["confirmation"])
    assert not broker.sent
    new = await desk.prepare(watch, ticket)
    await desk.submit(watch, new["confirmation"])
    assert len(broker.sent) == 1


async def test_missing_symbol_does_not_clear_a_pause_with_a_cached_price(engine, session_open, monkeypatch):
    broker, _, watch, old = await svc.a_live_plan(engine)
    broker.shares["NVDA"] *= 2
    broker.last_trade = old["price"] / 2
    await engine.research.refresh_portfolio()
    await engine.research.refresh_quotes(["NVDA"])
    cached = engine.research.quote("NVDA")
    assert cached["price"] and engine.store.split_hold("NVDA")

    async def missing(symbols):
        return {}

    monkeypatch.setattr(broker, "quotes", missing)
    with pytest.raises(DraftRejected, match="股数"):
        await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert engine.store.split_hold("NVDA")
    assert engine.store.latest_advisory("NVDA")["id"] == old["id"]


async def test_share_unit_comparison_never_crosses_accounts(engine, session_open):
    broker, _, _, old = await svc.a_live_plan(engine)
    broker.account_id = "another-paper-account"
    broker.shares["NVDA"] *= 2
    broker.last_trade = old["price"] / 2
    await engine.research.refresh_portfolio()
    await engine.research.refresh_quotes(["NVDA"])
    assert not engine.store.split_hold("NVDA")


async def test_an_ordinary_resize_and_a_much_later_drop_do_not_void_a_plan(engine, session_open, monkeypatch):
    broker, _, _, old = await svc.a_live_plan(engine)
    broker.shares["NVDA"] *= 2
    await engine.research.refresh_portfolio()
    later = time.time() + 360
    monkeypatch.setattr(time, "time", lambda: later)
    # New trades after the resize establish a new price basis. Advancing only the clock cannot.
    monkeypatch.setattr(svc, "utcnow", lambda: datetime.fromtimestamp(later, UTC))
    broker.last_trade = old["price"] * 1.01
    await engine.research.refresh_quotes(["NVDA"])
    broker.last_trade = old["price"] / 2
    await engine.research.refresh_quotes(["NVDA"])
    assert not engine.store.split_hold("NVDA")


@pytest.mark.parametrize("wait", [60, 360, 13 * 3600])
@pytest.mark.parametrize("missing_cost", [True, False])
async def test_share_adjustment_survives_a_late_price_and_a_restart(
    engine, session_open, monkeypatch, wait, missing_cost
):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    await svc.confirmed_for(engine, desk, watch, (await engine.stock("NVDA"))["plan"]["stop"])
    if missing_cost:
        positions = broker.positions

        async def without_cost():
            return [p | {"cost_basis": None} for p in await positions()]

        monkeypatch.setattr(broker, "positions", without_cost)
    broker.shares["NVDA"] *= 4
    await engine.research.refresh_portfolio()
    later = time.time() + wait
    monkeypatch.setattr(time, "time", lambda: later)
    await engine.research.refresh_portfolio()  # Still yesterday's price.
    assert not engine.store.split_hold("NVDA")
    async with reopened(engine.config, broker) as (fresh, _):
        await fresh.research.refresh_portfolio()
        await fresh.research.refresh_quotes(["NVDA"])
        svc.priced(fresh, old["price"] / 4)
        await fresh.planner.watch(["NVDA"])
        assert fresh.store.split_hold("NVDA")
        assert fresh.store.standing("NVDA")[0]["status"] == "void"
        assert len([row for row in fresh.store.alerts() if "合股" in row["title"]]) == 1
        assert not broker.sent


def test_a_price_gap_needs_later_corroboration_before_it_replaces_the_anchor():
    before = {"shares": 20, "price": 50}
    at = datetime(2026, 1, 5, 15, tzinfo=UTC)
    later = at + timedelta(minutes=10)
    held = {"shares": 20, "price": 100}
    quote = {"price": 100, "as_of": iso(at)}
    gap = advance(before, held, quote, iso(at), at.timestamp())
    assert gap["price"] == 50
    fresh = quote | {"as_of": iso(later)}
    assert advance(gap, held, fresh, iso(at), later.timestamp())["price"] == 50
    assert advance(gap, held, quote, iso(later), later.timestamp())["price"] == 50
    assert advance(gap, held, fresh, iso(later), later.timestamp())["price"] == 100
    resized = advance(before, {"shares": 80}, quote, iso(at), at.timestamp())
    for stamp in (None, "invalid", iso(at), iso(later + timedelta(days=1))):
        assert (
            advance(resized, {"shares": 80}, {"price": 49, "as_of": stamp}, iso(later), later.timestamp())
            == resized
        )


@pytest.mark.parametrize("bad", [42, ["bad"], [{"symbol": "X", "new_rate": 2}]])
async def test_malformed_split_data_is_a_source_error(bad):
    def handler(request):
        return httpx.Response(200, json={"corporate_actions": {"forward_splits": bad}})

    source = Alpaca(Http("demo", transport=httpx.MockTransport(handler)), "PK123", "demo")
    with pytest.raises(SourceError):
        await source.stock_splits(["X"], date(2026, 3, 1), date(2026, 3, 20))


@pytest.mark.parametrize("resize", ["buy", "target"])
async def test_a_normal_resize_near_the_plan_prices_preserves_stop_protection(engine, session_open, resize):
    broker, desk, watch, old = await svc.a_live_plan(engine, sell_pct=15)
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    await svc.confirmed_for(engine, desk, watch, plan["stop"])
    if resize == "target":
        await svc.confirmed_for(engine, desk, watch, plan["targets"][0])
        svc.priced(engine, old["price"] * 1.11)
        await engine.planner.watch(["NVDA"])
        assert float(broker.sent[0]["qty"]) == 6
        broker.shares["NVDA"] = 34.0
    else:
        svc.priced(engine, old["price"] * 0.88)
        broker.shares["NVDA"] = 48.0
    await engine.research.refresh_portfolio()
    assert not engine.store.split_hold("NVDA")
    stop = next(row for row in engine.store.standing("NVDA") if row["step_id"] == plan["stop"]["id"])
    assert stop["status"] == "armed"
    svc.priced(engine, old["price"] * 0.8)
    await engine.planner.watch(["NVDA"])
    assert len(broker.sent) == (2 if resize == "target" else 1)
    assert float(broker.sent[-1]["qty"]) == (34 if resize == "target" else 48)


@pytest.mark.parametrize("price, shares", [(1.25, 32), (1.5, 80 / 3), (2, 20), (0.8, 50)])
@pytest.mark.parametrize("split", [False, True])
async def test_a_plan_of_an_earlier_release_is_compared_by_its_total_cost(
    engine, session_open, price, shares, split
):
    """Such a plan names no account and leaves no saved comparison. A target sold or a dip bought
    since it was written keeps the market value about the same, and its orders stay in service."""
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    await svc.confirmed_for(engine, desk, watch, (await engine.stock("NVDA"))["plan"]["stop"])
    store = engine.store
    store.execute(
        "UPDATE advisories SET context=json_remove(context,'$.share_scope','$.share_epoch','$.price_day')"
    )
    store.execute("DELETE FROM cache WHERE key LIKE 'share-units:%'")
    held, positions = broker.shares["NVDA"], broker.positions
    broker.last_trade = round(old["price"] * price, 2)
    broker.shares["NVDA"] = shares

    async def since():
        each = held / shares if split else 1  # a trade leaves the cost of a share, a split its total
        return [
            row | {"cost_basis": row["cost_basis"] * each, "price": broker.last_trade}
            for row in await positions()
        ]

    broker.positions = since
    async with reopened(engine.config, broker) as (fresh, _):
        for _ in range(2):
            await fresh.research.refresh_portfolio()
            await fresh.research.refresh_quotes(["NVDA"])
        assert bool(fresh.store.split_hold("NVDA")) is split
        assert fresh.store.standing("NVDA")[0]["status"] == ("void" if split else "armed")
        assert not broker.sent


async def test_missing_book_cannot_rearm_a_claim_after_the_desk_finds_a_split(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await svc.confirmed_for(engine, desk, watch, stop)
    svc.priced(engine, old["price"] / 4)
    broker.shares["NVDA"] *= 4
    quotes = broker.quotes

    async def wide(symbols):
        return {s: r | {"bid": None, "ask": None} for s, r in (await quotes(symbols)).items()}

    broker.quotes = wide
    await engine.planner.watch(["NVDA"])
    assert engine.store.split_hold("NVDA") and not broker.sent
    assert engine.store.standing("NVDA")[0]["status"] == "void"
    [notice] = [a for a in engine.store.alerts() if "疑似拆股" in a["title"]]
    assert "1 条预授权" in notice["body"]
    assert not any("继续有效" in row["message"] for row in engine.store.activity(limit=5))


@pytest.mark.parametrize("path, remaining", [((1.08, 1.17, 1.25), 32), ((1.2, 1.35, 1.5, 1.7, 1.85, 2), 20)])
@pytest.mark.parametrize("restart", [False, True])
async def test_a_gradual_rise_and_partial_sale_are_not_a_reverse_split(
    engine, session_open, path, remaining, restart
):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    await svc.confirmed_for(engine, desk, watch, (await engine.stock("NVDA"))["plan"]["stop"])
    for factor in path:
        broker.last_trade = old["price"] * factor
        await engine.research.refresh_quotes(["NVDA"])

    async def trim(active):
        broker.shares["NVDA"] = remaining
        await active.research.refresh_portfolio()
        await active.research.refresh_quotes(["NVDA"])
        assert not active.store.split_hold("NVDA")
        assert active.store.standing("NVDA")[0]["status"] == "armed"
        assert not broker.sent

    if restart:
        async with reopened(engine.config, broker) as (fresh, _):
            await trim(fresh)
    else:
        await trim(engine)


async def test_an_adjustment_during_dispatch_never_voids_a_pending_receipt(engine, session_open):
    broker, desk, watch, old = await svc.a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await svc.confirmed_for(engine, desk, watch, stop)
    row = engine.store.standing("NVDA")[0]
    key = "example-original-order"
    assert engine.store.claim_standing(row["id"], key)
    assert engine.store.open_order(
        {
            "symbol": "NVDA",
            "account_id": row["account_id"],
            "paper": row["paper"],
            "client_order_id": key,
            "request": {"side": "sell", "symbol": "NVDA", "client_order_id": key},
        }
    )
    broker.shares["NVDA"] *= 4
    broker.last_trade = old["price"] / 4
    await engine.research.refresh_portfolio()
    await engine.research.refresh_quotes(["NVDA"])
    assert engine.store.split_hold("NVDA")
    assert engine.store.standing_order(row["id"])["status"] == "firing"
    assert engine.store.order(key)["status"] == "pending"
    assert not broker.sent
