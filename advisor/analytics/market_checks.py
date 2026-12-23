"""Identify timed observations and recurring questions in existing plans.

A daily check is different from a dated yes/no question. Missing the line today does not
settle it for the rest of the plan. Even a positive match is a proposal for the reader, and
where the plan leaves what follows to them, a match only brings them the question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from .. import wording
from ..util import (
    EARLY_CLOSE,
    MARKET_CLOSE,
    MARKET_OPEN,
    MARKET_TZ,
    closes_early,
    finite,
    is_market_open,
    market_day,
    parse_iso,
)
from . import checkpoints

_PRICE = re.compile(
    r"(?P<term>收盘价?|成交价|报价|现价|股价)(?:均)?(?:首次)?(?:严格)?"
    r"(?P<op>低于或等于|小于或等于|高于或等于|大于或等于|达到或超过|不高于|不低于|低于|高于|≤|≥|<|>)"
    r"[$＄]?(?P<value>\d{1,6}(?:\.\d{1,4})?)(?:美元|美金)?(?![\d.%％])"
)
_OPS = {
    "低于": "<",
    "高于": ">",
    "达到或超过": "≥",
    "大于或等于": "≥",
    "高于或等于": "≥",
    "不低于": "≥",
    "不高于": "≤",
    "低于或等于": "≤",
    "小于或等于": "≤",
}
_BESIDE = (
    r"开盘价|前收盘|开在|跳空开|成交量|均线|非农|就业|基金结构|"
    r"减仓完成|确认启用|回落|站稳|持续\d|未触发(?!则)|未确认|仅当|必须同时|前提|换手|净申购|"
    r"净申赎|报告期|财报|业绩|公告|指引|高点以来|昨日|上一交易日|(?:\d|[一二三])分钟"
)
_EXTRA = re.compile(rf"{_BESIDE}|已成交|买入成交|试仓成交|成交后")

# How plans word a day of trading, an outcome of another event that has not come, and a price.
_DAY = r"(?:美股|美国)?(?:正常|常规)?交易日"
_EACH = rf"每(?:一?个?{_DAY}|[日天])"
_NEXT = rf"(?m:^)[从自]?(?:次日|[下次]一?个?{_DAY})(?:起|开始)"
_TRANCHE = r"第[一二三四五六\d]+[档批笔]"
_REF = r"[ce]\d+\.[abc]"
_LABEL = r"[^，。；、（）\dA-Za-z未没不仅若且除或和与及并]{1,12}"
_ONE = rf"(?:事件)?{_REF}(?:（{_LABEL}）)?"
_REFS = rf"{_ONE}(?:(?:以及|[、，,/或和与及])+{_ONE})*(?:中的?任[一何][项个]?)?"
_NAMED = rf"{_LABEL}（{_REF}）"
_COME = r"被?(?:触发|出现|发生|成立|确认|证实)"
_NOT = rf"[尚并还仍均都]*(?:未|没有?){_COME}"
_DID = rf"(?:任一)?(?:已经?)?{_COME}"
_ABSENT = re.compile(
    rf"{_NOT}(?:{_REFS}|{_NAMED}(?:[、或和与及]+{_NAMED})*)|{_REFS}{_NOT}前?|"
    rf"(?:除非|直到){_REFS}{_DID}(?:为止)?(?:[，,]?否则)?(?![时后]|\W*(?:[才再则就]|否则))|"
    rf"{_REFS}{_DID}(?:前|后?[，,]?[则就即]?(?:停止|失效))"
)
_QUOTED = r"(?:报价|现价|股价|价格)"
_AMOUNT = r"(\d+(?:\.\d+)?)美元"
_AT_MOST = r"(?:不高于|不超过|(?:低于|小于)或等于|(?:等于|达到)或低于|≤)"
_AT_LEAST = r"(?:不低于|(?:高于|大于)或等于|(?:等于|达到)或高于|≥)"
_BELOW = r"(?:严格)?(?:低于|小于|<)"
_REACHED = r"(?:进入|到达|达到|触及|[跌降回]落?[到至入])"
_WAIT = rf"[时则就，,]*(?:(?:不判定[，,]?)?(?:(?:下一?个?{_DAY})?继续(?:等待|核价)?|等待)|不判定)"
# Words that add no condition to a zone. "After", "bought", "wait", "give up" and the like may be one.
_PLAIN = (
    rf"{_REACHED}|{_QUOTED}|(?:买入|加仓|建仓)(?:区间?|价位?|点)|买点|区间|价位|首次(?![核复检判])|看到|落在|"
    r"处于|到价|之间|系统|人工|自动|核价|核对|复核|检查|判定|判断|一次(?![才再后])|是否|还是|继续|"
    r"[该这本]一?档|如果|为准|情况下|前提下|期间|[若则才从由在以内仅只且也时的仍]"
)


# How a plan words a condition on a quoted price in words no rule reads. The word before a figure tells
# it from any other sum.
_SUM = r"(?:\d{1,3}(?:,\d{3})+|\d{1,6})(?:\.\d{1,4})?"
_QUOTE = r"收盘|成交价|股价|报价|现价|价格|盘中|单日"
_MOVE = r"跌|涨|突破|升破|触及|回落|回升|回到|重回|重返|收复|反弹|升[至到]|降[至到]|站上|站稳|守住|失守"
_LINE = r"均线|前高|前低|支撑|阻力|压力位"
_LEVEL = re.compile(
    # 回到 48 至 51 美元, 突破 $51
    rf"(?:{_QUOTE}|{_MOVE})[^，。；、？\d$＄]{{0,12}}(?:[$＄]?{_SUM}(?:(?:美元|美金)?[至到或和与、~～–—-][$＄]?{_SUM})*"
    rf"(?:美元|美金|USD)|[$＄]{_SUM}(?![\d.,]*[亿万]))"
    # 站上 50 日均线, 支撑是否守住
    rf"|(?:{_QUOTE}|{_MOVE})[^，。；、？]{{0,8}}(?:{_LINE})|(?:{_LINE})[^，。；、？]{{0,6}}(?:{_MOVE})"
    # 单日跌幅超过 8%
    rf"|(?:{_QUOTE}|高点|低点)[^，。；、？\d]{{0,8}}(?:{_MOVE})[^，。；、？\d]{{0,8}}\d+(?:\.\d+)?[%％]"
)
_NOUN = r"\b(?:prices?|stock|shares|clos\w+|trad\w+|quot\w+)\b"
_VERB = r"\b(?:falls?|drops?|dips?|rises?|climbs?|rebounds?|breaks?|reclaims?|holds?|touch(?:es)?|returns?)\b"
_LEVEL_EN = re.compile(
    rf"(?:{_NOUN}|{_VERB})[^$\d]{{0,48}}\${_SUM}(?![\d.,]*\s?(?:[bmk]\b|bn|billion|million))"
    rf"|{_NOUN}[^%]{{0,48}}(?:\d%|\d-(?:day|week)\b.{{0,12}}\baverage)",
    re.I,
)
# Figures a plan also gives in dollars or per cent that no quote shows: they are reported, or agreed on.
_REPORTED = re.compile(
    r"每股(?!价)|股息|分红|派息|目标价|收购|要约|私有化|合约|售价|收入|营收|利润|毛利|成本|需求|订单|份额|销量|出货|"
    r"库存|产能|保证金|EPS\b|earnings|dividend|target|offer|contract|revenue|sales|margin|cost|demand",
    re.I,
)


# How a plan words a price whose coming only brings the reader a question (``_asked``). Which side of
# the figure is meant is read off the words next to it, the longer ones first.
_FIGURE = re.compile(
    rf"(?<![\d.,])(?:[$＄]({_SUM})(?:美元|美金|USD|(?![\d.,]*[\d亿万]))|({_SUM})(?:美元|美金|USD))"
)
_SIDES = {
    "≤": r"触及或跌破|不高于|不超过|(?:低于|小于)或等于|(?:等于|达到)或低于|[跌降]回?[至到]|≤",
    "≥": r"触及或(?:超过|突破)|不低于|(?:高于|大于)或等于|(?:等于|达到)或(?:高于|超过)|[涨升]回?[至到]|≥",
    "<": r"[跌击]破|跌穿|失守|低于|小于|<",
    ">": r"突破|[涨升]破|站上|超过|高于|大于|>",
}
_BOUGHT = (
    r"(?:(?:买入|建仓|开仓|入场|成交)(?:已?成交|完成)?之?后|(?:持仓|持有|持股)(?:期间|时|后)|"
    r"已有(?:买入成交|买入|成交|持仓))"
)
# One tranche of several, or all of them: a number of shares held does not tell which were bought.
_WHICH = r"第[二三四五六2-6][批笔档]|两[批笔档]|全部(?:买入|成交)|[均都]已?成交"
_OWN = (
    rf"{_BOUGHT}|{_EACH}|{_DAY}|{_QUOTED}|收盘价?|成交价|正式|盘中|触及|时段|美股|美东(?:时间)?|该股|[正本]股|"
    r"首[次个]|再次|任[一何意]|某|一旦|如果|是否|能否|已经?|严格|[若当该本此又仍的在位处于日天个后时]"
)
_THEN = re.compile(
    r"(?:(?:[时后则即就便才需应由请]|是否|要不要|启动|进入|触发|[且并](?:由|经)?(?:系统|账户|读者|人工)).*)?"
)
# A shape of the price, or a thing beside it, that one quote does not show.
_SHAPE = re.compile(
    rf"{_BESIDE}|{_WHICH}|{_LINE}|回踩|反弹|回升|收[回复]|守住|企稳|附近|左右|大约|上下|区间|[涨跌]幅|[%％]|"
    r"新[高低]|连续|放量|缩量|盘前|(?<!收)盘后|夜盘|启用|以来|累计|\d月\d"
)
_AFTER = (
    rf"{_BOUGHT}|(?:收盘价?|到价|触及|触[发价线]|跌[破至到]|[涨升突][破至到]|复核|核[对实查价]|回执|确认|检查|判断|"
    r"美元|美金|USD|以[上下])后|"
    r"收盘价?(?:正式)?(?:公布|发布|产生)后|计划(?:更新|保存|生效|发布)后|[此之随以今其然最]后|后续"
)
_IF = re.compile(
    r"(?:并且?|而且|且|同时|以及|或者?)(?!(?:由|经)?(?:系统|账户|读者|人工|收到))|除非|只要|仅[在当]|只有|"
    r"(?:若|如果|倘若|一旦|当(?![日天时前地]))(?!(?:当[日天]|[仍尚])?(?:未|没有?)?(?:触[及发价线]|到价|达到))"
)
_AT_CLOSE = re.compile(r"收盘[后时]?(?:由)?(?:人工|手动|系统|自动)?(?:核[对实查价]|检查|复核|判断|确认)")
# Giving shares up is a question for somebody who holds them. Buying is one for anybody.
EXIT = re.compile(r"退出|清仓|[减平]仓|减持|卖出|止盈|止损|兑现|离场|了结|落袋")
_ENTRY = re.compile(r"买入|[加建补]仓|追加|抄底|接回|[进入]场")


@dataclass(frozen=True)
class AfterResults:
    """A relative clock starts on the actual release day, never the estimated date."""

    days: int
    quarter: str
    clock: str
    average: int
    floor: str

    def matches(self, period: str) -> bool:
        return bool(period and (not self.quarter or period.endswith(self.quarter)))

    def compare(self, price: float, dates: list[str], bars: list) -> dict | None:
        """Match every previous session. For the current session use only the named minute."""
        if not (self.average >= 2 and len(dates) == len(set(dates)) == self.average - 1):
            return None
        values = {}
        for bar in bars:
            if not isinstance(bar, (tuple, list)) or len(bar) < 5 or bar[0] not in dates:
                continue
            value = finite(bar[4])
            if bar[0] in values or not value or value <= 0 or isinstance(bar[4], bool):
                return None
            values[bar[0]] = Decimal(str(value))
        if len(values) != len(dates):
            return None
        current = Decimal(str(price))
        total = sum(values.values()) + current
        return {
            "sessions": self.average,
            "from": dates[0],
            "through": dates[-1],
            "average": float(total / self.average),
            "floor": float(self.floor),
            "at_or_below_average": current * self.average <= total,
            "at_or_below_floor": current <= Decimal(self.floor),
        }


def after_results(point: dict) -> AfterResults | None:
    """Recognise a post-release calendar delay. Only a strict disjunction can settle on price."""
    if (
        any(point.get(k) for k in ("at", "check", "review_at", "source", "slower"))
        or checkpoints.kind(point) != "earnings"
    ):
        return None
    when = re.sub(r"\s+", "", point.get("when") or "").replace("：", ":")
    delay = re.search(
        r"(?:财报|业绩)(?:实际)?(?:公布|发布|披露)(?:日|日期)?(?:为起点[，,]?|后)?满(\d{1,2})个?自然日(?:当天|当日)?(?:或之后)?的?首个交易日美东(?:时间)?",
        when,
    )
    if not delay or not 1 <= int(delay[1]) <= 60 or re.search(r"北京时间|西部|UTC", when):
        return None
    clocks = {
        f"{int(m[1]):02}:{m[2]}"
        for m in checkpoints.CLOCK.finditer(checkpoints.criteria(point).replace("：", ":"))
    }
    if len(clocks) != 1:
        return None
    clock = clocks.pop()
    if not "09:30" <= clock < "16:00":
        return None
    quarter = ""
    if match := re.search(checkpoints.QUARTER + r"(?:财报|业绩)", when):
        quarter = f"Q{checkpoints.ORDINAL.index(match[1] or match[2]) % 4 + 1}"
    outcomes = point.get("outcomes") or []
    if len(outcomes) == 2:
        a, b = [re.sub(r"\s+", "", o.get("evidence") or "").replace("：", ":") for o in outcomes]
        first = re.match(
            rf"美东{clock}股价(?:等于或低于|不高于)(?:当时的)?(\d{{1,3}})日均线[，,]?或股价(?:等于或低于|不高于)(\d+(?:\.\d+)?)美元(?:[。.]?$|[，,]?或)",
            a,
        )
        if (
            first
            and 2 <= int(first[1]) <= 200
            and 0 < float(first[2]) <= 1_000_000
            and re.match(rf"美东{clock}股价同时高于(?:当时的)?{first[1]}日均线和{re.escape(first[2])}美元", b)
            and not re.search(r"并且(?:以上|上述)|同时(?:还|须)|无论|除非|前提|仅当", a)
        ):
            return AfterResults(int(delay[1]), quarter, clock, int(first[1]), first[2])
    return AfterResults(int(delay[1]), quarter, clock, 0, "")


def timely(stamp: str | None, now: datetime, seconds: int = 90) -> bool:
    """Bound both the age and permissible clock skew of a reported observation."""
    try:
        return bool(stamp and -3 <= (now - parse_iso(stamp)).total_seconds() <= seconds)
    except (TypeError, ValueError, AttributeError, OverflowError):
        return False


@dataclass(frozen=True)
class Rule:
    op: str
    value: float
    basis: str
    clock: str = ""
    pair: bool = False
    band: float | None = None
    through: float | None = None
    unless: tuple[str, ...] = ()
    next_session: bool = False
    requires: str = ""
    prior_price: float | None = None
    buy_prices: tuple[float, ...] = ()
    asks: bool = False  # its price only brings the reader the question, and answers nothing (``_asked``)

    def met(self, price: float) -> bool:
        return {
            "<": price < self.value,
            "≤": price <= self.value,
            ">": price > self.value,
            "≥": price >= self.value,
        }[self.op]

    def outcome(self, point: dict, price: float, previous: float | None = None) -> str | None:
        if self.asks:
            return None
        outcomes = point["outcomes"]
        if self.basis == "open" and (previous is None or self.met(previous)):
            return None  # only a crossing at the open settles a recurring gap question
        if self.pair and (previous is None or not self.met(previous)):
            return None
        if self.met(price):
            return outcomes[0]["key"]
        if self.basis == "minute":
            return outcomes[1 if self.band is None or price < self.band else 2]["key"]
        if self.pair or (self.band and price < self.band) or (self.through and price <= self.through):
            return outcomes[1]["key"]
        return None

    def line(self) -> str:
        """Its price and the side of it that counts, as the reader is told them."""
        price = f"{self.value:g}"
        if self.op == "≤":
            return wording.say("不高于 {price} 美元", price=price)
        if self.op == "<":
            return wording.say("低于 {price} 美元", price=price)
        if self.op == "≥":
            return wording.say("达到 {price} 美元", price=price)
        return wording.say("高于 {price} 美元", price=price)

    def spoken_for(self, now: datetime) -> date:
        """The last session an answer given now is about: today's once its moment has come."""
        local = now.astimezone(MARKET_TZ)
        day = local.date()
        if self.clock:
            moment = time.fromisoformat(self.clock)
        elif self.basis == "touch":
            moment = MARKET_OPEN
        else:
            moment = EARLY_CLOSE if closes_early(day) else MARKET_CLOSE
        return day if local.time() >= moment else day - timedelta(days=1)

    def label(self) -> str:
        if self.asks:
            if self.basis == "close":
                said = wording.say("每日核对正式收盘价，{line}时提醒你决定", line=self.line())
            elif self.clock:
                said = wording.say(
                    "每个交易日 {time} ET 核价，{line}时提醒你决定", time=self.clock, line=self.line()
                )
            else:
                said = wording.say("常规时段持续核价，{line}时提醒你决定", line=self.line())
            return said + wording.say("（持股期间）") if self.requires == "held" else said
        if self.basis == "minute":
            return wording.say("按指定日期 {time} ET 的成交价核对", time=self.clock)
        if self.basis == "deadline":
            return wording.say("收盘后逐笔核对原买单回执")
        if self.basis == "open":
            return wording.say("对照上次正式收盘和当日开盘")
        if self.basis == "fill":
            return wording.say("跟踪计划买单回执和可卖股数")
        if self.requires == "payroll":
            return wording.say("收盘触线后查美国就业报告")
        if self.requires == "active":
            return wording.say("批准启用后持续核价")
        if self.requires in {"bought", "pending_buy"}:
            return (
                wording.say("首笔成交后核对正式收盘")
                if self.basis == "close"
                else wording.say("首笔成交后持续核价")
            )
        if self.requires == "sold":
            return wording.say("首档卖出成交后核对下一档")
        if self.requires == "guarded":
            return wording.say("每个交易日 {time} ET 核对持仓、退出条件和报价", time=self.clock)
        if self.pair:
            return wording.say("连续两个交易日的正式收盘")
        if self.basis == "close":
            return wording.say("每日正式收盘")
        if self.clock:
            return wording.say("每个交易日 {time} ET 核价", time=self.clock)
        return wording.say("常规时段持续核价")

    def accepts(self, quote: dict, now: datetime, written: str) -> bool:
        stamp = quote.get("as_of")
        if not timely(stamp, now, 30) or not is_market_open(now):
            return False
        trade = parse_iso(stamp)
        if not is_market_open(trade) or trade < parse_iso(written) or market_day(trade) != market_day(now):
            return False
        if closes_early(market_day(now)) and now.astimezone(MARKET_TZ).time() >= EARLY_CLOSE:
            return False  # what trades then trades after the close
        if self.next_session and market_day(trade) <= market_day(parse_iso(written)):
            return False
        if self.clock:
            return all(t.astimezone(MARKET_TZ).strftime("%H:%M") == self.clock for t in (trade, now))
        return True

    def valid(self, table: dict, states: dict, reviews: dict) -> bool:
        """The plan can retire a price zone before the user sees the recommendation."""
        for ref in self.unless:
            sid, _, key = ref.partition(".")
            gate = next((row for row in table["checkpoints"] if row["id"] == sid), None)
            if not gate or key not in {o["key"] for o in gate["outcomes"]}:
                return False
            state = states.get(sid) or {}
            verdict = state.get("verdict") or {}
            if verdict.get("answer") in {key, "unclear"} or verdict.get("held"):
                return False
            if not verdict.get("answer") and (
                state.get("status", "waiting") != "waiting"
                or (reviews.get(sid) or {}).get("status") not in (None, "waiting")
            ):
                return False
        return True


