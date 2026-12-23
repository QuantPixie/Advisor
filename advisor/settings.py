"""Runtime settings: code defaults, overlaid by environment variables, overlaid by the dashboard.

Sections are plain dictionaries so the Settings page can render and save them without a
bespoke endpoint per field. Only values that differ from the defaults are persisted, so a
later change to ``.env`` or to a code default still reaches every key the user never touched.
Secrets are masked on the way out and ignored on the way back in when the client echoes the mask.
"""

from __future__ import annotations

import copy
import math
import os
from typing import Any

from . import calibration_policy, roles, tuning, wording
from .connections import (
    SECRET_FIELDS,
    credential_defaults,
    news_poll_defaults,
    news_switch_defaults,
    switch_defaults,
)
from .jev import USES, active_model, key_of
from .llm import AUTO_BACKUP, AUTO_BACKUP_TASKS, TASKS
from .prompts import CONSULT_DEFAULT, SYSTEM
from .store import Store
from .wording import SOURCE

MASK = "••••"

LEGACY_NEWS_POLL = "news_poll_seconds"
SPLIT_NEWS_POLLS = ("google_news_poll_seconds", "sec_filings_poll_seconds")

DEFAULTS: dict[str, dict[str, Any]] = {
    "tuning": tuning.DEFAULTS,
    "sources": {
        # Whose prices are shown when more than one market source is connected, and what each
        # source asks for to be read (``connections.PROVIDERS``).
        "market": "alpaca",
        "market_pinned": False,  # legacy automatic choice until the reader explicitly selects a source
        "history": "",  # daily, weekly, monthly and comparison series follow the stock source
        "intraday": "",  # minute and hourly history follow history
        "chart_stream": "",  # follow the existing trade stream, "off", or opt into a named feed
        "options": "",  # empty: use the stock source for options research too
        "movers": "",
        **switch_defaults("calendar"),
        "rtpr_push": False,  # opening a second socket would disconnect the reader's other client
        # An enabled RTPR feed is a news source like the others: filed, triaged and analysed. The
        # reader answers for what their licence allows, and may switch this off to read privately.
        "rtpr_pipeline": True,
        **switch_defaults("shared_news_push", suffix="news_push"),
        **credential_defaults("market"),
        "google_news": True,
        "sec_filings": True,
        "sec_user_agent": "QuantPixie-Advisor/1.0 (self-hosted research tool)",
        "google_news_poll_seconds": 180,
        "sec_filings_poll_seconds": 180,
        **news_poll_defaults(),  # each polled news source on a clock of its own
        **news_switch_defaults(),  # news that costs a counted plan its requests: read once switched on
        "quote_poll_seconds": 300,
        "backfill_days": 30,
    },
    # The brokerage account that is read and traded in: whose it is, and credentials of its own,
    # so that the keys which read prices need not be keys that can trade. Blank: no account.
    "broker": {
        "provider": "",
        **credential_defaults("broker"),
        **switch_defaults("order_stream"),
    },
    "llm": {
        "concurrency": 2,  # full analyses side by side; triage and consolidation have lanes of their own
        # port 0: ask opencodex, or use the standalone default. harness: what drives the models through
        # it (``opencodex.HARNESSES``): Codex through its Python SDK, or Claude Code to fall back on.
        "opencodex": {"mode": "shared", "port": 0, "harness": "codex"},
        # Model and effort per task on the opencodex channel; empty means "choose for me".
        "tasks": {task: {"model": "", "effort": ""} for task in TASKS},
        # A replay's blind review has two readers: the task's own model above, and this one beside it.
        "second_reviewer": "",
        # An explicit empty string disables automatic failover and survives a settings round trip.
        "fallbacks": {task: AUTO_BACKUP if task in AUTO_BACKUP_TASKS else "" for task in TASKS},
        "fallback_efforts": dict.fromkeys(TASKS, ""),
        # Stronger models an advised task may consult; no models: choose for me. ``when``: how readily
        # a judgment about a stock asks them (``prompts.CONSULT_WHEN``).
        "advisors": {"enabled": True, "models": [], "effort": "high", "when": CONSULT_DEFAULT},
    },
    # Decision models (``jev.py``; the section keeps the name of the first provider). One provider and
    # model at a time, each provider with a key of its own (blank model: the provider's default). Each
    # use: "on", "shadow" (asked and recorded, nothing changes) or "off"; a use whose cutoffs were not
    # set for the model in force runs only in trial (``decision_cutoffs``). Reusing research could not be
    # replayed against history, which kept no memos: it records what it would do until it is checked.
    "jev": {
        "enabled": False,
        "provider": "typesafe",
        "model": "",
        "api_key": "",  # TypeSafe's
        "openai_api_key": "",
        "liquid_api_key": "",
        "uses": {use: "on" for use in USES} | {"research": "shadow", "plan_basis": "off", "intraday": "off"},
    },
    "analysis": {
        "deep_threshold": 60,  # triage importance that earns a full analysis
        "debounce_seconds": 90,  # let coverage of one event accumulate before analysing
        "fresh_hours": 36,  # older news is archived, never auto-analysed
        "daily_deep_limit": 60,  # hard ceiling on full analyses per day
        "review_days": 7,  # re-examine a quiet stock this often; 0 disables
        "anomaly_move_pct": 6.0,  # unexplained daily move that triggers an analysis
        "anomaly_volume_ratio": 3.0,
        "web_research": True,  # let the analyst search the web first, where the model channel can
        # Fresh news is first weighed against the plan in force; only what bears on it is analysed in full.
        "weigh_news": True,
        "dossier_notes": 16,  # background notes carried into an analysis before they are consolidated
        # Whether the analyst is given the wider evidence (quarter-by-quarter trends, peers, sector,
        # market, the stock's own large moves). Off: measured, shown and kept all the same, not given.
        "wider_evidence": True,
        "comparison_research": True,
    },
    "alerts": {
        "min_importance": 60,
        "urgent_importance": 85,
        "cooldown_minutes": 30,
        "quiet_enabled": False,
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "timezone": "America/New_York",
        "daily_model_budget_usd": 0.0,  # per New York calendar day
        "pause_routine": False,
        "digest_times": ["08:30", "16:30"],
    },
    "plan": {
        # When the reader can look at the market and act by hand. Plans are written to fit it, and
        # what needs them is gathered for those moments instead of interrupting the rest of the day.
        "availability": "scheduled",  # "anytime", or "scheduled": only on the days and at the time below
        "act_days": ["mon", "tue", "wed", "thu", "fri"],
        "act_time": "15:30",  # in the alerts timezone
        # What happens at a plan's key dates: a reminder ahead of time, a judgment when the moment
        # comes (by an indicator where the question has one, else by the model), or both.
        "checkpoint_mode": "both",  # "remind" | "judge" | "both"
        "judge_by": "auto",  # "auto" | "indicators" | "agent"
        "lead_minutes": 15,
        "break_quiet_hours": True,  # a step that needs the reader now is worth interrupting them for
        # The most of the account one stock may cost when its plan's stop is reached. A holding that
        # would cost more is said to be over budget, and its plan must say how the risk comes down.
        "risk_budget_pct": 5.0,
        # The most of the account one stock may be where its plan has a stop to end the loss: for the
        # soundest company, less down the grades, and never more than the budget above allows at the
        # stop. Without a stop the rule's own table stands, which is what 10 here comes to.
        "position_max_pct": 20.0,
    },
    "events": {
        "enabled": False,  # no extra polling, prompts or cash before opting in
        "automatic": True,
        "paid": False,
        "daily_cents": 500,
        "brave_api_key": "",
        "native_search": False,  # only a subscription that includes its own web tool
    },
    "trading": {
        "enabled": False,  # the reader must switch this on, and only once a password protects the dashboard
        "max_order_pct": 25.0,  # largest single buy, as a share of account equity: a guard against typos
        # Orders confirmed in advance for one step of a plan, sent when that step comes due. Off
        # until the reader asks for it; a conclusion reached by the model may fire one only if they
        # say so as well, since a model can be wrong or be talked into an answer by what it reads.
        "standing": False,
        "standing_on_model": False,
        "standing_on_source": False,  # a primary document's quick reading may send an order signed for it
        # A pushed press-release headline alone may do so too, where the reader signed for that: it
        # has no body to be proved by, so it is a switch of its own on top of the one above.
        "standing_on_wire": False,
        "standing_on_media": False,  # two independently sourced full reports, signed per event
        # Who gives that quick reading (``event_watch.SOURCE_JUDGES``): a watch is signed for one, and
        # choosing another ends the watches signed for the first. A second reader may read beside it, for
        # the record only (``source_shadow``, blank: none): what it finds is compared and never acted on.
        "source_judge": "jev",
        "source_shadow": "",
        "standing_days": 14,  # how long one waits for its step, unless the reader says otherwise
        # The night session (20:00 to 4:00 in New York), where the broker takes its extended-hours
        # orders then as well. Off until the reader asks for it: switched on, an order confirmed in
        # advance for the hours around the session is sent at night too when its price comes there -
        # those on file already as well as those confirmed from then on, which is what the switch
        # says before it is thrown. Another account is another question (``Engine._account_changed``).
        "overnight": False,
        # Orders in listed options, each confirmed at the moment like any other. Off until the reader
        # asks for it: an option is a different instrument, and the switch for shares does not cover it.
        "options": False,
    },
    # Who reads the dashboard and its alerts. The language is kept here and not in the browser: what
    # the service writes for the reader (a label, an alert) is written in it too (``wording.py``).
    # What each role of the team may do (``roles.py``): switches that only ever narrow a task.
    "team": roles.defaults(),
    "reader": {"language": SOURCE},
    "channels": {},  # filled from notify.CHANNELS so each channel owns its own fields
    # The reader's own wording of each prompt and the text of ours it was written against, as
    # ``prompts.revised`` hands them over; blank: ours. Changed on the Models page, one at a time.
    "prompts": {name: {"text": "", "base": ""} for name in SYSTEM},
}

