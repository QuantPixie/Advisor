"""Synthetic reporting, including fictional personnel changes. No network or brokerage."""

from datetime import timedelta

from conftest import article
from test_service import engine as engine

from advisor import fact_history
from advisor.store import Store
from advisor.util import iso, parse_iso, utcnow


async def test_old_event_new_disclosure_reaches_triage_analysis_drawer_and_assistant(engine, monkeypatch):
    store = engine.store
    old_day = iso(utcnow() - timedelta(days=200))
    first = article("old", "NVIDIA CEO resigns after affair", published_at=old_day)
    [before] = engine.newsroom._store_articles([first])
    assert before["status"] == "archived"
    store.add_news(
        article(
            "return",
            "NVIDIA CEO reinstated",
            status="archived",
            published_at=iso(utcnow() - timedelta(days=180)),
        )
    )
    [new] = engine.newsroom._store_articles(
        [
            article(
                "recent",
                "英伟达董事会称此前已接受黄仁勋辞职",
                summary="年薪调整至1美元，披露约1.89亿美元未归属股权奖励的损失。",
            )
        ]
    )
    assert new["status"] == "new"
    [judged] = await engine.newsroom.triage()
    assert judged["id"] == new["id"]
    trigger = store.news(new["id"])
    context = engine.analyst._news_context("NVDA", [trigger], store.cluster(new["id"]))
    old, pay = context["trigger_news"][0]["observations"]
    assert old["relation"] == "restatement" and old["latest_stage"] == "returned"
    assert old["first_disclosed_at"] == old_day and old["identity_uncertain"]
    assert pay["relation"] == "first_seen" and "1.89亿" in pay["claim"]
    drawer = await engine.story(new["id"])
    told = await engine.assistant.story(None, news_id=new["id"])
    assert drawer["facts"] == told["facts"]
    assert drawer["facts"][0]["prior_news_id"] == before["id"]
    assert "reinstated" in drawer["facts"][0]["later_claim"]


async def test_502_heading_is_not_an_action_and_current_pay_is_separate_from_recitals(engine, monkeypatch):
    store = engine.store
    first = store.add_news(article("first", "CEO Alice Smith resigned on November 11, 2025."))
    store.add_news(article("second", "CEO Alice Smith withdrew her resignation on November 23, 2025."))
    record = article(
        "sec:example",
        "SEC 8-K: directors or officers, personnel or compensation (5.02)",
        source="sec",
        publisher="SEC",
        status="triaged",
    )
    news_id = store.add_news(record)
    assert store.company_facts("NVDA")[0]["sec_item"] == "unknown"
    body = (
        "Item 5.02 Departure of Directors or Certain Officers; Election of Directors; "
        "Appointment of Certain Officers; Compensatory Arrangements of Certain Officers. "
        "(e) The board approved a new base salary of $1 for Alice Smith. "
        "As previously disclosed, CEO Alice Smith resigned. Item 9.01 Exhibits."
    )

    async def read_primary(url):
        return body

    monkeypatch.setattr(engine.sec, "primary_text", read_primary)
    await engine.analyst._load_filing_text([store.news(news_id)])
    pay, recap = store.news_facts("NVDA", [news_id])
    assert pay["sec_item"] == "compensation" and pay["stage"] == "compensation"
    assert recap["prior_news_id"] == first and recap["latest_stage"] == "rescinded"
    assert recap["relation"] == "restatement"
    assert fact_history.sec_502("Item 5.02 (b) CEO Alan Brown resigned.") == "personnel"
    assert fact_history.sec_502("Item 5.02 (e) salary of $1. CEO Alan Brown resigned.") == "mixed"


