"""Shared fixtures. No test touches the network or a real model."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from advisor import codexrun, prompts, wording
from advisor.llm import Receipt, ReusedResearch
from advisor.schemas import Analysis, Consolidation, TriageBatch, TriageVerdict
from advisor.settings import ENV_OVERRIDES
from advisor.sources.demo import DemoMarket
from advisor.sources.sec import Sec
from advisor.store import Store
from advisor.util import iso, market_day, utcnow


@pytest.fixture(autouse=True)
def no_exported_credentials(monkeypatch) -> None:
    """Settings read the environment; a developer's own keys must never reach a test."""
    for variable in ENV_OVERRIDES.values():
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture(autouse=True)
def chinese_unless_chosen() -> Iterator[None]:
    """One language is in force for the whole process; a test that chose another leaves none behind."""
    yield
    wording.use(wording.SOURCE)


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch) -> None:
    """A Codex run reaches whatever opencodex listens on the port: a test that asks for one fails at once.

    A test of the Codex path replaces ``codexrun.turn`` with a fake of its own; one written for the
    Claude Code path says ``harness="claude"``.
    """

    async def refuse(**_: Any) -> Any:
        raise AssertionError("a test started a real Codex run")

    monkeypatch.setattr(codexrun, "turn", refuse)


@pytest.fixture
def fund_filings() -> None:
    """Asked for by a test that brings the SEC's fund list and portfolio reports with it."""


@pytest.fixture(autouse=True)
def no_fund_filings(monkeypatch, request) -> None:
    """Whether a ticker is a fund is the SEC's list to say, and no test may fetch it: one that does not
    bring the filings with it (``fund_filings``) finds no fund and no portfolio report."""
    if "fund_filings" in request.fixturenames:
        return

    async def nothing(*_: Any) -> None:
        return None

    monkeypatch.setattr(Sec, "fund_lookup", nothing)
    monkeypatch.setattr(Sec, "fund_report", nothing)


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "test.sqlite3")


@pytest.fixture
def demo_bars() -> dict[str, list[list[Any]]]:
    start = market_day() - timedelta(days=1900)
    return asyncio.run(DemoMarket().daily_bars(["NVDA", "SPY"], start))


def article(uid: str, title: str, **overrides: Any) -> dict[str, Any]:
    """A normalized news article as a source adapter would return it."""
    return {
        "uid": uid,
        "source": "google_news",
        "publisher": "Reuters",
        "title": title,
        "summary": "",
        "url": f"https://example.com/{uid}",
        "published_at": iso(utcnow() - timedelta(hours=1)),
        "symbols": ["NVDA"],
        **overrides,
    }


def answered(store: Store, news_id: int, *symbols: str) -> dict[str, Any]:
    """The article on file, which each of its stocks, or only those named, has been through: an analysis read
    it, or it left the plan alone for the reason on file, by the status it was given."""
    row = store.news(news_id)
    for symbol in symbols or row["symbols"]:
        if row["status"] == "analyzed":
            store.findings_read(symbol, [news_id])
        elif row["status"] == "weighed":
            store.await_answers(symbol, [news_id])
            store.settle_finding(symbol, [news_id], "none", row["plan_note"])
    return row


def analysis(**overrides: Any) -> Analysis:
    """A plausible model answer; tests override the fields they care about."""
    fields: dict[str, Any] = {
        "headline": "逢低分批买入",
        "stance": "buy",
        "conviction": 70,
        "importance": 60,
        "horizon": "months",
        "summary": "摘要",
        "change_from_previous": "首次分析",
        "event": {"what": "财报超预期", "new_information": True, "priced_in": "partly"},
        "short_term": {"bias": "up", "range_pct": 5.0, "window_days": 5, "reasoning": "依据"},
        "outlook": {
            "beat_pct": 57,
            "expected_pp": 1,
            "low_pp": -4,
            "high_pp": 6,
            "stock_low_pct": -5,
            "stock_high_pct": 7,
            "discounted": "现价已反映盈利增长，尚未反映提价。",
            "countercase": "销量下滑可能抵消提价的收益。",
            "falsifier": "核对公司月报，若销量同比下降超过一成则失效。",
            "review_sessions": 2,
            "review_below": None,
            "review_above": None,
            "shock": None,
        },
        "scenarios": [
            {
                "name": name,
                "probability": share,
                "price_low": low,
                "price_high": high,
                "horizon_days": 60,
                "narrative": "路径",
                "trigger": "信号",
            }
            for name, share, low, high in (
                ("乐观", 30, 120, 140),
                ("基准", 50, 105, 120),
                ("悲观", 30, 85, 105),
            )
        ],
        "long_term": {
            "potential": 75,
            "thesis": "逻辑",
            "drivers": ["需求"],
            "risks": ["竞争"],
            "valuation_view": "合理",
        },
        "manipulation": {"risk": 20, "verdict": "可信", "red_flags": [], "confirm_by": "等财报"},
        "if_wrong": {
            "holdable": "yes",
            "reasoning": "现金充裕",
            "worst_case": "回撤三成",
            "exit_condition": "逻辑破坏",
        },
        "action": {
            "holders": "继续持有",
            "non_holders": "分批买入",
            "entry_low": 100.0,
            "entry_high": 110.0,
            "invalidation_price": 90.0,
        },
        "plan": {
            "summary": "分批买入，跌破失效位离场",
            "change": "首版计划",
            "entries": [],
            "exits": [],
            "options": {"protection": "none", "expiry": "", "sell_calls": False, "sell_puts": False}
            | {"buy_calls": False, "why": "正股够用"},
            "events": [],
        },
        "watch": ["下季指引"],
        "caveats": "无",
        "research": [{"claim": "公司已发布正式公告", "source": "公司公告", "url": "https://example.com/pr"}],
        "background_brief": "设计并销售 AI 芯片，数据中心业务占收入大头。",
        "background_notes": [{"date": "2026-11-17", "kind": "event", "text": "三季度营收创新高并上调指引"}],
    }
    fields.update(overrides)
    return Analysis.model_validate(fields)


