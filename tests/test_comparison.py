"""Automatic choices need real evidence; only the reader can replace their own choices."""

import asyncio
from datetime import date

from test_service import engine as engine

from advisor import comparison
from advisor.llm import LLMError, Receipt
from advisor.pagereader import EXCERPT_CHARS, Page, Unreadable
from advisor.store import comparison_source

PUBLIC = "https://www.sec.gov/Archives/example"
FUND = "https://www.vaneck.com/example"


def evidence(symbol, url=PUBLIC, **more):
    return {"symbol": symbol, "url": url, "reason": "Similar lines of business", **more}


def peer(symbol, kind="direct"):
    return evidence(symbol, kind=kind)


async def test_comparison_page_receipts_require_a_successful_bounded_read(engine, monkeypatch):
    async def fetch(url):
        if url == FUND:
            raise Unreadable("unavailable")
        return Page(PUBLIC, "x" * (EXCERPT_CHARS + 100), False)

    monkeypatch.setattr(engine.pages, "fetch", fetch)
    async with engine.pages.session(excerpts=True) as door:
        failed, error = await engine.pages._asked(door, FUND, "What does this fund follow?")
        assert error and "unavailable" in failed and not door.pages_read
        answer, error = await engine.pages._asked(door, PUBLIC, "Which companies compete?")
        assert not error and answer.splitlines()[-1] == "x" * EXCERPT_CHARS
        assert door.pages_read == {PUBLIC} and door.tokens == 0


async def test_only_candidates_with_read_sources_and_recent_bars_are_kept(engine, monkeypatch):
    async def answer(shape, *, user, task):
        assert task == "comparison" and "NVDA" in user and "AI 公司只看芯片" in user
        peers = [peer(symbol) for symbol in ("NVDA-A", "AMD", "AMD.A", "AVGO", "MU", "TSM", "SOXX")]
        peers += [
            peer("QCOM") | {"url": "https://duodecimal.capital/"},
            peer("ASML") | {"url": "https://unread.com"},
        ]
        return shape(
            peers=peers, sector_etf=evidence("SMH", FUND), theme_etf=evidence("AIQ", FUND), shortfall=""
        ), Receipt("fake", (), 0, 0, pages_read=(PUBLIC, FUND, "https://duodecimal.capital/"))

    monkeypatch.setattr(comparison, "market_day", lambda: date(2026, 12, 6))
    monkeypatch.setattr(engine.llm, "answer", answer)

    async def bars(symbols):
        assert set(symbols) == {"SPY", "AMD", "AVGO", "MU", "TSM", "SMH", "AIQ"}
        return {
            symbol: [["2026-12-02"], ["2026-12-03" if symbol == "TSM" else "2026-12-04"]]
            for symbol in symbols
        }

    monkeypatch.setattr(engine.research, "reference_bars", bars)
    watch = {"symbol": "NVDA", "name": "NVIDIA", "comparison_hint": "AI 公司只看芯片"}
    fields = ["peers", "sector_etf", "theme_etf"]
    selected = await comparison.discover(watch, fields, engine.llm, engine.research)
    assert selected.chosen == {
        "peers": [peer(name) for name in ("AMD", "AVGO", "MU")],
        "sector_etf": [evidence("SMH", FUND)],
        "theme_etf": [evidence("AIQ", FUND)],
    }
    assert selected.short == {}


async def test_a_fund_is_not_searched_and_a_short_list_says_why(engine, monkeypatch):
    async def never(*_, **__):
        raise AssertionError("a fund needs no search")

    monkeypatch.setattr(engine.llm, "answer", never)
    fund = await comparison.discover(
        {"symbol": "IBIT", "name": "iShares Bitcoin Trust"},
        ["peers"],
        engine.llm,
        engine.research,
        {"fund": True},
    )
    assert fund.chosen == {} and fund.short == {"peers": {"outcome": "fund"}}

    async def answer(shape, *, user, task):
        return shape(
            peers=[peer("GOOGL", "theme"), peer("MSFT", "theme")],
            sector_etf=None,
            theme_etf=None,
            shortfall="Its direct competitors are private",
        ), Receipt("fake", (), 0, 0, pages_read=(PUBLIC,))

    async def bars(symbols):
        return {symbol: [["2026-12-03"], ["2026-12-04"]] for symbol in symbols}

    monkeypatch.setattr(comparison, "market_day", lambda: date(2026, 12, 6))
    monkeypatch.setattr(engine.llm, "answer", answer)
    monkeypatch.setattr(engine.research, "reference_bars", bars)
    found = await comparison.discover(
        {"symbol": "ANT", "name": "Anthropic"}, ["peers", "theme_etf"], engine.llm, engine.research
    )
    assert found.chosen == {"peers": [peer("GOOGL", "theme"), peer("MSFT", "theme")]}
    why = "Its direct competitors are private"
    assert found.short == {
        "peers": {"outcome": "partial", "note": why},
        "theme_etf": {"outcome": "insufficient", "note": why},
    }


