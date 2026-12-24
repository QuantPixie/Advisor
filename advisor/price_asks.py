"""Prices at which the plan leaves what follows to the reader.

The service watches such a price as it does any other of the plan (``market_checks``). When it comes
the reader is brought the question once, with their holding, the orders still working and what each
answer does. Nothing is answered for them: no outcome goes on record, no step moves and no order is
touched until they choose. An answer that changes nothing has the price watched again, and they are
asked again no sooner than the next session.

This module must never import the trading desk. A sale an answer calls for is drafted for the
reader's own ticket, where the desk checks it and they confirm it like any other.
"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from . import wording
from .analytics import cite, market_checks, plan, position_checks, sale_words
from .analytics.overlays import LOT
from .util import MARKET_TZ, cents, finite, iso, market_day, parse_iso, utcnow

ACCOUNT_WAIT = timedelta(minutes=3)  # how long a question waits to be told what the reader holds
CONSEQUENCE = 90  # characters of what an answer brings, in a push: the card has all of it
_WATCHED = {"status": "waiting", "due_at": None, "told_at": None, "settled_at": None}
# On file, by plan and event: the prices that have come while the account is being read, and the last
# close that came while they held nothing.
_MET, _FLAT = "price-ask:met", "price-ask:flat:"


class Shares(NamedTuple):
    """The reader's shares of a stock as last read, for the sale an answer calls for."""

    held: float
    free: float  # no order, call or settlement lays claim to them
    selling: float  # in sell orders at the broker
    puts: float
    read: bool  # whether the orders at the broker could be read


def rule_for(advisory: dict, point: dict) -> market_checks.Rule | None:
    """The price that brings a question of the plan to the reader. Where the plan also has the holding
    looked at again from that very price on, a price that stands on it counts here too: the one
    question then does for both."""
    written = advisory["analysis"]["plan"]
    rule = market_checks.recurring(point, advisory["symbol"])
    if not rule or not rule.asks:
        return None
    outcomes = {f"{event['id']}.{row['key']}" for event in plan.events(written) for row in event["outcomes"]}
    if not outcomes.issuperset(rule.unless):
        return None  # it is said to end with something the plan does not have
    if rule.op in "<>" and any(
        not line["sell_pct"] and _at(line) == _speaks_for(rule)
        for line in position_checks.levels(advisory, written)
    ):
        return replace(rule, op="≤" if rule.op == "<" else "≥")
    return rule


def _at(line: dict) -> tuple:
    return line["price"], line["basis"], line["kind"] == "review_up"


def _speaks_for(rule: market_checks.Rule) -> tuple | None:
    """The price a question is about as a line of the plan has it (``_at``), unless it is of one minute."""
    return None if rule.clock else (rule.value, rule.basis, rule.op in "≥>")


def ended(rule: market_checks.Rule | None, step: str, states: dict) -> dict | None:
    """What came about that ends a question nobody has answered: none of its answers can be given now."""
    if not rule or not rule.asks or ((states.get(step) or {}).get("verdict") or {}).get("answer"):
        return None
    return rule.ended(states)


def _sale(point: dict, outcome: dict) -> sale_words.Sale | None:
    """The sale an answer calls for, which what is asked can hold to some of the shares."""
    return sale_words.sale(outcome, f"{point['what']}。{point['question']}")


def reading_of(state: dict) -> dict | None:
    """What was read when the question was put to the reader: while it is open, and after an answer."""
    verdict = state.get("verdict") or {}
    return verdict.get("asked") or (verdict.get("kept") or {}).get("asked")


def _later(at: str, than: str) -> bool:
    return parse_iso(at) > parse_iso(than)


def _again(rule: market_checks.Rule, state: dict, reading: dict) -> bool:
    """Whether a price that has come brings the question, by what the reader said of it before: no
    sooner than the next session and, where it has to leave the line first, only once it has."""
    kept = (state.get("verdict") or {}).get("kept")
    if not kept:
        return True
    left = kept.get("left")
    returned = not rule.returns or bool(left and _later(reading["at"], left))
    return reading["day"] > kept["day"] and returned


