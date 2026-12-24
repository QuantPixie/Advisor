import re
from datetime import date

import pytest

from advisor import wording
from advisor.analytics.plan import sized
from advisor.feasibility import (
    QUOTES,
    Refusal,
    account_facts,
    account_problems,
    advice_shift,
    allowed_advice,
    card_problems,
    equity_capacity,
    review_budget,
)
from advisor.prompts import HOLDING_UNKNOWN, NOT_HELD

TODAY = date(2026, 12, 8)
PROPOSAL = {"options": {"protection": "put", "expiry": "2026-12-14"}}
SIZED = {"entries": [], "targets": [], "stop": {"price": 104}}
CHAIN = [
    {
        "kind": "put",
        "symbol": "NVDA261214P00120000",
        "expiry": "2026-12-14",
        "strike": 120,
        "bid": 2.50,
        "ask": 2.55,
    }
]


def snapshot(shares=40):
    return {
        "as_of": "2026-12-09T02:24:55Z",
        "symbol": "NVDA",
        "market": {"price": 129.89},
        "reader_position": {"shares": shares},
        "coverage": {"account_as_of": "2026-12-09T02:22:01Z", "option_holdings_supported": True},
        "account": {
            "options_level": 3,
            "options_buying_power": 17300,
            "buying_power": 17300,
            "equity": 24197,
        },
        "working_equity_orders": [],
        "working_option_orders": [],
    }


def check(context, proposal=PROPOSAL, sized=SIZED):
    return card_problems(
        proposal, account_facts(context, max_order_pct=50), sized=sized, chain=CHAIN, today=TODAY
    )


@pytest.mark.parametrize("basis", [73.18, None])
def test_review_distinguishes_per_share_cost_total_cost_and_market_value(basis):
    position = {"shares": 4, "cost_basis": basis}
    budget = sized(
        {"entries": [], "stop": None, "targets": []},
        price=70,
        position=position,
        account={"equity": 10000},
        cap_pct=10,
        conviction=50,
    )["budget"]
    shown = review_budget(budget, position)
    assert "held_cost" not in shown and budget["held_cost"] == (basis or 70)
    assert shown["held_cost_per_share"] == basis
    assert shown["held_total_cost"] == (292.72 if basis else None)
    assert shown["held_value"] == 280


def test_nvda_40_shares_cannot_be_recommended_one_protective_put():
    context = snapshot()
    facts = account_facts(context, max_order_pct=50)
    assert facts["shares"] == 40 and facts["protectable_lots"] == facts["callable_lots"] == 0
    assert any("40 股" in p.text and "0 张" in p.text for p in account_problems(PROPOSAL, facts))
    assert check(context) and not check(
        context, {"options": {"protection": "none", "why": "40 股不能买一张保护。"}}
    )
    # One unencumbered whole lot may still buy the exact same quoted put, and only if funded.
    assert not check(snapshot(100))
    poor = snapshot(100)
    poor["account"]["options_buying_power"] = 250
    assert any("购买力" in error.text for error in check(poor))


@pytest.mark.parametrize("unavailable", ["pending", "held", "stale", "unknown"])
def test_a_reserved_lot_or_unavailable_balance_is_not_spendable(unavailable):
    context = snapshot(100)
    if unavailable == "pending":
        context["working_option_orders"] = [
            {"contracts": 2, "filled": 1, "legs": [{"kind": "put", "side": "buy", "intent": "open"}]}
        ]
    elif unavailable == "held":
        context["reader_position"]["options_held"] = [{"kind": "put", "contracts": 1}]
    elif unavailable == "stale":
        context["coverage"]["account_as_of"] = "2026-12-08T23:00:00Z"
    else:
        context["working_option_orders"] = None
    assert check(context)


def test_no_purchased_lot_can_back_a_sale_already_reserved_for_an_equity_exit():
    context = snapshot(160)
    context["working_equity_orders"] = [{"side": "buy"}]  # compact as shown to the model
    actual = [{"side": "buy", "legs": [{"side": "sell", "shares": 100}]}]
    facts = account_facts(context, max_order_pct=50, equity_orders=actual)
    assert facts["free_shares"] == 60 and account_problems({"options": {"sell_calls": True}}, facts)
    # Where the broker itself gives an available count it has already allowed for the order.
    context["replacement_limits"] = {"available_shares": 100}
    assert not account_problems(
        {"options": {"sell_calls": True}}, account_facts(context, max_order_pct=50, equity_orders=actual)
    )


