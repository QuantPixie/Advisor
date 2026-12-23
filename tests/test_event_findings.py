"""Where a finding of the monitors goes, what it means for the plan, and what the pages show of it."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest
from test_event_monitor import (  # noqa: F401
    Tape,
    active,
    add,
    headline,
    reader,
    release_page,
    settle,
    since_an_hour,
    tape,
    told,
)
from test_sameness import fake, job, reply
from test_sameness import news as filed
from test_service import a_live_plan, asking, engine  # noqa: F401

from advisor import engine as engine_module
from advisor import event_checks, event_monitor, event_view
from advisor.analytics.credibility import publisher_tier
from advisor.analytics.plan import goes_on
from advisor.event_meter import SEARCH_HELD, SEARCH_LIMIT, Allowance, Unavailable
from advisor.llm import LLMError
from advisor.util import MARKET_TZ, iso, market_day, utcnow

NOTHING = {"effect": "none", "event": "", "outcome": "", "reason": "只是预告，没有新结果。"}
APPROVED = {"effect": "outcome", "event": "c1", "outcome": "a", "reason": "机构已公布批准。"}
AGAIN = {"effect": "rethink", "event": "", "outcome": "", "reason": "许可范围和计划假设不同。"}
DUE, GRANTED = "Nvidia export licence decision due Tuesday", "Correction: Nvidia export licence approved"


def licence(then="卖出一半", **more):
    return asking(None, "出口许可", "是否获批？", then, "按原计划继续", id="e1", **more)


async def a_followed_plan(d, *points):
    """A plan for NVDA and the monitors the service registers for its events, an hour old."""
    d.app.settings.update({"jev": {"enabled": False}, "analysis": {"web_research": False}})
    broker, _, _, advice = await a_live_plan(d.app, checkpoints=[*points] or [licence()])
    d.app.settings.update({"jev": {"enabled": True}, "analysis": {"web_research": True}})
    d.register()
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    d.app.llm.calls.clear()
    return broker, advice, list(d._rows.values())


def unremarkable(d):
    """The newsroom rates everything here at 80. Under this line nothing is worth an analysis of its own."""
    d.app.settings.update({"analysis": {"deep_threshold": 90}})


async def judged(d):
    await d.app._triage_cycle()
    for _ in range(4):
        await settle()


def of_a_feed(uid, title, *, at=None, source="google_news", symbols=("NVDA",), **more):
    article = {"uid": uid, "source": source, "publisher": "Reuters", "title": title, "summary": "", "url": ""}
    return article | {"published_at": at or iso(utcnow()), "content": "", "symbols": [*symbols]} | more


def brings(d, uid, title, **more):
    """An article of an ordinary feed on its way in."""
    d.app._news_arrived(d.app.newsroom.ingest_watched([of_a_feed(uid, title, **more)]))
    return d.store.news_of(uid)


def as_found(title, at, key="k", publisher="Reuters"):
    """The same as a search of the monitors comes upon it."""
    return event_monitor.Document("rss", "Google News", key, title, "", at, publisher=publisher)


def result(d, source="search"):
    (found,) = (row for row in d.store.findings("") if row["source"] == source)
    return found["result"], found["note"]


@pytest.mark.parametrize("worth", [True, False])
async def test_a_finding_is_filed_and_answered_by_the_light_check_alone(active, reader, told, worth):  # noqa: F811
    d = active
    if not worth:
        unremarkable(d)
    broker, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = NOTHING
    await d._report("search", [row], [headline("Nvidia export licence decision expected on Friday")], 900)
    (found,) = d.store.findings("")
    page = d.store.news(found["news_id"])
    assert found["result"] == "checking" and page["source"] == "web" and page["symbols"] == ["NVDA"]
    assert not d.app.llm.calls  # nothing is asked before the newsroom has judged it
    await judged(d)
    assert result(d) == ("none", NOTHING["reason"])
    assert d.app.llm.calls == ["triage", "gate"] and not d.app._waiting()  # no analysis on its account
    assert d.app.last_check("NVDA")["reason"] == NOTHING["reason"]
    page = d.store.news(page["id"])
    assert (page["status"], page["plan_note"]) == ("weighed", NOTHING["reason"])
    said = {"symbol": "NVDA", "state": "left", "note": NOTHING["reason"]}
    assert d.store.answers([page["id"]]) == {page["id"]: [said]}
    assert not told and not broker.sent and not d.store.alerts()


async def test_news_a_monitor_recognises_is_brought_forward_and_weighed_once(active, reader):  # noqa: F811
    d = active
    d.app.settings.update({"analysis": {"debounce_seconds": 600}})
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = NOTHING
    kept = brings(d, "gnews:1", "Nvidia receives its export licence")
    await judged(d)
    (job,) = d.app._queue.values()
    assert job["due"] - job["queued_clock"] > 500
    await d._screen_one(d.store.news(kept["id"]), [row])
    await settle()
    assert job["due"] <= asyncio.get_running_loop().time() + 1 and d.app.llm.calls == ["triage"]
    assert not await d.app._called_for("NVDA", job) and not d.app._follow_ups
    assert result(d, "news") == ("none", NOTHING["reason"]) and d.app.llm.calls == ["triage", "gate"]


@pytest.mark.parametrize("says", [NOTHING, AGAIN])
async def test_a_small_report_a_monitor_recognises_is_asked_about_once_and_stays_news(active, reader, says):  # noqa: F811
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = says
    kept = brings(d, "gnews:1", DUE)
    await judged(d)
    await d._screen_one(d.store.news(kept["id"]), [row])
    await judged(d)
    assert result(d, "news") == (says["effect"], says["reason"]) and questions(d) == [[DUE]]
    if says is AGAIN:
        job = d.app._follow_ups["NVDA"]
        assert job["news_ids"] == [kept["id"]] and await d.app._called_for("NVDA", job)
        assert questions(d) == [[DUE]]
    else:  # that was no answer to the question every report of weight has, so another one has it still
        assert d.store.news(kept["id"])["status"] == "triaged" and not d.app._waiting()
        d.app.settings.update({"analysis": {"deep_threshold": 60}})
        again = brings(d, "gnews:2", DUE)
        await judged(d)
        assert again["cluster_id"] == kept["id"] and d.app._queue["NVDA"]["news_ids"] == [again["id"]]


@pytest.mark.parametrize("more", ["", "It covers every chip the company sells."])
async def test_a_headline_is_asked_about_again_only_where_there_is_more_to_it(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
    more,
):
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    d.app.llm.bearing = NOTHING
    for key, summary in (("1", ""), ("2", more)):
        found = replace(headline(DUE, key, int(key)), summary=summary)
        await d._report("search", [row], [found], 900)
        await judged(d)
    assert len(questions(d)) == (2 if more else 1)
    assert [found["result"] for found in d.store.findings("")] == ["none", "none"]


async def test_an_analysis_asked_for_otherwise_answers_for_no_finding(active, reader):  # noqa: F811
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.plan_checks._busy.add("NVDA")  # the question about it is yet to come
    await d._report("search", [row], [headline(DUE)], 900)
    await judged(d)
    d.app.request_analysis("NVDA", trigger="manual", delay=0)
    job = d.app._queue.pop("NVDA")
    assert job["news_ids"] == [d.store.findings("")[0]["news_id"]] and await d.app._called_for("NVDA", job)
    assert result(d)[0] == "checking"
    d.app._return_news("NVDA", job, saved=True)
    assert result(d)[0] == "checking" and not d.store.read_for("NVDA", job["news_ids"][0])


async def test_a_page_and_a_report_that_come_in_together_are_two_stories(active):  # noqa: F811
    d, at = active, iso(utcnow())
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    both = [
        {"uid": uid, "source": source, "publisher": "Reuters", "title": DUE, "summary": "", "url": ""}
        | {"published_at": at, "content": "", "symbols": ["NVDA"]}
        for uid, source in (("web:1", "web"), ("gnews:1", "google_news"))
    ]
    page, report = d.app.newsroom.ingest_watched(both)
    assert (page["cluster_id"], report["cluster_id"]) == (page["id"], report["id"])


@pytest.mark.parametrize("then", ["按原计划继续", "卖出一半"])
async def test_an_outcome_moves_the_plan_and_calls_the_reader_only_where_there_is_something_to_do(
    active,  # noqa: F811
    reader,  # noqa: F811
    then,
):
    d = active
    unremarkable(d)
    broker, advice, (row,) = await a_followed_plan(d, licence(then))
    reader("yes")
    d.app.llm.bearing = APPROVED
    await d._report("search", [row], [headline("Nvidia receives its export licence")], 900)
    await judged(d)
    state, note = result(d)
    assert state == "outcome" and "出口许可" in note and APPROVED["reason"] in note
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    assert [a["level"] for a in d.store.alerts()] == ([] if then == "按原计划继续" else ["plan"])
    # The plan has moved on, so it is written anew whatever the day's ceiling.
    assert d.app._follow_ups["NVDA"]["uncapped"] and not d.app._queue and not broker.sent


async def test_a_finding_that_upsets_the_plan_has_it_analysed_without_asking_twice(active, reader):  # noqa: F811
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = AGAIN
    await d._report("search", [row], [headline("Nvidia export licence covers fewer chips")], 900)
    await judged(d)
    job = d.app._follow_ups["NVDA"]
    assert job["note"] == AGAIN["reason"] and not job["uncapped"] and result(d)[0] == "rethink"
    d.app.llm.calls.clear()
    assert await d.app._called_for("NVDA", job) and not d.app.llm.calls
    # The day's analyses are used up: the page does not go on saying that one is coming.
    d.app.settings.update({"analysis": {"daily_deep_limit": 1}})
    assert not await d.app._called_for("NVDA", job)
    assert result(d) == ("", "今天的深度分析次数已用完。")


async def test_a_finding_that_was_read_leaves_another_event_alone(active, reader, monkeypatch):  # noqa: F811
    d = active
    unremarkable(d)
    delivery = asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, _, rows = await a_followed_plan(d, licence(), delivery)
    rows.sort(key=lambda row: row["event_id"])
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    d.app.llm.bearing = AGAIN
    both = headline("Nvidia export licence covers fewer chips，新品交付未定")
    await d._report("search", rows[:1], [both], 900)
    await judged(d)
    page = d.store.findings("")[0]["news_id"]
    d.app.plan_checks.written("NVDA", [page])
    assert d.store.read_for("NVDA", page) and not d.store.read_for("AMD", page)
    await d._report("search", rows[1:], [both], 900)
    await judged(d)
    kept = {found["event_id"]: (found["result"], found["note"]) for found in d.store.findings("")}
    assert kept["c1"][0] == "rethink" and kept["c2"] == ("none", "之前的研判已经处理过这条消息。")
    assert d.app.llm.calls.count("gate") == 1


async def test_a_story_told_again_is_not_asked_about_again_and_findings_share_a_question(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = NOTHING
    pause = asyncio.Event()

    async def spacing(seconds, sleep=asyncio.sleep):
        await (pause.wait() if seconds == event_checks.SPACING else sleep(seconds))

    monkeypatch.setattr(event_checks.asyncio, "sleep", spacing)
    await d._report("search", [row], [headline("Nvidia export licence decision expected", "1")], 900)
    await judged(d)
    again = headline("Nvidia export licence decision expected", "2")
    others = [
        headline("Agency sets export licence hearing", "3"),
        headline("Court reviews Nvidia export licence terms", "4"),
    ]
    await d._report("search", [row], [again, *others], 900)
    await judged(d)
    assert d.app.llm.calls.count("gate") == 1  # the next question waits, and all of these share it
    pause.set()
    await judged(d)
    assert d.app.llm.calls.count("gate") == 2
    assert {f["result"] for f in d.store.findings("")} == {"none"}
    asked = d.app.llm.prompts[-1]
    assert "hearing" in asked and "Court reviews" in asked and asked.count("decision expected") <= 1


async def test_a_story_nobody_judges_in_time_is_held_against_the_plan_as_it_stands(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = NOTHING
    await d._report("search", [row], [headline("Nvidia export licence decision expected")], 900)
    d.app.plan_checks.overdue()
    await settle()
    assert result(d)[0] == "checking" and not d.app.llm.calls
    # A restart in between: what was being looked at is taken up again, a web check is over.
    d.store.observe_event(row, "move", "1", "1 分钟涨跌 -8.00%。", "lead", result="looking")
    hours_ago = iso(utcnow() - timedelta(hours=3))
    d.store.execute("UPDATE event_observations SET at=? WHERE result='looking'", (hours_ago,))
    d.app.plan_checks = event_checks.PlanChecks(d.app)
    d.app.plan_checks.resume()
    assert result(d, "move") == ("", "服务重启，这次联网查证没有完成。")
    later = utcnow() + event_checks.WAIT
    monkeypatch.setattr(event_checks, "utcnow", lambda: later)
    d.app.plan_checks.overdue()
    for _ in range(4):
        await settle()
    assert result(d)[0] == "none" and d.app.llm.calls == ["gate"]
    await judged(d)  # the newsroom gets to it after all, and it is not asked about again
    (page,) = d.store.query("SELECT importance FROM news")
    assert page["importance"] and d.app.llm.calls.count("gate") == 1 and not d.app._waiting()


@pytest.mark.parametrize("worth", [True, False])
@pytest.mark.parametrize("answer", ["fails", "switched off"])
async def test_a_check_that_cannot_be_made_leaves_what_is_worth_it_to_an_analysis(
    active,  # noqa: F811
    reader,  # noqa: F811
    told,  # noqa: F811
    answer,
    worth,
):
    d = active
    if not worth:
        unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = RuntimeError("model channel down")
    d.app.settings.update({"analysis": {"weigh_news": answer == "fails"}})
    await d._report("search", [row], [headline("Nvidia export licence decision expected")], 900)
    await judged(d)
    if worth:
        assert result(d) == ("rethink", "") and list(d.app._follow_ups) == ["NVDA"]
    else:
        assert result(d) == ("", "没能对照计划，线索已保留。" if answer == "fails" else "")
    assert bool(d.app._waiting()) is worth and not told and not d.store.plan_states(advice["id"])


@pytest.mark.parametrize("pledge", ["order", "watch"])
async def test_a_plan_with_an_order_or_a_signed_watch_on_an_event_is_left_to_those(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
    pledge,
):
    d = active
    d.app.settings.update({"analysis": {"debounce_seconds": 600}})
    points = licence(), asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, advice, rows = await a_followed_plan(d, *points)
    first, second = sorted(rows, key=lambda r: r["event_id"])
    where, name = (d.store, "review_has_order") if pledge == "order" else (d.app.planner, "source_watched")
    monkeypatch.setattr(where, name, lambda aid, step=None: step in (None, "c1"))
    monkeypatch.setattr(event_checks, "SPACING", 0)
    reader("yes")
    d.app.llm.bearing = AGAIN
    await d._report("search", [first], [headline("Nvidia receives its export licence", "1")], 900)
    assert result(d) == ("", "")  # the event itself: its own judgment has it, and nobody else looks
    # Another event of the same plan: no analysis is brought forward, for a new plan ends such an order.
    await d._report("search", [second], [headline("Nvidia 新品交付提前完成", "2")], 900)
    await judged(d)
    (job,) = d.app._follow_ups.values()
    assert job["due"] - job["queued_clock"] > 500 and d.app.llm.calls == ["triage", "gate"]
    unremarkable(d)
    d.app._follow_ups.clear()
    await d._report("search", [second], [headline("Nvidia 第二款新品交付推迟", "3")], 900)
    await judged(d)
    noted = [f["note"] for f in d.store.findings("") if f["event_id"] == "c2"]
    assert any("到点按原条件判断" in note for note in noted) and d.app.llm.calls.count("gate") == 1
    assert not d.app._waiting() and not d.store.plan_states(advice["id"])


SALE = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "利空确认，先降一半"}


async def confirmed_in_advance(d, *, on):
    """The same plan with one order the reader has confirmed: for the outcome of the first event, or for
    a tranche that this outcome would withdraw."""
    app = d.app
    app.settings.update({"jev": {"enabled": False}, "analysis": {"web_research": False}})
    due = (utcnow() + timedelta(days=2)).astimezone(MARKET_TZ)
    points = [
        asking(f"{due:%Y-%m-%d %H:%M}", "出口许可", "是否获批？", "先卖一半", "按原计划继续", id="e1"),
        asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2"),
    ]
    more = {"exits": [SALE | {"after": ["e1.a"], "until": []}]}
    if on == "tranche":
        await app.research.refresh_quotes(["NVDA"])
        price = round(app.research.quote("NVDA")["price"] * 0.96, 2)
        entry = {"price": price, "weight_pct": 33, "why": "获批就不买这一批", "after": [], "until": ["e1.a"]}
        more = {"entries": [entry]}
    broker, desk, watch, advice = await a_live_plan(app, checkpoints=points, **more)
    app.settings.update({"trading": {"standing": True, "standing_on_model": True}})
    if on == "tranche":
        step, branch = "b2", "due"
        ticket = {"side": "buy", "type": "limit", "shares": 1, "limit_price": price, "time_in_force": "gtc"}
    else:
        step, branch = "c1", "a"
        ticket = {"side": "sell", "type": "market", "sell_pct": 50, "time_in_force": "day"}
    terms = app.planner.standing_terms("NVDA", step, branch)
    prepared = await desk.prepare_standing(watch, ticket, step_id=step, branch=branch, **terms)
    desk.authorise(watch, prepared["confirmation"])
    app.settings.update({"jev": {"enabled": True}, "analysis": {"web_research": True}})
    d.register()
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    app.llm.calls.clear()
    return broker, advice, sorted(d._rows.values(), key=lambda r: r["event_id"])


@pytest.mark.parametrize("on", ["event", "tranche"])
@pytest.mark.parametrize("worth", [True, False])
async def test_a_finding_has_the_plan_analysed_again_before_it_can_end_an_order(active, reader, on, worth):  # noqa: F811
    d = active
    d.app.settings.update({"analysis": {"debounce_seconds": 600, "daily_deep_limit": 1}})
    if not worth:
        unremarkable(d)
    broker, advice, rows = await confirmed_in_advance(d, on=on)
    row = rows[1 if on == "event" else 0]
    reader("yes")
    d.app.llm.bearing = APPROVED
    await d._report("search", [row], [headline("Nvidia 新品交付，出口许可获批")], 900)
    await judged(d)
    if on == "event" and not worth:  # left to the order: judged on its own terms when it is due
        assert "到点按原条件判断" in result(d)[1] and not d.app._waiting()
    else:
        (job,) = d.app._follow_ups.values()
        assert await d.app._called_for("NVDA", job) and job["uncapped"]  # whatever the day's ceiling
        state, note = result(d)
        assert state == "rethink" and "照此会停掉你已预授权的订单" in note and note in job["note"]
        assert d.app.llm.calls.count("gate") == 1 and not d.app._queue
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not broker.sent
    assert not d.store.plan_states(advice["id"]) and not d.store.alerts()


@pytest.mark.parametrize("way", ["turned down by the fast reader", "older than the monitor"])
@pytest.mark.parametrize("before", ["", "for another stock", "read for another stock"])
async def test_a_page_about_no_event_is_held_against_the_plan_and_ends_no_order_by_itself(
    active,  # noqa: F811
    reader,  # noqa: F811
    way,
    before,
):
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="event")
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    d.app.llm.bearing = APPROVED
    title, at = "Nvidia export licence approved", utcnow() - timedelta(minutes=1)
    at -= timedelta(hours=2 if way.startswith("older") else 0)
    page = ("page", "news.example", "1", title, "https://news.example/story", iso(at))
    page = event_monitor.Document(*page, publisher="news.example")
    if before:  # a move of that one led to the same page
        await d._found("AMD", page, [])
        if before.startswith("read"):
            await judged(d)
            d.store.set_news_status([d.store.news_of("web:1")["id"]], "analyzed")
            d.app._follow_ups.clear()
    await d._found("NVDA", page, rows)
    await judged(d)
    job = d.app._follow_ups["NVDA"]
    assert await d.app._called_for("NVDA", job) and job["uncapped"]
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not broker.sent
    assert not d.store.plan_states(advice["id"]) and not d.store.alerts()


async def approved_by_a_page_alone(d, row):
    """A monitor comes upon the approval. An order hangs on it, so the plan is analysed again first."""
    at = iso(utcnow() - timedelta(minutes=1))
    await d._report("search", [row], [as_found("Nvidia export licence approved", at)], 900)
    await judged(d)
    return at, d.app._follow_ups.pop("NVDA")


async def rounds(d):
    """What is due begins, and whatever it asks is answered."""
    await d.app._analysis_cycle()
    for _ in range(12):
        await settle()


async def finished(d):
    """The analyses under way are over."""
    async with asyncio.timeout(10):
        while d.app._running:  # noqa: ASYNC110 - the engine has nothing to wait on
            await asyncio.sleep(0.01)


def questions(d):
    """What each question about news was about, by the titles."""
    asked = [json.loads(p.split("\n", 1)[1]) for p in d.app.llm.prompts if '"awaited_events"' in p]
    return [[news["title"] for news in each["news"]] for each in asked]


def writing(d, monkeypatch):
    """From here on an analysis that begins is not finished."""
    begun = []

    async def analyse(watch, **more):
        begun.append(more)
        await asyncio.Event().wait()

    monkeypatch.setattr(d.app.analyst, "analyse", analyse)
    return begun


@pytest.mark.parametrize("words", ["the same report", "a report of its own"])
@pytest.mark.parametrize("when", ["nobody looked", "it waits", "it is being written", "it waits for a retry"])
async def test_a_feed_ends_an_order_as_if_no_monitor_had_found_it_first(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
    words,
    when,
):
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    begun = writing(d, monkeypatch)
    reader("yes")
    d.app.llm.bearing, at, pages = APPROVED, iso(utcnow() - timedelta(minutes=1)), []
    if when != "nobody looked":
        at, pending = await approved_by_a_page_alone(d, rows[0])
        pages = pending["news_ids"][:]
        if when == "it waits":
            d.app._follow_ups["NVDA"] = pending
        elif when == "it is being written":
            d.app._running["NVDA"] = pending
        else:
            d.app._owe("NVDA", pending, "no answer")
            assert "owed" in d.app._follow_ups["NVDA"]
    d.app.llm.prompts.clear()
    title = "Nvidia export licence approved" + ("" if words == "the same report" else " by Washington")
    news = brings(d, "gnews:1", title, at=at)
    await judged(d)
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not questions(d)
    await rounds(d)
    assert d.store.standing("NVDA")[0]["status"] == "void" and not broker.sent
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    assert [alert["level"] for alert in d.store.alerts()] == ["urgent"]
    assert questions(d) == [[title]] and '"seen_since_the_plan":[]' in d.app.llm.prompts[-1]
    # One analysis reads all of it, and no other is left behind.
    under_way = d.app._running["NVDA"]
    if when == "it is being written":
        assert not begun
        added, note = await d.app._take_news("NVDA", under_way)
        assert added == [news["id"]] and APPROVED["reason"] in note
    else:
        (written,) = begun
        assert APPROVED["reason"] in written["note"]
    assert set(under_way["news_ids"]) == {news["id"], *pages} and under_way["uncapped"]
    assert not d.app._waiting() and not d.app._asking


async def test_news_during_an_analysis_a_monitor_called_for_has_a_question_of_its_own(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    d.app.llm.bearing = APPROVED
    _, pending = await approved_by_a_page_alone(d, rows[0])
    d.app._running["NVDA"] = pending
    d.app.llm.prompts.clear()
    opened, answer = asyncio.Event(), d.app.llm.structured

    async def slowly(*args, **more):
        if more["task"] == "gate" and not opened.is_set():
            brings(d, "gnews:1", "Nvidia awaits word on its export licence, again")
            await judged(d)  # a feed revises what is being asked about
            d.app.request_analysis("NVDA", trigger="manual", news_ids=[], delay=0)
            del d.app._running["NVDA"]  # and the analysis is over before the answer
            assert not d.app._lined_up()  # nothing of this stock begins while its news is asked about
            await opened.wait()
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", slowly)
    d.app.llm.bearing = NOTHING
    news = brings(d, "gnews:1", "Nvidia awaits word on its export licence")
    await judged(d)
    await rounds(d)
    assert list(d.app._asking) == ["NVDA"] and not questions(d)
    opened.set()
    for _ in range(4):
        await settle()
    # As it was. What it now says is read by the analysis the reader asked for meanwhile.
    assert questions(d) == [["Nvidia awaits word on its export licence"]]
    assert "licence approved" not in "".join(p for p in d.app.llm.prompts if '"awaited_events"' in p)
    assert d.store.news(news["id"])["status"] == "triaged" and not d.app._asking
    assert d.app._lined_up() == ["NVDA"] and d.app._queue["NVDA"]["news_ids"] == [news["id"]]
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not broker.sent
    assert not d.store.plan_states(advice["id"]) and not d.store.alerts()


async def test_news_a_monitor_recognises_during_its_question_has_no_other(active, reader, monkeypatch):  # noqa: F811
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app._running["NVDA"] = d.app._new_job("news", "", 0.0) | {"follow_up": True}

    async def recognised():
        await d._screen_one(d.store.news_of("gnews:1"), [row])

    answers_what_it_is_shown(d, monkeypatch, recognised)
    brings(d, "gnews:1", DUE)
    await judged(d)
    for _ in range(2):
        await rounds(d)
    assert questions(d) == [[DUE]] and not d.app._waiting() and not d.app._asking
    assert result(d, "news") == ("none", NOTHING["reason"])


async def test_a_question_that_is_cancelled_before_it_begins_holds_nothing_up(active, reader):  # noqa: F811
    d = active
    _, _, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    d.app.llm.bearing = APPROVED
    _, d.app._running["NVDA"] = await approved_by_a_page_alone(d, rows[0])
    brings(d, "gnews:1", "Nvidia awaits word on its export licence")
    await judged(d)
    before = set(d.app._tasks)
    await d.app._analysis_cycle()
    (question,) = set(d.app._tasks) - before
    question.cancel()
    await settle()
    assert not d.app._asking


@pytest.mark.parametrize("worth", [True, False])
async def test_a_preview_has_not_answered_what_a_monitor_finds(active, reader, worth):  # noqa: F811
    d = active
    if not worth:
        unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    before, after = (
        "NVDA export licence decision due Tuesday",
        "NVDA export licence decision approved Tuesday",
    )
    preview = filed(d.app, "gnews:1", before, source="google_news", status="weighed", plan_note="只是预告。")
    kept = filed(d.app, "gnews:2", after, source="google_news", cluster_id=preview["id"])
    d.app._news_arrived([kept])
    assert not d.app._queue  # one story of the feeds, already read
    d.app.llm.bearing = APPROVED
    await d._report("search", [row], [as_found(after, kept["published_at"])], 900)
    await judged(d)
    assert result(d)[0] == "outcome" and questions(d) == [[after]]
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"


@pytest.mark.parametrize("ends", ["written", "failed", "crashed"])
async def test_what_is_found_during_an_analysis_is_read_along(active, reader, monkeypatch, ends):  # noqa: F811
    d = active

    async def saved(**kw):  # what is said of the new plan is no part of this
        return {"deliveries": {}}

    monkeypatch.setattr(d.app, "raise_alert", saved)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = AGAIN
    news = brings(d, "gnews:1", "Nvidia export licence covers fewer chips")
    await judged(d)
    answer, found = d.app.llm.answer, []

    async def meanwhile(*args, **more):
        if more["task"] != "analysis" or found:
            return await answer(*args, **more)
        await d._report("search", [row], [headline("Agency narrows the terms of the export licence")], 900)
        await judged(d)
        found.extend(d.app._follow_ups["NVDA"]["news_ids"])
        if ends == "written":
            return await answer(*args, **more)
        await more["refresh_material"]()
        raise LLMError("no answer") if ends == "failed" else RuntimeError("a fault of ours")

    monkeypatch.setattr(d.app.llm, "answer", meanwhile)
    await d.app._analysis_cycle()
    await finished(d)
    (finding,) = d.store.findings("")
    assert len(found) == 1 and not d.app._running and finding["owed"] == (ends != "written")
    if ends == "written":
        written = d.store.latest_advisory("NVDA")
        assert written["id"] != advice["id"] and {news["id"], *found} <= set(written["news_ids"])
        assert not d.app._waiting()
    elif ends == "crashed":  # the analysis is lost, and what had waited for itself is not
        assert d.app._follow_ups["NVDA"]["news_ids"] == found and not d.app._queue
    else:
        owed = d.app._queue["NVDA"]
        assert "owed" in owed and {news["id"], *found} <= set(owed["news_ids"]) and not d.app._follow_ups
        # Asked for by the plan it waits for no retry, and its news is weighed once more. The finding is no
        # part of that question, nor lost with the answer to it.
        d.app.llm.prompts.clear()
        d.app.llm.bearing = NOTHING
        d.app.request_analysis("NVDA", trigger="plan", news_ids=[], delay=0)
        assert not await d.app._called_for("NVDA", d.app._queue.pop("NVDA"))
        d.app._return_news("NVDA", owed)
        assert questions(d) == [["Nvidia export licence covers fewer chips"]]
        assert d.app._follow_ups["NVDA"]["news_ids"] == found and not d.app._queue
        assert d.store.news(found[0])["status"] == "triaged"


@pytest.mark.parametrize("trigger", ["plan", "scheduled"])
@pytest.mark.parametrize("says", ["nothing", "approved"])
async def test_a_page_in_an_analysis_asked_for_otherwise_is_no_part_of_the_question_about_news(
    active,  # noqa: F811
    reader,  # noqa: F811
    trigger,
    says,
):
    d = active
    broker, _, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    d.app.llm.bearing = APPROVED
    _, pending = await approved_by_a_page_alone(d, rows[0])
    (page,) = pending["news_ids"]
    d.app.request_analysis("NVDA", trigger=trigger)
    title = "Nvidia appoints a finance chief" if says == "nothing" else "Washington lets Nvidia ship to China"
    news = brings(d, "gnews:1", title)
    await judged(d)
    d.app.llm.prompts.clear()
    d.app.llm.bearing = NOTHING if says == "nothing" else APPROVED
    job = d.app._queue["NVDA"]
    assert set(job["news_ids"]) == {page, news["id"]} and job["trigger"] == "news"
    assert await d.app._called_for("NVDA", job) is (says == "approved")
    assert questions(d) == [[title]] and "licence approved" not in d.app.llm.prompts[-1]
    assert d.store.standing("NVDA")[0]["status"] == ("armed" if says == "nothing" else "void")
    assert d.store.news(page)["status"] == "triaged" and page in job["news_ids"] and not broker.sent


@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize("found_by", ["a feed", "a monitor"])
async def test_a_stock_removed_during_a_question_is_left_alone(active, reader, monkeypatch, found_by, again):  # noqa: F811
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("yes")
    answer, taken = d.app.llm.structured, []

    async def meanwhile(*args, **more):
        if more["task"] == "gate" and not taken:
            (old,) = d.store.query("SELECT id FROM news")
            d.app.remove_symbol("NVDA")
            if again:
                d.store.add_watch("NVDA", "NVIDIA Corp", None)
            new = brings(d, "gnews:2", "AMD export licence approved", symbols=("AMD",))
            assert new["id"] > old["id"]  # the number of what is gone is not given to another
            taken.append(new["id"])
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", meanwhile)
    d.app.llm.bearing, title = APPROVED, "Nvidia export licence approved"
    if found_by == "a feed":
        d.app._running["NVDA"] = d.app._new_job("news", "", 0.0) | {"follow_up": True}
        brings(d, "gnews:1", title)
        await judged(d)
        await rounds(d)
    else:
        await d._report("search", rows[:1], [headline(title)], 900)
        await judged(d)
    assert len(taken) == 1 and questions(d) == [[title]]
    assert "NVDA" not in d.app._waiting() and not d.app._asking and not broker.sent
    assert not d.store.plan_states(advice["id"]) and not d.store.alerts()
    d.store.execute("DELETE FROM news")
    d.store._last_news_id = 0  # after a restart the number may be another's
    brings(d, "gnews:3", "AMD export licence delayed", symbols=("AMD",))
    assert all(found["news_id"] is None for found in d.store.findings(""))


async def test_a_corrected_report_has_a_question_of_its_own(active, monkeypatch):  # noqa: F811
    d = active
    broker, _, _ = await confirmed_in_advance(d, on="tranche")
    d.app.settings.update({"jev": {"enabled": False}, "analysis": {"web_research": False}})
    filed(d.app, "gnews:0", "Washington considers Nvidia request", source="google_news", status="analyzed")
    fake(d.app, reply("match", "1"), reply("relation", "development"))
    brings(d, "gnews:1", "US approves Nvidia shipments")
    await judged(d)
    answer = d.app.llm.structured

    async def corrected(*args, **more):
        if more["task"] == "gate":
            d.app.llm.bearing = NOTHING if questions(d) else APPROVED
            if not questions(d):
                brings(d, "gnews:1", "Correction: Nvidia request still pending")
                await judged(d)
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", corrected)
    for expected in (1, 2):  # the answer is about a text that is gone, so it ends nothing
        assert not await d.app._called_for("NVDA", d.app._queue.pop("NVDA"))
        assert len(questions(d)) == expected
    assert questions(d) == [["US approves Nvidia shipments"], ["Correction: Nvidia request still pending"]]
    first, second = (p for p in d.app.llm.prompts if '"awaited_events"' in p)
    assert '"earlier_coverage"' in first and '"earlier_coverage"' not in second
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not broker.sent


async def test_an_answer_about_a_former_body_does_not_count(active, monkeypatch):  # noqa: F811
    """The headline stays as it was, and the report under it says the opposite."""
    d = active
    await confirmed_in_advance(d, on="tranche")
    title, claims = "Nvidia export licence litigation update", []
    settled = "Nvidia settled the case and the export licence was approved."
    answer = d.app.llm.structured

    async def structured(*args, **more):
        if more["task"] == "gate":
            facts = json.loads(more["user"].split("\n", 1)[1])["observations"]
            claims.append([fact["claim"] for fact in facts])
            if len(claims) == 1:
                denied = "Nvidia denied the case was settled. The export licence is pending."
                brings(d, "alpaca:1", title, source="alpaca", content=denied)
                await judged(d)
            d.app.llm.bearing = APPROVED if settled in claims[-1] else NOTHING
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    brings(d, "alpaca:1", title, source="alpaca", content=settled)
    await judged(d)
    for _ in range(2):
        await rounds(d)
    assert len(claims) == 2 and settled in claims[0] and settled not in claims[1]
    assert d.store.standing("NVDA")[0]["status"] == "armed" and not d.app._waiting()


async def test_what_was_said_of_a_revised_report_is_not_said_of_the_rest(active, monkeypatch):  # noqa: F811
    d = active
    await a_followed_plan(d)

    async def revision():
        brings(d, "gnews:1", GRANTED)

    answers_what_it_is_shown(d, monkeypatch, revision)
    news = [brings(d, "gnews:1", DUE), brings(d, "gnews:2", "Nvidia opens a plant")]
    earlier = [{"title": DUE, "earlier": "Washington reviews Nvidia's request"}]
    bearing = await d.app.planner.weigh("NVDA", news, earlier_coverage=earlier)
    assert bearing["effect"] == "none"
    assert questions(d) == [[DUE, "Nvidia opens a plant"], ["Nvidia opens a plant"]]
    first, second = (prompt for prompt in d.app.llm.prompts if '"awaited_events"' in prompt)
    assert '"earlier_coverage"' in first and '"earlier_coverage"' not in second


@pytest.mark.parametrize("weight", ["worth an analysis", "of no weight"])
async def test_a_report_revised_while_its_story_is_compared_is_no_retelling(active, monkeypatch, weight):  # noqa: F811
    """Two outlets tell what is on file already. One turns to something new before that is settled."""
    d = active
    await a_followed_plan(d)

    class Comparing:
        def __init__(self, *_):
            pass

        async def check(self, symbol, leads):
            if weight == "of no weight":
                unremarkable(d)
            brings(d, "gnews:2", GRANTED)
            await judged(d)
            return {leads[0]["cluster_id"]: "没有新的事实。"}, []

    at = iso(utcnow() - timedelta(minutes=3))
    for uid in ("gnews:1", "gnews:2"):
        brings(d, uid, DUE, at=at)
    await judged(d)
    job = d.app._running["NVDA"] = d.app._queue.pop("NVDA")
    with monkeypatch.context() as patched:
        patched.setattr(engine_module, "SameStory", Comparing)
        assert not await d.app._called_for("NVDA", job)
    del d.app._running["NVDA"]
    d.app._return_news("NVDA", job)
    kept = d.store.news_of("gnews:2")
    assert not questions(d) and kept["title"] == GRANTED and kept["importance"]
    waiting = [job["news_ids"] for job in d.app._waiting().values()]
    assert waiting == ([[kept["id"]]] if weight == "worth an analysis" else [])


def answers_what_it_is_shown(d, monkeypatch, meanwhile):
    """The model goes by the words in front of it. ``meanwhile`` happens during its first question."""
    answer, asked = d.app.llm.structured, []

    async def structured(*args, **more):
        if more["task"] == "gate":
            shown = json.loads(more["user"].split("\n", 1)[1])["news"]
            asked.append(shown)
            if len(asked) == 1:
                await meanwhile()
            d.app.llm.bearing = APPROVED if "approved" in str(shown) else NOTHING
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)


@pytest.mark.parametrize("place", ["by itself", "beside an analysis", "during an analysis"])
@pytest.mark.parametrize("corrects", ["the one shown", "the other"])
@pytest.mark.parametrize("comes", ["first", "second"])
@pytest.mark.parametrize("newsroom", ["in time", "later"])
async def test_an_answer_is_about_the_words_it_was_asked_about(
    active,  # noqa: F811
    monkeypatch,
    place,
    corrects,
    comes,
    newsroom,
):
    """Two outlets tell a story, and one of them corrects its report during the question."""
    d = active
    broker, advice, _ = await confirmed_in_advance(d, on="tranche")
    at, corrected = iso(utcnow() - timedelta(minutes=3)), "gnews:1" if comes == "first" else "gnews:2"
    known, unknown = ("Reuters", "A blog") if corrects == "the one shown" else ("A blog", "Reuters")
    under_way = d.app._new_job("news", "", 0.0) | {"follow_up": True}

    async def correction():
        brings(d, corrected, GRANTED)
        if newsroom == "in time":
            await judged(d)

    async def ask():
        await judged(d)
        if place != "during an analysis":
            await rounds(d)
        elif under_way.get("incoming_news"):
            await d.app._take_news("NVDA", under_way)

    answers_what_it_is_shown(d, monkeypatch, correction)
    writing(d, monkeypatch)
    if place != "by itself":
        d.app._running["NVDA"] = under_way
    if place == "during an analysis":
        del under_way["follow_up"]
    for uid in ("gnews:1", "gnews:2"):
        brings(d, uid, DUE, at=at, publisher=known if uid == corrected else unknown)
    first, second = (d.store.news_of(uid) for uid in ("gnews:1", "gnews:2"))
    assert first["cluster_id"] == second["cluster_id"] == first["id"]
    for _ in range(3):
        await ask()
    if place == "beside an analysis":  # what calls for one is read by the one under way
        await d.app._take_news("NVDA", under_way)
    asked = questions(d)
    assert asked[0] == [DUE] and [GRANTED in each for each in asked].count(True) == 1
    assert d.store.standing("NVDA")[0]["status"] == "void" and not broker.sent
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    first, second = (d.store.news_of(uid) for uid in ("gnews:1", "gnews:2"))
    (other,) = (row for row in (first, second) if row["uid"] != corrected)
    assert first["cluster_id"] == first["id"] and second["cluster_id"] == second["id"]
    # The other report has its answer too, by itself or beside the correction.
    assert other["status"] == "weighed" or other["id"] in d.app._running["NVDA"]["news_ids"]
    assert not d.app._waiting() and not d.app._asking


@pytest.mark.parametrize("when", ["while it waits", "during the question"])
@pytest.mark.parametrize("asks", ["the news", "the plan as well"])
async def test_a_revision_is_judged_by_the_newsroom_before_it_is_asked_about(active, monkeypatch, when, asks):  # noqa: F811
    d = active
    await confirmed_in_advance(d, on="tranche")
    begun, title, asked = writing(d, monkeypatch), "Nvidia export licence hearing", []

    async def revision():
        brings(d, "alpaca:1", title, source="alpaca", content="The regulator has granted the permit.")

    if when == "during the question":
        answers_what_it_is_shown(d, monkeypatch, revision)
        asked = [[title]]
    brings(d, "alpaca:1", title, source="alpaca", content="The hearing opens at nine.")
    await judged(d)
    if asks == "the plan as well":
        d.app.request_analysis("NVDA", trigger="plan", news_ids=[], delay=0)
    if when == "while it waits":
        await revision()
    d.app.llm.bearing = NOTHING
    await rounds(d)
    kept = d.store.news_of("alpaca:1")
    assert questions(d) == asked and kept["status"] == "new" and not d.app._waiting()
    assert len(begun) == (asks == "the plan as well")  # what the plan called for does not wait
    await judged(d)
    assert d.store.news(kept["id"])["importance"]
    if begun:
        assert d.app._running["NVDA"]["incoming_news"] == [kept["id"]]
        await d.app._take_news("NVDA", d.app._running["NVDA"])
    else:
        assert d.app._queue["NVDA"]["news_ids"] == [kept["id"]]
        await rounds(d)
    assert questions(d) == [*asked, [title]] and d.store.news(kept["id"])["status"] == "weighed"


async def test_what_was_found_of_a_revised_report_still_gets_its_answer(active, reader, monkeypatch):  # noqa: F811
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")

    async def revision():
        unremarkable(d)  # what it says now is worth no analysis
        brings(d, "gnews:1", "Nvidia export licence decision moved to Friday")

    answers_what_it_is_shown(d, monkeypatch, revision)
    kept = brings(d, "gnews:1", DUE)
    await judged(d)
    await d._screen_one(d.store.news(kept["id"]), [row])
    await rounds(d)
    assert result(d, "news")[0] == "checking" and len(questions(d)) == 1
    await judged(d)
    assert result(d, "news") == ("none", NOTHING["reason"]) and not d.app._waiting()
    assert questions(d) == [[DUE], ["Nvidia export licence decision moved to Friday"]]


@pytest.mark.parametrize("corrects", ["the one shown", "the other"])
async def test_a_finding_is_answered_by_the_words_it_was_asked_about_too(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
    corrects,
):
    d = active
    unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)

    async def correction():
        brings(d, "gnews:1", GRANTED)

    answers_what_it_is_shown(d, monkeypatch, correction)
    at, shown = iso(utcnow() - timedelta(minutes=3)), corrects == "the one shown"
    earlier = iso(utcnow() - timedelta(minutes=4))
    d.app.plan_checks._busy.add("NVDA")  # a feed's report and the same from a search share a question
    kept = brings(d, "gnews:1", DUE, at=at, summary="It is to rule on the whole request." if shown else "")
    await judged(d)
    looks = [
        lambda: d._screen_one(d.store.news(kept["id"]), [row]),
        lambda: d._report("search", [row], [as_found(DUE, earlier)], 900),
    ]
    for look in looks if shown else reversed(looks):
        await look()
        await judged(d)
    await d.app.plan_checks._rounds("NVDA")
    assert result(d, "news")[0] == "checking"
    for _ in range(2):
        await judged(d)
    assert questions(d) == [[DUE], *([[DUE]] if shown else []), [GRANTED]]
    assert result(d, "news")[0] == "outcome" and result(d) == ("none", NOTHING["reason"])
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"


async def test_a_corrected_report_leaves_its_story_to_the_others(active):  # noqa: F811
    d, at = active, iso(utcnow() - timedelta(minutes=3))
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    one, two, three = (brings(d, f"gnews:{n}", DUE, at=at)["id"] for n in (1, 2, 3))

    def stories():
        return [d.store.news(news_id)["cluster_id"] for news_id in (one, two, three)]

    assert stories() == [one, one, one]
    brings(d, "gnews:1", GRANTED)
    assert stories() == [one, two, two]
    brings(d, "gnews:3", "Nvidia export licence decision moved to Friday")
    assert stories() == [one, two, three]


@pytest.mark.parametrize("on", ["NVDA", "AMD"])
async def test_a_report_beside_a_correction_joins_what_is_left_of_the_story(active, on):  # noqa: F811
    d, at = active, iso(utcnow() - timedelta(minutes=3))
    for symbol in ("NVDA", "AMD"):
        d.store.add_watch(symbol, symbol + " Corp", None)
    one, two = (brings(d, f"gnews:{n}", DUE, at=at)["id"] for n in (1, 2))
    d.store.link_news_symbols("gnews:2", ["AMD"])
    before = of_a_feed("gnews:3", on + " appoints a finance chief", symbols=[on])
    after = of_a_feed("gnews:4", DUE, symbols=[on])
    d.app.newsroom.ingest_watched([before, of_a_feed("gnews:1", GRANTED), after])
    assert [d.store.news(news_id)["cluster_id"] for news_id in (one, two)] == [one, two]
    assert d.store.news_of("gnews:4")["cluster_id"] == two


async def test_a_preview_that_comes_in_with_the_result_stands_for_itself(active):  # noqa: F811
    d, words = active, "Nvidia export licence {} for advanced chips in China"
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    first, preview, result = (iso(utcnow() - timedelta(minutes=minutes)) for minutes in (5, 4, 3))
    brings(d, "gnews:1", "Washington weighs Nvidia chip sales", at=first, publisher="Benzinga")
    batch = [("gnews:1", words.format("approved"), result), ("gnews:2", words.format("expected"), preview)]
    d.app.newsroom.ingest_watched([of_a_feed(uid, title, at=at) for uid, title, at in batch])
    assert d.store.news_of("gnews:1")["cluster_id"] != d.store.news_of("gnews:2")["cluster_id"]


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("corrected", ["before the question", "during it", "as a story already read"])
async def test_a_correction_judged_during_a_question_is_asked_about(active, monkeypatch, corrected, shared):  # noqa: F811
    d, other = active, "Nvidia appoints a finance chief"
    await confirmed_in_advance(d, on="tranche")
    job = d.app._running["NVDA"] = d.app._new_job("manual", "", 0.0)
    if corrected == "as a story already read":
        job["news_ids"] = [brings(d, "gnews:0", DUE)["id"]]
        await judged(d)
    for number, title in enumerate((DUE, other), 1):
        brings(d, f"gnews:{number}", title)
    await judged(d)
    assert len(job["incoming_news"]) == 2
    if corrected == "before the question":
        brings(d, "gnews:1", GRANTED)

    async def meanwhile():
        if corrected != "before the question":
            brings(d, "gnews:1", GRANTED)
        await judged(d)
        if shared:  # with a stock whose plan it leaves alone, and that has said so already
            d.store.weigh_news([d.store.news_of("gnews:1")["id"]], "与它的计划无关。")

    answers_what_it_is_shown(d, monkeypatch, meanwhile)
    await d.app._take_news("NVDA", job)
    # Where it was corrected during its own question, that is put again about the rest at once.
    first = [sorted([DUE, other]), [other]] if corrected == "during it" else [[other]]
    assert [sorted(titles) for titles in questions(d)] == [*first, [GRANTED]]
    assert d.store.standing("NVDA")[0]["status"] == "void" and not job["incoming_news"]


async def test_the_number_of_a_deleted_report_is_not_given_to_another(active):  # noqa: F811
    d, seen = active, []
    for symbol in ("AMD", "MU", "NVDA"):
        d.store.add_watch(symbol, symbol + " Inc", None)
        seen.append(brings(d, "gnews:" + symbol, symbol + " opens a plant", symbols=(symbol,))["id"])
    for symbol in ("NVDA", "MU"):
        d.app.remove_symbol(symbol)
    brings(d, "gnews:AMD", "AMD opens a plant in Ohio", symbols=("AMD",))  # a revision takes no number
    for number in range(2):
        seen.append(brings(d, f"gnews:{number}", f"AMD pays dividend {number}", symbols=("AMD",))["id"])
    assert seen == list(range(seen[0], seen[0] + 5))


@pytest.mark.parametrize("again", [False, True])
async def test_an_analysis_of_a_removed_stock_reads_nothing_of_another(active, monkeypatch, again):  # noqa: F811
    d = active
    await confirmed_in_advance(d, on="tranche")
    d.store.add_watch("AMD", "AMD Inc", None)
    begun = writing(d, monkeypatch)

    async def removed():
        d.app.remove_symbol("NVDA")
        if again:
            d.store.add_watch("NVDA", "NVIDIA Corp", None)
        brings(d, "gnews:2", "AMD pays a dividend", symbols=("AMD",))

    answers_what_it_is_shown(d, monkeypatch, removed)
    brings(d, "gnews:1", DUE)
    await judged(d)
    await rounds(d)
    assert questions(d) == [[DUE]] and not begun and not d.app._running and not d.app._waiting()
    assert d.store.news_of("gnews:2")["status"] == "new"


@pytest.mark.parametrize("revised", [False, True])
@pytest.mark.parametrize("beside", ["nothing", "an analysis"])
async def test_a_removed_stocks_plan_does_not_move(active, monkeypatch, beside, revised):  # noqa: F811
    d = active
    _, advice, _ = await a_followed_plan(d)
    writing(d, monkeypatch)
    d.store.add_watch("AMD", "AMD Inc", None)
    both, at = ("NVDA", "AMD"), iso(utcnow() - timedelta(minutes=3))

    async def removed():
        d.app.remove_symbol("NVDA")
        if revised:
            brings(d, "gnews:1", "Chip rules: hearing moved to Friday", symbols=both)

    answers_what_it_is_shown(d, monkeypatch, removed)
    for uid, publisher in (("gnews:1", "Reuters"), ("gnews:2", "A blog")):
        kept = brings(
            d, uid, "US lifts the chip rules: exports approved", at=at, publisher=publisher, symbols=both
        )
    await judged(d)
    if beside == "nothing":
        await d.app._called_for("NVDA", d.app._queue.pop("NVDA"))
    else:
        d.app._running["NVDA"] = d.app._new_job("news", "", 0.0) | {"follow_up": True}
        await rounds(d)
    assert d.store.news(kept["id"]) and len(questions(d)) == 1  # on file for the other stock
    assert not d.store.plan_states(advice["id"]) and not d.store.alerts()
    assert "NVDA" not in d.app._waiting()


def restarted(d):
    """The service begins again. What waited in memory is gone."""
    for waiting in (d.app._queue, d.app._follow_ups, d.app._running):
        waiting.clear()
    d.app.plan_checks = event_checks.PlanChecks(d.app)
    d.app.plan_checks.resume()


def a_page(title, key="1"):
    """What a web check of a move opens."""
    url, at = "https://news.example/" + key, iso(utcnow())
    return event_monitor.Document("page", "news.example", key, title, url, at, publisher="news.example")


@pytest.mark.parametrize("answer", ["an outcome", "one that ends an order", "a change"])
@pytest.mark.parametrize("found", ["for an event", "for no event", "for no event, with another"])
async def test_an_analysis_that_was_called_for_outlives_a_restart(active, reader, monkeypatch, answer, found):  # noqa: F811
    d = active

    async def saved(**kw):
        return {"deliveries": {}}

    monkeypatch.setattr(d.app, "raise_alert", saved)
    if answer == "an outcome":
        _, _, rows = await a_followed_plan(d)
    else:  # there is an order in service, which a mere change has nothing to do with
        _, _, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes" if found == "for an event" else "no")
    d.app.llm.bearing = AGAIN if answer == "a change" else APPROVED
    d.app.plan_checks._busy.add("NVDA")
    if found == "for an event":
        await d._report("search", rows[:1], [headline("Nvidia export licence approved")], 900)
    else:
        await d._found("NVDA", a_page("Nvidia export licence approved"), rows)
    if found.endswith("another"):
        await d._found("NVDA", a_page("Nvidia opens a plant", "2"), rows)
    await judged(d)
    monkeypatch.setattr(event_checks, "SPACING", 0)
    await d.app.plan_checks._rounds("NVDA")
    before = d.app._follow_ups["NVDA"]
    assert before["uncapped"] is (answer != "a change")
    d.app.settings.update({"events": {"enabled": False}})
    restarted(d)
    assert not d.app._waiting()
    d.app.settings.update({"events": {"enabled": True}})
    restarted(d)
    after = d.app._follow_ups["NVDA"]
    assert set(after["news_ids"]) == set(before["news_ids"])
    assert after["note"] == before["note"] and after["uncapped"] is before["uncapped"]
    await d.app._analysis_cycle()
    await finished(d)
    assert set(d.store.latest_advisory("NVDA")["news_ids"]) == set(before["news_ids"])
    assert not d.app._waiting()
    restarted(d)  # it has been written since
    assert not d.app._waiting() and d.app.llm.calls.count("gate") == 1


async def test_an_outcome_is_said_with_what_was_found_for_another_event(active, reader):  # noqa: F811
    """Two stories were found for one event, and one of them says how the other event turned out."""
    d = active
    other = asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, _, rows = await a_followed_plan(d, licence(), other)
    reader("yes")
    d.app.llm.bearing = APPROVED
    found = [
        headline("Nvidia export licence approved，新品交付未定"),
        headline("Nvidia 第二款新品交付推迟", "2"),
    ]
    d.app.plan_checks._busy.add("NVDA")
    await d._report("search", [row for row in rows if row["event_id"] == "c2"], found, 900)
    await judged(d)
    await d.app.plan_checks._check("NVDA", d.app.plan_checks._waiting.pop("NVDA"))
    job = d.app._follow_ups["NVDA"]
    assert len(questions(d)) == 1 and job["uncapped"] and "出口许可" in job["note"]
    kept = [(found["result"], found["note"], found["owed"]) for found in d.store.findings("")]
    assert kept == [("rethink", job["note"], 2)] * 2


@pytest.mark.parametrize("on", ["event", "tranche"])
async def test_a_filing_worth_an_analysis_has_it_after_a_restart_too(active, reader, on):  # noqa: F811
    d = active
    d.app.settings.update({"analysis": {"debounce_seconds": 600}})
    _, _, rows = await confirmed_in_advance(d, on=on)
    number, at = "0001045810-26-000123", iso(utcnow() - timedelta(minutes=1))
    url = "https://www.sec.gov/Archives/edgar/data/1045810/x.htm"
    d._filing(event_monitor.Document("sec", "NVDA", number, "8-K", url, at), "sec", [rows[1]])
    filing = brings(d, "sec:" + number, "NVDA 8-K", source="sec", publisher="SEC EDGAR", at=at, url=url)
    await judged(d)
    for _ in range(2):
        (job,) = d.app._queue.values()
        assert job["news_ids"] == [filing["id"]] and result(d, "sec")[0] == "checking"
        # A new plan would end the order on an event of this one, so there it is not brought forward.
        assert (job["due"] - job["queued_clock"] > 500) is (on == "event")
        restarted(d)


@pytest.mark.parametrize("found", ["for no event", "for an event"])
async def test_a_page_nobody_has_answered_for_is_taken_up_after_a_restart(active, reader, found):  # noqa: F811
    d = active
    _, _, rows = await a_followed_plan(d)
    reader("no" if found == "for no event" else "yes")
    page = a_page("Nvidia export licence covers fewer chips")
    await d._found("NVDA", page, rows)
    await d.app.newsroom.triage()  # judged, and the service stops before anybody hears of it
    d.app.llm.bearing = AGAIN
    restarted(d)
    await judged(d)
    assert questions(d) == [[page.title]] and d.app._follow_ups["NVDA"]["note"] == AGAIN["reason"]


async def test_a_page_on_two_stocks_has_an_answer_for_each(active, reader, monkeypatch):  # noqa: F811
    d = active
    await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    d.app.llm.bearing = NOTHING
    page = a_page("Nvidia and AMD await word on their export licences")
    for symbol in ("NVDA", "AMD", "NVDA", "NVDA"):
        await d._found(symbol, page, [])
        await judged(d)
    # The other has no plan yet, so nothing is asked about it and the page goes to its analysis.
    assert questions(d) == [[page.title]] and list(d.app._follow_ups) == ["AMD"]
    restarted(d)
    await judged(d)
    assert questions(d) == [[page.title]] and list(d.app._follow_ups) == ["AMD"]
    # The day's analyses are used up: it is not called for again.
    d.app.settings.update({"analysis": {"daily_deep_limit": 1}})
    assert not await d.app._called_for("AMD", d.app._follow_ups["AMD"])
    restarted(d)
    await judged(d)
    assert not d.app._waiting()


async def test_an_analysis_of_one_stock_answers_a_page_for_no_other(active, reader, monkeypatch):  # noqa: F811
    d = active
    await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    d.app.llm.bearing = AGAIN
    page = a_page("Washington narrows the export licences of Nvidia and AMD")
    for symbol in ("AMD", "NVDA"):
        await d._found(symbol, page, [])
        await judged(d)
    news_id = d.store.news_of("web:1")["id"]
    assert set(d.app._follow_ups) == {"AMD", "NVDA"}
    d.store.set_news_status([news_id], "analyzed")
    d.app.plan_checks.written("AMD", [news_id])
    restarted(d)
    await judged(d)
    assert list(d.app._follow_ups) == ["NVDA"] and d.app._follow_ups["NVDA"]["note"] == AGAIN["reason"]
    assert len(questions(d)) == 1
    d.app.plan_checks.written("NVDA", [news_id])
    restarted(d)
    await judged(d)
    assert not d.app._waiting()


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("removed", [False, True])
async def test_a_page_another_stock_has_read_is_still_asked_about(active, reader, restarts, removed):  # noqa: F811
    d = active
    await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    d.app.llm.bearing = AGAIN
    d.app.plan_checks._busy.add("NVDA")  # the question is yet to come
    page = a_page("Washington narrows the export licences of Nvidia and AMD")
    for symbol in ("AMD", "NVDA"):
        await d._found(symbol, page, [])
        await judged(d)
    news_id = d.store.news_of("web:1")["id"]
    d.store.set_news_status([news_id], "analyzed")
    d.app.plan_checks.written("AMD", [news_id])
    d.app._follow_ups.clear()
    if removed:
        d.app.remove_symbol("AMD")
    if restarts:
        restarted(d)
        await judged(d)
    else:
        await d.app.plan_checks._check("NVDA", d.app.plan_checks._waiting.pop("NVDA"))
    assert questions(d) == [[page.title]] and list(d.app._follow_ups) == ["NVDA"]


@pytest.mark.parametrize("own", ["is to come", "is answered", "waits through a restart"])
async def test_what_a_report_came_to_for_one_stock_settles_nothing_for_another(active, reader, own):  # noqa: F811
    d = active
    _, advice, rows = await confirmed_in_advance(d, on="tranche")
    d.store.add_watch("AMD", "AMD Inc", None)
    d.store.add_advisory(advice | {"symbol": "AMD"})
    reader("yes")
    kept = brings(d, "gnews:1", "Nvidia export licence approved", symbols=("NVDA", "AMD"))
    await judged(d)
    d.app.llm.bearing = NOTHING
    for symbol in ("AMD", "NVDA") if own == "is answered" else ("AMD",):
        assert not await d.app._called_for(symbol, d.app._queue.pop(symbol))
    d.app.llm.bearing = APPROVED
    await d._screen_one(d.store.news(kept["id"]), rows[:1])
    if own == "waits through a restart":
        d.app._queue.clear()
        restarted(d)
    await judged(d)
    asked, order = questions(d), d.store.standing("NVDA")
    assert len(asked) == (2 if own == "is answered" else 1) and order[0]["status"] == "armed"
    assert not d.app._follow_ups
    if own == "is answered":  # the monitors found what its own question has dealt with
        assert result(d, "news") == ("none", NOTHING["reason"]) and not d.app._queue
        return
    # Its own question is still waited for. That one ends the order, as it does without any monitor.
    assert list(d.app._queue) == ["NVDA"] and result(d, "news") == ("checking", "")
    assert await d.app._called_for("NVDA", d.app._queue.pop("NVDA"))
    assert d.store.standing("NVDA")[0]["status"] == "void" and result(d, "news")[0] == "outcome"
    assert not d.app._queue


async def test_a_report_on_two_stocks_is_asked_about_once_for_each(active, reader):  # noqa: F811
    d = active
    _, advice, rows = await confirmed_in_advance(d, on="tranche")
    d.store.add_watch("AMD", "AMD Inc", None)
    d.store.add_advisory(advice | {"symbol": "AMD"})
    reader("yes")
    d.app.llm.bearing = NOTHING
    kept = brings(d, "gnews:1", "Nvidia export licence approved", symbols=("NVDA", "AMD"))
    await judged(d)
    for row in rows:  # found for one event before the answer and for the other after it
        await d._screen_one(d.store.news(kept["id"]), [row])
        await judged(d)
        for symbol in list(d.app._queue):
            assert not await d.app._called_for(symbol, d.app._queue.pop(symbol))
    assert [found["result"] for found in d.store.findings("")] == ["none", "none"]
    assert len(questions(d)) == 2 and not d.app._waiting()


async def test_a_page_copied_elsewhere_is_not_asked_about_again(active, reader, monkeypatch):  # noqa: F811
    d = active
    await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    d.app.llm.bearing = AGAIN
    title = "Washington narrows the export licences of Nvidia and AMD"
    await d._found("AMD", a_page(title), [])
    for key in ("1", "2"):
        await d._found("NVDA", a_page(title, key), [])
        await judged(d)
    assert questions(d) == [[title]] and d.app._follow_ups["NVDA"]["news_ids"] == [1]


@pytest.mark.parametrize("over", [False, True])
async def test_an_answer_for_an_event_lasts_as_long_as_its_plan(active, reader, monkeypatch, over):  # noqa: F811
    d = active
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    d.app.llm.bearing = NOTHING
    await d._report("search", [row], [headline(DUE)], 900)
    await judged(d)
    assert result(d) == ("none", NOTHING["reason"])
    # It is on another stock as well, so what the news list says of it is no answer for either.
    d.store.add_watch("AMD", "AMD Inc", None)
    d.store.link_news_symbols(d.store.findings("")[0]["desk"] + ":1", ["AMD"])
    if over:  # the next plan awaits it anew
        d.store.add_advisory({key: advice[key] for key in advice.keys() - {"id"}})
        d.register()
        since_an_hour(d)
        d._reload(utcnow().timestamp())
        before, (row,) = row, d._rows.values()
        assert row["id"] != before["id"]
    await d._report("search", [row], [headline(DUE, "2")], 900)
    await judged(d)
    assert len(questions(d)) == 1 + over


async def test_a_page_an_analysis_has_read_is_not_asked_about_any_more(active, reader):  # noqa: F811
    d = active
    await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("no")
    d.app.plan_checks._busy.add("NVDA")  # the question is yet to come
    page = a_page("Washington narrows the export licences of Nvidia and AMD")
    for symbol in ("AMD", "NVDA"):
        await d._found(symbol, page, [])
        await judged(d)
    d.app.plan_checks.written("NVDA", [d.store.news_of("web:1")["id"]])
    d.app._follow_ups.clear()
    await d.app.plan_checks._check("NVDA", d.app.plan_checks._waiting.pop("NVDA"))
    assert not questions(d) and not d.app._waiting()


@pytest.mark.parametrize("found", ["for an event", "for no event"])
@pytest.mark.parametrize("where", ["it waits", "it was read along", "a restart brings it back"])
async def test_a_removed_stock_takes_along_what_was_found_for_it(active, reader, monkeypatch, found, where):  # noqa: F811
    d = active
    monkeypatch.setattr(event_checks, "SPACING", 0)
    _, _, rows = await a_followed_plan(d)
    d.store.add_watch("AMD", "AMD Inc", None)
    reader("yes" if found == "for an event" else "no")
    d.app.llm.bearing = AGAIN
    title = "Nvidia export licence covers fewer chips"
    if found == "for an event":
        await d._report("search", rows, [headline(title)], 900)
    else:
        await d._found("NVDA", a_page(title), rows)
    await judged(d)
    job = d.app._follow_ups["NVDA"]
    (page,) = d.store.news_by_ids(job["news_ids"])
    d.store.link_news_symbols(page["uid"], ["AMD"])  # so it stays on file
    if where == "it was read along":
        job = d.app._running["NVDA"] = d.app._new_job("plan", "", 0.0)
        assert d.app._read_along("NVDA", job)[0] == [page["id"]]
    d.app.remove_symbol("NVDA")
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    d.store.execute("UPDATE event_monitors SET status='active' WHERE symbol='NVDA'")
    if where == "it was read along":
        del d.app._running["NVDA"]
        d.app._return_news("NVDA", job)
    elif where != "it waits":
        restarted(d)
    await judged(d)
    assert "NVDA" not in d.app._waiting()
    if found == "for no event":  # come upon once more, it is news to this plan
        await d._found("NVDA", a_page(title), rows)
        await judged(d)
        assert d.app._follow_ups["NVDA"]["news_ids"] == [page["id"]]


async def test_a_finding_the_newsroom_judges_late_is_held_against_the_plan_after_all(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    _, _, rows = await confirmed_in_advance(d, on="event")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    reader("yes")
    d.app.llm.bearing = NOTHING
    await d._report("search", [rows[1]], [headline("Nvidia 第二款新品交付推迟")], 900)
    later = utcnow() + event_checks.WAIT
    monkeypatch.setattr(event_checks, "utcnow", lambda: later)
    d.app.plan_checks.overdue()
    for _ in range(4):
        await settle()
    # Nobody has said that it matters, and an order hangs on another event of this plan.
    assert result(d)[0] == "" and "到点按原条件判断" in result(d)[1] and not d.app.llm.calls
    await judged(d)
    assert d.app.llm.calls == ["triage", "gate"] and result(d) == ("none", NOTHING["reason"])


@pytest.mark.parametrize("seen", [True, False])
async def test_a_filing_is_news_by_its_own_rule_whether_a_monitor_saw_it_or_not(active, reader, seen):  # noqa: F811
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    d.app.llm.bearing = APPROVED
    number, at = "0001045810-26-000123", iso(utcnow() - timedelta(minutes=1))
    url = "https://www.sec.gov/Archives/edgar/data/1045810/x.htm"
    if seen:  # on file for the other event before the newsroom has collected it
        d._filing(event_monitor.Document("sec", "NVDA", number, "8-K", url, at), "sec", [rows[1]])
    filing = brings(d, "sec:" + number, "NVDA 8-K", source="sec", publisher="SEC EDGAR", at=at, url=url)
    await judged(d)
    heard = d.app.planner._heard("NVDA", "", 10, monitored=False)
    assert [row["summary_zh"] for row in heard] == [d.store.news(filing["id"])["summary_zh"]] != [""]
    (job,) = d.app._queue.values()
    assert await d.app._called_for("NVDA", job) and d.store.standing("NVDA")[0]["status"] == "void"
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a" and not broker.sent
    assert [alert["level"] for alert in d.store.alerts()] == ["urgent"]
    assert [found["result"] for found in d.store.findings("")] == ["outcome"] * seen


async def test_a_filing_a_monitor_sees_during_its_analysis_has_its_answer_with_that(active):  # noqa: F811
    d = active
    _, _, (row,) = await a_followed_plan(d)
    number, at = "0001045810-26-000123", iso(utcnow() - timedelta(minutes=1))
    url = "https://www.sec.gov/Archives/edgar/data/1045810/x.htm"
    filing = brings(d, "sec:" + number, "NVDA 8-K", source="sec", publisher="SEC EDGAR", at=at, url=url)
    await judged(d)
    job = d.app._running["NVDA"] = d.app._queue.pop("NVDA")
    d.app.llm.bearing = AGAIN
    assert await d.app._called_for("NVDA", job)
    d._filing(event_monitor.Document("sec", "NVDA", number, "8-K", url, at), "sec", [row])
    await settle()
    assert result(d, "sec")[0] == "checking" and not job.get("incoming_news")
    d.store.set_news_status([filing["id"]], "analyzed")
    del d.app._running["NVDA"]
    d.app._return_news("NVDA", job, saved=True)
    assert result(d, "sec")[0] == "rethink" and len(questions(d)) == 1
    restarted(d)
    await judged(d)
    assert not d.app._waiting()


async def test_news_on_file_without_a_story_is_asked_about_once(active, monkeypatch):  # noqa: F811
    d = active
    await a_followed_plan(d)
    job = d.app._running["NVDA"] = d.app._new_job("manual", "", 0.0)
    titles = ["Nvidia export licence delayed", "Nvidia names a new finance chief"]
    for number, title in enumerate(titles):
        brings(d, f"gnews:{number}", title)
    await judged(d)
    d.store.execute("UPDATE news SET cluster_id = NULL")
    d.store.add_news(of_a_feed("gnews:2", "Nvidia export licence approved", tier=5, cluster_id=1))
    weigh, asked = d.app._weigh_news, []

    async def once(symbol, extra):
        asked.append(symbol)
        assert len(asked) == 1
        return await weigh(symbol, extra)

    monkeypatch.setattr(d.app, "_weigh_news", once)
    d.app.llm.bearing = AGAIN
    added, _ = await d.app._take_news("NVDA", job)
    assert sorted(added) == [1, 2] and [sorted(shown) for shown in questions(d)] == [titles]


@pytest.mark.parametrize("says", ["the news", "the page", "each of an event"])
async def test_news_keeps_its_own_rule_beside_what_a_monitor_brought_in(active, reader, says):  # noqa: F811
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    approved, other = "Nvidia export licence approved", "Nvidia names new finance chief"
    delivered = "Nvidia delivers its next generation of chips"
    news, web = {
        "the news": (approved, other),
        "the page": (other, approved),
        "each of an event": (approved, delivered),
    }[says]
    answers = {approved: APPROVED, delivered: APPROVED | {"event": "c2", "reason": "公司已交付。"}}

    async def weigh(symbol, stories, *, weigh=d.app.planner.weigh, **more):
        d.app.llm.bearing = answers.get(stories[0]["title"], NOTHING)
        return await weigh(symbol, stories, **more)

    d.app.planner.weigh = weigh
    brings(d, "alpaca:1", news, source="alpaca", publisher="Benzinga")
    page = ("page", "www.reuters.com", "1", web, "https://www.reuters.com/story", iso(utcnow()))
    await d._found("NVDA", event_monitor.Document(*page, publisher="Reuters"), [rows[1]])
    await judged(d)
    (job,) = d.app._queue.values()
    called_for = await d.app._called_for("NVDA", job)
    assert questions(d) == [[web], [news]]
    assert web not in d.app.llm.prompts[-1]  # what ends an order at once rests on nothing of a monitor's
    states, (order,) = d.store.plan_states(advice["id"]), d.store.standing("NVDA")
    (found,) = d.store.findings("")
    if says == "the page":
        follow = d.app._follow_ups["NVDA"]
        assert order["status"] == "armed" and not states and not d.store.alerts() and not called_for
        assert "照此会停掉你已预授权的订单" in follow["note"] and follow["uncapped"]
        assert found["result"] == "rethink"
    else:  # the news ends the order at once, as it does when it comes alone
        assert order["status"] == "void" and states["c1"]["verdict"]["answer"] == "a" and called_for
        assert "urgent" in [alert["level"] for alert in d.store.alerts()]
        both = says == "each of an event"
        assert ("c2" in states, found["result"]) == ((True, "outcome") if both else (False, "none"))
        assert bool(d.app._follow_ups) is both and job["uncapped"]
    assert not broker.sent


@pytest.mark.parametrize("way", ["in its history", "as a retelling"])
async def test_news_is_weighed_without_what_a_monitor_found(active, monkeypatch, way):  # noqa: F811
    d, retold = active, way == "as a retelling"
    broker, _, _ = await confirmed_in_advance(d, on="tranche")
    page = "CEO Alice Smith resigned after Nvidia export licence approved"
    filed(d.app, "web:1", page, source="web", publisher="news.example", status="weighed", summary_zh=page)
    title = "US authorizes Nvidia shipments to China" if retold else "CEO Alice Smith resigned."
    news = filed(d.app, "alpaca:2", title, source="alpaca", publisher="Benzinga", summary_zh=title)
    answers = [reply("match", "1"), reply("relation", "restatement")]
    jev = fake(d.app, *answers, mode="on" if retold else "off")
    answer = d.app.llm.structured

    async def structured(*args, **more):
        d.app.llm.bearing = APPROVED if retold or "licence approved" in more["user"] else NOTHING
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    assert await d.app._called_for("NVDA", job(news)) is retold
    assert d.app.llm.calls == ["gate"] and "licence approved" not in d.app.llm.prompts[-1]
    assert d.store.standing("NVDA")[0]["status"] == ("void" if retold else "armed")
    assert not jev.requests and not broker.sent
    if not retold:  # a full analysis has the whole history
        assert page in str(d.store.news_facts("NVDA", [news["id"]]))
        assert page not in str(d.store.news_facts("NVDA", [news["id"]], monitored=False))
        filed(d.app, "gnews:1", page, source="google_news")  # and what a feed brings as well is news
        later = filed(d.app, "alpaca:3", title, source="alpaca", publisher="Benzinga")
        assert page in str(d.store.news_facts("NVDA", [later["id"]], monitored=False))


@pytest.mark.parametrize("source", ["alpaca", "ir"])
async def test_the_newsroom_reads_news_without_what_a_monitor_found(active, source):  # noqa: F811
    d = active
    page = "CEO Alice Smith resigned after Nvidia export licence approved"
    filed(d.app, "web:1", page, source="web", publisher="news.example")
    filed(d.app, f"{source}:2", "Correction: CEO Alice Smith resigned.", source=source, status="new")
    await d.app._triage_cycle()
    (asked,) = d.app.llm.prompts
    assert '"observations"' in asked and ("licence approved" in asked) is (source == "ir")


@pytest.mark.parametrize("fails", ["", "the page", "the news"])
async def test_what_a_monitor_found_is_judged_apart_from_other_news(active, monkeypatch, fails):  # noqa: F811
    d = active
    news = filed(d.app, "alpaca:1", "Nvidia names new finance chief", source="alpaca", status="new")
    page = filed(d.app, "web:1", "Nvidia export licence approved", source="web", status="new")
    answer = d.app.llm.structured

    async def structured(*args, **more):
        if fails and ("licence approved" in more["user"]) is (fails == "the page"):
            raise LLMError("no answer")
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    rows = await d.app.newsroom.triage()
    asked = {"the page": "licence approved", "the news": "finance chief"}
    assert all(sum(words in prompt for words in asked.values()) == 1 for prompt in d.app.llm.prompts)
    assert len(d.app.llm.prompts) == (1 if fails else 2)
    kept = {"the page": page, "the news": news}
    for part, row in kept.items():
        assert d.store.news(row["id"])["status"] == ("new" if part == fails else "triaged")
    assert {row["id"] for row in rows} == {row["id"] for part, row in kept.items() if part != fails}


@pytest.mark.parametrize("on", ["event", "tranche"])
async def test_an_answer_an_order_hangs_on_is_given_without_what_a_monitor_found(active, on):  # noqa: F811
    d = active
    broker, _, _ = await confirmed_in_advance(d, on=on)
    filed(d.app, "alpaca:1", "Export licence hearing ends", source="alpaca", summary_zh="")
    for number in range(50):  # later than the news, and more than the question has room for
        title = f"Export licence approved, says site {number}"
        filed(d.app, f"web:{number}", title, source="web", summary_zh="")
    advisory, plan = d.app.planner._current("NVDA")
    await d.app.planner._judge(advisory, plan, plan["checkpoints"][0])
    asked = d.app.llm.prompts[-1]
    if on == "event":
        assert "hearing ends" in asked and "licence approved" not in asked
    else:
        assert "licence approved" in asked
    assert not broker.sent


@pytest.mark.parametrize("title", ["Correction: NVDA export licence decision delayed", "英伟达出口许可推迟"])
@pytest.mark.parametrize("first", ["the feed", "the monitor"])
async def test_a_report_counts_as_news_for_what_a_feed_says_whoever_was_first(active, reader, title, first):  # noqa: F811
    d = active
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing, at = NOTHING, iso(utcnow() - timedelta(minutes=1))

    def evidence():
        return [heard["id"] for heard in d.app.planner._heard("NVDA", "", 10, monitored=False)]

    for by in (first, "the monitor" if first == "the feed" else "the feed"):
        if by == "the feed":
            brings(d, "gnews:1", title, at=at)
        else:
            await d._report("search", [row], [as_found(title, at)], 900)
        await judged(d)
        while d.app._queue:
            assert not await d.app._called_for(*d.app._queue.popitem())
    (found,) = d.store.findings("")
    kept, page = d.store.news_of("gnews:1"), d.store.news(found["news_id"])
    # Two articles, each a story of its own and judged by itself. What has been held against the plan for
    # the feed is not asked about again, and the other way round it is.
    assert (kept["cluster_id"], page["cluster_id"]) == (kept["id"], page["id"]) and evidence() == [kept["id"]]
    assert d.app.llm.calls == ["triage", "gate", "triage"] + ["gate"] * (first == "the monitor")
    assert kept["status"] == page["status"] == "weighed" and result(d) == ("none", NOTHING["reason"])
    # Read in the feed itself it is the same finding, and no reason to look around for more.
    d._burst.clear()
    await d._screen_one(kept, [row])
    assert len(d.store.findings("")) == 1 and not d._burst


async def test_what_a_monitor_read_is_still_news_for_every_stock_a_feed_names(active):  # noqa: F811
    d = active
    d.store.add_watch("AMD", "AMD Inc", None)
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    title, at = "AMD and Nvidia receive export licences", iso(utcnow())
    filed(d.app, "web:1", title, source="web", published_at=at, symbols=["AMD"], status="analyzed")
    joint = brings(d, "gnews:1", title, at=at, symbols=("AMD", "NVDA"))
    await judged(d)
    assert joint["cluster_id"] == joint["id"] and set(d.app._queue) == {"AMD", "NVDA"}


async def test_what_a_monitor_read_is_no_evidence_beside_a_feed_with_other_words(active, reader):  # noqa: F811
    d = active
    broker, _, rows = await confirmed_in_advance(d, on="event")
    reader("yes")
    approved = "CEO Alice Smith resigned, NVDA export licence approved"
    pending = "CEO Alice Smith resigned, NVDA export licence pending"
    await d._report("search", [rows[1]], [headline(approved)], 900)
    news = brings(d, "alpaca:1", pending, source="alpaca")
    await judged(d)
    (found,) = d.store.findings("")
    assert found["headline"] == approved and found["cluster_id"] == found["news_id"] != news["cluster_id"]
    heard = d.app.planner._heard("NVDA", "", 10, monitored=False)
    assert [row["id"] for row in heard] == [news["id"]] and approved not in str(heard)
    # A full analysis has the whole history. What may end an order at once has the feeds' alone.
    assert "approved" in str(d.store.news_facts("NVDA", [news["id"]]))
    assert "approved" not in str(d.store.news_facts("NVDA", [news["id"]], monitored=False))
    assert not broker.sent


@pytest.mark.parametrize("when", ["read", "waiting"])
async def test_a_report_a_feed_revises_is_ordinary_news_whatever_a_monitor_found(active, reader, when):  # noqa: F811
    d = active
    broker, advice, rows = await confirmed_in_advance(d, on="tranche")
    reader("yes")
    pending, approved = "NVDA export licence decision is pending", "NVDA export licence approved after review"
    at = iso(utcnow() - timedelta(minutes=3))

    async def weigh(symbol, stories, *, weigh=d.app.planner.weigh, **more):
        d.app.llm.bearing = APPROVED if approved in [story["title"] for story in stories] else NOTHING
        return await weigh(symbol, stories, **more)

    async def weighed():
        await judged(d)
        (job,) = d.app._queue.values()
        d.app._queue.clear()
        return await d.app._called_for("NVDA", job)

    d.app.planner.weigh = weigh
    brings(d, "gnews:1", pending, at=at)
    await d._report("search", [rows[1]], [as_found(pending, at)], 900)
    if when == "read":
        assert not await weighed()
    revised = brings(d, "gnews:1", approved)
    assert await weighed() and questions(d)[-1] == [approved]
    # The order ends at once, as it does with nobody watching. What was found keeps its text and answer.
    assert d.store.standing("NVDA")[0]["status"] == "void" and not broker.sent
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    (found,) = d.store.findings("")
    assert found["headline"] == pending and found["cluster_id"] != revised["id"] and found["result"] == "none"


async def test_lists_for_the_reader_and_the_analysis_have_a_report_once(active):  # noqa: F811
    d, at = active, iso(utcnow())
    d.store.add_watch("NVDA", "NVIDIA Corp", None)
    rows = {}
    for uid, title, importance in (
        ("web:1", "Nvidia export licence approved", 90),
        ("gnews:1", "Nvidia export licence approved", 80),
        ("ir:1", "Nvidia opens a plant", 75),
        ("web:2", "Nvidia opens a plant", 70),
        ("alpaca:1", "Nvidia names a finance chief", 65),
        ("alpaca:2", "Nvidia names a finance chief", 60),  # two feeds: theirs to tell apart, as before
    ):
        source = {"gnews": "google_news"}.get(uid[:-2], uid[:-2])
        rows[uid] = filed(d.app, uid, title, source=source, importance=importance, published_at=at)["id"]
    assert d.app.material_news("NVDA", limit=None) == [
        rows[k] for k in ("gnews:1", "ir:1", "alpaca:1", "alpaca:2")
    ]


@pytest.mark.parametrize(
    ("told", "worth"),
    [
        ("one story of both", True),
        ("one story of both", False),
        ("a story of the other", True),
        ("a story of the other", False),
        ("a story of each", True),
    ],
)
async def test_an_outcome_is_kept_with_what_was_found_for_its_event(active, reader, told, worth):  # noqa: F811
    d = active
    if not worth:
        unremarkable(d)
    delivery = asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, advice, rows = await a_followed_plan(d, licence(), delivery)
    rows.sort(key=lambda row: row["event_id"])
    d.app.llm.bearing = APPROVED
    reader("yes")
    if told == "a story of each":
        await d._report("search", rows[1:], [headline("Nvidia 第二款新品交付推迟", "2")], 900)
        await d._report("search", rows[:1], [headline("Nvidia export licence approved", "1")], 900)
    else:
        found_for = rows if told == "one story of both" else rows[1:]
        await d._report("search", found_for, [headline("Nvidia export licence approved，新品交付未定")], 900)
    await judged(d)
    assert not d.app._queue and await d.app._called_for("NVDA", d.app._follow_ups["NVDA"])
    assert list(d.store.plan_states(advice["id"])) == ["c1"]
    kept = {f["event_id"]: (f["result"], "机构已公布批准" in f["note"]) for f in d.store.findings("")}
    if told == "a story of the other":
        assert kept == {"c2": ("outcome", True)}
    elif told == "one story of both":
        assert kept == {"c1": ("outcome", True), "c2": ("rethink", False)}
    else:  # it has a question of its own, and the same answer cannot settle the first event twice
        assert kept == {"c1": ("outcome", True), "c2": ("rethink", True)}


async def test_a_story_told_again_for_another_event_has_not_answered_that_one(active, reader, monkeypatch):  # noqa: F811
    d = active
    unremarkable(d)
    delivery = asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, _, rows = await a_followed_plan(d, licence(), delivery)
    rows.sort(key=lambda row: row["event_id"])
    d.app.llm.bearing = APPROVED
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    before = iso(utcnow() - timedelta(minutes=9))
    for number, row in enumerate(rows):
        await d._report(
            "search", [row], [headline("Nvidia export licence approved，新品交付未定", str(number))], 900
        )
        await judged(d)
        if not number:
            d.store.execute("UPDATE event_observations SET settled_at=?", (before,))
    kept = {f["event_id"]: f for f in d.store.findings("")}
    assert kept["c1"]["result"] == "outcome" and "机构已公布批准" in kept["c1"]["note"]
    assert (kept["c2"]["result"], kept["c2"]["note"]) == ("none", "是已处理消息的复述。")
    assert kept["c1"]["settled_at"] == before < kept["c2"]["settled_at"]
    assert d.app.llm.calls.count("gate") == 1


@pytest.mark.parametrize("paused", [False, True])
async def test_what_was_found_for_different_events_is_asked_about_apart(active, reader, monkeypatch, paused):  # noqa: F811
    d = active
    unremarkable(d)
    delivery = asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, advice, rows = await a_followed_plan(d, licence(), delivery)
    rows.sort(key=lambda row: row["event_id"])
    reader("yes")
    monkeypatch.setattr(event_checks, "SPACING", 0)
    answer = d.app.llm.structured

    async def structured(*args, **more):
        if more["task"] == "gate":
            first = "第二款新品" not in more["user"].split('"news"')[1]
            d.app.llm.bearing = APPROVED if first else NOTHING
            if first and paused:
                d.store.monitor_status(rows[1]["id"], rows[1]["revision"], "paused")
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    await d._report("search", [rows[0]], [headline("Nvidia export licence approved", "1")], 900)
    await d._report("search", [rows[1]], [headline("Nvidia 第二款新品交付推迟", "2", minutes=2)], 900)
    await judged(d)
    assert d.app.llm.calls.count("gate") == (1 if paused else 2)
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    kept = {f["event_id"]: (f["result"], f["note"]) for f in d.store.findings("")}
    assert kept["c1"][0] == "outcome" and "机构已公布批准" in kept["c1"][1]
    assert kept["c2"] == (("", "监测已停止，没有对照计划。") if paused else ("none", NOTHING["reason"]))


async def test_what_is_over_does_not_take_the_rest_of_a_question_with_it(active, reader, monkeypatch):  # noqa: F811
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = NOTHING
    monkeypatch.setattr(event_checks, "SPACING", 0)
    answer = d.app.llm.structured

    async def structured(*args, **more):
        if more["task"] == "gate" and d.app.llm.calls.count("gate") == 0:  # an analysis reads the first
            first = d.store.findings("")[-1]
            d.store.settle_finding("NVDA", [first["news_id"]], "rethink", "已在研判")
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    d.app.plan_checks._busy.add("NVDA")  # both wait for the same question
    await d._report("search", [row], [headline("Agency sets export licence hearing", "1")], 900)
    await d._report("search", [row], [headline("Court reviews Nvidia export licence terms", "2")], 900)
    await judged(d)
    await d.app.plan_checks._rounds("NVDA")
    assert (
        d.app.llm.calls.count("gate") == 2 and "hearing" not in d.app.llm.prompts[-1].split('"news"')[1][:400]
    )
    assert sorted((f["result"], f["note"]) for f in d.store.findings("")) == [
        ("none", NOTHING["reason"]),
        ("rethink", "已在研判"),
    ]


@pytest.mark.parametrize("fate", ["void", "unknown"])
async def test_news_that_ends_an_order_is_said_at_once(active, fate):  # noqa: F811
    d = active
    broker, advice, _ = await confirmed_in_advance(d, on="tranche")
    (order,) = d.store.standing("NVDA")
    if fate == "unknown":  # it went out a moment ago, and nobody has answered
        assert d.store.claim_standing(order["id"], "client-1")
        d.store.settle_standing(order["id"], "unknown", "")
    d.app.llm.bearing = APPROVED
    article = {
        "uid": "alpaca:1",
        "source": "alpaca",
        "publisher": "Benzinga",
        "title": "Nvidia licence approved",
    }
    article |= {"summary": "", "url": "", "published_at": iso(utcnow()), "content": "", "symbols": ["NVDA"]}
    d.app._news_arrived(d.app.newsroom.ingest_watched([article]))
    await judged(d)
    (job,) = d.app._queue.values()
    assert await d.app._called_for("NVDA", job)
    assert d.store.standing("NVDA")[0]["status"] == fate and not broker.sent
    assert d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"
    (alert,) = d.store.alerts()
    assert alert["level"] == "urgent"
    assert ("你预授权的订单已作废（1 笔）" in alert["body"]) is (fate == "void")
    assert ("还有 1 笔订单已经发出、没有最终结果" in alert["body"]) is (fate == "unknown")


async def test_findings_one_after_another_share_the_analysis_they_call_for(active, reader, monkeypatch):  # noqa: F811
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    monkeypatch.setattr(event_checks, "SPACING", 0)
    reader("yes")
    d.app.llm.bearing = AGAIN
    await d._report("search", [row], [headline("Nvidia export licence delayed", "1")], 900)
    await judged(d)
    d.app.llm.bearing = APPROVED
    await d._report(
        "search", [row], [headline("Chip shipments restart: Nvidia has its export licence", "2")], 900
    )
    await judged(d)
    (job,) = d.app._follow_ups.values()
    assert len(job["news_ids"]) == 2 and job["uncapped"] and [len(asked) for asked in questions(d)] == [1, 1]
    assert await d.app._called_for("NVDA", job) and d.app.llm.calls.count("gate") == 2
    assert {f["result"] for f in d.store.findings("")} == {"rethink", "outcome"}
    assert AGAIN["reason"] in job["note"] and APPROVED["reason"] in job["note"]


async def test_news_for_an_analysis_under_way_is_not_weighed_a_second_time(active, reader):  # noqa: F811
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = AGAIN
    d.app.request_analysis("NVDA", trigger="manual", news_ids=[])
    job = d.app._running["NVDA"] = d.app._queue.pop("NVDA")
    await d._report("search", [row], [headline("Nvidia export licence delayed")], 900)
    await judged(d)
    added, _ = await d.app._take_news("NVDA", job)
    del d.app._running["NVDA"]
    assert len(added) == 1 and d.app.llm.calls.count("gate") == 1


async def test_a_check_does_not_outlast_the_monitors_or_the_wait_for_a_filing(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    filing = event_monitor.Document(
        "sec", "NVDA", "0001045810-26-000123", "8-K", "https://www.sec.gov/", iso(utcnow())
    )
    monkeypatch.setattr(d, "_valid", lambda row, reloaded=False: True)
    d._filing(filing, "sec", [row])
    start = utcnow()
    for minutes, expected in ((16, "checking"), (31, "")):  # not collected in time, and given up
        monkeypatch.setattr(event_checks, "utcnow", lambda m=minutes: start + timedelta(minutes=m))
        d.app.plan_checks.overdue()
        assert result(d, "sec")[0] == expected
    assert result(d, "sec")[1] == "没能对照计划，线索已保留。" and not d.app.plan_checks._expected
    monkeypatch.undo()
    # Switched off, then restarted: nothing is taken up again, and the plan stays as it is.
    reader("yes")
    d.app.llm.bearing = APPROVED
    await d._report("search", [row], [headline("Nvidia export licence approved")], 900)
    d.app.settings.update({"events": {"enabled": False}})
    d.app.plan_checks = event_checks.PlanChecks(d.app)
    d.app.plan_checks.resume()
    await judged(d)
    assert "gate" not in d.app.llm.calls and not d.store.plan_states(advice["id"])


@pytest.mark.parametrize("stopped", ["paused", "automatic", "enabled", "watch"])
@pytest.mark.parametrize("when", ["before", "during"])
async def test_a_finding_moves_no_plan_once_its_monitor_is_stopped(
    active,  # noqa: F811
    reader,  # noqa: F811
    told,  # noqa: F811
    monkeypatch,
    stopped,
    when,
):
    d = active
    unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = APPROVED

    def stop():
        if stopped == "paused":
            d.store.monitor_status(row["id"], row["revision"], "paused")
        elif stopped == "watch":
            d.store.remove_watch("NVDA")
        else:
            d.app.settings.update({"events": {stopped: False}})

    answer = d.app.llm.structured

    async def structured(*args, **more):
        if when == "during" and more["task"] == "gate":
            stop()
        return await answer(*args, **more)

    monkeypatch.setattr(d.app.llm, "structured", structured)
    await d._report("search", [row], [headline("Nvidia export licence approved")], 900)
    if when == "before":  # and the service restarted
        stop()
        d.app.plan_checks = event_checks.PlanChecks(d.app)
        d.app.plan_checks.resume()
    await judged(d)
    assert result(d) == ("", "监测已停止，没有对照计划。")
    assert d.app.llm.calls.count("gate") == (when == "during")
    assert not d.store.plan_states(advice["id"]) and not d.app._queue and not told and not d.store.alerts()


async def test_a_finding_outlives_the_plan_it_was_made_for(active, reader):  # noqa: F811
    d = active
    unremarkable(d)
    _, advice, (row,) = await a_followed_plan(d)
    reader("yes")
    d.app.llm.bearing = APPROVED
    await d._report("search", [row], [headline("Nvidia export licence approved")], 900)
    d.store.monitor_status(row["id"], row["revision"], "ended")
    await judged(d)
    assert result(d)[0] == "outcome" and d.store.plan_states(advice["id"])["c1"]["verdict"]["answer"] == "a"


@pytest.mark.parametrize(
    ("then", "quiet"),
    [
        ("按原计划继续", True),
        ("按原计划继续，止损不变，不追加买入", True),
        ("按原计划继续。保留已挂的买单。", True),
        ("Carry on as planned and keep the stop.", True),
        ("Carry on as planned. The buy orders stay in place, do not add.", True),
        ("按原计划继续：买单挂着，已成交的仓位按原来的止损和止盈执行。", True),
        ("按原计划继续，不因第二批解禁过关另开买单[r1]。先靠104.5美元收盘止损兜底。", True),
        ("按原计划继续；没有披露抵押品被强制出售，也不算买点。只做整改进展，不算重述。", True),
        ("", True),
        ("按原计划继续，但今天收盘前先卖出一半", False),
        ("按原计划继续，同时把止损上移到成本价", False),
        ("Carry on as planned, but trim a third.", False),
        ("Carry on as planned. If it is not approved sell half.", False),
        ("按原计划继续，若未获批则卖出一半", False),
        ("按原计划继续，立即卖出未对冲的部分", False),
        ("按原计划继续，将仓位降至10%", False),
        ("按原计划继续，不等财报直接清仓", False),
        ("按原计划继续，只保留一半仓位", False),
        ("按原计划继续，看跌期权到期前处理掉，不续买", False),
        ("按原计划继续，开盘后立即下单", False),
        ("按原计划继续，收盘前先减掉一半", False),
        ("按原计划继续，收盘前必须确认订单", False),
        ("按原计划继续，盘前把剩余委托全部作废", False),
        ("按原计划继续，收盘前减50%", False),
        ("按原计划继续，盘前清掉剩下的100股", False),
        ("Carry on as planned, but you must act before the close.", False),
        ("按原计划继续，不必立即卖出，不急着进场", True),
        ("按原计划继续持有100股，不追高", True),
        ("按原计划继续；客户订单没有取消，申请在12月获批的概率约三成。", True),
        ("按原计划继续卖出第二批", False),
        ("减仓三成", False),
        ("暂停新增买入，等下一份公告", False),
    ],
)
def test_an_outcome_is_quiet_only_where_it_asks_nothing(then, quiet):
    assert goes_on({"then": then}) is quiet


async def test_what_the_reader_of_originals_follows_is_handed_over_and_settled_by_it(
    active,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    d = active
    _, advice, (row,) = await a_followed_plan(d)
    nudged = []
    reviews = SimpleNamespace(
        owns=lambda *a: True,
        nudge=lambda issuer, court: nudged.append((issuer, court)),
        arrived=print,
        asks=SimpleNamespace(rule=lambda *a: None),
    )
    monkeypatch.setattr(d.app.planner, "reviews", reviews)
    reader("yes")
    await d._report("search", [row], [headline("Nvidia receives its export licence")], 900)
    await judged(d)
    assert result(d)[0] == "sent" and nudged == [("NVDA", False)] and not d.app.llm.calls
    (shown,) = event_view.findings(d.app, utcnow())
    assert shown["state"] == "sent"
    d.store.mark_step(
        advice["id"],
        "NVDA",
        "c1",
        status="done",
        settled_at=iso(utcnow()),
        verdict={"by": "模型", "answer": "a"},
    )
    (shown,) = event_view.findings(d.app, utcnow())
    assert shown["state"] == "outcome" and shown["seconds"] >= 0


def test_a_nudge_looks_for_the_original_once_a_minute():
    from advisor.checkpoint_reviews import Reviews

    woken = []
    reviews = Reviews.__new__(Reviews)
    reviews._nudged, reviews._incoming = {}, set()
    reviews.app = SimpleNamespace(_wakes={"checkpoint_review": SimpleNamespace(set=lambda: woken.append(1))})
    reviews.changed = lambda: woken.append("court")
    for _ in range(3):
        reviews.nudge("NVDA")
        reviews.nudge("NVDA", court=True)
    assert woken == [1, "court"] and reviews._incoming == {"NVDA"}


async def test_a_filing_is_collected_once_by_the_newsroom_and_its_exhibit_shares_the_answer(
    active,  # noqa: F811
    told,  # noqa: F811
    monkeypatch,
):
    d = active
    unremarkable(d)
    _, _, (row,) = await a_followed_plan(d)
    add(d, symbol="NVDA", what="NVIDIA financing", methods=["sec", "news"], query="NVIDIA financing")
    since_an_hour(d)
    rows = d.store.monitors()
    d._reload(utcnow().timestamp())
    monkeypatch.setattr(d, "_valid", lambda row, reloaded=False: True)
    number, at = "0001045810-26-000123", iso(utcnow() - timedelta(minutes=1))
    url = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000123/x.htm"
    filing = event_monitor.Document("sec", "NVDA", number, "8-K · Item 8.01", url, at)
    exhibit = event_monitor.Document("exhibit", "NVDA", number + ":abc", "EX-99.1 · Release", url, at)
    d.app.llm.bearing = NOTHING
    d.app._wakes["sec_filings"].clear()
    await d._report("sec", rows, [filing], 60)
    await d._report("exhibit", [row], [exhibit], 60)
    assert d.app._wakes["sec_filings"].is_set() and not d.store.query("SELECT id FROM news")
    (personal,) = (f for f in d.store.findings("") if not f["advisory_id"])
    assert personal["result"] == "" and not told  # the number of a filing says nothing of its subject
    article = {"uid": "sec:" + number, "source": "sec", "publisher": "SEC EDGAR", "title": "NVDA 8-K"}
    article |= {"summary": "Item 8.01", "url": url, "published_at": at, "content": "", "symbols": ["NVDA"]}
    d.app._news_arrived(d.app.newsroom.ingest_watched([article]))
    await judged(d)
    answers = {(f["source"], f["advisory_id"] > 0): f["result"] for f in d.store.findings("")}
    assert answers["sec", True] == answers["exhibit", True] == "none"
    assert d.app.llm.calls.count("gate") == 1 and len(d.store.query("SELECT id FROM news")) == 1


async def test_a_finding_is_an_article_of_its_own_and_is_never_sent_in_again(active, reader, monkeypatch):  # noqa: F811
    d = active
    unremarkable(d)
    points = licence(), asking(None, "新品交付", "交付了吗？", "继续", "减仓", id="e2")
    _, _, rows = await a_followed_plan(d, *points)
    reader("yes")
    d.app.llm.bearing = NOTHING
    d.store.add_watch("AMD", "AMD Inc", None)
    title, at = "NVDA export licence decision expected", iso(utcnow() - timedelta(minutes=1))
    joint = brings(d, "gnews:1", title, at=at, symbols=("NVDA", "AMD"))
    await judged(d)
    await d._report("search", rows[:1], [as_found(title, at)], 900)
    await judged(d)
    (seen,) = d.store.findings("")
    page = d.store.news(seen["news_id"])
    assert page["source"] == "web" and page["symbols"] == ["NVDA"] and seen["result"] == "none"
    assert page["cluster_id"] == page["id"] and d.store.news(joint["id"])["symbols"] == ["NVDA", "AMD"]
    # The same finding for another event, and the same story in the news feed itself.
    monkeypatch.setattr(d.app.newsroom, "ingest_watched", lambda rows: pytest.fail("sent in again"))
    await d._report("search", rows[1:], [as_found(title, at)], 900)
    await d._screen_one(d.store.news(joint["id"]), rows)
    assert [found["news_id"] for found in d.store.findings("")] == [page["id"]] * 2


# --- looking on the web once --------------------------------------------------------------------


@pytest.fixture
def searching(tape, monkeypatch):  # noqa: F811
    """Two events of one stock whose monitors may ask the web, and the questions that went out."""
    d = tape.d
    d.app.settings.update({"events": {"native_search": True}})
    monkeypatch.setattr(event_monitor, "market_day", lambda moment=None: market_day(moment or tape.now))
    d.store.add_watch("EXM", "Example Inc", None)
    for what in ("EXM antitrust ruling", "EXM product recall"):
        add(d, what=what, methods=["news", "move", "halt", "deep"], query=what)
    d.store.execute("UPDATE event_monitors SET changed_at=?", (iso(tape.now - timedelta(hours=1)),))
    d._reload(tape.now.timestamp())
    asked = []

    async def search(meter, schema, *, task, user, research):
        assert task == "event_search" and research
        asked.append(user)
        return SimpleNamespace(urls=["https://www.reuters.com/exm"]), None

    monkeypatch.setattr(event_monitor.Meter, "subscription", search)
    tape.asked_web = asked
    return tape


def pages(tape, monkeypatch, title, published):  # noqa: F811
    async def page(url):
        return release_page(url, title, "Example Inc said so today.", published)

    monkeypatch.setattr(tape.d.sources, "_page", page)


async def test_a_move_of_the_stock_itself_is_looked_into_once_for_all_its_events(
    searching,
    monkeypatch,
    told,  # noqa: F811
):
    d = searching.d
    d.app.settings.update({"events": {"paid": False}})
    pages(searching, monkeypatch, "Example Inc loses antitrust case", iso(searching.now))
    searching.book = {"EXM": (91.9, 92.1), "SPY": (499.9, 500.1)}
    await searching.quiet(EXM=100, SPY=500)
    await searching.trade(1, EXM=92)
    await settle()
    (question,) = searching.asked_web
    assert "antitrust ruling" in question and "product recall" in question and "-8.00%" in question
    moves = [f for f in d.store.findings("") if f["source"] == "move"]
    assert len(moves) == 2 and {f["note"] for f in moves} == {"联网查到 1 篇相关网页。"}
    # A page that cannot be judged goes to the event whose own words it has, and calls nobody.
    (found,) = (f for f in d.store.findings("") if f["source"] == "deep")
    assert found["what"] == "EXM antitrust ruling" and found["publisher"] == "Reuters" and not told
    await searching.quiet(EXM=91.8, SPY=500)
    assert len(searching.asked_web) == 1


async def test_a_move_of_the_whole_market_is_not_looked_into(searching):
    searching.book = {"EXM": (95.9, 96.1), "SPY": (479.5, 480.5)}
    await searching.quiet(EXM=100, SPY=500)
    await searching.trade(1, EXM=96, SPY=480)
    await settle()
    assert len(searching.leads("EXM")) == 2 and not searching.asked_web


@pytest.mark.parametrize("quoted", [True, False])
async def test_a_move_trades_alone_have_shown_needs_a_quote_before_the_web_is_asked(
    searching, monkeypatch, quoted
):
    pages(searching, monkeypatch, "Example Inc loses antitrust case", iso(searching.now))
    searching.book = None
    await searching.quiet(EXM=100)
    await searching.trade(1, EXM=92)
    assert not searching.leads("EXM")
    if quoted:
        searching.book = {"EXM": (91.7, 91.9)}
    await searching.trade(2, EXM=91.8)
    await settle()
    notes = {f["note"] for f in searching.d.store.findings("") if f["source"] == "move"}
    assert len(searching.asked_web) == int(quoted)
    assert notes == {"联网查到 1 篇相关网页。" if quoted else "没有报价能证实这次涨跌，未联网查证。"}


async def test_a_page_without_a_date_is_kept_as_unproven_and_goes_no_further(searching, monkeypatch, told):  # noqa: F811
    pages(searching, monkeypatch, "Example Inc antitrust case explained", "")
    d = searching.d
    d.app.settings.update({"events": {"paid": False}})
    row = next(row for row in d.store.monitors() if "antitrust" in row["spec"]["what"])
    await d._look("EXM", "move", "1", "moved -8.00%", searching.now.timestamp(), [row])
    (found,) = d.store.findings("")
    assert found["title"] == "网页提到相关内容，发布时间未核实｜Example Inc antitrust case explained"
    assert found["result"] == "" and not told and not d.store.query("SELECT id FROM news")


@pytest.mark.parametrize("asked", [True, False])
async def test_a_change_of_the_readers_own_page_is_told_and_moves_no_plan(active, reader, told, asked):  # noqa: F811
    d = active
    unremarkable(d)
    _, advice, _ = await a_followed_plan(d)
    url = "https://agency.example/licences"
    add(d, what="Example export licence", methods=["news", "quick"], query="Example licence")
    d.store.execute(
        "UPDATE event_monitors SET spec=json_set(spec,'$.recipe.methods',json('[\"page\",\"quick\"]'),"
        "'$.recipe.url',?)",
        (url,),
    )
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    reader("no")
    if not asked:
        d.app.settings.update({"events": {"paid": False}})
    d.app.llm.bearing = APPROVED

    def page(key, title):
        return event_monitor.Document(
            "page", "agency.example", key, title, url, "", publisher="agency.example"
        )

    await d._report("page", d.store.monitors(), [], 60)
    await d._report("page", d.store.monitors(), [page("1", "Holiday hours")], 60)
    assert not told  # nothing to do with the event, or nobody to say whether it has
    reader("yes")
    await d._report("page", d.store.monitors(), [page("2", "Example export licence granted")], 60)
    await judged(d)
    ((symbol, body),) = told
    assert symbol == "EXM" and body.startswith("网页提到相关内容，发布时间未核实｜Example")
    assert {f["result"] for f in d.store.findings("") if f["advisory_id"]} == {""}
    assert not d.app.llm.calls and not d.store.plan_states(advice["id"])
    assert not d.store.query("SELECT id FROM news")


async def test_a_finding_keeps_the_name_its_event_had(active):  # noqa: F811
    d = active
    add(d, what="Old topic", methods=["news"], query="Old topic")
    (row,) = d.store.monitors()
    d.store.observe_event(row, "news", "1", "A report", "lead")
    assert d.store.save_monitor(row["id"], row["spec"] | {"what": "New topic"}, row["revision"])
    assert d.store.findings("")[0]["what"] == "Old topic"


async def test_a_page_has_to_name_the_company_whose_move_it_is_to_explain(searching, monkeypatch):
    d = searching.d
    d.app.settings.update({"events": {"paid": False}})

    async def page(url):
        return release_page(
            url, "OtherCo antitrust ruling lifts sales", "OtherCo said so.", iso(searching.now)
        )

    monkeypatch.setattr(d.sources, "_page", page)
    rows = list(d._rows.values())
    await d._look("EXM", "move", "1", "moved -8.00%", searching.now.timestamp(), rows)
    assert not d.store.findings("") and not d.store.query("SELECT id FROM news")
    # What an agency publishes is no company's, so there the subject is enough.
    add(d, symbol="EXM", what="BIS export controls", methods=["move", "deep"])
    since_an_hour(d)
    d._reload(searching.now.timestamp())

    async def rule(url):
        return release_page(
            url, "BIS tightens export controls", "The rule applies today.", iso(searching.now)
        )

    monkeypatch.setattr(d.sources, "_page", rule)
    rows = list(d._rows.values())
    await d._look("EXM", "move", "2", "moved -8.00%", searching.now.timestamp(), rows)
    (found,) = d.store.findings("")
    assert found["what"] == "BIS export controls" and found["news_id"]


async def test_the_days_web_checks_are_shared_out_and_kept_for_what_is_signed_or_due(searching, monkeypatch):
    d = searching.d
    for symbol in ("ABC", "DUE"):
        d.store.add_watch(symbol, symbol + " Inc", None)
        add(d, symbol=symbol, what=symbol + " antitrust ruling", methods=["move", "deep"], query="antitrust")
    today = iso(datetime.combine(market_day(searching.now), time(16), MARKET_TZ))
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.target',?) WHERE symbol='DUE'", (today,))
    d._reload(searching.now.timestamp())
    rows = {row["symbol"]: row for row in d._rows.values()}
    assert d._allowance(rows["EXM"]) == Allowance(SEARCH_LIMIT - SEARCH_HELD, "EXM", 2)
    assert d._allowance(rows["DUE"]) == Allowance()

    def spend(symbol):
        d._meter(rows[symbol]).reserve("burst", "event_search", 0, **d._allowance(rows[symbol])._asdict())

    for _ in range(2):
        spend("EXM")
    with pytest.raises(Unavailable, match="EXM 今天的 2 次"):
        spend("EXM")
    for n in range(6):
        d.store.reserve_event(
            f"other-{n}", str(market_day()), "x", "burst", "event_search", 0, total=1, individual=1, ceiling=1
        )
    with pytest.raises(Unavailable, match="剩下的 4 次"):
        spend("ABC")
    for _ in range(4):
        spend("DUE")
    with pytest.raises(Unavailable, match="12 次联网查证已用完"):
        spend("DUE")
    # Nothing signed or due that would use them: none are kept.
    d.store.execute("UPDATE event_monitors SET status='paused' WHERE symbol='DUE'")
    d._reload(searching.now.timestamp())
    assert d.kept() == 0 and d._allowance(rows["ABC"]).max_calls == SEARCH_LIMIT


@pytest.mark.parametrize("order", ["", "working", "standing"])
async def test_a_halt_calls_the_reader_once_and_only_where_an_order_of_theirs_is_out(
    searching,
    monkeypatch,
    told,  # noqa: F811
    order,
):
    d = searching.d
    pages(searching, monkeypatch, "Example Inc halted", "")
    d.app.research.working = [{"symbol": "EXM"}] if order == "working" else []
    monkeypatch.setattr(d.store, "armed_orders", lambda symbol: int(order == "standing"))
    at = iso(searching.now - timedelta(seconds=30))

    def halted(code):
        title, url = "EXM trading halt · " + code, "https://www.nasdaqtrader.com/"
        return event_monitor.Document("halt", "EXM", f"EXM:{at}:{code}", title, url, at)

    rows = d.store.monitors()
    await d._report("halt", rows, [halted("T1")], 30)
    await d._report("halt", rows, [halted("T1"), halted("T2")], 30)  # listed again once the news is out
    await settle()
    assert len(told) == int(bool(order))
    if order:
        ((symbol, body),) = told
        assert symbol == "EXM" and "等待公司发布消息" in body and "复牌" in body
    leads = {f["title"] for f in d.store.findings("") if f["source"] == "halt"}
    assert len(leads) == 2 and len(searching.asked_web) == 1


# --- what the pages show ------------------------------------------------------------------------


async def test_the_pages_say_what_was_found_what_it_came_to_and_which_source_is_silent(active, monkeypatch):  # noqa: F811
    d = active
    d.app.settings.update({"events": {"native_search": True}})
    points = licence(), asking(None, "出口许可范围", "是否收窄？", "减仓", "继续", id="e2")
    _, advice, rows = await a_followed_plan(d, *points)
    now = utcnow()
    for n, row in enumerate(rows):  # one move, two events
        d.store.observe_event(row, "move", "77", "1 分钟涨跌 -8.00%。", "lead", result="looking" if n else "")
    (shown,) = event_view.findings(d.app, now)
    assert shown["events"] == 2 and shown["state"] == "looking" and shown["symbol"] == "NVDA"
    d.store.settle_move("NVDA", "move", "77", "联网查证没有找到能解释的公开报道。")
    (shown,) = event_view.findings(d.app, now)
    assert shown["state"] == "" and shown["note"].startswith("联网查证没有找到")
    # An answer that never came is not shown as still on its way.
    d.store.observe_event(rows[0], "agency", "k", "BIS rule", "lead", result="checking")
    states = {f["title"]: f["state"] for f in event_view.findings(d.app, now)}
    assert states["BIS rule"] == "checking"
    states = {f["title"]: f["state"] for f in event_view.findings(d.app, now + timedelta(minutes=16))}
    assert states["BIS rule"] == ""

    page = event_view.view(d.app)
    over = page["overview"]
    assert (over["events"], over["stocks"], over["signed"], over["found"]) == (2, 1, 0, 2)
    assert over["lookups"] == {"used": 0, "limit": 12, "reserved": 0} and not over["faults"]
    assert not page["decisions"] and event_view.view(d.app, "AMD")["findings"] == []

    # A source that has been silent for a while, and one that has only just failed.
    enabled = {m["key"] for m in page["items"][0]["estimate"]["methods"] if m["enabled"]}
    source = next(key for key in ("news", "search", "agency") if key in enabled)
    monkeypatch.setattr(event_monitor, "utcnow", lambda: now - timedelta(minutes=5))
    for row in rows:
        d._health(row, source, "error", after=900, detail="SourceError")
    assert not event_view.view(d.app)["overview"]["faults"]
    monkeypatch.setattr(event_monitor, "utcnow", lambda: now)
    for row in rows:
        d._health(row, source, "error", after=900, detail="SourceError")
    (fault,) = event_view.view(d.app)["overview"]["faults"]
    assert fault["source"] == source and fault["symbols"] == ["NVDA"] and not fault["signed"]
    assert (
        fault["since"] == iso(now - timedelta(minutes=5)) and fault["next"] and source not in fault["others"]
    )

    # A topic of the whole market has no stock to name.
    assert not fault["market"]
    add(d, symbol="", what="BIS export controls", methods=["agency"])
    topic = next(row for row in d.store.monitors() if not row["symbol"])
    for minutes in (5, 0):
        monkeypatch.setattr(event_monitor, "utcnow", lambda m=minutes: now - timedelta(minutes=m))
        d._health(topic, "agency", "error", after=900, detail="SourceError")
    wide = next(f for f in event_view.view(d.app)["overview"]["faults"] if f["source"] == "agency")
    assert wide["market"]

    # What waits for the reader is an event to answer, or a step an event has brought in.
    d.store.mark_step(advice["id"], "NVDA", "c1", status="due", due_at=iso(now), told_at=iso(now))
    (waiting,) = event_view.view(d.app)["decisions"]
    assert waiting["symbol"] == "NVDA" and waiting["step"] == "c1" and waiting["kind"] == "checkpoint"

    def figure(role, label):
        return next(f["value"] for f in event_view.figures(d.app)[role]["figures"] if f["label"] == label)

    assert figure("reader", "等你决定") == "1" and figure("researcher", "事件监测") == "3"
    assert figure("researcher", "今日联网查证") == "0 / 12" and figure("planner", "计划进入下一步") == "0"
    # An outcome a model read off the news leaves the event open to correction, and has moved the plan.
    read = {"by": "模型", "answer": "a", "from": "news"}
    d.store.mark_step(advice["id"], "NVDA", "c1", status="due", told_at=iso(now), verdict=read)
    assert figure("planner", "计划进入下一步") == "1" and figure("reader", "等你决定") == "0"
    # The figures are of the whole day, however few of its findings the page lists.
    monkeypatch.setattr(event_view, "SHOWN", 1)
    for n in range(3):
        d.store.observe_event(rows[0], "agency", f"n{n}", f"BIS notice {n}", "lead", result="none")
    assert len(event_view.view(d.app)["findings"]) == 1 and figure("planner", "今日事件结论") == "4"


async def test_headlines_set_aside_can_be_looked_over(active, reader):  # noqa: F811
    d = active
    _, _, rows = await a_followed_plan(d)
    reader("no")
    await d._report("search", rows, [headline("Nvidia export licence rumours, again")], 900)
    (row,) = event_view.filtered(d.app)
    assert row["symbols"] == ["NVDA"] and row["events"] == ["出口许可"] and row["source"] == "search"
    assert not event_view.view(d.app)["findings"]


async def test_each_role_shows_its_part_of_the_events(engine):  # noqa: F811
    from advisor import team

    shown = {role["key"]: role for role in (await team.view(engine))["roles"]}
    assert shown["researcher"]["figures"][0] == {"label": "事件监测", "value": "未开启"}
    assert [f["label"] for f in shown["planner"]["figures"]] == ["今日事件结论", "计划进入下一步"]
    assert shown["trader"]["figures"][0]["value"] == shown["reader"]["figures"][0]["value"] == "0"
    assert shown["lead"]["figures"] == []
    trigger = next(t for t in (await team.view(engine))["triggers"] if t["key"] == "event_monitor")
    assert trigger["role"] == "researcher" and "不会下单" in trigger["orders"]


@pytest.mark.parametrize(
    ("source", "publisher", "tier", "own"),
    [
        ("agency", "BIS", 1, False),
        ("ir", "NVIDIA CORP", 3, True),
        ("web", "Reuters", 2, False),
        ("web", "reuters.example.com", 4, False),
        ("web", "blog.example.com", 4, False),
        ("web", "Bloomberg.com", 2, False),
        ("web", "bloomberg.com.example", 4, False),
        ("google_news", "www.bloomberg.com", 2, False),
        ("google_news", "bloomberg.example.co.uk", 4, False),
        ("google_news", "reuters-news.example", 4, False),
        ("google_news", "reuters.example", 4, False),
        ("google_news", "Reuters", 2, False),
        ("web", "reuters.com.", 2, False),
        ("web", "reuters.example.com.", 4, False),
        ("web", "reuters.xn--p1ai", 4, False),
        ("google_news", "24/7 Wall St.", 3, False),
        ("google_news", "Investing.com UK", 3, False),
        ("web", "barrons.com", 2, False),
        ("web", "barronscom.com", 4, False),
        ("web", "newsfilecorp.com", 3, True),
        ("web", "newsfilecorpcom.com", 4, False),
    ],
)
def test_a_finding_is_ranked_by_who_published_it(source, publisher, tier, own):
    assert publisher_tier(source, publisher) == (tier, own)