def test_versions_retain_old_text_and_used_judgment_without_future_information(store, monkeypatch):
    moment = parse_iso("2025-02-01T10:00:00Z")
    monkeypatch.setattr("advisor.store.utcnow", lambda: moment)
    item = article("same", "CEO Alex Chen resigned on 2025-01-30", published_at="2025-02-01T08:00:00Z")
    news_id = store.add_news(item)
    [fact] = store.company_facts("NVDA")
    assert fact["occurred_on"] == "2025-01-30" and fact["first_disclosed_at"] == item["published_at"]
    assert fact["received_at"] == iso(moment)
    old = {str(news_id): fact["version_id"]}
    used = store.add_advisory(
        {
            "symbol": "NVDA",
            "created_at": iso(moment),
            "trigger": "news",
            "news_ids": [news_id],
            "stance": "hold",
            "conviction": 60,
            "importance": 70,
            "headline": "Earlier reading",
            "analysis": {},
            "context": {"news_versions": old},
        }
    )
    store.set_news_status([news_id], "analyzed")
    moment += timedelta(days=3)
    body = "CEO Alex Chen resigned on 2025-01-30"
    store.set_news_content(news_id, body)
    assert store.news(news_id)["status"] == "new" and not store.versions_current(old)
    assert store.company_facts("NVDA")[0]["needs_review"]
    store.add_news(item | {"title": "CORRECTION: CEO Alex Chen did not resign"})
    store.add_news(item | {"title": "RETRACTED: Management report"})
    store.add_news(item)
    store.add_news(item | {"title": "RETRACTED: Management report"})
    facts = store.company_facts("NVDA")
    assert [row["relation"] for row in facts] == ["withdrawn", "corrected", "updated", "first_seen"]
    assert facts[0]["needs_review"] and facts[-1]["superseded"]
    assert facts[-1]["advisory_ids"] == [used]
    assert store.company_facts("NVDA", as_of="2025-02-01T09:59:59Z") == []
    [before] = store.company_facts("NVDA", as_of="2025-02-01T10:00:00Z")
    assert not before["superseded"] and before["version_id"] == fact["version_id"]


def test_revised_summary_reopens_a_report_once_even_when_the_title_is_unchanged(store):
    item = article("summary", "Quarterly filing", summary="Filing postponed.")
    news_id = store.add_news(item)
    store.set_news_status([news_id], "analyzed")
    store.refresh_news(item | {"summary": "Filing submitted."})
    assert store.news(news_id)["status"] == "new"
    store.set_news_status([news_id], "analyzed")
    store.refresh_news(item | {"summary": ""})
    store.refresh_news(item)
    assert store.news(news_id)["status"] == "analyzed"
    assert store.news(news_id)["summary"] == "Filing submitted."
    assert len({r["version_id"] for r in store.company_facts("NVDA")}) == 2


def test_denial_and_distinct_officers_and_filing_periods(store):
    first = store.add_news(article("one", "CEO Alex Chen resigned"))
    store.add_news(article("other", "CEO Chris Doe resigned"))
    store.add_news(article("two", "CEO Alex Chen did not resign"))
    denial = store.company_facts("NVDA", limit=1)[0]
    assert denial["relation"] == "contradiction" and denial["prior_news_id"] == first
    notice = store.add_news(
        article("late", "SEC NT 10-Q: late filing", source="sec", report_period="2025-06-30")
    )
    store.add_news(
        article("otherperiod", "SEC 10-Q: quarterly report", source="sec", report_period="2025-03-31")
    )
    store.add_news(article("now", "SEC 10-Q: quarterly report", source="sec", report_period="2025-06-30"))
    submitted, other = store.company_facts("NVDA", limit=2)
    assert submitted["relation"] == "development" and submitted["prior_news_id"] == notice
    assert other["relation"] == "first_seen"


def test_backfill_resumes_and_counts_shared_sources_once(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    db = Store(path)
    db.add_news(article("one", "CEO resigned", status="archived"))
    db.execute("DELETE FROM fact_claims")
    db.execute("DELETE FROM news_versions")
    db.close()
    for _ in range(2):
        db = Store(path)
        [row] = db.company_facts("NVDA")
        assert row["legacy"] and row["stage"] == "departed"
        db.close()
    reports = [
        article("A", "First"),
        article("B", "据路透社报道", publisher="Two"),
        article("C", "via Reuters", publisher="Three"),
        article("D", "Fourth", publisher="Other"),
    ]
    assert fact_history.source_count(reports) == 2
    assert fact_history.source_count([row | {"body_hash": "copied"} for row in reports]) == 1
