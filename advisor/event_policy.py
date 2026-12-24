"""Event discovery recipes. A hint can wake a search, never settle a plan or sign an order."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

from . import event_search, wording
from .analytics import checkpoints, market_checks, plan
from .decision_wire import PROVIDERS
from .metering import fingerprint
from .sources.publications import IR_FEEDS
from .util import MARKET_TZ, iso, market_day

BUNDLE = "event_bundle"
PAIR = "MEDIA-2"
EXHIBIT = "EX-99.1"
IR = "IR"
REPORT = "ISSUER-8-K"
MACRO = {"cpi": "CPI", "jobs": "NFP", "pce": "PCE", "fed": "FOMC", "minutes": "MINUTES"}
# The bundles read off the publisher's own text: an agency's release, or the company's filing or website.
OFFICIAL = (*MACRO.values(), "BIS", EXHIBIT, REPORT, IR)
MACRO_TERMS = {
    "cpi": "US CPI consumer price index BLS",
    "jobs": "US employment situation nonfarm payrolls BLS",
    "pce": "US personal income and outlays PCE BEA",
    "fed": "Federal Reserve FOMC statement interest rate",
    "minutes": "Federal Reserve FOMC minutes",
}
# Prices in billionths of a dollar. $0.042/M input tokens = 42 per token.
USD = 1_000_000_000
CENT = USD // 100
BRAVE = 5_000_000
# Only priced, input-only System One calls, which expose the size of the serialized request.
RATES = {
    f"{provider.key}/{name}": math.ceil(price * 1_000)
    for provider in PROVIDERS.values()
    if provider.wire == "systemone"
    for name, price in provider.prices.items()
    if price and price > 0
}
# A shared pool. Background polling leaves room for bursts and signed readings.
BUDGETS = {"screen": 10, "poll": 40, "burst": 30, "verify": 20}
BURST = (0, 30, 90, 180)
COOLDOWN = 600
TOPICS = {
    "news": (1, 3),
    "quick": (0.2, 1),
    "sec": (1, 5),
    "exhibit": (2, 10),
    "ir": (5, 30),
    "agency": (5, 30),
    "court": (30, 300),
    "page": (15, 120),
    "halt": (60, 120),
    "move": (2, 10),
    "search": (2, 10),
    "deep": (30, 120),
}
WINDOWS = {
    "sec": (60, 2),
    "exhibit": (60, 2),
    "ir": (60, 10),
    "agency": (120, 10),
    "halt": (60, 60),
    "court": (300, 60),
    "page": (120, 15),
}
INTERVALS = (10, 30, 60, 300, 900, 1800, 3600)
TICKER = re.compile(r"[A-Z][A-Z0-9]{0,8}(?:[.-][A-Z])?")
BIS = re.compile(r"\bBIS\b|出口管制|出口限[制令]|出口许可|export control|export licen[cs]e", re.I)
CASE = re.compile(r"(?<!\d)\d+:\d{2}-cv-\d{4,5}(?!\d)", re.I)
PRIVATE = re.compile(
    r"(?:账户|持仓|委托|下单|资金|仓位|买入|卖出|止损|限价|股数|成本价|密钥|[0-9]+\s*股|"
    r"账号|密码|身份证|口令|开户|电话|邮箱|秘钥|信用卡|\d{9,}|[a-zA-Z0-9_-]{32,}|"
    r"\b(?:shares|(?<!court )order|position|account|password|secret|api.?key|token|buy|sell|stop.loss|"
    r"limit.price|brokerage|portfolio|passwords?|passcode|credentials?|"
    r"(?:working|pending|limit|stop|buy|sell) orders?|stoploss|credit card|"
    r"(?:core|trading) (?:lot|holding)|cash balance|buying power|email address|phone number)\b|[@$])",
    re.I,
)
# What a plan may say of its reader besides. No word of such a text is searched for, nor a query of the plan
# writer's that has any of it. A year after COST is none, nor is the number of a device, a drug or a trial.
# "Our" and "mine" say nothing: a hospital and a pit are called that. What the reader types is not held to
# any of this: a lawsuit can be about a cost basis.
PERSONAL = re.compile(
    r"我的|我们的|本人|户头|登录名|用户名|"
    r"\b(?:my|login|(?:user|broker).?(?:id|name)|acct|shs|cost.basis|average.cost|avg\.?.cost|"
    r"qty\d*|entry.price|(?![kp]\d{6}\b|(?:nct|a?nda|bla|den)\d{6})[a-z]{1,4}\d{6,}[a-z]?|"
    r"[a-z]+\d{2,}[a-z]+\d+[a-z]*)\b|"
    r"\b(?:cost|usd)\W*(?!20\d\d(?!\d|[.,]\d))\d|\d\W*(?:usd|dollars?)\b",
    re.I,
)
QUERY_WORDS = 8  # a company and what the plan writer is asked for
CHINESE = re.compile(r"[\u4e00-\u9fff]")
SEARCH_TERM = re.compile(r"[\w .,:，：、。+%/()（）\-\"'’]{1,180}")


def personal(text: str) -> bool:
    """Whether a text of a plan says anything of its reader."""
    text = " ".join(text.split())
    return bool(PRIVATE.search(text) or PERSONAL.search(text))


def clean_query(value: str) -> str:
    text = " ".join(value.split())
    if not SEARCH_TERM.fullmatch(text) or PRIVATE.search(text) or "://" in text:
        raise ValueError(wording.say("检索词只填写公开名称、案号和事件，不要包含账户、交易信息或链接。"))
    return text


class Recipe(BaseModel, extra="forbid", strict=True):
    methods: list[str] = Field(min_length=1, max_length=len(TOPICS))
    query: str = Field("", max_length=180)
    url: str = Field("", max_length=512)
    interval: int = 1800
    days: int = Field(14, ge=1, le=120)
    daily_cents: int = Field(60, ge=0, le=500)
    minute_pct: float = Field(1.5, ge=0.5, le=25, allow_inf_nan=False)
    five_pct: float = Field(3.0, ge=1, le=50, allow_inf_nan=False)
    volume_ratio: float = Field(4.0, ge=2, le=50, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid(self):
        methods = set(self.methods)
        if (
            not methods.issubset(TOPICS)
            or len(methods) != len(self.methods)
            or self.interval not in INTERVALS
        ):
            raise ValueError("invalid methods or interval")
        if self.query:
            self.query = clean_query(self.query)
        if methods & {"search", "deep"} and not self.query:
            raise ValueError("a public query is required")
        if "quick" in methods and "news" not in methods:
            raise ValueError("quick needs news")
        if self.url or "page" in methods:
            url = urlsplit(self.url)
            if (
                "page" not in methods
                or url.scheme != "https"
                or not url.hostname
                or url.netloc != url.hostname
                or "." not in url.hostname
                or url.query
                or url.fragment
                or not self.url.isascii()
                or any(c in self.url for c in ("\\", " ", "\n", "\r"))
            ):
                raise ValueError("only public HTTPS pages without credentials, query or fragments")
        return self


class MonitorRequest(BaseModel, extra="forbid", strict=True):
    symbol: str = Field("", max_length=10)
    advisory_id: int = Field(0, ge=0)
    event_id: str = Field("", max_length=100)
    what: str = Field("", max_length=160)
    recipe: Recipe | None = None
    revision: int = Field(0, ge=0)
    monitor_id: str = Field("", max_length=160)
    binding: str = Field("", max_length=32)


class MonitorAction(BaseModel, extra="forbid", strict=True):
    revision: int = Field(ge=1)
    active: bool


def subject(point: dict, symbol: str) -> tuple[str, str]:
    if point.get("check") or point.get("by_indicator") or point.get("advisory") or plan.advisory(point):
        return "market", symbol
    rule = market_checks.observation(point, symbol)
    # What a plan asks beside a price may well be in the news.
    if (rule and not rule.partial) or market_checks.after_results(point):
        return "market", symbol
    kind = checkpoints.kind(point) or "news"
    if kind == "close":
        return "market", symbol
    if BIS.search(checkpoints.subject(point)):
        kind = "bis"
    return kind, checkpoints.issuer(point, symbol)


def query_for(point, kind, issuer, name="", *, listed=False):
    if kind in MACRO:
        return MACRO_TERMS[kind]
    # Each text is looked at whole, before anything is taken from it or cut short. Of an open one no
    # number is taken either (``event_search.wording``).
    opened = point | {key: "" for key in ("what", "question", "when") if personal(point.get(key) or "")}
    case = CASE.search(checkpoints.subject(opened))
    try:
        return clean_query(
            event_search.wording(
                point, opened, kind, issuer, name, listed=listed, case=case[0] if case else ""
            )
        )
    except ValueError:
        return f"{issuer} company news".strip()


def feed_query(point, symbol, has_cik):
    """The words that headlines of the feeds and of followed sources are held against. They are never
    searched for. A feed says what company it is about, so these say what the event is called in the
    plan. The plain English a search needs would match ordinary news."""
    kind, issuer = subject(point, symbol)
    try:
        methods, period, query = str(point.get("discovery") or "").split("|", 2)
        names = methods.split(",")
        if query and set(names) <= set(methods_for(point, kind, issuer, symbol, has_cik=has_cik)):
            return Recipe(methods=names, interval=int(period), query=query).query
    except ValueError:
        pass
    if kind in MACRO:
        return MACRO_TERMS[kind]
    if kind == "bis":
        return f"BIS {issuer} export controls"
    if case := CASE.search(checkpoints.subject(point)):
        return f"{case[0]} court order"
    if kind == "earnings":
        return f"{issuer} earnings results {checkpoints.fiscal_period(point)}".strip()
    try:
        return clean_query(f"{issuer} {(point.get('what') or '')[:130]}")
    except ValueError:
        return f"{issuer} company news".strip()


def methods_for(point, kind, issuer, symbol, *, has_cik):
    if kind == "market":
        return []
    methods = ["news", "quick"]
    if kind in MACRO or kind == "bis":
        methods.append("agency")
    elif kind == "court":
        methods.append("court")
    else:
        if has_cik:
            methods.append("sec")
            if kind in {"earnings", "filing"}:
                methods.append("exhibit")
        if issuer in IR_FEEDS:
            methods.append("ir")
    if symbol:
        methods += ["move", "halt"]
    methods += ["search", "deep"]
    return methods


def hinted(point: dict) -> str:
    """The plan writer's own query, where it has one that says nothing of the reader."""
    query = [*str(point.get("discovery") or "").split("|", 2), "", ""][2]
    try:
        return "" if personal(query) else clean_query(query)
    except ValueError:
        return ""


