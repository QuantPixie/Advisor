"""How a step of a plan is carried out is the reader's choice: in shares, or with its counterpart in
options. These tests name the rules that follow from that: when a choice is asked, what it takes
out of service, that a tranche is bought one way and no other, what stands for a step once an
option order was sent for it, that several orders may be confirmed in advance together - each
checked as one alone is - and that a new plan inherits a choice only while it still puts the same
question. The stand-ins (the broker that trades options, the plan, the clock) are the service
suite's own.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import httpx
import pytest
import test_service
from test_service import NO_OPTIONS, an_options_plan, option_held, planned, priced, resting

from advisor import uses
from advisor.analytics import overlays
from advisor.analytics import plan as plan_rules
from advisor.api import create_app
from advisor.engine import Engine
from advisor.trading import MAX_STANDING, TradingRefused
from advisor.util import iso, market_day, utcnow

# The service suite's own fixtures: the engine on the simulator with a stand-in model, a session under way.
engine, session_open = test_service.engine, test_service.session_open

SELL_PUTS = NO_OPTIONS | {"sell_puts": True, "why": "卖出看跌来等，先收权利金。"}


async def a_plan_to_wait_with_puts(engine: Engine, monkeypatch, lots: int = 3) -> Any:
    """A plan for NVDA whose analyst would sell puts at the tranches, on an account that holds no
    shares yet and may trade options, sized by the reader to whole lots so that a contract fits a
    tranche; and the plan as the page is given it."""
    broker, desk, watch, advisory, at = await an_options_plan(engine, monkeypatch, SELL_PUTS)
    broker.shares["NVDA"] = 0.0
    await engine.research.refresh_portfolio()
    if lots:
        engine.planner.set_multiplier(watch, advisory["id"], 1, lots)
    return broker, desk, watch, advisory, at


async def shown(engine: Engine) -> dict[str, Any]:
    return (await engine.stock("NVDA"))["plan"]


def play_for(plan: dict[str, Any], step: str, kind: str = "cash_secured_put") -> dict[str, Any]:
    return next(play for play in plan["overlays"]["plays"] if (play["step"], play["kind"]) == (step, kind))


def ticket_of(play: dict[str, Any]) -> dict[str, Any]:
    """A play as the page sends it to be checked: its legs, how many, and the price the card gives."""
    legs = [{"contract": leg["contract"], "side": leg["action"], "intent": "open"} for leg in play["legs"]]
    each = abs(round(play["cash"] / (play["contracts"] * 100), 2))
    return {"legs": legs, "contracts": play["contracts"], "limit_price": each}


def quoted(broker: Any, play: dict[str, Any]) -> None:
    """The broker quotes the contracts of a play as the chain listed them."""
    for leg in play["legs"]:
        broker.books[leg["contract"]] = {"bid": leg["bid"], "ask": leg["ask"]}


async def in_shares_in_advance(
    engine: Engine, desk: Any, watch: dict, step: dict[str, Any]
) -> dict[str, Any]:
    """Confirm in advance the order in shares the plan proposes for a line; returns what was shown."""
    terms = engine.planner.standing_terms("NVDA", step["id"], "due")
    ticket = {key: value for key, value in step["advance"].items() if key != "extended_pct"}
    prepared = await desk.prepare_standing(watch, ticket, step_id=step["id"], branch="due", **terms)
    desk.authorise(watch, prepared["confirmation"])
    return prepared


def armed(engine: Engine) -> dict[str, str]:
    return {
        row["step_id"]: row["branch"] for row in engine.store.standing("NVDA") if row["status"] == "armed"
    }


# --- the rules ---------------------------------------------------------------------------------


def test_a_choice_of_way_is_inherited_only_while_the_new_plan_puts_the_same_question():
    """Invariant 12: how a step is carried out is the reader's choice, kept with the plan, and a new
    plan inherits it by rule alone. It is for a step, so the step has to be there again - the same
    kind at the same price. Chosen shares over a use of options, it holds while the new plan advises
    no use that was not on the table then; chosen a use, while the new plan still advises that use.
    Anything else is asked again, with the reason in the reader's words."""

    def plan(options: dict[str, Any], prices: tuple[float, ...] = (98.0, 94.0)) -> dict[str, Any]:
        entries = [
            {"id": f"b{n}", "price": price, "weight_pct": 50, "why": ""} for n, price in enumerate(prices, 1)
        ]
        target = {"id": "t1", "price": 120.0, "sell_pct": 50, "basis": "touch", "why": ""}
        stop = {"id": "s1", "price": 85.0, "basis": "touch", "why": ""}
        said = NO_OPTIONS | options
        return {
            "entries": entries,
            "stop": stop,
            "targets": [target],
            "checkpoints": [],
            "later": {},
            "options": said,
        }

    earlier = plan({"sell_puts": True})
    ways = {
        "b1": {"way": "cash_secured_put", "over": ["cash_secured_put"]},
        "b2": {"way": "stock", "over": ["cash_secured_put"]},
        "position": {"way": "stock", "over": []},
    }
    # The same plan again: every choice goes on, each under the step it was made for.
    kept, dropped = plan_rules.ways_kept(earlier, plan({"sell_puts": True}), ways)
    assert (kept, dropped) == (ways, [])
    # The tranches moved: a choice follows its step by kind and price, to the new plan's id, or ends with it.
    kept, dropped = plan_rules.ways_kept(earlier, plan({"sell_puts": True}, (99.0, 98.0)), ways)
    assert kept == {"b2": ways["b1"], "position": ways["position"]}
    assert [(row["way"], row["why"]) for row in dropped] == [("stock", "新计划里没有这一步")]
    # The analyst no longer advises selling puts: the use chosen is asked again; the shares chosen stay.
    kept, dropped = plan_rules.ways_kept(earlier, plan({}), ways)
    assert kept == {"b2": ways["b2"], "position": ways["position"]}
    assert [(row["way"], row["why"]) for row in dropped] == [
        ("cash_secured_put", "新计划不再建议“现金担保看跌”这种期权做法")
    ]
    assert "98" in dropped[0]["step"]
    # A use that was not on the table when shares were chosen is a new question: asked, not assumed.
    kept, dropped = plan_rules.ways_kept(
        earlier, plan({"sell_puts": True, "buy_calls": True, "protection": "put"}), ways
    )
    assert kept == {"b1": ways["b1"]}
    assert {row["why"] for row in dropped} == {
        "新计划建议了一种你上次没有比较过的期权做法：买入看涨",
        "新计划建议了一种你上次没有比较过的期权做法：保护性看跌",
    }

    # What may be chosen at all: shares, or a use that is that kind of step's counterpart.
    table = plan_rules.table(earlier)
    assert plan_rules.way_problem(table, "b1", "cash_secured_put") == ""
    assert (
        plan_rules.way_problem(table, "t1", "covered_call")
        == plan_rules.way_problem(table, "position", "collar")
        == ""
    )
    assert plan_rules.way_problem(table, "t1", "cash_secured_put") == "这一步不能用这种期权做法"
    assert plan_rules.way_problem(table, "s1", "stock") == plan_rules.way_problem(table, "b9", "stock") != ""
    assert plan_rules.way_of(ways, "b1") == plan_rules.in_options(ways, "b1") == "cash_secured_put"
    assert (plan_rules.way_of(ways, "b2"), plan_rules.in_options(ways, "b2")) == ("stock", None)
    assert plan_rules.way_of(ways, "t1") is plan_rules.in_options(None, "t1") is None
    # The analyst is shown the choice with the step it was made for, and with the holding.
    outline = plan_rules.outline(
        earlier | {"summary": "", "change": ""}, ways=ways | {"position": {"way": "collar"}}
    )
    assert [step.get("reader_way") for step in outline["steps"]] == ["cash_secured_put", "stock", None, None]
    assert outline["reader_protection"] == "collar"


