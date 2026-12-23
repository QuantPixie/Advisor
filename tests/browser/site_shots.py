"""The dashboard behind the screenshots on the website: one fictional company, from a headline to an order.

A stand-in broker, a fake model, a clock of its own and temporary data. No background loops, no real
broker and no calls outside this computer. The articles, the filing and the order all go through the
service's own code, so a page that changes looks different here too. Take the screenshots again with
``uv run python tests/browser/site_shots.py``, which needs the Node packages of ``website/``.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from advisor import util, wording  # noqa: E402


class Clock:
    """The release is on a Thursday after the close, whatever day the screenshots are taken on."""

    now = datetime(2026, 11, 5, 10, 5, tzinfo=util.MARKET_TZ)

    def to(self, day: int, hour: int, minute: int) -> datetime:
        self.now = datetime(2026, 11, day, hour, minute, tzinfo=util.MARKET_TZ)
        return self.now


CLOCK = Clock()
util.utcnow = lambda: CLOCK.now.astimezone(util.UTC)  # before any module that takes it by name

import uvicorn  # noqa: E402
from conftest import FakeLLM  # noqa: E402
from test_service import Broker, asking, connect, planned  # noqa: E402

import advisor.planner  # noqa: E402
from advisor.analytics.disclosures import Bundle  # noqa: E402
from advisor.api import create_app  # noqa: E402
from advisor.checkpoint_reviews import Reading  # noqa: E402
from advisor.config import Config  # noqa: E402
from advisor.settings import ENV_OVERRIDES  # noqa: E402

SYMBOL, NAME, CIK = "XMPL", "Example Corp", "0000000001"
PASSWORD = "demo"
EQUITY, SHARES, STOP = 20_000.0, 24.0, 112.0  # website/scripts/example.mjs has the same figures
BEFORE, AFTER = 124.0, 118.42  # the last price before the release and the morning after it
WALK = "XMPL3701"  # the simulated history it borrows: a steady year that never closed below the stop
FILING = """Example Corp Reports Third Quarter Fiscal 2026 Results

Third quarter revenue was $4.6 billion, up 38% from a year ago and above the company's outlook.
Gross margin was 61.2%.

