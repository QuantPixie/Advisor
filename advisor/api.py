"""HTTP surface: a JSON API for the dashboard, one event stream, and the static front end."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import math
import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from html import escape
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from . import (
    __version__,
    alert_calendar,
    allocation,
    audit,
    combined_accounts,
    community,
    decision_wire,
    event_policy,
    event_view,
    intraday_portfolio,
    portfolio,
    portfolio_feed,
    portfolio_rules,
    preferences,
    roles,
    sample_answers,
    spending,
    tuning,
    wording,
)
from .access import SESSION_SECONDS, Gate, TooManyAttempts
from .analyst import TRIGGERS
from .analytics import checkpoints, execution
from .analytics.credibility import TIER_LABELS, flags_said
from .analytics.intraday import Combination, LiveFunds, Study, reported, track_key
from .analytics.peers import MAX_PEERS
from .analytics.peers import named as peers_named
from .analytics.plan import MAX_LOTS, MAX_SAFE_SHARES, METRICS
from .calibration import CalibrationError
from .comparison import HINT_CHARS
from .config import WEB_DIR, Config
from .connections import PROVIDERS, SECTION, describe_providers, polled_news
from .discussion import KINDS
from .engine import CHART_RANGES, JEV_LABELS, JEV_USES, Engine
from .event_bundles import Bundles
from .event_policy import BUNDLE, PAIR, MonitorAction, MonitorRequest
from .event_watch import (
    EVENT_FORMS,
    FORMS,
    SOURCE_JUDGES,
    WAIT_SECONDS,
    EventWatcher,
    day,
    headline_names,
    issuer_names,
)
from .intraday_agents import IntradayError
from .jev import KEY_FIELDS, USES
from .llm import AUTO_BACKUP, AUTO_BACKUP_TASKS, DIRECT_TASKS, TASKS, LLMError
from .notify import LEVELS, Message, describe_channels, dispatch
from .opencodex import HARNESSES, MODES
from .planner import AVAILABILITY, CHECKPOINT_MODES, JUDGES, WEEKDAY_LABELS, settings_problem
from .prompts import CONSULT_DEFAULT, CONSULT_WHEN, MAX_CHARS, SYSTEM
from .research import CHART_INTERVALS, INTRADAY, SourceChanged
from .schemas import EVENT_TYPES, STANCES
from .settings import LEGACY_NEWS_POLL, MASK, news_poll_seconds
from .source_checks import check_source
from .sources import SourceError
from .sources.moomoo import keypair
from .sources.rtpr import HEADLINE_FORM, HEADLINE_SOURCE, WIRE_FORM
from .sources.rtpr import article as wire_article
from .sources.webull import Webull
from .store import ACTIVITY_LIMIT, COMPARISON_FIELDS, comparison_source
from .trading import Desk, TradingRefused
from .util import finite, iso, market_day, utcnow
from .watch_draft import draft as watch_draft
from .watch_draft import filing_form, filing_rows

SESSION_COOKIE = "advisor_session"
ROBINHOOD_CALLBACK = "/api/connections/robinhood/callback"


def robinhood_unprotected() -> str:
    """Why nothing opens while a Robinhood grant is kept and no password guards it, sign-in included."""
    return wording.say("这台看板保留了 Robinhood 授权，请在服务端设置 ADVISOR_PASSWORD 后重启")


# Signing in at Robinhood ends at the callback, in a browser that may hold no session here: what it
# brings is good only for the sign-in this dashboard began a moment ago, and for nothing else.
OPEN_PATHS = frozenset({"/api/login", "/api/session", ROBINHOOD_CALLBACK})
SIGNED_IN_PAGE = """<!doctype html><html lang="{lang}"><meta charset="utf-8"><title>QuantPixie Advisor</title>
<body style="font: 15px/1.7 system-ui, sans-serif; max-width: 34em; margin: 18vh auto; padding: 0 20px">
<h2>{title}</h2><p>{detail}</p><p><a href="/#/settings">{back}</a></p></body></html>"""


def signed_in_page(title: str, detail: str) -> str:
    """The page Robinhood's sign-in comes back to, in the reader's language; ``title`` and ``detail``
    are plain text."""
    language = wording.language()
    return SIGNED_IN_PAGE.format(
        lang="zh-CN" if language == wording.SOURCE else language,  # as the dashboard's own pages say it
        title=escape(title),
        detail=escape(detail),
        back=escape(wording.say("回到看板的设置页")),
    )


class SymbolBody(BaseModel):
    symbol: str


class WatchPatch(BaseModel):
    shares: float | None = None
    cost_basis: float | None = None
    note: str | None = None
    muted: bool | None = None
    peers: list[str] | None = None  # the companies the reader compares it with
    sector_etf: str | None = None  # the sector ETF they read it beside; empty: the rule's
    theme_etf: str | None = None  # the theme ETF they read it beside; empty: none, or the agent's
    comparison_hint: str | None = Field(None, max_length=HINT_CHARS)  # what they ask of the search
    comparison_auto: list[Literal["peers", "sector_etf", "theme_etf"]] | None = None


class BackgroundBrief(BaseModel):
    brief: str


class BackgroundNote(BaseModel):
    text: str
    date: str = ""


class AlertsRead(BaseModel):
    """Which alerts the reader has seen: the ones listed, those about one stock, or (neither) all."""

    ids: list[int] | None = None
    symbol: str = ""


class AlertDelivery(BaseModel):
    alert_id: int = Field(gt=0, le=MAX_SAFE_SHARES)
    channel: str = Field(max_length=64)
    attempts: int = Field(ge=0, le=MAX_SAFE_SHARES)
    action: Literal["retry", "dismiss"]


class ChannelTest(BaseModel):
    channel: str


class ModelTest(BaseModel):
    task: str = "triage"


class DecisionTest(BaseModel):
    """Which decision model to try (none: the one in force), and a key to try it with once, unsaved."""

    provider: str | None = None
    model: str | None = None
    api_key: str | None = Field(default=None, max_length=4096)


class CalibrationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str = Field(max_length=80)
    use: Literal["screen", "same_story", "research", "expedite"]
    days: Literal[7, 30, 90, 0]
    mode: Literal["mixed", "auto", "manual"] = "mixed"
    limit: int = Field(default=300, ge=20, le=1000)


class CalibrationMode(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["mixed", "auto", "manual"]
    diagnose: bool = False


class IntradayConsent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmed: bool = Field(strict=True)

    @model_validator(mode="after")
    def consent(self):
        if self.confirmed is not True:
            raise ValueError("confirm")
        return self


class IntradayStart(IntradayConsent):
    token: str = Field(min_length=1, max_length=80)


class IntradayActivation(IntradayConsent):
    funding: LiveFunds | None = None
    funding_revision: int | None = Field(None, ge=0)
    expected_watch: str | None = Field(None, max_length=128)


class IntradayOrder(IntradayConsent):
    confirmation: str = Field(min_length=1, max_length=80)


class IntradayMandatePreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    funding: LiveFunds
    funding_revision: int = Field(ge=0)
    expected_watch: str = Field(max_length=128)
    expected_revision: int = Field(ge=0)


class TrackPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    funding: LiveFunds
    automatic: bool
    revision: int = Field(ge=0)


class TrackPause(IntradayConsent):
    revision: int = Field(ge=1)


class PortfolioPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    funding: portfolio_rules.Funds


class PortfolioSignature(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmation: str = Field(min_length=1, max_length=80)
    password: SecretStr = Field(min_length=1, repr=False)
    answer: str = Field(min_length=1, max_length=100)
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def explicit(cls, value: bool) -> bool:
        # A validation error here should never reflect the password in a response.
        if value is not True:
            raise ValueError("confirm")
        return value


class PortfolioControl(IntradayConsent):
    grant: str = Field(pattern=r"^[0-9a-f]{32}$")
    action: Literal["pause", "revoke"]


class PortfolioRank(IntradayConsent):
    revision: int = Field(ge=0)
    keys: list[str] = Field(min_length=1, max_length=100)


class PortfolioRelease(IntradayConsent):
    version: int = Field(ge=1)
    symbol: str = Field(min_length=1, max_length=16)


class IntradaySize(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    shares: int | None = Field(None, ge=1, le=MAX_SAFE_SHARES)


class CalibrationStart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=1, max_length=80)


class CalibrationLabel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(min_length=1, max_length=100)
    allow: bool | None


class Wording(BaseModel):
    text: str = ""  # blank: back to the built-in wording


class Login(BaseModel):
    password: str


class Returned(BaseModel):
    """The address Robinhood sent the reader's browser back to, pasted in when it could not get here."""

    returned: str


class KeyFor(BaseModel):
    role: str  # market | broker: whose requests the new key will sign


class Pinned(BaseModel):
    """A conversation the reader pins to what they ask the assistant: one of theirs with the analyst
    of a stock (thread 0: the one last spoken in)."""

    kind: str
    symbol: str = ""
    thread: int = 0


class Said(BaseModel):
    """Something the reader says to the assistant; thread 0 opens a new conversation."""

    text: str
    study: Combination | Study | None = None
    thread: int = 0
    pins: list[Pinned] = []
    how: Literal["queue", "steer"] = "queue"  # while an answer is in the making: wait for it, or stop it


class PasswordChange(BaseModel):
    current: str = ""
    new: str
    proof: str = ""  # the brokerage secret key, when a first password is set on a connected dashboard


class StepMark(BaseModel):
    status: str  # done | skipped | waiting
    advisory_id: int | None = Field(None, strict=True, gt=0)


class PositionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    advisory_id: int = Field(gt=0, le=MAX_SAFE_SHARES)
    token: str = Field(min_length=1, max_length=128)
    action: Literal["refresh", "skip", "approve"]


class SettlementChecked(BaseModel):
    token: str = Field(min_length=1, max_length=128)  # ``plan.settling.token``, as the page was given it


class PlanMultiplier(BaseModel):
    target_shares: int = Field(0, strict=True, ge=0, le=MAX_SAFE_SHARES)
    advisory_id: int = Field(strict=True, gt=0, le=MAX_SAFE_SHARES)
    multiplier: int = Field(strict=True, gt=0, le=MAX_SAFE_SHARES)  # exact integers on the dashboard
    lots: int = Field(0, strict=True, ge=0, le=MAX_LOTS)  # the position brought to whole lots instead


class PlanWays(BaseModel):
    """How the reader chooses to carry out steps of the plan in force: by step id (``position`` for
    the holding as a whole), ``stock`` or the use of options that is the step's counterpart."""

    advisory_id: int = Field(strict=True, gt=0, le=MAX_SAFE_SHARES)
    ways: dict[str, str] = Field(min_length=1, max_length=12)


class Remark(BaseModel):
    """Something the reader says to the analyst about a stock; thread 0 opens a new conversation."""

    kind: str = "ask"  # explain | ask | challenge
    text: str = ""
    quote: str = ""  # the passage of the analysis they selected, if any
    thread: int = 0
    how: Literal["queue", "steer"] = "queue"  # while an answer is in the making: wait for it, or stop it


class StopReference(BaseModel):
    advisory_id: int
    step_id: str


class OrderTicket(BaseModel):
    """A ticket as the reader left it."""

    side: str
    type: str
    shares: float
    plan_stop: StopReference | None = None
    limit_price: float | None = None
    stop_price: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    time_in_force: str = "day"


class PlanOrders(BaseModel):
    """The resting buy orders of a plan, to be confirmed together."""

    tickets: list[OrderTicket]


class EventOutcome(BaseModel):
    """How an event of the plan turned out, as the reader says it did; none takes that back."""

    outcome: str | None = None
    advisory_id: int | None = Field(None, strict=True, gt=0)
    expected_status: Literal["waiting", "due"] | None = None
    review_fingerprint: str | None = Field(None, min_length=1, max_length=128)
    keep_plan: bool = Field(False, strict=True)


class StandingRequest(BaseModel):
    """An order to be sent later, when one step of the current plan comes due."""

    step: str
    advisory_id: int | None = Field(None, strict=True, gt=0)
    branch: str = "due"  # due for a price step; for an event, the key of one of its outcomes
    ticket: dict[str, Any]
    days: float | None = None


class WatchRequest(BaseModel, extra="forbid"):
    """One event of the plan in force signed over to a primary source: what is waited for, and the
    one order (or none) for each of the event's own outcomes."""

    advisory_id: int = Field(gt=0)
    event_id: str = Field(min_length=1, max_length=100)
    source: Literal["sec_filing", "sec_event", "rtpr_wire", "event_bundle"]
    spec: dict[str, Any]
    orders: dict[Literal["a", "b", "c"], dict[str, Any] | None]
    checks_id: str = Field(min_length=8, max_length=64)  # the checklist the reader was shown (``/checks``)
    days: float = Field(gt=0, le=14, allow_inf_nan=False)
    extended: bool = False
    replace_conflicts: bool = False
    fresh_seconds: int = Field(ge=15, le=600)
    # A 10-Q or 10-K only: send once the independent review agrees, and not on the quick reading alone.
    wait_review: bool = Field(False, strict=True)


class ChecksRequest(BaseModel, extra="forbid"):
    """Ask for the checklist a primary document will be read by, for one event of the plan in force."""

    advisory_id: int = Field(gt=0)
    event_id: str = Field(min_length=1, max_length=100)
    source: Literal["sec_filing", "sec_event", "rtpr_wire", "event_bundle"]
    spec: dict[str, Any]
    # A headline the reader wrote to rehearse a headline watch on. It is shown as theirs.
    sample: str = Field("", max_length=600)


class PriceChange(BaseModel):
    """Another price for an order already working at the broker; only the prices that order has."""

    limit_price: float | None = None
    stop_price: float | None = None


class OptionLeg(BaseModel):
    contract: str
    side: str  # buy | sell
    intent: str = "open"  # open | close


class OptionTicket(BaseModel):
    """An order in listed options as the reader left it: one leg, or two that go as one order.
    ``step`` and ``kind`` say which step of the plan it is for and as which use, where it is for one."""

    legs: list[OptionLeg]
    contracts: float
    limit_price: float  # per share; for two legs their net, negative when money is to be received
    step: str | None = None  # the step the use is the counterpart of; "position" for the holding
    kind: str | None = None  # the use, as the card names it


class OptionStanding(OptionTicket):
    """An option order to be sent once the regular session is open: one use the plan's card offers."""

    step: str  # the step the use is the counterpart of; "position" for protection of the holding
    kind: str  # the use, as the card names it


class StandingItem(BaseModel):
    """One of several orders to be confirmed in advance together: for a line of the plan an order
    in shares (``ticket``), or for a step done in options that use's order (``kind``, ``legs``,
    ``contracts``, ``limit_price``)."""

    step: str
    ticket: dict[str, Any] | None = None
    kind: str | None = None
    legs: list[OptionLeg] | None = None
    contracts: float | None = None
    limit_price: float | None = None
    days: float | None = None
    label: str = Field("", max_length=200)  # what its line goes by on the page, for the dialog to say


class StandingSet(BaseModel):
    """The orders of one plan to be confirmed in advance together, each for its own step."""

    items: list[StandingItem] = Field(min_length=1, max_length=12)
    advisory_id: int | None = Field(None, strict=True, gt=0)


class NonDelivery(BaseModel):
    client_order_id: str
    verified_with_broker: bool = Field(strict=True)


class OrderConfirmation(BaseModel):
    """The confirmation dialog's answer: which prepared order, and the click that was the reader's own."""

    confirmation: str
    confirmed: bool = False
    steps: list[str] = []  # for a plan's orders: the step each of them carries out, in order


async def _check_correction(engine: Engine, desk: Desk, symbol: str, standing_id: int) -> None:
    """Read receipts outside the urgent notification path. This never prepares an order."""
    if await desk.assess_correction(symbol, standing_id):
        engine.hub.publish("plan", {"symbol": symbol})