def _zone(point: dict, symbol: str) -> Rule | None:
    """A scheduled upper trigger with a lower price floor. Both endpoints must agree in both
    outcomes. A quote above the trigger is not a negative outcome for the rest of the plan.

    What the plan says around the two prices has to be understood whole: any word that is not of the
    days, the minute, the tranche, the prices or what ends it may be one more condition.
    """
    said = (re.sub(r"\s+", "", point.get(key) or "") for key in ("what", "question", "when"))
    text = "\n".join(said).replace("：", ":")
    if len(point["outcomes"]) != 2 or not re.search(_EACH, text) or "美东" not in text:
        return None
    times = {f"{int(m[1]):02}:{m[2]}" for m in checkpoints.CLOCK.finditer(text)}
    if len(times) != 1 or not "09:30" <= (clock := next(iter(times))) < "16:00":
        return None
    a, b = [re.sub(r"\s+", "", o.get("evidence") or "").replace("：", ":") for o in point["outcomes"]]
    guard, _, first = a.rpartition("；")
    other, _, second = b.rpartition("；")
    if guard != other or (
        guard and not re.fullmatch(rf"{_TRANCHE}仍有效，未触发[^；。，且并仅若但同而已]+", guard)
    ):
        return None
    names = "|".join(filter(None, (re.escape(symbol), checkpoints.ISSUERS.get(symbol))))
    at = rf"(?:{_DAY})?美东(?:时间)?0?{clock.lstrip('0')}"
    seen = rf"(?:首次在{at}|{at}首次)看到(?:{names})?{_QUOTED}?"
    lead = rf"{seen}{_AT_MOST}{_AMOUNT}时，{_QUOTED}"
    low = re.fullmatch(rf"{lead}{_BELOW}{_AMOUNT}。?", first)
    inside = re.fullmatch(rf"{lead}{_AT_LEAST}{_AMOUNT}且{_AT_MOST}{_AMOUNT}。?", second)
    if not low or not inside or inside.groups() != (low[1], low[2], low[1]):
        return None
    if not 0 < float(low[2]) < float(low[1]):
        return None
    # Outcomes of other events are named only to say that the zone ends with them, and all of them are.
    refs = [ref for m in _ABSENT.finditer(f"{text}\n{guard}") for ref in re.findall(_REF, m[0])]
    ends = tuple(dict.fromkeys("c" + ref[1:] for ref in refs))
    either = rf"(?:不要求|[无不]论|不管){_TRANCHE}(?:是否)?(?:已经?|先)?成交"
    rest = re.sub(either, "，", _ABSENT.sub(" ", text))
    if (
        ("有效" in text and not ends)
        or (guard and len(re.split("[、/或和与及]+", guard)) > len(ends))
        or re.search(r"[A-Za-z\d]", re.sub(_TRANCHE, " ", _ABSENT.sub(" ", guard)))
        or len(set(re.findall(_TRANCHE, rest + guard))) > 1
    ):
        return None
    top, floor = (rf"(?<![\d.]){re.escape(value)}" for value in low.groups())
    known = (
        rf"{_NEXT}|(?m:^)[从自]?(?:[今即当]日|今天)(?:起|开始)|{_EACH}|美东(?:时间)?|"
        rf"{checkpoints.CLOCK.pattern}|(?:{_TRANCHE}|[该这本]一?档)仍?有效|{_TRANCHE}|(?<= )时?有效|"
        rf"(?<![A-Za-z])(?:{names})(?![A-Za-z])|{floor}(?:美元)?[至到~—–-]{top}美元|"
        rf"(?:{_AT_MOST}|{_REACHED}){top}美元(?:[及或]?以下)?|{top}美元(?:[及或]?以下|以内)|"
        rf"{_AT_LEAST}{floor}美元|{floor}美元[及或]?以上|是否(?:已经?)?(?:{_BELOW}|跌破){floor}美元|"
        rf"(?:高于{top}美元|未(?:到价|进入|到达)(?:区间)?|否则){_WAIT}|"
        rf"(?:{_BELOW}|跌破){floor}美元[时则就]*放弃|{_PLAIN}"
    )
    if re.search(r"\w", re.sub(known, " ", rest)) or not all(
        re.search(rf"{bound}(?![\d.:])", text) for bound in (top, floor)
    ):
        return None
    return Rule(
        "<",
        float(low[2]),
        "touch",
        clock,
        through=float(low[1]),
        unless=ends,
        next_session=bool(re.search(_NEXT, text)),
    )