ENV_OVERRIDES: dict[tuple[str, str], str] = {
    # Namespace credentials by role. A key used for an unrelated experiment in the
    # same environment must not silently start a subscription or open an account.
    **{("sources", key): f"ADVISOR_SOURCE_{key.upper()}" for key in credential_defaults("market")},
    **{("broker", key): f"ADVISOR_BROKER_{key.upper()}" for key in credential_defaults("broker")},
    ("sources", "market"): "MARKET_SOURCE",
    ("sources", "alpaca_key_id"): "ALPACA_API_KEY_ID",
    ("sources", "alpaca_secret_key"): "ALPACA_API_SECRET_KEY",
    ("sources", "rtpr_api_key"): "RTPR_API_KEY",
    ("broker", "provider"): "BROKER",
    ("broker", "alpaca_key_id"): "ALPACA_TRADING_KEY_ID",
    ("broker", "alpaca_secret_key"): "ALPACA_TRADING_SECRET_KEY",
    ("sources", "sec_user_agent"): "SEC_USER_AGENT",
    ("events", "brave_api_key"): "ADVISOR_BRAVE_API_KEY",
    ("jev", "api_key"): "TYPESAFE_API_KEY",
    ("jev", "openai_api_key"): "OPENAI_API_KEY",
    ("jev", "liquid_api_key"): "LIQUID_API_KEY",
    ("reader", "language"): "ADVISOR_LANGUAGE",  # not LANGUAGE, which the system's own tools go by
}

