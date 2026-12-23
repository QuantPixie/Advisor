"""Execution review is evidence only. No clock, live account or price feed needed."""

import pytest
from test_service import engine as engine
from test_service import session_open as session_open

from advisor.analytics.execution import monthly
from advisor.util import iso, market_day, parse_iso, utcnow

NOW = parse_iso("2026-02-07T15:00:00Z")
DATES = {"2026-02-02", "2026-02-03", "2026-02-04"}
TRIGGER = dict(
    symbol="ACME",
    advisory_id=1,
    step_id="b1",
    status="due",
    due_at="2026-01-30T16:00:00Z",
    split_at=None,
    done_by=None,
    analysis={"entries": [{"id": "b1", "price": 100}]},
    ticket={"side": "buy", "shares": 10},
)
ORDER = dict(
    symbol="ACME",
    id=4,
    client_order_id="private",
    broker_order_id="receipt",
    created_at="2026-02-02T16:00:00Z",
    status="submitted",
    request={"symbol": "ACME", "side": "buy", "qty": "11", "limit_price": "100"},
)
FILL = dict(symbol="ACME", side="buy", shares=3, price=99, at="2026-02-02T16:00:02Z", order_id="receipt")


def review(*orders, fills=(), trigger=TRIGGER, days=DATES):
    report = monthly("2026-01", NOW, [trigger], list(orders), list(fills), {"SPY": DATES, "ACME": days}, True)
    return report["triggers"][0]


def test_three_sessions_cross_month_and_only_real_fills_can_measure_the_difference():
    trigger = TRIGGER | {"trigger_qty": 10}
    assert review(ORDER, trigger=trigger, fills=[FILL | {"shares": 11}])["result"] == "followed"
    assert "difference" not in review(ORDER)
    changed = ORDER | {"request": ORDER["request"] | {"qty": "12"}}
    row = review(
        changed,
        trigger=trigger,
        fills=[FILL, FILL | {"price": 101, "shares": 9}, FILL | {"order_id": "different"}],
    )
    assert (row["result"], row["difference"], row["filled"]) == ("changed", -6, 12)
    assert (
        review(
            ORDER | {"request": ORDER["request"] | {"side": "sell"}},
            fills=[FILL | {"side": "sell", "shares": 11}],
        )["result"]
        == "changed"
    )
    assert not monthly("2026-02", NOW, [TRIGGER], [ORDER], [], {"SPY": DATES}, True)["outside"]


def test_unknown_refused_missing_sessions_split_and_overlap_are_not_inaction():
    assert review()["result"] == "idle"
    assert review(days=set())["result"] == "unknown"
    assert review(ORDER | {"status": "rejected"})["result"] == "rejected"
    for status in ("unknown", "awaiting_approval"):
        assert review(ORDER | {"status": status})["result"] == "unknown"
    assert review(ORDER, trigger=TRIGGER | {"split_at": "2026-02-01"})["result"] == "unknown"
    rows = monthly("2026-01", NOW, [TRIGGER, TRIGGER | {"advisory_id": 2}], [ORDER], [], {"SPY": DATES}, True)
    assert [r["result"] for r in rows["triggers"]] == ["unknown", "unknown"]


def test_standing_completion_links_only_to_original_step_or_recorded_event_action():
    order = ORDER | {"origin": 1, "linked": "c1"}
    trigger = TRIGGER | {"done_by": "private", "ticket": None}
    assert review(order, trigger=trigger, fills=[FILL | {"shares": 11}])["result"] == "followed"
    assert not review(order)["receipts"]
    outside = monthly("2026-02", NOW, [], [ORDER], [], {}, True)["outside"]
    assert outside[0]["id"] == 4 and "private" not in str(outside)


def test_retained_steps_exclude_copied_triggers_and_other_accounts(store):
    record = dict(
        symbol="ACME",
        created_at="2026-01-15T14:00:00Z",
        trigger="manual",
        news_ids=[],
        stance="buy",
        conviction=3,
        importance=3,
        headline="Example",
        analysis={"plan": TRIGGER["analysis"]},
        context={"share_scope": "paper", "data_mode": "live", "ticket": TRIGGER["ticket"]},
    )
    for date in ("2026-01-15", "2026-02-01"):
        aid = store.add_advisory(record | {"created_at": date + "T15:00:00Z"})
        store.mark_step(aid, "ACME", "b1", status="due", due_at=TRIGGER["due_at"])
    store.open_order(ORDER | {"account_id": "first", "paper": True})
    triggers, orders = store.execution_ledger("2026", "2030", "live", {"id": "other", "paper": True}, "paper")
    assert not orders
    assert len(triggers) == 1 and triggers[0]["ticket"]["shares"] == 10
    assert not store.execution_ledger("2026", "2030", "live", {"id": "other", "paper": False}, "live")[0]