def _composite(point: dict, symbol: str, text: str) -> Rule | None:
    """Identify the next observation, not an answer. Additional facts are compulsory.

    Match the plan's question against its positive outcome. Never turn a requirement on
    fills, the open, a time window or a macro release into a price-only predicate.
    """
    if len(point["outcomes"]) != 2:
        return None
    first, second = [re.sub(r"\s+", "", o.get("evidence") or "") for o in point["outcomes"]]
    question = re.sub(r"\s+", "", point.get("question") or "")
    if not first:
        return None
    if re.fullmatch(r"本计划是否已有正股实际成交并形成持仓[？?]?", question) and re.fullmatch(
        rf"本计划[\d.、或和美元]+限价买单中至少一笔已有实际成交回报，且账户持有可卖出的{re.escape(symbol)}正股。?",
        first,
    ):
        return Rule(">", 0, "fill", requires="bought")
    number = r"(\d{1,6}(?:\.\d{1,4})?)"
    gap = re.fullmatch(
        rf"(?:交易所行情显示)?前一交易日收盘价不低于{number}美元，且当日(?:正常|常规)交易时段开盘价低于{number}美元。?",
        re.split("[；;]", first)[0],
    )
    if (
        gap
        and 0 < float(gap[1]) == float(gap[2])
        and "跳空" in question
        and gap[1] in question
        and not re.search(r"财报|仅当|周线|成交量|连续|另外满足", text)
    ):
        return Rule("<", float(gap[1]), "open", requires="unfilled" if "尚未全部成交" in text else "")
    price = re.search(rf"收盘价?低于{number}美元", first)
    if price and price[1] in question and "非农" in question and "就业报告" in first and float(price[1]) > 0:
        return Rule("<", float(price[1]), "close", requires="payroll")
    if re.search(r"连续|回落|前收盘|上一个交易日|成交量|放量|均线高于|北京时间|低点以来", text + first):
        return None
    if point.get("after") and "读者确认启用" in text and "仍有效" in first:
        m = re.fullmatch(
            rf"[^；]+已由读者确认启用且仍有效，此后盘中成交价首次低于或等于{number}美元(?:，包含跳空跌破)?(?:；启用前触及该价不算)?。?",
            first,
        )
        if m and m[1] in question and float(m[1]) > 0 and "跌破" in question:
            return Rule("≤", float(m[1]), "touch", requires="active")
    m = re.fullmatch(
        rf"(?:首笔|首批)(?:试仓|正股|买入)成交后，(?:任一交易日)?(?:{re.escape(symbol)})?正式收盘价小于或等于{number}美元。?",
        first,
    )
    if m and m[1] in question and float(m[1]) > 0:
        return Rule("≤", float(m[1]), "close", requires="bought")
    m = re.fullmatch(
        rf"至少一批正股已成交，此后(?:常规|正常)交易时段成交价首次达到或超过{number}美元。?", first
    )
    if m and m[1] in question and float(m[1]) > 0:
        return Rule(
            "≥", float(m[1]), "touch", requires="pending_buy" if "仍有未成交买单" in text else "bought"
        )
    m = re.fullmatch(
        rf"第一笔{number}美元减仓已经成交，随后{re.escape(symbol)}盘中可交易价格达到或超过{number}美元(?:，包括跳空越过该价位)?。?",
        first,
    )
    if m and m[2] in question and 0 < float(m[1]) < float(m[2]):
        return Rule("≥", float(m[2]), "touch", requires="sold", prior_price=float(m[1]))
    m = re.fullmatch(
        rf"已有{re.escape(symbol)}持仓、尚未执行首次止盈，且本次美东(\d\d:\d\d)(?:人工)?复核未确认[ec](\d+\.[abc])，当时报价大于或等于{number}美元。?",
        first.replace("：", ":"),
    )
    if m and m[3] in question and float(m[3]) > 0 and m[1] in text and "严格低于" in second:
        return Rule("≥", float(m[3]), "touch", m[1], requires="guarded", unless=("c" + m[2],))
    return None


