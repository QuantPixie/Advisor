"""Offline regressions for disclosure reviews. All plans, dates and grants in these tests are fictional."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from advisor import checkpoint_reviews, planner, position_reviews, wording
from advisor.analytics import checkpoints, market_checks, plan
from advisor.analytics.disclosures import Bundle
from advisor.checkpoint_reviews import Reading
from advisor.config import Config
from advisor.engine import Engine
from advisor.llm import TASKS
from advisor.sources import SourceError
from advisor.store import Store
from advisor.util import MARKET_TZ, closes_early, iso

DUE = datetime(2031, 1, 3, 15, 30, tzinfo=MARKET_TZ)
PRIOR = DUE - timedelta(days=1)
QUOTE = "We anticipate stronger demand for the coming quarter."


def event(**overrides):
    return {
        "id": "c1",
        "after": [],
        "at": "2031-01-02",
        "what": "季度财报",
        "when": "1 月 2 日盘后公布，1 月 3 日美东 15:30 复核公司新闻稿。",
        "question": "公司是否预计需求走强？",
        "outcomes": [
            {"key": "a", "label": "走强", "then": "评估", "evidence": "业绩稿明确预计需求走强。"},
            {"key": "b", "label": "不变", "then": "继续等", "evidence": "业绩稿明确预计需求不变。"},
        ],
        "check": None,
        **overrides,
    }


def save(app, point, symbol="TEST", **extra):
    if not app.store.watch(symbol):
        app.store.add_watch(symbol, "Example", "0000012345")
    record = {
        "symbol": symbol,
        "created_at": iso(PRIOR - timedelta(hours=1)),
        "trigger": "manual",
        "news_ids": [],
        "stance": "hold",
        "conviction": 60,
        "importance": 70,
        "headline": "Example",
        "analysis": {
            "summary": "test",
            "position_cap_pct": 5,
            "plan": {
                "summary": "test",
                "change": "",
                "entries": [],
                "stop": None,
                "targets": [],
                "checkpoints": [point],
            },
        },
        "context": {"data_mode": app.research.data_mode},
        **extra,
    }
    return app.store.add_advisory(record)


@pytest.fixture
async def app(tmp_path, monkeypatch):
    monkeypatch.delenv("ADVISOR_ALPHA_TRANSCRIPTS", raising=False)
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://example.invalid", True))
    await engine.llm.close()
    from conftest import FakeLLM

    engine.planner._llm = engine.llm = FakeLLM()
    engine.planner.reviews = engine.reviews
    engine.settings.update(
        {"trading": {"standing_on_model": True}, "plan": {"checkpoint_mode": "both", "judge_by": "auto"}}
    )
    engine.planner._tell = AsyncMock()
    engine.planner.execute = AsyncMock(side_effect=AssertionError("review must not call the desk"))
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: DUE)
    monkeypatch.setattr(planner, "utcnow", lambda: DUE)
    engine.reviews.reader.gather = AsyncMock(return_value=bundle())
    engine.llm.structured = AsyncMock(return_value=reading())
    yield engine
    engine.planner.execute.assert_not_called()
    await engine.stop()


def bundle(text=QUOTE, issuer="TEST"):
    b = Bundle(issuer, "2031Q1")
    b.add("release", "Example", text, title="Example Q1 2031 results")
    b.finish(event())
    return b


def reading(answer="a", quote=QUOTE):
    return Reading(
        checks=[{"key": "a", "holds": "yes" if answer == "a" else "unknown"}],
        answer=answer,
        reasoning="example",
        rethink=True,
        quotations=[{"ref": "D1", "quote": quote}],
    )


def test_missing_evidence_checks_often_for_ten_minutes_then_backs_off_within_three_days():
    for minutes, seconds in [(0, 30), (9, 30), (10, 60), (59, 60), (60, 600)]:
        now = DUE + timedelta(minutes=minutes)
        assert checkpoint_reviews.next_read(DUE, now) == now + timedelta(seconds=seconds)
    assert checkpoint_reviews.next_read(DUE, DUE + timedelta(hours=72)) is None


def test_old_review_language_preserves_every_trade_condition_and_manual_authority():
    from advisor.analytics import plan

    row = {"then": "由读者人工核对原单，人工核实成交后手动卖出100股。须人工确认，不预授权。"}
    assert plan.review_response(row) == "核对原单，核实成交后手动卖出100股。须人工确认，不预授权。"
    assert row["then"].startswith("由读者人工核对")
    assert plan.review_response({"then": "不必人工复核。"}) == "不必人工复核。"


def test_earnings_route_for_legacy_quarterly_headlines_does_not_require_a_chinese_prompt():
    for subject in ("Quarterly results", "Q4 results and guidance", "业绩公告"):
        assert checkpoints.kind({"what": subject, "when": "After the close"}) == "earnings"
    assert not checkpoints.kind({"what": "Clinical trial results"})


def test_legacy_calendar_keeps_the_release_separate_from_the_reader_time():
    assert checkpoints.review_time(event(), PRIOR) == DUE
    assert checkpoints.review_time(event(at=None), None, written=PRIOR) == DUE
    assert (
        checkpoints.review_time(event(at=None, when="暂估1月3日美东15:30复核"), None, written=PRIOR) is None
    )
    assert checkpoints.review_time(event(when="美东16:30开电话会"), PRIOR) == PRIOR
    assert (
        checkpoints.review_time(event(when="盘后开会，当天15:30看盘时核对"), PRIOR.replace(hour=8)) == PRIOR
    )
    assert checkpoints.review_time(event(when="第二天15:30判断"), PRIOR) == DUE
    assert checkpoints.review_time(event(when="次日15:30人工核实"), PRIOR) == DUE
    assert checkpoints.review_time(event(when="当天收盘后复核"), PRIOR) == PRIOR.replace(hour=16, minute=5)
    assert (
        checkpoints.review_time(
            event(when="1月3日美东15:30复核"), datetime(2030, 12, 30, 9, tzinfo=MARKET_TZ)
        )
        == DUE
    )
    assert checkpoints.review_time(event(when="12月1日15:30看盘"), PRIOR) == PRIOR
    assert checkpoints.review_time(event(when="1月3日北京时间15:30复核"), PRIOR) == PRIOR
    assert checkpoints.review_time(event(review_at="2031-01-03 15:30", when="次日15:30判断"), PRIOR) == DUE
    assert iso(DUE).endswith("20:30:00Z")
    assert iso(DUE.replace(month=6)).endswith("19:30:00Z")


def test_only_the_review_clock_is_applied_after_an_undated_release():
    et = checkpoints.after_publication
    assert et(event(when="美东16:00公布，次日美东15:30复核"), PRIOR.replace(hour=16, minute=0)) == DUE
    assert et(event(when="14:00公布，15：30判断"), PRIOR.replace(hour=14, minute=0)) == PRIOR
    assert et(event(when="16:00 release. Review at 15:30 ET"), PRIOR.replace(hour=16)) == DUE
    assert et(event(when="16:00开电话会"), PRIOR) == PRIOR
    assert et(event(when="翌日15:30复查"), DUE) == DUE + timedelta(days=3)


@pytest.mark.parametrize(
    "when,day,hour,minute",
    [
        ("披露后即核对撤单条件，首个交易日15:30手动卖出。", 3, 16, 10),
        ("实际发布后第一个交易日开盘前核实。", 7, 9, 0),
        ("实际发布后首个正常交易时段复核。", 7, 9, 30),
        ("16:00发布，首个可操作交易日美东15:30人工核实。", 8, 15, 30),
        ("待披露后下一次美东15:30判断。", 8, 15, 30),
    ],
)
async def test_verified_release_clock_skips_a_holiday_and_a_short_session_but_not_an_immediate_check(
    app, monkeypatch, when, day, hour, minute
):
    point = event(at=None, when=when, fiscal_period="2031Q1")
    aid = save(app, point)
    published = DUE.replace(hour=16, minute=10)
    reader = app.reviews.reader
    reader._articles, reader._filings = AsyncMock(), AsyncMock()
    reader.releases = AsyncMock(
        return_value=[{"title": "Example reports Q1 2031 financial results", "published_at": iso(published)}]
    )

    def session(d, close):
        start = DUE.replace(day=d, hour=9, minute=30)
        return int(start.timestamp()), int(start.replace(hour=close, minute=0).timestamp())

    sessions = AsyncMock(return_value=[session(3, 16), session(7, 13), session(8, 16)])
    monkeypatch.setattr(app.research.history, "intraday_calendar", sessions, raising=False)
    await app.reviews._discover_one(app.store.advisory(aid), point, "TEST", published)
    assert app.store.event_reviews(aid)["c1"]["review_at"] == iso(
        DUE.replace(day=day, hour=hour, minute=minute)
    )
    assert sessions.await_count == int(day != 3)
    app.llm.structured.assert_not_called()


async def test_requested_review_of_successor_keeps_the_original_retry_limit(app, monkeypatch):
    monkeypatch.setattr(checkpoint_reviews, "MAX_READINGS", 1)
    aid = save(app, event())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    successor = save(app, event(at=None))
    app.llm.structured.return_value = reading("unclear")
    app.reviews.register(DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    assert app.reviews.visible(app.store.advisory(successor))["c1"]["status"] == "complete"
    app.reviews.register(DUE)
    assert not app.store.next_reviews(DUE)
    assert not app.store.event_reviews(successor)


@pytest.mark.parametrize("issue", ["", "party", "ambiguous", "motion", "docket", "subject", "truncated"])
async def test_an_unnumbered_ruling_needs_a_unique_case_and_full_matching_order(app, monkeypatch, issue):
    from advisor.pagereader import Page
    from advisor.sources import publications

    point = event(
        what="法院训练禁令裁定",
        when="罗德岛州联邦法院裁定后",
        at=None,
        question="法院是否限制 ExampleLabs 的模型训练？",
    )
    aid = save(app, point)
    reader = app.reviews.reader
    monkeypatch.setattr(reader, "web", lambda: True)
    html = (
        "<tr><td>01/03/2031</td><td>Civil Case No. 31-0123<br>State v. ExampleLabs Inc.</td>"
        '<td><a href="show_public_doc?2031cv0123-9">Order</a></td></tr>'
    )
    if issue == "ambiguous":
        html += html.replace("0123", "0456")
    body = "31-00123 State v. ExampleLabs. Order on AI model training. The motion is granted."
    if issue == "party":
        body = body.replace("ExampleLabs", "ExampleLabsPlus")
    if issue == "docket":
        body = body.replace("31-00123", "31-001234")
    if issue == "motion":
        body = body.replace("The motion is granted.", "We request the motion be granted.")
    if issue == "subject":
        body = body.replace("AI model training", "bonds")

    async def page(_, url):
        assert url.startswith(publications.RID) and "ExampleLabs" not in url
        if "Opinions" in url:
            return Page(url, html, False)
        assert issue != "ambiguous" and url.endswith("show_public_doc?2031cv0123-9")
        return Page(url, body, issue == "truncated")

    monkeypatch.setattr(publications, "publication", page)
    jobs = app.reviews.register(DUE)
    assert len(jobs) == 1
    await app.reviews.discover(jobs, DUE)
    a = app.store.advisory(aid)
    rows = await reader.orders(a, point, PRIOR, DUE)
    if issue:
        assert not rows and not app.store.next_reviews(DUE)
        assert "案号" in app.reviews.facts.state(aid, "c1")["detail"]
        return
    assert rows[0]["case"] == "1:31-cv-00123" and rows[0]["matched_by"] == "caption_and_order"
    assert app.store.next_reviews(DUE) and not app.reviews._safe(a, point, "a")
    assert not await reader.orders(a, point | {"when": "罗德岛法院案号1:31-cv-00005"}, PRIOR, DUE)
    assert not await reader.orders(a, point | {"when": "其他法院"}, PRIOR, DUE)
    assert not await reader.orders(a, point | {"when": "罗德岛法院案号2:31-cv-00123"}, PRIOR, DUE)


async def test_wire_disclosure_needs_the_right_subject_and_is_never_a_requested_sec_form(app, monkeypatch):
    point = event(what="电池进口成本公告", when="等正式公告", at=None)
    save(app, point)
    item = story() | {
        "title": "Example announces a change in battery imports",
        "content": "Example today announced higher imported battery costs. " + "x" * 620,
    }
    app.store.add_news(item)
    monkeypatch.setattr(app.newsroom, "feed", lambda name: object())
    reader = app.reviews.reader
    b = Bundle("TEST", "")
    await reader._articles(b, point, PRIOR, DUE)
    assert [d["kind"] for d in b.documents] == ["announcement"]
    form = point | {"source": {"form": "8-K"}}
    assert checkpoint_reviews.awaiting_source(form, b)
    b.finish(point)
    assert "申报表" in b.supported(form, "a", [{"ref": "D1", "quote": "higher imported battery costs"}])
    for other in (form, point | {"what": "自动驾驶的监管许可公告"}):
        b = Bundle("TEST", "")
        await reader._articles(b, other, PRIOR, DUE)
        assert not b.documents
    assert checkpoints.qualifying_filing(
        {"what": "自动驾驶公告"}, {"text": "Approval for robotaxi operations"}
    )
    assert checkpoints.qualifying_filing({"what": "融资变更公告"}, {"text": "Change to a credit facility"})
    app.store.refresh_news(item | {"title": "Law firm announces Example battery investigation"})
    await reader._articles(b, point, PRIOR, DUE)
    assert not b.documents


async def test_open_ended_filing_needs_a_genuinely_later_publication_for_a_new_review(app, monkeypatch):
    monkeypatch.setattr(checkpoint_reviews, "MAX_READINGS", 1)
    point = event(what="合同公告", when="等正式公告", at=None)
    aid = save(app, point)
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="", review_at=DUE)
    app.llm.structured.return_value = reading("unclear")
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    assert app.store.event_reviews(aid)["c1"]["status"] == "complete"
    assert app.store.scalar("SELECT count(*) FROM checkpoint_readings") == 1
    reader = app.reviews.reader
    reader._articles = AsyncMock()
    reader._filings = AsyncMock()
    reader.releases = AsyncMock(
        return_value=[{"title": "Example signs an agreement", "published_at": iso(DUE)}]
    )
    later = DUE + timedelta(hours=1)
    interests = app.reviews.register(later)
    assert len(interests) == 1
    await app.reviews.discover(interests, later)
    assert not app.store.next_reviews(later)
    reader.releases.return_value = [{"title": "Example replaces its agreement", "published_at": iso(later)}]
    await app.reviews.discover(interests, later)
    new = app.store.next_reviews(later)[0]
    assert new["attempts"] == 0 and new["review_at"] == iso(later)
    assert app.store.scalar("SELECT count(*) FROM checkpoint_readings") == 1


async def test_a_lapsed_confirmation_does_not_block_registration_even_before_housekeeping(app):
    aid = save(app, event())
    app.store.add_standing(
        {
            "symbol": "TEST",
            "advisory_id": aid,
            "step_id": "c1",
            "branch": "a",
            "account_id": "test",
            "paper": True,
            "ticket": {},
            "condition": "test",
            "expires_at": "2020-01-01T00:00:00Z",
        }
    )
    assert not app.store.review_has_order(aid)
    app.reviews.register(DUE)
    assert app.store.next_reviews(DUE)[0]["review_at"] == iso(DUE)


def test_a_plan_created_after_the_release_keeps_the_future_review_and_cross_issuer():
    events, _ = plan._events(
        [event(review_at="2031-01-03 15:30", issuer="ABC", fiscal_period="2031Q1")],
        PRIOR + timedelta(hours=2),
    )
    assert len(events) == 1 and events[0]["at"] == "2031-01-02"
    assert (events[0]["review_at"], events[0]["issuer"], events[0]["fiscal_period"]) == (
        "2031-01-03 15:30",
        "ABC",
        "2031Q1",
    )
    assert not plan.carried(
        {"checkpoints": events},
        {"checkpoints": [{**events[0], "issuer": "XYZ"}]},
        {"c1": {"status": "due", "verdict": {"answer": "a"}}},
    )
    assert checkpoints.issuer(event(what="美光季度财报"), "OTHER") == "MU"
    assert checkpoints.fiscal_period(event(what="示例 2031 财年第一季度财报")) == "2031Q1"


async def test_review_is_durable_across_restart_and_claimed_once(app, tmp_path):
    aid = save(app, event())
    assert app.store.schedule_review(
        aid, "c1", issuer="ABC", fiscal_period="2031Q1", requested=True, review_at=DUE
    )
    assert not app.store.schedule_review(
        aid, "c1", issuer="ABC", fiscal_period="2031Q1", requested=True, review_at=DUE
    )
    assert not app.store.next_reviews(DUE - timedelta(seconds=1))
    path = app.config.data_dir / "advisor.sqlite3"
    again = Store(path)
    try:
        row = again.next_reviews(DUE)[0]
        assert row["requested"] and row["issuer"] == "ABC"
        assert again.claim_review(row, DUE)
        assert not app.store.claim_review(row, DUE) and not app.store.next_reviews(DUE)
        assert again.next_reviews(DUE + timedelta(minutes=6))
    finally:
        again.close()


async def test_waiting_and_unclear_are_both_reviewed_once_on_the_same_clock(app):
    previous = {"answer": "unclear", "by": "模型", "reasoning": "not yet"}
    earlier = save(app, event())
    second = save(
        app,
        event(at=None, issuer="TEST", fiscal_period="2031Q1"),
        "OTHER",
        created_at=iso(PRIOR + timedelta(hours=2)),
    )
    app.store.mark_step(earlier, "TEST", "c1", status="due", due_at=iso(PRIOR), verdict=previous)
    app.reviews.register(PRIOR)
    assert not app.store.next_reviews(DUE - timedelta(seconds=1))
    assert {r["advisory_id"] for r in app.store.next_reviews(DUE)} == {earlier, second}
    await app.planner.tick()
    app.llm.structured.assert_not_called()
    await app.reviews.cycle()
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert app.llm.structured.await_count == 2
    for aid in (earlier, second):
        row = app.store.event_reviews(aid)["c1"]
        assert row["status"] == "complete" and row["attempts"] == 1
        assert row["started_at"] == iso(DUE) and row["next_check"] is None
        assert app.store.plan_states(aid)["c1"]["verdict"]["answer"] == "a"
        assert not row["review"]["verdict"]["rethink"]
        assert "text" not in row["review"]["documents"][0]
    assert app.store.event_reviews(earlier)["c1"]["review"]["previous"] == previous
    assert all(
        json.loads(c.kwargs["user"][c.kwargs["user"].index('{"symbol"') :])["issuer"] == "TEST"
        for c in app.llm.structured.await_args_list
    )
    app.reviews.register(DUE)
    assert not app.store.next_reviews(DUE + timedelta(days=1))


async def test_late_evidence_retries_only_with_changed_material_and_never_sends(app):
    aid = save(app, event())
    app.reviews.register(DUE)
    app.llm.structured.return_value = reading("unclear")
    for i in range(2):
        now = DUE + timedelta(minutes=10 * i)
        row = app.store.next_reviews(now)[0]
        await app.reviews.review(row, now)
    assert app.llm.structured.await_count == 1
    assert app.store.event_reviews(aid)["c1"]["status"] == "waiting_evidence"
    app.reviews.reader.gather.return_value = bundle("new facts " + QUOTE)
    app.llm.structured.return_value = reading()
    now = DUE + timedelta(minutes=20)
    await app.reviews.review(app.store.next_reviews(now)[0], now)
    assert app.llm.structured.await_count == 2
    assert [call.kwargs["task"] for call in app.llm.structured.await_args_list] == [
        "checkpoint_fast",
        "checkpoint",
    ]
    assert app.store.event_reviews(aid)["c1"]["status"] == "complete"
    assert app.store.plan_states(aid)["c1"]["verdict"]["answer"] == "a"


@pytest.mark.parametrize("ending", ["readings", "time", "late", "failing", "answered"])
async def test_a_review_without_an_answer_is_told_once_and_only_when_nobody_looks_any_more(
    app, monkeypatch, ending
):
    aid = save(app, event())
    app.reviews.register(DUE)
    app.llm.structured.return_value = reading("unclear")
    told, clock = app.planner._tell, DUE

    async def look(now, text=QUOTE):
        nonlocal clock
        clock = now
        app.reviews.reader.gather.return_value = bundle(text)
        (row,) = app.store.next_reviews(now)
        assert app.store.claim_review(row, now)
        await app.reviews._run({**row, "lease": iso(now + timedelta(minutes=5))}, (aid, "c1"))
        await asyncio.gather(*list(app._tasks))

    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: clock)
    await look(DUE)
    told.assert_not_called()  # it is looked for again: nothing for the reader to do
    if ending == "readings":
        for n in range(1, checkpoint_reviews.MAX_READINGS):
            told.assert_not_called()
            await look(DUE + timedelta(hours=n), f"{n} {QUOTE}")
    elif ending == "failing":
        app.reviews.reader.gather.side_effect = SourceError("example", "no answer")
        for n in range(1, 9):
            told.assert_not_called()
            await look(DUE + timedelta(hours=2 * n))
        assert app.store.event_reviews(aid)["c1"]["status"] == "failed"
    else:
        if ending == "answered":
            verdict = {"answer": "b", "by": "你", "reasoning": ""}
            app.store.mark_step(aid, "TEST", "c1", status="done", verdict=verdict)
        await look(DUE + timedelta(hours=73 if ending == "late" else 72))
    assert not app.store.next_reviews(DUE + timedelta(days=30))
    assert told.await_count == int(ending != "answered")
    if told.await_count:
        said = told.await_args.kwargs
        assert "证据不足" in said["title"] and any("自动查证已结束" in line for line in said["lines"])
        assert said["plan_step"] == "c1" and not said["prompt"]


@pytest.mark.parametrize(
    "phase", ["held", "skipped", "reader", "watch", "superseded", "remind", "indicator_only"]
)
async def test_review_never_overwrites_a_change_during_the_read(app, phase):
    aid = save(app, event())
    app.reviews.register(DUE)

    async def change(*args, **kwargs):
        if phase == "watch":
            app.planner.source_watched = lambda *_: True
        elif phase == "superseded":
            save(app, event(what="other"))
        elif phase == "remind":
            app.settings.update({"plan": {"checkpoint_mode": "remind"}})
        elif phase == "indicator_only":
            app.settings.update({"plan": {"judge_by": "indicators"}})
        else:
            app.store.mark_step(
                aid,
                "TEST",
                "c1",
                status="skipped" if phase == "skipped" else "due",
                verdict={"by": "你", "held": phase == "held", "answer": "b"},
            )
        return reading()

    app.llm.structured.side_effect = change
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    expected = "paused" if phase in ("remind", "indicator_only") else "superseded"
    assert app.store.event_reviews(aid)["c1"]["status"] == expected
    assert ((app.store.plan_states(aid).get("c1") or {}).get("verdict") or {}).get("answer") != "a"
    app.planner._tell.assert_not_called()


@pytest.mark.parametrize("same", [True, False])
async def test_pinned_read_follows_only_identical_criteria_otherwise_stays_a_report(app, same):
    aid = save(app, event())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    newer = save(
        app,
        event(
            at=None,
            question=event()["question"] if same else "different",
            when=event()["when"] if same else "date unknown",
        ),
    )
    app.reviews.register(DUE)
    row = app.store.next_reviews(DUE)[0]
    await app.reviews.review(row, DUE)
    receipt = app.store.event_reviews(aid)["c1"]["review"]
    assert receipt["applied"] == same
    assert receipt["advisory_id"] == (newer if same else aid)
    assert not app.store.plan_states(aid)
    assert bool(app.store.plan_states(newer)) == same


async def test_existing_source_watch_and_signed_orders_keep_original_scope(app, monkeypatch):
    aid = save(app, event())
    app.planner.source_watched = lambda *_: True
    app.reviews.register(DUE)
    assert not app.store.next_reviews(DUE)
    app.planner.source_watched = lambda *_: False
    monkeypatch.setattr(app.store, "review_has_order", lambda *_: True)
    app.reviews.register(DUE)
    assert not app.store.next_reviews(DUE)
    assert app.planner._due_at(event(), app.store.advisory(aid)) == PRIOR


async def test_close_checkpoint_rejects_live_quote_and_uses_only_the_requested_close(app):
    point = event(when="当天收盘后判断", check={"metric": "price", "op": "below", "value": 100})
    b = Bundle("TEST")
    assert (await app.reviews.judge({}, point, b, DUE))["answer"] == "unclear"
    b.readings["official_close"] = {"price": 99, "date": "2031-01-02", "source": "demo"}
    assert (await app.reviews.judge({}, point, b, DUE))["answer"] == "a"
    app.llm.structured.assert_not_called()


def test_compact_disclosure_schedule_fits_the_existing_wire_and_expands_at_rest():
    from advisor.schemas import PlanEvent, strict_schema

    assert not {"review_at", "issuer", "fiscal_period"}.intersection(strict_schema(PlanEvent)["properties"])
    point = event(at="2031-01-02 16:45|2031-01-03 15:30|EXM|2031Q1")
    saved, _ = plan._events([point], PRIOR)
    assert len(saved) == 1
    assert saved[0]["at"] == "2031-01-02 16:45"
    assert saved[0]["review_at"] == "2031-01-03 15:30"
    assert saved[0]["issuer"] == "EXM" and saved[0]["fiscal_period"] == "2031Q1"
    partial, _ = plan._events([event(at="||EXM|2031Q2", when="公布后核对")], PRIOR)
    assert partial[0]["at"] is None and partial[0]["issuer"] == "EXM"


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": "ABC"},
        {"fiscal_period": "2032Q1"},
        {"review_at": "2031-01-03 15:35"},
        {"source": {"kind": "sec_event", "form": "8-K"}},
    ],
)
async def test_same_prose_cannot_steal_a_different_issuer_quarter_clock_or_source(app, change):
    old = save(app, event())
    app.store.schedule_review(old, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    new = save(app, event(**change))
    app.reviews.register(PRIOR)
    assert app.store.event_reviews(new)["c1"]["requested"] == 0
    assert not app.reviews.visible(app.store.advisory(new))["c1"]["requested"]
    await app.reviews.review(app.store.event_reviews(old)["c1"], DUE)
    assert not app.store.event_reviews(old)["c1"]["review"]["applied"]
    assert not app.store.plan_states(new)


async def test_sources_checked_before_model_on_rewire_and_resume_afterwards(app):
    aid = save(app, event())
    app.reviews.register(PRIOR)

    async def changed(*args):
        app.reviews.reader.clear()
        return bundle()

    app.reviews.reader.gather.side_effect = changed
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    app.llm.structured.assert_not_called()
    row = app.store.event_reviews(aid)["c1"]
    assert row["status"] == "paused" and row["next_check"] and not app.store.plan_states(aid)
    app.reviews.reader.gather.side_effect = None
    await app.reviews.review(row, DUE + timedelta(minutes=10))
    assert app.store.event_reviews(aid)["c1"]["status"] == "complete"


async def test_timeout_after_persistence_cannot_reopen_or_overwrite_a_lease(app):
    aid = save(app, event())
    app.reviews.register(PRIOR)
    row = app.store.next_reviews(DUE)[0]
    assert app.store.claim_review(row, DUE)
    leased = {**row, "lease": iso(DUE + timedelta(minutes=5))}
    await app.reviews.review(leased, DUE)
    app.store.fail_review(leased, DUE + timedelta(minutes=1), DUE + timedelta(minutes=10))
    assert not app.store.record_review(leased, DUE, status="retry", again=DUE + timedelta(minutes=10))
    assert not app.store.next_reviews(DUE + timedelta(days=8))
    assert app.store.event_reviews(aid)["c1"]["status"] == "complete"
    assert app.store.plan_states(aid)["c1"]["verdict"]["answer"] == "a"


async def test_reading_timeout_has_a_separate_bounded_retry_budget(app):
    aid = save(app, event())
    app.reviews.register(PRIOR)
    app.reviews.reader.gather.side_effect = TimeoutError()
    row = app.store.next_reviews(DUE)[0]
    assert app.store.claim_review(row, DUE)
    await app.reviews._run({**row, "lease": iso(DUE + timedelta(minutes=5))}, (aid, "c1"))
    retry = app.store.event_reviews(aid)["c1"]
    assert retry["failures"] == 1 and retry["attempts"] == 0
    assert retry["next_check"] == iso(DUE + timedelta(minutes=3))
    assert not app.store.plan_states(aid)


async def test_quote_validation_runs_before_evidence_or_verdict_is_persisted(app):
    aid = save(app, event())
    app.reviews.register(PRIOR)
    app.llm.structured.return_value = reading(quote="Unsupported statement by the model.")
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    verdict = app.store.event_reviews(aid)["c1"]["review"]["verdict"]
    assert verdict["answer"] == "unclear" and not verdict["quotations"]


async def test_model_order_from_an_ancestor_branch_cannot_be_voided_by_a_reread(app, monkeypatch):
    aid = save(app, event())
    app.reviews.register(PRIOR)
    before = plan.moves

    def move_with_order(*args):
        return {**before(*args), "drops": [{"id": "s9", "kind": "stop"}]}

    monkeypatch.setattr(plan, "moves", move_with_order)
    monkeypatch.setattr(app.store, "review_has_order", lambda aid, step: step == "s9")
    app.planner._enact = lambda *args: pytest.fail("changed a signed step")
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    assert not app.store.event_reviews(aid)["c1"]["review"]["applied"]
    assert not app.store.plan_states(aid)


async def test_request_still_reports_if_an_earlier_machine_answer_exists_but_never_overwrites_it(app):
    aid = save(app, event())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    original = {"answer": "b", "by": "模型"}
    app.store.mark_step(aid, "TEST", "c1", status="due", verdict=original)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    result = app.store.event_reviews(aid)["c1"]["review"]
    assert result["verdict"]["answer"] == "a" and not result["applied"]
    assert app.store.plan_states(aid)["c1"]["verdict"] == original


async def test_official_feed_and_snapshot_bind_to_the_same_release_before_the_clock(app, monkeypatch):
    from advisor import checkpoint_evidence
    from advisor.sources import publications

    reader = app.reviews.reader
    earlier = DUE.replace(hour=7)
    at = DUE.replace(hour=8, minute=30)
    data = {
        "title": "美国核心 CPI 月率",
        "consensus": "0.2%",
        "actual": None,
        "article_id": "test",
        "published_at": iso(at),
    }
    monkeypatch.setattr(checkpoint_evidence, "utcnow", lambda: earlier)
    reader.web = lambda: True
    reader.moomoo = lambda: True
    reader.calendar = AsyncMock(return_value=[data])
    point = event(what="核心CPI月率")
    await reader.snapshot(point, "TEST", DUE.date(), earlier)
    doc = {
        "kind": "cpi",
        "text": "The index for all items less food and energy rose 0.3 percent.",
        "published_at": iso(at),
    }
    monkeypatch.setattr(publications, "macro", AsyncMock(return_value=[doc]))
    data.update({"actual": "0.3%", "consensus": "0.4%"})
    b = Bundle("TEST")
    await reader._macro(b, "cpi", DUE.date(), DUE)
    b.finish(point)
    assert b.readings["prior_consensus"][0]["consensus"] == "0.2%"
    assert b.readings["core_mom_pct"]["actual"] == 0.3
    data["article_id"] = "another"
    data["actual"] = None
    monkeypatch.setattr(checkpoint_evidence, "utcnow", lambda: DUE)
    await reader.snapshot(point, "TEST", DUE.date(), DUE)
    second = Bundle("TEST")
    await reader._macro(second, "cpi", DUE.date(), DUE)
    assert "prior_consensus" not in second.readings


async def test_forecast_after_first_publication_invalid_despite_reprint(app):
    from types import SimpleNamespace

    src = SimpleNamespace(earnings_readings=AsyncMock(return_value=[]))
    reader = app.reviews.reader
    reader.moomoo = lambda: src
    b = Bundle("TEST", "2031Q1")
    b.add("release", "Early", "Q1 2031 financial results", published_at=iso(PRIOR))
    b.add("release", "Reprint", "Q1 2031 financial results (wire)", published_at=iso(DUE))
    app.store.cache_put(
        "prior:earnings:TEST:2031Q1",
        {"calendar": {"period": "2031Q1"}, "observed_at": iso(PRIOR + timedelta(minutes=1))},
    )
    await reader._earnings(b, event(), PRIOR.date(), DUE)
    assert "prior_estimates" not in b.readings


async def test_holdings_anchor_is_observed_before_a_first_fill_and_not_reconstructed_later(app, monkeypatch):
    from types import SimpleNamespace

    from advisor import checkpoint_evidence

    point = event(at=None, when="首次买入时固定前十大成分公司名单", what="核心成分公司财报")
    aid = save(app, point)
    a = app.store.advisory(aid)
    app.research.broker = SimpleNamespace(name="demo")
    app.research.account = {"id": "demo", "paper": True}
    app.research.holdings = {}
    source = SimpleNamespace(
        top_holdings=AsyncMock(
            return_value={"as_of": iso(PRIOR), "holdings": [{"code": "XYZ", "weight_pct": 5}]}
        )
    )
    reader = app.reviews.reader
    reader.moomoo = lambda: source
    monkeypatch.setattr(checkpoint_evidence, "utcnow", lambda: DUE - timedelta(minutes=10))
    await reader.prepare_holdings(a, point, DUE - timedelta(minutes=10))
    monkeypatch.setattr(checkpoint_evidence, "utcnow", lambda: DUE)
    packet = {
        "event": "partial_fill",
        "order": {"side": "buy", "symbol": "TEST", "asset_class": "us_equity"},
        "timestamp": iso(DUE),
        "qty": 2,
        "position_qty": 2,
    }
    reader.remember_entry(packet | {"position_qty": 4})
    assert not reader.entry_list(a, point)
    reader.remember_entry(packet)
    saved = reader.entry_list(a, point)
    assert saved["snapshot"]["holdings"][0]["code"] == "XYZ"
    app.research.account = {"id": "another", "paper": True}
    assert not reader.entry_list(a, point)
    reader.remember_entry(packet)
    assert reader.entry_list(a, point)["snapshot"] is None
    app.research.broker = None


def story():
    return {
        "uid": "moomoo:story:55",
        "source": "moomoo",
        "publisher": "Business Wire",
        "symbols": ["TEST"],
        "published_at": iso(PRIOR),
        "title": "Example reports first quarter financial results FY2031",
        "content": ("Example reports first quarter fiscal 2031 financial results. " + "x" * 6010)[:6000],
        "status": "read",
    }


@pytest.mark.parametrize("before_model", [False, True])
async def test_correction_invalidates_snapshot_before_and_after_model(app, before_model):
    aid = save(app, event())
    app.reviews.register(DUE)
    item = story()
    app.store.add_news(item)
    current = app.store.disclosure_news("TEST", "2031", "2032")[0]
    app.reviews.reader.gather.return_value.documents[0].update(
        news_id=current["id"], version=current["version"]
    )

    def correct(*args, **kwargs):
        app.store.refresh_news({**item, "content": "Corrected: We withdraw the original forecast."})
        return reading()

    if before_model:
        correct()
    else:
        app.llm.structured.side_effect = correct
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    row = app.store.event_reviews(aid)["c1"]
    assert row["status"] == "retry" and row["attempts"] == 0
    assert row["next_check"] == iso(DUE + timedelta(minutes=1))
    assert app.llm.structured.await_count == int(not before_model)
    assert not app.store.plan_states(aid)
    app.planner._tell.assert_not_called()


@pytest.mark.parametrize("difference", ["", "publisher", "title", "published_at", "content", "uid", "rewire"])
async def test_unclip_only_the_same_news_without_a_new_trigger(app, monkeypatch, difference):
    save(app, event())
    item = story()
    app.store.add_news(item)
    before = app.store.disclosure_news("TEST", "2031", "2032")[0]
    feed = object()
    full = item | {"content": item["content"] + " " + QUOTE, "summary": "different teaser"}
    if difference and difference != "rewire":
        full[difference] = "different" + full[difference]
    monkeypatch.setattr(app.newsroom, "feed", lambda *_: feed)

    async def fetch(*args):
        if difference == "rewire":
            monkeypatch.setattr(app.newsroom, "feed", lambda *_: None)
        return [full, item | {"uid": "unrelated"}]

    call = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(app.newsroom, "recent_feed_articles", call)
    b = Bundle("TEST", "2031Q1")
    await app.reviews.reader._articles(b, event(), PRIOR, DUE)
    rows = app.store.disclosure_news("TEST", "2031", "2032")
    assert len(rows) == 1 and (rows[0]["version"] == before["version"]) == bool(difference)
    assert rows[0]["content"] == (item["content"] if difference else full["content"])
    assert app.store.news(before["id"])["status"] == "read"
    if not difference:
        assert b.documents[0]["text"].endswith(QUOTE) and not b.documents[0]["clipped"]
    call.assert_awaited_once()


async def test_requested_preview_keeps_metadata_without_judging_or_moving_clock(app, monkeypatch):
    aid = save(app, event())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    now = DUE - timedelta(hours=18)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    for _ in range(2):
        await app.reviews.discover([], now)
    row = app.store.event_reviews(aid)["c1"]
    assert row["next_check"] == row["review_at"] == iso(DUE) and not row["started_at"]
    preview = app.store.cache_get(app.reviews.preview_key(row))
    assert preview["issuer"] == "TEST" and "text" not in preview["documents"][0]
    assert not app.store.plan_states(aid) and not row["review"]
    app.reviews.reader.gather.assert_awaited_once()
    app.llm.structured.assert_not_called()
    app.planner._tell.assert_not_called()
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    app.llm.structured.assert_awaited_once()
    assert app.store.event_reviews(aid)["c1"]["status"] == "complete"


async def test_two_checks_share_main_call_and_a_later_analyst_call_cannot_replace_it(app):
    from types import SimpleNamespace

    reader = app.reviews.reader
    reader.web = lambda: True
    reader._transcripts_on = True
    intro = "Welcome to Example's first quarter fiscal 2031 earnings call. "
    content = intro + "Statement. " * 500
    rows = [
        {"speaker": "Example", "title": "CEO", "content": content},
        {"speaker": "Operator", "title": "Operator", "content": "Our first question comes from Pat."},
        {"speaker": "Pat", "title": "Analyst, Example", "content": "Are sales up?"},
        {"speaker": "Example", "title": "CEO", "content": "We had a good quarter."},
        {"speaker": "Operator", "title": "Operator", "content": "This concludes the call."},
    ]
    second = [{**rows[0], "content": "Post earnings analyst call. " + content}, *rows[1:]]
    fetch = AsyncMock(side_effect=[rows, second, second])
    reader._alpha = SimpleNamespace(transcript=fetch)
    point = event(what="电话会")
    first = Bundle("TEST", "2031Q1")
    sibling = Bundle("TEST", "2031Q1")
    await asyncio.gather(
        reader._transcript(first, point, staging=True), reader._transcript(sibling, point, staging=True)
    )
    assert first.complete("call") and sibling.complete("call") and fetch.await_count == 1
    due = Bundle("TEST", "2031Q1")
    await reader._transcript(due, point)
    assert due.complete("call") and due.complete("analyst_call") and fetch.await_count == 2
    reader.clear()
    replaced = Bundle("TEST", "2031Q1")
    await reader._transcript(replaced, point)
    assert not replaced.complete("call") and replaced.complete("analyst_call")


async def test_replaced_timers_cannot_delay_current_review_or_copy_old_judgment(app, monkeypatch):
    earlier = save(app, event())
    other = save(app, event(issuer="TEST", fiscal_period="2031Q1"), "OTHER")
    for aid in (earlier, other):
        app.store.schedule_review(
            aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True
        )
    stale = save(app, event(fiscal_period="2031Q1", question="different"))
    app.reviews.register(PRIOR)
    newer = save(app, event(fiscal_period="2031Q1", question="the new question"))
    app.reviews.register(PRIOR)
    now = DUE - timedelta(hours=18)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    await app.reviews.discover([], now)
    assert app.reviews.reader.gather.await_count == 2
    current = app.store.event_reviews(newer)["c1"]
    assert not current["requested"]
    assert app.store.cache_get(app.reviews.preview_key(current))["issuer"] == "TEST"
    app.llm.structured.assert_not_called()
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: DUE)
    await app.reviews.cycle()
    assert app.store.event_reviews(stale)["c1"]["status"] == "superseded"
    assert app.store.event_reviews(newer)["c1"]["started_at"] == iso(DUE)
    await asyncio.gather(*list(app._tasks))
    assert app.llm.structured.await_count == 3
    assert not app.store.event_reviews(earlier)["c1"]["review"]["applied"]
    for aid in (other, newer):
        assert app.store.event_reviews(aid)["c1"]["review"]["applied"]


@pytest.mark.parametrize(
    "first,has_call,always_manual,apply",
    [
        (True, True, False, True),
        (False, True, False, False),
        (True, False, False, False),
        (True, True, True, False),
    ],
)
async def test_explicit_takeover_on_missing_documents_is_preserved(
    app, first, has_call, always_manual, apply
):
    when = "当天15:30核对完整业绩稿和电话会问答，材料仍不完整则等待，待取得完整原文后人工复核。"
    point = event(when="必须人工复核" if always_manual else when, at="2031-01-03 15:30")
    aid = save(app, point)
    app.reviews.register(DUE)
    if has_call:
        docs = app.reviews.reader.gather.return_value
        docs.add("call", "Example", "First quarter fiscal 2031 earnings call.")
        docs.finish(point)
    row = app.store.next_reviews(DUE)[0]
    if not first:
        row["attempts"] = 1
    await app.reviews.review(row, DUE)
    assert app.store.event_reviews(aid)["c1"]["review"]["applied"] == apply
    if not has_call:
        pending = app.store.event_reviews(aid)["c1"]
        assert pending["status"] == "waiting_evidence" and pending["attempts"] == 0
        assert not app.planner.pending()
        app.llm.structured.assert_not_called()


@pytest.mark.parametrize(
    "when",
    [
        "待完整财报及电话会材料到齐后复核。",
        "业绩稿与电话会完整问答齐备后复核",
        "以正式财报及电话会为准，在披露后的首个可操作交易日复核。",
        "业绩公告、下一季度指引和电话会材料到齐后，等首个正常交易时段复核。",
        "After both the earnings release and the earnings call.",
    ],
)
async def test_both_publications_required_by_the_clock_leave_the_fast_read_for_the_second_source(
    app, when, monkeypatch
):
    point = event(at="2031-01-03 15:30", when=when)
    aid = save(app, point)
    app.reviews.register(DUE)
    docs = app.reviews.reader.gather.return_value
    docs.add("analyst_call", "Example", "First quarter fiscal 2031 analyst call.")
    docs.finish(point)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    app.llm.structured.assert_not_called()
    assert not app.store.plan_states(aid) and not app.planner.pending()
    now = DUE + timedelta(seconds=30)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    docs.add("call", "Example", "First quarter fiscal 2031 earnings call.")
    docs.finish(point)
    await app.reviews.review(app.store.next_reviews(now)[0], now)
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"
    assert app.store.event_reviews(aid)["c1"]["review"]["verdict"]["answer"] == "a"


def test_later_outcome_cannot_skip_an_earlier_qa_only_condition():
    point = event(when="业绩稿或电话会原文均可")
    point["outcomes"][0]["evidence"] = "主场问答明确确认该事项"
    proof = [{"ref": "D1", "quote": QUOTE}]
    assert not bundle().missing_publication(point)
    assert "问答" in bundle().supported(point, "b", proof)
    point["outcomes"][0]["evidence"] = "业绩稿或主场问答明确确认该事项"
    assert not bundle().supported(point, "b", proof)


@pytest.mark.parametrize("latest", [True, False])
async def test_flow_calendar_and_source_are_both_explicit_before_looking_back(app, monkeypatch, latest):
    from types import SimpleNamespace

    from advisor.sources import publications

    reader = app.reviews.reader
    reader.web = lambda: True
    reader._soso_key = "fixture"
    history = SimpleNamespace()

    async def quotes(symbol, day, now):
        return [{"date": (day - timedelta(days=n)).isoformat(), "price": 50} for n in (1, 0)]

    history.regular_closes = AsyncMock(side_effect=quotes)
    monkeypatch.setattr(app.research, "history", history)
    soso = AsyncMock(
        return_value=[{"date": "2031-01-01", "net_flow": 4}, {"date": "2031-01-02", "net_flow": 6}]
    )
    other = AsyncMock(side_effect=AssertionError("the plan requires SoSoValue"))
    monkeypatch.setattr(publications, "sosovalue_flows", soso)
    monkeypatch.setattr(publications, "publication", other)
    point = event(
        what="SoSoValue 基金净流入", when="最近两个数据完整的相邻交易日" if latest else "含当日的两个交易日"
    )
    b = Bundle("EXM")
    await reader._close(b, "EXM", DUE.date(), DUE + timedelta(hours=2), point)
    assert len(soso.await_args.args[-1]) == (3 if latest else 2)
    assert b.readings["official_close"]["date"] == "2031-01-03"
    assert b.readings["fund_flows"]["source"] == "SoSoValue"
    assert "fixture" not in json.dumps(b.provenance())
    reader._soso_key = ""
    missing = Bundle("EXM")
    await reader._close(missing, "EXM", DUE.date(), DUE + timedelta(hours=2), point)
    assert "fund_flows" not in missing.readings
    other.assert_not_called()


@pytest.mark.parametrize("first", ["missing", "late", "no_close", "other", "not_a_rule"])
async def test_explicit_missing_at_deadline_is_a_no_buy_proposal_not_a_zero_flow_or_late_entry(
    app, monkeypatch, first
):
    point = event(
        at="2031-01-03",
        review_at="2031-01-03 16:05",
        what="逐日净申赎和收盘价",
        when="收盘后核对两天净申赎，本次检查时缺报就暂停试买。",
        question="两天均净流入并且高于价格线吗？",
        outcomes=[
            {
                "key": "a",
                "label": "未确认",
                "then": "继续空仓，不挂买单。",
                "evidence": "任一天 TEST 净流量不大于零，或本次检查时任一天数据缺报、"
                "无法确认，或正式收盘价不高于50美元。",
            },
            {
                "key": "b",
                "label": "已确认",
                "then": "考虑买入。",
                "evidence": "TEST 两天的净流量均大于零，且正式收盘价高于50美元。",
            },
        ],
    )
    if first == "not_a_rule":
        point["when"] = "收盘后复核，缺报时等补报。"
        assert not checkpoints.missing_flow_rule(point, "TEST")
        return
    due = DUE.replace(hour=16, minute=5)
    now = due + timedelta(hours=1)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    aid = save(app, point)
    app.reviews.register(now)
    close = dict(symbol="TEST", date="2031-01-03", price=55, source="Synthetic")
    prior = Bundle("TEST")
    if first != "no_close":
        prior.readings["official_close"] = close | {"symbol": "OTHER" if first == "other" else "TEST"}
    prior.finish(point)
    row = app.store.next_reviews(now)[0]
    app.store.record_review(
        row,
        due + timedelta(minutes=8 if first == "late" else 0),
        status="waiting_evidence",
        again=now,
        result={**prior.provenance(), "verdict": {"answer": "unclear"}},
        fingerprint=prior.fingerprint(),
    )
    fresh = Bundle("TEST")
    fresh.readings["official_close"] = close
    fresh.readings["fund_flows"] = {
        "source": "Synthetic",
        "days": [{"date": "2031-01-02", "net_flow": 4}, {"date": "2031-01-03", "net_flow": 5}],
    }
    fresh.finish(point)
    app.reviews.reader.gather.return_value = fresh
    await app.reviews.review(app.store.next_reviews(now)[0], now)
    row = app.store.event_reviews(aid)["c1"]
    if first == "missing":
        assert row["review"]["verdict"]["answer"] == "a"
        assert row["review"]["readings"]["flow_cutoff"]["checked_at"] == iso(due)
        assert row["review"]["readings"]["fund_flows"]["days"][0]["net_flow"] == 4
        assert "缺报不能证明净流出" in row["review"]["verdict"]["reasoning"]
        assert app.reviews.proposal(app.store.advisory(aid), point, {}, row) == "a"
    else:
        assert row["review"]["verdict"]["answer"] == "unclear"
        assert not app.reviews.proposal(app.store.advisory(aid), point, {}, row)
    app.llm.structured.assert_not_awaited()
    assert not row["review"]["applied"] and not app.store.plan_states(aid)


async def test_publication_refusal_is_shared_for_an_hour_and_a_pending_file_can_arrive(app, monkeypatch):
    from advisor import checkpoint_evidence
    from advisor.pagereader import Unreadable

    clock = 2000
    monkeypatch.setattr(checkpoint_evidence, "monotonic", lambda: clock)
    reader = app.reviews.reader
    fetch = AsyncMock(side_effect=[Unreadable("HTTP 403"), "recovered"])
    for _ in range(2):
        with pytest.raises(Unreadable, match="HTTP 403"):
            await reader.shared(("refused",), 60, fetch)
        clock += 120
    fetch.assert_awaited_once()
    clock += 3600
    assert await reader.shared(("refused",), 60, fetch) == "recovered"
    pending = AsyncMock(side_effect=[Unreadable("HTTP 404"), "arrived"])
    with pytest.raises(Unreadable, match="HTTP 404"):
        await reader.shared(("pending",), 60, pending)
    assert await reader.shared(("pending",), 60, pending) == "arrived"


async def test_ordinary_earnings_preview_leaves_the_plan_and_the_release_clock_alone(app, monkeypatch):
    aid = save(app, event(fiscal_period="2031Q1"))
    now = DUE - timedelta(minutes=20)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    app.reviews.register(now)
    await app.reviews.discover([], now)
    row = app.store.event_reviews(aid)["c1"]
    assert not row["requested"] and row["next_check"] == iso(DUE)
    preview = app.store.cache_get(app.reviews.preview_key(row))
    assert preview["documents"][0]["kind"] == "release"
    app.llm.structured.assert_not_called()
    assert not app.store.plan_states(aid)


async def test_missing_release_is_agent_work_and_a_new_publication_wakes_only_its_issuer(app, monkeypatch):
    aid = save(app, event(issuer="PUB"))
    other = save(app, event(issuer="OTHER"), "NEXT")
    app.reviews.register(DUE)
    for row in app.store.next_reviews(DUE):
        missing = Bundle(row["issuer"])
        missing.finish(event())
        app.reviews.reader.gather.return_value = missing
        await app.reviews.review(row, DUE)
    await asyncio.gather(*list(app._tasks))
    assert not app.planner.pending()
    assert not any(call.kwargs["prompt"] for call in app.planner._tell.await_args_list)
    assert app.store.event_reviews(aid)["c1"]["next_check"] == iso(DUE + timedelta(seconds=30))
    app.llm.structured.assert_not_called()
    now = DUE + timedelta(seconds=8)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    app.reviews.reader.gather.return_value = bundle(issuer="PUB")
    app._news_arrived([{"status": "new", "source": "sec", "symbols": ["PUB"]}])
    assert app._wakes["checkpoint_review"].is_set()
    await app.reviews.cycle()
    assert not app.store.wake_reviews("PUB", now)  # a new article cannot take a reading lease
    await asyncio.gather(*list(app._tasks))
    assert app.store.event_reviews(other)["c1"]["status"] == "waiting_evidence"
    assert app.store.plan_states(aid)["c1"]["verdict"]["answer"] == "a"
    app.llm.structured.assert_awaited_once()
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"


async def test_recommendation_respects_manual_choice_but_reader_need_not_reclassify_the_event(app):
    aid = save(app, event(when="必须人工复核", at="2031-01-03 15:30"))
    app.reviews.register(DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    assert not app.store.plan_states(aid)
    row = app.store.event_reviews(aid)["c1"]
    assert app.planner.pending()[0]["status"] == "due"
    assert app.planner.view("TEST", None)["graph"]["events"][0]["proposed_outcome"] == "a"
    assert app.planner.event_status("TEST", "c1") == "due"
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", aid, "c1", "b", row["fingerprint"])
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", aid, "c1", "a", "stale")
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    assert app.store.plan_states(aid)["c1"]["verdict"]["by"] == "你"
    assert not app.planner.pending()
    assert app.planner.event_status("TEST", "c1") == "done"
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])


async def test_keep_plan_declines_only_the_current_evidence_and_costs_no_repeat_inference(app):
    aid = save(app, event(when="必须人工核对", at="2031-01-03 15:30"))
    app.reviews.register(DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    row = app.store.event_reviews(aid)["c1"]
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"], keep=True)
    assert not app.store.plan_states(aid) and not app.planner.pending()
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    later = DUE + timedelta(seconds=30)
    await app.reviews.review(app.store.next_reviews(later)[0], later)
    app.llm.structured.assert_awaited_once()
    assert not app.planner.pending()
    assert app.store.event_reviews(aid)["c1"]["review"]["declined_at"] == iso(DUE)
    app.reviews.reader.gather.return_value = bundle(QUOTE + " Additional details.")
    again = later + timedelta(seconds=30)
    await app.reviews.review(app.store.next_reviews(again)[0], again)
    assert app.llm.structured.await_count == 2 and app.planner.pending()
    assert not app.store.plan_states(aid)


async def test_estimates_and_calendar_updates_leave_the_first_model_read_for_the_release(app, monkeypatch):
    aid = save(app, event())
    app.reviews.register(DUE)
    now = DUE
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    for i in range(7):
        now = DUE + timedelta(seconds=30 * i)
        b = Bundle("TEST")
        b.readings["prior_consensus"] = [{"observed": i}]
        b.finish(event())
        app.reviews.reader.gather.return_value = b
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))
        row = app.store.event_reviews(aid)["c1"]
        assert not row["attempts"] and row["next_check"]
    app.llm.structured.assert_not_called()
    now = DUE + timedelta(seconds=210)
    app.reviews.reader.gather.return_value = bundle()
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert app.llm.structured.await_count == 1
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"
    assert app.store.event_reviews(aid)["c1"]["attempts"] == 1


async def test_source_timeout_allows_a_longer_fetch_without_spending_the_first_fast_read(app, monkeypatch):
    aid = save(app, event())
    app.reviews.register(DUE)
    app.reviews.reader.gather.side_effect = [Bundle("TEST", source_timeout=True), bundle()]
    for dt in (DUE, DUE + timedelta(seconds=30)):
        monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda dt=dt: dt)
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))
    calls = app.reviews.reader.gather.await_args_list
    assert [call.args[2]["expedite"] for call in calls] == [True, False]
    assert app.llm.structured.await_count == 1
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"
    assert app.store.event_reviews(aid)["c1"]["attempts"] == 1


async def test_slow_first_judgment_releases_its_slot_and_retries_without_a_branch(app, monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    aid = save(app, event())
    app.reviews.register(DUE)
    app.llm.structured.side_effect = slow
    monkeypatch.setattr(checkpoint_reviews, "FIRST_JUDGMENT_SECONDS", 0.02)
    await app.reviews.cycle()
    await asyncio.wait_for(asyncio.gather(*list(app._tasks)), 2)
    row = app.store.event_reviews(aid)["c1"]
    assert row["failures"] == 1 and row["next_check"] == iso(DUE + timedelta(seconds=5))
    assert not app.store.plan_states(aid) and not app.reviews._active
    assert not app.planner.pending()


def price_point():
    return event(
        at="2031-01-03 15:30",
        when="",
        what="盘中价格",
        question="现价高于标准吗？",
        check={"metric": "price", "op": "above", "value": 50},
    )


async def test_intraday_read_bypasses_history_and_does_not_use_a_stale_price(app, monkeypatch):
    assert TASKS["checkpoint_fast"].tier == "fast"
    assert TASKS["checkpoint"].tier == "deep"
    assert TASKS["checkpoint_fast"].lane not in ("talk", "analysis", TASKS["checkpoint"].lane)
    aid = save(app, price_point())
    monkeypatch.setattr(planner, "is_market_open", lambda: True)
    app.research.market_view = AsyncMock(side_effect=AssertionError("no slow history"))
    app.research.refresh_quotes = AsyncMock()
    quote = {"as_of": iso(PRIOR), "price": 51}
    monkeypatch.setattr(app.research, "quote", lambda _: quote)
    await app.planner.tick()
    await asyncio.gather(*list(app._tasks))
    first = app.store.plan_states(aid)["c1"]["verdict"]
    assert first["answer"] == "unclear" and first["followup"]["next"] == iso(DUE + timedelta(seconds=30))
    assert not app.planner.pending()
    app.research.refresh_quotes.assert_awaited_once()
    await app.planner.tick()
    assert not app.planner._checking
    now = DUE + timedelta(seconds=31)
    monkeypatch.setattr(planner, "utcnow", lambda: now)
    quote["as_of"] = iso(now)
    await app.planner.tick()
    await asyncio.gather(*list(app._tasks))
    last = app.store.plan_states(aid)["c1"]["verdict"]
    assert last["answer"] == "a" and "followup" not in last
    app.llm.structured.assert_not_called()
    assert not app.planner._checking


@pytest.mark.parametrize("offset", [-1, 60])
async def test_timed_price_must_be_in_the_specified_minute_even_when_fresh(app, monkeypatch, offset):
    aid = save(app, price_point())
    quote = {"as_of": iso(DUE + timedelta(seconds=offset)), "price": 51}
    monkeypatch.setattr(planner, "utcnow", lambda: DUE + timedelta(seconds=max(0, offset)))
    monkeypatch.setattr(app.research, "quote", lambda _: quote)
    app.research.refresh_quotes = AsyncMock()
    await app.planner.tick()
    await asyncio.gather(*list(app._tasks))
    saved = app.store.plan_states(aid)["c1"]["verdict"]
    assert saved["answer"] == "unclear" and not app.planner.pending()
    assert bool(saved["followup"]["next"]) == (offset < 0)
    assert app.research.refresh_quotes.await_count == (1 if offset < 0 else 0)
    app.llm.structured.assert_not_called()


async def test_unsigned_reads_do_not_hold_up_other_symbols_or_overwrite_a_replaced_plan(app, monkeypatch):
    old = save(app, price_point())
    other = save(app, price_point(), "NEXT")
    gate = asyncio.Event()

    async def judge(advisory, *_, first_pass=False):
        assert first_pass
        if advisory["symbol"] == "TEST":
            await gate.wait()
        return {"answer": "b", "by": "指标", "reasoning": "no", "rethink": False}

    monkeypatch.setattr(app.planner, "_judge", judge)
    await asyncio.wait_for(app.planner.tick(), 1)
    await asyncio.sleep(0)
    assert app.store.plan_states(other)["c1"]["verdict"]["answer"] == "b"
    new = save(app, price_point())
    gate.set()
    await asyncio.gather(*list(app._tasks))
    assert not app.store.plan_states(old) and not app.store.plan_states(new)


def price_question(**kwargs):
    return (
        event(
            at=None,
            what="收盘检查",
            when="每个交易日正式收盘后检查",
            question="收盘价是否不高于80美元？",
            outcomes=[
                {"key": "a", "label": "到价", "evidence": "正式收盘价小于或等于80美元。", "then": "暂停加仓"},
                {"key": "b", "label": "未到价", "evidence": "收盘价高于80美元。", "then": "继续跟踪"},
            ],
        )
        | kwargs
    )


@pytest.mark.parametrize("pair", [True, False])
async def test_recurring_close_excludes_stale_incomplete_and_untriggered_days_then_offers_approval(
    app, monkeypatch, pair
):
    now = DUE + timedelta(hours=1)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    monkeypatch.setattr(planner, "utcnow", lambda: now)
    point = price_question()
    if pair:
        point["question"] = "是否连续两个交易日收盘低于80美元？"
        point["outcomes"][0]["evidence"] = "连续两个交易日正式收盘价均严格低于80美元。"
        point["outcomes"][1]["evidence"] = "次日收盘价重新回到80美元及以上。"
    aid = save(app, point)
    mock = AsyncMock()
    monkeypatch.setattr(app.research.history, "regular_closes", mock, raising=False)
    assert not app.reviews.register(now)
    assert app.planner.view("TEST", None)["graph"]["events"][0]["recurring"]
    assert not app.store.event_reviews(aid)
    current = {
        "symbol": "TEST",
        "price": 79,
        "source": "SIP fixture",
        "date": "2031-01-03",
        "session_end": iso(DUE + timedelta(minutes=30)),
    }
    previous = current | {"date": "2031-01-02", "session_end": iso(PRIOR + timedelta(minutes=30))}

    async def check(rows):
        app.reviews.reader.clear()
        app.reviews._checked_close.clear()
        mock.return_value = rows
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))

    for data in ([], [previous], [current | {"symbol": "OTHER"}], [current | {"price": 85}]):
        await check(data)
        assert not app.store.event_reviews(aid)
    if pair:
        await check([current])
        assert not app.store.event_reviews(aid)
    await check([previous, current] if pair else [current | {"price": 80}])
    row = app.store.event_reviews(aid)["c1"]
    assert not row["review"]["applied"] and row["started_at"]
    assert row["review"]["verdict"]["answer"] == "a"
    assert not app.store.plan_states(aid)
    assert app.planner.pending()[0]["status"] == "due"
    app.llm.structured.assert_not_called()
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    assert app.store.plan_states(aid)["c1"]["verdict"]["by"] == "你"
    assert not app.planner.pending()


def after_earnings():
    return event(
        what="财报后定时均线检查",
        at=None,
        question="股价与均线和下限相比如何，生产是否正常？",
        when="以第三季度财报实际发布日期为起点，满7个自然日当天或之后的首个交易日美东15:30核对。",
        outcomes=[
            {
                "key": "a",
                "label": "暂缓",
                "then": "等待",
                "evidence": "美东15:30股价不高于当时的3日均线，或股价不高于40美元，或公司披露产量下降。",
            },
            {
                "key": "b",
                "label": "继续",
                "then": "继续观察",
                "evidence": "美东15:30股价同时高于当时的3日均线和40美元，且公司确认生产正常。",
            },
        ],
    )


def test_relative_clock_sma_requires_both_branches_and_every_previous_session():
    point = after_earnings()
    rule = market_checks.after_results(point)
    assert (rule.days, rule.clock, rule.quarter, rule.average) == (7, "15:30", "Q3", 3)
    assert not rule.matches("2030Q4") and rule.matches("2030Q3")
    days = ["2030-12-30", "2030-12-31"]
    rows = [[d, 0, 0, 0, 44] for d in days]
    assert rule.compare(44, days, rows)["at_or_below_average"]
    assert not rule.compare(44.00001, days, rows)["at_or_below_average"]
    assert not rule.compare(44, days, rows[:1])
    assert not rule.compare(44, days, rows + rows[:1])
    evidence = point["outcomes"][1]
    evidence["evidence"] = evidence["evidence"].replace("40", "41")
    assert not market_checks.after_results(point).average
    assert checkpoint_reviews.awaiting_source(point, bundle())
    assert checkpoints.kind(event(what="项目进度", when="不等下一次财报，每次正式披露后核对。")) == "filing"


@pytest.mark.parametrize("gap", ["", "daily", "early", "quarter", "minute", "positive"])
async def test_release_day_starts_delayed_review_and_sma_uses_only_the_prescribed_minute(
    app, monkeypatch, gap
):
    from advisor.checkpoint_evidence import EvidenceReader

    point = after_earnings()
    published = DUE - timedelta(days=9)
    aid = save(app, point, created_at=iso(published - timedelta(days=1)))
    reader, history, market = app.reviews.reader, app.research.history, app.research.market
    reader.gather = EvidenceReader.gather.__get__(reader)
    reader._investor = AsyncMock()
    reader._articles = AsyncMock()
    reader.releases = AsyncMock(return_value=[])
    monkeypatch.setattr(app.research, "earnings_calendar", AsyncMock(return_value={}))
    q = "Q2" if gap == "quarter" else "Q3"

    async def release(b, point, since, until):
        assert since <= published <= until
        b.add("release", "SEC EDGAR", f"Example {q} 2030 results. {QUOTE}", published_at=iso(published))
        b.add(
            "release",
            "Example",
            f"Example {q} 2030 results. {QUOTE} Reprint.",
            published_at=iso(published + timedelta(hours=1)),
        )

    reader._filings = release

    def session(day, hour):
        return int(day.replace(hour=9).timestamp()), int(day.replace(hour=hour, minute=0).timestamp())

    early = DUE - timedelta(days=2)
    closes = [DUE - timedelta(days=3), early]
    calendar = [session(closes[0], 16), session(early, 13)]
    if gap != "early":
        calendar.append(session(DUE, 16))
    monkeypatch.setattr(history, "intraday_calendar", AsyncMock(return_value=calendar), raising=False)
    rows = [[d.date().isoformat(), 40, 60, 35, 50, 30] for d in closes]
    if gap == "daily":
        rows.pop(0)
    rows.append([DUE.date().isoformat(), 90, 250, 10, 170, 50])
    monkeypatch.setattr(history, "daily_bars", AsyncMock(return_value={"TEST": rows}), raising=False)
    monkeypatch.setattr(market, "execution_quotes", True, raising=False)
    current = {
        "price": 51 if gap == "positive" else 50,
        "as_of": iso(DUE + timedelta(minutes=1) if gap == "minute" else DUE),
    }
    monkeypatch.setattr(app.research, "quote", lambda symbol: current)
    await app.reviews.discover(app.reviews.register(published), published + timedelta(hours=1))
    if gap in {"quarter", "early"}:
        assert not app.store.event_reviews(aid)
        return
    row = app.store.event_reviews(aid)["c1"]
    assert row["review_at"] == iso(DUE) and row["fiscal_period"] == "2030Q3"
    assert not app.store.next_reviews(DUE - timedelta(seconds=1))
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    record = app.store.event_reviews(aid)["c1"]
    data = record["review"]["readings"]
    assert data["release_clock"]["published_at"] == iso(published)
    if gap == "positive":
        app.llm.structured.assert_awaited_once()
        assert record["review"]["verdict"]["answer"] == "unclear"
    elif gap:
        assert record["status"] == "waiting_evidence" and not record["attempts"]
        app.llm.structured.assert_not_awaited()
    else:
        assert data["moving_average"]["average"] == data["moving_average"]["price"] == 50
        assert not record["review"]["applied"] and record["review"]["verdict"]["answer"] == "a"
        app.llm.structured.assert_not_awaited()


def minute_question():
    return price_question(
        at="2031-01-03",
        what="到时核对价格",
        when="1月3日美东15:30看盘",
        question="报价达到90美元、低于80美元，还是介于两者之间？",
        outcomes=[
            {
                "key": "a",
                "label": "上方",
                "evidence": "1月3日美东15:30 TEST价格大于或等于90美元。",
                "then": "等",
            },
            {"key": "b", "label": "下方", "evidence": "1月3日美东15:30 TEST价格低于80美元。", "then": "等"},
            {
                "key": "c",
                "label": "区间",
                "evidence": "1月3日美东15:30 TEST价格大于或等于80美元且低于90美元。",
                "then": "评估",
            },
        ],
    )


def test_exact_price_partition_must_be_exhaustive_and_belong_to_the_same_time_and_stock():
    point = minute_question()
    rule = market_checks.observation(point, "TEST")
    assert [rule.outcome(point, value) for value in (79.99, 80, 89.99, 90)] == ["b", "c", "c", "a"]
    assert not market_checks.observation(point, "OTHER")
    assert not market_checks.observation(point | {"at": "2031-01-04"}, "TEST")
    assert not market_checks.observation(point | {"at": "2031-01-03 15:31"}, "TEST")
    for before, after in (("90美元", "92美元"), ("15:30", "15:29"), ("。", "且已成交。")):
        changed = minute_question()
        last = changed["outcomes"][-1]
        last["evidence"] = last["evidence"].replace(before, after)
        assert not market_checks.observation(changed, "TEST")
    point["outcomes"].pop()
    assert not market_checks.observation(point, "TEST")
    point["outcomes"][1]["evidence"] = point["outcomes"][1]["evidence"].replace("80", "90")
    assert market_checks.observation(point, "TEST").outcome(point, 89) == "b"


@pytest.mark.parametrize("backfill", [True, False])
async def test_dated_prices_use_only_the_named_minute_and_cannot_be_set_by_a_later_quote(
    app, monkeypatch, backfill
):
    aid = save(app, minute_question())
    market, history = app.research.market, app.research.history
    monkeypatch.setattr(market, "execution_quotes", True, raising=False)
    current = {"as_of": iso(DUE - timedelta(seconds=1)), "price": 95}
    monkeypatch.setattr(app.research, "quote", lambda s: current)
    monkeypatch.setattr(market, "quotes", AsyncMock(return_value={"TEST": current}))
    start = int(DUE.timestamp())
    sessions = [(start - 6 * 3600, start + 1800)]
    monkeypatch.setattr(history, "intraday_calendar", AsyncMock(return_value=sessions), raising=False)
    bars = AsyncMock(return_value={"TEST": [[start + 60, 82, 99, 81, 98, 55]]})
    monkeypatch.setattr(history, "intraday_minutes", bars, raising=False)

    async def check(now):
        monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
        app.reviews.reader.clear()
        app.reviews.facts._checked.clear()
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))

    await check(DUE)
    assert not app.store.event_reviews(aid)
    if backfill:
        current.update(as_of=iso(DUE + timedelta(minutes=1)), price=100)
        await check(DUE + timedelta(minutes=2))
        assert not app.store.event_reviews(aid)
        bars.return_value = {"TEST": [[start, 82, 83, 80, 80, 55]]}
        await check(DUE + timedelta(minutes=2))
    else:
        current.update(as_of=iso(DUE), price=80)
        await check(DUE)
        bars.assert_not_awaited()
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["verdict"]["answer"] == "c"
    assert row["review"]["readings"]["market_check"][0]["price"] == 80
    assert not app.store.plan_states(aid)
    assert app.planner.pending()[0]["advice"] == "评估"
    app.llm.structured.assert_not_called()


@pytest.mark.parametrize("positive", [True, False])
async def test_order_deadline_needs_timed_fills_or_exact_receipts_for_both_levels(app, monkeypatch, positive):
    from test_service import Broker, trading_desk

    broker = Broker()
    await trading_desk(app, broker)
    point = price_question(
        what="试买截止",
        when="1月3日收盘时查看限价单的成交情况",
        at="2031-01-03",
        question="到1月3日收盘，80美元或70美元的买单是否至少成交了一批？",
    )
    point["outcomes"][0]["evidence"] = "账户成交记录显示，80美元或70美元的买单至少成交了一笔。"
    point["outcomes"][1]["evidence"] = "到1月3日收盘，两笔买单都没有成交。"
    entries = [{"id": f"b{i}", "price": p, "weight": 50, "why": "测试"} for i, p in enumerate((80, 70), 1)]
    terms = {"summary": "example", "entries": entries, "stop": None, "targets": [], "checkpoints": [point]}
    aid = save(app, point, "NVDA", analysis={"plan": terms})
    end = DUE + timedelta(minutes=30)
    assert app.planner._due_at(point, app.store.advisory(aid)) == end + timedelta(minutes=5)
    last = {"symbol": "NVDA", "source": "fixture", "date": "2031-01-03", "price": 81, "session_end": iso(end)}
    monkeypatch.setattr(app.research.history, "regular_closes", AsyncMock(return_value=[last]), raising=False)
    receipts = {}
    for i, p in enumerate((80, 70), 1):
        key = "advisor-" + "7" * 20 + f"-{i}"
        request = {
            "client_order_id": key,
            "side": "buy",
            "qty": "4",
            "symbol": "NVDA",
            "type": "limit",
            "limit_price": str(p),
        }
        app.store.open_order(
            {
                "symbol": "NVDA",
                "client_order_id": key,
                "paper": broker.paper,
                "account_id": broker.account_id,
                "request": request,
            }
        )
        app.store.settle_order(key, "submitted", broker_order_id=f"fixture-{i}")
        app.store.execute("UPDATE orders SET created_at=? WHERE client_order_id=?", (iso(PRIOR), key))
        receipts[key] = {
            "id": f"fixture-{i}",
            "client_order_id": key,
            "symbol": "NVDA",
            "side": "buy",
            "shares": 4,
            "filled": 0,
            "status": "new",
        }
    first, second = receipts
    broker.known[first] = receipts[first]

    async def observe(now):
        monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
        app.reviews.facts._checked.clear()
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))

    await observe(DUE)
    assert not broker.lookups
    for late in (
        None,
        {"filled": 4, "status": "filled"},
        {"id": "unrelated"},
        {"filled": 4, "status": "filled", "filled_at": iso(end + timedelta(seconds=1))},
    ):
        if late is not None:
            broker.known[second] = receipts[second] | late
        await observe(end + timedelta(minutes=5))
        assert not app.store.event_reviews(aid)
    broker.known[second] = receipts[second] | (
        {"filled": 4, "status": "filled", "filled_at": iso(end)} if positive else {}
    )
    await observe(end + timedelta(minutes=5))
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["verdict"]["answer"] == ("a" if positive else "b")
    assert len(row["review"]["readings"]["conditions"]["buy_receipts"]) == 2
    assert not broker.sent and not app.store.plan_states(aid)
    app.llm.structured.assert_not_called()


async def test_recurring_clock_rejects_a_touch_just_before_its_minute_or_on_a_delayed_feed(app, monkeypatch):
    point = price_question(what="盘中核价", when="每个交易日美东15:30", question="报价是否达到或超过80美元？")
    point["outcomes"][0]["evidence"] = "当时报价大于或等于80美元。"
    aid = save(app, point)
    current = app.planner._current("TEST")
    late = {"as_of": iso(DUE - timedelta(seconds=1)), "price": 81}
    now = {"as_of": iso(DUE), "price": 81}
    monkeypatch.setattr(app.research.market, "execution_quotes", False, raising=False)
    app.reviews.observe_quote(*current, now, DUE)
    monkeypatch.setattr(app.research.market, "execution_quotes", True)
    app.reviews.observe_quote(*current, late, DUE)
    app.reviews.observe_quote(*current, now, DUE + timedelta(minutes=1))
    assert not app.store.event_reviews(aid)
    app.reviews.observe_quote(*current, now, DUE)
    app.reviews.observe_quote(*current, now, DUE)
    await asyncio.gather(*list(app._tasks))
    app.planner._tell.assert_awaited_once()
    assert app.store.event_reviews(aid)["c1"]["review"]["readings"]["market_check"][0]["price"] == 81
    app.llm.structured.assert_not_called()


@pytest.mark.parametrize("first", [79, 81])
async def test_named_minute_samples_only_once_without_replacing_the_market_tape(app, monkeypatch, first):
    point = price_question(what="盘中核价", when="每个交易日美东15:30", question="报价是否达到或超过80美元？")
    point["outcomes"][0]["evidence"] = "当时报价大于或等于80美元。"
    aid = save(app, point)
    monkeypatch.setattr(position_reviews, "utcnow", lambda: DUE)
    monkeypatch.setattr(position_reviews, "is_market_open", lambda *_: True)
    market = app.research.market
    monkeypatch.setattr(market, "execution_quotes", True, raising=False)
    read = AsyncMock(return_value={"TEST": {"price": first, "as_of": iso(DUE)}})
    monkeypatch.setattr(market, "quotes", read)
    old = {"price": 99, "as_of": iso(DUE - timedelta(seconds=1))}
    app.research._quotes["TEST"] = old
    await app.position_reviews.cycle()
    await app.position_reviews.cycle()
    assert app.research.quote("TEST") == old
    assert bool(app.store.event_reviews(aid)) == (first >= 80)
    app.research._quotes["TEST"] = {"price": 85, "as_of": iso(DUE)}
    await app.position_reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    read.assert_awaited_once_with(["TEST"])
    data = app.store.event_reviews(aid)["c1"]["review"]["readings"]["market_check"]
    assert data[0]["price"] == (first if first >= 80 else 85)
    app.planner._tell.assert_awaited_once()
    app.llm.structured.assert_not_called()


@pytest.mark.parametrize("unfilled", [True, False])
async def test_open_check_requires_adjacent_regular_sessions_and_the_first_minute(app, monkeypatch, unfilled):
    point = price_question(
        what="开盘跳空",
        when="每个交易日检查正式开盘价",
        question="是否从前收盘不低于80美元直接跳空开在80美元以下？",
    )
    point["outcomes"][0]["evidence"] = "前一交易日收盘价不低于80美元，且当日正常交易时段开盘价低于80美元。"
    if unfilled:
        point["when"] += "，买单尚未全部成交时核对"
    aid = save(app, point)
    history = app.research.history

    def clock(t):
        return (
            int((t - timedelta(hours=6)).timestamp()),
            int((t + timedelta(minutes=30)).timestamp()),
        )

    prior, today = clock(PRIOR), clock(DUE)
    previous = {
        "symbol": "TEST",
        "source": "SIP fixture",
        "price": 80,
        "date": "2031-01-02",
        "session_end": iso(PRIOR + timedelta(minutes=30)),
    }
    bars = AsyncMock()
    closes = AsyncMock(return_value=[previous])
    monkeypatch.setattr(history, "regular_closes", closes, raising=False)
    monkeypatch.setattr(history, "intraday_calendar", AsyncMock(return_value=[prior, today]), raising=False)
    monkeypatch.setattr(history, "intraday_minutes", bars, raising=False)

    async def observe(minute):
        bars.return_value = {"TEST": [[minute, 79, 81, 78, 80, 450]]}
        app.reviews.reader.clear()
        app.reviews.facts._checked.clear()
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))

    await observe(today[0] + 60)
    assert not app.store.event_reviews(aid)
    assert app.planner.view("TEST", None)["graph"]["events"][0]["observation"]
    closes.return_value = [previous | {"date": "2030-12-31"}]
    await observe(today[0])
    assert not app.store.event_reviews(aid)
    closes.return_value = [previous | {"price": 79}]
    await observe(today[0])
    assert not app.store.event_reviews(aid)
    closes.return_value = [previous]
    for bad in (None, {"TEST": [[]]}, {"TEST": [[today[0], 79, float("inf"), 78, 80, 450]]}):
        bars.return_value = bad
        app.reviews.reader.clear()
        assert not await app.reviews.reader.opening("TEST", DUE)
    await observe(today[0])
    if unfilled:
        assert not app.store.event_reviews(aid)
        detail = app.reviews.facts.state(aid, "c1")["detail"]
        assert all(s in detail for s in ("80", "79", "跳空", "未成交"))
        assert not app.planner.pending()
        app.llm.structured.assert_not_called()
        return
    report = app.store.event_reviews(aid)["c1"]["review"]
    assert [r["price"] for r in report["readings"]["market_check"]] == [80, 79]
    assert not app.store.plan_states(aid)
    assert app.planner.pending()[0]["advice"] == "暂停加仓"
    app.llm.structured.assert_not_called()


async def test_first_fill_requires_a_matching_plan_receipt_and_the_same_account_for_approval(app):
    from test_service import Broker, trading_desk

    broker = Broker()
    await trading_desk(app, broker)
    point = price_question(
        what="首笔买入成交", when="首笔限价买单成交后核对", question="本计划是否已有正股实际成交并形成持仓？"
    )
    point["outcomes"][0]["evidence"] = (
        "本计划80、70或60美元限价买单中至少一笔已有实际成交回报，且账户持有可卖出的NVDA正股。"
    )
    terms = {
        "summary": "test",
        "entries": [{"id": "b1", "price": 80, "weight": 100, "why": "模拟"}],
        "stop": None,
        "targets": [],
        "checkpoints": [point],
    }
    aid = save(app, point, "NVDA", analysis={"plan": terms})
    account = app.research.account
    key = "advisor-" + "6" * 20 + "-1"
    request = {
        "client_order_id": key,
        "side": "buy",
        "qty": "5",
        "symbol": "NVDA",
        "type": "limit",
        "limit_price": "80",
    }
    proof = {
        "client_order_id": key,
        "side": "buy",
        "id": "receipt",
        "symbol": "NVDA",
        "status": "filled",
        "shares": 5,
        "filled": 5,
    }

    async def observe():
        app.reviews.facts.wake("NVDA")
        await app.reviews.cycle()
        await asyncio.gather(*list(app._tasks))

    # A holding, a submitted order or another order's execution are all insufficient.
    await observe()
    assert not app.store.event_reviews(aid)
    app.store.open_order(
        {
            "symbol": "NVDA",
            "client_order_id": key,
            "paper": account["paper"],
            "account_id": account["id"],
            "request": request,
        }
    )
    app.store.settle_order(key, "submitted", broker_order_id="receipt")
    app.store.execute("UPDATE orders SET created_at=? WHERE client_order_id=?", (iso(PRIOR), key))
    for bad in (
        {"id": "unrelated"},
        {"side": "sell"},
        {"shares": 6},
        {"filled": 6},
        {"status": "accepted"},
        {"filled_at": iso(DUE + timedelta(seconds=5))},
        {"filled_at": iso(PRIOR - timedelta(hours=1))},
    ):
        broker.known[key] = proof | bad
        await observe()
        assert not app.store.event_reviews(aid)
    broker.known[key] = proof
    await observe()
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["readings"]["conditions"]["execution"]["filled"] == 5
    assert not app.store.plan_states(aid) and not broker.sent
    assert app.reviews.proposal(app.store.advisory(aid), point, {}, row) == "a"
    app.research.working_as_of = None
    assert not app.reviews.proposal(app.store.advisory(aid), point, {}, row)
    await observe()
    assert app.reviews.proposal(app.store.advisory(aid), point, {}, row) == "a"
    account_id = app.research.account["id"]
    app.research.account["id"] = "other"
    with pytest.raises(ValueError):
        await app.reviews.approve("NVDA", aid, "c1", "a", row["fingerprint"])
    app.research.account["id"] = account_id
    account = app.research.account
    for longs in ({"NVDA"}, set(), {"NVDA"}):
        app.store.observe_equities(account["id"], account["paper"], longs)
    assert not app.reviews.proposal(app.store.advisory(aid), point, {}, row)
    facts = app.reviews.facts
    facts._fills.clear()  # an old receipt is still visible at the broker after restart
    advisory, table = app.planner._current("NVDA")
    await facts._read(advisory, table, [], DUE)
    assert not facts._fills
    assert not broker.sent and not app.store.plan_states(aid)
    app.llm.structured.assert_not_called()


async def test_latest_payroll_release_must_precede_the_trigger_close(app, monkeypatch):
    from advisor.pagereader import Page
    from advisor.sources import publications

    get = AsyncMock()
    monkeypatch.setattr(publications, "publication", get)
    for stamp, ok in [
        ("January 4, 2031", False),
        ("November 3, 2030", False),
        ("December 5, 2030", True),
        ("undated", False),
    ]:
        get.return_value = Page(
            "https://www.bls.gov/news.release/empsit.nr0.htm",
            f"Released on {stamp} at 8:30 a.m. Employment Situation",
            False,
        )
        assert bool(await publications.latest_jobs(app.pages, DUE)) is ok


async def test_compound_close_with_payroll_must_read_the_document_before_any_proposal(app):
    point = price_question(
        what="收盘与就业报告",
        when="每个交易日收盘低于80美元再查就业报告",
        question="收盘低于80美元时，最近两个月的非农就业人数是否均净减少？",
    )
    point["outcomes"][0]["evidence"] = (
        "正式收盘价低于80美元，且美国劳工统计局最新就业报告中两个月变化均为负。"
    )
    rule = market_checks.recurring(point, "TEST")
    assert rule.requires == "payroll"
    aid = save(app, point)
    close = {"source": "SIP fixture", "price": 80, "session_end": iso(DUE)}
    app.reviews._market_proposal(app.store.advisory(aid), point, rule, "a", DUE, [close])
    assert not app.store.event_reviews(aid)
    app.reviews._market_proposal(app.store.advisory(aid), point, rule, "a", DUE, [close | {"price": 79}])
    row = app.store.event_reviews(aid)["c1"]
    assert row["status"] == "waiting" and not row["review"] and not app.planner.pending()
    assert not app.store.plan_states(aid)


def test_no_price_only_answer_for_a_compound_or_other_company_question():
    for extra in (
        {"issuer": "OTHER"},
        {"question": "收盘低于80美元且非农就业下降？"},
        {"when": "公告后核对"},
        {"when": "每日上午开盘价确认"},
        {"at": "2031-01-05"},
    ):
        assert not market_checks.recurring(price_question(**extra), "TEST")
    # A price of shares yet to be bought answers nothing. It only brings the reader the question.
    assert market_checks.recurring(price_question(when="首笔买入成交后"), "TEST").asks
    point = price_question()
    point["outcomes"].insert(1, {"key": "c", "evidence": "正式收盘价高于80美元且低于90美元。"})
    rule = market_checks.recurring(point, "TEST")
    assert rule.outcome(point, 80) == "a" and rule.outcome(point, 80.01) == "c"
    assert not rule.outcome(point, 90)


async def test_recurring_intraday_indicator_cannot_use_a_pre_activation_trade(app, monkeypatch):
    child = price_point() | {"at": None, "id": "c2", "after": ["c1.a"], "when": "常规交易时段"}
    aid = save(app, event())
    older = app.store.advisory(aid)
    older["analysis"]["plan"]["checkpoints"].append(child)
    aid = app.store.add_advisory(older)
    app.store.mark_step(aid, "TEST", "c1", status="done", verdict={"answer": "a"}, settled_at=iso(DUE))
    monkeypatch.setattr(app.research.market, "execution_quotes", True, raising=False)
    current = app.planner._current("TEST")
    assert app.reviews.owns(current[0], child, {})
    app.reviews.observe_quote(*current, {"price": 51, "as_of": iso(DUE - timedelta(seconds=1))}, DUE)
    app.reviews.observe_quote(*current, {"price": 50, "as_of": iso(DUE)}, DUE)
    assert not app.store.event_reviews(aid)
    app.reviews.observe_quote(*current, {"price": 51, "as_of": iso(DUE)}, DUE)
    await asyncio.gather(*list(app._tasks))
    assert app.store.event_reviews(aid)["c2"]["review"]["verdict"]["answer"] == "a"
    app.llm.structured.assert_not_called()


def entry_zone(
    look="首次在美东15:30看到TEST报价不高于55美元时，报价",
    below="严格低于51美元。",
    inside="大于或等于51美元且小于或等于55美元。",
    guard="第一档仍有效，未触发暂停买入；",
    **kwargs,
):
    """A zone a plan prices once a day. What both outcomes say may be given for each of them."""
    looks, guards = ((said, said) if isinstance(said, str) else said for said in (look, guard))
    point = price_question(
        what="第一档买入区间到达",
        question="首次进入55美元以下时，报价是否不低于51美元？",
        when="从下一交易日起，每个交易日美东15:30人工核价，且未触发e2.a时。",
        outcomes=[
            {"key": "a", "label": "跌穿", "evidence": guards[0] + looks[0] + below, "then": "放弃这一档"},
            {"key": "b", "label": "进入", "evidence": guards[1] + looks[1] + inside, "then": "买入这一档"},
        ],
    )
    return point | kwargs


def test_timed_entry_zone_checks_both_edges_and_disabling_outcomes():
    point = entry_zone()
    rule = market_checks.recurring(point, "TEST")
    assert rule and not market_checks.recurring(point, "OTHER")
    assert rule.outcome(point, 50.99) == "a"
    assert rule.outcome(point, 51) == rule.outcome(point, 55) == "b"
    assert not rule.outcome(point, 55.01)
    assert not rule.accepts({"as_of": iso(DUE)}, DUE, iso(DUE - timedelta(hours=1)))
    assert rule.accepts({"as_of": iso(DUE)}, DUE, iso(PRIOR))
    table = {"checkpoints": [point, event(id="c2")]}
    assert rule.valid(table, {}, {})
    assert not rule.valid(table, {"c2": {"verdict": {"answer": "a"}}}, {})
    assert not rule.valid(table, {}, {"c2": {"status": "reading"}})


def test_a_price_no_rule_can_read_is_the_readers_to_watch(app):
    """No date, and words that name no exact test: the card must not leave the reader waiting for a check."""
    vague = price_question(
        what="第二档买入区间",
        when="逐日核价，直到成交或计划更新",
        question="股价是否回到51美元附近并在当日守住？",
        outcomes=[
            {"key": "a", "label": "守住", "evidence": "跌到51美元附近后回升。", "then": "买入第二档"},
            {"key": "b", "label": "跌穿", "evidence": "跌破51美元且没有收回。", "then": "取消第二档"},
        ],
    )
    # Waits for a disclosure: a figure in dollars does not make it a price.
    results = event(at=None, when="业绩公布后", question="毛利率是否高于45%，每股收益是否超过2.10美元？")

    def shown(point):
        save(app, point)
        (row,) = app.planner.view("TEST", None)["graph"]["events"]
        assert (row["status"], row["due"]) == ("waiting", None)
        return row["unwatched"], row["evidence_review"]

    assert [shown(point) for point in (vague, price_question(), results)] == [
        (True, False),
        (False, True),
        (False, True),
    ]
    # The reader keeps every judgement to themselves: a price the rules can read is theirs to watch too.
    app.settings.update({"plan": {"checkpoint_mode": "remind"}})
    assert [shown(point)[0] for point in (vague, price_question(), results)] == [True, True, False]


VAGUE = {
    "what": "第二档买入区间",
    "when": "逐日核价",
    "question": "股价是否回到51美元附近并在当日守住？",
    "outcomes": [
        {"key": "a", "label": "守住", "evidence": "跌到51美元附近后回升。", "then": "买入第二档"},
        {"key": "b", "label": "跌穿", "evidence": "跌破51美元且没有收回。", "then": "取消第二档"},
    ],
}


def test_a_condition_on_a_quoted_price_is_told_from_the_other_figures_a_plan_gives():
    def asks(question, evidence=("成立。", "不成立。"), what="观察点"):
        outcomes = [
            {"key": key, "evidence": said, "then": ""} for key, said in zip("ab", evidence, strict=True)
        ]
        point = event(at=None, what=what, when="逐日核对", question=question, outcomes=outcomes)
        assert not market_checks.observation(point, "TEST")  # words no rule reads
        return market_checks.on_price(point, "TEST")

    quoted = (
        "股价是否回到51美元附近并在当日守住？",
        "股价是否跌入48至51美元区间并企稳？",
        "股价能否站上1,050美元并守住？",
        "能否回到$51附近？",
        "回到51 USD附近后能否守住？",
        "能否重新站上50日均线？",
        "能否突破前高？",
        "单日跌幅超过8%？",
        "收购消息落地后股价跌破40美元？",
        "油价跌破70美元？",  # nothing here follows that price either
        "Does the stock pull back to around $51 and hold?",
        "Does the price hold above the 50-day moving average?",
        "Do shares fall 8% in a day?",
        "Falls below $1,050.50?",
    )
    reported = (
        "每股收益是否突破2.10美元？",
        "合约价格涨至4.5美元？",
        "收购报价是否提高到60美元？",
        "毛利率是否回落超过2%？",
        "市值是否跌破$500亿？",
        "失业率升至4.5%？",
        "分红是否涨到0.5美元？",
        "Does gross margin fall below 45%?",
        "Does the takeover offer rise to $60?",
        "Does revenue reach $51 billion?",
        "Do earnings per share rise to $2.10?",
    )
    assert [question for question in quoted if not asks(question)] == []
    assert [question for question in reported if asks(question)] == []
    # The price may be in what each outcome looks for, or in the name of an event on something else.
    assert asks("能否企稳？", ("股价守住51美元。", "跌破51美元。"))
    assert asks("非农后是否收回？", what="跌破51美元")
    # In passing, or beside a disclosure that is looked for whatever the price does, it makes no difference.
    assert not asks("非农是否弱于预期，股价跌破51美元？", what="就业数据")
    assert not asks("是否宣布增发，公告后股价守住40美元？")
    assert not asks("是否宣布增发？", what="增发公告后股价跌破40美元")


def test_a_price_the_reader_is_told_to_watch_is_one_the_plan_waits_for_and_nothing_follows(app, monkeypatch):
    def rows(*points):
        aid = save(app, points[0])
        advisory = app.store.advisory(aid)
        advisory["analysis"]["plan"]["checkpoints"] = list(points)
        aid = app.store.add_advisory(advisory)
        return aid, lambda: [row["unwatched"] for row in app.planner.view("TEST", None)["graph"]["events"]]

    first, then = event(at=None, **VAGUE), event(id="c2", after=["c1.a"], at=None, **VAGUE)
    aid, shown = rows(first, then)
    assert shown() == [True, False]  # the second waits for an outcome of the first
    # A source the reader signed over looks for it.
    monkeypatch.setattr(app.planner, "source_watched", lambda advisory, step: step == "c1")
    assert shown() == [False, False]
    monkeypatch.undo()
    app.store.mark_step(aid, "TEST", "c1", status="done", verdict={"answer": "a"}, settled_at=iso(DUE))
    assert shown() == [False, True]
    # A date says when it will be judged, and a reading asked for says who judges it.
    assert rows(event(at="2031-01-09", **VAGUE))[1]() == [False]
    aid, shown = rows(first)
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="", review_at=DUE, requested=True)
    assert shown() == [False]


def test_a_price_the_connected_source_cannot_give_is_the_readers_to_watch(app, monkeypatch):
    market, history = app.research.market, app.research.history
    touch = price_question(what="盘中核价", when="每个交易日美东15:30", question="报价是否达到或超过80美元？")
    touch["outcomes"][0]["evidence"] = "当时报价大于或等于80美元。"
    gap = price_question(
        what="开盘跳空",
        when="每个交易日检查正式开盘价",
        question="是否从前收盘不低于80美元直接跳空开在80美元以下？",
    )
    gap["outcomes"][0]["evidence"] = "前一交易日收盘价不低于80美元，且当日正常交易时段开盘价低于80美元。"
    assert [market_checks.observation(p, "TEST").basis for p in (touch, price_question(), gap)] == [
        "touch",
        "close",
        "open",
    ]

    def shown(point):
        save(app, point)
        (row,) = app.planner.view("TEST", None)["graph"]["events"]
        assert row["evidence_review"] is not row["unwatched"]
        return row["unwatched"]

    assert not any(shown(point) for point in (touch, price_question(), gap))  # the simulator
    monkeypatch.setattr(market, "name", "feed")
    monkeypatch.setattr(market, "execution_quotes", False, raising=False)
    for name in ("intraday_minutes", "intraday_calendar"):
        monkeypatch.setattr(history, name, AsyncMock(), raising=False)
    assert all(shown(point) for point in (touch, price_question(), gap))
    # One with a date keeps it: what becomes of it is said when that has come.
    assert not shown(minute_question())
    monkeypatch.setattr(market, "execution_quotes", True)
    assert [shown(point) for point in (touch, price_question(), gap)] == [False, True, True]
    monkeypatch.setattr(history, "regular_closes", AsyncMock(), raising=False)
    assert not any(shown(point) for point in (touch, price_question(), gap))


def test_an_edition_says_what_it_changed_in_todays_words(app):
    """What moved is read off the two editions, so words that have since been improved do not linger."""
    on_file = "关键事件：1 个 → 1 个"

    def edition(what):
        aid = save(app, event(what=what))
        app.store.execute(
            "UPDATE advisories SET analysis = json_set(analysis, '$.plan.moved', json_array(?)) WHERE id = ?",
            (on_file, aid),
        )
        view = app.planner.view("TEST", None)
        assert view["moved"] == view["versions"][0]["moved"]
        return view["moved"]

    assert edition("季度财报") == [on_file]  # nothing before it to compare with
    assert edition("季度财报") == []
    assert edition("监管裁决") == ["关键事件更换：季度财报 → 监管裁决"]
    wording.use("en")
    assert app.planner.view("TEST", None)["moved"] == ["Key event replaced: 季度财报 → 监管裁决"]
    wording.use("zh")
    # A plan written from another source, or before a split, was no measure for the one after it.
    other = save(app, event(), context={"data_mode": "other"})
    assert edition("监管裁决") == [on_file]
    app.store.execute("UPDATE advisories SET split_at = ? WHERE id = ?", (iso(PRIOR), other + 1))
    assert edition("季度财报") == [on_file]


DAILY = "每个正常交易日美东15:30核价，"


@pytest.mark.parametrize(
    "words",
    [
        {
            "when": "从下一正常交易日起，每个正常交易日美东15:30由系统核价；仅在第一档仍有效且未触发e2.a时，"
            "首次报价不高于55美元才判定，高于55美元继续等待。",
            "look": "首次在正常交易日美东15:30看到TEST报价不高于55美元时，报价",
        },
        {
            "when": "下一个美股交易日起，每个美股正常交易日美东时间15：30核价，e2.a未触发时有效。",
            "look": "首次在常规交易日美东时间15：30看到报价小于或等于55美元时，报价",
            "below": "低于51美元",
            "inside": "不低于51美元且不高于55美元",
        },
        {
            "what": "第一档买点到达",
            "question": "报价是否进入51—55美元区间？",
            "when": "次日起，每日美东15:30核对TEST报价一次，低于51美元则放弃，除非e2.a已触发。",
            "look": "首次在美东15:30看到TEST报价≤55美元时，报价",
            "below": "<51美元",
            "inside": "≥51美元且≤55美元",
        },
        {
            "when": f"自下个交易日开始，{DAILY}不要求第二档已经成交，若e2.a已触发则停止。",
            "look": "首次在美东15:30看到TEST价格低于或等于55美元时，价格",
            "inside": "高于或等于51美元且低于或等于55美元",
        },
        {
            "what": "TEST第一档加仓区间到达",
            "question": "报价是否落在51至55美元之间？",
            "when": "从下一交易日起，每天美东15:30复核报价，直到e2.a触发，无论第二档是否成交。",
            "look": "美东15:30首次看到TEST不超过55美元时，现价",
            "inside": "达到或高于51美元且达到或低于55美元",
        },
        {
            "what": "第一档",
            "question": "首次触及55美元时，报价是否已跌破51美元？",
            "when": "从下一交易日起，每个交易日美东15:30检查一次，55美元或以下才判定，"
            "高于55美元则不判定，继续等待，e2.a触发前有效。",
        },
        {"when": "从下一交易日起，每个交易日美东15:30核价，未到价不判定，在e2.a未触发前有效。"},
        {"when": "从下一交易日起，每个交易日美东15:30核价，e2.a触发则失效。"},
    ],
)
def test_a_timed_entry_zone_is_the_same_in_other_words(words):
    rule = market_checks.recurring(entry_zone(**words), "TEST")
    assert rule == market_checks.recurring(entry_zone(), "TEST")
    assert (rule.value, rule.through, rule.clock, rule.unless) == (51, 55, "15:30", ("c2.a",))
    assert rule.next_session


@pytest.mark.parametrize(
    "said",
    [
        "未触发e2.a/e3.b",
        "没有触发e2.a，或e3.b",
        "未发生e2.a以及e3.b",
        "e2.a、e3.b均尚未触发",
        "e2.a与e3.b未被触发",
        "未触发e2.a（暂停买入）或e3.b（止盈）",
        "未触发暂停买入（e2.a）或止盈（e3.b）",
        "未触发e2.a、也未触发e3.b",
        "e2.a或e3.b任一触发后停止核价",
        "未触发e2.a、e3.b中任一项",
        "除非e2.a或e3.b已触发，否则继续",
    ],
)
def test_a_timed_entry_zone_ends_with_every_outcome_its_plan_names(said):
    assert market_checks.recurring(entry_zone(when=f"{DAILY}{said}。"), "TEST").unless == ("c2.a", "c3.b")
    guard = "第一档仍有效，未触发e4.a；"
    assert market_checks.recurring(entry_zone(when=f"{DAILY}{said}。", guard=guard), "TEST").unless == (
        "c2.a",
        "c3.b",
        "c4.a",
    )


def test_a_timed_entry_zone_starts_when_its_plan_says():
    for when in ("", "从今日起，", "未到价则下一正常交易日继续，"):
        rule = market_checks.recurring(entry_zone(when=f"{when}{DAILY}且未触发e2.a时。"), "TEST")
        assert rule and not rule.next_session
    clock = "首次在美东9:45看到TEST报价不高于55美元时，报价"
    early = entry_zone(when="每个交易日美东9:45核价，且未触发e2.a时。", look=clock)
    assert market_checks.recurring(early, "TEST").clock == "09:45"


def test_a_timed_entry_zone_may_name_its_company():
    point = entry_zone(look="首次在美东15:30看到英伟达报价不高于55美元时，报价")
    assert market_checks.recurring(point, "NVDA") == market_checks.recurring(entry_zone(), "TEST")
    assert not market_checks.recurring(point, "TEST")


@pytest.mark.parametrize(
    "words",
    [
        *(
            {"when": f"{DAILY}{more}，且未触发e2.a时。"}
            for more in (
                "成交后停止",
                "连续两个交易日不高于55美元才判定",
                "仅周五判定",
                "仅当大盘高于200日均线",
                "仅当成交量放大",
                "仅在财报公布后判定",
                "至2031年1月10日止",
                "e3触发后才开始",
                "E3.a触发后才开始",
                "e3.a触发后才开始",
                "e3.a未触发时不核价",
                "若未触发e3.a则暂停核价",
                "第二档成交之后才开始",
                "仅在第二档到达时",
                "读者确认启用后才开始",
                "核对OTHER报价",
                "首次报价不高于54美元才判定",
                "仅在高于55美元时核价",
                "仅在低于51美元时判定",
                "不高于55美元时继续等待",
                "首次核价未到价则放弃这一档",
                "第一档买入后才核价",
                "仅在第一档买入的前提下",
                "仅在首次核价时判定",
                "首次到价，复核一次才判定",
                "仅当日有效",
                "仅在人工判断有效时",
                "仅在当日首次到价时",
                "e3.a触发则核价",
                "未触发止盈或长期全退（e3.a）时",
            )
        ),
        *(
            {"when": f"{DAILY}{more}。"}
            for more in (
                "直到e2.a触发才核价",
                "直到e2.a触发，才判定",
                "除非e2.a已触发才判定",
                "除非e2.a已触发，继续等待",
                "除非e2.a已触发，否则不判定",
                "除非e2.a已触发，否则就不判定",
                "除非e2.a已触发；否则就继续等待",
                "直到e2.a触发，则核价",
                "直到e2.a触发时核价",
                "e2.a触发前继续等待",
                "e2.a未确认前继续等待",
                "e2.a触发后停止等待",
                "未触发e2.a则放弃",
            )
        ),
        *(
            {"when": f"{start}，{DAILY}且未触发e2.a时。"}
            for start in (
                "从2031年2月3日起",
                "从下周一起",
                "从第二个正常交易日起",
                "从首次进入区间的次日起",
                "从到价的下一交易日起",
                "从到价当日起",
                "首次到价，从下一交易日起",
                "如果首次进入区间，从当日起",
                "本交易日不核价",
            )
        ),
        {"when": f"{DAILY}并非未触发e2.a时。"},
        {"when": "美东15:30核价一次，且未触发e2.a时。"},
        {"when": "下一交易日美东15:30核价一次，且未触发e2.a时。"},
        {"when": "每个正常交易日15:30核价，且未触发e2.a时。"},
        {"when": "每个正常交易日美东15:30和10:30核价，且未触发e2.a时。"},
        {"when": f"{DAILY}高于55美元继续等待。"},
        {"when": f"{DAILY}仅在第一档仍有效时。", "guard": ""},
        {"when": f"{DAILY}且没有触发暂停买入时。", "guard": ""},
        *(
            {
                "when": f"每个正常交易日美东{clock}核价，且未触发e2.a时。",
                "look": f"首次在美东{clock}看到TEST报价不高于55美元时，报价",
            }
            for clock in ("9:15", "16:30")
        ),
        {
            "what": "第一档买入区间到达，除非e2.a已触发",
            "question": "否则就不判定。首次进入55美元以下时，报价是否不低于51美元？",
            "when": f"{DAILY}以报价为准。",
        },
        {"question": "报价是否在买入区间？"},
        {"question": "首次进入55美元以下时，报价是否仍在区间？"},
        {"below": "低于或等于51美元。"},
        {
            "question": "首次进入55美元以下时，报价是否不低于56美元？",
            "below": "严格低于56美元。",
            "inside": "大于或等于56美元且小于或等于55美元。",
        },
        {"inside": "大于51美元且小于或等于55美元。"},
        {"inside": "大于或等于51美元且小于或等于56美元。"},
        {"inside": "大于或等于52美元且小于或等于55美元。"},
        {"inside": "大于或等于51美元或小于或等于55美元。"},
        {"look": "首次在美东15:30看到TEST报价低于55美元时，报价"},
        {"look": "首次在美东10:30看到TEST报价不高于55美元时，报价"},
        {"look": "再次在美东15:30看到TEST报价不高于55美元时，报价"},
        {"look": "首次在连续两个交易日美东15:30看到TEST报价不高于55美元时，报价"},
        {"look": "首次在美东15:30看到OTHER报价不高于55美元时，报价"},
        *(
            {"look": [f"首次在美东15:30看到TEST报价不高于{top}美元时，报价" for top in tops]}
            for tops in ((54, 55), (55, 54))
        ),
        {"guard": "第一档仍有效，已触发暂停买入；"},
        {"guard": "第一档仍有效，未触发暂停买入，且财报已公布；"},
        {"guard": "第一档仍有效，未触发暂停买入或e3；"},
        {"guard": "第一档仍有效，未触发e3；"},
        {"guard": "第一档仍有效，未触发暂停买入、首次止盈或长期全退；"},
        {"guard": "第一档仍有效，未触发暂停买入/首次止盈；"},
        *(
            {"guard": f"第一档仍有效，未触发暂停买入{more}；"}
            for more in (
                "并处于均线上方",
                "但处于均线上方",
                "同时站上均线",
                "而站上均线",
                "处于200日均线上方",
                "的情况下财报已公布",
            )
        ),
        {"guard": "第二档仍有效，未触发暂停买入；"},
        {"guard": "财报已经公布；"},
        {"guard": ["第一档仍有效，未触发暂停买入；", "第一档仍有效，未触发长期全退；"]},
    ],
)
def test_any_other_condition_of_a_timed_entry_zone_is_not_left_out(words):
    assert not market_checks.recurring(entry_zone(**words), "TEST")


async def test_a_buy_zone_of_ordinary_trading_days_is_priced_at_its_minute(app, monkeypatch):
    day = "正常交易日"
    point = entry_zone(
        guard="",
        when=f"从下一{day}起，每个{day}美东15:30由系统核价，高于55美元继续等待。",
        look=f"首次在{day}美东15:30看到TEST报价不高于55美元时，报价",
    )
    aid = save(app, point)
    monkeypatch.setattr(app.research.market, "execution_quotes", True, raising=False)
    current = app.planner._current("TEST")
    shown = app.planner.view("TEST", None)["graph"]["events"][0]
    assert shown["recurring"] == "每个交易日 15:30 ET 核价"
    app.reviews.observe_quote(*current, {"as_of": iso(PRIOR), "price": 53}, PRIOR)  # the day it was written
    app.reviews.observe_quote(*current, {"as_of": iso(DUE), "price": 55.01}, DUE)
    assert not app.store.event_reviews(aid)
    app.reviews.observe_quote(*current, {"as_of": iso(DUE), "price": 55}, DUE)
    await asyncio.gather(*list(app._tasks))
    app.planner._tell.assert_awaited_once()
    assert app.store.event_reviews(aid)["c1"]["review"]["verdict"]["answer"] == "b"
    assert not app.store.plan_states(aid)  # it is for the reader to approve
    app.llm.structured.assert_not_called()


def test_what_trades_after_an_early_close_is_no_price_of_the_session():
    days = [date(2024, 1, 1) + timedelta(days=n) for n in range(6 * 365)]
    assert " ".join(f"{day:%Y-%m-%d}" for day in days if closes_early(day)) == (
        "2024-07-03 2024-11-29 2024-12-24 2025-07-03 2025-11-28 2025-12-24 2026-11-27 2026-12-24 "
        "2027-11-26 2028-07-03 2028-11-24 2029-07-03 2029-11-23 2029-12-24"
    )
    rule = market_checks.recurring(entry_zone(), "TEST")
    christmas_eve = datetime(2031, 12, 24, 15, 30, tzinfo=MARKET_TZ)
    for moment, counts in ((christmas_eve, False), (christmas_eve - timedelta(days=1), True)):
        assert rule.accepts({"as_of": iso(moment)}, moment, iso(PRIOR)) is counts
    touch = market_checks.Rule("≥", 80, "touch")
    for moment, counts in (
        (christmas_eve.replace(hour=12), True),
        (christmas_eve.replace(hour=13, minute=0), False),
    ):
        assert touch.accepts({"as_of": iso(moment)}, moment, iso(PRIOR)) is counts


async def test_a_clear_manual_indicator_becomes_a_proposal_after_a_failed_initial_check(app, monkeypatch):
    aid = save(app, price_point() | {"when": "操作前必须人工核价"})
    app.planner._judge = AsyncMock(
        side_effect=[
            {"answer": "unclear", "by": "指标", "reasoning": "no quote", "rethink": False},
            {"answer": "a", "by": "指标", "reasoning": "51 > 50", "rethink": False},
        ]
    )
    await app.planner.tick()
    await asyncio.gather(*list(app._tasks))
    assert not app.planner.pending()
    now = DUE + timedelta(seconds=31)
    monkeypatch.setattr(planner, "utcnow", lambda: now)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: now)
    await app.planner.tick()
    await asyncio.gather(*list(app._tasks))
    assert app.planner.pending()[0]["step"] == "c1"
    proposal = app.planner.view("TEST", None)["graph"]["events"][0]
    assert not proposal["followup"] and proposal["proposed_outcome"] == "a"
    assert not proposal["review"]["review"]["applied"]
    await app.reviews.approve("TEST", aid, "c1", "a", proposal["review"]["fingerprint"])
    assert not app.planner.pending()


async def test_corrected_publication_voids_an_unapproved_finding_and_reopens_research(app):
    aid = save(app, event(when="必须人工复核", at="2031-01-03 15:30"))
    item = story()
    app.store.add_news(item)
    current = app.store.disclosure_news("TEST", "2031", "2032")[0]
    app.reviews.reader.gather.return_value.documents[0].update(
        news_id=current["id"], version=current["version"]
    )
    app.reviews.register(DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    old = app.store.event_reviews(aid)["c1"]
    assert app.planner.pending()
    app.store.refresh_news({**item, "content": "Corrected: the forecast is withdrawn."})
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", aid, "c1", "a", old["fingerprint"])
    app.reviews.register(DUE)
    row = app.store.next_reviews(DUE)[0]
    assert row["status"] == "retry" and not row["review"] and not app.planner.pending()
    app.reviews.reader.gather.return_value = Bundle("TEST")
    await app.reviews.review(row, DUE)
    assert not app.planner.pending() and app.store.event_reviews(aid)["c1"]["status"] == "waiting_evidence"
    states = app.store.plan_states(aid)
    assert states["c1"]["verdict"]["answer"] == "unclear"
    assert not plan.happened(app.store.advisory(aid)["analysis"]["plan"], states)


async def test_conflicting_calendar_dates_accelerate_search_but_never_supply_an_earnings_result(
    app, monkeypatch
):
    point = event(when="等待正式发布", at=None, fiscal_period="2031Q1")
    aid = save(app, point)
    app.research.earnings_calendar = AsyncMock(
        return_value={
            "dates": [{"date": "2031-01-06", "session": "after_close"}],
            "elsewhere": [{"date": "2031-01-03", "source": "Other"}],
        }
    )
    reader = app.reviews.reader
    reader._articles, reader._filings, reader.snapshot = AsyncMock(), AsyncMock(), AsyncMock()
    reader.releases = AsyncMock(
        return_value=[
            {
                "title": "Example to report first quarter fiscal 2031 financial results",
                "published_at": iso(DUE),
            },
            {"title": "Example reports Q1 2030 financial results", "published_at": iso(DUE)},
        ]
    )
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert app.reviews.calendar_days(aid, "c1") == ["2031-01-03", "2031-01-06"]
    assert not app.reviews._near_publication(DUE + timedelta(seconds=29))
    assert not app.reviews._near_publication(DUE.replace(day=6, hour=10))
    assert app.reviews._near_publication(DUE.replace(day=6, hour=16)) == {"TEST"}
    assert not app.store.event_reviews(aid) and not app.store.plan_states(aid)
    assert not app.llm.structured.called
    published = DUE + timedelta(seconds=30)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: published)
    reader.releases.return_value = [
        {"title": "Example reports Q1 2031 financial results", "published_at": iso(published)}
    ]
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert not app.reviews.calendar_days(aid, "c1")
    assert app.store.event_reviews(aid)["c1"]["review_at"] == iso(published)
    assert not app.llm.structured.called
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert app.store.plan_states(aid)["c1"]["verdict"]["answer"] == "a"


async def test_news_gate_can_start_an_undated_source_check_but_cannot_select_its_outcome(app):
    point = event(at=None, when="等公司公告", what="合同公告", question="签约了吗？")
    aid = save(app, point)
    news = story() | {"title": "Example signs contract", "published_at": iso(DUE)}
    nid = app.store.add_news(news)
    app.llm.structured.return_value = planner.Bearing(
        event="c1", outcome="a", effect="outcome", reason="headline"
    )
    found = await app.planner.weigh("TEST", [app.store.news(nid)])
    assert found["effect"] == "rethink"
    assert app.store.event_reviews(aid)["c1"]["review_at"] == iso(DUE)
    assert not app.store.plan_states(aid) and all(x["status"] != "due" for x in app.planner.pending())
    assert app._wakes["checkpoint_review"].is_set()


async def test_timed_read_gets_versioned_text_and_a_correction_during_judgment_cannot_decide_it(app):
    point = event(at="2031-01-03 15:30", when="到时人工判断", what="新品进展", question="已交付吗？")
    aid = save(app, point)
    item = story() | {"title": "Example delivers product", "content": "Original evidence. " * 180}
    nid = app.store.add_news(item)
    app.store.execute("UPDATE news SET importance=80 WHERE id=?", (nid,))
    app.research.market_view = AsyncMock(side_effect=TimeoutError)

    async def revised(schema, **args):
        seen = json.loads(args["user"].split("\n", 1)[1])["news_since_plan"]
        assert len(seen) == 1 and seen[0]["excerpt"].startswith("Original evidence.")
        assert len(seen[0]["excerpt"]) == 1800 and "url" not in seen[0]
        app.store.refresh_news(item | {"content": "Corrected. Product not yet delivered."})
        return reading()

    app.llm.structured.side_effect = revised
    advisory, table = app.planner._current("TEST")
    verdict = await app.planner._judge(advisory, table, point)
    assert verdict["answer"] == "unclear" and not app.store.plan_states(aid)


async def test_disclosure_is_classified_but_a_new_trading_step_waits_for_approval(app):
    point = event()
    target = {"id": "t1", "price": 123, "sell_pct": 20, "basis": "touch", "why": "example", "after": ["c1.a"]}
    aid = save(
        app,
        point,
        analysis={
            "summary": "sample",
            "position_cap_pct": 5,
            "plan": {
                "entries": [],
                "targets": [],
                "stop": None,
                "checkpoints": [point],
                "later": {"targets": [target]},
                "summary": "sample",
                "change": "",
            },
        },
    )
    app.reviews.register(DUE)
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["verdict"]["answer"] == "a" and not row["review"]["applied"]
    assert not app.planner._current("TEST")[1]["targets"]
    assert app.planner.pending()[0]["step"] == "c1"
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    assert app.planner._current("TEST")[1]["targets"] == [target]
    verdict = app.store.plan_states(aid)["c1"]["verdict"]
    assert verdict["by"] == "你" and verdict["recommendation"]["fingerprint"] == row["fingerprint"]
    assert verdict["recommendation"]["by"] == row["review"]["verdict"]["by"]
    assert not app.store.standing("TEST")


async def test_slow_followups_cannot_occupy_first_read_slots(app, monkeypatch):
    waiting = [save(app, event(), f"OLD{i}") for i in range(4)]
    urgent = [save(app, event(), f"NEW{i}") for i in range(4)]
    app.reviews.register(DUE)
    for aid in waiting:
        app.store.execute("UPDATE checkpoint_reviews SET failures=1 WHERE advisory_id=?", (aid,))
    gate = asyncio.Event()
    seen = {}

    async def reading(row, now):
        seen[row["advisory_id"]] = row["expedite"]
        await gate.wait()
        app.store.record_review(row, now, status="complete")

    monkeypatch.setattr(app.reviews, "review", reading)
    try:
        await app.reviews.cycle()
        await asyncio.sleep(0)
        assert seen == {**dict.fromkeys(waiting[:2], False), **dict.fromkeys(urgent[:3], True)}
        assert not app.store.event_reviews(urgent[-1])["c1"]["started_at"]
    finally:
        gate.set()
        await asyncio.gather(*list(app._tasks))
    await app.reviews.cycle()
    await asyncio.gather(*list(app._tasks))
    assert set(seen) == set(waiting + urgent)
    assert not app.reviews._active and not app.reviews._fast
