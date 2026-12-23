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
from datetime import datetime, timedelta
from typing import Any

from . import wording
from .analytics import cite, market_checks, plan
from .analytics.overlays import LOT
from .util import MARKET_TZ, cents, finite, iso, market_day, parse_iso, utcnow

ACCOUNT_WAIT = timedelta(minutes=3)  # how long a question waits to be told what the reader holds
CONSEQUENCE = 90  # characters of what an answer brings, in a push: the card has all of it
_WATCHED = {"status": "waiting", "due_at": None, "told_at": None, "settled_at": None}

# Words for selling shares now, where they do not name an order, a line or a rule that already stands.
_SELL = re.compile(
    r"退出(?![^，]{0,8}(?:要求|条件|计划|方案|步骤|规则|复核|监测))|清仓(?!条件)|[减平]仓(?!单|计划|步骤|位)|减持|"
    r"卖出(?!单|价|计划|步骤)|兑现|离场|了结|落袋|"
    r"(?:确认|执行|[首先]|直接|立即|全部|手动|人工|选择|同意|现在|一次性|分批|本次)止[盈损](?!单|位|线|价|点|计划|步骤|条件|规则)|"
    r"^止[盈损](?=$|一半|\d+[%％]|[一二两三四五六七八九]成|[部全]|卖|离场)"
)
_STANDS = re.compile(r"[上下]移|收紧|放宽|抬高|提高|设[置为定]|调整|维持|保持|保留|不变|照旧|照常")
_PERCENT = re.compile(r"(\d{1,3})(?:\.0+)?[%％]")
_TENTHS = re.compile(r"([一二两三四五六七八九])成(?!交(?!易))")
_HALF = re.compile(r"一半|半仓|减半|半数")
_PARTLY = re.compile(
    r"部分|分批|逐步|若干|一些|少量|适当|分之|\d股|[首第][\d一二三四五]?[批笔档]|交易仓|短线仓|新增|本[轮批]"
)
_WHOLLY = re.compile(r"全部|所有|全数|清仓|全退|退出|离场|了结")
_REDUCED = re.compile(r"减仓|减持")
_UNPROTECTED = re.compile(r"未受保护|没有(?:被|受)?保护")
_OPTIONS = re.compile(r"期权|看[跌涨]|认[沽购]|合约")
# Said of another time. A condition holds back what follows it, unless it is only that nothing else came up.
_LATER = re.compile(
    r"再(?=[次度跌涨卖减退清])|后续|之后|下次|[跌涨]至|[跌涨]到|跌破|突破|另行(?=[卖减退清])|^\s*(?:若|如|除非)[未无没]"
)
_IF = re.compile(r"^\s*(?:若|如果|倘若|一旦|除非)(?![未无没尚])|^\s*否则")
# What is not to be sold, a sale that is called off, and another reason to sell.
_SPARED = re.compile(
    r"(?:不(?!高于|低于|超过|少于|足)|未(?!受保护|成交)|无需|无须|避免|[别勿]).*|^\s*(?:其他|另外).*|"
    r"(?:停止|暂停|暂缓|暂不|取消|撤销|撤下|撤掉|结束)(?:剩余|全部|原有|所有|分批|后续|已有|原定|未成交|人工|的)*"
    rf"(?:{market_checks.EXIT.pattern})"
)


def _clauses(text: str) -> list[str]:
    """What a text has done now, in parts."""
    said = []
    for sentence in re.split(r"[。；;！!\n]", re.sub(r"\[[^\]]*\]", "", text or "")):
        for clause in plan.CLAUSES.split(sentence):
            if _IF.search(clause):
                break
            if clause.strip() and not _LATER.search(clause):
                said.append(clause)
    return said


def _left(text: str) -> str:
    return _SPARED.sub("", plan.UNDONE.sub("", text))


def _sold(clause: str) -> bool:
    found = _SELL.search(_left(clause))
    if not found or (_OPTIONS.search(clause) and "股" not in clause):
        return False
    return "止" not in found[0] or not _STANDS.search(clause)


def _sales(text: str) -> list[str]:
    """The parts of a text that have shares of the stock sold now."""
    return list(filter(_sold, _clauses(text)))


def sells(outcome: dict) -> bool:
    """Whether the reader sells by giving this answer. Its name decides where it says so, or says that
    nothing is sold, and else what follows from it. It only ever opens a ticket for them to check."""
    name = outcome["label"]
    if _sales(name):
        return True
    if market_checks.EXIT.search(name) and not market_checks.EXIT.search(_left(name)):
        return False
    return bool(_sales(outcome.get("then") or ""))


