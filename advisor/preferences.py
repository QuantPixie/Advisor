"""The reader's preferences: the rule cards of the Settings page, in the page's own words.

Settings are kept under names of ours (``plan.risk_budget_pct``); what the reader sees is a card, a
heading on it and a label. This catalogue joins the two. The assistant reads the rule settings
through it, so that it can say where a setting is in words the reader will find on the page, and it
may put a change to any one of them before the reader (``Assistant.propose_setting``) - within what
the setting may be set to, which is checked when the change is drawn up and again when the reader
applies it.

What is listed is how the dashboard should behave for this reader: when a story earns a full
analysis, when an alert is worth interrupting them, how a plan fits their day and how much of the
account one stock may put at risk. What is not listed stays out of the assistant's reach: whatever
connects the dashboard to the outside (data sources, the brokerage account, alert channels, the
model channel) and its credentials, the password, and every switch that lets an order be sent.
Those are changed by the reader's own hand on the page, and a test keeps this list clear of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any
from zoneinfo import ZoneInfo

from . import tuning, wording
from .dossier import KEPT_MIN
from .planner import (
    AVAILABILITY,
    CHECKPOINT_MODES,
    JUDGES,
    LEAD_MINUTES,
    POSITION_MAX_PCT,
    RISK_BUDGET_PCT,
    WEEKDAY_LABELS,
    WEEKDAYS,
    settings_problem,
)
from .settings import DEFAULTS, Settings
from .util import finite

SWITCH = {"on": True, "off": False, "true": True, "false": False, "开": True, "关": False}
MOST_TIMES = 6  # digests in one day
_APART = re.compile(r"[,，、;；\s]+")  # what stands between the items of a list written out as text


@dataclass(frozen=True)
class Preference:
    """One setting of a rule card: where the page shows it, what it calls it, what it may be set to
    and what it does. The page's words are kept as the page writes them, in Chinese, and said in the
    reader's language where they are shown."""

    where: tuple[str, ...]  # the card it is on, then the heading it is under where the card has several
    label: str  # the page's own name for it
    kind: str  # "number" | "usd" | "switch" | "choice" | "time" | "times" | "days" | "zone"
    between: tuple[float, float] = (0, 0)  # a number's range, both ends included
    choices: dict[str, str] = field(default_factory=dict)  # a choice's values, and the page's words for each
    does: str = ""  # what it does, in a sentence or two (``ABOUT``); none where the label says it all

    @property
    def about(self) -> str:
        """What it does, in the reader's language."""
        if self.does:
            return wording.say(self.does)
        return wording.say("{label}。", label=wording.say(self.label))


def _number(where: tuple[str, ...], label: str, low: float, high: float) -> Preference:
    return Preference(where, label, "number", (low, high))


ANALYSIS, ALERTS = ("分析规则",), ("提醒规则",)
ACTING = ("计划与节点", "我什么时候能手动操作")
KEY_DATES = ("计划与节点", "关键时间节点怎么处理")
RISK = ("计划与节点", "一只股票最多让账户亏多少")

