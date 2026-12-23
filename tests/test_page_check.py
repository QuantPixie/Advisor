"""Invariant 14: a quotation reads as checked only where the page itself has it, word for word."""

from __future__ import annotations

import json

import httpx
import pytest

from advisor import pagereader
from advisor.analytics import cite, pagecheck
from advisor.analytics.pagecheck import DIFFERENT, PARTIAL, UNFETCHED, VERIFIED, found, verdict
from advisor.llm import Receipt
from advisor.pagereader import PageReader
from advisor.schemas import Memo, Reading

PAGE = (
    "Revenue rose 5.2% to $1,250.5 million. Margin fell −3.1% in the quarter. "
    "The board approved a buyback. Capacity reached 40 MW at the “North” site. "
    "营收增长１２．５％，达到３０亿美元。Net loss was (4.7) million. It measured 10² units."
)


@pytest.mark.parametrize(
    "quote",
    [
        "Revenue rose 5.2% to $1,250.5 million.",
        "revenue  ROSE\n5.2%",  # spacing and case
        "−3.1%",
        'Capacity reached 40 MW at the "North" site',  # the other quotation marks
        "营收增长12.5%，达到30亿美元",  # full-width figures
        "Margin fell −3.1% in the quarter. The board approved a buyback.",  # together on the page too
    ],
)
def test_a_passage_the_page_has_is_found_whatever_its_shape(quote):
    assert found(quote, PAGE)


@pytest.mark.parametrize(
    "quote",
    [
        "Revenue rose 5.3% to $1,250.5 million.",  # another digit
        "Revenue rose 52% to $1,250.5 million.",  # a decimal point lost
        "Revenue rose 5.2 to",  # a percent sign lost
        "Revenue rose 5.2% to €1,250.5 million.",  # another currency
        "to 1,250.5 million",  # no currency
        "to $1,250.5",  # the magnitude cut off
        "Margin fell 3.1%",  # the sign lost
        "Margin fell +3.1%",  # the sign turned
        "3.1%",  # cut out of a negative figure
        "2% to $1,250.5 million",  # cut out of a longer figure
        "% to $1,250.5 million",
        "Revenue rose 5.2% to $1,250.5 million. The board approved a buyback.",  # two sentences joined
        "Revenue rose 5.2% ... The board approved a buyback.",
        "Capacity reached 40 mW",  # a thousand million times less
        "4.7",  # in brackets, which is a loss
        "102 units",  # not ten squared
        "营收增长2.5%",
        "达到30亿元",
        "达到30",
        "he board approved",  # half a word
        "",
    ],
)
def test_a_passage_with_another_figure_or_put_together_is_not_found(quote):
    assert not found(quote, PAGE)


def test_what_kept_a_passage_from_being_checked_is_told_apart():
    assert verdict("x", None, False) == UNFETCHED
    assert verdict("Margin fell −3.1%", [PAGE], True) == VERIFIED
    assert verdict("Not there", [PAGE], True) == PARTIAL
    assert verdict("Not there", [PAGE], False) == DIFFERENT
    # Where the page was cut, the figure may go on.
    assert verdict("sales of 15", ["We had sales of 15"], True) == PARTIAL
    assert verdict("sales of 15", ["We had sales of 15"], False) == VERIFIED


class Answers:
    async def answer(self, schema, **_):
        return Reading(answer="答"), Receipt("fake", (), 0, 1)


SITES = {
    "/a": "<html><body><p>Sales rose <a href='/x'>5.2%</a> in May.</p><p>Costs fell -3%.</p></body></html>",
    "/long": "<html><body>" + "<p>Filler text of the page.</p>" * 9000 + "<p>The end.</p></body></html>",
}


async def researched(findings: list[dict], *addresses: str):
    """What a research run that opened these addresses would leave about these findings."""
    asked = []

    def site(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        body = SITES.get(request.url.path)
        return httpx.Response(200 if body else 403, html=body or "no")

    async def lookup(_):
        return ["1.1.1.1"]

    reader = PageReader(
        Answers(),
        "http://advisor.test/mcp/pages",
        lambda: "test",
        transport=httpx.MockTransport(site),
        lookup=lookup,
    )
    async with reader.session() as door:
        for address in addresses:
            await reader._asked(door, address, "?")
        before = len(asked)
        memo = Memo.model_validate({"findings": findings, "unverified": []})
        checks = pagereader.checked(door, memo.findings)
        assert len(asked) == before  # the check fetches nothing
        pages = {address: page for address, (page, _) in door.opened.items()}
    await reader.close()
    return checks, pages


def finding(path: str, quote: str) -> dict[str, str]:
    return {"claim": "说法", "source": "Site", "url": f"https://site.test{path}", "quote": quote}


async def test_a_memo_is_held_against_the_pages_its_own_run_opened():
    findings = [
        finding("/a#top", "Sales rose 5.2% in May."),  # a link in the middle is no part of the words
        finding("/a", "Sales rose 5.3% in May."),
        finding("/a", "Costs fell 3%."),
        finding("/a", "Sales rose 5.2%. Costs fell -3%."),
        finding("/long", "The end."),
        finding("/gone", "Sales rose 5.2% in May."),
        finding("/unopened", "Sales rose 5.2% in May."),
        finding("/a", ""),
    ]
    opened = [f"https://site.test{path}" for path in ("/a", "/long", "/gone")]
    checks, pages = await researched(findings, *opened)
    assert [check["status"] for check in checks] == [
        VERIFIED,
        DIFFERENT,
        DIFFERENT,
        DIFFERENT,
        PARTIAL,
        UNFETCHED,
        UNFETCHED,
    ]
    for check in checks:  # the acceptance rule: a checked passage is in the text of its page
        if check["status"] == VERIFIED:
            page = pages[check["url"].partition("#")[0]]
            assert pagecheck.shaped(check["quote"]) in pagecheck.shaped(page.plain)
    assert set(checks[0]) == {"source", "url", "quote", "status", "at"}
    assert "Filler" not in json.dumps(checks)  # the page is not kept


def test_a_verdict_belongs_to_one_excerpt_and_an_old_analysis_has_none():
    said, other = finding("/a", "Costs fell -3%."), finding("/b", "Costs fell -3%.")
    memo = json.dumps({"findings": [said, other], "unverified": []})
    check = {key: said[key] for key in ("source", "url", "quote")} | {"status": VERIFIED, "at": "2026-12-01"}
    forged = other | {"page_check": {"status": VERIFIED}}
    first, second = cite.quoted([said, forged], memo, checks=[check])
    assert first["page_check"] == {"status": VERIFIED, "url": said["url"], "at": "2026-12-01"}
    assert "page_check" not in second
    assert "page_check" not in cite.quoted([said], memo)[0]
    altered = cite.quoted([said | {"quote": "Costs fell 3%."}], memo, checks=[check])[0]
    assert altered["quote_status"] == "mismatch" and "page_check" not in altered
    _, sources = cite.settle({"research": [first], "summary": "降了[r1]"}, news={}, sections=set())
    assert sources["r1"]["page_check"]["status"] == VERIFIED
