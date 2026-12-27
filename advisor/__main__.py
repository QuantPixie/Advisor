"""Entry point: ``uv run advisor`` (or ``uv run python -m advisor``).

``uv run advisor opencodex ...`` talks to the standalone opencodex instance instead of starting the
service: ``install`` puts a copy of opencodex under the data directory, anything else (``login
codex``, ``status``, ``gui`` ...) is handed to that instance's own command line.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import FrameType

import uvicorn

from .api import create_app
from .config import Config
from .opencodex import PACKAGE, Opencodex

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def opencodex_command(arguments: list[str], config: Config) -> int:
    instance = Opencodex(config.data_dir, {"mode": "standalone", "port": 0})
    if arguments[:1] == ["install"]:
        if not shutil.which("npm"):
            print("需要先安装 Node.js 18 或更新的版本（npm 不在 PATH 里）。", file=sys.stderr)
            return 1
        instance.runtime.mkdir(parents=True, exist_ok=True)
        return subprocess.call(
            ["npm", "install", "--prefix", str(instance.runtime), "--allow-scripts=bun", PACKAGE]
        )
    binary = instance.binary
    if not binary:
        print("这台机器上还没有 opencodex：先运行 uv run advisor opencodex install", file=sys.stderr)
        return 1
    instance.home.mkdir(parents=True, exist_ok=True)
    os.execve(binary, [binary, *arguments], instance.environment())


def listening(hosts: tuple[str, ...], port: int) -> list[socket.socket]:
    """One socket bound to each address: the dashboard answers on these and on no other."""
    sockets = []
    for host in hosts:
        bound = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        if os.name == "nt":
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            bound.bind((host, port))
        except OSError:
            bound.close()
            for opened in sockets:
                opened.close()
            raise
        sockets.append(bound)
    return sockets


@contextmanager
def data_lock(directory: Path) -> Iterator[None]:
    """Keep two CLI or desktop services from opening the same persistent data for writing."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".advisor.lock").open("a+b") as held:
        held.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise SystemExit(f"Advisor could not lock its data directory: {directory}: {error}") from error
        yield  # the OS releases the lock when the file closes, including after a crash


class AdvisorServer(uvicorn.Server):
    """Wake streams and freeze the desk before uvicorn waits for requests, including on desktop."""

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        # A signal can interrupt a synchronous transaction. Finish that turn first.
        asyncio.get_running_loop().call_soon_threadsafe(self.config.app.state.begin_shutdown)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.config.app.state.begin_shutdown()
        await super().shutdown(sockets=sockets)


def serve(config: Config, sockets: list[socket.socket], *, desktop: bool = False) -> None:
    log = logging.getLogger("advisor")
    app = create_app(config)
    app.state.desktop = desktop
    exposed = [host for host in config.hosts if host not in LOCAL_HOSTS]
    if exposed and not app.state.gate.required:
        log.warning(
            "Listening on %s without a password: anyone who can reach this port can read the dashboard "
            "and change its settings. Set one on the Settings page or with ADVISOR_PASSWORD.",
            ", ".join(exposed),
        )
    if config.demo:
        log.warning("ADVISOR_DEMO=1: prices and option chains are simulated until market keys are set.")
        log.info("The demo places no orders and keeps its data apart from the real service.")
        if config.sample_answers:
            log.info(
                "Answers are built-in samples, no model is called. ADVISOR_DEMO_MODELS=1 uses real ones."
            )
        else:
            log.warning("ADVISOR_DEMO_MODELS=1: real models answer, which spends your subscription quota.")
    addresses = "  ".join(f"http://{host}:{config.port}" for host in config.hosts)
    log.info("Dashboard: %s  (data: %s)", addresses, config.data_dir)
    server = AdvisorServer(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=10))
    if desktop:

        def quit_on_parent_exit() -> None:
            # The desktop process owns this pipe. EOF also arrives if it crashes.
            try:
                sys.stdin.buffer.read()
            finally:
                server.should_exit = True

        threading.Thread(target=quit_on_parent_exit, name="desktop-stdin", daemon=True).start()
        print(f"ADVISOR_DESKTOP_PORT={config.port}", flush=True)
    server.run(sockets=sockets)


def listen_and_serve(config: Config, *, desktop: bool = False) -> None:
    with data_lock(config.data_dir):
        try:
            sockets = listening(config.hosts, config.port)
        except OSError as error:
            if not desktop or config.port == 0:
                raise SystemExit(f"Cannot listen on {config.host}:{config.port}: {error}") from error
            # Prefer the previous desktop origin, so the dashboard keeps its browser preferences.
            sockets = listening(config.hosts, 0)
        if desktop:
            port = sockets[0].getsockname()[1]
            config = replace(config, port=port, public_url=f"http://127.0.0.1:{port}", desktop=True)
        try:
            serve(config, sockets, desktop=desktop)
        finally:
            for bound in sockets:
                bound.close()


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per provider request is noise


def desktop_main() -> None:
    """Bundled entry point. The shell sets its own data directory and accepts only a loopback listener."""
    configure_logging()
    listen_and_serve(replace(Config.from_env(), host="127.0.0.1"), desktop=True)


def main() -> None:
    configure_logging()
    config = Config.from_env()
    if sys.argv[1:2] == ["opencodex"]:
        raise SystemExit(opencodex_command(sys.argv[2:], config))
    listen_and_serve(config)


if __name__ == "__main__":
    main()
