"""On-demand ranking and conservative position suggestions. No watch, plan or order writes."""

from __future__ import annotations

import json
import math
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field

from . import wording
from .analytics import cite
from .analytics import plan as rules
from .engine import SYMBOL_PATTERN, Engine
from .schemas import BULLISHNESS
from .sources import SourceError
from .util import finite, iso, parse_iso, utcnow


class Pick(BaseModel):
    symbol: str
    additional_shares: int = Field(strict=True)
    reason: str


class Shortlist(BaseModel):
    picks: list[Pick]


def _recent(stamp: str | None, age: timedelta) -> bool:
    try:
        return stamp is not None and timedelta(seconds=-30) <= utcnow() - parse_iso(stamp) <= age
    except (TypeError, ValueError):
        return False


def _candidate(engine: Engine, watch: dict[str, Any], quote: dict) -> dict[str, Any]:
    """Give the model a per-symbol bound derived here. A new idea is research-only."""
    symbol = watch["symbol"]
    row = {
        "symbol": symbol,
        "price": finite(quote.get("price")),
        "as_of": quote.get("as_of"),
        "change_pct": finite(quote.get("change_pct")),
        "max_add": 0,
        "watched": bool(watch.get("added_at")),
    }
    if not row["watched"]:
        return row
    advisory = engine.store.latest_advisory(symbol)
    table = engine.planner.table(advisory)
    research = engine.research
    if not table or not advisory or advisory["context"]["data_mode"] != research.data_mode:
        return row
    position = research.position(watch, row["price"]) or {}
    held = finite(position.get("shares", 0))
    states = engine.store.plan_states(advisory["id"])
    remaining = [
        entry
        for entry in table["entries"]
        if states.get(entry["id"], {}).get("status") not in ("done", "skipped")
    ]
    stop = finite((table.get("stop") or {}).get("price"))
    price = row["price"]
    levels = [finite(entry["price"] if entry["price"] is not None else price) for entry in remaining]
    cap = finite(advisory["analysis"].get("position_cap_pct"))
    row.update(
        advisory_id=advisory["id"],
        plan_date=advisory["created_at"],
        stance=advisory["stance"],
        headline=cite.plain(advisory["headline"])[: wording.room(260)],
        summary=cite.plain(table.get("summary") or "")[: wording.room(360)],
        conviction=advisory["conviction"],
        held=held,
        cap_pct=cap,
        stop=stop,
        levels=levels,
        reserved=table["reserved_shares"],
    )
    account = research.account or {}
    equity = finite(account.get("equity"))
    cash = finite(account.get("cash"))
    power = finite(account.get("buying_power"))
    if (
        not all(n is not None and n > 0 for n in (equity, cash, power, cap, price, stop))
        or not _recent(quote.get("as_of"), timedelta(days=4))
        or not _recent(research.account_as_of, timedelta(minutes=10))
        or research.working is None
        or not _recent(research.working_as_of, timedelta(minutes=10))
        or held is None
        or held < 0
        or price <= stop
        or not levels
        or any(level is None or level <= stop for level in levels)
        or BULLISHNESS.get(advisory["stance"], 0) <= 0
        or rules.spoken(table, states)
        or table["reserved_shares"] != 0
        or any(rules.in_options(advisory.get("plan_ways"), entry["id"]) for entry in remaining)
        or any(order["symbol"] == symbol for order in research.working)
        or research.option_holdings.get(symbol)
    ):
        return row
    # Price every additional share at the most expensive entry or current price, whichever is higher.
    worst = max(price, *levels)
    room = equity * cap / 100 - max(held * price, finite(position.get("market_value")) or 0)
    loss_room = equity * float(engine.settings["plan"]["risk_budget_pct"]) / 100 - held * (price - stop)
    row["max_add"] = max(
        0, math.floor(min(room / worst, cash / worst, power / worst, loss_room / (worst - stop)))
    )
    row["worst"] = worst
    return row


