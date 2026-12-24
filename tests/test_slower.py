"""An event decided by an indicator of the slower kind tells the reader, and never sends an order."""

import json
from datetime import timedelta

import pytest
from test_service import a_live_plan, a_story, asking, settle
from test_service import engine as engine

from advisor.analytics import plan as plan_rules
from advisor.schemas import PlanEvent
from advisor.trading import TradingRefused
from advisor.util import MARKET_TZ, market_day, utcnow


def test_the_slower_indicators_are_read_where_their_figures_are_and_not_guessed_where_they_are_not():
    quote = {"price": 110.0, "change_pct": 1.0}
    market = {"trend": {"ma50": 100.0}, "rsi14": 61.0, "relative": {"excess_return_1m_pct": -7.5}}
    setting = {"sector": {"vs_ma50_pct": -3.2}, "peers": {"above_ma50": {"count": 1, "of": 4}}}
    read = {"quote": quote, "market": market, "position": None, "setting": setting}
    assert plan_rules.measure("vs_ma50_pct", **read) == 10.0
    assert plan_rules.measure("excess_1m_pct", **read) == -7.5
    assert plan_rules.measure("sector_vs_ma50_pct", **read) == -3.2
    assert plan_rules.measure("peers_above_ma50_pct", **read) == 25.0
    assert plan_rules.decide({"metric": "peers_above_ma50_pct", "op": "below", "value": 50}, **read) == (
        True,
        25.0,
    )
    # Three peers are counted on the page as three companies, but a share of three decides nothing;
    # no sector fund, no fifty-day average yet: not read, which is never the same as "not met".
    few = setting | {"peers": {"above_ma50": {"count": 1, "of": 3}}, "sector": None}
    assert plan_rules.measure("peers_above_ma50_pct", **read | {"setting": few}) is None
    assert plan_rules.measure("sector_vs_ma50_pct", **read | {"setting": few}) is None
    assert plan_rules.measure("sector_vs_ma50_pct", **read | {"setting": None}) is None
    assert plan_rules.measure("vs_ma50_pct", **read | {"market": {"trend": {"ma50": None}}}) is None
    assert (
        plan_rules.decide({"metric": "vs_ma50_pct", "op": "below", "value": 0}, **read | {"market": None})
        is None
    )
    # The price as the older indicators read it is untouched, to the last digit.
    assert plan_rules.measure("price", **read | {"quote": {"price": 0.1234}}) == 0.1234
    # Each is among what a plan may name, and every one of them only ever tells the reader.
    named = set(PlanEvent.model_fields["metric"].annotation.__args__) - {"none"}
    assert named == set(plan_rules.METRICS) and plan_rules.ADVISORY_METRICS < named
    assert plan_rules.READ_AROUND < plan_rules.ADVISORY_METRICS
    assert not plan_rules.advisory({"check": {"metric": "rsi"}}) and not plan_rules.advisory({"check": None})
    assert not plan_rules.advisory(None) and plan_rules.advisory({"check": {"metric": "vs_ma50_pct"}})
    # Named as one of them and not readable as one: of that kind all the same.
    assert plan_rules.advisory({"check": None, "slower": True})