Outlook for the fourth quarter of fiscal 2026
Revenue is expected to be $4.1 billion to $4.3 billion. The company's previous outlook, given in
August, was $4.5 billion to $4.7 billion."""
QUOTE = "Revenue is expected to be $4.1 billion to $4.3 billion."

WORDS: dict[str, dict[str, Any]] = {
    "zh": {
        "headline": "先持有，等周四的下季指引",
        "summary": "业务照常，股价也在合理区间。周四收盘后公布财报，关键看下季收入指引，三种结果各有对策。",
        "plan": "先持有，等周四的下季指引。上调就加买，持平不动，下调先减仓三分之一。",
        "first": "首版计划",
        "event": "季度财报",
        "when": "周四收盘后公布，公布后核对公司 8-K",
        "question": "下季收入指引落在哪一档？",
        "cut": ("指引下调", "卖出三分之一，其余继续持有", "下季收入指引的中值低于 45 亿美元"),
        "keep": ("指引持平", "继续持有，等季报全文", "下季收入指引的中值在 45 亿至 47 亿美元之间"),
        "raise": ("指引上调", "股价不高于 130 美元时加买", "下季收入指引的中值高于 47 亿美元"),
        "sell": "指引下调，先减三分之一",
        "buy": "指引上调才加买，高于限价不追",
        "stop": "跌破前低，买入的理由不再成立",
        "reading": "公告写明下季收入预计为 41 亿至 43 亿美元，中值 42 亿，"
        "低于此前 45 亿至 47 亿美元的指引，判为“指引下调”。",
        "release": "第三季度业绩大超预期，营收同比增长 38%",
        "filing": "8-K 列出第三季度业绩，下季收入指引为 41 亿至 43 亿美元",
        "older": ("将于 11 月 5 日收盘后公布第三季度业绩", "新仓库投入使用，配送时间缩短一天"),
    },
    "en": {
        "headline": "Hold and wait for Thursday’s guidance",
        "summary": "Business is steady and the price is fair. Earnings come out on Thursday after the close. "
        "Next-quarter revenue guidance decides, and each of three outcomes has its answer.",
        "plan": "Hold and wait for Thursday’s guidance. Raised, buy more. Unchanged, do nothing. "
        "Cut, sell a third first.",
        "first": "First version of the plan",
        "event": "Quarterly earnings",
        "when": "Thursday after the close, then check the company’s 8-K",
        "question": "Where does next-quarter revenue guidance land?",
        "cut": (
            "Guidance cut",
            "Sell a third and keep the rest",
            "The midpoint of next-quarter revenue guidance is below $4.5 billion",
        ),
        "keep": (
            "Guidance unchanged",
            "Keep holding until the full report",
            "The midpoint is between $4.5 billion and $4.7 billion",
        ),
        "raise": (
            "Guidance raised",
            "Buy more at $130 or lower",
            "The midpoint is above $4.7 billion",
        ),
        "sell": "Guidance cut, sell a third first",
        "buy": "Buy only if guidance is raised, never above the limit",
        "stop": "Below the last low, the reason to own it is gone",
        "reading": "The filing expects next-quarter revenue of $4.1 billion to $4.3 billion. The midpoint, "
        "$4.2 billion, is below the earlier outlook of $4.5 billion to $4.7 billion. That is guidance cut.",
        "release": "Blowout third quarter, with revenue up 38% from a year ago",
        "filing": "8-K with third-quarter results. "
        "Next-quarter revenue is expected to be $4.1 to $4.3 billion",
        "older": (
            "Third-quarter results are due on November 5 after the close",
            "A new warehouse opens and cuts delivery times by a day",
        ),
    },
}


class Desk(Broker):
    """The tests' stand-in broker with an account of its own and one stock whose days are written here."""

    def __init__(self) -> None:
        super().__init__(account_id="EXAMPLE-000042")
        self.shares = {SYMBOL: SHARES}

    def _path(self, symbol: str) -> list[list[Any]]:
        if symbol != SYMBOL:
            return super()._path(symbol)
        rows = super()._path(WALK)
        after = rows[-1][0] >= "2026-11-06"
        known = rows[:-1] if after else rows
        scale = BEFORE / known[-1][4]
        rows = [[day, *(round(p * scale, 2) for p in prices), volume] for day, *prices, volume in known]
        if after:
            volume = int(sum(row[5] for row in rows[-20:]) / 20 * 2.4)
            rows.append(["2026-11-06", 119.1, 119.86, 117.35, AFTER, volume])
        return rows

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await super().daily_bars([symbol for symbol in symbols if symbol == SYMBOL], start)

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Only for the fictional company, so that no real fund is shown at an invented price."""
        return {
            symbol: quote | {"bid": round(quote["price"] - 0.02, 2), "ask": round(quote["price"] + 0.03, 2)}
            for symbol, quote in (await super().quotes(symbols)).items()
            if symbol == SYMBOL
        }

    async def positions(self) -> list[dict[str, Any]]:
        held = self.shares.get(SYMBOL)
        if not held:
            return []
        path = self._path(SYMBOL)
        price, cost, previous = path[-1][4], 109.5, path[-2][4]
        return [
            {
                "symbol": SYMBOL,
                "shares": held,
                "available": held,
                "cost_basis": cost,
                "price": price,
                "market_value": round(price * held, 2),
                "unrealised_pl": round((price - cost) * held, 2),
                "unrealised_pct": round((price / cost - 1) * 100, 2),
                "day_change_pct": round((price / previous - 1) * 100, 2),
            }
        ]

    async def account(self) -> dict[str, Any]:
        cash = EQUITY - SHARES * BEFORE
        value = sum(row["market_value"] for row in await self.positions())
        return {
            "id": self.account_id,
            "paper": True,
            "equity": round(cash + value, 2),
            "last_equity": EQUITY,
            "cash": cash,
            "buying_power": cash,
            "currency": "USD",
        }


class Model(FakeLLM):
    """Rates the few headlines below as a real model is asked to, in the reader's language."""

    said: dict[str, dict[str, Any]]  # by a word of the headline

    async def answer(self, schema_model: type, *, user: str, task: str, **more: Any) -> Any:
        if schema_model.__name__ != "TriageBatch":
            return await super().answer(schema_model, user=user, task=task, **more)
        rows = json.loads(user.split("\n", 1)[1])
        items = [
            next(said for part, said in self.said.items() if part in row["title"]) | {"id": row["id"]}
            for row in rows
        ]
        return schema_model.model_validate({"items": items}), None


def plan_reply(w: dict[str, Any]) -> Any:
    """The plan of the example on the website: sell a third, do nothing, or buy a little more."""
    event = asking("2026-11-05 16:05", w["event"], w["question"], "", "", id="e1", when=w["when"])
    event["outcomes"] = [
        {"key": key, "label": label, "probability": odds, "then": then, "evidence": evidence}
        | {"price_low": low, "price_high": high}
        for key, odds, low, high, (label, then, evidence) in (
            ("a", 25, 108, 119, w["cut"]),
            ("b", 45, 118, 129, w["keep"]),
            ("c", 30, 128, 142, w["raise"]),
        )
    ]
    reply = planned(BEFORE, [event])
    draft = reply.model_dump()
    draft |= {"headline": w["headline"], "summary": w["summary"], "stance": "hold", "conviction": 100}
    draft["action"] |= {"invalidation_price": STOP, "entry_low": 118.0, "entry_high": 130.0}
    draft["plan"] |= {
        "summary": w["plan"],
        "change": w["first"],
        "entries": [
            {"price": 130.0, "weight_pct": 100, "why": w["buy"], "after": ["e1.c"], "until": []},
        ],
        "exits": [
            {"kind": "stop", "price": STOP, "sell_pct": 100, "basis": "touch", "why": w["stop"]}
            | {"after": [], "until": []},
            {"kind": "sell", "price": None, "sell_pct": 34, "basis": "touch", "why": w["sell"]}
            | {"after": ["e1.a"], "until": []},
        ],
    }
    return type(reply).model_validate(draft)


