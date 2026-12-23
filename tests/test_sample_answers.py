"""The demo's built-in answers (``sample_answers.py``): no network, no key, no model, and no call counted."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from advisor import sample_answers, wording
from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.llm import TASKS, LLMUnavailable, OpencodexBackend
from advisor.opencodex import OpencodexError
from advisor.schemas import Consolidation
from advisor.sources import Http, SourceError
from advisor.sources.demo import HOLDINGS
from advisor.util import utcnow


@pytest.fixture(autouse=True)
def tried(monkeypatch) -> list[str]:
    """No network, and no program started: what tries is refused and remembered."""
    attempts: list[str] = []

    async def unplugged(self: Any, method: str, url: str, *, source: str, **_: Any) -> Any:
        raise SourceError(source, "offline", undelivered=True)

    async def no_program(*command: Any, **_: Any) -> Any:
        attempts.append(str(command[0]))
        raise OSError("no program may be started")

    async def no_request(self: Any, request: httpx.Request, **_: Any) -> Any:
        attempts.append(str(request.url))
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(Http, "request", unplugged)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_program)
    monkeypatch.setattr(httpx.AsyncClient, "send", no_request)
    return attempts


def config(path: Path, *, samples: bool = True) -> Config:
    return Config("127.0.0.1", 0, path, "", "http://advisor.test", demo=True, sample_answers=samples)


async def idle(engine: Engine) -> None:
    while engine._tasks:
        await asyncio.gather(*engine._tasks)


async def walked(engine: Engine, symbol: str) -> dict[str, Any]:
    """A stock from being added to its first advisory, by the steps the service's own loops take."""
    await engine.add_symbol(symbol)
    await idle(engine)
    await engine._analysis_cycle()
    await idle(engine)
    return engine.store.latest_advisory(symbol)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_offline_every_listed_stock_gets_a_three_way_plan_and_no_call_is_counted(tmp_path, language, tried):
    async def go() -> None:
        engine = Engine(config(tmp_path))
        engine.settings.update({"reader": {"language": language}})
        wording.use(language)
        await engine.research.refresh_portfolio()
        for symbol in sample_answers.SYMBOLS:
            advisory = await walked(engine, symbol)
            assert advisory, (symbol, [row["message"] for row in engine.store.activity(5)])
            assert advisory["model"] == "builtin:sample"
            assert advisory["context"]["data_mode"] == "simulated"
            plan, price = advisory["analysis"]["plan"], engine.research.quote(symbol)["price"]
            held = symbol in HOLDINGS
            # The prices are the simulated market's, and the plan went through the ordinary sizing.
            assert plan["stop"]["price"] < price < plan["targets"][0]["price"]
            assert len(plan["entries"]) == (0 if held else 1)
            (event,) = plan["checkpoints"]
            assert [outcome["key"] for outcome in event["outcomes"]] == ["a", "b", "c"]
            assert sum(outcome["probability"] for outcome in event["outcomes"]) == 100
            later = plan["later"]
            assert [step["after"] for step in later["sells"]] == [[f"{event['id']}.a"]]  # one sells
            assert [step["after"] for step in later["entries"]] == [[f"{event['id']}.c"]]  # one buys
        assert engine.store.scalar("SELECT count(*) FROM news WHERE source != 'demo'") == 0
        assert engine.store.scalar("SELECT count(*) FROM news WHERE status = 'new'") == 0
        brief = await engine.brief("NVDA")
        assert brief["points"] and brief["model"] == "builtin:sample"

        # A sample is not a model call, wherever calls are counted.
        assert engine.llm.status()["calls"] == 0 and engine.llm.last_task is None
        assert not engine.llm.status()["verified"]
        assert all(row["usage"] is None for row in await engine.llm.plan())
        assert engine.store.scalar("SELECT count(*) FROM model_calls") == 0
        assert tried == []  # no proxy, no model
        await engine.stop()

    asyncio.run(go())


