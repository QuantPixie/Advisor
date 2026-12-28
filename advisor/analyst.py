"""The analyst: assemble the evidence, ask the model for a judgment, then hold it to the rules.

The model proposes; ``apply_guardrails`` disposes. A buy call cannot survive a story that looks
planted or a company that could not be held through a mistake, whatever the prose says.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import date, datetime, timedelta
from typing import Any

from . import fact_history, price_asks, prompts, timing, wording
from .analytics import cite, outlook, overlays, position_checks, quote_basis, stress
from .analytics import plan as plan_rules
from .analytics.credibility import TIER_LABELS, manipulation_signals, risk_level
from .analytics.fundamentals import position_cap_pct
from .analytics.market import SEASONED_SESSIONS, annual_volatility, run_up_before
from .analytics.newsflow import MATERIAL, explained, hours
from .analytics.options import grid
from .analytics.replacement import account_metrics
from .analytics.replacement import review as replacement_review
from .analytics.ticket import describe_standing, draft_order
from .consistency import check_consistency
from .dossier import Dossier
from .event_consistency import event_problems
from .evidence import MATERIAL as MATERIAL_INTRO
from .evidence import PRICE_DATA
from .exit_consistency import Restrictions, exit_problems, invalidation_conflict
from .feasibility import (
    Refusal,
    account_facts,
    advice_shift,
    allowed_advice,
    card_problems,
    equity_capacity,
    review_budget,
)
from .jev import Jev, cutoffs, note_skip
from .llm import LLM, DraftRejected, ReusedResearch
from .narration import tell
from .research import BENCHMARK, Research
from .reuse import memo_clock, reuse_request, reuse_verdict
from .schemas import BULLISHNESS, JUDGMENT, STANCES, Analysis, Outlook, as_asked
from .settings import Settings
from .sources import SourceError
from .sources.sec import FILING_TEXT_CHARS, LEGACY_FILING_CHARS, Sec
from .store import STANDING_REPLACED, Store
from .tuning import DEFAULTS as DEFAULT_TUNING
from .util import iso, market_day, parse_iso, trade_day, utcnow

TRIGGERS = {
    "news": "重要新闻",
    "initial": "加入自选后的首次分析",
    "scheduled": "定期复评",
    "anomaly": "行情异动",
    "manual": "手动发起",
    "plan": "计划节点触发",
    "discussion": "与你讨论之后",
}
MANIPULATION_BLOCK = 70  # blended risk at which buy-side advice is withheld
RECENT_NEWS_DAYS = 14
# The sections of measured data a statement may cite, and where each sits in the material.
EVIDENCE = {
    "market": "market",
    "options": "options",
    "fundamentals": "fundamentals",
    "valuation": "valuation",
    "earnings": "earnings",
    "filings": "filing_signals_90d",
    "holdability": "holdability",
    "signals": "manipulation_signals",
    "background": "background",
    "position": "reader_position",
}
# What the analyst is told of the account: enough to know whether a position can be carried to an
# exercise and what the broker lets it do with options, so that it plans by facts and asks for none.
ACCOUNT_SHOWN = (
    "equity", "cash", "buying_power", "maintenance_margin", "margin_multiplier", "options_level",
    "options_buying_power",
)  # fmt: skip


def expiry_rules(broker: Any) -> str:
    """What the broker publishes about an option's last day, in the analyst's words (``option_expiry``)."""
    rules = getattr(broker, "option_expiry", None)
    if not rules:
        return (
            "The broker has not published how it handles an option's expiration day. Estimate by the "
            "clearing house's convention (options at least $0.01 in the money at expiration are exercised "
            "automatically), and state this assumption in the advice for holders."
        )
    return (
        f"Rules published by {broker.label}: on the expiration day, from {rules['reviewed_from']} Eastern "
        "time, it reviews each option position expiring that day and accepts no more orders that open or "
        f"roll a position. A long option at least ${rules['itm_by']:g} in the money is exercised "
        "automatically at expiration when the account has enough shares (for a put) or cash (for a call); "
        "when it does not, the option is sold while it is still in the money. Options at the money or out "
        "of the money are usually left to expire worthless, and one slightly out of the money may also be "
        f"sold. Exercise instructions are accepted until {rules['exercise_until']} Eastern time."
    )


# What the wider evidence adds to an earnings date: how the stock answered its last results, and what
# the chain prices up to the first expiry after the next.
EARNINGS_WIDER = ("reactions", "priced")
# What of the material stays as it is from one analysis of a stock to the next, steadiest first. It is
# handed over ahead of this moment's readings (``as_of`` and everything after it), so that the calls of
# one analysis and of the next begin with the same text: a model's prompt cache reads a prefix.
STEADY = (
    "symbol",
    "company",
    "price_data",
    "reader_note",
    "reader_availability",
    "broker_option_expiry",
    "fundamentals",
    "filing_history",
    "filing_signals_90d",
    "holdability",
    "earnings",
    "background",
    "company_history",
    "previous_advice",
    "previous_plan",
)
# What was measured by rule: its labels are kept in Chinese, and said in the reader's language in the
# material. The rest of the material holds words of the reader's, a model's or a publisher's.
MEASURED = (
    "market",
    "options",
    "fundamentals",
    "valuation",
    "earnings",
    "filing_history",
    "filing_signals_90d",
    "holdability",
    "manipulation_signals",
)
MOVE_STORIES = 200  # material stories read for the hours of one large move: the weightiest is named


def noted(snapshot: dict[str, Any], moves: list[dict[str, Any]]) -> dict[str, Any]:
    """The wider evidence as it stood when an analysis was written, in brief, whether or not the
    analyst was given it: which changes in the business were named, where the stock stood beside
    its peers (and who they were that day: the reader may name others the next) and its sector,
    whether the day's move was shared, and the last large moves with what was found for each. Kept
    with every advisory so that, once enough of them have aged, it can be asked what followed - which
    is the only thing that could ever earn one of these a say in a rule. A brief and no more: the
    figures in full are kept only as part of what the analyst was given (``KEPT_EVIDENCE``)."""
    trends = (snapshot["fundamentals"] or {}).get("trends") or {}
    setting = snapshot.get("setting") or {}
    peers, day = setting.get("peers"), setting.get("day")
    sector, theme = setting.get("sector"), setting.get("theme")
    return {
        "notable": [
            {key: entry[key] for key in ("key", "since", "quarters")} for entry in trends.get("notable") or []
        ],
        "reported": trends.get("filed"),
        "peers": peers
        and {key: peers[key] for key in ("symbols", "missing", "counted", "excess_pct", "above_ma50")}
        | {"chosen_by": peers.get("chosen_by", "reader")},
        "sector": sector
        and {key: sector[key] for key in ("symbol", "chosen_by", "excess_pct", "vs_ma50_pct")},
        "theme": theme and {key: theme[key] for key in ("symbol", "chosen_by", "excess_pct", "vs_ma50_pct")},
        "day": day and {key: day[key] for key in ("as_of", "own_pct", "shared")},
        "moves": [{key: move[key] for key in ("day", "excess_pct", "disclosure")} for move in moves[:3]],
    }


KEPT_EVIDENCE = (
    "market",
    "options",
    "fundamentals",
    "valuation",
    "earnings",
    "filings",
)  # shown again on request


def apply_guardrails(
    analysis: Analysis,
    *,
    signals: dict[str, Any],
    holdability: dict[str, Any],
    market: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    holding: bool,
    now: datetime | None = None,
    exposure: dict[str, Any] | None = None,
    tuning: dict | None = None,
) -> dict[str, Any]:
    """Turn the model's judgment into the stored advisory, enforcing the non-negotiable rules.

    ``exposure`` is what the reader stands to lose here: their position, the account's equity, the
    most of it one stock may cost them (``budget_pct``), the most of it one stock may be where a stop
    ends the loss (``position_max_pct``) and the options they already hold on it.
    """
    result = analysis.model_dump()
    notes: list[str] = []
    for finding in result["research"]:
        finding["source"], finding["url"] = cite.source_link(finding["source"], finding["url"])

    total = sum(scenario["probability"] for scenario in result["scenarios"]) or 1
    for scenario in result["scenarios"]:
        scenario["probability"] = round(scenario["probability"] * 100 / total)
        scenario["price_low"], scenario["price_high"] = sorted(
            (scenario["price_low"], scenario["price_high"])
        )

    blended = round((analysis.manipulation.risk + signals["score"]) / 2)
    result["manipulation"].update(
        model_risk=analysis.manipulation.risk,
        rule_score=signals["score"],
        risk=blended,
        level=risk_level(blended),
    )

    stance, grade = analysis.stance, holdability["grade"]
    if blended >= MANIPULATION_BLOCK and BULLISHNESS[stance] > 0:
        stance = "watch"
        notes.append(
            wording.say(
                "消息的操纵风险偏高（{risk}），买入类建议已降为观望，等待独立来源印证后再决定。", risk=blended
            )
        )
    if grade == "E" and BULLISHNESS[stance] > 0:
        stance = "watch"
        notes.append(
            wording.say("这只基金的持仓和结构不足以支撑“判断错了还能长期持有”，买入类建议已降为观望。")
            if holdability.get("kind") == "fund"
            else wording.say("公司基本面不足以支撑“判断错了还能长期持有”，买入类建议已降为观望。")
        )
    elif grade == "D" and stance == "buy":
        stance = "accumulate"
        notes.append(wording.say("可持有性评级偏低，只适合小仓位分批参与，不宜一次性买入。"))
    result["model_conviction"] = analysis.conviction
    result["conviction_cap"] = None
    if market is None:
        result["conviction_cap"] = 50
        notes.append(wording.say("缺少行情数据，本次建议的把握程度已被限制在 50 以内。"))
    elif (sessions := market.get("history_sessions") or SEASONED_SESSIONS) < SEASONED_SESSIONS:
        result["conviction_cap"] = 50
        notes.append(
            wording.say(
                "上市仅 {sessions} 个交易日，可参考的行情历史太短，本次建议的把握程度已被限制在 50 以内。",
                sessions=sessions,
            )
        )
    if result["conviction_cap"] is not None:
        result["conviction"] = min(analysis.conviction, result["conviction_cap"])
    if stance != analysis.stance:
        result["original_stance"] = analysis.stance
    result["stance"] = stance
    result["guardrails"] = notes
    # The plan follows the stance the rules settled on, never the one the model first wrote.
    plan = plan_rules.normalise(
        result.get("plan"),
        stance=stance,
        action=result["action"],
        price=(market or {}).get("price"),
        now=now or utcnow(),
        # What the rules ruled out for now, no outcome of a later event may bring back.
        withheld=blended >= MANIPULATION_BLOCK or grade == "E",
        tuning=tuning,
    )
    if plan["entries"]:  # the zone shown beside the verdict is the span of the tranches, by definition
        levels = [entry["price"] for entry in plan["entries"]]
        result["action"]["entry_low"], result["action"]["entry_high"] = min(levels), max(levels)
    plan["moved"] = plan_rules.changes(((previous or {}).get("analysis") or {}).get("plan"), plan)
    result["plan"] = plan
    # The ceiling for one stock: the table's, and where this plan's stop ends the loss, the reader's own.
    volatility = annual_volatility(market)
    result["position_cap_table_pct"] = position_cap_pct(grade, volatility, blended, rules=tuning)
    result["position_cap_basis"] = basis = {}
    at_risk = plan_rules.at_risk_pct(plan, price=(market or {}).get("price"), held=holding)
    policy = DEFAULT_TUNING if tuning is None else tuning
    # The reader's own choice (``stress_sizing``), and only for a plan that waits for a dated event:
    # there the stop is measured as an event leaves it, a gap under it and the sale a little worse.
    through_gap = bool(policy["stress_sizing"]) and any(event.get("at") for event in plan["checkpoints"])
    if through_gap:
        at_risk = stress.effective_stop_pct(
            at_risk, gap_pct=policy["stress_gap_pct"], slippage_pct=policy["stress_slippage_pct"]
        )
    result["position_cap_pct"] = position_cap_pct(
        grade,
        volatility,
        blended,
        most_pct=(exposure or {}).get("position_max_pct"),
        at_risk_pct=at_risk,
        budget_pct=(exposure or {}).get("budget_pct"),
        room_pct=(exposure or {}).get("portfolio_room_pct"),
        rules=tuning,
        receipt=basis,
    )
    basis["through_gap"] = through_gap and at_risk is not None
    # What reaching this plan's stop would cost the account, against what the reader set as the most.
    risk = exposure and overlays.risk(
        exposure["position"],
        price=(market or {}).get("price"),
        stop=(plan["stop"] or {}).get("price"),
        equity=exposure["equity"],
        budget_pct=exposure["budget_pct"],
        options=exposure["options"],
        settling=bool(exposure.get("settling")),
    )
    result["risk"] = risk or None
    unanswered = bool(
        risk and risk["over_budget"] and plan["options"]["protection"] == "none" and BULLISHNESS[stance] >= 0
    )
    if unanswered:
        notes.append(
            wording.say(
                "以止损价 {stop} 做压力测算（有期权时按共同到期日结算），"
                "相对当前市值的亏损约占账户净值的 {loss}%，超过你设的 {budget}%，"
                "而这份计划没有减仓，也没有加保护：动手之前，先看计划里的“风险与期权做法”。",
                stop=f"{risk['stop']:g}",
                loss=f"{-risk['loss_at_stop_pct']:g}",
                budget=f"{risk['budget_pct']:g}",
            )
        )

    policy = DEFAULT_TUNING if tuning is None else tuning
    importance = result["importance"] + (policy["held_importance_bonus"] if holding else 0)
    if unanswered:
        importance = max(
            importance, policy["over_budget_importance"]
        )  # more at stake than the reader meant to put there
    if previous and previous["stance"] != stance:
        importance = max(importance, policy["stance_change_importance"])
        result["stance_changed_from"] = previous["stance"]
    if blended >= MANIPULATION_BLOCK:
        importance = max(
            importance, policy["manipulation_importance"]
        )  # a likely setup is itself worth a warning
    result["importance"] = min(importance, 100)
    return result


class Analyst:
    def __init__(
        self,
        store: Store,
        research: Research,
        llm: LLM,
        sec: Sec,
        dossier: Dossier,
        *,
        jev: Jev | None = None,
        settings: Settings | None = None,
        settling: Callable[[str], Any] | None = None,
    ) -> None:
        self._store = store
        self._research = research
        self._llm = llm
        self._sec = sec
        self._dossier = dossier
        self._jev = jev
        self._settings = settings
        self._settling = settling

    async def analyse(
        self,
        watch: dict[str, Any],
        *,
        trigger: str,
        news_ids: list[int],
        note: str = "",
        web_research: bool = True,
        availability: str = "",
        risk_budget_pct: float = 5.0,
        position_max_pct: float | None = None,
        portfolio_room_pct: float | None = None,
        take_news: Callable[[], Awaitable[tuple[list[int], str]]] | None = None,
    ) -> dict[str, Any]:
        """Run one full analysis and return the stored advisory row.

        ``availability`` says when the reader can act by hand; the plan is written to fit it.
        """
        symbol = watch["symbol"]
        split_at = self._store.split_hold(symbol)
        if split_at:
            if trigger != "manual":
                raise DraftRejected(wording.say("旧计划已暂停，请核实股数与报价后手动重新研判。"))
            previous_quote = self._research.quote(symbol)
            await self._research.refresh_quotes([symbol])
            refreshed = self._research.quote(symbol) or {}
            price_day = self._research.share_context(symbol, refreshed)["price_day"]
            if (
                refreshed is previous_quote
                or not refreshed.get("price")
                or not price_day
                or self._research.errors.get("quotes")
                or price_day < trade_day(parse_iso(split_at)).isoformat()
            ):
                raise DraftRejected(wording.say("旧计划已暂停，请核实股数与报价后手动重新研判。"))
        searching = web_research and self._llm.can_research
        tuning = self._settings["tuning"].copy() if self._settings is not None else None
        tell("stage", wording.say("读取行情、财报、期权和相关新闻"))
        with timing.stage("sources"):
            broker, market_sources = self._research.broker, self._research.evidence_sources
            if self._research.account_mode == "live":
                await self._research.refresh_portfolio()
                if split_at and (not self._research.account or self._research.errors.get("account")):
                    raise DraftRejected(wording.say("旧计划已暂停，请核实股数与报价后手动重新研判。"))

            def identity():
                current = self._research.account or {}
                return current.get("id"), current.get("paper")

            account_identity = identity()
            snapshot = await self._research.snapshot(watch, fresh=True)
            spot_quote = dict(self._research.quote(symbol) or {})
            (full_chain, replacement, qualified, held_options), option_orders = await asyncio.gather(
                self._research.analysis_options(
                    symbol,
                    snapshot,
                    max_order_pct=self._settings["trading"]["max_order_pct"] if self._settings else None,
                ),
                self._research.working_options_for_analysis(symbol),
            )
        if take_news is not None:
            more, outcome = await take_news()
            news_ids = list(dict.fromkeys([*news_ids, *more]))
            note = "\n".join(filter(None, (note, outcome)))
        articles, trigger_news, coverage, signals = await self._news_evidence(
            symbol, snapshot, trigger, news_ids
        )
        with timing.stage("preparation"):
            previous = self._store.latest_advisory(symbol)
            if previous and (
                previous.get("split_at") or previous["context"]["data_mode"] != snapshot["data_mode"]
            ):
                previous = (
                    None  # written from another market source: its prices and stance are not comparable
                )
            moves = self.moves(watch, snapshot)
            # Read once: the setting may be changed while the model is at work, and what is filed
            # with the advisory has to say what this analyst was in fact given.
            given = self.wider
            context = self._context(
                watch, snapshot, trigger, note, trigger_news, coverage, signals, previous, moves, given
            )
            account = self._research.account or {}
            exposure = {
                "position": snapshot["position"],
                "equity": account.get("equity"),
                "budget_pct": risk_budget_pct,
                "position_max_pct": position_max_pct,
                # What the reader's budget for the whole account still leaves for this stock's stop.
                "portfolio_room_pct": portfolio_room_pct,
                "options": held_options,
                "settling": bool(self._settling and self._settling(symbol)),
            }
            if snapshot["position"]:
                # How much is at stake as things stand, for the plan to answer: the stop is the last plan's.
                standing = self._standing_plan(previous)
                context["reader_position"] = snapshot["position"] | {
                    "risk": overlays.risk(
                        snapshot["position"],
                        price=(snapshot["market"] or {}).get("price"),
                        stop=((standing or {}).get("stop") or {}).get("price"),
                        equity=exposure["equity"],
                        budget_pct=risk_budget_pct,
                        options=exposure["options"],
                        settling=exposure["settling"],
                    ),
                    # Each with its contract's terms where the chain gave them, and what settling them in
                    # shares would take: facts to plan by, not something to ask the broker about.
                    "options_held": held_options or None,
                    "delivery": overlays.delivery(
                        snapshot["position"]["shares"],
                        (self._research.holdings.get(symbol) or {}).get("available"),
                        held_options,
                    ),
                }
            elif exposure["options"]:
                context["reader_position"] = {
                    "shares": 0 if self._research.account else None,
                    "options_held": exposure["options"],
                    "delivery": overlays.delivery(0, 0, held_options) if self._research.account else None,
                }
            context["options"] = (context["options"] or {}) | {
                "full_chain": full_chain,
                "stock_replacement": replacement,
            }
            context["coverage"] = {
                "distinct_trigger_stories": len(trigger_news),
                "trigger_with_source_text": sum(bool(r["content"]) for r in trigger_news),
                "quarters_revenue": len(context["fundamentals"].get("revenue_quarters") or []),
                "quarters_net_income": len(context["fundamentals"].get("net_income_quarters") or []),
                "recent_story_days": RECENT_NEWS_DAYS,
                "recent_non_noise_stories": len(context["recent_news"]),
                "wider_evidence": given,
                "account_mode": self._research.account_mode,
                "spot_quote_at": spot_quote.get("as_of"),
                "account_as_of": self._research.account_as_of,
                "account_read_error": "account" in self._research.errors,
                "option_holdings_supported": hasattr(self._research.broker, "held_options"),
                "filings_available": bool(snapshot["filings"]),
                "source_errors": sorted(
                    k
                    for k in self._research.errors
                    if k in ("account", "sec_text") or k.endswith(":" + symbol)
                ),
            }
            context["working_equity_orders"] = (
                None
                if self._research.working is None
                else [
                    {
                        k: r.get(k)
                        for k in ("side", "type", "status", "shares", "filled", "limit_price", "stop_price")
                    }
                    for r in self._research.working
                    if r.get("symbol") == symbol
                ]
            )
            context["working_option_orders"] = option_orders
            context["replacement_limits"] = {
                "risk_budget_pct": risk_budget_pct,
                "position_max_pct": position_max_pct,
                "available_shares": (self._research.holdings.get(symbol) or {}).get("available"),
            }
            context["account"] = account and {key: account.get(key) for key in ACCOUNT_SHOWN}

            def facts(frame: dict) -> dict:
                working = self._research.working
                return account_facts(
                    frame,
                    max_order_pct=self._settings["trading"]["max_order_pct"] if self._settings else None,
                    equity_orders=(
                        [r for r in working if r.get("symbol") == symbol] if working is not None else None
                    ),
                )

            context["account_feasibility"] = facts(context)
            context["broker_option_expiry"] = expiry_rules(self._research.broker)
            context["background"] = self._dossier.material(symbol)
            context["coverage"]["active_dossier_notes"] = len(context["background"]["notes"])
            context["reader_availability"] = availability or None
            context["previous_plan"] = self._previous_plan(previous)
        with timing.stage("reuse") as reuse:
            reused, reuse_log = None, {}
            if searching and previous and trigger in ("news", "anomaly"):
                reused, reuse_log = await self._reuse_research(symbol, articles, previous)
            elif searching and trigger in ("news", "anomaly"):
                note_skip(self._jev, "research", "no_plan")  # no earlier judgment whose research could serve
            reuse["reused_research"] = reused is not None
        context["web_research"] = "memo" if reused else "available" if searching else "unavailable"

        def material() -> str:
            ordered = {key: context[key] for key in STEADY if key in context}
            ordered |= {key: value for key, value in context.items() if key not in STEADY}
            ordered |= {key: wording.relabelled(ordered[key]) for key in MEASURED if key in ordered}
            return MATERIAL_INTRO + json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))

        async def refresh_material() -> str | None:
            nonlocal news_ids, note, trigger_news, signals
            if take_news is None:
                return None
            changed = False
            while True:
                added, outcome = await take_news()
                if not added:
                    break
                changed = True
                news_ids = list(dict.fromkeys([*news_ids, *added]))
                note = "\n".join(filter(None, (note, outcome)))
                _, trigger_news, reports, signals = await self._news_evidence(
                    symbol, snapshot, trigger, news_ids
                )
                context.update(self._news_context(symbol, trigger_news, reports))
                context["as_of"] = iso(utcnow())
                context.update(manipulation_signals=signals, previous_plan=self._previous_plan(previous))
                context["trigger"]["detail"] = note or None
                context["coverage"].update(
                    distinct_trigger_stories=len(trigger_news),
                    trigger_with_source_text=sum(bool(r["content"]) for r in trigger_news),
                    recent_non_noise_stories=len(context["recent_news"]),
                    source_errors=sorted(
                        k
                        for k in self._research.errors
                        if k in ("account", "sec_text") or k.endswith(":" + symbol)
                    ),
                )
            return material() if changed else None

        def same_account() -> bool:
            return (
                self._research.broker is broker
                and self._research.evidence_sources == market_sources
                and identity() == account_identity
            )

        def guard(draft: Analysis) -> dict:
            return apply_guardrails(
                draft,
                signals=signals,
                holdability=snapshot["holdability"],
                market=snapshot["market"],
                previous=previous,
                holding=bool(snapshot["position"]),
                exposure=exposure,
                tuning=tuning,
            )

        def replacement_for(analysis, result, sized, current, orders_clear):
            choice = analysis.plan.options.stock_replacement.strip()
            candidate = qualified.get(choice)
            # The long call substitutes for one whole tranche bought now, not a future entry,
            # or a fraction of a lot. Swapping a free lot already held is a separate basis.
            spot = replacement.get("spot")
            whole_tranche = any(
                (e.get("shares") or 0) >= 100 and spot and (e.get("price") is None or spot <= e["price"])
                for e in sized["entries"]
            )
            if candidate and spot:
                candidate = candidate | account_metrics(
                    paid=candidate["premium_max_loss"],
                    equivalent=candidate["delta_shares"],
                    strike=candidate["strike"],
                    spot=spot,
                    shares=current["shares"],
                    account=current["account"],
                    max_order_pct=current["max_order_pct"],
                )
            return replacement_review(
                choice,
                candidate=candidate,
                basis=analysis.plan.options.replacement_basis,
                whole_tranche=whole_tranche,
                stance=result["stance"],
                spot=spot,
                quote=spot_quote,
                now=utcnow(),
                free_shares=current["free_shares"],
                has_options=bool(exposure["options"]),
                settling=exposure["settling"],
                options_known=current["options_known"],
                accounts_current=current["account_current"],
                account_as_of=current["account_as_of"],
                orders_clear=orders_clear,
                complete=full_chain["complete"],
                live=snapshot["data_mode"] == "live",
                cap_pct=result["position_cap_pct"],
                budget_pct=risk_budget_pct,
            )

        def position_state():
            held = self._research.holdings.get(symbol) or {}
            return (
                held.get("shares"),
                held.get("available"),
                tuple(
                    sorted(
                        (p["contract"], p["contracts"])
                        for p in self._research.option_holdings.get(symbol, [])
                    )
                ),
            )

        checked_position = None
        checked_at = None
        checked_replacement = None
        # The balances the writer was given are the figures the whole review works from: they move
        # by the second while an account holds anything, and a review that chased each new reading
        # would ask for the same sentence again with other cents in it. Every check still reads the
        # account afresh and judges the draft by that reading too; only where both lead to the same
        # advice are the writer's figures kept (``feasibility.allowed_advice``).
        basis_account = dict(account) if account and not context["coverage"]["account_read_error"] else None
        basis_at = context["coverage"]["account_as_of"] if basis_account else None
        numbers_at = None

        async def check_draft(draft: Analysis) -> tuple[dict, list[str]]:
            nonlocal checked_at, checked_replacement, checked_position, numbers_at
            # The writer may have been working for several minutes. Never certify an old position
            # against another account, or mistake a failed refresh for an empty account.
            if self._research.account_mode == "live":
                await self._research.refresh_portfolio()
            pending = await self._research.working_options_for_analysis(symbol)
            if not same_account():
                raise DraftRejected(wording.say("研判期间账户或持仓已变更，请按最新持仓重新研判。"))
            current_account = self._research.account or {}
            position = self._research.position(watch, (snapshot["market"] or {}).get("price"))
            now_held = self._research.options_held(symbol)

            def lots(positions):
                return sorted((p["contract"], p["contracts"]) for p in positions)

            if (position or {}).get("shares") != (snapshot["position"] or {}).get("shares") or lots(
                now_held
            ) != lots(held_options):
                raise DraftRejected(wording.say("研判期间账户或持仓已变更，请按最新持仓重新研判。"))
            checked_position = position_state()
            checked_at = self._research.account_as_of
            frame = context | {
                "as_of": iso(utcnow()),
                "account": {k: current_account.get(k) for k in ACCOUNT_SHOWN} if current_account else {},
                "coverage": context["coverage"]
                | {"account_as_of": checked_at, "account_read_error": "account" in self._research.errors},
                "reader_position": (position or {"shares": 0 if current_account else None})
                | {"options_held": now_held},
                "replacement_limits": context["replacement_limits"]
                | {"available_shares": (self._research.holdings.get(symbol) or {}).get("available")},
                "working_equity_orders": self._research.working,
                "working_option_orders": pending,
            }
            ruled = guard(draft)
            raw = draft.plan.model_dump()
            chain = (self._research.chain(symbol) or {}).get("contracts", [])
            orders_clear = (
                frame["working_equity_orders"] is not None
                and not any(o.get("symbol") == symbol for o in frame["working_equity_orders"])
                and pending == []
            )

            def judged(balances: dict) -> tuple[dict, list[Refusal], dict, dict]:
                # Everything but the balances is the reading just taken: shares, orders, contracts.
                current = facts(
                    frame | {"account": {k: balances.get(k) for k in ACCOUNT_SHOWN} if balances else {}}
                )
                sized_now = plan_rules.sized(
                    plan_rules.table(ruled["plan"]),
                    price=(snapshot["market"] or {}).get("price"),
                    account=balances,
                    position=position,
                    cap_pct=ruled["position_cap_pct"],
                    conviction=ruled["conviction"],
                )
                reasons = card_problems(
                    raw, current, sized=sized_now, chain=chain, today=market_day(), policy=tuning
                )
                replaced = replacement_for(draft, ruled, sized_now, current, orders_clear)
                if replaced["conditional_only"]:
                    reasons.append(
                        Refusal(
                            "replacement",
                            "long_call",
                            wording.say(
                                "长期看涨只能作条件比较；不可作为首选：{limits}",
                                limits=", ".join(replaced["limitations"]),
                            ),
                        )
                    )
                entries = equity_capacity(sized_now, current)
                found = current | {
                    "position_cap_pct": ruled["position_cap_pct"],
                    "budget": review_budget(sized_now["budget"], position),
                    "current_entries": entries,
                }
                return found, reasons, replaced, allowed_advice(reasons, entries, replaced)

            found, refusals, checked_replacement, now = judged(current_account)
            numbers_at = checked_at
            # A reading that failed, or found nothing, is never answered by an earlier one that did.
            if basis_account is not None and found["account_current"]:
                kept, kept_refusals, kept_replacement, then = judged(basis_account)
                if then != now:
                    raise DraftRejected(
                        wording.say(
                            "研判期间账户资金的变化改变了计划能否执行（{what}）。这份新计划未保存，"
                            "原有计划不变；下次研判会按最新账户来写。",
                            what=wording.say("；").join(advice_shift(then, now)),
                        )
                    )
                found, refusals, checked_replacement = kept, kept_refusals, kept_replacement
                numbers_at = basis_at
                found["account_as_of"] = basis_at
            judgment = draft.model_dump()
            events = event_problems(judgment, raw)
            exits = exit_problems(judgment, raw, ruled["plan"], restrictions=restrictions)
            if events or exits:
                found["requires_plan_rewrite"] = True
                if invalidation_conflict(judgment["action"], restrictions):
                    found["requires_judgment_rewrite"] = True
            # Keep the rule of origin next to each refusal, without copying its text into timing.
            reasons = [refusal.text for refusal in refusals]
            codes = [refusal.code for refusal in refusals]
            # Only demonstrated contradictions block a draft. A possible gap or a crossed review
            # level is research evidence, never a change to a plan, a verdict or a broker instruction.
            basis = context.get("quote_basis")
            if basis:
                found["quote_basis"] = basis
                found["quote_recheck"] = outlook.changed_quote(
                    basis, self._research.quote(symbol), ruled, utcnow()
                )
            for key, value in judgment.items():
                if key == "research":
                    continue
                part = "judgment" if key in JUDGMENT else "plan" if key == "plan" else "horizon"
                for line in outlook.sentences(value):
                    if quote_basis.close_conflicts(line, basis, written_at=utcnow()):
                        reasons.append(
                            wording.say("{key} 把最新成交价写成了常规收盘价，请按行情时点更正。", key=key)
                        )
                    elif quote_basis.displaced_news(line, context["trigger_news"], utcnow()):
                        reasons.append(
                            wording.say("{key} 把美东盘后的消息写到了次日，请按来源的纽约时间更正。", key=key)
                        )
                    else:
                        continue
                    codes.append("quote_" + part)
                    break
            if (
                context["risk_review"]["binary"]
                and (snapshot["market"] or {}).get("price")
                and not draft.outlook.shock
            ):
                reasons.append(
                    wording.say("重大事件须在 outlook.shock 写明解决、延期、失败三条路径和不利价格区间。")
                )
                codes.append("event_shock")
                found["requires_horizon_rewrite"] = True
            if (
                draft.outlook.shock
                and (spot := (snapshot["market"] or {}).get("price"))
                and draft.outlook.shock.price_high >= spot
            ):
                reasons.append(wording.say("不利跳空区间的上限须低于本次研判所用的股价。"))
                codes.append("event_shock")
                found["requires_horizon_rewrite"] = True
            found["event_gap"] = outlook.gap(ruled, (snapshot["market"] or {}).get("price"))
            for code, problems in (
                ("events", events),
                ("exits", exits),
                ("exit_buy", plan_rules.exit_buy_conflicts(ruled["plan"])),
            ):
                reasons.extend(problems)
                codes.extend([code] * len(problems))
            found["_rule_codes"] = codes
            # When the figures were read, and when the account was last read and found to agree.
            return found | {"numbers_as_of": numbers_at, "checked_at": checked_at}, reasons

        asked = await refresh_material() or material()
        first_receipt = None
        seconds = tokens = 0
        while True:
            restrictions: Restrictions = {}
            with timing.stage("model", tokens=None) as model_usage:
                analysis, receipt = await self._llm.answer(
                    Analysis,
                    user=asked,
                    draft_check=check_draft,
                    task="review" if trigger == "scheduled" else "analysis",
                    research=searching and reused is None and first_receipt is None,
                    **({"reused_research": reused} if reused and first_receipt is None else {}),
                    **(
                        {"refresh_material": refresh_material}
                        if take_news is not None and first_receipt is None
                        else {}
                    ),
                )
                model_usage.update(model=receipt.model, tokens=receipt.tokens or None)
            if not receipt.draft_verified:
                raise DraftRejected(wording.say("研判缺少发布前核对记录，未保存新计划。"))
            first_receipt = first_receipt or receipt
            seconds += receipt.seconds
            tokens += receipt.tokens
            receipt = receipt._replace(
                memo=first_receipt.memo,
                memo_at=first_receipt.memo_at,
                searches=first_receipt.searches,
                researcher=first_receipt.researcher,
                seconds=seconds,
                tokens=tokens,
            )
            result = guard(analysis)
            # A passage quoted from a source must have been read, and every marker in the text must
            # point at something that was in front of the analyst.
            # A memo used again keeps the check its pages had when it was written.
            page_checks = reuse_log.get("page_checks") or list(getattr(first_receipt, "page_checks", ()))
            result["research"] = cite.quoted(
                result["research"], receipt.memo, state=first_receipt.research_state, checks=page_checks
            )
            shown = [int(item["ref"][1:]) for item in (*context["trigger_news"], *context["recent_news"])]
            evidence = {section: context[key] for section, key in EVIDENCE.items() if context.get(key)}
            result, sources = cite.settle(
                result,
                news={f"n{row['id']}": row for row in self._store.news_by_ids(shown)},
                sections=set(evidence),
            )
            # A field containing only an invented citation may have become empty.
            try:
                Outlook.model_validate(cite.plain_all(result["outlook"]))
            except ValueError as exc:
                raise DraftRejected(wording.say("去掉引注后五日判断不完整，原计划保留。")) from exc
            # Where the rules changed the stance the model wrote, its prose still argues for the other one:
            # the page says so already, and a second reader would only repeat it.
            conflicts = (
                []
                if result.get("original_stance")
                else await check_consistency(self._jev, self._settings, self._store, symbol, result)
            )

            updated = await refresh_material()
            if updated is None:
                break
            # A dispatched prompt can't change. Keep the work in this draft and use the new
            # evidence to revise it before publishing, without repeating the web investigation.
            asked = (
                updated
                + first_receipt.memo
                + (
                    "\n\nWhat follows is the draft, not yet published. Check every part again by the latest "
                    "news in this material, update the judgments and the plan where they are affected, and "
                    "keep what still holds. The earlier research memo may not cover the added news.\n"
                    + json.dumps(
                        as_asked(analysis.model_dump(mode="json")), ensure_ascii=False, separators=(",", ":")
                    )
                )
            )
        # What became of the research step: an earlier memo used again, none asked for, or what the
        # run that did it reported (a receipt from before runs said so has nothing to report).
        research_state = (
            "reused"
            if reuse_log
            else "disabled"
            if not searching
            else getattr(first_receipt, "research_state", "")
        )
        with timing.stage("validation"):
            # Record the final input before condensing the option chain. The comparison uses the
            # same cutoff and supporting material for both readings of the report.
            evidence_key = outlook.evidence_key(material(), receipt.memo, receipt.advice)
            # Keep the analyst's preference apart from the executable uses. A custom prompt or
            # invented contract cannot turn this comparison into an order or a verified first choice.
            choice = analysis.plan.options.stock_replacement.strip()
            candidate = qualified.get(choice)
            if candidate and candidate not in replacement["candidates"]:
                replacement["candidates"] = [*replacement["candidates"], candidate]
            if checked_replacement is None:  # an alternate writer may return a pre-verified report
                sized = plan_rules.sized(
                    plan_rules.table(result["plan"]),
                    price=replacement.get("spot"),
                    account=account,
                    position=exposure["position"],
                    cap_pct=result["position_cap_pct"],
                    conviction=result["conviction"],
                )
                checked_replacement = replacement_for(
                    analysis,
                    result,
                    sized,
                    context["account_feasibility"],
                    context["working_equity_orders"] == [] and option_orders == [],
                )
            decision = checked_replacement
            # Do not file an unverified OCC value as the plan's first choice.
            result["plan"]["options"]["stock_replacement"] = decision["preferred"] or ""
            result["plan"]["replacement_review"] = decision
            # Keep receipts and examples on the dashboard, without copying megabytes of rows into
            # every plan/history response. The rows themselves went into the model input above.
            context["options"]["full_chain"] = {
                k: v for k, v in full_chain.items() if k not in ("rows", "columns")
            }

            market = snapshot["market"] or {}
            benchmark = self._research.quote(BENCHMARK)
            ticket = draft_order(
                {"stance": result["stance"], "conviction": result["conviction"], "analysis": result},
                quote=self._research.quote(symbol),
                market=snapshot["market"],
                account=self._research.account,
                position=snapshot["position"],
                policy=tuning if tuning is not None else DEFAULT_TUNING,
            )
            earlier = ((previous or {}).get("analysis") or {}).get("plan") or {}
            states = self._store.plan_states(previous["id"]) if "stop" in earlier else {}  # type: ignore[index]
            # What the reader had done about the last plan, and what had happened, stays true of this one.
            kept = plan_rules.carried(earlier, result["plan"], states) if "stop" in earlier else {}
            if previous and "stop" in earlier:
                position_checks.carry(previous["analysis"], result, states, kept)
                price_asks.carry(symbol, previous["analysis"], result, states, kept)
            places, standing = self._standing_orders(symbol, previous, result, states, kept)
            # How the reader chose to carry out a step goes on while the new plan still puts the
            # same choice before them, and is asked again where it does not (``plan.ways_kept``).
            ways, asked_again = (
                plan_rules.ways_kept(earlier, result["plan"], previous.get("plan_ways"))  # type: ignore[union-attr]
                if "stop" in earlier
                else ({}, [])
            )
        with timing.stage("save"):
            if split_at != self._store.split_hold(symbol) or (split_at and not (market or {}).get("price")):
                raise DraftRejected(wording.say("旧计划已暂停，请核实股数与报价后手动重新研判。"))
            if not same_account() or (checked_position is not None and position_state() != checked_position):
                raise DraftRejected(wording.say("研判期间账户或持仓已变更，请按最新持仓重新研判。"))
            versions = {
                item["ref"][1:]: item["version_id"]
                for item in context["trigger_news"]
                if item.get("version_id")
            }
            if not self._store.versions_current(versions):
                raise DraftRejected(wording.say("研判期间新闻原文有更新，请按最新版本重新研判。"))
            written = utcnow()
            # News collection can close earlier than memo writing or quotation checks.
            # A late memo must not mask a separate company disclosure during the run.
            clock = outlook.evidence_clock(context["as_of"], written, receipt.memo_at, page_checks)
            revisions = {item["ref"]: item.get("revision") for item in context["trigger_news"]}
            study = outlook.snapshot(
                result,
                previous,
                [item | {"revision": revisions.get(f"n{item['id']}")} for item in trigger_news],
                cutoff=clock,
                written=written,
                spot=market.get("price"),
                basis=context.get("quote_basis"),
                latest=self._research.quote(symbol),
                state=research_state,
                searches=len(receipt.searches),
                available=searching,
            )
            study["news_cutoff"] = context["as_of"]
            study["paired"] = {
                "material": evidence_key,
                "trigger": trigger,
                "cutoff": study["cutoff"],
                "advice_v1": result["stance"],
                "forecast_v1": [result["outlook"][key] for key in outlook.BANDS],
            }
            advisory_id = self._store.add_advisory(
                {
                    "symbol": symbol,
                    "created_at": iso(written),
                    "trigger": trigger,
                    "news_ids": [article["id"] for article in trigger_news],
                    "stance": result["stance"],
                    "conviction": result["conviction"],
                    "importance": result["importance"],
                    "headline": result["headline"],
                    "price": market.get("price"),
                    "benchmark_price": benchmark["price"] if benchmark else None,
                    "analysis": result,
                    "plan_ways": ways,
                    "context": {
                        **self._research.share_context(symbol, spot_quote),
                        "trigger_label": TRIGGERS.get(trigger, trigger),
                        "previous_stance": previous["stance"] if previous else None,
                        "news_versions": versions,
                        "observations": [
                            fact for item in context["trigger_news"] for fact in item["observations"]
                        ],
                        "input_coverage": context["coverage"],
                        "quote_basis": context.get("quote_basis"),
                        "study": study,
                        "draft_check": {
                            "passed": True,
                            "account_as_of": checked_at,
                            "numbers_as_of": numbers_at,
                        },
                        "data_mode": snapshot["data_mode"],
                        **({"consistency": {"conflicts": conflicts}} if conflicts else {}),
                        # The choices of way this plan did not inherit, each with the reason.
                        **({"ways": {"dropped": asked_again}} if asked_again else {}),
                        "research": {
                            "available": searching,
                            **({"state": research_state} if research_state else {}),
                            "searches": list(receipt.searches),
                            "model": receipt.researcher,
                            **({"memo_at": receipt.memo_at} if receipt.memo_at else {}),
                            **({"page_checks": page_checks} if page_checks else {}),
                            **reuse_log,
                        },
                        "cost": {"seconds": receipt.seconds, "tokens": receipt.tokens},
                        "advice": list(receipt.advice),  # advisors the analyst chose to consult, if any
                        "sources": sources,  # what each marker in the text points at
                        # The measured data as the analyst saw it, for the reader who asks "which number?".
                        "evidence": {
                            section: evidence[section] for section in KEPT_EVIDENCE if section in evidence
                        },
                        "signals": signals,
                        # The wider evidence in brief, kept whether or not the analyst was given it.
                        "wider": {"given": given, **noted(snapshot, moves)},
                        "holdability": snapshot["holdability"],
                        "position": snapshot["position"],
                        "market": {
                            key: market.get(key) for key in ("price", "change_pct", "volatility", "trend")
                        },
                        "expected_move": (snapshot["options"] or {}).get("expected_move"),
                        "ticket": ticket,
                        # What happened to the standing orders when this plan took over.
                        "standing": standing,
                        "valuation": snapshot["valuation"],
                        "news": [
                            {
                                "id": article["id"],
                                "title": article["title"],
                                "publisher": article["publisher"],
                                "published_at": article["published_at"],
                                "received_at": article.get("fetched_at"),
                                **(
                                    self._store.filing_clock(article["uid"])
                                    if article["source"] == "sec"
                                    else {}
                                ),
                                "url": article["url"],
                            }
                            for article in trigger_news
                        ],
                    },
                    "model": receipt.model,
                    "research_memo": receipt.memo,
                },
                places,
            )
            timing.saved(self._store, advisory_id)
            self._store.carry_plan_states(advisory_id, symbol, kept)
            self._store.set_news_status([article["id"] for article in trigger_news], "analyzed")
            # What this analysis learned becomes the starting point of the next one.
            self._dossier.learn(symbol, result["background_brief"], result["background_notes"], advisory_id)
        return self._store.advisory(advisory_id)  # type: ignore[return-value]

    @property
    def wider(self) -> bool:
        """Whether the analyst is given the wider evidence: how the business has been changing quarter
        by quarter, what goes on around the stock, the moves it made on its own. Where the reader has
        switched that off, all of it is still measured, shown on the page and kept with the advisory."""
        return self._settings is None or bool(self._settings["analysis"]["wider_evidence"])

    def moves(self, watch: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        """The stock's large moves of late, each with what was made public before it: an 8-K, or a
        material story of this stock's that is on file (``newsflow.explained``)."""
        raw = snapshot.get("moves") or []
        if not raw:
            return []
        # Asked for move by move, each for its own hours: the library lists the newest first, so one
        # request for the whole stretch, cut at any length, would leave the oldest moves of a stock
        # much written about with nothing - and "nothing found" is said of them only when that is so.
        news = [
            row
            for opened, shut in map(hours, raw)
            for row in self._store.search_news(
                symbol=watch["symbol"],
                min_importance=MATERIAL,
                since=iso(opened),
                until=iso(shut),
                limit=(self._settings["tuning"] if self._settings else DEFAULT_TUNING)["move_story_limit"],
            )
        ]
        # "Nothing found" takes both to have been looked through: this stock's news, collected since
        # it was watched, and its 8-Ks - known from where the list on file begins, and not at all
        # where the SEC did not answer for a company that files with it (no filings, though it has a
        # CIK). One that does not file there has no 8-Ks to look through, and is judged by its news.
        filings = snapshot["filings"]
        looked = bool(watch.get("added_at")) and (filings is not None or not watch.get("cik"))
        since = [stamp for stamp in (watch.get("added_at"), (filings or {}).get("disclosures_from")) if stamp]
        return explained(
            raw,
            disclosures=(filings or {}).get("disclosures") or [],
            news=news,
            covered_from=iso(max(map(parse_iso, since))) if looked else None,
        )

    def _builtin_research(self) -> bool:
        custom = self._settings["prompts"] if self._settings is not None else {}
        return all(prompts.state(name, custom) == "builtin" for name in ("analyst", "research"))

    async def _reuse_research(
        self, symbol: str, articles: list[dict[str, Any]], previous: dict[str, Any]
    ) -> tuple[ReusedResearch | None, dict[str, Any]]:
        jev = self._jev
        policy = self._settings["tuning"] if self._settings is not None else DEFAULT_TUNING
        clock_limits = {"max_hours": policy["reuse_hours"], "max_chain": policy["reuse_chain"]}
        if jev is None:
            return None, {}
        if len(articles) > policy["reuse_news"]:
            note_skip(self._jev, "research", "too_many")
            return None, {}
        asked, clock = None, None
        try:
            mode = jev.mode("research")
            if mode == "off":
                return None, {}
            if not self._builtin_research():
                note_skip(self._jev, "research", "custom_prompt")
                return None, {}
            if not memo_clock(previous, utcnow(), **clock_limits):
                # No memo was kept with that judgment, or it is too old or was used too often already.
                kept = previous["context"].get("research") or {}
                held = kept.get("available") and kept.get("memo_at")
                note_skip(self._jev, "research", "expired_memo" if held else "no_memo")
                return None, {}
            memo = self._store.advisory_research_memo(previous["id"])
            if not memo:
                note_skip(self._jev, "research", "no_memo")
                return None, {}
            state, questions = reuse_request(
                articles,
                previous | {"research_memo": memo},
                max_chars=policy["reuse_memo_chars"],
                max_news=policy["reuse_news"],
            )
            if state["prior_evidence_omitted"] or not state["prior_evidence"]["verified_findings"]:
                note_skip(self._jev, "research", "missing_evidence")
                return None, {}
            asked = await jev.ask("research", state, questions)
            clock = memo_clock(previous, utcnow(), **clock_limits)
            if asked is None or jev.mode("research") != mode:
                outcome = "unavailable"
            elif (
                clock
                and self._builtin_research()
                and reuse_verdict(asked.answers, cutoffs("research", asked))
            ):
                outcome = "applied" if mode == "on" else "shadow"
            else:
                outcome = "passed"
        except Exception:
            outcome = "unavailable"
        with suppress(Exception):
            jev.record("research", outcome, asked=asked, symbol=symbol)
        if outcome != "applied" or clock is None:
            return None, {}
        memo_at, hours, chain = clock
        hours = round(hours, 1)
        checks = (previous["context"].get("research") or {}).get("page_checks")
        return ReusedResearch(memo, hours), {
            "reused_from": previous["id"],
            "reused_hours": hours,
            "memo_at": memo_at,
            "reuse_chain": chain + 1,
            **({"page_checks": checks} if checks else {}),
        }

    def _standing_orders(
        self,
        symbol: str,
        previous: dict[str, Any] | None,
        result: dict[str, Any],
        states: dict[str, dict[str, Any]],
        kept: dict[str, dict[str, Any]],
    ) -> tuple[dict[int, tuple[str, str] | str], dict[str, list[dict[str, Any]]]]:
        """What becomes of the orders the reader confirmed in advance, now that the plan is rewritten.

        One whose step the new plan has again on the same terms goes on under it; any other is void
        (``plan.inherited`` says which, and why). Returned twice over: by the order's id, for the
        store to carry out as it saves the advisory, and in the reader's words, for the advisory to
        keep - they are told of every order that did not survive, whatever the news was worth.
        """
        earlier = ((previous or {}).get("analysis") or {}).get("plan") or {}
        plan, comparable = result["plan"], "stop" in earlier
        # The planned position is the ceiling for one stock scaled by conviction: how it compares now.
        before = previous["analysis"]["position_cap_pct"] * previous["conviction"] if comparable else 0  # type: ignore[index]
        resized = result["position_cap_pct"] * result["conviction"] / before if before else 1.0
        was = plan_rules.happened(earlier, states) if comparable else []
        now = plan_rules.happened(plan, kept)
        places: dict[int, tuple[str, str] | str] = {}
        said: dict[str, list[dict[str, Any]]] = {"kept": [], "void": []}
        armed = [order for order in self._store.standing(symbol) if order["status"] == "armed"]
        for order in reversed(armed):  # the oldest first: of two that claim one step, the first has it
            place: tuple[str, str] | str = wording.say(STANDING_REPLACED)
            if comparable and order["advisory_id"] == previous["id"]:  # type: ignore[index]
                place = plan_rules.inherited(order, earlier, plan, was=was, now=now, resized=resized)
            if place in places.values() and not isinstance(place, str):
                place = wording.say("新计划的这一步已经有另一条预授权")
            places[order["id"]] = place
            row = {key: order[key] for key in ("id", "condition")}
            row |= {"summary": describe_standing(order["ticket"])}
            if isinstance(place, str):
                said["void"].append(row | {"why": place})
            else:
                said["kept"].append(row)
        return places, said

    def _standing_plan(self, previous: dict[str, Any] | None) -> dict[str, Any] | None:
        """The last plan as it stands now: the steps live after what has happened since it was written."""
        plan = ((previous or {}).get("analysis") or {}).get("plan")
        if not plan or "stop" not in plan:
            return None
        return plan_rules.table(plan, plan_rules.happened(plan, self._store.plan_states(previous["id"])))  # type: ignore[index]

    def _previous_plan(self, previous: dict[str, Any] | None) -> dict[str, Any] | None:
        """The last plan as the model should see it: every step and event, and what has become of each."""
        plan = ((previous or {}).get("analysis") or {}).get("plan")
        if not plan or "stop" not in plan:
            return None
        states = self._store.plan_states(previous["id"])  # type: ignore[index]
        ways = previous.get("plan_ways")  # type: ignore[union-attr]
        return {"written_at": previous["created_at"]} | plan_rules.outline(plan, states, ways)  # type: ignore[index]

    async def _load_filing_text(self, articles: list[dict[str, Any]]) -> None:
        """Filings arrive as a form type only; read the document itself before judging it."""
        for article in articles:
            if (
                article["source"] == "sec"
                and article["url"]
                and (not article["content"] or len(article["content"]) == LEGACY_FILING_CHARS)
            ):
                try:
                    read_text = (
                        self._sec.primary_text if fact_history.is_502(article) else self._sec.filing_text
                    )
                    read = await read_text(article["url"])
                    if not read:
                        continue
                    article["content"] = read
                except SourceError as error:
                    if error.status == 403:
                        self._research.errors["sec_text"] = wording.say(
                            "SEC 拒绝提供公告正文：请在设置的“SEC 访问标识”中加入你的联系邮箱"
                        )
                    continue
                self._research.errors.pop("sec_text", None)
                self._store.set_news_content(article["id"], article["content"])

    async def signals(
        self,
        symbol: str,
        snapshot: dict[str, Any],
        trigger_news: list[dict[str, Any]],
        coverage: list[dict[str, Any]],
        trigger: str,
    ) -> dict[str, Any]:
        filings = snapshot["filings"] or {}
        run_up, filing_nearby = None, False
        if trigger_news:
            first_day = min(article["published_at"] for article in trigger_news)[:10]
            run_up = run_up_before(await self._research.bars(symbol), first_day)
            window = [
                (date.fromisoformat(first_day) + timedelta(days=offset)).isoformat()
                for offset in range(-2, 3)
            ]
            filing_nearby = any(day in window for day in filings.get("filing_days_8k", []))
        signals = manipulation_signals(
            articles=coverage,
            market=snapshot["market"],
            market_cap=snapshot["valuation"]["market_cap"],
            run_up=run_up,
            filings=filings,
            has_filing_nearby=filing_nearby,
            unexplained_move=trigger == "anomaly" and not trigger_news,
        )
        signals["run_up"] = run_up
        return signals

    async def _news_evidence(self, symbol, snapshot, trigger, news_ids):
        with timing.stage("preparation"):
            articles = self._store.news_by_ids(news_ids)
            # Several outlets retelling one event are corroboration, not extra events.
            leads = {
                article["cluster_id"]: self._store.story_lead(article["cluster_id"]) for article in articles
            }
            trigger_news = [lead for lead in leads.values() if lead]
        with timing.stage("sources"):
            await self._load_filing_text(trigger_news)
        with timing.stage("preparation"):
            coverage = [row for article in trigger_news for row in self._store.cluster(article["cluster_id"])]
            signals = await self.signals(symbol, snapshot, trigger_news, coverage, trigger)
        return articles, trigger_news, coverage, signals

    def _news_context(self, symbol, trigger_news, coverage):
        observed: dict[int, list[dict]] = {}
        ids = [row["id"] for row in trigger_news]
        for fact in self._store.news_facts(symbol, ids):
            observed.setdefault(fact["news_id"], []).append(fact)
        for article in trigger_news:
            records = observed.get(article["id"])
            if records and records[0]["digest"] != fact_history.digest(article):
                raise DraftRejected(wording.say("研判期间新闻原文有更新，请按最新版本重新研判。"))
        history = [
            row
            for row in self._store.company_facts(symbol)
            if row["news_id"] not in ids
            and not row["superseded"]
            and (row["stage"] != "report" or row["needs_review"])
        ]
        reporters: dict[int, list[str]] = {}
        for row in coverage:
            reporters.setdefault(row["cluster_id"], []).append(row["publisher"])
        recent = self._store.search_news(
            symbol=symbol,
            collapse=True,
            limit=-1,
            since=iso(
                utcnow()
                - timedelta(
                    days=(self._settings["tuning"] if self._settings else DEFAULT_TUNING)["recent_news_days"]
                )
            ),
        )
        return {
            "company_history": fact_history.material(history[:8]),
            "risk_review": outlook.risk_signals(trigger_news),
            "trigger_news": [
                {
                    "ref": f"n{article['id']}",
                    "revision": observed[article["id"]][0]["revision"] if article["id"] in observed else None,
                    "version_id": observed[article["id"]][0]["version_id"]
                    if article["id"] in observed
                    else None,
                    "observations": fact_history.material(observed.get(article["id"], [])),
                    "published_at": article["published_at"],
                    "published_et": quote_basis.eastern(article["published_at"]),
                    "received_at": article.get("fetched_at"),
                    **(self._store.filing_clock(article["uid"]) if article["source"] == "sec" else {}),
                    "publisher": article["publisher"],
                    "source_grade": wording.say(TIER_LABELS[article["tier"]]),
                    "title": article["title"],
                    "summary": article["summary_zh"] or article["summary"],
                    "excerpt": (article["content"] or "")[:FILING_TEXT_CHARS] or None,
                    "text_scope": (
                        "summary_only"
                        if not article["content"]
                        else "sec_document_or_exhibit_at_character_limit"
                        if article["source"] == "sec"
                        and len(article["content"]) in (FILING_TEXT_CHARS, LEGACY_FILING_CHARS)
                        else "sec_document_or_exhibit"
                        if article["source"] == "sec"
                        else "stored_source_excerpt_at_character_limit"
                        if len(article["content"]) >= FILING_TEXT_CHARS
                        else "stored_source_excerpt"
                    ),
                    "url": article["url"],
                    "importance": article["importance"],
                    "sentiment": article["sentiment"],
                    "also_reported_by": sorted(
                        {
                            name
                            for name in reporters.get(article["cluster_id"], [])
                            if name and name != article["publisher"]
                        }
                    ),
                }
                for article in trigger_news
            ],
            "recent_news": [
                {
                    "ref": f"n{row['id']}",
                    "day": row["published_at"][:10],
                    "publisher": row["publisher"],
                    "headline": row["title"],
                    "summary": row["summary_zh"] or row["summary"] or None,
                    "coverage": row["coverage"],
                    "importance": row["importance"],
                    "sentiment": row["sentiment"],
                }
                for row in recent
            ],
        }

    def _context(
        self,
        watch: dict[str, Any],
        snapshot: dict[str, Any],
        trigger: str,
        note: str,
        trigger_news: list[dict[str, Any]],
        coverage: list[dict[str, Any]],
        signals: dict[str, Any],
        previous: dict[str, Any] | None,
        moves: list[dict[str, Any]] | None = None,
        wider: bool = True,
    ) -> dict[str, Any]:
        """The evidence file handed to the model. Keys are English; every value is a measured fact.
        ``wider``: with the wider evidence (invariant 21), as the reader's setting stood when asked."""
        symbol = watch["symbol"]
        options = dict(snapshot["options"] or {})
        listed, price = self._research.chain(symbol), (snapshot["market"] or {}).get("price")
        if listed and price:
            options["chain_read_at"] = listed.get("at")
            options["chain_feed"] = listed.get("feed")
            options["chain"] = grid(listed["contracts"], price, market_day(), policy=self._settings["tuning"])
        fundamentals = dict(snapshot["fundamentals"])
        market, earnings = snapshot["market"], snapshot.get("earnings")
        setting = snapshot.get("setting") or {}
        if wider and market:
            # Beside the stock's own price action: its peers, its sector, the day's move set beside
            # theirs, the market they trade in, and the days it went its own way. One section, so that
            # a statement about any of it points at ``market``.
            market = market | {
                "peers": setting.get("peers"),
                "sector": setting.get("sector"),
                "theme": setting.get("theme"),
                "day": setting.get("day"),
                "backdrop": setting.get("market"),
                "moves": moves or [],
            }
        if not wider:
            fundamentals.pop("trends", None)
            earnings = earnings and {
                key: value for key, value in earnings.items() if key not in EARNINGS_WIDER
            }
        return {
            "as_of": iso(utcnow()),
            "price_data": PRICE_DATA[snapshot["data_mode"]],
            "quote_basis": snapshot.get("quote_basis"),
            "symbol": symbol,
            "company": {"name": snapshot["name"], **(snapshot["profile"] or {})},
            "reader_position": snapshot["position"]
            or (prompts.NOT_HELD if self._research.account else prompts.HOLDING_UNKNOWN),
            "reader_note": watch.get("note") or None,
            "trigger": {"kind": wording.say(TRIGGERS.get(trigger, trigger)), "detail": note or None},
            **self._news_context(symbol, trigger_news, coverage),
            "market": market,
            "options": options or None,
            "fundamentals": fundamentals,
            "valuation": snapshot["valuation"],
            "earnings": earnings,
            "filing_history": {
                k: v
                for k, v in (snapshot["filings"] or {}).items()
                if wider or k not in ("earnings_at", "disclosures", "disclosures_from")
            },
            "filing_signals_90d": {
                key: value for key, value in (snapshot["filings"] or {}).items() if key.endswith("_90d")
            },
            "holdability": snapshot["holdability"],
            "manipulation_signals": signals,
            "previous_advice": None
            if previous is None
            else {
                "at": previous["created_at"],
                "stance": wording.say(STANCES[previous["stance"]]),
                "headline": previous["headline"],
                "price_then": previous["price"],
                "conviction": previous["conviction"],
                "outlook": previous["analysis"].get("outlook"),
                "review_at": (previous["context"].get("study") or {}).get("review_at"),
            },
        }