async def test_a_partial_list_is_kept_and_looked_for_again_only_when_due(engine, monkeypatch):
    engine.store.add_watch("ANT", "Anthropic", None)
    engine.store.begin_comparison("ANT", ["peers"], "first", "2026-12-01T00:00:00Z")
    two = [peer("GOOGL", "theme"), peer("MSFT", "theme")]
    engine.store.finish_comparison(
        "ANT",
        "first",
        {"peers": two},
        outcome="insufficient",
        short={"peers": {"outcome": "partial", "note": "why"}},
    )
    saved = engine.store.watch("ANT")
    assert saved["peers"] == ["GOOGL", "MSFT"] and comparison_source(saved, "peers") == "agent"
    assert saved["comparison"]["peers"]["outcome"] == "partial"
    assert engine.store.begin_comparison("ANT", ["peers"], "early", "2026-12-01T00:00:00Z") == []
    assert engine.store.begin_comparison("ANT", ["peers"], "second", "2026-12-05T00:00:00Z") == ["peers"]
    assert engine.store.watch("ANT")["peers"] == ["GOOGL", "MSFT"]  # kept while the second look runs
    engine.store.finish_comparison("ANT", "second", {"peers": two[:1]}, outcome="insufficient")
    kept = engine.store.watch("ANT")
    assert kept["peers"] == ["GOOGL", "MSFT"] and kept["comparison"]["peers"]["at"] == "2026-12-05T00:00:00Z"
    engine.store.begin_comparison("ANT", ["peers"], "third", "2026-12-09T00:00:00Z")
    four = [*two, peer("META", "theme"), peer("AMZN", "theme")]
    engine.store.finish_comparison("ANT", "third", {"peers": four}, outcome="insufficient")
    full = engine.store.watch("ANT")
    assert full["peers"] == ["GOOGL", "MSFT", "META", "AMZN"] and "outcome" not in full["comparison"]["peers"]


async def test_background_completion_respects_manual_edits_and_only_retries_empty_fields(engine, monkeypatch):
    monkeypatch.setattr(engine, "_comparison_enabled", lambda: True)
    started, resume = asyncio.Event(), asyncio.Event()
    attempted = []

    async def discover(watch, fields, *_):
        attempted.append((watch["symbol"], fields))
        started.set()
        await resume.wait()
        return comparison.Discovery(
            chosen={
                "peers": [evidence(name) for name in ("AMD", "AVGO", "MU")],
                "sector_etf": [evidence("SMH", FUND)],
            },
            short={"theme_etf": {"outcome": "insufficient", "note": "no theme"}},
        )

    async def context(watch):
        return {}

    monkeypatch.setattr(comparison, "discover", discover)
    monkeypatch.setattr(engine, "_comparison_context", context)
    engine.store.add_watch("NVDA", "NVIDIA", None)
    finding = asyncio.create_task(engine._comparison_cycle())
    await started.wait()
    assert engine._comparisons_shown(engine.store.watch("NVDA"))["peers"]["running"]
    engine.store.update_watch("NVDA", {"peers": []})  # a deliberate empty list still wins
    resume.set()
    await finding
    saved = engine.store.watch("NVDA")
    assert saved["peers"] == [] and saved["sector_etf"] == "SMH"
    assert [comparison_source(saved, field) for field in ("peers", "sector_etf", "theme_etf")] == [
        "reader",
        "agent",
        "",
    ]
    assert engine._comparisons_shown(saved)["sector_etf"]["evidence"] == [evidence("SMH", FUND)]
    assert engine._comparisons_shown(saved)["theme_etf"] | {"at": ""} == {
        "at": "",
        "outcome": "insufficient",
        "note": "no theme",
        "by": "",
        "running": False,
    }

    await engine._comparison_cycle()
    assert len(attempted) == 1
    engine.store.update_watch("NVDA", {}, automatic=["peers"])
    await engine._comparison_cycle()
    assert attempted == [("NVDA", ["peers", "sector_etf", "theme_etf"]), ("NVDA", ["peers"])]
    assert engine.store.watch("NVDA")["peers"] == ["AMD", "AVGO", "MU"]


async def test_failed_lookup_is_not_retried_on_every_round_and_late_writes_cannot_recreate_a_row(
    engine, monkeypatch
):
    monkeypatch.setattr(engine, "_comparison_enabled", lambda: True)
    engine.store.add_watch("NVDA", "NVIDIA", None)
    attempts = []

    async def fail(watch, *_):
        attempts.append(watch["symbol"])
        raise LLMError("offline")

    async def context(watch):
        return {}

    monkeypatch.setattr(comparison, "discover", fail)
    monkeypatch.setattr(engine, "_comparison_context", context)
    await engine._comparison_cycle()
    await engine._comparison_cycle()
    assert attempts == ["NVDA"]
    assert engine.store.watch("NVDA")["comparison"]["peers"]["outcome"] == "unavailable"
    engine.store.begin_comparison("NVDA", ["peers"], "old-run", "2026-12-06T00:00:00Z")
    engine.store.remove_watch("NVDA")
    engine.store.add_watch("NVDA", "NVIDIA", None)
    assert not engine.store.finish_comparison("NVDA", "old-run", {"peers": [evidence("AMD")]}, outcome="")
    assert engine.store.watch("NVDA")["comparison"] == {}


async def test_agent_choices_do_not_supply_checkpoint_readings(engine, monkeypatch):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.begin_comparison("NVDA", ["peers", "sector_etf"], "run", "2026-12-06T00:00:00Z")
    engine.store.finish_comparison(
        "NVDA",
        "run",
        {
            "peers": [evidence(name) for name in ("AMD", "AVGO", "MU", "TSM")],
            "sector_etf": [evidence("SMH", FUND)],
        },
        outcome="",
    )
    reported = []

    async def around(watch):
        reported.append((watch["peers"], watch["sector_etf"]))
        return None

    monkeypatch.setattr(engine.research, "around", around)
    point = {"slower": True, "check": {"metric": "peers_above_ma50_pct", "op": "below", "value": 50}}
    result = await engine.planner._judge({"symbol": "NVDA"}, {}, point)
    assert reported == [([], "")]
    assert result["answer"] == "unclear"
