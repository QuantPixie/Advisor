"""Identify SEC civil litigation releases without accepting links supplied by a model."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, time
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree

from ..util import MARKET_TZ, iso, market_day

LITIGATION_ROOT = "https://www.sec.gov/enforcement-litigation/litigation-releases"
LITIGATION_RSS = f"{LITIGATION_ROOT}/rss"
MAX_LITIGATION_BYTES = 2_000_000

_DOC = re.compile(r"LR-([1-9][0-9]{2,6})")
_RELEASE = re.compile(r"Litigation Release No\. ([1-9][0-9]{2,6})\s*/\s*(.+)", re.I)
_CAPTION = re.compile(
    r"^(?:(?:U\.S\. )?Securities and Exchange Commission|SEC) v\. (?P<parties>.+?)"
    r",?\s+(?:(?:Civil|Civ\.)\s+(?:Action\s+)?)?(?:Case\s+)?No\.?\s+(?P<docket>\d[\w:.-]+)(?=\s|$)",
    re.I,
)
_BODY_STOPS = {"resources", "return to top", "about the sec"}
_SUFFIXES = {
    "corporation": "corp",
    "incorporated": "inc",
    "limited": "ltd",
    "company": "co",
}
_LEGAL_SUFFIX = r"(?:corporation|corp|incorporated|inc|limited|ltd|company|co|llc|llp|lp|plc)\b"
_PARTY_BOUNDARY = re.compile(rf";|,(?!\s*{_LEGAL_SUFFIX})", re.I)


def litigation_url(doc_id: str) -> str:
    """One canonical SEC article. A feed, URL or other publisher cannot substitute for it."""
    if not isinstance(doc_id, str) or not _DOC.fullmatch(doc_id):
        raise ValueError("Invalid SEC litigation release number")
    return f"{LITIGATION_ROOT}/{doc_id.lower()}"


def litigation_rows(body: bytes) -> list[dict[str, str]]:
    """Keep records with exact publication timestamps from the official feed."""
    if not 0 < len(body) <= MAX_LITIGATION_BYTES:
        raise ValueError("Missing or oversized SEC litigation feed")
    try:
        # The SEC RSS is UTF-8. No DTD or entity definitions are needed to read its records.
        xml = body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
            raise ValueError("Unsupported SEC litigation feed declaration")
        channel = ElementTree.fromstring(xml).find("./channel")
        if channel is None:
            raise ValueError("Missing SEC litigation feed channel")
    except (UnicodeError, ElementTree.ParseError) as error:
        raise ValueError("Unreadable SEC litigation feed") from error
    found, conflict = {}, set()
    for item in channel.findall("item"):
        url = (item.findtext("link") or "").strip()
        if url.startswith("/enforcement-litigation/litigation-releases/"):
            url = "https://www.sec.gov" + url
        label = url.rsplit("/", 1)[-1]
        doc_id = label.upper()
        if not _DOC.fullmatch(doc_id) or url != litigation_url(doc_id):
            continue
        title = " ".join((item.findtext("title") or "").split())
        raw = item.findtext("pubDate") or ""
        if not title or not re.search(r"\b\d{1,2}:\d{2}:\d{2}\b", raw):
            continue
        try:
            moment = parsedate_to_datetime(raw)
            if moment.utcoffset() is None:
                continue
            # Some feeds fill a date-only timestamp with midnight. Such a value cannot authorize
            # a time-sensitive order. Actual midnight releases are conservatively skipped as well.
            if moment.time() == time() or moment.astimezone(MARKET_TZ).time() == time():
                continue
            row = {
                "doc_id": doc_id,
                "url": url,
                "title": title,
                "published_at": iso(moment),
                "filed_on": market_day(moment).isoformat(),
            }
        except (ValueError, TypeError, OverflowError):
            continue
        if doc_id in found and found[doc_id] != row:
            conflict.add(doc_id)
        found[doc_id] = row
    if not found.keys() - conflict:
        raise ValueError("No verifiable SEC litigation release publication times")
    return sorted(
        (row for doc_id, row in found.items() if doc_id not in conflict),
        key=lambda row: (row["published_at"], row["doc_id"]),
        reverse=True,
    )


class _VisibleText(HTMLParser):
    """Keep complete visible blocks so case captions and quotations are distinguishable."""

    _BLOCKS = frozenset({"br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "p", "section"})
    _VOID = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.hidden = 0
        self.text: list[str] = []
        self.ended = set()

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOCKS and not self.hidden:
            self.text.append("\n")
        if tag in self._VOID:
            return
        attrs = dict(attrs)
        hidden = (
            tag in {"head", "script", "style", "template", "noscript", "iframe", "svg"}
            or "hidden" in attrs
            or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style") or "", re.I))
        )
        self.hidden += hidden
        self.stack.append((tag, hidden))

    def handle_endtag(self, tag):
        if tag in {"body", "html"}:
            self.ended.add(tag)
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                self.hidden -= sum(hidden for _, hidden in self.stack[index:])
                del self.stack[index:]
                break
        if tag in self._BLOCKS and not self.hidden:
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data.replace("\n", " "))


def _release_day(value: str) -> str:
    for pattern in ("%B %d, %Y", "%b. %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    return ""


def litigation_text(body: bytes, doc_id: str, filed_on: str) -> str:
    """Read the numbered, dated civil case caption and substantive text of the release."""
    litigation_url(doc_id)
    if not 0 < len(body) <= MAX_LITIGATION_BYTES:
        raise ValueError("Missing or oversized SEC litigation release")
    parser = _VisibleText()
    try:
        parser.feed(body.decode("utf-8-sig"))
        parser.close()
    except UnicodeError as error:
        raise ValueError("Unreadable SEC litigation release") from error
    if parser.ended != {"body", "html"}:
        raise ValueError("Incomplete SEC litigation release")
    lines = [" ".join(block.split()) for block in "".join(parser.text).splitlines() if block.strip()]
    headers = [(index, match) for index, line in enumerate(lines) if (match := _RELEASE.fullmatch(line))]
    if len(headers) != 1:
        raise ValueError("Missing or ambiguous SEC litigation release label")
    index, header = headers[0]
    if (
        index < 1
        or lines[index - 1].casefold() != "u.s. securities and exchange commission"
        or doc_id != "LR-" + header[1]
        or not filed_on
        or filed_on != _release_day(header[2])
    ):
        raise ValueError("Wrong SEC litigation release number or date")
    tail = lines[index + 1 :]
    end = next((i for i, line in enumerate(tail) if line.casefold() in _BODY_STOPS), None)
    if end is None or end < 2 or not _CAPTION.match(tail[0]) or len(" ".join(tail[1:end])) < 80:
        raise ValueError("Missing case caption or substantive SEC litigation release body")
    return "\n".join(lines[index : index + end + 1])


def _company_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold().strip(" ,.;")
    normalized = re.sub(rf",\s*(?={_LEGAL_SUFFIX})", " ", normalized)
    normalized = re.sub(
        rf"\b({_LEGAL_SUFFIX})\.?(?=\s|$)",
        lambda match: _SUFFIXES.get(match[1], match[1]),
        normalized,
    )
    return " ".join(normalized.split())


def names_issuer(text: str, issuer: str) -> bool:
    """Match the legal name in a release title or court party list, not a ticker or substring."""
    if not isinstance(text, str) or not isinstance(issuer, str):
        return False
    company = _company_name(issuer)
    if not company or not re.search(r"[a-z]{3}", company):
        return False

    def exact(party):
        current = re.split(r"\s+(?:f/k/a|a/k/a|d/b/a|formerly known as)\s+", party, maxsplit=1, flags=re.I)[0]
        return _company_name(current) == company

    for party in [text, *_PARTY_BOUNDARY.split(text)]:
        if exact(party):
            return True
        # After a full corporate name, "and" can also be a party separator. An arbitrary "and"
        # inside a name is ambiguous (e.g. Johnson and Johnson Inc. versus Johnson Inc.).
        first = re.match(rf"^(.+?\b{_LEGAL_SUFFIX}\.?)\s+and\s+", party.strip(), flags=re.I)
        if first and (exact(first[1]) or exact(party.strip()[first.end() :])):
            return True
    return False


def defendant(full: str, issuer: str) -> bool:
    """Find the named legal entity on the defendant side of the verified caption."""
    lines = full.splitlines()
    caption = _CAPTION.match(lines[1]) if len(lines) >= 2 and _RELEASE.fullmatch(lines[0]) else None
    if not caption:
        return False
    parties = caption["parties"]
    if re.search(r"\brelief defendants?\b", parties, re.I):
        # A relief defendant may hold funds without being charged. Only the separately labelled
        # defendants in an unambiguous caption can establish the issuer's identity in this case.
        proper = re.match(r"^(.+?),\s*defendants?\b", parties, re.I)
        if not proper:
            return False
        parties = proper[1]
    return names_issuer(parties, issuer)
