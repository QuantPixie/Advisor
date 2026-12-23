"""Reader-only data surfaces. No broker, scheduled loop or model is started."""

import csv
import hashlib
import io
import json
import re
import zipfile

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


def seed(store, at=None, standing=None):
    now = at or iso(utcnow())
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
        ),
        standing=standing,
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
    store.revoke_reader_token(store.reader_tokens()[0]["id"])
    assert not restored.read_allowed(token)
    token = restored.create_reader_token("next")
    assert not Gate(store, "fixture-new").read_allowed(token)
    assert not Gate(store, "fixture-fixed").read_allowed(token)


def test_audit_archive_alone_explains_the_order_and_missing_evidence(reader):
    client, store = reader
    now = iso(utcnow())
    params = dict(symbol="TEST", start=now[:10], end=now[:10])
    assert client.get("/api/audit.zip", params=params).status_code == 403
    sign_in(client)
    ident = seed(store)
    base = dict(symbol="TEST", paper=True, account_id="ACCT123456")
    ticket = dict(side="buy", shares=2, limit_price=12)
    standing = store.add_standing(
        dict(
            **base,
            advisory_id=ident,
            step_id="b1",
            branch="due",
            condition="=price <= 12",
            expires_at="2099-01-01T00:00:00Z",
            ticket=ticket,
        )
    )
    key = "test-client-1"
    assert store.claim_standing(standing, key)
    assert store.open_order(
        dict(
            **base,
            client_order_id=key,
            request=dict(**ticket, client_order_id=key, api_key="leaked", nested={"session": "leaked"}),
        )
    )
    assert store.settle_order(key, "submitted", broker_order_id="test-receipt", detail="ACCT123456 accepted")
    store.settle_standing(standing, "fired", "accepted", key)
    store.add_alert(
        dict(
            symbol="OTHER", created_at=now, level="notice", title="unrelated", body="unrelated", deliveries={}
        )
    )
    response = client.get("/api/audit.zip", params=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    # Read only the package from here on. No Store lookups.
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(files.pop("manifest.json"))
    assert manifest["symbol"] == "TEST" and manifest["start"] == manifest["end"] == now[:10]
    assert manifest["sha256"] == {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    raw = b"".join(files.values())
    for forbidden in (b"ACCT123456", b"leaked", b"unrelated", b"https://", b"sig=private"):
        assert forbidden not in raw

    def rows(name):
        return json.loads(files[name + ".json"])

    (order,) = rows("orders")
    (auth,) = [a for a in rows("standing_orders") if a["client_order_id"] == order["client_order_id"]]
    (plan,) = [a for a in rows("advisories") if a["id"] == auth["advisory_id"]]
    assert plan["analysis"]["guardrails"] == ["risk cap"] and plan["analysis"]["original_stance"] == "buy"
    assert (
        plan["context"]["evidence"]["market"]["price"] == 12
        and plan["context"]["sources"]["N1"]["title"] == "report"
    )
    assert auth["condition"] == "=price <= 12" and auth["account_id"] == "****3456"
    assert any(
        e["actor"] == "reader" and e["kind"] == "standing_orders" and e["id"] == auth["id"]
        for e in rows("timeline")
    )
    assert order["request"]["shares"] == auth["ticket"]["shares"] == 2 and order["request"]["side"] == "buy"
    assert order["broker_order_id"] == "test-receipt" and order["status"] == "submitted"
    assert [c["after_value"] for c in rows("audit_changes") if c["kind"] == "standing_orders"] == [
        "firing",
        "fired",
    ]
    assert "event_watches: no records" in rows("missing")
    assert files["timeline.csv"].startswith(b"\xef\xbb\xbf")
    assert len(list(csv.DictReader(io.StringIO(files["timeline.csv"].decode("utf-8-sig"))))) == len(
        rows("timeline")
    )


def test_audit_budget_and_formula_escaping(reader, monkeypatch):
    from advisor import audit

    client, store = reader
    sign_in(client)
    for prefix in "=+-@":
        assert audit._csv_cell(" " + prefix + "1").startswith("'")
    assert audit._csv_cell(-1) == -1
    seed(store)
    params = dict(symbol="TEST", start="2020-01-01", end="2030-01-01")
    assert client.get("/api/audit.zip", params=params).status_code == 413
    params["start"] = params["end"] = iso(utcnow())[:10]
    monkeypatch.setattr(audit, "_LIMIT", 30)
    assert client.get("/api/audit.zip", params=params).status_code == 413


def test_audit_links_back_to_prior_versions_and_rolls_back_with_the_plan(store):
    now = iso(utcnow())
    day = now[:10]
    original = seed(store, "2001-01-01T00:00:00Z")
    with pytest.raises(RuntimeError), store.transaction():
        store.set_plan_multiplier("TEST", original, 9, None, [])
        raise RuntimeError
    store.set_plan_multiplier("TEST", original, 2, None, [])
    rows = store.audit_rows("TEST", day + "T00:00:00Z", "9999-01-01T00:00:00Z")
    assert rows["advisories"][0]["id"] == original
    changes = [r for r in rows["audit_changes"] if r["kind"] == "advisories"]
    assert [(r["before_value"], r["after_value"]) for r in changes] == [("1", "2")]


async def test_rule_9_password_change_while_body_arrives_cannot_mint_a_new_token(reader):
    import httpx

    client, store = reader
    sign_in(client)

    async def delayed_body():
        client.app.state.gate.set_password("rotated-password")
        yield b'{"name":"too late"}'

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app), base_url="http://testserver"
    ) as remote:
        result = await remote.post(
            TOKENS,
            headers={
                "content-type": "application/json",
                "cookie": "advisor_session=" + client.cookies["advisor_session"],
            },
            content=delayed_body(),
        )
    assert result.status_code == 401
    assert store.reader_tokens() == []


