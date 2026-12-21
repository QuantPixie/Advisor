"""Who the dashboard is connected to: the two roles, their separate credentials, and where it listens."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient

from advisor import wording
from advisor.__main__ import listening
from advisor.api import create_app
from advisor.config import Config
from advisor.connections import PROVIDERS, SECRET_FIELDS, describe_providers
from advisor.engine import Engine
from advisor.notify import channel_defaults
from advisor.settings import MASK, Settings
from advisor.sources import Http
from advisor.sources.alpaca import Alpaca
from advisor.sources.demo import DemoMarket
from advisor.sources.moomoo import Moomoo, keypair
from advisor.store import Store


def config(tmp_path, host: str = "127.0.0.1", demo: bool = False) -> Config:
    return Config(
        host=host, port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=demo
    )


def test_the_dashboard_listens_on_every_address_listed_and_on_no_other(tmp_path, monkeypatch):
    several = config(tmp_path, " 10.0.0.5, 127.0.0.1 ,10.0.0.5,")
    assert several.hosts == ("10.0.0.5", "127.0.0.1")  # each once, in the order given
    assert (
        several.local_url == "http://127.0.0.1:0"
    )  # our own tools are reached over loopback where it is open
    assert config(tmp_path, "10.0.0.5").local_url == "http://10.0.0.5:0"
    assert config(tmp_path, "0.0.0.0").local_url == "http://127.0.0.1:0"
    assert config(tmp_path, "::1").local_url == "http://[::1]:0" and config(tmp_path, "").hosts == (
        "127.0.0.1",
    )

    monkeypatch.setenv("ADVISOR_HOST", "10.0.0.5,localhost")
    monkeypatch.setenv("ADVISOR_PORT", "8600")
    monkeypatch.setenv("ADVISOR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ADVISOR_PUBLIC_URL", raising=False)
    assert Config.from_env().public_url == "http://10.0.0.5:8600"  # links in alerts use the first address

    sockets = listening(("127.0.0.1", "127.0.0.2"), 0)
    try:
        assert [bound.getsockname()[0] for bound in sockets] == ["127.0.0.1", "127.0.0.2"]
    finally:
        for bound in sockets:
            bound.close()


async def test_each_role_is_connected_with_credentials_of_its_own(tmp_path):
    engine = Engine(config(tmp_path))
    try:
        assert engine.research.market is None and engine.research.broker is None

        engine.apply_settings({"sources": {"alpaca_key_id": "PKDATA", "alpaca_secret_key": "data-secret"}})
        prices = engine.research.market
        assert (
            isinstance(prices, Alpaca) and engine.research.broker is None
        )  # keys that read prices open no account
        assert engine.newsroom.feeds == [prices] and engine.status()["broker"] is None

        account_keys = {"provider": "alpaca", "alpaca_key_id": "AKLIVE", "alpaca_secret_key": "live-secret"}
        engine.apply_settings({"broker": account_keys})
        account = engine.research.broker
        assert isinstance(account, Alpaca) and account is not prices and engine.research.market is prices
        assert (
            account._headers["APCA-API-KEY-ID"] == "AKLIVE" and prices._headers["APCA-API-KEY-ID"] == "PKDATA"
        )
        assert engine.status()["broker"] == {"provider": "alpaca", "label": "Alpaca"}

        # Saving something else, or the same keys again, keeps both connections and all they have fetched.
        engine.apply_settings({"sources": {"news_poll_seconds": 240}, "broker": {"alpaca_key_id": "AKLIVE"}})
        assert engine.research.market is prices and engine.research.broker is account

        # The same pair in both roles is one connection to one account.
        engine.apply_settings({"sources": {"alpaca_key_id": "AKLIVE", "alpaca_secret_key": "live-secret"}})
        assert engine.research.market is account and engine.research.broker is account

        engine.apply_settings({"broker": {"provider": ""}})
        assert engine.research.broker is None and engine.research.market is account
        assert engine.connections.account_proof() is None
    finally:
        await engine.stop()


async def test_prices_come_from_the_source_chosen_and_news_from_every_source_that_has_it(tmp_path):
    private, _ = keypair()
    engine = Engine(config(tmp_path))
    try:
        moomoo = {"moomoo_app_key": "app-1", "moomoo_private_key": private}
        engine.apply_settings({"sources": moomoo})
        only = engine.research.market
        assert isinstance(only, Moomoo) and engine.newsroom.feeds == [only]
        assert engine.settings["sources"]["market"] == "alpaca"  # with one source connected, that one it is
        assert engine.settings.public()["sources"]["moomoo_private_key"] == MASK  # nothing of a key is shown

        engine.apply_settings({"sources": {"alpaca_key_id": "PKDATA", "alpaca_secret_key": "data-secret"}})
        alpaca = engine.research.market
        assert isinstance(alpaca, Alpaca)  # the one chosen, now that it is connected
        assert set(engine.newsroom.feeds) == {alpaca, only}
        engine.apply_settings({"sources": {"market": "moomoo"}})
        assert engine.research.market is only
        assert set(engine.newsroom.feeds) == {alpaca, only}

        # A key that cannot sign is said to be so, and connects nothing.
        engine.apply_settings(
            {"broker": {"provider": "moomoo", "moomoo_app_key": "a", "moomoo_private_key": "nonsense"}}
        )
        assert engine.research.broker is None and "私钥" in engine.connections.problems["broker"]
        assert "私钥" in (await engine.overview())["account_error"]
        engine.apply_settings({"broker": {"moomoo_private_key": private, "moomoo_account": "8842"}})
        broker = engine.research.broker
        assert isinstance(broker, Moomoo) and broker is not only
        assert set(engine.newsroom.feeds) == {alpaca, only}
        assert (
            engine.connections.problems == {}
            and engine.connections.account_proof()[1] == "moomoo Ed25519 私钥（PEM）"
        )

        engine.apply_settings({"sources": {"moomoo_app_key": "", "moomoo_private_key": ""}})
        assert engine.research.market is alpaca and engine.research.broker is broker
        assert engine.newsroom.feeds == [alpaca]  # the remaining moomoo credentials belong to the broker
        engine.apply_settings({"sources": {"alpaca_key_id": "", "alpaca_secret_key": ""}})
        assert engine.research.market is None and engine.research.broker is broker
        assert engine.newsroom.feeds == []
    finally:
        await engine.stop()


def test_the_first_start_after_the_roles_were_split_carries_the_old_keys_over_once(tmp_path):
    store = Store(tmp_path / "old.sqlite3")
    store.save_settings("sources", {"alpaca_key_id": "PKOLD", "alpaca_secret_key": "the-one-secret"})
    store.save_settings("trading", {"enabled": True})

    settings = Settings(store, channel_defaults())
    assert settings["broker"] == settings["broker"] | {
        "provider": "alpaca",
        "alpaca_key_id": "PKOLD",
        "alpaca_secret_key": "the-one-secret",
    }
    assert settings["trading"]["enabled"] is True  # the same account as before: nothing is switched off
    assert "各有各的密钥" in store.activity(1)[0]["message"]

    # From then on the two are changed separately, and nothing is carried over a second time.
    settings.update({"sources": {"alpaca_key_id": "PKNEW", "alpaca_secret_key": "another"}})
    again = Settings(store, channel_defaults())
    assert again["broker"]["alpaca_key_id"] == "PKOLD" and again["sources"]["alpaca_key_id"] == "PKNEW"
    assert len(store.activity(10)) == 1

    # A dashboard that never had keys has nothing to carry over, then or later.
    fresh = Store(tmp_path / "fresh.sqlite3")
    Settings(fresh, channel_defaults()).update({"sources": {"alpaca_key_id": "PK", "alpaca_secret_key": "s"}})
    assert Settings(fresh, channel_defaults())["broker"]["provider"] == ""


def test_news_intervals_migrate_and_stay_independent_through_full_settings_saves(tmp_path):
    db = tmp_path / "advisor.sqlite3"
    store = Store(db)
    store.save_settings("sources", {"news_poll_seconds": 240, "sec_filings": False})
    store.close()

    with TestClient(create_app(config(tmp_path))) as client:
        before = client.get("/api/settings").json()["sources"]
        assert before["google_news_poll_seconds"] == before["sec_filings_poll_seconds"] == 240
        assert before["sec_filings"] is False

        edited = before | {"google_news_poll_seconds": "180"}
        after = client.put("/api/settings", json={"sources": edited}).raise_for_status().json()["sources"]
        assert after == before | {"google_news_poll_seconds": 180, "news_poll_seconds": 180}
        after = client.put("/api/settings", json={"sources": {"sec_filings_poll_seconds": 420}})
        assert after.raise_for_status().json()["sources"] == before | {
            "google_news_poll_seconds": 180,
            "sec_filings_poll_seconds": 420,
            "news_poll_seconds": 180,
        }
        expected = after.json()["sources"] | {"google_news": False}
        old_client = {key: expected[key] for key in ("google_news", "sec_filings", "news_poll_seconds")}
        client.put("/api/settings", json={"sources": old_client}).raise_for_status()
        client.put("/api/settings", json={"analysis": {"fresh_hours": 48}}).raise_for_status()

    with TestClient(create_app(config(tmp_path))) as reopened:
        assert reopened.get("/api/settings").json()["sources"] == expected

    store = Store(db)
    try:
        saved = store.load_settings()["sources"]
        assert "news_poll_seconds" not in saved and "google_news_poll_seconds" not in saved
        assert saved["sec_filings_poll_seconds"] == 420
    finally:
        store.close()


def test_new_news_poll_intervals_require_positive_whole_seconds(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        before = client.get("/api/settings").json()["sources"]
        assert before["google_news_poll_seconds"] == before["sec_filings_poll_seconds"] == 180
        for key in ("google_news_poll_seconds", "sec_filings_poll_seconds"):
            for invalid in (False, True, 0, -5, 1.5, "1.5", "", "NaN", None, 2**53):
                assert client.put("/api/settings", json={"sources": {key: invalid}}).status_code == 400
        assert client.get("/api/settings").json()["sources"] == before


def test_moomoo_news_interval_is_saved_independently_of_other_news(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        client.put("/api/settings", json={"sources": {"news_poll_seconds": 240}}).raise_for_status()
        before = client.get("/api/settings").json()["sources"]
        assert before["moomoo_news_poll_seconds"] == 90 and before["news_poll_seconds"] == 240
        assert before["google_news_poll_seconds"] == before["sec_filings_poll_seconds"] == 240
        for invalid in (0, -5, 0.5, "off"):
            assert (
                client.put(
                    "/api/settings", json={"sources": {"moomoo_news_poll_seconds": invalid}}
                ).status_code
                == 400
            )
        saved = client.put("/api/settings", json={"sources": {"moomoo_news_poll_seconds": "120"}})
        assert saved.json()["sources"] == before | {"moomoo_news_poll_seconds": 120}
    with TestClient(create_app(config(tmp_path))) as reopened:
        assert reopened.get("/api/settings").json()["sources"] == saved.json()["sources"]


def test_the_settings_page_is_told_what_each_provider_asks_for_in_each_role(tmp_path):
    described = describe_providers()
    first = ["alpaca", "moomoo", "tradier", "public", "robinhood"]  # in this order, among any others
    assert [name for name in described if name in first] == first
    assert [field["key"] for field in described["alpaca"]["broker"]["fields"]] == [
        "alpaca_key_id",
        "alpaca_secret_key",
    ]
    assert [field["kind"] for field in described["moomoo"]["broker"]["fields"]] == ["text", "key", "text"]
    assert described["robinhood"]["signs_in"] and described["robinhood"]["market"]["fields"] == []
    assert "自选股新闻" in described["moomoo"]["market"]["offers"]
    assert "只读" in described["robinhood"]["broker"]["limits"]
    assert SECRET_FIELDS >= {
        "alpaca_secret_key",
        "moomoo_private_key",
        "tradier_access_token",
        "public_secret",
    }
    assert all(
        field["key"] in SECRET_FIELDS
        for provider in described.values()
        for role in ("market", "broker")
        for field in (provider[role] or {}).get("fields", [])
        if field["kind"] != "text"
    )
    # Every provider plays at least one role; a data vendor is a market source only.
    assert all(provider.broker or provider.market for provider in PROVIDERS.values())
    # Public's market and broker cards use the same field names in separate Settings sections.
    assert [field["key"] for field in described["public"]["market"]["fields"]] == [
        "public_secret",
        "public_account",
    ]
    assert described["public"]["market"]["fields"] == described["public"]["broker"]["fields"]
    assert "尚未用真实账户验证" in described["public"]["broker"]["limits"]
    assert [field["key"] for field in described["tradier"]["broker"]["fields"]] == [
        "tradier_access_token",
        "tradier_account",
    ]

    with TestClient(create_app(config(tmp_path, demo=True))) as client:
        meta = client.get("/api/meta").json()
        assert meta["providers"] == described and meta["broker"] == "演示"
        compact = client.get("/api/meta?compact=true").json()
        assert compact == meta | {
            "providers": {key: {"label": row["label"]} for key, row in described.items()}
        }
        for patch in ({"sources": {"market": "robinhood"}}, {"broker": {"provider": "nobody"}}):
            refused = client.put("/api/settings", json=patch)
            assert refused.status_code == 400 and "Alpaca / moomoo" in refused.json()["detail"]
        assert client.put("/api/settings", json={"broker": {"provider": ""}}).status_code == 200

        assert (
            client.post("/api/settings/test-broker").json()["ok"] is False
        )  # the simulator is not an account
        made = client.post("/api/connections/moomoo/keypair", json={"role": "broker"}).json()
        assert made["public_key"].startswith("-----BEGIN PUBLIC KEY-----")
        assert made["settings"]["broker"]["moomoo_private_key"] == MASK
        kept = client.app.state.engine.settings["broker"]["moomoo_private_key"]
        assert (
            kept.startswith("-----BEGIN PRIVATE KEY-----")
            and client.app.state.engine.settings["sources"]["moomoo_private_key"] == ""
        )
        assert client.post("/api/connections/moomoo/keypair", json={"role": "x"}).status_code == 400

        # Signing in at Robinhood opens every account the reader has there: not on an open dashboard.
        refused = client.post("/api/connections/robinhood")
        assert refused.status_code == 400 and "访问密码" in refused.json()["detail"]
        stray = client.get("/api/connections/robinhood/callback?code=x&state=never-begun")
        assert stray.status_code == 400 and "没有接上 Robinhood" in stray.text
        assert client.put("/api/connections/robinhood", json={"returned": "state=nope"}).status_code == 400
        assert client.get("/api/status").json()["robinhood"]["connected"] is False


async def test_alpaca_says_what_the_account_was_worth_and_what_moved_today():
    asked: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/v2/account/portfolio/history":
            series = {"timestamp": [1795582800, 1795669200, 1795755600], "equity": [None, 100000.0, 101250.5]}
            return httpx.Response(200, json=series | {"timeframe": "1D", "base_value": 100000.0})
        if request.url.path.endswith("/movers"):
            gainers = [{"symbol": "AAA", "percent_change": 31.2, "change": 3.1, "price": 13.04}]
            return httpx.Response(
                200, json={"gainers": gainers, "losers": [{"symbol": "ZZZ", "price": "2.5"}]}
            )
        if request.url.path.endswith("/most-actives"):
            return httpx.Response(
                200, json={"most_actives": [{"symbol": "NVDA", "volume": 9e8, "trade_count": 12}]}
            )
        return httpx.Response(200, json=[])

    alpaca = Alpaca(Http("test-agent", transport=httpx.MockTransport(handler)), "PK1", "s")
    worth = await alpaca.history("1M")
    assert [day["equity"] for day in worth] == [100000.0, 101250.5]  # a day before it was funded is left out
    assert worth[0]["day"] < worth[1]["day"] and asked[0][1] == {"period": "1M", "timeframe": "1D"}

    moved = await alpaca.movers(5)
    assert moved["gainers"] == [{"symbol": "AAA", "price": 13.04, "percent_change": 31.2}]
    assert moved["losers"] == [{"symbol": "ZZZ", "price": 2.5, "percent_change": None}]
    assert moved["most_active"][0] == {"symbol": "NVDA", "volume": 9e8, "trade_count": 12.0}

    asked.clear()
    assert await alpaca.open_orders("") == [] and all("symbols" not in query for _, query in asked)
    await alpaca.open_orders("NVDA")
    assert asked[-1][1]["symbols"] == "NVDA"


def field_of(described: dict[str, Any], role: str, key: str) -> dict[str, Any]:
    return next(field for field in described[role]["fields"] if field["key"] == key)


def test_a_private_key_is_asked_for_whole_and_never_hinted_at():
    key = field_of(describe_providers()["moomoo"], "market", "moomoo_private_key")
    assert key["kind"] == "key" and not key["optional"]
    assert field_of(describe_providers()["moomoo"], "broker", "moomoo_account")["optional"]


async def test_what_a_provider_gives_asks_for_and_runs_into_is_said_in_the_readers_language(
    tmp_path, monkeypatch
):
    moomoo = PROVIDERS["moomoo"]
    secret = moomoo.broker.fields[1].label  # type: ignore[union-attr]
    unreadable = (
        "私钥无法识别：请粘贴完整的 PEM 文本（从 -----BEGIN PRIVATE KEY----- 到 -----END PRIVATE KEY-----），"
        "并且不要给它设置口令"
    )
    english = {
        **wording.table("en"),
        secret: "Ed25519 private key (PEM)",
        moomoo.about: "Apply for an AppKey",
        unreadable: "the private key could not be read",
        "演示": "Demo",
        "模拟数据": "simulated data",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    engine = Engine(config(tmp_path))
    try:
        engine.apply_settings(
            {"broker": {"provider": "moomoo", "moomoo_app_key": "a", "moomoo_private_key": "?"}}
        )
        assert engine.connections.problems["broker"] == f"moomoo：{unreadable}"
        assert DemoMarket().label == "演示" and set(DemoMarket().feeds.values()) == {"模拟数据"}

        engine.apply_settings({"reader": {"language": "en"}})
        engine.apply_settings({"broker": {"moomoo_private_key": "nonsense"}})
        assert engine.connections.problems["broker"] == "moomoo: the private key could not be read"
        described = describe_providers()["moomoo"]
        assert described["label"] == "moomoo" and described["about"] == "Apply for an AppKey"
        assert field_of(described, "broker", "moomoo_private_key")["label"] == "Ed25519 private key (PEM)"
        assert DemoMarket().label == "Demo" and set(DemoMarket().feeds.values()) == {"simulated data"}
        engine.apply_settings({"broker": {"moomoo_private_key": keypair()[0]}})
        assert engine.connections.account_proof()[1] == "moomoo Ed25519 private key (PEM)"  # type: ignore[index]
    finally:
        await engine.stop()


async def no_background(engine):
    pass


def test_robinhood_oauth_does_not_replace_a_broker_or_bypass_first_password(tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "start", no_background)
    with TestClient(create_app(config(tmp_path))) as client:
        engine = client.app.state.engine
        robinhood = engine.connections.robinhood
        alpaca = {"provider": "alpaca", "alpaca_key_id": "AKTEST", "alpaca_secret_key": "broker-proof"}
        assert client.put("/api/settings", json={"broker": alpaca}).status_code == 200
        original = engine.research.broker
        assert client.put("/api/settings", json={"broker": {"provider": "robinhood"}}).status_code == 400
        assert client.post("/api/password", json={"new": "taken over!"}).status_code == 403
        owner = {"new": "correct horse", "proof": "broker-proof"}
        assert client.post("/api/password", json=owner).status_code == 200
        assert client.put("/api/settings", json={"trading": {"enabled": True}}).status_code == 200

        async def finish(returned):
            robinhood._keep({"access_token": returned, "grant_id": returned})

        monkeypatch.setattr(robinhood, "finish", finish)
        assert client.put("/api/connections/robinhood", json={"returned": "oauth-one"}).status_code == 200
        assert engine.research.broker is original and engine.settings["trading"]["enabled"]
        assert client.get("/api/settings").json()["broker"]["provider"] == "alpaca"
        assert client.post("/api/password", json={"current": "correct horse", "new": ""}).status_code == 400

        assert client.delete("/api/connections/robinhood").json()["connected"] is False
        assert engine.research.broker is original and engine.settings["trading"]["enabled"]
        assert client.get("/api/connections/robinhood/callback?code=approved").status_code == 200
        assert engine.research.broker is original and engine.settings["trading"]["enabled"]

        selected = client.put("/api/settings", json={"broker": {"provider": "robinhood"}})
        assert selected.status_code == 200 and not selected.json()["trading"]["enabled"]
        assert engine.research.broker.name == "robinhood"

        broker = engine.research.broker
        assert not broker.allow_write()

        async def account():
            return {"id": "test-account", "number": "AG0007", "paper": False}

        async def positions():
            return []

        monkeypatch.setattr(broker, "account", account)
        monkeypatch.setattr(broker, "positions", positions)
        assert client.post("/api/settings/test-broker").json() == {
            "ok": True,
            "broker": "Robinhood",
            "paper": False,
            "account": "0007",
        }
        assert client.get("/api/status").json()["account"] == {
            "broker": "Robinhood",
            "paper": False,
            "number_tail": "0007",
        }
        assert client.put("/api/settings", json={"trading": {"enabled": True}}).status_code == 200

        # A token refresh still belongs to the same sign-in.
        robinhood._keep(robinhood._kept | {"access_token": "refreshed"})
        assert engine.research.broker is broker and broker.allow_write()

        # Switching away and back creates a new object under the same grant.
        assert client.put("/api/settings", json={"broker": {"provider": "alpaca"}}).status_code == 200
        assert client.put("/api/settings", json={"broker": {"provider": "robinhood"}}).status_code == 200
        current = engine.research.broker
        assert current is not broker and not current.allow_write()
        assert client.put("/api/settings", json={"trading": {"enabled": True}}).status_code == 200
        assert current.allow_write() and not broker.allow_write()

        # A new sign-in is a different binding even when the provider selector hasn't moved.
        assert client.put("/api/connections/robinhood", json={"returned": "oauth-two"}).status_code == 200
        assert engine.research.broker is not current and engine.research.account is None
        assert not engine.settings["trading"]["enabled"] and not current.allow_write()
        assert client.put("/api/settings", json={"trading": {"enabled": True}}).status_code == 200

        assert client.delete("/api/connections/robinhood").json()["connected"] is False
        assert engine.research.broker is None and not engine.settings["trading"]["enabled"]
        assert client.get("/api/settings").json()["broker"]["provider"] == "robinhood"
        assert client.put("/api/settings", json={"trading": {"enabled": True}}).status_code == 400

        assert client.put("/api/settings", json={"broker": {"provider": "alpaca"}}).status_code == 200
        assert isinstance(engine.research.broker, Alpaca)
        assert engine.settings["broker"]["alpaca_secret_key"] == "broker-proof"


def test_a_retained_robinhood_grant_cannot_be_claimed_with_a_first_dashboard_password(tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "start", no_background)
    store = Store(tmp_path / "advisor.sqlite3")
    store.save_settings("robinhood", {"access_token": "existing", "grant_id": "existing"})
    store.close()
    with TestClient(create_app(config(tmp_path))) as client:
        assert client.get("/api/session").json()["authenticated"] is False
        assert client.get("/api/settings").status_code == 403
        refused = client.post("/api/password", json={"new": "taken over!"})
        assert refused.status_code == 403 and "ADVISOR_PASSWORD" in refused.json()["detail"]


async def test_robinhood_binding_recovery_voids_an_armed_order_from_the_previous_grant(tmp_path):
    the_config = config(tmp_path)
    engine = Engine(the_config)
    try:
        robinhood = engine.connections.robinhood
        robinhood._keep({"access_token": "before", "grant_id": "before"})
        engine.apply_settings({"broker": {"provider": "robinhood"}})
        engine.apply_settings({"trading": {"enabled": True}})
        standing = engine.store.add_standing(
            {
                "symbol": "NVDA",
                "advisory_id": 42,
                "step_id": "step",
                "branch": "due",
                "account_id": "original",
                "paper": False,
                "ticket": {},
                "condition": "price",
                "expires_at": "2099-01-01T00:00:00Z",
            }
        )
        # The OAuth grant was committed but the service stopped before rewiring its broker.
        engine.store.save_settings("robinhood", {"access_token": "after", "grant_id": "after"})
    finally:
        await engine.stop()
    restarted = Engine(the_config)
    try:
        assert restarted.connections.robinhood.grant_id == "after"
        assert not restarted.settings["trading"]["enabled"]
        restarted.apply_settings({"trading": {"enabled": True}})
        assert not restarted.research.broker.allow_write()  # an Engine without a dashboard Gate is read-only
        assert restarted.store.standing_order(standing)["status"] == "void"
    finally:
        await restarted.stop()
