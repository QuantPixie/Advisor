"""A plan's sales while the account holds none of the stock.

Known to hold nothing - by a reading of the account that succeeded - a stop, a target and a sale an
outcome calls for are nothing to do: they leave the view and every list of what waits, come due at
no hour, and report nothing to the desk. The stop still ends the buying. What is real about such a
line (an order at the broker, one confirmed in advance) is listed apart, and an account that could
not be read is never taken to be flat.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
import test_service
from test_service import Broker, a_live_plan, asking, confirmed_for, priced

from advisor.engine import Engine
from advisor.util import MARKET_TZ, utcnow

engine = test_service.engine  # the service suite's engine: the simulator and a stand-in model
session_open = test_service.session_open


def states(engine: Engine, advisory: dict) -> dict[str, str]:
    return {step: row["status"] for step, row in engine.store.plan_states(advisory["id"]).items()}


def titles(engine: Engine) -> list[str]:
    return [alert["title"] for alert in engine.store.alerts(limit=30)]


async def sold_out(engine: Engine, broker: Broker) -> dict[str, Any]:
    """The reader sold everything at their broker; the account is read again. Returns the plan."""
    broker.shares = {}
    await engine.research.refresh_portfolio()
    return (await engine.stock("NVDA"))["plan"]


async def test_flat_the_plan_shows_no_sale_and_the_stop_only_ends_the_buying(engine: Engine, session_open):
    broker, _, _, advisory = await a_live_plan(engine, holding=False)
    written = advisory["analysis"]["plan"]
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["holding"] == "flat"
    assert plan["stop"] is None and plan["targets"] == [] and plan["sells"] == []
    assert plan["unheld"] == [] and plan["unheld_orders"] == []
    line = plan["invalidation"]
    assert (line["id"], line["price"], line["crossed"]) == ("s1", written["stop"]["price"], False)
    # What the shares would lose there once every tranche is bought: said before the first purchase.
    bought = [entry for entry in plan["entries"] if entry["shares"]]
    shares = sum(entry["shares"] for entry in bought)
    paid = sum(entry["shares"] * entry["price"] for entry in bought)
    projected = line["projected"]
    assert projected["shares"] == shares > 0
    assert (
        projected["loss"] == pytest.approx(shares * line["price"] - paid, abs=0.02) and projected["loss"] < 0
    )
    equity = plan["budget"]["equity"]
    assert projected["loss_pct_of_equity"] == pytest.approx(projected["loss"] / equity * 100, abs=0.01)
    assert {row["kind"] for row in engine.planner.pending()} <= {"buy"}
    # Holding nothing, only the buying is waited for.
    assert [row["kind"] for row in plan["brief"]["watching"]] == ["buy"] * len(plan["entries"])
    assert plan["brief"]["stop"] is None
    assert not any("止损" in said or "止盈" in said for said in engine.planner.briefing())

    # Its price comes: no sale is due, nobody is told to sell, and the plan buys nothing more.
    priced(engine, line["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    await engine.planner.watch(["NVDA"])  # however often it is looked at: said once
    assert broker.sent == [] and "due" not in states(engine, advisory).values()
    assert not any("止损位" in title for title in titles(engine))
    assert sum("计划不再买入" in title for title in titles(engine)) == 1
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["invalidation"]["crossed"] and all(entry["stopped"] for entry in plan["entries"])
    assert engine.planner.pending() == []
    # Back over the line and at a tranche's price: the buying stays ended.
    priced(engine, plan["entries"][0]["price"] - 0.01)
    await engine.planner.watch(["NVDA"])
    assert "due" not in states(engine, advisory).values()


async def test_sold_out_the_orders_confirmed_for_the_sales_are_listed_apart_and_nothing_is_sent(
    engine: Engine, session_open
):
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    plan = (await engine.stock("NVDA"))["plan"]
    stop, target = plan["stop"], plan["targets"][0]
    assert plan["holding"] == "held" and plan["unheld"] == [] and plan["invalidation"] is None
    await confirmed_for(engine, desk, watch, stop)
    await confirmed_for(engine, desk, watch, target)

    plan = await sold_out(engine, broker)
    assert plan["holding"] == "flat" and plan["stop"] is None and plan["targets"] == []
    listed = {row["step"]: row for row in plan["unheld"]}
    assert set(listed) == {stop["id"], target["id"]}
    assert listed[stop["id"]]["kind"] == "stop" and not listed[stop["id"]]["unresolved"]
    # On file still, or taken out of service because the position was closed: the store's to say,
    # in a word of its own and not in the sentence beside it. Either way it is shown, not dropped.
    for row in (order for line in plan["unheld"] for order in line["standing"]):
        assert (row["status"], row["exit_reason"]) == ("void", "position_closed")
    loose = (await engine.overview())["unattended"]
    assert all(
        "买入" in said for row in loose for said in (*row["rest"], *row["confirm"])
    )  # no sale among them

    # Under the stop, and over the target: neither sale comes due and nothing is reported to the desk.
    before = len(engine.store.alerts(limit=50))
    for price in (stop["price"] - 0.5, target["price"] + 0.5):
        priced(engine, price)
        await engine.planner.watch(["NVDA"])
    assert broker.sent == []
    assert not {"s1", "t1"} & {step for step, status in states(engine, advisory).items() if status == "due"}
    said = engine.store.alerts(limit=50)[: len(engine.store.alerts(limit=50)) - before]
    assert not any("止损位" in alert["title"] or "涨到" in alert["title"] for alert in said)
    assert not any("没有提交" in alert["body"] for alert in said)


async def test_never_held_a_sale_confirmed_for_the_entry_to_come_waits_for_shares(
    engine: Engine, session_open
):
    """Confirmed before the first share is bought, for the position to come: with nothing held its
    price coming sends nothing and uses nothing up; once shares are held the line is a stop."""
    broker, desk, watch, advisory = await a_live_plan(engine, holding=False)
    engine.settings.update({"trading": {"standing": True}})
    stop = advisory["analysis"]["plan"]["stop"]
    ticket = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    terms = engine.planner.standing_terms("NVDA", "s1", "due")
    prepared = await desk.prepare_standing(watch, ticket, step_id="s1", branch="due", **terms)
    desk.authorise(watch, prepared["confirmation"])
    plan = (await engine.stock("NVDA"))["plan"]
    (line,) = plan["unheld"]
    assert plan["stop"] is None and (line["step"], line["standing"][0]["status"]) == ("s1", "armed")

    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert broker.sent == [] and states(engine, advisory).get("s1") == "waiting"
    assert [row["status"] for row in engine.store.standing("NVDA")] == ["armed"]
    assert not any("止损位" in title for title in titles(engine))
    assert not any("没有提交" in alert["body"] for alert in engine.store.alerts(limit=30))

    # Shares are held: the very same line is a stop, and the order confirmed for it goes.
    broker.shares = {"NVDA": 12.0}
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["holding"] == "held" and plan["stop"]["price"] == stop["price"] and plan["unheld"] == []
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["qty"]) == ("sell", "12")


async def test_flat_orders_at_the_broker_are_listed_and_never_hidden(engine: Engine):
    broker, _, _, advisory = await a_live_plan(engine, holding=False)
    stop = advisory["analysis"]["plan"]["stop"]["price"]
    attached = {"id": "o1", "symbol": "NVDA", "side": "buy", "type": "limit", "limit_price": 100.0}
    attached |= {"legs": [{"side": "sell", "type": "stop", "stop_price": stop}]}
    stray = {"id": "o2", "symbol": "NVDA", "side": "sell", "type": "limit", "limit_price": 999.0, "legs": []}
    broker.working = [attached, stray]
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["stop"] is None
    (line,) = plan["unheld"]
    assert (line["step"], line["kind"], line["price"]) == ("s1", "stop", stop)
    assert [order["id"] for order in line["orders"]] == ["o1"] and line["standing"] == []
    assert [order["id"] for order in plan["unheld_orders"]] == ["o2"]


async def test_an_account_that_was_not_read_is_never_taken_to_be_flat(engine: Engine, session_open):
    broker, desk, watch, _ = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    stop = (await engine.stock("NVDA"))["plan"]["stop"]
    await confirmed_for(engine, desk, watch, stop)
    # The last reading failed: the picture kept is an older one, whatever it shows.
    kept = engine.research.holdings.pop("NVDA")
    engine.research.errors["account"] = "alpaca: 503"
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["holding"] == "unknown" and plan["stop"]["price"] == stop["price"]
    engine.research.holdings["NVDA"] = kept  # nor is it taken to be held on the shares an older one listed
    assert (await engine.stock("NVDA"))["plan"]["holding"] == "unknown"
    assert plan["unheld"] == [] and plan["invalidation"] is None
    # The stop is judged as ever, and the desk decides from its own reading of the account.
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    (sent,) = broker.sent
    assert (sent["side"], sent["qty"]) == ("sell", "40")


async def test_shares_that_cannot_be_sold_now_are_a_holding_all_the_same(engine: Engine):
    broker, *_ = await a_live_plan(engine)
    broker.available = {"NVDA": 0.0}
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["holding"] == "held" and plan["stop"]["price"] and plan["targets"]
    assert plan["stop"]["action"]["shares"] == 0 and plan["stop"]["held"] == 40
    assert plan["unheld"] == [] and plan["invalidation"] is None


async def test_flat_an_outcome_is_recorded_and_the_sale_it_calls_for_is_not_asked_or_sent(
    engine: Engine, monkeypatch
):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "官方是否确认违规？", "先卖一半", "继续持有", id="e1")
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认，先降一半"}
    broker, desk, watch, advisory = await a_live_plan(
        engine, holding=False, checkpoints=[hearing], exits=[sale | {"after": ["e1.a"], "until": []}]
    )
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    terms = engine.planner.standing_terms("NVDA", "c1", "a")
    prepared = await desk.prepare_standing(watch, half, step_id="c1", branch="a", **terms)
    desk.authorise(watch, prepared["confirmation"])
    plan = (await engine.stock("NVDA"))["plan"]
    # Awaited still: the sale confirmed for the outcome is listed under its event, apart.
    (waiting,) = plan["unheld"]
    assert (waiting["step"], waiting["kind"]) == ("c1", "checkpoint")
    assert [(row["branch"], row["status"]) for row in waiting["standing"]] == [("a", "armed")]

    engine.llm.verdict = {
        "checks": [{"key": "a", "holds": "yes"}],
        "answer": "a",
        "reasoning": "官方公告确认了违规。",
        "rethink": False,
    }
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    # The fact is on record and the plan moved on; the sale was not sent, and is no step to deal with.
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["graph"]["happened"] == ["c1.a"] and plan["sells"] == []
    assert broker.sent == []
    (standing,) = engine.store.standing("NVDA")
    assert standing["status"] == "void" and "没有持股可卖" in standing["detail"]
    assert states(engine, advisory)["r1"] == "skipped"
    assert not any(row["kind"] == "sell" for row in engine.planner.pending())
    told = next(alert for alert in engine.store.alerts(limit=10) if "听证" in alert["title"])
    assert told["level"] == "urgent" and "预授权的卖单没有提交" in told["body"]
    assert "现在就该处理" not in told["body"] and "已跳过：卖出持仓的 50%" in told["body"]


async def test_short_the_stock_no_sale_of_the_plan_applies_and_the_view_says_what_is_owed(engine: Engine):
    broker, *_ = await a_live_plan(engine)
    broker.shares = {"NVDA": -15.0}
    await engine.research.refresh_portfolio()
    plan = (await engine.stock("NVDA"))["plan"]
    assert (plan["holding"], plan["short_shares"]) == ("flat", 15.0)
    assert plan["stop"] is None and plan["targets"] == []


async def test_an_order_the_desk_finds_void_for_a_closed_position_leaves_the_line_waiting(
    engine: Engine, session_open
):
    """Between the planner's picture and the desk's the holding was sold: the desk says so in a
    word of its own, and the planner makes nothing of what it had read - no step due, no word of
    a stop triggered, no new analysis."""
    _, _, _, advisory = await a_live_plan(engine)
    stop = advisory["analysis"]["plan"]["stop"]
    asked: list[tuple] = []

    async def stood_down(*report: Any, **hours: Any) -> dict[str, Any]:
        asked.append(report)
        return {"fired": False, "unknown": False, "summary": "", "reason": "旧仓位已清"} | {
            "exit_reason": "position_closed"
        }

    engine.planner.execute = stood_down
    queued = len(engine._queue)
    priced(engine, stop["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert [report[2:4] for report in asked] == [("s1", "due")]
    assert states(engine, advisory).get("s1") == "waiting"
    assert not any("止损位" in title for title in titles(engine)) and len(engine._queue) == queued
