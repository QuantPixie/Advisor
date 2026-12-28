"""Synthetic research forecasts and sealed public results. No brokerage or real price data."""

from datetime import UTC, datetime

import pytest
from conftest import analysis, article
from pydantic import ValidationError
from test_quote_basis import basis, ny
from test_service import a_plan_for, planned
from test_service import engine as engine

from advisor.analytics import outlook, relative
from advisor.llm import DraftRejected
from advisor.schemas import Analysis, Outlook
from advisor.util import iso, parse_iso
from public_research.performance import build
from public_research.reports import analysis as project
from public_research.reports import context
from public_research.results import acknowledge, activate, check_record, receipts, results


def issue(**values):
    return analysis().outlook.model_dump() | values


SHOCK = {
    "kind": "deal",
    "success": "两方确认签约，核实监管批准。",
    "delay": "审批延迟，尚无法确认完成时间。",
    "failure": "发布终止协议公告，独立估值下调。",
    "price_low": 70,
    "price_high": 86,
}


@pytest.mark.parametrize(
    "change",
    [
        {"beat_pct": 101},
        {"beat_pct": -2},
        {"beat_pct": True},
        {"beat_pct": 0},
        {"beat_pct": 95},
        {"falsifier": "目前没有明确的失效条件。"},
        {"high_pp": float("nan")},
        {"expected_pp": 12},
        {"stock_low_pct": -101},
        {"low_pp": 0.1},
        {"stock_low_pct": 7},
        {"stock_high_pct": -8},
        {"review_sessions": 0},
        {"review_sessions": 6},
        {"review_below": 10, "review_above": 8},
        {"falsifier": "   "},
        {"countercase": "未知"},
        {"shock": SHOCK | {"price_low": 99}},
        {"shock": SHOCK | {"success": SHOCK["failure"]}},
    ],
)
def test_a_bad_forecast_is_rejected_instead_of_silently_adjusted(change):
    with pytest.raises(ValidationError):
        Outlook.model_validate(issue(**change))


def test_legacy_documents_have_no_forecast_and_a_new_analysis_requires_one():
    original = analysis().model_dump()
    original.pop("outlook")
    assert "outlook" not in project(original)
    with pytest.raises(ValidationError):
        Analysis.model_validate(original)


def test_a_gap_uses_the_plan_as_ruled_and_a_separate_entry_price():
    view = issue(shock=SHOCK)
    table = {"entries": [{"price": 82}, {"price": 90}], "stop": {"price": 78}}
    reading = outlook.gap({"outlook": view, "plan": table}, 100)
    assert (reading["entry"], reading["entry_risk"], reading["below_stop"]) == (90, "through", True)
    assert reading["low_pct"] == pytest.approx(-30)
    old = {"plan": table | {"checkpoints": [{"outcomes": [{"price_low": 80, "price_high": 92}]}]}}
    assert outlook.gap(old, 100)["entry_risk"] == "inside"
    assert outlook.gap(old, 100)["from_checkpoint"] and "outlook" not in old


def test_documents_are_not_searches_and_a_reused_or_broken_search_is_never_new():
    base = "https://www.sec.gov/Archives/edgar/data/123/000000012326000079/"
    urls = [base + "report.htm", base + "exhibit.htm", base + "0000000123-26-000079-index.htm"]
    findings = [{"url": url, "quote_status": "memo", "page_check": {"status": "page"}} for url in urls]
    findings.append(
        {"url": "https://unread.invalid", "quote_status": "unverified", "page_check": {"status": "page"}}
    )
    checked = outlook.sources(findings, "complete", 7, True)
    assert checked["verified"] == 3 and checked["documents"] == 1 and checked["fresh"]
    for state in ("reused", "failed", "interrupted", "disabled", ""):
        assert not outlook.sources(findings, state, 7, True)["fresh"]
    warnings = outlook.risk_signals([{"title": "Merger agreement withdrawn", "url": u} for u in urls])
    assert warnings["groups"] == 1 and warnings["binary"]


