"""The operating plan: an advisory turned into steps a part-time investor can follow.

The model proposes where to buy and in what proportions, where to get out, and which events call
for a decision. A plan runs to more than one step ahead: an event has two or three named outcomes,
and a step may wait for one of them (``after``) or be withdrawn by one (``until``), so the plan
already says what follows each way things can go. These rules make the proposal consistent (prices
in order, weights adding up to 100, a stop under every entry), say which steps are live once given
outcomes have come true (``table``), size each step from the account as it is today, say when a
step's condition is met, and turn a step into an order ticket. Nothing here places an order.

A plan is kept as it was written: ``entries``, ``stop`` and ``targets`` hold what is live from the
start, ``later`` what hangs on an outcome, ``checkpoints`` the events. Whoever acts on a plan reads
it through ``table``, which answers in those same words for any set of outcomes.

Steps carry ids the rest of the system refers to: ``b1…`` buys from the highest price down,
``s1`` the stop, ``t1…`` targets from the lowest up, ``r1…`` sales an outcome calls for at once,
``c1…`` events in the order they can come up. An outcome is ``c1.a``: outcome ``a`` of event ``c1``.

Every step is one order, and nothing a plan asks for takes two. A step is a line of its own: "if
the price comes to this, do that", or "if this outcome comes, do that". ``ways`` says how each can be
carried out as it stands today - left with the broker now, or watched for here - and ``step_order``
and ``advance`` say what the one order is, sent by hand or confirmed in advance. Two lines are one
order in a single case: a holder's stop and the one target that sells everything, which a broker
takes as a pair of which either cancels the other (``exits_together``).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from itertools import zip_longest
from typing import Any

from .. import wording
from ..schemas import BULLISHNESS
from ..util import MARKET_TZ, cents, clamp, finite, parse_iso, pct_change, rounded
from . import answer_words, checkpoints
from .cite import plain
from .overlays import NAMES as OPTION_NAMES
from .price_words import CJK

MAX_SAFE_SHARES = 2**53 - 1  # integral quantities that round-trip through the dashboard
LOT = 100  # shares one option contract stands for: what a position is rounded up to at the reader's wish
MAX_LOTS = 100  # how many whole lots a reader may ask one plan to come to
MAX_ENTRIES, MAX_TARGETS, MAX_CHECKPOINTS = 4, 3, 6
MAX_LATER = 6  # steps of one kind that a plan may hang on outcomes
CHECKPOINT_HORIZON = timedelta(days=120)
SESSION_DECISION_TIME = time(15, 30)  # a day's decision is taken half an hour before the close
# How long pushed prices have to stay beyond a line judged on a touch before it counts as reached.
# They come as one batch a second, each the last trade of that second, so three seconds means that
# the trade which opens a crossing never settles it: that takes a later batch, heard this much
# later - a trade made at least two seconds after the first - and, where a stock trades every
# second, four batches in a row with none of them back on the near side.
PUSH_HOLD_SECONDS = 3.0
# A line judged on a touch may come before the open or after the close, where a broker fills limit
# orders alone. An order confirmed in advance for those hours as well is sent there with its limit
# this many percent past the price at that moment, on the side that fills: enough to trade at once
# in a thin market, too little to matter.
EXTENDED_PAST_PCT = 0.3
# In the night session (20:00 to 4:00 in New York) a line is judged by the night's own readings and
# by nothing else: a trade made in the session under way, and a book - both sides of it, the bid
# under the ask - that changed no longer ago than this many seconds. A book left standing since
# before that says where somebody once was, and a feed that is fifteen minutes behind never passes.
NIGHT_BOOK_SECONDS = 300.0
NIGHT_CLOCK_SLACK = timedelta(seconds=5)  # how far ahead of ours a source's clock may stand
# What a limit order is good for where it may fill before the open and after the close as well.
# ``gtc_ext``: till it is cancelled, in every session - the broker's own documentation takes a limit
# order for the extended hours as good for its day or till cancelled. ``EXTENDED_TIF`` is what an
# order confirmed in advance goes out as in those hours (``ticket.standing_ticket``), ``RESTING_TIF``
# what a plain limit order of the plan is when it is left with the broker (``step_order``). Should a
# broker not take such an order, the words these had before are ``day_ext`` - good for its day, and
# cancelled by the broker at 20:00 - and ``gtc``, which fills in the regular session only.
EXTENDED_TIF = "gtc_ext"
RESTING_TIF = "gtc_ext"
# A buy confirmed in advance goes on under a new plan while its tranche is still worth at least this
# share of what it was: conviction moves a few points with every analysis, and that alone is no new plan.
KEPT_SIZE = 0.8
# Where a default ladder puts its tranches inside the entry zone (1 is the top of it), and their weights.
DEFAULT_LADDERS = {"buy": ((1.0, 60), (0.5, 40)), "accumulate": ((1.0, 34), (0.5, 33), (0.0, 33))}
METRICS = {
    "price": "现价",
    "gain_pct": "持仓浮动盈亏（%）",
    "day_change_pct": "当日涨跌幅（%）",
    "rsi": "RSI(14)",
    "volume_ratio": "成交量相对近 20 日均量的倍数",
    "vs_ma50_pct": "现价相对 50 日均线的偏离（%）",
    "excess_1m_pct": "近一个月相对标普 500 的超额（%）",
    "sector_vs_ma50_pct": "行业 ETF 相对其 50 日均线的偏离（%）",
    "peers_above_ma50_pct": "同行里站上 50 日均线的比例（%）",
}
# Indicators of the slower kind: where a stock stands against its own average, the market, its
# sector, its peers. A checkpoint may be decided by one - the reader is told the outcome and what
# the plan says to do - but an order is never confirmed in advance for it, and none is sent on it
# (``Planner.standing_terms``, ``Planner._checkpoint``, ``Desk.prepare_standing``). Two of them read
# off a list the reader may change any day, which would change what "half the peers" means under an
# order already confirmed; and none has been shown yet to tell what it is hoped to tell.
ADVISORY_METRICS = frozenset({"vs_ma50_pct", "excess_1m_pct", "sector_vs_ma50_pct", "peers_above_ma50_pct"})
READ_AROUND = frozenset({"sector_vs_ma50_pct", "peers_above_ma50_pct"})  # read off ``Research.setting``
PEERS_TO_COUNT = 4  # fewer peers with a fifty-day average than this, and their share above it is not read


def advisory(checkpoint: dict[str, Any] | None) -> bool:
    """Whether an event is of the kind that only ever tells the reader: decided by one of the slower
    indicators (``ADVISORY_METRICS``), or named as one by the analyst though it cannot be read as one
    (``slower``: three outcomes, or no line to hold the reading to). The second is the same question
    put badly, and what holds for the first holds for it: no order waits on it, and no model answers it."""
    checkpoint = checkpoint or {}
    return bool(checkpoint.get("slower")) or (checkpoint.get("check") or {}).get("metric") in ADVISORY_METRICS


OUTCOME_KEYS = ("a", "b", "c")
PROTECTIONS = {
    "put": "protective_put",
    "put_spread": "put_spread",
    "collar": "collar",
}  # as ``overlays`` names them
# An order in the stock's options confirmed in advance is filed under a step of its own, named after
# the step its use is the counterpart of - ``position`` for protection of the holding - and under
# the use as its condition. No step of a plan has such an id, so nothing that deals in a plan's own
# steps ever takes one of these for its own.
OPTION_STEP = "option:"
# How a step is carried out is the reader's to choose: in shares, which is what the plan's own order
# for it is, or with the use of options that is its counterpart (``overlays``). By the kind of step:
# a tranche is waited for with a put sold at its price or, once its price has come, bought as a call;
# a target is waited for with a call sold there; and the holding as a whole (``position``) is
# protected by its stop or by a put. The choice is kept with the advisory (``plan_ways``), by the
# step's id, and a new plan inherits it only by rule (``ways_kept``).
STOCK = "stock"
POSITION = "position"
WAYS = {
    "buy": ("cash_secured_put", "long_call"),
    "target": ("covered_call",),
    POSITION: ("protective_put", "put_spread", "collar"),
}
# A plan written before events had named outcomes asked a question with two answers.
YES_OR_NO = (("yes", "是", "if_yes"), ("no", "否", "if_no"))


_OTHER_BASIS = re.compile(
    r"指定(?:批次|仓位|交易仓)|(?:只|仅)(?:减持|卖出?|退出|减仓)(?:新增|本轮|本次|这一批|该批|短线仓|交易仓)"
    r"|(?:初始|最初|首次(?:触发|卖出|减仓)?前?|原始)(?:的)?(?:全部|总)?持仓"
    r"|(?:可(?:卖出?|售|出售)|未受保护)(?:数量|部分|持仓|股数|股份)?(?:为分母|为基数|的?\d)"
    r"|(?:交易仓|短线仓|新增仓位)(?:为基数|为分母|的?\d)"
    r"|(?:只|仅)(?:作|做|供)?(?:观察|监测|跟踪|提醒)|暂不卖出|分母不明"
    r"|\b(?:specific (?:lots?|shares)|"
    r"(?:initial|original|available|free|sellable|unprotected|unencumbered) (?:positions?|holdings?|shares?)|"
    r"(?:observe|watch|monitor|alert|notify|review)[- ]only|"
    r"(?:do not|never|don['’]t) (?:sell|trim|exit) (?:yet|for now)|"
    r"unknown denominator|denominator (?:is )?(?:unclear|unknown))\b"
    r"|(?:\b(?:sell|exit|trim|reduce|liquidate)(?: only)?|"
    r"(?:\d+(?:\.\d+)?\s*(?:%|percent)|\b(?:half|a quarter|one[- ]third)) of)"
    r" (?:the |our )?(?:trading|tactical|short[- ]term|newly bought|incremental) "
    r"(?:lots?|shares?|tranches?|positions?|sleeves?)\b",
    re.I,
)


def review_terms_match(text: str, pct: float) -> bool:
    """A review can suggest a fraction of all shares held then, never infer a named lot."""
    if not pct:
        return True
    compact = re.sub(r"\s+", "", text)
    if _OTHER_BASIS.search(compact) or _OTHER_BASIS.search(text):
        return False
    # Do not borrow a fraction from the probability of an outcome, a drawdown or another price.
    for amount in re.findall(
        r"\b(?:sell|trim|reduce|cut|exit)(?: (?:by|another|about|approximately))? "
        r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)",
        text,
        re.I,
    ):
        if float(amount) != pct:
            return False
    if pct == 100 and re.search(r"底仓|保留|不动|长期仓|核心仓|\bcore\b", text, re.I):
        return False
    return all(
        float(number) == pct
        for number in re.findall(
            r"(?:卖出|减持|减仓)(?:当时|届时)?(?:剩余|全部|总)?(?:持仓的?)?(\d+(?:\.\d+)?)[%％]", compact
        )
    )


def outcome_named(outcome: dict[str, Any]) -> str:
    """An outcome's name as the reader is told it: the model's own as written, the two answers above
    in the reader's language. The label itself stays as it is, since a later plan's outcomes are
    matched by it."""
    answers = {key for key, _, _ in YES_OR_NO}
    return wording.say(outcome["label"]) if outcome["key"] in answers else outcome["label"]


def review_response(outcome: dict) -> str:
    """The condition as a reader sees it after a check. Never change the archived plan.

    Older drafts explicitly assigned fact finding to the reader. Keep every condition,
    number and instruction to approve or trade by hand. In particular, a condition is
    not proof that the agent has met it. Never use this display text in a decision.
    """
    text = outcome.get("then") or ""
    if re.search(r"无需|无须|不(?:用|需|必|再|能)|禁止|仅限", text):
        return text
    return re.sub(r"(?:由读者)?(?:人工|手动)(?=核对|复核|核实|查证|核查)", "", text)


# An outcome after which the plan goes on as it was, in the words the writer of plans is given for it.
AS_PLANNED = re.compile(r"\s*(?:按原计划继续|carry on as planned)", re.I)
CLAUSES = re.compile(r"[，,。；;：:！!\n]|\.(?!\d)|但|不过|同时|\b(?:but|then|and)\b", re.I)
# What one does about a position, and what one has of it: the holding and its orders.
_DEED = (
    r"(?:买(?!入?条件|[点方家])入?|卖(?!出?条件|[点方家压])出?|[加减清平补建开移转换]仓|加[码注]|(?:平|减|砍|清|处理)掉|清[空光]|"
    r"减持|增持|减半|出售|抛|离场|[进入]场|退出|了结|套现|落袋|兑现(?=一|部分|利润|收益|浮盈)|撤(?![证诉])|取消|作废|"
    r"调整|(?<!整)改(?![善用期革组])|对冲(?!基金)|做空(?!机构|报告|者)|追[涨高买]|抄底|接回|止盈|止损|行权|"
    r"(?<!客户)下单|(?:确认|核对|检查)(?:所有|全部)?订单|换成|锁定(?!期)|不再?(?:持有|保留)|只(?:保?留|持有)|"
    r"(?:[减砍降留]|(?<!超)出)掉?(?:一半|[一二三四五六七八九两]成)|[减砍留]\s*\d+(?:\.\d+)?\s*(?:%|％|[成股手张])|"
    r"控制在|[升降调减加增压][至到]|[上下]移|"
    r"\b(?:buy|sell|trim|cut|reduce|add|close|exit|cancel|hedge|raise|lower|move|roll|take|switch|unwind|"
    r"liquidate|tighten|halve|purchase|dispose of|scale (?:in|out)|sell off|take profits?|"
    r"(?:increase|decrease) (?:the )?(?:position|stake|holding)|place (?:an? |the )?order)\b)"
)
_THING = (
    r"(?:仓位|底仓|持仓|头寸|敞口|保证金|\d+\s*股|期权|认沽|认购|限价单|挂单|(?:剩余|剩下|未成交|原有|全部)的?委托|[加减]仓单|"
    r"买卖单|买单|卖单|止盈单?|止损单?|触价|"
    r"\b(?:positions?|shares|stake|(?:(?:buy|sell|limit|stop) )?orders?|stops?|targets?|puts?|calls?|"
    r"options?)\b)"
)
DEEDS, THINGS = re.compile(_DEED, re.I), re.compile(_THING, re.I)
# Left undone, or done by others. The second asks for something once it says "then" or "at once".
UNDONE = re.compile(
    r"(?:不|别|勿|无需|无须|没有?|未)(?:[要必用需能会宜应该再另外新增追加续开挂下]|急[着于]|主动|自动|继续|提前|"
    r"单独|立即|立刻|马上|赶紧|尽快|发出|下达)*"
    rf"{_DEED}(?:或?{_DEED}|[或、和及]?{_THING})*|"
    r"^\s*不因(?!.*(?:则|就|便|而是|直接|立即|马上)).*|"
    r"被(?:强制)?(?:出售|卖出|抛售|平仓)|"
    r"\b(?:not(?: a reason to)?|never|don't|no need to|without)\s+"
    rf"(?:(?:to|yet|any|further|more)\s+)*{_DEED}(?:\s+{_THING})?",
    re.I,
)
KEPT = re.compile(
    r"不变|不动|保留|保持|持有|照挂|照常|照旧|挂着|留着|拿着|维持|兜底|托底|作为|按原|仍在|仍是|(?<!无)有效(?![跌突站])|"
    r"\b(?:keep|hold|leave|unchanged|stays?|remains?|still|in place)\b",
    re.I,
)
# Whoever writes this wants something done, whatever it is.
URGED = re.compile(
    r"必须|务必|记得|立即|立刻|马上|赶紧|尽快|把(?!握|关)|(?<![申邀聘提])请[你您先在于核确]|^\s*请(?!求)|"
    r"\b(?:must|immediately|at once|right away|make sure|submit|please)\b",
    re.I,
)


def _asks(clause: str) -> bool:
    """Whether a part of what follows an outcome reads like a thing to do. Whatever it says of the
    position or its orders does, unless they are said to stay as they are."""
    left = UNDONE.sub("", clause)
    if KEPT.search(left):
        left = THINGS.sub("", left)
    return bool(DEEDS.search(left) or THINGS.search(left) or URGED.search(left))


def goes_on(outcome: dict) -> bool:
    """Whether this outcome asks nothing of the reader. The words for it may be followed by a reminder
    of what stays as it is, or of what does not count."""
    text = re.sub(r"\[[^\]]*\]", "", outcome.get("then") or "")
    said = AS_PLANNED.match(text)
    if said and not CJK.search(text):
        return answer_words.quiet(answer_words.english(text[said.end() :]))
    return not text.strip() or bool(said and not any(map(_asks, CLAUSES.split(text[said.end() :]))))


# What the reader may say of a price they were asked about (``market_checks``), in the plan's words:
# that they want to be asked again when it comes again, or that with this answer it is over.
_LOOK = r"(?:复核|核[对实查价]|询问|提醒|跟踪|监测|观察|检查|判断|等待)"
_CHECK = r"(?:recheck|review|check|ask|monitor|watch|remind)(?:ing|s)?"
AGAIN = re.compile(
    rf"(?:再次?|重新|继续|下次|后续|下一?个?交易日).*{_LOOK}"
    rf"|\b(?:continue|keep|resume) (?:to )?{_CHECK}\b"
    rf"|\b{_CHECK} (?:me |the price |the reader )?(?:again|next (?:session|trading day))\b",
    re.I,
)
OVER = re.compile(
    rf"(?:不再|不必|不用|无需|无须|停止|结束|取消).*{_LOOK}"
    rf"|\b(?:stop|end|cancel|discontinue|no (?:more|further)|do not|don['’]t|no need to) "
    rf"(?:the |this )?{_CHECK}\b",
    re.I,
)
PUT_OFF = re.compile(
    rf"(?:暂缓|暂停|推迟|延后|延迟|延期)(?:本次|立即|全部)*{_DEED}"
    r"|\b(?:defer|postpone|delay|pause) (?:the )?(?:sale|exit|purchase|selling|buying)\b",
    re.I,
)


def comes_back(outcome: dict) -> bool:
    """Whether a price the reader was asked about is watched again after this answer: the answer says
    so, its name says that they leave things as they are, or it has them do nothing."""
    label = outcome["label"]
    if not CJK.search(f"{label}{outcome.get('then') or ''}"):
        return answer_words.comes_back(*map(answer_words.english, (label, outcome.get("then"))))
    name = PUT_OFF.sub("", label)
    clauses = [name, *CLAUSES.split(re.sub(r"\[[^\]]*\]", "", outcome.get("then") or ""))]
    if any(map(OVER.search, clauses)):
        return False
    left_alone = bool(name != label or UNDONE.search(name) or KEPT.search(name)) and not _asks(name)
    return left_alone or any(map(AGAIN.search, clauses)) or not any(map(_asks, clauses))


def _hundred(raw: list[float]) -> list[int]:
    """Whole percentages in the proportions of ``raw`` that add up to exactly 100."""
    if not raw:
        return []
    total = sum(raw)
    if total <= 0:
        raw, total = [1.0] * len(raw), float(len(raw))
    exact = [value * 100 / total for value in raw]
    shares = [math.floor(value) for value in exact]
    by_remainder = sorted(range(len(raw)), key=lambda index: exact[index] - shares[index], reverse=True)
    for index in by_remainder[: 100 - sum(shares)]:
        shares[index] += 1
    return shares


def _moment(text: str) -> str | None:
    """A checkpoint's time as ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM`` (New York), or None if unreadable."""
    text = " ".join(str(text).replace("T", " ").split())
    for length, pattern in ((16, "%Y-%m-%d %H:%M"), (10, "%Y-%m-%d")):
        try:
            return datetime.strptime(text[:length], pattern).strftime(pattern)
        except ValueError:
            continue
    return None


