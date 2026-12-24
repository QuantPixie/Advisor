"""One model run through Codex's agent loop, driven with the ``openai-codex`` Python SDK.

``llm.OpencodexBackend`` hands a run here when the harness is Codex (the default). Each run starts a
private ``codex app-server`` (the binary the SDK ships), pointed at the opencodex proxy as a model
provider of its own with the placeholder credential opencodex expects on loopback, and stopped again
when the run is over. It runs under a home of its own (``HOME`` and ``CODEX_HOME``), so the reader's
own Codex login, configuration, skills, memories and plugins play no part, and with every tool Codex
would bring along switched off: what is left is the web search a research run is allowed and the MCP
servers this service hands it (the page reader, the evidence pages, the assistant's tools and the
advisors).

What the run does on the way is told as it happens (``narration.tell``): the searches, the pages and
the advisors, and the model's words while they are being written; the answer to a schema arrives as
JSON and is told as the prose in it. Nothing here decides anything about the answer: ``llm.py`` reads
it, checks it and raises where it failed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

from . import metering, model_options
from .narration import Prose, tell

log = logging.getLogger("advisor")

PROVIDER = "ocx"
TOKEN_VARIABLE = "ADVISOR_OCX_TOKEN"  # carries opencodex's loopback placeholder to the provider entry
CATALOG = "catalog.json"  # opencodex's model list as Codex reads it, with the edits ``catalog`` makes
# Codex's own tools and context, none of which a run of ours needs. A feature this version does not
# know is ignored by it, so the list may name features of other versions.
FEATURES_OFF = (
    "apps",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "goals",
    "hooks",
    "image_generation",
    "memories",
    "multi_agent",
    "plugins",
    "remote_plugin",
    "shell_tool",
    "unified_exec",
    "view_image",
    "sleep_tool",
    "tool_suggest",
    "pets",
    "in_app_browser",
    "in_app_chat",
    "in_app_local_automation",
    "defer_async_user_messaging",
    "model_catalog_in_context",
    "code_mode_host",
    "skill_mcp_dependency_install",
)
QUIET = (
    "agents.enabled=false",
    "tools.experimental_request_user_input.enabled=false",
    "tools.update_plan.enabled=false",
    "skills.bundled.enabled=false",
    "include_permissions_instructions=false",
    "include_apps_instructions=false",
    "include_collaboration_mode_instructions=false",
    "include_environment_context=false",
    "check_for_update_on_startup=false",
)
STREAM_THREADS = 96  # the SDK waits for each run's next event on a thread: enough for every lane at once
CLOSE_SECONDS = 5.0
_pools: dict[int, ThreadPoolExecutor] = {}
_pools_lock = threading.Lock()


class Ran(NamedTuple):
    """What came of a run, for ``llm.py`` to read."""

    text: str  # the last thing the model said: the answer, as JSON where a schema was given
    lookups: list[dict[str, str]]  # who / what / found, as ``llm._claude_trace`` gives them
    usage: dict[str, Any]  # input / output / cache_read / cache_write tokens, where reported
    status: str  # "completed", "failed" or "timeout"
    error: str = ""  # what went wrong, in Codex's or the provider's words
    error_kind: str = ""  # Codex's name for it (``unauthorized``, ``modelNotFound``, ...)
    written: str = ""  # the prose of what the model had written, kept for a run cut short
    http_status: int | None = None  # the provider's HTTP status, where the failure came with one
    advice: tuple[dict[str, Any], ...] = ()  # what the advisors said (``consult.opinions``)
    thread: str = ""  # the Codex thread's id, which opencodex's log knows the run's requests by


def toml(value: Any) -> str:
    """A value as Codex reads it after ``--config key=``: JSON strings, numbers and lists are TOML too."""
    return json.dumps(value, ensure_ascii=False)


def available() -> bool:
    """Whether the SDK and the Codex binary it ships are installed."""
    return all(importlib.util.find_spec(name) is not None for name in ("openai_codex", "codex_cli_bin"))


def strict(schema: Any) -> bool:
    """Whether OpenAI's strict structured output takes ``schema`` as it is.

    Codex hands the schema to the provider as a strict response format, which turns away an object
    with no ``properties`` (an open ``{"type": "object"}``), one that leaves a property out of
    ``required``, or one that allows more keys, with a 400 before the model ever runs.
    ``schemas.strict_schema`` writes every schema the analysts answer in this way.
    """
    if isinstance(schema, list):
        return all(strict(item) for item in schema)
    if not isinstance(schema, dict):
        return True
    kind = schema.get("type")
    if kind == "object" or (isinstance(kind, list) and "object" in kind):
        properties = schema.get("properties")
        if not isinstance(properties, dict) or not properties:
            return False
        if set(schema.get("required") or ()) != set(properties):
            return False
        if schema.get("additionalProperties") is not False:
            return False
    return all(strict(value) for key, value in schema.items() if key not in ("enum", "const", "default"))


def catalog(source: Path | None, target: Path) -> Path | None:
    """opencodex's model list for Codex, edited so that every model gets plain tools and Codex's search.

    The list as opencodex writes it has some models answer through Codex's "code mode" (which brings
    a host of tools along) or its light request format (in which the web tool is reserved), and gives
    them a patch tool. A run of ours wants none of that. The edited copy is made again whenever
    opencodex's list changes; without a list Codex falls back to its own defaults for the model.
    """
    if source is None or not source.is_file():
        return None
    try:
        if target.is_file() and target.stat().st_mtime >= max(
            source.stat().st_mtime, Path(__file__).stat().st_mtime
        ):
            return target
        listed = json.loads(source.read_text(encoding="utf-8"))
        for model in listed.get("models") or []:
            if isinstance(model, dict):
                model.pop("tool_mode", None)
                if model_options.verbosity("analysis", model.get("slug") or "", "codex"):
                    model["supports_verbosity"] = True
                model["use_responses_lite"] = False
                model["apply_patch_tool_type"] = None
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".partial")
        partial.write_text(json.dumps(listed, ensure_ascii=False), encoding="utf-8")
        partial.replace(target)
        return target
    except (OSError, ValueError, AttributeError) as error:
        log.warning("opencodex's model list could not be prepared for Codex: %s", error)
        return target if target.is_file() else None


def servers(entries: dict[str, dict[str, Any]], workdir: str) -> list[str]:
    """MCP server entries as this service writes them (``toolserver.entry``, ``evidence.attach``) for Codex.

    An endpoint of ours is reached with the key its entry names in the environment, so the key is never
    on a command line; a local server is started in the run's own directory. Every tool of these servers
    is one we offer for the run, so Codex is told to call them without asking anybody.
    """
    settings: list[str] = []
    for name, entry in sorted(entries.items()):
        at = f"mcp_servers.{name}"
        if entry.get("type") == "stdio":
            settings += [
                f"{at}.command={toml(entry['command'])}",
                f"{at}.args={toml(list(entry.get('args') or []))}",
                f"{at}.cwd={toml(workdir)}",
            ]
        else:
            settings.append(f"{at}.url={toml(entry['url'])}")
            header = str((entry.get("headers") or {}).get("Authorization") or "")
            if variable := re.fullmatch(r"Bearer \$\{(\w+)\}", header):
                settings.append(f"{at}.bearer_token_env_var={toml(variable.group(1))}")
        if entry.get("timeout"):
            settings.append(f"{at}.tool_timeout_sec={toml(int(entry['timeout']) / 1000)}")
        if entry.get("tools"):
            settings.append(f"{at}.enabled_tools={toml(sorted(entry['tools']))}")
        settings += [f"{at}.startup_timeout_sec=30", f'{at}.default_tools_approval_mode="approve"']
    return settings


def overrides(
    base_url: str, research: bool, catalog_file: Path | None, *, fail_fast: bool = False
) -> list[str]:
    """Codex's configuration for a run: opencodex as the provider, the web if allowed, and nothing else."""
    provider = f"model_providers.{PROVIDER}"
    return [
        f"model_provider={toml(PROVIDER)}",
        f'{provider}.name="opencodex"',
        f"{provider}.base_url={toml(base_url.rstrip('/') + '/v1')}",
        f'{provider}.wire_api="responses"',
        f"{provider}.env_key={toml(TOKEN_VARIABLE)}",
        f"{provider}.supports_standalone_web_search=true",  # without it a provider of our own gets no search
        # The proxy has already applied any quota failover. A server-directed stream
        # retry can sleep for minutes, preventing the caller from switching providers.
        f"{provider}.request_max_retries={0 if fail_fast else 1}",
        f"{provider}.stream_max_retries={0 if fail_fast else 2}",
        f"web_search={toml('live' if research else 'disabled')}",
        *(f"features.{name}=false" for name in FEATURES_OFF),
        *QUIET,
        *([f"model_catalog_json={toml(str(catalog_file))}"] if catalog_file else []),
    ]


