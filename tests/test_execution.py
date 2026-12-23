"""Execution review is evidence only. No clock, live account or price feed needed."""

from advisor.analytics.execution import monthly
from advisor.util import parse_iso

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
    assert review(ORDER)["result"] == "followed"
    assert "difference" not in review(ORDER)
    changed = ORDER | {"request": ORDER["request"] | {"qty": "12"}}
    row = review(changed, fills=[FILL, FILL | {"price": 101, "shares": 1}, FILL | {"order_id": "different"}])
    assert (row["result"], row["difference"], row["filled"]) == ("changed", 2, 4)
    assert review(ORDER | {"request": ORDER["request"] | {"side": "sell"}})["result"] == "changed"
    assert not monthly("2026-02", NOW, [TRIGGER], [ORDER], [], {"SPY": DATES}, True)["outside"]


def test_unknown_refused_missing_sessions_split_and_overlap_are_not_inaction():
    assert review()["result"] == "idle"
    assert review(days=set())["result"] == "unknown"
    for status in ("rejected", "unknown", "awaiting_approval"):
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
    row = review(sale, trigger=stop, fills=[FILL | {"side": "sell"}])
    assert row["result"] == "changed" and row["difference"] == -3
    assert review(trigger=stop | {"blocked": True})["result"] == "unknown"
    bracket = ORDER | {"request": ORDER["request"] | {"stop_loss": {"stop_price": "80"}}}
    assert (
        review(bracket, trigger=TRIGGER | {"ticket": TRIGGER["ticket"] | {"stop_loss": 90}})["result"]
        == "changed"
    )


def test_a_standing_receipt_proves_completion_but_not_a_price():
    standing = ORDER | {
        "origin": 1,
        "linked": "b1",
        "standing_status": "filled",
        "settled_at": "2026-02-04T16:00:00Z",
    }
    row = review(standing, trigger=TRIGGER | {"ticket": None})
    assert row["result"] == "followed" and "difference" not in row
    assert (
        review(standing | {"settled_at": "2026-02-05T16:00:00Z"}, trigger=TRIGGER | {"ticket": None})[
            "result"
        ]
        == "unknown"
    )