def checkpoint_time(checkpoint: dict[str, Any], default: time = SESSION_DECISION_TIME) -> datetime:
    """The instant a checkpoint falls due; one given only a date falls due at ``default`` that day."""
    day, _, clock = checkpoint["at"].partition(" ")
    return datetime.combine(
        date.fromisoformat(day), time.fromisoformat(clock) if clock else default, MARKET_TZ
    )


def _day(text: Any) -> str | None:
    """A calendar day as the model wrote it (``YYYY-MM-DD``); None when it is not one."""
    try:
        return date.fromisoformat(str(text or "").strip()).isoformat()
    except ValueError:
        return None


def _span(row: dict[str, Any]) -> dict[str, float | None]:
    """Where the model thinks the price would be after an outcome, as a range the right way round.

    Both ends or neither: half a range says nothing, and a price that is not above nought is no price.
    """
    low, high = finite(row.get("price_low")), finite(row.get("price_high"))
    if low is None or high is None or min(low, high) <= 0:
        return {"price_low": None, "price_high": None}
    return {"price_low": min(low, high), "price_high": max(low, high)}


def _refs(wanted: Iterable[Any], ours: dict[str, str], keys: dict[str, set[str]]) -> list[str]:
    """Outcomes as the plan numbers them, from the model's names for them; what points nowhere is left out."""
    found: list[str] = []
    for ref in wanted:
        named, _, outcome = str(ref).strip().partition(".")
        event = ours.get(named, "")
        if outcome in keys.get(event, ()) and f"{event}.{outcome}" not in found:
            found.append(f"{event}.{outcome}")
    return found


