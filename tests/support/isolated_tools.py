"""Run offline checks with a fresh home and no inherited keys, model settings, or account files."""

import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path


def environment(root: Path, home: str) -> dict[str, str]:
    keep = ("PATH", "CHROMIUM", "PLAYWRIGHT_BROWSERS_PATH")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    env["UV_PROJECT_ENVIRONMENT"] = sys.prefix
    env.update(
        HOME=home,
        TMPDIR=home,
        PYTHONPATH=str(root),
        PYTHON_DOTENV_DISABLED="1",
        UV_OFFLINE="1",
        UV_CACHE_DIR=home + "/uv",
        UV_NO_SYNC="1",
        UV_NO_ENV_FILE="1",
        npm_config_offline="true",
        npm_config_update_notifier="false",
        WRANGLER_SEND_METRICS="false",
    )
    return env


def run(command, cwd, env, timeout):
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as process:
        try:
            log, _ = process.communicate(timeout=timeout)
        except BaseException:
            # Let the browser harness reap its own children before the final kill.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=4)
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
        return process.returncode, log.decode(errors="replace")
