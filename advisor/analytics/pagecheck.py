"""Whether a passage copied from a web page is on that page, word for word, as it was fetched here.

Only the shape of the text may differ: spacing, typographic quotation marks, upper and lower case, and
full-width forms of the same character. A figure is part of what is quoted: its digits, sign, decimal
point, percent sign, currency and unit have to be the page's own, and a passage may not begin or end
inside one ("5%" is not found in "-5%" or in "15%", nor "234" in "1 234", nor "40" in "40 MW"), nor
inside a range ("5%" is not found in "5% to 10%"). Two sentences put together are found only where the
page has them together. A match says the words are there. It says nothing of whether they are true.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

VERIFIED, UNFETCHED, PARTIAL, DIFFERENT = "page", "unfetched", "partial", "different"
# Full-width ASCII, its signs of currency and the ideographic space, each to the character it is a form of;
# not Unicode's whole compatibility table, which would read "10\u00b2" as "102".
FORMS = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
FORMS |= {0x3000: " ", 0xFFE0: "\u00a2", 0xFFE1: "\u00a3", 0xFFE5: "\u00a5"}
FORMS |= {ord(mark): '"' for mark in "\u201c\u201d\u201e"} | {ord(mark): "'" for mark in "\u2018\u2019\u201a"}
FORMS |= dict.fromkeys((0x00AD, 0x200B, 0xFEFF, 0x2060))  # characters nobody sees
CASES = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}
SIGNS = r"[-+\u2212\u2013\u2014\u00b1~\u2248<>\u2264\u2265\u8d1f]"
# Codes of currencies as a page writes them. TRY is left to its capitals, being a word as well.
CODES = (
    "usd|eur|gbp|jpy|cny|cnh|rmb|hkd|twd|ntd|krw|sgd|cad|aud|nzd|chf|sek|nok|dkk|isk|pln|czk|huf|ron|bgn"
    "|rub|uah|kzt|ils|aed|sar|qar|kwd|bhd|omr|jod|egp|zar|ngn|kes|mad|inr|pkr|lkr|bdt|idr|myr|php|thb|vnd"
    "|brl|mxn|clp|cop|ars|pen|uyu"
)
SYMBOLS = r"$\u00a2\u00a3\u00a5\u0e3f\u20a0-\u20cf"
CURRENCY = (
    rf"(?:[{SYMBOLS}]|\b(?:{CODES}|kr|rm|rs\.?)"
    r"|\u7f8e\u5143|\u4eba\u6c11\u5e01|\u6e2f\u5143|\u6b27\u5143|\u65e5\u5143)"
)
MAGNITUDE = r"(?:thousand|million|billion|trillion|bn|mn|[kmbt]\b|[\u5341\u767e\u5343\u4e07\u4ebf])"
MEASURES = (  # by their short names, and the longer ones a figure is most often given in
    r"[kmgt]?wh?|[kmgt]?hz|[kmgtp]?i?b(?:ps|/s)?|[numck]?m|[mk]?g|[mk]?l|[kmg]?pa|[mk]?v|[mk]a|kj|mj|kt|mt"
    r"|nits|lbs?|oz|ft|sq|mi|mph|bbl|boe|mcf|mmcf|bcf|mmbtu|btu|x|pp|ppts?|pts?|bpd|teu|kva|mva"
    r"|(?:mega|giga|kilo|tera)?watts?(?:-hours?)?|tons?|tonnes?|barrels?|ounces?|pounds?|feet|miles?"
    r"|(?:kilo|centi|milli|nano)?(?:met(?:er|re)|gram)s?|lit(?:er|re)s?|acres?|hectares?|points?|times"
    r"|seconds?|minutes?|hours?|days?|weeks?|months?|quarters?|years?|shares?|percentage|per|an?\s(?:share|year)"
)
MONEY = (
    r"(?:(?:u\.?s\.?|american|canadian|australian|new zealand|hong kong|singapore|taiwan) dollars?"
    r"|dollars?|cents?|euros?|sterling|yen|yuan|renminbi|won|rupees?|francs?|pesos?|reais|rubles?|kron[aeo]r?"
    rf"|{CODES}|try)(?![a-z])"
)
UNIT = (
    rf"(?:[%\u2030\u00b0\u00b2\u00b3\u2032\u2033\u00d7/{SYMBOLS}]|percent|per cent|basis points?|bps?\b"
    rf"|{MAGNITUDE}|{MONEY}|(?:{MEASURES})(?![a-z]))"
)
# A quotation that begins with a figure, and what in front of it on the page would have been part of it.
OPENS_FIGURE = re.compile(rf"(?:{SIGNS}\s?|\(\s?)*{CURRENCY}?\s?\.?\d")
BEFORE_SIGNED = re.compile(
    rf"(?:\d[.,']?|{SIGNS}\s?|\b(?:minus|negative)\s|\.|\(\s?|{CURRENCY}\s?)$|\btry\s?$"
)
CLOSES_FIGURE = re.compile(rf"\d\s?{MAGNITUDE}{{0,2}}(?:\s?\))?$")
# What goes on with it: more digits, the far end of a range, a unit, or any Chinese word, since one that
# follows a figure is nearly always its measure.
AFTER_FIGURE = re.compile(
    rf"[.,']?\d|\s?[-\u2013\u2014~]\s?{CURRENCY}?\s?\d|-[a-z]|\s?\)?\s?{UNIT}|\s?[\u4e00-\u9fff]"
)
# The same figure with its thousands set apart by a space: "1 234" is neither 1 nor 234.
GROUP_BEFORE = re.compile(r"(?:^|[^\w.,'])\d{1,3}(?: \d{3})* $")
GROUP_OPENS = re.compile(r"\d{3}(?!\d)")
GROUP_CLOSES = re.compile(r"(?:^|[^\w.,'])\d{1,3}(?: \d{3})*$")
GROUP_AFTER = re.compile(r" \d{3}(?!\d)")
# A range: two figures of one measure, joined. A dash with a space in front of it only is the sign of the
# second figure, and a long one between spaces is punctuation.
NUMBER = r"\d+(?:[.,]\d+)*"
DASH = r"[-\u2010-\u2013\u2212~\u301c]"
ABOUT = r"(?:(?:about|around|nearly|almost|roughly|approximately) |[\u7ea6\u8fd1]\s?)?"
JOIN = (
    rf"(?:{DASH}\s?|\s{DASH}\s|[\u2014\u2015]|(?P<to> to )| (?:up to|through) |\s?[\u81f3\u5230]\s?"
    r"|(?P<pair> and |\s?[\u548c\u4e0e]\s?))"
)


def _end(name: str, more: str) -> str:
    """One end of a range. A measure in Chinese is any short word."""
    coin = rf"(?:{SIGNS}\s?)?(?:(?P<{name}_coin>{CURRENCY})\s?)?(?:{SIGNS}\s?)?"
    return rf"{coin}(?P<{name}>{NUMBER})(?P<{name}_of>(?:\s?{UNIT}){{0,3}}[\u4e00-\u9fff]{{0,3}}{more})"


RANGE = re.compile(rf"(?<![a-z0-9_.,]){_end('low', '?')}{JOIN}{ABOUT}{_end('top', '')}")
YEAR = re.compile(r"(?:19|20)\d\d")
# What has moved by one amount "to" another came to that other: "rose $5 million to $90 million".
MOVED = re.compile(
    r"\b(?:rose|grew|increased|climbed|gained|jumped|surged|added|advanced|expanded|up"
    rf"|fell|declined|dropped|decreased|slid|slipped|lost|shrank|down)(?: by)? {ABOUT}$"
)
MEASURED = re.compile(
    r"\d\s?([A-Za-z\u00b5\u03bc]{1,3})(?![A-Za-z])"
)  # the case of a unit is part of it: mW, MW
LATIN = re.compile(r"[a-z0-9]")


def shaped(text: str) -> str:
    """The text in one shape, its case kept."""
    return " ".join(text.translate(FORMS).split())


def _measure(coin: str | None, of: str) -> str:
    """What a figure is of, however large: "$" of "$5 million", "%" of "5 percent"."""
    named = re.sub(r"per ?cent(?![a-z])", "%", of)
    return (coin or "") + re.sub(rf"{MAGNITUDE}|\s", "", named)


def _ranges(text: str) -> Iterator[tuple[int, int]]:
    """Where in the text a range begins, and where the figure at its far end is over."""
    for one in RANGE.finditer(text):
        part, before, after = one.groupdict(), text[: one.start()], text[one.end("top") :]
        low, top = (_measure(part[f"{end}_coin"], part[f"{end}_of"]) for end in ("low", "top"))
        if part["pair"] and not (
            re.search(rf"\bbetween {ABOUT}$", before)
            or re.match(r"[^,.\u3002\uff0c]{0,8}\u4e4b\u95f4", after)
        ):
            continue  # "and" joins two figures of any kind
        if not (top.startswith(low) or (part["low_coin"] and not top)):
            continue  # "rose 5% to $4.6 billion"
        if not low and YEAR.fullmatch(part["low"]) and (top or not YEAR.fullmatch(part["top"])):
            continue  # "from 3 million in 2025 to 5 million"
        if part["to"] and low != "%" and MOVED.search(before):
            continue
        yield one.start(), one.end("top")


def _whole(page: str, start: int, end: int) -> bool:
    """Whether the words found stand on their own there: no word, figure or range cut at either end."""
    before, words, after = page[max(0, start - 32) : start], page[start:end], page[end : end + 32]
    for edge in (start, end):
        near = max(0, edge - 80)
        if any(first < edge - near < last for first, last in _ranges(page[near : edge + 80])):
            return False
    if before and LATIN.match(before[-1]) and re.match(rf"[a-z0-9%{SYMBOLS}]", words):
        return False
    if after and LATIN.match(after[0]) and LATIN.match(words[-1]):
        return False
    if OPENS_FIGURE.match(words) and BEFORE_SIGNED.search(before):
        return False
    if GROUP_OPENS.match(words) and GROUP_BEFORE.search(before):
        return False
    if GROUP_CLOSES.search(words) and GROUP_AFTER.match(after):
        return False
    return not (CLOSES_FIGURE.search(words) and AFTER_FIGURE.match(after))


def found(quote: str, page: str) -> bool:
    """Whether the page has the passage, whole and in one piece."""
    said, there = shaped(quote), shaped(page)
    if not said:
        return False
    # Letter for letter, so that a place in the one is the same place in the other.
    words, text = said.translate(CASES), there.translate(CASES)
    at = text.find(words)
    while at >= 0:
        end = at + len(words)
        if _whole(text, at, end) and MEASURED.findall(said) == MEASURED.findall(there[at:end]):
            return True
        at = text.find(words, at + 1)
    return False


def verdict(quote: str, page: str | None, cut: bool) -> str:
    """What comes of looking for the passage: ``page`` is the words of the page alone, without where its
    links lead (none: it was not fetched). A page that was ``cut`` settles nothing either way: what
    followed may qualify or correct the passage."""
    if page is None:
        return UNFETCHED
    if cut:
        return PARTIAL
    return VERIFIED if found(quote, page) else DIFFERENT
