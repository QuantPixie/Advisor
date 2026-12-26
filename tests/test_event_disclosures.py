"""The dashboard drafts, rehearses and confirms once. Only original disclosures can trigger."""

import asyncio
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_event_watch import reading
from test_sec_litigation import BODY, DOC, release
from test_service import a_live_plan, asking, engine, service_app  # noqa: F401

from advisor import event_watch
from advisor.api import create_app
from advisor.event_watch import CriteriaDraft, EventJudgment, EventReview, SecEventSource
from advisor.sources import SourceError
from advisor.sources.sec_litigation import litigation_url
from advisor.trading import checked_outcome
from advisor.util import MARKET_TZ, iso, market_day, utcnow
from advisor.watch_draft import draft, filing_form

ISSUER = "EXAMPLE CORP"
FACT = "The Commission charged our company with making materially misleading disclosures today."
ITEM = {"id": "complaint", "ask": "Is the issuer itself charged?", "where": ["charged"], "absent": "unknown"}
BEYOND = {"outcome": "b", "why": "没有公告不能证明未被起诉。"}
CHECKS = {
    "items": [ITEM],
    "table": [{"when": {"complaint": "yes"}, "outcome": "a"}],
    "else": "unknown",
    "beyond": [BEYOND],
}
SPEC = {"cik": 1045810, "form": "8-K+SEC-LR", "period": "", "due": "2099-01-01", "issuer": ISSUER}


def test_drafts_both_channels_from_the_question_and_outcome_evidence_without_a_fiscal_period(monkeypatch):
    monkeypatch.setattr("advisor.watch_draft.market_day", lambda: date(2026, 12, 12))
    event = {
        "what": "点名英伟达的正式执法行动",
        "question": "有没有出现点名英伟达的正式处罚、SEC起诉，或者撤销它的出口许可？",
        "at": "2026-12-23",
        "outcomes": [
            {
                "key": "a",
                "label": "处罚",
                "evidence": "监管机构的正式文件或英伟达的8-K明确写出",
                "acts": [{"advance": {"side": "sell", "sell_pct": 100}}],
            },
            {"key": "b", "label": "未见", "acts": [], "lines": [{"price": 110}]},
        ],
    }
    terms = draft(event, [], 128.27)
    assert terms["spec"] == {"form": "8-K+SEC-LR", "period": "", "due": "2026-12-23"}
    assert terms["days"] == 12 and terms["source"] == "sec_event" and not terms["orders"]["b"]
    assert terms["orders"]["a"] == {"side": "sell", "type": "limit", "limit_price": 128.27, "sell_pct": 100}
    assert draft(event | {"at": None}, [], 100)["spec"]["due"] == "2026-12-25"
    assert filing_form({"what": "季度报告"}) == "10-Q"
    assert filing_form({"what": "10-K 及 10-Q"}) is None
    assert filing_form({"what": "美国商务部出口许可"}) is None
    assert filing_form({"what": "8-K/A"}) is None
    assert filing_form({"what": "SEC 民事诉讼"}) == "SEC-LR"
    assert filing_form({"what": "8-K公告"}) == "8-K"


def filing(stamp, doc="0001045810-26-000090"):
    return dict(
        accessionNumber=doc,
        acceptanceDateTime=iso(stamp),
        form="8-K",
        filingDate=str(market_day(stamp)),
        reportDate=str(market_day(stamp)),
        primaryDocument="report.htm",
        items="8.01",
    )


def report(stamp, sentence):
    return f"""<html><body><ix:header><ix:hidden>
    <ix:nonNumeric name="dei:DocumentType">8-K</ix:nonNumeric>
    <ix:nonNumeric name="dei:EntityCentralIndexKey">0001045810</ix:nonNumeric>
    <ix:nonNumeric name="dei:DocumentPeriodEndDate">{market_day(stamp)}</ix:nonNumeric>
    </ix:hidden></ix:header><h2>Item 8.01 Other Events</h2>
    <p>{sentence}</p><h2>Signatures</h2></body></html>""".encode()