def test_early_review_and_scheduled_review_are_separate_from_official_verdicts():
    written = ny(24, 13)
    due = outlook.due(written, 1)
    assert parse_iso(due) == ny(28, 16, second=0)
    row = {
        "created_at": iso(written),
        "stance": "avoid",
        "analysis": {"outlook": issue(review_above=90)},
        "context": {
            "data_mode": "live",
            "study": {"review_at": due},
            "wider": {"peers": {"symbols": ["EX"], "counted": 1, "excess_pct": {"5d": -2}}},
        },
    }
    quote = {"as_of": iso(ny(28, 11)), "price": 92}
    checks = {
        "row": row,
        "now": ny(28, 12),
        "quote": quote,
        "mode": "live",
        "articles": [{"title": "Auditor resigns"}, {"title": "Material weakness in controls"}],
        "peers": {"symbols": ["EX"], "counted": 1, "excess_pct": {"5d": 1}},
    }
    reading = outlook.review(**checks)
    assert set(reading["reasons"]) == {"peers", "news", "review_above"}
    assert set(reading["risk"]["signals"]) == {"controls", "governance"}
    assert "due" in outlook.review(**(checks | {"now": ny(28, 17)}))["reasons"]
    assert "review_above" not in outlook.review(**(checks | {"quote": {"price": 92}}))["reasons"]
    assert outlook.review(**(checks | {"mode": "simulated"})) is None
    assert outlook.review(**(checks | {"row": row | {"split_at": due}})) is None
    assert "verdict" not in reading and "orders" not in reading


def test_new_quote_across_session_and_price_threshold_is_review_evidence_only():
    now = ny(28, 16, 10)
    tape = basis(ny(28, 15, 30))
    data = {"outlook": issue(review_below=120), "plan": {"entries": [{"price": 118}], "stop": {"price": 100}}}
    latest = {"as_of": iso(now), "price": 117}
    result = outlook.changed_quote(tape, latest, data, now)
    assert result["new_session"] and result["through"] == ["review_below", "entry"]
    assert not outlook.changed_quote(tape, latest, data, ny(28, 16, 1))


async def test_an_actual_analysis_locks_forecast_and_read_only_review(engine):
    row, _, _ = await a_plan_for(engine)
    study = row["context"]["study"]
    assert study["benchmark"] == "SPY" and study["sessions"] == 5 and study["coverage"] == 80
    assert study["changes"] == ["initial"]
    assert parse_iso(study["cutoff"]) <= parse_iso(row["created_at"]) < parse_iso(study["review_at"])
    assert row["analysis"]["outlook"]["beat_pct"] == 57
    assert "quote_basis" in row["context"] and '"quote_basis"' in engine.llm.prompts[-1]
    calls = len(engine.llm.calls)
    card = await engine.scorecard()
    assert card["assessment"]["eligible"] == 1 and card["assessment"]["pending"] == 1
    assert (await engine.stock(row["symbol"]))["research_review"]["due"] == study["review_at"]
    assert len(engine.llm.calls) == calls
    next_view = planned(row["price"])
    next_view.event.new_information = False
    engine.llm.reply = next_view
    revised = await engine.analyst.analyse(engine.store.watch(row["symbol"]), trigger="manual", news_ids=[])
    assert revised["context"]["study"]["changes"] == ["evidence"]
    assert engine.store.next_advisory_at(row["symbol"], row["id"]) == revised["created_at"]
    assert engine.store.advisory(row["id"])["analysis"]["outlook"] == row["analysis"]["outlook"]
    now = (await engine.scorecard())["assessment"]
    assert (now["n"], now["eligible"], now["updates"], now["windows"]) == (2, 2, 1, 1)


