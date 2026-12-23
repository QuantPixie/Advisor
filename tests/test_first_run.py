"""What the first-visit guide asks the server (``GET /api/setup``): is a model there to use."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from advisor.api import create_app
from advisor.config import Config

MODEL = {"id": "example-model"}


def dashboard(tmp_path, *, samples: bool = False) -> tuple[Any, TestClient]:
    config = Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=samples, sample_answers=samples)
    app = create_app(config)
    return app.state.engine, TestClient(app)


def test_the_guide_is_told_what_the_proxy_offers_without_asking_a_model(tmp_path, monkeypatch):
    engine, client = dashboard(tmp_path)
    looks: list[bool] = []

    async def status() -> dict[str, Any]:
        looks.append(engine.llm.opencodex._catalog is None)
        return {"ready": True, "models": [MODEL], "detail": ""}

    monkeypatch.setattr(engine.llm, "proxy_status", status)
    engine.llm.opencodex._catalog = (0.0, [])
    said = client.get("/api/setup").json()
    assert said == {"verified": False, "proxy": {"ready": True, "models": [MODEL], "detail": ""}}
    client.get("/api/setup?fresh=true")
    assert looks == [False, True]  # a fresh look forgets what was read before the reader signed in
    assert engine.llm.status()["calls"] == 0
    assert not engine.settings["trading"]["enabled"]


def test_the_demo_looks_for_no_proxy(tmp_path, monkeypatch):
    engine, client = dashboard(tmp_path, samples=True)

    async def status() -> dict[str, Any]:
        raise AssertionError("the demo needs no proxy")

    monkeypatch.setattr(engine.llm, "proxy_status", status)
    assert client.get("/api/setup?fresh=true").json() == {"verified": False, "proxy": None}


def test_the_guide_asks_for_the_password_like_any_other_page(tmp_path):
    app = create_app(Config("127.0.0.1", 0, tmp_path, "a-password", "http://advisor.test", demo=False))
    assert TestClient(app).get("/api/setup").status_code == 401
