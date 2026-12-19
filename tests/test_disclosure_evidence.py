"""Fixture-only evidence readers. No account, public site or model is contacted."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from advisor.analytics import checkpoints, disclosures
from advisor.analytics.disclosures import (
    Bundle,
    conference,
    core_monthly,
    gaap_outlook,
    management,
    report_period,
)
from advisor.checkpoint_evidence import actual_release, case_number, names_issuer
from advisor.pagereader import Page, PageReader, Unreadable
from advisor.sources import Http, SourceError, publications
from advisor.sources.alpaca import Alpaca
from advisor.sources.sec import Sec
from advisor.util import MARKET_TZ, article_text

DAY = date(2031, 1, 8)
NOW = datetime(2031, 1, 8, 17, tzinfo=MARKET_TZ)
REPORT = """Example reports results for the first quarter of fiscal 2031.
Quarterly Financial Results (in millions) GAAP Non-GAAP FQ1-31 FQ4-30
Revenue $ 5,300 $ 4,100 Gross margin $ 1,043 Percent of revenue 18.2 %
FQ2-31 GAAP Outlook Non-GAAP Outlook Revenue $ 6.1 billion ± $400 million
Gross margin Approximately 19.4 % 21.3 %"""
DISCUSSION = (
    "Welcome to Example's first quarter fiscal 2031 earnings call.\n"
    + "We are reporting this quarter. " * 182
)
CALL = (
    DISCUSSION + "\nOperator: The first question comes from Alex.\nAlex (Analyst): Are shipments rising?"
    "\nSam (CFO): Yes.\nOperator: This concludes our conference call."
)
QUESTION = {
    "what": "季度财报",
    "when": "电话会后判断",
    "question": "GAAP 毛利率指引与合约价格",
    "outcomes": [
        {"key": "a", "evidence": "低超过1.1个百分点或合约价转弱"},
        {"key": "b", "evidence": "排除前一项，核实营收"},
        {"key": "c", "evidence": "上升超过1.1个百分点，营收高于本季"},
    ],
}


def test_two_sources_need_two_cited_complete_reports_from_different_publishers():
    point = {
        "what": "新闻核对",
        "question": "是否有两家媒体的独立报道？",
        "outcomes": [{"key": "a", "evidence": "两家独立报道"}],
    }
    b = Bundle("TEST")
    a, other = "The first source text.", "A separate publisher reported the same fact."
    b.add("report", "feed", a, publisher="First")
    b.add("report", "other", other, publisher="FIRST")
    b.finish(point)
    proof = [{"ref": d["ref"], "quote": d["text"]} for d in b.documents]
    assert "不同发布者" in b.supported(point, "a", proof)
    b.documents[-1]["publisher"] = "Second"
    assert not b.supported(point, "a", proof)
    assert b.supported(point, "a", proof[:1])
    b.documents[-1]["clipped"] = True
    assert b.supported(point, "a", proof)


def test_read_the_reported_quarter_and_compute_only_the_named_gaap_columns():
    assert report_period(REPORT) == "2031Q1"
    assert report_period("FQ2-31 Earnings presentation") == "2031Q2"
    assert report_period("Example Q3 FY2030 call. Our fiscal fourth quarter 2030 forecast") == "2030Q3"
    values = gaap_outlook(REPORT, "2031Q1")
    assert values["margin_change_pp"] == 1.2 and values["guidance_revenue_mid_usd_millions"] == 6100
    assert values["actual_revenue_usd_millions"] == 5300 and values["revenue_mid_grew"]
    assert not gaap_outlook(REPORT.replace("GAAP Non-GAAP", "Non-GAAP GAAP"), "2031Q1")
    assert not gaap_outlook(REPORT, "2030Q1")
    assert not gaap_outlook(REPORT.replace("19.4 %", "119.4 %"), "2031Q1")
    assert not gaap_outlook(REPORT.replace("GAAP Outlook Non-GAAP", "Non-GAAP Outlook GAAP"), "2031Q1")


def test_a_vendor_fiscal_key_does_not_prove_main_call_coverage():
    assert conference(CALL, False) == "call"
    assert conference(CALL, True) == "partial_call"
    assert conference(CALL.replace("earnings call", "post-earnings analyst call"), False) == "analyst_call"
    assert conference(DISCUSSION + "\nOperator: This concludes our conference call.", False) == "partial_call"
    assert conference(CALL.split("This concludes")[0], False) == "partial_call"
    assert conference("Prepared remarks for Example. " + ("abc " * 2000), False) == "remarks"
    assert report_period(CALL) == "2031Q1"
    markup = "<p>" + CALL.replace("\n", "</p><p>") + "</p>"
    assert conference(article_text(markup, "Example transcript"), False) == "call"
    assert "\n" not in article_text(markup, "Unrelated article")
    assert conference(CALL.replace("\n", " "), False) == "partial_call"
    assert conference(CALL.replace("(CFO)", "(Analyst)"), False) == "partial_call"
    assert conference(CALL.replace("Are shipments rising?", "Thanks."), False) == "partial_call"
    assert conference(CALL.replace("Operator: This", "Sam (CFO): This"), False) == "partial_call"
    assert conference("Post-earnings analyst call\n" + CALL, False) == "analyst_call"


def test_analyst_session_identified_by_the_opening_turn_after_a_newswire_summary():
    header = "示例公司第一季度电话会\n" + "本次摘要。 " * 450 + "\n完整会议纪要\n"
    start = "会议操作员/主持人：2031财年第一季度财报后分析师电话会。"
    assert conference(header + start + "\n" + CALL, False) == "analyst_call"
    assert conference(start + "\n" + CALL, True) == "analyst_call"
    assert conference(CALL + "\n稍后还将举行财报后分析师电话会。", False) == "call"


def test_an_explicit_qa_criterion_needs_a_management_reply_in_the_actual_qa():
    line = "We expect more shipments next quarter."
    point = QUESTION | {"question": "电话会问答中管理层是否上调出货预期？"}
    proof = [{"ref": "D2", "quote": line}]
    prepared = CALL.replace("\nOperator:", "\nSam (CEO): " + line + "\nOperator:", 1)
    for text in (
        prepared,
        CALL.replace("Alex (Analyst):", "Alex (Analyst): " + line),
        CALL + "\nSam (CEO): " + line,
    ):
        assert financial(call=text).supported(point, "a", proof)
    assert not financial(call=CALL.replace("Yes.", line)).supported(point, "a", proof)


def test_quarterly_ir_announcements_keep_the_requested_share_class_and_ignore_calendar_notices():
    assert actual_release("Example Announces Third Quarter 2031 Results")
    assert not actual_release("Example Announces Date of Third Quarter 2031 Financial Results Call")
    assert not actual_release("Example to Announce Third Quarter 2031 Results")
    assert not actual_release("Example Announces Third Quarter 2031 Clinical Trial Results")
    assert checkpoints.issuer({"what": "谷歌财报"}, "GOOG") == "GOOG"
    assert checkpoints.issuer({"what": "Alphabet quarterly results"}, "GOOGL") == "GOOGL"
    assert checkpoints.issuer({"what": "GOOG earnings"}, "EXM") == "GOOG"
    assert checkpoints.issuer({"what": "GOOGL earnings"}, "GOOG") == "GOOGL"
    assert checkpoints.issuer({"what": "科磊业绩公告"}, "EXM") == "KLAC"
    assert names_issuer("GOOG", "", "Alphabet Announces Third Quarter 2031 Results")


def test_release_identity_and_binary_news_revisions_are_not_a_negative_answer(store):
    assert names_issuer("EXM", "Example Inc.", "Example releases FY2031 results")
    assert not names_issuer("EXM", "Example Inc.", "EXMO posts results")
    assert not actual_release("Example to report first quarter financial results")
    assert actual_release("Example reports first quarter financial results")
    item = {
        "source": "moomoo",
        "uid": "moomoo:story:990",
        "title": "Earnings release",
        "published_at": "2031-01-08T15:00:00Z",
        "symbols": ["EXM"],
        "content": "x" * 6000,
        "status": "read",
        "summary": "test",
    }
    store.add_news(item)
    original = store.disclosure_news("EXM", "2031", "2032")[0]
    link = "https://media.moomoo.com/demo.pdf"
    store.refresh_news(item | {"content": "x" * 6001, "files": [link]})
    newer = store.disclosure_news("EXM", "2031", "2032")[0]
    assert original["version"] != newer["version"] and newer["files"] == [link]
    assert len(newer["content"]) == 6001
    assert store.scalar("SELECT status FROM news WHERE id=?", (original["id"],)) == "read"
    store.add_news(
        item | {"uid": "rtpr:test", "source": "rtpr", "title": "Pointer only", "url": "https://example.org"}
    )
    assert store.disclosure_news("EXM", "2031", "2032") == [newer]


def financial(release=REPORT, call=CALL):
    b = Bundle("EXM", "2031Q1")
    b.add("release", "SEC EDGAR", release)
    if call:
        b.add("call", "Example", call)
    b.finish(QUESTION)
    return b


def test_direction_threshold_revenue_and_absence_have_separate_evidence_rules():
    proof = [{"ref": "D1", "quote": "Revenue $ 5,300"}]
    b = financial()
    assert not b.supported(QUESTION, "c", proof)
    assert b.supported(QUESTION, "b", proof)
    assert b.supported(QUESTION, "a", proof)
    assert financial(call="").supported(QUESTION, "c", proof)
    assert not financial(REPORT.replace("19.4 %", "19.3 %")).supported(QUESTION, "b", proof)
    assert not financial(REPORT.replace("6.1 billion", "5.3 billion")).supported(QUESTION, "b", proof)
    weaker = financial(REPORT.replace("19.4 %", "17.0 %"), "")
    assert not weaker.supported(QUESTION, "a", proof)
    assert weaker.supported(QUESTION, "b", proof)
    assert not b.verified(
        [{"ref": "D2", "quote": "Revenue $ 5,300"}, {"ref": "D1", "quote": "Missing quote"}]
    )
    assert b.verified(proof) == proof


@pytest.mark.parametrize(
    "role,sentence,supports",
    [
        ("Analyst", "Our DRAM contract prices are flat.", False),
        ("CEO", "Will DRAM contract prices be flat?", False),
        ("CFO", "HBM contract prices are up.", False),
        ("CFO", "DRAM contract prices are not flat.", False),
        ("CFO", "DRAM contract prices declined.", True),
        ("Chief Executive Officer", "HBM contract prices are flat.", True),
    ],
)
def test_management_and_contract_direction(role, sentence, supports):
    b = financial(call=CALL + "\nSpeaker (" + role + "): " + sentence)
    assert (not b.supported(QUESTION, "a", [{"ref": "D2", "quote": sentence}])) == supports
    assert not management({"kind": "analyst_call", "text": "Sam (CEO): " + sentence}, sentence)


def test_unquoted_contract_weakness_cannot_be_overlooked_and_a_binary_plan_uses_its_own_threshold():
    proof = [{"ref": "D1", "quote": "Revenue $ 5,300"}]
    b = financial(call=CALL + "\nJamie (CEO): Our HBM contract prices remain flat.")
    assert b.supported(QUESTION, "c", proof)
    assert b.supported(QUESTION, "a", proof)
    assert not b.supported(QUESTION, "a", [{"ref": "D2", "quote": "HBM contract prices remain flat."}])
    binary = {
        **QUESTION,
        "outcomes": [
            QUESTION["outcomes"][0],
            {"key": "b", "evidence": "下降不超过1.1个百分点或有所上升，核对完整财报和电话会。"},
        ],
    }
    assert not financial().supported(binary, "b", proof)
    assert not financial(REPORT.replace("19.4 %", "17.1 %")).supported(binary, "b", proof)
    assert financial(REPORT.replace("19.4 %", "17.0 %")).supported(binary, "b", proof)
    assert financial(call="").supported(binary, "b", proof)
    assert b.supported(binary, "b", proof)


@pytest.mark.parametrize(
    "text,quote",
    [
        ("Last quarter DRAM contract prices were flat.", "DRAM contract prices were flat."),
        ("If DRAM contract prices are flat, we will respond.", "DRAM contract prices are flat"),
        (
            "HBM contract prices have risen, but NAND ASP fell.",
            "HBM contract prices have risen, but NAND ASP fell.",
        ),
        ("Analyst (External): DRAM contract prices declined.", "DRAM contract prices declined."),
    ],
)
def test_isolated_or_unrelated_decline_does_not_qualify(text, quote):
    b = financial(call=CALL + "\nSpeaker (CEO): " + text)
    assert b.supported(QUESTION, "a", [{"ref": "D2", "quote": quote}])


def test_direction_requires_next_quarter_company_guidance_for_both_measures():
    point = {
        "what": "季度财报",
        "question": "NAND 出货情况",
        "outcomes": [
            {"key": "a", "evidence": "任一环比下降"},
            {"key": "b", "evidence": "尚不能确定"},
            {"key": "c", "evidence": "平均售价持平且按比特计的出货不降"},
        ],
    }

    def test(key, *lines):
        b = financial(call=CALL + "\n" + "\n".join("Speaker (CFO): " + q for q in lines))
        return b.supported(point, key, [{"ref": "D2", "quote": q} for q in lines])

    assert test("a", "Our NAND bit shipments will grow below the industry this year.")
    assert test("a", "We expect industry NAND ASP to be down next quarter.")
    assert not test("a", "Our NAND ASP will decline next quarter.")
    assert not test("b", "Next quarter our NAND pricing is uncertain.")
    price = "We expect NAND average selling prices to rise next quarter."
    bits = "We forecast NAND bit shipments to grow next quarter."
    assert test("c", price)
    assert test("c", bits)
    assert not test("c", price, bits)
    assert not test("c", "Next quarter NAND ASP and bit shipments will both increase.")
    assert test(
        "c",
        "Next quarter NAND average selling prices and bit shipments will be under pressure, "
        "but margins will rise.",
    )
    assert test("a", "NAND ASP was lower last quarter but DRAM should rise next quarter.")
    assert test("a", "Next quarter NAND ASP will rise and gross margins will decline.")
    assert test("b", "Next quarter NAND ASP will rise but gross margin is uncertain.")
    assert test("b", "Next quarter NAND ASP is uncertain.", "NAND bit shipments will decline next quarter.")
    conflict = financial(
        call=CALL + "\nSam (CFO): " + price + " " + bits + " NAND ASP will be down next quarter."
    )
    assert conflict.supported(point, "c", [{"ref": "D2", "quote": q} for q in (price, bits)])


def test_clipping_issuer_quarter_and_fingerprints_are_deterministic(monkeypatch):
    b = Bundle("EXM", "2031Q1")
    b.add("release", "Wrong", REPORT.replace("fiscal 2031", "fiscal 2030"))
    b.add("release", "Unknown", "An unattributed undated page containing a result")
    assert not b.complete("release")
    monkeypatch.setattr(disclosures, "DOCUMENT_BUDGET", len(REPORT) + 600)
    b = financial()
    assert not b.complete("call")
    assert b.documents[1]["kind"] == "partial_call"
    assert b.documents[1]["visible_sha256"] != b.documents[1]["sha256"]
    assert b.documents[1]["visible_chars"] == 600
    other = Bundle("EXM")
    other.add("call", "Example", CALL)
    other.add("release", "Wire", REPORT)
    other.add("release", "SEC EDGAR", REPORT)
    other.finish(QUESTION)
    assert other.fingerprint() == b.fingerprint()
    assert other.documents[0]["source"] == "SEC EDGAR"
    assert all("text" not in x for x in b.provenance()["documents"])


def test_macro_core_monthly_not_headline_or_annual_and_a_missing_pre_release_snapshot():
    assert (
        core_monthly(
            "pce",
            "From the preceding month, prices rose. "
            "Excluding food and energy, the PCE price index rose 0.1 percent.",
        )
        == 0.1
    )
    assert (
        core_monthly("cpi", "The index for all items less food and energy fell 0.2 percent in March.") == -0.2
    )
    assert (
        core_monthly(
            "cpi", "The index for all items less food and energy rose 3.1 percent over the last 12 months."
        )
        is None
    )
    b = Bundle("EXM")
    b.add("cpi", "BLS", "The index for all items less food and energy rose 0.2 percent.")
    p = {"what": "核心CPI", "question": "是否超预期"}
    b.finish(p)
    proof = [{"ref": "D1", "quote": "less food and energy rose 0.2 percent"}]
    assert b.supported(p, "a", proof)
    b.readings["prior_consensus"] = [{"consensus": "0.1%"}]
    assert not b.supported(p, "a", proof)


def test_fund_flow_columns_dates_units_and_no_inference_from_totals():
    days = ["2031-01-07", "2031-01-08"]
    html = (
        "<h2>ETF flows (US$m)</h2><table><tr><th>Date</th><th>ABC</th><th>Total</th></tr>"
        "<tr><td>07 Jan 2031</td><td>(11.2)</td><td>9</td></tr>"
        "<tr><td>08 Jan 2031</td><td>0.0</td><td>12</td></tr></table>"
    )
    assert [x["net_flow"] for x in publications.fund_flows(html, "ABC", days)] == [-11.2, 0.0]
    assert not publications.fund_flows(html, "Total", days)
    assert not publications.fund_flows(html.replace("US$m", "shares"), "ABC", days)
    assert not publications.fund_flows(html.replace("0.0", "-"), "ABC", days)
    assert not publications.fund_flows(html.replace("07 Jan", "06 Jan"), "ABC", days)
    assert not publications.fund_flows(html.replace("<tr><td>08", "</table><table><tr><td>08"), "ABC", days)


def test_docket_match_is_bound_to_the_district_and_exact_case():
    case = "1:31-cv-00123"
    assert case_number({"what": "罗德岛州联邦法院案号" + case + "的裁定"}) == case
    assert not case_number({"what": "另一家法院案号" + case})
    html = '<tr><td>01/08/2031</td><td><a href="show_public_doc?2031cv0123-9">Order</a></td></tr>'
    assert len(publications.district_orders(html, DAY, DAY, case)) == 1
    assert not publications.district_orders(html.replace("0123", "1123"), DAY, DAY, case)
    assert not publications.district_orders(html, DAY + timedelta(days=1), DAY + timedelta(days=1), case)
    assert not checkpoints.qualifying_filing({"what": "租赁付款表"}, {"text": "General corporate results"})
    assert checkpoints.qualifying_filing(
        {"what": "租赁付款表"}, {"text": "Future lease payments have changed."}
    )


async def test_verified_exhibits_come_from_one_accession_without_changing_signed_bytes(store):
    requests = []

    def transport(req):
        requests.append(req.url.path)
        if req.url.path.endswith("index.html"):
            text = """<table>
             <tr><td><a href="contract.htm">contract</a></td><td>EX-10.1</td></tr>
             <tr><td><a href="slides.htm">presentation</a></td><td>EX-99.2</td></tr>
             <tr><td><a href="financials.htm">results</a></td><td>EX-99.1</td></tr></table>"""
        elif req.url.path.endswith("financials.htm"):
            text = "<script>randomToken=42</script>" + REPORT
        elif req.url.path.endswith("contract.htm"):
            text = "The lease payments restated"
        elif req.url.path.endswith("signed.htm"):
            text = "<p>Signed 8-K</p>"
        else:
            return httpx.Response(404)
        return httpx.Response(200, text=text, headers={"Content-Type": "text/html"})

    http = Http("test", transport=httpx.MockTransport(transport))
    sec = Sec(http, store, "demo")
    row = {
        "form": "8-K",
        "accessionNumber": "0000000001-31-000005",
        "primaryDocument": "signed.htm",
        "acceptanceDateTime": "2031-01-08T20:00:00Z",
    }
    try:
        docs = await sec.review_documents("0000000001", row)
        assert [d["kind"] for d in docs] == ["EX-99.1", "body"] or [d["kind"] for d in docs] == [
            "body",
            "EX-99.1",
        ]
        assert not any("randomToken" in d["text"] for d in docs)
        assert not any(s.endswith("contract.htm") for s in requests)
        assert (await sec.primary_document("1", row)) == b"<p>Signed 8-K</p>"
        with_contract = await sec.review_documents("1", row, agreements=True)
        assert any(d["kind"] == "EX-10.1" for d in with_contract)
        assert all(p.startswith("/Archives/edgar/data/1/000000000131000005/") for p in requests)
        with pytest.raises(ValueError):
            await sec.review_documents("1", row | {"primaryDocument": "../file.htm"})
    finally:
        await http.close()


async def test_publication_reader_rechecks_redirects_mime_addresses_and_avoids_stale_pages():
    seen = []

    def handle(req):
        seen.append(req.url.path)
        assert req.url.host == "8.8.8.8" and req.headers["host"] == "example.org"
        if req.url.path == "/moved":
            return httpx.Response(302, headers={"Location": "https://bad.example.org/evil"})
        if req.url.path == "/entity":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/xml"},
                text='<!DOCTYPE root [<!ENTITY test "test">]><root/>',
            )
        if req.url.path == "/download":
            return httpx.Response(
                200, headers={"Content-Type": "application/octet-stream"}, content=b"binary"
            )
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, text=f"Observation {len(seen)}")

    reader = PageReader(
        None,
        "",
        lambda: "demo",
        transport=httpx.MockTransport(handle),
        lookup=AsyncMock(return_value=["8.8.8.8"]),
    )
    try:
        one = await publications.publication(reader, "https://example.org/content")
        two = await publications.publication(reader, "https://example.org/content")
        assert one.text != two.text
        for path in ("moved", "entity", "download"):
            with pytest.raises(Unreadable):
                await publications.publication(reader, "https://example.org/" + path)
        with pytest.raises(Unreadable):
            await publications.publication(reader, "https://127.0.0.1/private")
        assert seen == ["/content", "/content", "/moved", "/entity", "/download"]
    finally:
        await reader.close()


async def test_official_release_date_and_the_actual_minutes_not_the_press_notice(monkeypatch):
    title = "Minutes of the Federal Open Market Committee, December 3-4, 2030"
    site = "https://www.federalreserve.gov"
    feed = (
        f"<rss><channel><item><title>{title}</title><pubDate>Wed, 08 Jan 2031 "
        f"14:00:00 -0500</pubDate><link>{site}/news.htm</link></item></channel></rss>"
    )
    pages = {
        publications.FED: feed,
        site + "/news.htm": '<a href="/policy/fomcminutes20301204.htm">minutes</a>',
        site + "/policy/fomcminutes20301204.htm": "Committee meeting minutes in full.",
    }

    async def get(_, url, **kwargs):
        return Page(url, pages[url], False)

    monkeypatch.setattr(publications, "publication", get)
    assert not await publications.macro(None, "minutes", DAY, NOW.replace(hour=13))
    assert not await publications.macro(None, "minutes", DAY - timedelta(days=1), NOW)
    result = await publications.macro(None, "minutes", DAY, NOW)
    assert result[0]["text"] == "Committee meeting minutes in full."
    assert result[0]["url"] == site + "/policy/fomcminutes20301204.htm"
    assert result[0]["published_at"] == "2031-01-08T19:00:00Z"
    pages[site + "/news.htm"] = "<p>Click to download.</p>"
    assert not await publications.macro(None, "minutes", DAY, NOW)


async def test_issuer_rss_accepts_only_the_issuers_own_approved_presentation_path(monkeypatch):
    monkeypatch.setattr(
        publications, "PRESENTATIONS", {"EXM": ("https://example.org/feed", "https://cdn.example.org/acme/")}
    )
    template = (
        "<item><title>Q1 2031</title><pubDate>Wed, 08 Jan 2031 14:00:00 -0500</pubDate>"
        '<description>&lt;a href="{}"&gt;PDF&lt;/a&gt;</description></item>'
    )
    links = [
        "https://cdn.example.org/elsewhere/wrong.pdf",
        "https://cdn.example.org/acme/../wrong.pdf",
        "https://cdn.example.org/acme/bad.pdf?key=value",
        "http://cdn.example.org/acme/call.pdf",
    ]
    xml = "<rss><channel>" + "".join(template.format(link) for link in links) + "</channel></rss>"

    async def get(_, url):
        if url == "https://example.org/feed":
            return Page(url, xml, False)
        assert url == "https://cdn.example.org/acme/call.pdf"
        return Page(url, "[p.1] Q1 2031 Financial Results", False)

    monkeypatch.setattr(publications, "publication", get)
    assert len(await publications.presentations(None, "EXM", NOW - timedelta(days=1), NOW)) == 1
    assert not await publications.presentations(None, "EXM", NOW - timedelta(hours=1), NOW)
    atom = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Example</title>'
        '<updated>2031-01-08T16:00:00Z</updated><link href="https://example.org/result"/></entry></feed>'
    )
    assert publications.entries(atom)[0]["title"] == "Example"


async def test_two_session_closes_use_sip_calendar_without_filling_a_gap(monkeypatch):
    bars = [{"t": "2031-01-06T05:00:00Z", "c": 100}, {"t": "2031-01-08T05:00:00Z", "c": 104}]

    def handle(req):
        assert req.url.params["feed"] == "sip" and req.url.params["adjustment"] == "raw"
        assert req.url.params["end"] == "2031-01-08T21:00:00Z"
        return httpx.Response(200, json={"bars": {"EXM": bars}})

    http = Http("test", transport=httpx.MockTransport(handle))
    source = Alpaca(http, "example", "test")
    closes = [int(datetime(2031, 1, d, 21, tzinfo=UTC).timestamp()) for d in (6, 7, 8)]
    monkeypatch.setattr(source, "intraday_calendar", AsyncMock(return_value=[(t - 23400, t) for t in closes]))
    try:
        assert not await source.regular_closes("EXM", DAY, NOW.replace(hour=15))
        first = await source.regular_closes("EXM", DAY, NOW)
        assert len(first) == 1 and first[0]["price"] == 104
        bars.insert(1, {"t": "2031-01-07T05:00:00Z", "c": 101})
        both = await source.regular_closes("EXM", DAY, NOW)
        assert [v["price"] for v in both] == [101, 104]
        assert not await source.regular_closes("EXM", DAY + timedelta(days=1), NOW + timedelta(days=1))
    finally:
        await http.close()


async def test_script_requires_issuer_quarter_and_own_deck_and_never_fills_qa(monkeypatch):
    base = publications.PRESENTATIONS["MU"][1]
    valid = {"url": base + "2031/q1/Q1-31-Earnings-Deck.pdf"}
    url = base + "2031/q1/Q1FY31-Prepared-Remarks.pdf"
    header = "[p.1] Micron Technology, Inc.\n Fiscal Q1 2031 Earnings Call Prepared Remarks"
    get = AsyncMock(return_value=Page(url, header, False))
    monkeypatch.setattr(publications, "publication", get)
    for invalid in ("2030/q1/Q1-31-Earnings-Deck.pdf", "2031/q2/Q1-31-Earnings-Deck.pdf", "../other.pdf"):
        assert not await publications.prepared_remarks(None, "MU", {"url": base + invalid})
    assert not await publications.prepared_remarks(None, "EXM", valid)
    get.assert_not_called()
    doc = await publications.prepared_remarks(None, "MU", valid)
    get.assert_awaited_once_with(None, url)
    b = Bundle("MU", "2031Q1")
    b.add("remarks", "Investor Relations", **doc)
    b.finish(QUESTION)
    assert b.complete("remarks") and not b.complete("call")
    for bad in ("Other Company", "Q1 2030", "Q4 2031"):
        get.return_value = Page(url, header.replace("Q1 2031", bad), False)
        assert not await publications.prepared_remarks(None, "MU", valid)


def test_prior_series_cannot_substitute_for_one_another_and_use_decimal_points():
    pce = (
        "From the preceding month, the PCE price index rose 0.3 percent. "
        "Excluding food and energy, the PCE price index also increased 0.3 percent. "
        "From the same month one year ago, it increased 3.3 percent."
    )
    assert core_monthly("pce", pce) == 0.3
    fields = {"headline_mom": -0.1, "headline_yoy": 3.7, "core_mom": 0.2, "core_yoy": 2.9}
    table = (
        "Percent changes in CPI for All Urban Consumers (CPI-U): U.S. city average | "
        "Seasonally adjusted changes from preceding month | Un- adjusted 12-mos. ended Jan. 2031 | "
        "All items | 0.5 | -0.4 | 0.1 | 0.4 | 0.6 | 0.4 | -0.1 | 3.7 | Food | "
        "All items less food and energy | 0.2 | 0.0 | 0.2 | 0.3 | 0.3 | 0.3 | 0.2 | 2.9 | Energy |"
    )
    assert disclosures.cpi_changes(table) == fields
    assert not disclosures.cpi_changes(table.replace("adjusted", "unknown"))
    prior = [
        {"title": "Core CPI YoY", "consensus": "2.8%"},
        {"title": "美国CPI月率", "consensus": "-0.2%"},
        {"title": "美国核心CPI", "consensus": "0.1%"},
        {"title": "美国核心CPI月率", "consensus": "0.2"},
    ]
    comparisons = disclosures.compare_inflation("cpi", fields, prior)
    assert set(comparisons) == {"core_yoy", "headline_mom"}
    assert all(r["difference_pp"] == 0.1 for r in comparisons.values())
    assert not disclosures.inflation_field("pce", "美国核心PCE年率")
    assert not disclosures.inflation_field("cpi", "美国核心PCE月率")
    prior.append({"title": "美国核心CPI年率", "consensus": "2.7%"})
    assert "core_yoy" not in disclosures.compare_inflation("cpi", fields, prior)


async def test_announcement_can_use_only_the_preceding_statement_and_preceding_projections(monkeypatch):
    site = "https://www.federalreserve.gov"
    items = []
    pages = {}
    for stamp, day in [
        ("Wed, 08 Jan 2031", "20310108"),
        ("Wed, 04 Dec 2030", "20301204"),
        ("Wed, 05 Feb 2031", "20310205"),
    ]:
        for label, text in [
            ("decision", "Federal Reserve issues FOMC statement"),
            ("sep", "Committee releases economic projections"),
        ]:
            url = f"{site}/{label}{day}.htm"
            items.append(
                f"<item><title>{text}</title><pubDate>{stamp} 14:00:00 -0500</pubDate>"
                f"<link>{url}</link></item>"
            )
            if label == "sep":
                pages[url] = f'<a href="/fomcprojtabl{day}.htm">Tables</a>'
                pages[f"{site}/fomcprojtabl{day}.htm"] = f"Table for {day}"
            else:
                rates = (
                    "raise the target range for the federal funds rate by 1/4 percentage point "
                    "to 4 to 4-1/4 percent."
                    if day == "20310108"
                    else "maintain the target range for the federal funds rate at 3-3/4 to 4 percent."
                )
                pages[url] = "The Committee decided to " + rates
    pages[publications.FED] = "<rss><channel>" + "".join(items) + "</channel></rss>"

    async def get(_, url, **kwargs):
        return Page(url, pages[url], False)

    monkeypatch.setattr(publications, "publication", get)
    docs = await publications.macro(None, "fed", DAY, NOW)
    b = Bundle("EXM")
    for doc in docs:
        b.add(source="Federal Reserve", **doc)
    b.finish({"what": "议息会议利率"})
    assert b.readings["fed_rates_bp"] == {"change": 25, "fed": [400, 425], "previous_statement": [375, 400]}
    assert next(d for d in docs if d["kind"] == "previous_projections")["text"] == "Table for 20301204"
    assert not await publications.macro(None, "fed", DAY - timedelta(days=1), NOW)
    assert not disclosures.target_range(
        "A member preferred to raise the target range for the federal funds rate to 4 to 4-1/4 percent."
    )


def test_a_translated_call_never_fills_an_original_transcript_requirement():
    content = "电话会全文（AI辅助翻译）\n" + CALL
    assert conference(content, False) == "translated_call"
    assert conference("Machine-translated\n" + CALL, False) == "translated_call"
    b = Bundle("EXM", "2031Q1")
    b.add("release", "SEC EDGAR", REPORT)
    b.add(conference(content, False), "moomoo", content)
    b.finish(QUESTION)
    assert b.complete("translated_call") and not b.complete("call")
    assert any("译稿" in gap for gap in b.gaps)
    assert b.supported(QUESTION, "c", [{"ref": "D1", "quote": "Revenue $ 5,300"}])


def test_rewritten_binary_margin_band_needs_both_stated_figures_and_the_primary_materials():
    def make(point, call=CALL, script=True):
        b = Bundle("EXM", "2031Q1")
        b.add("release", "SEC EDGAR", REPORT)
        if call:
            b.add("call", "Example", call)
        if script:
            b.add("remarks", "Investor Relations", "First quarter fiscal 2031: the prepared remarks.")
        b.finish(point)
        return b

    need = (
        "完整业绩稿、电话会预备讲稿及完整问答排除未来DRAM合约价走平，"
        "GAAP毛利率18.2%、第二季度指引约19.4%，变化在正负1.2个百分点以内。"
    )

    def plan(criterion):
        return {
            **QUESTION,
            "outcomes": [
                {"key": "a", "evidence": "未来DRAM或HBM合约价走平或下行"},
                {"key": "b", "evidence": criterion},
            ],
        }

    point = plan(need)
    proof = [{"ref": "D1", "quote": "Revenue $ 5,300"}]
    assert not make(point).supported(point, "b", proof)
    assert make(point, call="").supported(point, "b", proof)
    assert make(point, script=False).supported(point, "b", proof)
    assert make(point).supported(point, "b", [{"ref": "D3", "quote": "prepared remarks"}])
    for old, new in (("18.2%", "18.1%"), ("19.4%", "19.5%"), ("正负1.2", "正负1.1")):
        wrong = plan(need.replace(old, new))
        assert make(wrong).supported(wrong, "b", proof)
    for statement, valid in (
        ("Our DRAM contract prices declined.", False),
        ("We expect HBM contract prices to be flat.", True),
        ("Our HBM contract prices will decline.", True),
        ("Our DRAM contract prices were flat. Next year demand will improve.", False),
    ):
        b = make(point, call=CALL + "\nSpeaker (CEO): " + statement)
        assert (not b.supported(point, "a", [{"ref": "D2", "quote": statement}])) == valid
        assert b.supported(point, "b", proof)


@pytest.mark.parametrize(
    "inflows,expected",
    [
        ([2e6, -4e6, 1e6], [-4, 1]),
        ([2e6, 0, None], [2, 0]),
        ([2e6, None, 1e6], []),
        ([2e6, None, None], []),
        ([2e6, -4e6, False], []),
        ([2e6, -4e6, "0"], []),
    ],
)
async def test_sosovalue_per_fund_history_distinguishes_unsettled_from_zero(inflows, expected):
    days = ["2031-01-06", "2031-01-07", "2031-01-08"]
    rows = [
        {"ticker": "EXM", "date": d, "net_inflow": v, "cum_inflow": 9000000}
        for d, v in zip(days, inflows, strict=True)
    ]

    def respond(req):
        assert req.url.host == "openapi.sosovalue.com" and req.url.path == "/openapi/v1/etfs/EXM/history"
        assert req.headers.get("x-soso-api-key") == "fixture"
        assert dict(req.url.params) == {"start_date": days[0], "end_date": days[-1]}
        return httpx.Response(200, json={"code": 0, "message": "success", "data": list(reversed(rows))})

    http = Http("test", transport=httpx.MockTransport(respond))
    try:
        data = await publications.sosovalue_flows(http, "fixture", "EXM", days)
        assert [v["net_flow"] for v in data] == expected
        if data:
            assert data[-1]["date"] == (days[-1] if inflows[-1] is not None else days[-2])
            assert data[0]["unit"] == "USD millions" and data[0]["symbol"] == "EXM"
        rows[0]["ticker"] = "OTHER"
        assert not await publications.sosovalue_flows(http, "fixture", "EXM", days)
    finally:
        await http.close()


async def test_flow_key_is_never_sent_to_a_redirect_or_via_query_string():
    history = []

    def handle(req):
        history.append(req.url.host)
        assert "fixture" not in str(req.url)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/ticker"})

    http = Http("test", transport=httpx.MockTransport(handle))
    try:
        days = ["2031-01-07", "2031-01-08"]
        with pytest.raises(SourceError):
            await publications.sosovalue_flows(http, "fixture", "EXM", days)
        for bad in ("", "../EXM", "ALL", "EXM?"):
            assert not await publications.sosovalue_flows(http, "fixture", bad, days)
        assert history == ["openapi.sosovalue.com"]
    finally:
        await http.close()


def test_latest_complete_pair_requires_three_verified_sessions_and_no_hole():
    days = ["2031-01-06", "2031-01-07", "2031-01-08"]
    table = (
        "<div>US$m</div><table><tr><th>Date</th><th>EXM</th></tr>"
        "<tr><td>06 Jan 2031</td><td>4</td></tr><tr><td>07 Jan 2031</td><td>8</td></tr>"
        "<tr><td>08 Jan 2031</td><td>-</td></tr></table>"
    )
    assert not publications.fund_flows(table, "EXM", days[-2:])
    assert [v["net_flow"] for v in publications.fund_flows(table, "EXM", days)] == [4, 8]
    assert not publications.fund_flows(
        table.replace(">8<", ">-<").replace(">08 Jan 2031</td><td>-", ">08 Jan 2031</td><td>9"), "EXM", days
    )
    assert not publications.fund_flows(table.replace(">-<", ">error<"), "EXM", days)


def test_a_settled_zero_is_neither_an_outflow_nor_a_missing_report():
    point = {
        "what": "基金净流入和收盘价",
        "question": "最近两个完整交易日净流入？",
        "outcomes": [
            {"key": "a", "evidence": "连续两天净流入且收盘高于20美元"},
            {"key": "b", "evidence": "至少一天净流出或缺报，或者本次收盘不高于20美元"},
        ],
    }
    b = Bundle("EXM")
    b.readings["official_close"] = {"price": 25}
    b.readings["fund_flows"] = {"days": [{"net_flow": 3}, {"net_flow": 0}]}
    assert b.supported(point, "b", []) and b.supported(point, "a", [])
    b.readings["fund_flows"]["days"][-1]["net_flow"] = -1
    assert not b.supported(point, "b", [])
    b.readings["fund_flows"]["days"][-1]["net_flow"] = 2
    assert not b.supported(point, "a", [])
    b.readings["official_close"]["price"] = 20
    assert not b.supported(point, "b", [])