async def test_a_material_deal_forces_a_gap_case_and_the_verified_quote_is_checked(engine, monkeypatch):
    prior, _, _ = await a_plan_for(engine)
    watch = engine.store.watch("NVDA")
    news = engine.store.add_news(article("synthetic-news", "Merger agreement announced", event_type="mna"))
    snap = engine.research.snapshot

    async def evidence(*args, **kwargs):
        original = await snap(*args, **kwargs)
        return original | {"quote_basis": basis(ny(28, 18), quote={"close": 120})}

    monkeypatch.setattr(engine.research, "snapshot", evidence)
    calls = []

    async def check(schema, *, draft_check, **_):
        draft = planned(prior["price"])
        draft.summary = "今日收盘价为123.45美元。"
        for shock in (None, SHOCK):
            draft.outlook = Outlook.model_validate(issue(shock=shock))
            facts, reasons = await draft_check(draft)
            assert len(reasons) == len(facts["_rule_codes"])
            calls.append(facts)
        raise DraftRejected("offline")

    monkeypatch.setattr(engine.llm, "answer", check)
    with pytest.raises(DraftRejected, match="offline"):
        await engine.analyst.analyse(watch, trigger="news", news_ids=[news], web_research=False)
    assert "event_shock" in calls[0]["_rule_codes"] and calls[0]["requires_horizon_rewrite"]
    assert "event_shock" not in calls[1]["_rule_codes"]
    assert "quote_judgment" in calls[1]["_rule_codes"]
    assert engine.store.latest_advisory("NVDA")["id"] == prior["id"]


def at(day, hour=14):
    return int(datetime(2031, 3, day, hour, tzinfo=UTC).timestamp())


def daily(returns=(100, 104, 99, 103, 101, 102, 103)):
    return {
        name: [
            [f"2031-03-{day:02d}", 0, 0, 0, value]
            for day, value in zip((3, 4, 5, 6, 7, 10, 11), values, strict=True)
        ]
        for name, values in {"EX": returns, "SPY": [100] * 7, "SECT": [100] * 6 + [101]}.items()
    }


def call(key=1, **more):
    return {
        "id": key,
        "symbol": "EX",
        "written": at(3) + key,
        "stance": "reduce",
        "sector": "SECT",
        "prediction": [70, -1, 1, 3, -5, 6],
    } | more


def test_only_the_latest_forecast_in_a_window_counts_and_never_drop_an_abstention():
    rows = [call(prediction=[30, -4, -2, 1, -5, 6]), call(2), call(3, prediction=None)]
    value, detail = relative.evaluate(rows, daily(), at(12))
    assert value["missing"] == 1 and value["windows"] == 1
    assert (value["first"]["right"], value["last"]["right"], value["runs"]["n"]) == (0, 1, 2)
    last = value["last"]
    assert last["brier"] == pytest.approx(0.09)
    assert (last["covered"], last["stock_covered"], last["width_pp"]) == (1, 1, 4)
    assert value["bands"] == [{"low": 60, "n": 1, "probability": 70, "frequency": 100}]
    assert last["paired"]["baseline"]["signed_pp"] == pytest.approx(-2)
    assert last["paired"]["baseline"]["adverse_pp"] == pytest.approx(-4)
    assert last["paired"]["direction"]["adverse_pp"] == pytest.approx(-1)
    assert detail[2]["drawdown_pct"] == pytest.approx(100 * (99 / 104 - 1))
    assert [v[0] for v in detail[2]["path"]] == [1, 3, 5]
    abstain, _ = relative.evaluate([*rows, call(4, prediction=[50, -3, 0, 3, -5, 6])], daily(), at(12))
    assert abstain["last"]["judged"] == 0 and abstain["last"]["abstained"] == 1
    assert abstain["last"]["brier"] == 0.25 and not abstain["last"]["paired"]["n"]


