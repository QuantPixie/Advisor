"""The shapes the model must fill in. One definition drives validation and the JSON schema.

Field descriptions are written for the model: they are part of the prompt.
"""

from __future__ import annotations

import copy
import functools
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, create_model, model_serializer, model_validator

from .event_order import protective_first
from .util import clamp

STANCES: dict[str, str] = {
    "buy": "买入",
    "accumulate": "逢低分批",
    "hold": "持有",
    "watch": "观望",
    "reduce": "减仓",
    "avoid": "回避",
}
BULLISHNESS: dict[str, int] = {"buy": 2, "accumulate": 1, "hold": 0, "watch": 0, "reduce": -1, "avoid": -2}
EVENT_TYPES: dict[str, str] = {
    "earnings": "财报",
    "guidance": "业绩指引",
    "mna": "并购",
    "product": "产品",
    "contract": "合同订单",
    "regulatory": "监管",
    "legal": "诉讼",
    "management": "管理层",
    "financing": "融资",
    "analyst": "分析师",
    "macro": "宏观",
    "market_move": "行情异动",
    "opinion": "观点",
    "filing": "披露文件",
    "ownership": "股权",
    "other": "其他",
}

# Keywords the strictest structured-output implementations reject; ranges live in descriptions instead.
UNSUPPORTED_KEYWORDS = frozenset(
    {
        "title",
        "default",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
        "format",
    }
)


def _bounded(low: int, high: int) -> Any:
    def coerce(value: Any) -> int:
        return round(clamp(float(value), low, high))

    return BeforeValidator(coerce)


Score = Annotated[int, _bounded(0, 100)]
Signed = Annotated[int, _bounded(-100, 100)]
Stance = Literal["buy", "accumulate", "hold", "watch", "reduce", "avoid"]


class TriageVerdict(BaseModel):
    id: int = Field(description="输入中的新闻 id，原样返回")
    relevant: bool = Field(description="是否真的在讲这家公司，或会实质影响它")
    importance: Score = Field(description="对股价与公司价值的重要程度，0-100")
    sentiment: Signed = Field(description="对股价的方向性影响，-100(重大利空) 到 100(重大利好)")
    event_type: Literal[
        "earnings",
        "guidance",
        "mna",
        "product",
        "contract",
        "regulatory",
        "legal",
        "management",
        "financing",
        "analyst",
        "macro",
        "market_move",
        "opinion",
        "other",
    ]
    novelty: Literal["new", "follow_up", "rehash"] = Field(
        description="新事件 / 已知事件的进展 / 旧闻或观点重述"
    )
    promotional: bool = Field(description="措辞是否带有推广色彩")
    summary_zh: str = Field(description="一句不超过 40 字的中文，直接陈述发生了什么")


class TriageBatch(BaseModel):
    items: list[TriageVerdict]


class Event(BaseModel):
    what: str = Field(description="用一两句话说清触发这次分析的事情；没有具体事件时说明是例行复评或行情异动")
    new_information: bool = Field(description="是否包含市场此前不知道的新信息")
    priced_in: Literal["not_yet", "partly", "mostly", "unclear"] = Field(description="股价是否已经反映这件事")


class ShortTerm(BaseModel):
    bias: Literal["up", "down", "sideways", "volatile"] = Field(description="未来几个交易日的方向倾向")
    range_pct: float = Field(
        description="窗口期内合理的单向波动幅度（百分比，正数），依据期权隐含波动与历史波动"
    )
    window_days: int = Field(description="上述判断覆盖的交易日数，通常 3-10")
    reasoning: str = Field(description="两三句话说明依据")


class Scenario(BaseModel):
    name: Literal["乐观", "基准", "悲观"]
    probability: Score = Field(description="发生概率（百分数），三种情景合计 100")
    price_low: float = Field(description="该情景下的价格区间下沿")
    price_high: float = Field(description="该情景下的价格区间上沿")
    horizon_days: int = Field(description="情景对应的时间跨度（自然日），通常 30-90")
    narrative: str = Field(description="一两句话描述这种情景怎么发生")
    trigger: str = Field(description="什么信号出现说明正在走向这种情景")