def books() -> dict[str, Any]:
    """Two years of a sound company's figures, as the SEC lists them, up to the quarter before the release."""
    ends = [f"{year}-{end}" for year in (2024, 2025, 2026) for end in ("03-31", "06-30", "09-30", "12-31")]
    starts = [f"{year}-{day}" for year in (2024, 2025, 2026) for day in ("01-01", "04-01", "07-01", "10-01")]
    revenue = [2.5, 2.6, 2.8, 2.9, 3.0, 3.2, 3.33, 3.6, 3.9, 4.2]
    spans = list(zip(starts, ends, revenue, strict=False))

    def over(share: float, unit: str = "USD") -> dict[str, Any]:
        rows = [{"start": a, "end": b, "val": round(n * share * 1e9), "filed": b} for a, b, n in spans]
        return {"units": {unit: rows}}

    def at(value: float) -> dict[str, Any]:
        return {"units": {"USD": [{"end": b, "val": value * 1e9, "filed": b} for _, b, _ in spans]}}

    shares = [{"start": a, "end": b, "val": 4.1e8, "filed": b} for a, b, _ in spans]
    flows = {
        "Revenues": 1.0,
        "GrossProfit": 0.6,
        "OperatingIncomeLoss": 0.28,
        "NetIncomeLoss": 0.22,
        "NetCashProvidedByUsedInOperatingActivities": 0.27,
        "PaymentsToAcquirePropertyPlantAndEquipment": 0.05,
    }
    balances = {
        "CashAndCashEquivalentsAtCarryingValue": 5.2,
        "LongTermDebtNoncurrent": 1.4,
        "StockholdersEquity": 11.0,
    }
    tags = {tag: over(share) for tag, share in flows.items()} | {tag: at(n) for tag, n in balances.items()}
    tags["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": shares}}
    return {"facts": {"us-gaap": tags}}


def article(uid: str, publisher: str, title: str, at: datetime, **more: Any) -> dict[str, Any]:
    return {
        "uid": uid,
        "source": "google_news",
        "publisher": publisher,
        "title": title,
        "summary": "",
        "url": f"https://example.com/{uid}",
        "published_at": util.iso(at),
        "symbols": [SYMBOL],
    } | more


async def seed(e: Any, w: dict[str, Any], model: Model) -> None:
    """Thursday morning's plan, the release after the close and Friday's check, each at its own time."""
    CLOCK.to(5, 10, 5)
    e.store.add_watch(SYMBOL, NAME, CIK)
    connect(e, Desk())
    await e.research.refresh_quotes([SYMBOL])
    await e.research.refresh_portfolio()
    model.reply = plan_reply(w)
    await e.analyst.analyse(
        e.store.watch(SYMBOL), trigger="manual", news_ids=[], availability=e.planner.availability()
    )

    soon = "Example Corp to report third quarter results on November 5"
    warehouse = "Example Corp opens a new warehouse"
    wire = "Example Corp posts blowout third quarter, revenue jumps 38%"
    form = "8-K · Example Corp Reports Third Quarter Fiscal 2026 Results"
    model.said = {
        part: {"relevant": True, "importance": weight, "sentiment": mood, "event_type": kind}
        | {"novelty": "new", "promotional": False, "summary_zh": said}
        for part, weight, mood, kind, said in (
            ("blowout", 85, 45, "earnings", w["release"]),
            ("8-K", 92, -35, "earnings", w["filing"]),
            ("to report", 40, 0, "earnings", w["older"][0]),
            ("warehouse", 30, 15, "other", w["older"][1]),
        )
    }
    early = [
        article("n1", "Sample Market Daily", warehouse, CLOCK.to(3, 9, 40)),
        article("n2", "Example Newswire", soon, CLOCK.to(4, 8, 30)),
    ]
    CLOCK.to(4, 9, 0)
    e.newsroom.ingest_watched(early)
    await e.newsroom.triage()
    release = [
        article("sec-1", "SEC EDGAR", form, CLOCK.to(5, 16, 5), source="sec", content=FILING, form="8-K"),
        article("n3", "Example Newswire", wire, CLOCK.to(5, 16, 7)),
        article("n4", "Demo Business Times", wire.replace(" posts ", " posts a "), CLOCK.to(5, 16, 9)),
        article("n5", "Sample Market Daily", wire.replace(", ", ": "), CLOCK.to(5, 16, 12)),
    ]
    CLOCK.to(5, 16, 14)
    e.newsroom.ingest_watched(release)
    await e.newsroom.triage()

    now = CLOCK.to(6, 9, 31)
    await e.research.refresh_quotes([SYMBOL])
    await e.research.refresh_portfolio()
    e.planner.reviews = e.reviews
    advisory = e.store.latest_advisory(SYMBOL)
    e.store.schedule_review(advisory["id"], "c1", issuer=SYMBOL, fiscal_period="2026Q3", review_at=now)
    papers = Bundle(SYMBOL, "2026Q3")
    papers.add(
        "release",
        "SEC EDGAR",
        FILING,
        title="Example Corp Reports Third Quarter Fiscal 2026 Results",
        form="8-K",
        exhibit="EX-99.1",
        url="https://example.com/sec-1",
    )
    papers.finish(advisory["analysis"]["plan"]["checkpoints"][0])
    e.reviews.reader.gather = AsyncMock(return_value=papers)
    model.structured = AsyncMock(  # type: ignore[method-assign]
        return_value=Reading.model_validate(
            {"checks": [{"key": "a", "holds": "yes"}], "answer": "a", "reasoning": w["reading"]}
            | {"rethink": False, "quotations": [{"ref": "D1", "quote": QUOTE}]}
        )
    )
    await e.reviews.review(e.store.event_reviews(advisory["id"])["c1"], now)
    CLOCK.to(6, 10, 5)


