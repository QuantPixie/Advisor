"""Local, disposable dashboard for long-card.mjs and for looking at the long-term action card.

A stand-in broker, a fake model and temporary data: no background loops, no real broker, no external
calls. Run ``uv run python tests/browser/long_card_demo.py 18172`` and sign in with the password ``demo``.
"""

import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import FakeLLM
from test_checkpoint_reviews import QUOTE, bundle, reading
from test_position_reviews import drain, normal
from test_service import Broker, asking, connect, planned, priced, resting

import advisor.alert_calendar
import advisor.planner
from advisor import wording
from advisor.api import create_app
from advisor.config import Config
from advisor.settings import ENV_OVERRIDES
from advisor.sources import SourceError
from advisor.util import MARKET_TZ, iso, utcnow

PASSWORD = "demo"
HELD = {"NVDA": 5.0}  # fewer shares than the plan wants: there is still a tranche to buy


class DemoBroker(Broker):
    """The tests' stand-in broker, with each position worth what its shares are."""

    async def positions(self) -> list[dict]:
        rows = await super().positions()
        return [row | {"market_value": round(row["price"] * row["shares"], 2)} for row in rows]


async def seed(e: Any, broker: DemoBroker) -> None:
    """NVDA: a tranche that has come due, a stop and a target nothing stands ready for, an event ahead
    with a sale one of its outcomes calls for. AAPL: a plan of buys that only wait."""
    e.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    e.store.add_watch("AAPL", "APPLE INC", None)
    connect(e, broker)
    await e.research.refresh_quotes(["NVDA", "AAPL"])
    await e.research.refresh_portfolio()
    due = (utcnow() + timedelta(days=5)).astimezone(MARKET_TZ).replace(second=0, microsecond=0)
    results = asking(
        f"{due:%Y-%m-%d %H:%M}",
        "季度财报",
        "数据中心收入是否高于公司指引？",
        "按计划继续分批买入",
        "卖出一半持仓，等下一次指引",
        id="e1",
    )
    sale = {"kind": "sell", "price": None, "sell_pct": 50, "basis": "touch", "why": "指引落空，先降一半"}
    price = e.research.quote("NVDA")["price"]
    e.llm.reply = planned(price, [results], exits=[sale | {"after": ["e1.b"], "until": []}])
    advisory = await e.analyst.analyse(
        e.store.watch("NVDA"), trigger="manual", news_ids=[], availability=e.planner.availability()
    )
    e.llm.reply = planned(e.research.quote("AAPL")["price"])
    await e.analyst.analyse(
        e.store.watch("AAPL"), trigger="manual", news_ids=[], availability=e.planner.availability()
    )
    first = advisory["analysis"]["plan"]["entries"][0]["price"]
    priced(e, first - 0.01)  # the first tranche's price comes: the reader is told
    await e.planner.watch(["NVDA"])