class LongTerm(BaseModel):
    potential: Score = Field(description="公司未来两三年的成长潜力，0-100")
    thesis: str = Field(description="两三句话的长期逻辑：这家公司凭什么值得长期持有，或为什么不值得")
    drivers: list[str] = Field(description="2-4 个长期增长驱动，每条不超过 20 字")
    risks: list[str] = Field(description="2-4 个长期风险，每条不超过 20 字")
    valuation_view: str = Field(description="一句话评价当前估值相对基本面是贵还是便宜，数据不足就直说")


class Manipulation(BaseModel):
    risk: Score = Field(description="这条消息被用来操纵股价的可能性，0-100")
    verdict: str = Field(description="一两句话的结论：消息可信到什么程度、谁可能从中获益")
    red_flags: list[str] = Field(description="0-4 个可疑之处，每条不超过 25 字；没有就给空列表")
    confirm_by: str = Field(description="出现什么证据可以确认或推翻这条消息")


class IfWrong(BaseModel):
    holdable: Literal["yes", "conditional", "no"] = Field(
        description="买入后若下跌，是否适合长期持有等待回升"
    )
    reasoning: str = Field(description="两三句话：凭基本面与历史回撤，为什么拿得住或拿不住")
    worst_case: str = Field(description="一句话描述最坏情况：可能跌多少、多久回不来")
    exit_condition: str = Field(description="出现什么情况必须认错离场")


class Action(BaseModel):
    holders: str = Field(description="给已持有者的具体建议，一两句话")
    non_holders: str = Field(description="给未持有者的具体建议，一两句话")
    entry_low: float | None = Field(description="值得分批买入的价格区间下沿；没有把握填 null")
    entry_high: float | None = Field(description="值得分批买入的价格区间上沿；没有把握填 null")
    invalidation_price: float | None = Field(
        description="仅凭价格即可止损全部未受保护持仓的失效位。仅退出某批、需人工或其他条件时填 null"
    )


# How a step or an event says which outcome it hangs on: "e1.a" is outcome a of event e1. The lists
# of them are asked for like every other field (``strict_schema``), but one that is left out can only
# mean what an empty one says - "hangs on nothing" - and is read so, not sent back to be written again.
CONDITION = "事件结果的编号，写成“事件编号.结果”，例如 e1.a"


class Tranche(BaseModel):
    price: float | None = Field(
        description="这一批的买入限价，写具体价位，不要写区间；只有“某个结果出现时按当时的市价买入”才填 null"
    )
    weight_pct: Score = Field(description="这一批占计划仓位的百分比；现在就生效的各批合计 100")
    why: str = Field(description="为什么是这个价位，一句话，例如对应哪条支撑、均线、缺口或估值水平")
    after: list[str] = Field(
        default_factory=list,
        description=f"这一批从哪个结果出现起才生效：{CONDITION}，列出的任何一个出现就生效；"
        "现在就可以挂单的填空列表",
    )
    until: list[str] = Field(
        default_factory=list,
        description=f"哪个结果出现就撤掉这一批：{CONDITION}；不会因为某个结果而撤掉的填空列表",
    )