def reading_text(rule: market_checks.Rule, reading: dict) -> str:
    """The price that came: what was read, when, and the line of the plan it met."""
    price = f"{reading['price']:g}"
    if rule.basis == "close":
        said = wording.say(
            "{day} 正式收盘价 {price} 美元，已到计划的复核价位（{line}）。",
            day=reading["day"],
            price=price,
            line=rule.line(),
        )
        if later := reading.get("later"):
            said += wording.say(
                "最近一次（{day}）收盘价是 {price} 美元。", day=later["day"], price=f"{later['price']:g}"
            )
    else:
        said = wording.say(
            "美东 {at} 成交价 {price} 美元，已到计划的复核价位（{line}）。",
            at=f"{parse_iso(reading['at']).astimezone(MARKET_TZ):%m-%d %H:%M}",
            price=price,
            line=rule.line(),
        )
    if rule.partial:
        said += wording.say("系统只核对了价格。计划写的其他条件由你对照核对。")
    return said


def carry(symbol: str, before: dict, after: dict, states: dict, kept: dict) -> None:
    """A new plan that asks the same of the same price goes on where the one before it stood: a
    question still open stays open and is not pushed again, and an answer given stands for the
    session it was given for. ``before`` and ``after`` are the two analyses."""

    def questions(analysis: dict, steps: dict) -> dict[tuple, list[tuple]]:
        found: dict[tuple, list[tuple]] = {}
        advisory = {"symbol": symbol, "analysis": analysis}
        table = plan.table(analysis["plan"], plan.happened(analysis["plan"], steps))
        for point in table["checkpoints"]:
            if (rule := rule_for(advisory, point)) and rule.valid(table, steps, {}):
                sales = sorted(str(_sale(point, outcome)) for outcome in point["outcomes"])
                key = (rule.op, rule.value, rule.basis, rule.clock, rule.requires, rule.partial, *sales)
                found.setdefault(key, []).append((point, rule))
        return found

    if not any(reading_of(state) or (state.get("verdict") or {}).get("kept") for state in states.values()):
        return
    new = questions(after, kept)
    for key, points in questions(before, states).items():
        if len(points) != 1 or len(new.get(key, ())) != 1:
            continue
        (old, _), (target, rule) = points[0], new[key][0]
        state = states.get(old["id"]) or {}
        verdict = state.get("verdict") or {}
        if (kept.get(target["id"]) or {}).get("verdict") or verdict.get("answer"):
            continue
        moved = {name: state.get(name) for name in ("status", "due_at", "told_at", "settled_at")}
        if verdict.get("asked") and state["status"] == "due" and not rule.next_session:
            kept[target["id"]] = moved | {"verdict": verdict}
        elif (last := verdict.get("kept")) and state["status"] == "waiting":
            named = next((o["key"] for o in target["outcomes"] if o["label"] == last["label"]), None)
            last = last | {"outcome": named}
            if rule.next_session:  # a price from before its first session is no question of its own
                last.pop("asked", None)
            kept[target["id"]] = moved | {"verdict": verdict | {"kept": last}}


