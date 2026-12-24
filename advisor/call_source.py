"""One bounded, read-only search for a missing earnings call. Never a source of verdicts."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import timedelta
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from . import roles
from .analytics import checkpoints
from .analytics.disclosures import Bundle, conference, digest, report_period
from .llm import LLMError
from .pagereader import Unreadable
from .sources import SourceError, publications
from .util import iso, parse_iso, utcnow


class Original(BaseModel):
    page: str = Field(
        max_length=400, description="A page on the issuer's own website that you opened with read_page"
    )
    pdf: str = Field(
        default="",
        max_length=400,
        description=(
            "The direct link to the PDF of the full call transcript listed on that page; may be left empty"
        ),
    )


class Sources(BaseModel):
    originals: list[Original] = Field(default_factory=list, max_length=2)


def domain(issuer: str) -> str:
    return urlsplit(publications.IR_FEEDS.get(issuer, "")).hostname or ""


def official(url: str, issuer: str, *, pdf: bool = False) -> bool:
    """No query strings, alternate ports, encoded paths, tenant changes or signed links."""
    if not domain(issuer) or not re.fullmatch(r"https://[a-z0-9.-]+/[A-Za-z0-9/_.-]{1,340}", url):
        return False
    if any(p in (".", "..") for p in url.split("/")) or pdf != url.lower().endswith(".pdf"):
        return False
    if pdf and issuer in publications.PRESENTATIONS:
        if url.startswith(publications.PRESENTATIONS[issuer][1]):
            return True
    return urlsplit(url).hostname == domain(issuer)


class CallSource:
    """The model can nominate pages it read. The reader checks the bytes and provenance again."""

    def __init__(self, app, names_issuer):
        self.app = app
        self.names_issuer = names_issuer
        self.running = set()
        self._slot = asyncio.Semaphore(1)
        self._found = {}

    def clear(self):
        self._found.clear()

    def enabled(self, issuer: str, point: dict) -> bool:
        llm = self.app.llm
        return bool(
            not self.app.config.demo
            and domain(issuer)
            and getattr(llm, "can_use_tools", False)
            and llm.can_research
            and llm.ready
            and roles.may_search(self.app.settings["team"], "checkpoint")
            and checkpoints.kind(point) == "earnings"
            and re.search(
                r"电话会|业绩会|问答|Q&A|transcript|(?:earnings|results|conference|main) call",
                checkpoints.criteria(point),
                re.I,
            )
        )

    @staticmethod
    def _key(b: Bundle):
        return f"call_source:{b.issuer}:{b.period}"

    def attach(self, b: Bundle, point: dict) -> None:
        if b.complete("call") or not self.enabled(b.issuer, point):
            return
        prior = self._found.get(self._key(b))
        if prior and utcnow() - prior[0] < timedelta(hours=1):
            b.add("call", "Investor Relations", **prior[1])

    def seek(self, reviews, advisory, point, b, now):
        """Do not consume an evidence slot, repeat a search for every plan, or charge per poll."""
        if not (
            self.enabled(b.issuer, point)
            and re.fullmatch(r"20\d\dQ[1-4]", b.period or "")
            and b.complete("release")
            and not b.complete("call")
        ):
            return
        key = self._key(b)
        if key in self.running or len(self.running) >= 4:
            return
        record = self.app.store.cache_get(key) or {}
        if record.get("attempts", 0) >= 2 and not record.get("url"):
            return
        if key in self._found and now - self._found[key][0] < timedelta(hours=1):
            return
        # A successful search already gave us an approved public address. After a restart
        # re-read it at once, respecting backoff if that particular read failed or stalled.
        delay = timedelta(minutes=30) if record.get("url") else timedelta(hours=4)
        if (
            (not record.get("url") or record.get("fetching"))
            and record.get("at")
            and now - parse_iso(record["at"]) < delay
        ):
            return
        self.running.add(key)
        self.app._spawn(self._search(reviews, advisory, point, key, b.issuer, b.period, record))

    async def _read(self, url, issuer, period):
        pdf = url.lower().endswith(".pdf")
        if not official(url, issuer, pdf=pdf):
            return None
        page = publications.public_text(await publications.publication(self.app.pages, url))
        company = (self.app.store.watch(issuer) or {}).get("name", "")
        if (
            page.url != url
            or page.cut
            or not self.names_issuer(issuer, company, page.text)
            or report_period(page.text) != period
            or conference(page.text, page.cut) != "call"
        ):
            return None
        return {"text": page.text, "url": url, "observed_at": iso(utcnow())}

    async def _search(self, reviews, advisory, point, key, issuer, period, record):
        revision = reviews.reader.revision()

        def applicable():
            if revision != reviews.reader.revision() or not self.enabled(issuer, point):
                return False
            state = self.app.store.plan_states(advisory["id"]).get(point["id"]) or {}
            return reviews._current(advisory, point) and reviews._available(advisory, point, state)

        try:
            async with self._slot, asyncio.timeout(60):
                if not applicable():
                    return
                at = utcnow()
                if url := record.get("url"):
                    # Reacquire a verified original after restart. Never keep the transcript on disk.
                    record.pop("fetching", None)
                    record["at"] = iso(at)
                    self.app.store.cache_put(key, record | {"fetching": True})
                    data = await self._read(url, issuer, period)
                else:
                    record = {"at": iso(at), "attempts": record.get("attempts", 0) + 1}
                    self.app.store.cache_put(key, record)
                    sources, receipt = await self.app.llm.answer(
                        Sources,
                        task="checkpoint_source",
                        user=json.dumps({"issuer": issuer, "period": period, "domain": domain(issuer)}),
                    )
                    if not applicable():
                        return
                    data = None
                    for item in sources.originals:
                        if item.page not in receipt.pages_read or not official(item.page, issuer):
                            continue
                        if item.pdf:
                            if not official(item.pdf, issuer, pdf=True):
                                continue
                            index = await self.app.pages.fetch(item.page)
                            if index.url != item.page or f"({item.pdf})" not in index.text:
                                continue
                        if data := await self._read(item.pdf or item.page, issuer, period):
                            break
                if data and applicable():
                    self._found[key] = (utcnow(), data)
                    while len(self._found) > 12:
                        self._found.pop(next(iter(self._found)))
                    self.app.store.cache_put(
                        key, {**record, "url": data["url"], "sha256": digest(data["text"])}
                    )
                    self.app.store.wake_reviews(issuer, utcnow())
                    self.app._wakes["checkpoint_review"].set()
        except (LLMError, SourceError, TimeoutError, Unreadable, ValueError, TypeError, OSError):
            # A failed search supplies no evidence. Normal timed checks continue unaffected.
            pass
        finally:
            self.running.discard(key)