class Exit(BaseModel):
    kind: Literal["stop", "target", "sell", "review_up", "review_down"] = Field(
        description="stop 全仓止损 / target 止盈 / sell 事件发生时卖出（填 after）。"
        "只需到价查证或分仓需批准时填 review_up（≥）或 review_down（≤），不授权订单"
    )
    price: float | None = Field(description="触发卖出的具体价位；kind 为 sell 时填 null")
    sell_pct: Score = Field(
        description="卖出届时持仓的百分比。复核价位只有 review_up 盘中触及才可填分仓建议比例，"
        "纯观察、收盘、review_down 或分母不明填 0"
    )
    basis: Literal["touch", "close"] = Field(
        description="touch 盘中触及 / close 正式收盘。复核线只触发查证，不能预授权或提前挂单。"
        "kind 为 sell 时没有价位可等，填 touch"
    )
    why: str = Field(description="说明价位或卖出依据，复核线写明要查的事实、分仓口径与约束")
    after: list[str] = Field(
        default_factory=list,
        description=f"从哪个结果出现起才生效：{CONDITION}；从现在起就有效的填空列表。"
        "某个结果出现后要换一个止损位，就再写一项 stop 并在这里填那个结果",
    )
    until: list[str] = Field(
        default_factory=list,
        description=f"哪个结果出现就撤掉这一步：{CONDITION}；不会被撤掉的填空列表",
    )

    @model_validator(mode="before")
    @classmethod
    def _left_out_where_it_says_nothing(cls, given: Any) -> Any:
        """Two things an exit may leave out, because the rules read them one way whatever it says.

        A sale the moment an outcome arrives has no price to be touched or closed under: its basis
        says nothing. A stop sells all that is held, whatever share it names (``plan.normalise``
        keeps none for it). Left out, each is read as what the rules would make of it anyway. A stop
        or a target without a basis, or a target without its share, is still asked for again: there
        the field decides when the step is due and how much it sells.
        """
        if not isinstance(given, dict):
            return given
        if given.get("kind") == "sell" and "basis" not in given:
            given = {**given, "basis": "touch"}
        if given.get("kind") == "stop" and "sell_pct" not in given:
            given = {**given, "sell_pct": 100}
        return given


class EventSource(BaseModel):
    discovery: str = ""  # optional discovery recipe on the existing scalar wire
    kind: Literal["none", "sec_filing", "sec_event"] = "none"
    form: Literal["10-Q", "10-K", "8-K", "SEC-LR", "8-K+SEC-LR"] | None = None
    period: str | None = Field(None, description="财报所属财季/年度的实际结束日期 YYYY-MM-DD，必须有可靠依据")
    due: str | None = Field(None, description="有一手依据的申报截止日 YYYY-MM-DD；未知不填")

    @model_serializer(mode="wrap")
    def as_written(self, handler):
        fields = handler(self)
        if not self.discovery:
            fields.pop("discovery", None)
        return fields


class Outcome(BaseModel):
    evidence: str = Field("", description="一手原文中必须明确披露什么才算这个走向；不把没提及当作否认")
    key: Literal["a", "b", "c"] = Field(description="按顺序填 a、b、c")
    label: str = Field(
        description="这个结果的名字，不超过 12 个字，读者一眼能看懂，例如“官方确认违规”“没有结论”“指引上调”"
    )
    probability: Score = Field(description="你估计它出现的可能性（百分数）；同一件事的各个结果合计 100")
    price_low: float | None = Field(
        description="这个结果出现后的一周内，你估计股价大致落在的区间的下沿；看板用它和概率来算加不加保护各是"
        "多少盈亏。这件事和短期股价没有明确关系、估不出来就填 null"
    )
    price_high: float | None = Field(description="同一个区间的上沿；下沿填 null 时这里也填 null")
    then: str = Field(
        description="这个结果出现后读者怎么做，一句话，要和以它为条件的步骤一致；不需要动就写“按原计划继续”"
    )


def _event_source(value: Any) -> Any:
    # The stored/API shape is an object. One compact scalar on the model wire leaves the full
    # plan inside the measured structured-output limit without removing any existing plan field.
    if isinstance(value, str):
        if "~" in value:
            basis, hint = value.split("~", 1)
            original = _event_source(basis)
            if original is None or isinstance(original, dict):
                return {**(original or {"kind": "none"}), "discovery": hint[:320]}
            return original
        if value.strip() in ("", "none"):
            return None
        fields = value.strip().split("|")
        if len(fields) == 1 and fields[0] in ("8-K", "SEC-LR", "8-K+SEC-LR"):
            return {"kind": "sec_event", "form": fields[0]}
        if len(fields) == 3:
            return {"kind": "sec_filing", "form": fields[0], "period": fields[1], "due": fields[2]}
    return value


