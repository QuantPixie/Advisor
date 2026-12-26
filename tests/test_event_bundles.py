"""Evidence must survive two independent readings and the final broker check."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_event_disclosures import BEYOND, ITEM
from test_event_watch import reading
from test_service import NO_ANSWER, a_live_plan, asking, engine, service_app  # noqa: F401

from advisor import event_watch
from advisor.event_bundles import Corroboration, group_risk
from advisor.event_meter import Meter
from advisor.event_policy import BUNDLE, IR, PAIR
from advisor.event_sources import Document, candidates, independent, media_documents
from advisor.event_watch import CriteriaDraft, EventJudgment, EventReview
from advisor.sources import SourceError
from advisor.sources.sec import Sec
from advisor.util import iso, market_day, utcnow

FIRST = "NVIDIA was charged today in a federal court filing which our reporters obtained from the clerk."
SECOND = "In an interview an enforcement officer confirmed that his agency has charged NVIDIA with fraud."
TEXT = (
    FIRST + "\nThe filing identifies the company's registered headquarters and "
    "a separate civil count for the conduct."
)
OTHER = (
    SECOND
    + "\nThe official spoke on the record after a hearing at which counsel appeared for the first time."
)
SAMPLE = "A sample company was charged in a civil complaint for a reporting issue."
DRAFT = "/api/stocks/NVDA/event-watch"


def article(n, stamp):
    return {
        "uid": "wire" + str(n),
        "source": "moomoo",
        "symbols": ["NVDA"],
        "published_at": iso(stamp),
        "publisher": "Reuters" if n == 1 else "Bloomberg",
        "content": TEXT if n == 1 else OTHER,
        "title": "Charges filed against NVIDIA" if n == 1 else "Agency confirms case against NVIDIA",
        "url": f"https://news.example.test/{n}",
    }


async def test_media_filter_trusts_original_groups_bodies_issuer_and_first_versions_only(store):
    spec = {"issuer": "NVDA", "name": "NVIDIA Corp", "groups": ["Reuters", "Bloomberg"], "feeds": ["moomoo"]}
    now = utcnow() - timedelta(seconds=2)
    store.add_news(article(1, now))
    store.add_news(article(2, now))
    articles = store.event_headlines(iso(now))
    docs = media_documents(articles, spec)
    assert len(docs) == 2 and independent(*docs)
    a = articles[0]
    for changed in [
        {"title": "According to a report, charges filed"},
        {"publisher": "News roundup"},
        {"revision": "correction"},
        {"symbols": ["EXM"]},
        {"origin": "Reuters"},
        {"content": "Fake content " + a["content"]},
    ]:
        assert not media_documents([a | changed], spec)
    assert not media_documents(articles, spec | {"name": "Different Company"})
    assert not independent(docs[0], docs[0])
    store.add_news(article(1, now) | {"title": "Correction to the report", "content": "withdrawn"})
    assert len(media_documents(store.event_headlines(iso(now)), spec)) == 1


async def test_attachments_are_verified_against_exact_filing_directory_and_type(monkeypatch):
    row = {"primaryDocument": "orig.htm", "accessionNumber": "0000000001-26-000101"}
    file = "release.htm"
    sec = Sec(None, None, "app test")
    url = sec.primary_url("1", row["accessionNumber"], file)
    link = url.removeprefix("https://www.sec.gov")

    async def get(address):
        if address.endswith("index.html"):
            return httpx.Response(200, text="<html>" + tr + "</html>")
        assert address == url
        return httpx.Response(200, text=f"<html><p>{TEXT}</p></html>", headers={"content-type": "text/html"})

    monkeypatch.setattr(sec, "_event_read", get)
    good = f'<tr><td>EX-99.1</td><td><a href="{link}">Release</a></td></tr>'
    tr = good
    target, body = await sec.event_exhibit("1", row)
    assert target == url and FIRST in body
    for malformed in (
        good * 2,
        good.replace("99.1", "99.2"),
        good.replace(link, "https://other.test/release.htm"),
        good.replace(link, "../release.htm"),
        good.replace(link, "orig.htm"),
    ):
        tr = malformed
        with pytest.raises(ValueError):
            await sec.event_exhibit("1", row)


async def desk_fixture(engine, monkeypatch, scenario):  # noqa: F811
    event = asking(None, "监管执法", "是否有正式起诉？", "卖出", "无操作", id="e1")
    event["outcomes"][0]["evidence"] = "原文明确披露公司被起诉"
    event["outcomes"][1]["evidence"] = "到期仍未发现"
    sale = dict(kind="sell", price=None, sell_pct=50, basis="touch", why="起诉", after=["e1.a"], until=[])
    broker, _, _, advisory = await a_live_plan(engine, checkpoints=[event], exits=[sale])
    engine.settings.update(
        {
            "events": {"enabled": True},
            "analysis": {"web_research": True},
            "trading": {"standing": True, "standing_on_source": True, "source_judge": "model"},
        }
    )
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: False)
    monkeypatch.setattr("advisor.event_sources.stocks_trade", lambda at: True)
    monkeypatch.setattr(engine.llm, "told", lambda task, language=True: task, raising=False)
    read = broker.quotes

    async def fresh(symbols):
        return {s: q | {"quote_at": iso(utcnow())} for s, q in (await read(symbols)).items()}

    broker.quotes = fresh
    app = service_app(engine.config)
    monkeypatch.setattr(engine, "config", SimpleNamespace(demo=False, public_url=engine.config.public_url))
    engine.newsroom.feeds.append(SimpleNamespace(name="moomoo"))
    calls = []

    async def answer(self, schema, *, task, research, user):
        calls.append(task)
        cost = SimpleNamespace(model="gpt-6.3-astra")
        if schema is CriteriaDraft:
            return schema(
                items=[ITEM],
                table=[{"conditions": [{"id": "complaint", "answer": "yes"}], "outcome": "a"}],
                beyond=[BEYOND],
            ), cost
        if schema is Corroboration:
            return schema(
                same_fact=True,
                independent=scenario != "syndicated",
                conflicts=False,
                first_quote=FIRST,
                second_quote=SECOND if scenario != "forged" else "Fabricated quote",
            ), cost
        quote = FIRST if FIRST in user else SECOND if SECOND in user else SAMPLE
        if schema is EventJudgment:
            return schema(items=[{"id": "complaint", "answer": "yes", "quote": quote}]), cost
        assert schema is EventReview
        source = json.loads(user)["source"]
        assert bool(source.get("publisher_checked")) == (source["form"] == PAIR)
        assert bool(source.get("identity_checked")) == (source["form"] != PAIR)
        return reading("unknown" if scenario == "uncertain" and quote == SECOND else "a", [quote]), cost

    monkeypatch.setattr(Meter, "subscription", answer)
    return app, broker, advisory, calls


async def sign(c, engine, aid, form, symbol="NVDA"):  # noqa: F811
    root = DRAFT.replace("NVDA", symbol)
    params = {"advisory_id": aid, "event_id": "c1"}
    draft = await c.get(root + "/draft", params=params | {"discovery": "true"})
    assert draft.is_success, draft.text
    terms = draft.json()
    assert form in terms["bundle_forms"]
    spec = {
        "form": form,
        "due": str(market_day() + timedelta(days=1)),
        "issuer": "untrusted",
        "groups": ["untrusted"],
    }
    req = params | {"source": BUNDLE, "spec": spec, "sample": SAMPLE}
    if form == PAIR and not engine.settings["trading"]["standing_on_media"]:
        assert (await c.post(root + "/checks", json=req)).status_code == 409
        engine.settings.update({"trading": {"standing_on_media": True}})
    built = await c.post(root + "/checks", json=req)
    assert built.is_success, built.text
    made = built.json()
    assert made["reference"]["sample"] == "typed"
    assert made["reference"]["spec"]["issuer"] == "NVDA"
    orders = terms["orders"]
    orders["a"]["limit_price"] = round(orders["a"]["limit_price"] * 0.98, 2)
    req.pop("sample")
    order = req | {
        "checks_id": made["checks_id"],
        "orders": orders,
        "days": 2,
        "extended": True,
        "fresh_seconds": 300,
    }
    preview = await c.post(root + "/confirmation", json=order)
    assert preview.is_success, preview.text
    expected = ["NVDA"] if symbol == "NVDA" else ["NVDA", symbol]
    assert [r["symbol"] for r in preview.json()["exposure"]["sequence"]] == expected
    token = preview.json()["confirmation"]
    assert not engine.store.event_watches(symbol)
    confirmed = await c.post(root + "/authorise", json={"confirmation": token, "confirmed": True})
    assert confirmed.is_success, confirmed.text
    watch_id = confirmed.json()["watches"][0]["id"]
    start = utcnow() - timedelta(minutes=10)
    engine.bundles._started = start
    engine.store.execute("UPDATE event_watches SET armed_at=? WHERE id=?", (iso(start), watch_id))
    return engine.store.event_watch(watch_id)


@pytest.mark.parametrize(
    "scenario",
    [
        "pair",
        "syndicated",
        "uncertain",
        "forged",
        "stale",
        "single",
        "primary",
        "changed",
        "disabled",
        "interrupted",
        "during_broker",
        "off_on",
        "conflict",
        "changed_late",
        "proof_expired",
    ],
)
async def test_only_verified_current_evidence_can_reach_the_desk(engine, monkeypatch, scenario):  # noqa: F811
    app, broker, advice, calls = await desk_fixture(engine, monkeypatch, scenario)
    form = IR if scenario in ("primary", "changed", "conflict", "changed_late") else PAIR
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        arm = await sign(c, engine, advice["id"], form)
        assert not broker.sent
        b = engine.bundles
        now = utcnow()
        if form == PAIR:
            engine.store.add_news(article(1, now - timedelta(seconds=350 if scenario == "stale" else 100)))
            if scenario != "single":
                engine.store.add_news(article(2, now - timedelta(seconds=10)))
        reads = []

        async def evidence(spec, at):
            reads.append(1)
            original = Document(
                IR,
                "NVDA",
                "release1",
                "new",
                "https://investor.nvidia.com/press.htm",
                iso(now - timedelta(seconds=15)),
                TEXT,
            )
            changed = Document(
                IR,
                "NVDA",
                "release2",
                "new",
                "https://investor.nvidia.com/correction.htm",
                iso(now - timedelta(seconds=14)),
                OTHER,
            )
            if scenario == "conflict":
                return [original, changed]
            if (scenario == "changed" and len(reads) > 1) or (scenario == "changed_late" and len(reads) > 2):
                return [changed]
            return [original]

        if form == IR:
            monkeypatch.setattr(b.sources, "evidence", evidence)
        if scenario == "interrupted":
            engine.store.claim_event_attempts([arm["id"]], "interrupted")
            await b.cycle()
        if scenario == "disabled":
            engine.apply_settings({"trading": {"standing_on_media": False}})
        if scenario in {"during_broker", "off_on"}:
            original = broker.quotes

            async def revoke(symbols):
                engine.apply_settings({"trading": {"standing_on_media": False}})
                if scenario == "off_on":
                    engine.apply_settings({"trading": {"standing_on_media": True}})
                return await original(symbols)

            broker.quotes = revoke
        if scenario == "proof_expired":
            monkeypatch.setattr(b, "fresh", lambda _: False)
        await b._poll(b._group(arm), [arm])
        await b._poll(b._group(arm), [arm])
        final = engine.store.event_watch(arm["id"])
        assert not b._issues
        if scenario in ("primary", "pair"):
            assert len(broker.sent) == 1, (engine.store.last_event_attempt(arm["id"]), final["detail"], calls)
            assert final["decided"] == "a" and final["status"] == "decided"
            assert final["review"]["documents"] == final["fast"]["documents"]
            assert not b.holds(final, "review", final["review"])
            assert calls.count("event_review") == (2 if form == PAIR else 1)
            assert engine.store.plan_states(advice["id"])["c1"]["status"] == "done"
        else:
            assert not broker.sent
            assert (engine.store.plan_states(advice["id"]).get("c1") or {}).get(
                "status", "waiting"
            ) == "waiting"
            if scenario in ("interrupted", "disabled", "during_broker", "off_on", "conflict", "changed_late"):
                assert final["status"] == "void"
            if scenario in ("forged", "syndicated", "stale", "single"):
                assert "event_review" not in calls


async def test_a_silent_source_is_told_once_it_lasts_and_unreadable_evidence_at_once(engine, monkeypatch):  # noqa: F811
    app, broker, advice, _ = await desk_fixture(engine, monkeypatch, "primary")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        arm = await sign(c, engine, advice["id"], IR)
    b, told, clock = engine.bundles, [], utcnow()
    monkeypatch.setattr(event_watch, "utcnow", lambda: clock)
    monkeypatch.setattr(
        event_watch, "market_day", lambda now=None: date(2026, 3, 7) if now is clock else market_day(now)
    )
    b.outage = AsyncMock(side_effect=lambda watch: told.append(watch["id"]))
    found = AsyncMock(side_effect=SourceError("example", "no answer"))
    monkeypatch.setattr(b.sources, "evidence", found)
    start = clock
    for minutes, times in ((0, 0), (9, 0), (10, 1), (30, 1)):
        clock = start + timedelta(minutes=minutes)
        await b._poll(b._group(arm), [arm])
        assert told == [arm["id"]] * times, minutes
    # It answers again, with something that cannot be read through and is not read a second time.
    found.side_effect, found.return_value = None, [SimpleNamespace()]
    day = date(2026, 3, 7)
    monkeypatch.setattr("advisor.event_bundles.market_day", lambda now=None: day if now else market_day())
    for _ in range(2):
        await b._poll(b._group(arm), [arm])
    assert told == [arm["id"]] * 2 and not broker.sent
    # A fresh failure on a trading day can reach the reader, once. No disclosure is replayed.
    day = date(2026, 3, 9)
    for _ in range(2):
        await b._poll(b._group(arm), [arm])
    assert told == [arm["id"]] * 3 and not broker.sent


@pytest.mark.parametrize("failure", ["unknown", "awaiting_approval", "failed"])
async def test_group_stops_after_inconclusive_or_failed_first_order(engine, monkeypatch, failure):  # noqa: F811
    _, broker, _, _ = await desk_fixture(engine, monkeypatch, failure)
    b = engine.bundles
    calls, stops = [], []

    async def deliver(arm, stage, result):
        calls.append((arm["id"], stage))
        return {"recorded": True, "standing_id": 10, "decided": True, failure: True}

    async def stop(arm, reason):
        stops.append(arm["id"])

    monkeypatch.setattr(b, "_valid", lambda _: True)
    monkeypatch.setattr(b, "_stop", stop)
    monkeypatch.setattr(b, "on_result", deliver)
    arms = [{"id": n} for n in (5, 8)]
    assert engine.store.claim_event_attempts([5, 8], "fact")
    await b._dispatch(arms, "fact", [{"review": {}, "fast": {}}] * 2)
    assert calls == [(5, "review"), (5, "fast")]
    assert stops == [5, 8] and not broker.sent
    assert not b._proof and not engine.store.claim_event_attempts([5, 8], "fact")
    b._proof = {5: {"fast": "x"}, 8: {"fast": "y"}}
    assert b.reserve_buy(arms[0], 100, 80)
    assert not b.reserve_buy(arms[1], 100, 80)


def test_every_publication_must_be_in_session_and_two_reports_within_five_minutes():
    bell = datetime.fromisoformat("2026-12-18T14:30:00+00:00")
    row = dict(
        spec={"form": PAIR},
        sessions="regular",
        armed_at=iso(bell - timedelta(hours=1)),
        fresh_seconds=600,
        expires_at=iso(bell + timedelta(hours=1)),
    )

    def docs(first, second):
        return [
            Document(PAIR, group, group, group, "", iso(bell + timedelta(seconds=delta)), text)
            for group, delta, text in (("AP", first, TEXT), ("Reuters", second, OTHER))
        ]

    at = bell + timedelta(seconds=350)
    assert not candidates(docs(-10, 15), row, at)
    assert candidates(docs(-10, 15), row | {"sessions": "extended"}, at)
    assert not candidates(docs(0, 301), row, at)
    assert not candidates(docs(0, 300), row | {"starts_at": iso(bell + timedelta(seconds=1))}, at)
    assert candidates(docs(0, 300), row, at)


async def test_withdrawn_event_cannot_reopen_media_authorization(engine, monkeypatch):  # noqa: F811
    app, broker, advice, calls = await desk_fixture(engine, monkeypatch, "pair")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        for outcome in ("b", None):
            answered = await c.post(
                "/api/stocks/NVDA/plan/events/c1", json={"advisory_id": advice["id"], "outcome": outcome}
            )
            assert answered.is_success
        params = {"advisory_id": advice["id"], "event_id": "c1", "discovery": "true"}
        draft = await c.get(DRAFT + "/draft", params=params)
        assert draft.status_code == 409 and "手动确认" in draft.text
        assert not calls and not broker.sent and not engine.store.event_watches("NVDA")


@pytest.mark.parametrize("scenario", ["unknown", "approval", "denied", "interrupted"])
async def test_only_the_original_receipt_can_complete_a_pending_event(engine, monkeypatch, scenario):  # noqa: F811
    app, broker, advice, _ = await desk_fixture(engine, monkeypatch, scenario)
    s, b = engine.store, engine.bundles
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        arm = await sign(c, engine, advice["id"], PAIR)
        n = arm["id"]

        def status():
            return (s.plan_states(advice["id"]).get("c1") or {}).get("status", "waiting")

        if scenario == "interrupted":
            assert s.claim_event_watch(n, "a", "test-interrupted")
            s.orphan_firing_standing()
            await b.reconcile()
            assert not s.pending_event_handoffs()
            assert not broker.sent and s.event_watch(n)["status"] == "void" and status() == "waiting"
            return
        if scenario == "unknown":
            broker.failure, broker.arrives_anyway = NO_ANSWER, True
        else:

            async def approve(request):
                broker.sent.append(request)
                return {"status": "awaiting_approval", "id": "app-test"}

            monkeypatch.setattr(broker, "submit_order", approve)
        for i in (1, 2):
            s.add_news(article(i, utcnow() - timedelta(seconds=10 - i)))
        await b._poll(b._group(arm), [arm])
        (pending,) = s.pending_event_handoffs()
        (leg,) = pending["orders"]
        cid = leg["client_order_id"]
        expected = "unknown" if scenario == "unknown" else "awaiting_approval"
        assert s.order(cid)["status"] == leg["status"] == expected
        await b.reconcile()
        assert status() == "waiting" and s.pending_event_handoffs()
        assert s.settle_order(
            cid,
            "rejected" if scenario == "denied" else "submitted",
            broker_order_id="test-1",
            expected=expected,
        )
        # One receipt transaction now moves both rows. A second settlement cannot overwrite it.
        resolved = "failed" if scenario == "denied" else "fired"
        assert s.standing_order(leg["id"])["status"] == resolved
        assert not s.settle_standing_found(cid, "fired", "duplicate")
        assert s.standing_order(leg["id"])["status"] == resolved
        account = engine.research.account
        original = account["id"]
        account["id"] = "different-test-account"
        await b.reconcile()
        assert s.pending_event_handoffs() and status() == "waiting"
        account["id"] = original
        await b.reconcile()
        await b.reconcile()
        assert not s.pending_event_handoffs() and status() == "done"
        assert len(broker.sent) == 1 and not broker.cancelled


@pytest.mark.parametrize("failure", [False, True])
async def test_cross_stock_signed_sequence_shares_evidence_never_confirmation(engine, monkeypatch, failure):  # noqa: F811
    app, broker, advice, calls = await desk_fixture(engine, monkeypatch, "pair")
    s, b = engine.store, engine.bundles
    s.add_watch("AAPL", "Apple Inc", None)
    broker.shares["AAPL"] = 25
    await engine.research.refresh_quotes(["NVDA", "AAPL"])
    await engine.research.refresh_portfolio()
    second = deepcopy(advice)
    second["symbol"] = "AAPL"
    second["analysis"]["plan"]["checkpoints"][0]["issuer"] = "NVDA"
    aid = s.add_advisory(second)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        a = await sign(c, engine, advice["id"], PAIR)
        fake = a | {"symbol": "AAPL"}
        with pytest.raises(ValueError):
            group_risk(s, fake | {"spec": a["spec"] | {"form": IR}}, {})
        buys = {
            k: {"ticket": {"side": "buy", "limit_price": 10.0, "shares": v}}
            for k, v in [("a", 15), ("b", 10)]
        }
        assert group_risk(s, fake, buys)["max_buy"] == 150
        other = await sign(c, engine, aid, PAIR, "AAPL")
        assert a["spec"]["issuer"] == other["spec"]["issuer"] and a["id"] != other["id"]
        assert b._group(a) == b._group(other) and not broker.sent
        if failure:
            broker.failure, broker.arrives_anyway = NO_ANSWER, True
        for i in (1, 2):
            s.add_news(article(i, utcnow() - timedelta(seconds=10 - i)))
        await b._poll(b._group(a), [a, other])
        assert calls.count("event_corroboration") == 1
        assert [r["symbol"] for r in broker.sent] == (["NVDA"] if failure else ["NVDA", "AAPL"])
        assert s.event_watch(other["id"])["status"] == ("void" if failure else "decided")
        assert bool(s.pending_event_handoffs()) == failure
