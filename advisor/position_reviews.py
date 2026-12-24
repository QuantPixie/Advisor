"""A price can commission research, never an order. The dashboard approves an allocation first.

One current account read serves all the levels crossed together. This work runs outside the plan
lock and outside the model queue. A signed ticket still goes through the desk twice. The service
only follows the original order receipt and cannot mark a sale filled on the reader's behalf.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from datetime import datetime
from typing import Any

from . import wording
from .analytics import cite, market_checks, plan
from .analytics import position_checks as checks
from .analytics.ticket import CLOSED
from .sources import SourceError, execution_quotes
from .util import MARKET_TZ, cents, finite, is_market_open, iso, market_day, parse_iso, utcnow

READ_SECONDS = 5
CHECK_SECONDS = 15  # local clock for a named minute and unfinished account checks
FRESH_SECONDS = 180
MAX_QUOTE_DRIFT = 0.005  # a new preview if the suggested limit moves by more than 0.5%
WHY = 120  # characters of what a plan says of a price to review at
_FINAL = {"filled", "ended", "partial_end", "dismissed", "changed", "observed", "flat", "blocked_prior"}
_PRIVATE = {"binding", "provider", "options_key", "client_order_id", "signature"}


def tracking(phase: str | None) -> bool:
    return bool(phase and phase not in _FINAL and phase not in {"skipped", "ready", "retreated"})


def waits(state: dict) -> bool:
    """Whether a line is still to be reached, for the first time or once more."""
    if verdict := state.get("verdict"):
        return verdict.get("phase") in ("retreated", "closed")
    return state.get("status", "waiting") == "waiting"


def listens(line: dict, state: dict, holding: bool) -> dict | None:
    """The line a pushed price is compared with: this one while it is still to be reached. One that was
    reached while the account held nothing has to be left first, once shares are held (``_bought_since``)."""
    if waits(state):
        return line
    if not holding or not _flat(line, state):
        return None
    falls = line["kind"] == "review_down"
    return line | {
        "kind": "review_up" if falls else "review_down",
        "price": math.nextafter(line["price"], math.inf if falls else -math.inf),
    }


def _flat(line: dict, state: dict) -> bool:
    """Whether a line was reached while the account held nothing, and stays as it was then."""
    phase = (state.get("verdict") or {}).get("phase")
    return phase == "flat" and state.get("status") == "due" and not line.get("entry_guard")


def stale() -> str:
    return wording.say("分仓依据已变化或过期，等系统重新核对后再批准。")


def holding_key(store, symbol: str, provider, account: dict) -> str:
    ident, paper = account["id"], account["paper"]
    return checks.digest(provider.name, ident, paper, symbol, store.exit_epoch(ident, paper, symbol))


def _current(store, research, symbol: str, aid: int) -> tuple[dict, dict, list[dict]] | None:
    advisory = store.latest_advisory(symbol)
    if not (
        advisory
        and advisory["id"] == aid
        and store.watch(symbol)
        and advisory["context"]["data_mode"] == research.data_mode
    ):
        return None
    written = advisory["analysis"]["plan"]
    states = store.plan_states(aid)
    table = plan.table(written, plan.happened(written, states))
    return table, states, checks.levels(advisory, table)


def _block(store, symbol: str, aid: int, table: dict, states: dict, pending: bool, quote: dict) -> str | None:
    if pending:
        return "settling"
    if store.unresolved_orders(symbol):
        return "unknown"
    if store.intraday_owner(symbol) or store.portfolio_owner(symbol):
        return "intraday"
    if any(
        r["status"] in ("armed", "firing", "unknown", "awaiting_approval")
        and r["ticket"].get("side") == "sell"
        for r in store.standing(symbol)
    ):
        return "standing"
    if plan.spoken(table, states) or any(
        step["kind"] in ("stop", "target", "sell")
        and (
            states.get(step["id"], {}).get("status") == "due"
            or (
                states.get(step["id"], {}).get("status", "waiting") == "waiting"
                and (
                    step["kind"] == "sell"
                    or plan.reached(step, price=finite(quote.get("price")), session_closed=False)
                )
            )
        )
        for step in plan.steps(table)
    ):
        return "exit"
    reviews = store.event_reviews(aid)
    for point in table["checkpoints"]:
        sid = point["id"]
        state, review = states.get(sid, {}), reviews.get(sid, {})
        outcome = next(
            (o for o in point["outcomes"] if (state.get("verdict") or {}).get("answer") == o["key"]), None
        )
        if outcome:
            if checks.priority_exit(outcome.get("then")):
                return "exit"
            continue
        if state.get("status") in {"done", "skipped"} or market_checks.over(point, symbol, states):
            continue
        if (review.get("review") or {}).get("declined_at") and review.get("status") in {
            "complete",
            "waiting_evidence",
        }:
            continue  # the reader chose to keep the current plan on this exact evidence
        if (
            state.get("status") == "due"
            or (state.get("verdict") or {}).get("followup")
            or review.get("status")
            in (
                "waiting_evidence",
                "reading",
                "complete",
                "retry",
                "paused",
                "failed",
            )
        ):
            return "event"
    return None


def _assess(
    line: dict,
    lines: list[dict],
    states: dict,
    book: dict,
    binding: str,
    quote: dict,
    opened: bool,
    allowed: bool,
    block: str | None,
    now: datetime,
) -> dict:
    """Use exactly the same inventory arithmetic for the recommendation and both desk checks."""
    result = book | {"binding": binding, "price": finite(quote.get("price")), "as_of": quote.get("as_of")}
    if not book["held"]:
        return result | {"phase": "flat"}
    result.update(checks.allocation(lines, line, states, book, binding))
    if result["phase"] != "ready":
        return result
    bid, ask = finite(quote.get("bid")), finite(quote.get("ask"))
    if block:
        result["phase"] = block
    elif book["committed"]:
        result["phase"] = "working"
    elif (
        not allowed
        or not checks.timely(quote.get("as_of"), now)
        or not checks.timely(quote.get("quote_at"), now)
        or not bid
        or not ask
        or not 0 < bid <= ask
    ):
        result["phase"] = "quote"
    elif not opened:
        result["phase"] = "closed"
    elif not checks.at_price(line, quote, now):
        result["phase"] = "retreated"
    else:
        result.update(bid=bid, quote_at=quote["quote_at"], limit=max(line["price"], cents(bid)))
    return result


def _signature(line: dict, result: dict) -> str:
    """A price may move while still satisfying the limit, never the underlying allocation."""
    return checks.digest(
        line, {k: v for k, v in result.items() if k not in ("price", "as_of", "bid", "quote_at", "limit")}
    )


def _reprice(previous: dict, current: dict) -> bool:
    limit = previous.get("limit")
    return not limit or abs(current["limit"] - limit) > max(0.01, MAX_QUOTE_DRIFT * limit)


def _ticket(ref: dict, line: dict, result: dict) -> dict:
    return {
        "side": "sell",
        "type": "limit",
        "time_in_force": "day",
        "shares": result["shares"],
        "limit_price": max(line["price"], result["limit"]),
        "position_review": ref,
    }


def _approved(store, research, symbol: str, ref: dict, now: datetime) -> tuple:
    aid, sid = ref["advisory_id"], ref["step_id"]
    if current := _current(store, research, symbol, aid):
        table, states, lines = current
        line = next((level for level in lines if level["id"] == sid), None)
        state = states.get(sid, {})
        saved = state.get("verdict") or {}
        if (
            line
            and state.get("status") == "due"
            and saved.get("phase") == "ready"
            and saved.get("token") == ref["token"]
            and not saved.get("client_order_id")
            and checks.timely(saved.get("checked_at"), now, FRESH_SECONDS)
        ):
            return table, states, lines, line, saved
    raise ValueError(stale())


def validate(store, research, symbol: str, ticket: dict, snapshot, settling: bool) -> dict:
    """Desk-only. Recompute from the broker snapshot it just read, including after broker review."""
    ref, moment = ticket["position_review"], utcnow()
    table, states, lines, line, saved = _approved(store, research, symbol, ref, moment)
    binding = holding_key(store, symbol, snapshot.provider, snapshot.account)
    held = snapshot.position
    book = checks.inventory(
        held["shares"],
        held["sellable"] if held["counted"] else None,
        snapshot.working,
        snapshot.options,
        moment,
    )
    result = _assess(
        line,
        lines,
        states,
        book,
        binding,
        snapshot.quote or {},
        snapshot.session.get("open") is True,
        execution_quotes(research.market),
        _block(store, symbol, ref["advisory_id"], table, states, settling, snapshot.quote or {}),
        moment,
    )
    if (
        result.get("phase") != "ready"
        or _signature(line, result) != saved.get("signature")
        or _reprice(saved, result)
        or _ticket(ref, line, saved) != ticket
    ):
        raise ValueError(stale())
    return result


def _phase_text(row: dict, line: dict) -> str:
    phase = row["phase"]
    if phase == "observed" and line["kind"] == "review_down":
        # It is there to warn of the holding. Nothing in it says how much to sell, so nothing is advised.
        said = wording.say(
            "已到 {price} 美元的下方复核价位。计划没有写明卖出多少股，是否减仓或退出由你决定。",
            price=f"{line['price']:g}",
        )
        why = cite.plain(line.get("why") or "")
        if len(why) > (most := wording.room(WHY)):
            why = why[: most - 1] + "…"
        return said + (wording.say("计划写的是：{why}", why=why) if why else "")
    if phase == "observed" and "entry_purchases" in row:
        bought = row["entry_purchases"]
        return (
            wording.say(
                "本次启用后，已匹配的计划买单共成交 {qty} 股，当前持有 {held} 股。"
                "买入记录无法排除另有长期仓，建议暂缓减仓。",
                qty=f"{bought:g}",
                held=f"{row['held']:g}",
            )
            if bought is not None
            else wording.say("本轮买单回执不全，无法区分本轮持仓与独立长期仓，建议暂缓减仓。")
        )
    if phase == "ready":
        return wording.say(
            "建议卖出 {qty} 股，成交后剩 {left} 股，按全部档位预计留底仓 {core} 股。",
            qty=row["shares"],
            left=f"{row['remaining']:g}",
            core=f"{row['core']:g}",
        )
    if phase == "prior":
        return wording.say(
            "等 {price} 美元档的完整成交回执，再按最新持仓重算。", price=f"{row['prior_price']:g}"
        )
    if phase == "blocked_prior":
        return wording.say(
            "{price} 美元档已结束，未按计划全部成交。后续档位暂停。", price=f"{row['prior_price']:g}"
        )
    if phase == "filled":
        return wording.say("原订单已全部成交，共 {qty} 股。", qty=row["shares"])
    if phase in ("partial", "partial_end"):
        return wording.say("已成交 {filled} 股，未全部成交。后续档位暂停。", filled=f"{row['filled']:g}")
    return {
        "checking": wording.say("正在读取账户、挂单和最新报价。"),
        "no_account": wording.say("价位已触及。未连接券商，无法核实挂单和可卖数量。建议维持原仓位。"),
        "original_account": wording.say("正在等待原账户的订单回执，不会用其他账户的持仓推断成交。"),
        "dismissed": wording.say("原订单已由你标记为未收到。后续档位暂停。"),
        "unavailable": wording.say("账户、挂单或行情暂时读不全，系统会重试。"),
        "quote": wording.say("缺少可用于下单的新鲜报价，继续跟踪。"),
        "closed": wording.say("常规交易时段已结束，开盘后重新核对。"),
        "retreated": wording.say("价格已退回触发线以下，重新触及时再核对。"),
        "changed": wording.say("账户已更换或原持仓已结束，原分仓建议失效。"),
        "reconciling": wording.say("成交后的实有股数与预期不符，等账户与回执一致后重算。"),
        "settling": wording.say("有可能交割的股份，等交割结果明确后重算。"),
        "unknown": wording.say("有订单尚无明确回执，等券商确认后重算。"),
        "intraday": wording.say("日内策略仍在使用这只股票，暂不动用这部分仓位。"),
        "standing": wording.say("已有卖出预授权，暂停分仓以免重复卖出。"),
        "exit": wording.say("已有优先退出步骤，本次暂缓减仓。"),
        "event": wording.say("计划中还有影响操作的事件待判定，暂缓分仓。"),
        "working": wording.say("已有卖单占用股份，等原单结束后重算。"),
        "reserved": wording.say("当前可卖股数不足，暂缓减仓，保留原来的底仓限制。"),
        "flat": wording.say("账户当前没有这只股票的多头持仓，无需减仓。"),
        "too_small": wording.say("当前仓位无法按计划分出足够的整股，建议保持不变。"),
        "observed": wording.say("已到复核价位。计划缺少可独立执行的分仓条件，建议保持现有仓位。"),
        "submitted": wording.say("正在跟踪原订单回执，暂不计算下一档。"),
        "ended": wording.say("原订单已结束且未成交，后续档位暂停。"),
        "skipped": wording.say("已选择暂不执行，不会视为成交。"),
        "stale": stale(),
    }[phase]


def label(line: dict) -> str:
    return (
        wording.say("{price} 美元 · 分仓核对", price=f"{line['price']:g}")
        if line["sell_pct"]
        else wording.say("{price} 美元 · 到价核对", price=f"{line['price']:g}")
    )


def shown(line: dict, state: dict) -> dict:
    row = {k: v for k, v in (state.get("verdict") or {}).items() if k not in _PRIVATE}
    if state.get("status") == "skipped":
        row["phase"] = "skipped"
    elif row.get("phase") == "ready" and not checks.timely(row.get("checked_at"), utcnow(), FRESH_SECONDS):
        row["phase"] = "stale"
    if row:
        row["advice"] = _phase_text(row, line)
    return line | {
        "label": label(line),
        "result": row or None,
        "status": state.get("status", "waiting"),
        "due_at": state.get("due_at"),
    }


async def _receipt(provider, order: dict | None, prev: dict, symbol: str) -> dict:
    """Only a matched original broker receipt can unlock the next sale, including across restarts."""
    if order and order.get("status") == "dismissed":
        return prev | {"phase": "dismissed"}
    if not order or order.get("status") not in {"submitted", "rejected"}:
        return prev
    if order["status"] == "rejected":
        return prev | {"phase": "ended"}
    found = await provider.find_order(prev["client_order_id"])
    if not found or not (
        order.get("broker_order_id")
        and found.get("id") == order["broker_order_id"]
        and found.get("client_order_id") == prev["client_order_id"]
        and found.get("symbol") == symbol
        and found.get("side") == "sell"
        and finite(found.get("shares")) == prev["shares"]
    ):
        return prev
    qty, status = finite(found.get("filled")), found.get("status")
    if qty is None or not 0 <= qty <= prev["shares"] or qty < prev.get("filled", 0):
        return prev
    if status == "filled":
        return prev | {"phase": "filled", "filled": qty} if qty == prev["shares"] else prev
    if status in CLOSED:
        return prev | {"phase": "partial_end" if qty else "ended", "filled": qty}
    return prev | {"phase": "partial" if qty else "submitted", "filled": qty}


class PositionReviews:
    """One bounded job per symbol, woken by the price stream, broker events and the plan clock."""

    def __init__(self, app: Any) -> None:
        self.app, self.store, self.research = app, app.store, app.research
        self._jobs: dict[str, asyncio.Task] = {}
        self._again: set[str] = set()
        self._slots = asyncio.Semaphore(4)
        self._auditing: set[str] = set()
        self._sampled: dict[str, datetime] = {}

    def context(self, symbol: str, *, seconds: int = 90) -> dict | None:
        """Only a recent account and its working orders can illustrate a plan recommendation.
        No cached figure here is accepted for a split, a confirmation or a submission.
        """
        r, now = self.research, utcnow()
        if (
            r.broker is None
            or r.account is None
            or r.working is None
            or "account" in r.errors
            or not checks.timely(r.account_as_of, now, seconds)
            or not checks.timely(r.working_as_of, now, seconds)
        ):
            return None
        position = r.holdings.get(symbol, {})
        if position.get("shares", 0) < 0:
            return None
        try:
            working = [o for o in r.working if o["symbol"] == symbol]
            book = checks.inventory(
                position.get("shares", 0),
                position.get("available"),
                working,
                r.option_holdings.get(symbol, []),
                now,
            )
        except (KeyError, ValueError, TypeError, AttributeError):
            return None
        book.pop("options_key")
        pending = self.app.planner.settling(symbol, book["held"])
        return book | {
            "as_of": min(r.account_as_of, r.working_as_of),
            "orders": len(working),
            "buys": checks.open_buys(working),
            "settling": pending["shares"] if pending else 0,
            "unresolved": bool(self.store.unresolved_orders(symbol)),
        }

    def prepare_context(self, symbol: str) -> None:
        """One bounded read for all decisions arriving together, outside the plan and model loops."""
        if self.research.account_mode != "live" or self.context(symbol, seconds=15) is not None:
            return
        if self._auditing:
            self._auditing.add(symbol)
            return
        self._auditing.add(symbol)
        self.app._spawn(self._refresh_context())

    async def _refresh_context(self) -> None:
        try:
            async with asyncio.timeout(READ_SECONDS):
                await self.research.refresh_portfolio()
        except (TimeoutError, SourceError):
            pass
        finally:
            waiting, self._auditing = self._auditing, set()
            for symbol in sorted(waiting):
                if self.context(symbol):
                    self.app.hub.publish("plan", {"symbol": symbol})

    async def cycle(self) -> float:
        """Check the local clock even when the plan loop is busy.

        Continuous price levels use only the regular refresh and sustained pushes.
        A question for a specific minute can commission one grouped reading in that
        minute, never a faster polling loop in response to a disconnected stream.
        This sample cannot reach a price line, trading code or the shared tape.
        """
        self.follow()
        market, session = self.research.market, self.research.pricing_session
        reviews, now = self.app.planner.reviews, utcnow()
        if not market or not reviews or not execution_quotes(market) or not is_market_open(now):
            return CHECK_SECONDS
        minute = now.replace(second=0, microsecond=0)
        clock = minute.astimezone(MARKET_TZ).strftime("%H:%M")
        self._sampled = {s: t for s, t in self._sampled.items() if t == minute}
        wanted = {}
        for watch in self.store.watchlist():
            symbol = watch["symbol"]
            current = self.app.planner._current(symbol)
            if not current:
                continue
            timed = {
                (current[0]["id"], p["id"])
                for p, rule in reviews.market_questions(*current, "touch")
                if rule.clock == clock
            }
            if not timed:
                continue
            quote = self.research.quote(symbol) or {}
            if checks.timely(quote.get("as_of"), now, 30) and parse_iso(quote["as_of"]) >= minute:
                reviews.observe_quote(*current, quote, now, timed)
            elif symbol not in self._sampled:
                self._sampled[symbol] = minute
                wanted[symbol] = timed
        if not wanted:
            return CHECK_SECONDS
        try:
            async with asyncio.timeout(READ_SECONDS):
                quotes = await market.quotes(sorted(wanted))
        except (SourceError, TimeoutError):
            return CHECK_SECONDS
        if market is not self.research.market or session is not self.research.pricing_session:
            return CHECK_SECONDS
        for symbol, timed in wanted.items():
            current = self.app.planner._current(symbol)
            if current and self.store.watch(symbol):
                reviews.observe_quote(*current, quotes.get(symbol) or {}, utcnow(), timed)
        return CHECK_SECONDS

    def observe(self, advisory: dict, table: dict, quote: dict, trading: bool, closed: bool, held) -> None:
        lines = self.app.planner.review_lines(advisory, table)
        if not lines:
            return
        symbol, aid = advisory["symbol"], advisory["id"]
        states = self.store.plan_states(aid)
        now, wake = utcnow(), False
        for line in lines:
            sid = line["id"]
            if (held is not None and (aid, sid) not in held) or (not trading and line["basis"] != "close"):
                continue
            if self._bought_since(symbol, line, states.get(sid, {}), quote, now):
                again = {"status": "waiting", "due_at": None, "settled_at": quote["as_of"], "verdict": None}
                self.store.mark_step(aid, symbol, sid, **again)
                states[sid] = again
                self.app.hub.publish("plan", {"symbol": symbol})
            if not checks.at_price(line, quote, now, closed=closed):
                continue
            state = states.get(sid, {})
            start = checks.active_since(advisory, line, states)
            if not start or parse_iso(quote["as_of"]) < max(
                parse_iso(start), parse_iso(state.get("settled_at") or start)
            ):
                continue
            if (not state.get("verdict") and waits(state)) or (
                line.get("entry_guard")
                and (state.get("verdict") or {}).get("phase") == "flat"
                and (finite((self.research.holdings.get(symbol) or {}).get("shares")) or 0) > 0
            ):
                self.store.mark_step(
                    aid,
                    symbol,
                    sid,
                    status="due",
                    due_at=iso(now),
                    verdict={
                        "phase": "checking",
                        "token": uuid.uuid4().hex,
                        "trigger_price": plan.judged_by(line, quote),
                        "trigger_at": quote["as_of"],
                    },
                )
                wake = True
            elif (state.get("verdict") or {}).get("phase") in ("retreated", "closed"):
                wake = True
        if wake:
            self.app.hub.publish("plan", {"symbol": symbol})
            self._schedule(symbol, aid)

    def _bought_since(self, symbol: str, line: dict, state: dict, quote: dict, now: datetime) -> bool:
        """Whether a line that was reached while the account held nothing waits again: shares are held
        now, and the price has left it since or, for a close, another session has ended."""
        held = finite((self.research.holdings.get(symbol) or {}).get("shares")) or 0
        if held <= 0 or not _flat(line, state):
            return False
        at, reached = parse_iso(quote["as_of"]), parse_iso(state["verdict"]["trigger_at"])
        if line["basis"] == "close":
            return market_day(at) > market_day(reached)
        price = finite(quote.get("price"))
        return bool(
            price
            and at > reached
            and checks.timely(quote["as_of"], now)
            and not plan.reached(line, price=price, session_closed=False)
        )

    def _schedule(self, symbol: str, aid: int) -> asyncio.Task:
        if job := self._jobs.get(symbol):
            self._again.add(symbol)
            return job
        self._jobs[symbol] = job = self.app._spawn(self._run(symbol, aid))
        return job

    def follow(self, symbol: str | None = None) -> None:
        """Also recover unfinished checks after restart, without a new subscription or polling loop."""
        pending = {}
        for item in self.store.open_position_checks(symbol):
            v = item["verdict"]
            if v["phase"] in _FINAL:
                continue
            if not symbol and checks.timely(v.get("checked_at"), utcnow(), 20):
                continue
            if not symbol and not v.get("client_order_id") and v["phase"] in {"closed", "retreated", "prior"}:
                continue  # the next touch, previous receipt or manual skip wakes this stock
            pending[item["symbol"]] = item["advisory_id"]
        for name, aid in pending.items():
            self._schedule(name, aid)

    def act(self, symbol: str, ref: dict, action: str) -> dict | asyncio.Task:
        aid, sid = ref["advisory_id"], ref["step_id"]
        if action == "approve":
            *_, line, saved = _approved(self.store, self.research, symbol, ref, utcnow())
            return _ticket(ref, line, saved)
        current = _current(self.store, self.research, symbol, aid)
        if not current or not any(level["id"] == sid for level in current[2]):
            raise ValueError(stale())
        state = current[1].get(sid, {})
        prev = state.get("verdict") or {}
        if state.get("status") != "due" or prev.get("token") != ref["token"]:
            raise ValueError(stale())
        if action == "refresh":
            return self._schedule(symbol, aid)
        if action == "skip" and not prev.get("client_order_id"):
            self.store.mark_step(aid, symbol, sid, status="skipped", settled_at=iso(utcnow()))
            self.app.hub.publish("plan", {"symbol": symbol})
            self.follow(symbol)
            return {"ok": True}
        raise ValueError(stale())

    async def _run(self, symbol: str, aid: int) -> None:
        try:
            async with self._slots:
                await self._check(symbol, aid)
        finally:
            self._jobs.pop(symbol, None)
            if symbol in self._again:
                self._again.discard(symbol)
                self.follow(symbol)

    async def _read(self, symbol: str, provider, market, open_lines: list[dict]) -> tuple:
        async def read_account():
            account, positions = await self.research.read_positions(provider)
            holding = next((p for p in positions if p["symbol"] == symbol), {})
            options = [o for o in getattr(provider, "held_options", list)() if o["underlying"] == symbol]
            return account, holding, options, holding_key(self.store, symbol, provider, account)

        clock = getattr(provider, "clock", None) or getattr(market, "clock", None)
        if not provider:
            raise ValueError("Incomplete connection")
        # Wait for all read-only calls, even on failure. A sibling may refresh the shared account.
        reads = await asyncio.gather(
            read_account(),
            provider.open_orders(symbol),
            clock() if clock else asyncio.sleep(0, result=None),
            market.quotes([symbol]) if market else asyncio.sleep(0, result=None),
            return_exceptions=True,
        )
        if isinstance(reads[0], BaseException):
            raise ValueError("Incomplete reading")
        (account, holding, options, binding), working, session, quotes = reads
        receipts = {}
        for previous in open_lines:
            client = previous.get("client_order_id")
            if not client or previous["phase"] in _FINAL:
                continue
            order = self.store.order(client)
            # The last sale can end this holding before its terminal receipt arrives. Use the
            # original provider and account, never a position epoch, to read that receipt.
            if (
                order
                and previous.get("provider") == provider.name
                and (account["id"], account["paper"]) == (order["account_id"], order["paper"])
            ):
                receipts[client] = await _receipt(provider, order, previous, symbol)
            else:
                receipts[client] = previous | {"phase": "original_account"}
        if (
            not isinstance(working, list)
            or not isinstance(session, dict)
            or not isinstance(session.get("open"), bool)
            or not isinstance(quotes, dict)
            or any(not isinstance(o, dict) or o.get("symbol") != symbol for o in working)
        ):
            return binding, None, {}, False, receipts
        book = checks.inventory(
            holding.get("shares", 0), holding.get("available"), working, options, utcnow()
        )
        return binding, book, quotes.get(symbol) or {}, session["open"], receipts

    async def _check(self, symbol: str, aid: int) -> None:
        current = _current(self.store, self.research, symbol, aid)
        if not current:
            return
        provider, market = self.research.broker, self.research.market
        session = self.research.pricing_session
        before = {
            level["id"]: current[1][level["id"]]["verdict"]
            for level in current[2]
            if current[1].get(level["id"], {}).get("status") == "due"
        }
        if not before:
            return
        purchases = None
        try:
            async with asyncio.timeout(READ_SECONDS):
                data = await self._read(symbol, provider, market, list(before.values()))
        except (TimeoutError, SourceError, ValueError, TypeError, KeyError, AttributeError, OSError):
            data = None
        guarded = next((r for r in current[2] if r["id"] in before and r.get("entry_guard")), None)
        if (
            guarded
            and data
            and data[1]
            and data[1]["held"]
            and (advisory := self.store.latest_advisory(symbol))
            and advisory["id"] == aid
            and (since := checks.active_since(advisory, guarded, current[1]))
            and self.research.account
            and self.app.reviews.facts.binding(symbol) == data[0]
        ):
            try:
                async with asyncio.timeout(READ_SECONDS):
                    purchases = await self.app.reviews.facts.entry_purchases(
                        advisory, current[0], self.research.account, provider, since, utcnow()
                    )
            except (TimeoutError, SourceError, ValueError, TypeError, KeyError, AttributeError, OSError):
                pass  # A missing receipt is a gap, never evidence of a separate lot.
        if (
            provider is not self.research.broker
            or session is not self.research.pricing_session
            or market is not self.research.market
        ):
            return
        current = _current(self.store, self.research, symbol, aid)
        if not current:
            return
        now = utcnow()
        table, states, lines = current
        if data:
            binding, book, quote, opened, receipts = data
            if not self.research.account or binding != holding_key(
                self.store, symbol, provider, self.research.account
            ):
                return
        if data and book is not None:
            block = _block(
                self.store,
                symbol,
                aid,
                table,
                states,
                bool(self.app.planner.settling(symbol, book["held"])),
                quote,
            )
        messages, changed = [], False
        # Process receipts first, then allocate against this same account snapshot.
        for line in sorted(lines, key=lambda level: not before.get(level["id"], {}).get("client_order_id")):
            sid = line["id"]
            state = states.get(sid) or {}
            prev = state.get("verdict") or {}
            if state.get("status") != "due" or prev != before.get(sid) or prev.get("phase") in _FINAL:
                continue
            if client := prev.get("client_order_id"):
                result = dict(receipts.get(client, prev) if data else prev)
            elif not data or book is None:
                result = {"phase": "no_account" if provider is None else "unavailable"}
                if prev.get("binding"):
                    result["binding"] = prev["binding"]
            elif prev.get("binding", binding) != binding:
                result = {"phase": "changed"}
            else:
                result = _assess(
                    line, lines, states, book, binding, quote, opened, execution_quotes(market), block, now
                )
                if line.get("entry_guard") and result["phase"] == "observed":
                    result["entry_purchases"] = purchases
            signature = _signature(line, result) if not client else prev.get("signature")
            updated = signature != prev.get("signature") or result["phase"] != prev["phase"]
            amend = not updated and result["phase"] == "ready" and _reprice(prev, result)
            if not updated and not amend and result["phase"] == "ready":
                result["limit"] = prev["limit"]  # this is the exact price shown in the approval
            row = result | {
                "token": uuid.uuid4().hex if updated or amend else prev["token"],
                "checked_at": iso(now),
                "trigger_price": prev["trigger_price"],
                "trigger_at": prev["trigger_at"],
                "signature": signature,
                "provider": prev.get("provider") if client else getattr(provider, "name", None),
            }
            if row == prev:
                continue
            done = row["phase"] == "filled"
            fields = {"verdict": row, **({"status": "done", "settled_at": iso(now)} if done else {})}
            self.store.mark_step(aid, symbol, sid, **fields)
            states[sid] = state | fields
            changed = changed or updated or amend
            if updated and row["phase"] in {
                "ready",
                "observed",
                "filled",
                "ended",
                "partial_end",
                "partial",
                "no_account",
                "original_account",
            }:
                messages.append((line, row))
        if changed:
            self.app.hub.publish("plan", {"symbol": symbol})
        if messages:
            # A sale to approve, or a price that warns of the holding: both are the reader's to decide.
            actionable = next((m for m in messages if m[1]["phase"] == "ready"), None) or next(
                (m for m in messages if m[1]["phase"] == "observed" and m[0]["kind"] == "review_down"), None
            )
            first = (actionable or messages[0])[0]
            await self.app.planner._tell(
                symbol,
                {"id": aid},
                title=f"{symbol} · {label(first)}",
                lines=[_phase_text(row, line) for line, row in messages],
                plan_step=first["id"],
                prompt=bool(actionable),
            )