class PlanEvent(BaseModel):
    source: Annotated[
        EventSource | None, BeforeValidator(_event_source, json_schema_input_type=str | None)
    ] = Field(
        None,
        description="若一份正式财报可判定且两日期有依据，写 10-Q|财期结束日|截止日（年报用10-K；日期"
        "YYYY-MM-DD）。临时报告写 8-K，SEC 民事诉讼公告写 SEC-LR，任一可证明写 8-K+SEC-LR，"
        "否则 null。可在来源或 none 后附 ~监测方式|普通检索间隔秒|公开检索词。",
    )
    id: str = Field(description="本计划内的编号：e1、e2……")
    at: str | None = Field(
        description="普通事件写美东 YYYY-MM-DD 或 YYYY-MM-DD HH:MM。需要核对披露时用"
        "发布时间|复核时间|披露公司美股代码|财季，例如 2031-01-06 16:00|2031-01-07 15:30|EXM|2031Q1。"
        "跨公司要写实际披露方。复核须等相关材料到齐，遵守看盘时间。未知项留空，全未知填 null"
    )
    when: str = Field(
        description="用一句话写清材料发布时间和实际复核时间，at 为 null 时写明依据，"
        "例如“公司发布 8-K 公告后的第一个交易日开盘前”"
    )
    what: str = Field(
        description="这件事是什么，例如财报发布、议息会议、解禁日、合并条款公布，不超过 20 字；"
        "只写外界会发生的事，不写要读者去办或去核实的事，也不写期权到期、行权这类用了期权才有的事"
    )
    question: str = Field(description="到时要回答的那个问题，一句话，答案必须能对上下面的某一个结果")
    outcomes: list[Outcome] = Field(
        description="这件事可能出现的 2-3 个结果，按到时核对的顺序排：会卖出或撤掉买单的在前，会加仓的在后。"
        "到时从第一个看起，第一个证据确立的结果算数"
    )
    metric: Literal[
        "none",
        "price",
        "gain_pct",
        "day_change_pct",
        "rsi",
        "volume_ratio",
        "vs_ma50_pct",
        "excess_1m_pct",
        "sector_vs_ma50_pct",
        "peers_above_ma50_pct",
    ] = Field(
        description="恰好两个结果、并且能用一个指标直接判定时，写出指标：price 现价 / "
        "gain_pct 读者持仓的浮动盈亏百分比 / "
        "day_change_pct 当日涨跌幅 / rsi RSI(14) / volume_ratio 当日成交量相对近 20 日均量的倍数 / "
        "vs_ma50_pct 现价相对 50 日均线的偏离百分比 / excess_1m_pct 近一个月相对标普 500 的超额百分比 / "
        "sector_vs_ma50_pct 行业 ETF 相对其 50 日均线的偏离百分比 / "
        "peers_above_ma50_pct 读者指定的同行里站上 50 日均线的百分比（材料里没有 market.peers 时不要用）；"
        "后四个只用来提醒读者，不能预授权订单。要靠读新闻或综合判断的、或者有三个结果的，填 none"
    )
    op: Literal["above", "below"] = Field(
        description="指标高于(above)还是低于(below)阈值时，出现的是第一个结果 a；否则是 b"
    )
    value: float = Field(description="阈值；metric 为 none 时填 0")
    after: list[str] = Field(
        default_factory=list,
        description=f"这件事只有在某个结果出现之后才需要看时，填那个结果：{CONDITION}；一开始就要等的填空列表",
    )