def test_no_mixed_clocks_future_prices_gaps_or_cherry_picked_conflicts():
    item = call(confirmed=at(3, 22))
    with pytest.raises(ValueError):
        relative.evaluate([item, call(2)], daily(), at(12))
    value, detail = relative.evaluate([item], daily(), at(11))
    assert value["pending"] == 1 and value["last"]["n"] == 0
    assert detail[1]["from"] == "2031-03-04" and detail[1]["to"] == "2031-03-11"
    changed = call(2, confirmed=item["confirmed"], prediction=[49, -3, -1, 5, -5, 7])
    batch, _ = relative.evaluate([item, changed], daily(), at(12))
    assert batch["conflicts"] == 0 and batch["delayed"] == 2 and batch["last"]["n"] == 1
    # Both were confirmed after the close. The next window starts at 104 and ends at 103.
    assert batch["last"]["right"] == 1 and batch["first"]["right"] == 0
    changed["written"] = item["written"]
    report, _ = relative.evaluate([item, changed, call(3, confirmed=0)], daily(), at(12))
    assert report["conflicts"] == report["unconfirmed"] == 1 and not report["last"]["n"]
    bars = daily()
    bars["SPY"].append(bars["SPY"][3])
    assert relative.evaluate([item], bars, at(12))[0]["gaps"] == 1
    unpaired, _ = relative.evaluate([call(comparable=False)], daily(), at(12))
    assert unpaired["last"]["judged"] == 1 and not unpaired["last"]["paired"]["n"]


def test_public_forecast_is_frozen_before_outcomes_and_old_receipts_cannot_be_backfilled(tmp_path):
    folder = tmp_path / "clock"
    activate(folder, at(2))
    old = {"symbol": "AAPL", "id": 1, "stance": "hold", "created_at": iso(datetime.fromtimestamp(at(3), UTC))}
    first = results([old], {}, at(4), receipts(folder))["rows"]
    acknowledge(folder, first, at(4))
    new = old | {"prediction": call()["prediction"]}
    legacy = results([new], {}, at(5), receipts(folder))["rows"]
    assert legacy[0]["confirmed"] == at(4) and "prediction" not in legacy[0]
    acknowledge(folder, legacy, at(5))
    assert "predictions" not in receipts(folder)
    new["id"] = 2
    new["created_at"] = iso(datetime.fromtimestamp(at(6), UTC))
    pending = results([old, new], {}, at(7), receipts(folder))
    assert pending["rows"][1]["confirmed"] == 0
    check_record(pending, [old, new])
    acknowledge(folder, pending["rows"], at(7))
    document = results([new | {"id": 3}], {}, at(11), receipts(folder))
    assert document["rows"][0]["confirmed"] == at(7)
    for changed in (None, [71, -1, 1, 3, -5, 6]):
        with pytest.raises(ValueError, match="acknowledged"):
            results([new | {"prediction": changed}], {}, at(12), receipts(folder))
    with pytest.raises(ValueError, match="does not match"):
        check_record(document, [new | {"id": 3, "prediction": None}])


def test_public_review_exposes_no_private_inputs_and_a_conditional_touch_is_price_only():
    data = analysis().model_dump()
    data["plan"] = {"entries": [{"price": 100, "id": "b1", "why": "public level", "until": ["c1.a"]}]}
    data["outlook"]["secret_name"] = "private value"
    study = {"event_keys": ["private"], "changes": ["risk"], "web": {"searches": 3, "private": "private"}}
    public = project(data)
    ctx = context({"study": study, "position": {"shares": 500}, "data_mode": "live"})
    assert "private" not in str([public, ctx]) and "position" not in ctx
    rep = {
        "id": 1,
        "symbol": "AAPL",
        "trigger": "manual",
        "created_at": iso(datetime.fromtimestamp(at(3), UTC)),
        "stance": "accumulate",
        "price": 110,
        "analysis": public,
        "context": ctx,
    }
    tape = {
        "source": {"feed": "sip", "adjustment": "raw", "asof": at(11)},
        "start": at(2),
        "through": at(10, 21),
        "splits": {},
        "closes": {},
        "bars": {"AAPL": [[at(3, 16), 101, 106, 99, 103, 1]]},
    }
    _, stats, details = build([rep], {}, at(12), {}, tape)
    (line,) = details[1]["plan"]["entries"]
    assert line["status"] == "conditional" and line["price_at"] == at(3, 16)
    assert stats["history"]["all"]["plan_lines"] == {"conditional": 1}
    tape["source"]["adjustment"] = "all"
    _, _, details = build([rep], {}, at(12), {}, tape)
    assert "price_at" not in details[1]["plan"]["entries"][0]


