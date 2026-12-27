"""Local, disposable dashboard for first-run.mjs: a new data directory, and nothing connected yet.

A fake model that answers once it is signed in to, a stand-in market and broker behind the real settings
forms, and temporary data: no external calls. ``/test-only/reset`` empties it for the next walk.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import FakeLLM
from test_service import Broker, planned

import advisor.timing
from advisor.api import create_app
from advisor.config import Config
from advisor.llm import LLMUnavailable
from advisor.opencodex import Opencodex
from advisor.settings import ENV_OVERRIDES
from advisor.sources import Http, SourceError

MODELS = [{"id": "example-model"}]


class SignedOut(FakeLLM):
    """No model at first. ``proxy`` is what is found on the machine: nothing, signed out, ready, ready in a
    desktop app that has yet to install Codex CLI, a copy for the dashboard alone that is installed and not in
    use, or that copy running, which lists its models although nobody has signed in."""

    def __init__(self) -> None:
        super().__init__()
        self.proxy, self.proven = "absent", False
        self.opencodex, self.last_status = self, None

    def forget(self) -> None:
        self.last_status = None

    def status(self) -> dict[str, Any]:
        return super().status() | {"verified": self.proven}

    async def proxy_status(self) -> dict[str, Any]:
        self.last_status = self.found()
        return self.last_status

    def found(self) -> dict[str, Any]:
        found = {"mode": "shared", "installed": False, "ready": False, "port": None, "models": []}
        if self.proxy in {"absent", "unused"}:
            detail = "Nothing answers. Run ocx start first."
            return found | {
                "dashboard_url": None,
                "private_runtime": self.proxy == "unused",
                "detail": detail,
            }
        models = MODELS if self.proxy in {"ready", "no-codex", "no-account"} else []
        found |= {"installed": True, "ready": True, "port": 10100, "models": models}
        found |= {"dashboard_url": "http://localhost:10100/", "detail": ""}
        if self.proxy == "no-codex":
            desktop = Opencodex(Path(), {"mode": "shared", "port": 0}, desktop=True)
            found |= {"harness": "codex", "codex_sdk": False, "detail": desktop.missing("Codex CLI")}
        if self.proxy == "no-account":
            found |= {"mode": "standalone"}
        return found

    async def probe(self, task: str) -> Any:
        if self.proxy != "ready":
            raise LLMUnavailable("not signed in")
        self.proven = True
        return (await super().answer(dict, user="", task=task))[1]

    async def answer(self, *args: Any, **kwargs: Any) -> Any:
        if not self.proven:
            raise LLMUnavailable("not signed in")
        return await super().answer(*args, **kwargs)


async def offline(*_: Any, **__: Any) -> Any:
    raise SourceError("fixture", "offline in the fixture", undelivered=True)


def dashboard(path: Path, port: int) -> Any:
    for name in ENV_OVERRIDES.values():
        os.environ.pop(name, None)
    Http.request = offline
    advisor.timing.version = lambda: "fixture"  # it would ask git
    app = create_app(Config("127.0.0.1", port, path, "", f"http://127.0.0.1:{port}", demo=False))
    e = app.state.engine
    fake = SignedOut()
    e.llm = e.newsroom._llm = e.analyst._llm = e.dossier._llm = fake
    e.planner._llm = e.discussion._llm = fake

    async def known(symbol: str) -> dict[str, str]:
        return {"cik": "", "name": f"{symbol} CORP"}

    e.sec.lookup, e.sec.search = known, lambda *_, **__: asyncio.sleep(0, [])
    apply = e.apply_settings

    def applied(patch: dict[str, Any]) -> Any:
        """The keys are kept as they always are; a stand-in answers for the provider they belong to."""
        result = apply(patch)
        if e.settings["sources"].get("alpaca_key_id"):
            e.research.use(Broker())
        if e.settings["broker"]["provider"]:
            e.research.attach(Broker())
        return result

    e.apply_settings = applied

    async def work() -> None:
        while True:
            for watch in e.store.watchlist():
                if e.research.market:
                    await e.research.refresh_quotes([watch["symbol"]])
                    fake.reply = planned(e.research.quote(watch["symbol"])["price"])
            if e.research.broker:
                await e.research.refresh_portfolio()
            await e._analysis_cycle()
            await asyncio.sleep(0.2)

    async def start() -> None:
        e.settings.update({"analysis": {"debounce_seconds": 0}})
        e._spawn(work())

    e.start = start

    @app.get("/test-only/first-run")
    def marker() -> dict[str, Any]:
        return {"isolated": True, "trading": e.settings["trading"]["enabled"]}

    @app.post("/test-only/proxy")
    def proxy(body: dict[str, str]) -> dict[str, str]:
        fake.proxy = body["state"]
        return body

    @app.post("/test-only/reset")
    def reset() -> dict[str, bool]:
        for watch in e.store.watchlist():
            e.remove_symbol(watch["symbol"])
        for waiting in (e._queue, e._follow_ups):
            waiting.clear()
        e._outage, e._retry_at = None, 0.0
        e.store.execute("DELETE FROM advisories")
        apply({"sources": {"alpaca_key_id": "", "alpaca_secret_key": ""}})
        fake.proxy, fake.proven, fake.last_status = "absent", False, None
        return {"ok": True}

    return app
