"""An event whose outcome is read off a first-hand text: the desk's own door for its orders."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from test_service import NO_ANSWER, a_live_plan, asking, engine  # noqa: F401

from advisor import backup
from advisor.event_bundles import Bundles
from advisor.store import Store
from advisor.trading import TradingRefused, checked_outcome
from advisor.util import iso, utcnow

CIK, PERIOD, ACCESSION = 1045810, "2026-10-25", "0001045810-26-000096"
SPEC = {"cik": CIK, "form": "10-Q", "period": PERIOD, "due": "2099-01-01"}
SHA = "ab" * 32
# Two questions the text is read by, and the table that says which outcome their answers come to.
CHECKS = {
    "items": [
        {
            "id": "restated",
            "ask": "原文是否写明重述以前期间的财务报表？",
            "where": ["restate"],
            "absent": "no",
        },
        {"id": "weakness", "ask": "原文是否披露内部控制重大缺陷？", "where": ["Item 4"], "absent": "unknown"},
    ],
    "table": [
        {"when": {"restated": "yes"}, "outcome": "b"},
        {"when": {"restated": "no", "weakness": "no"}, "outcome": "a"},
    ],
    "else": "unknown",
}
ANSWERS = {"a": ("no", "no"), "b": ("yes", "no"), "c": ("no", "yes"), "unknown": ("no", "unknown")}


def switch(engine, on: bool) -> None:  # noqa: F811
    """``trading.standing_on_source``, set as the Settings page would."""
    engine.settings._values["trading"]["standing_on_source"] = on


def finding(outcome: str, stage: str = "fast", **more: Any) -> dict[str, Any]:
    restated, weakness = ANSWERS[outcome]
    said = {
        "source": "sec_filing",
        "doc_id": ACCESSION,
        "url": f"https://www.sec.gov/Archives/edgar/data/{CIK}/{ACCESSION.replace('-', '')}/nvda.htm",
        "sha256": SHA,
        "published_at": iso(utcnow() - timedelta(seconds=5)),
        "filed_on": "2026-12-09",
        "outcome": outcome,
        "reason": "",
        "spec": {"cik": CIK, "form": "10-Q", "period": PERIOD},
        "evidence": [{"outcome": outcome, "quote": "…"}]
        if stage == "review"
        else [
            {"id": "restated", "answer": restated, "by": "rule" if restated == "no" else "jev", "quote": "…"},
            {"id": "weakness", "answer": weakness, "by": "jev", "quote": "Item 4 …"},
        ],
    }
    return said | more


def authorised(engine, desk, watch, preview):  # noqa: F811
    """Confirm what was shown; the watch is then taken to have been on file for a minute, so that
    a text made public seconds ago came after it."""
    row = desk.authorise_watch(watch, preview["confirmation"])[0]
    earlier = iso(utcnow() - timedelta(seconds=60))
    engine.store.execute("UPDATE event_watches SET armed_at = ? WHERE id = ?", (earlier, row["id"]))
    return row


def three_way() -> tuple[dict[str, Any], dict[str, Any]]:
    """An event with three outcomes, and a list whose table reaches each."""
    point = asking(None, "正式季报", "是否确认重述？", "继续持有", "卖出", id="e1")
    point["outcomes"].append(
        {**point["outcomes"][0], "key": "c", "label": "有内控缺陷但不重述", "then": "观望"}
    )
    table = [*CHECKS["table"], {"when": {"restated": "no", "weakness": "yes"}, "outcome": "c"}]
    return point, CHECKS | {"table": table}


async def armed(
    engine,  # noqa: F811
    *,
    shares: float = 40.0,
    cap: float | None = 60.0,
    orders=None,
    point=None,
    checks=None,
    lots: int = 0,
    **more,
):
    """A plan with one awaited event, every switch on, and a watch on file for that event."""
    point = point or asking(None, "正式季报", "是否确认重述？", "继续持有", "卖出", id="e1")
    broker, desk, watch, advisory = await a_live_plan(engine, checkpoints=[point])
    plain = broker.quotes

    async def with_book_time(symbols):  # the book's own time, as Alpaca gives it
        return {s: q | {"quote_at": q["as_of"]} for s, q in (await plain(symbols)).items()}

    broker.quotes = with_book_time
    broker.shares = {"NVDA": shares} if shares else {}
    engine.store.execute("UPDATE watchlist SET cik = ? WHERE symbol = 'NVDA'", (str(CIK),))
    watch = engine.store.watch("NVDA")
    if cap is not None:
        analysis = advisory["analysis"] | {"position_cap_pct": cap}
        engine.store.execute(
            "UPDATE advisories SET analysis = json(?), plan_lots = ? WHERE id = ?",
            (json.dumps(analysis, ensure_ascii=False), lots, advisory["id"]),
        )
    # No switch for a model's finding at the event's own time: this door does not ask for it.
    engine.settings.update({"trading": {"standing": True, "standing_on_model": False, "max_order_pct": 50}})
    switch(engine, True)
    price = engine.research.quote("NVDA")["price"]
    event = advisory["analysis"]["plan"]["checkpoints"][0]["id"]
    orders = (
        orders(price)
        if callable(orders)
        else orders
        or {
            "a": {"side": "buy", "type": "limit", "shares": 5, "limit_price": round(price * 1.02, 2)},
            "b": {"side": "sell", "type": "limit", "sell_pct": 100, "limit_price": round(price * 0.9, 2)},
        }
    )
    terms = dict(advisory_id=advisory["id"], event_id=event, source="sec_filing", spec=SPEC)
    terms |= {"orders": orders, "checks": checks or CHECKS}
    preview = await desk.prepare_watch(watch, **terms, days=3, extended=True, **more)
    row = authorised(engine, desk, watch, preview)
    return broker, desk, watch, advisory, row, preview, terms


def statuses(engine, watch_id: int) -> dict[str, str]:  # noqa: F811
    return {order["branch"]: order["status"] for order in engine.store.event_watch(watch_id)["orders"]}


@pytest.fixture(autouse=True)
def trading_hours(monkeypatch):
    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: False)


async def test_the_outcome_read_off_the_text_sends_its_order_once_and_voids_the_other(engine):  # noqa: F811
    broker, desk, _, _, row, preview, _ = await armed(engine, rehearsal={"outcome": "a"})
    assert [(o["key"], o["shares_now"]) for o in preview["orders"]] == [("a", 5), ("b", 40)]
    assert preview["checks"] == CHECKS and preview["rehearsal"] == {"outcome": "a"}
    assert "account_id" not in row and row["status"] == "armed" and row["checks"] == CHECKS
    assert [o["key"] for o in row["outcomes"]] == ["a", "b"] and all(o["criteria"] for o in row["outcomes"])
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert said["fired"] and said["outcome"] == "a" and said["decided"] and len(broker.sent) == 1
    sent = broker.sent[0]
    assert (sent["side"], sent["type"], sent["qty"], sent["time_in_force"]) == ("buy", "limit", "5", "day")
    assert sent["client_order_id"].startswith("advisor-src-")
    assert engine.store.event_watch(row["id"])["status"] == "decided"
    assert statuses(engine, row["id"]) == {"a": "fired", "b": "void"}
    assert said["standing_id"] == desk.watches("NVDA")[0]["orders"][0]["id"]
    # The same finding again, a restart's replay, another text or the other outcome: nothing more.
    for stage, again in (("fast", "a"), ("fast", "b"), ("review", "a")):
        await desk.on_verdict(row["id"], stage, finding(again, stage))
    other = finding("b", doc_id="0001045810-26-000097")
    other["url"] = other["url"].replace("000096", "000097")
    assert not (await desk.on_verdict(row["id"], "fast", other))["recorded"]
    assert len(broker.sent) == 1


async def test_the_ordinary_doors_cannot_reach_it(engine):  # noqa: F811
    broker, desk, watch, advisory, row, _, terms = await armed(engine)
    event = terms["event_id"]
    engine.settings.update({"trading": {"standing_on_model": True}})
    # A step come due, the event answered at its own time or read off the news: to each, not there.
    for branch in ("a", "b", "due"):
        for by_model in (True, False):
            assert await desk.fire("NVDA", advisory["id"], event, branch, by_model) is None
    assert statuses(engine, row["id"]) == {"a": "armed", "b": "armed"} and not broker.sent
    assert {order["watch_id"] for order in desk.standing("NVDA")} == {row["id"]}
    ticket = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    with pytest.raises(TradingRefused, match="事件狙击"):
        await desk.prepare_standing(
            watch, ticket, advisory_id=advisory["id"], step_id=event, branch="a", condition="x"
        )
    with pytest.raises(TradingRefused, match="已经有一条"):
        await desk.prepare_watch(watch, **terms, days=1)


async def test_whatever_ends_the_event_or_the_watch_ends_its_orders(engine):  # noqa: F811
    broker, desk, watch, advisory, row, _, terms = await armed(engine)
    store = engine.store

    async def again():
        preview = await desk.prepare_watch(watch, **terms, days=1)
        return authorised(engine, desk, watch, preview)

    desk.revoke_watch("NVDA", row["id"])  # the reader takes it back
    assert statuses(engine, row["id"]) == {"a": "revoked", "b": "revoked"}
    row = await again()  # the event is dealt with by hand: the caller ends the watch for it
    ended = store.void_event_watches(
        "NVDA", advisory_id=advisory["id"], event_id=terms["event_id"], reason="手动"
    )
    assert [w["id"] for w in ended] == [row["id"]] and statuses(engine, row["id"]) == {
        "a": "void",
        "b": "void",
    }
    row = await again()  # the keys change: every watch, whatever the stock
    assert (
        len(store.void_event_watches(reason="换账户")) == 1
        and store.event_watch(row["id"])["status"] == "void"
    )
    row = await again()  # a quick reading that names nothing ends it undecided
    assert not (await desk.on_verdict(row["id"], "fast", finding("unknown")))["decided"]
    assert statuses(engine, row["id"]) == {"a": "void", "b": "void"}
    row = await again()  # past its date
    store.execute("UPDATE event_watches SET expires_at = ? WHERE id = ?", (iso(utcnow()), row["id"]))
    assert store.event_watches("NVDA") == [] and store.event_watch(row["id"])["status"] == "expired"
    assert set(statuses(engine, row["id"]).values()) == {"expired"}
    row = await again()  # a new plan: never carried over, and the plan says how many it ended
    assert store.event_watch_on(advisory["id"], terms["event_id"])["id"] == row["id"]
    from advisor.analytics.plan import inherited

    plan = advisory["analysis"]["plan"]
    order = store.event_watch(row["id"])["orders"][0]
    assert isinstance(inherited(order, plan, plan, was=[], now=[]), str)
    store.add_advisory({k: advisory[k] for k in advisory if k != "id"} | {"context": {}, "news_ids": []})
    assert store.latest_advisory("NVDA")["context"]["watches_voided"] == 1
    assert store.event_watch(row["id"])["status"] == "void" and set(statuses(engine, row["id"]).values()) == {
        "void"
    }
    assert not (await desk.on_verdict(row["id"], "fast", finding("a")))["recorded"] and not broker.sent


@pytest.mark.parametrize(
    "fast, review, sent",
    [("unknown", None, 0), ("a", "unknown", 0), ("a", "b", 0), ("b", "b", 1)],
)
async def test_a_review_that_spoke_first_stops_it_and_never_sends(engine, fast, review, sent):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine)
    if review:
        said = await desk.on_verdict(row["id"], "review", finding(review, "review"))
        assert said["recorded"] and not said["fired"] and not broker.sent
    said = await desk.on_verdict(row["id"], "fast", finding(fast))
    assert said["fired"] == bool(sent) and len(broker.sent) == sent
    if sent:
        assert (broker.sent[0]["side"], broker.sent[0]["qty"]) == ("sell", "40")
    else:  # nothing is kept for later: a second finding about the text finds no watch in service
        assert engine.store.event_watch(row["id"])["status"] == "void"
        assert engine.store.event_watches("NVDA") == []


@pytest.mark.parametrize(
    "wrong",
    [
        {"source": "press_release"},
        {"spec": {"cik": 320193, "form": "10-Q", "period": PERIOD}},
        {"spec": {"cik": CIK, "form": "10-Q/A", "period": PERIOD}},
        {"spec": {"cik": CIK, "form": "10-Q", "period": "2026-07-26"}},
        {"doc_id": "not-an-accession"},
        {"url": "https://example.com/Archives/edgar/data/1045810/000104581026000096/nvda.htm"},
        {"published_at": iso(utcnow() - timedelta(days=30))},
        {"sha256": ""},
        {"filed_on": "2099-01-02"},
        {"filed_on": None},
        {"outcome": "z"},
        # What the quick reading rests on: every item answered, and the table worked out over again.
        {"evidence": [{"id": "restated", "answer": "no", "by": "rule", "quote": ""}]},
        {"evidence": finding("b")["evidence"]},
        {"evidence": [{"outcome": "a", "quote": "…"}]},
        {"evidence": [e | {"quote": " "} for e in finding("a")["evidence"]]},
        {"evidence": [e | {"by": "rule"} for e in finding("a")["evidence"]]},  # not the list's ``absent``
    ],
)
async def test_a_finding_about_anything_but_the_text_named_is_not_heard(engine, wrong):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine)
    said = await desk.on_verdict(row["id"], "fast", finding("a") | wrong)
    assert not said["recorded"] and not said["fired"] and not broker.sent
    assert engine.store.event_watch(row["id"])["status"] == "armed"


def test_the_table_is_worked_out_from_the_answers_and_nothing_else():
    assert checked_outcome(CHECKS, finding("a")["evidence"]) == "a"
    assert checked_outcome(CHECKS, finding("b")["evidence"]) == "b"
    assert checked_outcome(CHECKS, finding("unknown")["evidence"]) == "unknown"
    assert checked_outcome(CHECKS, [*finding("a")["evidence"], finding("a")["evidence"][0]]) == "unknown"
    assert checked_outcome(None, finding("a")["evidence"]) == "unknown"
    # Nothing new since the text the list was signed against: only for an item that asks after
    # something new, only "no", only against that very text.
    earlier = "0001045810-26-000075"
    items = [CHECKS["items"][0], CHECKS["items"][1] | {"new_only": True}]
    signed = CHECKS | {"items": items, "baseline": {"doc_id": earlier}}
    same = {"id": "weakness", "answer": "no", "by": "baseline", "quote": "", "baseline_doc_id": earlier}
    rest = finding("a")["evidence"][0]
    assert checked_outcome(signed, [rest, same]) == "a"
    assert checked_outcome(signed, [rest, same | {"answer": "yes"}]) == "unknown"
    assert checked_outcome(signed, [rest, same | {"baseline_doc_id": ACCESSION}]) == "unknown"
    assert (
        checked_outcome(CHECKS | {"baseline": {"doc_id": earlier}}, [rest, same]) == "unknown"
    )  # not new_only
    assert checked_outcome(signed | {"baseline": None}, [rest, same]) == "unknown"


async def test_a_list_has_to_reach_every_outcome_of_the_event_before_it_is_signed(engine):  # noqa: F811
    _, desk, watch, _, row, _, terms = await armed(engine)
    desk.revoke_watch("NVDA", row["id"])
    for bad in (None, CHECKS | {"table": CHECKS["table"][:1]}, CHECKS | {"items": []}):
        with pytest.raises(TradingRefused, match="核对清单"):
            await desk.prepare_watch(watch, **(terms | {"checks": bad}), days=1)
    with pytest.raises(TradingRefused, match="走向"):
        await desk.prepare_watch(watch, **(terms | {"orders": {"z": terms["orders"]["a"]}}), days=1)
    with pytest.raises(TradingRefused, match="10-Q"):
        await desk.prepare_watch(watch, **(terms | {"spec": SPEC | {"form": "8-K"}}), days=1)
    with pytest.raises(TradingRefused, match="限价"):
        market = {"a": {"side": "buy", "type": "market", "shares": 1}}
        await desk.prepare_watch(watch, **(terms | {"orders": market}), days=1)


async def test_of_three_outcomes_only_the_one_named_sends_its_order(engine):  # noqa: F811
    point, checks = three_way()
    broker, desk, _, _, row, preview, _ = await armed(engine, point=point, checks=checks)
    assert [o["key"] for o in preview["orders"]] == ["a", "b", "c"]
    assert preview["orders"][2]["summary"] is None and preview["orders"][2]["shares_now"] is None
    said = await desk.on_verdict(row["id"], "fast", finding("b"))
    assert said["fired"] and [(o["side"], o["qty"]) for o in broker.sent] == [("sell", "40")]
    assert statuses(engine, row["id"]) == {"a": "void", "b": "fired"}


async def test_an_outcome_with_no_order_still_decides_the_watch(engine):  # noqa: F811
    point, checks = three_way()
    broker, desk, _, _, row, _, _ = await armed(engine, point=point, checks=checks)
    said = await desk.on_verdict(row["id"], "fast", finding("c"))
    assert said["recorded"] and said["decided"] and said["outcome"] == "c"
    assert not said["fired"] and said["standing_id"] is None and not broker.sent
    kept = engine.store.event_watch(row["id"])
    assert (kept["status"], kept["decided"]) == ("decided", "c")
    assert statuses(engine, row["id"]) == {"a": "void", "b": "void"}
    assert engine.store.event_watch_on(kept["advisory_id"], kept["event_id"])["id"] == row["id"]


async def test_a_plan_of_one_lot_with_forty_held_buys_sixty_at_the_most(engine):  # noqa: F811

    def buy(price):
        return {"a": {"side": "buy", "type": "limit", "shares": 90, "limit_price": round(price * 1.02, 2)}}

    broker, desk, _, _, row, preview, _ = await armed(engine, orders=buy, lots=1, cap=0.5)
    # In whole lots the room is in shares, whatever the ceiling by worth would say.
    assert preview["orders"][0]["shares_now"] == 60 and "1 手" in preview["orders"][0]["note"]
    broker.working = [{"symbol": "NVDA", "side": "buy", "shares": 10, "filled": 0, "status": "new"}]
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert said["fired"] and broker.sent[0]["qty"] == "50"  # and a buy still working counts


async def test_a_buy_is_held_to_the_plans_ceiling_and_zero_shares_send_nothing(engine):  # noqa: F811
    # 40 shares held is already past the ceiling: the buy comes to nothing, and is said so before.
    broker, desk, _, _, row, preview, _ = await armed(engine, cap=0.5)
    clean = preview["orders"][0]
    assert clean["shares_now"] == 0 and "不会提交" in clean["note"]
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert not said["fired"] and said["decided"] and "上限" in said["reason"] and not broker.sent
    assert engine.store.unresolved_orders("NVDA") == []


@pytest.mark.parametrize("spoil", ["limit", "stale", "bid", "unsized"])
async def test_the_limit_is_never_raised_and_a_book_or_size_that_cannot_be_read_sends_nothing(engine, spoil):  # noqa: F811
    broker, desk, watch, _, row, _, terms = await armed(engine)
    if spoil == "limit":  # confirmed under where the offer stands when the text is read
        price = engine.research.quote("NVDA")["price"]
        desk.revoke_watch("NVDA", row["id"])
        low = {"a": terms["orders"]["a"] | {"limit_price": round(price * 0.97, 2)}}
        preview = await desk.prepare_watch(watch, **(terms | {"orders": low}), days=1)
        row = authorised(engine, desk, watch, preview)
    elif spoil == "stale":
        broker.quote_age_minutes = 5
    elif spoil == "unsized":
        broker.working = [{"symbol": "NVDA", "side": "buy", "shares": None, "status": "new"}]
    else:
        timed = broker.quotes

        async def one_sided(symbols):
            return {s: q | {"bid": None} for s, q in (await timed(symbols)).items()}

        broker.quotes = one_sided
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert not said["fired"] and not broker.sent
    assert {"limit": "追价", "unsized": "读不出股数"}.get(spoil, "双边报价") in said["reason"]
    # Used up: the same finding again sends nothing later either.
    broker.quote_age_minutes, broker.working = 0, []
    assert not (await desk.on_verdict(row["id"], "fast", finding("a")))["recorded"]
    assert not broker.sent and statuses(engine, row["id"])["a"] == "failed"


async def test_switches_hours_and_age_each_keep_it_from_going(engine):  # noqa: F811
    broker, desk, watch, _, row, _, terms = await armed(engine, fresh_seconds=20)
    old = finding("a", published_at=iso(utcnow() - timedelta(seconds=30)))
    assert "时限" in (await desk.on_verdict(row["id"], "fast", old))["reason"] and not broker.sent

    async def again():
        engine.store.execute("UPDATE event_watches SET status = 'void' WHERE status = 'decided'")
        preview = await desk.prepare_watch(watch, **terms, days=1, extended=False)
        return authorised(engine, desk, watch, preview)

    row = await again()
    broker.session = {"open": False, "next_open": None}  # after the close, and not confirmed for it
    assert "时段" in (await desk.on_verdict(row["id"], "fast", finding("a")))["reason"]
    broker.session = {"open": True, "next_open": None}

    row = await again()
    switch(engine, False)
    assert not (await desk.on_verdict(row["id"], "fast", finding("a")))["fired"]
    with pytest.raises(TradingRefused):
        await again()
    assert not broker.sent


async def test_night_is_never_an_hour_it_goes_in(engine, monkeypatch):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine)
    broker.session = {"open": False, "next_open": None}
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: True)
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert not said["fired"] and "夜盘" in said["reason"] and not broker.sent


async def test_an_unanswered_order_is_unknown_blocks_the_stock_and_is_never_resent(engine):  # noqa: F811
    broker, desk, watch, _, row, _, _ = await armed(engine)
    broker.failure = NO_ANSWER
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert said["unknown"] and not said["fired"]
    assert statuses(engine, row["id"])["a"] == "unknown" and engine.store.unresolved_orders("NVDA")
    await desk.on_verdict(row["id"], "fast", finding("a"))
    assert broker.sent == []
    with pytest.raises(TradingRefused):
        ticket = {"side": "buy", "type": "limit", "shares": 1, "limit_price": 1.0, "time_in_force": "day"}
        await desk.prepare(watch, ticket)


async def test_a_claim_is_made_once_and_a_stop_reaches_one_not_yet_written_down(engine):  # noqa: F811
    _, _, _, _, row, _, _ = await armed(engine)
    store = engine.store
    first = store.claim_event_watch(row["id"], "a", "advisor-src-x")
    assert first["status"] == "firing" and store.claim_event_watch(row["id"], "b", "advisor-src-y") is None
    assert store.void_event_watches("NVDA", reason="开关变化") == []  # decided: no longer armed
    assert store.standing_order(first["id"])["status"] == "void"  # but its unwritten claim is stopped
    # At start-up a claim with no order written down sent nothing; one whose order was pending did.
    store.execute("UPDATE standing_orders SET status = 'firing' WHERE id = ?", (first["id"],))
    assert store.orphan_firing_standing() == 1 and store.standing_order(first["id"])["status"] == "failed"
    store.execute("UPDATE standing_orders SET status = 'firing' WHERE id = ?", (first["id"],))
    order = {"symbol": "NVDA", "client_order_id": "advisor-src-x", "request": {}, "paper": True}
    assert store.open_order(order | {"account_id": "acct-paper-1"}) and store.orphan_pending_orders() == 1
    assert store.orphan_firing_standing() == 1 and store.standing_order(first["id"])["status"] == "unknown"


async def test_after_a_restart_an_order_follows_its_record_and_only_the_review_is_resumed(engine):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine)
    store = engine.store
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    order = store.standing_order(said["standing_id"])
    assert [w["id"] for w in store.event_reviews_due()] == [row["id"]]
    # The broker's answer was written to ``orders``; the power went before the standing order heard.
    store.execute("UPDATE standing_orders SET status = 'firing' WHERE id = ?", (order["id"],))
    assert store.orphan_firing_standing() == 1 and store.standing_order(order["id"])["status"] == "fired"
    # One of unknown fate stays unknown until its order is found, and is then correctable.
    store.execute("UPDATE standing_orders SET status = 'unknown' WHERE id = ?", (order["id"],))
    store.execute(
        "UPDATE orders SET status = 'unknown' WHERE client_order_id = ?", (order["client_order_id"],)
    )
    assert store.settle_watch_orders() == 0
    await desk.on_verdict(row["id"], "review", finding("b", "review"))
    assert not desk.watches("NVDA")[0]["orders"][0]["correction_available"]
    store.execute(
        "UPDATE orders SET status = 'submitted' WHERE client_order_id = ?", (order["client_order_id"],)
    )
    assert desk.watches("NVDA")[0]["orders"][0]["correction_available"] and len(broker.sent) == 1
    assert store.event_reviews_due() == []


async def test_assessment_verifies_the_original_fill_without_a_preview_or_an_order(engine):  # noqa: F811
    broker, desk, watch, _, row, _, _ = await armed(engine)
    fired = await desk.on_verdict(row["id"], "fast", finding("a"))
    await desk.on_verdict(row["id"], "review", finding("b", "review"))
    first, standing_id = broker.sent[0]["client_order_id"], fired["standing_id"]
    broker.known[first] |= {"status": "canceled", "filled": 2, "shares": 5}
    broker.shares["NVDA"] = 42.0
    before = set(desk._prepared)
    assert await desk.assess_correction("NVDA", standing_id)
    assert not await desk.assess_correction("NVDA", standing_id)
    report = desk.watches("NVDA")[0]["orders"][0]["assessment"]
    assert report["ready"] and report["held"] == 42 and report["filled"] == report["shares"] == 2
    assert report["checked_at"] and report["summary"]
    assert set(desk._prepared) == before and len(broker.sent) == 1
    # A fresh receipt is required even while the card still has its recommendation.
    broker.known[first]["id"] = "some-other-order"
    with pytest.raises(TradingRefused, match="首单回执"):
        await desk.prepare_correction(watch, standing_id)
    assert len(broker.sent) == 1


async def test_a_later_disagreement_is_only_told_and_the_correction_is_the_readers_for_what_filled(engine):  # noqa: F811
    broker, desk, watch, _, row, _, _ = await armed(engine)
    fired = await desk.on_verdict(row["id"], "fast", finding("a"))
    first, standing_id = broker.sent[0]["client_order_id"], fired["standing_id"]
    with pytest.raises(TradingRefused, match="没有给出不同"):
        await desk.prepare_correction(watch, standing_id)
    said = await desk.on_verdict(row["id"], "review", finding("b", "review"))
    assert said["disagreement"] and said["correction_available"] and said["standing_id"] == standing_id
    assert len(broker.sent) == 1  # nothing reversed

    broker.known[first] |= {"status": "accepted", "filled": 2, "shares": 5}
    with pytest.raises(TradingRefused, match="未成交"):
        await desk.prepare_correction(watch, standing_id)
    broker.known[first] |= {"status": "canceled"}
    broker.shares["NVDA"] = 42.0
    shown = await desk.prepare_correction(watch, standing_id)
    assert shown["correction"] == {"first_side": "buy", "filled": 2.0, "shares": 2}
    assert shown["confirmation"] == shown["token"]
    with pytest.raises(TradingRefused):  # the ordinary door does not take its token
        await desk.submit(watch, shown["token"])
    with pytest.raises(TradingRefused):  # nor does another order's
        await desk.submit_correction(watch, standing_id + 1, shown["token"])
    order = await desk.submit_correction(watch, standing_id, shown["token"])
    assert order["status"] == "accepted" and len(broker.sent) == 2
    assert (broker.sent[1]["side"], broker.sent[1]["qty"], broker.sent[1]["type"]) == ("sell", "2", "limit")
    with pytest.raises(TradingRefused, match="纠偏过"):
        await desk.prepare_correction(watch, standing_id)
    with pytest.raises(TradingRefused):  # an ordinary standing order is not this door's to undo
        await desk.prepare_correction(watch, 10_000)


async def test_a_sale_is_for_the_holding_it_was_confirmed_for_and_no_later_one(engine):  # noqa: F811
    broker, desk, watch, _, row, _, terms = await armed(engine)
    broker.shares = {}
    await desk._account_now("NVDA")  # the account is seen flat: that holding is over
    broker.shares = {"NVDA": 40.0}
    said = await desk.on_verdict(row["id"], "fast", finding("b"))
    assert not said["fired"] and not broker.sent
    # And none is confirmed for a holding that is not there yet.
    engine.store.execute("UPDATE event_watches SET status = 'void'")
    broker.shares = {}
    with pytest.raises(TradingRefused, match="没有持仓"):
        await desk.prepare_watch(watch, **terms, days=1)


async def test_one_text_is_waited_for_once_in_an_account(engine):  # noqa: F811
    _, desk, watch, _, row, _, terms = await armed(engine)
    engine.store.execute("UPDATE event_watches SET event_id = 'elsewhere' WHERE id = ?", (row["id"],))
    engine.store.execute("UPDATE standing_orders SET step_id = 'elsewhere' WHERE watch_id = ?", (row["id"],))
    with pytest.raises(TradingRefused, match="只等一次"):
        await desk.prepare_watch(watch, **terms, days=1)


@pytest.mark.parametrize("moved", [False, True])
async def test_what_changed_while_the_broker_looked_at_the_order_stops_it(engine, moved):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine)

    async def review(request):
        if moved:
            broker.shares["NVDA"] = 10.0  # part of the holding went while the broker was asked
        return []

    broker.review_order = review
    said = await desk.on_verdict(row["id"], "fast", finding("b"))
    assert said["fired"] is not moved and len(broker.sent) == (0 if moved else 1)


def late_filing() -> tuple[dict[str, Any], dict[str, Any]]:
    """Three outcomes, of which one - the filing is still not there - no filing can show."""
    point, _ = three_way()
    point["outcomes"][2] |= {"label": "仍未提交", "then": "观望"}
    return point, CHECKS | {"beyond": [{"outcome": "c", "why": "没有提交就没有原文可读"}]}


async def test_an_outcome_no_text_can_show_takes_no_order_and_no_finding(engine):  # noqa: F811
    point, checks = late_filing()
    broker, desk, watch, _, row, preview, terms = await armed(engine, point=point, checks=checks)
    assert [o["beyond"] for o in preview["orders"]] == [None, None, "没有提交就没有原文可读"]
    said = await desk.on_verdict(row["id"], "fast", finding("a") | {"outcome": "c"})
    heard = await desk.on_verdict(row["id"], "review", finding("a", "review") | {"outcome": "c"})
    assert not said["recorded"] and not heard["recorded"] and not broker.sent
    assert engine.store.event_watch(row["id"])["status"] == "armed"
    desk.revoke_watch("NVDA", row["id"])
    unreadable = terms["orders"] | {"c": terms["orders"]["b"]}
    with pytest.raises(TradingRefused, match="公告无法判定"):
        await desk.prepare_watch(watch, **(terms | {"orders": unreadable}), days=1)
    for bad in (
        checks | {"table": [*checks["table"], {"when": {"weakness": "yes"}, "outcome": "c"}]},  # in both
        checks | {"beyond": [{"outcome": "c", "why": " "}]},
        checks | {"beyond": [{"outcome": "z", "why": "x"}]},
        checks | {"beyond": [{"outcome": k, "why": "x"} for k in "abc"], "table": []},  # nothing left to read
        CHECKS,  # ``c`` neither reached nor named
    ):
        with pytest.raises(TradingRefused, match="核对清单"):
            await desk.prepare_watch(watch, **(terms | {"checks": bad}), days=1)


@pytest.mark.parametrize("ended", ["revoked", "expired", "void"])
async def test_once_the_watch_is_over_the_event_is_judged_as_it_was_before(engine, ended):  # noqa: F811
    point, checks = late_filing()
    broker, desk, watch, advisory, row, _, terms = await armed(engine, point=point, checks=checks)
    event, store = terms["event_id"], engine.store
    engine.settings.update({"trading": {"standing_on_model": True}})
    sale = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    door = dict(advisory_id=advisory["id"], step_id=event, branch="c", condition="仍未提交")
    # While it is armed the whole event is its own, the outcome no text can show included.
    with pytest.raises(TradingRefused, match="事件狙击"):
        await desk.prepare_standing(watch, sale, **door)
    if ended == "revoked":
        desk.revoke_watch("NVDA", row["id"])
    elif ended == "expired":
        store.execute("UPDATE event_watches SET expires_at = ? WHERE id = ?", (iso(utcnow()), row["id"]))
    else:
        await desk.on_verdict(row["id"], "fast", finding("unknown"))
    assert store.event_watch_on(advisory["id"], event) is None  # nobody else is kept from the event
    assert store.event_watch(row["id"])["status"] == ended
    preview = await desk.prepare_standing(watch, sale, **door)
    desk.authorise(watch, preview["confirmation"])
    said = await desk.fire("NVDA", advisory["id"], event, "c", True)
    assert said["fired"] and [(o["side"], o["qty"]) for o in broker.sent] == [("sell", "40")]


@pytest.mark.parametrize("change", ["none", "new", "claimed", "insert_failure"])
async def test_sign_only_replaces_conflicts_shown_and_all_or_nothing(engine, change):  # noqa: F811
    broker, desk, watch, _, row, _, terms = await armed(engine)
    store = engine.store
    desk.revoke_watch("NVDA", row["id"])
    template = store.standing_order(row["orders"][0]["id"])
    related = store.add_standing(template)
    other = store.add_standing(template | {"step_id": "t1", "branch": "due"})
    preview = await desk.prepare_watch(watch, **terms, days=1, replace_conflicts=True)
    assert [r["id"] for r in preview["replaces"]] == [related]
    assert store.standing_order(related)["status"] == "armed"
    if change == "new":
        store.add_standing(template | {"branch": "b"})
    if change == "claimed":
        assert store.claim_standing(related, "one-in-flight")
    if change == "insert_failure":
        store.execute(
            "CREATE TRIGGER reject_insert BEFORE INSERT ON event_watches "
            "BEGIN SELECT RAISE(ABORT,'test insert failure'); END"
        )
    if change == "none":
        result = desk.authorise_watch(watch, preview["confirmation"])
        assert result[0]["status"] == "armed"
        assert store.standing_order(related)["status"] == "revoked"
    else:
        with pytest.raises(TradingRefused):
            desk.authorise_watch(watch, preview["confirmation"])
        assert store.standing_order(related)["status"] == ("firing" if change == "claimed" else "armed")
        assert not store.event_watch_on(terms["advisory_id"], terms["event_id"])
    assert store.standing_order(other)["status"] == "armed" and not broker.sent


def test_draft_uses_outcome_high_for_immediate_buy_and_preserves_conditional_lines():
    from advisor.watch_draft import draft

    rows = [{"reportDate": date, "form": "10-Q"} for date in ["2026-04-26", "2026-07-26"]]
    event = {
        "what": "10-Q宽限期截止",
        "at": "2026-12-09 17:30",
        "outcomes": [
            {
                "key": "a",
                "label": "按期无雷",
                "then": "当天盘后补买",
                "price_low": 142,
                "price_high": 165,
                "acts": [{"advance": {"side": "buy", "shares": 13}}],
            },
            {"key": "b", "label": "确认重述", "acts": [], "lines": [{"price": 120}, {"price": 112}]},
            {"key": "c", "label": "仍未提交", "acts": []},
        ],
    }
    d = draft(event, rows, 128.9, {"ask": 129.1})
    assert d["spec"] == {"form": "10-Q", "period": "2026-10-25", "due": "2026-12-09"}
    assert d["orders"] == {
        "a": {"side": "buy", "type": "limit", "shares": 13, "limit_price": 165},
        "b": None,
        "c": None,
    }
    assert d["extended"] and d["notes"]


@pytest.mark.parametrize(
    ("side", "explicit_limit", "forecast", "expected"),
    [
        ("buy", None, {}, None),
        ("buy", None, {"price_high": 165}, None),
        ("buy", 135, {"price_low": 142, "price_high": 165}, 135),
        ("sell", None, {"price_low": 90, "price_high": 110}, 128.5),
    ],
)
def test_draft_buy_does_not_fall_back_to_the_quote_and_keeps_explicit_limits(
    side, explicit_limit, forecast, expected
):
    from advisor.watch_draft import draft

    qty = "shares" if side == "buy" else "sell_pct"
    event = {
        "source": {"kind": "sec_filing", "form": "10-Q", "period": "2026-10-25", "due": "2026-12-09"},
        "outcomes": [
            {
                "key": "a",
                "label": "已补交",
                **forecast,
                "acts": [{"advance": {"side": side, qty: 13, "limit_price": explicit_limit}}],
            }
        ],
    }
    d = draft(event, [], 128.9, {"ask": 129.1, "bid": 128.5})
    assert d["orders"]["a"] == {"side": side, qty: 13, "type": "limit", "limit_price": expected}


async def test_draft_reads_period_of_delayed_report_not_the_notice_date():
    from advisor.watch_draft import draft, filing_rows

    event = {"what": "10-Q宽限期截止", "at": "2026-12-09 17:30", "outcomes": []}

    class Source:
        async def event_rows(self, cik):
            return [{"form": "NT 10-Q", "filingDate": "2026-12-04", "reportDate": "2026-12-04"}]

        async def primary_document(self, cik, row):
            return b"<html><body><b>For Period Ended:</b> October 25, 2026</body></html>"

    rows = await filing_rows(Source(), "1045810", event)
    assert draft(event, rows, None)["spec"]["period"] == "2026-10-25"
    assert draft(event, await Source().event_rows("1045810"), None)["spec"]["period"] == ""


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("journal", ["current", "missing", "legacy_firing"])
async def test_interrupted_disclosure_restores_only_the_signed_outcome_once(engine, manual, journal):  # noqa: F811
    broker, desk, _, advisory, watch, _, _ = await armed(engine)
    response = await desk.on_verdict(watch["id"], "fast", finding("a"))
    assert response["fired"]
    event = watch["event_id"]
    if journal != "current":
        engine.store.end_event_handoff(watch["id"])
    if journal == "legacy_firing":
        engine.store.execute(
            "UPDATE standing_orders SET notice=NULL,status='firing' WHERE id=?", (response["standing_id"],)
        )
    bundles = Bundles(engine, None, None)
    if manual:
        engine.planner.resolve("NVDA", event, "b")
    for _ in range(2):
        engine.store.orphan_firing_standing()
        await bundles.reconcile()
        assert not engine.store.pending_event_handoffs()
        state = engine.store.plan_states(advisory["id"])[event]
        assert state["verdict"]["answer"] == ("b" if manual else "a")
        assert statuses(engine, watch["id"]) == {"a": "fired", "b": "void"}
        assert len(broker.sent) == 1
        assert len([alert for alert in engine.store.alerts() if alert["level"] == "urgent"]) == 1


@pytest.mark.parametrize("snapshot", [False, True])
async def test_interrupted_filing_releases_only_a_provably_unsent_claim(engine, snapshot):  # noqa: F811
    broker, _, _, advice, watch, _, _ = await armed(engine)
    store, wid = engine.store, watch["id"]
    assert store.record_event_verdict(wid, "fast", finding("a")) == "recorded"
    claim = store.claim_event_watch(wid, "a", "advisor-src-fixture")
    if snapshot:  # The recovery copy cannot prove what happened after it was cut.
        store.execute("UPDATE standing_orders SET notice=NULL WHERE id=?", (claim["id"],))
    for _ in range(2):
        store.orphan_firing_standing()
        await Bundles(engine, None, None).reconcile()
        assert store.standing_order(claim["id"])["status"] == ("unknown" if snapshot else "failed")
        assert bool(store.event_watch_on(advice["id"], watch["event_id"])) == snapshot
        assert bool(store.pending_event_handoffs()) == snapshot
        assert store.event_watch(wid)["status"] == ("decided" if snapshot else "void")
        assert watch["event_id"] not in store.plan_states(advice["id"])
        assert len([alert for alert in store.alerts() if alert["level"] == "urgent"]) == 1
        assert not broker.sent


async def test_a_withdrawn_result_remains_manual_even_with_an_open_preview(engine):  # noqa: F811
    broker, desk, stock, _, watch, _, terms = await armed(engine)
    desk.revoke_watch("NVDA", watch["id"])
    preview = await desk.prepare_watch(stock, **terms, days=1)
    for out in ("b", None):
        engine.planner.resolve("NVDA", terms["event_id"], out)
    with pytest.raises(TradingRefused, match="手动确认"):
        desk.authorise_watch(stock, preview["confirmation"])
    with pytest.raises(TradingRefused, match="手动确认"):
        await desk.prepare_watch(stock, **terms, days=1)
    assert not broker.sent and not engine.store.event_watch_on(terms["advisory_id"], terms["event_id"])


@pytest.mark.parametrize("intervene", ["account", "new_authorization", "withdrawn", "changed_doc"])
async def test_old_claim_cannot_override_new_terms_or_an_explicit_withdrawal(engine, intervene):  # noqa: F811
    broker, desk, _, advice, watch, _, terms = await armed(engine)
    result = await desk.on_verdict(watch["id"], "fast", finding("a"))
    store = engine.store
    store.end_event_handoff(watch["id"])
    store.orphan_firing_standing()
    (pending,) = store.pending_event_handoffs()
    assert pending["recovered"]
    if intervene == "account":
        engine.research.account["id"] = "another-test-account"
    elif intervene == "new_authorization":
        store.execute(
            "UPDATE standing_orders SET status='armed',watch_id=NULL,step_id='b1' "
            "WHERE watch_id=? AND branch='b'",
            (watch["id"],),
        )
    elif intervene == "withdrawn":
        engine.planner.resolve("NVDA", terms["event_id"], "b")
        engine.planner.resolve("NVDA", terms["event_id"], None)
    else:
        store.execute("UPDATE event_watches SET sha256='changed' WHERE id=?", (watch["id"],))
    await Bundles(engine, None, None).reconcile()
    state = store.plan_states(advice["id"]).get(terms["event_id"], {})
    assert state.get("status", "waiting") == "waiting"
    assert bool((state.get("verdict") or {}).get("held")) == (intervene == "withdrawn")
    assert store.standing_order(result["standing_id"])["status"] == "fired"
    assert len(broker.sent) == 1 and not broker.cancelled


@pytest.mark.parametrize(
    "review, sent, why",
    [
        ({"outcome": "b"}, 1, ""),
        ({"outcome": "a"}, 0, "走向不同"),
        ({"outcome": "unknown"}, 0, "没能确认"),
        ({"outcome": "unknown", "reason": "review: TimeoutError"}, 0, "75 秒内没有完成"),
        ({"outcome": "unknown", "reason": "review: LLMError"}, 0, "复核出错"),
        (None, 0, "没有收到独立复核"),
    ],
)
async def test_a_report_signed_to_wait_goes_only_where_both_readings_agree(engine, review, sent, why):  # noqa: F811
    """Invariant 1: what the reader signed is an order on two readings, and nothing less sends it."""
    broker, desk, _, _, row, preview, _ = await armed(engine, wait_review=True)
    assert preview["watch"]["wait_review"] and row["wait_review"]
    assert any("一致后再提交" in line for line in preview["cautions"])
    assert any("90 秒" in line and "180 秒" in line for line in preview["cautions"])
    if review:
        said = await desk.on_verdict(
            row["id"], "review", finding(review["outcome"], "review", reason=review.get("reason", ""))
        )
        assert said["recorded"] and not broker.sent  # a review alone never sends
    said = await desk.on_verdict(row["id"], "fast", finding("b"))
    assert said["fired"] == bool(sent) and len(broker.sent) == sent
    if sent:
        assert not any("反向" in note for note in said["notes"])
        return
    kept = engine.store.event_watch(row["id"])
    assert why in said["reason"] and kept["status"] == "void" and why in kept["detail"]
    # The review coming in afterwards, in agreement, does not bring the order back.
    await desk.on_verdict(row["id"], "review", finding("b", "review"))
    await desk.on_verdict(row["id"], "fast", finding("b"))
    assert not broker.sent and set(statuses(engine, row["id"]).values()) == {"void"}


async def test_waiting_is_off_unless_signed_and_older_watches_keep_the_quick_reading(engine):  # noqa: F811
    broker, desk, watch, _, row, preview, terms = await armed(engine)
    assert preview["watch"]["wait_review"] is False and row["wait_review"] is False
    # What was on file before the choice existed reads the same: the column's own default.
    column = next(
        c for c in engine.store.query("PRAGMA table_info(event_watches)") if c["name"] == "wait_review"
    )
    assert column["dflt_value"] == "0" and column["notnull"]
    said = await desk.on_verdict(row["id"], "fast", finding("a"))
    assert said["fired"] and len(broker.sent) == 1
    # A current disclosure already needs both readings: there is nothing to choose, and no way to sign it.
    with pytest.raises(TradingRefused, match="本来就要"):
        await desk.prepare_watch(
            watch,
            **terms
            | {
                "source": "sec_event",
                "spec": {"cik": CIK, "form": "8-K", "period": "", "due": iso(utcnow())[:10]},
            },
            days=1,
            wait_review=True,
        )


def opened_by_the_release_before(path) -> bool:
    """Whether the release that knew nothing of ``wait_review`` would open this file: its own rule."""
    with closing(sqlite3.connect(path)) as db:
        return 0 <= db.execute("PRAGMA user_version").fetchone()[0] <= 1


async def test_a_release_that_would_not_wait_cannot_open_the_file(engine, tmp_path):  # noqa: F811
    """Invariant 1: a release that ignores the term would send on the quick reading alone, so signing
    the first such order is what shuts it out. Whoever never signed one can still go back."""
    store = engine.store
    path = store.query("PRAGMA database_list")[0]["file"]
    _, desk, watch, _, row, _, terms = await armed(engine)
    assert store.schema_version() == 1 and opened_by_the_release_before(path)
    desk.revoke_watch("NVDA", row["id"])

    preview = await desk.prepare_watch(watch, **terms, days=1, wait_review=True)
    store.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON standing_orders BEGIN SELECT RAISE(ABORT, 'broken'); END"
    )
    with pytest.raises(TradingRefused):
        desk.authorise_watch(watch, preview["confirmation"])
    # The order did not go on file, and so neither did the mark.
    assert store.schema_version() == 1 and opened_by_the_release_before(path)
    assert not store.scalar("SELECT count(*) FROM event_watches WHERE wait_review = 1")
    store.execute("DROP TRIGGER broken")
    preview = await desk.prepare_watch(watch, **terms, days=1, wait_review=True)
    signed = authorised(engine, desk, watch, preview)
    assert store.schema_version() == 2 and not opened_by_the_release_before(path)

    vault, recovery = tmp_path / "vault", tmp_path / "recovery"
    for folder in (vault, recovery):
        folder.mkdir(mode=0o700)
    report = backup.create(Path(path), vault, True)
    assert report["schema_version"] == 2
    assert backup.restore(vault / report["snapshot"], recovery) == report
    with closing(Store(recovery / "recovered.sqlite3")) as copy:
        assert copy.schema_version() == 2 and not copy.event_watches("NVDA")
    # Taking the order back does not take the mark off, and neither does opening the file again.
    desk.revoke_watch("NVDA", signed["id"])
    with closing(Store(path)) as again:
        assert again.schema_version() == 2


@pytest.mark.parametrize("upgraded", [False, True])
async def test_whether_an_order_waits_cannot_be_rewritten_once_signed(engine, upgraded):  # noqa: F811
    store = engine.store
    path = store.query("PRAGMA database_list")[0]["file"]
    _, _, _, _, row, _, _ = await armed(engine, wait_review=not upgraded)
    if upgraded:  # a file from before the column
        store.execute("DROP TRIGGER IF EXISTS event_watches_wait_stands")
        store.execute("ALTER TABLE event_watches DROP COLUMN wait_review")
    with closing(Store(path)) as again:
        with pytest.raises(sqlite3.IntegrityError, match="signed"):
            again.execute("UPDATE event_watches SET wait_review = 1 - wait_review WHERE id = ?", (row["id"],))
        again.execute("UPDATE event_watches SET detail = 'x' WHERE id = ?", (row["id"],))
        assert again.event_watch(row["id"])["wait_review"] is not upgraded


async def test_a_file_already_holding_such_an_order_is_marked_when_opened(engine):  # noqa: F811
    path = engine.store.query("PRAGMA database_list")[0]["file"]
    await armed(engine, wait_review=True)
    engine.store.execute("PRAGMA user_version = 1")
    with closing(Store(path)) as again:
        assert again.schema_version() == 2


async def test_the_reader_takes_it_back_while_the_review_is_read(engine):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine, wait_review=True)
    desk.revoke_watch("NVDA", row["id"])
    for stage in ("review", "fast"):
        assert not (await desk.on_verdict(row["id"], stage, finding("a", stage)))["fired"]
    assert not broker.sent and set(statuses(engine, row["id"]).values()) == {"revoked"}


@pytest.mark.parametrize("change", ["revoke", "account", "plan", "quote", "switch", "late"])
async def test_everything_is_checked_again_after_the_wait(engine, change):  # noqa: F811
    """Both readings agree, and what was true when the wait began no longer is: nothing goes."""
    broker, desk, _, advisory, row, _, _ = await armed(engine, wait_review=True)
    await desk.on_verdict(row["id"], "review", finding("a", "review"))
    fast = finding("a")
    if change == "revoke":
        desk.revoke_watch("NVDA", row["id"])
    elif change == "account":
        engine.research.account = engine.research.account | {"id": "another"}
    elif change == "plan":
        engine.store.add_advisory(
            {k: advisory[k] for k in advisory if k != "id"} | {"context": {}, "news_ids": []}
        )
    elif change == "quote":
        broker.quote_age_minutes = 5
    elif change == "switch":
        switch(engine, False)
    else:
        engine.store.execute(
            "UPDATE event_watches SET published_at = ? WHERE id = ?",
            (iso(utcnow() - timedelta(seconds=400)), row["id"]),
        )
    said = await desk.on_verdict(row["id"], "fast", fast)
    assert not said["fired"] and not broker.sent
    assert "armed" not in statuses(engine, row["id"]).values()


async def test_a_restart_between_the_two_readings_sends_nothing_and_says_so(engine, monkeypatch):  # noqa: F811
    broker, desk, _, _, row, _, _ = await armed(engine, wait_review=True)
    store = engine.store
    assert store.claim_event_attempts([row["id"]], ACCESSION)
    assert not store.claim_event_attempts([row["id"]], ACCESSION)  # the same text is never begun again
    await desk.on_verdict(row["id"], "review", finding("a", "review"))
    engine.event_watcher = object()  # only its being there matters: nothing is read again
    await engine._recover_reviews()
    kept = store.event_watch(row["id"])
    assert kept["status"] == "void" and "重启" in kept["detail"]
    assert set(statuses(engine, row["id"]).values()) == {"void"}
    told = [a for a in store.alerts(limit=5) if "重启" in a["body"]]
    assert len(told) == 1 and told[0]["level"] == "urgent"
    assert not (await desk.on_verdict(row["id"], "fast", finding("a")))["fired"] and not broker.sent
    await engine._recover_reviews()
    assert len([a for a in store.alerts(limit=5) if "重启" in a["body"]]) == 1
    engine.event_watcher = None