class OptionUse(BaseModel):
    protection: Literal["none", "put", "put_spread", "collar"] = Field(
        description="要不要在下一件事之前给持仓加保护（已有的持仓，或者按这份计划买入之后的）："
        "none 不需要，或者直接减仓更合适 / "
        "put 买入看跌期权 / put_spread 看跌价差（便宜些，只保护到某个价位为止）/ "
        "collar 领口（买看跌、卖看涨，成本低，但涨过行权价的部分让给别人）。没有持仓、计划也不买入时填 none"
    )
    expiry: str = Field(
        description="买保护时：从材料 options.overlay.protective_put 列出的几档到期日里选一档，原样填写"
        "（YYYY-MM-DD），选刚好盖过你要防的那件事的那一档；看板按这个到期日给合约。不买保护填空字符串"
    )
    sell_calls: bool = Field(
        description="止盈的价位要不要改用“卖出备兑看涨期权”来等：先收一笔权利金，到期时高于行权价就按行权价卖出"
    )
    sell_puts: bool = Field(
        description="买入的价位要不要改用“卖出现金担保看跌期权”来等：先收一笔权利金，到期时低于行权价就按行权价买入"
    )
    buy_calls: bool = Field(
        description="到价该买入的那一批，要不要改用“买入看涨期权”来代替买入正股：股数不变，最多亏掉权利金，"
        "但期权到期前行情没有来，权利金就没了。怕买入后大跌、又不想错过上涨，而权利金里为时间付的部分不贵时用"
    )
    stock_replacement: str = Field(
        default="",
        description="长期看涨替代正股的独立研判：首选正股填 shares，等待填 wait，各有优势填 compare；"
        "若首选一张长期看涨，填候选的 contract，或 full_chain 中有 replacement 指标的 symbol 原值。"
        "缺少可比数据填空。why 里说明首选和备选各自的好处、代价及适用条件；不改变短期看涨 buy_calls。",
    )
    replacement_basis: Literal["new_tranche", "existing_shares"] = Field(
        default="new_tranche", description="长期看涨是代替计划现在要买的一整批，还是卖掉已有的100股再替代？"
    )
    why: str = Field(
        description="第一句先说结论：这次用哪种期权做法，或者都不用。再用三四句平实的话，把它和直接操作正股的账"
        "算给读者看：在哪几种情况下哪种做法更好、各赚多少亏多少、最多亏多少，这些情况各有多大可能、依据是"
        "材料里的哪个数字（market_odds_pct、预期波动、隐含波动水平、事件结果的概率）。不用期权时同样用数字"
        "说明正股的做法好在哪里；长期替代须单独检查账户能否承担整张合约"
    )


class Plan(BaseModel):
    summary: str = Field(description="一句话说清这份计划：打算怎么建仓或退出、分几步、最看重哪个条件")
    change: str = Field(
        description="和材料里 previous_plan 相比改了哪些价位或步骤、为什么；没有上一版就写“首版计划”"
    )
    entries: list[Tranche] = Field(
        description="分批买入的每一批，写明价位和比例，按价位从高到低；现在就生效的 0-4 批，"
        "另外可以有以某个结果为条件的批次。现在和将来都不建议买入就给空列表"
    )
    exits: list[Exit] = Field(
        description="止损、止盈和以某个结果为条件的卖出：从现在起有效的止损一项、止盈一到三步，"
        "另外可以有以某个结果为条件的止损、止盈和卖出"
    )
    options: OptionUse
    events: list[PlanEvent] = Field(
        description="接下来会改变做法的事件，1-6 个，一件接一件写下去：每件事有哪几种结果、"
        "每种结果之后怎么做、接下来再等什么"
    )

    @model_validator(mode="after")
    def _judged_in_order(self) -> Plan:
        # The order an event's outcomes are judged in is the rules' to set (``event_order``).
        protective_first(self.events, self.entries, self.exits)
        return self


class Finding(BaseModel):
    claim: str = Field(description="联网查到并影响了判断的一条事实，一句话，能独立看懂")
    source: str = Field(description="出处的名称，例如公司公告、SEC 文件、路透社；只写名称，链接放在 url 里")
    url: str = Field(description="来源链接；确实没有就填空字符串，不要编造")
    quote: str = Field(
        "",
        description="来源原文里最能支持这条事实的一两句连续的话（说出关键事实的那句，不是日期、标题或套话）："
        "原样照抄，保持原文的语言，不翻译、不改写、不加省略号，不超过 300 个字符。没有读到原文"
        "（只看到搜索摘要、被付费墙挡住）就填空字符串，不要凭记忆补写",
    )


class Memo(BaseModel):
    """What the researcher hands the analyst before a judgment is made."""

    findings: list[Finding] = Field(
        max_length=12, description="查证到的事实，按对这次判断的重要性排序，最多 12 条；只写查到的，不写推测"
    )
    unverified: list[str] = Field(
        max_length=4, description="想查而没能查实、且足以影响判断的事，最多 4 条；没有就给空列表"
    )


class Reading(BaseModel):
    """What the model that read one web page tells the researcher who asked about it."""

    answer: str = Field(
        description="对问题的回答，纯文本：先直接回答，再给依据和放在引号里的原文摘录，并交代这个页面是谁在哪天发布的；"
        "页面里没有答案就直说没有"
    )


