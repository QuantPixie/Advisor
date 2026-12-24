from advisor import wording
from advisor.event_consistency import event_problems


def test_weekly_range_with_a_displaced_decimal_is_sent_back_before_option_comparison():
    outcome = {"key": "a", "price_low": 295, "price_high": 3500}
    plan = {"events": [{"id": "e1", "outcomes": [outcome]}]}
    assert any("e1.a" in issue and "小数点" in issue for issue in event_problems({}, plan))
    outcome["price_high"] = 350
    assert event_problems({}, plan) == []
    outcome.update(price_low=None, price_high=None)
    assert event_problems({}, plan) == []


def test_timely_filing_with_a_confirmed_restatement_cannot_enter_the_lesser_problem_buy_branch():
    judgment = {"if_wrong": {"exit_condition": "正式10-Q确认重述收入或出口违规即退出。"}}
    event = {
        "id": "q",
        "question": "有没有按时补交？补交后有没有内控问题、财务重述或新的调查？",
        "outcomes": [{"key": "a", "label": "补交且无新雷"}, {"key": "b", "label": "按时补交但有问题"}],
    }
    plan = {"events": [event], "entries": [{"after": ["q.b"], "price": 112}], "exits": []}
    assert any("q.b" in issue and "重述" in issue for issue in event_problems(judgment, plan))
    event["outcomes"][1]["label"] = "按时补交，有问题但不涉及财务重述"
    event["outcomes"].append({"key": "c", "label": "确认财务重述"})
    plan["exits"] = [{"after": ["q.c"], "kind": "sell", "sell_pct": 100}]
    assert event_problems(judgment, plan) == []
    plan["entries"][0]["after"].append("q.c")
    assert any("q.c" in issue for issue in event_problems(judgment, plan))
    chinese = event_problems(judgment, plan)
    wording.use("en")
    english = event_problems(judgment, plan)
    assert len(chinese) == len(english) and any("q.c" in issue for issue in english)