async def test_a_slower_indicator_tells_the_reader_what_the_plan_says_and_sends_nothing(engine, monkeypatch):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    first = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    second, third = first + timedelta(days=1), first + timedelta(days=2)
    question = ("它是否明显跑输大盘？", "先卖三分之一", "继续持有")
    points = [
        # Nobody trails the market by a thousand points in a month, nor leads it by as much.
        asking(
            f"{first:%Y-%m-%d %H:%M}",
            "一周后看强弱",
            *question,
            metric="excess_1m_pct",
            op="above",
            value=-1000,
        ),
        asking(
            f"{second:%Y-%m-%d %H:%M}",
            "看同行",
            *question,
            metric="peers_above_ma50_pct",
            op="below",
            value=50,
        ),
        # No share of anything is a thousand percent: read at all, it reads "below".
        asking(
            f"{third:%Y-%m-%d %H:%M}",
            "再看同行",
            *question,
            metric="peers_above_ma50_pct",
            op="below",
            value=1000,
        ),
    ]
    broker, desk, watch, advisory = await a_live_plan(engine, checkpoints=points)
    # Everything that could let an order out is switched on, the model's word included.
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}

    # No order is taken to be confirmed in advance for any of its outcomes: the reader is told why
    # where they ask, and the desk holds the same line whoever asks it.
    for step in ("c1", "c2", "c3"):
        with pytest.raises(ValueError, match="只用来提醒你"):
            engine.planner.standing_terms("NVDA", step, "a")
        with pytest.raises(TradingRefused, match="只用来提醒你"):
            await desk.prepare_standing(
                watch, half, advisory_id=advisory["id"], step_id=step, branch="a", condition="到点时"
            )
    assert engine.store.standing("NVDA") == []
    plan = (await engine.stock("NVDA"))["plan"]
    assert [event["by_indicator"] and event["advisory"] for event in plan["graph"]["events"]] == [True] * 3

    # Were one on file all the same, the desk would not send it, whoever reported the step due ...
    def on_file() -> None:
        engine.store.add_standing(
            {"symbol": "NVDA", "advisory_id": advisory["id"], "step_id": "c1", "branch": "a"}
            | {"account_id": "acct-paper-1", "paper": True, "ticket": half, "condition": "到点时"}
            | {"expires_at": (clock["now"] + timedelta(days=5)).isoformat()}
        )

    on_file()
    refused = await desk.fire("NVDA", advisory["id"], "c1", "a")
    assert refused["fired"] is False and "趋势类指标" in refused["reason"] and broker.sent == []
    assert [row["status"] for row in engine.store.standing("NVDA")] == ["void"]
    # ... and the clock takes it out as soon as it looks at the event - a day before the event's own
    # time here, and though the reader has such moments only announced - which is theirs to know at once.
    on_file()
    engine.settings.update({"plan": {"checkpoint_mode": "remind"}})
    await engine.planner.tick()
    assert broker.sent == [] and [row["status"] for row in engine.store.standing("NVDA")] == ["void"] * 2
    gone = engine.store.alerts(limit=1)[0]
    assert gone["level"] == "urgent" and "为“一周后看强弱”预授权的订单已经作废" in gone["title"]
    assert "1 笔订单没有提交" in gone["body"] and "请自己确认后下单" in gone["body"]
    assert "c1" not in engine.store.plan_states(advisory["id"])  # the event itself still waits for its day
    engine.settings.update({"plan": {"checkpoint_mode": "both"}})

    # When its time comes the indicator speaks, and the reader is told what the plan says to do.
    clock["now"] = first + timedelta(minutes=1)
    await engine.planner.tick()
    told = engine.store.alerts(limit=1)[0]
    assert told["level"] == "plan" and "结论是“是”" in told["title"]
    assert "依据（指标）" in told["body"] and "先卖三分之一" in told["body"]
    assert "订单仍然要你自己确认" in told["body"] and broker.sent == []
    assert engine.store.plan_states(advisory["id"])["c1"]["verdict"]["by"] == "指标"

    # The reader named no peers, so there is nothing to count: the indicator cannot be read, and the
    # question is the reader's to answer. It is not handed to the model, which has not got the figure
    # either and would only guess.
    calls = len(engine.llm.calls)
    clock["now"] = second + timedelta(minutes=1)
    await engine.planner.tick()
    unread = engine.store.plan_states(advisory["id"])["c2"]["verdict"]
    assert (unread["answer"], unread["by"]) == ("unclear", "指标") and "读不到" in unread["reasoning"]
    assert len(engine.llm.calls) == calls and broker.sent == []
    unread_told = engine.store.alerts(limit=1)[0]
    assert "系统判断不了" in unread_told["title"] and unread_told["level"] == "plan"  # nothing was on file

    # With four peers named it is read, off the last finished session and with that day said: counted
    # there, the share of them above their average is the indicator's to give, whoever else judges.
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    engine.settings.update({"plan": {"judge_by": "agent"}})  # even where the reader has the model judge
    setting = await engine.research.around(engine.store.watch("NVDA"))
    above = setting["peers"]["above_ma50"]
    clock["now"] = third + timedelta(minutes=1)
    await engine.planner.tick()
    read = engine.store.plan_states(advisory["id"])["c3"]["verdict"]
    assert (read["answer"], read["by"]) == ("a", "指标") and len(engine.llm.calls) == calls
    assert f"{above['count'] / above['of'] * 100:g}" in read["reasoning"] and above["of"] == 4
    assert f"这是 {setting['as_of']} 收盘时的读数" in read["reasoning"]
    assert broker.sent == []


@pytest.mark.parametrize("behind", ["the source stopped a week ago", "the stock sat the last session out"])
async def test_a_reading_that_is_not_of_the_markets_last_session_decides_nothing(engine, monkeypatch, behind):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    point = asking(
        f"{due:%Y-%m-%d %H:%M}",
        "看同行",
        "同行是否多数走弱？",
        "先卖三分之一",
        "继续持有",
        metric="peers_above_ma50_pct",
        op="below",
        value=1000,
    )
    broker, _, _, advisory = await a_live_plan(engine, checkpoints=[point])
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    real = engine.research.market.daily_bars

    async def short(symbols, start):
        """Either the source's bars stop seven sessions back, for the stock and for everything beside
        it; or the market has its last session and the stock, which did not trade, has not."""
        today = market_day().isoformat()
        found = {
            symbol: [bar for bar in bars if bar[0] < today]
            for symbol, bars in (await real(symbols, start)).items()
        }
        if behind == "the source stopped a week ago":
            return {symbol: bars[:-7] for symbol, bars in found.items()}
        return {symbol: bars[:-1] if symbol == "NVDA" else bars for symbol, bars in found.items()}

    engine.research.market.daily_bars = short
    engine.research._history.clear()
    engine.research._reference.clear()
    engine.store.execute("DELETE FROM cache")
    setting = await engine.research.around(engine.store.watch("NVDA"))
    assert setting["peers"]["above_ma50"]["of"] == 4  # counted, as of a day that is not the market's last
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    # Nothing is read off it: the question is the reader's, and no model is asked in its place.
    verdict = engine.store.plan_states(advisory["id"])["c1"]["verdict"]
    assert (verdict["answer"], verdict["by"]) == ("unclear", "指标") and "读不到" in verdict["reasoning"]
    assert "checkpoint" not in engine.llm.calls and broker.sent == []


