"""Offline Chromium suite. See CONTRIBUTING.md for the one-time setup."""

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOST = "127.0.0.1"
FIXTURES = {
    "agent-checks": "long_card_demo",
    "alerts": "long_card_demo",
    "allocation": "long_card_demo",
    "calibration": "calibration_demo",
    "event-monitors": "long_card_demo",
    "interfaces": "long_card_demo",
    "first-run": "first_run_demo",
    "live-sync": "long_card_demo",
    "long-card": "long_card_demo",
    "plan-share": "long_card_demo",
    "price-asks": "long_card_demo",
}


def environment(home):
    """A disposable home, and none of this computer's settings, sign-ins or keys."""
    env = {
        key: os.environ[key] for key in ("PATH", "CHROMIUM", "PLAYWRIGHT_BROWSERS_PATH") if key in os.environ
    }
    env.update(
        HOME=home,
        TMPDIR=home,
        PYTHONPATH=str(ROOT),
        PYTHON_DOTENV_DISABLED="1",
        PLAYWRIGHT_MODULE=str(HERE / "offline.js"),
        PLAYWRIGHT_SOURCE=os.environ.get(
            "PLAYWRIGHT_MODULE", str(ROOT / "website/node_modules/playwright/index.mjs")
        ),
    )
    env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    return env


def serve(module, fd, *more):
    # The fake API only needs to accept connections, never make them or launch a model.
    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen"}:
            raise RuntimeError(f"Unexpected fixture operation: {event}")

    sys.addaudithook(offline)
    import uvicorn

    dashboard = __import__(module).dashboard
    with socket.socket(fileno=fd) as sock:
        port = sock.getsockname()[1]
        app = dashboard(Path.cwd(), port, *more)
        uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, log_level="warning")).run(sockets=[sock])


@contextmanager
def child(command, env, **options):
    process = subprocess.Popen(command, env=env, cwd=env["HOME"], start_new_session=True, **options)
    try:
        yield process
    finally:
        # Reap the group even when the Node process timed out with Chromium still running.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                break
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                continue
            break
        process.wait(timeout=3)


@contextmanager
def served(module, env, port, *more):
    """The dashboard of ``module`` on this port, for as long as the block runs."""
    # Bind before starting the server. Never probe or reuse someone else's dashboard.
    with socket.socket() as sock:
        sock.bind((HOST, port))
        fd = sock.fileno()
        command = [sys.executable, str(HERE / "run.py"), "--serve", module, str(fd), *more]
        with child(command, env, pass_fds=(fd,)) as server:
            deadline = time.monotonic() + 30
            while not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"{module}: fixture failed to start")
                time.sleep(0.05)
            yield


def run(script, port):
    with TemporaryDirectory() as home:
        env = environment(home)
        command = ["node", str(script)]
        if script.stem not in FIXTURES:
            with child(command, env) as test:
                return test.wait(timeout=180) == 0
        with served(FIXTURES[script.stem], env, port), child([*command, str(port)], env) as test:
            return test.wait(timeout=180) == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18730, help=f"first of {len(FIXTURES)} loopback ports")
    port = parser.parse_args().port
    scripts = sorted(HERE.glob("*.mjs"))
    if not set(FIXTURES) <= {script.stem for script in scripts}:
        raise RuntimeError("Missing fixture tests")
    failed = []
    for script in scripts:
        print(f"Running {script.name}", flush=True)
        try:
            if not run(script, port):
                failed.append(script.name)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(exc, file=sys.stderr)
            failed.append(script.name)
        port += int(script.stem in FIXTURES)
    print(f"Browser checks: {len(scripts) - len(failed)}/{len(scripts)} passed", flush=True)
    if failed:
        sys.exit("Failed: " + ", ".join(failed))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(sys.argv[2], int(sys.argv[3]), *sys.argv[4:])
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        main()