class Bearing(BaseModel):
    """What fresh news means for the plan in force, as the model that weighed it says."""

    effect: Literal["none", "outcome", "rethink"] = Field(
        description="none 不影响现有计划 / outcome 说明了计划正在等的某件事的结果 / "
        "rethink 出现了计划没有预料到、足以改变做法的新情况"
    )
    event: str = Field(description="effect 为 outcome 时，那件事在计划里的编号（如 c1）；否则填空字符串")
    outcome: str = Field(description="effect 为 outcome 时，出现的那个结果的 key；否则填空字符串")
    reason: str = Field(description="一两句话：消息说了什么、为什么是这个判断")


class BackgroundNote(BaseModel):
    date: str = Field(description="这件事发生或披露的日期 YYYY-MM-DD；不确定就填空字符串")
    kind: Literal["event", "fact", "question", "resolved"] = Field(
        description="event 已发生的事件 / fact 关于公司的事实 / question 悬而未决的问题 / "
        "resolved 此前的疑问有了定论"
    )
    text: str = Field(description="一句独立成立的中文，以后脱离本次新闻也能看懂，不超过 80 字")


class DraftIssue(BaseModel):
    boundary_event: str | None = Field(
        None,
        description="仅当只改一个事件的 evidence 就能解决、其他字段都应原样保留时填该事件原 id；否则 null",
    )
    part: Literal["judgment", "plan", "horizon"]
    problem: str = Field(
        min_length=1, description="指出冲突的原句、具体账户限制或可同时出现的事件结果，以及需要改正的部分"
    )


class DraftReview(BaseModel):
    issues: list[DraftIssue] = Field(description="具体的不可执行建议或同一情形的矛盾指令。没有填空列表。")


class Consolidation(BaseModel):
    brief: str = Field(description="修订后的常设简介，不超过 500 字")
    notes: list[BackgroundNote] = Field(description="整理后的要点，按日期从早到晚排列")


class Analysis(BaseModel):
    headline: str = Field(description="一句话结论，不超过 30 字，读者只看这一句也能明白该做什么")
    stance: Stance = Field(description="总体建议")
    conviction: Score = Field(description="对该建议的把握程度，0-100；取决于主要矛盾看得清不清楚")
    importance: Score = Field(description="这件事值得打扰读者的程度，0-100")
    horizon: Literal["days", "weeks", "months"] = Field(description="该建议主要适用的持有周期")
    summary: str = Field(description="三到五句话的综合分析，结论先行；直接下判断，不要逐句加限定语")
    change_from_previous: str = Field(
        description="与上一次建议相比观点有无变化及原因；没有上一次就写'首次分析'"
    )
    event: Event
    short_term: ShortTerm
    scenarios: list[Scenario] = Field(description="恰好三项：乐观、基准、悲观；描述未来一到三个月的走向")
    long_term: LongTerm
    manipulation: Manipulation
    if_wrong: IfWrong
    action: Action
    plan: Plan
    watch: list[str] = Field(description="2-4 个接下来需要盯的事件或指标，每条不超过 25 字")
    caveats: str = Field(description="一句话：最可能推翻本次结论的那一个不确定因素。不要罗列没查清的次要细节")
    research: list[Finding] = Field(
        description="本次通过联网检索核实或补充的关键事实，最多 8 条，按重要性排序；没有联网就给空列表"
    )
    background_brief: str = Field(
        description="更新后的背景简介：公司做什么、靠什么赚钱、市场当前关注的主线、悬而未决的事。"
        "在材料 background.brief 的基础上增补修订，仍然有效的信息不要丢，不超过 600 字"
    )
    background_notes: list[BackgroundNote] = Field(
        description="这一次新了解到、以后还会影响判断的要点，0-4 条，宁缺毋滥；档案里已有的不要重复，"
        "没有就给空列表"
    )


