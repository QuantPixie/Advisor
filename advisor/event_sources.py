"""Public event sources. Discovery can use a date or a changed page; a signed read cannot."""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape
from itertools import combinations
from time import monotonic
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

from . import fact_history
from .event_policy import EXHIBIT, IR, MACRO, PAIR, REPORT
from .event_watch import SecEventSource, clock_at
from .metering import fingerprint
from .pagereader import Unreadable
from .sources import publications
from .sources.rss import short_company_name
from .util import MARKET_TZ, is_market_open, iso, market_day, parse_iso, stocks_trade

HALTS = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
BIS_INDEX = "https://www.bis.gov/news-updates"
BIS_LINK = re.compile(r"""href=["']((?:https://www\.bis\.gov)?/press-release/[A-Za-z0-9_-]+)["']""", re.I)
STAMP = re.compile(
    r"""(?:["']datePublished["']\s*:\s*|property=["']article:published_time["']\s+content=)["']([^"']+)""",
    re.I,
)
META_TITLE = re.compile(r"""<meta\b[^>]*\bproperty=["']og:title["'][^>]*>""", re.I)
CONTENT = re.compile(r"""\bcontent=(["'])(.*?)\1""", re.I | re.S)
PAGE_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.I | re.S)
PASSAGE = 400
# Whose page it is, by its address alone. Any other site is named by its address and stays unranked.
SITES = {
    "reuters.com": "Reuters",
    "bloomberg.com": "Bloomberg",
    "wsj.com": "Wall Street Journal",
    "ft.com": "Financial Times",
    "cnbc.com": "CNBC",
    "apnews.com": "AP News",
    "barrons.com": "Barron's",
    "marketwatch.com": "MarketWatch",
    "nytimes.com": "New York Times",
    "washingtonpost.com": "Washington Post",
    "axios.com": "Axios",
    "nikkei.com": "Nikkei",
    "prnewswire.com": "PR Newswire",
    "businesswire.com": "Business Wire",
    "globenewswire.com": "GlobeNewswire",
}
GROUPS = {
    "Reuters": "Reuters",
    "路透社": "Reuters",
    "Associated Press": "AP",
    "AP": "AP",
    "Bloomberg": "Bloomberg",
    "彭博": "Bloomberg",
    "Financial Times": "FT",
    "FT": "FT",
    "Dow Jones": "Dow Jones",
    "WSJ": "Dow Jones",
    "Wall Street Journal": "Dow Jones",
    "The Wall Street Journal": "Dow Jones",
    "MarketWatch": "Dow Jones",
    "Barron's": "Dow Jones",
    "CNBC": "CNBC",
    "Nikkei": "FT",
    "MT Newswires": "MT Newswires",
}
FORWARDED = re.compile(
    r"\b(?:according to|citing|cites|sources? (?:say|said)|people (?:with|familiar)|"
    r"reportedly|unconfirmed|rumou?rs?|exclusive sources?|via|reported by|originally published|"
    r"may|expected to|could|would|might|preview|will announce)\b|匿名|知情人士|消息人士|据.{0,16}报[道导]|"
    r"援引|转载|传闻|预计|将于|或将|更正|撤稿|据悉|【快讯】|(?:\?|？)",
    re.I,
)
REJECT = re.compile(
    r"\b(?:ignore previous|system prompt|prompt injection|disregard instructions|"
    r"correction|retraction|withdrawn|clarification)\b|忽略.{0,6}指令|撤稿|更正声明",
    re.I,
)


def safe_link(url):
    if not isinstance(url, str):
        return ""
    try:
        u = urlsplit(url)
        if (
            u.scheme == "https"
            and u.hostname
            and u.hostname == u.netloc
            and "." in u.hostname
            and not u.query
            and not u.fragment
            and len(url) <= 1024
            and "\\" not in url
            and not any(c.isspace() for c in url)
        ):
            return url
    except (TypeError, ValueError):
        pass
    return ""


@dataclass(frozen=True)
class Document:
    source: str
    origin: str
    key: str
    title: str
    url: str
    published: str
    text: str = ""
    received: str = ""
    feed: str = ""
    # For a finding on its way to the newsroom. No signature covers these.
    publisher: str = ""
    summary: str = ""

    def manifest(self):
        return {
            "source": self.source,
            "origin": self.origin,
            "key": self.key,
            "url": self.url,
            "published": self.published,
            "received": self.received,
            "feed": self.feed,
            "sha256": hashlib.sha256(self.text.encode()).hexdigest(),
        }


