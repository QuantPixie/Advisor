"""Jev's own key, opt-in and probe are independent of chat and of the trading workflow."""

from unittest.mock import AsyncMock

import httpx
import pytest

from advisor.api import create_app
from advisor.config import Config
from advisor.jev import USES, Asked
from advisor.settings import Settings

ALL_ON = dict.fromkeys(USES, "on") | {
    "research": "shadow",
    "plan_basis": "off",
    "intraday": "off",
}  # reuse of research records only, until checked
# The provider in force and the other two providers' keys, as a fresh install has them.
BLANK = {"provider": "typesafe", "model": "", "openai_api_key": "", "liquid_api_key": ""}


@pytest.fixture(autouse=True)
def _no_provider_keys(monkeypatch):
    """A key in the shell running the tests must not become every test's default."""
    for variable in ("OPENAI_API_KEY", "LIQUID_API_KEY"):
        monkeypatch.delenv(variable, raising=False)


def test_jev_environment_and_dashboard_keep_the_key_private_and_opt_in_separate(monkeypatch, store):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-environment-token")
    settings = Settings(store)
    assert not settings["jev"]["enabled"]
    assert settings.public()["jev"]["api_key"] == "••••oken"
    settings.update({"jev": {"enabled": True, "api_key": settings.public()["jev"]["api_key"]}})
    assert store.load_settings()["jev"] == {"enabled": True}
    settings.update({"jev": {"enabled": False}})
    assert Settings(store)["jev"] == BLANK | {
        "api_key": "test-environment-token",
        "enabled": False,
        "uses": ALL_ON,
    }


@pytest.fixture
async def jev_client(tmp_path, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    config = Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True)
    app = create_app(config)
    engine = app.state.engine
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=config.public_url
        ) as client:
            yield engine, client
    finally:
        await engine.stop()


async def test_jev_key_can_be_tested_without_enabling_news_decisions(jev_client, monkeypatch):
    engine, client = jev_client
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(engine.jev, "probe", probe)

    async def save(**values):
        return await client.put("/api/settings", json={"jev": values})

    assert not (await client.post("/api/settings/test-jev")).json()["ok"]
    probe.assert_not_awaited()
    assert (await save(enabled=True)).status_code == 400
    assert (await save(enabled="true")).status_code == 400
    assert (await save(api_key={"secret": "must-never-be-echoed"})).status_code == 400
    assert (await save(base_url="https://elsewhere.example")).status_code == 400
    chosen = (await save(api_key="test-jev-secret-token")).json()
    assert chosen["jev"] == BLANK | {"enabled": False, "api_key": "••••oken", "uses": ALL_ON}
    assert "api_key" not in chosen["llm"]
    assert (await client.post("/api/settings/test-jev")).json()["ok"] is True
    probe.assert_awaited_once()
    assert not engine.jev.enabled

    assert (await save(enabled=True)).json()["jev"] == BLANK | {
        "enabled": True,
        "api_key": "••••oken",
        "uses": ALL_ON,
    }
    assert engine.jev.enabled
    assert (
        await client.post("/api/jev/judge", json={"question": "Shipped?", "material": "Shipped."})
    ).status_code in (404, 405)
    assert (
        await client.put("/api/settings", json={"llm": {"tasks": {"analysis": {"model": "example-model"}}}})
    ).status_code == 200
    assert engine.settings["jev"]["api_key"] == "test-jev-secret-token"
    assert (await save(api_key="")).status_code == 400  # no enabled route with a missing key
    assert (await save(enabled=False)).json()["jev"] == BLANK | {
        "enabled": False,
        "api_key": "••••oken",
        "uses": ALL_ON,
    }
    assert not engine.jev.enabled
    probe.return_value = False
    failed = await client.post("/api/settings/test-jev")
    assert failed.json()["ok"] is False and "test-jev-secret" not in failed.text


@pytest.mark.parametrize(
    "uses",
    [
        None,
        [],
        "on",
        {"unknown": "on"},
        {"plan_basis": "on"},
        {"screen": "yes"},
        {"screen": None},
        {"screen": True},
        {"screen": []},
        {"screen": {}},
        {"screen": "SHADOW"},
    ],
)
async def test_jev_use_settings_reject_malformed_modes_and_leave_settings_untouched(jev_client, uses):
    engine, client = jev_client
    response = await client.put("/api/settings", json={"jev": {"uses": uses}})
    assert response.status_code == 400
    assert engine.settings["jev"]["uses"] == ALL_ON


async def test_jev_use_settings_save_only_overrides_and_can_reset_one_mode(jev_client):
    engine, client = jev_client

    async def save(uses):
        response = await client.put("/api/settings", json={"jev": {"uses": uses}})
        assert response.status_code == 200
        return response.json()["jev"]["uses"]

    overrides = {"screen": "off", "same_story": "shadow"}
    assert await save(overrides | {"expedite": "on"}) == ALL_ON | overrides
    assert engine.store.load_settings()["jev"] == {"uses": overrides}
    assert Settings(engine.store)["jev"]["uses"] == ALL_ON | overrides
    assert await save({"screen": "on"}) == ALL_ON | {"same_story": "shadow"}
    assert engine.store.load_settings()["jev"] == {"uses": {"same_story": "shadow"}}


