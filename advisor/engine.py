"""The running service wires the desks together and schedules their background work.

news loops     follow enabled news streams, poll each source on its own clock and triage stored stories
market loop    refresh prices and options, catch unexplained moves, schedule periodic reviews
analysis loop  debounce queued requests per symbol and run the analyst
digest loop    send the scheduled summary

The loops run side by side, and so does the model work inside them: batches of news are judged in
parallel, several stocks are analysed at once, and tidying a stock's background never waits for either.

Nothing here places an order. The only outputs are advisories, alerts and dashboard events.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from bisect import bisect_right
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Iterator, Sequence
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from . import (
    alert_calendar,
    backup,
    closing_stop,
    comparison,
    decision_cutoffs,
    fact_history,
    forecasts,
    health,
    riskbook,
    sample_answers,
    spending,
    timing,
    tuning,
    wording,
)
from . import brief as quick_read
from . import team as roles
from .analyst import TRIGGERS, Analyst
from .analytics import cite, credibility, newsflow, outlook, relative, track
from .analytics import plan as plan_rules
from .analytics.market import annual_volatility, regular_session
from .analytics.peers import is_fund
from .analytics.ticket import describe, draft_order
from .assistant import Assistant
from .calibration import Calibration
from .calibration_judges import Judges
from .checkpoint_reviews import Reviews
from .config import Config
from .connections import PROVIDERS, Connections, polled_news
from .decision_wire import PROVIDERS as DECISION_PROVIDERS
from .decision_wire import model_id
from .discussion import Discussion
from .dossier import Dossier
from .event_bundles import Bundles
from .event_checks import PlanChecks, it_happened
from .event_monitor import Discovery
from .event_watch import SOURCE_JUDGES, EventWatcher
from .intraday import Intraday, IntradayError
from .jev import KEY_FIELDS, OUTCOMES, USES, Jev
from .livebars import FINAL, LiveBars, fold_minutes, in_night
from .llm import EFFORTS, LLM, TASKS, DraftRejected, LLMError, ReviewConflict
from .narration import Progress, narrated
from .newsroom import POLL_LOOKBACK, Newsroom, TriageRound
from .notify import (
    CHANNELS,
    LEVELS,
    Message,
    channel_defaults,
    destination,
    dispatch,
    in_quiet_hours,
    push_decision,
)
from .opencodex import HARNESSES, MODES
from .pagereader import PageReader
from .planner import Planner
from .position_reviews import PositionReviews
from .prompts import CONSULT_WHEN, revised
from .replay import Replays
from .research import BENCHMARK, INTRADAY, Research, SourceChanged
from .sameness import SameStory
from .schemas import BULLISHNESS, STANCES
from .settings import Settings
from .source_checks import checks
from .sources import Http, SourceError
from .sources.robinhood_broker import RobinhoodBroker
from .sources.rss import Rss
from .sources.rtpr import HEADLINE_FORM, WIRE_FORM, Rtpr
from .sources.schwab_broker import SchwabBroker
from .sources.sec import Sec
from .sources.tradestation_broker import TradeStationBroker
from .store import COMPARISON_FIELDS, MONITORED, Store, comparison_due, comparison_source
from .util import (
    MARKET_TZ,
    is_extended_hours,
    is_market_open,
    iso,
    market_day,
    parse_iso,
    trade_day,
    utcnow,
)

log = logging.getLogger("advisor")

SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9]{0,5}([.-][A-Z])?$")
TRIGGER_PRIORITY = ("manual", "discussion", "news", "plan", "anomaly", "initial", "scheduled")
# Never skipped for the day's ceiling: what the reader asked for, and what their own plan calls for
# (a stop that triggered, a key date that says the plan needs another look).
UNCAPPED = frozenset({"manual", "discussion", "plan"})
# An analysis that failed is owed and stays in the queue, to be tried again by a clock of its own:
# this long after it last failed, by how many times it has failed in a row (the last wait repeats),
# for a day. So a stock whose analysis keeps failing never stands in front of the others. While the
# last analysis to finish failed they are tried one at a time; when two stocks have failed one after
# the other the model channel is taken to be at fault, and what is owed is then tried one at a time
# and this far apart, a step further each time such a try fails, until one succeeds. The reader is
# told when a second analysis in a row has failed, whether of one stock or of several.
REVIEW_PAUSE = 3600.0  # only the market loop; new material and reader requests keep their normal path
RETRY_AFTER = tuple(
    tuning.DEFAULTS[f"retry_{stage}_minutes"] * 60 for stage in ("first", "second", "third", "later")
)
OWED_FOR = 24 * 3600.0
TOLD_AFTER = 2
CONSULTED_DAYS = 30  # how far back the Models page counts the analyses that asked an advisor
# When opencodex's log is read for what served a run: soon after it ends, and once
# more in case the last request was still being written down (``Engine._price_served``).
SERVED_LOOKS = (5.0, 60.0)
JEV_DAYS = 7
BACKUP_REMINDER = 7 * 86400.0  # a backup or a drill still in trouble is told of again this much later
PUSH_RETRIES = timedelta(minutes=15)  # a push that does not connect is tried again for less than this long
DECISION_BENCHMARK = json.loads(
    (Path(__file__).parent / "decision_benchmark.json").read_text(encoding="utf-8")
)
JEV_LABELS = {
    "intraday": "按日内策略筛选机会和复盘",
    "event_source": "根据公告正文初判事件走向",
    "event_match": "找出提及监测事件的新报道",
    "screen": "初筛前筛掉与公司无关的新闻",
    "same_story": "认出重复报道，不再重复研判",
    "expedite": "明确的新披露直接送去研判",
    "research": "判断能否沿用刚做过的联网查证",
    "sentinel": "检查网页里有没有针对 AI 的指令",
    "consistency": "核对研判的结论和建议是否一致",
    "plan_basis": "记录退出步骤的沿用线索",
}
# What each use of a decision model is, as the Models and Team pages draw it: ``speed`` lets a standard
# model's step be skipped or shortened, ``guard`` adds a check and saves nothing, ``trader`` reads a
# primary document the reader signed. ``stage`` is where in the work it sits, ``task`` the standard
# model's task it stands in front of, and ``does`` what a confident answer does.
JEV_USES: dict[str, dict[str, str]] = {
    "screen": {
        "kind": "speed",
        "stage": "news",
        "task": "triage",
        "name": "噪音初筛",
        "does": "没有新事实、又不重要的新闻直接记为噪音，不再交给标准模型初筛",
    },
    "same_story": {
        "kind": "speed",
        "stage": "weigh",
        "task": "gate",
        "name": "复述识别",
        "does": "72 小时内研判过的同一件事、没有新事实的复述，不再对照计划、不再重新研判",
    },
    "expedite": {
        "kind": "speed",
        "stage": "weigh",
        "task": "gate",
        "name": "新披露直送",
        "does": "计划没在等事件时，明确的新披露不等对照计划，直接送去深度研判",
    },
    "research": {
        "kind": "speed",
        "stage": "analysis",
        "task": "research",
        "name": "沿用查证",
        "does": "6 小时内的联网查证已经覆盖新报道的说法时沿用它，不再上网查",
    },
    "sentinel": {
        "kind": "guard",
        "stage": "analysis",
        "task": "reading",
        "name": "网页指令警示",
        "does": "查证读到的网页里有写给 AI 的指令时提醒查证模型另找来源，网页照常读",
    },
    "consistency": {
        "kind": "guard",
        "stage": "analysis",
        "task": "analysis",
        "name": "结论核对",
        "does": "研判写完后核对结论和建议的方向，标明冲突的部分并保留原文",
    },
    "plan_basis": {
        "kind": "guard",
        "stage": "plan",
        "task": "analysis",
        "name": "退出依据观察",
        "does": "修计划时记录退出步骤的沿用线索，只记录，不填任何字段",
    },
    "intraday": {
        "kind": "trader",
        "stage": "trader",
        "task": "intraday",
        "name": "日内策略",
        "does": "只在日内模板里按步骤筛选、拟订计划或复盘，不授予下单权",
    },
    "event_match": {
        "kind": "guard",
        "stage": "news",
        "task": "event_search",
        "name": "事件快筛",
        "does": "判断新标题是否在讲监测的事件，相关的留作线索并唤醒查证，明显无关的只计数，不判定结果",
    },
    "event_source": {
        "kind": "trader",
        "stage": "trader",
        "task": "event_review",
        "name": "公告初判",
        "does": "按你确认的清单初判公告，标准模型同时独立复核",
    },
}
# A failure whose cause is the reader's to mend, said in their terms.
OUTAGE_HINTS = (
    (
        ("sign-in", "ocx login", "Failed to authenticate", "OAuth session expired"),
        "这是模型账号的登录失效了：到 opencodex 的管理界面重新登录这个账号（“模型”页有入口），"
        "登录好以后研判会自己恢复。",
    ),
)
PLAN_TICK_SECONDS = 30.0  # how often the clock is checked against the plans' key dates
STREAM_IDLE_SECONDS = 5.0  # between looks for a market source that can push its prices
IDLE_QUOTE_SECONDS = 900  # outside the session prices barely move
# Before the open and after the close, how often the lines an order was confirmed for in those hours
# are looked at against a fresh reading of the market source: the push may hear nothing for minutes.
EARLY_SECONDS = 60.0
TRIAGE_ROUNDS_PER_CYCLE = 6
TRIAGE_IDLE_SECONDS = 180.0  # retry pending stories even when no new article arrives
# Each market source whose watchlist news is polled is a job of its own, "<provider>_news", beside
# the public sources; a source that pushes its news (Alpaca) is not polled.
NEWS_PUSH = {f"{name}_news": name for name, provider in PROVIDERS.items() if provider.supports("news_push")}
SHARED_PUSH = {
    f"{name}_news_stream": name
    for name, provider in PROVIDERS.items()
    if provider.supports("shared_news_push")
}
FEED_POLLS = {f"{name}_news": name for name in polled_news()}
DEMO_LOOKUP_SECONDS = 3.0  # what the demo waits for the SEC's list before it uses its own few names
POLLED_NEWS = (*FEED_POLLS, "google_news", "sec_filings")
OPTION_REFRESHES_PER_CYCLE = 3
REVIEWS_PER_CYCLE = 1
SCORECARD_DAYS = 180
DIGEST_GRACE_SECONDS = 90 * 60
TAIL_GRACE_SECONDS = 2.0  # how long after a bar is over the market source is asked for it
TAIL_BARS = 20
CHART_RANGES = {"1D": 1, "5D": 5, "1M": 31, "3M": 92, "6M": 183, "YTD": 0, "1Y": 366, "5Y": 1827, "ALL": 0}


def _said(part: dict[str, Any] | None, *keys: str) -> dict[str, Any] | None:
    """A copy of ``part`` with the fixed labels under ``keys`` said in the reader's language."""
    return part and part | {key: wording.say(part[key]) for key in keys if part.get(key)}


def _setting_said(setting: dict[str, Any] | None) -> dict[str, Any] | None:
    """What goes on around a stock as the page shows it: the trend of its sector's fund and of each
    index said in the reader's language. The snapshot keeps them as they are measured."""
    if not setting:
        return setting
    market = setting.get("market")
    return setting | {
        "sector": _said(setting.get("sector"), "trend"),
        "theme": _said(setting.get("theme"), "trend"),
        "market": market and market | {"indexes": [_said(index, "trend") for index in market["indexes"]]},
    }


def _holdability_said(holdability: dict[str, Any] | None) -> dict[str, Any] | None:
    """How well a stock holds, as a page shows it: the grade's label and the factors' names said in the
    reader's language (``fundamentals.holdability`` keeps both in Chinese, and goes by the names)."""
    said = _said(holdability, "label")
    if said and said.get("factors"):
        said["factors"] = [_said(factor, "name") for factor in said["factors"]]
    return said


def _same_week(first: str, day: str) -> bool:
    """Whether two days (ISO dates) fall in one calendar week, as weekly bars are folded."""
    return date.fromisoformat(first).isocalendar()[:2] == date.fromisoformat(day).isocalendar()[:2]


def _lines(*notes: str) -> str:
    """Several notes as one, each line of them once."""
    return "\n".join(dict.fromkeys(line for note in notes for line in note.splitlines() if line))


