"""The rule layers that sit on either side of the model: credibility before, guardrails after."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from conftest import analysis
from pagetext import CHINESE

from advisor import wording
from advisor.analyst import apply_guardrails
from advisor.analytics import cite, newsflow
from advisor.analytics import plan as plan_rules
from advisor.analytics.credibility import find_cluster, manipulation_signals, noise_reason, publisher_tier
from advisor.analytics.fundamentals import holdability, position_cap_pct
from advisor.analytics.ticket import (
    EXTENDED_PAST,
    TIME_IN_FORCE,
    broker_order,
    contract_terms,
    describe,
    describe_option,
    describe_standing,
    draft_order,
    option_order,
    option_standing_ticket,
    price_change,
    standing_problems,
    standing_ticket,
)
from advisor.notify import push_decision
from advisor.prompts import MAX_CHARS, SYSTEM, described, in_force, revised, state
from advisor.schemas import Tranche
from advisor.sources.stream import PACE_SECONDS

GRADE_A = {"grade": "A", "label": "可安心长持", "score": 90}
CALM = {"score": 15, "level": "低"}
MARKET = {"volatility": {"hv60_pct": 30.0}}


def test_publisher_tiers_and_first_party_detection():
    assert publisher_tier("sec", "SEC EDGAR") == (1, True)
    assert publisher_tier("google_news", "Reuters") == (2, False)
    assert publisher_tier("google_news", "The Motley Fool") == (3, False)
    assert publisher_tier("google_news", "GlobeNewswire") == (3, True)
    assert publisher_tier("google_news", "Stock Rocket Daily") == (4, False)


def test_noise_rules_catch_solicitations_and_listicles_but_not_real_news():
    assert (
        noise_reason("Shareholders who lost money in MNTN should contact Wolf Haldenstein") == "律所征集广告"
    )
    assert noise_reason("3 AI Stocks to Buy Before Nvidia Reports") == "荐股软文"
    assert noise_reason("Laser Optics Market to Reach US$ 21.7 Bn by 2031 at 12% CAGR") == "行业报告广告"
    assert noise_reason("Nvidia raises full-year revenue guidance after record quarter") is None
    assert noise_reason("Nvidia to acquire networking startup for $2.1 billion") is None


def test_retellings_of_one_story_share_a_cluster():
    seen = [
        {"id": 7, "cluster_id": 7, "title": "Nvidia raises full-year revenue guidance after record quarter"}
    ]
    assert find_cluster("Nvidia lifts full-year revenue guidance after a record quarter", seen) == 7
    assert find_cluster("Tesla recalls 200,000 vehicles over steering fault", seen) is None


def test_a_stocks_news_is_summed_up_by_story_and_a_retelling_is_not_another_story():
    """The news about a stock in figures: counted by story, each story at its best source, its highest
    importance and the mean lean of its tellings; what the rules filtered out is counted and left out."""

    def told(number: int, story: int | None, tier: int, publisher: str, **more) -> dict:
        row = {"id": number, "cluster_id": story, "tier": tier, "publisher": publisher, "status": "triaged"}
        return row | {"importance": 70, "sentiment": 40, "flags": []} | more

    articles = [
        told(1, 10, 3, "Benzinga"),  # one event, told by three: its source is the best of them
        told(2, 10, 2, "Reuters", sentiment=20),
        told(3, 10, 3, "benzinga", sentiment=None),  # the same outlet twice is one voice; unrated: no say
        told(4, 11, 4, "Stock Rocket Daily", flags=["推广话术"], sentiment=90),
        told(5, None, 3, "", importance=30, sentiment=-60, status="weighed"),  # a story of its own
        told(6, 12, 1, "SEC", importance=None, sentiment=None, status="archived"),
        told(7, 13, 4, "Spam Wire", status="noise"),
    ]

    def judged(number: int, risk: int, news: list[int]) -> dict:
        analysed = {"manipulation": {"risk": risk}}
        return {
            "id": number,
            "created_at": f"2026-12-0{number}",
            "headline": f"研判 {number}",
            "news_ids": news,
        } | {"analysis": analysed}

    view = newsflow.summary(articles, [judged(1, 20, [1]), judged(2, 60, [4]), judged(3, 90, [])])
    assert (view["articles"], view["stories"], view["noise"], view["weighed"]) == (6, 4, 1, 1)
    assert view["sources"] == {1: 1, 2: 1, 3: 1, 4: 1} and view["material"] == 2
    assert view["direction"] == {"up": 2, "flat": 0, "down": 1}  # the filing was not rated: it leans nowhere
    assert (view["corroborated_pct"], view["single_source"], view["promotional"]) == (25, 2, 1)
    # Only analyses a story set off say how far stories could be trusted; a routine review is not one.
    assert view["analysed"] == 2 and view["risk"]["average"] == 40 and view["risk"]["level"] == "中"
    assert view["risk"]["highest"] == {"id": 2, "at": "2026-12-02", "headline": "研判 2", "risk": 60}
    assert "25% 的事件有两家以上在报" in view["reading"] and "1 篇措辞带推广色彩" in view["reading"]
    assert "操纵风险平均 40（中）" in view["reading"]

    quiet = newsflow.summary([], [])
    assert quiet["stories"] == 0 and quiet["corroborated_pct"] is None and quiet["risk"] is None
    assert quiet["reading"] == "近 30 天没有采集到这只股票的新闻。"


def test_manipulation_signals_distinguish_a_promoted_micro_cap_from_a_filed_event():
    promoted = manipulation_signals(
        articles=[
            {"tier": 4, "publisher": "Stock Rocket Daily", "source": "google_news", "flags": ["推广话术"]}
        ],
        market={"price": 1.2, "liquidity": {"dollar_volume_20d": 2e6}},
        market_cap=8e7,
        run_up={"sessions": 3, "return_pct": 60.0, "sigmas": 4.2, "volume_ratio": 6.0},
        filings={"offering_filings_90d": 2},
        has_filing_nearby=False,
    )
    assert promoted["score"] >= 90 and promoted["level"] == "高" and len(promoted["red_flags"]) >= 7

    filed = manipulation_signals(
        articles=[
            {"tier": 1, "publisher": "SEC EDGAR", "source": "sec"},
            {"tier": 2, "publisher": "Reuters", "source": "google_news"},
            {"tier": 3, "publisher": "Benzinga", "source": "alpaca"},
        ],
        market={"price": 180.0, "liquidity": {"dollar_volume_20d": 2e10}},
        market_cap=3e12,
        run_up=None,
        filings={},
        has_filing_nearby=True,
    )
    assert filed["score"] == 0 and filed["filing_backed"] and not filed["red_flags"]


def test_guardrails_withhold_buy_advice_when_the_story_looks_planted():
    risky = analysis(
        manipulation={"risk": 80, "verdict": "可疑", "red_flags": ["单一来源"], "confirm_by": "等公告"}
    )
    result = apply_guardrails(
        risky,
        signals={"score": 70, "level": "较高"},
        holdability=GRADE_A,
        market=MARKET,
        previous=None,
        holding=False,
    )
    assert result["stance"] == "watch" and result["original_stance"] == "buy"
    assert result["manipulation"]["risk"] == 75 and result["importance"] >= 65
    assert result["position_cap_pct"] == 5.0 and result["guardrails"]


def test_guardrails_say_so_when_a_stock_has_only_just_listed():
    quiet = {"score": 0, "level": "低"}
    young = {"history_sessions": 6, "volatility": {"hv60_pct": None, "hv20_pct": None, "hv_recent_pct": 95.0}}
    seasoned = apply_guardrails(
        analysis(conviction=80),
        signals=quiet,
        holdability=GRADE_A,
        market=MARKET,
        previous=None,
        holding=False,
    )
    fresh = apply_guardrails(
        analysis(conviction=80),
        signals=quiet,
        holdability=GRADE_A,
        market=young,
        previous=None,
        holding=False,
    )
    assert seasoned["conviction"] == 80 and seasoned["guardrails"] == []
    assert fresh["conviction"] == 50 and "上市仅 6 个交易日" in fresh["guardrails"][0]
    assert seasoned["model_conviction"] == fresh["model_conviction"] == 80
    assert seasoned["conviction_cap"] is None and fresh["conviction_cap"] == 50
    low = apply_guardrails(
        analysis(conviction=35), signals=quiet, holdability=GRADE_A, market=None, previous=None, holding=False
    )
    assert low["conviction"] == low["model_conviction"] == 35 and low["conviction_cap"] == 50
    assert fresh["position_cap_pct"] < seasoned["position_cap_pct"]  # its wild first days shrink the position


def test_guardrails_cap_advice_by_holdability():
    weak = apply_guardrails(
        analysis(), signals=CALM, holdability={"grade": "E"}, market=MARKET, previous=None, holding=False
    )
    assert weak["stance"] == "watch"
    shaky = apply_guardrails(
        analysis(), signals=CALM, holdability={"grade": "D"}, market=MARKET, previous=None, holding=False
    )
    assert shaky["stance"] == "accumulate"
    sound = apply_guardrails(
        analysis(), signals=CALM, holdability=GRADE_A, market=MARKET, previous=None, holding=False
    )
    assert sound["stance"] == "buy" and not sound["guardrails"]


def test_a_stop_lets_the_ceiling_for_one_stock_rise_to_the_readers_own_and_never_past_the_budget_at_it():
    """The table is the ceiling for one stock where nothing ends the loss. A plan with a stop under what
    is paid ends it, so there the reader's own ceiling stands in for the table's top: graded down as the
    table is, shrunk by wild swings and a doubtful story as before, and never more than the position
    whose stop would cost the account the reader's risk budget. That budget has the last word wherever
    a stop says what a position can lose: a stop far under the price brings the ceiling under the
    table's own, and under the least ceiling the rules know, and it is brought down to a tenth, never up.
    What the reader's budget for the whole account still leaves (``room_pct``) is held to in the same
    way, and with none left nothing more may be bought."""
    assert position_cap_pct("A", 30.0, 10) == 10.0  # the table, as it was
    theirs = {"most_pct": 20.0, "budget_pct": 5.0}
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, **theirs) == 20.0  # the reader's own
    assert position_cap_pct("C", 30.0, 10, at_risk_pct=8.0, **theirs) == 8.0  # graded down as the table is
    assert position_cap_pct("A", 80.0, 60, at_risk_pct=8.0, **theirs) == 6.0  # wild and doubtful: x 0.6 x 0.5
    assert (
        position_cap_pct("A", 30.0, 10, at_risk_pct=40.0, **theirs) == 12.5
    )  # a far stop: 5% is 40% of 12.5%
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=80.0, **theirs) == 6.2  # 6.25: by the budget
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=50.0, budget_pct=5.0) == 10.0  # the table, within it
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=80.0, budget_pct=5.0) == 6.2  # the table is held too
    assert position_cap_pct("E", 90.0, 80, at_risk_pct=95.0, budget_pct=0.4) == 0.4  # under the least ceiling
    receipt: dict = {}
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=40.0, receipt=receipt, **theirs) == 12.5
    assert receipt["held_to_budget"] and receipt["risk_budget_ceiling_pct"] == 12.5
    # The budget for the whole account: what it still leaves is the most this stop may cost.
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, room_pct=1.0, **theirs) == 12.5
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, room_pct=9.0, **theirs) == 20.0  # room to spare
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, room_pct=0.0, **theirs) == 0.0  # none left
    # No stop: the assumed 20% decline and 10% gap give 28% stress, with no raise for protection.
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=None, room_pct=0.0, **theirs) == 0.0
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=None, room_pct=1.4, **theirs) == 5.0
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=None, room_pct=20.0, **theirs) == 10.0
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=None, **theirs) == 10.0  # no stop under what is paid
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, most_pct=10.0, budget_pct=5.0) == 10.0
    assert position_cap_pct("A", 30.0, 10, at_risk_pct=8.0, most_pct=20.0) == 10.0  # no budget, no raise

    # How far the stop lies under what is paid: under the dearest tranche, or under today's price where
    # the plan buys nothing or buys at the market. A stop that is not under it ends no loss.
    stop = {"id": "s1", "price": 90.0}
    tranches = [
        {"id": "b1", "price": 110.0, "weight_pct": 60},
        {"id": "b2", "price": 105.0, "weight_pct": 40},
    ]
    assert plan_rules.at_risk_pct({"entries": tranches, "stop": stop}, price=112.0) == 18.18
    assert plan_rules.at_risk_pct({"entries": [], "stop": stop}, price=100.0) == 10.0
    at_market = [{"id": "b1", "price": None, "weight_pct": 100}]
    assert plan_rules.at_risk_pct({"entries": at_market, "stop": stop}, price=120.0) == 25.0
    assert plan_rules.at_risk_pct({"entries": [], "stop": stop}, price=88.0) is None
    assert plan_rules.at_risk_pct({"entries": tranches, "stop": None}, price=112.0) is None
    assert plan_rules.at_risk_pct({"entries": [], "stop": stop}, price=None) is None

    def judged(most: float | None, grade: dict = GRADE_A, **said) -> dict:
        exposure = {"position": None, "equity": 50_000.0, "budget_pct": 5.0, "options": []}
        draft = analysis(**said)
        draft.plan.entries = [Tranche.model_validate(entry | {"why": "分批买入"}) for entry in tranches]
        return apply_guardrails(
            draft,
            signals=CALM,
            holdability=grade,
            market=MARKET | {"price": 112.0},
            previous=None,
            holding=False,
            exposure=exposure | {"position_max_pct": most},
        )

    # The plan the rules settle on buys at 110 and 105 and stops at 90: 18.18% under what is paid.
    assert (judged(20.0)["position_cap_table_pct"], judged(20.0)["position_cap_pct"]) == (10.0, 20.0)
    assert judged(60.0)["position_cap_pct"] == 27.5  # the budget: 5% of the account is 18.18% of 27.5%
    assert judged(10.0)["position_cap_pct"] == judged(None)["position_cap_pct"] == 10.0
    weak = judged(20.0, {"grade": "D"})  # only fit for a small part: the table's 2 becomes 4
    assert (weak["position_cap_table_pct"], weak["position_cap_pct"]) == (2.0, 4.0)
    unexposed = apply_guardrails(
        analysis(), signals=CALM, holdability=GRADE_A, market=MARKET, previous=None, holding=False
    )
    assert unexposed["position_cap_pct"] == unexposed["position_cap_table_pct"] == 10.0


def test_research_findings_are_tidied_into_a_name_and_a_link():
    tidy = apply_guardrails(
        analysis(
            research=[
                {"claim": "董事会已恢复其职务", "source": "[SEC：8-K](https://www.sec.gov/x.htm)", "url": ""},
                {"claim": "听证定于 12 月 3 日", "source": "参议院银行委员会", "url": "https://senate.gov/h"},
                {"claim": "某网页上的说法", "source": "某网页", "url": "javascript:alert(1)"},
            ]
        ),
        signals=CALM,
        holdability=GRADE_A,
        market=MARKET,
        previous=None,
        holding=False,
    )["research"]
    assert (tidy[0]["source"], tidy[0]["url"]) == ("SEC：8-K", "https://www.sec.gov/x.htm")
    assert tidy[1]["source"] == "参议院银行委员会"
    assert tidy[2]["url"] == ""  # a link is something the reader clicks: a web address or nothing


def test_guardrails_normalise_scenarios_and_flag_a_change_of_view():
    result = apply_guardrails(
        analysis(stance="reduce", importance=30),
        signals=CALM,
        holdability=GRADE_A,
        market=None,
        previous={"stance": "buy"},
        holding=True,
    )
    assert sum(scenario["probability"] for scenario in result["scenarios"]) in (99, 100, 101)
    assert result["stance_changed_from"] == "buy" and result["importance"] == 70
    assert result["conviction"] == 50  # no market data, so conviction is capped


def test_push_rules_respect_mute_quiet_hours_and_cooldown():
    rules = {
        "quiet_enabled": True,
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "timezone": "America/New_York",
        "cooldown_minutes": 30,
    }
    night = datetime(2026, 11, 30, 5, 0, tzinfo=UTC)  # midnight in New York
    noon = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)
    decide = lambda level, moment, **extra: push_decision(  # noqa: E731
        level, rules=rules, muted=extra.get("muted", False), moment=moment, last_push=extra.get("last")
    )
    assert decide("info", noon) is not None
    assert decide("notice", noon) is None
    assert decide("notice", night) == "处于免打扰时段"
    assert decide("urgent", night) is None and decide("digest", night) is None
    assert decide("urgent", noon, muted=True) == "该股票已静音"
    assert (
        decide("notice", noon, last=datetime(2026, 11, 30, 16, 45, tzinfo=UTC)) == "处于同一股票的提醒冷却期"
    )


def advisory(stance: str, **action) -> dict:
    """A stored advisory as the ticket rules see it: entry zone 100-110, invalidation 90, cap 8%."""
    answer = analysis().model_dump()
    answer["action"].update(action)
    return {"stance": stance, "conviction": 75, "analysis": {**answer, "position_cap_pct": 8.0}}


ACCOUNT = {"equity": 100_000.0}
LEVELS = {"levels": {"support": [96.0, 88.0], "resistance": [118.0, 131.0]}, "volatility": {"atr_pct": 2.5}}


def test_drafted_buy_takes_its_price_from_the_entry_zone_and_its_size_from_the_cap():
    inside = draft_order(
        advisory("buy"), quote={"price": 104.9, "ask": 105.0}, market=LEVELS, account=ACCOUNT, position=None
    )
    assert (inside["side"], inside["type"], inside["limit_price"], inside["time_in_force"]) == (
        "buy",
        "limit",
        105.0,
        "gtc",  # exits last only as long as the order carrying them, so it must outlive today
    )
    assert inside["shares"] == 57  # 100000 x 8% x 75% / 105
    assert inside["stop_loss"] == 90.0 and inside["take_profit"] == 120.0  # invalidation; base case top

    above = draft_order(
        advisory("buy"), quote={"price": 125.0, "ask": 125.1}, market=LEVELS, account=ACCOUNT, position=None
    )
    assert above["limit_price"] == 110.0 and above["time_in_force"] == "gtc"  # rests at the top of the zone

    staged = draft_order(
        advisory("accumulate"),
        quote={"price": 109.0, "ask": 109.0},
        market=LEVELS,
        account=ACCOUNT,
        position=None,
    )
    assert staged["limit_price"] == 105.0 and staged["shares"] == 19  # the midpoint, a third of the stake
    assert "拟单" not in describe(staged, "NVDA") and "止损 $90" in describe(staged, "NVDA")


def test_drafted_buy_respects_what_is_already_held_and_admits_what_it_cannot_know():
    nearly_full = {"shares": 70.0, "market_value": 7_400.0}
    topped_up = draft_order(
        advisory("buy"),
        quote={"price": 105.0, "ask": 105.0},
        market=LEVELS,
        account=ACCOUNT,
        position=nearly_full,
    )
    assert topped_up["shares"] == 5  # only the room left under the 8% ceiling

    blind = draft_order(advisory("buy"), quote={"price": 105.0}, market=LEVELS, account=None, position=None)
    assert blind["shares"] is None and any("净值" in warning for warning in blind["warnings"])

    no_levels = draft_order(
        advisory("buy", entry_low=None, entry_high=None, invalidation_price=None),
        quote={"price": 100.0, "ask": 100.0},
        market=LEVELS,
        account=ACCOUNT,
        position=None,
    )
    assert no_levels["limit_price"] == 100.0 and no_levels["stop_loss"] == 96.0  # nearest support below


def test_only_advice_to_act_becomes_an_order():
    quote = {"price": 105.0, "bid": 104.9, "ask": 105.0}
    held = {"shares": 41.0, "market_value": 4_305.0}
    assert draft_order(advisory("watch"), quote=quote, market=LEVELS, account=ACCOUNT, position=held) is None
    assert draft_order(advisory("hold"), quote=quote, market=LEVELS, account=ACCOUNT, position=held) is None
    assert draft_order(advisory("reduce"), quote=quote, market=LEVELS, account=ACCOUNT, position=None) is None

    half = draft_order(advisory("reduce"), quote=quote, market=LEVELS, account=ACCOUNT, position=held)
    assert (half["side"], half["shares"], half["limit_price"]) == ("sell", 21, 104.9)
    assert half["stop_loss"] is None and half["take_profit"] is None  # closing a position needs no exits
    everything = draft_order(advisory("avoid"), quote=quote, market=LEVELS, account=ACCOUNT, position=held)
    assert everything["shares"] == 41.0 and everything["warnings"] == []
    odd = draft_order(
        advisory("avoid"), quote=quote, market=LEVELS, account=ACCOUNT, position={**held, "shares": 41.5}
    )
    assert odd["shares"] == 41 and "零头" in odd["warnings"][0]  # only whole shares can be sold from here
    assert draft_order(advisory("buy"), quote=None, market=LEVELS, account=ACCOUNT, position=None) is None


NOON = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)  # a Monday, midday in New York


def event(name: str, at: str | None, what: str, question: str, *outcomes: tuple[str, int, str], **more):
    """An event as the model writes one: each outcome its name, its likelihood, and what to do then."""
    return {
        "id": name,
        "at": at,
        "when": "",
        "what": what,
        "question": question,
        "outcomes": [
            {
                "key": key,
                "label": label,
                "probability": share,
                "then": then,
                "price_low": None,
                "price_high": None,
            }
            for key, (label, share, then) in zip("abc", outcomes, strict=False)
        ],
        "metric": "none",
        "op": "above",
        "value": 0,
        "after": [],
    } | more


ZONE = {"entry_low": 128.0, "entry_high": 145.0, "invalidation_price": 121.0}
PROPOSED = {
    "summary": "三批建仓",
    "change": "首版计划",
    "entries": [  # out of order, weights not adding up, one of them under the stop
        {"price": 128.0, "weight_pct": 20, "why": "200 日均线"},
        {"price": 145.0, "weight_pct": 30, "why": "前高回踩"},
        {"price": 136.0, "weight_pct": 30, "why": "缺口上沿"},
        {"price": 118.0, "weight_pct": 20, "why": "年内低点"},
    ],
    "exits": [
        {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "close", "why": "跌破则逻辑失效"},
        {"kind": "target", "price": 175.0, "sell_pct": 100, "basis": "touch", "why": "乐观情景"},
        {"kind": "target", "price": 160.0, "sell_pct": 50, "basis": "touch", "why": "基准情景上沿"},
        {"kind": "target", "price": 140.0, "sell_pct": 50, "basis": "touch", "why": "在买入价位之下，不成立"},
    ],
    "events": [
        event(
            "e1",
            "2026-12-03 15:30",
            "财报发布前",
            "浮盈是否超过 5%？",
            ("浮盈超过 5%", 60, "持有过财报"),
            ("不到 5%", 40, "减仓一半"),
            metric="gain_pct",
            value=5,
        ),
        event(
            "e2",
            "2026-12-16",
            "议息会议",
            "会后是否放量下跌？",
            ("放量下跌", 30, "减仓一半"),
            ("没有", 70, "继续持有"),
        ),
        event("e3", "2026-11-20", "已经过去的日子", "？", ("是", 50, ""), ("否", 50, "")),
        event("e4", "2026-12-20", "只有一种结果，不成其为事件", "？", ("只能这样", 100, "")),
    ],
}


def test_a_plan_says_where_to_buy_how_much_and_where_to_get_out():
    plan = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    assert [(entry["id"], entry["price"], entry["weight_pct"]) for entry in plan["entries"]] == [
        ("b1", 145.0, 38),  # highest first, and the three that survive share 100% in their proportions
        ("b2", 136.0, 37),
        ("b3", 128.0, 25),
    ]
    assert plan["stop"] == {"id": "s1", "price": 121.0, "basis": "close", "why": "跌破则逻辑失效"}
    assert "121 及以下的买入价位已去掉" in plan["notes"][0]  # nobody adds to a position under its own stop
    assert [(target["id"], target["price"], target["sell_pct"]) for target in plan["targets"]] == [
        ("t1", 160.0, 50),
        ("t2", 175.0, 100),
    ]
    assert [(row["id"], row["at"], bool(row["check"])) for row in plan["checkpoints"]] == [
        ("c1", "2026-12-03 15:30", True),
        ("c2", "2026-12-16", False),  # a date alone; nothing an indicator could answer
    ]
    assert [step["id"] for step in plan_rules.steps(plan)] == ["b1", "b2", "b3", "s1", "t1", "t2", "c1", "c2"]

    # The model named no tranches: the zone is split, so the reader still has prices and shares of it.
    bare = plan_rules.normalise({}, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    assert [(entry["price"], entry["weight_pct"]) for entry in bare["entries"]] == [
        (145.0, 34),
        (136.5, 33),
        (128.0, 33),
    ]
    assert bare["stop"]["price"] == 121.0 and "分成了 3 批" in bare["notes"][0]
    # The rules withheld the buy: the plan cannot buy either, but a holder keeps the way out.
    held_back = plan_rules.normalise(PROPOSED, stance="watch", action=ZONE, price=150.0, now=NOON)
    assert held_back["entries"] == [] and "买入步骤已去掉" in held_back["notes"][0]
    assert held_back["stop"]["price"] == 121.0 and [row["price"] for row in held_back["targets"]] == [
        160.0,
        175.0,
    ]
    assert plan_rules.changes(bare, plan) == [
        "买入价位：128、136.5、145 → 128、136、145",
        "止盈价位：无 → 160、175",
        "关键事件新增：财报发布前、议息会议",
    ]


def test_a_plan_is_sized_from_the_account_and_each_step_becomes_an_order():
    plan = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    account = {"equity": 100_000.0}
    today = plan_rules.sized(plan, price=150.0, account=account, position=None, cap_pct=8.0, conviction=75)
    assert today["budget"]["target_value"] == 6000.0 and today["budget"]["to_buy"] == 6000.0  # 8% x 75%
    assert [(entry["shares"], entry["value"]) for entry in today["entries"]] == [
        (15, 2175.0),  # 38% of 6,000 at 145
        (16, 2176.0),  # 37% at 136
        (11, 1408.0),  # 25% at 128
    ]
    assert (today["total_shares"], today["average_cost"]) == (42, 137.12)
    assert today["entries"][1]["average_cost"] == 140.35  # after two tranches
    assert (today["stop"]["shares"], today["stop"]["loss"], today["stop"]["loss_pct_of_equity"]) == (
        42,
        -677.0,  # 42 at 121 against the 5,759 paid, not against an average rounded to a cent
        -0.68,
    )
    assert [(target["shares"], target["gain"]) for target in today["targets"]] == [(21, 480.5), (21, 795.5)]

    # What is already held counts towards the planned position.
    holding = {"shares": 20.0, "cost_basis": 140.0, "market_value": 3000.0}
    topped = plan_rules.sized(
        plan, price=150.0, account=account, position=holding, cap_pct=8.0, conviction=75
    )
    assert topped["budget"]["to_buy"] == 3000.0 and [entry["shares"] for entry in topped["entries"]] == [
        7,
        8,
        5,
    ]
    # Once the first tranche is bought, the two still to come keep the sizes the plan gave them...
    first_in = {"shares": 15.0, "cost_basis": 145.0, "market_value": 2250.0}
    sizes = {"price": 150.0, "account": account, "cap_pct": 8.0, "conviction": 75}
    after = plan_rules.sized(plan, position=first_in, settled=frozenset({"b1"}), **sizes)
    assert [entry["shares"] for entry in after["entries"]] == [15, 16, 11] and after["total_shares"] == 42
    assert after["entries"][0]["total_shares"] is None and after["budget"]["deploying"] == 3584.0
    # ...and a tranche passed over is not piled onto the ones below it.
    passed = plan_rules.sized(plan, position=None, settled=frozenset({"b1"}), **sizes)
    assert [entry["shares"] for entry in passed["entries"]] == [15, 16, 11] and passed["total_shares"] == 27
    blind = plan_rules.sized(plan, price=150.0, account=None, position=None, cap_pct=8.0, conviction=75)
    assert blind["entries"][0]["shares"] is None and blind["budget"]["to_buy"] is None

    quote = {"price": 150.0, "bid": 149.9, "ask": 150.1}
    first = plan_rules.step_order({**today["entries"][0], "kind": "buy"}, today, quote=quote, position=None)
    assert (first["side"], first["type"], first["limit_price"], first["shares"]) == (
        "buy",
        "limit",
        145.0,
        15,
    )
    # This plan's stop waits for a close and its targets each sell a part: neither can ride on the buy,
    # which is then a plain limit order and rests for the hours around the session too.
    assert (first["stop_loss"], first["take_profit"], first["time_in_force"]) == (None, None, "gtc_ext")
    assert any("不随这张单挂出" in line and "收盘价" in line for line in first["basis"])
    fallen = {
        "price": 139.0,
        "bid": 138.9,
        "ask": 139.1,
    }  # already under the first tranche: buy at the market's price
    assert (
        plan_rules.step_order({**today["entries"][0], "kind": "buy"}, today, quote=fallen, position=None)[
            "limit_price"
        ]
        == 139.1
    )
    target = plan_rules.step_order(
        {**today["targets"][0], "kind": "target"}, today, quote=quote, position=holding
    )
    assert (target["side"], target["type"], target["limit_price"], target["shares"]) == (
        "sell",
        "limit",
        160.0,
        10,
    )
    stop = plan_rules.step_order({**today["stop"], "kind": "stop"}, today, quote=quote, position=holding)
    assert (stop["type"], stop["limit_price"], stop["time_in_force"], stop["shares"]) == (
        "limit",
        149.9,
        "day",
        20,
    )
    assert "不能提前挂单" in " ".join(
        stop["basis"]
    )  # confirmed by a close, so nothing can rest at the broker
    resting = plan_rules.step_order(
        {**today["stop"], "kind": "stop", "basis": "touch"}, today, quote=quote, position=holding
    )
    assert (resting["type"], resting["stop_price"], resting["limit_price"]) == ("stop", 121.0, None)
    assert plan_rules.step_order({**today["stop"], "kind": "stop"}, today, quote=quote, position=None) is None


def test_every_step_is_one_order_and_what_cannot_rest_together_is_watched_for():
    def table(*exits: dict, held: float = 0.0) -> tuple[dict, dict]:
        proposed = PROPOSED | {"exits": list(exits), "events": []}
        plan = plan_rules.normalise(proposed, stance="accumulate", action=ZONE, price=150.0, now=NOON)
        position = {"shares": held, "cost_basis": 140.0, "market_value": held * 150.0} if held else None
        today = plan_rules.sized(
            plan, price=150.0, account={"equity": 100_000.0}, position=position, cap_pct=8.0, conviction=75
        )
        return today, plan_rules.ways(today, held=held)

    quote = {"price": 150.0, "bid": 149.9, "ask": 150.1}
    stop = {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "touch", "why": "逻辑失效"}
    all_out = {"kind": "target", "price": 175.0, "sell_pct": 100, "basis": "touch", "why": "乐观情景"}
    half_out = {"kind": "target", "price": 160.0, "sell_pct": 50, "basis": "touch", "why": "基准情景"}

    def buy(today: dict) -> dict:
        first = {**today["entries"][0], "kind": "buy"}
        return plan_rules.step_order(first, today, quote=quote, position=None)

    # A buy with the one stop the broker can watch: one order, the stop riding on it.
    today, hows = table(stop)
    assert (buy(today)["stop_loss"], buy(today)["take_profit"]) == (121.0, None)
    assert plan_rules.advance({**today["entries"][0], "kind": "buy"}, today) == {
        "side": "buy",
        "shares": 15,
        "time_in_force": "gtc",
        "stop_loss": 121.0,
        "type": "limit",
        "limit_price": 145.0,
        "extended_pct": plan_rules.EXTENDED_PAST_PCT,  # a touch may come before the open or after the close
    }
    # With the one target that sells everything, the three of them are a bracket: still one order.
    today, hows = table(stop, all_out)
    assert (buy(today)["stop_loss"], buy(today)["take_profit"]) == (121.0, 175.0)
    assert any("两头都由券商盯着" in line for line in buy(today)["basis"])
    # A target that sells a part needs shares an attached stop would be holding: each is its own line.
    today, hows = table(stop, half_out, all_out)
    assert (buy(today)["stop_loss"], buy(today)["take_profit"]) == (None, None)
    assert any("占住止盈要卖的那部分股票" in line for line in buy(today)["basis"])
    assert "stop_loss" not in plan_rules.advance({**today["entries"][0], "kind": "buy"}, today)
    # Nothing held: the buys can rest, each at its price; the sales are watched for.
    assert hows == {"b1": "rest", "b2": "rest", "b3": "rest", "s1": "watch", "t1": "watch", "t2": "watch"}

    # Held, with a stop and two targets: no two of the three can rest at once, so none does.
    today, hows = table(stop, half_out, all_out, held=20.0)
    assert [hows[step] for step in ("s1", "t1", "t2")] == ["watch"] * 3
    # What each sends when its moment comes: a share of what is held then, the stop at the market's price.
    # A target is confirmed for the hours around the session too; a stop, as the plan gives it, is not.
    assert plan_rules.advance({**today["stop"], "kind": "stop"}, today) == {
        "side": "sell",
        "type": "market",
        "sell_pct": 100,
        "time_in_force": "day",
    }
    assert plan_rules.advance({**today["targets"][0], "kind": "target"}, today) == {
        "side": "sell",
        "type": "limit",
        "sell_pct": 50,
        "limit_price": 160.0,
        "time_in_force": "gtc",
        "extended_pct": plan_rules.EXTENDED_PAST_PCT,
    }
    # One that has been dealt with no longer stands in another's way: the last sale can rest.
    assert plan_rules.ways(today, held=20.0, settled=frozenset({"t1", "t2"}))["s1"] == "rest"
    # The one sale a table has rests - unless it waits for a close, which no broker can watch.
    today, hows = table(stop, held=20.0)
    assert hows["s1"] == "rest"
    today, hows = table(stop | {"basis": "close"}, held=20.0)
    assert hows["s1"] == "watch" and buy(today)["stop_loss"] is None
    # A stop whose price has come is not sent as a stop order under the market: it is a sale at the bid.
    holding = {"shares": 20.0, "cost_basis": 140.0}
    today, _ = table(stop, held=20.0)
    step = {**today["stop"], "kind": "stop"}
    resting = plan_rules.step_order(step, today, quote=quote, position=holding)
    come = plan_rules.step_order(step, today, quote=quote, position=holding, due=True)
    assert (resting["type"], resting["stop_price"]) == ("stop", 121.0)
    assert (come["type"], come["limit_price"], come["time_in_force"]) == ("limit", 149.9, "day")


def test_a_plain_limit_order_left_with_the_broker_rests_for_the_hours_around_the_session_too():
    """A limit order with nothing attached is left with the broker good till cancelled and marked for
    the hours before the open and after the close (``plan.RESTING_TIF``), where its price may come as
    well. What carries a stop cannot be so marked - a broker takes neither a stop nor a pair of exits
    for those hours - and rests for the regular session only; so does a stop order itself."""
    quote = {"price": 150.0, "bid": 149.9, "ask": 150.1}
    holding = {"shares": 20.0, "cost_basis": 140.0, "market_value": 3000.0}
    stop = {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "touch", "why": "逻辑失效"}
    all_out = {"kind": "target", "price": 175.0, "sell_pct": 100, "basis": "touch", "why": "乐观情景"}
    half_out = {"kind": "target", "price": 160.0, "sell_pct": 50, "basis": "touch", "why": "基准情景"}

    def lasts(*exits: dict, of: str, position: dict | None = None, **more) -> str:
        proposed = PROPOSED | {"exits": list(exits), "events": []}
        plan = plan_rules.normalise(proposed, stance="accumulate", action=ZONE, price=150.0, now=NOON)
        sizes = {"price": 150.0, "account": {"equity": 100_000.0}, "cap_pct": 8.0, "conviction": 75}
        today = plan_rules.sized(plan, position=position, **sizes)
        step = next(row for row in plan_rules.steps(today) if row["id"] == of)
        return plan_rules.step_order(step, today, quote=quote, position=position, **more)["time_in_force"]

    assert plan_rules.RESTING_TIF == "gtc_ext" and TIME_IN_FORCE["gtc_ext"] == ("gtc", True)
    # A buy at its line with no exit riding on it, and a target: plain limit orders.
    assert lasts(stop, half_out, all_out, of="b1") == "gtc_ext"
    assert lasts(stop, half_out, all_out, of="t1", position=holding) == "gtc_ext"
    # A buy that carries its stop, the stop alone, and a holder's target and stop as one order.
    assert lasts(stop, of="b1") == "gtc"
    assert lasts(stop, half_out, all_out, of="s1", position=holding) == "gtc"
    assert lasts(stop, all_out, of="t1", position=holding) == "gtc"
    # What is sent to be filled now is for the day, as before: a stop whose price has come.
    assert lasts(stop, half_out, all_out, of="s1", position=holding, due=True) == "day"
    # As the broker is asked: good till cancelled, and marked for the extended hours.
    resting = {"side": "buy", "type": "limit", "shares": 15, "limit_price": 145.0, "time_in_force": "gtc_ext"}
    request, problems = broker_order(
        "NVDA", resting, quote=quote, account=ACCOUNT, position=None, market_open=False, max_order_pct=25
    )
    assert problems == [] and (request["time_in_force"], request["extended_hours"]) == ("gtc", True)
    carrying = resting | {"stop_loss": 121.0}
    refused = broker_order(
        "NVDA", carrying, quote=quote, account=ACCOUNT, position=None, market_open=False, max_order_pct=25
    )
    assert refused == ({}, ["盘前盘后订单不能附带止盈止损。"])


def test_a_holders_stop_and_the_one_target_that_sells_everything_rest_together_as_one_order():
    quote = {"price": 150.0, "bid": 149.9, "ask": 150.1}
    holding = {"shares": 20.0, "cost_basis": 140.0, "market_value": 3000.0}
    stop = {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "touch", "why": "逻辑失效"}
    all_out = {"kind": "target", "price": 175.0, "sell_pct": 100, "basis": "touch", "why": "乐观情景"}
    half_out = {"kind": "target", "price": 160.0, "sell_pct": 50, "basis": "touch", "why": "基准情景"}

    def table(*exits: dict) -> dict:
        proposed = PROPOSED | {"exits": list(exits), "events": []}
        plan = plan_rules.normalise(proposed, stance="accumulate", action=ZONE, price=150.0, now=NOON)
        sizes = {"price": 150.0, "account": {"equity": 100_000.0}, "cap_pct": 8.0, "conviction": 75}
        return plan_rules.sized(plan, position=holding, **sizes)

    def order(today: dict, step: dict, kind: str, **more) -> dict:
        return plan_rules.step_order({**step, "kind": kind}, today, quote=quote, position=holding, **more)

    def together(today: dict, **more) -> list[str] | None:
        pair = plan_rules.exits_together(today, **({"held": 20.0, "price": 150.0} | more))
        return pair and [step["id"] for step in pair]

    # Two sales cannot each hold the same shares - but these two are one order at the broker, of which
    # whichever fills cancels the other: both lines rest, and either one is asked about as that order.
    today = table(stop, all_out)
    assert together(today) == ["s1", "t1"]
    hows = plan_rules.ways(today, held=20.0, price=150.0)
    assert (hows["s1"], hows["t1"], hows["b1"]) == ("rest", "rest", "rest")
    pair = order(today, today["targets"][0], "target")
    assert pair == order(today, today["stop"], "stop")
    assert (pair["side"], pair["type"], pair["limit_price"], pair["stop_loss"]) == (
        "sell",
        "limit",
        175.0,
        121.0,
    )
    assert (pair["shares"], pair["time_in_force"], pair["take_profit"], pair["stop_price"]) == (
        20,
        "gtc",
        None,  # the sale's own limit is where profit is taken
        None,
    )
    assert pair["steps"] == ["t1", "s1"]  # the line its limit stands for, then the one its stop does
    said = " ".join(pair["basis"])
    assert "两头数量相同" in said and "一头成交，另一头自动撤销" in said and "全部 20 股" in said
    # It sells what is held today: tranches still to be bought are not in it, and the reader is told.
    assert "只管现在持有的 20 股" in pair["warnings"][0]
    bought = frozenset({"b1", "b2", "b3"})
    assert order(today, today["stop"], "stop", settled=bought)["warnings"] == []

    # What leaves each a line of its own: a target that sells a part, a second target, a stop that
    # waits for a close - and nothing to sell, or less than one whole share of it.
    for exits in ((stop, half_out), (stop, half_out, all_out), (stop | {"basis": "close"}, all_out)):
        apart = table(*exits)
        assert together(apart) is None
        assert set(plan_rules.ways(apart, held=20.0, price=150.0).values()) == {"rest", "watch"}
        assert "steps" not in order(apart, apart["targets"][0], "target")
    assert together(today, held=0.0) is None and together(today, held=0.5) is None
    assert [plan_rules.ways(today, held=0.0, price=150.0)[step] for step in ("s1", "t1")] == ["watch"] * 2

    # It is the sales still to come that count. One of the pair dealt with: the other is the table's
    # one sale, and rests as itself. The part sold at the first target: the stop and the last are a pair.
    assert together(today, settled=frozenset({"t1"})) is None
    alone = order(today, today["stop"], "stop", settled=frozenset({"t1"}))
    assert (alone["type"], alone["stop_price"], alone["stop_loss"]) == ("stop", 121.0, None)
    staged = table(stop, half_out, all_out)
    assert together(staged, settled=frozenset({"t1"})) == ["s1", "t2"]
    last = order(staged, staged["targets"][1], "target", settled=frozenset({"t1"}))
    assert (last["limit_price"], last["stop_loss"], last["shares"], last["steps"]) == (
        175.0,
        121.0,
        20,
        ["t2", "s1"],
    )
    # The line that was dealt with is no part of that order: asked about, it is still only itself.
    sold = order(staged, staged["targets"][0], "target", settled=frozenset({"t1"}))
    assert (sold["limit_price"], sold["stop_loss"], sold["shares"]) == (
        160.0,
        None,
        10,
    ) and "steps" not in sold

    # Once the price has come to either, that one is a sale to make now and no pair can rest.
    assert together(today, price=120.5) is None and together(today, price=175.0) is None
    assert [plan_rules.ways(today, held=20.0, price=120.5)[step] for step in ("s1", "t1")] == ["watch"] * 2
    come = order(today, today["stop"], "stop", due=True)
    assert (come["type"], come["limit_price"], come["time_in_force"]) == ("limit", 149.9, "day")
    # With no price to be had the pair is still offered: the check at the broker has the last word.
    assert together(today, price=None) == ["s1", "t1"]

    # Puts the account holds in the stop's place (invariant 20): the stop is then for the shares they
    # leave out, or asleep - no longer for all that is held, which is what the pair would sell at the
    # broker, puts or no puts. So neither line rests, each is its own order, and the stop's is of
    # the shares no put answers for.
    part = {"contracts": 0.1, "strike": 125.0, "shares": 10, "until": "2026-12-18", "left_out": 10}
    whole = part | {"contracts": 0.2, "shares": 20, "left_out": 0}
    for cover in (part, whole):
        assert together(today, spared=cover) is None
        hows = plan_rules.ways(today, held=20.0, price=150.0, spared=cover)
        assert (hows["s1"], hows["t1"]) == ("watch", "watch")
        own = order(today, today["targets"][0], "target", spared=cover)
        assert "steps" not in own and (own["limit_price"], own["stop_loss"], own["shares"]) == (
            175.0,
            None,
            20,
        )
    spared = order(today, today["stop"], "stop", spared=part)
    assert "steps" not in spared and (spared["type"], spared["shares"], spared["stop_loss"]) == (
        "stop",
        10,
        None,
    )


def test_a_step_is_due_when_its_price_or_its_question_says_so():
    plan = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    by_id = {step["id"]: step for step in plan_rules.steps(plan)}

    def due(step_id: str, price: float, closed: bool = False) -> bool:
        return plan_rules.reached(by_id[step_id], price=price, session_closed=closed)

    assert not due("b2", 137.0) and due("b2", 136.0) and due("b2", 130.0)  # a buy, from above
    assert not due("t1", 159.0) and due("t1", 160.5)  # a target, from below
    assert not due("s1", 120.0) and due("s1", 120.0, closed=True)  # a closing stop waits for the close
    assert not due("c1", 100.0, closed=True)  # a date is not a price

    check = by_id["c1"]["check"]
    evidence = {"quote": {"price": 150.0, "change_pct": -1.2}, "market": {"rsi14": 61.0}}
    assert plan_rules.decide(check, position={"unrealised_pct": 7.4}, **evidence) == (True, 7.4)
    assert plan_rules.decide(check, position={"unrealised_pct": 2.0}, **evidence) == (False, 2.0)
    assert plan_rules.decide(check, position=None, **evidence) is None  # nothing held: nothing to read
    assert plan_rules.checkpoint_time(by_id["c2"]).strftime("%m-%d %H:%M %Z") == "12-16 15:30 EST"
    assert plan_rules.describe(by_id["b2"]) == "第 2 批：136 买入计划仓位的 37%"
    assert plan_rules.describe(by_id["s1"]) == "止损：收盘跌破 121 全部卖出"


def test_a_pushed_price_reaches_a_line_only_by_staying_beyond_it():
    """A pushed price is one trade, and no single trade makes a line due: the price has to be heard
    beyond the line again ``PUSH_HOLD_SECONDS`` later, and not heard back on the near side between."""
    exits = [
        {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "touch", "why": "盘中止损"},
        {"kind": "target", "price": 160.0, "sell_pct": 50, "basis": "touch", "why": "基准情景上沿"},
    ]
    plan = plan_rules.normalise(
        PROPOSED | {"exits": exits}, stance="accumulate", action=ZONE, price=150.0, now=NOON
    )
    by_id = {step["id"]: step for step in plan_rules.steps(plan)}
    hold = plan_rules.PUSH_HOLD_SECONDS
    # Batches come a second apart, each the last trade of its second: two in a row may be one burst.
    assert hold >= 2 * PACE_SECONDS

    def heard(step: dict, *prints: tuple[float, float]) -> list[tuple[float | None, bool]]:
        """What each price, heard at its moment, makes of the line's crossing."""
        told, since = [], None
        for price, at in prints:
            since, held = plan_rules.crossing(step, price=price, since=since, heard=at)
            told.append((since, held))
        return told

    stop = by_id["s1"]
    assert heard(stop, (121.5, 0.0)) == [(None, False)]  # short of the line: nothing is under way
    assert heard(stop, (120.5, 0.0)) == [(0.0, False)]  # one print beyond it opens a crossing, no more
    # However many prints follow within the hold, the line is not reached; at the hold it is.
    assert heard(stop, (120.5, 0.0), (119.0, 1.0), (120.9, hold - 0.1), (121.0, hold)) == [
        (0.0, False),
        (0.0, False),
        (0.0, False),
        (0.0, True),
    ]
    # A thinly traded stock: two prints, a long while apart and nothing between them, are enough.
    assert heard(stop, (120.5, 0.0), (120.5, 600.0))[-1] == (0.0, True)
    # One print back on the near side and the crossing is forgotten: the next one beyond starts afresh.
    assert heard(stop, (120.5, 0.0), (121.01, 1.0), (120.5, 2.0), (120.5, hold + 1.9), (120.5, hold + 2)) == [
        (0.0, False),
        (None, False),
        (2.0, False),
        (2.0, False),
        (2.0, True),
    ]
    # A target is reached from below, a tranche from above, by the same rule.
    assert heard(by_id["t1"], (159.9, 0.0), (160.0, 1.0), (163.0, 1.0 + hold)) == [
        (None, False),
        (1.0, False),
        (1.0, True),
    ]
    assert heard(by_id["b2"], (136.0, 0.0), (135.0, hold))[-1] == (0.0, True)
    # What is not a line judged on a touch is never a pushed price's to reach: a stop that waits
    # for the close, a date, a price that is not one.
    closing = stop | {"basis": "close"}
    assert heard(closing, (100.0, 0.0), (100.0, 10 * hold)) == [(None, False)] * 2
    assert heard(by_id["c1"], (100.0, 0.0), (100.0, 10 * hold)) == [(None, False)] * 2
    assert plan_rules.crossing(stop, price=None, since=0.0, heard=10 * hold) == (None, False)