def dashboard(path: Path, port: int) -> Any:
    for name in ENV_OVERRIDES.values():
        os.environ.pop(name, None)
    advisor.planner.is_market_open = lambda: True  # a line is judged whatever the hour this runs at
    advisor.alert_calendar.day_off = lambda day: False  # the fixture simulates a trading day
    cfg = Config("127.0.0.1", port, path, PASSWORD, f"http://127.0.0.1:{port}", demo=True)
    app = create_app(cfg)
    e = app.state.engine
    # The demo's prices with a real service's desk: the orders these pages place go to the stand-in.
    e.planner.execute.__self__._demo = False
    fake = FakeLLM()
    e.llm = e.newsroom._llm = e.analyst._llm = e.dossier._llm = fake
    e.planner._llm = e.discussion._llm = fake
    broker = DemoBroker()
    broker.shares = dict(HELD)

    async def lookup(symbol: str) -> dict[str, str] | None:
        return {"cik": "0000000001", "name": "NVIDIA CORP"} if symbol == "NVDA" else None

    async def offline(*_: Any, **__: Any) -> Any:
        raise SourceError("sec", "offline in the demo", 503)

    e.sec.lookup, e.sec.company, e.sec.facts = lookup, offline, offline

    async def start() -> None:  # in place of the service's loops: the fixture, written on the app's own loop
        e.settings.update(
            {
                "sources": {"google_news": False, "sec_filings": False},
                "analysis": {"debounce_seconds": 0},
                "plan": {"availability": "anytime"},
            }
        )
        await seed(e, broker)
        e.settings.update({"trading": {"enabled": True, "standing": True, "standing_on_model": True}})

    e.start = start

    @app.post("/test-only/pick")
    async def pick() -> dict:
        # This fixture adds a research-only idea, never a watch or a position.
        news = {
            "source": "example",
            "publisher": "Example Wire",
            "symbols": ["XMPL"],
            "published_at": iso(utcnow() - timedelta(hours=2)),
            "url": "https://example.org/xmpl/new-order",
            "title": "XMPL announces a new supply agreement",
        }
        e.connections.movers = broker
        broker.movers = AsyncMock(return_value={"most_active": [{"symbol": "XMPL"}]})
        quotes = await DemoBroker.quotes(broker, ["XMPL"])
        quotes["XMPL"]["as_of"] = iso(utcnow())
        broker.quotes = AsyncMock(return_value=quotes)
        other = news | {
            "title": "XMPL previously warned of supply delays",
            "url": "https://example.org/xmpl/delays",
            "published_at": iso(utcnow() - timedelta(days=2)),
        }
        e.newsroom.headlines = AsyncMock(return_value=[news, other])
        zh = wording.language() == "zh"
        fake.shortlist = {
            "picks": [
                {
                    "symbol": "XMPL",
                    "additional_shares": 0,
                    "source_ref": "XMPL:1",
                    "reason": "新供货合同可能带来增量订单，尚需核对交付条款。"
                    if zh
                    else "The supply agreement could add orders. Check the delivery terms.",
                    "invalidation": "客户取消供货合同，或公司宣布交付延期。"
                    if zh
                    else "The customer cancels the agreement or the company delays deliveries.",
                }
            ]
        }
        return {"isolated": True}

    @app.post("/test-only/end-pick")
    async def end_pick() -> dict:
        fake.shortlist = None
        e.connections.movers = None
        del broker.quotes, broker.movers, e.newsroom.headlines
        return {"isolated": True}

    @app.post("/test-only/price")
    async def move(body: dict[str, Any]) -> dict[str, Any]:
        """The market trades NVDA at this price, and the plan's lines are judged against it."""
        priced(e, float(body["price"]))
        await e.planner.watch(["NVDA"])
        return {"price": e.research.quote("NVDA")["price"]}

    @app.post("/test-only/trading")
    async def switch(body: dict[str, Any]) -> dict[str, Any]:
        e.settings.update({"trading": body})
        e.hub.publish("settings", {"sections": ["trading"]})
        return dict(e.settings["trading"])

    @app.post("/test-only/stock-alert")
    async def stock_alert() -> dict[str, str]:
        symbol = next(iter(HELD))
        await e.raise_alert(level="info", title="Example", body="Stock update", symbol=symbol)
        return {"symbol": symbol}

    @app.post("/test-only/holiday-alert")
    async def holiday_alert() -> dict[str, Any]:
        with patch("advisor.alert_calendar.day_off", return_value=True):
            return await e.raise_alert(
                level="urgent", title="Holiday example", body="Check the feed", symbol="NVDA", prompt=True
            )

    @app.get("/test-only/long-card")
    def marker() -> dict[str, bool]:
        return {"isolated": True}

    @app.post("/test-only/split")
    async def split() -> dict[str, bool]:
        plan = e.store.latest_advisory("NVDA")
        return {"paused": bool(e.store.pause_for_split("NVDA", plan["id"], "Example split"))}

    @app.post("/test-only/checkpoint")
    async def checkpoint() -> dict[str, Any]:
        """A scheduled check could not settle the question. Existing approvals are still on file."""
        plan_id = e.store.latest_advisory("NVDA")["id"]
        e.store.mark_step(
            plan_id,
            "NVDA",
            "c1",
            status="due",
            verdict={"by": "模型", "answer": "unclear", "reasoning": "请对照原报告中的收入和指引。"},
        )
        e.hub.publish("plan", {"symbol": "NVDA"})
        return await e.raise_alert(
            symbol="NVDA",
            advisory_id=plan_id,
            plan_step="c1",
            prompt=True,
            level="plan",
            title="季度财报等待人工核对",
            body="请确认数据中心收入是否高于指引。",
        )

    @app.post("/test-only/watch")
    async def sign_over(body: dict[str, Any]) -> dict[str, Any]:
        """An event of NVDA's plan signed over to an announcement, as the desk files it once the
        reader has confirmed one; or, with ``end``, that watch taken back."""
        if body.get("end"):
            ended = e.store.stop_event_watch(int(body["end"]), "revoked", "test")
            e.hub.publish("plan", {"symbol": "NVDA"})
            return {"ended": ended}
        advisory = e.store.latest_advisory("NVDA")
        account = await broker.account()
        spec = {"cik": 1, "form": "8-K", "period": "", "due": "2099-01-01"}
        record = {"symbol": "NVDA", "advisory_id": advisory["id"], "event_id": body["event"]}
        record |= {"account_id": account["id"], "paper": True, "source": "sec_event", "spec": spec}
        record |= {"spec_key": json.dumps(spec, sort_keys=True), "what": "季度财报", "outcomes": []}
        record |= {"expires_at": "2099-01-01T00:00:00Z", "sessions": "regular", "fresh_seconds": 600}
        watch_id = e.store.add_event_watch(record, {})
        e.hub.publish("plan", {"symbol": "NVDA"})
        return {"id": watch_id}

    @app.get("/test-only/broker")
    async def sent() -> dict[str, Any]:
        """What reached the stand-in broker: the one place an order can be seen to have gone."""
        return {"sent": broker.sent, "standing": e.store.standing("NVDA"), "shares": broker.shares}

    @app.post("/test-only/review")
    async def review(body: dict[str, str]) -> dict:
        """Exercise completed and incomplete readings behind the ordinary authenticated dashboard."""
        from advisor.analytics.disclosures import Bundle

        mode = body["mode"]
        current = e.store.latest_advisory("NVDA")
        analysis = current["analysis"]
        e.planner.reviews = e.reviews
        broker.shares["NVDA"], broker.last_trade = 100.0, 111.0
        broker.working = []
        if mode == "orders":
            order = resting("11111111-1111-4111-8111-111111111111", "buy", "limit", 18, limit=90)
            broker.working = [order | {"filled": 10, "status": "partially_filled"}]
        await e.research.refresh_portfolio()
        await e.research.refresh_quotes(["NVDA"])
        now = utcnow()
        if mode == "split":
            analysis["plan"] = normal(summary="人工核对交易仓与底仓。按届时持仓逐档减仓，其余作为底仓。")
            aid = e.store.add_advisory(current)
            await e.planner.watch(["NVDA"])
            await drain(e)
        elif mode in ("asked", "beside", "ended"):
            # A close at a price whose consequences the plan leaves to the reader. "beside": with another
            # condition next to it, and every share in a sale that is already working. "ended": by
            # another event, before they have answered.
            from test_price_asks import ends_with, question

            point = question(what="收盘跌至115美元或以下", question="收盘价不高于115美元时，是否退出？")
            for outcome in point["outcomes"]:
                outcome.update({k: outcome[k].replace("50美元", "115美元") for k in ("evidence", "then")})
            order = resting("22222222-2222-4222-8222-222222222222", "buy", "limit", 5, limit=100)
            if mode == "beside":
                point["outcomes"][0]["evidence"] += "同时市场未同步下跌。"
                order = resting("33333333-3333-4333-8333-333333333333", "sell", "limit", 100, limit=130)
            broker.working = [order | {"status": "new"}]
            e.research.history.regular_closes = AsyncMock(return_value=[])
            await e.research.refresh_portfolio()
            others = []
            if mode == "ended":
                until, other = ends_with("c2.a")
                point["when"], others = until["when"], [other]
            analysis["plan"] = normal([]) | {"checkpoints": [point, *others]}
            aid = e.store.add_advisory(current)
            advisory, table = e.planner._current("NVDA")
            asks = e.reviews.asks
            reading_ = {"price": 111.0, "at": iso(now), "day": f"{now:%Y-%m-%d}", "source": "Example"}
            step = table["checkpoints"][0]
            asks.observe(advisory, step, asks.rule(advisory, step), now, reading_)
            if others:
                e.planner.resolve("NVDA", "c2", "a")
        elif mode == "warned":
            # A price to review the holding at, with no quantity to sell.
            from test_position_reviews import DOWN

            why = "跌破前期低点后重新评估持仓"
            analysis["plan"] = normal([DOWN | {"price": 115, "basis": "touch", "why": why}])
            aid = e.store.add_advisory(current)
            await e.planner.watch(["NVDA"])
            await drain(e)
        elif mode == "quarter":
            from test_quarter_checks import filings, margin_question

            from advisor.analytics import quarterly

            point = margin_question()
            analysis["plan"] = normal([]) | {"checkpoints": [point]}
            aid = e.store.add_advisory(current)
            e.store.schedule_review(aid, "c1", issuer="NVDA", fiscal_period="", review_at=now)
            raw, reports, accepted = filings()
            rule = quarterly.requirement(point)
            rows = quarterly.pair(raw, reports, rule, accepted)
            docs = Bundle("NVDA")
            docs.readings["quarter_checks"] = quarterly.conclude(
                rule, [{"symbol": "NVDA", "cik": "12345", "quarters": rows}]
            )
            e.reviews.reader.gather = AsyncMock(return_value=docs)
            await e.reviews.review(e.store.event_reviews(aid)["c1"], now)
        else:
            later = (now + timedelta(days=1)).astimezone(MARKET_TZ)
            question = asking(
                f"{later:%Y-%m-%d %H:%M}",
                "模拟季度财报",
                "公司是否预计需求走强？",
                "保留现有仓位，等下一份订单数据再决定是否加仓。",
                "暂停加仓。",
                id="e1",
            )
            written = normal([], events=[question], summary="等公司业绩稿确认下一季度的需求。")
            point = written["checkpoints"][0]
            point["when"] = "业绩稿发布后必须人工复核"
            point["outcomes"][0].update(label="需求走强", evidence="业绩稿明确预计需求走强。")
            point["outcomes"][1].update(label="需求不变", evidence="业绩稿明确预计需求不变。")
            if mode in ("transcript", "closing"):
                written["stop"] = {"id": "s1", "price": 80, "basis": "close", "why": "按正式收盘价核对"}
                point["outcomes"][0]["then"] = "若未触发收盘止损，保留现有仓位。"
            analysis["plan"] = written
            aid = e.store.add_advisory(current)
            e.store.schedule_review(aid, "c1", issuer="NVDA", fiscal_period="2031Q1", review_at=now)
            docs = bundle(QUOTE, "NVDA") if mode != "gap" else Bundle("NVDA", "2031Q1")
            if mode == "gap":
                docs.gaps.append("业绩稿已发布，尚未取得本季度主场电话会问答原文。")
            elif mode == "transcript":
                from test_disclosure_evidence import CALL

                docs.add(
                    "call",
                    "Stock Analysis · Quartr",
                    CALL.replace("Yes.", "We see stronger demand."),
                    third_party=True,
                    day="2031-01-02",
                    release_day="2031-01-02",
                    turns=5,
                    qa_rounds=1,
                    url="https://example.invalid/transcript/",
                )
                docs.finish(point)
            e.reviews.reader.gather = AsyncMock(return_value=docs)
            e.llm.structured = AsyncMock(
                return_value=reading().model_copy(
                    update={
                        "reasoning": "公司在本季业绩稿中明确预计，下一季度需求将增强。",
                    }
                )
            )
            if mode == "transcript":
                from advisor.checkpoint_reviews import Quotation

                e.llm.structured.return_value.quotations.append(
                    Quotation(ref="D2", quote="We see stronger demand.")
                )
            check = {
                "status": "clear",
                "source": "Alpaca SIP",
                "sessions": 3,
                "last": "2031-01-03",
                "last_close": 110,
                "low": 95,
                "low_day": "2031-01-02",
            }
            with patch.object(e.reviews.stops, "_measure", AsyncMock(return_value=check)):
                await e.reviews.review(e.store.event_reviews(aid)["c1"], now)
        return {"id": aid, "items": e.planner.pending()}

    return app


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        port = int(sys.argv[1])
        uvicorn.run(dashboard(Path(directory), port), host="127.0.0.1", port=port, log_level="warning")