def test_canonical_8k_requires_the_same_issuer_report_date_items_and_complete_original():
    now = utcnow()
    source = SecEventSource(None)
    row = filing(now)
    receipt, _ = next(source.documents({"spec": SPEC}, ([row], [])))
    body = report(now, FACT)
    assert FACT in source.text(body, SPEC, receipt)
    for old, new in [
        (b"1045810", b"1045811"),
        (b"8-K", b"8-K/A"),
        (b"8.01", b"5.02"),
        (b"Signatures", b""),
        (b"</html>", b""),
        (row["reportDate"].encode(), b"2024-02-01"),
    ]:
        with pytest.raises(ValueError):
            source.text(body.replace(old, new), SPEC, receipt)
    for rows in (
        [row | {"form": "8-K/A"}],
        [row, row | {"form": "8-K/A"}],
        [row | {"items": ""}],
        [row | {"items": "9.01"}],
        [row | {"primaryDocument": "../wrong.htm"}],
    ):
        assert not list(source.documents({"spec": SPEC}, (rows, [])))


def test_current_reports_require_positive_evidence_and_the_signed_judge():
    for bad in (
        {"items": [ITEM | {"absent": "no"}]},
        {"items": [ITEM | {"new_only": True}]},
        {"table": [{"when": {"complaint": "no"}, "outcome": "a"}]},
    ):
        with pytest.raises(ValueError):
            event_watch.event_checks(CHECKS | bad)
    proof = {"by": "model", "id": "complaint", "answer": "yes", "quote": FACT, "quotes": [FACT]}
    assert checked_outcome(CHECKS, [proof], judge="model") == "a"
    assert checked_outcome(CHECKS, [proof], judge="jev") == "unknown"
    assert checked_outcome(CHECKS, [proof | {"quotes": ["bogus"]}], judge="model") == "unknown"


class Wire:
    def __init__(self):
        self.now = utcnow() - timedelta(seconds=2)
        self.old = self.now - timedelta(days=5)
        self.live = ""
        self.reads = 0

    async def event_issuer(self, cik):
        assert cik == "1045810"
        return ISSUER

    async def event_rows(self, cik):
        rows = [filing(self.old)]
        if self.live:
            rows.append(filing(self.now, "0001045810-26-000091"))
        if self.live in ("8-K", "both", "disagree", "changed"):
            rows.append(filing(self.now, "0001045810-26-000092"))
        return rows

    async def primary_document(self, cik, row):
        doc = row["accessionNumber"]
        if doc.endswith("92"):
            self.reads += 1
            if self.live == "changed" and self.reads > 1:
                return report(self.now, "Correction: the Commission did not charge the company.")
        return report(
            self.old if doc.endswith("90") else self.now,
            FACT if doc.endswith("92") else "A new officer was appointed.",
        )

    async def litigation_rows(self):
        if self.live == "offline":
            raise SourceError("SEC", "forbidden", 403)
        doc = DOC if self.live in ("SEC-LR", "both") else "LR-26710"
        public = self.now if doc == DOC or self.live == "replay" else self.old
        return [
            dict(
                doc_id=doc,
                url=litigation_url(doc),
                title="Example Corporation and Jane Doe",
                published_at=iso(public),
                filed_on=str(market_day(public)),
            )
        ]

    async def litigation_document(self, doc_id):
        day = market_day(self.now if doc_id == DOC or self.live == "replay" else self.old)
        return release(heading=day.strftime("%B %d, %Y")).replace(b"26711", doc_id[3:].encode())

    async def answer(self, schema, *, task, research, user):
        assert not research
        cost = SimpleNamespace(model="fake")
        if schema is CriteriaDraft:
            assert json.loads(user)["target_spec"]["issuer"] == ISSUER
            return schema(
                items=[ITEM],
                table=[{"conditions": [{"id": "complaint", "answer": "yes"}], "outcome": "a"}],
                beyond=[BEYOND],
            ), cost
        quote = FACT if FACT in user else BODY
        if schema is EventJudgment:
            return schema(items=[{"id": "complaint", "answer": "yes", "quote": quote}]), cost
        assert schema is EventReview and json.loads(user)["source"]["identity_checked"]
        return reading("unknown" if self.live == "disagree" else "a", [quote]), cost