def recipe_for(point: dict, symbol: str, has_cik: bool, name: str = "") -> Recipe | None:
    if event_search.price_alone(point, symbol, name):
        return None
    kind, issuer = subject(point, symbol)
    choices = methods_for(point, kind, issuer, symbol, has_cik=has_cik)
    if not choices:
        return None
    days = 14
    if at := point.get("at"):
        try:
            days = max(1, min(120, (datetime.fromisoformat(at).date() - market_day()).days + 2))
        except ValueError:
            pass
    recipe = Recipe(
        methods=choices,
        query=query_for(point, kind, issuer, name, listed=has_cik),
        interval=900 if kind == "bis" else 1800,
        days=days,
    )
    # The plan writer can narrow or reorder available sources. It never supplies a URL or a grant.
    # A good query outlives methods or an interval that cannot be had. Of one that says anything of the
    # reader nothing is taken.
    hint = point.get("discovery")
    methods, period, query = [*str(hint or "").split("|", 2), "", ""][:3]
    if personal(query):
        return recipe
    # Hardly any report has Chinese words, or every one of a long list.
    if not 0 < len(query.split()) <= QUERY_WORDS or CHINESE.search(query):
        case = CASE.search(hinted(point))
        query = event_search.with_case(recipe.query, case[0]) if case else recipe.query
    names = methods.split(",")
    changes: list[dict] = [{"query": query}]
    if set(names) <= set(choices) and period.strip().isdecimal():
        changes.insert(0, {"methods": names, "interval": int(period), "query": query})
    for change in changes:
        try:
            return Recipe(**(recipe.model_dump() | change))
        except ValueError:
            continue
    return recipe


