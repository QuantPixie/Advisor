"""On-demand research for a plan event. No brokerage, order or signed-disclosure interface."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

from . import roles, wording
from .analytics import checkpoints, market_checks, position_checks, quarterly
from .analytics.disclosures import Bundle, compact, conference, digest, inflation_field, report_period
from .call_source import CallSource
from .pagereader import Unreadable
from .quarter_evidence import QuarterReader
from .sources import SourceError, execution_quotes, publications, stockanalysis
from .sources.alphavantage import AlphaVantage
from .sources.moomoo import _pdf_links
from .sources.rss import short_company_name
from .util import ARTICLE_CHARS, MARKET_TZ, finite, iso, market_day, parse_iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

MACRO = {"pce", "cpi", "jobs", "fed", "minutes"}
EARNINGS = re.compile(
    r"reports? (?:record |quarterly )?.*?results|financial results|earnings release"
    r"|announces? (?:first|second|third|fourth) quarter (?:and (?:fiscal )?year )?20\d\d results\b"
    r"|业绩公告|季度业绩|季度财报",
    re.I,
)
CALL = re.compile(r"transcript|earnings call|conference call|电话会|业绩会|业绩说明会|电话会议|实录", re.I)
OFFICIAL_ONLY = re.compile(
    r"(?:仅|只|限|必须|须由).{0,12}(?:发行人|公司发布|公司官网|官网|官方|一手来源)"
    r"|(?:官网|官方|公司发布的?)(?:的|完整|主场|电话会|英文|问答|原文)*(?:实录|逐字稿|转录|问答)"
    r"|(?:不接受|不得|不可|禁止|排除).{0,6}(?:第三方|转录)"
    r"|(?:only|exclusively|require[ds]?|must).{0,25}\b(?:official|issuer|company|first.party)\b"
    r"|\b(?:official|issuer.published|company.published)\b.{0,24}\b(?:transcript|Q&A)\b"
    r"|(?:no|exclude|without)\s+third.party"
    r"|\b(?:do not|must not|cannot|never) (?:use|accept|rely on) (?:a |any )?third[- ]party\b"
    r"|\b(?:issuer|company|first[- ]party) (?:sources?|publications?|transcripts?) only\b",
    re.I,
)
REMARKS = re.compile(r"prepared remarks|presentation slides|prepared comments|发言稿|演示文稿", re.I)
FILINGS = {
    "8-K",
    "8-K/A",
    "6-K",
    "10-K",
    "10-Q",
    "S-1",
    "S-3",
    "S-3ASR",
    "424B3",
    "424B5",
    "497",
    "497K",
    "485BPOS",
    "N-1A",
}
EXPECTED = (SourceError, Unreadable, TimeoutError, ValueError, TypeError, KeyError, OverflowError, OSError)
MACRO_TITLES = {
    "pce": r"核心.*PCE|core.*(?:PCE|personal consumption)",
    "cpi": r"核心.*CPI|核心.*消费者物价|core.*(?:CPI|consumer price)",
    "jobs": r"非农|失业率|nonfarm|unemployment",
    "fed": r"利率决议|联邦基金利率|fed funds|interest rate decision",
}


def actual_release(title: str) -> bool:
    return bool(
        EARNINGS.search(title)
        and not re.search(
            r"announce.{0,40}(?:date|schedule)|to report|to announce|will report|preview"
            r"|预告|定于|将于|预计披露",
            title,
            re.I,
        )
    )


DISTRICT = re.compile(r"罗[德得]岛|Rhode Island|D\.R\.I\.", re.I)


def case_number(point: dict) -> str:
    text = checkpoints.criteria(point)
    if not DISTRICT.search(text):
        return ""
    numbers = set(re.findall(r"(?<!\d)\d+:\d{2}-cv-\d{4,5}(?!\d)", text.lower()))
    if len(numbers) == 1 and (number := numbers.pop()).startswith("1:"):
        return number
    return ""


def parties(point: dict) -> tuple[str, ...]:
    """A narrow search of the local copy of the opinions index. Never post a plan to a search box."""
    text = checkpoints.criteria(point)
    if (
        not DISTRICT.search(text)
        or not re.search(r"训练|停训|开训|\btraining\b", text, re.I)
        or re.search(r"\d+-cv-|\bcase no\.?\s*\d|案号\s*[\d:]", text, re.I)
    ):
        return ()
    skip = {
        "Rhode",
        "Island",
        "Court",
        "District",
        "State",
        "States",
        "United",
        "Plaintiff",
        "Defendant",
        "Order",
        "Training",
        "Model",
        "Models",
        "First",
        "Injunction",
        "Artificial",
        "Intelligence",
    }
    names = {
        n
        for n in re.findall(r"(?<![A-Za-z])[A-Z][A-Za-z]{3,25}(?![A-Za-z])", text)
        if n not in skip and not n.isupper()
    }
    if "谷歌" in text:
        names.add("Google")
    return tuple(sorted(names)) if len(names) <= 10 else ()


def related_case(point: dict) -> bool:
    text = checkpoints.criteria(point)
    return bool(
        point.get("after")
        and re.search(r"本案|same case", text, re.I)
        and not re.search(r"案号|\d+-cv-|case no\.", text, re.I)
    )


def names_issuer(issuer: str, name: str, text: str) -> bool:
    """A related ticker assigned by a news feed is not proof of the reporting company."""
    matches = [rf"(?<![a-zA-Z]){re.escape(issuer)}(?![a-zA-Z])"]
    if alias := checkpoints.ISSUERS.get("GOOGL" if issuer == "GOOG" else issuer):
        matches.append(alias)
    company = short_company_name(name or "")
    if len(company) >= 4:
        matches.append(re.escape(company))
    return bool(re.search("|".join(matches), text[:900], re.I))


def estimate_types(point: dict) -> list[str]:
    text = checkpoints.criteria(point)
    return [
        k
        for k, pattern in (
            ("REVENUE", r"营收|收入|revenue"),
            ("EPS_GAAP", r"每股|EPS"),
            ("EBIT", r"息税前|EBIT\b"),
            ("NET_INCOME_GAAP", r"净利润|net income"),
        )
        if re.search(pattern, text, re.I)
    ]


def economic_match(kind: str, row: dict) -> bool:
    title = row["title"] or ""
    if kind in {"pce", "cpi"}:
        return bool(inflation_field(kind, title))
    return kind in MACRO_TITLES and bool(re.search(MACRO_TITLES[kind], title, re.I))


class EvidenceReader:
    """Share a single in-flight read across related stocks. Only receipts reach durable plan history."""

    def __init__(self, engine: Engine):
        self.app = engine
        self.calls = CallSource(engine, names_issuer)
        self.quarters = QuarterReader(self)
        self._locks: dict[tuple, asyncio.Lock] = {}
        self._kept: dict[tuple, tuple[float, Any]] = {}
        self._generation = 0
        self._main_calls: dict[tuple, tuple[float, dict]] = {}
        self._moomoo_on = not engine.config.demo and os.getenv("ADVISOR_MOOMOO_DISCLOSURES") == "1"
        self._soso_key = (
            os.getenv("SOSO_API_KEY", "").strip()
            if not engine.config.demo and os.getenv("ADVISOR_SOSOVALUE_FLOWS") == "1"
            else ""
        )
        self._alpha = None
        self._transcripts_on = not engine.config.demo and os.getenv("ADVISOR_ALPHA_TRANSCRIPTS") == "1"
        # Deployment opt-in. It never wires a provider as the market, a broker or a news feed.
        if self._transcripts_on and os.getenv("ALPHA_API_KEY"):
            self._alpha = AlphaVantage(engine.http, os.environ["ALPHA_API_KEY"])

    def clear(self) -> None:
        self._generation += 1
        self._kept.clear()
        self._main_calls.clear()
        self.calls.clear()

    def revision(self) -> tuple:
        sources = self.app.settings["sources"]
        return (
            self._generation,
            self.web(),
            self.app.research.evidence_sources,
            sources["sec_filings"],
            sources["moomoo_calendar"],
            tuple((f.name, id(f)) for f in self.app.newsroom.feeds),
        )

    async def shared(
        self, key: tuple, seconds: int, load: Callable[[], Awaitable[Any]], *, refresh: bool = False
    ) -> Any:
        key = (self._generation, *key)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            until, data = self._kept.get(key, (0, None))
            if until <= monotonic() or (refresh and not isinstance(data, Unreadable)):
                self._kept.pop(key, None)
                try:
                    data = await load()
                except Unreadable as exc:
                    # A public host refusing the request would otherwise be contacted again by
                    # every related plan and every ten-minute scan. Cache only the HTTP code.
                    if str(exc) not in {"HTTP 401", "HTTP 403", "HTTP 429"}:
                        raise
                    data = Unreadable(str(exc))
                    seconds = max(seconds, 3600)
                self._kept[key] = (monotonic() + seconds, data)
                while len(self._kept) > 90:
                    stale = next(iter(self._kept))
                    self._kept.pop(stale)
                    if not self._locks[stale].locked():
                        self._locks.pop(stale)
            if isinstance(data, Unreadable):
                raise Unreadable(str(data))
            return data

    def web(self) -> bool:
        return roles.may_search(self.app.settings["team"], "checkpoint")

    def moomoo(self):
        return (
            self.app.connections.sources.get("moomoo")
            if self._moomoo_on and self.app.settings["sources"]["moomoo_calendar"]
            else None
        )

    def sources_for(self, point: dict, issuer: str) -> list[str]:
        """Name only routes this reader can actually try. A planned source is not a receipt."""
        kind = checkpoints.kind(point)
        routes = []
        if quarterly.requirement(point) and self.app.settings["sources"]["sec_filings"]:
            routes.append("SEC Company Facts · 10-Q / 10-K")
        if (after := market_checks.after_results(point)) and after.average:
            routes.append(wording.say("交易日历、指定分钟行情与复权日线"))
        rule = market_checks.observation(point, issuer)
        if rule and rule.requires != "payroll":
            if rule.basis == "open" and hasattr(self.app.research.history, "intraday_minutes"):
                routes.append(wording.say("交易日历、正式收盘和开盘首分钟"))
            if rule.basis == "close" and hasattr(self.app.research.history, "regular_closes"):
                routes.append(wording.say("正式收盘记录"))
            if rule.basis in {"touch", "minute"} and self.app.research.market:
                routes.append(self.app.research.market.label)
            if rule.basis == "deadline":
                routes.append(wording.say("正式收盘记录"))
                routes.append(wording.say("原单回执与当前持仓"))
            if rule.requires in {"bought", "pending_buy", "sold", "guarded", "unfilled"}:
                routes.append(wording.say("原单回执与当前持仓"))
            return routes
        if kind in {"earnings", "filing"}:
            if self.app.settings["sources"]["sec_filings"]:
                form = (point.get("source") or {}).get("form")
                routes.append("SEC EDGAR" + (" · " + form if form else ""))
            if self.web() and issuer in publications.IR_FEEDS:
                routes.append(wording.say("公司投资者关系网站"))
            if self.app.newsroom.feeds:
                routes.append(wording.say("已接入的新闻原文"))
        if kind in {"news", ""} and self.app.newsroom.feeds:
            routes.append(wording.say("已接入的新闻原文"))
        if kind == "earnings" and not market_checks.after_results(point):
            if self.calls.enabled(issuer, point):
                routes.append(wording.say("研究员查找公司官网主场问答"))
            if self.moomoo():
                routes.append("moomoo")
            if (
                self.web()
                and self._transcripts_on
                and (self._alpha or self.app.connections.sources.get("alphavantage"))
                and CALL.search(checkpoints.criteria(point))
            ):
                routes.append("Alpha Vantage")
            if self.public_call(issuer, point):
                routes.append(stockanalysis.SOURCE)
        if kind in MACRO and self.web():
            routes.append(
                {"fed": "Federal Reserve", "minutes": "Federal Reserve", "pce": "BEA"}.get(kind, "BLS")
            )
        if kind == "court" and self.web() and (case_number(point) or parties(point) or related_case(point)):
            routes.append("US District Court")
        if kind == "holdings" and self.moomoo():
            routes.append("moomoo")
        if (kind == "flows" or checkpoints.closing(point)) and hasattr(
            self.app.research.history, "regular_closes"
        ):
            routes.append(wording.say("正式收盘记录"))
        return routes

    async def releases(self, issuer: str, now: datetime) -> list[dict]:
        if not self.web() or issuer not in publications.IR_FEEDS:
            return []
        return await self.shared(
            ("ir", publications.IR_FEEDS[issuer]),
            60,
            lambda: publications.releases(self.app.pages, issuer, now - timedelta(days=30), now),
        )

    async def calendar(self, source, kind: str, day: date, now: datetime) -> list[dict]:
        rows = await self.shared(
            ("economic", id(source), day, now.minute // 5), 240, lambda: source.economic_readings(day)
        )
        return [r for r in rows if economic_match(kind, r)]

    async def snapshot(self, point: dict, issuer: str, day: date, now: datetime) -> None:
        """Record forecasts while still in the future. Never backdate a post-release estimate."""
        source = self.moomoo()
        kind = checkpoints.kind(point)
        if not source or day < market_day(now) or day > market_day(now) + timedelta(days=3):
            return
        if kind in MACRO_TITLES:
            for row in await self.calendar(source, kind, day, now):
                at = parse_iso(row["published_at"])
                if (
                    row.get("consensus") not in (None, "", "--", "-")
                    and row["actual"] is None
                    and now < at
                    and utcnow() < at
                ):
                    key = f"prior:{kind}:{day}:{row.get('article_id') or row['title']}"
                    self.app.store.cache_put(key, {**row, "observed_at": iso(utcnow())})
        if kind == "earnings":
            records = await self.shared(
                ("calendar", id(source), issuer, day), 300, lambda: source.earnings_readings(issuer, day)
            )
            for row in records:
                if row["reported"] or not row["period"]:
                    continue
                earliest = datetime.combine(
                    day, time(16) if row["session"] == "AFTER" else time(0), MARKET_TZ
                )
                if now >= earliest or utcnow() >= earliest:
                    continue
                estimates = []
                for metric in estimate_types(point):
                    estimates.extend(
                        await self.shared(
                            ("estimates", id(source), issuer, metric),
                            3600,
                            lambda metric=metric: source.estimates(issuer, metric),
                        )
                    )
                observed = utcnow()
                if observed < earliest:
                    self.app.store.cache_put(
                        f"prior:earnings:{issuer}:{row['period']}",
                        {
                            "calendar": row,
                            "estimates": [
                                r for r in estimates if r["forecast"] and r["period"] == row["period"]
                            ],
                            "observed_at": iso(observed),
                        },
                    )

    async def _macro(self, b: Bundle, kind: str, day: date, now: datetime) -> None:
        if not self.web():
            return
        docs = await self.shared(
            ("macro", kind, day), 60, lambda: publications.macro(self.app.pages, kind, day, now)
        )
        for doc in docs:
            label = "BLS" if kind in ("jobs", "cpi") else "BEA" if kind == "pce" else "Federal Reserve"
            b.add(source=label, **doc)
        if not docs:
            b.gaps.append(wording.say("指定发布日尚未取得对应的官方公报"))
        source = self.moomoo()
        if source and kind in MACRO_TITLES:
            rows = await self.calendar(source, kind, day, now)
            prior = []
            for row in rows:
                key = f"prior:{kind}:{day}:{row.get('article_id') or row['title']}"
                snapshot = self.app.store.cache_get(key)
                if (
                    snapshot
                    and snapshot["title"] == row["title"]
                    and snapshot["published_at"] == row["published_at"]
                    and any(snapshot["observed_at"] < d["published_at"] and d["kind"] == kind for d in docs)
                ):
                    prior.append(snapshot)
            if prior:
                b.readings["prior_consensus"] = prior
            if rows:
                b.readings["calendar_at_review"] = rows

    async def _filings(self, b: Bundle, point: dict, since: datetime, now: datetime) -> None:
        if not self.app.settings["sources"]["sec_filings"]:
            return
        sec = self.app.sec
        watch = self.app.store.watch(b.issuer) or {}
        cik = watch.get("cik") or ((await sec.lookup(b.issuer)) or {}).get("cik")
        if not cik:
            return
        try:
            rows = await self.shared(("sec", str(cik)), 30, lambda: sec.event_rows(str(cik)))
        except (SourceError, TimeoutError):
            index = self.app.store.cache_get(f"sec:submissions:{str(cik).zfill(10)}")
            if not index or not index.get("filings"):
                raise
            rows = index["filings"]
        earnings = checkpoints.kind(point) == "earnings"
        agreements = bool(
            re.search(
                r"协议|合同|租赁|agreement|ex-10|\b(?:contracts?|leases?)\b",
                checkpoints.criteria(point),
                re.I,
            )
        )

        def relevant(row):
            asked = point.get("source") or {}
            if asked.get("form") in ("10-Q", "10-K", "8-K") and row["form"] != asked["form"]:
                return False
            if asked.get("period") and asked["period"] != row.get("reportDate"):
                return False
            if row["form"] not in FILINGS or not row.get("acceptanceDateTime"):
                return False
            if (
                earnings
                and row["form"] not in ("10-K", "10-Q", "6-K")
                and "2.02" not in str(row.get("items"))
            ):
                return False
            return since <= parse_iso(row["acceptanceDateTime"]) <= now

        selected = sorted(
            (r for r in rows if relevant(r)),
            key=lambda r: "2.02" not in str(r.get("items")) if earnings else False,
        )
        for row in selected[:3]:
            docs = await self.shared(
                ("filing", str(cik), row["accessionNumber"], agreements),
                1800,
                lambda row=row: sec.review_documents(str(cik), row, agreements=agreements),
            )
            for doc in docs:
                label = doc["kind"]
                text = doc["text"]
                if label.startswith("EX-10"):
                    kind = "agreement"
                elif label == "body":
                    kind = "filing"
                elif CALL.search(text[:700]) and not EARNINGS.search(text[:1500]):
                    kind = conference(text, doc["clipped"])
                elif REMARKS.search(text[:700]) and not EARNINGS.search(text[:700]):
                    kind = "remarks"
                elif EARNINGS.search(text[:1500]):
                    kind = "release"
                else:
                    kind = "attachment"
                if earnings and b.period and kind == "release" and b.document_period(text) != b.period:
                    continue
                b.add(
                    kind,
                    "SEC EDGAR",
                    text,
                    clipped=doc["clipped"],
                    url=doc["url"],
                    form=row["form"],
                    report_date=row.get("reportDate"),
                    accession=row["accessionNumber"],
                    exhibit=label,
                    published_at=iso(parse_iso(doc["published_at"])),
                )

    async def _slides(self, b: Bundle, since: datetime, now: datetime) -> None:
        if not self.web() or b.issuer not in publications.PRESENTATIONS:
            return
        docs = await self.shared(
            ("presentations", b.issuer, market_day(since)),
            1800,
            lambda: publications.presentations(self.app.pages, b.issuer, since, now),
        )
        for doc in docs:
            if (not b.period or report_period(doc["title"]) == b.period) and report_period(
                doc["text"]
            ) == report_period(doc["title"]):
                b.add("presentation", "Investor Relations", **doc)
                remarks = await self.shared(
                    ("remarks", b.issuer, doc["url"]),
                    1800,
                    lambda doc=doc: publications.prepared_remarks(self.app.pages, b.issuer, doc),
                )
                if remarks:
                    b.add("remarks", "Investor Relations", **remarks)

    async def _investor(self, b: Bundle, point: dict, since: datetime, now: datetime) -> None:
        rows = await self.releases(b.issuer, now)
        earnings = checkpoints.kind(point) == "earnings"
        matching = [
            r
            for r in rows
            if iso(since) <= r["published_at"] <= iso(now)
            and (not earnings or EARNINGS.search(r["title"]) or CALL.search(r["title"]))
        ]
        for row in matching[:2]:
            if earnings and b.period and report_period(row["title"]) not in ("", b.period):
                continue
            url = row["url"]
            page = await self.shared(
                ("page", url), 1800, lambda url=url: publications.publication(self.app.pages, url)
            )
            text = publications.public_text(page)
            if len(text.text) < 500 or (
                earnings and not EARNINGS.search(text.text[:2400]) and not CALL.search(text.text[:2400])
            ):
                continue
            kind = "release" if actual_release(row["title"]) else "filing"
            if re.search(
                "announce.{0,25}(?:date|schedule)|to report|to announce|will report", row["title"], re.I
            ):
                continue
            if CALL.search(row["title"]):
                kind = conference(row["title"] + "\n" + text.text, text.cut)
            b.add(kind, "Investor Relations", text.text, clipped=text.cut, **row)

    async def _repair_clipped(self, issuer: str, rows: list[dict]) -> bool:
        """One bounded read per enabled feed and issuer. Do not reingest unrelated stories."""
        pending = {}
        for row in rows:
            if (
                row["source"] in {"moomoo", "alpaca"}
                and len(row["content"] or "") == 6000
                and (
                    actual_release(row["title"]) or CALL.search(row["title"]) or REMARKS.search(row["title"])
                )
            ):
                pending.setdefault(row["source"], {})[row["uid"]] = row["published_at"]
        changed = False
        for name, wanted in pending.items():
            feed = self.app.newsroom.feed(name)
            if not feed:
                continue
            earliest = parse_iso(min(wanted.values())) - timedelta(seconds=1)
            try:
                async with asyncio.timeout(6):
                    items = await self.shared(
                        ("uncut", id(feed), issuer),
                        3600,
                        lambda feed=feed, earliest=earliest: self.app.newsroom.recent_feed_articles(
                            feed, [issuer], earliest
                        ),
                    )
            except EXPECTED:
                continue
            if self.app.newsroom.feed(name) is feed:
                for item in items or ():
                    if item["uid"] in wanted:
                        changed |= self.app.store.expand_disclosure(item)
        return changed

    async def _articles(self, b: Bundle, point: dict, since: datetime, now: datetime) -> None:
        rows = self.app.store.disclosure_news(b.issuer, iso(since), iso(now))
        if await self._repair_clipped(b.issuer, rows):
            rows = self.app.store.disclosure_news(b.issuer, iso(since), iso(now))
        count = 0
        company = (self.app.store.watch(b.issuer) or {}).get("name", "")
        for row in rows:
            if row["source"] == "sec" or not self.app.newsroom.feed(row["source"]):
                continue
            title = row["title"]
            body = row["content"] or ""
            if not names_issuer(b.issuer, company, title + " " + body[:500]):
                continue
            clipped = len(body) in (6000, ARTICLE_CHARS) or body.endswith(("…", "..."))
            if CALL.search(title) and len(body) > 1500:
                kind = conference(title + "\n" + body, clipped)
            elif REMARKS.search(title):
                kind = "remarks"
            elif checkpoints.kind(point) in ("news", ""):
                # Only configured, versioned full text can support a scheduled news decision.
                kind = "report"
            elif (
                checkpoints.kind(point) == "filing"
                and not clipped
                and len(body) >= 500
                and re.fullmatch(
                    r"globe\s*newswire|business wire|pr newswire", (row["publisher"] or "").strip(), re.I
                )
                and names_issuer(b.issuer, company, title)
                and names_issuer(b.issuer, company, body[:350])
                and re.search(
                    r"\b(?:announces?|has announced|today announced|discloses?|issues?|reports?|confirms?)\b",
                    title + " " + body[:350],
                    re.I,
                )
                and not re.search(
                    r"class action|investigation|investor alert|law firm|shareholder notice",
                    title + " " + body[:350],
                    re.I,
                )
                and checkpoints.qualifying_filing(point, {"text": body})
            ):
                # A wire announcement is not an SEC form. Keep that distinction in the receipt.
                kind = "announcement"
            elif actual_release(title) and re.search(
                r"press release|globe\s*newswire|business wire|pr newswire|新闻稿",
                title + " " + row["publisher"] + " " + body[:350],
                re.I,
            ):
                kind = "release"
            elif row["files"]:
                kind = "article"
            else:
                continue
            if kind == "release" and (
                len(body) < 2000 or (b.period and b.document_period(title + "\n" + body) != b.period)
            ):
                continue
            if kind in ("release", "call") and not names_issuer(b.issuer, company, body):
                continue
            b.add(
                kind,
                row["source"],
                body,
                clipped=clipped,
                title=title,
                publisher=row.get("publisher") or "",
                news_id=row["id"],
                version=row["version"],
                published_at=row["published_at"],
            )
            if kind != "report" and self.web():
                for link in _pdf_links(row.get("files"))[:2]:
                    page = await self.shared(
                        ("pdf", link), 3600, lambda link=link: publications.publication(self.app.pages, link)
                    )
                    if page.text.startswith("[p."):
                        if not names_issuer(b.issuer, company, page.text):
                            continue
                        kind = (
                            conference(page.text, page.cut) if CALL.search(page.text[:900]) else "attachment"
                        )
                        b.add(
                            kind,
                            row["source"],
                            page.text,
                            clipped=page.cut,
                            url=link,
                            news_id=row["id"],
                            version=row["version"],
                            published_at=row["published_at"],
                        )
            count += 1
            if count >= 8:
                break

    async def _earnings(self, b: Bundle, point: dict, day: date, now: datetime) -> None:
        source = self.moomoo()
        if not source:
            return
        rows = await self.shared(
            ("calendar", id(source), b.issuer, day), 300, lambda: source.earnings_readings(b.issuer, day)
        )
        if rows:
            b.readings["earnings_calendar_at_review"] = rows
            if (
                not b.period
                and len(rows) == 1
                and rows[0]["reported"]
                and re.fullmatch(r"20\d\dQ[1-4]", rows[0]["period"])
            ):
                b.period = rows[0]["period"]
        prior = self.app.store.cache_get(f"prior:earnings:{b.issuer}:{b.period}")
        first = min(
            (d["published_at"] for d in b.documents if d["kind"] == "release" and d.get("published_at")),
            default="",
        )
        if prior and prior["calendar"]["period"] == b.period and prior["observed_at"] < first:
            b.readings["prior_estimates"] = prior
        for metric in estimate_types(point):
            data = await self.shared(
                ("estimates", id(source), b.issuer, metric),
                3600,
                lambda metric=metric: source.estimates(b.issuer, metric),
            )
            if data:
                b.readings.setdefault("estimates_at_review", []).extend(data)

    def public_call(self, issuer: str, point: dict) -> bool:
        """A third-party record cannot stand in for an expressly required issuer publication."""
        criteria = checkpoints.criteria(point)
        return bool(
            not self.app.config.demo
            and self.web()
            and stockanalysis.supported(issuer)
            and checkpoints.kind(point) == "earnings"
            and not market_checks.after_results(point)
            and (CALL.search(criteria) or re.search(r"问答|Q\s*&\s*A", criteria, re.I))
            and not OFFICIAL_ONLY.search(criteria)
        )

    async def main_call(
        self, issuer: str, point: dict, period: str, released: date, now: datetime, *, refresh: bool = False
    ) -> dict | None:
        """Re-find a call from the index, never from a user-, web- or model-supplied URL."""
        revision = self.revision()

        def permitted():
            return self.public_call(issuer, point) and self.revision() == revision

        async def fetch():
            if not permitted():
                raise Unreadable("source changed")
            rules = await self.shared(
                ("stockanalysis-policy",), 3600, lambda: stockanalysis.policy(self.app.pages)
            )
            name = (self.app.store.watch(issuer) or {}).get("name") or ""
            item = await stockanalysis.transcript(
                self.app.pages, rules, issuer, name, period, released, market_day(now), permitted=permitted
            )
            if item and permitted():
                return {**item, "release_day": released.isoformat(), "observed_at": iso(utcnow())}
            return None

        result = await self.shared(
            ("stockanalysis-call", issuer, period, released), 30, fetch, refresh=refresh
        )
        if not permitted():
            raise Unreadable("source changed")
        return result

    async def _supplement_call(self, b: Bundle, point: dict, now: datetime) -> None:
        if b.complete("call") or not b.period or not self.public_call(b.issuer, point):
            return
        release = next(
            (
                d
                for d in b.documents
                if d["kind"] == "release"
                and not d["clipped"]
                and d.get("reported_period") == b.period
                and d.get("published_at")
                and d["source"] in ("SEC EDGAR", "Investor Relations")
            ),
            None,
        )
        if not release:
            return
        published = parse_iso(release["published_at"])
        if published > now:
            return
        try:
            item = await self.main_call(b.issuer, point, b.period, market_day(published), now)
        except stockanalysis.Unverified:
            b.gaps.append(wording.say("Stock Analysis 的主场身份、发言人或问答完整性未通过核验。"))
            return
        if item:
            b.add("call", stockanalysis.SOURCE, **item)
        else:
            b.gaps.append(wording.say("Stock Analysis 目录中尚未找到当季主场实录。"))

    async def _transcript(self, b: Bundle, point: dict, *, staging: bool = False) -> None:
        if not self._transcripts_on or not self.web():
            return
        source = self.app.connections.sources.get("alphavantage") or self._alpha
        if (
            not source
            or not b.period
            or b.complete("call")
            or not re.search(
                "电话会|问答|电话会议|业绩会|transcript|earnings call", checkpoints.criteria(point), re.I
            )
        ):
            return

        async def transcript():
            try:
                return await source.transcript(b.issuer, b.period)
            except SourceError as exc:
                return exc.status or "unavailable"

        key = (self._generation, id(source), b.issuer, b.period)
        rows = await self.shared(("transcript", staging, *key), 3600, transcript)
        # A successful but still empty slot must not hide a transcript for an hour.
        # Provider errors retain the longer backoff, including refusals and quota limits.
        if rows == []:
            cached_key = (self._generation, "transcript", staging, *key)
            if cached_key in self._kept:
                expires, data = self._kept[cached_key]
                self._kept[cached_key] = (min(expires, monotonic() + 120), data)
        if key[0] != self._generation or not self.web():
            return
        if not isinstance(rows, list):
            b.gaps.append(wording.say("{name} 未取得可读材料（{reason}）", name="Alpha Vantage", reason=rows))
            return
        text = "\n".join(
            f"{compact(r['speaker'])} ({compact(r['title'])}): {compact(r['content'])}" for r in rows
        )
        label = conference(text, False)
        if label == "call" and b.document_period(text) != b.period:
            label = "partial_call"
        if rows:
            b.add(label, "Alpha Vantage", text, quarter=b.period, turns=len(rows))
        # Some quarters have two calls under the same vendor key. Keep a verified main
        # session in memory only. A new main transcript supersedes it, including corrections.
        self._main_calls = {k: v for k, v in self._main_calls.items() if v[0] > monotonic()}
        if label == "call":
            self._main_calls[key] = (
                monotonic() + 36 * 3600,
                {"text": text, "quarter": b.period, "turns": len(rows), "observed_at": iso(utcnow())},
            )
            while len(self._main_calls) > 8:
                del self._main_calls[next(iter(self._main_calls))]
        elif (not rows or label == "analyst_call") and key in self._main_calls:
            b.add("call", "Alpha Vantage", **self._main_calls[key][1])

    async def closes(self, symbol: str, day: date, now: datetime) -> list[dict]:
        source = self.app.research.history
        if not source or not hasattr(source, "regular_closes"):
            return []
        return await self.shared(
            ("close", id(source), symbol, day),
            180,
            lambda: source.regular_closes(symbol, day, now),
        )

    async def _sessions(self, day: date) -> list:
        """The bells of the sessions of two weeks up to ``day``, in order, by the source's own calendar."""
        source = self.app.research.history
        if not hasattr(source, "intraday_calendar"):
            return []
        bounds = await self.shared(
            ("sessions", id(source), day),
            1800,
            lambda: source.intraday_calendar(day - timedelta(days=14), day),
        )
        if not isinstance(bounds, (list, tuple)) or any(
            not isinstance(r, (list, tuple)) or len(r) < 2 for r in bounds
        ):
            return []
        return sorted(bounds)

    async def last_session(self, day: date) -> date | None:
        """The last day of trading before a day that had none. None where there was a session on it."""
        ends = [market_day(datetime.fromtimestamp(row[1], MARKET_TZ)) for row in await self._sessions(day)]
        return ends[-1] if ends and ends[-1] < day else None

    async def opening(self, symbol: str, now: datetime) -> list[dict]:
        """Compare the adjacent regular close and the opening print of the complete first minute.
        No fallback to extended trading, a later minute, a different date, or a daily snapshot.
        """
        source = self.app.research.history
        if not all(
            hasattr(source, name) for name in ("regular_closes", "intraday_minutes", "intraday_calendar")
        ):
            return []
        day = market_day(now)
        bounds = await self._sessions(day)
        if len(bounds) < 2:
            return []
        prior, current = bounds[-2:]
        start = current[0]
        bell = datetime.fromtimestamp(start, MARKET_TZ)
        previous = datetime.fromtimestamp(prior[1], MARKET_TZ)
        if not (
            previous.date() < bell.date() == day
            and start + 60 <= now.timestamp() < current[1]
            and prior[0] < prior[1] < start
        ):
            return []
        rows = await self.closes(symbol, previous.date(), now)
        if not rows or not (
            rows[-1]["symbol"] == symbol
            and rows[-1]["date"] == previous.date().isoformat()
            and parse_iso(rows[-1]["session_end"]) == previous
            and (finite(rows[-1]["price"]) or 0) > 0
        ):
            return []
        bar = await self.minute(source, symbol, start)
        if not bar:
            return []
        return [
            rows[-1],
            {
                "symbol": symbol,
                "date": day.isoformat(),
                "price": bar[0],
                "as_of": iso(bell),
                "session_end": iso(datetime.fromtimestamp(current[1], MARKET_TZ)),
                "source": rows[-1]["source"],
            },
        ]

    @staticmethod
    def first_release(b: Bundle, rule: market_checks.AfterResults) -> dict | None:
        return min(
            (
                d
                for d in b.documents
                if d["kind"] == "release"
                and not d["clipped"]
                and rule.matches(d.get("reported_period") or "")
                and d.get("published_at")
            ),
            key=lambda d: d["published_at"],
            default=None,
        )

    async def report_time(self, point: dict, published: datetime, rule: market_checks.AfterResults):
        start = datetime.combine(market_day(published) + timedelta(days=rule.days), time(), MARKET_TZ)
        return await self.quarters.due(point, start)

    async def price_in_minute(
        self, symbol: str, at: datetime, active: datetime, now: datetime
    ) -> dict | None:
        """A live print or the final trade of the same minute, never an after-hours substitute."""
        r = self.app.research
        market, history = r.market, r.history
        day = market_day(at)
        end = at + timedelta(minutes=1)
        if at > now or active >= end or not hasattr(history, "intraday_calendar"):
            return None
        sessions = await self.shared(
            ("sessions", id(history), day),
            1800,
            lambda: history.intraday_calendar(day - timedelta(days=14), day),
        )
        if not any(left <= at.timestamp() < end.timestamp() <= right for left, right in sessions):
            return None
        price = stamp = source = None
        if now < end and execution_quotes(market):
            quote = r.quote(symbol) or {}
            if (quote.get("as_of") or "") < iso(at):
                quote = (await market.quotes([symbol])).get(symbol) or {}
            stamp = quote.get("as_of")
            if (
                market is r.market
                and execution_quotes(market)
                and position_checks.timely(stamp, now, 60)
                and max(at, active) <= parse_iso(stamp) <= now < end
                and not isinstance(quote.get("price"), bool)
            ):
                price, source = finite(quote.get("price")), market.label
        elif now >= end and active <= at and hasattr(history, "intraday_minutes"):
            bar = await self.minute(history, symbol, int(at.timestamp()))
            if bar:
                price, stamp = bar[1], iso(at)
                source = wording.say("{source} · 指定分钟最后成交", source=history.label)
        if not price or price <= 0 or history is not r.history:
            return None
        return {"source": source, "symbol": symbol, "price": price, "as_of": stamp}

    async def _after_results(
        self,
        b: Bundle,
        advisory: dict,
        point: dict,
        rule: market_checks.AfterResults,
        due: datetime,
        now: datetime,
        staging: bool,
    ) -> None:
        published = self.first_release(b, rule)
        if not published or await self.report_time(point, parse_iso(published["published_at"]), rule) != due:
            b.gaps.append(wording.say("尚未核实实际财报发布日期与指定交易时段。"))
            return
        b.readings["release_clock"] = {
            "published_at": published["published_at"],
            "days": rule.days,
            "review_at": iso(due),
            "reported_period": published["reported_period"],
        }
        b.documents = [d for d in b.documents if d["kind"] != "release" or d is published]
        if not rule.average and market_checks.NAMES_A_PRICE.search(checkpoints.criteria(point)):
            b.gaps.append(wording.say("尚未识别出唯一的核价条件，不根据财报推断股价。"))
        if staging or not rule.average:
            return
        history = self.app.research.history
        symbol, day = advisory["symbol"], market_day(due)
        start = position_checks.active_since(advisory, point, self.app.store.plan_states(advisory["id"]))
        if not start or symbol != b.issuer or not hasattr(history, "daily_bars"):
            return
        # Match each date against the exchange calendar. A newer daily bar is never the timed print.
        first = day - timedelta(days=rule.average * 2 + 14)

        async def daily():
            return await self.shared(
                ("trend", id(history), symbol, day, first), 600, lambda: history.daily_bars([symbol], first)
            )

        async def sessions():
            return await self.shared(
                ("sessions", id(history), first, day),
                3600,
                lambda: history.intraday_calendar(first, day - timedelta(days=1)),
            )

        reading, bars, calendar = await asyncio.gather(
            self.price_in_minute(symbol, due, parse_iso(start), now), daily(), sessions()
        )
        if not reading or history is not self.app.research.history:
            return
        days = [
            datetime.fromtimestamp(t, MARKET_TZ).date().isoformat()
            for _, t in sorted(calendar)
            if t < datetime.combine(day, time(), MARKET_TZ).timestamp()
        ]
        required = days[-(rule.average - 1) :]
        if values := rule.compare(reading["price"], required, bars.get(symbol) or []):
            b.readings["moving_average"] = {**reading, **values, "history": history.label}

    async def minute(self, source, symbol: str, start: int) -> tuple[float, float] | None:
        """First and last trade of exactly this one completed minute. No interpolation."""
        data = await self.shared(
            ("minute", id(source), symbol, start),
            30,
            lambda: source.intraday_minutes([symbol], start, start + 60),
        )
        bars = data.get(symbol) if isinstance(data, dict) else None
        if (
            not isinstance(bars, (list, tuple))
            or len(bars) != 1
            or not isinstance(bars[0], (list, tuple))
            or len(bars[0]) < 6
            or bars[0][0] != start
            or any(isinstance(v, bool) or finite(v) is None for v in bars[0][:6])
        ):
            return None
        _, op, high, low, close, volume = map(float, bars[0][:6])
        if not (0 < low <= min(op, close) <= max(op, close) <= high and volume > 0):
            return None
        return op, close

    async def _close(self, b: Bundle, symbol: str, day: date, now: datetime, point: dict) -> None:
        source = self.app.research.history

        async def read_pair(session: date):
            return await self.closes(symbol, session, now)

        closes = await read_pair(day)
        if not closes or closes[-1]["date"] != day.isoformat():
            return
        b.readings["official_close"] = closes[-1]
        if checkpoints.kind(point) != "flows" or len(closes) != 2 or not self.web():
            return
        days = [r["date"] for r in closes]
        text = checkpoints.criteria(point)
        # A review of the latest two fully reported sessions can lag the price day by
        # one session. Ask for that calendar pair separately. Never bridge a missing session.
        latest = re.search(r"最近.{0,10}(?:数据完整|有完整|已完整|已公布).{0,32}相邻交易日", text)
        if latest:
            try:
                previous = await read_pair(date.fromisoformat(days[0]))
                if len(previous) == 2 and previous[-1] == closes[0]:
                    days.insert(0, previous[0]["date"])
            except EXPECTED:
                pass
        if not self.web() or source is not self.app.research.history:
            return

        wants_soso = bool(re.search("sosovalue", text, re.I))
        wants_farside = bool(re.search("farside", text, re.I))
        # Respect the sources named in the plan. Opt-in credentials never imply eligibility
        # for any market-data, news or trading role.
        if self._soso_key and (wants_soso or not wants_farside):
            try:
                records = await self.shared(
                    ("sosovalue", symbol, tuple(days)),
                    900,
                    lambda: publications.sosovalue_flows(self.app.http, self._soso_key, symbol, days),
                )
            except EXPECTED as exc:
                status = getattr(exc, "status", None)
                if status in (401, 403):
                    self._soso_key = ""
                b.gaps.append(
                    wording.say(
                        "{name} 未取得可读材料（{reason}）",
                        name="SoSoValue",
                        reason=status or type(exc).__name__,
                    )
                )
            else:
                if records:
                    b.readings["fund_flows"] = {
                        "source": "SoSoValue",
                        "url": publications.SOSO_DOC,
                        "days": records,
                    }
                    return
        if (wants_soso and not wants_farside) or not self.web():
            return
        page = await self.shared(
            ("flows",), 900, lambda: publications.publication(self.app.pages, publications.FARSIDE)
        )
        records = publications.fund_flows(page.text, symbol, days)
        if records:
            b.readings["fund_flows"] = {"source": "Farside", "url": publications.FARSIDE, "days": records}

    def case(self, advisory: dict, point: dict) -> str:
        if number := case_number(point):
            return number
        if not related_case(point):
            return ""
        # Only a verified parent decision for this very plan can identify "this case".
        states = self.app.store.plan_states(advisory["id"])
        rows = self.app.store.event_reviews(advisory["id"])
        candidates = set()
        for condition in point["after"]:
            step, _, answer = condition.partition(".")
            state = states.get(step) or {}
            report = (rows.get(step) or {}).get("review") or {}
            if (
                state.get("status") != "done"
                or (state.get("verdict") or {}).get("answer") != answer
                or (report.get("verdict") or {}).get("answer") != answer
            ):
                continue
            candidates.update(
                d["case"]
                for d in report.get("documents", [])
                if d.get("case")
                and d.get("source") == "US District Court"
                and d.get("kind") == "order"
                and not d.get("clipped")
            )
        return candidates.pop() if len(candidates) == 1 else ""

    async def orders(self, advisory: dict, point: dict, since: datetime, now: datetime) -> list[dict]:
        if not self.web():
            return []
        case = self.case(advisory, point)
        names = () if case else parties(point)
        if not (case or names):
            return []
        start, through = market_day(since), market_day(now)
        pages = []
        found = {}
        for year in range(through.year, max(start.year, through.year - 1) - 1, -1):
            url = f"{publications.RID}Opinions.pl?year={year}"
            page = await self.shared(
                ("opinions", year), 300, lambda url=url: publications.publication(self.app.pages, url)
            )
            if page.cut:
                return []
            pages.append(page.text)
            if names:
                for key, matches in publications.district_candidates(
                    page.text, start, through, names
                ).items():
                    found.setdefault(key, set()).update(matches)
        if not case:
            if len(found) != 1:
                return []
            case = next(iter(found))
        docs = await self.shared(
            ("orders", case, start, through),
            300,
            lambda: publications.court(self.app.pages, case, start, through, indexes=pages),
        )
        if not names:
            return docs
        # Require the same named party in the caption and the order itself plus the actual subject.
        return [
            doc | {"matched_by": "caption_and_order"}
            for doc in docs
            if any(re.search(rf"\b{re.escape(name)}\b", doc["text"][:4500], re.I) for name in found[case])
            and re.search(r"\b(?:pre[- ]?)?train(?:ing|ed)?\b", doc["text"], re.I)
            and re.search(r"\b(?:AI|models?|artificial intelligence)\b", doc["text"], re.I)
        ]

    def _entry_key(self, advisory: dict, point: dict) -> str:
        account = self.app.research.account or {}
        broker = self.app.research.broker
        if not (broker and account.get("id")):
            return ""
        scope = digest((broker.name, account["id"], account.get("paper")))
        old = f"entry_list:{advisory['id']}:{point['id']}:{scope}"
        rule = quarterly.requirement(point)
        if not rule or rule.metric != "constituents":
            return old
        if not isinstance(account.get("paper"), bool):
            return ""
        symbol = advisory["symbol"]
        epoch = self.app.store.exit_epoch(account["id"], account["paper"], symbol)
        # A revised plan cannot silently replace the cohort observed when this position opened.
        return f"entry_cohort:{scope}:{symbol}:{epoch}"

    def entry_list(self, advisory: dict, point: dict) -> dict | None:
        key = self._entry_key(advisory, point)
        if not key:
            return None
        saved = self.app.store.cache_get(key)
        if not saved and key.startswith("entry_cohort:") and key.endswith(":0"):
            # A pre-upgrade, plan-bound receipt remains readable until a confirmed flat position.
            scope = key.split(":")[1]
            saved = self.app.store.cache_get(f"entry_list:{advisory['id']}:{point['id']}:{scope}")
        return saved

    async def prepare_holdings(self, advisory: dict, point: dict, now: datetime) -> None:
        """Observe the list before entry. Never backfill an old trade with today's weights."""
        key = self._entry_key(advisory, point)
        symbol = advisory["symbol"]
        source = self.moomoo()
        if not (key and source) or self.app.store.cache_get(key) or symbol in self.app.research.holdings:
            return
        packet = await self.shared(("top", id(source), symbol), 900, lambda: source.top_holdings(symbol))
        if (
            packet
            and packet["as_of"] <= iso(now)
            and self._entry_key(advisory, point) == key
            and self.moomoo() is source
        ):
            self.app.store.cache_put(
                key + ":observed", {**packet, "observed_at": iso(utcnow()), "source": "moomoo"}
            )

    def remember_entry(self, event: dict) -> None:
        """Listen only to original broker executions. Never infer a first fill from an order being sent."""
        order = event.get("order") or {}
        symbol = order.get("symbol")
        if not (
            self.moomoo()
            and symbol
            and event.get("event") in {"fill", "partial_fill"}
            and order.get("side") == "buy"
            and order.get("asset_class") == "us_equity"
        ):
            return
        qty = finite(event.get("qty"))
        if not qty or qty <= 0 or qty != finite(event.get("position_qty")) or not event.get("timestamp"):
            return
        at = parse_iso(event["timestamp"])
        current = self.app.planner._current(symbol)
        if not current or at > utcnow() or at < parse_iso(current[0]["created_at"]):
            return
        for point in current[1]["checkpoints"]:
            if checkpoints.kind(point) != "holdings":
                continue
            key = self._entry_key(current[0], point)
            if not key or self.app.store.cache_get(key):
                continue
            observed = self.app.store.cache_get(key + ":observed")
            # A late result (or a much older list) cannot retrospectively anchor this plan.
            if not observed or not at - timedelta(minutes=35) <= parse_iso(observed["observed_at"]) <= at:
                observed = None
            self.app.store.cache_put(key, {"filled_at": iso(at), "snapshot": observed})
            self.app.hub.publish("plan", {"symbol": symbol})

    async def _holdings(self, b: Bundle, symbol: str) -> None:
        if source := self.moomoo():
            reading = await self.shared(
                ("holdings", id(source), symbol), 3600, lambda: source.top_holdings(symbol)
            )
            if reading:
                b.readings["current_holdings"] = reading

    async def gather(
        self, advisory: dict, point: dict, row: dict, now: datetime, *, staging: bool = False
    ) -> Bundle:
        kind = checkpoints.kind(point)
        b = Bundle(row["issuer"], row["fiscal_period"])
        day = (
            date.fromisoformat((point.get("at") or "")[:10])
            if point.get("at")
            else market_day(parse_iso(row["review_at"]))
        )
        since = parse_iso(advisory["created_at"])
        followup = market_checks.after_results(point)
        due = parse_iso(row["review_at"])
        if condition := quarterly.requirement(point):
            data, gap = await self.quarters.read(advisory, point, now)
            if not data or data["published_at"] > row["review_at"]:
                b.gaps.append(gap or wording.say("已有更新的财务报告，原复核时点不能使用。"))
                return b
            b.readings["quarter_checks"] = data
            if condition.metric != "operating_margin":
                if data["met"] is None:
                    b.gaps.append(wording.say("还缺核心业务持续恶化的逐家公司证据。"))
                return b
            latest = data["companies"][0]["quarters"][-1]
            if not latest.get("period") or (b.period and b.period != latest["period"]):
                b.gaps.append(wording.say("等待核实这份财报对应的财季。"))
                return b
            b.period = latest["period"]
            b.period_end = latest["end"]
        if kind == "earnings":
            lookback = followup.days + 15 if followup else 45 if condition else 7
            floor = datetime.combine(day - timedelta(days=lookback), time(), MARKET_TZ)
            # A refreshed plan may postdate the release it explicitly asks to check.
            since = floor if b.period and not followup else max(since, floor)

        # Bound only the first, time-sensitive pass. A later attempt gives slow sources
        # their full allowance. Both passes run the same checks on the same kinds of evidence.
        # Give a slow source that missed the first budget an ordinary read on the next poll.
        quick = not staging and row.get(
            "expedite", not (row.get("checked_at") or row.get("attempts") or row.get("failures"))
        )

        async def read(name: str, work):
            try:
                async with asyncio.timeout(4 if quick else 22):
                    await work
            except EXPECTED as exc:
                if isinstance(exc, TimeoutError):
                    b.source_timeout = True
                reason = getattr(exc, "status", None) or (
                    str(exc)
                    if isinstance(exc, Unreadable) and str(exc).startswith("HTTP")
                    else type(exc).__name__
                )
                b.gaps.append(wording.say("{name} 未取得可读材料（{reason}）", name=name, reason=reason))

        work = []
        if kind in ("news", ""):
            work.append(read(wording.say("新闻原文"), self._articles(b, point, since, now)))
        if kind in {"earnings", "filing"}:
            cutoff = min(due, now) if followup else now
            work.extend(
                [
                    read("SEC", self._filings(b, point, since, cutoff)),
                    read("IR", self._investor(b, point, since, cutoff)),
                    read(wording.say("新闻原文"), self._articles(b, point, since, cutoff)),
                ]
            )
            if kind == "earnings" and not followup:
                work.append(read("IR PDF", self._slides(b, since, now)))
        recurring = market_checks.recurring(point, advisory["symbol"])
        if recurring and recurring.requires == "payroll":

            async def payroll():
                await self._close(b, advisory["symbol"], day, now, point)
                close = b.readings.get("official_close") or {}
                if not close or not recurring.met(close["price"]):
                    b.readings.pop("official_close", None)
                    return
                if self.web():
                    through = min(parse_iso(close["session_end"]), now)
                    jobs = await self.shared(
                        ("last-jobs", day), 180, lambda: publications.latest_jobs(self.app.pages, through)
                    )
                    for doc in jobs:
                        b.add(source="BLS", **doc)
                if not b.complete("jobs"):
                    b.gaps.append(wording.say("收盘已触线，尚未取得当时最新的美国就业报告原文。"))

            work.append(read("BLS", payroll()))
            if checkpoints.FUND_STRUCTURE.search(checkpoints.criteria(point)):
                through = min(now, parse_iso(row["review_at"]))
                work.append(read("SEC", self._filings(b, point, through - timedelta(days=400), through)))
        elif kind in MACRO:
            work.append(read(wording.say("宏观发布"), self._macro(b, kind, day, now)))
        if kind == "court" and self.web():

            async def rulings():
                docs = await self.orders(advisory, point, since, now)
                for doc in docs:
                    b.add(source="US District Court", **doc)

            work.append(read(wording.say("法院"), rulings()))

        if kind == "holdings":
            saved = self.entry_list(advisory, point)
            if saved and saved["snapshot"]:
                b.readings["holdings_at_entry"] = saved
            work.append(read("ETF", self._holdings(b, advisory["symbol"])))
        if (kind == "flows" or checkpoints.closing(point)) and not (
            recurring and recurring.requires == "payroll"
        ):
            work.append(
                read(wording.say("收盘与净申赎"), self._close(b, advisory["symbol"], day, now, point))
            )
        await asyncio.gather(*work)
        if followup:
            await read(
                wording.say("财报后定时核价"),
                self._after_results(b, advisory, point, followup, due, now, staging),
            )
            if not staging and followup.average and not b.readings.get("moving_average"):
                b.gaps.append(wording.say("尚缺指定分钟成交价或连续复权日线，不用其他时刻的价格推断。"))
        elif kind == "earnings":
            b.select_period()
            self.calls.attach(b, point)
            first = min(
                (d["published_at"] for d in b.documents if d["kind"] == "release" and d.get("published_at")),
                default=None,
            )
            if first:
                day = market_day(parse_iso(first))

            async def transcripts():
                await read("Alpha Vantage", self._transcript(b, point, staging=staging))
                await read(stockanalysis.SOURCE, self._supplement_call(b, point, now))

            forecasts = read("moomoo", self._earnings(b, point, day, now))
            if b.period:
                await asyncio.gather(forecasts, transcripts())
            else:
                await forecasts  # the calendar can supply an otherwise unknown fiscal quarter
                await transcripts()
        b.finish(point)
        for d in b.documents:
            d.setdefault("observed_at", iso(utcnow()))
        return b