def dashboard(path: Path, port: int, lang: str) -> Any:
    for name in ENV_OVERRIDES.values():
        os.environ.pop(name, None)
    advisor.planner.is_market_open = lambda *_: True
    app = create_app(Config("127.0.0.1", port, path, PASSWORD, f"http://127.0.0.1:{port}", demo=False))
    e = app.state.engine
    model = Model()
    e.llm = e.newsroom._llm = e.analyst._llm = e.dossier._llm = model
    e.planner._llm = e.discussion._llm = model

    async def lookup(symbol: str) -> dict[str, str] | None:
        return {"cik": CIK, "name": NAME} if symbol == SYMBOL else None

    async def company(symbol: str, cik: str | None, since: Any, *, refresh: bool = False) -> dict[str, Any]:
        signals = {"offering_filings_90d": 0, "insider_sale_notices_90d": 0, "late_filings_90d": 0}
        return {"profile": {"name": NAME, "sic": ""}, "articles": [], "signals": signals}

    async def facts(cik: str) -> dict[str, Any]:
        return books()

    e.sec.lookup, e.sec.company, e.sec.facts = lookup, company, facts

    async def start() -> None:
        e.settings.update(
            {
                "reader": {"language": lang},
                "sources": {"google_news": False, "sec_filings": False},
                "analysis": {"debounce_seconds": 0},
                "plan": {"availability": "anytime"},
            }
        )
        wording.use(lang)
        await seed(e, WORDS[lang], model)
        e.settings.update({"trading": {"enabled": True, "standing": True}})

    e.start = start

    @app.get("/test-only/site-shots")
    def marker() -> dict[str, Any]:
        return {"now": util.iso(util.utcnow()), "items": e.planner.pending()}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", choices=WORDS, help="only run the dashboard, in this language")
    parser.add_argument("--port", type=int, default=18190)
    parser.add_argument("--out", type=Path, default=ROOT / "website/assets/shots")
    options = parser.parse_args()
    if options.serve:
        with TemporaryDirectory() as directory:
            app = dashboard(Path(directory), options.port, options.serve)
            uvicorn.run(app, host="127.0.0.1", port=options.port, log_level="warning")
        return
    servers = []
    try:
        for offset, lang in enumerate(WORDS):
            command = [sys.executable, __file__, "--serve", lang, "--port", str(options.port + offset)]
            servers.append(subprocess.Popen(command))
        for offset in range(len(WORDS)):
            address = f"http://127.0.0.1:{options.port + offset}/test-only/site-shots"
            for _ in range(120):
                try:
                    urllib.request.urlopen(address, timeout=2).close()
                    break
                except (urllib.error.URLError, OSError):
                    time.sleep(0.5)
        script = Path(__file__).with_suffix(".js")
        subprocess.run(
            ["node", str(script), str(options.port), ",".join(WORDS), str(options.out)],
            check=True,
            cwd=ROOT / "website",
        )
    finally:
        for server in servers:
            server.terminate()


if __name__ == "__main__":
    main()
