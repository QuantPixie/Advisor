"""Independent, one-shot standard-model reviews of frozen historical evidence.

The calibration controller owns the confirmation, case selection and call count.
Neither review runs a live task. Both see only the title and evidence shown to a
blind reader, in separate conversations with no tools or model-selected routing.
Which two models read it is the reader's choice, from two makers (``llm.reviewers``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, NamedTuple
from uuid import uuid4

import httpx

from . import consult, metering, model_options, pricing, wording
from .llm import LLM, direct_effort, direct_failure, direct_subscription, reviewers, reviewers_problem
from .opencodex import PROXY_TOKEN, OpencodexError
from .settings import Settings
from .store import Store

log = logging.getLogger("advisor")
TASK = "calibration_judge"
MAX_OUTPUT = 1024  # for the verdict itself, at an effort that reasons little (``model_options.output_room``)
SECONDS = 90
RULES = {
    "same_story": (
        "May the new report be skipped as a retelling of the earlier report? First check the specific "
        "event; the same company or topic is not enough. Allow it only when the event is the same and there "
        "is no new material fact. A result, a decision, an official confirmation or denial, a figure that "
        "changes the scale of the event, and a new party are all material developments. Tell an advance "
        "notice from the actual result. A mere translation, commentary or market reaction is not a new fact."
    ),
    "research": (
        "May the earlier research memo be reused as it is? Allow it only when verified evidence covers "
        "every key fact in the new report. Check the times, figures, documents and parties one by one. "
        "Unverified items and what the last analysis said cannot serve as verification."
    ),
    "expedite": (
        "May routine screening be bypassed and a full analysis started at once? Allow it only for a "
        "specific company event that was newly disclosed after the last analysis, has a clear source and "
        "has a major impact, for example a change in guidance, a restatement of results, a signed merger or "
        "acquisition agreement, or a regulatory ruling. Never allow it for commentary, speculation or old "
        "news retold."
    ),
}
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["allow", "deny", "uncertain"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}


# What the test on the Models page asks about. Nothing in it is a real company or a real report.
SAMPLE = {
    "title": "Demo Corp raises full-year revenue guidance",
    "detail": "New report\nDemo Corp raises full-year revenue guidance to $4.2B from $4.0B.\n"
    "Earlier report\nDemo Corp says it will publish results on Thursday.",
}


class Selection(NamedTuple):
    """Everything a review is bound to. No panel: nothing may be asked."""

    base: str = ""
    panel: tuple[str, ...] = ()
    effort: str = ""
    prompt: str = ""
    stamp: str = ""
    metered: bool = False

    @property
    def room(self) -> int:
        return model_options.output_room(MAX_OUTPUT, self.effort)

    def request(self, model: str, title: str, detail: str) -> dict:
        evidence = json.dumps({"title": title, "detail": detail}, ensure_ascii=False)
        body = consult._request(model, self.prompt, evidence, self.effort)
        body.setdefault("text", {})["format"] = {
            "type": "json_schema",
            "name": TASK,
            "strict": True,
            "schema": SCHEMA,
        }
        return body | {"max_output_tokens": self.room, "tools": []}


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _verdict(body: dict, model: str) -> dict:
    if body.get("model") not in model_options.answers_to(model):
        return {"error": "model"}
    if body.get("status") != "completed" or body.get("error"):
        return {"error": "invalid"}
    messages = [item for item in body["output"] if item["type"] != "reasoning"]
    if (
        len(messages) != 1
        or messages[0]["type"] != "message"
        or messages[0].get("status", "completed") != "completed"
        or messages[0].get("role", "assistant") != "assistant"
    ):
        return {"error": "invalid"}
    (part,) = messages[0]["content"]
    if part["type"] != "output_text":
        return {"error": "invalid"}
    answer = json.loads(part["text"], object_pairs_hook=_unique)
    if not isinstance(answer, dict) or set(answer) != {"verdict", "reason"}:
        return {"error": "invalid"}
    reason = answer["reason"]
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 240:
        return {"error": "invalid"}
    reason.encode("utf-8")  # Reject unpaired surrogates before storing or rendering.
    allow = {"allow": True, "deny": False, "uncertain": None}[answer["verdict"]]
    return {"allow": allow, "reason": reason.strip(), "error": ""}


class Judges:
    def __init__(self, llm: LLM, settings: Settings, store: Store):
        self.llm, self.settings, self.store = llm, settings, store

    async def _selection(self, use: str) -> Selection:
        if use not in RULES:
            return Selection()
        config = self.settings["llm"]
        proxy = getattr(self.llm, "opencodex", None)
        if proxy is None:
            return Selection()
        try:
            # models() caches the catalogue for up to a minute. Recheck identity before sending.
            rows = await proxy.models()
            panel = reviewers(config, rows)
            if not all(panel) or reviewers_problem(*panel):
                return Selection()
            base = await proxy.ensure()
        except (OpencodexError, httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
            return Selection()
        if (
            config is not self.settings["llm"]
            or not isinstance(base, str)
            or not re.fullmatch(r"http://127\.0\.0\.1:\d+", base)
        ):
            return Selection()
        effort = direct_effort(TASK, panel, config)
        prompt = self.llm.told(TASK) + "\n\n" + RULES[use]
        # What is confirmed is how a case is judged, whatever language its reason is written in.
        judged = self.llm.told(TASK, language=False) + "\n\n" + RULES[use]
        routes = {model: [model] for model in panel}
        # Part of what is confirmed: a subscription that turns metered afterwards is not asked.
        metered = sorted(row["id"] for row in rows if row["id"] in panel and not direct_subscription(row))
        return Selection(
            base,
            tuple(panel),
            effort,
            prompt,
            metering.fingerprint([use, config["opencodex"], base, routes, judged, effort, *metered]),
            bool(metered),
        )

    async def preview(self, use: str, cases: list[dict]) -> dict:
        """Estimate uncached API equivalents for every possible call, including its output budget."""
        chosen = await self._selection(use)
        tokens, cost = 0, 0.0
        for model in chosen.panel:
            for case in cases:
                body = chosen.request(model, case["title"], case["detail"])
                estimate = (len(json.dumps(body, ensure_ascii=False).encode()) + 2) // 3
                tokens += estimate + chosen.room
                price = pricing.cost(model, estimate, chosen.room, 0, 0)
                cost = cost + price if cost is not None and price is not None else None
        return {
            "models": list(chosen.panel),
            "routes": [[model] for model in chosen.panel],
            "metered": chosen.metered,
            "stamp": chosen.stamp,
            "calls": len(chosen.panel) * len(cases),
            "tokens": tokens,
            "usd": cost if chosen.panel else None,
            "max_output_tokens": chosen.room,
        }

    async def probe(self) -> dict[str, Any]:
        """One made-up case to both reviewers, each in its own conversation, down the path a review takes."""
        chosen = await self._selection("same_story")
        if not chosen.panel:
            return {"ok": False, "detail": direct_failure("", "changed", SECONDS)}
        started = time.monotonic()

        async def one(model: str) -> tuple[str, str, float]:
            vote = await self.ask(model, "same_story", **SAMPLE, stamp=chosen.stamp)
            return model, vote["error"], time.monotonic() - started

        votes = await asyncio.gather(*(one(model) for model in chosen.panel))
        failed = [direct_failure(model, error, SECONDS) for model, error, _ in votes if error]
        answered = wording.joined(
            wording.say("{model} {seconds} 秒", model=model, seconds=f"{seconds:.1f}")
            for model, _, seconds in votes
        )
        return {
            "ok": not failed,
            "model": wording.joined(chosen.panel),
            "seconds": round(max(seconds for *_, seconds in votes), 1),
            "detail": " ".join(failed) or wording.say("可用：{answered}。", answered=answered),
        }

    async def ask(self, model: str, use: str, title: str, detail: str, *, stamp: str) -> dict:
        result = {"model": model, "allow": None, "reason": "", "tokens": 0, "error": "unavailable"}
        # Resolving the local panel can yield to a settings update. Recheck at dispatch.
        frozen = {k: self.settings[k] for k in ("jev", "team", "analysis", "tuning", "llm", "prompts")}
        chosen = await self._selection(use)
        if not chosen.panel:
            return result
        if chosen.stamp != stamp or model not in chosen.panel:
            return result | {"error": "changed"}
        request = chosen.request(model, title, detail)
        conversation = str(uuid4())
        headers = {"Authorization": f"Bearer {PROXY_TOKEN}", "session_id": conversation}
        receipt: dict[str, Any] = {
            "task": TASK,
            "model": model,
            "backend": "opencodex",
            "conversation": conversation,
            "effort": chosen.effort,
            "verbosity": request["text"].get("verbosity", ""),
            "state": "failed",
            "search": False,
            "attachments": False,
            "prompt_hash": metering.fingerprint(chosen.prompt),
            "tools_hash": metering.fingerprint([]),
            "schema_hash": metering.fingerprint(SCHEMA),
        }
        started = time.monotonic()
        try:
            async with (
                asyncio.timeout(SECONDS),
                httpx.AsyncClient(timeout=SECONDS, follow_redirects=False, trust_env=False) as client,
            ):
                if any(self.settings[k] is not value for k, value in frozen.items()):
                    receipt["error"] = result["error"] = "changed"
                    return result
                response = await client.post(chosen.base + "/v1/responses", headers=headers, json=request)
            result["error"] = "http" if response.status_code != 200 else "invalid"
            body = json.loads(response.content, object_pairs_hook=_unique)
            if isinstance(body, dict):
                receipt.update(metering.openai_usage(body.get("usage", {})))
                receipt["served_model"] = metering.identifier(body.get("model"))
                result["tokens"] = receipt["tokens"] or 0
                if response.status_code == 200:
                    result.update(_verdict(body, model))
                    if not result["error"]:
                        receipt["state"] = "ok"
        except asyncio.CancelledError:
            receipt["state"] = result["error"] = "cancelled"
            raise
        except (httpx.TimeoutException, TimeoutError):
            receipt["state"] = result["error"] = "timeout"
        except httpx.HTTPError:
            result["error"] = "http"
        except (ValueError, KeyError, TypeError, RecursionError):
            pass  # Keep the failure code and any reported usage. Never log the body or retry.
        finally:
            error = result["error"]
            receipt.update(seconds=round(time.monotonic() - started, 3), error=error)
            try:
                (self.llm.ledger or self.store.add_model_call)(receipt)
            except Exception as failure:
                log.warning("Could not record a calibration review: %s", type(failure).__name__)
            if error not in ("cancelled", "changed"):
                self.llm.record(
                    TASK,
                    model=model,
                    seconds=receipt["seconds"],
                    tokens=result["tokens"],
                    error=direct_failure(model, error, SECONDS) if error else "",
                )
        return result
