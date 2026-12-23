"""Checks are a read-only trigger. A human can approve one proposed split for one preview."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from test_service import Broker, trading_desk
from test_service import engine as engine

from advisor import planner, position_reviews
from advisor.analytics import plan, position_checks
from advisor.api import create_app
from advisor.trading import TradingRefused
from advisor.util import iso, utcnow

UP = {"kind": "review_up", "price": 100, "sell_pct": 30, "basis": "touch", "why": "核对分仓"}
DOWN = {"kind": "review_down", "price": 80, "sell_pct": 0, "basis": "close", "why": "观察"}
ROWS = [UP, UP | {"price": 110, "sell_pct": 43}, DOWN]
LEGACY = (
    "未触发全退条件时，触及100美元、110美元分别人工核对交易仓与底仓，"
    "依次手动卖出届时持仓的30%、剩余持仓的43%，其余留作底仓；收盘不高于80美元只作人工复核。"
)


def normal(rows=ROWS, **more):
    return plan.normalise(
        {"exits": rows, "summary": "按持仓分档", **more}, stance="hold", action={}, price=90, now=utcnow()
    )


def write(app, written=None):
    return app.store.add_advisory(
        {
            "symbol": "NVDA",
            "created_at": iso(utcnow()),
            "trigger": "manual",
            "news_ids": [],
            "stance": "hold",
            "conviction": 50,
            "importance": 70,
            "headline": "Simulation",
            "analysis": {
                "summary": "模拟",
                "manipulation": {},
                "position_cap_pct": 5,
                "plan": written or normal(),
            },
            "context": {"data_mode": app.research.data_mode},
        }
    )


async def drain(app):
    while app.position_reviews._jobs:
        await asyncio.gather(*app.position_reviews._jobs.values())


async def start(app, written=None, *, broker=None, shares=100.0, price=111.0):
    broker = broker or Broker()
    broker.shares["NVDA"], broker.last_trade = shares, price
    desk, _, watch = await trading_desk(app, broker)
    aid = write(app, written)
    await app.research.refresh_quotes(["NVDA"])
    await app.planner._price_steps("NVDA", True, False, None)
    await drain(app)
    return broker, desk, watch, aid


def result(app, aid, sid="v1"):
    return app.store.plan_states(aid)[sid]["verdict"]


def approve(app, aid, sid="v1"):
    ref = {"advisory_id": aid, "step_id": sid, "token": result(app, aid, sid)["token"]}
    return app.position_reviews.act("NVDA", ref, "approve")


def test_never_a_sale_or_an_advance_order_or_an_implicit_stop():
    written = normal()
    assert not plan.steps(written)
    for row in written["price_checks"]:
        assert plan.advance(row, written) is None
        assert plan.step_order(row, written, quote={"price": 108}, position={"shares": 120}) is None
    assert "price_checks" not in normal([UP | {"after": ["missing.a"]}, DOWN | {"until": ["missing.b"]}])
    unchanged = normal([]) | {"summary": LEGACY}
    rows = position_checks.levels({"analysis": {"plan": unchanged}}, unchanged)
    assert [(r["price"], r["sell_pct"]) for r in rows] == [(100, 30), (110, 43), (80, 0)]
    assert all(r["legacy"] for r in rows)
    assert "price_checks" not in unchanged


@pytest.mark.parametrize(
    "note",
    [
        "未触发全退条件时，首次触及100美元手动卖出届时持仓的30%，随后首次触及110美元手动卖出剩余持仓的43%，其余长期持有[d:position]",
        "触及100美元卖出当时持仓的30%，触及110美元后人工确认保留长期底仓，再手动卖出剩余持仓的43%",
        "触及100美元和110美元分别人工核对短线仓与底仓，确认不动底仓后，依次手动卖出届时持仓的30%、剩余持仓的43%",
        "触及100美元、110美元分别人工核对后依次手动卖出届时持仓的30%、剩余持仓的43%，保留其余底仓",
    ],
)
def test_legacy_equivalent_phrasing_recovers_both_denominators_or_neither(note):
    def ladder(other):
        analysis = {"plan": normal([]) | {"summary": note}, "action": {"holders": other}}
        return position_checks.levels({"analysis": analysis}, analysis["plan"])

    recovered = ladder(LEGACY)
    assert [(level["price"], level["sell_pct"]) for level in recovered] == [(100, 30), (110, 43), (80, 0)]
    assert [r["sell_pct"] for r in ladder(note)] == [30, 43]
    for conflict in (note.replace("43%", "51%"), note.replace("剩余持仓", "可卖正股"), note + "，仅限放量时"):
        assert all(not row["sell_pct"] for row in ladder(conflict))


def test_legacy_uncertain_and_initial_denominators_are_never_read_as_remaining():
    def old(note):
        written = normal([]) | {"summary": note}
        return position_checks.levels({"analysis": {"plan": written}}, written)

    assert old("取消触及100美元人工核对交易仓") == []
    assert not old("不再使用收盘不高于80美元人工核对")
    assert old("许可撤销时启动复审，收盘不高于80美元只作人工复核")[0]["price"] == 80
    assert not old("收盘低于100美元复核")[0:]  # a strict inequality must not change into <=
    assert all(r["sell_pct"] == 0 for r in old(LEGACY.replace("剩余持仓", "可卖数量")))
    lines = old("反弹触及100、110美元时各卖出首次触发前总持仓的25%，其余长期持有")
    assert len(lines) == 2 and all(r["denominator"] == "initial" for r in lines)
    book = {"held": 100.0, "sellable": 100.0, "puts": 0}
    first = position_checks.allocation(lines, lines[0], {}, book, "a")
    assert first["core"] == 50
    prior = first | {"phase": "filled", "binding": "a", "client_order_id": "x", "held": 100}
    second = position_checks.allocation(lines, lines[1], {"v1": {"verdict": prior}}, book | {"held": 75}, "a")
    assert second["shares"] == 25 and second["core"] == 50


def test_a_checkpoint_requiring_a_prior_sale_cannot_also_trigger_from_the_summary():
    from test_checkpoint_reviews import price_question

    point = price_question(
        what="第二档减仓", when="首档成交后持续跟踪", question="NVDA是否已触及或超过110美元？"
    )
    point["outcomes"][0]["evidence"] = "第一笔100美元减仓已经成交，随后NVDA盘中可交易价格达到或超过110美元。"
    point["outcomes"][1]["evidence"] = "还未触及110美元。"
    terms = normal([]) | {
        "summary": "反弹触及100、110美元时各卖出首次触发前总持仓的25%，其余长期持有",
        "checkpoints": [point],
        "targets": [{"id": "t1", "price": 100, "sell_pct": 25, "basis": "touch"}],
    }
    advisory = {"symbol": "NVDA", "analysis": {"plan": terms}}
    assert position_checks.levels(advisory, plan.table(terms)) == []
    terms["targets"] = []
    rows = position_checks.levels(advisory, plan.table(terms))
    assert [(r["price"], r["sell_pct"]) for r in rows] == [(100, 0)]


@pytest.mark.parametrize("quantity", [None, 5])
async def test_only_an_active_entry_can_start_a_legacy_check_of_separate_holdings(engine, quantity):
    from test_checkpoint_reviews import event

    entry = {"id": "b1", "price": 80, "weight": 100, "why": "demo", "after": ["c1.a"], "until": ["c2.a"]}
    terms = normal([]) | {
        "summary": "启用后仅在没有独立长期仓时，触及100美元卖出届时全部正股的一半、触及110美元卖完剩余正股",
        "checkpoints": [event(), event(id="c2")],
        "later": {"entries": [entry]},
    }
    b, _, _, aid = await start(engine, terms, price=105, shares=5)
    advisory = engine.store.advisory(aid)
    assert not engine.store.plan_states(aid)
    assert not position_checks.levels(advisory, plan.table(terms))
    assert not position_checks.levels(advisory, plan.table(terms, ["c1.a", "c2.a"]))
    levels = position_checks.levels(advisory, plan.table(terms, ["c1.a"]))
    assert len(levels) == 2 and all(r["entry_guard"] and r["sell_pct"] == 0 for r in levels)
    stamp = iso(utcnow())
    for by in ["模型", "你"]:
        engine.store.mark_step(
            aid, "NVDA", "c1", status="done", settled_at=stamp, verdict={"by": by, "answer": "a"}
        )
        if by == "模型":
            await engine.planner._price_steps("NVDA", True, False, None)
            assert set(engine.store.plan_states(aid)) == {"c1"}
    if quantity:
        client = "advisor-" + "a" * 20 + "-1"
        account = engine.research.account
        request = {
            "client_order_id": client,
            "symbol": "NVDA",
            "side": "buy",
            "type": "limit",
            "qty": str(quantity),
            "limit_price": "80",
        }
        engine.store.open_order(
            dict(
                symbol="NVDA",
                client_order_id=client,
                account_id=account["id"],
                paper=account["paper"],
                request=request,
            )
        )
        engine.store.settle_order(client, "submitted", broker_order_id="example")
        b.known[client] = dict(request, id="example", shares=quantity, filled=quantity, status="filled")
    await engine.research.refresh_quotes(["NVDA"])
    await engine.planner._price_steps("NVDA", True, False, None)
    await drain(engine)
    verdict = result(engine, aid)
    assert verdict["phase"] == "observed" and verdict["entry_purchases"] == quantity
    assert "长期仓" in position_reviews.shown(levels[0], {"verdict": verdict})["result"]["advice"]
    with pytest.raises(ValueError):
        approve(engine, aid)
    assert not b.sent and not engine.llm.calls


async def test_both_reached_only_one_proposal_and_no_model_or_order(engine):
    broker, desk, watch, aid = await start(engine, normal([]) | {"summary": LEGACY})
    assert not engine.llm.calls and not broker.sent
    assert result(engine, aid)["phase"] == "ready"
    assert result(engine, aid)["shares"] == 30
    assert result(engine, aid)["remaining"] == 70
    assert result(engine, aid)["core"] == 40
    assert result(engine, aid, "v2")["phase"] == "prior"
    assert [i["step"] for i in engine.planner.pending()] == ["v1"]
    rows = engine.planner.view("NVDA", {"shares": 100})["price_checks"]
    assert "binding" not in rows[0]["result"] and not rows[2]["result"]
    with pytest.raises(ValueError):
        approve(engine, aid, "v2")
    ticket = approve(engine, aid)
    assert ticket["limit_price"] == 111 and ticket["shares"] == 30
    assert not broker.sent
    previews = [await desk.prepare(watch, ticket) for _ in range(2)]
    assert not broker.sent and "底仓" in previews[0]["cautions"][0]
    await desk.submit(watch, previews[0]["confirmation"])
    with pytest.raises(TradingRefused):
        await desk.submit(watch, previews[1]["confirmation"])
    assert len(broker.sent) == 1 and "position_review" not in broker.sent[0]
    client = broker.sent[0]["client_order_id"]
    assert result(engine, aid)["client_order_id"] == client
    # Changed holdings, a partial fill and even a wrong original receipt cannot unlock v2.
    broker.shares["NVDA"] = 70
    found = broker.known[client]
    for vals in [
        {},
        {
            "status": "filled",
            "client_order_id": "wrong",
            "symbol": "NVDA",
            "side": "sell",
            "shares": 30,
            "filled": 30,
        },
        {"status": "partially_filled", "client_order_id": client, "filled": 20},
    ]:
        found.update(vals)
        engine.position_reviews.follow("NVDA")
        await drain(engine)
        assert result(engine, aid, "v2")["phase"] == "prior"
    assert result(engine, aid)["phase"] == "partial"
    found.update(status="filled", filled=30)
    engine.position_reviews.follow("NVDA")
    await drain(engine)
    assert result(engine, aid)["phase"] == "filled"
    assert approve(engine, aid, "v2")["shares"] == 30
    assert [i["step"] for i in engine.planner.pending()] == ["v2"]
    assert len(broker.sent) == 1


@pytest.mark.parametrize(
    "change", ["quote", "bid", "shares", "closed", "plan", "account", "lifetime", "stale", "skip"]
)
async def test_preview_expires_on_change(engine, change):
    broker, desk, watch, aid = await start(engine)
    ticket = approve(engine, aid)
    preview = await desk.prepare(watch, ticket)
    if change == "quote":
        broker.last_trade = 95.0
    elif change == "bid":
        broker.last_trade = 115.0
    elif change == "shares":
        broker.shares["NVDA"] = 101.0
    elif change == "closed":
        broker.session["open"] = False
    elif change == "plan":
        write(engine)
    elif change == "account":
        broker.account_id = "other"
    elif change == "lifetime":
        engine.store.observe_equities(broker.account_id, broker.paper, set())
    elif change == "stale":
        broker.quote_age_minutes = 7
    else:
        engine.position_reviews.act("NVDA", ticket["position_review"], "skip")
    with pytest.raises(TradingRefused):
        await desk.submit(watch, preview["confirmation"])
    assert not broker.sent


@pytest.mark.parametrize("when", ["preview", "send"])
async def test_broker_review_cannot_hide_changed_holdings(engine, when):
    broker, desk, watch, aid = await start(engine)
    ticket = approve(engine, aid)

    async def change_while_reviewing(request):
        broker.shares["NVDA"] = 102.0
        return []

    if when == "send":
        preview = await desk.prepare(watch, ticket)
    broker.review_order = change_while_reviewing
    with pytest.raises(TradingRefused) as error:
        if when == "preview":
            await desk.prepare(watch, ticket)
        else:
            await desk.submit(watch, preview["confirmation"])
    assert error.value.status == 409 and not broker.sent
    assert not result(engine, aid).get("client_order_id")


async def test_stream_needs_a_sustained_touch_and_reads_one_account_for_two_levels(engine, monkeypatch):
    broker = Broker()
    broker.last_trade = 111
    await trading_desk(engine, broker)
    aid = write(engine)
    await engine.research.refresh_quotes(["NVDA"])
    monkeypatch.setattr(planner, "is_market_open", lambda: True)
    monkeypatch.setattr(planner, "session_over", lambda now: False)
    prices = {"NVDA": (111, iso(utcnow()))}
    monkeypatch.setattr(planner, "monotonic", lambda: 100)
    assert not engine.planner.pushed(prices)
    assert not engine.store.plan_states(aid)
    monkeypatch.setattr(planner, "monotonic", lambda: 100 + plan.PUSH_HOLD_SECONDS)
    crossed = engine.planner.pushed(prices)
    assert crossed == {"NVDA": {(aid, "v1"), (aid, "v2")}}
    reads = 0
    original = engine.research.read_positions

    async def counted(provider):
        nonlocal reads
        reads += 1
        return await original(provider)

    monkeypatch.setattr(engine.research, "read_positions", counted)
    await engine.planner.watch(crossed, held=crossed)
    await drain(engine)
    assert reads == 1
    assert result(engine, aid)["phase"] == "ready"
    assert result(engine, aid, "v2")["phase"] == "prior"
    assert not broker.sent and not engine.llm.calls


def test_protection_and_short_calls_affect_the_review_and_whole_share_floor():
    options = [
        {"kind": "call", "contracts": -1},
        {"kind": "put", "contracts": 2, "expiry": "2099-12-18"},
        {"kind": "put", "contracts": 3, "expiry": "2000-01-01"},
    ]
    book = position_checks.inventory(201.5, 150, [], options, utcnow())
    assert book["sellable"] == 101.5 and book["puts"] == 2
    lines = normal()["price_checks"]
    row = position_checks.allocation(lines, lines[0], {}, book, "binding")
    assert row["shares"] == 60 and row["core"] == 81.5 and row["unmatched_puts"] == 1
    book = position_checks.inventory(201.5, 59, [], options, utcnow())
    assert position_checks.allocation(lines, lines[0], {}, book, "binding")["phase"] == "reserved"
    for orders, options in (
        ([{"side": "sell", "shares": None}], []),
        ([{"side": "buy", "legs": [{"side": "sell", "shares": 1, "filled": 2}]}], []),
        ([], [{"kind": "call", "contracts": float("nan")}]),
    ):
        with pytest.raises(ValueError):
            position_checks.inventory(100, 100, orders, options, utcnow())


async def test_exit_in_an_older_outcome_vetoes_a_split_even_at_preview(engine):
    written = normal([]) | {
        "summary": LEGACY,
        "checkpoints": [
            {
                "id": "c1",
                "when": "正式披露",
                "at": None,
                "question": "触发退出？",
                "what": "复核",
                "outcomes": [
                    {"key": "a", "label": "是", "then": "核实后，退出全部剩余正股"},
                    {"key": "b", "label": "否", "then": "未触发全退条件时，继续持有"},
                ],
            }
        ],
    }
    broker, desk, watch, aid = await start(engine, written)
    ticket = approve(engine, aid)
    engine.store.mark_step(aid, "NVDA", "c1", status="done", verdict={"answer": "a"})
    with pytest.raises(TradingRefused):
        await desk.prepare(watch, ticket)
    engine.position_reviews.follow("NVDA")
    await drain(engine)
    assert result(engine, aid)["phase"] == "exit" and not broker.sent
    assert not position_checks.priority_exit("未触发全退条件时，继续持有")


async def test_original_receipt_survives_a_flat_holding_and_a_quote_outage(engine, monkeypatch):
    broker, desk, watch, aid = await start(engine)
    preview = await desk.prepare(watch, approve(engine, aid))
    await desk.submit(watch, preview["confirmation"])
    client = broker.sent[0]["client_order_id"]
    broker.known[client].update(
        status="filled", client_order_id=client, symbol="NVDA", side="sell", shares=30, filled=30
    )
    broker.shares["NVDA"] = 0
    old = broker.account_id
    broker.account_id = "another"
    engine.position_reviews.follow("NVDA")
    await drain(engine)
    assert result(engine, aid)["phase"] == "original_account" and not broker.lookups
    broker.account_id = old

    async def offline(symbols):
        raise TimeoutError

    monkeypatch.setattr(broker, "quotes", offline)
    engine.position_reviews.follow("NVDA")
    await drain(engine)
    assert result(engine, aid)["phase"] == "filled" and broker.lookups == [client]
    assert result(engine, aid, "v2")["phase"] != "ready" and len(broker.sent) == 1


def test_remaining_buys_do_not_count_closed_orders_or_turn_unknown_quantities_into_zeros():
    order = {"side": "buy", "shares": 18, "filled": 10}
    assert position_checks.open_buys([order, order | {"status": "canceled"}, order | {"side": "sell"}]) == {
        "count": 1,
        "remaining": 8,
    }
    assert position_checks.open_buys([order, {"side": "buy"}]) == {"count": 2, "remaining": None}


async def test_decision_inventory_uses_recent_orders_and_only_the_current_account(engine):
    broker, *_ = await start(engine)
    broker.working = [{"symbol": "NVDA", "side": "sell", "shares": 25, "filled": 10}]
    engine.research.working_as_of = None
    assert engine.position_reviews.context("NVDA") is None
    engine.position_reviews.prepare_context("NVDA")
    await asyncio.gather(*list(engine._tasks))
    current = engine.position_reviews.context("NVDA")
    assert current["held"] == 100 and current["sellable"] == 85 and current["orders"] == 1
    assert current["buys"] == {"count": 0, "remaining": 0}
    assert not current.get("options_key")
    broker.account_id = "new"
    await engine.research.read_positions(broker)
    assert engine.position_reviews.context("NVDA") is None and not broker.sent


async def test_quiet_stream_does_not_raise_poll_frequency_or_bypass_the_main_quote(engine, monkeypatch):
    broker = Broker()
    broker.last_trade = 80
    await trading_desk(engine, broker)
    aid = write(engine, normal([UP, {"kind": "target", "basis": "touch", "sell_pct": 20, "price": 109}]))
    monkeypatch.setattr(position_reviews, "is_market_open", lambda *_: True)
    broker.last_trade = 115
    assert await engine.position_reviews.cycle() == 15
    assert not engine.store.plan_states(aid)
    engine.research.quote("NVDA")["as_of"] = "2000-01-01T00:00:00Z"
    await engine.position_reviews.cycle()
    await drain(engine)
    assert engine.research.quote("NVDA")["price"] == 80
    assert not engine.store.plan_states(aid)
    await engine.research.refresh_quotes(["NVDA"])
    current = engine.planner._current("NVDA")
    engine.position_reviews.observe(*current, engine.research.quote("NVDA"), True, False, None)
    await drain(engine)
    assert set(engine.store.plan_states(aid)) == {"v1"}
    assert result(engine, aid)["phase"] == "exit"  # compete with a normal target, leave it to its own loop
    assert not broker.sent and not engine.llm.calls


async def test_plan_replacement_preserves_only_receipts_on_the_exact_ladder(engine):
    old = {"plan": normal([]) | {"summary": LEGACY}}
    new = {"plan": normal([ROWS[1], UP])}
    broker, desk, watch, aid = await start(engine, old["plan"])
    kept = {}
    position_checks.carry(old, new, engine.store.plan_states(aid), kept)
    assert not kept  # a ready proposal is not a receipt
    preview = await desk.prepare(watch, approve(engine, aid))
    await desk.submit(watch, preview["confirmation"])
    states = engine.store.plan_states(aid)
    position_checks.carry(old, {"plan": normal([UP, ROWS[1] | {"sell_pct": 40}])}, states, kept)
    assert not kept
    position_checks.carry(old, new, states, kept)
    assert set(kept) == {"v2"} and kept["v2"]["verdict"]["phase"] == "submitted"
    aid = write(engine, new["plan"])
    engine.store.carry_plan_states(aid, "NVDA", kept)
    client = broker.sent[0]["client_order_id"]
    broker.known[client].update(
        status="filled", client_order_id=client, symbol="NVDA", side="sell", shares=30, filled=30
    )
    broker.shares["NVDA"] = 70
    await engine.research.refresh_quotes(["NVDA"])
    await engine.planner._price_steps("NVDA", True, False, None)
    await drain(engine)
    assert result(engine, aid, "v2")["phase"] == "filled"
    assert result(engine, aid)["phase"] == "ready"
    assert len(broker.sent) == 1


async def test_closing_only_uses_reported_regular_close(engine):
    _, _, _, aid = await start(engine, price=75)
    a, t = engine.planner._current("NVDA")
    quote = {"as_of": iso(utcnow()), "price": 75}
    for q in (quote, quote | {"close": 81}):
        engine.position_reviews.observe(a, t, q, False, True, None)
    assert not engine.store.plan_states(aid)
    engine.position_reviews.observe(a, t, quote | {"close": 80}, False, True, None)
    await drain(engine)
    assert result(engine, aid, "v3")["phase"] == "observed"
    assert not engine.planner.pending()


async def test_a_level_that_warns_of_the_holding_is_put_to_the_reader_with_the_plans_reason(engine):
    warned = DOWN | {"basis": "touch", "why": "跌破前低后重估持仓[d:position]"}
    broker, _, _, aid = await start(engine, normal([UP, warned]), price=79)
    row = result(engine, aid, "v2")
    assert row["phase"] == "observed"
    [alert] = engine.store.query("SELECT * FROM alerts WHERE plan_step = 'v2'")
    assert "80 美元" in alert["body"] and "由你决定" in alert["body"]
    assert "计划写的是：跌破前低后重估持仓" in alert["body"] and "[d:" not in alert["body"]
    assert not broker.sent
    # A level above only looks at the split, and says so without asking for anything.
    shown = position_reviews.shown(normal([UP | {"sell_pct": 0}, DOWN])["price_checks"][0], {})
    assert shown["result"] is None and shown["sell_pct"] == 0


async def test_a_level_reached_without_shares_waits_again_once_some_are_bought(engine):
    warned = DOWN | {"basis": "touch"}
    broker, _, _, aid = await start(engine, normal([warned]), shares=0.0, price=79)
    assert result(engine, aid)["phase"] == "flat"
    assert not engine.store.query("SELECT * FROM alerts WHERE plan_step = 'v1'")

    async def quoted(price, shares, later=0):
        broker.last_trade, broker.shares["NVDA"] = price, shares
        broker.quote_age_minutes = -later / 60
        await engine.research.refresh_portfolio()
        await engine.research.refresh_quotes(["NVDA"])
        await engine.planner._price_steps("NVDA", True, False, None)
        await drain(engine)
        return (engine.store.plan_states(aid).get("v1") or {}).get("verdict")

    assert (await quoted(79, 0.0))["phase"] == "flat"
    assert (await quoted(79, 10.0))["phase"] == "flat"  # bought under it: it has yet to be reached again
    assert (await quoted(85, 0.0))["phase"] == "flat"
    assert await quoted(85, 10.0, later=1) is None
    assert (await quoted(79, 10.0, later=2))["phase"] == "observed"
    assert len(engine.store.query("SELECT * FROM alerts WHERE plan_step = 'v1'")) == 1


async def test_the_stream_hears_the_price_leave_a_level_reached_without_shares_and_come_back(
    engine, monkeypatch
):
    broker, _, _, aid = await start(engine, normal([DOWN | {"basis": "touch"}]), shares=0.0, price=79)
    monkeypatch.setattr(planner, "is_market_open", lambda: True)
    heard = iter(range(0, 100, 4))

    async def stream(price, later=0):
        """The price twice, far enough apart to count: whether the plan was looked at for it."""
        for _ in range(2):
            second = next(heard)
            quote = {"price": price, "as_of": iso(utcnow() + timedelta(seconds=later))}
            monkeypatch.setattr(planner, "monotonic", lambda second=second: second)
            monkeypatch.setattr(engine.research, "quote", lambda symbol, quote=quote: quote)
            named = engine.planner.pushed({"NVDA": (price, quote["as_of"])})
        if named:
            await engine.planner._price_steps("NVDA", True, False, named["NVDA"])
            await drain(engine)
        return bool(named)

    assert not await stream(85) and not await stream(79)  # still without shares
    broker.shares["NVDA"] = 10.0
    await engine.research.refresh_portfolio()
    assert not await stream(79)  # bought under it: it has yet to be reached again
    assert await stream(85, later=1) and not engine.store.plan_states(aid)["v1"]["verdict"]
    assert await stream(79, later=2) and result(engine, aid)["phase"] == "observed"
    assert len(engine.store.query("SELECT * FROM alerts WHERE plan_step = 'v1'")) == 1


async def test_positions_are_rechecked_not_served_from_cache(engine, monkeypatch):
    broker = Broker()
    broker.working = [{"id": "1", "side": "sell", "shares": 90, "status": "new", "symbol": "NVDA"}]
    _, _, _, aid = await start(engine, broker=broker)
    assert result(engine, aid)["phase"] == "reserved"
    broker.working.clear()
    with monkeypatch.context() as m:
        m.setattr("advisor.position_reviews.READ_SECONDS", 0.005)
        m.setattr(broker, "open_orders", lambda *_: asyncio.sleep(10))
        engine.position_reviews.follow("NVDA")
        await drain(engine)
        assert result(engine, aid)["phase"] == "unavailable"
        with pytest.raises(ValueError):
            approve(engine, aid)
    engine.position_reviews.follow("NVDA")
    await drain(engine)
    assert result(engine, aid)["phase"] == "ready"


async def test_api_explicit_split_approval_and_separate_submit(engine, monkeypatch):
    broker, _, _, aid = await start(engine)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    app = create_app(engine.config)
    transport = httpx.ASGITransport(app=app)
    path = "/api/stocks/NVDA/plan/position-checks/v1"
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        await client.post("/api/login", json={"password": "correct horse"})

        def slow(*args, **kwargs):
            pytest.fail("An approval card must not wait for a full snapshot or the fill history")

        monkeypatch.setattr(engine.research, "snapshot", slow)
        monkeypatch.setattr(engine.research, "fills", slow)
        view = (await client.get("/api/stocks/NVDA?card=true")).json()
        assert view["plan"]["advisory_id"] == aid and view["plan"]["price_checks"]
        state = (await client.get("/api/stocks/NVDA/orders?card=true")).json()
        assert "fills" not in state and not state["unreadable"] and not state["unsettled"]
        body = {"advisory_id": aid, "token": result(engine, aid)["token"]}
        assert (await client.post(path, json=body)).status_code == 422
        body["action"] = "approve"
        assert (await client.post(path, json=body | {"shares": 90})).status_code == 422
        assert (await client.post(path, json=body | {"token": "old"})).status_code == 409
        response = await client.post(path, json=body)
        assert response.status_code == 200, response.text
        assert not broker.sent
        answer = {"confirmation": response.json()["confirmation"], "confirmed": False}
        url = "/api/stocks/NVDA/orders"
        assert (await client.post(url, json=answer)).status_code == 400
        assert not broker.sent
        answer["confirmed"] = True
        assert (await client.post(url, json=answer)).status_code == 200
        assert (await client.post(url, json=answer)).status_code == 200
        assert len(broker.sent) == 1 and int(broker.sent[0]["qty"]) == 30
        await drain(engine)
        assert (await client.post(path, json=body)).status_code == 409
