"""Fictional calls served only by the offline transport. No broker, model or site is contacted."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from test_checkpoint_reviews import DUE, PRIOR, QUOTE, event, reading, save
from test_checkpoint_reviews import app as app

from advisor.analytics.disclosures import Bundle, management
from advisor.checkpoint_evidence import EvidenceReader
from advisor.checkpoint_reviews import Quotation
from advisor.pagereader import PageReader, Unreadable
from advisor.sources import stockanalysis as source
from advisor.util import iso

INDEX = "/stocks/test/transcripts/"
MAIN = INDEX + "3321-q1-2031/"
POST = INDEX + "875-q1-2031-post-call/"
POST_ONLY = f'<a href="{POST}">Q1 2031</a>'
LINKS = POST_ONLY + f'<a href="{MAIN}">Q1 2031</a>'
RELEASE = "Example Q1 2031 earnings release. " + QUOTE
REPLY = "We expect demand for these products to rise next quarter."
PAIRED = (
    "For fiscal Q2, one additional point, we expect our bit shipments to be up in DRAM, "
    "but we project them to be down sequentially in NAND."
)
QUESTION = "How do you see demand next quarter?"
POLICY = "User-agent: *\nDisallow: /private/\n"


def speech(speaker, words, role=""):
    title = f"<div>{role}</div>" if role else ""
    return f'<div><div>{speaker}</div>{title}<p><span class="transcript-sentence">{words}</span></p></div>'


ARTICLE = (
    "<title>Example (TEST) Q1 2031 Earnings Call Transcript &amp; Audio</title>"
    "<h1>Earnings Call: Q1 2031</h1><p>Jan 2, 2031</p>"
    "<p>Outside summary, not a source.</p>"
    '<div role="article" aria-label="Full transcript">'
    + speech("Operator", "Welcome to Example's Q1 2031 earnings call.")
    + speech("Sam", "Our discussion of results. " * 225, "CEO, Example")
    + speech("Operator", "The first question comes from Alex.")
    + speech("Alex", QUESTION, "Analyst, Example Bank")
    + speech("Sam", REPLY, "CEO, Example")
    + speech("Operator", "The next question comes from Blake.")
    + speech("Blake", "What was the mix?", "Director, Other Bank")
    + speech("Pat", "The mix remained stable.", "CFO, Example")
    + speech("Operator", "This concludes our conference call.")
    + '</div><a href="https://quartr.com/?utm_source=example">Quartr</a>'
)


def parse(html=ARTICLE):
    return source.parse(html, "TEST", "Example Inc.", "2031Q1", PRIOR.date(), DUE.date())


def test_visible_speaker_turns_only_and_one_attributed_answer_per_exchange():
    call = parse()
    assert call["qa_rounds"] == 2 and call["turns"] == 9
    assert "Outside summary" not in call["text"]
    assert call["third_party"] and call["day"] == "2031-01-02"
    b = Bundle("TEST", "2031Q1")
    b.add("call", source.SOURCE, **call, url=source.ORIGIN + MAIN, release_day=call["day"])
    b.finish(event())
    assert b.complete("call") and management(b.documents[0], REPLY, in_qa=True)
    claims = [
        QUESTION,
        "CEO, Example",
        "Our discussion of results.",
        "The mix remained stable. Operator",
        REPLY,
    ]
    assert b.verified([{"ref": "D1", "quote": q} for q in claims]) == [
        {"ref": "D1", "quote": REPLY, "speaker": "Sam (CEO, Example)"}
    ]
    first = b.fingerprint()
    b.documents[0]["url"] = source.ORIGIN + INDEX + "123-q1-2031/"
    assert b.fingerprint() != first


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Example (TEST)", "Another (TEST)"),
        ("(TEST)", "(OTHER)"),
        ("Q1 2031", "Q4 2030"),
        ("Example's Q1", "Example's Q2"),
        ("Example's", "Other's"),
        ("Welcome to", "Welcome to the post-earnings analyst call for"),
        ("Jan 2", "Jan 1"),
        ("Jan 2", "Jan 4"),
        ("Jan 2", "Feb 31"),
        ('role="article"', 'hidden role="article"'),
        ('role="article"', 'role="summary"'),
        ("Quartr</a>", "Unknown</a>"),
        ("https://quartr.com/", "https://other.invalid/"),
        ("The mix", "[inaudible] The mix"),
        ("The mix", "The mix …"),
        ("The mix", "Analyst: The mix"),
        ('class="transcript-sentence"', 'hidden class="transcript-sentence"'),
        ("CEO, Example", "CEO, Other"),
        ("CFO, Example", "Analyst, Bank"),
        (speech("Sam", REPLY, "CEO, Example"), ""),
        (speech("Operator", "This concludes our conference call."), ""),
        ("</p></div>", "</p>"),
        ("The mix", "<script>bad()</script>The mix"),
        ("The mix", "AI-assisted translation of the mix"),
    ],
)
def test_wrong_or_incomplete_call_never_counts(before, after):
    assert before in ARTICLE
    assert parse(ARTICLE.replace(before, after)) is None


@pytest.mark.parametrize(
    "words",
    [
        "Thank you.",
        "Got it. Thank you!",
        "All right, thanks so much.",
        "Perfect. Thank you very much.",
        "Thanks, Sam.",
        "Thanks, everyone.",
        "OK! That is great, thanks.",
        "Fantastic. Thank you for the clarification.",
        "Okay. Thanks for the details.",
    ],
)
def test_bare_thanks_stays_in_the_call_without_becoming_another_question(words):
    after = speech("Sam", REPLY, "CEO, Example")
    html = ARTICLE.replace(after, after + speech("Alex", words, "Analyst, Example Bank"))
    call = parse(html)
    assert call["qa_rounds"] == 2 and call["turns"] == 10 and words in call["text"]
    assert not parse(html.replace(after, ""))


@pytest.mark.parametrize(
    "words",
    [
        "Thank you. How much?",
        "Thanks, please clarify the schedule.",
        "Thanks for the details. Are deliveries up?",
        "Great, thank you. And pricing.",
    ],
)
def test_a_followup_after_thanks_still_needs_its_own_reply(words):
    after = speech("Sam", REPLY, "CEO, Example")
    html = ARTICLE.replace(after, after + speech("Alex", words, "Analyst, Example Bank"))
    assert not parse(html)


@pytest.mark.parametrize("words", ["Thank you.", "Thanks, Alex.", "Thank you for your question."])
def test_management_thanks_do_not_replace_an_answer(words):
    assert not parse(ARTICLE.replace(REPLY, words))


@pytest.mark.parametrize(
    "handoff",
    [
        "We will be ending today's question and answer session. Please give closing remarks.",
        "This is the end of the Q&A session.",
        "There are no further questions.",
    ],
)
def test_operator_handoff_ends_the_last_exchange_before_management_signs_off(handoff):
    closing = speech("Operator", "This concludes our conference call.")
    statement = "We will meet again in June."
    final = speech("Operator", handoff) + speech("Sam", statement, "CEO, Example")
    html = ARTICLE.replace(closing, final + closing)
    call = parse(html)
    assert call["qa_rounds"] == 2 and call["turns"] == 11 and statement in call["text"]
    doc = dict(call, kind="call", clipped=False)
    assert management(doc, REPLY, in_qa=True)
    assert not management(doc, statement, in_qa=True)
    assert not parse(html.replace(speech("Pat", "The mix remained stable.", "CFO, Example"), ""))
    assert not parse(html.replace(closing, speech("Operator", "Next question from Lee.") + closing))
    assert not parse(html.replace(closing, speech("Alex", "And what about July?", "Analyst") + closing))


@pytest.fixture
async def site():
    pages = {"/robots.txt": POLICY, INDEX: LINKS, MAIN: ARTICLE}
    seen = []

    def get(req):
        assert req.url.host == "8.8.8.8" and req.headers["host"] == source.HOST
        assert req.method == "GET" and not req.url.query and "Authorization" not in req.headers
        assert req.headers["user-agent"].startswith("QuantPixie-Advisor/")
        seen.append(req.url.path)
        value = pages[req.url.path]
        return (
            value
            if isinstance(value, httpx.Response)
            else httpx.Response(200, text=value, headers={"content-type": "text/html"})
        )

    reader = PageReader(
        None,
        "",
        lambda: "demo",
        transport=httpx.MockTransport(get),
        lookup=AsyncMock(return_value=["8.8.8.8"]),
    )
    try:
        yield reader, pages, seen
    finally:
        await reader.close()


async def get_call(reader, *, permitted=lambda: True):
    rules = await source.policy(reader)
    return await source.transcript(
        reader, rules, "TEST", "Example", "2031Q1", PRIOR.date(), DUE.date(), permitted=permitted
    )


async def test_post_call_first_and_same_title_must_follow_only_the_primary_session(site):
    reader, pages, seen = site
    pages[INDEX] += LINKS + f'<a href="{MAIN}?token=bad">call</a>'
    assert (await get_call(reader))["url"] == source.ORIGIN + MAIN
    assert seen == ["/robots.txt", INDEX, MAIN]
    pages[INDEX] = POST_ONLY
    assert await get_call(reader) is None
    assert seen[-1] == INDEX
    pages[INDEX] = LINKS + LINKS.replace("3321", "1111")
    with pytest.raises(source.Unverified):
        await get_call(reader)
    assert seen.count(MAIN) == 1


@pytest.mark.parametrize(
    "policy",
    [
        "User-agent: *\nDisallow: /stocks/",
        "User-agent: *\nDisallow: /stocks/*",
        "not a policy",
        "User-agent: *\nCrawl-delay: 30",
        "User-agent: *\nRequest-rate: 1/10",
    ],
)
async def test_restricted_or_unsupported_policy_prevents_even_an_index_read(site, policy):
    reader, pages, seen = site
    pages["/robots.txt"] = policy
    with pytest.raises(Unreadable):
        await get_call(reader)
    assert seen == ["/robots.txt"]


async def test_no_redirect_even_on_same_host_and_recheck_access_after_index(site):
    reader, pages, seen = site
    pages[MAIN] = httpx.Response(302, headers={"Location": POST})
    with pytest.raises(Unreadable):
        await get_call(reader)
    assert POST not in seen
    with pytest.raises(Unreadable):
        await get_call(reader, permitted=lambda: seen[-1] != INDEX)
    assert seen[-1] == INDEX and seen.count(MAIN) == 1


def example():
    return event(
        when="核对完整业绩稿和电话会问答",
        question="公司是否在主场问答中预计需求走强？",
    )


def release(b, *, source_name="SEC EDGAR", clipped=False):
    b.add("release", source_name, RELEASE, published_at=iso(PRIOR), clipped=clipped)


def products():
    return event(
        when="核对完整业绩稿和电话会问答",
        question="下一财季 NAND 平均售价和出货方向如何？",
        outcomes=[
            {
                "key": "a",
                "label": "下降",
                "then": "等",
                "evidence": (
                    "公司新闻稿或电话会明确预计下一财季 NAND 平均售价环比下降，"
                    "或 NAND 按比特计算的出货量环比下降；任一成立即归此项。"
                ),
            },
            {"key": "b", "label": "不确定", "then": "等", "evidence": "明确表示走势尚不能确定。"},
            {"key": "c", "label": "企稳", "then": "评估", "evidence": "平均售价持平且按比特计的出货不降"},
        ],
    )


def paired_bundle(reply, *, point=None, html=ARTICLE):
    call = parse(html.replace(REPLY, reply))
    b = Bundle("TEST", "2031Q1")
    release(b)
    b.add("call", source.SOURCE, **call, url=source.ORIGIN + MAIN, release_day=call["day"])
    b.finish(point or products())
    return b


def test_paired_product_directions_require_an_attributed_sentence_and_an_independent_condition():
    point = products()
    b = paired_bundle(PAIRED)
    (fact,) = b.readings["product_guidance"]
    assert fact["period"] == "2031Q2" and fact["metric"] == "bit_shipments"
    assert fact["directions"] == {"DRAM": "up", "NAND": "down"} and fact["sequential"] == ["NAND"]
    assert fact["speaker"] == "Sam (CEO, Example)" and fact["ref"] == "D2"
    assert PAIRED not in json.dumps(b.provenance())
    assert b.fingerprint() == paired_bundle(PAIRED).fingerprint()
    other = paired_bundle(PAIRED, point=example())
    assert "product_guidance" not in other.readings and b.fingerprint() != other.fingerprint()
    proof = b.verified([{"ref": "D2", "quote": PAIRED}])
    assert [key for key in "abc" if not b.supported(point, key, proof)] == ["a"]
    fragment = b.verified([{"ref": "D2", "quote": PAIRED.split("but ")[-1]}])
    assert fragment and b.supported(point, "a", fragment)
    point["outcomes"][0]["evidence"] = "预计下一季度 NAND 比特出货量环比下降。"
    assert not b.supported(point, "a", proof)
    for unmet in (
        "NAND 平均售价环比下降",
        "NAND 平均售价下降且 NAND 按比特计算的出货量环比下降",
        "未预计下一季度 NAND 比特出货量环比下降",
        "预计下一季度 NAND 平均售价同比下降或 NAND 比特出货量环比下降",
        "下一财季 NAND 比特出货量环比下降超过 5%",
    ):
        point["outcomes"][0]["evidence"] = unmet
        assert b.supported(point, "a", proof)


@pytest.mark.parametrize(
    "before, after",
    [
        ("fiscal Q2", "fiscal Q3"),
        ("Q2", "Q2 2030"),
        ("fiscal Q2", "last quarter"),
        ("For fiscal", "If demand falls, for fiscal"),
        ("we expect", "we do not expect"),
        ("our bit", "industry bit"),
        ("bit shipments", "prices"),
        ("we project them", "we project margins"),
        ("them", "both"),
        ("we project", "we might expect"),
        ("sequentially", "year over year"),
        ("sequentially ", ""),
        ("in NAND.", "in NAND if demand falls."),
        ("in NAND.", "in DRAM."),
    ],
)
def test_ambiguous_product_period_basis_and_conditions_do_not_count(before, after):
    reply = PAIRED.replace(before, after)
    b = paired_bundle(reply)
    assert "product_guidance" not in b.readings
    assert b.supported(products(), "a", b.verified([{"ref": "D2", "quote": reply}]))


def test_paired_guidance_is_not_an_analyst_question_prepared_talk_or_unquoted_counterevidence():
    b = paired_bundle(REPLY, html=ARTICLE.replace(QUESTION, PAIRED + " Is that correct?"))
    assert "product_guidance" not in b.readings
    b = paired_bundle(REPLY, html=ARTICLE.replace("Our discussion of results.", PAIRED, 1))
    assert "product_guidance" not in b.readings
    for conflict in (
        PAIRED.replace("down sequentially", "flat sequentially"),
        "We expect our NAND bit shipments to grow next quarter.",
    ):
        b = paired_bundle(PAIRED + " " + conflict)
        proof = b.verified([{"ref": "D2", "quote": PAIRED}])
        assert "矛盾" in b.supported(products(), "a", proof)


def test_volume_does_not_prove_price_and_same_side_product_order_does_not_matter():
    price = "We expect our NAND average selling prices to rise next quarter."
    for reply in (
        PAIRED.replace("up in DRAM", "down in DRAM").replace("down sequentially", "up sequentially"),
        "In the next fiscal quarter, we expect bit shipments to be flat sequentially in NAND "
        "and we expect them to be down in DRAM.",
    ):
        b = paired_bundle(reply + " " + price)
        proof = b.verified([{"ref": "D2", "quote": reply}])
        assert b.supported(products(), "a", proof) and b.supported(products(), "c", proof)
        proof += b.verified([{"ref": "D2", "quote": price}])
        assert not b.supported(products(), "c", proof)


def test_paired_guidance_rolls_the_fiscal_year_and_preserves_the_comparison_basis():
    from advisor.analytics.disclosures import paired_shipments

    text = PAIRED.replace("Q2, one additional point", "Q1 2032, maybe just some other detail")
    text = text.replace("we expect our", "we do expect").replace("but we project", "and we expect")
    assert paired_shipments(text, "2031Q4")["period"] == "2032Q1"
    assert not paired_shipments(text, "2032Q4")
    assert not paired_shipments(text, "")
    assert not paired_shipments(
        text.replace("up in", "up sequentially in").replace("down sequentially", "down"), "2031Q4"
    )


@pytest.fixture
async def system(app, monkeypatch, site):
    pages, data, seen = site
    monkeypatch.setattr(app, "pages", pages)
    reader = app.reviews.reader
    monkeypatch.setattr(reader, "gather", EvidenceReader.gather.__get__(reader))
    monkeypatch.setattr(app, "config", replace(app.config, demo=False))
    for name in ("_articles", "_investor", "_slides", "_earnings"):
        monkeypatch.setattr(reader, name, AsyncMock(return_value=None))

    async def filing(b, *args):
        release(b)

    monkeypatch.setattr(reader, "_filings", filing)
    aid = save(app, example())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE)
    app.llm.structured.return_value = reading()
    app.llm.structured.return_value.quotations.append(Quotation(ref="D2", quote=REPLY))
    return app, reader, aid, data, seen


@pytest.mark.parametrize(
    "case", ["demo", "off", "no_call", "official", "only", "no_date", "future", "wire", "clipped", "received"]
)
async def test_no_external_lookup_without_permission_matching_release_and_need(system, monkeypatch, case):
    app, reader, _, _, seen = system
    point = example()
    b = Bundle("TEST", "2031Q1")
    release(b, source_name="Wire" if case == "wire" else "SEC EDGAR", clipped=case == "clipped")
    if case == "demo":
        monkeypatch.setattr(app, "config", replace(app.config, demo=True))
    if case == "off":
        app.settings.update({"team": {"permissions": {"researcher": {"web": False}}}})
    if case == "no_call":
        point = event()
    if case == "official":
        point["when"] = "仅接受公司官网发布的完整电话会问答"
    if case == "only":
        point["when"] = "Use only the issuer's official transcript."
    if case == "received":
        b.add("call", "Investor Relations", parse()["text"])
    if case == "no_date":
        del b.documents[0]["published_at"]
    if case == "future":
        b.documents[0]["published_at"] = iso(DUE + timedelta(minutes=1))
    if case in {"demo", "off", "no_call", "official", "only"}:
        assert source.SOURCE not in reader.sources_for(point, "TEST")
    await reader._supplement_call(b, point, DUE)
    assert seen == []


async def test_shared_reads_refusals_and_ambiguous_call_are_not_evidence(system):
    app, reader, aid, data, seen = system
    row = app.store.event_reviews(aid)["c1"]

    async def gather():
        return await reader.gather(app.store.advisory(aid), example(), row, DUE)

    data[MAIN] = httpx.Response(403)
    both = await asyncio.gather(gather(), gather())
    assert seen.count(MAIN) == 1
    assert all(not b.complete("call") and "403" in str(b.gaps) for b in both)
    reader.clear()
    data[MAIN] = ARTICLE.replace("Q1 2031", "Q4 2030")
    b = await gather()
    assert not b.complete("call") and "Stock Analysis" in str(b.gaps)
    reader.clear()
    data[MAIN] = ARTICLE
    one, two = await asyncio.gather(gather(), gather())
    assert one.complete("call") and two.fingerprint() == one.fingerprint()
    assert seen.count(MAIN) == 3


async def test_even_an_issuer_transcript_with_paired_guidance_needs_approval(system, monkeypatch):
    app, reader, _, _, _ = system
    aid = save(app, products())
    app.store.schedule_review(aid, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE)
    b = Bundle("TEST", "2031Q1")
    release(b)
    b.add("call", "Investor Relations", parse(ARTICLE.replace(REPLY, PAIRED))["text"])
    b.finish(products())
    monkeypatch.setattr(reader, "gather", AsyncMock(return_value=b))
    app.llm.structured.return_value.quotations[-1] = Quotation(ref="D2", quote=PAIRED)
    await app.reviews.review(app.store.event_reviews(aid)["c1"], DUE)
    row = app.store.event_reviews(aid)["c1"]
    assert row["review"]["verdict"]["answer"] == "a" and not row["review"]["applied"]
    assert not app.store.plan_states(aid)
    await app.reviews.approve("TEST", aid, "c1", "a", row["fingerprint"])
    assert app.store.plan_states(aid)["c1"]["verdict"]["by"] == "你"


async def test_newly_resolved_pair_reopens_one_waiting_pin_but_never_applies_to_its_replacement(
    system, monkeypatch
):
    from advisor import checkpoint_reviews

    app, reader, _, data, _ = system
    point = products()
    old = save(app, point)
    app.store.schedule_review(old, "c1", issuer="TEST", fiscal_period="2031Q1", review_at=DUE, requested=True)
    row = app.store.event_reviews(old)["c1"]
    data[MAIN] = ARTICLE.replace(REPLY, PAIRED)
    b = await reader.gather(app.store.advisory(old), point, row, DUE)
    b.readings.pop("product_guidance")
    later = DUE + timedelta(minutes=10)
    app.store.record_review(
        row,
        DUE,
        status="waiting_evidence",
        again=later,
        fingerprint=b.fingerprint(),
        result={**b.provenance(), "verdict": {"answer": "unclear"}},
    )
    current = save(app, event())
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: later)
    app.llm.structured.return_value.quotations[-1] = Quotation(ref="D2", quote=PAIRED)
    await app.reviews.review(app.store.event_reviews(old)["c1"], later)
    done = app.store.event_reviews(old)["c1"]
    assert done["status"] == "complete" and done["fingerprint"] != b.fingerprint()
    assert done["review"]["verdict"]["answer"] == "a" and not done["review"]["applied"]
    assert done["review"]["readings"]["product_guidance"][0]["sequential"] == ["NAND"]
    assert "product_guidance" in app.llm.structured.await_args.kwargs["user"]
    assert app.llm.structured.await_count == 1
    assert not app.store.plan_states(old) and not app.store.plan_states(current)
    assert not any(item["advisory_id"] == old for item in app.store.next_reviews(later))
    with pytest.raises(ValueError):
        await app.reviews.approve("TEST", old, "c1", "a", done["fingerprint"])


async def test_post_call_only_then_main_call_triggers_one_fast_read(system, monkeypatch):
    from advisor import checkpoint_evidence, checkpoint_reviews

    app, _, aid, data, seen = system
    data[INDEX] = POST_ONLY
    await app.reviews.review(app.store.event_reviews(aid)["c1"], DUE)
    first = app.store.event_reviews(aid)["c1"]
    assert first["status"] == "waiting_evidence" and first["review"]["awaiting_source"]
    assert seen == ["/robots.txt", INDEX]
    assert "Stock Analysis" in str(first["review"]["gaps"])
    app.llm.structured.assert_not_awaited()
    data[INDEX] = LINKS
    later = DUE + timedelta(seconds=31)
    clock = checkpoint_evidence.monotonic() + 31
    monkeypatch.setattr(checkpoint_evidence, "monotonic", lambda: clock)
    monkeypatch.setattr(checkpoint_reviews, "utcnow", lambda: later)
    await app.reviews.review(app.store.next_reviews(later)[0], later)
    second = app.store.event_reviews(aid)["c1"]
    assert second["status"] == "complete" and not second["review"]["applied"]
    assert second["review"]["verdict"]["quotations"][-1]["speaker"] == "Sam (CEO, Example)"
    assert app.llm.structured.await_count == 1 and seen == ["/robots.txt", INDEX, INDEX, MAIN]
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"


@pytest.mark.parametrize(
    "decision", ["approve", "keep", "correct", "withdraw", "deny", "revoked", "replaced"]
)
async def test_scheduled_review_and_approval_revalidate_the_exact_call(system, monkeypatch, decision):
    app, reader, aid, data, seen = system

    def row():
        return app.store.event_reviews(aid)["c1"]

    await app.reviews.review(row(), DUE)
    receipt = row()["review"]
    assert receipt["verdict"]["answer"] == "a" and not receipt["applied"]
    assert not app.store.plan_states(aid)
    assert receipt["documents"][1]["qa_rounds"] == 2 and source.SOURCE in receipt["sources"]
    assert app.planner.findings("TEST")["events"][0]["main_call"] == {
        "source": source.SOURCE,
        "day": "2031-01-02",
        "url": source.ORIGIN + MAIN,
        "third_party": True,
        "qa_rounds": 2,
    }
    assert all("text" not in doc for doc in receipt["documents"])
    assert "Our discussion of results" not in json.dumps(receipt)
    assert app.planner.view("TEST", None)["graph"]["events"][0]["proposed_outcome"] == "a"
    assert app.llm.structured.await_args.kwargs["task"] == "checkpoint_fast"
    assert seen == ["/robots.txt", INDEX, MAIN]
    fingerprint = row()["fingerprint"]

    async def confirm():
        return await app.reviews.approve("TEST", aid, "c1", "a", fingerprint, keep=decision == "keep")

    if decision == "keep":
        await confirm()
        assert seen.count(MAIN) == 1 and not app.store.plan_states(aid)
        return
    if decision == "approve":
        await confirm()
        assert seen.count(MAIN) == 2 and app.store.plan_states(aid)["c1"]["verdict"]["by"] == "你"
        with pytest.raises(ValueError):
            await confirm()
        assert seen.count(MAIN) == 2
        return
    if decision == "correct":
        data[MAIN] = ARTICLE.replace(REPLY, "Our outlook is unchanged.")
    if decision == "withdraw":
        data[INDEX] = POST_ONLY
    if decision == "deny":
        data[MAIN] = httpx.Response(429)
    if decision == "revoked":
        app.settings.update({"team": {"permissions": {"researcher": {"web": False}}}})
    if decision == "replaced":
        old = reader.main_call

        async def refresh(*args, **kwargs):
            res = await old(*args, **kwargs)
            save(app, event())
            return res

        monkeypatch.setattr(reader, "main_call", refresh)
    with pytest.raises(ValueError):
        await confirm()
    assert not app.store.plan_states(aid)
    if decision in {"correct", "withdraw"}:
        assert row()["status"] == "retry" and row()["review"] is None
        assert app.store.first_reading(row())["review"]["documents"][1]["qa_rounds"] == 2
    if decision == "revoked":
        assert seen.count(MAIN) == 1
    if decision == "deny":
        with pytest.raises(ValueError):
            await confirm()
        assert seen.count(MAIN) == 2