async def test_models_endpoint_reports_seven_days_of_counts_and_all_uses(jev_client, monkeypatch):
    engine, client = jev_client
    monkeypatch.setattr(engine.llm, "plan", AsyncMock(return_value=[]))
    monkeypatch.setattr(engine.llm, "counsel", AsyncMock(return_value={}))
    monkeypatch.setattr(engine.llm.opencodex, "status", AsyncMock(return_value={}))
    engine.jev.record("screen", "unavailable")

    response = await client.get("/api/models")
    assert response.status_code == 200
    disabled = response.json()["jev"]
    assert disabled["enabled"] is False and disabled["days"] == 7
    assert [row["use"] for row in disabled["uses"]] == list(USES)
    assert {row["mode"] for row in disabled["uses"]} == {"off"}

    engine.settings.update({"jev": {"enabled": True, "api_key": "test-only", "uses": {"screen": "shadow"}}})
    engine.jev.record("screen", "shadow", asked=Asked({}, 400))
    engine.jev.record("screen", "passed", asked=Asked({}, 500))

    active = (await client.get("/api/models")).json()["jev"]
    assert active["enabled"] is True and active["days"] == 7
    screen, same_story, *_ = active["uses"]
    drawn = ("kind", "stage", "task", "name", "does", "calibrated", "chosen", "recommended")
    assert {key: screen.pop(key) for key in drawn} == {
        "kind": "speed",
        "stage": "news",
        "task": "triage",
        "name": "噪音初筛",
        "does": "没有新事实、又不重要的新闻直接记为噪音，不再交给标准模型初筛",
        "calibrated": True,
        "chosen": "shadow",
        "recommended": "on",
    }
    assert {key: same_story.pop(key) for key in drawn}["kind"] == "speed"
    assert screen == {
        "use": "screen",
        "mode": "shadow",
        "label": "初筛前筛掉与公司无关的新闻",
        "total": 3,
        "applied": 0,
        "shadow": 1,
        "passed": 1,
        "unavailable": 1,
        "median_ms": 450,
        "latest": screen["latest"],
    }
    assert screen["latest"]
    assert same_story == {
        "use": "same_story",
        "mode": "on",
        "label": "认出重复报道，不再重复研判",
        "total": 0,
        "applied": 0,
        "shadow": 0,
        "passed": 0,
        "unavailable": 0,
        "median_ms": None,
        "latest": None,
    }


async def test_another_provider_needs_its_own_key_and_runs_only_what_it_was_calibrated_for(jev_client):
    engine, client = jev_client

    async def save(**values):
        return await client.put("/api/settings", json={"jev": values})

    assert (await save(provider="openai", enabled=True)).status_code == 400  # no OpenAI key yet
    assert (await save(provider="openai", model="d1.3-ultra")).status_code == 400
    assert (await save(provider="elsewhere")).status_code == 400
    chosen = (await save(provider="openai", openai_api_key="sk-test-openai-key", enabled=True)).json()["jev"]
    assert chosen["provider"] == "openai" and chosen["model"] == "" and chosen["openai_api_key"] == "••••-key"
    assert engine.jev.model_id == "openai/gpt-6-luna" and engine.jev.enabled
    assert engine.jev.chosen("screen") == "on" and engine.jev.mode("screen") == "shadow"
    assert engine.jev.mode("sentinel") == "on"  # a use that changes no work needs no calibration
    refused = await save(uses={"same_story": "on"})
    assert refused.status_code == 400 and "openai/gpt-6-luna" in refused.json()["detail"]
    assert (await save(uses={"same_story": "shadow"})).status_code == 200
    assert (
        await save(provider="liquid", liquid_api_key="liquid-test-key", model="d1.3-ultra")
    ).status_code == 200
    assert engine.jev.model_id == "liquid/d1.3-ultra"
    assert engine.jev.mode("screen") == "on" and engine.jev.mode("expedite") == "shadow"
    assert (await save(model="d1.2")).status_code == 200 and engine.jev.mode("screen") == "shadow"


async def test_each_provider_is_tested_with_its_own_key_and_testing_chooses_nothing(jev_client, monkeypatch):
    engine, client = jev_client
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(engine.jev, "probe", probe)
    missing = (await client.post("/api/settings/test-jev", json={"provider": "liquid"})).json()
    assert missing["ok"] is False and "Liquid" in missing["detail"]
    probe.assert_not_awaited()
    assert (
        await client.put("/api/settings", json={"jev": {"liquid_api_key": "liquid-test-key"}})
    ).status_code == 200
    done = (await client.post("/api/settings/test-jev", json={"provider": "liquid", "model": "d1.2"})).json()
    assert done["ok"] is True and "d1.2" in done["detail"]
    probe.assert_awaited_once_with("liquid", "d1.2", None)
    assert engine.jev.provider == "typesafe" and not engine.jev.enabled
    trial = await client.post(
        "/api/settings/test-jev", json={"provider": "openai", "api_key": "sk-trial-only"}
    )
    assert trial.json()["ok"] is True and "sk-trial-only" not in trial.text
    probe.assert_awaited_with("openai", "gpt-6-luna", "sk-trial-only")
    assert engine.settings["jev"]["openai_api_key"] == ""  # a key tried once is not kept
    bad = await client.post("/api/settings/test-jev", json={"provider": "openai", "api_key": "has space"})
    assert bad.json()["ok"] is False
