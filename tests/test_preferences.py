"""The reader's preferences: which settings the assistant may propose to change, and to what."""

from __future__ import annotations

import pytest

from advisor import preferences, wording
from advisor.config import WEB_DIR
from advisor.planner import LEAD_MINUTES, POSITION_MAX_PCT, RISK_BUDGET_PCT, settings_problem
from advisor.settings import DEFAULTS, Settings

SETTINGS_PAGE = (WEB_DIR / "js" / "pages" / "settings.js").read_text(encoding="utf-8")
RULE_CARDS = ("analysis", "alerts", "plan", "tuning")
SET_ELSEWHERE = {"analysis.web_research", "alerts.pause_routine"}  # switches on the Models page


def test_the_catalogue_is_the_rule_cards_and_nothing_that_connects_or_lets_an_order_out():
    # Never a data source, the brokerage account, a channel, the model channel, a prompt or the
    # trading switches: those are changed by the reader's own hand, and no proposal can reach them.
    assert {name.partition(".")[0] for name in preferences.CATALOGUE} == set(RULE_CARDS)
    rules = {f"{section}.{key}" for section in RULE_CARDS for key in DEFAULTS[section]}
    assert set(preferences.CATALOGUE) == rules - SET_ELSEWHERE, (
        "a rule setting is listed in preferences.CATALOGUE under the words the Settings page shows it by, "
        "or named in SET_ELSEWHERE with where the reader changes it"
    )
    for name in ("trading.enabled", "trading.standing_on_model", "sources.alpaca_secret_key", "llm.base_url"):
        with pytest.raises(ValueError, match="没有这样一项"):
            preferences.settled(name, "on")


def test_every_preference_is_called_what_the_settings_page_calls_it():
    for name, listed in preferences.CATALOGUE.items():
        for words in listed.where if name.startswith("tuning.") else (*listed.where, listed.label):
            assert words in SETTINGS_PAGE, f"{name}: the page does not say “{words}”"
    assert preferences.place("plan.risk_budget_pct") == "设置 → 计划与节点 → 一只股票最多让账户亏多少"
    assert preferences.place("alerts.quiet_start") == "设置 → 提醒规则"


@pytest.mark.parametrize(
    ("name", "said", "kept", "shown"),
    [
        ("plan.risk_budget_pct", "8", 8.0, "8"),
        ("plan.risk_budget_pct", " 7.5% ", 7.5, "7.5"),
        ("plan.lead_minutes", "30", 30, "30"),  # kept whole, as its default is
        ("analysis.daily_deep_limit", 120, 120, "120"),  # a value already settled passes as it is
        ("analysis.weigh_news", "off", False, "关"),
        ("alerts.quiet_enabled", True, True, "开"),
        ("alerts.daily_model_budget_usd", "5.25", 5.25, "5.25"),
        ("plan.availability", "anytime", "anytime", "盘中随时可以操作"),
        ("plan.act_days", "thu, tue", ["tue", "thu"], "周二、周四"),  # in the week's own order
        ("plan.act_time", "9:05", "09:05", "09:05"),
        ("alerts.digest_times", "16:30，8:30 16:30", ["08:30", "16:30"], "08:30、16:30"),
        ("alerts.digest_times", "", [], "不发送"),
        ("alerts.timezone", "Asia/Shanghai", "Asia/Shanghai", "Asia/Shanghai"),
    ],
)
def test_a_value_written_out_becomes_what_the_settings_keep(name, said, kept, shown):
    value = preferences.settled(name, said)
    assert value == kept and type(value) is type(kept)
    assert preferences.worded(name, value) == shown
    assert preferences.settled(name, value) == value  # and settles to itself when the reader applies it


@pytest.mark.parametrize(
    ("name", "said", "why"),
    [
        ("plan.risk_budget_pct", "0.1", "0.5 到 100"),
        ("plan.risk_budget_pct", "一半", "0.5 到 100"),
        ("plan.lead_minutes", "30.5", "整数"),
        ("plan.lead_minutes", True, "整数"),  # a switch's answer is not a number
        ("analysis.daily_deep_limit", "100000", "0 到 500"),
        ("analysis.dossier_notes", "2", "6 到 60"),
        ("analysis.weigh_news", "maybe", "开关"),
        ("alerts.daily_model_budget_usd", "5%", "非负美元金额"),
        ("alerts.daily_model_budget_usd", "-1", "非负美元金额"),
        ("plan.judge_by", "the stars", "只能选"),
        ("plan.act_days", "", "一个或几个"),
        ("plan.act_days", "tue, someday", "一个或几个"),
        ("alerts.quiet_start", "25:00", "HH:MM"),
        ("alerts.digest_times", "08:00, 09:00, 10:00, 11:00, 12:00, 13:00, 14:00", "最多"),
        ("alerts.timezone", "Mars/Base", "时区"),
        ("alerts.timezone", "../etc/passwd", "时区"),
    ],
)
def test_what_a_preference_cannot_be_set_to_is_refused_with_the_reason(name, said, why):
    with pytest.raises(ValueError, match=why):
        preferences.settled(name, said)


def test_the_plans_numbers_have_one_range_for_the_page_and_for_a_proposal():
    numbers = (
        ("lead_minutes", LEAD_MINUTES),
        ("risk_budget_pct", RISK_BUDGET_PCT),
        ("position_max_pct", POSITION_MAX_PCT),
    )
    for name, (low, high) in numbers:
        assert preferences.CATALOGUE[f"plan.{name}"].between == (low, high)
        assert settings_problem({name: low}) is None and settings_problem({name: high}) is None
        assert settings_problem({name: high + 1}) and settings_problem({name: low / 2})