def test_an_advised_use_that_cannot_be_offered_says_why_with_the_figures():
    """Invariant 20: advice never points at something the card does not show. Where the analyst
    advised a use the card cannot offer, the reader is told what one contract would take - a hundred
    shares, at what price, how much of the account - beside what the step is planned at, and whether
    whole lots would mend it (``fits``) or the account cannot carry a contract at all. And a use
    whose order would be past the reader's own ceiling for one order is barred, as the desk would
    refuse it."""
    plan = {
        "entries": [{"id": "b2", "price": 330.0, "shares": 3, "status": "waiting"}],
        "targets": [{"id": "t1", "price": 360.0, "shares": 2, "status": "waiting"}],
        "budget": {"to_buy": 2640.0, "held_shares": 0},
    }
    asked = {"listed": True, "spot": 344.86, "position": None, "plan": plan, "max_order_pct": 25.0}
    small = {"equity": 20_000.0, "options_level": 2, "options_buying_power": 20_000.0}
    (row,) = overlays.short_of(["cash_secured_put"], [], account=small, **asked)
    assert (row["step"], row["fits"], row["planned"], row["takes"]) == ("b2", False, 3, 33_000.0)
    assert "要按 330 买入 100 股，约 33,000 美元，相当于账户净值的 165%；计划这一批是 3 股。" in row["why"]
    assert row["why"].endswith("账户的期权购买力现在是 20,000 美元，担保不了一张。")
    # An account that could carry the contract: a matter of size, which is the reader's to mend.
    large = {"equity": 400_000.0, "options_level": 2, "options_buying_power": 200_000.0}
    (row,) = overlays.short_of(["cash_secured_put"], [], account=large, **asked)
    assert row["fits"] and row["why"].endswith("把仓位凑成整手之后，这种做法才用得上。")
    # Buying power enough, but one order of that size is past the reader's ceiling for one order.
    capped = {"equity": 100_000.0, "options_level": 2, "options_buying_power": 100_000.0}
    (row,) = overlays.short_of(["cash_secured_put"], [], account=capped, **asked)
    assert not row["fits"] and "超过了单笔上限（账户净值的 25%）" in row["why"]
    # The other uses, each by what it lacks.
    rows = overlays.short_of(["protective_put", "covered_call", "long_call"], [], account=large, **asked)
    assert [(row["kind"], row["step"]) for row in rows] == [
        ("protective_put", "position"),
        ("covered_call", None),
        ("long_call", None),
    ]
    assert "现在持有 0 股，买满 100 股之后才用得上" in rows[0]["why"] and "没有空着的整手" in rows[1]["why"]
    assert "现在还没有到价的批次" in rows[2]["why"]
    # A position that is already as large as planned buys nothing more: no tranche to speak of.
    full = plan | {"budget": {"to_buy": 0, "held_shares": 40}}
    (row,) = overlays.short_of(["cash_secured_put"], [], account=large, **(asked | {"plan": full}))
    assert (row["step"], row["why"]) == (None, "持仓已经达到计划的仓位，没有还要买入的批次。")
    # What the card does offer is not said to be lacking; and with no chain read, that is the reason.
    assert (
        overlays.short_of(["cash_secured_put"], [{"kind": "cash_secured_put"}], account=small, **asked) == []
    )
    (row,) = overlays.short_of(["collar"], [], account=small, **(asked | {"listed": False}))
    assert row["why"] == "还没有读到这只股票的期权报价。"

    put = {
        "kind": "cash_secured_put",
        "contracts": 1,
        "legs": [{"strike": 330.0}],
        "cash": 310.0,
        "eligible": True,
    }
    barred = overlays._capped(put | {"why_not": ""}, equity=100_000.0, max_order_pct=25.0)
    assert not barred["eligible"] and "约 33,000 美元，超过了单笔上限（账户净值的 25%）" in barred["why_not"]
    assert overlays._capped(put, equity=200_000.0, max_order_pct=25.0) is put