def forms_for(point: dict, symbol: str, has_cik: bool) -> list[str]:
    kind, issuer = subject(point, symbol)
    if kind == "market" or point.get("followup"):
        return []
    if kind in MACRO:
        return [MACRO[kind]]
    choices = []
    if issuer in IR_FEEDS:
        choices.append(IR)
    if has_cik:
        choices.append(EXHIBIT)
        if issuer != symbol:
            choices.append(REPORT)
    if kind == "bis":
        choices.insert(0, "BIS")
    return [*choices, PAIR]


def window(point: dict, kind: str) -> str:
    """A publication clock only paces searches. A review clock cannot establish publication."""
    at = point.get("at") or ""
    if not at or at == point.get("review_at"):
        return ""
    try:
        if len(at) == 10:
            if kind not in MACRO:
                return ""
            at += " 14:00" if kind in {"fed", "minutes"} else " 08:30"
        return iso(datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=MARKET_TZ))
    except ValueError:
        return ""


def release_at(point: dict, symbol: str) -> str:
    """When an event of a plan should come out, where its plan says so to the minute."""
    return window(point, subject(point, symbol)[0])


def make_terms(symbol, point, recipe: Recipe, now, *, aid=0):
    kind, issuer = subject(point, symbol)
    fact = key_for(point, kind, issuer)
    return {
        "advisory_id": aid,
        "event_id": point.get("id") or "",
        "what": point.get("what") or "",
        "symbol": symbol,
        "issuer": issuer,
        "kind": kind,
        "fact": fact,
        "target": window(point, kind),
        "recipe": recipe.model_dump(),
        "expires_at": iso(now + timedelta(days=recipe.days)),
    }


