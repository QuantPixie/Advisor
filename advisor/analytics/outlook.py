"""Ex ante research checks. Nothing here confirms an event, changes a plan or calls the desk."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from .. import fact_history
from ..util import finite, iso, market_day, parse_iso
from . import pagecheck, quote_basis, track

VERSION = 1
HORIZON = 5
COVERAGE = 80
BANDS = ("beat_pct", "low_pp", "expected_pp", "high_pp", "stock_low_pct", "stock_high_pct")
_ACCESSION = re.compile(r"(?<!\d)(\d{10})-?(\d{2})-?(\d{6})(?!\d)")
_UNCERTAIN = re.compile(
    r"\b(?:denies|denied|rumou?rs?|weighs|speculation|could|considers|unconfirmed)\b|传闻|传言|否认|未经证实|考虑",
    re.I,
)
_MATERIAL = re.compile(
    r"merger agreement|definitive agreement|acquisition agreement|deal termination|"
    r"\bNT 10[- ]?[QK]\b|delisting notice|license revocation|debt default|"
    r"并购协议|收购协议|终止交易|退市通知|吊销许可|债务违约|延迟披露|推迟提交|迟报",
    re.I,
)
_RISKS = {
    "deal": re.compile(
        r"\bmerger\b|acquisition agreement|takeover bid|deal termination|收购协议|并购|终止交易", re.I
    ),
    "filing": re.compile(r"\bNT 10[- ]?[QK]\b|late filing|delay(?:ed)? filing|延迟披露|推迟提交|迟报", re.I),
    "regulatory": re.compile(
        r"\bsanctions?\b|license revocation|delisting notice|制裁|吊销许可|退市通知", re.I
    ),
    "financing": re.compile(
        r"going concern|debt default|liquidity shortfall|持续经营疑虑|债务违约|流动性缺口", re.I
    ),
    "governance": re.compile(r"auditor resign|accounting probe|审计师辞职|审计机构辞任|会计调查", re.I),
    "controls": re.compile(r"material weakness|restatement of financial|重大缺陷|财务重述", re.I),
}


def sentences(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for item in value if isinstance(value, list) else value.values():
            yield from sentences(item)


def origin(item: dict) -> str:
    """Collapse an EDGAR filing, its index and exhibits. Other URLs do not prove independence."""
    url = item.get("url") or ""
    try:
        parsed = urlsplit(url)
        if (parsed.hostname or "").lower() in {"sec.gov", "www.sec.gov", "archives.sec.gov"}:
            if hit := _ACCESSION.search(parsed.path) or _ACCESSION.search(parsed.query):
                return "sec:" + "".join(hit.groups())
    except ValueError:
        return ""
    if item.get("source") == "sec" and (hit := _ACCESSION.search(item.get("uid", ""))):
        return "sec:" + "".join(hit.groups())
    return fact_history.publication_origin(item)


def _key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def evidence_key(material: str, memo: str, advice: tuple) -> str:
    """Private comparison identity. No raw prompt, account, article or advisor text in the study."""
    return _key(json.dumps([material, memo, advice], sort_keys=True, ensure_ascii=False))


def evidence_clock(as_of: str, written: datetime, memo_at: str | None, checks: list[dict]) -> str:
    latest = parse_iso(as_of)
    for stamp in [memo_at, *(item.get("at") for item in checks if item.get("status") == pagecheck.VERIFIED)]:
        if isinstance(stamp, str):
            try:
                when = parse_iso(stamp)
            except ValueError:
                continue
            if latest < when <= written:
                latest = when
    return iso(min(written, latest))


def _documents(articles: list[dict]) -> set[str]:
    """Retain conservative document and fact keys, without raw URLs, query tokens or private news ids."""
    found = set()
    for item in articles:
        if doc := origin(item):
            found.add(_key(doc))
        # A wire item can be repeated under different links with a different collection time.
        # Keep the source publication day and the full figures. Never use a headline match to skip work.
        body = item.get("content") or item.get("summary")
        if body:
            found.add(_key("|".join(((item.get("published_at") or "")[:10], fact_history.fingerprint(body)))))
    return found


def sources(findings: list[dict], state: str, attempts: int, available: bool) -> dict:
    """An excerpt verified on a page is evidence of the passage, never of a new or independent fact."""
    from_pages = [
        item
        for item in findings
        if item.get("quote_status") == "memo"
        and (item.get("page_check") or {}).get("status") == pagecheck.VERIFIED
    ]
    documents = {key for item in from_pages if (key := origin(item))}
    return {
        "available": available,
        "searches": attempts,
        "findings": len(findings),
        "verified": len(from_pages),
        "documents": len(documents),
        "fresh": bool(documents and state == "complete" and available),
        "reused": state == "reused",
        "incomplete": state in ("failed", "interrupted"),
    }


def risk_signals(articles: list[dict]) -> dict:
    """A warning is enough to check, never enough to confirm. Count retellings once."""
    groups: list[set[str]] = []
    risks: set[str] = set()
    binary = False
    for article in articles:
        title = article.get("title") or ""
        tags = {name for name, pattern in _RISKS.items() if pattern.search(title)}
        if article.get("event_type") == "mna":
            tags.add("deal")
        # Secondary headlines can flag a check. A rumour or a broad policy headline cannot
        # by itself force a numerical jump estimate for this issuer.
        if tags and _MATERIAL.search(title) and not _UNCERTAIN.search(title):
            binary = True
        risks |= tags
        if (
            tags
            or (article.get("importance") or 0) >= 85
            or article.get("revision") in ("corrected", "withdrawn")
        ):
            doc = origin(article)
            keys = {"headline:" + fact_history.fingerprint(title + (article.get("published_at") or "")[:10])}
            if doc:
                keys.add("origin:" + doc)
            if article.get("cluster_id"):
                keys.add("cluster:" + str(article["cluster_id"]))
            for group in groups.copy():
                if keys & group:
                    keys |= group
                    groups.remove(group)
            groups.append(keys)
    return {"signals": sorted(risks), "groups": len(groups), "binary": binary}


def due(written: datetime, sessions: int) -> str:
    first = market_day(written)
    closes = track.scheduled_closes(first, first + timedelta(days=21))
    return iso([close for close in closes if close > written][sessions - 1])


def _first_entry(plan: dict) -> float | None:
    entries = plan.get("entries") or []
    if any("id" in entry for entry in entries):
        # Never promote b2 to the first tranche when b1 is missing or withheld.
        return next((finite(e.get("price")) for e in entries if e.get("id") == "b1"), None)
    return max((price for e in entries if (price := finite(e.get("price"))) and price > 0), default=None)


def gap(analysis: dict, spot: float | None) -> dict | None:
    """Compare a conditional event price with the *ruled* plan, including old scenario ranges."""
    plan = analysis.get("plan") or {}
    shock = (analysis.get("outlook") or {}).get("shock")
    if shock and not (
        0 < (finite(shock.get("price_low")) or 0) <= (finite(shock.get("price_high")) or 0)
        and (not spot or shock["price_high"] < spot)
    ):
        return None  # includes a withheld range, never reconstruct it from other parts
    bounds = (
        [shock]
        if shock
        else [
            outcome
            for event in plan.get("checkpoints") or []
            for outcome in event.get("outcomes") or []
            if spot
            and 0 < (finite(outcome.get("price_high")) or 0) < spot
            and 0 < (finite(outcome.get("price_low")) or 0) <= outcome["price_high"]
        ]
    )
    if not bounds:
        return None
    adverse = min(bounds, key=lambda item: item["price_low"])
    low, high = adverse["price_low"], adverse["price_high"]
    entry = _first_entry(plan)
    stop = (plan.get("stop") or {}).get("price")
    return {
        "low": low,
        "high": high,
        "from_checkpoint": not shock,
        "low_pct": track.change(low, spot),
        "high_pct": track.change(high, spot),
        "entry": entry,
        "stop": stop,
        "below_stop": bool(stop and low < stop),
        "entry_risk": "none"
        if not entry
        else "through"
        if high < entry
        else "inside"
        if low <= entry
        else "above",
    }


def _direction(p: int | None) -> int | None:
    return None if p is None else (p > 50) - (p < 50)


def changes(previous: dict | None, analysis: dict, articles: list[dict]) -> list[str]:
    """Classify the update after review. Never use this to deny admission to the news gate."""
    if not previous:
        return ["initial"]
    was, now = previous["analysis"], analysis
    old, new = was.get("outlook") or {}, now["outlook"]
    previous_plan, plan = was.get("plan") or {}, now["plan"]
    moved = []
    if was.get("stance") != now["stance"]:
        moved.append("stance")
    if _direction(old.get("beat_pct")) != _direction(new["beat_pct"]):
        moved.append("direction")
    elif any(old.get(k) != new.get(k) for k in BANDS):
        moved.append("forecast")
    if now["event"]["new_information"] or any(
        item.get("revision") in ("corrected", "withdrawn")
        or fact_history.revision_kind(item.get("title") or "") != "updated"
        for item in articles
    ):
        moved.append("fact")
    if any(old.get(k) != new[k] for k in ("shock", "review_below", "review_above")) or (
        was.get("action") or {}
    ).get("invalidation_price") != now["action"].get("invalidation_price"):
        moved.append("risk")

    def terms(plan: dict) -> list:
        keys = ("kind", "price", "weight_pct", "sell_pct", "basis", "after", "until")
        return [
            [step.get(key) for key in keys]
            for step in (
                *(plan.get("entries") or []),
                plan.get("stop") or {},
                *(plan.get("targets") or []),
                *(plan.get("price_checks") or []),
                *(
                    step
                    for steps in (plan.get("later") or {}).values()
                    if isinstance(steps, list)
                    for step in steps
                ),
            )
        ]

    def events(plan: dict) -> list:
        return [
            [
                event.get(k)
                for k in (
                    "id",
                    "at",
                    "source",
                    "check",
                    "after",
                    "what",
                    "question",
                    "when",
                    "if_yes",
                    "if_no",
                    "outcomes",
                )
            ]
            for event in plan.get("checkpoints") or []
        ]

    if plan.get("moved") or terms(previous_plan) != terms(plan) or events(previous_plan) != events(plan):
        moved.append("plan")
    return moved or ["evidence"]


def changed_quote(basis: dict | None, latest: dict | None, analysis: dict, at: datetime) -> dict:
    """Look only at readings already obtained by the main quote feed. Supersede no evidence."""
    first = (basis or {}).get("latest_price") or {}
    latest = latest or {}
    start, end = finite(first.get("price")), finite(latest.get("price"))
    try:
        then, now = parse_iso(first["observed_at"]), parse_iso(latest["as_of"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
    if not start or not end or min(start, end) <= 0 or not then < now <= at:
        return {}
    plan = analysis.get("plan") or {}
    view = analysis["outlook"]
    levels = {
        "review_below": view["review_below"],
        "review_above": view["review_above"],
        "stop": (plan.get("stop") or {}).get("price"),
        "invalidation": (analysis.get("action") or {}).get("invalidation_price"),
        "entry": _first_entry(plan),
    }
    through = [
        key for key, value in levels.items() if value and (start < value <= end or end <= value < start)
    ]
    return {
        "at": iso(now),
        "price": end,
        "through": through,
        "new_session": quote_basis.phase(then) != quote_basis.phase(now)
        or market_day(then) != market_day(now),
    }


def snapshot(
    analysis: dict,
    previous: dict | None,
    articles: list[dict],
    *,
    cutoff: str,
    written: datetime,
    spot: float | None,
    basis: dict | None,
    latest: dict | None,
    state: str,
    searches: int,
    available: bool,
) -> dict:
    """Written once with the analysis. No later evidence can change its predictions or its inputs."""
    view = analysis["outlook"]
    documents = _documents(articles)
    risks = risk_signals(articles)
    return {
        "version": VERSION,
        "benchmark": "SPY",
        "sessions": HORIZON,
        "coverage": COVERAGE,
        "cutoff": cutoff,
        "review_at": due(written, view["review_sessions"]),
        "changes": changes(previous, analysis, articles),
        "risk": risks,
        "event_keys": sorted(documents),
        "gap": gap(analysis, spot),
        "recheck": changed_quote(basis, latest, analysis, written),
        "web": sources(analysis.get("research") or [], state, searches, available),
    }


def review(
    row: dict | None,
    *,
    now: datetime,
    quote: dict | None,
    articles: list[dict],
    mode: str,
    peers: dict | None = None,
) -> dict | None:
    """Read-only reasons to offer the existing manual analysis. No scheduler or checkpoint side effects."""
    if not row or row.get("split_at") or row["context"].get("data_mode") != mode:
        return None
    study = row["context"].get("study") or {}
    view = row["analysis"].get("outlook")
    if not study.get("review_at") or not view:
        return None
    reasons = []
    if parse_iso(study["review_at"]) <= now:
        reasons.append("due")
    signals = risk_signals(articles)
    if signals["groups"]:
        reasons.append("news")
    quote = quote or {}
    try:
        observed = parse_iso(quote["as_of"])
    except (ValueError, KeyError, TypeError, AttributeError):
        observed = None
    price = finite(quote.get("price"))
    if (
        price
        and price > 0
        and observed
        and parse_iso(row["created_at"]) < observed <= now
        and market_day(observed) == market_day(now)
        and quote_basis.phase(observed) == quote_basis.phase(now)
    ):
        for key in ("review_below", "review_above"):
            if view.get(key) and (price <= view[key] if key == "review_below" else price >= view[key]):
                reasons.append(key)
        if (line := (row["analysis"].get("action") or {}).get("invalidation_price")) and price <= line:
            reasons.append("invalidation")
    if (study.get("recheck") or {}).get("through"):
        reasons.append("crossed")
    before = (row["context"].get("wider") or {}).get("peers") or {}
    if (
        row["stance"] in ("avoid", "reduce", "hold", "watch")
        and peers
        and before.get("symbols")
        and (before["symbols"] == peers.get("symbols") and before.get("counted") == peers.get("counted"))
    ):
        then = finite((before.get("excess_pct") or {}).get("5d"))
        current = finite((peers.get("excess_pct") or {}).get("5d"))
        if then is not None and current is not None and then < 0 <= current:
            reasons.append("peers")
    return {
        "due": study["review_at"],
        "reasons": reasons,
        "risk": signals,
        "observed_at": iso(observed) if observed else None,
    }
