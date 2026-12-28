"""Build anonymous, full-length research records from the local archive.

No account, order, activity, settings or conversation table is readable here.
Select fields down to the leaves, then redact every free text fragment. Plan
state, prices paid and execution instructions aren't research. The separate
reader reconstructs the display of a plan in an empty Advisor.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .projection import SYMBOLS


# Primitives and lists of primitives only, unless an explicit child is specified.
def view(value: Any, fields: str = "", **children: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        return [view(child, fields, **children) for child in value]
    if not isinstance(value, dict):
        raise ValueError("expected record")
    result = {k: scalar(value[k]) for k in fields.split() if k in value}
    for key, select in children.items():
        if key in value:
            result[key] = select(value[key]) if callable(select) else view(value[key], select)
    return result


def scalar(value: Any) -> Any:
    if value is None or type(value) in (bool, str, int) or (type(value) is float and math.isfinite(value)):
        return value
    if isinstance(value, list):
        return [scalar(v) for v in value]
    raise ValueError("unexpected nested object")


def public_id(kind: str, number: int) -> int:
    """Stable display-only references. Don't expose the size of the original archive."""
    if type(number) is not int or number <= 0:
        raise ValueError("bad reference")
    return int.from_bytes(hashlib.blake2s(f"view-v2:{kind}:{number}".encode(), digest_size=6).digest(), "big")


LINE = "id kind price why weight_pct sell_pct after until basis"
BRANCH = "action alternative detail next strategy_id strategy_note strategy_state"
SOURCE = "kind label origin published_at publisher quote section source title url claim"
PERIODS = "5d 1m 3m 6m 1y 2y 3y 5y"
TREND = "ma20 ma50 ma200 label score"
VOLATILITY = "atr_pct average_gap_pct daily_sigma_pct gauge hv20_pct hv60_pct hv_long_pct hv_recent_pct"
VALUATION = "fcf_yield_pct market_cap pb pe ps"
MOVE = "days expiry high low pct"


def plan(value: Any) -> Any:
    return view(
        value,
        "summary change notes moved",
        entries=LINE,
        stop=LINE,
        targets=LINE,
        price_checks=LINE,
        options="buy_calls expiry protection sell_calls sell_puts stock_replacement why",
        # What the choice was checked against is the account: its shares, options, orders and budget.
        replacement_review="conditional_only preferred",
        checkpoints=lambda rows: view(
            rows,
            "id after at question what when if_yes if_no",
            source="kind due form period",
            check="metric op value",
            outcomes="evidence key label price_high price_low probability then",
        ),
        later=lambda row: view(row, entries=LINE, sells=LINE, stops=LINE, targets=LINE),
        decision_tree=lambda row: view(
            row,
            "instrument_choice origin root",
            nodes=lambda nodes: view(
                nodes, "date event evidence id if_unknown question when", yes=BRANCH, no=BRANCH
            ),
            strategies="id label kind name why",
        ),
    )


def analysis(value: dict) -> dict:
    result = view(
        value,
        "headline stance conviction importance horizon summary change_from_previous watch caveats "
        "background_brief guardrails original_stance stance_changed_from position_cap_table_pct",
        event="what new_information priced_in",
        short_term="bias range_pct reasoning window_days",
        outlook=lambda row: view(
            row,
            "beat_pct low_pp expected_pp high_pp stock_low_pct stock_high_pct "
            "discounted countercase falsifier review_sessions review_below review_above",
            shock="kind success delay failure price_low price_high",
        ),
        long_term="drivers potential risks thesis valuation_view",
        scenarios="name horizon_days narrative price_high price_low probability trigger",
        manipulation="confirm_by level model_risk red_flags risk rule_score verdict",
        if_wrong="exit_condition holdable reasoning worst_case",
        action="entry_high entry_low holders non_holders invalidation_price",
        research="claim quote source url",
        background_notes="date kind text",
        plan=plan,
        position_cap_basis="before_discounts_pct grade manipulation_factor minimum_cap_pct "
        "volatility_factor volatility_pct volatility_threshold_pct",
    )
    # Show only the general rule's ceiling, never the remaining personal budget.
    result["position_cap_pct"] = result.get("position_cap_table_pct")
    result["background_notes"] = [r for r in result.get("background_notes") or [] if r.get("kind") != "user"]
    result.setdefault("guardrails", [])
    return result


def _relative(obj: Any) -> Any:
    return view(obj, "chosen_by from_high_pct symbol trend vs_ma50_pct", excess_pct=PERIODS)


