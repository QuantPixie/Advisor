"""Decision models: questions with a fixed set of answers, answered with probabilities.

A decision model (TypeSafe Jev, OpenAI's gpt-6-luna, Liquid's d1 models) answers yes-or-no, one-of-several
and scale questions in a fraction of a second and writes no text; ``decision_wire`` says how each provider
is reached. The service asks the one the reader chose before a slower standard model wherever a confident
answer lets that step be skipped or shortened (``USES``); an unsure answer, a timeout or an error leaves the
standard path as it was. This module keeps the name of the first provider it served, and so do the
settings section (``jev``), the team switch and the record of answers (``jev_decisions``).
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import httpx

from . import calibration_policy, decision_cutoffs
from .decision_wire import (
    DEFAULT_PROVIDER,
    PROVIDERS,
    Choice,
    Level,
    decision_usage,
    input_tokens,
    model_id,
    valid_questions,
)
from .decision_wire import answers as read_answers
from .decision_wire import request as wire_request
from .metering import fingerprint
from .roles import may_use_jev

if TYPE_CHECKING:
    from .settings import Settings
    from .store import Store

__all__ = ["Asked", "Choice", "Jev", "Level", "choice", "noul", "score"]

USES = (
    "screen",
    "same_story",
    "expedite",
    "research",
    "sentinel",
    "consistency",
    "plan_basis",
    "event_source",
    "event_match",
    "intraday",
)
OUTCOMES = ("applied", "shadow", "passed", "unavailable")
ENDPOINT = PROVIDERS[DEFAULT_PROVIDER].endpoint
MODEL = PROVIDERS[DEFAULT_PROVIDER].models[0]
JEV = decision_cutoffs.JEV
# Where each provider's key is kept in the ``jev`` section (the environment may supply it instead).
KEY_FIELDS = {"typesafe": "api_key", "openai": "openai_api_key", "liquid": "liquid_api_key"}
TIMEOUT = 4.0  # one deadline for the queue, request and response together
MAX_REQUEST_BYTES = 192 * 1024
MAX_BYTES = 32_768  # response bound
PARALLEL = 8
# These are the legacy choice abstention rules. Provider confidence measures the concentration of
# the distribution, and neither threshold establishes accuracy on the news seen by this service.
MIN_CONFIDENCE, MIN_PROBABILITY = 0.8, 0.9


class Asked(NamedTuple):
    answers: dict[str, Choice | Level | float]
    millis: int
    model: str = JEV  # who answered, as ``provider/model``: cutoffs are read for this one
    tokens: int | None = None  # billed input tokens, where the provider says


def active(section: Any) -> tuple[str, str]:
    """The provider and model in force; a provider or model this service does not know falls back."""
    section = section if isinstance(section, dict) else {}
    provider = section.get("provider")
    provider = provider if provider in PROVIDERS else DEFAULT_PROVIDER
    model = section.get("model")
    return provider, model if model in PROVIDERS[provider].models else PROVIDERS[provider].models[0]


def active_model(section: Any) -> str:
    """``provider/model`` of the decision model in force: what a primary-document watch is signed for."""
    return model_id(*active(section))


def key_of(section: Any, provider: str) -> str:
    field = KEY_FIELDS.get(provider, provider)
    key = section.get(field, "") if isinstance(section, dict) else ""
    return key if isinstance(key, str) and key.isascii() and key.isprintable() and " " not in key else ""


def cutoffs(use: str, asked: Any) -> dict[str, Any]:
    """The cutoffs of the model that gave the answer (``decision_cutoffs``); an answer that does not
    say who gave it is Jev's, the only model there was."""
    return decision_cutoffs.cutoffs(use, getattr(asked, "model", JEV) or JEV)


