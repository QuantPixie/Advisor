"""Fixed answers for the demo, so that looking around spends nothing (``ADVISOR_DEMO=1``).

The demo asks no model unless ``ADVISOR_DEMO_MODELS=1`` says it may. This stands where the model
channel does and answers five kinds of question: the triage of news, a full analysis, a discussion,
the assistant and the quick brief. Every other task says that the demo has no model switched on.

What it writes goes the way a model's answer goes: the same schemas, the same review before an
advisory is kept, the same guardrails and the same sizing. Its prices are worked out from the
simulated quote in the material, and it refuses to write a plan on any other price, so an example
never stands beside a real one. None of it is counted as a model call.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import evidence, wording
from .util import finite, iso

if TYPE_CHECKING:
    from .llm import Job, Reply

NAME = "builtin"
MODEL = "sample"  # with NAME before it, how the pages know a sample from a model's answer
SOURCE = "demo"  # the source of the sample news
STOP, FIRST, ADD, TARGET = 0.9, 0.98, 1.04, 1.18  # the plan's lines, as shares of the simulated price

# Companies and funds the demo can add without the SEC's list, by the names on that list.
SYMBOLS: dict[str, str] = {
    "NVDA": "NVIDIA CORP",
    "AAPL": "Apple Inc.",
    "MSFT": "MICROSOFT CORP",
    "TSLA": "Tesla, Inc.",
    "AMZN": "AMAZON COM INC",
    "GOOGL": "Alphabet Inc.",
    "META": "Meta Platforms, Inc.",
    "AMD": "ADVANCED MICRO DEVICES INC",
    "JPM": "JPMORGAN CHASE & CO",
    "KO": "COCA COLA CO",
    "SPY": "SPDR S&P 500 ETF TRUST",
    "QQQ": "INVESCO QQQ TRUST",
}
FUNDS = frozenset({"SPY", "QQQ"})


def unavailable() -> str:
    return wording.say(
        "演示模式没有启用模型。想试真模型，请设置 ADVISOR_DEMO_MODELS=1 后重新启动，会用到你的订阅额度。"
    )


def search(text: str, limit: int = 8) -> list[dict[str, str]]:
    needle = text.strip().upper()
    found = [
        {"symbol": symbol, "name": name}
        for symbol, name in SYMBOLS.items()
        if needle and (symbol.startswith(needle) or needle in name.upper())
    ]
    return sorted(found, key=lambda row: row["symbol"] != needle)[:limit]


def news(symbol: str, now: datetime) -> list[dict[str, Any]]:
    """Two sample articles for a stock no news came in for. Neither says anything of the company."""
    rows = (
        (
            "report",
            3,
            wording.say("【示例新闻】{symbol} 的下一份季度财报还没有公布日期", symbol=symbol)
            if symbol not in FUNDS
            else wording.say("【示例新闻】下一次议息会议的结果还没有公布"),
            wording.say("这是演示用的示例新闻，内容是编的，只用来展示新闻怎样进入计划。"),
        ),
        (
            "market",
            20,
            wording.say("【示例新闻】美股主要指数当天变化不大"),
            wording.say("这是演示用的示例新闻，内容是编的，用来展示不重要的消息会被放到一边。"),
        ),
    )
    return [
        {
            "uid": f"{SOURCE}:{symbol}:{key}",
            "source": SOURCE,
            "publisher": wording.say("演示示例"),
            "title": title,
            "summary": summary,
            "url": "",
            "published_at": iso(now - timedelta(hours=hours)),
            "symbols": [symbol],
        }
        for key, hours, title, summary in rows
    ]


def _loads(user: str) -> Any:
    """The JSON a prompt carries after its one line of introduction."""
    start = min((at for mark in "[{" if (at := user.find(mark)) >= 0), default=-1)
    try:
        return json.JSONDecoder().raw_decode(user[start:])[0] if start >= 0 else {}
    except ValueError:
        return {}


# --- triage ----------------------------------------------------------------------------


def _triage(user: str) -> dict[str, Any]:
    """The sample news as the lesson it is; anything a real source brought is left unjudged and quiet."""
    items = []
    for row in _loads(user) or []:
        sample = row.get("publisher") == wording.say("演示示例")
        awaited = sample and row.get("summary") == wording.say(
            "这是演示用的示例新闻，内容是编的，只用来展示新闻怎样进入计划。"
        )
        items.append(
            {
                "id": row["id"],
                "relevant": awaited or not sample,
                "importance": 45 if awaited else 30 if not sample else 10,
                "sentiment": 0,
                "event_type": "earnings" if awaited else "other",
                "novelty": "new",
                "promotional": False,
                # The headline is shown where there is no summary: nothing here has read the article.
                "summary_zh": "",
            }
        )
    return {"items": items}


# --- the analysis, in its three parts ----------------------------------------------------


class _Case:
    """What the example is worked out from: the simulated price and what the reader holds."""

    def __init__(self, data: dict[str, Any]) -> None:
        from .llm import LLMUnavailable

        price = finite((data.get("market") or {}).get("price"))
        if data.get("price_data") != evidence.PRICE_DATA["simulated"] or not price:
            raise LLMUnavailable(
                wording.say(
                    "内置回答只配合模拟行情使用。要分析真实行情，请去掉 ADVISOR_DEMO 后重新启动，再连接模型。"
                )
            )
        self.data, self.price = data, price
        self.symbol = str(data.get("symbol") or "")
        position = data.get("reader_position")  # said in words where nothing is held
        self.held = isinstance(position, dict) and (finite(position.get("shares")) or 0) > 0
        self.fund = self.symbol in FUNDS
        self.brief = str((data.get("background") or {}).get("brief") or "")
        self.again = bool(data.get("previous_plan"))

    def at(self, share: float) -> float:
        return round(self.price * share, 2)

    @property
    def report(self) -> str:
        return wording.say("下一次议息会议") if self.fund else wording.say("下一份季度财报")


def _judgment(case: _Case) -> dict[str, Any]:
    stop, low, high = case.at(STOP), case.at(FIRST - 0.01), case.at(FIRST)
    now = (
        wording.say("继续持有，跌到 {stop} 全部卖出。", stop=f"{stop:.2f}")
        if case.held
        else wording.say("先买一部分，剩下的等消息出来再定。")
    )
    return {
        "research": [],
        "headline": wording.say("示例：先守住止损，等消息再加减")
        if case.held
        else wording.say("示例：先买一部分，等消息再加减"),
        "stance": "hold" if case.held else "accumulate",
        "conviction": 55,
        "importance": 50,
        "horizon": "weeks",
        "summary": wording.say(
            "这是演示用的内置示例，没有模型参与，价位按模拟行情算出。"
            "它展示一份计划的写法：先定好止损，再写清{event}的三种结果各怎么做。请勿据此投资。",
            event=case.report,
        ),
        "change_from_previous": wording.say("示例按最新的模拟价重算，做法不变") if case.again else "",
        "event": {
            "what": wording.say("演示中的例行分析，没有具体事件。"),
            "new_information": False,
            "priced_in": "unclear",
        },
        "short_term": {
            "bias": "sideways",
            "range_pct": 5.0,
            "window_days": 5,
            "reasoning": wording.say("示例数字，取模拟价上下 5%。"),
        },
        "scenarios": [
            {
                "name": name,
                "probability": probability,
                "price_low": case.at(bottom),
                "price_high": case.at(top),
                "horizon_days": 60,
                "narrative": wording.say("示例情景，价位按模拟价推算。"),
                "trigger": trigger,
            }
            for name, probability, bottom, top, trigger in (
                ("乐观", 30, 1.06, 1.2, wording.say("消息好于预期")),
                ("基准", 45, 0.95, 1.06, wording.say("消息和预期差不多")),
                ("悲观", 25, 0.84, 0.95, wording.say("消息差于预期")),
            )
        ],
        "manipulation": {
            "risk": 10,
            "verdict": wording.say("示例没有核对任何消息。"),
            "red_flags": [],
            "confirm_by": wording.say("真实使用时，这里会写怎样核实消息。"),
        },
        "if_wrong": {
            "holdable": "conditional",
            "reasoning": wording.say("示例没有分析公司基本面，只演示怎样提前写好退出办法。"),
            "worst_case": wording.say("示例按跌到止损价计算亏损，跳空时可能亏得更多。"),
            "exit_condition": wording.say("跌到 {stop} 全部卖出。", stop=f"{stop:.2f}"),
        },
        "action": {
            "holders": wording.say("继续持有，跌到 {stop} 全部卖出。", stop=f"{stop:.2f}"),
            "non_holders": now if not case.held else wording.say("等消息出来再决定是否买入。"),
            "entry_low": None if case.held else low,
            "entry_high": None if case.held else high,
            "invalidation_price": stop,
        },
    }


def _plan(case: _Case) -> dict[str, Any]:
    worse, same, better = "e1.a", "e1.b", "e1.c"
    entries = [
        {
            "price": case.at(ADD),
            "weight_pct": 30,
            "why": wording.say("示例价位，比模拟价高 4%，限住追高的幅度"),
            "after": [better],
            "until": [],
        }
    ]
    if not case.held:
        entries.insert(
            0,
            {
                "price": case.at(FIRST),
                "weight_pct": 100,
                "why": wording.say("示例价位，比模拟价低 2%"),
                "after": [],
                "until": [worse],
            },
        )
    outcomes = (
        (worse, wording.say("差于预期"), 25, 0.86, 0.95, wording.say("卖出三分之一")),
        (same, wording.say("符合预期"), 45, 0.96, 1.04, wording.say("按原计划继续")),
        (better, wording.say("好于预期"), 30, 1.02, 1.12, wording.say("加买一批")),
    )
    evidence_of = {
        worse: wording.say("公布的原文写明结果低于此前的指引或预期")
        if not case.fund
        else wording.say("声明原文写明上调利率"),
        same: wording.say("公布的原文写明结果和此前的指引或预期一致")
        if not case.fund
        else wording.say("声明原文写明利率不变"),
        better: wording.say("公布的原文写明结果高于此前的指引或预期")
        if not case.fund
        else wording.say("声明原文写明下调利率"),
    }
    return {
        "summary": wording.say("先定好止损，等{event}出来，再按结果卖出、不动或加买。", event=case.report),
        "change": wording.say("示例按最新的模拟价重算，做法不变") if case.again else "",
        "entries": entries,
        "exits": [
            {
                "kind": "stop",
                "price": case.at(STOP),
                "sell_pct": 100,
                "basis": "touch",
                "why": wording.say("示例止损，比模拟价低 10%"),
                "after": [],
                "until": [],
            },
            {
                "kind": "target",
                "price": case.at(TARGET),
                "sell_pct": 30,
                "basis": "touch",
                "why": wording.say("示例止盈，比模拟价高 18%"),
                "after": [],
                "until": [],
            },
            {
                "kind": "sell",
                "price": None,
                "sell_pct": 33,
                "basis": "touch",
                "why": wording.say("结果差于预期，先减一部分"),
                "after": [worse],
                "until": [],
            },
        ],
        "options": {
            "protection": "none",
            "expiry": "",
            "sell_calls": False,
            "sell_puts": False,
            "buy_calls": False,
            "stock_replacement": "",
            "replacement_basis": "new_tranche",
            "why": wording.say("这份示例不用期权，只展示买卖正股的计划。"),
        },
        "events": [
            {
                "source": None,
                "id": "e1",
                "at": None,
                "when": wording.say("公布后的第一个交易日开盘前"),
                "what": case.report,
                "question": wording.say("公布的结果和预期相比怎么样？"),
                "outcomes": [
                    {
                        "evidence": evidence_of[ref],
                        "key": ref[-1],
                        "label": label,
                        "probability": probability,
                        "price_low": case.at(bottom),
                        "price_high": case.at(top),
                        "then": then,
                    }
                    for ref, label, probability, bottom, top, then in outcomes
                ],
                "metric": "none",
                "op": "above",
                "value": 0,
                "after": [],
            }
        ],
    }


def _horizon(case: _Case) -> dict[str, Any]:
    return {
        "outlook": {
            "beat_pct": 50,
            "expected_pp": 0,
            "low_pp": -4,
            "high_pp": 4,
            "stock_low_pct": -5,
            "stock_high_pct": 5,
            "discounted": wording.say("示例假设现价已反映已知消息，放弃方向判断。"),
            "countercase": wording.say("若同行反弹而个股持续走弱，可能还有风险未被计入。"),
            "falsifier": wording.say("核对模拟行情，若收盘跌破示例区间下沿就重新检查。"),
            "review_sessions": 2,
            "review_below": case.at(0.95) or None,
            "review_above": case.at(1.05) or None,
            "shock": None,
        },
        "long_term": {
            "potential": 50,
            "thesis": wording.say("示例没有分析这家公司的长期价值，分数取中间值。"),
            "drivers": [wording.say("示例不作判断")],
            "risks": [wording.say("示例不作判断")],
            "valuation_view": wording.say("示例没有评价估值。"),
        },
        "watch": [case.report],
        "caveats": wording.say("内置示例没有读新闻，也没有查证，不能用来做投资决定。"),
        # Handed back as it was: an example has learned nothing worth remembering of a real company.
        "background_brief": case.brief,
        "background_notes": [],
    }


def _analysis(user: str, fields: set[str]) -> dict[str, Any]:
    if fields == {"edits", "rewrite"}:
        return {"edits": [], "rewrite": []}
    unpacked = evidence.unpack(user)
    case = _Case(unpacked[0] if unpacked else {})
    return _judgment(case) if "headline" in fields else _plan(case) if "entries" in fields else _horizon(case)


# --- talk and the quick brief ------------------------------------------------------------


def _discussion(user: str) -> dict[str, Any]:
    return {
        "text": wording.say(
            "这是内置的示例回答，没有模型读你的问题。\n\n"
            "这份示例计划先定好止损，再把下一件大事的三种结果写在前面：差于预期就卖出一部分，"
            "符合预期就不动，好于预期才加买。接上模型后，你可以在这里追问任何一句话，"
            "也可以说出不同的看法，让它重新掂量。"
        ),
        "changes_view": "no",
        "reanalyse": False,
        "remember": "",
        "hand_over": "",
    }


def _assistant(user: str) -> dict[str, Any]:
    dashboard = (_loads(user) or {}).get("dashboard") or {}
    watching = dashboard.get("watching") or []
    return {
        "text": wording.say("这是内置的示例回答，没有模型读你的问题。")
        + "\n\n"
        + (
            wording.say(
                "你现在关注 {symbols}。点开一只，能看到它的示例计划：止损在哪里，在等什么，每种结果怎么做。",
                symbols=wording.joined(watching[:6]),
            )
            if watching
            else wording.say("先在概览页加一只股票，几秒后就能看到它的示例计划。")
        )
        + "\n\n"
        + wording.say("接上模型后，助理会查账户、新闻和计划来回答你，要改的地方拟好等你确认。"),
        "follow_ups": [wording.say("计划里的止损怎么用？"), wording.say("三种结果分别怎么做？")],
    }


def _brief(user: str) -> dict[str, Any]:
    given = _loads(user) or {}
    events = given.get("events") or []
    points = [{"text": wording.say("这是内置的示例摘要，没有模型读过新闻。"), "bears_on": ""}]
    if events:
        points.append(
            {"text": wording.say("计划在等{event}。", event=events[0]["what"]), "bears_on": events[0]["id"]}
        )
    due = given.get("due_now") or []
    return {
        "points": points,
        "now": wording.say("计划里有 {count} 步到了时候，请先看看。", count=len(due))
        if due
        else wording.say("现在不用动，等价位或消息。"),
    }


ANSWERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "triage": _triage,
    "discussion": _discussion,
    "assistant": _assistant,
    "brief": _brief,
}
TASKS = frozenset({*ANSWERS, "analysis", "review", "draft_check"})


class SampleBackend:
    """The model channel of a demo that asks no model."""

    name = NAME
    can_research = False
    can_use_tools = True  # the assistant answers here too, without calling any of them

    async def assign(self, task: str) -> tuple[str, str]:
        return (MODEL, "") if task in TASKS else ("", "")

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        from .llm import LLMUnavailable, Reply

        fields = set(schema.get("properties", {}))
        # A study in the intraday lab is code to be run: there is no example of that to hand out.
        if job.task not in TASKS or (job.tools is not None and getattr(job.tools, "lab_only", False)):
            raise LLMUnavailable(unavailable())
        if job.task == "draft_check":
            answer: dict[str, Any] = {"issues": []}  # the rules still have their say (``_review_issues``)
        elif job.task in ("analysis", "review"):
            answer = _analysis(user, fields)
        else:
            answer = ANSWERS[job.task](user)
        return Reply(json.dumps(answer, ensure_ascii=False))
