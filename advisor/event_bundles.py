"""Signed evidence from a named issuer or public agency, or two independent media groups.

Discovery cannot enter this module. Only a current grant from the desk can start a reading.
A proof lives only until the last sequential handoff. Reopening the app cannot replay it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import defaultdict
from datetime import timedelta
from time import monotonic

from pydantic import BaseModel

from . import alert_calendar, roles, wording
from . import event_policy as policy
from .event_meter import DecisionReader, Meter, StandardReader, Unavailable, model_binding
from .event_policy import BUNDLE, EXHIBIT, IR, MACRO, PAIR, REPORT
from .event_sources import GROUPS, REJECT, Document, candidates, media_documents, publication_allowed
from .event_watch import EventWatcher, Outages, clock_at, day, eligible, material, passages, quotable
from .pagereader import Unreadable
from .sources import SourceError
from .sources.publications import IR_FEEDS
from .util import finite, iso, market_day, parse_iso, utcnow

log = logging.getLogger("advisor")
VERSION = 1
ORIGINS = {*MACRO.values(), "BIS", PAIR, IR, EXHIBIT, REPORT}
POLL = {PAIR: 2, EXHIBIT: 3, REPORT: 3, IR: 10, "BIS": 20}
MAX_PAIRS = 3


class Corroboration(BaseModel, extra="forbid"):
    same_fact: bool
    independent: bool
    conflicts: bool
    first_quote: str
    second_quote: str


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def named(spec):
    if spec["form"] == PAIR:
        return wording.say(
            "两家独立媒体各自取得的报道全文（{issuer}，首篇起 5 分钟内交叉确认）", issuer=spec["issuer"]
        )
    if spec["form"] in {*MACRO.values(), "BIS"}:
        return wording.say("{form} 发布机构的官方原文", form=spec["form"])
    return wording.say("{issuer} 的 {form} 原文", issuer=spec["issuer"], form=spec["form"])


def spec_check(watch, spec):
    if (
        not isinstance(spec, dict)
        or spec.get("version") != VERSION
        or spec.get("symbol") != watch["symbol"]
        or spec.get("form") not in ORIGINS
        or not day(spec.get("due"))
        or day(spec["due"]) < market_day()
        or not spec.get("models")
        or not spec.get("fact")
    ):
        return {}, [wording.say("事件来源、日期或模型无法与签署条件对应。")]
    return spec, []


def receipt_check(row, receipt, *, decided):
    """The desk also requires a fresh in-process proof for this exact watch and stage."""
    reason = wording.say("原文、来源、版本或时限不符合签署条件。")
    docs = receipt.get("documents")
    spec = row["spec"]
    pair = spec["form"] == PAIR
    if (
        not decided
        or receipt.get("spec") != spec
        or receipt.get("form") != spec["form"]
        or not isinstance(docs, list)
        or len(docs) != (2 if pair else 1)
        or not all(isinstance(d, dict) for d in docs)
        or digest(docs) != receipt.get("sha256")
        or receipt.get("doc_id") != "e:" + digest([d.get("key") for d in docs])
        or receipt.get("url") != docs[0].get("url")
        or receipt.get("published_at") != docs[0].get("published")
    ):
        return reason
    now = utcnow()
    detected = clock_at(receipt.get("detected_at"))
    judged = clock_at(receipt.get("judged_at"))
    earliest = clock_at(docs[0].get("published"))
    if (
        not detected
        or not judged
        or not earliest
        or not earliest <= detected <= judged <= now
        or (now - earliest).total_seconds() > row["fresh_seconds"]
        or (not pair and (detected - earliest).total_seconds() > 90)
    ):
        return reason
    for d in docs:
        at = clock_at(d.get("published"))
        if (
            d.get("source") != spec["form"]
            or not re.fullmatch("[0-9a-f]{64}", str(d.get("sha256")))
            or not at
            or not earliest <= at <= detected
            or market_day(at) > day(spec["due"])
            or not publication_allowed(row, at)
        ):
            return reason
        if pair:
            received = clock_at(d.get("received"))
            if (
                not received
                or not at <= received <= detected
                or d.get("feed") not in spec["feeds"]
                or d.get("origin") not in spec["groups"]
                or (at - earliest).total_seconds() > 300
            ):
                return reason
    if pair and (
        docs[0]["origin"] == docs[1]["origin"]
        or docs[0]["key"] == docs[1]["key"]
        or not receipt.get("corroboration")
    ):
        return reason
    return None


def row_for(spec, doc):
    return {
        "source": BUNDLE,
        "spec": spec,
        "form": spec["form"],
        "origin": doc.origin,
        "doc_id": doc.key,
        "url": doc.url,
        "published_at": doc.published,
        "filed_on": str(market_day(parse_iso(doc.published))),
        "sha256": doc.manifest()["sha256"],
    }


class Samples:
    def __init__(self, sources):
        self.sources = sources

    def group_key(self, watch):
        return watch["spec"].get("fact")

    async def samples(self, spec, typed=""):
        if typed:
            text = " ".join(typed.split())
            if not 20 <= len(text) <= 600:
                raise ValueError(wording.say("演练样本需要 20 到 600 个字符。"))
            doc = Document(spec["form"], "sample", "typed", "", "", iso(utcnow()), text)
            return [(row_for(spec, doc) | {"sample": "typed"}, text)]
        try:
            docs = await self.sources.evidence(spec, utcnow(), sample=True)
        except (SourceError, Unreadable, ValueError, TypeError, KeyError, TimeoutError):
            docs = []
        examples = [
            (row_for(spec, d) | {"sample": "history"}, d.text)
            for d in docs
            if clock_at(d.published) and 160 <= len(d.text) <= 120000
        ]
        if not examples:
            raise ValueError(wording.say("没有可供演练的同类原文。请在草稿中填写样本，仅供演练。"))
        return examples[:2]


def same_evidence(first, second):
    keys = ("form", "issuer", "cik", "feed", "feeds", "groups", "kind")
    return all(first.get(k) == second.get(k) for k in keys)


def group_risk(store, record, orders):
    """Competing outcomes are mutually exclusive. Sells never finance the later buys."""

    def member(symbol, watch_id, tickets, form):
        amount = max(
            (int(t["shares"]) * float(t["limit_price"]) for t in tickets if t["side"] == "buy"), default=0
        )
        return {"symbol": symbol, "watch_id": watch_id, "max_buy": round(amount, 2), "form": form}

    spec = record["spec"]
    if store.unmatched_event_batch(record["account_id"], record["paper"], spec["fact"]):
        raise ValueError(wording.say("同一事件仍有委托等待回执，请先核对。"))
    peers = []
    for r in reversed(store.event_watches()):
        if (
            r["source"] != BUNDLE
            or r["symbol"] == record["symbol"]
            or r["spec"]["fact"] != spec["fact"]
            or r["paper"] != record["paper"]
            or r["account_id"] != record["account_id"]
        ):
            continue
        if not same_evidence(r["spec"], spec):
            raise ValueError(
                wording.say(
                    "同一事件已按 {form} 签署。各股须共用同一取证依据，线索监测仍可自由组合。",
                    form=r["spec"]["form"],
                )
            )
        peers.append(
            member(
                r["symbol"],
                r["id"],
                [o["ticket"] for o in r["orders"] if o["status"] == "armed"],
                r["spec"]["form"],
            )
        )
    peers.append(
        member(record["symbol"], None, [o["ticket"] for o in orders.values()], record["spec"]["form"])
    )
    return {"sequence": peers, "max_buy": round(sum(p["max_buy"] for p in peers), 2)}


class Bundles:
    def __init__(self, app, on_result, outage):
        self.app = app
        self.store = app.store
        self.sources = app.discovery.sources
        self.on_result = on_result
        self.outage = outage
        self._busy = set()
        self._next = {}
        self._issues = {}
        self._outages = Outages()
        self._proof = {}
        self._started = utcnow()
        self._serial = asyncio.Lock()
        self._recovered = False
        self._slots = asyncio.Semaphore(3)
        self._headroom = None

    def terms(self, symbol, aid, eid, requested):
        point = self.app.discovery._point(symbol, aid, eid)
        kind, issuer = policy.subject(point, symbol)
        form = requested.get("form")
        company = self.store.watch(issuer) or {}
        cik = company.get("cik")
        due = day(requested.get("due"))
        enabled = self.app.settings["events"]
        trading = self.app.settings["trading"]
        if (
            not self.app.discovery.active
            or not self.app.source_ready(bundle=True)
            or not isinstance(form, str)
            or form not in policy.forms_for(point, symbol, bool(cik))
            or not due
            or due < market_day()
            or requested.get("period")
        ):
            raise ValueError(wording.say("当前事件、权限或有效期不支持这一来源。"))
        if trading["source_judge"] == "jev" and (
            not enabled["paid"] or not enabled["daily_cents"] or self.app.jev.model_id not in policy.RATES
        ):
            raise ValueError(wording.say("判读快模没有可核验的费率或未启用监测预算。"))
        terms = {
            "version": VERSION,
            "symbol": symbol,
            "kind": kind,
            "form": form,
            "period": "",
            "due": due.isoformat(),
            "advisory_id": aid,
            "event_id": eid,
            "issuer": issuer,
            "name": company.get("name") or "",
            "fact": policy.key_for(point, kind, issuer),
            "models": model_binding(self.app, media=form == PAIR),
            "target": policy.window(point, kind),
        }
        if form == PAIR:
            feeds = sorted(
                {f.name for f in self.app.newsroom.feeds if f.name in {"moomoo", "finnhub", "alpaca"}}
            )
            if not terms["name"] or not feeds or trading["standing_on_media"] is not True:
                raise ValueError(wording.say("请核对事件主体，连接全文新闻源，并单独开启双媒体授权。"))
            terms.update(feeds=feeds, groups=sorted(set(GROUPS.values())), pair_seconds=300)
        elif form in {EXHIBIT, REPORT}:
            if not (self.app.settings["sources"]["sec_filings"] and str(cik).isdigit() and int(cik) > 0):
                raise ValueError(wording.say("请先核对发行人并开启 SEC 数据。"))
            terms.update(cik=str(cik))
        else:
            if not (
                self.app.settings["analysis"]["web_research"]
                and roles.may_search(self.app.settings["team"], "event_search")
            ):
                raise ValueError(wording.say("官方原文来源需要研究员的联网权限。"))
            if form == IR:
                terms.update(feed=IR_FEEDS[issuer])
            if kind in MACRO or form == "BIS":
                terms.update(issuer=form, name=form)
        return terms

    def current(self, spec):
        try:
            return self.terms(spec["symbol"], spec["advisory_id"], spec["event_id"], spec) == spec
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def _valid(self, arm):
        row = self.store.event_watch(arm["id"])
        return (
            row
            and row["status"] == "armed"
            and eligible(row, utcnow())
            and row["spec"] == arm["spec"]
            and row["armed_at"] == arm["armed_at"]
            and self.current(arm["spec"])
        )

    def reader(self, spec, arm=None):
        def valid():
            return self._valid(arm) if arm else self.current(spec)

        meter = Meter(self.app, f"p:{spec['advisory_id']}:{spec['event_id']}", 500, valid)
        watcher = EventWatcher(
            self.app.sec, DecisionReader(meter), StandardReader(meter), armed=list, on_result=self.on_result
        )
        watcher.sources[BUNDLE] = Samples(self.sources)
        return watcher

    def start_compile(self, source, spec, **kwargs):
        task = self.reader(spec).start_compile(source, spec, **kwargs)
        self.app._tasks.add(task)
        task.add_done_callback(self.app._tasks.discard)
        return task

    async def _corroborate(self, docs, reader):
        if len(docs) == 1:
            return {}
        user = json.dumps(
            [{"publisher": d.origin, "published": d.published, "text": d.text} for d in docs],
            ensure_ascii=False,
        )
        finding, _ = await reader.llm.answer(
            Corroboration, task="event_corroboration", research=False, user=user
        )
        if not finding.same_fact or not finding.independent or finding.conflicts:
            return None
        for d, q in zip(docs, (finding.first_quote, finding.second_quote), strict=True):
            if q not in passages(d.text) or not quotable(q):
                return None
        return finding.model_dump()

    async def _judge(self, arm, docs, detected, corroboration):
        """Each stock has its own signed questions. Every original must pass every reader."""
        reader = self.reader(arm["spec"], arm)
        if not self._valid(arm):
            return None
        manifests = [d.manifest() for d in docs]
        common = {
            "source": BUNDLE,
            "spec": arm["spec"],
            "form": arm["spec"]["form"],
            "url": docs[0].url,
            "doc_id": "e:" + digest([d.key for d in docs]),
            "documents": manifests,
            "detected_at": iso(detected),
            "published_at": docs[0].published,
            "sha256": digest(manifests),
            "body_at": iso(utcnow()),
            "corroboration": corroboration,
        }
        phases = ("review", "fast")
        result = {}
        async with self._slots:
            values = await asyncio.gather(
                *(
                    reader._reading_result(arm, phase, row_for(arm["spec"], d), d.text)
                    for phase in phases
                    for d in docs
                )
            )
        outcomes = {r["outcome"] for r in values}
        if len(outcomes) != 1 or "unknown" in outcomes:
            return None
        for i, phase in enumerate(phases):
            items = values[i * len(docs) : (i + 1) * len(docs)]
            item = items[0]
            result[phase] = common | {
                "outcome": item["outcome"],
                "reason": item["reason"],
                "evidence": item["evidence"],
                "per_document": [r["evidence"] for r in items],
                "judged_at": iso(utcnow()),
            }
        for doc in docs:
            self.store.notice_seen(BUNDLE, doc.key, doc.published, iso(detected), result["fast"]["judged_at"])
        return result

    @staticmethod
    def _relevant(row, doc):
        return any(material(doc.text, item["where"]) for item in row["checks"]["items"])

    @staticmethod
    def _consistent(row, documents, latest):
        # Multiple potentially relevant originals in the same window require manual resolution.
        available = [d.manifest() for d in latest]
        if not all(d in available for d in documents):
            return False
        for d in latest:
            if d.manifest() in documents:
                continue
            at = clock_at(d.published)
            if not at or at <= parse_iso(row["armed_at"]) or not 0 <= (utcnow() - at).total_seconds() <= 600:
                continue
            if REJECT.search(d.text) or Bundles._relevant(row, d):
                return False
        return True

    async def recheck(self, row):
        """Read each original once more after waiting for the desk. Fail closed on a changed version."""
        proof = self._proof.get(row["id"])
        if not proof:
            return False
        try:
            async with asyncio.timeout(12):
                latest = await self.sources.evidence(row["spec"], utcnow())
            if self._proof.get(row["id"]) is proof and self._consistent(
                row, row["fast"]["documents"], latest
            ):
                proof["verified_at"] = monotonic()
                return True
        except Exception:
            log.warning("Final event verification failed for watch %s", row["id"])
        self._proof.pop(row["id"], None)
        return False

    def fresh(self, number):
        return monotonic() - self._proof.get(number, {}).get("verified_at", float("-inf")) <= 5

    def holds(self, row, phase, receipt):
        proof = self._proof.get(row["id"])
        if (
            not proof
            or proof.get(phase) != digest(receipt)
            or not self.current(row["spec"])
            or receipt_check(row, receipt, decided=True)
        ):
            return False
        if row["spec"]["form"] == PAIR:
            articles = self.store.event_headlines(iso(utcnow() - timedelta(seconds=600)))
            if not self._consistent(row, receipt["documents"], media_documents(articles, row["spec"])):
                return False
        return True

    def reserve_buy(self, row, power, amount):
        """One series of broker submissions. Do not rely on a delayed buying-power update."""
        balance = finite(power)
        if not self._proof.get(row["id"]) or amount < 0 or (balance is None and amount > 0):
            return False
        if self._headroom is None:
            self._headroom = max(0, balance or 0)
        self._headroom = min(self._headroom, max(0, balance or 0))
        if amount > self._headroom:
            return False
        self._headroom -= amount
        return True

    async def _stop(self, row, reason):
        if self.store.stop_event_watch(row["id"], "void", reason):
            self.app.hub.publish("plan", {"symbol": row["symbol"]})
            await self.app.raise_alert(
                level="urgent",
                symbol=row["symbol"],
                advisory_id=row["advisory_id"],
                plan_step=row["event_id"],
                title=wording.say("{symbol}｜事件狙击已停止", symbol=row["symbol"]),
                body=reason,
                prompt=True,
            )

    async def _dispatch(self, group, key, judgments):
        stopped = False
        async with self._serial:
            self._headroom = None
            for arm, judgment in zip(group, judgments, strict=True):
                number = arm["id"]
                if stopped or not self._valid(arm):
                    reason = wording.say(
                        "同一事件的前序委托未通过、回执未定或条件变化，后续未发送，须重新确认。"
                    )
                    self.store.event_attempt(number, key, "blocked", reason)
                    await self._stop(arm, reason)
                    stopped = True
                    continue
                self._proof[number] = {phase: digest(r) for phase, r in judgment.items()}
                try:
                    result = await self.on_result(arm, "review", judgment["review"])
                    if result and result.get("recorded"):
                        result = await self.on_result(arm, "fast", judgment["fast"])
                    result = result or {}
                    ok = bool(
                        result.get("decided")
                        and (result.get("fired") or not result.get("standing_id"))
                        and not result.get("unknown")
                        and not result.get("awaiting_approval")
                    )
                    self.store.event_attempt(
                        number, key, "decided" if ok else "stopped", result.get("reason") or ""
                    )
                    if not ok:
                        stopped = True
                        await self._stop(
                            arm, result.get("reason") or wording.say("交叉核实已失效，未提交订单。")
                        )
                except Exception as error:
                    # A crash after claiming one leg may have left it on its way. Retain the
                    # journal for reconciliation and never submit a later leg in this sequence.
                    stopped = True
                    self.store.log_error("event_source", type(error).__name__)
                    reason = wording.say("处理事件回执时出现异常，请核对原委托。后续订单已停止。")
                    self.store.event_attempt(number, key, "stopped", reason)
                    await self._stop(arm, reason)
                finally:
                    self._proof.pop(number, None)

    async def _batch(self, arms, docs, detected):
        key = digest([d.key for d in docs])
        group = [arm for arm in arms if self._valid(arm) and docs in candidates(docs, arm, detected)]
        if not group or not self.store.claim_event_attempts([r["id"] for r in group], key):
            return
        try:
            corroboration = await self._corroborate(docs, self.reader(group[0]["spec"], group[0]))
            if corroboration is not None:
                judgments = await asyncio.gather(
                    *(self._judge(arm, docs, detected, corroboration) for arm in group)
                )
                if all(judgments):
                    latest = await self.sources.evidence(group[0]["spec"], utcnow())
                    if all(self._consistent(arm, [d.manifest() for d in docs], latest) for arm in group):
                        await self._dispatch(group, key, judgments)
                    else:
                        reason = wording.say("原文或签署条件已变化，这笔订单没有提交。")
                        for arm in group:
                            self.store.event_attempt(arm["id"], key, "stopped", reason)
                            await self._stop(arm, reason)
                    return
            for r in group:
                self.store.event_attempt(
                    r["id"], key, "abstained", wording.say("来源、独立性或各项判据未一致证实，未触发委托。")
                )
                self.app.hub.publish("plan", {"symbol": r["symbol"]})
        except (Unavailable, SourceError, Unreadable, ValueError, TimeoutError, KeyError, TypeError):
            for r in group:
                self.store.event_attempt(
                    r["id"], key, "failed", wording.say("本次取证未完成，不再重试同一材料。")
                )
            raise

    def _group(self, arm):
        spec = arm["spec"]
        return (arm["account_id"], arm["paper"], spec["fact"])

    async def _poll(self, key, group):
        answered = False
        try:
            arms = [a for a in group if self._valid(a)]
            if not arms:
                return
            if any(
                not same_evidence(arms[0]["spec"], a["spec"]) for a in arms[1:]
            ) or self.store.unmatched_event_batch(*key):
                for arm in arms:
                    await self._stop(arm, wording.say("同一事件有未决回执或取证依据不一致。后续订单已停止。"))
                return
            docs = await self.sources.evidence(arms[0]["spec"], utcnow())
            answered = True
            self._outages.over(key)
            detected = utcnow()
            for doc in docs:
                at = clock_at(doc.published)
                if not at or any(clock_at(a["armed_at"]) < at <= detected for a in arms):
                    self.store.notice_seen(
                        BUNDLE, doc.key, doc.published, iso(detected), symbols=[arm["symbol"] for arm in arms]
                    )
            # No replay of an event missed during downtime. Each arm has its own signed window.
            docs = [d for d in docs if (at := clock_at(d.published)) and at > self._started]
            batches = {}
            for arm in arms:
                # Do not spend a signed reading on unrelated reports about the same issuer.
                # Retain the full collection for the separate conflict and revision checks.
                relevant = [d for d in docs if self._relevant(arm, d)]
                for match in candidates(relevant, arm, detected):
                    batches[tuple(d.key for d in match)] = match
            for match in list(batches.values())[:MAX_PAIRS]:
                if not all(self._consistent(a, [d.manifest() for d in match], docs) for a in arms):
                    reason = wording.say("同一时段有多份相关材料，无法唯一确认。请核对，未提交订单。")
                    for arm in arms:
                        await self._stop(arm, reason)
                    return
                await self._batch(arms, match, detected)
            self._issues.pop(key, None)
        except Exception as error:
            self._next[key] = monotonic() + 30
            self.store.log_error("event_source", type(error).__name__)
            if answered:
                # What it published could not be read through and is not read again: said at once.
                late = group if alert_calendar.report_once(self._issues, key, market_day(utcnow())) else []
            else:
                late = self._outages.failed(key, group)
            for arm in late:
                await self.outage(arm)
        finally:
            self._busy.discard(key)

    def retire_changed(self):
        # A grant is 'decided' during a broker read and no longer in the armed list. Once an
        # in-flight proof loses a dependency no subsequent change may put it back.
        for number in list(self._proof):
            row = self.store.event_watch(number)
            if not row or not self.current(row["spec"]):
                self._proof.pop(number, None)
        for row in self.store.event_watches():
            if row["source"] != BUNDLE or self.current(row["spec"]):
                continue
            reason = wording.say("监测、主体、模型或来源权限已变化，这份事件授权已作废。")
            if self.store.stop_event_watch(row["id"], "void", reason):
                self.app.hub.publish("plan", {"symbol": row["symbol"]})
                notice = dict(
                    level="urgent",
                    symbol=row["symbol"],
                    advisory_id=row["advisory_id"],
                    plan_step=row["event_id"],
                    title=wording.say("{symbol}｜事件狙击已停止", symbol=row["symbol"]),
                    body=reason,
                    prompt=True,
                )
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    self.app._startup_alerts.append(notice)
                else:
                    self.app._spawn(self.app.raise_alert(**notice))

    async def reconcile(self):
        """Finish a handoff after a late original receipt or a restart. No path here submits an order."""
        for row in self.store.pending_event_handoffs():
            number, symbol, aid, eid = row["id"], row["symbol"], row["advisory_id"], row["event_id"]
            outcome = row["decided"]
            if row["status"] != "decided" or not outcome:
                self.store.end_event_handoff(number)
                continue
            legs = [o for o in row["orders"] if o["branch"] == outcome]
            if len(legs) > 1:
                continue
            leg = legs[0] if legs else None
            sent = False
            if leg:
                if leg["status"] in {"firing", "unknown", "awaiting_approval"}:
                    continue
                order = self.store.order(leg["client_order_id"]) if leg.get("client_order_id") else None
                if order is None:
                    reason = wording.say("提交前核实中断，未发送订单，事件仍待你确认。")
                    if leg["status"] not in ("failed", "void") or not self.store.invalidate_unsubmitted(
                        number, reason
                    ):
                        continue
                    self.store.end_event_handoff(number)
                    if leg.get("notice") == leg["status"]:
                        continue  # Startup committed the urgent notice with the unsubmitted claim.
                    await self.app.raise_alert(
                        level="urgent",
                        symbol=symbol,
                        advisory_id=aid,
                        plan_step=eid,
                        prompt=True,
                        title=wording.say("{symbol}｜事件狙击已停止", symbol=symbol),
                        body=reason,
                    )
                    continue
                if (
                    not self.store.matches_handoff(row, leg, order)
                    or (
                        order["status"] == "submitted"
                        and (
                            not order["broker_order_id"]
                            or leg["status"] not in ("fired", "filled", "unfilled", "replaced")
                        )
                    )
                    or (
                        order["status"] != "submitted"
                        and (order["status"] not in ("dismissed", "rejected") or leg["status"] != "failed")
                    )
                ):
                    continue
                sent = order["status"] == "submitted" and leg["status"] in ("fired", "filled", "replaced")
            fast = row["fast"] or {}
            if (
                not row["doc_id"]
                or row["doc_id"] != fast.get("doc_id")
                or not row["sha256"]
                or row["sha256"] != fast.get("sha256")
                or fast.get("outcome") != outcome
                or outcome not in {option["key"] for option in row["outcomes"]}
            ):
                continue
            account = self.app.research.account or {}
            if (account.get("id"), account.get("paper")) != (row["account_id"], row["paper"]):
                continue
            current = self.app.planner._current(symbol)
            if not current:
                continue
            with self.store.transaction():
                if row["recovered"] and not self.store.may_restore_event(row):
                    self.store.end_event_handoff(number)
                    continue
                lines = self.app.planner.source_verdict(
                    symbol,
                    aid,
                    eid,
                    outcome,
                    (row["fast"] or {}).get("reason", ""),
                    sent=sent,
                    client_order_id=leg["client_order_id"] if sent else None,
                    doc=row["url"] or "",
                    by="双媒体核实" if row["spec"].get("form") == PAIR else "一手原文",
                )
                self.store.end_event_handoff(number)
            if leg and leg.get("notice") == leg["status"] and not lines:
                continue  # Receipt and its urgent notification were committed together.
            note = wording.say("已按原委托回执核对事件记录，没有重新发单。")
            await self.app.raise_alert(
                level="urgent",
                symbol=symbol,
                advisory_id=aid,
                plan_step=eid,
                prompt=not sent,
                title=wording.say("{symbol}｜事件回执核对", symbol=symbol),
                body="\n".join([note, *lines]),
            )

    async def cycle(self):
        await self.reconcile()
        groups = defaultdict(list)
        now = utcnow()
        rows = [r for r in reversed(self.store.event_watches()) if r["source"] == BUNDLE]
        for row in rows:
            latest = self.store.last_event_attempt(row["id"])
            if not self._recovered and (
                row["fast"] or row["review"] or (latest and latest["status"] == "reading")
            ):
                await self._stop(row, wording.say("重启前的判读未完成，未补发委托。请重新核对。"))
                continue
            if not self.current(row["spec"]):
                await self._stop(row, wording.say("监测、主体、模型或来源权限已变化，这份事件授权已作废。"))
                continue
            if eligible(row, now):
                groups[self._group(row)].append(row)
        self._recovered = True
        self._next = {k: v for k, v in self._next.items() if k in groups}
        self._issues = {k: v for k, v in self._issues.items() if k in groups}
        self._outages.keep(groups)
        for key, arms in groups.items():
            if key not in self._busy and monotonic() >= self._next.get(key, 0):
                self._next[key] = monotonic() + POLL.get(arms[0]["spec"]["form"], 10)
                self._busy.add(key)
                self.app._spawn(self._poll(key, arms))
        return 1 if groups else 30