def _told_once(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """News without what a monitor came upon under a headline that a feed, or another monitor, has too."""
    told = {row["title"] for row in rows if row["source"] not in MONITORED}
    kept = []
    for row in rows:
        if row["source"] in MONITORED:
            if row["title"] in told:
                continue
            told.add(row["title"])
        kept.append(row)
    return kept


class Hub:
    """In-process fan-out of dashboard events (server-sent events)."""

    def __init__(self) -> None:
        self.closed = False
        self._subscribers: set[asyncio.Queue[str]] = set()

    def publish(self, kind: str, data: dict[str, Any] | None = None) -> None:
        # Tabs still running the previous dashboard interrupt on every 'alert'.
        # Give local-only updates their own event so those tabs safely ignore them.
        if kind == "alert" and data and data.get("silent"):
            kind = "silent-alert"
        frame = f"event: {kind}\ndata: {json.dumps(data or {}, ensure_ascii=False)}\n\n"
        self._broadcast(frame)

    def close(self) -> None:
        self.closed = True
        self.recheck_sessions()  # wake idle subscribers; even a full queue sees closed before yielding

    def recheck_sessions(self) -> None:
        """Wake idle streams for an access check without sending application data."""
        self._broadcast(": keep-alive\n\n")

    def _broadcast(self, frame: str) -> None:
        for queue in self._subscribers:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(frame)

    async def stream(self, allowed: Callable[[], bool] | None = None) -> AsyncIterator[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        try:
            frame = "event: hello\ndata: {}\n\n"
            while not self.closed and (allowed is None or allowed()):
                yield frame
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=20)
                except TimeoutError:
                    frame = ": keep-alive\n\n"
        finally:
            self._subscribers.discard(queue)


class Engine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.password_set: Callable[[], bool] = lambda: False
        self.hub = Hub()
        self.store = Store(config.data_dir / "advisor.sqlite3", lambda: self.hub.publish("activity", {}))
        timing.record(self.store.interrupt_analysis_timings)
        self.settings = Settings(self.store, channel_defaults(), demo=config.demo)
        wording.use(self.settings["reader"]["language"])
        self._sending_notices: set[tuple[str, int, str]] = set()
        self.store.alert_targets = self._alert_targets
        for interrupted in self.store.interrupted_deliveries():
            self._record_delivery(interrupted, "unknown")
        self.http = Http("QuantPixie-Advisor/1.0")
        self._jev_http = httpx.AsyncClient(trust_env=False)
        self.jev = Jev(self._jev_http, self.settings, self.store)
        self.jev.closed = config.sample_answers
        self.sec = Sec(self.http, self.store, self.settings["sources"]["sec_user_agent"])
        self.sec.policy = lambda: self.settings["tuning"]
        self.llm = LLM(
            self.settings["llm"], config.data_dir, samples=config.sample_answers, desktop=config.desktop
        )
        self.llm.tuning = lambda: self.settings["tuning"]
        self.llm.resize_tuned_lanes()
        self.llm.jev = self.jev
        self.llm.ledger = self._record_call  # every call on the record, for the Models page
        self._pricing_slots = asyncio.Semaphore(2)
        self.llm.instruct(self.settings["prompts"])
        # Claude Code reaches the page reader over this service's own port, from this machine.
        self.pages = self.llm.pages = PageReader(
            self.llm,
            f"{config.local_url}/mcp/pages",
            lambda: self.settings["sources"]["sec_user_agent"],
            jev=self.jev,
            store=self.store,
            settings=self.settings,
        )
        self.dossier = Dossier(self.store, self.llm, self.settings)
        self.connections = Connections(self.http, self.store, self.settings, config)
        market, feeds, broker = self.connections.wired()
        self.research = Research(
            self.store,
            market,
            self.sec,
            broker,
            option_source=self.connections.option_source,
            calendar_sources=self.connections.calendar_sources,
        )
        self._set_research_sources()
        self._stream_changes = {
            name: asyncio.Event() for name in ("price", "chart", "rtpr", "broker", *NEWS_PUSH, *SHARED_PUSH)
        }
        self._rtpr = self.connections.rtpr if self.settings["sources"]["rtpr_push"] else None
        self.live = LiveBars()  # the newest minutes as the trade stream tells them, for the charts
        self.replays = Replays(self.store)
        self.research.policy = lambda: self.settings["tuning"]
        self.research.on_exit_alert = lambda row: self._spawn(self._deliver_alert(**row))
        if isinstance(broker, (RobinhoodBroker, SchwabBroker, TradeStationBroker)):
            self._bind_broker_write_check(broker)
        self.rss = Rss(self.http)
        self.newsroom = Newsroom(self.store, self.settings, self.rss, self.sec, feeds, self.llm, jev=self.jev)
        self.discussion = Discussion(self.store, self.llm, self.research, self.dossier)
        self.discussion.policy = lambda: self.settings["tuning"]
        self.planner = Planner(
            self.store,
            self.settings,
            self.research,
            self.llm,
            alert=self.raise_alert,
            jev=self.jev,
            reanalyse=self.request_analysis,
            publish=self.hub.publish,
        )
        self.planner.deliver = self._deliver_alert
        self._receipt_account = None
        self._startup_receipts: list[dict] = []
        self.store.on_standing_alert = self._startup_receipts.append

        self.reviews = Reviews(self)
        self.planner.position_reviews = self.position_reviews = PositionReviews(self)
        if not config.demo:
            self.planner.reviews = self.reviews
        self.intraday = Intraday(self)
        self.calibration = Calibration(
            self.store,
            self.settings,
            self.jev,
            JEV_USES,
            self.hub.publish,
            self.planner.expedite_coverage,
            Judges(self.llm, self.settings, self.store),
        )
        self.analyst = Analyst(
            self.store,
            self.research,
            self.llm,
            self.sec,
            self.dossier,
            jev=self.jev,
            settings=self.settings,
            settling=self.planner.settling,
        )
        self.assistant = Assistant(self)
        self.llm.team = lambda: self.settings["team"]  # what each role may do narrows its tasks
        self._queue: dict[str, dict[str, Any]] = {}
        self._running: dict[str, dict[str, Any]] = {}  # the analyses under way, each with the job it answers
        # Analyses called for by what was held against a plan already, beside the queue (``follow_up``).
        self._follow_ups: dict[str, dict[str, Any]] = {}
        # The news being held against a plan ahead of the next analysis, by stock (``_ask_ahead``).
        self._asking: dict[str, dict[str, Any]] = {}
        # Analyses are failing: the error, since when, how many in a row, and of which stocks.
        self._outage: dict[str, Any] | None = None
        self._retry_at = 0.0  # monotonic: while the channel is at fault, when what is owed is next tried
        self._progress: dict[str, Progress] = {}  # what each running analysis has said so far
        self._work: dict[str, Progress] = {}  # what other model work a page waits on has said (``following``)
        self._onboarding: set[str] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._heartbeat = health.Heartbeat(config.data_dir)
        self._discussing: dict[int, asyncio.Task[Any]] = {}  # each answer to the reader in the making
        self._discussion_steered: set[int] = set()  # answers stopped because the reader steered
        self._startup_alerts: list[dict[str, Any]] = []
        self._anomalies: dict[str, str] = {}
        self._resurvey = False  # the market source changed: the next market cycle reviews every stock
        self._reviewing_market: asyncio.Task[Any] | None = None
        self._beside: asyncio.Task[Any] | None = None  # fetching what the watchlist is compared with
        self._comparison_run = ""
        self._last_poll = dict.fromkeys(("news", *POLLED_NEWS, "market"), 0.0)
        self._news_poll_started: dict[str, float] = {}  # monotonic starts of the independent polls
        self._session_open = is_market_open()
        self.event_watcher: EventWatcher | None = None
        self._budget_cache: tuple[datetime, int, dict] | None = None
        self._budget_start: datetime | None = None
        self.discovery = Discovery(self)
        self.plan_checks = PlanChecks(self)
        self.bundles: Bundles | None = None
        self._wakes = {
            name: asyncio.Event()
            for name in (
                "triage",
                *POLLED_NEWS,
                "market",
                "analysis",
                "digest",
                "model_budget",
                "backup",
                "plan",
                "checkpoint_review",
                "position_review",
                "early",
                "comparison",
                "event_source",
                "event_monitor",
                "event_bundle",
                "decision_replay",
                "notifications",
                "intraday",
            )
        }
        self._triage_due = 0.0
        self.store.on_triage_reopened = self._wake_triage
        self.newsroom.on_triage_round = self._triage_round
        self.newsroom.on_tagged = self._tagged
        self._robinhood_binding = self.store.load_settings().get("robinhood_broker") or {}
        self._oauth_bindings = {
            name: self.store.load_settings().get(f"{name}_broker_binding") or {}
            for name in self.connections.oauth
        }
        self.connections.robinhood.on_grant_changed = self.robinhood_changed
        self._record_robinhood_binding()
        self._record_oauth_bindings()
        if not self.wire_source(connected=False):
            self._retire_wire()
        if self.newsroom.feed("rtpr") is None:
            self.intraday.wire_changed()

    def wire_source(self, *, connected: bool = True) -> Rtpr | None:
        feed = self.newsroom.feed("rtpr")
        if feed is self._rtpr and feed and (not connected or feed.state == "live"):
            return feed
        return None

    def _retire_wire(self) -> None:
        """The push a watch was signed with is gone: one that needs it, beside an 8-K or alone,
        is never read off another connection."""
        for form in (WIRE_FORM, HEADLINE_FORM):
            self._retire_watches(wording.say("RTPR 来源已更换或关闭，请重新核对触发条件。"), form=form)

    def _bind_broker_write_check(self, broker: RobinhoodBroker | SchwabBroker | TradeStationBroker) -> None:
        def allowed() -> bool:
            return (
                self.research.broker is broker
                and self.settings["broker"]["provider"] == broker.name
                and self.password_set()
                and self.settings["trading"]["enabled"]
            )

        broker.allow_write = allowed

    def _retire_watches(
        self,
        reason: str,
        *,
        judged_otherwise: str | None = None,
        model_otherwise: str | None = None,
        form: str | None = None,
        source: str | None = None,
    ) -> None:
        for arm in self.store.void_event_watches(
            reason=reason,
            judged_otherwise=judged_otherwise,
            model_otherwise=model_otherwise,
            form=form,
            source=source,
        ):
            self.store.log("trade", reason, "warning")
            notice = dict(
                level="urgent",
                symbol=arm["symbol"],
                advisory_id=arm["advisory_id"],
                title=wording.say("{symbol}｜事件狙击授权已作废", symbol=arm["symbol"]),
                body=reason,
            )
            try:
                asyncio.get_running_loop()
            except RuntimeError:  # a changed binding can be discovered while constructing the app
                self._startup_alerts.append(notice)
            else:
                self._spawn(self.raise_alert(**notice))

    def _account_changed(self) -> None:
        self.store.portfolio_suspend()
        self._retire_watches(wording.say("券商账户已更换，这条预授权作废"))
        if any(
            self.settings["trading"][key]
            for key in ("standing_on_source", "standing_on_wire", "standing_on_media")
        ):
            self.settings.update(
                {
                    "trading": {
                        "standing_on_source": False,
                        "standing_on_wire": False,
                        "standing_on_media": False,
                    }
                }
            )
        if self.settings["trading"]["overnight"]:  # said of the old account's broker and its orders
            self.settings.update({"trading": {"overnight": False}})
            self.store.log(
                "trade",
                wording.say("券商账户已更换，“夜盘里也执行预授权”已关闭：核对新账户后请在设置里重新开启"),
                "warning",
            )
        if self.settings["trading"]["enabled"]:
            self.settings.update({"trading": {"enabled": False}})
            self.store.log(
                "trade",
                wording.say("券商账户已更换，“从看板提交订单”已关闭：核对新账户后请在设置里重新开启"),
                "warning",
            )
        self.store.end_standing(None, "void", wording.say("券商账户已更换，这条预授权作废"))

    def _record_robinhood_binding(self) -> bool:
        # A grant can be committed just before a restart interrupts its local safety resets.
        if self.settings["broker"]["provider"] == "robinhood":
            binding = {"grant": self.connections.robinhood.broker_grant}
        else:
            binding = {}
        if binding == self._robinhood_binding:
            return False
        self._account_changed()
        self.store.save_settings("robinhood_broker", binding)
        self._robinhood_binding = binding
        return True

    def _record_oauth_bindings(self) -> bool:
        changed = False
        for name, logins in self.connections.oauth.items():
            binding = {"grant": logins["broker"].grant} if self.settings["broker"]["provider"] == name else {}
            if binding == self._oauth_bindings[name]:
                continue
            if not changed:
                self._account_changed()
            self.store.save_settings(f"{name}_broker_binding", binding)
            self._oauth_bindings[name] = binding
            changed = True
        return changed

    def robinhood_changed(self) -> None:
        payload: dict[str, Any] = {"data_mode": self.research.data_mode}
        if self.settings["broker"]["provider"] == "robinhood":
            self.rewire()
            self.wake()
            payload["trading_enabled"] = self.settings["trading"]["enabled"]
        self.hub.publish("settings", payload)

    # --- lifecycle --------------------------------------------------------------------

    def _record_call(self, row: dict[str, Any]) -> None:
        """Every proxy run needs its receipts, including named combos with a known base price."""
        called = self.store.add_model_call(row)
        conversation = row.get("conversation")
        if not (called and conversation and row.get("backend") == "opencodex"):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._spawn(self._price_served(called, str(conversation), row["model"], row.get("tokens")))

    async def _price_served(
        self, called: int, conversation: str, model: str, tokens: int | None = None
    ) -> None:
        """Read from opencodex's log which models served one run, and keep that with the call."""
        recorded = 0
        for wait in SERVED_LOOKS:
            await asyncio.sleep(wait)
            try:
                async with self._pricing_slots:
                    requests = await self.llm.opencodex.requests(conversation, model)
                total = sum(request.get("tokens", 0) for request in requests)
                if requests and total >= recorded:
                    self.store.set_model_requests(called, requests)
                    recorded = total
                if requests and total >= (tokens or 0) and all("tokens" in r for r in requests):
                    return
            except Exception as error:  # the record is a courtesy: it never troubles the service
                log.debug("What served a run of %s could not be read: %s", model, error)

    def _set_research_sources(self) -> None:
        self.research.use_series(self.connections.history, self.connections.intraday)
        explicit = bool(self.settings["sources"]["options"])
        self.research.use_options(self.connections.option_source if explicit else None, follow=not explicit)
        self.research.use_calendars(self.connections.calendar_sources)

    def rewire(self) -> None:
        """Take the market source, the news feeds and the broker as Settings now have them.

        A role whose credentials did not change keeps its connection and everything fetched over
        it. Another broker is another account: what the reader switched on or confirmed for the
        old one was not said of this one.
        """
        self.discovery.change()
        self.reviews.reader.clear()
        previous = {source.name: source for source in self.newsroom.feeds}
        prior = self._listeners()
        evidence = self.research.evidence_sources
        chart = (
            self.research.market,
            self.research.history,
            self.research.intraday,
            self.connections.chart_stream,
        )
        old_wire = self.connections.rtpr
        old_trigger = self.wire_source(connected=False)
        market, self.newsroom.feeds, broker = self.connections.wired()
        self._rtpr = self.connections.rtpr if self.settings["sources"]["rtpr_push"] else None
        if old_trigger and old_trigger is not self.wire_source(connected=False):
            self._retire_wire()
        if previous.get("rtpr") is not self.newsroom.feed("rtpr"):
            self.intraday.wire_changed()
        if old_wire and old_wire is not self._rtpr:
            old_wire.clear()
        if old_wire is not self.connections.rtpr or prior["rtpr"] is not self._rtpr:
            self.hub.publish("rtpr", {"reset": True})
        for name, source in previous.items():
            if source is not self.newsroom.feed(name):
                self.newsroom.source_errors.pop(name, None)
        for job, name in FEED_POLLS.items():
            if self.newsroom.feed(name) is not previous.get(name):  # new credentials: poll them at once
                self._news_poll_started.pop(job, None)
                self._last_poll[job] = 0.0
        binding_changed = self._record_robinhood_binding()
        oauth_changed = self._record_oauth_bindings()
        if broker is not self.research.broker or market is not self.research.market:
            self.intraday.suspend(all_tracks=True)
            self.store.portfolio_suspend()
        if broker is not self.research.broker:
            if not binding_changed and not oauth_changed:
                self._account_changed()
            self.research.attach(broker)
            if isinstance(broker, (RobinhoodBroker, SchwabBroker, TradeStationBroker)):
                self._bind_broker_write_check(broker)
        if market is not self.research.market:
            self.research.use(market)
            self._resurvey = True

        self._set_research_sources()
        if evidence != self.research.evidence_sources and self._reviewing_market:
            self._reviewing_market.cancel()
            self._reviewing_market = None
        if chart != (market, self.research.history, self.research.intraday, self.connections.chart_stream):
            self.live = LiveBars()
            self.hub.publish("chart_source", {"epoch": self.live.epoch})
        for role, source in self._listeners().items():
            if prior[role] is not source:
                self._stream_changes[role].set()

    def apply_settings(self, patch: dict[str, Any]) -> None:
        """Persist a settings change and rebuild whatever depends on it."""
        sources = self.settings["sources"]
        previous = {key: sources[key] for key in ("google_news", "sec_filings")}
        source_was_on = self.settings["trading"]["standing_on_source"]
        headline_was_on = self.settings["trading"]["standing_on_wire"]
        judge_was = self.settings["trading"]["source_judge"]
        decided_by = self.jev.model_id
        self.settings.update(patch)
        trading = self.settings["trading"]
        if patch.keys() & {"events", "llm", "team", "analysis", "jev", "sources", "broker"}:
            self.discovery.change()
        if trading["standing_on_media"] and not trading["standing_on_source"]:
            self.settings.update({"trading": {"standing_on_media": False}})
        if trading["standing_on_wire"] and not trading["standing_on_source"]:
            # The switch for a headline alone stands on the one for any first-hand text, and goes
            # off with it: switching that one on again later says nothing of headlines.
            self.settings.update({"trading": {"standing_on_wire": False}})
        if "trading" in patch and not (
            self.settings["trading"]["enabled"] and self.settings["trading"]["standing"]
        ):
            self.intraday.suspend(all_tracks=True)
            self.store.portfolio_suspend()
        for key, enabled in previous.items():
            if self.settings["sources"][key] != enabled:
                self._news_poll_started.pop(key, None)
                self._last_poll[key] = 0.0
                self.newsroom.source_errors.pop("sec" if key == "sec_filings" else key, None)
        if "llm" in patch:
            self.llm.configure(self.settings["llm"])
        if "tuning" in patch:
            self.llm.resize_tuned_lanes()
        if "reader" in patch:  # what is written from here on is written in the reader's language
            wording.use(self.settings["reader"]["language"])
        if "sources" in patch or "broker" in patch:
            self.rewire()
            self.sec.set_user_agent(self.settings["sources"]["sec_user_agent"])
        if source_was_on and not self.source_ready():
            reason = wording.say("事件狙击所需的设置已关闭，这份授权已作废。")
            if self.source_ready(bundle=True):
                for source in ("sec_event", "sec_filing", "rtpr_wire"):
                    self._retire_watches(reason, source=source)
            else:
                self._retire_watches(reason)
        if self.bundles:
            self.bundles.retire_changed()
        if headline_was_on and not self.settings["trading"]["standing_on_wire"]:
            self._retire_watches(
                wording.say("“RTPR 标题单独触发”已关闭，这份授权已作废。"), form=HEADLINE_FORM
            )
        if (judge := self.settings["trading"]["source_judge"]) != judge_was:
            # A watch is read by the reader it was signed for: none is handed to another.
            self._retire_watches(
                wording.say(
                    "判读模型已更换为{judge}。原有事件狙击授权已作废，需要时请重新确认。",
                    judge=wording.say(SOURCE_JUDGES.get(judge, judge)),
                ),
                judged_otherwise=judge,
            )
        if judge == "jev" and (model := self.jev.model_id) != decided_by:
            # A checklist was rehearsed on one decision model and signed for it: another model reads
            # the same passages its own way, so nothing signed for the first is read by the second.
            self._retire_watches(
                wording.say(
                    "决策模型已经换成 {model}。原有事件狙击授权已作废，需要时请重新确认。", model=model
                ),
                model_otherwise=model,
            )
        # Which sections changed goes out too: a Settings page open elsewhere shows what is in force
        # now, and does not put its older copy back with its next save.
        self.hub.publish("settings", {"data_mode": self.research.data_mode, "sections": sorted(patch)})
        if "plan" in patch:  # a plan card shows what the plan's rules make of it, the risk budget for one
            self.hub.publish("plan", {})
        self.wake()

    def reword(self, name: str, text: str) -> dict[str, Any]:
        """Take the reader's wording of one prompt from the next call on; blank puts ours back.

        Raises ``ValueError`` saying why a wording cannot be used.
        """
        self.settings.update({"prompts": {name: revised(name, text)}})
        self.llm.instruct(self.settings["prompts"])
        if self.bundles:
            self.bundles.retire_changed()
        prompt = self.llm.prompts()[name]
        title = prompt["title"]  # named in the reader's language already
        if prompt["state"] == "builtin":
            line = wording.say("提示词“{title}”已恢复内置版本，从下一次调用起生效", title=title)
        elif prompt["state"] == "added":
            line = wording.say("提示词“{title}”已加上读者的补充，从下一次调用起生效", title=title)
        else:
            line = wording.say("提示词“{title}”已由读者改写，从下一次调用起生效", title=title)
        self.store.log("system", line)
        self.hub.publish("settings", {"data_mode": self.research.data_mode})
        return prompt

    def wake(self) -> None:
        """Run every loop now instead of waiting out its interval."""
        for event in self._wakes.values():
            event.set()

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        # Independent background work (e.g. dossier consolidation) owns none of this attempt’s time.
        with timing.using_attempt(None):
            task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)
        return task

    def _task_finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            operation = task.get_coro().__qualname__
            log.error("background task %s failed", operation, exc_info=error)
            self.store.log_error(
                operation, wording.say("后台任务异常终止（{kind}）", kind=type(error).__name__)
            )

    async def _report_health(self) -> None:
        while not self.hub.closed:
            self._heartbeat.write()
            await asyncio.sleep(health.INTERVAL)

    async def start(self) -> None:
        self.store.on_standing_alert = lambda alert: self._spawn(self._deliver_alert(**alert))
        for alert in self._startup_receipts:
            self.store.on_standing_alert(alert)
        self._startup_receipts.clear()
        await self.planner.restore_ends()
        last = self._heartbeat.healthy
        # A stop as short as an update takes asks nothing of the reader: the activity record has it.
        if last and utcnow().timestamp() - last > health.LATE and self.store.watchlist():
            self._startup_alerts.append(
                dict(
                    level="notice",
                    title=wording.say("服务已重启，请核对监测空窗"),
                    body=wording.say(
                        "上次正常心跳为 {last}，本次启动为 {now}。期间可能漏掉短暂触线。"
                        "请核对行情和券商回执，看板不会根据历史触线补下单。",
                        last=iso(datetime.fromtimestamp(last, MARKET_TZ)),
                        now=iso(utcnow()),
                    ),
                )
            )
        self._spawn(self._report_health())
        for notice in self._startup_alerts:
            self._spawn(self.raise_alert(**notice))
        self._startup_alerts.clear()
        for key in self.intraday.interrupted_tracks:
            self._spawn(self.intraday.notice(self.store.intraday_live(key)))
        self.intraday.interrupted_tracks.clear()
        if interrupted := self.intraday.interrupted:
            self.intraday.interrupted = None
            self._spawn(self.intraday.notice(self.store.intraday_live(interrupted["id"])))
        mode, backend = self.research.data_mode, self.llm.status()["backend"]
        self.store.log(
            "system",
            wording.say(
                "服务启动（行情源：{data_mode}，模型通道：{backend}）", data_mode=mode, backend=backend
            )
            if backend
            else wording.say("服务启动（行情源：{data_mode}，模型通道：未配置）", data_mode=mode),
        )
        self.store.orphan_pending_discussion()
        self.store.orphan_pending_assistant()
        self.plan_checks.resume()
        for name in POLLED_NEWS:
            self._spawn(self._forever(name, partial(self._poll_news_source, name)))
        for name, loop in (
            ("triage", self._triage_cycle),
            ("market", self._market_cycle),
            ("analysis", self._analysis_cycle),
            ("digest", self._digest_cycle),
            ("model_budget", self._model_budget_cycle),
            ("backup", self._backup_cycle),
            ("plan", self._plan_cycle),
            ("early", self._early_cycle),
            ("comparison", self._comparison_cycle),
            ("event_source", self._watch_cycle),
            ("event_monitor", self.discovery.cycle),
            ("event_bundle", self._bundle_cycle),
            ("decision_replay", self._replay_cycle),
            ("notifications", self._notification_cycle),
            ("intraday", self._intraday_cycle),
        ):
            self._spawn(self._forever(name, loop))
        if self.planner.reviews:
            self._spawn(self._forever("checkpoint_review", self.reviews.cycle))
            self._spawn(self._forever("position_review", self.position_reviews.cycle))
        self._spawn(self._recover_reviews())
        self._spawn(self._news_stream())
        self._spawn(self._price_stream())
        self._spawn(self._selected_stream("chart", self._read_chart))
        self._spawn(self._selected_stream("rtpr", self._read_wire))
        self._spawn(self._order_stream())

    def begin_shutdown(self) -> None:
        self.planner.stopping = True
        self.hub.close()

    async def stop(self) -> None:
        self.begin_shutdown()
        await self.intraday.close()
        await self.calibration.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.planner.close()
        timing.record(self.store.interrupt_analysis_timings)
        if self.event_watcher:
            await self.event_watcher.close()
        await self.llm.close()
        await self._jev_http.aclose()
        await self.pages.close()
        await self.connections.robinhood.close()
        await self.http.close()
        self.store.close()

    async def _bundle_cycle(self) -> float:
        return await self.bundles.cycle() if self.bundles else 60.0

    def source_ready(self, *, bundle: bool = False) -> bool:
        return bool(
            self.password_set()
            and (self.discovery.active if bundle else self.settings["sources"]["sec_filings"])
            and all(
                self.settings["trading"][key] is True for key in ("enabled", "standing", "standing_on_source")
            )
            # The reader the watches are signed for must be there to read: Jev, or the model channel.
            and (self.settings["trading"]["source_judge"] == "model" or self.jev.mode("event_source") == "on")
            and self.llm.ready
        )

    async def readings_ended(self, arm: dict[str, Any], reason: str) -> None:
        """A watch that waits for both readings went out of service without its order: the reader is
        told at once, with the reason."""
        self.store.log(
            "trade",
            wording.say("{symbol} 事件狙击未提交订单。{reason}", symbol=arm["symbol"], reason=reason),
            "warning",
        )
        self.hub.publish("plan", {"symbol": arm["symbol"]})
        await self.raise_alert(
            level="urgent",
            symbol=arm["symbol"],
            advisory_id=arm["advisory_id"],
            plan_step=arm["event_id"],
            prompt=True,
            title=wording.say("{symbol}｜事件狙击已停止", symbol=arm["symbol"]),
            body=reason,
        )

    async def _recover_reviews(self) -> None:
        # A restart can interrupt the independent reader after an order has left the desk.
        # Recover only its missing opinion, from the identical document, never the fast decision.
        if not self.event_watcher:
            return
        # A report signed to wait for both readings, and the service stopped before both were in.
        reason = wording.say("服务在两次判读完成前重启，订单没有提交，这份授权已作废，不会补发。")
        for arm in self.store.end_interrupted_readings(reason):
            await self.readings_ended(arm, reason)
        for arm in self.store.event_reviews_due():
            self.position_reviews.prepare_context(arm["symbol"])
            try:
                if self.settings["sources"]["sec_filings"] and self.llm.ready:
                    await self.event_watcher.resume_review(arm)
                else:
                    await self.event_watcher.on_result(
                        arm,
                        "review",
                        arm["fast"]
                        | {
                            "outcome": "unknown",
                            "evidence": [],
                            "reason": wording.say(
                                "重启后暂时无法独立复核原公告。建议暂缓追加操作，原委托不会重发。"
                            ),
                            "judged_at": iso(utcnow()),
                        },
                    )
            except Exception as error:
                self.store.log_error("event_source", type(error).__name__)
                await self.raise_alert(
                    level="urgent",
                    symbol=arm["symbol"],
                    advisory_id=arm["advisory_id"],
                    title=wording.say("{symbol}｜事件狙击复核", symbol=arm["symbol"]),
                    body=wording.say("重启后暂时无法独立复核原公告。建议暂缓追加操作，原委托不会重发。"),
                )

    async def _intraday_cycle(self) -> float:
        if not self.intraday.ready():
            self.intraday.lost_focus()
            if not self.store.intraday_tracks():
                return 15.0
        try:
            await self.intraday.scan()
        except IntradayError as error:
            self.intraday.issue = str(error)
            return 5.0
        except SourceError:
            self.intraday.issue = "source"
            return 5.0
        return 1.0

    async def _watch_cycle(self) -> float:
        if not self.event_watcher or not self.source_ready():
            return 60.0
        return await self.event_watcher.tick()

    async def _forever(self, name: str, cycle: Any) -> None:
        """Run one loop for the life of the process; a failed cycle is logged, never fatal."""
        wake = self._wakes[name]
        while not self.hub.closed:
            wake.clear()  # cleared before the cycle so a wake-up arriving mid-cycle is not lost
            self._heartbeat.begin(name)
            try:
                delay = await cycle()
                if name != "market" or "quotes" not in self.research.errors or not self.store.watchlist():
                    self._heartbeat.completed(name, delay)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.exception("%s loop failed", name)
                failed = wording.say("后台任务出错：{kind}: {error}", kind=type(error).__name__, error=error)
                self.store.log_error(name, failed)
                delay = 30.0
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), delay)

    # --- watchlist --------------------------------------------------------------------

    async def identify(self, raw_symbol: str) -> dict[str, Any]:
        """Whose ticker this is: ``{symbol, name, cik}``, as far as it is known. Raises ``ValueError``
        for one that is neither registered with the SEC nor quoted by a real market source."""
        symbol = raw_symbol.strip().upper()
        if not SYMBOL_PATTERN.match(symbol):
            raise ValueError(wording.say("股票代码格式不正确"))
        entry = None
        listed = self._demo_symbols.get(symbol)  # the demo knows a few without asking anyone
        with contextlib.suppress(SourceError, TimeoutError):
            async with asyncio.timeout(DEMO_LOOKUP_SECONDS if listed else None):
                entry = await self.sec.lookup(symbol) or await self.sec.lookup(symbol.replace(".", "-"))
        if entry is None and listed:
            return {"symbol": symbol, "name": listed, "cik": None}
        if entry is None:
            # Not an SEC registrant: accept only if a real market source can actually quote it.
            quotes = {}
            if self.research.data_mode == "live":
                with contextlib.suppress(SourceError):
                    quotes = await self.research.market.quotes([symbol])  # type: ignore[union-attr]
            if symbol not in quotes:
                raise ValueError(
                    wording.say("找不到代码 {symbol}，请确认它是美股上市的股票或 ETF", symbol=symbol)
                )
        return {
            "symbol": symbol,
            "name": entry["name"] if entry else symbol,
            "cik": entry["cik"] if entry else None,
        }

    @property
    def _demo_symbols(self) -> dict[str, str]:
        simulated = self.config.demo and self.research.data_mode == "simulated"
        return sample_answers.SYMBOLS if simulated else {}

    async def search_symbols(self, text: str) -> list[dict[str, str]]:
        try:
            async with asyncio.timeout(DEMO_LOOKUP_SECONDS if self._demo_symbols else None):
                found = await self.sec.search(text)
        except (SourceError, TimeoutError):
            found = []
        known = {row["symbol"] for row in found}
        listed = sample_answers.search(text) if self._demo_symbols else []
        return found + [row for row in listed if row["symbol"] not in known]

    async def add_symbol(self, raw_symbol: str) -> dict[str, Any]:
        symbol = raw_symbol.strip().upper()
        if self.store.watch(symbol):
            raise ValueError(wording.say("{symbol} 已在自选中", symbol=symbol))
        known = await self.identify(symbol)
        self.store.add_watch(symbol, known["name"], known["cik"])
        if self.connections.rtpr:
            self.hub.publish("rtpr", {"reset": True})
        self.store.log("watchlist", wording.say("加入自选：{symbol}", symbol=symbol))
        self._spawn(self._onboard(symbol))
        self._wakes["market"].set()
        self._wakes["comparison"].set()
        return self.store.watch(symbol)  # type: ignore[return-value]

    async def _onboard(self, symbol: str) -> None:
        """Bring a new symbol up to date: price history, a month of news, then a first analysis."""
        watch = self.store.watch(symbol)
        if watch is None:
            return

        def judged(batch: list[dict[str, Any]]) -> None:  # the news of the other stocks among it
            for row in batch:
                if others := [name for name in row["symbols"] if name not in self._onboarding]:
                    self._consider(row | {"symbols": others})

        self._onboarding.add(symbol)
        try:
            await self.research.warm([symbol])
            await self.research.refresh_quotes([symbol])
            since = utcnow() - timedelta(days=self.settings["sources"]["backfill_days"])
            await self.newsroom.collect([watch], since=since)
            if self.llm.samples and self._demo_symbols and not self.store.has_news(symbol):
                self.newsroom.ingest_watched(sample_answers.news(symbol, utcnow()))
            self.hub.publish("news", {"symbol": symbol})
            for _ in range(self.settings["tuning"]["triage_rounds"]):
                if not await self.newsroom.triage(on_judged=judged):
                    break
        finally:
            self._onboarding.discard(symbol)
            self._wake_triage()  # also schedule retries and any remaining backlog
        self.hub.publish("news", {"symbol": symbol})
        if self.store.watch(symbol):
            self.request_analysis(symbol, trigger="initial", delay=0)

    def remove_symbol(self, symbol: str) -> None:
        self.store.void_event_watches(symbol, reason=wording.say("股票已移出关注列表"))
        self.store.remove_watch(symbol)
        if wire := self.connections.rtpr:
            wire.items({watch["symbol"] for watch in self.store.watchlist()})
            self.hub.publish("rtpr", {"reset": True})
        self.store.cache_drop(f"draft-review:{symbol}:")
        self.store.cache_drop(f"plan-check:{symbol}")
        self.store.forget_first_plan(symbol)
        self.store.purge_symbol_news(symbol)
        self.plan_checks.forget(symbol)
        self._asking.pop(symbol, None)
        self._running.get(symbol, {}).pop("read_along", None)
        for waiting in (self._queue, self._follow_ups):
            if queued := waiting.pop(symbol, None):
                timing.record(self.store.close_queued_timing, queued["job_id"], "cancelled")
        self.store.log("watchlist", wording.say("移出自选：{symbol}", symbol=symbol))

    def comparison_changed(self, symbol: str) -> None:
        self.hub.publish("comparison", {"symbol": symbol})
        self._wakes["comparison"].set()

    def _comparison_enabled(self) -> bool:
        return (
            self.settings["analysis"]["comparison_research"]
            and self.research.data_mode == "live"
            and self.llm.can_research
        )

    def _comparisons_shown(self, watch: dict[str, Any]) -> dict[str, Any]:
        shown = {"enabled": self._comparison_enabled()}
        for field in COMPARISON_FIELDS:
            entry = watch["comparison"].get(field) or {}
            shown[field] = {
                **{key: entry[key] for key in ("at", "outcome", "evidence", "note") if key in entry},
                "by": comparison_source(watch, field),
                "running": bool(self._comparison_run and entry.get("run") == self._comparison_run),
            }
        return shown

    async def _comparison_cycle(self) -> float:
        """One symbol at a time; never hold up plan, news or page requests."""
        if not self._comparison_enabled():
            return 60.0
        since = iso(utcnow() - timedelta(days=3))
        for watch in self.store.watchlist():
            fields = [field for field in COMPARISON_FIELDS if comparison_due(watch, field, since)]
            if fields:
                await self._find_comparisons(watch, fields)
                return 15.0
        return 60.0

    async def _comparison_context(self, watch: dict[str, Any]) -> dict[str, Any]:
        """What the search is told of the stock besides its name: the SEC's industry, the start of its
        background brief, the peers the agent found before, and whether it is a fund at all."""
        symbol, cik = watch["symbol"], watch.get("cik")
        company = await self.research.company(symbol, cik) if cik else None
        profile = (company or {}).get("profile") or {}
        # A fund by what it files, as its holdability is rated: an ETF that is one series of a trust has
        # no registrant of its own on file, and is known by the SEC's list of fund tickers.
        fundamentals = await self.research.fundamentals(cik)
        filed_as_fund = bool(
            fundamentals.get("fund") or await self.research.product(watch, profile, fundamentals)
        )
        return {
            "fund": is_fund(symbol, profile.get("sic"), filed_as_fund=filed_as_fund),
            "industry": profile.get("industry") or "",
            "background": self.store.background(symbol)["brief"],
            "peers": watch.get("peers") if comparison_source(watch, "peers") == "agent" else [],
        }

    async def _find_comparisons(self, watch: dict[str, Any], fields: list[str]) -> None:
        symbol, run = watch["symbol"], uuid4().hex
        fields = self.store.begin_comparison(symbol, fields, run, iso(utcnow()))
        if not fields:
            return
        self._comparison_run = run
        self.hub.publish("comparison", {"symbol": symbol})
        provider = self.research.evidence_sources
        found, result = comparison.Discovery(), "insufficient"
        try:
            context = await self._comparison_context(watch)
            with self.following(f"comparison:{symbol}"):
                found = await comparison.discover(watch, fields, self.llm, self.research, context)
        except (LLMError, SourceError) as error:
            result = "unavailable"
            log.info("comparison research for %s unavailable: %s", symbol, type(error).__name__)
        finally:
            self._comparison_run = ""
            if provider != self.research.evidence_sources or not self._comparison_enabled():
                found, result = comparison.Discovery(), "unavailable"
            if self.store.finish_comparison(symbol, run, found.chosen, outcome=result, short=found.short):
                self.hub.publish("comparison", {"symbol": symbol})

    # --- analysis queue ---------------------------------------------------------------

    def material_news(self, symbol: str, days: int = 7, limit: int | None = 3) -> list[int]:
        """The most important recent stories: the evidence for an analysis no headline triggered."""
        rows = self.store.search_news(
            symbol=symbol,
            min_importance=50,
            limit=-1 if limit is None else 40,
            since=iso(utcnow() - timedelta(days=days)),
        )
        leads = {row["cluster_id"]: row for row in sorted(rows, key=lambda row: row["importance"])}
        stories = sorted(leads.values(), key=lambda row: -row["importance"])
        return [row["id"] for row in _told_once(stories)[:limit]]

    def first_plans(self) -> list[str]:
        """Ask for the first analysis of every stock without one, for the first-visit guide.

        Once for each stock, whatever page asks and however often: after that a failed analysis
        keeps to its own waits (``_owe``) until the reader asks for it by hand. One under way is
        not asked for a second time, and what it comes to is waited for before this counts.

        Nobody clicked for it, so it is the analysis a stock gets on being added: the day's ceiling
        and the model budget apply. One the budget holds back is left to go ahead by itself. One that
        failed and waits is tried now, as what it was and with its failures still counted.
        """
        asked = []
        for watch in self.store.watchlist():
            symbol = watch["symbol"]
            if self.job_state(symbol) or self.store.latest_advisory(symbol):
                continue
            job = self._queue.get(symbol)
            if job and self._budget_holds({symbol: job}):
                continue
            if not self.store.claim_first_plan(symbol):
                continue
            if job is None:
                self.request_analysis(symbol, trigger="initial", delay=0)
            else:
                job.pop("owed", None)
                job.pop("reserved", None)  # it asks for its place in the day's allowance once more
                job["due"] = time.monotonic()
                self.hub.publish("job", {"symbol": symbol, "state": "queued"})
            asked.append(symbol)
        return asked

    def request_analysis(
        self,
        symbol: str,
        *,
        trigger: str,
        news_ids: list[int] | None = None,
        note: str = "",
        delay: float | None = None,
    ) -> None:
        """Queue an analysis, or hand important news to the analysis already under way.

        An analysis that only the monitors' findings called for (``follow_up``) is handed no news. News
        keeps the time it has when nobody looks for more, and is then held against the plan by itself.
        What is revised during such a question comes back from there (``_ask_anew``).
        """
        if news_ids is None:
            news_ids = (
                self.material_news(symbol, limit=None) if trigger == "manual" else self.material_news(symbol)
            )
        if trigger == "news" and news_ids:
            self.store.await_answers(symbol, news_ids)  # so that a restart does not lose the question
            if asked := self._asking.get(symbol):
                news_ids = [news_id for news_id in news_ids if news_id not in asked["news_ids"]]
                if not news_ids:
                    return
        running = self._running.get(symbol)
        if (
            trigger == "news"
            and news_ids
            and running is not None
            and "follow_up" not in running
            and self._queue.get(symbol) is not running
        ):
            incoming = running.setdefault("incoming_news", [])
            known = {*running["news_ids"], *incoming}
            if fresh := [news_id for news_id in dict.fromkeys(news_ids) if news_id not in known]:
                incoming.extend(fresh)
                self.hub.publish("job", {"symbol": symbol, "state": "running"})
            return
        wait = self.settings["analysis"]["debounce_seconds"] if delay is None else delay
        now = time.monotonic()
        job = self._queue.get(symbol)
        if job is None:
            job = self._queue[symbol] = self._new_job(trigger, note, now + wait)
        # Requests merge under the foremost trigger; one that may not be skipped keeps the merged job alive.
        job["uncapped"] = job["uncapped"] or trigger in UNCAPPED
        # Backfill is handled by the first review itself. Do not confuse its ordinary
        # background stories with fresh, unanswered news that independently merits analysis.
        if trigger == "initial" and any(
            row["source"] not in MONITORED and symbol in self.newsworthy(row)
            for row in self.store.news_by_ids(news_ids)
        ):
            job["material_news"] = True
        if trigger == "manual":
            job["checked_split"] = self.store.split_hold(symbol)
        if TRIGGER_PRIORITY.index(trigger) < TRIGGER_PRIORITY.index(job["trigger"]):
            job["trigger"], job["note"] = trigger, note or job["note"]
        job["news_ids"] = list(dict.fromkeys([*job["news_ids"], *news_ids]))
        if "owed" not in job:
            if delay == 0:
                job["due"] = now
        elif trigger in UNCAPPED:  # asked for by the reader or their plan: it waits for no retry
            del job["owed"]
            job["due"] = now + wait
        timing.record(
            self.store.queue_timing,
            job["job_id"],
            symbol,
            job["trigger"],
            self.research.data_mode,
            timing.version(),
            job["asked_at"],
            news_ids if trigger == "news" else [],
        )
        if "owed" not in job:
            self.hub.publish("job", {"symbol": symbol, "state": "queued"})

    @staticmethod
    def _new_job(trigger: str, note: str, due: float) -> dict[str, Any]:
        return {
            "job_id": uuid4().hex,
            "queued_clock": time.monotonic(),
            "trigger": trigger,
            "news_ids": [],
            "note": note,
            "due": due,
            "uncapped": False,
            "asked_at": timing.timestamp(),
        }

    def follow_up(
        self, symbol: str, news_ids: list[int], *, note: str = "", uncapped: bool = False, delay: float = 0.0
    ) -> None:
        """Have the plan written anew for what was held against it already and calls for that.

        It waits beside the queue, so that it neither holds up, hurries nor answers what came in by
        itself. The next analysis of the stock that begins or asks for news reads it along
        (``_read_along``). Where none is in the queue, it has one of its own.
        """
        now = time.monotonic()
        job = self._follow_ups.get(symbol)
        if job is None:
            job = self._follow_ups[symbol] = self._new_job("news", "", now + delay) | {"follow_up": True}
        job["news_ids"] = list(dict.fromkeys([*job["news_ids"], *news_ids]))
        job["note"] = _lines(job["note"], note)
        job["uncapped"] = job["uncapped"] or uncapped
        if uncapped:  # the plan has moved on, or an order hangs on it: it waits for no retry
            job.pop("owed", None)
        if "owed" not in job:
            job["due"] = min(job["due"], now + delay)
        timing.record(
            self.store.queue_timing,
            job["job_id"],
            symbol,
            job["trigger"],
            self.research.data_mode,
            timing.version(),
            job["asked_at"],
            news_ids,
        )
        if state := self.job_state(symbol):
            self.hub.publish("job", {"symbol": symbol, "state": state})

    def _waiting(self) -> dict[str, dict[str, Any]]:
        """The next analysis of each stock. One beside the queue gives way to one that is in it."""
        return self._follow_ups | self._queue

    def job_state(self, symbol: str) -> str | None:
        """What is being done about a stock. An analysis that failed and waits to be tried again is
        not shown as under way: the page stays free for the reader to ask for one."""
        waiting = self._queue.get(symbol) or self._follow_ups.get(symbol)
        return (
            "running"
            if symbol in self._running
            else "queued"
            if waiting and "owed" not in waiting and not self._budget_holds({symbol: waiting})
            else "onboarding"
            if symbol in self._onboarding
            else None
        )

    def progress(self, symbol: str) -> dict[str, Any]:
        """What the analysis of a stock has said since it began, for a page that was opened halfway."""
        told = self._progress.get(symbol)
        return {"state": self.job_state(symbol), **(told.view() if told else {})}

    def begin_work(self, key: str) -> Progress:
        """Keep what a piece of model work a page waits on says, under ``key``, and pass each change on as a
        ``work`` event: a quick read, an answer in a discussion, a test of a model, ... The work itself is
        run under ``narrated(told.hear)``; ``end_work`` says when it is over."""
        told = self._work[key] = Progress(lambda change: self.hub.publish("work", {"key": key, **change}))
        return told

    def end_work(self, key: str, told: Progress) -> None:
        told.close()
        if self._work.get(key) is told:
            del self._work[key]
        self.hub.publish("work", {"key": key, "done": True})

    @contextlib.contextmanager
    def following(self, key: str) -> Iterator[Progress]:
        """Whatever runs inside this block is followed live under ``key`` (``begin_work``)."""
        told = self.begin_work(key)
        try:
            with narrated(told.hear):
                yield told
        finally:
            self.end_work(key, told)

    def work(self, key: str) -> dict[str, Any]:
        """What the work under ``key`` has said so far, for a page that began to wait halfway (or nothing)."""
        told = self._work.get(key)
        return told.view() if told else {}

    def _written_today(self) -> int:
        """How many analyses the market's day has seen so far: what its ceiling is counted against."""
        day_start = datetime.combine(market_day(), datetime.min.time(), ZoneInfo("America/New_York"))
        return self.store.advisories_since(iso(day_start))

    def _reserved_analyses(self) -> int:
        """Ordinary work admitted but still unwritten, including a promised retry. Its row
        counts on the day it is saved, so outstanding reservations carry across midnight.
        """
        return sum(
            1
            for jobs in (self._running, self._queue, self._follow_ups)
            for job in jobs.values()
            if job.get("reserved") and not job["uncapped"]
        )

    def _deep_budget_left(self) -> bool:
        committed = self._written_today() + self._reserved_analyses()
        return committed < self.settings["analysis"]["daily_deep_limit"]

    def _ready_at(self, job: dict[str, Any]) -> float:
        """When a queued analysis may be started (monotonic): at its own time and, for one that is
        owed while the model channel is taken to be at fault, not before the channel is next tried."""
        return max(job["due"], self._retry_at) if "owed" in job else job["due"]

    def model_budget(self) -> dict[str, Any]:
        start = utcnow().astimezone(MARKET_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        revision = self.store.receipt_revision
        cached = self._budget_cache
        if cached is None or cached[:2] != (start, revision):
            cached = self._budget_cache = start, revision, spending.budget_usage(self.store, start)
        usage = cached[2]
        alerts = self.settings["alerts"]
        limit = alerts["daily_model_budget_usd"]
        reached = limit > 0 and usage["cost"] is not None and usage["cost"] >= limit
        return usage | {
            "limit": limit,
            "reached": reached,
            "pause": alerts["pause_routine"],
            "until": iso(start + timedelta(days=1)),
        }

    def _budget_holds(self, waiting: dict[str, dict[str, Any]]) -> dict[str, str]:
        alerts = self.settings["alerts"]
        if not alerts["pause_routine"] or not alerts["daily_model_budget_usd"]:
            return {}
        routine = [
            s
            for s, job in waiting.items()
            if job["trigger"] in {"initial", "scheduled", "anomaly"}
            and not job.get("material_news")
            and not job.get("incoming_news")
            and not job.get("read_along")
            and s not in self._follow_ups
        ]
        if routine and (budget := self.model_budget())["reached"]:
            return dict.fromkeys(routine, budget["until"])
        return {}

    def _lined_up(self) -> list[str]:
        """The queued analyses whose time has come, in the order they are started.

        What the reader asked for goes first; among equals, whichever was tried longest ago, one
        that has not been tried at all before any that failed. A stock whose analysis keeps failing
        is out of the line while its own clock runs, and so never stands in front of the others.
        """
        now, waiting = time.monotonic(), self._waiting()
        held = self._budget_holds(waiting)
        return sorted(
            (
                symbol
                for symbol, job in waiting.items()
                if symbol not in held
                and symbol not in self._running
                and symbol not in self._asking
                and self._ready_at(job) <= now
            ),
            key=lambda symbol: (
                TRIGGER_PRIORITY.index(waiting[symbol]["trigger"]),
                waiting[symbol].get("tried_at", 0.0),
            ),
        )

    def _at_once(self) -> int:
        """How many analyses may be under way together: one while the last to finish failed."""
        return 1 if self._outage else max(1, int(self.settings["llm"]["concurrency"]))

    async def _analysis_cycle(self) -> float:
        if self.llm.ready:
            for symbol in self._unasked():
                job = self._asking[symbol] = self._queue.pop(symbol)
                self._spawn(self._ask_ahead(symbol, job)).add_done_callback(partial(self._asked, symbol, job))
            for symbol in self._lined_up()[: max(0, self._at_once() - len(self._running))]:
                place = self._queue if symbol in self._queue else self._follow_ups
                job = self._running[symbol] = place.pop(symbol)
                task = self._spawn(self._analyse(symbol, job))
                task.add_done_callback(partial(self._cancelled_before_start, symbol, job))
        return 2.0

    def _unasked(self) -> list[str]:
        """The stocks with news whose time has come, while an analysis is under way that news had no part
        in (``follow_up``)."""
        now = time.monotonic()
        return [
            symbol
            for symbol, job in self._queue.items()
            if "follow_up" in self._running.get(symbol, ())
            and symbol not in self._asking
            and job["trigger"] == "news"
            and "owed" not in job
            and job["due"] <= now
        ]

    async def _ask_ahead(self, symbol: str, job: dict[str, Any]) -> None:
        """Hold such news against the plan in force at once: what ends an order the reader confirmed does so
        as if nobody had looked for more. Where it calls for an analysis, the one under way reads it."""
        with timing.measure(self.store, job) as attempt:
            attempt.state = "skipped"
            with timing.stage("admission"):
                called_for = await self._weigh_news(symbol, job)
        if called_for and self._asking.get(symbol) is job:  # not where the stock was removed meanwhile
            self.follow_up(symbol, job["news_ids"], note=job["note"], uncapped=job["uncapped"])
            timing.record(
                self.store.close_queued_timing, job["job_id"], "merged", self._follow_ups[symbol]["job_id"]
            )

    def _asked(self, symbol: str, job: dict[str, Any], _: asyncio.Task[Any]) -> None:
        if self._asking.get(symbol) is job:
            del self._asking[symbol]

    def _cancelled_before_start(self, symbol: str, job: dict[str, Any], task: asyncio.Task[Any]) -> None:
        # A coroutine cancelled before its first instruction never reaches its finally clause.
        if task.cancelled() and self._running.get(symbol) is job:
            del self._running[symbol]
            with timing.measure(self.store, job) as attempt:
                attempt.state = "cancelled"
            self.hub.publish("job", {"symbol": symbol, "state": "done"})
            self._return_news(symbol, job)

    async def _called_for(self, symbol: str, job: dict[str, Any]) -> bool:
        """Whether a queued job goes on to a full analysis.

        Fresh news is first weighed against the plan in force (``Planner.weigh``): a story that bears
        on nothing is marked as weighed, with the reason, and goes no further; one that says how an
        awaited event turned out has already moved the plan on, and is analysed with that said. A
        failure to weigh it settles nothing, and the news is analysed as it always was. What waited
        beside the queue has been weighed already (``follow_up``). Then the day's ceiling applies.
        """
        if job["trigger"] == "news" and "follow_up" not in job and not await self._weigh_news(symbol, job):
            return False
        # What a monitor filed has its own question, so an analysis called for by other things settles none.
        rows = [
            row
            for row in self.store.news_by_ids(job["news_ids"])
            if "follow_up" in job or row["source"] not in MONITORED
        ]
        if not job["uncapped"] and not self._deep_budget_left():
            skipped = wording.say("{symbol}：已达到每日深度分析上限，本次跳过", symbol=symbol)
            self.store.log("analysis", skipped, "warning")
            if job["trigger"] == "news":
                unread = [row["id"] for row in rows if not self.store.read_for(symbol, row["id"])]
                spent = wording.say("今天的深度分析次数已用完。")
                self.plan_checks.settled(symbol, unread, "", spent, over=("checking", "rethink"))
            return False
        # Asked for on other grounds, it reads what was found meanwhile all the same.
        found = [row["id"] for row in rows]
        self.plan_checks.settled(symbol, found, "rethink", job.get("note", ""), over=("checking",))
        return True

    async def _weigh_news(self, symbol: str, job: dict[str, Any]) -> bool:
        """Filter retellings and apply the existing plan's news gate, without admitting another job. What a
        monitor filed is no part of the question: an answer to it ends no order by itself
        (``Planner.weigh``). Where the job has it, the analysis reads it. Nor is what a feed revises
        meanwhile: that is asked about anew."""
        rows = self.store.news_by_ids(job["news_ids"])
        articles = [  # one that is on file without a story is a story of its own
            row | {"cluster_id": row["cluster_id"] or row["id"]}
            for row in rows
            if row["source"] not in MONITORED
        ]
        if revised := [row for row in articles if row["status"] == "new"]:  # since the newsroom judged them
            self._ask_anew(symbol, job, revised)
            articles = [row for row in articles if row not in revised]
            if not articles:
                return job["uncapped"]
        # What other requests brought into the job is asked about as well.
        self.store.await_answers(symbol, [row["id"] for row in articles])
        leads = {row["cluster_id"]: self.store.story_lead(row["cluster_id"]) for row in articles}
        omitted, continues = await SameStory(self.store, self.settings, self.jev).check(
            symbol, list(leads.values())
        )
        if continues:
            job["continues"] = continues
        if omitted:
            dropped = {
                row["id"]: omitted[row["cluster_id"]]
                for row in articles
                if row["cluster_id"] in omitted and self.store.as_read(row)
            }
            job["news_ids"] = [news_id for news_id in job["news_ids"] if news_id not in dropped]
            articles = [row for row in articles if row["id"] not in dropped]
            for cluster_id in omitted:
                leads.pop(cluster_id, None)
            self.store.log(
                "analysis",
                wording.say(
                    "{symbol}：{n} 条报道是已处理消息的复述，不再重复研判", symbol=symbol, n=len(dropped)
                ),
            )
            self.hub.publish("news", {"count": len(dropped)})
            for news_id, reason in dropped.items():
                self.plan_checks.settled(symbol, [news_id], "none", reason)
            if not articles:
                self._checked(symbol, len(dropped), wording.say("都是已处理消息的复述"))
                return False
        if self.settings["analysis"]["weigh_news"]:
            try:
                bearing = await self.planner.weigh(
                    symbol, list(leads.values()), earlier_coverage=job.get("continues")
                )
            except Exception as error:
                log.exception("weighing the news about %s against its plan failed", symbol)
                self.store.log_error(
                    "analysis",
                    wording.say(
                        "{symbol} 新闻与计划对照失败（{kind}）", symbol=symbol, kind=type(error).__name__
                    ),
                )
                bearing = None
            leads = {cluster: lead for cluster, lead in leads.items() if self.store.as_read(lead)}
            answered = [row for row in articles if row["cluster_id"] in leads and self.store.as_read(row)]
            news_ids = [row["id"] for row in answered]
            self._ask_anew(symbol, job, [row for row in articles if row not in answered])
            if articles and not answered and not bearing:
                return job["uncapped"]
            if bearing and bearing["effect"] == "none":
                self.store.weigh_news(news_ids, bearing["reason"])
                self._checked(symbol, len(news_ids), bearing["reason"])
                self.store.log(
                    "analysis",
                    wording.say(
                        "{symbol}：新消息不改变现有计划｜{reason}", symbol=symbol, reason=bearing["reason"]
                    ),
                )
                self.hub.publish("news", {"count": len(news_ids)})
                self.plan_checks.settled(symbol, news_ids, "none", bearing["reason"])
                hours = self.settings["tuning"]["stale_news_review_hours"]
                latest = self.store.latest_advisory(symbol)
                return bool(
                    hours and latest and utcnow() - parse_iso(latest["created_at"]) >= timedelta(hours=hours)
                )
            if bearing and bearing["effect"] == "outcome":
                # The plan has moved on because of it: the analysis that follows is the plan's own business.
                job["uncapped"], job["note"] = True, it_happened(bearing)
                self.plan_checks.came_true(
                    symbol, news_ids, bearing["what"], job["note"], alone=len(leads) == 1
                )
                return True
            self.plan_checks.settled(symbol, news_ids, "rethink", bearing["reason"] if bearing else "")
        return True

    def _ask_anew(self, symbol: str, job: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        """A feed has revised these, or what stood for their story, so the answer is not about them.

        A revision comes back once the newsroom has judged it (``_consider``). Where it did so during the
        question, that was taken for news the job has. Its status is no help then: another stock that shares
        the report may have had its answer since.
        """
        gone, again = {row["id"] for row in rows}, []
        job["news_ids"] = [news_id for news_id in job["news_ids"] if news_id not in gone]
        for row in rows:
            now = self.store.news(row["id"])
            unchanged = row["status"] != "new" and self.store.as_read(row)
            if now and now["status"] != "new" and (unchanged or self.earns_analysis(now)):
                again.append(row["id"])
            self.plan_checks.asked_anew(symbol, row)
        if not again or not self.store.watch(symbol):
            return
        running = self._running.get(symbol)
        if running is None or "follow_up" in running or self._queue.get(symbol) is running:
            self.request_analysis(symbol, trigger="news", news_ids=again)
        else:
            running.setdefault("incoming_news", []).extend(again)

    async def _take_news(self, symbol: str, job: dict[str, Any]) -> tuple[list[int], str]:
        incoming = job.get("incoming_news", [])
        taken, notes = [], []
        while incoming:
            batch = incoming[:]
            covered = {row["cluster_id"] for row in self.store.news_by_ids(job["news_ids"])}
            rows = self.store.news_by_ids(batch)
            ids = [row["id"] for row in rows if row["cluster_id"] not in covered]
            told = [row["id"] for row in rows if row["cluster_id"] in covered]  # it reads this story already
            self.plan_checks.settled(symbol, told, "rethink", job["note"], over=("checking",))
            extra = {"news_ids": ids, "note": "", "uncapped": False}
            if ids and await self._weigh_news(symbol, extra):
                added = extra["news_ids"]
                taken.extend(added)
                job["news_ids"].extend(added)
                job.setdefault("absorbed_news", []).extend(added)
                if extra["note"]:
                    notes.append(extra["note"])
                    job["note"] = "\n".join(filter(None, (job["note"], extra["note"])))
                timing.record(
                    self.store.queue_timing,
                    job["job_id"],
                    symbol,
                    job["trigger"],
                    self.research.data_mode,
                    timing.version(),
                    job["asked_at"],
                    added,
                )
                self.hub.publish("job", {"symbol": symbol, "state": "running"})
            del incoming[: len(batch)]
            # One that was judged anew during the question was taken for one of these.
            revised = [row for row in rows if row["status"] == "new" or not self.store.as_read(row)]
            self._ask_anew(symbol, extra, revised)
        found, note = self._read_along(symbol, job)
        return [*taken, *found], "\n".join(filter(None, (*notes, note)))

    def _read_along(self, symbol: str, job: dict[str, Any]) -> tuple[list[int], str]:
        """What waits beside the queue is read by the analysis that is under way for this stock."""
        waiting = self._follow_ups.pop(symbol, None)
        if waiting is None:
            return [], ""
        timing.record(self.store.close_queued_timing, waiting["job_id"], "merged", job["job_id"])
        job["news_ids"] = list(dict.fromkeys([*job["news_ids"], *waiting["news_ids"]]))
        job["note"] = _lines(job["note"], waiting["note"])
        job.setdefault("read_along", []).append(waiting)
        return waiting["news_ids"], waiting["note"]

    def _requeued(self, symbol: str, job: dict[str, Any]) -> bool:
        return self._queue.get(symbol) is job or self._follow_ups.get(symbol) is job

    def _return_news(self, symbol: str, job: dict[str, Any], *, saved: bool = False) -> None:
        incoming = job.pop("incoming_news", [])
        absorbed = job.pop("absorbed_news", [])
        if saved:
            self.plan_checks.written(symbol, job["news_ids"])
        elif not self._requeued(symbol, job) and self.store.watch(symbol):
            for waiting in job.pop("read_along", ()):
                self.follow_up(
                    symbol, waiting["news_ids"], note=waiting["note"], uncapped=waiting["uncapped"]
                )
        if self._queue.get(symbol) is job:
            # An owed retry already owns the admitted news; unread arrivals still go through the gate.
            job["incoming_news"] = incoming
            if absorbed:
                job["material_news"] = True  # survives subsequent retries even after absorbed_news is drained
        elif (news := incoming + ([] if saved else absorbed)) and self.store.watch(symbol):
            self.request_analysis(symbol, trigger="news", news_ids=news)

    def _owe(self, symbol: str, job: dict[str, Any], error: str) -> None:
        """An analysis failed: it is owed, and goes back in the queue to be tried again.

        What called for it was not answered, and dropping it would bury the story it was about. So
        the job waits, taking in whatever is asked for the stock meanwhile, and is tried again by
        its own clock: further apart the more often it has failed in a row. Until an analysis
        succeeds they go one at a time (``_at_once``), and one that has not failed yet is not kept
        waiting: it is what tells one stock's own trouble from the channel's. Two stocks failing one
        after the other is the channel's: what is owed is then retried with the configured delays, whichever
        was tried longest ago first (``_ready_at``, ``_lined_up``), and the first success lets it
        all through (``_analyse``). The reader is told once a second analysis in a row has failed -
        a single failure is tried again before anybody is troubled - and again if that word was
        held back.
        """
        policy = self.settings["tuning"]
        delays = tuple(
            policy[f"retry_{stage}_minutes"] * 60 for stage in ("first", "second", "third", "later")
        )
        now, last = time.monotonic(), len(delays) - 1
        outage = self._outage = self._outage or {
            "since": iso(utcnow()),
            "failures": 0,
            "told": False,
            "stocks": set(),
            "waits": 0,
        }
        outage["error"] = error
        outage["failures"] += 1
        outage["stocks"].add(symbol)
        # Not one stock's own trouble: the channel is tried, not each of them. A wait that is running
        # stays as it is - what failed meanwhile had not failed before, and was tried as it came.
        if len(outage["stocks"]) > 1 and now >= self._retry_at:
            self._retry_at = now + delays[min(outage["waits"], last)]
            outage["waits"] += 1
        job["failures"] = job.get("failures", 0) + 1
        job |= {"error": error, "tried_at": now, "owed": True}
        job["due"] = now + delays[min(job["failures"] - 1, last)]
        if now - job.setdefault("failed_at", now) > self.settings["tuning"]["retry_owed_hours"] * 3600:
            self.store.log(
                "analysis", wording.say("{symbol}：研判失败超过一天，不再重试", symbol=symbol), "warning"
            )
            return
        if not self.store.watch(symbol):
            return
        # One beside the queue goes back there, and what came in by itself meanwhile keeps its own place.
        place = self._follow_ups if "follow_up" in job else self._queue
        asked_since = place.pop(symbol, None)
        place[symbol] = job
        job["queued_clock"] = now
        if asked_since:  # asked for while it ran: one job, under the foremost trigger
            timing.record(self.store.close_queued_timing, asked_since["job_id"], "merged", job["job_id"])
            # The waiting request may itself combine news with a plan trigger. Its displayed
            # trigger alone does not say whether it may be capped or made to wait for a retry.
            if asked_since["uncapped"]:
                job["uncapped"] = True
                job.pop("owed")
                job["due"] = asked_since["due"]
            if "follow_up" in job:
                self.follow_up(symbol, asked_since["news_ids"], note=asked_since["note"])
            else:
                self.request_analysis(
                    symbol,
                    trigger=asked_since["trigger"],
                    news_ids=asked_since["news_ids"],
                    note=asked_since["note"],
                )
        # A fresh failed attempt on a trading day may report an incident first seen on a
        # day off. Do not add another local alert at every retry over the weekend.
        if not alert_calendar.day_off(market_day(utcnow())):
            for record in (outage, job):
                if record.pop("told_locally", False):
                    record["told"] = False
        in_a_row = (
            outage["failures"] >= self.settings["tuning"]["outage_notice_failures"] and not outage["told"]
        )
        its_own = (
            job["failures"] >= self.settings["tuning"]["outage_notice_failures"]
            and not job.get("told")
            and len(outage["stocks"]) == 1
        )
        if in_a_row or its_own:
            self._spawn(self._tell_of_failures(symbol, job, outage if in_a_row else None))

    async def _tell_of_failures(
        self, symbol: str, job: dict[str, Any], outage: dict[str, Any] | None
    ) -> None:
        """Say that analyses keep failing: one stock's (``outage`` None, or it names no other stock),
        or those of several, which is the model channel's doing."""
        told = [job, *([outage] if outage else [])]
        for record in told:
            record["told"] = True  # before the first await: one alert, however many fail meanwhile
        stocks = sorted(outage["stocks"]) if outage else [symbol]
        if several := len(stocks) > 1:
            title = wording.say("研判中断：模型调用连续失败")
            what = wording.say(
                "{stocks} 的研判接连 {count} 次没有做出来，最近一次是 {symbol}",
                stocks=wording.joined(stocks),
                count=outage["failures"],  # type: ignore[index]
                symbol=symbol,
            )
            then = wording.say(
                "系统会隔一段时间试一份，恢复后把欠下的研判补上。你处理好以后，在任何一只股票上点“重新研判”，"
                "会马上再试。概览页的“研判队列”里能看到每一份在等什么。"
            )
        else:
            title = what = wording.say(
                "{symbol} 的研判连续 {count} 次没有做出来", symbol=symbol, count=job["failures"]
            )
            then = wording.say(
                "系统会隔一段时间再试这一份；别的股票的研判不等它，照常进行。你处理好以后，在这只股票上点“重新研判”，"
                "会马上再试。概览页的“研判队列”里能看到每一份在等什么。"
            )
        alert = await self.raise_alert(
            level="notice",
            title=title,
            body="\n".join(
                filter(
                    None,
                    (
                        wording.say("{what}：{error}", what=what, error=job["error"]),
                        self._hint(job["error"]),
                        then,
                    ),
                )
            ),
            symbol="" if several else symbol,
        )
        for record in told:  # held back (quiet hours): said again at the next failure
            record["told_locally"] = bool(alert.get("silent"))
            record["told"] = record["told_locally"] or "held" not in alert["deliveries"]

    @staticmethod
    def _hint(error: str) -> str:
        return next(
            (wording.say(hint) for marks, hint in OUTAGE_HINTS if any(mark in error for mark in marks)), ""
        )

    def outage(self) -> dict[str, Any] | None:
        """The model channel taken to be at fault as things stand - the analyses of two stocks have
        failed one after the other - for the page: why, since when, when it is next tried, and which
        stocks are owed an analysis."""
        if not self._outage or len(self._outage["stocks"]) < 2:
            return None
        wait = max(self._retry_at - time.monotonic(), 0.0)
        return {
            **{key: self._outage[key] for key in ("error", "since", "failures")},
            "hint": self._hint(self._outage["error"]),
            "retry_at": iso(utcnow() + timedelta(seconds=wait)),
            "owed": [symbol for symbol, job in self._waiting().items() if "owed" in job],
        }

    def queue(self) -> dict[str, Any]:
        """Every analysis asked for and not yet written, for the page: where each one stands, what
        it waits for (``waits``) and until when. Those under way first, then in the order they will
        be taken up.

        ``waits`` is one of: ``turn`` (its time has come; ``ahead`` analyses go before it, none when
        it is about to start), ``model`` (no model channel is set up), ``settling`` (news is given
        a moment for the rest of the story to arrive, so that one analysis answers it all),
        ``retry`` (it failed, and is tried again by its own clock) and ``channel`` (the model
        channel is taken to be at fault, and what is owed is tried one at a time). ``capped`` marks
        one the day's ceiling will pass over when its turn comes.
        """
        now, moment = time.monotonic(), utcnow()
        written, ceiling = self._written_today(), int(self.settings["analysis"]["daily_deep_limit"])
        reserved, waiting = self._reserved_analyses(), self._waiting()

        def shown(symbol: str, job: dict[str, Any], state: str, **more: Any) -> dict[str, Any]:
            return {
                "symbol": symbol,
                "state": state,
                "trigger": wording.say(TRIGGERS.get(job["trigger"], job["trigger"])),
                "note": job["note"],
                "asked_at": job.get("asked_at"),
                "failures": job.get("failures", 0),
                "error": job.get("error", ""),
                "hint": self._hint(job.get("error", "")),
                **more,
            }

        def queued(symbol: str, **more: Any) -> dict[str, Any]:
            job = waiting[symbol]
            capped = written + reserved >= ceiling and not job["uncapped"] and "owed" not in job
            return shown(symbol, job, "waiting", capped=capped, **more)

        rows = []
        for symbol, job in self._running.items():
            told = self._progress[symbol].view() if symbol in self._progress else {}
            again = waiting.get(symbol)  # asked for once more while this one runs
            rows.append(
                shown(
                    symbol,
                    job,
                    "running",
                    started_at=told.get("started_at"),
                    doing=(told.get("steps") or [None])[-1],
                    news_pending=bool(job.get("incoming_news")),
                    news_added=len(job.get("absorbed_news", ())),
                    again=again and wording.say(TRIGGERS.get(again["trigger"], again["trigger"])),
                )
            )
        ready, free = self._lined_up(), self._at_once() - len(self._running)
        for place, symbol in enumerate(ready):
            ahead = 0 if place < free else place + len(self._running)
            rows.append(queued(symbol, waits="turn" if self.llm.ready else "model", ahead=ahead))
        later = [symbol for symbol in waiting if symbol not in ready and symbol not in self._running]
        held = self._budget_holds(waiting)
        for symbol in sorted(later, key=lambda symbol: self._ready_at(waiting[symbol])):
            job = waiting[symbol]
            if symbol in held:
                rows.append(queued(symbol, waits="budget", until=held[symbol]))
                continue
            its_own = "owed" not in job or job["due"] > self._retry_at
            waits = "settling" if "owed" not in job else "retry" if its_own else "channel"
            until = iso(moment + timedelta(seconds=max(self._ready_at(job) - now, 0.0)))
            rows.append(queued(symbol, waits=waits, until=until))
        rows += [
            {"symbol": symbol, "state": "onboarding", "trigger": wording.say(TRIGGERS["initial"])}
            for symbol in sorted(self._onboarding)
            if symbol not in waiting and symbol not in self._running
        ]
        return {
            "rows": rows,
            "at_once": self._at_once(),
            "slowed": bool(self._outage),  # one at a time because the last analysis to finish failed
            "today": {"written": written, "ceiling": ceiling},
        }

    def waiting(self, symbol: str) -> dict[str, Any] | None:
        """Where the analysis asked for one stock stands, as ``queue`` words it; None when none is."""
        return next((row for row in self.queue()["rows"] if row["symbol"] == symbol), None)

    async def _analyse(self, symbol: str, job: dict[str, Any]) -> None:
        with timing.measure(self.store, job) as attempt:
            await self._analyse_job(symbol, job, attempt)

    async def _analyse_job(self, symbol: str, job: dict[str, Any], attempt: timing.Attempt) -> None:
        admitted = False
        saved = False
        try:
            # An owed job already passed the news gate and owns its place in the daily allowance.
            with timing.stage("admission"):
                # A paused plan must not be replaced by a queued or automated job.
                paused = self.store.split_hold(symbol)
                called_for = (not paused or job.get("checked_split") == paused) and (
                    "owed" in job or await self._called_for(symbol, job)
                )
            if not called_for:
                attempt.state = "skipped"
                self.hub.publish("job", {"symbol": symbol, "state": "done"})
                return
            # No await between the final budget check and the reservation. After a successful
            # write the persisted count takes over with no intervening await.
            admitted = True
            job["reserved"] = not job["uncapped"]
            self._read_along(symbol, job)
            self.hub.publish("job", {"symbol": symbol, "state": "running"})
            told = self._progress[symbol] = Progress(
                lambda change: self.hub.publish("progress", {"symbol": symbol, **change})
            )
            watch = self.store.watch(symbol)
            if watch is None:
                attempt.state = "skipped"
                return
            with narrated(told.hear):
                advisory = await self.analyst.analyse(
                    watch,
                    trigger=job["trigger"],
                    news_ids=job["news_ids"],
                    note=job["note"],
                    web_research=self.settings["analysis"]["web_research"],
                    availability=self.planner.availability(),
                    risk_budget_pct=float(self.settings["plan"]["risk_budget_pct"]),
                    position_max_pct=float(self.settings["plan"]["position_max_pct"]),
                    portfolio_room_pct=self._portfolio_room(symbol),
                    take_news=partial(self._take_news, symbol, job),
                )
                saved = True
        except (LLMError, SourceError) as error:
            attempt.state = timing.failed_state(error)
            detail = str(error)
            if isinstance(error, ReviewConflict):
                self.store.cache_put(self._review_pause_key(symbol), True)
                if error.draft is not None:
                    # Kept for the reader to read, and for whoever looks into why it failed. It is not
                    # an advisory: no plan, step or order is ever made from it. A saved analysis clears it.
                    self.store.cache_put(
                        self._rejected_key(symbol),
                        {
                            "at": iso(utcnow()),
                            "trigger": job["trigger"],
                            "data_mode": self.research.data_mode,
                            "issues": [{"part": part, "problem": problem} for part, problem in error.issues],
                            "draft": error.draft,
                        },
                    )
                detail = wording.say(
                    "{reason}。自动例行研判暂停一小时；有重要新闻或手动重新研判仍可立即处理。", reason=detail
                )
            self.store.log_error(
                "analysis", wording.say("{symbol} 分析失败：{error}", symbol=symbol, error=detail)
            )
            self.hub.publish("job", {"symbol": symbol, "state": "failed", "error": detail})
            if admitted and attempt.advisory_id is None and not isinstance(error, DraftRejected):
                self._owe(symbol, job, str(error))
                attempt.requeued = self._requeued(symbol, job)
                if attempt.requeued and attempt.state != "timeout":
                    attempt.state = "retry"
            return
        except Exception as error:
            attempt.state = timing.failed_state(error)
            log.exception("analysis of %s crashed", symbol)
            crashed = wording.say(
                "{symbol} 分析异常：{kind}: {error}", symbol=symbol, kind=type(error).__name__, error=error
            )
            self.store.log_error("analysis", crashed)
            self.hub.publish("job", {"symbol": symbol, "state": "failed", "error": str(error)})
            return
        except asyncio.CancelledError:
            self.hub.publish("job", {"symbol": symbol, "state": "done"})
            raise
        finally:
            self._running.pop(symbol, None)
            if told := self._progress.pop(symbol, None):
                told.close()
            self._return_news(symbol, job, saved=saved or attempt.advisory_id is not None)
        self.store.cache_drop(f"draft-review:{symbol}:")
        timing.saved(self.store, advisory["id"])
        general = bool(self._outage) and len(self._outage["stocks"]) > 1
        self._outage, self._retry_at = None, 0.0
        if general:  # the channel works again: what it kept waiting goes ahead, each on no clock but this
            for owed in (*self._queue.values(), *self._follow_ups.values()):
                if "owed" in owed:
                    owed["due"] = time.monotonic()
        self.store.log(
            "analysis",
            wording.say(
                "{symbol}：{stance}｜{headline}",
                symbol=symbol,
                stance=wording.say(STANCES[advisory["stance"]]),
                headline=advisory["headline"],
            ),
        )
        self.hub.publish(
            "advisory",
            {
                "id": advisory["id"],
                "symbol": symbol,
                "stance": advisory["stance"],
                "headline": advisory["headline"],
            },
        )
        self.hub.publish("job", {"symbol": symbol, "state": "done"})
        if self.planner.reviews:
            self.reviews.changed()
        if self.dossier.due(symbol) and not self.llm.samples:
            self._spawn(self.consolidate(symbol))  # the advisory is out; the tidying need not hold it up
        with timing.stage("alert"):
            await self._alert_for_advisory(advisory, watch)

    async def brief(self, symbol: str) -> dict[str, Any] | None:
        """A quick read of one stock against its plan, for a reader who acts in person; kept nowhere."""
        with self.following(f"brief:{symbol}"):
            return await quick_read.brief(self, symbol)

    async def team(self) -> dict[str, Any]:
        """The service as a team of roles, with the one table of what sets each to work."""
        return await roles.view(self)

    async def consolidate(self, symbol: str) -> dict[str, Any]:
        """Shorten a stock's background dossier; a failure leaves it exactly as it was."""
        try:
            with self.following(f"compaction:{symbol}"):
                before, after = await self.dossier.consolidate(symbol)
        except LLMError as error:
            failed = wording.say("{symbol} 背景档案压缩失败：{error}", symbol=symbol, error=error)
            self.store.log_error("background", failed)
            return {"ok": False, "detail": str(error)}
        if after < before:
            self.store.log(
                "background",
                wording.say(
                    "{symbol} 背景档案已压缩：{before} 条要点整理为 {after} 条",
                    symbol=symbol,
                    before=before,
                    after=after,
                ),
            )
        self.hub.publish("background", {"symbol": symbol})
        return {"ok": True, "before": before, "after": after}

    async def models(self) -> dict[str, Any]:
        """Which model does what, and the state of the opencodex proxy behind them."""
        since = utcnow() - timedelta(days=CONSULTED_DAYS)
        return {
            "channel": self.llm.status(),
            "plan": await self.llm.plan(),
            # Who may be asked and how readily, and how often the analyses on file did ask.
            "advisors": await self.llm.counsel()
            | {"when_choices": {key: wording.say(label) for key, (label, _) in CONSULT_WHEN.items()}}
            | {"record": self.store.consulted(iso(since)) | {"days": CONSULTED_DAYS}},
            "opencodex": await self.llm.proxy_status(),
            "efforts": EFFORTS,
            "modes": wording.labels(MODES),
            "harnesses": wording.labels(HARNESSES),
            "jev": self.decision_models(),
        }

    def decision_models(self) -> dict[str, Any]:
        """The decision model in force, every provider the reader may choose, each use with a week's tally."""
        since = iso(utcnow() - timedelta(days=JEV_DAYS))
        jev = self.jev
        stats = {row["use"]: row for row in self.store.jev_stats(since, jev.model_id)}
        empty = dict.fromkeys(("total", *OUTCOMES), 0) | {"median_ms": None, "latest": None}

        def recommended(use: str, model: str) -> str:
            if use in ("plan_basis", "intraday"):
                return "off"
            if use == "event_source" and model != decision_cutoffs.JEV:
                return "shadow"  # it can end in an order: another model reads beside it first, for the record
            return "on" if decision_cutoffs.calibrated(use, model) else "shadow"

        providers = []
        for provider in DECISION_PROVIDERS.values():
            models = []
            for model in provider.models:
                named = model_id(provider.key, model)
                models.append(
                    {
                        "model": model,
                        "id": named,
                        "price": provider.prices.get(model),
                        "calibrated": [use for use in decision_cutoffs.GATED if jev.calibrated(use, named)],
                        "recommended": {use: recommended(use, named) for use in USES},
                    }
                )
            providers.append(
                {
                    "key": provider.key,
                    "label": provider.label,
                    "has_key": jev.has_key(provider.key),
                    "key_field": KEY_FIELDS[provider.key],
                    "env": provider.env,
                    "key_url": provider.key_url,
                    "docs": provider.docs,
                    "models": models,
                }
            )
        return {
            "enabled": jev.enabled,
            "switched_on": self.settings["jev"]["enabled"] is True,
            # Signed primary-document watches another model would end (``apply_settings``), said beforehand.
            "watches": self.store.decision_watch_count()
            if self.settings["trading"]["source_judge"] == "jev"
            else 0,
            # What each model did on this dashboard's own news when compared (``decision_benchmark.json``).
            "benchmark": DECISION_BENCHMARK,
            "provider": jev.provider,
            "model": jev.model,
            "model_id": jev.model_id,
            "providers": providers,
            "gated": list(decision_cutoffs.GATED),
            "uses": [
                {
                    "use": use,
                    "label": wording.say(JEV_LABELS[use]),
                    "mode": jev.mode(use),
                    "chosen": jev.chosen(use),
                    "calibrated": jev.calibrated(use),
                    "recommended": recommended(use, jev.model_id),
                }
                | {
                    key: wording.say(value) if key in ("name", "does") else value
                    for key, value in JEV_USES[use].items()
                }
                | stats.get(use, empty)
                for use in USES
            ],
            "days": JEV_DAYS,
        }

    # --- news loop --------------------------------------------------------------------

    def _consider(self, row: dict[str, Any]) -> None:
        """Queue an analysis when a judged article is fresh, material and not yet covered. What only a
        monitor came upon is held against the plan by itself (``event_checks.py``)."""
        if row["source"] not in MONITORED:
            for symbol in self.newsworthy(row):
                self.request_analysis(symbol, trigger="news", news_ids=[row["id"]])
        if row["status"] != "new":
            self.plan_checks.judged(row)

    def earns_analysis(self, row: dict[str, Any]) -> bool:
        """Whether a judged article is fresh and material enough for a full analysis."""
        rules = self.settings["analysis"]
        return (
            row["status"] != "noise"
            and (row["importance"] or 0) >= rules["deep_threshold"]
            and row["published_at"] >= iso(utcnow() - timedelta(hours=rules["fresh_hours"]))
            and credibility.REHASH_FLAG not in (row.get("flags") or [])
        )

    def newsworthy(self, row: dict[str, Any]) -> list[str]:
        """The watched stocks a judged article of a feed is analysed for. A story already analysed for a
        stock, or already weighed against its plan, is not news to it a second time. What it came to for one
        stock says nothing of the others."""
        if row["status"] not in ("triaged", "weighed", "analyzed") or not self.earns_analysis(row):
            return []
        story = row["cluster_id"] or row["id"]
        known = self.store.answered_for(story) | self.store.restated_story_symbols(story)
        return [symbol for symbol in row["symbols"] if symbol not in known and self.store.watch(symbol)]

    def _tagged(self, article: dict[str, Any], symbols: list[str]) -> None:
        """An article on file turns out to be about these stocks as well: it is news to them alone. The first
        analysis of a stock that was just added reads what there is by itself."""
        added = [symbol for symbol in symbols if symbol not in self._onboarding]
        if not added:
            return
        if self.planner.reviews:
            self.reviews.arrived([article | {"symbols": added}])
        self._consider(self.store.news_of(article["uid"]) | {"symbols": added})

    def _wake_triage(self) -> None:
        self._triage_due = 0.0
        self._wakes["triage"].set()

    def _triage_status(self) -> dict:
        state = self.store.cache_get("triage:health") or {}
        backlog = self.store.triage_backlog()
        retry = self.newsroom.next_triage(float("inf"))
        return (
            state
            | backlog
            | {
                "retry_at": iso(utcnow() + timedelta(seconds=retry))
                if backlog["failed"] and retry < float("inf")
                else None,
            }
        )

    def _triage_round(self, outcome: TriageRound | None = None) -> float:
        """Commit one transition per whole round. An idle wake can announce, never prove recovery."""
        state = self.store.cache_get("triage:health") or {}
        if outcome is None and (state.get("told") or not state.get("failures")):
            return float("inf")
        now = utcnow()
        notice, resumed = None, False
        check = float("inf")
        with self.store.transaction():
            backlog = self.store.triage_backlog()
            if not backlog["failed"]:
                state["failures"] = 0
            if outcome:
                failures = sum(
                    self.store.mark_triage_failure(retry.versions, retry.symbols, iso(now))
                    for retry in outcome.failures
                )
                if failures:
                    state["error"] = outcome.error
                    backlog = self.store.triage_backlog()
                if outcome.progress:
                    state.update(progress=outcome.progress, failures=0)
                    if state.get("told") and not backlog["failed"]:
                        state["told"], resumed = False, True
                        state.pop("told_locally", None)
                elif failures and not outcome.incomplete and failures == len(outcome.failures):
                    if not alert_calendar.day_off(market_day(now)) and state.pop("told_locally", False):
                        state["told"] = False
                    state["failures"] = state.get("failures", 0) + 1
                elif outcome.incomplete:
                    state["failures"] = 0
            if not state.get("told") and state.get("failures", 0) >= 2 and backlog["waiting_since"]:
                left = 60 - (now - parse_iso(backlog["waiting_since"])).total_seconds()
                if left > 0:
                    check = left
                else:
                    state["told"] = True
                    if alert_calendar.day_off(market_day(now)):
                        state["told_locally"] = True
                    notice = {
                        "title": wording.say("标准新闻初筛连续失败"),
                        "body": wording.say(
                            "有 {count} 件新闻初筛失败，最早已等满一分钟。将自动重试，请检查模型通道。",
                            count=backlog["failed"],
                        ),
                    }
            if notice:
                alert_id = self.store.add_alert(notice | {"created_at": iso(now), "level": "notice"})
            if outcome or notice or not backlog["failed"]:
                self.store.cache_put("triage:health", state)
        if resumed:  # for the record only: it asks nothing of the reader
            waiting = backlog["stories"]
            self.store.log(
                "triage", wording.say("标准新闻初筛已恢复，还有 {count} 件新闻待初筛", count=waiting)
            )
        if notice:
            self._spawn(
                self._deliver_alert(alert_id=alert_id, level="notice", symbol="", advisory_id=None, **notice)
            )
        if outcome and (outcome.error or outcome.incomplete):
            self.hub.publish("news", {"count": 0, "triage_gaps": outcome.incomplete})
        return check

    async def _triage_cycle(self) -> float:
        def finished(batch: list[dict[str, Any]]) -> None:
            for row in batch:
                self._consider(row)
            self.hub.publish("news", {"count": len(batch)})

        tuning = self.settings["tuning"]
        wait = min(self._triage_due - time.monotonic(), tuning["triage_wait_seconds"])
        if wait > 0:
            delay = self.newsroom.next_triage(wait)
            if delay > 0:
                return min(delay, self._triage_round())
        self._triage_due = 0.0
        for _ in range(tuning["triage_rounds"]):
            if not await self.newsroom.triage(on_judged=finished):
                break
        else:
            if self.newsroom.ready_backlog():
                await asyncio.sleep(0)
                return 0.0
        return min(self.newsroom.next_triage(tuning["triage_idle_seconds"]), self._triage_round())

    def _news_arrived(self, stored: list[dict[str, Any]]) -> None:
        if stored:
            self.discovery.arrived(stored)
            self._wakes["event_bundle"].set()
            if self.planner.reviews:
                self.reviews.arrived(stored)
            for article in stored:
                self._consider(article)
            self.hub.publish("news", {"count": len(stored)})
            fresh = sum(article["status"] == "new" for article in stored)
            if fresh or self._triage_due:
                tuning = self.settings["tuning"]
                wait = tuning["triage_wait_seconds"]
                if wait and not any(
                    row["source"] in ("sec", "rtpr") or fact_history.protected(row) for row in stored
                ):
                    backlog = self.store.triage_backlog()
                    if backlog["stories"] < tuning["triage_batch"] and (
                        self._triage_due or backlog["articles"] == fresh
                    ):
                        # Further arrivals may fill the batch but never move its first deadline.
                        self._triage_due = self._triage_due or time.monotonic() + wait
                        self._wakes["triage"].set()
                        return
                self._wake_triage()

    async def _poll_news_source(self, name: str) -> float:
        settings = self.settings["sources"]
        interval = settings[f"{name}_poll_seconds"]
        provider = FEED_POLLS.get(name)  # a market source's news, polled while it is connected
        feed = self.newsroom.feed(provider) if provider else None
        enabled = feed is not None if provider else settings[name]
        if not enabled:
            self._news_poll_started.pop(name, None)
            return interval
        started = time.monotonic()
        if name in self._news_poll_started:
            remaining = self._news_poll_started[name] + interval - started
            if remaining > 0:  # an unrelated dashboard wake-up can arrive before the next poll
                return remaining
        watchlist = self.store.watchlist()
        if not watchlist:
            self._news_poll_started.pop(name, None)
            return interval
        self._news_poll_started[name] = started

        def receive(page: list[dict[str, Any]]) -> list[dict[str, Any]]:
            stored = self.newsroom.ingest_watched(page)
            self._news_arrived(stored)
            return stored

        if feed is not None:
            stored = await self.newsroom.poll_feed(feed, [watch["symbol"] for watch in watchlist], receive)
        else:
            stored = await self.newsroom.poll_public(name, watchlist, ingest=receive)
        if stored is not None:
            error_key = provider or {"sec_filings": "sec"}.get(name, name)
            if error_key not in self.newsroom.source_errors:
                self._last_poll[name] = self._last_poll["news"] = time.time()
                log.info(
                    "%s poll completed for %d symbols, %d new articles in %.2fs",
                    name.replace("_", " "),
                    len(watchlist),
                    len(stored),
                    time.monotonic() - started,
                )
        return max(0.0, started + interval - time.monotonic())

    async def _news_stream(self) -> None:
        """Changing one news credential must leave all other connections alone."""
        async with asyncio.TaskGroup() as tasks:
            for job in NEWS_PUSH:
                tasks.create_task(self._selected_stream(job, self._read_news))
            for job in SHARED_PUSH:
                tasks.create_task(self._selected_stream(job, self._read_shared))

    async def _read_shared(self, channels: Any) -> None:
        """A chart subscription grants no right to consume a news message and vice versa."""
        source = channels.source

        def watched() -> list[str]:
            return [watch["symbol"] for watch in self.store.watchlist()]

        stream = source.chart_wire.batches(
            self._followed if channels.chart else lambda: (), news=watched if channels.news else None
        )
        async with contextlib.aclosing(stream):
            async for batch in stream:
                if channels is not self.connections.shared.get(source.name):
                    return
                if isinstance(batch, list):
                    if channels.news and self.newsroom.feed(source.name) is source:
                        self._news_arrived(self.newsroom.ingest_watched(batch))
                        self._last_poll["news"] = time.time()
                elif channels.chart and source is self.connections.chart_stream:
                    self._draw(batch, provisional=True)

    async def _read_news(self, feed: Any) -> None:
        history: asyncio.Task[None] | None = None
        since = utcnow() - POLL_LOOKBACK

        def following() -> list[str]:
            return [watch["symbol"] for watch in self.store.watchlist()]

        async def catch_up(symbols: list[str]) -> None:
            nonlocal since
            started = utcnow()
            try:
                articles = await self.newsroom.recent_feed_articles(
                    feed, symbols, max(since, started - POLL_LOOKBACK)
                )
                if (
                    articles is None
                    or history is not asyncio.current_task()
                    or self.newsroom.feed(feed.name) is not feed
                ):
                    return
                stored = self.newsroom.ingest_watched(articles)
                since = started  # keep the previous overlap if the read failed
                self._news_arrived(stored)
                log.info("%s news recovered %d new articles after subscription", feed.name, len(stored))
            except Exception as error:
                if self.newsroom.feed(feed.name) is feed:
                    self.store.log_error(
                        f"{feed.name}_news",
                        wording.say("补查历史新闻失败（{kind}）", kind=type(error).__name__),
                    )

        async with asyncio.TaskGroup() as tasks:

            def subscribed(symbols: list[str]) -> None:
                nonlocal history
                if history is not None:
                    history.cancel()
                history = tasks.create_task(catch_up(symbols))

            try:
                async with contextlib.aclosing(
                    feed.news_events(following, on_subscribed=subscribed)
                ) as stream:
                    async for articles in stream:
                        if self.newsroom.feed(feed.name) is not feed:
                            return
                        stored = self.newsroom.ingest_watched(articles)
                        self._last_poll["news"] = time.time()
                        self._news_arrived(stored)
                        log.info(
                            "%s news received %d articles, %d new", feed.name, len(articles), len(stored)
                        )
            finally:
                if history is not None:
                    history.cancel()
                    history = None

    # --- market loop ------------------------------------------------------------------

    async def _market_cycle(self) -> float:
        symbols = [watch["symbol"] for watch in self.store.watchlist()]
        interval = (
            float(self.settings["sources"]["quote_poll_seconds"]) if is_market_open() else IDLE_QUOTE_SECONDS
        )
        await self.research.refresh_portfolio()  # positions are worth showing before anything is watched
        account = self.research.account or {}
        identity = (self.research.broker, account.get("id"), account.get("paper"))
        if account.get("id") and identity != self._receipt_account:
            self._receipt_account = identity
            self._spawn(self.planner.follow())
        if self.research.market is None or not symbols:
            self.hub.publish("quotes", {"at": time.time()})  # an account may be connected before any prices
            return interval
        await self.research.refresh_splits(symbols)
        await self.research.refresh_quotes(symbols)
        self._last_poll["market"] = time.time()
        self.hub.publish("quotes", {"at": self._last_poll["market"]})
        await self.planner.watch(symbols)  # fresh prices may have met a step of somebody's plan
        self._replay_watch(symbols)
        split = self.research.history is not self.research.market or (
            self.research.options_provider is not None
            and self.research.options_provider is not self.research.market
        )
        if split:
            # A second vendor may serialize an entire watchlist behind its own
            # rate limit. Never put it in the path of the next primary refresh.
            if self._reviewing_market is None or self._reviewing_market.done():
                self._reviewing_market = self._spawn(self._market_reviews(symbols))
        else:
            await self._market_reviews(symbols)
        return interval

    async def _market_reviews(self, symbols: list[str]) -> None:
        evidence = self.research.evidence_sources
        await self.research.warm(symbols)
        if evidence != self.research.evidence_sources:
            return
        # Routine reviews are paced; a new market source is a new picture of every stock at once.
        refreshed, reviews_left = (
            0,
            len(symbols) if self._resurvey else self.settings["tuning"]["review_per_cycle"],
        )
        self._resurvey = False
        for watch in self.store.watchlist():
            symbol = watch["symbol"]
            market = await self.research.market_view(symbol)
            if market is None:
                continue
            self.discovery.market(symbol, market)
            if is_market_open():
                self._check_anomaly(symbol, market)
            if refreshed < self.settings["tuning"]["option_per_cycle"] and self.research.options_stale(
                symbol
            ):
                refreshed += 1
                await self.research.options_view(
                    symbol, market["price"], annual_volatility(market, prefer="hv20_pct"), fresh=True
                )
            if reviews_left and self._review_due(symbol):
                reviews_left -= 1
                latest = self.store.latest_advisory(symbol)
                self.request_analysis(symbol, trigger="scheduled" if latest else "initial", delay=0)
        self._keep_beside()

    def _keep_beside(self) -> None:
        """What the watchlist is compared with - the peers named, the sector funds, the market's - is
        kept fetched off to one side, one run at a time and after the round's own work. It is there to
        be read: no price a plan waits on, and no stop, waits for a peer's bars to come (a source that
        answers one ticker at a time may take a while over a dozen of them)."""
        if self._beside is None or self._beside.done():
            self._beside = self._spawn(self.research.warm_beside(self.store.watchlist()))

    async def _early_cycle(self) -> float:
        """Before the open and after the close: the stocks with a line an order was confirmed for in
        those hours too are read again from the market source, and those lines judged - where the
        trade and the book agree (``Planner._price_steps``). A thin stock may trade once in minutes,
        and a push that hears one trade never settles a line by itself."""
        symbols = self.planner.early_symbols() if is_extended_hours() and self.research.market else []
        if symbols:
            await self.research.refresh_splits([w["symbol"] for w in self.store.watchlist()])
            await self.research.refresh_quotes(symbols)
            await self.planner.watch(symbols)
        else:
            await self._night_round()
        return EARLY_SECONDS

    def _replay_watch(self, symbols: Iterable[str]) -> None:
        market, at = self.research.market, utcnow()
        for symbol in symbols:
            if quote := self.research.quote(symbol):
                try:
                    self.replays.watch(market, symbol, quote, at, self._replay_alert)
                except Exception:
                    log.exception("observing a research opportunity failed for %s", symbol)

    async def _replay_cycle(self) -> float:
        market = self.research.market
        option_source = self.research.options_provider
        read_clock = getattr(self.research.broker, "clock", None) or getattr(market, "clock", None)
        await self.replays.sample(
            market,
            utcnow(),
            self._replay_alert,
            lambda: self.research.market is market and self.research.options_provider is option_source,
            option_source,
            read_clock,
        )
        return 15.0

    def _replay_alert(self, alert: dict[str, Any]) -> None:
        if alert.get("symbol"):
            self.position_reviews.prepare_context(alert["symbol"])
        self.hub.publish("alert", alert | {"silent": alert_calendar.day_off(market_day(utcnow()))})

    async def _night_round(self, symbols: list[str] | None = None) -> None:
        """In the night session, where the reader has orders confirmed in advance sent there too:
        the night's own trade and book of the stocks with such a line are read (they are kept
        apart from the quotes of the day) and those lines judged by them
        (``Planner.watch_night``). ``symbols``: those and no others. Whether a night session is
        on is the calendar's to say and the broker's clock's (``Planner.night_on``)."""
        if self.research.market is None or await self.planner.night_on() is None:
            return
        symbols = self.planner.early_symbols() if symbols is None else symbols
        if symbols:
            unread = self.research.night_problem
            await self.research.refresh_splits([w["symbol"] for w in self.store.watchlist()])
            await self.research.refresh_night(symbols)
            if (problem := self.research.night_problem) and problem != unread:
                # Said once for each reason: without the night's readings nothing is judged at night.
                self.store.log(
                    "market",
                    wording.say("读不到夜盘的行情，夜盘里判断不了价位：{reason}", reason=problem),
                    "warning",
                )
            await self.planner.watch_night(symbols)

    def confirmed_in_advance(self, symbol: str) -> None:
        """An order was just confirmed in advance for a line of this stock's plan. Where the price
        already stands beyond the line, this is its moment: the line is judged now against a fresh
        reading, as after any refresh, and not left for the next one."""

        async def look() -> None:
            try:
                await self.research.refresh_quotes([symbol])
                await self.planner.watch([symbol])
                await self._night_round([symbol])
            except Exception as error:  # the next refresh judges it all the same
                log.exception("judging %s after an order was confirmed in advance failed", symbol)
                failed = wording.say(
                    "{symbol} 预授权后的检查失败（{kind}）", symbol=symbol, kind=type(error).__name__
                )
                self.store.log_error("market", failed)

        self._spawn(look())

    async def _plan_cycle(self) -> float:
        """The clock's share of the plans: key dates falling due, and the reader's sessions coming up."""
        await self.planner.tick()
        if self._session_open != (now_open := is_market_open()):  # the bell: every open page shows it
            self._session_open = now_open
            self.hub.publish("quotes", {"at": time.time()})
        return PLAN_TICK_SECONDS

    # --- prices as they trade -----------------------------------------------------------

    def _followed(self) -> list[str]:
        """Whose trades to ask the stream for: what is held, what is watched, and the benchmark."""
        watched = [watch["symbol"] for watch in self.store.watchlist()]
        return list(dict.fromkeys([*self.research.holdings, *watched, BENCHMARK]))

    def _listeners(self) -> dict[str, Any]:
        """Share a trade socket across roles. A chart-only source has no path into the planner."""
        market, chart = self.research.market, self.connections.chart_stream
        priced = market if hasattr(market, "ticks") else None
        # If the reader only wants Alpaca for the chart, its trade socket is still opened
        # exactly once, even when they later switch the pricing role to that connection.
        if priced is None and hasattr(chart, "ticks"):
            priced = chart
        broker = self.research.broker
        return {
            "price": priced,
            "chart": chart
            if chart is not priced and getattr(chart, "name", "") not in self.connections.shared
            else None,
            "rtpr": self._rtpr,
            "broker": broker if self.connections.order_enabled and hasattr(broker, "order_events") else None,
            **{job: self.newsroom.feed(name) for job, name in NEWS_PUSH.items()},
            **{job: self.connections.shared.get(name) for job, name in SHARED_PUSH.items()},
        }

    async def _selected_stream(self, role: str, read: Callable) -> None:
        """Retire a silent connection (including any auth or retry wait) before taking another."""
        changed = self._stream_changes[role]
        while True:
            changed.clear()
            source = self._listeners()[role]
            if source is None:
                await changed.wait()
                continue
            reader = asyncio.create_task(read(source))
            switched = asyncio.create_task(changed.wait())
            try:
                await asyncio.wait((reader, switched), return_when=asyncio.FIRST_COMPLETED)
                if reader.done():
                    reader.result()
            except Exception as error:
                # Socket exceptions can contain URLs, API keys and remote close reasons.
                self.store.log_error(
                    role, wording.say("处理实时推送失败（{kind}）", kind=type(error).__name__)
                )
            finally:
                reader.cancel()
                switched.cancel()
                await asyncio.gather(reader, switched, return_exceptions=True)
            if not changed.is_set():
                if (role == "rtpr" and source.state in ("refused", "busy")) or (
                    role == "broker" and getattr(source, "order_stream_state", "") == "refused"
                ):
                    await changed.wait()
                else:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            changed.wait(), 60 if role in ("rtpr", "broker") else STREAM_IDLE_SECONDS
                        )

    async def _read_wire(self, source: Any) -> None:
        def watched() -> set[str]:
            return {watch["symbol"] for watch in self.store.watchlist()}

        async with contextlib.aclosing(source.alerts(watched)) as stream:
            async for _ in stream:
                if source is not self._rtpr:
                    return
                self.hub.publish("rtpr", {})
                if self.newsroom.feed("rtpr") is source:
                    self._news_arrived(self.newsroom.ingest_watched(source.pushed(watched())))
                    self._wakes["event_source"].set()
                    self._last_poll["news"] = time.time()

    def _chart_status(self) -> dict[str, Any] | None:
        source = self.connections.chart_stream
        if source is None:
            return None
        status = getattr(source, "streaming", None) or source.chart_wire.status
        if status["state"] == "live" and not status.get("last"):
            status = status | {"state": "subscribed" if status.get("symbols") else "connected"}
        return {"provider": source.name, "label": source.label, **status}

    def _draw(self, pushed: Any, *, provisional: bool = False) -> None:
        try:
            if redraw := self.live.take(pushed, provisional=provisional):
                self.hub.publish("bars", redraw)
        except Exception as error:
            self.store.log_error(
                "market", wording.say("用实时成交画 K 线失败（{kind}）", kind=type(error).__name__)
            )

    async def _read_chart(self, source: Any) -> None:
        async with contextlib.aclosing(source.chart_wire.batches(self._followed)) as stream:
            async for pushed in stream:
                if source is not self.connections.chart_stream:
                    return
                self._draw(pushed, provisional=True)

    async def _price_stream(self) -> None:
        """Take the prices the market source pushes: every page showing a price moves with them,
        and nothing is asked of the provider per price. A price that has stayed beyond a line of
        somebody's plan has that line judged now, as after a refresh, and not at the next one."""

        async def read(source: Any) -> None:
            async with contextlib.aclosing(source.ticks(self._followed)) as stream:
                async for pushed in stream:
                    if source is not self._listeners()["price"]:
                        return
                    if source is self.connections.chart_stream or (
                        not self.settings["sources"]["chart_stream"] and source is self.research.intraday
                    ):
                        self._draw(pushed, provisional=self._chart_policy("1m")["provisional"])
                    if source is self.research.market:
                        await heard(pushed)

        async def heard(pushed: dict[str, tuple[float, str]]) -> None:
            prices = dict(pushed)
            if not prices:
                return
            if moved := self.research.tick(prices):
                quotes = {symbol: [quote["price"], quote["change_pct"]] for symbol, quote in moved.items()}
                self.hub.publish(
                    "tick",
                    {"prices": quotes, "as_of": {s: q["as_of"] for s, q in moved.items()}},
                )
            try:
                crossed = self.planner.pushed(prices)
            except Exception as error:  # whatever a plan holds, the stream keeps its connection
                log.exception("weighing pushed prices against the plans failed")
                self.store.log_error(
                    "market", wording.say("用实时行情检查计划失败（{kind}）", kind=type(error).__name__)
                )
                return
            # Judged apart from the stream, and each stock apart from the others: an order or an alert
            # on its way may take seconds, and holds up neither the prices nor another stock's stop.
            for symbol, lines in crossed.items():
                self._spawn(self._lines_crossed(symbol, lines, self.research.pricing_session))
            self._replay_watch(prices)
            self.discovery.prices(prices)

        await self._selected_stream("price", read)

    async def _lines_crossed(self, symbol: str, lines: set[tuple[int, str]], session: object) -> None:
        """Have the lines of one stock that pushed prices stayed beyond judged; a failure is logged,
        never fatal, and leaves them to the next refresh."""
        if session is not self.research.pricing_session:
            return
        try:
            await self.planner.watch([symbol], {symbol: lines})
        except Exception as error:
            log.exception("judging the lines of %s after pushed prices failed", symbol)
            failed = wording.say(
                "{symbol} 实时行情触及计划价位后的检查失败（{kind}）",
                symbol=symbol,
                kind=type(error).__name__,
            )
            self.store.log_error("market", failed)

    async def _order_stream(self) -> None:
        """Hear what happens to the account's orders, and fetch its new picture the moment it does:
        a fill or a cancellation shows on every open page at once, not at the next refresh."""

        async def heard(provider: Any, event: dict[str, Any]) -> None:
            await self.research.refresh_portfolio()
            if provider is not self._listeners()["broker"]:
                return
            order = event.get("order") or {}
            symbol = order.get("symbol")
            if symbol:
                self.position_reviews.follow(symbol)
            if order.get("client_order_id"):  # one sent in the reader's absence may just have ended
                await self.planner.follow(order["client_order_id"])
                if provider is not self._listeners()["broker"]:
                    return
            if self.planner.reviews and event.get("event") in {"fill", "partial_fill"}:
                if symbol:
                    self.reviews.facts.wake(symbol)
                # A local observation, after reconciliation. It cannot delay or decide an order.
                try:
                    self.reviews.reader.remember_entry(event)
                except Exception as error:
                    self.store.log_error(
                        "plan",
                        wording.say("记录首次成交时的基金持仓失败（{kind}）", kind=type(error).__name__),
                    )
            self.hub.publish("orders", {"symbol": symbol, "event": event.get("event")})
            self.hub.publish("quotes", {"at": time.time()})  # what is held, and what it is worth, changed

        async def read(provider: Any) -> None:
            async with contextlib.aclosing(provider.order_events()) as stream:
                async for event in stream:
                    if provider is not self._listeners()["broker"]:
                        return
                    if event:
                        await heard(provider, event)

        await self._selected_stream("broker", read)

    # --- talking it over ----------------------------------------------------------------

    def discuss(
        self, symbol: str, kind: str, text: str, quote: str = "", thread: int = 0, how: str = "queue"
    ) -> dict[str, Any]:
        """Take down what the reader said and set the analyst to answering; returns that conversation
        so far. ``thread`` 0 opens a new one, which begins with nothing of the others; ``how`` is
        "queue" or "steer" (``Discussion.open``)."""
        watch = self.store.watch(symbol)
        if watch is None:
            raise ValueError(wording.say("{symbol} 不在自选中", symbol=symbol))
        answer_id, stopped = self.discussion.open(symbol, kind, text, quote, thread, how)
        for stopped_id in stopped:
            if task := self._discussing.get(stopped_id):
                self._discussion_steered.add(stopped_id)
                task.cancel()
        answer = self.store.discussion_message(answer_id)
        if answer["status"] == "pending":  # type: ignore[index]
            self._discussing[answer_id] = self._spawn(self._answer(watch, answer_id))
        return self.discussion.view(symbol, answer["thread"])  # type: ignore[index]

    async def _answer(self, watch: dict[str, Any], answer_id: int) -> None:
        """Fill in a pending answer, then start the next one waiting its turn in that conversation.
        Stopped by a steer, it ends quietly: the steer has already said so on file."""
        thread = self.store.discussion_message(answer_id)["thread"]  # type: ignore[index]
        try:
            with self.following(f"discussion:{answer_id}"):
                await self.discussion.answer(watch, answer_id)
        except asyncio.CancelledError:
            if answer_id not in self._discussion_steered:
                raise  # the service is stopping: what was pending is put right at the next start
        except Exception as error:  # the reader is looking at a spinner: it has to end either way
            if not isinstance(error, LLMError):
                log.exception("answering the reader about %s crashed", watch["symbol"])
            if (row := self.store.discussion_message(answer_id)) and row["status"] == "pending":
                failed = wording.say("这次没能回答：{error}", error=error)
                self.store.settle_discussion(answer_id, status="failed", text=failed)
            self.store.log_error(
                "discussion",
                wording.say(
                    "{symbol} 个股讨论答复失败（{kind}）", symbol=watch["symbol"], kind=type(error).__name__
                ),
            )
        finally:
            self._discussion_steered.discard(answer_id)
            self._discussing.pop(answer_id, None)
        self.hub.publish("discussion", {"symbol": watch["symbol"]})
        rows = self.store.discussion(watch["symbol"], thread)
        if any(row["status"] == "pending" for row in rows):
            return
        if waiting := next((row for row in rows if row["status"] == "queued"), None):
            self.store.settle_discussion(waiting["id"], status="pending", text="")
            self._discussing[waiting["id"]] = self._spawn(self._answer(watch, waiting["id"]))
            self.hub.publish("discussion", {"symbol": watch["symbol"]})

    def converse(
        self,
        text: str,
        thread: int = 0,
        pins: Sequence[dict[str, Any]] = (),
        how: str = "queue",
        study: Any = None,
    ) -> dict[str, Any]:
        """Take down what the reader said to the assistant and set it to answering; returns that
        conversation so far. ``thread`` 0 opens a new one; ``pins`` are the conversations the reader
        pinned to what they said; ``how`` is "queue" or "steer" (``Assistant.ask``)."""
        answer_id = self.assistant.ask(text, thread, pins, how, study)
        answer = self.store.assistant_message(answer_id)
        if answer["status"] == "pending":  # type: ignore[index]
            self.assistant.start(answer_id)
        return self.assistant.view(answer["thread"])  # type: ignore[index]

    def reanalyse_after(self, symbol: str, answer_id: int) -> None:
        """The reader wants the advice redone in the light of a discussion: note their view, and redo it."""
        note, said = self.discussion.grounds(symbol, answer_id)
        self.store.add_background_notes(
            symbol, [{"kind": "user", "text": note, "date": market_day().isoformat()}]
        )
        self.hub.publish("background", {"symbol": symbol})
        self.request_analysis(symbol, trigger="discussion", note=said, delay=0)

    def _review_pause_key(self, symbol: str) -> str:
        return f"draft-review:{symbol}:{self.research.data_mode}:{timing.version()}"

    @staticmethod
    def _rejected_key(symbol: str) -> str:
        return f"draft-review:{symbol}:rejected"

    def _checked(self, symbol: str, stories: int, reason: str) -> None:
        """Fresh news was looked at against the plan in force and changed nothing: when, and why."""
        self.store.cache_put(
            f"plan-check:{symbol}", {"at": iso(utcnow()), "stories": stories, "reason": reason}
        )

    def last_check(self, symbol: str) -> dict[str, Any] | None:
        """The last time fresh news was found to change nothing, where that is after the latest advisory:
        the plan shown has been looked at since it was written."""
        checked = self.store.cache_get(f"plan-check:{symbol}")
        latest = self.store.latest_advisory(symbol)
        if not isinstance(checked, dict) or latest is None or checked.get("at", "") < latest["created_at"]:
            return None
        return checked

    def rejected_draft(self, symbol: str) -> dict[str, Any] | None:
        """The last draft that did not pass the review before publication, and what was still found in
        it, where no analysis has been saved since: for reading only."""
        kept = self.store.cache_get(self._rejected_key(symbol))
        if not isinstance(kept, dict) or kept.get("data_mode") != self.research.data_mode:
            return None
        draft = kept.get("draft") or {}
        plan = draft.get("plan") or {}
        return {
            "at": kept.get("at"),
            "trigger": kept.get("trigger"),
            "issues": kept.get("issues") or [],
            "headline": draft.get("headline"),
            "stance": draft.get("stance"),
            "summary": draft.get("summary"),
            "action": {k: (draft.get("action") or {}).get(k) for k in ("holders", "non_holders")},
            "exit_condition": (draft.get("if_wrong") or {}).get("exit_condition"),
            "plan_summary": plan.get("summary"),
            "events": [
                {
                    "id": event.get("id"),
                    "what": event.get("what"),
                    "question": event.get("question"),
                    "outcomes": [
                        {k: outcome.get(k) for k in ("key", "label", "then")}
                        for outcome in event.get("outcomes") or []
                    ],
                }
                for event in plan.get("events") or []
            ],
        }

    def _review_due(self, symbol: str) -> bool:
        """No advisory yet, one written from another market source, or one past the review period."""
        if symbol in self._queue or self.job_state(symbol) or not self.llm.ready:
            return False
        if self.store.cache_get(
            self._review_pause_key(symbol), self.settings["tuning"]["review_pause_seconds"]
        ):
            return False
        latest = self.store.latest_advisory(symbol)
        if latest is None or latest["context"]["data_mode"] != self.research.data_mode:
            return True
        review_days = self.settings["analysis"]["review_days"]
        return review_days > 0 and parse_iso(latest["created_at"]) < utcnow() - timedelta(days=review_days)

    def _check_anomaly(self, symbol: str, market: dict[str, Any]) -> None:
        """A large move or volume spike that no recent analysis explains deserves a look."""
        rules, today = self.settings["analysis"], market_day().isoformat()
        change, sigma = market["change_pct"] or 0.0, market["volatility"]["daily_sigma_pct"] or 0.0
        volume_ratio = market["liquidity"]["volume_ratio"] or 0.0
        big_move = abs(change) >= max(
            rules["anomaly_move_pct"], self.settings["tuning"]["anomaly_sigma"] * sigma
        )
        heavy_volume = (
            volume_ratio >= rules["anomaly_volume_ratio"]
            and abs(change) >= self.settings["tuning"]["volume_min_move_pct"]
        )
        if not (big_move or heavy_volume) or self._anomalies.get(symbol) == today or self.job_state(symbol):
            return
        pause = self.settings["tuning"]["review_pause_seconds"]
        if self.store.cache_get(self._review_pause_key(symbol), pause):
            return  # a rejected report pauses every automatic review, including a move's
        latest = self.store.latest_advisory(symbol)
        if latest and parse_iso(latest["created_at"]) > utcnow() - timedelta(
            hours=self.settings["tuning"]["anomaly_report_hours"]
        ):
            return
        self._anomalies[symbol] = today
        note = wording.say(
            "当日涨跌 {change}%，成交量约为平时的 {ratio} 倍",
            change=f"{change:+.1f}",
            ratio=f"{volume_ratio:.1f}",
        )
        self.request_analysis(
            symbol, trigger="anomaly", news_ids=self.material_news(symbol, days=1), note=note, delay=0
        )

    # --- alerts -----------------------------------------------------------------------

    def _push_hold(
        self,
        level: str,
        symbol: str,
        muted: bool,
        moment: datetime,
        allow_day_off: bool,
        alert_id: int | None = None,
    ) -> str | None:
        last = self.store.last_pushed_alert(symbol) if level == "notice" and symbol and not muted else None
        return push_decision(
            level,
            rules=self.settings["alerts"] | {"plan_breaks_quiet": self.settings["plan"]["break_quiet_hours"]},
            muted=muted,
            moment=moment,
            allow_day_off=allow_day_off,
            last_push=parse_iso(last["created_at"]) if last and last["id"] != alert_id else None,
        )

    def _alert_targets(self, record: dict[str, Any]) -> tuple[str | None, dict[str, str]]:
        held = self._push_hold(
            record["level"],
            record.get("symbol") or "",
            record.get("muted", False),
            utcnow(),
            record.get("trade_result", False),
        )
        if held:
            return held, {}
        return None, {
            key: destination(config)
            for key, config in self.settings["channels"].items()
            if key in CHANNELS and config.get("enabled")
        }

    def _record_delivery(
        self, job: dict[str, Any], status: str, reason: str = "", *, manual: bool = False
    ) -> None:
        alert_id, channel, attempts = job["alert_id"], job["channel"], job["attempts"]
        due = None
        if status == "undelivered":
            delays = (30, 120, 480)
            if not manual and attempts <= len(delays):
                status = "retry"
                due = iso(utcnow() + timedelta(seconds=delays[attempts - 1]))
                reason = wording.say("未连接，将自动重试")
            else:
                status = "failed"
                reason = wording.say("未连接，已停止重试")
        elif status == "skipped":
            # A scheduled day off completes the automatic attempt without a delivery fault.
            reason = "skipped"
        elif status == "refused":
            reason = wording.say("渠道拒收或配置不完整")
        elif status == "ok":
            reason = "ok"
        elif status != "blocked":
            status = "unknown"
            reason = wording.say("推送结果不明，请先核对收件记录")
        if not self.store.finish_delivery(alert_id, channel, attempts, status, reason, due):
            return
        event: dict[str, Any] = {"id": alert_id}
        if status not in ("ok", "skipped"):
            label = wording.say(CHANNELS[channel].label) if channel in CHANNELS else channel
            problem = wording.say(
                "通过 {channel} 发送提醒 #{id} 失败：{reason}", channel=label, id=alert_id, reason=reason
            )
            self.store.log_error("notifications", problem)
            if (
                (status != "retry" or attempts == 1)
                and not alert_calendar.day_off(market_day(utcnow()))
                and self.store.alert(alert_id)["level"] == "urgent"
            ):
                event["urgent_failure"] = problem
        self.hub.publish("delivered", event)

    async def _send_delivery(self, job: dict[str, Any], *, manual: bool = False) -> bool:
        alert_id, key = job["alert_id"], job["channel"]
        alert = self.store.alert(alert_id)
        if not alert:
            return False
        symbol, level = alert["symbol"] or "", alert["level"]
        # Leave a competing notice queued until the next cycle can check the actual receipt.
        # Channels of the same alert may run together. No await before registering the send.
        if (
            level == "notice"
            and symbol
            and self.settings["alerts"]["cooldown_minutes"]
            and any(stock == symbol and other != alert_id for stock, other, _ in self._sending_notices)
        ):
            return False
        if not self.store.claim_delivery(alert_id, key, job["attempts"], iso(utcnow()), manual=manual):
            return False
        job = job | {"attempts": job["attempts"] + 1}
        allow_day_off = bool(job["trade_result"]) or manual
        now = utcnow()
        # A retry due on a day off must not escape after a restart on the next trading day.
        if not allow_day_off and (
            alert_calendar.day_off(market_day(now))
            or alert_calendar.day_off(market_day(parse_iso(job["due_at"])))
        ):
            self._record_delivery(job, "skipped")
            return True
        config = self.settings["channels"].get(key, {})
        muted = job["obey_mute"] and symbol and (self.store.watch(symbol) or {}).get("muted")
        held = self._push_hold(level, symbol, bool(muted), now, allow_day_off, alert_id)
        if not config.get("enabled") or key not in CHANNELS:
            held = wording.say("渠道已关闭")
        elif not manual and destination(config) != job["destination"]:
            held = wording.say("渠道设置已变更，请先核对收件人")
        if held:
            self._record_delivery(job, "blocked", held)
            return True
        link = f"{self.config.public_url}/#/alerts"
        if position := alert.get("portfolio_id"):
            link = f"{self.config.public_url}/#/intraday?tab=parallel&position={quote(position, safe='')}"
        elif symbol:
            link = f"{self.config.public_url}/#/stock/{symbol}?act=1&alert={alert_id}"
            if alert.get("advisory_id") and alert.get("plan_step"):
                link += f"&plan={alert['advisory_id']}&step={quote(alert['plan_step'], safe='')}"
        message = Message(
            f"[{wording.say(LEVELS[level])}] {alert['title']}",
            alert["body"],
            link,
            level,
            symbol,
            still_allowed=None if allow_day_off else lambda: not alert_calendar.day_off(market_day(utcnow())),
        )
        sending = (symbol, alert_id, key)
        if level == "notice" and symbol:
            self._sending_notices.add(sending)
        try:
            results = await dispatch({key: config}, message, classified=True)
        except asyncio.CancelledError:
            self._record_delivery(job, "unknown")
            raise
        except Exception:
            results = {}
        finally:
            self._sending_notices.discard(sending)
        self._record_delivery(job, results.get(key, "unknown"), manual=manual)
        return True

    async def _notification_cycle(self, alert_id: int | None = None) -> float:
        due = self.store.due_deliveries(iso(utcnow()), alert_id)
        await asyncio.gather(*(self._send_delivery(job) for job in due))
        return 10.0

    async def handle_delivery(self, alert_id: int, channel: str, attempts: int, action: str) -> bool:
        if action == "dismiss":
            if not self.store.dismiss_delivery(alert_id, channel, attempts):
                return False
            self.hub.publish("delivered", {"id": alert_id})
            return True
        job = self.store.delivery(alert_id, channel)
        return bool(
            action == "retry"
            and job
            and job["attempts"] == attempts
            and await self._send_delivery(job, manual=True)
        )

    async def raise_alert(
        self,
        *,
        level: str,
        title: str,
        body: str,
        symbol: str = "",
        advisory_id: int | None = None,
        muted: bool = False,
        obey_mute: bool = False,
        plan_step: str | None = None,
        prompt: bool = False,
        standing_id: int | None = None,
        portfolio_id: str | None = None,
        event_group: str | None = None,
        trade_result: bool = False,
    ) -> dict[str, Any]:
        """Record an alert, push it if the rules allow, and tell every open dashboard."""
        now = utcnow()
        record = {
            "created_at": iso(now),
            "muted": muted,
            "obey_mute": obey_mute or level != "urgent",
            "portfolio_id": portfolio_id,
            "trade_result": trade_result,
            "event_group": event_group,
            "level": level,
            "symbol": symbol or None,
            "advisory_id": advisory_id,
            "plan_step": plan_step,
            "title": title,
            "body": body,
        }
        alert_id = (
            self.store.add_standing_alert(standing_id, record)
            if standing_id
            else self.store.add_alert(record)
        )
        return await self._deliver_alert(
            alert_id=alert_id,
            level=level,
            title=title,
            body=body,
            symbol=symbol,
            advisory_id=advisory_id,
            muted=muted,
            plan_step=plan_step,
            prompt=prompt,
            portfolio_id=portfolio_id,
            trade_result=trade_result,
        )

    async def _deliver_alert(
        self,
        *,
        alert_id: int,
        level: str,
        title: str,
        body: str,
        symbol: str,
        advisory_id: int | None,
        muted: bool = False,
        portfolio_id: str | None = None,
        plan_step: str | None = None,
        prompt: bool = False,
        trade_result: bool = False,
    ) -> dict[str, Any]:
        """Push and publish an alert already committed to the local record."""
        saved = self.store.alert(alert_id)
        assert saved is not None
        deliveries = saved["deliveries"]
        silent = not trade_result and alert_calendar.day_off(market_day(utcnow()))
        # An open dashboard should not have to wait for an email or webhook to arrive.
        # Only the planner can ask to interrupt. A link or a model's prose never does.
        alert = {
            "id": alert_id,
            "level": level,
            "title": title,
            "body": body,
            "symbol": symbol,
            "advisory_id": advisory_id,
            "plan_step": plan_step,
            "prompt": prompt and not silent and "held" not in deliveries,
            "silent": silent,
            "portfolio_id": portfolio_id,
            "deliveries": deliveries,
        }
        self.hub.publish("alert", alert)
        timing.alert_visible(self.store, advisory_id)
        if deliveries and "held" not in deliveries:
            await self._notification_cycle(alert_id)
            deliveries = self.store.alert(alert_id)["deliveries"]
        return alert | {"deliveries": deliveries}

    def _alert_group(self, advisory: dict) -> str | None:
        """Group only routine updates on one known story with the same advice and no new facts."""
        a, c = advisory["analysis"], advisory["context"]
        if (
            advisory.get("trigger") != "news"
            or a["event"].get("new_information") is not False
            or a.get("stance_changed_from")
            or (a.get("plan") or {}).get("moved")
            or c.get("ticket")
            or c.get("watches_voided")
            or (c.get("ways") or {}).get("dropped")
            or any((c.get("standing") or {}).values())
            or (c.get("consistency") or {}).get("conflicts")
        ):
            return None
        ids = advisory.get("news_ids") or []
        rows = self.store.news_by_ids(ids)
        clusters = {row["cluster_id"] for row in rows}
        if len(rows) != len(ids) or len(clusters) != 1 or None in clusters:
            return None
        same = [
            clusters.pop(),
            advisory["stance"],
            bool(c["position"]),
            advisory["conviction"],
            a["action"],
            a.get("plan"),
            a.get("position_cap_pct"),
            a["guardrails"],
            c.get("data_mode"),
            wording.language(),
        ]
        return hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()

    async def _alert_for_advisory(self, advisory: dict[str, Any], watch: dict[str, Any]) -> None:
        rules, analysis, context = self.settings["alerts"], advisory["analysis"], advisory["context"]
        importance = advisory["importance"]
        level = (
            "urgent"
            if importance >= rules["urgent_importance"]
            else "notice"
            if importance >= rules["min_importance"]
            else "info"
        )
        analysis = cite.plain_all(analysis)  # a push message is plain text: no markers
        plan = analysis.get("plan") or {}
        moved = plan.get("moved") or []
        first = plan_rules.in_title(moved[0]) if moved else ""
        stance = wording.say(STANCES[advisory["stance"]])
        if changed_from := analysis.get("stance_changed_from"):
            stance += wording.say("｜由“{stance}”调整", stance=wording.say(STANCES[changed_from]))
        elif context.get("previous_stance") == advisory["stance"] and advisory.get("trigger") == "news":
            stance = wording.say("维持“{stance}”", stance=stance)
        title = (
            wording.say(
                "{symbol}｜{stance}｜{change}",
                symbol=advisory["symbol"],
                stance=stance,
                change=first,
            )
            if moved
            else wording.say("{symbol}｜{stance}", symbol=advisory["symbol"], stance=stance)
        )
        manipulation, holdability = analysis["manipulation"], context["holdability"]
        action = analysis["action"]["holders" if context["position"] else "non_holders"]
        what = analysis["event"]["what"]
        lines = [
            analysis["headline"],
            wording.say(
                "事件：{what}",
                what=what if len(what) <= wording.room(90) else what[: wording.room(90)].rstrip() + "…",
            ),
            wording.say("模型把握度：{conviction}/100", conviction=advisory["conviction"]),
            wording.say(
                "操纵风险 {level}（{risk}）｜可持有性 {grade}｜短期波动 ±{swing}%",
                level=wording.say(manipulation["level"]),
                risk=manipulation["risk"],
                grade=holdability["grade"],
                swing=f"{analysis['short_term']['range_pct']:.0f}",
            ),
            *moved[1 if moved[:1] == [first] else 0 :],  # in full where the title could not say it all
            *(
                [wording.say("计划：{summary}", summary=analysis["plan"]["summary"])]
                if (analysis.get("plan") or {}).get("summary")
                else []
            ),
            *(
                [wording.say("拟单：{order}", order=describe(context["ticket"], advisory["symbol"]))]
                if context.get("ticket")
                else []
            ),
            *analysis["guardrails"][:1],
        ]
        # What became of the orders confirmed in advance for the plan before this one.
        events, loose = [], []
        step_ids: dict[str, dict[str, list[str]]] = {}
        target = None
        if analysis.get("plan"):
            events = self.planner.arrangements(only=advisory["symbol"])
            loose = self.planner.unattended(only=advisory["symbol"], step_ids=step_ids)
            if events:
                target = events[0]["step"]
                lines.insert(
                    0,
                    wording.say(
                        "“{event}”已有应对计划。可提前确认订单，也可等触发后再决定。",
                        event=events[0]["label"],
                    ),
                )
            elif loose:
                ids = step_ids[advisory["symbol"]]
                target = next(iter(ids["arrange"] + ids["rest"] + ids["confirm"]), None)
                if loose[0]["protect"]:
                    target = "position"
                lines.insert(0, wording.say("还有价格条件或持仓保护待安排。打开卡片核对下一步。"))
        standing = context.get("standing") or {}
        kept, void = standing.get("kept") or [], standing.get("void") or []
        lead = [
            wording.say("建议：{action}", action=action),
            wording.say("本次仅拟单，未提交。")
            if context.get("ticket")
            else wording.say("本次研判不提交订单。"),
        ]
        if events and (due := events[0].get("due")):
            lead.insert(
                0,
                wording.say(
                    "事件核对时间：{time}（美东）",
                    time=parse_iso(due).astimezone(MARKET_TZ).strftime("%Y-%m-%d %H:%M"),
                ),
            )
        if void:
            lead.insert(0, wording.say("{count} 条预授权失效，请核对新计划。", count=len(void)))
        lines.insert(0, " · ".join(lead))
        if kept:
            lines.append(
                wording.say("预授权：此前的 {count} 条对应的步骤没有变，继续有效。", count=len(kept))
            )
        if (context.get("consistency") or {}).get("conflicts"):
            lines.append(
                wording.say("系统发现结论与建议的方向不一致。建议暂缓新增操作，可在完整计划中重新研判。")
            )
        try:
            await self.raise_alert(
                level=level,
                title=title,
                body="\n".join(lines),
                symbol=advisory["symbol"],
                advisory_id=advisory["id"],
                muted=bool(watch["muted"]),
                obey_mute=True,
                plan_step=target,
                prompt=bool(events or loose),
                event_group=self._alert_group(advisory)
                if level == "info" and not (events or loose)
                else None,
            )
        finally:
            if ended := context.get("watches_voided"):
                await self.raise_alert(
                    level="urgent",
                    title=wording.say("{symbol}｜事件狙击授权已作废", symbol=advisory["symbol"]),
                    body=wording.say(
                        "计划已更新。原计划的 {count} 份事件狙击授权及其尚未提交的订单已失效，"
                        "需要时请按新计划重新确认。",
                        count=ended,
                    ),
                    symbol=advisory["symbol"],
                    advisory_id=advisory["id"],
                )
            if void:
                # An order the reader counted on is out of service: that is theirs to hear at once,
                # whatever the news was worth, at whatever hour, and on a stock they have muted too.
                await self.raise_alert(
                    level="urgent",
                    title=wording.say(
                        "{symbol}｜{count} 条预授权已作废：新计划改了它对应的步骤",
                        symbol=advisory["symbol"],
                        count=len(void),
                    ),
                    body="\n".join(
                        [
                            *(
                                f"· {row['condition']} → {row['summary']}\n"
                                + wording.say("  作废原因：{why}", why=row["why"])
                                for row in void
                            ),
                            *(
                                [wording.say("另外 {count} 条对应的步骤没有变，继续有效。", count=len(kept))]
                                if kept
                                else []
                            ),
                            wording.say(
                                "作废的订单不会再自动提交。还需要的话，请打开这只股票的操作计划，按新计划重新预授权。"
                            ),
                        ]
                    ),
                    symbol=advisory["symbol"],
                    advisory_id=advisory["id"],
                )

    # --- digest loop ------------------------------------------------------------------

    async def _model_budget_cycle(self) -> float:
        """Compare retained usage to list prices, independent of work admission and trading."""
        limit = self.settings["alerts"]["daily_model_budget_usd"]
        start = utcnow().astimezone(MARKET_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        if limit > 0:
            if (
                self._budget_start
                and self._budget_start < start
                and not alert_calendar.day_off(self._budget_start.date())
            ):
                # Include completions between the previous check and New York midnight.
                # A day off does not owe a budget notification the following morning.
                await self._check_budget(self._budget_start, limit)
            self._budget_start = start
            await self._check_budget(start, limit)
        else:
            self._budget_start = None
        return 60.0

    async def _check_budget(self, start: datetime, limit: float) -> None:
        day = start.date().isoformat()
        if not self.store.budget_recorded(day):
            usage = await asyncio.to_thread(spending.budget_usage, self.store, start)
            if limit == self.settings["alerts"]["daily_model_budget_usd"] and (usage["cost"] or 0) >= limit:
                notice = {
                    "level": "notice",
                    "title": wording.say("已达到每日模型预算"),
                    "body": wording.say(
                        "美东时间 {day} 按 API 标价估算已用 ${cost}，预算 ${limit}。"
                        "另有 {missing} 次调用未报告用量、{unknown} tokens 无法计价。"
                        "实际账单可能不同。",
                        day=day,
                        cost=f"{usage['cost']:.4f}",
                        limit=f"{limit:g}",
                        missing=usage["unreported"],
                        unknown=usage["unpriced_tokens"],
                    ),
                }
                if alert_id := self.store.budget_alert(day, notice):
                    await self._deliver_alert(alert_id=alert_id, symbol="", advisory_id=None, **notice)

    async def _backup_cycle(self) -> float:
        """Say when the daily snapshots stop arriving, and when one could not be read back.

        Whatever makes and rehearses them runs apart from the service, so its failures, and its never
        being started, would otherwise be found out the day a copy is needed. What is found in quiet
        hours, or just before them, is said after them: a push they hold back is never sent.
        """
        directory, rules, now = self.config.backup_dir, self.settings["alerts"], utcnow()
        if not directory or in_quiet_hours(rules, now) or in_quiet_hours(rules, now + PUSH_RETRIES):
            return 3600.0
        if (last := await asyncio.to_thread(backup.newest, directory)) is None:
            said = wording.say("备份目录里找不到可用的快照。请检查目录是否已挂载、定时任务是否已启用。")
            await self._backup_notice("late", "", wording.say("数据库每日备份中断"), said)
        elif not backup.current(last[1]):
            said = wording.say(
                "最近一份备份于 {when}，此后没有新的。请检查定时任务、备份目录的权限和剩余空间。",
                when=self._backup_time(last[1]),
            )
            await self._backup_notice("late", last[0].name, wording.say("数据库每日备份中断"), said)
        if drill := await asyncio.to_thread(backup.last_drill, directory):
            await self._drill_notice(drill)
        return 3600.0

    async def _drill_notice(self, drill: dict[str, Any]) -> None:
        """Say that a drill failed, once for each, or that none has passed for longer than a week. A time
        that is still to come proves no recent one either: one of the clocks was wrong."""
        passed, failed = drill["passed_at"], drill["fault"]
        if not failed and abs(utcnow() - drill["at"]) <= timedelta(days=backup.OVERDUE):
            return
        if failed:
            title = wording.say("数据库恢复演练没有通过")
            said = [
                wording.say("{when} 的恢复演练没有通过。", when=self._backup_time(drill["at"])),
                wording.say(backup.FAULTS.get(failed, backup.FAULTS["database"])),
                wording.say("上次通过是 {when}。", when=self._backup_time(passed)) if passed else "",
                wording.say("正在使用的数据库不受影响。处理后请重新演练一次。"),
            ]
        else:
            title = wording.say("数据库恢复演练没有按时进行")
            said = [
                wording.say("上次通过是 {when}。", when=self._backup_time(drill["at"])),
                wording.say("此后没有新的演练结果，请检查演练的定时任务。正在使用的数据库不受影响。"),
            ]
        await self._backup_notice("drill", iso(drill["at"]), title, *said)

    async def _backup_notice(self, topic: str, what: str, title: str, *said: str) -> None:
        """Tell the reader of this once, and again each week while it lasts."""
        if self.store.cache_get(f"backup:{topic}", BACKUP_REMINDER) == what:
            return
        if alert_calendar.day_off(market_day(utcnow())):
            topic = f"local:{topic}"
            if self.store.cache_get(f"backup:{topic}", BACKUP_REMINDER) == what:
                return
        notice = {"level": "notice", "title": title, "body": "\n".join(filter(None, said))}
        alert_id = self.store.backup_alert(topic, what, notice)
        await self._deliver_alert(alert_id=alert_id, symbol="", advisory_id=None, **notice)

    def _backup_time(self, moment: datetime) -> str:
        return f"{moment.astimezone(ZoneInfo(self.settings['alerts']['timezone'])):%Y-%m-%d %H:%M}"

    async def _digest_cycle(self) -> float:
        rules = self.settings["alerts"]
        now = utcnow()
        local = now.astimezone(ZoneInfo(rules["timezone"]))
        if local.weekday() < 5 and not alert_calendar.day_off(market_day(now)) and self.store.watchlist():
            for slot in rules["digest_times"]:
                key = f"{local:%Y-%m-%d} {slot}"
                hour, minute = map(int, slot.split(":"))
                late_by = (local - local.replace(hour=hour, minute=minute, second=0)).total_seconds()
                due = (
                    0 <= late_by < self.settings["tuning"]["digest_grace_minutes"] * 60
                )  # a service started hours later stays quiet
                if due and (self.store.cache_get("digest:last") or "") < key:
                    self.store.cache_put("digest:last", key)
                    await self._send_digest(slot)
        return 30.0

    async def _send_digest(self, slot: str) -> None:
        last_at = self.store.cache_get("digest:since") or iso(
            utcnow() - timedelta(hours=self.settings["tuning"]["digest_lookback_hours"])
        )
        self.store.cache_put("digest:since", iso(utcnow()))
        movers = sorted(
            (
                (watch["symbol"], quote["change_pct"])
                for watch in self.store.watchlist()
                if (quote := self.research.quote(watch["symbol"])) and quote.get("change_pct") is not None
            ),
            key=lambda item: item[1],
        )
        lines = [wording.say("自选 {count} 只", count=len(self.store.watchlist()))]
        if movers:
            ups = sum(change > 0 for _, change in movers)
            lines[0] += wording.say(
                "｜{ups} 涨 {downs} 跌｜领涨 {best} {best_change}%｜领跌 {worst} {worst_change}%",
                ups=ups,
                downs=len(movers) - ups,
                best=movers[-1][0],
                best_change=f"{movers[-1][1]:+.1f}",
                worst=movers[0][0],
                worst_change=f"{movers[0][1]:+.1f}",
            )
        advisories = [
            row
            for row in self.store.advisories(limit=self.settings["tuning"]["digest_max_reports"])
            if row["created_at"] >= last_at
        ]
        if advisories:
            lines.append(wording.say("新建议 {count} 条：", count=len(advisories)))
            lines += [
                wording.say(
                    "· {symbol} {stance}（把握 {conviction}）：{headline}",
                    symbol=row["symbol"],
                    stance=wording.say(STANCES[row["stance"]]),
                    conviction=row["conviction"],
                    headline=row["headline"],
                )
                for row in advisories[:6]
            ]
        stories = self.store.search_news(
            since=last_at,
            min_importance=self.settings["tuning"]["digest_min_importance"],
            collapse=True,
            limit=self.settings["tuning"]["digest_max_stories"],
        )
        news = _told_once(sorted(stories, key=lambda row: -row["importance"]))[:5]
        if news:
            # The one-line reading is the model's, in Chinese: a reader of another language gets the
            # article's own headline instead.
            chinese = wording.language() == wording.SOURCE
            lines.append(wording.say("重要新闻："))
            lines += [
                wording.say(
                    "· {symbols}：{headline}",
                    symbols="/".join(row["symbols"]),
                    headline=row["summary_zh"] if chinese and row["summary_zh"] else row["title"],
                )
                for row in news
            ]
        plans = self.planner.briefing()
        if not advisories and not news and not plans:
            lines.append(wording.say("这段时间没有需要你处理的事情。"))
        lines += plans
        await self.raise_alert(
            level="digest", title=wording.say("自选股简报 {slot}", slot=slot), body="\n".join(lines)
        )

    # --- views for the API ------------------------------------------------------------

    def advisory_card(self, advisory: dict[str, Any]) -> dict[str, Any]:
        """The compact form of an advisory used in lists."""
        analysis, context = advisory["analysis"], advisory["context"]
        card = {
            "id": advisory["id"],
            "symbol": advisory["symbol"],
            "created_at": advisory["created_at"],
            "trigger": context.get("trigger_label") or TRIGGERS.get(advisory["trigger"], advisory["trigger"]),
            "stance": advisory["stance"],
            "conviction": advisory["conviction"],
            "importance": advisory["importance"],
            "headline": advisory["headline"],
            "price": advisory["price"],
            "manipulation": {key: analysis["manipulation"].get(key) for key in ("risk", "level")},
            "holdability": {key: context["holdability"].get(key) for key in ("grade", "label", "score")},
            "range_pct": analysis["short_term"]["range_pct"],
            "stance_changed_from": analysis.get("stance_changed_from"),
            "guarded": bool(analysis.get("guardrails")),
            "sample": str(advisory["model"] or "").startswith(f"{sample_answers.NAME}:"),
        }
        # An advisory keeps its fixed labels as they were written, in Chinese: what set it off, how
        # high the risk, how well it holds. They are said in the language the reader has now.
        for part, key in ((card, "trigger"), (card["manipulation"], "level"), (card["holdability"], "label")):
            part[key] = part[key] and wording.say(part[key])
        return card

    def advisory_shown(self, advisory: dict[str, Any] | None) -> dict[str, Any] | None:
        """An advisory in full, as its page shows it: the fixed labels it keeps in Chinese (what set it
        off, how high the risk, how well it holds, what a mark on a data section points at) said in
        the reader's language, as ``advisory_card`` does for a list."""
        if advisory is None:
            return None
        analysis, context = advisory["analysis"], advisory["context"]
        sections = {
            ref: _said(source, "label", "origin")  # as cite.SECTIONS words them
            for ref, source in (context.get("sources") or {}).items()
            if source.get("kind") == "data"
        }
        context = _said(context, "trigger_label") | {
            key: shown
            for key, shown in (
                ("holdability", _holdability_said(context.get("holdability"))),
                ("signals", _said(context.get("signals"), "level")),
            )
            if shown
        }
        context.pop("share_scope", None)
        context.pop("share_epoch", None)
        if context.get("study"):
            context["study"] = {
                k: v for k, v in context["study"].items() if k not in ("paired", "event_keys", "news_cutoff")
            }
        elif context.get("research") and analysis.get("research"):
            # Count identifiable links for old reports. A link alone says nothing about verification.
            context["research"] = context["research"] | {
                "document_count": len({key for item in analysis["research"] if (key := outlook.origin(item))})
            }
        if advisory.get("id") and (job_id := self.store.advisory_usage_job(advisory["id"])):
            if usage := spending.job_usage(self.store, job_id):
                context["job_usage"] = usage
        if sections:
            context["sources"] = context["sources"] | sections
        return advisory | {
            "analysis": analysis | {"manipulation": _said(analysis["manipulation"], "level")},
            "context": context,
        }

    async def overview(self) -> dict[str, Any]:
        latest = self.store.latest_advisories()
        day_ago = iso(utcnow() - timedelta(hours=24))
        rows = []
        for watch in self.store.watchlist():
            symbol = watch["symbol"]
            market = await self.research.market_view(symbol, overview=True)
            advisory = latest.get(symbol)
            # A quote may be all the subscription offers. Indicators need history, prices do not.
            reading = self.research.quote(symbol) or market or {}
            position = self.research.position(watch, reading.get("price"))
            rows.append(
                {
                    "symbol": symbol,
                    "name": watch["name"],
                    "muted": bool(watch["muted"]),
                    "price": reading.get("price"),
                    "change_pct": reading.get("change_pct"),
                    "volatility_gauge": market["volatility"]["gauge"] if market else None,
                    "trend": wording.say(market["trend"]["label"]) if market else None,
                    "sparkline": self.research.sparkline(symbol),
                    "unrealised_pct": position["unrealised_pct"] if position else None,
                    "cost_basis": position["cost_basis"]
                    if position
                    else None,  # so a pushed price can restate the gain
                    "short": bool(position and position["shares"] < 0),
                    "advisory": self.advisory_card(advisory)
                    if advisory and not advisory.get("split_at")
                    else None,
                    "split_at": (advisory or {}).get("split_at"),
                    "research_review": self._research_review(advisory),
                    "job": self.job_state(symbol),
                }
            )
        benchmark = (
            await self.research.market_view(BENCHMARK, overview=True) if self.research.market else None
        )
        index = self.research.quote(BENCHMARK) or benchmark
        counts = self.store.news_counts(day_ago)
        step_ids: dict[str, dict[str, list[str]]] = {}
        unattended = self.planner.unattended(step_ids=step_ids)
        progress: list[dict] = []
        pending = self.planner.pending(progress=progress)
        return {
            "data_mode": self.research.data_mode,
            "market_error": self.research.errors.get("quotes") or self.research.errors.get("bars"),
            "account_error": self.research.errors.get("account") or self.connections.problems.get("broker"),
            "portfolio": self.portfolio(),
            "market_open": is_market_open(),
            "stream": getattr(self.research.market, "streaming", None),
            "benchmark": None
            if index is None
            else {
                "symbol": BENCHMARK,
                "price": index["price"],
                "change_pct": index.get("change_pct"),
                "trend": wording.say(benchmark["trend"]["label"]) if benchmark else None,
                "volatility_gauge": benchmark["volatility"]["gauge"] if benchmark else None,
            },
            "watchlist": rows,
            "advisories": [self.advisory_card(row) for row in self.store.advisories(limit=12)],
            "plan": self.planner.unsent() + pending,
            "review_progress": progress,
            "arrangements": self.planner.arrangements(),
            # The lines of the plans that nothing stands ready for: no order resting, none confirmed.
            "unattended": unattended,
            "unattended_steps": step_ids,
            # The alerts that could not wait and have not been read: they head the page with the plan's steps.
            "urgent": [
                {key: alert[key] for key in ("id", "symbol", "title", "created_at", "portfolio_id")}
                for alert in self.store.alerts(limit=50, unread_only=True)
                if alert["level"] == "urgent"
            ][:5],
            "stats": {
                "watching": len(rows),
                "news_24h": counts["total"],
                "material_24h": counts["material"],
                "pending_triage": counts["pending"],
                "advisories_24h": self.store.advisories_since(day_ago),
                "unread_alerts": self.store.unread_alerts(),
            },
            "llm_ready": self.llm.ready,
            "sample_answers": self.llm.samples,
            "last_model_task": (
                {"label": wording.say(TASKS[last["task"]].label), "ok": last["ok"], "at": last["at"]}
                if (last := getattr(self.llm, "last_task", None)) and last["task"] in TASKS
                else None
            ),
            "analysis_outage": self.outage(),
            "triage": self._triage_status(),
            # Every analysis asked for and not yet written: where it stands and what it waits for.
            "queue": self.queue(),
        }

    def action_card(self, watch: dict[str, Any]) -> dict[str, Any]:
        """The plan and its evidence are already on file. Never queue a decision behind a fresh
        chain, history or company search. Order status and ticket checks still go to the broker.
        """
        symbol = watch["symbol"]
        quote = self.research.quote(symbol)
        position = self.research.position(watch, (quote or {}).get("price"))
        return {
            "symbol": symbol,
            "name": watch.get("name") or symbol,
            "quote": quote,
            "position": position,
            "account": self.research.account,
            "split_at": self.store.split_hold(symbol),
            "plan": self.planner.view(symbol, position),
            "advisory": self.advisory_shown(self.store.latest_advisory(symbol)),
            "job": self.job_state(symbol),
        }

    def _research_review(self, row: dict | None, setting: dict | None = None) -> dict | None:
        if not row or not row["analysis"].get("outlook") or not row["context"].get("study"):
            return None
        study = row["context"]["study"]
        return outlook.review(
            row,
            now=utcnow(),
            quote=self.research.quote(row["symbol"]),
            mode=self.research.data_mode,
            peers=(setting or {}).get("peers"),
            articles=self.store.research_warnings(
                row["symbol"],
                study.get("news_cutoff") or study.get("cutoff") or row["created_at"],
                row["context"].get("news_versions"),
            ),
        )

    async def stock(self, symbol: str) -> dict[str, Any] | None:
        watch = self.store.watch(symbol)
        if watch is None:
            return None
        snapshot = await self.research.snapshot(watch)
        advisory, quote = self.store.latest_advisory(symbol), self.research.quote(symbol)
        written = self.store.advisories(symbol=symbol, limit=30)
        policy = self.settings["tuning"]
        since = iso(utcnow() - timedelta(days=policy["newsflow_days"]))
        market = snapshot["market"]
        return {
            **snapshot,
            # The snapshot is what the rules work from, and keeps its labels in Chinese: the page gets
            # copies, with the labels it shows said in the reader's language.
            "market": market and market | {"trend": _said(market["trend"], "label")},
            "options": _said(snapshot["options"], "mood", "term_structure"),
            "holdability": _holdability_said(snapshot["holdability"]),
            "quote": quote,
            "research_review": self._research_review(advisory, snapshot.get("setting")),
            "account": self.research.account,
            "split_at": (advisory or {}).get("split_at"),
            "ticket": None
            if (advisory or {}).get("split_at")
            else draft_order(
                advisory,
                quote=quote,
                market=snapshot["market"],
                account=self.research.account,
                position=snapshot["position"],
                settled=self.planner.settled(advisory),
                plan=self.planner.table(advisory),
                policy=policy,
            ),
            "plan": self.planner.view(symbol, snapshot["position"]),
            "background": self.dossier.view(symbol),
            "plan_quiet": self.settings["alerts"]["quiet_enabled"]
            and not self.settings["plan"]["break_quiet_hours"],
            "watch": {
                key: watch[key]
                for key in (
                    *("shares", "cost_basis", "note", "muted", "added_at"),
                    *("peers", "sector_etf", "theme_etf", "comparison_hint"),
                )
            },
            "comparison": self._comparisons_shown(watch),
            "moves": self.analyst.moves(watch, snapshot),
            "setting": _setting_said(snapshot["setting"]),
            "advisory": self.advisory_shown(advisory),
            "history": [self.advisory_card(row) for row in written[:20]],
            # The stock's news of the last weeks in figures: what a story is worth is the story's own to say.
            "news_flow": newsflow.summary(
                _told_once(
                    self.store.search_news(symbol=symbol, since=since, include_noise=True, limit=1000)
                ),
                [row for row in written if row["created_at"] >= since],
                policy["newsflow_days"],
                importance=policy["newsflow_material"],
                sentiment=policy["newsflow_lean"],
            ),
            "job": self.job_state(symbol),
            "waiting": self.waiting(symbol),
            "rejected_draft": self.rejected_draft(symbol),
            "last_check": self.last_check(symbol),
            "errors": {
                key: value
                for key, value in self.research.errors.items()
                if ":" not in key or key.endswith(f":{symbol}")
            },
        }

    async def story(self, news_id: int) -> dict[str, Any] | None:
        """One article as its drawer shows it: who else told the story, the analyses it set off, and
        how far it can be trusted by rule (``signals``) - as measured when it was analysed
        (``signals_at``), or else as the market and the filings stand now."""
        row = self.store.news(news_id)
        if row is None:
            return None
        told = self.store.cluster(row["cluster_id"]) if row["cluster_id"] else []
        related = [
            advisory
            for symbol in row["symbols"]
            for advisory in self.store.advisories(symbol=symbol, limit=30)
            if news_id in advisory["news_ids"]
        ]
        signals, measured = None, None
        if related:
            signals, measured = related[0]["context"].get("signals"), related[0]["created_at"]
        elif watch := next((found for symbol in row["symbols"] if (found := self.store.watch(symbol))), None):
            snapshot = await self.research.snapshot(watch, options=False)
            signals = await self.analyst.signals(watch["symbol"], snapshot, [row], told or [row], "news")
        return {
            **credibility.flags_said(row),
            "facts": [
                fact
                for symbol in row["symbols"]
                for fact in self.store.news_facts(symbol, [news_id], revisions=True)
            ],
            "coverage": [credibility.flags_said(member) for member in told if member["id"] != news_id],
            "answers": self.store.answers([news_id]).get(news_id, []),
            "advisories": [self.advisory_card(advisory) for advisory in related],
            "signals": _said(signals, "level"),
            "signals_at": measured,
        }

    def _portfolio_room(self, symbol: str) -> float | None:
        """What the reader's budget for the whole account leaves for this stock's stop
        (``riskbook.room_pct``; None: they set none). Should working it out fail, none is left: a
        budget the reader set is not passed over because a figure could not be had, and the
        advisory's ceiling says what it was held to."""
        try:
            return riskbook.room_pct(self.planner, self.research, self.store, self.settings, symbol)
        except Exception:
            log.exception("the account's stress could not be worked out for %s", symbol)
            return 0.0

    def stress(self) -> dict[str, Any] | None:
        """The account under stress as things stand (``riskbook.account_stress``): what every stop
        reached at once would cost, part by part, beside the reader's budgets. None where there is
        nothing to put under it - no account and no position typed in."""
        if self.research.account is None and not any(watch.get("shares") for watch in self.store.watchlist()):
            return None
        return riskbook.account_stress(self.planner, self.research, self.store, self.settings)

    async def after_event(
        self, symbol: str, budget_pct: float | None = None, *, budget_usd: float | None = None
    ) -> dict[str, Any]:
        """One stock the morning after its next event: the holding as it is, and the ways of being
        there that risk the same money (``riskbook.after_event``). An estimate, shown and nothing more."""
        return await riskbook.after_event(
            self.planner,
            self.research,
            self.store,
            self.settings,
            symbol,
            budget_pct=budget_pct,
            budget_usd=budget_usd,
        )

    def portfolio(self) -> dict[str, Any] | None:
        """The brokerage account as the dashboard shows it: balances, and positions largest first."""
        account = self.research.account
        if account is None:
            return None
        watched = {watch["symbol"] for watch in self.store.watchlist()}
        equity = account["equity"] or 0
        positions = sorted(self.research.holdings.values(), key=lambda held: -abs(held["market_value"] or 0))
        return {
            "account": account,
            "simulated": self.research.account_mode == "simulated",  # the simulator's made-up holdings
            "positions": [
                {
                    **held,
                    "weight_pct": round(100 * (held["market_value"] or 0) / equity, 1) if equity else None,
                    "watched": held["symbol"] in watched,
                }
                for held in positions
            ],
        }

    def _chart_policy(self, interval: str) -> dict[str, Any]:
        source, stream = self.research.chart_source(interval), self.connections.chart_stream
        # Only Alpaca's own stream supplies corrections and definitive minutes on its own tape.
        # For any other pair use a provisional current bucket, never the history source's
        # volume plus trades from a different feed.
        auto = not self.settings["sources"]["chart_stream"]
        shared = source is stream or (auto and stream is None and source is self.research.intraday)
        compatible = source is not None and shared and getattr(source, "matching_bars", stream is None)
        return {
            "source": getattr(source, "label", None),
            "stream": getattr(stream, "label", None) if interval in INTRADAY or compatible else None,
            "provisional": stream is not None and not compatible,
            "price_only": getattr(stream, "chart_prices_only", False),
            "overnight": getattr(stream, "chart_overnight", False),
            "allow_day": compatible and source is self.research.market,
            "allow_tick": compatible and source is self.research.market,
        }

    async def _live_bars(
        self, symbol: str, interval: str, bars: list[list[Any]], extended: bool, closed: bool = True
    ) -> tuple[list[list[Any]], int | None]:
        """Bring the newest bars of an intraday chart up to the minutes the stream told of. Returns
        the minutes of the bar under way and when that bar begins, (``[]``, None) when there is none.

        The source's bars may be seconds old. Where the stream heard every trade since before a bar
        began, the bar is its minutes with a price folded together, which is what the broker's own
        becomes; a bar begun before that takes the source's minutes for the part the stream missed.
        ``closed`` makes the bar just over too; without it, that one stays as the source gave it, to
        be set beside what a page drew. The night session is left as the source gave it: the night
        venue's trades are not streamed."""
        covered = self.live.covered_since(symbol)
        if covered is None:
            return [], None
        span, now = INTRADAY[interval][0] * 60, self.live.now()
        policy = self._chart_policy(interval)
        offset = int(bars[-1][0]) % span if bars else 0
        current = int(now - offset) // span * span + offset
        starts = (current - span, current) if closed and not policy["provisional"] else (current,)
        windows = [
            start for start in starts if not (extended and in_night(start, span) and not policy["overnight"])
        ]
        if not extended:
            windows = [start for start in windows if regular_session([[start]], span // 60)]
        if not windows:
            return [], None
        source: dict[int, list[Any]] = {}
        if windows[0] < covered and not policy["provisional"]:
            rows = await self.research.chart_bars(symbol, "1m", True)
            source = {row[0]: [*row[:6], None] for row in rows if row[0] >= windows[0]}
        heard = {row[0]: row for row in self.live.minutes(symbol, windows[0], now + 60)}
        minutes = []
        for minute in sorted(heard.keys() | source.keys()):
            row = heard.get(minute)
            whole = row is not None and (row[6] == FINAL or minute >= covered)
            minutes.append(row if whole or minute not in source else source[minute])
        where = {bar[0]: index for index, bar in enumerate(bars)}
        for start in windows:
            folded = fold_minutes(
                [row for row in minutes if start <= row[0] < start + span], price_only=policy["price_only"]
            )
            if folded is None:
                continue
            if start in where:
                bars[where[start]] = [start, *folded]
            elif not bars or start > bars[-1][0]:
                bars.append([start, *folded])
                where[start] = len(bars) - 1
        return [row for row in minutes if row[0] >= windows[-1]], windows[-1]

    async def _live(
        self, symbol: str, interval: str, bars: list[list[Any]], extended: bool, closed: bool = True
    ) -> dict[str, Any]:
        """Bring the newest bars of a chart up to what the stream told, and say what a page needs to
        go on drawing them as it trades: the minutes of the bar under way (``minutes``) and when it
        begins (``bucket``), the day so far as the broker sent it (``day``), the number of the last
        thing the stream told of this stock (``n``: a page that sees one missing reads the chart
        again), and whether the stream is hearing every trade of it (``streaming``).

        A day, a week: the broker's day bar sets the day's open, widens the range and gives the
        volume; the close stays the latest price, as the bars of the day always have it."""
        minutes: list[list[Any]] = []
        bucket = None
        if interval in INTRADAY:
            minutes, bucket = await self._live_bars(symbol, interval, bars, extended, closed)
        daily = await self.research.bars(symbol) if interval == "1w" else bars
        policy = self._chart_policy(interval)
        day = self.live.day(symbol) if policy["allow_day"] else None
        counted = None  # the newest week's share of the day under way: what a page adds the day's growth to
        if interval == "1w" and bars and daily and _same_week(bars[-1][0], daily[-1][0]):
            counted = [daily[-1][0], daily[-1][5]]
        if day and bars and interval in ("1d", "1w"):
            mine = next((bar for bar in reversed(daily[-3:]) if bar[0] == day[0]), None)
            if interval == "1d":
                at = next(
                    (index for index in range(len(bars) - 1, -1, -1)[:3] if bars[index][0] == day[0]), None
                )
            else:
                at = len(bars) - 1 if mine is not None and _same_week(bars[-1][0], day[0]) else None
            if mine is not None and at is not None:  # a new bar in its place: the source's are shared
                moment, opened, high, low, close, volume = bars[at]
                if interval == "1d":
                    opened, volume = day[1], day[5]
                else:
                    volume = (volume or 0) - (mine[5] or 0) + day[5]
                    counted = [day[0], day[5]]
                bars[at] = [moment, opened, max(high, day[2]), min(low, day[3]), close, volume]
        covered = self.live.covered_since(symbol) if interval in INTRADAY or policy["allow_day"] else None
        return {
            **policy,
            "minutes": minutes,
            "bucket": bucket,
            "day": day,
            "counted": counted,
            "n": self.live.seq(symbol),
            "epoch": self.live.epoch,
            "covered": covered,
            "streaming": covered is not None,
            "as_of": self.live.now(),
        }

    async def chart_tail(
        self, symbol: str, interval: str, extended: bool, since: int, closed_by: float
    ) -> dict[str, Any]:
        """The newest bars of an intraday chart, from ``since`` on, read afresh from the market source
        once ``closed_by`` (epoch seconds) is a moment past: what a page sets the bars it drew beside
        when their time is over and the broker's own minutes have not settled them. The bars that are
        over are the source's as they come; only the one under way is brought up to the stream."""
        fresh_after = min(closed_by + TAIL_GRACE_SECONDS, time.time())
        bars, live = await self._chart_data(symbol, interval, extended, fresh_after)
        return {
            "interval": interval,
            "bars": [bar for bar in bars[-TAIL_BARS:] if bar[0] >= since],
            "live": live,
        }

    async def _chart_data(
        self, symbol: str, interval: str, extended: bool, fresh_after: float | None = None
    ) -> tuple[list, dict]:
        # A settings save can race a full read, a 1m repair or a weekly read. Never label
        # the old reply with the new stream epoch, even if both keys are for the same vendor.
        for _ in range(3):
            generation = self.live
            bars = list(await self.research.chart_bars(symbol, interval, extended, fresh_after=fresh_after))
            if generation is self.live:
                live = await self._live(symbol, interval, bars, extended, closed=fresh_after is None)
                if generation is self.live:
                    return bars, live
        # Repeatedly changed during the read. Do not send data from a superseded source.
        return [], {"epoch": self.live.epoch, "streaming": False}

    async def chart(self, symbol: str, interval: str, span: str, extended: bool) -> dict[str, Any]:
        """Bars at the chosen interval, where the chosen range starts, and what to pin on them."""
        bars, live = await self._chart_data(symbol, interval, extended)

        def session(bar: list[Any]) -> str:  # the trading day a bar belongs to: from 20:00, the next
            if interval not in INTRADAY:
                return bar[0]
            return trade_day(datetime.fromtimestamp(bar[0], MARKET_TZ)).isoformat()

        if not bars:
            first_day = market_day().isoformat()
        elif span == "ALL":
            first_day = session(bars[0])
        elif span in ("1D", "5D"):  # counted in sessions, so a weekend does not empty the view
            sessions = sorted({session(bar) for bar in bars[-2500:]})
            first_day = sessions[-min(CHART_RANGES[span], len(sessions))]
        elif span == "YTD":
            first_day = f"{market_day().year}-01-01"
        else:
            first_day = (market_day() - timedelta(days=CHART_RANGES[span])).isoformat()
        return {
            "interval": interval,
            "range": span,
            "bars": bars,
            "visible_from": next((bar[0] for bar in bars if session(bar) >= first_day), None),
            "prev_close": (self.research.quote(symbol) or {}).get("prev_close")
            if self.research.chart_source(interval) is self.research.market
            and getattr(self.research.market, "matching_bars", True)
            else None,
            "error": self.research.errors.get("bars" if interval in ("1d", "1w") else f"chart:{symbol}"),
            "live": live,
            "news": self.store.news_marks(symbol, first_day),
            "advisories": [
                {"at": row["created_at"], "stance": row["stance"], "id": row["id"]}
                for row in self.store.advisories(symbol=symbol, limit=60)
                if row["created_at"][:10] >= first_day
            ][::-1],
        }

    async def forecast_summary(self) -> dict[str, Any]:
        """The record of the plans' probabilities as totals alone, to be kept or published."""
        mode, now = self._record_mode(), utcnow()

        def collect() -> dict[str, Any]:
            with self.store.calibration_snapshot() as reader:
                return forecasts.score(*reader.forecast_ledger(mode), now)

        return forecasts.summary(await asyncio.to_thread(collect), mode, now)

    def _record_mode(self) -> str:
        mode, history = self.research.data_mode, self.research.history
        if mode == "none" and history is not None:
            # Fixed horizons need only settled sessions. Do not turn the latest close into a quote.
            return "simulated" if history.name == "demo" else "live"
        return mode

    async def scorecard(self) -> dict[str, Any]:
        """How past advice has aged: against simply holding the benchmark to this day (``groups``),
        and over the same number of sessions for every view taken (``views``, ``analytics/track.py``)."""
        history, revision = self.research.history, self.research.market_revision
        mode = self._record_mode()
        now = utcnow()
        since = now - timedelta(days=SCORECARD_DAYS)

        def collect():
            # Keep the two plan tables consistent without tying up the connection used by the desk.
            with self.store.calibration_snapshot() as reader:
                rows = [r for r in reader.advisory_ledger(iso(since)) if r.pop("data_mode") == mode]
                predictions = [
                    relative.observation(r)
                    for r in reader.outlook_ledger(iso(since))
                    if r["data_mode"] == mode and r["created_at"] <= iso(now)
                ]
                plans = reader.plan_ledger(iso(since), mode)
                locked = reader.forecast_ledger(mode)
            return rows, track.plan_record(plans, now), forecasts.score(*locked, now), predictions

        ledger, plans, forecast, predictions = await asyncio.to_thread(collect)
        if history is not self.research.history or revision != self.research.market_revision:
            raise SourceChanged()
        series: dict[str, list[list[Any]]] = {}
        closes = []
        if history is not None and ledger:
            sectors = sorted({r["sector"] for r in predictions if r.get("sector") and r.get("prediction")})
            series = await self.research.reference_bars(
                [BENCHMARK, *(row["symbol"] for row in ledger), *sectors]
            )
            if hasattr(history, "intraday_calendar"):
                first, through = market_day(since) - timedelta(days=10), market_day(now) + timedelta(days=10)
                with contextlib.suppress(SourceError, ValueError, TypeError, OverflowError):
                    calendar = await self.reviews.reader.shared(
                        ("score-calendar", id(history), first, through),
                        3600,
                        lambda: history.intraday_calendar(first, through),
                    )
                    closes, _ = closing_stop.sessions(calendar, since, now)
            if history is not self.research.history or revision != self.research.market_revision:
                raise SourceChanged()
        calendar_available = bool(closes)
        if not closes:
            closes = track.closes_from_bars(list(series.values()))
        # The live table can use a session that just closed. Today's daily bar might still be forming.
        settled = [end for end in closes if market_day(end) < market_day(now)]
        market = series.get(BENCHMARK, [])
        benchmark_now = (self.research.quote(BENCHMARK) or {}).get("price")
        assessment, _ = await asyncio.to_thread(relative.evaluate, predictions, series, int(now.timestamp()))
        if history is not self.research.history or revision != self.research.market_revision:
            raise SourceChanged()
        # Recheck after the last await. A plan can have been paused while prices were loading.
        changes = self.store.split_boundaries(mode)
        rows = []
        for row in ledger:
            symbol, direction = row["symbol"], BULLISHNESS[row["stance"]]
            written = parse_iso(row["created_at"])
            row |= {
                "direction": direction,
                "horizons": track.aged(series.get(symbol, []), market, written, closes=settled, raw=True),
                "current": None,
            }
            # Published prices are unadjusted. Do not score across a known break in share units.
            # Fixed horizons above use pairs of closes from the same historical series.
            if row["created_at"] <= changes.get(symbol, ""):
                row["current"] = {"unit_change": True}
                continue
            if not closes:
                row["current"] = {"no_calendar": True}
                continue
            if bisect_right(closes, written) + 1 >= len(closes):
                continue
            price = (self.research.quote(symbol) or {}).get("price")
            gain = track.change(price, row["price"])
            market_gain = gain if symbol == BENCHMARK else track.change(benchmark_now, row["benchmark_price"])
            if row["created_at"] <= changes.get(BENCHMARK, ""):
                market_gain = None
            current = row["current"] = track.returns(gain, market_gain)
            if gain is None:
                continue
            rows.append(
                {
                    **{k: v for k, v in row.items() if k != "current"},
                    "horizons": {
                        n: track.displayed(span) if span else None for n, span in row["horizons"].items()
                    },
                    "age_days": (now - written).days,
                    "price_now": price,
                    **track.displayed(current),
                    "correct": track.correct(direction, current["excess_pct"]),
                }
            )

        def group(label: str, members: list[dict[str, Any]]) -> dict[str, Any]:
            stats = track.tally(members)
            return {
                "label": wording.say(label),
                **stats,
                "hit_rate_pct": round(100 * stats["right"] / stats["leaned"]) if stats["leaned"] else None,
            }

        began = track.calls(ledger)

        def view(label: str, leans: Callable[[int], bool]) -> dict[str, Any]:
            taken = [row for row in began if leans(row["direction"])]
            return {
                "label": wording.say(label),
                "count": len(taken),
                "advisories": sum(leans(row["direction"]) for row in ledger),
                "horizons": {sessions: track.tally(taken, sessions) for sessions in track.HORIZONS},
            }

        return {
            "benchmark": BENCHMARK,
            "calendar_available": calendar_available,
            "plan_record": plans,
            "assessment": assessment,
            "forecasts": forecast,
            "coverage": {n: track.tally(began, n) for n in track.HORIZONS},
            "groups": [
                group("看多建议（买入 / 逢低分批）", [r for r in ledger if r["direction"] > 0]),
                group("中性建议（持有 / 观望）", [r for r in ledger if r["direction"] == 0]),
                group("看空建议（减仓 / 回避）", [r for r in ledger if r["direction"] < 0]),
            ],
            "rows": rows[::-1][:60],
            # The same three kinds of advice, counted by the view taken (one for each run of advice on a
            # stock that leaned the same way) and followed for the same number of sessions each.
            "sessions": list(track.HORIZONS),
            "views": [
                view("看多建议（买入 / 逢低分批）", lambda direction: direction > 0),
                view("中性建议（持有 / 观望）", lambda direction: direction == 0),
                view("看空建议（减仓 / 回避）", lambda direction: direction < 0),
            ],
        }

    def status(self) -> dict[str, Any]:
        market, broker, account = self.research.market, self.research.broker, self.research.account
        account_status = account and {"paper": account["paper"], "broker": account["broker"]}
        if (
            account_status
            and broker
            and broker.name in ("robinhood", *self.connections.oauth)
            and account.get("number")
        ):
            account_status["number_tail"] = account["number"][-4:]
        return {
            "data_mode": self.research.data_mode,
            "market": market and {"provider": market.name, "label": market.label, "feeds": market.feeds},
            "routes": self.connections.routes(market, broker),
            "source_checks": {key: source.label for key, source in checks(self).items()},
            "chart_stream": self._chart_status(),
            "order_stream": {"label": broker.label, "state": getattr(broker, "order_stream_state", "off")}
            if self._listeners()["broker"]
            else None,
            "rtpr": self._rtpr and self._rtpr.state,
            "stream": getattr(market, "streaming", None),
            "live_bars": self.live.report(),
            "news_streams": {
                feed.name: feed.news_streaming
                for feed in self.newsroom.feeds
                if hasattr(feed, "news_streaming")
            }
            | {
                name: channels.source.chart_wire.news_status
                for name, channels in self.connections.shared.items()
                if channels.news
            },
            "alpaca_news_stream": getattr(
                self.newsroom.feed("alpaca"), "news_streaming", None
            ),  # older clients
            "broker": broker and {"provider": broker.name, "label": broker.label},
            "account": account_status,
            "robinhood": self.connections.robinhood.status(),
            **{
                name: {role: login.status() for role, login in logins.items()}
                for name, logins in self.connections.oauth.items()
            },
            "llm": self.llm.status(),
            "errors": {**self.research.errors, **self.newsroom.source_errors, **self.connections.problems},
            "queue": [
                {"symbol": symbol, "trigger": wording.say(TRIGGERS.get(job["trigger"], job["trigger"]))}
                for symbol, job in self._waiting().items()
            ],
            "running": sorted(self._running),
            "last_poll": self._last_poll,
            "market_open": is_market_open(),
            "activity": self.store.activity(50),
        }