def _events(
    rows: list[dict[str, Any]], now: datetime, horizon: timedelta = CHECKPOINT_HORIZON
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The model's events as the plan keeps them, and its names for them mapped onto ours.

    An event needs at least two outcomes to be one. Events stand in the order they can come up: one
    that only matters after an outcome of another stands after that other, and among those that can
    come up next the dated ones go first, by date. So nothing can wait on itself.
    """
    drafted = []
    for position, row in enumerate(rows):
        # One scalar on the structured-output wire, separate validated keys at rest. Existing
        # YYYY-MM-DD values and callers using the expanded form keep their meanings.
        clock = str(row.get("at") or "").split("|")
        if len(clock) == 4:
            row = {
                **row,
                **dict(
                    zip(
                        ("at", "review_at", "issuer", "fiscal_period"),
                        (value.strip() for value in clock),
                        strict=True,
                    )
                ),
            }
        elif len(clock) != 1:
            row = {**row, "at": None}  # A broken schedule must not silently fire on its first date.
        at = _moment(row.get("at") or "")
        review = _moment(row.get("review_at") or "")
        review = review if review and len(review) == 16 else None
        moment = checkpoints.review_time(
            {**row, "review_at": review}, checkpoint_time({"at": at}) if at else None, written=now
        )
        if moment is not None and not now < moment <= now + horizon:
            continue
        # The public 'at' remains the original event date. A later review is a separate clock.
        if moment is not None and (review or at is None or moment != checkpoint_time({"at": at})):
            review = moment.strftime("%Y-%m-%d %H:%M")
        at = at or review
        provenance = {}
        if isinstance(row.get("source"), dict) and row["source"].get("discovery"):
            provenance["discovery"] = str(row["source"]["discovery"])[:320]
        if review:
            provenance["review_at"] = review
        if row.get("issuer") and (ticker := checkpoints.issuer({"issuer": row["issuer"]}, "")):
            provenance["issuer"] = ticker
        if row.get("fiscal_period") and (
            period := checkpoints.fiscal_period({"fiscal_period": row["fiscal_period"]})
        ):
            provenance["fiscal_period"] = period
        outcomes = [outcome for outcome in row.get("outcomes") or [] if _line(outcome, "label")]
        outcomes = outcomes[: len(OUTCOME_KEYS)]
        if len(outcomes) < 2:
            continue
        letters = list(OUTCOME_KEYS[: len(outcomes)])
        named = [str(outcome.get("key") or "") for outcome in outcomes]
        keys = named if sorted(named) == letters else letters
        shares = _hundred([max(finite(outcome.get("probability")) or 0.0, 0.0) for outcome in outcomes])
        measurable = (
            len(outcomes) == 2 and row.get("metric") in METRICS and finite(row.get("value")) is not None
        )
        wants = [str(ref).strip() for ref in row.get("after") or []]
        drafted.append(
            {
                "was": str(row.get("id") or "").strip(),
                "position": position,
                "wants": wants,
                "provenance": provenance,
                "moment": moment,
                "at": at,
                "when": _line(row, "when"),
                "what": _line(row, "what"),
                "question": _line(row, "question"),
                "source": (
                    {k: row["source"].get(k) for k in ("kind", "form", "period", "due")}
                    if isinstance(row.get("source"), dict)
                    and row["source"].get("kind") in ("sec_filing", "sec_event")
                    else None
                ),
                "outcomes": sorted(
                    (
                        {
                            "key": key,
                            "label": _line(outcome, "label"),
                            "probability": share,
                            **_span(outcome),
                            "then": _line(outcome, "then"),
                            **(
                                {"evidence": _line(outcome, "evidence")} if _line(outcome, "evidence") else {}
                            ),
                        }
                        for key, outcome, share in zip(keys, outcomes, shares, strict=True)
                    ),
                    key=lambda outcome: outcome["key"],
                ),
                # The indicator answers for the first outcome when it reads true, for the second when not.
                "check": {
                    "metric": row["metric"],
                    "op": row.get("op") or "above",
                    "value": float(row["value"]),
                }
                if measurable
                else None,
                # Named as one of the slower indicators and not readable as one: of that kind all the same.
                "slower": row.get("metric") in ADVISORY_METRICS and not measurable,
            }
        )
    names = {event["was"] for event in drafted}
    events: list[dict[str, Any]] = []
    ours: dict[str, str] = {}
    keys_of: dict[str, set[str]] = {}
    while drafted and len(events) < MAX_CHECKPOINTS:
        ready = [
            event
            for event in drafted
            if all(
                parent in ours
                for parent in {ref.partition(".")[0] for ref in event["wants"]} & names - {event["was"]}
            )
        ]
        if not ready:
            break  # what is left waits on itself, or on an event that did not make it into the plan
        event = min(
            ready,
            key=lambda row: (
                row["at"] is None,
                row["moment"] or now,
                row["position"],
            ),
        )
        drafted.remove(event)
        after = _refs(event["wants"], ours, keys_of)
        if event["wants"] and not after:
            continue  # it hung on an outcome the plan does not have: it cannot come up
        event_id = f"c{len(events) + 1}"
        ours.setdefault(event["was"], event_id)
        keys_of[event_id] = {outcome["key"] for outcome in event["outcomes"]}
        events.append(
            {"id": event_id, "after": after}
            | event["provenance"]
            | {key: event[key] for key in ("at", "when", "what", "question", "outcomes", "check")}
            | ({"source": event["source"]} if event["source"] else {})
            | ({"slower": True} if event["slower"] else {})
        )
    return events, ours


def normalise(
    proposed: dict[str, Any] | None,
    *,
    stance: str,
    action: dict[str, Any],
    price: float | None,
    now: datetime,
    withheld: bool = False,
    tuning: dict | None = None,
) -> dict[str, Any]:
    """The model's plan made consistent, with every step given its id.

    ``stance`` is the one the guardrails settled on, so a plan can never buy what the rules withheld;
    ``withheld`` says the rules themselves ruled buying out, which no outcome of an event can undo.
    The analyst's own "wait" or "reduce" is another matter: nothing is bought now, but a buy may hang
    on an outcome - sold down before a hearing, bought back if it passes quietly.
    """
    proposed, notes = proposed or {}, []
    low, high = finite(action.get("entry_low")), finite(action.get("entry_high"))
    horizon = timedelta(days=tuning["checkpoint_horizon_days"]) if tuning is not None else CHECKPOINT_HORIZON
    events, ours = _events(proposed.get("events") or [], now, horizon)
    keys_of = {event["id"]: {outcome["key"] for outcome in event["outcomes"]} for event in events}
    adrift = 0  # steps that hung on an outcome the plan does not have

    def hung(row: dict[str, Any]) -> tuple[list[str], dict[str, Any]] | None:
        """What a step waits for and what withdraws it; None when what it waits for is not in the plan."""
        after = _refs(row.get("after") or [], ours, keys_of)
        if row.get("after") and not after:
            return None
        until = _refs(row.get("until") or [], ours, keys_of)
        return after, ({"until": until} if until else {})

    wanted: dict[float, dict[str, Any]] = {}
    later_entries: list[dict[str, Any]] = []
    for row in proposed.get("entries") or []:
        level, placed = finite(row.get("price")), hung(row)
        weight = max(finite(row.get("weight_pct")) or 0.0, 0.0)
        if placed is None:
            adrift += 1
        elif placed[0]:  # waits for an outcome; without a price, it is bought at the market's once that comes
            if level is None or level > 0:
                later_entries.append(
                    {
                        "price": None if level is None else cents(level),
                        "weight_pct": int(clamp(weight or 100, 1, 100)),
                        "why": _line(row),
                        "after": placed[0],
                        **placed[1],
                    }
                )
        elif (level := level if level is not None else price) and level > 0:
            wanted.setdefault(
                cents(level), {"price": cents(level), "weight": weight, "why": _line(row), **placed[1]}
            )
    if BULLISHNESS[stance] <= 0:
        if wanted:
            notes.append(wording.say("当前建议不是买入，计划里的买入步骤已去掉。"))
        wanted = {}
    # Only older zone-only plans omit entries. An explicit empty list can mean manual
    # execution, and conditional or discarded tranches never authorise an immediate buy.
    elif "entries" not in proposed and low and high and 0 < low <= high:
        zone = wording.say("研判给出的买入区间")  # each tranche's reason, kept in the plan as it is said now
        ladder = DEFAULT_LADDERS[stance]
        if tuning is not None:
            if stance == "buy":
                first = tuning["buy_first_weight"]
                ladder = ((1.0, first), (0.5, 100 - first))
            else:
                first = tuning["accumulate_first_weight"]
                rest = 100 - first
                ladder = ((1.0, first), (0.5, (rest + 1) // 2), (0.0, rest // 2))
        for spot, weight in ladder:
            level = cents(low + (high - low) * spot)
            rung = wanted.setdefault(level, {"price": level, "weight": 0.0, "why": zone})
            rung["weight"] += weight
        notes.append(
            wording.say(
                "研判没有写明每一批的价位，这里把买入区间 {low}–{high} 分成了 {count} 批。",
                low=f"{low:g}",
                high=f"{high:g}",
                count=len(wanted),
            )
        )
    if later_entries and withheld:
        notes.append(wording.say("规则没有放行买入，以某个结果为条件的买入步骤也已去掉。"))
        later_entries = []
    entries = sorted(wanted.values(), key=lambda entry: -entry["price"])[:MAX_ENTRIES]

    top = max((entry["price"] for entry in entries), default=price)  # what a stop has to sit under
    stops, later_stops, target_rows, later_targets, sells = [], [], [], [], []
    checks: list[dict] = []
    for row in proposed.get("exits") or []:
        level, kind, placed = finite(row.get("price")) or 0.0, row.get("kind"), hung(row)
        if placed is None:
            adrift += 1
            continue
        after, until = placed
        if kind in ("review_up", "review_down"):
            # Never convert a missing fraction into a full sale. Unknown conditions invalidate
            # the observation too. These are not executable steps, even after an event.
            pct = finite(row.get("sell_pct"))
            if (
                cents(level) > 0
                and pct is not None
                and 0 <= pct <= 100
                and pct == int(pct)
                and len(after) == len(row.get("after") or [])
                and len(until.get("until", [])) == len(row.get("until") or [])
            ):
                # A separate review cannot assume the denomination when text and fields differ.
                if (
                    kind != "review_up"
                    or _basis(row) != "touch"
                    or not review_terms_match(_line(row), int(pct))
                ):
                    pct = 0
                checks.append(
                    {
                        "price": cents(level),
                        "kind": kind,
                        "basis": _basis(row),
                        "sell_pct": int(pct),
                        "why": _line(row),
                        "after": after,
                        **until,
                    }
                )
            continue
        share = int(clamp(finite(row.get("sell_pct")) or 100, 1, 100))
        if kind == "sell":
            if after:  # with nothing to wait for it is not a step: what to sell now is the advice itself
                sells.append({"sell_pct": share, "why": _line(row), "after": after, **until})
        elif level <= 0:
            continue
        elif kind == "stop":
            row = {"price": cents(level), "basis": _basis(row), "why": _line(row), **until}
            later_stops.append(row | {"after": after}) if after else stops.append(row)
        elif kind == "target":
            row = {"price": cents(level), "sell_pct": share, "basis": _basis(row), "why": _line(row), **until}
            later_targets.append(row | {"after": after}) if after else target_rows.append(row)
    if (
        not stops
        and (invalidation := finite(action.get("invalidation_price")))
        and invalidation > 0
        and not any(c["price"] == cents(invalidation) for c in checks)
    ):
        stops = [
            {
                "price": cents(invalidation),
                "basis": "close",
                "why": wording.say("研判给出的失效位：跌破它，原判断不再成立"),
            }
        ]
    stop = max(
        (row for row in stops if top is None or row["price"] < top),
        key=lambda row: row["price"],
        default=None,
    )
    if stop is not None:
        above = [entry for entry in entries if entry["price"] > stop["price"]]
        if len(above) < len(entries):
            notes.append(
                wording.say(
                    "止损位 {stop} 及以下的买入价位已去掉：跌破止损还加仓，和止损的意思相反。",
                    stop=f"{stop['price']:g}",
                )
            )
        entries = above
    elif entries:
        notes.append(wording.say("这份计划没有可用的止损位：动手之前，请先想好自己最多能亏多少。"))
    for entry, weight in zip(entries, _hundred([entry.pop("weight") for entry in entries]), strict=True):
        entry["weight_pct"] = weight

    floor = max(top or 0.0, price or 0.0)  # a target is somewhere the price has yet to climb to
    targets: dict[float, dict[str, Any]] = {}
    for row in target_rows:
        if row["price"] > floor:
            targets.setdefault(row["price"], row)
    if adrift:
        notes.append(wording.say("有 {count} 个步骤所等的结果不在这份计划的事件里，已去掉。", count=adrift))

    def numbered(prefix: str, rows: list[dict[str, Any]], start: int = 1) -> list[dict[str, Any]]:
        return [{"id": f"{prefix}{index}", **row} for index, row in enumerate(rows, start)]

    said = proposed.get("options") or {}
    protection = said.get("protection") if said.get("protection") in PROTECTIONS else "none"
    entries = numbered("b", entries)
    targets_kept = numbered("t", sorted(targets.values(), key=lambda row: row["price"])[:MAX_TARGETS])
    # Bought at the market first, then from the highest price down, as the tranches are.
    later_entries.sort(key=lambda entry: (entry["price"] is not None, -(entry["price"] or 0.0)))
    later_targets.sort(key=lambda row: row["price"])
    return {
        "summary": _line(proposed, "summary"),
        "change": _line(proposed, "change"),
        "entries": entries,
        "stop": {"id": "s1", **stop} if stop else None,
        "targets": targets_kept,
        **({"price_checks": numbered("v", checks[:MAX_LATER])} if checks else {}),
        "checkpoints": events,
        # Whether the analyst would use options here. Which contracts, how many and at what price is
        # worked out from the chain when the plan is looked at (``overlays``), never taken from the model.
        "options": {
            "protection": protection,
            # How long the protection is to last: the expiry the analyst chose, if it named a day.
            "expiry": _day(said.get("expiry")) if protection != "none" else None,
            "sell_calls": bool(said.get("sell_calls")),
            "sell_puts": bool(said.get("sell_puts")),
            "buy_calls": bool(said.get("buy_calls")),
            "why": _line(said),
        },
        "later": {
            "entries": numbered("b", later_entries[:MAX_LATER], len(entries) + 1),
            "stops": numbered("s", later_stops[:MAX_LATER], 2),
            "targets": numbered("t", later_targets[:MAX_LATER], len(targets_kept) + 1),
            "sells": numbered("r", sells[:MAX_LATER]),
        },
        "notes": notes,
    }


def _line(row: dict[str, Any], key: str = "why") -> str:
    return " ".join(str(row.get(key) or "").split())


def _basis(row: dict[str, Any]) -> str:
    return "close" if row.get("basis") == "close" else "touch"


def _event(checkpoint: dict[str, Any]) -> dict[str, Any]:
    """An event with its outcomes named, whenever its plan was written."""
    if "outcomes" in checkpoint:
        return checkpoint
    outcomes = [
        {"key": key, "label": label, "probability": None, "then": checkpoint.get(said) or ""}
        for key, label, said in YES_OR_NO
    ]
    return {**checkpoint, "when": "", "after": [], "outcomes": outcomes}


def events(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Every event of a plan as it was written, awaited now or not, each with its outcomes named."""
    return [_event(checkpoint) for checkpoint in plan.get("checkpoints") or []]


def happened(plan: dict[str, Any], states: dict[str, dict[str, Any]]) -> list[str]:
    """The outcomes on record for a plan's events, in the order of the events.

    An event that was judged or answered has its outcome in its state. One that could not have come
    up - it waits on an outcome that did not happen - counts for nothing, whatever is on record.
    """
    occurred: list[str] = []
    for checkpoint in plan.get("checkpoints") or []:
        state = states.get(checkpoint["id"]) or {}
        answer = (state.get("verdict") or {}).get("answer")
        if checkpoint.get("after") and set(checkpoint["after"]).isdisjoint(occurred):
            continue
        if state.get("status") in ("due", "done") and answer in {
            outcome["key"] for outcome in _event(checkpoint)["outcomes"]
        }:
            occurred.append(f"{checkpoint['id']}.{answer}")
    return occurred


def table(plan: dict[str, Any], occurred: Iterable[str] = ()) -> dict[str, Any]:
    """The plan as it stands once the outcomes in ``occurred`` have come true.

    One stop, the steps then live, and the events then awaited, in the words a plan with a single
    step uses: with nothing having happened, this is the plan as it was written. An outcome that
    brings in a stop of its own replaces the one before it, and no tranche stays live at or under
    the stop in force: adding to a position below its own stop contradicts the stop.
    """
    occurred = set(occurred)
    later = plan.get("later") or {}
    order = [checkpoint["id"] for checkpoint in plan.get("checkpoints") or []]

    def live(step: dict[str, Any]) -> bool:
        after = step.get("after")
        return (not after or not occurred.isdisjoint(after)) and occurred.isdisjoint(step.get("until") or ())

    def lateness(step: dict[str, Any]) -> int:
        """How far along the plan lies the outcome that brought a step in; live from the start is first."""
        met = [order.index(ref.partition(".")[0]) for ref in step.get("after") or () if ref in occurred]
        return max(met, default=-1)

    stops = [row for row in (plan.get("stop"), *later.get("stops", ())) if row and live(row)]
    stop = max(stops, key=lambda row: (lateness(row), row["price"]), default=None)
    entries = [
        entry
        for entry in (*plan.get("entries", ()), *later.get("entries", ()))
        if live(entry) and (stop is None or entry["price"] is None or entry["price"] > stop["price"])
    ]
    entries.sort(key=lambda entry: (entry["price"] is not None, -(entry["price"] or 0.0)))
    targets = [row for row in (*plan.get("targets", ()), *later.get("targets", ())) if live(row)]
    return {
        **plan,
        # ``n`` is a tranche's place among those live: what the reader calls it ("the second tranche").
        "entries": [{**entry, "n": place} for place, entry in enumerate(entries, 1)],
        "stop": stop,
        "targets": sorted(targets, key=lambda row: row["price"]),
        **(
            {"price_checks": [row for row in plan["price_checks"] if live(row)]}
            if "price_checks" in plan
            else {}
        ),
        "sells": [row for row in later.get("sells", ()) if live(row)],
        "checkpoints": [_event(row) for row in plan.get("checkpoints") or [] if live(row)],
    }


def way_to(plan: dict[str, Any], ref: str, occurred: Iterable[str]) -> list[str] | None:
    """The outcomes that have yet to come true for ``ref`` to: itself, and whatever leads to its event, by
    the first of the ways written for it that is still open.

    None when it can no longer happen: its event already has an outcome, or every way to it is closed.
    """
    occurred = set(occurred)
    events = {checkpoint["id"]: checkpoint for checkpoint in plan.get("checkpoints") or []}
    decided = {done.partition(".")[0] for done in occurred}

    def way(wanted: str, passed: tuple[str, ...]) -> list[str] | None:
        event_id = wanted.partition(".")[0]
        if event_id not in events or event_id in decided or event_id in passed:
            return None
        after = events[event_id].get("after") or []
        if not after or not occurred.isdisjoint(after):
            return [wanted]
        for parent in after:
            if (rest := way(parent, (*passed, event_id))) is not None:
                return [wanted, *rest]
        return None

    return way(ref, ())


def exit_buy_conflicts(plan: dict[str, Any]) -> list[str]:
    """Check the actual table, including fallback entries generated from a buy range.

    A full sale the moment an outcome arrives cannot leave a buy open on that path.
    A later re-entry after a different outcome, or two ordinary price targets, is fine.
    """
    conflicts = []
    for sale in (plan.get("later") or {}).get("sells", []):
        if sale["sell_pct"] != 100:
            continue
        for ref in sale["after"]:
            path = way_to(plan, ref, ())
            if path and (buys := table(plan, path)["entries"]):
                levels = ", ".join(str(b["price"]) for b in buys)
                conflicts.append(
                    wording.say(
                        "{ref} 要求全部卖出，但同一结果下买入档位 {levels} 仍有效；请用 until 撤掉对应买单。",
                        ref=ref,
                        levels=levels,
                    )
                )
    return conflicts


def moves(before: dict[str, Any], after: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """What separates two tables of one plan: the steps an outcome brings in, and those it withdraws."""
    was = {step["id"]: step for step in steps(before)}
    now = {step["id"]: step for step in steps(after)}
    return {
        "adds": [step for step_id, step in now.items() if step_id not in was],
        "drops": [step for step_id, step in was.items() if step_id not in now],
    }


def steps(plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every step of a plan's table as one flat list, each marked with its kind."""
    if not plan:
        return []
    return [
        *({**entry, "kind": "buy"} for entry in plan["entries"]),
        *([{**plan["stop"], "kind": "stop"}] if plan["stop"] else []),
        *({**target, "kind": "target"} for target in plan["targets"]),
        *({**sell, "kind": "sell"} for sell in plan.get("sells") or ()),
        *({**checkpoint, "kind": "checkpoint"} for checkpoint in plan["checkpoints"]),
    ]


def stop_of(plan: dict[str, Any] | None, step_id: str) -> dict[str, Any] | None:
    """The stop of a plan as it was written that goes by ``step_id``: the one it starts from, or one
    an outcome brings in. None when the step is no stop of this plan."""
    later = (plan or {}).get("later") or {}
    stops = ((plan or {}).get("stop"), *later.get("stops", ()))
    return next((row for row in stops if row and row["id"] == step_id), None)


def outline(
    plan: dict[str, Any],
    states: dict[str, dict[str, Any]] | None = None,
    ways: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A whole plan in few words, for a model: every step with what it waits for, every event with
    its outcomes and, where ``states`` are given, what has become of each; what was said of
    options, the choice and the reason; and, where the reader chose how a step is carried out
    (``ways``), that choice with the step: ``way`` is ``stock`` or the use of options.

    An event is given with everything it is known again by in the plan after this one
    (``inherited``, ``carried``): besides its words, the filing that settles it and the indicator
    that answers it, each as the model writes them (``schemas.PlanEvent``), so that an event left
    as it is can be copied whole."""
    states = states or {}
    later = plan.get("later") or {}
    advice = plan.get("options")  # a plan written before options were weighed has none

    def said(step: dict[str, Any], kind: str) -> dict[str, Any]:
        row = {"id": step["id"], "kind": kind}
        row |= {key: step[key] for key in ("price", "weight_pct", "sell_pct", "basis") if key in step}
        row |= {key: step[key] for key in ("after", "until") if step.get(key)}
        row |= {"reader_way": way} if (way := way_of(ways, step["id"])) else {}
        return row | {"status": (states.get(step["id"]) or {}).get("status", "waiting")}

    def judged_by(checkpoint: dict[str, Any]) -> dict[str, Any]:
        source, check = checkpoint.get("source") or {}, checkpoint.get("check") or {}
        filing = [source.get(key) for key in ("form", "period", "due")]
        basis = "|".join(filing) if all(filing) else ""
        if source.get("kind") == "sec_event":
            basis = source.get("form") or ""
        if hint := checkpoint.get("discovery"):
            basis = f"{basis or 'none'}~{hint}"
        return ({"source": basis} if basis else {}) | {
            key: check[key] for key in ("metric", "op", "value") if key in check
        }

    events = []
    for checkpoint in map(_event, plan.get("checkpoints") or []):
        state = states.get(checkpoint["id"]) or {}
        kept = (state.get("verdict") or {}).get("kept")  # a price they were asked about, watched again
        events.append(
            {key: checkpoint[key] for key in ("id", "at", "when", "what", "question", "after")}
            | {k: checkpoint[k] for k in ("review_at", "issuer", "fiscal_period") if checkpoint.get(k)}
            | judged_by(checkpoint)
            | {
                "outcomes": [
                    {key: plain(str(outcome[key])) if key == "then" else outcome[key] for key in outcome}
                    for outcome in checkpoint["outcomes"]
                ],
                "status": state.get("status", "waiting"),
                "outcome": (state.get("verdict") or {}).get("answer"),
            }
            | ({"last_answer": {k: kept[k] for k in ("day", "outcome")}} if kept else {})
        )
    return {
        "summary": plain(plan["summary"]),
        "steps": [
            *(said(entry, "buy") for entry in (*plan["entries"], *later.get("entries", ()))),
            *(said(stop, "stop") for stop in (plan["stop"], *later.get("stops", ())) if stop),
            *(said(target, "target") for target in (*plan["targets"], *later.get("targets", ()))),
            *(said(sell, "sell") for sell in later.get("sells", ())),
        ],
        "events": events,
        **(
            {"price_checks": [said(c, c["kind"]) | {"why": plain(c["why"])} for c in plan["price_checks"]]}
            if plan.get("price_checks")
            else {}
        ),
        **({"options": advice | {"why": plain(advice["why"])}} if advice else {}),
        # The holding as a whole: protected by the plan's stop, or by the use the reader chose.
        **({"reader_protection": way} if (way := way_of(ways, POSITION)) else {}),
    }


def same(step: dict[str, Any]) -> tuple[Any, ...]:
    """What makes a step of one plan the same step in the plan after it: its kind at its price (and,
    of a sale an outcome called for, how much it sells)."""
    return step["kind"], step.get("price"), step.get("sell_pct") if step["kind"] == "sell" else None


SPOKEN = {"spoke": True}  # kept with a stop that spoke and waits again under puts (``spoken``)


def spoken(plan: dict[str, Any], states: dict[str, dict[str, Any]]) -> bool:
    """Whether the plan's stop has spoken, by what has become of its steps (``states``); once it
    has, the plan buys nothing more.

    Its price came (``due``) or it was carried out (``done``) - or it was either, and waits again
    because puts answer for every share still held (``SPOKEN``, which ``Planner._back_to_sleep``
    leaves with it). A stop set back like that is watched for again; it has not unsaid what it said.
    """
    state = states.get((plan.get("stop") or {}).get("id", "")) or {}
    return state.get("status") in ("due", "done") or bool((state.get("verdict") or {}).get("spoke"))


def _prose_criteria(event: dict[str, Any]) -> tuple | None:
    # A fallback depends on its siblings too. An unchanged label does not preserve its meaning, and
    # neither does an unchanged text in another place: outcomes are judged in the order listed.
    rows = event["outcomes"]
    if event.get("check") or not any(o.get("evidence") for o in rows):
        return None
    return (
        event.get("when"),
        event.get("source"),
        event["question"],
        tuple((o["key"], o["label"], o.get("evidence", "")) for o in rows),
    )


def carried(
    before: dict[str, Any], after: dict[str, Any], states: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """What a plan's successor inherits: the states of the steps and events it kept.

    An event that already has its outcome keeps it when the new plan still lists that event (the same
    thing at the same time, with an outcome of the same name); a reminder already given is not given
    twice. A step the reader has dealt with stays dealt with when the new plan has that step again:
    the same kind at the same price (``same``). A stop that spoke and waits again under puts has
    spoken in the new plan too, where that has the stop again (``SPOKEN``): handed on as done it
    kept the new plan from buying, and waiting again it still does. And what a kept outcome calls
    for at once is due in the new plan as it was in the old, unless the reader had dealt with it.
    By the new plan's ids; whatever changed starts afresh.
    """
    kept: dict[str, dict[str, Any]] = {}
    asked = {(event["what"], event["at"]): event for event in events(before)}
    for event in events(after):
        old = asked.get((event["what"], event["at"]))
        if old and any(event.get(k) != old.get(k) for k in ("review_at", "issuer", "fiscal_period")):
            continue
        state = states.get(old["id"]) if old else None
        if not state:
            continue
        answer = (state.get("verdict") or {}).get("answer")
        label = next((row["label"] for row in old["outcomes"] if row["key"] == answer), None)
        named = next((row["key"] for row in event["outcomes"] if row["label"] == label), None)
        if named and state["status"] in ("due", "done") and _prose_criteria(event) == _prose_criteria(old):
            kept[event["id"]] = {key: state.get(key) for key in ("status", "due_at", "told_at", "settled_at")}
            kept[event["id"]] |= {"verdict": state["verdict"] | {"answer": named}}
        elif state.get("reminded_at") and state["status"] == "waiting":
            kept[event["id"]] = {"reminded_at": state["reminded_at"]}
    dealt_with = {
        same(step): states[step["id"]]
        for step in steps(table(before, happened(before, states)))
        if step["kind"] != "checkpoint" and states.get(step["id"], {}).get("status") in ("done", "skipped")
    }
    spoke = {
        same(step)
        for step in steps(table(before, happened(before, states)))
        if step["kind"] == "stop" and (states.get(step["id"], {}).get("verdict") or {}).get("spoke")
    }
    from_the_start = {step["id"] for step in steps(table(after))}
    for step in steps(table(after, happened(after, kept))):
        if step["kind"] == "checkpoint":
            continue
        if state := dealt_with.get(same(step)):
            kept[step["id"]] = {"status": state["status"], "settled_at": state.get("settled_at")}
            if state.get("done_by"):
                kept[step["id"]]["done_by"] = state["done_by"]
        elif same(step) in spoke:
            kept[step["id"]] = {"verdict": SPOKEN}
        elif step.get("price") is None and step["id"] not in from_the_start:
            kept[step["id"]] = {"status": "due"}  # the outcome that calls for it has already come
    return kept


def option_uses(advice: dict[str, Any] | None) -> list[str]:
    """The uses of options a plan's analyst said they would make, as ``overlays`` names them."""
    advice = advice or {}
    return [
        *([PROTECTIONS[advice["protection"]]] if advice.get("protection") in PROTECTIONS else []),
        *(["covered_call"] if advice.get("sell_calls") else []),
        *(["cash_secured_put"] if advice.get("sell_puts") else []),
        *(["long_call"] if advice.get("buy_calls") else []),
    ]


def written(plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every step a plan has as it was written, live from the start or hanging on an outcome, each
    marked with its kind; its events are not among them."""
    if not plan:
        return []
    later = plan.get("later") or {}
    return [
        *({**entry, "kind": "buy"} for entry in (*plan.get("entries", ()), *later.get("entries", ()))),
        *({**stop, "kind": "stop"} for stop in (plan.get("stop"), *later.get("stops", ())) if stop),
        *({**target, "kind": "target"} for target in (*plan.get("targets", ()), *later.get("targets", ()))),
        *({**sell, "kind": "sell"} for sell in later.get("sells", ())),
    ]


def way_of(ways: dict[str, Any] | None, key: str) -> str | None:
    """The way the reader chose for a step (``STOCK`` or a use of options), or None while they have
    not said. ``key`` is the step's id, or ``POSITION`` for the holding as a whole."""
    return ((ways or {}).get(key) or {}).get("way")


def in_options(ways: dict[str, Any] | None, key: str) -> str | None:
    """The use of options the reader chose to carry a step out with, or None: not chosen, or shares."""
    way = way_of(ways, key)
    return None if way in (None, STOCK) else way


def way_problem(plan: dict[str, Any], key: str, way: str) -> str:
    """Why ``way`` cannot be chosen for the step ``key`` of a plan's table, in the reader's words;
    empty when it can. A way is the plan's own order in shares, or a use of options that is the
    counterpart of that kind of step (``WAYS``); a tranche bought at the market, a stop of its own
    and a sale an outcome calls for have no other way."""
    kinds = {POSITION: POSITION} | {
        step["id"]: step["kind"] for step in steps(plan) if step.get("price") is not None
    }
    kind = kinds.get(key)
    if kind not in WAYS:
        return wording.say("当前的计划里没有可以换做法的这一步")
    if way != STOCK and way not in WAYS[kind]:
        return wording.say("这一步不能用这种期权做法")
    return ""


def ways_kept(
    earlier: dict[str, Any],
    plan: dict[str, Any],
    ways: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What a plan's successor inherits of the reader's choices of way, and what it does not.

    A choice goes on only while it still answers the question it answered. It is for a step, so the
    new plan must have that step again: the same kind at the same price (``same``); the holding is
    always there. Chosen shares over a use of options, the choice holds while the new plan advises
    no use for that kind of step that was not on the table then (``over``): the reader said no to
    those, and is not asked again with every analysis. Chosen a use of options, it holds while the
    new plan still advises that use: where the analyst has stopped advising it, the comparison the
    reader decided on is no longer the one before them, and they are asked again.

    Returns the choices kept, by the new plan's ids, and those dropped, each with the step it was
    for (as the old plan describes it), the way, and why in the reader's words. Nothing here
    confirms an order: one confirmed in advance goes on or not by ``inherited``.
    """
    kept: dict[str, Any] = {}
    dropped: list[dict[str, Any]] = []
    advised = option_uses(plan.get("options"))
    before = {step["id"]: step for step in written(earlier)}
    after = written(plan)
    for key, choice in (ways or {}).items():
        way = (choice or {}).get("way")
        if key == POSITION:
            there, kind, named = POSITION, POSITION, wording.say("持仓的保护")
        else:
            old = before.get(key)
            if old is None or old["kind"] not in WAYS:
                continue
            kind, named = old["kind"], describe(old)
            new = next((step for step in after if same(step) == same(old)), None)
            if new is None:
                dropped.append({"step": named, "way": way, "why": wording.say("新计划里没有这一步")})
                continue
            there = new["id"]
        offered = [use for use in advised if use in WAYS[kind]]
        if way == STOCK:
            fresh = [use for use in offered if use not in (choice.get("over") or ())]
            if not fresh:
                kept[there] = choice
                continue
            why = wording.say(
                "新计划建议了一种你上次没有比较过的期权做法：{use}",
                use=wording.joined(wording.say(OPTION_NAMES[use]) for use in fresh),
            )
        elif way in offered:
            kept[there] = choice
            continue
        elif way in WAYS[kind]:
            why = wording.say("新计划不再建议“{use}”这种期权做法", use=wording.say(OPTION_NAMES[way]))
        else:
            continue
        dropped.append({"step": named, "way": way, "why": why})
    return kept, dropped


def _inherited_option(
    order: dict[str, Any], earlier: dict[str, Any], plan: dict[str, Any], was: list[str], now: list[str]
) -> tuple[str, str] | str:
    """``inherited``, for an order in the stock's options: it goes on while the new plan advises that
    use - the same kind and, for protection, no other expiry than the contract's - and, where the
    use stands in for a step, while that step is there again at the same price (``same``). A use
    the reader chose without the analyst's advice is theirs to confirm again under every new plan:
    nothing in the plan says it is still wanted."""
    use, counterpart = order["branch"], order["step_id"][len(OPTION_STEP) :]
    advice = plan.get("options") or {}
    if use not in option_uses(advice):
        return wording.say("新计划没有建议“{use}”这种期权做法", use=wording.say(OPTION_NAMES[use]))
    if counterpart == "position":
        expiry = order["ticket"].get("expiry")
        if advice.get("expiry") and advice["expiry"] != expiry:
            return wording.say("新计划建议的保护到期日变了：{was} → {now}", was=expiry, now=advice["expiry"])
        return order["step_id"], use
    old = next((step for step in steps(table(earlier, was)) if step["id"] == counterpart), None)
    if old is None:
        return wording.say("它所属的那一步在上一份计划里已经不再生效")
    new = next((step for step in steps(table(plan, now)) if same(step) == same(old)), None)
    if new is None:
        return wording.say("新计划里没有它对应的那一步：{step}", step=describe(old))
    return f"{OPTION_STEP}{new['id']}", use


def inherited(
    order: dict[str, Any],
    earlier: dict[str, Any],
    plan: dict[str, Any],
    *,
    was: Iterable[str],
    now: Iterable[str],
    resized: float = 1.0,
) -> tuple[str, str] | str:
    """Where an order confirmed in advance under ``earlier`` stands in the plan that replaces it.

    The reader confirmed one order for one condition, and it goes on only while the new plan asks
    for the same thing on that condition: then this is the step it is filed under and which of its
    conditions, by the new plan's ids. Anything else is a sentence, in the reader's words, saying
    what changed - the order is void, and they are told so at once.

    The same thing, for a line that waits for a price, is a step of the same kind at the same price,
    judged the same way; a target has to sell the same share, and a buy may not have shrunk to under
    ``KEPT_SIZE`` of what it was (``resized``: the planned position as a multiple of the one before)
    nor, where the order takes a stop along, have another stop to take. For an outcome of an event
    it is the same event - what, when, the question, the indicator that answers it - still awaited,
    an outcome of the same name, and the same called for at once on the order's side. ``was`` and
    ``now`` are the outcomes on record for the two plans.

    An order in the stock's options (filed under ``OPTION_STEP``) goes on while the new plan still
    advises that use of options: the same kind; for protection, no other expiry than the one the
    contract confirmed has; and for a use that stands in for a step - a call sold at a target, a
    put sold at a tranche, a call bought for one - that step again at the same price.
    """
    ticket, step_id, branch = order["ticket"], order["step_id"], order["branch"]
    was, now = list(was), list(now)
    if order.get("watch_id"):
        # Confirmed for a first-hand text read by one plan's list of questions: it ends with that plan.
        return wording.say("事件狙击授权随原计划作废，需要时请在新计划中重新确认")
    if step_id.startswith(OPTION_STEP):
        return _inherited_option(order, earlier, plan, was, now)

    def lesser(
        old: dict[str, Any],
        new: dict[str, Any],
        before: dict[str, Any],
        after: dict[str, Any],
        **named: str,
    ) -> str:
        """Why a buy confirmed for the tranche ``old`` cannot stand for ``new``, in a sentence that names
        the buy by its ``price``, or by the ``event`` and ``outcome`` it follows; empty when it can."""
        by_price = "price" in named
        if new["weight_pct"] * resized < old["weight_pct"] * KEPT_SIZE:
            less = round((1 - new["weight_pct"] * resized / old["weight_pct"]) * 100)
            if by_price:
                return wording.say("{price} 这一批买入在新计划里比你确认时少了约 {less}%", less=less, **named)
            return wording.say(
                "{event}的结果“{outcome}”之后，这一批买入在新计划里比你确认时少了约 {less}%",
                less=less,
                **named,
            )
        along = [(exits_with(table)[0] or {}).get("price") for table in (before, after)]
        if ticket.get("stop_loss") is None or along[0] == along[1]:
            return ""
        if along[1] is None and by_price:
            return wording.say("{price} 新计划的止损不再随买单一起挂出", **named)
        if along[1] is None:
            return wording.say("{event}的结果“{outcome}”之后，新计划的止损不再随买单一起挂出", **named)
        moved = {"was": wording.say("无") if along[0] is None else f"{along[0]:g}", "now": f"{along[1]:g}"}
        if by_price:
            return wording.say("{price} 随买单挂出的止损变了：{was} → {now}", **moved, **named)
        return wording.say(
            "{event}的结果“{outcome}”之后，随买单挂出的止损变了：{was} → {now}", **moved, **named
        )

    if branch == "due":
        before, after = table(earlier, was), table(plan, now)
        old = next((step for step in steps(before) if step["id"] == step_id), None)
        if old is None or old.get("price") is None:
            return wording.say("它所属的那一步在上一份计划里已经不再生效")
        kind, price = old["kind"], f"{old['price']:g}"
        alike = [step for step in steps(after) if step["kind"] == kind and step.get("price") is not None]
        new = next((step for step in alike if step["price"] == old["price"]), None)
        if new is None:
            there = wording.joined(f"{step['price']:g}" for step in alike)
            if kind == "stop" and there:
                return wording.say("止损位变了：{price} → {there}", price=price, there=there)
            if kind == "stop":
                return wording.say("新计划没有止损位")
            if kind == "buy" and there:
                return wording.say(
                    "新计划里没有 {price} 这一档买入（现在的买入价位：{there}）", price=price, there=there
                )
            if kind == "buy":
                return wording.say("新计划里没有 {price} 这一档买入（新计划不再买入）", price=price)
            if there:
                return wording.say(
                    "新计划里没有 {price} 这一档止盈（现在的止盈价位：{there}）", price=price, there=there
                )
            return wording.say("新计划里没有 {price} 这一档止盈（新计划不再止盈）", price=price)
        if _basis(new) != _basis(old):
            judged = {"touch": wording.say("盘中触及"), "close": wording.say("收盘价确认")}
            moved = {"price": price, "was": judged[_basis(old)], "now": judged[_basis(new)]}
            if kind == "buy":
                return wording.say("买入线 {price} 的判断方式变了：{was} → {now}", **moved)
            if kind == "stop":
                return wording.say("止损线 {price} 的判断方式变了：{was} → {now}", **moved)
            return wording.say("止盈线 {price} 的判断方式变了：{was} → {now}", **moved)
        if kind == "target" and new["sell_pct"] != old["sell_pct"]:
            return wording.say(
                "止盈线 {price} 的卖出比例变了：{was}% → {now}%",
                price=price,
                was=old["sell_pct"],
                now=new["sell_pct"],
            )
        if kind == "buy" and (changed := lesser(old, new, before, after, price=price)):
            return changed
        return new["id"], "due"

    ref = f"{step_id}.{branch}"
    old = next((event for event in events(earlier) if event["id"] == step_id), None)
    label = next((row["label"] for row in (old or {}).get("outcomes", ()) if row["key"] == branch), None)
    if label is None or way_to(earlier, ref, was) != [ref]:
        return wording.say("它等的那件事在上一份计划里已经不再等")
    shown = outcome_named({"key": branch, "label": label})
    named, same = f"“{old['what']}”", [event for event in events(plan) if event["what"] == old["what"]]
    new = next((event for event in same if event["at"] == old["at"]), None)
    if new is None:
        if not same:
            return wording.say("新计划里没有{event}这件事", event=named)
        unset = wording.say("未定")
        return wording.say(
            "{event}的时间变了：{was} → {now}",
            event=named,
            was=old["at"] or unset,
            now=same[0]["at"] or unset,
        )
    if any(new.get(k) != old.get(k) for k in ("review_at", "issuer", "fiscal_period")):
        return wording.say("{event}的复核时间、披露公司或财季变了", event=named)
    if new["question"] != old["question"]:
        return wording.say(
            "{event}要回答的问题变了：“{was}” → “{now}”",
            event=named,
            was=old["question"],
            now=new["question"],
        )
    if new.get("check") != old.get("check"):
        return wording.say("{event}的判断方式变了（用哪个指标、和哪个数比）", event=named)
    if advisory(new):  # an order never waits on a reading of the slower kind, however it came to be there
        return wording.say("{event}在新计划里按趋势类指标判断：这类读数只用来提醒，不能预授权", event=named)
    key = next((row["key"] for row in new["outcomes"] if row["label"] == label), None)
    if key is None or (new.get("check") and key != branch):  # an indicator answers by the outcome's place
        return wording.say(
            "{event}在新计划里没有“{outcome}”这个结果，或者它不再对应同一个判断", event=named, outcome=shown
        )
    if _prose_criteria(new) != _prose_criteria(old):
        return wording.say("{event}判定结果所需的证据变了，请按新条件重新确认", event=named)
    there = f"{new['id']}.{key}"
    if way_to(plan, there, now) != [there]:
        return wording.say("{event}在新计划里已经有了结果，或者要等别的事先发生", event=named)

    def called(written: dict[str, Any], occurred: list[str], ref: str) -> tuple[list[dict[str, Any]], Any]:
        """What an outcome calls for at once on the order's side, and the plan as it then stands."""
        after = table(written, [*occurred, ref])
        acts = [
            step
            for step in moves(table(written, occurred), after)["adds"]
            if step["kind"] == ticket["side"] and step.get("price") is None
        ]
        return sorted(acts, key=lambda step: step.get("sell_pct") or step.get("weight_pct") or 0), after

    def said(acts: list[dict[str, Any]]) -> str:
        if ticket["side"] == "sell":
            listed = (wording.say("卖出持仓的 {share}%", share=step["sell_pct"]) for step in acts)
        else:
            listed = (wording.say("买入计划仓位的 {share}%", share=step["weight_pct"]) for step in acts)
        return wording.joined(listed) or wording.say("不动")

    (asked, before), (asks, after) = called(earlier, was, ref), called(plan, now, there)
    sizes = [[step.get("sell_pct") for step in acts] for acts in (asked, asks)]
    if len(asked) != len(asks) or (ticket["side"] == "sell" and sizes[0] != sizes[1]):
        return wording.say(
            "{event}的结果“{outcome}”之后要做的变了：{was} → {now}",
            event=named,
            outcome=shown,
            was=said(asked),
            now=said(asks),
        )
    for old_buy, new_buy in zip(asked, asks, strict=True) if ticket["side"] == "buy" else ():
        if changed := lesser(old_buy, new_buy, before, after, event=named, outcome=shown):
            return changed
    return new["id"], key


def describe(step: dict[str, Any]) -> str:
    """One step in one line, as an alert or a list words it."""
    if step["kind"] == "buy":
        terms = {
            "n": step.get("n") or step["id"][1:],
            "weight": step["weight_pct"],
            "shares": step.get("shares"),
        }
        if step["price"] is None and terms["shares"]:
            return wording.say("第 {n} 批：按市价买入计划仓位的 {weight}%（约 {shares} 股）", **terms)
        if step["price"] is None:
            return wording.say("第 {n} 批：按市价买入计划仓位的 {weight}%", **terms)
        if terms["shares"]:
            return wording.say(
                "第 {n} 批：{price} 买入计划仓位的 {weight}%（约 {shares} 股）",
                price=f"{step['price']:g}",
                **terms,
            )
        return wording.say("第 {n} 批：{price} 买入计划仓位的 {weight}%", price=f"{step['price']:g}", **terms)
    if step["kind"] == "stop" and step["basis"] == "close":
        return wording.say("止损：收盘跌破 {price} 全部卖出", price=f"{step['price']:g}")
    if step["kind"] == "stop":
        return wording.say("止损：跌破 {price} 全部卖出", price=f"{step['price']:g}")
    if step["kind"] == "target":
        return wording.say(
            "止盈：涨到 {price} 卖出持仓的 {share}%", price=f"{step['price']:g}", share=step["sell_pct"]
        )
    if step["kind"] == "sell":
        return wording.say("卖出持仓的 {share}%", share=step["sell_pct"])
    return wording.say(
        "{what}（{when}）：{question}",
        what=step["what"],
        when=step["at"] or step.get("when") or wording.say("日期待定"),
        question=step["question"],
    )


def at_risk_pct(plan: dict[str, Any], *, price: float | None, held: bool = False) -> float | None:
    """How far the plan's stop lies under what is paid, as a share of it; None where no stop ends the loss.

    What is paid is the dearest tranche that is live from the start (one bought at the market stands
    at today's price), and for a plan that buys nothing the price today, which is what a holding
    stands at. ``held``: shares are held already. They stand at today's price whatever the tranches
    still to come would pay, so where that is the dearer, it is what the stop is measured from: a
    holding that has run up above every tranche has further to fall to the stop than they have.
    """
    stop = (plan.get("stop") or {}).get("price")
    levels = [price if entry["price"] is None else entry["price"] for entry in plan.get("entries") or ()]
    paid = max((level for level in [*levels, price if held else None] if level), default=price)
    if not stop or not paid or stop >= paid:
        return None
    return round((paid - stop) / paid * 100, 2)


def _to_come(tranches: list[tuple[float, float]], target_value: float, held_value: float) -> int:
    """How many shares the tranches still to come add up to under a planned position of ``target_value``.

    ``tranches`` is each one's weight and price. They share what the position has left to buy, each
    by its weight and none past its own share of the whole, in whole shares.
    """
    ahead = sum(weight for weight, _ in tranches)
    left = min(target_value * ahead / 100, max(target_value - held_value, 0.0))
    return sum(math.floor(left * weight / ahead / level) for weight, level in tranches) if ahead else 0


def _shared_out(tranches: list[tuple[float, float]], shares: int) -> list[int]:
    """``shares`` divided among the tranches as their dollars are: by weight, each at its own price.

    Whole shares, and exactly ``shares`` of them: each tranche has the whole part of its share, and
    the shares that leaves over go one each to the tranches the division left most over, the cheaper
    one first where two were left the same.
    """
    rates = [weight / level for weight, level in tranches]  # shares a dollar's weight buys
    exact = [shares * rate / sum(rates) for rate in rates]
    counts = [math.floor(part) for part in exact]
    most_left_over = sorted(
        range(len(tranches)),
        key=lambda index: (round(counts[index] - exact[index], 9), tranches[index][1], index),
    )
    for index in most_left_over[: shares - sum(counts)]:
        counts[index] += 1
    return counts


def sized(
    plan: dict[str, Any],
    *,
    price: float | None,
    account: dict[str, Any] | None,
    position: dict[str, Any] | None,
    cap_pct: float,
    conviction: float,
    settled: frozenset[str] = frozenset(),
    multiplier: int = 1,
    starting_shares: float | None = None,
    starting_settled: Iterable[str] = (),
    skipped: frozenset[str] = frozenset(),
    lots: int = 0,
    target_shares: int = 0,
    budget_pct: float | None = None,
) -> dict[str, Any]:
    """The plan in today's numbers: what each step comes to in shares and dollars for this account.

    The planned position is the rule-based ceiling for one stock scaled by conviction, and each
    tranche is its stated share of that. What is already held counts towards the position: the
    tranches still to come (those not in ``settled``) are trimmed, in proportion, to what is left.

    ``multiplier`` is the reader's own wish for a multiple of that size, and it is a multiple of the
    money: each tranche's dollars are multiplied and then brought down to whole shares, so that a
    tranche of less than one share at the rule's size still has its shares at ten times it. What
    was bought since the multiple was chosen (beyond ``starting_shares``) counts for what it is, and
    the tranches still to come never add up to more shares than the multiple came to when it was set.

    ``target_shares`` sets a whole-share position target. Buy only the whole shares still needed
    after holdings and pending buys. An explicit target never creates a sale or changes a signed order.

    ``lots`` is the reader's own wish, and never the rule's, that the position come to that many
    whole lots of a hundred shares, which is what an option contract stands for: the tranches still
    to come then buy exactly the shares that are short of it, shared out by their weights, whatever
    the ceiling says, and nothing once they are held. ``budget["lot"]`` says what that takes - for
    the lots asked for, or else for the next whole lot above the rule's own size, so that the
    reader can be shown it before asking.

    ``budget_pct`` is the most of the account the reader lets one stock cost at its stop.
    ``budget["risk"]`` then says what the position as sized here loses there - what is held from
    today's price, each tranche still to come from its own - beside that budget: whether it is
    past it (``over``), by how much (``excess``), and how much of that the rule's own size
    (``rule_excess``) and the shares already held (``held_excess``) account for; the rest is the
    reader's multiple or lots. It is said and nothing more: a size the reader asked for stays theirs.
    """
    if type(multiplier) is not int or not 1 <= multiplier <= MAX_SAFE_SHARES:
        raise ValueError(wording.say("股数倍数必须是可安全表示的正整数。"))
    if (
        type(target_shares) is not int
        or not 0 <= target_shares <= MAX_SAFE_SHARES
        or (target_shares and (lots or multiplier != 1))
    ):
        raise ValueError(wording.say("目标股数须为正整数，不能同时指定倍数或手数。"))
    if type(lots) is not int or not 0 <= lots <= MAX_LOTS or (lots and multiplier != 1):
        raise ValueError(
            wording.say("凑成整手的手数要在 1 到 {most} 之间，并且不能同时放大倍数。", most=MAX_LOTS)
        )
    equity = finite((account or {}).get("equity"))
    held = max(finite((position or {}).get("shares")) or 0.0, 0.0)
    cost = finite((position or {}).get("cost_basis")) or price or 0.0
    held_value = max(finite((position or {}).get("market_value")) or held * (price or 0.0), 0.0)
    cap_value = equity * cap_pct / 100 if equity and equity > 0 else None
    target_value = cap_value * conviction / 100 if cap_value is not None else None
    anchor = held if starting_shares is None or multiplier == 1 else starting_shares
    per_share = held_value / held if held else price or 0.0
    added = max(0.0, held - anchor)
    anchor_value = held_value if held == anchor else anchor * per_share
    sizing_value = anchor_value + added / multiplier * per_share
    # Whole lots: what the next one above the rule's own size would take, and the reader's wish for some.
    committed = set(plan.get("committed_buys", ())) if target_shares else set()
    reserved = plan.get("reserved_shares", 0)
    waiting = [entry for entry in plan["entries"] if entry["id"] not in settled | committed]
    tranches = [
        (entry["weight_pct"], price if entry["price"] is None else entry["price"]) for entry in waiting
    ]
    lot, allotted = None, {}
    priced = all(weight > 0 and level and level > 0 for weight, level in tranches)
    if tranches and priced:
        plain = held + (_to_come(tranches, target_value, held_value) if target_value else 0)
        offered = lots or (0 if plain >= LOT and plain % LOT == 0 else int(plain // LOT) + 1)
        short = max(math.ceil(offered * LOT - held), 0)
        counts = _shared_out(tranches, short)
        outlay = sum(count * level for count, (_, level) in zip(counts, tranches, strict=True))
        if short and offered <= MAX_LOTS:
            lot = {
                "lots": offered,
                "buy_shares": short,
                "value": round(outlay, 2),
                "position_pct": round((held_value + outlay) / equity * 100, 1) if equity else None,
            }
        if lots:
            allotted = {entry["id"]: count for entry, count in zip(waiting, counts, strict=True)}
            target_value = held_value + outlay
    rule_value = target_value
    if target_shares:
        target_value = None
        if priced and reserved is not None:
            short = max(math.floor(target_shares - held - reserved), 0)
            counts = _shared_out(tranches, short) if tranches else []
            if tranches and (sum(counts) != short or min(counts) < 0):
                raise ValueError(wording.say("按此倍数计算的股数过大，无法安全表示。"))
            allotted = {entry["id"]: count for entry, count in zip(waiting, counts, strict=True)}
            target_value = held_value + sum(
                count * level for count, (_, level) in zip(counts, tranches, strict=True)
            )
    to_buy = max(target_value - sizing_value, 0.0) if target_value is not None else None

    ahead = sum(entry["weight_pct"] for entry in plan["entries"] if entry["id"] not in settled)
    room = min(1.0, to_buy / (target_value * ahead / 100)) if target_value and ahead else 1.0
    rule_room = (
        min(1.0, max(rule_value - held_value, 0) / (rule_value * ahead / 100))
        if rule_value and ahead
        else 1.0
    )
    share_room = None
    if multiplier > 1 and target_value is not None:
        # Keep the share ceiling the multiple was set at even across partial fills or purchases elsewhere.
        # Neither a skipped tranche nor a tranche already handled when the multiplier was set adds room.
        initial = set(starting_settled)
        original = [entry for entry in plan["entries"] if entry["id"] not in initial]
        weight = sum(entry["weight_pct"] for entry in original)
        available = max(target_value - anchor_value, 0.0)
        original_room = (
            min(1.0, available / (target_value * weight / 100)) if target_value and weight else 1.0
        )
        ceiling = sum(
            math.floor(target_value * multiplier * entry["weight_pct"] / 100 * original_room / level)
            for entry in original
            if entry["id"] not in skipped and (level := entry["price"] or price)
        )
        room = min(room, original_room)
        share_room = max(0, ceiling - math.ceil(added))
    base_buy_shares: int | None = 0
    total_buy_shares = 0
    unsafe_size = False
    shares, spent, deploying, entries = held, held * cost, 0.0, []
    stop_price = finite((plan["stop"] or {}).get("price"))
    # What the tranches still to come lose at the stop: as sized, and at the rule's own size.
    at_stop = rule_at_stop = 0.0
    for entry in plan["entries"]:
        coming, count, plain = entry["id"] not in settled, None, None
        # A tranche bought at the market has no price of its own: today's stands in for it.
        level = entry["price"] if entry["price"] is not None else price
        if target_value is not None and level:
            in_dollars = target_value * entry["weight_pct"] / 100 * (room if coming else 1.0)
            # The reader's multiple is of the money: a tranche's dollars are multiplied and only then
            # brought down to whole shares. Multiplying its whole shares would multiply what rounding
            # took as well, and a tranche of less than one share would stay at none whatever the multiple.
            plain, count = math.floor(in_dollars / level), math.floor(in_dollars * multiplier / level)
        if coming:
            if target_shares:
                count = allotted.get(entry["id"])  # never draft against a committed or unpriced tranche
                plain = (
                    math.floor(rule_value * entry["weight_pct"] / 100 * rule_room / level)
                    if rule_value and level
                    else None
                )
            elif entry["id"] in allotted:
                plain = count = allotted[entry["id"]]
            if count is not None and share_room is not None:
                count = min(count, share_room)
                share_room -= count
            if (
                base_buy_shares is not None
            ):  # what the rule's own size comes to, for the page to show beside it
                base_buy_shares = None if plain is None else base_buy_shares + plain
            if count is not None:
                total_buy_shares += count
                if total_buy_shares > MAX_SAFE_SHARES - math.ceil(held):
                    unsafe_size = True
                    count = None
        if count is not None and coming:
            shares, spent = shares + count, spent + count * level
            deploying += count * level
            if stop_price:
                at_stop += count * max(level - stop_price, 0.0)
                rule_at_stop += (plain or 0) * max(level - stop_price, 0.0)
        counted = count is not None and coming
        entries.append(
            {
                **entry,
                "shares": count,
                "value": None if count is None else round(count * level, 2),
                "total_shares": shares if counted else None,
                "average_cost": cents(spent / shares) if counted and shares else None,
            }
        )
    if unsafe_size:
        # An account or quote may change after the reader chose a valid multiplier.
        # Withhold the whole buy projection, including its earlier, individually representable tranches.
        for entry in entries:
            if entry["id"] not in settled:
                entry.update(shares=None, value=None, total_shares=None, average_cost=None)
        shares, spent = held, held * cost
    average = cents(spent / shares) if shares else None
    risk = None
    if stop_price and equity and equity > 0 and budget_pct and not unsafe_size and (price or not held):
        held_part = held * max((price or 0.0) - stop_price, 0.0)
        allowed, total = equity * budget_pct / 100, held_part + at_stop
        risk = {
            "at_stop": round(-total, 2),
            "pct_of_equity": round(-total / equity * 100, 2),
            "budget_pct": budget_pct,
            "budget": round(allowed, 2),
            "over": total > allowed + 0.005,
            "excess": round(max(total - allowed, 0.0), 2),
            "rule_excess": round(max(held_part + rule_at_stop - allowed, 0.0), 2),
            "held_excess": round(max(held_part - allowed, 0.0), 2),
        }

    stop = plan["stop"]
    if stop and shares and average:
        loss = round(stop["price"] * shares - spent, 2)  # of what was paid, not of the average as shown
        stop = {
            **stop,
            "shares": shares,
            "loss": loss,
            "loss_pct_of_equity": round(loss / equity * 100, 2) if equity else None,
        }
    remaining, targets = shares, []
    for target in plan["targets"]:
        selling = (
            min(max(math.floor(remaining * target["sell_pct"] / 100), 1), remaining) if remaining >= 1 else 0
        )
        remaining -= selling
        gain = round((target["price"] - spent / shares) * selling, 2) if average and selling else None
        targets.append({**target, "shares": selling or None, "gain": gain})
    owned = math.floor(held)  # an outcome's sale is a share of what is held when it comes: of today's, here
    sells = [
        {**sell, "shares": min(max(math.floor(owned * sell["sell_pct"] / 100), 1), owned) if owned else None}
        for sell in plan.get("sells") or ()
    ]
    return {
        **plan,
        "entries": entries,
        "stop": stop,
        "targets": targets,
        "sells": sells,
        "budget": {
            "multiplier": multiplier,
            "lots": lots,
            "target_shares": target_shares,
            "lot": lot,
            "base_buy_shares": base_buy_shares if (base_buy_shares or 0) <= MAX_SAFE_SHARES else None,
            "unsafe_size": unsafe_size,
            "equity": equity,
            "cap_pct": cap_pct,
            "conviction": conviction,
            "cap_value": None if cap_value is None else round(cap_value, 2),
            "target_value": None if target_value is None else round(target_value, 2),
            "held_shares": held,
            "held_cost": cost if held else None,
            "held_value": round(held_value, 2),
            "to_buy": None if to_buy is None else round(to_buy * multiplier, 2),
            # What the tranches still to come add up to: less than ``to_buy`` when some were passed over.
            "deploying": None if target_value is None or unsafe_size else round(deploying, 2),
            # What reaching the stop costs at this size, beside the reader's budget for one stock.
            "risk": risk,
        },
        "total_shares": shares or None,
        "average_cost": average,
    }


def reached(step: dict[str, Any], *, price: float | None, session_closed: bool) -> bool:
    """Whether the price has met a step's condition: a buy or a stop from above, a target from below.

    A step on a closing basis is only ever judged by a finished session's last price. A step that
    names no price waits for an outcome, not for the market: the price never makes it due.
    """
    if price is None or step["kind"] in ("checkpoint", "sell") or step.get("price") is None:
        return False
    if step.get("basis") == "close" and not session_closed:
        return False
    return price >= step["price"] if step["kind"] in ("target", "review_up") else price <= step["price"]


def judged_by(step: dict[str, Any], quote: dict[str, Any]) -> float | None:
    """The price of a quote that a step is judged by: for a line on a closing basis the session's
    own last price, where the market source says what that was (``close``), and else the latest."""
    return quote["close"] if step.get("basis") == "close" and "close" in quote else quote.get("price")


def crossing(
    step: dict[str, Any], *, price: float | None, since: float | None, heard: float
) -> tuple[float | None, bool]:
    """One more pushed price against a line judged on a touch: its crossing, and whether that holds.

    A pushed price is a single trade, and no single trade makes a line due. ``since`` is when the
    price was first heard beyond the line without having been heard back on the near side since
    (None: no crossing is under way), and ``heard`` is when this price was heard, by the same
    clock. The answer is that moment as it now stands - kept, set by this price, or None again
    because this price is back on the near side - and whether the crossing has lasted
    ``PUSH_HOLD_SECONDS``: at least two batches that far apart, and none between them that showed
    the price back. A line on a closing basis is not a pushed price's to reach at all.
    """
    if not reached(step, price=price, session_closed=False):
        return None, False
    since = heard if since is None else since
    return since, heard - since >= PUSH_HOLD_SECONDS


def book_reached(step: dict[str, Any], quote: dict[str, Any] | None, past_pct: float) -> bool:
    """Before the open or after the close: whether the book shows a line reached as well as the last
    trade - an offer within ``past_pct`` over a buy's price, a bid within it under a target's (the
    margin an order for those hours is sent with, ``EXTENDED_PAST_PCT`` unless the reader chose
    another), a bid at or under a stop's.

    One trade there proves little: a thin stock may print once beyond a line and not again for
    minutes, and half its prints are at the bid and half at the ask. A trade beyond the line and a
    book that would deal there now say together what neither says alone.
    """
    quote, past = quote or {}, past_pct / 100
    if step["kind"] == "buy":
        ask = finite(quote.get("ask"))
        return bool(ask) and ask <= step["price"] * (1 + past)
    bid = finite(quote.get("bid"))
    if not bid:
        return False
    return bid >= step["price"] * (1 - past) if step["kind"] == "target" else bid <= step["price"]


def night_book(
    reading: dict[str, Any] | None, *, began: datetime, now: datetime
) -> tuple[float, float] | None:
    """The bid and the ask of a night reading, where they are a book to act on: both there, the bid
    under the ask, and last changed in the night session that ``began`` then, no longer than
    ``NIGHT_BOOK_SECONDS`` before ``now`` and not after it. None otherwise - no book, half of one, a
    crossed one, one without its time, one from before the night or left standing since."""
    reading = reading or {}
    bid, ask, stamp = finite(reading.get("bid")), finite(reading.get("ask")), reading.get("quote_at")
    if not bid or not ask or not 0 < bid < ask or not isinstance(stamp, str):
        return None
    try:
        changed = parse_iso(stamp)
    except ValueError:
        return None
    oldest = max(began, now - timedelta(seconds=NIGHT_BOOK_SECONDS))
    return (bid, ask) if oldest <= changed <= now + NIGHT_CLOCK_SLACK else None


def night_reached(
    step: dict[str, Any], reading: dict[str, Any] | None, past_pct: float, *, began: datetime, now: datetime
) -> bool:
    """Whether a line judged on a touch is reached in the night session that ``began`` then.

    The night is thinner than the hours before the open, and its prices are read, not pushed: so a
    line is reached there only where all of it holds at once - the night's own last trade, made in
    this session, is beyond the line; its book is one to act on (``night_book``); and that book
    would deal with the order sent for the line (``book_reached``). A stop has no moment at night
    at all: it sells everything at whatever the bid is, and a thin book is not the fall it guards
    against. Nor has a line on a closing basis, which is the regular session's own.
    """
    reading = reading or {}
    if step["kind"] not in ("buy", "target") or not early(step):
        return False
    stamp = reading.get("as_of")
    try:
        traded = parse_iso(stamp) if isinstance(stamp, str) else None
    except ValueError:
        traded = None
    if traded is None or not began <= traded <= now + NIGHT_CLOCK_SLACK:
        return False
    if night_book(reading, began=began, now=now) is None:
        return False
    price = finite(reading.get("price"))
    return reached(step, price=price, session_closed=False) and book_reached(step, reading, past_pct)


def measure(
    metric: str,
    *,
    quote: dict[str, Any] | None,
    market: dict[str, Any] | None,
    position: dict[str, Any] | None,
    setting: dict[str, Any] | None = None,
) -> float | None:
    """Today's reading of one of the indicators a checkpoint may be decided by. ``setting`` is what
    goes on around the stock (``Research.setting``), for the two that are read off it."""
    price, average = (quote or {}).get("price"), ((market or {}).get("trend") or {}).get("ma50")
    above = ((setting or {}).get("peers") or {}).get("above_ma50") or {}
    readings = {
        "price": price,
        "gain_pct": (position or {}).get("unrealised_pct"),
        "day_change_pct": (quote or {}).get("change_pct"),
        "rsi": (market or {}).get("rsi14"),
        "volume_ratio": ((market or {}).get("liquidity") or {}).get("volume_ratio"),
        "vs_ma50_pct": rounded(pct_change(finite(price), finite(average)), 2),
        "excess_1m_pct": ((market or {}).get("relative") or {}).get("excess_return_1m_pct"),
        "sector_vs_ma50_pct": ((setting or {}).get("sector") or {}).get("vs_ma50_pct"),
        "peers_above_ma50_pct": round(above["count"] / above["of"] * 100, 1)
        if (above.get("of") or 0) >= PEERS_TO_COUNT
        else None,
    }
    return finite(readings.get(metric))


def decide(check: dict[str, Any], **evidence: Any) -> tuple[bool, float] | None:
    """A checkpoint's question answered by its indicator, with the reading; None when it cannot be read."""
    reading = measure(check["metric"], **evidence)
    if reading is None:
        return None
    return (reading > check["value"] if check["op"] == "above" else reading < check["value"]), reading


def exits_with(plan: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The stop and the target a buy of this table can carry with it as one order, each or neither.

    An exit attached to a buy rests at the broker and lays claim to the shares bought. That suits a
    stop the broker can watch (an intraday one) when nothing else will need those shares, and a
    target when it is the only one and sells everything: together, a bracket. A stop that waits for
    a close cannot rest; and where a target sells a part, an attached stop would hold the very shares
    that sale needs, so the stop is then a line of its own, watched for here like the targets.
    """
    stop, targets = plan["stop"], plan["targets"]
    part = any(target["sell_pct"] < 100 for target in targets)
    if stop is None or stop.get("basis") == "close" or part or len(targets) > 1:
        return None, None
    return stop, (targets[0] if targets else None)


def exits_together(
    plan: dict[str, Any],
    *,
    held: float,
    price: float | None = None,
    settled: frozenset[str] = frozenset(),
    spared: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The stop and the target a holder can leave with the broker as one order, or None.

    Two sales resting side by side each lay claim to the same shares, so as a rule neither may rest.
    One pair is an order in its own right - the broker's "one cancels the other": a stop for all
    that is held and a target for all that is held, of which whichever fills withdraws the other.
    It is what a buy's bracket (``exits_with``) comes to once the shares are held, and it is there
    when the sales still to come are exactly those two - a stop the broker can watch and one target
    that sells everything - with whole shares to sell and the price between them. A target that
    sells a part, a second target, or a stop that waits for a close leaves each a line of its own.

    So do puts the account holds in the stop's place (``spared``, as ``overlays.stands_in`` gives
    them): the stop is then for the shares they leave out, or asleep, and no longer for all that is
    held - while an order left with the broker sells what it was left for, whatever puts there are.
    """
    sales = [step for step in steps(plan) if step["kind"] in ("stop", "target") and step["id"] not in settled]
    if held < 1 or spared or [step["kind"] for step in sales] != ["stop", "target"]:
        return None
    stop, target = sales
    if "action" in stop and stop["action"]["shares"] != math.floor(held):
        return None
    if "close" in (stop.get("basis"), target.get("basis")) or target["sell_pct"] < 100:
        return None
    if price is not None and not stop["price"] < price < target["price"]:
        return None  # one of the two has come: it is a sale to make now, no longer one to leave resting
    return stop, target


def ways(
    plan: dict[str, Any],
    *,
    held: float,
    settled: frozenset[str] = frozenset(),
    price: float | None = None,
    spared: dict[str, Any] | None = None,
) -> dict[str, str]:
    """How each step of a table still to be dealt with is carried out, as the one order it is.

    ``rest``: it can be left with the broker now and needs nobody when its price comes - a buy at
    its price, or the one sale a table has. ``watch``: it is watched for here, and sent when its
    moment comes, by the reader's hand or as they confirmed in advance. Orders resting at a broker
    each lay claim to their shares: a stop for everything and a target for a part cannot both rest,
    and with either resting the other could not be sent in one go. So sales rest only when there is
    one of them, or when the two of them are one order (``exits_together``, which is what ``price``
    and ``spared`` are for), and a stop that waits for a close never does. ``now``: an outcome has
    called for it.
    """
    coming = [step for step in steps(plan) if step["kind"] != "checkpoint" and step["id"] not in settled]
    sales = [step for step in coming if step["kind"] in ("stop", "target")]
    alone = len(sales) == 1 and sales[0].get("basis") != "close" and held >= 1
    paired = exits_together(plan, held=held, price=price, settled=settled, spared=spared) is not None
    return {
        step["id"]: "now"
        if step.get("price") is None
        else "rest"
        if step["kind"] == "buy" or alone or paired
        else "watch"
        for step in coming
    }


def placed(step: dict[str, Any], orders: Iterable[dict[str, Any]]) -> bool:
    """Whether an order working at the broker stands for this step: on its side, at its price.

    An exit attached to a buy that is still working counts as the order it will become. The page
    matches orders to steps the same way to mark them on the chart (``restingFor`` in
    ``web/js/plan.js``): the two are kept alike.
    """
    if step.get("price") is None:
        return False
    side, level = ("buy" if step["kind"] == "buy" else "sell"), step["price"]
    for order in orders:
        for row in (order, *(order.get("legs") or [])):
            stopping = str(row.get("type") or "").startswith("stop")
            first, second = ("stop_price", "limit_price") if stopping else ("limit_price", "stop_price")
            price = row.get(first) or row.get(second)
            if row.get("side") == side and price and abs(price - level) <= max(0.011, level * 0.0005):
                return True
    return False


def early(step: dict[str, Any]) -> bool:
    """Whether an order confirmed in advance for this step may be sent before the open or after the
    close as well: only a line that waits for a touch has a moment there. A close is the regular
    session's own, and an event's outcome is judged at the event's time."""
    return step["kind"] != "checkpoint" and step.get("price") is not None and step.get("basis") != "close"


def advance(step: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any] | None:
    """The order to confirm in advance for a step of a sized plan: what is sent when its moment comes.

    A sale is a share of whatever is held then. A buy names its shares, so one that could not be
    sized has nothing to confirm. What waits for a price is sent at that price; a stop, and what an
    outcome calls for at once, at the market's.

    A price that is met on a touch may be met before the open or after the close, and the chance
    may not last till the bell: a buy and a target are confirmed for those hours too
    (``extended_pct``: how far past the price then the limit of the order sent there is set). A
    stop is not, as the plan gives it - it sells everything, and a dip in a thin market is not the
    fall it guards against - though the reader may confirm it so.
    """
    hours = {"extended_pct": EXTENDED_PAST_PCT} if early(step) else {}
    if step["kind"] == "buy":
        if not step.get("shares"):
            return None
        stop, _ = exits_with(plan)
        order = {"side": "buy", "shares": step["shares"], "time_in_force": "gtc"}
        order |= {"stop_loss": stop["price"]} if stop else {}
        if step["price"] is None:
            return order | {"type": "market"}
        return order | {"type": "limit", "limit_price": step["price"]} | hours
    if step["kind"] == "target":
        return {
            "side": "sell",
            "type": "limit",
            "sell_pct": step["sell_pct"],
            "limit_price": step["price"],
            "time_in_force": "gtc",
        } | hours
    if step["kind"] in ("stop", "sell"):
        share = step.get("sell_pct", 100)
        return {"side": "sell", "type": "market", "sell_pct": share, "time_in_force": "day"}
    return None


def step_order(
    step: dict[str, Any],
    plan: dict[str, Any],
    *,
    quote: dict[str, Any] | None,
    position: dict[str, Any] | None,
    due: bool = False,
    settled: frozenset[str] = frozenset(),
    spared: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The order one step of a sized plan asks for, in the shape of a drafted ticket.

    A buy rests at its price, with the exits it can carry (``exits_with``); a target or an intraday
    stop can rest too. A plain limit order waiting at its line - a buy that carries no exit, a
    target - rests as ``RESTING_TIF``: till cancelled, and able to fill before the open and after
    the close as well, which an order with an exit attached, or a stop, cannot. A stop on a closing
    basis cannot be left with the broker: its ticket is a sale at the bid, to be sent once the close
    has confirmed it, and so is that of a stop whose price has already come (``due``). What an
    outcome calls for at once - a tranche bought at the market, a sale - is priced at the quote: a
    buy at the ask, a sale at the bid.

    A holder's stop and target that can rest together (``exits_together``, among the steps not in
    ``settled``) are the same order whichever of the two is asked about: a sale of everything held
    at the target's limit with the stop under it, of which the broker fills one and cancels the
    other. ``steps`` names the lines it carries out: the one its limit stands for, then its stop's.

    ``spared``: the puts the account holds in the stop's place, as ``overlays.stands_in`` gives
    them. Where they answer for a part of the holding, the stop's own order is of the shares they
    leave out: a share under a put is the put's to answer for. And while they stand in at all, the
    stop and a target are not one order (``exits_together``): each is a line of its own.
    """
    if step["kind"] in ("review_up", "review_down"):
        return None  # only an explicitly approved, fresh account check can open a preview
    held = math.floor(max(finite((position or {}).get("shares")) or 0.0, 0.0))
    quote = quote or {}
    ticket: dict[str, Any] = {"take_profit": None, "stop_loss": None, "time_in_force": "gtc", "warnings": []}
    if step["kind"] == "buy":
        order_number = step.get("n") or int(step["id"][1:])
        ask = quote.get("ask") or quote.get("price")
        stop, target = exits_with(plan)
        tranche = {"n": order_number, "share": step["weight_pct"]}
        if step["price"] is None:
            if not ask:
                return None  # bought at the market, and there is no market price to be had
            limit = ask
            basis = [
                wording.say(
                    "计划的第 {n} 批：它等的结果已经出现，按市价买入计划仓位的 {share}%。", **tranche
                ),
                wording.say("限价取当前卖一价，避免成交价滑出预期。"),
            ]
        else:
            limit = min(step["price"], ask) if ask else step["price"]
            basis = [
                wording.say(
                    "计划的第 {n} 批：在 {price} 买入计划仓位的 {share}%。",
                    price=f"{step['price']:g}",
                    **tranche,
                )
            ]
        if step.get("why"):
            basis.append(wording.say("选这个价位的理由：{why}", why=plain(step["why"])))
        if step["price"] is not None and ask and ask < step["price"]:
            basis.append(wording.say("现价已经低于这一批的价位，限价取当前卖一价，避免成交价滑出预期。"))
        if stop and target:
            basis.append(
                wording.say(
                    "止损 {stop} 和止盈 {target} 随这张单一起挂出：成交后两头都由券商盯着。",
                    stop=f"{stop['price']:g}",
                    target=f"{target['price']:g}",
                )
            )
        elif stop:
            basis.append(
                wording.say("止损 {stop} 随这张单一起挂出，成交后持仓就有保护。", stop=f"{stop['price']:g}")
            )
        elif plan["stop"] and plan["stop"].get("basis") == "close":
            basis.append(
                wording.say(
                    "止损 {stop} 不随这张单挂出：它要等收盘价确认，券商盯不了。"
                    "它是计划里单独的一条线，到时由看板提醒你，也可以预授权。",
                    stop=f"{plan['stop']['price']:g}",
                )
            )
        elif plan["stop"]:
            basis.append(
                wording.say(
                    "止损 {stop} 不随这张单挂出：挂在券商的止损会占住止盈要卖的那部分股票。"
                    "它是计划里单独的一条线，到时由看板提醒你，也可以预授权。",
                    stop=f"{plan['stop']['price']:g}",
                )
            )
        budget = plan.get("budget") or {}
        if budget.get("unsafe_size") or (budget.get("target_shares") and not step["shares"]):
            return None
        if step["shares"] is None:
            ticket["warnings"].append(wording.say("读不到券商账户净值，无法按资金规模计算数量，请自行填写。"))
        elif step["shares"] == 0:
            ticket["warnings"].append(wording.say("按计划仓位算下来，这一批不足 1 股。"))
        return ticket | {
            "side": "buy",
            "type": "limit",
            "limit_price": cents(limit),
            "stop_price": None,
            "shares": step["shares"],
            "stop_loss": stop["price"] if stop else None,
            "take_profit": target["price"] if target else None,
            "time_in_force": "gtc" if stop or target or step["price"] is None else RESTING_TIF,
            "basis": basis,
        }
    if step["kind"] not in ("stop", "target", "sell") or held < 1:
        return None  # a checkpoint asks for a judgment, and there is nothing to sell without a position
    at_once = step["kind"] == "sell"
    together = (
        None
        if at_once or due
        else exits_together(plan, held=held, price=quote.get("price"), settled=settled, spared=spared)
    )
    # Only for the two lines themselves: a line already dealt with is no part of what the others make.
    if together and step["id"] in (together[0]["id"], together[1]["id"]):
        stop, target = together
        basis = [
            wording.say(
                "计划的止盈和止损合成一张单：涨到 {target} 限价卖出，"
                "或者跌破 {stop} 按市价卖出，两头都是现在持有的全部 {held} 股。",
                target=f"{target['price']:g}",
                stop=f"{stop['price']:g}",
                held=held,
            ),
            wording.say(
                "这两条线能一起挂在券商：止损是盘中触发的，止盈只有一档、卖出的也是全部，"
                "两头数量相同，券商把它们当成一张“二选一”的单（OCO）："
                "一头成交，另一头自动撤销，不会各占一份股票。"
            ),
        ]
        if target.get("why"):
            basis.append(wording.say("止盈选这个价位的理由：{why}", why=plain(target["why"])))
        if stop.get("why"):
            basis.append(wording.say("止损选这个价位的理由：{why}", why=plain(stop["why"])))
        if any(entry["id"] not in settled for entry in plan["entries"]):
            ticket["warnings"].append(
                wording.say(
                    "计划里还有没买的批次：这张单只管现在持有的 {held} 股，之后买入的部分不在里面。",
                    held=held,
                )
            )
        return ticket | {
            "side": "sell",
            "type": "limit",
            "limit_price": target["price"],
            "stop_price": None,
            "shares": held,
            "stop_loss": stop["price"],
            "basis": basis,
            "steps": [target["id"], stop["id"]],
        }
    # A stop whose price has come is past resting: a stop order under the market would be refused.
    resting = not at_once and step.get("basis") != "close" and not (due and step["kind"] == "stop")
    selling = held if step["kind"] == "stop" else min(max(math.floor(held * step["sell_pct"] / 100), 1), held)
    if step["kind"] == "stop" and "action" in step:
        selling = step["action"]["shares"]
        if not selling:
            return None
    if step["kind"] == "stop" and spared:
        selling = min(spared["left_out"], selling)  # the stop is in effect for these, the puts for the rest
        if not selling:
            return None
        if spared.get("settling"):
            warning = wording.say(
                "部分看跌期权的交割尚未核实：这张单只卖可卖的 {left} 股，剩余 {shares} 股保留。",
                left=selling,
                shares=spared["shares"],
            )
        else:
            warning = wording.say(
                "账户持有的 {contracts} 张看跌期权保护着 {shares} 股到 {until}："
                "这张单只卖出没有被保护的 {left} 股，保护结束之后那 {shares} 股要另行止损。",
                contracts=f"{spared['contracts']:g}",
                shares=spared["shares"],
                until=spared["until"],
                left=selling,
            )
        ticket["warnings"].append(warning)
    if at_once:
        basis = [
            wording.say(
                "计划里这个结果出现后的一步：卖出持仓的 {share}%，共 {selling} 股。",
                share=step["sell_pct"],
                selling=selling,
            )
        ]
    elif step["kind"] == "stop":
        basis = [
            wording.say(
                "计划的止损：跌破 {price} 时卖出 {selling} 股。", price=f"{step['price']:g}", selling=selling
            )
        ]
    else:
        basis = [
            wording.say(
                "计划的止盈：涨到 {price} 时卖出 {selling} 股。", price=f"{step['price']:g}", selling=selling
            )
        ]
    if step.get("why") and at_once:
        basis.append(wording.say("这样做的理由：{why}", why=plain(step["why"])))
    elif step.get("why"):
        basis.append(wording.say("选这个价位的理由：{why}", why=plain(step["why"])))
    if not resting:
        if not (reference := quote.get("bid") or quote.get("price") or step.get("price")):
            return None  # a sale at the market's price, and there is no market price to be had
        basis.append(
            wording.say("限价取当前买一价，避免成交价滑出预期。")
            if at_once or step.get("basis") != "close"
            else wording.say("这一步要等收盘价确认，不能提前挂单：确认之后按当前买一价卖出。")
        )
        bid = cents(reference)
        return ticket | {
            "side": "sell",
            "type": "limit",
            "limit_price": bid,
            "stop_price": None,
            "shares": selling,
            "time_in_force": "day",
            "basis": basis,
        }
    stopping = step["kind"] == "stop"
    return ticket | {
        "side": "sell",
        "type": "stop" if stopping else "limit",
        "limit_price": None if stopping else step["price"],
        "stop_price": step["price"] if stopping else None,
        "shares": selling,
        "time_in_force": "gtc" if stopping else RESTING_TIF,
        "basis": basis,
    }


def changes(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[str]:
    """What moved between two versions of a plan, level by level, in the reader's words."""
    if not previous:
        return []
    moved: list[str] = []

    def levels(plan: dict[str, Any], kind: str) -> list[float]:
        return sorted(step["price"] for step in steps(plan) if step["kind"] == kind)

    for kind in ("buy", "stop", "target"):
        before, after = levels(previous, kind), levels(current, kind)
        if before == after:
            continue
        none = wording.say("无")
        lines = {
            "was": wording.joined(f"{level:g}" for level in before) or none,
            "now": wording.joined(f"{level:g}" for level in after) or none,
        }
        if kind == "buy":
            moved.append(wording.say("买入价位：{was} → {now}", **lines))
        elif kind == "stop":
            moved.append(wording.say("止损位：{was} → {now}", **lines))
        else:
            moved.append(wording.say("止盈价位：{was} → {now}", **lines))
    return [*moved, *_events_moved(previous, current), *_responses_moved(previous, current)]


def _events_moved(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Which events a new version waits for, which it no longer does, and which have another date.

    An event is known by its own words. Its id only counts its place in one version, so events that
    merely stand in another order have not changed.
    """
    gone = [(row["what"], row["at"]) for row in previous.get("checkpoints") or []]
    new = []
    for row in current.get("checkpoints") or []:
        event = (row["what"], row["at"])
        if event in gone:
            gone.remove(event)
        else:
            new.append(event)
    lines, dates = [], []
    for what, now in list(new):
        if event := next((event for event in gone if event[0] == what), None):
            gone.remove(event)
            new.remove((what, now))
            days = [at and at[5:] for at in (event[1], now)]
            if days[0] == days[1]:  # only the year was put right
                days = [event[1], now]
            was, now = (day or wording.say("日期待定") for day in days)
            dates.append(wording.say("{what}（{was} → {now}）", what=what, was=was, now=now))
    added, dropped = ([what for what, _ in events] for events in (new, gone))
    if len(added) == len(dropped) == 1:
        lines.append(wording.say("关键事件更换：{was} → {now}", was=dropped[0], now=added[0]))
    else:
        if added:
            lines.append(wording.say("关键事件新增：{events}", events=wording.joined(added)))
        if dropped:
            lines.append(wording.say("关键事件移除：{events}", events=wording.joined(dropped)))
    if dates:
        lines.append(wording.say("关键事件改期：{events}", events=wording.joined(dates)))
    return lines


def _responses_moved(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """The events both versions wait for whose outcomes now call for something else.

    An outcome is known by its name, as an event is by its words: its letter only counts its place.
    """
    listed = [plan.get("checkpoints") or [] for plan in (previous, current)]
    words = [[row["what"] for row in rows] for rows in listed]

    def calls(plan: dict[str, Any], rows: list[dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, list]]:
        """What each outcome of each event calls for. Two events of the same words go by their dates too."""
        called = defaultdict(list)
        for kind in ("entries", "stops", "targets", "sells"):
            for step in (plan.get("later") or {}).get(kind, ()):
                size = step.get("sell_pct") or step.get("weight_pct") or 0
                for ref in step["after"]:
                    called[ref].append((kind, step.get("price") or 0.0, size))
        return {
            (row["what"], row["at"] if any(side.count(row["what"]) > 1 for side in words) else None): {
                outcome.get("label") or outcome["key"]: sorted(called[f"{row['id']}.{outcome['key']}"])
                for outcome in row.get("outcomes") or ()
            }
            for row in rows
        }

    def differ(was: dict[str, list], now: dict[str, list]) -> bool:
        both = was.keys() & now.keys()
        # Those with a new name are compared in their order.
        anew = ([steps for name, steps in side.items() if name not in both] for side in (was, now))
        return any(was[name] != now[name] for name in both) or any(
            before != after for before, after in zip_longest(*anew, fillvalue=[])
        )

    was, now = (calls(plan, rows) for plan, rows in zip((previous, current), listed, strict=True))
    changed = dict.fromkeys(event[0] for event in now if event in was and differ(was[event], now[event]))
    return [wording.say("事件应对调整：{events}", events=wording.joined(changed))] if changed else []


def in_title(line: str) -> str:
    """A line of ``changes`` as the title of an alert has it.

    The names of events are cut to the room there is, and both of them where one stands in for
    another. A figure is kept or left out whole: half a price reads as another price.
    """
    head, colon, rest = line.partition("：" if "：" in line else ": ")
    room = (44 if re.search(r"[一-鿿]", line) else 88) - len(head + colon)
    if len(rest) <= room or not re.search(r"[^\W\d_]{2}", rest):  # it fits, or it is prices alone
        return line

    def cut(text: str, size: int) -> str:
        if len(text) <= size:
            return text
        kept = text[: size - 1]
        if re.match(r"[\d.,:-]", text[size - 1]):
            kept = re.sub(r"[\d.,:-]+$", "", kept)
        return kept.rstrip("、,，（( →") + "…"

    was, arrow, now = rest.partition(" → ")
    if arrow and all(was.count(left) == was.count(right) for left, right in ("（）", "()")):
        half = (room - len(arrow)) // 2
        sizes = (max(half, 2 * half - len(other)) for other in (now, was))
        rest = arrow.join(cut(name, size) for name, size in zip((was, now), sizes, strict=True))
    return head + colon + cut(rest, room)