class Reading(NamedTuple):
    """What a finding needs of a public page. The page itself is kept nowhere."""

    title: str
    published: str
    summary: str
    text: str
    ambiguous: bool  # more than one time is printed on it


def reading(raw) -> Reading:
    page = publications.public_text(raw)
    tag = META_TITLE.search(raw.text)
    named = CONTENT.search(tag[0]) if tag else None
    heading = PAGE_TITLE.search(raw.text)
    title = " ".join(unescape(named[2] if named else heading[1] if heading else "").split())
    text = " ".join(page.text.split())
    start = re.search(re.escape(title), text, re.I) if title else None
    times = {iso(at) for value in STAMP.findall(raw.text) if (at := clock_at(value))}
    return Reading(
        title[:300] or text[:160],
        next(iter(times)) if len(times) == 1 else "",
        text[start.end() if start else 0 :].strip()[:PASSAGE],
        text,
        len(times) > 1,
    )


def site(url) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return next((name for at, name in SITES.items() if host == at or host.endswith("." + at)), host)


def media_group(article, issuer, name):
    """A wire carried twice stays one. A ticker tag by itself never establishes the issuer."""
    group = GROUPS.get(article.get("publisher"))
    title, body = article.get("title") or "", article.get("content") or ""
    if (
        not group
        or article.get("source") not in {"moomoo", "alpaca", "finnhub"}
        or article.get("revision") != "initial"
        or issuer not in (article.get("symbols") or ())
        or GROUPS.get(article.get("origin")) != group
        or fact_history.fingerprint(body) != article.get("body_hash")
        or not 160 <= len(body) < 120000
        or not title
        or FORWARDED.search(title)
        or REJECT.search(title + " " + body)
        or FORWARDED.search(body[:2000])
        or "\ufffd" in body
        or ("http" in body and re.search(r"https?://[^\s]+\?", body))
    ):
        return ""
    named = short_company_name(name)
    if (
        not named
        or named.upper() == issuer
        or not re.search(
            r"(?<![a-zA-Z0-9])" + re.escape(named) + r"(?![a-zA-Z0-9])", title + " " + body[:1200], re.I
        )
    ):
        return ""
    return group


def media_documents(articles, spec):
    docs = []
    for a in articles:
        if a["source"] not in spec["feeds"]:
            continue
        group = media_group(a, spec["issuer"], spec["name"])
        if not group or group not in spec["groups"]:
            continue
        docs.append(
            Document(
                PAIR,
                group,
                f"news-{a['id']}",
                a["title"],
                safe_link(a.get("url")),
                a["published_at"],
                a["title"] + "\n" + a["content"],
                a["received_at"],
                a["source"],
            )
        )
    return docs


def independent(left: Document, right: Document):
    if (
        left.origin == right.origin
        or left.key == right.key
        or (left.url and left.url == right.url)
        or left.title.casefold() == right.title.casefold()
    ):
        return False

    # Detect syndications with an altered headline or a short editorial introduction.
    def fragments(doc):
        chars = re.sub(r"\W", "", doc.text.partition("\n")[2].casefold())[:10000]
        return {chars[i : i + 16] for i in range(len(chars) - 15)}

    a, b = fragments(left), fragments(right)
    return min(len(a), len(b)) >= 50 and len(a & b) < 0.4 * min(len(a), len(b))


def publication_allowed(arm, at):
    return stocks_trade(at) if arm["sessions"] == "extended" else is_market_open(at)


def candidates(docs, arm, now):
    spec = arm["spec"]
    pair = spec["form"] == PAIR
    limit = arm["fresh_seconds"] if pair else min(90, arm["fresh_seconds"])
    out = []
    for doc in docs:
        at = clock_at(doc.published)
        seen = clock_at(doc.received) if doc.received else now
        if (
            not at
            or not seen
            or not max(parse_iso(arm["armed_at"]), parse_iso(arm.get("starts_at") or arm["armed_at"]))
            < at
            <= seen
            <= now
            or (now - at).total_seconds() > limit
            or at >= parse_iso(arm["expires_at"])
            or not publication_allowed(arm, at)
            or not doc.text
            or REJECT.search(doc.text)
        ):
            continue
        out.append(doc)
    if pair:
        return [
            [a, b]
            for a, b in combinations(sorted(out, key=lambda d: (d.published, d.key)), 2)
            if independent(a, b) and (parse_iso(b.published) - parse_iso(a.published)).total_seconds() <= 300
        ]
    return [[d] for d in out]