class FakeLLM:
    """Stands in for ``advisor.llm.LLM``: rates every headline material and returns a fixed analysis."""

    ready = True
    can_research = True
    samples = False  # it stands for a real model, never for the demo's built-in answers

    def __init__(self) -> None:
        self.calls: list[str] = []  # the task of each call, with "+web" when it was allowed to search
        self.prompts: list[str] = []  # what the model was shown, newest last
        self.reply = analysis()
        self.consolidation = Consolidation(brief="", notes=[])
        self.advice: tuple[dict[str, str], ...] = ()  # advisors the next answers pretend to have consulted
        self.memo = ""  # the research a separate run handed the next answers, when it pretends one did
        self.page_checks: tuple[
            dict[str, str], ...
        ] = ()  # what that run found of its quotations on their pages
        # What it says to a checkpoint's question, and to the reader in a discussion.
        self.verdict = {
            "checks": [{"key": "a", "holds": "yes"}],
            "answer": "a",
            "reasoning": "财报后股价站稳在买入区间上方。",
            "rethink": False,
        }
        self.remark = {"text": "这段话的意思是……", "changes_view": "no", "reanalyse": False, "remember": ""}
        # What it makes of fresh news when there is a plan to weigh it against.
        self.bearing = {"effect": "rethink", "event": "", "outcome": "", "reason": "消息带来了新的事实。"}
        # What a quick read of one stock says to a reader who acts in person.
        self.shortlist = None
        self.brief = {
            "points": [{"text": "财报超预期，股价高开。", "bears_on": "nowhere"}],
            "now": "还没到任何价位，等待。",
        }

    def configure(self, config: dict[str, Any]) -> None: ...

    def instruct(self, custom: dict[str, Any]) -> None: ...

    async def close(self) -> None: ...

    def record(self, task: str, **used: Any) -> None: ...

    def status(self) -> dict[str, Any]:
        return {"backend": "fake", "calls": len(self.calls), "last_error": "", "verified": True}

    async def plan(self) -> list[dict[str, Any]]:
        return []

    async def structured(self, schema_model: type, *, user: str, task: str) -> Any:
        return (await self.answer(schema_model, user=user, task=task, research=False))[0]

    async def answer(
        self,
        schema_model: type,
        *,
        user: str,
        task: str,
        research: bool | None = None,
        tools: Any = None,
        draft_check: Any = None,
        reused_research: ReusedResearch | None = None,
        refresh_material: Any = None,
    ) -> Any:
        if refresh_material is not None:
            user = await refresh_material() or user
        if reused_research is not None:
            research = False
            user += prompts.memo_note("reused", reused_research.memo, hours=reused_research.hours)
        self.calls.append(f"{task}+web" if research else task)
        self.prompts.append(user)
        searches = ("nvidia guidance official release",) if research else ()
        receipt = Receipt(
            "fake:model",
            searches,
            1.5,
            1200,
            "fake-researcher" if research else "",
            self.advice,
            reused_research.memo if reused_research else self.memo,
            iso(utcnow()) if research and self.memo else "",
            page_checks=() if reused_research else self.page_checks,
            draft_verified=draft_check is not None,  # this fake supplies already accepted downstream fixtures
        )
        if schema_model.__name__ == "Shortlist":
            rows = json.loads(user)["candidates"]
            return schema_model.model_validate(
                self.shortlist
                or {
                    "picks": [
                        {
                            "symbol": row["symbol"],
                            "additional_shares": min(7, row["max_add"]),
                            "reason": "Check the stop before adding.",
                        }
                        for row in rows[:3]
                    ]
                }
            ), receipt
        if schema_model is Consolidation:
            return self.consolidation, receipt
        if schema_model.__name__ in ("Verdict", "Reply", "Bearing", "Brief"):
            canned = {
                "Verdict": self.verdict,
                "Reply": self.remark,
                "Bearing": self.bearing,
                "Brief": self.brief,
            }
            if isinstance(said := canned[schema_model.__name__], Exception):
                raise said  # the model channel fails this kind of call
            return schema_model.model_validate(said), receipt
        if schema_model is TriageBatch:
            count = user.count('"id":')
            batch = TriageBatch(
                items=[
                    TriageVerdict(
                        id=number,
                        relevant=True,
                        importance=80,
                        sentiment=40,
                        event_type="earnings",
                        novelty="new",
                        promotional=False,
                        summary_zh="业绩超预期",
                    )
                    for number in range(1, count + 1)
                ]
            )
            return batch, receipt
        return self.reply, receipt