def _side(lead: str, tail: str) -> tuple[str, str, str] | None:
    """Which side of a figure the words around it mean, and what is left of them. None: they disagree."""
    side = ""
    for op, words in _SIDES.items():
        if found := re.search(rf"(?:{words})了?$", lead):
            side, lead = op, lead[: found.start()]
            break
    if bound := re.match(r"([或及])?以([上下])", tail):
        tail = tail[bound.end() :]
        said = ("≤" if bound[1] else "<") if bound[2] == "下" else ("≥" if bound[1] else ">")
        if side and (side in "<≤") != (said in "<≤"):
            return None
        side = said
    return side, lead, tail


def _asked(point: dict, symbol: str) -> Rule | None:
    """A price of the plan's own stock that brings the reader a question. What follows from it is
    theirs to say, or is put in words that no rule here takes for an answer.

    The price has to be named without a doubt: one figure, one side of it, the stock's own quote or
    its close. And alone: a condition beside it that nobody looks at would be left out of what the
    reader is told is being watched.
    """
    said = [
        re.sub(r"\s+", "", point.get(key) or "").replace("：", ":") for key in ("what", "when", "question")
    ]
    if not any(map(_FIGURE.search, said)) or checkpoints.kind(point) not in ("", "close"):
        return None
    text = "。".join(said)
    whole = "。".join([text, *(re.sub(r"\s+", "", o.get("evidence") or "") for o in point["outcomes"])])
    # Outcomes of other events may be named only to say that the question ends with them.
    ends = tuple(
        dict.fromkeys("c" + ref[1:] for m in _ABSENT.finditer(whole) for ref in re.findall(_REF, m[0]))
    )
    text, whole = _ABSENT.sub(" ", text), _ABSENT.sub(" ", whole)
    values = {float((a or b).replace(",", "")) for a, b in _FIGURE.findall(whole)}
    if (
        len(values) != 1
        or not (value := values.pop())
        or _SHAPE.search(whole)
        or re.search(_REF, whole)
        or "后" in re.sub(_AFTER, " ", whole)
    ):
        return None
    names = "|".join(filter(None, (re.escape(symbol), checkpoints.ISSUERS.get(symbol))))
    known = rf"(?<![A-Za-z])(?:{names})(?![A-Za-z])|{checkpoints.CLOCK.pattern}|{_OWN}"
    sides, at_close = set(), False
    for clause in re.split(r"[，。；;？！?!\n]|,(?!\d)", text):
        figures = list(_FIGURE.finditer(clause))
        if not figures:
            if _IF.match(clause):
                return None
            continue
        read = len(figures) == 1 and _side(clause[: figures[0].start()], clause[figures[0].end() :])
        if not read:
            return None
        side, lead, tail = read
        if re.search(r"\w", re.sub(known, " ", lead)) or not _THEN.fullmatch(tail):
            return None
        sides.add(side)
        at_close = at_close or "收盘" in lead
    sides.discard("")
    if not sides or len({side in "<≤" for side in sides}) != 1:
        return None
    op = next((side for side in sides if side in "≤≥"), next(iter(sides)))
    times = {f"{int(m[1]):02}:{m[2]}" for m in checkpoints.CLOCK.finditer(text)}
    if "收盘" in text:
        if (
            not (at_close or _AT_CLOSE.search(text))
            or re.search(r"盘中|触及|随时|实时|即时", text)
            or min(times, default="16:00") < "16:00"
        ):
            return None
        basis, clock = "close", ""
    else:
        if not re.search(rf"{_QUOTED}|成交价|盘中|触及|(?<![A-Za-z])(?:{names})(?![A-Za-z])", text) or (
            times
            and (
                len(times) != 1
                or not "09:30" <= min(times) < "16:00"
                or not re.search(r"美东|ET", text)
                or re.search(r"北京时间|西部|UTC", text)
            )
        ):
            return None
        basis, clock = "touch", next(iter(times), "")
    told = text + "".join(outcome["label"] for outcome in point["outcomes"])
    held = re.search(_BOUGHT, whole) or (EXIT.search(told) and not _ENTRY.search(told))
    return Rule(
        op,
        value,
        basis,
        clock,
        unless=ends,
        next_session=bool(re.search(_NEXT, "\n".join(said))),
        requires="held" if held else "",
        asks=True,
    )