async def _pool(engine: Engine, symbol: str) -> tuple[dict[str, dict], str]:
    watchlist = {watch["symbol"]: watch for watch in engine.store.watchlist()}
    symbols = [symbol] if symbol else list(watchlist)
    source = ""
    if not symbol:
        provider = engine.connections.movers
        if hasattr(provider, "movers") and engine.research.data_mode == "live":
            try:
                movers = await provider.movers()
            except SourceError:
                movers = {}
            if provider is not engine.connections.movers:
                raise ValueError(wording.say("数据源已切换，请重新读取"))
            for key in ("most_active", "gainers", "losers"):
                for item in movers.get(key, [])[:10]:
                    ticker = item.get("symbol")
                    if isinstance(ticker, str) and SYMBOL_PATTERN.fullmatch(ticker) and ticker not in symbols:
                        symbols.append(ticker)
                        source = provider.label
    quotes = await engine.research.reference_quotes(symbols)
    pool = {}
    for ticker in symbols:
        row = _candidate(engine, watchlist.get(ticker, {"symbol": ticker}), quotes.get(ticker, {}))
        if row.get("advisory_id") or (row.get("price") or 0) > 0:
            pool[ticker] = row
    return pool, source


async def suggest(engine: Engine, symbol: str = "", advisory_id: int | None = None) -> dict[str, Any]:
    """The model selects a subset of known symbols. Revalidate against current limits after the call."""

    def context():
        account = engine.research.account or {}
        return (engine.research.market, engine.research.broker, account.get("id"), account.get("paper"))

    def changed():
        return ValueError(wording.say("账户或计划已经变化，请重新获取建议。"))

    before = context()
    pool, source = await _pool(engine, symbol)
    if before != context() or (advisory_id and pool.get(symbol, {}).get("advisory_id") != advisory_id):
        raise changed()
    if not pool:
        raise ValueError(wording.say("暂时没有可比较的计划或行情，请先接入行情或添加自选股。"))
    data = {
        "mode": engine.research.data_mode,
        "as_of": iso(utcnow()),
        "movers": source,
        "candidates": list(pool.values()),
    }
    answer, receipt = await engine.llm.answer(
        Shortlist, task="allocation", research=False, user=json.dumps(data, ensure_ascii=False, default=str)
    )
    if before != context():
        raise changed()
    refreshed = await engine.research.reference_quotes(
        list(dict.fromkeys(pick.symbol for pick in answer.picks if pick.symbol in pool))
    )
    if before != context():
        raise changed()
    picks = []
    seen: set[str] = set()
    account = engine.research.account or {}
    available = min(finite(account.get(key)) or 0 for key in ("cash", "buying_power"))
    for selection in answer.picks:
        ticker = selection.symbol
        if (
            ticker not in pool
            or ticker in seen
            or not selection.reason.strip()
            or selection.additional_shares < 0
        ):
            continue
        row = pool[ticker]
        watch = engine.store.watch(ticker)
        if bool(watch) != row["watched"]:
            raise changed()
        add = 0
        if watch and row.get("advisory_id"):
            current = _candidate(engine, watch, refreshed.get(ticker, {}))
            if any(row.get(key) != current.get(key) for key in ("advisory_id", "held", "reserved", "levels")):
                raise changed()
            if row["max_add"] and current["max_add"] and available > 0:
                worst = max(row["worst"], current["worst"])
                add = min(
                    selection.additional_shares,
                    row["max_add"],
                    current["max_add"],
                    math.floor(available / worst),
                )
                available -= worst * add
        target = math.ceil(row["held"] + add) if add else None
        if target and target > rules.MAX_SAFE_SHARES:
            continue
        seen.add(ticker)
        picks.append(
            {
                "symbol": ticker,
                "watched": row["watched"],
                "advisory_id": row.get("advisory_id"),
                "additional_shares": add,
                "target_shares": target,
                "held": row.get("held"),
                "limited": add < selection.additional_shares,
                "max_add": row["max_add"],
                "price": row["price"],
                "as_of": row["as_of"],
                "reason": selection.reason.strip()[: wording.room(480)],
            }
        )
        if len(picks) == 3:
            break
    return {
        "picks": picks,
        "model": receipt.model,
        "compared": len(pool),
        "movers": source,
        "at": data["as_of"],
    }
