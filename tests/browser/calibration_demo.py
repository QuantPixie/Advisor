"""Local, disposable server for calibration.mjs. No background loops, brokers or external calls."""

import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

import uvicorn

from advisor import calibration_policy as policy
from advisor.api import create_app
from advisor.config import Config
from advisor.jev import Asked, Choice, Level
from advisor.settings import ENV_OVERRIDES
from advisor.util import iso, utcnow

MODEL = "liquid/d1.2"
REVIEWERS = ["gpt-6.3-astra", "combo/claude-opus-5-5"]
REVIEW_STAMP = "synthetic-browser-only"


async def review_preview(use, cases):
    assert use in {"same_story", "research", "expedite"} and cases
    return {
        "models": REVIEWERS,
        "routes": [["demo-subscription"], ["demo-local", "demo-metered-api"]],
        "metered": True,
        "stamp": REVIEW_STAMP,
        "calls": len(REVIEWERS) * len(cases),
        "tokens": 1200 * len(cases),
        "usd": 0.1,
        "max_output_tokens": 1024,
    }


async def review_ask(model, use, title, detail, *, stamp):
    assert model in REVIEWERS and stamp == REVIEW_STAMP
    assert use in {"same_story", "research", "expedite"} and detail
    assert title.startswith("QPX · " if use == "expedite" else "Synthetic")
    await asyncio.sleep(0.015)
    return dict(model=model, allow=True, reason="synthetic fixture", error="", tokens=221)


def seed_report(e, run_id, use, total, *, actions=None, controls=0, labeled=0, wrong=0):
    """Seed report rows as they would exist before opening the dashboard, including old human work."""
    at = iso(utcnow() - timedelta(days=1))
    actions = total if actions is None else actions
    e.store.calibration_start(
        dict(
            id=run_id,
            model=MODEL,
            use=use,
            days=30,
            started_at=at,
            version=policy.version(use, MODEL, e.settings),
            total=total,
            observations=0,
        )
    )
    for i in range(total):
        if use == "same_story":
            detail = (
                "Synthetic wire · 2026-12-12\n"
                "Quarry Parts lowered annual guidance to $95 million.\n"
                '<img src="/synthetic-unsafe-image">\n\n'
                "选中的早前报道\n"
                "Synthetic wire · 2026-12-11\n"
                "Quarry Parts reported annual guidance of $110 million."
            )
        else:
            detail = (
                "Synthetic wire · 2026-12-12\nQuarry Parts guidance remains $110 million.\n\n"
                "2026-12-11\nVerified findings in the memo\nQuarry Parts guidance remains $110 million."
            )
        e.store.calibration_result(
            run_id,
            dict(
                key=f"{run_id}-{i:03}",
                at=at,
                title=f"Synthetic Quarry Parts case {i + 1:03}",
                detail=detail if i < actions + controls else "",
                observed=False,
                actual=i < actions,
                expected=i >= wrong if i < labeled else None,
                needs_label=i < actions + controls,
            ),
            i + 1,
            100 * (i + 1),
        )
    e.store.calibration_state(run_id, "review")


async def replay(use, model, state, questions):
    await asyncio.sleep(0.010)
    if use == "screen":
        skip = state["title"].startswith("Routine") or model.endswith("ultra")
        return Asked(
            {
                "importance": Level(1 if skip else 4, 1),
                "relevant:QPX": Choice("other", 1, 1, {"subject": 0.0, "affected": 0.0}),
            },
            10,
            model,
            240,
        )
    if use == "expedite":
        return Asked({"expedite": Choice("review", 0.96, 0.95, {})}, 10, model, 200)
    raise AssertionError(use)


def dashboard(path, port):
    for name in ENV_OVERRIDES.values():
        os.environ.pop(name, None)
    cfg = Config("127.0.0.1", port, path, "", f"http://127.0.0.1:{port}", demo=True)
    app = create_app(cfg)
    e = app.state.engine
    e.start = AsyncMock()
    e.llm._backends = []
    e.llm.opencodex.status = AsyncMock(return_value={"models": [], "mode": "shared", "available": False})
    e.jev.replay = replay
    e.jev._exchange = AsyncMock(side_effect=AssertionError("Network disabled in demo"))
    e.calibration.judges.preview = review_preview
    e.calibration.judges.ask = review_ask
    e.settings.update(
        {
            "jev": {
                "enabled": True,
                "provider": "liquid",
                "model": "d1.2",
                "liquid_api_key": "demo-only",
                "uses": {"screen": "shadow", "plan_basis": "shadow"},
            }
        }
    )
    e.store.add_watch("QPX", "Quarry Parts", None)
    now = utcnow()
    e.store.add_advisory(
        {
            "symbol": "QPX",
            "created_at": iso(now - timedelta(hours=4)),
            "trigger": "news",
            "news_ids": [],
            "stance": "hold",
            "conviction": 50,
            "importance": 70,
            "headline": "Sample",
            "context": {"data_mode": e.research.data_mode},
            "analysis": {
                "position_cap_pct": 0,
                "plan": {"entries": [], "targets": [], "checkpoints": [], "stop": None},
            },
        }
    )
    for i in range(320):
        important = i < 190
        e.store.add_news(
            {
                "uid": f"demo-{i}",
                "title": f"{'Supply contract' if important else 'Routine update'} {i + 1}",
                "source": "google_news",
                "publisher": "Demo Desk",
                "summary": "Quarry Parts issued a statement.",
                "content": "",
                "url": f"https://example.org/{i}",
                "published_at": iso(now - timedelta(minutes=1 + i % 110)),
                "symbols": ["QPX"],
                "status": "triaged",
                "importance": 70 if important else 15,
            }
        )
    e.jev.skipped("research", "no_memo")
    seed_report(e, "demo-review-legacy", "same_story", 300, actions=48, controls=20, labeled=13, wrong=2)
    seed_report(e, "demo-review-acceptance", "research", 100)

    @app.get("/test-only/calibration")
    def test_only():
        return {"isolated": True}

    return app


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        port = int(sys.argv[1])
        uvicorn.run(dashboard(Path(directory), port), host="127.0.0.1", port=port, log_level="warning")