# All the demo takes from the environment: how the reader is spoken to and how the SEC is. Every account
# and key belongs to the real service.
DEMO_OVERRIDES = {("reader", "language"), ("sources", "sec_user_agent")}

SECRET_KEYS = SECRET_FIELDS | {
    "api_key",
    "openai_api_key",
    "liquid_api_key",
    "brave_api_key",
    "password",
    "bot_token",
    "device_key",
    "send_key",
    "webhook_url",
}


def mask(value: str) -> str:
    """A hint that a secret is on file: its last characters, unless they are only a PEM block's frame."""
    return (
        "" if not value else MASK + (value[-4:] if len(value) >= 12 and not value.endswith("-----") else "")
    )


def news_poll_seconds(value: Any) -> int | None:
    """Parse whole seconds exactly and keep the number safe for the browser to round-trip."""
    if isinstance(value, str):
        digits = value.strip()
        if not digits.isascii() or not digits.isdecimal() or len(digits) > 16:
            return None
        value = int(digits)
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively overlay ``patch`` on ``base``, keeping only keys ``base`` already defines."""
    merged = dict(base)
    for key, value in patch.items():
        if key not in base:
            continue
        default = base[key]
        if isinstance(default, dict):
            if isinstance(value, dict):
                merged[key] = _merge(default, value)
        elif isinstance(value, str) and value.startswith(MASK):
            continue  # the client echoed a masked secret back; keep the stored one
        elif isinstance(default, bool):
            if isinstance(value, bool):  # "false" is a string, and a non-empty string is truthy
                merged[key] = value
        elif isinstance(default, int | float):
            try:
                number = type(default)(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number):  # NaN compares false with everything: a limit that limits nothing
                merged[key] = number
        elif isinstance(default, list):
            if isinstance(value, list):
                merged[key] = value
        else:
            merged[key] = value.strip() if isinstance(value, str) else value
    return merged


def _overrides(values: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """The part of ``values`` that differs from ``defaults``; this is all that gets stored."""
    changed: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, dict):
            nested = _overrides(value, defaults.get(key, {}))
            if nested:
                changed[key] = nested
        elif value != defaults.get(key):
            changed[key] = value
    return changed


def _masked(node: Any, key: str = "") -> Any:
    if isinstance(node, dict):
        return {name: _masked(child, name) for name, child in node.items()}
    return mask(node) if key in SECRET_KEYS and isinstance(node, str) else node


class Settings:
    def __init__(
        self,
        store: Store,
        channel_defaults: dict[str, dict[str, Any]] | None = None,
        *,
        demo: bool = False,
    ) -> None:
        self._store = store
        self._defaults = copy.deepcopy(DEFAULTS)
        self._defaults["channels"] = copy.deepcopy(channel_defaults or {})
        for (section, key), variable in ENV_OVERRIDES.items():
            if demo and (section, key) not in DEMO_OVERRIDES:
                continue
            if os.environ.get(variable, "").strip():
                self._defaults[section][key] = os.environ[variable].strip()
        if self._defaults["sources"]["market"] == "off":
            self._defaults["sources"]["market_pinned"] = True
        saved = store.load_settings()
        # Retain obsolete settings on disk for rollback without using or exposing them.
        self._legacy_llm = {
            key: value
            for key, value in saved.get("llm", {}).items()
            if key in {"backend", "api_key", "base_url", "fast_model", "deep_model"}
        }
        sources = saved.get("sources", {})
        had_legacy_poll = LEGACY_NEWS_POLL in sources
        legacy = news_poll_seconds(sources.pop(LEGACY_NEWS_POLL, None))
        for key in SPLIT_NEWS_POLLS:
            seconds = news_poll_seconds(sources.pop(key, None)) or legacy
            if seconds is not None:
                sources[key] = seconds
        self._values = {
            section: _merge(defaults, saved.get(section, {})) for section, defaults in self._defaults.items()
        }
        if had_legacy_poll:
            # Remove the old fallback permanently so resetting either field cannot revive it.
            for key in SPLIT_NEWS_POLLS:
                if sources.get(key) == self._defaults["sources"][key]:
                    sources.pop(key)
            store.save_settings("sources", sources)
        if "broker" not in saved:
            # The first start since the account got credentials of its own. Until now the keys that
            # read prices were the account's too, so they are carried over once; after that the two
            # are changed separately. Saving the section, even empty, is what makes this happen once.
            carried = {key: sources.get(key) for key in ("alpaca_key_id", "alpaca_secret_key")}
            migrating = all(carried.values()) and not any(
                self._values["broker"][key] for key in ("provider", *credential_defaults("broker"))
            )
            self.update({"broker": {"provider": "alpaca", **carried} if migrating else {}})
            if migrating:
                # Written before the engine puts the reader's language in force, so it does that first.
                wording.use(self._values["reader"]["language"])
                store.log(
                    "system",
                    wording.say(
                        "行情数据和券商账户现在各有各的密钥：原来那组 Alpaca 密钥已同时用于两处，"
                        "可以在设置里分别修改"
                    ),
                )

    def __getitem__(self, section: str) -> dict[str, Any]:
        return self._values[section]

    def public(self) -> dict[str, Any]:
        """Everything the Settings page needs, with secrets reduced to a hint."""
        public = _masked(self._values)
        public["llm"]["backend"] = "opencodex"
        sources = public["sources"]
        sources[LEGACY_NEWS_POLL] = sources["google_news_poll_seconds"]
        return public

    def update(self, patch: dict[str, Any]) -> None:
        if "tuning" in patch:
            patch = patch | {"tuning": tuning.patch(self._values["tuning"], patch["tuning"])}
        for section, values in patch.items():
            if section in self._values and isinstance(values, dict):
                if section == "sources":
                    values = dict(values)
                    legacy = news_poll_seconds(values.pop(LEGACY_NEWS_POLL, None))
                    if (
                        legacy is not None
                        and not any(key in values for key in SPLIT_NEWS_POLLS)
                        and legacy != self._values[section]["google_news_poll_seconds"]
                    ):
                        # A change from an old client still sets the former shared cadence.
                        # A full-section echo must not overwrite independent settings.
                        values.update(dict.fromkeys(SPLIT_NEWS_POLLS, legacy))
                    for key in SPLIT_NEWS_POLLS:
                        if key in values:
                            seconds = news_poll_seconds(values.pop(key))
                            if seconds is not None:
                                values[key] = seconds
                updated = _merge(self._values[section], values)
                overrides = _overrides(updated, self._defaults[section])
                if section in {"jev", "team", "analysis", "tuning"}:
                    # An approval that was taken out of use must not revive on a later switch back.
                    with self._store.transaction():
                        self._retire_calibrations(self._values | {section: updated})
                        self._store.save_settings(section, overrides)
                else:
                    self._store.save_settings(
                        section, self._legacy_llm | overrides if section == "llm" else overrides
                    )
                self._values[section] = updated

    def _retire_calibrations(self, settings: dict) -> None:
        config = settings["jev"]
        for run in self._store.calibration_releases():
            use = run["use"]
            if (
                config["enabled"] is not True
                or not key_of(config, config["provider"])
                or config["uses"].get(use) != "on"
                or run["model"] != active_model(config)
                or not roles.may_use_jev(settings["team"], use)
                or run["version"] != calibration_policy.version(use, run["model"], settings)
            ):
                self._store.calibration_issue(run, False)

    def community_prompts(self, patch: dict, undo: dict | None, message: str) -> None:
        """Commit only validated prompt versions and their single undo record before publishing either."""
        updated = self._values["prompts"] | patch
        with self._store.transaction():
            self._store.save_settings("prompts", _overrides(updated, self._defaults["prompts"]))
            self._store.set_community_undo(undo)
            self._store.log("system", message)
        self._values["prompts"] = updated

    def set_calibration(self, run: dict, activate: bool) -> None:
        """Commit the report and mode together before changing the in-memory setting."""
        patch = {"uses": {run["use"]: "on" if activate else "shadow"}}
        updated = _merge(self._values["jev"], patch)
        with self._store.transaction():
            self._store.calibration_issue(run, activate)
            self._store.save_settings("jev", _overrides(updated, self._defaults["jev"]))
        self._values["jev"] = updated