# Keyed by section and key of ``settings.DEFAULTS``. The ranges of the first two cards are limits on
# what may be proposed, wide enough for any sensible wish; the plan's are the plan's own rules.
LISTED: dict[str, Preference] = {
    "analysis.deep_threshold": _number(ANALYSIS, "触发深度分析的新闻重要度", 0, 100),
    "analysis.debounce_seconds": _number(ANALYSIS, "等待同一事件更多报道（秒）", 0, 3600),
    "analysis.fresh_hours": _number(ANALYSIS, "只自动分析多少小时内的新闻", 1, 720),
    "analysis.daily_deep_limit": _number(ANALYSIS, "每日深度分析上限", 0, 500),
    "analysis.review_days": _number(ANALYSIS, "无新闻时每隔几天复评", 0, 90),
    "analysis.anomaly_move_pct": _number(ANALYSIS, "触发异动分析的单日涨跌（%）", 1, 50),
    "analysis.anomaly_volume_ratio": _number(ANALYSIS, "触发异动分析的放量倍数", 1, 50),
    "analysis.dossier_notes": _number(ANALYSIS, "背景档案带多少条要点", KEPT_MIN, 60),
    "analysis.weigh_news": Preference(ANALYSIS, "新消息先对照现有计划", "switch"),
    "analysis.wider_evidence": Preference(ANALYSIS, "把季度变化、同行与大盘交给分析师", "switch"),
    "analysis.comparison_research": Preference(ANALYSIS, "自动查找同行与行业 ETF", "switch"),
    "alerts.min_importance": _number(ALERTS, "推送的最低重要度", 0, 100),
    "alerts.urgent_importance": _number(ALERTS, "紧急提醒的重要度", 0, 100),
    "alerts.cooldown_minutes": _number(ALERTS, "同一股票的提醒冷却（分钟）", 0, 1440),
    "alerts.daily_model_budget_usd": Preference(ALERTS, "每日模型预算（美元）", "usd"),
    "alerts.timezone": Preference(ALERTS, "时区", "zone"),
    "alerts.digest_times": Preference(ALERTS, "定时简报时间", "times"),
    "alerts.quiet_enabled": Preference(ALERTS, "免打扰时段", "switch"),
    "alerts.quiet_start": Preference(ALERTS, "免打扰开始", "time"),
    "alerts.quiet_end": Preference(ALERTS, "免打扰结束", "time"),
    "plan.availability": Preference(ACTING, "操作频率", "choice", choices=AVAILABILITY),
    "plan.act_time": Preference(ACTING, "通常在几点操作", "time"),
    "plan.act_days": Preference(ACTING, "哪几天", "days"),
    "plan.checkpoint_mode": Preference(KEY_DATES, "到时怎么办", "choice", choices=CHECKPOINT_MODES),
    "plan.lead_minutes": _number(KEY_DATES, "提前多少分钟提醒", *LEAD_MINUTES),
    "plan.judge_by": Preference(KEY_DATES, "由谁判断", "choice", choices=JUDGES),
    "plan.break_quiet_hours": Preference(KEY_DATES, "可以打破免打扰", "switch"),
    "plan.risk_budget_pct": _number(RISK, "单只股票的风险预算（净值的 %）", *RISK_BUDGET_PCT),
    "plan.position_max_pct": _number(RISK, "带止损时单只股票的仓位上限（净值的 %）", *POSITION_MAX_PCT),
}
# What each one does. The assistant explains a setting from this and a proposal's card shows it beside
# the assistant's own reason: a reason is written by a model, which may get a setting's effect wrong.
ABOUT = {
    "analysis.deep_threshold": (
        "新闻经初筛得到的重要度达到这个数，才触发深度研判：调低更敏感，模型调用也更多。"
    ),
    "analysis.debounce_seconds": "重要新闻到来后先等这么多秒再研判，让同一件事的后续报道攒到一起。",
    "analysis.fresh_hours": "只有发布不超过这么多小时的新闻才会自动触发研判，更早的只存档。",
    "analysis.daily_deep_limit": (
        "一天里自动触发的深度研判最多这么多次，到了就跳过；止损触发、计划里的事件和你自己发起的研判"
        "不受它限制。"
    ),
    "analysis.review_days": "一只股票这么多天没有新的研判，就自动复评一次；0 表示关闭。",
    "analysis.anomaly_move_pct": (
        "单日涨跌达到这个百分比（并且不小于这只股票平日波动的 2.5 倍），最近三小时又没有做过研判时，"
        "触发一次异动研判。"
    ),
    "analysis.anomaly_volume_ratio": "成交量达到平时的这么多倍、当天涨跌又不小于 2% 时，触发一次异动研判。",
    "analysis.dossier_notes": (
        "每次研判带上这么多条背景要点；超过这个数就自动合并精简，被替换的要点归档保存、可以恢复。"
    ),
    "analysis.weigh_news": (
        "开启后，重要新闻先由一个快的模型对照现有计划，旧闻或不影响计划的不再做深度研判；"
        "关闭后每条重要新闻都触发一次深度研判。"
    ),
    "analysis.wider_evidence": (
        "开启后，每次研判的材料里带上近几个季度的变化、它相对同行和行业的强弱、大盘环境，以及它独自大涨大跌的日子；"
        "关闭后这些照样计算、显示在个股页，每份研判仍记下一份摘要，只是不交给分析师。规则不会据此改动结论。"
    ),
    "analysis.comparison_research": "Agent 查证公开资料后补齐空白项。手动设置优先。",
    "alerts.min_importance": "重要度达到这个数的提醒才推送到你的提醒渠道，低于它只记录在看板里。",
    "alerts.urgent_importance": "达到这个重要度就算紧急。交易日可打破免打扰和冷却，休市日只记在看板。",
    "alerts.cooldown_minutes": (
        "同一只股票两次推送之间至少隔这么多分钟；紧急提醒和计划步骤的提醒不受它限制。"
    ),
    "alerts.timezone": "免打扰时段、定时简报和“通常在几点操作”都按这个时区算。",
    "alerts.daily_model_budget_usd": (
        "按美东自然日和 API 标价估算，达到预算每天提醒一次。可在模型页设置暂停。填 0 关闭预算。"
    ),
    "alerts.digest_times": "工作日在这些时刻发送简报。美东周末和美股全天休市日不发。留空可关闭简报。",
    "alerts.quiet_enabled": (
        "免打扰时段内的普通提醒只记在看板。交易日的紧急提醒照常推送，计划提醒看“可以打破免打扰”。"
        "美东周末和美股全天休市日，只有正常的日内建仓、平仓结果可以推送。"
    ),
    "alerts.quiet_start": "免打扰时段从这个时刻开始。",
    "alerts.quiet_end": "免打扰时段到这个时刻结束。",
    "plan.availability": (
        "你是盘中随时能操作，还是只在固定的时间操作。计划照这个来安排；只在固定时间操作时，价位到了的"
        "提醒攒到那个时间之前一起发，止损除外。"
    ),
    "plan.act_time": "只在固定时间操作时，你通常几点看盘：当天的操作清单赶在这之前发给你。",
    "plan.act_days": "只在固定时间操作时，一周里哪几天能操作。",
    "plan.checkpoint_mode": (
        "计划里的关键日子到来时怎么办：只提前提醒，到点由系统判断后告诉你结论，或者两样都做。"
    ),
    "plan.lead_minutes": "关键时间点的提醒和当天的操作清单，提前这么多分钟发出。",
    "plan.judge_by": (
        "到点的判断由谁来做：能读指标的用指标、否则交给模型，只用指标，或者都交给模型。模型的结论能不能"
        "触发预授权的订单，由“访问与下单”里的开关另行决定。"
    ),
    "plan.break_quiet_hours": (
        "开启后，计划的步骤需要你处理时，免打扰时段内也会提醒；关闭后这段时间只记在看板里。"
    ),
    "plan.risk_budget_pct": (
        "按计划的止损位算，一只股票最多可以让账户亏掉净值的这个百分比。持仓超过它、计划又没有减仓或"
        "加保护时，研判会写明并提高重要度，计划卡片也会标出。带止损的计划，新研判的仓位上限不会超过它"
        "在止损位允许的仓位：止损离得很远时，上限会低于评级表里的数字。它不会自己减仓，也不改已有的订单。"
    ),
    "plan.position_max_pct": (
        "计划带着止损时，单只股票最多可以占净值的这个百分比：评级最高的公司用这个数，评级越低按比例越小，"
        "波动很大或消息操纵风险高的再打折，并且不超过风险预算在止损位允许的仓位。计划没有止损时仍按规则"
        "原来的上限（最高 10%）。默认仓位按上限乘以把握程度的最终分再除以 100。"
        "把握程度是主观评分，不代表胜率。"
    ),
}
CATALOGUE = {name: replace(listed, does=ABOUT[name]) for name, listed in LISTED.items()} | {
    f"tuning.{key}": _number((tuning.TITLE,), field.label, field.low, field.high)
    for key, field in tuning.FIELDS.items()
}
# How a value is written out in a proposal, for the kinds whose answer is the same for every setting.
# The assistant is told it as it stands, beside the page's words for the setting.
WRITTEN = {
    "usd": "USD >= 0 (0 = off)",
    "switch": "on / off",
    "time": "HH:MM",
    "times": f"HH:MM, several allowed (at most {MOST_TIMES}), separated by commas; empty to send nothing",
    "days": f"one or more of {' '.join(WEEKDAYS)}, separated by commas",
    "zone": "an IANA time zone name, for example Asia/Shanghai",
}