def test_zero_share_price_levels_are_reference_only_and_an_unfunded_buy_is_not_an_order():
    facts = account_facts(snapshot(), max_order_pct=50)
    no_options = {"options": {"protection": "none"}}
    levels = {
        "entries": [
            {"id": "b1", "price": 112, "shares": 0, "value": 0},
            {"id": "b2", "price": None, "shares": 100, "value": 12989},
        ]
    }
    rows = equity_capacity(levels, facts)
    assert [r["executable"] for r in rows] == [False, False] and [r["at_price"] for r in rows] == [
        False,
        True,
    ]
    assert len(issues := card_problems(no_options, facts, sized=levels, chain=[], today=TODAY)) == 1
    assert issues[0][:2] == ("equity", "b2") and "上限" in issues[0].text
    unknown = facts | {"account_current": False}
    assert equity_capacity(levels, unknown)[0]["executable"] is None
    assert not card_problems(no_options, unknown, sized=levels, chain=[], today=TODAY)


def in_both_languages(judge):
    """What ``judge`` returns while the reader's language is Chinese, and while it is English."""
    found = []
    for language in ("zh", "en"):
        wording.use(language)
        found.append(judge())
    return found


def test_no_holding_is_told_apart_from_an_account_that_was_not_read():
    for position, shares in ((NOT_HELD, 0), (HOLDING_UNKNOWN, None)):
        assert account_facts(snapshot() | {"reader_position": position})["shares"] == shares


@pytest.mark.parametrize("case", ["small", "level", "stale", "covered", "quotes", "contracts", "equity"])
def test_the_account_checks_decide_the_same_in_either_language(case):
    context, proposal, chain, levels = snapshot(), PROPOSAL, CHAIN, SIZED
    if case == "level":
        context["account"]["options_level"] = None
    elif case == "stale":
        context["coverage"]["account_as_of"] = None
    elif case == "covered":
        proposal = {"options": {"protection": "none", "sell_calls": True}}
    elif case == "quotes":
        context, chain = snapshot(100), []
    elif case == "contracts":
        context = snapshot(100)
        context["account"]["options_buying_power"] = 250
    elif case == "equity":
        levels = SIZED | {"entries": [{"id": "b2", "price": None, "shares": 100, "value": 12989}]}
    facts = account_facts(context, max_order_pct=50)

    def judge():
        refusals = card_problems(proposal, facts, sized=levels, chain=chain, today=TODAY)
        return refusals, allowed_advice(refusals, equity_capacity(levels, facts), None)

    (chinese, decided), (english, same) = in_both_languages(judge)
    assert chinese and [r[:2] for r in chinese] == [r[:2] for r in english] and decided == same
    assert not any(re.search(r"[\u4e00-\u9fff]", refusal.text) for refusal in english)
    assert all(a.text != b.text for a, b in zip(chinese, english, strict=True))


def test_a_change_in_what_the_account_allows_is_found_in_either_language():
    before = [Refusal("options", "collar", "one"), Refusal("options", QUOTES, "two")]
    after = [Refusal("equity", "b1", "three"), Refusal("replacement", "long_call", "four")]
    row = {"id": "b1", "executable": True, "shares": 100}
    was = allowed_advice(before, [row], {"preferred": "C", "conditional_only": False})
    now = allowed_advice(after, [row | {"executable": False}], {"preferred": None, "conditional_only": True})
    reworded = [refusal._replace(text="the same refusal in other words") for refusal in before]
    assert allowed_advice(reworded, [row], {"preferred": "C", "conditional_only": False}) == was
    chinese, english = in_both_languages(lambda: advice_shift(was, now))
    assert len(chinese) == len(english) == 6 and "正股买入 b1：现在受限" in chinese
    assert "Share purchase b1: now restricted" in english and "Collar: no longer restricted" in english
    assert not re.search(r"[\u4e00-\u9fff]", "".join(english))
    assert in_both_languages(lambda: advice_shift(was, was)) == [[], []]