def test_independent_runs_use_a_shared_pre_price_lock_and_expose_mismatches():
    from support.outlook_compare import freeze, score

    common = {
        "mode": "simulated",
        "symbol": "EX",
        "trigger": "news",
        "material": "b" * 64,
        "cutoff": "2031-03-03T13:00:00Z",
        "written": "2031-03-03T13:01:00Z",
    }
    a = common | {"case": "shared", "stance": "avoid"}
    b = common | {"case": "shared", "prediction": [75, -1, 3, 6, -5, 6], "written": "2031-03-03T13:07:00Z"}
    lock = freeze(
        [a, a | {"case": "other"}, a | {"case": "late"}, a | {"case": "different"}],
        [
            b,
            b | {"case": "late", "written": "2031-03-03T22:00:00Z"},
            b | {"case": "different", "material": "c" * 64},
        ],
        parse_iso("2031-03-03T14:00:00Z"),
    )
    assert lock["body"]["excluded"] == {"new_missing": 1, "clock": 1, "material": 1}
    result = score(lock, daily(), at(12))["scores"]
    assert result["last"]["paired"]["baseline"]["right"] == 0
    assert result["last"]["paired"]["direction"]["right"] == 1
    for day, key in (("2031-03-03T21:01:00Z", "late_lock"),):
        late = freeze([a], [b], parse_iso(day))
        assert late["body"]["excluded"] == {key: 1}
    different = freeze([a], [b | {"trigger": "manual"}], parse_iso("2031-03-03T14:00:00Z"))
    assert different["body"]["excluded"] == {"trigger": 1}
    with pytest.raises(ValueError):
        freeze([a, a], [b], parse_iso("2031-03-03T14:00:00Z"))
    lock["body"]["rows"][0]["prediction"][0] = 95
    with pytest.raises(ValueError, match="modified"):
        score(lock, daily(), at(12))


async def test_display_collects_only_settled_unadjusted_sip_and_honours_source_changes():
    from types import SimpleNamespace

    from advisor.display import settled_minutes

    calls = []

    class Market:
        name = "alpaca"
        quotes_verified = True
        matching_bars = True

        def __init__(self):
            self.feeds = {"stocks": "sip"}

        async def intraday_minutes(self, symbols, start, end):
            calls.append((symbols, start, end))
            bar = [110, 115, 100, 105, 1000]
            return {s: [[start - 60, *bar], [start, *bar], [end, *bar]] for s in symbols}

        async def stock_splits(self, symbols, start, end):
            return {}

        async def session_closes(self, symbol, dates):
            return [{"price": 100, "date": day.date().isoformat()} for day in dates]

    source = Market()
    service = SimpleNamespace(
        research=SimpleNamespace(market=source, history=source, market_revision=1, data_mode="live"),
        store=SimpleNamespace(watch=lambda s: {} if s == "AAPL" else None),
    )
    day = ny(28, 10).date()
    observed = await settled_minutes(service, ["AAPL"], day)
    assert calls[0][0] == ["AAPL", "SPY"] and observed["through"] == int(ny(24, 13, second=0).timestamp())
    assert len(observed["bars"]["AAPL"]) == 1
    source.feeds = {"stocks": "iex"}
    assert await settled_minutes(service, ["AAPL"], day) is None and len(calls) == 1
    source.feeds = {"stocks": "sip"}

    async def changed(*args):
        service.research.market_revision += 1
        return {}

    source.intraday_minutes = changed
    assert await settled_minutes(service, ["AAPL"], day) is None