async def test_news_never_answers_for_a_slower_indicator(engine):
    """Invariant 21: an event one of the slower indicators answers is that indicator's alone, at its
    own time. A story that seems to settle it settles nothing: the gate is not told the plan waits for
    it, an answer that names it all the same is no outcome, and the story is analysed in full."""
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    trailing = asking(
        f"{due:%Y-%m-%d %H:%M}",
        "看强弱",
        "它是否明显跑输大盘？",
        "先卖一半",
        "继续持有",
        id="e1",
        metric="excess_1m_pct",
        op="below",
        value=-10,
    )
    hearing = asking(f"{due:%Y-%m-%d %H:%M}", "听证", "官方是否确认违规？", "先卖一半", "继续持有", id="e2")
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "走弱，先降一半"}
    broker, _, _, first = await a_live_plan(
        engine, checkpoints=[trailing, hearing], exits=[sale | {"after": ["e1.a"], "until": []}]
    )
    by_id = {row["what"]: row["id"] for row in first["analysis"]["plan"]["checkpoints"]}
    slow, heard = by_id["看强弱"], by_id["听证"]
    engine.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    engine.llm.bearing = {
        "effect": "outcome",
        "event": slow,
        "outcome": "a",
        "reason": "报道说它这个月大幅跑输大盘。",
    }
    engine._consider(await a_story(engine, "lagging", "Nvidia trails the market by the most in a decade"))
    second = (await settle(engine, "NVDA", 2))[0]

    gate = next(
        prompt
        for prompt in engine.llm.prompts
        if prompt.startswith("The plan in force and the new stories to compare with it:")
    )
    asked = json.loads(gate.split("\n", 1)[1])
    assert asked["awaited_events"] == [heard]  # what news may settle: the hearing, not the indicator's event
    assert slow in {event["id"] for event in asked["plan"]["events"]}  # still part of the plan it is shown
    # Nothing was put on record for it, nothing came into force, and nobody was told it had an outcome.
    assert slow not in engine.store.plan_states(first["id"])
    assert not any("新消息显示结果是" in alert["title"] for alert in engine.store.alerts(limit=20))
    assert second["id"] != first["id"] and broker.sent == []  # the story itself was looked at in full
    plan = (await engine.stock("NVDA"))["plan"]
    assert plan["graph"]["happened"] == [] and plan["sells"] == []


async def test_an_event_named_as_a_slower_indicator_is_of_that_kind_even_where_it_cannot_be_read_as_one(
    engine, monkeypatch
):
    clock = {"now": utcnow()}
    monkeypatch.setattr("advisor.planner.utcnow", lambda: clock["now"])
    due = (clock["now"] + timedelta(days=1)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    # Three outcomes: no reading can choose among them, so the indicator named decides nothing.
    point = asking(
        f"{due:%Y-%m-%d %H:%M}",
        "看均线",
        "它在 50 日均线的哪一边？",
        "先卖三分之一",
        "继续持有",
        metric="vs_ma50_pct",
        op="below",
        value=0,
    )
    point["outcomes"].append(
        {"key": "c", "label": "贴着均线", "probability": 20, "then": "再等一周"}
        | {"price_low": None, "price_high": None}
    )
    broker, desk, watch, advisory = await a_live_plan(engine, checkpoints=[point])
    engine.settings.update(
        {"trading": {"standing": True, "standing_on_model": True}, "plan": {"judge_by": "agent"}}
    )
    (written,) = advisory["analysis"]["plan"]["checkpoints"]
    assert written["check"] is None and written["slower"] is True and plan_rules.advisory(written)
    # It would otherwise have been the model's to judge, and with the model's word allowed to send an
    # order, an order's to wait on. It is neither.
    half = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    with pytest.raises(ValueError, match="只用来提醒你"):
        engine.planner.standing_terms("NVDA", "c1", "a")
    with pytest.raises(TradingRefused, match="只用来提醒你"):
        await desk.prepare_standing(
            watch, half, advisory_id=advisory["id"], step_id="c1", branch="a", condition="到点时"
        )
    (event,) = (await engine.stock("NVDA"))["plan"]["graph"]["events"]
    assert event["advisory"] is True and event["by_indicator"] is False
    clock["now"] = due + timedelta(minutes=1)
    await engine.planner.tick()
    verdict = engine.store.plan_states(advisory["id"])["c1"]["verdict"]
    assert (verdict["answer"], verdict["by"]) == ("unclear", "指标") and "建议保持当前计划" in verdict[
        "reasoning"
    ]
    assert "checkpoint" not in engine.llm.calls and broker.sent == []
    assert "系统判断不了" in engine.store.alerts(limit=1)[0]["title"]
