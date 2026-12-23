"""The public session reports the build computed when the app was created."""

import re
from pathlib import Path

import httpx
from fastapi import FastAPI

from advisor.api import create_app
from advisor.config import Config


async def test_session_build_is_frozen_until_app_restart(tmp_path: Path, monkeypatch) -> None:
    web = tmp_path / "web"
    (web / "js").mkdir(parents=True)
    script = web / "js" / "app.js"
    script.write_bytes(b"const version = 1;")
    monkeypatch.setattr("advisor.api.WEB_DIR", web)
    config = Config(
        host="127.0.0.1",
        port=0,
        data_dir=tmp_path / "data",
        password="test-password",
        public_url="http://advisor.test",
        demo=True,
    )

    async def get_build(app: FastAPI) -> str:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://advisor.test"
        ) as client:
            response = await client.get("/api/session")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        session = response.json()
        assert bool(session.get("local_desktop")) is getattr(app.state, "desktop", False)
        assert session["auth_required"] is True and session["authenticated"] is False
        return session["build"]

    app = create_app(config)
    try:
        build = await get_build(app)
        app.state.desktop = True
        assert re.fullmatch("[0-9a-f]{12}", build)
        script.write_bytes(b"const version = 2;")
        assert await get_build(app) == build
    finally:
        await app.state.engine.stop()

    restarted = create_app(config)
    try:
        assert await get_build(restarted) != build
    finally:
        await restarted.state.engine.stop()