class PriceAsks:
    """The questions of the plans in force that wait for a price, and those the reader has open."""

    rule = staticmethod(rule_for)

    def __init__(self, reviews: Any) -> None:
        self.reviews = reviews
        self.app, self.store = reviews.app, reviews.store
        # Prices that have come while the account is being read: by plan and event, the stock, what was
        # read and since when it waits. On file, because the price may have gone after a restart, which
        # leaves the account a minute more to be read.
        soonest = utcnow() - ACCOUNT_WAIT + timedelta(minutes=1)
        self._met = {
            key: row | {"since": iso(max(parse_iso(row["since"]), soonest))}
            for key, row in (self.store.cache_get(_MET) or {}).items()
        }
        self._filed = dict(self._met)

    @property
    def waiting(self) -> bool:
        """Whether a question is held up by the account."""
        return bool(self._met)

    @staticmethod
    def listens(rule: market_checks.Rule, state: dict, today: str) -> dict | None:
        """The line a pushed price is compared with: where it brings the question or, after an answer,
        where the price leaves first. None once the question cannot come any more that day."""
        kept = (state.get("verdict") or {}).get("kept")
        if kept and not kept.get("left"):
            return rule.bound(met=False)
        return rule.bound() if not kept or kept["day"] < today else None

    def _watched(self, advisory: dict, table: dict) -> list[tuple[dict, market_checks.Rule]]:
        """The questions whose price can still come."""
        found = (self.reviews.market_questions(advisory, table, basis) for basis in ("touch", "close"))
        return [(point, rule) for rows in found for point, rule in rows if rule.asks]

    def apart(self, advisory: dict, table: dict, lines: list[dict]) -> list[dict]:
        """The lines to look at the holding again that no question of the plan speaks for: one that can
        still come at that price, or was put to the reader at it. A sale has a line of its own."""
        states = self.store.plan_states(advisory["id"])
        rules = [rule for _, rule in self._watched(advisory, table) if self.reviews.priced(rule)]
        for point in plan.events(advisory["analysis"]["plan"]):
            state = states.get(point["id"]) or {}
            if reading_of(state) or (state.get("verdict") or {}).get("answer"):
                rules += filter(None, [rule_for(advisory, point)])
        spoken_for = set(map(_speaks_for, rules))
        return [line for line in lines if line["sell_pct"] or _at(line) not in spoken_for]

    def observe(self, advisory: dict, point: dict, rule: market_checks.Rule, now: datetime, reading: dict):
        """One price of a question that waits: ``reading`` has the price, when it was made (``at``),
        the session it belongs to (``day``) and its ``source``."""
        aid, symbol, step = advisory["id"], advisory["symbol"], point["id"]
        state = self.store.plan_states(aid).get(step) or {}
        if state.get("status", "waiting") != "waiting":
            return
        if not rule.met(reading["price"]):
            verdict = state.get("verdict") or {}
            kept = verdict.get("kept")
            if kept and rule.returns and not kept.get("left") and _later(reading["at"], kept["at"]):
                left = {"kept": kept | {"left": reading["at"]}}
                self.store.mark_step(aid, symbol, step, verdict=verdict | left)
            return
        key = f"{aid}:{step}"
        if not _again(rule, state, reading) or (
            rule.basis == "close" and reading["day"] <= (self.store.cache_get(_FLAT + key) or "")
        ):
            return  # they have said what of this price, or held nothing when that session closed
        self._met.setdefault(key, {"symbol": symbol, "reading": reading, "since": iso(now)})
        self._ask(key, now)
        self._file()

    def closed(
        self,
        advisory: dict,
        point: dict,
        rule: market_checks.Rule,
        now: datetime,
        rows: list[dict],
        start: str,
    ) -> None:
        """The last closes of a question that waits, oldest first: the latest that has come to its price
        is asked about, also where an earlier evening was missed. ``start``: when the question began."""
        last = rows[-1]
        for row in sorted(rows, key=lambda row: (not rule.met(row["price"]), row["date"]), reverse=True):
            if parse_iso(row["session_end"]) < parse_iso(start) or (
                rule.next_session and row["date"] <= market_day(parse_iso(start)).isoformat()
            ):
                continue
            reading = {"at": row["session_end"], "day": row["date"]}
            reading |= {"price": row["price"], "source": row["source"]}
            if row is not last:
                reading["later"] = {"day": last["date"], "price": last["price"]}
            self.observe(advisory, point, rule, now, reading)

    def unheld(self, advisory: dict, questions: list[tuple], now: datetime) -> None:
        """Keep that the account held nothing when a session closed, also while its close is still to
        come: it asks nothing about shares bought later."""
        asked = [(point, rule) for point, rule in questions if rule.asks and rule.requires == "held"]
        if asked and self.reviews.planner._flat(advisory):
            for point, rule in asked:
                self._flat_on(f"{advisory['id']}:{point['id']}", rule.spoken_for(now).isoformat())

    def _flat_on(self, key: str, day: str) -> None:
        if day > (self.store.cache_get(_FLAT + key) or ""):
            self.store.cache_put(_FLAT + key, day)

    def cycle(self, now: datetime) -> None:
        """Take up again the questions the account held up."""
        for key in list(self._met):
            self._ask(key, now)
        self._file()

    def _file(self) -> None:
        if self._met != self._filed:
            self.store.cache_put(_MET, self._met)
            self._filed = dict(self._met)

    def _open(self, key: str) -> tuple[dict, dict, market_checks.Rule] | None:
        """The question a price has come for, while the plan in force waits for it and the reader has
        not dealt with it."""
        aid, _, step = key.partition(":")
        symbol, reading = self._met[key]["symbol"], self._met[key]["reading"]
        current = self.reviews.planner._current(symbol) if self.store.watch(symbol) else None
        if not current or str(current[0]["id"]) != aid:
            return None
        state = self.store.plan_states(current[0]["id"]).get(step) or {}
        for point, rule in self._watched(*current):
            if point["id"] == step and _again(rule, state, reading):
                return current[0], point, rule
        return None

    def _holding(self, advisory: dict, since: datetime, now: datetime) -> tuple[str | None, dict | None]:
        """What the reader holds, ``held``, ``flat`` or ``unknown``, with the account it was read off.
        None while a connected account is still being read."""
        research, symbol = self.app.research, advisory["symbol"]
        if research.account_mode == "live":
            if book := self.app.position_reviews.context(symbol):
                return ("held" if book["held"] > 0 else "flat"), book
            if now - since < ACCOUNT_WAIT:
                self.app.position_reviews.prepare_context(symbol)
                return None, None
        watch = self.store.watch(symbol) or {"symbol": symbol}
        return self.reviews.planner._holding(advisory, research.position(watch, None)), None

    def _ask(self, key: str, now: datetime) -> None:
        found, reading = self._open(key), self._met[key]["reading"]
        if not found:
            del self._met[key]
            return
        advisory, point, rule = found
        holding, book = self._holding(advisory, parse_iso(self._met[key]["since"]), now)
        if holding is None and rule.requires == "held":
            return
        del self._met[key]
        if rule.requires == "held" and holding == "flat":
            if rule.basis == "close":
                self._flat_on(key, max(reading["day"], rule.spoken_for(now).isoformat()))
            return
        symbol, step, planner = advisory["symbol"], point["id"], self.reviews.planner
        self.store.mark_step(
            advisory["id"],
            symbol,
            step,
            status="due",
            due_at=iso(now),
            told_at=iso(now),
            settled_at=None,
            verdict=self.question(rule, reading),
        )
        planner._publish("plan", {"symbol": symbol})
        self.app._spawn(
            planner._tell(
                symbol,
                advisory,
                title=wording.say(
                    "{symbol}｜到价了，等你决定：{what}",
                    symbol=symbol,
                    what=re.sub(rf"^{re.escape(symbol)}(?![A-Za-z])\s*", "", point["what"]),
                ),
                lines=[
                    reading_text(rule, reading),
                    *self._account(symbol, holding, book),
                    *(self._choice(outcome) for outcome in point["outcomes"]),
                    wording.say("在操作卡片里选定。系统不会替你卖出或撤单。"),
                ],
                plan_step=step,
                prompt=True,
            )
        )

    @staticmethod
    def question(rule: market_checks.Rule, asked: dict) -> dict:
        """The question as it stands open: a finding, and no answer."""
        return {
            "by": "指标",
            "from": "evidence",
            "answer": "",
            "reasoning": reading_text(rule, asked),
            "rethink": False,
            "asked": asked,
        }

    @staticmethod
    def _choice(outcome: dict) -> str:
        then = cite.plain(plan.review_response(outcome)) or wording.say("按原计划继续")
        if len(then) > (most := wording.room(CONSEQUENCE)):
            then = then[: most - 1] + "…"
        return wording.say("· {outcome}：{then}", outcome=plan.outcome_named(outcome), then=then)

    def _account(self, symbol: str, holding: str | None, book: dict | None) -> list[str]:
        """What the reader has to do with, as the account was last read."""
        if holding == "unknown":
            return [wording.say("暂时读不到持仓。没有持股的话，不用处理。")]
        if not book:
            held = (self.app.research.holdings.get(symbol) or {}).get("shares")
            if holding != "held" or not held:
                return []
            return [wording.say("持有 {held} 股。挂单暂时读不到，可卖数量要在下单时核对。", held=f"{held:g}")]
        if book["held"] <= 0:
            return [wording.say("账户当前没有持股。")]
        said = [
            wording.say(
                "持有 {held} 股，可卖 {sellable} 股",
                held=f"{book['held']:g}",
                sellable=f"{max(book['sellable'] - book['settling'], 0):g}",
            )
        ]
        if book["puts"]:
            said.append(wording.say("看跌期权 {count} 张", count=f"{book['puts']:g}"))
        if book["buys"]["count"]:
            said.append(wording.say("未成交买单 {count} 笔", count=book["buys"]["count"]))
        lines = [wording.say("，").join(said) + wording.say("。")]
        if book["unresolved"]:
            lines.append(wording.say("有订单还没有明确回执，等回执到了再下单。"))
        if self.store.intraday_owner(symbol) or self.store.portfolio_owner(symbol):
            lines.append(wording.say("日内策略也在使用这只股票，下单前先核对哪些是它的持股。"))
        return lines

    def state(self, advisory: dict, point: dict) -> dict | None:
        """What the page says of a question that cannot be asked yet, or needs no answer any more.
        ``label`` stands for how its price is watched where it is not."""
        rule, states = rule_for(advisory, point), self.store.plan_states(advisory["id"])
        state = states.get(point["id"]) or {}
        if not rule or (state.get("verdict") or {}).get("answer"):
            return None
        if over := rule.ended(states):
            return {
                "at": over.get("settled_at") or over.get("told_at") or iso(utcnow()),
                "label": wording.say("已停止核价"),
                "detail": wording.say("计划里的结束条件已出现，不再核对这个价位。"),
            }
        if state.get("status", "waiting") != "waiting":
            return None
        table = plan.table(advisory["analysis"]["plan"], plan.happened(advisory["analysis"]["plan"], states))
        if not rule.valid(table, states, self.reviews.visible(advisory)):
            return {
                "at": iso(utcnow()),
                "label": wording.say("暂停核价"),
                "detail": wording.say("计划里的结束条件还没有定论，有结果前暂停核对这个价位。"),
            }
        if rule.requires == "held" and self.reviews.planner._flat(advisory):
            return {
                "at": self.app.research.account_as_of or iso(utcnow()),
                "detail": wording.say("当前没有持股，买入后开始核对。"),
            }
        return None

    def reopened(self, advisory: dict, point: dict, state: dict) -> dict:
        """The step once the reader takes an answer back: the question they were asked is open again.
        One they answered before its price came has the price watched."""
        rule, asked = rule_for(advisory, point), reading_of(state)
        if rule and asked:
            question = {"due_at": iso(utcnow()), "verdict": self.question(rule, asked)}
            return {"status": "due", "told_at": iso(utcnow()), "settled_at": None} | question
        return _WATCHED | {"verdict": None}

    def keep(self, advisory: dict, point: dict, outcome: dict, state: dict, now: datetime) -> dict | None:
        """The step after an answer that has the price watched again. None where the answer settles
        the question: it moves the plan, has shares sold, or says that this is the end of it."""
        rule = rule_for(advisory, point)
        if not rule or not plan.comes_back(outcome) or _sale(point, outcome):
            return None
        written, states = advisory["analysis"]["plan"], self.store.plan_states(advisory["id"])
        occurred = [ref for ref in plan.happened(written, states) if ref.partition(".")[0] != point["id"]]
        before = plan.table(written, occurred)
        after = plan.table(written, [*occurred, f"{point['id']}.{outcome['key']}"])
        change = plan.moves(before, after)
        if change["adds"] or change["drops"] or before.get("price_checks") != after.get("price_checks"):
            return None
        if rule.returns:
            again = wording.say(
                "从下一个交易日起，价格离开后再次{line}时，会重新提醒你决定。", line=rule.line()
            )
            if rule.basis == "close":
                again = wording.say(
                    "正式收盘价离开这个价位后再次{line}时，会重新提醒你决定。", line=rule.line()
                )
        elif rule.basis == "close":
            again = wording.say("之后的正式收盘价{line}时，会再次提醒你决定。", line=rule.line())
        else:
            again = wording.say(
                "之后的交易日 {time} ET 报价{line}时，会再次提醒你决定。", time=rule.clock, line=rule.line()
            )
        said = wording.say(
            "你在 {day} 选择了“{outcome}”。",
            day=market_day(now).isoformat(),
            outcome=plan.outcome_named(outcome),
        )
        asked = reading_of(state)
        kept = {
            "outcome": outcome["key"],
            "label": outcome["label"],
            "day": max((asked or {}).get("day") or "", rule.spoken_for(now).isoformat()),
            "at": iso(now),
            "again": again,
            **({"asked": asked} if asked else {}),
        }
        finding = {"by": "指标", "from": "evidence", "answer": "", "reasoning": said + again}
        return _WATCHED | {"verdict": finding | {"rethink": False, "kept": kept}}

    def arrange(
        self,
        advisory: dict,
        point: dict,
        outcomes: list[dict],
        occurred: list[str],
        state: dict,
        quote: dict | None,
        shares: Shares | None,
    ) -> None:
        """Say of each answer whether it has the reader sell, with the ticket for it where the plan has
        no step of its own for that sale. After an answer it is offered until a sale has been sent since.
        ``shares`` is None while nobody knows what they hold."""
        written = advisory["analysis"]["plan"]
        for outcome in outcomes:
            sale, ref = _sale(point, outcome), outcome["ref"]
            outcome["sells"] = sale is not None
            if (
                not sale
                or any(
                    ref in (row.get("after") or ()) for row in plan.table(written, [*occurred, ref])["sells"]
                )
                or (outcome["happened"] and self._sold(advisory["symbol"], state["settled_at"]))
            ):
                continue
            if shares and (draft := self.draft(outcome, sale, quote, shares)):
                outcome["exit"] = draft
            elif shares:
                outcome["unsold"] = wording.say("当前没有可以卖出的股份，选定后只更新计划。")

    def unsent(self, advisory: dict, point: dict, state: dict) -> bool:
        """Whether the reader's answer has shares sold and no sale has been sent since."""
        answer = (state.get("verdict") or {}).get("answer")
        outcome = next((row for row in point["outcomes"] if row["key"] == answer), None)
        return bool(
            outcome
            and rule_for(advisory, point)
            and _sale(point, outcome)
            and not self._sold(advisory["symbol"], state["settled_at"])
        )

    def _sold(self, symbol: str, since: str | None) -> bool:
        account = self.app.research.account
        return bool(account and self.store.sold_since(symbol, account, since or ""))

    @staticmethod
    def draft(outcome: dict, sale: sale_words.Sale, quote: dict | None, shares: Shares) -> dict | None:
        """The sale an answer calls for, as a ticket for the reader to check and confirm themselves.
        Nothing is sent, and a quantity that is in any doubt is left for them to fill in."""
        spared = min(shares.held, math.floor(max(shares.puts, 0.0)) * LOT) if sale.unprotected else 0
        free = math.floor(max(shares.free - spared, 0.0))
        if free < 1:
            return None
        basis = [wording.say("你选了“{outcome}”。", outcome=plan.outcome_named(outcome))]
        count, warnings = None, []
        if not shares.read:
            warnings.append(wording.say("挂单暂时读不到，请核对可卖数量后填写股数。"))
        elif sale.percent is None:
            warnings.append(wording.say("计划没有写明卖出多少股，或写法无法可靠换算，请自行填写。"))
        elif sale.percent < 100 and shares.selling:
            warnings.append(wording.say("已有卖单占用一部分持股，请核对后填写股数。"))
        else:
            # A part is one of what is held then, as for any other sale of a plan.
            part = math.floor(round((shares.held - spared) * sale.percent / 100, 6))
            count = min(max(part, 1), free)
            basis.append(
                wording.say("按当前可卖的 {free} 股计算。", free=free)
                if sale.percent == 100
                else wording.say("计划要卖出持股的 {percent}%。", percent=f"{sale.percent:.4g}")
            )
        if spared:
            basis.append(wording.say("看跌期权保护着的 {shares} 股不在这张单里。", shares=f"{spared:g}"))
        bid, last = (finite((quote or {}).get(name)) for name in ("bid", "price"))
        price = bid or last
        if bid:
            basis.append(wording.say("限价取当前买一价，避免成交价滑出预期。"))
        elif last:
            warnings.append(wording.say("暂时没有买一价，限价取自最近成交价，提交前请核对。"))
        else:
            warnings.append(wording.say("暂时没有报价，请自行填写限价。"))
        return {
            "side": "sell",
            "type": "limit",
            "limit_price": cents(price) if price else None,
            "stop_price": None,
            "shares": count,
            "take_profit": None,
            "stop_loss": None,
            "time_in_force": "day",
            "basis": basis,
            "warnings": warnings,
        }
