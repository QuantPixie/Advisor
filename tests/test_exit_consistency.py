"""The price watcher cannot check a second condition or choose specific shares."""

import json
from datetime import UTC, datetime

import pytest
from conftest import analysis
from test_core import Backend, make_llm
from test_service import a_live_plan, asking, confirmed_for
from test_service import engine as engine

from advisor import wording
from advisor.analytics.plan import normalise, table
from advisor.exit_consistency import exit_problems
from advisor.llm import Reply, ReviewConflict

STOP = dict(kind="stop", price=81, basis="close", why="收盘跌破支撑则卖出", sell_pct=100)
TARGET = dict(kind="target", price=123.4, basis="close", why="收盘达到目标则卖出", sell_pct=25)
EVENT = asking(None, "财报", "利润是否下滑？", "利润下滑", "利润未下滑", id="q")


def check(*exits, condition="", holders="", summary="", invalidation=None, restrictions=None):
    action = {"invalidation_price": invalidation, "holders": holders}
    judgment = {"action": action, "if_wrong": {"exit_condition": condition}}
    raw = {"events": [EVENT], "exits": exits, "summary": summary}
    plan = normalise(raw, stance="hold", action=action, price=100, now=datetime(2026, 1, 1, tzinfo=UTC))
    return exit_problems(judgment, raw, plan, restrictions=restrictions)


def test_the_exit_rules_find_the_same_in_either_language():
    cases = (
        dict(exits=[STOP | {"why": "只退出短线仓。"}]),
        dict(exits=[STOP], condition="收盘跌破81，且利润下滑才退出。"),
        dict(exits=[STOP | {"sell_pct": 50}]),
        dict(exits=[TARGET | {"why": "这一步须人工确认。"}]),
        dict(exits=[TARGET], holders="反弹触及123.40美元但当天收盘回到其下，兑现四分之一。"),
        dict(exits=[TARGET], holders="触及123.40美元，卖出可自由卖出正股的三分之一。"),
        dict(exits=[], condition="收盘跌破81，且利润下滑才退出。", invalidation=81),
    )
    for case in cases:
        found = []
        for language in ("zh", "en"):
            wording.use(language)
            restrictions = {}
            issues = check(
                *case["exits"], **{k: v for k, v in case.items() if k != "exits"}, restrictions=restrictions
            )
            # A second look carries the restrictions of the first, whichever language it is in.
            again = check(*case["exits"], restrictions=restrictions)
            found.append((issues, len(again), restrictions))
        chinese, english = found
        assert chinese[0] and len(chinese[0]) == len(english[0]) and chinese[1:] == english[1:]
        assert not any("\u4e00" <= letter <= "\u9fff" for issue in english[0] for letter in issue)


def test_split_terms_are_checked_before_a_plan_can_propose_a_sale():
    review = TARGET | {"kind": "review_up", "basis": "touch", "why": "按届时持仓减持25%，保留底仓"}
    assert not check(review)
    for change in (
        {"kind": "review_down"},
        {"basis": "close"},
        {"sell_pct": 100},
        {"why": "只卖新增仓位"},
        {"why": "卖出可卖股数的25%"},
        {"why": "以首次减仓前总持仓为基数"},
        {"why": "卖出届时持仓的35%"},
        {"why": "仅观察"},
        {"why": "Sell 25% of the initial position."},
    ):
        row = review | change
        assert check(row)
        ruled = normalise({"exits": [row]}, stance="hold", action={}, price=100, now=datetime.now(UTC))
        assert ruled["price_checks"][0]["sell_pct"] == 0
        assert not check(row | {"sell_pct": 0})
    assert check(review, holders="触及123.40美元且财报弱于预期才减仓。")
    assert check(review, holders="触及123.40美元，卖出可卖持仓的25%。")


@pytest.mark.parametrize("basis", ["touch", "close"])
def test_failed_breakout_is_not_a_target_at_or_above_the_price(basis):
    target = TARGET | {"basis": basis, "until": ["q.b"]}
    for finding in (
        check(target | {"why": "只有盘中触及或超过、当天收盘又低于该价，才在下一交易日卖出。"}),
        check(target, holders="反弹触及123.40美元但当天收盘回到其下，下一交易日兑现四分之一。"),
        check(target, summary="盘中上探 123.4，收盘未站稳才减仓。"),
        check(target, holders="Sell if it touches $123.40 but closes back below it."),
    ):
        assert any("收盘回落" in problem for problem in finding)