def model_environment() -> dict[str, str]:
    """The optional disclosure keys belong to the service, never to a model subprocess."""
    return {
        key: value
        for key, value in os.environ.items()
        if key not in {"ALPHA_API_KEY", "SOSO_API_KEY", "ADVISOR_BRAVE_API_KEY"}
    }


def environment(home: Path, token: str, extra: dict[str, str]) -> dict[str, str]:
    """The run's environment: ours, without any login or Codex setting of the service's own session."""
    kept = {
        key: value
        for key, value in model_environment().items()
        if not key.startswith(("OPENAI_", "CODEX_", "ANTHROPIC_", "CLAUDE"))
    }
    return kept | {"HOME": str(home), "CODEX_HOME": str(home), TOKEN_VARIABLE: token} | extra


def _pool() -> None:
    """Give the loop enough threads for the SDK to wait on every lane of model calls at once.

    The SDK waits for each next event with ``asyncio.to_thread``, which takes the loop's default
    pool; the default's handful of threads would leave runs queued behind each other's silence.
    """
    loop = asyncio.get_running_loop()
    with _pools_lock:
        if id(loop) not in _pools:
            _pools[id(loop)] = ThreadPoolExecutor(STREAM_THREADS, thread_name_prefix="advisor-codex")
            loop.set_default_executor(_pools[id(loop)])


