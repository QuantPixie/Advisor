"""Exercise orchestration without needing Node, Chromium or a listening port."""

import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from browser import run as suite


def test_timeout_and_failure_are_reported_after_the_remaining_scenarios(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run.py", "--port", "18800"])
    calls = []

    def run(script, port):
        calls.append((script, port))
        if script.stem == "agent-checks":
            raise subprocess.TimeoutExpired("node", 180)
        return script.stem != "allocation"

    monkeypatch.setattr(suite, "run", run)
    with pytest.raises(SystemExit, match=r"agent-checks\.mjs, allocation\.mjs"):
        suite.main()
    assert [script for script, _ in calls] == sorted(suite.HERE.glob("*.mjs"))
    assert [port for script, port in calls if script.stem in suite.FIXTURES] == list(
        range(18800, 18800 + len(suite.FIXTURES))
    )


def test_browser_gets_a_disposable_home_without_inherited_secrets(monkeypatch):
    monkeypatch.setenv("ADVISOR_PASSWORD", "example")
    monkeypatch.setenv("NODE_OPTIONS", "example")
    homes = []

    @contextmanager
    def check(command, env):
        assert "ADVISOR_PASSWORD" not in env and "NODE_OPTIONS" not in env
        home = Path(env["HOME"])
        assert home.is_dir() and home not in homes
        homes.append(home)
        yield Mock(wait=Mock(return_value=0))

    monkeypatch.setattr(suite, "child", check)
    for _ in range(2):
        assert suite.run(suite.HERE / "overview.mjs", 18800)
        assert not homes[-1].exists()
