"""The shapes the model must fill in. One definition drives validation and the JSON schema.

Field descriptions are written for the model: they are part of the prompt, and like it in English. Which
language the text in a field is written in is said after the prompt (``prompts.language_note``).
"""

from __future__ import annotations

import copy
import functools
import json
import re
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    Field,
    create_model,
    model_serializer,
    model_validator,
)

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
    id: int = Field(description="The id of the story in the input, returned unchanged")
    relevant: bool = Field(
        description="Whether the story is really about this company, or will materially affect it"
    )
    importance: Score = Field(
        description="How much it matters to the share price and the company's value, 0-100"
    )
    sentiment: Signed = Field(
        description="The directional effect on the share price, from -100 (major bad news) to 100 (major "
        "good news)"
    )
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
        description="A new event / a new development in a known event / old news or opinion retold"
    )
    promotional: bool = Field(description="Whether the wording is promotional")
    # Asked for as ``summary`` and kept under the name of its column: it is in the reader's language.
    summary_zh: str = Field(
        validation_alias=AliasChoices("summary", "summary_zh"),
        description="One sentence of at most 25 words (40 characters in Chinese) that states directly what "
        "happened",
    )


class TriageBatch(BaseModel):
    items: list[TriageVerdict]


class Event(BaseModel):
    what: str = Field(
        description="One or two sentences that say clearly what triggered this analysis; when there is no "
        "particular event, say that it is a routine review or an unusual price move"
    )
    new_information: bool = Field(
        description="Whether it contains new information the market did not know before"
    )
    priced_in: Literal["not_yet", "partly", "mostly", "unclear"] = Field(
        description="Whether the share price already reflects it"
    )


class ShortTerm(BaseModel):
    bias: Literal["up", "down", "sideways", "volatile"] = Field(
        description="The directional leaning over the next several trading days"
    )
    range_pct: float = Field(
        description="The reasonable size of a one-way move within the window (a percentage, positive), "
        "based on the implied volatility of options and on historical volatility"
    )
    window_days: int = Field(description="How many trading days the judgment above covers, usually 3-10")
    reasoning: str = Field(description="The grounds, in two or three sentences")


# The three scenarios as a model is asked for them, and as they are kept: every analysis on file, the pages
# and the public archive know them by their Chinese names.
SCENARIOS = {"bull": "乐观", "base": "基准", "bear": "悲观"}


def _scenario(name: Any) -> Any:
    return SCENARIOS.get(name, name) if isinstance(name, str) else name


class Scenario(BaseModel):
    name: Annotated[
        Literal["乐观", "基准", "悲观"],
        BeforeValidator(_scenario, json_schema_input_type=Literal["bull", "base", "bear"]),
    ]
    probability: Score = Field(
        description="How likely it is (a percentage); the three scenarios add up to 100"
    )
    price_low: float = Field(description="Lower end of the price range in this scenario")
    price_high: float = Field(description="Upper end of the price range in this scenario")
    horizon_days: int = Field(
        description="The span of time the scenario covers (calendar days), usually 30-90"
    )
    narrative: str = Field(description="One or two sentences describing how this scenario comes about")
    trigger: str = Field(description="What signal would show that things are heading for this scenario")


class LongTerm(BaseModel):
    potential: Score = Field(
        description="The company's growth potential over the next two or three years, 0-100"
    )
    thesis: str = Field(
        description="The long-term case in two or three sentences: why this company is worth holding for "
        "the long term, or why it is not"
    )
    drivers: list[str] = Field(
        description="2-4 drivers of long-term growth, each of at most 12 words (20 characters in Chinese)"
    )
    risks: list[str] = Field(
        description="2-4 long-term risks, each of at most 12 words (20 characters in Chinese)"
    )
    valuation_view: str = Field(
        description="One sentence on whether the present valuation is dear or cheap against the "
        "fundamentals; when the data is not enough, say so directly"
    )