def _name(value: Any) -> str:
    """An enum's value, a root model's content, or a string, as plain text."""
    value = getattr(value, "root", value)
    value = getattr(value, "value", value)
    return value if isinstance(value, str) else ""


class _Listener:
    """Codex's events, as they arrive, told to whoever is following the work, and kept for the reply."""

    def __init__(self, live: bool, advisors: dict[str, str], schema: bool) -> None:
        self._live = live
        self.started = time.monotonic()
        self.first_output_ms: float | None = None
        self._advisors = advisors  # the names a run may consult, and the model each stands for
        self._schema = schema
        self._messages: dict[str, list[Any]] = {}  # agent message id -> [Prose, "" (plain) or None, raw]
        self._asked: dict[str, dict[str, str]] = {}
        self.text = ""
        self.final = ""
        self.lookups: list[dict[str, str]] = []
        self.usage: dict[str, Any] = {}
        self.status = ""
        self.error = ""
        self.error_kind = ""
        self.http_status: int | None = None
        self.written: list[str] = []
        self._thought = False  # the model's thinking is on show, until its answer takes its place

    def _say(self, text: str) -> None:
        if text:
            self.written.append(text)
            if self._live:
                if self._thought:
                    tell("say", text, fresh=True)
                else:
                    tell("say", text)
            self._thought = False

    def hear(self, method: str, payload: Any) -> None:
        if method == "item/agentMessage/delta":
            if payload.delta:
                self._output()
            self._writing(str(payload.item_id), str(payload.delta or ""))
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            self._thinking(str(payload.delta or ""))
        elif method == "item/reasoning/summaryPartAdded":
            self._thinking("\n")
        elif method == "item/started":
            self._started(payload.item.root)
        elif method == "item/completed":
            self._completed(payload.item.root)
        elif method == "thread/tokenUsage/updated":
            total = payload.token_usage.total
            self.usage = metering.openai_usage(
                {
                    "input_tokens": total.input_tokens,
                    "total_tokens": getattr(total, "total_tokens", None),
                    "output_tokens": total.output_tokens,
                    "input_tokens_details": {
                        "cached_tokens": getattr(total, "cached_input_tokens", None),
                        "cache_write_tokens": getattr(total, "cache_write_input_tokens", None),
                    },
                    "output_tokens_details": {
                        "reasoning_tokens": getattr(total, "reasoning_output_tokens", None),
                    },
                }
            )
            if self.usage["cache_source"] == "observed" and not (
                self.usage["cache_read_tokens"] or self.usage["cache_write_tokens"]
            ):
                # The Codex protocol and OpenCodex may synthesize zero when the upstream omitted it.
                self.usage["cache_source"] = "synthesized"
        elif method == "turn/completed":
            self.status = _name(payload.turn.status) or "failed"
            error = payload.turn.error
            if error is not None:
                self.error = str(error.message or self.error)
                info = getattr(error.codex_error_info, "root", error.codex_error_info)
                self.error_kind = _name(info)
                dumped = info.model_dump(mode="json", by_alias=True) if hasattr(info, "model_dump") else None
                if isinstance(dumped, dict):
                    self.error_kind = self.error_kind or next(iter(dumped), "")
                    self.http_status = _status(dumped)
        elif method == "error" and not getattr(payload, "will_retry", False):
            self.error = str(getattr(payload.error, "message", "") or self.error)

    def _thinking(self, text: str) -> None:
        """What the model thinks is shown while it thinks, and gives way to its answer when that begins."""
        if self._live and text:
            tell("say", text)
            self._thought = True

    def _writing(self, item: str, delta: str) -> None:
        message = self._messages.setdefault(item, [None, ""])
        message[1] += delta
        if message[0] is None:
            if not message[1].strip():
                return
            # An answer to a schema is JSON and is read out as the prose in it; anything else as it is.
            message[0] = Prose() if self._schema and message[1].lstrip().startswith("{") else ""
            delta = message[1]
        self._say(message[0].feed(delta) if isinstance(message[0], Prose) else delta)

    def _started(self, item: Any) -> None:
        if item.type != "mcpToolCall":
            return
        given = item.arguments if isinstance(item.arguments, dict) else {}
        if item.server == "pages":
            who, what = "", str(given.get("url") or "").strip()
            tell("read", what)
        elif item.server == "advisors":
            name, what = str(given.get("advisor") or ""), str(given.get("question") or "").strip()
            if name in self._advisors:
                tell("ask", what, who=self._advisors[name])
            who = name or "?"
        else:
            return
        if what:
            self._asked[item.id] = {"who": who, "what": what, "found": ""}
            self.lookups.append(self._asked[item.id])

    def _output(self) -> None:
        if self.first_output_ms is None:
            self.first_output_ms = round((time.monotonic() - self.started) * 1000, 1)

    def _completed(self, item: Any) -> None:
        if item.type == "agentMessage":
            if item.text:
                self._output()
            self.text = item.text or self.text
            if _name(getattr(item, "phase", None)) == "final_answer":
                self.final = item.text or ""
            if self._messages.get(item.id, [None])[0] is not None:
                self._say("\n")  # the next thing written starts on a line of its own
        elif item.type == "reasoning":
            self._thinking("\n")
        elif item.type == "webSearch":
            action = getattr(item.action, "root", item.action)
            if getattr(action, "type", "") in ("openPage", "findInPage"):
                if url := str(getattr(action, "url", "") or "").strip():
                    tell("read", url)
                    self.lookups.append({"who": "", "what": url, "found": ""})
                return
            queries = [getattr(action, "query", None), item.query, *(getattr(action, "queries", None) or [])]
            for query in (str(q).strip() for q in queries if q and str(q).strip()):
                tell("search", query)
                self.lookups.append({"who": "", "what": query, "found": ""})
                break  # one search, however many ways it was worded
        elif item.type == "mcpToolCall" and item.id in self._asked:
            failed = item.error is not None or _name(item.status) == "failed"
            parts = item.result.content if item.result is not None else []
            found = "".join(
                str(part.get("text") or "")
                if isinstance(part, dict)
                else str(getattr(part, "text", "") or "")
                for part in parts
            )
            self._asked[item.id]["found"] = "" if failed else found.strip()


