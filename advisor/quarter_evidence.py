"""Read fiscal comparisons from the configured SEC connection, with a bounded shared cache."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, time, timedelta

from . import wording
from .analytics import checkpoints, quarterly
from .analytics.disclosures import digest
from .sources import SourceError
from .sources.sec import Sec
from .util import MARKET_TZ, iso, market_day, parse_iso


class QuarterReader:
    def __init__(self, reader):
        self.reader, self.app = reader, reader.app
        self._slots = asyncio.Semaphore(2)

    async def company(self, symbol, rule, now):
        """Join Company Facts to the issuer's accepted filings by accession and period."""
        sec = self.app.sec
        watch = self.app.store.watch(symbol) or {}
        cik = str(watch.get("cik") or ((await sec.lookup(symbol)) or {}).get("cik") or "")
        if not re.fullmatch(r"\d{1,10}", cik):
            return None
        rows = await self.reader.shared(("quarter_index", cik), 600, lambda: sec.event_rows(cik))
        accepted = {}
        accessions = set()
        for r in rows:
            if r.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A") or not r.get("reportDate"):
                continue
            at = parse_iso(r["acceptanceDateTime"])
            if at > now:
                continue
            accessions.add(r["accessionNumber"])
            end = r["reportDate"]
            if end in accepted and accepted[end]["published_at"] >= iso(at):
                continue
            accepted[end] = {
                "end": end,
                "published_at": iso(at),
                "form": r["form"],
                "accession": r["accessionNumber"],
                "primary": r["primaryDocument"],
            }
        reports = [accepted[end] for end in sorted(accepted)[-2:]]
        if (
            len(reports) != 2
            or reports[0]["end"][:7] < rule.first_month
            or reports[1]["end"][:7] < rule.second_month
        ):
            return None
        for report in reports:
            report["url"] = Sec.primary_url(cik, report["accession"], report.pop("primary"))

        async def compare():
            async with self._slots:
                raw = await sec.facts(cik)
                if int(raw["cik"]) != int(cik):
                    return []
                return await asyncio.to_thread(quarterly.pair, raw, reports, rule, accessions)

        # Only the derived rows, never a raw multi-year Company Facts file, enter the cache.
        key = ("quarter_pair", cik, rule, tuple(d["accession"] for d in reports))
        pair = await self.reader.shared(key, 900, compare)
        return {"symbol": symbol, "cik": cik, "quarters": pair} if pair else None

    async def read(self, advisory, point, now):
        rule = quarterly.requirement(point)
        if not rule or not self.app.settings["sources"]["sec_filings"]:
            return {}, wording.say("缺少已启用的 SEC 财务数据来源。")
        issuer = checkpoints.issuer(point, advisory["symbol"])
        members = [issuer]
        anchor = {}
        if rule.metric == "constituents":
            anchor = self.reader.entry_list(advisory, point) or {}
            if not anchor:
                if advisory["symbol"] in self.app.research.holdings:
                    return {}, wording.say("没有可核实的首次买入名单，不用当前成分替代。")
                return {}, wording.say("等待首笔买入成交，成交时固定成分公司名单。")
            members = [r.get("code") or "" for r in (anchor.get("snapshot") or {}).get("holdings", [])]
            if (
                len(set(members)) != 10
                or len(members) != 10
                or not all(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", s) for s in members)
            ):
                return {}, wording.say("首笔成交前未取得完整的十家公司名单，不用当前成分替代。")
        elif (rule.second_month or rule.first_month) > market_day(now).isoformat()[:7]:
            return {}, wording.say("等待计划指定的两个报告期结束并披露正式报表。")
        sources = self.reader.revision()

        async def one(symbol):
            try:
                return await self.company(symbol, rule, now)
            except (SourceError, ValueError, KeyError, TypeError, AttributeError, TimeoutError, OSError):
                return None

        readings = await asyncio.gather(*(one(symbol) for symbol in members))
        companies = [c for c in readings if c]
        if self.reader.revision() != sources or (
            anchor and anchor != self.reader.entry_list(advisory, point)
        ):
            return {}, wording.say("核对期间来源或账户已变化，等待重新取数。")
        if len(companies) != len(members):
            return {}, wording.say(
                "已取得 {ready}/{total} 家公司的连续两季可比报表，缺项会继续查。",
                ready=len(companies),
                total=len(members),
            )
        result = quarterly.conclude(rule, companies)
        if not result:
            return {}, wording.say("名单中未核实十家不同的发行人，不重复计算同一公司的不同股类。")
        latest = [c["quarters"][-1]["published_at"] for c in companies]
        if anchor:
            if min(latest) < anchor["filled_at"]:
                return {}, wording.say("已固定首笔买入时的名单，等每家公司披露买入后的季度报表。")
            result["entry_digest"] = digest(anchor)
        result["published_at"] = max(latest)
        return result, ""

    async def due(self, point, published):
        """Honour the requested trading window, including a short session or holiday."""
        when = (point.get("when") or "").replace("：", ":")
        clock = checkpoints.CLOCK.search(when)
        if not clock and not re.search("交易时段|可交易", when):
            return published
        at = time(int(clock[1]), int(clock[2])) if clock else None
        return await self.session_time(published, at)

    async def session_time(self, published, clock, later=False, before=False):
        """Match a real regular session, or the specified pre-open time on its date."""
        history = self.app.research.history
        if not hasattr(history, "intraday_calendar"):
            return None
        day = market_day(published)
        calendar = await self.reader.shared(
            ("report_sessions", id(history), day),
            3600,
            lambda: history.intraday_calendar(day, day + timedelta(days=14)),
        )
        if history is not self.app.research.history:
            return None
        for start, finish in sorted(calendar):
            opens = datetime.fromtimestamp(start, MARKET_TZ)
            if opens.date() < day + timedelta(days=int(later)) or start >= finish:
                continue
            at = datetime.combine(opens.date(), clock, MARKET_TZ) if clock else max(published, opens)
            valid = at < opens if before else start <= at.timestamp() < finish
            if published <= at and valid:
                return at
        return None