class Manipulation(BaseModel):
    risk: Score = Field(
        description="How likely it is that this story is being used to manipulate the share price, 0-100"
    )
    verdict: str = Field(
        description="The conclusion in one or two sentences: how far the story can be believed, and who "
        "might gain from it"
    )
    red_flags: list[str] = Field(
        description="0-4 suspicious points, each of at most 15 words (25 characters in Chinese); an empty "
        "list when there is none"
    )
    confirm_by: str = Field(description="What evidence, if it appeared, would confirm or refute this story")


class IfWrong(BaseModel):
    holdable: Literal["yes", "conditional", "no"] = Field(
        description="Whether the shares, if they fall after being bought, are fit to be held for the long "
        "term to wait for a recovery"
    )
    reasoning: str = Field(
        description="Two or three sentences: on the fundamentals and the past drawdowns, why it can or "
        "cannot be held through a fall"
    )
    worst_case: str = Field(
        description="The worst case in one sentence: how far it could fall, and how long it might not come "
        "back"
    )
    exit_condition: str = Field(description="Under what conditions it becomes necessary to exit")


class Action(BaseModel):
    holders: str = Field(
        description="Concrete advice for those who already hold the stock, one or two sentences"
    )
    non_holders: str = Field(description="Concrete advice for those who do not hold it, one or two sentences")
    entry_low: float | None = Field(
        description="Lower end of the price range worth buying in tranches; null when not sure"
    )
    entry_high: float | None = Field(
        description="Upper end of the price range worth buying in tranches; null when not sure"
    )
    invalidation_price: float | None = Field(
        description="The level at which price alone is enough to stop out all the unprotected holdings. "
        "Put null when only a particular lot is to be sold, or when a person's decision or "
        "another condition is needed"
    )


# How a step or an event says which outcome it hangs on: "e1.a" is outcome a of event e1. The lists
# of them are asked for like every other field (``strict_schema``), but one that is left out can only
# mean what an empty one says - "hangs on nothing" - and is read so, not sent back to be written again.
CONDITION = "ids of event outcomes, each written “event id.outcome key”, for example e1.a"


class Tranche(BaseModel):
    price: float | None = Field(
        description="The limit price for buying this tranche: a specific price, not a range; null only for "
        "“buy at the market price of the moment when a certain outcome comes”"
    )
    weight_pct: Score = Field(
        description="This tranche as a percentage of the planned position; the tranches in force now add "
        "up to 100"
    )
    why: str = Field(
        description="Why this price, in one sentence, for example which support, moving average, gap or "
        "valuation level it corresponds to"
    )
    after: list[str] = Field(
        default_factory=list,
        description=f"The outcomes from which this tranche takes effect: {CONDITION}. Any one of those "
        "listed is enough. An empty list when the order can be placed now",
    )
    until: list[str] = Field(
        default_factory=list,
        description=f"The outcomes that withdraw this tranche: {CONDITION}. An empty list when no outcome "
        "withdraws it",
    )