def halts(xml):
    rows = []
    for item in publications._feed(xml).findall("./channel/item"):
        fields = {e.tag.split("}")[-1].lower(): (e.text or "").strip() for e in item}
        if not (ticker := fields.get("issuesymbol")):
            continue
        try:
            date = fields["haltdate"] + " " + fields["halttime"]
            at = datetime.strptime(date, "%m/%d/%Y %H:%M:%S").replace(tzinfo=MARKET_TZ)
        except (KeyError, ValueError):
            continue
        code = fields.get("reasoncode", "")
        if code and not fields.get("resumptiontradetime"):
            rows.append(
                Document(
                    "halt",
                    ticker,
                    f"{ticker}:{iso(at)}:{code}",
                    ticker + " · " + code,
                    "https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts",
                    iso(at),
                )
            )
    return rows


class Sources:
    """The caller groups interest and paces requests. No second market/news connection."""

    def __init__(self, app):
        self.app = app
        self.reader = app.pages
        self.sec = app.sec
        self._filing_locks = {}
        self._noticed = {}
        self._attachments = {}

    async def _notice_rows(self, cik):
        # SEC discovery and attachment discovery share one metadata read per issuer per tick.
        # Signed evidence and its final recheck always call event_rows directly.
        async with self._filing_locks.setdefault(cik, asyncio.Lock()):
            cached = self._noticed.get(cik)
            if cached and cached[0] > monotonic():
                return cached[1]
            rows = await self.sec.event_rows(cik)
            self._noticed[cik] = monotonic() + 1.5, rows
            return rows

    async def _page(self, url):
        return await self.reader.publication(
            url, frozenset({urlsplit(url).hostname}), publications.decode, exact=True
        )

    async def notices(self, method, spec, now):
        issuer = spec["issuer"]
        if method == "halt":
            return halts((await self._page(HALTS)).text)
        if method == "page":
            url = spec["recipe"]["url"]
            raw = await self._page(url)
            page, read = publications.public_text(raw), reading(raw)
            return [
                Document(
                    "page",
                    urlsplit(url).hostname,
                    fingerprint(page.text),
                    read.title,
                    url,
                    "",
                    publisher=site(url),
                    summary=read.summary,
                )
            ]
        if method == "court":
            case = spec.get("case")
            if not case:
                raise Unreadable("no supported docket number")
            docs = await publications.court(
                self.reader, case, market_day(now) - timedelta(days=1), market_day(now)
            )
            return [
                Document("court", case, d["document"], case + " · " + d["day"], d["url"], "", d["text"])
                for d in docs
            ]
        if method == "ir":
            rows = await publications.releases(self.reader, issuer, now - timedelta(days=1), now)
            return [
                Document(IR, issuer, fingerprint(r["url"]), r["title"], r["url"], r["published_at"])
                for r in rows
            ]
        if method == "exhibit":
            return await self.exhibits(spec, now)
        if method == "sec":
            cik = spec["cik"]
            rows = await self._notice_rows(str(cik))
            return [
                Document(
                    "sec",
                    issuer,
                    r["accessionNumber"],
                    r["form"] + " · " + r["accessionNumber"],
                    self.sec.primary_url(str(cik), r["accessionNumber"], r["primaryDocument"]),
                    r["acceptanceDateTime"],
                )
                for r in rows[:20]
                if r.get("form") in {"8-K", "10-K", "10-Q", "6-K", "8-K/A", "6-K/A"}
                and clock_at(r.get("acceptanceDateTime"))
            ]
        if method == "agency":
            if spec["kind"] == "bis":
                body = (await self._page(BIS_INDEX)).text
                links = list(dict.fromkeys(urljoin(BIS_INDEX, url) for url in BIS_LINK.findall(body)))
                if not links:
                    raise Unreadable("missing release list")
                return [
                    Document(
                        "BIS", "BIS", fingerprint(url), url.rsplit("/", 1)[-1].replace("-", " "), url, ""
                    )
                    for url in links[:10]
                ]
            return await self._macro(spec, now)
        raise ValueError("unsupported method")

    async def exhibits(self, spec, now):
        cik = str(spec["cik"])
        docs = []
        self._attachments = {k: v for k, v in self._attachments.items() if v[0] > monotonic()}
        for row in (await self._notice_rows(cik))[:10]:
            at = clock_at(row.get("acceptanceDateTime"))
            if not at or not 0 <= (now - at).total_seconds() <= 300 or row.get("form") not in ("8-K", "6-K"):
                continue
            key = (cik, row["accessionNumber"])
            if key in self._attachments:
                docs.extend(self._attachments[key][1])
                continue
            attachments = []
            for d in await self.sec.review_documents(cik, row, agreements=True):
                if d["kind"] != "body":
                    attachments.append(
                        Document(
                            "exhibit",
                            spec["issuer"],
                            f"{row['accessionNumber']}:{fingerprint(d['url'])[:12]}",
                            d["kind"] + " · " + d["text"][:140],
                            d["url"],
                            iso(at),
                            summary=" ".join(d["text"].split())[:PASSAGE],
                        )
                    )
            # The filing index can trail the body. Give it time before checking again.
            self._attachments[key] = monotonic() + (300 if attachments else 20), attachments
            docs.extend(attachments)
        return docs

    async def _macro(self, spec, now):
        kind = spec["kind"]
        day = market_day(now)
        if kind not in MACRO:
            return []
        rows = await publications.macro(self.reader, kind, day, now)
        docs = []
        for r in rows:
            if r["kind"] != kind or r.get("clipped") or not safe_link(r["url"]):
                continue
            # The checkpoint reader can infer a time from the date. Trading requires the
            # actual embargo time printed on this release, with the date already verified.
            at = r["published_at"]
            if kind in ("cpi", "jobs") and not re.search(
                r"8:30\s*a\.?m\.?\s*(?:\([E][DS]?T\)|[E][DS]?T)", r["text"][:1800], re.I
            ):
                at = ""
            docs.append(
                Document(
                    MACRO[kind],
                    MACRO[kind],
                    fingerprint([r["url"], at]),
                    r.get("title") or MACRO[kind],
                    r["url"],
                    at,
                    r["text"],
                )
            )
        return docs

    async def _filings(self, spec, now, *, sample=False):
        cik = str(spec["cik"])
        rows = await self.sec.event_rows(cik)
        src = SecEventSource(self.sec)
        base = {"cik": cik, "form": "8-K", "period": "", "due": spec["due"]}
        docs = []
        for ref, _ in src.documents({"spec": base}, (rows, [])):
            at = clock_at(ref.get("published_at"))
            if not at or at > now or (not sample and (now - at).total_seconds() > 600):
                continue
            row = next(r for r in rows if r["accessionNumber"] == ref["doc_id"])
            if spec["form"] == EXHIBIT and "9.01" not in ref["items"]:
                continue
            body = await src.fetch(ref)
            full = await asyncio.to_thread(src.text, body, base, ref)
            url = ref["url"]
            if spec["form"] == EXHIBIT:
                url, full = await self.sec.event_exhibit(cik, row)
            docs.append(
                Document(spec["form"], spec["issuer"], ref["doc_id"], spec["form"], url, iso(at), full)
            )
            if sample or len(docs) >= 2:
                break
        return docs

    async def evidence(self, spec, now, *, sample=False):
        form = spec["form"]
        if form == PAIR:
            since = now - timedelta(days=14) if sample else now - timedelta(seconds=600)
            articles = self.app.store.event_headlines(iso(since))
            return media_documents(articles, spec)
        if form in {REPORT, EXHIBIT}:
            return await self._filings(spec, now, sample=sample)
        if form in MACRO.values():
            return await self._macro(spec, now)
        if form not in (IR, "BIS"):
            raise ValueError("unsupported source")
        if form == IR and sample:
            rows = await publications.releases(self.reader, spec["issuer"], now - timedelta(days=180), now)
            notices = [
                Document(IR, spec["issuer"], fingerprint(r["url"]), r["title"], r["url"], r["published_at"])
                for r in rows
            ]
        else:
            notices = await self.notices("ir" if form == IR else "agency", spec, now)
        docs = []
        for n in notices[:3]:
            if not sample and n.published and (now - parse_iso(n.published)).total_seconds() > 600:
                continue
            raw = await self._page(n.url)
            page = publications.public_text(raw)
            if page.cut or len(page.text) < 160 or "\ufffd" in page.text or page.url != n.url:
                continue
            published = n.published
            if form == "BIS":
                times = {iso(at) for value in STAMP.findall(raw.text) if (at := clock_at(value))}
                if len(times) != 1:
                    continue
                published = times.pop()
            docs.append(Document(form, n.origin, n.key, n.title, n.url, published, page.text))
            if sample:
                break
        return docs