def portion(outcome: dict) -> int | None:
    """How much of the shares an answer sells, in percent. None where the plan does not say, or says
    it of something else than the holding: the reader then fills in the quantity."""
    then = outcome.get("then") or ""
    text = "，".join(dict.fromkeys([*_sales(outcome["label"]), *_sales(then)]))
    figures = {int(n) for n in _PERCENT.findall(text)}
    figures |= {("一二三四五六七八九".index(n.replace("两", "二")) + 1) * 10 for n in _TENTHS.findall(text)}
    if _HALF.search(text):
        figures.add(50)
    if (
        len(figures) > 1
        or _PARTLY.search(text)
        or _OPTIONS.search(text)
        or (not figures and _REDUCED.search(text))
    ):
        return None
    pct = figures.pop() if figures else 100 if _WHOLLY.search(text) else None
    whole = "，".join([outcome["label"], *_clauses(then)])
    return pct if pct and pct <= 100 and plan.review_terms_match(whole, pct) else None


def reading_text(rule: market_checks.Rule, asked: dict) -> str:
    """The price that came, in a line: what was read, when, and the line of the plan it met."""
    price = f"{asked['price']:g}"
    if rule.basis == "close":
        return wording.say(
            "{day} 正式收盘价 {price} 美元，已到计划的复核价位（{line}）。",
            day=asked["day"],
            price=price,
            line=rule.line(),
        )
    return wording.say(
        "美东 {at} 成交价 {price} 美元，已到计划的复核价位（{line}）。",
        at=f"{parse_iso(asked['at']).astimezone(MARKET_TZ):%m-%d %H:%M}",
        price=price,
        line=rule.line(),
    )


def carry(symbol: str, before: dict, after: dict, states: dict, kept: dict) -> None:
    """A new plan that asks the same of the same price goes on where the one before it stood: a
    question still open stays open and is not pushed again, and an answer given stands for the
    session it was given for."""

    def questions(written: dict, steps: dict) -> dict[tuple, list[dict]]:
        found: dict[tuple, list[dict]] = {}
        for point in plan.table(written, plan.happened(written, steps))["checkpoints"]:
            if (rule := market_checks.recurring(point, symbol)) and rule.asks:
                key = (rule.op, rule.value, rule.basis, rule.clock, rule.requires)
                found.setdefault(key, []).append(point)
        return found

    if not any((state.get("verdict") or {}).keys() & {"asked", "kept"} for state in states.values()):
        return
    new = questions(after, kept)
    for key, points in questions(before, states).items():
        if len(points) != 1 or len(new.get(key, ())) != 1:
            continue
        old, target = points[0], new[key][0]
        state = states.get(old["id"]) or {}
        verdict = state.get("verdict") or {}
        if (kept.get(target["id"]) or {}).get("verdict") or verdict.get("answer"):
            continue
        moved = {name: state.get(name) for name in ("status", "due_at", "told_at", "settled_at")}
        if verdict.get("asked") and state["status"] == "due":
            kept[target["id"]] = moved | {"verdict": verdict}
        elif (last := verdict.get("kept")) and state["status"] == "waiting":
            named = next((o["key"] for o in target["outcomes"] if o["label"] == last["label"]), None)
            kept[target["id"]] = moved | {"verdict": verdict | {"kept": last | {"outcome": named}}}