def peers(obj: Any) -> Any:
    value = view(
        obj,
        "chosen_by counted missing symbols correlation_6m median_vs_ma20_pct",
        above_ma20="count of",
        above_ma50="count of",
        excess_pct=PERIODS,
    )
    if value and isinstance(obj.get("kinds"), dict):
        value["kinds"] = {k: scalar(v) for k, v in obj["kinds"].items() if k in (value.get("symbols") or [])}
    return value


def market(obj: Any) -> Any:
    return view(
        obj,
        "price as_of change_pct history_from history_sessions prev_close rsi14",
        trend=TREND,
        volatility=VOLATILITY,
        returns_pct=PERIODS,
        return_from=PERIODS,
        range_52w="from_high_pct high low position_pct",
        levels="resistance support",
        relative="beta_1y correlation_1y excess_return_1m_pct excess_return_3m_pct",
        liquidity="dollar_volume_20d volume_ratio",
        peers=peers,
        sector=_relative,
        theme=_relative,
        moves="change_pct day disclosure excess_pct previous sigmas volume_ratio what",
        drawdown=lambda row: view(
            row,
            "episodes history_years max_1y_pct max_pct median_underwater_days",
            worst="depth_pct peak_day trough_day underwater_days",
        ),
        day=lambda row: view(
            row, "as_of live own_pct peers_median_pct sector_pct shared theme_pct", peers_same_way="count of"
        ),
        backdrop=lambda row: view(
            row,
            "as_of",
            credit_vs_treasuries_pct=PERIODS,
            equal_vs_cap_pct=PERIODS,
            small_vs_large_pct=PERIODS,
            indexes="from_high_pct return_1m_pct symbol trend vs_ma50_pct",
        ),
    )


def earnings(obj: Any) -> Any:
    return view(
        obj,
        "days_until last next_estimate",
        next_scheduled=lambda row: view(row, "date session source", elsewhere="date source session"),
        reactions=lambda row: view(row, "average_abs_pct count largest_abs_pct up", moves="change_pct day"),
        priced=MOVE,
    )


def fundamentals(obj: Any) -> Any:
    # cash, shares and equity *here* are SEC line items for the issuer.
    return view(
        obj,
        "available financial_sector cash current_ratio debt equity free_cash_flow_ttm gross_margin_pct "
        "net_cash net_income_ttm net_margin_pct operating_cash_flow_ttm operating_margin_pct period_end "
        "revenue_ttm revenue_yoy_pct runway_months share_change_yoy_pct shares reason",
        net_income_quarters="end value",
        revenue_quarters="end value",
        trends=lambda row: view(
            row,
            "available filed skipped reason",
            notable="detail key label quarters since",
            quarters="end gross_margin_pct gross_margin_yoy_pp inventory_days inventory_days_yoy_pct "
            "operating_margin_pct operating_margin_yoy_pp receivable_days receivable_days_yoy_pct "
            "revenue revenue_yoy_pct",
        ),
    )


def coverage(value: Any) -> Any:
    return view(
        value,
        "complete contracts_read expiry_count feed first_expiry issues last_expiry "
        "quote_timestamps read_at scope source two_sided_quotes",
        fields_present="ask bid delta gamma iv open_interest theta vega volume",
    )


def options(value: Any) -> Any:
    sold = "market_odds_pct premium_pct_of_price strike"
    bought = "cost_pct_of_price days expiry market_odds_pct strike"
    return view(
        value,
        "atm_iv_pct call_wall chain_feed chain_read_at contracts feed iv_history_days iv_rank "
        "iv_vs_realised ladder_basis max_pain max_pain_expiry mood put_call_oi put_call_volume put_wall "
        "skew_25d spot term_structure plan_candidate_status plan_candidate_reasons",
        expected_move=MOVE,
        expiries="atm_iv_pct days expiry move_pct",
        ladder="call put strike",
        full_chain=coverage,
        chain=lambda row: view(row, "columns", expiries="days expiry rows"),
        unusual="contract expiry iv_pct kind notional open_interest strike volume",
        overlay=lambda row: view(
            row,
            "collar_net_cost_pct_of_price sold_days sold_expiry",
            cash_secured_put=sold,
            covered_call=sold,
            protective_put=bought,
            long_call=bought + " breakeven for_time_pct_of_price",
        ),
        stock_replacement=lambda row: view(
            row,
            "calls_read qualified spot spot_as_of status",
            coverage=coverage,
            excluded="inconsistent_book missing_or_low_delta not_long_itm wide_spread",
            candidates=lambda rows: view(
                rows,
                "ask bid cash_retained_vs_100 contract days delta delta_shares exercise_cash expiry "
                "expiry_breakeven feed intrinsic_per_share iv_pct local_leverage open_interest "
                "premium_max_loss quote_at spread_dollars strike time_value volume",
                expiry_cases="call_pl shares_pl stock_price",
            ),
        ),
    )


