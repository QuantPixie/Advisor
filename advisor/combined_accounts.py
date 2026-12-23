"""On-demand display only. No broker is attached to Research or shared with the desk."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from . import riskbook, wording
from .analytics import stress
from .sources import Http
from .sources.alpaca import Alpaca
from .sources.tradier import Tradier
from .store import Store
from .util import finite, iso, market_day, parse_iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

SECTION = "read_accounts"
MAX_ACCOUNTS = 5
FRESH = timedelta(minutes=5)


class Reader:
    """Bind only reads. Neither this handle nor its provider enters Connections.wired."""

    __slots__ = ("__account", "__options", "__positions")

    def __init__(self, http: Http, saved: dict):
        provider = (
            Alpaca(http, saved["key"], saved["secret"])
            if saved["provider"] == "alpaca"
            else Tradier(http, saved["secret"], saved["key"])
        )
        self.__account = provider.account
        self.__positions = provider.positions
        self.__options = provider.held_options

    async def read(self) -> tuple[dict, list, list, str] | None:
        try:
            async with asyncio.timeout(15):
                account = await self.__account()
                positions = await self.__positions()
                return account, positions, self.__options(), iso(utcnow())
        except Exception:
            # Never forward provider messages or include a credential in an error.
            return None


def accounts(store: Store) -> dict:
    return store.load_settings().get(SECTION, {})


def listed(saved: dict) -> list[dict]:
    return [{"id": key, "provider": row["provider"], "label": row["label"]} for key, row in saved.items()]


def add(store: Store, body: dict) -> None:
    saved = accounts(store)
    fields = {k: v.strip() for k, v in body.items() if isinstance(v, str)}
    provider = fields.get("provider")
    label = fields.get("label", "")
    if (
        len(saved) >= MAX_ACCOUNTS
        or provider not in ("alpaca", "tradier")
        or not 1 <= len(label) <= 40
        or any(row["label"] == label for row in saved.values())
        or any(len(fields.get(k, "")) > 1024 for k in ("key", "secret"))
        or not fields.get("secret")
        or any(c.isspace() for c in fields["secret"] + fields.get("key", ""))
        or (provider == "alpaca" and not fields.get("key"))
        or any(v and v in label for v in (fields.get("key"), fields["secret"]))
    ):
        raise ValueError(wording.say("请核对账户别名和凭据。别名不能重复，最多添加 5 个只读账户。"))
    saved[uuid4().hex] = {
        "provider": provider,
        "label": label,
        "key": fields.get("key", ""),
        "secret": fields["secret"],
    }
    store.save_settings(SECTION, saved)


def remove(store: Store, key: str) -> None:
    saved = accounts(store)
    if key in saved:
        del saved[key]
        store.save_settings(SECTION, saved)


async def combined(engine: Engine) -> dict[str, Any]:
    saved = accounts(engine.store)
    if not saved:
        return {"accounts": []}
    research = engine.research
    broker = research.broker
    answers = await asyncio.gather(*(Reader(engine.http, row).read() for row in saved.values()))
    if saved != accounts(engine.store) or broker is not research.broker:
        raise ValueError(wording.say("账户已更换，请重新读取。"))
    primary = research.account or {}
    inputs = [
        (
            primary,
            list(research.holdings.values()),
            [o for group in research.option_holdings.values() for o in group],
            research.account_as_of,
        ),
        *answers,
    ]
    members = [
        {"id": "", "provider": getattr(broker, "name", ""), "label": wording.say("交易账户")},
        *listed(saved),
    ]
    seen = set()
    equity = 0.0
    lines = []
    holdings: dict[str, float] = defaultdict(float)
    contracts: dict[str, float] = defaultdict(float)
    for member, answer in zip(members, inputs, strict=True):
        main = not member["id"]
        account, positions, options, at = answer or ({}, [], [], None)
        identity = (member["provider"], account.get("paper"), account.get("id"))
        worth = finite(account.get("equity"))
        member.update(as_of=at, paper=account.get("paper"), status="unavailable")
        if (
            not account.get("id")
            or not at
            or worth is None
            or account.get("currency", "USD") != "USD"
            or (main and ("account" in research.errors or not broker))
        ):
            continue
        if not timedelta(0) <= utcnow() - parse_iso(at) < FRESH:
            member["status"] = "stale"
            continue
        if identity in seen:
            member["status"] = "duplicate"
            continue
        if (main and research.account_mode == "simulated") or (
            primary and account.get("paper") != primary.get("paper")
        ):
            member["status"] = "mode"
            continue
        seen.add(identity)
        member.update(status="ok", equity=worth)
        equity += worth
        own = {}
        for position in positions:
            symbol = position["symbol"]
            holdings[symbol] += float(position["shares"])
            own[symbol] = {
                "symbol": symbol,
                "shares": position["shares"],
                "price": position.get("price"),
                "options": [],
            }
        for option in options:
            symbol = option["underlying"]
            contracts[option["contract"]] += option["contracts"]
            own.setdefault(
                symbol,
                {"symbol": symbol, "price": (research.quote(symbol) or {}).get("price"), "options": []},
            )["options"].append(option)
        if main:
            # Preserve the main account's stops and commitments. Never attach its stop to another holding.
            lines.extend(riskbook.lines(engine.planner, research, engine.store))
        else:
            lines.extend(own.values())
    report = stress.portfolio(
        lines,
        equity=equity,
        budget_pct=float(engine.settings["plan"]["risk_budget_pct"]),
        today=market_day(),
        policy=engine.settings["tuning"],
    )
    all_read = all(row["status"] == "ok" for row in members)
    complete = all_read and not report["budget"]["incomplete"]
    return {
        "accounts": members,
        "complete": complete,
        "expires": min(
            (iso(parse_iso(row["as_of"]) + FRESH) for row in members if row["status"] == "ok"), default=None
        ),
        "equity": round(equity, 2) if all_read else None,
        "positions": dict(sorted(holdings.items())) if all_read else None,
        "contracts": dict(sorted(contracts.items())) if all_read else None,
        "stress": report["total"] if complete else None,
        "missing": [row["said"] for row in report["missing"] if row["what"] != "stop"],
        "drop": engine.settings["tuning"]["stress_unstopped_pct"],
    }
