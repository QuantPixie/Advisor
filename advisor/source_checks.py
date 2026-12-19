"""One explicitly requested read of an enabled capability. No broker or secondary sockets."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from . import wording
from .sources import SourceError
from .util import market_day, utcnow

if TYPE_CHECKING:
    from .engine import Engine


def checks(engine: Engine) -> dict[str, Any]:
    """Only active sources can be checked. The caller chooses one task, never a URL or a symbol."""
    connections = engine.connections
    research = engine.research
    active = {
        "market": research.market,
        "history": research.history,
        "intraday": research.intraday,
        "movers": connections.movers,
        "options": research.options_provider,
        "news.rtpr": connections.rtpr,
        "news.google_news": engine.rss if engine.settings["sources"]["google_news"] else None,
        "news.sec_filings": engine.sec if engine.settings["sources"]["sec_filings"] else None,
    }
    active.update({f"news.{feed.name}": feed for feed in engine.newsroom.feeds})
    active.update(
        {
            f"calendar.{source.name}": source
            for source in research.calendar_sources
            if getattr(source, "connected", True)
        }
    )
    return {
        key: source
        for key, source in active.items()
        if source is not None
        and source.name != "demo"
        and (key != "options" or hasattr(source, "option_chain"))
    }


async def check_source(engine: Engine, task: str) -> dict[str, Any]:
    source = checks(engine).get(task)
    if source is None:
        return {"ok": False, "detail": wording.say("所选数据源未连接或不支持此功能")}
    market = engine.research.market
    now, today = utcnow(), market_day()
    symbol = "AAPL"

    async def count() -> int:
        if task == "market":
            quote = (await source.quotes([symbol])).get(symbol)
            return int(bool(quote and quote.get("price")))
        if task == "history":
            rows = await source.daily_bars([symbol], today - timedelta(days=9))
            return len(rows.get(symbol, []))
        if task == "intraday":
            # A 15-minute request works on plans that lack the one-minute entitlement.
            rows = await source.bars([symbol], now - timedelta(days=4), "15m")
            return len(rows.get(symbol, []))
        if task == "movers":
            return sum(len(rows) for rows in (await source.movers(3)).values())
        if task == "options":
            spot = ((await market.quotes([symbol])).get(symbol) or {}).get("price")
            if not spot or source is not checks(engine).get(task) or market is not engine.research.market:
                raise SourceError(source.name, "price unavailable")
            rows = await source.option_chain(
                symbol, spot, expiries=(today, today + timedelta(days=8)), strikes=(spot * 0.98, spot * 1.02)
            )
            return len(rows)
        if task == "news.rtpr":
            return len(await source.recent(symbol, limit=1))
        if task == "news.google_news":
            return len(await source.google_news(symbol, "Apple Inc.", now - timedelta(days=3), 3))
        if task == "news.sec_filings":
            company = await source.lookup(symbol)
            if not company or not company.get("cik") or source is not checks(engine).get(task):
                return 0
            result = await source.company(symbol, company["cik"], now - timedelta(days=90), refresh=True)
            return len(result["articles"])
        if task.startswith("calendar."):
            rows = await source.earnings_dates([symbol], today, today + timedelta(days=90))
            return len(rows.get(symbol, []))
        return len(await source.news([symbol], now - timedelta(days=3), 1))

    result: dict[str, Any] = {"provider": getattr(source, "label", source.name), "task": task}
    try:
        async with asyncio.timeout(35):
            n = await count()
    except SourceError as error:
        # Raw replies can echo URLs or headers. An HTTP status is sufficient here.
        detail = (
            wording.say("请求被拒绝或失败（HTTP {status}），请核对套餐、凭证和额度", status=error.status)
            if error.status
            else wording.say("请求未完成，请检查连接和数据权限")
        )
        result.update(ok=False, detail=detail)
    except TimeoutError:
        result.update(ok=False, detail=wording.say("查询超时"))
    except (KeyError, ValueError, TypeError, OverflowError):
        result.update(ok=False, detail=wording.say("数据源返回的格式无法识别"))
    else:
        result.update(
            ok=bool(n),
            count=n,
            detail=wording.say("收到 {count} 条记录", count=n)
            if n
            else wording.say("请求已完成，测试区间内没有可用记录"),
        )
    if source is not checks(engine).get(task) or (task == "options" and market is not engine.research.market):
        return {"ok": False, "detail": wording.say("数据源已切换，请重新读取")}
    return result
