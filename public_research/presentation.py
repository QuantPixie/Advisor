"""Render the official read models, in an offline Advisor with no private state.

This process has no login, signed publication key, original DB, provider,
assistant or background loops. It has only a new presentation Store populated
by archive.populate(), and the fixed set of local market files. No application
router is ever mounted on a network listener.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from advisor import wording
from advisor.analyst import TRIGGERS
from advisor.api import create_app
from advisor.config import Config
from advisor.display import QUOTE
from advisor.engine import CHART_RANGES
from advisor.research import BENCHMARK, CHART_INTERVALS, INTRADAY
from advisor.util import MARKET_TZ, market_day, trade_day

from . import performance
from .projection import SYMBOLS
from .reports import VALUATION, earnings, fundamentals, holdability, market, options, view
from .results import pages, receipts

VIEWS = ("zh", "en")
# Only the fields the site accepts from the empty display service. New dashboard
# state stays local even if a later version adds it to the same API response.
HOME_FIELDS = (
    "data_mode market_error market_open stream benchmark watchlist advisories plan review_progress "
    "arrangements unattended unattended_steps urgent stats llm_ready queue trading"
).split()
STOCK_FIELDS = (
    "symbol data_mode sparkline asof profile filings earnings market options fundamentals valuation "
    "holdability moves setting name quote plan background watch comparison advisory history news_flow "
    "job waiting errors trading"
).split()
CONTROLS = (
    "meta",
    "settings",
    "settings/tuning",
    "trading/night",
    "status",
    "team",
    "models",
    "prompts",
    "models/usage",
    "analysis-timing",
    "calibration",
    "intraday",
    "decision-replay",
)
VISIBLE_ADVISORY = (
    "id",
    "symbol",
    "created_at",
    "trigger",
    "news_ids",
    "stance",
    "conviction",
    "importance",
    "headline",
    "price",
    "analysis",
    "context",
    "model",
)
MARKET_SOURCE = (
    "source stream provisional price_only overnight allow_day allow_tick minutes bucket "
    "day counted n epoch covered streaming as_of"
)


def read(directory: Path, name: str):
    return json.loads((directory / (name + ".json")).read_bytes())


def write(directory: Path, name: str, obj: Any) -> None:
    encoded = json.dumps(obj, separators=(",", ":"), allow_nan=False, ensure_ascii=False).encode()
    file = directory / f"{name}.json"
    if not file.exists() or file.read_bytes() != encoded:
        temp = file.with_suffix(".pending")
        temp.write_bytes(encoded)
        temp.replace(file)


def stock_picture(directory: Path, symbol: str) -> dict:
    if symbol not in SYMBOLS:
        raise ValueError("unknown public symbol")
    data = read(directory, "stock-" + symbol)
    if data["symbol"] != symbol or data["data_mode"] != "live":
        raise ValueError("wrong company or feed")
    # This is a second, independent projection. It deliberately knows nothing
    # about any account view or arbitrary future fields in a research snapshot.
    stock = view(
        data,
        "symbol data_mode sparkline asof",
        profile="name industry sic filer_category exchanges fiscal_year_end",
        filings=lambda f: view(
            f,
            "filings_examined oldest_filing_examined counts_cover_90d offering_filings_90d "
            "insider_sale_notices_90d late_filings_90d last_earnings_day earnings_days filing_days_8k "
            "earnings_at disclosures_from",
            disclosures="at what",
        ),
        earnings=earnings,
        market=market,
        options=options,
        fundamentals=fundamentals,
        valuation=VALUATION,
        holdability=holdability,
        moves="day previous change_pct excess_pct sigmas volume_ratio disclosure what",
    )
    setting = data["setting"]
    if setting:
        group = market(
            {
                **{k: setting.get(k) for k in ("day", "peers", "sector", "theme")},
                "backdrop": setting.get("market"),
            }
        )
        group["market"] = group.pop("backdrop")
        setting = view(setting, "as_of sector_missing theme_missing sessions last_session fetched") | group
    stock["setting"] = setting
    stock["name"] = (stock.get("profile") or {}).get("name") or symbol
    return stock


def pulse(directory: Path) -> dict:
    data = read(directory, "pulse")
    ticks = data["ticks"]
    if not ticks or not set(ticks) <= set((*SYMBOLS, BENCHMARK)):
        raise ValueError("display source disconnected")
    status = data.get("stream", False)
    if isinstance(status, dict):
        status = view(status, "provider state feed")
        if (
            status.get("provider") != "alpaca"
            or status.get("state") not in ("off", "connecting", "live", "busy", "refused", "down")
            or status.get("feed") not in ("", "iex", "sip")
        ):
            raise ValueError("unknown quote stream")
    elif type(status) is not bool:
        raise ValueError("invalid stream")
    return view(data, "asof day open") | {
        "stream": status,
        "ticks": {k: view(v, quote=" ".join(QUOTE), live="e n s m d") for k, v in ticks.items()},
    }


def chart(directory: Path, symbol: str, interval: str, extended: bool) -> dict:
    if symbol not in SYMBOLS or interval not in CHART_INTERVALS or (extended and interval not in INTRADAY):
        raise ValueError("unknown series")
    key = f"chart-{symbol}-{interval}" + ("-ext" if extended else "")
    data = view(read(directory, key), "asof interval bars prev_close", live=MARKET_SOURCE)
    bars = data["bars"]
    if not bars or data["interval"] != interval:
        raise ValueError("empty or mismatched chart")

    # Same session boundary, lengths and New York trading day as Engine.chart.
    def session(bar):
        if interval not in INTRADAY:
            return bar[0]
        return trade_day(datetime.fromtimestamp(bar[0], MARKET_TZ)).isoformat()

    days = [session(b) for b in bars]
    sessions = sorted(set(days[-2500:]))
    ranges = {}
    for span, count in CHART_RANGES.items():
        if span == "ALL":
            first = days[0]
        elif span in ("1D", "5D"):
            first = sessions[-min(count, len(sessions))]
        elif span == "YTD":
            first = f"{market_day().year}-01-01"
        else:
            first = (market_day() - timedelta(days=count)).isoformat()
        visible = next((b[0] for b, day in zip(bars, days, strict=True) if day >= first), None)
        ranges[span] = [first, visible]
    return data | {"ranges": ranges}


def charts(source: Path, output: Path) -> None:
    active = pulse(source)["ticks"]
    for symbol in SYMBOLS:
        if symbol not in active:
            continue
        for interval in CHART_INTERVALS:
            for ext in (False, True) if interval in INTRADAY else (False,):
                name = f"chart-{symbol}-{interval}" + ("-ext" if ext else "")
                write(output, name, chart(source, symbol, interval, ext))


class MarketFiles:
    """The product's captured tape, without credentials or a client."""

    name = "display"
    label = "Advisor"
    streaming = None

    def __init__(self, path: Path):
        self.feeds: dict[str, str] = {}
        self.pulse = pulse(path)
        stream = self.pulse["stream"]
        if isinstance(stream, dict):
            self.name = stream["provider"]
            self.label = "Alpaca"
        self.records = {s: stock_picture(path, s) for s in SYMBOLS if s in self.pulse["ticks"]}
        index = read(path, "benchmark")
        self.index = market(index["market"])
        self.daily = {s: chart(path, s, "1d", False)["bars"] for s in self.records}
        self.daily[BENCHMARK] = index["bars"]
        # Earlier captures may have a provisional final bar. Exclude it, even
        # after midnight, until the source supplies explicitly finished bars.
        self.settled = index.get("settled", {s: bars[:-1] for s, bars in self.daily.items()})

    async def daily_bars(self, symbols, *args, **kwargs):
        return {s: self.daily[s] for s in symbols if s in self.daily}

    async def bars(self, symbol):
        return self.daily.get(symbol, [])

    async def snapshot(self, watch, **kwargs):
        return self.records[watch["symbol"]] | {"position": None}

    async def market_view(self, symbol, **kwargs):
        return self.index if symbol == BENCHMARK else self.records[symbol]["market"]

    def install(self, engine) -> None:
        research = engine.research
        if research.broker is not None or research.market is not None or research.account is not None:
            raise ValueError("not an isolated presentation")
        if {r["symbol"] for r in engine.store.watchlist()} != set(self.records):
            raise ValueError("incomplete or changed roster")
        research.use(self)
        research._quotes = {s: q["quote"] for s, q in self.pulse["ticks"].items()}
        research.bars = self.bars
        research.reference_bars = self.daily_bars
        research.snapshot = self.snapshot
        research.market_view = self.market_view
        research.sparkline = lambda s: self.records[s]["sparkline"]


