"""Independent, one-shot standard-model reviews of frozen historical evidence.

The calibration controller owns the confirmation, case selection and call count.
Neither review runs a live task. Both see only the title and evidence shown to a
blind reader, in separate conversations with no tools or model-selected routing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any
from uuid import uuid4

import httpx

from . import consult, metering, pricing
from .llm import LLM, TASKS
from .opencodex import PROXY_TOKEN, OpencodexError
from .settings import Settings
from .store import Store

log = logging.getLogger("advisor")
TASK = "calibration_judge"
MAX_OUTPUT = 1024
SECONDS = 90
RULES = {
    "same_story": (
        "能否把新报道当作早前报道的复述而跳过？先核对具体事件，不能只看公司或主题。"
        "只有事件相同且没有新的重要事实时才允许。结果、决定、正式确认或否认、改变事件规模的数字、"
        "新参与方均属重要进展。预告和实际结果要区分。单纯翻译、评论、行情反应不算新事实。"
    ),
    "research": (
        "能否直接沿用早前查证备忘录？只有已核实的证据覆盖新报道的全部关键事实时才允许。"
        "逐项核对时间、数字、文件和相关方。未核实的事项与上次研判的说法不能作为核实依据。"
    ),
    "expedite": (
        "能否绕过常规筛查，直接启动完整研判？只有上次研判后新披露且来源明确、影响重大的具体公司事件"
        "才允许，例如指引变化、财报重述、签署并购协议或监管裁决。评论、猜测和旧闻复述均不允许。"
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


def _route(row: dict, vendor: str, pattern: str) -> list[str]:
    """Only a subscription or a named chain for exactly the same vendor, model and tier."""
    name = row["id"]
    base = name.rsplit("/", 1)[-1]
    if not re.fullmatch(pattern, base):
        return []
    if name != f"combo/{base}":
        if (
            name in (base, f"{vendor}/{base}")
            and row.get("provider") == vendor
            and row.get("metered") is False
            and "route" not in row
        ):
            return [name]
        return []
    legs = row.get("route") or []
    providers = row.get("target_providers") or []
    if (
        row.get("strategy") != "failover"
        or not 1 <= len(legs) <= 2
        or len(providers) != len(legs)
        or legs[0].get("metered") is not False
    ):
        return []
    for i, (leg, provider) in enumerate(zip(legs, providers, strict=True)):
        if (
            provider != (vendor if i == 0 else f"{vendor}-apikey")
            or leg["id"] not in (base, f"{provider}/{base}")
            or (i and leg.get("metered") is not True)
        ):
            return []
    return [leg["id"] for leg in legs]


def _panel(rows: list[dict]) -> dict[str, list[str]]:
    panel = {}
    for vendor, pattern in (("openai", r"gpt-6(?:\.\d+)?-astra"), ("anthropic", r"claude-opus-\d+(?:-\d+)?")):
        options = {row["id"]: route for row in rows if (route := _route(row, vendor, pattern))}
        if not options:
            return {}
        # Prefer a direct subscription, then the newest version, independent of catalogue order.
        name = max(
            options, key=lambda n: (not n.startswith("combo/"), list(map(int, re.findall(r"\d+", n))), n)
        )
        panel[name] = options[name]
    return panel


def _request(model: str, prompt: str, title: str, detail: str) -> dict:
    evidence = json.dumps({"title": title, "detail": detail}, ensure_ascii=False)
    body = consult._request(model, prompt, evidence, TASKS[TASK].effort)
    body.setdefault("text", {})["format"] = {
        "type": "json_schema",
        "name": TASK,
        "strict": True,
        "schema": SCHEMA,
    }
    return body | {"max_output_tokens": MAX_OUTPUT, "tools": []}


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _verdict(body: dict, model: str, route: list[str]) -> dict:
    # The proxy can name either the original route or the model it actually served.
    if body.get("model") not in (model, model.rsplit("/", 1)[-1], *route):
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

    async def _selection(self, use: str) -> tuple[str, dict, str, str]:
        if use not in RULES:
            return "", {}, "", ""
        config = self.settings["llm"]["opencodex"]
        proxy = getattr(self.llm, "opencodex", None)
        if proxy is None:
            return "", {}, "", ""
        try:
            # models() caches the catalogue for up to a minute. Recheck identity before sending.
            panel = _panel(await proxy.models())
            base = await proxy.ensure() if panel else ""
        except (OpencodexError, httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
            return "", {}, "", ""
        if (
            config is not self.settings["llm"]["opencodex"]
            or not isinstance(base, str)
            or not re.fullmatch(r"http://127\.0\.0\.1:\d+", base)
        ):
            return "", {}, "", ""
        prompt = self.llm.told(TASK) + "\n\n" + RULES[use]
        stamp = metering.fingerprint([use, config, base, panel, prompt, TASKS[TASK].effort])
        return base, panel, prompt, stamp

    async def preview(self, use: str, cases: list[dict]) -> dict:
        """Estimate uncached API equivalents for every possible call, including its output budget."""
        _, panel, prompt, stamp = await self._selection(use)
        tokens, cost = 0, 0.0
        for model in panel:
            for case in cases:
                body = _request(model, prompt, case["title"], case["detail"])
                estimate = (len(json.dumps(body, ensure_ascii=False).encode()) + 2) // 3
                tokens += estimate + MAX_OUTPUT
                price = pricing.cost(model, estimate, MAX_OUTPUT, 0, 0)
                cost = cost + price if cost is not None and price is not None else None
        return {
            "models": list(panel),
            "routes": list(panel.values()),
            "metered": any(len(route) > 1 for route in panel.values()),
            "stamp": stamp,
            "calls": len(panel) * len(cases),
            "tokens": tokens,
            "usd": cost if panel else None,
            "max_output_tokens": MAX_OUTPUT,
        }

    async def ask(self, model: str, use: str, title: str, detail: str, *, stamp: str) -> dict:
        result = {"model": model, "allow": None, "reason": "", "tokens": 0, "error": "unavailable"}
        # Resolving the local panel can yield to a settings update. Recheck at dispatch.
        frozen = {k: self.settings[k] for k in ("jev", "team", "analysis", "tuning", "llm", "prompts")}
        base, panel, prompt, current = await self._selection(use)
        if not panel:
            return result
        if current != stamp or model not in panel:
            return result | {"error": "changed"}
        request = _request(model, prompt, title, detail)
        conversation = str(uuid4())
        headers = {"Authorization": f"Bearer {PROXY_TOKEN}", "session_id": conversation}
        receipt: dict[str, Any] = {
            "task": TASK,
            "model": model,
            "backend": "opencodex",
            "conversation": conversation,
            "effort": TASKS[TASK].effort,
            "verbosity": request["text"].get("verbosity", ""),
            "state": "failed",
            "search": False,
            "attachments": False,
            "prompt_hash": metering.fingerprint(prompt),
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
                response = await client.post(base + "/v1/responses", headers=headers, json=request)
            result["error"] = "http" if response.status_code != 200 else "invalid"
            body = json.loads(response.content, object_pairs_hook=_unique)
            if isinstance(body, dict):
                receipt.update(metering.openai_usage(body.get("usage", {})))
                receipt["served_model"] = metering.identifier(body.get("model"))
                result["tokens"] = receipt["tokens"] or 0
                if response.status_code == 200:
                    result.update(_verdict(body, model, panel[model]))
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
            receipt.update(seconds=round(time.monotonic() - started, 3), error=result["error"])
            try:
                (self.llm.ledger or self.store.add_model_call)(receipt)
            except Exception as error:
                log.warning("Could not record a calibration review: %s", type(error).__name__)
        return result
