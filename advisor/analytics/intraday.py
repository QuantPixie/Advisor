"""Intraday research and live planning share this clock, evidence and bounded order envelope.

Minutes are offsets from the *exchange* open. A signal at minute N may read bars 0..N-1.
The fixed delay includes observation, inference and a human decision. No intraday order is
derived from a holding percentage or the long-term advisory.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import statistics
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

VERSION = "intraday-1"
BUFFER = 5  # minutes before the exchange close reserved for order reconciliation
ENTRY_LIFE = 15  # seconds, then request cancellation of the unfilled balance
LATE = 8  # after this, no late entries even if a valid authorisation is on file
PUBLICATION = 32  # allow for the updated minute bar before looking
HUMAN = 15  # at least this long left for review when the plan is first shown
MAX_STEPS = 8
MAX_SIGNALS = 8


INPUT = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Signal(BaseModel):
    """A time window or recurring scan. One leading candidate per observation."""

    model_config = INPUT

    minute: int = Field(30, ge=1, le=380, strict=True)
    until: int = Field(0, ge=0, le=380, strict=True)
    interval: int = Field(5, ge=1, le=390, strict=True)
    lookback: int = Field(30, ge=1, le=380, strict=True)
    rank: Literal["move", "relative", "breakout", "vwap", "turnover", "strength", "news"] = "move"
    direction: Literal["up", "down", "either"] = "up"
    threshold_bp: float = Field(30, ge=0, le=5000)
    min_dollars: float = Field(100000, ge=0, le=1e10)
    confirm: Literal["any", "gap", "fade", "activity", "strong", "bounce"] = "any"
    hold: int | None = Field(None, ge=5, le=60, strict=True)
    stop_bp: int | None = Field(None, ge=5, le=2000, strict=True)
    target_bp: int | None = Field(None, ge=5, le=5000, strict=True)
    require_news: bool = Field(False, strict=True)
    news_pattern: str = Field("", max_length=120)
    symbols: list[str] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def window(self) -> Self:
        if self.lookback > self.minute or (self.until and self.until < self.minute):
            raise ValueError("invalid observation window")
        if self.news_pattern and not all(s.strip() for s in self.news_pattern.split("|")):
            raise ValueError("empty headline filter")
        return self

    def news_ready(self, minute: int, stories: dict[str, list]) -> bool:
        """Skip the entire quote window only when no eligible stock has qualifying news."""
        return not (self.require_news or self.rank == "news" or self.news_pattern) or any(
            (rows := self.headlines(items))
            and (self.rank != "news" or minute == self.minute or rows[0]["age_sec"] < 60 * self.interval)
            for name, items in stories.items()
            if not self.symbols or name in self.symbols
        )

    def headlines(self, rows: list[dict]) -> list[dict]:
        terms = [s.strip().casefold() for s in self.news_pattern.split("|")] if self.news_pattern else []
        matched = []
        for row in rows:
            if not terms or any(term in row["headline"].casefold() for term in terms):
                # Only the excerpt goes to the model. Match the whole observed title first.
                matched.append(row | {"headline": row["headline"][:220]})
                if len(matched) == 3:
                    break
        return matched


class Condition(BaseModel):
    """Bounds on observed quantities. No source code, future bars or trade instructions."""

    model_config = INPUT
    metric: Literal[
        "move_bp",
        "relative_bp",
        "range_bp",
        "vwap_bp",
        "location",
        "dollars",
        "price",
        "minute",
        "news_age_sec",
    ]
    op: Literal["gte", "lte"]
    value: float = Field(strict=True, ge=-1e12, le=1e12)

    @model_validator(mode="after")
    def range_ok(self) -> Self:
        if self.metric == "location" and not 0 <= self.value <= 1:
            raise ValueError("location must be between zero and one")
        return self

    def holds(self, c: dict) -> bool:
        if self.metric == "news_age_sec":
            value = c["news"][0].get("age_sec") if c.get("news") else None
        else:
            value = c.get(self.metric)
        if value is None or not math.isfinite(value):
            return False
        return value >= self.value if self.op == "gte" else value <= self.value


class Trigger(BaseModel):
    """Conditional routing. A false trigger skips this step, a failed filter rejects the trade."""

    model_config = INPUT
    match: Literal["all", "any"] = "all"
    conditions: list[Condition] = Field(min_length=1, max_length=8)

    def holds(self, candidate: dict) -> bool:
        return (all if self.match == "all" else any)(item.holds(candidate) for item in self.conditions)


class Step(BaseModel):
    model_config = INPUT
    agent: Literal["rule", "decision", "astra"]
    action: Literal["filter", "plan", "challenge", "confirm", "review"] = "filter"
    when: Literal["always", "news", "price", "strong", "weak", "up", "down"] | Trigger = "always"
    test: Literal[
        "trend", "reversal", "fresh_news", "liquid", "above_vwap", "below_vwap", "custom", "conditions"
    ] = "trend"
    focus: str = Field("", max_length=240)
    windows: list[StrictInt] = Field(default_factory=list, max_length=MAX_SIGNALS)
    match: Literal["all", "any"] = "all"
    conditions: list[Condition] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def operator(self) -> Self:
        if self.agent == "rule" and self.action != "filter":
            raise ValueError("a rule is a filter")
        if self.test == "custom" and (not self.screen or not self.focus):
            raise ValueError("a custom decision check needs a closed criterion")
        if self.test == "conditions":
            if self.agent != "rule" or not self.conditions:
                raise ValueError("a conditions filter needs one or more rule checks")
        elif self.conditions or self.match != "all":
            raise ValueError("unused conditions")
        if len(set(self.windows)) != len(self.windows):
            raise ValueError("duplicate window")
        return self

    @property
    def screen(self) -> bool:
        return self.agent == "decision" and self.action in ("filter", "plan")


PRESETS = {
    "rules": [],
    "decision": [{"agent": "decision", "action": "plan"}],
    "astra": [{"agent": "astra", "action": "plan"}],
    "together": [{"agent": "decision", "action": "filter"}, {"agent": "astra", "action": "plan"}],
}


class LiveFunds(BaseModel):
    """Only these four limits can be supplied when applying a completed study."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, frozen=True)
    ticket_usd: float = Field(ge=1, le=1e7)
    max_shares: int = Field(ge=0, le=1000000)
    daily_loss: float = Field(ge=1, le=1e7)
    reserve_usd: float = Field(ge=0, le=1e9)