def test_the_other_tasks_say_that_no_model_is_switched_on(tmp_path, tried):
    async def go() -> None:
        engine = Engine(config(tmp_path))
        engine.settings.update(
            {"jev": {"enabled": True, "key": "not-a-key", "uses": {"plan_basis": "shadow"}}}
        )
        for task in [name for name, row in TASKS.items() if row.lane and name not in sample_answers.TASKS]:
            with pytest.raises(LLMUnavailable, match="演示模式没有启用模型"):
                await engine.llm.structured(Consolidation, user="{}", task=task)
        with pytest.raises(OpencodexError, match="演示模式没有启用模型"):
            await engine.llm.opencodex.ensure()
        assert (await engine.llm.proxy_status())["ready"] is False
        assert await engine.jev.probe() is False
        assert engine.jev.mode("triage") == "off"
        assert tried == []
        await engine.stop()

    asyncio.run(go())


def test_a_sample_plan_is_never_written_on_a_real_price(tmp_path):
    """Rule: the built-in plan stands on simulated prices only."""
    for data in ({"price_data": "实时", "market": {"price": 100}}, {"price_data": "模拟数据，仅用于演示"}):
        with pytest.raises(LLMUnavailable, match="只配合模拟行情"):
            sample_answers._Case(data)


def test_real_models_are_a_separate_switch_and_only_the_demo_has_samples(monkeypatch, tmp_path):
    monkeypatch.setattr("advisor.config.load_dotenv", lambda *_: None)
    for demo, models, expected in (("0", "0", False), ("0", "1", False), ("1", "0", True), ("1", "1", False)):
        monkeypatch.setenv("ADVISOR_DEMO", demo)
        monkeypatch.setenv("ADVISOR_DEMO_MODELS", models)
        assert Config.from_env().sample_answers is expected
    engine = Engine(config(tmp_path, samples=False))
    assert isinstance(engine.llm._backends[0], OpencodexBackend)
    assert engine.llm.opencodex.closed is None and engine.jev.closed is False
    engine.store.close()


def test_sample_news_is_gone_once_real_models_answer(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        engine = client.app.state.engine
        engine.store.add_watch("KO", "Example", None)
        engine.newsroom.ingest_watched(sample_answers.news("KO", utcnow()))
        assert engine.store.has_news("KO")
    with TestClient(create_app(config(tmp_path, samples=False))) as client:
        assert not client.app.state.engine.store.has_news("KO")


def test_the_pages_answer_in_the_demo_and_say_the_answers_are_samples(tmp_path, tried):
    import time

    def until(ready: Any) -> Any:
        deadline = time.monotonic() + 30
        while not (value := ready()):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        return value

    with TestClient(create_app(config(tmp_path))) as client:
        assert client.get("/api/meta?compact=true").json()["sample_answers"] is True
        assert client.get("/api/symbols?q=coca").json()[0]["symbol"] == "KO"
        assert client.post("/api/watchlist", json={"symbol": "ko"}).status_code == 200
        until(lambda: client.get("/api/overview").json()["advisories"])
        overview = client.get("/api/overview").json()
        assert overview["sample_answers"] is True and overview["analysis_outage"] is None

        client.post("/api/stocks/KO/discussion", json={"kind": "ask", "text": "为什么？"})
        talk = until(
            lambda: [
                row
                for row in client.get("/api/stocks/KO/discussion").json()["messages"]
                if row["role"] != "reader" and row["status"] == "done"
            ]
        )
        assert "没有模型读你的问题" in talk[-1]["text"] and talk[-1]["model"] == "builtin:sample"
        asked = client.post("/api/assistant", json={"text": "现在该做什么？"})
        assert asked.status_code == 200, asked.text
        said = until(
            lambda: [
                row
                for row in client.get("/api/assistant").json()["messages"]
                if row["role"] != "reader" and row["status"] == "done"
            ]
        )
        assert "KO" in said[-1]["text"]
        assert client.post("/api/stocks/KO/brief").json()["points"]
        models = client.get("/api/models")
        assert models.status_code == 200 and models.json()["channel"]["calls"] == 0
        assert client.post("/api/settings/test-llm", json={}).json()["ok"] is False
        refused = client.post("/api/plan/suggestions")
        assert "演示模式没有启用模型" in refused.json()["detail"]
    assert tried == []
