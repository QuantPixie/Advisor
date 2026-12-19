"""Verified SEC litigation releases and their official publication time."""

from html import escape

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources.sec import Sec
from advisor.sources.sec_litigation import defendant, litigation_rows, litigation_text, litigation_url

DOC = "LR-26711"
DAY = "2026-12-08"
BODY = (
    "On December 8, 2026, the Securities and Exchange Commission charged Example Corporation "
    "and its former executive officer with making materially misleading disclosures."
)


def release(caption="Example Corporation and Jane Doe", *, heading="December 8, 2026"):
    return f"""<!doctype html><html><head><title>SEC.gov</title></head><body>
    <h1>Example Corporation and Jane Doe</h1>
    <h2>U.S. SECURITIES AND EXCHANGE COMMISSION</h2>
    <h2>Litigation Release No. 26711 / {heading}</h2>
    <h3>Securities and Exchange Commission v.&nbsp;<em>{escape(caption)}</em>,
       No. 26-civ-1773 (S.D.N.Y. filed Dec. 8, 2026)</h3>
    <p>{BODY}</p>
    <p style="display:none">Hidden text cannot be used as trading evidence.</p>
    <h2>Resources</h2><a href="/files/example.pdf">SEC Complaint</a>
    </body></html>""".encode()


@pytest.mark.parametrize(
    ("caption", "matches"),
    [
        ("Example Corporation and Jane Doe", True),
        ("Example International, Corp., Example Corp., and Jane Doe", True),
        ("Other Inc., Example Corporation f/k/a Sample LLC", True),
        ("Only Jane Doe", False),
        ("Example Corp. Holdings, Inc.", False),
        ("Parent and Example Corporation", False),  # could be one legal name
        ("Example Corporation's former CEO", False),
        ("Jane Doe, Defendant, and Example Corporation, Relief Defendant", False),
        ("Example Corp., Defendant, and Jane Doe, Relief Defendant", True),
    ],
)
def test_only_an_exact_corporate_defendant_qualifies(caption, matches):
    full = litigation_text(release(caption), DOC, DAY)
    assert full.splitlines()[0] == "Litigation Release No. 26711 / December 8, 2026"
    assert BODY in full
    assert "Hidden text" not in full and "Resources" not in full
    assert defendant(full, "EXAMPLE CORP") is matches
    assert not defendant(full, "EXAMPLE")


def test_mismatched_number_date_and_incomplete_body_are_not_evidence():
    for bytes_, doc, date_ in (
        (release(), "LR-26714", DAY),
        (release(heading="December 3, 2026"), DOC, DAY),
        (release().replace(b"</body></html>", b""), DOC, DAY),
        (release().replace(BODY.encode(), b"Only the docket."), DOC, DAY),
        (release().replace(b"v.&nbsp;", b"announced&nbsp;"), DOC, DAY),
    ):
        with pytest.raises(ValueError):
            litigation_text(bytes_, doc, date_)


def feed_item(doc, url=None, published="Tue, 08 Dec 2026 20:01:42 GMT"):
    return (
        f"<item><title>Example Corporation and Jane Doe</title>"
        f"<link>{escape(url or litigation_url(doc))}</link><pubDate>{published}</pubDate></item>"
    )


def feed(*items):
    return (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<rss version='2.0'><channel>" + "".join(items) + "</channel></rss>"
    ).encode()


def test_feed_ignores_nonofficial_links_ambiguous_duplicates_and_made_up_precision():
    with pytest.raises(ValueError, match="publication times"):
        litigation_rows(feed(feed_item(DOC, published="Tue, 08 Dec 2026 00:00:00 GMT")))
    rows = litigation_rows(
        feed(
            feed_item(DOC),
            feed_item(DOC),
            feed_item("LR-26712", url="/enforcement-litigation/litigation-releases/lr-26712"),
            feed_item(
                "LR-26715",
                url="https://www.sec.gov.evil.test/enforcement-litigation/litigation-releases/lr-26715",
            ),
            feed_item("LR-26716", url=litigation_url("LR-26716") + "?another=1"),
            feed_item("LR-26717", published="Tue, 08 Dec 2026 20:01:42 -0000"),
            feed_item("LR-26718", published="Tue, 08 Dec 2026 05:00:00 +0000"),
            feed_item("LR-26719", published="Tue, 08 Dec 2026 20:01 GMT"),
            feed_item("LR-26720", published="Tue, 08 Dec 2026 20:01:43 GMT"),
            feed_item("LR-26720", published="Tue, 08 Dec 2026 20:01:44 GMT"),
        )
    )
    assert [row["doc_id"] for row in rows] == ["LR-26712", DOC]
    assert rows[1] == {
        "doc_id": DOC,
        "url": litigation_url(DOC),
        "title": "Example Corporation and Jane Doe",
        "published_at": "2026-12-08T20:01:42Z",
        "filed_on": DAY,
    }


async def test_sec_reads_canonical_feed_page_and_cik_submissions_without_following_a_redirect(store):
    urls = []

    def read(request):
        url = str(request.url)
        urls.append(url)
        if url.endswith("/litigation-releases/rss"):
            return httpx.Response(
                200, content=feed(feed_item(DOC)), headers={"Content-Type": "application/rss+xml"}
            )
        if url == litigation_url(DOC):
            return httpx.Response(200, content=release(), headers={"Content-Type": "text/html"})
        if url == litigation_url("LR-26710"):
            return httpx.Response(302, headers={"Location": litigation_url(DOC)})
        if url == "https://data.sec.gov/submissions/CIK0001045810.json":
            return httpx.Response(200, json={"cik": "0001045810", "name": "EXAMPLE CORP"})
        if url == "https://data.sec.gov/submissions/CIK0001045811.json":
            return httpx.Response(200, json={"cik": 1045810, "name": "EXAMPLE CORP"})
        pytest.fail(f"Unexpected endpoint: {url}")

    http = Http("test", transport=httpx.MockTransport(read))
    sec = Sec(http, store, "test")
    try:
        (row,) = await sec.litigation_rows()
        full = litigation_text(await sec.litigation_document(row["doc_id"]), row["doc_id"], row["filed_on"])
        assert defendant(full, await sec.event_issuer("1045810"))
        with pytest.raises(ValueError, match="issuer mismatch"):
            await sec.event_issuer("1045811")
        with pytest.raises(ValueError):
            await sec.litigation_document("https://www.sec.gov/Archives/edgar/")
        with pytest.raises(SourceError) as refused:
            await sec.litigation_document("LR-26710")
        assert refused.value.status == 302
        assert urls.count(litigation_url(DOC)) == 1
    finally:
        await http.close()