class Strategy(BaseModel):
    model_config = INPUT
    name: str = Field("Intraday", min_length=1, max_length=72)
    symbols: list[str] = Field(default_factory=lambda: ["QQQ", "SPY"], min_length=1, max_length=40)
    signals: list[Signal] = Field(default_factory=lambda: [Signal()], min_length=1, max_length=MAX_SIGNALS)
    steps: list[Step] = Field(default_factory=list, max_length=MAX_STEPS)
    news_minutes: int = Field(0, ge=0, le=240, strict=True)
    include_rtpr: bool = Field(False, strict=True)
    delay: int = Field(2, ge=1, le=10, strict=True)
    hold: int = Field(30, ge=5, le=60, strict=True)
    limit_bp: int = Field(25, ge=1, le=300, strict=True)
    stop_bp: int = Field(100, ge=5, le=2000, strict=True)
    target_bp: int = Field(200, ge=5, le=5000, strict=True)
    spread_bp: float = Field(10, ge=0.1, le=100)
    slippage_bp: float = Field(2, ge=0, le=100)
    fee_bp: float = Field(0.2, ge=0, le=100)
    # Simulated money only. With the floor enabled the ticket is a target, never
    # an excuse to breach simulated capital, daily risk or a live hard cap.
    fund_one_share: bool = Field(True, strict=True)
    capital: float = Field(100000, ge=1, le=1e8)
    ticket_usd: float = Field(1000, ge=1, le=1e7)
    max_shares: int = Field(0, ge=0, le=1000000, strict=True)
    reserve_usd: float = Field(0, ge=0, le=1e9)
    daily_loss: float = Field(1000, ge=1, le=1e7)
    daily_trades: int = Field(1, ge=1, le=10, strict=True)
    decisions: int = Field(30, ge=0, le=50000, strict=True)
    astras: int = Field(2, ge=0, le=500, strict=True)
    # The hard request ceilings above include failed attempts, spread across an entire run
    # or one live exchange date. These are conservative usage estimates, not billable units.
    weighted_tokens: int = Field(50000, ge=0, le=100000000, strict=True)

    @model_validator(mode="before")
    @classmethod
    def preserve_fixed_budget(cls, data: object) -> object:
        # Existing templates and callers that explicitly set a cap retain its
        # literal meaning, including the old defaults for any omitted amounts.
        if (
            isinstance(data, dict)
            and "fund_one_share" not in data
            and data.keys() & {"capital", "ticket_usd", "daily_loss"}
        ):
            return {"fund_one_share": False, "capital": 10000, "daily_loss": 50, **data}
        return data

    @field_validator("symbols")
    @classmethod
    def universe(cls, value: list[str]) -> list[str]:
        names = sorted({s.strip().upper() for s in value})
        if not names or not all(re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", s) for s in names):
            raise ValueError("US equity symbols required")
        return names

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.ticket_usd > self.capital or self.daily_loss > self.capital or self.stop_bp <= self.limit_bp:
            raise ValueError("check capital, daily risk and stop distance")
        if any(set(s.symbols) - set(self.symbols) for s in self.signals):
            raise ValueError("a signal names an unknown symbol")
        if any(not 1 <= w <= len(self.signals) for step in self.steps for w in step.windows):
            raise ValueError("a step names an unknown window")
        if not self.news_minutes and (
            self.include_rtpr
            or any(s.require_news or s.rank == "news" or s.news_pattern for s in self.signals)
            or any(c.metric == "news_age_sec" for step in self.steps for c in step.conditions)
            or any(
                c.metric == "news_age_sec"
                for step in self.steps
                if isinstance(step.when, Trigger)
                for c in step.when.conditions
            )
            or any(
                s.when == "news" or ((s.agent == "rule" or s.screen) and s.test == "fresh_news")
                for s in self.steps
            )
        ):
            raise ValueError("set a news window first")
        if any((t.stop_bp or self.stop_bp) <= self.limit_bp for t in self.signals):
            raise ValueError("check the stop distance for each signal")
        confirmations = [step for step in self.steps if step.action == "confirm"]
        if len(confirmations) > 1 or any(step.agent != "decision" for step in confirmations):
            raise ValueError("only one decision-model veto is allowed after confirmation")
        if not self.schedule(390):
            raise ValueError("no observation leaves time to exit")
        return self

    def schedule(self, length: int) -> list[tuple[int, int]]:
        return sorted(
            (m, i)
            for i, s in enumerate(self.signals)
            for m in range(s.minute, (s.until or s.minute) + 1, s.interval)
            if m + self.delay + (s.hold or self.hold) <= length - BUFFER
        )

    def at(self, slot: int) -> Self:
        signal = self.signals[slot]
        return self.model_copy(
            update={k: getattr(signal, k) or getattr(self, k) for k in ("hold", "stop_bp", "target_bp")}
        )

    def needs(self, agent: str) -> bool:
        return any(s.agent == agent for s in self.steps)

    def live_defaults(self) -> LiveFunds:
        """Legacy activation without an explicit budget must never inherit larger research defaults."""
        return LiveFunds(
            ticket_usd=min(self.ticket_usd, 1000) if self.fund_one_share else self.ticket_usd,
            max_shares=self.max_shares,
            daily_loss=min(self.daily_loss, 50) if self.fund_one_share else self.daily_loss,
            reserve_usd=self.reserve_usd,
        )


class Study(BaseModel):
    model_config = INPUT
    strategy: Strategy
    start: date
    end: date
    execution: Literal["bars", "quotes"] = "bars"

    @model_validator(mode="after")
    def dates(self) -> Self:
        if self.end < self.start or self.end - self.start > timedelta(days=1830):
            raise ValueError("select at most five years")
        return self

    @property
    def members(self) -> list[Strategy]:
        return [self.strategy]

    @property
    def capital(self) -> float:
        return self.strategy.capital


class Combination(Study):
    """Ordered research strategies on one clock. Never a single-watch execution spec."""

    parallel: list[Strategy] = Field(min_length=1, max_length=7)
    pool_usd: float = Field(ge=1, le=1e8)

    @property
    def members(self) -> list[Strategy]:
        return [self.strategy, *self.parallel]

    @property
    def capital(self) -> float:
        return self.pool_usd


def study_from(data: dict) -> Study:
    return (Combination if isinstance(data, dict) and "parallel" in data else Study).model_validate(data)


def track_key(run_id: str, member: int) -> str:
    # Dots are outside the namespace for independently installed signed feeds.
    return f"{run_id}.{member}"


def track_run(run: dict, member: int) -> dict:
    """Project one member of an immutable replay without promoting it to a standalone backtest."""
    spec, info = run["spec"], run["context"]
    study = study_from(spec)
    if not 0 <= member < len(study.members):
        raise ValueError("member")
    strategy = study.members[member]
    policy = info["policy"]
    if isinstance(study, Combination):
        if policy.get("version") != "parallel-1" or len(policy.get("members", [])) != len(study.members):
            raise ValueError("policy")
        policy = policy["members"][member]
    return run | {
        "track": track_key(run["id"], member),
        "member": member,
        "spec": Study(
            strategy=strategy, start=study.start, end=study.end, execution=study.execution
        ).model_dump(mode="json"),
        "context": info | {"policy": policy},
    }


def track_terms(run: dict, grant: dict) -> str:
    """Bind a single strategy to its exact parent replay, account, mode, revision and live limits."""
    info, spec = run["context"], run["spec"]
    projected = track_run(run, grant["member"])
    policy = projected["context"]["policy"]
    fingerprint = hashlib.sha256(
        json.dumps([spec, info["policy"], "alpaca"], sort_keys=True).encode()
    ).hexdigest()
    if (
        run["state"] != "complete"
        or info.get("source") != "alpaca"
        or not info.get("digest")
        or info.get("fingerprint") != fingerprint
        or not info.get("total")
        or info.get("processed") != info["total"]
        or projected["track"] != grant["track"]
        or run["id"] != grant["run_id"]
        or not grant["account_id"]
        or policy.get("version") != VERSION
        or (
            grant["automatic"]
            and (
                policy != {"version": VERSION}
                or any(step["agent"] != "rule" for step in projected["spec"]["strategy"]["steps"])
            )
        )
    ):
        return ""
    terms = [
        "parallel-bracket-1",
        grant["track"],
        grant["revision"],
        grant["account_id"],
        bool(grant["paper"]),
        bool(grant["automatic"]),
        fingerprint,
        info["digest"],
        LiveFunds.model_validate(grant["funding"]).model_dump(),
        ENTRY_LIFE,
        LATE,
    ]
    return hashlib.sha256(json.dumps(terms, sort_keys=True).encode()).hexdigest()


def watch_funds(run: dict, strategy: Strategy) -> LiveFunds:
    # An already watched version from before independent funding keeps the reader's original caps.
    if run.get("funding") is not None:
        return LiveFunds.model_validate(run["funding"])
    return strategy.live_defaults()


def uses_rtpr(run: dict | None) -> bool:
    return (run or {}).get("spec", {}).get("strategy", {}).get("include_rtpr") is True


def same_watch(run: dict | None, row: dict) -> bool:
    return bool(
        run
        and run["active"]
        and run["id"] == row["run_id"]
        and run.get("track") == row["context"].get("track")
        and run["funding_revision"] == row["context"].get("funding_revision", 0)
    )


def mandate_terms(run: dict, funds: LiveFunds) -> str:
    """Only a finished, unchanged, rules-only replay can specify recurring orders."""
    info = run["context"]
    spec = run["spec"]
    policy = {"version": VERSION}
    original = hashlib.sha256(json.dumps([spec, policy, "alpaca"], sort_keys=True).encode()).hexdigest()
    if (
        "parallel" in spec
        or run["state"] != "complete"
        or info.get("source") != "alpaca"
        or info.get("policy") != policy
        or info.get("fingerprint") != original
        or not info.get("total")
        or info.get("processed") != info["total"]
        or not info.get("digest")
        or any(step.agent != "rule" for step in Study.model_validate(spec).strategy.steps)
    ):
        return ""
    # Bump this version on any change to the recurring order or exit contract.
    terms = ["rules-bracket-1", run["id"], original, info["digest"], funds.model_dump(), ENTRY_LIFE, LATE]
    return hashlib.sha256(json.dumps(terms, sort_keys=True).encode()).hexdigest()


def mandate_matches(run: dict | None, mandate: dict, account: dict) -> bool:
    return bool(
        run
        and run["active"]
        and run["id"] == mandate["run_id"]
        and run["funding_revision"] == mandate["revision"]
        and run["funding"]
        and run["funding"] == mandate["funding"]
        and account.get("id") == mandate["account_id"]
        and account.get("paper") is bool(mandate["paper"])
        and mandate["terms"]
        and mandate_terms(run, LiveFunds.model_validate(run["funding"])) == mandate["terms"]
    )


def picture(bars: dict[int, list], minute: int, window: int) -> dict | None:
    """Contiguous completed bars only. A hole in the observation is never forward-filled."""
    xs = [bars.get(i) for i in range(minute - window, minute)]
    if any(not row for row in xs):
        return None
    first, p = xs[0][0], xs[-1][3]
    high, low = max(r[1] for r in xs), min(r[2] for r in xs)
    if min(first, p, low) < 1 or high < low:
        return None
    traded = sum(r[3] * r[4] for r in xs)
    if traded <= 0:
        return None
    vwap = traded / sum(r[4] for r in xs)
    return dict(
        price=p,
        move_bp=round((p / first - 1) * 10000, 3),
        dollars=round(traded / window),
        range_bp=round((high - low) / first * 10000, 2),
        vwap_bp=round((p / vwap - 1) * 10000, 2),
        location=round((p - low) / (high - low), 4) if high > low else 0.5,
    )


def candidate(
    strategy: Strategy,
    slot: int,
    minute: int,
    bars: dict[str, dict],
    stories: dict[str, list],
    prior: list[dict] | None = None,
) -> dict | None:
    """Also used in a live scan. Only observed and dated inputs reach a model."""
    s = strategy.signals[slot]
    rows = {
        name: r
        for name in sorted(s.symbols or strategy.symbols)
        if (r := picture(bars.get(name, {}), minute, s.lookback)) and r["dollars"] >= s.min_dollars
    }
    if not rows:
        return None
    median = statistics.median(r["move_bp"] for r in rows.values())
    ranked = []
    for symbol, r in rows.items():
        r["relative_bp"] = round(r["move_bp"] - median, 3)
        move = r["relative_bp"] if s.rank == "relative" else r["move_bp"]
        side = (1 if move >= 0 else -1) if s.direction == "either" else (1 if s.direction == "up" else -1)
        news = s.headlines(stories.get(symbol, [])) if strategy.news_minutes else []
        if s.news_pattern and not news:
            continue
        if s.rank == "news":
            # For a recurring event trigger, a receipt belongs to just one scan, even when
            # the context window is longer. Price evidence can be flat when the news breaks.
            if not news or (minute > s.minute and news[0]["age_sec"] >= 60 * s.interval):
                continue
        score = (
            side
            * {
                "move": r["move_bp"],
                "relative": r["relative_bp"],
                "vwap": r["vwap_bp"],
                "turnover": math.copysign(r["dollars"], r["move_bp"]),
                "strength": r["move_bp"] / max(1, r["range_bp"]),
                "breakout": r["location"] - 0.5,
                "news": side / (1 + news[0]["age_sec"]) if news else 0,
            }[s.rank]
        )
        if score <= 0 or side * move < s.threshold_bp or (s.require_news and not news):
            continue
        ranked.append(
            (score, side, dict(symbol=symbol, slot=slot, minute=minute, lookback=s.lookback, news=news, **r))
        )
    if not ranked:
        return None
    _, side, top = max(ranked, key=lambda x: x[0])
    name = top["symbol"]
    if s.confirm in ("gap", "fade"):
        # Only the last regular minute of the preceding exchange date. Disallow split-sized gaps.
        previous = (prior or [{}])[-1].get(name, {}).get("close")
        if not previous or 0 not in bars[name]:
            return None
        gap = (bars[name][0][0] / previous - 1) * 10000
        if abs(gap) >= 1500 or gap * side * (1 if s.confirm == "gap" else -1) <= 0:
            return None
        top["gap_bp"] = round(gap, 2)
    elif s.confirm == "activity":
        window = [d.get(name, {}).get((minute, s.lookback)) for d in (prior or [])[-15:]]
        if len(window) < 15 or not all(window):
            return None
        ratio = top["dollars"] / statistics.mean(window)
        if ratio <= 1.5:
            return None
        top["turnover_ratio"] = round(ratio, 3)
    elif s.confirm == "strong" and (top["location"] - 0.5) * side <= 0.3:
        return None
    elif s.confirm == "bounce" and (top["location"] - 0.5) * side >= 0.15:
        return None
    return top


def prior_day(s: Strategy, bars: dict[str, dict], length: int) -> dict:
    """Compact only the completed reference windows. Keep at most fifteen such records."""
    windows = {
        (m, s.signals[i].lookback) for m, i in s.schedule(length) if s.signals[i].confirm == "activity"
    }
    results = {}
    for name, rows in bars.items():
        record = {"close": rows[length - 1][3] if length - 1 in rows else None}
        for m, n in windows:
            window = [rows.get(i) for i in range(m - n, m)]
            # Missing history must not look like a quiet window and manufacture a volume spike.
            record[(m, n)] = sum(r[3] * r[4] for r in window) / n if all(window) else None
        results[name] = record
    return results


def applicable(step: Step, c: dict) -> bool:
    if step.windows and c["slot"] + 1 not in step.windows:
        return False
    if isinstance(step.when, Trigger):
        return step.when.holds(c)
    return {
        "always": True,
        "news": bool(c["news"]),
        "price": not c["news"],
        "strong": abs(c["move_bp"]) >= 100,
        "weak": abs(c["move_bp"]) < 100,
        "up": c["move_bp"] > 0,
        "down": c["move_bp"] < 0,
    }[step.when]


def rule(step: Step, c: dict) -> bool:
    if step.test == "conditions":
        return (all if step.match == "all" else any)(bound.holds(c) for bound in step.conditions)
    return {
        "trend": c["move_bp"] > 0 and c["location"] >= 0.7,
        "reversal": c["move_bp"] < 0 and c["location"] >= 0.2,
        "fresh_news": bool(c["news"]),
        "liquid": c["dollars"] >= 1_000_000,
        "above_vwap": c["vwap_bp"] > 0,
        "below_vwap": c["vwap_bp"] < 0,
    }[step.test]


def entry_terms(strategy: Strategy, c: dict) -> tuple[float, float, float, float]:
    limit = math.floor(c["price"] * (10000 + strategy.limit_bp) / 100) / 100
    stop = math.floor(limit * (10000 - strategy.stop_bp) / 100) / 100
    target = math.ceil(limit * (10000 + strategy.target_bp) / 100) / 100
    risk = limit - stop + 2 * limit * (strategy.slippage_bp + strategy.fee_bp) / 1e4
    return limit, stop, target, risk


def size_issue(strategy: Strategy, c: dict, *, funds: LiveFunds | None = None) -> str:
    """Explain a rejected envelope. A sub-cent signal can have no valid limit within tolerance."""
    limit, stop, target, _ = entry_terms(strategy, c)
    if not 0 < stop < c["price"] <= limit < target:
        return "price_tick"
    if funds is None and strategy.fund_one_share:
        return "capital_limit" if limit > strategy.capital else "loss_limit"
    return "ticket_limit" if limit > (funds or strategy).ticket_usd else "loss_limit"


def envelope(
    strategy: Strategy,
    c: dict,
    hold: int,
    loss_used: float = 0,
    *,
    funds: LiveFunds | None = None,
    replay: bool = False,
) -> dict | None:
    """Both paths use the same whole-share risk limit. Only a replay can raise its target."""
    limit, stop, target, risk = entry_terms(strategy, c)
    if not 0 < stop < c["price"] <= limit < target:
        return None
    budget = funds or strategy
    amount = budget.ticket_usd
    if replay and funds is None and strategy.fund_one_share:
        amount = min(strategy.capital, max(amount, limit))
    shares = math.floor(min(amount / limit, (budget.daily_loss - loss_used) / risk))
    if budget.max_shares:
        shares = min(shares, budget.max_shares)
    if shares < 1:
        return None
    return dict(
        side="buy",
        type="limit",
        shares=shares,
        limit_price=limit,
        stop_loss=stop,
        take_profit=target,
        time_in_force="day",
        hold=min(strategy.hold, max(5, hold)),
    )


def allowed_book(order: dict, bid: float, ask: float, spread: float, slip_bp: float = 0) -> bool:
    """Reserve the same headroom against a firm ask in a quote replay and before submission."""
    return (
        0 < order["stop_loss"] < bid < ask <= order["limit_price"]
        and ask * (1 + slip_bp / 10000) <= order["limit_price"]
        and (ask - bid) * 10000 <= bid * spread
    )


def fill(
    strategy: Strategy,
    order: dict,
    bars: dict[int, list],
    entry: int,
    *,
    book: dict | None = None,
    liquidation: dict | None = None,
) -> dict:
    """Minute approximation, with optional ask/bid audit. A gap inside the holding isn't a zero.

    Entry is marketable at the observation or missed. We never reuse a favourable later low for
    a fill. A stop wins an ambiguous bar and sells through a gap. A target must trade through.
    """
    if entry not in bars:
        return {"state": "gap"}
    stop, target = order["stop_loss"], order["take_profit"]
    slip = strategy.slippage_bp / 10000
    if book is not None:
        bid, ask = book.get("bid") or 0, book.get("ask") or 0
        if not bid or not ask:
            return {"state": "no_ask"}
        buy = ask * (1 + slip)
    else:
        px = bars[entry][0]
        half = max(0.005, px * slip)
        ask, bid = px + half, px - half
        buy = ask
    if not allowed_book(order, bid, ask, strategy.spread_bp, strategy.slippage_bp if book else 0):
        return {"state": "miss"}
    if book and (book.get("size") or 0) < order["shares"]:
        return {"state": "thin"}
    end = entry + order["hold"]
    for i in range(entry, end):
        row = bars.get(i)
        if not row:
            return {"state": "gap"}
        op, hi, lo = row[:3]
        if lo <= stop:
            price = min(op, stop)
            sell = price - max(0.005, price * slip)
            exit_at, reason = i, "stop"
            break
        # The first bar's high may predate the live order or full bracket activation.
        if hi > target and i > entry:
            sell, exit_at, reason = target, i, "target"
            break
    else:
        if end not in bars:
            return {"state": "gap"}
        px = bars[end][0]
        if book is not None:
            if liquidation is None:
                return {"state": "need_bid", "exit": end}
            if not liquidation.get("bid"):
                return {"state": "gap"}
            if (liquidation.get("bid_size") or 0) < order["shares"]:
                return {"state": "exit_thin"}
            # Waiting for enough displayed shares cannot improve the simulated exit.
            sell = min(liquidation["bid"], liquidation.get("first", liquidation)["bid"]) * (1 - slip)
        else:
            sell = px - max(0.005, px * slip)
        exit_at, reason = end, "time"
    qty = order["shares"]
    fees = qty * (buy + sell) * strategy.fee_bp / 1e4
    pnl = round((sell - buy) * qty - fees, 6)
    return dict(
        state="closed",
        entry=entry,
        exit=exit_at,
        reason=reason,
        quantity=qty,
        buy=round(buy, 6),
        sell=round(sell, 6),
        pnl=pnl,
        fees=round(fees, 6),
        bp=round(pnl / (buy * qty) * 10000, 3),
    )


def reported(run: dict) -> dict:
    """Keep the saved diagnostics intact but never offer a partial Sharpe, even for old runs."""
    if run["state"] == "complete":
        return run
    info = dict(run["context"])
    for field in ("metrics", "tail"):
        if info.get(field):
            info[field] = info[field] | {"sharpe": None}
    for field in ("years", "members", "interval"):
        info.pop(field, None)
    return run | {"context": info}


def performance(days: Iterable[float], capital: float) -> dict:
    """Fixed sleeve, zero cash benchmark, all sessions included. Sample standard deviation."""
    pnl = list(days)
    peak = net = dd = 0.0
    for earned in pnl:
        net += earned
        peak = max(peak, net)
        dd = max(dd, peak - net)
    sd = statistics.stdev(pnl) if len(pnl) > 1 else 0
    return dict(
        days=len(pnl),
        active=sum(x != 0 for x in pnl),
        net=round(net, 2),
        return_pct=round(100 * net / capital, 4),
        drawdown_pct=round(100 * dd / capital, 4),
        sharpe=round(math.sqrt(252) * statistics.mean(pnl) / sd, 4) if sd else None,
    )


def uncertainty(pnl: list[float], *, block: int = 20, draws: int = 2000) -> list[float] | None:
    """Circular block bootstrap of daily P&L. No claims of independence or selection adjustment."""
    n = len(pnl)
    if n < 5 * block or sum(bool(x) for x in pnl) < 20:
        return None
    # Prefix sums make each resample cheap even on a five-year run.
    sums, squares = [0.0], [0.0]
    for value in pnl + pnl[:block]:
        sums.append(sums[-1] + value)
        squares.append(squares[-1] + value * value)
    rng = random.Random(20261214)
    values = []
    for _ in range(draws):
        total = raw = 0.0
        for k in range(0, n, block):
            start = rng.randrange(n)
            end = start + min(block, n - k)
            total += sums[end] - sums[start]
            raw += squares[end] - squares[start]
        variance = (raw - total * total / n) / (n - 1)
        if variance > 0:
            values.append(total / n * math.sqrt(252 / variance))
    if len(values) < draws * 0.99:
        return None
    values.sort()
    return [round(values[int(p * (len(values) - 1))], 3) for p in (0.025, 0.975)]
