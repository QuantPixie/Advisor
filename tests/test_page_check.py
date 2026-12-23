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


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Revenue was CAD 5 million.", "5 million"),  # the currency in front, and behind
        ("Revenue was TRY 5 million.", "5 million"),
        ("Revenue was ₩500 billion.", "500 billion"),
        ("Revenue was 5 million CAD.", "Revenue was 5 million"),
        ("Revenue was 5 million Canadian dollars.", "Revenue was 5 million"),
        ("Capacity is 40 MW now.", "Capacity is 40"),  # a unit
        ("They sold 40 GWh.", "They sold 40"),
        ("Margin rose 5 pp in May.", "Margin rose 5"),
        ("Priced at $5 per share.", "Priced at $5"),
        ("It ran at 5 °C.", "It ran at 5"),
        ("装机达到40兆瓦。", "装机达到40"),
        ("They sold 1,234 cars.", "234 cars"),  # a figure written in groups
        ("They sold 1,234 cars.", "They sold 1"),
        ("They sold 1 234 cars.", "234 cars"),
        ("They sold 1 234 cars.", "They sold 1"),
        ("They sold 1\u202f234\u202f567 cars.", "They sold 1 234"),
        ("They sold 1’234 cars.", "234 cars"),
        ("They sold 1’234 cars.", "They sold 1"),
        ("A loss of ( 4.7 ) million.", "4.7"),  # in brackets, which is a loss, however they are spaced
        ("A loss of ( 4.7 ) million.", "4.7 ) million"),
        ("A loss of $ ( 4.7 ) million.", "( 4.7 ) million"),
        ("A loss of (4.7) million.", "A loss of (4.7)"),
        ("Sales moved minus 5%.", "5%"),
        ("Growth of 5–10% is expected.", "Growth of 5"),  # one end of a range
    ],
)
def test_a_figure_cut_out_of_a_longer_one_is_not_found(page, quote):
    assert not found(quote, page)
    assert found(page, page)  # and the whole of it is


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Sales reached 5 million, and margins held.", "Sales reached 5 million"),
        ("It opened 12 sites in 2030, 234 in all.", "It opened 12 sites in 2030"),
        ("Of the total, 40 went to stores.", "Of the total, 40"),
        ("Guidance (raised in May) is $5.", "Guidance (raised in May) is $5"),
        ("We mix 40 shades.", "We mix 40"),
        ("They run 5 central warehouses.", "They run 5"),  # not five cents
        ("营收增长，达到30，创新高。", "达到30"),
    ],
)
def test_a_figure_that_ends_where_the_page_ends_it_is_found(page, quote):
    assert found(quote, page)


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Growth of 5%–10% is expected.", "Growth of 5%"),
        ("Growth of 5%–10% is expected.", "10% is expected."),
        ("Growth of 5% - 10% is expected.", "Growth of 5%"),
        ("Growth of 5% to 10% is expected.", "Growth of 5%"),
        ("Growth of 5% to 10% is expected.", "10% is expected."),
        ("Growth of 5 to 10% is expected.", "Growth of 5"),
        ("Growth of 5 percent to about 10 percent is expected.", "Growth of 5 percent"),
        ("We expect sales to grow 5% to 10% next year.", "We expect sales to grow 5%"),
        ("Margins between 5% and 10% are likely.", "Margins between 5%"),
        ("Guidance is $900 million to $1.1 billion.", "Guidance is $900 million"),
        ("Guidance is $900 million to $1.1 billion.", "$1.1 billion."),
        ("Guidance is $5 to $6 million.", "Guidance is $5"),
        ("Guidance is USD 5 million to 6 million.", "Guidance is USD 5 million"),
        ("Capacity rose by 30 MW–40 MW.", "Capacity rose by 30 MW"),
        ("预计增长5%至10%。", "预计增长5%"),
        ("预计增长５％～１０％。", "预计增长5%"),
        ("毛利率在5%和10%之间。", "毛利率在5%"),
        ("预计营收5亿元到6亿元。", "预计营收5亿元"),
        ("预计交付5万辆至6万辆左右。", "预计交付5万辆"),
    ],
)
def test_one_end_of_a_range_is_not_found_by_itself(page, quote):
    """Rule: "up 5%" is not what a page says that gives 5% to 10%."""
    assert not found(quote, page)
    assert found(page, page)


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Growth of 5%–10% is expected.", "Growth of 5%–10%"),  # the whole of the range
        ("预计交付5万辆至6万辆左右。", "预计交付5万辆至6万辆"),
        ("Revenue rose 5% to $4.6 billion.", "Revenue rose 5%"),  # what it came to, in another measure
        ("Revenue rose 5% to $4.6 billion.", "$4.6 billion."),
        ("营收增长5%至30亿元。", "营收增长5%"),
        ("Users grew by 12 million to 345 million.", "Users grew by 12 million"),  # or in the same one
        ("Sales went from 3 million in 2025 to 5 million.", "Sales went from 3 million in 2025"),  # a year
        ("Margin was 5% and 10% of it came from ads.", "Margin was 5%"),
        ("Margin was 5% -3% 4%.", "Margin was 5%"),  # a row of figures, the second with its sign
        ("Sales rose 15% — 3% more than expected.", "Sales rose 15%"),
        ("毛利率5%和净利率10%。", "毛利率5%"),
    ],
)
def test_two_figures_that_are_no_range_are_found_apart(page, quote):
    assert found(quote, page)


def test_what_kept_a_passage_from_being_checked_is_told_apart():
    assert verdict("x", None, False) == UNFETCHED
    assert verdict("Margin fell −3.1%", PAGE, False) == VERIFIED
    assert verdict("Not there", PAGE, False) == DIFFERENT
    # Of a page that was cut, nothing is passed: what followed may correct what was read.
    assert verdict("Margin fell −3.1%", PAGE, True) == PARTIAL
    assert verdict("Not there", PAGE, True) == PARTIAL


class Answers:
    async def answer(self, schema, **_):
        return Reading(answer="答"), Receipt("fake", (), 0, 1)


SITES = {
    "/a": "<html><body><p>Sales rose <a href='/x'>5.2%</a> in May.</p><p>Costs fell -3%.</p></body></html>",
    "/percent": "<html><body><p>Sales rose <a href='/x'>15</a>% in May.</p></body></html>",
    "/long": "<html><body>" + "<p>Filler text of the page.</p>" * 9000 + "<p>The end.</p></body></html>",
}


async def researched(findings: list[dict], *addresses: str):
    """What a research run that opened these addresses would leave about these findings."""
    asked = []

    def site(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        body = SITES.get(request.url.path)
        if request.url.path == "/text":
            return httpx.Response(200, text="Sales rose 15% in May.")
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


async def test_where_a_link_leads_is_no_part_of_what_is_quoted():
    findings = [
        finding("/percent", "Sales rose 15"),  # the link's address once stood between the 15 and its %
        finding("/percent", "Sales rose 15% in May."),
        finding("/percent", "Sales rose 15 (https://site.test/x)% in May."),
        finding("/text", "Sales rose 15% in May."),  # a page that is only text is its own words
        finding("/text", "Sales rose 15"),
        finding("/long", "Filler text of the page."),  # there, on a page that was cut
    ]
    opened = [f"https://site.test{path}" for path in ("/percent", "/text", "/long")]
    checks, _ = await researched(findings, *opened)
    said = [check["status"] for check in checks]
    assert said == [DIFFERENT, VERIFIED, DIFFERENT, VERIFIED, DIFFERENT, PARTIAL]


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