def test_an_option_order_stands_for_its_step_only_while_it_may_still_do_what_the_step_would():
    """Invariant 20: an option order sent for a step stands for that step while nobody knows what
    became of it, through the day it works at the broker, and while the account holds what it
    opened - and no longer. One that was turned down placed nothing; one never seen to fill is over
    with its day; what was held and is gone has expired, been assigned or been closed. While the
    account cannot be read, nothing is taken to have ended."""
    today = market_day()
    expiry = (today + timedelta(days=20)).isoformat()
    leg = {
        "contract": "NVDA270101P00100000",
        "side": "sell",
        "kind": "put",
        "strike": 100.0,
        "expiry": expiry,
    }
    request = {"use": "cash_secured_put", "qty": "1", "legs": [leg]}

    def row(status: str, sent: date = today, held_at: str | None = None) -> dict[str, Any]:
        created = iso(utcnow() - timedelta(days=(today - sent).days))
        return {"status": status, "request": request, "created_at": created, "held_at": held_at}

    held = [{"contract": leg["contract"], "contracts": -1.0}]
    where = lambda *given, options=(), readable=True: uses.state(  # noqa: E731
        row(*given), list(options), today=today, readable=readable
    )
    assert [where(status) for status in ("pending", "unknown", "awaiting_approval")] == ["unresolved"] * 3
    assert where("rejected") is where("dismissed") is None
    assert where("submitted") == "working"  # good for its day
    assert where("submitted", options=held) == "held"
    assert (
        where("submitted", options=[held[0] | {"contracts": 1.0}]) == "working"
    )  # held the other way round: not it
    yesterday = today - timedelta(days=1)
    assert where("submitted", yesterday) is None  # never seen to fill: over with its day
    assert where("submitted", yesterday, options=held) == "held"
    assert where("submitted", yesterday, iso(utcnow())) is None  # was held, and is gone
    assert where("submitted", yesterday, readable=False) == "working"  # nothing is taken to have ended
    assert where("submitted", yesterday, iso(utcnow()), readable=False) == "held"
    expired = request | {"legs": [leg | {"expiry": yesterday.isoformat()}]}
    gone = {"status": "submitted", "request": expired, "created_at": iso(utcnow()), "held_at": None}
    assert uses.state(gone, held, today=today, readable=True) is None
    # A step is the same step by its kind and its price, whichever plan names it.
    assert uses.same_step({"id": "b7", "kind": "buy", "price": 100.0}, "buy", 100.004)
    assert not uses.same_step({"id": "b7", "kind": "buy", "price": 100.0}, "buy", 99.0)
    assert not uses.same_step({"id": "t1", "kind": "target", "price": 100.0}, "buy", 100.0)
    assert uses.same_step({"id": "position", "kind": "position"}, "position", None)


# --- the service -----------------------------------------------------------------------------


async def test_the_way_of_a_step_is_asked_of_the_reader_and_choosing_it_sends_nothing(
    engine: Engine, monkeypatch
):
    """Invariants 12 and 20: where the analyst advised a use of options for a step, the card can
    price it and the account may do it, which way the step is carried out is asked of the reader.
    Choosing saves the choice with the plan and sends nothing; the plan then gives the step as the
    order in options it is, to be arranged. What the analyst advised and the account cannot do is
    noted, with the reason and the figures, and nothing is asked."""
    broker, _, watch, advisory, _ = await a_plan_to_wait_with_puts(engine, monkeypatch, lots=0)
    plan = await shown(engine)
    # At the rule's own size a tranche is a few shares: the use is advised, and cannot be offered.
    assert plan["ways"] | {"dropped": []} == {
        "asked": [],
        "noted": ["b1", "b2", "b3"],
        "arrange": [],
        "chosen": {},
        "position": None,
        "dropped": [],
    }
    short = {row["step"]: row for row in plan["overlays"]["short"]}
    assert set(short) == {"b1", "b2", "b3"} and all(row["fits"] for row in short.values())
    assert "一张合约是 100 股" in short["b2"]["why"] and "把仓位凑成整手之后" in short["b2"]["why"]
    assert engine.planner.unattended()[0]["decide"] == []  # nothing to decide: nothing is pressed for

    engine.planner.set_multiplier(watch, advisory["id"], 1, 3)  # whole lots are the reader's to ask for
    plan = await shown(engine)
    assert (plan["ways"]["asked"], plan["ways"]["noted"], plan["overlays"]["short"]) == (
        ["b1", "b2", "b3"],
        [],
        [],
    )
    assert all(entry["way"] is None and entry["in_options"] is None for entry in plan["entries"])
    assert len(engine.planner.unattended()[0]["decide"]) == 3

    with pytest.raises(ValueError, match="操作计划已更新"):
        engine.planner.set_ways(watch, advisory["id"] + 1, {"b2": "cash_secured_put"})
    for key, way in (("b2", "covered_call"), ("s1", "stock"), ("b9", "stock"), ("t1", "long_call")):
        with pytest.raises(ValueError, match="这一步"):
            engine.planner.set_ways(watch, advisory["id"], {key: way})
    assert engine.planner.set_ways(watch, advisory["id"], {"b1": "stock", "b2": "cash_secured_put"}) == []
    plan = await shown(engine)
    assert plan["ways"]["chosen"] == {"b1": "stock", "b2": "cash_secured_put"}
    assert (plan["ways"]["asked"], plan["ways"]["arrange"]) == (
        ["b3"],
        [{"step": "b2", "play": "b2:cash_secured_put"}],
    )
    assert [entry["way"] for entry in plan["entries"]] == ["stock", "cash_secured_put", None]
    assert play_for(plan, "b2")["taken"] and not play_for(plan, "b1")["taken"]
    kept = engine.store.latest_advisory("NVDA")["plan_ways"]
    assert kept["b2"]["over"] == kept["b1"]["over"] == ["cash_secured_put"]
    row = engine.planner.unattended()[0]
    assert len(row["decide"]) == 1 and len(row["arrange"]) == 1
    # The tranche to be done in options is no line to arrange in shares; the others are, as before.
    assert len(row["rest"]) == 2 and all("第 2 批" not in line for line in row["rest"])
    assert broker.sent == broker.option_sent == [] and engine.store.standing("NVDA") == []


