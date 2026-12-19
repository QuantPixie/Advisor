"""Read-only alerts and a point-in-time ledger for decision research."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from . import wording
from .analytics.plan import checkpoint_time
from .analytics.replay import (
    COST_BPS,
    GRACE,
    MAX_BOOK_AGE,
    at_horizon,
    expected_open,
    moment,
    outcomes,
    reading,
    summary,
)
from .riskbook import put_snapshot
from .sources import SourceError, execution_quotes
from .store import Store
from .util import finite, is_market_open, iso, market_day, stocks_trade, utcnow

log = logging.getLogger("advisor")
STATES = frozenset({"observing", "recovered", "unconfirmed", "due", "sent", "extreme", "sustained"})
NEWS_SIGNALS = frozenset(
    {
        "reprint",
        "restatement",
        "old_fact",
        "old_news",
        "duplicate",
        "withdrawn",
        "retraction",
        "corrected",
        "correction",
        "headline_mismatch",
        "title_mismatch",
        "contradiction",
    }
)
LOOKBACK = timedelta(minutes=20)
CONFIRM_FOR = timedelta(minutes=5)
RECOVERY_SPREAD = 0.003
FEED_LIMIT = 50


def _key(advisory: dict[str, Any], step: dict[str, Any]) -> str:
    return f"stop:{advisory['id']}:{step['id']}"


def _facts(store: Store, symbol: str, at: datetime) -> list[dict[str, Any]]:
    facts = store.company_facts(symbol, as_of=iso(at), limit=25)
    return [
        fact
        for fact in facts
        if (received := moment(fact.get("received_at")))
        and received <= at
        and not fact.get("legacy")
        and not fact.get("superseded")
        and str(fact.get("origin") or "").lower() not in {"estimated", "unknown", "backfill"}
        and fact.get("received_at_quality") not in {"estimated", "unknown"}
    ]


def record_stop(
    store: Store,
    advisory: dict[str, Any],
    step: dict[str, Any],
    quote: dict[str, Any],
    *,
    shares: float | None = None,
    put: dict[str, Any] | None = None,
    pre_quote: dict[str, Any] | None = None,
    research: Any = None,
    now: datetime | None = None,
) -> None:
    """Remember the first observation and what was then known; caller keeps control of the stop."""
    try:
        at = now or utcnow()
        symbol = advisory["symbol"]
        evidence = {
            "plan_id": advisory["id"],
            "step_id": step["id"],
            "level": step.get("price"),
            "basis": step.get("basis"),
            "shares": finite(shares),
            "market": reading(quote, at),
            "facts": _facts(store, symbol, at)[:8],
        }
        event = _next_event(advisory, at)
        if event:
            evidence["wait_event"] = event
        if research is not None:
            evidence["market_source"] = getattr(research.market, "name", None)
            if put is None and evidence["market"]["price"]:
                put = put_snapshot(research, symbol, stop=finite(step.get("price")))
        if put is not None:
            stamp = moment(put.get("quote_at") or put.get("seen_at"))
            if stamp and timedelta(0) <= at - stamp <= MAX_BOOK_AGE:
                evidence["put"] = {
                    key: put.get(key)
                    for key in ("contract", "expiry", "strike", "bid", "ask", "quote_at", "feed")
                }
        if pre_quote is not None:
            # Only a quote supplied for a prior recorded decision, never selected in hindsight.
            previous = moment(pre_quote.get("seen_at"))
            if previous and previous < at:
                evidence["pre_market"] = reading(pre_quote, previous) | {"seen_at": iso(previous)}
        store.add_replay(symbol, _key(advisory, step), "stop", iso(at), iso(at + timedelta(days=5)), evidence)
    except Exception:
        log.exception("recording a stop observation failed")


def _next_event(advisory: dict[str, Any], opened: datetime) -> dict[str, Any] | None:
    """Freeze the closest already scheduled plan event, without selecting an event in hindsight."""
    plan = (advisory.get("analysis") or {}).get("plan") or {}
    events = []
    for event in plan.get("checkpoints", ()) or ():
        if not event.get("at"):
            continue
        try:
            planned = checkpoint_time(event)
        except ValueError:
            continue
        if opened <= planned <= opened + timedelta(days=5):
            events.append((planned, event))
    if not events:
        return None
    due, event = min(events, key=lambda row: row[0])
    return {"id": event["id"], "at": iso(due), "question": event.get("what")}


def record_followup(
    store: Store,
    advisory: dict[str, Any],
    step: dict[str, Any],
    state: str,
    quote: dict[str, Any],
    *,
    now: datetime | None = None,
) -> None:
    """Record the first instance of each live decision, independently of execution."""
    try:
        if state not in STATES:
            return
        if episode := store.latest_replay(_key(advisory, step)):
            at = now or utcnow()
            if episode["opened_at"] <= iso(at) <= episode["until_at"]:
                store.add_replay_mark(episode["id"], state, iso(at), reading(quote, at))
    except Exception:
        log.exception("recording the follow-up of a stop failed")


def _news_signal(fact: dict[str, Any], at: datetime) -> bool:
    seen = moment(fact.get("received_at"))
    if seen is None or not timedelta(0) <= at - seen <= LOOKBACK:
        return False
    if fact.get("relation") == "development":
        return False
    if fact.get("relation") in NEWS_SIGNALS or fact.get("needs_review"):
        return True
    disclosed = moment(fact.get("first_disclosed_at"))
    return bool(disclosed and disclosed < seen - timedelta(days=1))


class Replays:
    """Independent, read-only sampling. Keeps only the short tape needed to detect a new shock."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._tape: dict[str, deque[tuple[datetime, float]]] = {}
        self._checked: dict[str, datetime] = {}
        self._source: Any = None
        self._active: dict[str, dict[str, Any]] = {}

    def _reset_source(self, source: Any) -> None:
        if source is self._source:
            return
        self._source = source
        self._tape.clear()
        self._checked.clear()
        self._active.clear()

    def watch(
        self,
        source: Any,
        symbol: str,
        quote: dict[str, Any],
        at: datetime,
        publish: Callable[[dict[str, Any]], None],
    ) -> None:
        """A drawdown plus contemporaneously known weak news opens an observation; recovery can alert."""
        self._reset_source(source)
        if not execution_quotes(source) or source.name == "demo" or not stocks_trade(at):
            return None
        tape = self._tape.setdefault(symbol, deque(maxlen=200))
        current = reading(quote, at)
        last = current["price"]
        if not last:
            return None
        traded = moment(current["as_of"])
        if traded is None or (tape and traded < tape[-1][0]):
            return None
        while tape and traded - tape[0][0] > CONFIRM_FOR:
            tape.popleft()
        base = next((price for seen, price in reversed(tape) if traded - seen >= timedelta(seconds=20)), None)
        repeated = bool(tape and traded == tape[-1][0])
        if not repeated:
            tape.append((traded, last))
        if episode := self._active.get(symbol):
            start = moment(episode["opened_at"])
            assert start is not None
            if at - start > CONFIRM_FOR:
                self._active.pop(symbol, None)
                return None
            bid, ask = current["bid"], current["ask"]
            anchor, low = episode["evidence"]["anchor"], episode["evidence"]["market"]["price"]
            # The stream may have already delivered this trade before a poll
            # supplies the matching book. Require both to confirm the bounce.
            if (
                not bid
                or not ask
                or (ask - bid) / bid > RECOVERY_SPREAD
                or min(last, bid) < (anchor + low) / 2
            ):
                return None
            self._active.pop(symbol, None)
            self._alert(episode, "recovered", at, current, publish)
            return None
        if (
            repeated
            or not base
            or last > base * 0.99
            or at - self._checked.get(symbol, at - LOOKBACK) < GRACE
        ):
            return None
        self._checked[symbol] = at
        fact = next((row for row in _facts(self.store, symbol, at) if _news_signal(row, at)), None)
        if fact is None:
            return None
        evidence = {
            "anchor": base,
            "market": current,
            "trigger_fact": fact,
            "source": source.name,
            "move_pct": round(100 * (last / base - 1), 3),
        }
        fact_key = fact.get("fact_key") or fact.get("prior_news_id") or fact.get("news_id")
        key = f"opportunity:{symbol}:{fact_key}"
        episode = self.store.add_replay(
            symbol,
            key,
            "opportunity",
            iso(at),
            iso(at + timedelta(days=5)),
            evidence,
        )
        if iso(at) != episode["opened_at"]:
            return None
        self._active[symbol] = episode
        self._alert(episode, "signal", at, current, publish)

    def _alert(
        self,
        episode: dict[str, Any],
        phase: str,
        at: datetime,
        current: dict[str, Any],
        publish: Callable[[dict[str, Any]], None],
    ) -> None:
        title, body = opportunity_text(episode, phase)
        if episode["kind"] == "stop":
            seen = episode["evidence"]
            current_plan = self.store.latest_advisory(episode["symbol"])
            status = self.store.last_submission_status(episode["symbol"], seen["plan_id"], seen["step_id"])
            body += "\n" + (
                wording.say("原止损单有成交记录，回稳不会自动买回。")
                if status == "filled"
                else wording.say("原止损单已结束，未成交。")
                if status == "unfilled"
                else wording.say("原单仍待确定，系统将跟踪回执。")
                if status in {"fired", "firing", "unknown", "awaiting_approval"}
                else wording.say("尚无可确认的止损成交记录。")
            )
            if not current_plan or current_plan["id"] != seen["plan_id"]:
                body += wording.say("原计划已不再生效。")
        alert = {
            "created_at": iso(at),
            "level": "info",
            "symbol": episode["symbol"],
            "advisory_id": None,
            "title": title,
            "body": body,
        }
        if filed := self.store.add_replay_alert(episode["id"], phase, iso(at), current, alert):
            publish(filed)

    async def sample(
        self,
        source: Any,
        at: datetime,
        publish: Callable[[dict[str, Any]], None],
        still_current: Callable[[], bool],
        option_source: Any = None,
        clock: Callable | None = None,
    ) -> None:
        """Read only symbols whose horizons are due. Store one fresh executable quote per horizon."""
        if not execution_quotes(source):
            return
        self._reset_source(source)
        rows = self.store.replay_episodes(active_at=iso(at), limit=500)
        marks = self.store.replay_marks(row["id"] for row in rows)
        session = await self._next_clock(rows, marks, at, clock)
        if not still_current() or not execution_quotes(source):
            return
        trading = session["open"] if session and isinstance(session.get("open"), bool) else is_market_open(at)
        due = []
        for row in rows:
            source_at_start = row["evidence"].get("market_source") or row["evidence"].get("source")
            if source_at_start and source_at_start != source.name:
                continue
            start = moment(row["opened_at"])
            if start is None:
                continue
            observed_marks = marks.get(row["id"], {})
            opens = moment(observed_marks.get("next_schedule", {}).get("open_at"))
            before_open = expected_open(start) - timedelta(minutes=5)
            if not opens and session and session.get("open") is False and before_open <= at:
                proposed = moment(session.get("next_open"))
                if (
                    proposed
                    and at <= expected_open(start) + GRACE
                    and expected_open(start) <= proposed <= start + timedelta(days=5)
                ):
                    self.store.add_replay_mark(
                        row["id"], "next_schedule", iso(at), {"open_at": iso(proposed)}
                    )
                    opens = proposed
            names = [
                name for name in at_horizon(start, at, trading, next_open=opens) if name not in observed_marks
            ]
            if "event_confirmed" not in observed_marks and self._event_answered(row, at):
                names.append("event_confirmed")
            if (
                "recovered" not in observed_marks
                and timedelta(0) <= at - start <= CONFIRM_FOR
                and stocks_trade(at)
            ):
                if row["kind"] == "opportunity" and row["evidence"].get("source") == source.name:
                    self._active.setdefault(row["symbol"], row)
                    names.append("recovery")
                elif row["kind"] == "stop" and "due" in observed_marks:
                    names.append("stop_recovery")
            if names:
                due.append((row, names, opens))
        for offset in range(0, len(due), FEED_LIMIT):
            batch = due[offset : offset + FEED_LIMIT]
            try:
                quotes = await source.quotes(sorted({row["symbol"] for row, _, _ in batch}))
            except SourceError:
                continue
            if not still_current() or not execution_quotes(source):
                return
            observed = utcnow()
            contracts = sorted(
                {
                    put["contract"]
                    for row, _, _ in batch
                    if (put := row["evidence"].get("put"))
                    and put["contract"]
                    and (not put["expiry"] or market_day(observed).isoformat() <= put["expiry"])
                }
            )
            books = {}
            if contracts and (read_options := getattr(option_source, "option_quotes", None)):
                try:
                    books = await read_options(contracts)
                except SourceError:
                    pass
            option_at = utcnow()
            if not still_current() or not execution_quotes(source):
                return
            for row, names, opens in batch:
                quote = quotes.get(row["symbol"])
                if not quote:
                    continue
                if "recovery" in names:
                    self.watch(source, row["symbol"], quote, observed, publish)
                measured = reading(quote, observed)
                if not measured["bid"]:
                    continue
                original_feed = row["evidence"]["market"].get("feed")
                if original_feed and original_feed != measured["feed"]:
                    continue
                contract = (row["evidence"].get("put") or {}).get("contract")
                if book := books.get(contract):
                    if abs(option_at - observed) <= MAX_BOOK_AGE:
                        option = reading(
                            book | {"quote_at": book.get("quote_at") or book.get("as_of")}, option_at
                        )
                        if option["bid"]:
                            measured["put"] = {
                                "contract": contract,
                                "bid": option["bid"],
                                "quote_at": option["quote_at"],
                                "seen_at": iso(option_at),
                            }
                start = moment(row["opened_at"])
                if start is None:
                    continue
                if "stop_recovery" in names and observed - start <= CONFIRM_FOR and stocks_trade(observed):
                    level = finite(row["evidence"].get("level"))
                    bid = measured["bid"]
                    if (
                        level
                        and min(bid, measured["price"] or 0) > level
                        and (measured["ask"] - bid) / bid <= RECOVERY_SPREAD
                    ):
                        self._alert(row, "recovered", observed, measured, publish)
                if "event_confirmed" in names:
                    self.store.add_replay_mark(row["id"], "event_confirmed", iso(observed), measured)
                for name in at_horizon(start, observed, trading, next_open=opens):
                    if name in names:
                        self.store.add_replay_mark(row["id"], name, iso(observed), measured)

    async def _next_clock(
        self, rows: list[dict[str, Any]], marks: dict[int, Any], at: datetime, clock: Callable | None
    ) -> dict[str, Any] | None:
        if clock is None:
            return None
        for row in rows:
            start = moment(row["opened_at"])
            flags = marks.get(row["id"], {})
            if start is not None and "next" not in flags:
                opens = moment(flags.get("next_schedule", {}).get("open_at")) or expected_open(start)
                if opens - timedelta(minutes=5) <= at <= opens + timedelta(minutes=5):
                    try:
                        return await clock()
                    except SourceError:
                        return None
        return None

    def _event_answered(self, row: dict[str, Any], at: datetime) -> bool:
        evidence = row["evidence"]
        event = evidence.get("wait_event")
        if not event or event["at"] > iso(at) or not stocks_trade(at):
            return False
        state = self.store.plan_states(evidence["plan_id"]).get(event["id"], {})
        verdict = state.get("verdict") or {}
        decided = moment(state.get("due_at") or state.get("settled_at"))
        return bool(verdict.get("answer") and decided and timedelta(0) <= at - decided <= GRACE)

    def report(self, symbol: str = "", *, limit: int = 20, days: int = 90) -> dict[str, Any]:
        now = utcnow()
        rows = self.store.replay_episodes(symbol, since=iso(now - timedelta(days=days)), limit=1001)
        complete = len(rows) <= 1000
        rows = rows[:1000]
        for offset in range(0, len(rows), 100):
            batch = rows[offset : offset + 100]
            marks = self.store.replay_marks(row["id"] for row in batch)
            for row in batch:
                row["marks"] = marks.get(row["id"], {})
                row["outcomes"] = outcomes(
                    row["evidence"],
                    row["marks"],
                    start_at=moment(row["opened_at"]) or now,
                    now=now,
                )
        return {
            "items": rows[:limit],
            "summary": summary(rows),
            "days": days,
            "n": len(rows),
            "complete": complete,
            "cost_bps_per_side": COST_BPS,
        }