class PriceAsks:
    """The questions of the plans in force that wait for a price, and those the reader has open."""

    def __init__(self, reviews: Any) -> None:
        self.reviews = reviews
        self.app, self.store = reviews.app, reviews.store
        # A price that has come, while the account is being read: (advisory, event) -> what was read.
        self._met: dict[tuple[int, str], tuple[dict, dict, market_checks.Rule, dict, datetime]] = {}

    @staticmethod
    def rule(advisory: dict, point: dict) -> market_checks.Rule | None:
        rule = market_checks.recurring(point, advisory["symbol"])
        return rule if rule and rule.asks else None

    @staticmethod
    def _flat_key(aid: int, step: str) -> str:
        return f"price-ask:flat:{aid}:{step}"

    @property
    def waiting(self) -> bool:
        """Whether a question is held up by the account."""
        return bool(self._met)

    def listens(self, rule: market_checks.Rule, state: dict, today: str) -> bool:
        """Whether a pushed price beyond the line could bring the question now. After an answer it
        cannot before the price has left the line, and never twice in a session."""
        kept = (state.get("verdict") or {}).get("kept")
        return not kept or bool(kept["day"] < today and (rule.clock or kept.get("left")))

    def observe(self, advisory: dict, point: dict, rule: market_checks.Rule, now: datetime, reading: dict):
        """One price of a question that waits: ``reading`` has the price, when it was made (``at``),
        the session it belongs to (``day``) and its ``source``."""
        aid, step = advisory["id"], point["id"]
        state = self.store.plan_states(aid).get(step) or {}
        if state.get("status", "waiting") != "waiting":
            return
        verdict = state.get("verdict") or {}
        kept = verdict.get("kept")
        if not rule.met(reading["price"]):
            if kept and rule.basis == "touch" and not kept.get("left"):
                self.store.mark_step(
                    aid, advisory["symbol"], step, verdict=verdict | {"kept": kept | {"left": True}}
                )
            return
        if kept and not (
            reading["day"] > kept["day"] and (rule.basis == "close" or rule.clock or kept.get("left"))
        ):
            return
        if rule.basis == "close" and reading["day"] <= (
            (self.store.cache_get(self._flat_key(aid, step)) or {}).get("day") or ""
        ):
            return  # they held nothing when this session closed: a purchase since is not judged by it
        key = (aid, step)
        self._met.setdefault(key, (advisory, point, rule, reading, now))
        self._ask(key, now)

    def cycle(self, now: datetime) -> None:
        """Take up again the questions the account held up."""
        for key in list(self._met):
            self._ask(key, now)

    def _open(self, advisory: dict, point: dict, rule: market_checks.Rule) -> bool:
        """Whether the plan in force still waits for this price, and nobody has dealt with it."""
        current = self.reviews.planner._current(advisory["symbol"])
        if not (current and current[0]["id"] == advisory["id"] and self.reviews._current(advisory, point)):
            return False
        aid, step = advisory["id"], point["id"]
        states, sent = self.store.plan_states(aid), self.reviews.visible(advisory)
        state = states.get(step) or {}
        return (
            state.get("status", "waiting") == "waiting"
            and step not in sent
            and self.reviews._available(advisory, point, state, observed=True)
            and rule.valid(current[1], states, sent)
        )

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

    def _ask(self, key: tuple[int, str], now: datetime) -> None:
        advisory, point, rule, reading, since = self._met[key]
        if not self._open(advisory, point, rule):
            del self._met[key]
            return
        holding, book = self._holding(advisory, since, now)
        if holding is None and rule.requires == "held":
            return
        del self._met[key]
        aid, step = key
        if rule.requires == "held" and holding == "flat":
            if rule.basis == "close":
                self.store.cache_put(self._flat_key(aid, step), {"day": reading["day"]})
            return
        symbol, planner = advisory["symbol"], self.reviews.planner
        self.store.mark_step(
            aid,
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
        if len(then) > CONSEQUENCE:
            then = then[: CONSEQUENCE - 1] + "…"
        return wording.say("· {outcome}：{then}", outcome=plan.outcome_named(outcome), then=then)

    def _account(self, symbol: str, holding: str | None, book: dict | None) -> list[str]:
        """What the reader has to do with, as the account was last read."""
        if holding == "unknown":
            return [wording.say("暂时读不到持仓。没有持股的话，不用处理。")]
        if not book:
            return []
        if book["held"] <= 0:
            return [wording.say("账户当前没有持股。")]
        said = [
            wording.say(
                "持有 {held} 股，可卖 {sellable} 股",
                held=f"{book['held']:g}",
                sellable=f"{book['sellable']:g}",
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
        """What the page says of a question that waits and cannot be asked yet."""
        rule = self.rule(advisory, point)
        if not rule or rule.requires != "held":
            return None
        state = self.store.plan_states(advisory["id"]).get(point["id"]) or {}
        if state.get("status", "waiting") != "waiting" or not self.reviews.planner._flat(advisory):
            return None
        return {
            "at": self.app.research.account_as_of or iso(utcnow()),
            "detail": wording.say("当前没有持股，买入后开始核对。"),
        }

    def reopened(self, advisory: dict, point: dict, state: dict) -> dict:
        """The step once the reader takes an answer back: the question they were asked is open again.
        One they answered before its price came has the price watched."""
        rule, asked = self.rule(advisory, point), (state.get("verdict") or {}).get("asked")
        if rule and asked:
            question = {"due_at": iso(utcnow()), "verdict": self.question(rule, asked)}
            return {"status": "due", "told_at": iso(utcnow()), "settled_at": None} | question
        return _WATCHED | {"verdict": None}

    def keep(self, advisory: dict, point: dict, outcome: dict, state: dict, now: datetime) -> dict | None:
        """The step after an answer that has the price watched again. None where the answer settles
        the question: it moves the plan, has shares sold, or says that this is the end of it."""
        rule = self.rule(advisory, point)
        if not rule or not plan.comes_back(outcome) or sells(outcome):
            return None
        written, states = advisory["analysis"]["plan"], self.store.plan_states(advisory["id"])
        occurred = [ref for ref in plan.happened(written, states) if ref.partition(".")[0] != point["id"]]
        change = plan.moves(
            plan.table(written, occurred), plan.table(written, [*occurred, f"{point['id']}.{outcome['key']}"])
        )
        if change["adds"] or change["drops"]:
            return None
        asked = (state.get("verdict") or {}).get("asked") or {}
        label = plan.outcome_named(outcome)
        if rule.basis == "close":
            again = wording.say("之后的正式收盘价{line}时，会再次提醒你决定。", line=rule.line())
        elif rule.clock:
            again = wording.say(
                "之后的交易日 {time} ET 报价{line}时，会再次提醒你决定。", time=rule.clock, line=rule.line()
            )
        else:
            again = wording.say(
                "从下一个交易日起，价格离开后再次{line}时，会重新提醒你决定。", line=rule.line()
            )
        verdict = {
            "by": "指标",
            "from": "evidence",
            "answer": "",
            "reasoning": wording.say(
                "你在 {day} 选择了“{outcome}”。", day=market_day(now).isoformat(), outcome=label
            )
            + again,
            "rethink": False,
            "kept": {
                "outcome": outcome["key"],
                "label": outcome["label"],
                "day": max(asked.get("day") or "", rule.spoken_for(now).isoformat()),
                "at": iso(now),
                "again": again,
            },
        }
        return _WATCHED | {"verdict": verdict}

    def arrange(
        self, symbol: str, outcomes: list[dict], state: dict, quote: dict | None, sellable: float, puts: float
    ) -> None:
        """Say of each answer whether it has the reader sell, with the ticket for it while there are
        shares to sell and the plan has no step of its own for that sale. After an answer the ticket is
        offered until a sale has been sent since."""
        for outcome in outcomes:
            outcome["sells"] = sells(outcome)
            if (
                not outcome["sells"]
                or any(step["kind"] == "sell" for step in outcome["acts"])
                or (outcome["happened"] and self._sold(symbol, state["settled_at"]))
            ):
                continue
            if draft := self.draft(outcome, quote, sellable, puts):
                outcome["exit"] = draft

    def _sold(self, symbol: str, since: str | None) -> bool:
        """Whether a sale of the stock was sent from here after that. One turned down was not."""
        return any(
            row["created_at"] >= (since or "")
            and row["status"] not in ("rejected", "dismissed")
            and row["request"].get("side") == "sell"
            and "legs" not in row["request"]
            for row in self.store.order_history(symbol)
        )

    @staticmethod
    def draft(outcome: dict, quote: dict | None, sellable: float, puts: float) -> dict | None:
        """The sale an answer calls for, as a ticket for the reader to check and confirm themselves.
        Nothing is sent, and a quantity the plan does not give is left for them to fill in."""
        free = math.floor(max(sellable, 0.0))
        spared = 0
        if _UNPROTECTED.search(outcome.get("then") or "") or _UNPROTECTED.search(outcome["label"]):
            spared = min(free, math.floor(max(puts, 0.0)) * LOT)
            free -= spared
        if free < 1:
            return None
        pct = portion(outcome)
        shares = None if pct is None else min(max(math.floor(free * pct / 100), 1), free)
        price = finite((quote or {}).get("bid")) or finite((quote or {}).get("price"))
        basis = [
            wording.say(
                "你选了“{outcome}”。按当前可卖的 {free} 股计算。",
                outcome=plan.outcome_named(outcome),
                free=free,
            )
        ]
        if spared:
            basis.append(wording.say("看跌期权保护着的 {shares} 股不在这张单里。", shares=spared))
        basis.append(wording.say("限价取当前买一价，避免成交价滑出预期。"))
        return {
            "side": "sell",
            "type": "limit",
            "limit_price": cents(price) if price else None,
            "stop_price": None,
            "shares": shares,
            "take_profit": None,
            "stop_loss": None,
            "time_in_force": "day",
            "basis": basis,
            "warnings": [wording.say("计划没有写明卖出多少股，请自行填写。")] if shares is None else [],
        }