def observation(point: dict, symbol: str) -> Rule | None:
    """Recognise dated price partitions and fill deadlines only with unambiguous evidence.

    A price in the action is never a condition. The guard for a parent decision comes
    from the plan graph. All branches must describe the same instrument, date and minute.
    """
    if not point.get("at"):
        return recurring(point, symbol)
    if (
        any(point.get(k) for k in ("check", "source", "slower"))
        or checkpoints.issuer(point, symbol) != symbol
    ):
        return None
    outcomes = point.get("outcomes", [])
    if len(outcomes) not in (2, 3):
        return None
    try:
        day = datetime.fromisoformat(point["at"])
    except (ValueError, TypeError):
        return None
    rows = [re.sub(r"\s+", "", o.get("evidence") or "").replace("：", ":").rstrip("。") for o in outcomes]
    text = re.sub(r"\s+", "", checkpoints.subject(point)).replace("：", ":")
    date = rf"(?:{day.year}年)?0?{day.month}月0?{day.day}日"
    number = r"(\d{1,6}(?:\.\d{1,4})?)美元"
    if "收盘" in text and "买单" in text and len(rows) == 2:
        pair = re.fullmatch(rf"(?:账户)?成交记录显示[，,]{number}或{number}的买单至少成交了?一笔", rows[0])
        if (
            pair
            and all(f"{x}美元" in text for x in pair.groups())
            and min(map(float, pair.groups())) > 0
            and float(pair[1]) != float(pair[2])
            and re.fullmatch(rf"到{date}收盘[，,]两笔买单都没有成交", rows[1])
        ):
            return Rule(">", 0, "deadline", buy_prices=tuple(map(float, pair.groups())))
        return None
    if re.search(r"收盘|均线|成交量|北京时间|美西|UTC|连续|盘前|盘后|涨幅|跌幅|成交后", text):
        return None
    times = {f"{int(m[1]):02}:{m[2]}" for m in checkpoints.CLOCK.finditer(text + " " + point["at"])}
    if len(times) != 1:
        return None
    clock = next(iter(times))
    if not "09:30" <= clock < "16:00":
        return None
    lead = rf"{date}美东(?:时间)?{clock}{re.escape(symbol)}(?:股价|价格|成交价)"
    high = re.fullmatch(lead + "(?:大于或等于|不低于|≥)" + number, rows[0])
    low = re.fullmatch(lead + "(?:低于|<)" + number, rows[1])
    if not high or not low or not all(f"{n}美元" in text for n in (high[1], low[1])):
        return None
    upper, lower = float(high[1]), float(low[1])
    if len(rows) == 2 and upper == lower > 0:
        return Rule("≥", upper, "minute", clock)
    if len(rows) == 3 and 0 < lower < upper:
        middle = re.fullmatch(lead + "(?:大于或等于|不低于|≥)" + number + "且(?:低于|<)" + number, rows[2])
        if middle and tuple(map(float, middle.groups())) == (lower, upper):
            return Rule("≥", upper, "minute", clock, band=lower)
    return None


