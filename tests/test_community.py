"""The community receives no account data. A copy stays inert until the reader applies a preview."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from advisor import util
from advisor.api import create_app
from advisor.config import Config
from advisor.engine import Engine
from advisor.prompts import MAX_CHARS, SYSTEM

ROOT = "/api/community"
HISTORY = ROOT + "/portfolio?start=2026-10-01&end=2026-10-31"
BUNDLE = {
    "format": "quantpixie.community.v1",
    "prompts": {"analyst": "Check the sources.", "triage": "Keep each date."},
    "portfolio": None,
}
COPY = {"title": "Review", "bundle": BUNDLE}


@pytest.fixture
def config(tmp_path, monkeypatch):
    async def no_loops(engine):
        pass

    monkeypatch.setattr(Engine, "start", no_loops)
    return Config(
        host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=True
    )


def test_import_is_private_idempotent_and_separate_from_application_and_undo(config):
    with TestClient(create_app(config)) as client:
        engine = client.app.state.engine
        trading = deepcopy(engine.settings["trading"])
        original = SYSTEM["analyst"].text + "\nMy note"
        client.put("/api/prompts/analyst", json={"text": original})
        before = deepcopy(engine.settings["prompts"])
        item = client.post(ROOT + "/import", json=COPY).json()
        assert client.post(ROOT + "/import", json=COPY).json() == item
        assert client.get(ROOT + "/library").json() == {"items": [item], "can_undo": False}
        url = ROOT + "/library/" + item["id"]
        assert client.get(url).json() == item | {"bundle": BUNDLE}
        assert engine.settings["prompts"] == before
        assert client.post(url + "/apply", json={"before": {"gate": ""}}).status_code == 400
        preview = {"analyst": original, "triage": "outdated"}
        assert client.post(url + "/apply", json={"before": preview}).status_code == 409
        assert engine.settings["prompts"] == before
        assert client.post(url + "/apply", json={"before": {"analyst": original}}).json() == {
            "applied": ["analyst"],
            "can_undo": True,
        }
        assert engine.llm.wording("analyst") == BUNDLE["prompts"]["analyst"]
        assert engine.settings["prompts"]["triage"] == before["triage"]
        same = {"before": {"analyst": engine.llm.wording("analyst")}}
        assert client.post(url + "/apply", json=same).json() == {"applied": [], "can_undo": True}
        assert client.post(ROOT + "/undo", headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert engine.settings["trading"] == trading
        assert not engine.store.order_history() and not engine.store.standing("NVDA")

    with TestClient(create_app(config)) as client:
        engine = client.app.state.engine
        assert client.get(ROOT + "/library").json()["can_undo"]
        assert client.post(ROOT + "/undo").json() == {"applied": ["analyst"], "can_undo": False}
        assert engine.settings["prompts"] == before and engine.llm.wording("analyst") == original
        assert client.post(ROOT + "/undo").status_code == 409
        preview["triage"] = SYSTEM["triage"].text
        assert client.post(url + "/apply", json={"before": preview}).is_success
        client.put("/api/prompts/triage", json={"text": "Later edit"})
        assert not client.get(ROOT + "/library").json()["can_undo"]
        assert client.post(ROOT + "/undo").status_code == 409
        assert engine.llm.wording("triage") == "Later edit"
        assert engine.llm.wording("analyst") == BUNDLE["prompts"]["analyst"]
        assert engine.settings["trading"] == trading
        assert not engine.store.order_history() and not engine.store.standing("NVDA")


def test_library_preview_is_opt_in_bounded_and_excludes_text_and_holdings(config):
    with TestClient(create_app(config)) as client:
        url = ROOT + "/library"
        prompts = client.post(ROOT + "/import", json=COPY).json()
        points = [{"day": str(date(2026, 1, 1) + timedelta(days=i * 2)), "pct": i} for i in range(60)]
        points[2]["pct"], points[7]["pct"] = 74, -12
        snapshot = {"day": points[2]["day"], "holdings": [{"symbol": "XYZ", "weight": 20}]}
        portfolio = {"source": "demo", "measure": "equity", "snapshots": [snapshot], "points": points}
        mixed = COPY | {"bundle": BUNDLE | {"portfolio": portfolio}}
        item = client.post(ROOT + "/import", json=mixed).json()
        single = BUNDLE | {"prompts": {}, "portfolio": portfolio | {"points": []}}
        one = client.post(ROOT + "/import", json={"title": "One", "bundle": single}).json()
        assert client.get(url).json()["items"] == [one, item, prompts]
        result = client.get(url + "?summary=true")
        assert "XYZ" not in result.text and "Check the sources" not in result.text
        assert (
            result.json()["titles"]["analyst"]
            == client.get("/api/prompts").json()["prompts"]["analyst"]["title"]
        )
        assert SYSTEM["analyst"].text not in result.json()["titles"].values()
        day, both, words = result.json()["items"]
        details = {"source": "demo", "measure": "equity", "snapshots": 1, "last_snapshot": snapshot["day"]}
        assert day["summary"] == {"tasks": [], "portfolio": details | {"preview": []}}
        tasks = ["analyst", "triage"]
        assert words["summary"] == {"tasks": tasks, "portfolio": None}
        preview = both["summary"]["portfolio"]["preview"]
        assert both["summary"] == {"tasks": tasks, "portfolio": details | {"preview": preview}}
        assert len(preview) == 48 and (preview[0], preview[-1]) == (points[0], points[-1])
        assert points[2] in preview and points[7] in preview
        assert [p for p in points if p in preview] == preview
        assert len(client.get(url + "/" + item["id"]).json()["bundle"]["portfolio"]["points"]) == 60


def test_a_failed_write_rolls_back_the_whole_batch(config, monkeypatch):
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        engine = client.app.state.engine
        item = client.post(ROOT + "/import", json=COPY).json()
        preview = {name: engine.llm.wording(name) for name in BUNDLE["prompts"]}
        before = engine.store.load_settings().get("prompts", {})

        def fail(undo):
            raise RuntimeError("no room for undo")

        monkeypatch.setattr(engine.store, "set_community_undo", fail)
        response = client.post(ROOT + "/library/" + item["id"] + "/apply", json={"before": preview})
        assert response.status_code == 500
        assert engine.store.load_settings().get("prompts", {}) == before
        assert not engine.store.community_undo()
        for name, text in preview.items():
            assert engine.llm.wording(name) == text and not engine.settings["prompts"][name]["text"]


def test_bad_packages_never_enter_the_library(config):
    with TestClient(create_app(config)) as client:
        portfolio = {"source": "manual", "measure": "return", "points": [], "snapshots": []}
        point = {"day": "2026-01-01", "pct": 0}
        holding = {"symbol": "XYZ", "weight": 10}
        snapshot = {"day": point["day"], "holdings": [holding]}
        patches = [
            {"trading": {"enabled": True}},
            {"format": "other"},
            {"prompts": {}},
            *({"prompts": {"analyst": text}} for text in ["--run", " ", "a" * (MAX_CHARS + 1), 1, "a\x00b"]),
            {"prompts": {"__proto__": "hello"}},
            {"portfolio": portfolio},
            *(
                {"portfolio": portfolio | {"points": points}}
                for points in [
                    [point],
                    [point, point],
                    [point, {"day": "2026-02-30", "pct": 1}],
                    [point, {"day": "2026-02-01", "pct": True}],
                    [point, {"day": "2026-02-01", "pct": 1_000_001}],
                    [point | {"pct": 1}, {"day": "2026-02-01", "pct": 2}],
                ]
            ),
            *(
                {"portfolio": portfolio | {"snapshots": [snapshot | {"holdings": holdings}]}}
                for holdings in [
                    [holding, holding],
                    [holding | {"account_id": "secret"}],
                    [holding | {"symbol": "A\n"}],
                    [holding | {"weight": "1"}],
                ]
            ),
        ]
        for patch in patches:
            response = client.post(ROOT + "/import", json=COPY | {"bundle": BUNDLE | patch})
            assert response.status_code == 400, patch
        assert not client.get(ROOT + "/library").json()["items"]
        valid = BUNDLE | {"prompts": {}, "portfolio": portfolio | {"snapshots": [snapshot]}}
        assert client.post(ROOT + "/import", json=COPY | {"bundle": valid}).is_success


class Broker:
    label = "Test"
    name = "first"
    identity = "private number"
    paper = True
    equity = 200
    value = 25
    reads = 0

    async def account(self):
        self.reads += 1
        return {"id": self.identity, "paper": self.paper, "equity": self.equity, "cash": 98}

    async def positions(self):
        self.reads += 1
        return [{"symbol": "XYZ", "shares": 1, "market_value": self.value, "cost_basis": 37}]


async def test_local_history_is_read_only_latest_per_new_york_day_and_scoped(config, monkeypatch):
    with TestClient(create_app(config)) as client:
        engine = client.app.state.engine
        research = engine.research
        broker = Broker()
        research.attach(broker)
        assert client.get(HISTORY).status_code == 404
        monkeypatch.setattr(util, "utcnow", lambda: datetime(2026, 10, 2, 3, tzinfo=UTC))
        await research.refresh_portfolio()
        broker.equity = 100
        await research.refresh_portfolio()
        assert client.get(HISTORY).json()["points"] == []
        broker.equity = 120
        monkeypatch.setattr(util, "utcnow", lambda: datetime(2026, 10, 2, 4, tzinfo=UTC))
        await research.refresh_portfolio()
        expected = {
            "source": "paper",
            "measure": "equity",
            "points": [{"day": "2026-10-01", "pct": 0}, {"day": "2026-10-02", "pct": 20}],
            "snapshots": [
                {"day": "2026-10-01", "holdings": [{"symbol": "XYZ", "weight": 25}]},
                {"day": "2026-10-02", "holdings": [{"symbol": "XYZ", "weight": 20.833333}]},
            ],
        }
        assert client.get(HISTORY).json() == expected
        assert client.get(HISTORY.replace("10-01", "10-03")).status_code == 404
        assert client.get(HISTORY.replace("10-01", "10-32")).status_code == 400
        assert broker.reads == 6
        for name, identity, paper in [
            ("first", "private number", False),
            ("first", "other", True),
            ("second", "private number", True),
        ]:
            broker = Broker()
            broker.name, broker.identity, broker.paper = name, identity, paper
            research.attach(broker)
            await research.refresh_portfolio()
            assert client.get(HISTORY).json()["points"] == []
        research.attach(Broker())
        assert client.get(HISTORY).status_code == 404

        def fail(*args):
            raise RuntimeError("disk full")

        monkeypatch.setattr(engine.store, "save_portfolio_day", fail)
        await research.refresh_portfolio()
        assert research.account["equity"] == 200
        assert client.get(HISTORY).json() == expected


async def test_demo_uses_only_observed_holdings(config, monkeypatch):
    with TestClient(create_app(config)) as client:
        research = client.app.state.engine.research
        assert client.get(HISTORY).status_code == 404
        monkeypatch.setattr(util, "utcnow", lambda: datetime(2026, 10, 2, 6, tzinfo=UTC))
        await research.refresh_portfolio()
        output = client.get(HISTORY).json()
        assert output["source"] == "demo" and output["points"] == []
        assert {h["symbol"] for h in output["snapshots"][0]["holdings"]} == set(research.holdings)


def test_community_routes_are_private(config):
    from dataclasses import replace

    with TestClient(create_app(replace(config, password="test-only"))) as client:
        for path in (HISTORY, ROOT + "/library", ROOT + "/library?summary=1", ROOT + "/library/example"):
            assert client.get(path).status_code == 401
        for path in ("/import", "/library/example/apply", "/undo"):
            assert client.post(ROOT + path, json=COPY).status_code == 401


async def test_missing_prices_never_imply_a_flat_account(config, monkeypatch):
    with TestClient(create_app(config)) as client:
        research = client.app.state.engine.research
        broker = Broker()
        broker.value = None
        broker.paper = False
        research.attach(broker)
        monkeypatch.setattr(util, "utcnow", lambda: datetime(2026, 10, 2, 6, tzinfo=UTC))
        await research.refresh_portfolio()
        assert client.get(HISTORY).status_code == 404
        monkeypatch.setattr(util, "utcnow", lambda: datetime(2026, 10, 4, 6, tzinfo=UTC))
        broker.equity = 180
        await research.refresh_portfolio()
        assert client.get(HISTORY).json() == {
            "source": "live",
            "measure": "equity",
            "snapshots": [],
            "points": [{"day": "2026-10-02", "pct": 0}, {"day": "2026-10-04", "pct": -10}],
        }
