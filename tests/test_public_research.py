"""The optional viewer may relay numeric research, never the author's account."""

import base64
import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from public_research.projection import DAY, _allow, snapshot, valid
from public_research.publish import URL, deliver

NOW = 20000 * DAY + 3600
REPORT = {
    "short_term": {"bias": "sideways", "window_days": 4, "range_pct": 2.45, "reasoning": "SECRET"},
    "scenarios": [
        {"name": "基准", "probability": 60},
        {"name": "悲观", "probability": 30},
        {"name": "乐观", "probability": 10},
    ],
    "manipulation": {"risk": 11},
    "event": {"priced_in": "mostly"},
    "long_term": {"potential": 73},
    "action": {"shares": 1234567},
}
CONTEXT = {"data_mode": "live", "holdability": {"grade": "B", "score": 75}, "account": "SECRET"}


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "test.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE watchlist(symbol TEXT, notes TEXT);
            CREATE TABLE settings(secret TEXT);
            CREATE TABLE advisories(id INTEGER PRIMARY KEY, symbol TEXT, created_at TEXT,
                conviction INTEGER, analysis TEXT, context TEXT, stance TEXT);
            CREATE TABLE news(id INTEGER PRIMARY KEY, published_at TEXT, event_type TEXT, title TEXT);
            CREATE TABLE news_symbols(symbol TEXT, news_id INTEGER);
            INSERT INTO watchlist VALUES ('AAPL','SECRET'), ('XYZ','SECRET');
        """)
        for symbol, age, conviction, mode in (
            ("AAPL", 0, 55, "live"),
            ("AAPL", 0, 72, "live"),
            ("AAPL", 0, 99, "simulated"),
            ("TSLA", 0, 43, "live"),
            ("XYZ", 0, 44, "live"),
            ("AAPL", 30, 33, "live"),
            ("AAPL", -1, 88, "live"),
        ):
            db.execute(
                "INSERT INTO advisories VALUES(NULL,?,datetime(?,'unixepoch'),?,?,?,'reduce')",
                (
                    symbol,
                    NOW - age * DAY,
                    conviction,
                    json.dumps(REPORT),
                    json.dumps(CONTEXT | {"data_mode": mode}),
                ),
            )
        for i, kind in enumerate(["SECRET", "product", "product", "opinion"], 1):
            db.execute("INSERT INTO news VALUES (?,datetime(?,'unixepoch'),?,'SECRET')", (i, NOW, kind))
            db.execute("INSERT INTO news_symbols VALUES ('AAPL',?)", (i,))
        db.commit()
    return path


def test_published_shape_and_privacy(database):
    before = database.read_bytes()
    data = snapshot(database, NOW)
    day = NOW - 3600
    entry = [day, "sideways", 72, 11, "B", 75, 24, 4, 73, "mostly", 10, 60, 30]
    assert data == {"v": 1, "asof": NOW, "stocks": [["AAPL", [entry], [[day, 4, 3, "product"]]]]}
    assert valid(data, NOW)
    assert database.read_bytes() == before
    with closing(sqlite3.connect(database)) as db:
        db.execute("DELETE FROM watchlist WHERE symbol='AAPL'")
        db.commit()
    assert snapshot(database, NOW)["stocks"] == []


@pytest.mark.parametrize(
    "patch",
    [
        {"short_term": {"bias": "SECRET", "window_days": 3, "range_pct": 5}},
        {"manipulation": {"risk": "SECRET"}},
        {"long_term": {"potential": 120}},
        {"scenarios": []},
        {"event": {"priced_in": "buy"}},
    ],
)
def test_rejects_malformed_or_unrecognised_fields(database, patch):
    with closing(sqlite3.connect(database)) as db:
        db.execute("UPDATE advisories SET analysis=?", (json.dumps(REPORT | patch),))
        db.commit()
    assert snapshot(database, NOW)["stocks"] == []


def test_sql_gate(database):
    with closing(sqlite3.connect(database)) as db:
        db.set_authorizer(_allow)
        for query in [
            "SELECT * FROM settings",
            "SELECT notes FROM watchlist",
            "SELECT stance FROM advisories",
            "DELETE FROM news",
        ]:
            with pytest.raises(sqlite3.DatabaseError):
                db.execute(query)


def test_bad_pipe_data_never_leaves_the_publisher(database, monkeypatch):
    monkeypatch.setattr("public_research.publish.time.time", lambda: NOW)
    key = Ed25519PrivateKey.generate()
    value = snapshot(database, NOW)
    assert valid(value, NOW)
    assert not valid(value, NOW + 121)
    symbol, reports, counts = value["stocks"][0]
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client:
        for bad in [
            value | {"budget": 5},
            value | {"stocks": [[symbol, reports, counts, "private"]]},
            value | {"stocks": [[symbol, reports, [[NOW - 3600, 1, 1, "private"]]]]},
            value | {"stocks": [[symbol, [reports[0] + ["private"]], counts]]},
            value | {"stocks": [[symbol, reports * 2, counts]]},
        ]:
            with pytest.raises(ValueError):
                deliver(client, key, bad)


def test_dedicated_research_delivery_does_not_follow_redirects(database, monkeypatch):
    monkeypatch.setattr("public_research.publish.time.time", lambda: NOW)
    key = Ed25519PrivateKey.generate()
    data = snapshot(database, NOW)
    calls = []

    def reply(request):
        calls.append(str(request.url))
        assert request.method == "PUT" and "authorization" not in request.headers
        key.public_key().verify(base64.b64decode(request.headers["X-Demo-Signature"]), request.content)
        assert json.loads(request.content) == data
        return httpx.Response(307, headers={"location": "https://example.invalid"})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client, pytest.raises(RuntimeError):
        deliver(client, key, data)
    assert calls == [URL]