def on_price(point: dict, symbol: str) -> bool:
    """Whether a question turns on a price or an indicator, be it in words the rules here read or not.

    A disclosure is looked for whatever price it is put beside. An event on another subject may mention
    a price in passing, so it counts only where the event is named for one.
    """
    if point.get("check") or point.get("slower"):
        return True
    if rule := observation(point, symbol):
        return rule.basis not in ("fill", "deadline")
    kind = checkpoints.kind(point)
    if kind in ("earnings", "filing", "holdings", "court", "news"):
        return False
    text = checkpoints.criteria(point) if kind in ("", "close") else point.get("what") or ""
    return any(
        level and not (_REPORTED.search(clause) and not re.search(r"股价|收盘|现价|成交价", level[0]))
        for clause in re.split(r"[，。；？！\n]|[,.;?!](?=\s|$)", text)
        for level in (_LEVEL.search(re.sub(r"\s+", "", clause)), _LEVEL_EN.search(clause))
    )


def recurring(point: dict, symbol: str) -> Rule | None:
    """Only the active plan's own instrument: a price that answers the question by an unambiguous
    test of its first outcome, or one that brings the question to the reader."""
    if point.get("at") or point.get("review_at") or point.get("source") or point.get("slower"):
        return None
    if checkpoints.issuer(point, symbol) != symbol:
        return None
    if len(point.get("outcomes", [])) not in (2, 3):
        return None
    return _answered(point, symbol) or (None if point.get("check") else _asked(point, symbol))