def _whole(name: str) -> bool:
    """Whether a number is kept whole: it is, where the default is."""
    section, _, key = name.partition(".")
    return isinstance(DEFAULTS[section][key], int)


def _clock(said: str) -> str:
    """A time of day as the settings keep it: HH:MM."""
    found = re.fullmatch(r"(\d{1,2})[:：](\d{2})", said.strip())
    if not found or int(found[1]) > 23 or int(found[2]) > 59:
        raise ValueError(wording.say("时间要写成 HH:MM，例如 15:30"))
    return f"{int(found[1]):02d}:{found[2]}"


def place(name: str) -> str:
    """Where the reader finds a preference: the page, the card, and the heading it is under."""
    return " → ".join((wording.say("设置"), *map(wording.say, CATALOGUE[name].where)))


def settled(name: str, said: Any) -> Any:
    """``said`` as a value this preference may be set to, in the type the settings keep it in.

    Takes a value written out as text (a list as items apart by commas) or one already settled.
    Raises ``ValueError`` saying, in the reader's words, why the preference cannot be set to it.
    """
    listed = CATALOGUE.get(name)
    if listed is None:
        raise ValueError(wording.say("没有这样一项可以提议修改的设置"))
    label, text = wording.say(listed.label), said.strip() if isinstance(said, str) else said
    items = _APART.split(text) if isinstance(text, str) else text if isinstance(text, list) else [text]
    items = [str(item).strip() for item in items if str(item).strip()]
    value: Any
    if listed.kind == "usd":
        value = finite(str(text))
        if value is None or value < 0:
            raise ValueError(wording.say("每日模型预算请填写非负美元金额，填 0 关闭提醒。"))
    elif listed.kind == "number":
        low, high = listed.between
        try:
            number = float(text.rstrip("%％") if isinstance(text, str) else text)
        except (TypeError, ValueError):
            number = float("nan")
        if isinstance(text, bool) or not low <= number <= high or (_whole(name) and not number.is_integer()):
            span = {"label": label, "low": f"{low:g}", "high": f"{high:g}"}
            raise ValueError(
                wording.say("“{label}”要填 {low} 到 {high} 之间的整数", **span)
                if _whole(name)
                else wording.say("“{label}”要填 {low} 到 {high} 之间的数", **span)
            )
        value = int(number) if _whole(name) else number
    elif listed.kind == "switch":
        value = text if isinstance(text, bool) else SWITCH.get(str(text).lower())
        if value is None:
            raise ValueError(wording.say("“{label}”是一个开关：填 on（开）或 off（关）", label=label))
    elif listed.kind == "choice":
        if text not in listed.choices:
            offered = wording.say("；").join(
                wording.say("{code}（{words}）", code=code, words=wording.say(words))
                for code, words in listed.choices.items()
            )
            raise ValueError(wording.say("“{label}”只能选：{offered}", label=label, offered=offered))
        value = text
    elif listed.kind == "time":
        value = _clock(str(text))
    elif listed.kind == "times":
        value = sorted({_clock(item) for item in items})
        if len(value) > MOST_TIMES:
            raise ValueError(wording.say("“{label}”最多填 {count} 个", label=label, count=MOST_TIMES))
    elif listed.kind == "days":
        chosen = {item.lower() for item in items}
        if not chosen or not chosen <= set(WEEKDAYS):
            days = " ".join(WEEKDAYS)
            raise ValueError(
                wording.say(
                    "“{label}”要填 {days} 中的一个或几个，用逗号分隔（周一到周日）", label=label, days=days
                )
            )
        value = [day for day in WEEKDAYS if day in chosen]
    else:  # a time zone, by the name the system's own database knows it under
        try:
            ZoneInfo(str(text))
        except (ValueError, OSError, KeyError):
            raise ValueError(
                wording.say("“{label}”要填 IANA 时区名，例如 Asia/Shanghai", label=label)
            ) from None
        value = str(text)
    section, _, key = name.partition(".")
    if section == "plan" and (problem := settings_problem({key: value})):
        raise ValueError(problem)
    return value