STAGED = {
    "summary": "听证定方向",
    "change": "首版计划",
    "entries": [
        {"price": 145.0, "weight_pct": 50, "why": "前高回踩", "after": [], "until": ["e1.c"]},
        {"price": 136.0, "weight_pct": 50, "why": "缺口上沿", "after": [], "until": []},
        {"price": None, "weight_pct": 40, "why": "过关后先跟一批", "after": ["e1.a"], "until": []},
        {"price": 130.0, "weight_pct": 30, "why": "回踩再加", "after": ["e1.a", "e1.b"], "until": []},
        {"price": 120.0, "weight_pct": 30, "why": "挂在计划里没有的结果上", "after": ["e9.a"], "until": []},
    ],
    "exits": [
        {"kind": "stop", "price": 121.0, "sell_pct": 100, "basis": "close", "why": "跌破则逻辑失效"},
        {"kind": "target", "price": 175.0, "sell_pct": 100, "basis": "touch", "why": "乐观情景"},
        {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认先降一半"}
        | {"after": ["e1.c"], "until": []},
        {"kind": "sell", "price": None, "sell_pct": 30, "basis": "touch", "why": "没有条件的卖出不是一步"},
        {"kind": "stop", "price": 140.0, "sell_pct": 100, "basis": "close", "why": "过关后上移止损"}
        | {"after": ["e2.a"], "until": []},
        {"kind": "target", "price": 190.0, "sell_pct": 50, "basis": "touch", "why": "过关后的新目标"}
        | {"after": ["e2.a"], "until": []},
    ],
    "events": [  # written out of order: the later one first
        event(
            "e2",
            None,
            "答复期限",
            "答复里有没有新的违规？",
            ("没有新披露", 70, "持有到财报"),
            ("有新披露", 30, "卖掉新加的仓位"),
            when="答复公开后的第一个交易日开盘前",
            after=["e1.a", "e1.b"],
        ),
        event(
            "e1",
            "2026-12-03 15:30",
            "参院听证",
            "听证的结果是哪一种？",
            ("没有新违规", 3, "两批加仓生效"),
            ("没有结论", 4.5, "维持现状"),
            ("确认违规", 2.5, "先卖一半"),
        ),
        event("e5", None, "等它自己", "？", ("甲", 50, ""), ("乙", 50, ""), after=["e5.a"]),
    ],
}


def staged(**rules):
    return plan_rules.normalise(
        STAGED, **({"stance": "accumulate", "action": ZONE, "price": 150.0, "now": NOON} | rules)
    )


def ids(rows):
    return [row["id"] for row in rows]


def test_a_plan_looks_past_the_next_event_and_hangs_each_later_step_on_an_outcome():
    plan = staged()
    first, second = plan["checkpoints"]  # in the order they can come up, whatever order they were written in
    assert (first["id"], first["what"], first["after"]) == ("c1", "参院听证", [])
    assert [(row["key"], row["label"], row["probability"]) for row in first["outcomes"]] == [
        ("a", "没有新违规", 30),
        ("b", "没有结论", 45),  # likelihoods are made to add up to 100
        ("c", "确认违规", 25),
    ]
    assert (second["id"], second["at"], second["after"]) == ("c2", None, ["c1.a", "c1.b"])  # in our numbering
    assert second["when"] == "答复公开后的第一个交易日开盘前"
    # What is live from the start stays where a plan always kept it; what waits for an outcome is apart.
    assert [(row["id"], row["price"], row.get("until")) for row in plan["entries"]] == [
        ("b1", 145.0, ["c1.c"]),
        ("b2", 136.0, None),
    ]
    later = plan["later"]
    assert [(row["id"], row["price"], row["after"]) for row in later["entries"]] == [
        ("b3", None, ["c1.a"]),  # bought at the market once the outcome has come
        ("b4", 130.0, ["c1.a", "c1.b"]),
    ]
    assert [(row["id"], row["price"], row["after"]) for row in later["stops"]] == [("s2", 140.0, ["c2.a"])]
    assert [(row["id"], row["price"]) for row in later["targets"]] == [("t2", 190.0)]
    assert [(row["id"], row["sell_pct"], row["after"]) for row in later["sells"]] == [("r1", 50, ["c1.c"])]
    assert "有 1 个步骤所等的结果不在这份计划的事件里" in plan["notes"][-1]


def test_the_plan_as_it_stands_follows_the_outcomes_that_have_come_true():
    plan = staged()
    start = plan_rules.table(plan)
    assert (ids(start["entries"]), start["stop"]["id"], ids(start["targets"])) == (["b1", "b2"], "s1", ["t1"])
    assert (start["sells"], ids(start["checkpoints"])) == ([], ["c1"])  # the second event is not awaited yet
    assert ids(plan_rules.steps(start)) == ["b1", "b2", "s1", "t1", "c1"]

    passed = plan_rules.table(plan, ["c1.a"])
    assert [(row["id"], row["n"]) for row in passed["entries"]] == [
        ("b3", 1),
        ("b1", 2),
        ("b2", 3),
        ("b4", 4),
    ]
    assert ids(passed["checkpoints"]) == ["c1", "c2"]
    confirmed = plan_rules.table(plan, ["c1.c"])  # the outcome withdraws one tranche and calls for a sale
    assert (ids(confirmed["entries"]), ids(confirmed["sells"]), ids(confirmed["checkpoints"])) == (
        ["b2"],
        ["r1"],
        ["c1"],
    )
    # An outcome's own stop replaces the one before it, and no tranche stays live at or under it.
    raised = plan_rules.table(plan, ["c1.a", "c2.a"])
    assert (raised["stop"]["id"], ids(raised["entries"]), ids(raised["targets"])) == (
        "s2",
        ["b3", "b1"],
        ["t1", "t2"],
    )

    assert plan_rules.moves(start, confirmed) == {
        "adds": [{**plan["later"]["sells"][0], "kind": "sell"}],
        "drops": [{**start["entries"][0], "kind": "buy"}],
    }
    assert plan_rules.way_to(plan, "c2.b", []) == ["c2.b", "c1.a"]  # the first outcome that leads to it
    assert plan_rules.way_to(plan, "c2.b", ["c1.b"]) == ["c2.b"]
    assert plan_rules.way_to(plan, "c2.b", ["c1.c"]) is None  # every way to it is closed
    assert plan_rules.way_to(plan, "c1.a", ["c1.b"]) is None  # the event already has its outcome

    judged = {"status": "due", "verdict": {"answer": "b"}}
    assert plan_rules.happened(
        plan, {"c1": judged, "c2": {"status": "done", "verdict": {"answer": "a"}}}
    ) == [
        "c1.b",
        "c2.a",
    ]
    lost = {
        "c1": {"status": "due", "verdict": {"answer": "c"}},
        "c2": {"status": "done", "verdict": {"answer": "a"}},
    }
    assert plan_rules.happened(plan, lost) == [
        "c1.c"
    ]  # an event that could not have come up counts for nothing
    assert plan_rules.happened(plan, {"c1": {"status": "skipped", "verdict": {"answer": "a"}}}) == []
    assert plan_rules.happened(plan, {"c1": {"status": "due", "verdict": {"answer": "unclear"}}}) == []


def test_an_event_with_several_ways_to_it_is_awaited_until_the_last_of_them_is_closed():
    """Rule: the page calls an outcome impossible only where no way written for it is left."""
    ways = {
        "c1": [],
        "c2": ["c1.a"],
        "c3": [],
        "c4": ["c2.a", "c3.a"],
        "c5": ["c6.a"],
        "c6": ["c5.a", "c3.b"],
    }
    plan = {"checkpoints": [{"id": key, "after": after} for key, after in ways.items()]}
    assert plan_rules.way_to(plan, "c4.a", []) == ["c4.a", "c2.a", "c1.a"]  # the first way written for it
    # The first event of that way came out otherwise. The second way is still open.
    assert plan_rules.way_to(plan, "c4.a", ["c1.b"]) == ["c4.a", "c3.a"]
    assert plan_rules.way_to(plan, "c4.a", ["c1.b", "c3.a"]) == ["c4.a"]
    assert plan_rules.way_to(plan, "c4.a", ["c1.b", "c3.b"]) is None
    # Two events that wait for each other lead nowhere by themselves.
    assert plan_rules.way_to(plan, "c5.a", []) == ["c5.a", "c6.a", "c3.b"]
    assert plan_rules.way_to(plan, "c5.a", ["c3.a"]) is None


def test_what_the_rules_withheld_no_outcome_brings_back_but_a_wait_may_end_in_a_buy():
    # The analyst's own "wait" or "reduce": nothing to buy now, but an outcome may change that -
    # sold down before a hearing, bought back if it passes quietly.
    for own in (staged(stance="watch"), staged(stance="reduce")):
        assert own["entries"] == [] and ids(own["later"]["entries"]) == ["b1", "b2"]
        assert ids(plan_rules.table(own, ["c1.a"])["entries"]) == ["b1", "b2"]
    refused = staged(stance="watch", withheld=True)
    assert refused["entries"] == [] and refused["later"]["entries"] == []
    assert "以某个结果为条件的买入步骤也已去掉" in " ".join(refused["notes"])
    assert ids(refused["later"]["sells"]) == ["r1"]  # the ways out stay


def test_where_the_price_would_be_after_an_outcome_is_kept_as_a_range_or_not_at_all():
    hearing = event(
        "e1", "2026-12-03 15:30", "听证", "哪一种？", ("确认违规", 25, "先卖一半"), ("澄清", 75, "")
    )
    spans = (
        ({"price_low": 120, "price_high": 140}, (120.0, 140.0)),
        ({"price_low": 140.0, "price_high": 120.0}, (120.0, 140.0)),  # the wrong way round: put right
        ({"price_low": 120, "price_high": None}, (None, None)),  # half a range says nothing
        ({"price_low": 0, "price_high": 140}, (None, None)),
        ({"price_low": "about 120", "price_high": 140}, (None, None)),
    )
    for said, kept in spans:
        told = hearing | {"outcomes": [hearing["outcomes"][0] | said, hearing["outcomes"][1]]}
        plan = plan_rules.normalise(
            STAGED | {"events": [told]}, stance="hold", action=ZONE, price=150.0, now=NOON
        )
        first, second = plan["checkpoints"][0]["outcomes"]
        assert (first["price_low"], first["price_high"]) == kept
        assert (second["price_low"], second["price_high"]) == (None, None)  # the analyst gave none


def test_what_the_analyst_says_of_options_is_kept_as_a_choice_and_never_as_a_contract():
    said = {"protection": "put", "expiry": "2026-12-18", "sell_calls": True, "sell_puts": False}
    said |= {"buy_calls": True}
    said |= {"why": "听证前买保护", "contract": "NVDA261218P00102500", "quantity": 2}

    def options(**words):
        return plan_rules.normalise(
            STAGED | {"options": said | words}, stance="hold", action=ZONE, price=150.0, now=NOON
        )["options"]

    # How long the protection lasts is the analyst's to choose; a strike or a quantity is not its to name.
    assert options() == {
        "protection": "put",
        "expiry": "2026-12-18",
        "sell_calls": True,
        "sell_puts": False,
        "buy_calls": True,
        "why": "听证前买保护",
    }
    assert options(expiry="听证之后那个周五")["expiry"] is None  # not a day: the rules pick one
    odd = options(protection="straddle")  # a use nobody offers is no use
    assert (odd["protection"], odd["expiry"]) == ("none", None)
    assert staged()["options"] == {
        "protection": "none",
        "expiry": None,
        "sell_calls": False,
        "sell_puts": False,
        "buy_calls": False,
        "why": "",
    }


def test_steps_an_outcome_calls_for_at_once_are_sized_and_priced_at_the_market_and_never_due_by_price():
    plan = staged()
    after = plan_rules.table(plan, ["c1.a"])
    today = plan_rules.sized(
        after, price=150.0, account={"equity": 100_000.0}, position=None, cap_pct=8.0, conviction=75
    )
    market_buy = today["entries"][0]
    assert (market_buy["id"], market_buy["price"]) == ("b3", None) and market_buy["shares"] > 0
    assert (
        market_buy["value"] == market_buy["shares"] * 150.0
    )  # today's price stands in for the one it has not got
    quote = {"price": 150.0, "bid": 149.9, "ask": 150.1}
    bought = plan_rules.step_order({**market_buy, "kind": "buy"}, today, quote=quote, position=None)
    assert (bought["side"], bought["limit_price"], bought["stop_loss"]) == ("buy", 150.1, None)
    assert "按市价买入计划仓位的 40%" in bought["basis"][0]
    assert plan_rules.step_order({**market_buy, "kind": "buy"}, today, quote={}, position=None) is None

    holding = {"shares": 21.0, "cost_basis": 140.0, "market_value": 3150.0}
    confirmed = plan_rules.sized(
        plan_rules.table(plan, ["c1.c"]),
        price=150.0,
        account=None,
        position=holding,
        cap_pct=8.0,
        conviction=75,
    )
    sale = {**confirmed["sells"][0], "kind": "sell"}
    assert sale["shares"] == 10  # half of what is held, in whole shares
    sold = plan_rules.step_order(sale, confirmed, quote=quote, position=holding)
    assert (sold["side"], sold["type"], sold["limit_price"], sold["shares"], sold["time_in_force"]) == (
        "sell",
        "limit",
        149.9,
        10,
        "day",
    )
    assert (
        plan_rules.step_order(sale, confirmed, quote=quote, position=None) is None
    )  # nothing held, nothing to sell
    for step in (sale, {**market_buy, "kind": "buy"}):  # they wait for an outcome, not for a price
        assert not plan_rules.reached(step, price=1.0, session_closed=True)
    assert (
        plan_rules.describe({**market_buy, "kind": "buy"}) == "第 1 批：按市价买入计划仓位的 40%（约 9 股）"
    )
    assert plan_rules.describe(sale) == "卖出持仓的 50%"
    assert plan_rules.describe({**plan["checkpoints"][1], "kind": "checkpoint"}) == (
        "答复期限（答复公开后的第一个交易日开盘前）：答复里有没有新的违规？"
    )


def test_a_plan_written_before_events_had_named_outcomes_still_reads_as_one():
    old = {
        "summary": "旧计划",
        "change": "首版计划",
        "entries": [{"id": "b1", "price": 145.0, "weight_pct": 100, "why": ""}],
        "stop": {"id": "s1", "price": 121.0, "basis": "close", "why": ""},
        "targets": [],
        "checkpoints": [
            {"id": "c1", "at": "2026-12-03 15:30", "what": "财报", "question": "超预期吗？", "if_yes": "持有"}
            | {"if_no": "减仓一半", "check": None}
        ],
        "notes": [],
    }
    table = plan_rules.table(old)
    assert (ids(table["entries"]), table["stop"]["id"], table["sells"]) == (["b1"], "s1", [])
    (asked,) = table["checkpoints"]
    assert [(row["key"], row["label"], row["then"]) for row in asked["outcomes"]] == [
        ("yes", "是", "持有"),
        ("no", "否", "减仓一半"),
    ]
    assert plan_rules.happened(old, {"c1": {"status": "due", "verdict": {"answer": "no"}}}) == ["c1.no"]
    told = plan_rules.outline(
        staged(), {"c1": {"status": "due", "verdict": {"answer": "b"}}, "b1": {"status": "done"}}
    )
    assert {row["id"]: row["status"] for row in told["steps"]}["b1"] == "done"
    assert [(row["id"], row["status"], row["outcome"]) for row in told["events"]] == [
        ("c1", "due", "b"),
        ("c2", "waiting", None),
    ]
    # What was said of options goes with it, in plain words; a plan from before that has nothing to say.
    weighed = staged() | {
        "options": {"protection": "put", "expiry": "2026-12-18", "why": "听证前买保护[d:options]"}
    }
    assert plan_rules.outline(weighed)["options"]["why"] == "听证前买保护"
    assert "options" not in plan_rules.outline(old)
    first = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    assert plan_rules.changes(first, staged())[-2:] == [
        "关键事件新增：参院听证、答复期限",
        "关键事件移除：财报发布前、议息会议",
    ]


def test_a_new_plan_says_which_events_it_changed_and_nothing_where_none_did():
    def awaiting(*events, outcomes=("通过", "否决"), **later):
        """A plan by its events alone, numbered by their place as a plan numbers them."""
        named = [{"key": key, "label": label} for key, label in zip("abc", outcomes, strict=False)]
        rows = [
            {"id": f"c{n}", "at": at, "what": what, "outcomes": named}
            for n, (what, at) in enumerate(events, 1)
        ]
        return {"entries": [], "stop": None, "targets": [], "checkpoints": rows, "later": later}

    hearing, ruling, report = ("参院听证", "2026-12-03 15:30"), ("法院裁决", None), ("季度财报", "2027-01-28")
    before = awaiting(hearing, ruling)
    # The same events counted in another order are the same events, however many there are.
    assert plan_rules.changes(before, awaiting(ruling, hearing)) == []
    assert plan_rules.changes(before, awaiting(hearing, report)) == ["关键事件更换：法院裁决 → 季度财报"]
    assert plan_rules.changes(before, awaiting(hearing, ruling, report)) == ["关键事件新增：季度财报"]
    assert plan_rules.changes(before, awaiting()) == ["关键事件移除：参院听证、法院裁决"]
    # A date is part of the news, and one that becomes known is said as such.
    assert plan_rules.changes(before, awaiting(("参院听证", "2026-12-09"), ("法院裁决", "2027-01-15"))) == [
        "关键事件改期：参院听证（12-03 15:30 → 12-09）、法院裁决（日期待定 → 01-15）"
    ]
    assert plan_rules.changes(awaiting(report), awaiting(("季度财报", "2026-01-28"))) == [
        "关键事件改期：季度财报（2027-01-28 → 2026-01-28）"
    ]
    # Two events of one name are told apart by their dates.
    twice = awaiting(report, ("季度财报", "2027-04-29"))
    assert plan_rules.changes(twice, awaiting(report)) == ["关键事件移除：季度财报"]

    # What an outcome calls for is compared under the event it belongs to, whatever number that has now.
    sale = {"id": "r1", "price": None, "sell_pct": 50}
    held = awaiting(hearing, ruling, sells=[sale | {"after": ["c1.b"]}])
    assert plan_rules.changes(held, awaiting(ruling, hearing, sells=[sale | {"after": ["c2.b"]}])) == []
    assert plan_rules.changes(held, awaiting(ruling, hearing, sells=[sale | {"after": ["c1.b"]}])) == [
        "事件应对调整：法院裁决、参院听证"
    ]
    assert plan_rules.changes(held, before) == ["事件应对调整：参院听证"]
    # Two events of one name do not answer for each other.
    first, second = (
        awaiting(*twice_named, sells=[sale | {"after": [ref]}])
        for twice_named, ref in (
            ((report, ("季度财报", "2027-04-29")), "c1.b"),
            ((report, ("季度财报", "2027-04-29")), "c2.b"),
        )
    )
    assert plan_rules.changes(first, second) == ["事件应对调整：季度财报"]
    assert plan_rules.changes(first, awaiting(report, ("季度财报", "2027-04-29"))) == [
        "事件应对调整：季度财报"
    ]

    # An outcome is known by its name. The letter it stands under only counts its place.
    def sold_on(letter, *outcomes):
        return awaiting(ruling, outcomes=outcomes, sells=[sale | {"after": [f"c1.{letter}"]}])

    rejected = sold_on("b", "通过", "否决")
    responses = ["事件应对调整：法院裁决"]
    assert plan_rules.changes(rejected, sold_on("a", "否决", "通过")) == []
    assert plan_rules.changes(rejected, sold_on("b", "否决", "通过")) == responses
    assert plan_rules.changes(rejected, sold_on("a", "否决", "延期")) == []
    assert plan_rules.changes(rejected, sold_on("b", "获准", "驳回")) == []  # named anew, in their order
    assert plan_rules.changes(rejected, sold_on("a", "获准", "驳回")) == responses
    assert plan_rules.changes(rejected, sold_on("c", "通过", "否决", "延期")) == responses


def test_the_title_of_an_alert_names_both_events_and_never_half_a_price():
    prices = "止盈价位：128.5、136.25、145.75、151.5 → 126.5、134.25、143.75、149.5"
    assert plan_rules.in_title(prices) == prices and len(prices) > 44
    short = "关键事件更换：法院裁决 → 季度财报"
    assert plan_rules.in_title(short) == short
    # One event for another: both are named, and a short name leaves its room to the long one.
    swapped = plan_rules.in_title("关键事件更换：" + "甲" * 30 + " → " + "乙" * 30)
    assert swapped == "关键事件更换：" + "甲" * 16 + "… → " + "乙" * 16 + "…"
    assert plan_rules.in_title("关键事件更换：" + "甲" * 40 + "（估算日期） → 乙") == (
        "关键事件更换：" + "甲" * 32 + "… → 乙"
    )
    # A name may hold a figure of its own.
    listed = "关键事件新增：" + "丙" * 27 + "、收盘跌破143.75美元"
    assert plan_rules.in_title(listed) == "关键事件新增：" + "丙" * 27 + "、收盘跌破…"
    dated = plan_rules.in_title(
        "关键事件改期：" + "丁" * 20 + "（12-03 15:30 → 12-09）、戊（日期待定 → 01-15）"
    )
    assert dated == "关键事件改期：" + "丁" * 20 + "（12-03 15:30…"
    results, meeting = "Third-quarter results and guidance call", "Annual meeting of shareholders in Boston"
    assert plan_rules.in_title(f"Key event replaced: {results} → {meeting}") == (
        "Key event replaced: Third-quarter results and guida… → Annual meeting of shareholders…"
    )


def test_a_plan_issued_again_inherits_what_was_done_and_what_had_happened():
    before = staged()
    dealt = {
        "b1": {"status": "done", "settled_at": "2026-12-01T15:00:00Z"},  # bought at 145
        "t1": {"status": "skipped", "settled_at": None},
        "b2": {"status": "due"},  # reached, not dealt with: the watch will find that again by itself
    }
    again = plan_rules.carried(before, staged(), dealt)
    assert again == {
        "b1": {"status": "done", "settled_at": "2026-12-01T15:00:00Z"},
        "t1": {"status": "skipped", "settled_at": None},
    }
    # The hearing had its outcome, and the sale that outcome calls for had been made.
    judged = {"status": "due", "due_at": "2026-12-03T20:31:00Z", "told_at": "2026-12-03T20:31:00Z"}
    judged |= {"settled_at": None, "verdict": {"answer": "c", "by": "模型", "reasoning": "公告确认。"}}
    happened = {"c1": judged, "r1": {"status": "done", "settled_at": "2026-12-03T20:40:00Z"}}
    again = plan_rules.carried(before, staged(), happened)
    assert (again["c1"]["status"], again["c1"]["verdict"]["answer"]) == ("due", "c")
    assert again["r1"]["status"] == "done"  # dealt with before, so not asked for a second time
    assert plan_rules.carried(before, staged(), {"c1": judged})["r1"] == {"status": "due"}  # still to be made

    # A plan that moved the tranche and renamed the outcomes starts those afresh; a reminder is not repeated.
    moved = dict(STAGED) | {"entries": [dict(STAGED["entries"][0], price=143.0), *STAGED["entries"][1:]]}
    renamed = [dict(STAGED["events"][0]), dict(STAGED["events"][1])]
    renamed[1]["outcomes"] = [dict(row, label=f"新说法{row['key']}") for row in renamed[1]["outcomes"]]
    changed = plan_rules.normalise(
        moved | {"events": renamed}, stance="accumulate", action=ZONE, price=150.0, now=NOON
    )
    assert set(plan_rules.carried(before, changed, dealt | {"c1": judged})) == {"t1"}
    reminded = {"c1": {"status": "waiting", "reminded_at": "2026-12-03T20:16:00Z"}}
    assert plan_rules.carried(before, staged(), reminded) == {"c1": {"reminded_at": "2026-12-03T20:16:00Z"}}


def test_a_stop_that_spoke_and_waits_again_under_puts_has_spoken_in_the_plan_after_it_too():
    """Invariant 20: once a stop has spoken the plan buys nothing more (``plan.spoken``) - its price
    came, it was carried out, or it was either and waits again while puts answer for every share
    held. A stop set back like that is handed on as one that has spoken, to a plan that has the
    stop again at its price and to no other."""
    before = staged()
    unsaid = ({}, {"status": "waiting"}, {"status": "skipped"}, {"status": "waiting", "verdict": {}})
    assert not any(plan_rules.spoken(before, {"s1": state}) for state in unsaid)
    assert not plan_rules.spoken(before, {}) and not plan_rules.spoken(before, {"b1": {"status": "done"}})
    assert all(plan_rules.spoken(before, {"s1": {"status": status}}) for status in ("due", "done"))
    back = {"status": "waiting", "settled_at": None, "verdict": plan_rules.SPOKEN}
    assert plan_rules.spoken(before, {"s1": back})
    assert plan_rules.carried(before, staged(), {"s1": back}) == {"s1": {"verdict": plan_rules.SPOKEN}}
    # Carried out since, it is handed on as any step dealt with is. A stop at another price starts afresh.
    done = back | {"status": "done", "settled_at": "2026-12-01T15:00:00Z"}
    assert plan_rules.carried(before, staged(), {"s1": done}) == {
        "s1": {"status": "done", "settled_at": "2026-12-01T15:00:00Z"}
    }
    lower = dict(STAGED) | {"exits": [dict(STAGED["exits"][0], price=119.0), *STAGED["exits"][1:]]}
    moved = plan_rules.normalise(lower, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    assert moved["stop"]["price"] == 119.0 and plan_rules.carried(before, moved, {"s1": back}) == {}


def test_an_order_confirmed_in_advance_goes_on_only_while_the_new_plan_keeps_its_step_on_the_same_terms():
    before = staged()

    def confirmed(step_id: str, branch: str = "due", side: str = "sell", **ticket):
        return {"step_id": step_id, "branch": branch, "ticket": {"side": side, **ticket}}

    def variant(**parts):
        return plan_rules.normalise(
            dict(STAGED) | parts, stance="accumulate", action=ZONE, price=150.0, now=NOON
        )

    def exits(change: dict[int, dict]) -> dict:
        return {"exits": [row | change.get(place, {}) for place, row in enumerate(STAGED["exits"])]}

    def under(plan, order, earlier=before, **more):
        return plan_rules.inherited(order, earlier, plan, **({"was": [], "now": []} | more))

    # Issued again as it was, the plan keeps every one of them: each under the step it was confirmed for.
    again = staged()
    buy, stop, target = confirmed("b1", side="buy"), confirmed("s1"), confirmed("t1")
    halve, follow = confirmed("c1", "c"), confirmed("c1", "a", side="buy")
    assert [under(again, order) for order in (buy, stop, target)] == [
        ("b1", "due"),
        ("s1", "due"),
        ("t1", "due"),
    ]
    assert (under(again, halve), under(again, follow)) == (("c1", "c"), ("c1", "a"))
    # The ids are the new plan's: an event that now comes second is the second, and the order follows it.
    jobs = event("e0", "2026-12-02 08:30", "就业数据", "强于预期吗？", ("强", 50, ""), ("弱", 50, ""))
    assert under(variant(events=[*STAGED["events"], jobs]), halve) == ("c2", "c")

    # A line that moved, is judged another way or sells another share is another line: the order is
    # void, and the reason says what changed.
    def entries(change: dict) -> dict:
        return {"entries": [STAGED["entries"][0] | change, *STAGED["entries"][1:]]}

    assert under(variant(**entries({"price": 143.0})), buy) == (
        "新计划里没有 145 这一档买入（现在的买入价位：143、136）"
    )
    assert "新计划不再买入" in under(staged(stance="watch"), buy)
    assert under(variant(**exits({0: {"price": 125.0}})), stop) == "止损位变了：121 → 125"
    assert under(variant(**exits({0: {"basis": "touch"}})), stop) == (
        "止损线 121 的判断方式变了：收盘价确认 → 盘中触及"
    )
    assert under(variant(**exits({1: {"sell_pct": 50}})), target) == "止盈线 175 的卖出比例变了：100% → 50%"
    assert under(variant(**exits({1: {"price": 180.0}})), target) == (
        "新计划里没有 175 这一档止盈（现在的止盈价位：180）"
    )
    # What did not touch the order's own line leaves it alone: another target, a stop that moved.
    assert under(variant(**exits({1: {"price": 180.0}})), stop) == ("s1", "due")
    assert under(variant(**exits({0: {"price": 125.0}})), target) == ("t1", "due")
    assert under(variant(**exits({0: {"price": 125.0}})), buy) == ("b1", "due")

    # A buy goes on while its tranche is worth most of what it was - conviction a few points lower is
    # no new plan - and not once it has shrunk by more than a fifth.
    assert plan_rules.KEPT_SIZE == 0.8
    assert [under(again, buy, resized=size) for size in (0.85, 1.6)] == [("b1", "due")] * 2
    assert under(again, buy, resized=0.7) == "145 这一批买入在新计划里比你确认时少了约 30%"
    third = {"price": 148.0, "weight_pct": 50, "why": "更高一档", "after": [], "until": []}
    spread = variant(entries=[third, *STAGED["entries"]])  # three tranches where there were two
    assert [(row["id"], row["price"], row["weight_pct"]) for row in spread["entries"]][1] == ("b2", 145.0, 33)
    assert "少了约 34%" in under(spread, buy) and under(spread, buy, resized=1.3) == ("b2", "due")
    # A buy that takes the stop along is confirmed with that stop: where the stop a buy can carry has
    # moved, or can no longer go with it, the order would rest it at the wrong place.
    carrying = variant(**exits({0: {"basis": "touch"}}))  # an intraday stop, one target for everything
    bracket = confirmed("b1", side="buy", stop_loss=121.0)
    moved_stop = variant(**exits({0: {"basis": "touch", "price": 123.0}}))
    assert under(carrying, bracket, earlier=carrying) == ("b1", "due")
    assert under(moved_stop, bracket, earlier=carrying) == "145 随买单挂出的止损变了：121 → 123"
    assert under(moved_stop, buy, earlier=carrying) == ("b1", "due")  # this one carries no stop
    assert under(again, bracket, earlier=carrying) == "145 新计划的止损不再随买单一起挂出"

    # An order for an outcome goes on while the same event is awaited, asks the same question, has an
    # outcome of that name, and that outcome still calls for the same on the order's side.
    hearing = STAGED["events"][1]

    def events(**change) -> dict:
        return {"events": [STAGED["events"][0], hearing | change, STAGED["events"][2]]}

    assert under(variant(**events(at="2026-12-04 15:30")), halve) == (
        "“参院听证”的时间变了：2026-12-03 15:30 → 2026-12-04 15:30"
    )
    assert under(variant(**events(what="众院听证")), halve) == "新计划里没有“参院听证”这件事"
    assert under(variant(**events(question="有没有新违规？")), halve).startswith("“参院听证”要回答的问题变了")
    # Even an unchanged fallback label can have a different meaning when its sibling test changes.
    changed_evidence = [
        row | {"evidence": "只有正式文件同时确认两项才成立"} if row["key"] == "a" else row
        for row in hearing["outcomes"]
    ]
    revised = variant(**events(outcomes=changed_evidence))
    assert "判定结果所需的证据变了" in under(revised, halve)
    assert under(revised, halve, earlier=revised) == ("c1", "c")
    judged = {"c1": {"status": "due", "verdict": {"answer": "c"}}}
    assert "c1" not in plan_rules.carried(before, revised, judged)
    renamed = [dict(row, label="坐实违规") if row["key"] == "c" else row for row in hearing["outcomes"]]
    assert "没有“确认违规”这个结果" in under(variant(**events(outcomes=renamed)), halve)
    assert under(variant(**exits({2: {"sell_pct": 100}})), halve) == (
        "“参院听证”的结果“确认违规”之后要做的变了：卖出持仓的 50% → 卖出持仓的 100%"
    )
    assert under(variant(**exits({2: {"after": ["e1.b"]}})), halve) == (
        "“参院听证”的结果“确认违规”之后要做的变了：卖出持仓的 50% → 不动"
    )
    assert under(again, follow, resized=0.5) == (
        "“参院听证”的结果“没有新违规”之后，这一批买入在新计划里比你确认时少了约 50%"
    )
    # The same event named, in the new plan, as a question for one of the slower indicators: with three
    # outcomes no reading can answer it, so its check is as empty as it was - and it is of that kind all
    # the same. No order waits on such an event, and the one confirmed for this one is void (invariant 21).
    trending = variant(**events(metric="vs_ma50_pct", value=0))
    assert trending["checkpoints"][0]["check"] is None and plan_rules.advisory(trending["checkpoints"][0])
    assert not plan_rules.advisory(again["checkpoints"][0]) and "slower" not in again["checkpoints"][0]
    assert under(trending, halve) == "“参院听证”在新计划里按趋势类指标判断：这类读数只用来提醒，不能预授权"
    # An event that has its outcome is no longer waited for, in whichever of the two plans.
    assert "已经有了结果" in under(again, halve, now=["c1.a"])
    assert under(again, halve, was=["c1.b"]) == "它等的那件事在上一份计划里已经不再等"
    # An indicator answers by the outcome's place: the same indicator, the same number, the same order.
    measured = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    trim = confirmed("c1", "b")

    def gauged(**change) -> dict:
        proposed = dict(PROPOSED) | {"events": [PROPOSED["events"][0] | change, *PROPOSED["events"][1:]]}
        return plan_rules.normalise(proposed, stance="accumulate", action=ZONE, price=150.0, now=NOON)

    assert under(gauged(), trim, earlier=measured) == ("c1", "b")
    assert "判断方式变了" in under(gauged(value=8), trim, earlier=measured)
    swapped = [dict(row, key=key) for row, key in zip(PROPOSED["events"][0]["outcomes"], "ba", strict=True)]
    assert "不再对应同一个判断" in under(gauged(outcomes=swapped), trim, earlier=measured)

    # The reason is written in the reader's language, in force when the new plan is saved, and quotes
    # what the analyst named as the analyst wrote it.
    wording.use("en")
    assert under(variant(**entries({"price": 143.0})), buy) == (
        "The new plan has no buy at 145 (its buy prices now: 143, 136)"
    )
    assert under(again, buy, resized=0.7) == (
        "The tranche at 145 is about 30% smaller in the new plan than when you confirmed it"
    )
    assert under(variant(**exits({2: {"after": ["e1.b"]}})), halve) == (
        "What follows “确认违规” of “参院听证” has changed: Sell 50% of the holding → Nothing"
    )


def test_an_option_order_confirmed_in_advance_is_priced_at_the_quotes_and_never_past_the_limit_confirmed():
    """Invariants 1 and 20: an option order confirmed in advance names its contracts, how many, and
    the worst price it may go at. When it is sent it is priced as the card prices every use - a buy
    at the ask, a sale at the bid - and never past that limit: where the quotes are past it, it goes
    at the limit confirmed, and says that it waits there."""
    put, call = "NVDA261218P00150000", "NVDA261218C00175000"

    def confirmed(limit: float, *legs: tuple[str, str], contracts: int = 2) -> dict:
        rows = [{"contract": contract, "side": side, "intent": "open"} for contract, side in legs]
        return {"legs": rows, "contracts": contracts, "limit_price": limit, "expiry": "2026-12-18"}

    def priced(template: dict, **books: tuple[float, float]) -> tuple[float, bool]:
        quotes = {
            {"put": put, "call": call}[name]: {"bid": bid, "ask": ask} for name, (bid, ask) in books.items()
        }
        ticket, at_its_limit = option_standing_ticket(template, quotes)
        assert ticket == template | {"limit_price": ticket["limit_price"]}  # nothing else of it changes
        return ticket["limit_price"], at_its_limit

    # A put bought: no more than the limit confirmed, and less where the ask has come down.
    buying = confirmed(3.10, (put, "buy"))
    assert describe_standing(buying) == (
        "买入 2 张 NVDA 2026-12-18 到期、行权价 150 的看跌期权，限价不高于 3.10，当日有效"
    )
    assert priced(buying, put=(2.40, 2.50)) == (2.5, False)
    assert priced(buying, put=(3.00, 3.10)) == (3.1, False)
    assert priced(buying, put=(3.90, 4.00)) == (3.1, True)  # dearer than confirmed: it waits at its limit
    # A call sold: no less than the limit confirmed, and more where the bid has come up.
    selling = confirmed(2.00, (call, "sell"), contracts=1)
    assert describe_standing(selling) == (
        "卖出 1 张 NVDA 2026-12-18 到期、行权价 175 的看涨期权，限价不低于 2.00，当日有效"
    )
    assert priced(selling, call=(2.40, 2.60)) == (2.4, False)
    assert priced(selling, call=(1.40, 1.60)) == (2.0, True)
    # Two legs have one price, their net: above nought it is paid, below it received.
    collar = confirmed(0.60, (put, "buy"), (call, "sell"))
    assert describe_standing(collar).endswith("两腿一起成交，每股净付出不超过 0.60，当日有效")
    assert priced(collar, put=(2.40, 2.50), call=(2.40, 2.60)) == (0.1, False)
    assert priced(collar, put=(3.90, 4.00), call=(2.40, 2.60)) == (0.6, True)
    paid_for = confirmed(-0.20, (put, "buy"), (call, "sell"))
    assert describe_standing(paid_for).endswith("两腿一起成交，每股净收入不少于 0.20，当日有效")
    assert priced(paid_for, put=(2.40, 2.50), call=(2.90, 3.10)) == (-0.4, False)
    assert priced(paid_for, put=(2.40, 2.50), call=(2.40, 2.60)) == (-0.2, True)
    # A quote that cannot be read prices nothing: the ticket stays as confirmed, for ``option_order``
    # to refuse - an order that cannot be checked is not sent.
    for unread in (
        {},
        {put: {"bid": None, "ask": 2.5}},
        {put: {"bid": 2.6, "ask": 2.5}},
        {put: {"bid": 0, "ask": 0}},
    ):
        assert option_standing_ticket(buying, unread) == (buying, False)
    _, problems = option_order(
        "NVDA",
        option_standing_ticket(buying, {})[0],
        quotes={},
        account={"options_level": 3, "options_buying_power": 9_000.0, "equity": 100_000.0},
        shares=200.0,
        free_shares=200.0,
        held=[],
        working=[],
        market_open=True,
        today=date(2026, 12, 4),
        max_order_pct=20.0,
    )
    assert problems == [f"读不到 {put} 现在的买卖报价，没法核对价格。"]


def test_an_option_order_confirmed_in_advance_goes_on_only_while_the_new_plan_advises_the_same_use():
    """Invariant 1: an order in the stock's options confirmed in advance is filed under the step its
    use is the counterpart of (``OPTION_STEP``). A new plan keeps it while it advises that use -
    protection with no other expiry than the contract's; a call sold at a target, a put sold at a
    tranche or a call bought for one while that step is there again at the same price - and it is
    void otherwise, with the reason. A use the plan does not advise is void under every new plan."""
    quiet = {"protection": "none", "expiry": "", "sell_calls": False, "sell_puts": False, "buy_calls": False}
    quiet |= {"why": "正股的限价单够用。"}

    def variant(options: dict, **parts) -> dict:
        proposed = dict(STAGED) | {"options": quiet | options} | parts
        return plan_rules.normalise(proposed, stance="accumulate", action=ZONE, price=150.0, now=NOON)

    def confirmed(counterpart: str, use: str) -> dict:
        ticket = {"legs": [], "contracts": 1, "limit_price": 3.1, "expiry": "2026-12-18"}
        return {"step_id": f"{plan_rules.OPTION_STEP}{counterpart}", "branch": use, "ticket": ticket}

    def under(plan: dict, order: dict, earlier: dict) -> tuple[str, str] | str:
        return plan_rules.inherited(order, earlier, plan, was=[], now=[])

    protected = variant({"protection": "put"})
    assert plan_rules.option_uses(protected["options"]) == ["protective_put"]
    assert plan_rules.option_uses(variant({})["options"]) == plan_rules.option_uses(None) == []
    put = confirmed("position", "protective_put")
    # Advised again, with no expiry named or the contract's own: it goes on where it was filed.
    for expiry in ("", "2026-12-18"):
        again = variant({"protection": "put", "expiry": expiry})
        assert under(again, put, protected) == ("option:position", "protective_put")
    assert under(variant({"protection": "put", "expiry": "2027-01-15"}), put, protected) == (
        "新计划建议的保护到期日变了：2026-12-18 → 2027-01-15"
    )
    # Another kind of protection is another order, and no advice at all is no reason to send one.
    for other in ({"protection": "collar"}, {}, {"sell_calls": True}):
        assert under(variant(other), put, protected) == "新计划没有建议“保护性看跌”这种期权做法"

    # A use that stands in for a step follows that step, by the new plan's ids, while it is advised.
    selling = variant({"sell_calls": True, "sell_puts": True, "buy_calls": True})
    assert plan_rules.option_uses(selling["options"]) == ["covered_call", "cash_secured_put", "long_call"]
    call, short_put, long_call = (
        confirmed("t1", "covered_call"),
        confirmed("b2", "cash_secured_put"),
        confirmed("b1", "long_call"),
    )
    assert under(selling, call, selling) == ("option:t1", "covered_call")
    assert under(selling, short_put, selling) == ("option:b2", "cash_secured_put")
    assert under(selling, long_call, selling) == ("option:b1", "long_call")
    assert under(variant({"sell_puts": True}), call, selling) == "新计划没有建议“备兑看涨”这种期权做法"
    exits = [STAGED["exits"][0], STAGED["exits"][1] | {"price": 180.0}, *STAGED["exits"][2:]]
    moved = variant({"sell_calls": True}, exits=exits)
    target = next(step for step in plan_rules.steps(plan_rules.table(selling)) if step["id"] == "t1")
    assert under(moved, call, selling) == f"新计划里没有它对应的那一步：{plan_rules.describe(target)}"
    third = {"price": 148.0, "weight_pct": 50, "why": "更高一档", "after": [], "until": []}
    spread = variant({"sell_puts": True}, entries=[third, *STAGED["entries"]])  # 136 is the third tranche now
    assert under(spread, short_put, selling) == ("option:b3", "cash_secured_put")
    # A step the earlier plan no longer had cannot be found again.
    assert (
        under(selling, confirmed("t9", "covered_call"), selling) == "它所属的那一步在上一份计划里已经不再生效"
    )


def test_every_mark_in_an_analysis_points_at_something_the_analyst_was_shown():
    shown = {
        "n12": {"id": 12, "title": "Shanghai pledge filing", "publisher": "Bloomberg"}
        | {"url": "https://x.test/a"}
    }
    written = {
        "headline": "继续持有 [n12]",  # a headline travels as plain text
        "summary": (
            "市盈率约 19 倍 [d:valuation]，彭博报道的抵押文件只是线索【n12，n99】；许可没有变化 [ r1 ][r7]。"
        ),
        "caveats": (
            "听证结果[d:nonsense]；另见 [见 n12 与 r1]、[r1-r9]；附件 [Form 8-K] 和 [driver5] 不是标记。"
        ),
        "research": [{"claim": "BIS 未更新许可 [n12]", "source": "BIS", "url": "https://bis.test/x"}],
        "background_brief": "做 AI 芯片 [d:fundamentals]",
        "plan": {
            "summary": "分两批 [d:market]",
            "entries": [{"why": "50 日均线 [d:market]", "price": 135.0}],
            "checkpoints": [{"question": "听证后是否放量下跌？[n12]", "what": "听证会 [n12]"}],
        },
    }
    settled, sources = cite.settle(written, news=shown, sections={"valuation", "market", "nonsense"})
    # Strict form, in place; what points at nothing is gone: a news item never shown, a finding never
    # listed, a section that does not exist.
    assert (
        settled["summary"]
        == "市盈率约 19 倍[d:valuation]，彭博报道的抵押文件只是线索[n12]；许可没有变化[r1]。"
    )
    # A mark written loosely is put right or dropped, never shown raw; other brackets are left alone.
    assert settled["caveats"] == "听证结果；另见[n12][r1]、[r1]；附件 [Form 8-K] 和 [driver5] 不是标记。"
    assert (settled["headline"], settled["background_brief"]) == ("继续持有", "做 AI 芯片")
    assert settled["research"][0]["claim"] == "BIS 未更新许可"
    plan = settled["plan"]  # in a plan only the explanations carry a mark: the rest is read out in alerts
    assert (plan["summary"], plan["entries"][0]["why"]) == ("分两批[d:market]", "50 日均线[d:market]")
    assert plan["checkpoints"][0] == {"question": "听证后是否放量下跌？", "what": "听证会"}
    assert sources == {
        "d:market": {"kind": "data", "section": "market", "label": "行情与走势"}
        | {"origin": cite.SECTIONS["market"][1]},
        "d:valuation": {"kind": "data", "section": "valuation", "label": "估值"}
        | {"origin": cite.SECTIONS["valuation"][1]},
        "n12": {"kind": "news", "id": 12, "title": "Shanghai pledge filing", "publisher": "Bloomberg"}
        | {"published_at": None, "url": "https://x.test/a"},
        "r1": {"kind": "web", "claim": "BIS 未更新许可", "source": "BIS", "url": "https://bis.test/x"},
    }
    assert cite.plain(settled["summary"]) == "市盈率约 19 倍，彭博报道的抵押文件只是线索；许可没有变化。"
    assert cite.plain_all({"a": ["x [n1]", {"b": "y【d:market】"}], "c": 3}) == {
        "a": ["x", {"b": "y"}],
        "c": 3,
    }


def test_a_quoted_passage_stands_only_if_it_was_really_read():
    hearing = {"claim": "参议院听证定在 12 月 3 日", "source": "参议院银行委员会", "url": "https://s.test/h"}
    copied = 'The hearing, "Protecting America\'s AI Advantage", will take place on\nDecember 3, 2026.'
    silent = {"claim": "英伟达没有回应", "source": "彭博", "url": "https://b.test/x", "quote": ""}
    memo = "\n\n联网查证已经完成，查证备忘如下。\n" + json.dumps(
        {"findings": [hearing | {"quote": copied}, silent], "unverified": []}, ensure_ascii=False
    )
    same_words = "The hearing, “Protecting America’s AI Advantage”, will take   place on December 3, 2026."
    written = [
        hearing | {"quote": same_words},  # other quotation marks and spacing, the same words
        hearing | {"quote": "The hearing will take place on December 3, 2026 at 10 a.m."},  # reworded
        hearing | {"quote": "参议院听证定在 12 月 3 日"},  # the finding repeated, not its source
        hearing,  # nothing quoted
    ]
    # The analyst was handed a memo, so it never saw the page: only the researcher's own words stand.
    assert [finding["quote"] for finding in cite.quoted(written, memo)] == [
        "The hearing, “Protecting America’s AI Advantage”, will take place on December 3, 2026.",
        "",
        "",
        "",
    ]
    # Research cut short hands over raw results instead of a memo: words found in them stand.
    raw = (
        "\n\n联网查证没有做完，以下是中断前已经查到的原始结果。\n【hearing】\ntake place on December 3, 2026"
    )
    assert cite.quoted([hearing | {"quote": "take place on December 3, 2026"}], raw)[0]["quote"]
    assert not cite.quoted([hearing | {"quote": "take place on December 4, 2026"}], raw)[0]["quote"]
    assert (
        cite.quoted([hearing | {"quote": "take place on December 3, 2026"}], raw)[0]["quote_status"]
        == "unverified"
    )
    # With no memo a passage is only a lead, even if the analyst says it read the page itself.
    own = cite.quoted([hearing | {"quote": "x" * 500}, written[2]], "")
    assert (len(own[0]["quote"]), own[1]["quote"]) == (cite.QUOTE_CHARS, "")
    assert own[0]["quote_status"] == "unverified"


def test_quotes_preserve_one_source_and_its_signed_figures_without_attesting_to_the_page():
    a = {"claim": "季度变化", "source": "Report", "url": "https://a.test/q", "quote": "−12.5%"}
    b = a | {"url": "https://b.test/q", "quote": "$3.2 million [r7]"}
    memo = json.dumps({"findings": [a, b], "unverified": []})
    disputed = [
        a | {"quote": text} for text in ("125%", "12.5%", "+12.5%", "−12.5", "−12.5% $3.2 million [r7]")
    ] + [b | {"quote": text} for text in ("€3.2 million [r7]", "$32 million [r7]", "3.2 million [r7]")]
    disputed.extend([a | {"source": "Other"}, a | {"url": b["url"]}, a | {"url": ""}])
    for finding in cite.quoted(disputed, memo):
        assert finding["quote"] == "" and finding["quote_status"] == "mismatch"
    assert cite.quoted([a], memo, state="interrupted")[0]["quote_status"] != "memo"
    kept = cite.quoted([a, b], memo)
    settled, sources = cite.settle({"research": kept, "summary": "变化[r2]"}, news={}, sections=set())
    assert sources["r2"]["quote"] == b["quote"] and sources["r2"]["quote_status"] == "memo"
    assert settled["research"][0]["quote_status"] == "memo"


def ticket(**changes) -> dict:
    """A buy of 10 shares at 100 with a target of 110 and a stop at 95, good till cancelled."""
    base = {
        "side": "buy",
        "type": "limit",
        "shares": 10,
        "limit_price": 100.0,
        "stop_price": None,
        "take_profit": 110.0,
        "stop_loss": 95.0,
        "time_in_force": "gtc",
    }
    return {**base, **changes}


def checked(
    order: dict, position: dict | None = None, max_order_pct: float = 25, market_open: bool = True
) -> tuple[dict, list[str]]:
    return broker_order(
        "NVDA",
        order,
        quote={"price": 100.0, "bid": 99.9, "ask": 100.0},
        account=ACCOUNT,
        position=position,
        market_open=market_open,
        max_order_pct=max_order_pct,
    )


def test_outside_the_session_a_buy_for_the_extended_hours_is_held_to_overnight_buying_power():
    """The day's leverage is not lent outside the regular session: a buy that works in the hours
    around it is held to what the account may borrow overnight, where the broker says what that is,
    and refused before the reader confirms it. Nothing else is: a sale, the session, an order that
    waits for the open, or a broker that does not say."""
    extended = ticket(take_profit=None, stop_loss=None, time_in_force="gtc_ext")  # 10 shares at 100: 1,000

    def against(overnight: float | None, order: dict = extended, market_open: bool = False) -> list[str]:
        account = ACCOUNT | ({} if overnight is None else {"overnight_buying_power": overnight})
        return broker_order(
            "NVDA",
            order,
            quote={"price": 100.0, "bid": 99.9, "ask": 100.0},
            account=account,
            position={"shares": 40, "sellable": 40},
            market_open=market_open,
            max_order_pct=25,
        )[1]

    (refused,) = against(0)
    assert "隔夜购买力是 0" in refused and "这笔约 1,000" in refused
    assert against(999.0) and against(1000.0) == []
    assert against(0, market_open=True) == []  # in the session the day's buying power stands
    assert against(0, extended | {"time_in_force": "gtc"}) == []  # it waits for the open
    assert against(0, extended | {"side": "sell"}) == []
    assert against(None) == []  # a broker that does not say: the broker decides


def test_a_sound_ticket_becomes_the_brokers_request():
    request, problems = checked(ticket())
    assert problems == [] and request == {
        "symbol": "NVDA",
        "side": "buy",
        "type": "limit",
        "qty": "10",
        "time_in_force": "gtc",
        "limit_price": "100.00",
        "order_class": "bracket",
        "take_profit": {"limit_price": "110.00"},
        "stop_loss": {"stop_price": "95.00"},
    }
    one_exit, _ = checked(ticket(take_profit=None))
    assert one_exit["order_class"] == "oto" and "take_profit" not in one_exit
    plain, _ = checked(ticket(take_profit=None, stop_loss=None, time_in_force="day_ext"))
    assert plain["time_in_force"] == "day" and plain["extended_hours"] is True and "order_class" not in plain
    selling, _ = checked(
        ticket(side="sell", take_profit=None, stop_loss=None, shares=4), position={"shares": 5.0}
    )
    assert (selling["side"], selling["qty"]) == ("sell", "4")


def test_a_ticket_that_would_surprise_the_reader_is_refused_with_the_reason():
    def reasons(order: dict, **context) -> str:
        request, problems = checked(order, **context)
        assert request == {} and problems
        return " ".join(problems)

    assert "正整数" in reasons(ticket(shares=2.5)) and "正整数" in reasons(ticket(shares=0))
    assert "填写价格" in reasons(ticket(limit_price=None))
    assert "触发价" in reasons(ticket(type="stop", stop_price=None, take_profit=None, stop_loss=None))
    assert "高于入场价" in reasons(ticket(take_profit=99.0)) and "低于入场价" in reasons(
        ticket(stop_loss=101.0)
    )
    assert "单笔上限" in reasons(ticket(shares=300))  # 30,000 of a 100,000 account, over the 25% guard
    blind = broker_order(
        "NVDA",
        ticket(),
        quote=None,
        account={"equity": None},
        position=None,
        market_open=True,
        max_order_pct=25,
    )
    assert blind[0] == {} and "读不到账户净值" in blind[1][0]  # no cap to check a buy against
    # A market buy that waits for the open fills at whatever the open brings: no cap can be checked.
    at_market = ticket(type="market", limit_price=None, take_profit=None, stop_loss=None)
    assert checked(at_market)[1] == [] and "休市时不接受市价买单" in reasons(at_market, market_open=False)
    resting = ticket(take_profit=None, stop_loss=None)
    assert checked(resting, market_open=False)[1] == []  # a limit names its own worst price
    way_out = ticket(side="sell", type="market", limit_price=None, take_profit=None, stop_loss=None, shares=4)
    assert checked(way_out, position={"shares": 5.0}, market_open=False)[1] == []  # getting out is allowed
    assert "不做空" in reasons(ticket(side="sell", take_profit=None, stop_loss=None))  # nothing held
    # Held, but already promised to an open sell order: selling it again would end in a short.
    exit_only = ticket(side="sell", take_profit=None, stop_loss=None, shares=4)
    assert "3 股已被未成交的卖单占用" in reasons(exit_only, position={"shares": 5.0, "sellable": 2.0})
    assert checked(exit_only, position={"shares": 5.0, "sellable": 4.0})[1] == []
    assert "盘前盘后" in reasons(ticket(time_in_force="day_ext"))  # brackets cannot run in extended hours
    assert "只能是限价单" in reasons(
        ticket(type="market", time_in_force="day_ext", take_profit=None, stop_loss=None)
    )
    assert "不正确" in reasons(ticket(side="short")) and "不正确" in reasons(ticket(time_in_force="ioc"))


def test_a_sale_carries_one_thing_only_a_stop_under_its_limit_and_is_then_one_order_of_two_exits():
    held = {"shares": 40.0}
    pair = ticket(side="sell", shares=40, limit_price=110.0, take_profit=None, stop_loss=95.0)
    request, problems = checked(pair, position=held)
    # As Alpaca's documentation words "one cancels the other": the target's limit under take_profit,
    # and no limit_price of the order's own.
    assert problems == [] and request == {
        "symbol": "NVDA",
        "side": "sell",
        "type": "limit",
        "qty": "40",
        "time_in_force": "gtc",
        "order_class": "oco",
        "take_profit": {"limit_price": "110.00"},
        "stop_loss": {"stop_price": "95.00"},
    }
    assert checked(pair | {"shares": 15, "time_in_force": "day"}, position=held)[0]["qty"] == "15"

    def reasons(order: dict, position: dict = held) -> str:
        request, problems = checked(order, position=position)
        assert request == {} and problems
        return " ".join(problems)

    # The sale's own limit is where profit is taken: it names no second target, and is a limit order.
    shape = "只能这样带止损"
    assert shape in reasons(pair | {"take_profit": 120.0}) and shape in reasons(ticket(side="sell"))
    assert shape in reasons(pair | {"type": "market", "limit_price": None})
    assert shape in reasons(pair | {"type": "stop", "limit_price": None, "stop_price": 96.0})
    # The stop sits under the limit and under the market, or the broker would not take the pair.
    assert "低于这张卖单的限价" in reasons(pair | {"stop_loss": 110.0})
    assert "低于这张卖单的限价" in reasons(pair | {"stop_loss": 0})
    assert "低于现在的价格（99.9）" in reasons(pair | {"stop_loss": 99.9})
    assert "盘前盘后" in reasons(pair | {"time_in_force": "day_ext"})
    # It sells what is held and free to be sold, like any sale.
    assert "不做空" in reasons(pair, {"shares": 30.0})
    assert "25 股已被未成交的卖单占用" in reasons(pair, {"shares": 40.0, "sellable": 15.0})
    # With no price to be read the stop cannot be held against the market here: the broker still is.
    blind = broker_order(
        "NVDA", pair, quote=None, account=ACCOUNT, position=held, market_open=True, max_order_pct=25
    )
    assert blind[1] == [] and blind[0]["order_class"] == "oco"
    # A sale confirmed in advance carries no stop: the pair is left with the broker now or not at all.
    later = {"side": "sell", "type": "limit", "sell_pct": 100, "limit_price": 110.0, "time_in_force": "gtc"}
    assert standing_problems(later) == []
    assert standing_problems(later | {"stop_loss": 95.0}) == ["预授权的卖出订单不能附带止盈止损。"]


def test_an_order_confirmed_for_the_hours_around_the_session_is_priced_a_touch_past_the_market_there():
    """Before the open and after the close a broker fills nothing but a limit order marked for those
    hours. An order confirmed in advance for them too is sent there as one, good till cancelled
    (``plan.EXTENDED_TIF``): its limit a little past the price at that moment, on the side that
    fills, and never further from the price the reader confirmed than the margin they confirmed.
    Only a line that waits for a touch has a moment there."""
    buy = {"side": "buy", "type": "limit", "shares": 15, "limit_price": 150.0, "stop_loss": 121.0}
    buy |= {"time_in_force": "gtc", "extended_pct": 0.3}
    assert standing_problems(buy) == []
    assert standing_ticket(buy, sellable=0.0) == buy  # in the session it is the order the reader saw
    early = standing_ticket(buy, sellable=0.0, price=149.0)
    # A limit a touch above the price then, good till cancelled and marked for the extended hours,
    # without the stop no order of that kind can carry.
    assert (early["type"], early["limit_price"], early["shares"]) == ("limit", 149.45, 15)
    assert (early["time_in_force"], early["stop_loss"]) == ("gtc_ext", None)
    request, problems = broker_order(
        "NVDA",
        early,
        quote={"price": 149.0},
        account=ACCOUNT,
        position=None,
        market_open=False,
        max_order_pct=25,
    )
    assert problems == [] and "order_class" not in request and "stop_loss" not in request
    assert (request["type"], request["limit_price"]) == ("limit", "149.45")
    assert (request["time_in_force"], request["extended_hours"]) == ("gtc", True)
    # The market has turned back over the price confirmed: the limit is counted from that price.
    assert standing_ticket(buy, sellable=0.0, price=151.2)["limit_price"] == 150.45

    # A target sells a touch under the price then, and never under its own price by more than that.
    target = {"side": "sell", "type": "limit", "sell_pct": 50, "limit_price": 160.0, "time_in_force": "gtc"}
    target |= {"extended_pct": 0.3}
    sale = standing_ticket(target, sellable=40.0, price=161.0)
    assert (sale["shares"], sale["type"], sale["limit_price"]) == (20, "limit", 160.52)
    assert sale["time_in_force"] == "gtc_ext"
    assert standing_ticket(target, sellable=40.0, price=159.0)["limit_price"] == 159.52
    # A stop the reader chose to have sent there too: at the market's price in the session, a limit
    # under the price outside it - there is no price of its own to hold it to.
    stop = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day", "extended_pct": 0.5}
    assert standing_ticket(stop, sellable=40.0)["type"] == "market"
    stopped = standing_ticket(stop, sellable=40.0, price=120.0)
    assert (stopped["type"], stopped["limit_price"], stopped["shares"]) == ("limit", 119.4, 40)

    # The margin is the reader's to choose, within bounds: too little would not fill, too much is a slip.
    low, high = EXTENDED_PAST
    assert standing_problems(buy | {"extended_pct": low}) == standing_problems(buy | {"extended_pct": high})
    for margin in (0, low / 2, high * 2, "a little"):
        assert standing_problems(buy | {"extended_pct": margin}) == [
            f"盘前盘后的限价离当时价格的距离要在 {low:g}% 到 {high:g}% 之间。"
        ]
    # What the reader confirmed is said whole: the order of the session, and the order outside it.
    assert describe_standing(buy) == (
        "买入 15 股 限价 150 止损 121 撤销前有效；盘前盘后改发限价单（比当时价格高 0.3%，撤销前有效）"
    )
    assert describe_standing(target).endswith("；盘前盘后改发限价单（比当时价格低 0.3%，撤销前有效）")
    assert "盘前盘后" not in describe_standing({**buy, "extended_pct": None})

    # Which lines have a moment in those hours: a price met on a touch, and nothing else.
    touch = {"kind": "target", "price": 160.0, "basis": "touch"}
    assert plan_rules.early(touch) and plan_rules.early({"kind": "buy", "price": 145.0})
    assert plan_rules.early({"kind": "stop", "price": 121.0, "basis": "touch"})
    assert not plan_rules.early(touch | {"basis": "close"})  # a close is the regular session's own
    assert not plan_rules.early({"kind": "buy", "price": None})  # it waits for an outcome, not a price
    assert not plan_rules.early({"kind": "checkpoint", "price": None})


def test_a_readers_wording_of_a_prompt_follows_ours_only_while_it_keeps_ours_whole(monkeypatch):
    def ship(text: str) -> None:  # a later release words the prompt differently
        monkeypatch.setitem(SYSTEM, "analyst", SYSTEM["analyst"]._replace(text=text))

    ours = SYSTEM["analyst"].text
    assert in_force("analyst", {}) == ours and state("analyst", {}) == "builtin"
    # Blank, or ours unchanged, is no wording of the reader's at all.
    assert revised("analyst", f"  {ours}\r\n") == revised("analyst", " ") == {"text": "", "base": ""}

    added = {"analyst": revised("analyst", f"先说结论。\r\n\r\n{ours}\n\n我只做长线。\n")}
    assert state("analyst", added) == "added"
    assert in_force("analyst", added) == f"先说结论。\n\n{ours}\n\n我只做长线。"
    ship("新的内置原文。")  # what the reader added now stands around the new text
    assert state("analyst", added) == "added"
    assert in_force("analyst", added) == "先说结论。\n\n新的内置原文。\n\n我只做长线。"

    rewritten = {"analyst": revised("analyst", "你只看公司的长期价值。")}
    assert state("analyst", rewritten) == "rewritten" and described("analyst", rewritten)["was"] == ""
    ship("再后来的内置原文。")
    # Their own words are sent as they wrote them however ours changes; the page learns ours moved on.
    shown = described("analyst", rewritten)
    assert shown["state"] == "outdated" and shown["text"] == "你只看公司的长期价值。"
    assert (shown["was"], shown["built_in"]) == ("新的内置原文。", "再后来的内置原文。")
    assert (
        state("analyst", {"analyst": revised("analyst", shown["text"])}) == "rewritten"
    )  # saved again: seen

    with pytest.raises(ValueError, match="最长"):
        revised("triage", "字" * (MAX_CHARS + 1))
    with pytest.raises(ValueError, match="开头"):
        revised("triage", "--dangerously-skip-permissions")  # it travels on a command line
    assert "\x00" not in revised("triage", "判断\x00新闻")["text"]
    # A reader's version is matched against ours to the letter, and Settings trims what it stores.
    assert all(
        prompt.text == prompt.text.strip() and len(prompt.text) < MAX_CHARS for prompt in SYSTEM.values()
    )


def test_a_working_order_can_be_given_another_price_and_nothing_else():
    def change(order: dict, **prices: float) -> tuple[dict, list[str]]:
        return price_change(order, prices, account={"equity": 100_000.0}, max_order_pct=25)

    def resting(
        side: str, kind: str, shares: float, limit: float | None = None, stop: float | None = None
    ) -> dict:
        return {
            "side": side,
            "type": kind,
            "shares": shares,
            "filled": 0.0,
            "limit_price": limit,
            "stop_price": stop,
        }

    target = resting("sell", "limit", 84, limit=200.0)
    assert change(target, limit_price=195.004) == ({"limit_price": "195.00"}, [])  # to the cent, as a string
    assert change(target, limit_price=200.0)[1] == ["价格没有变化。"]
    assert change(target, limit_price=0)[1] == ["价格必须大于 0。"]
    assert change(target, stop_price=150.0)[1] == [
        "只能修改这笔订单本来就有的价格。"
    ]  # a limit order has no trigger
    assert change(resting("sell", "market", 10))[1][0] == "这类订单没有可以修改的价格。"

    stop = resting("sell", "stop", 40, stop=115.0)
    assert change(stop, stop_price=120) == ({"stop_price": "120.00"}, [])
    guarded = resting("sell", "stop_limit", 40, limit=114.0, stop=115.0)
    assert change(guarded, stop_price=118, limit_price=117.5) == (
        {"limit_price": "117.50", "stop_price": "118.00"},
        [],
    )
    assert (
        "留出成交的余地" in change(guarded, limit_price=116.0)[1][0]
    )  # a sell cannot ask for more than its trigger
    assert change(resting("sell", "limit", 5, limit=0.52), limit_price=0.5234) == (
        {"limit_price": "0.5234"},
        [],
    )

    # The one thing another price can make bigger is what a buy costs: the same ceiling as for a new order.
    buy = resting("buy", "limit", 100, limit=100.0)
    assert change(buy, limit_price=240) == ({"limit_price": "240.00"}, [])
    assert "单笔上限" in change(buy, limit_price=260)[1][0]
    assert (
        change(buy | {"filled": 10.0}, limit_price=260)[1] == []
    )  # what has filled is no longer to be paid for
    assert "账户净值" in price_change(buy, {"limit_price": 90}, account=None, max_order_pct=25)[1][0]


# --- orders in listed options ---------------------------------------------------------------

OPTION_DAY = date(2026, 12, 1)
PUT_150, PUT_140, CALL_170 = "NVDA261211P00150000", "NVDA261211P00140000", "NVDA261211C00170000"
CALL_150 = "NVDA261231C00150000"  # in the money, a month out: what stands in for buying the shares
OPTION_QUOTES = {
    PUT_150: {"bid": 2.90, "ask": 3.10},
    PUT_140: {"bid": 0.95, "ask": 1.05},
    CALL_170: {"bid": 1.50, "ask": 1.70},
    CALL_150: {"bid": 13.00, "ask": 13.40},
}
OPTION_ACCOUNT = {"equity": 60_000.0, "options_level": 3, "options_buying_power": 20_000.0}


def leg(contract: str, side: str, intent: str = "open") -> dict:
    return {"contract": contract, "side": side, "intent": intent}


def held_option(contract: str, contracts: float) -> dict:
    return contract_terms(contract) | {"contract": contract, "contracts": contracts, "available": contracts}


def option_ticket(legs: list[dict], contracts: float = 1, limit: float | None = None, **changed):
    """An option ticket checked against an account holding 280 shares, none of them spoken for."""
    given = {
        "quotes": OPTION_QUOTES,
        "account": OPTION_ACCOUNT,
        "shares": 280.0,
        "free_shares": 280.0,
        "held": [],
        "working": [],
        "market_open": True,
        "today": OPTION_DAY,
        "max_order_pct": 25.0,
    }
    return option_order(
        "NVDA", {"legs": legs, "contracts": contracts, "limit_price": limit}, **(given | changed)
    )


def test_an_option_symbol_says_what_it_is_and_an_adjusted_contract_is_not_one():
    assert contract_terms(PUT_150) == {
        "underlying": "NVDA",
        "expiry": "2026-12-11",
        "kind": "put",
        "strike": 150.0,
    }
    assert contract_terms("NVDA261231C00172500")["strike"] == 172.5
    # After a split a contract no longer stands for a hundred shares, and its root says so.
    for not_one in ("NVDA1261211P00150000", "NVDA261311P00150000", "NVDA", "", None, 150):
        assert contract_terms(not_one) is None


def test_an_option_order_is_one_of_the_uses_the_card_offers_worded_for_the_broker():
    put, problems = option_ticket([leg(PUT_150, "buy")], contracts=2, limit=3.10)
    assert problems == [] and put == {
        "underlying": "NVDA",
        "use": "protective_put",
        "legs": [
            {
                "contract": PUT_150,
                "side": "buy",
                "intent": "open",
                "underlying": "NVDA",
                "expiry": "2026-12-11",
                "kind": "put",
                "strike": 150.0,
            }
        ],
        "qty": "2",
        "type": "limit",  # never at the market
        "limit_price": "3.10",
        "time_in_force": "day",
    }
    assert (
        describe_option(put) == "买入 2 张 NVDA 2026-12-11 到期、行权价 150 的看跌期权，限价 3.10，当日有效"
    )

    # Two legs are one order at one net price: what is paid for the one less what the other brings.
    spread, _ = option_ticket([leg(PUT_150, "buy"), leg(PUT_140, "sell")], limit=2.15)
    assert (spread["use"], spread["limit_price"], len(spread["legs"])) == ("put_spread", "2.15", 2)
    assert "两腿一起成交，每股净付出不超过 2.15" in describe_option(spread)
    collar, _ = option_ticket([leg(PUT_150, "buy"), leg(CALL_170, "sell")], limit=1.60)
    assert (collar["use"], collar["limit_price"]) == ("collar", "1.60")
    costless, _ = option_ticket([leg(PUT_140, "buy"), leg(CALL_170, "sell")], limit=-0.45)
    assert costless["limit_price"] == "-0.45" and "每股净收入不少于 0.45" in describe_option(costless)

    call, _ = option_ticket([leg(CALL_170, "sell")], contracts=2, limit=1.50)
    assert (call["use"], call["limit_price"]) == ("covered_call", "1.50")  # what is received, as it is quoted
    assert describe_option(call).startswith(
        "卖出 2 张 NVDA 2026-12-11 到期、行权价 170 的看涨期权，限价 1.50"
    )
    sold, _ = option_ticket([leg(PUT_140, "sell")], limit=0.95)
    assert sold["use"] == "cash_secured_put"  # 14,000 to buy the shares with, and the account has it
    instead, _ = option_ticket([leg(CALL_150, "buy")], limit=13.40)
    assert instead["use"] == "long_call"  # a hundred shares' worth: just what one order may buy

    # What is held can be closed: a long option sold, a short one bought back, a pair taken off together.
    owned = [held_option(PUT_150, 1), held_option(PUT_140, -1), held_option(CALL_170, -2)]
    sale, problems = option_ticket([leg(CALL_170, "buy", "close")], contracts=2, limit=1.70, held=owned)
    assert problems == [] and sale["use"] == "close"
    assert describe_option(sale).startswith("买回平仓 2 张")
    pair, problems = option_ticket(
        [leg(PUT_150, "sell", "close"), leg(PUT_140, "buy", "close")], limit=-1.80, held=owned
    )
    assert problems == [] and pair["limit_price"] == "-1.80"
    assert "卖出平仓 1 张" in describe_option(pair) and "每股净收入不少于 1.80" in describe_option(pair)
    # On its last day a contract can still be closed, by an account its broker says nothing of.
    last_day = {"today": date(2026, 12, 11), "account": {"equity": 60_000.0}, "held": owned}
    assert option_ticket([leg(CALL_170, "buy", "close")], limit=1.70, **last_day)[1] == []


def test_an_option_order_the_account_does_not_cover_is_refused_with_the_reason():
    def refused(legs: list[dict], contracts: float = 1, limit: float | None = None, **changed) -> str:
        request, problems = option_ticket(legs, contracts, limit, **changed)
        assert request == {} and problems
        return "；".join(problems)

    put, call, sold_put = [leg(PUT_150, "buy")], [leg(CALL_170, "sell")], [leg(PUT_140, "sell")]
    # A put is protection for shares that are held: never more of them than whole lots, counting
    # the puts already there and the ones on their way.
    assert "最多保 2 张" in refused(put, 3, 3.10)
    assert "已有或在途的看跌占了 2 张" in refused(put, 1, 3.10, held=[held_option(PUT_140, 2)])
    arriving = {"contracts": 1.0, "filled": 0.0, "legs": [{"side": "buy", "intent": "open", "kind": "put"}]}
    assert "占了 2 张" in refused(put, 1, 3.10, held=[held_option(PUT_140, 1)], working=[arriving])
    assert "不足一手" in refused(put, 1, 3.10, shares=40.0)
    # A call is sold only against shares nothing else lays claim to; a put only against money to buy with.
    assert "最多卖 1 张" in refused(call, 2, 1.50, free_shares=150.0)
    assert "最多卖 0 张" in refused([leg(PUT_150, "buy"), leg(CALL_170, "sell")], 1, 1.60, free_shares=0.0)
    assert "需要 28,000 美元" in refused(sold_put, 2, 0.95)
    assert "超过了单笔上限" in refused(sold_put, 1, 0.95, max_order_pct=20.0)
    assert "对应 200 股" in refused([leg(CALL_150, "buy")], 2, 13.40)  # twice what one order may buy
    assert "期权购买力现在是 500 美元" in refused(
        put, 2, 3.10, account=OPTION_ACCOUNT | {"options_buying_power": 500.0}
    )

    # Nothing but the uses the card offers: no sale standing on nothing, no bet on a fall, no roll.
    for other in (
        [leg(CALL_170, "sell"), leg(PUT_140, "sell")],
        [leg(CALL_150, "buy"), leg(CALL_170, "sell")],  # another expiry, and a spread in calls
        [leg(PUT_140, "buy"), leg(PUT_150, "sell")],  # the wrong way round: it takes money in for risk
        [leg(PUT_150, "buy"), leg(PUT_150, "sell")],
        [leg(PUT_150, "sell", "close"), leg(PUT_140, "sell")],
        [leg(PUT_150, "buy"), leg(PUT_140, "sell"), leg(CALL_170, "sell")],
    ):
        assert "只下这几种" in refused(other, 1, 1.0) or "一腿或两腿" in refused(other, 1, 1.0)
    assert "不正确" in refused([leg("AAPL261211P00150000", "buy")], 1, 3.10)
    assert "不正确" in refused([leg(PUT_150, "hold")], 1, 3.10)
    assert "不正确" in refused([leg("NVDA1261211P00150000", "buy")], 1, 3.10)

    # What the broker allows, when it trades, and what can be priced.
    assert "需要 2 级" in refused(put, 1, 3.10, account=OPTION_ACCOUNT | {"options_level": 1})
    spread = [leg(PUT_150, "buy"), leg(PUT_140, "sell")]
    assert "需要 3 级" in refused(spread, 1, 2.15, account=OPTION_ACCOUNT | {"options_level": 2})
    assert "没有说明这个账户的期权权限" in refused(put, 1, 3.10, account={"equity": 60_000.0})
    # A collar's legs are each within level 2, but two legs go as one order, and that takes level 3.
    collar = [leg(PUT_150, "buy"), leg(CALL_170, "sell")]
    assert "组合单需要 3 级" in refused(collar, 1, 1.60, account=OPTION_ACCOUNT | {"options_level": 2})
    owned_pair = [held_option(PUT_150, 1), held_option(CALL_170, -1)]
    together = [leg(PUT_150, "sell", "close"), leg(CALL_170, "buy", "close")]
    assert "组合单需要 3 级" in refused(
        together, 1, -1.20, held=owned_pair, account=OPTION_ACCOUNT | {"options_level": 2}
    )
    assert option_ticket(together, 1, -1.20, held=owned_pair)[1] == []  # at level 3 the pair closes as one
    assert "常规交易时段" in refused(put, 1, 3.10, market_open=False)
    assert "今天到期" in refused(put, 1, 3.10, today=date(2026, 12, 11))
    assert "读不到" in refused(put, 1, 3.10, quotes={})
    assert "读不到" in refused(
        put, 1, 3.10, quotes={PUT_150: {"bid": 3.2, "ask": 3.1}}
    )  # crossed: not a quote
    assert "张数必须是正整数" in refused(put, 1.5, 3.10) and "张数" in refused(put, 0, 3.10)
    assert "需要填写限价" in refused(put, 1, None) and "需要填写限价" in refused(put, 1, 0)

    # A price that looks like a slip of the finger: paying far over the ask, or selling far under the bid.
    assert "比现在的卖价 3.10 高出太多" in refused(put, 1, 4.00)
    assert "比现在的买价 1.50 低太多" in refused(call, 1, 1.00)
    assert "按报价是每股净付出 2.15" in refused(spread, 1, 3.00)
    assert option_ticket(put, 1, 2.50)[1] == []  # bidding under the ask is the reader's business

    # Closing only what is there, and never the put another one sold beneath it leans on.
    owned = [held_option(PUT_150, 1), held_option(PUT_140, -1)]
    assert "1 张可平" in refused([leg(PUT_150, "sell", "close")], 2, 2.90, held=owned)
    assert "0 张可平" in refused([leg(CALL_170, "buy", "close")], 1, 1.70, held=owned)
    assert "靠它担保" in refused([leg(PUT_150, "sell", "close")], 1, 2.90, held=owned)
    alone = [held_option(PUT_150, 1)]
    assert option_ticket([leg(PUT_150, "sell", "close")], 1, 2.90, held=alone)[1] == []
    resting = [held_option(PUT_150, 2) | {"available": 1.0}]  # one of the two is already being sold
    assert "1 张可平" in refused([leg(PUT_150, "sell", "close")], 2, 2.90, held=resting)


def test_shares_under_a_call_that_was_sold_cannot_be_sold_from_under_it():
    quote, account = {"price": 160.0, "bid": 159.9, "ask": 160.1}, {"equity": 60_000.0}
    sale = {"side": "sell", "type": "limit", "shares": 150, "limit_price": 160.0, "time_in_force": "day"}

    def asked(position: dict) -> str:
        request, problems = broker_order(
            "NVDA",
            sale,
            quote=quote,
            account=account,
            position=position,
            market_open=True,
            max_order_pct=25.0,
        )
        assert request == {}
        return problems[0]

    covered = asked({"shares": 200.0, "sellable": 100.0, "covering": 100.0})
    assert "其中 100 股担保着卖出的看涨期权（要卖出它们，先把看涨期权买回来）" in covered
    assert "未成交的卖单" not in covered
    both = asked({"shares": 300.0, "sellable": 100.0, "covering": 100.0})
    assert "100 股担保着卖出的看涨期权" in both and "100 股已被未成交的卖单占用" in both
    assert "其中 100 股已被未成交的卖单占用" in asked({"shares": 200.0, "sellable": 100.0})


def test_plan_multiplier_multiplies_each_tranches_money_before_rounding_and_preserves_real_holdings():
    """The reader's multiple is of the money. Each tranche's dollars are multiplied and then brought down
    to whole shares: multiplying the whole shares of the rule's size would multiply what rounding took
    as well, and a tranche that came to less than one share would stay at none whatever the multiple."""
    plan = {
        "checkpoints": [],
        "entries": [
            {"id": f"b{i}", "price": price, "weight_pct": weight}
            for i, (price, weight) in enumerate(((110, 30), (100, 35), (90, 35)), 1)
        ],
        "stop": {"id": "s1", "price": 80},
        "targets": [{"id": "t1", "price": 125, "sell_pct": 100}],
        "sells": [{"id": "r1", "price": None, "sell_pct": 50}],
    }

    def size(multiplier=1, held=0, **more):
        return plan_rules.sized(
            plan,
            price=110,
            account={"equity": 6000},
            cap_pct=10,
            conviction=100,
            position={"shares": held, "cost_basis": 110},
            starting_shares=0,
            multiplier=multiplier,
            **more,
        )

    def counts(view):
        return [entry["shares"] for entry in view["entries"]]

    # The planned position is 600: 180, 210 and 210 dollars at 110, 100 and 90.
    assert counts(size()) == [1, 2, 2]
    double = size(2)
    assert counts(double) == [3, 4, 4]  # 360, 420 and 420 dollars: not twice 1, 2 and 2
    assert double["budget"]["base_buy_shares"] == 5  # what the rule's own size comes to, shown beside it
    assert (double["total_shares"], double["budget"]["deploying"], double["average_cost"]) == (
        11,
        1090,
        99.09,
    )
    assert (double["stop"]["loss"], double["targets"][0]["gain"]) == (-210.0, 285.0)
    assert counts(size(5)) == [8, 10, 11]
    assert all(
        entry["value"] <= multiple * 600 * entry["weight_pct"] / 100  # never more money than the multiple
        for multiple in (2, 5, 10, 37)
        for entry in size(multiple)["entries"]
    )
    done = frozenset({"b1"})
    filled = size(5, 5, settled=done)
    # A tranche dealt with is shown at the reader's size like the others; five shares were bought for it.
    assert counts(filled) == [8, 10, 11] and filled["total_shares"] == 26
    assert filled["budget"]["base_buy_shares"] == 4
    assert filled["budget"]["held_shares"] == 5 and filled["sells"][0]["shares"] == 2
    assert filled["entries"][0]["total_shares"] is None
    assert (
        plan_rules.step_order(
            filled["stop"] | {"kind": "stop"}, filled, quote={"price": 110}, position={"shares": 5}
        )["shares"]
        == 5
    )
    # Shares bought beyond the tranche that was dealt with count against what is still to come: the
    # position never passes the 29 shares the multiple came to when it was chosen.
    assert size(5, 9, settled=done)["total_shares"] == 29
    assert size(5, 2, settled=done)["total_shares"] == 23
    assert size(5, 30)["budget"]["deploying"] == 0
    assert counts(size(5, 0, settled=done, skipped=done)) == [8, 10, 11]
    unknown = plan_rules.sized(plan, price=110, cap_pct=10, conviction=100, position=None, account=None)
    assert unknown["budget"]["base_buy_shares"] is None
    overflow = size(plan_rules.MAX_SAFE_SHARES)
    assert overflow["budget"]["unsafe_size"] and counts(overflow) == [None, None, None]
    assert (
        plan_rules.step_order(
            overflow["entries"][0] | {"kind": "buy"}, overflow, quote={"price": 110}, position=None
        )
        is None
    )

    # A small plan in a dear stock: 345.60 dollars over tranches at 124, 113 and 106. At the rule's size
    # the last tranche is under one share. Ten times the money buys 11, 10 and 8 - where ten times the
    # whole shares would have bought 10 and 10 and left the last tranche, a quarter of the plan, at none.
    small = {
        "checkpoints": [],
        "entries": [
            {"id": f"b{i}", "price": price, "weight_pct": weight}
            for i, (price, weight) in enumerate(((124.0, 40), (113.0, 35), (106.0, 25)), 1)
        ],
        "stop": {"id": "s1", "price": 99.0},
        "targets": [],
    }

    def modest(multiplier):
        return plan_rules.sized(
            small,
            price=138.0,
            account={"equity": 24000},
            cap_pct=2.4,
            conviction=60,
            position=None,
            starting_shares=0,
            multiplier=multiplier,
        )

    assert counts(modest(1)) == [1, 1, 0]
    tenfold = modest(10)
    assert counts(tenfold) == [11, 10, 8] and tenfold["budget"]["base_buy_shares"] == 2
    assert tenfold["budget"]["deploying"] == 3342 <= 10 * tenfold["budget"]["target_value"]
    assert tenfold["stop"]["shares"] == 29


def test_a_plan_comes_to_whole_lots_only_at_the_readers_wish_and_then_buys_exactly_what_is_short():
    """An option contract stands for a hundred shares, so a reader may ask that a plan's position come
    to whole lots. It is theirs to ask and never the rule's to do: left alone, the plan is sized from
    the ceiling and conviction as before and only says what the next whole lot would take. Asked for,
    the tranches still to come buy exactly the shares that are short, by their weights, whatever the
    ceiling says - not one more where two tranches would each gain a share at the same dollar, and
    none once the lots are held; what is held counts, and it is never asked for together with a
    multiple."""
    plan = {
        "checkpoints": [],
        "entries": [
            {"id": "b1", "price": 20.0, "weight_pct": 40},
            {"id": "b2", "price": 18.0, "weight_pct": 60},
        ],
        "stop": {"id": "s1", "price": 15.0},
        "targets": [],
        "sells": [],
    }

    def size(held: float = 0.0, **more) -> dict:
        position = {"shares": held, "cost_basis": 20.0, "market_value": held * 22.0} if held else None
        sizes = {"price": 22.0, "account": {"equity": 25_000.0}, "cap_pct": 1.2, "conviction": 55}
        return plan_rules.sized(plan, position=position, **(sizes | more))

    def counts(view: dict) -> list[int]:
        return [entry["shares"] for entry in view["entries"]]

    plain = size()
    assert counts(plain) == [3, 5] and plain["budget"]["lots"] == 0  # 25,000 x 1.2% x 55% = 165 dollars
    offer = {"lots": 1, "buy_shares": 100, "value": 1874.0, "position_pct": 7.5}
    assert plain["budget"]["lot"] == offer  # what a whole lot would take, said before it is asked for
    whole = size(lots=1)
    assert counts(whole) == [37, 63] and whole["total_shares"] == 100
    assert (whole["budget"]["lots"], whole["budget"]["lot"]) == (1, offer)
    assert whole["budget"]["deploying"] == 37 * 20.0 + 63 * 18.0 == offer["value"]  # as it was offered
    assert whole["budget"]["cap_pct"] == 1.2  # the ceiling is still the rule's: the page says it is passed
    assert whole["stop"]["loss"] == -(37 * 5.0 + 63 * 3.0)  # what reaching the stop then costs is shown
    # What is held counts: the first tranche bought, the second makes up the rest.
    after = size(37.0, lots=1, settled=frozenset({"b1"}))
    assert counts(after)[1] == 63 and after["total_shares"] == 100
    assert after["budget"]["lot"]["buy_shares"] == 63
    # Whole lots held and nothing more to buy: nothing to offer. An odd holding is offered the lot above it.
    assert size(200.0, cap_pct=0.5)["budget"]["lot"] is None
    odd = size(130.0, cap_pct=0.5)["budget"]["lot"]
    assert (odd["lots"], odd["buy_shares"]) == (2, 70)
    roomy = size(cap_pct=20.0, conviction=100)  # 5,000 dollars: 100 and 166 shares
    assert counts(roomy) == [100, 166] and roomy["budget"]["lot"]["lots"] == 3
    assert sum(counts(size(cap_pct=20.0, conviction=100, lots=3))) == 300
    # The lots asked for are what the position comes to, be the rule's own size above them by then...
    assert counts(size(cap_pct=20.0, conviction=100, lots=1)) == [37, 63]
    # ...and once they are held, the tranches still to come buy nothing more.
    held = size(100.0, cap_pct=20.0, conviction=100, lots=1, settled=frozenset({"b1"}))
    assert counts(held)[1] == 0 and (held["total_shares"], held["budget"]["lot"]) == (100, None)
    # Tranches that would each gain a share at the same dollar: still a hundred shares, never 101.
    level = plan | {
        "entries": [{"id": f"b{n}", "price": 20.0, "weight_pct": w} for n, w in ((1, 33), (2, 33), (3, 34))]
    }
    tied = plan_rules.sized(
        level, price=22.0, account={"equity": 25_000.0}, position=None, cap_pct=1.2, conviction=55, lots=1
    )
    assert counts(tied) == [33, 33, 34] and tied["budget"]["lot"]["value"] == 2000.0
    even = plan | {
        "entries": [{"id": f"b{n}", "price": p, "weight_pct": 50} for n, p in ((1, 20.0), (2, 20.0))]
    }
    assert counts(
        plan_rules.sized(even, price=22.0, account=None, position=None, cap_pct=1.2, conviction=55, lots=3)
    ) == [150, 150]
    thirds = plan | {
        "entries": [{"id": f"b{n}", "price": None, "weight_pct": w} for n, w in ((1, 29), (2, 17), (3, 54))]
    }
    assert (
        sum(
            counts(
                plan_rules.sized(
                    thirds, price=66.49, account=None, position=None, cap_pct=20.0, conviction=55, lots=1
                )
            )
        )
        == 100
    )
    # Nothing to buy, nothing to round; a tranche at the market stands at today's price.
    assert (
        plan_rules.sized(
            plan | {"entries": []},
            **{"price": 22.0, "account": None, "position": None} | {"cap_pct": 1.2, "conviction": 55},
        )["budget"]["lot"]
        is None
    )
    at_market = plan | {"entries": [{"id": "b1", "price": None, "weight_pct": 100}]}
    market = plan_rules.sized(
        at_market, price=22.0, account={"equity": 25_000.0}, position=None, cap_pct=1.2, conviction=55, lots=1
    )
    assert counts(market) == [100] and market["entries"][0]["value"] == 2200.0
    # The account unread: a lot is a number of shares, so the plan can still be sized to one.
    unread = plan_rules.sized(
        plan, price=22.0, account=None, position=None, cap_pct=1.2, conviction=55, lots=1
    )
    assert counts(unread) == [37, 63] and unread["budget"]["lot"]["position_pct"] is None
    for wrong in (
        {"lots": -1},
        {"lots": plan_rules.MAX_LOTS + 1},
        {"lots": True},
        {"lots": 1, "multiplier": 2},
    ):
        with pytest.raises(ValueError, match="凑成整手"):
            size(**wrong)


def test_what_the_rules_tell_the_reader_is_written_in_their_language_and_decides_the_same():
    """A guardrail's note, how an order was drafted, a refusal, an option order in words and the findings
    on credibility and holdability are written in the language in force when they are written. What the
    rules decide is the same in either, and the labels that are compared keep their Chinese."""
    young = {"history_sessions": 6, "volatility": {"hv60_pct": None, "hv20_pct": None, "hv_recent_pct": 95.0}}
    promoted = {  # a promoted micro-cap, as in the test of the signals above
        "articles": [
            {"tier": 4, "publisher": "Stock Rocket Daily", "source": "google_news", "flags": ["推广话术"]}
        ],
        "market": {"price": 1.2, "liquidity": {"dollar_volume_20d": 2e6}},
        "market_cap": 8e7,
        "run_up": {"sessions": 3, "return_pct": 60.0, "sigmas": 4.2, "volume_ratio": 6.0},
        "filings": {"offering_filings_90d": 2},
        "has_filing_nearby": False,
    }
    sound = {  # a large, profitable company with net cash
        "fundamentals": {
            "available": True,
            "net_income_ttm": 3e10,
            "free_cash_flow_ttm": 2.5e10,
            "operating_margin_pct": 40.0,
            "net_cash": 2e10,
            "share_change_yoy_pct": -1.0,
        },
        "ratios": {"market_cap": 2.71e12},
        "market": {"price": 180.0, "volatility": {"hv60_pct": 35.0}, "drawdown": {"max_1y_pct": -30.0}},
    }
    plan = plan_rules.normalise(PROPOSED, stance="accumulate", action=ZONE, price=150.0, now=NOON)
    sized = plan_rules.sized(
        plan, price=150.0, account={"equity": 100_000.0}, position=None, cap_pct=8.0, conviction=75
    )

    def written() -> dict:
        quiet = {"score": 0, "level": "低"}
        return {
            "guarded": apply_guardrails(
                analysis(conviction=80),
                signals=quiet,
                holdability=GRADE_A,
                market=young,
                previous=None,
                holding=False,
            ),
            "draft": draft_order(
                advisory("accumulate"),
                quote={"price": 109.0, "ask": 109.0},
                market=LEVELS,
                account=ACCOUNT,
                position=None,
            ),
            "step": plan_rules.step_order(
                sized["entries"][0] | {"kind": "buy"},
                sized,
                quote={"price": 150.0, "ask": 150.0},
                position=None,
            ),
            "refused": checked(ticket(shares=1000))[1],
            "spread": option_ticket([leg(PUT_150, "buy"), leg(PUT_140, "sell")], limit=2.15)[0],
            "unprotected": option_ticket([leg(PUT_150, "buy")], 3, 3.10)[1],
            "signals": manipulation_signals(**promoted),
            "unknown": holdability({}, {}, None),
            "known": holdability(**sound),
        }

    chinese = written()
    wording.use("en")
    english = written()

    assert english["guarded"]["conviction"] == chinese["guarded"]["conviction"] == 50
    assert english["guarded"]["guardrails"] == [
        "Listed for only 6 trading days, too little price history to go on: "
        "this advice's conviction has been capped at 50."
    ]
    decided = ("limit_price", "shares", "stop_loss", "take_profit", "time_in_force")
    assert [english["draft"][key] for key in decided] == [chinese["draft"][key] for key in decided]
    assert english["draft"]["basis"][0] == (
        "The advice is to accumulate: the first order rests at the middle of the buy zone (100–110)."
    )
    assert not CHINESE.search(" ".join(english["draft"]["basis"] + english["draft"]["warnings"]))
    assert english["step"]["limit_price"] == chinese["step"]["limit_price"]
    assert english["step"]["basis"][0].startswith("Tranche 1 of the plan: buy ")
    assert english["refused"] == [
        "The order is larger than the largest single buy (25% of account equity), "
        "which you can change in Settings."
    ]
    assert describe_option(english["spread"]) == (
        "Buy 1 × the NVDA 150 put expiring 2026-12-11; Sell 1 × the NVDA 140 put expiring 2026-12-11, "
        "both legs filling together at a net cost of no more than 2.15 a share, good for the day"
    )
    assert len(english["unprotected"]) == len(chinese["unprotected"]) == 1
    assert "enough for at most 2 contracts" in english["unprotected"][0]

    # The findings are the reader's to read, and the level and the factors' names are compared: kept.
    signals = english["signals"]
    assert (signals["score"], signals["level"]) == (chinese["signals"]["score"], chinese["signals"]["level"])
    flags = [flag["label"] for flag in signals["red_flags"]]
    assert "Reported only by unknown or fringe outlets" in flags and not CHINESE.search(" ".join(flags))
    names = [factor["name"] for factor in english["unknown"]["factors"]]
    assert names == [factor["name"] for factor in chinese["unknown"]["factors"]] and CHINESE.search(names[0])
    assert {factor["note"] for factor in english["unknown"]["factors"]} == {"Not enough data: scored at half"}
    assert english["unknown"]["data_complete"] is chinese["unknown"]["data_complete"] is False
    known = english["known"]
    assert known["data_complete"] is chinese["known"]["data_complete"] is True
    assert known["score"] == chinese["known"]["score"]
    assert "Market cap about $2.71T" in [factor["note"] for factor in known["factors"]]
    assert not CHINESE.search(" ".join(factor["note"] for factor in known["factors"]))


def test_an_immediate_full_exit_cannot_keep_a_buy_open_on_the_same_outcome():
    from advisor.analytics.plan import exit_buy_conflicts

    plan = {
        "entries": [{"id": "b1", "price": 112, "weight_pct": 100}],
        "stop": None,
        "targets": [],
        "checkpoints": [
            {
                "id": "c1",
                "what": "季报",
                "question": "财报重述？",
                "outcomes": [
                    {"key": "a", "label": "确认重述", "then": "退出"},
                    {"key": "b", "label": "无重述", "then": "持有"},
                ],
            }
        ],
        "later": {"sells": [{"id": "x1", "sell_pct": 100, "after": ["c1.a"]}]},
    }
    assert any("c1.a" in reason and "112" in reason for reason in exit_buy_conflicts(plan))
    plan["entries"][0]["until"] = ["c1.a"]
    assert exit_buy_conflicts(plan) == []


def test_signed_event_source_and_evidence_survive_model_wire_and_plan_normalisation():
    from advisor.schemas import PlanEvent

    before = PROPOSED["events"][1]
    source = {"kind": "sec_filing", "form": "10-Q", "period": "2026-10-25", "due": "2026-12-16"}
    rows = [
        o | {"evidence": "The original filing must announce a new repurchase authorization."}
        for o in before["outcomes"]
    ]
    for variant in (source, "10-Q|2026-10-25|2026-12-16"):
        drafted = PlanEvent.model_validate(before | {"source": variant, "outcomes": rows})
        plan = plan_rules.normalise(
            {"events": [drafted.model_dump()]}, stance="hold", action=ZONE, price=150.0, now=NOON
        )
        point = plan["checkpoints"][0]
        assert point["source"] == source and all(
            o["evidence"] == rows[0]["evidence"] for o in point["outcomes"]
        )


def test_share_target_divides_only_whole_uncommitted_shares_and_never_rounds_up_fractional_holdings():
    from advisor.analytics import plan as share_rules

    written = {
        "entries": [
            {"id": "b1", "price": 100, "weight_pct": 60},
            {"id": "b2", "price": 80, "weight_pct": 40},
        ],
        "targets": [],
        "stop": None,
    }
    sizes = dict(price=110, account={"equity": 50000}, position={"shares": 2.4}, cap_pct=10, conviction=80)
    result = share_rules.sized(written, target_shares=20, **sizes)
    assert [e["shares"] for e in result["entries"]] == [9, 8]
    assert result["budget"]["deploying"] == 1540
    assert result["total_shares"] == 19.4
    zero = share_rules.sized(written, target_shares=1, **sizes)
    assert zero["budget"]["deploying"] == 0
    occupied = written | {"reserved_shares": 5, "committed_buys": ["b1"]}
    assert [e["shares"] for e in share_rules.sized(occupied, target_shares=20, **sizes)["entries"]] == [
        None,
        12,
    ]
    unread = share_rules.sized(written | {"reserved_shares": None}, target_shares=20, **sizes)
    assert all(e["shares"] is None for e in unread["entries"])
    assert unread["budget"]["deploying"] is None