async def test_a_tranche_is_bought_one_way_in_shares_or_through_the_option_chosen_for_it(
    engine: Engine, monkeypatch, session_open
):
    """Invariants 1 and 20: a put sold at a tranche's price and a limit buy there wait for the same
    thing, so a tranche has one of them and never both. Choosing options for a tranche takes the
    order in shares confirmed for it out of service, in the same breath; from then on no order in
    shares is confirmed for it, and an order in options is taken for it only as the use chosen,
    while nothing in shares rests for it at the broker. Once the option order is sent it stands
    for the tranche - through its day, and while the put is held: the tranche's price coming makes
    nothing due. When the put is gone the tranche is its own again, and the reader is told."""
    broker, desk, watch, advisory, _ = await a_plan_to_wait_with_puts(engine, monkeypatch)
    plan = await shown(engine)
    b1, b2, _ = plan["entries"]
    put = play_for(plan, "b2")
    quoted(broker, put)
    order = ticket_of(put)

    # Shares are confirmed in advance for the tranche; then the reader chooses to sell a put there.
    await in_shares_in_advance(engine, desk, watch, b2)
    await in_shares_in_advance(engine, desk, watch, b1)
    assert armed(engine) == {"b1": "due", "b2": "due"}
    with pytest.raises(ValueError, match="先在计划里把它的做法换成“现金担保看跌”"):
        engine.planner.option_terms("NVDA", "b2", "cash_secured_put")  # the way comes first
    with pytest.raises(TradingRefused, match="请从计划里的那一步下单"):
        await desk.prepare_option(watch, order)  # and a put sold for no tranche in particular is not taken
    (taken,) = engine.planner.set_ways(watch, advisory["id"], {"b2": "cash_secured_put"})
    assert "买入" in taken["summary"] and armed(engine) == {"b1": "due"}  # b2's is void; b1's stands
    void = next(row for row in engine.store.standing("NVDA") if row["step_id"] == "b2")
    assert (void["status"], void["detail"]) == ("void", "你把这一步改用期权来做，为它预授权的正股订单作废")

    # No order in shares is confirmed for it any more: the planner says so, and so does the desk.
    with pytest.raises(ValueError, match="一批只用一种做法买"):
        engine.planner.standing_terms("NVDA", "b2", "due")
    filed = {"advisory_id": advisory["id"], "step_id": "b2", "branch": "due", "condition": "到价时"}
    ticket = {key: value for key, value in b2["advance"].items() if key != "extended_pct"}
    with pytest.raises(TradingRefused, match="一批只用一种做法买") as refused:
        await desk.prepare_standing(watch, ticket, **filed)
    assert refused.value.status == 409

    # The order in options, for that tranche: not while a buy rests for it at the broker.
    terms = engine.planner.option_terms("NVDA", "b2", "cash_secured_put")
    its_step = {key: terms[key] for key in ("advisory_id", "step_id")}
    broker.working = [resting("order-9", "buy", "limit", 99, limit=b2["price"])]
    with pytest.raises(TradingRefused, match="在券商已经挂着买单"):
        await desk.prepare_option(watch, order, **its_step)
    broker.working = []
    with pytest.raises(TradingRefused, match="不是这一步的做法"):  # a use that is no tranche's counterpart
        await desk.prepare_option(watch, order, advisory_id=advisory["id"], step_id="option:t1")
    prepared = await desk.prepare_option(watch, order, **its_step)
    assert prepared["summary"].startswith("卖出 1 张 NVDA") and broker.option_sent == []
    # The way is changed after the order was checked: what was confirmed is no longer the tranche's order.
    engine.planner.set_ways(watch, advisory["id"], {"b2": "stock"})
    with pytest.raises(TradingRefused, match="做法在计划里改过"):
        await desk.submit_option(watch, prepared["confirmation"])
    assert broker.option_sent == []
    engine.planner.set_ways(watch, advisory["id"], {"b2": "cash_secured_put"})
    prepared = await desk.prepare_option(watch, order, **its_step)
    await desk.submit_option(watch, prepared["confirmation"])
    (sent,) = broker.option_sent
    row = engine.store.order(sent["client_order_id"])
    assert (row["step_kind"], row["step_price"], row["status"]) == ("buy", b2["price"], "submitted")

    # It stands for the tranche: shown on its line, pressed for no more, and nothing more is taken for it.
    plan = await shown(engine)
    standing_in = plan["entries"][1]["in_options"]
    assert (standing_in["state"], standing_in["use"], standing_in["contract"]) == (
        "working",
        "cash_secured_put",
        put["legs"][0]["contract"],
    )
    assert plan["ways"]["arrange"] == [] and plan["entries"][0]["in_options"] is None
    # What the head of the plan says is waited for is what the planner watches: this tranche no more.
    waited = [line["id"] for line in plan["brief"]["watching"]]
    current = engine.planner._current("NVDA")
    assert "b2" not in waited and "b1" in waited
    # Nothing is held here, so the sales the planner also goes through are no price to wait for.
    assert waited == [step["id"] for step in engine.planner._waiting(*current) if step["kind"] == "buy"]
    assert all(
        "第 2 批" not in line
        for line in [*engine.planner.unattended()[0]["rest"], *engine.planner.unattended()[0]["arrange"]]
    )
    with pytest.raises(TradingRefused, match="一批只下一张"):
        await desk.prepare_option(watch, order, **its_step)
    engine.planner.set_ways(watch, advisory["id"], {"b2": "stock"})  # even chosen back to shares:
    with pytest.raises(ValueError, match="已经有期权委托在替它等着"):  # by what is there, not by the choice
        engine.planner.standing_terms("NVDA", "b2", "due")
    with pytest.raises(TradingRefused, match="已经有期权委托在替它等着"):
        await desk.prepare_standing(watch, ticket, **filed)
    engine.planner.set_ways(watch, advisory["id"], {"b2": "cash_secured_put"})

    # It fills: the account holds the put sold. The tranche's price comes, and nothing is due for it.
    broker.options = [option_held(put["legs"][0]["contract"], -1.0)]
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert engine.store.order(sent["client_order_id"])["held_at"]
    assert (await shown(engine))["entries"][1]["in_options"]["state"] == "held"
    alerts = len(engine.store.alerts(limit=50))
    priced(engine, b2["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    states = engine.store.plan_states(advisory["id"])
    assert states.get("b2", {}).get("status", "waiting") == "waiting"  # held back: the put waits there
    assert states["b1"]["status"] in ("due", "done")  # the tranche above it came, as any line does
    told = engine.store.alerts(limit=50)[: len(engine.store.alerts(limit=50)) - alerts]
    assert all("第 2 批" not in alert["body"] for alert in told)
    # A buy by hand meanwhile is the reader's own, and they are told what it comes on top of.
    by_hand = await desk.prepare(
        watch,
        {"side": "buy", "type": "limit", "shares": 5, "limit_price": b2["price"], "time_in_force": "day"},
    )
    assert any("已经有一笔期权委托在替它等着" in caution for caution in by_hand["cautions"])

    # The put is gone from the account - expired, assigned or closed: the tranche is its own again.
    broker.options = []
    await engine.research.refresh_portfolio()
    await engine.planner.tick()
    assert engine.store.order(sent["client_order_id"])["over_at"] and engine.store.option_uses("NVDA") == []
    alert = engine.store.alerts(limit=1)[0]
    assert (alert["level"], alert["title"]) == ("plan", "NVDA｜为计划下的期权已经不在账户里")
    assert "最近一次账户记录有" in alert["body"] and "建议暂缓重复操作" in alert["body"]
    assert "请核对持仓和成交记录" not in alert["body"]
    assert (await shown(engine))["entries"][1]["in_options"] is None
    await engine.planner.tick()
    assert engine.store.alerts(limit=1)[0]["id"] == alert["id"]  # told once
    assert len(broker.option_sent) == 1 and len(broker.sent) <= 1  # nothing was sent by any of it


async def test_an_option_order_confirmed_in_advance_for_a_tranche_stands_for_it_from_the_start(
    engine: Engine, monkeypatch, session_open
):
    """Invariants 1 and 20: an option order confirmed in advance for a tranche holds the tranche
    while it is on file - its price coming makes nothing due in shares - and, sent, is written down
    with the tranche it was sent for. One that ends with nothing filled stands for it no longer."""
    broker, desk, watch, advisory, at = await a_plan_to_wait_with_puts(engine, monkeypatch)
    plan = await shown(engine)
    b2, put = plan["entries"][1], play_for(plan, "b2")
    quoted(broker, put)
    engine.planner.set_ways(watch, advisory["id"], {"b2": "cash_secured_put"})
    terms = engine.planner.option_terms("NVDA", "b2", "cash_secured_put")
    prepared = await desk.prepare_option_standing(watch, ticket_of(put), branch="cash_secured_put", **terms)
    desk.authorise(watch, prepared["confirmation"])
    assert armed(engine) == {"option:b2": "cash_secured_put"}
    plan = await shown(engine)
    assert plan["entries"][1]["in_options"]["state"] == "armed" and plan["ways"]["arrange"] == []
    priced(engine, b2["price"] - 0.5)
    await engine.planner.watch(["NVDA"])
    assert engine.store.plan_states(advisory["id"]).get("b2", {}).get("status", "waiting") == "waiting"

    at(9, 48)  # the session is on: it goes, once, written down with its tranche
    await engine.planner.tick()
    (sent,) = broker.option_sent
    row = engine.store.order(sent["client_order_id"])
    assert (row["step_kind"], row["step_price"]) == ("buy", b2["price"])
    assert (await shown(engine))["entries"][1]["in_options"]["state"] == "working"
    # The day ends with nothing filled: the reader hears of it once, and the tranche has nothing arranged.
    broker.known[sent["client_order_id"]] |= {"status": "expired", "shares": 1.0, "filled": 0.0}
    await engine.planner.follow(sent["client_order_id"])
    assert engine.store.option_uses("NVDA") == []
    plan = await shown(engine)
    assert plan["entries"][1]["in_options"] is None
    assert len(broker.option_sent) == 1


async def test_the_orders_of_a_plan_are_confirmed_in_advance_together_each_checked_as_one_alone(
    engine: Engine, monkeypatch
):
    """Invariant 1: the orders of one plan that nothing stands ready for may be confirmed in advance
    with one click - the lines in shares and the orders in options the reader chose - and that
    relaxes nothing: each is checked by the door it would go through alone, the reader is shown
    every one in full, one that does not pass is no part of what is confirmed and is listed with
    the reason, no two are for one step, and the stock never has more on file than it may. What is
    confirmed is what was shown: an order whose step's way changed in between is not put on file."""
    broker, desk, watch, advisory, _ = await a_plan_to_wait_with_puts(engine, monkeypatch)
    plan = await shown(engine)
    b1, _, b3 = plan["entries"]
    put = play_for(plan, "b2")
    quoted(broker, put)
    engine.planner.set_ways(watch, advisory["id"], {"b1": "stock", "b2": "cash_secured_put", "b3": "stock"})

    def in_shares(step: dict[str, Any]) -> dict[str, Any]:
        terms = engine.planner.standing_terms("NVDA", step["id"], "due")
        ticket = {key: value for key, value in step["advance"].items() if key != "extended_pct"}
        return {"ticket": ticket, "step_id": step["id"], "branch": "due", "label": step["label"]} | terms

    def in_options() -> dict[str, Any]:
        terms = engine.planner.option_terms("NVDA", "b2", "cash_secured_put")
        return {"ticket": ticket_of(put), "branch": "cash_secured_put", "label": "卖出看跌"} | terms

    with pytest.raises(TradingRefused, match="同一步只能有一张单"):
        await desk.prepare_standing_together(watch, [in_shares(b1), in_shares(b1)])
    engine.settings.update({"trading": {"standing": False}})
    with pytest.raises(TradingRefused, match="预授权") as off:
        await desk.prepare_standing_together(watch, [in_shares(b1), in_options()])
    assert off.value.status == 403
    engine.settings.update({"trading": {"standing": True}})

    # One of them does not pass - a limit far through the market: it is left out, and said so.
    slip = in_shares(b3) | {"label": "写错的一批"}
    slip["ticket"] = slip["ticket"] | {"limit_price": 400.0}
    prepared = await desk.prepare_standing_together(watch, [in_options(), in_shares(b1), slip])
    assert [(order["step"], order["in_options"]) for order in prepared["orders"]] == [
        ("option:b2", True),
        ("b1", False),
    ]
    (left_out,) = prepared["refused"]
    assert (left_out["step"], left_out["label"]) == ("b3", "写错的一批") and left_out["why"]
    option, shares = prepared["orders"]
    assert "常规交易时段开盘满 5 分钟后" in option["condition"] and "限价不低于" in option["summary"]
    assert shares["summary"].startswith("买入") and shares["estimate"] == ""
    assert prepared["buying"] == pytest.approx(b1["shares"] * b1["price"], abs=0.01)
    assert prepared["promised"] == pytest.approx(put["legs"][0]["strike"] * 100)
    # What is said of every order of a kind is said once, over that kind.
    assert any("不会再问你" in caution for caution in prepared["cautions"]["shares"])
    assert any("当日有效，只发一次" in caution for caution in prepared["cautions"]["options"])
    assert option["cautions"] == shares["cautions"] == []
    assert engine.store.standing("NVDA") == [] and broker.sent == broker.option_sent == []  # nothing yet

    # One click confirms those shown, each put on file as one confirmed alone is.
    outcome = desk.authorise_together(watch, prepared["confirmation"])
    assert [row["status"] for row in outcome["orders"]] == ["armed", "armed"]
    assert armed(engine) == {"option:b2": "cash_secured_put", "b1": "due"}
    with pytest.raises(TradingRefused) as again:  # used: it confirms nothing twice
        desk.authorise_together(watch, prepared["confirmation"])
    assert again.value.status == 409 and len(engine.store.standing("NVDA")) == 2
    assert broker.sent == broker.option_sent == []

    # What is confirmed is what was shown: the way of a step changed in between, and its order is not filed.
    for row in engine.store.standing("NVDA"):
        desk.revoke("NVDA", row["id"])
    prepared = await desk.prepare_standing_together(watch, [in_options(), in_shares(b1), in_shares(b3)])
    assert prepared["refused"] == [] and len(prepared["orders"]) == 3
    engine.planner.set_ways(watch, advisory["id"], {"b2": "stock"})
    outcome = desk.authorise_together(watch, prepared["confirmation"])
    assert [row["status"] for row in outcome["orders"]] == ["refused", "armed", "armed"]
    assert "做法在计划里改过" in outcome["orders"][0]["detail"]
    assert armed(engine) == {"b1": "due", "b3": "due"}

    # No more on file than a stock may have, said before anything is checked.
    many = [in_shares(b1) | {"step_id": f"b{number}"} for number in range(11, 10 + MAX_STANDING)]
    with pytest.raises(TradingRefused, match=f"最多同时有 {MAX_STANDING} 条预授权：现在已有 2 条") as full:
        await desk.prepare_standing_together(watch, many)
    assert full.value.status == 409
    # With every one of them refused there is nothing to confirm, and each reason is given.
    engine.planner.set_ways(watch, advisory["id"], {"b2": "cash_secured_put"})
    with pytest.raises(TradingRefused, match="已经有一条预授权"):
        await desk.prepare_standing_together(watch, [in_shares(b1) | {"label": "第一批"}])


async def test_ways_and_orders_together_are_reached_through_the_doors(engine: Engine, monkeypatch):
    """Invariants 1, 12 and 20, as the page reaches them: one door saves the reader's choice of way
    and says what it took out of service; one has the orders of the plan checked together, turning
    down by name what the planner refuses; one confirms what was shown; and the door that checks an
    option order takes one for a step of the plan as that step's use. None of it sends an order."""
    broker, _, _, advisory, _ = await a_plan_to_wait_with_puts(engine, monkeypatch)
    plan = await shown(engine)
    b1, b2, b3 = plan["entries"]
    put = play_for(plan, "b2")
    quoted(broker, put)
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    stock = "/api/stocks/NVDA"
    transport = httpx.ASGITransport(app=create_app(engine.config))
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        await client.post("/api/login", json={"password": "correct horse"})
        stale = await client.post(
            stock + "/plan/ways", json={"advisory_id": advisory["id"] + 7, "ways": {"b2": "stock"}}
        )
        assert stale.status_code == 409 and "操作计划已更新" in stale.json()["detail"]
        wrong = await client.post(
            stock + "/plan/ways", json={"advisory_id": advisory["id"], "ways": {"b2": "collar"}}
        )
        assert wrong.status_code == 409 and "不能用这种期权做法" in wrong.json()["detail"]
        assert (
            await client.post(stock + "/plan/ways", json={"advisory_id": advisory["id"], "ways": {}})
        ).status_code == 422
        chosen = {"b1": "stock", "b2": "cash_secured_put", "b3": "stock"}
        saved = await client.post(stock + "/plan/ways", json={"advisory_id": advisory["id"], "ways": chosen})
        assert saved.status_code == 200 and saved.json() == {"ok": True, "void": []}
        given = (await client.get(stock)).json()["plan"]
        assert given["ways"]["chosen"] == chosen and given["ways"]["arrange"][0]["step"] == "b2"

        # An option order for the tranche, to go now: taken as that tranche's use, and no other.
        order = ticket_of(put)
        door = stock + "/options/orders/confirmation"
        other = await client.post(door, json=order | {"step": "b1", "kind": "cash_secured_put"})
        assert other.status_code == 400 and "先在计划里把它的做法换成" in other.json()["detail"]
        loose = await client.post(door, json=order)
        assert loose.status_code == 422 and "请从计划里的那一步下单" in loose.json()["detail"]
        checked = await client.post(door, json=order | {"step": "b2", "kind": "cash_secured_put"})
        assert checked.status_code == 200 and checked.json()["summary"].startswith("卖出 1 张 NVDA")

        # The orders of the plan, checked together: the page says each as the door would take it alone.
        def line(step: dict[str, Any]) -> dict[str, Any]:
            ticket = {key: value for key, value in step["advance"].items() if key != "extended_pct"}
            return {"step": step["id"], "ticket": ticket, "label": step["label"]}

        option = order | {"step": "b2", "kind": "cash_secured_put", "label": "卖出看跌"}
        items = [option, line(b1), line(b3), line(b2) | {"label": "选了期权的那一批"}]
        together = await client.post(stock + "/plan/standing/confirmation", json={"items": items})
        assert together.status_code == 200
        prepared = together.json()
        assert [row["step"] for row in prepared["orders"]] == ["option:b2", "b1", "b3"]
        (refused,) = prepared[
            "refused"
        ]  # the planner turned it down, by name: its tranche is done in options
        assert (refused["label"], "一批只用一种做法买" in refused["why"]) == ("选了期权的那一批", True)
        assert engine.store.standing("NVDA") == []
        unconfirmed = await client.post(
            stock + "/plan/standing", json={"confirmation": prepared["confirmation"]}
        )
        assert unconfirmed.status_code == 400
        looked = []
        monkeypatch.setattr(engine, "confirmed_in_advance", looked.append)
        answer = {"confirmation": prepared["confirmation"], "confirmed": True}
        done = await client.post(stock + "/plan/standing", json=answer)
        assert done.status_code == 200 and [row["status"] for row in done.json()["orders"]] == ["armed"] * 3
        assert looked == ["NVDA"] and len(done.json()["standing"]) == 3
        assert (await client.post(stock + "/plan/standing", json=answer)).status_code == 409
        given = (await client.get(stock)).json()["plan"]
        assert given["entries"][1]["in_options"]["state"] == "armed" and given["ways"]["arrange"] == []
        # Choosing shares for it again takes the option order confirmed for it back, and says so.
        back = await client.post(
            stock + "/plan/ways", json={"advisory_id": advisory["id"], "ways": {"b2": "stock"}}
        )
        (void,) = back.json()["void"]
        assert "卖出 1 张 NVDA" in void["summary"] and armed(engine) == {"b1": "due", "b3": "due"}
    assert broker.sent == broker.option_sent == []


async def test_a_new_plan_inherits_the_readers_choice_of_way_and_the_analyst_is_told(
    engine: Engine, monkeypatch
):
    """Invariant 12: the plan that follows is written to the reader's choice. The analyst is shown
    how they chose to carry out each step of the plan before; the new plan inherits a choice by
    rule, while it still puts the same question; one it does not inherit is asked again, and the
    reader is told why - and an option order confirmed for a use the new plan no longer advises is
    void with it, as invariant 1 has it."""
    broker, desk, watch, advisory, _ = await a_plan_to_wait_with_puts(engine, monkeypatch)
    plan = await shown(engine)
    put = play_for(plan, "b2")
    quoted(broker, put)
    engine.planner.set_ways(watch, advisory["id"], {"b1": "stock", "b2": "cash_secured_put"})
    terms = engine.planner.option_terms("NVDA", "b2", "cash_secured_put")
    prepared = await desk.prepare_option_standing(watch, ticket_of(put), branch="cash_secured_put", **terms)
    desk.authorise(watch, prepared["confirmation"])

    price = advisory["price"]
    engine.llm.reply = planned(price, options=SELL_PUTS)  # the same plan, written again
    second = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    material = engine.llm.prompts[-1]
    assert '"reader_way":"cash_secured_put"' in material and '"reader_way":"stock"' in material
    assert {key: choice["way"] for key, choice in second["plan_ways"].items()} == {
        "b1": "stock",
        "b2": "cash_secured_put",
    }
    assert "ways" not in second["context"] and armed(engine) == {"option:b2": "cash_secured_put"}
    plan = await shown(engine)
    assert (
        plan["ways"]["chosen"] == {"b1": "stock", "b2": "cash_secured_put"} and plan["ways"]["dropped"] == []
    )

    engine.llm.reply = planned(price)  # the analyst no longer advises selling puts
    third = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    assert {key: choice["way"] for key, choice in third["plan_ways"].items()} == {"b1": "stock"}
    (asked_again,) = third["context"]["ways"]["dropped"]
    assert asked_again["way"] == "cash_secured_put" and "不再建议“现金担保看跌”" in asked_again["why"]
    plan = await shown(engine)
    assert plan["ways"]["dropped"] == [asked_again] and plan["entries"][1]["way"] is None
    assert armed(engine) == {}  # and the order confirmed for that use went with the advice
    assert broker.option_sent == []


async def test_expiry_activity_is_read_on_its_own_account_and_does_not_claim_a_fill(engine, monkeypatch):
    from unittest.mock import AsyncMock

    broker = test_service.Broker()
    await test_service.trading_desk(engine, broker)
    await engine.research.refresh_portfolio()
    account = engine.research.account
    day = market_day().isoformat()
    symbol = "NVDA"
    leg = {
        "contract": "Example",
        "side": "sell",
        "intent": "open",
        "kind": "put",
        "strike": 75.0,
        "expiry": day,
    }
    request = {"legs": [leg], "qty": "1", "limit_price": "2", "underlying": symbol, "use": "cash_secured_put"}
    client = "example-expiry"
    assert engine.store.open_order(
        {
            "symbol": symbol,
            "client_order_id": client,
            "paper": account["paper"],
            "account_id": account["id"],
            "step": {"kind": "buy", "price": 75},
            "request": request,
        }
    )
    assert engine.store.settle_order(client, "submitted", broker_order_id="receipt")
    engine.store.hold_option_use(client)
    match = {"expiry": day, "on": day, "option": "put", "strike": 75.0, "contracts": 1, "kind": "assigned"}
    row = engine.store.order(client)
    for change in ({"strike": 74.9}, {"contracts": 2}, {"kind": "expired"}, {"on": "2099-01-01"}):
        assert uses.expiry_activity(row, [match | change], market_day()) is None
    assert uses.expiry_activity(row, [match, match], market_day()) is None
    broker.option_events = AsyncMock(side_effect=[[], [match], [match]])
    engine.planner._tell = AsyncMock()
    await engine.planner._uses()
    assert engine.store.order(client)["over_at"]
    broker.option_events.assert_awaited_once_with(symbol, day)
    engine.planner._tell.assert_not_called()

    now = utcnow()
    monkeypatch.setattr("advisor.planner.utcnow", lambda: now + timedelta(minutes=6))
    engine.research.account = account | {"paper": not account["paper"]}
    await engine.planner._uses()
    assert broker.option_events.await_count == 1
    engine.research.account = account

    async def switched(*args):
        engine.research.account = account | {"id": "other"}
        return [match]

    broker.option_events.side_effect = switched
    await engine.planner._uses()
    engine.planner._tell.assert_not_called()
    engine.research.account = account
    broker.option_events.side_effect = None
    broker.option_events.return_value = [match]
    monkeypatch.setattr("advisor.planner.utcnow", lambda: now + timedelta(minutes=12))
    await engine.planner._uses()
    await engine.planner._uses()
    assert broker.option_events.await_count == 3
    engine.planner._tell.assert_awaited_once()
    lines = "".join(engine.planner._tell.await_args.kwargs["lines"])
    assert "被指派" in lines and "未据此标记计划完成" in lines
    assert not broker.sent and engine.store.order(client)["status"] == "submitted"
