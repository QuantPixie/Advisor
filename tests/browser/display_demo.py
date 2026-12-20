"""Build fictional read-only documents with the product's existing demo market.

Used by website/tests/visitor.mjs. No server, provider, secrets or model needed.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from conftest import article, no_exported_credentials
from test_service import engine, planned

from advisor import display
from advisor.research import BENCHMARK, CHART_INTERVALS, INTRADAY
from advisor.store import Store
from public_research.archive import populate
from public_research.bundle import expected
from public_research.presentation import charts, pulse, read, render, write
from public_research.projection import SYMBOLS


class Review:
    reviewed = 0

    def scores(self, text, *, executions=False):
        self.reviewed = len(text)
        return {s: float("REDACT_ME" in s) for s in text}


async def generate(product, temp: Path, out: Path):
    source, replica = temp / "market", temp / "replica"
    source.mkdir()
    replica.mkdir()
    product.research.market.name = "fixture"
    for symbol in SYMBOLS:
        product.store.add_watch(symbol, symbol, None)
    product.store.add_watch("ZZZZ", "REDACT_ME", None)
    await product.research.refresh_quotes([*SYMBOLS, BENCHMARK])
    for symbol in SYMBOLS:
        news = product.store.add_news(
            article(
                "test-" + symbol,
                f"{symbol} reports results",
                summary="测试用财报摘要",
                content="Fictional earnings statement",
                symbols=[symbol],
            )
        )
        price = product.research.quote(symbol)["price"]
        product.llm.reply = planned(price)
        await product.analyst.analyse(
            product.store.watch(symbol), trigger="news", news_ids=[news], availability={}
        )
        current = product.store.latest_advisory(symbol)
        data, context = current["analysis"], current["context"]
        data["summary"] = "REDACT_ME，收入超出预期，目标价为 171.75。"
        data["action"]["holders"] = "继续持有587股，跌破 82.25 止损。"
        context["position"] = {"shares": 587, "cost_basis": 26.71}
        context["account"] = {"note": "REDACT_ME"}
        product.store.execute(
            "UPDATE advisories SET analysis=?,context=? WHERE id=?",
            (json.dumps(data), json.dumps(context), current["id"]),
        )
        write(source, "stock-" + symbol, await display.security(product, symbol))
        for interval in CHART_INTERVALS:
            for extended in (False, True) if interval in INTRADAY else (False,):
                bars, live = await product._chart_data(symbol, interval, extended)
                write(
                    source,
                    f"chart-{symbol}-{interval}" + ("-ext" if extended else ""),
                    {
                        "asof": display.pulse(product)["asof"],
                        "interval": interval,
                        "bars": bars,
                        "live": live,
                        "prev_close": product.research.quote(symbol)["prev_close"],
                    },
                )
    write(
        source,
        "benchmark",
        {
            "market": await product.research.market_view(BENCHMARK, overview=True),
            "bars": await product.research.bars(BENCHMARK),
        },
    )
    tape = display.pulse(product)
    tape["stream"] = {"provider": "alpaca", "state": "live", "feed": "sip"}
    write(source, "pulse", tape)
    store = Store(replica / "advisor.sqlite3")
    try:
        counts = populate(temp / "advisor.sqlite3", store, Review())
        assert counts["reports"] == 3 and counts["articles"] == 3
    finally:
        store.close()
    charts(source, out)
    write(out, "pulse", pulse(source))
    await render(replica, source, out)
    verify(out)


def verify(out: Path):
    index = read(out, "index")
    assert all((out / (name + ".json")).is_file() for name in expected(index))
    report = read(out, "zh-stock-NVDA")["advisory"]
    assert "171.75" in report["analysis"]["summary"]
    assert "82.25" in report["analysis"]["action"]["holders"]
    assert "587股" not in report["analysis"]["action"]["holders"]
    assert "position" not in report["context"]
    assert all(b"REDACT_ME" not in f.read_bytes() for f in out.glob("*.json"))


async def main(out: Path):
    os.umask(0o077)
    with TemporaryDirectory() as temp, pytest.MonkeyPatch.context() as mp:
        no_exported_credentials.__wrapped__(mp)
        for key in ("ADVISOR_DATA_DIR", "ADVISOR_PASSWORD", "ADVISOR_DISPLAY_DIR"):
            mp.delenv(key, raising=False)
        service = engine.__wrapped__(Path(temp), mp)
        product = await anext(service)
        try:
            await generate(product, Path(temp), out)
        finally:
            await service.aclose()


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    if not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("expected an empty temporary directory")
    asyncio.run(main(directory))
