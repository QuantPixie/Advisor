"""Closing prices for an earnings action are separate from the disclosure that settled it."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_checkpoint_reviews import DUE, PRIOR, event, save
from test_checkpoint_reviews import app as app

from advisor import checkpoint_reviews, closing_stop
from advisor.analytics.disclosures import Bundle
from advisor.sources import Http
from advisor.sources.alpaca import Alpaca
from advisor.util import iso, market_day

PREVIOUS = PRIOR.replace(hour=16, minute=0)
SHORT = DUE.replace(hour=13, minute=0)
NEXT = (DUE + timedelta(days=3)).replace(hour=16, minute=0)
ENDS = [PREVIOUS - timedelta(days=2), PREVIOUS, SHORT, NEXT]


def calendar(ends=ENDS):
    return [(int(t.replace(hour=9, minute=30).timestamp()), int(t.timestamp())) for t in ends]


def observation(when, close):
    return {
        "symbol": "TEST",
        "source": "Alpaca SIP",
        "date": market_day(when).isoformat(),
        "session_end": iso(when),
        "price": close,
    }


def test_require_complete_calendar_exclude_pre_plan_close_and_respect_short_days():
    ends, follows = closing_stop.sessions(calendar(), PREVIOUS + timedelta(seconds=1), DUE)
    assert ends == [SHORT] and follows == NEXT
    assert not closing_stop.sessions(calendar(), PREVIOUS, DUE.replace(hour=12))[0]
    for invalid in [[], calendar()[2:], calendar()[:-1], calendar()[::-1], calendar() + calendar()]:
        with pytest.raises(ValueError):
            closing_stop.sessions(invalid, PRIOR, DUE)
    with pytest.raises(ValueError):
        closing_stop.sessions(calendar([ENDS[0], DUE.replace(hour=18), NEXT]), PRIOR, DUE)


@pytest.mark.parametrize(
    "error", ["missing", "duplicate", "other", "iex", "wrong_time", "zero", "nan", "reverse"]
)
def test_an_incomplete_history_never_clears_the_stop(error):
    rows = [observation(PREVIOUS, 101), observation(SHORT, 102)]
    if error == "missing":
        rows.pop(0)
    elif error == "duplicate":
        rows[0] = rows[1]
    elif error == "other":
        rows[0]["symbol"] = "OTHER"
    elif error == "iex":
        rows[0]["source"] = "IEX"
    elif error == "wrong_time":
        rows[1]["session_end"] = iso(DUE)
    elif error == "reverse":
        rows.reverse()
    else:
        rows[0]["price"] = 0 if error == "zero" else float("nan")
    with pytest.raises(ValueError):
        closing_stop.compare({"symbol": "TEST", "price": 100}, [PREVIOUS, SHORT], rows)


async def test_read_all_closes_without_changing_the_two_session_path():
    def reply(req):
        params = req.url.params
        assert params["feed"] == "sip" and params["adjustment"] == "raw"
        assert params["start"] == "2030-12-31" and params["end"] == iso(SHORT)
        return httpx.Response(
            200,
            json={
                "bars": {
                    "TEST": [
                        {"t": iso(t.replace(hour=0, minute=0)), "c": price}
                        for t, price in zip(ENDS[:3], [100, 105, 110], strict=True)
                    ]
                }
            },
        )

    http = Http("test", transport=httpx.MockTransport(reply))
    try:
        source = Alpaca(http, "example", "test")
        data = await source.session_closes("TEST", ENDS[:3])
        assert [v["price"] for v in data] == [100, 105, 110]
        result = closing_stop.compare({"symbol": "TEST", "price": 100}, ENDS[:3], data)
        assert result["status"] == "hit" and result["hit_day"] == "2030-12-31"
    finally:
        await http.close()


def example(app, monkeypatch, *, basis="close", start=PRIOR, prices=(108, 110)):
    history = SimpleNamespace(
        intraday_calendar=AsyncMock(return_value=calendar()),
        session_closes=AsyncMock(
            return_value=[
                observation(t, p) for t, p in zip([PREVIOUS, SHORT], prices, strict=True) if t > start
            ]
        ),
    )
    monkeypatch.setattr(app.research, "history", history)
    point = event()
    point["outcomes"][0]["then"] = "若未触发收盘止损，保留计划。"
    stop = {"id": "s1", "basis": basis, "price": 100.0, "why": "模拟"}
    written = {
        "summary": "test",
        "change": "",
        "entries": [],
        "targets": [],
        "stop": stop,
        "checkpoints": [point],
    }
    aid = save(
        app,
        point,
        created_at=iso(start),
        analysis={"summary": "test", "plan": written, "position_cap_pct": 5},
    )
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE)
    return history, app.store.advisory(aid), point


@pytest.mark.parametrize("price,status", [(100, "hit"), (95, "hit"), (101, "clear")])
async def test_plan_stop_first_not_latest_close_is_checked_before_an_earnings_proposal(
    app, monkeypatch, price, status
):
    source, a, _ = example(app, monkeypatch, prices=(price, 111))
    aid = a["id"]
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    row = app.store.event_reviews(aid)["c1"]
    s = row["review"]["closing_stop"]
    assert s["status"] == status and s["sessions"] == 2 and s["low"] == price and s["last_close"] == 111
    if status == "hit":
        assert s["hit_day"] == "2031-01-02" and s["hit_close"] == price
    assert not app.store.plan_states(aid) and not row["review"]["applied"]
    assert row["review"]["verdict"]["answer"] == "a"
    assert "action_only" in app.llm.structured.await_args.kwargs["user"]
    assert app.planner.view("TEST", None)["graph"]["events"][0]["review"]["closing_stop"]["status"] == status
    assert app.planner.findings("TEST")["events"][0]["closing_stop"]["status"] == status
    source.session_closes.assert_awaited_once()
    assert app.store.cache_get("review:stop:TEST")["digest"] == s["digest"]
    assert json.dumps(row["review"]) == json.dumps(app.store.event_reviews(aid)["c1"]["review"])
    b = Bundle("TEST")
    original = b.fingerprint()
    b.closing_stop = s
    assert b.fingerprint() == original


async def test_after_market_plan_starts_with_next_close_and_a_late_check_preserves_approval(app, monkeypatch):
    source, a, _ = example(app, monkeypatch, start=PREVIOUS + timedelta(minutes=2), prices=(80, 115))
    aid = a["id"]
    source.session_closes.side_effect = TimeoutError
    await app.reviews.review(app.store.next_reviews(DUE)[0], DUE)
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["closing_stop"]["status"] == "missing"
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    state = app.store.plan_states(aid)
    assert state["c1"]["verdict"]["by"] == "你"
    source.session_closes.side_effect = None
    later = DUE + timedelta(minutes=5)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: later)
    app.reviews.facts.follow(later, PRIOR)
    await asyncio.gather(*list(app._tasks))
    latest = app.reviews.visible(a)["c1"]
    assert latest["closing_stop"]["status"] == "clear" and latest["closing_stop"]["sessions"] == 1
    assert latest["closing_stop"]["first"] == "2031-01-03"
    assert latest["review"] == row["review"] and app.store.plan_states(aid) == state
    assert app.llm.structured.await_count == 1
    assert "closing_stop" not in app.store.event_reviews(aid)["c1"]
    app.reviews.reader.clear()
    assert "closing_stop" not in app.reviews.visible(a)["c1"]


async def test_never_replace_a_pending_close_with_the_previous_day(app, monkeypatch):
    source, a, p = example(app, monkeypatch, start=PREVIOUS + timedelta(minutes=2))
    s = await app.reviews.stops.read(a, p, SHORT - timedelta(minutes=5))
    assert s["status"] == "before" and s["next_check"] == iso(SHORT)
    s = await app.reviews.stops.read(a, p, SHORT + timedelta(minutes=1))
    assert s["status"] == "missing" and s["next_check"] == iso(SHORT + timedelta(minutes=5))
    source.session_closes.assert_not_awaited()
    s = await app.reviews.stops.read(a, p, SHORT + timedelta(minutes=5))
    assert s["status"] == "clear"


async def test_skip_unrelated_outcomes_and_touches_and_ignore_a_replaced_source(app, monkeypatch):
    source, a, p = example(app, monkeypatch, basis="touch")
    assert not await app.reviews.stops.read(a, p, DUE)
    a["analysis"]["plan"]["stop"]["basis"] = "close"
    assert not await app.reviews.stops.read(a, event(), DUE)
    source.intraday_calendar.assert_not_awaited()

    async def swapped(*_):
        app.reviews.reader.clear()
        return [observation(PREVIOUS, 110), observation(SHORT, 111)]

    source.session_closes.side_effect = swapped
    assert not await app.reviews.stops.read(a, p, DUE)
    assert not app.store.cache_get("review:stop:TEST")