def test_price_amendments_and_real_sale_proceeds():
    stop = TRIGGER | {"step_id": "s1", "analysis": {"stop": {"id": "s1", "price": 100}}, "held": 11}
    sale = ORDER | {
        "request": ORDER["request"] | {"side": "sell", "stop_price": "96", "replaces": "original"}
    }
    row = review(sale, trigger=stop | {"trigger_qty": 11}, fills=[FILL | {"side": "sell", "shares": 11}])
    assert row["result"] == "changed" and row["difference"] == -11
    assert review(trigger=stop | {"blocked": True})["result"] == "unknown"
    bracket = ORDER | {"request": ORDER["request"] | {"stop_loss": {"stop_price": "80"}}}
    assert (
        review(
            bracket,
            fills=[FILL | {"shares": 11}],
            trigger=TRIGGER | {"trigger_qty": 11, "ticket": TRIGGER["ticket"] | {"stop_loss": 90}},
        )["result"]
        == "changed"
    )


def test_a_standing_receipt_proves_completion_but_not_a_price():
    standing = ORDER | {
        "origin": 1,
        "linked": "b1",
        "standing_status": "filled",
        "settled_at": "2026-02-04T16:00:00Z",
    }
    # A standing "filled" flag alone includes partial fills.
    assert review(standing)["result"] == "unknown"
    standing |= {"terminal": "filled", "executed": 11, "filled_at": standing["settled_at"]}
    row = review(standing, trigger=TRIGGER | {"ticket": None})
    assert row["result"] == "followed" and "difference" not in row
    assert (
        review(standing | {"filled_at": "2026-02-05T16:00:00Z"}, trigger=TRIGGER | {"ticket": None})["result"]
        == "unknown"
    )


def test_event_branch_preserves_unfilled_rejected_and_unknown_receipts():
    event = TRIGGER | {
        "step_id": "r1",
        "analysis": {"later": {"sells": [{"id": "r1", "after": ["c1.b"], "sell_pct": 50}]}},
    }
    for standing, status, expected in (
        ("failed", "rejected", "rejected"),
        ("unknown", "unknown", "unknown"),
        ("unfilled", "submitted", "unfilled"),
    ):
        order = ORDER | {
            "linked": "c1",
            "branch": "b",
            "origin": 1,
            "status": status,
            "standing_status": standing,
            "request": ORDER["request"] | {"side": "sell"},
        }
        result = review(order, trigger=event)
        assert (result["result"], len(result["receipts"])) == (expected, 1)
        assert not review(order | {"branch": "a"}, trigger=event)["receipts"]


def test_execution_uses_trigger_size_not_written_position_or_first_draft():
    for step_id, qty, side in (
        ("b1", 20, "buy"),
        ("b1", 100, "buy"),
        ("s1", 120, "sell"),
        ("t2", 25, "sell"),
    ):
        step = {"id": step_id, "price": 100, "sell_pct": 50}
        plan = {"b1": TRIGGER["analysis"], "s1": {"stop": step}, "t2": {"targets": [step]}}[step_id]
        trigger = TRIGGER | {"step_id": step_id, "analysis": plan, "held": 100}
        order = ORDER | {"request": ORDER["request"] | {"qty": str(qty), "side": side}}
        fills = [FILL | {"shares": qty, "price": 100, "side": side}]
        assert review(order, trigger=trigger | {"trigger_qty": qty}, fills=fills)["result"] == "followed"
        assert review(order, trigger=trigger, fills=fills)["result"] == "unknown"


