"""Exercise the website inspection without a browser, socket or external tools."""

import signal
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, Mock, call

import pytest
from support import isolated_tools, site_check


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "snapshot"
    (root / "website/node_modules").mkdir(parents=True)
    return root


def test_only_homepage_screenshots_leave_the_disposable_browser(tree, tmp_path, monkeypatch):
    for variable in ["SITE_URL", "NODE_OPTIONS", "ADVISOR_PASSWORD", "CLOUDFLARE_API_TOKEN"]:
        monkeypatch.setenv(variable, "private")
    previews = []

    def run(command, site, env, timeout):
        assert site == tree / "website"
        assert "private" not in env.values()
        assert env["npm_config_offline"] == "true" and env["UV_NO_SYNC"] == env["UV_OFFLINE"] == "1"
        if command == ["npm", "test"]:
            return 0, ""
        assert site_check._WORKER.is_file()
        assert command == ["node", str(site_check._WORKER), "npm", "run", "test:browser"]
        folder = Path(env["SCREENSHOTS"])
        previews.append(folder)
        folder.mkdir()
        for width, lang, theme in site_check._VIEWS:
            (folder / f"{width}-{lang}-{theme}-home.png").write_bytes(b"sample")
        (folder / "other.png").write_bytes(b"unrelated")
        return 0, "\n".join(
            [f"Checked {w} {lang} {theme}" for w, lang, theme in site_check._VIEWS]
            + ["chromium checked 30 viewport sizes"]
        )

    monkeypatch.setattr(isolated_tools, "run", run)
    assert [r["status"] for r in site_check.check(tree, tmp_path)] == ["pass", "pass"]
    assert len(list((tmp_path / "screenshots").iterdir())) == 8
    assert not (tmp_path / "screenshots/other.png").exists()
    assert not previews[0].exists()


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([(1, "private")], ["fail", "skipped"]),
        ([(0, ""), (1, "private")], ["pass", "fail"]),
        ([(0, ""), (1, "listen EPERM private")], ["pass", "unknown"]),
        ([(0, ""), (0, "private")], ["pass", "unknown"]),
        ([(0, ""), subprocess.TimeoutExpired("private", 10)], ["pass", "unknown"]),
    ],
)
def test_failures_do_not_publish_logs_or_claim_browser_coverage(tree, tmp_path, monkeypatch, runs, expected):
    monkeypatch.setattr(isolated_tools, "run", Mock(side_effect=runs))
    results = site_check.check(tree, tmp_path)
    assert [r["status"] for r in results] == expected
    assert "private" not in str(results)
    assert not (tmp_path / "screenshots").exists()


def test_failed_browser_identifies_only_the_first_verified_local_test_line(tree, tmp_path, monkeypatch):
    site = tree / "website"
    (site / "tests").mkdir()
    (site / "tests/visitor.mjs").touch()
    log = (
        "private /home/private/website/tests/visitor.mjs:15:2\n"
        f"  at {site}/tests/missing.mjs:30:3\n"
        f"  at checkVisitor ({site.as_uri()}/tests/visitor.mjs:242:60)\n"
        f"  at {site}/tests/visitor.mjs:337:5\n"
    )
    monkeypatch.setattr(isolated_tools, "run", Mock(side_effect=[(0, ""), (1, log)]))
    _, result = site_check.check(tree, tmp_path)
    assert result["status"] == "fail"
    assert result["detail"] == "本地 Worker 或浏览器测试未通过 · website/tests/visitor.mjs:242"


def test_timeout_stops_the_whole_local_worker_group(tree, monkeypatch):
    child = MagicMock()
    child.__enter__.return_value = child
    child.communicate.side_effect = subprocess.TimeoutExpired("node", 1)
    start = Mock(return_value=child)
    stop = Mock()
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(isolated_tools.os, "killpg", stop)
    with pytest.raises(subprocess.TimeoutExpired):
        isolated_tools.run(["node"], tree, {}, 1)
    assert start.call_args.kwargs["start_new_session"]
    assert stop.call_args_list == [call(child.pid, signal.SIGTERM), call(child.pid, signal.SIGKILL)]


def test_same_chromium_compares_only_the_eight_expected_views(tree, tmp_path, monkeypatch):
    output = tmp_path / "screenshots"
    output.mkdir()
    for name in site_check.PREVIEWS:
        (output / name).write_bytes(b"same")

    def run(cmd, cwd, env, _timeout):
        assert cwd == tree / "website"
        if cmd[0] == "node":
            assert cmd[1:] == [str(site_check._WORKER)]  # no command, so only the pictures
            folder = Path(env["SCREENSHOTS"])
            folder.mkdir()
            for name in site_check.PREVIEWS:
                (folder / name).write_bytes(b"same")
        return 0, ""

    monkeypatch.setattr(isolated_tools, "run", run)
    assert site_check.compare(tree, tmp_path) == []
    changed = "390-zh-dark-home.png"
    (output / changed).write_bytes(b"new")
    assert site_check.compare(tree, tmp_path) == [changed]
    assert list((tmp_path / "previous").iterdir()) == [tmp_path / "previous" / changed]
