"""Whether a passage copied from a web page is on that page, word for word, as it was fetched here.

Only the shape of the text may differ: spacing, typographic quotation marks, upper and lower case, and
full-width forms of the same character. A figure is part of what is quoted: its digits, sign, decimal
point, percent sign, currency and unit have to be the page's own, and a passage may not begin or end
inside one ("5%" is not found in "-5%" or in "15%"). Two sentences put together are found only where the
page has them together. A match says the words are there. It says nothing of whether they are true.
"""

from __future__ import annotations

import re

VERIFIED, UNFETCHED, PARTIAL, DIFFERENT = "page", "unfetched", "partial", "different"
# Full-width ASCII, its signs of currency and the ideographic space, each to the character it is a form of;
# not Unicode's whole compatibility table, which would read "10\u00b2" as "102".
FORMS = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
FORMS |= {0x3000: " ", 0xFFE0: "\u00a2", 0xFFE1: "\u00a3", 0xFFE5: "\u00a5"}
FORMS |= {ord(mark): '"' for mark in "\u201c\u201d\u201e"} | {ord(mark): "'" for mark in "\u2018\u2019\u201a"}
FORMS |= dict.fromkeys((0x00AD, 0x200B, 0xFEFF, 0x2060))  # characters nobody sees
CASES = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}
SIGNS = r"[-+\u2212\u2013\u2014\u00b1~\u2248<>\u2264\u2265\u8d1f]"
CURRENCY = (
    r"(?:[$\u20ac\u00a3\u00a5\u00a2]|\b(?:usd|eur|gbp|jpy|cny|rmb|hkd)"
    r"|\u7f8e\u5143|\u4eba\u6c11\u5e01|\u6e2f\u5143|\u6b27\u5143|\u65e5\u5143)"
)
MAGNITUDE = r"(?:thousand|million|billion|trillion|bn|mn|[kmbt]\b|[\u5341\u767e\u5343\u4e07\u4ebf])"
MONEY = (
    r"(?:dollars?|euros?|pounds?|yen|yuan|usd|eur|gbp|jpy|cny|rmb|hkd"
    r"|\u7f8e\u5143|\u6e2f\u5143|\u6b27\u5143|\u65e5\u5143|\u4eba\u6c11\u5e01|\u5143)"
)
UNIT = (
    r"(?:[%\u2030$\u20ac\u00a3\u00a5]|percent|per cent|basis points?|bps?\b"
    rf"|\u4e2a?\u767e\u5206\u70b9|\u500d|{MAGNITUDE}|{MONEY})"
)
# A quotation that begins with a figure, and what in front of it on the page would have been part of it.
OPENS_FIGURE = re.compile(rf"(?:{SIGNS}\s?)?{CURRENCY}?\s?\.?\d")
BEFORE_SIGNED = re.compile(rf"(?:\d[.,]?|{SIGNS}\s?|[$\u20ac\u00a3\u00a5]\s?|[.(])$|{CURRENCY}\s?$")
CLOSES_FIGURE = re.compile(rf"\d\s?{MAGNITUDE}{{0,2}}$")
AFTER_FIGURE = re.compile(rf"[.,]?\d|\s?{UNIT}")
MEASURED = re.compile(
    r"\d\s?([A-Za-z\u00b5\u03bc]{1,3})(?![A-Za-z])"
)  # the case of a unit is part of it: mW, MW
LATIN = re.compile(r"[a-z0-9]")


def shaped(text: str) -> str:
    """The text in one shape, its case kept."""
    return " ".join(text.translate(FORMS).split())


def _whole(page: str, start: int, end: int) -> bool:
    """Whether the words found stand on their own there: no word and no figure cut at either end."""
    before, words, after = page[max(0, start - 24) : start], page[start:end], page[end : end + 24]
    if before and LATIN.match(before[-1]) and re.match(r"[a-z0-9%$\u20ac\u00a3\u00a5]", words):
        return False
    if after and LATIN.match(after[0]) and LATIN.match(words[-1]):
        return False
    if OPENS_FIGURE.match(words) and BEFORE_SIGNED.search(before):
        return False
    return not (CLOSES_FIGURE.search(words) and AFTER_FIGURE.match(after))


def found(quote: str, page: str, cut: bool = False) -> bool:
    """Whether the page has the passage, whole and in one piece. Where the page was ``cut`` nobody knows
    how its last word or figure goes on, so a passage that runs up to there is not found."""
    said, there = shaped(quote), shaped(page)
    if not said:
        return False
    # Letter for letter, so that a place in the one is the same place in the other.
    words, text = said.translate(CASES), there.translate(CASES)
    at = text.find(words)
    while at >= 0:
        end = at + len(words)
        open_ended = cut and end == len(text)
        if (
            not open_ended
            and _whole(text, at, end)
            and MEASURED.findall(said) == MEASURED.findall(there[at:end])
        ):
            return True
        at = text.find(words, at + 1)
    return False


def verdict(quote: str, texts: list[str] | None, cut: bool) -> str:
    """What comes of looking for the passage: ``texts`` are the page's words as they were read (none:
    it was not fetched), ``cut`` whether the page went on after them."""
    if not texts:
        return UNFETCHED
    if any(found(quote, text, cut) for text in texts):
        return VERIFIED
    return PARTIAL if cut else DIFFERENT