class Exit(BaseModel):
    kind: Literal["stop", "target", "sell", "review_up", "review_down"] = Field(
        description="stop: a stop for the whole position / target: take profits / sell: sell when an event "
        "happens (fill in after). When reaching the price only calls for a check, or a split "
        "has to be approved, put review_up (≥) or review_down (≤), which authorize no order"
    )
    price: float | None = Field(
        description="The specific price at which a stop or a target sells, or at which a review line "
        "starts a check; null when kind is sell"
    )
    sell_pct: Score = Field(
        description="The percentage to sell of what is held at that time. Of the review levels, only a "
        "review_up touched during the session may carry a suggested percentage for a split; "
        "put 0 when it only watches, goes by the close, is a review_down, or when it is "
        "unclear what the percentage is of"
    )
    basis: Literal["touch", "close"] = Field(
        description="touch: touched during the session / close: the official close. A review line only "
        "triggers a check, and cannot be confirmed in advance or placed as an order ahead of "
        "time. When kind is sell there is no price to wait for: put touch"
    )
    why: str = Field(
        description="The grounds for the level or the sale; for a review line, state the facts to check, "
        "what the split is a percentage of, and its constraints"
    )
    after: list[str] = Field(
        default_factory=list,
        description=f"The outcomes from which it takes effect: {CONDITION}. An empty list when it is in "
        "force from now on. To use another stop after a certain outcome, write one more stop "
        "and put that outcome here",
    )
    until: list[str] = Field(
        default_factory=list,
        description=f"The outcomes that withdraw this step: {CONDITION}. An empty list when nothing "
        "withdraws it",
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
    period: str | None = Field(
        None,
        description="The actual end date of the fiscal quarter or year the report covers, YYYY-MM-DD; it "
        "must have reliable grounds",
    )
    due: str | None = Field(
        None,
        description="The filing deadline, YYYY-MM-DD, with grounds in a primary source; leave it out when "
        "unknown",
    )

    @model_serializer(mode="wrap")
    def as_written(self, handler):
        fields = handler(self)
        if not self.discovery:
            fields.pop("discovery", None)
        return fields


class Outcome(BaseModel):
    evidence: str = Field(
        "",
        description="What the primary source must disclose explicitly for this outcome to count; do not "
        "take silence as a denial",
    )
    key: Literal["a", "b", "c"] = Field(
        description="a, b and c, in order; an event carried over from "
        "previous_plan keeps its own keys and their order"
    )
    label: str = Field(
        description="The name of this outcome, of at most 7 words (12 characters in Chinese), which the "
        "reader understands at a glance, for example “Officials confirm the violation”, “No "
        "conclusion” or “Guidance raised”"
    )
    probability: Score = Field(
        description="How likely you think it is to come (a percentage); the outcomes of one event add up "
        "to 100"
    )
    price_low: float | None = Field(
        description="The lower end of the range in which you expect the share price roughly to lie within "
        "a week after this outcome; the dashboard uses it with the probability to work out the "
        "gain or loss with and without protection. Put null when this event has no clear "
        "bearing on the short-term price and no estimate can be made"
    )
    price_high: float | None = Field(
        description="The upper end of the same range; null when the lower end is null"
    )
    then: str = Field(
        description="What the reader does after this outcome, in one sentence that agrees with the steps "
        "conditional on it; when nothing has to change, write “carry on as planned”"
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
        description="When one formal periodic report can settle it and both dates have grounds, write "
        "10-Q|end of the fiscal period|filing deadline (10-K for an annual report; dates "
        "YYYY-MM-DD). Write 8-K for a current report, SEC-LR for an SEC civil litigation "
        "release, 8-K+SEC-LR when either can prove it, and otherwise null. After the source, "
        "or after none, you may add ~monitoring methods|seconds between ordinary "
        "searches|public search terms in English.",
    )
    id: str = Field(description="The id within this plan: e1, e2, ...")
    at: str | None = Field(
        description="For an ordinary event write US Eastern time, YYYY-MM-DD or YYYY-MM-DD HH:MM. When a "
        "disclosure has to be checked, write time of publication|time of review|US ticker of "
        "the disclosing company|fiscal quarter, for example 2031-01-06 16:00|2031-01-07 "
        "15:30|EXM|2031Q1. When the disclosure is another company's, name the one that "
        "actually makes it. Set the review for when the material the outcomes need is "
        "complete; the reader's hours limit only when they can approve or act. previous_plan "
        "gives the four parts apart, as at, review_at, issuer and fiscal_period: join them "
        "again when the event is carried over. Leave unknown parts empty, and put null when "
        "all are unknown"
    )
    when: str = Field(
        description="One sentence that states when the material is published and when it is actually "
        "reviewed, and the grounds when at is null, for example “before the open on the first "
        "trading day after the company files its 8-K”"
    )
    what: str = Field(
        description="What this event is, for example an earnings release, an FOMC rate decision, a lock-up "
        "expiry or the publication of merger terms, in at most 12 words (20 characters in "
        "Chinese). Write only things that happen in the outside world; do not write something "
        "the reader has to do or verify, or something that exists only once options are used, "
        "such as option expiry or exercise"
    )
    question: str = Field(
        description="The question to be answered when the time comes, in one sentence; its answer must "
        "match one of the outcomes below"
    )
    outcomes: list[Outcome] = Field(
        description="The 2-3 outcomes this event may have, in the order in which they are checked when the "
        "time comes: those that sell or withdraw buys come first, and those that add come "
        "last. They are looked at from the first one on, and the first whose evidence is "
        "established counts"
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
        description="When there are exactly two outcomes and one indicator can settle them directly, give "
        "the indicator: price: the current price / gain_pct: the unrealized gain or loss on "
        "the reader's holding, in percent / day_change_pct: the day's change, in percent / "
        "rsi: RSI(14) / volume_ratio: the day's volume as a multiple of its average over the "
        "last 20 days / vs_ma50_pct: how far the price is from its 50-day moving average, in "
        "percent / excess_1m_pct: the return over the last month in excess of the S&P 500, in "
        "percent / sector_vs_ma50_pct: how far the sector ETF is from its 50-day moving "
        "average, in percent / peers_above_ma50_pct: the percentage of the peers the reader "
        "named that stand above their 50-day moving average (do not use it when the material "
        "has no market.peers). The last four only remind the reader, and cannot authorize an "
        "order in advance. Put none when it takes reading the news or an overall judgment, or "
        "when there are three outcomes"
    )
    op: Literal["above", "below"] = Field(
        description="Whether the first outcome, a, is the one that has come when the indicator is above or "
        "when it is below the threshold; otherwise, a reading equal to the threshold included, "
        "it is b"
    )
    value: float = Field(description="The threshold; 0 when metric is none")
    after: list[str] = Field(
        default_factory=list,
        description="When this event needs looking at only after a certain outcome has come, put that "
        f"outcome here: {CONDITION}. An empty list when it is awaited from the start",
    )


class OptionUse(BaseModel):
    protection: Literal["none", "put", "put_spread", "collar"] = Field(
        description="Whether to add protection to the holding before the next event (the holding there is "
        "now, or the one after buying by this plan): none: not needed, or reducing the "
        "position outright is more suitable / put: buy a put / put_spread: a put spread "
        "(cheaper, and protects only down to a certain price) / collar: a collar (buy a put "
        "and sell a call; low in cost, but the rise above the strike goes to someone else). "
        "Put none when there is no holding and the plan does not buy"
    )
    expiry: str = Field(
        description="When buying protection: choose one of the expiries listed in "
        "options.overlay.protective_put in the material and copy it as it is (YYYY-MM-DD), the "
        "one that just covers the event you want to guard against; the dashboard gives the "
        "contract by this expiry. An empty string when no protection is bought"
    )
    sell_calls: bool = Field(
        description="Whether to wait for the target price by selling covered calls instead: a premium is "
        "collected first, and if the price is above the strike at expiry the shares are sold "
        "at the strike"
    )
    sell_puts: bool = Field(
        description="Whether to wait for the buying price by selling cash-secured puts instead: a premium "
        "is collected first, and if the price is below the strike at expiry the shares are "
        "bought at the strike"
    )
    buy_calls: bool = Field(
        description="Whether the tranche due to be bought at its price should be calls in place of the "
        "shares: for the same number of shares the most that can be lost is the premium, but "
        "if the move has not come before the options expire, the premium is gone. Use it when "
        "a sharp fall after buying is to be feared, the rise is not to be missed, and the part "
        "of the premium paid for time is not dear"
    )
    stock_replacement: str = Field(
        default="",
        description="A separate judgment on replacing the shares with a long-dated call: put shares when "
        "the shares are the first choice, wait when waiting is, and compare when each has its "
        "advantages. If one long-dated call is the first choice, put the contract of a "
        "candidate, or the exact symbol from full_chain that has the replacement measures. "
        "Leave it empty when there is no comparable data. In why, explain the benefits and the "
        "cost of the first choice and of the alternative, and the conditions under which each "
        "applies. This does not change the near-term buy_calls.",
    )
    replacement_basis: Literal["new_tranche", "existing_shares"] = Field(
        default="new_tranche",
        description="Does the long-dated call stand in for a whole tranche the plan is to buy now, or are "
        "100 shares already held sold and then replaced?",
    )
    why: str = Field(
        description="State the conclusion in the first sentence: which option approach is used this time, "
        "or none at all. Then, in three or four plain sentences, work out for the reader how "
        "it compares with dealing in the shares directly: in which cases which approach is "
        "better, how much each gains or loses, the most that can be lost, how likely those "
        "cases are, and which figure in the material that rests on (market_odds_pct, the "
        "expected move, the level of implied volatility, the probabilities of the event's "
        "outcomes). When no options are used, show with figures in the same way what makes the "
        "shares better. For a long-term replacement, check separately whether the account can "
        "bear a whole contract"
    )


class Plan(BaseModel):
    summary: str = Field(
        description="This plan in one or two sentences: how the position is to be built or left, in how "
        "many steps, and which condition matters most"
    )
    change: str = Field(
        description="Which price levels or steps were changed from previous_plan in the material, and why; "
        "an empty string when there is no earlier version"
    )
    entries: list[Tranche] = Field(
        description="Each tranche of the buying, with its price and percentage, from the highest price to "
        "the lowest: 0-4 tranches in force now, and besides them there may be tranches "
        "conditional on an outcome. An empty list when buying is not advised now or later"
    )
    exits: list[Exit] = Field(
        description="The stops, the targets and the sales conditional on an outcome: at most one stop and "
        "up to three targets in force from now on, and besides them there may be stops, "
        "targets and sales conditional on an outcome"
    )
    options: OptionUse
    events: list[PlanEvent] = Field(
        description="The coming events that would change what to do, 1-6 of them, written one after "
        "another: which outcomes each may have, what to do after each outcome, and what to "
        "wait for next"
    )

    @model_validator(mode="after")
    def _judged_in_order(self) -> Plan:
        # The order an event's outcomes are judged in is the rules' to set (``event_order``).
        protective_first(self.events, self.entries, self.exits)
        return self


class Finding(BaseModel):
    claim: str = Field(
        description="One fact found on the web that affected the judgment, in one sentence that can be "
        "understood on its own"
    )
    source: str = Field(
        description="The name of the source, for example a company announcement, an SEC filing or Reuters; "
        "only the name, since the link goes in url. For a fact taken from the research memo, "
        "copy the name as it stands there"
    )
    url: str = Field(
        description="The link to the source; an empty string when there really is none, and never a "
        "made-up one"
    )
    quote: str = Field(
        "",
        description="One or two consecutive sentences of the original that best support this fact (the "
        "ones that state the key fact, not a date, a headline or a set phrase): copied "
        "exactly, in the language of the original, without translating, rewriting or adding "
        "ellipses, at most 300 characters. An empty string when the original was not read "
        "(only a search summary was seen, or it was behind a paywall); do not fill it in from "
        "memory",
    )


class Memo(BaseModel):
    """What the researcher hands the analyst before a judgment is made."""

    findings: list[Finding] = Field(
        max_length=12,
        description="The facts established, in order of importance to this judgment, at most 12; write "
        "only what was found, and no conjecture",
    )
    unverified: list[str] = Field(
        max_length=4,
        description="What you wanted to check, could not establish, and is enough to affect the judgment, "
        "at most 4 items; an empty list when there is nothing",
    )


class Reading(BaseModel):
    """What the model that read one web page tells the researcher who asked about it."""

    answer: str = Field(
        description="The answer to the question, in plain text: first answer directly, then give the "
        "grounds and the excerpts of the original in quotation marks, and say who published "
        "this page and on what day; when the answer is not on the page, say so directly"
    )


class Bearing(BaseModel):
    """What fresh news means for the plan in force, as the model that weighed it says."""

    effect: Literal["none", "outcome", "rethink"] = Field(
        description="none: does not affect the present plan / outcome: shows the outcome of something the "
        "plan is waiting for / rethink: something has come up that the plan did not foresee "
        "and that is enough to change what to do"
    )
    event: str = Field(
        description="When effect is outcome, the id of that event in the plan (such as c1); otherwise an "
        "empty string"
    )
    outcome: str = Field(
        description="When effect is outcome, the key of the outcome that has come; otherwise an empty string"
    )
    reason: str = Field(description="One or two sentences: what the story says, and why you judge it so")


class BackgroundNote(BaseModel):
    date: str = Field(
        description="The date on which it happened or was disclosed, YYYY-MM-DD; an empty string when it "
        "is not certain"
    )
    kind: Literal["event", "fact", "question", "resolved"] = Field(
        description="event: something that has happened / fact: a fact about the company / question: an "
        "open question / resolved: an earlier question that has been settled"
    )
    text: str = Field(
        description="One sentence that stands on its own and can still be understood later without this "
        "news, at most 50 words (80 characters in Chinese)"
    )


class DraftIssue(BaseModel):
    boundary_event: str | None = Field(
        None,
        description="Put the original id of an event only when changing the evidence of that one event is "
        "enough to solve the problem and every other field should be kept as it is; otherwise "
        "null",
    )
    part: Literal["judgment", "plan", "horizon"]
    problem: str = Field(
        min_length=1,
        description="Point out the sentence in conflict, the particular account restriction or the event "
        "outcomes that can come at the same time, and the part that has to be corrected",
    )


class DraftReview(BaseModel):
    issues: list[DraftIssue] = Field(
        description="Concrete advice that cannot be carried out, or contradictory instructions for one and "
        "the same circumstance. An empty list when there is none."
    )


class Consolidation(BaseModel):
    brief: str = Field(
        description="The revised standing introduction, at most 200 words (500 characters in Chinese)"
    )
    notes: list[BackgroundNote] = Field(
        description="The points after tidying, in order of date from the earliest to the latest"
    )


def _substantive(value: Any) -> str:
    if (
        not isinstance(value, str)
        or value.strip().casefold()
        in {
            "",
            "n/a",
            "none",
            "unknown",
            "not applicable",
            "无",
            "不适用",
            "未知",
            "待定",
            "继续关注",
        }
        or re.fullmatch(
            r"(?:(?:目前|暂时|暂|尚)?(?:没有|无|未有)(?:明确|具体|可观察)?的?(?:失效条件|反证|证据|依据|判断)"
            r"|no (?:clear |specific )?(?:evidence|falsifier|invalidation condition)(?: yet)?)[。.!！]?",
            value.strip(),
            re.I,
        )
    ):
        raise ValueError("Name a specific observable fact or condition")
    return value.strip()


Reason = Annotated[str, BeforeValidator(_substantive), Field(min_length=5, max_length=800)]
PriceLevel = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
Points = Annotated[float, Field(strict=True, ge=-1000, le=1000, allow_inf_nan=False)]


class EventShock(BaseModel):
    """A conditional price range. Never an order, checkpoint verdict or volatility estimate."""

    kind: Literal["deal", "filing", "regulatory", "financing", "other"]
    success: Reason = Field(description="Favourable resolution and evidence needed to establish it")
    delay: Reason = Field(description="What a delay or still inconclusive evidence would mean")
    failure: Reason = Field(
        description="Adverse resolution, its official test and basis for the gap estimate"
    )
    price_low: PriceLevel = Field(description="Low end of the adverse event price range, in dollars")
    price_high: PriceLevel = Field(description="High end of that range, in dollars")

    @model_validator(mode="after")
    def _branches(self) -> EventShock:
        if self.price_low > self.price_high or len({self.success, self.delay, self.failure}) < 3:
            raise ValueError("Give three distinct branches and an ordered adverse price range")
        return self


class Outlook(BaseModel):
    """One five-session forecast, independent of the account, guardrails and trading plan."""

    beat_pct: int = Field(
        strict=True,
        ge=0,
        le=100,
        description="Integer probability (%) of beating SPY over five sessions. 50 abstains on direction",
    )
    low_pp: Points = Field(description="10th percentile of stock minus SPY return in percentage points")
    expected_pp: Points = Field(description="Central estimate of that excess return in percentage points")
    high_pp: Points = Field(description="90th percentile of excess return in percentage points")
    stock_low_pct: Points = Field(description="10th percentile of the stock's five-session return (%)")
    stock_high_pct: Points = Field(description="90th percentile of the stock's five-session return (%)")
    discounted: Reason = Field(
        description="What the price already reflects, and what the market may be missing"
    )
    countercase: Reason = Field(description="Strongest contrary case with evidence that distinguishes it")
    falsifier: Reason = Field(description="Specific observable invalidation test and where to check it")
    review_sessions: int = Field(
        strict=True, ge=1, le=5, description="Revisit by the next 1–5 session closes"
    )
    review_below: PriceLevel | None = Field(description="Price at or below which to review earlier, or null")
    review_above: PriceLevel | None = Field(description="Price at or above which to review earlier, or null")
    shock: EventShock | None = Field(
        description="Required for material binary catalysts, such as a merger or filing delay. Otherwise null"
    )

    @model_validator(mode="after")
    def _ranges(self) -> Outlook:
        if not self.low_pp <= self.expected_pp <= self.high_pp or self.low_pp >= self.high_pp:
            raise ValueError("Give an ordered, nonempty excess interval containing the central estimate")
        if not -100 <= self.stock_low_pct < self.stock_high_pct:
            raise ValueError("Give an ordered, nonempty stock return interval starting at or above -100%")
        if (
            (self.low_pp > 0 and self.beat_pct < 90)
            or (self.high_pp < 0 and self.beat_pct > 10)
            or (self.low_pp < 0 and self.beat_pct > 90)
            or (self.high_pp > 0 and self.beat_pct < 10)
        ):
            raise ValueError("Probability must agree with the 10th and 90th percentiles")
        if self.review_below and self.review_above and self.review_below >= self.review_above:
            raise ValueError("The lower review price must be below the upper review price")
        if len({self.discounted, self.countercase, self.falsifier}) < 3:
            raise ValueError("Give distinct evidence, a countercase and a test")
        return self


class Analysis(BaseModel):
    headline: str = Field(
        description="The conclusion in one sentence of at most 18 words (30 characters in Chinese), so "
        "that a reader who reads nothing else understands what to do"
    )
    stance: Stance = Field(description="The overall advice")
    conviction: Score = Field(
        description="How sure you are of this advice, 0-100; it depends on how clearly the main issue can "
        "be seen"
    )
    importance: Score = Field(description="How far this deserves to interrupt the reader, 0-100")
    horizon: Literal["days", "weeks", "months"] = Field(
        description="The holding period this advice mainly applies to"
    )
    summary: str = Field(
        description="The whole analysis in three to five sentences, conclusion first; give your judgment "
        "directly, and do not hedge every sentence"
    )
    change_from_previous: str = Field(
        description="Whether the view has changed from the last advice, and why; an empty string when "
        "there is no earlier advice"
    )
    event: Event
    short_term: ShortTerm
    scenarios: list[Scenario] = Field(
        description="Exactly three, bull, base and bear, describing the course of the next one to three "
        "months"
    )
    long_term: LongTerm
    outlook: Outlook
    manipulation: Manipulation
    if_wrong: IfWrong
    action: Action
    plan: Plan
    watch: list[str] = Field(
        description="2-4 events or indicators to keep an eye on next, each of at most 15 words (25 "
        "characters in Chinese)"
    )
    caveats: str = Field(
        description="One sentence: the single uncertainty most likely to overturn this conclusion. Do not "
        "list secondary details that were not cleared up"
    )
    research: list[Finding] = Field(
        description="The key facts verified or added by web research, those of the research memo included, "
        "at most 8, in order of importance; an empty list when there was no research to go by"
    )
    background_brief: str = Field(
        description="The updated background introduction: what the company does, how it makes money, the "
        "main thread the market is following now, what is unresolved. Add to and revise "
        "background.brief in the material without losing information that still holds, in at "
        "most 220 words (600 characters in Chinese)"
    )
    background_notes: list[BackgroundNote] = Field(
        description="The points learned this time that will still affect later judgments, 0-4 of them, and "
        "a point left out is better than one too many; do not repeat what the file already "
        "has, and give an empty list when there is none"
    )


def as_asked(analysis: dict[str, Any]) -> dict[str, Any]:
    """An analysis as a model is shown it: its scenarios under the names they are asked for by."""
    asked = {kept: name for name, kept in SCENARIOS.items()}
    scenarios = [
        scenario | {"name": asked.get(scenario["name"], scenario["name"])}
        for scenario in analysis.get("scenarios") or []
    ]
    return analysis | {"scenarios": scenarios} if scenarios else analysis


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
        (
            "长期价值与备忘",
            ("outlook", "long_term", "watch", "caveats", "background_brief", "background_notes"),
        ),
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
