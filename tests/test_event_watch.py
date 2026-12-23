"""The live entry point accepts a new, timely SEC primary filing only; all models are test doubles."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from advisor import event_watch as event
from advisor import prompts
from advisor.event_watch import EventReview, EventWatcher
from advisor.jev import Asked, Choice
from advisor.sources import Http, SourceError
from advisor.sources.sec import Sec

NOW = datetime(2026, 12, 9, 20, 2, tzinfo=UTC)
ARM = dict(
    id=7,
    symbol="NVDA",
    cik=1045810,
    period="2026-10-25",
    filing_due="2026-12-09",
    armed_at="2026-12-09T19:58:00Z",
    starts_at="2026-12-09T19:59:00Z",
    expires_at="2026-12-09T20:04:00Z",
)
ROW = dict(
    accessionNumber="0001045810-26-000100",
    acceptanceDateTime="2026-12-09T20:01:59Z",
    form="10-Q",
    filingDate="2026-12-09",
    reportDate="2026-10-25",
    primaryDocument="report.htm",
    items="",
)
QUOTES = {
    "controls": "We identified no material weaknesses in internal control this quarter.",
    "restatement": "No financial restatement was required this quarter.",
    "investigation": "We are aware of no new government investigations in the current reporting period.",
}
ADVERSE = "We must restate the financial statements issued for this quarter."


def primary(quotes):
    return (
        """<html><body><ix:header><ix:hidden>