def test_updates_still_compete_for_each_new_window_and_interval_endpoints_count():
    forecast = [62, -4, 1, 2, -4, 2]
    calls = [call(prediction=forecast), call(2, written=at(4), update=True, prediction=forecast)]
    scores, _ = relative.evaluate(calls, daily(), at(12))
    assert scores["last"]["n"] == scores["windows"] == 2 and scores["updates"] == 1
    assert scores["last"]["covered"] == scores["last"]["stock_covered"] == 2
    assert scores["runs"]["n"] == 1 and scores["spaced"]["n"] == 1
    for p in (0, 95):
        with pytest.raises(ValueError):
            relative.validate([p, *forecast[1:]])


def test_same_document_updates_price_range_and_official_corrections_are_new_information():
    from copy import deepcopy

    before = analysis().model_dump()
    after = deepcopy(before)
    after["event"]["new_information"] = False
    after["plan"]["moved"] = False
    after["outlook"]["beat_pct"] = 69
    changes = outlook.changes({"analysis": before}, after, [{"revision": "corrected"}])
    assert "fact" in changes and "forecast" in changes
    after["outlook"] = before["outlook"]
    after["plan"]["checkpoints"] = [{"id": "c1", "outcomes": [{"probability": 65}]}]
    assert "plan" in outlook.changes({"analysis": before}, after, [])
    for headline in ("Stocks slip as US weighs sanctions on Iran", "英伟达否认并购传闻"):
        risk = outlook.risk_signals([{"title": headline, "cluster_id": i} for i in (1, 2)])
        assert risk["groups"] == 1 and not risk["binary"]
    assert not outlook.gap({"outlook": {"shock": SHOCK | {"price_high": 105}}}, 100)
    assert (
        outlook.gap({"plan": {"entries": [{"id": "b2", "price": 90}]}, "outlook": {"shock": SHOCK}}, 100)[
            "entry"
        ]
        is None
    )


def test_strike_and_its_price_range_cannot_reappear_in_forecasts():
    from public_research.prose import Rules
    from public_research.thresholds import relative_exits

    raw = analysis().model_dump()
    raw["summary"] = "保护性看跌期权的行权价是95美元，跌破后按95美元交股。"
    raw["outlook"] = issue(review_below=95, shock=SHOCK | {"price_high": 95})
    raw["plan"] = {
        "entries": [],
        "stop": {"id": "s1", "price": 95, "why": "保护性看跌期权的行权价在95美元", "basis": "touch"},
    }
    record = {"symbol": "AAPL", "id": 1, "analysis": project(raw), "context": context({"data_mode": "live"})}
    rule = Rules()
    rule.numbers = set()
    display = rule.prepare(record)
    relative_exits(display, record)
    shown = display["analysis"]["outlook"]
    assert shown["review_below"] is None
    assert shown["shock"]["price_high"] is shown["shock"]["price_low"] is None
    assert outlook.gap(display["analysis"], 100) is None
    ctx = context(
        {
            "quote_basis": {"latest_price": {"price": 100, "observed_at": "private", "phase": "private"}},
            "news": [{"id": 1, "detected_at": "private"}],
            "study": {"web": {"searches": 1000001, "verified": -1}},
        }
    )
    assert "private" not in str(ctx) and ctx["study"]["web"] == {}