def key_for(point, kind, issuer):
    # Share observations, never a plan verdict. Keep separate clocks for different editions.
    if kind in MACRO:
        identity = [kind, (point.get("at") or "")[:10]]
    elif case := CASE.search(checkpoints.subject(point)):
        identity = ["court", case[0].lower()]
    elif kind == "bis":
        identity = ["bis", (point.get("at") or "")[:10]]
    else:
        identity = ["issuer", issuer, checkpoints.fiscal_period(point)]
    return fingerprint(identity)


def pace(terms, now):
    active = False
    if terms["target"]:
        delta = (datetime.fromisoformat(terms["target"]) - now).total_seconds()
        active = -600 <= delta <= 600
    return active


def cadence(method, interval, brave):
    if method == "search":
        return (interval, min(interval, 15)) if brave else (max(interval, 900), 60)
    return WINDOWS.get(method, (0, 0))


def estimate(terms: dict, now, available: dict, rate: int | None, *, news_per_day=160, cap=500) -> dict:
    """Gross marginal forecast for one recipe, before sharing or clipping to the account cap."""
    recipe = terms["recipe"]
    interval = recipe["interval"]
    hot = pace(terms, now)
    today = bool(terms["target"] and market_day(datetime.fromisoformat(terms["target"])) == market_day(now))
    methods = recipe["methods"]
    rows = []
    for method in methods:
        low, high = TOPICS[method]
        cost = 0
        calls = 0
        if method == "quick" and rate:
            calls = news_per_day
            cost = calls * rate * 1000
        paid = available.get("brave")
        normal, fast = cadence(method, interval, paid)
        if method == "search":
            base = math.ceil(86400 / normal)
            extra = max(0, math.ceil(1200 / fast) - math.ceil(1200 / normal)) if today else 0
            calls = base + extra
            cost = calls * BRAVE if paid else 0
            high += fast if hot else normal
        if method in WINDOWS:
            high = max(high, fast if hot else normal)
        if method == "deep":
            calls = 1  # per investigation, shown separately from cash
        ok = bool(available.get(method))
        rows.append(
            dict(
                key=method,
                low=low,
                high=high,
                enabled=ok,
                usd=round(cost / USD, 6),
                calls=calls,
                normal_seconds=normal,
                window_seconds=fast,
            )
        )
    gross = round(sum(r["usd"] for r in rows if r["enabled"]), 6)
    capped = sum(
        min(r["usd"], cap * BUDGETS["screen" if r["key"] == "quick" else "poll"] / 10000)
        for r in rows
        if r["enabled"]
    )
    return {
        "methods": rows,
        "unlimited_usd": gross,
        "daily_usd": round(min(capped, recipe["daily_cents"] / 100), 6),
        "burst_usd": len(BURST) * BRAVE / USD if "search" in methods and available.get("brave") else 0,
        "hot": hot,
        "per_day": news_per_day,
    }