def opportunity_text(episode: dict[str, Any], phase: str) -> tuple[str, str]:
    symbol = episode["symbol"]
    if episode["kind"] == "stop":
        return wording.say("{symbol}｜止损信号后收复价位", symbol=symbol), wording.say(
            "成交价和买一价已收复 {line}，买卖价差在 0.3% 以内。建议暂缓重新入场。",
            line=f"{episode['evidence']['level']:.2f}",
        )
    title = (
        wording.say("{symbol}｜异常下跌后出现回稳迹象", symbol=symbol)
        if phase == "recovered"
        else wording.say("{symbol}｜异常下跌，消息可靠性存疑", symbol=symbol)
    )
    fact = episode["evidence"]["trigger_fact"]
    excerpt = str(fact.get("claim") or fact.get("excerpt") or fact.get("title") or "")[:240]
    relation = fact.get("relation")
    finding = (
        wording.say("消息已撤回")
        if relation in {"withdrawn", "retraction"}
        else wording.say("消息已更正")
        if relation in {"corrected", "correction"}
        else wording.say("消息与旧闻重复")
        if relation in {"old_fact", "old_news", "reprint", "duplicate"}
        else wording.say("消息内容存在冲突")
        if relation in {"contradiction", "headline_mismatch", "title_mismatch"}
        else wording.say("消息尚待独立证实")
    )
    detail = wording.say(
        "短时变动 {move}%，{finding}（记录 #{news}）。尚不能确认这条消息导致价格变化，建议暂缓据此交易。",
        move=episode["evidence"]["move_pct"],
        finding=finding,
        news=fact.get("news_id") or "—",
    )
    return title, "\n".join(part for part in (detail, excerpt) if part)