@pytest.mark.parametrize(
    "condition",
    [
        "收盘跌破 81 美元，并且同时出现以下任一情况：财报显示利润下滑，或者业务收缩、暂停。",
        "盈利下滑且收盘跌破81美元才退出。",
        "跌破81.00，同时没有新的利好。",
        "跌破止损位且利润下滑时才卖。",
        "收盘跌破约81美元（前低），并且业务继续萎缩。",
        "放量跌破约81美元才退出。",
        "收盘跌破81美元，且日均成交量低于100万股，才卖出。",
        "周线收盘跌破81。",
        "Close below $81 and earnings weaken.",
        "连续两个交易日收盘跌破81。",
    ],
)
def test_a_condition_cannot_be_lost_even_when_the_action_recreates_the_stop(condition):
    for finding in (
        check(STOP | {"until": ["q.a"]}, condition=condition),
        check(condition=condition, invalidation=81),
    ):
        assert any("附加条件" in problem for problem in finding)


def test_a_real_event_can_gate_a_sale_or_a_price_line_but_not_an_auto_added_live_stop():
    conditional = STOP | {"after": ["q.a"]}
    condition = "收盘跌破81，且财报显示利润下滑才退出。"
    assert not check(conditional, condition=condition)
    assert check(conditional, invalidation=81)
    assert check(STOP | {"after": ["missing.a"]}, invalidation=81)
    sale = dict(kind="sell", after=["q.a"], price=None, sell_pct=50, why="财报确认利润下滑才卖出。")
    assert not check(sale)
    assert check(sale | {"why": "应退出本轮持仓。"})
    assert check(sale | {"why": "退出本轮CHAT持仓。"})
    assert not check(STOP, condition="收盘跌破81美元，同时清仓。")
    assert check(sale | {"why": "利润下滑时只退出短线仓。"})
    assert check(sale | {"why": "核对已有保护后，在可交易时手动确认卖出。"})


@pytest.mark.parametrize(
    "why",
    [
        "仅退出未受有效看跌期权保护的短线仓，长期仓不执行这条价格止损。",
        "只针对本计划买入的部分，核心仓另行处理。",
        "Sell the trading sleeve only.",
        "这一步须人工确认，不能预挂普通卖单。",
        "这里只提醒，不执行止损。",
        "只触发人工复核，不自动清仓。",
        "仅限核实后单列的机动仓，不预授权。",
        "卖掉这一批，其他部分留着。",
        "兑现本轮新增仓的三分之一。",
    ],
)
def test_manual_or_lot_specific_exits_must_stay_out_of_executable_lines(why):
    assert check(STOP | {"why": why})
    assert check(TARGET | {"why": why, "after": ["q.b"]})
    assert not check(holders=why)  # text alone has no execution path