async def turn(
    *,
    base_url: str,
    token: str,
    home: Path,
    catalog_file: Path | None,
    model: str,
    effort: str,
    system: str,
    prompt: str,
    schema: dict[str, Any] | None,
    research: bool,
    mcp: dict[str, dict[str, Any]],
    extra_environment: dict[str, str],
    workdir: str,
    seconds: float,
    live: bool,
    advisors: dict[str, str] | None = None,
    verbosity: str = "",
    on_cancel: Callable[[Ran], None] | None = None,
    fail_fast: bool = False,
) -> Ran:
    """One ephemeral Codex thread with one turn, cut off at ``seconds``; never leaves the process running.

    What the model said and looked up before it was cut off is still returned (``status="timeout"``).
    """
    from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox

    _pool()
    if schema and not strict(schema):
        # Sent as it is, the provider would refuse the whole request. The shape is asked for in the
        # prompt instead, which is how a run without a response format is told what to answer in.
        log.warning("a schema strict output does not accept was asked for in the prompt instead")
        shape = json.dumps(schema, ensure_ascii=False)
        prompt += (
            f"\n\nAnswer with one JSON object that conforms to this JSON Schema, and nothing else:\n{shape}"
        )
        schema = None
    settings = overrides(base_url, research, catalog_file, fail_fast=fail_fast) + servers(mcp, workdir)
    if verbosity:
        settings.append(f"model_verbosity={toml(verbosity)}")
    config = CodexConfig(
        config_overrides=tuple(settings),
        env=environment(home, token, extra_environment),
        cwd=workdir,
        client_name="quantpixie_advisor",
        client_title="QuantPixie Advisor",
    )
    heard = _Listener(live, advisors or {}, bool(schema))
    codex = AsyncCodex(config)
    handle = None
    thread_id = ""

    async def follow() -> None:
        nonlocal handle, thread_id
        thread = await codex.thread_start(
            approval_mode=ApprovalMode.deny_all,
            # On GPT-6 the provider renders top-level instructions after the cache boundary.
            base_instructions="Follow the developer instructions." if verbosity else system,
            developer_instructions=system if verbosity else None,
            ephemeral=True,
            model=model or None,
            sandbox=Sandbox.read_only,
            cwd=workdir,
        )
        thread_id = str(getattr(thread, "id", "") or "")
        handle = await thread.turn(
            prompt,
            effort=effort or None,
            output_schema=schema or None,
            summary="auto" if live else None,
        )
        async for event in handle.stream():
            try:
                heard.hear(event.method, event.payload)
            except Exception:  # what a run says on the way is a courtesy, never its failure
                log.debug("an event of a Codex run could not be read", exc_info=True)

    def receipt() -> Ran:
        if heard.first_output_ms is not None:
            heard.usage["first_output_ms"] = heard.first_output_ms
        return Ran(
            heard.final or heard.text,
            heard.lookups,
            heard.usage,
            status or heard.status or "failed",
            heard.error,
            heard.error_kind,
            "".join(heard.written),
            heard.http_status,
            thread=thread_id,
        )

    status = ""
    try:
        try:
            await asyncio.wait_for(follow(), seconds)
        except TimeoutError:
            status = "timeout"
            if handle is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(handle.interrupt(), CLOSE_SECONDS)
        except Exception as error:  # the runtime would not start, or a request to it failed
            status, heard.error = "failed", heard.error or f"{type(error).__name__}: {error}"
        finally:  # also when the service is shutting down: never leave a model run going on its own
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(codex.close()), CLOSE_SECONDS)
    except asyncio.CancelledError:
        if on_cancel:
            with contextlib.suppress(Exception):
                on_cancel(receipt())
        raise
    return receipt()


def _status(value: Any) -> int | None:
    """The HTTP status somewhere in Codex's description of an error, if it gives one."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if key == "httpStatusCode" and isinstance(inner, int):
                return inner
            if (found := _status(inner)) is not None:
                return found
    return None