@pytest.mark.parametrize("channel", ["8-K", "SEC-LR", "disagree", "both", "changed", "wire", "wire-off"])
async def test_dual_watch_from_draft_to_one_verified_order(engine, monkeypatch, channel):  # noqa: F811
    planned = str(market_day() + timedelta(days=2)) if channel == "8-K" else None
    event = asking(planned, "监管执法", "是否有 SEC 起诉？", "卖出", "不下单", id="e1")
    event["outcomes"][0]["evidence"] = "公司 8-K 正文或 SEC 民事诉讼公告明确披露公司被起诉"
    event["outcomes"][1]["evidence"] = "截止时仍未发现正式诉讼"
    sale = dict(kind="sell", price=None, sell_pct=50, basis="touch", why="起诉", after=["e1.a"], until=[])
    broker, _, _, advisory = await a_live_plan(engine, checkpoints=[event], exits=[sale])
    engine.settings.update({"plan": {"availability": "scheduled", "act_time": "12:25"}})
    engine.store.set_watch_identity("NVDA", "Not the authoritative name", "0001045810")
    engine.settings.update(
        {"sources": {"sec_filings": True}, "trading": {"standing": True, "source_judge": "model"}}
    )
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: False)
    read = broker.quotes

    async def fresh(symbols):
        return {s: q | {"quote_at": iso(utcnow())} for s, q in (await read(symbols)).items()}

    broker.quotes = fresh
    app = service_app(engine.config)
    wire = Wire()
    watcher = engine.event_watcher
    watcher.sources["sec_event"] = SecEventSource(wire)
    monkeypatch.setattr(engine.llm, "answer", wire.answer)
    base = "/api/stocks/NVDA/event-watch"
    params = {"advisory_id": advisory["id"], "event_id": "c1"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
        assert (await c.get(base + "/draft", params=params | {"advisory_id": 999})).status_code == 409
        terms = (await c.get(base + "/draft", params=params)).json()
        assert terms["spec"]["period"] == "" and terms["spec"]["form"] == "8-K+SEC-LR"
        named = params | {"source": terms["source"], "spec": terms["spec"] | {"cik": 1, "issuer": "forged"}}
        joint = channel.startswith("wire")
        if joint:
            named["spec"]["form"] = "RTPR+8-K"
        assert (await c.post(base + "/checks", json=named)).status_code == 409
        engine.settings.update({"trading": {"standing_on_source": True}})
        if joint:
            from advisor.sources.rtpr import Rtpr

            assert (await c.post(base + "/checks", json=named)).status_code == 409
            feed = Rtpr(None, "fake")
            feed.state = "live"
            engine._rtpr = feed
            engine.newsroom.feeds.append(feed)
        built = await c.post(base + "/checks", json=named)
        assert built.is_success, built.text
        made = built.json()
        if joint:
            assert made["reference"]["form"] == "8-K" and not made["rehearsal"]["additional"]
        else:
            assert made["rehearsal"]["additional"][0]["reference"]["doc_id"] == "LR-26710"
        order = terms["orders"]["a"]
        assert order["sell_pct"] == 50
        # A below-market sell limit lets the mock broker's fresh bid pass the price check.
        order["limit_price"] = round(order["limit_price"] * 0.98, 2)
        payload = named | {
            "checks_id": made["checks_id"],
            "orders": terms["orders"],
            "days": 3,
            "fresh_seconds": 180,
            "extended": True,
        }
        assert (
            await c.post(base + "/confirmation", json=payload | {"spec": terms["spec"] | {"form": "8-K"}})
        ).status_code == 409
        preview = await c.post(base + "/confirmation", json=payload)
        assert preview.is_success, preview.text
        assert preview.json()["watch"]["spec"]["issuer"] == ISSUER
        if planned:
            expires = event_watch.clock_at(preview.json()["watch"]["expires_at"])
            assert expires.astimezone(MARKET_TZ).strftime("%Y-%m-%d %H:%M") == planned + " 12:25"
        assert not engine.store.event_watches() and not broker.sent
        signed = await c.post(
            base + "/authorise", json={"confirmed": True, "confirmation": preview.json()["confirmation"]}
        )
        assert signed.is_success, signed.text
        watch_id = signed.json()["watches"][0]["id"]
        start = iso(wire.now - timedelta(seconds=45))
        engine.store.execute("UPDATE event_watches SET armed_at=? WHERE id=?", (start, watch_id))

        async def poll():
            watcher.sources["sec_event"]._until = 0
            await watcher._poll(
                ("sec_event", "1045810:" + named["spec"]["form"]), engine.store.event_watches()
            )
            await asyncio.gather(*watcher._reading)

        if joint:
            wire.live = "8-K"
            await poll()
            assert not broker.sent and wire.reads == 0
            if channel == "wire-off":
                engine._retire_wire()
                assert engine.store.event_watch(watch_id)["status"] == "void"
                await watcher.close()
                return
            signal = dict(symbol="NVDA", url="https://rtpr.io/a/1?sig=private", title="Company announcement")
            for n, stamp in enumerate((wire.old, wire.now)):
                feed._recent = [
                    signal | {"published_at": iso(stamp), "url": f"https://rtpr.io/a/{n}?sig=private"}
                ]
                feed.pushed({"NVDA"})
                if n == 0:
                    await poll()
                    assert wire.reads == 0
            await poll()
            await poll()
            result = engine.store.event_watch(watch_id)
            assert result["fast"]["wire"] == result["review"]["wire"] and "sig=" not in str(result)
            assert len(broker.sent) == 1
            await watcher.close()
            return
        wire.live = "unrelated"
        await poll()
        assert not broker.sent and engine.store.event_watch(watch_id)["doc_id"] is None
        wire.live = "replay"
        await poll()
        assert not broker.sent and engine.store.event_watch(watch_id)["doc_id"] is None
        wire.live = channel
        await poll()
        await poll()
        result = engine.store.event_watch(watch_id)
        if channel in ("disagree", "both", "changed"):
            assert not broker.sent and result["status"] == "void"
        else:
            assert result["status"] == "decided" and result["fast"]["sha256"] == result["review"]["sha256"]
            assert result["fast"]["form"] == channel
            assert [(r["side"], r["type"], r["qty"]) for r in broker.sent] == [("sell", "limit", "20")]
    await watcher.close()


async def test_feed_failure_blocks_combined_rehearsal_and_warns_once_an_outage_lasts(monkeypatch):
    wire = Wire()
    wire.live = "offline"
    source = SecEventSource(wire)
    with pytest.raises(ValueError, match="SEC 民事诉讼公告"):
        await source.samples(SPEC)
    warnings = []

    async def warn(arm):
        warnings.append(arm["id"])

    arm = {
        "id": 1,
        "source": "sec_event",
        "spec": SPEC,
        "armed_at": iso(wire.now),
        "expires_at": iso(utcnow() + timedelta(days=1)),
    }
    watcher = event_watch.EventWatcher(wire, None, None, armed=lambda: [arm], on_result=None, on_outage=warn)
    start = clock = utcnow()
    monkeypatch.setattr(event_watch, "utcnow", lambda: clock)
    for minutes, status, told in [
        (0, "offline", 0),
        (9, "offline", 0),
        (10, "offline", 1),
        (30, "offline", 1),
        (31, "", 1),  # it answers: the next failure starts a new outage
        (32, "offline", 1),
        (41, "offline", 1),
        (42, "offline", 2),
    ]:
        clock = start + timedelta(minutes=minutes)
        wire.live = status
        watcher.sources["sec_event"]._until = 0
        await watcher._poll(("sec_event", "1045810:8-K+SEC-LR"), [arm])
        await asyncio.gather(*watcher._reading)
        assert warnings == [1] * told, minutes
    await watcher.close()


def test_a_source_still_down_on_monday_reports_only_watches_first_affected_on_days_off(monkeypatch):
    now = datetime(2026, 3, 6, 12, tzinfo=MARKET_TZ)
    monkeypatch.setattr(event_watch, "utcnow", lambda: now)
    groups, source = event_watch.Outages(), ("sec_event", "x")
    friday, saturday = {"id": 1}, {"id": 2}
    assert not groups.failed(source, [friday])
    now += groups.LASTING
    assert groups.failed(source, [friday]) == [friday]
    now += timedelta(days=1)
    assert groups.failed(source, [friday, saturday]) == [saturday]
    now += timedelta(days=1)
    assert not groups.failed(source, [friday, saturday])
    now += timedelta(days=1)
    assert groups.failed(source, [friday, saturday]) == [saturday]
    assert not groups.failed(source, [friday, saturday])
    groups.over(source)
    assert not groups.failed(source, [saturday])


def test_an_outage_around_the_minute_an_event_is_due_is_said_sooner(monkeypatch):
    start = clock = utcnow()
    monkeypatch.setattr(event_watch, "utcnow", lambda: clock)
    outages, group = event_watch.Outages(), ("sec_event", "x")
    due = {"id": 1, "spec": {"target": iso(start + timedelta(minutes=12))}}
    later = {"id": 2, "spec": {"target": iso(start + timedelta(days=2))}}
    said = []
    for minutes in (0, 1, 2, 5, 10, 11):
        clock = start + timedelta(minutes=minutes)
        said.append([arm["id"] for arm in outages.failed(group, [due, later])])
    assert said == [[], [], [1], [], [2], []]
    outages.keep([])  # no watch asks for the source any more
    assert not outages.failed(group, [due])


async def test_a_signed_filing_is_due_when_the_plan_it_was_signed_for_says(engine, monkeypatch):  # noqa: F811
    at = (utcnow() + timedelta(minutes=90)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    event = asking(f"{at:%Y-%m-%d %H:%M}", "监管执法", "是否有 SEC 起诉？", "卖出", "不下单", id="e1")
    _, _, _, advisory = await a_live_plan(engine, checkpoints=[event])
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    create_app(engine.config)
    clock = at - timedelta(minutes=5)
    monkeypatch.setattr(event_watch, "utcnow", lambda: clock)
    signed = {
        "id": 1,
        "symbol": "NVDA",
        "advisory_id": advisory["id"],
        "event_id": "c1",
        "spec": {"form": "8-K"},
    }
    former = signed | {"id": 2, "advisory_id": advisory["id"] - 1}
    failed, group = engine.event_watcher._outages.failed, ("sec_event", "x")
    assert not failed(group, [signed, former])
    clock += timedelta(minutes=2)
    assert failed(group, [signed, former]) == [signed]


# --- a pushed press-release headline, alone ---------------------------------------------------

HEADLINE = "NVIDIA Receives Export License Approval for Its Next Accelerators"
LICENCE = {
    "id": "licence",
    "ask": "Does the headline say the company itself received the export licence?",
    "where": ["export licen", "license approv"],
    "absent": "unknown",
}
NO_RELEASE = {"outcome": "b", "why": "没有新闻稿不能证明未获许可。"}


class Readers:
    """The compiler, the quick reader and the reviewer of a headline, each as a model answers."""

    def __init__(self):
        self.tasks, self.review, self.meanwhile = [], "a", None

    async def answer(self, schema, *, task, research, user):
        assert not research
        self.tasks.append(task)
        asked, cost = json.loads(user), SimpleNamespace(model="fake")
        if schema is CriteriaDraft:
            assert asked["target_spec"] == asked["reference"]["spec"]
            assert asked["target_spec"]["form"] == "RTPR" and asked["target_spec"]["names"] == ["NVIDIA"]
            return schema(
                items=[LICENCE],
                table=[{"conditions": [{"id": "licence", "answer": "yes"}], "outcome": "a"}],
                beyond=[NO_RELEASE],
            ), cost
        if schema is EventJudgment:
            (passage,) = asked["passages"]
            return schema(items=[{"id": "licence", "answer": "yes", "quote": passage}]), cost
        assert schema is EventReview
        # Of a headline the rules claim only what they checked: never that it is about the company.
        assert asked["source"]["headline_only"] is True and "identity_checked" not in asked["source"]
        if self.meanwhile:
            self.meanwhile()
        return reading(self.review, [asked["document"]]), cost


@pytest.mark.parametrize("case", ["fires", "disagree", "reworded", "switched-off", "disconnected"])
async def test_a_headline_alone_sends_the_signed_order_once_and_only_by_the_signed_list(
    engine,  # noqa: F811
    monkeypatch,
    case,
):
    from advisor.sources.rtpr import Rtpr

    event = asking(None, "出口许可新闻稿", "公司是否宣布获得出口许可？", "卖出", "不下单", id="e1")
    event["outcomes"][0]["evidence"] = "公司新闻稿标题写明已获得出口许可"
    event["outcomes"][1]["evidence"] = "截止时仍未见公司新闻稿"
    sale = dict(kind="sell", price=None, sell_pct=50, basis="touch", why="许可", after=["e1.a"], until=[])
    broker, _, _, advisory = await a_live_plan(engine, checkpoints=[event], exits=[sale])
    engine.store.set_watch_identity("NVDA", "NVIDIA CORP", "0001045810")
    engine.settings.update(
        {"sources": {"sec_filings": True}, "trading": {"standing": True, "source_judge": "model"}}
    )
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    monkeypatch.setattr("advisor.trading.stocks_trade", lambda: True)
    monkeypatch.setattr("advisor.trading.is_overnight", lambda: False)
    read = broker.quotes

    async def fresh(symbols):
        return {s: q | {"quote_at": iso(utcnow())} for s, q in (await read(symbols)).items()}

    broker.quotes = fresh
    app = service_app(engine.config)
    readers, watcher = Readers(), engine.event_watcher
    monkeypatch.setattr(engine.llm, "answer", readers.answer)
    feed = Rtpr(None, "fake")
    feed.state = "live"
    engine._rtpr = feed
    engine.newsroom.feeds.append(feed)
    base = "/api/stocks/NVDA/event-watch"
    params = {"advisory_id": advisory["id"], "event_id": "c1"}

    def push(title, n, at=None):
        stamp = iso(at or utcnow() - timedelta(seconds=2))
        link = dict(symbol="NVDA", url=f"https://rtpr.io/a/{n}?sig=private", title=title, published_at=stamp)
        feed._recent = [link]
        feed.pushed({"NVDA"})

    async def poll():
        await watcher._poll(("rtpr_wire", "NVDA"), engine.store.event_watches())
        await asyncio.gather(*watcher._reading)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        assert (await c.post("/api/login", json={"password": "correct horse"})).is_success

        async def switch(value):
            return await c.put("/api/settings", json={"trading": {"standing_on_wire": value}})

        # The plan waits for a press release. Until the reader allows a headline alone, the
        # draft offers the headline beside the company's own 8-K, as before.
        terms = (await c.get(base + "/draft", params=params)).json()
        assert terms["spec"]["form"] == "RTPR+8-K" and not terms["headline_ready"]
        named = params | {"source": "rtpr_wire", "spec": {"form": "RTPR", "due": terms["spec"]["due"]}}
        named["spec"] |= {"names": ["NVIDIA"], "symbol": "FORGED"}
        engine.settings.update({"trading": {"standing_on_source": False}})
        assert (await switch(True)).status_code == 400  # it stands on the switch for any first-hand text
        engine.settings.update({"trading": {"standing_on_source": True}})
        assert (await c.post(base + "/checks", json=named)).status_code == 409
        assert (await switch("yes")).status_code == 400
        assert (await switch(True)).is_success
        terms = (await c.get(base + "/draft", params=params)).json()
        assert terms["source"] == "rtpr_wire" and terms["spec"]["form"] == "RTPR"
        assert terms["names"] == ["NVIDIA"] and terms["headline_ready"]
        for bad in ([], ["N"], ["NVIDIA", "nvidia"], ["x" * 61], "NVIDIA"):
            wrong = named | {"spec": named["spec"] | {"names": bad}}
            assert (await c.post(base + "/checks", json=wrong)).status_code == 400
        # Nothing to rehearse on: no titled release on file, and no sample of the reader's own.
        nothing = await c.post(base + "/checks", json=named)
        assert nothing.status_code == 502 and "无法演练" in nothing.text
        preview_only = "NVIDIA to Announce Export License Approval Timing on Friday"
        skipped = (await c.post(base + "/checks", json=named | {"sample": preview_only})).json()
        rehearsed = skipped["rehearsal"]
        assert rehearsed["outcome"] == "unknown" and "规则未放行" in rehearsed["abstained_why"]
        built = await c.post(base + "/checks", json=named | {"sample": "  " + HEADLINE.replace(" ", "  ")})
        assert built.is_success, built.text
        made = built.json()
        assert made["reference"]["sample"] == "typed" and made["reference"]["headline"] == HEADLINE
        assert made["rehearsal"]["outcome"] == "a" and "issuer" not in made
        order = terms["orders"]["a"]
        order["limit_price"] = round(order["limit_price"] * 0.98, 2)
        payload = named | {
            "checks_id": made["checks_id"],
            "orders": terms["orders"],
            "days": 3,
            "fresh_seconds": 180,
            "extended": True,
        }
        other_names = payload | {"spec": named["spec"] | {"names": ["Nvidia Corporation"]}}
        assert (await c.post(base + "/confirmation", json=other_names)).status_code == 409
        preview = await c.post(base + "/confirmation", json=payload)
        assert preview.is_success, preview.text
        shown = preview.json()
        assert shown["watch"]["spec"] == {
            "symbol": "NVDA",
            "form": "RTPR",
            "period": "",
            "due": terms["spec"]["due"],
            "names": ["NVIDIA"],
        }
        assert sum("标题" in line for line in shown["cautions"]) >= 4
        assert not engine.store.event_watches() and not broker.sent
        signed = await c.post(
            base + "/authorise", json={"confirmed": True, "confirmation": shown["confirmation"]}
        )
        assert signed.is_success, signed.text
        watch_id = signed.json()["watches"][0]["id"]
        start = iso(utcnow() - timedelta(seconds=45))
        engine.store.execute("UPDATE event_watches SET armed_at=? WHERE id=?", (start, watch_id))
        readers.tasks.clear()

        # What the rules leave unread never reaches a model, and the watch goes on waiting:
        # another company's release under this ticker, a preview, a solicitation, a headline
        # from before the signature or older than the window, and one too long to be whole.
        push("Partner Corp Wins Export License Approval for Shipments to Asia", 1)
        push("NVIDIA to Announce Export License Approval Timing on Friday", 2)
        push("NVIDIA INVESTOR ALERT: Class Action Lawsuit Filed Over Export License Approval", 3)
        push(HEADLINE, 4, utcnow() - timedelta(seconds=50))
        push(HEADLINE, 5, utcnow() - timedelta(seconds=event_watch.MAX_AGE + 5))
        push(HEADLINE + " " + "x" * 600, 6)
        await poll()
        assert not readers.tasks and not broker.sent
        assert engine.store.event_watch(watch_id)["status"] == "armed"

        if case == "switched-off":
            assert (await switch(False)).is_success
            assert engine.store.event_watch(watch_id)["status"] == "void"
            push(HEADLINE, 7)
            await poll()
            assert not readers.tasks and not broker.sent
            assert (await c.post(base + "/checks", json=named)).status_code == 409
            await watcher.close()
            return
        if case == "disconnected":
            feed.state = "down"
            push(HEADLINE, 7)
            await poll()
            await poll()
            assert not readers.tasks and not broker.sent
            assert engine.store.event_watch(watch_id)["status"] == "armed"

            def told():
                return [a for a in engine.store.alerts(limit=5) if "公告监测异常" in a["title"]]

            assert not told()  # most are over in seconds
            monkeypatch.setattr(event_watch.Outages, "LASTING", timedelta(0))
            await poll()
            await poll()
            assert len(told()) == 1  # one that lasts is said once
            await watcher.close()
            return
        if case == "disagree":
            readers.review = "unknown"
        if case == "reworded":
            readers.meanwhile = lambda: push("NVIDIA Denies Receiving Export License Approval So Far", 7)
        push(HEADLINE.replace(" ", "  "), 7)
        await poll()
        await poll()
        result = engine.store.event_watch(watch_id)
        assert "sig=" not in str(result) and "rtpr.io/a/" not in str(result)
        if case != "fires":
            assert not broker.sent and result["status"] == "void"
            await watcher.close()
            return
        assert result["status"] == "decided" and result["decided"] == "a"
        assert result["doc_id"].startswith("rtpr:") and not result["url"]
        assert result["fast"]["headline"] == result["review"]["headline"] == HEADLINE
        assert result["fast"]["sha256"] == result["review"]["sha256"]
        assert sorted(readers.tasks) == ["event_judge", "event_review"]
        assert [(r["side"], r["type"], r["qty"]) for r in broker.sent] == [("sell", "limit", "20")]
        # The same release again, or another that says as much, sends nothing more.
        push(HEADLINE, 7)
        push("NVIDIA Wins Second Export License Approval for Accelerators", 8)
        await poll()
        assert len(broker.sent) == 1
    await watcher.close()


def test_one_window_a_stock_for_a_new_disclosure_and_a_headline_together(engine):  # noqa: F811
    from advisor import store

    assert store.CURRENT_WATCHES == event_watch.CURRENT_SOURCES

    def record(event_id, source, spec_key, **more):
        return {
            "symbol": "NVDA",
            "advisory_id": 1,
            "event_id": event_id,
            "account_id": "acct",
            "paper": True,
            "source": source,
            "spec": SPEC,
            "spec_key": spec_key,
            "outcomes": [],
            "checks": CHECKS,
            "expires_at": iso(utcnow() + timedelta(days=3)),
            "sessions": "regular",
            "fresh_seconds": 120,
        } | more

    ticket = {"side": "buy", "type": "limit", "limit_price": 1.0, "shares": 1, "time_in_force": "day"}
    order = {"a": {"ticket": ticket, "condition": "…"}}
    headline = record("c1", "rtpr_wire", '{"form": "RTPR", "symbol": "NVDA"}')
    filing = record("c2", "sec_event", '{"cik": 1045810}')
    first = engine.store.add_event_watch(headline, order)
    # One announcement may reach both channels: a watch on either stands in the other's way.
    assert [row["watch_id"] for row in engine.store.watch_conflicts(filing)] == [first]
    with pytest.raises(ValueError):
        engine.store.add_event_watch(filing, order)
    for elsewhere in ({"symbol": "AAPL"}, {"account_id": "other"}, {"paper": False}):
        assert not engine.store.watch_conflicts(filing | elsewhere)
    assert not engine.store.watch_conflicts(record("c2", "sec_filing", "10-Q of the quarter"))
    second = engine.store.add_event_watch(filing, order, replace=engine.store.watch_conflicts(filing))
    assert engine.store.event_watch(first)["status"] == "revoked"
    again = engine.store.watch_conflicts(headline | {"event_id": "c3"})
    assert [row["watch_id"] for row in again] == [second]
