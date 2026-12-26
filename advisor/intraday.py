"""Intraday lab. One process and one SQLite store. Only a human can turn on observation.

A replay is a read of dated market material, never a turn of the planner or a broker. The
watcher emits expiring ideas. Only the desk can act on a confirmed plan or verify and
execute the exact recurring rules signed by the reader.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import logging
import math
import time
import zlib
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from typing import Any
from uuid import uuid4

from . import wording
from .analytics import intraday as rules
from .analytics import intraday_comparison as comparison
from .analytics.credibility import CLUSTER_SIMILARITY, noise_reason, title_similarity, title_tokens
from .intraday_agents import Agents, BudgetReached, IntradayError, initial_meter
from .sources import SourceError
from .util import MARKET_TZ, iso, market_day, parse_iso, utcnow

log = logging.getLogger("advisor")
PRESENCE = 5
PAGE = 15


def local(t: int) -> date:
    return datetime.fromtimestamp(t, MARKET_TZ).date()


def stamp(t: int) -> str:
    return iso(datetime.fromtimestamp(t, UTC))


def _pack(data: Any) -> bytes:
    return zlib.compress(json.dumps(data, separators=(",", ":"), allow_nan=False).encode(), level=2)


def _unpack(data: bytes) -> Any:
    return json.loads(zlib.decompress(data))


class _SessionNews:
    """Index immutable receipts once. A bit per observation says when a title was accepted.

    Retellings count again when earlier evidence leaves the 12-hour comparison window.
    Only an earlier *accepted* title can suppress another one. Never use a final cluster
    or a symbol link, publication or receipt that arrived after the observation.
    """

    def __init__(self, s: rules.Strategy, versions: list, cutoffs: list[int]) -> None:
        self.span = s.news_minutes * 60
        self.bits = {cut: 1 << i for i, cut in enumerate(cutoffs)}
        self.rows: list[tuple] = []
        history: dict[str, dict[str, tuple[frozenset[str], int]]] = {name: {} for name in s.symbols}
        for row in versions:
            symbols = history.keys() & row["symbols"]
            wire = row.get("source") == "rtpr"
            if not symbols or (wire and not s.include_rtpr):
                continue
            text = row["title"].strip()
            if not text or noise_reason(text):
                continue
            arrived = int(parse_iso(row["received_at"]).timestamp())
            published = parse_iso(row["published_at"]).timestamp()
            # Wire receipts truncate fractions. Wait until the following second.
            received = max(arrived, int(published)) + 1 if wire else arrived
            first = bisect_left(cutoffs, max(received, math.ceil(published)))
            end = bisect_right(cutoffs, arrived + self.span + 12 * 3600)
            if first >= end:
                continue
            tokens = title_tokens(text)
            for name in symbols:
                earlier = history[name]
                mask = (1 << end) - (1 << first)
                _, exact = earlier.get(text, (tokens, 0))
                if row["revision"] == "initial":
                    mask &= ~exact
                    if mask and len(tokens) >= 3:
                        for other, accepted in earlier.values():
                            if mask & accepted and title_similarity(tokens, other) >= CLUSTER_SIMILARITY:
                                mask &= ~accepted
                                if not mask:
                                    break
                if mask:
                    earlier[text] = (tokens, exact | mask)
                    self.rows.append((received, name, text, row["revision"], mask))
        self.rows.sort(key=lambda row: row[0])
        self.times = [row[0] for row in self.rows]

    def at(self, cutoff: int) -> dict[str, list]:
        selected: dict[str, list] = {}
        start = bisect_left(self.times, cutoff - self.span)
        end = bisect_right(self.times, cutoff)
        for received, name, text, revision, mask in reversed(self.rows[start:end]):
            if mask & self.bits[cutoff]:
                selected.setdefault(name, []).append(
                    dict(headline=text, age_sec=cutoff - received, revision=revision)
                )
        return selected


def headlines(store: Any, s: rules.Strategy, cutoff: int, versions: list | None = None) -> dict[str, list]:
    """Use the same as-of selection for live observations and replays."""
    if not s.news_minutes:
        return {}
    if versions is None:
        versions = store.intraday_news(
            stamp(cutoff - s.news_minutes * 60 - 43200), stamp(cutoff), include_rtpr=s.include_rtpr
        )
    return _SessionNews(s, versions, [cutoff]).at(cutoff)


class Tape:
    """Use the same source on both paths. No feed fallbacks, mutable day cache or missing pages."""

    def __init__(self, engine: Any):
        self.engine = engine
        self.store = engine.store
        self.market = engine.research.market
        if getattr(self.market, "name", None) not in ("demo", "alpaca") or not hasattr(
            self.market, "intraday_minutes"
        ):
            raise IntradayError("market")
        self.source = self.market.name
        self.reads: Counter = Counter()

    def check(self) -> None:
        if self.engine.research.market is not self.market:
            raise IntradayError("changed")

    async def calendar(self, s: rules.Strategy, start: date, end: date) -> tuple[list, list]:
        warm = (
            15
            if any(r.confirm == "activity" for r in s.signals)
            else int(any(r.confirm in ("gap", "fade") for r in s.signals))
        )
        items = await self.market.intraday_calendar(start - timedelta(days=32 if warm else 0), end)
        self.check()
        last = 0
        for a, b in items:
            if (
                a <= last
                or not 0 < b - a <= 390 * 60
                or (b - a) % 60
                or local(b) != local(a)
                or local(a) > end
            ):
                raise IntradayError("calendar")
            last = b
        return (
            [pair for pair in items if local(pair[0]) < start][-warm:] if warm else [],
            [pair for pair in items if local(pair[0]) >= start],
        )

    def key(self, name: str, a: int) -> str:
        return f"minute:raw-1:{self.source}:{a}:{name}"

    def _packed(self, names: list[str], sessions: list) -> dict[str, list]:
        gaps = {}
        for name in names:
            missing = [x for x in sessions if self.store.intraday_get_cache(self.key(name, x[0])) is None]
            if missing:
                gaps[name] = missing
        return gaps

    def _remember(self, name: str, missing: list, rows: list) -> None:
        blocks = {}
        for r in rows:
            blocks.setdefault(r[0] // 86400, []).append(r)
        packed = [
            (self.key(name, a), _pack([r for r in blocks.get(a // 86400, []) if a <= r[0] < b]))
            for a, b in missing
        ]
        with self.store.transaction():
            for key, payload in packed:
                self.store.intraday_set_cache(key, payload)

    @staticmethod
    async def worker(function: Any, *args: Any) -> Any:
        # A cancelling replay must not leave a worker writing into a closing SQLite store.
        work = asyncio.create_task(asyncio.to_thread(function, *args))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            await asyncio.gather(work, return_exceptions=True)
            raise

    async def prepare(self, names: list[str], sessions: list) -> None:
        if not sessions:
            return
        missing = await Tape.worker(self._packed, names, sessions)
        total = len(names) * len(sessions)
        self.reads["minutes"] += total
        self.reads["minute_hits"] += total - sum(map(len, missing.values()))
        # One historical request at a time. Give live prices, execution and the UI priority.
        for name, windows in missing.items():
            self.check()
            rows = await self.market.intraday_minutes([name], windows[0][0], windows[-1][1])
            self.check()
            await Tape.worker(self._remember, name, windows, rows[name])

    def bars(self, names: list[str], opened: int, digest: Any = None) -> dict:
        data = {}
        for name in names:
            raw = self.store.intraday_get_cache(self.key(name, opened))
            if not raw:
                raise IntradayError("coverage")
            if digest is not None:
                digest.update(self.key(name, opened).encode())
                digest.update(hashlib.sha256(raw).digest())
            data[name] = {(r[0] - opened) // 60: r[1:] for r in _unpack(raw)}
        return data

    async def book(self, symbol: str, at: int, *, closing_shares: int = 0) -> dict:
        key = f"quote:regular-1:{self.source}:{symbol}:{at}"
        self.reads["quotes"] += 1
        if raw := self.store.intraday_get_cache(key):
            self.reads["quote_hits"] += 1
            answer = _unpack(raw)
        else:
            self.check()
            answer = await self.market.intraday_quote(symbol, at)
            self.check()
            if answer:
                self.store.intraday_set_cache(key, _pack(answer))
        # A thin entry is missed. A thin *exit* is an open exposure. Never let
        # a cached first quote for one quantity stand in for a larger sale.
        if not closing_shares or (answer.get("bid_size") or 0) >= closing_shares:
            return answer
        depth = f"exit:depth-1:{self.source}:{symbol}:{at}:{closing_shares}"
        self.reads["depth"] += 1
        if raw := self.store.intraday_get_cache(depth):
            self.reads["depth_hits"] += 1
            return _unpack(raw)
        self.check()
        full = await self.market.intraday_quote(symbol, at, window=30, min_bid_size=closing_shares)
        self.check()
        if not full:
            return answer
        if (full.get("bid_size") or 0) < closing_shares:
            return full
        if answer:
            full = full | {"first": answer}
        if parse_iso(full["at"]).timestamp() > at + 3:
            full["late"] = True
        self.store.intraday_set_cache(depth, _pack(full))
        return full


def totals(counts: dict, pnl: list[float], s: rules.Study) -> dict:
    last = len(pnl) // 5
    return {
        "counts": dict(counts),
        "metrics": rules.performance(pnl, s.capital),
        "tail": rules.performance(pnl[-last:] if last else [], s.capital),
    }


def redacted(row: dict | None) -> dict | None:
    if not row:
        return None
    private = {
        "account_id",
        "orders",
        "provider",
        "baseline_orders",
        "warnings",
        "entry_id",
        "exit_id",
        "mandate_id",
        "broker_id",
        "exit_broker_id",
        "cancel_id",
        "leg_ids",
        "intent",
    }
    context = {k: v for k, v in row["context"].items() if k not in private}
    if row["context"].get("mandate_id"):
        context["automatic"] = True
    return row | {"context": context}


class Intraday:
    def __init__(self, engine: Any):
        self.engine = engine
        self.store = engine.store
        self.agents = Agents(engine)
        self.running: dict[str, asyncio.Task] = {}
        self._previews: dict[str, tuple] = {}
        self._mandate_preview: dict | None = None
        self._generation = 0
        self._here = 0.0
        self._client = ""
        self._reviewing: set[str] = set()
        self._observed: set[tuple] = set()
        self._references: dict[str, tuple] = {}
        self._leases: dict[str, tuple[str, float, int]] = {}
        self._issues: dict[str, str] = {}
        self.seal: Any = None
        self.track_generation = 0
        self._resumed = {g["id"] for g in self.store.intraday_tracks()}
        self._boot = utcnow().timestamp()
        self.issue = ""
        interrupted = self.store.intraday_busy()
        self.interrupted_tracks = [
            r["id"]
            for r in self.store.intraday_positions()
            if r["state"] == "armed" and r["context"].get("track")
        ]
        self.store.intraday_recover()
        self.interrupted = interrupted if interrupted and interrupted["state"] == "armed" else None

    def presence(self, track: str = "") -> bool:
        if not track:
            return self._here > time.monotonic()
        _, until, revision = self._leases.get(track, ("", 0, 0))
        return (
            until > time.monotonic() and (self.store.intraday_track(track) or {}).get("revision") == revision
        )

    def feeds_ready(self, run: dict | None) -> bool:
        return not rules.uses_rtpr(run) or self.engine.newsroom.feed("rtpr") is not None

    def wire_changed(self) -> None:
        for g in self.store.intraday_tracks():
            if rules.uses_rtpr(self.store.intraday_active(g["track"])):
                self.pause_track(g["track"], g["revision"])
        if rules.uses_rtpr(self.store.intraday_active()):
            self.suspend()
        elif self._mandate_preview and rules.uses_rtpr(self._mandate_preview["run"]):
            self._mandate_preview = None

    def _background(self, mandate: dict) -> str:
        """A stored grant never confers authority on a different account or replay."""
        trading = self.engine.settings["trading"]
        if not self.engine.password_set() or not trading["enabled"] or not trading["standing"]:
            return "changed"
        track = mandate.get("track", "")
        current = self.store.intraday_active(track)
        if not self.feeds_ready(current):
            return "changed"
        research = self.engine.research
        if not research.account:
            return "waiting_account"
        if (
            getattr(research.broker, "name", "") != "alpaca"
            or getattr(research.market, "name", "") != "alpaca"
            or research.market.feeds.get("stocks") != "sip"
            or (not track and not rules.mandate_matches(current, mandate, research.account))
            or (
                track
                and (
                    not current
                    or not self.seal
                    or not mandate["seal"]
                    or self.seal(mandate["id"] + mandate["signed_at"], mandate["terms"]) != mandate["seal"]
                    or rules.track_terms(self.store.intraday_run(mandate["run_id"]), mandate)
                    != mandate["terms"]
                    or mandate["account_id"] != research.account.get("id")
                    or bool(mandate["paper"]) is not research.account.get("paper")
                )
            )
        ):
            return "changed"
        return ""

    def observing(self, track: str = "") -> bool:
        if track:
            grant = self.store.intraday_track(track)
            return bool(
                grant and (grant["automatic"] or self.presence(track)) and not self._background(grant)
            )
        mandate = self.store.intraday_mandate()
        return not self._background(mandate) if mandate else self.presence()

    def ready(self) -> bool:
        mandate = self.store.intraday_mandate()
        if not mandate:
            return self.presence()
        issue = self._background(mandate)
        if issue == "changed":
            self.suspend()
            self.issue = issue
            self.engine._spawn(
                self.engine.raise_alert(
                    level="urgent",
                    title=wording.say("日内自动交易已停止"),
                    body=wording.say("账户、授权或策略条件已变更，请核对后重新授权。"),
                )
            )
        return not issue

    def status(self, offset: int = 0) -> dict:
        mandate = self.store.intraday_mandate()
        return dict(
            version=rules.VERSION,
            active=self.store.intraday_active(),
            tracks=[
                dict(
                    key=g["track"],
                    run_id=g["run_id"],
                    member=g["member"],
                    revision=g["revision"],
                    automatic=bool(g["automatic"]),
                    issue=self._background(g) or self._issues.get(g["track"], ""),
                    strategy=self.store.intraday_active(g["track"])["spec"]["strategy"],
                    funding=g["funding"],
                )
                for g in self.store.intraday_tracks()
            ],
            positions=[redacted(r) for r in self.store.intraday_positions() if r["context"].get("track")],
            automation=dict(
                account=mandate["account_id"][-6:],
                paper=bool(mandate["paper"]),
                since=mandate["signed_at"],
                issue=self._background(mandate),
            )
            if mandate
            else None,
            source=getattr(self.engine.research.market, "name", ""),
            watching=self.presence(),
            issue=self.issue,
            decision=self.engine.jev.mode("intraday"),
            history=[rules.reported(run) for run in self.store.intraday_history()],
            busy=redacted(self.store.intraday_busy()),
            live=[redacted(v) for v in self.store.intraday_recent(50, offset)],
            usage=self.store.intraday_meter(market_day().isoformat()),
            server_time=int(utcnow().timestamp()),
            presets=rules.PRESETS,
            defaults=rules.Strategy().model_dump(mode="json"),
            signal=rules.Signal().model_dump(mode="json"),
            today=market_day().isoformat(),
            news_since=self.store.intraday_news_start(),
            news_since_rtpr=self.store.intraday_news_start(include_rtpr=True),
            ideas=[
                redacted(r)
                for key in ["", *(g["track"] for g in self.store.intraday_tracks() if not g["automatic"])]
                for r in self.store.intraday_today(market_day().isoformat(), key)
                if r["state"] == "idea"
                and r["context"]["due"] > utcnow().timestamp()
                and not r["context"].get("mandate_id")
            ],
        )

    def fills_csv(self, key: str) -> Iterator[str]:
        """Bounded export for a completed run. No instructions, headlines or account data."""
        out = StringIO()
        writer = csv.writer(out)
        combined = "parallel" in self.store.intraday_run(key)["spec"]
        writer.writerow(
            [
                *(["strategy"] if combined else []),
                "date_et",
                "window",
                "symbol",
                "signal_minute",
                "entry_minute",
                "exit_minute",
                "shares",
                "buy_usd",
                "sell_usd",
                "fee_usd",
                "net_usd",
                "exit",
                "model_ms",
            ]
        )
        for start in range(0, 2000, 50):
            days = self.store.intraday_days(key, start, 50)
            for day in days:
                for event in day["context"]["events"]:
                    if event["state"] != "closed":
                        continue
                    signal = event["signal"]
                    writer.writerow(
                        [
                            *([event["member"] + 1] if combined else []),
                            day["day"],
                            signal["slot"] + 1,
                            signal["symbol"],
                            signal["minute"],
                            event["entry"],
                            event["exit"],
                            event["quantity"],
                            event["buy"],
                            event["sell"],
                            event["fees"],
                            event["pnl"],
                            event["reason"],
                            event["decision"]["ms"] + event.get("final_vote", {}).get("ms", 0),
                        ]
                    )
            yield out.getvalue()
            if len(days) < 50:
                return
            out.seek(0)
            out.truncate()

    def compare(self, selected: dict) -> dict:
        rows = comparison.comparable(selected, self.store.intraday_history())
        risk = None
        if len(rows) >= 4:
            curves = [self.store.intraday_curve(r["id"]) for r in rows]
            sessions = {tuple(d["day"] for d in curve) for curve in curves}
            if len(sessions) == 1:
                risk = comparison.selection_risk([[d["pnl"] for d in curve] for curve in curves])
        return {"rows": rows, "risk": risk}

    def diagnostics(self, run: dict, page: list[dict]) -> dict:
        """Explain old 'sizing' and 'gap' records without rewriting the evidence or their results."""
        info = run["context"]
        counts = info.get("counts", {})
        legacy = "fill_policy" not in info
        sizes = {k: counts.get(k, 0) for k in ("price_tick", "ticket_limit", "capital_limit", "loss_limit")}
        short = []
        if counts.get("gap") or counts.get("exit_thin") or (legacy and counts.get("sizing")):
            strategy = rules.study_from(run["spec"]).strategy
            # Enrich only this decoded response. The original event state, stored
            # snapshot and digest are all retained, including on old reports.
            if legacy:
                for day in page:
                    for event in day["context"]["events"]:
                        if event["state"] == "sizing":
                            signal = event["signal"]
                            event["explanation"] = rules.size_issue(strategy.at(signal["slot"]), signal)
                        elif event["state"] == "gap":
                            bid = event.get("exit_book") or {}
                            if bid.get("bid") and (bid.get("bid_size") or 0) < event["ticket"]["shares"]:
                                event["explanation"] = "thin"
            for row in self.store.intraday_exceptions(run["id"]):
                for event in row["context"]["events"]:
                    signal = event["signal"]
                    if legacy and event["state"] == "sizing":
                        sizes[rules.size_issue(strategy.at(signal["slot"]), signal)] += 1
                    elif event["state"] in ("gap", "exit_thin"):
                        bid = event.get("exit_book") or {}
                        shares = event["ticket"]["shares"]
                        if bid.get("bid") and (bid.get("bid_size") or 0) < shares:
                            short.append(
                                dict(
                                    day=row["day"],
                                    symbol=signal["symbol"],
                                    shares=shares,
                                    available=bid.get("bid_size") or 0,
                                )
                            )
        return {"sizes": sizes, "short_bids": len(short), "examples": short[:5], "legacy": legacy}

    async def _policies(self, study: rules.Study) -> dict:
        if isinstance(study, rules.Combination):
            return {"version": "parallel-1", "members": [await self.agents.policy(s) for s in study.members]}
        return await self.agents.policy(study.strategy)

    async def preview(self, study: rules.Study) -> dict:
        tape = Tape(self.engine)
        if study.end > market_day():
            raise IntradayError("future")
        if study.execution == "quotes" and not hasattr(tape.market, "intraday_quote"):
            raise IntradayError("quotes")
        policy = await self._policies(study)
        tape.check()
        self._previews = {k: v for k, v in self._previews.items() if v[0] > time.monotonic()}
        if len(self._previews) > 64:
            self._previews.pop(next(iter(self._previews)))
        token = uuid4().hex
        self._previews[token] = (time.monotonic() + 600, study, policy, tape)
        result = dict(token=token, source=tape.source, policy=policy, decision=0, astra=0, weighted=0)
        for s in study.members:
            slots = len(s.schedule(390)) * (1 + (study.end - study.start).days)
            result["decision"] += min(s.decisions, slots * sum(r.agent == "decision" for r in s.steps))
            result["astra"] += min(s.astras, slots * sum(r.agent == "astra" for r in s.steps))
            if s.needs("decision") or s.needs("astra"):
                result["weighted"] += s.weighted_tokens
        return result

    def start(self, token: str) -> dict:
        if self.running:
            raise IntradayError("running")
        preview = self._previews.pop(token, None)
        if not preview or preview[0] < time.monotonic():
            raise IntradayError("preview")
        _, study, policy, tape = preview
        tape.check()
        key = uuid4().hex
        spec = study.model_dump(mode="json")
        info = {
            "policy": policy,
            "source": tape.source,
            "fill_policy": "sized-exit-1",
            "processed": 0,
            "total": 0,
            "usage": initial_meter(),
            "fingerprint": hashlib.sha256(
                json.dumps([spec, policy, tape.source], sort_keys=True).encode()
            ).hexdigest(),
        }
        self.store.intraday_create(key, spec, info)
        task = asyncio.create_task(self.run(key, study, policy, tape, info))
        self.running[key] = task

        def done(_: Any) -> None:
            self.running.pop(key, None)
            if task.cancelled():
                self.store.intraday_progress(key, info, "stopped")

        task.add_done_callback(done)
        return {"id": key}

    async def stop(self, key: str) -> None:
        if task := self.running.get(key):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        for key in list(self.running):
            await self.stop(key)

    async def _session(
        self,
        tape: Tape,
        study: rules.Study,
        policy: dict,
        meter: dict,
        opened: int,
        length: int,
        bars: dict,
        prior: list,
        counts: Counter,
        versions: list | None = None,
    ) -> tuple[float, dict]:
        members = study.members
        many = len(members) > 1
        schedule = []
        news = {}
        for at, base in enumerate(members):
            windows = base.schedule(length)
            schedule.extend((minute, at, slot) for minute, slot in windows)
            if base.news_minutes and versions is not None:
                cutoffs = sorted({opened + minute * 60 for minute, _ in windows})
                news[at] = await Tape.worker(_SessionNews, base, versions[at] if many else versions, cutoffs)
        opportunities = []
        seen = 0
        conflicts = [Counter() for _ in members]
        profits = [0.0] * len(members)
        losses = [0.0] * len(members)
        trades = [0] * len(members)
        free = [0] * len(members)
        # Reserve at the observation, before any arrival quote or fill is known. A later
        # signal can only reuse the cash and symbol after the minute of resolution.
        reserved: dict[str, tuple[int, float]] = {}
        peak = 0.0
        for i, (minute, at, slot) in enumerate(sorted(schedule)):
            if i % 8 == 0:
                await asyncio.sleep(0)
            base = members[at]
            if minute < free[at] or trades[at] >= base.daily_trades or losses[at] >= base.daily_loss:
                continue
            checks = policy["members"][at] if many else policy
            usage = meter[at] if many else meter
            tape.check()
            s = base.at(slot)
            cutoff = opened + minute * 60
            stories = news[at].at(cutoff) if at in news else headlines(self.store, s, cutoff)
            if not s.signals[slot].news_ready(minute, stories):
                continue
            c = rules.candidate(s, slot, minute, bars, stories, prior[at] if many else prior)
            if not c:
                continue
            seen += 1
            counts["signals"] += 1
            if c["news"]:
                counts["with_news"] += 1
            row = {"signal": c}
            if many:
                row["member"] = at
            if len(opportunities) < 50:
                opportunities.append(row)
            order = rules.envelope(s, c, s.hold, losses[at], replay=True)
            if not order:
                issue = rules.size_issue(s, c)
                counts[issue] += 1
                if issue != "price_tick":
                    counts["sizing"] += 1
                row["state"] = issue
                continue
            if order["limit_price"] > s.ticket_usd:
                row["funded_share"] = True
                counts["funded_share"] += 1
            name = c["symbol"]
            if many:
                reserved = {k: v for k, v in reserved.items() if minute <= v[0]}
                booked = sum(v[1] for v in reserved.values())
                amount = order["limit_price"] * order["shares"]
                if name in reserved or booked + amount > study.capital + 1e-8:
                    row["state"] = "symbol_taken" if name in reserved else "pool_limit"
                    conflicts[at][row["state"]] += 1
                    counts[row["state"]] += 1
                    continue
            decision = await self.agents.evaluate(s, c, checks, usage)
            row["decision"] = decision
            if not decision["eligible"]:
                row["state"] = "abstain"
                counts["abstain"] += 1
                continue
            vote = await self.agents.gate(s, c, decision, checks, usage)
            if vote:
                row["final_vote"] = vote
                if vote["action"] != "take" or vote["ms"] > 4000:
                    counts["veto"] += 1
                    row["state"] = "veto"
                    free[at] = minute + s.delay + 1
                    continue
            entry = minute + s.delay
            order["hold"] = min(order["hold"], max(5, decision["hold"]))
            book = None
            if study.execution == "quotes":
                # A signed veto takes time too. Never look up a price before that vote arrived.
                lag = (vote.get("ms", 0) + 999) // 1000
                book = await tape.book(name, opened + entry * 60 + 2 + lag)
            outcome = rules.fill(s, order, bars[name], entry, book=book)
            if outcome["state"] == "need_bid":
                end = await tape.book(name, opened + outcome["exit"] * 60 + 5, closing_shares=order["shares"])
                if end.get("late"):
                    counts["late_bid"] += 1
                if end.get("first"):
                    counts["depth_fills"] += 1
                outcome = rules.fill(s, order, bars[name], entry, book=book, liquidation=end)
                row["exit_book"] = end
            if book:
                row["entry_book"] = book
            row.update(ticket=order, **outcome)
            counts[outcome["state"]] += 1
            if outcome["state"] in ("gap", "exit_thin"):
                # Do not use an unpriced open position as a free slot at the next signal.
                if row not in opportunities:
                    opportunities.append(row)
                break
            # Reserve the review slot even if the broker could not have taken the order.
            free[at] = entry + 1
            if many:
                reserved[name] = (outcome.get("exit", entry), amount)
                peak = max(peak, booked + amount)
            if outcome["state"] != "closed":
                continue
            if row not in opportunities:
                opportunities.append(row)
            free[at] = outcome["exit"] + 1
            trades[at] += 1
            profits[at] += outcome["pnl"]
            losses[at] += max(0, -outcome["pnl"])
            counts["wins"] += int(outcome["pnl"] > 0)
            counts[outcome["reason"]] += 1
            if any(step.action == "review" for step in s.steps):
                review = await self.agents.evaluate(
                    s, c, checks, usage, closed=row | {"duration": outcome["exit"] - entry}
                )
                row["review"] = review["trace"]
        detail = {"events": opportunities, "omitted": max(0, seen - len(opportunities))}
        if many:
            # Cost basis of simulated fills, distinct from the pre-entry reservation.
            # Count the exit minute too. These totals never feed back into selection.
            changes = Counter()
            for event in opportunities:
                if event["state"] == "closed":
                    cost = event["quantity"] * event["buy"]
                    changes[event["entry"]] += cost
                    changes[event["exit"] + 1] -= cost
            held = high = 0.0
            for minute in sorted(changes):
                held += changes[minute]
                high = max(high, held)
            detail.update(
                profits=profits,
                conflicts=[dict(c) for c in conflicts],
                peak_reserved=round(peak, 2),
                peak_invested=round(high, 2),
            )
        return sum(profits), detail

    async def run(self, key: str, study: rules.Study, policy: dict, tape: Tape, info: dict) -> None:
        started = time.monotonic()
        members = study.members
        many = len(members) > 1
        symbols = sorted({name for member in members for name in member.symbols})
        # Only used to request the longest warmup, never to rank across universes.
        warmup = study.strategy.model_copy(update={"signals": [w for s in members for w in s.signals]})
        meters = [initial_meter() for _ in members] if many else [info["usage"]]
        prior = [deque(maxlen=15) for _ in members]
        contribution = [[] for _ in members]
        conflicts = [Counter() for _ in members]
        news_days = Counter()
        state = "failed"
        pnl = []
        counts = Counter()
        observed = Counter()
        years: dict[str, list] = {}
        slots = [[dict(trades=0, wins=0, net=0.0) for _ in s.signals] for s in members]
        digest = hashlib.sha256()
        evidence = hashlib.sha256()
        try:
            warm, sessions = await tape.calendar(warmup, study.start, study.end)
            if not sessions:
                raise IntradayError("calendar")
            if sessions[-1][1] + 60 > utcnow().timestamp():
                raise IntradayError("future")
            for s in members:
                if not s.news_minutes:
                    continue
                first = self.store.intraday_news_start(include_rtpr=s.include_rtpr)
                if not first or market_day(parse_iso(first)) > local(sessions[0][0]):
                    raise IntradayError("no_news")
                info["news_since"] = max(first, info.get("news_since", first))
            info.update(total=len(sessions), warmup=len(warm))
            self.store.intraday_progress(key, info)
            all_days = warm + sessions
            for pos in range(0, len(all_days), PAGE):
                group = all_days[pos : pos + PAGE]
                await tape.prepare(symbols, group)
                for a, b in group:
                    tape.check()
                    length = (b - a) // 60
                    evidence.update(f"{a}:{b}".encode())
                    bars = await Tape.worker(tape.bars, symbols, a, evidence)
                    # Coverage is diagnostic, never a reason to select names from the future.
                    if a >= sessions[0][0]:
                        counts["expected"] += length * len(symbols)
                        counts["observed"] += sum(map(len, bars.values()))
                        observed.update({symbol: len(rows) for symbol, rows in bars.items()})
                        if any(not any(bars.get(name) for name in s.symbols) for s in members):
                            raise IntradayError("coverage")
                        day = local(a).isoformat()
                        versions = [None] * len(members)
                        has_news = False
                        for at, s in enumerate(members):
                            if not s.news_minutes:
                                continue
                            start = stamp(a - s.news_minutes * 60)
                            versions[at] = [
                                r
                                for r in self.store.intraday_news(
                                    stamp(a - s.news_minutes * 60 - 43200),
                                    stamp(b),
                                    include_rtpr=s.include_rtpr,
                                )
                                if set(r["symbols"]).intersection(s.symbols)
                            ]
                            evidence.update(json.dumps(versions[at], sort_keys=True).encode())
                            if any(r["received_at"] >= start for r in versions[at]):
                                news_days[at] += 1
                                has_news = True
                        if has_news:
                            counts["news_days"] += 1
                        value, detail = await self._session(
                            tape,
                            study,
                            policy,
                            meters if many else meters[0],
                            a,
                            length,
                            bars,
                            [list(p) for p in prior] if many else list(prior[0]),
                            counts,
                            versions if many else versions[0],
                        )
                        if many:
                            for field in ("peak_reserved", "peak_invested"):
                                info[field] = max(info.get(field, 0), detail[field])
                            for at, profit in enumerate(detail["profits"]):
                                contribution[at].append(profit)
                                conflicts[at].update(detail["conflicts"][at])
                        digest.update(json.dumps([day, detail], sort_keys=True).encode())
                        self.store.intraday_day(key, day, value, detail)
                        pnl.append(value)
                        years.setdefault(day[:4], []).append(value)
                        for event in detail["events"]:
                            if event["state"] == "closed":
                                slot = slots[event.get("member", 0)][event["signal"]["slot"]]
                                slot["trades"] += 1
                                slot["wins"] += int(event["pnl"] > 0)
                                slot["net"] += event["pnl"]
                        info.update(processed=len(pnl), through=day)
                        if len(pnl) % 5 == 0 or any(m.steps for m in members):
                            self.store.intraday_progress(key, info | {"counts": dict(counts)})
                    for at, s in enumerate(members):
                        prior[at].append(rules.prior_day(s, {name: bars[name] for name in s.symbols}, length))
                    await asyncio.sleep(0)
            if policy != await self._policies(study):
                raise IntradayError("changed")
            tape.check()
            if any(not observed[name] for name in symbols):
                raise IntradayError("coverage")
            if any(s.news_minutes and not news_days[at] for at, s in enumerate(members)):
                raise IntradayError("no_news")
            if counts["exit_thin"]:
                raise IntradayError("exit_thin")
            if counts["gap"]:
                raise IntradayError("gap")
            if any(m["errors"] for m in meters):
                raise IntradayError("inference")
            info["years"] = {year: rules.performance(values, study.capital) for year, values in years.items()}
            info["windows"] = [
                r | {"net": round(r["net"], 2)} | ({"member": at, "slot": i} if many else {})
                for at, windows in enumerate(slots)
                for i, r in enumerate(windows)
            ]
            if many:
                info["members"] = [
                    dict(
                        metrics=rules.performance(values, members[at].capital),
                        usage=meters[at],
                        conflicts=dict(conflicts[at]),
                        trades=sum(r["trades"] for r in slots[at]),
                    )
                    for at, values in enumerate(contribution)
                ]
            info["interval"] = await Tape.worker(rules.uncertainty, pnl)
            state = "complete"
        except BudgetReached:
            state = "capped"
        except asyncio.CancelledError:
            state = "stopped"
            raise
        except IntradayError as error:
            info["error"] = str(error)
        except SourceError:
            info["error"] = "source"
        except Exception as error:
            info["error"] = "internal"
            log.warning("intraday run %s failed (%s)", key, type(error).__name__)
        finally:
            if many:
                info["usage"] = {k: sum(m[k] for m in meters) for k in initial_meter()}
            info.update(totals(counts, pnl, study), minutes=dict(observed))
            info.update(elapsed_ms=round(1000 * (time.monotonic() - started)), reads=dict(tape.reads))
            info["digest"] = digest.hexdigest()
            info["tape"] = evidence.hexdigest()
            self.store.intraday_progress(key, info, state)

    def _switch(
        self, key: str | None, funds: rules.LiveFunds | None = None, *, mandate: dict | None = None
    ) -> None:
        if key and not self.feeds_ready(self.store.intraday_run(key)):
            raise IntradayError("changed")
        armed = self.store.intraday_busy()
        previous = self.store.intraday_mandate()
        if not self.store.intraday_activate(key, funds.model_dump() if funds else None, mandate=mandate):
            raise IntradayError("funding_busy")
        self._mandate_preview = None
        self._generation += 1
        if previous:
            self.store.log("intraday", wording.say("日内自动交易授权已撤销。"), "warning")
        if mandate:
            self.store.log("intraday", wording.say("已确认日内策略，后台自动交易已开启。"), "warning")
            self.engine._wakes["intraday"].set()
        if armed and armed["state"] == "armed":
            self.engine._spawn(self.notice(self.store.intraday_live(armed["id"])))
        self._references.pop("", None)
        self._observed = {k for k in self._observed if "." in k[0][0]}
        self._here = 0
        self.issue = ""
        self.engine.hub.publish("intraday", {"active": key})

    async def preview_mandate(
        self,
        key: str,
        funding: rules.LiveFunds,
        revision: int,
        expected_watch: str,
        expected_revision: int,
        read_account: Any,
    ) -> dict:
        run = self.store.intraday_run(key)
        before = self.store.intraday_active() or {}
        if (
            not run
            or run["funding_revision"] != revision
            or expected_watch != before.get("id", "")
            or expected_revision != before.get("funding_revision", 0)
        ):
            raise IntradayError("funding_changed")
        if self.store.intraday_busy():
            raise IntradayError("funding_busy")
        if not self.feeds_ready(run):
            raise IntradayError("changed")
        terms = rules.mandate_terms(run, funding)
        if not terms:
            raise IntradayError("rules_only")
        generation = self._generation
        account = await read_account()
        if generation != self._generation or run != self.store.intraday_run(key) or not self.feeds_ready(run):
            raise IntradayError("funding_changed")
        token = uuid4().hex
        self._mandate_preview = dict(
            token=token,
            key=key,
            generation=generation,
            expires=time.monotonic() + 180,
            run=run,
            before=before,
            funding=funding,
            terms=terms,
            account=account,
        )
        return dict(
            confirmation=token,
            account=account[0][-6:],
            paper=account[1],
            funding=funding.model_dump(),
            strategy=run["spec"]["strategy"],
            grace=rules.LATE,
            cancel_after=rules.ENTRY_LIFE,
            terms=terms[:12],
        )

    async def authorise_mandate(self, key: str, token: str, read_account: Any) -> None:
        held = self._mandate_preview
        if not held or key != held["key"] or token != held["token"] or held["expires"] <= time.monotonic():
            raise IntradayError("preview")
        self._mandate_preview = None
        account = await read_account()
        run = self.store.intraday_run(key)
        if (
            held["expires"] <= time.monotonic()
            or held["generation"] != self._generation
            or held["account"] != account
            or not run
            or run != held["run"]
            or (self.store.intraday_active() or {}) != held["before"]
            or rules.mandate_terms(run, held["funding"]) != held["terms"]
        ):
            raise IntradayError("changed")
        self._switch(
            key,
            held["funding"],
            mandate=dict(
                id=uuid4().hex,
                terms=held["terms"],
                signed_at=iso(utcnow()),
                revision=run["funding_revision"] + 1,
                account_id=account[0],
                paper=account[1],
            ),
        )

    async def activate(
        self,
        key: str,
        funding: rules.LiveFunds | None = None,
        *,
        revision: int | None = None,
        expected_watch: str | None = None,
    ) -> None:
        if key:
            before = self.store.intraday_active()
            # A stale editor must not restart a paused watch or replace a newer one.
            if expected_watch is not None and expected_watch != (before or {}).get("id", ""):
                raise IntradayError("funding_changed")
            record = self.store.intraday_run(key)
            if not record or record["state"] != "complete" or "parallel" in record["spec"]:
                raise IntradayError("incomplete")
            if not self.feeds_ready(record):
                raise IntradayError("changed")
            s = rules.Study.model_validate(record["spec"]).strategy
            current = rules.watch_funds(record, s)
            funding = funding or current
            if revision is not None and revision != record["funding_revision"]:
                raise IntradayError("funding_changed")
            if record["active"] and funding == current and not self.store.intraday_mandate():
                return
            if (
                await self.agents.policy(s) != record["context"]["policy"]
                or Tape(self.engine).source != record["context"]["source"]
            ):
                raise IntradayError("changed")
            if before != self.store.intraday_active() or record != self.store.intraday_run(key):
                raise IntradayError("changed")
        self._switch(key or None, funding)

    async def last_check(self, row: dict) -> bool:
        track = row["context"].get("track", "")
        run = self.store.intraday_active(track)
        if (
            not self.observing(track)
            or not run
            or not rules.same_watch(run, row)
            or utcnow().timestamp() > row["context"]["due"] + rules.LATE
        ):
            return False
        c = row["context"]
        s = rules.Study.model_validate(run["spec"]).strategy.at(c["signal"]["slot"])
        policy = run["context"]["policy"]
        if policy != await self.agents.policy(s):
            return False
        vote = await self.agents.gate(s, c["signal"], c["decision"], policy, initial_meter(), row["day"])
        if vote:
            if not self.store.intraday_change(row, "armed", final_vote=vote):
                return False
            row["context"]["final_vote"] = vote
            return vote["action"] == "take" and vote["ms"] <= 4000
        return True

    async def review(self, row: dict, *, requested: bool = False) -> dict:
        if row["state"] != "closed":
            raise IntradayError("incomplete")
        c = row["context"]
        if c.get("review"):
            return c["review"]
        run = self.store.intraday_run(row["run_id"])
        if c.get("track"):
            run = rules.track_run(run, c["member"])
        s = rules.Study.model_validate(run["spec"]).strategy.at(c["signal"]["slot"])
        policy = run["context"]["policy"]
        if requested:
            s = s.model_copy(update={"steps": [rules.Step(agent="astra", action="review")]})
            policy = await self.agents.policy(s)
        elif not any(step.action == "review" for step in s.steps):
            return []
        if row["id"] in self._reviewing:
            raise IntradayError("running")
        self._reviewing.add(row["id"])
        try:
            answer = await self.agents.evaluate(
                s, c["signal"], policy, initial_meter(), day=market_day().isoformat(), closed=c
            )
            if any(r.get("action") == "error" for r in answer["trace"]):
                raise IntradayError("inference")
            self.store.intraday_change(row, "closed", review=answer["trace"])
            return answer["trace"]
        finally:
            self._reviewing.discard(row["id"])

    async def notice(self, row: dict) -> None:
        state = row["state"]
        texts = {
            "armed": wording.say("日内策略已匹配一次授权，入场前将再次核对账户、报价和风险限额。"),
            "entry": wording.say("日内买单已提交，正在核实成交和保护单。"),
            "cancel": wording.say("已请求撤去日内余单或保护单，等待券商确认。"),
            "closing": wording.say("已按授权提交日内平仓单，等待成交。"),
            "closed": wording.say("日内交易已平仓，请查看成交与复盘。"),
            "open": wording.say("已核实日内成交。系统正在跟踪保护单和退出时间。"),
            "miss": wording.say("日内订单未成交或未提交。"),
            "expired": wording.say(
                "盯盘暂停、连接中断、服务重启或策略已切换，本笔入场计划已过期，未提交买单。"
            ),
            "blocked": wording.say("日内自动操作已暂停，请立即到券商接管。") + row.get("receipt_summary", ""),
        }
        self.engine.hub.publish("intraday", {"id": row["id"], "symbol": row["symbol"]})
        if state in texts:
            self.engine._spawn(
                self.engine.raise_alert(
                    level="urgent",
                    trade_result=state in ("open", "closed") and not row["context"].get("problem"),
                    title=wording.say("日内交易台 · {name}", name=row["symbol"]),
                    body=texts[state] + " " + row["context"].get("problem", ""),
                )
            )
        if state == "closed":
            try:
                await self.review(row)
            except IntradayError as error:
                self.issue = str(error)

    def pause_track(self, track: str, revision: int) -> None:
        row = self.store.intraday_busy(track)
        if not self.store.pause_track(track, revision):
            raise IntradayError("funding_changed")
        self._leases.pop(track, None)
        self._references.pop(track, None)
        self._issues.pop(track, None)
        self._observed = {key for key in self._observed if key[0][0] != track}
        if row and row["state"] == "armed":
            self.engine._spawn(self.notice(self.store.intraday_live(row["id"])))
        self.engine.hub.publish("intraday", {})

    def suspend_tracks(self) -> None:
        self.track_generation += 1
        for grant in self.store.intraday_tracks():
            self.pause_track(grant["track"], grant["revision"])

    def suspend(self, *, all_tracks: bool = False) -> None:
        if all_tracks:
            self.suspend_tracks()
        self._switch(None)

    def lost_focus(self, track: str = "") -> None:
        if track:
            self._leases.pop(track, None)
        else:
            self._here = 0
        row = self.store.intraday_busy(track)
        if (
            row
            and row["state"] == "armed"
            and not row["context"].get("mandate_id")
            and self.store.intraday_change(row, "expired")
        ):
            self.engine._spawn(self.notice(self.store.intraday_live(row["id"])))

    def present(self, key: str, client: str = "", visible: bool = True, revision: int = 0) -> bool:
        if "." in key:
            grant = self.store.intraday_track(key)
            if not grant or grant["automatic"] or revision != grant["revision"]:
                return False
            if visible:
                if key in self._leases and not self.presence(key):
                    self.lost_focus(key)
                self._leases[key] = (client, time.monotonic() + PRESENCE, revision)
            elif key in self._leases and self._leases[key][0] == client:
                self.lost_focus(key)
            return self.presence(key)
        if (
            key
            and (self.store.intraday_active() or {}).get("id") == key
            and not self.store.intraday_mandate()
        ):
            if visible:
                if self._here and not self.presence():
                    self.lost_focus()
                self._client = client
                self._here = time.monotonic() + PRESENCE
            elif client == self._client:
                self.lost_focus()
            return self.presence()
        return False

    async def scan(self) -> None:
        """Scan independent watches without letting a failure in one cancel the others."""

        async def scan_track(grant: dict) -> None:
            key = grant["track"]
            try:
                if not self.presence(key):
                    self.lost_focus(key)
                issue = self._background(grant)
                if issue == "changed":
                    self.pause_track(key, grant["revision"])
                    self.engine._spawn(
                        self.engine.raise_alert(
                            level="urgent",
                            title=wording.say("日内自动交易已停止"),
                            body=wording.say("账户、授权或策略条件已变更，请核对后重新授权。"),
                        )
                    )
                    return
                if not issue:
                    await self._scan(key)
            except IntradayError as error:
                self._issues[key] = str(error)
            except SourceError:
                self._issues[key] = "source"

        # Join all scans even if one source fails. A new tick cannot duplicate an in-flight scan.
        results = await asyncio.gather(
            self._scan(""), *(scan_track(g) for g in self.store.intraday_tracks()), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _scan(self, track: str) -> None:
        """The caller ticks from the dashboard's lifetime, not from an assistant or a research run."""
        if not self.observing(track) or self.store.intraday_busy(track):
            return
        run = self.store.intraday_active(track)
        if not run:
            return
        if not self.feeds_ready(run):
            raise IntradayError("changed")
        tape = Tape(self.engine)
        info = run["context"]
        if tape.source != info["source"]:
            raise IntradayError("changed")
        s = rules.Study.model_validate(run["spec"]).strategy
        now = int(utcnow().timestamp())
        today = local(now)
        funds = rules.watch_funds(run, s)
        key = (track or run["id"], run["funding_revision"], today, id(tape.market))
        if track not in self._references or self._references[track][0] != key:
            warm, sessions = await tape.calendar(s, today, today)
            prior = []
            if sessions and warm:
                await tape.prepare(s.symbols, warm)
                for a, b in warm:
                    bars = await Tape.worker(tape.bars, s.symbols, a)
                    prior.append(rules.prior_day(s, bars, (b - a) // 60))
            if not self.observing(track) or self.store.intraday_active(track) != run:
                return
            self._references[track] = (key, sessions, prior)
            self._observed = {k for k in self._observed if k[0][0] != key[0]}
        _, sessions, prior = self._references[track]
        if not sessions:
            return
        a, b = sessions[0]
        now = int(utcnow().timestamp())
        m = (now - a - rules.PUBLICATION) // 60
        due = [
            (minute, i)
            for minute, i in s.schedule((b - a) // 60)
            if minute == m and (key, m, i) not in self._observed
        ]
        if not due or now + rules.HUMAN > a + (m + s.delay) * 60:
            return
        if track:
            self._issues.pop(track, None)
        else:
            self.issue = ""
        day = today.isoformat()
        previous = self.store.intraday_today(day, track)
        # A price window is as of its cutoff, not the later poll that reads it. Even
        # if the desk is free by then, exclude the just-resolved entry or exit minute
        # exactly as _session does. A later review must not reset that clock.
        cutoff = a + m * 60
        mandate = self.store.intraday_mandate(track)
        signed = self.store.intraday_track(track) if track else mandate
        if signed and (
            parse_iso(signed["signed_at"]).timestamp() > cutoff
            or (signed["id"] in self._resumed and self._boot > cutoff)
        ):
            return  # Never pick up a window observed before this grant or restart.
        if any(
            (r["state"] == "idea" and r["context"]["due"] > now)
            or r["context"].get("resolved_at", 0) >= cutoff
            for r in previous
        ):
            return
        done = self.store.intraday_closed(day, track, run["id"])
        if len(done) >= s.daily_trades:
            return
        loss = sum(max(0, -r["context"]["pnl"]) for r in done)
        if loss >= funds.daily_loss:
            return
        # An event-only scan with no new receipt need not ask a price feed or model for anything.
        stories = headlines(self.store, s, cutoff)
        slots = []
        for minute, i in due:
            w = s.signals[i]
            if not w.news_ready(minute, stories):
                self._observed.add((key, m, i))
                continue
            slots.append((minute, i))
        if not slots:
            return
        if info["policy"] != await self.agents.policy(s):
            raise IntradayError("changed")
        if not self.observing(track) or self.store.intraday_active(track) != run:
            return
        windows = [s.signals[i] for _, i in slots]
        names = sorted({name for window in windows for name in (window.symbols or s.symbols)})
        offset = min(0 if w.confirm in ("gap", "fade") else m - w.lookback for w in windows)
        raw = await tape.market.intraday_minutes(names, a + offset * 60, a + m * 60)
        bars = {name: {(r[0] - a) // 60: r[1:] for r in rows} for name, rows in raw.items()}
        tape.check()
        for minute, i in slots:
            self._observed.add((key, m, i))
            ident = f"{track or run['id']}-{a}-{m}-{i}"
            if self.store.intraday_live(ident):
                continue
            slot = s.at(i)
            c = rules.candidate(slot, i, minute, bars, stories, prior)
            if not c:
                continue
            if not self.observing(track) or self.store.intraday_active(track) != run:
                return
            if not rules.envelope(slot, c, slot.hold, loss, funds=funds):
                if track:
                    self._issues[track] = rules.size_issue(slot, c, funds=funds)
                else:
                    self.issue = rules.size_issue(slot, c, funds=funds)
                continue
            meter = initial_meter()
            decision = await self.agents.evaluate(slot, c, info["policy"], meter, day=day)
            tape.check()
            due_at = a + (m + s.delay) * 60
            timely = utcnow().timestamp() + rules.HUMAN <= due_at
            if self.store.intraday_active(track) != run or not self.observing(track):
                return
            eligible = decision["eligible"] and timely and not self.store.intraday_busy(track)
            ticket = rules.envelope(slot, c, decision["hold"], loss, funds=funds)
            context = dict(
                funding_revision=run["funding_revision"],
                funding=funds.model_dump(),
                signal=c,
                ticket=ticket,
                decision=decision,
                due=due_at,
                until=due_at + ticket["hold"] * 60,
                close=b,
                source=tape.source,
            )
            if track:
                context.update(track=track, member=run["member"], name=s.name)
            state = "idea" if eligible else ("abstain" if timely else "expired")
            if mandate:
                context["mandate_id"] = mandate["id"]
            added = self.store.intraday_add(
                dict(id=ident, run_id=run["id"], symbol=c["symbol"], day=day, state=state, context=context)
            )
            if added and eligible:
                self.engine.hub.publish("intraday", {"id": ident, "symbol": c["symbol"]})
                return
