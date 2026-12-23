"""Reader-only data surfaces. No broker, scheduled loop or model is started."""

import re

import pytest
from fastapi.testclient import TestClient

from advisor.access import Gate
from advisor.api import create_app
from advisor.config import Config
from advisor.util import iso, utcnow

TOKENS = "/api/reader-tokens"
OPEN = "/api/open/v1/"


@pytest.fixture
def reader(tmp_path):
    app = create_app(Config("127.0.0.1", 0, tmp_path, "", "http://testserver", demo=True))
    client = TestClient(app)
    try:
        yield client, app.state.engine.store
    finally:
        client.close()
        app.state.engine.store.close()


def sign_in(client):
    assert client.post("/api/password", json={"new": "reader-only"}).is_success


def issue(client):
    issued = client.post(TOKENS, json={"name": "daily"})
    assert issued.headers["cache-control"] == "no-store"
    return {"Authorization": "Bearer " + issued.json()["token"]}


def seed(store):
    now = iso(utcnow())
    ident = store.add_advisory(
        dict(
            symbol="TEST",
            created_at=now,
            trigger="news",
            news_ids=[1],
            stance="watch",
            conviction=72,
            importance=64,
            headline="private",
            analysis={"plan": {"buy": [{"shares": 2}]}, "original_stance": "buy", "guardrails": ["risk cap"]},
            context={
                "sources": {"N1": {"title": "report", "url": "https://example.test/?sig=private"}},
                "evidence": {"market": {"price": 12}},
                "account_id": "ACCT123456",
                "token": "private",
            },
        )
    )
    store.mark_step(ident, "TEST", "c1", status="due", due_at=now)
    store.add_alert(
        dict(
            symbol="TEST",
            created_at=now,
            level="plan",
            advisory_id=ident,
            title="private",
            body="private",
            deliveries={},
        )
    )
    return ident


def test_rule_9_reader_token_permissions_and_rotation(reader):
    client, store = reader
    assert client.post(TOKENS, json={"name": "test"}).status_code == 403
    sign_in(client)
    headers = issue(client)
    raw = headers["Authorization"].split()[1]
    (item,) = client.get(TOKENS).json()
    assert set(item) == {"id", "created_at", "last_used_at", "name"} and item["last_used_at"] is None
    assert raw not in str(store.reader_tokens()) and raw not in client.get("/api/settings").text
    seed(store)
    for path, keys in {
        "advisories": {"id", "symbol", "created_at", "stance", "conviction", "importance"},
        "plans": {"id", "symbol", "created_at", "suspended", "due_steps"},
        "alerts": {"id", "symbol", "created_at", "level", "advisory_id"},
    }.items():
        result = client.get(OPEN + path, headers=headers)
        assert result.status_code == 200 and "private" not in result.text
        assert set(result.json()[0]) == keys and result.headers["cache-control"] == "no-store"
        assert "access-control-allow-origin" not in result.headers
        assert client.get(OPEN + path + "?token=" + raw).status_code == 401
        assert client.get(OPEN + path + "?limit=101", headers=headers).status_code == 400
        for method in ("POST", "DELETE", "PUT", "PATCH", "HEAD", "OPTIONS"):
            assert client.request(method, OPEN + path, headers=headers).status_code == 403
    assert client.get(TOKENS).json()[0]["last_used_at"]
    assert client.delete(TOKENS + "/" + item["id"]).is_success
    assert client.get(OPEN + "alerts", headers=headers).status_code == 401
    headers = issue(client)
    assert client.post("/api/password", json={"current": "reader-only", "new": "new-password"}).is_success
    assert client.get(TOKENS).json() == []
    assert client.get(OPEN + "alerts", headers=headers).status_code == 401


def routes(router):
    for route in router.routes:
        if hasattr(route, "original_router"):
            yield from routes(route.original_router)
        else:
            yield route


def test_rule_9_bearer_cannot_reach_any_dashboard_route_even_with_a_cookie(reader):
    client, _ = reader
    sign_in(client)
    headers = issue(client)
    seen = set()
    for route in routes(client.app):
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        for method in getattr(route, "methods", None) or ["GET"]:
            seen.add((method, path))
            response = client.request(method, path, headers=headers, follow_redirects=False)
            assert response.status_code == 403, (method, path)
            assert response.headers["cache-control"] == "no-store"
    assert ("POST", "/api/stocks/1/orders") in seen and len(seen) > 140


def test_rule_9_reader_rate_and_fixed_password_change(store):
    from advisor.access import TooManyAttempts

    first = Gate(store, "fixture-fixed")
    token = first.create_reader_token("daily")
    restored = Gate(store, "fixture-fixed")
    for _ in range(60):
        assert restored.read_allowed(token)
    with pytest.raises(TooManyAttempts):
        restored.read_allowed(token)
    assert not Gate(store, "fixture-new").read_allowed(token)
    assert not Gate(store, "fixture-fixed").read_allowed(token)