def _answered(point: dict, symbol: str) -> Rule | None:
    outcomes = point["outcomes"]
    text = re.sub(r"\s+", "", checkpoints.subject(point)).replace("：", ":")

    def intraday(op: str, value: float) -> Rule | None:
        if len(outcomes) != 2 or "收盘" in text or "连续" in text or _EXTRA.search(text):
            return None
        times = {f"{int(m[1]):02}:{m[2]}" for m in checkpoints.CLOCK.finditer(text)}
        if times and (
            len(times) != 1 or not re.search(r"美东|ET", text) or re.search(r"北京时间|西部|UTC", text)
        ):
            return None
        if not times and not re.search(r"盘中|常规交易|正常交易|触及", text):
            return None
        return Rule(op, value, "touch", next(iter(times), ""))

    check = point.get("check")
    if check:
        value = finite(check.get("value"))
        if (
            len(outcomes) == 2
            and check.get("metric") == "price"
            and value
            and value > 0
            and check.get("op") in ("above", "below")
            and not re.search(r"连续|开盘价|前收盘|上一交易日|昨日|且|同时满足|以及|或者", text)
        ):
            op = ">" if check["op"] == "above" else "<"
            return Rule(op, value, "close") if checkpoints.closing(point) else intraday(op, value)
        return None
    first = re.sub(r"\s+", "", outcomes[0].get("evidence") or "")
    if composite := _composite(point, symbol, text):
        return composite
    if zone := _zone(point, symbol):
        return zone
    # A gap over a normal-session line is a touch. A question about the exact open is separate.
    first = first.replace("，包括直接开在该价上方", "")
    if not first or _EXTRA.search(text + first):
        return None
    matches = list(_PRICE.finditer(first))
    if len(matches) != 1 or re.search(
        r"且|并且|并满足|同时满足|以及|或者|除非|[a-z]\d+\.[a-z]", re.split("；|。", first)[0]
    ):
        return None
    level = matches[0]
    value = float(level["value"])
    if value <= 0 or level["value"] not in text:
        return None
    op = _OPS.get(level["op"], level["op"])
    if "收盘" in level["term"]:
        if not checkpoints.closing(point):
            return None
        pair = bool(re.search(r"连续(?:两|2|二)个?交易日", text))
        if "连续" in text and not pair:
            return None
        band = None
        if len(outcomes) == 3:
            # Two ordered exit thresholds, followed by an outcome which just keeps watching.
            second = re.sub(r"\s+", "", outcomes[1].get("evidence") or "")
            upper = re.search(r"收盘价?高于(\d+(?:\.\d+)?)美元且低于(\d+(?:\.\d+)?)美元[。.]?$", second)
            if not upper or op != "≤" or pair or float(upper[1]) != value or float(upper[2]) <= value:
                return None
            band = float(upper[2])
        if pair:
            # Recover only when the second test describes the exact complement. A different
            # threshold, or an additional condition, needs more than this pair of observations.
            recovery = re.sub(r"\s+", "", outcomes[1].get("evidence") or "")
            next_day = re.split(r"次日|下一交易日", recovery)
            opposite = {
                "<": ("大于或等于", "不低于", "≥", "回到"),
                "≤": ("高于", ">"),
                ">": ("小于或等于", "不高于", "≤"),
                "≥": ("低于", "<"),
            }[op]
            if len(next_day) != 2 or not (
                rebound := re.fullmatch(
                    r"(?:正式)?收盘价?(?:重新)?("
                    + "|".join(opposite)
                    + r")(\d+(?:\.\d+)?)(?:美元)?(及以上)?[。.]?",
                    next_day[-1],
                )
            ):
                return None
            if float(rebound[2]) != value or bool(rebound[3]) != (rebound[1] == "回到"):
                return None
        return Rule(op, value, "close", pair=pair, band=band)
    return intraday(op, value)
