"""Offline two-quarter comparisons. All issuers, filings, dates and choices are fictional."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_checkpoint_reviews import DUE, PRIOR, event, save
from test_checkpoint_reviews import app as app

from advisor.analytics import fundamentals, quarterly
from advisor.analytics.disclosures import Bundle
from advisor.checkpoint_evidence import EvidenceReader
from advisor.util import iso


def margin_question():
    return event(
        at=None,
        what="连续两季财报",
        question="连续两季都满足收入和毛利率条件吗？",
        when="从2030年6月起逐季记录，最早在2030年9月季度业绩披露后判断，首个可交易时段复核。",
        outcomes=[
            {
                "key": "a",
                "label": "营收和毛利率触线",
                "then": "暂停加仓",
                "evidence": "连续两个财季营收低于各自上年同期，扣除营业成本后 GAAP 毛利率均严格低于20%。",
            },
            {
                "key": "b",
                "label": "未同时触线",
                "then": "继续跟踪",
                "evidence": "至少一季营收同比持平或增长，或毛利率达到或超过20%。",
            },
        ],
    )


def sample_question():
    return event(
        at=None,
        what="核心成分公司财报",
        when="首次买入时固定前十大成分公司名单，此后每轮季度财报披露后在美东15:30核对。",
        question="是否有六家公司连续两个季度恶化？",
        outcomes=[
            {
                "key": "a",
                "label": "是",
                "then": "评估",
                "evidence": "至少六家连续两季单季净利润及单季经营活动现金流低于上年同期，经营利润持续恶化。",
            },
            {
                "key": "b",
                "label": "否",
                "then": "等",
                "evidence": "正式财报证明符合上述全部条件的公司不超过五家。",
            },
        ],
    )


def filings():
    reports = [
        {"end": "2030-06-30", "accession": "0000012345-30-000020"},
        {"end": "2030-09-30", "accession": "0000012345-30-000030"},
    ]

    def facts(values, *, ytd=False):
        entries = []
        for i, value in enumerate(values):
            year = 2029 + int(i >= 3)
            q = i % 3 + 1
            acc = reports[q - 2]["accession"] if i >= 4 else "0000012345-29-000001"
            entries.append(
                dict(
                    start=f"{year}-{1 if ytd else 3 * q - 2:02}-01",
                    end=f"{year}-{q * 3:02}-{31 if q == 1 else 30}",
                    accn=acc,
                    val=value,
                    form="10-Q",
                    fy=year,
                    fp=f"Q{q}",
                )
            )
        return {"units": {"USD": entries}}

    data = {
        "revenue": facts([120000] * 3 + [100000] * 3),
        "cost_of_revenue": facts([90000] * 3 + [80001] * 3),
        "net_income": facts([100] * 3 + [90] * 3),
        "operating_income": facts([110] * 3 + [95] * 3),
        "operating_cash_flow": facts([100, 220, 350, 200, 310, 430], ytd=True),
    }
    raw = {"cik": 12345, "facts": {"us-gaap": {fundamentals.FLOWS[k][0]: v for k, v in data.items()}}}
    return raw, reports, {"0000012345-29-000001", *(r["accession"] for r in reports)}


def test_margin_comparison_never_rounds_across_the_threshold_or_substitutes_a_missing_quarter():
    raw, reports, accepted = filings()
    rule = quarterly.requirement(margin_question())
    ready = quarterly.pair(raw, reports, rule, accepted)
    assert [r["period"] for r in ready] == ["2030Q2", "2030Q3"]
    assert all(q["margin_pct"] == 19.999 and q["below"] and q["revenue_down"] for q in ready)
    assert quarterly.conclude(rule, [{"cik": "12345", "quarters": ready}])["met"] is True
    raw["facts"]["us-gaap"]["CostOfRevenue"]["units"]["USD"][-1]["val"] = 80000
    assert not quarterly.pair(raw, reports, rule, accepted)[1]["below"]
    assert not quarterly.pair(raw, reports, rule, accepted - {reports[0]["accession"]})
    assert not quarterly.pair(raw, [reports[0], reports[1] | {"end": "2030-12-31"}], rule, accepted)
    assert not quarterly.pair(raw, reports, quarterly.Requirement("gross_margin", 20, "2030-09"), accepted)
    point = margin_question()
    point["outcomes"][1]["evidence"] = "营收同比持平或增长，或毛利率达到或超过30%。"
    assert not quarterly.requirement(point)


def test_fixed_issuer_count_uses_quarterly_cash_flow_not_ytd_or_duplicate_share_classes():
    raw, reports, accepted = filings()
    rule = quarterly.requirement(sample_question())
    pair = quarterly.pair(raw, reports, rule, accepted)
    assert [q["operating_cash_flow"] for q in pair] == [110, 120]
    assert [q["operating_cash_flow_prior"] for q in pair] == [120, 130]
    companies = [{"cik": str(i), "quarters": pair} for i in range(1, 11)]
    assert quarterly.conclude(rule, companies)["confirmed"] == 10
    assert not quarterly.conclude(rule, [*companies[:-1], companies[0] | {"cik": "0001"}])
    assert not quarterly.conclude(rule, companies[:-1])
    for company in companies[5:]:
        company["quarters"] = [pair[0] | {"operating_income_down": False}, pair[1]]
    assert quarterly.conclude(rule, companies)["met"] is None
    for company in companies[5:]:
        company["quarters"][0]["below"] = False
    assert quarterly.conclude(rule, companies)["met"] is False


async def test_constituents_follow_one_holding_across_replans_and_never_a_reentry(app, monkeypatch):
    point = sample_question()
    advisory = app.store.advisory(save(app, point))
    reader = app.reviews.reader
    app.research.broker = SimpleNamespace(name="demo")
    app.research.account = {"id": "demo", "paper": True}
    app.research.holdings = {"TEST": {"qty": 5}}
    app.store.observe_equities("demo", True, {"TEST"})
    snapshot = {"filled_at": iso(PRIOR), "snapshot": {"holdings": [{"code": "XYZ"}]}}
    app.store.cache_put(reader._entry_key(advisory, point), snapshot)
    second = point | {"id": "c2"}
    revised = app.store.advisory(save(app, second))
    assert reader.entry_list(revised, second) == snapshot
    app.store.observe_equities("demo", True, set())
    app.store.observe_equities("demo", True, {"TEST"})
    assert not reader.entry_list(revised, second)
    _, why = await reader.quarters.read(revised, second, DUE)
    assert "不用当前成分替代" in why
    app.research.broker = None


def test_a_cost_decline_is_not_a_management_explanation_or_a_quarter_end_match():
    b = Bundle("TEST", "2030Q3", period_end="2030-09-30")
    assert b.document_period("Results for the quarter ended September 30, 2030") == "2030Q3"
    assert not b.document_period("Q3 2030 results for the quarter ended June 30, 2030")
    b.readings["quarter_checks"] = {"metric": "operating_margin", "met": None}
    line = "Costs were higher for several reasons."
    b.add("release", "Issuer", "Example Q3 2030 results. " + line)
    b.finish(margin_question())
    assert "管理层" in b.supported(margin_question(), "a", [{"ref": "D1", "quote": line}])


async def test_edgar_to_approval_checks_report_identity_without_model_or_a_trade(app, monkeypatch):
    raw, reports, accepted = filings()
    point = margin_question()
    aid = save(app, point)
    reader = app.reviews.reader
    reader.gather = EvidenceReader.gather.__get__(reader)
    submissions = [
        dict(
            form="10-Q",
            reportDate=doc["end"],
            accessionNumber=doc["accession"],
            primaryDocument="filing.htm",
            acceptanceDateTime=iso(DUE - timedelta(days=90 * (1 - i))),
        )
        for i, doc in enumerate(reports)
    ]
    submissions.append(
        submissions[0] | {"accessionNumber": "0000012345-29-000001", "reportDate": "2029-09-30"}
    )
    monkeypatch.setattr(app.sec, "event_rows", AsyncMock(return_value=submissions))
    monkeypatch.setattr(app.sec, "facts", AsyncMock(return_value=raw | {"cik": 99}))
    calendar = AsyncMock(
        return_value=[
            (int((DUE - timedelta(hours=6)).timestamp()), int((DUE + timedelta(minutes=30)).timestamp()))
        ]
    )
    monkeypatch.setattr(app.research.history, "intraday_calendar", calendar, raising=False)
    interests = app.reviews.register(DUE)
    await app.reviews.discover(interests, DUE)
    assert not app.store.event_reviews(aid)
    reader.clear()
    app.sec.facts.return_value = raw
    await app.reviews.discover(interests, DUE)
    row = app.store.next_reviews(DUE)[0]
    await app.reviews.review(row, DUE)
    saved = app.store.event_reviews(aid)["c1"]
    result = saved["review"]
    assert result["verdict"]["answer"] == "a" and not result["applied"]
    proof = result["readings"]["quarter_checks"]["companies"][0]["quarters"]
    assert all(q["accession"] in accepted and q["url"].startswith("https://www.sec.gov/") for q in proof)
    assert not app.store.plan_states(aid)
    await app.reviews.approve("TEST", aid, "c1", "a", saved["fingerprint"], keep=True)
    await app.reviews.discover(app.reviews.register(DUE), DUE + timedelta(hours=2))
    assert not app.store.next_reviews(DUE + timedelta(days=1))
    assert not app.store.plan_states(aid)
    app.llm.structured.assert_not_called()


async def test_missing_original_entry_never_substitutes_todays_top_ten(app, monkeypatch):
    point = sample_question()
    aid = save(app, point)
    a = app.store.advisory(aid)
    app.research.broker = SimpleNamespace(name="stub")
    app.research.account = {"id": "fake", "paper": True}
    reader = app.reviews.reader
    company = AsyncMock()
    monkeypatch.setattr(reader.quarters, "company", company)
    app.store.cache_put(reader._entry_key(a, point), {"filled_at": iso(PRIOR), "snapshot": None})
    data, gap = await reader.quarters.read(a, point, DUE)
    assert not data and "不" in gap
    company.assert_not_called()
    app.research.broker = None
    app.llm.structured.assert_not_called()