def strip_budget(obj: Any) -> None:
    """Empty budget slots occur again inside graph previews and version comparisons."""
    if isinstance(obj, list):
        for row in obj:
            strip_budget(row)
    if isinstance(obj, dict):
        for key in ("held_cost", "held_shares", "held_value", "equity"):
            if key in obj:
                if obj.pop(key) not in (0, None):
                    raise ValueError("unexpected non-empty balance in a plan")
        for row in obj.values():
            strip_budget(row)


def public_report(row, ledger=None):
    if not row:
        return None
    report = {k: row[k] for k in VISIBLE_ADVISORY if k in row}
    if ledger is not None and "prediction" not in ledger[row["id"]]:
        # No forecast fingerprint at first publication, including reports on the upgrade boundary.
        report["analysis"] = {k: v for k, v in row["analysis"].items() if k != "outlook"}
    return report


def defaults(app, lang):
    wording.use(lang)
    app.state.engine.settings["reader"]["language"] = lang


async def take(client, path):
    answer = await client.get(path)
    answer.raise_for_status()
    return answer.json()


async def notices(engine) -> list[dict]:
    """Use the normal alert wording on the reviewed research, without ever delivering a message."""
    from unittest.mock import patch

    rows = engine.store.advisories(limit=100)
    created = {r["id"]: r["created_at"] for r in rows}
    results = []

    async def record(**kwargs):
        key = kwargs["advisory_id"]
        results.append(
            {
                "id": key,
                "created_at": created[key],
                "read_at": created[key],
                "deliveries": {},
                **{k: kwargs[k] for k in ("level", "title", "body", "symbol", "advisory_id")},
            }
        )

    # The reader's orders, alert history, read receipts and delivery preferences
    # aren't present here. A historical entry must not refer to today's steps.
    with (
        patch.object(engine, "raise_alert", record),
        patch.object(engine.planner, "arrangements", return_value=[]),
        patch.object(engine.planner, "unattended", return_value=[]),
    ):
        for row in rows:
            row["context"]["position"] = None
            await engine._alert_for_advisory(row, {"muted": False})
    return results


