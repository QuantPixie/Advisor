"""The optional market hand-off uses the same chart data and no personal overlay."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_service import engine as engine

from advisor import display
from advisor.research import CHART_INTERVALS, INTRADAY


async def test_capture_is_local_selected_and_matches_product_charts(engine, tmp_path, monkeypatch):
    out = tmp_path / "mirror"
    out.mkdir(mode=0o700)
    monkeypatch.setattr(engine.research.market, "name", "fixture")
    if not engine.store.watch("NVDA"):
        engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.add_watch("ZZZZ", "Not for the public", None)
    engine.store.execute("UPDATE watchlist SET note='sensitive-field',shares=4567,cost_basis=23.45")
    await engine.research.refresh_quotes(["NVDA", "ZZZZ"])
    assert set(display.pulse(engine)["ticks"]) == {"NVDA", "SPY"}
    assert not list(out.iterdir())
    engine.research.refresh_portfolio = AsyncMock(side_effect=AssertionError)
    data = await display.security(engine, "NVDA")
    assert not {"position", "account", "ticket", "watch", "trading"} & data.keys()
    assert "sensitive-field" not in json.dumps(data)
    with pytest.raises(ValueError):
        await display.security(engine, "ZZZZ")
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    save = display._save

    def saved(*args):
        save(*args)
        if len(list(out.glob("chart-*.json"))) == len(CHART_INTERVALS) + len(INTRADAY):
            loop.call_soon_threadsafe(done.set)

    monkeypatch.setattr(display, "_save", saved)
    running = asyncio.create_task(display.capture(engine, out))
    try:
        async with asyncio.timeout(20):
            await done.wait()
        for path in out.glob("chart-*.json"):
            assert "NVDA" in path.name
            raw = json.loads(path.read_text())
            assert path.stat().st_mode & 0o777 == 0o600
            expected = await engine.chart("NVDA", raw["interval"], "ALL", "-ext" in path.name)
            assert raw["bars"] == expected["bars"]
            assert raw["prev_close"] == expected["prev_close"]
            assert "news" not in raw and "advisories" not in raw
        assert (out / "pulse.json").is_file() and (out / "stock-NVDA.json").is_file()
        settled = json.loads((out / "benchmark.json").read_bytes())["settled"]
        assert set(settled) == {"NVDA", "SPY"}
        assert settled == await engine.research.reference_bars(["NVDA", "SPY"])
        assert not engine.research.refresh_portfolio.called
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running


async def test_capture_requires_local_private_directory(engine, tmp_path):
    out = tmp_path / "shared"
    out.mkdir()
    out.chmod(0o755)
    await display.capture(engine, out)
    assert not list(out.iterdir())
    assert not display.pulse(engine)["ticks"]  # Never relabel simulated data.


def test_market_stream_status_does_not_publish_broker_events_or_private_details():
    market = SimpleNamespace(
        name="alpaca",
        streaming={
            "feed": "SIP",
            "state": "live",
            "detail": "private broker message",
            "orders": "live",
            "symbols": 87,
            "since": 15.0,
        },
    )

    assert display.stream_status(market) == {"feed": "sip", "state": "live", "provider": "alpaca"}
    market.streaming.update(feed="personal feed name")
    assert display.stream_status(market)["feed"] == ""
    market.streaming.update(state="unrecognised private text")
    assert display.stream_status(market) is False