def test_the_assistant_is_shown_each_preference_where_the_reader_will_find_it(store):
    settings = Settings(store)
    settings.update({"plan": {"availability": "anytime", "risk_budget_pct": 8}})
    shown = {row["name"]: row for row in preferences.shown(settings)}
    assert list(shown) == list(preferences.CATALOGUE)
    assert shown["plan.risk_budget_pct"] == {
        "name": "plan.risk_budget_pct",
        "on_the_page": "设置 → 计划与节点 → 一只股票最多让账户亏多少 → 单只股票的风险预算（净值的 %）",
        "about": preferences.ABOUT["plan.risk_budget_pct"],
        "now": 8.0,
        "may_be": "0.5–100",
    }
    # What a setting does is said for every one of them, so that a model need not guess: the budget
    # marks a holding as over the reader's limit and bounds how far a stop may raise the ceiling, and
    # the ceiling is what a position is sized from, with conviction.
    assert all(row["about"].endswith("。") for row in shown.values())
    assert (
        "止损位" in shown["plan.risk_budget_pct"]["about"]
        and "不会自己减仓" in shown["plan.risk_budget_pct"]["about"]
    )
    most = shown["plan.position_max_pct"]
    assert most["on_the_page"].endswith("一只股票最多让账户亏多少 → 带止损时单只股票的仓位上限（净值的 %）")
    assert (most["now"], most["may_be"]) == (20.0, "10–100")
    assert "没有止损时仍按规则原来的上限" in most["about"] and "把握程度" in most["about"]
    assert shown["plan.lead_minutes"]["may_be"] == "1–240, a whole number"
    assert shown["plan.availability"]["now"] == "anytime"
    assert shown["plan.availability"]["may_be"]["scheduled"] == "只在固定的时间操作"
    assert shown["analysis.weigh_news"]["may_be"] == "on / off"
    assert "mon tue wed thu fri sat sun" in shown["plan.act_days"]["may_be"]


def test_where_a_setting_is_what_it_is_and_why_a_value_will_not_do_are_said_in_the_readers_language(
    store, monkeypatch
):
    """Where a setting is, what it is set to, what it does and why a value cannot be taken are the
    reader's: said in the language in force, each refusal one whole sentence. How a value is written
    is told to the assistant as it stands. The English is the test's own: what is tested is which texts
    are looked up, not how the table words them."""
    english = {
        "设置": "Settings",
        "计划与节点": "Plan and key dates",
        "我什么时候能手动操作": "When I can act",
        "一只股票最多让账户亏多少": "How much one stock may cost the account",
        "操作频率": "How often you act",
        "单只股票的风险预算（净值的 %）": "Risk budget per stock (% of equity)",
        "只在固定的时间操作": "Only at set times",
        "周二": "Tue",
        "周四": "Thu",
        "、": ", ",
        "；": "; ",
        "开": "on",
        "不发送": "none",
        "{code}（{words}）": "{code} ({words})",
        "“{label}”只能选：{offered}": "“{label}” can only be one of: {offered}",
        "“{label}”要填 {low} 到 {high} 之间的数": "“{label}” takes a number from {low} to {high}",
        "提前多少分钟提醒": "Alert lead time (minutes)",
        "“{label}”要填 {low} 到 {high} 之间的整数": "“{label}” takes a whole number from {low} to {high}",
        preferences.ABOUT["plan.risk_budget_pct"]: "What the budget does.",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    settings = Settings(store)

    def told() -> tuple[list[str], list[str], dict]:
        values = [
            preferences.place("plan.act_days"),
            preferences.worded("plan.act_days", ["tue", "thu"]),
            preferences.worded("alerts.quiet_enabled", True),
            preferences.worded("alerts.digest_times", []),
            preferences.worded("plan.availability", "scheduled"),
        ]
        refusals = []
        for name, said in (
            ("plan.availability", "sometimes"),
            ("plan.risk_budget_pct", "200"),
            ("plan.lead_minutes", "30.5"),
        ):
            with pytest.raises(ValueError) as refused:
                preferences.settled(name, said)
            refusals.append(str(refused.value))
        row = next(row for row in preferences.shown(settings) if row["name"] == "plan.risk_budget_pct")
        return values, refusals, row

    # In Chinese, everything reads as it always has.
    values, refusals, row = told()
    assert values == [
        "设置 → 计划与节点 → 我什么时候能手动操作",
        "周二、周四",
        "开",
        "不发送",
        "只在固定的时间操作",
    ]
    assert refusals == [
        "“操作频率”只能选：anytime（盘中随时可以操作）；scheduled（只在固定的时间操作）",
        "“单只股票的风险预算（净值的 %）”要填 0.5 到 100 之间的数",
        "“提前多少分钟提醒”要填 1 到 240 之间的整数",
    ]
    assert row["about"] == preferences.ABOUT["plan.risk_budget_pct"]

    wording.use("en")
    values, refusals, row = told()
    assert values == [
        "Settings → Plan and key dates → When I can act",
        "Tue, Thu",
        "on",
        "none",
        "Only at set times",
    ]
    # A label the table does not have is said in Chinese, never left out; a value's code stays as it is.
    assert refusals == [
        "“How often you act” can only be one of: anytime (盘中随时可以操作); scheduled (Only at set times)",
        "“Risk budget per stock (% of equity)” takes a number from 0.5 to 100",
        "“Alert lead time (minutes)” takes a whole number from 1 to 240",
    ]
    assert row["on_the_page"] == (
        "Settings → Plan and key dates → How much one stock may cost the account"
        " → Risk budget per stock (% of equity)"
    )
    assert row["about"] == "What the budget does."
    assert row["may_be"] == "0.5–100"  # how a value is written: the assistant's, as it stands