async def render(
    data_dir: Path,
    source: Path,
    output: Path,
    *,
    confirmations: Path | None = None,
    asof: int | None = None,
    interrupted: set[int] | None = None,
) -> None:
    """No startup event: no polling, trading, model or API key resolution."""
    if any(os.environ.get(k) for k in ("ADVISOR_DATA_DIR", "ADVISOR_PASSWORD", "ADVISOR_DISPLAY_DIR")):
        raise ValueError("use a sterile runtime")
    db = (data_dir / "advisor.sqlite3").resolve()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as stored:
        if stored.execute(
            "SELECT 1 FROM settings WHERE section != 'broker' OR value != '{}' LIMIT 1"
        ).fetchone():
            raise ValueError("expected a new presentation database")
    app = create_app(Config("127.0.0.1", 0, data_dir, "", "", False))
    engine = app.state.engine
    if app.state.gate.required or any(engine.store.load_settings().values()):
        raise ValueError("no settings are allowed in the display copy")
    files = MarketFiles(source)
    files.install(engine)
    metadata: dict[str, Any] = {
        "asof": asof or int(time.time()),
        "symbols": list(files.records),
        "reports": {},
    }
    try:
        entries = engine.store.advisories(limit=-1)[::-1]
        market_observations = read(source, "observations") if (source / "observations.json").is_file() else {}
        full, assessment, details = performance.build(
            entries,
            files.settled,
            metadata["asof"],
            receipts(confirmations),
            market_observations,
            interrupted=interrupted,
        )
        record, *parts = pages(full)
        lookup = {row["id"]: row for row in full["rows"]}
        if parts:
            metadata["result_parts"] = len(parts)
            for i, page in enumerate(parts, 1):
                write(output, f"results-{i}", page)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://display.invalid/api/"
        ) as c:
            for language in VIEWS:
                defaults(app, language)
                config = {path: await take(c, path) for path in CONTROLS}
                config["analysis-timing"] = {
                    key: await take(c, f"analysis-timing?trigger={key}") for key in ("", *TRIGGERS)
                }
                config["meta"]["data_mode"] = "live"
                config["meta"]["broker"] = "Alpaca Paper"
                write(output, language + "-defaults", config)
                overview = await take(c, "overview")
                home = {key: overview[key] for key in HOME_FIELDS}
                home["llm_ready"] = True
                home["market_open"] = files.pulse["open"]
                status = files.pulse["stream"]
                home["stream"] = status if isinstance(status, dict) else None
                home["alerts"] = await notices(engine)
                home["news_page"] = await take(c, "news?limit=50")
                for entry in home["watchlist"]:
                    for key in ("unrealised_pct", "cost_basis", "short", "research_review"):
                        entry.pop(key, None)
                write(output, language + "-home", home)
                write(
                    output,
                    language + "-scorecard",
                    (await take(c, "scorecard"))
                    | {
                        "record": record,
                        "assessment": assessment,
                    },
                )
                for symbol in files.records:
                    stock = await take(c, f"stocks/{symbol}")
                    raw = {key: stock[key] for key in STOCK_FIELDS}
                    raw["watch"] = {"muted": False, "peers": [], "sector_etf": "", "theme_etf": ""}
                    raw["advisory"] = public_report(raw["advisory"], lookup)
                    # Restore no personal positions on the generic plan. Keep
                    # target levels, branches, scenarios and the general caps.
                    strip_budget(raw.get("plan"))
                    raw["history"] = [
                        engine.advisory_card(row) for row in engine.store.advisories(symbol=symbol, limit=-1)
                    ]
                    for card in raw["history"]:
                        result = lookup[card["id"]]
                        if "prediction" in result:
                            card.update(prediction=result["prediction"], update=result["update"])
                    raw["facts"] = await take(c, f"stocks/{symbol}/facts")
                    raw["replay"] = await take(c, f"decision-replay?symbol={symbol}")
                    raw["news_page"] = await take(c, f"news?symbol={symbol}&limit=50")
                    raw["recent"] = await take(c, f"news?symbol={symbol}&limit=40&days=30")
                    raw["marks"] = {
                        "news": engine.store.news_marks(symbol, "1900-01-01"),
                        "advisories": [
                            {"at": row["created_at"], "stance": row["stance"], "id": row["id"]}
                            for row in raw["history"][:60][::-1]
                        ],
                    }
                    metadata["reports"][symbol] = len(raw["history"])
                    write(output, language + "-stock-" + symbol, raw)
                for row in entries:
                    report = public_report(engine.advisory_shown(row), lookup)
                    report["context"]["observation"] = details[row["id"]]
                    if timing := engine.store.advisory_timing(row["id"]):
                        report["context"]["timing"] = timing
                    write(output, f"{language}-report-{row['id']}", report)
            defaults(app, "zh")
            await stories(engine, output, metadata)
    finally:
        await engine.stop()
    write(output, "index", metadata)


