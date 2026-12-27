"""The opencodex proxy: where it is, what it serves, and - for an instance of our own - its lifecycle.

opencodex (https://opencodex.me) puts every provider's models behind one local endpoint and keeps
the logins for them, so this service never holds a model key or a subscription of its own.

shared       the opencodex this user already runs; we only look up its port
standalone   an instance this service starts and stops itself, with a private home (its own
             accounts, port and state), for machines where no opencodex is set up

The private home is passed as ``HOME`` too, so an instance of ours cannot rewrite the user's
Codex or Claude Code configuration. opencodex's dashboard refuses to be framed and listens on
loopback only; both are its own safeguards, so the dashboard is linked to, never proxied.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from . import codexrun, wording
from .metering import SPLIT, count, identifier, millis

MODES: dict[str, str] = {"shared": "复用本机的 opencodex", "standalone": "看板自带的独立实例"}
# What drives a model through the proxy (``llm.OpencodexBackend``): Codex's agent loop through its
# Python SDK, or Claude Code's, kept to fall back on.
HARNESSES: dict[str, str] = {"codex": "Codex（Python SDK）", "claude": "Claude Code"}
PACKAGE = "@bitkyc08/opencodex"
DEFAULT_PORT = 10100  # opencodex's own default, used when its command line cannot be asked
STANDALONE_PORT = 10190  # away from the default, so an instance of ours never meets the user's
PROXY_TOKEN = "opencodex-proxy"  # the placeholder opencodex's own launcher gives Claude Code on loopback
READY_SECONDS = 45.0
LOOKUP_SECONDS = 60.0  # how long a discovered port and a model list are trusted


class OpencodexError(RuntimeError):
    """The proxy cannot be reached or started; the message says what the reader can do about it."""


def _tokens(usage: Any, source: Any) -> dict[str, Any]:
    """OpenCodex includes reads and writes in input. Older cachedInputTokens included both."""
    if not isinstance(usage, dict):
        return {}
    given, output = count(usage.get("inputTokens")), count(usage.get("outputTokens"))
    if given is None or output is None:
        return {}
    read, write = count(usage.get("cacheReadInputTokens")), count(usage.get("cacheCreationInputTokens"))
    cached = count(usage.get("cachedInputTokens"))
    if read is None and cached is not None:
        read = max(0, cached - (write or 0))
    if (read or 0) + (write or 0) > given:
        return {}
    if read is None and write is None:
        source = "unknown"
    elif source not in ("observed", "synthesized", "unknown"):
        source = "observed" if read or write else "unknown"
    long_write = count(usage.get("cacheCreation1hInputTokens"))
    reasoning = count(usage.get("reasoningOutputTokens"))
    return {
        "input_tokens": given - (read or 0) - (write or 0),
        "output_tokens": output,
        "cache_read_tokens": read if source == "observed" or read else None,
        "cache_write_tokens": write if source == "observed" or write else None,
        "cache_write_1h_tokens": long_write if (long_write or 0) <= (write or 0) else None,
        "reasoning_tokens": reasoning if (reasoning or 0) <= output else None,
        "cache_source": source,
        "tokens": given + output,
    }


def served_split(usage: Any) -> list[int] | None:
    """The historical four-number representation for callers of served()."""
    tokens = _tokens(usage, None)
    return [tokens[key] or 0 for key in SPLIT] if tokens else None


def _attempts(entry: dict, index: int, billing: dict) -> list[dict[str, Any]]:
    """The final model, tier and provenance on the log row only describe its last attempt."""
    attempts = [a for a in entry.get("attempts") or () if isinstance(a, dict)] or [entry]
    result = []
    for number, attempt in enumerate(attempts, start=1):
        if attempt.get("locallyAnswered"):
            continue
        final = entry if number == len(attempts) else {}
        provider = attempt.get("provider") or final.get("provider")
        # OpenCodex adds a per-account pool label to a provider in the log. Billing is
        # keyed by the provider. Do not store the account label or collapse API-key routes.
        owner = identifier(provider)
        channel = billing.get(provider, billing.get(owner, ""))
        if channel == "consent":
            channel = "metered"
        tier = attempt.get("tierOutcome") or final.get("tierOutcome")
        outcome = tier.get("fastOutcome") if isinstance(tier, dict) else None
        model = final.get("servedModel") or (attempt.get("model") if attempt is not entry else None)
        model = model or final.get("resolvedModel") or attempt.get("model")
        source = attempt.get("cacheProvenance") or final.get("cacheProvenance")
        usage = attempt.get("usage") or final.get("usage")
        receipt = {
            "request_index": index,
            "attempt": number,
            "model": identifier(model).removesuffix("--fast"),
            "provider": owner,
            "channel": identifier(channel),
            "fast": {"applied": True, "downgraded": False, "not-requested": False}.get(outcome),
            "status": count(attempt.get("status")),
            "duration_ms": millis(attempt.get("durationMs")),
            "first_output_ms": millis(attempt.get("firstOutputMs")),
            "effort": identifier(attempt.get("effectiveEffort")),
        } | _tokens(usage, source)
        result.append({key: value for key, value in receipt.items() if value is not None})
    return result


def catalogue(rows: list[dict[str, Any]], arranged: Any = None) -> list[dict[str, Any]]:
    """The models the proxy serves, named the way a request should name them.

    ``arranged`` is what ``ocx combo list --json`` says, when it could be asked: how opencodex bills
    each provider, and the combos set up in it. A row is ``metered`` when opencodex does not count its
    provider as covered by a subscription, so that a call may be charged for by use; a combo carries
    its ``route``, the models it goes through, and how it picks among them (``strategy``). A step of a
    route is ``declared`` when whoever set the combo up marked it as paid for by use.
    """
    arranged = arranged if isinstance(arranged, dict) else {}
    billing = arranged.get("providerBilling")
    billing = billing if isinstance(billing, dict) else {}
    owner = {str(row["id"]): str(row.get("owned_by") or "") for row in rows}

    def metered(provider: str) -> bool:
        return billing.get(provider, "subscription") not in ("subscription", "local")

    def step(target: dict[str, Any]) -> dict[str, Any]:
        provider, model = str(target.get("provider") or ""), str(target.get("model") or "")
        name = model if owner.get(model) == provider else f"{provider}/{model}"
        declared = bool(target.get("metered"))
        return {"id": name, "metered": declared or metered(provider), "declared": declared}

    combos: dict[str, dict[str, Any]] = {}
    for combo in arranged.get("combos") or []:
        if isinstance(combo, dict) and isinstance(combo.get("targets"), list):
            route = [step(target) for target in combo["targets"] if isinstance(target, dict)]
            shown = {
                "route": route,
                "strategy": str(combo.get("strategy") or ""),
                # /v1/models may list every combo under one compatibility provider.
                "target_providers": [
                    str(target.get("provider") or "")
                    for target in combo["targets"]
                    if isinstance(target, dict)
                ],
            }
            combos |= dict.fromkeys((str(combo.get("model") or ""), f"combo/{combo.get('id')}"), shown)
    listed = []
    for row in rows:
        name, provider = str(row["id"]), owner[str(row["id"])]
        shown = {"id": name, "provider": provider, "context_window": row.get("context_window")}
        # The proxy can report one owner for all OpenAI-compatible rows. A
        # provider-qualified name still identifies its own billing channel.
        paid = metered(provider) or metered(name.partition("/")[0])
        # A missing billing report is not evidence of subscription coverage. A relay or
        # a chain must not stand in for a second vendor when selecting a backup.
        if name not in combos and not paid and billing.get(provider) == "subscription":
            shown["subscription"] = True
        listed.append(shown | {"metered": name not in combos and paid} | combos.get(name, {}))
    return listed


class Opencodex:
    def __init__(self, data_dir: Path, config: dict[str, Any], *, desktop: bool = False) -> None:
        self.desktop = desktop
        self._root = data_dir / "opencodex"
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=3.0))
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._adopted: int | None = None  # an instance of ours left running by an earlier process
        self._found_port: tuple[float, int] | None = None
        self._catalog: tuple[float, list[dict[str, Any]]] | None = None
        self.last_status: dict[str, Any] | None = None  # what the last look found, for reading without one
        self._billing: dict[str, str] = {}
        self._billing_at = 0.0
        self.mode, self._port = "shared", 0
        self.harness = "codex"
        # Set where no model may be asked (the demo): says why. No proxy is looked for or started then.
        self.closed: Callable[[], str] | None = None
        self.configure(config)

    def forget(self) -> None:
        """Look again at the next question: the reader has just signed in or started a proxy."""
        self._found_port = self._catalog = None

    def configure(self, config: dict[str, Any]) -> None:
        mode = config["mode"] if config["mode"] in MODES else "shared"
        port = int(config["port"] or 0)
        if (mode, port) != (self.mode, self._port):
            self._found_port = self._catalog = self.last_status = None
            self._billing = {}
            self._billing_at = 0.0
        self.mode, self._port = mode, port
        self.harness = config.get("harness") if config.get("harness") in HARNESSES else "codex"

    # --- where things live ------------------------------------------------------------

    @property
    def home(self) -> Path:
        """Everything a standalone instance writes: its config, accounts, and Codex wiring."""
        return self._root / "home"

    @property
    def runtime(self) -> Path:
        """Where ``advisor opencodex install`` puts a copy of opencodex that belongs to this service."""
        return self._root / "runtime"

    def make_home(self) -> None:
        """Create the private home, with the folder opencodex writes its model list for Codex to at startup.

        Without that folder opencodex runs and answers, but never counts itself ready.
        """
        (self.home / ".codex").mkdir(parents=True, exist_ok=True)

    @property
    def binary(self) -> str | None:
        private = self.runtime / "node_modules" / ".bin" / "ocx"
        return str(private) if private.exists() else shutil.which("ocx")

    def _desktop_command(self) -> tuple[str, ...]:
        """The desktop's optional tool uses its own Bun and never requires a system Node."""
        root = os.environ.get("ADVISOR_DESKTOP_OPENCODEX")
        if not root:
            return ()
        path = Path(root)
        bun = path / "bin" / ("bun.exe" if os.name == "nt" else "bun")
        entry = path / "node_modules" / PACKAGE / "src" / "cli" / "index.ts"
        return (str(bun), str(entry)) if path.is_absolute() and bun.is_file() and entry.is_file() else ()

    def _command(self) -> tuple[str, ...]:
        private = self.runtime / "node_modules" / ".bin" / "ocx"
        if private.is_file() and os.name != "nt":
            return (str(private),)
        if self.mode == "standalone" and (desktop := self._desktop_command()):
            return desktop
        return (binary,) if (binary := self.binary) else ()

    @property
    def codex_catalog(self) -> Path:
        """The model list opencodex writes for Codex (``model_catalog_json``) in the home this mode means."""
        if self.mode == "standalone":
            return self.home / ".codex" / "opencodex-catalog.json"
        home = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
        return Path(home) / "opencodex-catalog.json"

    def environment(self) -> dict[str, str]:
        """The environment in which an ``ocx`` command acts on the instance this mode means."""
        env = codexrun.model_environment()
        if self.mode == "standalone":
            env |= {
                "HOME": str(self.home),
                "OPENCODEX_HOME": str(self.home / ".opencodex"),
                "CODEX_HOME": str(self.home / ".codex"),
            }
        return env

    # --- finding and starting ---------------------------------------------------------

    async def _resolve_port(self) -> int:
        if self._port:
            return self._port
        if self.mode == "standalone":
            return STANDALONE_PORT
        if self._found_port and time.monotonic() - self._found_port[0] < LOOKUP_SECONDS:
            return self._found_port[1]
        port = DEFAULT_PORT
        with contextlib.suppress(ValueError, KeyError, TypeError):
            port = int((await self._told("resolve", "--json"))["port"]["effective"])
        self._found_port = (time.monotonic(), port)
        return port

    async def _told(self, *arguments: str) -> Any:
        """What an ``ocx`` command prints as JSON; ``None`` when it cannot be asked or does not say."""
        if self.closed is None and (command := self._command()):
            with contextlib.suppress(OSError, TimeoutError, ValueError):
                process = await asyncio.create_subprocess_exec(
                    *command,
                    *arguments,
                    env=self.environment(),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    stdout, _ = await asyncio.wait_for(process.communicate(), 20)
                finally:
                    if process.returncode is None:  # it did not answer in time: it is not left running
                        process.kill()
                return json.loads(stdout)
        return None

    async def _identity(self, port: int) -> dict[str, Any] | None:
        """What answers on ``port``, when that is an opencodex proxy."""
        try:
            body = (await self._client.get(f"http://127.0.0.1:{port}/readyz")).json()
        except (httpx.HTTPError, ValueError):
            return None
        return body if isinstance(body, dict) and body.get("service") == "opencodex" else None

    def _own_pid(self) -> int | None:
        """The proxy recorded in our private home, which is how an instance proves it is ours."""
        with contextlib.suppress(OSError, ValueError):
            return int((self.home / ".opencodex" / "ocx.pid").read_text().strip())
        return None

    async def ensure(self) -> str:
        """Base URL of a proxy that is ready to serve; a standalone instance is started if need be."""
        if self.closed is not None:
            raise OpencodexError(self.closed())
        async with self._lock:
            if self.mode != "standalone":
                await self._stop_own()
            port = await self._resolve_port()
            identity = await self._identity(port)
            ready = bool(identity and identity.get("status") == "ready")
            if self.mode == "shared":
                if not ready:
                    self._found_port = None
                    raise OpencodexError(
                        wording.say(
                            "本机的 opencodex 没有在端口 {port} 上就绪："
                            "请先运行 ocx start 或 ocx service start",
                            port=port,
                        )
                    )
            elif identity is None:
                await self._start(port)
            elif identity.get("pid") != self._own_pid():
                raise OpencodexError(
                    wording.say(
                        "端口 {port} 已被另一个 opencodex 占用，请在设置里给独立实例换一个端口", port=port
                    )
                )
            elif self._process is None:
                self._adopted = int(identity["pid"])
            return f"http://127.0.0.1:{port}"

    def missing(self, tool: str) -> str:
        """Say that ``tool`` is not installed, and how it is where this service runs."""
        if self.desktop:  # its reader has the app's own window, and neither a terminal nor uv
            return wording.say(
                "还没有安装 {tool}。打开「更改连接…」，选「在本机运行」，展开「可选本机工具」，"
                "点「安装 {tool}…」。装好后退出并重新打开应用。",
                tool=tool,
            )
        if tool == "Codex CLI":
            return wording.say("缺少 Codex 的 Python SDK：在服务器上运行 uv sync 安装 openai-codex")
        return wording.say(
            "这台机器上没有 opencodex：运行 uv run advisor opencodex install 安装一份独立的，"
            "或先自行安装 opencodex"
        )

    async def _start(self, port: int) -> None:
        command = self._command()
        if not command:
            raise OpencodexError(self.missing("OpenCodex"))
        self.make_home()
        log_path = self._root / "proxy.log"
        with log_path.open("ab") as log:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                "start",
                "--port",
                str(port),
                env=self.environment(),
                cwd=str(self.home),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=os.name != "nt",  # on Unix, signal the launcher and runtime together
            )
        deadline = time.monotonic() + READY_SECONDS
        while time.monotonic() < deadline:
            if self._process.returncode is not None:
                self._process = None
                tail = " | ".join(log_path.read_text(errors="replace").strip().splitlines()[-2:])
                printed = tail[:300] or wording.say("没有输出")
                raise OpencodexError(wording.say("独立 opencodex 启动失败：{tail}", tail=printed))
            identity = await self._identity(port)
            if identity and identity.get("status") == "ready":
                return
            await asyncio.sleep(0.5)
        await self._stop_own()
        raise OpencodexError(
            wording.say(
                "独立 opencodex 在 {seconds} 秒内没有就绪，日志在 {log}",
                seconds=f"{READY_SECONDS:.0f}",
                log=log_path,
            )
        )

    async def _stop_own(self) -> None:
        """Stop the instance this service started; the user's own opencodex is never touched."""
        process, self._process = self._process, None
        adopted, self._adopted = self._adopted, None
        if process is not None and process.returncode is None:
            if os.name == "nt":
                system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
                with contextlib.suppress(OSError, TimeoutError):
                    stop_tree = await asyncio.create_subprocess_exec(
                        str(system / "taskkill.exe"),
                        "/PID",
                        str(process.pid),
                        "/T",
                        "/F",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(stop_tree.wait(), 5)
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), 15)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    if os.name == "nt":
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
        elif adopted is not None and adopted == self._own_pid():
            with contextlib.suppress(ProcessLookupError):
                os.kill(adopted, signal.SIGTERM)

    async def close(self) -> None:
        async with self._lock:
            await self._stop_own()
        await self._client.aclose()

    # --- what it offers ---------------------------------------------------------------

    @property
    def last_catalogue(self) -> list[dict[str, Any]]:
        """For validating edits without starting a proxy or waiting on I/O during a save."""
        return self._catalog[1] if self._catalog else []

    async def models(self) -> list[dict[str, Any]]:
        """The models the proxy serves right now (``catalogue``), with how each is billed and routed."""
        if self._catalog and time.monotonic() - self._catalog[0] < LOOKUP_SECONDS:
            return self._catalog[1]
        base_url = await self.ensure()
        try:
            rows = (await self._client.get(base_url + "/v1/models")).json()["data"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise OpencodexError(
                wording.say("读取 opencodex 的模型清单失败（{kind}）", kind=type(error).__name__)
            ) from error
        served = [row for row in rows if isinstance(row, dict) and row.get("id")]
        models = catalogue(served, await self._arrangement())
        self._catalog = (time.monotonic(), models)
        return models

    async def _arrangement(self) -> Any:
        arranged = await self._told("combo", "list", "--json")
        billing = arranged.get("providerBilling") if isinstance(arranged, dict) else None
        self._billing = billing if isinstance(billing, dict) else {}
        self._billing_at = time.monotonic()
        return arranged

    async def subscription_providers(self) -> set[str]:
        """Budgeted work needs positive billing information, not a missing catalogue flag."""
        await self._arrangement()
        return {k for k, v in self._billing.items() if v == "subscription"}

    async def requests(self, conversation: str, model: str) -> list[dict[str, Any]]:
        """Only look up this run. Discard all log identifiers and account labels before storage."""
        said = await self._told("logs", "--conversation", conversation, "--json", "--limit", "500")
        logs = said.get("logs") if isinstance(said, dict) else None
        if not isinstance(logs, list):
            return []
        # Only ocx can match a raw thread id against its normalized, hashed conversationId.
        selected = [
            entry for entry in logs if isinstance(entry, dict) and entry.get("requestedModel") == model
        ]
        if selected and time.monotonic() - getattr(self, "_billing_at", time.monotonic()) >= LOOKUP_SECONDS:
            await self._arrangement()
        seen = set()
        requests = []
        index = 0
        for entry in sorted(selected, key=lambda row: millis(row.get("timestamp")) or 0):
            request_id = entry.get("requestId")
            if request_id and request_id in seen:
                continue
            if request_id:
                seen.add(request_id)
            rows = _attempts(entry, index, getattr(self, "_billing", {}))
            if rows:
                requests.extend(rows)
                index += 1
        return requests

    async def served(self, conversation: str, model: str) -> dict[str, list[int]] | None:
        """Historical per-model totals for callers that do not need individual request data."""
        served: dict[str, list[int]] = {}
        for row in await self.requests(conversation, model):
            if row.get("model") and "tokens" in row:
                name = row["model"] + ("--fast" if row.get("fast") else "")
                total = served.setdefault(name, [0, 0, 0, 0])
                for index, key in enumerate(SPLIT):
                    total[index] += row.get(key) or 0
        return served or None

    async def status(self) -> dict[str, Any]:
        """Everything the Models page shows about the proxy. Never raises: problems become ``detail``."""
        info: dict[str, Any] = {
            "mode": self.mode,
            "installed": bool(self._command()),
            "desktop": self.desktop,
            # A copy for this dashboard alone is installed, in use (standalone) or not yet.
            "private_runtime": bool(self._desktop_command())
            or (self.runtime / "node_modules" / ".bin" / "ocx").exists(),
            "harness": self.harness,
            "codex_sdk": codexrun.available(),
            "claude_cli": bool(shutil.which("claude")),
            "ready": False,
            "port": None,
            "version": None,
            "dashboard_url": None,
            "home": str(self.home) if self.mode == "standalone" else None,
            "models": [],
            "detail": "",
        }
        try:
            base_url = await self.ensure()
            info["models"] = await self.models()
        except OpencodexError as error:
            info["detail"] = str(error)
            return info
        port = int(base_url.rsplit(":", 1)[1])
        identity = await self._identity(port) or {}
        # The dashboard only listens on this machine: the link is for a browser running here.
        info.update(
            ready=True, port=port, version=identity.get("version"), dashboard_url=f"http://localhost:{port}/"
        )
        if self.harness == "codex" and not info["codex_sdk"]:
            info["detail"] = self.missing("Codex CLI")
        elif self.harness == "claude" and not info["claude_cli"]:
            info["detail"] = wording.say(
                "没有找到 claude 命令：模型经 Claude Code 调用，需要先安装 Claude Code 命令行"
            )
        elif not info["models"]:
            info["detail"] = wording.say("opencodex 里还没有可用的模型：打开它的管理界面，接入一个账号或订阅")
        return info