def build_router(engine: Engine, gate: Gate, desk: Desk, build: str) -> APIRouter:
    router = APIRouter(prefix="/api")
    store = engine.store
    robinhood = engine.connections.robinhood
    schwab = engine.connections.schwab
    tradestation = engine.connections.tradestation
    logins = engine.connections.oauth

    def oauth_unprotected() -> str | None:
        if gate.required:
            return None
        if robinhood.connected:
            return robinhood_unprotected()
        if engine.connections.schwab_configured:
            return wording.say("Charles Schwab 授权仍保存在看板上，请恢复访问密码")
        if engine.connections.tradestation_configured:
            return wording.say("TradeStation 授权仍保存在看板上，请恢复访问密码")
        return None

    oauth_sign_in = asyncio.Lock()

    def signed_in(request: Request, body: dict[str, Any]) -> JSONResponse:
        response = JSONResponse(body)
        response.set_cookie(
            SESSION_COOKIE,
            gate.issue(),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return response

    def password_ok(request: Request, password: str) -> bool:
        try:
            return gate.check(request.client.host if request.client else "unknown", password)
        except TooManyAttempts:
            raise HTTPException(429, wording.say("尝试次数过多，请几分钟后再试")) from None

    def watched(symbol: str, advisory_id: int | None = None) -> dict[str, Any]:
        watch = store.watch(symbol.upper())
        if watch is None:
            raise HTTPException(404, wording.say("{symbol} 不在自选中", symbol=symbol))
        # Short step names such as c1 and b1 are reused in every new plan.
        if (
            advisory_id is not None
            and (store.latest_advisory(watch["symbol"]) or {}).get("id") != advisory_id
        ):
            raise HTTPException(409, wording.say("操作计划已更新，请刷新后重试。"))
        return watch

    # --- session ------------------------------------------------------------------------

    def require_reader(request: Request) -> None:
        # The body may have taken time to arrive while a session was revoked.
        if not gate.required or not gate.valid(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, wording.say("需要登录"))

    @router.get("/reader-tokens")
    async def tokens(request: Request) -> list[dict[str, Any]]:
        require_reader(request)
        return store.reader_tokens()

    @router.post("/reader-tokens")
    async def issue_reader_token(body: dict[str, str], request: Request) -> dict[str, str]:
        require_reader(request)
        try:
            return {"token": gate.create_reader_token(body.get("name", ""))}
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    @router.delete("/reader-tokens/{ident}")
    async def revoke_reader_token(ident: str, request: Request) -> dict[str, bool]:
        require_reader(request)
        store.revoke_reader_token(ident)
        return {"ok": True}

    @router.get("/session")
    async def session(request: Request, response: Response) -> dict[str, Any]:
        # The language goes out before anybody has signed in: the sign-in page is written in it too.
        response.headers["Cache-Control"] = "no-store"
        page: dict[str, Any] = {"language": wording.language(), "build": build}
        if getattr(request.app.state, "desktop", False):
            page["local_desktop"] = True
        if oauth_unprotected():
            return {"auth_required": True, "authenticated": False, "password_managed_here": False, **page}
        return {
            "auth_required": gate.required,
            "authenticated": gate.valid(request.cookies.get(SESSION_COOKIE)),
            "password_managed_here": gate.managed_here,
            **page,
        }

    @router.post("/login")
    async def login(body: Login, request: Request) -> JSONResponse:
        if problem := oauth_unprotected():
            raise HTTPException(403, problem)
        if not password_ok(request, body.password):
            raise HTTPException(401, wording.say("密码不正确"))
        return signed_in(request, {"ok": True})

    @router.post("/password")
    async def change_password(body: PasswordChange, request: Request) -> JSONResponse:
        """Set, change or remove the dashboard's password. Changing an existing one needs the old one.

        A first password is asked for by somebody who is not signed in - anybody who can reach the
        page. Once a brokerage account is connected, the password is what stands between a visitor
        and that account, so it goes only to someone who can show they hold the account's key.
        """
        async with oauth_sign_in:
            return change_password_now(body, request)

    def change_password_now(body: PasswordChange, request: Request) -> JSONResponse:
        if gate.required:
            if not password_ok(request, body.current):
                raise HTTPException(401, wording.say("当前密码不正确"))
        elif body.new and (problem := oauth_unprotected()):
            raise HTTPException(403, problem)
        elif body.new and (proof := engine.connections.account_proof()):
            secret, called = proof  # compared without its white space: a pasted key is often re-wrapped
            if not hmac.compare_digest(
                "".join(body.proof.split()).encode(), "".join(secret.split()).encode()
            ):
                raise HTTPException(
                    403,
                    wording.say(
                        "这台看板已经接入券商账户：第一次设置访问密码，需要同时填写 {called}，"
                        "以确认是账户的主人在设置",
                        called=called,
                    ),
                )
        if not body.new and robinhood.connected:
            raise HTTPException(400, wording.say("请先断开 Robinhood，再取消看板访问密码"))
        if not body.new and engine.connections.tradestation_configured:
            raise HTTPException(400, wording.say("请先断开 TradeStation，再取消看板访问密码"))
        if not body.new and engine.connections.schwab_configured:
            raise HTTPException(400, wording.say("请先断开 Charles Schwab，再取消看板访问密码"))
        try:
            gate.set_password(body.new)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        engine.hub.recheck_sessions()
        store.portfolio_suspend()
        engine.intraday.suspend_tracks()
        if not gate.required:  # no password, no trading
            robinhood.disconnect()  # invalidate callbacks from any sign-in begun under the old password
            for roles in logins.values():
                for login in roles.values():
                    login.disconnect()
            engine.apply_settings({"trading": {"enabled": False}})
            return JSONResponse({"ok": True, "auth_required": False})
        store.log("system", wording.say("访问密码已更新"))
        return signed_in(request, {"ok": True, "auth_required": True})

    @router.post("/logout")
    async def logout(request: Request) -> JSONResponse:
        gate.revoke(request.cookies.get(SESSION_COOKIE))
        engine.hub.recheck_sessions()
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    # --- reference data and live events -------------------------------------------------

    @router.get("/meta")
    async def meta(compact: bool = False) -> dict[str, Any]:
        return {
            "version": __version__,
            "schema_version": store.schema_version(),
            "languages": wording.LANGUAGES,
            "stances": wording.labels(STANCES),
            "event_types": wording.labels(EVENT_TYPES),
            "tiers": wording.labels(TIER_LABELS),
            "levels": wording.labels(LEVELS),
            "triggers": wording.labels(TRIGGERS),
            "channels": describe_channels(),
            "providers": (
                {key: {"label": provider.label} for key, provider in PROVIDERS.items()}
                if compact
                else describe_providers()
            ),
            "rtpr": engine.connections.rtpr is not None,
            "rtpr_pipeline": engine.newsroom.feed("rtpr") is not None,
            "broker": engine.research.broker.label if engine.research.broker else "",
            "data_mode": engine.research.data_mode,
            "sample_answers": engine.llm.samples,
            "demo": engine.config.demo,
            "discussion_kinds": wording.labels(KINDS),
            "source_judges": wording.labels(SOURCE_JUDGES),
            "plan": {
                "availability": wording.labels(AVAILABILITY),
                "checkpoint_modes": wording.labels(CHECKPOINT_MODES),
                "judges": wording.labels(JUDGES),
                "weekdays": wording.labels(WEEKDAY_LABELS),
                "metrics": wording.labels(METRICS),
            },
        }

    def setup_state() -> dict[str, Any]:
        if engine.llm.samples:
            return {"verified": False, "proxy": None}
        return {"verified": engine.llm.status()["verified"], "proxy": engine.llm.opencodex.last_status}

    @router.get("/setup")
    async def setup() -> dict[str, Any]:
        """What is already known of the model channel, for the first-visit guide. Looks for nothing."""
        return setup_state()

    @router.post("/setup/look")
    async def look_for_models(request: Request) -> dict[str, Any]:
        """Look for the proxy and its models anew, as the guide asks. No model is asked anything."""
        own_page(request)
        if not engine.llm.samples:
            engine.llm.opencodex.forget()
            await engine.llm.proxy_status()
        return setup_state()

    @router.post("/setup/first-plan")
    async def first_plan(request: Request) -> dict[str, Any]:
        """The first analysis of each stock without one, asked for once (``Engine.first_plans``)."""
        own_page(request)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        return {"asked": engine.first_plans()}

    @router.get("/events")
    async def events(request: Request) -> StreamingResponse:
        token = request.cookies.get(SESSION_COOKIE)
        protected = gate.required
        return StreamingResponse(
            engine.hub.stream(lambda: protected == gate.required and gate.valid(token)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/overview")
    async def overview() -> dict[str, Any]:
        return {**await engine.overview(), "trading": desk.state()}

    @router.get("/portfolio/stress")
    async def portfolio_stress() -> dict[str, Any]:
        """The account under stress, read off what is on file: it asks no source and changes nothing."""
        return {"stress": engine.stress()}

    @router.get("/status")
    async def status() -> dict[str, Any]:
        return engine.status()

    @router.get("/audit.zip")
    async def export_audit(
        request: Request,
        start: date,
        end: date,
        symbol: str = Query(pattern=r"^[A-Z][A-Z0-9.-]{0,14}$"),
    ) -> Response:
        require_reader(request)
        try:
            data = await asyncio.to_thread(audit.export, store, symbol, start, end)
        except OverflowError:
            raise HTTPException(413, wording.say("请缩短导出日期范围，起止日期最多相隔 365 天。")) from None
        except BlockingIOError:
            raise HTTPException(429, wording.say("正在导出审计包，请稍后再试。")) from None
        require_reader(request)
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{symbol}-{start}-{end}.zip"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/activity")
    async def activity(limit: int = Query(ACTIVITY_LIMIT, ge=0, le=ACTIVITY_LIMIT)) -> dict[str, Any]:
        latest_error_id = store.latest_activity_error()
        return {"items": store.activity(limit) if limit else [], "latest_error_id": latest_error_id}

    @router.get("/execution-review")
    async def execution_review(
        month: str = Query("", pattern=r"^([12][0-9]{3}-(0[1-9]|1[0-2]))?$"), verify: bool = False
    ) -> dict:
        research = engine.research
        month = month or market_day().strftime("%Y-%m")
        start, end = execution.bounds(month)
        account, mode, session = research.account, research.data_mode, research.pricing_session

        def account_scope() -> str:
            current, broker = research.account, research.broker
            if not current or not current.get("id") or current.get("paper") is None or not broker:
                return ""
            return community.account_key(broker.name, current)

        scope = account_scope()
        connected = bool(scope)
        fills = await research.fills() if connected and research.account_mode == "live" else []
        if session is not research.pricing_session or scope != account_scope():
            raise HTTPException(409)

        def collect():
            with store.calibration_snapshot() as reader:
                return reader.execution_ledger(
                    iso(start - timedelta(days=10)),
                    iso(end + timedelta(days=10)),
                    mode,
                    account if connected else {},
                    scope,
                )

        triggers, orders = await asyncio.to_thread(collect)
        if session is not research.pricing_session or scope != account_scope():
            raise HTTPException(409)
        await research.execution_ends(orders, verify)
        if session is not research.pricing_session or scope != account_scope():
            raise HTTPException(409)
        days = research.recorded_sessions({row["symbol"] for row in triggers})
        return execution.monthly(month, utcnow(), triggers, orders, fills, days, connected)

    @router.get("/scorecard")
    async def scorecard() -> dict[str, Any]:
        return await engine.scorecard()

    @router.get("/scorecard/forecasts.json")
    async def forecast_summary() -> JSONResponse:
        return JSONResponse(
            await engine.forecast_summary(),
            headers={"Content-Disposition": 'attachment; filename="quantpixie-forecasts.json"'},
        )

    @router.get("/team")
    async def team() -> dict[str, Any]:
        """The service as a team: the roles, the one table of triggers, the reader's desk, a week's tally."""
        return {**await engine.team(), "trading": desk.state()}

    @router.post("/stocks/{symbol}/brief")
    async def quick_brief(symbol: str) -> dict[str, Any]:
        """A small model's few lines on one stock against its plan; said, kept nowhere, changing nothing."""
        watch = watched(symbol)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        try:
            said = await engine.brief(watch["symbol"])
        except LLMError as error:
            raise HTTPException(
                502,
                wording.say(
                    "摘要生成失败，请到「模型 → 任务与提示词」查看任务记录。详情：{error}", error=str(error)
                ),
            ) from error
        if said is None:
            raise HTTPException(
                409, wording.say("{symbol} 还没有计划，先等首次研判完成", symbol=watch["symbol"])
            )
        return said

    # --- watchlist ----------------------------------------------------------------------

    @router.get("/symbols")
    async def symbols(q: str = "") -> list[dict[str, str]]:
        return await engine.search_symbols(q)

    @router.post("/watchlist")
    async def add_watch(body: SymbolBody) -> dict[str, Any]:
        try:
            return await engine.add_symbol(body.symbol)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.patch("/watchlist/{symbol}")
    async def update_watch(symbol: str, body: WatchPatch) -> dict[str, Any]:
        watch = watched(symbol)
        fields = body.model_dump(exclude_unset=True)
        automatic = fields.pop("comparison_auto", None) or []
        if "muted" in fields:
            fields["muted"] = int(bool(fields["muted"]))
        if fields.get("peers") is not None:
            try:
                fields["peers"] = peers_named(fields["peers"], watch["symbol"])
            except ValueError as error:
                raise HTTPException(
                    422,
                    wording.say("同行最多填 {most} 个", most=MAX_PEERS)
                    if str(error).isdigit()
                    else wording.say("“{symbol}”不像一个股票代码", symbol=str(error)),
                ) from error
        for fund in ("sector_etf", "theme_etf"):
            if fields.get(fund) is not None:
                try:
                    fields[fund] = next(iter(peers_named([fields[fund]], "")), "")
                except ValueError as error:
                    raise HTTPException(
                        422, wording.say("“{symbol}”不像一个股票代码", symbol=str(error))
                    ) from error
        # null clears a position's figures; these are never null
        for unsaid in ("peers", "sector_etf", "theme_etf", "comparison_hint"):
            if fields.get(unsaid, "") is None:
                del fields[unsaid]
        if any(field in fields for field in automatic):
            raise HTTPException(422, wording.say("同一项不能同时手动保存和恢复自动查找"))
        if "comparison_hint" in fields:
            fields["comparison_hint"] = fields["comparison_hint"].strip()
            if fields["comparison_hint"] != watch.get("comparison_hint", ""):
                # A new hint is for the next search: what the agent filled is looked for again by it.
                automatic = [
                    *automatic,
                    *(
                        field
                        for field in COMPARISON_FIELDS
                        if field not in fields
                        and field not in automatic
                        and comparison_source(watch, field) != "reader"
                    ),
                ]
        store.update_watch(watch["symbol"], fields, automatic=automatic)
        if automatic or any(field in fields for field in COMPARISON_FIELDS):
            engine.comparison_changed(watch["symbol"])
        return watched(symbol)

    @router.delete("/watchlist/{symbol}")
    async def remove_watch(symbol: str) -> dict[str, bool]:
        engine.remove_symbol(watched(symbol)["symbol"])
        return {"ok": True}

    # --- stocks -------------------------------------------------------------------------

    @router.get("/stocks/{symbol}")
    async def stock(symbol: str, card: bool = False) -> dict[str, Any]:
        watch = watched(symbol)
        view = engine.action_card(watch) if card else await engine.stock(watch["symbol"])
        if view is None:
            raise HTTPException(404, wording.say("未找到该股票"))
        for event in ((view.get("plan") or {}).get("graph") or {}).get("events", []):
            event["filing_form"] = filing_form(event)
        return {**view, "trading": desk.state()}

    @router.get("/stocks/{symbol}/facts")
    async def company_facts(symbol: str) -> dict[str, Any]:
        return {"items": store.company_facts(watched(symbol)["symbol"])}

    @router.get("/stocks/{symbol}/progress")
    async def analysis_progress(symbol: str) -> dict[str, Any]:
        """What the analysis under way has said so far; the rest arrives as ``progress`` events."""
        return engine.progress(watched(symbol)["symbol"])

    @router.get("/work/{key:path}")
    async def work_progress(key: str) -> dict[str, Any]:
        """What other model work a page waits on has said so far (``Engine.following``); the rest arrives
        as ``work`` events. Empty when nothing is under way by that name."""
        return engine.work(key)

    # --- the plan and the conversation about it -------------------------------------------

    @router.post("/plan/suggestions")
    async def suggestions(symbol: str = "", advisory_id: int | None = Query(None, gt=0)) -> dict[str, Any]:
        """Rank current evidence on request. There is no order, watch or plan write here."""
        if symbol:
            symbol = watched(symbol, advisory_id)["symbol"]
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        if engine.llm.samples:
            raise HTTPException(409, sample_answers.unavailable())
        try:
            return await allocation.suggest(engine, symbol, advisory_id)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        except LLMError as error:
            raise HTTPException(502, wording.say("建议暂时无法生成，仍可手动设置股数。")) from error

    @router.post("/stocks/{symbol}/plan/multiplier")
    async def set_plan_multiplier(symbol: str, body: PlanMultiplier) -> dict[str, bool]:
        try:
            engine.planner.set_multiplier(
                watched(symbol), body.advisory_id, body.multiplier, body.lots, body.target_shares
            )
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"ok": True}

    @router.post("/stocks/{symbol}/plan/ways")
    async def set_plan_ways(symbol: str, body: PlanWays) -> dict[str, Any]:
        """The reader chooses how steps of the plan are carried out: in shares, or with the use of
        options that is their counterpart. Sends nothing; says which orders confirmed in advance
        the choice took out of service."""
        try:
            return {"ok": True, "void": engine.planner.set_ways(watched(symbol), body.advisory_id, body.ways)}
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/stocks/{symbol}/plan/steps/{step_id}")
    async def mark_plan_step(symbol: str, step_id: str, body: StepMark) -> dict[str, bool | int]:
        """The reader says what they did about a step of the plan."""
        try:
            voided = engine.planner.settle(watched(symbol, body.advisory_id)["symbol"], step_id, body.status)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        return {"ok": True, "voided": voided}

    @router.post("/stocks/{symbol}/plan/position-checks/{step_id}")
    async def decide_position(symbol: str, step_id: str, body: PositionDecision) -> dict:
        """Approve a split for preview only. The ordinary confirmation is still required to submit."""
        watch = watched(symbol, body.advisory_id)
        ref = {"advisory_id": body.advisory_id, "step_id": step_id, "token": body.token}
        try:
            result = engine.position_reviews.act(watch["symbol"], ref, body.action)
            if body.action == "refresh":
                await asyncio.shield(result)
                return {"ok": True}
            if body.action == "approve":
                return await desk.prepare(watch, result)
            return result
        except TradingRefused as refusal:
            if body.action == "approve" and refusal.status == 409:
                engine.position_reviews.follow(watch["symbol"])
            raise HTTPException(refusal.status, str(refusal)) from refusal
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/stocks/{symbol}/plan/settlement")
    async def checked_plan_settlement(symbol: str, body: SettlementChecked) -> dict[str, bool]:
        """The reader says they have looked into what became of expired puts still in doubt
        (``plan.settling``), naming what they were shown by its token. Sends nothing."""
        try:
            engine.planner.checked_settlement(watched(symbol)["symbol"], body.token)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"ok": True}

    @router.post("/stocks/{symbol}/plan/events/{event_id}")
    async def resolve_plan_event(symbol: str, event_id: str, body: EventOutcome) -> dict[str, Any]:
        """The reader says how an event turned out: the plan moves on to the steps written for that."""
        try:
            watch = watched(symbol, body.advisory_id)
            if body.review_fingerprint is not None or body.keep_plan:
                if not (
                    body.advisory_id and body.outcome and body.review_fingerprint and engine.planner.reviews
                ):
                    raise HTTPException(409, wording.say("复核依据、计划或授权已变化，请刷新后再决定。"))
                try:
                    changes = await engine.reviews.approve(
                        watch["symbol"],
                        body.advisory_id,
                        event_id,
                        body.outcome,
                        body.review_fingerprint,
                        keep=body.keep_plan,
                    )
                except ValueError as error:
                    raise HTTPException(409, str(error)) from error
                return {"ok": True, "changes": changes}
            if (
                body.expected_status
                and engine.planner.event_status(watch["symbol"], event_id) != body.expected_status
            ):
                raise HTTPException(409, wording.say("操作计划已更新，请刷新后重试。"))
            changes = engine.planner.resolve(watch["symbol"], event_id, body.outcome)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        return {"ok": True, "changes": changes}

    @router.get("/stocks/{symbol}/discussion")
    async def discussion(symbol: str, thread: int = 0) -> dict[str, Any]:
        """One conversation with the analyst about a stock (the one last spoken in unless told
        otherwise), and the others there are."""
        return engine.discussion.view(watched(symbol)["symbol"], thread) | {"ready": engine.llm.ready}

    @router.post("/stocks/{symbol}/discussion")
    async def discuss(symbol: str, body: Remark) -> dict[str, Any]:
        """Say something to the analyst; the answer arrives by itself and is announced on the event stream."""
        watch = watched(symbol)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        try:
            said = engine.discuss(watch["symbol"], body.kind, body.text, body.quote, body.thread, body.how)
            return said | {"ready": True}
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.delete("/stocks/{symbol}/discussion/messages/{answer_id}")
    async def withdraw_remark(symbol: str, answer_id: int) -> dict[str, Any]:
        """Take back what the reader said to the analyst that is still waiting its turn."""
        symbol = watched(symbol)["symbol"]
        try:
            return engine.discussion.withdraw(symbol, answer_id) | {"ready": engine.llm.ready}
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/stocks/{symbol}/discussion/{answer_id}/reanalyse")
    async def reanalyse_after_discussion(symbol: str, answer_id: int) -> dict[str, Any]:
        """Redo the analysis in the light of a discussion; the reader's view is kept as their note."""
        watch = watched(symbol)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        try:
            engine.reanalyse_after(watch["symbol"], answer_id)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        return {"ok": True, "state": engine.job_state(watch["symbol"])}

    @router.delete("/stocks/{symbol}/discussion/{thread}")
    async def forget_discussion(symbol: str, thread: int) -> dict[str, Any]:
        """Delete one conversation with the analyst; the others stay as they are."""
        symbol = watched(symbol)["symbol"]
        engine.store.drop_discussion_thread(symbol, thread)
        return engine.discussion.view(symbol) | {"ready": engine.llm.ready}

    # --- the assistant: it answers and proposes; what it proposes is done only by these doors ---

    @router.get("/assistant")
    async def assistant(thread: int = 0) -> dict[str, Any]:
        return engine.assistant.view(thread)

    @router.post("/assistant")
    async def ask_assistant(body: Said) -> dict[str, Any]:
        """Say something to the assistant; the answer comes by itself, announced on the event stream."""
        try:
            return engine.converse(
                body.text, body.thread, [pin.model_dump() for pin in body.pins], body.how, body.study
            )
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.delete("/assistant/messages/{answer_id}")
    async def withdraw_question(answer_id: int) -> dict[str, Any]:
        """Take back a question still waiting its turn."""
        try:
            return engine.assistant.withdraw(answer_id)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.delete("/assistant/{thread}")
    async def forget_conversation(thread: int) -> dict[str, Any]:
        engine.assistant.drop(thread)
        return engine.assistant.view()

    @router.post("/assistant/proposals/{proposal_id}")
    async def apply_proposal(proposal_id: str) -> dict[str, Any]:
        """The reader's own click on something the assistant proposed: the one way it is ever carried out."""
        try:
            return await engine.assistant.apply(proposal_id)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.delete("/assistant/proposals/{proposal_id}")
    async def dismiss_proposal(proposal_id: str) -> dict[str, Any]:
        try:
            return engine.assistant.dismiss(proposal_id)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    # --- orders: placed only when the reader confirms a ticket --------------------------

    @router.get("/stocks/{symbol}/orders")
    async def orders(symbol: str, card: bool = False) -> dict[str, Any]:
        return await desk.orders(watched(symbol)["symbol"], fills=not card)

    @router.post("/stocks/{symbol}/orders/confirmation")
    async def prepare_order(symbol: str, ticket: OrderTicket) -> dict[str, Any]:
        """Check a ticket against the account as it is now; the answer is what the dialog shows."""
        try:
            return await desk.prepare(watched(symbol), ticket.model_dump())
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/orders")
    async def submit_order(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("订单需要先在确认框里确认"))
        try:
            watch = watched(symbol)
            try:
                return await desk.submit(watch, answer.confirmation)
            finally:
                engine.position_reviews.follow(watch["symbol"])
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/options/orders/confirmation")
    async def prepare_option_order(symbol: str, ticket: OptionTicket) -> dict[str, Any]:
        """Check an order in the stock's options against the account and the quotes as they are now.
        One that is for a step of the plan says so (``step``, ``kind``), and is taken as that use."""
        watch = watched(symbol)
        order = ticket.model_dump(include={"legs", "contracts", "limit_price"})
        try:
            if ticket.step is None:
                return await desk.prepare_option(watch, order)
            terms = engine.planner.option_terms(watch["symbol"], ticket.step, ticket.kind or "")
            filed = {key: terms[key] for key in ("advisory_id", "step_id")}
            return await desk.prepare_option(watch, order, **filed)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/options/orders")
    async def submit_option_order(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("委托需要先在确认框里确认"))
        try:
            return await desk.submit_option(watched(symbol), answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/orders/{order_id}/change/confirmation")
    async def prepare_order_change(symbol: str, order_id: str, body: PriceChange) -> dict[str, Any]:
        """Check new prices for a working order against the account and the order as they are now."""
        try:
            return await desk.prepare_change(watched(symbol), order_id, body.model_dump(exclude_none=True))
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/orders/change")
    async def submit_order_change(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("改价需要先在确认框里确认"))
        try:
            return await desk.submit_change(watched(symbol), answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/plan/orders/confirmation")
    async def prepare_plan_orders(symbol: str, body: PlanOrders) -> dict[str, Any]:
        """Check a plan's resting buy orders together; the answer is what the one dialog shows."""
        try:
            return await desk.prepare_plan(watched(symbol), [ticket.model_dump() for ticket in body.tickets])
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/plan/orders")
    async def submit_plan_orders(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("订单需要先在确认框里确认"))
        watch = watched(symbol)
        try:
            outcome = await desk.submit_plan(watch, answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        for step, order in zip(answer.steps, outcome["orders"], strict=False):
            if order["status"] == "submitted":  # resting at the broker: the plan's step is taken care of
                with contextlib.suppress(ValueError):
                    engine.planner.settle(watch["symbol"], step, "done")
        return outcome

    # --- orders confirmed in advance, for one step of the plan --------------------------------

    @router.get("/event-monitors")
    async def event_monitors(symbol: str = "") -> dict:
        return event_view.view(engine, symbol.strip().upper())

    @router.get("/event-monitors/filtered")
    async def filtered_headlines() -> dict:
        return {"items": event_view.filtered(engine)}

    @router.post("/event-monitors/preview")
    async def preview_monitor(body: MonitorRequest) -> dict:
        try:
            return engine.discovery.preview(body)
        except ValueError as err:
            raise HTTPException(409, str(err)) from err

    @router.post("/event-monitors")
    async def save_monitor(body: MonitorRequest) -> dict:
        try:
            return engine.discovery.save(body)
        except ValueError as err:
            raise HTTPException(409, str(err)) from err

    @router.put("/event-monitors/{ident}")
    async def switch_monitor(ident: str, body: MonitorAction) -> dict:
        try:
            return engine.discovery.toggle(ident, body)
        except ValueError as err:
            raise HTTPException(409, str(err)) from err

    def source_check(source: str = "") -> None:
        if source == BUNDLE:
            if not engine.source_ready(bundle=True):
                raise HTTPException(409, wording.say("请开启事件监测、事件狙击和已选的判读模型。"))
            return
        if not engine.source_ready():
            raise HTTPException(409, wording.say("请在设置中开启事件狙击、SEC 数据和所选的判读模型。"))

    @router.get("/stocks/{symbol}/event-watch")
    async def event_watches(symbol: str) -> dict[str, Any]:
        """The events of this stock signed over to a primary source, each with its outcomes' orders."""
        watch = watched(symbol)
        rows = desk.watches(watch["symbol"])
        for row in rows:
            for order in row["orders"]:
                if order["correction_available"] and not order.get("assessment"):
                    engine._spawn(_check_correction(engine, desk, watch["symbol"], order["id"]))
        return {
            "watches": rows,
            "cik": watch.get("cik"),
            "discovery": True,
            "blocked_reason": ""
            if engine.source_ready() or engine.source_ready(bundle=True)
            else wording.say("请在设置中开启事件狙击、SEC 数据和所选的判读模型。"),
        }

    compiled: dict[str, dict[str, Any]] = {}  # checklists shown and not yet signed, newest last

    # Short HTTP receipts for long model rehearsals. The watcher owns running tasks through shutdown.
    jobs: dict[str, tuple[str, dict[str, Any], asyncio.Task, float]] = {}

    def source_spec(
        watch: dict[str, Any], source: str, spec: dict[str, Any], aid: int, eid: str
    ) -> dict[str, Any]:
        if source == BUNDLE and engine.bundles:
            try:
                return engine.bundles.terms(watch["symbol"], aid, eid, spec)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
        # Whose document it is comes from the watchlist, never from the page or a model.
        if source == HEADLINE_SOURCE:
            # A headline needs no filer's number: the stock is the watched one, and the names it
            # has to use for the company are the reader's to sign.
            if engine.settings["trading"]["standing_on_wire"] is not True:
                raise HTTPException(409, wording.say("请在设置中开启“RTPR 标题单独触发”。"))
            if not engine.wire_source():
                raise HTTPException(409, wording.say("请启用 RTPR 入库与提醒，并等待推送连接就绪。"))
            due = day(spec.get("due"))
            if spec.get("form") != HEADLINE_FORM or spec.get("period") or not due or due < market_day():
                raise HTTPException(400, wording.say("请核对公告类型和监测截止日。临时公告无需报告期。"))
            try:
                names = headline_names(spec.get("names"))
            except ValueError:
                raise HTTPException(
                    400, wording.say("请填写标题中须出现的公司名称：1 到 6 个，每个 2 到 60 个字符。")
                ) from None
            named = {"symbol": watch["symbol"], "form": HEADLINE_FORM, "period": "", "due": due.isoformat()}
            return named | {"names": names}
        try:
            company = int(watch.get("cik") or 0)
        except ValueError:
            company = 0
        if not company:
            raise HTTPException(400, wording.say("无法核实这家公司的 SEC 注册编号（CIK）。"))
        if source == "sec_event":
            due = day(spec.get("due"))
            if spec.get("form") == WIRE_FORM and not engine.wire_source():
                raise HTTPException(409, wording.say("请启用 RTPR 入库与提醒，并等待推送连接就绪。"))
            if spec.get("form") not in EVENT_FORMS or spec.get("period") or not due or due < market_day():
                raise HTTPException(400, wording.say("请核对公告类型和监测截止日。临时公告无需报告期。"))
            return {"cik": company, "form": spec["form"], "period": "", "due": due.isoformat()}
        return {key: spec.get(key) for key in ("form", "period", "due")} | {"cik": company}

    def awaited_event(symbol: str, advisory_id: int, event_id: str, *, cross: bool = False) -> dict[str, Any]:
        plan = engine.planner.view(symbol, None) or {}
        event = next(
            (
                row
                for row in (plan.get("graph") or {}).get("events", ())
                if row["id"] == event_id and row.get("awaited") and not row.get("by_indicator")
            ),
            None,
        )
        if plan.get("advisory_id") != advisory_id or event is None:
            raise HTTPException(409, wording.say("这件事不在现在的计划里，或已经有了结果：请刷新后再试"))
        if (event.get("verdict") or {}).get("held"):
            raise HTTPException(409, wording.say("你已撤回结果。请在本计划中手动确认这件事。"))
        if not cross and checkpoints.issuer(event, symbol) != symbol:
            raise HTTPException(409, wording.say("此事件取证于另一家公司，不能用本股的公告签署委托。"))
        return event

    @router.get("/stocks/{symbol}/event-watch/draft")
    async def draft_event_watch(
        symbol: str, advisory_id: int, event_id: str, discovery: bool = False
    ) -> dict[str, Any]:
        watch = watched(symbol)
        awaited_event(watch["symbol"], advisory_id, event_id, cross=discovery)
        quote = engine.research.quote(watch["symbol"]) or {}
        position = engine.research.position(watch, quote.get("price"))
        plan = engine.planner.view(watch["symbol"], position) or {}
        event = next(e for e in plan["graph"]["events"] if e["id"] == event_id)
        rows = []
        issuer = checkpoints.issuer(event, watch["symbol"])
        if (
            issuer == watch["symbol"]
            and filing_form(event) in FORMS
            and not (event.get("source") or {}).get("period")
            and watch.get("cik")
            and engine.settings["sources"]["sec_filings"]
        ):
            try:
                rows = await filing_rows(engine.sec, str(watch["cik"]), event)
            except (SourceError, ValueError, KeyError):
                pass  # A partial draft stays editable; no guessed date or authorization.
        awaited_event(watch["symbol"], advisory_id, event_id, cross=discovery)
        draft: dict[str, Any] = {"wait_seconds": WAIT_SECONDS} | watch_draft(
            event,
            rows,
            plan.get("price"),
            quote,
            wire=bool(engine.wire_source()),
            headline=engine.settings["trading"]["standing_on_wire"] is True,
            names=issuer_names(watch.get("name") or "", watch["symbol"]),
        )
        if discovery:
            try:
                point = engine.discovery._point(watch["symbol"], advisory_id, event_id)
            except ValueError as err:
                raise HTTPException(409, str(err)) from err
            issuer = checkpoints.issuer(point, watch["symbol"])
            with contextlib.suppress(ValueError):
                draft["monitor"] = engine.discovery.preview(
                    MonitorRequest(symbol=watch["symbol"], advisory_id=advisory_id, event_id=event_id)
                )
            forms = event_policy.forms_for(
                point, watch["symbol"], bool((store.watch(issuer) or {}).get("cik"))
            )
            draft["issuer"] = issuer
            draft["cross"] = issuer != watch["symbol"]
            draft["bundle_forms"] = forms
            draft["bundle_ready"] = engine.source_ready(bundle=True)
            draft["legacy_ready"] = engine.source_ready()
            draft["media_ready"] = engine.settings["trading"]["standing_on_media"] is True
            if forms and (not draft["spec"]["form"] or draft["cross"]):
                form = forms[0]
                due = day((event.get("at") or "")[:10]) or market_day() + timedelta(days=13)
                draft.update(
                    source=BUNDLE,
                    spec={"form": form, "period": "", "due": str(due)},
                    days=max(1, min(14, (due - market_day()).days + 1)),
                    fresh_seconds=300 if form == PAIR else 180,
                )
                if not filing_form(event) and draft["notes"]:
                    draft["notes"] = draft["notes"][1:]
                draft["notes"].append(wording.say("请核对要签署的来源。仅关注线索可直接设置监测，不必签署。"))
        return draft

    @router.post("/stocks/{symbol}/event-watch/checks", response_model=None)
    async def compile_event_checks(
        symbol: str, body: ChecksRequest, background: bool = False, after: str = ""
    ):
        """Old callers can still wait. The dashboard gets a receipt and reconnects to the same work."""
        watch = watched(symbol)
        source_check(body.source)
        event = awaited_event(watch["symbol"], body.advisory_id, body.event_id, cross=body.source == BUNDLE)
        spec = source_spec(watch, body.source, body.spec, body.advisory_id, body.event_id)
        asked = {
            "what": event.get("what") or "",
            "question": event.get("question") or "",
            "outcomes": [
                {
                    "key": row["key"],
                    "label": row.get("label") or "",
                    "criteria": row.get("evidence") or row.get("then") or "",
                }
                for row in event.get("outcomes", ())
            ],
        }
        symbol = watch["symbol"]
        binding = {
            "advisory_id": body.advisory_id,
            "event_id": body.event_id,
            "source": body.source,
            "spec": spec,
            "sample": " ".join(body.sample.split()) if body.source in (HEADLINE_SOURCE, BUNDLE) else "",
            "event": asked,
            # The list is rehearsed by the reader it will be read by, and signed for that one only:
            # with a decision model, that model and no other (``Engine.apply_settings``).
            "judge": engine.settings["trading"]["source_judge"],
            "decision_model": engine.jev.model_id
            if engine.settings["trading"]["source_judge"] == "jev"
            else "",
        }
        now = monotonic()
        for token, (_, _, task, started) in list(jobs.items()):
            if task.done() and now - started > 900:
                del jobs[token]
        token = None
        for existing, (stock, old, task, _) in reversed(jobs.items()):
            if stock == symbol and binding == old:
                if not task.done() or (
                    existing != after and not task.cancelled() and task.exception() is None
                ):
                    token = existing
                break
        if token is None:
            if len(jobs) >= 20:
                oldest = next((k for k, (_, _, t, _) in jobs.items() if t.done()), None)
                if oldest:
                    del jobs[oldest]
            if sum(not t.done() for _, _, t, _ in jobs.values()) >= 4:
                raise HTTPException(429, wording.say("已有多份清单正在生成，请稍后重试。"))
            token = uuid4().hex
            # What the model writes while it drafts the list is followed live, until the job is over.
            told = engine.begin_work(f"criteria:{token}")
            compiler = engine.bundles if body.source == BUNDLE else engine.event_watcher
            task = compiler.start_compile(  # type: ignore[union-attr]
                body.source,
                spec,
                event=asked,
                judge=binding["judge"],
                heard=told.hear,
                sample=binding["sample"],
            )
            task.add_done_callback(lambda _, key=f"criteria:{token}", told=told: engine.end_work(key, told))
            jobs[token] = symbol, binding, task, now
        if background:
            return JSONResponse(
                {"job_id": token, "status": "running" if not task.done() else "ready"}, status_code=202
            )
        return await checklist_result(binding, task)

    @router.get("/stocks/{symbol}/event-watch/checks/{job_id}", response_model=None)
    async def event_checks_result(symbol: str, job_id: str):
        watch = watched(symbol)
        job = jobs.get(job_id)
        if not job or watch["symbol"] != job[0]:
            raise HTTPException(404, wording.say("这次清单任务已不在服务中，请重新生成。"))
        _, binding, task, _ = job
        source_check(binding["source"])
        if not task.done():
            return JSONResponse(
                {"job_id": job_id, "status": "running"},
                status_code=202,
                headers={"Cache-Control": "no-store"},
            )
        awaited_event(
            watch["symbol"], binding["advisory_id"], binding["event_id"], cross=binding["source"] == BUNDLE
        )
        return JSONResponse(await checklist_result(binding, task), headers={"Cache-Control": "no-store"})

    async def checklist_result(binding, task):
        try:
            made = await asyncio.shield(task)
        except (LLMError, SourceError, ValueError, TimeoutError) as error:
            raise HTTPException(
                502, wording.say("核对清单没有生成：{error}", error=str(error) or type(error).__name__)
            ) from error
        checks_id = hashlib.sha256(repr((binding, made["checks"])).encode()).hexdigest()[:32]
        compiled[checks_id] = made | binding
        while len(compiled) > 20:
            compiled.pop(next(iter(compiled)))
        return {"checks_id": checks_id, **made}

    @router.post("/stocks/{symbol}/event-watch/confirmation")
    async def prepare_event_watch(symbol: str, body: WatchRequest) -> dict[str, Any]:
        """Check what the reader wants a primary document to settle; the answer is what the dialog shows."""
        watch = watched(symbol)
        source_check(body.source)
        asked = body.model_dump(mode="json")
        asked["spec"] = source_spec(watch, body.source, body.spec, body.advisory_id, body.event_id)
        made = compiled.get(asked.pop("checks_id"))
        bound = ("advisory_id", "event_id", "source", "spec")
        if made is None or any(made[key] != asked[key] for key in bound):
            raise HTTPException(409, wording.say("核对清单已经失效或对不上这件事，请重新生成"))
        event = made["event"]
        if body.source in ("sec_event", HEADLINE_SOURCE, BUNDLE):
            if body.source == "sec_event":
                asked["spec"]["issuer"] = made["issuer"]
            # Use the planner's actual local schedule, including its time zone, for a date-only event.
            current = awaited_event(
                watch["symbol"], body.advisory_id, body.event_id, cross=body.source == BUNDLE
            )
            event = event | {"due": current.get("due")}
        if made.get("judge", "jev") != engine.settings["trading"]["source_judge"]:
            raise HTTPException(409, wording.say("判读模型已更换。请重新生成核对清单并演练。"))
        if made.get("judge", "jev") == "jev" and made.get("decision_model") != engine.jev.model_id:
            raise HTTPException(
                409, wording.say("这份清单是按另一个决策模型演练的：决策模型已经换过，请重新生成")
            )
        try:
            return await desk.prepare_watch(
                watch, **asked, event=event, checks=made["checks"], rehearsal=made["rehearsal"]
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/event-watch/authorise")
    async def authorise_event_watch(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("预授权需要先在确认框里确认"))
        source_check(desk.prepared_source(answer.confirmation))
        try:
            listed = desk.authorise_watch(watched(symbol), answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine._wakes["event_source"].set()
        engine._wakes["event_bundle"].set()
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        return {"watches": listed}

    @router.delete("/stocks/{symbol}/event-watch/{watch_id}")
    async def revoke_event_watch(symbol: str, watch_id: int) -> dict[str, bool]:
        try:
            desk.revoke_watch(watched(symbol)["symbol"], watch_id)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        return {"ok": True}

    @router.post("/stocks/{symbol}/event-watch/orders/{standing_id}/correction/confirmation")
    async def prepare_watch_correction(symbol: str, standing_id: int) -> dict[str, Any]:
        """The review disagreed after an order went out: preview the order that undoes what filled."""
        try:
            return await desk.prepare_correction(watched(symbol), standing_id)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/event-watch/orders/{standing_id}/correction")
    async def submit_watch_correction(
        symbol: str, standing_id: int, answer: OrderConfirmation
    ) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("订单需要先在确认框里确认"))
        try:
            return await desk.submit_correction(watched(symbol), standing_id, answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.get("/stocks/{symbol}/options/after-event")
    async def after_event(
        symbol: str, budget_pct: float | None = None, budget_usd: float | None = None
    ) -> dict[str, Any]:
        """One stock the morning after its next event, and the ways through it at one risk budget:
        an estimate to read. It drafts no order and sizes no plan."""
        if budget_pct is not None and not (math.isfinite(budget_pct) and 0 < budget_pct <= 100):
            raise HTTPException(400, wording.say("风险预算要在净值的 0 到 100% 之间"))
        stock = watched(symbol)["symbol"]
        if budget_usd is not None:
            equity = finite((engine.research.account or {}).get("equity"))
            if budget_pct is not None or not equity or not 0 < budget_usd <= equity:
                raise HTTPException(
                    400, wording.say("请用一种单位填写风险预算。美元金额须大于零且不超过账户净值。")
                )
        return await engine.after_event(stock, budget_pct, budget_usd=budget_usd)

    @router.get("/stocks/{symbol}/standing")
    async def standing_orders(symbol: str) -> list[dict[str, Any]]:
        return desk.standing(watched(symbol)["symbol"])

    @router.post("/stocks/{symbol}/standing/confirmation")
    async def prepare_standing_order(symbol: str, body: StandingRequest) -> dict[str, Any]:
        """Check an order to be sent when a step comes due; the answer is what the dialog shows."""
        watch = watched(symbol, body.advisory_id)
        try:
            # Confirmed for the hours before and after the session too: the step must have a moment there.
            extended = body.ticket.get("extended_pct") is not None
            terms = engine.planner.standing_terms(
                watch["symbol"],
                body.step,
                body.branch,
                extended,
                event=body.ticket.get("event_day") is not None,
            )
            return await desk.prepare_standing(
                watch, body.ticket, step_id=body.step, branch=body.branch, days=body.days, **terms
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/options/standing/confirmation")
    async def prepare_option_standing(symbol: str, body: OptionStanding) -> dict[str, Any]:
        """Check an option order to be sent once the session is open; the answer is what the dialog
        shows. It is put on file, and taken back, as any order confirmed in advance is."""
        watch = watched(symbol)
        try:
            terms = engine.planner.option_terms(watch["symbol"], body.step, body.kind)
            return await desk.prepare_option_standing(
                watch,
                body.model_dump(include={"legs", "contracts", "limit_price"}),
                branch=body.kind,
                **terms,
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/plan/standing/confirmation")
    async def prepare_plan_standing(symbol: str, body: StandingSet) -> dict[str, Any]:
        """Check the orders of one plan that are to be confirmed in advance together, each as one
        confirmed alone is; the answer is what the one dialog shows, every order in full, and the
        ones that did not pass with the reason."""
        watch, items, left_out = watched(symbol, body.advisory_id), [], []
        for item in body.items:
            try:
                if item.ticket is not None:
                    extended = item.ticket.get("extended_pct") is not None
                    terms = engine.planner.standing_terms(
                        watch["symbol"],
                        item.step,
                        "due",
                        extended,
                        event=item.ticket.get("event_day") is not None,
                    )
                    filed = {"ticket": item.ticket, "step_id": item.step, "branch": "due", "days": item.days}
                else:
                    terms = engine.planner.option_terms(watch["symbol"], item.step, item.kind or "")
                    order = item.model_dump(include={"legs", "contracts", "limit_price"})
                    filed = {"ticket": order, "branch": item.kind}
            except ValueError as error:
                left_out.append({"step": item.step, "label": item.label, "why": str(error)})
                continue
            items.append(filed | terms | {"label": item.label})
        try:
            return await desk.prepare_standing_together(watch, items, left_out)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal

    @router.post("/stocks/{symbol}/plan/standing")
    async def authorise_plan_standing(symbol: str, answer: OrderConfirmation) -> dict[str, Any]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("预授权需要先在确认框里确认"))
        try:
            outcome = desk.authorise_together(watched(symbol), answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        engine.confirmed_in_advance(symbol.upper())  # a price already beyond a line is its moment
        return outcome

    @router.post("/stocks/{symbol}/standing")
    async def authorise_standing_order(symbol: str, answer: OrderConfirmation) -> list[dict[str, Any]]:
        if not answer.confirmed:
            raise HTTPException(400, wording.say("预授权需要先在确认框里确认"))
        try:
            listed = desk.authorise(watched(symbol), answer.confirmation)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        engine.confirmed_in_advance(symbol.upper())  # a price already beyond the line is its moment
        return listed

    @router.delete("/stocks/{symbol}/standing/{standing_id}")
    async def revoke_standing_order(symbol: str, standing_id: int) -> dict[str, bool]:
        try:
            desk.revoke(watched(symbol)["symbol"], standing_id)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        return {"ok": True}

    @router.post("/stocks/{symbol}/standing/{standing_id}/non-delivery")
    async def confirm_non_delivery(symbol: str, standing_id: int, answer: NonDelivery) -> dict[str, bool]:
        try:
            await desk.confirm_non_delivery(
                watched(symbol)["symbol"],
                standing_id,
                answer.client_order_id,
                verified_with_broker=answer.verified_with_broker,
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("plan", {"symbol": symbol.upper()})
        return {"ok": True}

    @router.post("/stocks/{symbol}/orders/{client_order_id}/dismiss")
    async def dismiss_order(symbol: str, client_order_id: str) -> dict[str, bool]:
        """The reader checked with the broker: this unanswered order was never placed."""
        try:
            await desk.dismiss(watched(symbol)["symbol"], client_order_id)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        return {"ok": True}

    @router.delete("/orders/{order_id}")
    async def cancel_order(order_id: str) -> dict[str, bool]:
        try:
            await desk.cancel(order_id)
        except ValueError:
            raise HTTPException(400, wording.say("订单编号不正确")) from None
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        return {"ok": True}

    @router.get("/stocks/{symbol}/chart")
    async def chart(
        symbol: str,
        interval: str = Query("1d", pattern="^(" + "|".join(CHART_INTERVALS) + ")$"),
        span: str = Query("1Y", alias="range", pattern="^(" + "|".join(CHART_RANGES) + ")$"),
        extended: bool = False,
    ) -> dict[str, Any]:
        return await engine.chart(watched(symbol)["symbol"], interval, span, extended)

    @router.get("/stocks/{symbol}/chart/tail")
    async def chart_tail(
        symbol: str,
        interval: str = Query(..., pattern="^(" + "|".join(INTRADAY) + ")$"),
        since: int = Query(..., ge=0),
        closed_by: int = Query(..., ge=0),
        extended: bool = False,
    ) -> dict[str, Any]:
        """The newest bars of an intraday chart read again once their time is over, for a page to
        set beside the ones it drew."""
        return await engine.chart_tail(watched(symbol)["symbol"], interval, extended, since, closed_by)

    @router.put("/stocks/{symbol}/background")
    async def edit_background(symbol: str, body: BackgroundBrief) -> dict[str, Any]:
        engine.store.set_background_brief(watched(symbol)["symbol"], body.brief[:4000])
        return engine.dossier.view(symbol.upper())

    @router.post("/stocks/{symbol}/background/notes")
    async def add_background_note(symbol: str, body: BackgroundNote) -> dict[str, Any]:
        note = {"kind": "user", "text": body.text[: wording.room(400)], "date": body.date}
        engine.store.add_background_notes(watched(symbol)["symbol"], [note])
        return engine.dossier.view(symbol.upper())

    @router.delete("/stocks/{symbol}/background/notes/{note_id}")
    async def remove_background_note(symbol: str, note_id: int) -> dict[str, Any]:
        engine.store.remove_background_note(watched(symbol)["symbol"], note_id)
        return engine.dossier.view(symbol.upper())

    @router.post("/stocks/{symbol}/background/notes/{note_id}/restore")
    async def restore_background_note(symbol: str, note_id: int) -> dict[str, Any]:
        engine.store.restore_background_note(watched(symbol)["symbol"], note_id)
        return engine.dossier.view(symbol.upper())

    @router.post("/stocks/{symbol}/background/consolidate")
    async def consolidate_background(symbol: str) -> dict[str, Any]:
        watch = watched(symbol)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        outcome = await engine.consolidate(watch["symbol"])
        return {**outcome, "background": engine.dossier.view(watch["symbol"])}

    @router.post("/stocks/{symbol}/analyze")
    async def analyze(symbol: str) -> dict[str, Any]:
        watch = watched(symbol)
        if not engine.llm.ready:
            raise HTTPException(409, wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        engine.request_analysis(watch["symbol"], trigger="manual", delay=0)
        return {"ok": True, "state": engine.job_state(watch["symbol"])}

    # --- news, advisories, alerts -------------------------------------------------------

    @router.get("/news")
    async def news(
        symbol: str = "",
        q: str = "",
        source: str = "",
        sentiment: str = "",
        min_importance: int = Query(0, ge=0, le=100),
        days: int = Query(0, ge=0, le=3650),
        include_noise: bool = False,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        rows = store.search_news(
            symbol=symbol.upper(),
            text=q.strip(),
            source=source,
            sentiment=sentiment,
            min_importance=min_importance,
            include_noise=include_noise,
            collapse=True,
            limit=limit,
            offset=offset,
            since=iso(utcnow() - timedelta(days=days)) if days else "",
        )
        # One about several stocks says what it came to for each of them.
        shared = [] if symbol else [row["id"] for row in rows if len(row["symbols"]) > 1]
        answers = store.answers(shared) if shared else {}
        return {
            "items": [flags_said(row) | {"answers": answers.get(row["id"], [])} for row in rows],
            "has_more": len(rows) == limit,
            "sources": store.news_sources() if offset == 0 else None,
            **({"triage_gaps": gaps} if not offset and (gaps := store.triage_gaps()) else {}),
        }

    @router.post("/news/{news_id}/retry-triage")
    async def retry_triage(news_id: int, version: int) -> dict:
        if not store.retry_gap(news_id, version):
            raise HTTPException(409, wording.say("该版本已不在待复核列表中，请刷新新闻库。"))
        engine.hub.publish("news", {"count": 1})
        return {"ok": True}

    @router.get("/wire/rtpr")
    async def press_releases(
        response: Response, symbol: str = "", news_id: int | None = None
    ) -> dict[str, Any]:
        """Signed links never leave this private, uncached reading endpoint."""
        response.headers["Cache-Control"] = "private, no-store"
        source = engine.connections.rtpr
        if not source:
            raise HTTPException(409, wording.say("请先在设置中开启 RTPR 新闻稿"))
        symbols = [watch["symbol"] for watch in store.watchlist()]
        if news_id is not None:
            saved = store.news(news_id)
            if (
                not saved
                or saved["source"] != "rtpr"
                or symbol not in saved["symbols"]
                or symbol not in symbols
            ):
                raise HTTPException(404, wording.say("未找到该新闻"))
            for item in source.items(set(symbols)):
                if item["symbol"] == symbol and wire_article(item)["uid"] == saved["uid"]:
                    return {"items": [item]}
        if symbol:
            selected = watched(symbol)["symbol"]
            try:
                items = await source.recent(selected)
            except SourceError as error:
                raise HTTPException(502, str(error)) from None
            if source is not engine.connections.rtpr or not store.watch(selected):
                raise HTTPException(409, wording.say("数据源已切换，请重新读取"))
            if news_id is not None:
                items = [item for item in items if wire_article(item)["uid"] == saved["uid"]]
        else:
            items = source.items(set(symbols))
        return {"symbols": symbols, "items": items, "state": source.state}

    @router.get("/news/{news_id}")
    async def news_item(news_id: int) -> dict[str, Any]:
        story = await engine.story(news_id)
        if story is None:
            raise HTTPException(404, wording.say("未找到该新闻"))
        return story

    @router.get("/advisories")
    async def advisories(
        symbol: str = "", limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        return [
            engine.advisory_card(row)
            for row in store.advisories(symbol=symbol.upper(), limit=limit, offset=offset)
        ]

    @router.get("/advisories/{advisory_id}")
    async def advisory(advisory_id: int) -> dict[str, Any]:
        row = store.advisory(advisory_id)
        if row is None:
            raise HTTPException(404, wording.say("未找到该建议"))
        result = engine.advisory_shown(row)
        result["context"]["replaced_at"] = store.next_advisory_at(row["symbol"], advisory_id)
        if timing := store.advisory_timing(advisory_id):
            result["context"]["timing"] = timing
        return result

    @router.get("/analysis-timing")
    async def analysis_timing(trigger: str = "") -> dict[str, Any]:
        return store.analysis_timing_summary(
            iso(utcnow() - timedelta(days=30)), engine.research.data_mode, trigger
        )

    @router.get("/alerts")
    async def alerts(
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        alert_id: int | None = Query(None, gt=0, le=MAX_SAFE_SHARES),
    ) -> dict[str, Any]:
        if alert_id is None:
            items = store.alerts(limit=limit, offset=offset)
        else:
            alert = store.alert(alert_id)
            items = [alert] if alert else []
        return {
            "items": items,
            "unread": store.unread_alerts(),
            "delivery_problems": store.delivery_problems() if alert_id is None else [],
        }

    @router.post("/alerts/delivery")
    async def alert_delivery(body: AlertDelivery) -> dict[str, bool]:
        if not await engine.handle_delivery(body.alert_id, body.channel, body.attempts, body.action):
            raise HTTPException(409, wording.say("推送状态已变更，请刷新后核对"))
        return {"updated": True}

    @router.get("/decision-replay")
    async def decision_replay(
        symbol: str = "", limit: int = Query(20, ge=1, le=100), days: int = Query(90, ge=1, le=365)
    ) -> dict[str, Any]:
        return engine.replays.report(symbol.strip().upper(), limit=limit, days=days)

    @router.post("/alerts/read")
    async def alerts_read(body: AlertsRead) -> dict[str, int]:
        store.mark_alerts_read(body.ids, body.symbol.strip().upper())
        result = {"unread": store.unread_alerts()}
        engine.hub.publish("alerts-read", result)
        return result

    # --- settings -----------------------------------------------------------------------

    @router.get("/read-accounts")
    async def read_accounts() -> dict[str, Any]:
        return {"accounts": combined_accounts.listed(combined_accounts.accounts(store))}

    @router.post("/read-accounts")
    async def add_read_account(request: Request) -> dict[str, Any]:
        # A malformed credential form must never be echoed in a validation response.
        content = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        try:
            body = await request.json() if content == "application/json" else None
        except ValueError:
            body = None
        try:
            combined_accounts.add(store, body if isinstance(body, dict) else {})
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        engine.hub.publish("settings", {"sections": ["read_accounts"]})
        return await read_accounts()

    @router.delete("/read-accounts/{key}")
    async def remove_read_account(key: str) -> dict[str, Any]:
        combined_accounts.remove(store, key)
        engine.hub.publish("settings", {"sections": ["read_accounts"]})
        return await read_accounts()

    @router.get("/read-accounts/combined")
    async def combined_view() -> dict[str, Any]:
        try:
            return await combined_accounts.combined(engine)
        except ValueError:
            raise HTTPException(409, wording.say("账户已更换，请重新读取。")) from None

    @router.get("/settings")
    async def settings() -> dict[str, Any]:
        return engine.settings.public()

    @router.get("/settings/tuning")
    async def tuning_fields() -> dict[str, Any]:
        return {
            "editable": [
                {
                    "key": key,
                    "label": wording.say(field.label),
                    "group": wording.say(tuning.group(key)),
                    "default": field.default,
                    "min": field.low,
                    "max": field.high,
                }
                for key, field in tuning.FIELDS.items()
            ],
            "fixed": tuning.fixed(),
        }

    @router.put("/settings")
    async def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
        alerts = patch.get("alerts")
        if isinstance(alerts, dict) and "daily_model_budget_usd" in alerts:
            try:
                alerts["daily_model_budget_usd"] = preferences.settled(
                    "alerts.daily_model_budget_usd", alerts["daily_model_budget_usd"]
                )
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
        if "events" in patch:
            events = patch["events"]
            if not isinstance(events, dict) or any(
                key not in engine.settings["events"]
                or (
                    type(value) is not int or not 0 <= value <= 500
                    if key == "daily_cents"
                    else not isinstance(value, str) or len(value) > 512 or "\n" in value or "\r" in value
                    if key == "brave_api_key"
                    else type(value) is not bool
                )
                for key, value in events.items()
            ):
                raise HTTPException(400, wording.say("请核对事件监测开关和每日预算（0 到 500 美分）。"))
        if "tuning" in patch:
            try:
                patch["tuning"] = tuning.patch(engine.settings["tuning"], patch["tuning"])
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
        sources = patch.get("sources")
        if isinstance(sources, dict):
            for key, label in (
                (LEGACY_NEWS_POLL, wording.say("旧版新闻轮询")),
                ("google_news_poll_seconds", wording.say("Google 新闻采集")),
                ("sec_filings_poll_seconds", wording.say("SEC 公告采集")),
            ):
                if key in sources:
                    seconds = news_poll_seconds(sources[key])
                    if seconds is None:
                        raise HTTPException(400, wording.say("{label}间隔需要填写正整数秒", label=label))
                    sources[key] = seconds
        for name in polled_news() if isinstance(sources, dict) else ():
            key = f"{name}_news_poll_seconds"
            if key in sources:
                seconds = finite(str(sources[key]))
                if seconds is None or seconds < 1 or not seconds.is_integer():
                    raise HTTPException(
                        400,
                        wording.say("{source} 新闻轮询间隔需要填写正整数秒", source=PROVIDERS[name].label),
                    )
                sources[key] = int(seconds)
        if "team" in patch and roles.problem(patch["team"]):
            raise HTTPException(400, wording.say("角色权限只能逐项开启或关闭"))
        trading = patch["trading"] if isinstance(patch.get("trading"), dict) else {}
        if trading.get("enabled") and not gate.required:
            raise HTTPException(400, wording.say("先设置访问密码，才能开启从看板提交订单"))
        if "standing_on_source" in trading:
            if type(trading["standing_on_source"]) is not bool:
                raise HTTPException(400, wording.say("请明确选择是否开启“允许事件狙击”。"))
            if trading["standing_on_source"] and not engine.settings["trading"]["standing_on_source"]:
                if (
                    "broker" in patch
                    or not gate.required
                    or not all(
                        trading.get(k, engine.settings["trading"][k]) is True for k in ("enabled", "standing")
                    )
                ):
                    raise HTTPException(400, wording.say("先核对账户并开启提交订单和预授权，再开启这一项"))
        if "standing_on_media" in trading:
            if type(trading["standing_on_media"]) is not bool or (
                trading["standing_on_media"]
                and (
                    "broker" in patch
                    or not gate.required
                    or not all(
                        trading.get(k, engine.settings["trading"][k]) is True
                        for k in ("enabled", "standing", "standing_on_source")
                    )
                )
            ):
                raise HTTPException(400, wording.say("先开启提交订单、预授权和事件狙击，再开启双媒体授权。"))
        if "standing_on_wire" in trading:
            if type(trading["standing_on_wire"]) is not bool:
                raise HTTPException(400, wording.say("请明确选择是否开启“RTPR 标题单独触发”。"))
            if trading["standing_on_wire"] and not engine.settings["trading"]["standing_on_wire"]:
                # A third switch on top of the two above it, thrown for the account as it is now.
                needed = ("enabled", "standing", "standing_on_source")
                if (
                    "broker" in patch
                    or not gate.required
                    or not all(trading.get(k, engine.settings["trading"][k]) is True for k in needed)
                ):
                    raise HTTPException(400, wording.say("先开启提交订单、预授权和事件狙击，再开启这一项"))
        if "source_judge" in trading and trading["source_judge"] not in SOURCE_JUDGES:
            raise HTTPException(400, wording.say("判读模型只能在给出的选项里选"))
        if "source_shadow" in trading and trading["source_shadow"] not in ("", *SOURCE_JUDGES):
            raise HTTPException(400, wording.say("影子判读只能在给出的选项里选，或者不用"))
        if "max_order_pct" in trading and not 0 < (finite(trading["max_order_pct"]) or 0) <= 100:
            raise HTTPException(400, wording.say("单笔买入上限要填大于 0、不超过 100 的百分比"))
        if "standing_days" in trading and not 1 <= (finite(trading["standing_days"]) or 0) <= 60:
            raise HTTPException(400, wording.say("预授权的有效天数要在 1 到 60 之间"))
        # The night session is switched on for the account and the broker as they are now, with
        # orders confirmed in advance allowed: what the switch says is said of those.
        night_asked = trading.get("overnight") is True and not engine.settings["trading"]["overnight"]
        night_seen = trading.pop("overnight_seen", None)  # the list they were shown, as one word
        if night_asked and isinstance(patch.get("broker"), dict):
            raise HTTPException(400, wording.say("先保存券商账户的设置，再开启“夜盘里也执行预授权”"))
        if night_asked and not trading.get("standing", engine.settings["trading"]["standing"]):
            raise HTTPException(400, wording.say("需要先开启“允许预授权”，才能开启“夜盘里也执行预授权”"))
        if night_asked and (reason := desk.night_reason()):
            raise HTTPException(400, reason)
        if night_asked and night_seen != desk.night_seen():
            # The switch is thrown for the orders the reader was shown, and for no others.
            raise HTTPException(
                409, wording.say("在案的预授权和你看到的清单不一样了：请核对新的清单后再保存。")
            )
        if isinstance(patch.get("plan"), dict) and (problem := settings_problem(patch["plan"])):
            raise HTTPException(400, problem)
        reader = patch["reader"] if isinstance(patch.get("reader"), dict) else {}
        if reader.get("language", wording.SOURCE) not in tuple(wording.LANGUAGES):  # whatever was sent
            names = " / ".join(wording.LANGUAGES.values())
            raise HTTPException(400, wording.say("界面语言只能是：{names}", names=names))
        for role, key, blank in (("market", "market", ("off",)), ("broker", "provider", ("",))):
            section = patch.get(SECTION[role])
            chosen = section.get(key) if isinstance(section, dict) else None
            usable = [
                name
                for name, provider in PROVIDERS.items()
                if (provider.supports("market") if role == "market" else provider.broker)
            ]
            if isinstance(section, dict) and key in section and chosen not in (*usable, *blank):
                names = " / ".join(PROVIDERS[name].label for name in usable)
                raise HTTPException(400, wording.say("可以选的只有：{names}", names=names))
        if isinstance(sources, dict):
            if "market" in sources and sources["market"] != engine.settings["sources"]["market"]:
                sources.setdefault("market_pinned", True)
            for role in ("history", "intraday", "chart_stream", "options", "movers"):
                allowed = ["", *(name for name, provider in PROVIDERS.items() if provider.supports(role))]
                allowed.append("off")
                if role in sources and sources[role] not in allowed:
                    raise HTTPException(400, wording.say("所选数据源不支持此功能"))
            for key, value in sources.items():
                existing = engine.settings["sources"].get(key)
                if (isinstance(existing, bool) and not isinstance(value, bool)) or (
                    isinstance(existing, str) and not isinstance(value, str)
                ):
                    raise HTTPException(400, wording.say("数据源设置格式不正确"))
        broker = patch["broker"] if isinstance(patch.get("broker"), dict) else {}
        if any(
            key.endswith("_order_stream") and not isinstance(value, bool) for key, value in broker.items()
        ):
            raise HTTPException(400, wording.say("数据源设置格式不正确"))
        if broker.get("provider") == "robinhood" and not gate.required:
            raise HTTPException(400, wording.say("先设置访问密码，再选择 Robinhood"))
        if broker.get("provider") == "schwab" and not gate.required:
            raise HTTPException(400, wording.say("先给看板设置访问密码，再接入 Charles Schwab"))
        if broker.get("provider") == "tradestation" and not gate.required:
            raise HTTPException(400, wording.say("先给看板设置访问密码，再接入 TradeStation"))
        selected = broker.get("provider", engine.settings["broker"]["provider"])
        if (
            selected == "tradestation"
            and trading.get("enabled")
            and not tradestation["broker"].status()["connected"]
        ):
            raise HTTPException(400, wording.say("请先在设置里登录 TradeStation 并授权"))
        if selected == "schwab" and trading.get("enabled") and not schwab["broker"].status()["connected"]:
            raise HTTPException(400, wording.say("请先在设置里登录 Charles Schwab 并授权"))

        if selected == "robinhood" and trading.get("enabled") and not robinhood.broker_grant:
            raise HTTPException(400, wording.say("先登录 Robinhood 并授权，再开启从看板提交订单"))
        if "jev" in patch:
            jev = patch["jev"]
            fields = {"enabled", "provider", "model", "uses", *KEY_FIELDS.values()}
            if not isinstance(jev, dict) or set(jev) - fields:
                raise HTTPException(
                    400, wording.say("决策模型设置只接受启用开关、供应商、型号、各家的 API Key 和用途状态")
                )
            if "enabled" in jev and not isinstance(jev["enabled"], bool):
                raise HTTPException(400, wording.say("决策模型的启用开关必须为真或假"))
            saved = engine.settings["jev"]
            provider = jev.get("provider", saved["provider"])
            if provider not in decision_wire.PROVIDERS:
                raise HTTPException(400, wording.say("决策模型的供应商只能在给出的选项里选"))
            if "model" not in jev and provider != saved["provider"]:
                jev["model"] = ""  # another provider: its default model, unless one is named
            model = jev.get("model", saved["model"])
            offered = decision_wire.PROVIDERS[provider].models
            if not isinstance(model, str) or (model and model not in offered):
                raise HTTPException(
                    400, wording.say("这家供应商可选的型号只有：{models}", models="、".join(offered))
                )
            named = decision_wire.model_id(provider, model or offered[0])
            uses = jev.get("uses", {})
            if not isinstance(uses, dict) or any(
                use not in USES or mode not in ("on", "shadow", "off") for use, mode in uses.items()
            ):
                raise HTTPException(400, wording.say("每项决策模型用途的状态只能是 on、shadow 或 off"))
            if uses.get("intraday") == "shadow":
                raise HTTPException(400, wording.say("请在日内交易台回测，日内模型用途只可开启或关闭。"))
            if uses.get("plan_basis") == "on":
                raise HTTPException(400, wording.say("退出步骤的沿用线索只可记录或关闭"))
            if stuck := [
                use for use, mode in uses.items() if mode == "on" and not engine.jev.calibrated(use, named)
            ]:
                raise HTTPException(
                    400,
                    wording.say(
                        "{model} 还没有用这个看板的新闻校准过这些用途，只能试运行：{uses}",
                        model=named,
                        uses="、".join(wording.say(JEV_LABELS[use]) for use in stuck),
                    ),
                )
            for field in KEY_FIELDS.values():
                key = jev.get(field, "")
                if not isinstance(key, str) or (
                    not key.startswith(MASK) and any(not 33 <= ord(char) <= 126 for char in key.strip())
                ):
                    raise HTTPException(400, wording.say("API Key 格式无效"))
            field = KEY_FIELDS[provider]
            key = jev.get(field, "")
            if field not in jev or key.startswith(MASK):
                key = saved[field]
            if jev.get("enabled", saved["enabled"]) and not key.strip():
                raise HTTPException(
                    400,
                    wording.say(
                        "请先填写 {provider} 的 API Key，再启用决策模型",
                        provider=decision_wire.PROVIDERS[provider].label,
                    ),
                )
        models = patch["llm"] if isinstance(patch.get("llm"), dict) else {}
        tasks = models.get("tasks")
        current_llm = engine.settings["llm"]
        backups = models.get("fallbacks", {})
        backup_efforts = models.get("fallback_efforts", {})
        if any(
            not isinstance(group, dict)
            or any(task not in TASKS or not isinstance(value, str) for task, value in group.items())
            for group in (backups, backup_efforts)
        ):
            raise HTTPException(400, wording.say("备用模型设置无效，请按任务选择模型。"))
        choices = []
        for task in TASKS:
            saved = current_llm["tasks"][task]
            before = current_llm["fallbacks"][task]
            backup = backups.get(task, before).strip()
            prior_effort = current_llm["fallback_efforts"][task]
            effort = backup_efforts.get(task, prior_effort).strip()
            if (backup == AUTO_BACKUP and task not in AUTO_BACKUP_TASKS) or (
                task in ("intraday", "calibration_judge", "event_corroboration") and (backup or effort)
            ):
                raise HTTPException(400, wording.say("备用模型设置无效，请按任务选择模型。"))
            if not backup:
                if task in backup_efforts and effort:
                    raise HTTPException(400, wording.say("备用模型设置无效，请按任务选择模型。"))
                if prior_effort:
                    models.setdefault("fallback_efforts", {})[task] = ""
                continue
            overrides = tasks.get(task) if isinstance(tasks, dict) else None
            primary = str(
                (saved | overrides if isinstance(overrides, dict) else saved)["model"] or ""
            ).strip()
            changed = backup != before or primary != saved["model"]
            if backup != AUTO_BACKUP and changed:
                problem = engine.llm.backup_problem(task, primary, backup)
                if problem:
                    raise HTTPException(
                        400,
                        wording.say(
                            "{task}：{problem}", task=wording.say(TASKS[task].label), problem=problem
                        ),
                    )
            if effort and (effort != prior_effort or changed):
                _, target = engine.llm.backup_for(task, primary, backup)
                choices.append({"model": target, "effort": effort})
        second = models.get("second_reviewer", current_llm["second_reviewer"])
        if not isinstance(second, str):
            raise HTTPException(400, wording.say("请为第二位评审选择一个模型。"))
        reviewer_changed = second.strip() != current_llm["second_reviewer"]
        for task in TASKS:
            overrides = tasks.get(task) if isinstance(tasks, dict) else None
            saved = current_llm["tasks"][task]
            updated = saved | overrides if isinstance(overrides, dict) else saved
            if updated == saved and not (reviewer_changed and task == "calibration_judge"):
                continue
            if task not in DIRECT_TASKS:
                choices.append(updated)
            elif problem := engine.llm.direct_choice_problem(task, updated, second):
                raise HTTPException(
                    400,
                    wording.say("{task}：{problem}", task=wording.say(TASKS[task].label), problem=problem),
                )
        counsel = models.get("advisors") if isinstance(models.get("advisors"), dict) else {}
        if "models" in counsel:  # stored tidy: a list of names, no blanks, no repeats
            named = counsel["models"] if isinstance(counsel["models"], list) else []
            counsel["models"] = list(dict.fromkeys(str(name).strip() for name in named if str(name).strip()))
        previous = current_llm["advisors"]
        panel = previous | counsel
        if any(panel[key] != previous[key] for key in ("models", "effort")):
            choices.extend({"model": name, "effort": panel["effort"]} for name in panel["models"] or [""])
        if counsel.get("when", CONSULT_DEFAULT) not in CONSULT_WHEN:
            names = " / ".join(wording.say(label) for label, _ in CONSULT_WHEN.values())
            raise HTTPException(400, wording.say("顾问的咨询时机只能是：{names}", names=names))
        proxy = models.get("opencodex") if isinstance(models.get("opencodex"), dict) else {}
        harness = proxy.get("harness", current_llm["opencodex"]["harness"])
        for choice in choices:
            problem = engine.llm.choice_problem(
                str(choice.get("model") or "").strip(), str(choice.get("effort") or ""), harness
            )
            if problem:
                raise HTTPException(400, problem)
        if proxy.get("mode", "shared") not in MODES:
            names = " / ".join(wording.say(label) for label in MODES.values())
            raise HTTPException(400, wording.say("opencodex 的用法只能是：{names}", names=names))
        if proxy.get("harness", "codex") not in HARNESSES:
            names = " / ".join(HARNESSES.values())
            raise HTTPException(400, wording.say("调用模型的方式只能是：{names}", names=names))
        try:
            port = int(proxy.get("port") or 0)
        except (TypeError, ValueError):
            port = -1
        if port and not 1024 <= port <= 65535:
            raise HTTPException(400, wording.say("端口填 0（自动）或 1024–65535 之间的数字"))
        patch.pop("prompts", None)  # they have a door of their own below, which checks each wording
        engine.apply_settings(patch)
        if night_asked and engine.settings["trading"]["overnight"]:
            # Written down with the orders it reaches: the reader threw one switch for all of them.
            affected = desk.night_affected()
            store.log(
                "trade",
                wording.say(
                    "已开启“夜盘里也执行预授权”：在案的 {count} 条盘前盘后预授权"
                    "从现在起在夜盘到价时也会发出。",
                    count=len(affected),
                ),
                "warning",
            )
            for line in affected:  # one to a line of the record, so that none is cut short
                store.log("trade", wording.say("夜盘里到价时也会发出：{order}", order=line))
        return engine.settings.public()

    @router.get("/trading/night")
    async def trading_night() -> dict[str, Any]:
        """The night session as it stands for this account: whether the broker's extended-hours
        orders work in it, whether orders confirmed in advance are sent in it, what stands in the
        way, and the orders on file the switch reaches."""
        state = desk.state()
        return {
            "overnight": state["overnight"],
            "night": state["night"],
            "reason": state["night_reason"],
            "affected": desk.night_affected(),
            "seen": desk.night_seen(),
        }

    # --- Intraday lab. No generic action accepts a model output or a broker ticket. -----

    @router.get("/intraday")
    async def intraday(offset: int = Query(0, ge=0, le=1000000)) -> dict:
        status = engine.intraday.status(offset)
        for row in (status["busy"], *status["positions"]):
            if row and row["state"] == "blocked":
                row["receipt_summary"] = desk.intraday_report(row)
                row["awaiting_receipt"] = bool(store.unresolved_orders(row["symbol"]))
        return status | {
            "drafts": store.intraday_drafts(),
            "desk": desk.state(),
            "standing": engine.settings["trading"]["standing"],
            "portfolio": gate.required
            and bool(
                intraday_portfolio.available(engine.config.data_dir)
                or store.intraday_tracks()
                or store.portfolio_grants()
                or store.portfolio_open()
            ),
        }

    def portfolio_session(request: Request) -> str:
        token = request.cookies.get(SESSION_COOKIE)
        if not gate.required or not token or not gate.valid(token):
            raise HTTPException(404, "portfolio")
        return hashlib.sha256(token.encode()).hexdigest()

    def private_result(request: Request, value: dict) -> JSONResponse:
        portfolio_session(request)
        return JSONResponse(
            value, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        )

    @router.get("/intraday/portfolios")
    async def portfolios(request: Request) -> Response:
        portfolio_session(request)
        result = await asyncio.to_thread(desk._parallel().view, utcnow())
        result.update(
            desk=desk.state(),
            standing=engine.settings["trading"]["standing"],
            models=desk._models_allowed(),
            source=(
                getattr(engine.research.broker, "name", "") == "alpaca"
                and getattr(engine.research.market, "name", "") == "alpaca"
                and getattr(engine.research.market, "feeds", {}).get("stocks") == "sip"
            ),
        )
        return private_result(request, result)

    @router.get("/intraday/portfolios/positions/{ident}")
    async def portfolio_record(ident: str, request: Request) -> Response:
        portfolio_session(request)
        row = store.portfolio_position(ident)
        if not row:
            raise HTTPException(404, "portfolio")
        return private_result(request, portfolio.display(row))

    @router.get("/intraday/portfolios/{key}/ledger")
    async def portfolio_ledger(
        key: str, request: Request, offset: int = Query(0, ge=0, le=1000000)
    ) -> Response:
        portfolio_session(request)
        rows = store.portfolio_recent(key, offset, 21)
        return private_result(
            request, dict(rows=[portfolio.display(row) for row in rows[:20]], more=len(rows) > 20)
        )

    @router.post("/intraday/portfolios/priority")
    async def portfolio_rank(request: Request, body: PortfolioRank) -> Response:
        portfolio_session(request)
        if not desk._parallel().rank(body.keys, body.revision):
            raise HTTPException(409, wording.say("名单或排序已经改变，请刷新再调整。"))
        engine.hub.publish("intraday", {})
        return private_result(request, {"ok": True})

    @router.post("/intraday/portfolios/{key}/preview")
    async def portfolio_preview(key: str, request: Request, body: PortfolioPreview) -> Response:
        session = portfolio_session(request)
        try:
            result = await desk.prepare_portfolio(key, body.revision, body.funding, session)
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        return private_result(request, result)

    @router.post("/intraday/portfolios/{key}/authorise")
    async def portfolio_authorise(key: str, request: Request, body: PortfolioSignature) -> Response:
        session = portfolio_session(request)
        if not password_ok(request, body.password.get_secret_value()):
            raise HTTPException(403, wording.say("密码不正确"))
        try:
            result = await desk.authorise_portfolio(
                key,
                body.confirmation,
                body.answer,
                session,
                lambda: gate.required and gate.valid(request.cookies.get(SESSION_COOKIE)),
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        store.log("intraday", wording.say("已单独确认并行策略 {key} 的资金和交易条件。", key=key))
        engine.hub.publish("intraday", {})
        return private_result(request, result)

    @router.post("/intraday/portfolios/{key}/control")
    async def portfolio_control(key: str, request: Request, body: PortfolioControl) -> Response:
        portfolio_session(request)
        g = store.portfolio_grant(body.grant)
        if (
            not g
            or g["strategy"] != key
            or not store.portfolio_suspend(body.grant, revoke=body.action == "revoke")
        ):
            raise HTTPException(409, wording.say("授权状态有变化，请刷新。"))
        if body.action == "revoke":
            message = wording.say(
                "已撤销策略 {key} 的全部交易权限，已有订单不会自动撤销，请立即到券商核实。", key=key
            )
        else:
            message = wording.say("已暂停策略 {key} 的全部新买入，原来确认的撤单和退出仍然有效。", key=key)
        store.log("intraday", message)
        if any(r["grant_id"] == g["id"] for r in store.portfolio_open()):
            engine._spawn(engine.raise_alert(level="urgent", title=wording.say("并行策略"), body=message))
        engine.hub.publish("intraday", {})
        return private_result(request, {"ok": True})

    @router.post("/intraday/portfolios/positions/{ident}/release")
    async def portfolio_release(ident: str, request: Request, body: PortfolioRelease) -> Response:
        portfolio_session(request)
        try:
            await desk.release_portfolio(
                ident,
                body.version,
                body.symbol,
                lambda: gate.required and gate.valid(request.cookies.get(SESSION_COOKIE)),
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        engine.hub.publish("intraday", {})
        return private_result(request, {"ok": True})

    # Observation data and execution contracts have separate paths and authority.
    async def portfolio_read(request: Request, key: str, revision: str | None = None) -> Response:
        def allowed() -> bool:
            return gate.required and gate.valid(request.cookies.get(SESSION_COOKIE))

        if not allowed():
            raise HTTPException(404, "portfolio")
        headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        root = engine.config.data_dir
        try:
            if revision is None:
                info = await asyncio.to_thread(intraday_portfolio.status, root, key)
                result = JSONResponse(info, headers=headers)
            else:
                raw = await asyncio.to_thread(intraday_portfolio.history, root, revision, key)
                result = Response(raw, media_type="application/json", headers=headers)
        except (OSError, ValueError, OverflowError):
            raise HTTPException(404, "portfolio") from None
        if not allowed():
            raise HTTPException(403, "portfolio")
        return result

    @router.get("/intraday/portfolio")
    async def intraday_portfolio_status(request: Request, key: str = intraday_portfolio.DEFAULT) -> Response:
        return await portfolio_read(request, key)

    @router.get("/intraday/portfolio/history")
    async def intraday_portfolio_history(
        request: Request,
        revision: str = Query(pattern=r"^[0-9a-f]{64}$"),
        key: str = intraday_portfolio.DEFAULT,
    ) -> Response:
        return await portfolio_read(request, key, revision)

    @router.get("/intraday/drafts/{key}")
    async def intraday_draft(key: str) -> dict:
        try:
            return engine.assistant.intraday_draft(key).model_dump(mode="json")
        except ValueError as error:
            raise HTTPException(404, "draft") from error

    @router.post("/intraday/validate")
    async def intraday_validate(body: Combination | Study) -> dict:
        return body.model_dump(mode="json")

    @router.post("/intraday/preview")
    async def intraday_preview(body: Combination | Study) -> dict:
        return await engine.intraday.preview(body)

    @router.post("/intraday/runs")
    async def intraday_start(body: IntradayStart) -> dict:
        return engine.intraday.start(body.token)

    @router.get("/intraday/runs/{key}")
    async def intraday_run(
        key: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)
    ) -> dict:
        record = store.intraday_run(key)
        if not record:
            raise HTTPException(404, "run")
        result = reported(record) | {
            "days": store.intraday_days(key, offset, limit),
            "curve": store.intraday_curve(key),
        }
        if record["state"] != "running":
            result["diagnostics"] = await asyncio.to_thread(
                engine.intraday.diagnostics, record, result["days"]
            )
        if record["state"] == "complete":
            result["comparison"] = await asyncio.to_thread(engine.intraday.compare, record)
        return result

    @router.get("/intraday/runs/{key}/fills.csv")
    async def intraday_fills(key: str) -> StreamingResponse:
        run = store.intraday_run(key)
        if not run or run["state"] != "complete":
            raise IntradayError("incomplete")
        return StreamingResponse(
            engine.intraday.fills_csv(key),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="intraday-{run["id"]}.csv"'},
        )

    @router.post("/intraday/runs/{key}/stop")
    async def intraday_stop(key: str) -> dict:
        await engine.intraday.stop(key)
        return {"ok": True}

    @router.post("/intraday/runs/{key}/members/{member}/preview")
    async def track_preview(key: str, member: int, request: Request, body: TrackPreview) -> Response:
        session = portfolio_session(request)
        try:
            result = await desk.prepare_track(
                key, member, body.funding, body.automatic, body.revision, session
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        return private_result(request, result)

    @router.post("/intraday/runs/{key}/members/{member}/authorise")
    async def track_authorise(key: str, member: int, request: Request, body: PortfolioSignature) -> Response:
        session = portfolio_session(request)
        if not password_ok(request, body.password.get_secret_value()):
            raise HTTPException(403, wording.say("密码不正确"))
        try:
            await desk.authorise_track(
                key,
                member,
                body.confirmation,
                body.answer,
                session,
                lambda: gate.required and gate.valid(request.cookies.get(SESSION_COOKIE)),
            )
        except TradingRefused as refusal:
            raise HTTPException(refusal.status, str(refusal)) from refusal
        store.log(
            "intraday", wording.say("已单独确认并行策略 {key} 的资金和交易条件。", key=track_key(key, member))
        )
        engine.hub.publish("intraday", {})
        engine._wakes["intraday"].set()
        return private_result(request, {"ok": True})

    @router.post("/intraday/runs/{key}/members/{member}/pause")
    async def track_pause(key: str, member: int, request: Request, body: TrackPause) -> Response:
        portfolio_session(request)
        engine.intraday.pause_track(track_key(key, member), body.revision)
        return private_result(request, {"ok": True})

    @router.post("/intraday/runs/{key}/activate")
    async def intraday_activate(key: str, body: IntradayActivation) -> dict:
        await engine.intraday.activate(
            key, body.funding, revision=body.funding_revision, expected_watch=body.expected_watch
        )
        return {"ok": True}

    @router.post("/intraday/runs/{key}/automation/preview")
    async def intraday_automation_preview(key: str, body: IntradayMandatePreview) -> dict:
        try:
            return await engine.intraday.preview_mandate(
                key,
                body.funding,
                body.funding_revision,
                body.expected_watch,
                body.expected_revision,
                desk.intraday_account,
            )
        except TradingRefused as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/intraday/runs/{key}/automation")
    async def intraday_automation(key: str, body: IntradayOrder) -> dict:
        try:
            await engine.intraday.authorise_mandate(key, body.confirmation, desk.intraday_account)
        except TradingRefused as error:
            raise HTTPException(error.status, str(error)) from error
        return {"ok": True}

    @router.post("/intraday/pause")
    async def intraday_pause() -> dict:
        await engine.intraday.activate("")
        return {"ok": True}

    @router.post("/intraday/presence/{key}")
    async def intraday_presence(
        key: str, client: str = Query("", max_length=64), visible: bool = True, revision: int = Query(0, ge=0)
    ) -> dict:
        watching = engine.intraday.present(key, client, visible, revision)
        if visible and watching:
            engine._wakes["intraday"].set()
        return {"watching": watching}

    @router.post("/intraday/trades/{key}/confirmation")
    async def intraday_prepare(key: str, body: IntradaySize) -> dict:
        try:
            return await desk.prepare_intraday(key, body.shares)
        except TradingRefused as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/intraday/trades/{key}/authorise")
    async def intraday_authorise(key: str, body: IntradayOrder) -> dict:
        try:
            return await desk.authorise_intraday(key, body.confirmation)
        except TradingRefused as error:
            raise HTTPException(error.status, str(error)) from error

    @router.post("/intraday/trades/{key}/decline")
    async def intraday_decline(key: str) -> dict:
        row = store.intraday_live(key)
        if not row or row["state"] not in ("idea", "armed") or not store.intraday_change(row, "declined"):
            raise HTTPException(409, "changed")
        return {"ok": True}

    @router.post("/intraday/trades/{key}/review")
    async def intraday_review(key: str, body: IntradayConsent) -> dict:
        row = store.intraday_live(key)
        if not row:
            raise HTTPException(404, "trade")
        return {"review": await engine.intraday.review(row, requested=True)}

    @router.post("/intraday/trades/{key}/takeover")
    async def intraday_takeover(key: str, body: IntradayConsent) -> dict:
        row = store.intraday_live(key)
        if (
            not row
            or row["state"] != "blocked"
            or store.unresolved_orders(row["symbol"])
            or not store.intraday_change(row, "manual", manual_at=iso(utcnow()))
        ):
            raise HTTPException(409, wording.say("原单回执尚未核齐或计划已经变化，暂不能登记接管。"))
        if track := row["context"].get("track"):
            if grant := store.intraday_track(track):
                engine.intraday.pause_track(track, grant["revision"])
        else:
            engine.intraday.suspend()
        return {"ok": True}

    @router.get("/calibration")
    async def calibration() -> dict[str, Any]:
        return engine.calibration.status()

    @router.post("/calibration/preview")
    async def preview_calibration(body: CalibrationPreview) -> dict[str, Any]:
        return await engine.calibration.preview(body.model, body.use, body.days, body.limit, body.mode)

    @router.post("/calibration/start")
    async def start_calibration(body: CalibrationStart) -> dict[str, Any]:
        return engine.calibration.start(body.token)

    @router.get("/calibration/{run_id}")
    async def calibration_run(run_id: str) -> dict[str, Any]:
        return engine.calibration.report(run_id, detail=True)

    @router.post("/calibration/{run_id}/mode")
    async def choose_review_mode(run_id: str, body: CalibrationMode) -> dict[str, Any]:
        return engine.calibration.change_mode(run_id, body.mode, body.diagnose)

    @router.post("/calibration/{run_id}/review/preview")
    async def preview_review(run_id: str) -> dict[str, Any]:
        return await engine.calibration.preview_review(run_id)

    @router.post("/calibration/{run_id}/review/start")
    async def start_review(run_id: str, body: CalibrationStart) -> dict[str, Any]:
        return engine.calibration.start_review(run_id, body.token)

    @router.post("/calibration/{run_id}/label")
    async def label_case(run_id: str, body: CalibrationLabel) -> dict[str, Any]:
        return engine.calibration.label(run_id, body.key, body.allow)

    @router.post("/calibration/{run_id}/cancel")
    async def stop_calibration(run_id: str) -> dict[str, Any]:
        return await engine.calibration.cancel(run_id)

    @router.post("/calibration/{run_id}/activate")
    async def activate_calibration(run_id: str) -> dict[str, Any]:
        return engine.calibration.set_active(run_id, True)

    @router.post("/calibration/{run_id}/rollback")
    async def rollback_calibration(run_id: str) -> dict[str, Any]:
        return engine.calibration.set_active(run_id, False)

    @router.get("/models")
    async def models() -> dict[str, Any]:
        return await engine.models()

    @router.get("/models/budget")
    async def model_budget(warning: bool = False) -> dict[str, Any]:
        if warning and not engine.settings["alerts"]["pause_routine"]:
            return {"pause": False}
        return await asyncio.to_thread(engine.model_budget)

    @router.get("/models/usage")
    async def models_usage(days: int = Query(30, ge=1, le=366)) -> dict[str, Any]:
        """What each model was asked, used and would cost, bucketed for the page's chart."""
        labels = {task: wording.say(spec.label) for task, spec in TASKS.items()}
        labels |= {
            f"decision:{use}": wording.say("决策模型：{name}", name=wording.say(row["name"]))
            for use, row in JEV_USES.items()
        }
        labels["decision:calibration"] = wording.say("历史新闻回放")
        labels |= {"decision": wording.say("决策模型"), "decision:probe": wording.say("决策模型连接测试")}
        return await asyncio.to_thread(
            spending.report, store, days, engine.settings["alerts"]["timezone"], labels
        )

    @router.get("/community/portfolio")
    async def community_portfolio(start: str, end: str) -> dict:
        return community.portfolio(engine, start, end)

    @router.post("/community/import")
    async def import_community_copy(body: dict[str, Any]) -> dict:
        return community.save_copy(store, body)

    @router.get("/community/library")
    async def community_library(summary: bool = False) -> dict:
        if summary:
            # Browsing and file previews need prompt names, never the dashboard's active text.
            items = await asyncio.to_thread(community.library, store)
            titles = {key: wording.say(prompt.title) for key, prompt in SYSTEM.items()}
            return {
                "items": items,
                "can_undo": community.undo_available(engine) is not None,
                "titles": titles,
            }
        return {"items": store.community_items(), "can_undo": community.undo_available(engine) is not None}

    @router.get("/community/library/{key}")
    async def community_copy(key: str) -> dict:
        return community.item_of(store, key)

    @router.post("/community/library/{key}/apply")
    async def apply_community_copy(key: str, body: dict[str, Any]) -> dict:
        return community.apply(engine, key, body)

    @router.post("/community/undo")
    async def undo_community_copy(request: Request) -> dict:
        # Unlike apply and import, this POST needs no JSON body. Refuse cross-origin form submissions.
        if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"} or request.headers.get(
            "content-type", ""
        ).split(";")[0] in {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}:
            raise HTTPException(403, wording.say("请在本地看板撤销提示词更改。"))
        return community.undo_last(engine)

    @router.get("/prompts")
    async def prompts() -> dict[str, Any]:
        """What each kind of model work is told beforehand, and how the reader has reworded it."""
        return {
            "limit": MAX_CHARS,
            "prompts": engine.llm.prompts(),
            "can_undo_import": community.undo_available(engine) is not None,
        }

    @router.put("/prompts/{name}")
    async def reword_prompt(name: str, body: Wording) -> dict[str, Any]:
        if name not in SYSTEM:
            raise HTTPException(404, wording.say("没有这段提示词"))
        try:
            return engine.reword(name, body.text)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.post("/settings/test-channel")
    async def test_channel(body: ChannelTest) -> dict[str, str]:
        message = Message(
            wording.say("[测试] QuantPixie Advisor"),
            wording.say("如果你看到这条消息，说明这个提醒渠道已经接通。"),
            engine.config.public_url,
            "notice",
        )
        results = await dispatch(engine.settings["channels"], message, only=body.channel)
        if not results:
            raise HTTPException(400, wording.say("未知的提醒渠道"))
        return {"result": results[body.channel]}

    @router.post("/settings/test-llm")
    async def test_llm(body: ModelTest | None = None) -> dict[str, Any]:
        """One small question to the model a task uses; the page shows who answered and how fast."""
        if engine.llm.samples:
            return {"ok": False, "detail": sample_answers.unavailable(), **engine.llm.status()}
        task = body.task if body and body.task in TASKS else "triage"
        if task in DIRECT_TASKS:
            row = await engine.llm.direct_row(task)
            if row["problem"]:
                return {"ok": False, "detail": row["problem"], **engine.llm.status()}
            asker = engine.intraday.agents if task == "intraday" else engine.calibration.judges
            return engine.llm.status() | await asker.probe()
        try:
            with engine.following(f"probe:{task}"):
                receipt = await engine.llm.probe(task)
        except LLMError as error:
            return {"ok": False, "detail": str(error), **engine.llm.status()}
        return {"ok": True, **receipt._asdict(), **engine.llm.status()}

    @router.post("/settings/test-jev")
    async def test_jev(body: DecisionTest | None = None) -> dict[str, Any]:
        """One fixed public question to a decision model (the one in force, or the one named)."""
        jev = engine.jev
        if jev.closed:
            return {"ok": False, "detail": sample_answers.unavailable()}
        provider = body.provider if body and body.provider in decision_wire.PROVIDERS else jev.provider
        offered = decision_wire.PROVIDERS[provider].models
        model = (
            body.model
            if body and body.model in offered
            else (jev.model if provider == jev.provider else offered[0])
        )
        label = decision_wire.PROVIDERS[provider].label
        trial = (body.api_key or "").strip() if body else ""
        if trial.startswith(MASK):
            trial = ""  # the page echoed the mask: the saved key is meant
        if trial and any(not 33 <= ord(char) <= 126 for char in trial):
            return {"ok": False, "detail": wording.say("API Key 格式无效")}
        if not trial and not jev.has_key(provider):
            return {"ok": False, "detail": wording.say("请先填写 {provider} 的 API Key", provider=label)}
        started = monotonic()
        if await jev.probe(provider, model, trial or None):
            return {
                "ok": True,
                "detail": wording.say(
                    "{provider} {model} 已正确回答测试问题，用时 {seconds} 秒。",
                    provider=label,
                    model=model,
                    seconds=f"{monotonic() - started:.1f}",
                ),
            }
        return {
            "ok": False,
            "detail": wording.say(
                "{provider} {model} 未能正确回答测试问题，请检查密钥和网络连接。", provider=label, model=model
            ),
        }

    @router.post("/settings/test-source")
    async def test_source(task: str) -> dict[str, Any]:
        return await check_source(engine, task)

    @router.post("/settings/test-market")
    async def test_market() -> dict[str, Any]:
        provider = engine.research.market
        if provider is None or engine.research.data_mode != "live":  # the simulator is not a connection
            return {
                "ok": False,
                "detail": engine.connections.problems.get("market")
                or wording.say("还没有填好行情数据的凭证"),
            }
        options = engine.research.options_provider
        try:
            await provider.check()
            if options is not None and options is not provider:
                await options.check()
        except SourceError as error:
            return {"ok": False, "detail": str(error)}
        engine.wake()
        feeds = provider.feeds | {"options": options.feeds["options"] if options is not None else "—"}
        return {"ok": True, "provider": provider.label, "feeds": feeds}

    @router.post("/settings/test-broker")
    async def test_broker() -> dict[str, Any]:
        """Read the account the broker's credentials belong to; the page shows whose it turned out to be."""
        broker = engine.research.broker
        if broker is None or engine.research.account_mode != "live":
            return {
                "ok": False,
                "detail": engine.connections.problems.get("broker")
                or wording.say("还没有填好券商账户的凭证"),
            }
        try:
            account = await broker.account()
        except SourceError as error:
            return {"ok": False, "detail": str(error)}
        await engine.research.refresh_portfolio()
        if broker is not engine.research.broker:
            return {"ok": False, "detail": wording.say("券商账户在读取期间已更换，请重新读取")}
        engine.hub.publish("quotes", {})
        number = account.get("number") or ("" if broker.name in ("robinhood", *logins) else account["id"])
        named = number[-4:]
        return {"ok": True, "broker": broker.label, "paper": account["paper"], "account": named}

    # --- connections that are not a matter of filling in a form ---------------------------

    @router.post("/connections/moomoo/keypair")
    async def moomoo_keypair(body: KeyFor) -> dict[str, Any]:
        """A fresh key for signing requests to moomoo in one role. The private half stays in
        Settings and is never sent anywhere; the public half is what the reader uploads to moomoo."""
        if body.role not in SECTION:
            raise HTTPException(400, wording.say("不认识的用途"))
        private, public = keypair()
        engine.apply_settings({SECTION[body.role]: {"moomoo_private_key": private}})
        return {"public_key": public, "settings": engine.settings.public()}

    @router.post("/connections/webull/verification")
    async def webull_verification(begin: bool = False) -> dict[str, str]:
        """Open or check in-app 2FA. The credential itself never leaves the server."""
        if not gate.required:
            raise HTTPException(400, wording.say("先给看板设置访问密码，再验证 Webull"))
        broker = engine.research.broker
        if not isinstance(broker, Webull):
            raise HTTPException(400, wording.say("请先保存 Webull 券商凭证"))
        try:
            state = await broker.verify_token(begin=begin)
        except SourceError as error:
            raise HTTPException(502, str(error)) from error
        if broker is not engine.research.broker:
            raise HTTPException(409, wording.say("券商账户在读取期间已更换，请重新读取"))
        if state in ("NORMAL", "NOT_REQUIRED"):
            await engine.research.refresh_portfolio()
            engine.hub.publish("quotes", {})
        return {"state": state}

    @router.post("/connections/robinhood")
    async def robinhood_begin() -> dict[str, str]:
        """Where the reader signs in at Robinhood; it sends their browser back to the callback below."""
        async with oauth_sign_in:
            if not gate.required:  # what signing in opens is every account the reader has there
                raise HTTPException(400, wording.say("先给看板设置访问密码，再接入 Robinhood"))
            try:
                return {"url": await robinhood.begin()}
            except SourceError as error:
                raise HTTPException(502, str(error)) from error

    async def robinhood_signed_in(returned: str) -> None:
        async with oauth_sign_in:
            if not gate.required:
                raise SourceError("Robinhood", wording.say("先给看板设置访问密码，再接入 Robinhood"), 400)
            await robinhood.finish(returned)
        store.log("system", wording.say("已接入 Robinhood：助理可以查询它的行情和你的账户"))
        engine.hub.publish("settings", {"data_mode": engine.research.data_mode})

    @router.get("/connections/robinhood/callback", include_in_schema=False)
    async def robinhood_callback(request: Request) -> HTMLResponse:
        try:
            await robinhood_signed_in(request.url.query)
        except SourceError as error:
            page = signed_in_page(wording.say("没有接上 Robinhood"), str(error))
            return HTMLResponse(page, status_code=400)
        return HTMLResponse(
            signed_in_page(wording.say("已接入 Robinhood"), wording.say("可以关掉这个页面了。"))
        )

    @router.put("/connections/robinhood")
    async def robinhood_finish(body: Returned) -> dict[str, Any]:
        """The same, for a browser on another device: the reader pastes the address it was sent to."""
        try:
            await robinhood_signed_in(body.returned)
        except SourceError as error:
            raise HTTPException(400, str(error)) from error
        return engine.connections.robinhood.status()

    @router.delete("/connections/robinhood")
    async def robinhood_disconnect() -> dict[str, Any]:
        async with oauth_sign_in:
            robinhood.disconnect()
        store.log("system", wording.say("已断开 Robinhood"))
        engine.hub.publish("settings", {"data_mode": engine.research.data_mode})
        return engine.connections.robinhood.status()

    def login_role(provider: str, role: str):
        if provider not in logins or role not in logins[provider]:
            raise HTTPException(404, wording.say("不认识的用途"))
        if not gate.required:
            reason = (
                wording.say("先给看板设置访问密码，再接入 Charles Schwab")
                if provider == "schwab"
                else wording.say("先给看板设置访问密码，再接入 TradeStation")
            )
            raise HTTPException(400, reason)
        return logins[provider][role]

    def oauth_changed() -> None:
        engine.rewire()
        engine.wake()
        engine.hub.publish("settings", {"data_mode": engine.research.data_mode})

    @router.post("/connections/{provider}/{role}")
    async def login_begin(provider: str, role: str, fields: dict[str, Any]) -> dict[str, str]:
        async with oauth_sign_in:
            login = login_role(provider, role)
            try:
                return {"url": login.begin(fields)}
            except SourceError as error:
                raise HTTPException(400, str(error)) from error

    @router.put("/connections/{provider}/{role}")
    async def login_finish(provider: str, role: str, body: dict[str, Any]) -> dict[str, Any]:
        async with oauth_sign_in:
            login = login_role(provider, role)
            address = body.get("returned")
            if not isinstance(address, str):
                reason = (
                    wording.say("请粘贴 Schwab 跳转后的完整地址")
                    if provider == "schwab"
                    else wording.say("请粘贴 TradeStation 跳转后的完整地址")
                )
                raise HTTPException(400, reason)
            try:
                await login.finish(address)
            except SourceError as error:
                raise HTTPException(400, str(error)) from error
            oauth_changed()
            return login.status()

    @router.delete("/connections/{provider}/{role}")
    async def login_disconnect(provider: str, role: str) -> dict[str, Any]:
        async with oauth_sign_in:
            login = login_role(provider, role)
            login.disconnect()
            oauth_changed()
            return login.status()

    return router


class PageFiles(StaticFiles):
    """The page's own files, asked about on every load.

    Without a word about caching a browser guesses how long a module stays good, and after an update
    runs yesterday's page against today's server: a setting that is not there yet, a request the
    server no longer answers. Asking is cheap - an unchanged file is answered with a 304.
    """

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # Compress public page resources only, never private API responses or SSE.
        # Byte ranges and explicit encoding preferences retain their file semantics.
        headers = dict(scope["headers"])
        serve = super().__call__
        if (
            scope["method"] == "GET"
            and b"range" not in headers
            and b"gzip" in (coding.strip() for coding in headers.get(b"accept-encoding", b"").split(b","))
        ):
            serve = GZipMiddleware(serve, minimum_size=1024, compresslevel=4)
        await serve(scope, receive, send)

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def own_page(request: Request) -> None:
    """For a POST that needs no JSON body: refuse one another site's page could send as a form."""
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"} or request.headers.get(
        "content-type", ""
    ).split(";")[0] in {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}:
        raise HTTPException(403, wording.say("请在看板页面里操作。"))


def _page_build(directory: Path) -> str:
    """Hash sorted relative names and bytes, with lengths to mark their boundaries."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            name = path.relative_to(directory).as_posix().encode()
            content = path.read_bytes()
            for part in (name, content):
                digest.update(len(part).to_bytes(8, "big"))
                digest.update(part)
    return digest.hexdigest()[:12]


def _reviewed_outcome(engine: Engine, watch_id: int) -> str:
    """What the independent review on file found; empty where there is none."""
    return str(((engine.store.event_watch(watch_id) or {}).get("review") or {}).get("outcome") or "")


def create_app(config: Config | None = None) -> FastAPI:
    config = config or Config.from_env()
    engine = Engine(config)
    gate = Gate(engine.store, config.password)
    engine.password_set = lambda: gate.required
    desk = Desk(engine.store, engine.settings, engine.research, engine.password_set, demo=config.demo)
    # The planner says when a step of a plan is due; the desk sends what the reader confirmed for it.
    engine.planner.execute = desk.fire
    engine.planner.ended = desk.ended  # read-only: how the orders so sent ended

    engine.planner.source_watched = lambda aid, eid: engine.store.event_watch_on(aid, eid) is not None

    async def source_result(watch: dict[str, Any], stage: str, receipt: dict[str, Any]) -> dict[str, Any]:
        """A reading of the primary document an event waits for. The desk writes it down and sends
        what was signed for that outcome; the plan then moves on by the same outcome."""
        result = await desk.on_verdict(watch["id"], stage, receipt)
        # Where both readings are waited for, the reader hears of them together, with what came of it.
        if not result.get("recorded") or (
            (watch.get("source") == BUNDLE or watch.get("wait_review")) and stage == "review"
        ):
            return result
        symbol, outcome = watch["symbol"], receipt.get("outcome")
        named = {row["key"]: row["label"] for row in watch.get("outcomes") or []}
        follows: list[str] = []
        pending = result.get("unknown") or result.get("awaiting_approval")
        if stage == "fast" and outcome in named and result.get("decided") and not pending:
            with engine.store.transaction():
                follows = engine.planner.source_verdict(
                    symbol,
                    watch["advisory_id"],
                    watch["event_id"],
                    outcome,
                    str(receipt.get("reason") or ""),
                    sent=bool(result.get("fired")),
                    client_order_id=result.get("client_order_id"),
                    doc=str(receipt.get("url") or ""),
                    by="双媒体核实" if receipt.get("form") == PAIR else "一手原文",
                )
                engine.store.end_event_handoff(watch["id"])
        if result.get("disagreement") and result.get("correction_available") and result.get("standing_id"):
            engine._spawn(_check_correction(engine, desk, symbol, result["standing_id"]))
        engine.hub.publish("plan", {"symbol": symbol})
        lines = [
            wording.say(
                "原文与独立复核一致｜{outcome}", outcome=named.get(outcome) or wording.say("判断不了")
            )
            if watch.get("source") == BUNDLE
            else wording.say("公告初判｜{outcome}", outcome=named.get(outcome) or wording.say("判断不了"))
            if stage == "fast"
            else wording.say("独立复核：{outcome}", outcome=named.get(outcome) or wording.say("判断不了")),
            *(
                [wording.say("独立复核：{outcome}", outcome=named.get(reviewed) or wording.say("判断不了"))]
                if watch.get("wait_review") and (reviewed := _reviewed_outcome(engine, watch["id"]))
                else []
            ),
            *(
                [
                    wording.say("已按你的预授权向券商提交：{order}", order=result.get("summary") or "")
                    if result.get("fired")
                    else result["reason"]
                    if result.get("awaiting_approval")
                    else wording.say(
                        "订单结果未知，请不要重新提交：{order}", order=result.get("summary") or ""
                    )
                    if result.get("unknown")
                    else wording.say(
                        "没有提交订单：{reason}",
                        reason=result.get("reason") or wording.say("这个走向没有预授权"),
                    )
                ]
                if stage == "fast"
                else []
            ),
            *follows,
            *(
                [
                    wording.say("独立复核未能确认初判。系统正在核对首单回执和可纠偏股数，不会自动纠偏。")
                    if result.get("correction_available")
                    else wording.say("独立复核未能确认初判。目前没有可纠偏的成交，建议暂缓追加操作。")
                ]
                if result.get("disagreement")
                else []
            ),
            *([str(receipt["url"])] if receipt.get("url") else []),
            *[doc["url"] for doc in receipt.get("documents", [])[1:] if doc.get("url")],
            *(
                [wording.say("新闻稿标题｜{headline}", headline=receipt["headline"])]
                if receipt.get("headline")
                else []
            ),
        ]
        await engine.raise_alert(
            level="urgent",
            symbol=symbol,
            advisory_id=watch["advisory_id"],
            plan_step=watch["event_id"],
            standing_id=result.get("standing_id") if stage == "fast" else None,
            prompt=bool(
                result.get("disagreement") or result.get("unknown") or (follows and not result.get("fired"))
            ),
            title=wording.say("{symbol}｜{what} · 事件狙击", symbol=symbol, what=watch.get("what") or ""),
            body="\n".join(lines),
        )

        return result

    async def source_outage(arm: dict[str, Any]) -> None:
        saved = engine.store.event_watch(arm["id"])
        if saved and saved["status"] == "armed":
            engine.position_reviews.prepare_context(arm["symbol"])
            await engine.raise_alert(
                level="urgent",
                symbol=arm["symbol"],
                advisory_id=arm["advisory_id"],
                plan_step=arm["event_id"],
                prompt=True,
                title=wording.say("{symbol}｜公告监测异常", symbol=arm["symbol"]),
                body=wording.say(
                    "暂时无法核实“{what}”的公告，建议暂缓操作。系统将继续监测有效期内的新公告，已错过的订单不会补发。",
                    what=arm.get("what") or "",
                ),
            )

    def source_due(arm: dict[str, Any]) -> str:
        """When the event of a signed watch should come out, as the plan it was signed for has it."""
        current = engine.planner._current(arm["symbol"])
        if current is None or current[0]["id"] != arm["advisory_id"]:
            return ""
        point = next((p for p in current[1]["checkpoints"] if p["id"] == arm["event_id"]), None)
        return event_policy.release_at(point, arm["symbol"]) if point else ""

    def source_shadow(arm: dict[str, Any], receipt: dict[str, Any]) -> None:
        """What a second reader made of a watched text: kept beside the finding, never acted on."""
        if engine.store.record_watch_shadow(arm["id"], receipt):
            engine.hub.publish("plan", {"symbol": arm["symbol"]})

    def source_read(arm: dict[str, Any], receipt: dict[str, Any]) -> None:
        """Both readings of a report signed to wait for them are over. A watch still armed heard neither:
        the desk could not take them for the text it waits for, and the reader is told so."""
        engine.store.event_attempt(arm["id"], receipt["doc_id"], "read")
        reason = wording.say("两次判读的结果没能通过核对，订单没有提交，这份授权已作废。")
        if engine.store.stop_event_watch(arm["id"], "void", reason):
            engine._spawn(engine.readings_ended(arm, reason))

    desk.bundles = engine.bundles = Bundles(engine, source_result, source_outage)
    desk.wire = engine.wire_source
    engine.event_watcher = EventWatcher(
        engine.sec,
        engine.jev,
        engine.llm,
        armed=engine.store.event_watches,
        observe=engine.store.notice_seen,
        on_result=source_result,
        on_outage=source_outage,
        shadow=lambda: engine.settings["trading"]["source_shadow"],
        on_shadow=source_shadow,
        wire=engine.wire_source,
        history=engine.store.wire_headlines,
        due=source_due,
        begin=lambda arm, receipt: engine.store.claim_event_attempts([arm["id"]], receipt["doc_id"]),
        finish=source_read,
    )

    desk.portfolios = portfolio.Board(engine.store, engine.config.data_dir, utcnow(), clock=utcnow)
    desk.portfolio_seal = gate.approval_seal
    engine.intraday.seal = gate.approval_seal
    desk.track_epoch = lambda: engine.intraday.track_generation
    for grant in engine.store.intraday_tracks():
        if not grant["seal"] or grant["seal"] != gate.approval_seal(
            grant["id"] + grant["signed_at"], grant["terms"]
        ):
            engine.store.pause_track(grant["track"], grant["revision"])
    for grant in engine.store.portfolio_grants():
        if not grant["seal"] or grant["seal"] != gate.approval_seal(grant["id"], grant["terms"]):
            engine.store.portfolio_suspend(grant["id"])
    desk.intraday_present = engine.intraday.presence
    desk.intraday_feeds_ready = engine.intraday.feeds_ready
    desk.intraday_check = engine.intraday.last_check

    async def follow_intraday() -> None:
        # Keep checking original receipts even after the reader paused that strategy.
        jobs: dict[str, asyncio.Task] = {}
        again: dict[str, tuple[str, float]] = {}

        async def tick(track: str, current: dict | None) -> None:
            delay = 0.25
            try:
                changed = (
                    await desk.advance_intraday(track) if current else await desk.arm_from_mandate(track)
                )
                if changed:
                    if changed["state"] == "blocked":
                        changed = changed | {"receipt_summary": desk.intraday_report(changed)}
                    engine._spawn(engine.intraday.notice(changed))
                elif current:
                    delay = {"armed": 0.25, "blocked": 15.0, "open": 3.0}.get(current["state"], 1.0)
                    if current["state"] == "open" and current["context"]["until"] - utcnow().timestamp() < 5:
                        delay = 0.5
            except Exception as error:
                engine.store.log_error(
                    "intraday", wording.say("日内订单核对异常，请立即在券商核实。") + type(error).__name__
                )
                delay = 3.0
            finally:
                again[track] = ((current or {}).get("id", ""), asyncio.get_running_loop().time() + delay)
                jobs.pop(track, None)

        while not engine.hub.closed:
            try:
                now = asyncio.get_running_loop().time()
                scopes = {r["context"].get("track", ""): r for r in engine.store.intraday_positions()}
                for key in ["", *(g["track"] for g in engine.store.intraday_tracks() if g["automatic"])]:
                    if key not in scopes and engine.store.intraday_pending_idea(key):
                        scopes[key] = None
                for key, current in scopes.items():
                    last, due = again.get(key, ("", 0))
                    if key not in jobs and (now >= due or last != (current or {}).get("id", "")):
                        jobs[key] = engine._spawn(tick(key, current))
                again = {k: v for k, v in again.items() if k in scopes}
                await asyncio.sleep(0.25 if scopes or jobs else 1)
            except Exception as error:
                engine.store.log_error(
                    "intraday", wording.say("日内订单核对异常，请立即在券商核实。") + type(error).__name__
                )
                await asyncio.sleep(1)

    def portfolio_issue(key: str, code: str) -> str:
        # Never put a file path, an exception or any producer-supplied text in a push.
        reasons = {
            "program": wording.say("策略文件、签名或有效期未通过检查。"),
            "terms": wording.say("当前策略与授权条款不符，请核对版本和资金设置。"),
            "model": wording.say("请检查交易员使用决策模型的权限。"),
            "file": wording.say("无法读取本机策略文件，请检查文件和读取权限。"),
            "replaced": wording.say("读取期间文件发生替换，未能取得稳定版本。"),
            "publisher": wording.say("信号源报告当前不可用。"),
            "age": wording.say("信号已过期或时间戳晚于当前时间。"),
            "roster_open": wording.say("新名单尚未就绪，本策略仍有未结仓位或委托，请立即到券商核对。"),
            "roster": wording.say("新名单和信号尚未就绪，请检查数据准备进度。"),
            "session": wording.say("信号或名单的交易日期与今天不符。"),
            "clock": wording.say("核验时系统时钟回拨或交易日期发生变化。"),
            "binding": wording.say("信号、当日名单与授权版本未通过一致性检查。"),
            "replay": wording.say("信号时间倒退或当日锁定的版本、名单发生变化。"),
            "offer": wording.say("同一信号的内容发生变化。"),
            "packet": wording.say("请检查当日名单和信号的签名、格式与交易条件。"),
        }
        return wording.say(
            "策略 {key} 暂停新买入。{reason}系统将继续核验。",
            key=key,
            reason=reasons.get(code, reasons["packet"]),
        )

    async def follow_portfolios() -> None:
        # Keep slow symbols off both the old watch's clock and one another's exit paths.
        running: set[str] = set()
        again: dict[str, float] = {}
        missing: dict[str, dict[str, date]] = {}
        moving: dict[str, float] = {}
        last_scan = 0.0
        recover_at = 0.0
        failures: dict[str, date] = {}
        board = desk._parallel()

        async def follow(row: dict) -> None:
            name = row["symbol"]
            try:
                result = await desk.advance_portfolio(row)
                if result or portfolio.pending_misses(row):
                    engine.hub.publish("intraday", {})
                    # A check can be interrupted after saving the missed slices but before
                    # reporting them. Recover even when the next check finds no other change.
                    current = result or engine.store.portfolio_position(row["id"])
                    if current and portfolio.pending_misses(current):
                        if notice := portfolio.record_misses(engine.store, row, current):
                            engine._spawn(engine._deliver_alert(**notice))
                    elif result:
                        engine._spawn(
                            engine.raise_alert(**portfolio.alert(row, result), portfolio_id=result["id"])
                        )
                    if (
                        result
                        and "version" not in row
                        and (old := result["context"].get("yields"))
                        and (watch := engine.store.intraday_live(old))
                    ):
                        engine._spawn(engine.intraday.notice(watch))
                elif row.get("state") == "blocked":
                    if notice := portfolio.recheck_blocked(engine.store, row, utcnow()):
                        engine._spawn(engine._deliver_alert(**notice))
            except Exception as error:
                engine.store.log_error(
                    "intraday", wording.say("并行策略核对失败，请立即在券商核实。") + type(error).__name__
                )
                again[name] = monotonic() + 1
            finally:
                running.discard(name)

        def start(row: dict, delay: float) -> None:
            name = row["symbol"]
            if name not in running and monotonic() >= again.get(name, 0):
                running.add(name)
                again[name] = monotonic() + delay
                engine._spawn(follow(row))

        while not engine.hub.closed:
            delay = 1.0
            try:
                now = utcnow()
                for row in engine.store.portfolio_open():
                    if row["state"] == "blocked":
                        start(row, 2.0)
                    else:
                        start(row, 0.3 if portfolio_rules.latest(row["context"]) else 0.1)
                    delay = 0.08
                if monotonic() - last_scan > 0.3:
                    last_scan = monotonic()
                    # A scan that breaks off has not seen the file, so no count runs on through it.
                    since, moving = moving, {}
                    candidates, unavailable = board.candidates(now, desk._models_allowed())
                    # Alert once per cause in an outage. Normal waiting must
                    # never consume an alert for a later fault or the deadline.
                    missing = {
                        key: seen
                        for key, seen in missing.items()
                        if key in unavailable and unavailable[key] != "waiting"
                    }
                    # One slow rename can defeat both reads of a scan, and the next scan starts over.
                    # Buys wait at once. It is a fault when it lasts as long as a packet stays valid.
                    moving = {
                        key: since.get(key, last_scan)
                        for key, code in unavailable.items()
                        if code == "replaced"
                    }
                    for key, code in unavailable.items():
                        if code == "waiting":
                            continue
                        if key in moving and last_scan - moving[key] < portfolio_feed.MAX_AGE:
                            continue
                        if not alert_calendar.report_once(missing.setdefault(key, {}), code, market_day(now)):
                            continue
                        engine._spawn(
                            engine.raise_alert(
                                level="urgent",
                                title=wording.say("并行策略"),
                                body=portfolio_issue(key, code),
                            )
                        )
                    for a in candidates:
                        if a.item.decision - now.timestamp() <= portfolio_rules.PREPARE:
                            entry = a.seed(board.boot, str(market_day(now)))
                            entry["context"]["roster"] = a.roster
                            start(entry, 0.1)
                if engine.store.portfolio_grants():
                    delay = min(delay, 0.17)
                if len(again) > 512:
                    again = {k: v for k, v in again.items() if v > monotonic()}
                if monotonic() >= recover_at:
                    # A terminal position is no longer scheduled. A crash or a failed
                    # outbox write must not silence a missed slice it still has on file.
                    recover_at = monotonic() + 60
                    for finished in engine.store.portfolio_final_misses():
                        if notice := portfolio.record_misses(engine.store, finished, finished):
                            engine._spawn(engine._deliver_alert(**notice))
                failures.clear()
            except Exception as error:
                if alert_calendar.report_once(failures, "read", market_day(utcnow())):
                    engine.store.log_error(
                        "intraday", wording.say("并行策略读取异常，请核实授权和订单。") + type(error).__name__
                    )
                    engine._spawn(
                        engine.raise_alert(
                            level="urgent",
                            title=wording.say("并行策略"),
                            body=wording.say("并行策略读取异常，请核实授权和订单。"),
                        )
                    )
                delay = 0.5
            await asyncio.sleep(delay)

    def begin_shutdown() -> None:
        desk.begin_shutdown()
        engine.begin_shutdown()

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        await engine.start()
        engine._spawn(follow_intraday())
        engine._spawn(follow_portfolios())
        if (directory := os.environ.get("ADVISOR_DISPLAY_DIR")) and not config.demo:
            from .display import capture

            engine._spawn(capture(engine, Path(directory)))
        try:
            yield
        finally:
            begin_shutdown()
            await desk.drain()
            await engine.stop()

    app = FastAPI(
        title="QuantPixie Advisor",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.engine, app.state.gate = engine, gate
    app.state.begin_shutdown = begin_shutdown

    @app.exception_handler(community.CommunityError)
    async def community_error(request: Request, error: community.CommunityError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.exception_handler(SourceChanged)
    async def source_changed(request: Request, error: SourceChanged) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(IntradayError)
    async def intraday_error(request: Request, error: IntradayError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(CalibrationError)
    async def calibration_error(request: Request, error: CalibrationError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.middleware("http")
    async def require_session(request: Request, call_next: Any) -> Any:
        path = request.scope["path"]
        headers = {"Cache-Control": "no-store"}
        auth = request.headers.getlist("authorization")
        # Dispatch separately. A reader token must never fall through to cookie authentication,
        # even for a public route or a browser that happens to have a valid session too.
        if path.startswith("/api/open/"):
            kind = path.removeprefix("/api/open/v1/")
            if request.method != "GET" or kind not in {"advisories", "plans", "alerts"}:
                return Response(status_code=403, headers=headers)
            scheme, _, token = (auth[0] if len(auth) == 1 else "").partition(" ")
            try:
                if scheme.lower() != "bearer" or not gate.read_allowed(token):
                    return Response(status_code=401, headers=headers)
            except TooManyAttempts:
                return Response(status_code=429, headers=headers)
            params = request.query_params
            limit = params.get("limit", "20")
            if (
                set(params) - {"limit"}
                or not limit.isascii()
                or not limit.isdecimal()
                or len(limit) > 3
                or not 1 <= int(limit) <= 100
            ):
                return Response(status_code=400, headers=headers)
            rows = engine.store.reader_feed(kind, int(limit))
            return JSONResponse(rows, headers=headers)
        if any("qp_read_" in value for value in auth) or (
            path not in {"/mcp/pages", "/mcp/tools"}
            and any(value.lstrip().lower().startswith("bearer ") for value in auth)
        ):
            return Response(status_code=403, headers=headers)
        private = path.startswith("/api/reader-tokens") or path == "/api/audit.zip"
        if private and not gate.required:
            return JSONResponse({"detail": wording.say("需要登录")}, status_code=403, headers=headers)
        if path.startswith("/api/") and path not in OPEN_PATHS:
            if not gate.valid(request.cookies.get(SESSION_COOKIE)):
                return JSONResponse({"detail": wording.say("需要登录")}, status_code=401)
            if not gate.required and path != "/api/password":
                if engine.connections.robinhood.connected:
                    return JSONResponse({"detail": robinhood_unprotected()}, status_code=403)
                if engine.connections.schwab_configured:
                    return JSONResponse(
                        {"detail": wording.say("Charles Schwab 授权仍保存在看板上，请恢复访问密码")},
                        status_code=403,
                    )
                if engine.connections.tradestation_configured:
                    return JSONResponse(
                        {"detail": wording.say("TradeStation 授权仍保存在看板上，请恢复访问密码")},
                        status_code=403,
                    )
        try:
            response = await call_next(request)
            if private:
                response.headers["Cache-Control"] = "no-store"
            return response
        except Exception as error:
            route = request.scope.get("route")
            if isinstance(route, APIRoute):
                engine.store.log_error(
                    "api",
                    wording.say(
                        "{method} {route} 请求失败（{kind}）",
                        method=request.method,
                        route=route.path,
                        kind=type(error).__name__,
                    ),
                )
            raise

    app.include_router(build_router(engine, gate, desk, _page_build(WEB_DIR)))

    async def served(request: Request, door: Any, answer: Any, closed: str) -> Response:
        """One MCP message from a model run's Claude Code, answered if that run still holds a key."""
        if door is None:
            return JSONResponse({"detail": closed}, status_code=401)
        try:
            message = await request.json()
        except ValueError:
            return JSONResponse({"detail": "不是 JSON"}, status_code=400)
        reply = await answer(door, message)
        return Response(status_code=202) if reply is None else JSONResponse(reply)

    @app.post("/mcp/pages", include_in_schema=False)
    async def read_pages(request: Request) -> Response:
        """The page reader's MCP endpoint: Claude Code calls it from a research run, with that run's key."""
        door = engine.pages.door(request.headers.get("authorization", ""))
        return await served(request, door, engine.pages.answer, "只对正在进行的联网查证开放")

    @app.post("/mcp/tools", include_in_schema=False)
    async def use_tools(request: Request) -> Response:
        """The assistant's tools: Claude Code calls them while an answer is in the making, with its key."""
        door = engine.assistant.door(request.headers.get("authorization", ""))
        return await served(request, door, engine.assistant.respond, "只对正在作答的助理开放")

    app.mount("/static", PageFiles(directory=WEB_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app
