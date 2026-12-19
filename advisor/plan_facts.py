"""Additional read-only evidence for conditions on the open, fills and later prices.

A price can wake a check but cannot stand in for a missing fill or approval. Nothing here
creates a ticket, marks an order filled, cancels an order or decides a branch of the plan.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, time, timedelta

from . import wording
from .analytics import market_checks, plan, position_checks
from .analytics.disclosures import Bundle
from .checkpoint_evidence import EXPECTED
from .position_reviews import holding_key
from .util import MARKET_TZ, finite, iso, market_day, parse_iso


def _same_order(order: dict, found: dict) -> bool:
    request = order["request"]
    qty = finite(request.get("qty"))
    return bool(
        found.get("id")
        and found["id"] == order["broker_order_id"]
        and found.get("client_order_id") == order["client_order_id"]
        and found.get("symbol") == order["symbol"]
        and found.get("side") == request.get("side")
        and qty
        and qty > 0
        and qty == finite(found.get("shares"))
    )


def _receipt(order: dict, found: dict, now: datetime) -> dict | None:
    """The matching broker receipt, timed at its first verified observation if undated."""
    request = order["request"]
    qty, filled = finite(request.get("qty")), finite(found.get("filled"))
    if not (
        _same_order(order, found)
        and filled
        and 0 < filled <= qty
        and found.get("status") in {"filled", "partially_filled", "canceled", "expired", "done_for_day"}
        and (found["status"] != "filled" or filled == qty)
        and (request["side"] == "buy" or (found["status"] == "filled" and filled == qty))
    ):
        return None
    at = parse_iso(found["filled_at"]) if found.get("filled_at") else now
    if not parse_iso(order["created_at"]) <= at <= now:
        return None
    return {"side": request["side"], "filled": filled, "observed_at": iso(at)}


class PlanFacts:
    """Share one bounded lookup across the current plan's questions for a stock."""

    def __init__(self, reviews):
        self.reviews = reviews
        self.app, self.store = reviews.app, reviews.store
        self._waiting: dict[tuple, tuple[datetime, str]] = {}
        self._fills: dict[tuple, dict] = {}
        self._checked: dict[tuple, datetime] = {}
        self._running: set[tuple] = set()
        self._slots = asyncio.Semaphore(2)

    def state(self, aid: int, sid: str) -> dict | None:
        if note := self._waiting.get((aid, sid)):
            return {"at": iso(note[0]), "detail": note[1]}
        return None

    def note(self, advisory, point, now, detail):
        key = (advisory["id"], point["id"])
        previous = self._waiting.get(key)
        if previous and previous[1] == detail and now - previous[0] < timedelta(minutes=5):
            return
        self._waiting[key] = now, detail
        self.app.hub.publish("plan", {"symbol": advisory["symbol"]})

    def binding(self, symbol):
        r = self.app.research
        if r.account_mode == "live" and r.broker is not None and r.account:
            return holding_key(self.store, symbol, r.broker, r.account)
        return None

    def _orders(self, advisory, table, account, *, all_buys=False):
        """Only orders with plan provenance. A similar limit on a standalone ticket proves nothing."""
        aid = advisory["id"]
        symbol = advisory["symbol"]
        rows = self.store.receipt_candidates(advisory, account, 49)
        if all_buys and len(rows) > 48:
            return []  # a truncated record cannot support a negative conclusion
        states = self.store.plan_states(aid)
        targets = {step["id"]: step["price"] for step in table.get("targets", [])}
        splits = {
            (states.get(r["id"], {}).get("verdict") or {}).get("client_order_id"): r["price"]
            for r in position_checks.levels(advisory, table)
        }
        buys = {step["id"]: step.get("price") for step in table.get("entries", [])}
        candidates = []
        for row in rows:
            client, step = row["client_order_id"], row["linked"]
            request = row["request"]
            if request.get("symbol") != symbol or request.get("client_order_id") != client:
                continue
            if request.get("side") == "buy":
                if step in buys:
                    price = buys[step]
                elif not step and re.fullmatch(r"advisor-[0-9a-f]{20}-\d+", client):
                    price = finite(request.get("limit_price"))
                    if not price or price not in buys.values() or request.get("type") != "limit":
                        continue
                else:
                    continue
            elif request.get("side") == "sell":
                if step in targets and row["epoch"] == self.store.exit_epoch(
                    account["id"], account["paper"], symbol
                ):
                    price = targets[step]
                elif client and client in splits:
                    price = splits[client]
                else:
                    continue
            else:
                continue
            candidates.append(row | {"price": price})
        if all_buys:
            return [r for r in candidates if r["request"].get("side") == "buy"]
        return candidates[:6]

    async def entry_purchases(self, advisory, table, account, provider, since, now):
        """Confirmed purchases under this activation. They cannot prove the absence of a core lot."""
        rows = [
            o
            for o in self._orders(advisory, table, account, all_buys=True)
            if parse_iso(o["created_at"]) >= parse_iso(since)
        ]
        if not rows or len(rows) > 6:
            return None
        total = 0.0
        for order in rows:
            if provider is not self.app.research.broker:
                return None
            found = await provider.find_order(order["client_order_id"])
            if not isinstance(found, dict) or not _same_order(order, found):
                return None
            if found.get("status") not in {"filled", "expired", "canceled"}:
                return None
            if found["status"] != "filled" and finite(found.get("filled")) == 0:
                continue
            if not (original := _receipt(order, found, now)):
                return None
            total += original["filled"]
        return total

    def wake(self, symbol):
        self._checked.pop(("fill", symbol), None)
        self.app._wakes["checkpoint_review"].set()

    def follow(self, now, oldest):
        local = now.astimezone(MARKET_TZ)
        active = set()
        for watch in self.store.watchlist():
            symbol = watch["symbol"]
            if not (current := self.reviews.planner._current(symbol)):
                continue
            advisory, table = current
            aid = advisory["id"]
            active.add(aid)
            questions = []
            states = self.store.plan_states(aid)
            registered = self.reviews.visible(advisory)
            self.reviews.stops.follow(advisory, table, registered, now, oldest)
            for point in table["checkpoints"]:
                rule = market_checks.observation(point, symbol)
                sid = point["id"]
                if not rule or not self.reviews._available(
                    advisory, point, states.get(sid, {}), observed=True
                ):
                    continue
                if row := registered.get(sid):
                    result = row.get("review") or {}
                    binding = (result.get("readings") or {}).get("holding_key")
                    # A user may come back to a recommendation after the first portfolio
                    # reading has gone stale. Do not leave an otherwise valid choice disabled.
                    job = ("context", symbol)
                    if (
                        row["status"] == "complete"
                        and binding
                        and not result.get("declined_at")
                        and parse_iso(row["review_at"]) >= oldest
                        and binding == self.binding(symbol)
                        and now >= self._checked.get(job, now)
                        and not self.app.position_reviews.context(symbol, seconds=60)
                    ):
                        self._checked[job] = now + timedelta(minutes=1)
                        self.app.position_reviews.prepare_context(symbol)
                    continue
                if rule.basis in {"deadline", "minute"}:
                    due = self.reviews.planner._due_at(point, advisory)
                    if rule.clock:
                        at = datetime.combine(
                            datetime.fromisoformat(point["at"]).date(),
                            time.fromisoformat(rule.clock),
                            MARKET_TZ,
                        )
                        due = max(at, due) if point.get("review_at") else at
                    if due and oldest <= due <= now:
                        job = (rule.basis, aid, sid)
                        if job not in self._running and now >= self._checked.get(job, now):
                            self._running.add(job)
                            delay = 15 if now - due < timedelta(minutes=5) else 600
                            self._checked[job] = now + timedelta(seconds=delay)
                            self.app._spawn(self._run(job, advisory, table, [(point, rule)], now))
                elif rule.basis == "open":
                    if local.weekday() < 5 and (9, 31) <= (local.hour, local.minute) < (16, 0):
                        questions.append((point, rule))
                elif rule.requires in {"bought", "sold", "pending_buy", "guarded"}:
                    questions.append((point, rule))
            for key in ("open", "fill"):
                group = [(p, r) for p, r in questions if (r.basis == "open") == (key == "open")]
                job = (key, symbol)
                if not group or job in self._running or (job in self._checked and now < self._checked[job]):
                    continue
                self._running.add(job)
                self._checked[job] = now + timedelta(seconds=30)
                self.app._spawn(self._run(job, advisory, table, group, now))
        self._waiting = {k: v for k, v in self._waiting.items() if k[0] in active}
        self._fills = {k: v for k, v in self._fills.items() if k[0] in active}
        self._checked = {k: v for k, v in self._checked.items() if v >= now}

    async def _run(self, job, advisory, table, questions, now):
        try:
            async with self._slots, asyncio.timeout(6):
                if job[0] == "open":
                    await self._opening(job, advisory, questions, now)
                elif job[0] == "minute":
                    await self._minute(advisory, *questions[0], now)
                elif job[0] == "deadline":
                    await self._deadline(advisory, table, *questions[0], now)
                else:
                    await self._read(advisory, table, questions, now)
        except EXPECTED:
            for point, _ in questions:
                self.note(advisory, point, now, wording.say("数据暂不完整，系统将继续核对，建议暂缓操作。"))
        finally:
            self._running.discard(job)

    async def _minute(self, advisory, point, rule, now):
        """A delayed parent decision may need a historical print. Never use a later price."""
        symbol = advisory["symbol"]
        day = datetime.fromisoformat(point["at"]).date()
        at = datetime.combine(day, time.fromisoformat(rule.clock), MARKET_TZ)
        end = at + timedelta(minutes=1)
        start = position_checks.active_since(advisory, point, self.store.plan_states(advisory["id"]))
        if not start or parse_iso(start) >= end:
            self.note(advisory, point, now, wording.say("指定分钟内该条件尚未生效，不追认更早的价格。"))
            return
        reading = await self.reviews.reader.price_in_minute(symbol, at, parse_iso(start), now)
        if not reading:
            self.note(advisory, point, now, wording.say("未读到指定分钟的报价，暂缓操作。"))
            return
        self.reviews._market_proposal(
            advisory,
            point,
            rule,
            rule.outcome(point, reading["price"]),
            now,
            [reading],
        )

    async def _deadline(self, advisory, table, point, rule, now):
        """A zero-fill branch needs affirmative evidence from every named order at the cutoff."""
        symbol = advisory["symbol"]
        day = datetime.fromisoformat(point["at"]).date()
        r = self.app.research
        history, broker, binding = r.history, r.broker, self.binding(symbol)
        if (
            not binding
            or not self.app.position_reviews.context(symbol)
            or self.store.unresolved_orders(symbol)
        ):
            self.app.position_reviews.prepare_context(symbol)
            self.note(advisory, point, now, wording.say("等待核实账户和原买单回执，暂缓操作。"))
            return
        closes = await self.reviews.reader.closes(symbol, day, now)
        if not closes or closes[-1]["date"] != day.isoformat() or closes[-1]["symbol"] != symbol:
            self.note(advisory, point, now, wording.say("等待指定交易日的正式收盘记录。"))
            return
        close = closes[-1]
        cutoff = parse_iso(close["session_end"])
        active = position_checks.active_since(advisory, point, self.store.plan_states(advisory["id"]))
        if (
            not active
            or parse_iso(active) > cutoff
            or market_day(cutoff) != day
            or cutoff + timedelta(minutes=5) > now
            or not (finite(close["price"]) or 0) > 0
            or history is not r.history
            or broker is not r.broker
            or self.binding(symbol) != binding
        ):
            return
        orders = [
            order
            for order in self._orders(advisory, table, r.account, all_buys=True)
            if active <= order["created_at"] <= iso(cutoff) and order["price"] in rule.buy_prices
        ]
        missing = wording.say("原单回执或成交时间尚未齐全，不能把缺失记录当作零成交。")
        if not orders or len(orders) > 6:
            self.note(advisory, point, now, missing)
            return
        checked = []
        for order in orders:
            found = await broker.find_order(order["client_order_id"])
            if broker is not r.broker or self.binding(symbol) != binding or history is not r.history:
                return
            if not isinstance(found, dict) or not _same_order(order, found):
                continue
            if found.get("filled_at") and (receipt := _receipt(order, found, cutoff)):
                checked.append({"price": order["price"], **receipt})
            elif (
                not found.get("filled_at")
                and finite(found.get("filled")) == 0
                and found.get("status") in {"accepted", "new", "canceled", "expired", "done_for_day"}
            ):
                checked.append({"price": order["price"], "filled": 0})
        positive = any(item["filled"] > 0 for item in checked)
        if not positive and (
            len(orders) != len(checked) or {r["price"] for r in checked} != set(rule.buy_prices)
        ):
            self.note(advisory, point, now, missing)
            return
        b = Bundle(symbol)
        b.readings.update(holding_key=binding, conditions={"buy_receipts": checked}, official_close=close)
        finding = (
            wording.say("截至正式收盘，已核实至少一笔原买单有成交。")
            if positive
            else wording.say("截至正式收盘，已逐笔核实两档买单均无成交。")
        )
        self.reviews.offer(
            advisory,
            point,
            {
                "answer": point["outcomes"][0 if positive else 1]["key"],
                "by": "指标",
                "from": "evidence",
                "rethink": False,
                "reasoning": finding,
            },
            now,
            b,
            sources=[close["source"], wording.say("原单回执与当前持仓")],
        )

    async def _opening(self, job, advisory, questions, now):
        source = self.app.research.history
        rows = await self.reviews.reader.opening(advisory["symbol"], now)
        if source is not self.app.research.history:
            return
        if not rows:
            self._checked[job] = now + timedelta(minutes=3)
            for point, _ in questions:
                self.note(advisory, point, now, wording.say("等待相邻交易日的正式收盘和当日开盘首分钟记录。"))
            return
        self._checked[job] = now + timedelta(minutes=10)
        for point, rule in questions:
            since = position_checks.active_since(advisory, point, self.store.plan_states(advisory["id"]))
            if not since or parse_iso(since) > parse_iso(rows[-1]["as_of"]):
                continue
            if answer := rule.outcome(point, rows[-1]["price"], rows[0]["price"]):
                self.reviews._market_proposal(advisory, point, rule, answer, now, rows)
                if rule.requires == "unfilled" and point["id"] not in self.reviews.visible(advisory):
                    self._checked[job] = now + timedelta(seconds=30)
            else:
                self.note(
                    advisory,
                    point,
                    now,
                    wording.say(
                        "前收盘 {before} 美元，开盘 {after} 美元，未出现指定跳空。",
                        before=rows[0]["price"],
                        after=rows[-1]["price"],
                    ),
                )

    async def _read(self, advisory, table, questions, now):
        symbol, aid = advisory["symbol"], advisory["id"]
        r = self.app.research
        binding, provider = self.binding(symbol), r.broker
        if not binding:
            for point, _ in questions:
                self.note(advisory, point, now, wording.say("缺少已连接的券商账户，无法确认本计划成交。"))
            return
        candidates = self._orders(advisory, table, r.account)
        if candidates:
            self.app.position_reviews.prepare_context(symbol)
        new_fill = False
        for order in candidates:
            client = order["client_order_id"]
            key = (aid, binding, client)
            if key in self._fills:
                continue
            # The original order stays readable after liquidation. Its positive receipt
            # belongs to the first verified holding, even across a service restart.
            cache_key = f"plan-fill:{aid}:{order['id']}"
            recorded = self.store.cache_get(cache_key)
            if recorded and recorded["holding"] != binding:
                continue
            found = await provider.find_order(client)
            if self.binding(symbol) != binding or r.broker is not provider:
                return
            if isinstance(found, dict) and (receipt := _receipt(order, found, now)):
                if not recorded:
                    self.store.cache_put(cache_key, {"holding": binding, "at": receipt["observed_at"]})
                elif not found.get("filled_at"):
                    receipt["observed_at"] = recorded["at"]
                self._fills[key] = receipt | {"price": order["price"]}
                new_fill = True
        for point, rule in questions:
            if not self.reviews._current(advisory, point):
                continue
            if rule.basis == "fill":
                self.reviews._market_proposal(advisory, point, rule, point["outcomes"][0]["key"], now, [])
            elif not self._matched(advisory, point, rule, now):
                self.note(
                    advisory, point, now, wording.say("等待本计划的实际成交回执。持仓变化不会被当作成交。")
                )
            elif new_fill:
                self.note(advisory, point, now, wording.say("已核实本计划的成交回执，继续跟踪后续价格条件。"))
                if rule.basis == "close":
                    self.reviews._checked_close.pop(symbol, None)
                    self.app._wakes["checkpoint_review"].set()

    def _matched(self, advisory, point, rule, at):
        aid, symbol = advisory["id"], advisory["symbol"]
        binding = self.binding(symbol)
        start = position_checks.active_since(advisory, point, self.store.plan_states(aid))
        if not start:
            return None
        for (plan_id, account, _client), receipt in self._fills.items():
            if (plan_id, account) != (aid, binding):
                continue
            if receipt["side"] != ("sell" if rule.requires == "sold" else "buy"):
                continue
            if rule.requires == "sold" and receipt["price"] != rule.prior_price:
                continue
            if rule.basis == "fill" and (
                not receipt["price"]
                or receipt["price"]
                not in [float(n) for n in re.findall(r"\d+(?:\.\d+)?", point["outcomes"][0]["evidence"])]
            ):
                continue
            if parse_iso(start) <= parse_iso(receipt["observed_at"]) <= at:
                return receipt
        return None

    def current(self, advisory, readings):
        """Do not approve yesterday's account evidence against a different position or account."""
        symbol = advisory["symbol"]
        if self.binding(symbol) != readings["holding_key"]:
            return False
        book = self.app.position_reviews.context(symbol)
        if (
            not book
            or book["unresolved"]
            or self.store.intraday_owner(symbol)
            or self.store.portfolio_owner(symbol)
        ):
            return False
        conditions = readings["conditions"]
        if conditions.get("execution") and (not book["held"] or book["sellable"] < 1):
            return False
        if conditions.get("working_buy") and not any(
            o.get("symbol") == symbol
            and o.get("side") == "buy"
            and o.get("id")
            and position_checks.digest(o["id"]) == conditions["working_buy"]
            for o in self.app.research.working or []
        ):
            return False
        return True

    def proof(self, advisory, point, rule, now, observations):
        """Return only the facts that have actually been established at this instant."""
        symbol, aid = advisory["symbol"], advisory["id"]
        states = self.store.plan_states(aid)
        written = advisory["analysis"]["plan"]
        table = plan.table(written, plan.happened(written, states))
        if not rule.valid(table, states, self.store.event_reviews(aid)):
            return None
        if not rule.requires:
            return {}
        if rule.requires == "active":
            for ref in point["after"]:
                sid, _, key = ref.partition(".")
                verdict = states.get(sid, {}).get("verdict") or {}
                if verdict.get("by") == "你" and verdict.get("answer") == key:
                    return {"activation": ref}
            self.note(advisory, point, now, wording.say("等待批准启用建仓方案，启用前的触价不计入。"))
            return None
        if rule.requires == "payroll":
            return None  # the document reader must handle this, never the price alone
        gap = ""
        if rule.requires == "unfilled" and len(observations) == 2:
            gap = wording.say(
                "前收盘 {before} 美元，开盘 {after} 美元，已跳空跌破。"
                "尚未核实本计划的未成交买单，建议暂缓操作。",
                before=observations[0]["price"],
                after=observations[-1]["price"],
            )
        book = self.app.position_reviews.context(symbol)
        if (
            not book
            or book["unresolved"]
            or self.store.intraday_owner(symbol)
            or self.store.portfolio_owner(symbol)
        ):
            self.app.position_reviews.prepare_context(symbol)
            self.note(
                advisory, point, now, gap or wording.say("价格条件已记录，仍需核实账户、独立仓位和原单状态。")
            )
            return None
        available = [
            e
            for e in table.get("entries", [])
            if states.get(e["id"], {}).get("status", "waiting") in {"waiting", "due"}
        ]
        working = self.app.research.working or []
        originals = {
            r["broker_order_id"]
            for r in self._orders(advisory, table, self.app.research.account)
            if r["request"].get("side") == "buy"
        }
        has_order = next(
            (
                position_checks.digest(o["id"])
                for o in working
                if o.get("symbol") == symbol
                and o.get("side") == "buy"
                and o.get("id")
                and o["id"] in originals
                and finite(o.get("limit_price")) in {e["price"] for e in available if e.get("price")}
            ),
            None,
        )
        if rule.requires in {"pending_buy", "unfilled"} and not has_order:
            self.note(
                advisory,
                point,
                now,
                gap or wording.say("价格已触线，尚未证实本计划有未成交的买单，建议暂缓操作。"),
            )
            return None
        if rule.requires == "unfilled":
            return {"working_buy": has_order}
        at = now
        if observations:
            last = observations[-1]
            at = parse_iso(last.get("as_of") or last["session_end"])
        receipt = self._matched(advisory, point, rule, at)
        if not receipt:
            self.note(advisory, point, now, wording.say("等待本计划的实际成交回执。持仓变化不会被当作成交。"))
            return None
        if book["sellable"] < 1:
            self.note(advisory, point, now, wording.say("已核实原单成交，当前没有足够的可卖股数。"))
            return None
        if rule.requires == "guarded":
            gate = states.get(rule.unless[0].partition(".")[0], {})
            if (
                not (gate.get("verdict") or {}).get("answer")
                or not gate.get("settled_at")
                or market_day(parse_iso(gate["settled_at"])) != market_day(now)
                or any(
                    states.get(t["id"], {}).get("status", "waiting") != "waiting"
                    for t in table.get("targets", [])
                )
            ):
                self.note(
                    advisory,
                    point,
                    now,
                    wording.say("触价已确认，但当前退出条件或此前减仓回执尚未核清，建议暂缓操作。"),
                )
                return None
        return {
            "execution": receipt,
            "held": book["held"],
            "sellable": book["sellable"],
            "working_buy": has_order,
        }