def test_an_event_sale_cannot_erase_a_lot_restriction_in_its_reason_or_outcome():
    sale = dict(kind="sell", after=["q.a"], price=None, sell_pct=50, why="财报确认利润下滑才卖出。")
    restrictions = {}
    assert check(sale | {"why": "退出本轮持仓。"}, restrictions=restrictions)
    assert check(sale, restrictions=restrictions)
    assert not check(sale)
    outcomes = [o | {"then": "退出本轮CHAT持仓。"} if o["key"] == "a" else o for o in EVENT["outcomes"]]
    raw = {"events": [EVENT | {"outcomes": outcomes}], "exits": [sale]}
    plan = normalise(raw, stance="hold", action={}, price=100, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert exit_problems({}, raw, plan)


def test_the_ticket_sizes_a_partial_sale_against_all_shares_and_hold_drops_immediate_buys():
    assert check(TARGET, holders="触及123.40美元，卖出可自由卖出正股的三分之一。")
    assert not check(TARGET, holders="触及123.40美元，卖出持仓的三分之一。")
    assert exit_problems({"stance": "hold"}, {"entries": [{"price": 90}]}, {})
    assert not exit_problems({"stance": "hold"}, {"entries": [{"price": 90, "after": ["q.b"]}]}, {})


def test_equal_prices_on_distinct_branches_have_independent_restrictions():
    manual = STOP | {"after": ["q.a"], "why": "需要人工确认卖出。"}
    if_ok = STOP | {"after": ["q.b"]}
    issues = check(manual, if_ok)
    assert len(issues) == 1 and "s2 stop 81" in issues[0]
    assert "系统核对" in issues[0] and "批准" in issues[0] and "不能写成可执行" in issues[0]
    both = STOP | {"after": ["q.a", "q.b"]}
    assert check(both, condition="收盘跌破81且盈利恶化且融资失败才卖出。")


def test_manual_and_conditional_entries_do_not_generate_immediate_buys_and_until_cancels_event_sale():
    other = asking(None, "融资", "融资是否完成？", "成功", "失败", id="other")
    sale = dict(kind="sell", after=["q.a"], until=["other.a"], price=None, sell_pct=100, why="利润下滑")
    buy = dict(price=690, weight_pct=50, why="条件满足后再买", after=["q.b"])
    for entries in ([], [buy], [buy | {"after": ["missing.a"]}]):
        plan = normalise(
            {"entries": entries, "events": [EVENT, other], "exits": [sale]},
            stance="accumulate",
            action={"entry_low": 670, "entry_high": 690},
            price=700,
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )
        assert not table(plan)["entries"]
        assert bool(table(plan, ["c1.b"])["entries"]) == (entries == [buy])
        assert table(plan, ["c1.a"])["sells"]
        assert not table(plan, ["c1.a", "c2.a"])["sells"]


def test_mutually_cancelled_exits_must_cover_the_case_where_both_events_happen():
    other = asking(None, "融资", "融资是否完成？", "失败", "成功", id="f")
    sale = dict(kind="sell", price=None, sell_pct=100, why="任一发生都全退")
    first = sale | {"after": ["q.a"], "until": ["f.a"]}
    second = sale | {"after": ["f.a"], "until": ["q.a"]}
    raw = {"events": [EVENT, other], "exits": [first, second]}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    draft = normalise(raw, stance="hold", action={}, price=100, now=now)
    assert not table(draft, ["c1.a", "c2.a"])["sells"]
    assert exit_problems({}, raw, draft)
    raw["exits"] = [sale | {"after": ["q.a", "f.a"]}]
    fixed = normalise(raw, stance="hold", action={}, price=100, now=now)
    assert not exit_problems({}, raw, fixed)
    for hits in (["c1.a"], ["c2.a"], ["c1.a", "c2.a"], ["c2.a", "c1.a"]):
        assert len(table(fixed, hits)["sells"]) == 1


def test_a_limit_cannot_enforce_a_lower_bound_at_entry():
    buy = dict(price=67.60, weight_pct=33, why="回落至66.21至67.60美元再确认第一批。", after=["q.b"])
    raw = {"events": [EVENT], "entries": [buy]}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    restrictions = {}
    plan = normalise(raw, stance="hold", action={}, price=100, now=now)
    assert exit_problems({}, raw, plan, restrictions=restrictions)
    buy["why"] = "分批买入区间66.21至67.60美元，先挂第一批。"
    revised = normalise(raw, stance="hold", action={}, price=100, now=now)
    assert not exit_problems({}, raw, revised)
    action = {"non_holders": "复工确认后在随后回落至66.21至67.60美元时买入计划仓位的三分之一。"}
    assert exit_problems({"action": action}, raw, revised)
    assert exit_problems({}, raw, revised, restrictions=restrictions)


def test_distinct_alternatives_and_neighbouring_prices_do_not_become_conditions():
    assert not check(
        STOP,
        TARGET | {"basis": "touch", "why": "反弹遇阻先卖四分之一。"},
        condition="收盘跌破81美元，或者出现严重事故，同时财报显示利润下滑，就认错离场。",
        summary="收盘跌破81卖出，触及123.4先减仓。触及223.4但收盘未站稳，再人工判断。",
        holders="股价跌破181且盈利恶化才卖。未触及止损前不动底仓。",
    )
    assert not check(STOP, TARGET, condition="收盘跌破81，退出未受有效看跌期权保护的全部持仓。")
    assert not check(
        STOP,
        TARGET,
        summary="昨日收盘低于123.40美元。估值中枢为81美元且仍有下修空间。",
        holders="行权价不低于81美元且未到期的看跌保护覆盖部分不重复止损。",
    )
    assert check(STOP | {"sell_pct": 10})
    assert check(STOP, holders="收盘跌破81就把交易性的那部分清掉。")
    assert check(STOP | {"basis": "touch"}, condition="收盘跌破81才退出。")


def test_both_lots_can_be_sold_and_a_separate_buy_or_hold_condition_is_not_a_gate():
    sale = dict(kind="sell", after=["q.a"], price=None, sell_pct=100)
    assert not check(sale | {"why": "交易仓和核心仓都退出，不等反弹。"})
    assert not check(sale | {"why": "退出长期底仓和剩余交易仓。"})
    assert not check(
        TARGET,
        summary="123.4美元先兑现四分之一，只有正式确认且连续两日站稳123.4美元，才转向考虑建仓。",
        holders="若连续三个交易日收在123.4美元以上则保留剩余仓位继续参与上涨。",
    )
    assert check(TARGET, holders="连续两日收在123.4美元以上才卖四分之一，其余继续持有。")


def test_entry_weights_do_not_restrict_the_shares_a_neighbouring_exit_can_sell():
    # SPY: the allocation clause between the two sets of prices was attributed to the stop.
    buys = "确认96、92、88美元三档限价买入，分别占计划新增仓位的34%、33%、33%，"
    stop = "并预授权收盘价≤81美元时退出全部未受保护持仓。"
    manual = "触及123.4、130美元后人工核对，只卖短线仓，不动底仓。"
    restrictions = {}
    assert not check(STOP, summary=buys + stop + manual, restrictions=restrictions)
    assert not check(invalidation=81, holders=buys + stop, restrictions=restrictions)
    assert not check(TARGET, summary=buys + "收盘达到123.4美元时减持总仓位的四分之一。")
    assert not check(STOP, summary="分两批买入，各占计划新增仓位的50%，收盘跌破81美元清仓。")
    assert not check(STOP, summary="收盘跌破81后不再新增仓位，短线仓和底仓全部退出。")
    assert not check(STOP, condition="收盘跌破81，不区分底仓与交易仓，退出全部未受保护持仓。")

    for clause in (
        "收盘价≤81美元时只退出新增仓位。",
        "仅对新增仓位，收盘价≤81美元时止损。",
        "收盘跌破81美元，卖出占计划新增仓位的30%的那部分。",
        "收盘跌破81美元只卖短线仓，不动底仓。",
        "收盘跌破81美元，短线仓和底仓分别处理。",
        "收盘跌破81美元，短线仓全部退出。",
        "收盘跌破81美元，底仓和短线仓都卖出一半。",
        "收盘跌破81美元，不要把底仓和短线仓都卖出。",
        "收盘跌破81美元，只把今天买入的底仓和短线仓都卖出。",
        "收盘跌破81美元，卖出第一批买入占计划新增仓位的30%。",
        "收盘跌破81美元，不再新增仓位，只卖最后一批。",
    ):
        assert any("底仓" in issue for issue in check(STOP, summary=buys + clause))
    assert check(STOP, summary=buys + "收盘跌破81美元且盈利恶化才退出。")
    assert check(STOP, summary=buys + "收盘价≤81美元且盈利恶化才退出。")
    assert check(STOP | {"basis": "touch"}, summary=buys + stop)
    assert check(STOP, summary=buys + "收盘跌破81美元须人工确认。")
    conflict = check(STOP, summary=buys + "收盘跌破81只卖新增仓位。", restrictions=restrictions)
    assert "plan.summary" in conflict[0]
    assert "前一稿" in check(STOP, summary=buys + stop, restrictions=restrictions)[0]
    assert check(STOP | {"price": 80}, invalidation=81, restrictions=restrictions)


@pytest.mark.parametrize("price", [None, 0, -1, 0.000001, float("nan"), float("inf")])
def test_an_invalid_price_cannot_silently_turn_into_an_automatic_stop(price):
    assert check(STOP | {"price": price}, invalidation=81)
    if price is not None:
        assert check(invalidation=price)


def test_invalid_sales_cannot_become_full_or_immediate_sales():
    assert check(TARGET | {"sell_pct": 0})
    assert check(dict(kind="sell", after=["q.a"], price=90, sell_pct=100))
    assert check(dict(kind="sell", after=[], price=None, sell_pct=50))
    restrictions = {}
    assert check(STOP | {"sell_pct": 25}, restrictions=restrictions)
    assert check(invalidation=81, restrictions=restrictions)


def test_a_revision_can_replace_the_price_with_an_event_or_drop_it_for_manual_review():
    restrictions = {}
    condition = "股价收盘跌破81且财报显示利润下滑。"
    assert check(STOP, condition=condition, restrictions=restrictions)
    assert check(invalidation=81, restrictions=restrictions)
    assert not check(STOP | {"after": ["q.a"]}, condition=condition, restrictions=restrictions)
    assert not check(condition=condition, restrictions=restrictions)
    assert not check(STOP)  # an independent draft has no memory of this correction


async def test_reviewer_and_text_only_correction_cannot_suppress_a_missing_condition(engine, monkeypatch):
    engine.store.add_watch("NVDA", "NVDA", None)
    watch = engine.store.watch("NVDA")
    old = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
    base = analysis().model_dump()
    # Only the plan supplies the stop, so a prose edit to the judgment still applies.
    base["action"]["invalidation_price"] = None
    base["plan"]["exits"] = [STOP | {"price": 90}]
    base["if_wrong"]["exit_condition"] = "收盘跌破90，且盈利恶化才卖出。"
    reviews = []
    plans = []

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            fields = schema["properties"]
            if job.task == "draft_check":
                reviews.append(json.loads(user))
                body = {"issues": []}
            elif "edits" in fields:
                body = {"edits": [{"path": "if_wrong.exit_condition", "text": "收盘跌破90。"}], "rewrite": []}
            elif "entries" in fields:
                plans.append(user)
                body = base["plan"]
            else:
                body = {k: base[k] for k in fields}
            return Reply(json.dumps(body, ensure_ascii=False))

    llm = make_llm(Writer("fixture", []))
    monkeypatch.setattr(engine.analyst, "_llm", llm)
    try:
        with pytest.raises(ReviewConflict, match="附加条件"):
            await engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
    finally:
        await llm.close()
    assert len(plans) == 2 and reviews[0]["account_checks"]["requires_plan_rewrite"]
    assert len(reviews) == 2 and reviews[1]["changed"] == ["if_wrong.exit_condition"]
    assert engine.store.latest_advisory("NVDA")["id"] == old["id"]


@pytest.mark.parametrize("clear_fallback", [True, False])
async def test_manual_exit_correction_must_repair_both_sources_of_a_stop(engine, monkeypatch, clear_fallback):
    broker, desk, watch, old = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    await confirmed_for(engine, desk, watch, (await engine.stock("NVDA"))["plan"]["stop"])
    original = engine.store.standing("NVDA")
    base = analysis(stance="hold").model_dump()
    base["action"].update(entry_low=None, entry_high=None, holders="收盘跌破90美元只卖短线仓。")
    base["plan"].update(summary="跌破90仅减短线仓。", exits=[STOP | {"price": 90}])
    reviews, judgments = [], []

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            fields = schema["properties"]
            if job.task == "draft_check":
                reviews.append(json.loads(user))
                body = {"issues": []}  # the reviewer misses the conflict
            elif "edits" in fields:
                body = {"edits": [], "rewrite": ["plan"]}  # the editor misses the fallback
            elif "entries" in fields:
                body = base["plan"] if not reviews else base["plan"] | {"exits": []}
            else:
                body = {k: base[k] for k in fields}
                if "action" in fields:
                    judgments.append(user)
                    if reviews:
                        body["action"] = base["action"] | {"holders": "收盘跌破90后，人工核对并只卖短线仓。"}
                        if clear_fallback:
                            body["action"]["invalidation_price"] = None
            return Reply(json.dumps(body, ensure_ascii=False))

    llm = make_llm(Writer("fixture", []))
    monkeypatch.setattr(engine.analyst, "_llm", llm)
    try:
        run = engine.analyst.analyse(watch, trigger="manual", news_ids=[], web_research=False)
        if clear_fallback:
            saved = await run
            assert saved["id"] != old["id"] and saved["analysis"]["action"]["invalidation_price"] is None
            stock = await engine.stock("NVDA")
            assert stock["plan"]["stop"] is None and stock["ticket"] is None
            assert engine.store.standing_order(original[0]["id"])["status"] == "void"
            assert "人工核对" in saved["analysis"]["action"]["holders"]
            assert not reviews[-1]["rule_findings"]
        else:
            with pytest.raises(ReviewConflict, match="底仓"):
                await run
            assert engine.store.latest_advisory("NVDA")["id"] == old["id"]
            assert engine.store.standing("NVDA") == original
    finally:
        await llm.close()
    assert len(reviews) == len(judgments) == 2
    assert reviews[0]["account_checks"]["requires_judgment_rewrite"]
    assert reviews[1]["draft"]["plan"]["exits"] == []
    assert not broker.sent and not broker.cancelled