def test_canceled_reorder_counts_only_fills_and_partial_is_separate():
    order = ORDER | {"request": ORDER["request"] | {"qty": "10"}}
    canceled = order | {"terminal": "canceled", "executed": 0}
    again = order | {"id": 5, "client_order_id": "two", "broker_order_id": "r2"}
    trigger = TRIGGER | {"trigger_qty": 10}
    assert (
        review(canceled, again, trigger=trigger, fills=[FILL | {"order_id": "r2", "shares": 10}])["result"]
        == "followed"
    )
    assert review(order, trigger=trigger, fills=[FILL])["result"] == "partial"
    assert review(canceled, trigger=trigger)["result"] == "unfilled"
    assert review(order, trigger=trigger)["result"] == "unknown"


@pytest.mark.parametrize(("multiple", "lots"), [(2, 0), (1, 1)])
async def test_execution_snapshot_survives_setback_and_tracks_the_readers_size(
    engine, session_open, multiple, lots
):
    from test_service import a_live_plan, confirmed_for, priced

    broker, desk, watch, advisory = await a_live_plan(engine, holding=False)
    engine.settings.update({"trading": {"standing": True}})
    engine.planner.set_multiplier(watch, advisory["id"], multiple, lots)
    step = (await engine.stock("NVDA"))["plan"]["entries"][0]
    await confirmed_for(engine, desk, watch, step)
    priced(engine, step["price"] - 0.1)
    await engine.planner.watch(["NVDA"])
    sent = broker.sent[0]
    key = sent["client_order_id"]
    broker.known[key].update(status="expired", shares=float(sent["qty"]), filled=0)
    await engine.planner.follow(key)
    assert engine.store.plan_states(advisory["id"])["b1"]["due_at"] is None
    context = advisory["context"]
    rows, _ = engine.store.execution_ledger(
        "2000", "2099", context["data_mode"], engine.research.account, context["share_scope"]
    )
    assert len(rows) == 1
    assert (
        rows[0]["trigger_qty"] == step["shares"]
        and rows[0]["plan_multiplier"] == multiple
        and rows[0]["plan_lots"] == lots
    )


async def test_current_holdings_size_second_target_and_stop(engine):
    from test_service import a_live_plan

    broker, _, _, advisory = await a_live_plan(engine)
    broker.shares["NVDA"] = 50
    await engine.research.refresh_portfolio()
    table = engine.planner.table(advisory)
    table["targets"].append(table["targets"][0] | {"id": "t2", "sell_pct": 50})
    assert engine.planner._execution_sizes(advisory, table)["t2"] == 25
    broker.shares["NVDA"] = 120
    await engine.research.refresh_portfolio()
    assert engine.planner._execution_sizes(advisory, table)["s1"] == 120
    engine.research.errors["account"] = "offline"
    assert not engine.planner._execution_sizes(advisory, table)


async def test_only_same_order_terminal_counts_and_never_changes_desk(engine):
    from test_service import a_live_plan

    broker, _, _, _ = await a_live_plan(engine)
    order = ORDER.copy()
    found = dict(
        id="receipt",
        client_order_id="private",
        symbol="ACME",
        side="buy",
        shares=11,
        filled=0,
        status="canceled",
    )
    broker.known["private"] = found | {"id": "wrong"}
    await engine.research.execution_ends([order], True)
    assert "terminal" not in order
    broker.known["private"] = found
    await engine.research.execution_ends([order], True)
    assert order["terminal"] == "canceled" and order["executed"] == 0
    assert not broker.sent and not engine.store.order("private")


@pytest.mark.parametrize("with_order", [False, True])
def test_store_links_failed_event_to_immediate_action_even_before_submission(store, with_order):

    now = utcnow()
    stamp = iso(now)
    plan = {"later": {"sells": [{"id": "r1", "sell_pct": 50, "after": ["c1.b"]}]}}
    aid = store.add_advisory(
        dict(
            symbol="ACME",
            created_at=stamp,
            trigger="manual",
            news_ids=[],
            stance="buy",
            conviction=3,
            importance=3,
            headline="Example",
            analysis={"plan": plan},
            context={"share_scope": "paper", "data_mode": "live"},
        )
    )
    store.mark_step(aid, "ACME", "r1", status="due", due_at=stamp)
    sid = store.add_standing(
        dict(
            symbol="ACME",
            advisory_id=aid,
            step_id="c1",
            branch="b",
            account_id="test",
            paper=True,
            ticket={"side": "sell", "shares": 50},
            condition="test",
            expires_at="2099",
        )
    )
    if with_order:
        assert store.open_order(
            ORDER | {"account_id": "test", "paper": True, "request": ORDER["request"] | {"side": "sell"}}
        )
        assert store.settle_order("private", "rejected")
    store.settle_standing(sid, "failed", client_order_id="private")
    rows, orders = store.execution_ledger("2000", "2099", "live", {"id": "test", "paper": True}, "paper")
    assert len(orders) == 1 and orders[0]["branch"] == "b"

    result = monthly(market_day(now).isoformat()[:7], now, rows, orders, [], {}, True)
    row = result["triggers"][0]
    assert row["result"] == "rejected" and len(row["receipts"]) == 1 and not result["outside"]