def worded(name: str, value: Any) -> str:
    """A value of a preference as the page shows it, in the reader's language."""
    listed = CATALOGUE[name]
    if listed.kind == "switch":
        return wording.say("开") if value else wording.say("关")
    if listed.kind == "choice":
        return wording.say(listed.choices.get(value, str(value)))
    if listed.kind == "days":
        return wording.joined(wording.say(WEEKDAY_LABELS.get(day, day)) for day in value)
    if listed.kind == "times":
        return wording.joined(value) or wording.say("不发送")
    return f"{value:g}" if listed.kind == "number" else str(value)


def shown(settings: Settings, *, advanced: str | None = None) -> list[dict[str, Any]]:
    """Every preference as the assistant is shown it: our name for it, where the reader finds it and
    what it does (both in the reader's words, so that it names a setting as the page does), what it
    is now, and how a new value for it is written."""
    rows = []
    for name, listed in CATALOGUE.items():
        section, _, key = name.partition(".")
        if advanced == "" and section == "tuning":
            continue
        if advanced and (section != "tuning" or tuning.group(key) != advanced):
            continue
        low, high = listed.between
        written = f"{low:g}–{high:g}{', a whole number' if _whole(name) else ''}"
        rows.append(
            {
                "name": name,
                "on_the_page": f"{place(name)} → {wording.say(listed.label)}",
                "about": listed.about,
                "now": settings[section][key],
                "may_be": wording.labels(listed.choices) or WRITTEN.get(listed.kind, written),
            }
        )
    return rows
