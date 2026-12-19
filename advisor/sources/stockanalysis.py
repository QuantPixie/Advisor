"""Read one public Quartr call for an earnings question, through the research page reader.

Only the symbol and the fiscal quarter already verified on the release may select a page.
No arbitrary search results, login, private APIs, recording downloads or bulk collection.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser

from ..analytics import checkpoints
from ..analytics.disclosures import QA_END, QA_START, compact, conference, executive, report_period, turn
from ..pagereader import PAGE_CHARS, USER_AGENT, PageReader, Unreadable
from . import publications
from .rss import short_company_name

HOST = "stockanalysis.com"
ORIGIN = "https://" + HOST
SOURCE = "Stock Analysis · Quartr"
ROBOTS = ORIGIN + "/robots.txt"


class Unverified(Unreadable):
    """The requested call cannot be uniquely identified or is not visibly complete."""


_GAP = re.compile(
    r"\b(?:inaudible|unintelligible|indiscernible|omitted|redacted|missing audio|"
    r"audio (?:gap|unavailable)|transcript (?:truncated|excerpt)|sign in to (?:read|continue))\b"
    r"|\[(?:technical difficulty|technical difficulties|audio cut|foreign language|untranslated)"
    r"|\.{3}|…|\ufffd",
    re.I,
)


def supported(symbol: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{1,5}", symbol))


async def _page(reader: PageReader, url: str) -> str:
    page = await reader.publication(url, frozenset({HOST}), publications.decode, exact=True)
    if page.cut or page.url != url:
        raise Unreadable("incomplete page")
    return page.text


async def policy(reader: PageReader) -> RobotFileParser:
    text = await _page(reader, ROBOTS)
    # Fail closed if the publisher changes to rules this simple reader cannot implement.
    if (
        len(text) > 100_000
        or not re.search(r"(?im)^\s*user-agent:\s*\*\s*$", text)
        or re.search(r"(?im)^\s*(?:dis)?allow:\s*[^#\n]*[*$]|<html\b", text)
    ):
        raise Unreadable("unrecognized access policy")
    rules = RobotFileParser(ROBOTS)
    rules.parse(text.splitlines())
    if rules.crawl_delay(USER_AGENT) or rules.request_rate(USER_AGENT):
        raise Unreadable("unsupported rate policy")
    return rules


class _Index(HTMLParser):
    """A post-earnings analyst call can have exactly the same title and date."""

    def __init__(self, prefix: str, period: str):
        super().__init__()
        self.main = re.compile(rf"{re.escape(prefix)}[0-9]{{1,12}}-q{period[-1]}-{period[:4]}/")
        self.paths: set[str] = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a" and self.main.fullmatch(path := dict(attrs).get("href") or ""):
            self.paths.add(path)


class _Transcript(HTMLParser):
    """Read only the visible Full transcript article. Keep the speaker and role on each turn.

    Within the article each child is a complete turn with one name, an optional job title,
    then one or more paragraphs. Never merge across speakers or take the page summary.
    """

    def __init__(self):
        super().__init__()
        self.headings: list[str] = []
        self.days: list[str] = []
        self.credit = False
        self._outside = ""
        self._words: list[str] = []
        self._stack: list[str] = []
        self._labels: list[str] = []
        self._paragraphs: list[str] = []
        self.closed = False
        self.turns: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if not self._stack:
            if tag == "div" and a.get("role") == "article" and a.get("aria-label") == "Full transcript":
                if self.closed or "hidden" in a or a.get("aria-hidden") == "true":
                    raise ValueError("ambiguous article")
                self._outside = ""
                self._stack.append(tag)
            elif tag in ("title", "h1") or (tag == "p" and self.headings and not self.closed):
                self._outside, self._words = tag, []
            elif tag == "a" and self.closed and (a.get("href") or "").split("?")[0] == "https://quartr.com/":
                self._outside, self._words = tag, []
            return
        if "hidden" in a or a.get("aria-hidden") == "true":
            raise ValueError("hidden text")
        match self._stack:
            case ["div"] if tag == "div":
                self._labels, self._paragraphs = [], []
            case ["div", "div"] if tag in ("div", "p"):
                self._words = []
            case ["div", "div", "p"] if tag == "span" and a.get("class") == "transcript-sentence":
                pass
            case _:
                raise ValueError("unexpected transcript layout")
        self._stack.append(tag)

    def handle_data(self, data):
        if len(self._stack) >= 3 or (not self._stack and self._outside):
            self._words.append(data)
        elif self._stack and data.strip():
            raise ValueError("unattributed body")

    def handle_endtag(self, tag):
        if not self._stack:
            if tag != self._outside:
                return
            value = compact("".join(self._words))
            if tag in ("title", "h1"):
                self.headings.append(value)
            elif tag == "p" and re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}, 20\d\d", value):
                self.days.append(value)
            elif tag == "a" and value == "Quartr":
                self.credit = True
            self._outside = ""
            return
        if tag != self._stack.pop():
            raise ValueError("mismatched transcript tag")
        if len(self._stack) == 2:
            value = compact("".join(self._words))
            if not value or (tag == "div" and self._paragraphs):
                raise ValueError("unreadable speaker or paragraph")
            (self._labels if tag == "div" else self._paragraphs).append(value)
        elif len(self._stack) == 1:
            if len(self._labels) not in (1, 2) or not self._paragraphs:
                raise ValueError("incomplete turn")
            role = self._labels[1] if len(self._labels) == 2 else ""
            self.turns.append((self._labels[0], role, " ".join(self._paragraphs)))
        elif not self._stack:
            self.closed = True


_THANKS = re.compile(
    r"(?:thanks|thank you)(?: (?:very much|so much))?"
    r"(?: for (?:all )?(?:the|your) (?:details|color|clarification|question))?",
    re.I,
)
_ACKNOWLEDGEMENT = re.compile(
    r"ok(?:ay)?|all right|got it|(?:that(?:'s| is) )?(?:great|perfect|fantastic)",
    re.I,
)


def _courtesy(text: str, names: set[str]) -> bool:
    """Keep the words in the transcript but never count bare thanks as a question or an answer."""
    if len(text) > 120 or "thank" not in text.lower():
        return False
    words, _, addressee = text.rstrip("!.").rpartition(", ")
    if (addressee in names or addressee.lower() in {"guys", "everyone", "team"}) and _THANKS.fullmatch(words):
        return True
    # A short response can have multiple sentences. Reject any extra clause or question.
    return all(
        _THANKS.fullmatch(part) or _ACKNOWLEDGEMENT.fullmatch(part)
        for part in re.split(r"[.!,] *", text.rstrip(".!, "))
        if part
    )


def parse(html: str, issuer: str, name: str, period: str, released: date, today: date) -> dict | None:
    """Require the right company, fiscal period and session, complete exchanges and sign-off."""
    if not supported(issuer) or not re.fullmatch(r"20\d\dQ[1-4]", period):
        return None
    doc = _Transcript()
    try:
        doc.feed(html)
        doc.close()
        if len(doc.days) != 1:
            return None
        day = datetime.strptime(doc.days[0], "%b %d, %Y").date()
    except ValueError:
        return None
    if (
        not doc.closed
        or not doc.credit
        or len(doc.headings) != 2
        or not released <= day <= min(today, released + timedelta(days=1))
        or not doc.turns
    ):
        return None
    title, heading = doc.headings
    quarter = f"Q{period[-1]} {period[:4]}"
    if heading != f"Earnings Call: {quarter}" or not re.fullmatch(
        rf".{{1,140}} \({issuer}\) {quarter} Earnings Call Transcript(?: & Audio)?", title
    ):
        return None
    alias = checkpoints.ISSUERS.get("GOOGL" if issuer == "GOOG" else issuer)
    company = short_company_name(name)
    if not alias and len(company) < 3:
        return None
    identity = re.compile(r"(?<!\w)(?:" + (alias or re.escape(company)) + r")(?!\w)", re.I)
    opening = " ".join(parts[2] for parts in doc.turns[:2])[:1700]
    if (
        not identity.search(title.split("(")[0])
        or not identity.search(opening)
        or report_period(opening) != period
        or re.search(r"post[- ]?(?:earnings|call)|analyst (?:call|session)|follow[- ]up call", opening, re.I)
    ):
        return None
    lines = []
    names = {speaker.split()[0].rstrip(".") for speaker, _, _ in doc.turns if speaker != "Operator"}
    rounds = 0
    prepared = asked = answered = closed = False
    for speaker, role, body in doc.turns:
        header = f"{speaker} ({role})" if role else speaker
        line = f"{header}: {body}"
        if turn(line) != (header, body) or _GAP.search(body):
            return None
        # Bank titles occasionally say VP or president. Never let those count as the issuer.
        if executive(header) and not identity.search(role):
            return None
        if rounds and speaker == "Operator" and QA_END.search(body):
            # The handoff to closing remarks can itself say "question and answer
            # session". It cannot start a new exchange or repair an unanswered one.
            if not answered:
                return None
            closed = True
        elif speaker == "Operator" and lines and QA_START.search(body):
            if closed or not prepared or (rounds and not answered):
                return None
            rounds += 1
            asked = answered = False
        elif not rounds and executive(header):
            prepared = True
        elif rounds and speaker != "Operator" and not _courtesy(body, names):
            if executive(header):
                if asked and not closed:
                    answered = True
            elif "analyst" in role.lower() or "?" in body:
                if closed:
                    return None
                asked = True
                answered = False
        lines.append(line)
    text = "\n".join(lines)
    if (
        len(text) > PAGE_CHARS
        or not answered
        or doc.turns[-1][0] != "Operator"
        or not re.search("conclud|disconnect", doc.turns[-1][2], re.I)
        or conference(text, False) != "call"
    ):
        return None
    return {
        "text": text,
        "day": day.isoformat(),
        "turns": len(lines),
        "qa_rounds": rounds,
        "third_party": True,
    }


async def transcript(
    reader: PageReader,
    rules: RobotFileParser,
    issuer: str,
    name: str,
    period: str,
    released: date,
    today: date,
    *,
    permitted: Callable[[], bool],
) -> dict | None:
    """Follow at most one canonical primary-session link. Never read the post-call by title."""
    if not supported(issuer) or not re.fullmatch(r"20\d\dQ[1-4]", period):
        raise Unreadable("unsupported call")
    prefix = f"/stocks/{issuer.lower()}/transcripts/"

    async def fetch(path: str) -> str:
        url = ORIGIN + path
        if not permitted() or not rules.can_fetch(USER_AGENT, url):
            raise Unreadable("publisher policy")
        return await _page(reader, url)

    links = _Index(prefix, period)
    links.feed(await fetch(prefix))
    links.close()
    if not links.paths:
        return None
    if len(links.paths) != 1:
        raise Unverified("ambiguous call")
    path = links.paths.pop()
    result = parse(await fetch(path), issuer, name, period, released, today)
    if not result:
        raise Unverified("incomplete or mismatched call")
    return {**result, "url": ORIGIN + path}