def test_legacy_event_missing_outcome_reference_is_not_silent():
    event = TRIGGER | {"step_id": "r1", "analysis": {"later": {"sells": [{"id": "r1", "sell_pct": 50}]}}}
    order = ORDER | {
        "origin": 1,
        "linked": "c1",
        "standing_status": "unfilled",
        "request": ORDER["request"] | {"side": "sell"},
    }
    row = review(order, trigger=event)
    assert row["result"] == "unknown" and row["receipts"][0]["id"] == 4
    assert not review(order | {"origin": 2}, trigger=event)["receipts"]


async def test_an_outcome_the_reader_takes_back_leaves_no_trigger_in_the_review(engine, session_open):
    """Rule: what a mistaken outcome called for is not counted, and one said again is counted once."""
    from test_service import a_live_plan, asking

    point = asking(None, "investor day", "gap disclosed?", "sell", "wait", id="e1")
    sell = {"kind": "sell", "basis": "touch", "price": None, "sell_pct": 50, "why": "x", "after": ["e1.a"]}
    _, _, _, advisory = await a_live_plan(engine, checkpoints=[point], exits=[sell | {"until": []}])
    planner, context = engine.planner, advisory["context"]

    def counted():
        account = engine.research.account
        found = engine.store.execution_ledger(
            "2000", "2099", context["data_mode"], account, context["share_scope"]
        )
        return [(row["step_id"], row["event_ref"]) for row in found[0]]

    for outcome, expected in (
        ("a", [("r1", "c1.a")]),
        ("a", [("r1", "c1.a")]),  # said twice, it is still one trigger
        (None, []),
        ("a", [("r1", "c1.a")]),
        ("b", []),  # corrected at once, without taking it back first
        ("a", [("r1", "c1.a")]),
    ):
        planner.resolve("NVDA", "c1", outcome)
        assert counted() == expected
    # What the reader did about it did happen, whatever is said of the event afterwards.
    planner.settle("NVDA", "r1", "done")
    planner.resolve("NVDA", "c1", None)
    assert counted() == [("r1", "c1.a")]


async def test_an_order_sent_for_an_outcome_stays_in_the_review_after_a_correction(store):
    record = dict(
        symbol="ACME",
        created_at="2026-01-15T14:00:00Z",
        trigger="manual",
        news_ids=[],
        stance="buy",
        conviction=3,
        importance=3,
        headline="Example",
        analysis={"plan": {"later": {"sells": [{"id": "r1", "sell_pct": 50, "after": ["c1.a"]}]}}},
        context={"share_scope": "paper", "data_mode": "live"},
    )
    aid = store.add_advisory(record)
    account, due = {"id": "one", "paper": True}, "2026-01-16T15:00:00Z"
    store.mark_step(aid, "ACME", "r1", status="due", due_at=due)
    store.remember_execution({"id": aid}, "r1", due, 5, "c1.a", "sent-1")
    store.remember_execution({"id": aid}, "r1", due, 5, "c10.a", None)
    store.withdraw_executions(aid, "c1", "b")
    rows, _ = store.execution_ledger("2026", "2030", "live", account, "paper")
    # The order went out, and another event's step is not this one's to take back.
    assert [(row["event_ref"], row["done_by"]) for row in rows] == [("c1.a", "sent-1"), ("c10.a", None)]
    store.withdraw_executions(aid, "c10", None)
    rows, _ = store.execution_ledger("2026", "2030", "live", account, "paper")
    assert [row["event_ref"] for row in rows] == ["c1.a"]
