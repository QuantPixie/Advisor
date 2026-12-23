"""The demo beside the real thing: a directory of its own, no credential of the deployment's, no order."""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_service as service
from fastapi.testclient import TestClient
from test_standing_recovery import target_order

from advisor.api import create_app
from advisor.config import Config
from advisor.settings import ENV_OVERRIDES, Settings
from advisor.sources import Http, SourceError
from advisor.store import Store
from advisor.trading import Desk, TradingRefused

engine = service.engine
session_open = service.session_open
WRITES = ("submit_order", "submit_option_order", "replace_order", "cancel_order")


@pytest.fixture
def deployed(tmp_path, monkeypatch) -> Path:
    """The environment of an installed service: its data directory, its backups, its broker's keys."""
    monkeypatch.setattr("advisor.config.load_dotenv", lambda *_: None)
    for name in ("ADVISOR_DEMO", "ADVISOR_DEMO_MODELS", "ADVISOR_PASSWORD", "ADVISOR_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ADVISOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADVISOR_BACKUP_DIR", str(tmp_path / "copies"))

    async def unplugged(self: Any, method: str, url: str, *, source: str, **_: Any) -> Any:
        raise SourceError(source, "offline", undelivered=True)

    monkeypatch.setattr(Http, "request", unplugged)
    return tmp_path


def until(ready: Any) -> Any:
    deadline = time.monotonic() + 30
    while not (value := ready()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return value


def test_the_demo_has_a_directory_of_its_own_and_the_real_service_never_reads_it(deployed, monkeypatch):
    real = Config.from_env()
    assert (real.data_dir, real.backup_dir) == (deployed, deployed / "copies")
    monkeypatch.setenv("ADVISOR_DEMO", "1")
    for models in ("0", "1"):
        monkeypatch.setenv("ADVISOR_DEMO_MODELS", models)
        demo = Config.from_env()
        assert (demo.data_dir, demo.backup_dir) == (deployed / "demo", None)


def test_the_demo_takes_no_credential_from_the_environment(tmp_path, monkeypatch):
    for name in ENV_OVERRIDES.values():
        monkeypatch.setenv(name, "alpaca" if name in ("BROKER", "MARKET_SOURCE") else "of-the-deployment")
    monkeypatch.setenv("SEC_USER_AGENT", "Reader reader@example.com")
    monkeypatch.setenv("ADVISOR_LANGUAGE", "en")
    app = create_app(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True))
    engine = app.state.engine
    assert "of-the-deployment" not in str(engine.settings._values)
    assert engine.settings["reader"]["language"] == "en"
    assert engine.settings["sources"]["sec_user_agent"] == "Reader reader@example.com"
    assert engine.research.account_mode == engine.research.data_mode == "simulated"
    engine.store.close()
    with closing(Store(tmp_path / "real.sqlite3")) as store:
        assert Settings(store)["broker"]["provider"] == "alpaca"


async def test_a_demo_leaves_the_real_database_and_its_standing_order_alone(
    engine, session_open, deployed, monkeypatch
):
    """Rule: a valid order confirmed in advance is the same to the last byte after a demo was run."""
    await target_order(engine)
    assert [row["status"] for row in engine.store.standing("NVDA")] == ["armed"]
    before = list(engine.store._conn.iterdump())

    def look_around() -> None:
        monkeypatch.setenv("ADVISOR_DEMO", "1")
        with TestClient(create_app()) as client:
            assert client.post("/api/watchlist", json={"symbol": "NVDA"}).status_code == 200
            shown = until(lambda: client.get("/api/overview").json()["advisories"])
            assert shown[0]["sample"]
            assert client.get("/api/news?include_noise=true").json()["items"]
            assert "演示模式不下单" in client.get("/api/overview").json()["trading"]["reason"]

    await asyncio.to_thread(look_around)
    assert list(engine.store._conn.iterdump()) == before

    monkeypatch.setenv("ADVISOR_DEMO", "0")
    real = create_app().state.engine
    assert real.store.latest_advisory("NVDA")["model"] != "builtin:sample"
    assert not real.store.query("SELECT 1 FROM news WHERE source = 'demo'")
    assert not real.store.query("SELECT 1 FROM advisories WHERE model = 'builtin:sample'")
    assert [row["status"] for row in real.store.standing("NVDA")] == ["armed"]
    await real.stop()


