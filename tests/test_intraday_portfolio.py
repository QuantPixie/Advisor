"""The authenticated side panel is never a source of orders or live budget changes."""

import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from test_service import config

from advisor import intraday_portfolio as panel
from advisor.api import create_app
from advisor.util import MARKET_TZ

WORDS = {"en": "Example", "zh": "示例"}


def install(root):
    directory = root / "intraday-portfolio"
    directory.mkdir()
    history = b'{"source":"sample"}'
    revision = sha256(history).hexdigest()
    profile = dict(
        format="portfolio-1",
        name=WORDS,
        description=WORDS,
        limitations=WORDS,
        capital=300,
        start="2025-02-03",
        through="2025-02-04",
        days=2,
        signals=1,
        policy="a" * 64,
        history=revision,
        groups=[dict(code="mock", label=WORDS, description=WORDS, shares=2, limit=110)],
    )
    now = datetime.now(UTC)
    pulse = dict(
        written=now.isoformat(),
        session=now.astimezone(MARKET_TZ).date().isoformat(),
        policy=profile["policy"],
        history=revision,
        universe=3,
        seen=2,
        reserved=100,
        peak=105,
        message=WORDS,
        status="watching",
        observations=[
            dict(
                symbol="EX",
                group="mock",
                at=now.isoformat(),
                state="holding",
                reserved=100,
                shares=2,
                clips=1,
            )
        ],
    )
    (directory / "history.json").write_bytes(history)
    (directory / "profile.json").write_text(json.dumps(profile))
    (directory / "pulse.json").write_text(json.dumps(pulse))
    return directory, profile, pulse


def test_file_boundaries(tmp_path, monkeypatch):
    assert not panel.available(tmp_path)
    directory, profile, _ = install(tmp_path)
    assert panel.available(tmp_path)
    revision = profile["history"]
    assert panel.history(tmp_path, revision) == b'{"source":"sample"}'
    with pytest.raises(ValueError):
        panel.history(tmp_path, "b" * 64)
    file = directory / "history.json"
    os.link(file, tmp_path / "other")
    with pytest.raises(ValueError):
        panel.history(tmp_path, revision)
    file.unlink()
    file.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        panel.history(tmp_path, revision)
    file.unlink()
    file.write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest"):
        panel.history(tmp_path, revision)
    monkeypatch.setattr(panel, "MAX_REPLAY", 1)
    with pytest.raises(ValueError, match="file"):
        panel.history(tmp_path, revision)
    (directory / "profile.json").write_text(json.dumps(dict(profile, capital=90)))
    with pytest.raises(ValueError):
        panel.status(tmp_path)


def test_stale_or_inconsistent_readings(tmp_path):
    directory, _, pulse = install(tmp_path)
    info = panel.status(tmp_path)
    assert info["pulse"]["reserved"] == 100 and not info["stale"]
    file = directory / "pulse.json"
    past = (datetime.now(UTC) - timedelta(seconds=55)).isoformat()
    file.write_text(json.dumps(dict(pulse, written=past, observations=[], reserved=0)))
    info = panel.status(tmp_path)
    assert info["pulse"] and info["stale"]
    row = pulse["observations"][0]
    for change in (
        {"policy": "b" * 64},
        {"history": "c" * 64},
        {"peak": 310},
        {"reserved": 80},
        {"session": "2001-01-01"},
        {"written": (datetime.now(UTC) + timedelta(minutes=3)).isoformat()},
        {"observations": [dict(row, group="unknown")]},
        {"observations": [dict(row, shares=3)]},
        {"observations": [dict(row, pnl=20)]},
        {"observations": [dict(row, state="closed")]},
        {"observations": [dict(row, reserved=120)], "reserved": 120, "peak": 120},
        {"observations": [dict(row, extra="other")]},
    ):
        file.write_text(json.dumps(pulse | change))
        info = panel.status(tmp_path)
        assert info["stale"] and info["pulse"] is None
    file.write_bytes(b"{")
    assert panel.status(tmp_path)["pulse"] is None


@pytest.mark.parametrize("protected", [False, True])
def test_get_only_side_panel(tmp_path, protected):
    directory, profile, _ = install(tmp_path)
    password = "test-local" if protected else ""
    url = "/api/intraday/portfolio"
    history = url + "/history?revision=" + profile["history"]
    with TestClient(create_app(config(tmp_path, password))) as client:
        for path in (url, history):
            assert client.get(path).status_code == (401 if protected else 404)
        if not protected:
            assert not client.get("/api/intraday").json()["portfolio"]
            return
        assert client.post("/api/login", json={"password": password}).status_code == 200
        assert client.get("/api/intraday").json()["portfolio"]
        for path in (url, history):
            result = client.get(path)
            assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
            assert client.post(path).status_code == 405
        assert client.get(history).content == (directory / "history.json").read_bytes()
        assert client.get(url + "/history?revision=other").status_code == 422
        (directory / "profile.json").write_text("{}")
        assert client.get(url).status_code == client.get(history).status_code == 404