def sources(obj: dict) -> dict:
    result = {}
    for ref, row in obj.items():
        if not re.fullmatch(
            r"(?:[nr]\d+|d:(?:market|options|fundamentals|valuation|earnings|filings|holdability|signals|background))",
            ref,
        ):
            continue
        if row.get("kind") not in {"data", "web", "news"} or row.get("section") in {
            "position",
            "account",
            "reader_position",
        }:
            continue
        selected = view(row, SOURCE)
        if row["kind"] == "news" and row.get("id"):
            selected["id"] = public_id("news", row["id"])
        result[ref] = selected
    return result


def holdability(obj: Any) -> Any:
    return view(obj, "data_complete grade label score warnings", factors="max name note score")


def signals(obj: Any) -> Any:
    return view(
        obj,
        "best_tier filing_backed level origin_groups publishers score",
        green_flags="label points",
        red_flags="label points",
        run_up="return_pct sessions sigmas volume_ratio",
    )


def _stamp(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _quote(basis: dict | None) -> dict:
    result = {}
    for name in ("latest_price", "last_confirmed_close", "previous_close"):
        row = (basis or {}).get(name)
        if not isinstance(row, dict):
            continue
        price = row.get("price")
        if type(price) not in (float, int) or not math.isfinite(price) or price <= 0:
            continue
        shown = {"price": price}
        key = "new_york_date" if name == "latest_price" else "date"
        day = row.get(key)
        if isinstance(day, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            try:
                shown[key] = date.fromisoformat(day).isoformat()
            except ValueError:
                pass
        if name == "latest_price":
            if _stamp(row.get("observed_at")):
                shown["observed_at"] = row["observed_at"]
                if row.get("phase") in (
                    "regular",
                    "pre_market",
                    "after_hours",
                    "overnight",
                    "closed",
                    "unknown",
                ):
                    shown["phase"] = row["phase"]
        elif key not in shown:
            continue
        for flag in ("confirmed", "is_latest_completed_session"):
            if type(row.get(flag)) is bool:
                shown[flag] = row[flag]
        result[name] = shown
    return result


def study(obj: dict) -> dict:
    # No personal research identifiers, previous private plan, source digests, or order actions.
    result = {key: obj[key] for key in ("cutoff", "review_at") if _stamp(obj.get(key))}
    result["changes"] = ["evidence"] if obj.get("changes") == ["evidence"] else []
    web = obj.get("web") or {}
    result["web"] = {
        k: web[k]
        for k in ("searches", "findings", "verified", "documents")
        if type(web.get(k)) is int and 0 <= web[k] <= 100_000
    }
    result["web"].update(
        {k: web[k] for k in ("available", "fresh", "reused", "incomplete") if type(web.get(k)) is bool}
    )
    return result


def context(obj: dict) -> dict:
    result = view(
        obj,
        "data_mode",
        news="id published_at publisher title url accepted_at received_at detected_at",
        study=study,
        quote_basis=_quote,
        sources=sources,
        # The question is an internal prompt. It may repeat private notes
        # or a reader's past decisions even when no account value appears.
        advice="advisor opinion",
        research="available searches state",
        observations="claim denied first_disclosed_at later_claim latest_stage legacy needs_review "
        "news_id occurred_on origin prior_claim prior_news_id prior_url published_at recall received_at "
        "relation sec_item stage url",
        input_coverage="distinct_trigger_stories filings_available quarters_net_income quarters_revenue "
        "recent_non_noise_stories recent_story_days spot_quote_at trigger_with_source_text wider_evidence",
        draft_check="numbers_as_of passed",
        holdability=holdability,
        market=market,
        expected_move=MOVE,
        valuation=VALUATION,
        signals=signals,
        evidence=lambda data: view(
            data,
            market=market,
            fundamentals=fundamentals,
            valuation=VALUATION,
            options=options,
            earnings=earnings,
            filings="counts_cover_90d insider_sale_notices_90d late_filings_90d offering_filings_90d",
        ),
        wider=lambda data: view(
            data,
            "given reported",
            peers=peers,
            theme=_relative,
            sector=_relative,
            day="as_of own_pct shared",
            moves="day disclosure excess_pct",
            notable="key quarters since",
        ),
    )
    for row in result.get("news") or []:
        row["id"] = public_id("news", row["id"])
        for key in ("received_at", "detected_at", "accepted_at"):
            if not _stamp(row.get(key)):
                row.pop(key, None)
    for row in result.get("observations") or []:
        for key in ("news_id", "prior_news_id"):
            if row.get(key):
                row[key] = public_id("news", row[key])
    return result


COLUMNS = {
    "advisories": "id symbol created_at trigger news_ids price benchmark_price analysis context model",
    "watchlist": "symbol",
    "analysis_jobs": "id symbol advisory_id queued_at state news_at alert_at",
    "analysis_attempts": "job_id number started_at queue_seconds state seconds model_seconds stages",
    "background_notes": "symbol date kind text advisory_id created_at archived_at id",
    "news_symbols": "news_id symbol",
    "news": "id title source publisher tier summary content url published_at fetched_at cluster_id status "
    "importance sentiment event_type summary_zh flags",
    "news_versions": "id news_id received_at published_at title origin url revision sec_item "
    "report_period legacy",
    "fact_claims": "version_id topic person role stage claim occurred_on uncertain recall denied",
}


def _allow(op: int, table: str, name: str, db: str, source: str | None) -> int:
    if not source:
        if op == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if op == sqlite3.SQLITE_READ and db == "main" and name in COLUMNS.get(table, "").split():
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def library(path: Path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        db.set_authorizer(_allow)
        yield db
    finally:
        db.close()


# What a report in Chinese still gives in another language: the words, name and link of a source, and
# the name of an indicator.
AS_GIVEN = frozenset({"quote", "source", "url", "metric"})
HAN = re.compile(r"[\u3400-\u9fff]")
LATIN = re.compile(r"[A-Za-z]{2,}")


def in_english(value: Any, field: str = "") -> bool:
    """Whether the analyst wrote any part of a report in English.

    A caller without bilingual review must leave out even an event carried
    over from an English report. The bilingual reviewer checks individual
    strings independently of this heuristic, including short and mixed text.
    """
    if isinstance(value, dict):
        return any(in_english(child, key) for key, child in value.items())
    if isinstance(value, list):
        return any(in_english(child, field) for child in value)
    if not isinstance(value, str) or field in AS_GIVEN or HAN.search(value):
        return False
    return len(LATIN.findall(value)) >= 3


def reports(db: sqlite3.Connection, *, bilingual: bool = False) -> list[dict]:
    # The isolated change reader only needs library(), not the analyst.
    from advisor.analyst import TRIGGERS

    records = []
    for symbol in SYMBOLS:
        if not db.execute("SELECT symbol FROM watchlist WHERE symbol=?", (symbol,)).fetchone():
            continue
        for row in db.execute(
            "SELECT id,symbol,created_at,trigger,news_ids,price,benchmark_price,analysis,context,model "
            "FROM advisories WHERE symbol=? ORDER BY id",
            (symbol,),
        ):
            data = analysis(json.loads(row["analysis"]))
            raw = json.loads(row["context"])
            source = context(raw)
            if source.get("study") and data.get("outlook"):
                from advisor.analytics import relative

                source["study"]["comparable"] = relative.observation(
                    {
                        "id": row["id"],
                        "symbol": symbol,
                        "trigger": row["trigger"],
                        "created_at": row["created_at"],
                        "stance": data["stance"],
                        "analysis": data["outlook"],
                        "context": raw["study"],
                    }
                )["comparable"]
            if source.get("data_mode") not in ("none", "live"):
                continue
            if not bilingual and (in_english(data) or in_english(source.get("advice"))):
                continue
            trigger = row["trigger"]
            source["trigger_label"] = TRIGGERS.get(trigger, "复评")
            name = row["model"].split(":")[-1].rsplit("/", 1)[-1]
            records.append(
                {
                    "id": public_id("analysis", row["id"]),
                    "symbol": symbol,
                    "created_at": row["created_at"],
                    "trigger": trigger if trigger in TRIGGERS else "review",
                    "news_ids": [public_id("news", i) for i in json.loads(row["news_ids"])],
                    "price": row["price"],
                    "benchmark_price": row["benchmark_price"],
                    "model": name
                    if re.fullmatch(r"(?:gpt|claude|gemini|qwen|deepseek|o[134])[\w.-]{0,56}", name, re.I)
                    else "",
                    "analysis": data,
                    "context": source,
                }
            )
    return sorted(records, key=lambda row: row["created_at"])
