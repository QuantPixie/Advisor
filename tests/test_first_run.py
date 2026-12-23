"""What the first-visit guide asks the server: is a model there to use, and the first plans, once each."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from advisor.api import create_app
from advisor.config import Config

MODEL = {"id": "example-model"}


def dashboard(tmp_path, *, samples: bool = False) -> tuple[Any, TestClient]:
    config = Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=samples, sample_answers=samples)
    app = create_app(config)
    return app.state.engine, TestClient(app)


def test_reading_the_setup_touches_nothing_and_looking_is_asked_for(tmp_path, monkeypatch):
    engine, client = dashboard(tmp_path)
    proxy = engine.llm.opencodex
    found = {"ready": True, "models": [MODEL], "detail": ""}
    looks: list[bool] = []

    async def status() -> dict[str, Any]:
        looks.append(proxy._catalog is None)
        return dict(found)

    monkeypatch.setattr(proxy, "status", status)
    kept = proxy._catalog = (0.0, [])
    for path in ("/api/setup", "/api/setup?fresh=true"):
        assert client.get(path).json() == {"verified": False, "proxy": None}
    assert looks == [] and proxy._catalog is kept  # nothing asked, started or forgotten
    said = client.post("/api/setup/look").json()
    assert said["proxy"]["ready"] and [row["id"] for row in said["proxy"]["models"]] == ["example-model"]
    assert looks == [True]  # a fresh look forgets what was read before the reader signed in
    assert client.get("/api/setup").json() == said and looks == [True]
    assert engine.llm.status()["calls"] == 0
    assert not engine.settings["trading"]["enabled"]
    # Another way to the proxy: what was seen of the old one says nothing of it.
    proxy.configure({"mode": "standalone", "port": 0})
    assert client.get("/api/setup").json()["proxy"] is None


def test_the_first_plan_is_asked_for_once_for_each_stock(tmp_path, monkeypatch):
    """Rule: a page opened again never gets round the wait before a failed analysis is tried again."""
    engine, client = dashboard(tmp_path)
    for symbol in ("KO", "NVDA"):
        engine.store.add_watch(symbol, symbol, None)
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(
        engine, "request_analysis", lambda symbol, *, trigger, **_: asked.append((symbol, trigger))
    )
    monkeypatch.setattr(type(engine.llm), "ready", property(lambda _: False))
    assert client.post("/api/setup/first-plan").status_code == 409 and asked == []
    monkeypatch.setattr(type(engine.llm), "ready", property(lambda _: True))
    engine._onboarding.add("NVDA")  # under way already: it is not asked for beside that
    assert client.post("/api/setup/first-plan").json() == {"asked": ["KO"]}
    engine._onboarding.clear()
    engine._queue["KO"] = engine._new_job("initial", "", 0.0)
    engine._owe("KO", engine._queue.pop("KO"), "no answer")
    assert engine.job_state("KO") is None  # it failed and waits to be tried again
    assert client.post("/api/setup/first-plan").json() == {"asked": ["NVDA"]}
    for _ in range(3):
        assert client.post("/api/setup/first-plan").json() == {"asked": []}
    # Nobody clicked: it is the analysis a stock gets on being added, under the day's ceiling and the budget.
    assert asked == [("KO", "initial"), ("NVDA", "initial")]
    # The reader's own click goes the way it always went; so does a restart, which asks for nothing anew.
    assert client.post("/api/stocks/KO/analyze").status_code == 200
    assert asked[-1] == ("KO", "manual") and len(asked) == 3
    engine.store.close()
    again, client = dashboard(tmp_path)
    monkeypatch.setattr(again, "request_analysis", lambda *_, **__: asked.append(("again", "")))
    assert client.post("/api/setup/first-plan").json() == {"asked": []} and len(asked) == 3
    # Taken off the list and added again, a stock is new.
    again.remove_symbol("KO")
    again.store.add_watch("KO", "KO", None)
    assert client.post("/api/setup/first-plan").json() == {"asked": ["KO"]}


def test_a_first_plan_that_failed_before_is_tried_now_once_and_keeps_its_count(tmp_path, monkeypatch):
    """Rule: the guide spares a stock one wait, never the ceiling, and never a second time."""
    engine, client = dashboard(tmp_path)
    engine.store.add_watch("KO", "KO", None)
    monkeypatch.setattr(type(engine.llm), "ready", property(lambda _: True))
    monkeypatch.setattr(engine, "_spawn", lambda work: work.close())  # telling the reader is not in question
    engine._running["KO"] = job = engine._new_job("initial", "", 0.0) | {"reserved": True}
    engine._owe("KO", engine._running.pop("KO"), "nobody signed in")
    assert engine._lined_up() == []
    assert client.post("/api/setup/first-plan").json() == {"asked": ["KO"]}
    assert engine._queue["KO"] is job and engine._lined_up() == ["KO"] and engine.job_state("KO") == "queued"
    assert (job["trigger"], job["uncapped"], job["failures"]) == ("initial", False, 1)
    # Its own place in the day's allowance is not counted against it when it asks for one again.
    engine.settings.update({"analysis": {"daily_deep_limit": 1}})
    engine._running["KO"] = engine._queue.pop("KO")
    assert engine._deep_budget_left()
    # Failing again, it waits longer than the first time, whoever opens the page.
    engine._owe("KO", engine._running.pop("KO"), "nobody signed in")
    waits = engine.settings["tuning"]["retry_second_minutes"] * 60
    assert job["failures"] == 2 and job["due"] - job["tried_at"] == pytest.approx(waits)
    assert client.post("/api/setup/first-plan").json() == {"asked": []} and engine._lined_up() == []


def test_a_first_plan_the_budget_holds_back_is_left_to_it_and_not_counted(tmp_path, monkeypatch):
    engine, client = dashboard(tmp_path)
    engine.store.add_watch("KO", "KO", None)
    monkeypatch.setattr(type(engine.llm), "ready", property(lambda _: True))
    engine.settings.update({"alerts": {"pause_routine": True, "daily_model_budget_usd": 1}})
    budget = {"reached": True, "until": "2026-12-24T05:00:00Z"}
    monkeypatch.setattr(engine, "model_budget", lambda: budget)
    engine.request_analysis("KO", trigger="initial", delay=0)
    held = engine._queue["KO"]
    assert engine.job_state("KO") is None and engine._lined_up() == []
    assert client.post("/api/setup/first-plan").json() == {"asked": []}
    assert engine._queue["KO"] is held and held["trigger"] == "initial" and engine._lined_up() == []
    budget["reached"] = False  # the next day, or a larger budget: it goes ahead without being asked for
    assert engine._lined_up() == ["KO"]
    # The guide's one request is still to be made, should this one come to nothing.
    engine._owe("KO", engine._queue.pop("KO"), "no answer")
    assert client.post("/api/setup/first-plan").json() == {"asked": ["KO"]}


def test_the_demo_looks_for_no_proxy(tmp_path, monkeypatch):
    engine, client = dashboard(tmp_path, samples=True)

    async def status() -> dict[str, Any]:
        raise AssertionError("the demo needs no proxy")

    monkeypatch.setattr(engine.llm, "proxy_status", status)
    nothing = {"verified": False, "proxy": None}
    assert client.get("/api/setup").json() == client.post("/api/setup/look").json() == nothing


def test_the_guide_asks_for_the_password_like_any_other_page(tmp_path):
    app = create_app(Config("127.0.0.1", 0, tmp_path, "a-password", "http://advisor.test", demo=False))
    client = TestClient(app)
    assert client.get("/api/setup").status_code == 401
    assert client.post("/api/setup/look").status_code == 401
    assert client.post("/api/setup/first-plan").status_code == 401