async def stories(engine, output, metadata):
    """Prepare news and credibility once, never in response to a public request."""
    from advisor.analytics.credibility import flags_said

    store = engine.store
    articles = store.search_news(limit=-1, include_noise=True)
    contents = {item["id"]: item["content"] for item in store.query("SELECT id,content FROM news")}
    related = defaultdict(list)
    facts = defaultdict(list)
    clusters = defaultdict(list)
    for symbol in SYMBOLS:
        for report in store.advisories(symbol=symbol, limit=30):
            for key in report["news_ids"]:
                related[key].append(report)
        for fact in store.company_facts(symbol, limit=1000000):
            facts[fact["news_id"]].append(fact)
    for article in articles:
        clusters[article["cluster_id"]].append(article)
    # Keep all versions of a story together. Opening a citation takes two
    # bounded reads, even when the search index has thousands of articles.
    groups = 32 if len(articles) > 500 else 1
    details, listing = defaultdict(list), defaultdict(list)
    signals = {}
    for item in articles:
        item.pop("plan_note", None)
        key = item["id"]
        bucket = (item["cluster_id"] or key) % groups
        detail = {
            "id": key,
            "bucket": bucket,
            "content": contents[key],
            "facts": facts[key],
            "advisories": [engine.advisory_card(r) for r in related[key]],
            "signals_at": None,
        }
        if related[key]:
            latest = related[key][0]
            detail.update(signals=latest["context"].get("signals"), signals_at=latest["created_at"])
        else:
            symbol = item["symbols"][0]
            # In this one immutable market reading, Analyst.signals uses the
            # full cluster and the trigger's day. Syndicated copies often
            # share all three inputs. A report's own signals always win above.
            group = (symbol, item["cluster_id"], item["published_at"][:10])
            if group not in signals:
                snapshot = await engine.research.snapshot({"symbol": symbol}, options=False)
                signals[group] = await engine.analyst.signals(
                    symbol, snapshot, [item], clusters[item["cluster_id"]], "news"
                )
            detail["signals"] = signals[group]
        details[key % 128].append(detail)
        listing[bucket].append(flags_said(item))
    for n, items in details.items():
        write(output, f"stories-{n}", items)
    metadata["buckets"] = sorted(details)
    metadata["sources"] = store.news_sources()
    metadata["batches"] = []
    for bucket in range(groups if articles else 0):
        name = f"news-{bucket}"
        write(output, name, listing[bucket])
        metadata["batches"].append(name)