<ix:nonNumeric name="dei:DocumentType">10-Q</ix:nonNumeric>
<ix:nonNumeric name="dei:EntityCentralIndexKey">0001045810</ix:nonNumeric>
<ix:nonNumeric name="dei:DocumentPeriodEndDate">October 25, 2026</ix:nonNumeric>
</ix:hidden></ix:header><h2>Item 1. Financial Statements</h2><p>"""
        + quotes["restatement"]
        + "</p><h2>Item 4. Controls and Procedures</h2><p>"
        + quotes["controls"]
        + "</p><h2>Item 1. Legal Proceedings</h2><p>"
        + quotes["investigation"]
        + "</p><h2>Signatures</h2></body></html>"
    ).encode()


SPEC = {"cik": 1045810, "form": "10-Q", "period": ARM.pop("period"), "due": ARM.pop("filing_due")}
ARM.pop("cik")
CHECKS = {
    "items": [
        {"id": t, "ask": "Does the filing newly confirm " + t + "?", "where": [cue], "absent": "no"}
        for t, cue in (
            ("controls", "material weakness"),
            ("restatement", "restat"),
            ("investigation", "government investigation"),
        )
    ],
    "table": [{"when": {"controls": "no", "restatement": "no", "investigation": "no"}, "outcome": "a"}]
    + [{"when": {t: "yes"}, "outcome": "b"} for t in ("controls", "restatement", "investigation")],
    "else": "unknown",
}
ARM.update(
    source="sec_filing",
    spec=SPEC,
    checks=CHECKS,
    what="Quarterly filing",
    question="New issue in timely filing?",
    outcomes=[
        {
            "key": "a",
            "label": "clean",
            "criteria": "Timely filing with no disclosed new restatement, weakness or government inquiry.",
        },
        {
            "key": "b",
            "label": "adverse",
            "criteria": "New confirmed restatement or material weakness or investigation.",
        },
    ],
)
BUYBACK = "The board increased our share repurchase authorization by ten billion dollars this quarter."
BUY_EVENT = {
    "what": "Share repurchases",
    "question": "Did the board expand the authorization?",
    "outcomes": [
        {"key": "a", "label": "Increased", "criteria": "Announces increase to repurchase authorization."},
        {"key": "b", "label": "No increase", "criteria": "No increase disclosed."},
    ],
}
BUY_CHECKS = {
    "items": [
        {
            "id": "buyback",
            "ask": "Does the filing announce an increase to buyback authorization?",
            "where": ["repurchase authorization"],
            "absent": "no",
        }
    ],
    "table": [{"when": {"buyback": "yes"}, "outcome": "a"}, {"when": {"buyback": "no"}, "outcome": "b"}],
    "else": "unknown",
}


# What the independent reader is told of a text its source has proved, as ``EventWatcher._model`` tells it.
SOURCE = {
    "source": "sec_filing",
    "spec": SPEC,
    "filed_on": ROW["filingDate"],
    "published_at": ROW["acceptanceDateTime"],
    "doc_id": ROW["accessionNumber"],
    "identity_checked": True,
}


def reading(outcome, quotes, **states):
    """A review as the model writes it: every signed outcome read, the one named proved by ``quotes``."""
    states = {"a": "no", "b": "no"} | ({} if outcome == "unknown" else {outcome: "yes"}) | states
    return EventReview(
        readings=[{"key": key, "quotes": quotes, "established": state} for key, state in states.items()],
        quotes=quotes,
        outcome=outcome,
    )


class Models:
    provider, model, model_id = "typesafe", "jev-latest", "typesafe/jev-latest"

    def __init__(self, quotes):
        self.quotes = quotes
        self.release = asyncio.Event()
        self.calls = []
        self.mode_name = "on"
        self.uncertain = False

    def mode(self, name):
        return self.mode_name

    def record(self, *args, **kwargs):
        pass

    async def ask(self, name, data, questions):
        self.calls.append(name)
        await self.release.wait()
        assert name == "event_source" and "holdings" not in data
        answers = {}
        for k in questions:
            text = " ".join(data["passages"][i] for i in data["items"][k])
            positive = (k == "restatement" and ADVERSE in text) or (k == "buyback" and BUYBACK in text)
            answers[k] = Choice("yes" if positive else "no", 0.3 if self.uncertain else 0.99, 0.99, {})
        return Asked(answers, 2)

    async def answer(self, schema, *, task, research, user):
        self.calls.append(task)
        assert "Signatures" in user and not research
        if schema is event.CriteriaDraft:
            return schema(
                items=CHECKS["items"],
                table=[
                    {
                        "conditions": [{"id": k, "answer": v} for k, v in r["when"].items()],
                        "outcome": r["outcome"],
                    }
                    for r in CHECKS["table"]
                ],
            ), SimpleNamespace(model="compiler", tokens=123)
        assert schema is EventReview
        self.reviewed = json.loads(user)
        if self.quotes.get("restatement") == ADVERSE:
            return reading("b", [ADVERSE]), SimpleNamespace(model="reader")
        return reading("a", list(self.quotes.values())), SimpleNamespace(model="reader")


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("clean", "a"),
        ("restatement", "b"),
        ("late", "unknown"),
        ("companion", "unknown"),
        ("silent", "a"),
        ("shadow", "unknown"),
    ],
)
async def test_live_watcher_receipts_and_one_second_gate(monkeypatch, scenario, expected):
    monkeypatch.setattr(event, "utcnow", lambda: NOW)
    elapsed = [1.0]
    monkeypatch.setattr(event, "monotonic", lambda: elapsed[0])
    quotes = QUOTES.copy()
    if scenario == "restatement":
        quotes["restatement"] = ADVERSE
    if scenario == "silent":
        quotes["investigation"] = "Litigation and investigations are inherently unpredictable."
    raw = primary(quotes)
    models = Models(quotes)
    if scenario == "shadow":
        models.mode_name = "shadow"
    rows = [ROW | dict(accessionNumber="0001045810-26-000090", filingDate="2026-12-08")]

    class Source:
        reads = 0

        async def event_rows(self, cik):
            assert cik == "0001045810"
            self.reads += 1
            return rows.copy()

        async def primary_document(self, cik, row):
            return raw

    sec = Source()
    results = {}
    reviewed = asyncio.Event()

    async def emit(arm, phase, result):
        assert phase not in results
        results[phase] = result
        if phase == "review":
            reviewed.set()

    arms = []
    w = EventWatcher(sec, models, models, armed=lambda: arms, on_result=emit)
    try:
        await w.tick()
        assert not sec.reads
        arms.append(ARM)
        await w.tick()
        await asyncio.gather(*w._polls.values())
        assert sec.reads == 1 and not results
        rows.append(ROW | ({"filingDate": "2026-12-10"} if scenario == "late" else {}))
        if scenario == "companion":
            rows.append(ROW | dict(form="8-K", accessionNumber="0001045810-26-000101"))
        await w.tick()
        assert sec.reads == 1
        elapsed[0] += 1
        await w.tick()
        await asyncio.wait_for(reviewed.wait(), 3)
        if scenario not in ("companion", "late"):
            assert "fast" not in results
        models.release.set()
        await asyncio.gather(*w._reading)
        assert results["fast"]["outcome"] == expected
        assert results["review"]["outcome"] == ("a" if scenario == "shadow" else expected)
        if scenario not in ("companion", "late"):
            # The reader was given the proved text with what the rules know of it, and nothing else decides.
            told = models.reviewed["source"]
            assert told["identity_checked"] is True and told["filed_by_due"] is True
            assert told["spec"] == SPEC and told["filed_on"] == ROW["filingDate"]
            assert models.reviewed["event"]["checks"]["table"] == CHECKS["table"]
        receipt = results["fast"]
        assert receipt["spec"] == SPEC
        assert receipt["published_at"] == ROW["acceptanceDateTime"] and receipt["source"] == "sec_filing"
        assert receipt["url"].endswith("/000104581026000100/report.htm")
        if scenario in ("companion", "late"):
            assert not models.calls
        else:
            assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
        if expected == "b":
            assert any(
                e["id"] == "restatement" and e["answer"] == "yes" and ADVERSE in e["quote"]
                for e in receipt["evidence"]
            )
        elapsed[0] += 1
        await w.tick()
        await asyncio.gather(*w._polls.values())
        assert len(results) == 2 and sec.reads == 3
    finally:
        models.release.set()
        await w.close()


@pytest.mark.parametrize("bad", ["a truncated filing", "wrong issuer", "missing controls"])
def test_source_must_prove_identity_and_coverage(bad):
    raw = primary(QUOTES)
    raw = {
        "a truncated filing": raw[:-7],
        "wrong issuer": raw.replace(b"0001045810", b"0001000000"),
        "missing controls": raw.replace(b"Item 4.", b"Part One."),
        "exhibit": raw.replace(b"this quarter.", b"this quarter; see exhibit 99."),
    }[bad]
    with pytest.raises(ValueError):
        event.document(raw, SPEC)


async def test_review_rejects_forged_quotes_and_hypotheticals():
    models = Models(QUOTES | {"restatement": ADVERSE})
    w = EventWatcher(None, None, models, armed=lambda: [], on_result=None)
    full = event.document(primary(QUOTES), SPEC)
    result, evidence, reason = await w._review(event.ballot(ARM), SOURCE, full)
    assert result == "unknown" and evidence == [] and "no verifiable" in reason
    assert models.calls == ["event_review"]


SIGNED = event.ballot(ARM) | {"checks": CHECKS}
RESTATED = event.document(primary(QUOTES | {"restatement": ADVERSE}), SPEC)


def test_the_reviewer_is_given_what_was_signed_and_what_the_rules_know():
    asked = json.loads(event.review_request(SIGNED, SOURCE, RESTATED))
    assert list(asked) == ["event", "source", "document"] and asked["document"] == RESTATED
    assert asked["event"] == event.ballot(ARM) | {"checks": CHECKS}
    assert asked["source"] == SOURCE | {"filed_by_due": True}
    # Timeliness is the rule's comparison of two dates, and nothing where either is missing.
    late = json.loads(event.review_request(SIGNED, SOURCE | {"filed_on": "2026-12-10"}, RESTATED))
    assert late["source"]["filed_by_due"] is False
    for partial in ({"spec": SPEC}, {"filed_on": ROW["filingDate"]}, SOURCE | {"spec": SPEC | {"due": None}}):
        told = json.loads(event.review_request(SIGNED, partial, RESTATED))["source"]
        assert told["filed_by_due"] is None
    # Nothing here vouches for a text: only the caller that had it from its source does.
    assert (
        "identity_checked" not in json.loads(event.review_request(SIGNED, {"spec": SPEC}, RESTATED))["source"]
    )
    # The prompt and the schema name the fields of this material and of the answer as they are.
    prompt = prompts.SYSTEM["event_review"].text
    for name in ("identity_checked", "filed_by_due", "not_in_preceding_report", "checks.beyond", "readings"):
        assert name in prompt
    assert list(EventReview.model_json_schema()["properties"]) == ["readings", "quotes", "outcome"]


def test_the_reviewer_of_a_new_disclosure_is_given_the_new_sentences_not_fingerprints():
    subpoena, unchanged = (
        "We received a subpoena from the SEC.",
        "The regulator opened an investigation last quarter.",
    )
    item = {"id": "buyback", "ask": "Is there a new subpoena?", "where": ["investigation", "subpoena"]}
    criteria = BUY_CHECKS | {"items": [item | {"absent": "unknown", "new_only": True}]}
    old = "Section on matters. " + unchanged + " No later developments."
    signed = BUY_EVENT | {"checks": event.with_baseline(criteria, {"doc_id": "0001045810-26-000075"}, old)}
    for full, fresh in ((old, []), (old.replace(unchanged, unchanged + " " + subpoena), [subpoena])):
        checks = json.loads(event.review_request(signed, SOURCE, full))["event"]["checks"]
        assert checks["items"] == [criteria["items"][0] | {"not_in_preceding_report": fresh}]
        assert "baseline" not in checks and checks["preceding_report"] == "0001045810-26-000075"
        assert checks["table"] == criteria["table"]
    with pytest.raises(ValueError, match="baseline"):  # an unsigned baseline is still refused
        event.review_request(BUY_EVENT | {"checks": criteria}, SOURCE, old)


OTHER = "We identified no material weaknesses in internal control this quarter."


@pytest.mark.parametrize(
    "answer,expected,why",
    [
        # The text says outright that the quarter must be restated, and the reader's readings say so.
        (reading("b", [ADVERSE]), "b", ""),
        (EventReview(outcome="b", quotes=[ADVERSE]), "unknown", "each signed outcome once"),
        (EventReview(readings=[], outcome="a", quotes=[OTHER]), "unknown", "each signed outcome once"),
        (
            reading("b", [ADVERSE]).model_copy(update={"quotes": [OTHER]}),
            "unknown",
            "no verifiable",
        ),
        # The reader's own unknown is the reader's: the sentence it copied names nothing by rule.
        (reading("unknown", [ADVERSE], b="unknown"), "unknown", "names no signed outcome (a=no, b=unknown"),
        (
            EventReview(outcome="unknown", quotes=[ADVERSE]),
            "unknown",
            "names no signed outcome (no readings)",
        ),
        (reading("unknown", [ADVERSE], b="yes"), "unknown", "names no signed outcome (a=no, b=yes"),
        # Readings that contradict the outcome named, or one another.
        (reading("b", [ADVERSE], a="yes"), "unknown", "do not single out"),
        (reading("b", [ADVERSE], b="unknown"), "unknown", "do not single out"),
        (reading("b", [ADVERSE], b="no"), "unknown", "do not single out"),
        (
            EventReview(
                readings=[{"key": "b", "quotes": [ADVERSE], "established": "yes"}],
                quotes=[ADVERSE],
                outcome="b",
            ),
            "unknown",
            "each signed outcome once",
        ),
        (
            EventReview(
                readings=[
                    {"key": k, "quotes": [ADVERSE], "established": s}
                    for k, s in (("a", "no"), ("b", "yes"), ("b", "yes"))
                ],
                quotes=[ADVERSE],
                outcome="b",
            ),
            "unknown",
            "each signed outcome once",
        ),
        (
            EventReview(
                readings=[
                    {"key": k, "quotes": [ADVERSE], "established": s}
                    for k, s in (("a", "no"), ("b", "yes"), ("c", "no"))
                ],
                quotes=[ADVERSE],
                outcome="b",
            ),
            "unknown",
            "each signed outcome once",
        ),
        # A yes rests on sentences of the text, word for word: in its reading and in the proof.
        (
            EventReview(
                readings=[
                    {"key": "a", "quotes": [], "established": "no"},
                    {"key": "b", "quotes": [ADVERSE.replace("must", "will")], "established": "yes"},
                ],
                quotes=[ADVERSE],
                outcome="b",
            ),
            "unknown",
            "no verifiable",
        ),
        (
            EventReview(
                readings=[
                    {"key": "a", "quotes": [], "established": "no"},
                    {"key": "b", "quotes": [], "established": "yes"},
                ],
                quotes=[ADVERSE],
                outcome="b",
            ),
            "unknown",
            "no verifiable",
        ),
        (reading("b", [ADVERSE[:-1]]), "unknown", "no verifiable"),
        (reading("b", []), "unknown", "no verifiable"),
        (reading("b", [ADVERSE, "Restatement is required."]), "unknown", "no verifiable"),
        # A true sentence of the text does not prove an outcome the reader did not read as proved.
        (reading("a", [OTHER], a="unknown"), "unknown", "do not single out"),
    ],
)
def test_review_stands_only_on_consistent_readings_and_verbatim_sentences(answer, expected, why):
    outcome, evidence, reason = event.review_finding(answer, SIGNED, RESTATED)
    assert outcome == expected and why in reason
    assert evidence == ([{"outcome": "b", "quote": ADVERSE}] if expected == "b" else [])
    assert bool(reason) == (expected == "unknown")


@pytest.mark.parametrize(
    "source",
    [
        {k: v for k, v in SOURCE.items() if k != "identity_checked"},
        SOURCE | {"identity_checked": "yes"},
        SOURCE | {"filed_on": "2026-12-10"},
        SOURCE | {"filed_on": None},
        SOURCE | {"spec": SPEC | {"due": None}},
        {"spec": SPEC},
    ],
)
async def test_review_names_nothing_for_a_text_unproved_or_filed_late(source):
    models = Models(QUOTES | {"restatement": ADVERSE})
    w = EventWatcher(None, None, models, armed=lambda: [], on_result=None)
    assert await w._review(SIGNED, source, RESTATED) == (
        "unknown",
        [],
        "Source identity or timely filing is not established",
    )
    assert not models.calls  # the rules said so; the reader was not asked
    assert (await w._review(SIGNED, SOURCE, RESTATED))[0] == "b" and models.calls == ["event_review"]


async def test_edgar_submissions_and_primary_provenance(store):
    requests = []

    def reply(r):
        requests.append(r)
        if r.url.host == "data.sec.gov":
            return httpx.Response(
                200, json={"cik": 1045810, "filings": {"recent": {k: [v] for k, v in ROW.items()}}}
            )
        return httpx.Response(302, headers={"Location": "https://elsewhere.invalid"})

    http = Http("test", transport=httpx.MockTransport(reply))
    try:
        sec = Sec(http, store, "test")
        rows = await sec.event_rows("1045810")
        assert rows == [ROW]
        with pytest.raises(SourceError):
            await sec.primary_document("1045810", rows[0])
        assert len(requests) == 2 and all(r.url.host.endswith(".sec.gov") for r in requests)
        with pytest.raises(ValueError, match="issuer mismatch"):
            await sec.event_rows("1045811")
        with pytest.raises(ValueError):
            Sec.primary_url("1045810", ROW["accessionNumber"], "../bad.htm")
    finally:
        await http.close()


async def test_events_before_fresh_signature_stale_and_nonoriginal_forms_never_read(monkeypatch):
    monkeypatch.setattr(event, "utcnow", lambda: NOW)
    rows = []

    class SecRows:
        async def event_rows(self, _):
            return list(rows)

        async def primary_document(self, *_):
            pytest.fail("must not request noneligible filing")

    async def emit(*_):
        pytest.fail("no outcome for a historical report or other form")

    watcher = EventWatcher(SecRows(), None, None, armed=lambda: [ARM], on_result=emit)
    await watcher._poll(("sec_filing", "0001045810"), [ARM])
    rows.extend(
        [
            ROW | {"form": "NT 10-Q"},
            ROW | {"form": "10-Q/A"},
            ROW | {"reportDate": "2026-07-26"},
            ROW | {"acceptanceDateTime": "2026-12-09T19:58:00Z"},
            ROW | {"acceptanceDateTime": "2026-12-09T20:00:29Z"},
            ROW | {"acceptanceDateTime": "2026-12-09T20:03:01Z"},
        ]
    )
    await watcher._poll(("sec_filing", "0001045810"), [ARM])
    assert not watcher._reading and not watcher._seen
    assert watcher.sources["sec_filing"].group_key({"spec": SPEC | {"due": ""}}) is None
    assert not event.eligible(ARM | {"starts_at": "2026-12-09T20:03:00Z"}, NOW)
    await watcher.close()


async def test_event_rate_limit_applies_retry_after_to_conventional_sec_reads(store, monkeypatch):
    from advisor.sources import sec as source

    now = [10.0]
    monkeypatch.setattr(source, "monotonic", lambda: now[0])

    async def advance(delay):
        now[0] += delay

    monkeypatch.setattr(source, "sleep", advance)
    starts = []

    def reply(request):
        starts.append(now[0])
        if len(starts) == 1:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(200, json={})

    http = Http("test", transport=httpx.MockTransport(reply))
    try:
        sec = Sec(http, store, "test")
        with pytest.raises(SourceError) as error:
            await sec.event_rows("1045810")
        assert error.value.status == 429
        assert await sec.facts("0001045810") == {}
        assert starts == [10.0, 130.0]
    finally:
        await http.close()


async def test_failed_callback_does_not_cancel_independent_receipt(monkeypatch):
    monkeypatch.setattr(event, "utcnow", lambda: NOW)
    calls = []
    models = Models(QUOTES)

    async def callback(arm, phase, data):
        calls.append(phase)
        if phase == "review":
            models.release.set()
            raise RuntimeError("failure after receipt was persisted")

    class Source:
        async def primary_document(self, cik, row):
            return primary(QUOTES)

    w = EventWatcher(Source(), models, models, armed=lambda: [ARM], on_result=callback)
    receipt, err = next(w.sources["sec_filing"].documents(ARM, [ROW]))
    await w._observe(ARM, receipt, err)
    assert calls == ["review", "fast"]
    await w.close()


@pytest.mark.parametrize("case", ["same", "different", "unavailable", "incomplete", "bad_url", "review_done"])
async def test_restart_resumes_review_only_from_original_bytes(case):
    body = primary(QUOTES)
    if case == "incomplete":
        body = body[:-7]
    digest = hashlib.sha256(body).hexdigest()
    original = Sec.primary_url(str(SPEC["cik"]), ROW["accessionNumber"], ROW["primaryDocument"])
    if case == "bad_url":
        original = original.replace("www.sec.gov", "other.example")
    fast = dict(
        doc_id=ROW["accessionNumber"],
        source="sec_filing",
        spec=SPEC,
        published_at=ROW["acceptanceDateTime"],
        filed_on=ROW["filingDate"],
        url=original,
        sha256=digest,
        outcome="a",
        evidence=[{"quote": "untrusted"}],
        detected_at=ROW["acceptanceDateTime"],
    )
    arm = ARM | {
        "fast": fast,
        "review": ({"outcome": "clean"} if case == "review_done" else None),
        "expires_at": "2020-01-01T00:00:00Z",
        "sha256": digest,
    }

    class Source:
        def __init__(self):
            self.calls = []

        async def primary_document(self, cik, row):
            self.calls.append(row)
            assert row == {
                "primaryDocument": ROW["primaryDocument"],
                "accessionNumber": ROW["accessionNumber"],
            }
            if case == "unavailable":
                raise SourceError("sec", "fetch failed")
            return body + (b"changed" if case == "different" else b"")

    receipts = []

    async def callback(_arm, phase, data):
        receipts.append((phase, data))

    models = Models(QUOTES)
    watcher = EventWatcher(Source(), None, models, armed=lambda: [], on_result=callback)
    await watcher.resume_review(arm)
    if case == "review_done":
        assert not receipts and not watcher.sources["sec_filing"].sec.calls
        return
    assert len(receipts) == 1
    phase, saved = receipts[0]
    assert phase == "review" and (saved["outcome"] == "a") == (case == "same")
    assert saved["expected_sha256"] == digest and saved["evidence"] != fast["evidence"]
    assert len(watcher.sources["sec_filing"].sec.calls) == (0 if case == "bad_url" else 1)
    assert models.calls == (["event_review"] if case == "same" else [])
    if case == "different":
        assert not saved["sha256"] and saved["observed_sha256"] != digest
    await watcher.close()


async def test_buyback_unrelated_to_financial_red_flags_uses_same_source_and_table():
    models = Models(QUOTES)
    models.release.set()
    w = EventWatcher(None, models, None, armed=lambda: [], on_result=None)
    own = ARM | BUY_EVENT | {"checks": BUY_CHECKS}
    receipt = {"doc_id": ROW["accessionNumber"]}
    for sentence, expected in ((BUYBACK, "a"), ("We will publish our report.", "b")):
        full = event.document(primary(QUOTES | {"restatement": sentence}), SPEC)
        result, evidence, _ = await w._fast(own, event.ballot(own), receipt, full)
        assert result == expected and len(evidence) == 1
        assert evidence[0]["by"] == ("jev" if expected == "a" else "rule")
    models.uncertain = True
    full = event.document(primary(QUOTES | {"restatement": BUYBACK}), SPEC)
    assert (await w._fast(own, event.ballot(own), receipt, full))[0] == "unknown"
    await w.close()


async def test_criteria_compilation_reads_previous_same_type_and_rehearses():
    old = ROW | {"reportDate": "2026-07-26", "accessionNumber": "0001045810-26-000075"}

    class Source:
        async def event_rows(self, cik):
            return [ROW, old, old | {"form": "8-K", "reportDate": "2026-10-24"}]

        async def primary_document(self, cik, row):
            assert row["accessionNumber"] == old["accessionNumber"]
            return primary(QUOTES).replace(b"October 25, 2026", b"July 26, 2026")

    models = Models(QUOTES)
    models.release.set()
    w = EventWatcher(Source(), models, models, armed=lambda: [], on_result=None)
    compiled = await w.compile("sec_filing", SPEC, ARM)
    assert (
        compiled["rehearsal"]["outcome"] == "a" and compiled["reference"]["doc_id"] == old["accessionNumber"]
    )
    assert compiled["rehearsal"]["in_sample"] and compiled["rehearsal"]["baseline_doc_id"] is None
    assert compiled["checks"] == CHECKS | {"beyond": []} and compiled["compiler_usage"][0]["tokens"] == 123
    models.uncertain = True
    retry = await w.compile("sec_filing", SPEC, ARM)
    assert retry["rehearsal"]["outcome"] == "unknown" and len(retry["compiler_usage"]) == 2
    with pytest.raises(ValueError, match="Conflicting"):
        event.validated_checks(
            CHECKS | {"table": CHECKS["table"] + [{"when": {"restatement": "yes"}, "outcome": "a"}]},
            {"a", "b"},
        )
    await w.close()


def test_annual_document_requires_annual_period_form_and_item_sections():
    spec = SPEC | {"form": "10-K"}
    raw = (
        primary(QUOTES)
        .replace(b"10-Q", b"10-K")
        .replace(b"Item 1. Financial", b"Item 8. Financial")
        .replace(b"Item 4. Controls", b"Item 9A. Controls")
        .replace(b"Item 1. Legal", b"Item 3. Legal")
    )
    assert "Signatures" in event.document(raw, spec)
    with pytest.raises(ValueError):
        event.document(raw, SPEC)


@pytest.mark.parametrize(
    "form,items,allowed",
    [
        ("8-K", "2.02,7.01,9.01", True),
        ("8-K", "9.01", True),
        ("8-K", "2.02,4.02,9.01", False),
        ("8-K", "4.01", False),
        ("8-K", "", False),
        ("8-K/A", "2.02", False),
        ("10-Q/A", "", False),
        ("NT 10-Q", "", False),
        ("10-Q", "", False),
    ],
)
def test_companion_gate_depends_on_official_items_not_headline(form, items, allowed):
    companion = ROW | {"form": form, "items": items, "accessionNumber": "0001045810-26-000099"}
    src = event.SecFilingSource(None)
    _, reason = next(src.documents(ARM, [ROW, companion]))
    gate = src.companion_gate(ROW, [ROW, companion])
    assert bool(reason) != allowed and gate["eligible"] == allowed
    if not allowed and items:
        assert all(code in reason for code in items.split(",")) if form == "8-K" else form in reason


async def test_nonfiling_remains_a_plan_outcome_but_no_document_can_select_it():
    missing = {"key": "c", "label": "仍未提交", "criteria": "仍未提交"}
    beyond = [{"outcome": "c", "why": "文件只有在提交之后才会出现，不能据此判定截至期限仍未提交。"}]
    signed = ARM | {
        "question": "10-Q有没有提交？提交了是否披露了新问题？",
        "outcomes": ARM["outcomes"] + [missing],
    }

    class Source:
        async def event_rows(self, cik):
            return [ROW | {"reportDate": "2026-07-26"}]

        async def primary_document(self, cik, row):
            return primary(QUOTES).replace(b"October 25, 2026", b"July 26, 2026")

    class Reviewer(Models):
        async def answer(self, schema, **kwargs):
            if schema is EventReview:
                # A genuine verbatim passage is not grounds to emit an impossible branch.
                return reading("c", [ADVERSE]), SimpleNamespace(model="reader")
            draft, cost = await super().answer(schema, **kwargs)
            return draft.model_copy(update={"beyond": [event.BeyondSource(**beyond[0])]}), cost

    models = Reviewer(QUOTES)
    models.release.set()
    w = EventWatcher(Source(), models, models, armed=lambda: [], on_result=None)
    compiled = await w.compile("sec_filing", SPEC, signed)
    checks = compiled["checks"]
    assert checks["beyond"] == beyond and compiled["rehearsal"]["outcome"] == "a"
    full = event.document(primary(QUOTES | {"restatement": ADVERSE}), SPEC)
    arm = signed | {"checks": checks}
    assert (await w._fast(arm, event.ballot(arm), {"doc_id": "example"}, full))[0] == "b"
    said = await w._review(event.ballot(arm) | {"checks": checks}, SOURCE, full)
    assert said[0] == "unknown" and "cannot decide" in said[2]
    with pytest.raises(ValueError, match="row"):
        event.validated_checks(
            checks | {"table": checks["table"] + [{"when": {"restatement": "yes"}, "outcome": "c"}]},
            {"a", "b", "c"},
        )
    with pytest.raises(ValueError, match="At least one"):
        event.validated_checks(
            checks | {"beyond": [beyond[0] | {"outcome": k} for k in "abc"]}, {"a", "b", "c"}
        )
    with pytest.raises(ValueError, match="cannot be reached"):
        event.validated_checks(checks | {"beyond": []}, {"a", "b", "c"})
    await w.close()


async def test_new_disclosure_is_compared_with_the_signed_preceding_report():
    subpoena = "We received a subpoena from the SEC."
    unchanged = "The regulator opened an investigation last quarter."
    article = "Section on matters. " + unchanged + " No later developments."
    criteria = BUY_CHECKS | {
        "items": [
            {
                "id": "buyback",
                "ask": "Is there a new subpoena?",
                "where": ["investigation", "subpoena"],
                "absent": "unknown",
                "new_only": True,
            }
        ]
    }
    keys = {"doc_id": "0001045810-26-000075"}
    signed = event.with_baseline(criteria, keys, article)
    src = {"doc_id": "different"}
    state = []

    class Jev:
        provider, model, model_id = "typesafe", "jev-latest", "typesafe/jev-latest"

        def mode(self, name):
            return "on"

        async def ask(self, name, data, questions):
            state.append(data)
            assert data["changed_sentences"]["buyback"] == [subpoena]
            assert unchanged in data["passages"][0]
            return Asked({"buyback": Choice("yes", 0.99, 0.99, {})}, 1)

    watcher = EventWatcher(None, Jev(), None, armed=lambda: [], on_result=None)
    outcome, evidence, _, _ = await watcher._assess(BUY_EVENT, signed, src, article.lower())
    assert outcome == "b" and not state and evidence[0]["by"] == "baseline"
    assert evidence[0]["baseline_doc_id"] == keys["doc_id"] and not evidence[0]["quote"]
    outcome, evidence, _, _ = await watcher._assess(
        BUY_EVENT, signed, src, article.replace(unchanged, unchanged + " " + subpoena)
    )
    assert (
        outcome == "a" and evidence[0]["by"] == "jev" and subpoena in evidence[0]["quote"] and len(state) == 1
    )
    outcome, evidence, _, _ = await watcher._assess(BUY_EVENT, signed, src, "Nothing on the selected issue.")
    assert outcome == "unknown" and evidence[0]["by"] == "rule" and len(state) == 1
    # Preserve numbers; a missing signed baseline fails closed.
    assert event.fingerprint("A fine of $100.") != event.fingerprint("A fine of $200.")
    with pytest.raises(ValueError, match="baseline"):
        event.validated_checks(criteria, {"a", "b"})
    over = event.with_baseline(criteria, keys, "\n".join([unchanged] * (event.BASELINE_LIMIT + 1)))
    assert over["items"][0]["new_only"] is False and "baseline" not in over
    await watcher.close()


async def test_rehearsal_baseline_precedes_held_out_report_and_live_baseline_is_latest():
    reports = [
        ROW | {"reportDate": "2026-07-26", "accessionNumber": "0001045810-26-000075"},
        ROW | {"reportDate": "2026-04-26", "accessionNumber": "0001045810-26-000048"},
    ]
    last_date = "July 26, 2026"

    class Source:
        async def event_rows(self, cik):
            return reports

        async def primary_document(self, cik, row):
            day = last_date if row["accessionNumber"] == reports[0]["accessionNumber"] else "April 26, 2026"
            return primary(QUOTES).replace(b"October 25, 2026", day.encode())

    class Judge(Models):
        async def answer(self, schema, **kwargs):
            ref = json.loads(kwargs["user"])["reference"]
            assert ref["doc_id"] == reports[1]["accessionNumber"] and ref["spec"]["period"] == "2026-04-26"
            d, c = await super().answer(schema, **kwargs)
            return d.model_copy(
                update={"items": [i.model_copy(update={"new_only": True}) for i in d.items]}
            ), c

    model = Judge(QUOTES)
    model.release.set()
    w = EventWatcher(Source(), model, model, armed=lambda: [], on_result=None)
    done = await w.compile("sec_filing", SPEC, ARM)
    assert done["rehearsal"]["in_sample"] is False
    assert done["rehearsal"]["baseline_doc_id"] == reports[1]["accessionNumber"]
    assert done["checks"]["baseline"]["doc_id"] == reports[0]["accessionNumber"]
    assert done["rehearsal"]["outcome"] == "a"
    assert {i["by"] for i in done["rehearsal"]["per_item"]} == {"baseline"}
    await w.close()


@pytest.mark.parametrize("case", ["agree", "timeout", "error", "changed", "claimed", "unread", "closed"])
async def test_a_report_signed_to_wait_is_heard_of_only_once_both_readings_are_in(monkeypatch, case):
    monkeypatch.setattr(event, "utcnow", lambda: NOW)
    if case == "timeout":
        monkeypatch.setattr(event, "MODEL_SECONDS", 0.05)
    heard, marks, reads = [], [], []
    held = asyncio.Event()

    class Slow(Models):
        async def answer(self, schema, **asked):
            if case == "error":
                raise RuntimeError("no answer")
            await held.wait()
            return await super().answer(schema, **asked)

    class Source:
        async def primary_document(self, cik, row):
            reads.append(row)
            if case == "unread":
                raise SourceError("sec", "fetch failed")
            return primary(QUOTES) + (b" " if case == "changed" and len(reads) > 1 else b"")

    async def callback(arm, phase, data):
        heard.append((phase, data["outcome"], data["reason"]))

    models = Slow(QUOTES)
    models.release.set()  # the quick reading is done long before the review
    watcher = EventWatcher(
        Source(),
        models,
        models,
        armed=lambda: [],
        on_result=callback,
        begin=lambda arm, receipt: marks.append("begin") or case != "claimed",
        finish=lambda arm, receipt: marks.append("finish"),
    )
    arm = ARM | {"wait_review": True}
    receipt, error = next(watcher.sources["sec_filing"].documents(arm, [ROW]))
    job = watcher._spawn(watcher._observe(arm, receipt, error))
    await asyncio.sleep(0.02)
    if case in ("agree", "changed", "timeout", "closed"):
        assert "event_source" in models.calls and not heard  # the quick finding is kept back
    if case == "closed":
        await watcher.close()  # shutting down settles nothing: the start-up finds the open attempt
        assert not heard and marks == ["begin"]
        return
    if case != "timeout":
        held.set()
    await job
    if case == "claimed":
        assert not heard and not reads and marks == ["begin"]
        return
    assert [phase for phase, *_ in heard] == ["review", "fast"] and marks == ["begin", "finish"]
    outcomes = [outcome for _, outcome, _ in heard]
    assert outcomes == {
        "agree": ["a", "a"],
        "changed": ["a", "unknown"],
        "unread": ["unknown", "unknown"],
    }.get(case, ["unknown", "a"])
    if case == "timeout":
        assert heard[0][2] == "review: TimeoutError"
    await watcher.close()


def test_the_wait_the_reader_is_told_of_is_the_sum_of_the_limits_in_force():
    assert event.WAIT_SECONDS == event.MODEL_SECONDS + event.REREAD_SECONDS