# An answer written in parts. Where an answer is held to its schema while it is being written
# (Anthropic's structured outputs; Claude Code's answer tool, once it asks for them), the schema is
# compiled first and one past a certain size is refused. The whole analysis is about twice that size,
# so it is written in three parts, each well within it: first the judgment, with the facts looked up
# for it (every later mark like [r2] is a place in that list); then, each written from the judgment
# and neither seeing the other, the plan, and what there is to say for the long run and to remember.
# Measured on the API in December 2026, the same for Haiku and Opus, as a strict tool and as an output
# format: of the judgment's kind 53 properties were taken and 54 refused; of the plan's kind, 45 and
# 46. A field added to a part moves it towards that edge: ``tests/test_core.py`` holds each part to
# what was measured, and says how to measure again.
#
# A part is the fields named, or one field named alone: that part is asked for as the field's own
# shape and put under the field afterwards. Asked for one field holding everything, a model tends to
# hand the whole of it over as its JSON text (four plans in four, when the plan was asked for so).
JUDGMENT = ("research", "headline", "stance", "conviction", "importance", "horizon", "summary")
JUDGMENT += ("change_from_previous", "event", "short_term", "scenarios", "manipulation", "if_wrong", "action")
PARTS: dict[type[BaseModel], tuple[tuple[str, tuple[str, ...] | str], ...]] = {
    Analysis: (
        ("判断", JUDGMENT),
        ("操作计划", "plan"),
        ("长期价值与备忘", ("long_term", "watch", "caveats", "background_brief", "background_notes")),
    ),
}


@functools.cache
def parts(model: type[BaseModel]) -> tuple[tuple[str, type[BaseModel], str], ...]:
    """The parts ``model`` is answered in, in order: a name for each, the model it is answered in, and
    the field its answer goes under (none when its fields are the whole's own). What is answered in
    one piece is its own only part."""
    fields = model.model_fields
    cut: list[tuple[str, type[BaseModel], str]] = []
    for number, (label, names) in enumerate(PARTS.get(model, ()), 1):
        if isinstance(names, str):
            cut.append((label, fields[names].annotation, names))  # type: ignore[arg-type]
            continue
        own = {name: (fields[name].rebuild_annotation(), fields[name]) for name in names}
        cut.append((label, create_model(f"{model.__name__}{number}", **own), ""))  # type: ignore[call-overload]
    return tuple(cut) or (("", model, ""),)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Self-contained JSON schema accepted by strict structured-output modes across vendors."""
    raw = model.model_json_schema()
    definitions = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            resolved = walk(copy.deepcopy(definitions[node["$ref"].rsplit("/", 1)[-1]]))
            return {**resolved, **{key: value for key, value in node.items() if key == "description"}}
        cleaned = {
            key: walk(value)
            for key, value in node.items()
            if key not in UNSUPPORTED_KEYWORDS and key != "properties"
        }
        if "properties" in node:
            cleaned["properties"] = {name: walk(schema) for name, schema in node["properties"].items()}
            cleaned["required"] = list(node["properties"])
            cleaned["additionalProperties"] = False
        return cleaned

    return walk(raw)


def _held(text: str) -> Any:
    """The value a JSON text holds. A closing brace or bracket too many after it belongs to whatever
    the text was written inside of, and is let go; anything else after it and the text is not read."""
    text = text.strip()
    value, end = json.JSONDecoder().raw_decode(text)
    if text[end:].strip("}] \t\r\n"):
        raise ValueError("more than one value")
    return value


def mended(value: Any, schema: dict[str, Any]) -> Any:
    """``value`` with every object or list that arrived as the JSON text of itself put back as what it is.

    A model writing a long tool call now and then hands a nested object over as a string holding its
    JSON. That is a slip of the pen, not of the judgment, and putting it right guesses nothing:
    whatever else is wrong with an answer is left as it is, for validation to refuse.
    """
    wanted = {"object": dict, "array": list}.get(schema.get("type"))
    if wanted and isinstance(value, str):
        unwrapped: Any = value
        for _ in range(2):  # the text of the text of it has been seen too
            try:
                unwrapped = _held(unwrapped)
            except ValueError:
                break
            if not isinstance(unwrapped, str):
                break
        if isinstance(unwrapped, wanted):
            value = unwrapped
    if wanted is dict and isinstance(value, dict):
        known = schema.get("properties", {})
        return {name: mended(item, known[name]) if name in known else item for name, item in value.items()}
    if wanted is list and isinstance(value, list):
        return [mended(item, schema.get("items", {})) for item in value]
    return value
