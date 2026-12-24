"""Find comparison symbols from public sources; market data, not the model, validates their history.

The peers are what the stock is read beside, to tell its own moves from its group's: direct
competitors where there are listed ones, and companies of the same theme or chain of supply where
there are too few - each marked with its kind and the business it shares. The sector ETF comes from
the SIC table's funds, the theme ETF from ``THEMES``; the reader's own hint steers the search and
changes none of the rules a choice must pass.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from . import wording
from .analytics.peers import MARKET_ETFS, SECTORS, THEMES, TICKER, fresh
from .research import BENCHMARK
from .util import market_day

if TYPE_CHECKING:
    from .llm import LLM
    from .research import Research

FUNDS = frozenset(etf for _, _, etf in SECTORS)
HINT_CHARS = 500  # what the reader may ask of a search, at most
BACKGROUND_CHARS = 1200  # of the stock's background brief, handed on to set the search's direction


class Candidate(BaseModel):
    symbol: str
    reason: str
    url: str


class Peer(Candidate):
    kind: Literal["direct", "theme"] = Field(
        description=(
            "direct: a direct competitor / theme: in the same theme or the same supply chain, with business "
            "that really overlaps"
        )
    )


class Comparisons(BaseModel):
    peers: list[Peer] = Field(
        description=(
            "At most eight companies, direct competitors first; an empty list when the evidence is not enough"
        )
    )
    sector_etf: Candidate | None = Field(
        description=(
            "The sector ETF closest to the main business; null when it is not needed or the evidence is not "
            "enough"
        )
    )
    theme_etf: Candidate | None = Field(
        description=(
            "The thematic ETF closest to the company's theme; null when it is not needed, none is close, or "
            "the evidence is not enough"
        )
    )
    shortfall: str = Field(
        description=(
            "When needed asks for peers and fewer than three were found, or an ETF it asks for is left "
            "empty, explain why in one sentence. Do not mention fields that are not in needed. An empty "
            "string when everything was found"
        )
    )


@dataclass
class Discovery:
    """What a search found, field by field, and what fell short with the reason."""

    chosen: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    short: dict[str, dict[str, str]] = field(default_factory=dict)


def _evidence(item: Candidate, pages: set[str]) -> dict[str, str] | None:
    symbol, reason, url = item.symbol.strip().upper(), item.reason.strip(), item.url.strip()
    if not TICKER.fullmatch(symbol) or not reason or len(url) > 1500 or url not in pages:
        return None
    try:
        address = urlsplit(url)
        host = (address.hostname or "").lower().rstrip(".")
        if (
            address.scheme != "https"
            or not host
            or address.username is not None
            or address.port not in (None, 443)
            or host == "duodecimal.capital"
            or host.endswith(".duodecimal.capital")
        ):
            return None
    except ValueError:
        return None
    return {"symbol": symbol, "reason": reason[: wording.room(280)], "url": url}


def material(watch: dict[str, Any], fields: list[str], context: dict[str, Any]) -> str:
    """What the model is given: the stock, what to look for, the funds it may choose among, what is
    known of the business, and the reader's hint where they wrote one."""
    given: dict[str, Any] = {"symbol": watch["symbol"], "name": watch["name"], "needed": fields}
    if context.get("industry"):
        given["sec_industry"] = context["industry"]
    if background := (context.get("background") or "").strip():
        given["background"] = background[: wording.room(BACKGROUND_CHARS)]
    if hint := (watch.get("comparison_hint") or "").strip():
        given["reader_hint"] = hint[:HINT_CHARS]
    if "peers" in fields and (current := context.get("peers")):
        given["peers_found_before"] = current
    if "sector_etf" in fields:
        given["sector_etf_candidates"] = sorted(FUNDS)
    if "theme_etf" in fields:
        given["theme_etf_candidates"] = [
            {"symbol": symbol, "covers": covers} for symbol, covers in THEMES.items()
        ]
    return json.dumps(given, ensure_ascii=False)


async def discover(
    watch: dict[str, Any],
    fields: list[str],
    llm: LLM,
    research: Research,
    context: dict[str, Any] | None = None,
) -> Discovery:
    symbol = watch["symbol"]
    context = context or {}
    if context.get("fund"):
        # A fund holds its group: it is read beside the market, and has no peers or sector of its own.
        return Discovery(short={name: {"outcome": "fund"} for name in fields})
    found, receipt = await llm.answer(Comparisons, user=material(watch, fields, context), task="comparison")
    pages = set(receipt.pages_read)
    shortfall = found.shortfall.strip()[: wording.room(280)]
    kept: dict[str, list[dict[str, str]]] = {}
    if "peers" in fields:
        # Do not compare an issuer with itself across share classes.
        excluded = {symbol.split(".")[0].split("-")[0], *FUNDS, *THEMES, *MARKET_ETFS}
        for candidate in found.peers[: research.policy()["peer_max_count"]]:
            entry = _evidence(candidate, pages)
            if entry and (root := entry["symbol"].split(".")[0].split("-")[0]) not in excluded:
                kept.setdefault("peers", []).append(entry | {"kind": candidate.kind})
                excluded.add(root)
    for name, allowed in (("sector_etf", FUNDS), ("theme_etf", frozenset(THEMES))):
        chosen = getattr(found, name)
        if (
            name in fields
            and chosen
            and (entry := _evidence(chosen, pages))
            and entry["symbol"] in allowed - {symbol}
        ):
            kept[name] = [entry]
    verified: dict[str, list[dict[str, str]]] = {}
    if kept:
        names = [item["symbol"] for choices in kept.values() for item in choices]
        bars = await research.reference_bars([BENCHMARK, *names])
        market = bars.get(BENCHMARK) or []
        if market and fresh(last := market[-1][0], market_day()):
            verified = {
                name: listed
                for name, choices in kept.items()
                if (
                    listed := [
                        item
                        for item in choices
                        if len(series := bars.get(item["symbol"]) or []) >= 2 and series[-1][0] == last
                    ]
                )
            }
    found_out = Discovery(chosen=verified)
    for name in fields:
        if name not in verified:
            found_out.short[name] = {"outcome": "insufficient", "note": shortfall}
        elif name == "peers" and len(verified[name]) < research.policy()["peer_min_count"]:
            # Fewer than a group: kept for the reader to add to, and looked for again in a few days.
            found_out.short[name] = {"outcome": "partial", "note": shortfall}
    return found_out