def choice(instructions: str, criteria: dict[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def noul(instructions: str) -> dict[str, Any]:
    return {"type": "noul", "instructions": instructions}


def score(instructions: str, levels: list[str]) -> dict[str, Any]:
    return {"type": "score", "instructions": instructions, "criteria": levels}


def note_skip(jev: Any, use: str, reason: str) -> None:
    """Count one time a use that is switched on was not asked, and why (``Jev.skipped``).

    For the callers that decide not to ask. It only counts: no judge, a use that is off, a judge that
    cannot say so and one that fails to all leave the caller's work exactly as it was.
    """
    with suppress(Exception):
        if jev is not None and jev.mode(use) != "off":
            jev.skipped(use, reason)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _confident(asked: Asked | None, task: str) -> str | None:
    answer = asked.answers[task] if asked else None
    if (
        isinstance(answer, Choice)
        and answer.probability >= MIN_PROBABILITY
        and answer.confidence >= MIN_CONFIDENCE
    ):
        return answer.choice
    return None


class Jev:
    """The decision model the reader chose, asked on behalf of the uses that are switched on."""

    def __init__(self, client: httpx.AsyncClient, settings: Settings, store: Store | None = None) -> None:
        self._http = client
        self._settings = settings
        self._store = store
        self._slots = asyncio.Semaphore(PARALLEL)
        self.closed = False  # the demo asks no model at all, a decision model included

    @property
    def provider(self) -> str:
        return active(self._settings["jev"])[0]

    @property
    def model(self) -> str:
        return active(self._settings["jev"])[1]

    @property
    def model_id(self) -> str:
        return model_id(self.provider, self.model)

    def has_key(self, provider: str | None = None) -> bool:
        return bool(self._key(provider))

    @property
    def enabled(self) -> bool:
        return not self.closed and self._settings["jev"]["enabled"] is True and self.has_key()

    def _key(self, provider: str | None = None) -> str:
        return key_of(self._settings["jev"], provider or self.provider)

    def _team(self) -> dict | None:
        """What the roles may do; a role switched off from decision models has its uses off (``roles.py``)."""
        try:
            return self._settings["team"]
        except (KeyError, TypeError):
            return None

    def calibrated(self, use: str, model: str | None = None) -> bool:
        """Whether the model may run ``use`` for real (``decision_cutoffs``); trial is always allowed."""
        named = model or self.model_id
        return decision_cutoffs.calibrated(use, named) or bool(self.released(use, named))

    def released(self, use: str, model: str) -> str | None:
        """A local approval is bound to the exact validated policy and this dashboard."""
        if self._store is not None and use in decision_cutoffs.GATED:
            try:
                policy = calibration_policy.version(use, model, self._settings)
                return self._store.calibration_release(model, use, policy)
            except Exception:
                return None  # A missing or unreadable approval must never skip a task.
        return None

    def skipped(self, use: str, reason: str) -> None:
        if self._store is not None and use in USES:
            try:
                self._store.decision_skipped(self.model_id, use, reason)
            except Exception:
                pass  # Diagnostics must never stop standard analysis.

    async def replay(self, use: str, model: str, state: dict, questions: dict) -> Asked | None:
        """Isolated, metered evaluation. Only preconstructed historical inputs reach this method."""
        provider, _, name = model.partition("/")
        if (
            use not in decision_cutoffs.GATED
            or not self.enabled
            or not may_use_jev(self._team(), use)
            or provider not in PROVIDERS
            or name not in PROVIDERS[provider].models
        ):
            return None
        return await self._request(
            state, questions, provider=provider, model=name, use="calibration", replay_use=use
        )

    def chosen(self, use: str) -> Literal["on", "shadow", "off"]:
        """The reader's choice for one use, before the switches and the calibration have their say."""
        uses = self._settings["jev"].get("uses", {})
        mode = (
            uses.get(use, "off" if use in ("plan_basis", "intraday") else "on")
            if isinstance(uses, dict)
            else "off"
        )
        if use == "plan_basis":
            return "shadow" if mode == "shadow" else "off"
        return mode if mode in ("on", "shadow") else "off"

    def mode(self, use: str) -> Literal["on", "shadow", "off"]:
        if use not in USES or not self.enabled or not may_use_jev(self._team(), use):
            return "off"
        mode = self.chosen(use)
        # Run for real only where this model's cutoffs were set on this dashboard's own news.
        return "shadow" if mode == "on" and not self.calibrated(use) else mode

    async def intraday(self, state: dict, questions: dict, *, historical: bool) -> Asked | None:
        if self.mode("intraday") != "on":
            return None
        # A replay has a separate meter and never affects production decisions or calibration.
        return await self._request(
            state, questions, use="intraday_replay" if historical else "intraday", replay_use="intraday"
        )

    async def ask(
        self, use: str, state: dict | str, questions: dict[str, dict], *, reserve=None
    ) -> Asked | None:
        if self.mode(use) == "off":
            return None
        return await self._request(state, questions, use=use, reserve=reserve)

    def record(
        self,
        use: str,
        outcome: str,
        *,
        asked: Asked | None = None,
        news_id: int | None = None,
        symbol: str = "",
        note: str = "",
    ) -> None:
        if self._store is None or use not in USES or outcome not in OUTCOMES:
            return
        try:
            answers = {}
            if asked is not None:
                for identifier, answer in asked.answers.items():
                    if isinstance(answer, Choice):
                        answers[identifier] = {
                            "c": answer.choice,
                            "p": round(answer.probability, 3),
                            "k": round(answer.confidence, 3),
                        }
                    elif isinstance(answer, Level):
                        answers[identifier] = {"s": round(answer.score, 3), "k": round(answer.confidence, 3)}
                    else:
                        answers[identifier] = round(answer, 3)
            self._store.add_jev_decision(
                use,
                outcome,
                news_id=news_id,
                symbol=symbol,
                millis=asked.millis if asked is not None else None,
                answers=json.dumps(answers, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                note=note,
                model=asked.model if asked is not None else self.model_id,
            )
        except Exception:
            # Accounting is best effort and must never change the original flow.
            return

    async def probe(
        self, provider: str | None = None, model: str | None = None, key: str | None = None
    ) -> bool:
        """Test a key with a fixed public example, even before decisions are switched on: the saved one,
        or ``key`` for this one question only (it is not kept, so trying a key replaces nothing)."""
        asked = await self._request(
            {"message": "My parcel arrived damaged; I would like to return it for a refund."},
            {
                "probe": choice(
                    "Which department should handle the message?",
                    {"returns": "A return, refund or exchange.", "tracking": "Checking a parcel's location."},
                )
            },
            probe=True,
            provider=provider,
            model=model,
            key=key,
        )
        return _confident(asked, "probe") == "returns"

    async def choose(self, *, task: str, state: dict, question: str, choices: dict[str, str]) -> str | None:
        """Return one confident, validated choice, or defer to the caller's ordinary judgment."""
        if not state:
            return None
        return _confident(await self._request(state, {task: choice(question, choices)}, use=task), task)

    async def _request(
        self,
        state: dict | str,
        questions: dict[str, dict],
        *,
        probe: bool = False,
        provider: str | None = None,
        model: str | None = None,
        key: str | None = None,
        use: str = "",
        replay_use: str = "",
        reserve=None,
    ) -> Asked | None:
        if self.closed:
            return None
        config = self._settings["jev"]
        provider = provider if provider in PROVIDERS else self.provider
        if model not in PROVIDERS[provider].models:
            model = self.model if provider == self.provider else PROVIDERS[provider].models[0]
        key = key_of({"key": key}, "key") if probe and key else self._key(provider)
        if not key or (not probe and not self.enabled):
            return None
        if not isinstance(state, (dict, str)) or not isinstance(questions, dict) or not questions:
            return None
        uses = config.get("uses")
        snapshot = config | {"uses": dict(uses) if isinstance(uses, dict) else uses}

        def unchanged() -> bool:
            current = self._settings["jev"]
            if replay_use and not may_use_jev(self._team(), replay_use):
                return False
            return current is config and (current | {"uses": current.get("uses")}) == snapshot

        start = time.monotonic()
        sent: dict[str, Any] = {}  # once the request has left: what to put on the record
        try:
            async with asyncio.timeout(TIMEOUT):
                if not valid_questions(questions):
                    return None
                body = json.dumps(
                    wire_request(provider, model, state, questions),
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > MAX_REQUEST_BYTES:
                    return None  # never discard part of the evidence to make it fit
                async with self._slots:
                    if not unchanged():
                        return None
                    if reserve is not None and (
                        self.mode(use) == "off" or not reserve(model_id(provider, model), len(body))
                    ):
                        return None
                    sent.update(model=model_id(provider, model), state="failed", provider=provider)
                    content = await self._exchange(PROVIDERS[provider].endpoint, key, body)
                    if content is None:
                        return None
                    sent["state"] = "ok"  # answered; what follows is this service's to decide
                    if not unchanged():
                        return None
                    data = json.loads(content, object_pairs_hook=_unique)
                    sent.update(decision_usage(provider, data))
                    answers = read_answers(provider, data, questions)
                    elapsed = time.monotonic() - start
                    if answers is None or elapsed >= TIMEOUT:
                        sent["state"] = "failed" if answers is None else "timeout"
                        return None
                    return Asked(answers, int(elapsed * 1000), model_id(provider, model), input_tokens(data))
        except TimeoutError:
            sent["state"] = "timeout" if sent else ""
            return None
        except Exception:
            # No retry here: even an unanswered call may have been billed. Do not log state or keys.
            sent["state"] = "failed" if sent else ""
            return None
        finally:
            if sent.get("state"):
                task = "decision:probe" if probe else f"decision:{use}" if use else "decision"
                self._spent(sent, task, time.monotonic() - start, questions)

    def _spent(self, sent: dict[str, Any], task: str, seconds: float, questions: dict) -> None:
        """One request that left for a decision model, on the record with the input it was billed for."""
        if self._store is None:
            return
        try:
            self._store.add_model_call(
                sent
                | {
                    "task": task,
                    "backend": "decision",
                    "kind": "decision",
                    "channel": "api",
                    "seconds": round(seconds, 3),
                    "served_model": sent["model"],
                    "prompt_hash": fingerprint(questions),
                    "schema_hash": fingerprint([q["type"] for q in questions.values()]),
                }
            )
        except Exception:
            return  # accounting is best effort and must never change the original flow

    async def _exchange(self, endpoint: str, key: str, body: bytes) -> bytearray | None:
        # Sending a standalone Request avoids inheriting client cookies, headers and authentication.
        request = httpx.Request(
            "POST",
            endpoint,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            },
            content=body,
        )
        response = await self._http.send(request, auth=None, follow_redirects=False, stream=True)
        try:
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                return None
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > MAX_BYTES:
                    return None
                content.extend(chunk)
            return content
        finally:
            await response.aclose()