def test_audit_signature_keeps_original_basis_across_inheritance_and_date_filter(store):
    from datetime import timedelta

    from advisor import audit

    today = utcnow().date()
    then = iso(utcnow() - timedelta(days=3))
    first = seed(store, then)
    key = store.add_standing(
        dict(
            symbol="TEST",
            paper=True,
            account_id="fixture",
            advisory_id=first,
            step_id="b1",
            branch="due",
            condition="price <= 12",
            ticket={"shares": 1},
            expires_at="2099-01-01T00:00:00Z",
        )
    )
    store.execute("UPDATE standing_orders SET created_at=? WHERE id=?", (then, key))
    second = seed(store, iso(utcnow() - timedelta(days=2)), standing={key: ("b9", "due")})
    store.execute(
        "UPDATE audit_changes SET at=? WHERE kind='standing_orders'", (iso(utcnow() - timedelta(days=2)),)
    )
    third = seed(store, standing={key: ("b4", "due")})
    for start in (today - timedelta(days=3), today):
        with zipfile.ZipFile(io.BytesIO(audit.export(store, "TEST", start, today))) as archive:
            events = [e for e in json.loads(archive.read("timeline.json")) if e["kind"] == "standing_orders"]
            (signed,) = [e for e in events if e["action"] == "authorised"]
            assert signed["at"] == then and signed["actor"] == "reader"
            assert signed["basis"] == f"advisories/{first}/b1 price <= 12"
            inherited = [e for e in events if e["action"] == "inherited"]
            assert [e["basis"] for e in inherited] == [
                f"advisories/{first}/b1 -> advisories/{second}/b9",
                f"advisories/{second}/b9 -> advisories/{third}/b4",
            ]
            assert {e["actor"] for e in inherited} == {"planner"}
            assert {r["id"] for r in json.loads(archive.read("advisories.json"))} == {first, second, third}


def test_audit_preserves_financial_terms_and_masks_standalone_keys():
    from advisor import audit

    evidence = "risk-adjusted return, risk-free rate, task-based, desk-side, disk-storage, sk-short"
    secret = "sk-proj-" + "Ab91_" * 8
    value = audit._redact({"advisories": [{"headline": evidence, "detail": f"密钥：{secret} / {secret}"}]})
    assert value["advisories"][0]["headline"] == evidence
    assert secret not in str(value)
    assert value["advisories"][0]["detail"].endswith("/ [redacted]")


def test_audit_notes_overwritten_records_and_omissions_and_masks_account_aliases(store):
    from advisor import audit

    day = utcnow().date()
    base = dict(symbol="TEST", paper=True, account_id="fixture-123456", client_order_id="old")
    assert store.open_order(dict(**base, request={"account_as_of": iso(utcnow()), "token": "hidden"}))
    assert store.settle_order(
        "old",
        "submitted",
        broker_order_id="receipt",
        detail="account PA3ABCDEFGH1 accepted; 账户PA3ABCDEFGH1",
    )
    store.execute("DELETE FROM audit_changes WHERE kind='orders'")
    rows = store.audit_rows("TEST", "1900-01-01T00:00:00Z", "9999-01-01T00:00:00Z")
    rows["portfolio_positions"] = [
        dict(id="p", version=6, updated_at=iso(utcnow()), state="closed", grant_id="g", context={})
    ]
    _, gaps = audit._timeline(rows)
    assert any("portfolio_positions/p" in gap and "intermediate" in gap for gap in gaps)
    with zipfile.ZipFile(io.BytesIO(audit.export(store, "TEST", day, day))) as archive:
        assert all(b"PA3ABCDEFGH1" not in archive.read(k) for k in archive.namelist())
        (order,) = json.loads(archive.read("orders.json"))
        assert order["detail"].count("****FGH1") == 2
        gaps = json.loads(archive.read("missing.json"))
        assert any(f"orders/{order['id']}" in gap and "intermediate" in gap for gap in gaps)
        assert any("account_as_of" in gap for gap in gaps)
        assert "hidden" not in str(gaps)


def test_audit_does_not_invent_a_signature_for_an_overwritten_legacy_plan(store):
    from datetime import timedelta

    from advisor import audit

    today = utcnow().date()
    then = iso(utcnow() - timedelta(days=3))
    latest = seed(store)
    ident = store.add_standing(
        dict(
            symbol="TEST",
            paper=True,
            account_id="fixture",
            advisory_id=latest,
            step_id="b9",
            branch="due",
            condition="price <= 12",
            ticket={"shares": 1},
            expires_at="2099-01-01T00:00:00Z",
        )
    )
    store.execute("UPDATE standing_orders SET created_at=? WHERE id=?", (then, ident))
    with zipfile.ZipFile(
        io.BytesIO(audit.export(store, "TEST", today - timedelta(days=5), today))
    ) as archive:
        (signed,) = [r for r in json.loads(archive.read("timeline.json")) if r["action"] == "authorised"]
        assert "advisories/" not in signed["basis"]
        assert any(
            f"standing_orders/{ident}: original" in line for line in json.loads(archive.read("missing.json"))
        )