def test_withheld_and_legacy_plans_cannot_create_touches_or_break_the_edition():
    from public_research.performance import check_assessment

    def report(i, entry):
        return {
            "id": i,
            "symbol": "AAPL",
            "stance": "buy",
            "trigger": "manual",
            "created_at": iso(datetime.fromtimestamp(at(i + 2), UTC)),
            "analysis": {"plan": {"entries": [entry]}, "outlook": issue()},
            "context": {},
        }

    current = report(1, {"id": "b1", "price": 100, "why": "Wait for price"})
    old = report(3, {"price": 102})
    record, scores, details = build(
        [current, old], daily() | {"AAPL": daily()["EX"]}, at(12), {}, {}, interrupted={1}
    )
    assert details[1]["next"] is None and details[1]["replaced"] is None
    assert details[1]["plan"]["entries"][0]["gap_code"] == "version_hidden"
    assert details[3]["plan"]["entries"][0]["gap_code"] == "plan_unclear"
    assert scores["history"]["all"]["plan_lines"] == {"unknown": 2}
    check_assessment(scores, record["rows"])
    scores["history"]["all"]["last"]["right"] = 999
    with pytest.raises(ValueError, match="assessment"):
        check_assessment(scores, record["rows"])


async def test_during_review_new_risks_are_seen_once_and_corrections_are_not_lost(engine):
    from datetime import timedelta

    from advisor.util import utcnow

    row, _, _ = await a_plan_for(engine)
    start = utcnow() - timedelta(hours=1)
    row["context"]["study"].update(news_cutoff=iso(start), cutoff=iso(utcnow() + timedelta(minutes=1)))
    item = article("risk", "Auditor resigns", status="material", importance=91)
    number = engine.store.add_news(item)
    assert "news" in engine._research_review(row)["reasons"]
    version = engine.store.news_facts("NVDA", [number])[0]["version_id"]
    row["context"]["news_versions"] = {str(number): version}
    assert "news" not in engine._research_review(row)["reasons"]
    engine.store.add_news(
        item | {"title": "CORRECTION: audit report withdrawn", "published_at": iso(utcnow())}
    )
    assert "news" in engine._research_review(row)["reasons"]
    assert "event_keys" not in engine.advisory_shown(row)["context"]["study"]
    assert "paired" not in engine.advisory_shown(row)["context"]["study"]


def test_first_complete_minute_is_auxiliary_and_never_moves_to_a_later_print():
    from public_research.performance import Tape, _entry

    opening = at(3) + 30 * 60
    assert _entry(opening - 1) == opening
    assert _entry(opening) == opening + 60
    assert _entry(opening + 47) == opening + 60
    assert _entry(at(3, 21) - 30) == at(4) + 30 * 60
    row = call(confirmed=at(3), windows=[["2031-03-03", "2031-03-10", 2, 0, False], None, None])
    valid = [opening, 100, 101, 99, 101, 5]
    bars = {"EX": [valid], "SPY": [valid]}
    tape = {
        "source": {"feed": "sip", "adjustment": "raw", "asof": at(11)},
        "start": at(2),
        "through": at(10, 21),
        "splits": {},
        "closes": {"EX": {"2031-03-10": 105}, "SPY": {"2031-03-10": 103}},
        "bars": bars,
    }
    result = Tape(tape, at(12)).minute(row)
    assert result["start"] == opening and result["excess_pct"] == pytest.approx(2)
    for broken in (
        [],
        [valid, valid],
        [[opening + 60, *valid[1:]]],
        [[*valid[:5], 0]],
        [[opening, 100, 90, 99, 101, 5]],
    ):
        assert Tape(tape | {"bars": bars | {"SPY": broken}}, at(12)).minute(row) is None
    for split in ("2031-03-03", "2031-03-10", "invalid"):
        assert Tape(tape | {"splits": {"EX": split}}, at(12)).minute(row) is None
    assert Tape(tape, at(12)).minute(row | {"confirmed": None}) is None
    assert Tape(tape, at(12)).minute(row | {"confirmed": 0, "windows": []}) is None
    assert row["windows"][0][2:4] == [2, 0]