async def test_the_demo_desk_sends_nothing_even_for_an_order_already_on_file(
    engine, session_open, monkeypatch
):
    """Rule: with ``demo`` the desk refuses every write to a broker, whatever was signed or switched on."""
    broker, _, advisory_id = await target_order(engine)

    async def written(*_: Any, **__: Any) -> Any:
        raise AssertionError("the demo wrote to a broker")

    for name in WRITES:
        monkeypatch.setattr(broker, name, written, raising=False)
    desk = Desk(engine.store, engine.settings, engine.research, lambda: True, demo=True)
    state = desk.state()
    assert not (state["enabled"] or state["options"] or state["standing"] or state["night"])
    assert state["reason"] == state["options_reason"] == "演示模式不下单。"
    watch, before = engine.store.watch("NVDA"), list(engine.store._conn.iterdump())
    assert await desk.fire("NVDA", advisory_id, "t1", "due") is None
    said = await desk.on_verdict(1, "fast", {})
    assert not said["recorded"] and said["reason"] == "演示模式不下单。"
    assert await desk.arm_from_mandate() is None
    assert await desk.advance_intraday() is None
    assert await desk.advance_portfolio({"id": "x", "symbol": "NVDA", "account_id": "a"}) is None
    refused = {
        "prepare": (watch, service.BUY),
        "submit": (watch, "x"),
        "prepare_option": (watch, {}),
        "submit_option": (watch, "x"),
        "prepare_option_standing": (watch, {}),
        "prepare_change": (watch, "x", {}),
        "submit_change": (watch, "x"),
        "prepare_plan": (watch, []),
        "submit_plan": (watch, "x"),
        "prepare_standing": (watch, {}),
        "authorise": (watch, "x"),
        "prepare_standing_together": (watch, [], []),
        "authorise_together": (watch, "x"),
        "prepare_watch": (watch, {}),
        "authorise_watch": (watch, "x"),
        "prepare_correction": (watch, 1),
        "submit_correction": (watch, 1, "x"),
        "prepare_intraday": ("x", None),
        "authorise_intraday": ("x", "x"),
        "prepare_track": ("x", 0, None, True, 0, "s"),
        "authorise_track": ("x", 0, "x", "x", "s", lambda: True),
        "prepare_portfolio": ("x", "x", None, "s"),
        "authorise_portfolio": ("x", "x", "x", "s", lambda: True),
        "cancel": ("x",),
    }
    for name, given in refused.items():
        method = getattr(desk, name)
        wanted = [p for p in inspect.signature(method).parameters.values() if p.default is p.empty]
        placed = [p for p in wanted if p.kind is not p.KEYWORD_ONLY]
        named = {p.name: None for p in wanted if p.kind is p.KEYWORD_ONLY}
        with pytest.raises(TradingRefused, match="演示模式不下单") as stopped:
            result = method(*given[: len(placed)], *[None] * (len(placed) - len(given)), **named)
            if inspect.isawaitable(result):
                await result
        assert stopped.value.status == 403, name
    with pytest.raises(TradingRefused, match="演示模式不下单"), desk._writing():
        pass
    assert list(engine.store._conn.iterdump()) == before
    # What only reads still answers.
    assert (await desk.orders("NVDA"))["working"] == []
    assert desk.standing("NVDA")


@pytest.mark.parametrize("samples", [True, False])
def test_the_service_gives_its_desk_the_demo_rule_with_real_models_too(tmp_path, samples):
    config = Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True, sample_answers=samples)
    app = create_app(config)
    assert service.desk_of(app).state()["reason"] == "演示模式不下单。"
    app.state.engine.store.close()
